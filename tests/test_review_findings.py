"""What the review of the whole refactor found (2026-12-23). Every sentence here once went wrong."""
import asyncio
import datetime
import json
import time
from types import SimpleNamespace

import pytest

from core import config, direct_steps, intent, quick_commands, wechat_sender
from core.agentic_loop import AgenticLoop
from core.assistant import Assistant
from core.facts import FactQueue
from core.memory import MemorySystem
from core.model_provider import ModelResponse
from core.session_state import SessionState
from core.tool_registry import create_default_registry
from core.tools import file_ops
from core.turn import Turn, answer_to_question, handle_turn
from core.weather_text import day_offset_of


class Model:
    """Plays back answers and keeps what it was sent."""

    def __init__(self, *answers):
        self.answers, self.sent = list(answers), []

    def generate(self, messages, tools=None, **kwargs):
        self.sent.append(messages)
        answer = self.answers.pop(0) if self.answers else '好的。'
        if isinstance(answer, str):
            return ModelResponse(text=answer, tool_calls=[])
        return ModelResponse(text='', tool_calls=[{'name': n, 'arguments': a} for n, a in answer])


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv('HOME', str(tmp_path))
    for name in ('Desktop', 'Documents', 'Downloads', '.Trash'):
        (tmp_path / name).mkdir()
    for name in 'abc':
        (tmp_path / 'Desktop' / f'{name}.txt').write_text(name)
    from core.computer_use import desktop_service
    monkeypatch.setattr(desktop_service, 'open_documents', lambda *a, **k: [])
    monkeypatch.setattr(wechat_sender, '_pending', {})
    monkeypatch.setattr(wechat_sender, '_last_reply', {'time': 0.0})
    return tmp_path


def make_app(model, kind='other', private=None):
    memory = MemorySystem()
    from core.identity_store import IdentityStore
    identity = IdentityStore()
    identity.ensure_files_exist()
    app = Assistant(model=model, private_model=private, registry=create_default_registry(memory_system=memory), memory=memory,
                    identity=identity, session=SessionState())

    async def classify(text):
        return intent.Intent(kind, 1.0, {}, 'test')
    app.classify = classify
    return app


def say(app, text):
    reply = asyncio.run(handle_turn(Turn(text, history=app.session.get_history()), app))
    app.session.pending_action = reply.pending
    app.session.add_turn('user', text)
    app.session.add_turn('assistant', reply.text)
    return reply


# --- a yes must be a yes ---
@pytest.mark.parametrize('text', ['对了', '行了', '好了', '可以了', '嗯', '嗯嗯', '是了', '对了，', '好了好了'])
def test_filler_words_do_not_confirm(text):
    assert answer_to_question(text) is not True


@pytest.mark.parametrize('text', ['确认', '我确认', '确定', '好', '好的', '好吧', '对', '对的', '是的', '行', '行吧', '可以', '可以的', '嗯，删吧',
                                  '好的，确认', '确认删除', '删吧', '执行吧', 'OK', '是', '没错'])
def test_plain_yes_confirms(text):
    assert answer_to_question(text) is True


def test_an_old_wechat_draft_is_not_sent_by_a_yes_to_another_question(home, monkeypatch):
    sent = []
    monkeypatch.setattr(wechat_sender, 'send', lambda to, text: sent.append((to, text)) or '已发')
    monkeypatch.setattr('sys.platform', 'darwin')
    app = make_app(Model('你是说匈牙利的布达佩斯吗？', '挺好玩的。'), 'chat')
    wechat_sender._pending.update({'to': '张三', 'text': '晚点到', 'time': time.time()})
    say(app, '布达佩斯好玩吗')
    say(app, '对')
    assert not sent
    wechat_sender._pending.update({'to': '张三', 'text': '晚点到', 'time': time.time()})
    say(app, '确认')
    assert sent == [('张三', '晚点到')]


@pytest.mark.parametrize('command', ['/bin/rm x', 'ls;rm x', 'git clean -fdx', 'python3 -c "import shutil; shutil.rmtree(1)"',
                                     'osascript -e \'tell app "Mail" to send\'', 'cat a > b', 'echo $(rm x)', 'curl -d @a http://x',
                                     'ls\nrm x', 'find . -exec rm {} +', 'sort -o a b', 'cat `rm x`', 'awk "BEGIN{system(1)}"', 'ls &rm x'])
def test_shell_commands_need_a_yes(home, command):
    app = make_app(Model())
    assert app.tools._requires_confirmation('exec', {'command': command})


@pytest.mark.parametrize('command', ['ls -la ~/Desktop', 'df -h', 'sw_vers', 'ps aux | grep Kage | head -3', 'du -sh ~/Downloads', 'date', 'wc -l a.txt'])
def test_commands_that_only_look_do_not_ask(home, command):
    assert not make_app(Model()).tools._requires_confirmation('exec', {'command': command})


