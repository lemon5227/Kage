"""Find one video, then "打开" or "不是这个，是…"."""
from __future__ import annotations

import json
import re

from core.interaction_state import PendingVideoFollowup, make_pending_video_followup
from core.video_words import (extract_video_subject, is_open_only_followup_text, is_video_intent,
                                    normalize_video_query_for_search, video_subject_match_score, wants_open_video_action)
from core.turn import Reply

wants = is_video_intent


async def run(turn, app, source: str = '', sort: str = '') -> Reply | None:
    query = normalize_video_query_for_search(turn.text) or turn.text
    source = source or ('bilibili' if re.search(r'b站|哔哩|bilibili', turn.text, re.I) else 'youtube')
    sort = sort or ('latest' if re.search('最新|最近|刚发|本周|今日', turn.text) else 'relevance')
    found = await app.tools.execute('search', {'query': query, 'source': source, 'sort': sort, 'max_results': 5})
    try:
        items = [i for i in json.loads(found.result or '{}').get('items') or [] if isinstance(i, dict) and i.get('url')]
    except (ValueError, AttributeError):
        items = []
    if not items:
        return None
    subject = extract_video_subject(query)
    best = max(items, key=lambda i: video_subject_match_score(subject, i)) if subject else items[0]
    if subject and video_subject_match_score(subject, best) < 2.0:
        return Reply(f'没找到“{subject}”的视频。你可以说“不是这个，是”加上完整的名字。', 'video_fastpath',
                     pending=make_pending_video_followup(source=source, sort=sort))
    title, channel = str(best.get('title') or '这个视频').strip(), str(best.get('snippet') or '').strip()
    by = f'，频道是{channel}' if channel and len(channel) <= 40 else ''
    said = f'找到了：{title}{by}。'
    if wants_open_video_action(turn.text):
        opened = await app.tools.execute('open_url', {'url': best['url']})
        said += '已经打开。' if opened.success else '但浏览器没能打开它。'
    else:
        said += '要看就说“打开”。'
    return Reply(said, 'video_fastpath', pending=make_pending_video_followup(
        source=source, sort=sort, last_url=best['url'], last_title=title, last_channel=channel))


async def follow_up(text: str, pending: PendingVideoFollowup, app) -> Reply | None:
    if pending.last_url and is_open_only_followup_text(text):
        opened = await app.tools.execute('open_url', {'url': pending.last_url})
        return Reply(f'打开了：{pending.last_title}。' if opened.success else '浏览器没能打开它。', 'video_followup_open_last')
    return None
