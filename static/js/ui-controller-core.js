/**
 * UI控制器 - 管理界面状态、用户交互和业务逻辑
 */

class UIController {
    // 轮询参数
    static TASK_POLL_INTERVAL_MS = 1000;
    static TASK_POLL_TIMEOUT_MS = 6 * 60 * 60 * 1000;   // 6 小时
    static TASK_POLL_MAX_ERRORS = 5;

    constructor() {
        this.selectedImageIds = new Set();
        this.currentTimeSeriesImages = [];
        // 四个键与后端 GET /api/config/download_path 的响应一一对应
        this.currentPathConfig = {
            base_dir: '',
            download_dir: '',
            single_download_dir: '',
            landcover_dir: ''
        };
        this.taskState = new TaskCardState();
        this.progressIntervals = this.taskState.progressIntervals;
        this.taskAutoHideTimers = this.taskState.taskAutoHideTimers;
        this.taskBackendIds = this.taskState.taskBackendIds;
        this.activePolls = this.taskState.activePolls;
        this.analysisLoadToken = 0;
        this.lastDataSourceTab = 1;  // 默认时序分析 Tab
        // 显式初始化，避免"靠巧合不崩"（GEE 未授权时 landcoverDatasets 会是 undefined）
        this.landcoverDatasets = {};
        this.inspectorChart = null;
        this.inspectorCoords = null;
        this.inspectorData = null;
        this.int16Scale = {};
        this.lastAnalysisKey = null;
        this.lastAnalysisEstimate = null;
        this.lastZonalStats = null;
        this.lastModisPreviewCount = 0;
        this.zonalChart = null;
        this.presets = [];
    }

    /**
     * 初始化
     */
    async initialize() {
        // 初始化地图
        mapManager.initialize('map');

        // 加载路径配置
        await this.loadPathConfig();

        // 初始化波段选项
        this.updateBandOptions();
        this.updateIndexOptions();
        this.updateInspectorBandOptions();
        this.updateSingleSceneBandOptions();

        document.querySelectorAll('.single-sat-cb').forEach(cb => {
            cb.addEventListener('change', () => this.updateSingleSceneBandOptions());
        });
        // 初始化 Landsat 卫星选择框显示状态
        this.updateLandsatMissionsVisibility();

        // 同步分块选项的初始显隐
        this.toggleTileOptions();
        this.toggleSingleTileOptions();
        this.toggleLcTileOptions();

        // 初始化云量筛选选项显示状态
        this.updateCloudOptionsVisibility();

        // 土地覆盖目录、MODIS 目录、指数库互不依赖，并行拉取省 3 个 RTT
        const catalogs = [
            this.initLandcoverDatasets(),
            this.initModisProducts(),
            this.initTileSources(),
        ];
        if (typeof idxCalc !== 'undefined') {
            catalogs.push(idxCalc.initialize());
        }
        await Promise.all(catalogs);

        this.updateYearStepVisibility();
        document.getElementById('time_granularity')?.addEventListener('change', () => this.updateYearStepVisibility());
        if (typeof this.loadPresets === 'function') {
            await this.loadPresets();
        }

        console.log('UI Controller initialized');
    }

    // ==================== 公共ROI功能 ====================

    /**
     * 获取公共ROI参数
     */
    getCommonROIParams() {
        return {
            province: document.getElementById('province').value,
            city: document.getElementById('city').value,
            county: document.getElementById('county').value,
            asset_id: document.getElementById('asset_id').value,
            local_shp: document.getElementById('local_shp').value
        };
    }

    /**
     * 预览ROI
     */
    async previewROI() {
        this.showStatus('正在加载矢量边界...', 'loading');
        this.updateProgressBar(30);

        try {
            const data = await apiService.previewROI(this.getCommonROIParams());

            if (data.success) {
                this.updateProgressBar(100);
                this.showStatus('矢量加载成功', 'success');
                mapManager.loadROI(data.geojson, data.center);
            } else {
                this.updateProgressBar(100);
                this.showStatus('加载失败: ' + data.message, 'error');
            }
        } catch (e) {
            this.updateProgressBar(100);
            // 必须带上 e.message：api.js 在非 2xx 时 throw new Error(result.message)，
            // 后端所有业务错误都以 400 返回、必然走 catch，丢掉 message 就只剩
            // "请求错误"两个词（历史上一个 100% 复现的后端 NameError 就是这样被掩盖的）。
            this.showStatus('请求错误: ' + e.message, 'error');
        }
    }

