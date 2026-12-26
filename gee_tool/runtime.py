"""Owned Python worker + local HTTP server, with a single-instance lock."""
import errno
import logging
import os
from pathlib import Path
import subprocess
import sys
import threading

ROOT = Path(__file__).resolve().parents[1]


class Runtime:
    def __init__(self, port=5000, offline=False):
        self.port = port
        self.offline = offline
        self.worker = None
        self.server = None
        self.thread = None
        self._stop = threading.Event()
        self._lock = None
        self._worker_log = None

    def start(self):
        if self._lock is not None:
            raise RuntimeError('当前服务已经启动')
        self._stop.clear()
        from .environment import configure
        configure()
        from config import Config
        from werkzeug.serving import make_server
        data = Config.DATA_DIR
        data.mkdir(parents=True, exist_ok=True)
        self._lock = (data / 'service.lock').open('a+b')
        try:
            if sys.platform == 'win32':
                import msvcrt
                self._lock.seek(0, os.SEEK_END)
                if self._lock.tell() == 0:
                    self._lock.write(b'\0')
                    self._lock.flush()
                self._lock.seek(0)
                msvcrt.locking(self._lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self._lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            self._lock.close()
            self._lock = None
            if exc.errno in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                raise RuntimeError('此文件夹的服务已经启动，请连接现有服务或先将其关闭') from exc
            raise
        try:
            from app import app, init_app
            app.config['GEE_RUNTIME'] = self
            # Bind before remote auth or worker creation. Port collisions leave no orphan worker.
            self.server = make_server('127.0.0.1', self.port, app, threaded=True)
            self.port = self.server.server_port
            if not self.offline:
                init_app()
            Path(Config.LOG_DIR).mkdir(parents=True, exist_ok=True)
            self._worker_log = (Path(Config.LOG_DIR) / 'worker.log').open('a', encoding='utf-8')
            self._start_worker()
            self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
            self.thread.start()
            self._monitor = threading.Thread(target=self._watch_worker, daemon=True)
            self._monitor.start()
            return self
        except BaseException:
            self.close()
            raise

    @property
    def url(self):
        return f'http://127.0.0.1:{self.port}'

    def _start_worker(self):
        env = dict(os.environ)
        if self.offline:
            env['GEE_OFFLINE'] = '1'
        self.worker = subprocess.Popen(
            [sys.executable, str(ROOT / 'download_worker.py'), '--requeue'],
            cwd=ROOT, env=env, stdin=subprocess.DEVNULL,
            stdout=self._worker_log, stderr=subprocess.STDOUT,
        )

    def _watch_worker(self):
        failures = 0
        while not self._stop.wait(2):
            if self.worker.poll() is None:
                continue
            failures = min(failures + 1, 10)
            if self._stop.wait(min(2 ** failures, 30)):
                return
            try:
                self._start_worker()
            except OSError:
                logging.getLogger(__name__).exception('下载 worker 重启失败，将继续重试')

    def close(self):
        self._stop.set()
        monitor = getattr(self, '_monitor', None)
        if monitor:
            monitor.join(timeout=5)
        if self.server:
            if self.thread and self.thread.is_alive():
                self.server.shutdown()
                self.thread.join(timeout=5)
            self.server.server_close()
            self.server = None
        if self.worker and self.worker.poll() is None:
            self.worker.terminate()
            try:
                self.worker.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.worker.kill()
                self.worker.wait(timeout=5)
        if self._worker_log:
            self._worker_log.close()
            self._worker_log = None
        if self._lock:
            if sys.platform == 'win32':
                import msvcrt
                self._lock.seek(0)
                msvcrt.locking(self._lock.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(self._lock, fcntl.LOCK_UN)
            self._lock.close()
            self._lock = None
