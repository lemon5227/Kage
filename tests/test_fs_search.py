"""A file made a moment ago is found: Spotlight has not indexed it yet, so the folders are read directly."""
import json
from types import SimpleNamespace

import pytest

from core.tools import file_ops


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv('HOME', str(tmp_path))
    for name in ('Desktop/新文件.txt', 'Documents/工作/深/预算 2026.xlsx', 'Downloads/node_modules/预算.js', 'Documents/.git/预算'):
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text('x')
    spotlight = SimpleNamespace(stdout='')
    monkeypatch.setattr(file_ops.subprocess, 'run', lambda *a, **k: spotlight)
    return SimpleNamespace(path=tmp_path, spotlight=spotlight)


def find(query, **options):
    return json.loads(file_ops.fs_search(query, **options))['results']


def test_new_files_are_found_without_spotlight(home):
    assert find('新文件') == [str(home.path / 'Desktop/新文件.txt')]
    assert find('2026 预算') == [str(home.path / 'Documents/工作/深/预算 2026.xlsx')]          # any order; no hidden or package folders
    assert find('*.txt') == [str(home.path / 'Desktop/新文件.txt')]
    assert find('工作', kind='file') == [] and find('工作', kind='dir')


def test_spotlight_adds_the_rest_once(home):
    far = home.path / 'elsewhere.txt'
    far.write_text('x')
    home.spotlight.stdout = f"{home.path / 'Desktop/新文件.txt'}\n{far}\n{home.path / 'gone.txt'}\n"
    assert find('txt') == [str(home.path / 'Desktop/新文件.txt'), str(far)]


def test_a_named_file_that_is_not_open_is_found_by_its_exact_name(home, monkeypatch):
    from core.computer_use import desktop_service as ds
    monkeypatch.setattr(ds, 'open_documents', lambda: [])
    for name in ('Desktop/c3.txt', 'Desktop/abc3.txt', 'Desktop/twin.txt', 'Documents/twin.txt'):
        (home.path / name).write_text('x')
    assert ds.document_scope('把桌面的 c3.txt 删掉') == ([str(home.path / 'Desktop/c3.txt')], [])
    assert str(home.path / 'Desktop/c3.txt') in ds.document_hint('把桌面的 c3.txt 删掉')
    assert ds.document_scope('把 none.txt 删掉') == ([], ['none.txt'])
    assert ds.document_scope('把桌面的 twin.txt 删掉')[0] == [str(home.path / 'Desktop/twin.txt')]
    assert ds.document_scope('把 twin.txt 删掉') == ([], ['twin.txt'])            # two of them: never chosen for the user
    hint = ds.document_hint('把 twin.txt 删掉')
    assert 'Desktop/twin.txt' in hint and 'Documents/twin.txt' in hint and '问' in hint


def test_names_said_without_spaces_and_new_files(home, monkeypatch):
    from core.computer_use import desktop_service as ds
    monkeypatch.setattr(ds, 'open_documents', lambda: [])
    for name in ('Desktop/c3.txt', 'Desktop/表.txt'):
        (home.path / name).write_text('x')
    assert ds.document_scope('把桌面的c3.txt删掉') == ([str(home.path / 'Desktop/c3.txt')], [])
    assert str(home.path / 'Desktop/c3.txt') in ds.document_hint('把桌面的c3.txt删掉')
    assert ds.document_scope('把预算表.txt删掉')[0] == []                         # 表.txt is another file
    assert ds.document_hint('在桌面新建 new.txt，写上 你好') == ''


@pytest.mark.parametrize('text', ['桌面 c3.txt 总共多少？把总数写进桌面的 total.txt', '把桌面的 c3.txt 按年龄排好，存成桌面的 sorted.txt',
                                  '看看桌面 c3.txt，把结果写到桌面total.txt', '把桌面的 c3.txt 复制一份，叫 copy.txt'])
def test_a_file_to_be_written_is_not_a_missing_file(home, text):
    """The hint said "not found, ask which file", and a model that obeys instructions stopped there."""
    from core.computer_use import desktop_service as ds
    (home.path / 'Desktop/c3.txt').write_text('1')
    hint = ds.document_hint(text)
    assert '没有找到' not in hint and str(home.path / 'Desktop/c3.txt') in hint


def test_a_missing_source_is_still_reported(home):
    from core.computer_use import desktop_service as ds
    assert 'gone.txt' in ds.document_hint('把 gone.txt 里的总数写进桌面的 total.txt')
    assert 'total.txt' not in ds.document_hint('把 gone.txt 里的总数写进桌面的 total.txt')
    assert ds.document_hint('查一下珠江有多长，写到桌面的 river.txt') == ''