    // ==================== Tab 1: 时序分析 ====================

    /**
     * 数据源切换处理
     */

    // ==================== Tab 2: 单景检索 ====================

    /**
     * 搜索单景影像
     */

    // ==================== 路径配置 ====================

    /**
     * 加载路径配置
     */
    async loadPathConfig() {
        try {
            const data = await apiService.getDownloadPath();
            if (data.success) {
                // 保存到内部状态
                this.currentPathConfig = {
                    base_dir: data.base_dir,
                    download_dir: data.download_dir,
                    single_download_dir: data.single_download_dir,
                    landcover_dir: data.landcover_dir
                };

                // 设置统一的基础路径输入框 - 显示基础路径
                const baseInput = document.getElementById('path-base');
                if (baseInput && data.base_dir) {
                    baseInput.value = data.base_dir;
                }

                // 更新路径预览提示
                this.updatePathPreview(data.base_dir);
            }
        } catch (e) {
            console.error('加载路径配置失败:', e);
        }
    }

    /**
     * 更新路径预览提示
     */
    updatePathPreview(basePath) {
        const previewEl = document.getElementById('path-preview');
        if (!previewEl || !basePath) return;

        // 用 textContent 逐行构建，不再 innerHTML 拼接 ——
        // basePath 是用户在"下载根目录"输入框里填的原始文本，
        // 形如 `E:\x<img src=x onerror=...>` 会被当成 HTML 执行。
        previewEl.innerHTML = '';
        const wrapper = document.createElement('div');
        wrapper.className = 'text-xs text-gray-500 mt-2';
        [
            ['时序分析', 'TimeSeries'],
            ['单景下载', 'SingleScene'],
            ['土地覆盖', 'LandCover'],
        ].forEach(([label, sub]) => {
            const row = document.createElement('div');
            row.textContent = `${label}: ${basePath}/${sub}`;
            wrapper.appendChild(row);
        });
        previewEl.appendChild(wrapper);
    }

    /**
     * 显示路径设置对话框
     */
    showPathSettings() {
        this.loadPathConfig();
        document.getElementById('path-settings-modal').classList.remove('hidden');
    }

    /**
     * 隐藏路径设置对话框
     */
    hidePathSettings() {
        document.getElementById('path-settings-modal').classList.add('hidden');
    }

    /**
     * 保存路径配置
     */
    async savePathConfig() {
        const basePath = document.getElementById('path-base').value.trim();

        if (!basePath) {
            alert('请填写下载根目录');
            return;
        }

        try {
            this.showStatus('正在保存配置...', 'loading');

            // 直接保存用户输入的路径（选择器已经添加了 GEE_Export）
            const data = await apiService.setDownloadPath('base', basePath);

            if (data.success) {
                this.showStatus('路径配置保存成功！', 'success');
                // 从后端重新拉取真实的四个目录。
                // 原实现是 this.currentPathConfig = { download_dir: basePath }：
                // 既丢掉了 base_dir / single_download_dir / landcover_dir，
                // 又把"根目录"错当成 download_dir（后者其实是 {base}/TimeSeries），
                // 导致指数导出把文件写到根目录而不是分类子目录。
                await this.loadPathConfig();
                setTimeout(() => this.hidePathSettings(), 1500);
            } else {
                this.showStatus(`保存失败: ${data.message}`, 'error');
            }
        } catch (e) {
            this.showStatus(`保存出错: ${e.message}`, 'error');
            console.error('保存路径配置失败:', e);
        }
    }

    /**
     * 重置为默认路径
     */
    async resetPathConfig() {
        if (!confirm('确定要重置为默认路径吗?')) return;

        try {
            const data = await apiService.getDownloadPath();
            if (data.success) {
                // 直接显示配置的路径
                document.getElementById('path-base').value = data.base_dir || '';
                this.showStatus('已重置为默认路径', 'success');
            }
        } catch (e) {
            console.error('重置路径失败:', e);
        }
    }

