"""One request from start to finish (core.turn), with stand-ins for tools and the model."""
import asyncio
from types import SimpleNamespace

import pytest

from core import intent as intents
from core.assistant import Cache
from core.interaction_state import make_pending_confirm_tool, make_pending_video_followup
from core.session_state import SessionState
from core.turn import Turn, answer_to_question, handle_turn


class Tools:
    def __init__(self, results=None):
        self.calls, self.results = [], results or {}

    async def execute(self, name, arguments, require_confirmation=None):
        confirmed = bool(require_confirmation) and await require_confirmation(name, arguments)
        self.calls.append((name, arguments, confirmed))
        base = dict(success=True, result='{}', error_type=None, error_message=None, outcome='ok')
        return SimpleNamespace(**(base | self.results.get(name, {})))


@pytest.fixture
def app(monkeypatch):
    from core import skills
    app = SimpleNamespace(saw_private=lambda: False, tools=Tools(), session=SessionState(), model=None, cache=Cache(), direct=None, desktop=None, doc_scope=False, can_run_in_background=False,
                          asked=[], looped=[], kind='other')

    async def classify(text):
        app.asked.append(text)
        return intents.Intent(app.kind)
    app.classify = classify

    async def loop(turn, _app):
        from core.turn import Reply
        app.looped.append(turn.text)
        return Reply('循环做完了', 'agentic_loop')
    monkeypatch.setattr(skills.task, 'run', loop)
    monkeypatch.setattr('core.skills.desktop.follow_up', lambda text, app: None)
    return app


def say(app, text):
    return asyncio.run(handle_turn(Turn(text), app))


TRASH = ('fs_trash', {'path': '/tmp/a.txt'})


@pytest.mark.parametrize('text', ['确认', '好的，确认', '嗯，删吧', '我确认删除', '是的', '行吧'])
def test_only_a_plain_yes_runs_what_was_asked_about(app, text):
    app.session.pending_action = make_pending_confirm_tool(*TRASH)
    assert say(app, text).path == 'pending_confirm_execute'
    assert app.tools.calls == [(*TRASH, True)]


@pytest.mark.parametrize('text', ['我不确认', '先别确认', '取消', '算了吧', '不要', '别删'])
def test_a_no_runs_nothing(app, text):
    app.session.pending_action = make_pending_confirm_tool(*TRASH)
    assert say(app, text).path == 'pending_confirm_cancel'
    assert app.tools.calls == [] and app.session.pending_action is None


def test_another_request_drops_the_question_and_a_later_yes_does_nothing(app):
    app.session.pending_action = make_pending_confirm_tool(*TRASH)
    assert say(app, '确认一下明天的会').path == 'agentic_loop'
    say(app, '确认')
    assert app.tools.calls == []


def test_a_confirmed_action_that_did_not_work_is_reported(app):
    app.tools = Tools({'fs_trash': {'result': '{"error": "NotFound", "message": "文件不存在"}', 'outcome': 'no_results'}})
    app.session.pending_action = make_pending_confirm_tool(*TRASH)
    assert say(app, '确认').text.startswith('没做成')


def test_volume_needs_no_model_and_no_routing(app):
    reply = say(app, '声音小一点')
    assert reply.path == 'command_fastpath' and app.asked == []
    assert app.tools.calls == [('system_control', {'target': 'volume', 'action': 'down'}, False)]


@pytest.mark.parametrize('text', ['声音不错', '音量现在多少', '亮度调低一点然后打开备忘录', '蓝牙耳机连不上', '不要关蓝牙'])
def test_remarks_questions_and_double_requests_are_not_commands(app, text):
    assert say(app, text).path == 'agentic_loop' and app.tools.calls == []


def test_undo(app):
    assert say(app, '撤销刚才的操作').text == '撤销好了。'
    assert app.tools.calls[0][0] == 'fs_undo_last'


def test_open_after_a_found_video(app):
    app.session.pending_action = make_pending_video_followup(source='youtube', sort='', last_url='https://v/1', last_title='猫')
    assert say(app, '播放吧').path == 'video_followup_open_last'
    assert app.tools.calls == [('open_url', {'url': 'https://v/1'}, False)]


