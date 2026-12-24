"""What the model reads: a fixed beginning, the conversation, then this request with its facts.

The model server keeps what it has already read as long as the text before it is unchanged. So the identity, the rules
and the tools never change while the app runs, and everything that does change (time, memories, paths) goes in a note
under the current request.
"""
from __future__ import annotations

import datetime
import logging
import re

from core import tool_catalog

logger = logging.getLogger(__name__)

RULES = '''## 做事
你在用户的 Mac 上运行，能用工具真正动手。
- 文件夹：桌面 ~/Desktop，文稿（文档）~/Documents，下载 ~/Downloads，图片 ~/Pictures，音乐 ~/Music，影片 ~/Movies。用户说了位置就直接用这个路径，不要去搜。
- 要动手的请求直接调用工具，不要只说打算。几步的事一步步做完再回答；互不依赖的操作一次调用多个工具。
- 要写进文件的内容，先用工具拿到，再写。
- 只说工具结果证实了的事。失败了就说没做成和原因，不要说完成。
- 用户没说删除就不要删；没让打开网页就不要打开浏览器，查到后直接说结论。
- 新消息、价格、日期、数字等会变或拿不准的，先搜索。标题不够回答就读网页。
- 请求后面【】里是系统附上的情况，可以用，不要复述。
- 回答是说给用户听的：一两句自然的中文，不用列表、标题和链接，除非用户要。'''
WEEKDAYS = '一二三四五六日'
HISTORY_TOKENS = 2500
RECENT = 20                    # messages sent when there is no earlier start to keep
ANCHOR = 6                     # messages that mark the start; one alone may be said again ("在吗")
FACTS = 12                     # known facts sent along; a fact can matter without sharing a word with the request


def estimate(text) -> int:
    """Tokens, roughly: 0.7 per Chinese character, 0.3 per other character."""
    text = str(text or '')
    wide = len(re.findall(r'[\u3000-\u9fff\uff00-\uffef]', text))
    return int(wide * 0.7 + (len(text) - wide) * 0.3) + 4



def remembered(memory: dict) -> str:
    """A memory with its day: of two that disagree, the later one holds."""
    day = str(memory.get('timestamp') or '')[:10]
    return str(memory['content'])[:120] + (f'（{day}）' if day else '')


class PromptBuilder:
    def __init__(self, identity_store, memory_system, tool_registry, memory_profile=None, memory_cfg: dict | None = None):
        self.identity, self.memory, self.registry, self.profile = identity_store, memory_system, tool_registry, memory_profile
        self.recall_enabled = bool((memory_cfg or {}).get('recall_enabled', True))
        self._system: str | None = None
        self._first: list[dict] = []             # the oldest messages still sent

    def refresh(self) -> None:
        """Read identity and profile again. Costs one full read of the prompt, so only when they were edited."""
        self._system = None

    def prefix(self) -> tuple[list[dict], list[dict]]:
        if self._system is None:
            about = self.profile.get_profile_summary() if self.profile else ''
            user = '\n'.join(line for line in str(self.identity.load_user() or '').splitlines()
                             if not re.fullmatch(r'\s*(-.*[：:]\s*|<!--.*-->|)', line))          # unfilled template lines
            soul = re.sub(r'<!--.*?-->', '', str(self.identity.load_soul() or ''), flags=re.S).strip()
            parts = [soul, RULES, f'## 用户档案\n{about}' if about.strip() else '', user if '- ' in user else '']
            self._system = '\n\n'.join(p.strip() for p in parts if p.strip())
        return [{'role': 'system', 'content': self._system}], tool_catalog.resident(self.registry)

    def context_block(self, now: datetime.datetime, memories: list[dict], hints: str = '') -> str:
        lines = [f'现在是 {now:%Y-%m-%d %H:%M} 星期{WEEKDAYS[now.weekday()]}']
        if memories:
            lines.append('以前知道的：' + '；'.join(remembered(m) for m in memories))
        if hints.strip():
            lines.append(hints.strip())
        return '【' + '\n'.join(lines) + '】'

    def build(self, user_input: str, history: list[dict], current_emotion: str = 'neutral',
              hints: str = '') -> tuple[list[dict], list[dict]]:
        messages, tools = self.prefix()
        memories = []
        if self.recall_enabled and self.memory is not None:
            try:
                memories = self.memory.recall(user_input, n_results=FACTS)
            except Exception:
                logger.warning('memory recall failed', exc_info=True)
        note = self.context_block(datetime.datetime.now(), memories, hints)
        return messages + self._window(list(history or [])) + [{'role': 'user', 'content': f'{user_input}\n{note}'}], tools

    def _window(self, history: list[dict]) -> list[dict]:
        """Recent conversation, starting at a user message. When it gets too long most of it goes at once, so the
        start stays put for several requests instead of moving on every one."""
        n = len(self._first)
        start = next((i for i in range(len(history) - n, -1, -1) if history[i:i + n] == self._first), None) if n else None
        history = history[-RECENT:] if start is None else history[start:]
        sizes = [estimate(m.get('content')) + estimate(m.get('tool_calls') or '') for m in history]
        if sum(sizes) > HISTORY_TOKENS:
            asked = [i for i, m in enumerate(history) if m['role'] == 'user'] or [0]          # whole turns, never the last one
            drop = next((i for i in asked if sum(sizes[i:]) <= HISTORY_TOKENS * 0.4), asked[-1])
            history = history[drop:]
        while history and history[0]['role'] != 'user':
            history.pop(0)
        self._first = history[:ANCHOR]
        return history