    // ==================== Tab切换 ====================

    /**
     * 切换Tab
     */
    switchTab(tabIndex) {
        document.querySelectorAll('.tab-content').forEach(el => el.classList.add('hidden'));
        document.getElementById(`tab-content-${tabIndex}`).classList.remove('hidden');

        document.querySelectorAll('.tab-btn').forEach(el => el.classList.remove('active'));
        document.getElementById(`tab-btn-${tabIndex}`).classList.add('active');

        // 切换到非土地覆盖模块时，清除土地覆盖图例
        if (tabIndex !== 3) {
            mapManager.clearAllLegends();
        }
        if (tabIndex === 4) {
            this.updateTileZoomHint();
            this.refreshTileSubmitState();
        }

        // 如果点击取值面板已打开，更新其选项并重置内容
        const inspectorPanel = document.getElementById('inspector-panel');
        if (inspectorPanel && !inspectorPanel.classList.contains('hidden')) {
            this.updateInspectorOptions();
            this.resetInspectorPanel();
        }

        // 记录最后一次使用的数据源 Tab（供指数计算器使用）
        if (tabIndex === 1 || tabIndex === 2) {
            this.lastDataSourceTab = tabIndex;
        }
    }
    // ==================== 状态栏与进度条 ====================

    async selectDownloadFolder(inputId) {
        try {
            const response = await apiService.selectFolder();
            if (response.success && response.path) {
                document.getElementById(inputId).value = response.path;
            }
        } catch (error) {
            console.error('选择文件夹失败:', error);
        }
    }

    // ==================== 点击取值模块 ====================

    /**
     * 切换点击取值模式
     */
    toggleInspectorMode() {
        const btn = document.getElementById('inspector-btn');
        const panel = document.getElementById('inspector-panel');
        const isActive = btn.classList.contains('bg-indigo-500');

        if (isActive) {
            // 关闭模式
            btn.classList.remove('bg-indigo-500', 'text-white');
            btn.classList.add('bg-white', 'text-gray-700');
            mapManager.toggleInspectorMode(false);
            panel.classList.add('hidden');
        } else {
            // 开启模式
            btn.classList.remove('bg-white', 'text-gray-700');
            btn.classList.add('bg-indigo-500', 'text-white');
            mapManager.toggleInspectorMode(true);
            panel.classList.remove('hidden');
            // 根据当前 Tab 智能设置数据类型选项
            this.updateInspectorOptions();
        }
    }

    /**
     * 关闭点击取值面板
     */
    closeInspectorPanel() {
        const btn = document.getElementById('inspector-btn');
        const panel = document.getElementById('inspector-panel');

        btn.classList.remove('bg-indigo-500', 'text-white');
        btn.classList.add('bg-white', 'text-gray-700');
        mapManager.toggleInspectorMode(false);
        mapManager.clearInspectorMarker();
        panel.classList.add('hidden');

        // 重置状态
        this.resetInspectorPanel();
    }

    /**
     * 重置像素查询面板内容（保持面板打开状态）
     */
    resetInspectorPanel() {
        // 清除坐标
        this.inspectorCoords = null;
        document.getElementById('inspector-coords').textContent = '点击地图获取';

        // 销毁图表（使用 Chart.js 全局方法确保彻底销毁）
        const canvas = document.getElementById('inspector-chart');
        if (canvas) {
            const existingChart = Chart.getChart(canvas);
            if (existingChart) {
                existingChart.destroy();
            }
        }
        if (this.inspectorChart) {
            this.inspectorChart.destroy();
            this.inspectorChart = null;
        }
        this.inspectorData = null;

        // 隐藏结果区域
        document.getElementById('inspector-chart-container').classList.add('hidden');
        document.getElementById('inspector-values').classList.add('hidden');
        document.getElementById('inspector-export-btns').classList.add('hidden');
        document.getElementById('inspector-values-list').innerHTML = '';

        // 禁用提取按钮
        const extractBtn = document.getElementById('inspector-extract-btn');
        const extractBtnSimple = document.getElementById('inspector-extract-btn-simple');
        if (extractBtn) extractBtn.disabled = true;
        if (extractBtnSimple) extractBtnSimple.disabled = true;

        // 清除地图标记
        mapManager.clearInspectorMarker();
    }

