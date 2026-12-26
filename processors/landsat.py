"""
Landsat 卫星影像处理器实现
支持 Landsat 5/7/8/9 的统一预处理
"""

import ee
from processors.base import SatelliteProcessor
from constants import (
    LANDSAT_COLLECTIONS,
    LANDSAT_SR_SCALE, LANDSAT_SR_OFFSET,
    LANDSAT_TIR_SCALE, LANDSAT_TIR_OFFSET,
    LANDSAT_QA_BITS, LANDSAT_ATRAN_SCALE, LANDSAT_URAD_SCALE,
    LANDSAT_DRAD_SCALE, LANDSAT_TRAD_SCALE
)


class LandsatProcessor(SatelliteProcessor):
    """Landsat 处理器 - 支持 L5/L7/L8/L9"""

    # Landsat 卫星时间范围
    # L7 SLC 故障时间: 2003-05-31，之后数据有条带问题
    MISSION_DATE_RANGES = {
        'L5': ('1984-03-01', '2012-05-05'),   # L5 1984-2012
        'L7': ('1999-05-28', '2022-04-06'),   # L7 1999-2022 (含SLC-off)
        'L8': ('2013-03-18', '2099-12-31'),   # L8 2013-
        'L9': ('2021-10-31', '2099-12-31'),   # L9 2021-
    }

    # L7 SLC 故障日期 (2003-05-31之后有条带)
    L7_SLC_OFF_DATE = '2003-05-31'

    # L7 allowed windows: 1999-2003 and year 2012 only
    L7_ALLOWED_WINDOWS = (
        ('1999-01-01', '2004-01-01'),
        ('2012-01-01', '2013-01-01'),
    )

    # 各代 Landsat 的原始波段名 -> 标准波段名
    # 客户端已知 mission，因此绝不需要用 ee.Algorithms.If 在服务端猜波段命名。
    OPTICAL_BAND_MAP = {
        'L89': (
            ['SR_B2', 'SR_B3', 'SR_B4', 'SR_B5', 'SR_B6', 'SR_B7'],
            ['Blue', 'Green', 'Red', 'NIR', 'SWIR1', 'SWIR2'],
        ),
        'L57': (
            ['SR_B1', 'SR_B2', 'SR_B3', 'SR_B4', 'SR_B5', 'SR_B7'],
            ['Blue', 'Green', 'Red', 'NIR', 'SWIR1', 'SWIR2'],
        ),
    }
    THERMAL_BAND = {'L89': 'ST_B10', 'L57': 'ST_B6'}

    # 大气校正辅助波段（LST_RTE 用）: 原始名 -> (标准名, 缩放系数)
    AUX_BANDS = (
        ('ST_ATRAN', 'ATRAN', LANDSAT_ATRAN_SCALE),
        ('ST_URAD', 'URAD', LANDSAT_URAD_SCALE),
        ('ST_DRAD', 'DRAD', LANDSAT_DRAD_SCALE),
        ('ST_TRAD', 'TRAD', LANDSAT_TRAD_SCALE),
    )

    # 默认QA掩膜配置
    DEFAULT_QA_MASK = {
        'dilated_cloud': True,
        'cirrus': True,
        'cloud': True,
        'cloud_shadow': True,
        'snow': False
    }

    def __init__(self, missions=None, max_cloud=100, qa_mask=None):
        """
        初始化 Landsat 处理器

        Args:
            missions: 任务列表，如 ['L8', 'L9']。默认只使用 L8/L9
            max_cloud: 最大云量百分比，用于筛选影像（默认100，即不筛选）
            qa_mask: QA掩膜配置字典，可选择去除哪些类型
        """
        super().__init__('Landsat')
        self.missions = missions or ['L9', 'L8']
        self.max_cloud = max_cloud
        self.qa_mask = qa_mask or self.DEFAULT_QA_MASK.copy()

    @staticmethod
    def generation(mission):
        """L8/L9 与 L5/L7 的波段命名不同，这里返回代号。"""
        return 'L89' if mission in ('L8', 'L9') else 'L57'

    def _filter_l7_allowed_periods(self, collection):
        # Restrict Landsat 7 to pre-2003 and year 2012 only.
        return collection.filter(ee.Filter.Or(
            ee.Filter.date(self.L7_ALLOWED_WINDOWS[0][0], self.L7_ALLOWED_WINDOWS[0][1]),
            ee.Filter.date(self.L7_ALLOWED_WINDOWS[1][0], self.L7_ALLOWED_WINDOWS[1][1]),
        ))

    def _build_collection(self, roi, date_filter):
        """
        按 missions 逐个构建并合并集合。

        Args:
            roi: 感兴趣区域
            date_filter: 回调 (collection) -> collection，负责套用时间过滤。
                get_collection 与 get_collection_by_date 的唯一差别就在这里，
                因此不再复制两份近 50 行的相同流程。
        """
        collections = []

        for mission in self.missions:
            if mission not in LANDSAT_COLLECTIONS:
                continue

            col = ee.ImageCollection(LANDSAT_COLLECTIONS[mission])

            # 应用卫星时间范围限制
            if mission in self.MISSION_DATE_RANGES:
                date_start, date_end = self.MISSION_DATE_RANGES[mission]
                col = col.filterDate(date_start, date_end)

            if mission == 'L7':
                col = self._filter_l7_allowed_periods(col)

            # 云量筛选（在时间空间过滤之前）
            if self.max_cloud < 100:
                col = col.filter(ee.Filter.lt('CLOUD_COVER', self.max_cloud))

            col = date_filter(col)

            # 客户端已知 mission，直接绑定对应的预处理
            generation = self.generation(mission)
            col = col.map(lambda img, gen=generation, sensor=mission: self._preprocess(ee.Image(img), gen, sensor))

            collections.append(col)

        if not collections:
            return ee.ImageCollection([])

        merged = collections[0]
        for col in collections[1:]:
            merged = merged.merge(col)
        return merged

    def get_collection(self, roi, start_year, end_year, start_month, end_month, is_continuous):
        """获取 Landsat 影像集合"""
        return self._build_collection(
            roi,
            lambda col: self.filter_collection(
                col, roi, start_year, end_year, start_month, end_month, is_continuous
            ),
        )

    def get_collection_by_date(self, roi, start_date, end_date):
        """
        按精细日期范围获取 Landsat 影像集合

        Args:
            roi: 感兴趣区域
            start_date: 起始日期，格式 'YYYY-MM-DD'
            end_date: 结束日期，格式 'YYYY-MM-DD'

        Returns:
            ee.ImageCollection: 指定日期范围内的影像集合
        """
        return self._build_collection(
            roi,
            lambda col: col.filterBounds(roi).filterDate(start_date, end_date),
        )

    def build_mask(self, image):
        """
        构建 Landsat QA_PIXEL 掩膜。

        单景链路与时序链路共用本方法，保证两边去云口径完全一致
        （此前单景只掩 cloud + cloud_shadow，时序掩 4 位，同一景结果不同）。
        """
        # QA_PIXEL 经 median()/mean() 合成后会变成浮点，而 bitwiseAnd 只接受整数
        qa = image.select('QA_PIXEL').toInt()

        mask = ee.Image.constant(1)
        if self.qa_mask.get('dilated_cloud', True):
            mask = mask.And(qa.bitwiseAnd(1 << LANDSAT_QA_BITS['DILATED_CLOUD']).eq(0))
        if self.qa_mask.get('cirrus', True):
            mask = mask.And(qa.bitwiseAnd(1 << LANDSAT_QA_BITS['CIRRUS']).eq(0))
        if self.qa_mask.get('cloud', True):
            mask = mask.And(qa.bitwiseAnd(1 << LANDSAT_QA_BITS['CLOUD']).eq(0))
        if self.qa_mask.get('cloud_shadow', True):
            mask = mask.And(qa.bitwiseAnd(1 << LANDSAT_QA_BITS['CLOUD_SHADOW']).eq(0))
        if self.qa_mask.get('snow', False):
            mask = mask.And(qa.bitwiseAnd(1 << LANDSAT_QA_BITS['SNOW']).eq(0))
        return mask

    def mask_clouds(self, image):
        """Landsat 云掩膜"""
        return image.updateMask(self.build_mask(image))

    def standardize(self, image, generation):
        """
        波段重命名 + 缩放（不含掩膜）。单景预览需要"原始/去云"两版影像，
        因此标准化与掩膜在这里是分开的两步。

        Args:
            image: 原始 Landsat C2 L2 影像
            generation: 'L89' 或 'L57'
        """
        src_bands, std_bands = self.OPTICAL_BAND_MAP[generation]
        optical = image.select(src_bands, std_bands) \
            .multiply(LANDSAT_SR_SCALE).add(LANDSAT_SR_OFFSET)

        thermal = image.select([self.THERMAL_BAND[generation]], ['TIR']) \
            .multiply(LANDSAT_TIR_SCALE).add(LANDSAT_TIR_OFFSET)

        result = optical.addBands(thermal)
        for src, std, scale in self.AUX_BANDS:
            result = result.addBands(image.select([src], [std]).multiply(scale))
        result = result.addBands(image.select(['QA_PIXEL'], ['QA_PIXEL']))

        # sensor_id 统一为 'L5'/'L7'/'L8'/'L9'，供 LST_RTE 取对应的 Planck 常数
        sensor_id = ee.String(image.get('SPACECRAFT_ID')) \
            .replace('LANDSAT_', 'L').replace('_', '')

        # copyProperties 返回 ee.Element，必须再包一层 ee.Image，
        # 否则调用方 .updateMask()/.select() 会抛 AttributeError
        return ee.Image(
            result.set('sensor_id', sensor_id)
                  .set('data_source', 'Landsat原始数据')
                  .copyProperties(image, image.propertyNames())
        )

    def _preprocess(self, image, generation, mission=None):
        """掩膜 + 标准化（时序集合用）。"""
        result = self.standardize(self.mask_clouds(image), generation)
        if not getattr(self, 'bap_enabled', False):
            return result
        qa = image.select('QA_PIXEL').toInt()
        # Preserve cloud pixels for neighborhood distance, before optical masking.
        cloud = qa.bitwiseAnd((1 << 1) | (1 << 2) | (1 << 3) | (1 << 4)).neq(0)
        if generation == 'L89':
            aerosol = image.select('SR_QA_AEROSOL').toInt()
            level = aerosol.rightShift(6).bitwiseAnd(3)
            atmosphere = level.divide(3).multiply(-1).add(1)
            atmosphere = atmosphere.where(aerosol.bitwiseAnd(2).eq(0), 0.5)
        else:
            # SR_ATMOS_OPACITY is scaled by 0.001; larger values indicate haze.
            atmosphere = image.select('SR_ATMOS_OPACITY').multiply(0.001).clamp(0, 1).multiply(-1).add(1)
        sensor = int((mission or self.missions[0])[1:])
        return result.addBands(cloud.rename('bap_aux_cloud').toFloat()).addBands(
            atmosphere.unmask(0.5).rename('bap_aux_atmosphere').toFloat()
        ).addBands(image.select('QA_PIXEL').multiply(0).add(sensor).rename('bap_aux_sensor').toFloat())

    def preprocess(self, image):
        """
        单景预处理入口。按 self.missions 的第一个型号决定波段命名。

        注意：不能用 ee.Algorithms.If 在服务端"猜"是 L8 还是 L5 —— If 的两个
        分支都会被求值，在 L8 影像上求 select('SR_B1') 会直接报错。调用方
        必须通过 missions 明确型号（单景链路由影像 ID 即可判定）。
        """
        if not self.missions:
            raise ValueError('LandsatProcessor.preprocess 需要通过 missions 指定卫星型号')
        return self._preprocess(image, self.generation(self.missions[0]))
