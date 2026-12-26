"""MCP stdio adapter. Connects to a separately supervised local service."""
from mcp.server.fastmcp import FastMCP
from .client import Client

mcp = FastMCP('GEE Remote Sensing', instructions=(
    '先用 gee_capabilities 查功能与参数示例，再用 gee_call 调用。'
    '下载返回 task_id；用 task 查询产物与错误。底层服务须先以 start.py --headless 启动。'))
client = Client()


@mcp.tool()
def gee_capabilities() -> dict:
    """列出遥感分析、MODIS、土地覆盖、指数、影像下载及任务管理接口与参数示例。"""
    return client.capabilities()


@mcp.tool()
def gee_call(operation: str, params: dict | None = None) -> dict:
    """调用目录中的功能。下载返回 task_id；task 返回进度和结果文件。"""
    return client.call(operation, params)


@mcp.tool()
def gee_wait(task_id: str, timeout: float = 30, interval: float = 2) -> dict:
    """等待任务终态。默认最多等待30秒，超时后任务继续运行，可再次查询。"""
    return client.wait(task_id, min(timeout, 60), interval)


if __name__ == '__main__':
    mcp.run(transport='stdio')
