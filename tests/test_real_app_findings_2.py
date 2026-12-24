"""Found by using the real app on 2026-12-24: too little room for the model, names said after a folder, and a silent wait."""
import asyncio
import io
import threading
import time
import urllib.error
from types import SimpleNamespace

import pytest

from core import folder_access
from core.agentic_loop import AgenticLoop, Task
from core.computer_use import desktop_service
from core.local_model_runtime import LocalModelRuntime
from core.model_provider import ModelResponse, OpenAICompatibleProvider
from core.skills import task as task_skill


# --- room for the model -------------------------------------------------------------------------------------------
def test_both_slots_share_the_whole_context(tmp_path):
    command = LocalModelRuntime(tmp_path, lambda _: None).build_command('llama-server', 'm.gguf', {})
    assert command[command.index('-c') + 1] == '8192' and '--kv-unified' in command
    assert '--no-cache-idle-slots' in command            # sharing would empty the other slot at every request


def test_a_request_that_is_too_long_is_reported_as_such(monkeypatch):
    body = b'{"error":{"code":400,"message":"request (4110 tokens) exceeds the available context size (4096 tokens)","type":"exceed_context_size_error"}}'

    def refuse(*a, **k):
        raise urllib.error.HTTPError('http://x', 400, 'Bad Request', {}, io.BytesIO(body))
    monkeypatch.setattr('urllib.request.urlopen', refuse)
    monkeypatch.setattr('core.model_provider.wake_local_model', lambda *_: None)
    answer = OpenAICompatibleProvider(api_key='x', model_name='m', base_url='http://127.0.0.1:1/v1').generate([{'role': 'user', 'content': 'x'}])
    assert answer.error.startswith('ContextTooLong')


def loop_with(answers, seen):
    def generate(messages, **_):
        seen.append(list(messages))
        return answers.pop(0)
    session = SimpleNamespace(get_history=lambda: [])
    return AgenticLoop(SimpleNamespace(generate=generate), None, None, session)


def talk():
    return [{'role': 'system', 'content': 's'}, {'role': 'user', 'content': '旧'}, {'role': 'assistant', 'content': '旧答'},
            {'role': 'user', 'content': '新'}]


def test_too_long_drops_the_old_talk_and_tries_again():
    seen = []
    loop = loop_with([ModelResponse(text='', error='ContextTooLong: x'), ModelResponse(text='好的')], seen)
    result = asyncio.run(loop._drive(Task('新', talk(), 3), []))
    assert result.final_text == '好的'
    assert [m['content'] for m in seen[1]] == ['s', '新']


def test_too_long_even_alone_says_so():
    loop = loop_with([ModelResponse(text='', error='ContextTooLong: x')] * 2, [])
    result = asyncio.run(loop._drive(Task('新', talk(), 3), []))
    assert '太多' in result.final_text and '没有回应' not in result.final_text


# --- a name said after its folder -----------------------------------------------------------------------------------
@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv('HOME', str(tmp_path))
    monkeypatch.setattr(desktop_service, 'open_documents', lambda *a, **k: [])
    for folder in ('Desktop', 'Documents', 'Downloads'):
        (tmp_path / folder).mkdir()
    (tmp_path / 'Desktop/试用').mkdir()
    monkeypatch.setattr(folder_access, '_ready', set())
    monkeypatch.setattr(folder_access, '_asking', {})
    return tmp_path


@pytest.mark.parametrize('request_', ['把桌面 试用 文件夹里的纪要.txt 移到归档', '把试用里的纪要.txt移到归档', '把试用文件夹里纪要.txt 移到归档',
                                      '把桌面上试用文件夹里面的纪要.txt删掉'])
def test_a_file_said_after_its_folder_is_found(home, request_):
    file = home / 'Desktop/试用/纪要.txt'
    file.write_text('x')
    assert desktop_service.missing_files(request_) == []
    assert desktop_service.document_scope(request_) == ([str(file)], [])


def test_a_missing_one_is_named_without_its_folder(home):
    assert desktop_service.missing_files('把桌面 试用 文件夹里的购房合同.pdf 移到归档') == ['购房合同.pdf']


