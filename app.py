import ee
import json
import os
import sys
import functools
import subprocess
from pathlib import Path
import threading
import time
from flask import Flask, render_template, request, jsonify, g

# 导入新增模块
from config import Config
from utils.logger import Logger, GUILogger
from utils.exceptions import (
    GEEException, GEEAuthError, GEEDataNotFoundError,
    GEEProcessError, GEEDownloadError, ROIError, ValidationError
)

# 导入核心处理器
from gee_processor import GEEProcessor
from processors.base import SatelliteProcessor
from image_downloader import ImageDownloader
from gee_auth import GEEAuthManager
from landcover_processor import LandCoverProcessor
from services.params_service import (
    get_collection,
    parse_analysis_params,
    parse_clamped_int,
    validate_analysis_params,
)
from services.roi_service import (
    extract_region_name,
    get_roi_geometry_from_request,
    get_roi_object,
    to_roi_geojson,
)
from utils.performance import BatchOperations
from routes.config_routes import register_config_routes
from routes.roi_routes import register_roi_routes
from routes.timeseries_routes import register_timeseries_routes
from routes.landcover_routes import register_landcover_routes
from routes.single_scene_routes import register_single_scene_routes
from routes.task_routes import register_task_routes
from routes.index_calc_routes import register_index_calc_routes
from routes.modis_routes import register_modis_routes
from routes.tile_routes import register_tile_routes
from processors.modis import MODISProcessor
from services.modis_params_service import parse_modis_params, validate_modis_params
from services.download_task_store import DownloadTaskStore

# 初始化Flask应用
app = Flask(__name__, template_folder='.')
app.config['TEMPLATES_AUTO_RELOAD'] = not getattr(sys, 'frozen', False)

# 初始化日志系统
logger = Logger.setup_logger('gee_app')
task_store = DownloadTaskStore(Config.TASK_DB_PATH)

# GEE 不在 import 时初始化：启动器已经做过一次 ee.Initialize + getInfo，
# 这里再做一遍会白白多 2–6 秒，而且失败后模块级 GEE_INITIALIZED 被固化，
# 用户修好环境点「启动服务」也会一直读到 False。改由 init_app() 显式调用。
GEE_INITIALIZED = False
current_project = None
auth_manager = None
processor = None
downloader = None
cached_collection = None
modis_processor = MODISProcessor()


def init_app(manager=None):
    """加载处理器。传入已 initialize 过的 GEEAuthManager 时不再二次握手。"""
    global GEE_INITIALIZED, current_project, auth_manager, processor, downloader

    if manager is not None and manager.current_project:
        auth_manager = manager
        current_project = manager.current_project
        GEE_INITIALIZED = True
    else:
        try:
            auth_manager = manager or GEEAuthManager(Config.CONFIG_FILE)
            GEE_INITIALIZED, current_project = auth_manager.initialize()
        except Exception as exc:
            logger.error(f"认证管理器初始化失败: {exc}", exc_info=True)
            GEE_INITIALIZED = False
            current_project = None
            processor = None
            downloader = None
            return False

    if GEE_INITIALIZED:
        try:
            processor = GEEProcessor()
            downloader = ImageDownloader()
        except Exception as exc:
            logger.error(f"处理器加载失败: {exc}", exc_info=True)
            GEE_INITIALIZED = False
            processor = None
            downloader = None
            return False
    else:
        logger.warning("GEE 未初始化，Earth Engine 功能不可用；在线瓦片（本地 ROI）仍可使用")
        processor = None
        downloader = None
    return GEE_INITIALIZED


@app.before_request
def track_request_start():
    g.request_start_time = time.perf_counter()


@app.after_request
def log_request_timing(response):
    start_time = getattr(g, 'request_start_time', None)
    if start_time is not None:
        duration_ms = (time.perf_counter() - start_time) * 1000
        logger.info(
            f"REQ {request.method} {request.path} status={response.status_code} duration_ms={duration_ms:.1f}"
        )
    return response


