from datetime import date, timedelta
import math

from gee_tool.catalog import BAP_DEFAULTS, BAP_OUTPUTS, BAP_SOURCES

from config import Config
from processors.base import SatelliteProcessor
from utils.exceptions import GEEProcessError, ValidationError

# 分块行列数的合理范围
TILE_MIN = 1
TILE_MAX = 10
# 导出/预览 scale 与 zonal_stats 同口径
SCALE_MIN = 10
SCALE_MAX = 10000


def parse_bool(value, default=False):
    """JSON/表单里的 true/false，含字符串 `"false"`。"""
    if value is None:
        return bool(default)
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    text = str(value).strip().lower()
    if text in ('true', '1', 'yes', 'on'):
        return True
    if text in ('false', '0', 'no', 'off', ''):
        return False
    return bool(default)


def parse_clamped_int(value, default, minimum=None, maximum=None, name='参数'):
    """路由层 int：缺失/空串用默认值，转不动抛 ValidationError，再按范围钳制。"""
    if value is None or value == '':
        parsed = default
    else:
        try:
            parsed = int(value)
        except (TypeError, ValueError, OverflowError) as extra:
            raise ValidationError(f'{name}必须是数字') from extra
    if minimum is not None:
        parsed = max(minimum, parsed)
    if maximum is not None:
        parsed = min(maximum, parsed)
    return parsed


def _as_int(data, key, default):
    """裸 int() 会把前端传来的空串/非数字直接抛成 ValueError -> HTTP 500，
    用户只看到「服务器内部错误」。与 modis_params_service._as_int 口径一致：
    缺失/None 用默认值，转不动就抛带参数名的 ValidationError。"""
    raw = data.get(key)
    if raw is None:
        return default
    try:
        return int(raw)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValidationError(f'参数 {key} 必须是数字') from exc


def _as_float(data, key, default):
    raw = data.get(key)
    if raw is None:
        return default
    try:
        return float(raw)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValidationError(f'参数 {key} 必须是数字') from exc


def parse_bap(data):
    if data.get('data_source', 'Landsat原始数据') not in BAP_SOURCES:
        raise ValidationError('BAP 仅支持 Landsat 原始数据和 Sentinel-2')
    raw = data.get('bap', {})
    if not isinstance(raw, dict) or raw.keys() - BAP_DEFAULTS.keys():
        raise ValidationError('bap 须为包含已知参数的对象')
    options = {**BAP_DEFAULTS, **raw}
    target = options['target_date']
    if not isinstance(target, str):
        raise ValidationError('BAP 目标日期必须是字符串')
    if target:
        value = '2000-' + target if len(target) == 5 else target
        try:
            if date.fromisoformat(value).isoformat() != value:
                raise ValueError
        except ValueError as exc:
            raise ValidationError('BAP 目标日期请使用 MM-DD 或 YYYY-MM-DD') from exc
    weights = []
    for key in BAP_DEFAULTS:
        if not key.endswith('_weight') and key != 'cloud_distance_m':
            continue
        if isinstance(options[key], bool) or options[key] is None:
            raise ValidationError(f'BAP {key} 必须是数字')
        value = _as_float(options, key, 0)
        if not math.isfinite(value) or value < 0:
            raise ValidationError(f'BAP {key} 必须为非负有限数')
        options[key] = value
        if key.endswith('_weight'):
            weights.append(value)
    if not 0 < sum(weights) < math.inf:
        raise ValidationError('BAP 权重总和应为有限正数')
    if not 1 <= options['cloud_distance_m'] <= 10000:
        raise ValidationError('BAP 云距离阈值应为 1–10000 米')
    outputs = options['outputs']
    if not isinstance(outputs, list) or any(item not in BAP_OUTPUTS for item in outputs):
        raise ValidationError('BAP 辅助波段应为 bap_date、bap_score、bap_sensor 的数组')
    options['outputs'] = list(dict.fromkeys(outputs))
    return options


