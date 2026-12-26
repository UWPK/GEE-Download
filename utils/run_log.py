"""
下载参数快照 —— 每次下载在输出目录里留一份 `.txt`，让结果可复现。

为什么需要
----------
三个月后拿到一个 `yunnan_S2_Median_NDVI_2023.tif`，你没法从文件名回答：
当时勾了哪几项云掩膜？合成方法是中值还是均值？FVC 的端元是多少？
用的哪个 GEE project？——这些全在内存里，任务一结束就没了。

审稿人问"你的预处理流程是什么"的时候，这份 txt 直接就是答案。

设计取舍
--------
* **纯文本，不是 JSON**：用记事本双击就能看。这份东西是给人读的，
  不是给程序解析的（真要解析，正则一行的事）。
* **和数据放在一起**：文件挪走、拷给同事，日志跟着走。
  单独放到 logs/ 里的东西，三个月后没人找得到。
* **写失败绝不影响下载**：日志是附加品。为了写一个 txt 把已经下好的
  几个 G 数据判成失败，那是本末倒置。
"""

import os
import platform
import sys
from datetime import datetime
from pathlib import Path

LOG_SUFFIX = '_下载参数.txt'
RUNLOG_MAX_BYTES = 512 * 1024

# 不往日志里写的键：要么是内部对象，要么可能含隐私路径
_SKIP_KEYS = {'_logger', 'roi', 'roi_geojson', 'geometry'}


def _fmt(value, indent=0):
    pad = '  ' * indent
    if isinstance(value, dict):
        if not value:
            return '(空)'
        lines = []
        for key, item in value.items():
            if key in _SKIP_KEYS:
                continue
            rendered = _fmt(item, indent + 1)
            if '\n' in rendered:
                lines.append(f'{pad}  {key}:')
                lines.append(rendered)
            else:
                lines.append(f'{pad}  {key}: {rendered}')
        return '\n'.join(lines)
    if isinstance(value, (list, tuple)):
        if not value:
            return '(无)'
        if all(not isinstance(v, (dict, list, tuple)) for v in value):
            return ', '.join(str(v) for v in value)
        return '\n'.join(_fmt(v, indent + 1) for v in value)
    if isinstance(value, bool):
        return '是' if value else '否'
    if value is None:
        return '(未设置)'
    return str(value)


def _basename(path):
    """取文件名。不能直接用 os.path.basename —— 它在 Linux 上不认 `\\`，
    而这个工具的路径大多是 Windows 风格的。绝对路径里通常含用户名，
    日志要拷给同事，所以必须切干净。
    """
    return str(path).replace('\\', '/').rstrip('/').rsplit('/', 1)[-1]


def _roi_summary(roi_data):
    """只记 ROI 的行政区名和外接矩形 —— 完整 GeoJSON 动辄几十万字符，
    塞进 txt 就没法看了。想复现的人有这四个数就够重画一个框。"""
    if not isinstance(roi_data, dict):
        return None
    admin = ''.join(
        str(roi_data[key]) for key in ('province', 'city', 'county') if roi_data.get(key)
    )
    coords = []

    def walk(node):
        if isinstance(node, (list, tuple)):
            if (len(node) == 2 and all(isinstance(v, (int, float)) for v in node)):
                coords.append(node)
            else:
                for child in node:
                    walk(child)
        elif isinstance(node, dict):
            for child in node.values():
                walk(child)

    walk(roi_data)
    parts = []
    if admin:
        parts.append(admin)
    if coords:
        lons = [c[0] for c in coords]
        lats = [c[1] for c in coords]
        parts.append(
            f'经度 {min(lons):.5f} ~ {max(lons):.5f}，'
            f'纬度 {min(lats):.5f} ~ {max(lats):.5f}（共 {len(coords)} 个顶点）'
        )
    if not parts:
        return None
    return '；'.join(parts)


def roi_payload_for_log(geojson=None, request_data=None):
    """把下载实际使用的几何和请求里的省/市/县写进参数快照。

    GUI 主路径的 ROI 在请求顶层（province/city/county），不是 data['roi']。
    只传 data.get('roi') 时行政区下载的 runlog 会缺 ROI 行。
    """
    payload = {}
    src = request_data or {}
    nested = src.get('roi') if isinstance(src.get('roi'), dict) else {}
    for key in ('province', 'city', 'county', 'asset_id', 'local_shp'):
        value = src.get(key) or nested.get(key)
        if value:
            payload[key] = value
    if isinstance(geojson, dict) and geojson:
        payload['geometry'] = geojson
    return payload or None


def find_run_log(output_dir):
    """在输出目录里找最新一份下载参数快照。目录不存在或没有日志时返回 None。"""
    if not output_dir:
        return None
    try:
        directory = Path(output_dir)
        if not directory.is_dir():
            return None
        files = [path for path in directory.glob(f'*{LOG_SUFFIX}') if path.is_file()]
    except OSError:
        return None
    if not files:
        return None
    return max(files, key=lambda path: path.stat().st_mtime)


def has_run_log(output_dir):
    return find_run_log(output_dir) is not None


def read_run_log_text(path, max_bytes=RUNLOG_MAX_BYTES):
    """只读前 N 字节，避免整文件进内存后再截断。"""
    with open(path, 'r', encoding='utf-8', errors='replace') as handle:
        text = handle.read(max_bytes + 1)
    if len(text) > max_bytes:
        return text[:max_bytes] + '\n…(已截断)'
    return text


def write_run_log(output_dir, base_name, task_type, sections,
                  saved_files=None, roi_data=None, logger=None):
    """在 output_dir 下写一份参数快照。

    Args:
        base_name: 日志文件名前缀，通常用这批产品的公共前缀
        task_type: 任务类型（时序下载 / 单景下载 / ...）
        sections: {段落标题: {键: 值}}，按插入顺序输出
        saved_files: 本次产出的文件列表，只记文件名
        roi_data: 原始 ROI，会被压成一行外接矩形

    Returns:
        写好的日志路径；失败返回 None（**不抛异常**）。
    """
    try:
        os.makedirs(output_dir, exist_ok=True)
        path = os.path.join(output_dir, f'{base_name}{LOG_SUFFIX}')

        lines = [
            '=' * 60,
            f'GEE 下载参数快照 — {task_type}',
            '=' * 60,
            f'完成时间: {datetime.now().strftime("%Y-%m-%d %H:%M:%S")}',
            f'运行环境: Python {sys.version.split()[0]} / {platform.system()} {platform.release()}',
        ]

        roi_line = _roi_summary(roi_data)
        if roi_line:
            lines.append(f'ROI 范围: {roi_line}')

        for title, payload in (sections or {}).items():
            lines.append('')
            lines.append(f'【{title}】')
            body = _fmt(payload)
            lines.append(body if body else '(空)')

        if saved_files:
            lines.append('')
            lines.append(f'【产出文件】共 {len(saved_files)} 个')
            for item in saved_files:
                lines.append(f'  {_basename(item)}')

        lines.append('')
        lines.append('-' * 60)
        lines.append('本文件由工具自动生成，用于复现上述结果。')

        with open(path, 'w', encoding='utf-8-sig') as handle:
            handle.write('\n'.join(lines) + '\n')
        return path
    except Exception as exc:
        # 日志写不出来绝不能影响已经下好的数据
        if logger:
            logger.warning(f'参数快照写入失败（不影响数据）: {exc}')
        return None
