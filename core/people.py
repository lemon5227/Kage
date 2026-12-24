"""Names of people the user writes to, and how names sound.

陆普方 and 路普方 are said the same way: no recognizer can tell which one is meant. The contact list knows, and a name
confirmed once is then written the right way (core.ears gives these names to the recognizer). Kept on this Mac only.
"""
from __future__ import annotations

import difflib
import json
from pathlib import Path
import re

from core.storage import atomic_write_text

FILE = Path.home() / '.kage/data/people.json'
KEPT = 100
_names: list[str] | None = None


def names() -> list[str]:
    global _names
    if _names is None:
        try:
            _names = [str(name) for name in json.loads(FILE.read_text())]
        except (OSError, ValueError, TypeError):
            _names = []
    return _names


def remember(name: str) -> None:
    global _names
    if names()[:1] != [name]:
        _names = [name, *(n for n in names() if n != name)][:KEPT]
        FILE.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(FILE, json.dumps(_names, ensure_ascii=False), private=True)


def sound(name: str) -> str:
    """路普方 -> lupufang"""
    from Foundation import NSString
    latin = NSString.stringWithString_(name).stringByApplyingTransform_reverse_('Any-Latin; Latin-ASCII', False)
    return re.sub(r'\W', '', str(latin or name)).lower()


def likeness(said: str, name: str) -> float:
    """1.0 when both are said the same way; 0 when they are too different to ask about."""
    def ratio(a: str, b: str) -> float:
        return difflib.SequenceMatcher(None, a, b).ratio()
    spelled = ratio(re.sub(r'\s', '', said).lower(), re.sub(r'\s', '', name).lower())
    heard = ratio(sound(said), sound(name))
    return max(spelled if spelled >= 0.4 else 0.0, heard if heard >= 0.75 else 0.0)
