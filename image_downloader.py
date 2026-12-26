"""
GEE single-scene image download and preview logic.

设计说明
--------
本模块**不再**自己实现波段重命名/缩放/云掩膜。所有标准化与掩膜统一委托给
`processors/` 下的处理器，与时序链路共用同一套代码。这样做修掉了一批因为
"两套平行实现"而产生的静默错误：

* 单景曾只掩 cloud + cloud_shadow 两位，时序掩 4 位 —— 同一景在两条链路里
  去云强度不同；
* 单景曾写入纯数字 sensor_id（'5'/'8'），使 LST_RTE 静默回落到 L8 的
  Planck 常数（L5 真值 K1=607.76/K2=1260.56，误差达数 K）；
* 缩放系数在这里硬编码了一份，与 constants.py 双份维护；
* HLS 对 DN 直接 clamp(0,1)，把反射率全压成 1。
"""

import ee

from constants import SENTINEL2_CS_PLUS_COLLECTION
from processors.hls import HLSProcessor
from processors.landsat import LandsatProcessor
from processors.sentinel1 import Sentinel1Processor
from processors.sentinel2 import Sentinel2Processor
from services.raster_service import RasterService


class ImageDownloader:
    """Single-scene image download handler."""

    # 单景检索用的集合与筛选属性。
    # 波段清单/缩放系数一律不在这里重复定义 —— 见模块 docstring。
    SENSOR_SPECS = {
        'Landsat 5': {
            'collection': 'LANDSAT/LT05/C02/T1_L2',
            'mission': 'L5',
            'cloud_property': 'CLOUD_COVER',
        },
        'Landsat 7': {
            'collection': 'LANDSAT/LE07/C02/T1_L2',
            'mission': 'L7',
            'cloud_property': 'CLOUD_COVER',
            # L7 仅保留 SLC-off 之前与 2012 年的数据
            'extra_filter': lambda col: col.filter(ee.Filter.Or(
                ee.Filter.date('1999-01-01', '2003-01-01'),
                ee.Filter.date('2012-01-01', '2013-01-01')
            )),
        },
        'Landsat 8': {
            'collection': 'LANDSAT/LC08/C02/T1_L2',
            'mission': 'L8',
            'cloud_property': 'CLOUD_COVER',
        },
        'Landsat 9': {
            'collection': 'LANDSAT/LC09/C02/T1_L2',
            'mission': 'L9',
            'cloud_property': 'CLOUD_COVER',
        },
        'HLSL30': {
            'collection': 'NASA/HLS/HLSL30/v002',
            'cloud_property': 'CLOUD_COVERAGE',
        },
        'HLSS30': {
            'collection': 'NASA/HLS/HLSS30/v002',
            'cloud_property': 'CLOUD_COVERAGE',
        },
        'Sentinel-1': {
            'collection': 'COPERNICUS/S1_GRD',
        },
    }

    # Cloud Score Plus 单景预览阈值
    CS_PLUS_PREVIEW_THRESHOLD = 0.65

    # ROI 无云筛选：晴空像元占比需达到该比例才保留
    ROI_CLEAR_RATIO = 0.98

    def __init__(self):
        self.cs_plus = ee.ImageCollection(SENTINEL2_CS_PLUS_COLLECTION)

    # ==================== 卫星识别 ====================

    @staticmethod
    def _infer_satellite_from_id(image_id):
        if not image_id:
            return None
        if 'S1_' in image_id or 'S1A_' in image_id or 'S1B_' in image_id or 'COPERNICUS/S1' in image_id:
            return 'Sentinel-1'
        if 'HLSL30' in image_id:
            return 'HLSL30'
        if 'HLSS30' in image_id:
            return 'HLSS30'
        if 'COPERNICUS' in image_id or image_id.startswith('S2') or '/S2' in image_id:
            return 'Sentinel-2'
        if 'LC09' in image_id:
            return 'Landsat 9'
        if 'LC08' in image_id:
            return 'Landsat 8'
        if 'LE07' in image_id:
            return 'Landsat 7'
        if 'LT05' in image_id:
            return 'Landsat 5'
        return None

    def _resolve_satellite(self, image_id, satellite):
        return self._infer_satellite_from_id(image_id) or satellite or 'Sentinel-2'

    def _get_landsat_key(self, satellite):
        for digit, key in (('9', 'Landsat 9'), ('8', 'Landsat 8'),
                           ('7', 'Landsat 7'), ('5', 'Landsat 5')):
            if digit in satellite:
                return key
        raise ValueError(f'Unsupported Landsat type: {satellite}')

    @staticmethod
    def _is_sentinel2(satellite):
        """注意：不能写 `'Sentinel' in satellite` —— 那会把 Sentinel-1 也吞进来。

        历史 bug：`if 'Sentinel' in satellite` 排在 `== 'Sentinel-1'` 之前，
        导致所有 S1 单景都走进 S2 分支去 select('B1'...'B12') 而报错，
        而 S1 分支永不可达。
        """
        return satellite.startswith('Sentinel-2')

    # ==================== 处理器工厂 ====================

    def _processor_for(self, satellite, qa_mask=None, fmask_mask=None,
                       cloud_threshold=None, polarization='DV', speckle_radius=30):
        """按卫星类型返回对应处理器（每次现场构造，无共享可变状态）。"""
        if 'Landsat' in satellite:
            key = self._get_landsat_key(satellite)
            return LandsatProcessor(
                missions=[self.SENSOR_SPECS[key]['mission']], qa_mask=qa_mask
            )
        if self._is_sentinel2(satellite):
            return Sentinel2Processor(
                platform='ALL',
                cloud_threshold=cloud_threshold or self.CS_PLUS_PREVIEW_THRESHOLD,
            )
        if satellite in ('HLSL30', 'HLSS30'):
            return HLSProcessor(data_source=satellite, fmask_mask=fmask_mask)
        if satellite == 'Sentinel-1':
            return Sentinel1Processor(
                polarization=polarization, speckle_radius=speckle_radius
            )
        raise ValueError(f'Unknown satellite type: {satellite}')

    # ==================== 检索 ====================

    def _filter_roi_clouds(self, collection, roi, satellite, scale=100):
        """
        剔除 ROI 内云量过高的影像。

        用晴空像元**占比**（mean）而不是最小值（min）：原实现 `unmask(0)` 会把
        影像足迹之外也填成 0，再取 min → 任何未完整覆盖 ROI 的景（单条带覆盖
        大 ROI 是常态）都恒为 0 而被全部剔除，用户看到"搜索不到无云影像"。
        另外 ROI 与影像完全不相交时 mean 为 null，这里兜底成 0。
        """
        processor = self._processor_for(satellite)
        is_hls = satellite in ('HLSL30', 'HLSS30')

        # smell-ok: R3 ROI 无云筛选在语义上必须逐景做区域统计，无法避免；
        # 它只在用户显式勾选"仅无云影像"时执行，且作用于**检索**集合
        # （scale=100 的粗尺度），不在下载路径上。
        def check_roi_clear(image):
            image = ee.Image(image)
            mask = processor.build_mask(image).rename('is_roi_clear')
            # 只在影像自身足迹内统计，避免足迹外的 0 拉低占比
            mask = mask.updateMask(
                image.select(0).mask() if not is_hls else image.select('Fmask').mask()
            )
            stats = mask.reduceRegion(
                reducer=ee.Reducer.mean(),
                geometry=roi,
                scale=scale,
                maxPixels=1e9,
                bestEffort=True,
            )
            ratio = ee.Number(ee.Algorithms.If(
                stats.get('is_roi_clear'), stats.get('is_roi_clear'), 0
            ))
            return image.set('roi_clear_ratio', ratio)

        return collection.map(check_roi_clear).filter(
            ee.Filter.gte('roi_clear_ratio', self.ROI_CLEAR_RATIO)
        )

    def _get_landsat_generic(self, sensor_key, roi, start_date, end_date, max_cloud, roi_cloud_free):
        spec = self.SENSOR_SPECS[sensor_key]
        collection = ee.ImageCollection(spec['collection']) \
            .filterBounds(roi) \
            .filterDate(start_date, end_date) \
            .filter(ee.Filter.lt(spec['cloud_property'], max_cloud))
        if 'extra_filter' in spec:
            collection = spec['extra_filter'](collection)
        if roi_cloud_free:
            collection = self._filter_roi_clouds(collection, roi, sensor_key)
        return collection

    def get_sentinel2_collection(self, roi, start_date, end_date, spacecraft_filter=None,
                                 max_cloud=100, roi_cloud_free=False):
        collection = ee.ImageCollection('COPERNICUS/S2_SR_HARMONIZED') \
            .filterBounds(roi) \
            .filterDate(start_date, end_date) \
            .filter(ee.Filter.lt('CLOUDY_PIXEL_PERCENTAGE', max_cloud))
        collection = collection.linkCollection(self.cs_plus, ['cs_cdf'])
        if spacecraft_filter:
            collection = collection.filter(ee.Filter.eq('SPACECRAFT_NAME', spacecraft_filter))
        if roi_cloud_free:
            collection = self._filter_roi_clouds(collection, roi, 'Sentinel-2', scale=100)
        return collection

    def get_hls_collection(self, roi, start_date, end_date, satellite, max_cloud=100, roi_cloud_free=False):
        spec = self.SENSOR_SPECS[satellite]
        collection = ee.ImageCollection(spec['collection']) \
            .filterBounds(roi) \
            .filterDate(start_date, end_date) \
            .filter(ee.Filter.lt(spec['cloud_property'], max_cloud))
        if roi_cloud_free:
            collection = self._filter_roi_clouds(collection, roi, satellite)
        return collection

    def get_sentinel1_collection(self, roi, start_date, end_date,
                                 instrument_mode='IW', orbit_pass=None,
                                 polarization='DV', speckle_radius=30):
        """获取 Sentinel-1 单景影像集合（复用 Sentinel1Processor 的预处理）"""
        processor = Sentinel1Processor(
            instrument_mode=instrument_mode, orbit_pass=orbit_pass,
            polarization=polarization, speckle_radius=speckle_radius
        )
        return processor.get_collection_by_date(roi, start_date, end_date)

    def search_images(self, roi, start_date, end_date, satellite, max_cloud=100, roi_cloud_free=False):
        """Search single-scene images for a given satellite type."""
        if 'Landsat' in satellite:
            return self._get_landsat_generic(
                self._get_landsat_key(satellite),
                roi, start_date, end_date, max_cloud, roi_cloud_free
            )

        # Sentinel-1 必须在 Sentinel-2 之前判定
        if satellite == 'Sentinel-1':
            return self.get_sentinel1_collection(roi, start_date, end_date)

        if self._is_sentinel2(satellite):
            spacecraft_filter = None
            for tag in ('2A', '2B', '2C'):
                if tag in satellite:
                    spacecraft_filter = f'Sentinel-{tag}'
                    break
            return self.get_sentinel2_collection(
                roi, start_date, end_date, spacecraft_filter, max_cloud, roi_cloud_free
            )

        if satellite in ('HLSL30', 'HLSS30'):
            return self.get_hls_collection(roi, start_date, end_date, satellite, max_cloud, roi_cloud_free)

        raise ValueError(f'Unknown satellite type: {satellite}')

    # ==================== 预览 / 下载 ====================

    def _get_sentinel_linked_image(self, image, image_id, collection=None):
        """把 cs_cdf 波段关联到单景影像上。"""
        if collection is not None:
            return ee.Image(collection.filter(ee.Filter.eq('system:id', image_id)).first())
        return ee.Image(ee.ImageCollection([image]).linkCollection(self.cs_plus, ['cs_cdf']).first())

    def get_preview_pair(self, image_id, satellite=None, collection=None):
        """
        返回 (raw_standardized, masked_standardized) 供预览/下载使用。

        分支顺序至关重要：Sentinel-1 必须排在 Sentinel-2 之前判定。
        """
        satellite = self._resolve_satellite(image_id, satellite)
        image = ee.Image(image_id)

        if 'Landsat' in satellite:
            processor = self._processor_for(satellite)
            generation = processor.generation(processor.missions[0])
            raw = processor.standardize(image, generation)
            return raw, raw.updateMask(processor.build_mask(image))

        # Sentinel-1：SAR 不受云影响，raw == masked
        if satellite == 'Sentinel-1':
            processor = self._processor_for(satellite)
            standardized = processor.standardize(image)
            return standardized, standardized

        if self._is_sentinel2(satellite):
            processor = self._processor_for(satellite)
            linked = self._get_sentinel_linked_image(image, image_id, collection)
            raw = processor.standardize(linked)
            return raw, raw.updateMask(processor.build_mask(linked))

        if satellite in ('HLSL30', 'HLSS30'):
            processor = self._processor_for(satellite)
            raw = processor.standardize(image, satellite)
            return raw, raw.updateMask(processor.build_mask(image))

        raise ValueError(f'Unknown satellite type: {satellite}')

    def get_download_pair(self, image_id, satellite=None, collection=None):
        """Return standardized (raw_image, masked_image) for download."""
        return self.get_preview_pair(image_id, satellite, collection)

    # ==================== 落地下载（转发给 RasterService） ====================

    conservative_tiles = False

    def download_tiles(self, image, roi, output_dir, prefix, scale=30, rows=2, cols=2,
                       progress_callback=None, progress_label=None, logger=None, resume_source=None):
        """返回 {'total', 'skipped', 'downloaded'}，调用方可据此提示续传情况。"""
        return RasterService.download_tiles(
            image, roi, output_dir, prefix, scale=scale, rows=rows, cols=cols,
            progress_callback=progress_callback, progress_label=progress_label,
            logger=logger, resume_source=resume_source,
            conservative=self.conservative_tiles,
        )

    def download_image_single(self, image, roi, output_file, scale=30,
                              progress_callback=None, progress_label=None):
        RasterService.download_image_single(
            image, roi, output_file, scale=scale,
            progress_callback=progress_callback, progress_label=progress_label
        )

    def tile_is_usable(self, path):
        """续传前校验已存在文件是否完好（有 GDAL 就真打开一次）。"""
        return RasterService.tile_is_usable(path)

    def merge_tiles(self, input_dir, output_filename, roi_geojson=None, prefix=None):
        return RasterService.merge_tiles(
            input_dir, output_filename, roi_geojson=roi_geojson, prefix=prefix
        )

    def stack_band_files(self, band_files, output_file):
        return RasterService.stack_band_files(band_files, output_file)
