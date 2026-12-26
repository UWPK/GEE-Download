"""瓦片下载的 ROI / 点位解析。不依赖 Earth Engine 的路径可在未登录时使用。"""

from __future__ import annotations

import csv
import io
import math
import re
from pathlib import Path

from config import Config
from utils.exceptions import ROIError, ValidationError
from utils.naming import sanitize_filename, to_pinyin

# 与原谷歌脚本 parse_coordinate 同一套分隔符
_DMS_PATTERN = re.compile(
    r"([+-]?\d+\.?\d*)\s*[°度]\s*([\d.]+)?\s*['′分]?\s*([\d.]+)?\s*[\"″秒]?"
)


def parse_coordinate(coord_str):
    """十进制或度分秒 → float。"""
    if isinstance(coord_str, (int, float)):
        return float(coord_str)
    text = str(coord_str).strip()
    if not text:
        raise ValidationError('坐标为空')
    try:
        return float(text)
    except ValueError:
        pass
    match = _DMS_PATTERN.match(text)
    if not match:
        raise ValidationError(f'无法解析坐标格式: {coord_str}')
    degrees = float(match.group(1))
    minutes = float(match.group(2)) if match.group(2) else 0.0
    seconds = float(match.group(3)) if match.group(3) else 0.0
    decimal = abs(degrees) + minutes / 60.0 + seconds / 3600.0
    if match.group(1).startswith('-'):
        decimal = -decimal
    direction = text[-1].upper() if text[-1:].isalpha() else ''
    if direction in ('S', 'W'):
        decimal = -abs(decimal)
    elif direction in ('N', 'E'):
        decimal = abs(decimal)
    return decimal


def parse_bbox_input(bbox):
    """接受 'w,s,e,n' 字符串、长度为 4 的序列，或 west/south/east/north 字典。"""
    if bbox is None or bbox == '':
        raise ValidationError('缺少 bbox')
    if isinstance(bbox, dict):
        try:
            parts = [bbox['west'], bbox['south'], bbox['east'], bbox['north']]
        except KeyError as exc:
            raise ValidationError('bbox 字典须含 west/south/east/north') from exc
    elif isinstance(bbox, str):
        parts = [p.strip() for p in bbox.replace(';', ',').split(',')]
        if len(parts) != 4:
            raise ValidationError('边界框格式错误，应为: lon_min,lat_min,lon_max,lat_max')
    elif isinstance(bbox, (list, tuple)):
        if len(bbox) != 4:
            raise ValidationError('bbox 须为 4 个数：西、南、东、北')
        parts = list(bbox)
    else:
        raise ValidationError('无法识别的 bbox')
    west = parse_coordinate(parts[0])
    south = parse_coordinate(parts[1])
    east = parse_coordinate(parts[2])
    north = parse_coordinate(parts[3])
    if west >= east:
        raise ValidationError(f'经度范围错误: 西 ({west}) >= 东 ({east})')
    if south >= north:
        raise ValidationError(f'纬度范围错误: 南 ({south}) >= 北 ({north})')
    if not (-180.0 <= west < east <= 180.0):
        raise ValidationError('经度须满足 -180 <= 西 < 东 <= 180，不处理跨 180° 经线')
    if not (-85.0511287798066 <= south < north <= 85.0511287798066):
        raise ValidationError('纬度超出 Web Mercator 范围')
    return west, south, east, north


def _iter_lonlat(obj):
    if isinstance(obj, dict):
        geo_type = obj.get('type')
        if geo_type == 'FeatureCollection':
            for feat in obj.get('features') or []:
                yield from _iter_lonlat(feat)
        elif geo_type == 'Feature':
            yield from _iter_lonlat(obj.get('geometry') or {})
        elif 'coordinates' in obj:
            yield from _iter_lonlat(obj.get('coordinates'))
        elif 'west' in obj and 'south' in obj:
            yield parse_coordinate(obj['west']), parse_coordinate(obj['south'])
            yield parse_coordinate(obj['east']), parse_coordinate(obj['north'])
        return
    if isinstance(obj, (list, tuple)):
        if (
            len(obj) >= 2
            and isinstance(obj[0], (int, float, str))
            and isinstance(obj[1], (int, float, str))
            and not isinstance(obj[0], (list, tuple, dict))
        ):
            yield parse_coordinate(obj[0]), parse_coordinate(obj[1])
            return
        for item in obj:
            yield from _iter_lonlat(item)


