"""D4b: send a WeChat text message, confirm-first, verified by OCR.

WeChat has no scripting interface and almost no accessibility tree (see wechat_reader), so sending goes through
keyboard input: ⌘F search → paste the contact name → OCR the result popup, move the highlight to the exact-name
entry under a contact/group section, press Return only when it is there (else it could open the web search 搜一搜) → the chat title is read back by OCR and must
equal the requested name before anything is typed → paste the text → Return → OCR checks one more bubble with
that text than before. Text goes through the clipboard (typing Chinese through key events
depends on the input method); the user's clipboard is restored afterwards.

Policy: every send needs the user's "确认" except recipients in SEND_WITHOUT_ASKING (the user's own
文件传输助手 and their second account, user decision 10-25).
"""
from __future__ import annotations

import json
import re
import subprocess
import threading
import time
from contextlib import contextmanager
from pathlib import Path

from core.storage import file_lock

from core import people, wechat_reader

SEND_WITHOUT_ASKING = {'文件传输助手', 'wenbo yan'}
ASK = re.compile(r'(?:用|在)?微信(?:上|里)?(?:给|跟|和)\s*(?P<to>[^，,：:说]{1,20}?)\s*(?:发(?:个|条)?(?:消息|信息|微信)?|说)'
                 r'\s*[：:，,]?\s*(?P<text>.+)$|(?:给|跟)\s*(?P<to2>[^，,：:说]{1,20}?)\s*发(?:个|条)?微信\s*[：:，,]?\s*(?P<text2>.+)$')
# 给路普方发消息: who, but not what
NO_TEXT = re.compile(r'(?:给|跟|和)\s*(?P<to>[^，,：:说给]{1,20}?)\s*发(?:个|条|一条)?(?:微信|消息|信息)[。.!！]?$')
TEXT_WAIT_S = 60
CONFIRM = re.compile(r'^(确认|确定|发吧|发送|可以发|好的?发|对)[。.!！]?$')
CANCEL = re.compile(r'^(取消|不发了|算了|别发)[。.!！]?$')
_pending: dict = {}
_last_reply = {'time': 0.0}      # a bare "确认" right after a WeChat turn must not fall through to the model


KEYS = {'cmd+a': 0, 'cmd+f': 3, 'cmd+v': 9, 'return': 36, 'escape': 53, 'delete': 51, 'down': 125}


def _to_wechat(event) -> None:
    """Handed to WeChat itself, so it cannot land in another app. macOS 27 also refuses anything else from an app that was
    only allowed to control WeChat; AppleScript's `keystroke` reports success there while nothing arrives."""
    import Quartz
    from AppKit import NSRunningApplication
    apps = NSRunningApplication.runningApplicationsWithBundleIdentifier_(WECHAT_BUNDLE)
    if not apps:
        raise RuntimeError('微信没有打开')
    Quartz.CGEventPostToPid(apps[0].processIdentifier(), event)


def _keys(*names: str) -> None:
    import Quartz
    for name in names:
        for down in (True, False):
            event = Quartz.CGEventCreateKeyboardEvent(None, KEYS[name], down)
            Quartz.CGEventSetFlags(event, Quartz.kCGEventFlagMaskCommand if name.startswith('cmd+') else 0)
            _to_wechat(event)
            time.sleep(0.05)
        time.sleep(0.4 if name.startswith('cmd+') else 0)


WECHAT_BUNDLE = 'com.tencent.xinWeChat'
_input_lock = threading.Lock()


class FocusLost(RuntimeError):
    """Another app came to the front: stop before a paste or Return lands in it."""


def _clipboard() -> list[dict]:
    """Every item and type on the pasteboard (rich text, images, files), not just plain text: the first
    version used pbpaste/pbcopy and flattened whatever the user had copied to plain text."""
    from AppKit import NSPasteboard
    board = NSPasteboard.generalPasteboard()
    return [{str(kind): item.dataForType_(kind) for kind in item.types()} for item in (board.pasteboardItems() or [])]


def _restore_clipboard(saved: list[dict]) -> None:
    from AppKit import NSPasteboard, NSPasteboardItem
    board = NSPasteboard.generalPasteboard()
    board.clearContents()
    items = []
    for kinds in saved:
        item = NSPasteboardItem.alloc().init()
        for kind, data in kinds.items():
            if data is not None:
                item.setData_forType_(data, kind)
        items.append(item)
    if items:
        board.writeObjects_(items)


