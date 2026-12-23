"""Direct steps: a kind of request the model has done twice the same way is done without it from then on.

Two finished requests are compared: where they differ is a blank ("把 X 移到文稿"), and the tool arguments must differ in
exactly the same words. Then the third such request fills the blank and calls the tools at once. Only actions whose
arguments come entirely from the request can be learned, never deleting or shell commands, and a step that fails once is
dropped and the model takes over.
"""
from __future__ import annotations

import difflib
import json
import logging
import os
from pathlib import Path
import re
import threading

logger = logging.getLogger(__name__)
# fs_write is left out: in "写上昨天会议的要点" the words are an instruction, not the content.
LEARNABLE = frozenset({'fs_move', 'fs_copy', 'fs_rename', 'doc_replace', 'doc_append_lines', 'open_app', 'open_url', 'system_control'})
FOLDER = re.compile(r'(?:~|/Users/[^/]+)?/?(?:[^/\n]+/)*')
TOKEN = re.compile(r'[A-Za-z0-9_.\-]+|\s+|.', re.S)
JOIN = re.compile(r'[，,。；;\n]|然后|并且|顺便|接着|之后')
KEEP = 200


def _blanks(a: str, b: str) -> tuple[list[str], list[str], list[str]] | None:
    """(fixed text around the blanks, a's words, b's words)."""
    x, y = TOKEN.findall(a), TOKEN.findall(b)
    fixed, left, right = [''], [], []
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, x, y, autojunk=False).get_opcodes():
        if tag == 'equal':
            fixed[-1] += ''.join(x[i1:i2])
        elif i1 == i2 or j1 == j2:
            return None
        else:
            left.append(''.join(x[i1:i2]))
            right.append(''.join(y[j1:j2]))
            fixed.append('')
    if len(left) > 3 or sum(len(f.strip()) for f in fixed) < 3:           # too little in common to be the same request
        return None
    return fixed, left, right


def _hole(calls: list, words: list[str]) -> str | None:
    """The calls as text with each word replaced by its blank; None when a word is not used."""
    text = json.dumps(calls, ensure_ascii=False, sort_keys=True)
    for i, word in sorted(enumerate(words), key=lambda w: -len(w[1])):
        quoted = json.dumps(word.strip(), ensure_ascii=False)[1:-1]
        if not quoted or quoted not in text:
            return None
        text = text.replace(quoted, f'\x00{i}\x00')
    return text


def _from_request(value, request: str) -> bool:
    """Whether every word of an argument was said by the user (a folder in front of a named file is fine)."""
    if isinstance(value, list):
        return all(_from_request(v, request) for v in value)
    if not isinstance(value, str):
        return True
    if value in request or re.fullmatch(r'~/(Desktop|Documents|Downloads|Pictures|Movies|Music)/?', value):
        return True
    name = value[FOLDER.match(value).end():]
    return bool(name) and value != name and name in request


class DirectSteps:
    def __init__(self, path: str | Path = '~/.kage/data/direct_steps.json'):
        self.path = Path(path).expanduser()
        self._lock = threading.Lock()
        try:
            data = json.loads(self.path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            data = {}
        self.examples: list[dict] = data.get('examples', [])
        self.steps: list[dict] = [s for s in data.get('steps', []) if {c[0] for c in json.loads(s['calls'], strict=False)} <= LEARNABLE]

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        scratch = self.path.with_suffix('.tmp')
        scratch.write_text(json.dumps({'examples': self.examples[-KEEP:], 'steps': self.steps}, ensure_ascii=False, indent=1),
                           encoding='utf-8')
        os.replace(scratch, self.path)

    def note(self, request: str, tools: list[dict]) -> bool:
        """After a task that worked. True when this taught a new direct step."""
        from core.agentic_loop import READ_ONLY
        acted = [t for t in tools if t['name'] not in READ_ONLY]
        calls = [[t['name'], t.get('arguments') or {}] for t in acted]
        request = request.strip()
        if not calls or len(calls) > 3 or not all(t.get('success') for t in acted) or len(request) > 80 \
                or not {name for name, _ in calls} <= LEARNABLE \
                or not all(_from_request(v, request) or k in ('target', 'action') for _, args in calls for k, v in args.items()):
            return False
        with self._lock:
            step = next((s for e in reversed(self.examples) if (s := self._pair(e, request, calls))), None)
            self.examples.append({'request': request, 'calls': calls})
            if step and step not in self.steps:
                self.steps.append(step)
            self._save()
        return step is not None

    @staticmethod
    def _pair(earlier: dict, request: str, calls: list) -> dict | None:
        if [c[0] for c in earlier['calls']] != [c[0] for c in calls]:
            return None
        found = _blanks(earlier['request'], request)
        if found is None:
            return None
        fixed, a, b = found
        one, two = _hole(earlier['calls'], a), _hole(calls, b)
        return {'fixed': fixed, 'calls': two} if one is not None and one == two else None

    def match(self, request: str) -> tuple[dict, list] | None:
        """(the step, its calls with this request's words filled in)."""
        request = request.strip()
        for step in self.steps:
            pattern = r'(.{1,40}?)'.join(re.escape(part) for part in step['fixed'])
            found = re.fullmatch(pattern, request, re.S)
            if not found or any(JOIN.search(word) or not word.strip() for word in found.groups()):
                continue
            text = step['calls']
            for i, word in enumerate(found.groups()):
                text = text.replace(f'\x00{i}\x00', json.dumps(word.strip(), ensure_ascii=False)[1:-1])
            return step, json.loads(text)
        return None

    def drop(self, step: dict) -> None:
        with self._lock:
            self.steps = [s for s in self.steps if s != step]
            self.examples = [e for e in self.examples if self._covers(step, e['request']) is False]
            self._save()

    def forget(self, request: str) -> None:
        """The user said this one was wrong: nothing learned from it stays."""
        with self._lock:
            self.steps = [s for s in self.steps if not self._covers(s, request.strip())]
            self.examples = [e for e in self.examples if e['request'] != request.strip()]
            self._save()

    @staticmethod
    def _covers(step: dict, request: str) -> bool:
        return bool(re.fullmatch(r'(.{1,40}?)'.join(re.escape(p) for p in step['fixed']), request, re.S))
