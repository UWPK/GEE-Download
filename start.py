"""Cross-platform Python launcher. No GUI, network or cwd side effects on import."""
import argparse
import signal
import threading


def main(argv=None):
    parser = argparse.ArgumentParser(description='GEE 遥感智算平台 · Python 版')
    parser.add_argument('--headless', action='store_true', help='只启动 agent/API 服务')
    parser.add_argument('--offline', action='store_true', help='跳过 Earth Engine 连接；本地范围在线影像仍可用')
    parser.add_argument('--port', type=int, default=5000)
    args = parser.parse_args(argv)
    from gee_tool.runtime import Runtime
    stop = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.set())

    def make_runtime():
        return Runtime(port=args.port, offline=args.offline)

    if not args.headless:
        from gee_tool.launcher import run
        return run(make_runtime, stop)

    from utils.launch_env import apply_local_proxy
    apply_local_proxy()
    runtime = make_runtime()
    try:
        runtime.start()
        print(f'GEE 服务已启动：{runtime.url}', flush=True)
        stop.wait()
    finally:
        runtime.close()


if __name__ == '__main__':
    main()
