from flask import jsonify, request

from utils.performance import BatchOperations
from services.roi_service import _literal_geojson


def register_roi_routes(app, handle_api_errors, gee_initialized, processor_getter, logger, get_roi_object, exceptions):
    GEEAuthError = exceptions['GEEAuthError']
    ROIError = exceptions['ROIError']

    @app.route('/api/preview_roi', methods=['POST'])
    @handle_api_errors
    def preview_roi():
        processor = processor_getter()
        if not gee_initialized() or not processor:
            raise GEEAuthError('GEE未初始化，请检查后端日志')

        data = request.json or {}
        roi_obj = get_roi_object(data, processor, logger=logger)
        if not roi_obj:
            raise ROIError('未找到有效区域，请检查输入')

        try:
            geom = roi_obj.geometry()
            local = _literal_geojson(geom)
            if local is not None:
                from shapely.geometry import shape
                center_point = shape(local).representative_point()
                preview = {'geojson': local, 'centroid': [center_point.x, center_point.y]}
            else:
                preview = BatchOperations.get_geometry_preview(geom)
            geojson = preview.get('geojson')
            centroid = preview.get('centroid', [])
            if not geojson or len(centroid) < 2:
                raise ROIError('ROI 预览结果为空')
            center = [centroid[1], centroid[0]]
            return jsonify({'success': True, 'geojson': geojson, 'center': center})
        except ROIError:
            raise
        except Exception as extra:
            raise ROIError(f'ROI处理失败: {str(extra)}') from extra
