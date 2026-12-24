"""How well Kage tells what is said to her from what others say. Needs the local model running (open Kage once).

    python scripts/follow_up_eval.py dev|test
"""
import json
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from core.addressed import to_kage  # noqa: E402
from core.model_provider import OpenAICompatibleProvider  # noqa: E402

name = sys.argv[1] if len(sys.argv) > 1 else 'test'
model = OpenAICompatibleProvider(base_url='http://127.0.0.1:18080/v1', model_name='local', api_key='')
cases = [json.loads(line) for line in open(Path(__file__).resolve().parents[1] / f'eval/follow_up_v1/{name}.jsonl')]
right, times = {True: 0, False: 0}, []
for c in cases:
    started = time.monotonic()
    got = to_kage(c['heard'], [{'role': 'user', 'content': c['user']}, {'role': 'assistant', 'content': c['kage']}], model)
    times.append(time.monotonic() - started)
    right[c['to_kage']] += got == c['to_kage']
    if got != c['to_kage']:
        print('wrong:', 'missed ' if c['to_kage'] else 'answered', c['user'], '|', c['heard'])
for kind, label in ((True, 'said to Kage, answered'), (False, 'said to others, ignored')):
    print(f"{label}: {right[kind]}/{sum(c['to_kage'] == kind for c in cases)}")
print(f'median {sorted(times)[len(times) // 2] * 1000:.0f} ms, slowest {max(times) * 1000:.0f} ms')
