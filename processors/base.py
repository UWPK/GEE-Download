"""
卫星影像处理器抽象基类
定义所有卫星处理器必须实现的接口
"""

from abc import ABC, abstractmethod
import ee

from services.time_window_service import season_end_year
from indices import (
    computation_map,
    get_index,
    user_selectable_indices,
)
from constants import (
    DATA_SOURCE_PRODUCED_BANDS,
    INDEX_REQUIRED_BANDS,
    LANDSAT_THERMAL_CONSTANTS,
    LANDSAT_WET_COEFFICIENTS,
    NDVI_MAX,
    NDVI_MIN,
    SENTINEL1_POLARIZATION_BANDS,
    SENTINEL2_WET_COEFFICIENTS,
    WET_LANDSAT_BANDS,
    WET_SENTINEL2_BANDS,
    WET_UNSUPPORTED_DATA_SOURCES,
)


class SatelliteProcessor(ABC):
    """卫星影像处理器抽象基类"""

    # NDVI 端元常量 (用于 FVC 计算) —— 单一来源在 constants.py
    NDVI_MIN = NDVI_MIN
    NDVI_MAX = NDVI_MAX

    def __init__(self, name):
        """
        初始化处理器

        Args:
            name: 处理器名称
        """
        self.name = name

    @abstractmethod
    def get_collection(self, roi, start_year, end_year, start_month, end_month, is_continuous):
        """
        获取影像集合

        Args:
            roi: 感兴趣区域
            start_year: 起始年份
            end_year: 结束年份
            start_month: 起始月份
            end_month: 结束月份
            is_continuous: 是否连续时间序列

        Returns:
            ee.ImageCollection: 影像集合
        """
        pass

    @abstractmethod
    def preprocess(self, image):
        """
        单景预处理：波段重命名 + 缩放 + 掩膜 + 打 data_source 标签。

        各子类的预处理步骤差异很大（Landsat 要按 L5/L7 与 L8/L9 分流、
        Sentinel-2 依赖 Cloud Score+ 的 linkCollection、HLS 按 Fmask 掩膜、
        Sentinel-1 只做斑点滤波），因此不再提供"掩膜/缩放/重命名"三段式
        模板方法 —— 那套钩子此前只有 mask_clouds 被真正调用过。

        Args:
            image: ee.Image 对象

        Returns:
            ee.Image: 预处理后的影像
        """
        pass

    def filter_collection(self, collection, roi, start_year, end_year,
                         start_month, end_month, is_continuous):
        """
        通用的集合过滤方法

        Args:
            collection: ee.ImageCollection 原始集合
            roi: 感兴趣区域
            start_year: 起始年份
            end_year: 结束年份
            start_month: 起始月份
            end_month: 结束月份
            is_continuous: 是否连续时间序列

        Returns:
            ee.ImageCollection: 过滤后的集合
        """
        # 空间过滤
        collection = collection.filterBounds(roi)

        # 跨年季节按起始年份归属，最后一个季节延伸到次年结束月份。
        effective_end_year = season_end_year(start_year, end_year, start_month, end_month, is_continuous)
        start_date = ee.Date.fromYMD(start_year, start_month, 1)
        end_date = ee.Date.fromYMD(effective_end_year, end_month, 1).advance(1, 'month')
        collection = collection.filterDate(start_date, end_date)
        if not is_continuous:
            collection = collection.filter(
                ee.Filter.calendarRange(start_month, end_month, 'month')
            )

        return collection

    @staticmethod
    def calculate_ndvi(image):
        """计算 NDVI"""
        return image.normalizedDifference(['NIR', 'Red']).rename('NDVI')

    @staticmethod
    def calculate_ndwi(image):
        """计算 NDWI"""
        return image.normalizedDifference(['Green', 'NIR']).rename('NDWI')

    @staticmethod
    def calculate_mndwi(image):
        """计算 MNDWI"""
        return image.normalizedDifference(['Green', 'SWIR1']).rename('MNDWI')

    @staticmethod
    def calculate_ndbi(image):
        """计算 NDBI"""
        return image.normalizedDifference(['SWIR1', 'NIR']).rename('NDBI')

    @staticmethod
    def calculate_ndsli(image):
        """计算 NDSLI (裸土指数)"""
        return image.normalizedDifference(['Red', 'SWIR1']).rename('NDSLI')

    @staticmethod
    def calculate_si(image):
        """计算土壤指数 SI"""
        return image.expression(
            '(SWIR1 + Red - NIR - Blue) / (SWIR1 + Red + NIR + Blue)',
            {
                'Blue': image.select('Blue'),
                'Red': image.select('Red'),
                'NIR': image.select('NIR'),
                'SWIR1': image.select('SWIR1')
            }
        )

    @staticmethod
    def calculate_ibi(image):
        """计算 IBI 指数"""
        return image.expression(
            '((2.0 * SWIR1) / (SWIR1 + NIR) - (NIR / (NIR + Red) + Green / (Green + SWIR1))) / '
            '((2.0 * SWIR1) / (SWIR1 + NIR) + (NIR / (NIR + Red) + Green / (Green + SWIR1)))',
            {
                'Green': image.select('Green'),
                'Red': image.select('Red'),
                'NIR': image.select('NIR'),
                'SWIR1': image.select('SWIR1')
            }
        )

    @classmethod
    def calculate_ndbsi(cls, image):
        """计算 NDBSI 干度指数"""
        si = cls.calculate_si(image)
        ibi = cls.calculate_ibi(image)
        return ibi.add(si).divide(2).clamp(-1, 1).rename('NDBSI')

    # RVI 不再有专门的 calculate_rvi —— 它已统一到注册表里的公式
    # 'NIR / Red'（文献口径，Jordan 1969 / Simple Ratio），
    # 分母趋零的像元由 valid_range=(0, 30) 掩成 NoData。
    # 旧实现在 Red<0.001 处置 0，那个 0 会被读成"完全无植被"，
    # 但真相是那里没有有效观测 —— 已删除。

    @staticmethod
    def calculate_dvi(image):
        """计算 DVI (差值植被指数)"""
        nir = image.select('NIR')
        red = image.select('Red')
        return nir.subtract(red).rename('DVI')

    @classmethod
    def calculate_fvc(cls, image, ndvi=None, ndvi_min=None, ndvi_max=None):
        """
        计算 FVC (植被覆盖度) —— 固定 NDVI 端元口径

        Args:
            image: 含 NIR/Red 波段的影像
            ndvi: 已算好的 NDVI 影像；为 None 时由 image 现场计算。
                  显式传入可避免重复计算，也避免依赖"影像里是否已有 NDVI 波段"
                  这种需要服务端判定的条件。
            ndvi_min: 裸土 NDVI 端元，默认 constants.NDVI_MIN
            ndvi_max: 纯植被 NDVI 端元，默认 constants.NDVI_MAX

        Returns:
            ee.Image: FVC 影像 (0-1)
        """
        ndvi_min = NDVI_MIN if ndvi_min is None else ndvi_min
        ndvi_max = NDVI_MAX if ndvi_max is None else ndvi_max
        if ndvi is None:
            ndvi = cls.calculate_ndvi(image)
        return ndvi.subtract(ndvi_min) \
            .divide(ndvi_max - ndvi_min) \
            .clamp(0, 1) \
            .rename('FVC')

    # ==================== 客户端能力判定 ====================
    # 这些方法全部在 Python 侧运行，不产生任何 EE 调用。
    # 之所以不用 ee.Algorithms.If + bandNames().contains()：If 的两个分支
    # 无论条件真假都会被服务端求值，所以它保护不住 image.select('缺失波段')。

    @staticmethod
    def produced_bands(data_source, polarization=None):
        """返回某数据源预处理后实际产出的标准波段列表（客户端已知）。"""
        bands = list(DATA_SOURCE_PRODUCED_BANDS.get(data_source, []))
        if data_source == 'Sentinel-1':
            bands = list(SENTINEL1_POLARIZATION_BANDS.get(polarization or 'DV', ['VV', 'VH']))
        return bands

    @classmethod
    def supports_index(cls, index_name, available_bands, data_source=None):
        """判断单个指数在给定波段集合 / 数据源下是否可算。"""
        have = set(available_bands or [])
        if index_name == 'WET':
            if data_source in WET_UNSUPPORTED_DATA_SOURCES:
                return False
            return set(WET_SENTINEL2_BANDS) <= have or set(WET_LANDSAT_BANDS) <= have
        required = INDEX_REQUIRED_BANDS.get(index_name)
        if required is None:
            # 未登记的指数（如自定义指数）交给调用方自己负责
            return True
        return set(required) <= have

    @classmethod
    def supported_indices(cls, requested, available_bands, data_source=None):
        """过滤出可算的指数，保持请求顺序。"""
        return [
            idx for idx in (requested or [])
            if cls.supports_index(idx, available_bands, data_source)
        ]

    @classmethod
    def unsupported_indices(cls, requested, available_bands, data_source=None):
        """返回被过滤掉的指数，便于向用户回报原因。"""
        supported = set(cls.supported_indices(requested, available_bands, data_source))
        return [idx for idx in (requested or []) if idx not in supported]

    @classmethod
    def wet_variant(cls, available_bands):
        """WET 走 Sentinel-2 12 波段公式还是 Landsat 缨帽变换。"""
        have = set(available_bands or [])
        if set(WET_SENTINEL2_BANDS) <= have:
            return 'sentinel2'
        if set(WET_LANDSAT_BANDS) <= have:
            return 'landsat'
        return None

    @classmethod
    def _get_landsat_sensor_id(cls, image):
        property_names = image.propertyNames()
        explicit_sensor = ee.String(ee.Algorithms.If(
            property_names.contains('sensor_id'),
            image.get('sensor_id'),
            ''
        ))
        spacecraft_sensor = ee.String(ee.Algorithms.If(
            property_names.contains('SPACECRAFT_ID'),
            ee.String(image.get('SPACECRAFT_ID'))
                .replace('LANDSAT_', 'L')
                .replace('_', ''),
            ''
        ))
        time_start = ee.Number(ee.Algorithms.If(
            property_names.contains('system:time_start'),
            image.get('system:time_start'),
            ee.Date('2015-01-01').millis()
        ))
        fallback_year = ee.Number(ee.Algorithms.If(
            property_names.contains('year'),
            image.get('year'),
            ee.Date(time_start).get('year')
        ))
        fallback_sensor = ee.String(ee.Algorithms.If(
            fallback_year.lt(2012),
            'L5',
            ee.Algorithms.If(fallback_year.eq(2012), 'L7', 'L8')
        ))
        resolved = ee.String(ee.Algorithms.If(
            explicit_sensor.length().gt(0),
            explicit_sensor,
            ee.Algorithms.If(spacecraft_sensor.length().gt(0), spacecraft_sensor, fallback_sensor)
        ))
        # 规范化：单景链路曾写入纯数字 sensor_id（'5' / '8'），会让下面
        # compareTo('L5') 全部失配、静默回落到 L8 的 Planck 常数。
        # 这里把缺失的 'L' 前缀补上，两条链路统一为 'L5'/'L7'/'L8'/'L9'。
        return ee.String(ee.Algorithms.If(
            resolved.match('^L').length().gt(0),
            resolved,
            ee.String('L').cat(resolved)
        ))

    @staticmethod
    def _string_equals(value, target):
        return ee.String(value).compareTo(target).eq(0)

    @classmethod
    def _get_landsat_wet_coefficients(cls, image):
        # 不再对 LandsatComposite 特判固定 L8：该合成资产 1984-2012 年
        # 实际来自 TM/ETM+，固定 OLI 系数会造成系统偏差。合成影像带
        # year 属性，_get_landsat_sensor_id 会按年份推断 L5/L7/L8，
        # 与 LST 的 Planck 常数走同一套代际机制。
        sensor_id = cls._get_landsat_sensor_id(image)
        return ee.List(ee.Algorithms.If(
            cls._string_equals(sensor_id, 'L4'),
            LANDSAT_WET_COEFFICIENTS['L4'],
            ee.Algorithms.If(
                cls._string_equals(sensor_id, 'L5'),
                LANDSAT_WET_COEFFICIENTS['L5'],
                ee.Algorithms.If(
                    cls._string_equals(sensor_id, 'L7'),
                    LANDSAT_WET_COEFFICIENTS['L7'],
                    ee.Algorithms.If(
                        cls._string_equals(sensor_id, 'L9'),
                        LANDSAT_WET_COEFFICIENTS['L9'],
                        LANDSAT_WET_COEFFICIENTS['L8']
                    )
                )
            )
        ))

    @classmethod
    def _get_landsat_thermal_constants(cls, image):
        sensor_id = cls._get_landsat_sensor_id(image)
        return ee.Dictionary(ee.Algorithms.If(
            cls._string_equals(sensor_id, 'L4'),
            LANDSAT_THERMAL_CONSTANTS['L4'],
            ee.Algorithms.If(
                cls._string_equals(sensor_id, 'L5'),
                LANDSAT_THERMAL_CONSTANTS['L5'],
                ee.Algorithms.If(
                    cls._string_equals(sensor_id, 'L7'),
                    LANDSAT_THERMAL_CONSTANTS['L7'],
                    ee.Algorithms.If(
                        cls._string_equals(sensor_id, 'L9'),
                        LANDSAT_THERMAL_CONSTANTS['L9'],
                        LANDSAT_THERMAL_CONSTANTS['L8']
                    )
                )
            )
        ))

    @classmethod
    def calculate_wet(cls, image, available_bands=None, variant=None):
        """
        计算 WET 湿度因子

        Args:
            image: 预处理后的影像
            available_bands: 客户端已知的波段清单，用于决定走哪条公式
            variant: 直接指定 'sentinel2' / 'landsat'，优先于 available_bands
        """
        variant = variant or cls.wet_variant(available_bands)
        if variant is None:
            raise ValueError('当前波段组合不支持 WET 计算')

        if variant == 'sentinel2':
            coeffs = SENTINEL2_WET_COEFFICIENTS
            return image.select(WET_SENTINEL2_BANDS) \
                .toArray() \
                .arrayDotProduct(ee.Image(ee.Array(coeffs))) \
                .rename('WET')

        coeffs = cls._get_landsat_wet_coefficients(image)
        return image.select(WET_LANDSAT_BANDS) \
            .toArray() \
            .arrayDotProduct(ee.Image(ee.Array(coeffs))) \
            .rename('WET')

    @staticmethod
    def calculate_lst(image):
        """
        计算 LST (地表温度，摄氏度)

        Args:
            image: 包含 TIR 波段的影像 (Kelvin)

        Returns:
            ee.Image: LST 影像 (Celsius)
        """
        return image.select('TIR').subtract(273.15).rename('LST')

    @classmethod
    def calculate_lst_rte(cls, image):
        """按 LST_RTE.js 的 RTE 流程计算 Landsat 地表温度（摄氏度）。"""
        ndvi = cls.calculate_ndvi(image).clamp(-1, 1)
        fvc = ndvi.expression(
            '((ndvi - ndvi_s) / (ndvi_v - ndvi_s)) * ((ndvi - ndvi_s) / (ndvi_v - ndvi_s))',
            {
                'ndvi': ndvi,
                'ndvi_s': 0.2,
                'ndvi_v': 0.5
            }
        ).where(ndvi.lt(0.2), 0).where(ndvi.gt(0.5), 1)

        red = image.select('Red')
        # QA_PIXEL 经 median()/mean() 合成后会变成浮点，而 bitwiseAnd 只接受整数
        # （历史报错：Image.bitwiseAnd: Bitwise operands must be integer only），
        # 因此这里强制转回整型再做位运算。
        qa = image.select('QA_PIXEL').toInt()
        water = qa.bitwiseAnd(1 << 7)

        lse_soil = red.expression('0.979 - 0.046 * red', {'red': red})
        lse_mixed = fvc.expression('0.987 * fvc + 0.971 * (1 - fvc)', {'fvc': fvc})
        emissivity = lse_mixed.where(ndvi.lt(0.2), lse_soil)
        emissivity = emissivity.where(ndvi.gt(0.5), 0.987)
        emissivity = emissivity.where(water.neq(0), 0.991)

        qa_mask = qa.bitwiseAnd(1 << 1).eq(0) \
            .And(qa.bitwiseAnd(1 << 2).eq(0)) \
            .And(qa.bitwiseAnd(1 << 3).eq(0)) \
            .And(qa.bitwiseAnd(1 << 4).eq(0)) \
            .And(qa.bitwiseAnd(1 << 5).eq(0))

        atran = image.select('ATRAN')
        urad = image.select('URAD')
        drad = image.select('DRAD')
        trad = image.select('TRAD')
        denom = atran.multiply(emissivity)
        bts = trad.subtract(urad) \
            .subtract(atran.multiply(ee.Image.constant(1).subtract(emissivity)).multiply(drad)) \
            .divide(denom)
        bts = bts.updateMask(qa_mask).updateMask(denom.gt(0)).updateMask(bts.gt(0))

        thermal_constants = cls._get_landsat_thermal_constants(image)
        k1 = ee.Number(thermal_constants.get('K1'))
        k2 = ee.Number(thermal_constants.get('K2'))

        return ee.Image.constant(k2) \
            .divide(ee.Image.constant(1).add(ee.Image.constant(k1).divide(bts)).log()) \
            .subtract(273.15) \
            .rename('LST_RTE')

    # 计算方式全部来自 indices.INDEX_REGISTRY：
    #   ('method', 方法名)  -> 调用本类上的同名方法（优先）
    #   ('formula', 表达式) -> 交给 ee.Image.expression 求值
    # 不再手写"指数名 -> 方法名"的第二张表。
    _COMPUTATION = computation_map()

    # compute_all（未指定 selected_indices）时尝试计算的全部指数。
    # 只取注册表里标记为 user_selectable 的，与前端指数复选框一一对应。
    ALL_INDICES = user_selectable_indices()

    @staticmethod
    def calculate_vv_vh_ratio(image):
        """VV/VH 比值（dB 域为减法）"""
        return image.select('VV').subtract(image.select('VH')).rename('VV_VH_Ratio')

    @staticmethod
    def calculate_sdwi(image):
        """SDWI（dB 域为加法）"""
        return image.select('VV').add(image.select('VH')).rename('SDWI')

    @staticmethod
    def calculate_nrpb(image):
        """NRPB = (VV - VH) / (VV + VH)（dB 域变体）。

        必须用 ee.Image.expression 而不是 GEE 的归一化差函数
        （normalizedDifference）：后者会把任一输入波段为负值的像元整体
        掩掉（官方文档明确如此），而 S1_GRD 的 VV/VH 是 dB 值、几乎全负 ——
        用它会让 NRPB 输出几乎全空（实测 23852 像元只剩 62 个，全是正值的
        异常强散射像元）。分母趋零导致的发散值（实测可到 ±1000）由
        注册表 valid_range=(-1,1) 掩成 NoData。
        """
        return image.expression(
            '(VV - VH) / (VV + VH)',
            {'VV': image.select('VV'), 'VH': image.select('VH')}
        ).rename('NRPB')

    @classmethod
    def calculate_by_formula(cls, image, index_name, formula=None, required_bands=None):
        """
        用 ee.Image.expression 计算公式型指数。

        与"指数计算器"的自定义公式走的是同一条求值路径，因此预设指数
        在两处的数值必然一致。

        若注册表给该指数声明了 valid_range，区间外的像元会被掩成 NoData。
        """
        meta = get_index(index_name) or {}
        formula = formula or meta.get('formula')
        if not formula:
            raise ValueError(f'指数 {index_name} 没有登记公式')
        bands = list(required_bands or meta.get('required_bands') or [])
        band_map = {band: image.select(band) for band in bands}
        result = image.expression(formula, band_map).rename(index_name)
        return cls.mask_to_valid_range(result, meta.get('valid_range'))

    @staticmethod
    def mask_to_valid_range(image, valid_range):
        """把落在物理有效区间外的像元掩成 NoData。

        为什么是掩膜而不是钳位或置 0：区间外的像元不是"测到了一个很大的值"，
        而是**没测到**（比值型指数的分母低于传感器噪声底，或大气校正出了负
        反射率）。钳到上限会在直方图上造出一条假的平台，置 0 会被读成
        "完全无植被" —— 两者都是往数据里注入看起来合法的假值。
        掩成 NoData 之后，统计自动跳过它，QGIS/ArcGIS 的拉伸也不会被带偏。
        """
        if not valid_range:
            return image
        lo, hi = valid_range
        return image.updateMask(image.gte(lo).And(image.lte(hi)))

    @classmethod
    def calculate_index(cls, image, index_name, available_bands=None,
                        ndvi=None, ndvi_min=None, ndvi_max=None):
        """
        按注册表计算单个指数。

        这是"一个指数怎么算"的唯一入口 —— calculate_all_indices 与
        指数计算器都走它，因此不存在两条链路算出不同数值的可能。
        """
        entry = cls._COMPUTATION.get(index_name)
        if entry is None:
            raise ValueError(f'未登记的指数: {index_name}')
        kind, how = entry

        if kind == 'formula':
            return cls.calculate_by_formula(image, index_name)

        # 两个需要额外入参的方法型指数
        if index_name == 'FVC':
            band = cls.calculate_fvc(
                image, ndvi=ndvi, ndvi_min=ndvi_min, ndvi_max=ndvi_max
            )
        elif index_name == 'WET':
            band = cls.calculate_wet(image, available_bands=available_bands)
        else:
            band = getattr(cls, how)(image)
        # method 型指数同样应用 valid_range 掩膜，与 formula 型一致。
        # 历史坑：此处曾直接 return，导致 SAR 指数（VV_VH_Ratio/SDWI/NRPB）
        # 的物理有效区间形同虚设 —— 异常像元（强散射/噪声，实测可到
        # VV-VH=32.8dB、VV+VH=36.3dB）原样流入下载，Int16 定标时
        # 峰值×系数 > 32767 被 toInt16 截成假平台，GeoTIFF 数值"很奇怪"。
        meta = get_index(index_name) or {}
        return cls.mask_to_valid_range(band, meta.get('valid_range'))

    @classmethod
    def calculate_all_indices(cls, image, selected_indices=None,
                              available_bands=None, data_source=None,
                              ndvi_min=None, ndvi_max=None):
        """
        计算选定指数并作为波段追加。

        全程使用**客户端**能力判定：不可算的指数在 Python 侧就被过滤掉，
        绝不进入计算图。这样既不会出现 "Band pattern 'X' did not match any
        bands"（ee.Algorithms.If 两个分支都会求值），也保证同一集合内每景
        的波段数完全一致（否则 median()/medoid 行为不可预期）。

        Args:
            image: 预处理后的影像（标准波段名）
            selected_indices: 要计算的指数；None = 尝试注册表里全部可选指数
            available_bands: 客户端已知的波段清单。为 None 时按 data_source 推断；
                两者都没有则退化为"全部指数都试"（仅供调用方确知波段齐全时使用）
            data_source: 数据源名，用于推断波段和 WET 支持性
            ndvi_min / ndvi_max: FVC 的 NDVI 端元，默认走注册表里的固定值

        Returns:
            ee.Image: 追加了指数波段的影像
        """
        requested = list(selected_indices) if selected_indices else list(cls.ALL_INDICES)

        if available_bands is None and data_source is not None:
            available_bands = cls.produced_bands(data_source)

        usable = (requested if available_bands is None
                  else cls.supported_indices(requested, available_bands, data_source))
        if not usable:
            return image

        result = image
        # NDVI 只算一次，FVC 复用它
        ndvi = cls.calculate_ndvi(image) if ('NDVI' in usable or 'FVC' in usable) else None

        for index_name in usable:
            if index_name == 'NDVI':
                band = ndvi
            else:
                band = cls.calculate_index(
                    image, index_name,
                    available_bands=available_bands,
                    ndvi=ndvi, ndvi_min=ndvi_min, ndvi_max=ndvi_max,
                )
            result = result.addBands(band)

        return result

    def __str__(self):
        return f"{self.__class__.__name__}({self.name})"

    def __repr__(self):
        return self.__str__()
