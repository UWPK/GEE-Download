"""在线瓦片下载执行器。不在 import 时加载 Earth Engine。"""

from __future__ import annotations

import os
from pathlib import Path

from config import Config
from services.params_service import parse_bool, parse_clamped_int
from services.tiles.mosaic import estimate_scene, write_tile_mosaic
from services.tiles.roi_bounds import resolve_tile_targets, roi_requires_gee
from services.tiles.sources import get_source
from services.tiles.wayback_catalog import detect_local_updates
from utils.exceptions import TaskCancelledError, ValidationError
from utils.naming import sanitize_filename, to_pinyin
from utils.run_log import write_run_log


DEFAULT_MAX_TILES = int(getattr(Config, 'TILE_MAX_TILES_PER_SCENE', 40000))
DEFAULT_WORKERS = int(getattr(Config, 'TILE_DEFAULT_WORKERS', 8))


def _emit(progress_callback, progress, message):
    if progress_callback:
        progress_callback(progress, message)


def _cancel_check(progress_callback):
    def _check():
        if progress_callback is None:
            return False
        checker = getattr(progress_callback, 'check_cancelled', None)
        if callable(checker):
            checker()
        return False
    return _check


def _meta_for(version, version_meta):
    if not version_meta or version is None:
        return {}
    for key in (version, str(version)):
        if key in version_meta and version_meta[key]:
            return version_meta[key]
    try:
        return version_meta.get(int(version)) or {}
    except (TypeError, ValueError):
        return {}


def _normalize_versions(payload, spec):
    """返回 (versions, version_meta)。versions 为 None 表示需要按点探测。"""
    if not spec['versioned']:
        return [None], {}
    raw = payload.get('versions')
    if raw is None:
        raw = payload.get('version')
    meta = {}
    for key, value in (payload.get('version_meta') or {}).items():
        try:
            meta[int(key)] = value
        except (TypeError, ValueError):
            pass
        meta[str(key)] = value
    if raw is None or raw == '':
        return None, meta
    items = list(raw) if isinstance(raw, (list, tuple)) else [raw]
    versions = []
    for item in items:
        if isinstance(item, dict):
            if item.get('release') is None:
                raise ValidationError('档期须含 release 编号')
            release = int(item['release'])
            versions.append(release)
            meta[release] = item
            meta[str(release)] = item
        else:
            versions.append(int(item))
    if not versions:
        return None, meta
    return versions, meta


def _output_root(payload, source_id, config_cls):
    subdir = getattr(config_cls, 'SUBDIR_TILES', Config.SUBDIR_TILES)
    custom = (payload.get('custom_download_path') or '').strip()
    if custom:
        base = os.path.join(custom, subdir)
    else:
        getter = getattr(config_cls, 'get_tiles_dir', None)
        base = getter() if callable(getter) else str(
            Path(config_cls.get_base_dir()) / subdir
        )
    return os.path.join(base, source_id)


def _safe_unit_id(region_id, fallback='roi'):
    """点位 id 已是文件名片段；仅对残留中文做拼音，避免把 P1 收成 p1。"""
    text = str(region_id or '').strip() or fallback
    if any(ord(ch) > 127 for ch in text):
        text = to_pinyin(text) or fallback
    return sanitize_filename(text) or fallback


def _unit_stem(region_id, source_id, zoom, capture_date=None, include_source=True):
    bits = [_safe_unit_id(region_id)]
    if include_source:
        bits.append(sanitize_filename(source_id))
    bits.append(f'z{int(zoom)}')
    if capture_date:
        bits.append(sanitize_filename(str(capture_date).replace('-', '')))
    return '_'.join(bits)


def _remap_progress(progress_callback, start, end):
    span = max(end - start, 1)

    def _inner(percent, message):
        local = max(0, min(100, int(percent)))
        mapped = start + (local / 100.0) * span
        _emit(progress_callback, mapped, message)

    return _inner