def geojson_bounds(geojson):
    try:
        from shapely.geometry import shape
        from shapely.ops import unary_union

        if not isinstance(geojson, dict):
            raise ValidationError('GeoJSON 无效')
        geo_type = geojson.get('type')
        if geo_type == 'FeatureCollection':
            geoms = []
            for feat in geojson.get('features') or []:
                geom = feat.get('geometry') if isinstance(feat, dict) else None
                if geom:
                    geoms.append(shape(geom))
            if not geoms:
                raise ValidationError('GeoJSON FeatureCollection 为空')
            bounds = unary_union(geoms).bounds
        elif geo_type == 'Feature':
            geom = geojson.get('geometry')
            if not geom:
                raise ValidationError('GeoJSON Feature 缺少 geometry')
            bounds = shape(geom).bounds
        else:
            bounds = shape(geojson).bounds
        return parse_bbox_input(list(bounds))
    except ValidationError:
        raise
    except Exception:
        coords = list(_iter_lonlat(geojson))
        if not coords:
            raise ValidationError('GeoJSON 中没有可用坐标')
        lons = [c[0] for c in coords]
        lats = [c[1] for c in coords]
        return parse_bbox_input((min(lons), min(lats), max(lons), max(lats)))


def shapefile_bounds(path):
    shp_path = Path(path)
    if not shp_path.exists():
        raise ValidationError(f'Shapefile 不存在: {path}')
    try:
        import geopandas as gpd
    except Exception as exc:
        raise ValidationError(f'读取 Shapefile 需要 geopandas：{exc}') from exc
    gdf = gpd.read_file(str(shp_path))
    if gdf.empty:
        raise ValidationError('Shapefile 为空')
    if gdf.crs is not None:
        try:
            if gdf.crs.to_epsg() != 4326:
                gdf = gdf.to_crs(epsg=4326)
        except Exception:
            gdf = gdf.to_crs(epsg=4326)
    minx, miny, maxx, maxy = gdf.total_bounds
    return parse_bbox_input((minx, miny, maxx, maxy))


WINDOW_LAT_M_PER_DEG = 110540.0
WINDOW_LON_M_PER_DEG = 111320.0
MAX_POINTS = 2000
MAX_WINDOW_M = 50000.0
_ID_ALIASES = (
    'id', 'point_id', 'pointid', 'name', 'site', '编号', '点名', '名称', '站点',
)
_LON_ALIASES = (
    'lon', 'lng', 'long', 'longitude', 'x', '经度', 'lonwgs84',
)
_LAT_ALIASES = (
    'lat', 'latitude', 'y', '纬度', 'latwgs84',
)
_ZOOM_ALIASES = ('zoom', 'z', '层级', 'level')
_SIZE_ALIASES = (
    'size_m', 'sizem', 'window_m', 'windowm', 'window', 'size',
    '窗口', '边长',
)


def _norm_col(name):
    text = str(name or '').strip().lower()
    return text.replace(' ', '').replace('_', '').replace('-', '')


def _find_column(columns, aliases):
    normalized = [_norm_col(col) for col in columns]
    alias_set = {_norm_col(item) for item in aliases}
    for index, key in enumerate(normalized):
        if key in alias_set:
            return index
    return None


def _value_by_alias(item, aliases):
    """按别名优先级从单条点对象取值；lon / longitude 可混用。"""
    index = {_norm_col(key): value for key, value in item.items()}
    for alias in aliases:
        key = _norm_col(alias)
        if key in index:
            return index[key]
    return None


def _point_file_id(raw_id):
    """ASCII 点名保留大小写；中文转拼音后再做文件名清洗。"""
    text = str(raw_id or '').strip() or 'pt'
    if any(ord(ch) > 127 for ch in text):
        text = to_pinyin(text) or 'pt'
    return sanitize_filename(text) or 'pt'


