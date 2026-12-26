"""Single ROI resolver for every download / preview path.

Request dict → object with .geometry() / optional FeatureCollection.
Validation lives here only: empty admin raises, shapefile is make_valid +
empty-FC checked, GEE assets do not fall back to Feature/Geometry, GeoJSON
is accepted on every path (including landcover).
"""

import copy
import json
import logging
import math
import threading
import time
from collections import OrderedDict
from pathlib import Path

import ee

from constants import COUNTY_ASSET_ID
from utils.exceptions import ROIError, ValidationError


LOCAL_ROI_MAX_BYTES = 8 * 1024 * 1024
LOCAL_ROI_CACHE_SIZE = 4
_local_roi_cache = OrderedDict()
_local_roi_lock = threading.RLock()
_logger = logging.getLogger(__name__)


def leaflet_bounds(geometries):
    """Evaluate small geometry bounds together; missing metadata never blocks preview."""
    result = [None] * len(geometries)
    try:
        indexes = [i for i, geometry in enumerate(geometries) if geometry is not None]
        if not indexes:
            return result
        coords = ee.List([geometries[i].bounds(1).coordinates() for i in indexes]).getInfo()
        for i, rings in zip(indexes, coords):
            try:
                points = rings[0]
                xs, ys = zip(*[(float(p[0]), float(p[1])) for p in points])
                west, east, south, north = min(xs), max(xs), min(ys), max(ys)
                if (all(math.isfinite(v) for v in (west, east, south, north))
                        and -180 <= west < east <= 180 and -90 <= south < north <= 90):
                    result[i] = [[south, west], [north, east]]
            except (TypeError, ValueError, IndexError):
                continue
    except Exception:
        pass
    return result

def _local_roi_key(shp_path):
    path = Path(shp_path).resolve()
    if not path.is_file():
        raise ROIError(f"本地 Shapefile 不存在: {shp_path}")
    # All existing same-stem sidecars participate, including upper-case extensions.
    sidecars = sorted(
        (p.name, p.stat().st_mtime_ns, p.stat().st_size)
        for p in path.parent.iterdir()
        if p.is_file() and p.stem.casefold() == path.stem.casefold()
    )
    return str(path), tuple(sidecars)


def _read_local_roi(shp_path):
    """Cache plain geometry only; never cache account/project-bound EE objects."""
    started = time.monotonic()
    key = _local_roi_key(shp_path)
    with _local_roi_lock:
        if key in _local_roi_cache:
            _local_roi_cache.move_to_end(key)
            return copy.deepcopy(_local_roi_cache[key])
    try:
        import geopandas as gpd
        from shapely import force_2d, make_valid
        from shapely.geometry import mapping
    except Exception as exc:
        raise ROIError(f"geopandas 不可用（需要安装或修复依赖）: {exc}") from exc

    gdf = gpd.read_file(shp_path, columns=[])
    if gdf.crs is None:
        gdf = gdf.set_crs(epsg=4326)
    else:
        gdf = gdf.to_crs(epsg=4326)
    geometries = []
    for geom in gdf.geometry:
        if geom is None or geom.is_empty:
            continue
        geom = force_2d(geom)
        if not geom.is_valid:
            geom = make_valid(geom)
        if not geom.is_empty:
            geometries.append(mapping(geom))
    if not geometries:
        raise ROIError("Shapefile 中没有有效的几何体")
    # Keep per-feature geometries intact: no union, simplification or precision loss.
    payload = {'geometries': geometries}
    size = len(json.dumps(payload, separators=(',', ':'), allow_nan=False).encode('utf-8'))
    if size > LOCAL_ROI_MAX_BYTES:
        raise ROIError(
            f"ROI 几何约 {size / 1048576:.1f} MiB，超过本地安全预算 8 MiB。"
            "请将矢量上传为 GEE Table Asset 并填写 Asset ID，或自行简化副本后重试；"
            "程序保留原始边界，不自动简化。"
        )
    # File changes during reading must not populate a cache for an outdated key.
    if _local_roi_key(shp_path) == key:
        with _local_roi_lock:
            for old in list(_local_roi_cache):
                if old[0] == key[0]:
                    _local_roi_cache.pop(old)
            _local_roi_cache[key] = payload
            while len(_local_roi_cache) > LOCAL_ROI_CACHE_SIZE:
                _local_roi_cache.popitem(last=False)
    _logger.info("本地 ROI 准备：%d 要素，几何 %.2f MiB，耗时 %.3fs",
                 len(geometries), size / 1048576, time.monotonic() - started)
    return copy.deepcopy(payload)


def _literal_geojson(roi):
    """Public EE API serializes literal geometries without a compute request."""
    try:
        result = roi.toGeoJSON()
        if isinstance(result, dict) and (
                result.get('coordinates') is not None or result.get('geometries') is not None):
            return result
    except Exception:
        pass
    return None


