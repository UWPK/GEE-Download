"""流式拼接瓦片镶嵌，并重采样到 EPSG:4326。

源镶嵌按瓦片行带写出（峰值内存 = 一行瓦片），不整幅入内存。
中国境内谷歌源按 GCJ02 形变场重采样；其余走 EPSG:3857 → 4326。
"""

from __future__ import annotations

import json
import math
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import rasterio
from rasterio.crs import CRS
from rasterio.transform import from_bounds
from rasterio.windows import Window

from services.tiles.coord_transform import (
    METERS_PER_DEGREE_LAT,
    gcj02_to_wgs84,
    out_of_china,
    wgs84_to_gcj02,
)
from services.tiles.fetcher import DEFAULT_WORKERS, TileFetchError, TileFetcher
from services.tiles.sources import get_source
from services.tiles.tile_math import (
    TILE_SIZE,
    lonlat_to_mercator,
    mercator_pixel_size,
    mercator_to_lonlat,
    tile_range_bounds_mercator,
    tile_range_for_bbox,
    validate_lonlat_bbox,
    zoom_resolution,
)
from utils.exceptions import TaskCancelledError
from utils.raster_io import compression_profile

LATTICE_STEP_PX = 128
NATIVE_SUFFIX = '_EPSG3857'
GCJ02_NATIVE_GRID = 'GCJ02 Web Mercator (no EPSG code)'
EPSG3857_GRID = 'EPSG:3857'


class MissingTilesError(Exception):
    def __init__(self, message, missing=None):
        super().__init__(message)
        self.missing = list(missing or [])


def download_lonlat_bbox(bbox_wgs84, source_id, samples=9):
    """把请求的 WGS84 bbox 转成该源瓦片索引所用的经纬度范围。"""
    west, south, east, north = validate_lonlat_bbox(bbox_wgs84)
    spec = get_source(source_id)
    if spec['datum'] != 'gcj02':
        return west, south, east, north
    lons = np.linspace(west, east, samples)
    lats = np.linspace(south, north, samples)
    lon_grid, lat_grid = np.meshgrid(lons, lats)
    glon, glat = wgs84_to_gcj02(lon_grid, lat_grid)
    return (
        float(np.min(glon)),
        float(np.min(glat)),
        float(np.max(glon)),
        float(np.max(glat)),
    )


def estimate_scene(bbox_wgs84, source_id, zoom):
    """提交前预估：瓦片数、输出像素、未压缩体积、地面分辨率。"""
    west, south, east, north = validate_lonlat_bbox(bbox_wgs84)
    index_bbox = download_lonlat_bbox((west, south, east, north), source_id)
    x_min, y_min, x_max, y_max = tile_range_for_bbox(index_bbox, zoom)
    n_cols = x_max - x_min + 1
    n_rows = y_max - y_min + 1
    tile_count = n_cols * n_rows
    width_px = n_cols * TILE_SIZE
    height_px = n_rows * TILE_SIZE
    center_lat = (south + north) / 2.0
    return {
        'tile_count': int(tile_count),
        'width_px': int(width_px),
        'height_px': int(height_px),
        'uncompressed_bytes': int(width_px * height_px * 3),
        'resolution_m': float(zoom_resolution(zoom, center_lat)),
        'index_bbox': {
            'west': index_bbox[0],
            'south': index_bbox[1],
            'east': index_bbox[2],
            'north': index_bbox[3],
        },
        'tile_range': {
            'x_min': x_min, 'y_min': y_min, 'x_max': x_max, 'y_max': y_max,
        },
    }


def uses_gcj02_deformation(source_id, bbox_wgs84):
    spec = get_source(source_id)
    if spec['datum'] != 'gcj02':
        return False
    west, south, east, north = validate_lonlat_bbox(bbox_wgs84)
    points = (
        (west, south),
        (west, north),
        (east, south),
        (east, north),
        ((west + east) / 2.0, (south + north) / 2.0),
    )
    return any(not out_of_china(lon, lat) for lon, lat in points)


def wgs84_to_source_pixel(lon, lat, src_left, src_top, pixel_m):
    """WGS84 经纬度 → 源镶嵌像素坐标（用 GCJ02 正变换）。"""
    glon, glat = wgs84_to_gcj02(lon, lat)
    mx, my = lonlat_to_mercator(glon, glat)
    col = (mx - src_left) / pixel_m
    row = (src_top - my) / pixel_m
    return col, row


