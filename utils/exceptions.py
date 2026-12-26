"""
自定义异常类模块
定义项目中使用的所有异常类型
"""


class GEEException(Exception):
    """GEE异常基类"""
    def __init__(self, message, error_code='UNKNOWN_ERROR'):
        self.message = message
        self.error_code = error_code
        super().__init__(self.message)

    def to_dict(self):
        """转换为字典格式，方便API响应"""
        return {
            'success': False,
            'error_code': self.error_code,
            'message': self.message
        }


class GEEAuthError(GEEException):
    """GEE认证异常"""
    def __init__(self, message="GEE认证失败"):
        super().__init__(message, 'AUTH_ERROR')


class GEEInitializationError(GEEException):
    """GEE初始化异常"""
    def __init__(self, message="GEE初始化失败"):
        super().__init__(message, 'INITIALIZATION_ERROR')


class GEEDataNotFoundError(GEEException):
    """数据不存在异常"""
    def __init__(self, message="未找到数据"):
        super().__init__(message, 'DATA_NOT_FOUND')


class GEEProcessError(GEEException):
    """数据处理异常"""
    def __init__(self, message="数据处理失败"):
        super().__init__(message, 'PROCESS_ERROR')


class GEEDownloadError(GEEException):
    """下载异常"""
    def __init__(self, message="数据下载失败"):
        super().__init__(message, 'DOWNLOAD_ERROR')


class ROIError(GEEException):
    """ROI相关异常"""
    def __init__(self, message="ROI配置错误"):
        super().__init__(message, 'ROI_ERROR')


class ConfigError(GEEException):
    """配置异常"""
    def __init__(self, message="配置文件错误"):
        super().__init__(message, 'CONFIG_ERROR')


class ValidationError(GEEException):
    """参数验证异常"""
    def __init__(self, message="参数验证失败"):
        super().__init__(message, 'VALIDATION_ERROR')


class GEETimeoutError(GEEException):
    """超时异常"""
    def __init__(self, message="操作超时"):
        super().__init__(message, 'TIMEOUT_ERROR')


class NonRetryableError(Exception):
    """本地环境性质的失败（GDAL 合并失败、结果校验不过等）。

    下载管线的重试循环只应重试**网络性质**的失败。GDAL 没装 / 拼接失败
    这类问题重试 3 遍、退避 210 秒也不会好，必须立即上抛。
    故意不继承 GEEException —— 它发生在 worker 进程里，不走 API 错误响应。
    """
    pass


class TaskCancelledError(Exception):
    """后台下载任务被用户取消。

    这个类**必须**定义在共享模块里：它由 download_worker 的 progress_callback
    抛出，却需要被 services/download_executor 捕获并优先处理。原先它定义在
    download_worker.py 内，executor 无法 import（会循环依赖），只能被通用的
    `except Exception` 吞掉 —— 结果取消被当成"网络异常"，白等最多 210 秒
    并把同一个波段重下 3 遍。

    注意：它故意不继承 GEEException —— 取消不是需要向前端报错的业务异常。
    """
    pass
