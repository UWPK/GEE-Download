/** 由 UIController 拆分出的业务模块。 */
const LandcoverUI = {
    async initLandcoverDatasets() {
        try {
            const response = await apiService.getLandcoverDatasets();
            if (response.success) {
                this.landcoverDatasets = response.datasets;
                const select = document.getElementById('lc_dataset');
                select.innerHTML = '<option value="">-- 请选择数据集 --</option>';

                for (const [key, config] of Object.entries(response.datasets)) {
                    const option = document.createElement('option');
                    option.value = key;
                    option.textContent = config.name;
                    select.appendChild(option);
                }
            }
        } catch (error) {
            // 不静默：GEE 未授权时这里会失败，而 landcoverDatasets 保持为 {}，
            // 用户在土地覆盖 Tab 只会看到一个空下拉却不知道原因
            console.error('加载土地覆盖数据集失败:', error);
            this.showStatus('土地覆盖数据集加载失败: ' + error.message, 'error');
        }
    },

    /**
     * 数据集变化时的回调
     */
    onLandcoverDatasetChange() {
        const datasetKey = document.getElementById('lc_dataset').value;
        if (!datasetKey) {
            document.getElementById('lc_dataset_desc').classList.add('hidden');
            document.getElementById('lc_time_panel').classList.add('hidden');
            document.getElementById('lc-time-step').classList.add('hidden');
            document.getElementById('lc_coding_panel').classList.add('hidden');
            document.getElementById('lc_terrain_panel').classList.add('hidden');
            return;
        }

        const config = this.landcoverDatasets[datasetKey];

        // 显示描述
        const descEl = document.getElementById('lc_dataset_desc');
        const scaleNote = config.scale_note ? `（${config.scale_note}）` : '';
        const scaleLabel = config.scale_note ? '默认导出尺度' : '分辨率';
        const storage = config.storage || {};
        const storageLabel = storage.dtype && storage.dtype !== 'native'
            ? ` | 原始分类导出 ${storage.dtype.toUpperCase()}，${storage.bytes_per_pixel} 字节/像元，NoData=${storage.nodata}`
            : ' | 导出保留原始数值精度';
        descEl.textContent = `${config.description} | ${scaleLabel}: ${config.scale}m${scaleNote}${storageLabel}`;
        descEl.classList.remove('hidden');

        const codingPanel = document.getElementById('lc_coding_panel');
        const terrainPanel = document.getElementById('lc_terrain_panel');
        const isTerrain = config.product_kind === 'terrain';
        if (isTerrain) {
            codingPanel.classList.add('hidden');
        } else if (config.supports_remap) {
            codingPanel.classList.remove('hidden');
            const originalRadio = document.querySelector('input[name="lc_coding"][value="original"]');
            if (originalRadio) originalRadio.checked = true;
        } else {
            codingPanel.classList.add('hidden');
        }

        this.renderLandcoverTerrainBands(isTerrain ? (config.terrain_bands || []) : []);
        terrainPanel.classList.toggle('hidden', !isTerrain);

        // 显示时间面板
        document.getElementById('lc_time_panel').classList.remove('hidden');
        document.getElementById('lc-time-step').classList.remove('hidden');

        // 隐藏所有时间选择面板
        document.getElementById('lc_time_single').classList.add('hidden');
        document.getElementById('lc_time_annual').classList.add('hidden');
        document.getElementById('lc_time_range').classList.add('hidden');

        const singleHint = document.getElementById('lc_time_single_hint');
        // 根据时间类型显示相应面板
        if (config.time_type === 'single' || config.time_type === 'static') {
            if (singleHint) {
                singleHint.textContent = isTerrain ? '该产品为静态地形数据，无需选择年份' : '该数据集为固定年份';
            }
            document.getElementById('lc_time_single').classList.remove('hidden');
        } else if (config.time_type === 'annual') {
            const yearInput = document.getElementById('lc_year');
            const yearLabel = document.getElementById('lc_year_label');
            const defaultYear = (config.year === null || config.year === undefined)
                ? config.year_range[1] : config.year;
            yearInput.min = config.year_range[0];
            yearInput.max = config.year_range[1];
            yearInput.value = defaultYear;
            yearLabel.textContent = defaultYear;
            const availableSelect = document.getElementById('lc_available_years');
            const availableYears = config.available_years || [];
            yearInput.classList.toggle('hidden', availableYears.length > 0);
            availableSelect.classList.toggle('hidden', availableYears.length === 0);
            availableSelect.innerHTML = '';
            availableYears.forEach(year => {
                const option = document.createElement('option');
                option.value = year;
                option.textContent = year;
                availableSelect.appendChild(option);
            });
            if (availableYears.length > 0) {
                availableSelect.value = String(availableYears.includes(defaultYear) ? defaultYear : availableYears[availableYears.length - 1]);
                this.onLandcoverYearSelect();
            }
            document.getElementById('lc_time_annual').classList.remove('hidden');
        } else if (config.time_type === 'range') {
            const year = config.year_range[1];
            document.getElementById('lc_start_date').value = `${year}-01-01`;
            document.getElementById('lc_end_date').value = `${year}-12-31`;
            document.getElementById('lc_time_range').classList.remove('hidden');
        }
    },

    onLandcoverYearSelect() {
        const value = document.getElementById('lc_available_years').value;
        document.getElementById('lc_year').value = value;
        document.getElementById('lc_year_label').textContent = value;
    },

    getLandcoverCoding() {
        const panel = document.getElementById('lc_coding_panel');
        if (!panel || panel.classList.contains('hidden')) {
            return 'original';
        }
        const checked = document.querySelector('input[name="lc_coding"]:checked');
        return (checked && checked.value === 'remapped') ? 'remapped' : 'original';
    },

    /**
     * 年度数据集年份校验：拒绝空值/非整数/布尔与越界年份，不做静默改年。
     * 返回整数年份；不合法时提示用户并返回 null（调用方应直接中止）。
     */
    parseLandcoverYear(config, raw) {
        const text = String(raw === null || raw === undefined ? '' : raw).trim();
        if (!/^[+-]?\d+$/.test(text)) {
            this.showStatus(`年份必须为整数，收到: ${text || '(空)'}`, 'error');
            return null;
        }
        const value = parseInt(text, 10);
        const range = config && config.year_range;
        if (range && (value < range[0] || value > range[1])) {
            this.showStatus(`年份 ${value} 超出 ${range[0]}-${range[1]} 范围`, 'error');
            return null;
        }
        return value;
    },

    renderLandcoverTerrainBands(bands) {
        const host = document.getElementById('lc_terrain_bands');
        if (!host) return;
        host.innerHTML = (bands || []).map((item) => (
            `<label class="flex items-center gap-1"><input type="checkbox" class="lc-terrain-cb rounded text-sky1-500" value="${item.value}" checked> ${item.label}</label>`
        )).join('');
    },

    getLandcoverTerrainBands() {
        const panel = document.getElementById('lc_terrain_panel');
        if (!panel || panel.classList.contains('hidden')) return null;
        return Array.from(document.querySelectorAll('.lc-terrain-cb:checked')).map((cb) => cb.value);
    },

    /**
     * 预览土地覆盖数据
     */
    async previewLandcover() {
        const datasetKey = document.getElementById('lc_dataset').value;
        if (!datasetKey) {
            alert('请先选择数据集');
            return;
        }

        const config = this.landcoverDatasets[datasetKey];
        const roiData = this.getCommonROIParams();
        const coding = this.getLandcoverCoding();

        // 获取时间参数
        let year = null, start_date = null, end_date = null;
        if (config.time_type === 'annual') {
            // strict_year 数据集（如 ALCC）越界/非整数直接报错，绝不静默改年
            const rawYear = document.getElementById('lc_year').value;
            year = config.strict_year || config.available_years?.length
                ? this.parseLandcoverYear(config, rawYear) : parseInt(rawYear, 10);
            if (year === null) return;
            if (config.available_years?.length && !config.available_years.includes(year)) {
                this.showStatus(`年份 ${year} 不在该数据集可用年份中`, 'error');
                return;
            }
        } else if (config.time_type === 'range') {
            start_date = document.getElementById('lc_start_date').value;
            end_date = document.getElementById('lc_end_date').value;
        }

        this.showStatus('正在生成预览...', 'loading');
        this.simulateProgress();

        try {
            const response = await apiService.previewLandcover({
                ...roiData,
                dataset: datasetKey,
                year,
                start_date,
                end_date,
                coding,
                bands: this.getLandcoverTerrainBands(),
            });

            if (response.success) {
                // 添加图层，附带完整的metadata（包含完整ROI参数）
                const metadata = {
                    kind: 'landcover',
                    layerGroup: 'landcover',
                    bounds: response.layer.bounds,
                    dataset: datasetKey,
                    year,
                    start_date,
                    end_date,
                    coding,
                    bands: this.getLandcoverTerrainBands(),
                    // 保存完整的ROI数据
                    ...roiData
                };
                mapManager.addTileLayer(response.layer.url, response.layer.name, metadata);

                // 添加图例
                if (response.legend && response.legend.length > 0) {
                    mapManager.addLegend(response.layer.name, response.legend, response.coding || coding);
                }

                this.showStatus(`已加载 ${response.layer.name}`, 'success');
                this.updateProgressBar(100);
            } else {
                this.showStatus(response.message || '未知错误', 'error');
            }
        } catch (error) {
            console.error('土地覆盖预览错误:', error);
            this.showStatus(error.message || '未知错误', 'error');
        }
    },

    async downloadSelectedLandcover() {
        // 整段用 try/catch 包住：原实现里 getSelectedLandcoverLayers() 的
        // TypeError 在任何 catch 之外，异常直接冒泡 —— 界面无任何提示，
        // 按钮像坏了一样毫无反应。
        let selectedLayers;
        try {
            selectedLayers = mapManager.getSelectedLandcoverLayers();
        } catch (e) {
            this.showStatus('读取已选图层失败: ' + e.message, 'error');
            return;
        }

        if (!selectedLayers || selectedLayers.length === 0) {
            this.showStatus('请先预览并选择要下载的图层', 'error');
            return;
        }

        const split_tiles = document.getElementById('lc_split_tiles')?.checked || false;
        if (split_tiles) {
            const tileCheck = this.validateTiling('lc_tile_rows', 'lc_tile_cols');
            if (!tileCheck.valid) {
                this.showStatus(tileCheck.message, 'error');
                return;
            }
        }
        const tile_rows = parseInt(document.getElementById('lc_tile_rows')?.value || 2, 10);
        const tile_cols = parseInt(document.getElementById('lc_tile_cols')?.value || 2, 10);
        const basePath = document.getElementById('path-base').value.trim() || null;
        const summaryKey = this.createTaskKey('landcover-summary');
        this.showStatus(`准备下载 ${selectedLayers.length} 个图层...`, 'loading', { key: summaryKey, title: '土地覆盖下载' });
        this.simulateProgress(summaryKey);

        let successCount = 0;
        let partialCount = 0;
        let failCount = 0;
        // 用户关卡转后台的任务：既不算成功也不算失败，单独计数
        let detachedCount = 0;

        for (const layerInfo of selectedLayers) {
            const metadata = layerInfo.metadata;
            const roiData = {
                province: metadata.province,
                city: metadata.city,
                county: metadata.county,
                asset_id: metadata.asset_id,
                local_shp: metadata.local_shp
            };
            const taskKey = this.createTaskKey(`landcover-download-${metadata.dataset || 'layer'}`);

            try {
                this.showStatus(`正在提交 ${layerInfo.name}...`, 'loading', { key: taskKey, title: '土地覆盖下载' });
                this.simulateProgress(taskKey);
                const response = await apiService.downloadLandcover({
                    ...roiData,
                    dataset: metadata.dataset,
                    year: metadata.year,
                    start_date: metadata.start_date,
                    end_date: metadata.end_date,
                    coding: metadata.coding || 'original',
                    bands: metadata.bands,
                    split_tiles,
                    tile_rows,
                    tile_cols,
                    custom_download_path: basePath
                });

                if (response.success) {
                    const task = await this.waitForDownloadTask(response.task_id, taskKey, '土地覆盖下载');
                    if (this.isDetachedTask(task)) {
                        detachedCount++;
                        continue;
                    }
                    this.updateProgressBar(100, taskKey);
                    this.showStatus(task.message || `${layerInfo.name} 下载完成`, this.getTaskCompletionType(task), { key: taskKey, title: '土地覆盖下载' });
                    if (this.getTaskCompletionType(task) === 'warning') {
                        partialCount++;
                    } else {
                        successCount++;
                    }
                } else {
                    this.updateProgressBar(100, taskKey);
                    this.showStatus(response.message || `${layerInfo.name} 下载失败`, 'error', { key: taskKey, title: '土地覆盖下载' });
                    failCount++;
                }
            } catch (error) {
                console.error(`下载 ${layerInfo.name} 失败:`, error);
                this.updateProgressBar(100, taskKey);
                this.showStatus(error.message || `${layerInfo.name} 下载失败`, 'error', { key: taskKey, title: '土地覆盖下载' });
                failCount++;
            }

            this.showStatus(`已处理 ${successCount + partialCount + failCount + detachedCount}/${selectedLayers.length} 个图层`, 'loading', { key: summaryKey, title: '土地覆盖下载' });
        }

        this.updateProgressBar(100, summaryKey);
        if (failCount === 0 && detachedCount === 0 && partialCount === 0) {
            this.showStatus(`全部下载完成 (${successCount}/${selectedLayers.length})`, 'success', { key: summaryKey, title: '土地覆盖下载' });
        } else {
            // 转后台的任务不能算"完成"，汇总文案分开列，避免"全部完成 (1/2)"式自相矛盾
            const parts = [`完成 ${successCount}`];
            if (partialCount > 0) parts.push(`部分完成 ${partialCount}`);
            if (detachedCount > 0) parts.push(`转后台 ${detachedCount}`);
            if (failCount > 0) parts.push(`失败 ${failCount}`);
            this.showStatus(`下载结束: ${parts.join(' / ')}`, failCount > 0 ? 'error' : (partialCount > 0 ? 'warning' : 'success'), { key: summaryKey, title: '土地覆盖下载' });
        }
    },

    /**
     * 弹出系统文件夹选择框，把结果写入指定输入框
     */
};

Object.assign(UIController.prototype, LandcoverUI);
