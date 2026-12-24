"""A named file that is missing is never replaced by one with a similar name, and talk never claims work."""
import asyncio
import json
from types import SimpleNamespace

import pytest

from core import intent as intents
from core.computer_use import desktop_service
from core.skills import chat, task
from core.tool_executor import ToolExecutor
from core.tools import file_ops


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv('HOME', str(tmp_path))
    monkeypatch.setattr(desktop_service, 'open_documents', lambda *a, **k: [])
    for folder in ('Desktop', 'Documents', 'Downloads', 'Pictures'):
        (tmp_path / folder).mkdir()
    yield tmp_path
    file_ops.set_doc_scope(None)
    file_ops.set_asked_for('', [])


def attempt(home, request, name, arguments):
    """What the executor answers when the model makes this call while working on this request."""
    from core.tool_registry import create_default_registry, register_everyday_tools
    registry = create_default_registry()
    register_everyday_tools(registry)
    tools = ToolExecutor(registry)
    return asyncio.run(task._within(request, [], SimpleNamespace(doc_scope=True), tools.execute(name, arguments)))


@pytest.mark.parametrize('request_, there, name, arguments', [
    ('把桌面的 invoice.pdf 移到文稿', 'invoice-old.pdf', 'fs_move', {'src': '~/Desktop/invoice-old.pdf', 'dest_dir': '~/Documents'}),
    ('把 thesis.docx 移到文稿', 'thesis-old.txt', 'fs_move', {'src': '~/Desktop/thesis-old.txt', 'dest_dir': '~/Documents'}),
    ('把桌面的invoice.pdf复制到文稿', 'voice.pdf', 'fs_copy', {'src': '~/Desktop/voice.pdf', 'dest_dir': '~/Documents'}),
    ('删掉旧发票.pdf', '发票.pdf', 'fs_trash', {'path': '~/Desktop/发票.pdf'}),
    ('把 a.png 改名为 b.png', 'c.png', 'fs_rename', {'path': '~/Desktop/c.png', 'new_name': 'b.png'}),
    ('把 invoice.pdf 移到文稿', 'x.pdf', 'fs_apply', {'ops': [{'op': 'move', 'src': '~/Desktop/x.pdf', 'dest_dir': '~/Documents'}]}),
    ('把 invoice.pdf 移到文稿', 'x.pdf', 'exec', {'command': 'cd ~/Desktop && mv x.pdf ~/Documents/'}),
])
def test_another_file_is_not_taken_for_the_missing_one(home, request_, there, name, arguments):
    (home / 'Desktop' / there).write_text('1')
    done = attempt(home, request_, name, arguments)
    assert not done.success and done.error_type == 'NotTheNamedFile' and '没有找到' in done.error_message
    assert (home / 'Desktop' / there).exists() and not list((home / 'Documents').iterdir())


@pytest.mark.parametrize('request_, there, src', [
    ('把桌面的 Invoice.PDF 移到文稿', 'Desktop/invoice.pdf', '~/Desktop/invoice.pdf'),
    ('把 my report.pdf 移到文稿', 'Desktop/my report.pdf', '~/Desktop/my report.pdf'),
    ('麻烦你把我桌面上那个发票.pdf移到文稿', 'Desktop/发票.pdf', '~/Desktop/发票.pdf'),
    ('把图片里的 a.png 移到文稿', 'Pictures/a.png', '~/Pictures/a.png'),               # not one of the searched folders
    ('把桌面的截图移到文稿', 'Desktop/shot.png', '~/Desktop/shot.png'),                 # no name was given
    ('把桌面的图片都移到文稿，清单写进 list.txt', 'Desktop/shot.png', '~/Desktop/shot.png'),
    ('把桌面的图片都移到文稿，清单存 list.txt', 'Desktop/shot.png', '~/Desktop/shot.png'),
    ('按 names.txt 里写的把图片移到文稿', 'Desktop/shot.png', '~/Desktop/shot.png'),
])
def test_the_file_the_user_meant_still_moves(home, request_, there, src):
    (home / there).write_text('1')
    if 'names.txt' in request_:
        (home / 'Desktop/names.txt').write_text('shot.png')
    done = attempt(home, request_, 'fs_move', {'src': src, 'dest_dir': '~/Documents'})
    assert done.success, done.error_message