def _set_clipboard(text: str) -> None:
    from AppKit import NSPasteboard, NSPasteboardTypeString
    board = NSPasteboard.generalPasteboard()
    board.clearContents()
    board.setString_forType_(text, NSPasteboardTypeString)


def _front_app() -> tuple[str, str]:
    """(bundle id, name) of the app in front, from the window list: NSWorkspace only updates in a process with a run loop."""
    import Quartz
    from AppKit import NSRunningApplication
    for w in Quartz.CGWindowListCopyWindowInfo(Quartz.kCGWindowListOptionOnScreenOnly
                                               | Quartz.kCGWindowListExcludeDesktopElements, Quartz.kCGNullWindowID):
        if w.get('kCGWindowLayer') == 0 and w.get('kCGWindowAlpha', 1) > 0:
            app = NSRunningApplication.runningApplicationWithProcessIdentifier_(w['kCGWindowOwnerPID'])
            return (str(app.bundleIdentifier()) if app else ''), str(w.get('kCGWindowOwnerName', '别的应用'))
    return '', '别的应用'


def _is_front() -> bool:
    return _front_app()[0] == WECHAT_BUNDLE


def _ensure_front() -> None:
    if not _is_front():
        raise FocusLost(f'前台变成了 {_front_app()[1]}')


@contextmanager
def _exclusive_input():
    """One WeChat keyboard session at a time, across threads and processes (keystrokes would interleave)."""
    with _input_lock, file_lock(Path('~/.kage/run/wechat-input').expanduser()):
        yield


def allowlist() -> set[str]:
    """Recipients sent to without asking: `wechat.send_without_asking` in settings (user decision 10-25)."""
    from core.config import get_config
    names = get_config('wechat.send_without_asking', None) or sorted(SEND_WITHOUT_ASKING)
    return {_norm(n) for n in (names if isinstance(names, list) else str(names).split(','))}


def _norm(text: str) -> str:
    return re.sub(r'\s+', '', str(text or '')).lower()


def _count(lines: list[str], text: str) -> int:
    """Bubbles containing the start of `text`, letters/digits/CJK only: OCR renders dashes and quotes in its own
    way ("——" was read differently and a delivered message was reported as missing)."""
    key = re.sub(r'\W', '', _norm(text))[:8]
    return sum(key in re.sub(r'\W', '', _norm(line)) for line in lines)


def _check_allowed() -> None:
    """Typing and reading the window need two permissions. Without them macOS only says "error 1002": name the switch, and
    let the system show its own question."""
    import ApplicationServices
    import Quartz
    from core.system_control import permission_name
    missing = []
    if not ApplicationServices.AXIsProcessTrustedWithOptions({ApplicationServices.kAXTrustedCheckOptionPrompt: True}):
        missing.append(permission_name('control'))
    if not Quartz.CGPreflightScreenCaptureAccess():
        Quartz.CGRequestScreenCaptureAccess()
        missing.append(permission_name('screen'))
    if missing:
        raise RuntimeError(f'请在“系统设置 › 隐私与安全性”的“{"”和“".join(missing)}”里允许 Kage（没有就按“+”加上），再跟我说一遍。')


def _front() -> None:
    """Bring WeChat's main window up and to the front. `open -a` also reopens a closed main window, which
    `activate` does not: with the window closed the search popup never appears and every name looked unknown
    (demo recording, 10-25)."""
    import Quartz
    _check_allowed()
    subprocess.run(['open', '-a', 'WeChat'], check=False, timeout=10)
    for _ in range(20):
        time.sleep(0.25)
        for w in Quartz.CGWindowListCopyWindowInfo(Quartz.kCGWindowListOptionOnScreenOnly, Quartz.kCGNullWindowID):
            if (w.get('kCGWindowOwnerName', '') in ('WeChat', '微信') and w.get('kCGWindowLayer') == 0
                    and w.get('kCGWindowBounds', {}).get('Width', 0) >= 500 and _is_front()):
                time.sleep(0.3)
                return
    raise RuntimeError('微信主窗口没有显示出来（可能还在登录页）')


def _close_search() -> None:
    """Escape only while the search popup is open: an extra Escape closes WeChat's main window."""
    if _popup() is not None:
        _keys('escape')


def _main_window() -> int:
    windows = [w for w in wechat_reader.wechat_windows() if w['width'] >= 500]
    if not windows:
        raise RuntimeError('微信主窗口没有打开（可能还在登录页或已最小化）')
    return windows[0]['id']


