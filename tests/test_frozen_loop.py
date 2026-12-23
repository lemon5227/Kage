"""Experiments run on a frozen loop; the app's loop can change without touching them."""
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[1]
APP = re.compile(r'(from|import) core\.(agentic_loop|prompt_builder|tool_visibility)\b')


def test_frozen_code_and_experiments_never_import_the_app_loop():
    files = [*(ROOT / 'core/evolution').rglob('*.py'), *(ROOT / 'scripts/experiments').rglob('*.py'),
             ROOT / 'core/computer_use/experiment.py', ROOT / 'core/computer_use/native_model.py']
    assert [str(f) for f in files if APP.search(f.read_text('utf-8'))] == []