def _execute_tile_download(payload, deps, progress_callback=None):
    payload = payload or {}
    config_cls = deps.get('config_cls') or Config
    logger = deps.get('logger')
    write_fn = deps.get('write_tile_mosaic') or write_tile_mosaic
    estimate_fn = deps.get('estimate_scene') or estimate_scene

    source_id = (payload.get('source') or payload.get('source_id') or '').strip()
    if not source_id:
        raise ValidationError('请选择数据源')
    try:
        spec = get_source(source_id)
    except ValueError as extra:
        raise ValidationError(str(extra)) from extra

    zmin, zmax = spec['zoom_range']
    zoom = parse_clamped_int(
        payload.get('zoom', spec['default_zoom']),
        spec['default_zoom'], zmin, zmax, 'zoom',
    )
    workers = parse_clamped_int(
        payload.get('workers', DEFAULT_WORKERS),
        DEFAULT_WORKERS, 1, 16, 'workers',
    )
    requested = parse_clamped_int(
        payload.get('max_tiles_per_scene', DEFAULT_MAX_TILES),
        DEFAULT_MAX_TILES, 1, DEFAULT_MAX_TILES, 'max_tiles_per_scene',
    )
    max_tiles = min(requested, DEFAULT_MAX_TILES)
    keep_native = parse_bool(payload.get('keep_native'), False)
    allow_missing = parse_bool(payload.get('allow_missing'), False)
    resampling = (payload.get('resampling') or 'bilinear').strip().lower()
    if resampling not in ('bilinear', 'nearest', 'cubic'):
        raise ValidationError(f'不支持的重采样方式: {resampling}')

    gee_available = bool(deps.get('gee_initialized') or deps.get('processor'))
    if roi_requires_gee(payload) and not gee_available:
        raise ValidationError(
            '当前 ROI 需要 Earth Engine（省/市/县或资产），请先登录或改用手绘/四至/Shapefile'
        )

    _emit(progress_callback, 2, '正在解析点位…' if (payload.get('mode') or '') == 'points' else '正在解析 ROI…')
    targets = resolve_tile_targets(
        payload, gee_available=gee_available, logger=logger
    )
    versions, version_meta = _normalize_versions(payload, spec)
    if spec['versioned'] and not versions:
        _emit(progress_callback, 3, '正在探测 Wayback 档期…')
        detect = deps.get('detect_wayback_versions') or detect_local_updates
        west, south, east, north = targets[0]['bbox']
        records = detect(
            (west + east) / 2.0, (south + north) / 2.0, zoom=zoom,
        )
        if not records:
            raise ValidationError('该位置没有可用的 Wayback 档期')
        versions = []
        for rec in records:
            release = int(rec['release'])
            versions.append(release)
            version_meta[release] = rec
            version_meta[str(release)] = rec
    units = []
    for target in targets:
        try:
            base_zoom = int(target['zoom']) if target.get('zoom') not in (None, '') else zoom
        except (TypeError, ValueError):
            base_zoom = zoom
        base_zoom = max(zmin, min(zmax, base_zoom))
        for version in versions:
            meta = _meta_for(version, version_meta)
            if meta.get('warning'):
                raise ValidationError(
                    f"档期 {version} 的元数据尚未完整获取，请重新探测：{meta['warning']}"
                )
            unit_zoom = base_zoom
            max_z = meta.get('max_zoom') if meta else None
            if max_z:
                unit_zoom = min(unit_zoom, int(max_z))
            units.append({
                **target,
                'version': version,
                'zoom': unit_zoom,
                'capture_date': (meta or {}).get('capture_date'),
            })

    total_tiles = 0
    for unit in units:
        info = estimate_fn(unit['bbox'], source_id, unit['zoom'])
        unit['estimate'] = info
        total_tiles += info['tile_count']
        if info['tile_count'] > max_tiles:
            mb = info['uncompressed_bytes'] / (1024 * 1024)
            raise RuntimeError(
                f"单元 {unit['id']} 在层级 {unit['zoom']} 需要 {info['tile_count']} 个瓦片，"
                f'超过上限 {max_tiles}（约 {mb:.1f} MB 未压缩）。'
                '请降低层级、缩小范围，或减少勾选档期。'
            )
    if total_tiles > max_tiles:
        raise RuntimeError(
            f'本任务共 {total_tiles} 个瓦片，超过上限 {max_tiles}。'
            '请降低层级、缩小范围，或减少勾选档期。'
        )

    output_dir = _output_root(payload, source_id, config_cls)
    os.makedirs(output_dir, exist_ok=True)
    cache_dir = os.path.join(output_dir, '.tilecache')
    n_units = max(len(units), 1)
    n_points = len(targets)
    points_mode = (payload.get('mode') or '') == 'points'
    saved_files = []
    failed_units = []
    incomplete_units = []
    cancel_check = _cancel_check(progress_callback)

    if points_mode:
        start_msg = (
            f'共 {n_points} 个点位、{n_units} 个下载单元、{total_tiles} 个瓦片，开始下载'
        )
    else:
        start_msg = f'共 {n_units} 个单元、{total_tiles} 个瓦片，开始下载'
    _emit(progress_callback, 5, start_msg)

    for index, unit in enumerate(units):
        start = 5 + (index / n_units) * 90
        end = 5 + ((index + 1) / n_units) * 90
        capture = unit.get('capture_date')
        stem = _unit_stem(
            unit['id'], source_id, unit['zoom'], capture,
            include_source=not points_mode,
        )
        if unit.get('version') is not None:
            stem += f"_r{int(unit['version'])}"
        if points_mode:
            unit_dir = os.path.join(output_dir, _safe_unit_id(unit['id'], fallback='pt'))
            os.makedirs(unit_dir, exist_ok=True)
            out_path = os.path.join(unit_dir, stem + '.tif')
        else:
            out_path = os.path.join(output_dir, stem + '.tif')
        label = unit.get('label') or unit['id']
        try:
            _emit(
                progress_callback, start,
                f'已完成 {index}/{n_units} 个单元 · {label}',
            )
            extra = {
                'unit_id': unit['id'],
                'unit_label': label,
                'license_note': spec['license_note'],
            }
            if unit.get('version') is not None:
                extra['wayback_id'] = unit['version']
            if unit.get('capture_date'):
                extra['capture_date'] = unit['capture_date']
            manifest = write_fn(
                source_id,
                unit['bbox'],
                unit['zoom'],
                out_path,
                version=unit.get('version'),
                keep_native=keep_native,
                allow_missing=allow_missing,
                resampling=resampling,
                workers=workers,
                cancel_check=cancel_check,
                progress_callback=_remap_progress(progress_callback, start, end),
                extra_manifest=extra,
                cache_dir=cache_dir,
            )
            if (manifest or {}).get('missing_tiles'):
                incomplete_units.append({
                    'id': unit['id'], 'version': unit.get('version'),
                    'missing_tiles': manifest['missing_tiles'],
                })
            saved_files.append(out_path)
            json_path = str(Path(out_path).with_suffix('.json'))
            if os.path.isfile(json_path):
                saved_files.append(json_path)
            native_path = (manifest or {}).get('native_path')
            if native_path and os.path.isfile(native_path):
                saved_files.append(native_path)
        except TaskCancelledError:
            raise
        except Exception as exc:
            failed_units.append({
                'id': unit['id'],
                'version': unit.get('version'),
                'error': str(exc),
                'missing_tiles': getattr(exc, 'missing', []),
            })
            if logger:
                logger.warning('瓦片单元失败 %s: %s', unit['id'], exc)

    if not saved_files:
        detail = failed_units[0]['error'] if failed_units else '未产出文件'
        write_run_log(
            output_dir, stem if units else 'tiles', '在线影像下载失败',
            {'数据源': source_id, '失败单元': failed_units},
            saved_files=[], logger=logger,
        )
        raise RuntimeError(f'在线影像下载失败：{detail}')

    message = '在线影像下载完成'
    if failed_units:
        message = f'在线影像下载完成，{len(failed_units)} 个单元失败'
    if incomplete_units:
        message += f'，{len(incomplete_units)} 个单元存在缺图'

    write_run_log(
        output_dir, stem if units else 'tiles', '在线影像下载',
        {
            '数据源': {
                'id': source_id,
                '名称': spec['label'],
                '许可': spec['license_note'],
            },
            '范围': {
                '模式': payload.get('mode') or 'roi',
                '单元数': n_units,
                '层级': zoom,
                '瓦片总数': total_tiles,
            },
            '处理': {
                '重采样': resampling,
                '保留原始网格': keep_native,
                '允许缺图': allow_missing,
                '并发': workers,
            },
            '失败单元': failed_units or '(无)',
            '缺图单元': incomplete_units or '(无)',
        },
        saved_files=saved_files,
        logger=logger,
    )
    _emit(progress_callback, 100, message)
    return {
        'saved_files': saved_files,
        'output_dir': output_dir,
        'failed_units': failed_units,
        'incomplete_units': incomplete_units,
        'partial_failure': bool(failed_units or incomplete_units),
        'tile_count': total_tiles,
        'message': message,
    }
