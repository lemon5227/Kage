"""The desktop app starts the backend with Python 3.11; newer-only syntax makes every message fail there."""
import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
HOME = Path(os.environ['KAGE_TEST_REAL_HOME'])            # conftest points HOME at an empty folder
CANDIDATES = [HOME / 'miniconda3/envs/Kage/bin/python', HOME / 'anaconda3/envs/Kage/bin/python']
CHECK = """
import sys
for f in sys.argv[1:]:
    try: compile(open(f, encoding='utf-8').read(), f, 'exec')
    except SyntaxError as e: print(f, e.lineno, e.msg)
"""


def test_backend_parses_on_the_apps_python():
    python = next((str(p) for p in CANDIDATES if p.exists()), None) or shutil.which('python3.11')
    if python is None:
        pytest.skip('no Python 3.11 here')
    files = [str(ROOT / 'main.py'), *map(str, (ROOT / 'core').rglob('*.py'))]
    out = subprocess.run([python, '-W', 'ignore', '-c', CHECK, *files], capture_output=True, text=True)
    assert out.returncode == 0, out.stderr
    assert out.stdout == ''
