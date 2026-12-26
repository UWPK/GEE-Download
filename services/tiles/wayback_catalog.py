"""Esri Wayback 发布目录、按点位筛变更档期、成像元数据。

不在 import 时访问网络。单元测试注入 get_json，不打真实端点。
"""

from __future__ import annotations

import json
import re
import threading
import time
from collections import OrderedDict
from contextvars import ContextVar
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
from datetime import datetime
from pathlib import Path
from urllib.parse import urlencode

from config import Config
from services.tiles.fetcher import (
    TileFetchError,
    _accepts_cancel_check,
    _download_with_urllib,
)
from services.tiles.sources import get_source
from services.tiles.tile_math import lonlat_to_tile
from utils.exceptions import TaskCancelledError, ValidationError

_probe_request_guard = ContextVar('wayback_probe_request_guard', default=None)

WAYBACK_CONFIG_URL = (
    'https://s3-us-west-2.amazonaws.com/config.maptiles.arcgis.com/'
    'waybackconfig.json'
)
TILEMAP_URL = (
    'https://wayback.maptiles.arcgis.com/arcgis/rest/services/'
    'World_Imagery/MapServer/tilemap/{release}/{z}/{y}/{x}/1/1'
)
CATALOG_TTL_SEC = 24 * 3600
TILEMAP_LRU_MAX = 32
IDENTIFY_DELTA = 0.0004
DEFAULT_TIMEOUT_SEC = 20.0
SWITCH_AFTER_FAILURES = 3
# 本次请求级有界的 HTTP 403 重试总次数（含首次尝试）。403 属于上游间歇性
# 拒绝，只在本请求内重试，不计入全局传输故障，避免整批线程切到备用通道。
STATUS_RETRY_TOTAL = 6
STATUS_RETRY_CODES = (403,)
# 变更链的最大步数，防止上游数据异常导致无限回溯。
CHAIN_MAX_STEPS = 512
TITLE_DATE_RE = re.compile(r'Wayback\s+(\d{4}-\d{2}-\d{2})', re.I)

# 2026-08-26 实测回归点（方案 P3）。单测用夹具复现算法，不打真实网络。
PROBE_LON = 103.60175
PROBE_LAT = 31.50518
PROBE_ZOOM = 18
PROBE_CAPTURE_DATES = ('2018-05-07', '2023-11-01', '2025-09-24')

_cache_lock = threading.Lock()
_catalog_mem = None  # (fetched_at, releases)
_tilemap_lru = OrderedDict()


def reset_wayback_caches():
    """测试用：清空目录内存缓存与 tilemap LRU。"""
    global _catalog_mem
    with _cache_lock:
        _catalog_mem = None
        _tilemap_lru.clear()


def default_catalog_cache_path():
    data_dir = getattr(Config, 'DATA_DIR', None)
    if data_dir is None:
        data_dir = Path(Config.BASE_DIR) / 'data'
    return Path(data_dir) / 'wayback_config_cache.json'


def parse_release_date(item_title):
    if not item_title:
        return None
    match = TITLE_DATE_RE.search(str(item_title))
    return match.group(1) if match else None


def parse_src_date(value):
    """identify 的 SRC_DATE2 → YYYY-MM-DD。"""
    if value is None:
        return None
    text = str(value).strip()
    if not text or text.lower() in ('null', 'none', 'nil'):
        return None
    for fmt in ('%Y-%m-%d', '%m/%d/%Y', '%m/%d/%y', '%Y/%m/%d'):
        try:
            return datetime.strptime(text, fmt).date().isoformat()
        except ValueError:
            continue
    match = re.search(r'(\d{4})[-/](\d{1,2})[-/](\d{1,2})', text)
    if match:
        year, month, day = (int(match.group(i)) for i in range(1, 4))
        return f'{year:04d}-{month:02d}-{day:02d}'
    return None


def classify_tilemap(release, payload):
    """返回 canonical 发布号；该点无瓦片时返回 None。"""
    if not isinstance(payload, dict):
        return None
    data = payload.get('data') or []
    valid = payload.get('valid', True)
    try:
        has_tile = bool(valid) and int(data[0]) != 0
    except (TypeError, ValueError, IndexError):
        has_tile = bool(valid) and bool(data)
    if not has_tile:
        return None
    select = payload.get('select') or []
    if select:
        try:
            return int(select[0])
        except (TypeError, ValueError):
            return int(release)
    return int(release)