def lattice_nodes(length, step=LATTICE_STEP_PX):
    """覆盖 [0, length) 的格网节点，含右端 length，保证步长为 step。"""
    if length <= 0:
        return [0]
    step = max(int(step), 1)
    nodes = list(range(0, length, step))
    if nodes[-1] != length:
        nodes.append(length)
    return nodes


def expand_lattice_field(node_rows, node_cols, values, height, width):
    """把格网节点上的值双线性插值到 height×width。"""
    node_rows = np.asarray(node_rows, dtype=np.float64)
    node_cols = np.asarray(node_cols, dtype=np.float64)
    values = np.asarray(values, dtype=np.float64)
    if node_rows.size < 2 or node_cols.size < 2:
        return np.full((height, width), float(values.reshape(-1)[0]), dtype=np.float64)
    rows = np.arange(height, dtype=np.float64)
    cols = np.arange(width, dtype=np.float64)
    i = np.clip(np.searchsorted(node_rows, rows, side='right') - 1, 0, len(node_rows) - 2)
    j = np.clip(np.searchsorted(node_cols, cols, side='right') - 1, 0, len(node_cols) - 2)
    r0 = node_rows[i]
    r1 = node_rows[i + 1]
    c0 = node_cols[j]
    c1 = node_cols[j + 1]
    tr = ((rows - r0) / np.maximum(r1 - r0, 1e-12))[:, None]
    tc = ((cols - c0) / np.maximum(c1 - c0, 1e-12))[None, :]
    ii = i[:, None]
    jj = j[None, :]
    v00 = values[ii, jj]
    v01 = values[ii, jj + 1]
    v10 = values[ii + 1, jj]
    v11 = values[ii + 1, jj + 1]
    return (1.0 - tr) * (1.0 - tc) * v00 + (1.0 - tr) * tc * v01 + tr * (1.0 - tc) * v10 + tr * tc * v11


def deform_window_source_xy(
    dst_transform,
    row_off,
    col_off,
    height,
    width,
    src_left,
    src_top,
    pixel_m,
    lattice_step_px=LATTICE_STEP_PX,
):
    """输出窗口每个像素对应的源镶嵌坐标。

    在输出像素格网节点上用 WGS84→GCJ02 正变换求源坐标，再双线性插值。
    步长默认 128 px：256 px 在经纬输出网格上实测最大约 3e-3 px（18 级），
    按 O(h²) 收敛，128 px 可稳定低于 P1 验收的 1e-3 px。
    """
    node_rows = lattice_nodes(height, lattice_step_px)
    node_cols = lattice_nodes(width, lattice_step_px)
    node_cols_src = np.empty((len(node_rows), len(node_cols)), dtype=np.float64)
    node_rows_src = np.empty_like(node_cols_src)
    for i, lr in enumerate(node_rows):
        for j, lc in enumerate(node_cols):
            gx = col_off + lc + 0.5
            gy = row_off + lr + 0.5
            lon = dst_transform.a * gx + dst_transform.b * gy + dst_transform.c
            lat = dst_transform.d * gx + dst_transform.e * gy + dst_transform.f
            col, row = wgs84_to_source_pixel(lon, lat, src_left, src_top, pixel_m)
            node_cols_src[i, j] = col
            node_rows_src[i, j] = row
    cols = expand_lattice_field(node_rows, node_cols, node_cols_src, height, width)
    rows = expand_lattice_field(node_rows, node_cols, node_rows_src, height, width)
    return cols, rows


def bilinear_sample_rgb(source_rgb, cols, rows):
    """source_rgb: (3, H, W)。越界像素填 0。"""
    bands, height, width = source_rgb.shape
    c0 = np.floor(cols).astype(np.int32)
    r0 = np.floor(rows).astype(np.int32)
    dc = np.clip(cols - c0, 0.0, 1.0)
    dr = np.clip(rows - r0, 0.0, 1.0)
    c1 = c0 + 1
    r1 = r0 + 1
    valid = (cols >= -0.5) & (rows >= -0.5) & (cols < width - 0.5) & (rows < height - 0.5)
    c0c = np.clip(c0, 0, max(width - 1, 0))
    c1c = np.clip(c1, 0, max(width - 1, 0))
    r0c = np.clip(r0, 0, max(height - 1, 0))
    r1c = np.clip(r1, 0, max(height - 1, 0))
    out = np.zeros((bands,) + cols.shape, dtype=np.float32)
    w00 = (1.0 - dr) * (1.0 - dc)
    w01 = (1.0 - dr) * dc
    w10 = dr * (1.0 - dc)
    w11 = dr * dc
    for band in range(bands):
        plane = source_rgb[band]
        out[band] = (
            w00 * plane[r0c, c0c]
            + w01 * plane[r0c, c1c]
            + w10 * plane[r1c, c0c]
            + w11 * plane[r1c, c1c]
        )
    out[:, ~valid] = 0
    return np.clip(np.rint(out), 0, 255).astype(np.uint8)