def test_correction_searches_again_with_the_right_name(app):
    app.tools = Tools({'search': {'result': '{"items": [{"title": "曹操说 新一期", "url": "https://v/2", "snippet": "曹操说"}]}'}})
    app.session.pending_action = make_pending_video_followup(source='youtube', sort='latest', last_url='https://v/1')
    reply = say(app, '不是这个，是曹操说')
    assert '曹操说' in reply.text and app.tools.calls[0][1]['query'] == '曹操说' and app.tools.calls[0][1]['sort'] == 'latest'
    assert reply.pending.last_url == 'https://v/2'


def test_moving_video_files_is_not_a_video_search(app):
    assert say(app, '把视频文件夹里的 a.mp4 移到桌面').path == 'agentic_loop'


def test_a_failed_skill_falls_back_but_a_message_is_never_sent_twice(app, monkeypatch):
    from core import skills

    async def broken(turn, app):
        raise RuntimeError('boom')
    monkeypatch.setitem(skills.BY_INTENT, 'weather', broken)
    monkeypatch.setitem(skills.BY_INTENT, 'wechat_send', broken)
    app.kind = 'weather'
    assert say(app, '明天天气').path == 'agentic_loop'
    app.kind, app.looped = 'wechat_send', []
    assert say(app, '跟小王说我晚点到').path == 'wechat_send_error' and app.looped == []


def test_long_work_goes_to_the_background_only_where_there_is_one(app):
    assert say(app, '批量整理下载文件夹').path == 'agentic_loop'
    app.can_run_in_background = True
    assert say(app, '批量整理下载文件夹').background == 'multi_step_or_long_task'


def test_weather_is_kept_for_ten_minutes(app, monkeypatch):
    from core.skills import weather
    asked = []

    async def ask(city, day, cache):
        asked.append((city, day))
        return '晴'
    monkeypatch.setattr(weather, '_ask', ask)
    app.kind, app.local_city = 'weather', lambda: 'Nanjing'
    assert say(app, '天气如何').text == '晴' and say(app, '天气怎么样').text == '晴'
    assert say(app, '北京明天天气').text == '晴'
    assert asked == [('Nanjing', 0), ('北京', 1)]


def test_answers():
    assert [answer_to_question(t) for t in ('可以的', '不行', '打开微信', '')] == [True, False, None, None]


def test_intent_falls_from_cloud_to_local_to_rules(monkeypatch):
    model = SimpleNamespace(generate=lambda **k: SimpleNamespace(text='J', error=None))
    monkeypatch.setattr(intents, 'cloud', lambda text: intents.Intent('chat', 0.95, by='cloud'))
    assert asyncio.run(intents.classify('x', model)).name == 'chat'
    monkeypatch.setattr(intents, 'cloud', lambda text: intents.Intent('chat', 0.3, by='cloud'))
    assert asyncio.run(intents.classify('x', model)).name == 'other'                 # unsure
    monkeypatch.setattr(intents, 'cloud', lambda text: None)
    assert asyncio.run(intents.classify('x', model)) == intents.Intent('weather', 1.0, {'day': 'today', 'mail_mode': 'read'}, 'local')
    broken = SimpleNamespace(generate=lambda **k: SimpleNamespace(text='', error='down'))
    assert asyncio.run(intents.classify('知乎热榜', broken)).by == 'rules'


@pytest.mark.parametrize('text,name', [('今天有什么日程', 'calendar'), ('读一下第2封', 'mail_pick'),
                                       ('微信给文件传输助手发：测试', 'wechat_send'), ('知乎热榜', 'website'), ('给我讲个笑话', 'other')])
def test_rules(text, name):
    assert intents.rules(text).name == name


def test_a_yes_with_nothing_to_confirm(app):
    assert say(app, '确认').path == 'nothing_pending' and app.asked == []


def test_a_correction_after_a_desktop_task_teaches(app):
    class Desktop:
        ran = False
        recent = lambda self: self.ran
        learn = lambda self, text: {'success': True, 'app': 'settings', 'lesson': '先看侧栏'}
    app.desktop = Desktop()
    assert say(app, '不对，应该是 60').path != 'desktop_lesson'            # nothing on the desktop was done just now
    Desktop.ran = True
    reply = say(app, '不对，应该是 60')
    assert reply.path == 'desktop_lesson' and '先看侧栏' in reply.text
