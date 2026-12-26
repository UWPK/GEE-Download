"""
遥感指数注册表 —— 全项目关于"指数"的**唯一真相源**。

背景
----
重构前，同一份指数定义散落在五个地方：

1. `processors/base.py` 的 calculate_* 方法（时序/下载链路实际使用）
2. `gee_processor.calculate_indices` 里的第二套平行实现
3. `services/index_calculator.PREDEFINED_INDICES`（指数计算器 Tab 用）
4. 前端 `ui-controller.js` 的 `presetFormulas` 与量程表
5. `index.html` 里硬编码的配色下拉

结果是：同一个指数在预览与下载中数值不同，加一个新指数要改五处，
而且这几份定义早已互相漂移（例如 RVI 的除零保护只有一处有）。

现在的结构
----------
本文件的 `INDEX_REGISTRY` 是唯一定义处，其余全部**派生**：

* `constants.INDEX_REQUIRED_BANDS`  ← required_bands
* `constants.VIS_PARAMS`            ← vis_min / vis_max / palette
* `SatelliteProcessor.calculate_all_indices` 的分派表 ← formula 或 method
* `/api/index_calc/library` 的响应   ← 整张表
* 前端预设下拉与量程                 ← 上述接口

新增一个指数只需在本文件加一条记录。

method 与 formula 的分工
------------------------
* `method` 指向 `SatelliteProcessor` 上的方法，是**实际计算路径**（优先）。
  需要 QA 位运算、传感器常数或缨帽变换的指数只能走 method。
* `formula` 是等价表达式，用于"指数计算器"的预设与 UI 展示。
* **能用一行公式说清楚的指数就别再写 method** —— 直接走公式，
  两条链路天然同源，不会漂移。RVI 曾是反例，现已统一到公式。

valid_range：物理有效区间
-------------------------
比值型指数在分母趋零时会产出天文数字。这类像元不是"测到了很大的值"，
而是**根本没测到**（红光低于传感器噪声底，或大气校正出了负值）。
处理方式是 `updateMask` 掩成 NoData —— 既不参与统计，也不会毁掉
GeoTIFF 的显示拉伸，在 QGIS/ArcGIS 里自动被忽略。

**绝不用"置 0"或"钳到上限"**：那是往数据里注入一个看起来合法、
实际是假的数值。RVI=0 会被读成"完全无植被"，而真相是这里没有有效观测。

判定"某指数在某数据源下能否计算"一律走客户端（见
`SatelliteProcessor.supported_indices`），绝不用 `ee.Algorithms.If` ——
它的两个分支都会被服务端求值，保护不住缺失波段。
"""

# ==================== FVC 的 NDVI 端元 ====================
# 固定阈值口径：预览与下载共用同一组常量，保证地图上看到的数值与下载的
# GeoTIFF 一致，且时序各时相之间可比。
NDVI_MIN = 0.05
NDVI_MAX = 0.86

# ==================== 比值型指数的物理有效上限 ====================
# 这里没有 MIN_DENOMINATOR 了。旧代码用它做"除零保护"：把接近 0 的分母
# 顶成 0.001 再相除。那个 0.001 是编出来的数，除出来的结果也是编的。
# 现在的做法是让公式老老实实除，再把物理上不成立的结果掩成 NoData。
# RVI = NIR / Red。ArcGIS Pro 的 SR 文档给的区间是 0 ~ 约 30，
# 健康植被落在 2 ~ 8；本项目的显示量程 0~8 正对应后者。
# 超过 30 的像元在物理上不成立（意味着红光反射率低于噪声底），
# 一律掩成 NoData，而不是钳到 30 —— 钳会造出一条假的"30 的平台"。
RVI_MAX = 30


