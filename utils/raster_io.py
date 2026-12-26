"""
落盘格式的唯一决策处：数据类型 + 压缩。

为什么单独一个模块
------------------
"用什么 dtype、压什么格式"原先散在 download_executor 里，写死成
`float32 + deflate`，而且指数导出那条链路还额外写死了 `×10000 → Int16`。
结果是：改一处压缩要翻三个函数，而 Int16 的 ×10000 对量程大于 3.2767 的
指数会静默截断（RVI/LST/SDWI 都中招）。

现在所有落盘行为都从这里走，且**压缩能力在运行时探测**——
ZSTD 需要 GDAL 编译进 libzstd，旧环境可能没有，探测不到就退回 DEFLATE，
绝不让用户拿到一个打不开的文件。

两种 dtype 的取舍
-----------------
| dtype   | 每像元 | 精度 | 说明 |
|---------|--------|------|------|
| float32 | 4 字节 | 完整 | 默认；到处都能读，拿来就能算 |
| int16   | 2 字节 | 绝对 1/scale | 体积约减半；配 predictor=2 的差分压缩率也更高 |

**没有 float16。** 曾经考虑过，两个硬伤：EE 端根本产不出半精度
（`toFloat` 是 32 位，没有 16 位的），而 GeoTIFF 的 Float16 要 GDAL ≥ 3.11
才支持、ArcGIS 多半读不了。要省一半体积就用 int16 定标，它更小、更通用。

int16 的定标系数由指数自身量程决定（见 download_executor._index_scale_for），
并且**同时写进文件名和 GeoTIFF 的 band scale 元数据** —— 用户不必去翻文档
才知道该除以多少。
"""

import logging
import os

# 压缩：统一 ZSTD。比 DEFLATE 同级别下更快、更小；GDAL ≥ 2.3 且编译进
# libzstd 时可用。探测不到就退回 DEFLATE（老 GDAL 一定有）。
PREFERRED_COMPRESS = 'zstd'
FALLBACK_COMPRESS = 'deflate'
ZSTD_LEVEL = 9

# predictor：整型用 2（水平差分），浮点用 3（浮点专用差分）。
# 用错会让压缩率变差甚至变大，所以按 dtype 选而不是写死。
_PREDICTOR_BY_KIND = {'int': 2, 'float': 3}

SUPPORTED_DTYPES = ('float32', 'int16')

_CAPS = None


def capabilities(force_refresh=False):
    """探测当前环境支持什么。结果缓存，进程内只探一次。

    返回 {'zstd': bool, 'gdal_version': str, 'error': str|None}
    """
    global _CAPS
    if _CAPS is not None and not force_refresh:
        return _CAPS

    caps = {'zstd': False, 'gdal_version': '', 'error': None}
    try:
        import numpy as np  # noqa: F401
        import rasterio

        caps['gdal_version'] = str(rasterio.__gdal_version__)
        # ZSTD：看 GDAL 编译进来的 GTiff 压缩方式列表
        try:
            from rasterio.enums import Compression
            caps['zstd'] = any(
                c.name.lower() == 'zstd' for c in Compression
            ) and _gdal_has_creation_option('COMPRESS', 'ZSTD')
        except Exception:
            caps['zstd'] = _gdal_has_creation_option('COMPRESS', 'ZSTD')
    except Exception as exc:
        caps['error'] = f'{type(exc).__name__}: {exc}'

    _CAPS = caps
    return caps


def _gdal_has_creation_option(option, value):
    """查 GTiff 驱动的 creation option 白名单里有没有这个值。"""
    try:
        from osgeo import gdal
        drv = gdal.GetDriverByName('GTiff')
        meta = drv.GetMetadataItem('DMD_CREATIONOPTIONLIST') or ''
        return f'value="{value}"' in meta or f"'{value}'" in meta or value in meta
    except Exception:
        # 没有 osgeo 也不代表不支持，交给上层的 try 写入来兜底
        return False


def resolve_dtype(requested, logger=None):
    """把请求的 dtype 落到这个环境**真的能写**的那个。

    目前 float32 / int16 到处都写得出来，所以这里只做兜底：认不出来的值
    退回 float32，而不是让 rasterio 在写文件那一刻抛异常 ——
    用户已经付出了下载时间，要的是数据，不是一个报错。
    """
    requested = (requested or 'float32').lower()
    if requested not in SUPPORTED_DTYPES:
        _log(logger, f'未知的输出类型 {requested}，按 float32 处理')
        return 'float32'
    return requested


