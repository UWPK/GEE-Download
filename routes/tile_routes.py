"""在线瓦片影像 API：数据源、范围解析、预览、提交下载。"""

from __future__ import annotations

import base64
import io

from flask import Response, jsonify, request

from services.params_service import parse_bool, parse_clamped_int
from services.tiles.coord_transform import out_of_china, wgs84_to_gcj02
from services.tiles.fetcher import TileFetchError, TileFetcher
from services.tiles.mosaic import estimate_scene
from services.tiles.roi_bounds import (
    parse_bbox_input, parse_points_payload, resolve_tile_targets, roi_requires_gee,
)
from services.tiles.sources import get_source, list_sources
from services.tiles.tile_math import lonlat_to_tile, zoom_resolution
from services.tiles.wayback_catalog import detect_local_updates
from utils.exceptions import ValidationError


def _source_id_and_spec(data):
    source_id = (data.get('source') or data.get('source_id') or '').strip()
    if not source_id:
        raise ValidationError('请选择数据源')
    try:
        return source_id, get_source(source_id)
    except ValueError as extra:
        raise ValidationError(str(extra)) from extra


def register_tile_routes(
    app, task_store, handle_api_errors, config_cls,
    gee_initialized=None, logger=None,
):
    def _gee_ok():
        if gee_initialized is None:
            return False
        return bool(gee_initialized())

    @app.route('/api/tiles/sources', methods=['GET'])
    @handle_api_errors
    def tile_sources():
        return jsonify({'success': True, 'sources': list_sources()})

    @app.route('/api/tiles/resolve_bounds', methods=['POST'])
    @handle_api_errors
    def tile_resolve_bounds():
        data = request.json or {}
        source_id, spec = _source_id_and_spec(data)
        zmin, zmax = spec['zoom_range']
        zoom = parse_clamped_int(
            data.get('zoom', spec['default_zoom']),
            spec['default_zoom'], zmin, zmax, 'zoom',
        )
        if roi_requires_gee(data) and not _gee_ok():
            raise ValidationError(
                '省/市/县与 GEE 资产需要先完成 Earth Engine 登录'
            )
        report = {}
        targets = resolve_tile_targets(
            data, gee_available=_gee_ok(), logger=logger, report=report
        )
        versions = data.get('versions') or (
            [data['version']] if data.get('version') is not None else [None]
        )
        n_versions = len(versions) if spec['versioned'] else 1
        scenes = []
        total_tiles = 0
        total_bytes = 0
        for target in targets:
            target_zoom = parse_clamped_int(
                target.get('zoom', zoom), zoom, zmin, zmax, 'zoom',
            )
            info = estimate_scene(target['bbox'], source_id, target_zoom)
            count = info['tile_count'] * n_versions
            total_tiles += count
            total_bytes += info['uncompressed_bytes'] * n_versions
            scenes.append({
                'id': target['id'],
                'label': target.get('label') or target['id'],
                'bbox': list(target['bbox']),
                'zoom': target_zoom,
                'tile_count': info['tile_count'],
                'width_px': info['width_px'],
                'height_px': info['height_px'],
                'resolution_m': info['resolution_m'],
                'uncompressed_bytes': info['uncompressed_bytes'],
            })
        max_tiles = parse_clamped_int(
            data.get(
                'max_tiles_per_scene',
                getattr(config_cls, 'TILE_MAX_TILES_PER_SCENE', 40000),
            ),
            40000, 1, 40000, 'max_tiles_per_scene',
        )
        warnings = list(report.get('warnings') or [])
        if total_tiles > max_tiles:
            warnings.append(
                f'预估 {total_tiles} 个瓦片，超过上限 {max_tiles}，'
                '请降低层级、缩小范围或减少勾选档期'
            )
        center_lat = (targets[0]['bbox'][1] + targets[0]['bbox'][3]) / 2.0
        payload = {
            'success': True,
            'source': source_id,
            'zoom': zoom,
            'resolution_m': zoom_resolution(zoom, center_lat),
            'license_note': spec['license_note'],
            'targets': scenes,
            'tile_count': total_tiles,
            'uncompressed_bytes': total_bytes,
            'over_budget': total_tiles > max_tiles,
            'warnings': warnings,
            'gee_required': roi_requires_gee(data),
            'skipped': report.get('skipped') or [],
            'point_count': len(targets) if (data.get('mode') or '').lower() == 'points' else None,
        }
        return jsonify(payload)

    @app.route('/api/tiles/wayback/versions', methods=['POST'])
    @handle_api_errors
    def tile_wayback_versions():
        data = request.json or {}
        lon = data.get('lon')
        lat = data.get('lat')
        if lon is None or lat is None:
            bbox = data.get('bbox') or data.get('tile_bbox') or data.get('bbox_input')
            if bbox in (None, ''):
                if roi_requires_gee(data) and not _gee_ok():
                    raise ValidationError(
                        '省/市/县与 GEE 资产需要先完成 Earth Engine 登录'
                    )
                targets = resolve_tile_targets(
                    data, gee_available=_gee_ok(), logger=logger
                )
                west, south, east, north = targets[0]['bbox']
            else:
                west, south, east, north = parse_bbox_input(bbox)
            lon = (west + east) / 2.0
            lat = (south + north) / 2.0
        try:
            lon = float(lon)
            lat = float(lat)
        except (TypeError, ValueError) as extra:
            raise ValidationError('探测需要 lon/lat 或 bbox') from extra
        spec = get_source('esri_wayback')
        zmin, zmax = spec['zoom_range']
        zoom = parse_clamped_int(
            data.get('zoom', spec['default_zoom']),
            spec['default_zoom'], zmin, zmax, 'zoom',
        )
        try:
            records = detect_local_updates(lon, lat, zoom=zoom)
        except TileFetchError as extra:
            try:
                status = int(getattr(extra, 'status_code', 0) or 0)
            except (TypeError, ValueError):
                status = 0
            if logger is not None:
                logger.warning('Wayback 档期探测失败（HTTP %s）：%s', status or '未知', extra)
            if status == 403:
                message = (
                    'Wayback 上游拒绝访问（HTTP 403），可能是间歇性限流，'
                    '请稍后重试；已在本请求内做有限次重试仍未成功'
                )
            elif status:
                message = f'Wayback 上游错误（HTTP {status}），请稍后重试'
            else:
                message = f'Wayback 上游错误，请稍后重试：{extra}'
            return jsonify({
                'success': False,
                'error_code': 'WAYBACK_UPSTREAM_ERROR',
                'message': message,
            }), 502
        tile = lonlat_to_tile(lon, lat, zoom)
        return jsonify({
            'success': True,
            'lon': lon,
            'lat': lat,
            'zoom': zoom,
            'x': tile.x,
            'y': tile.y,
            'versions': records,
        })

    @app.route('/api/tiles/parse_points', methods=['POST'])
    @handle_api_errors
    def tile_parse_points():
        data = request.json or {}
        parsed = parse_points_payload(data)
        points = []
        for target in parsed['targets']:
            points.append({
                'id': target['id'],
                'label': target.get('label') or target['id'],
                'lon': target.get('lon'),
                'lat': target.get('lat'),
                'size_m': target.get('size_m'),
                'zoom': target.get('zoom'),
                'bbox': list(target['bbox']),
            })
        return jsonify({
            'success': True,
            'points': points,
            'skipped': parsed['skipped'],
            'warnings': parsed['warnings'],
            'point_count': len(points),
        })

    @app.route('/api/tiles/preview', methods=['POST'])
    @handle_api_errors
    def tile_preview():
        data = request.json or {}
        source_id, spec = _source_id_and_spec(data)
        try:
            lon = float(data.get('lon'))
            lat = float(data.get('lat'))
        except (TypeError, ValueError) as extra:
            raise ValidationError('preview 需要 lon/lat') from extra
        zmin, zmax = spec['zoom_range']
        zoom = parse_clamped_int(
            data.get('zoom', spec['default_zoom']),
            spec['default_zoom'], zmin, zmax, 'zoom',
        )
        version = data.get('version')
        if spec['versioned'] and version is None:
            raise ValidationError(f'{spec["label"]} 预览需要 version')
        index_lon, index_lat = lon, lat
        if spec['datum'] == 'gcj02' and not out_of_china(lon, lat):
            index_lon, index_lat = wgs84_to_gcj02(lon, lat)
        tile = lonlat_to_tile(index_lon, index_lat, zoom)
        fetcher = TileFetcher(source_id, version=version)
        image = fetcher.fetch_image(zoom, tile.x, tile.y)
        buf = io.BytesIO()
        image.save(buf, format='PNG')
        encoded = base64.b64encode(buf.getvalue()).decode('ascii')
        return jsonify({
            'success': True,
            'zoom': zoom,
            'x': tile.x,
            'y': tile.y,
            'image': f'data:image/png;base64,{encoded}',
            'license_note': spec['license_note'],
        })

    @app.route('/api/tiles/xyz/<source_id>/<int:z>/<int:x>/<int:y>', methods=['GET'])
    @handle_api_errors
    def tile_xyz(source_id, z, x, y):
        """Leaflet 预览瓦片。走 TileFetcher，带上与下载相同的 Referer / UA / 代理。"""
        try:
            spec = get_source(source_id)
        except ValueError as extra:
            raise ValidationError(str(extra)) from extra
        zmin, zmax = spec['zoom_range']
        if not (zmin <= z <= zmax):
            return Response(status=204)
        version = request.args.get('version')
        if spec['versioned']:
            if version in (None, ''):
                raise ValidationError(f'{spec["label"]} 预览需要 version')
            try:
                version = int(version)
            except (TypeError, ValueError) as extra:
                raise ValidationError('version 必须是整数') from extra
        else:
            version = None
        fetcher = TileFetcher(source_id, version=version)
        try:
            image = fetcher.fetch_image(z, x, y)
        except TileFetchError:
            return Response(status=204)
        buf = io.BytesIO()
        image.save(buf, format='PNG')
        resp = Response(buf.getvalue(), mimetype='image/png')
        resp.headers['Cache-Control'] = 'public, max-age=86400'
        return resp

    @app.route('/api/tiles/download', methods=['POST'])
    @handle_api_errors
    def tile_download():
        data = dict(request.json or {})
        source_id, spec = _source_id_and_spec(data)
        if roi_requires_gee(data) and not _gee_ok():
            raise ValidationError(
                '省/市/县与 GEE 资产需要先完成 Earth Engine 登录'
            )
        targets = resolve_tile_targets(
            data, gee_available=_gee_ok(), logger=logger
        )
        data['source'] = source_id
        data['mode'] = (data.get('mode') or 'roi').strip().lower() or 'roi'
        data['keep_native'] = parse_bool(data.get('keep_native'), False)
        data['allow_missing'] = parse_bool(data.get('allow_missing'), False)
        if data['mode'] == 'points':
            data['region_name'] = f'{len(targets)} 个点位'
        else:
            data['region_name'] = targets[0].get('label') or targets[0]['id']
        zmin, zmax = spec['zoom_range']
        data['zoom'] = parse_clamped_int(
            data.get('zoom', spec['default_zoom']),
            spec['default_zoom'], zmin, zmax, 'zoom',
        )
        if spec['versioned']:
            versions = data.get('versions')
            if not versions:
                raise ValidationError(f'{spec["label"]} 需要勾选至少一个发布档期')
            if isinstance(versions, list) and isinstance(versions[0], dict):
                normalized = []
                meta = {}
                for item in versions:
                    release = int(item['release'])
                    normalized.append(release)
                    meta[release] = item
                    meta[str(release)] = item
                data['versions'] = normalized
                data['version_meta'] = meta
        task_id = task_store.create_task('tile_download', data)
        return jsonify({
            'success': True,
            'task_id': task_id,
            'message': '下载任务已提交',
            'region_name': data['region_name'],
        })
