"""
Sentinel-2 卫星影像处理器实现
支持 Cloud Score Plus 云掩膜
"""

import ee
from processors.base import SatelliteProcessor
from constants import (
    SENTINEL2_BANDS, SENTINEL2_COLLECTIONS, SENTINEL2_CS_PLUS_COLLECTION,
    SENTINEL2_SCALE, SENTINEL2_EXTRA_BANDS
)


class Sentinel2Processor(SatelliteProcessor):
    """Sentinel-2 处理器 - 支持 Cloud Score Plus"""

    # Cloud Score Plus 数据集
    CS_PLUS_COLLECTION = SENTINEL2_CS_PLUS_COLLECTION

    def __init__(self, platform='ALL', cloud_threshold=0.80, max_cloud=100):
        """
        初始化 Sentinel-2 处理器

        Args:
            platform: 平台标识，'S2A', 'S2B', 'S2C' 或 'ALL'
            cloud_threshold: Cloud Score Plus 阈值 (默认 0.80，即保留 cs_cdf >= 0.80 的像素)
            max_cloud: 最大云量百分比，用于筛选影像（默认100，即不筛选）
        """
        super().__init__('Sentinel-2')
        self.platform = platform
        self.cloud_threshold = cloud_threshold
        self.max_cloud = max_cloud
        self._cs_plus = None

    @staticmethod
    def _band_mapping():
        return {
            'Aerosol': SENTINEL2_EXTRA_BANDS['Aerosol'],
            'Blue': SENTINEL2_BANDS['Blue'],
            'Green': SENTINEL2_BANDS['Green'],
            'Red': SENTINEL2_BANDS['Red'],
            'RedEdge1': SENTINEL2_EXTRA_BANDS['RedEdge1'],
            'RedEdge2': SENTINEL2_EXTRA_BANDS['RedEdge2'],
            'RedEdge3': SENTINEL2_EXTRA_BANDS['RedEdge3'],
            'NIR': SENTINEL2_BANDS['NIR'],
            'NIR2': SENTINEL2_EXTRA_BANDS['NIR2'],
            'WaterVapor': SENTINEL2_EXTRA_BANDS['WaterVapor'],
            'SWIR1': SENTINEL2_BANDS['SWIR1'],
            'SWIR2': SENTINEL2_BANDS['SWIR2']
        }

    @property
    def cs_plus(self):
        """延迟加载 Cloud Score Plus 集合"""
        if self._cs_plus is None:
            self._cs_plus = ee.ImageCollection(self.CS_PLUS_COLLECTION)
        return self._cs_plus

    def _build_collection(self, date_filter):
        """
        构建 Sentinel-2 集合。

        Args:
            date_filter: 回调 (collection) -> collection，负责套用时间/空间过滤。
                get_collection 与 get_collection_by_date 的唯一差别就在这里。
        """
        collection_id = SENTINEL2_COLLECTIONS.get(self.platform, SENTINEL2_COLLECTIONS['ALL'])
        col = ee.ImageCollection(collection_id)

        # 如果指定了平台，进行过滤
        if self.platform != 'ALL':
            platform_filter = f'Sentinel-2{self.platform[-1]}'  # S2A -> Sentinel-2A
            col = col.filter(ee.Filter.eq('SPACECRAFT_NAME', platform_filter))

        # 云量筛选（在时间空间过滤之前）
        if self.max_cloud < 100:
            col = col.filter(ee.Filter.lt('CLOUDY_PIXEL_PERCENTAGE', self.max_cloud))

        col = date_filter(col)

        # 关联 Cloud Score Plus（cs_cdf 按 system:index 关联，与波段无关）
        col = col.linkCollection(self.cs_plus, ['cs_cdf'])

        # 预处理 (云掩膜 + 缩放 + 重命名)，standardize 统一处理原始波段 -> 标准名
        return col.map(self._preprocess_with_cs_plus)

    def get_collection(self, roi, start_year, end_year, start_month, end_month, is_continuous):
        """获取 Sentinel-2 影像集合 (使用 Cloud Score Plus)"""
        return self._build_collection(
            lambda col: self.filter_collection(
                col, roi, start_year, end_year, start_month, end_month, is_continuous
            )
        )

    def get_collection_by_date(self, roi, start_date, end_date):
        """
        按精细日期范围获取 Sentinel-2 影像集合

        Args:
            roi: 感兴趣区域
            start_date: 起始日期，格式 'YYYY-MM-DD'
            end_date: 结束日期，格式 'YYYY-MM-DD'

        Returns:
            ee.ImageCollection: 指定日期范围内的影像集合
        """
        return self._build_collection(
            lambda col: col.filterBounds(roi).filterDate(start_date, end_date)
        )

    def build_mask(self, image):
        """Cloud Score Plus 掩膜（cs_cdf >= 阈值即为晴空）"""
        return image.select('cs_cdf').gte(self.cloud_threshold)

    def standardize(self, image):
        """波段重命名 + 反射率缩放（不含掩膜），并保留 cs_cdf 供 qualityMosaic 使用。

        输入为**原始波段影像**（B1/B2/...，可已 linkCollection 过 cs_cdf）。
        此处一次性完成原始名 -> 标准名重命名与 ×SENTINEL2_SCALE 缩放，
        时序（_build_collection -> _preprocess_with_cs_plus）与单景
        （get_preview_pair）共用同一入口。

        历史缺陷：旧实现用标准名 select（image.select(std_names)），只对
        "已重命名"影像有效；单景链路直接传原始影像导致
        "Band pattern 'Aerosol' did not match any bands" 报错。
        """
        mapping = self._band_mapping()
        src_bands = list(mapping.values())  # 原始名 B1/B2/...
        std_bands = list(mapping.keys())    # 标准名 Aerosol/Blue/...
        scaled = image.select(src_bands, std_bands).multiply(SENTINEL2_SCALE)
        return ee.Image(
            scaled.addBands(image.select('cs_cdf'))
                  .set('data_source', 'Sentinel-2')
                  .copyProperties(image, image.propertyNames())
        )

    def _preprocess_with_cs_plus(self, image):
        """使用 Cloud Score Plus 进行预处理"""
        # copyProperties 返回 ee.Element，standardize 已包回 ee.Image
        result = self.standardize(image).updateMask(self.build_mask(image))
        if not getattr(self, 'bap_enabled', False):
            return result
        scl = image.select('SCL')
        cloud = scl.eq(3).Or(scl.eq(8)).Or(scl.eq(9)).Or(scl.eq(10))
        quality = image.select('cs_cdf').unmask(0.5).clamp(0, 1)
        sensor = scl.multiply(0).add(20)
        return result.addBands(cloud.rename('bap_aux_cloud').toFloat()).addBands(
            quality.rename('bap_aux_atmosphere').toFloat()
        ).addBands(sensor.rename('bap_aux_sensor').toFloat())

    def preprocess(self, image):
        """单景预处理入口（要求影像已 linkCollection 过 cs_cdf）"""
        return self._preprocess_with_cs_plus(image)
