"""Central MODIS product catalog.

Dataset metadata and quality options are isolated here so product adjustments
do not affect request parsing or export orchestration.
"""

MODIS_PRODUCTS = {
    'vegetation': {
        'id': 'MODIS/061/MOD13Q1',
        'name': '植被指数 (MOD13Q1)',
        'native_period': '16 天',
        'scale': 250,
        'year_min': 2000,
        'year_max': 2026,
        'bands': {'NDVI': 'NDVI', 'EVI': 'EVI'},
        'default_bands': ['NDVI', 'EVI'],
        'aggregation': ['median', 'mean', 'max', 'min'],
        'qa_options': [
            {'value': 0, 'label': '最高质量'},
            {'value': 1, 'label': '可用但需检查'},
            {'value': 2, 'label': '雪/冰影响'},
            {'value': 3, 'label': '云影响'},
        ],
        'default_qa_values': [0, 1],
        'value_scale': 0.0001,
        'visualization': {'band': 'NDVI', 'min': -0.2, 'max': 0.9, 'palette': ['8b1a1a', 'f5e6a1', '72b043', '145a32']},
        # EVI 值域与 NDVI 不同，单独选 EVI 时用独立量程（EVI 典型 -0.2~0.8）
        'band_vis': {
            'NDVI': {'min': -0.2, 'max': 0.9, 'palette': ['8b1a1a', 'f5e6a1', '72b043', '145a32']},
            'EVI': {'min': -0.2, 'max': 0.8, 'palette': ['8b1a1a', 'f5e6a1', '72b043', '145a32']},
        },
    },
    'reflectance_nbar': {
        'id': 'MODIS/061/MCD43A4',
        'name': 'NBAR 多光谱反射率 (MCD43A4)',
        'native_period': '每日',
        'scale': 500,
        'year_min': 2000,
        'year_max': 2026,
        'bands': {
            'Nadir_Reflectance_Band1': 'Red',
            'Nadir_Reflectance_Band2': 'NIR',
            'Nadir_Reflectance_Band3': 'Blue',
            'Nadir_Reflectance_Band4': 'Green',
            'Nadir_Reflectance_Band5': 'SWIR1',
            'Nadir_Reflectance_Band6': 'SWIR2',
            'Nadir_Reflectance_Band7': 'SWIR3',
        },
        'default_bands': ['Red', 'Green', 'Blue', 'NIR', 'SWIR1', 'SWIR2', 'SWIR3'],
        'aggregation': ['median', 'mean', 'min'],
        'qa_options': [],
        'default_qa_values': [],
        'value_scale': 0.0001,
        'visualization': {'bands': ['Red', 'Green', 'Blue'], 'min': 0.0, 'max': 0.3},
    },
    'reflectance_surface': {
        'id': 'MODIS/061/MOD09A1',
        'name': '地表反射率 (MOD09A1)',
        'native_period': '8 天',
        'scale': 500,
        'year_min': 2000,
        'year_max': 2026,
        'bands': {
            'sur_refl_b01': 'Red',
            'sur_refl_b02': 'NIR',
            'sur_refl_b03': 'Blue',
            'sur_refl_b04': 'Green',
            'sur_refl_b05': 'SWIR1',
            'sur_refl_b06': 'SWIR2',
            'sur_refl_b07': 'SWIR3',
        },
        'default_bands': ['Red', 'Green', 'Blue', 'NIR', 'SWIR1', 'SWIR2', 'SWIR3'],
        'aggregation': ['median', 'mean', 'min'],
        'qa_options': [
            {'value': 0, 'label': '晴空'},
            {'value': 1, 'label': '多云'},
            {'value': 2, 'label': '混合云'},
            {'value': 3, 'label': '未设定'},
        ],
        'default_qa_values': [0],
        'value_scale': 0.0001,
        'visualization': {'bands': ['Red', 'Green', 'Blue'], 'min': 0.0, 'max': 0.3},
    },
    'lst': {
        'id': 'MODIS/061/MOD11A2',
        'name': '地表温度 (MOD11A2)',
        'native_period': '8 天',
        'scale': 1000,
        'year_min': 2000,
        'year_max': 2026,
        'bands': {'LST_Day_1km': 'LST_Day', 'LST_Night_1km': 'LST_Night'},
        'default_bands': ['LST_Day'],
        'aggregation': ['median', 'mean', 'min'],
        'qa_options': [
            {'value': 0, 'label': '高质量 LST'},
            {'value': 1, 'label': '其他质量 LST'},
            {'value': 2, 'label': '云影响'},
            {'value': 3, 'label': '未生成 LST'},
        ],
        'default_qa_values': [0, 1],
        'value_scale': 0.02,
        'value_offset': -273.15,
        'visualization': {'band': 'LST_Day', 'min': -10, 'max': 45, 'palette': ['313695', '74add1', 'ffffbf', 'f46d43', 'a50026']},
        'variants': {
            'terra': {'id': 'MODIS/061/MOD11A2', 'name': 'Terra'},
            'aqua': {'id': 'MODIS/061/MYD11A2', 'name': 'Aqua'},
        },
    },
    'et_pet': {
        'id': 'MODIS/061/MOD16A2GF',
        'name': '蒸散发与潜在蒸散发 (MOD16A2GF)',
        'native_period': '8 天',
        'scale': 500,
        'year_min': 2000,
        'year_max': 2025,
        'bands': {'ET': 'ET', 'PET': 'PET'},
        'default_bands': ['ET', 'PET'],
        'aggregation': ['sum', 'mean', 'min'],
        'qa_options': [],
        'default_qa_values': [],
        'value_scale': 0.1,
        'visualization': {'band': 'ET', 'min': 0, 'max': 80, 'palette': ['f7fbff', '6baed6', '08306b']},
        # PET 量程远大于 ET（潜在蒸散可到 200+ mm/8天），单独选 PET 时用独立量程
        'band_vis': {
            'ET': {'min': 0, 'max': 80, 'palette': ['f7fbff', '6baed6', '08306b']},
            'PET': {'min': 0, 'max': 200, 'palette': ['fff7ec', 'fdbb84', 'd7301f']},
        },
    },
    'gpp': {
        'id': 'MODIS/061/MOD17A2HGF',
        'name': '总初级生产力 (MOD17A2HGF)',
        'native_period': '8 天',
        'scale': 500,
        'year_min': 2000,
        'year_max': 2025,
        'bands': {'Gpp': 'GPP'},
        'default_bands': ['GPP'],
        'aggregation': ['sum', 'mean', 'min'],
        'qa_options': [
            {'value': 0, 'label': '优良观测'},
            {'value': 1, 'label': '其他观测'},
        ],
        'default_qa_values': [0],
        'value_scale': 0.0001,
        'visualization': {'band': 'GPP', 'min': 0, 'max': 15, 'palette': ['fff5eb', 'fdae6b', 'a63603']},
    },
    'chirps': {
        'id': 'UCSB-CHG/CHIRPS/PENTAD',
        'name': '降水 CHIRPS (5日)',
        'native_period': '5 日',
        'scale': 5566,
        'year_min': 1981,
        'year_max': 2026,
        'bands': {'precipitation': 'precipitation'},
        'default_bands': ['precipitation'],
        'aggregation': ['sum', 'mean', 'min'],
        'qa_options': [],
        'default_qa_values': [],
        'value_scale': 1,
        'family': 'climate',
        'visualization': {
            'band': 'precipitation',
            'min': 0,
            'max': 80,
            'palette': ['ffffff', '42a5f5', '1565c0', '0d47a1'],
        },
    },
}


def get_modis_product(product_key):
    try:
        return MODIS_PRODUCTS[product_key]
    except KeyError as exc:
        raise ValueError(f'不支持的 MODIS 产品: {product_key}') from exc


def public_modis_catalog():
    return [{
        'key': key,
        'id': product['id'],
        'name': product['name'],
        'native_period': product['native_period'],
        'scale': product['scale'],
        'year_min': product['year_min'],
        'year_max': product['year_max'],
        'bands': list(product['bands'].values()),
        'default_bands': product['default_bands'],
        'aggregation': product['aggregation'],
        'qa_options': product['qa_options'],
        'default_qa_values': product['default_qa_values'],
        'variants': product.get('variants', {}),
        'family': product.get('family', 'modis'),
    } for key, product in MODIS_PRODUCTS.items()]

