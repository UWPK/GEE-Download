"""
日志系统模块
提供统一的日志记录功能
"""

import logging
import os
import sys
import io
import time
from logging.handlers import RotatingFileHandler
from pathlib import Path
from datetime import datetime


class DummyFile:
    """虚拟文件对象，用于在没有控制台时替代 stdout/stderr/stdin"""
    def write(self, x):
        pass
    def flush(self):
        pass
    def read(self, *args):
        return ''
    def readline(self, *args):
        return ''
    def readlines(self, *args):
        return []
    def isatty(self):
        return False


def ensure_stdout():
    """确保 stdout/stderr/stdin 存在，避免 windowed 模式下的 NoneType 错误"""
    if sys.stdout is None:
        sys.stdout = DummyFile()
    if sys.stderr is None:
        sys.stderr = DummyFile()
    if sys.stdin is None:
        sys.stdin = DummyFile()


# 在导入 tqdm 之前确保 stdin/stdout/stderr 存在
ensure_stdout()

# 现在可以安全导入 tqdm
from tqdm import tqdm as tqdm_original


class GUILogger:
    """GUI 状态提示。

    原先这里有 status / start_task / update_progress / complete_task / error /
    download_start / download_progress / download_complete / tqdm_update
    九个方法，其中八个全项目零调用（唯一被用到的是 status），
    tqdm_update 那一整套节流逻辑也从未被触发 —— 真正需要节流的
    RasterService.CallbackTqdm 反而没做。已精简为实际使用的部分。
    """

    _callback = None

    # 状态图标
    ICONS = {
        'start': '○',      # 开始
        'progress': '◐',   # 进行中
        'done': '●',       # 完成
        'error': '✕',      # 错误
        'info': '→',       # 信息
        'download': '↓',   # 下载
    }

    @classmethod
    def set_callback(cls, callback):
        """设置GUI回调"""
        cls._callback = callback

    @classmethod
    def _send(cls, msg):
        """发送消息到GUI"""
        if cls._callback:
            try:
                cls._callback(msg)
            except Exception:
                pass

    @classmethod
    def status(cls, text, icon='info'):
        """输出一条带图标的状态行"""
        cls._send(f"{cls.ICONS.get(icon, cls.ICONS['info'])} {text}")


class GUITqdm(tqdm_original):
    """自定义 tqdm，同时输出到终端和 GUI

    在 windowed 模式下（sys.stdout 为 None），使用虚拟文件对象避免错误

    策略：
    - 同时支持 update() 模式和迭代器模式
    - 通过 desc 关键词判断是否是真正的下载进度（包含 .tif）
    - 使用实例级别的节流，避免刷屏
    """

    # 类级别状态沿用 tqdm 父类的 WeakSet，禁止再绑一个强引用 set
    # （异常路径未 close 的进度条会永久泄漏）。

    def __init__(self, iterable=None, *args, **kwargs):
        # 保存原始 desc
        self._gui_desc = kwargs.get('desc', '')

        # 在 windowed 模式下使用虚拟文件对象
        if sys.stdout is None or isinstance(sys.stdout, DummyFile):
            kwargs['file'] = DummyFile()
            kwargs['disable'] = True

        # 必须在 super().__init__() 之前初始化这些属性
        # 因为父类 __init__ 会调用 refresh() -> _send_gui_progress()
        self._gui_start_time = time.time()
        self._gui_last_update = 0
        self._gui_last_percent = -1
        self._gui_iter_count = 0

        # 判断这个 tqdm 是否是"重要"的下载进度
        desc_lower = self._gui_desc.lower() if self._gui_desc else ''
        has_file_ext = any(ext in desc_lower for ext in ['.tif', '.tiff', '.zip', '.json'])
        self._is_download = has_file_ext

        # 现在可以安全地调用父类初始化
        super().__init__(iterable, *args, **kwargs)

    def _send_gui_progress(self, force=False):
        """发送进度到 GUI（带节流）"""
        if not self._is_download:
            return

        if not self.total or self.total <= 0:
            return

        now = time.time()
        elapsed = now - self._gui_start_time
        time_since_last = now - self._gui_last_update
        percent = int((self.n / self.total) * 100)
        percent_change = percent - self._gui_last_percent

        # 100% 完成时始终更新
        if percent >= 100:
            force = True

        # 前 0.2 秒：静默等待（除非强制）
        if not force and elapsed < 0.2:
            return

        # 节流：每 0.3 秒或进度变化 5% 时更新
        if not force and time_since_last < 0.3 and percent_change < 5:
            return

        self._gui_last_update = now
        self._gui_last_percent = percent

        # 生成进度条
        bar_width = 20
        filled = int(bar_width * percent / 100)
        bar = '█' * filled + '░' * (bar_width - filled)

        if self._gui_desc:
            GUILogger._send(f"  [{bar}] {percent}% | {self._gui_desc}")
        else:
            GUILogger._send(f"  [{bar}] {percent}%")

    def __iter__(self):
        """重写迭代器方法，支持 for chunk in tqdm(iterable) 模式"""
        # 调用父类的 __iter__
        for obj in super().__iter__():
            self._gui_iter_count += 1
            # 在迭代过程中更新 GUI
            self._send_gui_progress()
            yield obj

    def update(self, n=1):
        """重写 update 方法，同步到 GUI"""
        super().update(n)
        self._send_gui_progress()

    def refresh(self, nolock=False, lock_args=None):
        """重写 refresh 方法，同步到 GUI"""
        super().refresh(nolock=nolock, lock_args=lock_args)
        self._send_gui_progress()

    def close(self):
        """重写 close 方法"""
        # 发送最终进度。实例登记沿用 tqdm 父类 WeakSet，不要在这里
        # 再 discard 一个可能被误建成强引用 set 的 _instances。
        if self._is_download and self.total and self.total > 0:
            self._send_gui_progress(force=True)

        super().close()


