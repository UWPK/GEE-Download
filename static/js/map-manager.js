/**
 * 地图与图层管理模块
 */

/**
 * HTML 转义。用于所有 innerHTML 模板插值。
 *
 * 图层名对指数计算器而言完全由用户控制（"输出波段名"文本框），
 * 一个英文撇号就能破坏内联属性的语法，让该图层的显隐复选框彻底失灵且无报错；
 * 恶意输入还能拼出可执行的 onchange。
 */
function escapeHtml(value) {
    return String(value ?? '').replace(/[&<>"']/g, ch => ({
        '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'
    })[ch]);
}

const GCJ_A = 6378245.0;
const GCJ_EE = 0.00669342162296594323;

function outOfChina(lon, lat) {
    return !(lon > 73.66 && lon < 135.05 && lat > 3.86 && lat < 53.55);
}

function _gcjTransformLat(lon, lat) {
    let ret = -100.0 + 2.0 * lon + 3.0 * lat + 0.2 * lat * lat + 0.1 * lon * lat + 0.2 * Math.sqrt(Math.abs(lon));
    ret += (20.0 * Math.sin(6.0 * lon * Math.PI) + 20.0 * Math.sin(2.0 * lon * Math.PI)) * 2.0 / 3.0;
    ret += (20.0 * Math.sin(lat * Math.PI) + 40.0 * Math.sin(lat / 3.0 * Math.PI)) * 2.0 / 3.0;
    ret += (160.0 * Math.sin(lat / 12.0 * Math.PI) + 320.0 * Math.sin(lat * Math.PI / 30.0)) * 2.0 / 3.0;
    return ret;
}

function _gcjTransformLon(lon, lat) {
    let ret = 300.0 + lon + 2.0 * lat + 0.1 * lon * lon + 0.1 * lon * lat + 0.1 * Math.sqrt(Math.abs(lon));
    ret += (20.0 * Math.sin(6.0 * lon * Math.PI) + 20.0 * Math.sin(2.0 * lon * Math.PI)) * 2.0 / 3.0;
    ret += (20.0 * Math.sin(lon * Math.PI) + 40.0 * Math.sin(lon / 3.0 * Math.PI)) * 2.0 / 3.0;
    ret += (150.0 * Math.sin(lon / 12.0 * Math.PI) + 300.0 * Math.sin(lon / 30.0 * Math.PI)) * 2.0 / 3.0;
    return ret;
}

function wgs84ToGcj02(lon, lat) {
    if (outOfChina(lon, lat)) return { lon, lat };
    const dlat0 = _gcjTransformLat(lon - 105.0, lat - 35.0);
    const dlon0 = _gcjTransformLon(lon - 105.0, lat - 35.0);
    const radlat = lat / 180.0 * Math.PI;
    const magic0 = 1.0 - GCJ_EE * Math.sin(radlat) * Math.sin(radlat);
    const sqrtmagic = Math.sqrt(magic0);
    const dlat = (dlat0 * 180.0) / ((GCJ_A * (1.0 - GCJ_EE)) / (magic0 * sqrtmagic) * Math.PI);
    const dlon = (dlon0 * 180.0) / (GCJ_A / sqrtmagic * Math.cos(radlat) * Math.PI);
    return { lon: lon + dlon, lat: lat + dlat };
}

function tileCenterLonLat(x, y, z) {
    const n = 2 ** z;
    const lon = (x + 0.5) / n * 360.0 - 180.0;
    const latRad = Math.atan(Math.sinh(Math.PI * (1 - 2 * (y + 0.5) / n)));
    return { lon, lat: latRad * 180.0 / Math.PI };
}

function lonLatToTileXY(lon, lat, z) {
    const n = 2 ** z;
    const clipped = Math.max(-85.0511287798066, Math.min(85.0511287798066, lat));
    const x = Math.floor((lon + 180.0) / 360.0 * n);
    const y = Math.floor((1.0 - Math.asinh(Math.tan(clipped * Math.PI / 180.0)) / Math.PI) / 2.0 * n);
    return { x, y };
}


