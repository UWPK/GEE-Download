"""Preview cache, layer specs, and timeseries analysis preparation.

Extracted from timeseries_routes so the orchestration can be unit-tested
without standing up Flask closures.
"""

import json
import threading
from datetime import datetime, timezone

import ee

from processors.base import SatelliteProcessor
from services.collection_ids import image_id_from_props
from services.roi_service import leaflet_bounds
from utils.exceptions import GEEDataNotFoundError, GEEException, GEEProcessError, ROIError
from utils.performance import BatchOperations


class PreviewCache:
    """Bounded LRU-ish cache shared by timeseries and MODIS preview routes."""

    def __init__(self, max_size=6):
        self._data = {}
        self._order = []
        self._max_size = max_size
        self._lock = threading.Lock()

    def get(self, key, default=None):
        with self._lock:
            if key not in self._data:
                return default
            if key in self._order:
                self._order.remove(key)
            self._order.append(key)
            return self._data[key]

    def store(self, key, value):
        with self._lock:
            self._data[key] = value
            if key in self._order:
                self._order.remove(key)
            self._order.append(key)
            while len(self._order) > self._max_size:
                expired_key = self._order.pop(0)
                self._data.pop(expired_key, None)

    def __contains__(self, key):
        with self._lock:
            return key in self._data

    def __len__(self):
        with self._lock:
            return len(self._data)


TIMESERIES_CACHE = PreviewCache(max_size=6)


def build_analysis_key(payload):
    return json.dumps(payload or {}, sort_keys=True, ensure_ascii=False)


def build_layer_specs(count, labels, is_multi_year, load_rgb, has_rgb, available_indices,
                      load_vv=False, load_vh=False):
    specs = []
    order_index = 0

    for time_index in range(count):
        label = f" ({labels[time_index]})" if time_index < len(labels) and labels[time_index] else (f" ({time_index + 1})" if not is_multi_year else '')
        if load_rgb and has_rgb:
            specs.append({
                'kind': 'rgb',
                'layerGroup': 'timeseries',
                'name': f'真彩色{label}',
                'timeIndex': time_index,
                'orderIndex': order_index
            })
            order_index += 1

        if load_vv:
            specs.append({
                'kind': 'vv',
                'layerGroup': 'timeseries',
                'name': f'VV{label}',
                'timeIndex': time_index,
                'orderIndex': order_index
            })
            order_index += 1
        if load_vh:
            specs.append({
                'kind': 'vh',
                'layerGroup': 'timeseries',
                'name': f'VH{label}',
                'timeIndex': time_index,
                'orderIndex': order_index
            })
            order_index += 1

        for idx in available_indices:
            specs.append({
                'kind': 'index',
                'layerGroup': 'timeseries',
                'index': idx,
                'name': f'{idx}{label}',
                'timeIndex': time_index,
                'orderIndex': order_index
            })
            order_index += 1

    return specs


def materialize_optical_layers(final_collection, layer_specs, processor, rgb_vis_params=None,
                               logger=None):
    layers = []
    image_cache = {}
    rgb_vis_params = rgb_vis_params or {'min': 0, 'max': 0.3, 'bands': ['Red', 'Green', 'Blue']}

    for spec in layer_specs:
        time_index = spec['timeIndex']
        if time_index not in image_cache:
            image_cache[time_index] = ee.Image(final_collection.toList(1, time_index).get(0))
        img = image_cache[time_index]

        try:
            if spec['kind'] == 'rgb':
                map_id = img.getMapId(rgb_vis_params)
            elif spec['kind'] in ('vv', 'vh'):
                band = 'VV' if spec['kind'] == 'vv' else 'VH'
                map_id = img.select(band).getMapId(processor.VIS_PARAMS[band])
            else:
                map_id = img.select(spec['index']).getMapId(processor.VIS_PARAMS[spec['index']])

            layers.append({
                'name': spec['name'],
                'url': map_id['tile_fetcher'].url_format,
                'kind': spec['kind'],
                'layerGroup': spec.get('layerGroup', 'timeseries'),
                'timeIndex': spec['timeIndex'],
                'orderIndex': spec['orderIndex']
            })
        except Exception as exc:
            if logger:
                logger.error(f"生成图层失败 {spec['name']}: {str(exc)}")

    return layers


def build_images_info(collection, limit=200):
    images_info = []
    listing = BatchOperations.get_collection_listing(
        collection.sort('system:time_start', False),
        [
            'system:time_start',
            'system:id',
            'system:index',
            'CLOUD_COVER',
            'CLOUD_COVERAGE',
            'CLOUDY_PIXEL_PERCENTAGE',
            'PRODUCT_ID',
            'PRODUCT_URI',
            'LANDSAT_PRODUCT_ID',
            'data_source',
            'sensor_id',
            'hls_source'
        ],
        limit=limit
    )
    for props in listing.get('items', []):
        ts = props.get('system:time_start', 0)
        image_id = image_id_from_props(props)
        cloud = props.get('CLOUDY_PIXEL_PERCENTAGE')
        if cloud is None:
            cloud = props.get('CLOUD_COVER')
        if cloud is None:
            cloud = props.get('CLOUD_COVERAGE')
        if cloud is None:
            cloud = 0
        images_info.append({
            'id': image_id,
            'date': datetime.fromtimestamp(ts / 1000, timezone.utc).strftime('%Y-%m-%d') if ts else '',
            'cloud': round(float(cloud), 2) if cloud else 0,
            'pid': (
                props.get('PRODUCT_ID')
                or props.get('PRODUCT_URI')
                or props.get('LANDSAT_PRODUCT_ID')
                or (image_id.split('/')[-1] if image_id else 'Unknown')
            )
        })
    return images_info


