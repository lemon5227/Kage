"""On 12-24 a batch of nothing but errands was stored as six "facts", word for word."""
import json

from core.facts import FactQueue
from core.memory import MemorySystem
from core.model_provider import ModelResponse


class Model:
    def __init__(self, found, kinds, breaks=False):
        self.found, self.kinds, self.breaks = found, kinds, breaks

    def generate(self, messages, **kwargs):
        if messages[0]['role'] == 'user':
            return ModelResponse(text=json.dumps([{'content': c, 'category': 'other', 'importance': 1} for c in self.found], ensure_ascii=False))
        return ModelResponse(text='', error='URLError') if self.breaks else ModelResponse(text=self.kinds[messages[1]['content']])


def queue(tmp_path):
    memory = MemorySystem(str(tmp_path))
    q = FactQueue(memory, path=tmp_path / 'q.jsonl')
    q.note('这一批对话')
    return q, lambda: [e['content'] for e in memory.get_entries()[0]]


def test_errands_and_questions_are_not_facts(tmp_path):
    q, kept = queue(tmp_path)
    q.drain(Model(['我不吃香菜', '打开微信', '明天会下雨吗'], {'我不吃香菜': 'A', '打开微信': 'B', '明天会下雨吗': 'C'}))
    assert kept() == ['我不吃香菜'] and q.waiting() == 0


def test_a_sentence_about_a_file_is_not_even_asked_about(tmp_path):
    q, kept = queue(tmp_path)
    q.drain(Model(['把桌面的笔记.txt 移到归档', '里面写了什么？'], {}))
    assert kept() == []


def test_the_batch_waits_when_the_model_stops_in_between(tmp_path):
    q, kept = queue(tmp_path)
    assert q.drain(Model(['我不吃香菜'], {}, breaks=True)) == 0
    assert kept() == [] and q.waiting() == 1
