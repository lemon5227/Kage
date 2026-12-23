"""Memory without an embedding model: finds the right line, survives damage, and forgets for good."""
import json
from pathlib import Path
import time

from core.memory import MemorySystem

DATA = json.loads((Path(__file__).parents[1] / 'eval/memory_v1/search.json').read_text('utf-8'))


def filled(tmp_path):
    memory = MemorySystem(str(tmp_path))
    for line in DATA['memories']:
        memory.add_memory(line, importance=2, type='fact:other')
    return memory


def test_search_quality(tmp_path):
    memory = filled(tmp_path)
    first = top3 = 0
    for q in DATA['queries']:
        found = [m['content'] for m in memory.recall(q['text'], 3)]
        first += found[0] == DATA['memories'][q['answer']]
        top3 += DATA['memories'][q['answer']] in found
    print(f'first {first}, top three {top3} of {len(DATA["queries"])}')
    assert first >= 34 and top3 >= 37


def test_a_fact_that_shares_no_word_is_still_offered(tmp_path):
    memory = MemorySystem(str(tmp_path))
    memory.add_memory('用户不吃香菜', importance=2, type='fact:preference')
    memory.add_memory('今天好累', type='chat')
    assert [m['content'] for m in memory.recall('有什么忌口')] == ['用户不吃香菜']


def test_damaged_lines_are_skipped_and_kept(tmp_path):
    memory = filled(tmp_path)
    log = Path(memory.raw_log_file)
    log.write_text('{broken\n' + log.read_text('utf-8'), 'utf-8')
    before = log.read_bytes()
    again = MemorySystem(str(tmp_path))
    assert again.get_stats()['total_entries'] == len(DATA['memories']) and log.read_bytes() == before
    entries, _ = again.get_entries()
    assert again.delete_entry(entries[0]['id']) and '{broken' in log.read_text('utf-8')


def test_deleted_memory_stays_deleted_after_restart(tmp_path):
    memory = filled(tmp_path)
    entry = memory.get_entries()[0][0]
    assert memory.delete_entry(entry['id'])
    assert entry['content'] not in [e['content'] for e in MemorySystem(str(tmp_path)).get_entries(100)[0]]


def test_old_lines_without_an_id_can_be_cleared(tmp_path):
    (tmp_path / 'data').mkdir()
    (tmp_path / 'data/raw_log.jsonl').write_text('{"content": "旧记忆", "timestamp": "2024-01-01T00:00:00"}\n', 'utf-8')
    assert MemorySystem(str(tmp_path)).clear_all() == 1
    assert MemorySystem(str(tmp_path)).get_stats()['total_entries'] == 0


def test_merging_keeps_the_fuller_wording_on_disk(tmp_path):
    memory = MemorySystem(str(tmp_path))
    memory.add_memory('用户喜欢喝冰美式咖啡', importance=2, type='fact:preference')
    memory.add_memory('用户很喜欢喝冰美式咖啡', importance=4, type='fact:preference')
    assert memory.merge_similar_facts(0.6) == 1
    (entry,), _ = MemorySystem(str(tmp_path)).get_entries()
    assert (entry['content'], entry['importance']) == ('用户很喜欢喝冰美式咖啡', 4)


def test_ten_thousand_memories_are_searched_quickly(tmp_path):
    memory = MemorySystem(str(tmp_path))
    memory._entries = [{'id': str(i), 'content': DATA['memories'][i % 40] + str(i)} for i in range(10_000)]
    memory._index()
    started = time.perf_counter()
    for q in DATA['queries'][:10]:
        memory.recall(q['text'])
    assert (time.perf_counter() - started) / 10 < 0.05


def test_forgetting_keeps_recent_and_important(tmp_path):
    import datetime
    old = (datetime.datetime.now() - datetime.timedelta(days=30)).isoformat()
    (tmp_path / 'data').mkdir()
    lines = [{'id': 'a', 'content': '闲聊', 'timestamp': old, 'importance': 1},
             {'id': 'b', 'content': '过敏', 'timestamp': old, 'importance': 5},
             {'id': 'c', 'content': '新的', 'timestamp': datetime.datetime.now().isoformat(), 'importance': 1}]
    (tmp_path / 'data/raw_log.jsonl').write_text(''.join(json.dumps(x) + '\n' for x in lines), 'utf-8')
    assert MemorySystem(str(tmp_path)).forget_old_memories() == 1
    assert [e['id'] for e in MemorySystem(str(tmp_path)).get_entries()[0]] == ['b', 'c']


def test_exact_duplicates_are_removed(tmp_path):
    memory = MemorySystem(str(tmp_path))
    for line in ('用户住在布达佩斯', '用户住在布达佩斯', '用户喜欢徒步'):
        memory.add_memory(line)
    assert memory.deduplicate_memories() == 1 and memory.get_stats()['total_entries'] == 2
