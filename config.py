"""
配置管理模块
统一管理应用配置，消除硬编码
适配 PyInstaller 打包环境
"""

import logging
import os
import json
from copy import deepcopy
from tempfile import NamedTemporaryFile
from pathlib import Path
from typing import Dict, Any

from utils.runtime import app_base_dir

logger = logging.getLogger(__name__)


def get_default_downloads_folder():
    """获取系统默认下载文件夹"""
    return str(Path.home() / 'Downloads')


class Config:
    """应用配置类"""

    # ==================== 路径配置 ====================
    BASE_DIR = app_base_dir(__file__)

    DATA_DIR = Path(os.environ.get('GEE_DATA_DIR', str(BASE_DIR / 'data')))
    TASK_DB_PATH = DATA_DIR / 'download_tasks.db'

    # 获取系统下载文件夹
    SYSTEM_DOWNLOADS = get_default_downloads_folder()

    # 默认基础下载路径 - 使用系统下载文件夹
    DEFAULT_BASE_DIR = os.environ.get(
        'GEE_BASE_DIR',
        str(Path(SYSTEM_DOWNLOADS) / 'GEE_Export')
    )

    # 子目录名称配置
    SUBDIR_TIMESERIES = 'TimeSeries'      # 时序分析
    SUBDIR_SINGLE = 'SingleScene'          # 单景下载
    SUBDIR_LANDCOVER = 'LandCover'         # 土地覆盖
    SUBDIR_TILES = 'OnlineImagery'         # 在线瓦片影像

    # 默认下载路径 (时序分析) - 基于基础路径派生
    DEFAULT_DOWNLOAD_DIR = os.environ.get(
        'GEE_DOWNLOAD_DIR',
        str(Path(DEFAULT_BASE_DIR) / SUBDIR_TIMESERIES)
    )

    # 默认单景下载路径 - 基于基础路径派生
    DEFAULT_SINGLE_DOWNLOAD_DIR = os.environ.get(
        'GEE_SINGLE_DIR',
        str(Path(DEFAULT_BASE_DIR) / SUBDIR_SINGLE)
    )

    # 默认土地覆盖下载路径 - 基于基础路径派生
    DEFAULT_LANDCOVER_DIR = os.environ.get(
        'GEE_LANDCOVER_DIR',
        str(Path(DEFAULT_BASE_DIR) / SUBDIR_LANDCOVER)
    )

    DEFAULT_TILES_DIR = os.environ.get(
        'GEE_TILES_DIR',
        str(Path(DEFAULT_BASE_DIR) / SUBDIR_TILES)
    )

    TILE_DEFAULT_ZOOM = 18
    TILE_DEFAULT_WORKERS = 8
    TILE_MAX_TILES_PER_SCENE = 40000
    TILE_DEFAULT_WINDOW_M = 600

    # 日志目录
    LOG_DIR = os.environ.get('GEE_LOG_DIR', str(BASE_DIR / 'logs'))

    # 配置文件路径
    CONFIG_FILE = BASE_DIR / 'config.json'

    # 用户配置文件路径 (存储用户自定义下载路径等)
    USER_CONFIG_FILE = BASE_DIR / 'user_config.json'

    # ==================== GEE参数配置 ====================
    # 分辨率映射
    SCALE_MAPPING = {
        'Landsat原始数据': 30,
        'LandsatComposite': 30,
        'Sentinel-2': 10,
        'Sentinel-1': 10,
        'HLSL30': 30,
        'HLSS30': 30,
        'HLS融合': 30
    }

    # 波段映射
    BAND_MAPPINGS = {
        'Landsat原始数据': ['Blue', 'Green', 'Red', 'NIR', 'SWIR1', 'SWIR2', 'TIR'],
        'LandsatComposite': ['Blue', 'Green', 'Red', 'NIR', 'SWIR1', 'SWIR2'],
        'Sentinel-2': ['Blue', 'Green', 'Red', 'RedEdge1', 'RedEdge2', 'RedEdge3', 'NIR', 'NIR2', 'WaterVapor', 'SWIR1', 'SWIR2'],
        'Sentinel-1': ['VV', 'VH'],
        'HLSL30': ['Blue', 'Green', 'Red', 'NIR', 'SWIR1', 'SWIR2'],
        'HLSS30': ['Blue', 'Green', 'Red', 'RedEdge1', 'RedEdge2', 'RedEdge3', 'NIR', 'NIR2', 'SWIR1', 'SWIR2'],
        'HLS融合': ['Blue', 'Green', 'Red', 'NIR', 'SWIR1', 'SWIR2']
    }

    # 支持的数据源
    BAND_DESCRIPTIONS = {
        'Blue': 'B2 | 蓝色',
        'Green': 'B3 | 绿色',
        'Red': 'B4 | 红色',
        'RedEdge1': 'B5 | 红边 1',
        'RedEdge2': 'B6 | 红边 2',
        'RedEdge3': 'B7 | 红边 3',
        'NIR': 'B8 或 Landsat NIR | 近红外宽波段',
        'NIR2': 'B8A | 近红外窄波段',
        'WaterVapor': 'B9 | 水汽',
        'SWIR1': 'B11 | 短波红外 1',
        'SWIR2': 'B12 | 短波红外 2',
        'TIR': 'Landsat 热红外',
        'VV': 'SAR VV 极化后向散射 (dB)',
        'VH': 'SAR VH 极化后向散射 (dB)'
    }

    SUPPORTED_DATA_SOURCES = [
        'Landsat原始数据',
        'LandsatComposite',
        'Sentinel-2',
        'Sentinel-1',
        'HLSL30',
        'HLSS30',
        'HLS融合'
    ]

    # 支持的合成方法
    SUPPORTED_COMPOSITE_METHODS = ['Median', 'Mean', 'Min', 'Medoid', 'qualityMosaic', 'BAP']

    # 支持的时间粒度
    SUPPORTED_TIME_GRANULARITIES = ['按年度', '按月度', '多年合成']

    # ==================== Flask配置 ====================
    FLASK_HOST = os.environ.get('FLASK_HOST', '127.0.0.1')
    FLASK_PORT = int(os.environ.get('FLASK_PORT', 5000))
    FLASK_DEBUG = os.environ.get('FLASK_DEBUG', 'False').lower() == 'true'

    # ==================== 超时配置 ====================
    GEE_TIMEOUT = int(os.environ.get('GEE_TIMEOUT', 300))  # GEE操作超时: 5分钟
    DOWNLOAD_TIMEOUT = int(os.environ.get('DOWNLOAD_TIMEOUT', 1800))  # 下载超时: 30分钟

    # 下载任务恢复策略（应用重启后如何处理旧任务）
    # cancel: 保留历史记录，但不继续执行 queued/running 任务（默认）
    # clear: 直接删除 queued/running 任务记录
    TASK_RECOVERY_MODE = os.environ.get('GEE_TASK_RECOVERY_MODE', 'cancel').strip().lower()

    # ==================== 日志配置 ====================
    LOG_LEVEL = os.environ.get('LOG_LEVEL', 'INFO')
    LOG_MAX_BYTES = int(os.environ.get('LOG_MAX_BYTES', 10*1024*1024))  # 10MB
    LOG_BACKUP_COUNT = int(os.environ.get('LOG_BACKUP_COUNT', 5))

    # ==================== 其他配置 ====================
    # 年份范围
    YEAR_MIN = 1985
    YEAR_MAX = 2026
    DATA_SOURCE_YEAR_MAX = {
        'LandsatComposite': 2023,
        'Sentinel-1': 2026,
    }

    # 月份范围
    MONTH_MIN = 1
    MONTH_MAX = 12

    # 云量范围
    CLOUD_COVER_MIN = 0
    CLOUD_COVER_MAX = 100

    @staticmethod
    def get_scale(data_source: str) -> int:
        """获取数据源对应的分辨率"""
        return Config.SCALE_MAPPING.get(data_source, 30)

    @staticmethod
    def get_bands(data_source: str) -> list:
        """获取数据源对应的波段列表"""
        return list(Config.BAND_MAPPINGS.get(data_source, ['Blue', 'Green', 'Red']))

    @staticmethod
    def get_year_max(data_source: str = None) -> int:
        """获取指定数据源允许的最大年份。"""
        return Config.DATA_SOURCE_YEAR_MAX.get(data_source, Config.YEAR_MAX)

    _config_cache = None

    @staticmethod
    def _download_paths(base):
        root = Path(base)
        return {
            'base_dir': str(root),
            'download_dir': str(root / Config.SUBDIR_TIMESERIES),
            'single_download_dir': str(root / Config.SUBDIR_SINGLE),
            'landcover_dir': str(root / Config.SUBDIR_LANDCOVER),
            'tiles_dir': str(root / Config.SUBDIR_TILES),
        }

    @staticmethod
    def load_user_config() -> Dict[str, Any]:
        """返回独立的配置副本，避免未保存的模板修改进入缓存。"""
        defaults = {
            'base_dir': Config.DEFAULT_BASE_DIR,
            'download_dir': Config.DEFAULT_DOWNLOAD_DIR,
            'single_download_dir': Config.DEFAULT_SINGLE_DOWNLOAD_DIR,
            'landcover_dir': Config.DEFAULT_LANDCOVER_DIR,
            'tiles_dir': Config.DEFAULT_TILES_DIR,
        }
        path = Config.USER_CONFIG_FILE
        try:
            stat = path.stat()
            version = (path, stat.st_mtime_ns, stat.st_size, stat.st_ino)
            cache = Config._config_cache
            if cache is not None and cache[0] == version:
                return deepcopy(cache[1])

            with path.open(encoding='utf-8-sig') as stream:
                saved = json.load(stream)
            if not isinstance(saved, dict):
                raise ValueError('用户配置应为 JSON 对象')
            for key in defaults:
                if key in saved and (not isinstance(saved[key], str) or not saved[key].strip()):
                    saved.pop(key)
            if 'base_dir' in saved:
                saved.update(Config._download_paths(saved['base_dir']))
            if 'presets' in saved:
                items = saved['presets']
                saved['presets'] = [item for item in items if isinstance(item, dict)] if isinstance(items, list) else []
            config = {**defaults, **saved}
            Config._config_cache = (version, config)
            return deepcopy(config)
        except FileNotFoundError:
            return defaults
        except (ValueError, OSError) as exc:
            logger.warning("加载用户配置失败: %s", exc)
            return defaults

    @staticmethod
    def save_user_config(config_data: Dict[str, Any]) -> bool:
        """在同目录完整写入后替换，避免 worker 读到半份 JSON。"""
        path = Config.USER_CONFIG_FILE
        temporary = None
        try:
            with NamedTemporaryFile('w', dir=path.parent, encoding='utf-8', delete=False) as stream:
                temporary = Path(stream.name)
                json.dump(config_data, stream, indent=2, ensure_ascii=False)
            temporary.replace(path)
            Config._config_cache = None
            return True
        except (OSError, TypeError, ValueError) as exc:
            logger.error("保存用户配置失败: %s", exc)
            if temporary is not None:
                try:
                    temporary.unlink(missing_ok=True)
                except OSError as cleanup_error:
                    logger.warning("清理临时配置失败: %s", cleanup_error)
            return False

    PRESET_ROI_KEYS = frozenset({
        'province', 'city', 'county', 'asset_id', 'local_shp',
        'use_geojson', 'geojson', 'custom_download_path',
    })

    @staticmethod
    def strip_preset_params(params):
        return {
            key: value for key, value in (params or {}).items()
            if key not in Config.PRESET_ROI_KEYS
        }

    @staticmethod
    def list_presets():
        return Config.load_user_config().get('presets', [])

    @staticmethod
    def save_presets(presets):
        config_data = Config.load_user_config()
        config_data['presets'] = list(presets or [])
        return Config.save_user_config(config_data)

    @staticmethod
    def get_base_dir() -> str:
        """获取基础下载目录"""
        user_config = Config.load_user_config()
        return user_config.get('base_dir', Config.DEFAULT_BASE_DIR)

    @staticmethod
    def get_download_dir() -> str:
        """获取时序分析下载目录"""
        user_config = Config.load_user_config()
        return user_config.get('download_dir', Config.DEFAULT_DOWNLOAD_DIR)

    @staticmethod
    def get_single_download_dir() -> str:
        """获取单景下载目录"""
        user_config = Config.load_user_config()
        return user_config.get('single_download_dir', Config.DEFAULT_SINGLE_DOWNLOAD_DIR)

    @staticmethod
    def get_landcover_dir() -> str:
        """获取土地覆盖下载目录"""
        user_config = Config.load_user_config()
        return user_config.get('landcover_dir', Config.DEFAULT_LANDCOVER_DIR)

    @staticmethod
    def get_tiles_dir() -> str:
        """获取在线瓦片影像下载目录"""
        user_config = Config.load_user_config()
        return user_config.get('tiles_dir', Config.DEFAULT_TILES_DIR)

    @staticmethod
    def set_base_dir(base_path: str) -> bool:
        """
        设置基础下载目录，同时自动更新所有子目录路径
        这是推荐的设置方式，确保所有路径统一
        """
        paths = Config._download_paths(base_path)
        for path in paths.values():
            try:
                Path(path).mkdir(parents=True, exist_ok=True)
            except (OSError, ValueError) as exc:
                logger.warning("创建目录失败 %s: %s", path, exc)
                return False

        config_data = Config.load_user_config()
        config_data.update(paths)
        return Config.save_user_config(config_data)

    @staticmethod
    def set_download_dir(path: str) -> bool:
        """
        设置下载目录 - 兼容旧接口
        现在会自动解析为基础路径并更新所有路径
        """
        # 智能判断：如果路径以子目录名结尾，提取基础路径
        path_obj = Path(path)

        # 检查是否是子目录路径，如果是则提取基础路径
        if path_obj.name in [
            Config.SUBDIR_TIMESERIES, Config.SUBDIR_SINGLE,
            Config.SUBDIR_LANDCOVER, Config.SUBDIR_TILES,
        ]:
            base_path = str(path_obj.parent)
        else:
            # 用户直接输入的就是基础路径
            base_path = path

        return Config.set_base_dir(base_path)

    @staticmethod
    def set_single_download_dir(path: str) -> bool:
        """设置单景下载目录 - 兼容旧接口"""
        return Config.set_download_dir(path)

    @staticmethod
    def ensure_dirs():
        """确保必要的目录存在"""
        user_config = Config.load_user_config()
        dirs = [
            user_config.get('download_dir', Config.DEFAULT_DOWNLOAD_DIR),
            user_config.get('single_download_dir', Config.DEFAULT_SINGLE_DOWNLOAD_DIR),
            user_config.get('landcover_dir', Config.DEFAULT_LANDCOVER_DIR),
            user_config.get('tiles_dir', Config.DEFAULT_TILES_DIR),
            Config.LOG_DIR
        ]

        for dir_path in dirs:
            try:
                Path(dir_path).mkdir(parents=True, exist_ok=True)
            except Exception:
                pass


# 初始化时确保目录存在
Config.ensure_dirs()