def _attr(attrs, *names):
    lower = {str(key).lower(): value for key, value in (attrs or {}).items()}
    for name in names:
        if name.lower() in lower:
            return lower[name.lower()]
    return None


def pick_identify_row(payload):
    """在 identify 结果里取 MaxMapLevel 最高的一条。"""
    results = (payload or {}).get('results') if isinstance(payload, dict) else None
    if not results:
        return None
    best = None
    best_level = -1
    for row in results:
        attrs = row.get('attributes') if isinstance(row, dict) else None
        raw_level = _attr(attrs, 'MaxMapLevel', 'MAXMAPLEVEL')
        try:
            level = int(float(raw_level))
        except (TypeError, ValueError):
            level = -1
        if best is None or level > best_level:
            best = attrs or {}
            best_level = level
    return best


def metadata_from_identify(payload):
    attrs = pick_identify_row(payload) or {}
    raw_res = _attr(attrs, 'SRC_RES', 'src_res')
    try:
        src_res = float(raw_res) if raw_res not in (None, '') else None
    except (TypeError, ValueError):
        src_res = None
    raw_zoom = _attr(attrs, 'MaxMapLevel', 'MAXMAPLEVEL')
    try:
        max_zoom = int(float(raw_zoom)) if raw_zoom not in (None, '') else None
    except (TypeError, ValueError):
        max_zoom = None
    return {
        'capture_date': parse_src_date(_attr(attrs, 'SRC_DATE2', 'SRC_DATE')),
        'provider': _attr(attrs, 'NICE_DESC') or None,
        'product': _attr(attrs, 'NICE_NAME') or None,
        'sensor': _attr(attrs, 'SRC_DESC') or None,
        'src_res_m': src_res,
        'max_zoom': max_zoom,
    }


def normalize_catalog(raw):
    releases = {}
    if not isinstance(raw, dict):
        return releases
    for key, item in raw.items():
        try:
            release = int(key)
        except (TypeError, ValueError):
            continue
        if not isinstance(item, dict):
            continue
        releases[release] = {
            'release': release,
            'release_date': parse_release_date(item.get('itemTitle')),
            'item_title': item.get('itemTitle'),
            'metadata_url': (item.get('metadataLayerUrl') or '').rstrip('/'),
            'layer_identifier': item.get('layerIdentifier'),
        }
    return releases


def _clone_tile_fetch_error(message, source):
    """保留原始 HTTP 状态、退出码和扁平错误详情。"""
    error = TileFetchError(
        message, status_code=source.status_code,
        not_found=source.not_found, returncode=source.returncode,
    )
    error.details = dict(source.details)
    return error