def test_the_limit_ends_with_the_request(home):
    (home / 'Desktop/invoice-old.pdf').write_text('1')
    move = {'src': '~/Desktop/invoice-old.pdf', 'dest_dir': '~/Documents'}
    assert not attempt(home, '把 invoice.pdf 移到文稿', 'fs_move', move).success
    assert attempt(home, '对，就移 invoice-old.pdf', 'fs_move', move).success


# --- talk ---------------------------------------------------------------------------------------------------------
def talk(answer, on_text=None):
    def generate(messages, on_text=None, **_):
        for piece in [answer[i:i + 3] for i in range(0, len(answer), 3)] if on_text else []:
            on_text(piece)
        return SimpleNamespace(text=answer, error=None)
    app = SimpleNamespace(model=SimpleNamespace(generate=generate), memory=SimpleNamespace(recall=lambda *a: []))
    return asyncio.run(chat.run(SimpleNamespace(text='x', history=[], on_text=on_text), app))


@pytest.mark.parametrize('answer', [
    '好的，我已经为您开启了静音模式。\n祝您和宝宝做个好梦！', '已帮你把文件复制到桌面。', '好，已经静音了。', '我这就帮你关掉声音。',
    '好的，正在为你查询最新的信息。', '马上为你打开。'])
def test_talk_that_claims_work_goes_to_the_tools_unsaid(answer):
    said = []
    assert talk(answer, said.append) is None and said == []


@pytest.mark.parametrize('answer', [
    '已经很晚了，早点休息吧。', '罗马帝国在 476 年已经灭亡了。', '冬天很冷，多穿一点再出门。你还可以带把伞',
    '微信是腾讯做的，2011 年发布。', '你已经做得很好了！', '我可以帮你写一首诗，想要什么主题？'])
def test_ordinary_talk_is_said_as_before(answer):
    said = []
    assert talk(answer, said.append).text == answer and ''.join(said) == answer


def test_looking_something_up_is_not_talk():
    guess = intents.Intent('chat', 1.0, {}, 'local')
    for text in ('查查《活着》的作者还写过什么', '帮我搜一下附近的书店', '上网查一下油价'):
        assert intents.settle(text, guess).name == 'other'
    for text in ('检查作文要注意什么', '调查报告怎么写', '讲个笑话'):
        assert intents.settle(text, guess).name == 'chat'


def test_the_loop_does_not_let_a_claim_pass_either():
    """However the wish was put: "已经为您..." without a call is not true."""
    from core.agentic_loop import AgenticLoop, Task
    claims = AgenticLoop._claims
    loop = SimpleNamespace(_asks_for_action=AgenticLoop._asks_for_action)
    assert claims(loop, Task('宝宝睡着了，电脑别响', [], 0), '我已经为您开启了静音模式。')
    looked = [{'name': 'fs_search', 'success': True}]
    assert not claims(loop, Task('合同在哪', [], 0, looked), '已经为您找到了，在桌面上。')
    assert not claims(loop, Task('宝宝睡着了', [], 0), '那你也早点休息，已经很晚了。')


def test_the_computer_is_asked_to_be_quiet():
    from core.quick_commands import match
    for text in ('宝宝睡着了，电脑别响', '图书馆里，让电脑不要出声', '电脑别吵了！'):
        assert match(text) == {'target': 'volume', 'action': 'mute'}
    for text in ('明天开会的时候，电脑别响', '他说电脑别响', '电脑别响是什么意思', '宝宝睡着了', '你别吵了'):
        assert match(text) is None
