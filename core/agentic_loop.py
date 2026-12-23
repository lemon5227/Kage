"""The model loop: ask, run the tools it calls, add the results, ask again until it answers.

One prompt is built per request and only ever appended to, so each step costs the model just the new text. There is one
kind of second chance (a call that could not be read, or a claim of work with no call behind it) and one kind of
honesty check (nothing that failed is reported as done).
"""
from __future__ import annotations

import asyncio
from collections import OrderedDict
from dataclasses import dataclass, field
import json
import logging
import re
import uuid

from core import tool_catalog
from core.model_provider import ModelCallLimitExceeded
from core.response_sanitizer import sanitize_for_speech_text, strip_reasoning_artifacts
from core.tool_executor import render_history_line
from core.trace import Span, log

logger = logging.getLogger(__name__)

READ_ONLY = frozenset({'fs_list', 'fs_search', 'doc_read', 'open_documents', 'search', 'web_fetch', 'memory_search',
                       'more_tools', 'opencli_read'})
RESULT_CHARS = 4000                 # about 1500 tokens of mixed text
CLAIM = re.compile(r'(已经?|都)[^，。！？]{0,14}(好|完|了|成功)|搞定|完成了|成功[^，。]{0,8}了')
ADMITS = re.compile(r'没能|没有|没找|未能|未找|失败|不存在|无法|找不到|打不开|不能|不行|没成|出错|抱歉')
SPOKEN_CALL = re.compile(r'<tool_call>|<function=|"name"\s*:\s*"\w+"\s*,\s*"arguments"')
UNREADABLE = '（系统：上一次的工具调用格式不对，没有执行。请重新调用，参数写成完整的 JSON。）'
NOT_DONE = '（系统：你还没有调用任何工具，事情没有做。需要动手就现在调用工具；不需要就照实回答。）'


@dataclass
class LoopResult:
    final_text: str
    emotion: str = 'neutral'
    tool_calls_executed: list[dict] = field(default_factory=list)
    steps: int = 0
    stop_reason: str = 'model_returned'


def clip(text: str, limit: int = RESULT_CHARS) -> str:
    if len(text) <= limit:
        return text
    return f'{text[:limit * 2 // 3]}\n…（中间省略 {len(text) - limit} 个字）…\n{text[-limit // 3:]}'


def reason(call: dict) -> str:
    """Why a tool failed, in words fit for the user."""
    text = str(call.get('error_message') or '').strip()
    if not text:
        try:
            payload = json.loads(call.get('result') or '')
            text = str(payload.get('message') or payload.get('output') or payload.get('error') or '')
        except (ValueError, AttributeError):
            text = str(call.get('result') or '')
    return ' '.join(text.split())[:120] or '工具没有说明原因'