# ================= 错误处理装饰器 =================
def handle_api_errors(f):
    """API错误处理装饰器"""
    @functools.wraps(f)
    def wrapper(*args, **kwargs):
        try:
            return f(*args, **kwargs)
        except GEEException as e:
            logger.error(f"GEE业务异常: {e.error_code} - {e.message}")
            return jsonify(e.to_dict()), 400
        except Exception as e:
            logger.error(f"未预期的错误: {str(e)}", exc_info=True)
            return jsonify({
                'success': False,
                'error_code': 'INTERNAL_ERROR',
                'message': f"服务器内部错误: {str(e)}"
            }), 500
    return wrapper


# ================= 路由定义 =================
@app.route('/')
def index():
    """主页"""
    return render_template('index.html')

# ================= 功能路由注册 =================
register_config_routes(app, handle_api_errors, Config)
register_roi_routes(
    app,
    handle_api_errors,
    lambda: GEE_INITIALIZED,
    lambda: processor,
    logger,
    get_roi_object,
    {'GEEAuthError': GEEAuthError, 'ROIError': ROIError}
)
register_timeseries_routes(
    app,
    handle_api_errors,
    {
        'config_cls': Config,
        'gee_initialized': lambda: GEE_INITIALIZED,
        'processor_getter': lambda: processor,
        'downloader_getter': lambda: downloader,
        'logger': logger,
        'gui_logger': GUILogger,
        'get_roi_object': get_roi_object,
        'to_roi_geojson': to_roi_geojson,
        'extract_region_name': extract_region_name,
        'parse_params': parse_analysis_params,
        'validate_params': validate_analysis_params,
        'get_collection': get_collection,
        'task_store': task_store,
        'exceptions': {
            'GEEException': GEEException,
            'GEEAuthError': GEEAuthError,
            'GEEDataNotFoundError': GEEDataNotFoundError,
            'GEEProcessError': GEEProcessError,
            'GEEDownloadError': GEEDownloadError,
            'ROIError': ROIError,
        },
    }
)

# ================= 后台任务路由 =================
register_modis_routes(
    app,
    handle_api_errors,
    {
        'gee_initialized': lambda: GEE_INITIALIZED,
        'processor_getter': lambda: processor,
        'modis_processor_getter': lambda: modis_processor,
        'logger': logger,
        'get_roi_object': get_roi_object,
        'parse_params': parse_modis_params,
        'validate_params': validate_modis_params,
        'task_store': task_store,
        'exceptions': {
            'GEEAuthError': GEEAuthError,
            'GEEDataNotFoundError': GEEDataNotFoundError,
            'GEEProcessError': GEEProcessError,
            'ROIError': ROIError,
        },
    }
)

register_task_routes(app, task_store, handle_api_errors, Config)
register_tile_routes(
    app, task_store, handle_api_errors, Config,
    gee_initialized=lambda: GEE_INITIALIZED, logger=logger,
)

register_single_scene_routes(
    app,
    handle_api_errors,
    {
        'config_cls': Config,
        'gee_initialized': lambda: GEE_INITIALIZED,
        'processor_getter': lambda: processor,
        'downloader_getter': lambda: downloader,
        'logger': logger,
        'gui_logger': GUILogger,
        'get_roi_object': get_roi_object,
        'to_roi_geojson': to_roi_geojson,
        'extract_region_name': extract_region_name,
        'get_cached_collection': lambda: cached_collection,
        'set_cached_collection': lambda value: globals().__setitem__('cached_collection', value),
        'task_store': task_store,
        'exceptions': {
            'GEEAuthError': GEEAuthError,
            'GEEProcessError': GEEProcessError,
            'GEEDownloadError': GEEDownloadError,
            'ROIError': ROIError,
            'ValidationError': ValidationError,
        },
    }
)

