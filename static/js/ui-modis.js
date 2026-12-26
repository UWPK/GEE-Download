const MODIS_FALLBACK_PRODUCTS = [
    { key: 'vegetation', name: '植被指数 (MOD13Q1)', id: 'MODIS/061/MOD13Q1', native_period: '16 天', scale: 250, year_min: 2000, year_max: 2026, bands: ['NDVI', 'EVI'], default_bands: ['NDVI', 'EVI'], aggregation: ['median', 'mean', 'max', 'min'], qa_options: [{ value: 0, label: '最高质量' }, { value: 1, label: '可用但需检查' }, { value: 2, label: '雪/冰影响' }, { value: 3, label: '云影响' }], default_qa_values: [0, 1], variants: {} },
    { key: 'reflectance_nbar', name: 'NBAR 多光谱反射率 (MCD43A4)', id: 'MODIS/061/MCD43A4', native_period: '每日', scale: 500, year_min: 2000, year_max: 2026, bands: ['Red', 'Green', 'Blue', 'NIR', 'SWIR1', 'SWIR2', 'SWIR3'], default_bands: ['Red', 'Green', 'Blue', 'NIR', 'SWIR1', 'SWIR2', 'SWIR3'], aggregation: ['median', 'mean', 'min'], qa_options: [], default_qa_values: [], variants: {} },
    { key: 'reflectance_surface', name: '地表反射率 (MOD09A1)', id: 'MODIS/061/MOD09A1', native_period: '8 天', scale: 500, year_min: 2000, year_max: 2026, bands: ['Red', 'Green', 'Blue', 'NIR', 'SWIR1', 'SWIR2', 'SWIR3'], default_bands: ['Red', 'Green', 'Blue', 'NIR', 'SWIR1', 'SWIR2', 'SWIR3'], aggregation: ['median', 'mean', 'min'], qa_options: [{ value: 0, label: '晴空' }, { value: 1, label: '多云' }, { value: 2, label: '混合云' }, { value: 3, label: '未设定' }], default_qa_values: [0], variants: {} },
    { key: 'lst', name: '地表温度 (MOD11A2)', id: 'MODIS/061/MOD11A2', native_period: '8 天', scale: 1000, year_min: 2000, year_max: 2026, bands: ['LST_Day', 'LST_Night'], default_bands: ['LST_Day'], aggregation: ['median', 'mean', 'min'], qa_options: [{ value: 0, label: '高质量 LST' }, { value: 1, label: '其他质量 LST' }, { value: 2, label: '云影响' }, { value: 3, label: '未生成 LST' }], default_qa_values: [0, 1], variants: { terra: { name: 'Terra' }, aqua: { name: 'Aqua' } } },
    { key: 'et_pet', name: '蒸散发与潜在蒸散发 (MOD16A2GF)', id: 'MODIS/061/MOD16A2GF', native_period: '8 天', scale: 500, year_min: 2000, year_max: 2025, bands: ['ET', 'PET'], default_bands: ['ET', 'PET'], aggregation: ['sum', 'mean', 'min'], qa_options: [], default_qa_values: [], variants: {} },
    { key: 'gpp', name: '总初级生产力 (MOD17A2HGF)', id: 'MODIS/061/MOD17A2HGF', native_period: '8 天', scale: 500, year_min: 2000, year_max: 2025, bands: ['GPP'], default_bands: ['GPP'], aggregation: ['sum', 'mean', 'min'], qa_options: [{ value: 0, label: '优良观测' }, { value: 1, label: '其他观测' }], default_qa_values: [0], variants: {} },
    { key: 'chirps', name: '降水 CHIRPS (5日)', id: 'UCSB-CHG/CHIRPS/PENTAD', native_period: '5 日', scale: 5566, year_min: 1981, year_max: 2026, bands: ['precipitation'], default_bands: ['precipitation'], aggregation: ['sum', 'mean', 'min'], qa_options: [], default_qa_values: [], variants: {}, family: 'climate' },
];

