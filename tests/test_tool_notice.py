import asyncio
from types import SimpleNamespace

import pytest

from core.evolution.frozen.agentic_loop import AgenticLoop
from core.tool_notice import NoticingExecutor


class Tools:
    answer = 42

    async def execute(self, name, args=None):
        if name == 'broken':
            raise RuntimeError('boom')
        return SimpleNamespace(success=True, name=name, args=args)


def noticing():
    seen = []

    async def notify(phase, name):
        seen.append((phase, name))
    return NoticingExecutor(Tools(), notify), seen


def test_reports_start_and_end_and_passes_everything_through():
    tools, seen = noticing()
    result = asyncio.run(tools.execute('fs_search', {'q': 'a'}))
    assert (result.name, result.args) == ('fs_search', {'q': 'a'})
    assert tools.answer == 42
    assert seen == [('start', 'fs_search'), ('end', 'fs_search')]


def test_a_failing_tool_still_reports_its_end():
    tools, seen = noticing()
    with pytest.raises(RuntimeError):
        asyncio.run(tools.execute('broken'))
    assert seen[-1] == ('end', 'broken')


def test_background_runners_do_not_move_the_avatar():
    tools, _ = noticing()
    loop = AgenticLoop(None, tools, None, None)
    assert loop.create_isolated_runner().tools is tools.quiet


def test_the_server_keeps_running_while_the_model_works():
    """A blocking model call used to hold back every message to the window until it returned."""
    import time

    from test_agentic_loop_info_fallback import _DummyExecutor, _DummyPrompt, _DummySession

    class Model:
        def generate(self, messages, tools=None, max_tokens=200, temperature=0.7):
            time.sleep(0.4)
            return SimpleNamespace(text='你好', tool_calls=[])

    async def scenario():
        ticks = 0
        turn = asyncio.create_task(AgenticLoop(Model(), _DummyExecutor(), _DummyPrompt([]), _DummySession()).run('你好'))
        while not turn.done():
            await asyncio.sleep(0.02)
            ticks += 1
        assert turn.result().final_text
        return ticks
    assert asyncio.run(scenario()) >= 10
