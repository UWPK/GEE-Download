from datetime import datetime, timezone

import ee
from flask import jsonify, request

from services.collection_ids import image_id_from_props
from services.roi_service import leaflet_bounds
from utils.exceptions import GEEException
from utils.performance import BatchOperations


def register_single_scene_routes(app, handle_api_errors, deps):
    exceptions = deps['exceptions']
    GEEAuthError = exceptions['GEEAuthError']
    GEEProcessError = exceptions['GEEProcessError']
    GEEDownloadError = exceptions['GEEDownloadError']
    ROIError = exceptions['ROIError']
    ValidationError = exceptions['ValidationError']

    def build_image_id(props):
        return image_id_from_props(props)

    def get_rgb_vis_params(satellite):
        if satellite == 'Sentinel-1':
            return {'min': -25, 'max': -5, 'bands': ['VV']}
        if satellite in ['HLSL30', 'HLSS30']:
            return {'min': 0.02, 'max': 0.18, 'bands': ['Red', 'Green', 'Blue'], 'gamma': 1.4}
        return {'min': 0, 'max': 0.3, 'bands': ['Red', 'Green', 'Blue']}

    @app.route('/api/search_images', methods=['POST'])
    @handle_api_errors
    def search_images():
        downloader = deps['downloader_getter']()
        processor = deps['processor_getter']()
        if not deps['gee_initialized']() or not downloader:
            raise GEEAuthError('GEE未初始化，请检查后端日志')

        data = request.json or {}
        deps['logger'].info(f'搜索影像: {data}')

        roi_obj = deps['get_roi_object'](data, processor, logger=deps['logger'])
        if not roi_obj:
            raise ROIError('请先定义区域')
        roi = roi_obj.geometry()

        start_date = data.get('start_date')
        end_date = data.get('end_date')
        satellites = data.get('satellites', [])
        if not satellites:
            sat = data.get('satellite')
            satellites = [sat] if sat else []
        max_cloud = int(data.get('max_cloud', 100))
        roi_cloud_free = data.get('roi_cloud_free', False)

        try:
            col = None
            for sat in satellites:
                current = downloader.search_images(roi, start_date, end_date, sat, max_cloud, roi_cloud_free)
                current = current.map(lambda img, sat=sat: ee.Image(img).set('satellite_type', sat))
                col = current if col is None else col.merge(current)

            deps['set_cached_collection'](col)
            results = []
            if col:
                listing = BatchOperations.get_collection_listing(
                    col.sort('system:time_start', False),
                    [
                        'system:time_start',
                        'CLOUD_COVER',
                        'CLOUD_COVERAGE',
                        'CLOUDY_PIXEL_PERCENTAGE',
                        'LANDSAT_PRODUCT_ID',
                        'PRODUCT_ID',
                        'PRODUCT_URI',
                        'system:index',
                        'satellite_type',
                        'system:id'
                    ],
                    limit=200
                )
                size = listing.get('count', 0)
                for props in listing.get('items', []):
                    ts = props.get('system:time_start', 0)
                    date_str = datetime.fromtimestamp(ts / 1000, tz=timezone.utc).strftime('%Y-%m-%d')
                    sys_id = build_image_id(props)
                    is_sentinel = 'COPERNICUS' in sys_id or sys_id.startswith('S2')
                    is_hls = '/HLS' in sys_id or 'HLSL30' in sys_id or 'HLSS30' in sys_id
                    if is_sentinel:
                        cloud = props.get('CLOUDY_PIXEL_PERCENTAGE')
                    elif is_hls:
                        cloud = props.get('CLOUD_COVERAGE')
                    else:
                        cloud = props.get('CLOUD_COVER')
                    pid = (
                        props.get('PRODUCT_ID')
                        or props.get('PRODUCT_URI')
                        or props.get('LANDSAT_PRODUCT_ID')
                        or sys_id.split('/')[-1]
                    )
                    results.append({'id': sys_id, 'date': date_str, 'cloud': round(cloud, 2) if cloud is not None else 0, 'pid': pid or 'Unknown'})
            else:
                size = 0
            return jsonify({'success': True, 'count': size, 'results': results})
        except GEEException:
            raise
        except Exception as exc:
            raise GEEProcessError(f'搜索失败: {str(exc)}')

    @app.route('/api/preview_single', methods=['POST'])
    @handle_api_errors
    def preview_single():
        downloader = deps['downloader_getter']()
        if not deps['gee_initialized']() or not downloader:
            raise GEEAuthError('GEE未初始化，请检查后端日志')

        data = request.json or {}
        ids = data.get('ids', [])
        if not ids and data.get('id'):
            ids = [data.get('id')]
        satellite = data.get('satellite')
        if not isinstance(ids, list) or not ids or not all(isinstance(item, str) and item.strip() for item in ids):
            raise ValidationError('请选择有效的影像')

        try:
            layers = []
            skipped = []
            footprints = []
            cached_collection = deps['get_cached_collection']()
            deps['logger'].info('preview_single: ids=%s, satellite=%s, cached_collection=%s',
                        ids, satellite, 'set' if cached_collection is not None else 'None')
            for image_id in ids:
                current_satellite = downloader._resolve_satellite(image_id, satellite)
                try:
                    raw_img, masked_img = downloader.get_preview_pair(image_id, current_satellite, cached_collection)
                except Exception as img_err:
                    # 用 exception 保留栈：原先只 warning，会把 S1 分支顺序错误、
                    # copyProperties 返回 Element 之类的结构性 bug 降级成
                    # 一句"影像被跳过"，日志里连栈都没有
                    deps['logger'].exception(
                        '预览单张影像失败，已跳过: image_id=%s satellite=%s err=%s',
                        image_id, current_satellite, img_err
                    )
                    skipped.append(image_id.split('/')[-1])
                    continue
                try:
                    footprints.append(ee.Image(image_id).geometry())
                except Exception:
                    footprints.append(None)
                date_label = image_id.split('/')[-1]
                vis_params = get_rgb_vis_params(current_satellite)
                raw_map = ee.Image(raw_img).getMapId(vis_params)
                layers.append({
                    'name': f'{date_label} [原始]',
                    'url': raw_map['tile_fetcher'].url_format,
                    'kind': 'single',
                    'layerGroup': 'single',
                })
                masked_map = ee.Image(masked_img).getMapId(vis_params)
                layers.append({
                    'name': f'{date_label} [去云]',
                    'url': masked_map['tile_fetcher'].url_format,
                    'kind': 'single',
                    'layerGroup': 'single',
                })
            for index, bounds in enumerate(leaflet_bounds(footprints)):
                layers[index * 2]['bounds'] = bounds
                layers[index * 2 + 1]['bounds'] = bounds
            if not layers:
                raise GEEProcessError('所选影像均无法生成预览，请检查影像 ID 和数据源')
            msg = '预览加载成功'
            if skipped:
                msg += f'（跳过 {len(skipped)} 张异常影像）'
                deps['logger'].warning('跳过的影像: %s', skipped)
            return jsonify({'success': True, 'layers': layers, 'skipped': skipped})
        except GEEException:
            raise
        except Exception as exc:
            raise GEEProcessError(f'预览失败: {str(exc)}')

    @app.route('/api/download_single_task', methods=['POST'])
    @handle_api_errors
    def download_single_task():
        processor = deps['processor_getter']()
        downloader = deps['downloader_getter']()
        if not deps['gee_initialized']() or not processor or not downloader:
            raise GEEAuthError('GEE未初始化，请检查后端日志')

        data = request.json or {}
        ids = data.get('ids')
        image_id = data.get('id') or (ids[0] if isinstance(ids, list) and ids else None)
        if not isinstance(image_id, str) or not image_id.strip():
            raise ValidationError('未选择影像')
        roi_obj = deps['get_roi_object'](data, processor, logger=deps['logger'])
        if not roi_obj:
            raise ROIError('ROI无效')

        task_id = deps['task_store'].create_task('single_scene', {**data, 'id': image_id})
        return jsonify({
            'success': True,
            'task_id': task_id,
            'message': '下载任务已提交'
        })