def wgs84_bounds_from_mercator(left, bottom, right, top, datum, samples=9):
    xs = np.linspace(left, right, samples)
    ys = np.linspace(bottom, top, samples)
    pts_x = np.concatenate([
        xs, xs, np.full(samples, left), np.full(samples, right),
    ])
    pts_y = np.concatenate([
        np.full(samples, bottom), np.full(samples, top), ys, ys,
    ])
    lons, lats = mercator_to_lonlat(pts_x, pts_y)
    if datum == 'gcj02':
        lons, lats = gcj02_to_wgs84(lons, lats)
    return (
        float(np.min(lons)),
        float(np.min(lats)),
        float(np.max(lons)),
        float(np.max(lats)),
    )


def output_wgs84_grid(bounds, zoom, center_lat):
    west, south, east, north = bounds
    res_m = zoom_resolution(zoom, center_lat)
    dlat = res_m / METERS_PER_DEGREE_LAT
    cos_lat = max(math.cos(math.radians(center_lat)), 1e-6)
    dlon = res_m / (METERS_PER_DEGREE_LAT * cos_lat)
    pixel_size = min(dlat, dlon)
    width = max(1, int(math.ceil((east - west) / pixel_size)))
    height = max(1, int(math.ceil((north - south) / pixel_size)))
    transform = from_bounds(west, south, east, north, width, height)
    return transform, width, height


def native_path_for(out_path):
    out_path = Path(out_path)
    return out_path.with_name(f'{out_path.stem}{NATIVE_SUFFIX}{out_path.suffix}')


def _rgb_profile(width, height, transform, crs, compress=False):
    profile = {
        'driver': 'GTiff',
        'width': int(width),
        'height': int(height),
        'count': 3,
        'dtype': 'uint8',
        'crs': crs,
        'transform': transform,
        'tiled': True,
        'blockxsize': TILE_SIZE,
        'blockysize': TILE_SIZE,
        'photometric': 'RGB',
        'interleave': 'pixel',
    }
    if width * height * 3 > 3 * 1024 ** 3:
        profile['BIGTIFF'] = 'YES'
    if compress:
        profile.update(compression_profile('uint8'))
        profile.pop('nodata', None)
    return profile


def _check_cancel(cancel_check):
    if cancel_check is None:
        return
    if cancel_check():
        raise TaskCancelledError('任务已取消')


def _as_provider(fetcher, source_id, version, cache_dir, workers, cancel_check):
    if fetcher is None:
        return TileFetcher(
            source_id,
            version=version,
            cache_dir=cache_dir,
            workers=workers,
            cancel_check=cancel_check,
        )
    if hasattr(fetcher, 'get_rgb'):
        return fetcher
    if callable(fetcher):
        class _FnProvider:
            def get_rgb(self, z, x, y, _fn=fetcher):
                return _fn(z, x, y)
        return _FnProvider()
    raise TypeError('fetcher 需要 get_rgb(z, x, y) 或可调用对象')