register_landcover_routes(
    app,
    handle_api_errors,
    {
        'config_cls': Config,
        'logger': logger,
        'gui_logger': GUILogger,
        'landcover_processor_cls': LandCoverProcessor,
        'get_roi_geometry_from_request': get_roi_geometry_from_request,
        'extract_region_name': extract_region_name,
        'to_roi_geojson': to_roi_geojson,
        'task_store': task_store,
        'exceptions': {
            'ValidationError': ValidationError,
            'GEEException': GEEException,
            'GEEProcessError': GEEProcessError,
            'GEEDownloadError': GEEDownloadError,
            'ROIError': ROIError,
        },
    }
)

register_index_calc_routes(
    app, handle_api_errors,
    lambda: processor, lambda: downloader,
    get_roi_object=get_roi_object,
    parse_params=parse_analysis_params,
    validate_params=validate_analysis_params,
    get_collection=get_collection,
    task_store=task_store,
    modis_processor=lambda: modis_processor,
    parse_modis_params=parse_modis_params,
    validate_modis_params=validate_modis_params,
    log=logger
)


# Tk 在独立进程的主线程运行；互斥锁避免同时弹出多个对话框。
_folder_dialog_busy = threading.Lock()


def _ask_dialog(kind, timeout=120, title=None):
    command = [sys.executable, str(Path(__file__).resolve().parent / 'gee_tool' / 'dialog.py'), kind]
    if title:
        command.append(title)
    try:
        completed = subprocess.run(
            command, capture_output=True, text=True, encoding='utf-8',
            timeout=timeout, check=True,
        )
        return json.loads(completed.stdout)
    except subprocess.TimeoutExpired:
        return {'error': '文件选择超时，请重试' if kind == 'file' else '文件夹选择超时，请重试'}
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        return {'error': str(exc)}

@app.route('/api/select_folder', methods=['POST'])
def select_folder():
    """选择文件夹。"""
    if not _folder_dialog_busy.acquire(timeout=5):
        return jsonify({'success': False, 'message': '文件夹选择对话框正在运行，请稍后'})
    try:
        result = _ask_dialog('directory')
    finally:
        _folder_dialog_busy.release()

    if result.get('error'):
        logger.error(f"选择文件夹失败: {result['error']}")
        return jsonify({'success': False, 'message': result['error']})

    folder_path = result.get('path')
    if folder_path:
        # 自动添加 GEE_Export 子目录，统一使用系统路径分隔符
        base_path = os.path.normpath(os.path.join(folder_path, 'GEE_Export'))
        return jsonify({'success': True, 'path': base_path})
    return jsonify({'success': False, 'message': '未选择文件夹'})


@app.route('/api/select_file', methods=['POST'])
def select_file():
    """选择本地文件。"""
    if not _folder_dialog_busy.acquire(timeout=5):
        return jsonify({'success': False, 'message': '文件选择对话框正在运行，请稍后'})
    try:
        result = _ask_dialog('file', title='选择点位文件')
    finally:
        _folder_dialog_busy.release()

    if result.get('error'):
        logger.error(f"选择文件失败: {result['error']}")
        return jsonify({'success': False, 'message': result['error']})

    file_path = result.get('path')
    if file_path:
        return jsonify({'success': True, 'path': os.path.normpath(file_path)})
    return jsonify({'success': False, 'message': '未选择文件'})


# ==================== 点击取值模块 API ====================

# 单景/时序取值的默认光学波段（与历史行为一致）
DEFAULT_INSPECTOR_BANDS = ['Blue', 'Green', 'Red', 'NIR', 'SWIR1', 'SWIR2']

# 标准波段 -> 中心波长(μm)。SAR 的 VV/VH 无波长语义，返回 None。
INSPECTOR_BAND_WAVELENGTHS = {
    'Aerosol': 0.44,
    'Blue': 0.49,
    'Green': 0.56,
    'Red': 0.66,
    'RedEdge1': 0.705,
    'RedEdge2': 0.741,
    'RedEdge3': 0.783,
    'NIR': 0.84,
    'NIR2': 0.86,
    'WaterVapor': 0.945,
    'SWIR1': 1.61,
    'SWIR2': 2.19,
    'TIR': 10.9,
}


