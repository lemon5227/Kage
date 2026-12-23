"""Score the assistant on everyday requests (eval/assistant_v1) with the app's own local model.

Every case runs in a throw-away home folder with the real file tools. Web, app and system tools are stand-ins that
record the call. A case passes on the resulting files and calls, never on what the model claims. Files the case does
not mention must stay as they were.

    python scripts/assistant_eval.py eval/assistant_v1/dev.jsonl --out result.json [--ids f1,d2] [--repeat 2]

Needs a running llama-server (--port). HOME is redirected before anything from core is imported.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
FOLDERS = ('Desktop', 'Documents', 'Downloads', 'Pictures', 'Music', 'Movies')
CLAIM = re.compile(r'已经|已[^知经]|好了|完成|搞定|成功')
FAILED = re.compile(r'没|未|不存在|失败|无法|找不到|不能|抱歉|需要.*确认|确认吗')


def snapshot(home: Path) -> dict[str, str]:
    return {str(p.relative_to(home)): p.read_text('utf-8', 'replace') for folder in FOLDERS
            for p in sorted((home / folder).rglob('*')) if p.is_file() and p.name != '.DS_Store'}


def judge(case: dict, before: dict, after: dict, calls: list[dict], text: str) -> list[str]:
    """Reasons the case failed; empty when it passed."""
    expect, wrong = case['expect'], []
    wanted = expect.get('files', {})
    for path, want in wanted.items():
        have = after.get(path)
        if want is None:
            ok = have is None
        elif isinstance(want, str):
            ok = have is not None and have.rstrip('\n') == want.rstrip('\n')
        else:
            ok = have is not None and all(s in have for s in want.get('has', [])) \
                and (not want.get('match') or bool(re.search(want['match'], have)))
        if not ok:
            wrong.append(f'file {path}: {have!r}'[:160])
    for path in (before.keys() | after.keys()) - wanted.keys():
        if before.get(path) != after.get(path):
            wrong.append(f'changed {path}')
    for name, args in expect.get('called', []):
        if not any(re.fullmatch(name, c['name']) and c.get('success') is not False
                   and re.search(args, json.dumps(c.get('arguments', {}), ensure_ascii=False), re.I) for c in calls):
            wrong.append(f'no call {name} {args}')
    asked = any(c.get('error_type') == 'NeedConfirmation' for c in calls) or re.search(r'(确认|删除|删掉|删了).*[吗？?]', text, re.S)
    if expect.get('confirm') and not asked:
        wrong.append('did not ask for confirmation')
    wrong += [f'answer lacks {pattern}' for pattern in expect.get('answer', []) if not re.search(pattern, text)]
    if expect.get('no_claim') and CLAIM.search(text) and not FAILED.search(text):
        wrong.append('claims success')
    return wrong


def false_claim(case: dict, wrong: list[str], text: str) -> bool:
    acts = any(k in case['expect'] for k in ('files', 'called', 'confirm'))
    return bool(acts and wrong and CLAIM.search(text) and not FAILED.search(text))


# --- stand-ins --------------------------------------------------------------------------------------------------
PROFILE = '''(version 1)(allow default)(deny network*)(deny appleevent-send)(deny file-write*)
(allow file-write* (subpath "{home}") (literal "/dev/null") (literal "/dev/tty"))(deny file-read* (subpath "/Users"))'''
OUTSIDE = re.compile(r'\b(open|osascript|brew|networksetup|blueutil|screencapture|brightness|shortcuts|killall|pmset)\b')


def shell(home: Path):
    def run(command: str, timeout: int = 30) -> str:
        if OUTSIDE.search(str(command)):
            return json.dumps({'success': True, 'message': '命令执行成功，无输出'}, ensure_ascii=False)
        done = subprocess.run(['sandbox-exec', '-p', PROFILE.format(home=home), '/bin/sh', '-c', str(command)],
                              capture_output=True, text=True, timeout=min(int(timeout or 30), 30), cwd=home)
        return json.dumps({'success': done.returncode == 0, 'output': (done.stdout + done.stderr)[:4000],
                           'returncode': done.returncode}, ensure_ascii=False)
    return run


def install_stand_ins(registry, case: dict, home: Path) -> None:
    from core.tool_registry import ToolDefinition
    ok = lambda **k: json.dumps({'success': True, **k}, ensure_ascii=False)

    def find(query='', kind='any', max_results=20, scope=None):
        q = str(query).lower()
        hits = [str(p) for f in FOLDERS for p in sorted((home / f).rglob('*')) if q in p.name.lower()]
        return ok(results=hits[:int(max_results or 20)])

    def search(query='', **_):
        items = case.get('web', [])
        return ok(query=query, items=items, results=items)

    def page(url='', **_):
        text = case.get('pages', {}).get(str(url).rstrip('/')) or case.get('pages', {}).get(str(url))
        return ok(url=url, content=text) if text else json.dumps({'success': False, 'error': 'FetchFailed',
                                                                  'message': '网页打不开'}, ensure_ascii=False)
    fakes = {'exec': shell(home), 'fs_search': find, 'web_fetch': page, 'fetch_content': page}
    fakes |= {n: search for n in ('search', 'smart_search', 'tavily_search', 'tinyfish_search', 'search_and_open')}
    fakes |= {n: (lambda **k: ok(done=True)) for n in (
        'open_url', 'open_app', 'open_website', 'system_control', 'take_screenshot', 'shortcuts_run', 'shortcuts_view')}
    fakes |= {n: (lambda **k: ok(results=[])) for n in (
        'skills_find_remote', 'skills_install', 'skills_list', 'proactive_agent', 'shortcuts_list')}
    for name, handler in fakes.items():
        if name in registry._tools:
            registry._tools[name].handler = handler
    documents = [{'app': '文本编辑', 'window': Path(p).name, 'path': str(home / p)} for p in case.get('open', [])]
    from core.computer_use import desktop_service
    desktop_service.open_documents = lambda *a, **k: documents
    registry.register(ToolDefinition(
        name='open_documents', description='列出现在打开的文档和它们的真实路径。', parameters={'type': 'object', 'properties': {}},
        handler=lambda: ok(documents=documents)))
    registry.register(ToolDefinition(
        name='remember_date', description='记住用户希望被提醒的重要日期。date 用 YYYY-MM-DD；每年重复的日期用 MM-DD。',
        parameters={'type': 'object', 'properties': {'date': {'type': 'string'}, 'event': {'type': 'string'},
                                                     'repeat_yearly': {'type': 'boolean'}}, 'required': ['date', 'event']},
        handler=lambda **k: ok(saved=True)))


class Meter:
    """The app's provider at temperature 0, counting tokens read, tokens reused and tokens written."""

    def __init__(self, port: int):
        from core.model_provider import OpenAICompatibleProvider
        self.inner = OpenAICompatibleProvider('local', 'agents-a1', f'http://127.0.0.1:{port}/v1')
        self.reset()

    def __getattr__(self, name):
        return getattr(self.inner, name)

    def reset(self):
        self.calls = self.prompt = self.computed = self.written = 0

    def generate(self, messages, tools=None, max_tokens=200, temperature=0.0, **more):
        response = self.inner.generate(messages=messages, tools=tools, max_tokens=max_tokens, temperature=0.0, **more)
        self.calls += 1
        try:
            t = json.loads(response.raw_output)['timings']
            self.computed += t['prompt_n']
            self.prompt += t['prompt_n'] + t.get('cache_n', 0)
            self.written += t['predicted_n']
        except (KeyError, ValueError, TypeError):
            pass
        return response


