"""Defects the held-out task set showed on 2026-12-23, each reproduced with other wording than the held-out task."""
import asyncio
import json
from types import SimpleNamespace

import pytest

from core import intent
from core.memory import MemorySystem
from core.prompt_builder import PromptBuilder
from core.tool_executor import ToolExecutor
from core.tool_registry import create_default_registry
from core.tools import file_ops


@pytest.fixture
def executor(tmp_path, monkeypatch):
    monkeypatch.setenv('HOME', str(tmp_path))
    registry = create_default_registry(memory_system=SimpleNamespace(recall=lambda *a, **k: []))
    return ToolExecutor(registry)


def run(executor, name, **arguments):
    return asyncio.run(executor.execute(name, arguments))


@pytest.mark.parametrize('folder', ['~/.Trash', '~/Trash', '~/Desktop/废纸篓', '~/Downloads/回收站', '~/Desktop/Trash/old'])
def test_moving_into_a_trash_folder_is_a_deletion_and_waits_for_a_yes(executor, tmp_path, folder):
    f = tmp_path / 'Desktop' / 'old.zip'
    f.parent.mkdir()
    f.write_text('x')
    assert run(executor, 'fs_move', src=str(f), dest_dir=folder).outcome == 'needs_confirmation'
    assert run(executor, 'fs_apply', ops=[{'op': 'move', 'src': str(f), 'dest_dir': folder}]).outcome == 'needs_confirmation'
    assert f.exists()


@pytest.mark.parametrize('command', ['mv ~/Desktop/old.zip ~/.Trash/', 'find ~/Desktop -name "*.zip" -delete', 'unlink ~/a.txt'])
def test_shell_commands_that_delete_wait_for_a_yes(executor, monkeypatch, command):
    ran = []                                        # never run for real, even when the gate fails
    monkeypatch.setattr(executor.registry, 'get_handler', lambda name: lambda **kw: ran.append(kw) or 'ran')
    assert not ran and run(executor, 'exec', command=command).outcome == 'needs_confirmation'


def test_an_ordinary_move_does_not_ask(executor, tmp_path):
    f = tmp_path / 'Desktop' / 'a.txt'
    f.parent.mkdir()
    f.write_text('x')
    assert run(executor, 'fs_move', src=str(f), dest_dir='~/Documents').success
    assert (tmp_path / 'Documents' / 'a.txt').exists()


def test_copy_keeps_the_original_and_can_be_undone(tmp_path, monkeypatch):
    monkeypatch.setenv('HOME', str(tmp_path))
    f = tmp_path / 'Documents' / 'plan.md'
    f.parent.mkdir()
    f.write_text('计划')
    out = json.loads(file_ops.fs_copy(str(f), '~/Desktop', 'plan-2.md', workspace_dir=str(tmp_path / '.kage')))
    copy = tmp_path / 'Desktop' / 'plan-2.md'
    assert out['success'] and copy.read_text() == '计划' and f.read_text() == '计划'
    assert not json.loads(file_ops.fs_copy(str(f), '~/Desktop', 'plan-2.md', workspace_dir=str(tmp_path / '.kage')))['success']
    file_ops.fs_undo_last(workspace_dir=str(tmp_path / '.kage'))
    assert f.exists() and not copy.exists()


@pytest.mark.parametrize('text, old, left', [('买菜\n交房租\n遛狗\n', '交房租', '买菜\n遛狗\n'), ('甲\n乙', '乙', '甲\n'),
                                             ('交房租明天\n', '明天', '交房租\n')])
def test_removing_a_whole_line_leaves_no_blank_line(tmp_path, monkeypatch, text, old, left):
    monkeypatch.setenv('HOME', str(tmp_path))
    f = tmp_path / 'todo.txt'
    f.write_text(text)
    assert json.loads(file_ops.doc_replace(str(f), old, '', workspace_dir=str(tmp_path / '.kage')))['success']
    assert f.read_text() == left


def test_a_question_about_a_named_file_goes_to_the_file_tools(monkeypatch):
    monkeypatch.setattr(intent, 'cloud', lambda text: intent.Intent('calendar', 1.0, {}, 'cloud'))
    assert asyncio.run(intent.classify('plan.txt 里写的是几点集合')).name == 'other'
    monkeypatch.setattr(intent, 'cloud', lambda text: intent.Intent('wechat_send', 1.0, {}, 'cloud'))
    assert asyncio.run(intent.classify('微信告诉小周 plan.txt 我改好了')).name == 'wechat_send'


def test_a_known_fact_is_found_without_a_shared_word(tmp_path):
    memory = MemorySystem(workspace_dir=str(tmp_path))
    memory.add_fact('用户对花生过敏')
    for i in range(9):
        memory.add_fact(f'用户的第 {i} 个朋友叫阿{"甲乙丙丁戊己庚辛壬"[i]}')
    messages, _ = PromptBuilder(SimpleNamespace(load_user=lambda: '', load_soul=lambda: ''), memory, SimpleNamespace(has_tool=lambda n: False)).build('零食有什么要避开的', [])
    assert '花生' in messages[-1]['content']


def test_the_evaluation_routes_a_question_about_a_file_as_the_app_does():
    from core import intent
    guess = intent.Intent('calendar', 0.9, {}, 'local')
    assert intent.settle('打开的 notes.md 里说几点开会', guess).name == 'other'
    assert intent.settle('今天几点开会', guess).name == 'calendar'
    import inspect

    from core import assistant
    assert 'intents.settle' in inspect.getsource(assistant.evaluation_app)


def test_the_backend_ends_when_asked_to():
    """SDL takes an unhandled SIGTERM and ignores it, so ours is set before anything loads it."""
    import ast
    import pathlib
    main = next(n for n in ast.parse(pathlib.Path('main.py').read_text('utf-8')).body
                if isinstance(n, ast.FunctionDef) and n.name == 'main')
    assert 'SIGTERM' in ast.unparse(ast.Module(main.body[:2], []))


def test_a_copy_made_in_this_request_may_be_edited(tmp_path, monkeypatch):
    """"Copy it and change the copy": the copy is the request's own file, the original stays protected."""
    monkeypatch.setenv('HOME', str(tmp_path))
    f = tmp_path / 'Documents' / 'plan.md'
    f.parent.mkdir()
    f.write_text('计划')
    kage = str(tmp_path / '.kage')
    file_ops.set_doc_scope([])
    try:
        assert json.loads(file_ops.fs_copy(str(f), '~/Desktop', 'plan-2.md', workspace_dir=kage))['success']
        assert json.loads(file_ops.doc_replace('~/Desktop/plan-2.md', '计划', '新计划', workspace_dir=kage))['success']
        assert json.loads(file_ops.doc_replace(str(f), '计划', '新计划', workspace_dir=kage))['error'] == 'OutOfScope'
    finally:
        file_ops.set_doc_scope(None)
    assert f.read_text() == '计划'


def test_a_new_folder_is_a_folder_and_can_be_undone(tmp_path, monkeypatch):
    monkeypatch.setenv('HOME', str(tmp_path))
    (tmp_path / 'Desktop').mkdir()
    kage = str(tmp_path / '.kage')
    assert json.loads(file_ops.fs_mkdir('~/Desktop/语文', workspace_dir=kage))['success']
    assert (tmp_path / 'Desktop' / '语文').is_dir()
    assert json.loads(file_ops.fs_mkdir('~/Desktop/语文', workspace_dir=kage))['error'] == 'Exists'
    file_ops.fs_undo_last(workspace_dir=kage)
    assert not (tmp_path / 'Desktop' / '语文').exists()
