/**
 * API通信层 - 处理所有后端API请求
 */

class APIService {
    static MAX_CACHE_ENTRIES = 40;

    constructor() {
        this.baseURL = '';
        this.pendingRequests = new Map();
        this.responseCache = new Map();
    }

    stableStringify(value) {
        if (Array.isArray(value)) {
            return `[${value.map(item => this.stableStringify(item)).join(',')}]`;
        }
        if (value && typeof value === 'object') {
            const keys = Object.keys(value).sort();
            return `{${keys.map(key => `${JSON.stringify(key)}:${this.stableStringify(value[key])}`).join(',')}}`;
        }
        return JSON.stringify(value);
    }

    buildRequestKey(endpoint, data) {
        return `${endpoint}:${this.stableStringify(data || {})}`;
    }

    _putResponseCache(requestKey, data, expiresAt) {
        const now = Date.now();
        for (const [key, entry] of this.responseCache) {
            if (!entry || entry.expiresAt <= now) this.responseCache.delete(key);
        }
        this.responseCache.set(requestKey, { data, expiresAt });
        while (this.responseCache.size > APIService.MAX_CACHE_ENTRIES) {
            const oldest = this.responseCache.keys().next().value;
            this.responseCache.delete(oldest);
        }
    }

    /**
     * 通用POST请求
     */
    async post(endpoint, data, options = {}) {
        const requestKey = this.buildRequestKey(endpoint, data);
        const now = Date.now();
        const cacheTtl = options.cacheTtl || 0;

        if (cacheTtl > 0) {
            const cached = this.responseCache.get(requestKey);
            if (cached && cached.expiresAt > now) {
                return cached.data;
            }
        }

        if (options.dedupe !== false && this.pendingRequests.has(requestKey)) {
            return this.pendingRequests.get(requestKey);
        }

        const requestPromise = (async () => {
            const response = await fetch(endpoint, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(data)
            });
            const contentType = response.headers.get('content-type') || '';
            if (!contentType.includes('application/json')) {
                const text = await response.text();
                throw new Error(
                    `服务器返回了非 JSON 响应 (HTTP ${response.status})：` +
                    text.slice(0, 200).replace(/<[^>]*>/g, ' ').trim()
                );
            }
            const result = await response.json();
            if (!response.ok) {
                throw new Error(result.message || result.error || '请求失败');
            }
            if (cacheTtl > 0) {
                this._putResponseCache(requestKey, result, now + cacheTtl);
            }
            return result;
        })();

