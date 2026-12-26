"""Process runtime helpers shared by the launcher and Config.

start.py still inlines the frozen check *before* sys.path is set (it cannot
import this module yet). Config and everything else should call these.
"""

import sys
from pathlib import Path


def is_frozen():
    return bool(getattr(sys, 'frozen', False))


def app_base_dir(source_file=None):
    """Directory that holds the exe (frozen) or the given source file.

    Args:
        source_file: typically ``__file__`` of the caller. Ignored when frozen.
    """
    if is_frozen():
        return Path(sys.executable).parent
    if source_file:
        return Path(source_file).resolve().parent
    return Path(__file__).resolve().parent.parent