def _pane_left(path) -> float:
    """Where the chat begins: the chat list beside it can be dragged to any width, so its edge is looked up in the empty
    strip above the title, going left from the middle until the background changes."""
    from PIL import Image
    with Image.open(path) as opened:
        image = opened.convert('RGB')
    y, middle = int(image.height * 0.008), image.width // 2
    pane = image.getpixel((middle, y))
    for x in range(middle, 0, -1):
        if max(abs(a - b) for a, b in zip(pane, image.getpixel((x, y)))) >= 5:
            return x
    return image.width * 0.3


def _read_pane() -> tuple[str, list[str]]:
    """(chat title, message texts between the title bar and the input box) of the WeChat main window."""
    image = wechat_reader.capture(_main_window())
    try:
        boxes, _width, height = wechat_reader.ocr(image)
        left = _pane_left(image)
    finally:
        image.unlink(missing_ok=True)
    pane = [b for b in boxes if b['x'] > left]
    top = [b for b in pane if b['y'] < height * 0.06]
    # single-glyph boxes are title-bar icons (a narrow window adds a back arrow, read as "く")
    # and the "•••" menu button is read as "•••" / "●••" / "..." (no letters at all)
    words = [b for b in sorted(top, key=lambda b: b['x']) if re.search(r'\w', b['text'])]
    title = ' '.join(b['text'] for b in (words if len(words) == 1 else [w for w in words if len(w['text'].strip()) > 1]))
    messages = [b['text'] for b in sorted(pane, key=lambda b: (b['y'], b['x'])) if height * 0.06 < b['y'] < height * 0.78]
    return title.strip(), messages


SECTIONS = ('联系人', '群聊', '功能', '最常使用', '最近使用')
STOP = ('查看全部', '聊天记录', '搜索网络结果', '公众号', '小程序', '视频号', '文章')


def _popup() -> dict | None:
    """The search result popup (a separate, higher-layer WeChat window)."""
    import Quartz
    for w in Quartz.CGWindowListCopyWindowInfo(Quartz.kCGWindowListOptionOnScreenOnly, Quartz.kCGNullWindowID):
        if w.get('kCGWindowOwnerName', '') in ('WeChat', '微信') and w.get('kCGWindowLayer', 0) > 0:
            b = w.get('kCGWindowBounds', {})
            if b.get('Height', 0) > 100:
                return {'id': int(w['kCGWindowNumber']), 'x': b['X'], 'y': b['Y'], 'w': b['Width'], 'h': b['Height']}
    return None


def _entries(boxes: list[dict], width: float) -> list[dict]:
    """Name rows under the contact / group / function sections of the search popup. The other sections are web
    suggestions (Return on them opens 搜一搜, found in the first live test) and chat-history hits."""
    rows, inside = [], False
    for b in sorted(boxes, key=lambda b: (b['y'], b['x'])):
        text = b['text'].strip()
        if text in SECTIONS:
            inside = True
        elif any(text.endswith(stop) or text.startswith(stop) for stop in STOP):
            inside = False
        elif inside and b['x'] > width * 0.15 and not text.startswith('包含'):
            rows.append(b)
    return rows


def _search(query: str) -> tuple[dict | None, list[dict]]:
    """Type `query` into WeChat search; (popup, name rows in it). Leaves the search open. The popup appears and
    re-renders with a delay, so it is polled and its capture retried (a fixed wait missed it during the demo)."""
    _set_clipboard(query)
    _ensure_front()
    _keys('cmd+f', 'cmd+a', 'delete', 'cmd+v')       # emptied first: the same name pasted over itself shows no results
    time.sleep(0.8)
    for _ in range(4):
        popup = _popup()
        if popup is None:
            time.sleep(0.5)
            continue
        time.sleep(0.4)
        popup = _popup() or popup
        try:
            image = wechat_reader.capture(popup['id'])
        except Exception:
            time.sleep(0.4)
            continue
        try:
            boxes, width, _ = wechat_reader.ocr(image)
        finally:
            image.unlink(missing_ok=True)
        popup['scale'] = width / popup['w']
        return popup, _entries(boxes, width)
    if popup is None:                         # not "nobody has this name": WeChat shows the popup for every query
        raise RuntimeError('搜索没有出来。系统如果在问能不能让 Kage 控制微信，请你决定；允许后再跟我说一遍。')
    return None, []


