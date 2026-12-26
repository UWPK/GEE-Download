import re

try:
    from pypinyin import Style, lazy_pinyin
except ImportError:
    Style = None
    lazy_pinyin = None

# Windows 文件名非法字符
_ILLEGAL_FILENAME_CHARS = re.compile(r'[\\/:*?"<>|\r\n\t]')

# Windows 保留设备名（不区分大小写，且带扩展名也不行）
_WINDOWS_RESERVED_NAMES = {
    'CON', 'PRN', 'AUX', 'NUL',
    *{f'COM{i}' for i in range(1, 10)},
    *{f'LPT{i}' for i in range(1, 10)},
}


def sanitize_filename(name, max_length=120, fallback='output'):
    """
    清洗文件名片段，使其在 Windows 上安全可用。

    下载文件名由区域拼音 + 合成方法 + 指数名 + 时相标签拼成，其中合成方法与
    指数名（尤其是自定义指数的"输出波段名"）来自前端用户输入，可能带
    \\ / : * ? " < > | 等非法字符，或超长导致触碰 MAX_PATH(260)。
    """
    if not name:
        return fallback
    cleaned = _ILLEGAL_FILENAME_CHARS.sub('_', str(name))
    # 去掉控制字符
    cleaned = ''.join(ch for ch in cleaned if ch.isprintable())
    cleaned = re.sub(r'_+', '_', cleaned).strip(' ._')
    if not cleaned:
        return fallback
    if cleaned.split('.')[0].upper() in _WINDOWS_RESERVED_NAMES:
        cleaned = f'_{cleaned}'
    if len(cleaned) > max_length:
        cleaned = cleaned[:max_length].rstrip(' ._') or fallback
    return cleaned


_ADMIN_SUFFIXES = ("特别行政区", "自治区", "省", "市")
_ETHNIC_SUFFIXES = ("维吾尔", "回族", "壮族", "藏族")


def _strip_region_suffix(text):
    """只从末尾剥行政区/民族后缀，避免「内蒙古自治区」被剥成「内」。"""
    for suffix in _ADMIN_SUFFIXES:
        if text.endswith(suffix):
            text = text[: -len(suffix)]
            break
    for suffix in _ETHNIC_SUFFIXES:
        if text.endswith(suffix):
            text = text[: -len(suffix)]
            break
    return text


def to_pinyin(text, title_case=False, strip_region_suffix=False):
    """Convert region names to filesystem-safe pinyin-ish strings."""
    if not text:
        return ""

    raw_text = str(text)
    if strip_region_suffix:
        raw_text = _strip_region_suffix(raw_text)

    if lazy_pinyin is None:
        normalized = raw_text.lower()
        normalized = "".join(
            ch if (ch.isalnum() or ch in ["-", "_"]) else "_"
            for ch in normalized
        )
        normalized = re.sub("_+", "_", normalized).strip("_")
        if not normalized:
            normalized = "unknown"
        return normalized.capitalize() if title_case else normalized

    style = Style.NORMAL if Style is not None else None
    pieces = lazy_pinyin(raw_text, style=style) if style is not None else lazy_pinyin(raw_text)
    normalized = "".join("".join(ch for ch in piece if ch.isalnum()) for piece in pieces)

    if not normalized:
        normalized = "unknown"

    if title_case:
        return normalized.capitalize()

    normalized = normalized.lower()
    normalized = "".join(
        ch if (ch.isalnum() or ch in ["-", "_"]) else "_"
        for ch in normalized
    )
    normalized = re.sub("_+", "_", normalized).strip("_")
    return normalized or "unknown"
