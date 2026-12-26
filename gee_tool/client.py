"""Dependency-free client. No Earth Engine imports, auth or cwd changes."""
import json
import math
import os
import time
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode, urlsplit
from urllib.request import ProxyHandler, Request, build_opener

from .catalog import OPERATIONS, capabilities, valid_task_id


class ToolError(RuntimeError):
    def __init__(self, message, details=None):
        super().__init__(message)
        self.details = details or {}


class Client:
    def __init__(self, url=None, timeout=120):
        self.url = (url or os.environ.get('GEE_TOOL_URL', 'http://127.0.0.1:5000')).rstrip('/')
        parsed = urlsplit(self.url)
        if parsed.scheme != 'http' or parsed.hostname not in ('127.0.0.1', 'localhost', '::1'):
            raise ValueError('仅支持本机 HTTP 服务地址')
        self.timeout = timeout
        self._opener = build_opener(ProxyHandler({}))  # Local service must bypass upstream proxy.

    def capabilities(self):
        return capabilities()

    def call(self, operation, params=None, *, _timeout=None):
        if operation not in OPERATIONS:
            raise ToolError(f'未知功能: {operation}，请先查询 capabilities')
        if params is not None and not isinstance(params, dict):
            raise ToolError('params 必须是 JSON 对象')
        spec = OPERATIONS[operation]
        params = dict(params or {})
        path = spec['path']
        if '{task_id}' in path:
            task_id = params.pop('task_id', None)
            if not valid_task_id(task_id):
                raise ToolError('缺少或无效 task_id')
            path = path.replace('{task_id}', quote(task_id, safe=''))
        body = None
        if spec['method'] == 'GET':
            if params:
                path += '?' + urlencode(params)
        else:
            body = json.dumps(params, ensure_ascii=False, allow_nan=False).encode('utf-8')
        req = Request(self.url + path, data=body, method=spec['method'],
                      headers={'Content-Type': 'application/json', 'Accept': 'application/json'})
        try:
            with self._opener.open(req, timeout=self.timeout if _timeout is None else _timeout) as response:
                result = json.load(response)
        except HTTPError as exc:
            try:
                details = json.loads(exc.read())
            except (ValueError, UnicodeError):
                details = {}
            if not isinstance(details, dict):
                details = {}
            raise ToolError(details.get('message') or details.get('error') or f'HTTP {exc.code}', details) from exc
        except (URLError, TimeoutError, OSError) as exc:
            raise ToolError(f'无法连接服务 {self.url}，请先运行 start.py --headless：{exc}') from exc
        except (ValueError, UnicodeError) as exc:
            raise ToolError('服务未返回有效 JSON') from exc
        if not isinstance(result, dict):
            raise ToolError('服务未返回有效 JSON 对象')
        if result.get('success') is False:
            raise ToolError(result.get('message') or result.get('error') or '调用失败', result)
        return result

    def wait(self, task_id, timeout=3600, interval=2):
        if not math.isfinite(timeout) or timeout < 0 or not math.isfinite(interval) or interval <= 0:
            raise ValueError('timeout 须非负且有限，interval 须为有限正数')
        deadline = time.monotonic() + timeout
        # A zero timeout explicitly requests one status check.
        remaining = timeout
        while True:
            request_timeout = min(self.timeout, remaining) if timeout else self.timeout
            result = self.call('task', {'task_id': task_id}, _timeout=request_timeout)
            task = result.get('task')
            if not isinstance(task, dict) or not isinstance(task.get('status'), str):
                raise ToolError('服务未返回有效任务状态', {'task_id': task_id})
            if task['status'] in ('completed', 'failed', 'cancelled'):
                return result
            remaining = deadline - time.monotonic()
            if remaining > 0:
                time.sleep(min(interval, remaining))
                remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise ToolError('等待超时，任务仍在后台运行', {'task_id': task_id})
