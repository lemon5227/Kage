"""File requests that say everything are done without a model; all others are left to it, with nothing touched."""
import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from core import plain_files

ROOT = Path(__file__).resolve().parents[1]
CASES = [json.loads(line) for name in ('heldout', 'heldout2')
         for line in (ROOT / f'eval/plain_files_v1/{name}.jsonl').read_text('utf-8').splitlines()]


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv('HOME', str(tmp_path))
    for folder in ('Desktop', 'Documents', 'Downloads', 'Pictures', 'Music', 'Movies'):
        (tmp_path / folder).mkdir()
    def fill(files):
        for name, text in files.items():
            (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
            (tmp_path / name).write_text(text, 'utf-8')
        return tmp_path
    return fill


@pytest.mark.parametrize('case', CASES, ids=[c['id'] for c in CASES])
def test_only_what_says_everything_is_taken(home, case):
    home(case['files'])
    assert (plain_files.match(case['request']) is not None) is case['plain']


@pytest.mark.parametrize('text', [
    '把桌面的合同移到文稿',                      # two of them
    '把桌面的旧合同.pdf移到文稿',                 # 合同.pdf is there, 旧合同.pdf is not: nothing may be said about either
    '把桌面的合同.pdf 改名为今天的日期',
    '把桌面的合同.pdf 改名为合同.txt',            # taken
    '把桌面的合同.pdf 移到桌面',
    '把文稿里的合同.pdf 移到桌面',                # would land on another file
    '把桌面移到文稿', '删掉桌面', '删掉桌面所有文件', '清空下载',
    '在桌面的合同.txt 里写了什么之后告诉我',
])
def test_doubt_is_left_to_the_model(home, text):
    home({'Desktop/合同.pdf': '1', 'Desktop/合同.txt': 'x' * 500, 'Documents/合同.pdf': '2'})
    assert plain_files.match(text) is None, text


def test_deleting_still_asks(home):
    from core.skills import files
    root = home({'Desktop/a.txt': 'A', 'Desktop/b.txt': 'B'})
    calls = []

    class Tools:
        async def execute(self, name, arguments):
            calls.append((name, arguments))
            return SimpleNamespace(success=False, outcome='error', result='', error_type='NeedConfirmation', error_message='')
    reply = asyncio.run(files.run('把桌面的 a.txt 和 b.txt 都删掉', SimpleNamespace(tools=Tools())))
    assert reply.path == 'need_confirmation' and len(reply.pending.calls) == 2
    assert str(root / 'Desktop/a.txt') in reply.text and str(root / 'Desktop/b.txt') in reply.text
    assert [name for name, _ in calls] == ['fs_trash', 'fs_trash']


def test_several_files_are_one_step_to_take_back(home):
    home({'Downloads/a.jpg': '1', 'Downloads/b.JPG': '2', 'Downloads/c.png': '3'})
    plan = plain_files.match('把下载里的 jpg 都移到图片')
    assert [name for name, _ in plan.calls] == ['fs_apply'] and len(plan.calls[0][1]['ops']) == 2


def test_long_text_is_not_read_out(home):
    home({'Desktop/长文.txt': '字' * 500})
    assert plain_files.match('桌面的长文里写了什么') is None
