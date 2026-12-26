"""Learn lasting facts about the user from finished conversations, while nobody is waiting.

Turns are queued on disk as they happen and read in one batch when the app is idle, so extraction never delays an
answer and nothing is lost if the app closes first.
"""
from __future__ import annotations

import json
import logging
import os
from pathlib import Path
import re
import threading

logger = logging.getLogger(__name__)

BATCH = 8
KEPT = 200                      # turns waiting at most; older ones are dropped
PROMPT = '''下面是用户和助手的几段对话。找出关于用户本人、以后还用得上的事实：偏好、习惯、家人朋友、住处、计划、重要日期。
不要记：一次性的请求（查天气、移文件、开应用）、助手说的话、寒暄、别人的事。没有就输出 []。
只输出 JSON 数组，每项 {"content": "用户……（一句完整的话）", "category": "preference|habit|relationship|location|event|other", "importance": 1到5}
'''
# Asked about each sentence alone: from a batch that holds nothing but errands the model still picks a few.
KIND = '''判断这句话是哪一类，只回答一个字母。
A 用户在说自己的情况：喜好、习惯、忌口、身体、家人朋友、住处、学业工作、计划、重要日期、希望助手以后怎样称呼或回答他
B 让助手现在做一件事：打开、移动、改名、调声音、查询、总结、发消息、定闹钟或提醒
C 提问
D 其它：感叹、寒暄、附和、文件或会议的内容、助手说的话'''
ERRAND = re.compile(r'\[系统：|\.(txt|md|pdf|docx?|xlsx?|pptx?|csv|py|json|png|jpe?g)\b|[?？]\s*$', re.I)
CATEGORIES = {'preference', 'habit', 'relationship', 'location', 'event', 'other'}
CITIES = re.compile('北京|上海|广州|深圳|杭州|成都|南京|武汉|重庆|西安')
PERSON = re.compile(r'(朋友|同事|同学|老板|下属|妻子|丈夫|老婆|老公|男友|女友|男朋友|女朋友|哥哥|姐姐|弟弟|妹妹|儿子|女儿)(?:叫|是)([\u4e00-\u9fff]{2,4})')


class FactQueue:
    def __init__(self, memory, profile=None, path: str | Path = '~/.kage/data/unread_turns.jsonl'):
        self.memory, self.profile = memory, profile
        self.path = Path(path).expanduser()
        self._lock = threading.Lock()

    def _read(self) -> list[dict]:
        turns = []
        if self.path.exists():
            for line in self.path.read_text('utf-8', 'replace').splitlines():
                try:
                    turns.append(json.loads(line))
                except ValueError:
                    continue
        return [t for t in turns if isinstance(t, dict) and t.get('user')]

    def note(self, user: str, reply: str = '') -> None:
        if len(str(user or '').strip()) < 4:
            return
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open('a', encoding='utf-8') as f:
                f.write(json.dumps({'user': str(user)[:400], 'reply': str(reply)[:200]}, ensure_ascii=False) + '\n')

    def waiting(self) -> int:
        with self._lock:
            return len(self._read())

    def drain(self, model) -> int:
        """Read one batch with the model. Returns facts found; the batch stays queued if the model fails."""
        with self._lock:
            turns = self._read()
        if not turns:
            return 0
        batch = turns[:BATCH]
        said = '\n'.join(f"用户：{t['user']}\n助手：{t.get('reply', '')}" for t in batch)
        answer = model.generate(messages=[{'role': 'user', 'content': f'{PROMPT}\n{said}'}], max_tokens=400, temperature=0.0)
        if getattr(answer, 'error', None):
            return 0
        facts = self._parse(answer.text)
        for fact in facts:
            if self.memory.knows(fact['content']):
                continue
            lasting = self._lasting(fact['content'], model)
            if lasting is None:
                return 0
            if not lasting:
                continue
            self.memory.add_fact(content=fact['content'], category=fact['category'], importance=fact['importance'])
            self._to_profile(fact)
        with self._lock:
            left = self._read()[len(batch):][-KEPT:]
            draft = self.path.with_suffix('.new')
            draft.write_text(''.join(json.dumps(t, ensure_ascii=False) + '\n' for t in left), 'utf-8')
            os.replace(draft, self.path)
        return len(facts)

    @staticmethod
    def _lasting(content: str, model) -> bool | None:
        """None: the model did not answer."""
        if ERRAND.search(content):
            return False
        answer = model.generate(messages=[{'role': 'system', 'content': KIND}, {'role': 'user', 'content': content}],
                                max_tokens=3, temperature=0.0)
        if getattr(answer, 'error', None):
            return None
        return str(answer.text or '').strip()[:1].upper() == 'A'

    @staticmethod
    def _parse(text: str) -> list[dict]:
        found = re.search(r'\[.*\]', str(text or ''), re.S)
        try:
            items = json.loads(found.group()) if found else []
        except ValueError:
            logger.info('facts: unreadable answer')
            return []
        facts = []
        for item in items:
            content = str(item.get('content') or '').strip() if isinstance(item, dict) else ''
            if len(content) < 4:
                continue
            try:
                importance = min(max(int(item.get('importance', 2)), 1), 5)
            except (TypeError, ValueError):
                importance = 2
            category = str(item.get('category') or 'other')
            facts.append({'content': content, 'importance': importance,
                          'category': category if category in CATEGORIES else 'other'})
        return facts

    def _to_profile(self, fact: dict) -> None:
        """The clearest facts also go to the profile card."""
        if self.profile is None or fact['importance'] < 3:
            return
        text, kind = fact['content'], fact['category']
        if kind == 'preference' and re.search('吃|菜|食|辣|喝', text):
            self.profile.update_preference('food', 'food_preference', text)
        elif kind == 'preference' and re.search('音乐|歌|乐队|听', text):
            self.profile.update_preference('music', 'music_preference', text)
        elif kind == 'habit':
            for name, words in (('sleep', '睡|起床|作息'), ('exercise', '跑步|运动|健身|球'), ('work', '工作|写代码|编程')):
                if re.search(words, text):
                    self.profile.add_habit(name, text)
                    break
        elif kind == 'location' and CITIES.search(text) and re.search('住|在', text):
            self.profile.update_preference('location', 'city', CITIES.search(text).group())
        elif kind == 'relationship' and PERSON.search(text):
            who, name = PERSON.search(text).groups()
            self.profile.add_relationship(name, who, text)