def _cell(row, index):
    if index is None or index < 0 or index >= len(row):
        return None
    value = row[index]
    if value is None:
        return None
    try:
        if value != value:  # NaN
            return None
    except Exception:
        pass
    text = str(value).strip()
    if not text or text.lower() in ('nan', 'none', 'null', 'nat'):
        return None
    return text


def window_bbox(lon, lat, size_m):
    """以点为中心、边长 size_m 米的 WGS84 方形窗口。"""
    size_m = float(size_m)
    if size_m <= 0:
        raise ValidationError('窗口边长必须大于 0')
    if size_m > MAX_WINDOW_M:
        raise ValidationError(f'窗口边长不能超过 {int(MAX_WINDOW_M)} 米')
    dlat = size_m / WINDOW_LAT_M_PER_DEG
    cos_lat = math.cos(math.radians(lat))
    if abs(cos_lat) < 1e-6:
        raise ValidationError('纬度过近极地，无法计算经度窗口')
    dlon = size_m / (WINDOW_LON_M_PER_DEG * abs(cos_lat))
    return parse_bbox_input((
        lon - dlon / 2.0,
        lat - dlat / 2.0,
        lon + dlon / 2.0,
        lat + dlat / 2.0,
    ))


def _decode_csv_bytes(data):
    for encoding in ('utf-8-sig', 'utf-8', 'gbk'):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode('utf-8', errors='replace')


def _parse_csv_text(text):
    sample = (text or '')[:4096]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=',\t;')
    except csv.Error:
        dialect = csv.excel
    rows = list(csv.reader(io.StringIO(text), dialect))
    if not rows:
        raise ValidationError('CSV 为空')
    header = [str(item).strip() for item in rows[0]]
    body = [list(row) for row in rows[1:] if any(str(cell).strip() for cell in row)]
    return header, body


def _read_excel(path):
    try:
        import pandas as pd
    except Exception as extra:
        raise ValidationError(f'读取 Excel 需要 pandas：{extra}') from extra
    try:
        frame = pd.read_excel(path)
    except Exception as extra:
        raise ValidationError(f'无法读取 Excel：{extra}') from extra
    if frame.empty:
        raise ValidationError('Excel 为空')
    columns = [str(col) for col in frame.columns]
    body = []
    for rec in frame.itertuples(index=False, name=None):
        row = []
        for value in rec:
            if value is None:
                row.append(None)
            elif isinstance(value, float) and value != value:
                row.append(None)
            else:
                row.append(value)
        if any(item not in (None, '') for item in row):
            body.append(row)
    return columns, body


def _unique_point_id(raw_id, used):
    base = _point_file_id(raw_id)
    candidate = base
    suffix = 2
    while candidate.lower() in used:
        candidate = f'{base}_{suffix}'
        suffix += 1
    used.add(candidate.lower())
    return candidate