def write_source_mosaic(
    provider,
    zoom,
    tile_range,
    dest_path,
    crs,
    workers=DEFAULT_WORKERS,
    allow_missing=False,
    cancel_check=None,
    progress_callback=None,
):
    """按行带写出源镶嵌。返回 (missing, width, height, mercator_bounds)。"""
    x_min, y_min, x_max, y_max = tile_range
    n_cols = x_max - x_min + 1
    n_rows = y_max - y_min + 1
    width = n_cols * TILE_SIZE
    height = n_rows * TILE_SIZE
    mercator_bounds = tile_range_bounds_mercator(tile_range, zoom)
    left, bottom, right, top = mercator_bounds
    transform = from_bounds(left, bottom, right, top, width, height)
    dest_path = Path(dest_path)
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    missing = []
    xs = list(range(x_min, x_max + 1))
    total_tiles = n_cols * n_rows
    done_tiles = 0

    profile = _rgb_profile(width, height, transform, crs, compress=False)
    with rasterio.open(dest_path, 'w', **profile) as dst:
        for row_index, tile_y in enumerate(range(y_min, y_max + 1)):
            _check_cancel(cancel_check)
            strip = np.zeros((3, TILE_SIZE, width), dtype=np.uint8)
            errors = {}

            def _one(tile_x):
                return tile_x, provider.get_rgb(zoom, tile_x, tile_y)

            pending_xs = xs
            for recovery_round in range(2):
                if not pending_xs:
                    break
                pool = ThreadPoolExecutor(max_workers=max(1, int(workers)))
                futures = {}
                iterator = iter(pending_xs)
                errors = {}
                try:
                    while True:
                        _check_cancel(cancel_check)
                        while len(futures) < max(1, int(workers)):
                            tile_x = next(iterator, None)
                            if tile_x is None:
                                break
                            futures[pool.submit(_one, tile_x)] = (tile_x, time.monotonic())
                        if not futures:
                            break
                        completed, _ = wait(futures, timeout=0.1, return_when=FIRST_COMPLETED)
                        if not completed:
                            if any(time.monotonic() - started > 240 for _, started in futures.values()):
                                raise TimeoutError('瓦片抓取超过 240 秒，请重试；已有缓存可复用')
                            continue
                        for future in completed:
                            tile_x, _ = futures.pop(future)
                            try:
                                _, array = future.result()
                                if array.shape != (3, TILE_SIZE, TILE_SIZE):
                                    raise ValueError(f'瓦片数组尺寸异常：{array.shape}')
                            except TaskCancelledError:
                                raise
                            except Exception as exc:
                                errors[tile_x] = exc
                                continue
                            col = (tile_x - x_min) * TILE_SIZE
                            strip[:, :, col:col + TILE_SIZE] = array
                            done_tiles += 1
                            if progress_callback:
                                progress_callback(
                                    int(70 * done_tiles / max(total_tiles, 1)),
                                    f'已下载 {done_tiles}/{total_tiles} 瓦片',
                                )
                finally:
                    for future in futures:
                        future.cancel()
                    pool.shutdown(wait=False, cancel_futures=True)
                # A real 404 cannot recover at the same level.
                permanent = {
                    x: exc for x, exc in errors.items()
                    if isinstance(exc, TileFetchError) and exc.not_found
                }
                if recovery_round == 0:
                    pending_xs = [x for x in errors if x not in permanent]
                    first_permanent = permanent
                else:
                    errors.update(first_permanent)
            if not pending_xs and recovery_round == 0:
                errors.update(first_permanent)

            if errors:
                for tile_x, exc in sorted(errors.items()):
                    missing.append({
                        'z': int(zoom),
                        'x': int(tile_x),
                        'y': int(tile_y),
                        'error': str(exc),
                        'status_code': getattr(exc, 'status_code', None),
                        'channel': getattr(exc, 'details', {}).get('channel'),
                    })
                    done_tiles += 1
                if not allow_missing:
                    raise MissingTilesError(
                        f'{len(errors)} 个瓦片下载失败（行 y={tile_y}）。'
                        '已补抓临时失败瓦片；可重试复用缓存，或降低层级。',
                        missing=missing,
                    )
            window = Window(0, row_index * TILE_SIZE, width, TILE_SIZE)
            dst.write(strip, window=window)
            del strip
            if progress_callback:
                percent = int(70 * done_tiles / max(total_tiles, 1))
                progress_callback(
                    percent,
                    f'已下载 {done_tiles}/{total_tiles} 瓦片',
                )
    return missing, width, height, mercator_bounds


def _copy_compressed(src_path, dst_path, crs, cancel_check=None):
    dst_path = Path(dst_path)
    with rasterio.open(src_path) as src:
        profile = _rgb_profile(src.width, src.height, src.transform, crs, compress=True)
        with rasterio.open(dst_path, 'w', **profile) as dst:
            for _, window in src.block_windows(1):
                _check_cancel(cancel_check)
                dst.write(src.read(window=window), window=window)


