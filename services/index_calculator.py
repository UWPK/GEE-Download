"""
遥感指数计算器引擎

支持预定义指数和自定义公式计算（光学数据源）
SAR 指数暂不支持，后续扩展
"""

import ast

import ee

from constants import DATA_SOURCE_PRODUCED_BANDS
from indices import preset_library

# ==================== 预定义指数库（光学） ====================

# 预定义指数库 —— 由 indices.INDEX_REGISTRY 派生，不再手写第二份。
# 只包含"能用一行公式表达"的指数；LST/WET/NDBSI 这类需要 QA 位运算、
# 传感器常数或缨帽变换的，不作为自定义公式的预设。
PREDEFINED_INDICES = preset_library()


def _normalize_formula(text):
    """去掉全部空白后比较公式，避免"多打一个空格"就被当成改过了。"""
    return ''.join((text or '').split())

# 允许在自定义公式里出现的波段名（白名单）。
# 由各数据源实际产出的标准波段派生，排除 QA / 大气校正辅助波段
# —— 那些是掩膜与反演用的中间量，不该出现在用户公式里。
_NON_SPECTRAL_BANDS = {'QA_PIXEL', 'ATRAN', 'URAD', 'DRAD', 'TRAD', 'cs_cdf', 'Fmask'}
SAFE_BAND_NAMES = {
    band
    for bands in DATA_SOURCE_PRODUCED_BANDS.values()
    for band in bands
    if band not in _NON_SPECTRAL_BANDS
}

# 允许的数学函数（GEE image.expression 支持的同名函数）
SAFE_FUNCTIONS = {'abs', 'sqrt', 'log', 'log10', 'exp', 'pow', 'min', 'max'}

# 公式长度上限
MAX_FORMULA_LENGTH = 500

# AST 白名单：只允许算术表达式 + 白名单函数调用
_ALLOWED_NODES = (
    ast.Expression, ast.BinOp, ast.UnaryOp, ast.Call, ast.Name, ast.Load,
    ast.Constant, ast.Add, ast.Sub, ast.Mult, ast.Div, ast.Mod,
    ast.USub, ast.UAdd,
)

# ** 会让 9**9**9 这类输入把线程算死，直接禁掉（需要幂运算请用 pow()）
_FORBIDDEN_NODES = (ast.Pow,)

# 配色方案预设
PALETTE_PRESETS = {
    'green': ['FFFFFF', 'CE7E45', '74A001', '004C00'],
    'water': ['FF0000', 'FFFF00', '00FFFF', '0000FF'],
    'thermal': ['040274', '040281', '0502ce', '30c8e2', '3be285', 'fff705', 'ff8b13', '911003'],
    'spectral': ['9400D3', '4B0082', '0000FF', '00FF00', 'FFFF00', 'FF7F00', 'FF0000'],
}


