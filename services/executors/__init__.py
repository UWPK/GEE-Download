from services.executors.timeseries import _execute_timeseries_download
from services.executors.single import _execute_single_scene_download
from services.executors.landcover import _execute_landcover_download
from services.executors.modis import _execute_modis_download
from services.executors.index_calc import _execute_index_calc_download
from services.executors.tiles import _execute_tile_download


def execute_download_task(task, deps, progress_callback=None):
    task_type = task['task_type']
    payload = task['payload']
    if task_type == 'timeseries':
        return _execute_timeseries_download(payload, deps, progress_callback)
    if task_type == 'single_scene':
        return _execute_single_scene_download(payload, deps, progress_callback)
    if task_type == 'landcover':
        return _execute_landcover_download(payload, deps, progress_callback)
    if task_type == 'modis':
        return _execute_modis_download(payload, deps, progress_callback)
    if task_type == 'index_calc':
        return _execute_index_calc_download(payload, deps, progress_callback)
    if task_type == 'tile_download':
        return _execute_tile_download(payload, deps, progress_callback)
    raise ValueError(f'不支持的任务类型: {task_type}')
