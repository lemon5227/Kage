"""Kage app tools for macOS apps through the Accessibility API (G0 brought into daily use).

`desktop_task(app, instruction, document?)` runs the G0 desktop agent (core.computer_use.desktop_agent, interface
v4, lessons in plan mode) on the local model and returns what the app shows afterwards; the conversation model
then answers the user. `desktop_learn(correction)` hands the last run and the user's correction to the teacher,
which writes one general lesson for that app (stored in ~/.kage/desktop/lessons.json and used in plan mode from
the next task on). This is the "ask -> learn -> reuse" loop of the G0 demo, driven by the user instead of a
benchmark checker.

Scope: Calculator, one named TextEdit document window, and System Settings read-only (sidebar navigation only).
No keyboard events and no coordinates; Calculator's conversion mode and history sidebar are restored afterwards.
Teacher calls go through the global ledger and a per-day cap (same rule as the app's other teacher calls).
"""
from __future__ import annotations

import json
from pathlib import Path
import re
import subprocess
import time

from core.computer_use.desktop import DesktopAX, DesktopError
from core.computer_use.desktop_agent import TEACH_PROMPT, DesktopTools, run_agent

ROOT = Path('~/.kage/desktop').expanduser()
LESSONS = ROOT / 'lessons.json'
TEACHER_CONFIG = Path('~/.config/kage/teachers/deepseek.json').expanduser()
DAILY_TEACHER_USD = 0.05
APPS = {
    'calculator': {'bundle': 'com.apple.calculator', 'family': 'calculator', 'max_steps': 24},
    'textedit': {'bundle': 'com.apple.TextEdit', 'family': 'textedit', 'max_steps': 12},
    'settings': {'bundle': 'com.apple.systempreferences', 'family': 'settings_read', 'max_steps': 8,
                 'press_ids': 'com.apple.settings.'},
}
ALIASES = {'计算器': 'calculator', 'calculator': 'calculator', 'textedit': 'textedit', '文本编辑': 'textedit',
           'system settings': 'settings', 'settings': 'settings', '系统设置': 'settings', '设置': 'settings'}


