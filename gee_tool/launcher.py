"""V4-style launcher backed by the V5 runtime."""
import os
import queue
import sqlite3
import sys
import threading
import webbrowser
from datetime import datetime, timezone
from pathlib import Path
from tkinter import messagebox

import customtkinter as ctk

from utils.launch_env import apply_local_proxy, read_launcher_task

BASE_DIR = Path(__file__).resolve().parents[1]
WINDOW_WIDTH = 550
WINDOW_HEIGHT = 480


def _work_area(root):
    if sys.platform == 'win32':
        import ctypes
        from ctypes import wintypes

        class MonitorInfo(ctypes.Structure):
            _fields_ = [('size', wintypes.DWORD), ('monitor', wintypes.RECT),
                        ('work', wintypes.RECT), ('flags', wintypes.DWORD)]

        user32 = ctypes.windll.user32
        user32.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
        user32.MonitorFromWindow.restype = wintypes.HANDLE
        user32.GetMonitorInfoW.argtypes = [wintypes.HANDLE, ctypes.POINTER(MonitorInfo)]
        user32.GetMonitorInfoW.restype = wintypes.BOOL
        info = MonitorInfo()
        info.size = ctypes.sizeof(info)
        monitor = user32.MonitorFromWindow(root.winfo_id(), 2)
        if monitor and user32.GetMonitorInfoW(monitor, ctypes.byref(info)):
            rect = info.work
            return rect.left, rect.top, rect.right, rect.bottom
    return 0, 0, root.winfo_screenwidth(), root.winfo_screenheight()


def _fit_scale(width, height, dpi):
    return max(0.4, min(1.0, (width - 20) / (WINDOW_WIDTH * dpi), (height - 60) / (WINDOW_HEIGHT * dpi)))


