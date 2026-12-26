"""Discovery and unified JSON invocation for agent clients."""
from flask import jsonify, request, url_for
from gee_tool.catalog import OPERATIONS, capabilities, valid_task_id


def register_agent_routes(app, gee_initialized):
    @app.get('/api/health')
    def health():
        runtime = app.config.get('GEE_RUNTIME')
        worker = getattr(runtime, 'worker', None)
        return jsonify(success=True, version='2.0.0', gee_initialized=gee_initialized(),
                       worker_running=bool(worker and worker.poll() is None))

    @app.get('/api/agent')
    @app.get('/api/agent/capabilities')
    def agent_capabilities():
        return jsonify(**capabilities(), links={
            'health': url_for('health'),
            'openapi': url_for('openapi'),
            'call': url_for('agent_call'),
        })

    @app.post('/api/agent/call')
    def agent_call():
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            return jsonify(success=False, message='请求须为 JSON 对象'), 400
        name = data.get('operation')
        params = data.get('params', {})
        if not isinstance(name, str) or name not in OPERATIONS or not isinstance(params, dict):
            return jsonify(success=False, message='未知 operation 或 params 不是对象'), 400
        params = dict(params)
        spec = OPERATIONS[name]
        path = spec['path']
        if '{task_id}' in path:
            task_id = params.pop('task_id', '')
            if not valid_task_id(task_id):
                return jsonify(success=False, message='缺少或无效 task_id'), 400
            path = path.replace('{task_id}', task_id)
        with app.test_client() as client:
            if spec['method'] == 'GET':
                response = client.get(path, query_string=params)
            else:
                response = client.post(path, json=params)
            return app.response_class(response.data, status=response.status_code, mimetype='application/json')

    @app.get('/api/agent/openapi.json')
    def openapi():
        paths = {}
        for name, spec in OPERATIONS.items():
            entry = {'operationId': name, 'description': spec['description'],
                     'responses': {'200': {'description': 'JSON result; downloads return task_id'}},
                     'x-example-params': spec['example'], 'x-requires-earth-engine': spec['requires_gee']}
            if 'bap' in spec:
                entry['x-bap'] = spec['bap']
            parameters = []
            if '{task_id}' in spec['path']:
                parameters.append({'name': 'task_id', 'in': 'path', 'required': True, 'schema': {'type': 'string'}})
            if spec['method'] == 'POST':
                entry['requestBody'] = {'content': {'application/json': {'schema': {'type': 'object', 'additionalProperties': True},
                                                                           'example': {k: v for k, v in spec['example'].items() if k != 'task_id'}}}}
            else:
                for key, value in spec['example'].items():
                    if key != 'task_id':
                        parameters.append({'name': key, 'in': 'query', 'schema': {'type': 'integer' if isinstance(value, int) else 'string'}})
            if parameters:
                entry['parameters'] = parameters
            paths.setdefault(spec['path'], {})[spec['method'].lower()] = entry
        return jsonify(openapi='3.1.0', info={'title': 'GEE Agent API', 'version': '2.0.0'}, paths=paths)
