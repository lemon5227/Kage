"""The start button: a fresh Mac gets everything it needs, and nothing is downloaded without asking."""
import hashlib
import http.server
import io
import tarfile
import threading
import time
from types import SimpleNamespace
import zipfile

import pytest

from core import launch as launch_module
from core.downloads import Cancelled, DownloadError, fetch
from core.launch import SPEECH, Launcher


@pytest.fixture
def site(tmp_path):
    """A small file server with Range support."""
    files, asked = {}, []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            body = files.get(self.path)
            start = int(self.headers.get('Range', 'bytes=0-')[6:-1])
            asked.append((self.path, start))
            if body is None:
                return self.send_error(404)
            self.send_response(206 if start else 200)
            self.end_headers()
            self.wfile.write(body[start:])

        def log_message(self, *_):
            pass
    server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield SimpleNamespace(files=files, asked=asked, url=f'http://127.0.0.1:{server.server_port}')
    server.shutdown()


sha = lambda body: ('sha256', hashlib.sha256(body).hexdigest())


def test_download_resumes_and_checks(site, tmp_path):
    body = bytes(range(256)) * 40
    site.files['/f'] = body
    (tmp_path / 'f.part').write_bytes(body[:1000])
    path = fetch([site.url + '/gone', site.url + '/f'], tmp_path / 'f', len(body), sha(body))
    assert path.read_bytes() == body and site.asked[-1] == ('/f', 1000)
    fetch(['http://127.0.0.1:1/never'], path, len(body), sha(body))          # already there: no request


def test_a_wrong_file_is_never_kept(site, tmp_path):
    site.files['/f'] = b'evil'
    with pytest.raises(DownloadError, match='校验'):
        fetch([site.url + '/f'], tmp_path / 'f', 4, sha(b'good'))
    assert list(tmp_path.iterdir()) == []


def test_cancel_keeps_the_part(site, tmp_path):
    site.files['/f'] = b'x' * (3 << 20)
    seen = []
    with pytest.raises(Cancelled):
        fetch([site.url + '/f'], tmp_path / 'f', 3 << 20, sha(b''), seen.append, lambda: bool(seen))
    assert (tmp_path / 'f.part').stat().st_size == 1 << 20


def test_a_full_disk_is_said_before_downloading(site, tmp_path, monkeypatch):
    monkeypatch.setattr('core.downloads.shutil.disk_usage', lambda _: SimpleNamespace(free=1 << 30))
    with pytest.raises(DownloadError, match='磁盘空间不够'):
        fetch([site.url + '/f'], tmp_path / 'f', 1 << 30, sha(b''))
    assert site.asked == []


class FakeLlama:
    def __init__(self):
        self.started, self.running = [], False

    def is_running(self):
        return self.running

    def status(self):
        return {'model_path': self.started[-1]['model_path'] if self.started else None}

    def start(self, config):
        self.started.append(config)
        self.running = True
        return SimpleNamespace(ok=True, payload={})


@pytest.fixture
def fresh(site, tmp_path, monkeypatch):
    engine, wake = io.BytesIO(), io.BytesIO()
    with tarfile.open(fileobj=engine, mode='w:gz') as tar:
        info = tarfile.TarInfo('llama-x/llama-server')
        info.size = 2
        tar.addfile(info, io.BytesIO(b'#!'))
    with zipfile.ZipFile(wake, 'w') as bundle:
        bundle.writestr('vosk-en/README', 'x')
    site.files.update({'/engine.tar.gz': engine.getvalue(), '/vosk-en.zip': wake.getvalue(), '/o/r/resolve/main/m.gguf': b'model', '/health': b'ok'})
    catalog = {
        'engine': {'version': 'b1', 'url': site.url + '/engine.tar.gz', 'size': len(engine.getvalue()), 'sha256': sha(engine.getvalue())[1]},
        'wakeword': {'folder': 'vosk-en', 'url': site.url + '/vosk-en.zip', 'size': len(wake.getvalue()), 'md5': hashlib.md5(wake.getvalue()).hexdigest()},
        'huggingface': [site.url],
        'models': [{'id': 'm', 'label': 'M', 'description': '', 'repo': 'o/r', 'file': 'm.gguf', 'size': 5, 'sha256': sha(b'model')[1]}]}
    config = {'model': {'broker': {'a': 'local'}, 'local_runtime': {'model_path': '~/none/m.gguf', 'port': int(site.url.rsplit(':', 1)[1])}}}
    monkeypatch.setattr(launch_module.platform, 'machine', lambda: 'arm64')
    monkeypatch.setattr(launch_module.os, 'access', lambda p, _: str(p).startswith(str(tmp_path)) and launch_module.Path(p).exists())
    speech = tmp_path / '.cache/modelscope/hub/models/iic'
    runtime = {'status': 'idle'}

    def start_runtime():
        for name in SPEECH:
            (speech / name).mkdir(parents=True, exist_ok=True)
        runtime['status'] = 'ready'
    launcher = Launcher(tmp_path / '.kage', catalog, lambda: config,
                        lambda patch: config['model']['local_runtime'].update(patch['model']['local_runtime']),
                        FakeLlama(), start_runtime, lambda: runtime, home=tmp_path)
    launcher.config = config
    return launcher


def finished(launcher):
    for _ in range(300):
        state = launcher.state()
        if state['status'] != 'working':
            return state
        time.sleep(0.02)
    raise AssertionError(state)


def test_nothing_is_downloaded_before_the_user_agrees(fresh, site):
    state = fresh.launch()
    assert state['status'] == 'needs_download'
    assert [m['name'] for m in state['missing']] == ['模型运行程序', '对话模型 M', '唤醒词', '语音识别']
    assert site.asked == []


def test_one_button_from_nothing_to_ready(fresh, tmp_path):
    fresh.launch(download=True)
    assert finished(fresh)['status'] == 'ready', fresh.state()
    started = fresh._llama.started[0]
    assert started['binary_path'].endswith('engine/b1/llama-server') and started['model_path'].endswith('models/m/m.gguf')
    assert (tmp_path / '.vosk/vosk-en/README').exists()              # without it Kage would listen all the time
    assert not list((tmp_path / '.kage/cache').iterdir())
    assert fresh._missing() == []
    assert fresh.models()['models'][0]['active'] is True


def test_a_broken_download_is_an_error_that_can_be_retried(fresh, site):
    model = site.files.pop('/o/r/resolve/main/m.gguf')
    fresh.launch(download=True)
    assert '检查一下网络' in finished(fresh)['error']
    site.files['/o/r/resolve/main/m.gguf'] = model
    fresh.launch(download=True)
    assert finished(fresh)['status'] == 'ready'


def test_a_model_that_dies_is_reported(fresh):
    start = fresh._llama.start
    def dies(config):
        result = start(config)
        fresh._llama.running = False
        return result
    fresh._llama.start = dies
    fresh.launch(download=True)
    assert '对话模型打不开' in finished(fresh)['error']


def test_own_gguf_files_can_be_chosen(fresh, tmp_path):
    own = tmp_path / '.kage/models/mine.gguf'
    own.parent.mkdir(parents=True)
    own.write_bytes(b'x')
    assert [m['id'] for m in fresh.models()['models']] == ['m', 'file:mine.gguf']
    fresh.select('file:mine.gguf')
    finished(fresh)
    assert fresh.config['model']['local_runtime']['model_path'] == str(own)


def test_speech_and_memory_models_are_not_loaded_at_the_same_time():
    source = (launch_module.Path(launch_module.__file__).parent / 'server.py').read_text()
    assert source.index('self.ears = KageEars(') < source.index('name="memory-warmup"')
