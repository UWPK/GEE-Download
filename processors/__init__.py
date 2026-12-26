"""
卫星影像处理器模块

提供统一的卫星影像处理接口，支持：
- Landsat 5/7/8/9
- Sentinel-1 SAR
- Sentinel-2 A/B/C
"""

from processors.base import SatelliteProcessor
from processors.hls import HLSProcessor
from processors.landsat import LandsatProcessor
from processors.sentinel1 import Sentinel1Processor
from processors.sentinel2 import Sentinel2Processor

__all__ = [
    'SatelliteProcessor',
    'HLSProcessor',
    'LandsatProcessor',
    'Sentinel1Processor',
    'Sentinel2Processor'
]