class JsonClient:
    """JSON GET：requests 主通道，连续传输失败后切 Python urllib。"""

    def __init__(
        self,
        get_json=None,
        timeout=DEFAULT_TIMEOUT_SEC,
        switch_after=SWITCH_AFTER_FAILURES,
        urllib_runner=None,
        cancel_check=None,
        sleep=time.sleep,
    ):
        self._custom = get_json
        self.timeout = float(timeout)
        self.switch_after = max(1, int(switch_after))
        self._urllib = urllib_runner or _download_with_urllib
        spec = get_source('esri_wayback')
        self.referer = spec['referer']
        self.user_agent = spec['user_agent']
        self.channel = 'requests'
        self.consecutive_failures = 0
        self._lock = threading.Lock()
        self._session = None
        self.cancel_check = cancel_check
        self.sleep = sleep

    def _check_cancel(self):
        guard = _probe_request_guard.get()
        if guard is not None:
            guard()
        if self.cancel_check and self.cancel_check():
            raise TaskCancelledError('任务已取消')

    def get(self, url, params=None):
        self._check_cancel()
        if self._custom is not None:
            return self._custom(url, params)
        full = _with_query(url, params)
        last_error = None
        transport_attempts = 0
        status_attempts = 0
        use_backup = False
        transport_limit = max(3, self.switch_after)
        while True:
            self._check_cancel()
            try:
                data = (
                    self._fetch_urllib_bytes(full) if use_backup
                    else self._fetch_bytes(full)
                )
                text = data.decode('utf-8')
                payload = json.loads(text)
                if not isinstance(payload, dict) or payload.get('error'):
                    raise TileFetchError(f'Wayback 服务返回错误：{payload}')
                self._mark_success()
                return payload
            except (TaskCancelledError, _ProbeStopped):
                raise
            except TileFetchError as extra:
                last_error = extra
                if extra.not_found:
                    raise
                if int(getattr(extra, 'status_code', 0) or 0) in STATUS_RETRY_CODES:
                    # 上游间歇性 403：只在本请求内做有界重试，且不计入
                    # 全局传输故障，避免把一个请求的失败放大到所有线程。
                    status_attempts += 1
                    if status_attempts >= STATUS_RETRY_TOTAL:
                        raise
                    # 403 可受客户端传输通道影响；备用通道仅用于本次请求。
                    use_backup = True
                    self._sleep_backoff(status_attempts - 1)
                    continue
                transport_attempts += 1
                self._note_failure()
                if transport_attempts > transport_limit:
                    raise
            except Exception as extra:
                last_error = extra
                transport_attempts += 1
                self._note_failure()
                if transport_attempts > transport_limit:
                    raise TileFetchError(
                        f'Wayback JSON 请求失败：{last_error}'
                    ) from last_error
            self._sleep_backoff(transport_attempts - 1)

    def _sleep_backoff(self, attempt):
        remaining = min(0.5 * (2 ** max(0, int(attempt))), 4.0)
        while remaining > 0:
            self._check_cancel()
            step = min(remaining, 0.1)
            self.sleep(step)
            remaining -= step

    def _session_get(self):
        import requests
        from requests.adapters import HTTPAdapter

        with self._lock:
            if self._session is None:
                sess = requests.Session()
                adapter = HTTPAdapter(
                    pool_connections=4, pool_maxsize=8, max_retries=0,
                )
                sess.mount('http://', adapter)
                sess.mount('https://', adapter)
                sess.headers.update({
                    'User-Agent': self.user_agent,
                    'Referer': self.referer,
                    'Accept': 'application/json,text/plain,*/*',
                })
                self._session = sess
            return self._session

    def _fetch_bytes(self, url):
        with self._lock:
            channel = self.channel
        if channel == 'urllib':
            return self._fetch_urllib_bytes(url)
        try:
            response = self._session_get().get(url, timeout=self.timeout)
        except TaskCancelledError:
            raise
        except Exception as extra:
            raise TileFetchError(f'网络请求失败：{extra}') from extra
        status = int(response.status_code)
        if status == 404:
            raise TileFetchError('HTTP 404', status_code=404, not_found=True)
        if status >= 400:
            raise TileFetchError(f'HTTP {status}', status_code=status)
        return response.content or b''

    def _fetch_urllib_bytes(self, url):
        kwargs = {
            'timeout': self.timeout,
            'referer': self.referer,
            'user_agent': self.user_agent,
        }
        # 备用通道会排队等进程级信号量；把取消检查带过去，
        # 任务被取消时等待中的请求能立刻退出，而不是干等到超时。
        cancel_check = (
            self._check_cancel if _probe_request_guard.get() is not None
            else self.cancel_check
        )
        if cancel_check is not None and _accepts_cancel_check(
            self._urllib
        ):
            kwargs['cancel_check'] = cancel_check
        return self._urllib(url, **kwargs)


    def _note_failure(self):
        with self._lock:
            self.consecutive_failures += 1
            if (
                self.channel == 'requests'
                and self.consecutive_failures >= self.switch_after
            ):
                self.channel = 'urllib'

    def _mark_success(self):
        with self._lock:
            self.consecutive_failures = 0


def _with_query(url, params):
    if not params:
        return url
    sep = '&' if '?' in url else '?'
    return url + sep + urlencode(params, safe=',')


class _ProbeStopped(Exception):
    """本次探测内部停止信号。

    与 TaskCancelledError 区分开：它只表示“本轮探测已经失败，排队中的任务
    别再发请求了”，不能用来替代真正的失败向上冒泡。
    """


