# GEE 遥感智算平台 V5.0

GEE 遥感智算平台是基于 Google Earth Engine（GEE）的遥感数据处理与下载工具。它提供浏览器地图工作台、后台下载队列和面向 AI Agent 的调用接口，可用于时序合成、单景检索、土地覆盖与地形数据处理、在线影像下载等任务。

V5.0 使用 Python 启动。日常操作由本机启动窗口和浏览器完成，下载任务由后台进程执行。Windows、macOS 和 Linux 可以使用同一套 Python 源码，目标机器需要安装相应 Python、地理计算依赖及图形环境。

## 快速开始

### 环境准备

安装 Conda 或 Miniforge，在 V5.0 目录执行：

```
conda env create -f environment.yml
conda activate gee-tool
```

`environment.yml` 使用 Python 3.12 和 conda-forge 安装 Tk、GDAL、Rasterio 等地理依赖，再安装 `requirements.txt` 中的 Python 包。已有环境也可以使用 `requirements.txt` 补齐依赖。GDAL、Tk 和 Rasterio 建议通过 conda-forge 安装，以便匹配目标平台的本地库。

本机已配置 `geepy12` 时，可在激活该环境后启动：

```sh
conda activate geepy12
python start.py
```

不同电脑上的环境名称可以不同。迁移后请检查该环境的依赖、GEE 项目、登录凭据、网络与下载目录。

### 启动工作台

- **Windows**：在文件管理器中双击 `启动.cmd`。
- **macOS**：双击 `启动.command`。
- **Windows、macOS、Linux**：在已激活的环境中进入 V5.0 目录，运行 `python start.py`。Linux 显示启动窗口需要可用的图形桌面和 Tk。

启动窗口出现后，填写或确认 Google Cloud 项目 ID，必要时点击“认证”，然后点击“启动服务”。服务准备好后，程序会打开浏览器工作台。浏览器地址默认为：

```text
http://127.0.0.1:5000/
```

`启动.cmd` 和 `启动.command` 会优先查找项目内 `.venv`，然后尝试已激活的非 base Conda 环境，再查找 Conda 安装目录中的 `gee-tool` 或 `geepy12`。请以启动窗口显示的实际环境为准。

关闭浏览器页面不会自动停止后台服务；关闭启动窗口会结束本次启动的服务和下载进程。运行下载任务期间请保持启动窗口打开。

### 仅启动后台服务

供 AI Agent 或脚本调用时，可以省略启动窗口：

```sh
python start.py --headless
python start.py --headless --port 5010
python start.py --headless --offline
```

- `--headless` 启动本机 HTTP 服务和下载 worker。
- `--port` 指定监听端口，默认 5000。
- `--offline` 跳过 Earth Engine 初始化。目录查询和使用本地范围的在线影像功能仍可用，在线影像本身需要网络。
- 在终端按 `Ctrl+C` 停止本次后台服务。服务监听本机地址，不作为公网服务发布。

## GEE 项目与认证

GEE 功能需要可用的 Google 账号凭据、已启用 Earth Engine 的 Google Cloud 项目，以及当前账号对该项目的使用权限。

1. 在启动窗口填写项目 ID。已有默认项目时，窗口会读取本机配置。
2. 首次使用或凭据失效时，点击“认证”，按浏览器中的 Google 授权流程操作。
3. 认证结束后点击“启动服务”，查看启动窗口的连接状态。
4. 已有有效凭据时可以直接启动服务。后台模式使用 `config.json` 中的默认项目，也可以通过 `GEE_PROJECT` 环境变量指定。

认证凭据由 Earth Engine 客户端管理。不要把凭据文件、授权码或访问令牌放进项目文档、代码或聊天记录。项目 ID 保存在本机配置或由环境变量提供。

登录 Google 成功后，项目权限仍需满足 GEE 使用要求。遇到 403 时，请检查所选项目、Earth Engine API、项目注册状态以及当前账号的项目权限。

## 地图工作台

工作台左侧提供公共研究区域输入和四个功能页签，右侧显示地图。页面还提供任务中心、下载路径设置、地图图层和像元检查功能。

### 研究区域

可在公共区域填写省、市、县，或提供 GEE Asset ID、本地 SHP 路径，再点击“加载 / 预览矢量”。AI 接口还支持 GeoJSON；在线影像接口可直接使用经纬度范围或点位参数。

使用本地 SHP 时，请保证相关文件完整且路径可读。使用行政区或 Asset 时，请检查区域名称、数据访问权限及地图预览范围。正式下载前建议先在地图中核对研究区。

### 时序分析

时序分析页支持光学、SAR 和 MODIS 产品。页面提供 Landsat 原始数据、Landsat 年度合成、Sentinel-2、Sentinel-1、HLSL30、HLSS30 和 HLS 融合等数据源，具体可选参数随数据源变化。

典型流程：

1. 设置并预览研究区。
2. 选择光学、SAR 或 MODIS 产品，再设置数据源、卫星和时间范围。
3. 按任务选择时间粒度、合成方法、质量控制、波段或指数。
4. 运行分析并检查预览图层或合成影像列表。
5. 根据需要计算区域均值和标准差、导出统计 CSV，或提交影像 / 指数下载。
6. 在任务中心查看进度和结果。

