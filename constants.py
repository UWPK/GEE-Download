"""
常量定义 - 波段映射、可视化参数等

注意：所有与**指数**相关的定义（所需波段、可视化量程、配色、公式）都不在本文件，
而是由 `indices.INDEX_REGISTRY` 单一定义、在本文件末尾派生。加新指数请改 indices.py。
"""

from indices import (
    NDVI_MAX,
    NDVI_MIN,
    required_bands_map,
    vis_params_map,
)

# ==================== 波段映射 ====================

# Sentinel-2 波段映射
SENTINEL2_BANDS = {
    'Blue': 'B2',
    'Green': 'B3',
    'Red': 'B4',
    'NIR': 'B8',
    'SWIR1': 'B11',
    'SWIR2': 'B12'
}

# Sentinel-2 扩展波段映射（用于 WET 等高级因子）
SENTINEL2_EXTRA_BANDS = {
    'Aerosol': 'B1',
    'RedEdge1': 'B5',
    'RedEdge2': 'B6',
    'RedEdge3': 'B7',
    'NIR2': 'B8A',
    'WaterVapor': 'B9'
}

# 全国县级行政区划（ROI 行政过滤的唯一资产）
import os
COUNTY_ASSET_ID = os.getenv('GEE_COUNTY_ASSET_ID') or []

# ==================== 数据集 ID ====================

LANDSAT_COLLECTIONS = {
    'L9': 'LANDSAT/LC09/C02/T1_L2',
    'L8': 'LANDSAT/LC08/C02/T1_L2',
    'L7': 'LANDSAT/LE07/C02/T1_L2',
    'L5': 'LANDSAT/LT05/C02/T1_L2'
}

SENTINEL2_COLLECTIONS = {
    'S2A': 'COPERNICUS/S2_SR_HARMONIZED',
    'S2B': 'COPERNICUS/S2_SR_HARMONIZED',
    'S2C': 'COPERNICUS/S2_SR_HARMONIZED',
    'ALL': 'COPERNICUS/S2_SR_HARMONIZED'
}

HLS_COLLECTIONS = {
    'HLSL30': 'NASA/HLS/HLSL30/v002',
    'HLSS30': 'NASA/HLS/HLSS30/v002'
}

# Cloud Score Plus（Sentinel-2 云掩膜）
SENTINEL2_CS_PLUS_COLLECTION = 'GOOGLE/CLOUD_SCORE_PLUS/V1/S2_HARMONIZED'

# ==================== 缩放因子 ====================

# Landsat SR 波段缩放
LANDSAT_SR_SCALE = 0.0000275
LANDSAT_SR_OFFSET = -0.2

# Landsat 热红外缩放
LANDSAT_TIR_SCALE = 0.00341802
LANDSAT_TIR_OFFSET = 149.0

# Sentinel-2 缩放
SENTINEL2_SCALE = 0.0001

# HLS 反射率：NASA/HLS v002 在 GEE 中已是 0~1 浮点反射率，无需缩放
# （历史：曾定义 HLS_SCALE=0.0001 并乘在 standardize 里，导致 HLS 影像全黑，
#  已于修复中移除——不要再对 HLS 反射率波段乘任何缩放系数）

# Landsat 大气辅助波段缩放
LANDSAT_ATRAN_SCALE = 0.0001
LANDSAT_URAD_SCALE = 0.001
LANDSAT_DRAD_SCALE = 0.001
LANDSAT_TRAD_SCALE = 0.001

# ==================== 云掩膜配置 ====================

# Landsat QA_PIXEL 波段位定义
LANDSAT_QA_BITS = {
    'DILATED_CLOUD': 1,
    'CIRRUS': 2,
    'CLOUD': 3,
    'CLOUD_SHADOW': 4,
    'SNOW': 5
}

# HLS Fmask 波段位定义
HLS_FMASK_BITS = {
    'CLOUD': 1,
    'ADJACENT': 2,
    'CLOUD_SHADOW': 3,
    'SNOW': 4,
    'WATER': 5
}

# ==================== 数据源实际产出的标准波段 ====================
# 说明：这里描述的是各 processor 预处理后**实际产出**的波段（含 LST_RTE 需要的
# 大气辅助波段），与 Config.BAND_MAPPINGS（面向用户的可下载波段清单）不同。
# 它是"某个指数在当前数据源下能不能算"的客户端判定依据 —— 见
# SatelliteProcessor.supported_indices()。绝不要用 ee.Algorithms.If 做这种判定，
# 因为 If 的两个分支都会被服务端求值。
DATA_SOURCE_PRODUCED_BANDS = {
    'Landsat原始数据': [
        'Blue', 'Green', 'Red', 'NIR', 'SWIR1', 'SWIR2', 'TIR',
        'ATRAN', 'URAD', 'DRAD', 'TRAD', 'QA_PIXEL',
    ],
    'LandsatComposite': ['Blue', 'Green', 'Red', 'NIR', 'SWIR1', 'SWIR2'],
    'Sentinel-2': [
        'Aerosol', 'Blue', 'Green', 'Red', 'RedEdge1', 'RedEdge2', 'RedEdge3',
        'NIR', 'NIR2', 'WaterVapor', 'SWIR1', 'SWIR2', 'cs_cdf',
    ],
    'Sentinel-1': ['VV', 'VH'],
    'HLSL30': ['Blue', 'Green', 'Red', 'NIR', 'SWIR1', 'SWIR2'],
    'HLSS30': [
        'Blue', 'Green', 'Red', 'RedEdge1', 'RedEdge2', 'RedEdge3',
        'NIR', 'NIR2', 'SWIR1', 'SWIR2',
    ],
    # 融合模式统一到两个子集合的公共波段（见 HLSProcessor._band_mapping）
    'HLS融合': ['Blue', 'Green', 'Red', 'NIR', 'SWIR1', 'SWIR2'],
}

