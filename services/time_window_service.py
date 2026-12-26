"""Pure-Python MODIS temporal scheduling shared by preview and export."""

from calendar import monthrange
from datetime import date


def season_end_year(start_year, end_year, start_month, end_month, is_continuous):
    """非连续季节以开始年份命名，连续序列的结束年份表示实际终点。"""
    if start_month > end_month and (not is_continuous or start_year == end_year):
        return end_year + 1
    return end_year


def modis_month_bounds(params):
    last_year = season_end_year(
        params['start_year'], params['end_year'], params['start_month'],
        params['end_month'], params.get('is_continuous', True),
    )
    return date(params['start_year'], params['start_month'], 1), _month_end(last_year, params['end_month'])


def _month_end(year, month):
    return date(year, month, monthrange(year, month)[1])


def _advance_month(year, month):
    return (year + 1, 1) if month == 12 else (year, month + 1)


def _month_windows(start, end):
    cursor_year, cursor_month = start.year, start.month
    windows = []
    while date(cursor_year, cursor_month, 1) <= end:
        window_start = max(start, date(cursor_year, cursor_month, 1))
        window_end = min(end, _month_end(cursor_year, cursor_month))
        if window_start <= window_end:
            windows.append((window_start, window_end, f'{cursor_year}{cursor_month:02d}'))
        cursor_year, cursor_month = _advance_month(cursor_year, cursor_month)
    return windows


def _seasonal_month_windows(start, end):
    windows = []
    for year in range(start.year, end.year + 1):
        season_start = date(year, start.month, 1)
        season_end_year = year + 1 if end.month < start.month else year
        season_end = _month_end(season_end_year, end.month)
        if season_start < start:
            season_start = start
        if season_end > end:
            season_end = end
        if season_start <= season_end:
            windows.extend(_month_windows(season_start, season_end))
    return windows


def _annual_windows(start, end, start_month, end_month, year_step):
    """按 year_step 抽样年度窗口，末年若被步长跳过则补采（与光学链路一致）。"""
    year_step = max(1, int(year_step or 1))
    last_start_year = end.year - int(end_month < start_month)
    sampled_years = list(range(start.year, last_start_year + 1, year_step))
    if not sampled_years or sampled_years[-1] != last_start_year:
        sampled_years.append(last_start_year)
    windows = []
    for year in sampled_years:
        window_start = max(start, date(year, start_month, 1))
        end_year = year + 1 if end_month < start_month else year
        window_end = min(end, _month_end(end_year, end_month))
        if window_start <= window_end:
            windows.append((window_start, window_end, str(year)))
    return windows


def _month_sequence(start_year, start_month, end_year, end_month):
    year, month = start_year, start_month
    while (year < end_year) or (year == end_year and month <= end_month):
        yield year, month
        if month == 12:
            year += 1
            month = 1
        else:
            month += 1


def build_optical_time_slices(start_year, end_year, start_month, end_month,
                              time_granularity, is_continuous, year_step=1):
    """Pure-Python optical composite windows.

    Returns dicts with year/month/label plus start YMD and an exclusive
    end expressed as ``advance`` months so the consumer can do
    ``ee.Date.fromYMD(*start).advance(advance, 'month')`` — identical to
    the previous gee_processor._build_time_slices semantics.
    """
    slices = []
    seq_end_year = season_end_year(start_year, end_year, start_month, end_month, is_continuous)

    if time_granularity == '按年度':
        span = ((end_month - start_month) % 12) + 1
        sampled_years = list(range(start_year, end_year + 1, max(1, year_step)))
        if not sampled_years or sampled_years[-1] != end_year:
            sampled_years.append(end_year)
        for year in sampled_years:
            slices.append({
                'year': year,
                'month': None,
                'label': f'{year}年{start_month:02d}-{end_month:02d}月',
                'start': (year, start_month, 1),
                'advance': span,
            })
        return slices

    if time_granularity == '按月度':
        def in_window(month):
            if start_month <= end_month:
                return start_month <= month <= end_month
            return month >= start_month or month <= end_month

        months = list(_month_sequence(start_year, start_month, seq_end_year, end_month))
        if not is_continuous:
            months = [(year, month) for year, month in months if in_window(month)]
        for year, month in months:
            slices.append({
                'year': year,
                'month': month,
                'label': f'{year}年{month:02d}月',
                'start': (year, month, 1),
                'advance': 1,
            })
        return slices

    return slices


def build_time_windows(params):
    """Return [(start_date, inclusive_end_date, label)] for a MODIS request."""
    if params['time_mode'] == 'date_range':
        start = date.fromisoformat(params['start_date'])
        end = date.fromisoformat(params['end_date'])
    else:
        start, end = modis_month_bounds(params)

    granularity = params['time_granularity']
    if granularity == '原始时相':
        return [(start, end, 'native')]
    if granularity == '多年合成':
        return [(start, end, f'{start.year}-{end.year}')]
    if granularity == '按月度':
        return _month_windows(start, end) if params.get('is_continuous', True) else _seasonal_month_windows(start, end)
    if granularity == '按年度':
        return _annual_windows(start, end, start.month, end.month, params.get('year_step', 1))
    raise ValueError(f'不支持的 MODIS 时间粒度: {granularity}')
