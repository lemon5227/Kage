import subprocess
import sys

SCRIPT = '''
import sys
from pathlib import Path
from core import run_log
run_log.start(Path(sys.argv[1]))
print("hello"); print("half", end=""); print(" line")
sys.stderr.write("a warning\\n")
if sys.argv[2] == "crash":
    import ctypes; ctypes.string_at(0)
'''


def run(folder, how='end'):
    return subprocess.run([sys.executable, '-c', SCRIPT, str(folder), how], capture_output=True, text=True)


def test_printed_lines_are_kept_and_still_reach_the_window(tmp_path):
    done = run(tmp_path)
    kept = (tmp_path / 'backend.log').read_text()
    assert 'hello' in done.stdout and 'a warning' in done.stderr
    assert [line[15:] for line in kept.splitlines()][1:] == ['hello', 'half line', 'a warning']
    assert (tmp_path / 'backend.log').stat().st_mode & 0o077 == 0


def test_a_native_crash_leaves_a_trace(tmp_path):
    assert run(tmp_path, 'crash').returncode != 0
    assert 'Segmentation fault' in (tmp_path / 'backend.log').read_text()


def test_a_large_log_is_put_aside(tmp_path):
    (tmp_path / 'backend.log').write_text('x' * 2_000_001)
    run(tmp_path)
    assert (tmp_path / 'backend.1.log').stat().st_size == 2_000_001
    assert (tmp_path / 'backend.log').stat().st_size < 1000