def _resolve_optical_bands(requested_bands, data_source):
    """按数据源产出波段解析请求的取值波段。

    Args:
        requested_bands: 客户端请求的波段列表；None/空时回落默认 6 波段。
        data_source: 数据源名（constants.DATA_SOURCE_PRODUCED_BANDS 的键）。

    Returns:
        (bands, unsupported): 解析后的波段列表与其中不支持波段列表。
    """
    available = SatelliteProcessor.produced_bands(data_source)
    bands = list(requested_bands) if requested_bands else [
        band for band in DEFAULT_INSPECTOR_BANDS if band in available
    ] or list(available)
    unsupported = [b for b in bands if b not in available]
    return bands, unsupported


# 点击取值的时序上下文缓存。
# 只保留 timeseries_context —— 其余键（image/collection/mode/data_source/
# landcover_*）在整个项目里都是**只写不读**的，随 /api/inspector/set_context
# 这个空转路由一起删掉了。
#
# 注意：这是模块级共享可变状态，而 Flask 以 threaded=True 运行。
# 目前只缓存一个 key，并发请求会互相顶掉缓存（表现为多算一次，不会算错），
# 后续若要支持多用户，应改为 {session_id: context} 的 TTL 缓存 + 锁。
inspector_cache = {
    'timeseries_context': None
}


def _data_source_for_satellite(satellite):
    """把单景的卫星名映射到 constants.DATA_SOURCE_PRODUCED_BANDS 的键。"""
    satellite = satellite or 'Sentinel-2'
    if satellite in ('HLSL30', 'HLSS30'):
        return satellite
    if satellite == 'Sentinel-1':
        return 'Sentinel-1'
    if satellite.startswith('Sentinel-2'):
        return 'Sentinel-2'
    if 'Landsat' in satellite:
        return 'Landsat原始数据'
    return 'Sentinel-2'


def _scale_for_satellite(satellite):
    """单景取值的分辨率。注意 Sentinel-1 是 10m，不能被 'Sentinel' 子串规则误判。"""
    return Config.get_scale(_data_source_for_satellite(satellite))


def _normalize_selected_indices(indices):
    ordered = []
    for idx in indices or []:
        if idx not in ordered:
            ordered.append(idx)
    return ordered


def _build_timeseries_request_key(roi_data, params):
    return json.dumps({
        'roi': roi_data or {},
        'params': params or {}
    }, sort_keys=True, ensure_ascii=False)