class MapManager {
    // 首批默认点亮的图层数。与后端 /api/run 的 initial_layer_limit 保持一致：
    // 后端默认返回 4 个图层、前端只点亮 2 个，剩下 2 个已加载但复选框未勾。
    static DEFAULT_VISIBLE_LIMIT = 2;

    constructor() {
        this.map = null;
        this.roiLayer = null;
        this.currentLayers = {};
        this.baseLayers = {};
        this.inspectorMode = false;
        this.inspectorMarker = null;
        // 单景模式下当前最上层的图层名称（用于像素查询）
        this.topSingleImageLayer = null;
        // 时序模式下当前最上层的图层名称和索引
        this.topTimeSeriesLayer = null;
        // 图层元数据（包含索引信息）
        this.layerMetadata = {};
        // 图层顺序数组（按列表顺序，索引越大越靠上）
        this.layerOrder = [];
    }

    isSingleImageLayerName(name) {
        const kind = this.layerMetadata[name]?.kind || this.layerMetadata[name]?.layerGroup;
        if (kind === 'single') return true;
        return name.includes('[原始]') || name.includes('[去云]');
    }

    isTimeSeriesLayerName(name) {
        return this.isTimeSeriesLayer(name);
    }

    isTimeSeriesLayer(nameOrData) {
        const name = typeof nameOrData === 'string' ? nameOrData : (nameOrData?.name || '');
        const meta = (typeof nameOrData === 'object' && nameOrData)
            ? nameOrData
            : (this.layerMetadata[name] || {});
        const group = meta.layerGroup;
        const kind = meta.kind;
        if (group === 'timeseries') return true;
        if (['rgb', 'vv', 'vh', 'modis'].includes(kind)) return true;
        if (kind === 'index' && group === 'timeseries') return true;
        if (kind === 'index' || kind === 'landcover' || kind === 'single') return false;
        return name.includes('真彩色')
            || /^(VV|VH)(\s|$)/.test(name)
            || name.match(/NDVI|NDWI|MNDWI|NDBI|NDBSI|NDSLI|WET|RVI|DVI|FVC|LST_RTE|LST/);
    }

    /**
     * 初始化地图
     */
    initialize(mapElementId) {
        // 纯灰底图（本地生成，不请求外部瓦片）
        this.baseLayers.plainGray = L.gridLayer({
            attribution: 'Plain Gray',
            maxZoom: 24
        });
        this.baseLayers.plainGray.createTile = function(coords) {
            const tile = document.createElement('div');
            tile.style.width = '256px';
            tile.style.height = '256px';
            tile.style.background = '#d1d5db';
            return tile;
        };

        // 初始化底图图层
        // Google 街道图（GCJ-02，中国区域有偏移）
        this.baseLayers.googleMap = L.tileLayer(
            'https://mt1.google.com/vt/lyrs=m&x={x}&y={y}&z={z}&scale=2',
            { attribution: 'Google Map', maxZoom: 20 }
        );

        // Google 卫星图（WGS84，与GEE数据对齐）
        this.baseLayers.googleSat = L.tileLayer(
            'https://mt1.google.com/vt/lyrs=s&x={x}&y={y}&z={z}',
            { attribution: 'Google Satellite', maxZoom: 20 }
        );

        this.baseLayers.esriImagery = L.tileLayer(
            'https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}',
            { attribution: 'Esri, Vantor, Earthstar Geographics, and the GIS User Community', maxZoom: 20 }
        );
        this.baseLayers.esriStreet = L.tileLayer(
            'https://server.arcgisonline.com/ArcGIS/rest/services/World_Street_Map/MapServer/tile/{z}/{y}/{x}',
            { attribution: 'Esri, HERE, Garmin, USGS, Intermap, INCREMENT P, NRCan, Esri Japan, METI, Esri China (Hong Kong), Esri Korea, Esri (Thailand), NGCC, &copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors, and the GIS User Community',
              maxNativeZoom: 19, maxZoom: 20 }
        );

        this.map = L.map(mapElementId, {
            center: [35, 105],
            zoom: 4,
            layers: [this.baseLayers.googleSat]
        });

        L.control.layers({
            "Google 卫星": this.baseLayers.googleSat,
            "Google 街道": this.baseLayers.googleMap,
            "Esri 世界影像": this.baseLayers.esriImagery,
            "Esri 世界街道": this.baseLayers.esriStreet,
            "纯灰底图": this.baseLayers.plainGray
        }).addTo(this.map);

        this.enableLayerPanelDrag();

        // 添加点击事件监听（用于点击取值）
        this.map.on('click', (e) => {
            if (this.inspectorMode) {
                this.showInspectorMarker(e.latlng);
                // 调用 UI 控制器处理点击
                if (typeof uiController !== 'undefined') {
                    uiController.onMapClick(e.latlng.lng, e.latlng.lat);
                }
            }
        });

        return this.map;
    }