def reproject_epsg3857_to_4326(src_path, dst_path, resampling='bilinear', cancel_check=None):
    from rasterio.enums import Resampling
    from rasterio.vrt import WarpedVRT
    from rasterio.warp import calculate_default_transform

    resampling_enum = {
        'bilinear': Resampling.bilinear,
        'nearest': Resampling.nearest,
        'cubic': Resampling.cubic,
    }.get(resampling)
    if resampling_enum is None:
        raise ValueError(f'不支持的重采样方式 {resampling!r}')

    dst_crs = CRS.from_epsg(4326)
    with rasterio.open(src_path) as src:
        dst_transform, dst_width, dst_height = calculate_default_transform(
            src.crs, dst_crs, src.width, src.height, *src.bounds
        )
        profile = _rgb_profile(
            dst_width, dst_height, dst_transform, dst_crs, compress=True
        )
        with rasterio.open(dst_path, 'w', **profile) as dst:
            with WarpedVRT(
                src,
                crs=dst_crs,
                transform=dst_transform,
                width=dst_width,
                height=dst_height,
                resampling=resampling_enum,
            ) as vrt:
                for _, window in dst.block_windows(1):
                    _check_cancel(cancel_check)
                    dst.write(vrt.read(window=window), window=window)
        info = {
            'width': dst_width,
            'height': dst_height,
            'pixel_size_longitude_degrees': float(dst_transform.a),
            'pixel_size_latitude_degrees': float(abs(dst_transform.e)),
            'west': float(dst_transform.c),
            'north': float(dst_transform.f),
            'east': float(dst_transform.c + dst_width * dst_transform.a),
            'south': float(dst_transform.f + dst_height * dst_transform.e),
        }
    return info


def resample_gcj02_deformation(
    src_path,
    dst_path,
    zoom,
    resampling='bilinear',
    lattice_step_px=LATTICE_STEP_PX,
    cancel_check=None,
    progress_callback=None,
):
    if resampling not in ('bilinear', 'nearest'):
        raise ValueError(f'形变场重采样不支持 {resampling!r}')
    with rasterio.open(src_path) as src:
        left, bottom, right, top = src.bounds
        pixel_m = abs(src.transform.a)
        center_lat = mercator_to_lonlat((left + right) / 2.0, (bottom + top) / 2.0)[1]
        # 源网格是 GCJ02 Mercator，角点先反解到 WGS84 再铺输出网
        wgs_bounds = wgs84_bounds_from_mercator(left, bottom, right, top, 'gcj02')
        # center_lat 也要反解，否则分辨率取在 GCJ02 纬度上
        _, center_lat_wgs = gcj02_to_wgs84(
            mercator_to_lonlat((left + right) / 2.0, (bottom + top) / 2.0)[0],
            center_lat,
        )
        dst_transform, dst_width, dst_height = output_wgs84_grid(
            wgs_bounds, zoom, center_lat_wgs
        )
        dst_crs = CRS.from_epsg(4326)
        profile = _rgb_profile(
            dst_width, dst_height, dst_transform, dst_crs, compress=True
        )
        src_width, src_height = src.width, src.height
        with rasterio.open(dst_path, 'w', **profile) as dst:
            blocks = list(dst.block_windows(1))
            total = max(len(blocks), 1)
            for index, (_, window) in enumerate(blocks, start=1):
                _check_cancel(cancel_check)
                h, w = int(window.height), int(window.width)
                cols, rows = deform_window_source_xy(
                    dst_transform,
                    int(window.row_off),
                    int(window.col_off),
                    h,
                    w,
                    left,
                    top,
                    pixel_m,
                    lattice_step_px=lattice_step_px,
                )
                # Source pixel coordinates are measured from the outer corner;
                # array indices refer to pixel centers.
                cols = cols - 0.5
                rows = rows - 0.5
                col_min = int(np.floor(np.min(cols))) - 1
                row_min = int(np.floor(np.min(rows))) - 1
                col_max = int(np.ceil(np.max(cols))) + 1
                row_max = int(np.ceil(np.max(rows))) + 1
                col_min = max(col_min, 0)
                row_min = max(row_min, 0)
                col_max = min(col_max, src_width)
                row_max = min(row_max, src_height)
                if col_max <= col_min or row_max <= row_min:
                    sampled = np.zeros((3, h, w), dtype=np.uint8)
                else:
                    src_win = Window(
                        col_min, row_min, col_max - col_min, row_max - row_min
                    )
                    chunk = src.read(window=src_win)
                    if resampling == 'nearest':
                        nearest_c = np.clip(np.rint(cols - col_min), 0, chunk.shape[2] - 1).astype(np.int32)
                        nearest_r = np.clip(np.rint(rows - row_min), 0, chunk.shape[1] - 1).astype(np.int32)
                        sampled = chunk[:, nearest_r, nearest_c]
                        valid = ((cols >= -0.5) & (rows >= -0.5)
                                 & (cols < src_width - 0.5) & (rows < src_height - 0.5))
                        sampled[:, ~valid] = 0
                    else:
                        sampled = bilinear_sample_rgb(
                            chunk, cols - col_min, rows - row_min
                        )
                dst.write(sampled, window=window)
                if progress_callback and (index == total or index % 8 == 0):
                    progress_callback(
                        70 + int(25 * index / total),
                        f'形变场重采样 {index}/{total}',
                    )
    return {
        'width': dst_width,
        'height': dst_height,
        'pixel_size_longitude_degrees': float(dst_transform.a),
        'pixel_size_latitude_degrees': float(abs(dst_transform.e)),
        'west': float(dst_transform.c),
        'north': float(dst_transform.f),
        'east': float(dst_transform.c + dst_width * dst_transform.a),
        'south': float(dst_transform.f + dst_height * dst_transform.e),
    }