def parse_analysis_params(data):
    if data.get('time_mode') == 'date_range':
        start_date = data.get('start_date')
        end_date = data.get('end_date')
        if not start_date or not end_date:
            raise ValidationError('精细日期模式需要提供起止日期')
        try:
            start = date.fromisoformat(start_date)
            end = date.fromisoformat(end_date)
            if start.isoformat() != start_date or end.isoformat() != end_date:
                raise ValueError('日期格式必须为 YYYY-MM-DD')
        except (TypeError, ValueError) as exc:
            raise ValidationError('精细日期模式需要有效的起止日期（YYYY-MM-DD）') from exc
        if start > end:
            raise ValidationError('起始日期不能晚于结束日期')
        data = {**data, 'start_year': start.year, 'end_year': end.year,
                'start_month': start.month, 'end_month': end.month}

    qa_mask = {
        "dilated_cloud": parse_bool(data.get("qa_dilated_cloud"), True),
        "cirrus": parse_bool(data.get("qa_cirrus"), True),
        "cloud": parse_bool(data.get("qa_cloud"), True),
        "cloud_shadow": parse_bool(data.get("qa_cloud_shadow"), True),
        "snow": parse_bool(data.get("qa_snow"), False),
    }
    hls_fmask = {
        "cloud": parse_bool(data.get("hls_cloud"), True),
        "adjacent": parse_bool(data.get("hls_adjacent"), True),
        "cloud_shadow": parse_bool(data.get("hls_cloud_shadow"), True),
        "snow": parse_bool(data.get("hls_snow"), True),
        "water": parse_bool(data.get("hls_water"), False),
    }

    return {
        "start_year": _as_int(data, "start_year", 2023),
        "end_year": _as_int(data, "end_year", 2023),
        "year_step": _as_int(data, "year_step", 1),
        "start_month": _as_int(data, "start_month", 5),
        "end_month": _as_int(data, "end_month", 9),
        "data_source": data.get("data_source", "Landsat原始数据"),
        "composite_method": data.get("composite_method", "Median"),
        **({'bap': parse_bap(data)} if data.get('composite_method') == 'BAP' else {}),
        "time_granularity": data.get("time_granularity", "按年度"),
        "is_continuous": parse_bool(data.get("is_continuous"), False),
        "indices": data.get("indices", []),
        "landsat_missions": data.get("landsat_missions", ["L9", "L8"]),
        "max_cloud": _as_int(data, "max_cloud", 100),
        "qa_mask": qa_mask,
        "hls_fmask": hls_fmask,
        "s2_cloud_threshold": _as_float(data, "s2_cloud_threshold", 0.80),
        "time_mode": data.get("time_mode", "year_month"),
        "start_date": data.get("start_date"),
        "end_date": data.get("end_date"),
        # Sentinel-1 参数
        "s1_instrument_mode": data.get("s1_instrument_mode", "IW"),
        "s1_orbit_pass": data.get("s1_orbit_pass"),  # None = 不过滤
        "s1_polarization": data.get("s1_polarization", "DV"),
        "s1_speckle_radius": _as_int(data, "s1_speckle_radius", 30),
    }


def validate_analysis_params(params):
    data_source = params.get("data_source")
    year_max = Config.get_year_max(data_source)

    if not (Config.YEAR_MIN <= params["start_year"] <= year_max):
        raise ValidationError(f"{data_source} 起始年份必须在 {Config.YEAR_MIN}-{year_max} 之间")
    if not (Config.YEAR_MIN <= params["end_year"] <= year_max):
        raise ValidationError(f"{data_source} 结束年份必须在 {Config.YEAR_MIN}-{year_max} 之间")
    if params.get("time_mode") != "date_range":
        if params["start_year"] > params["end_year"]:
            raise ValidationError("起始年份不能大于结束年份")
        if params["year_step"] < 1:
            raise ValidationError("年份间隔必须大于等于 1")
        if not (Config.MONTH_MIN <= params["start_month"] <= Config.MONTH_MAX):
            raise ValidationError(f"起始月份必须在 {Config.MONTH_MIN}-{Config.MONTH_MAX} 之间")
        if not (Config.MONTH_MIN <= params["end_month"] <= Config.MONTH_MAX):
            raise ValidationError(f"结束月份必须在 {Config.MONTH_MIN}-{Config.MONTH_MAX} 之间")

    if params["data_source"] not in Config.SUPPORTED_DATA_SOURCES:
        raise ValidationError(f"不支持的数据源: {params['data_source']}")
    if params["composite_method"] not in Config.SUPPORTED_COMPOSITE_METHODS:
        raise ValidationError(f"不支持的合成方法: {params['composite_method']}")
    if params["time_granularity"] not in Config.SUPPORTED_TIME_GRANULARITIES:
        raise ValidationError(f"不支持的时间粒度: {params['time_granularity']}")

    if not 0 <= params["max_cloud"] <= 100:
        raise ValidationError("云量筛选范围必须在 0-100 之间")
    if not 0 <= params["s2_cloud_threshold"] <= 1:
        raise ValidationError("Sentinel-2 云阈值必须在 0-1 之间")

    data_source = params["data_source"]
    selected_indices = params.get("indices", []) or []
    # 指数可用性统一用客户端能力表判定（constants.INDEX_REQUIRED_BANDS +
    # DATA_SOURCE_PRODUCED_BANDS），不再逐条手写 if。这样加数据源/加指数
    # 只需改常量表一处，也保证与实际计算路径的判定完全一致。
    available_bands = SatelliteProcessor.produced_bands(
        data_source, polarization=params.get("s1_polarization")
    )
    unsupported = SatelliteProcessor.unsupported_indices(
        selected_indices, available_bands, data_source
    )
    if unsupported:
        raise ValidationError(
            f"数据源 {data_source} 不支持以下指数: {', '.join(unsupported)}"
        )

    if data_source == "Sentinel-1":
        if params.get("s1_speckle_radius", 30) < 1:
            raise ValidationError("斑点滤波半径必须大于 0")