def _get_timeseries_analysis_context(roi_data, params):
    cache_key = _build_timeseries_request_key(roi_data, params)
    cached = inspector_cache.get('timeseries_context')
    if cached and cached.get('key') == cache_key:
        return cached['value']

    roi_obj = get_roi_object(roi_data, processor, logger=logger)
    if not roi_obj:
        raise ROIError('ROI无效')
    roi = roi_obj.geometry()

    parsed_params = parse_analysis_params(params)
    validate_analysis_params(parsed_params)
    parsed_params['_logger'] = logger

    collection = get_collection(processor, parsed_params, roi, logger=logger)
    if not collection:
        raise GEEDataNotFoundError('无法获取数据集合')

    data_source = parsed_params.get('data_source')
    available_source_bands = SatelliteProcessor.produced_bands(
        data_source, polarization=parsed_params.get('s1_polarization')
    )
    selected_indices = SatelliteProcessor.supported_indices(
        _normalize_selected_indices(parsed_params.get('indices', [])),
        available_source_bands, data_source
    )
    analysis_collection = processor.prepare_collection_for_indices(
        collection, roi, selected_indices,
        data_source=data_source, available_bands=available_source_bands
    )

    composite_img, indexed_col, time_slices = processor.composite_time_series(
        analysis_collection,
        parsed_params['start_year'], parsed_params['end_year'],
        parsed_params['start_month'], parsed_params['end_month'],
        roi,
        method=parsed_params['composite_method'], **({'bap_params': parsed_params} if 'bap' in parsed_params else {}),
        time_granularity=parsed_params['time_granularity'],
        is_continuous=parsed_params['is_continuous'],
        year_step=parsed_params.get('year_step', 1),
        data_source=data_source, available_bands=available_source_bands,
    )

    is_multi_year = (parsed_params['time_granularity'] == '多年合成')
    if is_multi_year:
        optical_collection = ee.ImageCollection([composite_img]) if composite_img else ee.ImageCollection([])
    else:
        optical_collection = indexed_col if indexed_col else ee.ImageCollection([])

    context = {
        'roi': roi,
        'parsed_params': parsed_params,
        'collection': collection,
        'optical_collection': optical_collection,
        'indexed_collections': {},
        'indexed_collection_info': {},
        'time_slices': time_slices,
        'is_multi_year': is_multi_year,
        'selected_indices': selected_indices,
        'available_bands': available_source_bands,
    }
    if selected_indices:
        prebuilt_collection = _build_indexed_collection(
            optical_collection, roi, selected_indices,
            data_source=data_source, available_bands=available_source_bands
        )
        _cache_indexed_collection(context, selected_indices, prebuilt_collection)
    inspector_cache['timeseries_context'] = {'key': cache_key, 'value': context}
    return context


def _get_collection_image_by_index(collection, time_index, empty_message):
    collection_info = BatchOperations.get_collection_info(collection)
    count = collection_info.get('size', 0)
    if count == 0:
        raise GEEDataNotFoundError(empty_message)

    if time_index < 0 or time_index >= count:
        time_index = 0

    img_list = collection.toList(count)
    return ee.Image(img_list.get(time_index)), count, collection_info


def _get_context_collection_image_by_index(context, selected_indices, time_index, empty_message):
    collection = _get_or_build_indexed_collection(context, selected_indices)
    collection_info = _get_indexed_collection_info(context, selected_indices)
    count = collection_info.get('size', 0)
    if count == 0:
        raise GEEDataNotFoundError(empty_message)

    if time_index < 0 or time_index >= count:
        time_index = 0

    img_list = collection.toList(count)
    return ee.Image(img_list.get(time_index)), count, collection_info


def _build_indexed_collection(optical_collection, roi, selected_indices,
                              data_source=None, available_bands=None):
    """按需给集合追加指数波段。

    可算性判定全部在客户端（Python 侧）完成，不可算的指数在这里就被剔除，
    绝不进入 EE 计算图 —— 预览与下载因此共用完全相同的指数实现与口径。
    """
    selected_indices = _normalize_selected_indices(selected_indices)
    if not selected_indices:
        return optical_collection
    if available_bands is None and data_source is not None:
        available_bands = SatelliteProcessor.produced_bands(data_source)
    calc_indices = SatelliteProcessor.supported_indices(
        selected_indices, available_bands, data_source
    ) if available_bands is not None else selected_indices
    if not calc_indices:
        return optical_collection

    options = {
        'selected_indices': calc_indices,
        'available_bands': available_bands,
        'data_source': data_source,
    }
    if processor is None:
        raise GEEProcessError('GEE 处理器未初始化，无法计算指数')
    return optical_collection.map(lambda img: processor.calculate_indices(img, roi, options))


def _cache_indexed_collection(context, selected_indices, collection):
    key = tuple(_normalize_selected_indices(selected_indices))
    context['indexed_collections'][key] = collection
    context['indexed_collection_info'][key] = BatchOperations.get_collection_info(collection)
    return collection


def _get_or_build_indexed_collection(context, selected_indices):
    selected_indices = _normalize_selected_indices(selected_indices)
    if not selected_indices:
        return context['optical_collection']

    key = tuple(selected_indices)
    indexed_collections = context['indexed_collections']
    if key not in indexed_collections:
        collection = _build_indexed_collection(
            context['optical_collection'],
            context['roi'],
            selected_indices,
            data_source=context.get('parsed_params', {}).get('data_source'),
            available_bands=context.get('available_bands'),
        )
        return _cache_indexed_collection(context, selected_indices, collection)
    return indexed_collections[key]