# Sentinel-1 单极化（SV）只有 VV，双极化指数不可用
SENTINEL1_POLARIZATION_BANDS = {
    'DV': ['VV', 'VH'],
    'SV': ['VV'],
    'DH': ['HH', 'HV'],
}

# 每个指数所需的波段（客户端判定）—— 由 indices.INDEX_REGISTRY 派生。
# WET 有 S2 / Landsat 两种变体，单列在下方。
INDEX_REQUIRED_BANDS = required_bands_map()

# WET 的两条计算路径所需波段。
# 注意：波段顺序必须与下方 *_WET_COEFFICIENTS 的系数顺序严格一致
# （arrayDotProduct 按位置配对），因此统一从 *_WET_TERMS 派生，不要手写两份。
WET_LANDSAT_BANDS = ['Blue', 'Green', 'Red', 'NIR', 'SWIR1', 'SWIR2']

# WET 的 Landsat 缨帽变换系数只对 Landsat 传感器标定过，
# 这些数据源不提供 WET
WET_UNSUPPORTED_DATA_SOURCES = {'HLSL30', 'HLSS30', 'HLS融合'}

# ==================== 可视化参数 ====================

# 由 indices.INDEX_REGISTRY 派生（GEEProcessor.VIS_PARAMS 直接引用本表）。
# 量程单位说明：LST / LST_RTE 都是**摄氏度** —— calculate_lst 与
# calculate_lst_rte 均已 subtract(273.15)。
VIS_PARAMS = vis_params_map()

# SAR 原始波段不是"指数"，不在注册表里，单独补上
VIS_PARAMS.update({
    'VV': {'min': -25, 'max': 0, 'palette': ['000000', 'FFFFFF']},
    'VH': {'min': -30, 'max': -5, 'palette': ['000000', 'FFFFFF']},
})

# ==================== 指数计算公式常量 ====================

# FVC 的 NDVI 端元定义在 indices.py，这里只做转发以保持既有
# `from constants import NDVI_MIN` 的写法可用。
# （NDVI_MIN / NDVI_MAX 已在文件顶部导入）

# Landsat WET 系数（按传感器代际：TM 用 Crist 1985 反射率系数，
# ETM+ 用 Huang 2002，OLI 用 Baig 2014，OLI-2 与 OLI 同）
LANDSAT_WET_COEFFICIENTS = {
    # Crist 1985 的 Red 系数是 0.3102，此前 0.3012 是数字换位笔误
    'L4': [0.0315, 0.2021, 0.3102, 0.1594, -0.6806, -0.6109],
    'L5': [0.0315, 0.2021, 0.3102, 0.1594, -0.6806, -0.6109],
    'L7': [0.2626, 0.2141, 0.0926, 0.0656, -0.7629, -0.5388],
    'L8': [0.1511, 0.1973, 0.3283, 0.3407, -0.7117, -0.4559],
    'L9': [0.1511, 0.1973, 0.3283, 0.3407, -0.7117, -0.4559]
}

# Sentinel-2 WET 缨帽变换项（波段 → 系数）。
# 用 dict 定义而不是裸列表，波段与系数就不可能错位。
SENTINEL2_WET_TERMS = (
    ('Aerosol', 0.0649),
    ('Blue', 0.1363),
    ('Green', 0.2802),
    ('Red', 0.3072),
    ('RedEdge1', 0.5288),
    ('RedEdge2', 0.1379),
    ('RedEdge3', -0.0001),
    ('NIR', -0.0807),
    ('WaterVapor', -0.0302),
    ('SWIR1', -0.4064),
    ('SWIR2', -0.5602),
    ('NIR2', -0.1389),
)

# 由 TERMS 派生，保证顺序一一对应
WET_SENTINEL2_BANDS = [band for band, _ in SENTINEL2_WET_TERMS]
SENTINEL2_WET_COEFFICIENTS = [coeff for _, coeff in SENTINEL2_WET_TERMS]

# Landsat 热红外常数（用于 LST_RTE）
LANDSAT_THERMAL_CONSTANTS = {
    'L4': {'K1': 671.62, 'K2': 1284.30},
    'L5': {'K1': 607.76, 'K2': 1260.56},
    'L7': {'K1': 666.09, 'K2': 1282.71},
    'L8': {'K1': 774.8853, 'K2': 1321.0789},
    'L9': {'K1': 799.0284, 'K2': 1329.2405}
}

# Sentinel-1 配置
SENTINEL1_COLLECTION = 'COPERNICUS/S1_GRD'

# S1_GRD 已为 dB 值，无需任何缩放（分辨率见 Config.SCALE_MAPPING['Sentinel-1']）

# 斑点滤波默认参数
SENTINEL1_SPECKLE_RADIUS = 30  # meters (与参考脚本一致)

