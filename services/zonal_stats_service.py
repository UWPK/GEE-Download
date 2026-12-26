"""ROI zonal statistics on a cached timeseries collection.

One Earth Engine round-trip: map(reduceRegion) then aggregate_array + getInfo.
"""

from utils.exceptions import GEEDataNotFoundError, GEEProcessError, ValidationError

_SKIP_DEFAULT_BANDS = frozenset({
    'Red', 'Green', 'Blue', 'NIR', 'SWIR1', 'SWIR2', 'TIR',
    'QA_PIXEL', 'QA60', 'qa',
})

# 空时相统计值的服务端占位符。统计值可能合法为 0/负数，用字符串哨兵
# 不会与任何数值撞车，getInfo 后在 Python 端统一转回 None。
_NULL_SENTINEL = '__null__'


def resolve_stat_bands(cached, bands=None):
    # 字符串会被下面的列表推导逐字符迭代成 ['N','D','V','I']
    if isinstance(bands, str):
        bands = [bands]
    available = list(cached.get('available_bands') or [])
    requested = [str(item).strip() for item in (bands or []) if str(item).strip()]
    if not requested:
        params = cached.get('params') or {}
        requested = [idx for idx in (params.get('indices') or []) if idx in available]
        if not requested:
            requested = [name for name in available if name not in _SKIP_DEFAULT_BANDS][:6]
        if not requested:
            requested = available[:3]
    selected = [name for name in requested if name in available]
    if not selected:
        raise ValidationError('所选波段不在当前分析结果中，请重新运行分析')
    return selected


def compute_timeseries_zonal_stats(cached, bands=None, scale=None):
    import ee

    collection = cached.get('final_collection')
    roi = cached.get('roi')
    if collection is None or roi is None:
        raise GEEDataNotFoundError('分析缓存已失效，请重新运行分析')

    selected = resolve_stat_bands(cached, bands)
    try:
        scale = int(scale or cached.get('scale') or 30)
    except (TypeError, ValueError):
        scale = int(cached.get('scale') or 30)
    scale = max(10, min(scale, 10000))

    reducer = ee.Reducer.mean().combine(ee.Reducer.stdDev(), sharedInputs=True)
    stat_keys = [f'{band}_{stat}' for band in selected for stat in ('mean', 'stdDev')]

    # smell-ok: R3 区域统计必须对每个时相 reduceRegion，再用 aggregate_array 一次取回
    def _reduce(img):
        stats = img.select(selected).reduceRegion(
            reducer=reducer,
            geometry=roi,
            scale=scale,
            maxPixels=1e9,
            bestEffort=True,
        )
        label = ee.String(ee.Algorithms.If(
            img.get('label'),
            img.get('label'),
            ee.Date(img.get('system:time_start')).format('YYYY-MM-dd'),
        ))
        # 某时相 ROI 内像素全被掩膜时 reduceRegion 的统计值是 null，而
        # aggregate_array 会跳过 null 属性，数值数组就比 labels 短，前端
        # 图表/CSV 整体错位且无报错。这里逐键回填哨兵保持等长。必须用
        # IsEqual 做 null 精确判断：If 的真值判断会把合法的统计值 0 也
        # 当成"空"换成哨兵。
        props = {}
        for key in stat_keys:
            # 显式给默认值：键不存在时 Dictionary.get 会服务端报错
            value = stats.get(key, None)
            props[key] = ee.Algorithms.If(
                ee.Algorithms.IsEqual(value, None), _NULL_SENTINEL, value
            )
        return ee.Feature(None, props).set('label', label)

    features = collection.map(_reduce)
    payload = {'labels': features.aggregate_array('label')}
    for band in selected:
        payload[f'{band}_mean'] = features.aggregate_array(f'{band}_mean')
        payload[f'{band}_stdDev'] = features.aggregate_array(f'{band}_stdDev')

    try:
        info = ee.Dictionary(payload).getInfo()
    except Exception as exc:
        raise GEEProcessError(f'区域统计失败: {exc}') from exc

    labels = info.get('labels') or []

    def _restore_nulls(values):
        # 把服务端哨兵转回 None（前端 JSON 里是 null），数组与 labels 等长
        return [None if value == _NULL_SENTINEL else value for value in (values or [])]

    series = []
    for band in selected:
        series.append({
            'band': band,
            'mean': _restore_nulls(info.get(f'{band}_mean')),
            'stdDev': _restore_nulls(info.get(f'{band}_stdDev')),
        })
    return {
        'labels': labels,
        'series': series,
        'scale': scale,
        'image_count': cached.get('image_count') or len(labels),
        'bands': selected,
    }