class _StopGuardedClient:
    """在调用者传入的 client 外套一层停止闸。

    只代理 get()，并把其它属性转发给原对象—— **不修改**原 client 的
    任何属性（channel / consecutive_failures / cancel_check 都保持原样），
    避免探测过程污染调用方复用的客户端。
    """

    def __init__(self, client, guard):
        self._client = client
        self._guard = guard

    def get(self, url, params=None):
        self._guard()
        token = _probe_request_guard.set(self._guard)
        try:
            if params is None:
                return self._client.get(url)
            return self._client.get(url, params)
        finally:
            _probe_request_guard.reset(token)

    def __getattr__(self, name):
        return getattr(self._client, name)


def load_catalog(client=None, cache_path=None, now=None):
    """全量发布目录。磁盘缓存 24 小时。"""
    global _catalog_mem
    now = time.time() if now is None else float(now)
    path = Path(cache_path) if cache_path else default_catalog_cache_path()
    with _cache_lock:
        mem = _catalog_mem
    if mem is not None and now - mem[0] < CATALOG_TTL_SEC:
        return mem[1]
    if path.is_file():
        try:
            cached = json.loads(path.read_text(encoding='utf-8'))
            fetched_at = float(cached.get('fetched_at') or 0)
            releases = {
                int(key): value
                for key, value in (cached.get('releases') or {}).items()
            }
            if now - fetched_at < CATALOG_TTL_SEC and releases:
                with _cache_lock:
                    _catalog_mem = (fetched_at, releases)
                return releases
        except (OSError, TypeError, ValueError, json.JSONDecodeError):
            pass
    client = client or JsonClient()
    raw = client.get(WAYBACK_CONFIG_URL)
    releases = normalize_catalog(raw)
    if not releases:
        raise TileFetchError('Wayback 发布目录无有效档期，请稍后重试')
    payload = {
        'fetched_at': now,
        'releases': {str(key): value for key, value in releases.items()},
    }
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix('.json.tmp')
        tmp.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding='utf-8'
        )
        tmp.replace(path)
    except OSError:
        pass
    with _cache_lock:
        _catalog_mem = (now, releases)
    return releases


def _metadata_url(release, aliases, catalog):
    for key in (release, *aliases):
        rec = catalog.get(int(key))
        if rec and rec.get('metadata_url'):
            return rec['metadata_url']
    return None


def _identify_params(lon, lat, delta=IDENTIFY_DELTA):
    geometry = json.dumps(
        {'x': lon, 'y': lat, 'spatialReference': {'wkid': 4326}},
        separators=(',', ':'),
    )
    return {
        'f': 'json',
        'tolerance': 2,
        'returnGeometry': 'false',
        'imageDisplay': '256,256,96',
        'geometry': geometry,
        'geometryType': 'esriGeometryPoint',
        'sr': 4326,
        'mapExtent': (
            f'{lon - delta},{lat - delta},{lon + delta},{lat + delta}'
        ),
        'layers': 'all',
    }


def merge_by_capture_date(records):
    """同一成像日期只保留发布日期最新的一条，其余并入 aliases。"""
    dated = []
    undated = []
    for rec in records:
        if rec.get('capture_date'):
            dated.append(rec)
        else:
            undated.append(rec)
    groups = OrderedDict()
    for rec in dated:
        key = rec['capture_date']
        if key not in groups:
            groups[key] = rec
            continue
        current = groups[key]
        newer = (rec.get('release_date') or '') > (current.get('release_date') or '')
        keep, drop = (rec, current) if newer else (current, rec)
        aliases = set(keep.get('aliases') or [])
        aliases.add(int(drop['release']))
        aliases.update(int(a) for a in (drop.get('aliases') or []))
        aliases.discard(int(keep['release']))
        keep = dict(keep)
        keep['aliases'] = sorted(aliases)
        groups[key] = keep
    merged = list(groups.values()) + undated
    merged.sort(
        key=lambda item: (
            item.get('capture_date') or '',
            item.get('release_date') or '',
            int(item['release']),
        ),
        reverse=True,
    )
    return merged

def _release_order(catalog):
    """按发布日期从新到旧排序；缺日期的档期排在最后（视为最旧）。

    catalog 的键可能是 int（normalize_catalog 的结果）或 str（原始配置），
    两种都要能取到发布日期，否则整个变更链会退化成按发布号排序。
    """
    def _row(release):
        row = catalog.get(int(release))
        if row is None:
            row = catalog.get(str(release))
        return row or {}

    return sorted(
        (int(release) for release in catalog),
        key=lambda release: (
            _row(release).get('release_date') or '',
            int(release),
        ),
        reverse=True,
    )


