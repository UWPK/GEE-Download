"""Read-only checks; no authentication or network requests."""
import importlib
import json
import platform
import sys
from pathlib import Path


def main():
    from .environment import configure
    configure()
    checks = {}
    for name in ('ee', 'flask', 'geemap', 'geedim', 'rasterio', 'osgeo.gdal',
                 'geopandas', 'shapely', 'PIL', 'pypinyin', 'mcp', 'tkinter', 'openpyxl', 'xlrd'):
        try:
            module = importlib.import_module(name)
            checks[name] = {'ok': True, 'version': str(vars(module).get('__version__', 'available'))}
        except Exception as exc:
            checks[name] = {'ok': False, 'error': str(exc)}
    result = {'success': all(item['ok'] for item in checks.values()), 'python': sys.executable,
              'platform': platform.platform(), 'checks': checks,
              'credentials_present': (Path.home() / '.config/earthengine/credentials').is_file()}
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0 if result['success'] else 1

if __name__ == '__main__':
    raise SystemExit(main())