def _index(
    name,
    description,
    required_bands,
    vis_min,
    vis_max,
    palette,
    formula=None,
    method=None,
    category='other',
    user_selectable=True,
    exposed_as_preset=True,
    formula_exact=True,
    note=None,
    valid_range=None,
):
    """
    构造一条注册项。

    `method` 与 `formula` 的分工（重要）：

    * `method` 指向 `SatelliteProcessor` 上的方法，是**实际计算路径**。
      只要登记了 method 就一定用它。
    * `formula` 是**等价表达式**，用途有两个：给"指数计算器"当预设、
      以及在 UI 上向用户展示这个指数是怎么算的。

    两者都给时，计算走 method。因此**只在公式确实表达不了的时候才写 method**
    （需要 QA 位运算、传感器常数、缨帽变换系数的那几个）。能写成一行公式的
    就别写 method —— 时序链路与计算器走同一条求值路径，数值不可能漂移。

    `valid_range=(lo, hi)`：输出的物理有效区间。落在区间外的像元会被
    `updateMask` 掩成 NoData。用于比值型指数（分母趋零时会产出天文数字）。
    掩膜而非钳位 —— 钳位会在数据里造出一条假的平台值。
    """
    if not formula and not method:
        raise ValueError(f'指数 {name} 至少要指定 formula 或 method 之一')
    if valid_range is not None:
        lo, hi = valid_range
        if lo >= hi:
            raise ValueError(f'指数 {name} 的 valid_range 上下界颠倒: {valid_range}')
    return {
        'name': name,
        'description': description,
        'required_bands': list(required_bands),
        'range': [vis_min, vis_max],
        'palette': list(palette),
        'formula': formula,
        'method': method,
        'category': category,
        # user_selectable: 是否出现在"时序分析"的指数复选框里
        'user_selectable': user_selectable,
        # exposed_as_preset: 是否出现在"指数计算器"的预设下拉里
        # （需要 QA/热常数的复杂指数无法用一行公式表达，不作为预设）
        'exposed_as_preset': exposed_as_preset,
        # formula_exact: formula 是否与 method 严格等价
        'formula_exact': formula_exact,
        'note': note,
        # valid_range: 输出的物理有效区间，区间外掩成 NoData（None 表示不限制）
        'valid_range': list(valid_range) if valid_range is not None else None,
    }


# 常用配色
PALETTE_VEGETATION = ['FFFFFF', 'CE7E45', '74A001', '004C00']
PALETTE_WATER = ['FF0000', 'FFFF00', '00FFFF', '0000FF']
PALETTE_BUILTUP = ['00FF00', 'FFFF00', 'FF0000']
PALETTE_THERMAL = ['040274', '0502ce', '30c8e2', '3be285', 'fff705', 'ff8b13', '911003']
PALETTE_WET = ['8c510a', 'd8b365', 'f6e8c3', 'c7eae5', '5ab4ac', '01665e']
PALETTE_SAR = ['000000', '808080', 'FFFFFF']
PALETTE_DIVERGING = ['0000FF', 'FFFFFF', 'FF0000']

# 光学六波段（Landsat 口径），多处复用
_OPTICAL6 = ['Blue', 'Green', 'Red', 'NIR', 'SWIR1', 'SWIR2']

# LST_RTE 需要的全部波段：热红外 + 大气校正辅助 + QA + 反演发射率用的红光/近红外
_LST_RTE_BANDS = ['TIR', 'ATRAN', 'URAD', 'DRAD', 'TRAD', 'QA_PIXEL', 'Red', 'NIR']


