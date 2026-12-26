"""在线瓦片影像（谷歌卫星 / Esri Wayback）取数内核。

P1 提供数学、抓取与拼接；P2 接入 ROI 解析与下载任务；P3 探测 Wayback 档期。
"""

from services.tiles.coord_transform import (
    gcj02_to_wgs84,
    out_of_china,
    wgs84_to_gcj02,
)
from services.tiles.fetcher import TileFetchError, TileFetcher, validate_tile_bytes
from services.tiles.mosaic import MissingTilesError, estimate_scene, write_tile_mosaic
from services.tiles.roi_bounds import (
    parse_points_payload,
    resolve_tile_targets,
    roi_requires_gee,
)
from services.tiles.sources import (
    TILE_SOURCES,
    format_tile_url,
    get_source,
    list_sources,
)
from services.tiles.wayback_catalog import detect_local_updates
from services.tiles.tile_math import (
    TILE_SIZE,
    WEB_MERCATOR_HALF_WORLD,
    WEB_MERCATOR_MAX_LATITUDE,
    Tile,
    estimate_tile_count,
    lonlat_to_mercator,
    lonlat_to_tile,
    mercator_pixel_size,
    mercator_to_lonlat,
    tile_range_bounds_mercator,
    tile_range_for_bbox,
    tiles_for_bbox,
    zoom_resolution,
)

__all__ = [
    'TILE_SIZE',
    'TILE_SOURCES',
    'WEB_MERCATOR_HALF_WORLD',
    'WEB_MERCATOR_MAX_LATITUDE',
    'MissingTilesError',
    'Tile',
    'TileFetchError',
    'TileFetcher',
    'detect_local_updates',
    'estimate_scene',
    'estimate_tile_count',
    'format_tile_url',
    'gcj02_to_wgs84',
    'get_source',
    'list_sources',
    'lonlat_to_mercator',
    'lonlat_to_tile',
    'mercator_pixel_size',
    'mercator_to_lonlat',
    'out_of_china',
    'parse_points_payload',
    'resolve_tile_targets',
    'roi_requires_gee',
    'tile_range_bounds_mercator',
    'tile_range_for_bbox',
    'tiles_for_bbox',
    'validate_tile_bytes',
    'wgs84_to_gcj02',
    'write_tile_mosaic',
    'zoom_resolution',
]