    /**
     * 切换点击取值模式
     */
    toggleInspectorMode(enabled) {
        this.inspectorMode = enabled;

        // 更新鼠标样式
        const mapContainer = this.map.getContainer();
        if (enabled) {
            mapContainer.style.cursor = 'crosshair';
        } else {
            mapContainer.style.cursor = '';
        }
    }

    /**
     * 显示点击取值标记
     */
    showInspectorMarker(latlng) {
        // 移除旧标记
        if (this.inspectorMarker) {
            this.map.removeLayer(this.inspectorMarker);
        }

        // 添加新标记
        this.inspectorMarker = L.marker(latlng, {
            icon: L.divIcon({
                className: 'inspector-marker',
                html: '<div style="width: 16px; height: 16px; background: #6366f1; border: 2px solid white; border-radius: 50%; box-shadow: 0 2px 6px rgba(0,0,0,0.3);"></div>',
                iconSize: [16, 16],
                iconAnchor: [8, 8]
            })
        }).addTo(this.map);
    }

    /**
     * 清除点击取值标记
     */
    clearInspectorMarker() {
        if (this.inspectorMarker) {
            this.map.removeLayer(this.inspectorMarker);
            this.inspectorMarker = null;
        }
    }

    /**
     * 加载ROI图层
     */
    loadROI(geojson, center) {
        // 移除旧的ROI图层
        if (this.roiLayer) {
            this.map.removeLayer(this.roiLayer);
        }

        // 添加新的ROI图层
        this.roiLayer = L.geoJSON(geojson, {
            style: {
                color: "#ef4444",
                weight: 3,
                fillOpacity: 0
            }
        }).addTo(this.map);

        // 飞到中心点
        if (center) {
            this.map.flyTo(center, 9);
        }
    }

    /**
     * 更新数据图层
     */
    updateLayers(layersData) {
        // 清除旧图层
        Object.values(this.currentLayers).forEach(layer => {
            this.map.removeLayer(layer);
        });
        this.currentLayers = {};
        this.layerMetadata = {};  // 重置图层元数据
        this.layerOrder = [];     // 重置图层顺序
        this.topSingleImageLayer = null;  // 重置单景顶层追踪
        this.topTimeSeriesLayer = null;   // 重置时序顶层追踪

        // 清空图层列表UI（判空，避免 DOM 结构变化时抛 TypeError）
        const layerList = document.getElementById('layer-list');
        if (layerList) layerList.innerHTML = '';
        const layerControl = document.getElementById('layer-control');

        // currentLayers 已被清空，土地覆盖列表必须同步刷新，
        // 否则残留的 .lc-layer-checkbox 仍是 checked 状态，
        // getSelectedLandcoverLayers 会取到 undefined 图层而抛 TypeError。
        this.updateLandcoverLayerList();

        if (!layersData || layersData.length === 0) {
            if (layerControl) layerControl.classList.add('hidden');
            return;
        }

        // 显示图层控制面板
        if (layerControl) layerControl.classList.remove('hidden');

        this.appendLayers(layersData, { visibleLimit: MapManager.DEFAULT_VISIBLE_LIMIT });
    }

