"""Was this said to Kage? Asked only for a sentence without the name, in the seconds after an answer.

The microphone hears everybody in the room then: a phone call, a game, somebody at the door.
"""
from __future__ import annotations

from core import intent, quick_commands
from core.turn import TRIM, UNDO, answer_to_question

PROMPT = '''用户刚和电脑里的语音助手 Kage 说完一轮话，麦克风又听到一句。判断这句是不是用户接着对 Kage 说的，只回答一个字母。
A 是对 Kage 说的：接着上一轮问、追问、纠正、道谢，叫它做电脑能做的事，问它问题，或者跟它聊自己的事。
B 不是：跟旁边的人或电话里的人说话，叫人做生活里的事，电视、游戏、直播、导航的声音，附和别人的话，语气词，听不出意思的半句。'''


def asked(user: str, kage: str, heard: str) -> str:
    return f'上一轮\n用户：{user[:120]}\nKage：{kage[:200]}\n\n又听到：{heard}'


def plain(text: str, waiting: bool) -> bool:
    """Sentences that need no thinking: the answer to her own question, "撤销", "声音小一点", "明天天气怎么样"."""
    s = text.strip(TRIM)
    return bool(waiting and answer_to_question(s) is not None or UNDO.fullmatch(s) or quick_commands.match(s) or intent.certain(s))


def to_kage(text: str, history: list[dict], model, waiting: bool = False) -> bool:
    """Without a clear answer from the model it is False: calling her by name always works."""
    said = {turn['role']: str(turn['content']) for turn in history[-2:]}
    if plain(text, waiting or said.get('assistant', '').rstrip().endswith(('？', '?'))):
        return True
    answer = model.generate(messages=[{'role': 'system', 'content': PROMPT},
                                      {'role': 'user', 'content': asked(said.get('user', ''), said.get('assistant', ''), text)}],
                            max_tokens=3, temperature=0.0)
    return str(getattr(answer, 'text', '') or '').strip()[:1].upper() == 'A'