    /**
     * 单景取值：卫星 -> 可用波段列表（与后端 produced_bands 口径一致）
     */
    static SINGLE_BAND_MAP = {
        'Landsat 9': ['Blue', 'Green', 'Red', 'NIR', 'SWIR1', 'SWIR2', 'TIR'],
        'Landsat 8': ['Blue', 'Green', 'Red', 'NIR', 'SWIR1', 'SWIR2', 'TIR'],
        'Landsat 7': ['Blue', 'Green', 'Red', 'NIR', 'SWIR1', 'SWIR2', 'TIR'],
        'Landsat 5': ['Blue', 'Green', 'Red', 'NIR', 'SWIR1', 'SWIR2', 'TIR'],
        'Sentinel-2': ['Blue', 'Green', 'Red', 'RedEdge1', 'RedEdge2', 'RedEdge3', 'NIR', 'NIR2', 'SWIR1', 'SWIR2'],
        'HLSL30': ['Blue', 'Green', 'Red', 'NIR', 'SWIR1', 'SWIR2'],
        'HLSS30': ['Blue', 'Green', 'Red', 'RedEdge1', 'RedEdge2', 'RedEdge3', 'NIR', 'NIR2', 'SWIR1', 'SWIR2'],
        'Sentinel-1': ['VV', 'VH'],
    };

    /**
     * 卫星是否支持 LST / LST_RTE（需要热红外波段）
     */
    static SINGLE_LST_SUPPORTED = ['Landsat 9', 'Landsat 8', 'Landsat 7', 'Landsat 5'];

    /**
     * 单景：根据当前选中影像的卫星，刷新波段选择与指数选择
     */
    updateInspectorSingleOptions() {
        const satellite = this.getSatelliteFromId(this.getSelectedSingleImageId() || '');
        const bands = UIController.SINGLE_BAND_MAP[satellite] || UIController.SINGLE_BAND_MAP['Sentinel-2'];
        const isLandsat = UIController.SINGLE_LST_SUPPORTED.includes(satellite);

        // 波段多选
        const bandBox = document.getElementById('inspector-single-bands');
        if (bandBox) {
            bandBox.innerHTML = bands.map(band =>
                `<label class="flex gap-1 items-center text-gray-600 cursor-pointer"><input type="checkbox" value="${band}" class="insp-single-band-cb rounded text-sky1-500"${['Blue','Green','Red','NIR','SWIR1','SWIR2','VV','VH'].includes(band) ? ' checked' : ''}> ${band}</label>`
            ).join('');
            const hint = document.getElementById('inspector-single-band-hint');
            if (hint) {
                if (satellite === 'Sentinel-1') {
                    hint.textContent = 'Sentinel-1 为 SAR 后向散射值 (dB)，无波长概念';
                    hint.classList.remove('hidden');
                } else {
                    hint.classList.add('hidden');
                }
            }
        }

        // 指数选择（LST/LST_RTE 仅 Landsat）
        const idxCbs = document.querySelectorAll('.insp-single-idx-cb');
        idxCbs.forEach(cb => {
            cb.disabled = !isLandsat;
            if (!isLandsat) cb.checked = false;
        });
        const idxHint = document.getElementById('inspector-single-index-hint');
        if (idxHint) {
            if (!isLandsat) {
                idxHint.textContent = 'LST / LST_RTE 仅 Landsat 支持（需热红外波段）';
                idxHint.classList.remove('hidden');
            } else {
                idxHint.classList.add('hidden');
            }
        }
    }