def parse_tiling(data, rows_key="tile_rows", cols_key="tile_cols", default=2):
    """
    解析并校验分块行列数。

    前端的 tile_rows / tile_cols 是裸 <input type="number">，没有 min/max：
    填 0 会让分块循环异常，填 999 会产生近百万个瓦片请求把 GEE 配额打爆。
    这些键不在 parse_analysis_params 的返回值里（它们在原始请求体上），
    所以由各下载入口显式调用本函数。

    Returns:
        (rows, cols)
    """
    def _one(key):
        raw = data.get(key, default)
        if raw is None or (isinstance(raw, str) and not raw.strip()):
            raise ValidationError(f"{key} 不能为空")
        try:
            number = float(raw)
        except (TypeError, ValueError, OverflowError):
            raise ValidationError(f"{key} 必须是整数，收到: {raw!r}")
        # 不接受 2.7 这种带小数的输入：静默截断成 2 会让用户拿到
        # 与预期不符的分块数，而且不报错
        if not number.is_integer():
            raise ValidationError(f"{key} 必须是整数，收到: {raw!r}")
        value = int(number)
        if not (TILE_MIN <= value <= TILE_MAX):
            raise ValidationError(f"{key} 必须在 {TILE_MIN}-{TILE_MAX} 之间，收到: {value}")
        return value

    return _one(rows_key), _one(cols_key)


# ==================== 落盘格式 ====================
# 反射率整型定标系数。0~1 的反射率 ×10000 落在 0~10000，Int16 装得下，
# 精度 0.0001。这是遥感界通行口径 —— Landsat C2 L2 与 Sentinel-2 L2A
# 官方产品就是这么发的，所以下游脚本大多已经知道要 ÷10000。
REFLECTANCE_SCALE = 10000

REFLECTANCE_DTYPES = ('int16', 'float32')
INDEX_DTYPES = ('float32', 'int16')


def image_output_dtype(data, bands):
    """SAR 的 dB 和热红外温度无法按反射率的 ×10000 安全写入 Int16。"""
    dtype = parse_reflectance_dtype(data)
    if {'VV', 'VH', 'HH', 'HV', 'TIR'}.intersection(bands):
        return 'float32'
    return dtype


def parse_reflectance_dtype(data):
    """反射率波段的落盘类型。默认 int16（体积减半，且与官方产品同口径）。"""
    value = str(data.get('reflectance_dtype') or 'int16').lower()
    if value not in REFLECTANCE_DTYPES:
        raise ValidationError(
            f"reflectance_dtype 只能是 {REFLECTANCE_DTYPES} 之一，收到: {value!r}"
        )
    return value


def parse_index_dtype(data):
    """指数波段的落盘类型。默认 float32。

    默认给 float32 是因为指数的下游用法五花八门（统计、建模、再运算），
    拿到就能直接算比省一半磁盘更重要。想省体积再选 int16 ——
    定标系数按指数量程自动决定，并且会写进**文件名**和 GeoTIFF 元数据，
    不需要用户去记 NDVI 是 ×10000 还是 ×1000。
    """
    value = str(data.get('index_dtype') or 'float32').lower()
    if value not in INDEX_DTYPES:
        raise ValidationError(
            f"index_dtype 只能是 {INDEX_DTYPES} 之一，收到: {value!r}"
        )
    return value