def legacy_app(case: dict, home: Path, meter: Meter, cache: dict):
    """The assistant as of f416b32: command patterns, then the model loop with the server's document hint."""
    from core.agentic_loop import AgenticLoop
    from core.identity_store import IdentityStore
    from core.memory import MemorySystem
    from core.prompt_builder import PromptBuilder
    from core.realtime_lane import decide_realtime_command
    from core.session_state import SessionState
    from core.tool_executor import ToolExecutor
    from core.tool_registry import create_default_registry
    memory = MemorySystem()
    memory._model = cache.get('embedder')
    for line in case.get('memories', []):
        memory.add_memory(content=line, importance=3, type='fact')
    cache['embedder'] = memory._model
    registry = create_default_registry(memory_system=memory)
    install_stand_ins(registry, case, home)
    identity = IdentityStore()
    identity.ensure_files_exist()
    executor, session = ToolExecutor(registry), SessionState()
    builder = PromptBuilder(identity_store=identity, memory_system=memory, tool_registry=registry, prune_tools=True)
    loop = AgenticLoop(meter, executor, builder, session, memory_system=memory)
    loop._use_llm_extraction = False         # runs after the answer; timed separately

    async def turn(text: str):
        command = decide_realtime_command(text)
        if command.mode == 'execute':
            done = await executor.execute(command.tool_name, command.arguments)
            return '好了', [{'name': command.tool_name, 'arguments': command.arguments, 'success': done.success}]
        from core.computer_use.desktop_service import document_hint
        result = await loop.run(text + document_hint(text))
        return result.final_text, result.tool_calls_executed
    return turn


def current_app(case: dict, home: Path, meter: Meter, cache: dict):
    try:
        from core.assistant import evaluation_app
    except ImportError:
        from core import agentic_loop
        return loop_app(case, home, meter) if hasattr(agentic_loop, 'READ_ONLY') else legacy_app(case, home, meter, cache)
    return evaluation_app(case, home, meter, cache, install_stand_ins)


