"""Everything else: the model loop with tools, and the facts it needs beside the request."""
from __future__ import annotations

import asyncio
import logging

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
    return Reply(text, 'agentic_loop', tools, review=record if record and record.get('kind') == 'task' else None)


def describe(call: dict) -> str:
    """What is about to happen, in full: the user decides on this sentence."""
    name, a = call['name'], call.get('arguments') or {}
    if name == 'fs_trash':
        return f"要把 {a.get('path')} 移到废纸篓。"
    if name == 'exec':
        return f"要运行这条命令：{a.get('command')}\n"
    return f"要运行 {name}：{', '.join(f'{k}={v}' for k, v in a.items())}。"