def _similar(to: str) -> tuple[dict | None, list[str]]:
    """Names that sound or look like `to` (misheard, a typo, a partial name). WeChat also finds a name by its pinyin."""
    words = to.split()
    queries = [words[0]] if len(words) > 1 and len(words[0]) >= 2 else []
    if not to.isascii():
        queries = [people.sound(to), *queries, *([to[:2]] if len(to) > 2 else []), people.sound(to[0])]
    popup, rows, names = None, [], []
    for query in dict.fromkeys(queries):
        popup, rows = _search(query)
        names += [r['text'].strip() for r in rows]
        if any(people.likeness(to, name) >= 0.85 for name in names):
            break
    closest = _closest(to, names)
    return (popup if closest and closest[0] in [r['text'].strip() for r in rows] else None), closest


def _closest(to: str, names: list[str]) -> list[str]:
    scores = {name: people.likeness(to, name) for name in names}
    return sorted((name for name in scores if scores[name]), key=lambda name: -scores[name])[:3]


def lookup(to: str) -> tuple[bool, list[str]]:
    """(an exact contact/group named `to` exists, similar names otherwise). Done before asking the user to
    confirm, so a wrong name is caught at once instead of after "确认"."""
    with _exclusive_input():
        saved = _clipboard()
        try:
            return _lookup(to)
        finally:
            _restore_clipboard(saved)


def _lookup(to: str) -> tuple[bool, list[str]]:
    """The chat that was found is opened at once, so that sending needs no second search."""
    _front()
    # A name written to before that is said the same way: its pinyin finds both spellings in one search.
    misheard = not to.isascii() and any(_norm(n) != _norm(to) and people.sound(n) == people.sound(to) for n in people.names())
    popup, rows = _search(people.sound(to) if misheard else to)
    found = [r['text'].strip() for r in rows]
    exists = any(_norm(name) == _norm(to) for name in found)
    similar = [] if exists else _closest(to, found)
    if not exists and not similar:
        popup, similar = _similar(to)
    try:
        if popup is not None and (exists or similar and people.likeness(to, similar[0]) >= 0.85):   # not a mere guess
            _open_chat(popup, to if exists else similar[0])
    except FocusLost:
        pass                                        # the answer stands; `_send` searches again
    _close_search()
    return exists, similar


def _not_found(to: str, text: str, names: list[str]) -> str:
    if not names:
        return f'没有发送：微信里没有叫“{to}”的联系人或群，名字是不是说错了？'
    _pending.clear()
    _pending.update({'to': names[0], 'text': text, 'time': time.time(), 'others': names[1:]})
    if not text:
        return f'微信里没有叫“{to}”的人。你是不是想发给“{names[0]}”？是的话直接说要发什么，不是就说“取消”。'
    others = f'（其它相近的：{"、".join(names[1:])}，说“发给 名字”换人）' if len(names) > 1 else ''
    return f'微信里没有叫“{to}”的人。你是不是想发给“{names[0]}”？说“确认”就发：{text}{others}'


def _lit(image, row: dict) -> bool:
    """Whether the search result with this name is the highlighted one: its background differs from the popup's."""
    background = max(image.getcolors(image.width * image.height))[1]
    beside = image.getpixel((max(0, int(row['x']) - 6), int(row['y'] + row['h'] / 2)))
    return max(abs(a - b) for a, b in zip(background, beside)) >= 5


def _open_result(popup: dict, name: str) -> bool:
    """Open the chat with exactly this name: move the highlight down to it, look, and only then press Return."""
    from PIL import Image
    for _ in range(12):
        path = wechat_reader.capture(popup['id'])
        try:
            boxes, width, _height = wechat_reader.ocr(path)
            with Image.open(path) as opened:
                image = opened.convert('RGB')
        finally:
            path.unlink(missing_ok=True)
        if any(_norm(row['text']) == _norm(name) and _lit(image, row) for row in _entries(boxes, width)):
            _ensure_front()
            _keys('return')
            return True
        _ensure_front()
        _keys('down')
        time.sleep(0.2)
    return False


def _open_chat(popup: dict, name: str) -> str | None:
    """Open this result. The title of the chat that is then shown, or None when the result could not be chosen."""
    if not _open_result(popup, name):
        return None
    title = ''
    for _ in range(4):
        time.sleep(0.4)
        title = _read_pane()[0]
        if _norm(title) == _norm(name):
            break
    return title


def _input_box():
    """The picture of the box where a message is typed, with its send button."""
    from PIL import Image
    path = wechat_reader.capture(_main_window())
    try:
        left = int(_pane_left(path))
        with Image.open(path) as opened:
            image = opened.convert('L')
            return image.crop((left, int(image.height * 0.8), image.width, image.height))
    finally:
        path.unlink(missing_ok=True)


