"""Speed, memory and GPU load of a model on the Neural Engine (LiteRT-LM) or on llama.cpp, with the same Chinese requests.

  venv/bin/python ane_bench.py npu MODEL.litertlm OUT.json        (litert-lm-nightly + ai-edge-litert-sdk-apple-coreai-nightly)
  python ane_bench.py llama http://127.0.0.1:18081 OUT.json

One run at a time, and never while someone needs the computer: it stops itself when less than 10 % of the memory is free.
"""
import json
import os
import re
import statistics
import subprocess
import sys
import threading
import time
import urllib.request

SENTENCE = '第{}条：周{}下午{}点，项目组在{}号会议室讨论进度，记录人把结论写进共享文档。'
ASK = '\n\n用三句话概括上面的内容。'
SIZES = {'short': 0, 'middle': 25, 'long': 85}        # sentences before the question: about 20, 900 and 3000 tokens
SHORT = '冬天为什么容易犯困？用三句话回答。'


def prompt(size: str, run: int) -> str:
    rows = [SENTENCE.format(i + run * 100, '一二三四五'[i % 5], i % 5 + 1, i % 9 + 1) for i in range(SIZES[size])]
    return '\n'.join(rows) + ASK if rows else f'（{run}）{SHORT}'


class Watch(threading.Thread):
    """GPU load and free memory, twice a second."""

    def __init__(self):
        super().__init__(daemon=True)
        self.gpu, self.free, self.on = [], [], False

    def run(self):
        while True:
            out = subprocess.run(['ioreg', '-r', '-d', '1', '-c', 'IOAccelerator'], capture_output=True, text=True).stdout
            free = subprocess.run(['memory_pressure', '-Q'], capture_output=True, text=True).stdout
            left = int(re.search(r'(\d+)%', free)[1])
            if self.on:
                self.gpu.append(int(re.search(r'"Device Utilization %"=(\d+)', out)[1]))
            self.free.append(left)
            if left < 10:
                print('stopped: memory is short', left, flush=True)
                os._exit(3)
            time.sleep(0.5)


def footprint(pid: int) -> str:
    out = subprocess.run(['footprint', '-p', str(pid)], capture_output=True, text=True).stdout
    return ' | '.join(line.strip() for line in out.splitlines() if 'ootprint' in line)[:200]


def main() -> None:
    kind, where, out = sys.argv[1:4]
    watch = Watch()
    watch.start()
    result = {'kind': kind, 'model': os.path.basename(where)}
    started = time.monotonic()
    if kind == 'npu':
        import litert_lm
        engine = litert_lm.Engine(model_path=where, backend=litert_lm.Backend.NPU(), vision_backend=litert_lm.Backend.GPU(),
                                  audio_backend=litert_lm.Backend.CPU(), max_num_tokens=4096, cache_dir=os.path.dirname(where),
                                  enable_benchmark=True)
        pid = os.getpid()

        def ask(text):
            with engine.create_conversation(thinking_config=litert_lm.ThinkingConfig(enable_thinking=False),
                                            sampler_config=litert_lm.SamplerConfig(temperature=0.0, seed=1),
                                            max_output_tokens=100) as talk:
                answer = talk.send_message(text)
                b = talk.get_benchmark_info()
                return dict(read=b.last_prefill_token_count, read_s=b.last_prefill_tokens_per_second, wrote=b.last_decode_token_count,
                            write_s=b.last_decode_tokens_per_second, first=b.time_to_first_token_in_second, text=str(answer.contents))
    else:
        pid = int(subprocess.run(['pgrep', '-f', 'llama-server.*' + where.rsplit(':', 1)[1]], capture_output=True, text=True).stdout.split()[0])

        def ask(text):
            body = {'messages': [{'role': 'user', 'content': text}], 'max_tokens': 100, 'temperature': 0, 'cache_prompt': False,
                    'chat_template_kwargs': {'enable_thinking': False}}
            r = json.load(urllib.request.urlopen(urllib.request.Request(where + '/v1/chat/completions', json.dumps(body).encode(),
                                                                       {'Content-Type': 'application/json'}), timeout=120))
            t = r['timings']
            return dict(read=t['prompt_n'], read_s=t['prompt_per_second'], wrote=t['predicted_n'], write_s=t['predicted_per_second'],
                        first=t['prompt_ms'] / 1000, text=r['choices'][0]['message']['content'])
    result['load_s'] = round(time.monotonic() - started, 1)
    print('loaded', result['load_s'], footprint(pid), flush=True)
    ask('你好')
    for size in SIZES:
        watch.gpu, watch.on = [], True
        runs = [ask(prompt(size, i)) for i in range(3)]
        watch.on = False
        middle = {k: round(statistics.median(r[k] for r in runs), 2) for k in ('read', 'read_s', 'wrote', 'write_s', 'first')}
        result[size] = middle | {'gpu_percent': round(statistics.mean(watch.gpu or [0])), 'runs': runs}
        print(size, middle, 'gpu', result[size]['gpu_percent'], '|', runs[0]['text'][:70].replace('\n', ' '), flush=True)
    result['footprint'], result['least_free_percent'] = footprint(pid), min(watch.free)
    print(result['footprint'], 'least free %', min(watch.free), flush=True)
    json.dump(result, open(out, 'w'), ensure_ascii=False, indent=1)
    if kind == 'npu':
        engine.close() if hasattr(engine, 'close') else None


if __name__ == '__main__':
    main()
