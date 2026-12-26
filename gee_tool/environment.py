"""Resolve native data and cache directories for a Conda-backed Python venv."""
import os
from pathlib import Path
import sys


def configure():
    root = Path(__file__).resolve().parents[1]
    # Worker processes start in the application directory, which may differ from the caller's cwd.
    for key in ('GEE_DATA_DIR', 'GEE_LOG_DIR', 'GEE_BASE_DIR', 'GEE_DOWNLOAD_DIR',
                'GEE_SINGLE_DIR', 'GEE_LANDCOVER_DIR', 'GEE_TILES_DIR'):
        if os.environ.get(key):
            os.environ[key] = str(Path(os.environ[key]).expanduser().absolute())
    cache = Path(os.environ.get('GEE_DATA_DIR', root / 'data')) / 'cache'
    cache.mkdir(parents=True, exist_ok=True)
    os.environ.setdefault('MPLCONFIGDIR', str(cache / 'matplotlib'))
    os.environ.setdefault('XDG_CACHE_HOME', str(cache))
    # sys.prefix points to .venv; geospatial native data lives in its base interpreter.
    proj = Path(sys.base_prefix) / 'share' / 'proj'
    if (proj / 'proj.db').is_file():
        os.environ.setdefault('PROJ_DATA', str(proj))
        os.environ.setdefault('PROJ_LIB', str(proj))
    gdal = Path(sys.base_prefix) / 'share' / 'gdal'
    if gdal.is_dir():
        os.environ.setdefault('GDAL_DATA', str(gdal))
