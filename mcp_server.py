"""Absolute-path MCP entry point; does not change the caller's cwd."""
from gee_tool.mcp_server import mcp

if __name__ == '__main__':
    mcp.run(transport='stdio')
