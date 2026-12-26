"""The model loop, prompt and tool catalog, with a scripted model."""
import asyncio
import datetime
import json
from types import SimpleNamespace

import pytest

from core import tool_catalog
from core.agentic_loop import AgenticLoop, clip
from core.facts import FactQueue
from core.memory import MemorySystem
from core.model_provider import ModelResponse
from core.prompt_builder import PromptBuilder
from core.session_state import SessionState
from core.tool_executor import ToolExecutor
from core.tool_registry import ToolDefinition, create_default_registry


class Model:
    def __init__(self, *answers):
        self.answers, self.seen = list(answers), []

    def generate(self, messages, tools=None, max_tokens=0, temperature=0):
        self.seen.append(json.loads(json.dumps(messages)))
        self.tools = json.dumps(tools, ensure_ascii=False)
        return self.answers.pop(0)


def say(text):
    return ModelResponse(text=text)


def call(*calls):
    return ModelResponse(text='', tool_calls=[{'name': n, 'arguments': a} for n, a in calls])


IDENTITY = SimpleNamespace(load_soul=lambda: '# Kage\n- 傲娇', load_user=lambda: '- 姓名：\n')


@pytest.fixture
def app(tmp_path):
    memory = MemorySystem(str(tmp_path / 'kage'))
    registry = create_default_registry(memory_system=memory)
    ran = []

    def fake(name, answer):
        registry._tools[name].handler = lambda **a: ran.append((name, a)) or json.dumps(answer, ensure_ascii=False)
    fake('fs_move', {'success': True})
    fake('fs_rename', {'success': False, 'error': 'NotFound', 'message': '未找到: a.txt'})
    fake('fs_trash', {'success': True})
    fake('doc_read', {'success': True, 'text': '内容'})
    fake('shortcuts_run', {'success': True})

    def build(*answers):
        model, session = Model(*answers), SessionState()
        loop = AgenticLoop(model, ToolExecutor(registry, str(tmp_path / 'kage')),
                           PromptBuilder(IDENTITY, memory, registry), session)
        return loop, model, ran
    build.memory, build.registry = memory, registry
    return build


def run(loop, text, **more):
    return asyncio.run(loop.run(text, **more))


MOVE = ('fs_move', {'src': '~/Desktop/a', 'dest_dir': '~/Documents'})
RENAME = ('fs_rename', {'path': 'a.txt', 'new_name': 'b.txt'})


def test_each_step_only_adds_to_what_was_sent(app):
    loop, model, _ = app(call(MOVE), call(('doc_read', {'path': 'x'})), say('移好了。'))
    assert run(loop, '把 a 移到文稿').final_text == '移好了。'
    for before, after in zip(model.seen, model.seen[1:]):
        assert after[:len(before)] == before


def test_next_turn_starts_with_the_whole_previous_exchange(app):
    loop, model, _ = app(call(MOVE), say('移好了。'), say('好。'))
    result = run(loop, '把 a 移到文稿')
    loop.session.add_turn('user', '把 a 移到文稿'); loop.session.add_turn('assistant', result.final_text)
    run(loop, '谢谢')
    assert model.seen[2][:len(model.seen[1])] == model.seen[1]


def test_prefix_is_the_same_whatever_changes(app, monkeypatch):
    loop, _, _ = app()
    first, tools = loop.prompt.build('明天天气', [])
    app.memory.add_fact('用户不吃香菜', 'preference')
    later, tools2 = loop.prompt.build('整理下载文件夹', [{'role': 'user', 'content': 'x'}, {'role': 'assistant', 'content': 'y'}])
    assert first[0] == later[0] and json.dumps(tools) == json.dumps(tools2)
    assert '香菜' not in first[-1]['content'] and '星期' in later[-1]['content']


def test_long_history_drops_the_older_half_and_then_holds_still(app):
    loop, _, _ = app()
    turns = [{'role': r, 'content': f'{i}' + '字' * 180} for i in range(12) for r in ('user', 'assistant')]
    starts = []
    for n in range(16, 25, 2):
        starts.append(loop.prompt.build('新的', turns[:n])[0][1]['content'][:3])
    assert len(set(starts)) <= 2


def test_prompt_is_short(app):
    loop, _, _ = app()
    messages, tools = loop.prompt.prefix()
    assert len(messages[0]['content']) < 900 and len(json.dumps(tools, ensure_ascii=False)) < 7500