页面支持保存、加载和删除参数模板。传感器的数据覆盖时间、可用波段、分辨率和质量控制选项各不相同，应根据具体产品检查。

### 单景下载

选择研究区、卫星和时间范围，设置筛选条件后检索影像。选中影像可先预览，再选择下载波段及输出选项。页面提供单景下载和批量下载入口，结果通过任务中心跟踪。

### 土地覆盖与地形

选择数据集及其支持的年份或时间范围，先预览再提交下载。不同数据集提供的分类、重分类、地形波段和年份范围不同；请以工作台中的数据集信息为准。

### 在线影像

在线影像页支持基于区域或点位组织下载，并提供范围估算、地图预览和下载功能。Wayback 工作流可以探测区域内的可用发布档期，再选择档期下载。**发布档期与影像实际拍摄日期是两个不同概念**，使用历史影像时应结合数据来源和元数据核对。

下载前建议先估算范围和瓦片数量，再检查目标数据源、缩放级别、网络及输出路径。GEE 离线模式下，本地范围在线影像仍需要连接相应影像服务。

### 地图与指数工具

工作台地图可用于查看研究区、预览影像与图层，并支持像元检查。指数计算器提供公式校验、可视化参数和导出入口；使用自定义公式时，需要确认波段名称与所选数据源相匹配。

## 任务中心与结果

下载通过后台任务队列执行。任务提交后获得任务 ID，并不代表文件已经下载完成。

| 状态          | 含义              |
| ----------- | --------------- |
| `queued`    | 等待执行            |
| `running`   | 正在执行            |
| `completed` | 已完成，可查看结果路径     |
| `failed`    | 执行失败，应查看错误信息和日志 |
| `cancelled` | 已取消             |

任务中心支持刷新、查看历史任务、取消或重试、打开输出目录和查看运行日志，具体按钮随任务状态和结果显示。对于 AI 调用，完成后的 `result.saved_files` 是实际产物路径，失败时应读取 `error`。

程序默认输出到用户目录下的 `Downloads/GEE_Export`，并按功能分为 `TimeSeries`、`SingleScene`、`LandCover` 和 `OnlineImagery`。可通过工作台顶部的下载路径设置调整根目录；部分任务也支持自定义输出路径。

长时间任务会受区域大小、分辨率、影像数量、GEE 计算和网络影响。较大范围应先预览和估算，必要时使用页面提供的分块选项。

## AI Agent 调用

V5.0 提供 Python SDK、JSON 命令行、HTTP 和 MCP stdio 接口。启动服务后，先读取能力目录，再按示例和实际业务参数调用。完整操作列表、输入示例和工作流见 [AGENT_API.md](AGENT_API.md)。

### 命令行

在 V5.0 目录中，启动后台服务后另开终端：

```sh
python agent.py capabilities
python agent.py call health
python agent.py call tile_sources
python agent.py call tasks
python agent.py wait TASK_ID --timeout 3600
```

`TASK_ID` 替换为提交下载返回的实际编号。带参数的调用支持 `--params` 接收 JSON 字符串、`@参数文件路径` 或 `-` 标准输入。不同系统终端的引号规则不同，复杂参数建议使用 UTF-8 JSON 文件。`wait` 等待终态；超时不会自动取消后台任务。

### Python SDK

```python
from gee_tool import Client

client = Client()
print(client.call('health'))
print(client.capabilities()['operations']['download_timeseries']['example'])
```

`Client` 连接已经启动的本机服务，不会自动启动后台。提交下载后使用 `client.wait(task_id)` 或 `client.call('task', {'task_id': task_id})` 查询状态，并在 `completed` 后读取实际结果路径。

### HTTP 与 MCP

本机服务提供：

- `GET /api/health`：检查服务、GEE 初始化和 worker 状态。
- `GET /api/agent`：读取操作目录、参数示例和接口链接。
- `GET /api/agent/openapi.json`：读取 OpenAPI 结构。
- `POST /api/agent/call`：以 `operation` 和 `params` 调用已登记操作。

`mcp_server.py` 提供 `gee_capabilities`、`gee_call`、`gee_wait`。MCP 适配器连接现有本机服务；客户端配置需要填写目标电脑上 Python 和 `mcp_server.py` 的绝对路径。默认服务地址可通过 `GEE_TOOL_URL` 调整。MCP 配置示例位于 `../release_backups/V5.0-development-20261204/examples/mcp-config.json`。

参数示例用于说明结构。实际任务需先通过目录操作选择有效数据集、影像 ID、年份或上一步产生的缓存键，并检查区域、分辨率及输出参数。

## 配置与文件

