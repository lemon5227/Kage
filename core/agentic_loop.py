"""The model loop: ask, run the tools it calls, add the results, ask again until it answers.

One prompt is built per request and only ever appended to, so each step costs the model just the new text. There is one
kind of second chance (a call that could not be read, or a claim of work with no call behind it) and one kind of
honesty check (nothing that failed is reported as done).
"""
from __future__ import annotations

import asyncio
from collections import deque
from dataclasses import dataclass, field
import json
import logging
import re
import uuid
import zlib

from core import tool_catalog
from core.model_provider import ModelCallLimitExceeded
from core.network import OFFLINE
from core.response_sanitizer import sanitize_for_speech_text, strip_reasoning_artifacts
from core.tool_executor import render_history_line
from core.trace import Span, log

logger = logging.getLogger(__name__)

READ_ONLY = frozenset({'fs_list', 'fs_search', 'doc_read', 'open_documents', 'search', 'web_fetch', 'memory_search',
                       'more_tools', 'opencli_read'})
RESULT_CHARS = 4000                 # about 1500 tokens of mixed text
KEPT_CHARS = 300                    # of each argument and result, in the conversation file
CLAIM = re.compile(r'(已经?|都)[^，。！？]{0,14}(好|完|了|成功)|搞定|完成了|成功[^，。]{0,8}了')
ADMITS = re.compile(r'没能|没有(找到|成功|这个|权限|移|改|写|执行|做|打开)|没找|没移|没改|没写|没做|未能|未找|失败|不存在|无法|找不到|打不开|没成|出错')
# Any change told as past, however far the words are apart: "已找到……，并移动到归档文件夹". Asked only when nothing was changed.
CHANGED = re.compile(r'已[^。！？\n]*(移|搬|挪|放[到进入]|复制|拷|删|清空|改[名成为好]|修改|写[入进好到]|保存|存[到入进]|新建|创建|建好|打开|关[闭掉]|'
                     r'调[高低大小到]|发[送给出]|添加|加[到入上进]|合并|整理|撤销|设置|下载)')
FOR_YOU = re.compile(r'已经?(为|帮|给|替)(你|您)')               # said of work, whatever words the wish was put in
SPOKEN_CALL = re.compile(r'<tool_call>|<function=|"name"\s*:\s*"\w+"\s*,\s*"arguments"')
UNREADABLE = '（系统：上一次的工具调用格式不对，没有执行。请重新调用，参数写成完整的 JSON。）'
NOT_DONE = '（系统：你还没有做成任何改动，事情没有做。需要动手就现在调用工具；不需要就照实回答。）'


MORE = re.compile('然后|接着|顺便|另外|以及|并|再|和|跟|都|全部|所有|[，,、；;]')


@dataclass
class LoopResult:
    final_text: str
    emotion: str = 'neutral'
    tool_calls_executed: list[dict] = field(default_factory=list)
    steps: int = 0
    stop_reason: str = 'model_returned'
    paused: Task | None = None          # waiting for the user's yes; ``resume`` goes on from here


@dataclass
class Task:
    """One request on its way: the prompt so far, what was done, and at a question what is asked and what comes after."""
    request: str
    messages: list[dict]
    start: int                          # where this request begins in messages
    done: list[dict] = field(default_factory=list)
    step: int = 0
    corrected: bool = False
    said: str = ''                      # the model's words with the calls of the paused step
    rows: list[dict] = field(default_factory=list)
    asked: list[dict] = field(default_factory=list)
    later: list[tuple[str, dict]] = field(default_factory=list)

    @property
    def more(self) -> bool:
        """Whether the request may hold more than the calls the user is asked about."""
        return bool(self.later) or any(r['name'] == 'exec' for r in self.asked) or bool(MORE.search(self.request))


def clip(text: str, limit: int = RESULT_CHARS) -> str:
    if len(text) <= limit:
        return text
    return f'{text[:limit * 2 // 3]}\n…（中间省略 {len(text) - limit} 个字）…\n{text[-limit // 3:]}'


