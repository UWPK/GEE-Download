"""
性能优化工具

核心思路：把多次 getInfo() 合并成一次 ee.Dictionary(...).getInfo()。
GEE 的每次 getInfo() 都是一个网络往返，逐景查询是最常见的性能陷阱。

**重要约定：本模块的方法都会触发 getInfo()，因此绝不可在 .map() 内部调用。**
"""

from typing import Dict, List

import ee


class BatchOperations:
    """批量操作优化"""

    @staticmethod
    def get_image_info(image: ee.Image, fields: List[str] = None,
                       include_bands: bool = True) -> Dict:
        """一次请求获取单景影像的波段和属性。"""
        fields = fields or []
        payload = {}
        if include_bands:
            payload['bands'] = image.bandNames()
        if fields:
            payload['properties'] = image.toDictionary(fields)
        info = ee.Dictionary(payload).getInfo()
        return {
            'bands': info.get('bands', []) or [],
            'properties': info.get('properties', {}) or {}
        }

    @staticmethod
    def _collection_summary(collection: ee.ImageCollection, size_key: str) -> Dict:
        """
        一次请求拿到集合的大小、首景波段名、label 列表。

        get_collection_info 与 prepare_download_info 此前是两份**完全相同**的
        实现，只有返回 key 是 'size' 还是 'count' 的差别，这里统一为一个内部
        方法，两个公开入口只做键名转换。
        """
        size = collection.size()
        band_names = ee.List(ee.Algorithms.If(
            size.gt(0),
            ee.Image(collection.first()).bandNames(),
            ee.List([])
        ))
        # aggregate_array 会跳过缺属性的影像，导致 labels 与 toList 错位。
        # 逐景 get('label') 保留空槽，下载端再用序号回填。
        img_list = collection.toList(size)
        labels = ee.List(ee.Algorithms.If(
            size.gt(0),
            ee.List.sequence(0, size.subtract(1)).map(
                lambda i: ee.Image(img_list.get(i)).get('label')
            ),
            ee.List([])
        ))

        info = ee.Dictionary({
            size_key: size,
            'bands': band_names,
            'labels': labels,
        }).getInfo()

        return {
            size_key: info.get(size_key, 0) or 0,
            'bands': info.get('bands', []) or [],
            'labels': info.get('labels', []) or [],
        }

    @staticmethod
    def get_collection_info(collection: ee.ImageCollection) -> Dict:
        """批量获取集合信息（size / bands / labels）。"""
        return BatchOperations._collection_summary(collection, 'size')

    @staticmethod
    def prepare_download_info(collection: ee.ImageCollection) -> Dict:
        """下载前的集合信息。与 get_collection_info 相同，并带 count=size 别名。"""
        info = BatchOperations.get_collection_info(collection)
        info['count'] = info.get('size', 0)
        return info

    @staticmethod
    def get_collection_listing(collection: ee.ImageCollection, fields: List[str],
                              limit: int = 100) -> Dict:
        """一次请求返回总数和影像属性列表。"""
        limited = collection.limit(limit)
        img_list = limited.toList(limit)

        def get_props(img):
            return ee.Image(img).toDictionary(fields)

        info = ee.Dictionary({
            'count': collection.size(),
            'items': ee.List(img_list.map(get_props))
        }).getInfo()

        return {
            'count': info.get('count', 0),
            'items': info.get('items', []) or []
        }

    @staticmethod
    def get_geometry_preview(geometry: ee.Geometry, max_error: int = 1) -> Dict:
        """一次请求获取几何和中心点。"""
        return ee.Dictionary({
            'geojson': geometry,
            'centroid': geometry.centroid(max_error).coordinates()
        }).getInfo()
