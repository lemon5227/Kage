"""One button from a fresh Mac to a talking Kage: install what is missing, load the model, start listening.

Nothing is downloaded before the user has seen the size and agreed (`download=True`).
"""
from __future__ import annotations

import json
import logging
import os
from pathlib import Path
import platform
import shutil
import tarfile
import threading
import time
import urllib.error
import urllib.request
import zipfile

from core.downloads import Cancelled, DownloadError, fetch, gb

logger = logging.getLogger(__name__)
SPEECH = {          # what core/ears.py loads, as ModelScope stores it; it downloads these by itself on first start
    'speech_seaco_paraformer_large_asr_nat-zh-cn-16k-common-vocab8404-pytorch': 999_000_000,
    'speech_fsmn_vad_zh-cn-16k-common-pytorch': 4_100_000,
    'punc_ct-transformer_cn-en-common-vocab471067-large': 1_187_000_000,
    'emotion2vec_plus_large': 1_962_000_000,
}
MODEL_LOAD_S, RUNTIME_START_S = 180, 300


class Launcher:
    """`start_runtime()` begins the slow start in the background; `runtime_state()` reports it."""

    def __init__(self, user_dir, catalog, load_config, save_config, runtime, start_runtime, runtime_state,
                 home=None):
        self.user_dir, self.home = Path(user_dir), Path(home or Path.home())
        self.catalog = catalog
        self._load_config, self._save_config = load_config, save_config
        self._llama, self._start_runtime, self._runtime_state = runtime, start_runtime, runtime_state
        self._lock = threading.Lock()
        self._cancel = threading.Event()
        self._state = {'status': 'idle', 'step': None, 'done': 0, 'total': 0, 'can_cancel': False, 'error': None}

    # -- what is there

    def state(self) -> dict:
        state = dict(self._state)
        if state['status'] == 'idle' and self._runtime_state().get('status') == 'ready' and self._llama.is_running():
            state['status'] = 'ready'
        if state['status'] == 'ready' and self._local() and not self._llama.is_running():
            state.update(status='error', error='对话模型停了。点启动重新打开。')
        if state['status'] in ('idle', 'error'):
            state['missing'] = [{'name': name, 'size': size} for name, size, _ in self._missing()]
        return state

    def models(self) -> dict:
        """Every model the user can pick: the catalog plus any .gguf already in the models folder."""
        active = self._active_path()
        found, known = {p.name: p for p in self._files()}, set()
        out = []
        for entry in self.catalog['models']:
            known.add(entry['file'])
            path = found.get(entry['file'])
            out.append({'id': entry['id'], 'label': entry['label'], 'description': entry['description'],
                        'size': entry['size'], 'installed': path is not None,
                        'active': path is not None and path == active, 'downloadable': True})
        for name, path in sorted(found.items()):
            if name not in known:
                out.append({'id': f'file:{name}', 'label': path.stem, 'description': '你自己放进来的模型',
                            'size': path.stat().st_size, 'installed': True, 'active': path == active,
                            'downloadable': False})
        return {'models': out, 'folder': str(self.user_dir / 'models')}

    # -- actions

    def launch(self, download=False) -> dict:
        missing = self._missing()
        if missing and not download:
            return {**self.state(), 'status': 'needs_download'}
        return self._begin(lambda: self._launch(missing))

    def select(self, model_id: str, download=False) -> dict:
        """Use another model. If Kage is running, the model is swapped in place."""
        entry = next((m for m in self.models()['models'] if m['id'] == model_id), None)
        if entry is None:
            raise DownloadError('找不到这个模型')
        if not entry['installed'] and not download:
            return {**self.state(), 'status': 'needs_download', 'missing': [{'name': entry['label'], 'size': entry['size']}]}
        running = self._llama.is_running()

        def work():
            if not entry['installed']:
                self._get_model(next(m for m in self.catalog['models'] if m['id'] == model_id))
            name = model_id.removeprefix('file:') if model_id.startswith('file:') else next(
                m['file'] for m in self.catalog['models'] if m['id'] == model_id)
            self._use(next(p for p in self._files() if p.name == name))
            if running:
                self._load_model(restart=True)
            return 'ready' if running else 'idle'
        return self._begin(work)

    def cancel(self) -> dict:
        self._cancel.set()
        return self.state()

    # -- steps

    def _begin(self, work) -> dict:
        with self._lock:
            if self._state['status'] == 'working':
                return self.state()
            self._cancel.clear()
            self._state = {'status': 'working', 'step': '准备中', 'done': 0, 'total': 0, 'can_cancel': False, 'error': None}
        threading.Thread(target=self._run, args=(work,), daemon=True, name='launch').start()
        return self.state()

    def _run(self, work) -> None:
        try:
            self._state = {**self._state, 'status': work() or 'ready', 'step': None}
        except Cancelled:
            self._state = {'status': 'idle', 'step': None, 'done': 0, 'total': 0, 'can_cancel': False, 'error': None}
        except DownloadError as error:
            self._state = {**self._state, 'status': 'error', 'error': str(error)}
        except Exception as error:
            logger.exception('launch failed')
            self._state = {**self._state, 'status': 'error', 'error': '启动时出错了，再试一次。原因写在“日志”里。'}

    def _step(self, text, done=0, total=0, can_cancel=False) -> None:
        self._state = {**self._state, 'step': text, 'done': done, 'total': total, 'can_cancel': can_cancel}

    def _launch(self, missing) -> str:
        for name, _, install in missing:
            if install:
                install()
        if self._local():
            self._load_model()
        speech = self._speech_missing()
        text = '下载语音识别' if speech else '准备听和说，大约一分钟'
        self._step(text, 0, speech)
        before = self._speech_bytes()
        self._start_runtime()
        deadline = time.monotonic() + RUNTIME_START_S
        done = 0
        while True:
            state = self._runtime_state()
            if state.get('status') == 'ready':
                return 'ready'
            if state.get('status') == 'error':
                raise RuntimeError(state.get('error') or 'unknown')
            if speech:
                now = min(speech, max(0, self._speech_bytes() - before))
                if now > done:
                    done, deadline = now, time.monotonic() + RUNTIME_START_S     # slow is fine, stuck is not
                    self._step(text, done, speech)
            if time.monotonic() > deadline:
                raise DownloadError('等了很久还没启动好。到“日志”里看看卡在哪，或者停止后重试。')
            time.sleep(0.5)

    def _load_model(self, restart=False) -> None:
        self._step('载入对话模型', can_cancel=True)
        path = self._active_path()
        config = {**self._load_config()['model'].get('local_runtime', {}), 'model_path': str(path)}
        if restart or self._llama.is_running() and self._llama.status().get('model_path') != str(path):
            config['force_restart'] = True
        engine = self._engine()
        if engine:
            config['binary_path'] = str(engine)
        result = self._llama.start(config)
        if not result.ok:
            raise RuntimeError(result.payload.get('error') or 'llama-server')
        url = f"http://{config.get('host') or '127.0.0.1'}:{config.get('port') or 18080}/health"
        deadline = time.monotonic() + MODEL_LOAD_S
        while time.monotonic() < deadline:
            if self._cancel.is_set():
                self._llama.stop()
                raise Cancelled
            if not self._llama.is_running():        # checked first: another program may answer on this port
                raise DownloadError('对话模型打不开。可能是内存不够，或者端口被别的程序占了，详情看 ~/.kage/llama-server.log')
            try:
                with urllib.request.urlopen(url, timeout=2) as reply:
                    if reply.status == 200:
                        return
            except (urllib.error.URLError, OSError):
                pass
            time.sleep(0.4)
        raise DownloadError('对话模型载入太久，可能是内存不够。关掉几个程序再试，或者换小一点的模型。')

    def _missing(self) -> list:
        """(name, bytes, how to install) for everything a start still needs."""
        out = []
        if self._local():
            if self._engine() is None:
                out.append(('模型运行程序', self.catalog['engine']['size'], self._get_engine))
            if self._active_path() is None:
                entry = self._wanted_model()
                out.append((f"对话模型 {entry['label']}", entry['size'], lambda: self._get_model(entry, use=True)))
        wake = self.catalog['wakeword']
        if not (self.home / '.vosk' / wake['folder']).is_dir():
            out.append(('唤醒词', wake['size'], self._get_wakeword))
        if speech := self._speech_missing():
            out.append(('语音识别', speech, None))       # fetched by the speech library while it starts
        return out

    def _local(self) -> bool:
        return 'local' in self._load_config()['model'].get('broker', {}).values()

    # -- engine

    def _engine(self) -> Path | None:
        config = self._load_config()['model'].get('local_runtime', {})
        installed = self.user_dir / 'engine' / self.catalog['engine']['version'] / 'llama-server'
        for candidate in (config.get('binary_path'), installed, shutil.which('llama-server'),
                          '/opt/homebrew/bin/llama-server'):
            if candidate and os.access(candidate, os.X_OK):
                return Path(candidate)
        return None

    def _get_engine(self) -> None:
        if platform.machine() != 'arm64':
            raise DownloadError('本地模型只支持 Apple 芯片的 Mac')
        spec = self.catalog['engine']
        archive = self._download('下载模型运行程序', [spec['url']], self.user_dir / 'cache' / Path(spec['url']).name,
                                 spec['size'], ('sha256', spec['sha256']))
        folder = self.user_dir / 'engine' / spec['version']
        with _staging(folder) as staging:
            with tarfile.open(archive) as tar:
                tar.extractall(staging / 'x', filter='data')
            binary = next(staging.glob('x/**/llama-server'), None)
            if binary is None:
                raise DownloadError('模型运行程序的安装包不对')
            binary.chmod(0o755)
            shutil.move(str(binary.parent), str(folder))        # the libraries sit next to the program
        archive.unlink()

    # -- model

    def _files(self) -> list[Path]:
        paths = [p for p in (self.user_dir / 'models').glob('**/*.gguf') if 'mmproj' not in p.name]
        configured = self._configured_path()
        if configured and configured.is_file() and configured not in paths:
            paths.append(configured)
        return paths

    def _configured_path(self) -> Path | None:
        path = self._load_config()['model'].get('local_runtime', {}).get('model_path')
        return Path(path).expanduser() if path else None

    def _active_path(self) -> Path | None:
        path = self._configured_path()
        return path if path and path.is_file() else None

    def _wanted_model(self) -> dict:
        path = self._configured_path()
        return next((m for m in self.catalog['models'] if path and m['file'] == path.name), self.catalog['models'][0])

    def _get_model(self, entry, use=False) -> None:
        path = self.user_dir / 'models' / entry['id'] / entry['file']
        urls = [f"{base}/{entry['repo']}/resolve/main/{entry['file']}" for base in self.catalog['huggingface']]
        self._download(f"下载 {entry['label']}", urls, path, entry['size'], ('sha256', entry['sha256']))
        if use:
            self._use(path)

    def _use(self, path: Path) -> None:
        entry = next((m for m in self.catalog['models'] if m['file'] == path.name), None)
        self._save_config({'model': {'path': entry['repo'] if entry else path.name, 'local_runtime': {
            'model_path': str(path), 'model_name': entry['id'] if entry else path.stem}}})

    # -- speech

    def _get_wakeword(self) -> None:
        spec = self.catalog['wakeword']
        archive = self._download('下载唤醒词', [spec['url']], self.user_dir / 'cache' / Path(spec['url']).name,
                                 spec['size'], ('md5', spec['md5']))
        folder = self.home / '.vosk' / spec['folder']
        with _staging(folder) as staging:
            with zipfile.ZipFile(archive) as bundle:
                bundle.extractall(staging)
            shutil.move(str(staging / spec['folder']), str(folder))
        archive.unlink()

    def _speech_folder(self) -> Path:
        return self.home / '.cache/modelscope/hub/models/iic'

    def _speech_missing(self) -> int:
        return sum(size for name, size in SPEECH.items() if not (self._speech_folder() / name).is_dir())

    def _speech_bytes(self) -> int:
        total = 0
        for root, _, files in os.walk(self.home / '.cache/modelscope'):
            for name in files:
                try:
                    total += os.lstat(os.path.join(root, name)).st_size
                except OSError:
                    pass            # a temporary file that was just renamed
        return total

    def _download(self, text, urls, target, size, digest) -> Path:
        self._step(text, 0, size, can_cancel=True)
        return fetch(urls, target, size, digest, progress=lambda done: self._step(text, done, size, can_cancel=True),
                     cancelled=self._cancel.is_set)


class _staging:
    """A scratch folder next to `folder`, so a half-unpacked archive is never mistaken for a finished one."""

    def __init__(self, folder: Path):
        self.folder, self.path = folder, folder.with_name(folder.name + '.unpacking')

    def __enter__(self) -> Path:
        shutil.rmtree(self.path, ignore_errors=True)
        self.path.mkdir(parents=True)
        return self.path

    def __exit__(self, *_):
        shutil.rmtree(self.path, ignore_errors=True)


def load_catalog(path) -> dict:
    return json.loads(Path(path).read_text())


__all__ = ['Launcher', 'DownloadError', 'load_catalog', 'gb']