def patch_geemap_tqdm():
    """
    Patch geemap/geedim 使用的 tqdm，使其同步到 GUI
    需要在 import geemap 之前调用
    """
    try:
        # 先 patch tqdm 模块
        import tqdm as tqdm_module
        import tqdm.auto as tqdm_auto
        import tqdm.std as tqdm_std

        # 替换所有可能的 tqdm 引用
        tqdm_module.tqdm = GUITqdm
        tqdm_auto.tqdm = GUITqdm
        tqdm_std.tqdm = GUITqdm

        # 也替换 tqdm 的默认函数
        if hasattr(tqdm_module, 'tqdm'):
            tqdm_module.tqdm = GUITqdm

        # 尝试 patch geemap (如果已经导入)
        try:
            import geemap
            if hasattr(geemap, 'common'):
                geemap.common.tqdm = GUITqdm
        except ImportError:
            pass

        # 尝试 patch geedim (如果已经导入)
        try:
            import geedim
            # geedim 可能在多个地方使用 tqdm
            if hasattr(geedim, 'download'):
                geedim.download.tqdm = GUITqdm
            if hasattr(geedim, 'tile'):
                geedim.tile.tqdm = GUITqdm
            if hasattr(geedim, 'utils'):
                geedim.utils.tqdm = GUITqdm
        except ImportError:
            pass

    except Exception as e:
        print(f"Warning: Failed to patch tqdm: {e}")


class GUIHandler(logging.Handler):
    """把 WARNING 及以上的日志转发到启动器 GUI。"""

    _gui_callback = None

    @classmethod
    def set_callback(cls, callback):
        """设置GUI回调"""
        cls._gui_callback = callback
        # 同时设置 GUILogger
        GUILogger.set_callback(callback)

    def emit(self, record):
        # 无回调（worker 子进程、纯命令行）时直接返回，零开销。
        # 原实现是空 pass —— 这个 handler 挂在每个 logger 上却什么都不做。
        callback = GUIHandler._gui_callback
        if callback is None:
            return
        # 只转发警告与错误：INFO 级的进度信息由 worker stdout 管道显示，
        # 两条路都往 GUI 灌会把日志框刷爆
        if record.levelno < logging.WARNING:
            return
        try:
            callback(self.format(record))
        except Exception:
            self.handleError(record)