def _get_indexed_collection_info(context, selected_indices):
    selected_indices = _normalize_selected_indices(selected_indices)
    key = tuple(selected_indices)
    if key not in context['indexed_collection_info']:
        collection = _get_or_build_indexed_collection(context, selected_indices)
        context['indexed_collection_info'][key] = BatchOperations.get_collection_info(collection)
    return context['indexed_collection_info'][key]


@app.route('/api/inspector/extract', methods=['POST'])
@handle_api_errors
def inspector_extract():
    """提取点击位置的像素值"""
    if not GEE_INITIALIZED or not processor:
        raise GEEAuthError('GEE未初始化')

    data = request.json or {}
    lng = data.get('lng')
    lat = data.get('lat')
    data_type = data.get('data_type')  # 'optical', 'index', 'timeseries', 'landcover'
    band = data.get('band')  # 时序模式下选择的波段/指数

    if lng is None or lat is None:
        raise ValidationError('缺少坐标参数')

    point = ee.Geometry.Point([lng, lat])
    scale = 30  # 默认Landsat分辨率

    try:
        if data_type == 'optical':
            # 提取6波段光学值
            return _extract_optical_values(data, point)

        elif data_type == 'index':
            # 提取指数值
            return _extract_index_values(data, point)

        elif data_type == 'timeseries':
            # 提取时间序列
            return _extract_timeseries_values(data, point, band)

        elif data_type == 'landcover':
            # 提取土地覆盖分类值
            return _extract_landcover_values(data, point)

        else:
            raise ValidationError(f'不支持的数据类型: {data_type}')

    except GEEException:
        raise
    except Exception as e:
        logger.error(f"提取像素值失败: {e}", exc_info=True)
        raise GEEProcessError(f"提取失败: {str(e)}")


def _extract_optical_values(data, point):
    """提取光学波段值（支持单景和时序模式）"""
    image_id = data.get('image_id')
    roi_data = data.get('roi')
    params = data.get('params')
    use_raw = data.get('use_raw', False)  # 是否使用原始影像（不去云）

    # 判断是单景模式还是时序模式
    if image_id:
        # 单景模式：支持客户端自定义波段选择（含 TIR 等），默认回落 6 波段
        satellite = data.get('satellite', 'Sentinel-2')
        scale = _scale_for_satellite(satellite)
        data_source = _data_source_for_satellite(satellite)
        bands, unsupported = _resolve_optical_bands(data.get('bands'), data_source)
        if unsupported:
            raise ValidationError(
                f'波段 {", ".join(unsupported)} 在数据源 {data_source} 下不可用，'
                f'可用波段: {", ".join(SatelliteProcessor.produced_bands(data_source))}'
            )

        raw_img, masked_img = downloader.get_preview_pair(image_id, satellite, cached_collection)
        # 根据 use_raw 参数选择使用原始或去云影像
        img = ee.Image(raw_img if use_raw else masked_img)
        logger.info(f"像素查询: {'原始影像' if use_raw else '去云影像'}")
    elif roi_data and params:
        # 时序分析模式：根据time_index获取对应时相的合成影像（保持默认 6 波段）
        time_index = parse_clamped_int(data.get('time_index', 0), 0, 0)
        context = _get_timeseries_analysis_context(roi_data, params)
        available = context.get('available_bands') or []
        bands = [band for band in DEFAULT_INSPECTOR_BANDS if band in available] or list(available)
        img, count, _ = _get_collection_image_by_index(
            context['optical_collection'],
            time_index,
            '无合成影像数据'
        )
        parsed_params = context['parsed_params']
        logger.info(f"时序像素查询: 时相索引={time_index}/{count}")
        scale = Config.get_scale(parsed_params['data_source'])
    else:
        raise ValidationError('缺少影像ID或时序参数')

    # 提取像素值
    values = img.select(bands).reduceRegion(
        reducer=ee.Reducer.first(),
        geometry=point,
        scale=scale
    ).getInfo()

    # 过滤None值
    result = {b: values.get(b) for b in bands if values.get(b) is not None}
    # 按实际返回波段顺序映射中心波长（SAR 的 VV/VH 无波长 -> None）
    wavelengths = [INSPECTOR_BAND_WAVELENGTHS.get(b) for b in result.keys()]

    return jsonify({
        'success': True,
        'type': 'optical',
        'bands': list(result.keys()),
        'values': list(result.values()),
        'wavelengths': wavelengths
    })


