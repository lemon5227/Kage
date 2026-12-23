"""D4b: send a WeChat text message, confirm-first, verified by OCR.

WeChat has no scripting interface and almost no accessibility tree (see wechat_reader), so sending goes through
keyboard input: ⌘F search → paste the contact name → OCR the result popup and click the exact-name entry under
a contact/group section (Return would open the web search 搜一搜) → the chat title is read back by OCR and must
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

from core import wechat_reader

SEND_WITHOUT_ASKING = {'文件传输助手', 'wenbo yan'}
ASK = re.compile(r'(?:用|在)?微信(?:上|里)?(?:给|跟|和)\s*(?P<to>[^，,：:说]{1,20}?)\s*(?:发(?:个|条)?(?:消息|信息|微信)?|说)'
                 r'\s*[：:，,]?\s*(?P<text>.+)$|(?:给|跟)\s*(?P<to2>[^，,：:说]{1,20}?)\s*发(?:个|条)?微信\s*[：:，,]?\s*(?P<text2>.+)$')
CONFIRM = re.compile(r'^(确认|确定|发吧|发送|可以发|好的?发|对)[。.!！]?$')
CANCEL = re.compile(r'^(取消|不发了|算了|别发)[。.!！]?$')
_pending: dict = {}
_last_reply = {'time': 0.0}      # a bare "确认" right after a WeChat turn must not fall through to the model


def _osa(script: str) -> str:
    result = subprocess.run(['osascript', '-e', script], capture_output=True, text=True, timeout=20)
    if result.returncode != 0:
        raise RuntimeError((result.stderr or 'osascript failed').strip()[:200])
    return result.stdout.strip()


def _keys(*steps: str) -> None:
    _osa('tell application "System Events" to tell process "WeChat"\n' + '\n'.join(steps) + '\nend tell')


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


def _ensure_front() -> None:
    from AppKit import NSWorkspace
    front = NSWorkspace.sharedWorkspace().frontmostApplication()
    if front is None or str(front.bundleIdentifier()) != WECHAT_BUNDLE:
        raise FocusLost(f"前台变成了 {front.localizedName() if front else '别的应用'}")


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


def _front() -> None:
    """Bring WeChat's main window up and to the front. `open -a` also reopens a closed main window, which
    `activate` does not: with the window closed the search popup never appears and every name looked unknown
    (demo recording, 10-25)."""
    import Quartz
    subprocess.run(['open', '-a', 'WeChat'], check=False, timeout=10)
    for _ in range(20):
        time.sleep(0.25)
        for w in Quartz.CGWindowListCopyWindowInfo(Quartz.kCGWindowListOptionOnScreenOnly, Quartz.kCGNullWindowID):
            if (w.get('kCGWindowOwnerName', '') in ('WeChat', '微信') and w.get('kCGWindowLayer') == 0
                    and w.get('kCGWindowBounds', {}).get('Width', 0) >= 500):
                time.sleep(0.3)
                return
    raise RuntimeError('微信主窗口没有显示出来（可能还在登录页）')


def _close_search() -> None:
    """Escape only while the search popup is open: an extra Escape closes WeChat's main window."""
    if _popup() is not None:
        _keys('key code 53')


def _main_window() -> int:
    windows = [w for w in wechat_reader.wechat_windows() if w['width'] >= 500]
    if not windows:
        raise RuntimeError('微信主窗口没有打开（可能还在登录页或已最小化）')
    return windows[0]['id']


def _read_pane() -> tuple[str, list[str]]:
    """(chat title, message texts between the title bar and the input box) of the WeChat main window."""
    image = wechat_reader.capture(_main_window())
    try:
        boxes, width, height = wechat_reader.ocr(image)
    finally:
        image.unlink(missing_ok=True)
    pane = [b for b in boxes if b['x'] > width * 0.3]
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
    _keys('keystroke "f" using command down', 'delay 0.4', 'keystroke "a" using command down',
          'keystroke "v" using command down', 'delay 1.2')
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
    return None, []


