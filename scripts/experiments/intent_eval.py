"""D7: intent routing on eval/intent_v1: patterns, the local model, and (with --cloud) the cloud decision model.

  python scripts/experiments/intent_eval.py eval/intent_v1/dev.jsonl [--cloud] [--url http://127.0.0.1:18080] [--out OUT.json]

--cloud spends from the shared budget (core/evolution/teacher_budget.py). A cloud answer below the threshold counts as
"other", as in the app.
"""
import argparse
import json
from pathlib import Path
import statistics
import sys
import time
from types import SimpleNamespace
import urllib.request

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from core import intent as intents  # noqa: E402


class LocalModel:
    def __init__(self, url: str):
        self.url = url

    def generate(self, messages, max_tokens, temperature):
        body = {'messages': messages, 'max_tokens': max_tokens, 'temperature': temperature, 'cache_prompt': True,
                'chat_template_kwargs': {'enable_thinking': False}}
        request = urllib.request.Request(self.url + '/v1/chat/completions', json.dumps(body).encode(),
                                         {'Content-Type': 'application/json'})
        with urllib.request.urlopen(request, timeout=60) as response:
            return SimpleNamespace(text=json.load(response)['choices'][0]['message']['content'], error=None)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument('data')
    ap.add_argument('--cloud', action='store_true')
    ap.add_argument('--url', default='http://127.0.0.1:18080')
    ap.add_argument('--threshold', type=float, default=0.8)
    ap.add_argument('--out')
    args = ap.parse_args()
    rows = [json.loads(line) for line in open(args.data, encoding='utf-8') if line.strip()]
    model = LocalModel(args.url)
    ways = {'rules': intents.rules, 'local': lambda text: intents.local(text, model)}
    if args.cloud:
        ways['cloud'] = intents.cloud
    for name, ask in ways.items():
        seconds, right = [], 0
        for row in rows:
            started = time.monotonic()
            found = ask(row['text'])
            seconds.append(time.monotonic() - started)
            row[name] = found.name if found and found.confidence >= (args.threshold if name == 'cloud' else 0) else 'other'
            right += row[name] == row['intent']
        print(f'{name:6s} {right}/{len(rows)}  median {statistics.median(seconds) * 1000:.0f} ms, max {max(seconds) * 1000:.0f} ms')
    for row in rows:
        if any(row[name] != row['intent'] for name in list(ways)[1:]):
            print(f"  {row['text'][:30]:32s} want {row['intent']:13s} " + '  '.join(f'{n}={row[n]}' for n in ways))
    if args.out:
        Path(args.out).write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding='utf-8')


if __name__ == '__main__':
    main()
