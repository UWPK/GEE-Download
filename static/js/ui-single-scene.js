/** 由 UIController 拆分出的业务模块。 */
const SingleSceneUI = {
    async searchSingleImages() {
        // 先校验再发请求。原先 Tab 2 的日期区间零校验：用户把结束日期填在
        // 开始日期之前，只会看到"未找到符合条件的影像"，无从判断是没数据
        // 还是日期填反了。
        const dateCheck = this.validateDateRange('single_start_date', 'single_end_date', '检索日期');
        if (!dateCheck.valid) {
            this.showStatus(dateCheck.message, 'error');
            return;
        }

        this.showStatus('正在搜索影像...', 'loading');
        this.updateProgressBar(30);

        // 收集选中的卫星
        const satellites = Array.from(document.querySelectorAll('.single-sat-cb:checked')).map(cb => cb.value);
        if (satellites.length === 0) {
            this.showStatus('请至少选择一颗卫星', 'error');
            this.updateProgressBar(100);
            return;
        }

        try {
            const params = {
                ...this.getCommonROIParams(),
                start_date: document.getElementById('single_start_date').value,
                end_date: document.getElementById('single_end_date').value,
                satellites: satellites,
                max_cloud: document.getElementById('single_cloud').value,
                roi_cloud_free: document.getElementById('single_roi_cloud_free').checked
            };

            const data = await apiService.searchImages(params);
            this.updateProgressBar(100);

            const list = document.getElementById('result-list');
            list.innerHTML = '';
            this.selectedImageIds.clear();

            if (data.success && data.results.length > 0) {
                this.showStatus(`找到 ${data.results.length} 张影像`, 'success');
                this.renderImageResults(data.results);
            } else {
                this.showStatus('未找到符合条件的影像', 'error');
                list.innerHTML = '<div class="text-center text-gray-400 mt-10">未找到结果</div>';
            }
        } catch (e) {
            this.updateProgressBar(100);
            this.showStatus('搜索请求失败: ' + e.message, 'error');
        }
    },

    /**
     * 渲染影像搜索结果
     */
    renderImageResults(results) {
        const list = document.getElementById('result-list');

        results.forEach(img => {
            const button = document.createElement('button');
            button.type = 'button';
            button.className = 'flex w-full min-w-0 items-center gap-2 rounded border p-2 text-left transition-colors hover:bg-blue-50';
            button.title = img.id || img.pid || 'Unknown';

            const details = document.createElement('span');
            details.className = 'min-w-0 flex-1';
            const date = document.createElement('span');
            date.className = 'block font-bold text-blue-700';
            date.textContent = img.date || '';
            const info = document.createElement('span');
            info.className = 'block truncate text-[11px] text-gray-500';
            info.textContent = `☁ ${img.cloud}%  ${img.pid || (img.id ? img.id.split('/').pop() : 'Unknown')}`;
            details.append(date, info);

            const check = document.createElement('span');
            check.className = 'shrink-0 font-bold text-blue-700';
            check.setAttribute('aria-hidden', 'true');
            check.textContent = '✓';
            button.append(details, check);

            const updateSelection = () => {
                const selected = this.selectedImageIds.has(img.id);
                button.setAttribute('aria-pressed', String(selected));
                button.classList.toggle('bg-blue-100', selected);
                button.classList.toggle('border-blue-500', selected);
                button.classList.toggle('border-gray-200', !selected);
                check.hidden = !selected;
            };
            button.onclick = () => {
                if (this.selectedImageIds.has(img.id)) {
                    this.selectedImageIds.delete(img.id);
                } else {
                    this.selectedImageIds.add(img.id);
                }
                updateSelection();
            };
            updateSelection();
            list.appendChild(button);
        });
    },

    /**
     * 根据影像ID判断卫星类型
     */
    getSelectedSingleImageId() {
        const ids = Array.from(this.selectedImageIds);
        const top = mapManager.topSingleImageLayer;
        return ids.find(id => top && top.startsWith(`${id.split('/').pop()} [`)) || ids[0];
    },

    getSatelliteFromId(imageId) {
        if (imageId.includes('HLSL30')) return 'HLSL30';
        if (imageId.includes('HLSS30')) return 'HLSS30';
        if (imageId.includes('S1_') || imageId.includes('S1A_') || imageId.includes('S1B_') || imageId.includes('COPERNICUS/S1')) return 'Sentinel-1';
        if (imageId.includes('S2') || imageId.includes('COPERNICUS')) return 'Sentinel-2';
        if (imageId.includes('LC09')) return 'Landsat 9';
        if (imageId.includes('LC08')) return 'Landsat 8';
        if (imageId.includes('LE07')) return 'Landsat 7';
        if (imageId.includes('LT05')) return 'Landsat 5';
        return 'Sentinel-2';
    },

    /**
     * 预览单景影像
     */
    async previewSingleImage() {
        if (this.selectedImageIds.size === 0) {
            alert('请先选择至少一张影像');
            return;
        }

        this.showStatus(`正在加载 ${this.selectedImageIds.size} 景影像预览...`, 'loading');

        const ids = Array.from(this.selectedImageIds);
        try {
            const data = await apiService.previewSingle({
                ids: ids,
                satellite: this.getSatelliteFromId(ids[0])
            });

            if (data.success) {
                this.showStatus('预览加载成功', 'success');
                mapManager.updateLayers(data.layers);
            } else {
                this.showStatus('预览失败: ' + data.message, 'error');
            }
        } catch (e) {
            // 必须带上 e.message：api.js 在非 2xx 时 throw new Error(result.message)，
            // 后端所有业务错误都以 400 返回、必然走 catch，丢掉 message 就只剩
            // "请求错误"两个词（历史上一个 100% 复现的后端 NameError 就是这样被掩盖的）。
            this.showStatus('请求错误: ' + e.message, 'error');
        }
    },
    async downloadSingleImage(clip) {
        if (this.selectedImageIds.size === 0) {
            alert('请先选择一张影像');
            return;
        }

        const downloadRaw = document.getElementById('download_raw').checked;
        const downloadMasked = document.getElementById('download_masked').checked;
        if (!downloadRaw && !downloadMasked) {
            alert('请至少选择一种下载类型（原始影像或去云影像）');
            return;
        }

        const ids = Array.from(this.selectedImageIds);
        const customPath = document.getElementById('path-base').value.trim();
        const splitTiles = document.getElementById('single_split_tiles')?.checked || false;
        if (splitTiles) {
            const tileCheck = this.validateTiling('single_tile_rows', 'single_tile_cols');
            if (!tileCheck.valid) {
                this.showStatus(tileCheck.message, 'error');
                return;
            }
        }
        const rows = document.getElementById('single_tile_rows')?.value || 2;
        const cols = document.getElementById('single_tile_cols')?.value || 2;
        const bands = Array.from(document.querySelectorAll('.single-band-cb:checked')).map(cb => cb.value);
        if (bands.length === 0) {
            this.showStatus('请至少选择一个波段', 'error');
            return;
        }

        for (let i = 0; i < ids.length; i++) {
            const targetId = ids[i];
            const satellite = this.getSatelliteFromId(targetId);
            const supportedBands = UIController.SINGLE_BAND_MAP[satellite] || [];
            const imageBands = bands.filter(band => supportedBands.includes(band));
            const taskKey = this.createTaskKey('single-scene-download');
            const taskTitle = ids.length > 1
                ? `单景下载 (${i + 1}/${ids.length})`
                : '单景下载';
            if (!imageBands.length) {
                this.showStatus('所选波段不适用于该影像，请检查波段选择', 'error', { key: taskKey, title: taskTitle });
                continue;
            }
            this.showStatus('正在提交下载任务...', 'loading', { key: taskKey, title: taskTitle, progress: 8 });
            this.simulateProgress(taskKey);
            try {
                const params = {
                    ...this.getCommonROIParams(),
                    id: targetId,
                    satellite,
                    clip: clip,
                    bands: imageBands,
                    download_raw: downloadRaw,
                    download_masked: downloadMasked,
                    reflectance_dtype: document.getElementById('reflectance_dtype')?.value || 'int16',
                    split_tiles: splitTiles,
                    rows: rows,
                    cols: cols,
                    custom_download_path: customPath || null
                };

                const data = await apiService.downloadSingleTask(params);
                if (!data.success) {
                    this.updateProgressBar(100, taskKey);
                    this.showStatus('下载失败: ' + data.message, 'error', { key: taskKey, title: taskTitle });
                    continue;
                }

                this.showStatus('任务已提交，等待后台下载...', 'loading', { key: taskKey, title: taskTitle });
                const task = await this.waitForDownloadTask(data.task_id, taskKey, taskTitle);
                if (this.isDetachedTask(task)) continue;
                this.updateProgressBar(100, taskKey);
                this.showStatus(task.message || '下载完成', this.getTaskCompletionType(task), { key: taskKey, title: taskTitle });
            } catch (e) {
                this.updateProgressBar(100, taskKey);
                this.showStatus('请求错误: ' + e.message, 'error', { key: taskKey, title: taskTitle });
            }
        }
    },
};

Object.assign(UIController.prototype, SingleSceneUI);