    /**
     * 根据当前 Tab 更新点击取值选项
     */
    updateInspectorOptions() {
        const activeTab = document.querySelector('.tab-btn.active')?.id || 'tab-btn-1';
        const dataTypeSelect = document.getElementById('inspector-data-type');
        const modeBadge = document.getElementById('inspector-mode-badge');
        if (!dataTypeSelect || !modeBadge) return;

        // 清空并重新填充选项
        dataTypeSelect.innerHTML = '';

        if (activeTab === 'tab-btn-1') {
            // 时序分析模式：光学波段 + 时间序列
            modeBadge.textContent = '时序分析';
            modeBadge.className = 'text-xs bg-green-500 px-2 py-0.5 rounded';
            dataTypeSelect.innerHTML = `
                <option value="optical">光学波段</option>
                <option value="timeseries">时间序列</option>
                <option value="index">指数值</option>
            `;
        } else if (activeTab === 'tab-btn-2') {
            // 单景下载模式：光学波段 + 指数值（LST/LST_RTE）
            modeBadge.textContent = '单景影像';
            modeBadge.className = 'text-xs bg-blue-500 px-2 py-0.5 rounded';
            dataTypeSelect.innerHTML = `
                <option value="optical">光学波段</option>
                <option value="index">指数值</option>
            `;
            // 刷新波段/指数选项（按当前选中影像的卫星）
            this.updateInspectorSingleOptions();
        } else if (activeTab === 'tab-btn-3') {
            // 土地覆盖模式：只有土地覆盖
            modeBadge.textContent = '土地覆盖';
            modeBadge.className = 'text-xs bg-purple-500 px-2 py-0.5 rounded';
            dataTypeSelect.innerHTML = `
                <option value="landcover">土地覆盖分类</option>
            `;
        } else if (activeTab === 'tab-btn-4') {
            modeBadge.textContent = '在线影像';
            modeBadge.className = 'text-xs bg-teal-500 px-2 py-0.5 rounded';
            dataTypeSelect.innerHTML = `
                <option value="optical">请切回时序 / 单景 / 土地覆盖</option>
            `;
        }

        // 触发一次切换以更新UI
        this.onInspectorDataTypeChange();
    }

    /**
     * 地图点击事件回调
     */
    onMapClick(lng, lat) {
        // 保存坐标
        this.inspectorCoords = { lng, lat };

        // 显示坐标
        document.getElementById('inspector-coords').textContent =
            `${lng.toFixed(6)}, ${lat.toFixed(6)}`;

        // 启用所有提取按钮
        const extractBtn = document.getElementById('inspector-extract-btn');
        const extractBtnSimple = document.getElementById('inspector-extract-btn-simple');
        if (extractBtn) extractBtn.disabled = false;
        if (extractBtnSimple) extractBtnSimple.disabled = false;
    }

    /**
     * 数据类型切换
     */
    onInspectorDataTypeChange() {
        const dataType = document.getElementById('inspector-data-type')?.value || '';
        const tsOptions = document.getElementById('inspector-ts-options');
        const simpleExtract = document.getElementById('inspector-simple-extract');
        const singleBand = document.getElementById('inspector-single-band-options');
        const singleIndex = document.getElementById('inspector-single-index-options');
        if (!tsOptions || !simpleExtract) return;

        // 单景模式：optical 显示波段选择，index 显示指数选择
        if (singleBand && singleIndex) {
            const activeTab = document.querySelector('.tab-btn.active')?.id || 'tab-btn-1';
            const isSingle = activeTab === 'tab-btn-2';
            if (isSingle) {
                tsOptions.classList.add('hidden');
                simpleExtract.classList.remove('hidden');
                if (dataType === 'optical') {
                    singleBand.classList.remove('hidden');
                    singleIndex.classList.add('hidden');
                } else if (dataType === 'index') {
                    singleBand.classList.add('hidden');
                    singleIndex.classList.remove('hidden');
                } else {
                    singleBand.classList.add('hidden');
                    singleIndex.classList.add('hidden');
                }
                return;
            }
            // 非单景：隐藏单景选项
            singleBand.classList.add('hidden');
            singleIndex.classList.add('hidden');
        }

        if (dataType === 'timeseries') {
            tsOptions.classList.remove('hidden');
            simpleExtract.classList.add('hidden');
        } else {
            tsOptions.classList.add('hidden');
            simpleExtract.classList.remove('hidden');
        }
    }

