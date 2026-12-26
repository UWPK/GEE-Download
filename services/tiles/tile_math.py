"""Web Mercator 瓦片数学。

公式与基准无关：把 GCJ02 经纬度代入同一套公式，得到的是 GCJ02 基准下的
Mercator 米，不是 EPSG:3857。因此范围函数叫 tile_range_bounds_mercator，
刻意不带 _3857 后缀。
"""

from __future__ import annotations

import math
from typing import NamedTuple

import numpy as np

TILE_SIZE = 256
WEB_MERCATOR_HALF_WORLD = 20037508.342789244
WEB_MERCATOR_MAX_LATITUDE = 85.0511287798066


class Tile(NamedTuple):
    x: int
    y: int


def _clip_lat(lat):
    return np.clip(lat, -WEB_MERCATOR_MAX_LATITUDE, WEB_MERCATOR_MAX_LATITUDE)


def lonlat_to_mercator(lon, lat):
    """经纬度 → Web Mercator 米。标量或 ndarray。"""
    lon = np.asarray(lon, dtype=np.float64)
    lat = _clip_lat(np.asarray(lat, dtype=np.float64))
    x = lon / 180.0 * WEB_MERCATOR_HALF_WORLD
    y = np.log(np.tan(np.pi / 4.0 + np.radians(lat) / 2.0)) * (
        WEB_MERCATOR_HALF_WORLD / np.pi
    )
    if lon.shape == ():
        return float(x), float(y)
    return x, y


def mercator_to_lonlat(x, y):
    """Web Mercator 米 → 经纬度。标量或 ndarray。"""
    x = np.asarray(x, dtype=np.float64)
    y = np.asarray(y, dtype=np.float64)
    lon = x / WEB_MERCATOR_HALF_WORLD * 180.0
    lat = np.degrees(
        2.0 * np.arctan(np.exp(y * np.pi / WEB_MERCATOR_HALF_WORLD))
        - np.pi / 2.0
    )
    if x.shape == ():
        return float(lon), float(lat)
    return lon, lat


def mercator_pixel_size(zoom):
    """该层级一个像素对应的 Mercator 米（与纬度无关）。"""
    if zoom < 0:
        raise ValueError(f'zoom 必须为非负整数，收到 {zoom}')
    return (2.0 * WEB_MERCATOR_HALF_WORLD) / (TILE_SIZE * (1 << zoom))


def zoom_resolution(zoom, lat):
    """该层级在给定纬度的地面分辨率（米/像素）。"""
    lat = float(max(-WEB_MERCATOR_MAX_LATITUDE, min(WEB_MERCATOR_MAX_LATITUDE, lat)))
    return mercator_pixel_size(zoom) * math.cos(math.radians(lat))


def _lonlat_to_tile_floats(lon, lat, zoom):
    n = 1 << zoom
    lat = max(-WEB_MERCATOR_MAX_LATITUDE, min(WEB_MERCATOR_MAX_LATITUDE, float(lat)))
    fx = (float(lon) + 180.0) / 360.0 * n
    fy = (1.0 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2.0 * n
    return fx, fy, n


def lonlat_to_tile(lon, lat, zoom):
    """经纬度 → XYZ 瓦片列、行号。"""
    if zoom < 0:
        raise ValueError(f'zoom 必须为非负整数，收到 {zoom}')
    fx, fy, n = _lonlat_to_tile_floats(lon, lat, zoom)
    x = int(math.floor(fx))
    y = int(math.floor(fy))
    return Tile(max(0, min(n - 1, x)), max(0, min(n - 1, y)))


def validate_lonlat_bbox(bbox):
    west, south, east, north = (float(v) for v in bbox)
    if not (-180.0 <= west < east <= 180.0):
        raise ValueError(
            '经度须满足 -180 <= 西 < 东 <= 180，当前不处理跨 180° 经线的范围。'
        )
    if not (
        -WEB_MERCATOR_MAX_LATITUDE <= south < north <= WEB_MERCATOR_MAX_LATITUDE
    ):
        raise ValueError(
            f'纬度须位于 ±{WEB_MERCATOR_MAX_LATITUDE}°，且南界小于北界。'
        )
    return west, south, east, north


def tile_range_for_bbox(bbox, zoom):
    """返回 (x_min, y_min, x_max, y_max)。

    东、南边界在瓦片索引空间用 nextafter 向内收。直接对经纬度 nextafter
    再代入 (lon+180)/360 时，微小增量会被 180 这个量级吞掉，边界仍会多一列。
    """
    west, south, east, north = validate_lonlat_bbox(bbox)
    if zoom < 0:
        raise ValueError(f'zoom 必须为非负整数，收到 {zoom}')
    fx_west, fy_north, n = _lonlat_to_tile_floats(west, north, zoom)
    fx_east, fy_south, _ = _lonlat_to_tile_floats(east, south, zoom)
    fx_east = math.nextafter(fx_east, fx_west)
    fy_south = math.nextafter(fy_south, fy_north)
    x_min = int(math.floor(fx_west))
    x_max = int(math.floor(fx_east))
    y_min = int(math.floor(fy_north))
    y_max = int(math.floor(fy_south))
    x_min = max(0, min(n - 1, x_min))
    x_max = max(0, min(n - 1, x_max))
    y_min = max(0, min(n - 1, y_min))
    y_max = max(0, min(n - 1, y_max))
    if x_max < x_min:
        x_max = x_min
    if y_max < y_min:
        y_max = y_min
    return x_min, y_min, x_max, y_max


def tiles_for_bbox(bbox, zoom):
    x_min, y_min, x_max, y_max = tile_range_for_bbox(bbox, zoom)
    tiles = [
        Tile(x, y)
        for y in range(y_min, y_max + 1)
        for x in range(x_min, x_max + 1)
    ]
    return tiles, (x_min, y_min, x_max, y_max)


def tile_range_bounds_mercator(tile_range, zoom):
    """瓦片矩形的 Web Mercator 范围 (left, bottom, right, top)，单位米。"""
    x_min, y_min, x_max, y_max = tile_range
    n = 1 << zoom
    unit = (2.0 * WEB_MERCATOR_HALF_WORLD) / n
    left = -WEB_MERCATOR_HALF_WORLD + x_min * unit
    right = -WEB_MERCATOR_HALF_WORLD + (x_max + 1) * unit
    top = WEB_MERCATOR_HALF_WORLD - y_min * unit
    bottom = WEB_MERCATOR_HALF_WORLD - (y_max + 1) * unit
    return left, bottom, right, top


def estimate_tile_count(bbox, zoom):
    x_min, y_min, x_max, y_max = tile_range_for_bbox(bbox, zoom)
    return (x_max - x_min + 1) * (y_max - y_min + 1)