def _write_tile_mosaic_staged(
    source_id,
    bbox_wgs84,
    zoom,
    out_path,
    version=None,
    fetcher=None,
    keep_native=False,
    allow_missing=False,
    resampling='bilinear',
    workers=DEFAULT_WORKERS,
    cancel_check=None,
    progress_callback=None,
    extra_manifest=None,
    cache_dir=None,
    lattice_step_px=LATTICE_STEP_PX,
):
    """下载 bbox 内瓦片并写出 EPSG:4326 GeoTIFF + 同名 JSON 清单。

    fetcher 可注入（测试用）；缺省走 TileFetcher。
    """
    spec = get_source(source_id)
    zmin, zmax = spec['zoom_range']
    zoom = int(zoom)
    if not (zmin <= zoom <= zmax):
        raise ValueError(f'{spec["label"]} 层级须在 {zmin}–{zmax}，收到 {zoom}')
    if spec['versioned'] and version is None:
        raise ValueError(f'{spec["label"]} 需要 version / 发布号')

    bbox_wgs84 = validate_lonlat_bbox(bbox_wgs84)
    index_bbox = download_lonlat_bbox(bbox_wgs84, source_id)
    tile_range = tile_range_for_bbox(index_bbox, zoom)
    deform = uses_gcj02_deformation(source_id, bbox_wgs84)
    src_crs = None if deform else CRS.from_epsg(3857)

    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    src_tmp = out_path.with_name(f'.{out_path.stem}.src.tif')
    provider = _as_provider(
        fetcher, source_id, version, cache_dir, workers, cancel_check
    )

    missing = []
    try:
        missing, src_width, src_height, mercator_bounds = write_source_mosaic(
            provider,
            zoom,
            tile_range,
            src_tmp,
            src_crs,
            workers=workers,
            allow_missing=allow_missing,
            cancel_check=cancel_check,
            progress_callback=progress_callback,
        )
        if deform:
            geometric_model = 'gcj02_deformation_field'
            info = resample_gcj02_deformation(
                src_tmp,
                out_path,
                zoom,
                resampling=resampling,
                lattice_step_px=lattice_step_px,
                cancel_check=cancel_check,
                progress_callback=progress_callback,
            )
        else:
            geometric_model = 'epsg3857_reproject'
            info = reproject_epsg3857_to_4326(
                src_tmp, out_path, resampling=resampling, cancel_check=cancel_check,
            )
        native_out = None
        if keep_native:
            native_out = native_path_for(out_path)
            native_crs = None if deform else CRS.from_epsg(3857)
            _copy_compressed(src_tmp, native_out, native_crs, cancel_check)
    finally:
        try:
            if src_tmp.exists():
                src_tmp.unlink()
        except OSError:
            pass

    left, bottom, right, top = mercator_bounds
    manifest = {
        'created_utc': datetime.now(timezone.utc).isoformat(),
        'source': source_id,
        'label': spec['label'],
        'license_note': spec['license_note'],
        'version': version,
        'wayback_id': version,
        'zoom': zoom,
        'tile_url_template': spec['url_template'],
        'requested_bbox_wgs84': {
            'west': bbox_wgs84[0],
            'south': bbox_wgs84[1],
            'east': bbox_wgs84[2],
            'north': bbox_wgs84[3],
        },
        'tile_range_xyz': {
            'x_min': tile_range[0],
            'y_min': tile_range[1],
            'x_max': tile_range[2],
            'y_max': tile_range[3],
        },
        'tile_count': (tile_range[2] - tile_range[0] + 1)
        * (tile_range[3] - tile_range[1] + 1),
        'source_width': src_width,
        'source_height': src_height,
        'mosaic_bounds_mercator': {
            'west': left,
            'south': bottom,
            'east': right,
            'north': top,
        },
        'native_grid': GCJ02_NATIVE_GRID if deform else EPSG3857_GRID,
        'geometric_model': geometric_model,
        'lattice_step_px': int(lattice_step_px) if deform else None,
        'resampling': resampling,
        'output_wgs84': info,
        'missing_tiles': missing,
        'keep_native': bool(keep_native),
        'native_path': str(native_out) if keep_native else None,
    }
    if extra_manifest:
        manifest.update(extra_manifest)
    manifest_path = out_path.with_suffix('.json')
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding='utf-8'
    )
    if progress_callback:
        progress_callback(100, '在线影像写出完成')
    return manifest