    /**
     * 提取点位像素值
     */
    async extractPointValues() {
        if (!this.inspectorCoords) {
            alert('请先点击地图选择位置');
            return;
        }

        const dataType = document.getElementById('inspector-data-type')?.value || '';
        const band = document.getElementById('inspector-ts-band')?.value || '';
        if (!dataType) {
            this.showStatus('请先选择数据类型', 'error');
            return;
        }

        // 获取当前 Tab 和相关参数
        let activeTab = document.querySelector('.tab-btn.active')?.id || 'tab-btn-1';
        let params = {
            lng: this.inspectorCoords.lng,
            lat: this.inspectorCoords.lat,
            data_type: dataType
        };

        // 根据当前模式添加参数
        if (activeTab === 'tab-btn-1') {
            // 时序分析模式：需要先加载ROI
            if (!mapManager.roiLayer) {
                alert('请先加载研究区域（ROI）');
                return;
            }
            params.roi = this.getCommonROIParams();
            params.params = this.getAnalysisParams();
            params.band = band;
            // 后端在**顶层**读 indices（app.py: data.get('indices', [...])），
            // 原先只放进了嵌套的 params.params.indices，于是后端一律回落到
            // 默认的 NDVI/NDWI/NDBI —— 用户只勾 NDBSI+WET，面板却安静地
            // 显示三个没要的指数（或直接报"当前影像不包含所选指数"）。
            params.indices = Array.from(document.querySelectorAll('.idx-cb:checked')).map(cb => cb.value);
            // 获取当前显示的时序图层索引
            const tsLayerInfo = mapManager.getTopTimeSeriesLayerInfo();
            if (tsLayerInfo && tsLayerInfo.timeIndex !== null) {
                params.time_index = tsLayerInfo.timeIndex;
            }
        } else if (activeTab === 'tab-btn-2') {
            // 单景下载模式
            if (this.selectedImageIds.size === 0) {
                alert('请先选择一张影像');
                return;
            }
            const imageId = this.getSelectedSingleImageId();
            params.image_id = imageId;
            params.satellite = this.getSatelliteFromId(imageId);
            if (dataType === 'optical') {
                // 波段选择：勾选的波段（默认 Blue/Green/Red/NIR/SWIR1/SWIR2）
                const selected = Array.from(document.querySelectorAll('.insp-single-band-cb:checked')).map(cb => cb.value);
                if (selected.length === 0) {
                    this.showStatus('请至少选择一个波段', 'error');
                    return;
                }
                params.bands = selected;
            } else if (dataType === 'index') {
                // 指数选择：LST / LST_RTE
                const selectedIdx = Array.from(document.querySelectorAll('.insp-single-idx-cb:checked')).map(cb => cb.value);
                if (selectedIdx.length === 0) {
                    this.showStatus('请至少选择一个指数', 'error');
                    return;
                }
                params.indices = selectedIdx;
            }
            // 判断当前显示的是原始影像还是去云影像
            const useRaw = mapManager.isShowingRawImage();
            params.use_raw = useRaw !== null ? useRaw : false;
        } else if (activeTab === 'tab-btn-3') {
            // 土地覆盖模式
            const datasetKey = document.getElementById('lc_dataset').value;
            if (!datasetKey) {
                alert('请先选择土地覆盖数据集');
                return;
            }
            params.dataset = datasetKey;
            const config = this.landcoverDatasets[datasetKey];
            if (!config) {
                this.showStatus('土地覆盖数据集配置未加载，请刷新页面重试', 'error');
                return;
            }
            if (config.time_type === 'annual') {
                params.year = parseInt(document.getElementById('lc_year').value);
            } else if (config.time_type === 'range') {
                params.start_date = document.getElementById('lc_start_date').value;
                params.end_date = document.getElementById('lc_end_date').value;
            }
            params.coding = this.getLandcoverCoding();
            const terrainBands = this.getLandcoverTerrainBands();
            if (terrainBands) {
                params.bands = terrainBands;
            }
        } else if (activeTab === 'tab-btn-4') {
            this.showStatus('像素查询请切换到时序、单景或土地覆盖', 'error');
            return;
        }

        this.showStatus('正在提取像素值...', 'loading');

        try {
            const result = await apiService.inspectorExtract(params);

            if (result.success) {
                this.inspectorData = result;
                this.showStatus('提取成功', 'success');
                this.renderInspectorResult(result);
            } else {
                this.showStatus('提取失败: ' + result.message, 'error');
            }
        } catch (e) {
            console.error('提取像素值失败:', e);
            this.showStatus('请求错误: ' + e.message, 'error');
        }
    }

