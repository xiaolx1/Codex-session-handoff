"""JSON-RPC 2.0 MCP transport with newline and framed input."""
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from threading import Lock


class StdioServer:
    def __init__(self, tools, handler, resources=(), reader=None, server_name='session-handoff',
                 server_version='1.0.0', *, priority_tool=None, isolated_request=None):
        self.tools, self.handler = tools, handler
        self.resources, self.reader = list(resources), reader
        self.server_name = server_name
        self.server_version = server_version
        self.priority_tool = priority_tool
        self.isolated_request = isolated_request
        self.output_lock = Lock()

    def dispatch(self, request):
        method, params = request.get('method'), request.get('params', {})
        if method == 'initialize':
            return {'protocolVersion': params.get('protocolVersion', '2025-03-26'),
                    'capabilities': {'tools': {}, 'resources': {}},
                    'serverInfo': {'name': self.server_name, 'version': self.server_version}}
        if method == 'ping': return {}
        if method == 'tools/list': return {'tools': self.tools}
        if method == 'tools/call':
            return self.handler(params['name'], params.get('arguments', {}),
                                {**request.get('_meta', {}), **params.get('_meta', {})})
        if method == 'resources/list': return {'resources': self.resources}
        if method == 'resources/read': return self.reader(params['uri'])
        raise LookupError('Unknown method')

    def run(self):
        # Codex can read one progress tool while its normal request queue stays serialized.
        worker = ThreadPoolExecutor(max_workers=1) if self.priority_tool else nullcontext()
        with worker as executor:
            self.read_requests(executor)

    def read_requests(self, executor):
        self.isolated_executor = None
        try:
            self._read_requests(executor)
        finally:
            if self.isolated_executor is not None:
                self.isolated_executor.shutdown(wait=True)

    def _read_requests(self, executor):
        stream = sys.stdin.buffer
        while line := stream.readline():
            try:
                if line.lower().startswith(b'content-length:'):
                    size = int(line.split(b':', 1)[1])
                    if size < 0: raise ValueError('Invalid length')
                    while True:
                        header = stream.readline()
                        if not header: raise ValueError('Incomplete headers')
                        if not header.strip(): break
                    line = stream.read(size)
                request = json.loads(line)
            except (ValueError, UnicodeError):
                self.send({'jsonrpc': '2.0', 'id': None, 'error': {'code': -32700, 'message': 'Parse error'}})
                continue
            if not isinstance(request, dict) or request.get('jsonrpc') != '2.0' or 'method' not in request:
                self.send({'jsonrpc': '2.0', 'id': None, 'error': {'code': -32600, 'message': 'Invalid request'}})
                continue
            if 'id' not in request: continue
            params = request.get('params')
            priority = (request['method'] == 'tools/call' and isinstance(params, dict)
                        and params.get('name') == self.priority_tool)
            if self.isolated_request is not None and self.isolated_request(request):
                if self.isolated_executor is None:
                    self.isolated_executor = ThreadPoolExecutor(max_workers=1)
                self.isolated_executor.submit(self.respond, request)
            elif executor is not None and not priority:
                executor.submit(self.respond, request)
            else:
                self.respond(request)

    def respond(self, request):
        response = {'jsonrpc': '2.0', 'id': request['id']}
        try:
            response['result'] = self.dispatch(request)
        except Exception as exc:
            print(type(exc).__name__, file=sys.stderr)
            response['error'] = {'code': -32601 if isinstance(exc, LookupError) else -32603,
                                 'message': 'Method unavailable' if isinstance(exc, LookupError) else 'Request failed'}
        self.send(response)

    def send(self, response):
        line = (json.dumps(response, ensure_ascii=False) + '\n').encode('utf-8')
        with self.output_lock:
            sys.stdout.buffer.write(line)
            sys.stdout.buffer.flush()