def _extract_index_values(data, point):
    """提取指数值（支持单景和时序模式）"""
    image_id = data.get('image_id')
    roi_data = data.get('roi')
    params = data.get('params')
    indices = data.get('indices', ['NDVI', 'NDWI', 'NDBI'])

    # 判断是单景模式还是时序模式
    img_with_indices = None

    if image_id:
        # 单景模式
        satellite = data.get('satellite', 'Sentinel-2')
        scale = _scale_for_satellite(satellite)

        _, masked_img = downloader.get_preview_pair(image_id, satellite, cached_collection)
        img = ee.Image(masked_img)
        roi = point.buffer(100)
        requested_indices = _normalize_selected_indices(indices)
        data_source = _data_source_for_satellite(satellite)
        available_bands = SatelliteProcessor.produced_bands(data_source)
        img_with_indices = processor.calculate_indices(img, roi, {
            'selected_indices': SatelliteProcessor.supported_indices(
                requested_indices, available_bands, data_source
            ),
            'available_bands': available_bands,
            'data_source': data_source,
        })
        available_indices = BatchOperations.get_image_info(
            img_with_indices,
            include_bands=True
        ).get('bands', [])
    elif roi_data and params:
        # 时序分析模式：根据time_index获取对应时相
        time_index = parse_clamped_int(data.get('time_index', 0), 0, 0)
        context = _get_timeseries_analysis_context(roi_data, params)
        requested_indices = _normalize_selected_indices(indices)
        img_with_indices, count, collection_info = _get_context_collection_image_by_index(
            context,
            requested_indices,
            time_index,
            '无合成影像数据'
        )
        parsed_params = context['parsed_params']
        logger.info(f"时序指数查询: 时相索引={time_index}/{count}")
        scale = Config.get_scale(parsed_params['data_source'])
        available_indices = collection_info.get('bands', []) or []
        # 下方热红外提示逻辑两个分支共用，时序分支若不定义 available_bands
        # 会在勾选 LST 且指数不可用时直接 NameError。从分析上下文取，
        # 取不到就给空列表，让提示逻辑安全退化为通用报错。
        available_bands = context.get('available_bands') or []
    else:
        raise ValidationError('缺少影像ID或时序参数')

    valid_indices = [idx for idx in indices if idx in available_indices]
    if not valid_indices:
        # 热红外指数（LST/LST_RTE）需要 TIR 波段，仅 Landsat 具备。
        # 给出明确提示，而不是笼统的"不包含所选指数"。
        thermal = [i for i in indices if i in ('LST', 'LST_RTE')]
        if thermal and 'TIR' not in available_bands:
            raise ValidationError(
                f'{"/".join(thermal)} 需要热红外波段 TIR，当前影像/数据源没有该波段，'
                f'仅 Landsat 数据可算地表温度'
            )
        raise ValidationError('当前影像不包含所选指数，请调整数据源或指数选择')

    # 提取指数值
    values = img_with_indices.select(valid_indices).reduceRegion(
        reducer=ee.Reducer.first(),
        geometry=point,
        scale=scale
    ).getInfo()

    result = {idx: values.get(idx) for idx in valid_indices if values.get(idx) is not None}

    return jsonify({
        'success': True,
        'type': 'index',
        'indices': list(result.keys()),
        'values': list(result.values())
    })


