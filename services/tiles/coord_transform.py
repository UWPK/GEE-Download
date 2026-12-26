"""WGS84 ↔ GCJ02。

正变换 wgs84_to_gcj02 是 GCJ02 算法的定义式，无近似。
逆变换只用正变换做不动点迭代，不用「反向偏移」一步近似
（广州约 1.3 m、延边约 2.9 m，18 级分别是 2 个和 6 个像素）。
"""

from __future__ import annotations

import numpy as np

# Krasovsky 1940 / GCJ02 椭球参数
_A = 6378245.0
_EE = 0.00669342162296594323

# 残差换算用；与 WGS84 平均纬度弧长一致
METERS_PER_DEGREE_LAT = 111319.49079327358

CHINA_LON_MIN = 73.66
CHINA_LON_MAX = 135.05
CHINA_LAT_MIN = 3.86
CHINA_LAT_MAX = 53.55


def _as_arrays(lon, lat):
    lon = np.asarray(lon, dtype=np.float64)
    lat = np.asarray(lat, dtype=np.float64)
    lon, lat = np.broadcast_arrays(lon, lat)
    return lon, lat, lon.shape == ()


def _maybe_pair(lon, lat, scalar):
    if scalar:
        return float(lon), float(lat)
    return lon, lat


def out_of_china(lon, lat):
    """True 表示在官方纠偏范围外，应跳过 GCJ02。标量返回 Python bool。"""
    lon_arr, lat_arr, scalar = _as_arrays(lon, lat)
    outside = ~(
        (lon_arr > CHINA_LON_MIN)
        & (lon_arr < CHINA_LON_MAX)
        & (lat_arr > CHINA_LAT_MIN)
        & (lat_arr < CHINA_LAT_MAX)
    )
    if scalar:
        return bool(outside)
    return outside


def _transformlat(lon, lat):
    ret = (
        -100.0
        + 2.0 * lon
        + 3.0 * lat
        + 0.2 * lat * lat
        + 0.1 * lon * lat
        + 0.2 * np.sqrt(np.abs(lon))
    )
    ret = ret + (
        20.0 * np.sin(6.0 * lon * np.pi) + 20.0 * np.sin(2.0 * lon * np.pi)
    ) * 2.0 / 3.0
    ret = ret + (
        20.0 * np.sin(lat * np.pi) + 40.0 * np.sin(lat / 3.0 * np.pi)
    ) * 2.0 / 3.0
    ret = ret + (
        160.0 * np.sin(lat / 12.0 * np.pi) + 320.0 * np.sin(lat * np.pi / 30.0)
    ) * 2.0 / 3.0
    return ret


def _transformlon(lon, lat):
    ret = (
        300.0
        + lon
        + 2.0 * lat
        + 0.1 * lon * lon
        + 0.1 * lon * lat
        + 0.1 * np.sqrt(np.abs(lon))
    )
    ret = ret + (
        20.0 * np.sin(6.0 * lon * np.pi) + 20.0 * np.sin(2.0 * lon * np.pi)
    ) * 2.0 / 3.0
    ret = ret + (
        20.0 * np.sin(lon * np.pi) + 40.0 * np.sin(lon / 3.0 * np.pi)
    ) * 2.0 / 3.0
    ret = ret + (
        150.0 * np.sin(lon / 12.0 * np.pi) + 300.0 * np.sin(lon / 30.0 * np.pi)
    ) * 2.0 / 3.0
    return ret


def _offset_degrees(lon, lat):
    dlat = _transformlat(lon - 105.0, lat - 35.0)
    dlon = _transformlon(lon - 105.0, lat - 35.0)
    radlat = lat / 180.0 * np.pi
    magic = np.sin(radlat)
    magic = 1.0 - _EE * magic * magic
    sqrtmagic = np.sqrt(magic)
    dlat = (dlat * 180.0) / (
        (_A * (1.0 - _EE)) / (magic * sqrtmagic) * np.pi
    )
    dlon = (dlon * 180.0) / (_A / sqrtmagic * np.cos(radlat) * np.pi)
    return dlon, dlat


def wgs84_to_gcj02(lon, lat):
    """WGS84 → GCJ02。境外原样返回。"""
    lon_arr, lat_arr, scalar = _as_arrays(lon, lat)
    dlon, dlat = _offset_degrees(lon_arr, lat_arr)
    out_lon = lon_arr + dlon
    out_lat = lat_arr + dlat
    outside = out_of_china(lon_arr, lat_arr)
    out_lon = np.where(outside, lon_arr, out_lon)
    out_lat = np.where(outside, lat_arr, out_lat)
    return _maybe_pair(out_lon, out_lat, scalar)


def gcj02_to_wgs84(lon, lat, iterations=3):
    """GCJ02 → WGS84，用正变换做不动点迭代。

    iterations=3 时往返残差在 1e-5 m 量级，满足 < 1e-4 m 的验收。
    """
    if iterations < 1:
        raise ValueError('iterations 至少为 1')
    gcj_lon, gcj_lat, scalar = _as_arrays(lon, lat)
    wgs_lon = np.array(gcj_lon, copy=True)
    wgs_lat = np.array(gcj_lat, copy=True)
    for _ in range(int(iterations)):
        est_lon, est_lat = wgs84_to_gcj02(wgs_lon, wgs_lat)
        wgs_lon = wgs_lon - (est_lon - gcj_lon)
        wgs_lat = wgs_lat - (est_lat - gcj_lat)
    return _maybe_pair(wgs_lon, wgs_lat, scalar)


def residual_meters(lon_a, lat_a, lon_b, lat_b):
    """两点经纬度残差的地面距离（米）。"""
    lon_a, lat_a, _ = _as_arrays(lon_a, lat_a)
    lon_b, lat_b, scalar = _as_arrays(lon_b, lat_b)
    mean_lat = (lat_a + lat_b) / 2.0
    dlon_m = (lon_b - lon_a) * METERS_PER_DEGREE_LAT * np.cos(np.radians(mean_lat))
    dlat_m = (lat_b - lat_a) * METERS_PER_DEGREE_LAT
    dist = np.hypot(dlon_m, dlat_m)
    if scalar:
        return float(dist)
    return dist
