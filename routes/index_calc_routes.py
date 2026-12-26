"""
指数计算器 API 路由

支持两种模式：
1. 单景模式：基于 image_id 计算指数
2. 时序合成模式：基于 ROI + 分析参数获取合成影像后计算指数（主要模式）
"""

import ee
import logging
import functools
from flask import Blueprint, request, jsonify
from constants import DATA_SOURCE_PRODUCED_BANDS
from services.modis_catalog import public_modis_catalog
from services.roi_service import index_roi_geometry as _to_ee_geometry, leaflet_bounds
from indices import (
    int16_scale_map,
    required_bands_map,
    user_selectable_indices,
    vis_params_map,
)
from services.index_calculator import IndexCalculator, PALETTE_PRESETS
from utils.exceptions import ValidationError

logger = logging.getLogger(__name__)

bp = Blueprint('index_calc', __name__)


# 全局实例（由 register_index_calc_routes 注入）
_calculator = None
_processor = None
_downloader = None
_handle_errors = None
_get_roi_object = None
_parse_params = None
_validate_params = None
_get_collection = None
_task_store = None
_modis_processor = None
_parse_modis_params = None
_validate_modis_params = None


def _live(value):
    """register 时可传入对象或 getter，运行时再解引用。"""
    return value() if callable(value) else value


def _wrap_errors(f):
    """延迟包装错误处理装饰器（避免模块加载时 _handle_errors 为 None）"""
    @functools.wraps(f)
    def wrapper(*args, **kwargs):
        if _handle_errors:
            return _handle_errors(f)(*args, **kwargs)
        return f(*args, **kwargs)
    return wrapper


def register_index_calc_routes(app, handle_api_errors, processor, downloader,
                                get_roi_object=None, parse_params=None,
                                validate_params=None, get_collection=None,
                                task_store=None, log=None, modis_processor=None,
                                parse_modis_params=None, validate_modis_params=None):
    """注册指数计算器路由"""
    global _calculator, _processor, _downloader, _handle_errors
    global _get_roi_object, _parse_params, _validate_params, _get_collection, _task_store
    global _modis_processor, _parse_modis_params, _validate_modis_params
    _processor = processor
    _downloader = downloader
    _handle_errors = handle_api_errors
    _get_roi_object = get_roi_object
    _parse_params = parse_params
    _validate_params = validate_params
    _get_collection = get_collection
    _task_store = task_store
    _modis_processor = modis_processor
    _parse_modis_params = parse_modis_params
    _validate_modis_params = validate_modis_params
    _calculator = IndexCalculator()
    if log:
        global logger
        logger = log
    app.register_blueprint(bp)


def _build_composite_image(roi_data, params):
    """
    根据时序分析参数构建合成影像（复用 timeseries 逻辑）

    Returns:
        (ee.Image composite, ee.Geometry roi, parsed_params dict)
    """
    processor = _live(_processor)
    roi_obj = _get_roi_object(roi_data, processor, logger=logger)
    if not roi_obj:
        raise ValueError('ROI无效')
    roi = roi_obj.geometry()

    parsed = _parse_params(params)
    _validate_params(parsed)
    parsed['_logger'] = logger

    collection = _get_collection(processor, parsed, roi, logger=logger)
    if not collection:
        raise ValueError('无法获取数据集合')

    composite_img, _, _ = processor.composite_time_series(
        collection,
        parsed['start_year'], parsed['end_year'],
        parsed['start_month'], parsed['end_month'],
        roi,
        method=parsed['composite_method'], **({'bap_params': parsed} if 'bap' in parsed else {}),
        time_granularity=parsed['time_granularity'],
        is_continuous=parsed['is_continuous'],
        year_step=parsed.get('year_step', 1),
        data_source=parsed.get('data_source'),
    )

    if composite_img is None:
        raise ValueError('合成结果为空，请调整时间范围或数据源')

    return ee.Image(composite_img), roi, parsed


