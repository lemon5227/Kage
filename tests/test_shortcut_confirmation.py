import asyncio

from core.skills.task import describe
from core.tool_executor import ToolExecutor
from core.tool_registry import ToolDefinition, ToolRegistry


def test_a_shortcut_runs_only_after_a_yes(tmp_path):
    """A shortcut can send, delete or buy: Kage cannot see what is inside."""
    ran = []
    registry = ToolRegistry()
    registry.register(ToolDefinition(name='shortcuts_run', description='run', parameters={'type': 'object', 'properties': {}},
                                     handler=lambda name, input_text='': ran.append(name) or '{"success": true}'))
    executor = ToolExecutor(registry, workspace_dir=str(tmp_path))
    arguments = {'name': '给妈妈发消息', 'input_text': '晚点到'}
    asked = asyncio.run(executor.execute('shortcuts_run', arguments))
    assert asked.error_type == 'NeedConfirmation' and not ran

    async def yes(*a):
        return True
    assert asyncio.run(executor.execute('shortcuts_run', arguments, yes)).success and ran == ['给妈妈发消息']
    said = describe([{'name': 'shortcuts_run', 'arguments': arguments}])
    assert '快捷指令“给妈妈发消息”' in said and '晚点到' in said
