# GEE 工具工作约定

这是已存在的 Python 遥感工具，不需要为每项遥感任务重写计算程序。

- 先读 AGENT_API.md。默认使用 `python agent.py capabilities` 查现有能力，再通过 CLI、Python Client 或 MCP 调用。
- 启动入口为 start.py，默认显示 gee_tool/launcher.py 的 V4.0 启动窗口，点击「启动服务」后自动打开 index.html/static 网页工作台。`--headless` 只运行本机服务与下载 worker。
- 下载是异步任务。拿到 task_id 后查询终态和 saved_files，不能把提交成功当成产物完成。
- 配置使用本机 config.json 或 GEE_PROJECT；不把项目 ID、凭据、token 写入代码、文档或测试。不要自动执行 OAuth。
- 尊重已有 data/ 数据、任务数据库和用户输出。验证任务使用临时 GEE_DATA_DIR、GEE_LOG_DIR。
- requirements.txt + environment.yml 描述依赖。不要恢复 Windows EXE、PyInstaller、PowerShell 或 Node 依赖。
- 本目录为运行目录；开发测试、验收工具和历史报告归档于 ../release_backups/V5.0-development-20261204。维护时可将 tests、tools、pytest.ini、run_tests.py 恢复到本目录运行检查。