def _next_older(release, order, position):
    """发布日期序列中比 release 更旧的紧邻档期；没有则 None。"""
    index = position.get(int(release))
    if index is None or index + 1 >= len(order):
        return None
    return order[index + 1]


def _walk_change_chain(order, position, fetch_canonical):
    """官方按发布日期回溯的变更链。

    从发布日期最新的档期开始；tilemap 的 valid/data/select 决定 canonical；
    再查询 canonical 在发布日期序列中的前一历史档期，直到 data0 或无更旧档期。
    canonical 不在目录时，保守地从当前查询档期逐档向旧回退，避免遗漏可探测历史。
    任何循环、非法前向跳转或超长链都明确失败，绝不返回部分结果。
    """
    if not order:
        return []
    steps = []
    seen = set()
    current = order[0]
    while current is not None:
        if int(current) in seen:
            raise TileFetchError(
                f'Wayback 变更链出现循环：档期 {current} 被重复查询'
            )
        seen.add(int(current))
        if len(steps) >= CHAIN_MAX_STEPS:
            raise TileFetchError('Wayback 变更链过长，疑似上游数据异常')
        canonical = fetch_canonical(current)
        if canonical is None:
            break
        steps.append((int(current), int(canonical)))
        next_release = _next_older(canonical, order, position)
        if next_release is None and int(canonical) not in position:
            # canonical 缺失目录：无法按日期定位，保守逐档向旧回退。
            next_release = _next_older(current, order, position)
        if next_release is None:
            break
        if int(next_release) in seen:
            raise TileFetchError(
                f'Wayback 变更链出现循环：档期 {next_release} 被重复查询'
            )
        if position[int(next_release)] <= position[int(current)]:
            raise TileFetchError(
                f'Wayback 变更链出现非法前向跳转：{current} -> {next_release}'
            )
        current = next_release
    return steps


