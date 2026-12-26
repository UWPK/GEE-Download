"""瓦片 HTTP 抓取：requests 主通道，失败后整任务切到 Python urllib。"""

from __future__ import annotations

import inspect
import io
import os
import random
import threading
import time
import uuid
from pathlib import Path

from PIL import Image

from services.tiles.sources import format_tile_url, get_source
from services.tiles.tile_math import TILE_SIZE
from utils.exceptions import TaskCancelledError

MIN_TILE_BYTES = 100
RETRY_DELAYS_SEC = (0.5, 1.5, 2.25)
DEFAULT_WORKERS = 8
DEFAULT_TIMEOUT_SEC = 30.0
SWITCH_AFTER_FAILURES = 3
BACKUP_MAX_CONCURRENCY = 2
BACKUP_SLOT_WAIT_MAX_SEC = 60.0

# 限制备用请求并发，等待槽位期间支持取消。
_backup_semaphore = threading.BoundedSemaphore(BACKUP_MAX_CONCURRENCY)

class TileFetchError(Exception):
    def __init__(
        self, message, status_code=None, not_found=False, returncode=None,
        **details,
    ):
        super().__init__(message)
        self.status_code = status_code
        self.not_found = bool(not_found)
        # 备用通道的退出码既保留在 details 里，也直接挂成属性，
        # 方便调用方在不解包 details 的情况下读取。
        self.returncode = returncode
        if returncode is not None:
            details.setdefault('returncode', returncode)
        self.details = details


def validate_tile_bytes(data, min_bytes=MIN_TILE_BYTES):
    """校验瓦片：字节数下限 + PIL 可解码 + 尺寸 256×256。返回 RGB Image。"""
    if data is None or len(data) < min_bytes:
        size = 0 if data is None else len(data)
        raise TileFetchError(f'瓦片过小（{size} 字节），不是有效影像')
    try:
        with Image.open(io.BytesIO(data)) as image:
            image.load()
            if image.size != (TILE_SIZE, TILE_SIZE):
                raise TileFetchError(
                    f'瓦片尺寸为 {image.size}，预期为 {TILE_SIZE}×{TILE_SIZE}'
                )
            return image.convert('RGB')
    except TileFetchError:
        raise
    except Exception as exc:
        raise TileFetchError(f'瓦片无法解码为图像：{exc}') from exc


def retry_delay_sec(attempt, status_code=None, jitter=None):
    """attempt 为已经失败的次数（从 1 计）。"""
    index = min(max(int(attempt), 1), len(RETRY_DELAYS_SEC)) - 1
    delay = RETRY_DELAYS_SEC[index]
    if status_code == 403:
        delay *= 2.0
    if jitter is None:
        jitter = random.uniform(0.8, 1.2)
    delay = delay * float(jitter)
    return max(0.3, min(delay, 30.0))


def _proxies_from_env():
    for key in ('HTTPS_PROXY', 'https_proxy', 'HTTP_PROXY', 'http_proxy'):
        value = os.environ.get(key)
        if value:
            return {'http': value, 'https': value}
    return None


def _is_transport_failure(exc):
    if isinstance(exc, TileFetchError) and exc.not_found:
        return False
    return True


