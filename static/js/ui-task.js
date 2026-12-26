/** 任务卡状态：进度条、轮询、后端 taskId、自动隐藏定时器集中在一处。 */
class TaskCardState {
    constructor() {
        this.progressIntervals = new Map();
        this.taskAutoHideTimers = new Map();
        this.taskBackendIds = new Map();
        this.activePolls = new Map();
        this.sequence = 0;
    }

    nextKey(prefix = 'task') {
        this.sequence += 1;
        return `${prefix}-${Date.now()}-${this.sequence}`;
    }
}

/** 由 UIController 拆分出的业务模块。 */
const TaskUI = {
    createTaskKey(prefix = 'task') {
        if (this.taskState) {
            return this.taskState.nextKey(prefix);
        }
        this.taskSequence = (this.taskSequence || 0) + 1;
        return `${prefix}-${Date.now()}-${this.taskSequence}`;
    },

    getTaskContainer() {
        let container = document.getElementById('status-stack');
        if (container) {
            return container;
        }

        container = document.createElement('div');
        container.id = 'status-stack';
        container.className = 'pointer-events-none fixed bottom-6 right-6 w-96 max-w-[calc(100vw-2rem)] z-[1500] flex flex-col gap-3';
        document.body.appendChild(container);
        return container;
    },

    getDownloadTaskTitle(type) {
        return type === 'image' ? '影像下载' : '指数下载';
    },
    getTaskCard(key, title = '任务状态') {
        const container = this.getTaskContainer();
        let card = document.querySelector(`[data-task-key="${key}"]`);
        if (card) {
            const titleEl = card.querySelector('[data-role="title"]');
            if (titleEl) titleEl.innerText = title;
            return card;
        }

        card = document.createElement('div');
        card.dataset.taskKey = key;
        card.className = 'pointer-events-auto bg-white rounded-lg shadow-2xl border border-gray-200 overflow-hidden transition-all duration-300 transform translate-y-3 opacity-0';
        card.innerHTML = `
            <div class="h-1 bg-gray-100 w-full overflow-hidden">
                <div data-role="progress" class="h-full bg-blue-500 w-0 progress-bar-transition"></div>
            </div>
            <div class="p-4 flex items-start gap-4">
                <div data-role="icon" class="text-blue-500 text-xl mt-1"><i class="fa-solid fa-circle-notch fa-spin"></i></div>
                <div class="flex-1 min-w-0">
                    <h4 class="text-sm font-bold text-gray-800 mb-1" data-role="title"></h4>
                    <p class="text-xs text-gray-500 leading-relaxed break-words" data-role="desc"></p>
                </div>
                <div class="flex items-center gap-2">
                    <button type="button" class="hidden text-amber-600 hover:text-amber-700 transition-colors text-xs" data-role="cancel">取消</button>
                    <button type="button" class="hidden text-gray-400 hover:text-gray-600 transition-colors" data-role="close">
                        <i class="fa-solid fa-xmark"></i>
                    </button>
                </div>
            </div>
        `;

        card.querySelector('[data-role="title"]').textContent = title;
        const closeBtn = card.querySelector('[data-role="close"]');
        const cancelBtn = card.querySelector('[data-role="cancel"]');
        closeBtn.addEventListener('click', () => this.hideStatus(key));
        cancelBtn.addEventListener('click', () => this.cancelTask(key));

        container.appendChild(card);
        requestAnimationFrame(() => card.classList.remove('translate-y-3', 'opacity-0'));
        return card;
    },

    showStatus(text, type, options = {}) {
        const key = options.key || 'global-status';
        const title = options.title || (type === 'loading' ? '处理中' : type === 'success' ? '成功' : '错误');
        const card = this.getTaskCard(key, title);
        const progress = card.querySelector('[data-role="progress"]');
        const icon = card.querySelector('[data-role="icon"]');
        const desc = card.querySelector('[data-role="desc"]');
        const closeBtn = card.querySelector('[data-role="close"]');
        const cancelBtn = card.querySelector('[data-role="cancel"]');

        if (options.taskId) {
            this.taskBackendIds.set(key, options.taskId);
        }

        if (this.taskAutoHideTimers.has(key)) {
            clearTimeout(this.taskAutoHideTimers.get(key));
            this.taskAutoHideTimers.delete(key);
        }

        desc.innerText = text;
        progress.classList.remove('bg-blue-500', 'bg-green-500', 'bg-red-500', 'bg-amber-500');

        if (type === 'loading') {
            progress.classList.add('bg-blue-500');
            const currentWidth = parseFloat(progress.style.width || '0');
            progress.style.width = `${Math.max(currentWidth, options.progress || 8)}%`;
            icon.className = 'text-blue-500 text-xl mt-1';
            icon.innerHTML = '<i class="fa-solid fa-circle-notch fa-spin"></i>';
            closeBtn.classList.add('hidden');
            if (this.taskBackendIds.has(key)) {
                cancelBtn.classList.remove('hidden');
                cancelBtn.disabled = false;
            } else {
                cancelBtn.classList.add('hidden');
            }
            return;
        }

        progress.style.width = '100%';
        closeBtn.classList.remove('hidden');
        cancelBtn.classList.add('hidden');
        this.stopProgress(key);
        if (type === 'success') {
            progress.classList.add('bg-green-500');
            icon.className = 'text-green-500 text-xl mt-1';
            icon.innerHTML = '<i class="fa-solid fa-circle-check"></i>';
            const timer = setTimeout(() => this.hideStatus(key), 5000);
            this.taskAutoHideTimers.set(key, timer);
        } else if (type === 'warning') {
            progress.classList.add('bg-amber-500');
            icon.className = 'text-amber-600 text-xl mt-1';
            icon.innerHTML = '<i class="fa-solid fa-triangle-exclamation"></i>';
        } else {
            progress.classList.add('bg-red-500');
            icon.className = 'text-red-500 text-xl mt-1';
            icon.innerHTML = '<i class="fa-solid fa-circle-exclamation"></i>';
        }
    },

    async cancelTask(key = 'global-status') {
        const taskId = this.taskBackendIds.get(key);
        const poll = this.activePolls.get(key);
        if (!taskId || !poll) return;

        const card = this.getTaskCard(key);
        const title = card.querySelector('[data-role="title"]')?.innerText || '下载任务';
        const cancelBtn = card.querySelector('[data-role="cancel"]');
        if (cancelBtn) cancelBtn.disabled = true;

        try {
            const res = await apiService.cancelTask(taskId);
            if (this.activePolls.get(key) !== poll) return;
            if (res.success) {
                this.showStatus(res.message || '已发送取消请求', 'loading', { key, title, taskId });
            } else {
                this.showStatus(res.message || '下载任务', 'error', { key, title });
            }
        } catch (e) {
            if (this.activePolls.get(key) !== poll) return;
            this.showStatus('取消失败: ' + e.message, 'error', { key, title });
        }
    },

    getTaskCompletionType(task) {
        const result = task.result || {};
        return result.partial_failure || result.failed_units?.length || result.incomplete_units?.length
            ? 'warning' : 'success';
    },

    isDetachedTask(task) {
        return !!(task && task.status === 'detached');
    },

    hideStatus(key = 'global-status') {
        // 先停止轮询，再让旧卡片退出，避免延迟响应覆盖新任务。
        this.activePolls.delete(key);

        const card = document.querySelector(`[data-task-key="${key}"]`);
        if (this.taskAutoHideTimers.has(key)) {
            clearTimeout(this.taskAutoHideTimers.get(key));
            this.taskAutoHideTimers.delete(key);
        }
        this.stopProgress(key);
        this.taskBackendIds.delete(key);
        if (!card) return;
        card.removeAttribute('data-task-key');
        card.classList.add('translate-y-3', 'opacity-0');
        setTimeout(() => card.remove(), 300);
    },

    updateProgressBar(percent, key = 'global-status') {
        // 只更新已存在的卡片，不再顺手创建 —— 创建的职责归 showStatus
        const card = document.querySelector(`[data-task-key="${key}"]`);
        const bar = card && card.querySelector('[data-role="progress"]');
        if (bar) bar.style.width = `${Math.max(0, Math.min(100, percent))}%`;
    },

    stopProgress(key = 'global-status') {
        if (this.progressIntervals.has(key)) {
            clearInterval(this.progressIntervals.get(key));
            this.progressIntervals.delete(key);
        }
    },

    simulateProgress(key = 'global-status') {
        let current = 5;
        this.stopProgress(key);
        this.progressIntervals.set(key, setInterval(() => {
            if (current < 90) {
                current += (95 - current) * 0.05;
                this.updateProgressBar(current, key);
            }
        }, 800));
    },

    async waitForDownloadTask(taskId, taskKey = 'global-status', title = '\u4e0b\u8f7d\u4efb\u52a1') {
        this.taskBackendIds.set(taskKey, taskId);
        this.stopProgress(taskKey);
        // 轮询必须有上限与退出通道。原实现是裸 while(true)：
        // 1) 无超时 —— worker 卡死时页面会每秒请求一次，挂一天就是 8 万多次；
        // 2) 用户点卡片右上角 × 关掉进度条后循环仍在跑，下一轮 updateProgressBar
        //    又会把卡片重新创建出来，用户根本关不掉。
        const poll = Symbol(taskKey);
        this.activePolls.set(taskKey, poll);
        const isCurrent = () => this.activePolls.get(taskKey) === poll;
        this.requestDownloadNotificationPermission();
        const deadline = Date.now() + UIController.TASK_POLL_TIMEOUT_MS;
        let consecutiveErrors = 0;
        try {
        while (true) {
            if (!isCurrent()) {
                // 卡片已被用户关闭，停止轮询（后台任务本身不受影响）
                return { status: 'detached', message: '\u5df2\u5728\u540e\u53f0\u7ee7\u7eed' };
            }
            if (Date.now() > deadline) {
                throw new Error('\u7b49\u5f85\u4e0b\u8f7d\u8d85\u65f6\uff0c\u8bf7\u67e5\u770b\u542f\u52a8\u5668\u65e5\u5fd7\u786e\u8ba4\u540e\u53f0\u72b6\u6001');
            }

            let response;
            try {
                response = await apiService.getTaskStatus(taskId);
                consecutiveErrors = 0;
            } catch (e) {
                // 网络在途期间用户可能已关卡，退出前不再碰 UI
                if (!isCurrent()) {
                    return { status: 'detached', message: '\u5df2\u5728\u540e\u53f0\u7ee7\u7eed' };
                }
                // 单次网络抖动不该直接失败，连续多次才放弃
                consecutiveErrors += 1;
                if (consecutiveErrors >= UIController.TASK_POLL_MAX_ERRORS) {
                    throw new Error(`\u83b7\u53d6\u4efb\u52a1\u72b6\u6001\u5931\u8d25: ${e.message}`);
                }
                await new Promise(resolve => setTimeout(resolve, UIController.TASK_POLL_INTERVAL_MS));
                continue;
            }
            // await 在途期间用户可能已关卡（hideStatus 删掉了 activePolls）。
            // 此时若继续走 showStatus/updateProgressBar 会把卡片重建出来，留下孤儿卡。
            if (!isCurrent()) {
                return { status: 'detached', message: '\u5df2\u5728\u540e\u53f0\u7ee7\u7eed' };
            }
            if (!response.success) {
                throw new Error(response.message || '\u83b7\u53d6\u4efb\u52a1\u72b6\u6001\u5931\u8d25');
            }

            const task = response.task;
            const partial = task.status === 'completed' && this.getTaskCompletionType(task) === 'warning';
            const statusType = ['failed', 'cancelled'].includes(task.status)
                ? 'error' : (partial ? 'warning' : (task.status === 'completed' ? 'success' : 'loading'));
            const queuePosition = task.queue_position || 0;
            const regionName = task.summary?.region_name || '\u672a\u77e5\u533a\u57df';
            let message = task.message || '\u4efb\u52a1\u6267\u884c\u4e2d...';

            if (task.status === 'queued') {
                if (queuePosition > 1) {
                    message = `\u6392\u961f\u4e2d\uff1a${regionName}\uff0c\u524d\u65b9\u8fd8\u6709 ${queuePosition - 1} \u4e2a\u4efb\u52a1`;
                } else {
                    message = `\u6392\u961f\u4e2d\uff1a${regionName}\uff0c\u5373\u5c06\u5f00\u59cb\u6267\u884c`;
                }
            } else if (task.status === 'running' && task.message) {
                message = `${regionName} | ${task.message}`;
            }

            this.updateProgressBar(task.progress || 0, taskKey);
            this.showStatus(message, statusType, { key: taskKey, title, taskId });

            if (task.status === 'completed') {
                this.notifyTaskFinished(title, task.message || '下载完成', partial ? 'partial' : true);
                return task;
            }

            if (task.status === 'failed') {
                this.notifyTaskFinished(title, task.error || task.message || '下载任务失败', false);
                throw new Error(task.error || task.message || '\u4e0b\u8f7d\u4efb\u52a1\u5931\u8d25');
            }

            if (task.status === 'cancelled') {
                throw new Error(task.message || '\u4efb\u52a1\u5df2\u53d6\u6d88');
            }

            await new Promise(resolve => setTimeout(resolve, UIController.TASK_POLL_INTERVAL_MS));
        }
        } finally {
            if (isCurrent()) {
                this.activePolls.delete(taskKey);
                this.taskBackendIds.delete(taskKey);
            }
        }
    },

    requestDownloadNotificationPermission() {
        try {
            if (!('Notification' in window)) return;
            if (Notification.permission === 'default') {
                Notification.requestPermission().catch(() => {});
            }
        } catch (_err) { /* ignore */ }
    },

    notifyTaskFinished(title, body, ok) {
        try {
            if (!('Notification' in window) || Notification.permission !== 'granted') return;
            const label = ok === 'partial' ? '部分完成，请检查' : (ok ? '完成' : '失败');
            new Notification(`${title}${label}`, { body: body || '', silent: ok !== true });
        } catch (_err) { /* ignore */ }
    },

};

Object.assign(UIController.prototype, TaskUI);
