"""Stable operation names shared by Python, CLI, HTTP and MCP."""

from copy import deepcopy


BAP_DEFAULTS = {
    'target_date': '', 'date_weight': 0.35, 'cloud_weight': 0.30,
    'atmosphere_weight': 0.25, 'sensor_weight': 0.10,
    'cloud_distance_m': 1500, 'outputs': [],
}
BAP_OUTPUTS = ('bap_date', 'bap_score', 'bap_sensor')
BAP_SOURCES = ('Landsat原始数据', 'Sentinel-2')


def valid_task_id(value):
    return isinstance(value, str) and bool(value) and all(
        char.isalnum() or char in '-_' for char in value
    )


# Existing route handlers remain the authority for domain validation.
OPERATIONS = {}

def operation(name, method, path, description, example=None, requires_gee=False):
    OPERATIONS[name] = dict(method=method, path=path, description=description,
                            example=example or {}, requires_gee=requires_gee)

ROI = {'use_geojson': True, 'geojson': {'type': 'Polygon', 'coordinates': [
    [[120.60, 31.30], [120.61, 31.30], [120.61, 31.31], [120.60, 31.31], [120.60, 31.30]]
]}, 'region_name': 'example'}
ANALYSIS = {**ROI, 'data_source': 'Sentinel-2', 'start_year': 2025, 'end_year': 2025,
            'start_month': 6, 'end_month': 8, 'time_granularity': '按月度',
            'composite_method': 'Median', 'indices': ['NDVI'], 'scale': 10}
MODIS = {**ROI, 'product': 'vegetation', 'start_year': 2025, 'end_year': 2025,
         'start_month': 1, 'end_month': 12, 'time_granularity': '按月度'}
TILES = {'source': 'google_satellite', 'mode': 'roi', 'roi_type': 'bbox',
         'bbox': [120.60, 31.30, 120.61, 31.31], 'zoom': 16}

operation('health', 'GET', '/api/health', '服务、Earth Engine 与后台任务进程状态')
operation('tile_sources', 'GET', '/api/tiles/sources', '在线影像数据源目录')
operation('modis_products', 'GET', '/api/modis/products', 'MODIS 产品、波段、质量与年份目录')
operation('landcover_datasets', 'GET', '/api/landcover/datasets', '土地覆盖和地形数据目录')
operation('index_library', 'GET', '/api/index_calc/library', '指数公式、波段要求与定标目录')
operation('palettes', 'GET', '/api/index_calc/palettes', '可用配色方案')
operation('validate_formula', 'POST', '/api/index_calc/validate', '验证指数公式，不提交计算',
          {'formula': '(NIR - Red) / (NIR + Red)'})
operation('resolve_tile_bounds', 'POST', '/api/tiles/resolve_bounds', '解析范围，估算瓦片数与下载规模', TILES)
operation('parse_points', 'POST', '/api/tiles/parse_points', '解析在线影像点位参数', {'points': [{'id': 'P1', 'lon': 120.6, 'lat': 31.3}], 'window_size_m': 600})
operation('wayback_versions', 'POST', '/api/tiles/wayback/versions', '查询范围内历史影像发布档期',
          {**TILES, 'source': 'esri_wayback'})
operation('tile_preview', 'POST', '/api/tiles/preview', '在线影像范围预览', TILES)
operation('download_tiles', 'POST', '/api/tiles/download', '提交在线影像下载，返回 task_id', TILES)
operation('preview_roi', 'POST', '/api/preview_roi', '解析研究区并返回 GeoJSON', ROI, True)
operation('analyze', 'POST', '/api/run', '生成遥感时序合成和预览，返回 analysis_key', ANALYSIS, True)
operation('analysis_layers', 'POST', '/api/run_layers', '按 analysis_key 分页读取图层',
          {'analysis_key': '', 'offset': 0, 'limit': 6}, True)
operation('timeseries_stats', 'POST', '/api/stats/timeseries', '按 analysis_key 计算区域时序统计',
          {'analysis_key': ''}, True)