    appendLayers(layersData, options = {}) {
        if (!layersData || layersData.length === 0) return;

        const visibleLimit = options.visibleLimit ?? 0;
        const startIndex = Object.keys(this.currentLayers).length;

        layersData.forEach((layerData, idx) => {
            if (this.currentLayers[layerData.name]) return;

            const layer = L.tileLayer(layerData.url);
            const shouldShow = idx < visibleLimit;
            if (shouldShow) {
                layer.addTo(this.map);
                if (this.isSingleImageLayerName(layerData.name) || layerData.kind === 'single' || layerData.layerGroup === 'single') {
                    this.topSingleImageLayer = layerData.name;
                }
                if (this.isTimeSeriesLayer(layerData)) {
                    this.topTimeSeriesLayer = layerData.name;
                }
            }

            this.currentLayers[layerData.name] = layer;
            this.layerMetadata[layerData.name] = {
                originalIndex: layerData.orderIndex !== undefined ? layerData.orderIndex : (startIndex + idx),
                timeIndex: layerData.timeIndex !== undefined ? layerData.timeIndex : null,
                kind: layerData.kind,
                layerGroup: layerData.layerGroup,
                bounds: layerData.bounds,
            };
            this.layerOrder.push(layerData.name);
        });

        this.layerOrder.sort((a, b) => {
            const aIndex = this.layerMetadata[a]?.originalIndex ?? 0;
            const bIndex = this.layerMetadata[b]?.originalIndex ?? 0;
            return aIndex - bIndex;
        });

        this.updateLayerControl();
        this.reorderVisibleLayers();
    }

    /**
     * 添加单个瓦片图层
     */
    addTileLayer(url, name, metadata = {}) {
        // 同名图层必须先移除。
        // 原实现直接覆盖 this.currentLayers[name]，旧 L.TileLayer 仍挂在 map 上
        // 持续请求瓦片，但引用已丢失 —— toggleLayer / clearAllLayers 都遍历不到，
        // 用户无法关闭也无法清除，只能刷新页面。
        // （触发方式很日常：同一数据集同年份连点两次"预览数据"。）
        const existing = this.currentLayers[name];
        if (existing) {
            this.map.removeLayer(existing);
            delete this.currentLayers[name];
            delete this.layerMetadata[name];
            this.layerOrder = this.layerOrder.filter(n => n !== name);
        }

        // 添加新图层
        const opacity = Number(metadata.opacity);
        const layer = L.tileLayer(url, {
            opacity: Number.isFinite(opacity) ? opacity : 1
        });
        layer.addTo(this.map);
        layer.metadata = metadata;
        this.currentLayers[name] = layer;
        this.layerMetadata[name] = {
            originalIndex: this.layerOrder.length,
            ...metadata
        };
        this.layerOrder.push(name);

        // 将新图层置于最上层
        layer.bringToFront();

        // 更新图层控制面板
        this.updateLayerControl();

        // 更新土地覆盖图层列表
        this.updateLandcoverLayerList();

        // 确保ROI在最上层
        if (this.roiLayer) {
            this.roiLayer.bringToFront();
        }
    }

    removeOnlineImageryPreview() {
        const names = Object.keys(this.layerMetadata).filter(
            (name) => this.layerMetadata[name]?.kind === 'online-preview'
        );
        names.forEach((name) => {
            const existing = this.currentLayers[name];
            if (existing) this.map.removeLayer(existing);
            delete this.currentLayers[name];
            delete this.layerMetadata[name];
            this.layerOrder = this.layerOrder.filter((item) => item !== name);
        });
        if (names.length) {
            this.updateLayerControl();
            this.updateLandcoverLayerList();
        }
    }

    _ensureOnlinePreviewPane() {
        if (!this.map || this.map.getPane('onlinePreviewPane')) return;
        this.map.createPane('onlinePreviewPane');
        this.map.getPane('onlinePreviewPane').style.zIndex = 350;
    }