def detect_local_updates(
    lon, lat, zoom=PROBE_ZOOM, get_json=None, workers=8,
    cancel_check=None, cache_path=None, client=None,
):
    """按点位探测本地有变化的 Wayback 档期，带成像元数据。"""
    try:
        lon = float(lon)
        lat = float(lat)
    except (TypeError, ValueError) as extra:
        raise ValidationError('探测需要 lon/lat') from extra
    zoom = int(zoom)
    tile = lonlat_to_tile(lon, lat, zoom)
    # The tile coverage is shared, but identify metadata is specific to the
    # requested point and can differ within the same tile.
    lru_key = (zoom, tile.x, tile.y, lon, lat)
    with _cache_lock:
        if lru_key in _tilemap_lru:
            _tilemap_lru.move_to_end(lru_key)
            return list(_tilemap_lru[lru_key])

    # 本次调用的内部停止事件：任一环节失败后置位，保证排队中的任务
    # 不再向服务端发起新请求（已经发出去的请求只能靠各自的超时上界收尾）。
    stop_event = threading.Event()

    def _cancelled():
        if stop_event.is_set():
            raise _ProbeStopped('本次探测已停止')
        if cancel_check is not None and cancel_check():
            raise TaskCancelledError('任务已取消')

    client = client or JsonClient(get_json=get_json, cancel_check=cancel_check)
    # 调用者传入的 client 保持原样：只在外层加一道停止闸，不改它的内部状态。
    client = _StopGuardedClient(client, _cancelled)
    try:
        catalog = load_catalog(client=client, cache_path=cache_path)
    except BaseException:
        stop_event.set()
        raise
    if not catalog:
        stop_event.set()
        raise ValidationError('Wayback 发布目录为空')

    _cancelled()
    order = _release_order(catalog)
    position = {int(release): index for index, release in enumerate(order)}

    def _one_tilemap(release):
        _cancelled()
        url = TILEMAP_URL.format(
            release=int(release), z=zoom, y=tile.y, x=tile.x,
        )
        try:
            payload = client.get(url, {'f': 'json'})
            data = payload.get('data') if isinstance(payload, dict) else None
            if (
                not isinstance(payload, dict)
                or payload.get('valid') is not True
                or payload.get('error')
                or not isinstance(data, list)
                or len(data) != 1
                or type(data[0]) is not int
                or data[0] not in (0, 1)
            ):
                raise TileFetchError(
                    f'档期 {release} 的 tilemap 响应格式无效：{payload!r}'
                )
            selected = payload.get('select')
            if selected is not None and (
                not isinstance(selected, list)
                or len(selected) > 1
                or (selected and (
                    type(selected[0]) is not int or selected[0] <= 0
                ))
            ):
                raise TileFetchError(
                    f'档期 {release} 的 tilemap select 响应格式无效：{selected!r}'
                )
            return classify_tilemap(int(release), payload)
        except TaskCancelledError:
            raise
        except TileFetchError as exc:
            raise _clone_tile_fetch_error(
                f'档期 {release} 的瓦片覆盖探测失败'
                f'（z={zoom} x={tile.x} y={tile.y}）：{exc}',
                exc,
            ) from exc

    workers = max(1, min(int(workers), 16))

    def _parallel(function, arguments):
        pool = ThreadPoolExecutor(max_workers=workers)
        pending = {}
        iterator = iter(arguments)
        try:
            while True:
                if stop_event.is_set():
                    break
                _cancelled()
                while len(pending) < workers:
                    args = next(iterator, None)
                    if args is None:
                        break
                    pending[pool.submit(function, *args)] = time.monotonic()
                if not pending:
                    break
                completed, _ = wait(pending, timeout=0.1, return_when=FIRST_COMPLETED)
                if any(time.monotonic() - started > 240 for started in pending.values()):
                    raise TileFetchError('Wayback 探测超时，请稍后重试')
                for future in completed:
                    pending.pop(future)
                    if future.cancelled():
                        continue
                    try:
                        value = future.result()
                    except _ProbeStopped:
                        # 停止信号：默默丢弃，真正的失败会从上一次消费中冒出。
                        continue
                    yield value
        except BaseException:
            # 失败即置位：已经拿到线程但还没发请求的任务会被 _cancelled() 拦住。
            stop_event.set()
            raise
        finally:
            for future in pending:
                future.cancel()
            pool.shutdown(wait=False, cancel_futures=True)

    try:
        steps = _walk_change_chain(order, position, _one_tilemap)
    except BaseException:
        stop_event.set()
        raise

    groups = {}
    for queried, canonical in steps:
        item = groups.setdefault(
            canonical, {'release': canonical, 'aliases': set()}
        )
        if int(queried) != int(canonical):
            item['aliases'].add(int(queried))

    if not groups:
        records = []
        with _cache_lock:
            _tilemap_lru[lru_key] = records
            _tilemap_lru.move_to_end(lru_key)
            while len(_tilemap_lru) > TILEMAP_LRU_MAX:
                _tilemap_lru.popitem(last=False)
        return records

    def _one_identify(canonical, aliases):
        _cancelled()
        meta_url = _metadata_url(canonical, aliases, catalog)
        info = {
            'release': int(canonical),
            'release_date': (catalog.get(int(canonical)) or {}).get('release_date'),
            'aliases': sorted(int(a) for a in aliases),
            'capture_date': None,
            'provider': None,
            'product': None,
            'sensor': None,
            'src_res_m': None,
            'max_zoom': None,
        }
        catalog_row = catalog.get(int(canonical))
        if catalog_row:
            info['release_date'] = catalog_row.get('release_date')
        if not meta_url:
            return info
        try:
            payload = client.get(
                f'{meta_url}/identify', _identify_params(lon, lat),
            )
        except TaskCancelledError:
            raise
        except TileFetchError as exc:
            info['warning'] = f'档期 {canonical} 元数据获取失败：{exc}'
            return info
        info.update(metadata_from_identify(payload))
        if not info.get('release_date') and catalog_row:
            info['release_date'] = catalog_row.get('release_date')
        return info

    records = []
    records.extend(_parallel(
        _one_identify,
        ((canonical, item['aliases']) for canonical, item in groups.items()),
    ))

    records = merge_by_capture_date(records)
    if not any(record.get('warning') for record in records):
        with _cache_lock:
            _tilemap_lru[lru_key] = list(records)
            _tilemap_lru.move_to_end(lru_key)
            while len(_tilemap_lru) > TILEMAP_LRU_MAX:
                _tilemap_lru.popitem(last=False)
    return records
