import os
import time

from services.executors.common import (
    _emit,
    _make_progress_mapper,
    _safe_remove,
    _sleep_with_cancel,
    download_and_merge_tiles,
)
from services.params_service import parse_tiling
from utils.exceptions import NonRetryableError, ROIError, TaskCancelledError
from utils.naming import sanitize_filename, to_pinyin
from utils.run_log import write_run_log, roi_payload_for_log
from utils.landcover_export import prepare_landcover_export

def _execute_landcover_download(data, deps, progress_callback):
    started = time.monotonic()
    _emit(progress_callback, 1, '正在准备研究区域...')
    lc_processor = deps['landcover_processor_cls']()
    roi = deps['get_roi_geometry_from_request'](data, lc_processor, logger=deps['logger'])
    # get_roi_geometry_from_request 已校验 None/Empty，这里二次保险
    if roi is None:
        raise ROIError('研究区域无效：无法解析几何')
    roi_geojson = deps['to_roi_geojson'](roi, logger=deps['logger'])
    dataset_key = data.get('dataset')
    year = data.get('year')
    start_date = data.get('start_date')
    end_date = data.get('end_date')
    split_tiles = data.get('split_tiles', True)
    tile_rows, tile_cols = parse_tiling(data)
    custom_download_path = data.get('custom_download_path', '')
    if custom_download_path:
        custom_download_path = os.path.join(custom_download_path, 'LandCover')
        os.makedirs(custom_download_path, exist_ok=True)
    config = lc_processor.DATASETS_CONFIG[dataset_key]
    coding = lc_processor.resolve_coding(config, data.get('coding'))
    image = lc_processor.get_landcover_data(
        dataset_key, roi, year, start_date, end_date,
        coding=coding, bands=data.get('bands'),
    )
    image, storage = prepare_landcover_export(image, config, coding)
    if deps.get('logger'):
        deps['logger'].info(
            '土地覆盖导出类型=%s，NoData=%s；准备耗时=%.3fs',
            storage['dtype'], storage['nodata'], time.monotonic() - started,
        )
    region_py = to_pinyin(deps['extract_region_name'](data))
    if config['time_type'] == 'annual' and year:
        time_str = str(year)
    elif config['time_type'] == 'range' and start_date and end_date:
        time_str = f"{start_date.replace('-', '')}_{end_date.replace('-', '')}"
    elif config.get('product_kind') == 'terrain':
        time_str = 'GLO30' if dataset_key == 'Copernicus_DEM' else '30m'
    else:
        time_str = str(config.get('year', '单期'))
    download_base_dir = custom_download_path.strip() if custom_download_path and custom_download_path.strip() else deps['config_cls'].get_landcover_dir()
    save_dir = os.path.join(download_base_dir, region_py)
    os.makedirs(save_dir, exist_ok=True)
    coding_tag = 'dem' if config.get('product_kind') == 'terrain' else ('remap' if coding == 'remapped' else 'orig')
    prefix = sanitize_filename(f"{region_py}_{dataset_key.replace('_', '')}_{time_str}_{coding_tag}")
    scale = config['scale']
    saved_files = []
    _emit(progress_callback, 10, '正在下载土地覆盖数据...')
    if split_tiles:
        tile_dir = os.path.join(save_dir, prefix)
        # 不再清空：已完成的瓦片是断点续传的本钱。半成品一律叫 `.part`
        # （不匹配 merge_tiles 的 `*.tif`），download_tiles 会先扫掉它们。
        os.makedirs(tile_dir, exist_ok=True)
        merged_ok = False
        try:
            last_error = None
            merged_path = None
            tile_stat = {}
            mapper = _make_progress_mapper(progress_callback, 10, 80, '下载土地覆盖分块')
            for attempt in range(4):
                try:
                    merged_path, tile_stat = download_and_merge_tiles(
                        lc_processor, image, roi, tile_dir, prefix, scale,
                        tile_rows, tile_cols, roi_geojson=roi_geojson,
                        progress_callback=mapper,
                        progress_label='下载土地覆盖分块',
                        resume_source={'dataset': dataset_key, 'year': year, 'coding': coding,
                                       'start': start_date, 'end': end_date, 'bands': data.get('bands')},
                        logger=deps.get('logger'),
                    )
                    last_error = None
                    break
                except TaskCancelledError:
                    raise
                except NonRetryableError:
                    # 本地 GDAL/文件系统失败，重试注定同样结果
                    raise
                except Exception as exc:
                    last_error = exc
                    if deps.get('logger'):
                        deps['logger'].warning('土地覆盖分块下载第 %d 次失败: %s', attempt + 1, exc)
                    if attempt < 3:
                        _sleep_with_cancel(
                            30 * (2 ** attempt), progress_callback, 10,
                            lambda left, a=attempt: (
                                f'土地覆盖分块 | 网络异常，{left} 秒后重试 ({a + 1}/3)...'
                            ),
                        )
            if last_error is not None:
                raise last_error
            if tile_stat.get('skipped'):
                _emit(progress_callback, 80,
                      f'续传：跳过 {tile_stat["skipped"]}/{tile_stat.get("total", "?")} 块')
            merged_name = f'{prefix}.tif'
            final_merged_path = os.path.join(save_dir, merged_name)
            os.replace(merged_path, final_merged_path)
            saved_files.append(final_merged_path)
            merged_ok = True
        finally:
            if merged_ok:
                _safe_remove(tile_dir, deps.get('logger'))
            elif deps.get('logger'):
                deps['logger'].info(
                    f'保留瓦片目录 {os.path.basename(tile_dir)}，重跑该任务会从这里继续'
                )
    else:
        # 非分块路径与分块路径同一套待遇：进度上下文（tqdm 补丁）、
        # 网络重试壳、退避期逐秒取消。原实现是裸 geemap 调用，
        # 下载期间进度不动、取消无响应、一次网络抖动就整个任务失败。
        output_file = os.path.join(save_dir, f'{prefix}.tif')
        downloader = deps['downloader']
        mapper = _make_progress_mapper(progress_callback, 10, 90, '下载土地覆盖')
        last_error = None
        for attempt in range(4):
            try:
                downloader.download_image_single(
                    image, roi, output_file, scale=scale,
                    progress_callback=mapper, progress_label='下载土地覆盖',
                )
                last_error = None
                break
            except TaskCancelledError:
                raise
            except NonRetryableError:
                raise
            except Exception as exc:
                last_error = exc
                if deps.get('logger'):
                    deps['logger'].warning('土地覆盖下载第 %d 次失败: %s', attempt + 1, exc)
                if attempt < 3:
                    _sleep_with_cancel(
                        30 * (2 ** attempt), progress_callback, 10,
                        lambda left, a=attempt: (
                            f'土地覆盖下载 | 网络异常，{left} 秒后重试 ({a + 1}/3)...'
                        ),
                    )
        if last_error is not None:
            raise last_error
        if not (os.path.exists(output_file) and os.path.getsize(output_file) > 0):
            raise RuntimeError('土地覆盖下载结果无效（文件缺失或为空）')
        saved_files.append(output_file)
    if not saved_files:
        raise RuntimeError('土地覆盖下载未产出任何文件')
    write_run_log(
        save_dir, prefix, '土地覆盖下载',
        {
            '数据集': {
                '数据集': dataset_key,
                '分类编码': '重分类 1…N' if coding == 'remapped' else '原始分类',
                '时相': time_str,
                '年份': year,
                '起止日期': f'{start_date} ~ {end_date}' if start_date else None,
                '空间分辨率(m)': scale,
            },
            '导出内容': {
                '分块': f'{tile_rows} × {tile_cols}' if split_tiles else '否',
                '数据类型': storage['dtype'],
                'NoData': storage['nodata'],
                '类型说明': storage['note'],
                '总耗时(秒)': round(time.monotonic() - started, 2),
            },
        },
        saved_files=saved_files,
        roi_data=roi_payload_for_log(roi_geojson, data),
        logger=deps.get('logger'),
    )
    _emit(progress_callback, 100, '下载完成')
    return {'saved_files': saved_files, 'output_dir': save_dir}
