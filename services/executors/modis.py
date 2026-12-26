import os

import ee

from services.executors.common import (
    MODIS_NODATA,
    MODIS_OUTPUT_CRS,
    _download_image_with_band_stacking,
    _emit,
    _make_progress_mapper,
    _repack_all,
    time_label_for_index,
)
from services.modis_params_service import parse_modis_params, validate_modis_params
from services.params_service import parse_tiling
from utils import raster_io
from utils.naming import sanitize_filename, to_pinyin
from utils.performance import BatchOperations
from utils.run_log import write_run_log, roi_payload_for_log

def _execute_modis_download(data, deps, progress_callback):
    """Export a MODIS temporal collection through the common tile pipeline."""
    params = parse_modis_params(data)
    validate_modis_params(params)
    roi_obj = deps['get_roi_object'](data, deps['processor'], logger=deps.get('logger'))
    if not roi_obj:
        raise RuntimeError('ROI无效')

    roi = roi_obj.geometry()
    modis_processor = deps['modis_processor']
    product = modis_processor.get_product(params['product'])
    downloader = deps['downloader']

    _emit(progress_callback, 3, 'ROI 已解析，正在获取 MODIS 影像集合...')
    source = modis_processor.get_collection(params, roi)
    final_collection = modis_processor.composite(source, params, roi)
    info = BatchOperations.prepare_download_info(final_collection)
    count = info.get('count', 0)
    if count <= 0:
        raise RuntimeError('所选时间范围内没有可下载的 MODIS 影像')

    roi_geojson = deps['to_roi_geojson'](roi, logger=deps.get('logger'))
    region_name = to_pinyin(deps['extract_region_name'](data))
    base_dir = (data.get('custom_download_path') or '').strip()
    if base_dir:
        base_dir = os.path.join(base_dir, 'MODIS')
    else:
        base_dir = os.path.join(deps['config_cls'].get_download_dir(), 'MODIS')
    save_dir = os.path.join(base_dir, region_name, sanitize_filename(params['product']))
    os.makedirs(save_dir, exist_ok=True)

    split_tiles = bool(data.get('split_tiles', False))
    rows, cols = parse_tiling(data)
    merge_bands = bool(data.get('merge_bands', True))
    labels = info.get('labels') or []
    images = final_collection.toList(count)
    selected_bands = params['selected_bands']
    saved_files = []

    for index in range(count):
        # 与时序链路同一套对位回退：label 缺失/为 None 时带序号，
        # 避免 'None' 进文件名导致多景互相覆盖
        label = sanitize_filename(
            time_label_for_index(labels, index, params.get('start_year'))
        )
        prefix = sanitize_filename(f'{region_name}_MODIS_{params["product"]}_{label}_{params["composite_method"]}')
        image = (
            ee.Image(images.get(index))
            .select(selected_bands)
            .toFloat()
            .resample('bilinear')
            .reproject(crs=MODIS_OUTPUT_CRS, scale=product['scale'])
            .unmask(MODIS_NODATA)
        )
        item_progress = _make_progress_mapper(
            progress_callback, 8 + (index / count) * 84,
            8 + ((index + 1) / count) * 84, f'MODIS {index + 1}/{count}'
        )
        outputs = _download_image_with_band_stacking(
            downloader=downloader, source_image=image, roi=roi, save_dir=save_dir,
            prefix=prefix, bands=selected_bands, scale=product['scale'],
            split_tiles=split_tiles, rows=rows, cols=cols, roi_geojson=roi_geojson,
            clip_geometry=roi, progress_callback=item_progress,
            progress_label=f'MODIS {label}', merge_bands=merge_bands,
            resume_source={'product': params['product'], 'params': params, 'index': index},
            logger=deps.get('logger'),
        )
        if outputs:
            saved_files.extend(outputs)

    if not saved_files:
        raise RuntimeError('MODIS 导出未产出任何文件')
    _emit(progress_callback, 94, f'正在整理 {len(saved_files)} 个 GeoTIFF...')
    _repack_all(saved_files, 'float32', nodata_out=MODIS_NODATA, logger=deps.get('logger'))
    qa_labels = [
        option['label'] for option in product.get('qa_options', [])
        if option['value'] in params['qa_values']
    ]
    quality_summary = '、'.join(qa_labels) if qa_labels else '未应用质量掩膜'
    write_run_log(
        save_dir, f'MODIS_{params["product"]}', 'MODIS 时序产品导出',
        {
            '产品': {'名称': product['name'], 'Earth Engine 集合': product['id'],
                     '波段': selected_bands, '原始时间分辨率': product['native_period'],
                     '空间分辨率(m)': product['scale']},
            '时间与处理': {'时间模式': params['time_mode'], '时间粒度': params['time_granularity'],
                        '合成方法': params['composite_method'], '质量等级': quality_summary,
                        '起止日期': f"{params['filter_start']} 至 {params['filter_end']}"},
            '输出': {'波段组织': '合并多波段 GeoTIFF' if merge_bands else '单波段 GeoTIFF',
                    '坐标参考系': MODIS_OUTPUT_CRS, '空间分辨率(m)': product['scale'],
                    'NoData': MODIS_NODATA, '数据类型': 'float32', '压缩': raster_io.describe()},
        },
        saved_files=saved_files, roi_data=roi_payload_for_log(roi_geojson, data), logger=deps.get('logger'),
    )
    _emit(progress_callback, 100, 'MODIS 导出完成')
    return {'saved_files': saved_files, 'output_dir': save_dir}
