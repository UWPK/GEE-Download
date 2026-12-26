from flask import jsonify, request

from services.params_service import parse_clamped_int
from services.preview_service import (
    TIMESERIES_CACHE,
    build_analysis_key,
    materialize_optical_layers,
    prepare_analysis_result,
)
from services.zonal_stats_service import compute_timeseries_zonal_stats
from utils.exceptions import GEEException


def register_timeseries_routes(app, handle_api_errors, deps):
    exceptions = deps['exceptions']
    GEEAuthError = exceptions['GEEAuthError']
    GEEDataNotFoundError = exceptions['GEEDataNotFoundError']
    GEEProcessError = exceptions['GEEProcessError']
    ROIError = exceptions['ROIError']

    analysis_cache = TIMESERIES_CACHE

    @app.route('/api/run', methods=['POST'])
    @handle_api_errors
    def run_analysis():
        processor = deps['processor_getter']()
        if not deps['gee_initialized']() or not processor:
            raise GEEAuthError('GEE未初始化，请检查后端日志')

        data = request.json or {}
        analysis_key = build_analysis_key(data)

        try:
            cached = analysis_cache.get(analysis_key)
            if not cached:
                cached = prepare_analysis_result(data, processor, deps)
                analysis_cache.store(analysis_key, cached)

            layer_specs = cached['layer_specs']
            initial_limit = parse_clamped_int(
                data.get('initial_layer_limit', 4), 4, 1, None, 'initial_layer_limit'
            )
            initial_limit = min(initial_limit, len(layer_specs) if layer_specs else 1)
            initial_layers = materialize_optical_layers(
                cached['final_collection'],
                layer_specs[:initial_limit],
                processor,
                cached.get('rgb_vis_params'),
                logger=deps.get('logger'),
            ) if layer_specs else []
            for layer in initial_layers:
                layer['bounds'] = cached.get('bounds')
            next_offset = min(initial_limit, len(layer_specs))

            return jsonify({
                'success': True,
                'analysis_key': analysis_key,
                'layers': initial_layers,
                'images': cached['images_info'],
                'next_offset': next_offset,
                'has_more_layers': next_offset < len(layer_specs),
                'total_layers': len(layer_specs),
                'image_count': cached.get('image_count', 0),
                'scale': cached.get('scale'),
                'available_bands': cached.get('available_bands') or [],
            })
        except GEEException:
            raise
        except Exception as exc:
            raise GEEProcessError(f'生成图层失败: {str(exc)}')

    @app.route('/api/run_layers', methods=['POST'])
    @handle_api_errors
    def run_analysis_layers():
        processor = deps['processor_getter']()
        if not deps['gee_initialized']() or not processor:
            raise GEEAuthError('GEE未初始化，请检查后端日志')

        data = request.json or {}
        analysis_key = data.get('analysis_key')
        cached = analysis_cache.get(analysis_key) if isinstance(analysis_key, str) else None
        if cached is None:
            raise GEEDataNotFoundError('分析缓存已失效，请重新运行分析')

        offset = parse_clamped_int(data.get('offset', 0), 0, 0, None, 'offset')
        limit = parse_clamped_int(data.get('limit', 6), 6, 1, 20, 'limit')
        layer_specs = cached['layer_specs']
        batch_specs = layer_specs[offset:offset + limit]
        layers = materialize_optical_layers(
            cached['final_collection'],
            batch_specs,
            processor,
            cached.get('rgb_vis_params'),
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
            'total_layers': len(layer_specs)
        })

    @app.route('/api/download', methods=['POST'])
    @handle_api_errors
    def download_data():
        processor = deps['processor_getter']()
        downloader = deps['downloader_getter']()
        if not deps['gee_initialized']() or not processor or not downloader:
            raise GEEAuthError('GEE未初始化，请检查后端日志')

        data = request.json or {}
        params = deps['parse_params'](data)
        deps['validate_params'](params)
        roi_obj = deps['get_roi_object'](data, processor, logger=deps['logger'])
        if not roi_obj:
            raise ROIError('ROI无效')

        task_id = deps['task_store'].create_task('timeseries', data)
        return jsonify({
            'success': True,
            'task_id': task_id,
            'message': '下载任务已提交'
        })

    @app.route('/api/stats/timeseries', methods=['POST'])
    @handle_api_errors
    def timeseries_zonal_stats():
        processor = deps['processor_getter']()
        if not deps['gee_initialized']() or not processor:
            raise GEEAuthError('GEE未初始化，请检查后端日志')

        data = request.json or {}
        analysis_key = data.get('analysis_key')
        cached = analysis_cache.get(analysis_key) if isinstance(analysis_key, str) else None
        if cached is None:
            raise GEEDataNotFoundError('分析缓存已失效，请重新运行分析')
        result = compute_timeseries_zonal_stats(
            cached,
            bands=data.get('bands'),
            scale=data.get('scale'),
        )
        return jsonify({'success': True, **result})
