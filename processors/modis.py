"""MODIS collection preparation and temporal compositing."""

from datetime import timedelta

import ee

from services.modis_catalog import get_modis_product
from services.time_window_service import build_time_windows


class MODISProcessor:
    def get_product(self, product_key):
        return get_modis_product(product_key)

    def _source_id(self, product, variant):
        variants = product.get('variants') or {}
        if variants:
            return variants.get(variant or 'terra', variants['terra'])['id']
        return product['id']

    @staticmethod
    def _selected_quality_mask(qa_image, values):
        if not values:
            return ee.Image.constant(1)
        mask = ee.Image.constant(0)
        for value in values:
            mask = mask.Or(qa_image.eq(value))
        return mask

    def _mask_and_normalize(self, image, product_key, product, qa_values):
        image = ee.Image(image)
        source_bands = list(product['bands'].keys())
        target_bands = list(product['bands'].values())
        output = image.select(source_bands, target_bands)

        if qa_values:
            if product_key == 'vegetation':
                output = output.updateMask(self._selected_quality_mask(image.select('SummaryQA'), qa_values))
            elif product_key == 'reflectance_surface':
                cloud_state = image.select('StateQA').bitwiseAnd(3)
                output = output.updateMask(self._selected_quality_mask(cloud_state, qa_values))
            elif product_key == 'lst':
                parts = []
                if 'LST_Day' in target_bands:
                    day = output.select('LST_Day').updateMask(
                        self._selected_quality_mask(image.select('QC_Day').bitwiseAnd(3), qa_values)
                    )
                    parts.append(day)
                if 'LST_Night' in target_bands:
                    night = output.select('LST_Night').updateMask(
                        self._selected_quality_mask(image.select('QC_Night').bitwiseAnd(3), qa_values)
                    )
                    parts.append(night)
                output = ee.Image.cat(parts)
            elif product_key == 'gpp':
                # Psn_QC 的 MODLAND QA 只占 bit 0（0=优良/1=其他），必须先取位
                # 再比较：整字节 eq 会把"云状态位置位的好观测"整块掩掉；
                # &3 又会把 bit 1 的 SENSOR 位混进来，Aqua 观测会被误判。
                output = output.updateMask(
                    self._selected_quality_mask(image.select('Psn_QC').bitwiseAnd(1), qa_values)
                )

        scale = product.get('value_scale', 1)
        offset = product.get('value_offset', 0)
        if scale != 1 or offset:
            output = output.multiply(scale).add(offset)
        return ee.Image(output.copyProperties(image, ['system:time_start', 'system:index']))

    def get_collection(self, params, roi):
        product = self.get_product(params['product'])
        return (
            ee.ImageCollection(self._source_id(product, params.get('variant')))
            .filterDate(params['filter_start'], params['filter_end'])
            .filterBounds(roi)
            .map(lambda image: self._mask_and_normalize(
                image, params['product'], product, params['qa_values']
            ))
        )

    @staticmethod
    def _aggregate(collection, method):
        if method == 'median':
            return collection.median()
        if method == 'mean':
            return collection.mean()
        if method == 'max':
            return collection.max()
        if method == 'min':
            return collection.min()
        if method == 'sum':
            return collection.sum()
        raise ValueError(f'不支持的 MODIS 合成方法: {method}')

    def composite(self, collection, params, roi):
        windows = build_time_windows(params)
        if params['time_granularity'] == '原始时相':
            return collection.sort('system:time_start')

        images = []
        for start, inclusive_end, label in windows:
            end_exclusive = inclusive_end + timedelta(days=1)
            subset = collection.filterDate(start.isoformat(), end_exclusive.isoformat())
            image = self._aggregate(subset, params['composite_method'])
            image = ee.Image(image).clip(roi).set({
                'label': label,
                'system:time_start': ee.Date(start.isoformat()).millis(),
                'band_count': ee.Image(image).bandNames().size(),
            })
            images.append(image)

        return ee.ImageCollection.fromImages(images).filter(ee.Filter.gt('band_count', 0))

    def visualization(self, product_key, bands):
        product = self.get_product(product_key)
        vis = dict(product.get('visualization') or {})
        # 真彩色产品：三个 RGB 波段都选时按反射率配色
        if len(bands) >= 3 and all(band in bands for band in ('Red', 'Green', 'Blue')):
            vis['bands'] = ['Red', 'Green', 'Blue']
            return vis
        # 单波段：若该波段有独立量程（如 EVI/PET 与默认波段的量程不同）就用它，
        # 否则沿用产品默认 vis。原实现一律套默认 vis —— EVI 被 NDVI 的 -0.2~0.9
        # 拉伸、PET 被 ET 的 0~80 截断，都会偏色/过曝。
        band_vis = product.get('band_vis') or {}
        first = bands[0] if bands else None
        if first and first in band_vis:
            vis = dict(vis)
            vis.update(band_vis[first])
        vis['bands'] = [first] if first else vis.get('bands', vis.get('band'))
        return vis

