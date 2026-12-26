"""Lossless class storage policy; continuous products keep their native type."""


def landcover_storage(config, coding='original'):
    classes = list(config.get('classes') or [])
    if config.get('product_kind') == 'terrain' or not classes:
        return {'dtype': 'native', 'nodata': None, 'bytes_per_pixel': None,
                'note': '保留连续数据原始精度'}
    if coding == 'remapped':
        classes = list(range(1, len(classes) + 1))
    low, high = min(classes), max(classes)
    if low > 0 and high <= 255:
        return {'dtype': 'uint8', 'nodata': 0, 'bytes_per_pixel': 1,
                'note': '无损整数分类，原始类别值保持不变'}
    if low >= -32767 and high <= 32767:
        return {'dtype': 'int16', 'nodata': -32768, 'bytes_per_pixel': 2,
                'note': '保留有效 0 类别，独立 NoData=-32768'}
    return {'dtype': 'native', 'nodata': None, 'bytes_per_pixel': None,
            'note': '分类范围超出紧凑类型，保留源类型'}


def prepare_landcover_export(image, config, coding='original'):
    storage = landcover_storage(config, coding)
    if storage['dtype'] == 'uint8':
        image = image.toUint8()
    elif storage['dtype'] == 'int16':
        image = image.toInt16()
    return image, storage