def _build_modis_composite_image(roi_data, params):
    """按 MODIS 导出链路构建当前条件下的单幅多年合成影像。"""
    processor = _live(_processor)
    modis_processor = _live(_modis_processor)
    if not modis_processor or not _parse_modis_params or not _validate_modis_params:
        raise ValueError('MODIS 指数计算器尚未初始化')
    roi_obj = _get_roi_object(roi_data, processor, logger=logger)
    if not roi_obj:
        raise ValueError('ROI无效')
    roi = roi_obj.geometry()

    parsed = _parse_modis_params(params)
    _validate_modis_params(parsed)
    collection = modis_processor.get_collection(parsed, roi)
    composite_params = dict(parsed)
    composite_params['time_granularity'] = '多年合成'
    composite = modis_processor.composite(collection, composite_params, roi)
    if composite.size().getInfo() == 0:
        raise ValueError('所选时间范围内未生成有效 MODIS 影像')
    return ee.Image(composite.first()), roi, parsed

# ================ 获取指数库 ================

@bp.route('/api/index_calc/library', methods=['GET'])
@_wrap_errors
def get_index_library():
    """
    获取预定义指数库（前端预设下拉、量程、配色的唯一来源）。

    直接返回 indices.preset_library() —— 不再在这里手工挑字段，
    否则注册表加了新字段前端拿不到，又要改两处。
    """
    return jsonify({
        'success': True,
        'indices': _calculator.get_index_library(),
        # 时序分析指数复选框应当提供哪些指数（供前端校验/渲染）
        'user_selectable': user_selectable_indices(),
        # 每个指数所需波段 + 各数据源实际产出波段，前端可据此本地预判可用性
        'required_bands': required_bands_map(),
        'data_source_bands': DATA_SOURCE_PRODUCED_BANDS,
        'modis_products': public_modis_catalog(),
        # 选 Int16 输出时每个指数要乘的系数，供界面直接显示"NDVI ×10000"。
        # 与文件名后缀、GeoTIFF band scale 元数据同源（indices.int16_scale_for），
        # 所以界面上写的和文件里的不可能对不上。
        'int16_scale': int16_scale_map(),
    })


# ================ 公式验证 ================

@bp.route('/api/index_calc/validate', methods=['POST'])
@_wrap_errors
def validate_formula():
    """验证自定义公式安全性"""
    data = request.json or {}
    formula = data.get('formula', '')
    ok, result = _calculator.validate_expression(formula)
    if ok:
        return jsonify({'success': True, 'valid': True, 'bands': result})
    return jsonify({'success': True, 'valid': False, 'error': result})


# ================ 获取配色方案 ================

@bp.route('/api/index_calc/palettes', methods=['GET'])
@_wrap_errors
def get_palettes():
    """获取可用配色方案（含每个预定义指数的默认配色）"""
    return jsonify({
        'success': True,
        'palettes': PALETTE_PRESETS,
        'index_vis': vis_params_map(),
    })


# ================ 指数预览 ================