def _wait(predicate, timeout=6.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        try:
            if predicate():
                return True
        except DesktopError:
            pass
        time.sleep(.2)
    return False


def _ids(ax):
    return {item.get('id'): item for item in ax.snapshot()['items'] if item.get('ref')}


def open_documents(max_apps: int = 40) -> list[dict]:
    """Documents open in running apps, with their real file paths (AXDocument of each window). Read-only.

    D0 (CLI first): the app's job is only to *locate* the file; editing then goes through the file tools. In the
    first app test the conversation model invented `/Users/yourname/Documents/...` four times instead."""
    import ApplicationServices as ax
    import AppKit
    from urllib.parse import unquote, urlparse
    if not ax.AXIsProcessTrusted():
        raise DesktopError('Accessibility permission is not granted to this process')
    found = []
    apps = [a for a in AppKit.NSWorkspace.sharedWorkspace().runningApplications() if a.activationPolicy() == 0]
    for app in apps[:max_apps]:
        element = ax.AXUIElementCreateApplication(app.processIdentifier())
        ax.AXUIElementSetMessagingTimeout(element, 0.5)
        error, windows = ax.AXUIElementCopyAttributeValue(element, 'AXWindows', None)
        for window in (windows or [])[:20] if not error else []:
            error, url = ax.AXUIElementCopyAttributeValue(window, 'AXDocument', None)
            if error or not url or not str(url).startswith('file://'):
                continue
            title = ax.AXUIElementCopyAttributeValue(window, 'AXTitle', None)[1]
            found.append({'app': str(app.localizedName()), 'window': str(title or ''),
                          'path': unquote(urlparse(str(url)).path)})
    return found


NAMED_FILE = re.compile(r'(~?/[^\s，。,]+|[\w\-\u4e00-\u9fff]+\.(?:txt|md|markdown|csv|json|log|py|yaml|yml)(?![A-Za-z0-9_]))', re.I)


FOLDER_WORDS = {'桌面': 'Desktop', '下载': 'Downloads', '文稿': 'Documents', '文档': 'Documents'}
BEFORE_NAME = re.compile(r'^(请|帮我|麻烦)*(把|将|读一下|读|看看|看一下|看|打开|总结一下|总结|删掉|删除|在|往|给)?(我)?(的)?'
                         r'((桌面|下载|文稿|文档)(文件夹)?(上|里)?(面)?(的)?)?')
AFTER_FOLDER = re.compile(r'^.*(?:[里上中内](?:面|边)?的|文件夹[里中内](?:面|边)?)(?=[^.])')      # "试用文件夹里的纪要.txt"
NEW_FILE = re.compile(r'新建|创建|建一?个|写一?个')
TO_WRITE = re.compile(r'(?:写|存|记|导出|汇总|合并|整理)[^，。；？！]{0,12}?(?:进|到|成|为|在|入)[^，。；？！]*$|(?:叫|名为|命名为)[^，。；？！]*$')


def _readings(name: str) -> list[str]:
    """The file names that words written together can mean: as they stand first, without the folder before them last."""
    return list(dict.fromkeys((name, BEFORE_NAME.sub('', name), AFTER_FOLDER.sub('', name))))


def _to_be_written(name: str, text: str) -> bool:
    """"把总数写进桌面的 total.txt": the file is the result, so it need not exist yet."""
    return bool(TO_WRITE.search(text[:text.find(name) + len(name)]))


def _on_disk(name: str, text: str) -> list[str]:
    """Files with exactly this name in the user's folders (only in the folder the user named, if they named one)."""
    from core.tools.file_ops import PLACES, _walk
    named = {folder for word, folder in FOLDER_WORDS.items() if word in text}
    roots = [str(Path.home() / place) for place in named or PLACES]
    return [p for p in _walk(roots, [name.lower()]) if Path(p).name.lower() == name.lower() and Path(p).is_file()]


def _find_named(text: str) -> dict[str, list[str]]:
    """Every file name in the request -> the real files it can mean: as given, open now, or in the user's folders."""
    try:
        documents = open_documents()
    except Exception:
        documents = []
    found: dict[str, list[str]] = {}
    for name in NAMED_FILE.findall(str(text or '')):
        if '/' in name:
            path = Path(name).expanduser()
            found[name] = [str(path)] if path.is_file() else []
            continue
        for one in _readings(name):                                        # "把桌面的a.txt" said without spaces
            hits = [d['path'] for d in documents if Path(d['path']).name.lower() == one.lower()] or _on_disk(one, text)
            if hits:
                break
        found[one if hits else name] = sorted(set(hits))
    return found


def document_scope(text: str) -> tuple[list[str], list[str]]:
    """(paths this request may edit, names that did not lead to exactly one file). Several files of the same name
    are never chosen between here; nothing the user did not name is ever in scope."""
    found = _find_named(text)
    return (sorted({hits[0] for hits in found.values() if len(hits) == 1}),
            [name for name, hits in found.items() if len(hits) != 1])


RESULT_NAME = re.compile(r'(?:写|存|记|建|做|导出|生成|名|叫|命名|改|换)(?:一个|个|到|成|为|进|在|叫|是)?\s*$')
ACTED_ON = re.compile(r'\s*[^，。；？！]{0,6}?(?:移|搬|挪|删|扔|改名|重命名|复制|拷|放)')


def missing_files(text: str) -> list[str]:
    """Names of files the request wants to use that are nowhere in the user's folders (a file to be made is not one)."""
    from core.tools.file_ops import FILE_NAME, PLACES, _walk
    text = str(text or '')
    roots, missing = [str(Path.home() / place) for place in PLACES], []
    for m in FILE_NAME.finditer(text):
        name, said = m[0], _readings(m[0])[-1]
        before = text[:m.start()] + m[0][:len(m[0]) - len(said)]
        if (RESULT_NAME.search(before) or _to_be_written(name, text)) and not ACTED_ON.match(text[m.end():]):
            continue
        names = {one.lower() for one in _readings(name)}
        if not any(Path(p).name.lower() in names for p in _walk(roots, [said.lower()])):
            missing.append(said)
    return missing


def document_hint(text: str) -> str:
    """D0: for a request about a named or open document, the server resolves the real paths itself and puts them
    next to the request (the model then only has to pick doc_read / doc_replace / doc_append_lines). In the first
    10-request app test the 4B model ignored open_documents and invented paths; an explicit path is the same kind
    of fix as C4's explicit checkbox state."""
    from core.tool_visibility import is_document_request
    if not is_document_request(text):
        return ''
    try:
        documents = open_documents()
    except Exception:
        return ''
    found = _find_named(text)
    if NEW_FILE.search(text) and not any(found.values()):
        return ''
    results = [name for name, hits in found.items() if not hits and _to_be_written(name, text)]
    found = {name: hits for name, hits in found.items() if name not in results}
    if results and not found:
        return ''
    missing = [name for name, hits in found.items() if not hits]
    if missing:            # never offer other files in place of one the user named
        return (f"\n[系统：没有找到用户说的文件 {'、'.join(missing)}（打开的文档和桌面、文稿、下载里都没有）。"
                '不要修改任何其他文件；告诉用户没找到，问清楚是哪个文件。]')
    several = [path for hits in found.values() if len(hits) > 1 for path in hits]
    if several:
        return f"\n[系统：有几个同名文件：{'；'.join(several[:6])}。先问用户是哪一个，不要自己选，也不要改动。]"
    scope = [hits[0] for hits in found.values()]
    lowered = str(text).lower()
    named = [d for d in documents if d['path'] in scope or Path(d['path']).stem.lower() in lowered]
    closed = [path for path in scope if path not in {d['path'] for d in documents}]
    if closed:
        paths = '；'.join(closed + [d['path'] for d in named])
        return f'\n[系统：用户说的文件是 {paths}。用这个完整路径，不用再找。做完要以工具结果为准，不要声称没做的事。]'
    shown = named or ([] if NAMED_FILE.search(lowered) else documents)
    if not shown:
        return '\n[系统：没有找到已打开的文档；不要猜路径，问用户是哪个文件。]'
    listing = '；'.join(f"{Path(d['path']).name}（{d['app']}）→ {d['path']}" for d in shown[:8])
    return (f'\n[系统：已打开的文档 {listing}。读用 doc_read，改一段用 doc_replace，在末尾加行用 doc_append_lines，'
            '都用这个完整路径；删除一行就是把那一行连同换行替换成空。做完要以工具结果为准，不要声称没做的事。]')


def load_lessons() -> dict:
    try:
        return json.loads(LESSONS.read_text())
    except (OSError, ValueError):
        return {}


class DesktopService:
    def __init__(self, model_provider, *, root: Path = ROOT):
        self.model = model_provider
        self.root = Path(root)
        self.last_run: Path | None = None

    # --- preparing and restoring the app (same steps as the G0 runs) -----------------------------------------
    def _prepare(self, app, document):
        spec = APPS[app]
        if app == 'calculator':
            ax = DesktopAX(spec['bundle'])
            subprocess.run(['open', '-g', '-a', 'Calculator'], check=True, timeout=10)
            _wait(lambda: ax.snapshot())
            restore = {}
            if 'UnitsSwapButton' in _ids(ax):
                restore['conversion'] = True
                ax.press_menu_unchecked('显示', '转换')
                _wait(lambda: 'UnitsSwapButton' not in _ids(ax))
            if ax.menu_item('显示', '隐藏历史记录') is not None:
                restore['history'] = True
                ax.press_menu_unchecked('显示', '隐藏历史记录')
            return ax, restore
        if app == 'textedit':
            path = Path(document).expanduser() if document and ('/' in document or document.startswith('~')) else None
            if path is not None:
                if not path.is_file() or not path.resolve().is_relative_to(Path.home()):
                    raise DesktopError('the TextEdit document must be an existing file in your home folder')
                subprocess.run(['open', '-g', '-a', 'TextEdit', str(path)], check=True, timeout=10)
            title = path.name if path is not None else (document or '')
            if not title:
                raise DesktopError('say which TextEdit document to edit (its name or path)')
            ax = DesktopAX(spec['bundle'], window_title=title, menus=[('文件', '保存')])
            if not _wait(lambda: ax.snapshot(), timeout=8):
                raise DesktopError(f'no open TextEdit window named "{title}"')
            return ax, {}
        ax = DesktopAX(spec['bundle'], max_items=200)
        subprocess.run(['open', '-g', 'x-apple.systempreferences:'], check=True, timeout=10)
        _wait(lambda: ax.snapshot(), timeout=8)
        return ax, {}

    @staticmethod
    def _restore(app, ax, restore):
        if app != 'calculator':
            return
        if restore.get('history') and ax.menu_item('显示', '显示历史记录') is not None:
            ax.press_menu_unchecked('显示', '显示历史记录')
        if restore.get('conversion') and 'UnitsSwapButton' not in _ids(ax):
            ax.press_menu_unchecked('显示', '转换')

    @staticmethod
    def _summary(app, ax, tools):
        observation = ax.snapshot()
        texts = [i['text'] for i in observation['items'] if i['kind'] in ('text', 'heading')]
        if app == 'calculator':
            shown = {t.split(':', 1)[0]: t.split(':', 1)[1].strip() for t in texts if ':' in t}
            return {'display': shown.get('编辑字段', ''), 'previous_expression': shown.get('上个表达式', '')}
        if app == 'textedit':
            area = next((i for i in observation['items'] if i.get('kind') == 'textarea'), {})
            return {'document_text': area.get('state', '')}
        return {'answer': (tools.final or {}).get('answer')}

    # --- the tools ------------------------------------------------------------------------------------------
    def run(self, app: str, instruction: str, document: str = '') -> dict:
        app = ALIASES.get(str(app).strip().lower(), str(app).strip().lower())
        if app not in APPS:
            return {'success': False, 'error': f'unsupported app {app!r}; use calculator, textedit or settings'}
        spec = APPS[app]
        run_dir = self.root / 'runs' / time.strftime('%Y%m%d-%H%M%S')
        run_dir.mkdir(parents=True, exist_ok=True)
        task = {'instruction': instruction, 'family': spec['family'], 'max_steps': spec['max_steps'],
                **({'press_ids': spec['press_ids']} if 'press_ids' in spec else {})}
        restore, ax = {}, None
        try:
            ax, restore = self._prepare(app, document)
            if app == 'calculator':
                for _ in range(3):                 # "C" replaces "AC" while an expression is on the display
                    found = _ids(ax)
                    if 'AllClear' in found:
                        ax.press(found['AllClear']['ref'])
                        break
                    ax.press(found['Clear']['ref'])
            tools = DesktopTools(ax, task, interface='v4')
            with (run_dir / 'trace.jsonl').open('w', encoding='utf-8') as trace:
                agent = run_agent(self.model, tools, task, trace, max_tokens=600, lessons=load_lessons(), mode='plan')
            result = {'success': True, 'app': app, 'stop': agent['stop'], 'actions': agent['actions'],
                      **self._summary(app, ax, tools)}
        except Exception as exc:
            result = {'success': False, 'app': app, 'error': f'{type(exc).__name__}: {exc}'}
        finally:
            if ax is not None:
                try:
                    self._restore(app, ax, restore)
                except Exception:
                    pass
        (run_dir / 'task.json').write_text(json.dumps({'app': app, 'instruction': instruction, 'document': document,
                                                       'result': result}, ensure_ascii=False, indent=1))
        self.last_run = run_dir
        return result

    def learn(self, correction: str) -> dict:
        """The teacher turns the last run plus the user's correction into one general lesson for that app."""
        if self.last_run is None:
            return {'success': False, 'error': 'no desktop task has run in this session yet'}
        from core.evolution.teacher_budget import global_teacher_budget, remaining_usd
        from core.model_provider import OpenAICompatibleProvider
        task = json.loads((self.last_run / 'task.json').read_text())
        spent_today = self._spent_today()
        if spent_today >= DAILY_TEACHER_USD:
            return {'success': False, 'error': 'the daily teacher budget for desktop lessons is used up'}
        steps = [json.loads(line) for line in (self.last_run / 'trace.jsonl').read_text().splitlines()]
        actions = [f"{s['tool']}({json.dumps(s['arguments'], ensure_ascii=False)}) -> {s['result'].split(chr(10), 1)[0]}"
                   for s in steps if 'tool' in s]
        window = next((s['result'].split('\n', 1)[1] for s in steps if 'tool' in s and '\n' in s['result']), '')
        message = (f"Task: {task['instruction']}\n\nThe application window (controls the assistant can use):\n"
                   f"{window[:2500]}\n\nActions:\n" + '\n'.join(actions) +
                   f"\n\nResult the app showed: {json.dumps(task['result'], ensure_ascii=False)}"
                   f"\nThe user says this is wrong: {correction}")
        cloud = json.loads(TEACHER_CONFIG.read_text())['model']['cloud_api']
        teacher = OpenAICompatibleProvider(api_key=cloud['api_key'], model_name=cloud['model_name'],
                                           base_url=cloud['base_url'], timeout_sec=120, thinking=True)
        budget = global_teacher_budget()
        start = remaining_usd(budget)
        reservation = budget.reserve(4000, 2000, call_type='desktop_lesson', run_id=f'desktop-{self.last_run.name}')
        response = None
        try:
            response = teacher.generate(messages=[{'role': 'system', 'content': TEACH_PROMPT},
                                                  {'role': 'user', 'content': message}], max_tokens=2000, temperature=0.0)
        finally:
            budget.settle(reservation, getattr(response, 'usage', None))
        lesson = ' '.join((response.text or '').split()) if response and not response.error else ''
        if not lesson:
            return {'success': False, 'error': 'the teacher did not return a lesson'}
        family = APPS[task['app']]['family']
        lessons = load_lessons()
        lessons.setdefault(family, []).append(lesson)
        LESSONS.parent.mkdir(parents=True, exist_ok=True)
        LESSONS.write_text(json.dumps(lessons, ensure_ascii=False, indent=1))
        cost = round(start - remaining_usd(budget), 5)
        with (self.root / 'teacher-spend.jsonl').open('a') as stream:
            stream.write(json.dumps({'day': time.strftime('%Y-%m-%d'), 'usd': cost}) + '\n')
        return {'success': True, 'app': task['app'], 'lesson': lesson, 'cost_usd': cost}

    def recent(self, minutes: float = 15) -> bool:
        """A desktop task ran in this session within the last `minutes` (a correction can refer to it)."""
        return self.last_run is not None and time.time() - self.last_run.stat().st_mtime < minutes * 60

    def _spent_today(self) -> float:
        try:
            rows = [json.loads(line) for line in (self.root / 'teacher-spend.jsonl').read_text().splitlines()]
        except OSError:
            return 0.0
        return sum(r['usd'] for r in rows if r['day'] == time.strftime('%Y-%m-%d'))


CORRECTION_WORDS = ('不对', '错了', '不是这样', '应该是', 'wrong', 'should be')


def is_correction(text: str) -> bool:
    """The user says the last result was wrong. The 4B conversation model apologised instead of calling
    desktop_learn in the first app test, so the server triggers learning itself (like the 👎 -> teacher flow)."""
    text = str(text or '').lower()
    return any(word in text for word in CORRECTION_WORDS)


def register_desktop_tools(registry, service: DesktopService) -> None:
    from core.tool_registry import ToolDefinition

    def _open_documents():
        try:
            return json.dumps({'success': True, 'documents': open_documents()}, ensure_ascii=False)
        except Exception as exc:
            return json.dumps({'success': False, 'error': f'{type(exc).__name__}: {exc}'}, ensure_ascii=False)
    registry.register(ToolDefinition(
        name='open_documents',
        description=('List the documents currently open in apps (TextEdit, Preview, Pages, editors…) with their real '
                     'file paths. Use it before reading or editing a document the user refers to by name or as '
                     '"the open document"; then use doc_read / doc_replace / doc_append_lines on that path. Never '
                     'guess a path.'),
        parameters={'type': 'object', 'properties': {}},
        handler=_open_documents, safety_level='SAFE'))
    registry.register(ToolDefinition(
        name='desktop_task',
        description=('Last resort: read a value shown in System Settings (read-only) through accessibility controls, '
                     'when no command can read it. For documents use open_documents + doc_read / doc_replace / '
                     'doc_append_lines. Never use it for arithmetic or anything you can do directly.'),
        parameters={'type': 'object', 'properties': {
            'app': {'type': 'string', 'enum': ['settings']},
            'instruction': {'type': 'string'}},
            'required': ['app', 'instruction']},
        handler=lambda app, instruction: json.dumps(service.run(app, instruction), ensure_ascii=False),
        safety_level='SAFE'))
    registry.register(ToolDefinition(
        name='desktop_learn',
        description=('When the user says the last desktop_task result was wrong, pass their correction; a teacher '
                     'writes one general lesson for that app, used on later tasks.'),
        parameters={'type': 'object', 'properties': {'correction': {'type': 'string'}}, 'required': ['correction']},
        handler=lambda correction: json.dumps(service.learn(correction), ensure_ascii=False),
        safety_level='SAFE'))