def _similar(to: str) -> list[str]:
    """Names that look like `to` (a typo or a partial name): search shorter pieces of it, rank by similarity."""
    import difflib
    words = to.split()
    queries = [words[0]] if len(words) > 1 and len(words[0]) >= 2 else []
    if not to.isascii() and len(to) > 2:
        queries.append(to[:2])
    names: list[str] = []
    for query in queries:
        _, rows = _search(query)
        names += [r['text'].strip() for r in rows]
    _close_search()
    scored = {n: difflib.SequenceMatcher(None, _norm(to), _norm(n)).ratio() for n in names}
    return [n for n, score in sorted(scored.items(), key=lambda kv: -kv[1]) if score >= 0.4][:3]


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
    import difflib
    _front()
    _, rows = _search(to)
    _close_search()
    if any(_norm(r['text']) == _norm(to) for r in rows):
        return True, []
    names = [r['text'].strip() for r in rows
             if difflib.SequenceMatcher(None, _norm(to), _norm(r['text'])).ratio() >= 0.4]
    return False, names[:3] or _similar(to)


def _not_found(to: str, text: str, names: list[str]) -> str:
    if not names:
        return f'没有发送：微信里没有叫“{to}”的联系人或群，名字是不是说错了？'
    _pending.clear()
    _pending.update({'to': names[0], 'text': text, 'time': time.time(), 'others': names[1:]})
    others = f'（其它相近的：{"、".join(names[1:])}，说“发给 名字”换人）' if len(names) > 1 else ''
    return f'微信里没有叫“{to}”的人。你是不是想发给“{names[0]}”？说“确认”就发：{text}{others}'


def _click(x: float, y: float) -> None:
    import Quartz
    for kind in (Quartz.kCGEventLeftMouseDown, Quartz.kCGEventLeftMouseUp):
        event = Quartz.CGEventCreateMouseEvent(None, kind, (x, y), Quartz.kCGMouseButtonLeft)
        Quartz.CGEventPost(Quartz.kCGHIDEventTap, event)
        time.sleep(0.05)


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
    popup, rows = _search(to)
    exact = [r for r in rows if _norm(r['text']) == _norm(to)]
    if popup is None or not exact:
        _close_search()
        return f'没有发送：微信搜索里没找到名字正好是“{to}”的联系人或群。'
    hit = exact[0]
    _ensure_front()
    _click(popup['x'] + (hit['x'] + hit['w'] / 2) / popup['scale'],
           popup['y'] + (hit['y'] + hit['h'] / 2) / popup['scale'])
    time.sleep(1.2)
    title, before = _read_pane()
    if _norm(title) != _norm(to):
        _close_search()                      # Escape: leave the search, type nothing
        shown = title or '（没认出）'            # no nested quotes: the app runs Python 3.11
        return f'没有发送：搜索“{to}”打开的是“{shown}”，和收件人对不上。'
    _set_clipboard(text)
    _ensure_front()                                       # right before the paste …
    _keys('keystroke "v" using command down', 'delay 0.4')
    _ensure_front()                                       # … and before Return (the user may have clicked away)
    _keys('key code 36')
    time.sleep(1.5)
    _, after = _read_pane()
    # Sent = one more bubble with this text than before (a short chat shows new bubbles near the top).
    # or the newest bubble (bottom of the pane) is this text: with an identical older message scrolled off,
    # the count can stay the same (demo take 4)
    if _count(after, text) > _count(before, text) or _count(after[-3:], text):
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
                  '收件人必须原样出现在句子里；内容不要加引号或称呼。\n句子：')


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
    if not to or not body or _norm(to) not in _norm(text):
        return None
    return to, body


def follow_up(text: str) -> str | None:
    """"确认" / "取消" / "发给 X" after a send prompt — handled before intent routing (they are not new requests)."""
    text = str(text or '').strip()
    if _pending and time.time() - _pending['time'] < 300:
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
    try:
        exists, similar = lookup(to)
    except Exception as exc:
        return f'没能打开微信搜索：{exc}'
    if not exists:
        return _not_found(to, body, similar)
    if _norm(to) in allowlist():
        return send(to, body)
    _pending.clear()
    _pending.update({'to': to, 'text': body, 'time': time.time()})
    return f'要用微信发给“{to}”：{body}\n说“确认”发送，说“取消”不发。'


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