def _targets_from_table(columns, body, default_window_m, default_zoom=None):
    if len(body) > MAX_POINTS:
        raise ValidationError(f'点位过多（{len(body)}），上限 {MAX_POINTS}')
    lon_i = _find_column(columns, _LON_ALIASES)
    lat_i = _find_column(columns, _LAT_ALIASES)
    if lon_i is None or lat_i is None:
        raise ValidationError(
            '点位表缺少经纬度列（lon/lng/longitude/经度 与 lat/latitude/纬度）'
        )
    id_i = _find_column(columns, _ID_ALIASES)
    zoom_i = _find_column(columns, _ZOOM_ALIASES)
    size_i = _find_column(columns, _SIZE_ALIASES)
    warnings = []
    skipped = []
    targets = []
    used_ids = set()
    for offset, row in enumerate(body, start=2):
        lon_raw = _cell(row, lon_i)
        lat_raw = _cell(row, lat_i)
        if lon_raw is None or lat_raw is None:
            skipped.append({'row': offset, 'reason': '缺少经度或纬度'})
            continue
        try:
            lon = parse_coordinate(lon_raw)
            lat = parse_coordinate(lat_raw)
        except ValidationError as extra:
            skipped.append({'row': offset, 'reason': extra.message})
            continue
        size_raw = _cell(row, size_i)
        try:
            size_m = float(size_raw) if size_raw is not None else float(default_window_m)
        except (TypeError, ValueError):
            skipped.append({'row': offset, 'reason': '窗口边长不是数字'})
            continue
        zoom_raw = _cell(row, zoom_i)
        zoom = None
        if zoom_raw is not None:
            try:
                zoom = int(float(zoom_raw))
            except (TypeError, ValueError, OverflowError):
                skipped.append({'row': offset, 'reason': '层级不是整数'})
                continue
        elif default_zoom not in (None, ''):
            try:
                zoom = int(default_zoom)
            except (TypeError, ValueError):
                zoom = None
        raw_id = _cell(row, id_i) or f'P{offset - 1:03d}'
        point_id = _unique_point_id(raw_id, used_ids)
        if point_id.lower() != _point_file_id(raw_id).lower():
            warnings.append(f'第 {offset} 行点位 id 重复，已重命名为 {point_id}')
        try:
            bbox = window_bbox(lon, lat, size_m)
        except ValidationError as extra:
            skipped.append({'row': offset, 'reason': extra.message})
            continue
        extra = {'lon': lon, 'lat': lat, 'size_m': size_m}
        if zoom is not None:
            extra['zoom'] = zoom
        targets.append(_target(point_id, bbox, raw_id, extra))
    if len(body) > 100:
        warnings.append(f'共 {len(body)} 行，请确认瓦片预算')
    if skipped:
        warnings.append(f'{len(skipped)} 个点位已跳过')
    if not targets:
        raise ValidationError('没有可下载的点位，请检查经纬度列与坐标范围')
    return {
        'targets': targets,
        'skipped': skipped,
        'warnings': warnings,
    }


def _dicts_to_table(points):
    if not isinstance(points, (list, tuple)) or not points:
        raise ValidationError('points 须为非空列表')
    columns = ['lon', 'lat', 'id', 'zoom', 'size_m']
    body = []
    for item in points:
        if not isinstance(item, dict):
            raise ValidationError('points 每一项须为对象')
        body.append([
            _value_by_alias(item, _LON_ALIASES),
            _value_by_alias(item, _LAT_ALIASES),
            _value_by_alias(item, _ID_ALIASES),
            _value_by_alias(item, _ZOOM_ALIASES),
            _value_by_alias(item, _SIZE_ALIASES),
        ])
    return columns, body


def parse_points_payload(payload):
    """解析 CSV / Excel / 内嵌列表，返回 targets / skipped / warnings。"""
    payload = payload or {}
    default_window = payload.get('window_size_m')
    if default_window in (None, ''):
        default_window = getattr(Config, 'TILE_DEFAULT_WINDOW_M', 600)
    try:
        default_window = float(default_window)
    except (TypeError, ValueError) as extra:
        raise ValidationError('window_size_m 必须是数字') from extra
    if default_window <= 0:
        raise ValidationError('窗口边长必须大于 0')
    default_zoom = payload.get('zoom')
    if payload.get('points'):
        columns, body = _dicts_to_table(payload.get('points'))
        return _targets_from_table(columns, body, default_window, default_zoom)
    path = (
        payload.get('points_csv')
        or payload.get('points_file')
        or ''
    )
    path = str(path).strip()
    csv_text = payload.get('csv_text')
    if path:
        file_path = Path(path)
        if not file_path.exists():
            raise ValidationError(f'点位文件不存在: {path}')
        suffix = file_path.suffix.lower()
        if suffix in ('.xlsx', '.xls', '.xlsm'):
            columns, body = _read_excel(file_path)
        else:
            columns, body = _parse_csv_text(_decode_csv_bytes(file_path.read_bytes()))
        return _targets_from_table(columns, body, default_window, default_zoom)
    if csv_text not in (None, ''):
        columns, body = _parse_csv_text(str(csv_text))
        return _targets_from_table(columns, body, default_window, default_zoom)
    raise ValidationError(
        '请提供点位文件（points_csv）、CSV 文本（csv_text）或 points 列表'
    )


