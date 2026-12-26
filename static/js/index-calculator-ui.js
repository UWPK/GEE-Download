// ==================== 指数计算器模块 ====================

const idxCalc = {
    // 指数元数据全部从后端拉取，唯一真相源是后端的 indices.INDEX_REGISTRY。
    // 原先公式表、量程表在前端各硬编码一份，配色又在 index.html 里写死，
    // 与后端多份维护、必然漂移。
    indexLibrary: {},        // 预设公式库（含 range / palette / note）
    palettes: {},            // 配色方案预设
    indexVis: {},            // 每个指数的默认可视化参数
    requiredBands: {},       // 指数 -> 所需波段
    dataSourceBands: {},     // 数据源 -> 实际产出波段
    userSelectable: [],      // 时序分析可选指数
    currentTileUrl: null,
    activeContext: null,
    modisProducts: new Map(),

    /**
     * 初始化：拉取指数库与配色方案，动态填充下拉框
     */
    async initialize() {
        try {
            const [libResp, palResp] = await Promise.all([
                apiService.getIndexLibrary(),
                apiService.getIndexPalettes(),
            ]);
            if (libResp.success) {
                this.indexLibrary = libResp.indices || {};
                this.requiredBands = libResp.required_bands || {};
                this.dataSourceBands = libResp.data_source_bands || {};
                this.modisProducts = new Map((libResp.modis_products || []).map(product => [product.key, product]));
                this.userSelectable = libResp.user_selectable || [];
                // 每个指数 Int16 输出时的定标系数，与后端写进文件名的是同一个数
                uiController.int16Scale = libResp.int16_scale || {};
                this._fillPresetSelect();
                uiController.updateScaleHint();
            }
            if (palResp.success) {
                this.palettes = palResp.palettes || {};
                this.indexVis = palResp.index_vis || {};
                this._fillPaletteSelect();
            }
        } catch (e) {
            // 拉取失败不阻塞整个应用：预设下拉保持 HTML 里的静态兜底选项，
            // 用户仍可手写公式（validate/preview 走的都是后端）
            console.warn('加载指数库失败，将使用静态预设:', e.message);
        }
    },

    _fillPresetSelect() {
        const select = document.getElementById('idx_calc_preset');
        if (!select || !Object.keys(this.indexLibrary).length) return;
        const current = select.value;
        select.innerHTML = '<option value="">-- 自定义公式 --</option>';
        Object.entries(this.indexLibrary).forEach(([name, info]) => {
            const option = document.createElement('option');
            option.value = name;
            option.textContent = info.description ? `${name} - ${info.description}` : name;
            select.appendChild(option);
        });
        if (current) select.value = current;
    },

    _fillPaletteSelect() {
        const select = document.getElementById('idx_calc_palette');
        if (!select || !Object.keys(this.palettes).length) return;
        const labels = {
            green: '植被 (白→橙→绿)',
            water: '水体 (红→黄→青→蓝)',
            thermal: '热力 (蓝→青→绿→黄→红)',
            spectral: '光谱 (紫→蓝→绿→黄→红)',
        };
        const current = select.value;
        select.innerHTML = '';
        Object.keys(this.palettes).forEach(key => {
            const option = document.createElement('option');
            option.value = key;
            option.textContent = labels[key] || key;
            select.appendChild(option);
        });
        if (current && this.palettes[current]) select.value = current;
    },

    onPresetChange() {
        const preset = document.getElementById('idx_calc_preset').value;
        const formulaInput = document.getElementById('idx_calc_formula');
        const nameInput = document.getElementById('idx_calc_name');
        const minInput = document.getElementById('idx_calc_min');
        const maxInput = document.getElementById('idx_calc_max');
        const msg = document.getElementById('idx-calc-validation-msg');

        const info = preset ? this.indexLibrary[preset] : null;
        if (info && info.formula) {
            formulaInput.value = info.formula;
            nameInput.value = preset;
            if (Array.isArray(info.range) && info.range.length === 2) {
                minInput.value = info.range[0];
                maxInput.value = info.range[1];
            }
            if (info.formula_exact === false && info.note) {
                // 该预设公式与时序链路的实现不严格等价，明确告知用户
                msg.textContent = `⚠ 已加载公式，注意：${info.note}`;
                msg.className = 'text-xs text-amber-600';
            } else if (Array.isArray(info.valid_range) && info.valid_range.length === 2) {
                // 声明了物理有效区间：区间外的像元掩成 NoData（不是置 0、
                // 也不是钳到边界）。提前说清楚，用户看到影像上有空洞时
                // 才知道那是"没有有效观测"而不是 bug。
                msg.textContent =
                    `✓ 已加载预定义公式；超出 ${info.valid_range[0]} ~ ${info.valid_range[1]} `
                    + '的像元按无效观测掩膜为 NoData（改动公式后不再套用此区间）';
                msg.className = 'text-xs text-green-600';
            } else {
                msg.textContent = '✓ 已加载预定义公式';
                msg.className = 'text-xs text-green-600';
            }
        } else {
            formulaInput.value = '';
            nameInput.value = 'CustomIndex';
            minInput.value = -1;
            maxInput.value = 1;
            msg.textContent = '';
        }
    },

    async validateFormula() {
        const formula = document.getElementById('idx_calc_formula').value.trim();
        const msg = document.getElementById('idx-calc-validation-msg');
        if (!formula) {
            msg.textContent = '请输入公式';
            msg.className = 'text-xs text-red-600';
            return;
        }
        try {
            const data = await apiService.validateIndexFormula(formula);
            if (data.valid) {
                msg.textContent = `✓ 公式合法，使用波段: ${data.bands.join(', ')}`;
                msg.className = 'text-xs text-green-600';
            } else {
                msg.textContent = `✗ ${data.error}`;
                msg.className = 'text-xs text-red-600';
            }
        } catch (e) {
            msg.textContent = '验证请求失败: ' + e.message;
            msg.className = 'text-xs text-red-600';
        }
    },

    /** 返回完整 GeoJSON，后端负责转换为 GEE 几何体。 */
    _roiGeometry() {
        const layer = mapManager.roiLayer;
        if (!layer) return null;
        const geojson = layer.toGeoJSON();
        if (!geojson) return null;
        return geojson;
    },

    _clone(value) {
        return JSON.parse(JSON.stringify(value));
    },

    _formatTimeContext(params) {
        if (params.time_mode === 'date_range') return `${params.start_date} 至 ${params.end_date}`;
        return `${params.start_year}-${params.end_year} 年 ${params.start_month}-${params.end_month} 月`;
    },

    _captureTimeSeriesContext() {
        if (!mapManager.roiLayer) return { error: '请先加载研究区域' };
        const family = uiController.activeTimeSeriesFamily || 'optical';
        if (family === 'modis') {
            const params = uiController.getModisParams();
            const validation = uiController.validateModisParams(params);
            if (!validation.valid) return { error: validation.message };
            const product = this.modisProducts.get(params.product) || uiController.getModisProduct?.();
            return {
                mode: 'modis_timeseries',
                roi: this._clone(uiController.getCommonROIParams()),
                params: this._clone(params),
                scale: product?.scale || 500,
                sourceLabel: product?.name || 'MODIS',
                availableBands: product?.bands || [],
                summary: `MODIS · ${product?.name || params.product} · ${this._formatTimeContext(params)}`,
            };
        }

        const params = uiController.getAnalysisParams();
        const validation = uiController.validateAnalysisParams(params);
        if (!validation.valid) return { error: validation.message };
        const sourceLabel = family === 'sar' ? 'SAR · Sentinel-1' : params.data_source;
        return {
            mode: 'timeseries',
            roi: this._clone(uiController.getCommonROIParams()),
            params: this._clone(params),
            scale: this._nativeScale(params.data_source),
            sourceLabel,
            availableBands: this.dataSourceBands[params.data_source] || [],
            summary: `${sourceLabel} · ${this._formatTimeContext(params)}`,
        };
    },

    _applyContext(context) {
        this.activeContext = context;
        const label = document.getElementById('idx-calc-context');
        if (label) label.textContent = context.summary;
        this._updatePresetAvailability(context.availableBands || []);
    },

    _updatePresetAvailability(availableBands) {
        const available = new Set(availableBands);
        const select = document.getElementById('idx_calc_preset');
        if (!select) return;
        Array.from(select.options).forEach(option => {
            if (!option.value) return;
            const required = this.requiredBands[option.value] || [];
            const supported = required.every(band => available.has(band));
            option.disabled = !supported;
            option.hidden = !supported;
        });
        if (select.selectedOptions[0]?.disabled) {
            select.value = '';
            this.onPresetChange();
        }
    },

    openForTimeSeries() {
        const context = this._captureTimeSeriesContext();
        if (context.error) {
            uiController.showStatus(context.error, 'error', { key: 'index-calculator', title: '指数计算器' });
            return;
        }
        this._applyContext(context);
        document.getElementById('index-calc-drawer')?.classList.remove('hidden');
    },

    syncTimeSeriesContext() {
        const context = this._captureTimeSeriesContext();
        if (context.error) {
            uiController.showStatus(context.error, 'error', { key: 'index-calculator', title: '指数计算器' });
            return;
        }
        this._applyContext(context);
        uiController.showStatus('已同步当前时序条件', 'success', { key: 'index-calculator', title: '指数计算器' });
    },

    _nativeScale(dataSource) {
        if (!dataSource) return 10;
        const name = String(dataSource);
        if (name.indexOf('Landsat') >= 0 || name.indexOf('HLS') >= 0) return 30;
        return 10;
    },

    _singleSourceKey(satellite) {
        if (!satellite) return 'Sentinel-2';
        if (satellite.indexOf('Landsat') >= 0) return 'Landsat原始数据';
        if (satellite.indexOf('HLSL30') >= 0) return 'HLSL30';
        if (satellite.indexOf('HLSS30') >= 0) return 'HLSS30';
        if (satellite === 'Sentinel-1') return 'Sentinel-1';
        return 'Sentinel-2';
    },

    openForSingleScene() {
        const ids = Array.from(uiController.selectedImageIds || []);
        if (!ids.length) {
            uiController.showStatus('请先在单景列表中选择一张影像', 'error', { key: 'index-calculator', title: '指数计算器' });
            return;
        }
        const imageId = ids[0];
        const satellite = uiController.getSatelliteFromId(imageId);
        const sourceKey = this._singleSourceKey(satellite);
        this._applyContext({
            mode: 'single',
            imageId,
            satellite,
            roi: this._roiGeometry(),
            scale: this._nativeScale(satellite),
            sourceLabel: satellite,
            availableBands: this.dataSourceBands[sourceKey] || [],
            summary: `单景 · ${satellite} · ${imageId.split('/').pop()}`,
        });
        document.getElementById('index-calc-drawer')?.classList.remove('hidden');
    },

    close() {
        document.getElementById('index-calc-drawer')?.classList.add('hidden');
    },

    _resolveImageSource() {
        if (this.activeContext) return this.activeContext;
        return this._captureTimeSeriesContext();
    },
    async preview() {
        const formula = document.getElementById('idx_calc_formula').value.trim();
        const indexName = document.getElementById('idx_calc_name').value.trim() || 'CustomIndex';
        const visMin = parseFloat(document.getElementById('idx_calc_min').value);
        const visMax = parseFloat(document.getElementById('idx_calc_max').value);
        const paletteKey = document.getElementById('idx_calc_palette').value;

        if (!formula) {
            alert('请先输入或选择指数公式');
            return;
        }

        const source = this._resolveImageSource();
        if (source.error) {
            alert(source.error);
            return;
        }

        const modeLabel = source.sourceLabel || (source.mode === 'timeseries' ? '时序合成影像' : source.satellite);
        uiController.showStatus('正在计算指数...', 'loading');

        try {
            const body = {
                mode: source.mode,
                formula,
                index_name: indexName,
                vis_min: isNaN(visMin) ? null : visMin,
                vis_max: isNaN(visMax) ? null : visMax,
                palette_key: paletteKey
            };
            if (source.mode === 'timeseries' || source.mode === 'modis_timeseries') {
                body.roi = source.roi;
                body.params = source.params;
            } else {
                body.image_id = source.imageId;
                body.satellite = source.satellite;
                body.roi = source.roi;
            }

            const data = await apiService.previewIndex(body);

            if (data.success) {
                const layerName = `${indexName} (${modeLabel})`;
                mapManager.addTileLayer(data.tile_url, layerName, { opacity: 0.85, kind: 'index', layerGroup: 'index', bounds: data.bounds });
                this.currentTileUrl = data.tile_url;
                uiController.showStatus(`指数 ${indexName} 预览已加载`, 'success');
            } else {
                uiController.showStatus('计算失败: ' + (data.error || data.message), 'error');
            }
        } catch (e) {
            uiController.showStatus('请求错误: ' + e.message, 'error');
        }
    },

    async download() {
        const formula = document.getElementById('idx_calc_formula').value.trim();
        const indexName = document.getElementById('idx_calc_name').value.trim() || 'CustomIndex';

        if (!formula) {
            alert('请先输入或选择指数公式');
            return;
        }

        const source = this._resolveImageSource();
        if (source.error) {
            alert(source.error);
            return;
        }

        const basePath = document.getElementById('path-base')?.value.trim();
        if (!basePath) {
            uiController.showStatus('请先在设置中配置下载根目录', 'error');
            uiController.showPathSettings();
            return;
        }

        const p = source.params || {};
        let fileName;
        if (source.mode === 'modis_timeseries') {
            fileName = `${indexName}_MODIS_${p.product || 'Product'}_${p.start_year || ''}-${p.end_year || ''}`;
        } else if (source.mode === 'timeseries') {
            fileName = `${indexName}_${p.data_source || 'Composite'}_${p.start_year || ''}-${p.end_year || ''}`;
        } else {
            const safeId = source.imageId.split('/').pop().substring(0, 50);
            fileName = `${indexName}_${safeId}`;
        }
        const taskKey = uiController.createTaskKey('idx');
        const taskTitle = `指数导出 ${indexName}`;
        uiController.showStatus('正在创建导出任务...', 'loading', { key: taskKey, title: taskTitle });

        try {
            const body = {
                mode: source.mode,
                formula,
                index_name: indexName,
                // 与其他三个下载入口保持同一来源：直接读输入框的实时值。
                // 原先读的是内存态 currentPathConfig.download_dir，
                // 用户改了路径但没点"保存配置"时会写到旧目录去。
                custom_download_path: document.getElementById('path-base')?.value.trim() || null,
                file_name: fileName,
                scale: source.scale || 10,
                index_dtype: document.getElementById('index_dtype')?.value || 'float32',
                split_tiles: false
            };
            if (source.mode === 'timeseries' || source.mode === 'modis_timeseries') {
                body.roi = source.roi;
                body.params = source.params;
            } else {
                body.image_id = source.imageId;
                body.satellite = source.satellite;
                body.roi = source.roi;
            }

            const data = await apiService.exportIndex(body);

            if (data.success) {
                // 走统一的任务轮询流程（与时间序列下载一致）

                uiController.showStatus('任务已提交，等待后台下载...', 'loading', { key: taskKey, title: taskTitle, progress: 5 });
                const task = await uiController.waitForDownloadTask(data.task_id, taskKey, taskTitle);
                if (uiController.isDetachedTask(task)) return;
                uiController.updateProgressBar(100, taskKey);
                uiController.showStatus(task.message || '下载完成', uiController.getTaskCompletionType(task), { key: taskKey, title: taskTitle });
            } else {
                uiController.showStatus('导出失败: ' + (data.error || data.message), 'error', { key: taskKey, title: taskTitle });
            }
        } catch (e) {
            uiController.showStatus('请求错误: ' + e.message, 'error', { key: taskKey, title: taskTitle });
        }
    }
};



