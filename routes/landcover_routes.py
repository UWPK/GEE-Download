from flask import jsonify, request
from services.roi_service import leaflet_bounds
from utils.landcover_export import landcover_storage


def register_landcover_routes(app, handle_api_errors, deps):
    exceptions = deps['exceptions']
    ValidationError = exceptions['ValidationError']
    GEEException = exceptions['GEEException']
    GEEProcessError = exceptions['GEEProcessError']
    GEEDownloadError = exceptions['GEEDownloadError']
    ROIError = exceptions['ROIError']

    @app.route('/api/landcover/datasets', methods=['GET'])
    def get_landcover_datasets():
        try:
            lc_processor = deps['landcover_processor_cls']
            datasets = {}
            for key, config in lc_processor.DATASETS_CONFIG.items():
                datasets[key] = {
                    'name': config['name'],
                    'description': config['description'],
                    'time_type': config['time_type'],
                    'scale': config['scale'],
                    'year_range': config.get('year_range'),
                    'year': config.get('year'),
                    'available_years': config.get('available_years'),
                    'classes': config.get('classes') or [],
                    'palette': config.get('palette') or [],
                    'names': config.get('names') or [],
                    'supports_remap': lc_processor.supports_remap(config),
                    'product_kind': config.get('product_kind', 'landcover'),
                    'terrain_bands': config.get('terrain_bands') or [],
                    'scale_note': config.get('scale_note'),
                    'strict_year': bool(config.get('strict_year')),
                    'storage': landcover_storage(config),
                }
            return jsonify({'success': True, 'datasets': datasets})
        except Exception as exc:
            deps['logger'].error(f'获取土地覆盖数据集配置失败: {exc}', exc_info=True)
            return jsonify({'success': False, 'message': str(exc)}), 500

    def _resolve_and_validate_roi(data):
        """解析 ROI 并校验非空/非 Empty；无效时抛 ROIError（友好信息）。"""
        try:
            roi = deps['get_roi_geometry_from_request'](data, deps['landcover_processor_cls'](), logger=deps['logger'])
        except Exception as exc:
            if isinstance(exc, GEEException):
                raise
            raise ROIError(f"研究区域无效：{str(exc)}")
        # get_roi_geometry_from_request 内部已校验 Empty，这里二次保险
        if roi is None:
            raise ROIError("研究区域无效：无法解析几何")
        return roi

    def _resolve_strict_year(lc_processor, config, year):
        """严格年份校验（仅 strict_year 数据集）。

        ALCC 这类逐年产品：越界/非整数/布尔一律 400 报错，
        绝不静默换成其他年份。整数形式的字符串会被正常接受。
        """
        if not config.get('strict_year'):
            return year
        try:
            return lc_processor.resolve_year(config, year)
        except ValueError as exc:
            raise ValidationError(str(exc))

    @app.route('/api/landcover/preview', methods=['POST'])
    @handle_api_errors
    def landcover_preview():
        try:
            data = request.json or {}
            deps['logger'].info(f'土地覆盖预览请求: {data}')
            lc_processor = deps['landcover_processor_cls']()
            roi = _resolve_and_validate_roi(data)

            dataset_key = data.get('dataset')
            year = data.get('year')
            start_date = data.get('start_date')
            end_date = data.get('end_date')
            if not dataset_key:
                raise ValidationError('请选择数据集')

            config = lc_processor.DATASETS_CONFIG.get(dataset_key)
            if not config:
                raise ValidationError(f'不支持的数据集: {dataset_key}')

            year = _resolve_strict_year(lc_processor, config, year)

            coding = lc_processor.resolve_coding(config, data.get('coding'))
            region_name = deps['extract_region_name'](data)
            deps['gui_logger'].status(f'预览 {region_name} | {dataset_key}')
            image = lc_processor.get_landcover_data(
                dataset_key, roi, year, start_date, end_date,
                coding=coding, bands=data.get('bands'),
            )
            display = lc_processor.display_image(image, config, coding)
            vis = lc_processor.vis_params(config, coding)
            if config.get('product_kind') == 'terrain':
                bands = data.get('bands') or ['elevation']
                if 'elevation' not in bands:
                    vis = {**vis, 'min': 0, 'max': 360 if bands[0] == 'aspect' else 90}
            map_id = display.getMapId(vis)

            layer_name = config['name']
            if config['time_type'] == 'annual' and year:
                layer_name = f"{config['name']} ({year})"
            elif config['time_type'] == 'range' and start_date and end_date:
                layer_name = f"{config['name']} ({start_date} 至 {end_date})"
            if config.get('product_kind') != 'terrain' and lc_processor.supports_remap(config):
                coding_label = '重分类' if coding == 'remapped' else '原始分类'
                layer_name = f'{layer_name} · {coding_label}'

            legend = []
            if config.get('product_kind') != 'terrain':
                legend = lc_processor.legend_items(config, coding)

            return jsonify({
                'success': True,
                'layer': {'name': layer_name, 'url': map_id['tile_fetcher'].url_format, 'bounds': leaflet_bounds([roi])[0]},
                'legend': legend,
                'coding': coding,
            })
        except GEEException:
            raise
        except Exception as exc:
            deps['logger'].error(f'土地覆盖预览失败: {exc}', exc_info=True)
            raise GEEProcessError(f'预览失败: {str(exc)}')

    @app.route('/api/landcover/download', methods=['POST'])
    @handle_api_errors
    def landcover_download():
        try:
            data = request.json or {}
            deps['logger'].info(f'土地覆盖下载请求: {data}')
            lc_processor = deps['landcover_processor_cls']()
            roi = _resolve_and_validate_roi(data)

            dataset_key = data.get('dataset')
            if not dataset_key:
                raise ValidationError('请选择数据集')
            config = lc_processor.DATASETS_CONFIG.get(dataset_key)
            if not config:
                raise ValidationError(f'不支持的数据集: {dataset_key}')

            # 提交前就把非法年份挡下来；顺手把默认年写回 data，
            # 避免执行器在 prefix/运行日志里写成 'None'。
            if config.get('strict_year'):
                data['year'] = _resolve_strict_year(lc_processor, config, data.get('year'))

            task_id = deps['task_store'].create_task('landcover', data)
            return jsonify({
                'success': True,
                'task_id': task_id,
                'message': '下载任务已提交'
            })
        except GEEException:
            raise
        except Exception as exc:
            deps['logger'].error(f'土地覆盖下载失败: {exc}', exc_info=True)
            raise GEEDownloadError(f'下载失败: {str(exc)}')
