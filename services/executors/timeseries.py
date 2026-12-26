import os

import ee

from indices import NDVI_MAX, NDVI_MIN, int16_scale_for as index_scale_for
from processors.base import SatelliteProcessor
from services.executors.common import (
    _download_image_with_band_stacking,
    _emit,
    _make_progress_mapper,
    _repack_all,
    scale_suffix,
    time_label_for_index,
)
from services.params_service import (
    REFLECTANCE_SCALE,
    parse_index_dtype,
    image_output_dtype,
    parse_tiling,
)
from services.preview_service import load_timeseries_inputs
from utils import raster_io
from utils.naming import sanitize_filename, to_pinyin
from utils.performance import BatchOperations
from utils.run_log import write_run_log, roi_payload_for_log

def _execute_timeseries_download(data, deps, progress_callback):
    processor, params, roi, collection = load_timeseries_inputs(
        data, data, deps, processor=deps['processor']
    )
    downloader = deps['downloader']
    _emit(progress_callback, 2, 'ROI 已解析，正在准备下载参数...')
    roi_geojson = deps['to_roi_geojson'](roi, logger=deps['logger'])
    _emit(progress_callback, 4, '正在获取 GEE 影像集合...')
    if not collection:
        raise RuntimeError('无法获取时序影像集合')
    selected_indices = params.get('indices', []) or []

    # 该数据源预处理后实际产出的波段（客户端已知，不需要 getInfo）
    available_source_bands = SatelliteProcessor.produced_bands(
        params.get('data_source'), polarization=params.get('s1_polarization')
    )
    skipped_indices = SatelliteProcessor.unsupported_indices(
        selected_indices, available_source_bands, params.get('data_source')
    )
    if skipped_indices and deps.get('logger'):
        deps['logger'].warning(
            '以下指数在数据源 %s 下不可计算，已跳过: %s',
            params.get('data_source'), skipped_indices
        )
    if skipped_indices:
        _emit(progress_callback, 5, f"以下指数当前数据源不支持，已跳过: {', '.join(skipped_indices)}")

    calc_indices = SatelliteProcessor.supported_indices(
        selected_indices, available_source_bands, params.get('data_source')
    )
    analysis_collection = processor.prepare_collection_for_indices(
        collection, roi, calc_indices,
        data_source=params.get('data_source'),
        available_bands=available_source_bands,
    )
    _emit(progress_callback, 8, '正在按前端设置进行合成...')
    composite_img, indexed_col, _ = processor.composite_time_series(
        analysis_collection,
        params['start_year'], params['end_year'],
        params['start_month'], params['end_month'], roi,
        method=params['composite_method'], **({'bap_params': params} if 'bap' in params else {}), time_granularity=params['time_granularity'],
        is_continuous=params['is_continuous'], year_step=params.get('year_step', 1),
        data_source=params.get('data_source'), available_bands=available_source_bands,
    )
    should_compute_indices = (data.get('download_type', 'image') == 'indices' and bool(selected_indices))
    index_options = {
        'selected_indices': calc_indices,
        'available_bands': available_source_bands,
        'data_source': params.get('data_source'),
    }
    if params['time_granularity'] == '多年合成':
        if composite_img:
            final_image = (
                processor.calculate_indices(composite_img, roi, index_options)
                if (should_compute_indices and calc_indices) else composite_img
            )
            final_collection = ee.ImageCollection([final_image])
        else:
            final_collection = None
    else:
        if indexed_col:
            final_collection = (
                indexed_col.map(lambda img: processor.calculate_indices(img, roi, index_options))
                if (should_compute_indices and calc_indices) else indexed_col
            )
        else:
            final_collection = None
    _emit(progress_callback, 15, '正在读取可下载波段信息...')
    collection_info = BatchOperations.prepare_download_info(final_collection) if final_collection else {'count': 0, 'labels': [], 'bands': []}
    if not final_collection or collection_info.get('count', 0) == 0:
        raise RuntimeError('无可下载的时序影像')

    custom_download_path = data.get('custom_download_path')
    if custom_download_path:
        custom_download_path = os.path.join(custom_download_path, 'TimeSeries')
        os.makedirs(custom_download_path, exist_ok=True)

    download_type = data.get('download_type', 'image')
    split_tiles = data.get('split_tiles', False)
    tile_rows, tile_cols = parse_tiling(data)
    default_bands = available_source_bands if params['data_source'] == 'Sentinel-1' else ['Blue', 'Green', 'Red']
    selected_bands = list(dict.fromkeys(data.get('selected_bands', default_bands)))
    if any(str(band).startswith('bap_') for band in selected_bands):
        raise ValueError('请通过 bap.outputs 指定 BAP 辅助波段')
    merge_bands = data.get('merge_bands', True)

    download_base_dir = custom_download_path.strip() if custom_download_path and custom_download_path.strip() else deps['config_cls'].get_download_dir()
    region_py = to_pinyin(deps['extract_region_name'](data))
    download_base = os.path.join(download_base_dir, region_py)
    os.makedirs(download_base, exist_ok=True)
    data_source_short = sanitize_filename(
        params['data_source'].replace('系列', '').replace('-', '').replace(' ', '')
    )
    # composite_method 来自前端，必须清洗（\ / : * ? " < > | 都会让写文件失败）
    composite_method = sanitize_filename(params['composite_method'], max_length=32)
    dl_scale = deps['config_cls'].get_scale(params['data_source'])
    count = collection_info.get('count', 0)
    img_list = final_collection.toList(count)
    labels = collection_info.get('labels', []) or []
    available_bands = collection_info.get('bands', []) or []
    saved_files = []
    auxiliary = params.get('bap', {}).get('outputs', []) if download_type == 'image' else []
    total_items = count * (1 + int(bool(auxiliary))) if download_type == 'image' else count * len([idx for idx in params['indices'] if idx in available_bands])
    completed_items = 0

    # 落盘格式：反射率与指数分开选。反射率默认 Int16 ×10000（与 Landsat C2 L2、
    # Sentinel-2 L2A 官方产品同口径），指数默认 Float32（拿到就能算）。
    reflectance_dtype = image_output_dtype(data, selected_bands)
    index_dtype = parse_index_dtype(data)

    def process_download(image, bands, prefix, output_folder, item_label=None,
                         is_reflectance=False, is_metadata=False):
        nonlocal completed_items
        os.makedirs(output_folder, exist_ok=True)
        valid_bands = [b for b in bands if b in available_bands]
        if is_metadata and len(valid_bands) != len(bands):
            raise ValueError('合成结果缺少请求的 BAP 辅助波段')
        if not valid_bands:
            # 跳过的条目也要计数，否则后续条目的进度区间整体左移
            completed_items += 1
            return
        label_text = item_label or prefix
        item_start = (completed_items / max(total_items, 1)) * 100
        item_end = ((completed_items + 1) / max(total_items, 1)) * 100
        item_progress = _make_progress_mapper(progress_callback, item_start, item_end, label_text)

        # 选了 int16 就在 **GEE 侧** 定标转整型：传输字节数减半，落盘也直接
        # 是整型，不用来回转换。系数写进文件名（用户一眼看得见）+ band scale
        # 元数据（QGIS / rasterio 能自动还原）。
        source = image
        scale_factor = 1
        if is_reflectance and reflectance_dtype == 'int16':
            scale_factor = REFLECTANCE_SCALE
        elif not is_metadata and not is_reflectance and index_dtype == 'int16':
            # 一次只下一个指数，所以系数是确定的
            scale_factor = index_scale_for(valid_bands[0]) or 1
            if scale_factor == 1 and deps.get('logger'):
                deps['logger'].warning(
                    f'{valid_bands[0]} 量程无法安全定标为 int16，本次按 float32 输出'
                )
        if scale_factor != 1:
            source = image.select(valid_bands).multiply(scale_factor).toInt16()
            prefix = f'{prefix}{scale_suffix(scale_factor)}'

        final_files = _download_image_with_band_stacking(
            downloader=downloader,
            source_image=source,
            roi=roi,
            save_dir=output_folder,
            prefix=prefix,
            bands=valid_bands,
            scale=dl_scale,
            split_tiles=split_tiles,
            rows=tile_rows,
            cols=tile_cols,
            roi_geojson=roi_geojson,
            clip_geometry=None,
            progress_callback=item_progress,
            progress_label=label_text,
            merge_bands=merge_bands and not is_metadata,
            resume_source={'type': download_type, 'params': params, 'factor': scale_factor},
            logger=deps.get('logger'),
        )
        if final_files:
            # 拼接失败时返回的是全部单波段文件 —— 一并登记、一并重打包
            saved_files.extend(final_files)
            # 定标过就保留整型、只把系数写进元数据；没定标就按浮点重打包。
            # 无论哪条路都会走一遍 repack —— 那里才是统一 ZSTD 压缩的地方。
            out_dtype = 'int16' if scale_factor != 1 else 'float32'
            _repack_all(final_files, out_dtype, src_scale=1,
                        scale_factor_tag=(scale_factor if scale_factor != 1 else None),
                        logger=deps.get('logger'))
        completed_items += 1

    for i in range(count):
        progress = int((i / max(count, 1)) * 100)
        time_label = time_label_for_index(labels, i, params.get('start_year'))
        _emit(progress_callback, progress, f'处理中: {time_label}')
        img = ee.Image(img_list.get(i))
        if download_type == 'image':
            band_str = ''.join([b[0] for b in selected_bands[:6]])
            prefix = sanitize_filename(
                f'{region_py}_{data_source_short}_{composite_method}_{band_str}_{time_label}'
            )
            process_download(img, selected_bands, prefix, download_base,
                             f'下载影像 {time_label}', is_reflectance=True)
            if auxiliary:
                process_download(img, auxiliary, f'{prefix}_QA', download_base,
                                 f'下载 BAP 辅助波段 {time_label}', is_metadata=True)
        else:
            for idx in params['indices']:
                if idx in available_bands:
                    prefix = sanitize_filename(
                        f'{region_py}_{data_source_short}_{composite_method}_{idx}_{time_label}'
                    )
                    process_download(img, [idx], prefix, download_base, f'下载指数 {idx} {time_label}')

    write_run_log(
        download_base,
        sanitize_filename(f'{region_py}_{data_source_short}_{composite_method}'),
        '时序下载',
        {
            '数据与时间': {
                '数据源': params.get('data_source'),
                '起止年份': f"{params.get('start_year')} - {params.get('end_year')}",
                '起止月份': f"{params.get('start_month')} - {params.get('end_month')}",
                '连续时序': params.get('is_continuous'),
                '时间粒度': params.get('time_granularity'),
                '年步长': params.get('year_step'),
                '合成方法': params.get('composite_method'),
                **({'BAP': params['bap']} if 'bap' in params else {}),
                '最大云量(%)': params.get('max_cloud'),
                '影像数': count,
            },
            '云掩膜设置': {
                'Landsat QA': params.get('qa_mask'),
                'HLS Fmask': params.get('hls_fmask'),
                'Sentinel-2 Cloud Score+ 阈值': params.get('s2_cloud_threshold'),
            },
            '导出内容': {
                '导出类型': '反射率波段' if download_type == 'image' else '指数',
                '波段': selected_bands if download_type == 'image' else None,
                '指数': params.get('indices') if download_type != 'image' else None,
                '空间分辨率(m)': dl_scale,
                '分块': f'{tile_rows} × {tile_cols}' if split_tiles else '否',
                '合并为多波段': merge_bands,
            },
            '落盘格式': {
                '反射率': reflectance_dtype,
                '指数': index_dtype,
                'Int16 定标系数': ('反射率 ×%d' % REFLECTANCE_SCALE
                                   if reflectance_dtype == 'int16' else None),
                '压缩': raster_io.describe(),
                'FVC 的 NDVI 端元': f'{NDVI_MIN} ~ {NDVI_MAX}',
            },
        },
        saved_files=saved_files,
        roi_data=roi_payload_for_log(roi_geojson, data),
        logger=deps.get('logger'),
    )
    _emit(progress_callback, 100, '下载完成')
    return {'saved_files': saved_files, 'output_dir': download_base}