class TileFetcher:
    """抓取一张瓦片为 RGB numpy 数组 (3, 256, 256) uint8。

    主通道 requests.Session（带应用已写入的代理）；一个源连续失败
    SWITCH_AFTER_FAILURES 次后整任务切到 Python 标准库 urllib。
    """

    def __init__(
        self,
        source_id,
        version=None,
        cache_dir=None,
        workers=DEFAULT_WORKERS,
        timeout=DEFAULT_TIMEOUT_SEC,
        cancel_check=None,
        proxies=None,
        session=None,
        sleep=time.sleep,
        urllib_runner=None,
        switch_after=SWITCH_AFTER_FAILURES,
    ):
        self.source = get_source(source_id)
        self.source_id = source_id
        self.version = version
        self.cache_dir = Path(cache_dir) if cache_dir else None
        self.workers = max(1, int(workers))
        self.timeout = float(timeout)
        self.cancel_check = cancel_check
        self.sleep = sleep
        self._urllib_runner = urllib_runner or _download_with_urllib
        self.switch_after = max(1, int(switch_after))
        self.channel = 'requests'
        self.consecutive_failures = 0
        self.switched = False
        self._state_lock = threading.Lock()
        self._tls = threading.local()
        self._proxies = proxies if proxies is not None else _proxies_from_env()
        self._headers = {
            'User-Agent': self.source['user_agent'],
            'Referer': self.source['referer'],
            'Accept': 'image/avif,image/webp,image/png,image/jpeg,image/*,*/*;q=0.8',
        }
        self._shared_session = session
        if self._shared_session is not None:
            self._shared_session.headers.update(self._headers)
            if self._proxies:
                self._shared_session.proxies.update(self._proxies)

    def cache_path(self, z, x, y):
        if self.cache_dir is None:
            return None
        version_key = str(self.version) if self.version is not None else '_'
        return (
            self.cache_dir
            / self.source_id
            / version_key
            / str(z)
            / f'{x}_{y}.png'
        )

    def _check_cancel(self):
        if self.cancel_check is None:
            return
        if self.cancel_check():
            raise TaskCancelledError('任务已取消')

    def get_rgb(self, z, x, y):
        import numpy as np

        image = self.fetch_image(z, x, y)
        array = np.asarray(image, dtype=np.uint8)
        if array.ndim != 3 or array.shape[2] != 3:
            raise TileFetchError(f'瓦片通道数异常：shape={array.shape}')
        return array.transpose(2, 0, 1).copy()

    def fetch_image(self, z, x, y):
        self._check_cancel()
        cache_path = self.cache_path(z, x, y)
        if cache_path is not None and cache_path.is_file():
            try:
                return validate_tile_bytes(cache_path.read_bytes())
            except TileFetchError:
                try:
                    cache_path.unlink()
                except OSError:
                    pass

        data = self._download_bytes(z, x, y)
        image = validate_tile_bytes(data)
        if cache_path is not None:
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = cache_path.with_name(f'{cache_path.name}.{uuid.uuid4().hex}.tmp')
            try:
                tmp.write_bytes(data)
                tmp.replace(cache_path)
            finally:
                tmp.unlink(missing_ok=True)
        return image

    def _download_bytes(self, z, x, y):
        url = format_tile_url(self.source_id, z, x, y, version=self.version)
        last_error = None
        last_status = None
        # Reserve an attempt for fallback even when switching at the last retry.
        attempts = max(len(RETRY_DELAYS_SEC), self.switch_after) + 1
        for attempt in range(1, attempts + 1):
            self._check_cancel()
            channel = self._current_channel()
            try:
                data = self._fetch_once(url)
                validate_tile_bytes(data)
                self._check_cancel()
                self._mark_success()
                return data
            except TaskCancelledError:
                raise
            except TileFetchError as exc:
                last_error = exc
                last_status = exc.status_code
                if exc.not_found:
                    raise TileFetchError(
                        f'瓦片 z={z} x={x} y={y} 无影像（通道 {channel}）：{exc}',
                        status_code=exc.status_code, not_found=True,
                        z=z, x=x, y=y, channel=channel,
                    ) from exc
                if _is_transport_failure(exc):
                    self._note_transport_failure()
            except Exception as exc:
                last_error = TileFetchError(str(exc))
                last_status = None
                self._note_transport_failure()
            if attempt >= attempts:
                break
            delay = retry_delay_sec(attempt, status_code=last_status)
            while delay > 0:
                self._check_cancel()
                step = min(delay, 0.1)
                self.sleep(step)
                delay -= step
        raise TileFetchError(
            f'瓦片 z={z} x={x} y={y} 下载失败（通道 {channel}）：{last_error}',
            status_code=last_status, z=z, x=x, y=y, channel=channel,
        ) from last_error

    def _note_transport_failure(self):
        with self._state_lock:
            self.consecutive_failures += 1
            if (
                self.channel == 'requests'
                and self.consecutive_failures >= self.switch_after
            ):
                self.channel = 'urllib'
                self.switched = True

    def _mark_success(self):
        with self._state_lock:
            self.consecutive_failures = 0

    def _current_channel(self):
        with self._state_lock:
            return self.channel

    def _thread_session(self):
        sess = getattr(self._tls, 'session', None)
        if sess is not None:
            return sess
        import requests
        from requests.adapters import HTTPAdapter

        sess = requests.Session()
        adapter = HTTPAdapter(pool_connections=2, pool_maxsize=2, max_retries=0)
        sess.mount('http://', adapter)
        sess.mount('https://', adapter)
        if self._proxies:
            sess.proxies.update(self._proxies)
        sess.headers.update(self._headers)
        self._tls.session = sess
        return sess

    def _fetch_once(self, url):
        if self._current_channel() == 'urllib':
            kwargs = {
                'timeout': self.timeout,
                'referer': self.source['referer'],
                'user_agent': self.source['user_agent'],
            }
            if self.cancel_check is not None and _accepts_cancel_check(
                self._urllib_runner
            ):
                kwargs['cancel_check'] = self.cancel_check
            return self._urllib_runner(url, **kwargs)
        return self._fetch_with_requests(url)

    def _fetch_with_requests(self, url):
        session = self._shared_session or self._thread_session()
        try:
            response = session.get(url, timeout=self.timeout)
        except TaskCancelledError:
            raise
        except Exception as exc:
            raise TileFetchError(f'网络请求失败：{exc}') from exc
        status = int(response.status_code)
        if status == 404:
            raise TileFetchError(
                '该层级无影像（HTTP 404）',
                status_code=404,
                not_found=True,
            )
        if status == 403:
            raise TileFetchError('服务拒绝访问（HTTP 403）', status_code=403)
        if status >= 400:
            raise TileFetchError(
                f'HTTP {status}',
                status_code=status,
                not_found=status == 404,
            )
        content_type = (response.headers.get('Content-Type') or '').split(';')[0]
        data = response.content or b''
        if content_type and not content_type.startswith('image/') and content_type not in (
            'application/octet-stream', 'binary/octet-stream',
        ):
            raise TileFetchError(
                f'服务返回 {content_type or "非影像"}，未取得瓦片',
                status_code=status,
            )
        return data