def test_part_of_a_name_is_still_not_the_file(home):
    (home / 'Desktop/作文.txt').write_text('x')
    assert desktop_service.missing_files('把初中作文.txt 移到文稿') == ['初中作文.txt']


# --- waiting for the permission question ---------------------------------------------------------------------------
def ask(text):
    return asyncio.run(folder_access.blocked(text, patience=0.2))


def test_an_open_question_is_told_and_not_waited_for(home, monkeypatch):
    answered = threading.Event()
    monkeypatch.setattr(folder_access, '_look', lambda path: answered.wait(5))
    started = time.monotonic()
    said = ask('把桌面的 a.txt 移到文稿')
    assert '允许' in said and '桌面' in said and time.monotonic() - started < 2
    assert '允许' in ask('把桌面的 a.txt 移到文稿')               # still open: no second question, no long wait
    answered.set()
    time.sleep(0.1)
    assert ask('把桌面的 a.txt 移到文稿') == ''


def test_a_refused_folder_is_told_not_called_empty(home, monkeypatch):
    def refuse(path):
        raise PermissionError(path)
    monkeypatch.setattr(folder_access, '_look', refuse)
    assert '系统设置' in ask('把下载里的 a.txt 删掉')


def test_requests_without_files_never_ask(home, monkeypatch):
    monkeypatch.setattr(folder_access, '_look', lambda path: pytest.fail('looked'))
    assert ask('十分钟后提醒我喝水') == ''


def test_a_task_answers_instead_of_hanging(home, monkeypatch):
    async def closed(text, **_):
        return '请允许'
    monkeypatch.setattr(folder_access, 'blocked', closed)
    turn = SimpleNamespace(id='t', text='把桌面的 a.txt 移到文稿', emotion='neutral')
    reply = asyncio.run(task_skill.run(turn, SimpleNamespace(saw_private=lambda: True, trajectories=None)))
    assert reply.text == '请允许'


# --- saying it is done without doing it ------------------------------------------------------------------------------
MOVE = '把桌面 kage试用 文件夹里的会议纪要.txt 移到里面的归档文件夹'


@pytest.mark.parametrize('said', ['已找到桌面 kage试用 文件夹里的会议纪要.txt，并移动到归档文件夹。', '会议纪要.txt 已移到归档文件夹。',
                                  '找到了文件，已经把它放进归档。', '已将文件移动至归档。'])
def test_a_claim_without_any_tool_is_sent_back(said):
    seen = []
    loop = loop_with([ModelResponse(text=said), ModelResponse(text=said)], seen)
    result = asyncio.run(loop._drive(Task(MOVE, [{'role': 'system', 'content': 's'}, {'role': 'user', 'content': MOVE}], 1), []))
    assert len(seen) == 2 and '没做成' in result.final_text


@pytest.mark.parametrize('request_, said', [
    (MOVE, '归档文件夹有两个，要移到哪一个？'), (MOVE, '没有找到会议纪要.txt。'), ('会议纪要.txt 里写了什么', '里面写着已改到周五开会。'),
    ('帮我写一句生日祝福', '祝你生日快乐，天天开心。')])
def test_honest_answers_pass(request_, said):
    seen = []
    loop = loop_with([ModelResponse(text=said)], seen)
    assert asyncio.run(loop._drive(Task(request_, [{'role': 'system', 'content': 's'}, {'role': 'user', 'content': request_}], 1), [])).final_text == said


def test_old_talk_that_teaches_only_talking_is_left_out_at_last():
    """After a restart earlier work is only words ("移好了"), and the model copies that instead of calling a tool."""
    seen, said = [], '已移到归档文件夹。'
    loop = loop_with([ModelResponse(text=said), ModelResponse(text=said), ModelResponse(text='归档文件夹有两个，要哪一个？')], seen)
    talk_ = [{'role': 'system', 'content': 's'}, {'role': 'user', 'content': '旧'}, {'role': 'assistant', 'content': '移好了'},
             {'role': 'user', 'content': MOVE}]
    result = asyncio.run(loop._drive(Task(MOVE, talk_, 3), []))
    assert [m['content'] for m in seen[2]] == ['s', MOVE]
    assert result.final_text == '归档文件夹有两个，要哪一个？'