INDEX_REGISTRY = {
    # ---------------- 植被 ----------------
    'NDVI': _index(
        'NDVI', '归一化植被指数',
        ['NIR', 'Red'], -0.2, 0.9, PALETTE_VEGETATION,
        formula='(NIR - Red) / (NIR + Red)',
        method='calculate_ndvi', category='vegetation',
    ),
    'EVI': _index(
        'EVI', '增强植被指数',
        ['NIR', 'Red', 'Blue'], -1, 1, PALETTE_VEGETATION,
        formula='2.5 * (NIR - Red) / (NIR + 6 * Red - 7.5 * Blue + 1)',
        category='vegetation',
        # EVI 此前只存在于指数计算器，时序链路没有它 —— 保持现状，
        # 仅作为预设公式提供，避免悄悄改变时序产品的波段构成
        user_selectable=False,
    ),
    'SAVI': _index(
        'SAVI', '土壤调节植被指数',
        ['NIR', 'Red'], -1, 1, PALETTE_VEGETATION,
        formula='((NIR - Red) / (NIR + Red + 0.5)) * 1.5',
        category='vegetation', user_selectable=False,
    ),
    'RVI': _index(
        'RVI', '比值植被指数',
        ['NIR', 'Red'], 0, 8, PALETTE_VEGETATION,
        # 文献口径就是裸的 NIR/Red（Jordan 1969，又名 Simple Ratio）。
        # 不在公式里做除零保护 —— 保护值本身就是编出来的数。
        # 分母趋零的像元交给 valid_range 掩成 NoData。
        formula='NIR / Red',
        category='vegetation',
        # 0 ~ 30：ArcGIS Pro SR 文档的口径，健康植被 2~8（即显示量程）。
        # 下界 0 顺带掩掉大气校正产生的负反射率。
        valid_range=(0, RVI_MAX),
    ),
    'DVI': _index(
        'DVI', '差值植被指数',
        ['NIR', 'Red'], -0.5, 0.8, PALETTE_VEGETATION,
        formula='NIR - Red',
        method='calculate_dvi', category='vegetation',
    ),
    'FVC': _index(
        'FVC', '植被覆盖度',
        ['NIR', 'Red'], 0, 1, PALETTE_VEGETATION,
        # 依赖 NDVI 端元常量，用 method 以便复用已算好的 NDVI
        method='calculate_fvc', category='vegetation',
        exposed_as_preset=False,
    ),

    # ---------------- 水体 ----------------
    'NDWI': _index(
        'NDWI', '归一化水体指数',
        ['Green', 'NIR'], -0.5, 0.5, PALETTE_WATER,
        formula='(Green - NIR) / (Green + NIR)',
        method='calculate_ndwi', category='water',
    ),
    'MNDWI': _index(
        'MNDWI', '改进归一化水体指数',
        ['Green', 'SWIR1'], -0.8, 0.8, PALETTE_WATER,
        formula='(Green - SWIR1) / (Green + SWIR1)',
        method='calculate_mndwi', category='water',
    ),

    # ---------------- 建筑 / 裸土 ----------------
    'NDBI': _index(
        'NDBI', '归一化建筑指数',
        ['SWIR1', 'NIR'], -0.5, 0.5, PALETTE_BUILTUP,
        formula='(SWIR1 - NIR) / (SWIR1 + NIR)',
        method='calculate_ndbi', category='builtup',
    ),
    'BSI': _index(
        'BSI', '裸土指数',
        ['SWIR1', 'Red', 'NIR', 'Blue'], -1, 1, PALETTE_BUILTUP,
        formula='((SWIR1 + Red) - (NIR + Blue)) / ((SWIR1 + Red) + (NIR + Blue))',
        category='builtup', user_selectable=False,
    ),
    'NDBSI': _index(
        'NDBSI', '归一化建筑与裸土指数（干度）',
        ['SWIR1', 'NIR', 'Red', 'Blue', 'Green'], -1, 1,
        ['011301', '056201', '529400', '99B718', 'FCD163', 'CE7E45', 'FFFFFF'],
        # SI 与 IBI 两项合成，公式过长且需要两级归一化，只用 method
        method='calculate_ndbsi', category='builtup',
        exposed_as_preset=False,
    ),
    'NDSLI': _index(
        'NDSLI', '归一化差值雪冰指数',
        ['Red', 'SWIR1'], -0.5, 0.5, ['00FF00', 'FFFF00', '8B4513'],
        formula='(Red - SWIR1) / (Red + SWIR1)',
        method='calculate_ndsli', category='builtup',
    ),

    # ---------------- 湿度 ----------------
    'WET': _index(
        'WET', '湿度分量（缨帽变换）',
        _OPTICAL6, -1, 1, PALETTE_WET,
        # 系数按传感器不同，且 Sentinel-2 走 12 波段变体 —— 必须用 method
        method='calculate_wet', category='moisture',
        exposed_as_preset=False,
    ),

    # ---------------- 地表温度 ----------------
    'LST': _index(
        'LST', '地表温度（亮温，摄氏度）',
        ['TIR'], -20, 45, PALETTE_THERMAL,
        method='calculate_lst', category='thermal',
        exposed_as_preset=False,
    ),
    'LST_RTE': _index(
        'LST_RTE', '地表温度（辐射传输方程反演，摄氏度）',
        _LST_RTE_BANDS, -20, 40, PALETTE_THERMAL,
        method='calculate_lst_rte', category='thermal',
        exposed_as_preset=False,
    ),

    # ---------------- SAR ----------------
    # S1_GRD 的 VV/VH 已是 dB 值（典型 VV≈-8、VH≈-15）。valid_range 是
    # 物理有效区间，异常像元（轨道边缘噪声、强散射，实测 VV-VH 可到 32.8dB、
    # VV+VH 可到 36.3dB）必须掩成 NoData —— 否则 Int16 定标时峰值×系数
    # 超过 32767 被 toInt16 截成假平台，GeoTIFF 数值异常。
    'VV_VH_Ratio': _index(
        'VV_VH_Ratio', 'VV/VH 极化比（dB 域差值）',
        ['VV', 'VH'], 0, 15, PALETTE_THERMAL,
        method='calculate_vv_vh_ratio', category='sar',
        exposed_as_preset=False,
        valid_range=(0, 20),
    ),
    'SDWI': _index(
        'SDWI', '双极化水体指数',
        ['VV', 'VH'], -40, -10, PALETTE_WATER,
        method='calculate_sdwi', category='sar',
        exposed_as_preset=False,
        valid_range=(-50, 0),
    ),
    'NRPB': _index(
        'NRPB', '归一化雷达极化比',
        ['VV', 'VH'], -1, 1, PALETTE_DIVERGING,
        method='calculate_nrpb', category='sar',
        exposed_as_preset=False,
        valid_range=(-1, 1),
    ),
}


# ==================== 派生视图 ====================
# 下面这些全部由 INDEX_REGISTRY 生成，不要手写第二份。