def _commit_products(products, cancel_check=None):
    """Rollback all replaced products when any member of a commit fails."""
    token = uuid.uuid4().hex
    backups = {}
    installed = []
    try:
        _check_cancel(cancel_check)
        for staged, target in products:
            if target.exists():
                backup = target.with_name(f'.{target.name}.{token}.backup')
                target.replace(backup)
                backups[target] = backup
            staged.replace(target)
            installed.append(target)
    except BaseException:
        rollback_errors = []
        for target in reversed(installed):
            try:
                target.unlink(missing_ok=True)
            except OSError as exc:
                rollback_errors.append(str(exc))
        for target, backup in backups.items():
            try:
                backup.replace(target)
            except OSError as exc:
                rollback_errors.append(f'{backup}: {exc}')
        if rollback_errors:
            raise RuntimeError('成品提交失败，部分备份需手动恢复：' + '; '.join(rollback_errors))
        raise
    else:
        for backup in backups.values():
            try:
                backup.unlink(missing_ok=True)
            except OSError:
                pass  # Keep an extra backup rather than invalidate committed output.


def write_tile_mosaic(
    source_id, bbox_wgs84, zoom, out_path, version=None, fetcher=None,
    keep_native=False, allow_missing=False, resampling='bilinear',
    workers=DEFAULT_WORKERS, cancel_check=None, progress_callback=None,
    extra_manifest=None, cache_dir=None, lattice_step_px=LATTICE_STEP_PX,
):
    """Stage a complete set before replacing any existing user product."""
    target = Path(out_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    stage = target.with_name(f'.{target.stem}.{uuid.uuid4().hex}.stage{target.suffix}')
    stage_native = native_path_for(stage)
    stage_json = stage.with_suffix('.json')
    source_temp = stage.with_name(f'.{stage.stem}.src.tif')
    try:
        manifest = _write_tile_mosaic_staged(
            source_id, bbox_wgs84, zoom, stage, version=version, fetcher=fetcher,
            keep_native=keep_native, allow_missing=allow_missing,
            resampling=resampling, workers=workers, cancel_check=cancel_check,
            progress_callback=(
                (lambda pct, msg: progress_callback(min(pct, 99), msg))
                if progress_callback else None
            ),
            extra_manifest=extra_manifest, cache_dir=cache_dir,
            lattice_step_px=lattice_step_px,
        )
        products = [(stage, target)]
        if keep_native:
            native_target = native_path_for(target)
            manifest['native_path'] = str(native_target)
            products.append((stage_native, native_target))
        stage_json.write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2), encoding='utf-8',
        )
        products.append((stage_json, target.with_suffix('.json')))
        _commit_products(products, cancel_check)
        if progress_callback:
            progress_callback(100, '在线影像写出完成')
        return manifest
    finally:
        for temporary in (stage, stage_native, stage_json, source_temp):
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass
