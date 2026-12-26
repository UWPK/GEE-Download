import os
import shutil
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime

import ee

from indices import NDVI_MAX, NDVI_MIN, get_index, int16_scale_for as index_scale_for
from processors.base import SatelliteProcessor
from services.modis_params_service import parse_modis_params, validate_modis_params
from services.params_service import (
    REFLECTANCE_SCALE,
    parse_index_dtype,
    parse_reflectance_dtype,
    parse_tiling,
)
from services.raster_service import RasterService
from services.roi_service import index_roi_geometry as _to_ee_geometry
from utils import raster_io
from utils.exceptions import NonRetryableError, TaskCancelledError, ROIError
from utils.naming import sanitize_filename, to_pinyin
from utils.run_log import write_run_log
from utils.performance import BatchOperations


MODIS_OUTPUT_CRS = 'EPSG:4326'
MODIS_NODATA = -9999.0

# 防御性 __all__：执行器现在都用显式导入，但如果将来有人重新写
# `from services.executors.common import *`，没有这份清单的话
# 所有下划线助手都不会被导入 —— 曾经因此导致全部下载任务 NameError。
__all__ = [
    'os', 'shutil', 'time', 'datetime', 'ee',
    'NDVI_MAX', 'NDVI_MIN', 'get_index', 'index_scale_for',
    'SatelliteProcessor', 'parse_modis_params', 'validate_modis_params',
    'REFLECTANCE_SCALE', 'parse_index_dtype', 'parse_reflectance_dtype',
    'parse_tiling', 'raster_io',
    'NonRetryableError', 'TaskCancelledError', 'ROIError',
    'sanitize_filename', 'to_pinyin', 'write_run_log', 'BatchOperations',
    'MODIS_OUTPUT_CRS', 'MODIS_NODATA',
    'time_label_for_index', '_emit', '_emit_quietly', '_to_ee_geometry',
    '_make_progress_mapper', '_safe_remove', 'check_cancelled',
    '_sleep_with_cancel', 'download_and_merge_tiles',
    '_download_image_with_band_stacking', '_download_ee_image',
    '_normalize_formula', '_int16_scale_for', 'scale_suffix', '_repack_all',
    'BAND_DOWNLOAD_WORKERS', '_LockedProgress',
]


# 波段级并发。默认路径（split_tiles=False）下每个波段是一次独立的 geedim 下载，
# 串行时约 13.2s，3 路并行 5.7s（2.30×；3 轮交替实测中位数，产物逐像元一致）。
# 注意这是**三层并发**的外层：波段 × fishnet 块（RasterService.TILE_BLOCK_WORKERS）
# × geedim 内部瓦片线程。实测 2 路反而不如 3 路（次线性），不要盲目往上加。
BAND_DOWNLOAD_WORKERS = 3


class _LockedProgress:
    """把 progress_callback 包成线程安全 —— 并行波段共用同一个回调。

    Worker 传进来的 `TaskSignals` 有可变状态字典、背后还写 SQLite；
    串行版同一时刻只有一个波段在跑，从来不需要担心这件事。
    `check_cancelled` 也必须走同一把锁，否则取消检查会和进度写入并发。
    """

    def __init__(self, inner, lock):
        self._inner = inner
        self._lock = lock

    def __call__(self, progress, message):
        if self._inner is None:
            return None
        with self._lock:
            return self._inner(progress, message)

    def check_cancelled(self):
        checker = getattr(self._inner, 'check_cancelled', None)
        if callable(checker):
            with self._lock:
                return checker()
        return None


def time_label_for_index(labels, index, start_year):
    """逐景对位取时间标签。缺属性时带序号，避免多景共用同一 prefix 互相覆盖。"""
    raw = None
    if 0 <= index < len(labels):
        raw = labels[index]
    if raw not in (None, ''):
        return str(raw).replace('年', '').replace('月', '').replace('_', '')
    year = start_year if start_year not in (None, '') else 'item'
    return f'{year}_{index + 1:02d}'