operation('download_timeseries', 'POST', '/api/download', '提交遥感时序下载，返回 task_id', ANALYSIS, True)
operation('search_images', 'POST', '/api/search_images', '检索单景影像', {**ROI, 'satellite': 'Sentinel-2', 'start_date': '2025-06-01', 'end_date': '2025-09-01', 'max_cloud': 30}, True)
operation('preview_single', 'POST', '/api/preview_single', '单景影像预览', {'id': '', 'satellite': 'Sentinel-2'}, True)
operation('download_single', 'POST', '/api/download_single_task', '提交单景下载', {'id': '', 'satellite': 'Sentinel-2', 'bands': ['Blue', 'Green', 'Red'], **ROI}, True)
operation('preview_modis', 'POST', '/api/modis/preview', 'MODIS 时序预览', MODIS, True)
operation('modis_layers', 'POST', '/api/modis/preview_layers', 'MODIS 分页图层', {'preview_key': ''}, True)
operation('download_modis', 'POST', '/api/modis/export', '提交 MODIS 下载', MODIS, True)
operation('preview_landcover', 'POST', '/api/landcover/preview', '土地覆盖或地形预览', {**ROI, 'dataset': 'ESA_WorldCover', 'year': 2021}, True)
operation('download_landcover', 'POST', '/api/landcover/download', '提交土地覆盖或地形下载，先查目录选择 dataset', {**ROI, 'dataset': 'ESA_WorldCover', 'year': 2021}, True)
operation('preview_index', 'POST', '/api/index_calc/preview', '指数计算预览，参数见指数目录', {'mode': 'timeseries', 'roi': ROI['geojson'], 'params': ANALYSIS, 'formula': '(NIR - Red) / (NIR + Red)', 'index_name': 'NDVI', 'scale': 10}, True)
operation('download_index', 'POST', '/api/index_calc/export', '提交指数导出任务', {'mode': 'timeseries', 'roi': ROI['geojson'], 'params': ANALYSIS, 'formula': '(NIR - Red) / (NIR + Red)', 'index_name': 'NDVI', 'scale': 10}, True)
operation('inspect', 'POST', '/api/inspector/extract', '提取指定点位像元信息', {}, True)
operation('tasks', 'GET', '/api/tasks', '列出任务；可选 status、limit、offset', {'limit': 20})
for name, method, suffix, description in (
    ('task', 'GET', '', '查询任务进度、结果文件和错误'),
    ('cancel_task', 'POST', '/cancel', '取消任务'),
    ('retry_task', 'POST', '/retry', '重新提交已结束的任务'),
    ('task_runlog', 'GET', '/runlog', '读取任务产物参数日志'),
):
    operation(name, method, '/api/tasks/{task_id}' + suffix, description, {'task_id': ''})
operation('download_path', 'GET', '/api/config/download_path', '当前下载输出路径')
operation('set_download_path', 'POST', '/api/config/download_path', '设置下载输出根目录', {'type': 'base', 'path': ''})


for name in ('analyze', 'download_timeseries', 'preview_index', 'download_index'):
    OPERATIONS[name]['bap'] = {
        'parameter_path': 'params' if name.endswith('_index') else 'root',
        'data_sources': list(BAP_SOURCES),
        'example': {'composite_method': 'BAP', 'bap': deepcopy(BAP_DEFAULTS)},
        'target_date': '留空取窗口中心，MM-DD 或 YYYY-MM-DD',
        'outputs': list(BAP_OUTPUTS) if name == 'download_timeseries' else [],
        'description': '非负权重自动归一。时序影像可额外下载观测日（距1970-01-01天数）、质量分和传感器（5/7/8/9/20）。',
    }


def capabilities():
    return {'version': '2.0.0', 'success': True, 'operations': {name: deepcopy(spec) for name, spec in OPERATIONS.items()},
            'workflow': '先查询目录和参数示例；提交下载后用 task_id 查询任务，completed 才表示产物就绪。',
            'parameter_contract': '参数沿用原 API；example 是起点，dataset、image_id、analysis_key 等须从上游结果选择。'}
