""" "那后天呢" after the weather is about the weather, not the calendar (seen in the real app, 2026-12-23)."""
import asyncio
from types import SimpleNamespace

import pytest

from core import turn as turns


def talk(*texts, wait=0):
    """The (intent, text) each sentence is answered as; sentences that are not continued get the intent 'asked'."""
    app, seen = SimpleNamespace(topic=None), []
    for text, kind in texts:
        found = turns.continued(text, app)
        seen.append(found or (kind, text))
        turns.keep_topic(app, *seen[-1])
        if wait and app.topic:
            app.topic = (*app.topic[:2], app.topic[2] - wait)
    return seen


@pytest.mark.parametrize('first, then, meant', [
    ('明天天气怎么样', '那后天呢', ('weather', '后天的天气')),
    ('明天天气怎么样', '后天呢？', ('weather', '后天的天气')),
    ('上海明天天气怎么样', '那后天呢', ('weather', '后天上海的天气')),
    ('明天天气怎么样', '上海呢', ('weather', '明天上海的天气')),
    ('明天会下雨吗', '那周六呢', ('weather', '周六的天气')),
    ('明天天气怎么样', '那布达佩斯后天呢', ('weather', '后天布达佩斯的天气')),
])
def test_weather_goes_on(first, then, meant):
    assert talk((first, 'weather'), (then, 'calendar'))[1] == meant


def test_calendar_goes_on():
    assert talk(('今天有什么会', 'calendar'), ('那明天呢', 'other'))[1] == ('calendar', '明天的日程')


def test_it_goes_on_more_than_once():
    assert talk(('上海明天天气', 'weather'), ('后天呢', 'x'), ('北京呢', 'x'))[2] == ('weather', '后天北京的天气')


@pytest.mark.parametrize('then', ['你呢', '小王呢', '然后呢', '文件呢', '为什么呢', '那怎么办呢', '后天有会吗', '那明天开会呢'])
def test_other_questions_are_new(then):
    assert talk(('明天天气怎么样', 'weather'), (then, 'new'))[1] == ('new', then)


def test_another_topic_or_a_long_pause_ends_it():
    assert talk(('明天天气', 'weather'), ('讲个笑话', 'chat'), ('后天呢', 'new'))[2] == ('new', '后天呢')
    assert talk(('明天天气', 'weather'), ('后天呢', 'new'), wait=400)[1] == ('new', '后天呢')
    assert talk(('今天有什么会', 'calendar'), ('上海呢', 'new'))[1] == ('new', '上海呢')


def test_the_whole_turn_uses_it(monkeypatch):
    from core import skills
    asked = []

    async def weather(turn, app):
        asked.append(turn.text)
        return turns.Reply('晴', 'weather_fastpath')

    async def classify(text):
        return turns.intents.Intent('weather' if '天气' in text else 'calendar')

    async def nothing(*a):
        return None
    monkeypatch.setitem(skills.BY_INTENT, 'weather', weather)
    monkeypatch.setattr(skills.task, 'direct', nothing)
    app = SimpleNamespace(session=SimpleNamespace(pending_action=None), desktop=None, classify=classify, topic=None, model=None,
                          saw_private=lambda: False)
    for text in ('明天天气怎么样', '那后天呢'):
        asyncio.run(turns.handle_turn(turns.Turn(text), app))
    assert asked == ['明天天气怎么样', '后天的天气']