def get_collection(processor, params, roi, logger=None):
    ds = params["data_source"]
    bap_kwargs = {'bap_enabled': True} if params.get('composite_method') == 'BAP' else {}
    s_y, e_y = params["start_year"], params["end_year"]
    s_m, e_m = params["start_month"], params["end_month"]
    is_cont = params["is_continuous"]
    max_cloud = params.get("max_cloud", 100)
    hls_fmask = params.get("hls_fmask")
    time_mode = params.get("time_mode", "year_month")
    start_date = params.get("start_date")
    end_date = params.get("end_date")
    if time_mode == "date_range" and end_date:
        # GEE filterDate uses an exclusive end, while the UI selects an inclusive day.
        end_date = (date.fromisoformat(end_date) + timedelta(days=1)).isoformat()

    try:
        if ds == "Landsat原始数据":
            landsat_missions = params.get("landsat_missions", ["L9", "L8"])
            qa_mask = params.get("qa_mask")
            if time_mode == "date_range" and start_date and end_date:
                if logger:
                    logger.info(f"Landsat 精细日期模式: {start_date} 至 {end_date}, 卫星: {landsat_missions}")
                return processor.get_landsat_raw_by_date(
                    roi,
                    start_date,
                    end_date,
                    missions=landsat_missions,
                    max_cloud=max_cloud,
                    qa_mask=qa_mask, **bap_kwargs,
                )
            if logger:
                logger.info(f"Landsat 卫星选择: {landsat_missions}, 云量筛选: <{max_cloud}%")
            return processor.get_landsat_raw(
                roi,
                s_y,
                e_y,
                s_m,
                e_m,
                is_cont,
                missions=landsat_missions,
                max_cloud=max_cloud,
                qa_mask=qa_mask, **bap_kwargs,
            )
        if ds == "LandsatComposite":
            return processor.get_landsat_composite(roi, s_y, e_y)
        if ds == "Sentinel-2":
            cloud_threshold = params.get("s2_cloud_threshold", 0.80)
            if time_mode == "date_range" and start_date and end_date:
                if logger:
                    logger.info(f"Sentinel-2 精细日期模式: {start_date} 至 {end_date}")
                return processor.get_sentinel2_by_date(
                    roi,
                    start_date,
                    end_date,
                    max_cloud=max_cloud,
                    cloud_threshold=cloud_threshold, **bap_kwargs,
                )
            if logger:
                logger.info(f"Sentinel-2 云量筛选: <{max_cloud}%, 云阈值: {cloud_threshold}")
            return processor.get_sentinel2(
                roi,
                s_y,
                e_y,
                s_m,
                e_m,
                is_cont,
                max_cloud=max_cloud,
                cloud_threshold=cloud_threshold, **bap_kwargs,
            )
        if ds in ["HLSL30", "HLSS30", "HLS融合"]:
            if time_mode == "date_range" and start_date and end_date:
                if logger:
                    logger.info(f"{ds} 精细日期模式: {start_date} 至 {end_date}, 云量筛选: <{max_cloud}%")
                return processor.get_hls_by_date(
                    roi,
                    start_date,
                    end_date,
                    data_source=ds,
                    max_cloud=max_cloud,
                    fmask_mask=hls_fmask,
                )
            if logger:
                logger.info(f"{ds} 云量筛选: <{max_cloud}%")
            return processor.get_hls(
                roi,
                s_y,
                e_y,
                s_m,
                e_m,
                is_cont,
                data_source=ds,
                max_cloud=max_cloud,
                fmask_mask=hls_fmask,
            )
        if ds == "Sentinel-1":
            s1_mode = params.get("s1_instrument_mode", "IW")
            s1_pass = params.get("s1_orbit_pass")
            s1_pol = params.get("s1_polarization", "DV")
            s1_radius = params.get("s1_speckle_radius", 30)
            if time_mode == "date_range" and start_date and end_date:
                if logger:
                    logger.info(f"Sentinel-1 精细日期模式: {start_date} 至 {end_date}, mode={s1_mode}")
                return processor.get_sentinel1_by_date(
                    roi, start_date, end_date,
                    instrument_mode=s1_mode, orbit_pass=s1_pass,
                    polarization=s1_pol, speckle_radius=s1_radius,
                )
            if logger:
                logger.info(f"Sentinel-1 模式: {s1_mode}, 极化: {s1_pol}, 滤波: {s1_radius}m")
            return processor.get_sentinel1(
                roi, s_y, e_y, s_m, e_m, is_cont,
                instrument_mode=s1_mode, orbit_pass=s1_pass,
                polarization=s1_pol, speckle_radius=s1_radius,
            )
        return None
    except Exception as exc:
        if logger:
            logger.error(f"获取数据集合失败: {exc}", exc_info=True)
        raise GEEProcessError(f"获取数据集合失败: {str(exc)}")

