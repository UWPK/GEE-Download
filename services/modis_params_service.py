"""MODIS request parsing and validation."""

from datetime import date, timedelta

from services.modis_catalog import get_modis_product
from services.params_service import parse_bool
from services.time_window_service import modis_month_bounds
from utils.exceptions import ValidationError


TIME_GRANULARITIES = ('原始时相', '按月度', '按年度', '多年合成')
TIME_MODES = ('year_month', 'date_range')


def _as_int(data, key, default):
    raw = data.get(key, default)
    try:
        return int(raw)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValidationError(f'{key} 必须是整数') from exc


def _parse_qa_values(data, product):
    raw_values = data.get('qa_values', product['default_qa_values'])
    if raw_values is None:
        return []
    if not isinstance(raw_values, (list, tuple)):
        raise ValidationError('qa_values 必须是数组')
    try:
        return sorted(set(int(value) for value in raw_values))
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValidationError('qa_values 必须是整数数组') from exc


def parse_modis_params(data):
    data = data or {}
    product_key = str(data.get('product') or 'vegetation')
    try:
        product = get_modis_product(product_key)
    except ValueError as exc:
        raise ValidationError(str(exc)) from exc

    bands = data.get('selected_bands') or product['default_bands']
    if not isinstance(bands, (list, tuple)) or not all(isinstance(band, str) for band in bands):
        raise ValidationError('selected_bands 必须是波段名称数组')
    return {
        'product': product_key,
        'variant': str(data.get('variant') or 'terra'),
        'start_year': _as_int(data, 'start_year', product['year_min']),
        'end_year': _as_int(data, 'end_year', product['year_max']),
        'start_month': _as_int(data, 'start_month', 1),
        'end_month': _as_int(data, 'end_month', 12),
        'year_step': _as_int(data, 'year_step', 1),
        'is_continuous': parse_bool(data.get('is_continuous'), True),
        'time_mode': str(data.get('time_mode') or 'year_month'),
        'start_date': data.get('start_date') or None,
        'end_date': data.get('end_date') or None,
        'time_granularity': str(data.get('time_granularity') or '按年度'),
        'composite_method': str(data.get('composite_method') or product['aggregation'][0]),
        'qa_values': _parse_qa_values(data, product),
        'selected_bands': list(dict.fromkeys(bands)),
    }


def validate_modis_params(params):
    product = get_modis_product(params['product'])
    if params['time_mode'] not in TIME_MODES:
        raise ValidationError(f"不支持的时间模式: {params['time_mode']}")
    if params['time_granularity'] not in TIME_GRANULARITIES:
        raise ValidationError(f"不支持的时间粒度: {params['time_granularity']}")
    if params['year_step'] < 1:
        raise ValidationError('年份间隔必须大于等于 1')
    if not 1 <= params['start_month'] <= 12 or not 1 <= params['end_month'] <= 12:
        raise ValidationError('月份必须在 1-12 之间')
    if params['composite_method'] not in product['aggregation']:
        raise ValidationError(f"产品 {product['name']} 不支持合成方法: {params['composite_method']}")

    allowed_qa_values = {option['value'] for option in product['qa_options']}
    invalid_qa_values = set(params['qa_values']) - allowed_qa_values
    if invalid_qa_values:
        raise ValidationError(f"产品 {product['name']} 不支持质量等级: {sorted(invalid_qa_values)}")

    valid_bands = set(product['bands'].values())
    invalid_bands = [band for band in params['selected_bands'] if band not in valid_bands]
    if invalid_bands:
        raise ValidationError(f"产品 {product['name']} 不包含波段: {', '.join(invalid_bands)}")
    if not params['selected_bands']:
        raise ValidationError('请至少选择一个导出波段')

    variants = product.get('variants') or {}
    if variants and params['variant'] not in variants:
        raise ValidationError(f"产品 {product['name']} 不支持传感器选项: {params['variant']}")

    if params['time_mode'] == 'date_range':
        try:
            start = date.fromisoformat(params['start_date'])
            end = date.fromisoformat(params['end_date'])
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValidationError('精细日期模式需要有效的起止日期（YYYY-MM-DD）') from exc
        if start > end:
            raise ValidationError('起始日期不能晚于结束日期')
    else:
        if params['start_year'] > params['end_year']:
            raise ValidationError('起始年份不能大于结束年份')
        if params['start_year'] < product['year_min'] or params['end_year'] > product['year_max']:
            raise ValidationError(f"{product['name']} 支持的年份范围为 {product['year_min']}-{product['year_max']}")
        start, end = modis_month_bounds(params)

    if start.year < product['year_min'] or end.year > product['year_max']:
        raise ValidationError(f"{product['name']} 支持的年份范围为 {product['year_min']}-{product['year_max']}")

    params['filter_start'] = start.isoformat()
    params['filter_end'] = (end + timedelta(days=1)).isoformat()
    return params