| 文件或目录                     | 用途                   |
| ------------------------- | -------------------- |
| `start.py`                | 启动窗口及无界面后台入口         |
| `启动.cmd`、`启动.command`     | Windows 和 macOS 启动脚本 |
| `app.py`、`routes/`        | 本机 HTTP 服务与业务接口      |
| `gee_tool/`               | 启动、运行管理及 Agent 客户端   |
| `processors/`、`services/` | 遥感处理、下载、任务和辅助服务      |
| `index.html`、`static/`    | 浏览器工作台及静态资源          |
| `config.json`             | 本机 GEE 项目等配置         |
| `config.example.json`     | 配置结构示例               |
| `user_config.json`        | 用户下载路径等设置            |
| `data/download_tasks.db`  | 下载任务数据库              |
| `logs/`                   | 程序和 worker 日志        |
| `AGENT_API.md`            | Agent 接口与调用流程        |

常用环境变量：

| 变量                                                                      | 用途                 |
| ----------------------------------------------------------------------- | ------------------ |
| `GEE_PROJECT`                                                           | 指定 GEE 项目 ID       |
| `GEE_TOOL_URL`                                                          | 指定 Agent 连接的本机服务地址 |
| `GEE_DATA_DIR`                                                          | 指定任务数据库等运行数据目录     |
| `GEE_LOG_DIR`                                                           | 指定日志目录             |
| `GEE_BASE_DIR`                                                          | 指定默认下载根目录          |
| `GEE_DOWNLOAD_DIR`、`GEE_SINGLE_DIR`、`GEE_LANDCOVER_DIR`、`GEE_TILES_DIR` | 指定各类默认下载目录         |
| `GEE_TIMEOUT`                                                           | GEE 操作超时配置         |

工作台保存的用户路径配置可能覆盖默认路径。查看实际路径可使用页面设置或 `python agent.py call download_path`。

## 运行机制

程序在本机启动 HTTP 服务与独立下载 worker。浏览器工作台和 AI 客户端通过同一套业务接口提交任务，任务状态保存在 SQLite 数据库。下载任务应以终态和实际文件为准。

同一个数据目录使用单实例锁；如果已有服务占用数据目录，应连接已有服务，或先正常停止旧实例。worker 异常退出时，运行管理器会尝试重启并处理需要恢复的任务。关闭启动窗口或停止拥有服务的后台进程时，本次下载 worker 也会停止。

## 常见问题

### 显示服务已启动、端口被占用，或再次启动失败

可能已有后台服务。先在浏览器打开 `http://127.0.0.1:5000/`，或执行 `python agent.py call health`。如果已有实例正常工作，可以直接使用它。确认具体实例和任务状态后再停止旧进程；不要随意结束其他程序。若端口被其他程序占用，可在后台模式使用 `--port`，并通过 `GEE_TOOL_URL` 或 CLI 的 `--url` 指定相同地址。

### GEE 未初始化或认证失败

检查网络、Google 登录凭据、项目 ID、Earth Engine 项目开通情况及账号权限。启动窗口可手动发起认证。后台服务的 `/api/health` 中 `gee_initialized` 为 `false` 时，依赖 GEE 的操作无法正常执行。网络受限时也需要检查本机代理设置。

### 找不到 Python、GDAL、Tk 或其他模块

确认实际启动的 Python 来自预期 Conda 环境。在该环境中检查 `environment.yml` 和 `requirements.txt` 所需依赖。切换电脑或操作系统后，请为目标平台重新安装本地地理库。Linux 使用图形启动窗口时还需要桌面显示环境。

### 任务已提交但找不到文件

打开任务中心或查询任务 ID，确认状态为 `completed`，并查看实际输出路径。若状态为 `failed`，查看错误和运行日志；若任务还在排队或执行，请继续等待。检查磁盘空间、目录写入权限、研究区与时间范围也有助于定位问题。

### 检索不到影像或预览为空

核对研究区、时间、卫星、数据集覆盖和筛选条件。过严的云质量筛选可能减少可用影像。确认图层是否已加载，再根据业务需求调整条件。

### AI 调用失败

确认本机服务已启动、端口一致，并先查询 `health` 和能力目录。提交的 operation、参数类型、数据集、影像 ID 和上游缓存键需要有效。完整参数与调用示例见 [AGENT_API.md](AGENT_API.md)。

## 维护与验证

运行目录提供 `python -m gee_tool.doctor`，用于检查主要 Python 依赖和本机环境。该检查不等同于全部遥感产品下载验收。

开发测试、历史验收工具及报告归档在 `../release_backups/V5.0-development-20261204/`。需要执行归档测试时，应按该目录说明准备测试运行环境，并使用独立的 `GEE_DATA_DIR`、`GEE_LOG_DIR`，避免影响现有任务记录。

## 公开版配置

克隆仓库后，在包含 `start.py` 的仓库根目录执行上面的命令。行政区下拉列表依赖自备的 Earth Engine FeatureCollection，需包含 `Province`、`City`、`County` 字段。启动前将环境变量 `GEE_COUNTY_ASSET_ID` 设为有权访问的资产路径。未配置时行政区列表为空，可使用地图绘制或本地矢量指定研究区。

## 许可

项目原创代码采用 MIT 许可。随附的 Leaflet、Chart.js、Tailwind CSS、Font Awesome 和霞鹜文楷保留各自许可，见 `licenses/`。数据及在线服务由各提供方授权。
