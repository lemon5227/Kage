"""Which tools the model always sees, and how it reaches the rest.

The resident list is the same for every request, so the model server reads it once and keeps it. Everything else
(shortcuts, skills, websites, MCP, learned tools) is found with ``more_tools`` and called through ``use_tool``. The loop
unwraps ``use_tool`` before anything runs, so the real tool's confirmation rule applies.
"""
from __future__ import annotations

import json

from core.memory import tokens

TEXT, NUMBER = {'type': 'string'}, {'type': 'integer'}


def _tool(name: str, description: str, required: tuple[str, ...] = (), /, **properties) -> dict:
    return {'type': 'function', 'function': {'name': name, 'description': description, 'parameters': {
        'type': 'object', 'properties': properties, 'required': list(required)}}}


RESIDENT = [
    _tool('fs_list', '列出文件夹里的内容，带大小和修改时间，大的在前。', ('path',), path=TEXT),
    _tool('fs_search', '按名字在整台电脑里找文件或文件夹。', ('query',), query=TEXT),
    _tool('fs_move', '把一个文件或文件夹移到另一个文件夹（没有会新建），名字不变。', ('src', 'dest_dir'), src=TEXT, dest_dir=TEXT),
    _tool('fs_copy', '复制一份到另一个文件夹，原件不动；new_name 是副本的名字，不改名就不填。', ('src', 'dest_dir'),
          src=TEXT, dest_dir=TEXT, new_name=TEXT),
    _tool('fs_rename', '改文件或文件夹的名字，位置不变。', ('path', 'new_name'), path=TEXT, new_name=TEXT),
    _tool('fs_mkdir', '新建一个空文件夹。', ('path',), path=TEXT),
    _tool('fs_write', '新建文本文件，或整篇覆盖。', ('path', 'content'), path=TEXT, content=TEXT),
    _tool('fs_trash', '移到废纸篓。要删的东西在哪就从哪直接删，不要先移动；系统会自己请用户确认。', ('path',), path=TEXT),
    _tool('fs_undo_last', '撤销上一次文件操作。'),
    _tool('doc_read', '读一个文本文件的全文。', ('path',), path=TEXT),
    _tool('doc_replace', '把文件里的一段原文（只出现一次）换成新文字，其余不动。删一行就把那行连同换行换成空。',
          ('path', 'old', 'new'), path=TEXT, old=TEXT, new=TEXT),
    _tool('doc_append_lines', '在文件末尾加几行。', ('path', 'lines'), path=TEXT, lines={'type': 'array', 'items': TEXT}),
    _tool('open_documents', '列出现在打开着的文档和它们的路径。'),
    _tool('search', '上网搜索。', ('query',), query=TEXT,
          source={'type': 'string', 'enum': ['auto', 'web', 'youtube', 'bilibili']}),
    _tool('web_fetch', '读一个网页的正文。', ('url',), url=TEXT),
    _tool('open_url', '在浏览器里打开网页给用户看。', ('url',), url=TEXT),
    _tool('open_app', '打开一个应用。', ('app_name',), app_name=TEXT),
    _tool('system_control', '调音量、亮度，开关 Wi-Fi、蓝牙，暂停或切歌，退出应用。', ('target', 'action'),
          target={'type': 'string', 'enum': ['volume', 'brightness', 'wifi', 'bluetooth', 'media', 'app']},
          action={'type': 'string', 'enum': ['up', 'down', 'mute', 'unmute', 'set', 'on', 'off', 'playpause', 'next', 'previous', 'close']},
          value={'type': 'string', 'description': '百分比或应用名'}),
    _tool('take_screenshot', '截屏，存到桌面。'),
    _tool('memory_search', '查用户以前说过的事。', ('query',), query=TEXT),
    _tool('remember_date', '记住要提醒的日子。每年重复的写 MM-DD，只有一次的写 YYYY-MM-DD。', ('date', 'event'),
          date=TEXT, event=TEXT, repeat_yearly={'type': 'boolean'}),
    _tool('exec', '运行 shell 命令。上面的工具做不到时才用。', ('command',), command=TEXT),
]
MORE = [
    _tool('more_tools', '上面没有合适的工具时，用几个词查还有哪些（快捷指令、技能、网站等）。', ('query',), query=TEXT),
    _tool('use_tool', '运行 more_tools 查到的工具。', ('name', 'arguments'), name=TEXT, arguments={'type': 'object'}),
]
RESIDENT_NAMES = frozenset(t['function']['name'] for t in RESIDENT)
# Same job as a resident tool; kept registered for old callers, never offered.
REPLACED = frozenset({'smart_search', 'tavily_search', 'tinyfish_search', 'search_and_open', 'open_website', 'fs_apply',
                      'fs_preview', 'get_time', 'fetch_content', 'web_search', 'search_alias', 'lookup'})


def resident(registry) -> list[dict]:
    """The tools sent with every request: the fixed list, minus what this computer does not have."""
    return [t for t in RESIDENT if registry.has_tool(t['function']['name'])] + MORE


def find(registry, query: str, limit: int = 4) -> str:
    """Tools outside the resident list whose name or description shares words with the query."""
    wanted = tokens(query)
    scored = []
    for schema in registry.get_all_schemas():
        f = schema['function']
        if f['name'] in RESIDENT_NAMES or f['name'] in REPLACED:
            continue
        have = tokens(f['name'].replace('_', ' ') + ' ' + f['description'])
        score = sum(weight for term, weight in wanted.items() if term in have)
        if score > 0.25:                      # more than one shared character
            scored.append((score, f['name'], f))
    scored.sort(key=lambda s: (-s[0], s[1]))
    return json.dumps({'success': True, 'tools': [f for _, _, f in scored[:limit]]}, ensure_ascii=False)


def unwrap(name: str, arguments: dict) -> tuple[str, dict]:
    """use_tool(name, arguments) -> the real call."""
    if name != 'use_tool':
        return name, arguments
    inner = arguments.get('arguments')
    if isinstance(inner, str):
        try:
            inner = json.loads(inner)
        except ValueError:
            inner = {}
    return str(arguments.get('name') or ''), inner if isinstance(inner, dict) else {}
