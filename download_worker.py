"""
后台下载 worker。

以**独立子进程**方式由 start.py 拉起（不是线程），与 Flask 进程之间靠
data/download_tasks.db 这一个 SQLite 文件通信。主循环单线程串行执行任务。

打包后没有 download_worker.py 这个文件，
所以入口是 `GEE_Tool.exe --worker`，由 start.py 顶部分发到这里的 main()。
"""

import os
import signal
import sys
import threading
import time

from gee_tool.environment import configure
configure()

from config import Config
from gee_auth import GEEAuthManager
from gee_processor import GEEProcessor
from image_downloader import ImageDownloader
from landcover_processor import LandCoverProcessor
from processors.modis import MODISProcessor
from services.download_executor import execute_download_task
from services.download_task_store import DownloadTaskStore
from services.params_service import get_collection, parse_analysis_params, validate_analysis_params
from services.roi_service import extract_region_name, get_roi_geometry_from_request, get_roi_object, to_roi_geojson
from utils.exceptions import TaskCancelledError
from utils.logger import Logger

TASK_DB_PATH = Config.TASK_DB_PATH
logger = Logger.setup_logger('download_worker')
_shutdown_event = threading.Event()

# 进度回写节流：raster_service 已在 tqdm 层做了一次节流，这里再兜一层，
# 保证即使上游改了实现也不会把 SQLite 和日志打爆。
PROGRESS_DB_MIN_INTERVAL_SEC = 0.5
PROGRESS_DB_MIN_DELTA = 1
# 心跳刷新间隔（必须显著小于 DownloadTaskStore.HEARTBEAT_TIMEOUT_SEC）
HEARTBEAT_INTERVAL_SEC = 20
RECOVER_FLAG = '--recover'
REQUEUE_FLAG = '--requeue'


def parse_recovery_arg(argv=None):
    """解析 worker 启动恢复策略。无标志则不做恢复（watchdog 默认走 --requeue）。

    Returns:
        'cancel' | 'clear' | 'requeue' | None
    """
    argv = sys.argv[1:] if argv is None else list(argv)
    if REQUEUE_FLAG in argv:
        return 'requeue'
    if RECOVER_FLAG in argv:
        mode = getattr(Config, 'TASK_RECOVERY_MODE', 'cancel')
        if mode not in ('cancel', 'clear'):
            return 'cancel'
        return mode
    return None


def _handle_signal(signum, frame):
    sig_name = signal.Signals(signum).name
    logger.info(f'收到信号 {sig_name}，准备停止...')
    _shutdown_event.set()


def _install_signal_handlers():
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            signal.signal(sig, _handle_signal)
        except (ValueError, OSError, AttributeError):
            # Windows 上部分信号不可用，忽略即可
            pass


def build_deps():
    """组装 worker 依赖。GEE 初始化失败时仍返回 deps，供本地瓦片 ROI 使用。"""
    success = False
    try:
        if os.environ.get('GEE_OFFLINE') != '1':
            auth_manager = GEEAuthManager(Config.CONFIG_FILE)
            success, _ = auth_manager.initialize()
    except Exception as extra:
        logger.warning('GEE 初始化失败，仅本地瓦片任务可用: %s', extra)
        success = False

    deps = {
        'processor': None,
        'downloader': None,
        'landcover_processor_cls': LandCoverProcessor,
        'modis_processor': MODISProcessor(),
        'config_cls': Config,
        'logger': logger,
        'parse_params': parse_analysis_params,
        'validate_params': validate_analysis_params,
        'get_collection': get_collection,
        'get_roi_object': get_roi_object,
        'to_roi_geojson': to_roi_geojson,
        'extract_region_name': extract_region_name,
        'get_roi_geometry_from_request': get_roi_geometry_from_request,
        'gee_initialized': False,
    }
    if not success:
        logger.warning(
            'GEE 未初始化：收到 Earth Engine 下载任务时将重新连接；'
            '在线瓦片（本地 ROI）仍可运行'
        )
        return deps
    try:
        deps['processor'] = GEEProcessor()
        deps['downloader'] = ImageDownloader()
        deps['gee_initialized'] = True
    except Exception as extra:
        logger.warning('GEE 处理器加载失败，仅本地瓦片任务可用: %s', extra)
        deps['processor'] = None
        deps['downloader'] = None
        deps['gee_initialized'] = False
    return deps


