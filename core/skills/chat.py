"""Talk and general knowledge: one answer from the model, no tools."""
from __future__ import annotations

import asyncio
import logging
import re

from core.prompt_builder import FACTS, remembered
from core.response_sanitizer import strip_reasoning_artifacts
from core.turn import Reply

logger = logging.getLogger(__name__)
SYSTEM = ('你是 Kage，用户电脑上的桌面助手，性格友好、说话简洁。直接回答用户的问题或陪他聊天；'
          '这里只能说话，不能操作电脑或查资料：不要说你做了、正在做或要去做什么，要用户做的事就请他直接下指令。'
          '不知道就说不知道，不要编造。回答尽量控制在三句话以内，除非用户要详细解释。')
TURNS = 6


def messages(text: str, history: list[dict], known: str = '') -> list[dict]:
    recent = [m for m in history if m.get('role') in ('user', 'assistant')][-TURNS:]
    return ([{'role': 'system', 'content': SYSTEM}]
            + [{'role': m['role'], 'content': str(m['content'])[:400]} for m in recent]
            + [{'role': 'user', 'content': f'（你记得的事：\n{known}）\n{text}' if known else text}])


# There are no tools here, so none of this can be true; the request then goes to the loop that has them.
CLAIMS_WORK = re.compile(r'(已经?|正在|马上|这就|现在就)(为|帮|给|替)(你|您)(?!讲|说|写|想|唱|列|介绍|解释|推荐)|'
                         r'(^|[，。！\n])\s*(我|都)?已经?(把|将|(静音|开启|打开|关闭|关掉|复制|移动|移到|删除|删掉|保存|设置|调[高低大小到]|发送|创建|添加)[^，。！？]*了?[，。！])')
END = re.compile('[。！？!?\n]')


class _answer_only:
    """Pass the answer on in whole sentences, up to the model's own reasoning or a claim of work it cannot have done."""

    def __init__(self, on_text):
        self.on_text, self.heard, self.passed, self.stopped = on_text, '', 0, False

    def __call__(self, text: str) -> None:
        self.heard += text
        ends = [m.end() for m in END.finditer(self.heard)]
        if ends and ends[-1] >= 9:                                  # "好的。" waits for what comes after it
            self._pass(ends[-1])

    def finish(self) -> None:
        self._pass(len(self.heard))

    def _pass(self, end: int) -> None:
        ready = self.heard[:end]
        self.stopped = self.stopped or ready.lstrip().lower().startswith(('<', 'thinking')) or bool(CLAIMS_WORK.search(ready))
        if not self.stopped and end > self.passed:
            self.on_text(ready[self.passed:])
            self.passed = end


async def run(turn, app) -> Reply | None:
    known = '\n'.join(f'- {remembered(m)}' for m in await asyncio.to_thread(app.memory.recall, turn.text, FACTS))
    say = _answer_only(turn.on_text) if turn.on_text else None
    answer = await asyncio.to_thread(app.model.generate, messages=messages(turn.text, turn.history, known), tools=None,
                                     max_tokens=400, **({'on_text': say} if say else {}))
    text = strip_reasoning_artifacts(getattr(answer, 'text', ''))
    if getattr(answer, 'error', None) or not text:
        return None
    if CLAIMS_WORK.search(text):
        logger.info('talk claimed work; the request goes to the tools')
        return None
    if say and say.heard:
        say.finish()
    return Reply(text, 'chat_direct')