def kept(rows: list[dict]) -> list[dict]:
    """What the conversation file keeps of a turn's tool calls: enough for the model to see what was done."""
    return [{'name': r['name'], 'success': bool(r.get('success')), 'result': clip(str(r.get('result') or ''), KEPT_CHARS),
             'arguments': {k: clip(v, KEPT_CHARS) if isinstance(v, str) else v for k, v in (r.get('arguments') or {}).items()},
             'outcome': r.get('outcome'), 'error_type': r.get('error_type'), 'error_message': r.get('error_message')}
            for r in rows or []]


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
        # (request, answer, the messages really exchanged). Sending them again next turn keeps the model's cache
        # valid and lets it see what it did ("再移回去").
        self._exchanges: deque[tuple[str, str, list[dict]]] = deque(maxlen=30)      # as many turns as the history holds
        self.history = session_manager.get_history          # the assistant leaves mail and WeChat out when a cloud model reads it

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
        messages, _ = built = self.prompt.build(request, self._history(), current_emotion,
                                                hints='\n'.join(h for h in (hints.strip(), str(experience or '').strip()) if h))
        return await self._drive(Task(request, messages, len(messages) - 1), built[1])

    async def resume(self, task: Task, confirmed: list[dict]) -> LoopResult:
        """Go on after the user's yes: ``confirmed`` are the rows of the calls that were asked about."""
        rows, stop, asked, later = await self._execute(task.later, task.done, unwrapped=True)
        return await self._drive(task, self.prompt.prefix()[1],
                                 (task.said, task.rows + confirmed + rows, stop, asked, later))

    async def _drive(self, task: Task, tools: list[dict], ready: tuple | None = None) -> LoopResult:
        span = Span('loop', 'run', user_len=len(task.request))
        messages, done, text, stop, paused = task.messages, task.done, '', 'step_limit', None
        try:
            while ready or task.step < self.MAX_STEPS:
                if ready is None:
                    task.step += 1
                    response = await asyncio.to_thread(self.model.generate, messages=list(messages), tools=tools,
                                                       max_tokens=self.MAX_TOKENS, temperature=0.2)
                    text = strip_reasoning_artifacts(response.text)
                    error = getattr(response, 'error', None)
                    unreadable = str(error or '').startswith('InvalidToolArguments') \
                        or not response.tool_calls and bool(SPOKEN_CALL.search(response.text or ''))
                    too_long = str(error or '').startswith('ContextTooLong')
                    if too_long and task.start > 1:                # the talk before this request makes room for it
                        del messages[1:task.start]
                        task.start = 1
                        continue
                    if too_long:
                        text, stop = '这件事要看的内容太多，我一次装不下，还没做完。分成几步跟我说吧。', 'model_error'
                        break
                    if error and not unreadable:
                        text, stop = '模型这会儿没有回应，这件事还没做完。', 'model_error'
                        break
                    if unreadable or not response.tool_calls and self._claims(task, text):
                        if task.corrected and not done and task.start > 1:
                            # Old talk shows work as words only ("移好了") and gets copied: this request alone, afresh.
                            messages[:] = [messages[0], messages[task.start]]
                            task.start = 1
                            continue
                        if task.corrected:
                            text = '' if self._unresolved(done) else '这件事我没做成：没能正确调用工具。'     # '': say why it failed
                            stop = 'no_valid_call'
                            break
                        task.corrected = True
                        messages += [{'role': 'assistant', 'content': text or '（空）'},
                                     {'role': 'user', 'content': UNREADABLE if unreadable else NOT_DONE}]
                        continue
                    if not response.tool_calls:
                        stop = 'model_returned'
                        break
                    ready = (response.text, *await self._execute(response.tool_calls, done))
                said, rows, stop_now, asked, later = ready
                ready = None
                for row in rows + asked:
                    row['step'] = task.step
                if asked:                                          # the prompt goes on only after the answer
                    task.said, task.rows, task.asked, task.later = said, rows, asked, later
                    text, stop, paused = '', 'needs_confirmation', task
                    break
                done += rows
                messages += self._exchange(said, rows)
                if all(r['error_type'] == 'Offline' for r in done):
                    stop_now = 'offline'                           # nothing the model tries next can help
                if stop_now:
                    text, stop = '', stop_now
                    break
        except ModelCallLimitExceeded:
            stop = 'call_limit'
        shown = done + (task.rows + task.asked if paused else [])
        text = self._final(sanitize_for_speech_text(text) if len(text) < 600 else text, shown, stop)
        self._remember(task.request, text, messages[task.start:] + [{'role': 'assistant', 'content': text}])
        span.end(steps=task.step, tools=len(shown), stop=stop)
        return LoopResult(text, 'sad' if self._unresolved(shown) else 'neutral', shown, task.step, stop, paused)

    def _claims(self, task: Task, text: str) -> bool:
        """It says the work is done, though nothing that changes anything has worked."""
        worked = [r['name'] for r in task.done if r['success']]
        if FOR_YOU.search(text) and not worked:
            return True
        return bool(CLAIM.search(text) or CHANGED.search(text) and not ADMITS.search(text)) and self._asks_for_action(task.request) and all(name in READ_ONLY for name in worked)

    @staticmethod
    def _asks_for_action(request: str) -> bool:
        if re.search('吗|没有|了没|多少|哪', request) and not re.search('能|可以|帮|把', request):
            return False                                           # "报告写完了吗" asks, it does not order
        return bool(re.search(r'移|放到|放进|改|写|建|删|加|存|打开|关|调|截|发|整理|合并|复制|提醒|记住|播放|撤销|下载', request))

    # --- tools ----------------------------------------------------------------------------------------------------
    async def _execute(self, calls: list, done: list[dict], unwrapped: bool = False) -> tuple[list[dict], str, list[dict], list]:
        """Run the calls of one step: (their rows, why to stop, calls that wait for a yes, calls after those)."""
        if not unwrapped:
            calls = [tool_catalog.unwrap(str(c.get('name') or ''), c.get('arguments') or {}) for c in calls]
        if len(calls) > 1 and all(name in READ_ONLY for name, _ in calls):
            return list(await asyncio.gather(*(self._run_tool(n, a) for n, a in calls))), '', [], []
        rows, asked = [], []
        for i, (name, arguments) in enumerate(calls):
            if asked and not name == asked[0]['name'] == 'fs_trash':        # several deletions are one question
                return rows, '', asked, list(calls[i:])
            row = await self._run_tool(name, arguments)            # without a yes these only answer "needs one"
            if row['error_type'] == 'NeedConfirmation':
                asked.append(row)
                continue
            rows.append(row)
            if not row['success'] and any(not r['success'] and (r['name'], r['arguments']) == (row['name'], row['arguments'])
                                          for r in done):
                return rows, 'same_failure_twice', [], []
        return rows, '', asked, []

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
    def _exchange(said: str, rows: list[dict], ids: list[str] | None = None) -> list[dict]:
        ids = ids or ['call_' + uuid.uuid4().hex[:12] for _ in rows]
        return [{'role': 'assistant', 'content': strip_reasoning_artifacts(said), 'tool_calls': [
            {'id': i, 'type': 'function', 'function': {'name': r['name'], 'arguments': json.dumps(r['arguments'], ensure_ascii=False)}}
            for i, r in zip(ids, rows)]}] + [
            {'role': 'tool', 'tool_call_id': i, 'content': clip(render_history_line(
                r['name'], r['success'], r['result'], r['error_type'], r['error_message'],
                r['outcome'] or ('ok' if r['success'] else 'error')))}
            for i, r in zip(ids, rows)]

    # --- the answer -----------------------------------------------------------------------------------------------
    @staticmethod
    def _unresolved(done: list[dict]) -> dict | None:
        """The latest failure that nothing later made up for. Looking around does not make up for a failed action, and of
        two moves in one step, one failed, it is still a failure."""
        for failed in (r for r in reversed(done) if not r['success']):
            if not any(r['success'] and r['step'] > failed['step']
                       and (r['name'] not in READ_ONLY or failed['name'] in READ_ONLY) for r in done):
                return failed
        return None

    def _final(self, text: str, done: list[dict], stop: str) -> str:
        failed = self._unresolved(done)
        if stop == 'needs_confirmation':
            return str(failed.get('error_message') or '这个操作需要你确认。')
        if stop == 'offline':
            return OFFLINE
        worked = any(r['success'] and r['name'] not in READ_ONLY for r in done)
        if failed and (not ADMITS.search(text) or CLAIM.search(text) and not worked):
            return f'这件事没做成：{reason(failed)}。'.replace('。。', '。')
        if text.strip():
            return text
        if stop in ('step_limit', 'call_limit'):
            return f'做了 {len(done)} 步还没做完，先停在这里。要我接着做吗？'
        return '做好了。' if done else '我这次没想出回答，可以换个说法再问一次吗？'

    # --- conversation ---------------------------------------------------------------------------------------------
    def _remember(self, request: str, answer: str, messages: list[dict]) -> None:
        self._exchanges.append((request.strip(), answer.strip(), messages))

    def _history(self) -> list[dict]:
        """The session's turns, with the full exchange wherever this loop produced the turn, else with the tool calls
        kept in the file. Turns told as words only ("移好了") teach the model to talk instead of calling a tool."""
        turns = self.history() or []
        exact, before = {}, len(self._exchanges)            # turn -> its exchange, the latest turns first: the same
        for i in range(len(turns) - 2, -1, -1):             # request twice must not change what the first one looked like
            if turns[i]['role'] != 'user':
                continue
            said, answered = turns[i]['content'].strip(), turns[i + 1]['content']
            found = next((n for n in range(before - 1, -1, -1)
                          if self._exchanges[n][0] == said and answered.startswith(self._exchanges[n][1])), None)
            if found is not None:
                exact[i], before = self._exchanges[found][2], found
        out, i = [], 0
        while i < len(turns):
            if i in exact:
                out += exact[i]
                i += 2
                continue
            rows = [r for r in turns[i].get('tools') or [] if self.prompt.registry.has_tool(r['name'])]
            if rows:
                out += self._exchange('', rows, [f"call_{zlib.crc32(turns[i]['content'].encode()):08x}{n}" for n in range(len(rows))])
            out.append({'role': turns[i]['role'], 'content': turns[i]['content']})
            i += 1
        return out
