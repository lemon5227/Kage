"""The local model is unloaded when unused and comes back with its fixed prompts (a small HTTP server stands in for it)."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import threading

import pytest

from core import local_model_runtime as lmr
from core.prompt_store import PromptStore


@pytest.fixture
def llama(tmp_path):
    """What llama-server answers to /health, /slots, slot save/restore and chat."""
    state = {'calls': [], 'task': 1, 'busy': False, 'folder': tmp_path / 'cache' / 'prompts'}

    class Handler(BaseHTTPRequestHandler):
        def _send(self, data, code=200):
            body = json.dumps(data).encode()
            self.send_response(code)
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            self._send([{'id_task': state['task'], 'is_processing': state['busy']}] if self.path == '/slots' else {'status': 'ok'})

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            state['calls'].append((self.path, body))
            if 'action=save' in self.path:
                (state['folder'] / body['filename']).write_text('state')
            if 'action=restore' in self.path and (state['folder'] / body['filename']).read_text() != 'state':
                return self._send({'error': 'bad file'}, 400)
            self._send({'n_restored': 5, 'choices': []})

        def log_message(self, *args):
            pass
    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    state['port'] = server.server_port
    yield state
    server.shutdown()


@pytest.fixture
def runtime(tmp_path, llama, monkeypatch):
    class Process:
        pid, code = 1, None

        def poll(self):
            return self.code

        def terminate(self):
            self.code = 0

        def wait(self, timeout=None):
            return 0
    model = tmp_path / 'model.gguf'
    model.write_text('x')
    now, started = [1000.0], []
    runtime = lmr.LocalModelRuntime(str(tmp_path), lambda _: None, which=lambda _: '/bin/ls', clock=lambda: now[0],
                                    popen_factory=lambda cmd, **_: started.append(cmd) or Process())
    runtime.prompts.register(1, 'tasks', lambda: ([{'role': 'system', 'content': 'rules'}], [{'type': 'function'}]))
    runtime.now, runtime.started = now, started
    runtime.payload = {'model_path': str(model), 'port': llama['port']}
    monkeypatch.setattr(lmr, '_active', None)
    return runtime


def test_memory_is_limited_and_two_slots(runtime):
    runtime.start(runtime.payload)
    cmd = runtime.started[0]
    assert cmd[cmd.index('--cache-ram') + 1] == '512' and cmd[cmd.index('-np') + 1] == '2'


def test_sleeps_after_ten_quiet_minutes_and_a_request_wakes_it(runtime, llama):
    runtime.start(runtime.payload)
    assert runtime.wake()
    assert not runtime.sleep_if_unused()                       # just started
    runtime.now[0] += 599
    assert not runtime.sleep_if_unused()
    runtime.now[0] += 2
    assert runtime.sleep_if_unused() and runtime.asleep and not runtime.is_running()
    lmr.wake_local_model('https://api.example.com/v1')         # someone else's model
    assert runtime.asleep
    lmr.wake_local_model(runtime.url + '/v1')
    assert runtime.is_running() and len(runtime.started) == 2
    assert [p for p, _ in llama['calls']] == ['/v1/chat/completions', '/slots/1?action=save', '/slots/1?action=restore']


def test_a_request_from_another_program_keeps_it_awake(runtime, llama):
    runtime.start(runtime.payload)
    runtime.wake()
    runtime.sleep_if_unused()
    runtime.now[0] += 700
    llama['task'] = 9
    assert not runtime.sleep_if_unused()
    runtime.now[0] += 700
    llama['busy'] = True
    assert not runtime.sleep_if_unused()


def test_stopped_by_the_user_stays_stopped(runtime):
    runtime.start(runtime.payload)
    runtime.stop()
    assert not runtime.wake() and len(runtime.started) == 1


def test_a_changed_prompt_or_broken_file_is_read_again(tmp_path, llama):
    text = ['rules']
    store = PromptStore(llama['folder'])
    store.register(1, 'tasks', lambda: ([{'role': 'system', 'content': text[0]}], []))
    url = f"http://127.0.0.1:{llama['port']}"
    assert store.warm(url, 'k') == {'tasks': 'read'} and store.warm(url, 'k') == {'tasks': 'restored'}
    assert store.warm(url, 'other engine') == {'tasks': 'read'}
    text[0] = 'new rules'
    assert store.warm(url, 'other engine') == {'tasks': 'read'}
    files = list(Path(llama['folder']).glob('*.bin'))
    assert len(files) == 1 and files[0].stat().st_mode & 0o77 == 0
    files[0].write_text('half')
    assert store.warm(url, 'other engine') == {'tasks': 'read'}


def test_something_said_before_the_model_is_ready_is_answered_once(monkeypatch):
    """The request waits for the model instead of failing, and is sent a single time."""
    import io
    import json

    from core import model_provider as mp
    order = []
    monkeypatch.setattr(mp, 'wake_local_model', lambda url: order.append('ready'))

    def answer(request, timeout):
        order.append('asked')
        return io.BytesIO(json.dumps({'choices': [{'message': {'content': '在'}}]}).encode())
    monkeypatch.setattr('urllib.request.urlopen', answer)
    assert mp.OpenAICompatibleProvider('local', 'm', 'http://127.0.0.1:18080/v1').generate([]).text == '在'
    assert order == ['ready', 'asked']