    _putPreviewLayer(name, layer, metadata) {
        const existing = this.currentLayers[name];
        if (existing) {
            this.map.removeLayer(existing);
            this.layerOrder = this.layerOrder.filter((item) => item !== name);
        }
        layer.addTo(this.map);
        layer.metadata = { ...metadata, kind: 'online-preview' };
        this.currentLayers[name] = layer;
        this.layerMetadata[name] = {
            originalIndex: this.layerOrder.length,
            ...metadata,
            kind: 'online-preview',
        };
        this.layerOrder.push(name);
        if (typeof layer.bringToFront === 'function') layer.bringToFront();
    }

    /**
     * 切到 Google 卫星底图。在线影像谷歌源与底图同源，预览不再另叠一层瓦片。
     */
    showGoogleSatelliteBase() {
        const sat = this.baseLayers && this.baseLayers.googleSat;
        if (!sat || !this.map) return;
        Object.values(this.baseLayers).forEach((layer) => {
            if (layer !== sat && this.map.hasLayer(layer)) {
                this.map.removeLayer(layer);
            }
        });
        if (!this.map.hasLayer(sat)) {
            sat.addTo(this.map);
        }
        sat.bringToBack();
    }

    /**
     * 在线影像范围预览：框出下载窗口；Wayback 再叠历史瓦片。不落盘。
     * metadata.replace 默认 true；多档期预览时后续层传 false，避免把已叠的档期清掉。
     */
    addOnlineImageryPreview(url, name, metadata = {}) {
        if (metadata.replace !== false) this.removeOnlineImageryPreview();
        this._ensureOnlinePreviewPane();
        const boxes = metadata.boxes || [];
        const swne = metadata.bounds;
        const latLngBounds = swne ? L.latLngBounds(swne) : null;
        const opacity = Number(metadata.opacity);
        const tileOpts = {
            opacity: Number.isFinite(opacity) ? opacity : 1,
            maxZoom: metadata.maxZoom || 22,
            maxNativeZoom: metadata.maxNativeZoom || 18,
            minZoom: metadata.minZoom || 3,
            noWrap: true,
            pane: 'onlinePreviewPane',
        };
        if (latLngBounds) tileOpts.bounds = latLngBounds;

        const overlayTiles = metadata.overlayTiles !== false;
        if (overlayTiles && url) {
            if (!this._GcjOffsetTileLayer) {
                this._GcjOffsetTileLayer = L.TileLayer.extend({
                    getTileUrl(coords) {
                        const z = coords.z;
                        const center = tileCenterLonLat(coords.x, coords.y, z);
                        if (outOfChina(center.lon, center.lat)) {
                            return L.TileLayer.prototype.getTileUrl.call(this, coords);
                        }
                        const gcj = wgs84ToGcj02(center.lon, center.lat);
                        const tile = lonLatToTileXY(gcj.lon, gcj.lat, z);
                        return L.Util.template(this._url, {
                            s: this._getSubdomain(tile),
                            x: tile.x,
                            y: tile.y,
                            z,
                        });
                    },
                });
            }
            const GcjLayer = this._GcjOffsetTileLayer;
            const tileLayer = metadata.datum === 'gcj02'
                ? new GcjLayer(url, tileOpts)
                : L.tileLayer(url, tileOpts);
            this._putPreviewLayer(name, tileLayer, metadata);
        }

        if (boxes.length) {
            const group = L.featureGroup();
            boxes.slice(0, 80).forEach((box) => {
                L.rectangle(
                    [[box.south, box.west], [box.north, box.east]],
                    {
                        color: '#0284c7',
                        weight: 2,
                        fillColor: '#38bdf8',
                        fillOpacity: 0.06,
                        interactive: false,
                    }
                ).addTo(group);
            });
            const boxName = overlayTiles && url ? '下载范围' : name;
            this._putPreviewLayer(boxName, group, { bounds: swne });
        }

        this.updateLayerControl();
        this.updateLandcoverLayerList();
        if (!metadata.skipFit && latLngBounds && latLngBounds.isValid()) {
            this.map.fitBounds(latLngBounds, { padding: [28, 28], maxZoom: 18 });
        }
        if (this.roiLayer) this.roiLayer.bringToFront();
    }

