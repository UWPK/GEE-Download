"""
GEE 土地覆盖数据处理模块
支持多种土地覆盖数据集的下载、统计和变化检测
"""

import logging
from datetime import datetime, timedelta

import ee
from constants import COUNTY_ASSET_ID
from services.raster_service import RasterService
from utils.naming import to_pinyin

logger = logging.getLogger(__name__)


class LandCoverProcessor:
    """土地覆盖数据处理类"""
    
    # 数据集配置：每个数据集包含时间类型、可用年份范围、色例等信息
    DATASETS_CONFIG = {
        'GLC_FCS10_2023': {
            'name': 'GLC_FCS10 2023 (10m)',
            'time_type': 'single',  # single: 单一年份, annual: 年度序列, range: 时间范围
            'year': 2023,
            'description': '全球10米土地覆盖数据（2023年）',
            'asset_id': 'projects/zhangxiao-glc10-cloudproj/assets/GLC_FCS10_maps_2023',
            'scale': 10,
            'classes': [11, 12, 20, 51, 52, 61, 62, 71, 72, 81, 82, 91, 92, 121, 122, 
                       130, 140, 150, 181, 182, 183, 184, 185, 186, 187, 191, 192, 200, 
                       210, 220, 0],
            'palette': ["#f096ff", "#ffff63", "#bcf0f0", 
                       "#006400", "#4c7300", "#00a000", "#a8c800", "#003c00", "#005000", "#285000", "#286400", "#a0b432", "#788200",
                       "#964b00", "#966400", "#ffb432", "#ffdcd2", "#ffebaf",
                       "#00a884", "#00E0F0", "#6070C0", "#828282", "#ff00ff", "#66cdab", "#444f89",
                       "#c31400", "#931400", "#fff5d7", "#0046c8", "#ffffff", "#ffffff"],
            # 注意：GLC_FCS10 的森林编码与 GLC_FCS30D **官方就是相反的**，
            # 不是笔误，不要"统一"它们！
            # - GLC_FCS10 (ESSD 2025 论文 Table 2)：51=Closed、52=Open；
            # - GLC_FCS30D (Zenodo 官方图例 CSV)：51=Open、52=Closed。
            # 下面 _get_glc_fcs10_2023 的 Hansen 树盖精化把 52/62/72/82/92
            # 当开阔林处理，正是 FCS10 官方编码。已于 2026-08-19 对照核实。
            'names': [
                "11: Herbaceous rainfed cropland", "12: Tree or shrub covered rainfed cropland",
                "20: Irrigated cropland", "51: Closed evergreen broadleaved forest",
                "52: Open evergreen broadleaved forest", "61: Closed deciduous broadleaved forest",
                "62: Open deciduous broadleaved forest", "71: Closed evergreen needleleaved forest",
                "72: Open evergreen needleleaved forest", "81: Closed deciduous needleleaved forest",
                "82: Open deciduous needleleaved forest", "91: Closed mixed-leaf forest",
                "92: Open mixed-leaf forest", "121: Evergreen shrubland", "122: Deciduous shrubland",
                "130: Grassland", "140: Lichens and mosses", "150: Sparse vegetation",
                "181: Swamp", "182: Marsh", "183: Lake/river flat", "184: Saline",
                "185: Mangrove forest", "186: Salt marsh", "187: Tidal flat",
                "191: Urban impervious surfaces", "192: Rural impervious surfaces",
                "200: Bare areas", "210: Water body", "220: Permanent snow and ice", "0: filled_value"
            ]
        },
        'CLCD': {
            'name': 'CLCD 中国土地覆盖 (30m)',
            'time_type': 'annual',
            'year_range': (1990, 2024),
            'description': '中国土地覆盖数据集（1990-2024）',
            'asset_prefix': 'projects/lulc-datase/assets/LULC_HuangXin/CLCD_v01_',
            'scale': 30,
            'classes': [1, 2, 3, 4, 5, 6, 7, 8, 9],
            'palette': ['#FAE39C', '#446F33', '#33A02C', '#ABD37B', '#1E69B4', '#A6CEE3', '#CFBDA3', '#E24290', '#289BE8'],
            'names': ['1: 耕地', '2: 森林', '3: 灌木', '4: 草地', '5: 水体', '6: 雪/冰', '7: 裸地', '8: 不透水面', '9: 湿地']
        },
        'GLC_FCS30D': {
            'name': 'GLC_FCS30D 全球土地覆盖 (30m)',
            'time_type': 'annual',
            'year_range': (1985, 2022),
            'strict_year': True,
            'available_years': [1985, 1990, 1995] + list(range(2000, 2023)),
            'description': '全球30米土地覆盖动态数据集（1985、1990、1995及2000-2022）',
            'asset_annual': 'projects/sat-io/open-datasets/GLC-FCS30D/annual',
            'asset_five_year': 'projects/sat-io/open-datasets/GLC-FCS30D/five-years-map',
            'scale': 30,
            'classes': [10,11,12,20,51,52,61,62,71,72,81,82,91,92,120,121,122,130,140,150,152,153,181,
                       182,183,184,185,186,187,190,200,201,202,210,220,0],
            'palette': ["#ffff64","#ffff64","#ffff00","#aaf0f0","#4c7300","#006400","#a8c800","#00a000",
                       "#005000","#003c00","#286400","#285000","#a0b432","#788200","#966400","#964b00",
                       "#966400","#ffb432","#ffdcd2","#ffebaf","#ffd278","#ffebaf","#00a884","#73ffdf",
                       "#9ebb3b","#828282","#f57ab6","#66cdab","#444f89","#c31400","#fff5d7","#dcdcdc",
                       "#fff5d7","#0046c8","#ffffff","#ffffff"],
            # 森林编码 51=开阔/52=密闭与 GLC_FCS10 相反 —— 两产品官方图例
            # 就是这样定义的（见上方 GLC_FCS10 处的核实说明），勿改。
            'names': [
                '10: 雨养农田', '11: 草本农田', '12: 树木或灌木（果园）农田', '20: 灌溉农田',
                '51: 开阔常绿阔叶林', '52: 密闭常绿阔叶林',
                '61: 开阔落叶阔叶林', '62: 密闭落叶阔叶林',
                '71: 开阔常绿针叶林', '72: 密闭常绿针叶林',
                '81: 开阔落叶针叶林', '82: 密闭落叶针叶林',
                '91: 开阔混交林', '92: 密闭混交林',
                '120: 灌木地', '121: 常绿灌木地', '122: 落叶灌木地',
                '130: 草地', '140: 地衣与苔藓',
                '150: 稀疏植被', '152: 稀疏灌木地', '153: 稀疏草本地',
                '181: 沼泽', '182: 湿地', '183: 淹没平原', '184: 盐地',
                '185: 红树林', '186: 盐沼', '187: 潮滩',
                '190: 不透水地表',
                '200: 裸地', '201: 固结裸地', '202: 非固结裸地',
                '210: 水体', '220: 永久冰雪', '0: 填充值',
            ]
        },
        'ESA_WorldCover': {
            'name': 'ESA WorldCover (10m)',
            'time_type': 'annual',
            'year_range': (2020, 2021),
            'description': 'ESA全球土地覆盖数据（10米分辨率，2020-2021）',
            'asset_id': 'ESA/WorldCover/v200',
            'scale': 10,
            'classes': [10, 20, 30, 40, 50, 60, 70, 80, 90, 95, 100],
            'palette': ['#006400', '#ffbb22', '#ffff4c', '#f096ff', '#fa0000', '#b4b4b4', '#f0f0f0', '#0064c8', '#0096a0', '#00cf75', '#fae6a0'],
            'names': ['10: 树木', '20: 灌木', '30: 草地', '40: 农田', '50: 建筑', '60: 裸地/稀疏植被', 
                     '70: 雪/冰', '80: 水体', '90: 湿地', '95: 红树林', '100: 苔藓地衣']
        },
        'Dynamic_World': {
            'name': 'Dynamic World (10m)',
            'time_type': 'range',
            'year_range': (2015, 2024),
            'description': 'Google动态世界土地覆盖（近实时）',
            'asset_id': 'GOOGLE/DYNAMICWORLD/V1',
            'scale': 10,
            'classes': [0, 1, 2, 3, 4, 5, 6, 7, 8],
            'palette': ['#419bdf', '#397d49', '#88b053', '#7a87c6', '#e49635', '#dfc35a', '#c4281b', '#a59b8f', '#b39fe1'],
            'names': ['0: 水体', '1: 树木', '2: 草地', '3: 淹没植被', '4: 农田', '5: 灌木', '6: 建筑', '7: 裸地', '8: 雪/冰']
        },
        'MODIS_LC': {
            'name': 'MODIS Land Cover (500m)',
            'time_type': 'annual',
            'year_range': (2001, 2024),
            'description': 'MODIS土地覆盖类型（500米分辨率，2001-2024）',
            'asset_id': 'MODIS/061/MCD12Q1',
            'scale': 500,
            'band': 'LC_Type1',
            'classes': list(range(1, 18)),  # IGBP 官方编码 1–17，17=水体
            'palette': ['#05450a', '#086a10', '#54a708', '#78d203', '#009900', '#c6b044', '#dcd159',
                       '#dade48', '#fbff13', '#b6ff05', '#27ff87', '#c24f44', '#a5a5a5', '#ff6d4c',
                       '#69fff8', '#f9ffa4', '#1c0dff'],
            'names': ['1: 常绿针叶林', '2: 常绿阔叶林', '3: 落叶针叶林', '4: 落叶阔叶林',
                     '5: 混交林', '6: 密灌丛', '7: 开阔灌木丛', '8: 多树稀树草原', '9: 热带草原',
                     '10: 草原', '11: 永久性湿地', '12: 耕地', '13: 城市和建成区',
                     '14: 农田/天然植被镶嵌', '15: 永久性冰雪', '16: 裸地/稀疏植被', '17: 水体']
        },
        'ESRI_LULC': {
            'name': 'ESRI 全球土地利用土地覆盖 (10m)',
            'time_type': 'annual',
            'year_range': (2017, 2025),
            'description': 'ESRI全球土地利用土地覆盖（10米分辨率，2017-2025）',
            'asset_id': 'projects/sat-io/open-datasets/landcover/ESRI_Global-LULC_10m_TS',
            'scale': 10,
            # Impact Observatory 原始编码：3/6 已合并进 11=Rangeland
            'classes': [1, 2, 4, 5, 7, 8, 9, 10, 11],
            'palette': ['#1A5BAB', '#358221', '#87D19E', '#FFDB5C', '#ED022A', '#EDE9E4', '#F2FAFF', '#C8C8C8', '#C6AD8D'],
            'names': ['1: 水体', '2: 树木', '4: 淹没植被', '5: 农作物', '7: 建成区',
                     '8: 裸地', '9: 雪/冰', '10: 云', '11: 草地/灌丛']
        },
        'C3S_LC': {
            'name': 'C3S 全球土地覆盖 (300m)',
            'time_type': 'annual',
            'year_range': (1992, 2022),
            'description': 'Copernicus全球土地覆盖数据（300米，FAO LCCS 22 类）',
            'asset_id': 'projects/sat-io/open-datasets/ESA/C3S-LC-L4-LCCS',
            'scale': 300,
            'band': 'b1',
            'classes': [10, 20, 30, 40, 50, 60, 70, 80, 90, 100, 110, 120, 130, 140, 150, 160, 170, 180, 190, 200, 210, 220],
            'palette': ['#ffff64', '#aaf0f0', '#dcf064', '#c8c864', '#006400', '#00a000', '#003c00', '#285000',
                       '#788200', '#8ca000', '#be9600', '#966400', '#ffb432', '#ffdcd2', '#ffebaf', '#00785a',
                       '#009678', '#00dc82', '#c31400', '#fff5d7', '#0046c8', '#ffffff'],
            'names': [
                '10: 雨养农田', '20: 灌溉或季节性淹水农田',
                '30: 镶嵌型农田（>50%）/自然植被（<50%）',
                '40: 镶嵌型自然植被（>50%）/农田（<50%）',
                '50: 阔叶常绿林', '60: 阔叶落叶林', '70: 针叶常绿林', '80: 针叶落叶林',
                '90: 混交林', '100: 镶嵌型乔木和灌木（>50%）/草本（<50%）',
                '110: 镶嵌型草本（>50%）/乔木和灌木（<50%）',
                '120: 灌木地', '130: 草地', '140: 地衣与苔藓', '150: 稀疏植被（<15%）',
                '160: 淡水或微咸水淹没林', '170: 盐水淹没林',
                '180: 被淹没的灌木或草本植被', '190: 城市与建成区',
                '200: 裸地', '210: 水体', '220: 永久冰雪',
            ]
        },
        'GlobeLand30': {
            'name': 'GlobeLand30 全球土地覆盖 (30m)',
            'time_type': 'annual',
            'year_range': (2000, 2020),
            'description': 'GlobeLand30全球土地覆盖数据（30米分辨率，仅2000/2010/2020）',
            'asset_prefix': 'users/studyroomGEE/LULC_Dataset/GlobeLand30_China/GlobeLand30_China_',
            'scale': 30,
            'classes': [10, 20, 30, 40, 50, 60, 70, 80, 90, 100],
            'palette': ['#FFFF64', '#0A6E0A', '#AAF0A0', '#DCF064', '#00A884', '#0046C8', '#FAB469', '#E60000', '#FFFACD', '#FAFAFA'],
            'names': ['10: 耕地', '20: 森林', '30: 草地', '40: 灌木', '50: 湿地', '60: 水体', '70: 冻原', '80: 人工地表', '90: 裸地', '100: 永久冰雪'],
            'available_years': [2000, 2010, 2020]  # 仅这三个年份可用
        },
        # ALCC：用户提供的作者共享逐年资产，不是 sat-io 等公开目录产品。
        # 资产 ID 与波段契约由使用者提供，本仓库未联网核验其权限与波段命名。
        'ALCC': {
            'name': 'ALCC 中国逐年土地覆盖 (1985-2022)',
            'time_type': 'annual',
            'year_range': (1985, 2022),
            'year': 2022,  # 默认年份（range 末年）
            'description': '作者共享的中国逐年土地覆盖（1985-2022，9 类）；资产 ID 由用户提供，未联网核验权限与波段契约',
            'asset_id': 'projects/ee-rurugo0052/assets/ALCC-1985-2022',
            # 每一年一个波段：先 mosaic 整集合，再 select land_cover_{year}，最后 clip
            'band_template': 'land_cover_{year}',
            'scale': 30,  # 可调整的默认导出尺度，未核验官方分辨率
            'scale_note': '默认值，未核验',
            'strict_year': True,  # 越界/非整数/布尔一律拒绝，绝不静默改年
            'classes': [10, 20, 30, 40, 50, 60, 80, 90, 100],
            'palette': ['#ffe319', '#076c18', '#aee724', '#6db892', '#60d3ff',
                        '#1064ff', '#7c42ed', '#9e851c', '#d2d2d2'],
            'names': ['10: 耕地', '20: 林地', '30: 草地', '40: 灌丛', '50: 湿地',
                      '60: 水体', '80: 不透水面', '90: 裸地', '100: 永久冰雪'],
        },
        'Copernicus_DEM': {
            'name': 'Copernicus DEM GLO-30 地形 (30m)',
            'time_type': 'static',
            'description': 'Copernicus 全球 30 米 DEM：高程、坡度、坡向',
            'scale': 30,
            'product_kind': 'terrain',
            'preview_band': 'elevation',
            'terrain_bands': [
                {'value': 'elevation', 'label': '高程', 'unit': 'm'},
                {'value': 'slope', 'label': '坡度', 'unit': '度'},
                {'value': 'aspect', 'label': '坡向', 'unit': '度'},
            ],
            'vis': {
                'min': 0,
                'max': 4000,
                'palette': ['006633', 'E5FFCC', '662A00', 'D8D8D8', 'F5F5F5'],
            },
            'classes': [],
            'palette': [],
            'names': [],
        },
        'FABDEM': {
            'name': 'FABDEM 地形 (约30m)',
            'time_type': 'static',
            'description': 'FABDEM 全球裸地高程，提供高程、坡度、坡向',
            'scale': 30,
            'product_kind': 'terrain',
            'preview_band': 'elevation',
            'terrain_bands': [
                {'value': 'elevation', 'label': '高程', 'unit': 'm'},
                {'value': 'slope', 'label': '坡度', 'unit': '度'},
                {'value': 'aspect', 'label': '坡向', 'unit': '度'},
            ],
            'vis': {'min': 0, 'max': 4000, 'palette': ['006633', 'E5FFCC', '662A00', 'D8D8D8', 'F5F5F5']},
            'classes': [], 'palette': [], 'names': [],
        },
        'SRTM': {
            'name': 'SRTM 地形 (约30m)',
            'time_type': 'static',
            'description': 'SRTM 全球高程（约南纬56度至北纬60度），提供高程、坡度、坡向',
            'scale': 30,
            'product_kind': 'terrain',
            'preview_band': 'elevation',
            'terrain_bands': [
                {'value': 'elevation', 'label': '高程', 'unit': 'm'},
                {'value': 'slope', 'label': '坡度', 'unit': '度'},
                {'value': 'aspect', 'label': '坡向', 'unit': '度'},
            ],
            'vis': {'min': 0, 'max': 4000, 'palette': ['006633', 'E5FFCC', '662A00', 'D8D8D8', 'F5F5F5']},
            'classes': [], 'palette': [], 'names': [],
        }
    }

    CODING_ORIGINAL = 'original'
    CODING_REMAPPED = 'remapped'

    @staticmethod
    def supports_remap(config):
        """原始类别值不是 0..N-1 或 1..N 时，才提供重分类选项。"""
        classes = list(config.get('classes') or [])
        n = len(classes)
        if n == 0:
            return False
        return classes != list(range(n)) and classes != list(range(1, n + 1))

    @classmethod
    def resolve_coding(cls, config, coding=None):
        requested = str(coding or cls.CODING_ORIGINAL).strip().lower()
        if requested == cls.CODING_REMAPPED and cls.supports_remap(config):
            return cls.CODING_REMAPPED
        return cls.CODING_ORIGINAL

    @staticmethod
    def parse_year_strict(year):
        """把用户年份解析为 int；None 表示未提供。

        拒绝布尔、浮点/非整数与非法字符串（含空串）。布尔是 int 的子类，
        必须先于 int 判断，否则 True 会被当成 1 悄悄放过。
        """
        if year is None:
            return None
        if isinstance(year, bool):
            raise ValueError(f'年份必须为整数，收到布尔值: {year!r}')
        if isinstance(year, int):
            return year
        if isinstance(year, str):
            text = year.strip()
            sign = 1
            digits = text
            if text[:1] in ('+', '-'):
                sign = -1 if text[0] == '-' else 1
                digits = text[1:]
            if digits.isascii() and digits.isdigit():
                return sign * int(digits)
        raise ValueError(f'年份必须为整数，收到: {year!r}')

    @classmethod
    def resolve_year(cls, config, year):
        """严格解析并校验年份；未提供时回落到配置默认年。

        越界/非整数/布尔一律抛 ValueError，**绝不静默改成其他年份**。
        返回可直接用于 "land_cover_{year}" 的整数年份。
        """
        parsed = cls.parse_year_strict(year)
        if parsed is None:
            default = config.get('year')
            if default is not None:
                return default
            return config['year_range'][1]
        year_range = config.get('year_range')
        if year_range:
            low, high = year_range
            if parsed < low or parsed > high:
                raise ValueError(f'年份 {parsed} 超出 {low}-{high} 范围')
        if config.get('available_years') and parsed not in config['available_years']:
            raise ValueError(f"该数据集不提供 {parsed} 年数据，请选择可用年份")
        return parsed

    @staticmethod
    def remapped_targets(config):
        return list(range(1, len(config['classes']) + 1))

    @classmethod
    def apply_coding(cls, image, config, coding):
        if config.get('product_kind') == 'terrain':
            return image
        if coding == cls.CODING_REMAPPED and cls.supports_remap(config):
            return image.remap(config['classes'], cls.remapped_targets(config))
        return image

    @classmethod
    def display_image(cls, image, config, coding):
        """预览用：GEE 色带按线性 min..max 映射，稀疏编码必须先映到 1..N。"""
        if config.get('product_kind') == 'terrain':
            return image.select([0])
        if cls.supports_remap(config) and coding == cls.CODING_ORIGINAL:
            return image.remap(config['classes'], cls.remapped_targets(config))
        return image

    @classmethod
    def vis_params(cls, config, coding):
        if config.get('product_kind') == 'terrain':
            return dict(config.get('vis') or {'min': 0, 'max': 4000})
        palette = list(config['palette'])
        n = len(palette)
        classes = list(config['classes'])
        if coding == cls.CODING_REMAPPED or cls.supports_remap(config):
            return {'min': 1, 'max': max(n, 1), 'palette': palette}
        if classes and classes[0] == 0:
            return {'min': 0, 'max': max(n - 1, 0), 'palette': palette}
        return {'min': 1, 'max': max(n, 1), 'palette': palette}

    @classmethod
    def class_label(cls, config, idx, coding):
        original = config['names'][idx]
        text = original.split(':', 1)[-1].strip() if ':' in original else original
        if coding == cls.CODING_REMAPPED:
            return f'{idx + 1}: {text}'
        return original

    @classmethod
    def legend_items(cls, config, coding):
        items = []
        for i, _name in enumerate(config['names']):
            if i < len(config['palette']):
                items.append({
                    'name': cls.class_label(config, i, coding),
                    'color': config['palette'][i],
                })
        return items

    @classmethod
    def lookup_class(cls, config, class_value, coding):
        if class_value is None:
            return None, None
        try:
            value = int(class_value)
        except (TypeError, ValueError):
            return f'未知类别 ({class_value})', None
        if coding == cls.CODING_REMAPPED and cls.supports_remap(config):
            idx = value - 1
            if not (0 <= idx < len(config['names'])):
                return f'未知类别 ({value})', None
        else:
            try:
                idx = config['classes'].index(value)
            except ValueError:
                return f'未知类别 ({value})', None
        name = cls.class_label(config, idx, coding)
        color = None
        if idx < len(config['palette']):
            color = str(config['palette'][idx]).lstrip('#')
        return name, color

    @classmethod
    def format_terrain_readings(cls, config, value_dict):
        """把 DEM reduceRegion 结果转成带单位的读数，不走分类查表。"""
        by_band = {
            item.get('value'): item
            for item in (config.get('terrain_bands') or [])
            if item.get('value')
        }
        readings = []
        for band, raw in (value_dict or {}).items():
            meta = by_band.get(band, {})
            readings.append({
                'band': band,
                'label': meta.get('label') or band,
                'value': raw,
                'unit': meta.get('unit') or '',
            })
        return readings

    def __init__(self):
        """初始化处理器"""
        self.county_data = ee.FeatureCollection(COUNTY_ASSET_ID)

    def get_roi(self, province=None, city=None, county=None):
        from services.roi_service import filter_admin_collection
        return filter_admin_collection(self.county_data, province, city, county).geometry()

    def get_roi_from_local_shp(self, shp_path):
        from services.roi_service import load_local_shp_collection, validate_roi_geometry
        geometry = load_local_shp_collection(shp_path).geometry()
        validate_roi_geometry(geometry, source_desc=f'Shapefile: {shp_path}', require_area=True)
        return geometry

    def _validate_roi_geometry(self, geometry, source_desc):
        from services.roi_service import validate_roi_geometry
        return validate_roi_geometry(geometry, source_desc=source_desc, require_area=True)

    def get_roi_from_asset(self, asset_id):
        from services.roi_service import load_asset_collection, validate_roi_geometry
        geometry = load_asset_collection(asset_id, validate_size=True).geometry()
        validate_roi_geometry(geometry, source_desc=f'GEE 资产: {asset_id}', require_area=True)
        return geometry
    
    def get_landcover_data(self, dataset_name, roi, year=None, start_date=None, end_date=None,
                           coding='original', bands=None):
        """获取土地覆盖数据。getter 一律返回产品原始类别值，再按 coding 决定是否重映射。"""
        config = self.DATASETS_CONFIG.get(dataset_name)
        if not config:
            raise Exception(f'不支持的数据集: {dataset_name}')

        getters = {
            'GLC_FCS10_2023': lambda: self._get_glc_fcs10_2023(roi, config),
            'CLCD': lambda: self._get_clcd(roi, year, config),
            'GLC_FCS30D': lambda: self._get_glc_fcs30d(roi, year, config),
            'ESA_WorldCover': lambda: self._get_esa_worldcover(roi, year, config),
            'Dynamic_World': lambda: self._get_dynamic_world(roi, start_date, end_date, config),
            'MODIS_LC': lambda: self._get_modis_lc(roi, year, config),
            'ESRI_LULC': lambda: self._get_esri_lulc(roi, year, config),
            'C3S_LC': lambda: self._get_c3s_lc(roi, year, config),
            'GlobeLand30': lambda: self._get_globeland30(roi, year, config),
            'ALCC': lambda: self._get_alcc(roi, year, config),
            'Copernicus_DEM': lambda: self._get_copernicus_dem(roi, config, bands),
            'FABDEM': lambda: self._get_terrain(roi, bands, 'projects/sat-io/open-datasets/FABDEM', collection=True),
            'SRTM': lambda: self._get_terrain(roi, bands, 'USGS/SRTMGL1_003', band='elevation'),
        }
        getter = getters.get(dataset_name)
        if getter is None:
            raise Exception(f'数据集 {dataset_name} 的获取方法未实现')
        image = getter()
        if config.get('product_kind') == 'terrain':
            return image
        return self.apply_coding(image, config, self.resolve_coding(config, coding))

    def _get_copernicus_dem(self, roi, config, bands=None):
        return self._get_terrain(roi, bands, 'COPERNICUS/DEM/GLO30', band='DEM', collection=True)

    def _get_terrain(self, roi, bands, asset_id, band=None, collection=False):
        if collection:
            images = ee.ImageCollection(asset_id).filterBounds(roi)
            if band:
                images = images.select(band)
            else:
                images = images.select([0])
            projection = ee.Image(images.first()).projection()
            dem = images.mosaic().setDefaultProjection(projection)
        else:
            dem = ee.Image(asset_id).select(band)
        products = ee.Terrain.products(dem.rename('elevation').toFloat())
        allowed = {'elevation', 'slope', 'aspect'}
        wanted = [name for name in (bands or ['elevation', 'slope', 'aspect']) if name in allowed]
        if not wanted:
            wanted = ['elevation']
        if 'elevation' in wanted:
            wanted = ['elevation'] + [name for name in wanted if name != 'elevation']
        return products.select(wanted).clip(roi)
    
    def _get_glc_fcs10_2023(self, roi, config):
        """获取 GLC_FCS10 2023 数据"""
        # 获取资产列表
        maplist = ee.data.getList({'id': config['asset_id']})
        
        # 合并所有 V3 版本的影像
        GLC10_Col = ee.ImageCollection([])
        for item in maplist:
            if 'V3' in item['id'].split('/')[4]:
                GLC10_Col = GLC10_Col.merge(ee.Image(item['id']).rename('classification'))
        
        # 使用 Hansen 树覆盖数据进行森林分类优化
        treeCover = ee.Image('UMD/hansen/global_forest_change_2023_v1_11').select('treecover2000')
        open_forest = treeCover.gt(15).And(treeCover.lte(35))
        
        glc10_maps = GLC10_Col.max()
        
        # 处理开放森林
        open_forestmap = glc10_maps.eq(52).Or(glc10_maps.eq(62)).Or(glc10_maps.eq(72)).Or(glc10_maps.eq(82)).Or(glc10_maps.eq(92))
        tree_openForest = open_forestmap.And(open_forest.Not())
        open_forestmap = glc10_maps.subtract(tree_openForest).multiply(open_forestmap)
        glc10_maps = glc10_maps.multiply(open_forestmap.eq(0)).add(open_forestmap)
        
        return glc10_maps.clip(roi)
    
    def _get_clcd(self, roi, year, config):
        """获取 CLCD 数据"""
        if year is None:
            year = config['year_range'][1]

        asset_path = config['asset_prefix'] + str(year)
        return ee.Image(asset_path).clip(roi)
    
    def _get_glc_fcs30d(self, roi, year, config):
        """获取 GLC_FCS30D 数据"""
        year = self.resolve_year(config, year)
        if year < 2000:
            # 使用五年期数据: 1985(b1), 1990(b2), 1995(b3)
            if year == 1985:
                band_num = 1
            elif year == 1990:
                band_num = 2
            else:  # 1995
                band_num = 3
            
            # 先mosaic整个集合，再select波段
            GLC_FCS30D = ee.ImageCollection(config['asset_five_year']).mosaic() \
                .select('b' + str(band_num)) \
                .clip(roi)
        else:
            # 使用年度数据: 2000年是b1, 2001年是b2, 以此类推
            band_num = year - 1999
            
            # 先mosaic整个集合，再select波段
            GLC_FCS30D = ee.ImageCollection(config['asset_annual']).mosaic() \
                .select('b' + str(band_num)) \
                .clip(roi)
        
        return GLC_FCS30D
    
    def _get_esa_worldcover(self, roi, year, config):
        """获取 ESA WorldCover 数据"""
        if year is None:
            year = config['year_range'][1]
        
        # ESA WorldCover: v100(2020) 和 v200(2021)
        if year == 2020:
            asset_id = 'ESA/WorldCover/v100'
        else:  # 2021 或其他年份默认使用 v200
            asset_id = 'ESA/WorldCover/v200'
        
        image = ee.ImageCollection(asset_id).first().select('Map').clip(roi)
        return image
    
    def _get_dynamic_world(self, roi, start_date, end_date, config):
        """获取 Dynamic World 数据（时间范围合成）"""
        if not start_date or not end_date:
            # 默认使用最近一年。'now' 不是合法的 EE 日期字符串，必须在
            # Python 端算好具体日期再传；条件用 not 而不是 is None，
            # 前端传空串时同样落到默认值而不是把 '' 送进 filterDate。
            now = datetime.now()
            end_date = now.strftime('%Y-%m-%d')
            start_date = (now - timedelta(days=365)).strftime('%Y-%m-%d')
        
        collection = ee.ImageCollection(config['asset_id']) \
            .filterBounds(roi) \
            .filterDate(start_date, ee.Date(end_date).advance(1, 'day')) \
            .select('label')
        
        # 使用众数合成
        image = collection.mode().clip(roi)
        return image
    
    def _get_modis_lc(self, roi, year, config):
        """获取 MODIS Land Cover 数据"""
        if year is None:
            year = config['year_range'][1]
        
        # MODIS 使用日期过滤
        start_date = ee.Date.fromYMD(year, 1, 1)
        end_date = ee.Date.fromYMD(year + 1, 1, 1)
        
        collection = ee.ImageCollection(config['asset_id']) \
            .filterBounds(roi) \
            .filterDate(start_date, end_date)
        
        image = collection.first().select(config['band']).clip(roi)
        return image
    
    def _get_esri_lulc(self, roi, year, config):
        """获取 ESRI LULC 数据"""
        if year is None:
            year = config['year_range'][1]
        
        # ESRI LULC 使用日期过滤，先mosaic再select b1波段
        start_date = str(year) + '-01-01'
        end_date = str(year) + '-01-02'
        
        image = ee.ImageCollection(config['asset_id']) \
            .filterDate(start_date, end_date) \
            .mosaic() \
            .select('b1') \
            .clip(roi)
        
        return image
    
    def _get_c3s_lc(self, roi, year, config):
        """获取 C3S Land Cover 数据"""
        if year is None:
            year = config['year_range'][1]
        
        # C3S 使用日期过滤
        start_date = str(year) + '-01-01'
        end_date = str(year) + '-01-02'
        
        image = ee.ImageCollection(config['asset_id']) \
            .filterDate(start_date, end_date) \
            .first() \
            .select(config.get('band') or 'b1') \
            .clip(roi)
        
        return image
    
    def _get_globeland30(self, roi, year, config):
        """获取 GlobeLand30 数据"""
        if year is None:
            year = config['year_range'][1]
        
        # GlobeLand30 只有特定年份可用
        available_years = config.get('available_years', [2000, 2010, 2020])
        
        # 找到最接近的可用年份
        if year not in available_years:
            closest_year = min(available_years, key=lambda x: abs(x - year))
            logger.warning("GlobeLand30 不支持 %s 年，使用最接近的 %s 年", year, closest_year)
            year = closest_year
        
        # 构建资产路径
        asset_path = config['asset_prefix'] + str(year)
        
        image = ee.Image(asset_path).clip(roi)
        
        return image

    def _get_alcc(self, roi, year, config):
        """获取 ALCC 逐年数据：整集合先 mosaic，再 select land_cover_{year}，最后 clip。

        年份必须先严格校验：越界/非整数/布尔直接报错，不会退到别的年份。
        返回的是产品**原始类别值**，是否重映射由 get_landcover_data 按 coding 决定。
        """
        resolved_year = self.resolve_year(config, year)
        band = config['band_template'].format(year=resolved_year)
        return (
            ee.ImageCollection(config['asset_id'])
            .mosaic()
            .select(band)
            .clip(roi)
        )

    def download_tiles(self, image, roi, output_dir, prefix, scale=30, rows=2, cols=2,
                       progress_callback=None, progress_label=None, logger=None, resume_source=None):
        """分块下载到本地（支持断点续传，返回 {'total','skipped','downloaded'}）"""
        return RasterService.download_tiles(
            image, roi, output_dir, prefix, scale=scale, rows=rows, cols=cols,
            progress_callback=progress_callback, progress_label=progress_label,
            logger=logger, resume_source=resume_source,
        )
    
    def merge_tiles(self, input_dir, output_filename=None, roi_geojson=None, prefix=None):
        """合并分块影像"""
        return RasterService.merge_tiles(
            input_dir, output_filename or "_merged.tif",
            roi_geojson=roi_geojson, prefix=prefix,
        )