class GEELauncher:
    FONT_FAMILY = "LXGW WenKai"
    CUSTOM_FONT_FILE = "fonts/LXGWWenKai-Regular.ttf"

    def __init__(self, runtime_factory, stop):
        self.runtime_factory = runtime_factory
        self.stop = stop
        self.runtime = None
        self.events = queue.Queue()
        self.starting = False
        self.closing = False
        self.closing_runtime = False
        self.progress_stop = threading.Event()
        self.progress_key = None
        self._load_custom_font()
        ctk.set_appearance_mode("light")
        ctk.set_default_color_theme("blue")
        ctk.set_widget_scaling(1.0)
        ctk.set_window_scaling(1.0)
        self.root = ctk.CTk()
        self.root.withdraw()
        self.root.title("GEE 遥感数据下载工具")
        left, top, right, bottom = _work_area(self.root)
        self.fit_after = None
        self._apply_fit(_fit_scale(right - left, bottom - top, self.root._get_window_scaling()))
        self.root.resizable(False, False)
        self._build_ui()
        self._center_window(left, top, right, bottom)
        # CTk can withdraw the Windows title bar during its first mainloop call.
        self.root.after_idle(self._bring_to_front)
        self.root.bind('<Configure>', self._schedule_fit, add='+')
        self.root.protocol('WM_DELETE_WINDOW', self._quit)
        self.root.after(100, self._check_config)
        self.root.after(100, self._pump)

    def _load_custom_font(self):
        font_path = BASE_DIR / self.CUSTOM_FONT_FILE
        if font_path.exists() and sys.platform == 'win32':
            try:
                import ctypes
                ctypes.windll.gdi32.AddFontResourceExW(str(font_path), 0x10, 0)
            except OSError:
                pass

    def _center_window(self, left, top, right, bottom):
        self.root.update_idletasks()
        width = round(WINDOW_WIDTH * self.root._get_window_scaling())
        height = round(WINDOW_HEIGHT * self.root._get_window_scaling())
        x = left + (right - left - width) // 2
        y = top + max(0, (bottom - top - height - 40) // 2)
        if sys.platform == 'win32':
            import ctypes
            from ctypes import wintypes
            user32 = ctypes.windll.user32
            user32.GetParent.argtypes = [wintypes.HWND]
            user32.GetParent.restype = wintypes.HWND
            user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int,
                                            ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.UINT]
            hwnd = user32.GetParent(self.root.winfo_id()) or self.root.winfo_id()
            user32.SetWindowPos(hwnd, None, x, y, 0, 0, 0x0001 | 0x0004 | 0x0010)
        else:
            self.root.geometry(f"+{x}+{y}")

    def _schedule_fit(self, event):
        if event.widget is not self.root:
            return
        if self.fit_after is not None:
            self.root.after_cancel(self.fit_after)
        self.fit_after = self.root.after(250, self._update_fit)

    def _update_fit(self):
        self.fit_after = None
        left, top, right, bottom = _work_area(self.root)
        dpi = self.root._get_window_scaling() / self.fit_scale
        scale = _fit_scale(right - left, bottom - top, dpi)
        if abs(scale - self.fit_scale) > 0.001:
            self._apply_fit(scale)

    def _apply_fit(self, scale):
        self.fit_scale = scale
        ctk.set_widget_scaling(scale)
        ctk.set_window_scaling(scale)
        # Keep the logical dimensions fixed when CTk rounds physical pixels.
        self.root.minsize(WINDOW_WIDTH, WINDOW_HEIGHT)
        self.root.maxsize(WINDOW_WIDTH, WINDOW_HEIGHT)
        self.root.geometry(f"{WINDOW_WIDTH}x{WINDOW_HEIGHT}")

    def _bring_to_front(self):
        self.root.deiconify()
        self.root.attributes('-topmost', True)
        self.root.update_idletasks()
        self.root.after(100, lambda: self.root.attributes('-topmost', False))
        self.root.focus_force()

    def _build_ui(self):
        """构建界面"""
        main = ctk.CTkFrame(self.root, fg_color="transparent")
        main.pack(fill="both", expand=True, padx=25, pady=20)

        # 标题
        ctk.CTkLabel(main, text="GEE 遥感数据下载工具",
                     font=ctk.CTkFont(family=self.FONT_FAMILY, size=22, weight="bold")
                     ).pack(pady=(0, 20))

        # 配置区
        config_frame = ctk.CTkFrame(main)
        config_frame.pack(fill="x", pady=(0, 15))

        ctk.CTkLabel(config_frame, text="GEE 项目 ID",
                     font=ctk.CTkFont(family=self.FONT_FAMILY, size=14, weight="bold")
                     ).pack(anchor="w", padx=15, pady=(12, 5))

        self.project_entry = ctk.CTkEntry(config_frame, placeholder_text="如: ee-yourname",
                                          height=36, font=ctk.CTkFont(family=self.FONT_FAMILY, size=13))
        self.project_entry.pack(fill="x", padx=15, pady=(0, 5))

        ctk.CTkLabel(config_frame, text="在 code.earthengine.google.com 右上角查看",
                     text_color="gray", font=ctk.CTkFont(family=self.FONT_FAMILY, size=10)
                     ).pack(anchor="w", padx=15, pady=(0, 12))

        # 日志区
        log_frame = ctk.CTkFrame(main)

        ctk.CTkLabel(log_frame, text="运行状态",
                     font=ctk.CTkFont(family=self.FONT_FAMILY, size=14, weight="bold")
                     ).pack(anchor="w", padx=15, pady=(10, 5))

        self.log_text = ctk.CTkTextbox(log_frame, height=100,
                                       font=ctk.CTkFont(family=self.FONT_FAMILY, size=12))
        self.log_text.configure(state="disabled")

        self.worker_progressbar = ctk.CTkProgressBar(log_frame, height=12)
        self.worker_progressbar.set(0)

        self.worker_progress_label = ctk.CTkLabel(
            log_frame,
            text="等待下载任务...",
            text_color="gray",
            font=ctk.CTkFont(family=self.FONT_FAMILY, size=11)
        )
        self.worker_progress_label.pack(side="bottom", fill="x", padx=15, pady=(0, 4))
        self.worker_progressbar.pack(side="bottom", fill="x", padx=15, pady=(0, 8))
        self.log_text.pack(fill="both", expand=True, padx=15, pady=(0, 12))

        # 按钮区
        btn_frame = ctk.CTkFrame(main, fg_color="transparent")
        btn_frame.pack(side="bottom", fill="x")
        log_frame.pack(fill="both", expand=True, pady=(0, 15))

        btn_font = ctk.CTkFont(family=self.FONT_FAMILY, size=14, weight="bold")

        self.start_btn = ctk.CTkButton(btn_frame, text="启动服务", command=self._start_server,
                                       height=38, font=btn_font)
        self.start_btn.pack(side="left", expand=True, fill="x", padx=(0, 8))

        ctk.CTkButton(btn_frame, text="认证", command=self._authenticate,
                      height=38, font=btn_font, fg_color="#6c757d", hover_color="#5a6268"
                      ).pack(side="left", padx=(0, 8))

        ctk.CTkButton(btn_frame, text="退出", command=self._quit,
                      height=38, font=btn_font, fg_color="#dc3545", hover_color="#c82333"
                      ).pack(side="left")

    def _log(self, msg):
        self.log_text.configure(state="normal")
        self.log_text.insert("end", msg + "\n")
        self.log_text.see("end")
        self.log_text.configure(state="disabled")

    def _check_config(self):
        try:
            from gee_auth import GEEAuthManager
            project = GEEAuthManager().get_default_project()
            if project and project.get('project_id'):
                self.project_entry.insert(0, project['project_id'])
                self._log("已加载配置")
            else:
                self._log("首次运行，请输入 GEE 项目 ID")
        except Exception as exc:
            self._log(f"读取配置失败: {exc}")

    def _authenticate(self):
        self._log("启动认证...")
        def authenticate():
            try:
                apply_local_proxy()
                import ee
                ee.Authenticate(force=True)
                self.events.put(('log', '认证成功'))
            except Exception as exc:
                self.events.put(('log', f'认证失败: {exc}'))
        threading.Thread(target=authenticate, daemon=True).start()

    def _start_server(self):
        if self.starting or self.runtime or self.closing:
            return
        project = self.project_entry.get().strip()
        runtime = self.runtime_factory()
        if not project and not runtime.offline:
            messagebox.showwarning("提示", "请输入项目 ID", parent=self.root)
            return
        if project:
            os.environ['GEE_PROJECT'] = project
        else:
            os.environ.pop('GEE_PROJECT', None)
        self.starting = True
        self.start_btn.configure(state="disabled")
        self.project_entry.configure(state="disabled")
        self.log_text.configure(state="normal")
        self.log_text.delete("1.0", "end")
        self.log_text.configure(state="disabled")
        self._log("初始化中...")
        def start():
            try:
                apply_local_proxy()
                runtime.start()
            except (Exception, SystemExit) as exc:
                try:
                    runtime.close()
                finally:
                    message = '端口被占用或无法绑定，请检查端口设置' if isinstance(exc, SystemExit) else str(exc)
                    self.events.put(('start_failed', message))
            else:
                self.events.put(('started', runtime))
        threading.Thread(target=start, daemon=True).start()

    def _start_task_progress_monitor(self):
        since = datetime.now(timezone.utc).isoformat()
        db_path = Path(os.environ.get('GEE_DATA_DIR', BASE_DIR / 'data')) / 'download_tasks.db'
        def poll():
            while not self.progress_stop.is_set():
                try:
                    task = read_launcher_task(db_path, since)
                    if task:
                        self.events.put(('progress', task))
                except sqlite3.Error:
                    pass
                if self.progress_stop.wait(1):
                    break
        threading.Thread(target=poll, daemon=True).start()

    def _apply_task_progress(self, task):
        key = tuple(task.get(name) for name in ('task_id', 'status', 'progress', 'message', 'error_text'))
        if key == self.progress_key:
            return
        self.progress_key = key
        status = task['status']
        percent = max(0, min(100, float(task.get('progress') or 0)))
        message = task.get('message') or ''
        if status == 'running':
            label = f'任务进度 {percent:.0f}%'
            if message:
                label += f' | {message}'
        elif status == 'queued':
            label = message or '任务排队中...'
        else:
            label = {'completed': '下载完成', 'failed': '下载失败',
                     'cancelled': '任务已取消'}.get(status, message)
            detail = task.get('error_text') if status == 'failed' else message
            if detail and detail != label:
                label += f' | {detail}'
        self.worker_progressbar.set(percent / 100)
        color = {'completed': '#22863a', 'failed': '#dc3545',
                 'cancelled': '#946200'}.get(status, '#1f6aa5')
        self.worker_progress_label.configure(text=label, text_color=color)
        if status in ('completed', 'failed', 'cancelled'):
            self._log(label)

    def _close_runtime(self):
        if self.closing_runtime:
            return
        self.closing_runtime = True
        def close():
            try:
                self.runtime.close()
            finally:
                self.events.put(('closed', None))
        threading.Thread(target=close, daemon=True).start()

    def _quit(self):
        if not self.closing and messagebox.askokcancel("退出", "确定退出？"):
            self._begin_quit()

    def _begin_quit(self):
        self.closing = True
        self.progress_stop.set()
        self.start_btn.configure(state='disabled')
        if self.runtime:
            self._close_runtime()
        elif not self.starting:
            self.root.destroy()

    def _pump(self):
        if self.stop.is_set() and not self.closing:
            self._begin_quit()
            if not self.starting and not self.runtime:
                return
        try:
            while True:
                kind, value = self.events.get_nowait()
                if kind == 'started':
                    self.starting = False
                    self.runtime = value
                    if self.closing:
                        self._close_runtime()
                    else:
                        self._log(f'服务已启动: {value.url}')
                        self._log('请勿关闭此窗口')
                        self._start_task_progress_monitor()
                        def open_browser(url=value.url):
                            try:
                                opened = webbrowser.open(url)
                            except (OSError, webbrowser.Error):
                                opened = False
                            if not opened:
                                self.events.put(('log', f'浏览器打开失败，请手动访问: {url}'))
                        threading.Thread(target=open_browser, daemon=True).start()
                elif kind == 'start_failed':
                    self.starting = False
                    if self.closing:
                        self.root.destroy()
                        return
                    self._log(f'错误: {value}')
                    self.start_btn.configure(state='normal')
                    self.project_entry.configure(state='normal')
                elif kind == 'closed':
                    self.root.destroy()
                    return
                elif kind == 'progress' and not self.closing:
                    self._apply_task_progress(value)
                elif kind == 'log' and not self.closing:
                    self._log(value)
        except queue.Empty:
            pass
        self.root.after(100, self._pump)


def run(runtime_factory, stop):
    launcher = GEELauncher(runtime_factory, stop)
    launcher.root.mainloop()
