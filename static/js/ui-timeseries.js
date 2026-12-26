/** 由 UIController 拆分出的业务模块。 */
const TimeSeriesUI = {
    onDataSourceChange() {
        this.toggleBapOptions();
        // 更新波段选项
        this.updateBandOptions();
        this.updateIndexOptions();
        this.updateInspectorBandOptions();

        // 更新 Landsat 卫星选择框显示状态
        this.updateLandsatMissionsVisibility();

        // 更新云量筛选选项显示状态
        this.updateCloudOptionsVisibility();

        // 更新「加载图层」附加选项（Sentinel-1 换成 VV/VH，其余保持真彩色）
        this.renderExtraOptions();
    },

    /**
     * 判断当前时序数据源是否为 Sentinel-1 (SAR)
     */
    isSentinel1Source() {
        return document.getElementById('data_source')?.value === 'Sentinel-1';
    },

    /**
     * 切换「加载图层」附加选项行（#ts-extra-options）的显示。
     *
     * 光学/HLS 数据源：加载真彩色；
     * Sentinel-1 (SAR) 数据源：加载 VV + 加载 VH（SAR 没有真彩色）；
     * MODIS 产品族：反射率产品 → 加载真彩色，其余产品 → 按所选波段生成图层
     * （由 ui-modis 的 refreshModisExtraOptions 按当前产品刷新）。
     *
     * 复选框始终存在于 DOM（#load_rgb / #load_vv / #load_vh / #load_modis_truecolor），
     * 只切换显隐 —— 勾选状态天然保留，来回切换数据源不会丢失。
     */
    renderExtraOptions() {
        const rgbWrap = document.getElementById('extra-option-rgb');
        const sarWrap = document.getElementById('extra-option-sar');
        const modisWrap = document.getElementById('extra-option-modis');
        const listWrap = document.getElementById('extra-option-list');
        if (!rgbWrap || !sarWrap) return;

        // MODIS 产品族：显示 MODIS 专属选项（真彩色仅反射率产品可选）
        const isModis = this.activeTimeSeriesFamily === 'modis';
        if (isModis) {
            rgbWrap.classList.add('hidden');
            sarWrap.classList.add('hidden');
            if (modisWrap) modisWrap.classList.remove('hidden');
            if (listWrap) listWrap.classList.add('hidden');
            // 按当前 MODIS 产品刷新真彩色选项显隐与提示
            this.refreshModisExtraOptions?.();
            return;
        }
        if (modisWrap) modisWrap.classList.add('hidden');
        if (listWrap) listWrap.classList.remove('hidden');

        const isSar = this.isSentinel1Source();
        rgbWrap.classList.toggle('hidden', isSar);
        sarWrap.classList.toggle('hidden', !isSar);
    },

    /**
     * 收集附加选项参数（按数据源区分 load_rgb / load_vv+load_vh）
     * @returns {{list_images: boolean, load_rgb?: boolean, load_vv?: boolean, load_vh?: boolean}}
     */
    collectExtraOptions() {
        const list_images = document.getElementById('list_source_images')?.checked || false;
        if (this.isSentinel1Source()) {
            return {
                list_images,
                load_vv: document.getElementById('load_vv')?.checked || false,
                load_vh: document.getElementById('load_vh')?.checked || false,
            };
        }
        return {
            list_images,
            load_rgb: document.getElementById('load_rgb')?.checked ?? true,
        };
    },

    /**
     * 切换时间模式（年/月 vs 精细日期）
     */
    toggleTimeMode() {
        const timeMode = document.querySelector('input[name="time_mode"]:checked').value;
        const yearMonthMode = document.getElementById('year-month-mode');
        const dateRangeMode = document.getElementById('date-range-mode');
        const granularitySelect = document.getElementById('time_granularity');
        const continuousLabel = document.getElementById('continuous-label');

        if (timeMode === 'date_range') {
            // 精细日期模式
            yearMonthMode.classList.add('hidden');
            dateRangeMode.classList.remove('hidden');
            // 精细日期模式下，粒度固定为"多年合成"（实际是日期范围合成）
            granularitySelect.value = '多年合成';
            granularitySelect.disabled = true;
            // 隐藏连续时间序列选项（精细日期模式不需要）
            if (continuousLabel) continuousLabel.classList.add('hidden');
        } else {
            // 年/月模式
            yearMonthMode.classList.remove('hidden');
            dateRangeMode.classList.add('hidden');
            granularitySelect.disabled = false;
            if (continuousLabel) continuousLabel.classList.remove('hidden');
        }
        this.updateYearStepVisibility();
    },

    /**
         * 根据粒度和时间模式控制年份间隔输入框
     */
    updateYearStepVisibility() {
        const timeMode = this.getTimeMode();
        const granularity = document.getElementById('time_granularity').value;
        const yearStepContainer = document.getElementById('year-step-container');

        if (!yearStepContainer) {
            return;
        }

        const shouldShow = timeMode === 'year_month' && granularity === '按年度';
        yearStepContainer.classList.toggle('hidden', !shouldShow);
    },

    /**
     * 获取当前时间模式
     */
    getTimeMode() {
        const radio = document.querySelector('input[name="time_mode"]:checked');
        return radio ? radio.value : 'year_month';
    },

    /**
     * 更新云量筛选选项的显示/隐藏
     */
    updateCloudOptionsVisibility() {
        const ds = document.getElementById('data_source').value;
        const landsatQA = document.getElementById('landsat-qa-container');
        const sentinel2CS = document.getElementById('sentinel2-cs-container');
        const hlsFmask = document.getElementById('hls-fmask-container');
        const cloudSection = document.getElementById('cloud-filter-section');

        // Landsat年度合成是预处理好的数据，不需要云量筛选
        if (ds === 'LandsatComposite') {
            if (cloudSection) cloudSection.classList.add('hidden');
            return;
        }

        if (cloudSection) cloudSection.classList.remove('hidden');

        if (ds === 'Landsat原始数据') {
            landsatQA.classList.remove('hidden');
            sentinel2CS.classList.add('hidden');
            if (hlsFmask) hlsFmask.classList.add('hidden');
        } else if (ds === 'Sentinel-2') {
            landsatQA.classList.add('hidden');
            sentinel2CS.classList.remove('hidden');
            if (hlsFmask) hlsFmask.classList.add('hidden');
        } else if (this.isHlsDataSource(ds)) {
            landsatQA.classList.add('hidden');
            sentinel2CS.classList.add('hidden');
            if (hlsFmask) hlsFmask.classList.remove('hidden');
        } else if (ds === 'Sentinel-1') {
            if (cloudSection) cloudSection.classList.add('hidden');
            landsatQA.classList.add('hidden');
            sentinel2CS.classList.add('hidden');
            if (hlsFmask) hlsFmask.classList.add('hidden');
            return;
        } else {
            landsatQA.classList.add('hidden');
            sentinel2CS.classList.add('hidden');
            if (hlsFmask) hlsFmask.classList.add('hidden');
        }
    },

    /**
     * 更新 Landsat/Sentinel-2 卫星选择框的显示/隐藏
     */
    updateLandsatMissionsVisibility() {
        const ds = document.getElementById('data_source').value;
        const landsatContainer = document.getElementById('landsat-missions-container');
        const sentinel2Container = document.getElementById('sentinel2-missions-container');
        const sentinel1Container = document.getElementById('sentinel1-options-container');

        if (landsatContainer) {
            landsatContainer.classList.toggle('hidden', ds !== 'Landsat原始数据');
        }
        if (sentinel2Container) {
            sentinel2Container.classList.toggle('hidden', ds !== 'Sentinel-2');
        }
        if (sentinel1Container) {
            sentinel1Container.classList.toggle('hidden', ds !== 'Sentinel-1');
        }
    },

    /**
     * 获取选中的 Landsat 卫星列表
     */
    getSelectedLandsatMissions() {
        const checkboxes = document.querySelectorAll('.landsat-mission-cb:checked');
        return Array.from(checkboxes).map(cb => cb.value);
    },

    getBandDescription(band) {
        const descriptions = {
            Blue: 'B2 | 蓝色',
            Green: 'B3 | 绿色',
            Red: 'B4 | 红色',
            RedEdge1: 'B5 | 红边 1',
            RedEdge2: 'B6 | 红边 2',
            RedEdge3: 'B7 | 红边 3',
            NIR: 'B8 或 Landsat NIR | 近红外宽波段',
            NIR2: 'B8A | 近红外窄波段',
            WaterVapor: 'B9 | 水汽',
            SWIR1: 'B11 | 短波红外 1',
            SWIR2: 'B12 | 短波红外 2',
            TIR: 'Landsat 热红外',
            VV: 'SAR VV 极化后向散射 (dB)',
            VH: 'SAR VH 极化后向散射 (dB)'
        };
        return descriptions[band] || band;
    },

    renderBandDescriptionPanel(containerId, bands) {
        const panel = document.getElementById(containerId);
        if (!panel) return;

        if (!bands || bands.length === 0) {
            panel.classList.add('hidden');
            panel.innerHTML = '';
            return;
        }

        panel.classList.remove('hidden');
        panel.innerHTML = bands.map(band =>
            `<div class="text-[11px] leading-5 text-gray-500"><span class="font-medium text-gray-700">${band}</span>: ${this.getBandDescription(band)}</div>`
        ).join('');
    },

    isHlsDataSource(dataSource) {
        return ['HLSL30', 'HLSS30', 'HLS融合'].includes(dataSource);
    },

    /**
     * 更新波段选项
     */
    updateBandOptions() {
        const ds = document.getElementById('data_source').value;
        const container = document.getElementById('band-container');
        container.innerHTML = '';

        const bandConfig = {
            'Sentinel-2': ['Blue', 'Green', 'Red', 'RedEdge1', 'RedEdge2', 'RedEdge3', 'NIR', 'NIR2', 'WaterVapor', 'SWIR1', 'SWIR2'],
            'Landsat原始数据': ['Blue', 'Green', 'Red', 'NIR', 'SWIR1', 'SWIR2', 'TIR'],
            'HLSS30': ['Blue', 'Green', 'Red', 'RedEdge1', 'RedEdge2', 'RedEdge3', 'NIR', 'NIR2', 'SWIR1', 'SWIR2'],
            'Sentinel-1': ['VV', 'VH'],
            'default': ['Blue', 'Green', 'Red', 'NIR', 'SWIR1', 'SWIR2']
        };

        const bands = bandConfig[ds] || bandConfig['default'];

        this.renderBandCheckboxes(container, bands, {
            checkboxClass: 'band-cb rounded text-blue-500',
            labelClass: 'flex items-center gap-1 cursor-pointer hover:bg-gray-50 p-1 rounded',
            isChecked: band => ['Blue', 'Green', 'Red', 'VV', 'VH'].includes(band),
        });
        this.renderBandDescriptionPanel('band-help', bands);
    },

    /**
     * 渲染一组波段复选框。
     * 时序与单景两处此前是两段近乎逐字相同的实现，只有 class 和默认勾选规则不同。
     * 改用 DOM API 而不是 innerHTML 模板，顺手消除属性注入的可能。
     */
    renderBandCheckboxes(container, bands, { checkboxClass, labelClass, isChecked }) {
        if (!container) return;
        container.innerHTML = '';
        bands.forEach(band => {
            const label = document.createElement('label');
            label.className = labelClass;
            const checkbox = document.createElement('input');
            checkbox.type = 'checkbox';
            checkbox.value = band;
            checkbox.className = checkboxClass;
            checkbox.checked = Boolean(isChecked(band));
            const span = document.createElement('span');
            span.title = this.getBandDescription(band) || '';
            span.textContent = band;
            label.appendChild(checkbox);
            label.appendChild(span);
            container.appendChild(label);
        });
    },

    /**
     * 根据数据源更新指数选项的可用性
     */
    updateIndexOptions() {
        const ds = document.getElementById('data_source').value;
        const rules = {
            LST: {
                enabled: ds === 'Landsat原始数据',
                message: 'LST 仅适用于包含 TIR 波段的 Landsat 原始数据'
            },
            LST_RTE: {
                enabled: ds === 'Landsat原始数据',
                message: 'LST_RTE 需要 TIR 与大气校正辅助波段，仅适用于 Landsat 原始数据'
            },
            WET: {
                enabled: !['HLSL30', 'HLSS30', 'HLS融合', 'Sentinel-1'].includes(ds),
                message: 'WET 当前不支持该数据源'
            },
            NDVI: { enabled: ds !== 'Sentinel-1', message: 'NDVI 不适用于 SAR 数据' },
            NDWI: { enabled: ds !== 'Sentinel-1', message: 'NDWI 不适用于 SAR 数据' },
            MNDWI: { enabled: ds !== 'Sentinel-1', message: 'MNDWI 不适用于 SAR 数据' },
            NDBI: { enabled: ds !== 'Sentinel-1', message: 'NDBI 不适用于 SAR 数据' },
            NDBSI: { enabled: ds !== 'Sentinel-1', message: 'NDBSI 不适用于 SAR 数据' },
            NDSLI: { enabled: ds !== 'Sentinel-1', message: 'NDSLI 不适用于 SAR 数据' },
            FVC: { enabled: ds !== 'Sentinel-1', message: 'FVC 不适用于 SAR 数据' },
            RVI: { enabled: ds !== 'Sentinel-1', message: 'RVI 不适用于 SAR 数据' },
            DVI: { enabled: ds !== 'Sentinel-1', message: 'DVI 不适用于 SAR 数据' },
            VV_VH_Ratio: { enabled: ds === 'Sentinel-1', message: 'VV_VH_Ratio 仅适用于 Sentinel-1 SAR 数据' },
            SDWI: { enabled: ds === 'Sentinel-1', message: 'SDWI 仅适用于 Sentinel-1 SAR 数据' },
            NRPB: { enabled: ds === 'Sentinel-1', message: 'NRPB 仅适用于 Sentinel-1 SAR 数据' }
        };

        Object.entries(rules).forEach(([indexName, rule]) => {
            const checkbox = document.querySelector(`.idx-cb[value="${indexName}"]`);
            if (!checkbox) return;

            checkbox.disabled = !rule.enabled;
            if (!rule.enabled) {
                checkbox.checked = false;
            }

            const label = checkbox.closest('label');
            if (label) {
                label.classList.toggle('opacity-50', !rule.enabled);
                label.classList.toggle('cursor-not-allowed', !rule.enabled);
                label.title = rule.enabled ? '' : rule.message;
            }
        });
    },

    updateInspectorBandOptions() {
        const ds = document.getElementById('data_source')?.value;
        const select = document.getElementById('inspector-ts-band');
        if (!select || !ds) return;

        const rules = {
            WET: !['HLSL30', 'HLSS30', 'HLS融合'].includes(ds),
            LST: ds === 'Landsat原始数据',
            LST_RTE: ds === 'Landsat原始数据'
        };

        Array.from(select.options).forEach(option => {
            if (!(option.value in rules)) return;
            option.disabled = !rules[option.value];
        });

        if (select.options[select.selectedIndex]?.disabled) {
            select.value = 'NDVI';
        }
    },

    updateSingleSceneBandOptions() {
        const selectedSatellites = Array.from(document.querySelectorAll('.single-sat-cb:checked'))
            .map(cb => cb.value);
        const container = document.getElementById('single-band-selector');
        if (!container) return;

        const previousSelection = new Set(
            Array.from(container.querySelectorAll('.single-band-cb:checked')).map(cb => cb.value)
        );
        const baseBands = ['Blue', 'Green', 'Red', 'NIR', 'SWIR1', 'SWIR2'];
        const landsatExtra = ['TIR'];
        const sentinelExtra = ['RedEdge1', 'RedEdge2', 'RedEdge3', 'NIR2', 'WaterVapor'];
        const hlssExtra = ['RedEdge1', 'RedEdge2', 'RedEdge3', 'NIR2'];

        const hasLandsat = selectedSatellites.some(value => value.includes('Landsat'));
        const hasSentinel = selectedSatellites.some(value => value.includes('Sentinel-2'));
        const hasHlss = selectedSatellites.includes('HLSS30');
        const hasSar = selectedSatellites.includes('Sentinel-1');
        const hasOptical = selectedSatellites.some(value => value !== 'Sentinel-1');

        const bandList = hasOptical || !hasSar ? [...baseBands] : [];
        if (hasSar) bandList.push('VV', 'VH');
        if (hasLandsat) bandList.push(...landsatExtra);
        if (hasSentinel) bandList.push(...sentinelExtra);
        if (hasHlss) {
            hlssExtra.forEach(band => {
                if (!bandList.includes(band)) bandList.push(band);
            });
        }

        const hasPreviousBand = bandList.some(band => previousSelection.has(band));
        this.renderBandCheckboxes(container, bandList, {
            checkboxClass: 'single-band-cb rounded text-teal-600',
            labelClass: 'flex gap-1 items-center',
            isChecked: band => previousSelection.has(band) || (
                !hasPreviousBand && ['Blue', 'Green', 'Red', 'NIR', 'VV', 'VH'].includes(band)
            ),
        });
        this.renderBandDescriptionPanel('single-band-help', bandList);
    },

    /**
     * 获取分析参数
     */
    toggleBapOptions() {
        const method = document.getElementById('composite_method');
        const supported = ['Landsat原始数据', 'Sentinel-2'].includes(document.getElementById('data_source').value);
        method.querySelector('option[value="BAP"]').disabled = !supported;
        if (!supported && method.value === 'BAP') method.value = 'Median';
        document.getElementById('bap-options').classList.toggle('hidden', method.value !== 'BAP');
    },
    getAnalysisParams() {
        const dataSource = document.getElementById('data_source').value;
        const timeMode = this.getTimeMode();

        const params = {
            ...this.getCommonROIParams(),
            data_source: dataSource,
            composite_method: document.getElementById('composite_method').value,
            time_granularity: document.getElementById('time_granularity').value,
            year_step: parseInt(document.getElementById('year_step')?.value || '1', 10),
            split_tiles: document.getElementById('split_tiles').checked,
            tile_rows: document.getElementById('tile_rows').value,
            tile_cols: document.getElementById('tile_cols').value,
            indices: Array.from(document.querySelectorAll('.idx-cb:checked')).map(cb => cb.value),
            selected_bands: Array.from(document.querySelectorAll('.band-cb:checked')).map(cb => cb.value),
            merge_bands: document.getElementById('merge_bands')?.checked !== false,  // 默认 true
            // 落盘格式：反射率与指数分开选，后端会按环境能力降级（见 utils/raster_io.py）
            reflectance_dtype: document.getElementById('reflectance_dtype')?.value || 'int16',
            index_dtype: document.getElementById('index_dtype')?.value || 'float32',
            // 云量筛选参数
            max_cloud: parseInt(document.getElementById('ts_max_cloud').value),
            // 时间模式
            time_mode: timeMode
        };

        if (params.composite_method === 'BAP') {
            params.bap = {
                target_date: document.getElementById('bap_target_date').value.trim(),
                date_weight: Number(document.getElementById('bap_date_weight').value),
                cloud_weight: Number(document.getElementById('bap_cloud_weight').value),
                atmosphere_weight: Number(document.getElementById('bap_atmosphere_weight').value),
                sensor_weight: Number(document.getElementById('bap_sensor_weight').value),
                cloud_distance_m: Number(document.getElementById('bap_cloud_distance_m').value),
                outputs: Array.from(document.querySelectorAll('.bap-output:checked')).map(cb => cb.value)
            };
        }
        // 根据时间模式设置时间参数
        if (timeMode === 'date_range') {
            // 精细日期模式：使用具体日期
            params.start_date = document.getElementById('ts_start_date').value;
            params.end_date = document.getElementById('ts_end_date').value;
            params.is_continuous = false;
            params.year_step = 1;
            // 从日期中提取年月（用于兼容后端）
            const startDate = new Date(params.start_date);
            const endDate = new Date(params.end_date);
            params.start_year = startDate.getUTCFullYear();
            params.end_year = endDate.getUTCFullYear();
            params.start_month = startDate.getUTCMonth() + 1;
            params.end_month = endDate.getUTCMonth() + 1;
        } else {
            // 年/月模式：使用年份和月份
            params.start_year = document.getElementById('start_year').value;
            params.end_year = document.getElementById('end_year').value;
            params.start_month = document.getElementById('start_month').value;
            params.end_month = document.getElementById('end_month').value;
            params.is_continuous = document.getElementById('is_continuous').checked;
        }

        // 如果是 Landsat 数据源，添加卫星选择和QA掩膜参数
        if (dataSource === 'Landsat原始数据') {
            params.landsat_missions = this.getSelectedLandsatMissions();
            params.qa_cloud = document.getElementById('qa_cloud').checked;
            params.qa_cloud_shadow = document.getElementById('qa_cloud_shadow').checked;
            params.qa_cirrus = document.getElementById('qa_cirrus').checked;
            params.qa_dilated_cloud = document.getElementById('qa_dilated_cloud').checked;
            params.qa_snow = document.getElementById('qa_snow').checked;
        }

        // 如果是 Sentinel-2 数据源，添加云阈值参数
        if (dataSource === 'Sentinel-2') {
            params.s2_cloud_threshold = parseInt(document.getElementById('s2_cloud_threshold').value) / 100;
        }

        if (this.isHlsDataSource(dataSource)) {
            params.hls_cloud = document.getElementById('hls_cloud').checked;
            params.hls_adjacent = document.getElementById('hls_adjacent').checked;
            params.hls_cloud_shadow = document.getElementById('hls_cloud_shadow').checked;
            params.hls_snow = document.getElementById('hls_snow').checked;
            params.hls_water = document.getElementById('hls_water').checked;
        }

        // Sentinel-1 SAR 参数
        if (dataSource === 'Sentinel-1') {
            params.s1_instrument_mode = document.getElementById('s1_instrument_mode').value;
            params.s1_orbit_pass = document.getElementById('s1_orbit_pass').value || null;
            params.s1_polarization = document.getElementById('s1_polarization').value;
            params.s1_speckle_radius = parseInt(document.getElementById('s1_speckle_radius').value) || 30;
        }

        return params;
    },

    /**
     * 校验分析参数（前端快速拦截，减少无效请求）
     * @returns {{valid: boolean, message: string}}
     */
    validateAnalysisParams(params) {
        // 年/月模式校验
        if (params.time_mode !== 'date_range') {
            const startYear = parseInt(params.start_year, 10);
            const endYear = parseInt(params.end_year, 10);
            const startMonth = parseInt(params.start_month, 10);
            const endMonth = parseInt(params.end_month, 10);

            if (isNaN(startYear) || isNaN(endYear)) {
                return { valid: false, message: '请输入有效的年份' };
            }
            if (startYear > endYear) {
                return { valid: false, message: '起始年份不能大于结束年份' };
            }
            if (isNaN(startMonth) || startMonth < 1 || startMonth > 12) {
                return { valid: false, message: '起始月份必须在 1-12 之间' };
            }
            if (isNaN(endMonth) || endMonth < 1 || endMonth > 12) {
                return { valid: false, message: '结束月份必须在 1-12 之间' };
            }
        } else {
            // 日期模式校验
            if (!params.start_date || !params.end_date) {
                return { valid: false, message: '请选择起止日期' };
            }
            if (params.start_date > params.end_date) {
                return { valid: false, message: '起始日期不能晚于结束日期' };
            }
        }

        // 云量校验
        if (params.max_cloud !== undefined) {
            const mc = parseInt(params.max_cloud, 10);
            if (isNaN(mc) || mc < 0 || mc > 100) {
                return { valid: false, message: '云量筛选范围为 0-100' };
            }
        }

        // ROI 校验：至少提供一种
        const hasROI = params.province || params.city || params.county
            || params.asset_id || params.local_shp;
        if (!hasROI) {
            return { valid: false, message: '请至少提供一种 ROI（省/市/县、资产ID 或本地 Shapefile）' };
        }

        return { valid: true, message: '' };
    },

    // ==================== 可复用的校验片段 ====================

    /**
     * 日期区间校验（YYYY-MM-DD 字符串比较对该格式有效）
     */
    validateDateRange(startId, endId, label = '日期') {
        const start = document.getElementById(startId)?.value;
        const end = document.getElementById(endId)?.value;
        if (!start || !end) {
            return { valid: false, message: `请填写完整的${label}区间` };
        }
        if (start > end) {
            return { valid: false, message: `${label}起始不能晚于结束` };
        }
        return { valid: true, message: '' };
    },

    /**
     * 分块行列校验（与后端 params_service.parse_tiling 的 1-10 范围一致）
     */
    validateTiling(rowsId, colsId) {
        for (const id of [rowsId, colsId]) {
            const el = document.getElementById(id);
            if (!el) continue;
            const value = parseInt(el.value, 10);
            if (isNaN(value) || value < 1 || value > 10) {
                return { valid: false, message: '分块行/列数必须在 1-10 之间' };
            }
        }
        return { valid: true, message: '' };
    },

    // ==================== Int16 定标系数提示 ====================

    // 后端返回的 {指数名: 系数}，在 IndexCalculator.init 里填充

    /**
     * 选了 Int16 输出时，把当前勾选的每个指数要乘多少直接写在界面上。
     *
     * 为什么非做不可：不同指数的系数不一样（NDVI ×10000、RVI ×1000、
     * LST ×100），是按各自量程算出来的。不显示的话用户拿到一个整数栅格
     * 根本不知道该除以几 —— 那这个选项就成了坑。
     * 系数与写进文件名、写进 GeoTIFF 元数据的完全同源。
     */
    updateScaleHint() {
        const hint = document.getElementById('index_scale_hint');
        if (!hint) return;
        const dtype = document.getElementById('index_dtype')?.value;
        if (dtype !== 'int16') {
            hint.classList.add('hidden');
            return;
        }
        const checked = Array.from(document.querySelectorAll('.idx-cb:checked'))
            .map(cb => cb.value);
        if (!checked.length) {
            hint.classList.add('hidden');
            return;
        }
        const parts = [];
        const unsupported = [];
        checked.forEach(name => {
            const scale = this.int16Scale?.[name];
            if (scale) {
                parts.push(`${name} ×${scale}`);
            } else {
                unsupported.push(name);
            }
        });
        let text = parts.length ? `读取时请除以：${parts.join('、')}` : '';
        if (unsupported.length) {
            text += `${text ? '；' : ''}${unsupported.join('、')} 量程无法安全定标，将按 Float32 输出`;
        }
        hint.textContent = `${text}（系数也会写进文件名，如 _x10000）`;
        hint.classList.remove('hidden');
    },

    // ==================== 分块选项显隐 ====================

    toggleTileOptions() {
        const on = document.getElementById('split_tiles')?.checked;
        document.getElementById('tile_options')?.classList.toggle('hidden', !on);
    },

    toggleSingleTileOptions() {
        const on = document.getElementById('single_split_tiles')?.checked;
        document.getElementById('single_tile_options')?.classList.toggle('hidden', !on);
    },

    toggleLcTileOptions() {
        // 此前 lc_tile_options 在全部 JS 中零引用 ——
        // 取消勾选"分块下载"后行/列输入框永不隐藏
        const on = document.getElementById('lc_split_tiles')?.checked;
        document.getElementById('lc_tile_options')?.classList.toggle('hidden', !on);
    },

    beginAnalysisLoad() {
        this.analysisLoadToken += 1;
        return this.analysisLoadToken;
    },

    isCurrentAnalysisLoad(token) {
        return token === this.analysisLoadToken;
    },

    async loadRemainingAnalysisLayers(initialData, analysisToken, taskKey) {
        return this.loadRemainingLayers(initialData, analysisToken, taskKey, {
            keyName: 'analysis_key',
            fetcher: (payload) => apiService.runAnalysisLayers(payload),
        });
    },

    async loadRemainingLayers(initialData, analysisToken, taskKey, options) {
        const keyName = options.keyName;
        const fetcher = options.fetcher;
        if (!initialData[keyName] || !initialData.has_more_layers) {
            return;
        }

        let offset = initialData.next_offset || 0;
        const totalLayers = initialData.total_layers || offset;

        while (offset < totalLayers && this.isCurrentAnalysisLoad(analysisToken)) {
            const batch = await fetcher({
                [keyName]: initialData[keyName],
                offset,
                limit: 6
            });

            if (!this.isCurrentAnalysisLoad(analysisToken)) {
                return;
            }
            if (!batch.success) {
                throw new Error(batch.message || '剩余图层加载失败');
            }
            if (batch.layers && batch.layers.length > 0) {
                mapManager.appendLayers(batch.layers);
            }

            const nextOffset = Number.isInteger(batch.next_offset) ? batch.next_offset : offset;
            if (batch.has_more_layers && nextOffset <= offset) {
                throw new Error('剩余图层分页未推进，已停止后台补充');
            }

            offset = nextOffset;
            const progress = totalLayers > 0
                ? Math.min(98, Math.max(35, Math.round((offset / totalLayers) * 100)))
                : 98;
            this.updateProgressBar(progress, taskKey);
            if (!batch.has_more_layers) {
                break;
            }
        }
    },

    async runAnalysis() {
        const taskKey = 'analysis';
        const analysisToken = this.beginAnalysisLoad();
        this.showStatus('正在执行云计算...', 'loading', { key: taskKey, title: '时序分析' });
        this.simulateProgress(taskKey);

        try {
            const params = this.getAnalysisParams();
            // 前端快速校验
            const validation = this.validateAnalysisParams(params);
            if (!validation.valid) {
                this.updateProgressBar(100, taskKey);
                this.showStatus(validation.message, 'error', { key: taskKey, title: '时序分析' });
                return;
            }
            const extra = this.collectExtraOptions();
            params.list_images = extra.list_images;
            if (extra.load_rgb !== undefined) params.load_rgb = extra.load_rgb;
            if (extra.load_vv !== undefined) params.load_vv = extra.load_vv;
            if (extra.load_vh !== undefined) params.load_vh = extra.load_vh;
            const hasLayer = extra.load_rgb !== undefined
                ? extra.load_rgb
                : (extra.load_vv || extra.load_vh);
            if ((!params.indices || params.indices.length === 0) && !hasLayer && !params.list_images) {
                this.updateProgressBar(100, taskKey);
                const layerLabel = this.isSentinel1Source() ? 'VV/VH 图层' : '真彩色图层';
                this.showStatus(`请至少选择一个指数、${layerLabel}或源影像列表`, 'error', { key: taskKey, title: '时序分析' });
                return;
            }
            const data = await apiService.runAnalysis(params);
            if (!this.isCurrentAnalysisLoad(analysisToken)) {
                return;
            }

            if (data.success) {
                this.lastAnalysisKey = data.analysis_key || null;
                this.lastAnalysisEstimate = {
                    image_count: data.image_count || (data.images || []).length || 0,
                    scale: data.scale,
                    available_bands: data.available_bands || [],
                };
                this.showZonalPanel(data.available_bands || []);
                mapManager.updateLayers(data.layers);
                if (data.images && data.images.length > 0) {
                    this.renderTimeSeriesImageList(data.images);
                } else {
                    this.currentTimeSeriesImages = [];
                    const section = document.getElementById('ts-image-list-section');
                    if (section) section.classList.add('hidden');
                }

                if (data.analysis_key && data.has_more_layers) {
                    const remaining = Math.max((data.total_layers || 0) - (data.next_offset || 0), 0);
                    const initialProgress = (data.total_layers || 0) > 0
                        ? Math.min(90, Math.max(30, Math.round(((data.next_offset || 0) / data.total_layers) * 100)))
                        : 60;
                    this.updateProgressBar(initialProgress, taskKey);
                    this.showStatus(`首批图层已加载，后台继续补充剩余 ${remaining} 个图层...`, 'loading', { key: taskKey, title: '时序分析' });
                    await this.loadRemainingAnalysisLayers(data, analysisToken, taskKey);
                    if (!this.isCurrentAnalysisLoad(analysisToken)) {
                        return;
                    }
                }

                this.updateProgressBar(100, taskKey);
                this.showStatus('分析完成', 'success', { key: taskKey, title: '时序分析' });
            } else {
                this.updateProgressBar(100, taskKey);
                this.showStatus('分析失败: ' + data.message, 'error', { key: taskKey, title: '时序分析' });
            }
        } catch (e) {
            if (!this.isCurrentAnalysisLoad(analysisToken)) {
                return;
            }
            this.updateProgressBar(100, taskKey);
            this.showStatus('请求错误: ' + e.message, 'error', { key: taskKey, title: '时序分析' });
        }
    },

    /**
     * 渲染时序分析影像列表（只读展示）
     */
    renderTimeSeriesImageList(images) {
        const section = document.getElementById('ts-image-list-section');
        const list = document.getElementById('ts-image-list');
        const countSpan = document.getElementById('ts-image-count');
        this.currentTimeSeriesImages = Array.isArray(images) ? images.slice() : [];

        countSpan.textContent = images.length;
        list.innerHTML = '';

        images.forEach(img => {
            const div = document.createElement('div');
            div.className = 'p-2 border-b border-gray-100 flex justify-between items-center';
            div.innerHTML = `
                <div class="font-bold text-blue-700">${img.date}</div>
                <div class="text-[11px] text-gray-500">&#9729; ${img.cloud}%</div>
            `;
            list.appendChild(div);
        });

        section.classList.remove('hidden');
    },

    /**
     * 跳转到单景下载并同步参数
     */
    goToSingleDownload() {
        const timeMode = this.getTimeMode();
        const dataSource = document.getElementById('data_source').value;
        let startDate = '';
        let endDate = '';

        if (timeMode === 'date_range') {
            startDate = document.getElementById('ts_start_date').value;
            endDate = document.getElementById('ts_end_date').value;
        } else {
            const startYear = document.getElementById('start_year').value;
            const endYear = document.getElementById('end_year').value;
            const startMonth = document.getElementById('start_month').value;
            const endMonth = document.getElementById('end_month').value;
            startDate = `${startYear}-${startMonth.padStart(2, '0')}-01`;
            const lastDay = new Date(endYear, endMonth, 0).getDate();
            endDate = `${endYear}-${endMonth.padStart(2, '0')}-${lastDay}`;
        }

        // 填充单景下载参数
        document.getElementById('single_start_date').value = startDate;
        document.getElementById('single_end_date').value = endDate;

        // 同步云量
        const tsCloud = document.getElementById('ts_max_cloud').value;
        document.getElementById('single_cloud').value = tsCloud;
        document.getElementById('cloud_label').innerText = tsCloud + '%';

        // 设置卫星选择 - 先清空所有
        document.querySelectorAll('.single-sat-cb').forEach(cb => cb.checked = false);
        if (this.isHlsDataSource(dataSource)) {
            if (dataSource === 'HLS融合') {
                ['HLSL30', 'HLSS30'].forEach(value => {
                    const target = document.querySelector(`.single-sat-cb[value="${value}"]`);
                    if (target) target.checked = true;
                });
            } else {
                const target = document.querySelector(`.single-sat-cb[value="${dataSource}"]`);
                if (target) target.checked = true;
            }
        } else if (dataSource === 'Sentinel-1') {
            const target = document.querySelector('.single-sat-cb[value="Sentinel-1"]');
            if (target) target.checked = true;
        } else if (dataSource.includes('Sentinel')) {
            // Sentinel-2 - 根据时序分析的选择同步
            document.querySelectorAll('.sentinel2-mission-cb:checked').forEach(cb => {
                const val = cb.value; // S2A, S2B, S2C
                const target = document.querySelector(`.single-sat-cb[value="Sentinel-2${val.slice(2)}"]`);
                if (target) target.checked = true;
            });
        } else {
            // Landsat - 根据时序分析的选择同步
            document.querySelectorAll('.landsat-mission-cb:checked').forEach(cb => {
                const val = cb.value; // L9, L8, L7, L5
                const target = document.querySelector(`.single-sat-cb[value="Landsat ${val.slice(1)}"]`);
                if (target) target.checked = true;
            });
        }
        this.updateSingleSceneBandOptions();

        // 切换Tab；若已有时序源影像列表，则直接复用，避免二次搜索条件偏差
        this.switchTab(2);
        if (this.currentTimeSeriesImages && this.currentTimeSeriesImages.length > 0) {
            this.selectedImageIds.clear();
            const list = document.getElementById('result-list');
            if (list) list.innerHTML = '';
            this.renderImageResults(this.currentTimeSeriesImages);
            this.showStatus(`已迁移 ${this.currentTimeSeriesImages.length} 张源影像到单景列表`, 'success');
            return;
        }

        this.searchSingleImages();
    },

    /**
     * 切换影像列表显示/隐藏
     */
    toggleImageList() {
        const list = document.getElementById('ts-image-list');
        const icon = document.getElementById('ts-list-toggle-icon');
        list.classList.toggle('hidden');
        icon.style.transform = list.classList.contains('hidden') ? '' : 'rotate(180deg)';
    },

    /**
     * 下载数据
     */
    async downloadData(type) {
        const customPath = document.getElementById('path-base').value.trim();
        const taskKey = this.createTaskKey(`timeseries-download-${type}`);
        const taskTitle = this.getDownloadTaskTitle(type);
        this.showStatus('正在提交下载任务...', 'loading', { key: taskKey, title: taskTitle, progress: 8 });
        this.simulateProgress(taskKey);

        try {
            const params = this.getAnalysisParams();
            // 前端快速校验。
            // 注意：这段曾因为文件末尾的 UIController.prototype.downloadData 覆写
            // 而完全失效（覆写版没有校验）—— 年份填空时"开始分析"能拦住、
            // "下载影像"却直接提交，后端 int('') 抛 ValueError 变成 HTTP 500
            // "服务器内部错误"，用户根本不知道是年份填错。
            const validation = this.validateAnalysisParams(params);
            if (!validation.valid) {
                this.updateProgressBar(100, taskKey);
                this.showStatus(validation.message, 'error', { key: taskKey, title: taskTitle });
                return;
            }
            if (params.split_tiles) {
                const tileCheck = this.validateTiling('tile_rows', 'tile_cols');
                if (!tileCheck.valid) {
                    this.updateProgressBar(100, taskKey);
                    this.showStatus(tileCheck.message, 'error', { key: taskKey, title: taskTitle });
                    return;
                }
            }
            const estimate = this.lastAnalysisEstimate || {};
            const bandCount = type === 'indices'
                ? (params.indices || []).length
                : (params.selected_bands || []).length;
            if (!this.confirmLargeDownload({
                imageCount: estimate.image_count,
                bandCount,
                splitTiles: params.split_tiles,
                tileRows: params.tile_rows,
                tileCols: params.tile_cols,
            })) {
                this.updateProgressBar(100, taskKey);
                this.showStatus('已取消下载', 'error', { key: taskKey, title: taskTitle });
                return;
            }
            params.download_type = type;
            params.custom_download_path = customPath || null;

            const data = await apiService.downloadData(params);
            if (!data.success) {
                this.updateProgressBar(100, taskKey);
                this.showStatus('导出失败: ' + data.message, 'error', { key: taskKey, title: taskTitle });
                return;
            }

            this.showStatus('任务已提交，等待后台下载...', 'loading', { key: taskKey, title: taskTitle });
            const task = await this.waitForDownloadTask(data.task_id, taskKey, taskTitle);
            if (this.isDetachedTask(task)) return;
            this.updateProgressBar(100, taskKey);
            this.showStatus(task.message || '下载完成', this.getTaskCompletionType(task), { key: taskKey, title: taskTitle });
        } catch (e) {
            this.updateProgressBar(100, taskKey);
            this.showStatus('请求错误: ' + e.message, 'error', { key: taskKey, title: taskTitle });
        }
    },

    confirmLargeDownload(opts) {
        const imageCount = Number(opts.imageCount || 0);
        if (!imageCount) return true;
        const bandCount = Math.max(Number(opts.bandCount || 0), 1);
        const tiles = opts.splitTiles
            ? Math.max(1, Number(opts.tileRows || 1)) * Math.max(1, Number(opts.tileCols || 1))
            : 1;
        const chunks = imageCount * bandCount * tiles;
        if (chunks < 80 && imageCount < 40) return true;
        return window.confirm(
            `本次约 ${imageCount} 景 × ${bandCount} 波段 × ${tiles} 分块 ≈ ${chunks} 个下载块，任务量较大。建议增大分块或减少波段。是否继续？`
        );
    },

    setControlValue(id, value) {
        const el = document.getElementById(id);
        if (!el || value === undefined || value === null) return;
        if (el.type === 'checkbox') el.checked = !!value;
        else el.value = value;
    },

    setCheckboxGroup(selector, values) {
        const wanted = new Set(values || []);
        document.querySelectorAll(selector).forEach((cb) => {
            cb.checked = wanted.has(cb.value);
        });
    },

    setRadioValue(name, value) {
        if (!value) return;
        const el = document.querySelector(`input[name="${name}"][value="${value}"]`);
        if (el) {
            el.checked = true;
            el.dispatchEvent(new Event('change', { bubbles: true }));
        }
    },

    applyAnalysisParams(params) {
        if (!params) return;
        const dataSource = params.data_source;
        if (dataSource === 'Sentinel-1') this.selectTimeSeriesFamily('sar');
        else this.selectTimeSeriesFamily('optical');
        if (dataSource) {
            this.setControlValue('data_source', dataSource);
            this.onDataSourceChange();
        }
        this.setControlValue('composite_method', params.composite_method);
        const bap = params.bap || {};
        for (const name of ['target_date', 'date_weight', 'cloud_weight', 'atmosphere_weight', 'sensor_weight', 'cloud_distance_m']) {
            this.setControlValue('bap_' + name, bap[name]);
        }
        this.setCheckboxGroup('.bap-output', bap.outputs || []);
        this.toggleBapOptions();
        this.setControlValue('time_granularity', params.time_granularity);
        this.setControlValue('year_step', params.year_step);
        this.setControlValue('split_tiles', params.split_tiles);
        this.toggleTileOptions();
        this.setControlValue('tile_rows', params.tile_rows);
        this.setControlValue('tile_cols', params.tile_cols);
        this.setControlValue('merge_bands', params.merge_bands);
        this.setControlValue('reflectance_dtype', params.reflectance_dtype);
        this.setControlValue('index_dtype', params.index_dtype);
        this.setControlValue('ts_max_cloud', params.max_cloud);
        this.setRadioValue('time_mode', params.time_mode);
        this.toggleTimeMode();
        this.setControlValue('start_year', params.start_year);
        this.setControlValue('end_year', params.end_year);
        this.setControlValue('start_month', params.start_month);
        this.setControlValue('end_month', params.end_month);
        this.setControlValue('ts_start_date', params.start_date);
        this.setControlValue('ts_end_date', params.end_date);
        this.setControlValue('is_continuous', params.is_continuous);
        this.setCheckboxGroup('.idx-cb', params.indices);
        this.setCheckboxGroup('.band-cb', params.selected_bands);
        this.setCheckboxGroup('.landsat-mission-cb', params.landsat_missions);
        this.setControlValue('qa_cloud', params.qa_cloud);
        this.setControlValue('qa_cloud_shadow', params.qa_cloud_shadow);
        this.setControlValue('qa_cirrus', params.qa_cirrus);
        this.setControlValue('qa_dilated_cloud', params.qa_dilated_cloud);
        this.setControlValue('qa_snow', params.qa_snow);
        if (params.s2_cloud_threshold != null) {
            this.setControlValue('s2_cloud_threshold', Math.round(Number(params.s2_cloud_threshold) * 100));
        }
        this.setControlValue('hls_cloud', params.hls_cloud);
        this.setControlValue('hls_adjacent', params.hls_adjacent);
        this.setControlValue('hls_cloud_shadow', params.hls_cloud_shadow);
        this.setControlValue('hls_snow', params.hls_snow);
        this.setControlValue('hls_water', params.hls_water);
        this.setControlValue('s1_instrument_mode', params.s1_instrument_mode);
        this.setControlValue('s1_orbit_pass', params.s1_orbit_pass);
        this.setControlValue('s1_polarization', params.s1_polarization);
        this.setControlValue('s1_speckle_radius', params.s1_speckle_radius);
        this.updateYearStepVisibility();
    },

    renderPresetSelect() {
        const select = document.getElementById('ts-preset-select');
        if (!select) return;
        const current = select.value;
        const items = this.presets || [];
        select.innerHTML = '<option value="">参数模板…</option>' + items.map((item) => {
            const kind = item.kind === 'modis' ? '气候' : '时序';
            // 模板名由用户输入，进 innerHTML 前必须转义
            return `<option value="${escapeHtml(item.id)}">${kind} · ${escapeHtml(item.name)}</option>`;
        }).join('');
        if (items.some((item) => item.id === current)) select.value = current;
    },

    async loadPresets() {
        try {
            const data = await apiService.listPresets();
            this.presets = data.presets || [];
            this.renderPresetSelect();
        } catch (error) {
            console.error('加载参数模板失败:', error);
        }
    },

    async applySelectedPreset() {
        const id = document.getElementById('ts-preset-select')?.value;
        const preset = (this.presets || []).find((item) => item.id === id);
        if (!preset) {
            this.showStatus('请先选择一个参数模板', 'error');
            return;
        }
        if (preset.kind === 'modis') {
            this.selectTimeSeriesFamily('modis');
            if (typeof this.applyModisParams === 'function') this.applyModisParams(preset.params || {});
        } else {
            this.applyAnalysisParams(preset.params || {});
        }
        this.showStatus(`已加载模板：${preset.name}`, 'success');
    },

    async saveCurrentPreset() {
        const kind = this.activeTimeSeriesFamily === 'modis' ? 'modis' : 'timeseries';
        const name = window.prompt('模板名称');
        if (!name || !name.trim()) return;
        const params = kind === 'modis' ? this.getModisParams() : this.getAnalysisParams();
        try {
            const data = await apiService.savePreset({ name: name.trim(), kind, params });
            this.presets = data.presets || [];
            this.renderPresetSelect();
            if (data.id) document.getElementById('ts-preset-select').value = data.id;
            this.showStatus('模板已保存', 'success');
        } catch (error) {
            this.showStatus(error.message, 'error');
        }
    },

    async deleteSelectedPreset() {
        const id = document.getElementById('ts-preset-select')?.value;
        if (!id) {
            this.showStatus('请先选择要删除的模板', 'error');
            return;
        }
        if (!window.confirm('确定删除该参数模板？')) return;
        try {
            const data = await apiService.deletePreset(id);
            this.presets = data.presets || [];
            this.renderPresetSelect();
            this.showStatus('模板已删除', 'success');
        } catch (error) {
            this.showStatus(error.message, 'error');
        }
    },

    showZonalPanel(availableBands) {
        const panel = document.getElementById('ts-zonal-panel');
        const bandsEl = document.getElementById('ts-zonal-bands');
        if (!panel) return;
        this.lastZonalStats = null;
        if (this.zonalChart) {
            this.zonalChart.destroy();
            this.zonalChart = null;
        }
        document.getElementById('ts-zonal-chart-wrap')?.classList.add('hidden');
        document.getElementById('ts-zonal-csv-btn')?.classList.add('hidden');
        panel.classList.remove('hidden');
        const indices = Array.from(document.querySelectorAll('.idx-cb:checked')).map((cb) => cb.value);
        const candidates = (indices.length ? indices : (availableBands || [])).filter(Boolean);
        if (bandsEl) {
            // 每次填充前先清空上一次分析留下的波段选项，
            // 否则会带着旧波段名（新分析里已不存在）发请求
            bandsEl.innerHTML = '';
            if (candidates.length) {
                bandsEl.classList.remove('hidden');
                bandsEl.innerHTML = candidates.map((name) => (
                    `<label class="flex items-center gap-1"><input type="checkbox" class="zonal-band-cb rounded text-sky1-400" value="${escapeHtml(name)}" checked> ${escapeHtml(name)}</label>`
                )).join('');
            } else {
                bandsEl.classList.add('hidden');
            }
        }
        document.getElementById('ts-zonal-status').textContent = '可对当前分析结果计算 ROI 均值与标准差。';
    },

    async runZonalStats() {
        if (!this.lastAnalysisKey) {
            this.showStatus('请先运行时序分析', 'error');
            return;
        }
        const bands = Array.from(document.querySelectorAll('.zonal-band-cb:checked')).map((cb) => cb.value);
        const analysisToken = this.analysisLoadToken;
        document.getElementById('ts-zonal-status').textContent = '正在计算区域统计…';
        try {
            const data = await apiService.timeseriesZonalStats({
                analysis_key: this.lastAnalysisKey,
                bands,
            });
            if (!this.isCurrentAnalysisLoad(analysisToken)) return;
            this.lastZonalStats = data;
            this.renderZonalChart(data);
            document.getElementById('ts-zonal-csv-btn')?.classList.remove('hidden');
            document.getElementById('ts-zonal-status').textContent =
                `完成：${data.image_count || (data.labels || []).length} 个时相，分辨率 ${data.scale} m`;
        } catch (error) {
            if (!this.isCurrentAnalysisLoad(analysisToken)) return;
            document.getElementById('ts-zonal-status').textContent = error.message;
            this.showStatus(error.message, 'error');
        }
    },

    renderZonalChart(data) {
        const wrap = document.getElementById('ts-zonal-chart-wrap');
        const canvas = document.getElementById('ts-zonal-chart');
        if (!wrap || !canvas || typeof Chart === 'undefined') return;
        wrap.classList.remove('hidden');
        if (this.zonalChart) {
            this.zonalChart.destroy();
            this.zonalChart = null;
        }
        const existing = Chart.getChart(canvas);
        if (existing) existing.destroy();
        const colors = ['#0284c7', '#059669', '#d97706', '#7c3aed', '#dc2626', '#0f766e'];
        this.zonalChart = new Chart(canvas, {
            type: 'line',
            data: {
                labels: data.labels || [],
                datasets: (data.series || []).map((series, index) => ({
                    label: `${series.band} 均值`,
                    data: series.mean || [],
                    borderColor: colors[index % colors.length],
                    backgroundColor: 'transparent',
                    tension: 0.2,
                    pointRadius: 2,
                })),
            },
            options: {
                responsive: true,
                plugins: { legend: { labels: { font: { size: 10 } } } },
                scales: {
                    x: { ticks: { font: { size: 9 }, maxRotation: 45 } },
                    y: { ticks: { font: { size: 9 } } },
                },
            },
        });
    },

    exportZonalCsv() {
        const data = this.lastZonalStats;
        if (!data || !data.series) return;
        const headers = ['label'];
        data.series.forEach((series) => {
            headers.push(`${series.band}_mean`, `${series.band}_stdDev`);
        });
        const rows = [headers.join(',')];
        (data.labels || []).forEach((label, index) => {
            const cells = [label];
            data.series.forEach((series) => {
                cells.push(series.mean[index] ?? '', series.stdDev[index] ?? '');
            });
            rows.push(cells.join(','));
        });
        const blob = new Blob(['\ufeff' + rows.join('\n')], { type: 'text/csv;charset=utf-8' });
        const url = URL.createObjectURL(blob);
        const link = document.createElement('a');
        link.href = url;
        link.download = 'roi_zonal_stats.csv';
        link.click();
        URL.revokeObjectURL(url);
    },
};

Object.assign(UIController.prototype, TimeSeriesUI);