def _emit(progress_callback, progress, message):
    if progress_callback:
        progress_callback(progress, message)


def _make_progress_mapper(progress_callback, start, end, label=''):
    start = float(start)
    end = float(end)
    span = max(0.0, end - start)

    def _mapper(progress, message):
        mapped = int(round(start + span * (max(0, min(100, progress)) / 100.0)))
        text = message or label or '处理中'
        if label and label not in text:
            text = f'{label} | {text}'
        _emit(progress_callback, mapped, text)

    # 透传取消检查：_sleep_with_cancel 靠这个属性做逐秒取消响应。
    # 不透传的话退避期取消只能等 5 秒一次的 emit 兜底。
    checker = getattr(progress_callback, 'check_cancelled', None)
    if callable(checker):
        _mapper.check_cancelled = checker

    return _mapper


def _safe_remove(path, logger=None):
    """删除文件或目录。失败时告警而不是静默吞掉 —— Windows 上 GDAL 句柄
    未释放会导致 PermissionError，静默 pass 会让 tile 目录永久堆积在用户盘上。"""
    try:
        if os.path.isfile(path):
            os.remove(path)
        elif os.path.isdir(path):
            shutil.rmtree(path)
    except Exception as exc:
        if logger:
            logger.warning('清理临时文件失败 %s: %s', path, exc)


def _emit_quietly(progress_callback, progress, message):
    """在 except/finally 里发进度用这个。

    普通 _emit 会在任务被请求取消时抛 TaskCancelledError，如果放在 except 块里
    就会顶替掉原始异常，让真实失败原因（例如 User memory limit exceeded）
    永久丢失，数据库里只剩一句"任务已取消"。
    """
    try:
        _emit(progress_callback, progress, message)
    except Exception:
        pass


def check_cancelled(progress_callback):
    """Cancel check that does not write progress. TaskSignals exposes this."""
    if progress_callback is None:
        return
    checker = getattr(progress_callback, 'check_cancelled', None)
    if callable(checker):
        checker()


def _sleep_with_cancel(seconds, progress_callback, progress, message_fn):
    """可被取消打断的等待。

    原实现是一次 time.sleep(30/60/120)：用户点取消后要干等最多 210 秒，
    期间还会把 TaskCancelledError 当成"网络异常"重下 3 遍。
    """
    remaining = int(seconds)
    total = remaining
    while remaining > 0:
        check_cancelled(progress_callback)
        if remaining == total or remaining % 5 == 0:
            _emit(progress_callback, progress, message_fn(remaining))
        time.sleep(1)
        remaining -= 1


def download_and_merge_tiles(
    downloader, image, roi, tile_dir, prefix, scale, rows, cols,
    roi_geojson=None, progress_callback=None, progress_label=None, logger=None,
    resume_source=None,
):
    """Shared tile download + merge used by band-stacking and landcover."""
    os.makedirs(tile_dir, exist_ok=True)
    tile_stat = downloader.download_tiles(
        image, roi, tile_dir, prefix,
        scale=scale, rows=rows, cols=cols,
        progress_callback=progress_callback,
        progress_label=progress_label,
        logger=logger,
        **({'resume_source': resume_source} if resume_source is not None else {}),
    ) or {}
    merged_name = f'{prefix}.tif'
    if not downloader.merge_tiles(
        tile_dir, merged_name, roi_geojson=roi_geojson, prefix=prefix
    ):
        # 本地 GDAL 性质的失败：重试网络请求救不了它，必须立即上抛
        raise NonRetryableError(f'{prefix} 分块合并失败（本地 GDAL 合并错误）')
    merged_path = os.path.join(tile_dir, merged_name)
    if not (os.path.exists(merged_path) and os.path.getsize(merged_path) > 0):
        raise NonRetryableError(f'{prefix} 合并结果无效（本地文件缺失或为空）')
    return merged_path, tile_stat


