# Agent 调用接口

## 最短调用路径

在程序目录中使用当前 Python 环境执行以下命令。

1. 用本目录 `python start.py --headless` 启动本机 API 服务和下载进程，无需打开网页或桌面窗口。
2. Agent 读取 `GET /api/agent` 的 JSON，获取操作名、参数示例和 Earth Engine 要求。CLI 的 `capabilities` 和 MCP 的 `gee_capabilities` 也提供操作目录。
3. 下载返回 task_id 后轮询 task。completed、failed、cancelled 为终态；failed 要读取 error，不能将“已提交”报告为“已下载”。

## CLI：可从任意工作目录调用

在程序目录中运行：

```sh
python agent.py capabilities
python agent.py call health
```

从其他目录调用时，请将 agent.py 写为本机绝对路径。

`call 操作名 --params '{JSON对象}'`；也可传 `--params @/绝对路径/参数.json` 或 `--params -` 从 stdin 读取。标准输出为一个 JSON 对象，失败退出码为 1；进度和服务日志不混入此输出。`wait TASK_ID --timeout 3600` 等待任务终态，失败、取消、超时的退出码均为 1；超时不取消任务。

CLI 的参数 `--url` 放在 call/wait 前。默认地址从 GEE_TOOL_URL 读取，未设置时为 http://127.0.0.1:5000。仅连接本机服务。

## Python SDK

将程序根目录放入 Python 路径后：

```python
from gee_tool import Client

client = Client()
print(client.call('health'))
print(client.capabilities())

# 先获取参数示例，再填写真实范围与数据源。
params = client.capabilities()['operations']['download_modis']['example']
# 用任务需要的参数替换 params。
submission = client.call('download_modis', params)
result = client.wait(submission['task_id'], timeout=3600)
if result['task']['status'] != 'completed':
    raise RuntimeError(result['task']['error'] or result['task']['status'])
print(result['task']['result']['saved_files'])
```

Client 不自动启动服务，不更改当前目录，不读取凭据，不初始化 GEE。失败抛 ToolError，details 保留服务业务错误。wait 返回任务终态；Python 调用方应自行检查 status。

## MCP stdio

客户端 MCP 配置示例已生成在 `../release_backups/V5.0-development-20261204/examples/mcp-config.json`。将示例中的 command 改为当前环境 Python 的绝对路径，args 改为本机 mcp_server.py 的绝对路径，就不依赖 MCP 客户端当前目录。该适配器连接已运行的服务，不会自行启动第二份下载进程。只需启动服务一次，多个 agent 共用队列。

工具：

- gee_capabilities：所有操作的功能、参数示例和 GEE 要求。
- gee_call(operation, params)：通用调用，包含预览、统计、目录、下载、任务状态、取消和重试。
- gee_wait(task_id, timeout=30, interval=2)：最多等待 60 秒，超时后任务继续运行。长任务建议重复查询 task。

## HTTP 与接口描述

- `GET /api/health`：服务、GEE 和 worker 状态。
- `GET /api/agent` 返回只读 JSON 目录，`links` 包含健康状态、OpenAPI 说明和调用路径。原路径 `GET /api/agent/capabilities` 返回同一份内容。
- `GET /api/agent/openapi.json`：OpenAPI 3.1 路径与通用参数结构。
- `POST /api/agent/call`：`{"operation":"tile_sources","params":{}}`。

OpenAPI 中的业务参数采用可扩展对象，业务字段仍由原路由校验；它不是每个数据源全部字段的严格 JSON Schema。参数示例是起点，带空 image_id、dataset 或 analysis_key 的操作须先查询相应目录或上游结果。全部已登记操作对应原业务路由，SDK 和统一调用不会绕开已有参数验证。

## 常用流程

- 估算在线影像：tile_sources → resolve_tile_bounds → download_tiles → task。
- Wayback：tile_sources → wayback_versions → 将所选 release 填入 versions → download_tiles → task。发布档期和拍摄日期不同，沿用原程序元数据。
- 光学/SAR 时序：index_library → analyze → timeseries_stats 或 download_timeseries → task。
- MODIS：modis_products → preview_modis 或 download_modis → task。
- 土地覆盖/地形：landcover_datasets → 选 dataset 和年份 → preview_landcover 或 download_landcover → task。
- 单景：search_images → 选 image_id → preview_single 或 download_single → task。
- 指数：index_library → validate_formula → preview_index 或 download_index → task。

精细日期模式（`time_mode=date_range`）从有效的 `start_date`、`end_date`（YYYY-MM-DD）自动推导起止年月，覆盖单独传入的年月。

ROI：GEE 分析支持 use_geojson=true + geojson、local_shp、asset_id 或原行政区参数。在线影像可直接传 bbox=[西,南,东,北]，无需 GEE。bbox 为经纬度；不跨 180° 经线。

科学计算、掩膜、定标和输出精度沿用原计算模块；本次改造集中在 Mac 运行、启动生命周期和调用接口。不要把模拟测试当成真实 Earth Engine 下载验收。

## BAP 最佳可用像元合成

在 `analyze`、`download_timeseries`、`preview_index`、`download_index` 中指定 `composite_method="BAP"`。数据源可选 `Landsat原始数据` 或 `Sentinel-2`。沿用上文 SDK 客户端，运行前请按研究区和时间修改示例参数。

```python
params = client.capabilities()['operations']['download_timeseries']['example'].copy()
params.update(
    data_source='Sentinel-2', download_type='image', selected_bands=['Red', 'NIR'],
    composite_method='BAP',
    bap=dict(target_date='07-15', date_weight=0.35, cloud_weight=0.30,
             atmosphere_weight=0.25, sensor_weight=0.10, cloud_distance_m=1500,
             outputs=['bap_date', 'bap_score', 'bap_sensor']),
)
preview = client.call('analyze', params)
if preview['success']:
    task_id = client.call('download_timeseries', params)['task_id']
```

每个像元从有效观测中选择加权得分最高的一景，所有波段取自该景。目标日期默认留空，使用各窗口中点。`MM-DD` 取距中点最近的年度日期，平年将 02-29 调整为 02-28。`YYYY-MM-DD` 固定为同一天。目标日期只影响评分，候选影像仍限于窗口内。

四项权重默认值如示例，必须非负且总和大于零，计算时自动归一化。日期分随时间差线性下降。距云和云影越远分数越高，达到阈值后满分，阈值范围为 1–10000 米。大气分采用 Landsat 的质量信息或 Sentinel-2 的 Cloud Score+。传感器分对 Landsat 5、7、8、9 分别为 0.70、0.75、0.95、1，Sentinel-2 统一为 1。

时序影像下载默认只输出所选影像波段。`bap.outputs` 可按需另存独立 Float32 GeoTIFF。`bap_date` 为自 1970-01-01 UTC 起的天数，`bap_score` 为 0–1 得分，`bap_sensor` 为 Landsat 任务号或 Sentinel-2 的 20。
