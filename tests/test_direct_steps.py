"""Requests done twice the same way are done without the model; everything doubtful stays with the model."""
import asyncio
from types import SimpleNamespace

import pytest

from core.direct_steps import DirectSteps
from core.skills import task


def ok(name, **arguments):
    return {'name': name, 'arguments': arguments, 'success': True}


@pytest.fixture
def steps(tmp_path):
    return DirectSteps(tmp_path / 'steps.json')


def move(name, folder='Documents', said='文稿'):
    return f'把下载里的 {name} 移到{said}', [ok('fs_search', query=name), ok('fs_move', src=f'~/Downloads/{name}', dest_dir=f'~/{folder}')]


def test_the_third_request_needs_no_model(steps, tmp_path):
    assert not steps.note(*move('a.pdf')) and steps.match('把下载里的 b.pdf 移到文稿') is None
    assert steps.note(*move('report.docx'))
    want = [['fs_move', {'src': '~/Downloads/票据 3.pdf', 'dest_dir': '~/Documents'}]]
    assert steps.match('把下载里的 票据 3.pdf 移到文稿')[1] == want
    assert DirectSteps(tmp_path / 'steps.json').match('把下载里的 票据 3.pdf 移到文稿')[1] == want       # kept on disk


def test_other_or_compound_requests_do_not_match(steps):
    steps.note(*move('a.pdf'))
    steps.note(*move('b.pdf'))
    for text in ('把下载里的  移到文稿', '把下载里的 c.pdf 移到桌面', '把下载里的 c.pdf 移到桌面，然后把 d.pdf 移到文稿', '下载里有什么'):
        assert steps.match(text) is None, text


@pytest.mark.parametrize('calls', [
    [ok('fs_trash', path='~/Desktop/{}')],                                  # deleting always asks
    [ok('exec', command='rm {}')],
    [ok('fs_write', path='~/Desktop/{}', content='今天是 2026-12-23')],       # words the user did not say
    [dict(ok('fs_move', src='~/Desktop/{}', dest_dir='~/Documents'), success=False)],
    [ok('search', query='{}')],                                             # an answer needs the model
])
def test_never_learned(steps, calls):
    for name in ('a.txt', 'b.txt'):
        filled = [{**c, 'arguments': {k: v.format(name) for k, v in c['arguments'].items()}} for c in calls]
        assert not steps.note(f'处理一下桌面的 {name} 这个文件', filled)
    assert steps.steps == []


def test_same_words_with_different_actions_are_not_learned(steps):
    steps.note('把 a.txt 收好', [ok('fs_move', src='~/Desktop/a.txt', dest_dir='~/Documents')])
    assert not steps.note('把 b.txt 收好', [ok('fs_move', src='~/Desktop/b.txt', dest_dir='~/Downloads')])


def test_a_thumbs_down_removes_it(steps):
    steps.note(*move('a.pdf'))
    steps.note(*move('b.pdf'))
    steps.forget('把下载里的 b.pdf 移到文稿')
    assert steps.match('把下载里的 c.pdf 移到文稿') is None


def test_a_failed_step_goes_back_to_the_model_and_is_dropped(steps):
    steps.note(*move('a.pdf'))
    steps.note(*move('b.pdf'))

    async def execute(name, arguments):
        return SimpleNamespace(success=True, outcome='no_results', result='{}', error_type='NotFound', error_message='')
    app = SimpleNamespace(direct=steps, doc_scope=False, tools=SimpleNamespace(execute=execute))
    assert asyncio.run(task.direct('把下载里的 c.pdf 移到文稿', app)) is None
    assert steps.steps == [] and steps.match('把下载里的 c.pdf 移到文稿') is None