class AgenticLoop:
    MAX_STEPS = 8
    MAX_TOKENS = 1000

    def __init__(self, model_provider, tool_executor, prompt_builder, session_manager):
        self.model, self.tools, self.prompt, self.session = model_provider, tool_executor, prompt_builder, session_manager
        # request -> (answer, the messages really exchanged). Sending them again next turn keeps the model's cache
        # valid and lets it see what it did ("再移回去").
        self._exchanges: OrderedDict[str, tuple[str, list[dict]]] = OrderedDict()

    def create_isolated_runner(self, session_manager=None, model_provider=None, tool_executor=None) -> 'AgenticLoop':
        """The same assistant with its own conversation: background jobs, practice, a teacher's redo."""
        from core.prompt_builder import PromptBuilder
        from core.session_state import SessionState
        p, tools = self.prompt, tool_executor or getattr(self.tools, 'quiet', self.tools)
        return AgenticLoop(
            model_provider or self.model, tools,
            PromptBuilder(p.identity, p.memory, getattr(tools, 'registry', p.registry), p.profile,
                          {'recall_enabled': p.recall_enabled}),
            session_manager if session_manager is not None else SessionState())

    # --- one request ----------------------------------------------------------------------------------------------
    async def run(self, user_input: str, current_emotion: str = 'neutral', experience: str = '', hints: str = '') -> LoopResult:
        request = str(user_input or '').strip()
        if not request:
            return LoopResult('没听清，可以再说一遍吗？', stop_reason='empty_input')
        span = Span('loop', 'run', user_len=len(request))
        done: list[dict] = []
        messages, tools = self.prompt.build(request, self._history(), current_emotion,
                                            hints='\n'.join(h for h in (hints.strip(), str(experience or '').strip()) if h))
        start = len(messages) - 1
        step, text, stop, corrected = 0, '', 'step_limit', False
        try:
            for step in range(1, self.MAX_STEPS + 1):
                response = await asyncio.to_thread(self.model.generate, messages=list(messages), tools=tools,
                                                   max_tokens=self.MAX_TOKENS, temperature=0.2)
                text = strip_reasoning_artifacts(response.text)
                error = getattr(response, 'error', None)
                unreadable = str(error or '').startswith('InvalidToolArguments') \
                    or not response.tool_calls and bool(SPOKEN_CALL.search(response.text or ''))
                if error and not unreadable:
                    text, stop = '模型这会儿没有回应，这件事还没做完。', 'model_error'
                    break
                claims = not response.tool_calls and not done and CLAIM.search(text) and self._asks_for_action(request)
                if unreadable or claims:
                    if corrected:
                        text = '这件事我没做成：没能正确调用工具。' if unreadable or claims else text
                        stop = 'no_valid_call'
                        break
                    corrected = True
                    messages += [{'role': 'assistant', 'content': text or '（空）'},
                                 {'role': 'user', 'content': UNREADABLE if unreadable else NOT_DONE}]
                    continue
                if not response.tool_calls:
                    stop = 'model_returned'
                    break
                rows, stop_now = await self._execute(response.tool_calls, done)
                for row in rows:
                    row['step'] = step
                done += rows
                messages += self._exchange(response.text, rows)
                if stop_now:
                    text, stop = '', stop_now
                    break
        except ModelCallLimitExceeded:
            stop = 'call_limit'
        text = self._final(sanitize_for_speech_text(text) if len(text) < 600 else text, done, stop)
        messages.append({'role': 'assistant', 'content': text})
        self._remember(request, text, messages[start:])
        span.end(steps=step, tools=len(done), stop=stop)
        return LoopResult(text, 'sad' if self._unresolved(done) else 'neutral', done, step, stop)

    @staticmethod
    def _asks_for_action(request: str) -> bool:
        return bool(re.search(r'移|放到|放进|改|写|建|删|加|存|打开|关|调|截|发|整理|合并|复制|提醒|记住|播放|撤销|下载', request))

    # --- tools ----------------------------------------------------------------------------------------------------
    async def _execute(self, calls: list[dict], done: list[dict]) -> tuple[list[dict], str]:
        """Run the calls of one step. Returns their rows and why to stop, if anything says so."""
        calls = [tool_catalog.unwrap(str(c.get('name') or ''), c.get('arguments') or {}) for c in calls]
        if len(calls) > 1 and all(name in READ_ONLY for name, _ in calls):
            return list(await asyncio.gather(*(self._run_tool(n, a) for n, a in calls))), ''
        rows = []
        for name, arguments in calls:
            row = await self._run_tool(name, arguments)
            rows.append(row)
            if row['error_type'] == 'NeedConfirmation':
                return rows, 'needs_confirmation'
            if not row['success'] and any(not r['success'] and (r['name'], r['arguments']) == (row['name'], row['arguments'])
                                          for r in done):
                return rows, 'same_failure_twice'
        return rows, ''

    async def _run_tool(self, name: str, arguments: dict) -> dict:
        log('loop', 'tool.call', name=name)
        if name == 'more_tools':
            return self._row(name, arguments, True, tool_catalog.find(self.prompt.registry, str(arguments.get('query') or '')))
        r = await self.tools.execute(name, arguments)
        success, outcome = bool(r.success), getattr(r, 'outcome', None)
        if outcome == 'no_results' and name not in READ_ONLY:          # an action that found nothing to act on
            success, outcome = False, 'rejected'
        return self._row(name, arguments, success, str(r.result or ''), outcome,
                         getattr(r, 'error_type', None), getattr(r, 'error_message', None),
                         getattr(r, 'tool_reported_success', None))

    @staticmethod
    def _row(name, arguments, success, result, outcome=None, error_type=None, error_message=None, reported=None) -> dict:
        return {'name': name, 'arguments': arguments, 'success': success, 'result': result,
                'outcome': outcome or ('ok' if success else 'error'), 'error_type': error_type,
                'error_message': error_message, 'tool_reported_success': reported}

    @staticmethod
    def _exchange(said: str, rows: list[dict]) -> list[dict]:
        ids = ['call_' + uuid.uuid4().hex[:12] for _ in rows]
        return [{'role': 'assistant', 'content': strip_reasoning_artifacts(said), 'tool_calls': [
            {'id': i, 'type': 'function', 'function': {'name': r['name'], 'arguments': json.dumps(r['arguments'], ensure_ascii=False)}}
            for i, r in zip(ids, rows)]}] + [
            {'role': 'tool', 'tool_call_id': i, 'content': clip(render_history_line(
                r['name'], r['success'], r['result'], r['error_type'], r['error_message'], r['outcome']))}
            for i, r in zip(ids, rows)]

    # --- the answer -----------------------------------------------------------------------------------------------
    @staticmethod
    def _unresolved(done: list[dict]) -> dict | None:
        """The latest failure that no later step made up for. Two moves in one step, one failed: still a failure."""
        failed = next((r for r in reversed(done) if not r['success']), None)
        if failed and not any(r['success'] and r['step'] > failed['step'] for r in done):
            return failed
        return None

    def _final(self, text: str, done: list[dict], stop: str) -> str:
        failed = self._unresolved(done)
        if stop == 'needs_confirmation':
            return str(failed.get('error_message') or '这个操作需要你确认。')
        if failed and (not text.strip() or not ADMITS.search(text)):
            return f'这件事没做成：{reason(failed)}。'.replace('。。', '。')
        if text.strip():
            return text
        if stop in ('step_limit', 'call_limit'):
            return f'做了 {len(done)} 步还没做完，先停在这里。要我接着做吗？'
        return '做好了。' if done else '我这次没想出回答，可以换个说法再问一次吗？'

    # --- conversation ---------------------------------------------------------------------------------------------
    def _remember(self, request: str, answer: str, messages: list[dict]) -> None:
        self._exchanges[request] = (answer, messages)
        self._exchanges.move_to_end(request)
        while len(self._exchanges) > 12:
            self._exchanges.popitem(last=False)

    def _history(self) -> list[dict]:
        """The session's turns, with the full exchange wherever this loop produced the turn."""
        turns = [{'role': t['role'], 'content': t['content']} for t in self.session.get_history() or []]
        out, i = [], 0
        while i < len(turns):
            answer, exchange = self._exchanges.get(turns[i]['content'].strip(), ('', None))
            if exchange and turns[i]['role'] == 'user' and i + 1 < len(turns) and turns[i + 1]['content'].startswith(answer.strip()):
                out += exchange
                i += 2
            else:
                out.append(turns[i])
                i += 1
        return out
