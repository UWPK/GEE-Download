import os
from datetime import datetime, timezone

from services.executors.common import (
    _download_image_with_band_stacking,
    _emit,
    _make_progress_mapper,
    _repack_all,
)
from services.params_service import (
    REFLECTANCE_SCALE,
    image_output_dtype,
    parse_tiling,
)
from utils import raster_io
from utils.naming import sanitize_filename, to_pinyin
from utils.performance import BatchOperations
from utils.run_log import write_run_log, roi_payload_for_log

def _execute_single_scene_download(data, deps, progress_callback):
    processor = deps['processor']
    downloader = deps['downloader']
    roi_obj = deps['get_roi_object'](data, processor, logger=deps['logger'])
    if not roi_obj:
        raise RuntimeError('ROI无效')
    roi = roi_obj.geometry()
    roi_geojson = deps['to_roi_geojson'](roi, logger=deps['logger'])
    image_id = data.get('id') or (data.get('ids') or [None])[0]
    satellite = downloader._resolve_satellite(image_id, data.get('satellite'))
    defaults = ['VV', 'VH'] if satellite == 'Sentinel-1' else ['Blue', 'Green', 'Red']
    bands = list(dict.fromkeys(data.get('bands', defaults)))
    clip = data.get('clip', False)
    download_raw = data.get('download_raw', False)
    download_masked = data.get('download_masked', True)
    split_tiles = data.get('split_tiles', False)
    rows, cols = parse_tiling(data, rows_key='rows', cols_key='cols')
    custom_download_path = data.get('custom_download_path')
    if custom_download_path:
        custom_download_path = os.path.join(custom_download_path, 'SingleScene')
        os.makedirs(custom_download_path, exist_ok=True)
    raw_img, masked_img = downloader.get_download_pair(image_id, satellite, None)
    region_py = to_pinyin(deps['extract_region_name'](data))
    image_info = BatchOperations.get_image_info(
        raw_img,
        ['system:time_start'],
        include_bands=(download_raw or download_masked)
    )
    ts = image_info.get('properties', {}).get('system:time_start')
    if ts:
        date_str = datetime.fromtimestamp(ts / 1000, tz=timezone.utc).strftime('%Y%m%d')
    else:
        date_str = datetime.now().strftime('%Y%m%d')
        deps['logger'].warning('影像缺少 system:time_start 属性，使用当前日期作为文件名')
    download_base_dir = custom_download_path.strip() if custom_download_path and custom_download_path.strip() else deps['config_cls'].get_single_download_dir()
    save_dir = os.path.join(download_base_dir, region_py)
    os.makedirs(save_dir, exist_ok=True)
    satellite_short = satellite.replace(' ', '').replace('-', '')
    dl_scale = 10 if 'Sentinel' in satellite else 30
    clip_tag = '_CLIP' if clip else ''
    downloaded_files = []
    available_bands = image_info.get('bands', []) or []
    raw_available = available_bands if download_raw else []
    masked_available = available_bands if download_masked else []
    total_items = int(bool(download_raw)) + int(bool(download_masked))
    completed_items = 0

    reflectance_dtype = image_output_dtype(data, bands)

    def download_image(source_image, suffix, available, item_label):
        nonlocal completed_items
        valid_bands = [b for b in bands if b in available]
        if not valid_bands:
            return
        band_str = ''.join([b[0] for b in valid_bands[:6]])
        prefix = sanitize_filename(
            f'{region_py}_{satellite_short}_{band_str}_{date_str}_{suffix}{clip_tag}'
        )
        item_start = (completed_items / max(total_items, 1)) * 100
        item_end = ((completed_items + 1) / max(total_items, 1)) * 100
        item_progress = _make_progress_mapper(progress_callback, item_start, item_end, item_label)

        # 单景下载的就是反射率：选了 int16 就在 GEE 侧 ×10000 转整型
        if reflectance_dtype == 'int16':
            source_image = source_image.select(valid_bands) \
                                       .multiply(REFLECTANCE_SCALE).toInt16()

        final_files = _download_image_with_band_stacking(
            downloader=downloader,
            source_image=source_image,
            roi=roi,
            save_dir=save_dir,
            prefix=prefix,
            bands=valid_bands,
            scale=dl_scale,
            split_tiles=split_tiles,
            rows=rows,
            cols=cols,
            roi_geojson=roi_geojson,
            clip_geometry=roi if clip else None,
            progress_callback=item_progress,
            progress_label=item_label,
            resume_source={'image_id': image_id, 'satellite': satellite, 'dtype': reflectance_dtype,
                           'variant': suffix, 'clip': clip},
            logger=deps.get('logger'),
        )
        if final_files:
            downloaded_files.extend(final_files)
            _repack_all(final_files, reflectance_dtype, src_scale=1,
                        scale_factor_tag=(REFLECTANCE_SCALE
                                          if reflectance_dtype == 'int16' else None),
                        logger=deps.get('logger'))
        completed_items += 1

    if download_raw:
        download_image(raw_img, 'RAW', raw_available, '下载原始影像')
    if download_masked:
        download_image(masked_img, 'MASKED', masked_available, '下载去云影像')

    if not downloaded_files:
        raise RuntimeError('单景下载未生成文件，请检查波段选择和下载类型')
    write_run_log(
        save_dir, sanitize_filename(f'{region_py}_{satellite_short}_{date_str}'),
        '单景下载',
        {
            '影像': {
                '影像 ID': image_id,
                '卫星': satellite,
                '成像日期': date_str,
                '空间分辨率(m)': dl_scale,
            },
            '导出内容': {
                '波段': bands,
                '原始影像': download_raw,
                '去云影像': download_masked,
                '按 ROI 裁剪': clip,
                '分块': f'{rows} × {cols}' if split_tiles else '否',
            },
            '落盘格式': {
                '反射率': reflectance_dtype,
                'Int16 定标系数': (f'×{REFLECTANCE_SCALE}'
                                   if reflectance_dtype == 'int16' else None),
                '压缩': raster_io.describe(),
            },
        },
        saved_files=downloaded_files,
        roi_data=roi_payload_for_log(roi_geojson, data),
        logger=deps.get('logger'),
    )
    _emit(progress_callback, 100, '下载完成')
    return {'saved_files': downloaded_files, 'output_dir': save_dir}
