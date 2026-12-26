"""Collection ID prefixes used to rebuild Earth Engine image IDs.

Timeseries and single-scene routes previously each kept a copy of this map
(and the frontend has a third heuristic in getSatelliteFromId). Backend
callers should import from here.
"""

from constants import (
    HLS_COLLECTIONS,
    LANDSAT_COLLECTIONS,
    SENTINEL1_COLLECTION,
    SENTINEL2_COLLECTIONS,
)


# 只放可直接拼进 `prefix/system:index` 的字符串。Landsat 按传感器
# 分前缀，走 LANDSAT_COLLECTIONS / image_id_from_props，不要混进这张表。
TIMESERIES_PREFIX = {
    'Sentinel-2': SENTINEL2_COLLECTIONS['ALL'],
    'Sentinel-1': SENTINEL1_COLLECTION,
    **HLS_COLLECTIONS,
}

SATELLITE_TYPE_PREFIX = {
    'Landsat 5': LANDSAT_COLLECTIONS['L5'],
    'Landsat 7': LANDSAT_COLLECTIONS['L7'],
    'Landsat 8': LANDSAT_COLLECTIONS['L8'],
    'Landsat 9': LANDSAT_COLLECTIONS['L9'],
    'Sentinel-2A': SENTINEL2_COLLECTIONS['S2A'],
    'Sentinel-2B': SENTINEL2_COLLECTIONS['S2B'],
    'Sentinel-2C': SENTINEL2_COLLECTIONS['S2C'],
    'Sentinel-2': SENTINEL2_COLLECTIONS['ALL'],
    'Sentinel-1': SENTINEL1_COLLECTION,
    **HLS_COLLECTIONS,
}


def prefix_for_satellite_type(satellite_type):
    return SATELLITE_TYPE_PREFIX.get(satellite_type)


def image_id_from_props(props):
    """Rebuild a full Earth Engine image id from listing properties."""
    props = props or {}
    system_id = props.get('system:id')
    if system_id:
        return system_id

    system_index = props.get('system:index')
    if not system_index:
        return ''

    satellite_type = props.get('satellite_type')
    prefix = prefix_for_satellite_type(satellite_type)
    if prefix:
        return f'{prefix}/{system_index}'

    hls_source = props.get('hls_source')
    if hls_source in HLS_COLLECTIONS:
        return f'{HLS_COLLECTIONS[hls_source]}/{system_index}'

    data_source = props.get('data_source')
    if data_source == 'Sentinel-2':
        return f'{TIMESERIES_PREFIX["Sentinel-2"]}/{system_index}'
    if data_source == 'Sentinel-1':
        return f'{TIMESERIES_PREFIX["Sentinel-1"]}/{system_index}'
    if data_source == 'Landsat原始数据':
        prefix = LANDSAT_COLLECTIONS.get(props.get('sensor_id'))
        if prefix:
            return f'{prefix}/{system_index}'

    return ''