        this.pendingRequests.set(requestKey, requestPromise);
        try {
            return await requestPromise;
        } finally {
            if (this.pendingRequests.get(requestKey) === requestPromise) {
                this.pendingRequests.delete(requestKey);
            }
        }
    }

    /**
     * 通用GET请求
     *
     * 必须检查 response.ok 与 content-type：后端未加错误处理装饰器的路由
     * 出错时会返回 Flask 默认的 **HTML** 500，直接 response.json() 会抛
     * "Unexpected token '<'"，用户看到的错误信息毫无意义。
     */
    async get(endpoint) {
        const response = await fetch(endpoint);
        const contentType = response.headers.get('content-type') || '';
        if (!contentType.includes('application/json')) {
            const text = await response.text();
            throw new Error(
                `服务器返回了非 JSON 响应 (HTTP ${response.status})：` +
                text.slice(0, 200).replace(/<[^>]*>/g, ' ').trim()
            );
        }
        const result = await response.json();
        if (!response.ok) {
            throw new Error(result.message || result.error || `请求失败 (HTTP ${response.status})`);
        }
        return result;
    }

    async delete(endpoint) {
        const response = await fetch(endpoint, { method: 'DELETE' });
        const contentType = response.headers.get('content-type') || '';
        if (!contentType.includes('application/json')) {
            const text = await response.text();
            throw new Error(
                `服务器返回了非 JSON 响应 (HTTP ${response.status})：` +
                text.slice(0, 200).replace(/<[^>]*>/g, ' ').trim()
            );
        }
        const result = await response.json();
        if (!response.ok) {
            throw new Error(result.message || result.error || `请求失败 (HTTP ${response.status})`);
        }
        return result;
    }

    /**
     * 预览ROI
     */
    async previewROI(roiParams) {
        return await this.post('/api/preview_roi', roiParams, { cacheTtl: 5 * 60 * 1000 });
    }

    /**
     * 运行时序分析
     */
    async runAnalysis(params) {
        return await this.post('/api/run', params);
    }

    /**
     * 获取时序分析后续图层
     */
    async runAnalysisLayers(params) {
        return await this.post('/api/run_layers', params);
    }

    /**
     * 下载数据（时序分析）
     */
    async downloadData(params) {
        return await this.post('/api/download', params);
    }

    /**
     * 搜索单景影像
     */
    async searchImages(params) {
        return await this.post('/api/search_images', params, { cacheTtl: 2 * 60 * 1000 });
    }

    /**
     * 预览单景影像
     */
    async previewSingle(params) {
        return await this.post('/api/preview_single', params);
    }

    /**
     * 下载单景影像
     */
    async downloadSingleTask(params) {
        return await this.post('/api/download_single_task', params);
    }

    /**
     * 获取下载路径配置
     */
    async getDownloadPath() {
        return await this.get('/api/config/download_path');
    }

    /**
     * 设置下载路径
     */
    async setDownloadPath(type, path) {
        return await this.post('/api/config/download_path', { type, path });
    }

    // ==================== 土地覆盖模块 API ====================

    /**
     * 获取土地覆盖数据集列表
     */
    async getLandcoverDatasets() {
        return await this.get('/api/landcover/datasets');
    }

    /**
     * 预览土地覆盖数据
     */
    async previewLandcover(params) {
        return await this.post('/api/landcover/preview', params);
    }

    /**
     * 下载土地覆盖数据
     */
    async downloadLandcover(params) {
        return await this.post('/api/landcover/download', params);
    }

    // ==================== MODIS 产品模块 API ====================

    async getModisProducts() {
        return await this.get('/api/modis/products');
    }

    async previewModis(params) {
        return await this.post('/api/modis/preview', params);
    }

    async previewModisLayers(params) {
        return await this.post('/api/modis/preview_layers', params);
    }
    async exportModis(params) {
        return await this.post('/api/modis/export', params);
    }
    async getTaskStatus(taskId) {
        return await this.get(`/api/tasks/${taskId}`);
    }

    async cancelTask(taskId) {
        return await this.post(`/api/tasks/${taskId}/cancel`, {});
    }

    async listTasks(params = {}) {
        const query = new URLSearchParams();
        if (params.status) query.set('status', params.status);
        if (params.limit != null) query.set('limit', String(params.limit));
        if (params.offset != null) query.set('offset', String(params.offset));
        const suffix = query.toString();
        return await this.get('/api/tasks' + (suffix ? ('?' + suffix) : ''));
    }

    async retryTask(taskId) {
        return await this.post(`/api/tasks/${taskId}/retry`, {});
    }

    async getTaskRunlog(taskId) {
        return await this.get(`/api/tasks/${taskId}/runlog`);
    }

    async openTaskOutput(taskId) {
        return await this.post(`/api/tasks/${taskId}/open_output`, {});
    }

    async listPresets() {
        return await this.get('/api/presets');
    }

    async savePreset(payload) {
        return await this.post('/api/presets', payload);
    }

    async deletePreset(presetId) {
        return await this.delete(`/api/presets/${presetId}`);
    }

    async timeseriesZonalStats(payload) {
        return await this.post('/api/stats/timeseries', payload);
    }

    /**
     * 选择文件夹
     */
    async selectFolder() {
        return await this.post('/api/select_folder', {});
    }

    // ==================== 点击取值模块 API ====================

    /**
     * 提取像素值
     */
    async inspectorExtract(params) {
        return await this.post('/api/inspector/extract', params);
    }

    // ==================== 指数计算器 API ====================
    // 这三个方法此前不存在，idxCalc 里是三段复制粘贴的裸 fetch，
    // 既不检查 response.ok、也没有去重与统一错误处理。

    /**
     * 获取预定义指数库（公式 / 依赖波段 / 量程 / 说明）
     */
    async getIndexLibrary() {
        return await this.get('/api/index_calc/library');
    }

    /**
     * 获取配色方案预设
     */
    async getIndexPalettes() {
        return await this.get('/api/index_calc/palettes');
    }

    /**
     * 校验自定义公式
     */
    async validateIndexFormula(formula) {
        return await this.post('/api/index_calc/validate', { formula });
    }

    /**
     * 生成指数预览图层
     */
    async previewIndex(params) {
        return await this.post('/api/index_calc/preview', params);
    }

    /**
     * 提交指数导出任务
     */
    async exportIndex(params) {
        return await this.post('/api/index_calc/export', params);
    }

    // ==================== 在线瓦片影像 API ====================

    async tileSources() {
        return await this.get('/api/tiles/sources');
    }

    async tileResolveBounds(params) {
        return await this.post('/api/tiles/resolve_bounds', params);
    }

    async waybackVersions(params) {
        return await this.post('/api/tiles/wayback/versions', params);
    }

    async tilePreview(params) {
        return await this.post('/api/tiles/preview', params);
    }

    tileXyzUrl(sourceId, version) {
        let url = `/api/tiles/xyz/${sourceId}/{z}/{x}/{y}`;
        if (version != null && version !== '') {
            url += '?version=' + encodeURIComponent(version);
        }
        return url;
    }

    async tileDownload(params) {
        return await this.post('/api/tiles/download', params);
    }

    async parsePointsCsv(params) {
        return await this.post('/api/tiles/parse_points', params);
    }

    async selectFile() {
        return await this.post('/api/select_file', {});
    }
}

// 导出单例
const apiService = new APIService();


