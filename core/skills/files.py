"""A file request that says everything itself (core.plain_files): done without a model."""
from __future__ import annotations

import asyncio
from contextlib import nullcontext

from core import folder_access, plain_files
from core.interaction_state import make_pending_confirm_tool
from core.turn import Reply


async def run(text: str, app) -> Reply | None:
    from core.agentic_loop import reason
    from core.skills.task import describe
    from core.tools.file_ops import only_for
    if not plain_files.fits(text):
        return None
    if closed := await folder_access.blocked(text):
        return Reply(closed, 'folder_access')
    plan = await asyncio.to_thread(plain_files.match, text)
    if plan is None:
        return None
    rows = []
    with only_for([plan.edits]) if plan.edits else nullcontext():
        for name, arguments in plan.calls:
            r = await app.tools.execute(name, arguments)
            rows.append({'name': name, 'arguments': arguments, 'success': r.success and r.outcome != 'no_results',
                         'result': r.result, 'error_type': r.error_type, 'error_message': r.error_message})
    asked = [r for r in rows if r['error_type'] == 'NeedConfirmation']
    if asked:
        first, *others = [(r['name'], r['arguments']) for r in asked]
        return Reply(f"{describe(asked)}确认就说“确认”，不要就说“取消”。", 'need_confirmation', rows,
                     pending=make_pending_confirm_tool(*first, others=others))
    failed = next((r for r in rows if not r['success']), None)
    return Reply(f'这件事没做成：{reason(failed)}。' if failed else plan.text, 'plain_files', rows)
