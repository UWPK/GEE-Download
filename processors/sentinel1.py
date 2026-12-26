"""
Sentinel-1 SAR 影像处理器实现
支持 GRD 地距影像的 IW 模式双极化 (VV/VH) 数据
预处理参考 GEE JavaScript 实现

质量控制说明
------------
Sentinel-1 没有光学意义上的"质量控制/云掩膜"：SAR 主动成像，不受云、
云影、卷云影响，GRD 产品也没有 QA 波段（不像 Landsat SR 的 QA_PIXEL、
MODIS 的 SummaryQA）。SAR 数据的"质量处理"等价物是斑点滤波
（speckle filter，见 preprocess 的 focal_mean）—— 前端在数据源切换为
Sentinel-1 时也会隐藏云量筛选与 QA 选项。
"""

import ee
from processors.base import SatelliteProcessor
from constants import (
    SENTINEL1_COLLECTION,
    SENTINEL1_POLARIZATION_BANDS,
    SENTINEL1_SPECKLE_RADIUS,
)


class Sentinel1Processor(SatelliteProcessor):
    """Sentinel-1 SAR 处理器"""

    def __init__(self, instrument_mode='IW', orbit_pass=None,
                 polarization='DV', speckle_radius=SENTINEL1_SPECKLE_RADIUS):
        """
        初始化 Sentinel-1 处理器

        Args:
            instrument_mode: 仪器模式 'IW'/'EW'/'SM'，默认 'IW'（陆地最常用）
            orbit_pass: 轨道方向 'ASCENDING'/'DESCENDING'/None(全部)
            polarization: 'DV'(双极化VV+VH) / 'SV'(单极化VV) / 'DH'(双极化HH+HV)
            speckle_radius: 斑点滤波半径（米），默认 30m
        """
        super().__init__('Sentinel-1')
        self.instrument_mode = instrument_mode
        self.orbit_pass = orbit_pass
        self.polarization = polarization
        self.speckle_radius = speckle_radius

    def get_collection(self, roi, start_year, end_year, start_month, end_month, is_continuous):
        """获取 Sentinel-1 影像集合"""
        return self._build_collection(
            lambda col: self.filter_collection(
                col, roi, start_year, end_year, start_month, end_month, is_continuous
            )
        )

    def get_collection_by_date(self, roi, start_date, end_date):
        return self._build_collection(
            lambda col: col.filterBounds(roi).filterDate(start_date, end_date)
        )

    def _build_collection(self, date_filter):
        """仪器模式 / 极化 / 轨道过滤 + 预处理。get_collection 与
        get_collection_by_date 只在 date_filter 上不同。"""
        col = ee.ImageCollection(SENTINEL1_COLLECTION)
        col = col.filter(ee.Filter.eq('instrumentMode', self.instrument_mode))
        col = self._apply_polarization_filter(col)
        if self.orbit_pass:
            col = col.filter(ee.Filter.eq('orbitProperties_pass', self.orbit_pass))
        col = col.select(self._get_polarization_bands())
        col = date_filter(col)
        return col.map(self.preprocess)

    def _apply_polarization_filter(self, collection):
        """根据极化方式过滤集合"""
        bands = self._get_polarization_bands()
        for band in bands:
            collection = collection.filter(
                ee.Filter.listContains('transmitterReceiverPolarisation', band)
            )
        return collection

    def _get_polarization_bands(self):
        """获取当前极化方式对应的波段列表"""
        return list(SENTINEL1_POLARIZATION_BANDS.get(self.polarization, ['VV', 'VH']))

    def preprocess(self, image):
        """
        SAR 影像预处理流程
        1. 斑点滤波 (focal_mean)
        2. 设置元数据标签

        S1_GRD 已是 dB 值，无需缩放；SAR 不受云影响，无需云掩膜。
        """
        filtered = self._apply_speckle_filter(image)
        # copyProperties 返回 ee.Element，必须包回 ee.Image
        return ee.Image(
            filtered.set('data_source', 'Sentinel-1')
                    .copyProperties(image, image.propertyNames())
        )

    def standardize(self, image):
        """选波段 + 斑点滤波（单景入口，与时序共用同一套处理）。"""
        return self.preprocess(image.select(self._get_polarization_bands()))

    def _apply_speckle_filter(self, image):
        """
        斑点滤波 — 使用 focal_mean 实现（与参考 JS 一致）

        focal_mean(radius, kernelType, units) 在 GEE Python API 中
        对应 image.focal_mean(radius, 'circle', 'meters')
        """
        return ee.Image(
            image.focal_mean(self.speckle_radius, 'circle', 'meters')
                 .copyProperties(image, image.propertyNames())
        )