    enableLayerPanelDrag() {
        const panel = document.getElementById('layer-control');
        const handle = document.getElementById('layer-panel-handle');
        if (!panel || !handle) return;

        let drag = null;
        handle.addEventListener('pointerdown', event => {
            if (event.button !== 0 || drag) return;
            const rect = panel.getBoundingClientRect();
            drag = { id: event.pointerId, x: event.clientX - rect.left, y: event.clientY - rect.top };
            event.preventDefault();
            handle.setPointerCapture(event.pointerId);
        });
        window.addEventListener('pointermove', event => {
            if (drag?.id !== event.pointerId) return;
            const frame = panel.parentElement.getBoundingClientRect();
            this.positionLayerPanel(panel, event.clientX - frame.left - drag.x, event.clientY - frame.top - drag.y);
        });
        const stopDrag = event => { if (drag?.id === event.pointerId) drag = null; };
        window.addEventListener('pointerup', stopDrag);
        window.addEventListener('pointercancel', stopDrag);
        handle.addEventListener('lostpointercapture', stopDrag);
        this.map.on('resize', () => {
            if (!panel.classList.contains('hidden')) this.positionLayerPanel(panel);
        });
    }

    positionLayerPanel(panel, left = panel.offsetLeft, top = panel.offsetTop) {
        const frame = panel.parentElement;
        panel.style.left = Math.max(0, Math.min(left, frame.clientWidth - panel.offsetWidth)) + 'px';
        panel.style.top = Math.max(0, Math.min(top, frame.clientHeight - panel.offsetHeight)) + 'px';
        panel.style.right = 'auto';
    }

    /**
     * 更新图层控制面板
     */
    updateLayerControl() {
        const layerList = document.getElementById('layer-list');
        if (!layerList) return;

        layerList.innerHTML = '';

        const layerCount = Object.keys(this.currentLayers).length;
        if (layerCount === 0) {
            document.getElementById('layer-control').classList.add('hidden');
            return;
        }

        const panel = document.getElementById('layer-control');
        panel.classList.remove('hidden');

        this.layerOrder.forEach(name => {
            const layer = this.currentLayers[name];
            if (!layer) return;
            const isVisible = this.map.hasLayer(layer);
            // 用 createElement + addEventListener，不再把图层名拼进内联
            // onchange 属性 —— 名字里一个撇号就会破坏属性语法。
            const div = document.createElement('div');
            div.className = "flex items-center gap-2 p-1 hover:bg-gray-100 rounded text-sm";
            const checkbox = document.createElement('input');
            checkbox.type = 'checkbox';
            checkbox.checked = isVisible;
            checkbox.className = 'shrink-0 rounded text-blue-500';
            checkbox.setAttribute('aria-label', '显示 ' + name);
            checkbox.addEventListener('change', () => this.toggleLayer(name, checkbox.checked));
            const bounds = L.latLngBounds(this.layerMetadata[name]?.bounds || layer.getBounds?.() || layer.options?.bounds || []);
            const label = document.createElement('button');
            label.type = 'button';
            label.className = 'min-w-0 flex-1 truncate text-left text-sky1-700 hover:underline disabled:text-gray-500 disabled:no-underline';
            label.textContent = name;
            label.disabled = !bounds.isValid();
            label.title = label.disabled ? name + ' · 暂无定位范围' : '定位到 ' + name;
            label.addEventListener('click', () => {
                if (!this.map.hasLayer(layer)) {
                    this.toggleLayer(name, true);
                    checkbox.checked = true;
                }
                this.map.fitBounds(bounds, { padding: [28, 28], maxZoom: 18 });
            });
            div.append(checkbox, label);
            layerList.appendChild(div);
        });
        this.positionLayerPanel(panel);
    }