class Logger:
    """日志管理器"""

    _loggers = {}

    @staticmethod
    def _resolve_log_dir(log_dir=None):
        """日志目录一律用绝对路径。

        原先默认参数是相对路径 'logs'，依赖 os.chdir(BASE_DIR) 和
        Popen(cwd=...) 才能落到正确位置，而 Config.LOG_DIR 这个绝对路径
        配置项反而完全没被用到。
        """
        if log_dir:
            return Path(log_dir)
        try:
            from config import Config
            return Path(Config.LOG_DIR)
        except Exception:
            return Path('logs')

    @staticmethod
    def setup_logger(name='gee_app', log_dir=None, level=None):
        """
        设置日志记录器。

        重要：日志文件名带进程 ID 后缀。
        Flask 进程与 download_worker 子进程都会 import 本模块，如果共用
        同一个 `{name}.log`，RotatingFileHandler.doRollover() 在 Windows 上
        需要 os.rename 已被另一进程打开的文件 → PermissionError(WinError 32)
        → logging 打印 "--- Logging error ---" 后**放弃轮转**，文件从此无上限
        增长（这正是 download_worker.log 到 10MB×5 还在涨的原因）；
        或者一方轮转成功、另一方仍写着已改名的旧 inode，日志静默丢失。
        """
        if name in Logger._loggers:
            return Logger._loggers[name]

        try:
            from config import Config
            level = level if level is not None else getattr(
                logging, str(Config.LOG_LEVEL).upper(), logging.INFO
            )
            max_bytes = Config.LOG_MAX_BYTES
            backup_count = Config.LOG_BACKUP_COUNT
        except Exception:
            level = level if level is not None else logging.INFO
            max_bytes = 10 * 1024 * 1024
            backup_count = 5

        log_path = Logger._resolve_log_dir(log_dir)
        log_path.mkdir(parents=True, exist_ok=True)

        logger = logging.getLogger(name)
        logger.setLevel(level)

        if logger.handlers:
            Logger._loggers[name] = logger
            return logger

        formatter = logging.Formatter(
            '%(asctime)s - %(name)s - %(levelname)s - %(filename)s:%(lineno)d - %(message)s',
            datefmt='%Y-%m-%d %H:%M:%S'
        )

        # 1. 控制台处理器（worker 的 stdout 由启动器读取并显示到 GUI）
        console_handler = logging.StreamHandler()
        console_handler.setLevel(level)
        console_handler.setFormatter(formatter)
        logger.addHandler(console_handler)

        # 2. GUI 处理器（仅主进程有回调；无回调时 emit 直接返回）
        gui_handler = GUIHandler()
        gui_handler.setLevel(logging.INFO)
        gui_handler.setFormatter(formatter)
        logger.addHandler(gui_handler)

        # 3. 文件处理器：文件名带 pid，彻底避免跨进程轮转冲突
        log_file = log_path / f'{name}_{os.getpid()}.log'
        file_handler = RotatingFileHandler(
            log_file,
            maxBytes=max_bytes,
            backupCount=backup_count,
            encoding='utf-8',
            delay=True,
        )
        # 与 logger 同级：原先设成 DEBUG 是死配置（logger 是 INFO，
        # DEBUG 记录根本传不到 handler）
        file_handler.setLevel(level)
        file_handler.setFormatter(formatter)
        logger.addHandler(file_handler)

        # 4. 错误日志：只记 ERROR 及以上，delay=True 表示没出错就不创建文件
        error_log_file = log_path / f'{name}_{os.getpid()}_error.log'
        error_handler = RotatingFileHandler(
            error_log_file,
            maxBytes=max_bytes,
            backupCount=2,
            encoding='utf-8',
            delay=True,
        )
        error_handler.setLevel(logging.ERROR)
        error_handler.setFormatter(formatter)
        logger.addHandler(error_handler)

        Logger._loggers[name] = logger
        logger.info(f"日志系统初始化成功 - {name} (pid={os.getpid()})")
        return logger

    @staticmethod
    def get_logger(name='gee_app'):
        """获取日志记录器"""
        if name not in Logger._loggers:
            return Logger.setup_logger(name)
        return Logger._loggers[name]

    @staticmethod
    def set_gui_callback(callback):
        """设置GUI回调函数"""
        GUIHandler.set_callback(callback)


# 注意：这里**不再**在模块导入时创建 logger。
# 原先 `logger = Logger.setup_logger('gee_app')` 是模块级副作用，导致
# download_worker 进程只要 `from utils.logger import Logger` 就会打开
# 主进程的 gee_app.log，两个进程争抢同一个文件的轮转。
# 需要 logger 的地方请显式调用 Logger.setup_logger(...) / get_logger(...)。
