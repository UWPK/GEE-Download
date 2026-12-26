"""
HLS satellite image processor.
Supports HLSL30, HLSS30, and merged HLS collections.
"""

import ee

from constants import HLS_COLLECTIONS, HLS_FMASK_BITS
from processors.base import SatelliteProcessor


class HLSProcessor(SatelliteProcessor):
    """HLS processor for HLSL30, HLSS30, and merged HLS."""

    SUPPORTED_SOURCES = {'HLSL30', 'HLSS30', 'HLS融合'}
    DEFAULT_FMASK_MASK = {
        'cloud': True,
        'adjacent': True,
        'cloud_shadow': True,
        'snow': True,
        'water': False
    }

    def __init__(self, data_source='HLS融合', max_cloud=100, fmask_mask=None):
        super().__init__('HLS')
        self.data_source = data_source
        self.max_cloud = max_cloud
        self.fmask_mask = fmask_mask or self.DEFAULT_FMASK_MASK.copy()

    @staticmethod
    def _band_mapping(data_source, for_fusion=False):
        """
        原始波段 -> 标准波段名。

        for_fusion=True 时，无论子集合是 L30 还是 S30，都只输出两者的**公共
        6 波段**。否则融合集合里 L30 景 6 个波段、S30 景 10 个波段，下游
        medoid（按 first().bandNames() 推断）与 median() 行为会随集合排序漂移。
        """
        if for_fusion:
            return {
                'Blue': 'B2',
                'Green': 'B3',
                'Red': 'B4',
                'NIR': 'B5' if data_source == 'HLSL30' else 'B8',
                'SWIR1': 'B6' if data_source == 'HLSL30' else 'B11',
                'SWIR2': 'B7' if data_source == 'HLSL30' else 'B12',
            }

        if data_source == 'HLSL30':
            return {
                'Blue': 'B2',
                'Green': 'B3',
                'Red': 'B4',
                'NIR': 'B5',
                'SWIR1': 'B6',
                'SWIR2': 'B7'
            }

        if data_source == 'HLSS30':
            return {
                'Blue': 'B2',
                'Green': 'B3',
                'Red': 'B4',
                'RedEdge1': 'B5',
                'RedEdge2': 'B6',
                'RedEdge3': 'B7',
                'NIR': 'B8',
                'NIR2': 'B8A',
                'SWIR1': 'B11',
                'SWIR2': 'B12'
            }

        raise ValueError(f'Unsupported HLS band mapping source: {data_source}')

    @staticmethod
    def _collection_id(data_source):
        if data_source == 'HLSL30':
            return HLS_COLLECTIONS['HLSL30']
        if data_source == 'HLSS30':
            return HLS_COLLECTIONS['HLSS30']
        raise ValueError(f'Unsupported HLS data source: {data_source}')

    def _apply_cloud_filter(self, collection):
        if self.max_cloud < 100:
            collection = collection.filter(ee.Filter.lt('CLOUD_COVERAGE', self.max_cloud))
        return collection

    @property
    def is_fusion(self):
        return self.data_source == 'HLS融合'

    def _prepare_collection(self, collection, source_tag):
        return ee.ImageCollection(collection).map(
            lambda image: self._preprocess_hls(ee.Image(image), source_tag, self.is_fusion)
        )

    def _get_source_collection(self, source_tag, date_filter):
        collection = ee.ImageCollection(self._collection_id(source_tag))
        collection = self._apply_cloud_filter(collection)
        collection = date_filter(collection)
        return self._prepare_collection(collection, source_tag)

    def _merge_sources(self, l30_collection, s30_collection):
        merged = ee.ImageCollection(l30_collection).merge(ee.ImageCollection(s30_collection))
        return merged.sort('system:time_start').map(
            lambda image: ee.Image(image).set('data_source', 'HLS融合')
        )

    def _build(self, date_filter):
        """get_collection 与 get_collection_by_date 的公共流程。"""
        if self.is_fusion:
            l30 = self._get_source_collection('HLSL30', date_filter)
            s30 = self._get_source_collection('HLSS30', date_filter)
            return self._merge_sources(l30, s30)
        return self._get_source_collection(self.data_source, date_filter)

    def get_collection(self, roi, start_year, end_year, start_month, end_month, is_continuous):
        return self._build(
            lambda col: self.filter_collection(
                col, roi, start_year, end_year, start_month, end_month, is_continuous
            )
        )

    def get_collection_by_date(self, roi, start_date, end_date):
        return self._build(
            lambda col: col.filterBounds(roi).filterDate(start_date, end_date)
        )

    def build_mask(self, image):
        """Fmask 质量掩膜（单景与时序共用，保证掩膜口径一致）"""
        fmask = image.select('Fmask').toUint8()
        mask = ee.Image.constant(1)
        if self.fmask_mask.get('cloud', True):
            mask = mask.And(fmask.bitwiseAnd(1 << HLS_FMASK_BITS['CLOUD']).eq(0))
        if self.fmask_mask.get('adjacent', True):
            mask = mask.And(fmask.bitwiseAnd(1 << HLS_FMASK_BITS['ADJACENT']).eq(0))
        if self.fmask_mask.get('cloud_shadow', True):
            mask = mask.And(fmask.bitwiseAnd(1 << HLS_FMASK_BITS['CLOUD_SHADOW']).eq(0))
        if self.fmask_mask.get('snow', True):
            mask = mask.And(fmask.bitwiseAnd(1 << HLS_FMASK_BITS['SNOW']).eq(0))
        if self.fmask_mask.get('water', False):
            mask = mask.And(fmask.bitwiseAnd(1 << HLS_FMASK_BITS['WATER']).eq(0))
        return mask

    def standardize(self, image, source_tag, for_fusion=False):
        """
        波段重命名 + 反射率规范化（不含掩膜）。

        HLS v002（NASA/HLS/HLSL30/v002、HLSS30/v002）在 GEE 中的反射率
        波段（B2~B12）**已经是 0~1 浮点表面反射率**（B4 dtype=double，
        实测原始 median Red=0.04~0.52），**不是**定标整数 DN。

        历史事故：这里曾乘 HLS_SCALE(0.0001)，把 0~1 反射率再缩小 10000 倍
        变成 1e-5~4e-5，全部低于预览拉伸下限（0.02）→ 影像全黑。
        现已移除缩放，只做重命名 + clamp(0, 1)。

        保留 clamp(0, 1)：反射率理论上 0~1，气溶胶/噪声可能产生微小负值或
        略超 1，clamp 保证下游归一化指数（NDVI 等）与定标链路拿到合法输入。
        填充值（-9999）由 valid_mask 过滤，不受 clamp 影响。
        """
        mapping = self._band_mapping(source_tag, for_fusion=for_fusion)
        src_bands = list(mapping.values())
        std_bands = list(mapping.keys())

        # 填充值判据：HLS 无数据像素为 -9999（浮点反射率同样适用）
        valid_mask = image.select(src_bands[0]).gt(-9990)

        standardized = image.select(src_bands, std_bands).clamp(0, 1)

        # copyProperties 返回 ee.Element，必须包回 ee.Image
        return ee.Image(
            standardized.updateMask(valid_mask)
                        .set('data_source', source_tag)
                        .set('hls_source', source_tag)
                        .copyProperties(image, image.propertyNames())
        )

    def _preprocess_hls(self, image, source_tag, for_fusion=False):
        return self.standardize(image, source_tag, for_fusion) \
            .updateMask(self.build_mask(image))

    def preprocess(self, image, source_tag=None):
        """
        单景预处理入口。

        融合模式必须由调用方明确 source_tag（单景的影像 ID 已能区分
        HLSL30 / HLSS30）—— 不能用 ee.Algorithms.If 在服务端猜，因为两个
        分支都会被求值，在 L30 影像上 select('B8') 会直接报错。
        """
        source_tag = source_tag or self.data_source
        if source_tag == 'HLS融合':
            raise ValueError('HLS 融合模式的单景预处理需显式指定 source_tag（HLSL30 / HLSS30）')
        return self._preprocess_hls(image, source_tag, for_fusion=False)
