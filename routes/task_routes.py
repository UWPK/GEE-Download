import logging
import os
import subprocess
import sys
from pathlib import Path

from flask import jsonify, request

from utils.exceptions import ValidationError
from utils.run_log import find_run_log, read_run_log_text

_logger = logging.getLogger('gee_app')


def _build_task_summary(task):
    payload = task.get('payload') or {}
    region_name = (
        payload.get('region_name')
        or payload.get('county')
        or payload.get('city')
        or payload.get('province')
        or payload.get('asset_id')
        or payload.get('local_shp')
        or '未知区域'
    )
    return {
        'region_name': region_name,
        'download_type': payload.get('download_type', ''),
        'time_granularity': payload.get('time_granularity', ''),
    }


def _is_allowed_output_dir(path, config_cls, payload=None):
    """Only open folders written by our own tasks, under configured roots."""
    if not path:
        return False
    try:
        resolved = Path(path).expanduser().resolve()
    except (OSError, RuntimeError):
        return False
    if not resolved.is_dir():
        return False

    roots = []
    if config_cls is not None:
        for name in (
            'get_base_dir',
            'get_download_dir',
            'get_single_download_dir',
            'get_landcover_dir',
            'get_tiles_dir',
        ):
            getter = getattr(config_cls, name, None)
            if not callable(getter):
                continue
            try:
                roots.append(getter())
            except Exception:
                continue
    custom = (payload or {}).get('custom_download_path')
    if custom:
        roots.append(custom)

    resolved_s = os.path.normcase(str(resolved))
    for root in roots:
        if not root:
            continue
        try:
            root_s = os.path.normcase(str(Path(root).expanduser().resolve()))
        except (OSError, RuntimeError):
            continue
        if resolved_s == root_s or resolved_s.startswith(root_s + os.sep):
            return True
    return False


def _find_runlog(output_dir):
    return find_run_log(output_dir)


def _open_directory(path):
    if sys.platform == 'win32':
        os.startfile(path)
        return
    opener = 'open' if sys.platform == 'darwin' else 'xdg-open'
    subprocess.Popen([opener, path], close_fds=True)  # noqa: S603


def register_task_routes(app, task_store, handle_api_errors=None, config_cls=None):
    def _passthrough(fn):
        return fn

    decorate = handle_api_errors or _passthrough

    @app.route('/api/tasks', methods=['GET'])
    @decorate
    def list_tasks():
        status = (request.args.get('status') or '').strip() or None
        limit = request.args.get('limit', 50)
        offset = request.args.get('offset', 0)
        listing = task_store.list_tasks(status=status, limit=limit, offset=offset)
        return jsonify({'success': True, **listing})

    @app.route('/api/tasks/<task_id>', methods=['GET'])
    def get_task_status(task_id):
        # 前端每秒轮询这个接口。必须保证任何异常都返回 JSON —— 否则 Flask 默认的
        # HTML 500 会让前端 response.json() 抛 SyntaxError，
        # 用户看到 "请求错误: Unexpected token '<'"。
        try:
            task = task_store.get_task(task_id)
        except Exception as exc:
            _logger.exception('查询任务状态失败: %s', task_id)
            return jsonify({'success': False, 'message': f'查询任务状态失败: {exc}'}), 500
        if not task:
            return jsonify({'success': False, 'message': '任务不存在'}), 404
        queue_position = 0
        if task['status'] == 'queued':
            try:
                queue_position = task_store.get_queue_position(task_id)
            except Exception:
                queue_position = None
                _logger.warning('查询排队位置失败: %s', task_id, exc_info=True)
        return jsonify({
            'success': True,
            'task': {
                'task_id': task['task_id'],
                'task_type': task['task_type'],
                'status': task['status'],
                'progress': task['progress'],
                'message': task['message'],
                'result': task['result'],
                'error': task['error_text'],
                'cancel_requested': task['cancel_requested'],
                'created_at': task['created_at'],
                'started_at': task['started_at'],
                'finished_at': task['finished_at'],
                'queue_position': queue_position,
                'summary': _build_task_summary(task),
            }
        })

    @app.route('/api/tasks/<task_id>/cancel', methods=['POST'])
    def cancel_task(task_id):
        try:
            state = task_store.request_cancel(task_id)
        except Exception as exc:
            _logger.exception('取消任务失败: %s', task_id)
            return jsonify({'success': False, 'message': f'取消失败: {exc}'}), 500
        if state is None:
            return jsonify({'success': False, 'message': '任务不存在'}), 404
        if state in ('completed', 'failed'):
            return jsonify({'success': False, 'message': f'任务已结束，当前状态：{state}'})
        if state == 'cancelled':
            return jsonify({'success': True, 'message': '任务已取消'})
        return jsonify({'success': True, 'message': '已发送取消请求'})

    @app.route('/api/tasks/<task_id>/retry', methods=['POST'])
    @decorate
    def retry_task(task_id):
        task = task_store.get_task(task_id)
        if not task:
            return jsonify({'success': False, 'message': '任务不存在'}), 404
        if task['status'] in ('queued', 'running'):
            raise ValidationError('任务仍在队列或执行中，无需重试')
        new_id = task_store.create_task(task['task_type'], task.get('payload') or {})
        return jsonify({
            'success': True,
            'task_id': new_id,
            'task_type': task['task_type'],
            'message': '已重新入队',
        })

    @app.route('/api/tasks/<task_id>/runlog', methods=['GET'])
    @decorate
    def get_task_runlog(task_id):
        task = task_store.get_task(task_id)
        if not task:
            return jsonify({'success': False, 'message': '任务不存在'}), 404
        result = task.get('result') or {}
        output_dir = result.get('output_dir') or result.get('save_dir') or ''
        if not _is_allowed_output_dir(output_dir, config_cls, task.get('payload')):
            return jsonify({'success': False, 'message': '未找到可打开的运行日志'}), 404
        log_path = _find_runlog(output_dir)
        if log_path is None:
            return jsonify({'success': False, 'message': '输出目录中没有下载参数日志'}), 404
        text = read_run_log_text(log_path)
        return jsonify({
            'success': True,
            'filename': log_path.name,
            'text': text,
        })

    @app.route('/api/tasks/<task_id>/open_output', methods=['POST'])
    @decorate
    def open_task_output(task_id):
        task = task_store.get_task(task_id)
        if not task:
            return jsonify({'success': False, 'message': '任务不存在'}), 404
        result = task.get('result') or {}
        output_dir = result.get('output_dir') or result.get('save_dir') or ''
        if not _is_allowed_output_dir(output_dir, config_cls, task.get('payload')):
            raise ValidationError('没有可打开的输出目录')
        resolved = str(Path(output_dir).expanduser().resolve())
        try:
            _open_directory(resolved)
        except OSError as exc:
            raise ValidationError(f'无法打开目录: {exc}') from exc
        return jsonify({'success': True, 'path': resolved})
