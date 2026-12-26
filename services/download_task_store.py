"""
下载任务持久化。

Flask 进程与 download_worker 子进程各自持有一个 DownloadTaskStore 实例，
**以同一个 SQLite 文件作为唯一的 IPC 通道**。因此这里的并发处理有几点必须注意：

* `threading.Lock` 只在进程内有效，跨进程完全不起作用 —— 任务领取必须靠
  SQL 的条件更新（UPDATE ... WHERE status='queued'）保证原子性，
  而不是"先 SELECT 再 UPDATE"。
* 必须开 WAL：默认的 rollback journal 下，"读事务升级为写事务"会直接返回
  SQLITE_BUSY 而**不受 busy_timeout 保护**，而 claim/cancel 正是这个形态。
* 连接按线程复用，不再每次调用都 connect（sqlite3.Connection 的上下文管理器
  只 commit/rollback，**不 close**，靠引用计数回收会延迟释放文件锁）。
* running 任务带心跳，worker 崩溃后不会永久卡死。
"""

import json
import sqlite3
import threading
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

from utils.run_log import has_run_log


class DownloadTaskStore:
    # running 任务超过这个时长没有心跳，就认为执行它的 worker 已经死了
    HEARTBEAT_TIMEOUT_SEC = 180

    def __init__(self, db_path):
        self.db_path = Path(db_path)
        self._local = threading.local()
        self._initialize()

    # ==================== 连接管理 ====================

    def _connect(self):
        """按线程复用长连接（每个进程各自一套）。"""
        conn = getattr(self._local, 'conn', None)
        if conn is None:
            conn = sqlite3.connect(self.db_path, timeout=30, check_same_thread=False)
            conn.row_factory = sqlite3.Row
            # WAL：读写互不阻塞，也让 busy_timeout 真正生效
            conn.execute('PRAGMA journal_mode=WAL')
            conn.execute('PRAGMA synchronous=NORMAL')
            conn.execute('PRAGMA busy_timeout=30000')
            self._local.conn = conn
        return conn

    def close(self):
        conn = getattr(self._local, 'conn', None)
        if conn is not None:
            try:
                conn.close()
            finally:
                self._local.conn = None

    def _initialize(self):
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = self._connect()
        with conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS download_tasks (
                    task_id TEXT PRIMARY KEY,
                    task_type TEXT NOT NULL,
                    status TEXT NOT NULL,
                    progress INTEGER NOT NULL DEFAULT 0,
                    message TEXT,
                    payload_json TEXT NOT NULL,
                    result_json TEXT,
                    error_text TEXT,
                    cancel_requested INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    started_at TEXT,
                    finished_at TEXT,
                    heartbeat_at TEXT
                )
            """)
            columns = {row['name'] for row in conn.execute("PRAGMA table_info(download_tasks)").fetchall()}
            if 'cancel_requested' not in columns:
                conn.execute("ALTER TABLE download_tasks ADD COLUMN cancel_requested INTEGER NOT NULL DEFAULT 0")
            if 'heartbeat_at' not in columns:
                conn.execute("ALTER TABLE download_tasks ADD COLUMN heartbeat_at TEXT")
            # 队列扫描与排队位置查询都走 (status, created_at)
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_tasks_status_created "
                "ON download_tasks(status, created_at)"
            )

    @staticmethod
    def _now():
        return datetime.now(timezone.utc).isoformat()

    # ==================== 任务生命周期 ====================

    def create_task(self, task_type, payload):
        task_id = uuid.uuid4().hex
        conn = self._connect()
        with conn:
            conn.execute(
                """
                INSERT INTO download_tasks (
                    task_id, task_type, status, progress, message,
                    payload_json, created_at
                ) VALUES (?, ?, 'queued', 0, ?, ?, ?)
                """,
                (task_id, task_type, '任务已创建', json.dumps(payload, ensure_ascii=False), self._now()),
            )
        return task_id

    def claim_tile_retry(self, source_id):
        """Reserve a single retry without exposing it to another queue worker."""
        task_id = uuid.uuid4().hex
        now = self._now()
        conn = self._connect()
        with conn:
            inserted = conn.execute(
                """
                INSERT INTO download_tasks (
                    task_id, task_type, status, progress, message, payload_json,
                    created_at, started_at, heartbeat_at
                )
                SELECT ?, task_type, 'running', 1, '低并发续传', payload_json, ?, ?, ?
                FROM download_tasks AS src
                WHERE src.task_id = ? AND src.status = 'failed'
                  AND src.task_type = 'timeseries' AND src.cancel_requested = 0
                  AND NOT EXISTS (
                      SELECT 1 FROM download_tasks AS newer
                      WHERE newer.payload_json = src.payload_json
                        AND newer.rowid > src.rowid
                  )
                """,
                (task_id, now, now, now, source_id),
            )
            return task_id if inserted.rowcount == 1 else None

    def list_queued_tasks(self, limit=1):
        conn = self._connect()
        rows = conn.execute(
            """
            SELECT * FROM download_tasks
            WHERE status = 'queued'
            ORDER BY created_at ASC, rowid ASC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
        return [dict(row) for row in rows]

    def claim_task(self, task_id):
        """
        原子领取任务。

        用带条件的单条 UPDATE + rowcount 判定，而不是"SELECT status 再 UPDATE"——
        后者两条语句之间有窗口，两个 worker 进程会同时把同一个任务置为 running
        并各下载一遍，输出目录互相覆盖同名 .tif。
        """
        now = self._now()
        conn = self._connect()
        with conn:
            # 已被请求取消的排队任务直接终结，不占用 worker
            cancelled = conn.execute(
                """
                UPDATE download_tasks
                SET status = 'cancelled', progress = 100, message = ?, finished_at = ?
                WHERE task_id = ? AND status = 'queued' AND cancel_requested = 1
                """,
                ('任务已取消', now, task_id),
            )
            if cancelled.rowcount:
                return False

            claimed = conn.execute(
                """
                UPDATE download_tasks
                SET status = 'running', progress = 1, message = ?,
                    started_at = ?, heartbeat_at = ?
                WHERE task_id = ? AND status = 'queued' AND cancel_requested = 0
                """,
                ('任务执行中', now, now, task_id),
            )
            return claimed.rowcount == 1

    def update_task(self, task_id, *, status=None, progress=None, message=None,
                    result=None, error=None, finished=False, heartbeat=False):
        fields = []
        values = []
        if status is not None:
            fields.append('status = ?')
            values.append(status)
        if progress is not None:
            fields.append('progress = ?')
            values.append(progress)
        if message is not None:
            fields.append('message = ?')
            values.append(message)
        if result is not None:
            fields.append('result_json = ?')
            values.append(json.dumps(result, ensure_ascii=False))
        if error is not None:
            fields.append('error_text = ?')
            values.append(error)
        if finished:
            fields.append('finished_at = ?')
            values.append(self._now())
        if heartbeat:
            fields.append('heartbeat_at = ?')
            values.append(self._now())
        if not fields:
            return
        values.append(task_id)
        where = 'task_id = ?'
        if status is None:
            # 进度/心跳不得覆盖 reaper 或 finalize 已经写下的终态，
            # 否则失败任务的进度会被从 100 拉回几十。
            where += " AND status = 'running'"
        conn = self._connect()
        with conn:
            conn.execute(
                f"UPDATE download_tasks SET {', '.join(fields)} WHERE {where}",
                values,
            )

    def finalize_task(self, task_id, status, *, message, result=None, error='',
                      cancel_requested=None, expected_heartbeat=None):
        """原子写入 worker 任务终态，避免覆盖并发产生的状态变化。"""
        if status not in ('completed', 'failed', 'cancelled'):
            raise ValueError(f'非法终态: {status}')

        fields = [
            'status = ?', 'progress = 100', 'message = ?',
            'error_text = ?', 'finished_at = ?',
        ]
        values = [status, message, error, self._now()]
        if result is not None:
            fields.append('result_json = ?')
            values.append(json.dumps(result, ensure_ascii=False))

        conditions = ['task_id = ?', "status = 'running'"]
        values.append(task_id)
        if cancel_requested is not None:
            conditions.append('cancel_requested = ?')
            values.append(int(bool(cancel_requested)))
        if expected_heartbeat is not None:
            conditions.append('COALESCE(heartbeat_at, started_at) = ?')
            values.append(expected_heartbeat)

        conn = self._connect()
        with conn:
            updated = conn.execute(
                f"UPDATE download_tasks SET {', '.join(fields)} "
                f"WHERE {' AND '.join(conditions)}",
                values,
            )
        return updated.rowcount == 1

    def request_cancel(self, task_id):
        now = self._now()
        conn = self._connect()
        with conn:

            # queued 任务直接终结；running 任务只置标志，由 worker 协作式退出。
            # 注意这里不写 message —— worker 下一个 tick 会把它覆盖掉，
            # 前端反而看不到"正在取消"，不如保留最后的真实进度文本。
            terminated = conn.execute(
                """
                UPDATE download_tasks
                SET status = 'cancelled', progress = 100, message = ?,
                    cancel_requested = 1, finished_at = ?
                WHERE task_id = ? AND status = 'queued'
                """,
                ('任务已取消', now, task_id),
            )
            if terminated.rowcount:
                return 'cancelled'

            updated = conn.execute(
                "UPDATE download_tasks SET cancel_requested = 1 WHERE task_id = ? AND status = 'running'",
                (task_id,),
            )
            if updated.rowcount:
                return 'cancelling'
            row = conn.execute(
                'SELECT status FROM download_tasks WHERE task_id = ?', (task_id,)
            ).fetchone()
            return row['status'] if row else None

    def is_cancel_requested(self, task_id):
        conn = self._connect()
        row = conn.execute(
            'SELECT cancel_requested FROM download_tasks WHERE task_id = ?',
            (task_id,),
        ).fetchone()
        return bool(row and row['cancel_requested'])

    # ==================== 查询 ====================

    def _reap_if_stale(self, task):
        """
        把心跳超时的 running 任务判为失败。

        worker 进程被硬杀（Windows 上 terminate() 不会触发 SIGTERM handler）、
        崩溃、或 GEE 初始化失败退出时，任务会永久停在 running；而前端轮询是
        无超时的 while 循环，用户只能一直看着"执行中"转圈。
        """
        if task.get('status') != 'running':
            return task
        stamp = task.get('heartbeat_at') or task.get('started_at')
        if not stamp:
            return task
        try:
            last = datetime.fromisoformat(stamp)
        except (TypeError, ValueError):
            return task
        if last.tzinfo is None:
            last = last.replace(tzinfo=timezone.utc)
        if datetime.now(timezone.utc) - last <= timedelta(seconds=self.HEARTBEAT_TIMEOUT_SEC):
            return task

        cancelled = task.get('cancel_requested', False)
        status = 'cancelled' if cancelled else 'failed'
        message = '任务已取消（下载进程心跳超时）' if cancelled else '下载进程无响应（心跳超时），任务已标记为失败'
        error = '' if cancelled else message
        if self.finalize_task(
            task['task_id'], status, message=message, error=error,
            cancel_requested=cancelled, expected_heartbeat=stamp,
        ):
            task['status'] = status
            task['progress'] = 100
            task['message'] = message
            task['error_text'] = error
            task['finished_at'] = self._now()
        else:
            # 心跳或任务状态已更新，刷新本次查询结果，避免向前端返回旧状态。
            fresh = self._connect().execute(
                'SELECT * FROM download_tasks WHERE task_id = ?', (task['task_id'],)
            ).fetchone()
            if fresh:
                task.update(dict(fresh))
                task['cancel_requested'] = bool(task.get('cancel_requested'))
        return task

    def list_tasks(self, status=None, limit=50, offset=0):
        """Newest-first task summaries. Does not parse full payload into the row dict."""
        try:
            limit = max(1, min(int(limit), 200))
        except (TypeError, ValueError):
            limit = 50
        try:
            offset = max(0, int(offset))
        except (TypeError, ValueError):
            offset = 0

        conn = self._connect()
        where = ''
        params = []
        if status:
            where = 'WHERE status = ?'
            params.append(str(status))

        total_row = conn.execute(
            f'SELECT COUNT(*) AS count FROM download_tasks {where}', params
        ).fetchone()
        total = int(total_row['count']) if total_row else 0
        rows = conn.execute(
            f"""
            SELECT task_id, task_type, status, progress, message,
                   payload_json, result_json, error_text,
                   created_at, started_at, finished_at
            FROM download_tasks
            {where}
            ORDER BY created_at DESC, rowid DESC
            LIMIT ? OFFSET ?
            """,
            params + [limit, offset],
        ).fetchall()

        tasks = []
        for row in rows:
            item = dict(row)
            payload = {}
            result = None
            try:
                payload = json.loads(item.pop('payload_json') or '{}')
            except (TypeError, json.JSONDecodeError):
                item.pop('payload_json', None)
            try:
                result = json.loads(item.pop('result_json') or 'null')
            except (TypeError, json.JSONDecodeError):
                item.pop('result_json', None)
                result = None
            item['result'] = result
            item['payload_summary'] = {
                'region_name': (
                    payload.get('region_name')
                    or payload.get('county')
                    or payload.get('city')
                    or payload.get('province')
                    or payload.get('asset_id')
                    or payload.get('local_shp')
                    or '未知区域'
                ),
                'download_type': payload.get('download_type', ''),
                'time_granularity': payload.get('time_granularity', ''),
                'dataset': payload.get('dataset', ''),
                'product': payload.get('product', ''),
            }
            output_dir = ''
            if isinstance(result, dict):
                output_dir = result.get('output_dir') or result.get('save_dir') or ''
            item['output_dir'] = output_dir
            item['has_runlog'] = has_run_log(output_dir)
            tasks.append(item)
        return {'tasks': tasks, 'total': total, 'limit': limit, 'offset': offset}

    def get_task(self, task_id, *, reap_stale=True):
        conn = self._connect()
        row = conn.execute(
            'SELECT * FROM download_tasks WHERE task_id = ?', (task_id,)
        ).fetchone()
        if not row:
            return None
        task = dict(row)
        task['payload'] = json.loads(task['payload_json'])
        task['result'] = json.loads(task['result_json']) if task['result_json'] else None
        task['cancel_requested'] = bool(task.get('cancel_requested'))
        return self._reap_if_stale(task) if reap_stale else task

    def get_queue_position(self, task_id):
        conn = self._connect()
        row = conn.execute(
            'SELECT rowid AS queue_rowid, created_at, status FROM download_tasks WHERE task_id = ?',
            (task_id,),
        ).fetchone()
        if not row:
            return None
        if row['status'] != 'queued':
            return 0
        ahead = conn.execute(
            """
            SELECT COUNT(*) AS count
            FROM download_tasks
            WHERE status = 'queued'
              AND (created_at < ? OR (created_at = ? AND rowid < ?))
            """,
            (row['created_at'], row['created_at'], row['queue_rowid']),
        ).fetchone()
        return int(ahead['count']) + 1

    # ==================== 启动恢复 ====================

    def recover_on_startup(self, mode='cancel'):
        """
        应用启动恢复策略，处理上次运行遗留的非终态任务。

        Args:
            mode: 'cancel'、'clear' 或 'requeue'
                - cancel: 保留记录，将 queued/running 任务标记为 cancelled（应用冷启动）
                - clear: 直接删除 queued/running 任务记录
                - requeue: 只把孤儿 running 改回 queued，queued 不动（worker 崩溃重启）

        Returns:
            dict: {'mode': str, 'affected': int}
        """
        normalized_mode = (mode or 'cancel').strip().lower()
        if normalized_mode not in ('cancel', 'clear', 'requeue'):
            normalized_mode = 'cancel'

        conn = self._connect()
        with conn:
            if normalized_mode == 'requeue':
                running_row = conn.execute(
                    """
                    SELECT COUNT(*) AS count
                    FROM download_tasks
                    WHERE status = 'running'
                    """
                ).fetchone()
                running_count = int(running_row['count']) if running_row else 0
                if running_count:
                    conn.execute(
                        """
                        UPDATE download_tasks
                        SET status = 'queued',
                            progress = 0,
                            message = ?,
                            started_at = NULL,
                            heartbeat_at = NULL,
                            finished_at = NULL,
                            error_text = ''
                        WHERE status = 'running'
                        """,
                        ('检测到下载进程重启，任务已重新入队',),
                    )
                return {'mode': normalized_mode, 'affected': running_count}

            pending_row = conn.execute(
                """
                SELECT COUNT(*) AS count
                FROM download_tasks
                WHERE status IN ('queued', 'running')
                """
            ).fetchone()
            pending_count = int(pending_row['count']) if pending_row else 0

            if pending_count == 0:
                return {'mode': normalized_mode, 'affected': 0}

            if normalized_mode == 'clear':
                conn.execute(
                    """
                    DELETE FROM download_tasks
                    WHERE status IN ('queued', 'running')
                    """
                )
            else:
                conn.execute(
                    """
                    UPDATE download_tasks
                    SET status = 'cancelled',
                        progress = 100,
                        message = ?,
                        error_text = '',
                        cancel_requested = 1,
                        finished_at = ?
                    WHERE status IN ('queued', 'running')
                    """,
                    ('检测到应用重启，遗留任务已取消', self._now()),
                )

        return {'mode': normalized_mode, 'affected': pending_count}
