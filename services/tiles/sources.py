"""在线瓦片数据源注册表。

两个源在 URL 上唯一的结构差异是轴序：谷歌是 x/y/z 查询参数，
Wayback 是路径 tile/{version}/{z}/{y}/{x}。用占位符模板统一表达，
取数代码不为任一源特判。
"""

TILE_SOURCES = {
    'google_satellite': {
        'id': 'google_satellite',
        'label': '谷歌卫星影像',
        'url_template': (
            'http://www.google.cn/maps/vt?lyrs=s@189&gl=cn&x={x}&y={y}&z={z}'
        ),
        'datum': 'gcj02',
        'referer': 'https://www.google.cn/maps/',
        'user_agent': (
            'Mozilla/5.0 (Windows NT 10.0; Win64; x64) '
            'AppleWebKit/537.36 (KHTML, like Gecko) '
            'Chrome/120.0.0.0 Safari/537.36'
        ),
        'zoom_range': (3, 21),
        'default_zoom': 18,
        'versioned': False,
        'license_note': (
            '谷歌地图影像，仅限研究与内部使用，不得再分发。'
            '产物经 GCJ-02 → WGS-84 基准变换，该方向官方不认可'
            '（GB 20263-2006），不得公开发布或作为测绘成果提交。'
        ),
    },
    'esri_wayback': {
        'id': 'esri_wayback',
        'label': 'Esri Wayback 历史影像',
        'url_template': (
            'https://wayback.maptiles.arcgis.com/arcgis/rest/services/'
            'World_Imagery/WMTS/1.0.0/default028mm/MapServer/'
            'tile/{version}/{z}/{y}/{x}'
        ),
        'datum': 'wgs84',
        'referer': 'https://livingatlas.arcgis.com/wayback/',
        'user_agent': 'GEEToolTileDownload/1.0',
        'zoom_range': (3, 19),
        'default_zoom': 18,
        'versioned': True,
        'license_note': 'Esri World Imagery（Maxar/Vantor 等），受 Esri 使用条款约束。',
    },
}


def get_source(source_id):
    spec = TILE_SOURCES.get(source_id)
    if spec is None:
        known = ', '.join(TILE_SOURCES)
        raise ValueError(f'未知瓦片数据源 {source_id!r}，可选：{known}')
    return spec


def list_sources():
    """前端 /api/tiles/sources 用的浅拷贝列表。"""
    return [dict(spec) for spec in TILE_SOURCES.values()]


def format_tile_url(source_id, z, x, y, version=None):
    spec = get_source(source_id)
    params = {'x': int(x), 'y': int(y), 'z': int(z)}
    if spec['versioned']:
        if version is None:
            raise ValueError(f'{spec["label"]} 需要 version / 发布号')
        params['version'] = int(version)
    return spec['url_template'].format(**params)
