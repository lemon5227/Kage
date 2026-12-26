"""What does Kage remember from everyday requests? (eval/facts_v1, with the app's own local model)

    python scripts/facts_eval.py [--port 18080] [--data eval/facts_v1/turns.jsonl]

Needs a running llama-server. HOME is redirected; nothing is written to the user's memory.
"""
import argparse
import json
import os
from pathlib import Path
import re
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
parser = argparse.ArgumentParser()
parser.add_argument('--port', type=int, default=18080)
parser.add_argument('--data', default='eval/facts_v1/turns.jsonl')
args = parser.parse_args()
turns = [json.loads(line) for line in open(args.data, encoding='utf-8')]
os.environ['HOME'] = tempfile.mkdtemp(prefix='kage-facts-')

from core.facts import FactQueue  # noqa: E402
from core.memory import MemorySystem  # noqa: E402
from core.model_provider import OpenAICompatibleProvider  # noqa: E402

model = OpenAICompatibleProvider('', base_url=f'http://127.0.0.1:{args.port}/v1', model_name='local')
memory = MemorySystem()
queue = FactQueue(memory)
for turn in turns:
    queue.note(turn['user'], turn['reply'])
while queue.waiting():
    before = queue.waiting()
    queue.drain(model)
    if queue.waiting() == before:
        sys.exit('the model does not answer')
kept = [entry['content'] for entry in memory.get_entries(limit=1000)[0]]
wanted = [turn for turn in turns if turn['fact']]
missed = [turn['user'] for turn in wanted if not any(re.search(turn['fact'], text) for text in kept)]
junk = [text for text in kept if not any(re.search(turn['fact'], text) for turn in wanted)]
print(json.dumps({'facts': len(wanted), 'found': len(wanted) - len(missed), 'missed': missed, 'junk': junk, 'kept': kept},
                 ensure_ascii=False, indent=1))