def _local_roi_geometry(geometries):
    if len(geometries) == 1:
        geojson = geometries[0]
    else:
        geojson = {'type': 'GeometryCollection', 'geometries': geometries}
    return ee.Geometry(geojson, geodesic=True)


def county_collection():
    return ee.FeatureCollection(COUNTY_ASSET_ID)


def feature_from_geojson(geojson):
    """Accept a bare geometry, Feature, or FeatureCollection."""
    if not isinstance(geojson, dict):
        raise ValidationError("GeoJSON 无效")
    geo_type = geojson.get("type")
    if geo_type == "FeatureCollection":
        features = geojson.get("features") or []
        if not features:
            raise ValidationError("GeoJSON FeatureCollection 为空")
        return ee.FeatureCollection([
            ee.Feature(feat.get("geometry") if isinstance(feat, dict) and feat.get("type") == "Feature" else feat)
            for feat in features
        ])
    if geo_type == "Feature":
        geom = geojson.get("geometry")
        if not geom:
            raise ValidationError("GeoJSON Feature 缺少 geometry")
        return ee.Feature(geom)
    if geojson.get("coordinates") is not None:
        return ee.Feature(geojson)
    raise ValidationError("无法识别的 GeoJSON")


def index_roi_geometry(roi_data):
    """指数预览与导出使用同一几何，保留多要素范围。"""
    if not roi_data:
        return None
    if isinstance(roi_data, dict):
        if roi_data.get('type') == 'FeatureCollection':
            features = roi_data.get('features') or []
            if not features:
                return None
            if not isinstance(features, list) or not all(isinstance(f, dict) and f.get('geometry') for f in features):
                raise ValidationError('GeoJSON 要素缺少有效 geometry')
            if len(features) > 1:
                return ee.FeatureCollection([ee.Feature(ee.Geometry(f['geometry'])) for f in features]).geometry()
            roi_data = features[0]['geometry']
        if roi_data.get('type') == 'Feature':
            roi_data = roi_data.get('geometry')
            if not roi_data:
                raise ValidationError('GeoJSON Feature 缺少 geometry')
    return ee.Geometry(roi_data)


def to_roi_geojson(roi, logger=None):
    """Convert ee.Geometry to GeoJSON geometry dict."""
    local = _literal_geojson(roi)
    if local is not None:
        return local
    try:
        info = roi.getInfo()
        if isinstance(info, dict):
            if info.get("type") and (info.get("coordinates") is not None or info.get("geometries") is not None):
                return info
            geom = info.get("geometry")
            if isinstance(geom, dict) and geom.get("type") and geom.get("coordinates") is not None:
                return geom
    except Exception as exc:
        if logger:
            logger.warning(f"ROI GeoJSON 转换失败，将跳过 cutline 裁剪: {exc}")
    return None


def extract_region_name(data):
    data = data or {}
    if data.get("county"):
        return data["county"]
    if data.get("city"):
        return data["city"]
    if data.get("province"):
        return data["province"]
    if data.get("asset_id"):
        return data["asset_id"].split("/")[-1]
    if data.get("local_shp"):
        return Path(data["local_shp"]).stem
    return "Region"


def filter_admin_collection(county_data, province=None, city=None, county=None):
    """Filter the county FeatureCollection. Empty admin args raise."""
    province = (province or "").strip()
    city = (city or "").strip()
    county = (county or "").strip()
    if not any([province, city, county]):
        raise ValidationError("请至少提供省/市/县中的一项作为研究区域")

    filtered = county_data
    if county:
        filtered = filtered.filter(ee.Filter.eq("County", county))
        if city:
            filtered = filtered.filter(ee.Filter.eq("City", city))
        elif province:
            filtered = filtered.filter(ee.Filter.eq("Province", province))
    elif city:
        filtered = filtered.filter(ee.Filter.eq("City", city))
        if province:
            filtered = filtered.filter(ee.Filter.eq("Province", province))
    else:
        filtered = filtered.filter(ee.Filter.eq("Province", province))
    return filtered


def load_local_shp_collection(shp_path):
    """Read a local shapefile into a non-empty ee.FeatureCollection.

    Combines GEEProcessor's make_valid/force_2d with LandCoverProcessor's
    empty-FC check so both paths share one implementation.
    """
    payload = _read_local_roi(shp_path)
    return ee.FeatureCollection([
        ee.Feature(ee.Geometry(geometry, geodesic=True))
        for geometry in payload['geometries']
    ])


def load_asset_collection(asset_id, validate_size=False):
    """Load a GEE FeatureCollection asset.

    ee.FeatureCollection(asset_id) is lazy — a missing asset does not raise
    here. The old Feature/Geometry fallback was therefore unreachable and is
    not reimplemented. Optional size().getInfo() is for request-time validation.
    """
    if not asset_id:
        raise ROIError("资产 ID 不能为空")
    try:
        fc = ee.FeatureCollection(asset_id)
        if validate_size:
            size = fc.size().getInfo()
            if size == 0:
                raise ROIError(f"GEE 资产无有效要素: {asset_id}")
    except ROIError:
        raise
    except Exception as exc:
        if validate_size:
            raise ROIError(f"GEE 资产无法读取: {asset_id}") from exc
        raise
    return fc