def test_a_failed_tool_is_never_reported_as_done(app):
    loop, _, _ = app(call(RENAME), say('已经改好名字了！'), say('已经改好名字了！'))
    text = run(loop, '把 a.txt 改名 b.txt').final_text
    assert '没做成' in text and '未找到' in text


def test_one_of_two_failing_is_still_a_failure(app):
    loop, _, _ = app(call(RENAME, MOVE), say('都弄好了。'))
    assert '没做成' in run(loop, '改名再移动').final_text


def test_a_failure_made_up_for_later_is_fine(app):
    loop, _, _ = app(call(RENAME), call(MOVE), say('弄好了。'))
    assert run(loop, '改名再移动').final_text == '弄好了。'


def test_same_failure_twice_stops(app):
    loop, model, ran = app(call(RENAME), call(RENAME), call(RENAME))
    result = run(loop, '把 a.txt 改名 b.txt')
    assert result.stop_reason == 'same_failure_twice' and len(ran) == 2 and '没做成' in result.final_text


def test_claiming_without_a_call_gets_one_more_chance(app):
    loop, model, ran = app(say('已经移好了。'), call(MOVE), say('移好了。'))
    assert run(loop, '把 a 移到文稿').final_text == '移好了。' and len(ran) == 1
    loop, model, _ = app(say('已经移好了。'), say('已经移好了。'))
    assert '没做成' in run(loop, '把 a 移到文稿').final_text and len(model.seen) == 2


def test_unreadable_call_gets_one_more_chance(app):
    broken = ModelResponse(text='', error='InvalidToolArguments: fs_move')
    loop, model, ran = app(broken, call(MOVE), say('移好了。'))
    assert run(loop, '把 a 移到文稿').final_text == '移好了。' and len(ran) == 1
    loop, model, _ = app(broken, broken)
    assert '没做成' in run(loop, '把 a 移到文稿').final_text and len(model.seen) == 2


def test_confirmation_stops_before_later_calls(app):
    loop, _, ran = app(call(('fs_trash', {'path': 'old.txt'}), MOVE))
    result = run(loop, '删掉 old.txt')
    assert result.stop_reason == 'needs_confirmation' and ran == []
    assert [c['error_type'] for c in result.tool_calls_executed] == ['NeedConfirmation']


def test_use_tool_keeps_the_real_tools_confirmation(app):
    loop, _, ran = app(call(('use_tool', {'name': 'fs_trash', 'arguments': {'path': 'x'}})))
    result = run(loop, '删掉 x')
    assert result.tool_calls_executed[0]['name'] == 'fs_trash' and ran == []


def test_every_registered_tool_can_be_reached(app):
    registry = app.registry
    registry.register(ToolDefinition('custom_invoice', '把发票整理成表格', {'type': 'object', 'properties': {}}, lambda: ''))
    for schema in registry.get_all_schemas():
        name = schema['function']['name']
        if name in tool_catalog.RESIDENT_NAMES or name in tool_catalog.REPLACED:
            continue
        found = json.loads(tool_catalog.find(registry, schema['function']['description'][:20]))['tools']
        assert name in [t['name'] for t in found], name


def test_resident_parameters_match_the_real_tools(app):
    for tool in tool_catalog.RESIDENT:
        name = tool['function']['name']
        if not app.registry.has_tool(name):
            continue                                       # registered by the running app
        real = app.registry._tools[name].parameters
        shown = tool['function']['parameters']
        assert set(shown['properties']) <= set(real['properties']), name
        assert set(real.get('required', [])) <= set(shown['required']), name


def test_dead_model_says_so(app):
    loop, _, _ = app(ModelResponse(text='云端模型调用失败', error='URLError: refused'))
    assert '没有回应' in run(loop, '你好').final_text


def test_long_results_keep_both_ends():
    text = clip('头' + 'x' * 9000 + '尾')
    assert len(text) < 4100 and text[0] == '头' and text[-1] == '尾' and '省略' in text


def test_facts_wait_for_the_model_and_survive_a_restart(tmp_path):
    memory = MemorySystem(str(tmp_path))
    queue = FactQueue(memory, path=tmp_path / 'q.jsonl')
    queue.note('我对花生过敏', '记住了')
    assert queue.drain(Model(ModelResponse(text='', error='URLError'))) == 0 and queue.waiting() == 1
    again = FactQueue(memory, path=tmp_path / 'q.jsonl')
    assert again.drain(Model(say('[{"content": "用户对花生过敏", "category": "preference", "importance": 5}]'), say('A'))) == 1
    assert again.waiting() == 0 and memory.recall('花生')[0]['content'] == '用户对花生过敏'