@bp.route('/api/index_calc/preview', methods=['POST'])
@_wrap_errors
def preview_index():
    """
    生成指数预览图层

    请求体:
        mode: 'single' | 'timeseries'

        单景模式:
            image_id: 影像 ID
            satellite: 卫星类型

        时序合成模式:
            roi: ROI GeoJSON
            params: 时序分析参数（与 timeseries 一致）

        通用:
            formula: 公式字符串
            index_name: 输出波段名
            vis_min/vis_max: 可视化范围
            palette_key: 配色方案键名
    """
    data = request.json or {}
    mode = data.get('mode', 'single')
    formula = data.get('formula', '').strip()
    index_name = data.get('index_name', 'CustomIndex').strip() or 'CustomIndex'
    vis_min = data.get('vis_min')
    vis_max = data.get('vis_max')
    palette_key = data.get('palette_key', 'green')

    if not formula:
        return jsonify({'success': False, 'error': '公式不能为空'}), 400

    # 公式验证
    ok, bands_or_err = _calculator.validate_expression(formula)
    if not ok:
        return jsonify({'success': False, 'error': bands_or_err}), 400

    # ============ 获取源影像 ============
    footprint = None
    roi = None

    if mode in ('timeseries', 'modis_timeseries'):
        roi_data = data.get('roi')
        source_params = data.get('params')
        if not roi_data or not source_params:
            return jsonify({'success': False, 'error': '缺少 ROI 或分析参数'}), 400
        try:
            if mode == 'modis_timeseries':
                img, roi, parsed = _build_modis_composite_image(roi_data, source_params)
            else:
                img, roi, parsed = _build_composite_image(roi_data, source_params)
        except Exception as e:
            return jsonify({'success': False, 'error': f'合成失败: {str(e)}'}), 400

    else:
        # 单景模式
        image_id = data.get('image_id')
        satellite = data.get('satellite', 'Sentinel-2')
        roi_data = data.get('roi')
        if not image_id:
            return jsonify({'success': False, 'error': '缺少影像ID'}), 400
        roi = _to_ee_geometry(roi_data)
        raw_img, masked_img = _live(_downloader).get_preview_pair(image_id, satellite, None)
        img = ee.Image(masked_img)
        if roi is None:
            try:
                footprint = ee.Image(image_id).geometry()
            except Exception:
                pass

    # ============ 检查波段 ============
    available_bands = img.bandNames().getInfo()
    missing = [b for b in bands_or_err if b not in available_bands]
    if missing:
        return jsonify({
            'success': False,
            'error': f'当前影像缺少波段: {", ".join(missing)}。可用波段: {", ".join(available_bands)}'
        }), 400

    # ============ 计算指数 ============
    result_img = _calculator.compute_index(
        img, formula, index_name, roi, available_bands=available_bands
    )
    index_band = result_img.select(index_name)

    # 可视化参数
    vis_params = _calculator.get_visualization_params(
        palette_key=palette_key, vis_min=vis_min, vis_max=vis_max
    )

    # 生成 Map ID
    map_id = index_band.getMapId(vis_params)

    return jsonify({
        'success': True,
        'tile_url': map_id['tile_fetcher'].url_format,
        'token': map_id.get('token', ''),
        'index_name': index_name,
        'bounds': leaflet_bounds([roi if roi is not None else footprint])[0],
        'vis_params': vis_params,
        'mode': mode
    })


def _validate_index_export(data):
    """入队前做与其它下载入口同级的参数/ROI 校验，避免 worker 才爆出难读错误。"""
    data = data or {}
    formula = (data.get('formula') or '').strip()
    if not formula:
        raise ValidationError('公式不能为空')
    ok, bands_or_err = _calculator.validate_expression(formula)
    if not ok:
        raise ValidationError(bands_or_err)

    # 默认值必须与 preview（'single'）和 worker 执行器（'single'）一致，
    # 否则 payload 缺 mode 时按时序校验通过、按单景执行，错误推迟到 worker 才爆。
    # 同时把规范化后的 mode 写回 payload，保证校验和执行走同一条路径。
    mode = data.get('mode') or 'single'
    data['mode'] = mode
    processor = _live(_processor)
    if mode in ('timeseries', 'modis_timeseries'):
        if not processor:
            raise ValidationError('GEE未初始化')
        roi_data = data.get('roi')
        source_params = data.get('params')
        if not roi_data or not source_params:
            raise ValidationError('缺少 ROI 或分析参数')
        roi_obj = _get_roi_object(roi_data, processor, logger=logger)
        if not roi_obj:
            raise ValidationError('ROI无效')
        if mode == 'modis_timeseries':
            parsed = _parse_modis_params(source_params)
            _validate_modis_params(parsed)
        else:
            parsed = _parse_params(source_params)
            _validate_params(parsed)
    else:
        if not data.get('image_id'):
            raise ValidationError('缺少影像ID')
        if not data.get('roi'):
            raise ValidationError('缺少ROI')
    return data

@bp.route('/api/index_calc/export', methods=['POST'])
@_wrap_errors
def export_index():
    """
    提交指数导出任务到本地下载队列（与时间序列下载共用同一套系统）

    请求体: 与 preview 相同，额外:
        custom_download_path: 输出根目录（兼容旧字段 output_path）
        file_name: 文件名
        scale: 分辨率
        split_tiles: 是否分块
        tile_rows/tile_cols: 分块行列
    """
    data = _validate_index_export(request.json or {})
    index_name = (data.get('index_name') or 'CustomIndex').strip() or 'CustomIndex'

    if not _task_store:
        return jsonify({'success': False, 'error': '任务系统未初始化'}), 500

    # 创建异步下载任务（与时间序列下载共用 task_store + download_worker）
    task_id = _task_store.create_task('index_calc', data)

    return jsonify({
        'success': True,
        'task_id': task_id,
        'message': f'指数 {index_name} 导出任务已提交'
    })

