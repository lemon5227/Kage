"""One request, start to finish: a fixed order of checks, each of which may answer.

    waiting for a yes -> continuing the last answer -> correction -> undo -> clock, sums, volume and friends ->
    done twice before -> kind of request -> its skill -> the model loop

``handle_turn`` only decides and acts. Speaking, showing and logging happen once, in the server, from the Reply.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field, replace
import logging
import re
import time
from typing import Callable

from core import intent as intents
from core import quick_commands
from core.interaction_state import PendingConfirmTool, PendingVideoFollowup

logger = logging.getLogger(__name__)

YES = re.compile(r'(好的?|嗯+|对|是的?|行|可以|没错|ok|okay|yes)?[，, ]*(我?确认|确定|执行吧?|删吧|删掉吧|好的?|嗯+|对|是的?|行|可以|没错|ok|okay|yes)(了|吧|的|啊|呀|删除|执行)?', re.I)
NO = re.compile(r'(还是|先)?(取消|算了|不|不要|不用|不行|不可以|不删|别|别删|停|no|nope)(了|吧|啊|删了?|要了?|确认|执行)?', re.I)
CORRECTION = re.compile(r'^不(?:是|对)(?:这个)?\s*[，,]?\s*(?:我说的)?是\s*(.+)$')
UNDO = re.compile(r'(帮我|请)?(撤销|撤回|还原)(一下)?(上一步|刚才的?(操作)?|上次的?(操作)?|刚刚的?(操作)?)?(操作)?(吧|一下)?')
LONG = re.compile('整理桌面|整理下载|批量|归类')
TRIM = ' \t\n，,。.!！?？~～'


@dataclass(frozen=True)
class Turn:
    text: str
    id: str = ''
    emotion: str = 'neutral'
    history: list[dict] = field(default_factory=list)
    intent: intents.Intent | None = None
    on_text: Callable[[str], None] | None = None      # gets a talked answer piece by piece while it is written


@dataclass
class Reply:
    text: str
    path: str
    tools: list[dict] = field(default_factory=list)
    pending: object | None = None            # what the next "确认" or "打开" refers to
    review: dict | None = None               # trajectory record the user may grade
    background: str = ''                     # hand the request to the background lane under this task type
    timings: dict = field(default_factory=dict)


def answer_to_question(text: str) -> bool | None:
    """True for yes, False for no, None for anything else. The whole sentence must be the answer: "我不确认" is a no
    and "确认一下明天的会" is a new request."""
    s = str(text or '').strip(TRIM).removeprefix('我')
    if NO.fullmatch(s):
        return False
    return True if YES.fullmatch(s) else None


async def handle_turn(turn: Turn, app) -> Reply:
    from core import skills
    pending, app.session.pending_action = app.session.pending_action, None
    text = turn.text.strip()

    if isinstance(pending, PendingConfirmTool):
        said = answer_to_question(text)
        if said is False:
            return Reply('好，不做了。', 'pending_confirm_cancel')
        if said:
            return await _confirmed(pending, app)
    if isinstance(pending, PendingVideoFollowup):
        reply = await skills.video.follow_up(text, pending, app)
        if reply:
            reply.pending = pending
            return reply
        if answer_to_question(text) is False:
            return Reply('好，不找了。', 'video_followup_cancel')
    if len(text) <= 20:
        from core.skills.desktop import follow_up
        reply = await asyncio.to_thread(follow_up, text, app)
        if reply:
            return reply
    if pending is None and re.fullmatch('(我?确认|确定)[了吧]?', text.strip(TRIM)):
        return Reply('现在没有等你确认的事。', 'nothing_pending')

    if app.desktop is not None and app.desktop.recent():
        from core.computer_use.desktop_service import is_correction
        if is_correction(text):
            learned = await asyncio.to_thread(app.desktop.learn, text)
            return Reply(f"记住了，下次在{learned['app']}里照这样做：{learned['lesson']}" if learned.get('success')
                         else f"这次没能记下来：{learned.get('error')}", 'desktop_lesson')

    corrected = CORRECTION.match(text)
    if corrected:
        text = corrected[1].strip(TRIM)
        turn = replace(turn, text=text)
        if isinstance(pending, PendingVideoFollowup):
            reply = await skills.video.run(turn, app, pending.source, pending.sort)
            return reply or Reply('还是没找到，给我更完整的名字试试。', 'video_followup_retry')

    if UNDO.fullmatch(text.strip(TRIM)):
        return await _undo(app)
    reply = skills.instant.reply(text)
    if reply:
        return reply
    command = quick_commands.match(text)
    if command:
        done = await app.tools.execute('system_control', command)
        row = {'name': 'system_control', 'arguments': command, 'success': done.success, 'result': done.result,
               'error_type': done.error_type, 'error_message': done.error_message}
        return Reply(quick_commands.reply(command, done.success, done.result), 'command_fastpath', [row])

    reply = await skills.task.direct(text, app)
    if reply:
        return reply
    started = time.monotonic()
    turn = replace(turn, intent=await app.classify(text))
    timings = {'intent': turn.intent.name, 'intent_by': turn.intent.by, 'intent_ms': int((time.monotonic() - started) * 1000)}
    reply = await _by_skill(turn, app, skills)
    if reply is None and turn.intent.name == 'other' and LONG.search(text) and app.can_run_in_background:
        reply = Reply('这件事要一会儿，我在后台做，做完告诉你。', 'background_enqueue', background='multi_step_or_long_task')
    if reply is None:
        reply = await skills.task.run(turn, app)
    reply.timings = timings | reply.timings
    return reply


async def _by_skill(turn: Turn, app, skills) -> Reply | None:
    skill = skills.BY_INTENT.get(turn.intent.name)
    if skill is None and skills.video.wants(turn.text):
        skill = skills.video.run
    if skill is None:
        return None
    try:
        return await skill(turn, app)
    except Exception as exc:
        logger.warning('skill for %s failed', turn.intent.name, exc_info=True)
        if turn.intent.name == 'wechat_send':          # it may have been sent: say so, never do it twice
            return Reply(f'发消息时出错了，发没发出去要你在微信里看一眼：{exc}', 'wechat_send_error')
        return None


async def _confirmed(pending: PendingConfirmTool, app) -> Reply:
    async def yes(_name, _arguments) -> bool:
        return True
    done = await app.tools.execute(pending.name, dict(pending.arguments), require_confirmation=yes)
    row = {'name': pending.name, 'arguments': dict(pending.arguments), 'success': done.success, 'result': done.result,
           'error_type': done.error_type, 'error_message': done.error_message}
    from core.agentic_loop import reason
    failed = not done.success or done.outcome == 'no_results'
    text = f'没做成：{reason(row)}。' if failed else '做好了。' + ('要恢复就说“撤销”。' if pending.name.startswith('fs_') else '')
    return Reply(text, 'pending_confirm_execute', [row])


async def _undo(app) -> Reply:
    from core.agentic_loop import reason
    done = await app.tools.execute('fs_undo_last', {})
    row = {'name': 'fs_undo_last', 'arguments': {}, 'success': done.success, 'result': done.result,
           'error_type': done.error_type, 'error_message': done.error_message}
    return Reply('撤销好了。' if done.success and done.outcome != 'no_results' else f'没能撤销：{reason(row)}。', 'undo_fastpath', [row])
