import os

import ee

from indices import get_index
from services.executors.common import (
    _download_image_with_band_stacking,
    _emit,
    _int16_scale_for,
    _make_progress_mapper,
    _repack_all,
    _to_ee_geometry,
    scale_suffix,
)
from services.modis_params_service import parse_modis_params, validate_modis_params
from services.params_service import (
    SCALE_MAX,
    SCALE_MIN,
    parse_clamped_int,
    parse_index_dtype,
    parse_tiling,
)
from services.roi_service import to_roi_geojson
from utils import raster_io
from utils.naming import sanitize_filename, to_pinyin
from utils.run_log import write_run_log, roi_payload_for_log

def _execute_index_calc_download(data, deps, progress_callback):
    """指数计算器导出 — 复用时序下载的本地下载流程"""
    from services.index_calculator import IndexCalculator

    processor = deps['processor']
    downloader = deps['downloader']
    calculator = IndexCalculator()

    mode = data.get('mode', 'single')
    formula = data.get('formula', '').strip()
    index_name = data.get('index_name', 'CustomIndex').strip() or 'CustomIndex'
    # 与其他三个下载入口统一为 custom_download_path；
    # 仍兼容旧的 output_path 字段名
    output_path = (data.get('custom_download_path')
                   or data.get('output_path') or '').strip()
    file_name = data.get('file_name', index_name)
    scale = parse_clamped_int(data.get('scale', 10), 10, SCALE_MIN, SCALE_MAX, 'scale')
    roi_data = data.get('roi')
    split_tiles = data.get('split_tiles', False)
    tile_rows, tile_cols = parse_tiling(data)

    _emit(progress_callback, 2, '正在解析参数...')

    # ============ 获取源影像 ============
    if mode == 'modis_timeseries':
        _emit(progress_callback, 4, '正在获取 MODIS 集合并合成...')
        roi_obj = deps['get_roi_object'](roi_data, processor, logger=deps['logger'])
        if not roi_obj:
            raise RuntimeError('ROI无效')
        roi = roi_obj.geometry()
        params = parse_modis_params(data.get('params', {}))
        validate_modis_params(params)
        modis_processor = deps['modis_processor']
        collection = modis_processor.get_collection(params, roi)
        composite_params = dict(params)
        composite_params['time_granularity'] = '多年合成'
        composite = modis_processor.composite(collection, composite_params, roi)
        if composite.size().getInfo() == 0:
            raise RuntimeError('所选时间范围内未生成有效 MODIS 影像')
        img = ee.Image(composite.first())
    elif mode == 'timeseries':
        _emit(progress_callback, 4, '正在获取时序集合并合成...')
        from services.preview_service import load_timeseries_inputs
        ts_params = data.get('params', {})
        processor, params, roi, collection = load_timeseries_inputs(
            roi_data, ts_params, deps, processor=processor
        )
        if not collection:
            raise RuntimeError('无法获取数据集合')

        _emit(progress_callback, 8, '正在按时间合成...')
        composite_img, _, _ = processor.composite_time_series(
            collection,
            params['start_year'], params['end_year'],
            params['start_month'], params['end_month'],
            roi,
            method=params['composite_method'], **({'bap_params': params} if 'bap' in params else {}),
            time_granularity=params['time_granularity'],
            is_continuous=params['is_continuous'],
            year_step=params.get('year_step', 1),
            data_source=params.get('data_source'),
        )
        if composite_img is None:
            raise RuntimeError('合成结果为空，请调整时间范围或数据源')
        img = ee.Image(composite_img)
    else:
        _emit(progress_callback, 4, '正在获取单景影像...')
        image_id = data.get('image_id')
        satellite = data.get('satellite', 'Sentinel-2')
        if not image_id:
            raise RuntimeError('缺少影像ID')
        roi = _to_ee_geometry(roi_data)
        if roi is None:
            raise RuntimeError('缺少ROI')
        params = {'image_id': image_id, 'satellite': satellite}
        raw_img, masked_img = downloader.get_preview_pair(image_id, satellite, None)
        img = ee.Image(masked_img)

    # ============ 计算指数 ============
    _emit(progress_callback, 20, f'正在计算指数 {index_name}...')
    result_img = calculator.compute_index(img, formula, index_name, roi)
    index_band = result_img.select(index_name)

    # ============ 传输用 Int16，落盘用 index_dtype ============
    # 这两件事是分开的：
    #  * **线路上**用 Int16 定标传输，字节数减半、GEE 出图更快（原有优化，保留）；
    #    系数由指数自身量程决定，不再一律 ×10000（见 _int16_scale_for）。
    #    量程判断不了的自定义公式老实传 Float32，不赌。
    #  * **落盘时**按用户选的 index_dtype 重写（默认 float32）并统一 ZSTD 压缩。
    out_dtype = parse_index_dtype(data)
    int16_scale = _int16_scale_for(index_name, formula)
    if int16_scale:
        _emit(progress_callback, 25, f'传输定标 Int16 (×{int16_scale})...')
        export_band = index_band.multiply(int16_scale).toInt16()
    else:
        _emit(progress_callback, 25, '量程未知，按 Float32 传输（不做 Int16 定标）...')
        export_band = index_band.toFloat()

    # ============ 构建输出路径 ============
    roi_geojson = deps['to_roi_geojson'](roi, logger=deps['logger']) if roi else None
    region_py = to_pinyin(deps['extract_region_name'](data.get('roi', {})))

    if output_path:
        save_dir = os.path.join(output_path, 'IndexCalc', region_py)
    else:
        save_dir = os.path.join(deps['config_cls'].get_download_dir(), 'IndexCalc', region_py)
    os.makedirs(save_dir, exist_ok=True)

    if not file_name or file_name == index_name:
        if mode == 'timeseries':
            ds_short = data.get('params', {}).get('data_source', 'Composite').replace('-', '')
            sy = data.get('params', {}).get('start_year', '')
            ey = data.get('params', {}).get('end_year', '')
            file_name = f'{region_py}_{index_name}_{ds_short}_{sy}-{ey}'
        elif mode == 'modis_timeseries':
            product = data.get('params', {}).get('product', 'MODIS')
            sy = data.get('params', {}).get('start_year', '')
            ey = data.get('params', {}).get('end_year', '')
            file_name = f'{region_py}_{index_name}_MODIS_{product}_{sy}-{ey}'
        else:
            safe_id = (data.get('image_id') or '').split('/')[-1][:40]
            file_name = f'{region_py}_{index_name}_{safe_id}'
    # index_name / file_name 直接来自前端文本框，必须清洗
    file_name = sanitize_filename(file_name)

    # 落盘是整型时，把定标系数写进文件名 —— 元数据虽然更规范，
    # 但用户在资源管理器里翻一堆 tif 的时候是看不见元数据的。
    if out_dtype == 'int16' and int16_scale:
        file_name = f'{file_name}{scale_suffix(int16_scale)}'

    # ============ 下载影像 ============
    _emit(progress_callback, 30,
          f'开始下载指数影像 ({"Int16" if int16_scale else "Float32"})...')
    saved_files = []

    final_files = _download_image_with_band_stacking(
        downloader=downloader,
        source_image=export_band,
        roi=roi,
        save_dir=save_dir,
        prefix=file_name,
        bands=[index_name],
        scale=scale,
        split_tiles=split_tiles,
        rows=tile_rows,
        cols=tile_cols,
        roi_geojson=roi_geojson,
        clip_geometry=None,
        progress_callback=_make_progress_mapper(progress_callback, 30, 85, f'下载 {index_name}'),
        resume_source={'mode': mode, 'params': params, 'formula': formula, 'factor': int16_scale,
                       'dtype': out_dtype},
        resume_dtype='int16' if int16_scale and out_dtype == 'float32' else None,
        progress_label=f'指数 {index_name}',
        logger=deps.get('logger'),
    )
    if final_files:
        saved_files.extend(final_files)

    # ============ 本地后处理：还原物理值 → 目标 dtype → ZSTD ============
    resolved = raster_io.resolve_dtype(out_dtype, logger=deps.get('logger'))
    if resolved.startswith('int') and int16_scale:
        # 落盘也是整型：**保留**传输时的定标，只把系数写进元数据。
        # 若在这里先 ÷scale 再取整，0~30 的 RVI 会被压成 0~30 的整数，
        # 一位小数都不剩 —— 那才是真正的数据损毁。
        repack_scale, repack_tag = 1, int16_scale
    elif resolved.startswith('int'):
        # 传输就没定标（量程未知的自定义公式），整型落盘等于直接截尾，
        # 宁可改回浮点也不给用户一个悄悄取整的文件。
        if deps.get('logger'):
            deps['logger'].warning('自定义公式量程未知，无法安全定标为 int16，改用 float32 落盘')
        resolved, out_dtype = 'float32', 'float32'
        repack_scale, repack_tag = 1, None
    else:
        repack_scale, repack_tag = (int16_scale or 1), None

    _emit(progress_callback, 85, f'正在转为 {resolved} 并压缩（{raster_io.describe()}）...')
    _repack_all(saved_files, out_dtype, src_scale=repack_scale,
                scale_factor_tag=repack_tag, logger=deps.get('logger'))

    if not saved_files:
        raise RuntimeError('指数导出未产出任何文件')
    write_run_log(
        save_dir, file_name, '指数计算器导出',
        {
            '指数': {
                '名称': index_name,
                '公式': formula,
                '是否为注册表原版公式': _int16_scale_for(index_name, formula) is not None,
                '有效区间（区间外掩为 NoData）': (get_index(index_name) or {}).get('valid_range'),
            },
            '数据来源': {
                '模式': 'MODIS 时序合成' if mode == 'modis_timeseries' else ('时序合成' if mode == 'timeseries' else '单景'),
                '影像 ID': data.get('image_id') if mode == 'single' else None,
                '合成参数': data.get('params') if mode in ('timeseries', 'modis_timeseries') else None,
                '空间分辨率(m)': scale,
            },
            '落盘格式': {
                '数据类型': resolved,
                'Int16 定标系数': f'×{int16_scale}' if resolved.startswith('int') else None,
                '传输定标': f'×{int16_scale}' if int16_scale else '无（Float32 直传）',
                '压缩': raster_io.describe(),
            },
        },
        saved_files=saved_files,
        roi_data=roi_payload_for_log(to_roi_geojson(roi, logger=deps.get('logger')), data),
        logger=deps.get('logger'),
    )
    _emit(progress_callback, 100, '下载完成')
    return {'saved_files': saved_files, 'output_dir': save_dir}