def _paste(text: str) -> bool:
    """Paste into the open chat. False when nothing changed in the message box: the cursor was somewhere else."""
    from PIL import ImageChops
    before = _input_box()
    _set_clipboard(text)
    _ensure_front()
    _keys('cmd+v')
    after = _input_box()
    if before.size != after.size:
        return False
    changed = sum(ImageChops.difference(before, after).histogram()[24:])
    return changed > 250                            # a blinking cursor alone is about 150 pixels


def send(to: str, text: str) -> str:
    """Open the chat with `to`, check its title, send `text`, check it appears. Returns a reply for the user."""
    with _exclusive_input():
        saved = _clipboard()
        try:
            return _send(to, text)
        except FocusLost as exc:
            return f'没有发送：{exc}，为了不把消息打到别的窗口，我停下了。'
        except Exception as exc:
            return f'没能发微信：{exc}'
        finally:
            _restore_clipboard(saved)


def _send(to: str, text: str) -> str:
    _front()
    title, before = _read_pane()
    if _norm(title) != _norm(to) or not _paste(text):         # usually still open since the name was looked up
        popup, rows = _search(to)
        if popup is None or not any(_norm(r['text']) == _norm(to) for r in rows):
            _close_search()
            return f'没有发送：微信搜索里没找到名字正好是“{to}”的联系人或群。'
        title = _open_chat(popup, to)
        if title is None:
            _close_search()
            return f'没有发送：在微信搜索里选不中“{to}”。'
        if _norm(title) != _norm(to):
            _close_search()                      # Escape: leave the search, type nothing
            shown = title or '（没认出）'            # no nested quotes: the app runs Python 3.11
            return f'没有发送：搜索“{to}”打开的是“{shown}”，和收件人对不上。'
        before = _read_pane()[1]
        if not _paste(text):
            return f'没有发送：已打开和“{title}”的聊天，但内容没有填进输入框。'
    _ensure_front()                                       # … and before Return (the user may have clicked away)
    _keys('return')
    time.sleep(1.5)
    _, after = _read_pane()
    # Sent = one more bubble with this text than before (a short chat shows new bubbles near the top).
    # or the newest bubble (bottom of the pane) is this text: with an identical older message scrolled off,
    # the count can stay the same (demo take 4)
    if _count(after, text) > _count(before, text) or _count(after[-3:], text):
        people.remember(to)
        return f'已发给 {title}：{text}'
    return f'已在和 {title} 的聊天里按了发送，但截图里没认出这条消息，请看一眼微信确认。'


# Phrasings with an explicit boundary between recipient and message; anything else is extracted by the local
# model once the intent router has said "send a WeChat message" (and the recipient is then checked in WeChat).
EXTRA = [
    re.compile(r'(?:帮我)?发(?:个|条)?微信给\s*(?P<to>[^，,：:]{1,20}?)\s*[：:，,]\s*(?P<text>.+)$'),
    re.compile(r'^(?:帮我)?(?:跟|和|给)\s*(?P<to>[^，,：:说]{1,20}?)\s*说(?:一声|一下)?\s*[：:，,]?\s*(?P<text>.+)$'),
]


def parse(text: str) -> tuple[str, str] | None:
    text = str(text or '').strip()
    match = NO_TEXT.search(text)
    if match and '微信' in text:
        return match['to'].strip(), ''
    match = ASK.search(text)
    if match:
        to = (match.group('to') or match.group('to2') or '').strip()
        body = (match.group('text') or match.group('text2') or '').strip().strip('“”"')
        body = re.sub(r'^说(?:一声|一下)?\s*[：:，,]?\s*', '', body)       # "给张三发个微信说我晚点到"
        return (to, body) if to and body else None
    for pattern in EXTRA:
        match = pattern.search(text)
        if match and match.group('to').strip() and match.group('text').strip():
            return match.group('to').strip(), match.group('text').strip().strip('“”"')
    return None


EXTRACT_PROMPT = ('从下面这句话里找出微信消息的收件人和要发送的内容。只输出 JSON：{"to": "收件人", "text": "内容"}。'
                  '收件人必须原样出现在句子里；内容不要加引号或称呼；没说要发什么时 text 写空字符串。\n句子：')