    /**
     * 渲染点击取值结果
     */
    /**
     * HTML 转义（用于所有 innerHTML 模板插值）
     */
    static escapeHtml(value) {
        return String(value ?? '').replace(/[&<>"']/g, ch => ({
            '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'
        })[ch]);
    }

    /**
     * 构建一条"名称 / 数值"行。
     * 原先这个模板在 renderInspectorResult 里被复制了三遍。
     */
    static buildValueRow(label, value, valueClass = 'text-indigo-600') {
        const shown = typeof value === 'number' ? value.toFixed(4) : (value ?? 'N/A');
        return `<div class="flex justify-between py-1 border-b border-gray-100">
                    <span class="font-medium">${UIController.escapeHtml(label)}</span>
                    <span class="${valueClass}">${UIController.escapeHtml(shown)}</span>
                </div>`;
    }

    /**
     * 统一的折线图构造。
     * 光谱曲线与时序曲线此前是两块 ~38 行、逐字相同的 new Chart 配置，
     * 只有颜色 / 标题 / labels 不同。
     */
    buildLineChart(canvas, { labels, data, label, color, title, yTitle, beginAtZero = false, pointRadius = 5 }) {
        const ctx = canvas.getContext('2d');
        return new Chart(ctx, {
            type: 'line',
            data: {
                labels: labels,
                datasets: [{
                    label: label,
                    data: data,
                    borderColor: color,
                    backgroundColor: color.replace('rgb(', 'rgba(').replace(')', ', 0.1)'),
                    fill: true,
                    tension: 0.3,
                    pointRadius: pointRadius,
                    pointBackgroundColor: color,
                    pointStyle: 'circle'
                }]
            },
            options: {
                responsive: true,
                plugins: {
                    title: { display: true, text: title },
                    legend: { labels: { usePointStyle: true, pointStyle: 'circle' } }
                },
                scales: {
                    y: {
                        beginAtZero: beginAtZero,
                        title: { display: true, text: yTitle }
                    }
                }
            }
        });
    }

    /**
     * 渲染点击取值结果
     */
    renderInspectorResult(data) {
        const chartContainer = document.getElementById('inspector-chart-container');
        const valuesContainer = document.getElementById('inspector-values');
        const valuesList = document.getElementById('inspector-values-list');
        const exportBtns = document.getElementById('inspector-export-btns');
        const canvas = document.getElementById('inspector-chart');
        if (!chartContainer || !valuesContainer || !valuesList || !exportBtns) return;

        // 销毁旧图表（Chart 实例不销毁会持续持有 canvas 与数据 -> 内存泄漏）
        if (canvas) {
            const existingChart = Chart.getChart(canvas);
            if (existingChart) existingChart.destroy();
        }
        if (this.inspectorChart) {
            this.inspectorChart.destroy();
            this.inspectorChart = null;
        }

        if (data.type === 'optical') {
            chartContainer.classList.remove('hidden');
            valuesContainer.classList.remove('hidden');
            exportBtns.classList.remove('hidden');

            if (canvas) {
                this.inspectorChart = this.buildLineChart(canvas, {
                    labels: data.bands,
                    data: data.values,
                    label: '反射率',
                    color: 'rgb(79, 70, 229)',
                    title: '光谱曲线',
                    yTitle: '反射率',
                    beginAtZero: true,
                });
            }

            valuesList.innerHTML = data.bands
                .map((band, i) => UIController.buildValueRow(band, data.values[i]))
                .join('');

        } else if (data.type === 'index') {
            chartContainer.classList.add('hidden');
            valuesContainer.classList.remove('hidden');
            exportBtns.classList.add('hidden');

            valuesList.innerHTML = data.indices
                .map((idx, i) => UIController.buildValueRow(idx, data.values[i], 'text-green-600'))
                .join('');

        } else if (data.type === 'timeseries') {
            chartContainer.classList.remove('hidden');
            valuesContainer.classList.remove('hidden');
            exportBtns.classList.remove('hidden');

            if (canvas) {
                this.inspectorChart = this.buildLineChart(canvas, {
                    labels: data.dates,
                    data: data.values,
                    label: data.band,
                    color: 'rgb(34, 197, 94)',
                    title: `${data.band} 时间序列`,
                    yTitle: data.band,
                    pointRadius: 4,
                });
            }

            valuesList.innerHTML = data.dates
                .map((date, i) => UIController.buildValueRow(date, data.values[i], 'text-green-600'))
                .join('');

        } else if (data.type === 'landcover') {
            chartContainer.classList.add('hidden');
            valuesContainer.classList.remove('hidden');
            exportBtns.classList.add('hidden');

            // 颜色做白名单校验，避免把后端返回值直接拼进 style 造成 CSS 注入
            const rawColor = String(data.class_color || '');
            const safeColor = /^[0-9a-fA-F]{3,8}$/.test(rawColor) ? `#${rawColor}` : '#cccccc';
            valuesList.innerHTML = `
                <div class="flex items-center gap-2 py-2">
                    <div style="width: 24px; height: 24px; background-color: ${safeColor}; border-radius: 4px; border: 1px solid #999;"></div>
                    <div>
                        <div class="font-bold text-gray-800">${UIController.escapeHtml(data.class_name || '未知类别')}</div>
                        <div class="text-xs text-gray-500">类别值: ${UIController.escapeHtml(data.value)}</div>
                    </div>
                </div>
            `;
        } else if (data.type === 'terrain') {
            chartContainer.classList.add('hidden');
            valuesContainer.classList.remove('hidden');
            exportBtns.classList.add('hidden');
            const readings = data.readings || [];
            valuesList.innerHTML = readings.length
                ? readings.map((item) => {
                    const label = item.unit
                        ? `${item.label || item.band} (${item.unit})`
                        : (item.label || item.band);
                    return UIController.buildValueRow(label, item.value, 'text-sky-700');
                }).join('')
                : '<div class="text-gray-500 py-2">无有效地形值</div>';
        }
    }

    /**
     * 导出图表
     */
    async exportInspectorChart(format) {
        if (!this.inspectorData) {
            alert('请先提取数据');
            return;
        }

        if (format === 'csv') {
            // 导出 CSV
            this.exportInspectorCSV();
        } else if (format === 'png') {
            // 导出高质量 PNG（通过后端 matplotlib）
            await this.exportInspectorPNG();
        }
    }

    /**
     * 导出 CSV
     */
    exportInspectorCSV() {
        const data = this.inspectorData;
        let csv = '';

        if (data.type === 'optical') {
            csv = 'Band,Value\n' + data.bands.map((b, i) => `${b},${data.values[i]}`).join('\n');
        } else if (data.type === 'index') {
            csv = 'Index,Value\n' + data.indices.map((idx, i) => `${idx},${data.values[i]}`).join('\n');
        } else if (data.type === 'timeseries') {
            csv = 'Date,' + data.band + '\n' + data.dates.map((d, i) => `${d},${data.values[i]}`).join('\n');
        }

        // 下载 CSV
        const blob = new Blob([csv], { type: 'text/csv;charset=utf-8;' });
        const url = URL.createObjectURL(blob);
        const a = document.createElement('a');
        a.href = url;
        a.download = `pixel_values_${Date.now()}.csv`;
        a.click();
        URL.revokeObjectURL(url);
    }

    /**
     * 导出 PNG - 直接从 Chart.js 导出（快速，与预览一致）
     */
    exportInspectorPNG() {
        if (!this.inspectorChart) {
            alert('请先提取数据并生成图表');
            return;
        }

        // 直接从 Chart.js canvas 导出
        const canvas = document.getElementById('inspector-chart');
        const url = canvas.toDataURL('image/png', 1.0);

        const a = document.createElement('a');
        a.href = url;
        a.download = `chart_${Date.now()}.png`;
        a.click();

        this.showStatus('图表导出成功', 'success');
    }
}


