import fcntl
import os
import subprocess
import threading
import time

import pytest

import main
from core.local_model_runtime import LocalModelRuntime


@pytest.fixture
def lock(tmp_path, monkeypatch):
    monkeypatch.setenv('HOME', str(tmp_path))
    os.makedirs(tmp_path / '.kage/run')
    held = open(tmp_path / '.kage/run/server.lock', 'a+')
    fcntl.flock(held, fcntl.LOCK_EX)
    return held


def test_a_backend_waits_for_the_one_that_is_closing(lock):
    threading.Timer(0.5, lock.close).start()
    main._single_instance().close()


def test_a_second_kage_still_gives_up(lock, monkeypatch):
    monkeypatch.setattr(main, 'CLOSING_S', 1)
    with pytest.raises(SystemExit):
        main._single_instance()


def test_a_model_server_that_ended_is_not_waited_for(tmp_path, monkeypatch):
    server = subprocess.Popen(['/bin/sleep', '60'])
    os.makedirs(tmp_path / 'run')
    (tmp_path / 'run/llama-server.pid').write_text(str(server.pid))
    monkeypatch.setattr('core.local_model_runtime.subprocess.run',
                        lambda *a, **k: subprocess.CompletedProcess(a, 0, 'llama-server', ''))
    started = time.monotonic()
    LocalModelRuntime(str(tmp_path), lambda _: None).stop_orphan()
    assert time.monotonic() - started < 2
