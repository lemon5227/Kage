"""One request, start to finish: a fixed order of checks, each of which may answer.

    waiting for a yes -> continuing the last answer -> correction -> undo -> clock, sums, volume and friends ->
    a file request that says everything -> done twice before -> kind of request -> its skill -> the model loop

``handle_turn`` only decides and acts. Speaking, showing and logging happen once, in the server, from the Reply.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field, replace
import json
import logging
import re
import time
from typing import Callable

from core import intent as intents
from core import quick_commands
from core.interaction_state import PendingConfirmTool, PendingVideoFollowup

logger = logging.getLogger(__name__)

# Spelled out, because filler sounds alike: "对了", "行了", "好了" and a bare "嗯" are not a yes to a deletion.
_YES = r'(我?确认(删除|执行|发送)?|我?确定(删除|执行)?|执行吧?|删吧|删掉吧|删了吧|好(的|吧|啊|呀)?|对(的|啊|呀)?|是(的|啊)?|行(吧|啊|的)?|可以(的|啊|呀|吧)?|没错|ok|okay|yes)'
YES = re.compile(f'((嗯+|{_YES})[，,、 ]*)?{_YES}', re.I)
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
    private: bool = False                    # holds mail or WeChat content, or an answer drawn from it


PRIVATE = frozenset({'mail_fastpath', 'wechat_fastpath', 'wechat_send', 'wechat_send_error'})
FROM_THE_CONVERSATION = frozenset({'agentic_loop', 'chat_direct', 'need_confirmation', 'pending_confirm_execute'})


def answer_to_question(text: str) -> bool | None:
    """True for yes, False for no, None for anything else. The whole sentence must be the answer: "我不确认" is a no
    and "确认一下明天的会" is a new request."""
    s = str(text or '').strip(TRIM).removeprefix('我')
    if NO.fullmatch(s):
        return False
    return True if YES.fullmatch(s) else None


# --- "那后天呢": the day or the place changes, the question stays --------------------------------------------------
TOPIC_S = 180
SHORT = re.compile('(那|那么)?(?P<rest>.{1,10}?)呢')
DAYS = re.compile(intents.DAY_.removesuffix('*').replace('|的)', ')'))
ABOUT = {'weather': '天气', 'calendar': '日程'}


def _day_and_place(text: str) -> tuple[str, str] | None:
    """What "后天上海" names; None when there is anything else in it."""
    import jieba.posseg
    day = ''.join(m[0] for m in DAYS.finditer(text))
    place = DAYS.sub('', text).strip('的 ')
    if place and not (any(kind == 'ns' for _, kind in jieba.posseg.cut(place)) or len(place) > 3 and intents.is_place(place)):
        return None                                      # "小王" is tagged as a name too, but nobody asks for his weather
    return day, place


def continued(text: str, app) -> tuple[str, str] | None:
    """(kind of request, the whole question) when `text` only changes the day or place of the last one."""
    short, topic = SHORT.fullmatch(text.strip(TRIM)), getattr(app, 'topic', None)
    if not short or not topic or time.monotonic() - topic[2] > TOPIC_S:
        return None
    named = _day_and_place(short['rest'])
    if not named or named[1] and topic[0] == 'calendar':
        return None
    from core.weather_text import city_of
    before = topic[1]
    day = named[0] or ''.join(m[0] for m in DAYS.finditer(before))
    place = named[1] or (city_of(before, default='') if topic[0] == 'weather' else '')
    return topic[0], f'{day}{place}的{ABOUT[topic[0]]}'


def keep_topic(app, kind: str, text: str) -> None:
    app.topic = (kind, text, time.monotonic()) if kind in ABOUT else None


async def handle_turn(turn: Turn, app) -> Reply:
    reply = await _handle(turn, app)
    reply.private = reply.path in PRIVATE or reply.path in FROM_THE_CONVERSATION and app.saw_private()
    return reply


async def _handle(turn: Turn, app) -> Reply:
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
    from core import wechat_sender
    if len(text) <= 20 or wechat_sender.wants_text():
        from core.skills.desktop import follow_up
        reply = await asyncio.to_thread(follow_up, text, app)
        if reply:
            return reply
    wechat_sender.drop_draft()                    # another request: a later "对" must not send it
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
        if '撤回' in text and wechat_sender.just_talked():
            return Reply('微信消息我撤不回，要你在微信里长按那条消息撤回（两分钟内）。', 'undo_fastpath')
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

    more = continued(text, app)
    app.topic = None
    reply = None if more else await skills.files.run(text, app) or await skills.task.direct(text, app)
    if reply:
        return reply
    started = time.monotonic()
    if more:
        turn = replace(turn, text=more[1], intent=intents.Intent(more[0], by='continued'))
    else:
        turn = replace(turn, intent=await app.classify(text))
    keep_topic(app, turn.intent.name, turn.text)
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
    from core import skills
    from core.agentic_loop import reason

    async def yes(_name, _arguments) -> bool:
        return True
    rows = []
    for name, arguments in pending.calls:
        done = await app.tools.execute(name, arguments, require_confirmation=yes)
        rows.append({'name': name, 'arguments': arguments, 'success': done.success and done.outcome != 'no_results',
                     'result': done.result, 'outcome': done.outcome, 'error_type': done.error_type,
                     'error_message': done.error_message})
    worked, failed = [r for r in rows if r['success']], [r for r in rows if not r['success']]
    text = ''.join([f"{'；'.join(map(skills.task.said, worked))}。" if worked else '',
                    *(f'没做成：{reason(r)}。' for r in failed)])
    if worked and any(r['name'].startswith('fs_') for r in worked):
        text += '要恢复就说“撤销”。'
    if pending.task is not None and pending.task.more and not failed:
        return await skills.task.resume(pending.task, rows, text, app)
    return Reply(text, 'pending_confirm_execute', rows)


async def _undo(app) -> Reply:
    from core.agentic_loop import reason
    done = await app.tools.execute('fs_undo_last', {'within_hours': 24})
    row = {'name': 'fs_undo_last', 'arguments': {}, 'success': done.success, 'result': done.result,
           'error_type': done.error_type, 'error_message': done.error_message}
    if not done.success or done.outcome == 'no_results':
        return Reply(f'没能撤销：{reason(row)}。', 'undo_fastpath', [row])
    try:
        what = json.loads(done.result).get('message') or ''
    except (ValueError, AttributeError):
        what = ''
    return Reply('撤销好了' + (f'：{what}。' if what else '。'), 'undo_fastpath', [row])
