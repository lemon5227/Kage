"""The volume commands must be ones macOS accepts, and a failure is told in words a person understands."""
import json
import shutil
import subprocess

import pytest

from core import system_control as sc


@pytest.mark.skipif(not shutil.which("osacompile"), reason="needs macOS")
@pytest.mark.parametrize("action,value", [("mute", None), ("unmute", None), ("up", None), ("down", None), ("set", "30")])
def test_macos_accepts_the_volume_command(monkeypatch, tmp_path, action, value):
    scripts = []
    monkeypatch.delenv("KAGE_BENCH_TEXT_ONLY", raising=False)
    monkeypatch.setattr(sc, "_osascript", lambda script, *a, **k: scripts.append(script) or (0, "30,true", ""))
    sc.system_control("volume", action, value)
    done = subprocess.run(["osacompile", "-o", str(tmp_path / "volume.scpt"), "-e", scripts[0]], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr


def test_a_failed_volume_change_does_not_read_out_the_script_error(monkeypatch):
    monkeypatch.delenv("KAGE_BENCH_TEXT_ONLY", raising=False)
    monkeypatch.setattr(sc, "_osascript", lambda *a, **k: (1, "", "132:136: syntax error: (-2741)"))
    answer = json.loads(sc.system_control("volume", "mute"))
    assert not answer["success"] and "syntax" not in answer["message"]
    assert "syntax error" in answer["data"]["error"]