def compression_profile(dtype, logger=None):
    """给 rasterio 的 profile 补上压缩相关字段。"""
    caps = capabilities()
    compress = PREFERRED_COMPRESS if caps['zstd'] else FALLBACK_COMPRESS
    if not caps['zstd']:
        _log(logger, f'当前 GDAL 未编译 ZSTD，本次用 {FALLBACK_COMPRESS.upper()} 压缩')
    kind = 'int' if str(dtype).startswith('int') or str(dtype).startswith('uint') else 'float'
    profile = {
        'compress': compress,
        'predictor': _PREDICTOR_BY_KIND[kind],
        'tiled': True,
        'blockxsize': 512,
        'blockysize': 512,
    }
    if compress == 'zstd':
        profile['zstd_level'] = ZSTD_LEVEL
    else:
        profile['zlevel'] = 6
    return profile


def repack_geotiff(tif_path, out_dtype, src_scale=1, nodata_out=-9999,
                   scale_factor_tag=None, logger=None):
    """把已下载的 GeoTIFF 按目标 dtype + 统一压缩重写一遍。

    Args:
        tif_path: 就地重写（先写 .tmp 再 os.replace，中途崩溃不会留半个文件）
        out_dtype: 'float32' / 'int16'
        src_scale: 源文件里的值需要 ÷ 这个数才是物理值（GEE 侧 ×scale 导出时用）
        nodata_out: 浮点输出的 NoData；整型输出固定用 -32768
        scale_factor_tag: 整型输出时写进 GeoTIFF 的 scale 元数据，
            让 QGIS / rasterio 能自己还原物理值

    实现要点（都是修过的坑）：
    * 写 .tmp 再原子替换，而不是原地以 'w' 重开同一路径 —— 后者一旦中途
      崩溃，原文件会被截断成 0 字节，而 saved_files 里已经记录了它。
    * 按窗口分块读写，不 src.read() 整幅入内存。
    * 处理**全部**波段，不只 band 1。
    """
    import numpy as np
    import rasterio

    out_dtype = resolve_dtype(out_dtype, logger=logger)
    tmp_path = tif_path + '.tmp'
    is_int_out = out_dtype.startswith('int')

    try:
        with rasterio.open(tif_path, 'r') as src:
            profile = src.profile.copy()
            src_nodata = src.nodata
            profile.update(dtype=out_dtype,
                           nodata=(-32768 if is_int_out else nodata_out))
            profile.update(compression_profile(out_dtype, logger=logger))
            # zlevel/zstd_level 二选一，别把上一次的残留带过去
            if 'zstd_level' in profile:
                profile.pop('zlevel', None)

            with rasterio.open(tmp_path, 'w', **profile) as dst:
                # 波段名要带过去 —— 多波段反射率栈丢了 Blue/Green/Red 的标注，
                # 用户在 QGIS 里就只剩 Band 1/2/3，得自己数
                try:
                    for band_index in range(1, src.count + 1):
                        name = (src.descriptions or [None] * src.count)[band_index - 1]
                        if name:
                            dst.set_band_description(band_index, name)
                except Exception:
                    pass

                if is_int_out and scale_factor_tag:
                    # GDAL 的 band scale：物理值 = 存储值 × scale。
                    # 写进去之后 QGIS 与 rasterio 能自己还原，用户不必记得 ÷10000。
                    dst.scales = [1.0 / scale_factor_tag] * src.count
                    dst.update_tags(SCALE_FACTOR=str(1.0 / scale_factor_tag))

                for band_index in range(1, src.count + 1):
                    for _, window in src.block_windows(band_index):
                        block = src.read(band_index, window=window)
                        valid_mask = src.read_masks(band_index, window=window)
                        values = block.astype(np.float32)
                        invalid = np.zeros(values.shape, dtype=bool)
                        invalid |= (valid_mask == 0)
                        if src_nodata is not None:
                            invalid |= (block == src_nodata)
                        invalid |= ~np.isfinite(values)
                        if src_scale and src_scale != 1:
                            values = values / float(src_scale)
                        if is_int_out:
                            values[invalid] = -32768
                            out = np.clip(values, -32768, 32767).astype(out_dtype)
                        else:
                            values[invalid] = nodata_out
                            out = values.astype(out_dtype)
                        dst.write(out, band_index, window=window)
        os.replace(tmp_path, tif_path)
    except Exception:
        try:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
        except OSError:
            pass
        raise


def describe():
    """给日志/前端用的一句话能力说明。"""
    caps = capabilities()
    if caps['error']:
        return f'栅格后处理不可用（{caps["error"]}），文件按 GEE 原样保存'
    bits = [f'GDAL {caps["gdal_version"] or "未知"}']
    bits.append('ZSTD ✓' if caps['zstd'] else 'ZSTD ✗（退 DEFLATE）')
    return '，'.join(bits)


def _log(logger, message):
    """没有传 logger 时走标准 logging，而不是 print。

    print 会直接混进 worker 的 stdout —— 那条流是启动器用来解析进度的，
    往里塞自由文本会让进度条读到垃圾。
    """
    if logger is not None:
        try:
            logger.info(message)
            return
        except Exception:
            pass
    logging.getLogger(__name__).info(message)

