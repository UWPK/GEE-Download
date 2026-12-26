import glob
import hashlib
import json
import logging
import math
import os
import re
import shutil
import threading
import time
import uuid
from contextlib import contextmanager
from concurrent.futures import ThreadPoolExecutor, as_completed

import geemap


class RasterService:
    """Shared raster download and merge helpers."""

    HALF_CPU_THREADS = max(1, math.ceil((os.cpu_count() or 1) / 2))
    DEFAULT_CACHE_MB = 1024
    MAX_GDAL_CACHE_MB = 4096
    GDAL_CACHE_RAM_FRACTION = 0.25
    # 单请求瓦片预算（MB）。**不要往 32 调** —— 试过，反而慢。
    # 同场次交替 3 轮（昆明 L9 / 3 波段 / float64）：
    #     flat ： 16MB → 27 块 / 6.38s      32MB → 12 块 / 6.70s
    #     split： 16MB → 48 块 / 10.29s     32MB → 24 块 / 11.00s
    # 请求数确实减半，但墙钟反而慢 5–7%，产物逐字节相同。
    # 原因：瓦片变大 = **可榨的并发变少**。本环境的下载耗时由服务端延迟主导，
    # 靠并发摊长尾；每波段的瓦片从 9 个降到 4 个后，geedim 内部线程池没活干。
    # “减少请求数”在这里是个反向指标。（32 是 geedim 硬顶
    # BaseImage._ee_max_tile_size；再往上要绕开 geedim 自己发
    # getPixels/computePixels，而实测那条路不比现在快。）
    DEFAULT_MAX_TILE_SIZE_MB = 16
    # 单块边长上限（px）。这是**内存护栏**而不是 GEE 限制（geedim 允许 10000）：
    # 2048² × 波段数 × 类型字节 = 3 波段 float64 约 100MB/块，
    # 乘上波段并发 × 块并发才是峰值占用。改成 4096 会变成 400MB/块。
    DEFAULT_MAX_TILE_DIM = 2048

    # 分块下载的并发：外层 fishnet 块并发 × 每块交给 geedim 的内部瓦片并发。
    # geedim 自己默认 min(32, cpu+4)。实测外层×内层 ≈ 16 是甜蜜点；
    # 超订（8×20=160 线程）反而回退且方差大。
    # 昆明 Landsat 9 / 3 波段 / 2×2：串行 129s → 4×4 并行 38s。
    TILE_BLOCK_WORKERS = 4
    TILE_BLOCK_INNER_THREADS = 4
    SINGLE_DOWNLOAD_THREADS = 16

    # 进度回调节流：geedim 每下载一个 chunk 就回调一次，不节流会把
    # 每个 tick 变成 1 次 SQLite SELECT + 1 次 UPDATE + 1 条 INFO 日志 ——
    # 这正是 download_worker.log 涨到 10MB×5 还在增长的原因。
    PROGRESS_MIN_INTERVAL_SEC = 0.5
    PROGRESS_MIN_DELTA_PERCENT = 1

    # geedim 的 tqdm 是模块级全局对象。patch 的安装/恢复必须串行，
    # 但锁不能包住整个下载 —— 否则并发任务吞吐被砍成串行。
    _tqdm_patch_lock = threading.Lock()
    _tqdm_patch_count = 0
    _tqdm_original = None
    _progress_tls = threading.local()

    @classmethod
    def _emit_download_progress(cls, progress_callback, desc, current, total, state=None):
        if not progress_callback or not total:
            return
        percent = max(0, min(100, int((current / total) * 100)))
        if state is not None:
            now = time.monotonic()
            is_terminal = percent >= 100
            too_soon = (now - state['last_time']) < cls.PROGRESS_MIN_INTERVAL_SEC
            too_small = abs(percent - state['last_percent']) < cls.PROGRESS_MIN_DELTA_PERCENT
            if not is_terminal and too_soon and too_small:
                return
            state['last_time'] = now
            state['last_percent'] = percent
        detail = f'{desc} {percent}%'
        if state is not None:
            elapsed = max(0.001, time.monotonic() - state.get('started', time.monotonic()))
            detail += f' | 未压缩进度 {current / 1048576:.1f}/{total / 1048576:.1f} MiB'
            if now - state.get('last_log', 0) >= 10 or percent >= 100:
                logging.getLogger('download_worker').info(
                    '%s，累计 %.1fs', detail, elapsed,
                )
                state['last_log'] = now
        progress_callback(percent, detail)

    @classmethod
    def _tqdm_route(cls):
        return getattr(cls._progress_tls, 'route', None)

    @classmethod
    def _install_tqdm_patch(cls, geedim_download):
        original = geedim_download.tqdm

        class CallbackTqdm(original):
            def __init__(self, *args, **kwargs):
                self._callback_current = kwargs.get('initial', 0)
                self._callback_lock = threading.RLock()
                super().__init__(*args, **kwargs)
                # geedim updates this bar from pool threads; capture its owner
                # when constructed, instead of reading thread-local there.
                self._callback_route = cls._tqdm_route()
                route = self._callback_route
                if route:
                    callback, desc, state = route
                    cls._emit_download_progress(callback, desc, self.n, self.total, state)

            def update(self, n=1):
                result = super().update(n)
                route = getattr(self, '_callback_route', None)
                if route:
                    with self._callback_lock:
                        # tqdm(disable=True) does not update .n. The frozen GUI
                        # intentionally disables terminal rendering.
                        self._callback_current += n
                        callback, desc, state = route
                        cls._emit_download_progress(
                            callback, desc, self._callback_current, self.total, state,
                        )
                return result

            def close(self):
                route = getattr(self, '_callback_route', None)
                if route:
                    callback, desc, state = route
                    cls._emit_download_progress(
                        callback, desc,
                        self._callback_current, self.total or 1, None
                    )
                return super().close()

        geedim_download.tqdm = CallbackTqdm
        cls._tqdm_original = original

    @classmethod
    @contextmanager
    def _download_progress_context(cls, progress_callback=None, desc='下载中'):
        if not progress_callback:
            yield
            return

        try:
            import geedim.download as geedim_download
        except Exception:
            yield
            return

        state = {'last_time': 0.0, 'last_percent': -100,
                 'started': time.monotonic(), 'last_log': 0.0}
        route = (progress_callback, desc, state)
        cls._progress_tls.route = route
        with cls._tqdm_patch_lock:
            if cls._tqdm_patch_count == 0:
                cls._install_tqdm_patch(geedim_download)
            cls._tqdm_patch_count += 1
        try:
            yield
        finally:
            with cls._tqdm_patch_lock:
                cls._tqdm_patch_count = max(cls._tqdm_patch_count - 1, 0)
                if cls._tqdm_patch_count == 0 and cls._tqdm_original is not None:
                    geedim_download.tqdm = cls._tqdm_original
                    cls._tqdm_original = None
            if getattr(cls._progress_tls, 'route', None) is route:
                cls._progress_tls.route = None

    # 瓦片文件名格式。补零到 4 位让资源管理器里的排序与下载顺序一致。
    # merge 只收 `{prefix}_{index:04d}.tif`，不用 `{prefix}*.tif` 通配。
    TILE_NAME_FORMAT = '{prefix}_{index:04d}.tif'
    TILE_NAME_RE = re.compile(r'^(.+)_(\d{4})\.tif$', re.IGNORECASE)
    # 未完成的瓦片先写成这个后缀 —— 它不匹配 `*.tif`，
    # 所以永远不会被 merge_tiles 误并进结果。
    PART_SUFFIX = '.part'
    MANIFEST_FILENAME = 'download_manifest.json'

    @classmethod
    def tile_path(cls, output_dir, prefix, index):
        return os.path.join(
            output_dir, cls.TILE_NAME_FORMAT.format(prefix=prefix, index=index)
        )

    @classmethod
    def expected_tile_paths(cls, output_dir, prefix, n_tiles):
        return [cls.tile_path(output_dir, prefix, i) for i in range(1, int(n_tiles) + 1)]

    @classmethod
    def _manifest_path(cls, output_dir):
        return os.path.join(output_dir, cls.MANIFEST_FILENAME)

    @staticmethod
    def _canonicalize(obj):
        if isinstance(obj, float):
            return round(obj, 6)
        if isinstance(obj, list):
            return [RasterService._canonicalize(item) for item in obj]
        if isinstance(obj, dict):
            return {key: RasterService._canonicalize(value) for key, value in obj.items()}
        return obj

    @classmethod
    def _geom_digest(cls, features):
        if not features:
            return ''
        samples = [features[0]]
        if len(features) > 2:
            samples.append(features[len(features) // 2])
        if len(features) > 1:
            samples.append(features[-1])
        payload = json.dumps(
            [cls._canonicalize(item.get('geometry')) for item in samples],
            sort_keys=True,
            separators=(',', ':'),
        )
        return hashlib.sha256(payload.encode('utf-8')).hexdigest()[:16]

    @classmethod
    def _manifest_payload(cls, prefix, scale, rows, cols, n_tiles, geom_digest):
        return {
            'prefix': prefix,
            'scale': int(scale) if scale is not None else None,
            'rows': int(rows),
            'cols': int(cols),
            'n_tiles': int(n_tiles),
            'geom_digest': geom_digest,
        }

    @classmethod
    def _read_manifest(cls, output_dir):
        path = cls._manifest_path(output_dir)
        try:
            with open(path, 'r', encoding='utf-8') as handle:
                return json.load(handle)
        except (OSError, json.JSONDecodeError, TypeError):
            return None

    @classmethod
    def _write_manifest(cls, output_dir, payload):
        path = cls._manifest_path(output_dir)
        tmp_path = path + '.tmp'
        with open(tmp_path, 'w', encoding='utf-8') as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
        os.replace(tmp_path, path)

    BAND_MANIFEST_SUFFIX = '_band_manifest.json'

    @classmethod
    def band_manifest_path(cls, save_dir, prefix):
        return os.path.join(save_dir, f'{prefix}{cls.BAND_MANIFEST_SUFFIX}')

    @classmethod
    def geom_digest_from_geojson(cls, roi_geojson):
        """与瓦片 manifest 同一套几何指纹，供波段级续传比对。"""
        if not isinstance(roi_geojson, dict):
            return ''
        geo_type = roi_geojson.get('type')
        if geo_type == 'FeatureCollection':
            return cls._geom_digest(roi_geojson.get('features') or [])
        if geo_type == 'Feature':
            return cls._geom_digest([roi_geojson])
        if 'coordinates' in roi_geojson or 'geometries' in roi_geojson:
            return cls._geom_digest([{'geometry': roi_geojson}])
        features = roi_geojson.get('features')
        if isinstance(features, list):
            return cls._geom_digest(features)
        return ''

    @classmethod
    def band_manifest_payload(cls, prefix, scale, geom_digest):
        return {
            'prefix': prefix,
            'scale': int(scale) if scale is not None else None,
            'geom_digest': geom_digest or '',
        }

    @classmethod
    def read_band_manifest(cls, save_dir, prefix):
        path = cls.band_manifest_path(save_dir, prefix)
        try:
            with open(path, 'r', encoding='utf-8') as handle:
                return json.load(handle)
        except (OSError, json.JSONDecodeError, TypeError):
            return None

    @classmethod
    def write_band_manifest(cls, save_dir, prefix, scale, geom_digest, *, source=None, completed=()):
        os.makedirs(save_dir, exist_ok=True)
        path = cls.band_manifest_path(save_dir, prefix)
        tmp_path = path + '.tmp'
        payload = cls.band_manifest_payload(prefix, scale, geom_digest)
        if source is not None:
            payload.update(source=source, completed_bands=sorted(completed))
        with open(tmp_path, 'w', encoding='utf-8') as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
        os.replace(tmp_path, path)

    @classmethod
    def band_resume_matches(cls, save_dir, prefix, scale, geom_digest):
        existing = cls.read_band_manifest(save_dir, prefix)
        if not isinstance(existing, dict) or 'source' in existing:
            return False
        expected = cls.band_manifest_payload(prefix, scale, geom_digest)
        return (
            existing.get('prefix') == expected['prefix']
            and existing.get('scale') == expected['scale']
            and existing.get('geom_digest') == expected['geom_digest']
        )

    @classmethod
    def _clear_tile_dir(cls, output_dir, prefix):
        """参数变了：旧瓦片几何已经对不上，整批清掉再下。"""
        if not os.path.isdir(output_dir):
            return
        cls._remove_quietly(cls._manifest_path(output_dir))
        prefix_head = f'{prefix}_'
        for name in os.listdir(output_dir):
            if name.startswith(prefix_head):
                cls._remove_quietly(os.path.join(output_dir, name))

    @classmethod
    def collect_tile_files(cls, input_dir, prefix=None, output_file=None):
        """按精确文件名收集瓦片，避免 `{prefix}*.tif` 把旧成果/无关 tif 并进来。"""
        output_key = (
            os.path.normcase(os.path.normpath(output_file)) if output_file else None
        )

        def keep(path):
            if not os.path.isfile(path):
                return False
            if output_key and os.path.normcase(os.path.normpath(path)) == output_key:
                return False
            return True

        manifest = cls._read_manifest(input_dir)
        if prefix and manifest and manifest.get('prefix') == prefix:
            n_tiles = int(manifest.get('n_tiles') or 0)
            if n_tiles > 0:
                return [
                    path for path in cls.expected_tile_paths(input_dir, prefix, n_tiles)
                    if keep(path)
                ]

        files = []
        try:
            names = os.listdir(input_dir)
        except OSError:
            return []
        for name in names:
            match = cls.TILE_NAME_RE.match(name)
            if not match:
                continue
            if prefix and match.group(1) != prefix:
                continue
            path = os.path.join(input_dir, name)
            if keep(path):
                files.append(path)
        files.sort()
        return files

    @classmethod
    def tile_is_usable(cls, path):
        """这块瓦片能不能直接拿来用（续传时判断"是否已完成"）。

        只对**最终文件名**调用。半成品永远叫 `.part`，所以走到这里的文件
        必然是某次下载正常返回、校验通过、再原子改名过来的。
        这里再打开一次只是廉价兜底（磁盘满、外部误删等）。
        """
        try:
            if not (os.path.exists(path) and os.path.getsize(path) > 0):
                return False
        except OSError:
            return False
        try:
            from osgeo import gdal
            dataset = gdal.Open(path)
            usable = dataset is not None and dataset.RasterCount > 0
            dataset = None
            return usable
        except Exception:
            # 没装 osgeo 或打不开：退回"非空即可"。宁可多下一次，
            # 也不能因为这里读不出来就把一个好文件判死。
            return True

    @classmethod
    def _remove_quietly(cls, path):
        try:
            if os.path.exists(path):
                os.remove(path)
        except OSError:
            pass

    @classmethod
    def sweep_partial_tiles(cls, output_dir, prefix):
        """清掉上次中断留下的 `.part`。已完成的瓦片一个都不动。"""
        removed = 0
        pattern = os.path.join(output_dir, f'{prefix}_*.tif{cls.PART_SUFFIX}')
        for path in glob.glob(pattern):
            cls._remove_quietly(path)
            removed += 1
        return removed

    @classmethod
    def download_tiles(cls, image, roi, output_dir, prefix, scale=30, rows=2, cols=2,
                       progress_callback=None, progress_label=None, logger=None, resume_source=None, conservative=False):
        """分块下载，**支持断点续传**，块间并行。

        与 `geemap.download_ee_image_tiles` 的区别有三点，都是必需的：

        1. 自己遍历 fishnet、逐块下载 —— geemap 那个函数把整个网格包在里面，
           没有任何跳过已完成块的余地。
        2. 先写 `.part`，校验通过再 `os.replace` 成最终名。
           **没有这一步，续传就是灾难**：上次中断留下的半个 tif 会被当成
           "已完成"跳过，然后被 merge_tiles 并进结果 —— 产出一张局部损坏、
           而且不报任何错的栅格。那比不做续传糟糕得多。
        3. 块之间并行（`TILE_BLOCK_WORKERS`），每块内部再让 geedim 并发切瓦片。
           以前是一个个串行下的：每块单独起一次 geedim 准备 + 线程池，而每块
           只够 geedim 切 1~2 张瓦片 —— 内部并发基本闲置，还要串 N 轮。

        Returns:
            dict: {'total': 总块数, 'skipped': 跳过块数, 'downloaded': 本次下载块数}
        """
        import ee

        os.makedirs(output_dir, exist_ok=True)

        fishnet = geemap.fishnet(roi, rows=rows, cols=cols, delta=1)
        features = (fishnet.getInfo() or {}).get('features', [])
        total = len(features)
        if not total:
            raise RuntimeError('fishnet 未产出任何分块，请检查 ROI 与行列数')

        expected = cls._manifest_payload(
            prefix=prefix,
            scale=scale,
            rows=rows,
            cols=cols,
            n_tiles=total,
            geom_digest=cls._geom_digest(features),
        )
        if resume_source is not None:
            expected['source'] = resume_source
        existing = cls._read_manifest(output_dir)
        if existing != expected:
            if conservative:
                raise RuntimeError('续传分块清单不匹配，已保留原文件并停止')
            # rows/cols/scale/ROI 变了还复用旧瓦片，会静默拼出空间错乱的图。
            cls._clear_tile_dir(output_dir, prefix)
            cls._write_manifest(output_dir, expected)
        else:
            cls.sweep_partial_tiles(output_dir, prefix)

        label = progress_label or '分块下载中'
        outer_workers = 2 if conservative else max(1, int(cls.TILE_BLOCK_WORKERS))
        inner_threads = 2 if conservative else max(1, int(cls.TILE_BLOCK_INNER_THREADS))
        max_tile_size = 3 if conservative else cls.DEFAULT_MAX_TILE_SIZE_MB
        max_tile_dim = 768 if conservative else cls.DEFAULT_MAX_TILE_DIM
        if conservative and logger:
            logger.info('使用保守下载设置：块并发 %s，每块线程 %s，内部切片最大 %s MiB / %s 像素',
                        outer_workers, inner_threads, max_tile_size, max_tile_dim)

        state_lock = threading.Lock()
        callback_lock = threading.Lock()
        done_blocks = {'n': 0}
        cancel_check = getattr(progress_callback, 'check_cancelled', None)

        def emit(percent, message):
            """并发回调必须串行化。

            下载 Worker 传进来的 `TaskSignals` 有可变状态字典，背后还写
            SQLite —— 多个块同时 emit 会互相踩。串行版从来不需要担心这件事，
            因为同一时刻只有一个块在跑。
            """
            if not progress_callback:
                return
            with callback_lock:
                progress_callback(percent, message)

        def block_progress(_index):
            """把单块的 0~100 映射进整体进度。"""
            def _cb(percent, _message=None):
                with state_lock:
                    finished = done_blocks['n']
                overall = int(((finished + percent / 100.0) / total) * 100)
                emit(max(0, min(100, overall)),
                     f'{label} [{min(finished + 1, total)}/{total}] {percent}%')
            return _cb

        def run_block(index, feature):
            if cancel_check is not None:
                cancel_check()

            final_path = cls.tile_path(output_dir, prefix, index)
            part_path = final_path + cls.PART_SUFFIX

            if cls.tile_is_usable(final_path):
                with state_lock:
                    done_blocks['n'] += 1
                    finished = done_blocks['n']
                emit(int((finished / total) * 100),
                     f'{label} [{finished}/{total}] 已完成，跳过')
                return 'skipped'

            cls._remove_quietly(part_path)
            try:
                # 进度上下文必须进在**块线程**里：`_download_progress_context`
                # 靠 thread-local 把回调交给 tqdm 补丁，在主线程装好再进子线程
                # 是找不到的。引用计数是加锁的，并发进入本来就是它的设计场景。
                with cls._download_progress_context(
                    block_progress(index) if progress_callback else None, label
                ):
                    geemap.download_ee_image(
                        image,
                        filename=part_path,
                        region=ee.Geometry(feature['geometry']),
                        crs='EPSG:4326',
                        scale=scale,
                        num_threads=inner_threads,
                        max_tile_size=max_tile_size,
                        max_tile_dim=max_tile_dim,
                    )
            except BaseException:
                # 半成品一律不留：留着也只会在下次进来时被 sweep 掉
                cls._remove_quietly(part_path)
                raise
            if not cls.tile_is_usable(part_path):
                cls._remove_quietly(part_path)
                raise RuntimeError(f'分块 {index}/{total} 下载结果无效')
            os.replace(part_path, final_path)
            with state_lock:
                done_blocks['n'] += 1
            return 'downloaded'

        skipped = 0
        downloaded = 0
        executor = ThreadPoolExecutor(max_workers=outer_workers)
        try:
            futures = [
                executor.submit(run_block, index, feature)
                for index, feature in enumerate(features, start=1)
            ]
            for future in as_completed(futures):
                if future.result() == 'skipped':
                    skipped += 1
                else:
                    downloaded += 1
        except BaseException:
            # 一个块失败/取消：停掉还没开始的，但**已经 os.replace 的块留在盘上**
            # —— 那正是下次续传的本钱，与串行版语义一致。
            # 必须 wait=True：调用方（波段循环 / landcover）会在上抛后立即做清理
            # 或重试，绝不能让块线程在函数返回后还在往 tile_dir 里写。
            # 取消/失败时块入口和进度回调里的 cancel_check 会让其余块很快退出。
            executor.shutdown(wait=True, cancel_futures=True)
            cls.sweep_partial_tiles(output_dir, prefix)
            raise
        else:
            executor.shutdown(wait=True)

        if skipped and logger:
            logger.info(
                f'{prefix}: 断点续传跳过 {skipped}/{total} 块，本次下载 {downloaded} 块'
            )
        return {'total': total, 'skipped': skipped, 'downloaded': downloaded}

    @classmethod
    def download_image_single(cls, image, roi, output_file, scale=30, progress_callback=None, progress_label=None):
        """整景下载。与瓦片一样先写 `.part` 再原子改名 ——
        worker 被硬杀（Windows terminate 不触发 finally）/断电留下的
        半成品 tif 只要非空就会被续传逻辑当"已完成"跳过并混进拼接，
        产出局部损坏且不报错的栅格。"""
        part_path = output_file + cls.PART_SUFFIX
        cls._remove_quietly(part_path)
        with cls._download_progress_context(progress_callback, progress_label or '下载中'):
            logging.getLogger('download_worker').info(
                '开始整景下载：%s，scale=%s，内部并发=%s，瓦片预算=%s MiB',
                os.path.basename(output_file), scale, cls.SINGLE_DOWNLOAD_THREADS,
                cls.DEFAULT_MAX_TILE_SIZE_MB,
            )
            geemap.download_ee_image(
                image,
                filename=part_path,
                region=roi,
                crs="EPSG:4326",
                scale=scale,
                max_tile_size=cls.DEFAULT_MAX_TILE_SIZE_MB,
                max_tile_dim=cls.DEFAULT_MAX_TILE_DIM,
                num_threads=cls.SINGLE_DOWNLOAD_THREADS,
            )
        if not cls.tile_is_usable(part_path):
            cls._remove_quietly(part_path)
            raise RuntimeError(f'下载结果无效（文件缺失或为空）: {os.path.basename(output_file)}')
        os.replace(part_path, output_file)

    @classmethod
    def stack_band_files(cls, band_files, output_file):
        try:
            from osgeo import gdal, gdalconst
        except ImportError:
            return False

        if not band_files:
            return False
        if len(band_files) == 1:
            shutil.copyfile(band_files[0], output_file)
            return True

        cls._configure_gdal(gdal)
        # /vsimem 是进程级全局命名空间，固定路径会让并发合并互相覆盖，
        # finally 里的 Unlink 还会删掉对方正在用的 VRT
        vrt_path = f"/vsimem/band_stack_{uuid.uuid4().hex}.vrt"
        vrt_dataset = None

        try:
            vrt_dataset = gdal.BuildVRT(
                vrt_path,
                band_files,
                options=gdal.BuildVRTOptions(separate=True)
            )
            if vrt_dataset is None:
                return False

            translated = gdal.Translate(
                output_file,
                vrt_dataset,
                options=gdal.TranslateOptions(
                    format="GTiff",
                    creationOptions=[
                        "COMPRESS=DEFLATE",
                        "ZLEVEL=6",
                        "BIGTIFF=YES",
                        "TILED=YES",
                        "BLOCKXSIZE=512",
                        "BLOCKYSIZE=512",
                        f"NUM_THREADS={cls.HALF_CPU_THREADS}",
                    ],
                    noData=-9999,
                ),
            )
            if translated is None:
                return False
            translated = None

            ds_out = gdal.Open(output_file, gdalconst.GA_Update)
            if ds_out:
                for band_index in range(1, ds_out.RasterCount + 1):
                    ds_out.GetRasterBand(band_index).SetNoDataValue(-9999)
                ds_out = None
            return True
        finally:
            vrt_dataset = None
            try:
                gdal.Unlink(vrt_path)
            except Exception:
                pass

    _gdal_configured = False

    @classmethod
    def gdal_cache_mb(cls, total_bytes=None):
        """GDAL 块缓存：物理内存的 25%，封顶 4096MB。

        旧实现按 60% 设缓存（32GB 机器 → 19GB），和 Flask+worker+repack
        叠在一起容易换页/OOM。
        """
        if total_bytes is None:
            try:
                import psutil
                total_bytes = psutil.virtual_memory().total
            except Exception:
                return min(cls.DEFAULT_CACHE_MB, cls.MAX_GDAL_CACHE_MB)
        fraction_mb = int((int(total_bytes) * cls.GDAL_CACHE_RAM_FRACTION) / (1024 * 1024))
        return max(256, min(cls.MAX_GDAL_CACHE_MB, fraction_mb))

    @classmethod
    def _configure_gdal(cls, gdal):
        # SetConfigOption / SetCacheMax 是进程级全局副作用，只需设一次
        thread_count = str(cls.HALF_CPU_THREADS)
        if cls._gdal_configured:
            return thread_count
        cls._gdal_configured = True
        gdal.SetConfigOption("GDAL_NUM_THREADS", thread_count)
        gdal.SetConfigOption("NUM_THREADS", thread_count)
        gdal.SetCacheMax(cls.gdal_cache_mb() * 1024 * 1024)
        return thread_count

    @classmethod
    def merge_tiles(cls, input_dir, output_filename, roi_geojson=None, prefix=None):
        """
        合并 input_dir 下的瓦片。

        Args:
            prefix: 只合并 `{prefix}_{index:04d}.tif`。**强烈建议传入** ——
                否则按精确四位序号收集目录里所有瓦片，同目录里上一次运行
                留下的成果或任何无关 tif 都可能被并进来。

        Returns:
            bool: 成功与否。本方法保证不向外抛异常（调用方一律写
                `if not merge_tiles(...)`），内部错误统一转成 False。
        """
        try:
            from osgeo import gdal, gdalconst, osr
        except ImportError:
            return False

        try:
            return cls._merge_tiles_impl(
                gdal, gdalconst, osr, input_dir, output_filename, roi_geojson, prefix
            )
        except Exception:
            # 契约是返回 bool；get_srs 等内部异常不允许穿透
            return False

    @classmethod
    def _merge_tiles_impl(cls, gdal, gdalconst, osr, input_dir, output_filename,
                          roi_geojson=None, prefix=None):
        cls._configure_gdal(gdal)

        output_file = os.path.join(input_dir, output_filename)
        tif_files = cls.collect_tile_files(
            input_dir, prefix=prefix, output_file=output_file
        )

        if not tif_files:
            return False

        def get_srs(tif_path):
            dataset = gdal.Open(tif_path, gdalconst.GA_ReadOnly)
            if dataset is None:
                raise RuntimeError(f"无法打开栅格: {tif_path}")
            try:
                srs = gdal.Dataset.GetSpatialRef(dataset)
            finally:
                # 显式释放句柄，否则 Windows 上后续删除 tile 目录会 PermissionError
                dataset = None
            return srs

        with ThreadPoolExecutor(max_workers=cls.HALF_CPU_THREADS) as executor:
            spatial_refs = list(executor.map(get_srs, tif_files))

        ref_srs = spatial_refs[0]
        for current_srs in spatial_refs[1:]:
            if not osr.SpatialReference.IsSame(ref_srs, current_srs):
                return False

        # Preserve the downloader's representable NoData (Byte=0, Int16=-32768,
        # float=-inf). Writing -9999 into a Byte raster corrupts its mask.
        reference = gdal.Open(tif_files[0], gdalconst.GA_ReadOnly)
        reference_band = reference.GetRasterBand(1)
        merge_nodata = reference_band.GetNoDataValue()
        if merge_nodata is None:
            merge_nodata = {
                'Byte': 255, 'UInt16': 65535, 'UInt32': 4294967295,
                'Int16': -32768, 'Int32': -2147483648,
            }.get(gdal.GetDataTypeName(reference_band.DataType), -9999)
        reference_band = None
        reference = None

        cutline_path = None
        warped_vrt_path = None
        vrt_path = f"/vsimem/merged_{uuid.uuid4().hex}.vrt"
        vrt_dataset = None

        try:
            vrt_dataset = gdal.BuildVRT(vrt_path, tif_files)
            if vrt_dataset is None:
                return False

            translate_options = [
                "COMPRESS=DEFLATE",
                "ZLEVEL=6",
                "BIGTIFF=YES",
                "TILED=YES",
                "BLOCKXSIZE=512",
                "BLOCKYSIZE=512",
                f"NUM_THREADS={cls.HALF_CPU_THREADS}",
            ]

            source_for_translate = vrt_dataset
            if roi_geojson:
                cutline_path = os.path.join(input_dir, "_roi_cutline.geojson")
                feature_collection = {
                    "type": "FeatureCollection",
                    "features": [
                        {
                            "type": "Feature",
                            "properties": {},
                            "geometry": roi_geojson,
                        }
                    ],
                }
                with open(cutline_path, "w", encoding="utf-8") as file_obj:
                    json.dump(feature_collection, file_obj)

                warped_vrt_path = f"/vsimem/merged_cutline_{uuid.uuid4().hex}.vrt"
                source_for_translate = gdal.Warp(
                    warped_vrt_path,
                    vrt_dataset,
                    options=gdal.WarpOptions(
                        format="VRT",
                        cutlineDSName=cutline_path,
                        cropToCutline=True,
                        dstNodata=merge_nodata,
                        multithread=True,
                    ),
                )
                if source_for_translate is None:
                    return False

            translated = gdal.Translate(
                output_file,
                source_for_translate,
                options=gdal.TranslateOptions(
                    format="GTiff",
                    creationOptions=translate_options,
                    noData=merge_nodata,
                ),
            )
            if translated is None:
                return False
            translated = None

            ds_out = gdal.Open(output_file, gdalconst.GA_Update)
            if ds_out:
                for band_index in range(1, ds_out.RasterCount + 1):
                    ds_out.GetRasterBand(band_index).SetNoDataValue(merge_nodata)
                ds_out = None
            return True
        finally:
            vrt_dataset = None
            try:
                gdal.Unlink(vrt_path)
            except Exception:
                pass
            if warped_vrt_path:
                try:
                    gdal.Unlink(warped_vrt_path)
                except Exception:
                    pass
            if cutline_path and os.path.exists(cutline_path):
                try:
                    os.remove(cutline_path)
                except Exception:
                    pass
