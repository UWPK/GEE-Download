"""Launcher-side environment helpers (proxy + port probe).

Kept out of start.py so unit tests can cover them without loading Tk / GEE.
"""

import os
import socket
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

# HTTP 代理常见端口。不含：
# - 8888：Jupyter 默认端口，本项目用户经常同时开着
# - 1080 / 10808：多为 SOCKS，用 http:// 前缀注入后 GEE 流量不通
HTTP_PROXY_CANDIDATES = (7897, 7890, 10809, 1081, 7891)
SOCKS_PORTS = frozenset({1080, 10808})
# 国内代理常要先建到 Google 的上游隧道才回 200；0.4s 会间歇漏检。
# 启动只探测一次，1.5s 的代价可接受。
_PROXY_PROBE_TIMEOUT_SEC = 1.5


def env_has_proxy():
    """用户已经设置了 HTTP(S)_PROXY 时不要覆盖。"""
    keys = ('HTTPS_PROXY', 'https_proxy', 'HTTP_PROXY', 'http_proxy')
    return any(os.environ.get(key) for key in keys)


def looks_like_http_proxy(host, port, timeout=_PROXY_PROBE_TIMEOUT_SEC):
    """对候选端口发 CONNECT，确认对端真是 HTTP 代理而不是随便一个 TCP 服务。"""
    try:
        with socket.create_connection((host, port), timeout=timeout) as sock:
            sock.settimeout(timeout)
            sock.sendall(
                b'CONNECT earthengine.googleapis.com:443 HTTP/1.1\r\n'
                b'Host: earthengine.googleapis.com:443\r\n\r\n'
            )
            data = sock.recv(256)
    except OSError:
        return False
    if not data.startswith(b'HTTP/'):
        return False
    parts = data.split(None, 2)
    if len(parts) < 2:
        return False
    try:
        status = int(parts[1])
    except ValueError:
        return False
    # 200 隧道成功；407 需要代理认证（仍然是代理）；403 有的代理拒绝未授权 CONNECT
    return status in (200, 201, 204, 403, 407)


def detect_local_proxy(candidates=HTTP_PROXY_CANDIDATES):
    """返回 ('http', port) 或 None。已有环境变量时直接放弃探测。"""
    if env_has_proxy():
        return None
    for port in candidates:
        if port in SOCKS_PORTS:
            continue
        if not looks_like_http_proxy('127.0.0.1', port):
            continue
        return ('http', int(port))
    return None


def apply_local_proxy():
    """探测成功则写入 HTTP(S)_PROXY，返回 ('http', port) 或 None。"""
    found = detect_local_proxy()
    if not found:
        return None
    scheme, port = found
    url = f'{scheme}://127.0.0.1:{port}'
    os.environ['HTTP_PROXY'] = url
    os.environ['HTTPS_PROXY'] = url
    return found


def read_launcher_task(db_path, since):
    """Read progress without creating a database or changing task state.

    Active tasks take precedence. Recent terminal tasks remain visible so a
    task finishing between two polls still updates the launcher.
    """
    path = Path(db_path)
    if not path.is_file():
        return None
    with closing(sqlite3.connect(
            path.resolve().as_uri() + '?mode=ro', uri=True, timeout=0.2)) as conn:
        conn.row_factory = sqlite3.Row
        row = conn.execute(
            """
            SELECT task_id, status, progress, message, error_text
            FROM download_tasks
            WHERE status IN ('running', 'queued')
               OR (status IN ('completed', 'failed', 'cancelled')
                   AND finished_at >= ?)
            ORDER BY CASE status WHEN 'running' THEN 0 WHEN 'queued' THEN 1 ELSE 2 END,
                     CASE WHEN status IN ('running', 'queued') THEN created_at END ASC,
                     finished_at DESC, created_at DESC
            LIMIT 1
            """,
            (since,),
        ).fetchone()
    return dict(row) if row else None


def find_available_port(host, preferred_port, scan_range=10):
    """返回第一个能独占绑定的端口；全部被占则 None。

    Windows 上绝不能设 SO_REUSEADDR：它会让 bind 在端口已被 LISTEN 时也成功，
    双开程序就会抢同一个端口。改用 SO_EXCLUSIVEADDRUSE。
    """
    preferred_port = int(preferred_port)
    scan_range = int(scan_range)
    for offset in range(scan_range + 1):
        candidate = preferred_port + offset
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            try:
                sock.bind((host, candidate))
            except OSError:
                continue
        return candidate
    return None
