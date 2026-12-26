"""Without internet: said at once and in plain words, and with a voice."""
import asyncio
import json
from types import SimpleNamespace

import pytest

from core import network
from core.agentic_loop import AgenticLoop, Task
from core.mouth import KageMouth
from core.skills import weather
from core.tool_executor import ToolExecutor, ToolResult

NO_NAME = '<urlopen error [Errno 8] nodename nor servname provided, or not known>'


@pytest.fixture
def offline(monkeypatch):
    monkeypatch.setattr(network, 'online', lambda: False)


def test_only_a_network_error_without_internet_counts(monkeypatch):
    asked = []
    monkeypatch.setattr(network, 'online', lambda: asked.append(1) or False)
    assert network.is_offline(NO_NAME) and network.is_offline('搜索超时')
    asked.clear()
    assert not network.is_offline('file not found') and not network.is_offline(None) and not asked
    monkeypatch.setattr(network, 'online', lambda: True)
    assert not network.is_offline(NO_NAME)                      # the site's fault, not the connection's


def test_the_failed_tool_says_that_there_is_no_internet(offline, tmp_path):
    def search(query):
        return json.dumps({'success': False, 'error': 'SearchFailed', 'message': NO_NAME})
    from core.tool_registry import ToolDefinition, ToolRegistry
    registry = ToolRegistry()
    registry.register(ToolDefinition(name='search', description='search the web', parameters={'type': 'object', 'properties': {'query': {'type': 'string'}}},
                                     handler=search, safety_level='SAFE'))
    result = asyncio.run(ToolExecutor(registry, workspace_dir=str(tmp_path)).execute('search', {'query': '新闻'}))
    assert not result.success and result.error_type == 'Offline' and result.error_message == network.OFFLINE


def test_the_model_does_not_go_on_trying():
    calls = []

    class Model:
        def generate(self, **kwargs):
            calls.append(1)
            return SimpleNamespace(text='', error=None, tool_calls=[{'name': 'search', 'arguments': {'query': '新闻'}}])

    class Tools:
        async def execute(self, name, arguments):
            return ToolResult(name=name, success=False, result='', error_type='Offline', error_message=network.OFFLINE,
                              elapsed_ms=1, outcome='tool_error')
    loop = object.__new__(AgenticLoop)
    loop.model, loop.tools, loop._remember = Model(), Tools(), lambda *a: None
    task = Task('今天有什么新闻', [{'role': 'system', 'content': ''}, {'role': 'user', 'content': '今天有什么新闻'}], 1)
    result = asyncio.run(loop._drive(task, []))
    assert result.final_text == network.OFFLINE and result.stop_reason == 'offline' and len(calls) == 1


def test_weather_says_why(offline, monkeypatch):
    async def nothing(*a):
        return ''
    monkeypatch.setattr(weather, '_ask', nothing)
    cache = SimpleNamespace(get=lambda *a: None, set=lambda *a: None)
    assert asyncio.run(weather.forecast('北京', 1, cache)) == network.OFFLINE


def test_the_macs_own_voice_speaks_when_the_online_one_cannot(monkeypatch):
    import core.mouth as mouth_module
    tried, said = [], []

    class Edge:
        def __init__(self, *a, **k):
            tried.append(1)

        async def save(self, path):
            raise OSError(NO_NAME)
    monkeypatch.setattr(mouth_module.edge_tts, 'Communicate', Edge)
    monkeypatch.setattr(mouth_module.pygame.mixer, 'init', lambda: None)
    monkeypatch.setattr(mouth_module.subprocess, 'run', lambda cmd, **k: said.append((cmd[0], k['input'])))
    mouth = KageMouth()

    async def two():
        return [await mouth.generate_speech_file(text) for text in ('你好', '-再见')]
    paths = asyncio.run(two())
    assert all(paths) and said == [('say', '你好'), ('say', '-再见')] and len(tried) == 1     # not tried again for each sentence
    mouth.cleanup_temp_files()
