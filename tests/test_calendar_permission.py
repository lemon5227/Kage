import json
import subprocess

import pytest

from core import calendar_brief


@pytest.mark.parametrize('waits', [False, True])
def test_without_permission_she_says_where_to_allow_it(tmp_path, monkeypatch, waits):
    def opened(command, **kwargs):
        if waits:
            raise subprocess.TimeoutExpired(command, 30)
        with open(command[command.index('--stdout') + 1], 'w') as out:
            json.dump({'ok': False, 'error': 'calendar access not granted'}, out)
    monkeypatch.setattr(calendar_brief, 'HELPER', tmp_path)
    monkeypatch.setattr(calendar_brief.subprocess, 'run', opened)
    with pytest.raises(RuntimeError, match='隐私与安全性'):
        calendar_brief.run_helper('reminders')