def _gee_bounds(payload, logger=None):
    from services.roi_service import resolve_roi

    resolved = resolve_roi(payload, logger=logger, validate_geometry=True)
    geom = resolved.geometry()
    if geom is None:
        raise ROIError('GEE ROI 没有几何')
    info = geom.bounds().getInfo()
    return geojson_bounds(info)


def roi_requires_gee(payload):
    """本地 bbox / GeoJSON / shp / 点位不需要 GEE；省市县与资产需要。"""
    payload = payload or {}
    mode = (payload.get('mode') or 'roi').strip().lower()
    if mode == 'points':
        return False
    if _has_local_roi(payload):
        return False
    asset_id = (payload.get('asset_id') or '').strip()
    province = (payload.get('province') or '').strip()
    city = (payload.get('city') or '').strip()
    county = (payload.get('county') or '').strip()
    return bool(asset_id or province or city or county)


def _has_local_roi(payload):
    if payload.get('tile_bbox') not in (None, ''):
        return True
    if payload.get('bbox') not in (None, ''):
        return True
    if payload.get('bbox_input') not in (None, ''):
        return True
    if payload.get('geojson'):
        return True
    if (payload.get('local_shp') or '').strip():
        return True
    if payload.get('points'):
        return True
    if payload.get('csv_text') not in (None, ''):
        return True
    if (payload.get('points_csv') or payload.get('points_file') or '').strip():
        return True
    return False


def _target(target_id, bbox, label=None, extra=None):
    item = {
        'id': str(target_id),
        'bbox': tuple(bbox),
        'label': label or str(target_id),
    }
    if extra:
        item.update(extra)
    return item


def resolve_tile_targets(payload, gee_available=False, logger=None, report=None):
    """统一输出 [{'id', 'bbox', 'label'}, ...]。"""
    payload = payload or {}
    mode = (payload.get('mode') or 'roi').strip().lower()
    if mode == 'points':
        parsed = parse_points_payload(payload)
        if report is not None:
            report['skipped'] = parsed['skipped']
            report['warnings'] = parsed['warnings']
        return parsed['targets']
    if mode not in ('roi', 'range', ''):
        raise ValidationError(f'不支持的下载模式: {mode}')

    bbox_raw = payload.get('tile_bbox')
    if bbox_raw in (None, ''):
        bbox_raw = payload.get('bbox')
    if bbox_raw in (None, ''):
        bbox_raw = payload.get('bbox_input')

    if bbox_raw not in (None, ''):
        bbox = parse_bbox_input(bbox_raw)
        return [_target('bbox', bbox, '手绘/四至')]

    geojson = payload.get('geojson')
    if geojson:
        bbox = geojson_bounds(geojson)
        return [_target('geojson', bbox, 'GeoJSON')]

    local_shp = (payload.get('local_shp') or '').strip()
    if local_shp:
        bbox = shapefile_bounds(local_shp)
        name = Path(local_shp).stem
        return [_target(to_pinyin(name) or name, bbox, name)]

    asset_id = (payload.get('asset_id') or '').strip()
    province = (payload.get('province') or '').strip()
    city = (payload.get('city') or '').strip()
    county = (payload.get('county') or '').strip()
    if asset_id or province or city or county:
        if not gee_available:
            raise ValidationError(
                '省/市/县与 GEE 资产需要先完成 Earth Engine 登录；'
                '未登录时请用手绘、四至或本地 Shapefile'
            )
        bbox = _gee_bounds(payload, logger=logger)
        from services.roi_service import extract_region_name
        name = extract_region_name(payload)
        slug = to_pinyin(name) or 'region'
        return [_target(slug, bbox, name)]

    raise ValidationError(
        '请提供 ROI（四至、GeoJSON、本地 Shapefile，或登录后的省/市/县、GEE 资产）'
    )