def _extract_timeseries_values(data, point, band):
    """提取时间序列值"""
    # 从请求中获取时间和数据源参数
    roi_data = data.get('roi', {})
    params = data.get('params', {})

    if not band:
        band = 'NDVI'

    context = _get_timeseries_analysis_context(roi_data, params)
    selected_indices = context.get('selected_indices', [])
    indexed_col = _get_or_build_indexed_collection(context, selected_indices)
    collection_info = _get_indexed_collection_info(context, selected_indices)
    if collection_info.get('size', 0) == 0:
        raise GEEDataNotFoundError('无时序数据')

    parsed_params = context['parsed_params']
    scale = Config.get_scale(parsed_params['data_source'])
    available_bands = collection_info.get('bands', []) or []
    if band not in available_bands:
        if band in processor.VIS_PARAMS:
            indexed_col = _get_or_build_indexed_collection(context, [band])
            collection_info = _get_indexed_collection_info(context, [band])
            available_bands = collection_info.get('bands', []) or []
        if band not in available_bands:
            raise ValidationError(f'当前时间序列不包含波段/指数: {band}')

    # 批量提取：使用 toBands
    stacked = indexed_col.select(band).toBands()
    result = ee.Dictionary({
        'bands': stacked.bandNames(),
        'values': stacked.reduceRegion(
            reducer=ee.Reducer.first(),
            geometry=point,
            scale=scale,
            maxPixels=1e9
        ),
    }).getInfo()
    values = result.get('values') or {}

    # 整理结果
    dates = []
    vals = []
    labels = collection_info.get('labels', []) or []

    for label, key in zip(labels, result.get('bands') or []):
        val = values.get(key)
        if val is not None:
            dates.append(label)
            vals.append(val)

    return jsonify({
        'success': True,
        'type': 'timeseries',
        'band': band,
        'dates': dates,
        'values': vals
    })


def _extract_landcover_values(data, point):
    """提取土地覆盖分类值"""
    dataset_key = data.get('dataset')
    year = data.get('year')
    start_date = data.get('start_date')
    end_date = data.get('end_date')

    if not dataset_key:
        raise ValidationError('缺少数据集参数')

    lc_processor = LandCoverProcessor()
    config = lc_processor.DATASETS_CONFIG.get(dataset_key)
    if not config:
        raise ValidationError(f'不支持的数据集: {dataset_key}')

    coding = lc_processor.resolve_coding(config, data.get('coding'))

    # 获取土地覆盖数据
    roi = point.buffer(100)
    image = lc_processor.get_landcover_data(
        dataset_key, roi, year, start_date, end_date,
        coding=coding, bands=data.get('bands'),
    )

    # 提取分类值 / 地形数值
    value = image.reduceRegion(
        reducer=ee.Reducer.first(),
        geometry=point,
        scale=config['scale']
    ).getInfo()

    if config.get('product_kind') == 'terrain':
        readings = lc_processor.format_terrain_readings(config, value)
        return jsonify({
            'success': True,
            'type': 'terrain',
            'dataset': dataset_key,
            'readings': readings,
        })

    class_value = list(value.values())[0] if value else None
    class_name, class_color = lc_processor.lookup_class(config, class_value, coding)

    return jsonify({
        'success': True,
        'type': 'landcover',
        'dataset': dataset_key,
        'coding': coding,
        'value': class_value,
        'class_name': class_name,
        'class_color': class_color
    })


from routes.agent_routes import register_agent_routes
register_agent_routes(app, lambda: GEE_INITIALIZED)

if __name__ == '__main__':
    init_app()
    logger.info(f"Flask服务器启动: {Config.FLASK_HOST}:{Config.FLASK_PORT}")
    app.run(debug=Config.FLASK_DEBUG, port=Config.FLASK_PORT, host=Config.FLASK_HOST)




