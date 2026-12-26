"""What was handed to the background and not yet told to the user, kept across a restart.

Nothing is started again by itself: half of it may be done, or the user closed Kage to stop it. She says what was left."""
from __future__ import annotations

import json
import logging
from pathlib import Path

from core.storage import atomic_write_text

logger = logging.getLogger(__name__)


class JobNotes:
    def __init__(self, path: Path | None = None):
        self._given = path

    @property
    def path(self) -> Path:
        return self._given or Path.home() / '.kage/data/background.json'

    def all(self) -> dict[str, dict]:
        try:
            notes = json.loads(self.path.read_text())
            return notes if isinstance(notes, dict) else {}
        except (OSError, ValueError):
            return {}

    def _write(self, notes: dict) -> None:
        try:
            atomic_write_text(self.path, json.dumps(notes, ensure_ascii=False), private=True)
        except OSError:
            logger.warning('background notes not written', exc_info=True)

    def note(self, job_id: str, request: str, result: str = '') -> None:
        """result: how it ended, once it has ended."""
        self._write(self.all() | {job_id: {'request': request, 'result': result}})

    def told(self, job_id: str) -> None:
        notes = self.all()
        if notes.pop(job_id, None) is not None:
            self._write(notes)


def left_over(note: dict) -> str:
    if note.get('result'):
        return str(note['result'])
    return f"“{str(note.get('request') or '')[:60]}”还没做完，Kage 就关了，可能只做了一部分。还要做的话，再跟我说一遍。"