class TaskSignals:
    """Progress emit, cancel check, and heartbeat are three separate jobs.

    ``__call__`` keeps the old progress_callback contract (check then emit)
    so executors do not all have to change at once. Heartbeat is an
    independent thread started by the worker.
    """

    def __init__(self, task_store, task_id):
        self.task_store = task_store
        self.task_id = task_id
        self._state = {
            'last_time': 0.0,
            'last_percent': -100,
            'last_cancel_check': 0.0,
            'cancelled': False,
        }

    def check_cancelled(self):
        now = time.monotonic()
        if self._state['cancelled']:
            raise TaskCancelledError('任务已取消')
        if now - self._state['last_cancel_check'] >= 0.25:
            self._state['last_cancel_check'] = now
            if self.task_store.is_cancel_requested(self.task_id):
                self._state['cancelled'] = True
                raise TaskCancelledError('任务已取消')

    def emit(self, progress, message):
        now = time.monotonic()
        percent = max(1, min(100, int(progress)))
        is_terminal = percent >= 100
        too_soon = (now - self._state['last_time']) < PROGRESS_DB_MIN_INTERVAL_SEC
        too_small = abs(percent - self._state['last_percent']) < PROGRESS_DB_MIN_DELTA
        if is_terminal or not (too_soon and too_small):
            self._state['last_time'] = now
            self._state['last_percent'] = percent
            self.task_store.update_task(
                self.task_id, progress=percent, message=message, heartbeat=False
            )
            if message:
                logger.debug(message)

    def __call__(self, progress, message):
        self.check_cancelled()
        self.emit(progress, message)


def _make_progress_callback(task_store, task_id):
    return TaskSignals(task_store, task_id)


def _start_heartbeat_thread(task_store, task_id):
    """独立心跳，与进度回调解耦。

    大合成/merge/repack/土地覆盖非分块路径可能数分钟没有进度回调，
    超过 HEARTBEAT_TIMEOUT_SEC 会被 Flask 侧误判死亡。
    """
    stop = threading.Event()

    def _loop():
        try:
            while not stop.wait(HEARTBEAT_INTERVAL_SEC):
                if _shutdown_event.is_set():
                    break
                try:
                    task_store.update_task(task_id, heartbeat=True)
                except Exception:
                    logger.debug('heartbeat update failed for %s', task_id, exc_info=True)
        finally:
            task_store.close()

    thread = threading.Thread(target=_loop, name=f'hb-{task_id[:8]}', daemon=True)
    thread.start()
    return stop


def _validate_result(result):
    """
    校验任务产物，避免"0 文件的成功"。

    下游若因为合并失败/波段为空而什么都没产出，也可能返回一个无异常的结果，
    此时不能标 completed —— 用户会以为下载成功，实际目录里只有碎瓦片。
    """
    result = result or {}
    saved_files = result.get('saved_files') or []
    output_dir = result.get('output_dir') or ''
    if not saved_files:
        raise RuntimeError('任务未产出任何文件（请检查波段选择与 GDAL 依赖）')
    missing = [
        path for path in saved_files
        if not (os.path.exists(path) and os.path.getsize(path) > 0)
    ]
    if missing:
        raise RuntimeError(f'产出文件缺失或为空: {missing[:3]}')
    return saved_files, output_dir


def _ensure_task_gee(task, deps, progress):
    if deps.get('gee_initialized') is not False:
        return
    if task['task_type'] == 'tile_download':
        from services.tiles import roi_requires_gee
        if not roi_requires_gee(task['payload']):
            return
    if os.environ.get('GEE_OFFLINE') == '1':
        raise RuntimeError('当前服务为离线模式，此任务需要联网启动 Earth Engine')

    # 只重试初始化，避免重复执行已经写入文件的任务。
    for attempt in range(1, 3):
        progress(1, f'下载进程正在连接 Earth Engine（{attempt}/2）')
        refreshed = build_deps()
        progress.check_cancelled()
        if refreshed['gee_initialized']:
            deps.update(refreshed)
            logger.info('下载进程已恢复 Earth Engine 连接')
            return
        if attempt == 1:
            time.sleep(1)
    raise RuntimeError('下载进程连接 Earth Engine 失败，请检查网络、代理和 GEE 授权后在任务中心重试')