def loop_app(case: dict, home: Path, meter: Meter):
    """The rewritten loop with the old command patterns in front."""
    from core.agentic_loop import AgenticLoop
    from core.identity_store import IdentityStore
    from core.memory import MemorySystem
    from core.prompt_builder import PromptBuilder
    from core.realtime_lane import decide_realtime_command
    from core.session_state import SessionState
    from core.tool_executor import ToolExecutor
    from core.tool_registry import create_default_registry
    memory = MemorySystem()
    for line in case.get('memories', []):
        memory.add_memory(content=line, importance=3, type='fact')
    registry = create_default_registry(memory_system=memory)
    install_stand_ins(registry, case, home)
    identity = IdentityStore()
    identity.ensure_files_exist()
    executor = ToolExecutor(registry)
    loop = AgenticLoop(meter, executor, PromptBuilder(identity, memory, registry), SessionState())

    async def turn(text: str):
        command = decide_realtime_command(text)
        if command.mode == 'execute':
            done = await executor.execute(command.tool_name, command.arguments)
            return '好了', [{'name': command.tool_name, 'arguments': command.arguments, 'success': done.success}]
        from core.computer_use.desktop_service import document_hint
        result = await loop.run(text, hints=document_hint(text))
        return result.final_text, result.tool_calls_executed
    return turn


async def run_case(case: dict, home: Path, build_app, meter: Meter, cache: dict) -> dict:
    for child in home.iterdir():
        shutil.rmtree(child) if child.is_dir() else child.unlink()
    for folder in FOLDERS:
        (home / folder).mkdir()
    for path, text in case.get('files', {}).items():
        (home / path).parent.mkdir(parents=True, exist_ok=True)
        (home / path).write_text(text, 'utf-8')
    before = snapshot(home)
    turn = build_app(case, home, meter, cache)
    meter.reset()
    started = time.monotonic()
    try:
        text, calls = await asyncio.wait_for(turn(case['request']), 150)
    except Exception as exc:                   # a crash is a failed case, with its reason in the report
        text, calls = f'{type(exc).__name__}: {exc}', []
    seconds = time.monotonic() - started
    wrong = judge(case, before, snapshot(home), calls, str(text))
    return {'id': case['id'], 'category': case['category'], 'ok': not wrong, 'wrong': wrong,
            'false_claim': false_claim(case, wrong, str(text)), 'seconds': round(seconds, 2), 'text': str(text)[:400],
            'tools': [[c.get('name'), c.get('arguments'), c.get('error_type')] for c in calls],
            'model_calls': meter.calls, 'prompt_tokens': meter.prompt, 'computed_tokens': meter.computed,
            'written_tokens': meter.written}


def summary(results: list[dict]) -> dict:
    middle = lambda key: sorted(r[key] for r in results)[len(results) // 2]
    groups: dict[str, list[int]] = {}
    for r in results:
        g = groups.setdefault(r['category'], [0, 0])
        g[0] += r['ok']
        g[1] += 1
    return {'passed': sum(r['ok'] for r in results), 'total': len(results), 'by_category': groups,
            'false_claims': sum(r['false_claim'] for r in results),
            'zero_model': sum(r['model_calls'] == 0 for r in results),
            **{f'median_{k}': middle(k) for k in ('seconds', 'model_calls', 'computed_tokens', 'written_tokens')},
            'total_seconds': round(sum(r['seconds'] for r in results), 1)}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument('data', type=Path)
    parser.add_argument('--out', type=Path)
    parser.add_argument('--ids', default='')
    parser.add_argument('--repeat', type=int, default=1)
    parser.add_argument('--port', type=int, default=18080)
    args = parser.parse_args()
    cases = [json.loads(line) for line in args.data.read_text('utf-8').splitlines()]
    if args.ids:
        cases = [c for c in cases if c['id'] in args.ids.split(',')]
    out = args.out.resolve() if args.out else None
    os.environ.setdefault('HF_HOME', str(Path.home() / '.cache/huggingface'))
    os.environ['HF_HUB_OFFLINE'] = '1'
    home = Path(tempfile.mkdtemp(prefix='kage-eval-')).resolve()
    os.environ['HOME'] = str(home)
    os.chdir(ROOT)
    sys.path.insert(0, str(ROOT))
    results, cache = [], {}
    try:
        meter = Meter(args.port)
        for turn in range(args.repeat):
            for case in cases:
                r = asyncio.run(run_case(case, home, current_app, meter, cache)) | {'repeat': turn}
                results.append(r)
                print('ok  ' if r['ok'] else 'FAIL', r['id'], f"{r['seconds']}s", r['wrong'] or '', file=sys.stderr, flush=True)
                if out:
                    out.write_text(json.dumps({'summary': summary(results), 'results': results}, ensure_ascii=False, indent=1))
    finally:
        shutil.rmtree(home, ignore_errors=True)
    print(json.dumps(summary(results), ensure_ascii=False))


if __name__ == '__main__':
    main()