const ModisUI = {
    async initModisProducts() {
        if (!document.getElementById('modis_product')) return;
        this.modisProducts = new Map(MODIS_FALLBACK_PRODUCTS.map(product => [product.key, product]));
        this.renderModisProductCatalog();
        document.getElementById('modis_product').addEventListener('change', () => this.updateModisProductOptions());
        document.querySelectorAll('input[name="modis_time_mode"]').forEach(input => {
            input.addEventListener('change', () => this.updateModisTimeMode());
        });
        document.getElementById('modis_time_granularity')?.addEventListener('change', () => this.updateModisYearStepVisibility());
        this.updateModisProductOptions();
        this.updateModisTimeMode();

        try {
            const response = await apiService.getModisProducts();
            const products = response.products || [];
            if (!products.length) throw new Error('产品目录为空');
            this.modisProducts = new Map(products.map(product => [product.key, product]));
            this.renderModisProductCatalog();
            this.updateModisProductOptions();
        } catch (error) {
            console.error('加载 MODIS 产品目录失败:', error);
        }
    },

    renderModisProductCatalog() {
        const select = document.getElementById('modis_product');
        const cards = document.getElementById('modis_product_cards');
        if (!select || !cards) return;
        const current = select.value || 'vegetation';
        const products = Array.from(this.modisProducts.values());
        select.innerHTML = products.map(product =>
            '<option value="' + product.key + '">' + product.name + '</option>'
        ).join('');
        select.value = this.modisProducts.has(current) ? current : products[0].key;
        cards.innerHTML = products.map(product =>
            '<button type="button" data-modis-product="' + product.key + '" class="text-left border border-gray-200 hover:border-blue-400 hover:bg-blue-50 px-2.5 py-2 rounded transition-colors">'
            + '<span class="block text-xs font-medium text-gray-700">' + product.name + '</span>'
            + '<span class="block mt-1 text-[11px] text-gray-500">' + product.scale + ' m · ' + product.native_period + '</span></button>'
        ).join('');
        cards.querySelectorAll('[data-modis-product]').forEach(button => {
            button.addEventListener('click', () => {
                select.value = button.dataset.modisProduct;
                this.updateModisProductOptions();
            });
        });
    },

    selectTimeSeriesFamily(family) {
        this.activeTimeSeriesFamily = family;
        const isModis = family === 'modis';
        document.getElementById('timeseries-highres-panel')?.classList.toggle('hidden', isModis);
        document.getElementById('timeseries-modis-panel')?.classList.toggle('hidden', !isModis);
        // 时间配置：光学/SAR 用 ts-highres-time，MODIS 用 modis-time-config
        document.getElementById('ts-highres-time')?.classList.toggle('hidden', isModis);
        document.getElementById('modis-time-config')?.classList.toggle('hidden', !isModis);
        // 质量控制：光学/SAR 用 cloud-filter-section，MODIS 用质量等级
        document.getElementById('cloud-filter-section')?.classList.toggle('hidden', isModis);
        document.getElementById('modis-quality-filter-section')?.classList.toggle('hidden', !isModis);
        // 导出设置：光学/SAR 用 ts-highres-export，MODIS 用 modis-export
        document.getElementById('ts-highres-export')?.classList.toggle('hidden', isModis);
        document.getElementById('modis-export')?.classList.toggle('hidden', !isModis);
        // 指数选择步骤：仅光学/HLS 显示（MODIS 走预览/导出专属按钮）
        document.querySelector('.step-card[data-step="index"]')?.classList.toggle('hidden', isModis);
        // 附加选项行（#ts-extra-options）：MODIS 也显示，按产品渲染选项
        this.renderExtraOptions();
        // 统一操作栏：按钮行为按产品族分发，不换按钮组（避免用户混淆）。
        // MODIS 模式："开始分析"=预览时序、"影像"=提交导出、隐藏"指数"。
        const dlBtn = document.getElementById('ts-download-btn');
        if (dlBtn) {
            dlBtn.innerHTML = isModis
                ? '<i class="fa-solid fa-download"></i> 提交导出'
                : '<i class="fa-solid fa-download"></i> 影像';
        }
        document.getElementById('ts-download-index-btn')?.classList.toggle('hidden', isModis);
        document.querySelectorAll('[data-timeseries-family]').forEach(button => {
            const active = button.dataset.timeseriesFamily === family;
            button.classList.toggle('bg-blue-600', active);
            button.classList.toggle('text-white', active);
            button.classList.toggle('border-blue-600', active);
            button.classList.toggle('bg-white', !active);
            button.classList.toggle('text-slate-600', !active);
            button.classList.toggle('border-slate-200', !active);
        });
        if (isModis) {
            this.updateModisProductOptions();
        } else {
            this.configureHighresSourceFamily(family);
        }
    },

    /**
     * 统一操作栏主按钮：按当前产品族分发。
     * 光学/SAR → 开始分析；MODIS → 预览时序。
     * 确保"选什么就预览什么"。
     */
    runPrimaryAction() {
        if (this.activeTimeSeriesFamily === 'modis') {
            this.previewModis();
        } else {
            this.runAnalysis();
        }
    },

    /**
     * 统一操作栏副按钮：按当前产品族分发。
     * 光学/SAR → 下载影像；MODIS → 提交导出。
     */
    runSecondaryAction() {
        if (this.activeTimeSeriesFamily === 'modis') {
            this.exportModis();
        } else {
            this.downloadData('image');
        }
    },

    configureHighresSourceFamily(family) {
        const source = document.getElementById('data_source');
        if (!source) return;
        if (!this.highresSourceOptions) {
            this.highresSourceOptions = Array.from(source.options).map(option => ({
                value: option.value,
                text: option.text,
            }));
        }
        const isSar = family === 'sar';
        const options = this.highresSourceOptions.filter(option =>
            isSar ? option.value === 'Sentinel-1' : option.value !== 'Sentinel-1'
        );
        source.innerHTML = options.map(option =>
            '<option value="' + option.value + '">' + option.text + '</option>'
        ).join('');
        source.value = isSar ? 'Sentinel-1' : 'Landsat原始数据';
        const label = document.getElementById('timeseries-source-label');
        if (label) label.textContent = isSar ? 'SAR 数据源' : '中分辨率光学数据源';
        this.onDataSourceChange();
    },

    getModisProduct() {
        return this.modisProducts?.get(document.getElementById('modis_product')?.value);
    },

    updateModisProductOptions() {
        const product = this.getModisProduct();
        if (!product) return;
        const bands = document.getElementById('modis_bands');
        const aggregation = document.getElementById('modis_composite_method');
        const variants = product.variants || {};
        const startYear = document.getElementById('modis_start_year');
        const endYear = document.getElementById('modis_end_year');
        document.getElementById('modis_product_info').textContent =
            product.id + ' · ' + product.scale + ' m · 原始时相 ' + product.native_period
            + ' · 可用年份 ' + product.year_min + '-' + product.year_max;
        [startYear, endYear].forEach(input => {
            input.min = product.year_min;
            input.max = product.year_max;
            const value = Number(input.value);
            if (!Number.isInteger(value) || value < product.year_min || value > product.year_max) {
                input.value = Math.min(Math.max(2023, product.year_min), product.year_max);
            }
        });
        bands.innerHTML = product.bands.map(band =>
            '<label class="inline-flex items-center gap-1 text-xs text-gray-700 mr-3 mb-2">'
            + '<input type="checkbox" class="modis-band-cb rounded text-blue-500" value="' + band + '"'
            + (product.default_bands.includes(band) ? ' checked' : '') + '> ' + band + '</label>'
        ).join('');
        const currentAggregation = aggregation.value;
        aggregation.innerHTML = product.aggregation.map(method =>
            '<option value="' + method + '">' + this.modisAggregationName(method) + '</option>'
        ).join('');
        aggregation.value = product.aggregation.includes(currentAggregation)
            ? currentAggregation
            : product.aggregation[0];

        const qualityOptions = product.qa_options || [];
        const qualityGroup = document.getElementById('modis_quality_control_group');
        const qualityContainer = document.getElementById('modis_quality_options');
        const qualityHint = document.getElementById('modis_quality_hint');
        qualityGroup.classList.remove('hidden');        if (qualityOptions.length) {
            qualityContainer.innerHTML = qualityOptions.map(option =>
                '<label class="inline-flex items-center gap-1 mr-3 mb-1.5">'
                + '<input type="checkbox" class="modis-qa-cb rounded text-blue-500" value="' + option.value + '"'
                + (product.default_qa_values.includes(option.value) ? ' checked' : '') + '> ' + option.label + '</label>'
            ).join('');
            qualityHint.textContent = '勾选要保留的质量等级；取消全部勾选时不应用质量掩膜。';
        } else {
            qualityContainer.innerHTML = '<span class="text-gray-500">该产品不提供可筛选的质量等级。</span>';
            qualityHint.textContent = '此产品将使用其原始观测值参与合成。';
        }

        const variantRow = document.getElementById('modis_variant_row');
        variantRow.classList.toggle('hidden', Object.keys(variants).length === 0);
        document.getElementById('modis_variant').innerHTML = Object.entries(variants).map(([key, item]) =>
            '<option value="' + key + '">' + item.name + '</option>'
        ).join('');
        document.querySelectorAll('[data-modis-product]').forEach(button => {
            const active = button.dataset.modisProduct === product.key;
            button.classList.toggle('border-blue-500', active);
            button.classList.toggle('bg-blue-50', active);
        });
        this.updateModisYearStepVisibility();
        // 按当前产品刷新「加载图层」选项（反射率产品显示真彩色，其余按波段生成）
        this.refreshModisExtraOptions();
    },

    /**
     * 按当前 MODIS 产品刷新 #ts-extra-options 里的 MODIS 选项：
     * - 反射率产品（reflectance_nbar / reflectance_surface）：显示「加载真彩色」
     * - 其余产品（vegetation / lst / et_pet / gpp）：无真彩色，提示按所选波段生成
     */
    refreshModisExtraOptions() {
        const truecolorCb = document.getElementById('load_modis_truecolor');
        const hint = document.getElementById('extra-option-modis-hint');
        if (!truecolorCb || !hint) return;
        const product = this.getModisProduct();
        const isReflectance = !!(product && ['reflectance_nbar', 'reflectance_surface'].includes(product.key));
        const label = truecolorCb.closest('label');
        if (label) label.classList.toggle('hidden', !isReflectance);
        hint.textContent = isReflectance
            ? '按 Red / Green / Blue 合成真彩色'
            : (product ? '按上方勾选的波段生成图层（' + product.name + ' 无真彩色）' : '');
    },

    getModisTimeMode() {
        const radio = document.querySelector('input[name="modis_time_mode"]:checked');
        return radio ? radio.value : 'year_month';
    },

    updateModisTimeMode() {
        const dateMode = this.getModisTimeMode() === 'date_range';
        const granularity = document.getElementById('modis_time_granularity');
        document.getElementById('modis-year-month-mode').classList.toggle('hidden', dateMode);
        document.getElementById('modis-date-range-mode').classList.toggle('hidden', !dateMode);
        granularity.disabled = dateMode;
        if (dateMode) granularity.value = '多年合成';
        document.getElementById('modis-continuous-label').classList.toggle('hidden', dateMode);
        this.updateModisYearStepVisibility();
    },

    updateModisYearStepVisibility() {
        const shouldShow = this.getModisTimeMode() === 'year_month'
            && document.getElementById('modis_time_granularity').value === '按年度';
        document.getElementById('modis-year-step-container').classList.toggle('hidden', !shouldShow);
    },

    modisAggregationName(method) {
        return ({ median: '中值合成', mean: '均值合成', max: '最大值合成', min: '最小值合成', sum: '累计合成' })[method] || method;
    },

    getModisParams() {
        const timeMode = this.getModisTimeMode();
        const selectedBands = Array.from(document.querySelectorAll('.modis-band-cb:checked')).map(item => item.value);
        // 「加载真彩色」：反射率产品勾选时确保 selected_bands 含 Red/Green/Blue，
        // 后端 visualization() 会据此走 RGB 真彩色合成分支。
        const product = this.getModisProduct();
        const trueColor = document.getElementById('load_modis_truecolor')?.checked;
        if (product && trueColor && ['reflectance_nbar', 'reflectance_surface'].includes(product.key)) {
            for (const band of ['Red', 'Green', 'Blue']) {
                if (!selectedBands.includes(band)) selectedBands.push(band);
            }
        }
        const qaValues = Array.from(document.querySelectorAll('.modis-qa-cb:checked')).map(item => Number(item.value));
        const params = {
            ...this.getCommonROIParams(),
            product: document.getElementById('modis_product').value,
            variant: document.getElementById('modis_variant').value,
            year_step: Number(document.getElementById('modis_year_step').value) || 1,
            time_mode: timeMode,
            time_granularity: document.getElementById('modis_time_granularity').value,
            composite_method: document.getElementById('modis_composite_method').value,
            qa_values: qaValues,
            selected_bands: selectedBands,
            split_tiles: document.getElementById('modis_split_tiles').checked,
            tile_rows: Number(document.getElementById('modis_tile_rows').value) || 2,
            tile_cols: Number(document.getElementById('modis_tile_cols').value) || 2,
            merge_bands: document.getElementById('modis_merge_bands').checked,
            custom_download_path: document.getElementById('path-base').value.trim() || null,
        };

        if (timeMode === 'date_range') {
            params.start_date = document.getElementById('modis_start_date').value;
            params.end_date = document.getElementById('modis_end_date').value;
            params.is_continuous = false;
            params.year_step = 1;
            const startDate = new Date(params.start_date);
            const endDate = new Date(params.end_date);
            params.start_year = startDate.getUTCFullYear();
            params.end_year = endDate.getUTCFullYear();
            params.start_month = startDate.getUTCMonth() + 1;
            params.end_month = endDate.getUTCMonth() + 1;
        } else {
            params.start_date = null;
            params.end_date = null;
            params.start_year = Number(document.getElementById('modis_start_year').value);
            params.end_year = Number(document.getElementById('modis_end_year').value);
            params.start_month = Number(document.getElementById('modis_start_month').value);
            params.end_month = Number(document.getElementById('modis_end_month').value);
            params.is_continuous = document.getElementById('modis_is_continuous').checked;
        }
        return params;
    },

    applyModisParams(params) {
        if (!params) return;
        this.selectTimeSeriesFamily('modis');
        if (params.product) {
            this.setControlValue('modis_product', params.product);
            this.updateModisProductOptions();
        }
        this.setControlValue('modis_variant', params.variant);
        this.setControlValue('modis_year_step', params.year_step);
        this.setRadioValue('modis_time_mode', params.time_mode);
        this.updateModisTimeMode();
        this.setControlValue('modis_time_granularity', params.time_granularity);
        this.setControlValue('modis_composite_method', params.composite_method);
        this.setCheckboxGroup('.modis-band-cb', params.selected_bands);
        const qaValues = (params.qa_values || []).map(String);
        this.setCheckboxGroup('.modis-qa-cb', qaValues);
        this.setControlValue('modis_split_tiles', params.split_tiles);
        this.setControlValue('modis_tile_rows', params.tile_rows);
        this.setControlValue('modis_tile_cols', params.tile_cols);
        this.setControlValue('modis_merge_bands', params.merge_bands);
        this.setControlValue('modis_start_year', params.start_year);
        this.setControlValue('modis_end_year', params.end_year);
        this.setControlValue('modis_start_month', params.start_month);
        this.setControlValue('modis_end_month', params.end_month);
        this.setControlValue('modis_start_date', params.start_date);
        this.setControlValue('modis_end_date', params.end_date);
        this.setControlValue('modis_is_continuous', params.is_continuous);
        this.updateModisYearStepVisibility();
    },

    validateModisParams(params) {
        if (!params.selected_bands.length) return { valid: false, message: '请至少选择一个 MODIS 波段' };
        if (params.time_mode === 'date_range') {
            if (!params.start_date || !params.end_date || params.start_date > params.end_date) return { valid: false, message: '请填写有效的 MODIS 起止日期' };
        } else if (!params.start_year || !params.end_year || params.start_year > params.end_year) {
            return { valid: false, message: '请填写有效的 MODIS 起止年份' };
        }
        return params.split_tiles ? this.validateTiling('modis_tile_rows', 'modis_tile_cols') : { valid: true, message: '' };
    },

    async loadRemainingModisLayers(initialData, analysisToken, taskKey) {
        return this.loadRemainingLayers(initialData, analysisToken, taskKey, {
            keyName: 'preview_key',
            fetcher: (payload) => apiService.previewModisLayers(payload),
        });
    },

    renderModisImageList(labels) {
        const section = document.getElementById('modis-image-list-section');
        const list = document.getElementById('modis-image-list');
        const count = document.getElementById('modis-image-count');
        if (!section || !list || !count) return;
        const items = Array.isArray(labels) ? labels : [];
        count.textContent = items.length;
        list.innerHTML = items.map((label, index) =>
            '<div class="p-2 border-b border-gray-100 flex justify-between items-center">'
            + '<span class="font-bold text-green-700">' + label + '</span>'
            + '<span class="text-[11px] text-gray-500">时相 ' + (index + 1) + '</span></div>'
        ).join('');
        section.classList.toggle('hidden', items.length === 0);
    },

    toggleModisImageList() {
        const list = document.getElementById('modis-image-list');
        const icon = document.getElementById('modis-list-toggle-icon');
        if (!list || !icon) return;
        list.classList.toggle('hidden');
        icon.classList.toggle('rotate-180', !list.classList.contains('hidden'));
    },

    async previewModis() {
        const taskKey = 'modis-preview';
        const analysisToken = this.beginAnalysisLoad();
        const params = this.getModisParams();
        const validation = this.validateModisParams(params);
        if (!validation.valid) return this.showStatus(validation.message, 'error', { key: taskKey, title: 'MODIS 预览' });
        this.showStatus('正在生成 MODIS 时序预览...', 'loading', { key: taskKey, title: 'MODIS 预览', progress: 30 });
        try {
            const response = await apiService.previewModis(params);
            if (!this.isCurrentAnalysisLoad(analysisToken)) return;
            mapManager.updateLayers(response.layers || []);
            this.renderModisImageList(response.labels || []);

            if (response.preview_key && response.has_more_layers) {
                const remaining = Math.max((response.total_layers || 0) - (response.next_offset || 0), 0);
                const progress = response.total_layers > 0
                    ? Math.min(90, Math.max(30, Math.round(((response.next_offset || 0) / response.total_layers) * 100)))
                    : 60;
                this.updateProgressBar(progress, taskKey);
                this.showStatus(`首批图层已加载，后台继续补充剩余 ${remaining} 个图层...`, 'loading', { key: taskKey, title: 'MODIS 预览' });
                await this.loadRemainingModisLayers(response, analysisToken, taskKey);
                if (!this.isCurrentAnalysisLoad(analysisToken)) return;
            }

            this.updateProgressBar(100, taskKey);
            this.showStatus('MODIS 时序预览完成，共 ' + (response.count || 0) + ' 个时相', 'success', { key: taskKey, title: 'MODIS 预览' });
            this.lastModisPreviewCount = response.count || (response.labels || []).length || 0;
        } catch (error) {
            if (!this.isCurrentAnalysisLoad(analysisToken)) return;
            this.updateProgressBar(100, taskKey);
            this.showStatus('MODIS 预览失败: ' + error.message, 'error', { key: taskKey, title: 'MODIS 预览' });
        }
    },
    async exportModis() {
        const taskKey = this.createTaskKey('modis-export');
        const params = this.getModisParams();
        const validation = this.validateModisParams(params);
        if (!validation.valid) return this.showStatus(validation.message, 'error', { key: taskKey, title: 'MODIS 导出' });
        if (!this.confirmLargeDownload({
            imageCount: this.lastModisPreviewCount,
            bandCount: (params.selected_bands || []).length,
            splitTiles: params.split_tiles,
            tileRows: params.tile_rows,
            tileCols: params.tile_cols,
        })) {
            return this.showStatus('已取消导出', 'error', { key: taskKey, title: 'MODIS 导出' });
        }
        this.showStatus('正在提交 MODIS 导出任务...', 'loading', { key: taskKey, title: 'MODIS 导出', progress: 8 });
        this.simulateProgress(taskKey);
        try {
            const response = await apiService.exportModis(params);
            const task = await this.waitForDownloadTask(response.task_id, taskKey, 'MODIS 导出');
            if (this.isDetachedTask(task)) return;
            this.updateProgressBar(100, taskKey);
            this.showStatus(task.message || 'MODIS 导出完成', this.getTaskCompletionType(task), { key: taskKey, title: 'MODIS 导出' });
        } catch (error) {
            this.updateProgressBar(100, taskKey);
            this.showStatus('MODIS 导出失败: ' + error.message, 'error', { key: taskKey, title: 'MODIS 导出' });
        }
    },
};

Object.assign(UIController.prototype, ModisUI);


