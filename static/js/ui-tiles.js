/** 由 UIController 拆分出的 Tab 4「在线影像」模块。 */
const TilesUI = {
    async initTileSources() {
        this.tileSources = [];
        this.tileEstimate = null;
        this.tileParsedPoints = null;
        if (!document.getElementById('tile_source')) return;
        try {
            const response = await apiService.tileSources();
            const sources = response.sources || [];
            if (sources.length) {
                this.tileSources = sources;
                const select = document.getElementById('tile_source');
                select.innerHTML = '';
                sources.forEach((spec) => {
                    const option = document.createElement('option');
                    option.value = spec.id;
                    option.textContent = spec.label;
                    select.appendChild(option);
                });
            }
        } catch (error) {
            console.error('加载在线影像数据源失败:', error);
            this.showStatus('在线影像数据源加载失败: ' + error.message, 'error');
        }
        this.onTileSourceChange();
        this.onTileModeChange();
        this.updateTileZoomHint();
        this.refreshTileSubmitState();
    },

    getTileMode() {
        return document.querySelector('input[name="tile_mode"]:checked')?.value || 'roi';
    },

    getTileSourceSpec() {
        const sourceId = document.getElementById('tile_source')?.value || 'google_satellite';
        return (this.tileSources || []).find((item) => item.id === sourceId) || {
            id: sourceId,
            label: sourceId === 'esri_wayback' ? 'Esri Wayback 历史影像' : '谷歌卫星影像',
            versioned: sourceId === 'esri_wayback',
            zoom_range: sourceId === 'esri_wayback' ? [3, 19] : [3, 21],
            default_zoom: 18,
            datum: sourceId === 'esri_wayback' ? 'wgs84' : 'gcj02',
            url_template: sourceId === 'esri_wayback'
                ? 'https://wayback.maptiles.arcgis.com/arcgis/rest/services/World_Imagery/WMTS/1.0.0/default028mm/MapServer/tile/{version}/{z}/{y}/{x}'
                : 'http://www.google.cn/maps/vt?lyrs=s@189&gl=cn&x={x}&y={y}&z={z}',
            license_note: '',
        };
    },

    onTileSourceChange() {
        const spec = this.getTileSourceSpec();
        const zoomEl = document.getElementById('tile_zoom');
        const panel = document.getElementById('wayback_version_panel');
        const note = document.getElementById('tile_license_note');
        const [zmin, zmax] = spec.zoom_range || [3, 21];
        if (zoomEl) {
            zoomEl.min = zmin;
            zoomEl.max = zmax;
            const current = parseInt(zoomEl.value, 10) || spec.default_zoom || 18;
            zoomEl.value = String(Math.max(zmin, Math.min(zmax, current)));
        }
        if (panel) panel.classList.toggle('hidden', !spec.versioned);
        if (note) note.textContent = spec.license_note || '';
        const previewBtn = document.getElementById('tile_preview_btn');
        if (previewBtn) {
            if (spec.versioned) {
                previewBtn.innerHTML = '<i class="fa-solid fa-eye"></i> 地图预览';
                previewBtn.title = '叠加 Wayback 历史影像，不落盘';
            } else {
                previewBtn.innerHTML = '<i class="fa-solid fa-map-location-dot"></i> 定位范围';
                previewBtn.title = '切到 Google 卫星底图并框出下载范围，不再另叠一层瓦片';
            }
        }
        this.tileEstimate = null;
        this.updateTileZoomHint();
        this.refreshTileSubmitState();
    },

    onTileModeChange() {
        const points = this.getTileMode() === 'points';
        document.getElementById('tile_roi_panel')?.classList.toggle('hidden', points);
        document.getElementById('tile_points_panel')?.classList.toggle('hidden', !points);
        this.tileEstimate = null;
        this.refreshTileSubmitState();
    },

    onTileZoomInput() {
        this.invalidateTilePoints();
        this.tileEstimate = null;
        this.updateTileZoomHint();
        this.refreshTileSubmitState();
    },

    updateTileZoomHint() {
        const zoomEl = document.getElementById('tile_zoom');
        const hint = document.getElementById('tile_zoom_hint');
        if (!zoomEl || !hint) return;
        const zoom = parseInt(zoomEl.value, 10) || 18;
        const center = this.getTileProbeCenter();
        const lat = center ? center.lat : 31.5;
        const meters = this.tileResolutionM(zoom, lat);
        const text = meters >= 10 ? meters.toFixed(1) : meters.toFixed(2);
        hint.textContent = `${zoom} · 约 ${text} m/像素`;
    },

    tileResolutionM(zoom, lat) {
        const half = 20037508.342789244;
        const pixel = (2 * half) / (256 * (1 << zoom));
        const clamped = Math.max(-85.0511287798066, Math.min(85.0511287798066, lat));
        return pixel * Math.cos(clamped * Math.PI / 180);
    },

    getTileProbeCenter() {
        if (this.tileParsedPoints?.length) {
            const first = this.tileParsedPoints[0];
            if (first.lon != null && first.lat != null) {
                return { lon: first.lon, lat: first.lat };
            }
        }
        const bboxText = (document.getElementById('tile_bbox_input')?.value || '').trim();
        if (bboxText) {
            const parts = bboxText.replace(/;/g, ',').split(',').map((item) => item.trim()).filter(Boolean);
            if (parts.length === 4) {
                const nums = parts.map(Number);
                if (nums.every((n) => Number.isFinite(n))) {
                    return { lon: (nums[0] + nums[2]) / 2, lat: (nums[1] + nums[3]) / 2 };
                }
            }
        }
        if (mapManager.roiLayer) {
            const center = mapManager.roiLayer.getBounds().getCenter();
            return { lon: center.lng, lat: center.lat };
        }
        if (mapManager.map) {
            const center = mapManager.map.getCenter();
            return { lon: center.lng, lat: center.lat };
        }
        return null;
    },

    getMapRoiGeojson() {
        const layer = mapManager.roiLayer;
        if (!layer) return null;
        return layer.toGeoJSON() || null;
    },

    getSelectedWaybackVersions() {
        return Array.from(document.querySelectorAll('.wayback-version-cb:checked')).map((cb) => ({
            release: parseInt(cb.dataset.release, 10),
            capture_date: cb.dataset.capture || null,
            provider: cb.dataset.provider || null,
            max_zoom: cb.dataset.maxZoom ? parseInt(cb.dataset.maxZoom, 10) : null,
        })).filter((item) => Number.isFinite(item.release));
    },

    buildTilePayload(extra) {
        const spec = this.getTileSourceSpec();
        const mode = this.getTileMode();
        const payload = {
            source: spec.id,
            mode,
            zoom: parseInt(document.getElementById('tile_zoom')?.value, 10) || 18,
            keep_native: !!document.getElementById('tile_keep_native')?.checked,
            allow_missing: !!document.getElementById('tile_allow_missing')?.checked,
            resampling: document.getElementById('tile_resampling')?.value || 'bilinear',
            workers: parseInt(document.getElementById('tile_workers')?.value, 10) || 8,
            output_crs: parseInt(document.getElementById('tile_output_crs')?.value, 10) || 4326,
            ...(extra || {}),
        };
        if (mode === 'points') {
            payload.window_size_m = parseFloat(document.getElementById('tile_window_size')?.value) || 600;
            const path = (document.getElementById('tile_points_file')?.value || '').trim();
            if (path) payload.points_csv = path;
            if (this.tileParsedPoints?.length) payload.points = this.tileParsedPoints;
        } else {
            const bboxInput = (document.getElementById('tile_bbox_input')?.value || '').trim();
            if (bboxInput) payload.bbox_input = bboxInput;
            const geojson = this.getMapRoiGeojson();
            if (geojson) payload.geojson = geojson;
            Object.assign(payload, this.getCommonROIParams());
        }
        if (spec.versioned) {
            const versions = this.getSelectedWaybackVersions();
            if (versions.length) payload.versions = versions;
        }
        return payload;
    },

    refreshTileSubmitState() {
        const btn = document.getElementById('tile_download_btn');
        if (!btn) return;
        const spec = this.getTileSourceSpec();
        const mode = this.getTileMode();
        let disabled = false;
        if (mode === 'points' && !this.tileParsedPoints?.length) disabled = true;
        if (spec.versioned && this.getSelectedWaybackVersions().length === 0) disabled = true;
        if (this.tileEstimate?.over_budget) disabled = true;
        btn.disabled = disabled;
        btn.classList.toggle('opacity-50', disabled);
    },

    formatBytes(bytes) {
        const n = Number(bytes) || 0;
        if (n < 1024) return `${n} B`;
        if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
        if (n < 1024 * 1024 * 1024) return `${(n / (1024 * 1024)).toFixed(1)} MB`;
        return `${(n / (1024 * 1024 * 1024)).toFixed(2)} GB`;
    },

    renderTileEstimate(body) {
        const card = document.getElementById('tile_estimate_card');
        if (!card) return;
        this.tileEstimate = body;
        const workers = parseInt(document.getElementById('tile_workers')?.value, 10) || 8;
        const seconds = Math.max(1, Math.ceil((body.tile_count || 0) / Math.max(workers * 3, 1)));
        const scene = (body.targets && body.targets[0]) || {};
        const wh = scene.width_px && scene.height_px ? `${scene.width_px} × ${scene.height_px} px` : '—';
        const warn = (body.warnings || []).map((item) => escapeHtml(item)).join('<br>');
        const skipped = (body.skipped || []).length;
        const over = body.over_budget
            ? '<div class="text-red-600 mt-1">已超过瓦片预算，请降低层级、缩小范围或减少档期。</div>'
            : '';
        card.innerHTML = `
            <div>瓦片 ${body.tile_count || 0} · 未压缩 ${this.formatBytes(body.uncompressed_bytes)}</div>
            <div>输出约 ${wh} · 预计 ≥ ${seconds} 秒</div>
            ${body.point_count ? `<div>点位 ${body.point_count}${skipped ? `，跳过 ${skipped}` : ''}</div>` : ''}
            ${warn ? `<div class="text-amber-700 mt-1">${warn}</div>` : ''}
            ${over}
        `;
        this.refreshTileSubmitState();
    },

    async estimateTileDownload() {
        this.showStatus('正在预估瓦片范围...', 'loading');
        try {
            const body = await apiService.tileResolveBounds(this.buildTilePayload());
            this.renderTileEstimate(body);
            this.showStatus(body.over_budget ? '预估超出预算' : `预估 ${body.tile_count} 个瓦片`, body.over_budget ? 'error' : 'success');
        } catch (error) {
            this.showStatus('预估失败: ' + error.message, 'error');
        }
    },

    invalidateTilePoints() {
        this.tilePointRevision = (this.tilePointRevision || 0) + 1;
        this.tileParsedPoints = null;
        this.tileEstimate = null;
        const summary = document.getElementById('tile_points_summary');
        if (summary) summary.textContent = '';
        this.refreshTileSubmitState();
    },

    async selectTilePointsFile() {
        try {
            const response = await apiService.selectFile();
            if (response.success && response.path) {
                document.getElementById('tile_points_file').value = response.path;
                this.invalidateTilePoints();
            } else if (response.message) {
                this.showStatus(response.message, 'error');
            }
        } catch (error) {
            this.showStatus('选择文件失败: ' + error.message, 'error');
        }
    },

    async parseTilePoints() {
        const path = (document.getElementById('tile_points_file')?.value || '').trim();
        if (!path) {
            this.showStatus('请先填写或浏览点位文件', 'error');
            return;
        }
        const revision = this.tilePointRevision || 0;
        this.showStatus('正在解析点位...', 'loading');
        try {
            const body = await apiService.parsePointsCsv({
                points_csv: path,
                window_size_m: parseFloat(document.getElementById('tile_window_size')?.value) || 600,
                zoom: parseInt(document.getElementById('tile_zoom')?.value, 10) || 18,
            });
            if ((this.tilePointRevision || 0) !== revision || (document.getElementById('tile_points_file')?.value || '').trim() !== path) return;
            this.tileParsedPoints = body.points || [];
            this.renderTilePointsSummary(body);
            this.refreshTileSubmitState();
            this.showStatus(`解析到 ${body.point_count} 个点位`, 'success');
        } catch (error) {
            if ((this.tilePointRevision || 0) !== revision) return;
            this.tileParsedPoints = null;
            this.refreshTileSubmitState();
            this.showStatus('解析点位失败: ' + error.message, 'error');
        }
    },

    renderTilePointsSummary(body) {
        const box = document.getElementById('tile_points_summary');
        if (!box) return;
        const points = body.points || [];
        const skipped = body.skipped || [];
        const warnings = body.warnings || [];
        const rows = points.slice(0, 20).map((pt) => (
            `<tr><td class="pr-2">${escapeHtml(pt.label || pt.id)}</td>`
            + `<td class="pr-2">${Number(pt.lon).toFixed(5)}</td>`
            + `<td>${Number(pt.lat).toFixed(5)}</td></tr>`
        )).join('');
        const extra = points.length > 20 ? `<div class="text-gray-400 mt-1">仅显示前 20 条，共 ${points.length} 点</div>` : '';
        const skipHtml = skipped.length
            ? `<div class="text-amber-700 mt-1">跳过 ${skipped.length} 行</div>`
            : '';
        const warnHtml = warnings.map((item) => escapeHtml(item)).join('<br>');
        box.innerHTML = points.length
            ? `<table class="w-full text-left"><thead><tr><th class="pr-2">id</th><th class="pr-2">lon</th><th>lat</th></tr></thead><tbody>${rows}</tbody></table>${extra}${skipHtml}${warnHtml ? `<div class="mt-1">${warnHtml}</div>` : ''}`
            : '没有可下载的点位。';
    },

    async detectWaybackVersions() {
        this.showStatus('正在探测 Wayback 档期...', 'loading');
        try {
            const payload = this.buildTilePayload();
            const center = this.getTileProbeCenter();
            if (center) {
                payload.lon = center.lon;
                payload.lat = center.lat;
            }
            const body = await apiService.waybackVersions(payload);
            this.renderWaybackVersions(body.versions || []);
            this.refreshTileSubmitState();
            const warnings = (body.versions || []).filter(item => item.warning).map(item => item.warning);
            this.showStatus(
                `探测到 ${(body.versions || []).length} 个本地更新档期` +
                    (warnings.length ? `；部分元数据获取失败：${warnings.join('；')}` : ''),
                warnings.length ? 'warning' : 'success'
            );
        } catch (error) {
            this.showStatus('档期探测失败: ' + error.message, 'error');
        }
    },

    renderWaybackVersions(records) {
        const box = document.getElementById('wayback_version_list');
        if (!box) return;
        if (!records.length) {
            box.innerHTML = '该位置没有可用档期。';
            box.classList.add('text-gray-400');
            return;
        }
        box.classList.remove('text-gray-400');
        const rows = records.map((rec) => {
            const date = escapeHtml(rec.capture_date || '未知日期');
            const provider = escapeHtml(rec.provider || rec.product || '—');
            const res = rec.src_res_m != null ? `${rec.src_res_m} m` : '—';
            const zmax = rec.max_zoom != null ? rec.max_zoom : '—';
            return `<label class="flex items-start gap-1.5 py-0.5 cursor-pointer">`
                + `<input type="checkbox" class="wayback-version-cb mt-0.5 rounded text-sky1-500" `
                + `data-release="${escapeHtml(rec.release)}" `
                + `data-capture="${escapeHtml(rec.capture_date || '')}" `
                + `data-provider="${escapeHtml(rec.provider || '')}" `
                + `data-max-zoom="${escapeHtml(rec.max_zoom || '')}" `
                + `onchange="uiController.refreshTileSubmitState()">`
                + `<span>${date} · ${provider}<span class="text-gray-400"> · ${res} · 最高 z${zmax}</span></span>`
                + `</label>`;
        }).join('');
        box.innerHTML = rows;
    },

    leafletUrlForSource(spec, version) {
        if (!spec || !spec.id) return '';
        return apiService.tileXyzUrl(spec.id, spec.versioned ? version : null);
    },

    async previewTile() {
        const spec = this.getTileSourceSpec();
        const mode = this.getTileMode();
        if (mode === 'points' && !this.tileParsedPoints?.length) {
            this.showStatus('请先解析点位 CSV / Excel', 'error');
            return;
        }
        if (spec.versioned && this.getSelectedWaybackVersions().length === 0) {
            this.showStatus('预览 Wayback 请先探测并勾选至少一个档期', 'error');
            return;
        }
        this.showStatus('正在加载地图预览…', 'loading');
        try {
            const payload = this.buildTilePayload();
            const body = await apiService.tileResolveBounds(payload);
            const targets = body.targets || [];
            if (!targets.length) {
                this.showStatus('没有可预览的范围', 'error');
                return;
            }
            const boxes = [];
            let west = Infinity;
            let south = Infinity;
            let east = -Infinity;
            let north = -Infinity;
            targets.forEach((target) => {
                const bbox = target.bbox || [];
                if (bbox.length !== 4) return;
                const box = { west: bbox[0], south: bbox[1], east: bbox[2], north: bbox[3] };
                boxes.push(box);
                west = Math.min(west, box.west);
                south = Math.min(south, box.south);
                east = Math.max(east, box.east);
                north = Math.max(north, box.north);
            });
            if (!boxes.length) {
                this.showStatus('没有可预览的范围', 'error');
                return;
            }
            const overlayTiles = !!spec.versioned;
            const zoom = parseInt(document.getElementById('tile_zoom')?.value, 10) || 18;
            const [zmin, zmax] = spec.zoom_range || [3, 21];
            const bounds = [[south, west], [north, east]];
            if (!overlayTiles) {
                mapManager.showGoogleSatelliteBase();
                mapManager.addOnlineImageryPreview('', '下载范围', {
                    bounds,
                    boxes,
                    datum: spec.datum,
                    overlayTiles: false,
                    replace: true,
                    maxNativeZoom: Math.min(zoom, zmax),
                    minZoom: zmin,
                    maxZoom: zmax,
                });
                this.renderTileEstimate(body);
                this.showStatus(`已切到 Google 卫星底图，蓝框为 ${targets.length} 个下载范围`, 'success');
                return;
            }
            const versions = this.getSelectedWaybackVersions();
            const missingUrl = versions.some((item) => {
                const url = this.leafletUrlForSource(spec, item.release);
                return !url || url.indexOf('{z}') < 0;
            });
            if (missingUrl) {
                this.showStatus('数据源缺少瓦片地址，无法预览', 'error');
                return;
            }
            // 先叠较早档期，后叠勾选列表里较新的，图层列表最底下那层盖在上面。
            const usedNames = new Set();
            versions.slice().reverse().forEach((item, index) => {
                const date = item.capture_date || String(item.release);
                let name = `在线预览 · ${spec.label} · ${date}`;
                if (usedNames.has(name)) name += ` (${item.release})`;
                usedNames.add(name);
                const nativeZoom = item.max_zoom
                    ? Math.min(zoom, item.max_zoom, zmax)
                    : Math.min(zoom, zmax);
                mapManager.addOnlineImageryPreview(
                    this.leafletUrlForSource(spec, item.release),
                    name,
                    {
                        bounds,
                        boxes: index === 0 ? boxes : [],
                        datum: spec.datum,
                        overlayTiles: true,
                        replace: index === 0,
                        skipFit: index !== 0,
                        maxNativeZoom: nativeZoom,
                        minZoom: zmin,
                        maxZoom: zmax,
                    },
                );
            });
            this.renderTileEstimate(body);
            this.showStatus(`已在地图上预览 ${versions.length} 个档期（仅预览，未下载）`, 'success');
        } catch (error) {
            this.showStatus('地图预览失败: ' + error.message, 'error');
        }
    },

    async downloadTiles() {
        const spec = this.getTileSourceSpec();
        const mode = this.getTileMode();
        if (mode === 'points' && !this.tileParsedPoints?.length) {
            this.showStatus('请先解析点位 CSV / Excel', 'error');
            return;
        }
        if (spec.versioned && this.getSelectedWaybackVersions().length === 0) {
            this.showStatus('请先探测并勾选至少一个 Wayback 档期', 'error');
            return;
        }
        const payload = this.buildTilePayload();
        const taskKey = `tiles-${Date.now()}`;
        this.showStatus('正在提交在线影像下载...', 'loading', { key: taskKey, title: '在线影像' });
        try {
            const estimate = await apiService.tileResolveBounds(payload);
            this.renderTileEstimate(estimate);
            if (estimate.over_budget) {
                this.showStatus('瓦片数超过上限，请降低层级、缩小范围或减少档期', 'error', { key: taskKey, title: '在线影像' });
                return;
            }
            const data = await apiService.tileDownload(payload);
            if (!data.success || !data.task_id) {
                this.showStatus(data.message || '提交失败', 'error', { key: taskKey, title: '在线影像' });
                return;
            }
            const task = await this.waitForDownloadTask(data.task_id, taskKey, '在线影像');
            if (this.isDetachedTask(task)) return;
            const partial = task.result?.partial_failure || task.result?.failed_units?.length ||
                task.result?.incomplete_units?.length;
            this.showStatus(task.message || '在线影像下载完成', partial ? 'warning' : 'success',
                { key: taskKey, title: '在线影像' });
        } catch (error) {
            this.showStatus('在线影像下载失败: ' + error.message, 'error', { key: taskKey, title: '在线影像' });
        }
    },
};

Object.assign(UIController.prototype, TilesUI);