def load_timeseries_inputs(roi_data, params_data, deps, processor=None):
    """Shared parse → validate → ROI → collection for preview, download, index calc."""
    processor = processor or deps['processor']
    params = deps['parse_params'](params_data)
    deps['validate_params'](params)
    roi_obj = deps['get_roi_object'](roi_data, processor, logger=deps.get('logger'))
    if not roi_obj:
        raise ROIError('ROI无效')
    roi = roi_obj.geometry()
    collection = deps['get_collection'](processor, params, roi, logger=deps.get('logger'))
    return processor, params, roi, collection


def prepare_analysis_result(data, processor, deps):
    try:
        processor, params, roi, collection = load_timeseries_inputs(
            data, data, deps, processor=processor
        )
        if not collection:
            raise GEEDataNotFoundError(f"数据源 {params['data_source']} 获取失败")
    except GEEException:
        raise
    except Exception as exc:
        raise GEEProcessError(f'获取数据集合失败: {str(exc)}') from exc

    try:
        selected_indices = params.get('indices', []) or []
        available_source_bands = SatelliteProcessor.produced_bands(
            params.get('data_source'), polarization=params.get('s1_polarization')
        )
        skipped_indices = SatelliteProcessor.unsupported_indices(
            selected_indices, available_source_bands, params.get('data_source')
        )
        if skipped_indices:
            logger = deps.get('logger')
            if logger:
                logger.warning(
                    '以下指数在数据源 %s 下不可计算，已跳过: %s',
                    params.get('data_source'), skipped_indices
                )
        precompute_indices = SatelliteProcessor.supported_indices(
            selected_indices, available_source_bands, params.get('data_source')
        )
        analysis_collection = processor.prepare_collection_for_indices(
            collection, roi, precompute_indices,
            data_source=params.get('data_source'),
            available_bands=available_source_bands,
        )
        composite_img, indexed_col, time_slices = processor.composite_time_series(
            analysis_collection, params['start_year'], params['end_year'],
            params['start_month'], params['end_month'], roi,
            method=params['composite_method'], **({'bap_params': params} if 'bap' in params else {}), time_granularity=params['time_granularity'],
            is_continuous=params['is_continuous'], year_step=params.get('year_step', 1),
            data_source=params.get('data_source'), available_bands=available_source_bands,
        )
    except GEEException:
        raise
    except Exception as exc:
        raise GEEProcessError(f'时序合成失败: {str(exc)}') from exc

    final_collection = None
    is_multi_year = (params['time_granularity'] == '多年合成')

    try:
        calc_indices = precompute_indices
        index_options = {
            'selected_indices': calc_indices,
            'available_bands': available_source_bands,
            'data_source': params.get('data_source'),
        }
        if is_multi_year:
            if composite_img:
                final_image = (
                    processor.calculate_indices(composite_img, roi, index_options)
                    if calc_indices else composite_img
                )
                final_collection = ee.ImageCollection([final_image])
        else:
            if indexed_col:
                final_collection = (
                    indexed_col.map(lambda img: processor.calculate_indices(img, roi, index_options))
                    if calc_indices else indexed_col
                )

        collection_info = BatchOperations.get_collection_info(final_collection) if final_collection else {'size': 0, 'bands': [], 'labels': []}
        if not final_collection or collection_info.get('size', 0) == 0:
            raise GEEDataNotFoundError('未生成有效影像')
    except GEEException:
        raise
    except Exception as exc:
        raise GEEProcessError(f'计算指数失败: {str(exc)}') from exc

    available_bands = collection_info.get('bands', []) or []
    labels = collection_info.get('labels', []) or []
    count = collection_info.get('size', 0)
    data_source = params.get('data_source', '')
    is_sentinel1 = data_source == 'Sentinel-1'

    has_rgb = False
    if not is_sentinel1:
        rgb_bands = ['Red', 'Green', 'Blue']
        has_rgb = all(b in available_bands for b in rgb_bands)

    available_indices = [idx for idx in params['indices'] if idx in available_bands and idx in processor.VIS_PARAMS]

    load_rgb = data.get('load_rgb', True)
    load_vv = data.get('load_vv', False) if is_sentinel1 else False
    load_vh = data.get('load_vh', False) if is_sentinel1 else False

    if is_sentinel1 and not available_indices and not load_vv and not load_vh:
        load_vv = load_vh = True

    layer_specs = build_layer_specs(
        count, labels, is_multi_year, load_rgb, has_rgb,
        available_indices, load_vv, load_vh,
    )

    if is_sentinel1:
        rgb_vis_params = {'min': -25, 'max': -5, 'bands': ['VV']}
    elif params['data_source'] in ['HLSL30', 'HLSS30', 'HLS融合']:
        rgb_vis_params = {'min': 0.02, 'max': 0.18, 'bands': ['Red', 'Green', 'Blue'], 'gamma': 1.4}
    else:
        rgb_vis_params = {'min': 0, 'max': 0.3, 'bands': ['Red', 'Green', 'Blue']}

    images_info = []
    if data.get('list_images'):
        try:
            images_info = build_images_info(collection)
        except Exception as exc:
            logger = deps.get('logger')
            if logger:
                logger.warning(f'Failed to build source image list: {exc}')

    config_cls = deps.get('config_cls')
    scale = 30
    if config_cls is not None:
        scale = config_cls.get_scale(params.get('data_source'))

    return {
        'final_collection': final_collection,
        'layer_specs': layer_specs,
        'images_info': images_info,
        'rgb_vis_params': rgb_vis_params,
        'roi': roi,
        'bounds': leaflet_bounds([roi])[0],
        'params': params,
        'available_bands': available_bands,
        'labels': labels,
        'image_count': count,
        'scale': scale,
    }
