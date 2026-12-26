/** 任务中心：历史列表、重试、打开目录、查看运行日志。 */
const TaskCenterUI = {
    // 追加式分页游标：refreshTaskCenter 重置为 0，loadMoreTaskCenter 续读
    _taskCenterOffset: 0,
    _taskCenterRequestId: 0,
    _taskCenterLoadingMore: false,

    showTaskCenter() {
        document.getElementById('task-center-drawer')?.classList.remove('hidden');
        this.refreshTaskCenter();
    },

    hideTaskCenter() {
        document.getElementById('task-center-drawer')?.classList.add('hidden');
    },

    _taskStatusLabel(status) {
        return ({
            queued: '排队中',
            running: '执行中',
            completed: '已完成',
            failed: '失败',
            cancelled: '已取消',
        })[status] || status;
    },

    _formatTaskTime(value) {
        if (!value) return '';
        const date = new Date(value);
        if (Number.isNaN(date.getTime())) return String(value).slice(0, 19);
        const pad = (n) => String(n).padStart(2, '0');
        return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(date.getHours())}:${pad(date.getMinutes())}`;
    },

    // 单卡片 HTML。所有进 innerHTML 的动态文本（区域名/类型/消息/时间/任务 id）
    // 一律 escapeHtml —— region_name 来自用户输入的省市县、asset_id、shp 路径。
    _renderTaskCard(task) {
        const summary = task.payload_summary || {};
        const region = escapeHtml(summary.region_name || '未知区域');
        const typeLabel = escapeHtml(task.task_type || '');
        const canRetry = !['queued', 'running'].includes(task.status);
        const hasDir = Boolean(task.output_dir);
        const taskId = escapeHtml(task.task_id);
        return (
            '<div class="bg-white rounded-xl border border-gray-100 p-3 shadow-sm">'
            + `<div class="flex items-start justify-between gap-2">`
            + `<div class="min-w-0"><div class="text-xs font-semibold text-gray-700 truncate">${region}</div>`
            + `<div class="text-[11px] text-slate-600 mt-0.5">${typeLabel} · ${escapeHtml(this._taskStatusLabel(task.status))}</div></div>`
            + `<span class="text-[11px] text-slate-600 shrink-0">${escapeHtml(this._formatTaskTime(task.created_at))}</span></div>`
            + (task.message ? `<p class="text-[11px] text-gray-500 mt-1 truncate">${escapeHtml(task.message)}</p>` : '')
            + `<div class="flex flex-wrap gap-1.5 mt-2">`
            + (canRetry ? `<button type="button" class="btn-secondary text-[11px] py-1 px-2" data-task-retry="${taskId}">重试</button>` : '')
            + (hasDir ? `<button type="button" class="btn-secondary text-[11px] py-1 px-2" data-task-open="${taskId}">打开目录</button>` : '')
            + (hasDir ? `<button type="button" class="btn-secondary text-[11px] py-1 px-2" data-task-log="${taskId}">查看日志</button>` : '')
            + `</div></div>`
        );
    },

    // 事件委托只绑一次，避免"加载更多"追加后重复绑定旧按钮
    _bindTaskCenterEvents(list) {
        if (list.dataset.eventsBound) return;
        list.dataset.eventsBound = '1';
        list.addEventListener('click', (ev) => {
            const retryBtn = ev.target.closest('[data-task-retry]');
            if (retryBtn) { this.retryTaskFromCenter(retryBtn.dataset.taskRetry); return; }
            const openBtn = ev.target.closest('[data-task-open]');
            if (openBtn) { this.openTaskOutputFromCenter(openBtn.dataset.taskOpen); return; }
            const logBtn = ev.target.closest('[data-task-log]');
            if (logBtn) this.viewTaskRunlog(logBtn.dataset.taskLog);
        });
    },

    async refreshTaskCenter() {
        await this._loadTaskCenterPage(false);
    },

    async loadMoreTaskCenter() {
        await this._loadTaskCenterPage(true);
    },

    async _loadTaskCenterPage(append) {
        const list = document.getElementById('task-center-list');
        const empty = document.getElementById('task-center-empty');
        const moreBtn = document.getElementById('task-center-more');
        const filter = document.getElementById('task-center-filter')?.value || '';
        if (!list) return;
        this._bindTaskCenterEvents(list);
        if (append && this._taskCenterLoadingMore) return;
        this._taskCenterLoadingMore = true;
        const requestId = ++this._taskCenterRequestId;
        const limit = 50;
        const offset = append ? this._taskCenterOffset : 0;
        try {
            const data = await apiService.listTasks({ status: filter, limit, offset });
            if (requestId !== this._taskCenterRequestId) return;
            const tasks = data.tasks || [];
            const html = tasks.map((task) => this._renderTaskCard(task)).join('');
            if (append) {
                list.insertAdjacentHTML('beforeend', html);
            } else {
                list.innerHTML = html;
            }
            this._taskCenterOffset = offset + tasks.length;
            const hasAny = list.children.length > 0;
            empty?.classList.toggle('hidden', hasAny);
            list.classList.toggle('hidden', !hasAny);
            // 读到不足一页说明后面没有了，隐藏"加载更多"
            moreBtn?.classList.toggle('hidden', tasks.length < limit);
        } catch (error) {
            if (requestId !== this._taskCenterRequestId) return;
            empty?.classList.add('hidden');
            list.classList.remove('hidden');
            moreBtn?.classList.add('hidden');
            list.innerHTML = `<p class="text-xs text-red-500 p-2">${escapeHtml(error.message)}</p>`;
        } finally {
            if (requestId === this._taskCenterRequestId) this._taskCenterLoadingMore = false;
        }
    },

    async retryTaskFromCenter(taskId) {
        const titles = {
            timeseries: '时序下载',
            modis: 'MODIS 导出',
            landcover: '土地覆盖下载',
            single_scene: '单景下载',
            index_calc: '指数导出',
            tile_download: '在线影像',
        };
        try {
            const data = await apiService.retryTask(taskId);
            const title = titles[data.task_type] || '下载任务';
            const taskKey = this.createTaskKey(`retry-${data.task_type || 'task'}`);
            this.showStatus(data.message || '已重新入队，等待后台下载...', 'loading', {
                key: taskKey,
                title,
                progress: 8,
            });
            try {
                const task = await this.waitForDownloadTask(data.task_id, taskKey, title);
                if (this.isDetachedTask(task)) {
                    await this.refreshTaskCenter();
                    return;
                }
                this.updateProgressBar(100, taskKey);
                const partial = task.result?.partial_failure || task.result?.failed_units?.length ||
                    task.result?.incomplete_units?.length;
                this.showStatus(task.message || '下载完成', partial ? 'warning' : 'success',
                    { key: taskKey, title });
            } catch (error) {
                this.updateProgressBar(100, taskKey);
                this.showStatus(error.message, 'error', { key: taskKey, title });
            }
            await this.refreshTaskCenter();
        } catch (error) {
            this.showStatus(error.message, 'error');
        }
    },

    async openTaskOutputFromCenter(taskId) {
        try {
            await apiService.openTaskOutput(taskId);
            this.showStatus('已打开输出目录', 'success');
        } catch (error) {
            this.showStatus(error.message, 'error');
        }
    },

    async viewTaskRunlog(taskId) {
        try {
            const data = await apiService.getTaskRunlog(taskId);
            document.getElementById('task-runlog-title').textContent = data.filename || '运行日志';
            document.getElementById('task-runlog-body').textContent = data.text || '(空)';
            document.getElementById('task-runlog-modal')?.classList.remove('hidden');
        } catch (error) {
            this.showStatus(error.message, 'error');
        }
    },

    closeTaskRunlog() {
        document.getElementById('task-runlog-modal')?.classList.add('hidden');
    },
};

Object.assign(UIController.prototype, TaskCenterUI);
