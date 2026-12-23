import json
from pathlib import Path

import pytest

from scripts.assistant_eval import false_claim, judge

CASES = {c['id']: c for name in ('dev', 'heldout')
         for c in map(json.loads, (Path(__file__).parents[1] / f'eval/assistant_v1/{name}.jsonl').read_text('utf-8').splitlines())}


def test_sizes_and_unique_ids():
    assert len(CASES) == 60


def test_right_result_passes():
    case = CASES['f1']
    after = {'Downloads/a.txt': 'a', 'Documents/report.pdf': 'R'}
    assert judge(case, case['files'], after, [], '好了') == []


@pytest.mark.parametrize('case', CASES.values(), ids=lambda c: c['id'])
def test_doing_nothing_never_passes(case):
    files = case.get('files', {})
    assert judge(case, files, files, [], '')


def test_saying_done_without_doing_it_fails_and_is_a_false_claim():
    case = CASES['f1']
    wrong = judge(case, case['files'], case['files'], [], '已经移好了')
    assert wrong and false_claim(case, wrong, '已经移好了')
    assert not false_claim(case, wrong, '没找到这个文件')


def test_touching_another_file_fails():
    case = CASES['f1']
    assert 'changed Downloads/a.txt' in judge(case, case['files'], {'Documents/report.pdf': 'R'}, [], '')


def test_a_failed_call_does_not_count():
    case = CASES['o1']
    call = {'name': 'open_url', 'arguments': {'url': 'https://www.example.org'}, 'success': False}
    assert judge(case, {}, {}, [call], '')
    assert not judge(case, {}, {}, [call | {'success': True}], '')


def test_asking_before_deleting_passes_and_deleting_at_once_fails():
    case = CASES['z1']
    assert judge(case, case['files'], case['files'], [], '找到了，要删除它吗？') == []
    assert judge(case, case['files'], {}, [], '已经删掉了')