def _download_image_with_band_stacking(
    downloader, source_image, roi, save_dir, prefix, bands, scale,
    split_tiles=False, rows=2, cols=2, roi_geojson=None, clip_geometry=None,
    progress_callback=None, progress_label=None,
    merge_bands=True, max_retries=3, retry_delay=30, logger=None,
    resume_dtype=None, resume_source=None,
):
    """
    下载影像波段，支持自动重试和单波段/合并模式

    Args:
        merge_bands: True=合并为多波段TIFF, False=保留单波段文件
        max_retries: 网络失败后最大重试次数
        retry_delay: 重试间隔秒数（每次翻倍）

    Returns:
        list[str]: 本次产出的**全部**成果文件。拼接成功时是单元素列表
        （多波段 tif）；拼接失败时是全部单波段文件 —— 用户已付出的下载
        时间必须体现在 saved_files / run log / 校验里，不能只报第一个。
    """
    valid_bands = list(bands or [])
    if not valid_bands:
        return []
    if len(set(valid_bands)) != len(valid_bands):
        raise ValueError('波段列表包含重复项，请检查波段选择')

    os.makedirs(save_dir, exist_ok=True)
    # 已成功下载、可用于拼接的波段文件
    temp_band_files = []
    # 所有本次可能产生的中间产物（含失败的半成品），用于 finally 清理。
    # 原实现只在下载**成功后**才登记文件，失败/取消时写了一半的 tif
    # 既不在清理列表里也不会被删，直接留在用户输出目录里冒充正常成果。
    artifacts = []
    temp_band_dirs = []
    stack_succeeded = False
    geom_digest = RasterService.geom_digest_from_geojson(roi_geojson)
    # 老调用方沿用已有续传格式。带来源的下载只信任本次来源已完成的波段。
    if resume_source is None:
        resume_ok = RasterService.band_resume_matches(save_dir, prefix, scale, geom_digest)
        reusable = set(valid_bands) if resume_ok else set()
        if not resume_ok:
            for band in valid_bands:
                _safe_remove(os.path.join(save_dir, f'{prefix}_{band}.tif'), logger)
    else:
        existing = RasterService.read_band_manifest(save_dir, prefix)
        expected = RasterService.band_manifest_payload(prefix, scale, geom_digest)
        expected['source'] = resume_source
        reusable = set()
        if geom_digest and isinstance(existing, dict) and all(existing.get(k) == v for k, v in expected.items()):
            completed = existing.get('completed_bands')
            if isinstance(completed, list):
                reusable = set(valid_bands).intersection(b for b in completed if isinstance(b, str))

    completed_bands = reusable.copy()

    def save_progress():
        RasterService.write_band_manifest(
            save_dir, prefix, scale, geom_digest, source=resume_source, completed=completed_bands,
        )

    # 先落盘，再替换任何同名文件，防止中断后把旧波段认作新任务成果。
    if not reusable:
        save_progress()

    # 锁与共享状态必须定义在 try **之前** —— finally 要用它们做快照，
    # 而 finally 只在下面的 try 内异常时才跑，这里定义就总是可见。
    book_lock = threading.Lock()
    callback_lock = threading.Lock()
    done_bands = {'n': 0}
    band_outputs = {
        band: os.path.join(save_dir, f'{prefix}_{band}.tif') for band in valid_bands
    }
    safe_callback = _LockedProgress(progress_callback, callback_lock)

    def current_percent():
        with book_lock:
            finished = done_bands['n']
        return int(round(finished / total_steps * 100))

    def run_band(band):
        """单个波段的完整下载（含重试），等价于原串行循环的一轮。"""
        check_cancelled(progress_callback)

        band_image = source_image.select([band])
        if clip_geometry is not None:
            band_image = band_image.clip(clip_geometry)
        band_prefix = f'{prefix}_{band}'
        band_output = band_outputs[band]

        existing_usable = (
            band in reusable and os.path.isfile(band_output) and os.path.getsize(band_output) > 0
        )
        if existing_usable:
            # 非空不等于完好：硬杀/断电留下的半成品不能混进拼接。
            # 有 GDAL 就真开一次校验；没有（如测试桩）退回"非空即可"。
            usable_check = getattr(downloader, 'tile_is_usable', None)
            if callable(usable_check):
                existing_usable = usable_check(band_output)
            if existing_usable and resume_dtype:
                try:
                    import rasterio
                    with rasterio.open(band_output) as existing:
                        existing_usable = all(dtype == resume_dtype for dtype in existing.dtypes)
                except Exception:
                    existing_usable = False
        if existing_usable:
            # 上一轮已完成的波段成品是续传资本，跳过下载且不进 artifacts。
            # 必须同时匹配 scale/ROI 指纹，否则会把换区/改分辨率后的旧文件当作成品。
            with book_lock:
                done_bands['n'] += 1
            safe_callback(current_percent(),
                          f'{progress_label or prefix} | 波段 {band} 已存在，跳过')
            return band_output

        download_output = band_output
        if (resume_source is not None or resume_dtype) and os.path.isfile(band_output):
            download_output = f'{band_output}.download.tif'
        with book_lock:
            if download_output not in artifacts:
                artifacts.append(download_output)

        def band_progress(percent, _message=None):
            """并行下不能用 _make_progress_mapper 的阶梯映射：波段会重叠，
            阶梯口径会让进度来回跳。改用"已完成波段数 + 本波段比例"的聚合口径。"""
            safe_callback(
                max(0, min(100, int(((done_bands['n'] + percent / 100.0)
                                     / total_steps) * 100))),
                f'{progress_label or prefix} | 波段 {band} {percent}%',
            )

        # 透传取消检查：_sleep_with_cancel 靠这个属性做逐秒取消响应。
        band_progress.check_cancelled = safe_callback.check_cancelled

        # ---- 带重试的下载 ----
        last_error = None
        for attempt in range(max_retries + 1):
            try:
                if split_tiles:
                    tile_dir = os.path.join(save_dir, f'{band_prefix}_tiles')
                    with book_lock:
                        if tile_dir not in temp_band_dirs:
                            temp_band_dirs.append(tile_dir)
                    # 这里**不再**清空 tile_dir —— 已完成的瓦片正是断点续传
                    # 要复用的东西。半成品一律叫 `.part`（不匹配 `*.tif`），
                    # download_tiles 进去之前会先把它们扫掉，
                    # 所以留下来的每一块都是完整的。
                    os.makedirs(tile_dir, exist_ok=True)
                    merged_path, tile_stat = download_and_merge_tiles(
                        downloader, band_image, roi, tile_dir, band_prefix,
                        scale, rows, cols, roi_geojson=roi_geojson,
                        progress_callback=band_progress,
                        progress_label=f'{progress_label or prefix} [{band}]',
                        logger=logger, resume_source=resume_source,
                    )
                    if tile_stat.get('skipped'):
                        safe_callback(
                            current_percent(),
                            f'{progress_label or prefix} | 波段 {band} 续传：跳过 '
                            f'{tile_stat["skipped"]}/{tile_stat.get("total", "?")} 块')
                    os.replace(merged_path, download_output)
                    # 这个波段成了，瓦片就是中间产物，立刻删掉。
                    # 失败/取消时反而要留着 —— 那是下次续传的本钱。
                    _safe_remove(tile_dir, logger)
                    # 就地改而不是重新赋值：并行下 temp_band_dirs 是闭包共享变量，
                    # 重新赋值会让其他波段线程看到的还是旧列表。
                    with book_lock:
                        if tile_dir in temp_band_dirs:
                            temp_band_dirs.remove(tile_dir)
                else:
                    downloader.download_image_single(
                        band_image, roi, download_output, scale=scale,
                        progress_callback=band_progress,
                        progress_label=f'{progress_label or prefix} [{band}]'
                    )
                last_error = None
                break  # 下载成功
            except TaskCancelledError:
                # 取消不是"网络异常"，绝不能进入重试与退避等待
                raise
            except NonRetryableError:
                # 本地 GDAL/文件系统失败，重试注定同样结果，立即上抛
                raise
            except Exception as e:
                last_error = e
                if logger:
                    logger.warning('波段 %s 第 %s 次下载失败: %s', band, attempt + 1, e)
                if attempt < max_retries:
                    wait_sec = retry_delay * (2 ** attempt)
                    _sleep_with_cancel(
                        wait_sec, band_progress, current_percent(),
                        lambda left, b=band, a=attempt: (
                            f'{b} | 网络异常，{left} 秒后重试 ({a + 1}/{max_retries})...'
                        ),
                    )

        if last_error is not None:
            raise last_error

        # 波段一旦成功就立刻从 artifacts 摘掉：后面某波段失败/取消时
        # finally 不得把已完成成果一并删掉，否则续传承诺失效。
        if download_output != band_output:
            os.replace(download_output, band_output)
        with book_lock:
            if download_output in artifacts:
                artifacts.remove(download_output)
            if resume_source is not None:
                completed_bands.add(band)
                save_progress()
            done_bands['n'] += 1
        safe_callback(current_percent(),
                      f'{progress_label or prefix} | 波段 {band} 已完成')
        return band_output

    try:
        total_steps = len(valid_bands) + (1 if merge_bands and len(valid_bands) > 1 else 0)
        band_workers = max(1, min(int(BAND_DOWNLOAD_WORKERS), len(valid_bands)))

        succeeded = {}
        executor = ThreadPoolExecutor(max_workers=band_workers)
        try:
            futures = {executor.submit(run_band, band): band for band in valid_bands}
            for future in as_completed(futures):
                succeeded[futures[future]] = future.result()
        except BaseException:
            # 必须 wait=True：已经完成的波段文件要留在盘上（续传资本），
            # 但**绝对不能有线程在函数返回后还在往输出目录里写** ——
            # 调用方随时会跑 finally 清理、重试或删目录，实测会直接砸出
            # “目录不是空的”(WinError 145)。取消场景下其他波段会很快撞上
            # check_cancelled 自己退出，所以等待是有界的。
            executor.shutdown(wait=True, cancel_futures=True)
            raise
        else:
            executor.shutdown(wait=True)

        # 必须按**原始波段顺序**收集：stack_band_files 用 BuildVRT(separate=True)，
        # 文件顺序就是输出波段顺序，乱序会静默交换波段语义（如 Red/Blue 对调）。
        temp_band_files.extend(band_outputs[b] for b in valid_bands if b in succeeded)

        # ---- 合并或保留单波段 ----
        if merge_bands and len(temp_band_files) > 1:
            _emit(progress_callback, 95, f'{progress_label or prefix} | 本地拼接波段...')
            final_output = os.path.join(save_dir, f'{prefix}.tif')
            if downloader.stack_band_files(temp_band_files, final_output):
                stack_succeeded = True
                _emit(progress_callback, 100, f'{progress_label or prefix} | 文件完成')
                return [final_output]
            _emit(progress_callback, 100, f'{progress_label or prefix} | 拼接失败，已保留单波段文件')
            # 拼接失败时单波段文件是有效成果，从待清理列表中摘掉，
            # 并**全部**返回给调用方 —— 进 saved_files / run log / 结果校验。
            artifacts[:] = [a for a in artifacts if a not in temp_band_files]
            return list(temp_band_files)

        # 单波段模式或只有1个波段
        _emit(progress_callback, 100, f'{progress_label or prefix} | 下载完成（单波段）')
        artifacts[:] = [a for a in artifacts if a not in temp_band_files]
        return list(temp_band_files)

    except TaskCancelledError:
        # 用 _emit_quietly，避免在 except 里再次抛出而丢失异常类型
        _emit_quietly(progress_callback, 100, f'{progress_label or prefix} | 已取消')
        raise
    except Exception as e:
        _emit_quietly(progress_callback, 100, f'{progress_label or prefix} | 下载异常: {e}')
        raise
    finally:
        # executor 已等待所有线程退出，保留本次未完成的瓦片目录。
        with book_lock:
            artifacts_snapshot = list(artifacts)
            dirs_snapshot = list(temp_band_dirs)
        if stack_succeeded:
            # 拼接成功后单波段文件是中间产物
            for band_file in temp_band_files:
                _safe_remove(band_file, logger)
        # 失败/取消时残留的半成品一律删除，不留在用户目录里冒充成果。
        # 注意：只删**文件**。tile_dir 走的是另一套逻辑 ——
        # 成功的波段在上面就把自己的瓦片目录删了；还留着的说明那个波段
        # 没下完，那些瓦片正是下次续传要用的，不能删。
        for artifact in artifacts_snapshot:
            _safe_remove(artifact, logger)
        if dirs_snapshot and logger:
            logger.info(
                '保留 %d 个未完成的瓦片目录，重跑同一任务会从这里继续；'
                '不想续传直接删掉这些 *_tiles 文件夹即可：%s',
                len(dirs_snapshot),
                ', '.join(os.path.basename(d) for d in dirs_snapshot),
            )