def _process_one_task(task_store, deps, task_id):
    progress_callback = _make_progress_callback(task_store, task_id)
    stop_heartbeat = _start_heartbeat_thread(task_store, task_id)
    try:
        task = task_store.get_task(task_id)
        if not task:
            return

        try:
            if task_store.is_cancel_requested(task_id):
                raise TaskCancelledError('任务已取消')

            _ensure_task_gee(task, deps, progress_callback)
            conservative_tiles = (
                task['task_type'] == 'timeseries'
                and task['payload'].pop('conservative_tiles', False) is True
            )
            if deps.get('downloader') is not None:
                deps['downloader'].conservative_tiles = (
                    conservative_tiles or bool(deps.get('conservative_tiles'))
                )
            result = execute_download_task(task, deps, progress_callback)
            saved_files, output_dir = _validate_result(result)
            if task_store.finalize_task(
                task_id, 'completed', message=result.get('message') or '下载完成', result=result,
                cancel_requested=False,
            ):
                logger.info('下载完成，共保存 %s 个文件，目录: %s', len(saved_files), output_dir)
            elif task_store.is_cancel_requested(task_id):
                raise TaskCancelledError('任务已取消')
            else:
                logger.warning('下载任务终态已被并发更新，保留现有状态: %s', task_id)
        except TaskCancelledError:
            logger.info('下载任务已取消: %s', task_id)
            task_store.finalize_task(
                task_id, 'cancelled', message='任务已取消', error='',
                cancel_requested=True,
            )
        except Exception as exc:
            # 走到这里说明是真实失败。取消已在上面单独处理，不会再被误判。
            if task_store.is_cancel_requested(task_id):
                logger.info('下载任务已取消（执行中断）: %s', task_id)
                task_store.finalize_task(
                    task_id, 'cancelled', message='任务已取消', error='',
                    cancel_requested=True,
                )
            else:
                logger.error('Download task failed: %s', exc, exc_info=True)
                if not task_store.finalize_task(
                    task_id, 'failed', message='下载失败', error=str(exc),
                    cancel_requested=False,
                ) and task_store.is_cancel_requested(task_id):
                    task_store.finalize_task(
                        task_id, 'cancelled', message='任务已取消', error='',
                        cancel_requested=True,
                    )
    finally:
        stop_heartbeat.set()


def _resume_after_failure(store, source_id):
    from utils.launch_env import apply_local_proxy

    logger.info('等待分块任务结束，仅失败时低并发续传一次: %s', source_id)
    while not _shutdown_event.is_set():
        task = store.get_task(source_id, reap_stale=False)
        if not task or task['cancel_requested'] or not task['payload'].get('split_tiles'):
            return
        if task['status'] == 'failed':
            if '心跳超时' in task['message']:
                return
            break
        if task['status'] not in ('queued', 'running'):
            return
        _shutdown_event.wait(20)
    if _shutdown_event.is_set():
        return

    apply_local_proxy()
    deps = build_deps()
    retry_id = store.claim_tile_retry(source_id)
    if retry_id:
        deps['conservative_tiles'] = True
        _process_one_task(store, deps, retry_id)


def main(argv=None):
    _install_signal_handlers()

    task_store = DownloadTaskStore(TASK_DB_PATH)

    args = sys.argv[1:] if argv is None else list(argv)
    if args and args[0] == '--resume-after-failure':
        try:
            _resume_after_failure(task_store, args[1])
        finally:
            task_store.close()
        return

    recovery_mode = parse_recovery_arg(args)
    if recovery_mode:
        recovery_result = task_store.recover_on_startup(recovery_mode)
        if recovery_result.get('affected', 0) > 0:
            logger.info(
                'Startup recovery applied: mode=%s, affected=%s',
                recovery_result.get('mode'),
                recovery_result.get('affected'),
            )

    deps = build_deps()
    logger.info('Download worker started (pid=%s)', os.getpid())

    while not _shutdown_event.is_set():
        # 整个循环体都包在 try 里：原实现把 list_queued_tasks / claim_task /
        # get_task 放在 try 之外，任何一次 "database is locked" 都会直接
        # 杀掉 worker 进程，任务永久卡在 running 且完全静默。
        try:
            queued = task_store.list_queued_tasks(limit=1)
            if not queued:
                _shutdown_event.wait(timeout=1.0)
                continue

            task_id = queued[0]['task_id']
            if not task_store.claim_task(task_id):
                # 抢不到（已被取消或已被别人领走）。这里必须等一下，
                # 否则遇到无法领取的 queued 行会变成 100% CPU 忙等。
                _shutdown_event.wait(timeout=0.2)
                continue

            _process_one_task(task_store, deps, task_id)
        except Exception:
            logger.exception('Worker 主循环异常，1 秒后继续')
            _shutdown_event.wait(timeout=1.0)

    task_store.close()
    logger.info('Download worker stopped')


if __name__ == '__main__':
    main()