def _accepts_cancel_check(runner):
    """自定义备用 runner 可能只接收 4 个参数，避免误传 cancel_check。"""
    try:
        parameters = inspect.signature(runner).parameters
    except (TypeError, ValueError):
        return True
    for parameter in parameters.values():
        if parameter.kind is inspect.Parameter.VAR_KEYWORD:
            return True
    return 'cancel_check' in parameters


def _acquire_backup_slot(timeout, cancel_check=None):
    """等待备用通道并发槽；等待期间可取消，且总时长有上界。

    调用方负责在 finally 中释放信号量。
    """
    deadline = time.monotonic() + min(
        max(1.0, float(timeout)), BACKUP_SLOT_WAIT_MAX_SEC,
    )
    while True:
        if cancel_check is not None and cancel_check():
            raise TaskCancelledError('任务已取消')
        if _backup_semaphore.acquire(timeout=0.1):
            break
        if time.monotonic() >= deadline:
            raise TileFetchError('备用通道繁忙，等待并发槽超时')
    # 进入槽位后二次确认：防止在拿到槽位之前任务已被停止。
    # cancel_check 自身抛错（例如它内部 raise TaskCancelledError）也必须
    # 归还槽位，否则 BoundedSemaphore 会永久泄漏、备用通道彻底卡死。
    try:
        cancelled = bool(cancel_check()) if cancel_check is not None else False
    except BaseException:
        _backup_semaphore.release()
        raise
    if cancelled:
        _backup_semaphore.release()
        raise TaskCancelledError('任务已取消')


def _download_with_urllib(url, timeout, referer, user_agent, cancel_check=None):
    """Cross-platform Python fallback. Bounded concurrency and cancellation between reads."""
    from urllib.error import HTTPError, URLError
    from urllib.request import Request, urlopen

    _acquire_backup_slot(timeout, cancel_check=cancel_check)
    try:
        request = Request(url, headers={'Referer': referer, 'User-Agent': user_agent})
        try:
            with urlopen(request, timeout=float(timeout)) as response:
                chunks = []
                while True:
                    if cancel_check is not None and cancel_check():
                        raise TaskCancelledError('任务已取消')
                    chunk = response.read(65536)
                    if not chunk:
                        break
                    chunks.append(chunk)
                data = b''.join(chunks)
        except HTTPError as exc:
            raise TileFetchError(f'HTTP {exc.code}', status_code=exc.code,
                                 not_found=exc.code == 404) from exc
        except (URLError, OSError) as exc:
            raise TileFetchError(f'Python 备用下载失败：{exc}') from exc
        if not data:
            raise TileFetchError('Python 备用通道返回空数据')
        return data
    finally:
        _backup_semaphore.release()
