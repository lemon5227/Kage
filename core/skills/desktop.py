"""Calendar, mail, WeChat, apps, websites and the usage log: read or done directly, no model loop."""
from __future__ import annotations

import asyncio
import json
import re
import sys

from core.turn import Reply

MAC_ONLY = frozenset({'calendar', 'mail_list', 'mail_pick', 'wechat_unread', 'wechat_send', 'open_app'})
MORE_TO_DO = re.compile('记|定个|设|播|搜|写|查|发|看|找|建|创|输入|翻译|算|然后|并|再')
INTENTS = MAC_ONLY | {'website', 'usage_log', 'user_method'}


async def run(turn, app) -> Reply | None:
    intent = turn.intent
    if intent.name in MAC_ONLY and sys.platform != 'darwin':
        return None
    if intent.name == 'open_app':
        return await _open_app(turn.text, app)
    done = await asyncio.to_thread(_handle, turn.text, intent, app)
    return Reply(*done) if done and done[0] else None


async def _open_app(text: str, app) -> Reply | None:
    from core.tools.app_index import find_in_text, is_exact, parse_open_request, resolve
    name = parse_open_request(text) or find_in_text(text)
    if name and not is_exact(name) or MORE_TO_DO.search(text.replace(name or '', '', 1)):
        found = find_in_text(text)
        if not found or MORE_TO_DO.search(text.replace(found, '', 1)):
            return None                             # "打开备忘录记一下买牛奶": opening it is only the beginning
        name = found
    if not name or resolve(name)[0] == 'missing':
        return None                                 # "打开灯", "打开那个网站": the model decides
    done = await app.tools.execute('open_app', {'app_name': name})
    row = {'name': 'open_app', 'arguments': {'app_name': name}, 'success': done.success, 'result': done.result,
           'error_type': done.error_type, 'error_message': done.error_message}
    data = json.loads(done.result) if done.success and (done.result or '').startswith('{') else {}
    said = f"已打开{data.get('opened') or name}。" if done.success and data.get('success', True) else done.error_message
    return Reply(said or data.get('message') or f'没能打开{name}。', 'open_app_fastpath', [row])


def _handle(text: str, intent, app) -> tuple[str, str] | None:
    name = intent.name
    if name == 'calendar':
        from core.calendar_brief import reply_for
        from core.weather_text import day_offset_of
        days = day_offset_of(text) or (1 if intent.slots.get('day') == 'tomorrow' else 0)
        return reply_for(days), 'calendar_fastpath'
    if name == 'mail_list':
        from core.mail_reader import list_reply
        return list_reply(), 'mail_fastpath'
    if name == 'mail_pick':
        from core.mail_reader import message_number, pick_reply

        def summarize(prompt: str) -> str:            # mail stays on this Mac: local model only
            answer = app.private_model.generate(messages=[{'role': 'user', 'content': prompt}], max_tokens=300, temperature=0.3)
            return str(getattr(answer, 'text', '') or '').strip() or '（没能生成总结）'
        return pick_reply(message_number(text), intent.slots.get('mail_mode', 'read'), summarize), 'mail_fastpath'
    if name == 'wechat_unread':
        from core.wechat_reader import unread_reply
        return unread_reply(), 'wechat_fastpath'
    if name == 'wechat_send':
        from core.wechat_sender import answer_routed
        return answer_routed(text, app.private_model), 'wechat_send'
    if name == 'website':
        from core.tools.opencli_tool import answer_with_site
        return answer_with_site(app.model, text), site_path()
    if name == 'usage_log':
        return app.activity_log.summary(), 'activity_log'
    if name == 'user_method':
        attached = app.activity_log.attach_user_method(text, routed=True)
        if attached is None:
            return None
        app.memory.add_memory(content=f"之前没做成“{attached['request']}”，用户的做法：{text}", importance=3, type='how_to')
        return f"记下了：下次遇到“{attached['request'][:30]}”这类事，我照你的做法来。", 'desktop_lesson'
    return None


def site_path() -> str:
    from core.tools.opencli_tool import LAST_DECISION
    return 'opencli_clef' if str(LAST_DECISION.get('by', '')).startswith('clef') else 'opencli_site'


def follow_up(text: str, app) -> Reply | None:
    """Words that continue the last WeChat or website answer: "确认", "发给小王", "刷新", "登录好了"."""
    if sys.platform == 'darwin':
        from core.wechat_sender import follow_up as wechat
        said = wechat(text)
        if said:
            return Reply(said, 'wechat_send')
    from core.tools.opencli_tool import refresh_last, resume_after_login
    said = refresh_last(text) or resume_after_login(app.model, text)
    return Reply(said, site_path()) if said else None
