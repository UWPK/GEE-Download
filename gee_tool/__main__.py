import argparse
import json
import sys
from pathlib import Path
from .client import Client, ToolError


def main(argv=None):
    parser = argparse.ArgumentParser(description='GEE agent 工具；标准输出始终为 JSON')
    parser.add_argument('--url', default=None)
    sub = parser.add_subparsers(dest='command', required=True)
    sub.add_parser('capabilities')
    call = sub.add_parser('call')
    call.add_argument('operation')
    call.add_argument('--params', default='{}', help='JSON 对象，或 @参数文件.json，或 - 从 stdin 读取')
    wait = sub.add_parser('wait')
    wait.add_argument('task_id')
    wait.add_argument('--timeout', type=float, default=3600)
    wait.add_argument('--interval', type=float, default=2)
    args = parser.parse_args(argv)
    try:
        client = Client(args.url)
        if args.command == 'capabilities':
            result = client.capabilities()
        elif args.command == 'wait':
            result = client.wait(args.task_id, args.timeout, args.interval)
        else:
            raw = args.params
            if raw.startswith('@'):
                raw = Path(raw[1:]).read_text(encoding='utf-8')
            elif raw == '-':
                raw = sys.stdin.read()
            result = client.call(args.operation, json.loads(raw))
        print(json.dumps(result, ensure_ascii=False, allow_nan=False))
        return 1 if result.get('task', {}).get('status') in ('failed', 'cancelled') else 0
    except (ToolError, ValueError, OSError) as exc:
        print(json.dumps({'success': False, 'message': str(exc),
                          'details': getattr(exc, 'details', {})}, ensure_ascii=False))
        return 1


if __name__ == '__main__':
    sys.exit(main())