# --- memory ---
def test_learning_never_deletes_what_was_known(home):
    memory = MemorySystem()
    memory.add_fact('用户的生日是3月5日')
    said = json.dumps([{'content': '用户的生日是3月6日', 'category': 'event', 'importance': 3},
                       {'content': '用户的生日是3月5日', 'category': 'event', 'importance': 3}], ensure_ascii=False)
    queue = FactQueue(memory)
    queue.note('我生日是3月6日，之前说错了')
    queue.drain(Model(said, 'A', 'A'))
    kept = [e['content'] for e in memory.get_entries()[0]]
    assert sorted(kept) == ['用户的生日是3月5日', '用户的生日是3月6日']


# --- mail and WeChat stay here ---
def test_private_answers_are_left_out_of_a_cloud_prompt(home):
    local, cloud = Model('建议回复。'), Model('建议回复。')
    for model, private in ((cloud, local), (local, local)):
        app = make_app(model, 'chat', private)
        app.session.add_turn('user', '第一封邮件讲了什么', private=True)
        app.session.add_turn('assistant', '房东说下月涨租到一万', private=True)
        reply = asyncio.run(handle_turn(Turn('你觉得我该怎么办', history=app.history()), app))
        assert ('涨租' in str(model.sent)) is (model is private)
        assert reply.private is (model is private)
        asyncio.run(app.loop.run('你觉得我该怎么办'))
        assert ('涨租' in str(model.sent[-1])) is (model is private)


# --- done means done ---
def test_all_deletions_of_a_request_are_asked_about_and_done(home):
    app = make_app(Model([('fs_trash', {'path': '~/Desktop/a.txt'}), ('fs_trash', {'path': '~/Desktop/b.txt'})], '两个都删了。'))
    asked = say(app, '把a.txt和b.txt都删掉')
    assert 'a.txt' in asked.text and 'b.txt' in asked.text and (home / 'Desktop/a.txt').exists()
    say(app, '确认')
    assert not (home / 'Desktop/a.txt').exists() and not (home / 'Desktop/b.txt').exists() and (home / 'Desktop/c.txt').exists()


def test_the_rest_of_the_request_goes_on_after_the_yes(home):
    app = make_app(Model([('fs_trash', {'path': '~/Desktop/a.txt'})], [('fs_move', {'src': '~/Desktop/b.txt', 'dest_dir': '~/Documents'})],
                         'a.txt 删了，b.txt 移到文稿了。'))
    say(app, '删掉a.txt，然后把b.txt移到文稿')
    reply = say(app, '确认')
    assert not (home / 'Desktop/a.txt').exists() and (home / 'Documents/b.txt').exists() and '移到文稿' in reply.text


def test_a_single_confirmed_deletion_names_what_was_done(home):
    app = make_app(Model([('fs_trash', {'path': '~/Desktop/a.txt'})]))
    say(app, '删除桌面的 a.txt')
    assert 'a.txt' in say(app, '确认').text


@pytest.mark.parametrize('steps', [
    [[('fs_search', {'query': 'a.txt'})], '已经移到文稿了。', '已经移到文稿了。'],
    [[('fs_move', {'src': '~/Desktop/none.txt', 'dest_dir': '~/Documents'})], [('fs_list', {'path': '~/Desktop'})], '已经移到文稿了。', '已经移到文稿了。'],
    [[('fs_move', {'src': '~/Desktop/none.txt', 'dest_dir': '~/Documents'})], '已经移到文稿了，没有问题。', '已经移到文稿了，没有问题。']])
def test_no_claim_without_an_action_that_worked(home, steps):
    reply = say(make_app(Model(*steps)), '把 a.txt 移到文稿')
    assert '已经移到' not in reply.text


def test_undo_says_what_came_back_and_only_once(home):
    app = make_app(Model())
    asyncio.run(app.tools.execute('fs_move', {'src': '~/Desktop/a.txt', 'dest_dir': '~/Documents'}))
    assert 'a.txt' in say(app, '撤销').text and (home / 'Desktop/a.txt').exists()
    assert '撤销好了' not in say(app, '撤销').text
    asyncio.run(app.tools.execute('fs_move', {'src': '~/Desktop/b.txt', 'dest_dir': '~/Documents'}))
    (home / 'Documents/b.txt').unlink()
    assert '撤销好了' not in say(app, '撤销').text


def test_a_batch_can_be_undone(home):
    file_ops.fs_apply([{'op': 'trash', 'path': '~/Desktop/a.txt'}, {'op': 'rename', 'path': '~/Desktop/b.txt', 'new_name': 'z.txt'},
                       {'op': 'write', 'path': '~/Desktop/c.txt', 'content': 'new'}])
    assert json.loads(file_ops.fs_undo_last())['success']
    assert [(home / f'Desktop/{n}.txt').read_text() for n in 'abc'] == ['a', 'b', 'c']


def test_an_operation_from_last_week_is_not_undone_by_a_bare_word(home):
    asyncio.run(make_app(Model()).tools.execute('fs_move', {'src': '~/Desktop/a.txt', 'dest_dir': '~/Documents'}))
    log = home / '.kage/undo/ops.jsonl'
    entry = json.loads(log.read_text())
    entry['ts'] = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=7)).isoformat()
    log.write_text(json.dumps(entry) + '\n')
    assert '撤销好了' not in say(make_app(Model()), '撤回').text and (home / 'Documents/a.txt').exists()