    /**
     * 切换图层显示/隐藏
     */
    toggleLayer(name, visible) {
        const layer = this.currentLayers[name];
        if (!layer) return;

        const previousSingleLayer = this.topSingleImageLayer;
        if (visible) {
            layer.addTo(this.map);
        } else {
            this.map.removeLayer(layer);
        }
        this.reorderVisibleLayers();
        if (previousSingleLayer !== this.topSingleImageLayer &&
            document.querySelector('.tab-btn.active')?.id === 'tab-btn-2' &&
            !document.getElementById('inspector-panel')?.classList.contains('hidden')) {
            uiController.updateInspectorSingleOptions();
        }
    }
    /**
     * 重新排列可见图层的顺序
     * 按照 layerOrder 数组的顺序，索引越大的图层在地图上越靠上
     */
    reorderVisibleLayers() {


        this.topSingleImageLayer = null;
        this.topTimeSeriesLayer = null;

        // 按 layerOrder 顺序依次 bringToFront
        // 这样索引越大的图层会被放到越上面
        for (const name of this.layerOrder) {
            const layer = this.currentLayers[name];
            if (layer && this.map.hasLayer(layer)) {
                layer.bringToFront();
                if (this.isSingleImageLayerName(name)) this.topSingleImageLayer = name;
                if (this.isTimeSeriesLayer(name)) this.topTimeSeriesLayer = name;
            }
        }

        // 确保ROI始终在最上层
        if (this.roiLayer) {
            this.roiLayer.bringToFront();
        }
    }

    /**
     * 清除所有图层
     */
    clearAllLayers() {
        Object.values(this.currentLayers).forEach(layer => {
            this.map.removeLayer(layer);
        });
        this.currentLayers = {};
        this.layerMetadata = {};
        this.layerOrder = [];
        this.topSingleImageLayer = null;
        this.topTimeSeriesLayer = null;

        if (this.roiLayer) {
            this.map.removeLayer(this.roiLayer);
            this.roiLayer = null;
        }

        // 清除所有图例
        this.clearAllLegends();

        // 更新图层控制面板
        this.updateLayerControl();

        // 更新土地覆盖图层列表
        this.updateLandcoverLayerList();
    }

    /**
     * 添加图例
     */
    addLegend(title, legendItems, coding) {
        // 初始化图例容器
        if (!this.legends) {
            this.legends = {};
        }

        // 提取数据集名称(去掉年份与分类编码后缀)
        const datasetName = title
            .replace(/\s*·\s*(原始分类|重分类)$/, '')
            .replace(/\s*\(\d{4}\)$/, '')
            .replace(/\s*\(\d{4}-\d{2}-\d{2}\s*至\s*\d{4}-\d{2}-\d{2}\)$/, '');
        const legendKey = `${datasetName}::${coding || 'original'}`;

        // 同一数据集的原始/重分类需要两份图例；不同年份可共用
        if (this.legends[legendKey]) {
            return;
        }

        const codingLabel = coding === 'remapped' ? '重分类' : (coding === 'original' ? '原始分类' : '');
        const legendTitle = codingLabel ? `${datasetName} · ${codingLabel}` : datasetName;

        // 创建图例容器
        const legend = L.control({ position: 'bottomright' });

        legend.onAdd = function() {
            const div = L.DomUtil.create('div', 'legend');
            div.style.cssText = 'background: white; padding: 15px; border-radius: 8px; box-shadow: 0 2px 10px rgba(0,0,0,0.2); max-height: 450px; overflow-y: auto; max-width: 375px; margin-bottom: 8px;';

            let html = `<h4 style="margin: 0 0 12px 0; font-size: 19px; font-weight: bold; color: #333;">${escapeHtml(legendTitle)}</h4>`;

            legendItems.forEach(item => {
                // 颜色值做白名单校验，避免 CSS 注入；名称统一转义
                const safeColor = /^#?[0-9a-fA-F]{3,8}$|^[a-zA-Z]+$/.test(String(item.color || ''))
                    ? (String(item.color).startsWith('#') ? item.color : `#${item.color}`)
                    : '#cccccc';
                html += `
                    <div style="display: flex; align-items: center; margin-bottom: 6px;">
                        <div style="width: 27px; height: 18px; background-color: ${safeColor}; margin-right: 9px; border: 1px solid #ccc; flex-shrink: 0;"></div>
                        <span style="font-size: 18px; line-height: 1.2;">${escapeHtml(item.name)}</span>
                    </div>
                `;
            });

            div.innerHTML = html;
            return div;
        };

        legend.addTo(this.map);
        this.legends[legendKey] = legend;
    }

