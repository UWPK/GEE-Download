from pathlib import Path
from threading import RLock

from flask import jsonify, request


_config_update_lock = RLock()


def register_config_routes(app, handle_api_errors, config_cls):
    @app.route('/api/config/download_path', methods=['GET'])
    @handle_api_errors
    def get_download_path():
        user_config = config_cls.load_user_config()
        return jsonify({
            'success': True,
            'base_dir': user_config.get('base_dir', config_cls.DEFAULT_BASE_DIR),
            'download_dir': user_config.get('download_dir', config_cls.DEFAULT_DOWNLOAD_DIR),
            'single_download_dir': user_config.get('single_download_dir', config_cls.DEFAULT_SINGLE_DOWNLOAD_DIR),
            'landcover_dir': user_config.get('landcover_dir', config_cls.DEFAULT_LANDCOVER_DIR),
            'tiles_dir': user_config.get('tiles_dir', getattr(
                config_cls, 'DEFAULT_TILES_DIR', ''
            )),
        })

    @app.route('/api/config/download_path', methods=['POST'])
    @handle_api_errors
    def set_download_path():
        from utils.exceptions import GEEException, ValidationError

        data = request.json or {}
        if not data:
            raise ValidationError('请求数据为空')

        path_type = data.get('type')
        path = data.get('path')
        if not path_type or not path:
            raise ValidationError('缺少必要参数: type 或 path')
        if path_type not in ['download', 'single', 'base']:
            raise ValidationError(f'无效的类型: {path_type}')
        if not isinstance(path, str) or not Path(path).is_absolute():
            raise ValidationError('路径必须是绝对路径')

        try:
            Path(path).mkdir(parents=True, exist_ok=True)
        except Exception as exc:
            raise ValidationError(f'无法创建目录: {str(exc)}')

        with _config_update_lock:
            if path_type == 'base' and callable(getattr(config_cls, 'set_base_dir', None)):
                success = config_cls.set_base_dir(path)
            else:
                success = config_cls.set_download_dir(path)

        if not success:
            raise GEEException('保存配置失败')

        return jsonify({'success': True, 'message': '路径设置成功', 'path': path})

    @app.route('/api/presets', methods=['GET'])
    @handle_api_errors
    def list_presets():
        return jsonify({'success': True, 'presets': config_cls.list_presets()})

    @app.route('/api/presets', methods=['POST'])
    @handle_api_errors
    def save_preset():
        import uuid

        from utils.exceptions import GEEException, ValidationError

        data = request.json or {}
        name = str(data.get('name') or '').strip()
        kind = str(data.get('kind') or '').strip()
        if not name:
            raise ValidationError('请填写模板名称')
        if kind not in ('timeseries', 'modis'):
            raise ValidationError('模板类型必须是 timeseries 或 modis')
        params = data.get('params') or {}
        if not isinstance(params, dict):
            raise ValidationError('模板参数必须是 JSON 对象')
        params = config_cls.strip_preset_params(params)
        with _config_update_lock:
            presets = config_cls.list_presets()
            preset_id = str(data.get('id') or '').strip() or uuid.uuid4().hex[:12]
            updated = False
            for item in presets:
                if item.get('id') == preset_id:
                    item['name'] = name
                    item['kind'] = kind
                    item['params'] = params
                    updated = True
                    break
            if not updated:
                presets.append({'id': preset_id, 'name': name, 'kind': kind, 'params': params})
            if not config_cls.save_presets(presets):
                raise GEEException('保存模板失败')
            return jsonify({'success': True, 'id': preset_id, 'presets': config_cls.list_presets()})

    @app.route('/api/presets/<preset_id>', methods=['DELETE'])
    @handle_api_errors
    def delete_preset(preset_id):
        from utils.exceptions import GEEException

        with _config_update_lock:
            remaining = [item for item in config_cls.list_presets() if item.get('id') != preset_id]
            if not config_cls.save_presets(remaining):
                raise GEEException('删除模板失败')
            return jsonify({'success': True, 'presets': remaining})
