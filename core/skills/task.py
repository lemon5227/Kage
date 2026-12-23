"""Everything else: the model loop with tools, and the facts it needs beside the request."""
from __future__ import annotations

import asyncio
import logging
import os

from core.activity_log import FAILURE_FOLLOW_UP, classify
from core.interaction_state import make_pending_confirm_tool
from core.turn import Reply

logger = logging.getLogger(__name__)


def _facts(text: str) -> tuple[str, list[str]]:
    """Commands of a named website, real paths of named or open documents, and which files may be edited."""
    hints, scope = [], []
    try:
        from core.tools.opencli_tool import site_hint
        hints.append(site_hint(text))
    except Exception:
        logger.debug('no website commands', exc_info=True)
    from core.computer_use import desktop_service
    try:
        hints.append(desktop_service.document_hint(text))
        scope, _ = desktop_service.document_scope(text)
        if not scope and '打开的' in text:
            documents = desktop_service.open_documents()
            scope = [documents[0]['path']] if len(documents) == 1 else []
    except Exception:
        logger.warning('document lookup failed', exc_info=True)
    return '\n'.join(h.strip() for h in hints if h), scope


async def direct(text: str, app) -> Reply | None:
    """A kind of request done twice before (core.direct_steps): its tools straight away, no model."""
    from core.agentic_loop import reason
    from core.tools.file_ops import set_doc_scope
    found = app.direct.match(text) if app.direct is not None else None
    if not found:
        return None
    step, calls = found
    editing = any(name.startswith('doc_') for name, _ in calls)
    if editing and app.doc_scope:
        set_doc_scope((await asyncio.to_thread(_facts, text))[1])
    done = []
    try:
        for name, arguments in calls:
            r = await app.tools.execute(name, arguments)
            done.append({'name': name, 'arguments': arguments, 'success': r.success and r.outcome != 'no_results',
                         'result': r.result, 'error_type': r.error_type, 'error_message': r.error_message})
            if not done[-1]['success']:
                app.direct.drop(step)
                if len(done) == 1:
                    return None                            # nothing has changed yet: the model may do it another way
                return Reply(f'前 {len(done) - 1} 步做好了，后面没做成：{reason(done[-1])}。', 'direct_step', done)
    finally:
        if editing and app.doc_scope:
            set_doc_scope([])
    return Reply('做好了：' + '；'.join(said(row) for row in done) + '。', 'direct_step', done)


def said(call: dict) -> str:
    a, name = call['arguments'], call['name']
    short = lambda path: os.path.basename(str(path or '').rstrip('/'))
    return {'fs_move': lambda: f"{short(a.get('src'))} 移到了 {short(a.get('dest_dir'))}",
            'fs_rename': lambda: f"{short(a.get('path'))} 改名为 {a.get('new_name')}",
            'fs_write': lambda: f"写好了 {short(a.get('path'))}",
            'doc_replace': lambda: f"把“{a.get('old')}”改成了“{a.get('new')}”",
            'doc_append_lines': lambda: f"加到了 {short(a.get('path'))}",
            'open_app': lambda: f"打开了 {a.get('app_name')}",
            'open_url': lambda: '打开了网页'}.get(name, lambda: '调好了')()


async def run(turn, app) -> Reply:
    from core.tools.file_ops import set_doc_scope
    hints, scope = await asyncio.to_thread(_facts, turn.text)
    if app.doc_scope:
        set_doc_scope(scope)
    recorder = app.trajectories
    if recorder is not None:
        recorder.begin(turn.id, turn.text)
    experience, result, record = '', None, None
    try:
        experience = await app.earlier_experience(turn.text)
        result = await app.loop.run(turn.text, turn.emotion, experience=experience, hints=hints)
    finally:
        if app.doc_scope:
            set_doc_scope([])
        if recorder is not None:
            try:
                record = recorder.finish(result.final_text if result else '', result.tool_calls_executed if result else [])
            except Exception:
                logger.warning('trajectory record failed', exc_info=True)
    tools, text = result.tool_calls_executed, result.final_text
    asked = next((t for t in tools if t.get('error_type') == 'NeedConfirmation'), None)
    if asked:
        return Reply(f"{describe(asked)}确认就说“确认”，不要就说“取消”。", 'need_confirmation', tools,
                     pending=make_pending_confirm_tool(asked['name'], asked['arguments']))
    if classify('agentic_loop', text, tools)[0] == 'failed':
        text = f'{text}\n{FAILURE_FOLLOW_UP}'
    elif app.direct is not None:
        await asyncio.to_thread(app.direct.note, turn.text, tools)
    return Reply(text, 'agentic_loop', tools, review=record if record and record.get('kind') == 'task' else None)


def describe(call: dict) -> str:
    """What is about to happen, in full: the user decides on this sentence."""
    name, a = call['name'], call.get('arguments') or {}
    if name == 'fs_trash':
        return f"要把 {a.get('path')} 移到废纸篓。"
    if name == 'exec':
        return f"要运行这条命令：{a.get('command')}\n"
    return f"要运行 {name}：{', '.join(f'{k}={v}' for k, v in a.items())}。"