class IndexCalculator:
    """遥感指数计算器"""

    def get_index_library(self):
        """获取预定义指数库（仅光学）"""
        return PREDEFINED_INDICES

    def validate_expression(self, formula):
        """
        验证自定义公式安全性。

        用 `ast` 做白名单校验，而不是"字符串替换波段名 + eval"。原实现有三个
        独立缺陷，全部由这个改动一次修掉：

        1. `SAFE_FUNCTIONS` 允许 log10/exp/pow/min/max，但 eval 的命名空间里
           只塞了 {abs, sqrt→abs, log→abs} —— 用到这些函数的合法公式一律被拒。
           连库里自带的预设（当时的 RVI 是 `NIR / max(Red, 0.001)`）
           自己都通不过验证。
        2. `for band in SAFE_BAND_NAMES: formula.replace(band, '1.0')` 里
           SAFE_BAND_NAMES 是 **set**，迭代顺序随 PYTHONHASHSEED 变化：
           若 'Red' 先被替换，'RedEdge1' 就变成 '1.0Edge1' → 语法错误误拒；
           若 'NIR' 先被替换，'NIR2' 就变成 '1.02' → 静默通过但语义已错。
           同一个公式重启一次服务结果就可能不同。
        3. 不含任何标识符的公式（如 `9**9**9`）能绕过白名单直接进 eval
           （"未使用波段"的检查在 eval **之后**）—— 巨数幂运算会挂死线程。

        Returns:
            (bool, str | list): (是否合法, 错误信息 或 使用到的波段列表)
        """
        if not formula or not formula.strip():
            return False, "公式不能为空"

        formula = formula.strip()
        if len(formula) > MAX_FORMULA_LENGTH:
            return False, f"公式过长（上限 {MAX_FORMULA_LENGTH} 字符）"

        try:
            tree = ast.parse(formula, mode='eval')
        except SyntaxError as exc:
            return False, f"公式语法错误: {exc.msg}"

        used_bands = []
        for node in ast.walk(tree):
            if isinstance(node, _FORBIDDEN_NODES):
                return False, "不支持幂运算符 **（可能导致计算挂起），请改用 pow()"
            if not isinstance(node, _ALLOWED_NODES):
                return False, f"不支持的语法: {type(node).__name__}"
            if isinstance(node, ast.Name):
                if node.id in SAFE_BAND_NAMES:
                    if node.id not in used_bands:
                        used_bands.append(node.id)
                elif node.id not in SAFE_FUNCTIONS:
                    return False, (
                        f"未知标识符: '{node.id}'"
                        f"（可用波段: {', '.join(sorted(SAFE_BAND_NAMES))}；"
                        f"可用函数: {', '.join(sorted(SAFE_FUNCTIONS))}）"
                    )
            if isinstance(node, ast.Call):
                func_name = getattr(node.func, 'id', None)
                if func_name not in SAFE_FUNCTIONS:
                    return False, f"不支持的函数调用: {func_name or type(node.func).__name__}"
            if isinstance(node, ast.Constant) and not isinstance(node.value, (int, float)):
                return False, "公式中只允许数值常量"

        if not used_bands:
            return False, "公式中未使用任何波段"

        return True, used_bands

    def compute_index(self, image, formula, index_name='CustomIndex',
                      roi=None, scale=10, available_bands=None):
        """
        计算指数并添加为新波段

        Args:
            image: ee.Image（已包含标准化波段名的影像）
            formula: 公式字符串，如 "(NIR - Red) / (NIR + Red)"
            index_name: 输出波段名
            roi: 保留形参以兼容既有调用
            scale: 保留形参以兼容既有调用
            available_bands: 影像实际含有的波段。传入可省掉一次 getInfo() 往返；
                不传则现场查询一次（注意：**不要**在 .map() 里调用本方法）

        Returns:
            ee.Image: 添加了指数波段的影像
        """
        valid, result = self.validate_expression(formula)
        if not valid:
            raise ValueError(result)
        used_bands = result

        if available_bands is None:
            available_bands = image.bandNames().getInfo()
        available = set(available_bands or [])

        # 提前校验公式用到的波段都在影像里，否则 image.expression 只会抛出
        # 一句难以理解的 EE 错误
        missing = [band for band in used_bands if band not in available]
        if missing:
            raise ValueError(
                f"当前影像缺少公式所需波段: {', '.join(missing)}"
                f"（影像可用波段: {', '.join(sorted(available))}）"
            )

        band_map = {band: image.select(band) for band in used_bands}
        index_image = image.expression(formula, band_map).rename(index_name)
        index_image = self._apply_registered_valid_range(index_image, index_name, formula)
        return image.addBands(index_image)

    @staticmethod
    def _apply_registered_valid_range(index_image, index_name, formula):
        """预设指数原样使用时，套用注册表声明的物理有效区间。

        只有**公式没被改过**才套 —— 用户把 RVI 的公式改成别的东西以后，
        再拿 RVI 的 0~30 去掩它就说不通了。自定义公式不掩，
        因为项目无从知道它的物理量程。
        """
        meta = PREDEFINED_INDICES.get(index_name)
        if not meta or not meta.get('valid_range'):
            return index_image
        if _normalize_formula(formula) != _normalize_formula(meta['formula']):
            return index_image
        lo, hi = meta['valid_range']
        return index_image.updateMask(index_image.gte(lo).And(index_image.lte(hi)))

    def get_visualization_params(self, index_name=None, palette_key='green',
                                 vis_min=None, vis_max=None):
        """
        获取可视化参数

        Args:
            index_name: 预定义指数名（如果指定，使用其默认参数）
            palette_key: 配色方案键名
            vis_min: 自定义最小值
            vis_max: 自定义最大值

        Returns:
            dict: GEE 可视化参数
        """
        palette = PALETTE_PRESETS.get(palette_key, PALETTE_PRESETS['green'])

        if index_name and index_name in PREDEFINED_INDICES:
            info = PREDEFINED_INDICES[index_name]
            return {
                'min': vis_min if vis_min is not None else info['range'][0],
                'max': vis_max if vis_max is not None else info['range'][1],
                'palette': palette
            }

        return {
            'min': vis_min if vis_min is not None else -1,
            'max': vis_max if vis_max is not None else 1,
            'palette': palette
        }
