"""HTTP routes for MODIS product catalog, preview and export."""

import ee
from flask import jsonify, request

from services.modis_catalog import public_modis_catalog
from services.params_service import parse_clamped_int
from services.preview_service import PreviewCache, build_analysis_key
from services.roi_service import leaflet_bounds
from utils.exceptions import GEEException
from utils.performance import BatchOperations


MAX_CACHED_PREVIEWS = 4
MODIS_PREVIEW_CRS = 'EPSG:4326'


def prepare_wgs84_preview_image(image, product, bands):
    """生成显示专用影像：WGS84 网格、产品原生尺度（250m 等）。

    锁分辨率是**有意为之**：MODIS 数据分辨率就是 product['scale']（如 250m），
    Web 上无论怎么放大最多也就这个精度。reproject 到 EPSG:4326 同时让
    预览与导出的坐标系完全一致（导出走同一条 reproject(4326, scale) 链路）。

    注意：**不要加 resample('bilinear')** —— 实测它会触发服务端按原网格
    重采样，放大时颜色种类骤减（z=12 从 3205 降到 9，严重马赛克）。
    """
    return (
        ee.Image(image)
        .select(bands)
        .reproject(crs=MODIS_PREVIEW_CRS, scale=product['scale'])
    )


def build_modis_layer_specs(params, info):
    labels = info.get('labels', []) or []
    count = int(info.get('size', 0) or 0)
    return [{
        'kind': 'modis',
        'layerGroup': 'timeseries',
        'name': f"MODIS {params['product']} ({labels[index] if index < len(labels) else f'时相 {index + 1}'})",
        'timeIndex': index,
        'orderIndex': index,
    } for index in range(count)]


def materialize_modis_layers(collection, layer_specs, modis_processor, params, logger=None):
    layers = []
    bands = params['selected_bands']
    product = modis_processor.get_product(params['product'])
    vis_params = modis_processor.visualization(params['product'], bands)
    for spec in layer_specs:
        try:
            image = ee.Image(collection.toList(1, spec['timeIndex']).get(0))
            display_image = prepare_wgs84_preview_image(image, product, bands)
            map_id = display_image.getMapId(vis_params)
            layers.append({
                'name': spec['name'],
                'url': map_id['tile_fetcher'].url_format,
                'kind': spec.get('kind', 'modis'),
                'layerGroup': spec.get('layerGroup', 'timeseries'),
                'timeIndex': spec['timeIndex'],
                'orderIndex': spec['orderIndex'],
            })
        except Exception as exc:
            if logger:
                logger.error('生成 MODIS 图层失败 %s: %s', spec['name'], exc)
    return layers


def register_modis_routes(app, handle_api_errors, deps):
    exceptions = deps['exceptions']
    GEEAuthError = exceptions['GEEAuthError']
    GEEDataNotFoundError = exceptions['GEEDataNotFoundError']
    GEEProcessError = exceptions['GEEProcessError']
    ROIError = exceptions['ROIError']
    preview_cache = PreviewCache(max_size=MAX_CACHED_PREVIEWS)

    def prepare(data):
        roi_processor = deps['processor_getter']()
        if not deps['gee_initialized']() or not roi_processor:
            raise GEEAuthError('GEE未初始化，请检查后端日志')
        params = deps['parse_params'](data)
        deps['validate_params'](params)
        roi_obj = deps['get_roi_object'](data, roi_processor, logger=deps['logger'])
        if not roi_obj:
            raise ROIError('ROI无效')
        roi = roi_obj.geometry()
        modis_processor = deps['modis_processor_getter']()
        source = modis_processor.get_collection(params, roi)
        final_collection = modis_processor.composite(source, params, roi)
        info = BatchOperations.get_collection_info(final_collection)
        if info.get('size', 0) == 0:
            raise GEEDataNotFoundError('所选时间范围内未生成有效 MODIS 影像')
        return params, modis_processor, final_collection, info, leaflet_bounds([roi])[0]

    @app.route('/api/modis/products', methods=['GET'])
    @handle_api_errors
    def modis_products():
        return jsonify({'success': True, 'products': public_modis_catalog()})

    @app.route('/api/modis/preview', methods=['POST'])
    @handle_api_errors
    def preview_modis():
        data = request.json or {}
        preview_key = build_analysis_key(data)
        try:
            cached = preview_cache.get(preview_key)
            if not cached:
                params, modis_processor, collection, info, bounds = prepare(data)
                cached = {
                    'params': params,
                    'modis_processor': modis_processor,
                    'collection': collection,
                    'info': info,
                    'bounds': bounds,
                    'layer_specs': build_modis_layer_specs(params, info),
                }
                preview_cache.store(preview_key, cached)

            layer_specs = cached['layer_specs']
            initial_limit = parse_clamped_int(
                data.get('initial_layer_limit', 4), 4, 1, None, 'initial_layer_limit'
            )
            initial_limit = min(initial_limit, len(layer_specs) if layer_specs else 1)
            layers = materialize_modis_layers(
                cached['collection'], layer_specs[:initial_limit],
                cached['modis_processor'], cached['params'],
                logger=deps.get('logger'),
            ) if layer_specs else []
            for layer in layers:
                layer['bounds'] = cached.get('bounds')
            next_offset = min(initial_limit, len(layer_specs))
            info = cached['info']
            return jsonify({
                'success': True,
                'preview_key': preview_key,
                'layers': layers,
                'count': info.get('size', 0),
                'bands': info.get('bands', []),
                'labels': info.get('labels', []),
                'next_offset': next_offset,
                'has_more_layers': next_offset < len(layer_specs),
                'total_layers': len(layer_specs),
            })
        except GEEException:
            raise
        except Exception as exc:
            raise GEEProcessError(f'生成 MODIS 预览失败: {exc}') from exc

    @app.route('/api/modis/preview_layers', methods=['POST'])
    @handle_api_errors
    def preview_modis_layers():
        data = request.json or {}
        preview_key = data.get('preview_key')
        cached = preview_cache.get(preview_key) if isinstance(preview_key, str) else None
        if cached is None:
            raise GEEDataNotFoundError('MODIS 预览缓存已失效，请重新预览')
        offset = parse_clamped_int(data.get('offset', 0), 0, 0, None, 'offset')
        limit = parse_clamped_int(data.get('limit', 6), 6, 1, 20, 'limit')
        layer_specs = cached['layer_specs']
        batch_specs = layer_specs[offset:offset + limit]
        layers = materialize_modis_layers(
            cached['collection'], batch_specs,
            cached['modis_processor'], cached['params'],
            logger=deps.get('logger'),
        )
        for layer in layers:
            layer['bounds'] = cached.get('bounds')
        next_offset = min(offset + limit, len(layer_specs))
        return jsonify({
            'success': True,
            'layers': layers,
            'next_offset': next_offset,
            'has_more_layers': next_offset < len(layer_specs),
            'total_layers': len(layer_specs),
        })

    @app.route('/api/modis/export', methods=['POST'])
    @handle_api_errors
    def export_modis():
        data = request.json or {}
        roi_processor = deps['processor_getter']()
        if not deps['gee_initialized']() or not roi_processor:
            raise GEEAuthError('GEE未初始化，请检查后端日志')
        params = deps['parse_params'](data)
        deps['validate_params'](params)
        roi_obj = deps['get_roi_object'](data, roi_processor, logger=deps['logger'])
        if not roi_obj:
            raise ROIError('ROI无效')
        task_id = deps['task_store'].create_task('modis', data)
        return jsonify({'success': True, 'task_id': task_id, 'message': 'MODIS 导出任务已提交'})