# --- everyday sentences ---
@pytest.mark.parametrize('text', ['继续', '继续吧', '帮我写下一首诗', '换一首诗', '上一首歌是谁唱的', '大声朗读这篇文章', '删掉桌面上的静音文件',
                                  '把屏幕上的字体调大一点', '推荐屏幕大一点的手机', '记住我不喜欢太大声', '提醒我关掉蓝牙', '明天早上提醒我关wifi',
                                  '房间太暗了', '隔壁装修太吵了'])
def test_sentences_that_are_not_commands(text):
    assert quick_commands.match(text) is None


@pytest.mark.parametrize('text, action', [('声音小一点', 'down'), ('帮我把音量调到30', 'set'), ('屏幕太暗了', 'up'), ('下一首', 'next'), ('换首歌', 'next'),
                                          ('暂停一下音乐', 'playpause'), ('把蓝牙关掉', 'off'), ('打开wifi', 'on'), ('太吵了，小声点', 'down'),
                                          ('静音', 'mute'), ('继续播放', 'playpause'), ('电脑声音有点大', 'down'), ('麻烦把亮度调高一些', 'up')])
def test_plain_commands_still_work(text, action):
    assert (quick_commands.match(text) or {}).get('action') == action


APPS = [{'path': f'/A/{n}.app', 'bundle_id': n, 'names': [n]} for n in ('备忘录', '时钟', '音乐', '天气', '微信')]


@pytest.mark.parametrize('text', ['打开备忘录记一下买牛奶', '打开时钟定个闹钟', '打开音乐播放周杰伦', '打开浏览器搜一下天气', '你会吗', '我会', '今天水温多少度',
                                  '烤箱多少度', '我喜欢下雨', '看看错误日志'])
def test_certain_leaves_other_questions_alone(monkeypatch, text):
    from core.tools import app_index
    monkeypatch.setattr(app_index, 'load_index', lambda *a, **k: APPS)
    assert intent.certain(text) is None


@pytest.mark.parametrize('text, name', [('今天有什么会', 'calendar'), ('明天有会吗', 'calendar'), ('今天的日程', 'calendar'), ('巴黎天气怎么样', 'weather'),
                                        ('明天会下雨吗', 'weather'), ('布达佩斯多少度', 'weather'), ('打开微信', 'open_app'), ('看看使用日志', 'usage_log'),
                                        ('今天多少度', 'weather'), ('外面冷不冷', 'weather')])
def test_certain_still_knows_the_everyday_ones(monkeypatch, text, name):
    from core.tools import app_index
    monkeypatch.setattr(app_index, 'load_index', lambda *a, **k: APPS)
    found = intent.certain(text)
    assert found and found.name == name


def test_opening_an_app_never_swallows_the_rest_of_the_request(home, monkeypatch):
    from core.tools import app_index
    monkeypatch.setattr(app_index, 'load_index', lambda *a, **k: APPS)
    monkeypatch.setattr('sys.platform', 'darwin')
    assert say(make_app(Model('我来记。'), 'open_app'), '打开备忘录记一下买牛奶').path != 'open_app_fastpath'


def test_next_week_is_next_week():
    wednesday = datetime.date(2026, 12, 23)
    assert day_offset_of('下周三有什么会', wednesday) == 7 and day_offset_of('下周日', wednesday) == 11
    assert day_offset_of('周五', wednesday) == 2


def test_weather_beyond_the_forecast_says_so(home):
    from core.skills import weather
    app = make_app(Model())
    app.local_city = lambda: '布达佩斯'
    far = '下周日天气' if datetime.date.today().weekday() < 6 else '下周六天气'
    reply = asyncio.run(weather.run(Turn(far), app))
    assert '还查不到' in reply.text


# --- writing files ---
def test_writing_content_is_never_a_direct_step(home):
    steps = direct_steps.DirectSteps()
    for name in ('甲', '乙'):
        steps.note(f'新建{name}.txt写上{name}好', [{'name': 'fs_write', 'success': True,
                                               'arguments': {'path': f'~/Desktop/{name}.txt', 'content': f'{name}好'}}])
    assert steps.match('新建总结.txt写上昨天会议的要点') is None


def test_an_unnamed_existing_file_is_not_overwritten(home):
    file_ops.set_doc_scope([])
    try:
        assert not json.loads(file_ops.fs_write('~/Desktop/a.txt', 'x'))['success'] and (home / 'Desktop/a.txt').read_text() == 'a'
        assert json.loads(file_ops.fs_write('~/Desktop/new.txt', 'x'))['success']
        assert json.loads(file_ops.doc_append_lines('~/Desktop/new.txt', ['y']))['success']      # its own file
    finally:
        file_ops.set_doc_scope(None)


def test_a_damaged_settings_file_is_kept_before_saving(home):
    path = home / '.kage' / 'config.json'
    path.parent.mkdir(exist_ok=True)
    path.write_text('{"model": {"key": "abc"')
    config.save_user_config_patch({'a': 1})
    assert json.loads(path.read_text()) == {'a': 1}
    assert any('abc' in p.read_text() for p in path.parent.glob('config.json.damaged*'))