def required_bands_map():
    """指数名 -> 所需波段列表（供客户端能力判定）"""
    return {name: list(meta['required_bands']) for name, meta in INDEX_REGISTRY.items()}


def vis_params_map():
    """指数名 -> GEE 可视化参数"""
    return {
        name: {'min': meta['range'][0], 'max': meta['range'][1], 'palette': list(meta['palette'])}
        for name, meta in INDEX_REGISTRY.items()
    }


def formula_map():
    """指数名 -> 等价公式字符串（有登记公式的指数）。

    注意：这是**展示/预设**用的表达式，不代表实际计算路径。
    实际计算见 computation_map()。
    """
    return {name: meta['formula'] for name, meta in INDEX_REGISTRY.items() if meta['formula']}


def method_map():
    """指数名 -> SatelliteProcessor 方法名（登记了 method 的指数）"""
    return {name: meta['method'] for name, meta in INDEX_REGISTRY.items() if meta['method']}


def computation_map():
    """指数名 -> ('method', 方法名) 或 ('formula', 公式)。

    method 优先 —— 保证重构不会改变既有产品数值。
    """
    result = {}
    for name, meta in INDEX_REGISTRY.items():
        if meta['method']:
            result[name] = ('method', meta['method'])
        else:
            result[name] = ('formula', meta['formula'])
    return result


def user_selectable_indices():
    """出现在"时序分析"指数复选框里的指数（保持注册表声明顺序）"""
    return [name for name, meta in INDEX_REGISTRY.items() if meta['user_selectable']]


def preset_library():
    """指数计算器的预设库（`/api/index_calc/library` 的响应体）"""
    return {
        name: {
            'formula': meta['formula'],
            'bands': list(meta['required_bands']),
            'range': list(meta['range']),
            'palette': list(meta['palette']),
            'description': meta['description'],
            'category': meta['category'],
            'formula_exact': meta['formula_exact'],
            'note': meta['note'],
            'valid_range': list(meta['valid_range']) if meta['valid_range'] else None,
        }
        for name, meta in INDEX_REGISTRY.items()
        if meta['exposed_as_preset'] and meta['formula']
    }


# ==================== Int16 定标系数 ====================
# Int16 能表示 -32768 ~ 32767。曾经的实现对**所有**指数一律 ×10000，
# 于是任何绝对值超过 3.2767 的指数会被 toInt16 截到边界，在 GeoTIFF 里
# 变成一整片 3.2767 的假平台 —— RVI(0~30)、LST/LST_RTE(摄氏度)、SDWI、
# VV_VH_Ratio 全中招，而且不报任何错。
#
# 现在按指数自己的量程挑：取 10 的幂，保证 峰值×系数 ≤ 32000（留 767 余量）。
INT16_HEADROOM = 32000

# 显示量程不是数据的硬边界（NDVI 显示 -0.2~0.9，实际可到 ±1），
# 所以没有 valid_range 时给显示量程留 2 倍余量再选系数。
_RANGE_SAFETY = 2


def int16_scale_for(name):
    """某个已登记指数用 Int16 落盘时该乘的系数；无法安全定标时返回 None。

    放在注册表这一层是为了让**前端提示、文件名、GeoTIFF 元数据**三处
    用的是同一个数 —— 界面上写着"NDVI ×10000"，文件名就是 `_x10000`，
    元数据里的 scale 就是 1/10000，不存在两处各算一遍然后对不上的可能。
    """
    meta = INDEX_REGISTRY.get(name)
    if not meta:
        return None
    span = meta['valid_range']
    if span:
        peak = max(abs(span[0]), abs(span[1]))
    else:
        span = meta['range']
        peak = max(abs(span[0]), abs(span[1]), 1.0) * _RANGE_SAFETY
    if peak <= 0:
        return None
    scale = 10000
    while scale > 1 and peak * scale > INT16_HEADROOM:
        scale //= 10
    return scale if peak * scale <= INT16_HEADROOM else None


def int16_scale_map():
    """指数名 -> Int16 定标系数。给前端显示"×多少"用。"""
    return {name: int16_scale_for(name) for name in INDEX_REGISTRY}


def valid_range_map():
    """指数名 -> [lo, hi]，只含声明了物理有效区间的指数。

    区间外的像元由 `SatelliteProcessor.calculate_by_formula` 掩成 NoData。
    """
    return {
        name: list(meta['valid_range'])
        for name, meta in INDEX_REGISTRY.items()
        if meta['valid_range']
    }


def all_index_names():
    """全部已登记的指数名（注册表声明顺序）"""
    return list(INDEX_REGISTRY.keys())


def get_index(name):
    return INDEX_REGISTRY.get(name)