def extract(model, text: str) -> tuple[str, str] | None:
    """Recipient and message from free phrasing ("微信通知王五下午三点在会议室见"), by the local model; the
    recipient must occur verbatim in the sentence (no invented names)."""
    try:
        response = model.generate(messages=[{'role': 'user', 'content': EXTRACT_PROMPT + str(text)}],
                                  max_tokens=80, temperature=0)
        raw = str(getattr(response, 'text', '') or '')
        data = json.loads(raw[raw.index('{'):raw.rindex('}') + 1])
    except Exception:
        return None
    to, body = str(data.get('to') or '').strip(), str(data.get('text') or '').strip().strip('“”"')
    if not to or _norm(to) not in _norm(text):
        return None
    return to, body


def has_draft() -> bool:
    return bool(_pending) and time.time() - _pending['time'] < 300


def wants_text() -> bool:
    """Kage asked what to write: the next sentence is the message."""
    return bool(_pending) and not _pending['text'] and time.time() - _pending['time'] < TEXT_WAIT_S


def _ask_to_send(to: str, body: str) -> str:
    _pending.clear()
    _pending.update({'to': to, 'text': body, 'time': time.time()})
    return f'要用微信发给“{to}”：{body}\n说“确认”发送，说“取消”不发。'


def follow_up(text: str) -> str | None:
    """"确认" / "取消" / "发给 X" after a send prompt — handled before intent routing (they are not new requests)."""
    text = str(text or '').strip()
    if wants_text() and not CANCEL.match(text):
        if '微信' in text and parse(text):           # the request said again, or another one: not the message
            return None
        _last_reply['time'] = time.time()
        if CONFIRM.match(text):                     # "对": the name was right
            _pending['time'] = time.time()
            return f"好，要发什么给“{_pending['to']}”？"
        return _ask_to_send(_pending['to'], re.sub(r'^(?:(?:就说|内容是)\s*[：:，,]?\s*|发(?:送|一句|一条)?\s*[：:，,]\s*|发(?:一句)?(?=你好|您好|早安|早上好|晚安|晚上好|圣诞|新年|生日|谢谢))', '', text))
    if has_draft() and (_pending['text'] or CANCEL.match(text)):
        _last_reply['time'] = time.time()
        if CONFIRM.match(text):
            pending = dict(_pending)
            _pending.clear()
            return send(pending['to'], pending['text'])
        switch = re.match(r'^(?:发给|是|给)\s*(.+?)[。.!！]?$', text)
        if switch and _norm(switch.group(1)) in {_norm(n) for n in _pending.get('others', [])}:
            _pending['to'] = switch.group(1).strip()
            _pending['others'] = []
            return f"好，改成发给“{_pending['to']}”：{_pending['text']}\n说“确认”发送。"
        if CANCEL.match(text):
            _pending.clear()
            return '好，不发了。'
    if (CONFIRM.match(text) or CANCEL.match(text)) and time.time() - _last_reply['time'] < 300:
        # the 4B model answered such a "确认" with an invented "已发给 …" (demo recording, 10-25)
        return '现在没有等你确认的微信消息，什么都没发。'
    return None


def drop_draft() -> None:
    """The user went on to something else: the waiting message is no longer what a "对" answers."""
    if _pending:
        _pending.clear()
        _last_reply['time'] = 0.0


def just_talked() -> bool:
    return time.time() - _last_reply['time'] < 300


def request(to: str, body: str) -> str:
    """Check the recipient in WeChat, then send (pre-approved recipients) or ask for "确认"."""
    _last_reply['time'] = time.time()
    _pending.clear()                                # if this one fails, a "确认" must not send the one before
    try:
        exists, similar = lookup(to)
    except Exception as exc:
        return f'没能打开微信搜索：{exc}'
    if not exists:
        return _not_found(to, body, similar)
    if not body:
        _pending.clear()
        _pending.update({'to': to, 'text': '', 'time': time.time()})
        return f'要发什么给“{to}”？直接说内容，不发就说“取消”。'
    if _norm(to) in allowlist():
        return send(to, body)
    return _ask_to_send(to, body)


def answer_routed(text: str, model) -> str:
    """The intent router said this is a WeChat send: get recipient and message, then `request`."""
    found = parse(text) or extract(model, text)
    if found is None:
        return '要发给谁、发什么？可以说“微信给张三发：明天开会”。'
    return request(*found)


def answer(text: str) -> str | None:
    """Pattern-only path (used when the decision model is unavailable): follow-ups, then "微信给X发：…"."""
    reply = follow_up(text)
    if reply is not None:
        return reply
    found = parse(text)
    return request(*found) if found else None
