# 前端依赖本地化

`index.html` 会**优先**加载本目录下的文件，加载失败才回落到 CDN。

本工具是离线打包的单机应用，常见使用环境（内网、CDN 被墙）下纯 CDN 会导致
`L` / `Chart` 未定义，而页面初始化是 async 的 —— 表现为「样式全丢 + 地图一片灰 +
所有按钮点了没反应」。把下面 5 个文件放到本目录即可完全离线运行。

| 目标文件名 | 下载地址 |
|---|---|
| `leaflet.css` | https://unpkg.com/leaflet@1.9.4/dist/leaflet.css |
| `leaflet.js` | https://unpkg.com/leaflet@1.9.4/dist/leaflet.js |
| `chart.umd.js` | https://cdn.jsdelivr.net/npm/chart.js |
| `tailwind.js` | https://cdn.tailwindcss.com |
| `fontawesome.min.css` | https://cdnjs.cloudflare.com/ajax/libs/font-awesome/6.4.0/css/all.min.css |

一条命令下载全部（在本目录下执行）：

```bash
curl -L -o leaflet.css        https://unpkg.com/leaflet@1.9.4/dist/leaflet.css
curl -L -o leaflet.js         https://unpkg.com/leaflet@1.9.4/dist/leaflet.js
curl -L -o chart.umd.js       https://cdn.jsdelivr.net/npm/chart.js
curl -L -o tailwind.js        https://cdn.tailwindcss.com
curl -L -o fontawesome.min.css https://cdnjs.cloudflare.com/ajax/libs/font-awesome/6.4.0/css/all.min.css
```

注意：FontAwesome 的 CSS 还会引用 `../webfonts/*`，完全离线需要同时下载字体文件
并按 `static/webfonts/` 放置；仅缺字体时图标显示为方块，不影响功能。

**Leaflet 还需要 `images/` 子目录**（marker 图标）：
```bash
mkdir -p images && cd images
curl -L -O https://unpkg.com/leaflet@1.9.4/dist/images/marker-icon.png
curl -L -O https://unpkg.com/leaflet@1.9.4/dist/images/marker-icon-2x.png
curl -L -O https://unpkg.com/leaflet@1.9.4/dist/images/marker-shadow.png
curl -L -O https://unpkg.com/leaflet@1.9.4/dist/images/layers.png
curl -L -O https://unpkg.com/leaflet@1.9.4/dist/images/layers-2x.png
```