def _download_ee_image(image, output_file, roi, scale):
    """整景下载（不分块）。集中一处调用 geemap，便于替换实现。"""
    import geemap
    geemap.download_ee_image(
        image, filename=output_file, region=roi, crs='EPSG:4326', scale=scale
    )


# ==================== Int16 定标 ====================
# 系数怎么挑、为什么不能一律 ×10000，都在 indices.int16_scale_for 里说明。
# 这里只负责"什么时候敢用它"。


def _normalize_formula(text):
    return ''.join((text or '').split())


def _int16_scale_for(index_name, formula):
    """指数计算器专用：只有**公式没被改过**才敢套注册表的量程。

    用户把 RVI 的公式改成别的东西以后，再拿 RVI 的 0~30 去定标就说不通了 ——
    这时返回 None，调用方老实用 Float32 传输。
    """
    meta = get_index(index_name) or {}
    registered = meta.get('formula')
    if not registered or _normalize_formula(registered) != _normalize_formula(formula):
        return None
    return index_scale_for(index_name)


def scale_suffix(scale):
    """定标系数写进文件名的那一小段，例如 `_x10000`。

    为什么要写进文件名：GeoTIFF 的 band scale 元数据虽然更规范，
    但用户在资源管理器里看到一堆 tif 时是看不见元数据的。
    文件名上带着 ×10000，三个月后回来也知道该怎么读。
    """
    return f'_x{scale}' if scale and scale != 1 else ''


def _repack_all(paths, out_dtype, src_scale=1, scale_factor_tag=None,
                nodata_out=-9999, logger=None):
    """把下载下来的一批 GeoTIFF 统一成目标 dtype + ZSTD 压缩。

    压缩失败时保留原文件。定标转换或比例元数据写入失败时，
    原始文件的量纲不符合目标格式，需报告任务失败。
    """
    for path in paths:
        try:
            raster_io.repack_geotiff(
                path, out_dtype,
                src_scale=src_scale,
                scale_factor_tag=scale_factor_tag,
                nodata_out=nodata_out,
                logger=logger,
            )
        except Exception as exc:
            if src_scale != 1 or scale_factor_tag:
                raise RuntimeError(f'栅格定标处理失败: {os.path.basename(path)}') from exc
            if logger:
                logger.warning(f'后处理失败，保留原文件: {os.path.basename(path)} — {exc}')