def validate_roi_geometry(roi, source_desc=None, require_area=False):
    """Reject None / Empty / (optionally) zero-area geometries."""
    label = f"（{source_desc}）" if source_desc else ""
    if roi is None:
        raise ROIError(f"研究区域无效{label}：无法解析几何")
    local = _literal_geojson(roi)
    if local is not None:
        from shapely.geometry import shape
        geometry = shape(local)
        if geometry.is_empty:
            raise ROIError(f"研究区域无效{label}：几何为空")
        if require_area and geometry.area == 0:
            raise ROIError(f"研究区域无效{label}：几何面积为 0")
        return roi
    try:
        geom_type = roi.type().getInfo()
    except Exception as exc:
        raise ROIError(f"研究区域无效{label}：几何类型解析异常") from exc
    if geom_type == "Empty":
        raise ROIError(f"研究区域无效{label}：几何为空（请检查 Shapefile 或资产是否有效）")
    if require_area:
        try:
            area = roi.area(1).getInfo()
        except Exception:
            area = None
        if area is not None and area == 0:
            raise ROIError(f"研究区域无效{label}：几何面积为 0")
    return roi


class ResolvedROI:
    """Duck-type compatible with ee.FeatureCollection / Feature (.geometry())."""

    def __init__(self, collection=None, geometry=None, name="Region"):
        self.collection = collection
        self._geometry = geometry
        self.name = name

    def geometry(self):
        if self._geometry is not None:
            return self._geometry
        if self.collection is not None:
            return self.collection.geometry()
        return None


def resolve_roi(data, logger=None, validate_geometry=True, require_area=False):
    """Parse a request dict into a ResolvedROI. Does not use processor methods."""
    data = data or {}
    has_geojson = bool(data.get("use_geojson") and data.get("geojson"))
    asset_id = (data.get("asset_id") or "").strip()
    local_shp = (data.get("local_shp") or "").strip()
    province = (data.get("province") or "").strip()
    city = (data.get("city") or "").strip()
    county = (data.get("county") or "").strip()

    if not any([has_geojson, asset_id, local_shp, province, city, county]):
        raise ValidationError(
            "请提供 ROI（省/市/县、资产ID、本地 Shapefile 或 GeoJSON）"
        )

    name = extract_region_name(data)
    try:
        if has_geojson:
            collection = feature_from_geojson(data.get("geojson"))
            resolved = ResolvedROI(collection=collection, name=name)
        elif asset_id:
            if logger:
                logger.info(f"使用 GEE 资产: {asset_id}")
            collection = load_asset_collection(asset_id, validate_size=True)
            resolved = ResolvedROI(collection=collection, name=name)
        elif local_shp:
            if logger:
                logger.info(f"使用本地 Shapefile: {local_shp}")
            payload = _read_local_roi(local_shp)
            resolved = ResolvedROI(
                geometry=_local_roi_geometry(payload['geometries']), name=name,
            )
        else:
            region_name = county or city or province
            if logger:
                logger.info(f"使用行政区划: {region_name}")
            collection = filter_admin_collection(
                county_collection(), province, city, county
            )
            resolved = ResolvedROI(collection=collection, name=name)
    except (ROIError, ValidationError):
        raise
    except Exception as exc:
        if logger:
            logger.error(f"获取ROI失败: {exc}", exc_info=True)
        raise ROIError(f"获取ROI失败: {str(exc)}") from exc

    if validate_geometry:
        validate_roi_geometry(
            resolved.geometry(), require_area=require_area
        )
    return resolved


def get_roi_object(data, roi_processor=None, logger=None):
    """Back-compat: roi_processor is ignored; resolution is centralized."""
    return resolve_roi(data, logger=logger, validate_geometry=False)


def get_roi_geometry_from_request(data, roi_processor=None, logger=None):
    """Back-compat geometry path. GeoJSON is now accepted (was missing)."""
    data = data or {}
    has_geojson = bool(data.get("use_geojson") and data.get("geojson"))
    asset_id = (data.get("asset_id") or "").strip()
    local_shp = (data.get("local_shp") or "").strip()
    province = (data.get("province") or "").strip()
    city = (data.get("city") or "").strip()
    county = (data.get("county") or "").strip()
    if not any([has_geojson, asset_id, local_shp, province, city, county]):
        raise ROIError("请提供研究区域（省/市/县、资产ID、本地 Shapefile 或 GeoJSON）")
    resolved = resolve_roi(data, logger=logger, validate_geometry=True, require_area=True)
    return resolved.geometry()