    /**
     * 清除所有图例
     */
    clearAllLegends() {
        if (this.legends) {
            Object.values(this.legends).forEach(legend => {
                this.map.removeControl(legend);
            });
            this.legends = {};
        }
    }

    /**
     * 获取地图对象
     */
    /**
     * 更新土地覆盖图层列表
     */
    updateLandcoverLayerList() {
        const container = document.getElementById('lc_loaded_layers');
        const layerList = document.getElementById('lc_layer_list');
        if (!container || !layerList) return;

        // 必须**无条件**先清空。原实现在 lcLayers 为空时提前 return，
        // 只隐藏了容器却没清列表 —— 遗留的 .lc-layer-checkbox 仍在 DOM 里
        // 且仍是 checked，而 getSelectedLandcoverLayers 用的是全局选择器，
        // 隐藏元素照样命中，于是 this.currentLayers[name] 为 undefined，
        // 读 layer.metadata 抛 TypeError（调用点在 try 之外 → 按钮毫无反应）。
        layerList.innerHTML = '';

        // 筛选土地覆盖图层（有metadata的）
        const lcLayers = Object.entries(this.currentLayers).filter(([name]) => {
            return this.layerMetadata[name]?.dataset;
        });

        if (lcLayers.length === 0) {
            container.classList.add('hidden');
            return;
        }

        container.classList.remove('hidden');

        lcLayers.forEach(([name]) => {
            const div = document.createElement('div');
            div.className = "flex items-center gap-2 p-1 hover:bg-gray-50 rounded text-xs";
            const checkbox = document.createElement('input');
            checkbox.type = 'checkbox';
            checkbox.checked = true;
            checkbox.dataset.layerName = name;
            checkbox.className = 'lc-layer-checkbox rounded text-green-500';
            const label = document.createElement('span');
            label.className = 'text-gray-700 flex-1';
            label.textContent = name;
            div.appendChild(checkbox);
            div.appendChild(label);
            layerList.appendChild(div);
        });
    }

    /**
     * 获取选中的土地覆盖图层
     */
    getSelectedLandcoverLayers() {
        const checkboxes = document.querySelectorAll('.lc-layer-checkbox:checked');
        // 双重保险：图层可能已被 updateLayers / clearAllLayers 清掉，
        // 这里过滤而不是让 layer.metadata 抛 TypeError。
        return Array.from(checkboxes)
            .map(cb => {
                const name = cb.dataset.layerName;
                const layer = this.currentLayers[name];
                if (!layer) return null;
                return { name: name, metadata: layer.metadata };
            })
            .filter(Boolean);
    }

    /**
     * 判断当前单景模式下显示的是否为原始影像
     * @returns {boolean|null} true=原始影像, false=去云影像, null=无单景图层
     */
    isShowingRawImage() {
        if (!this.topSingleImageLayer) {
            // 如果没有追踪到顶层，查找当前可见的单景图层
            for (const [name, layer] of Object.entries(this.currentLayers)) {
                if (this.map.hasLayer(layer)) {
                    if (name.includes('[原始]')) {
                        return true;
                    } else if (name.includes('[去云]')) {
                        return false;
                    }
                }
            }
            return null;
        }
        return this.topSingleImageLayer.includes('[原始]');
    }

    /**
     * 获取当前时序模式下显示的图层信息
     * @returns {object|null} {name, timeIndex} 或 null
     */
    getTopTimeSeriesLayerInfo() {
        let layerName = this.topTimeSeriesLayer;

        // 如果没有追踪到，查找当前可见的时序图层
        if (!layerName) {
            for (const [name, layer] of Object.entries(this.currentLayers)) {
                const isTS = this.isTimeSeriesLayer(name);
                if (isTS && this.map.hasLayer(layer)) {
                    layerName = name;
                    break;
                }
            }
        }

        if (!layerName) return null;

        const metadata = this.layerMetadata[layerName];
        return {
            name: layerName,
            timeIndex: metadata ? metadata.timeIndex : null
        };
    }
}

// 导出单例
const mapManager = new MapManager();
