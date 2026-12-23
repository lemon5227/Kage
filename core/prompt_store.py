"""Fixed prompts, read once by the local model and kept on disk.

Reading 1700 tokens takes this Mac about seven seconds; loading the model's memory of them back takes 0.06 s. So each
fixed prompt is saved the first time and restored whenever the model starts again. A file belongs to one model file,
engine and prompt; anything else is read anew.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
from pathlib import Path
import time
import urllib.request

logger = logging.getLogger(__name__)


class PromptStore:
    def __init__(self, folder: str | Path):
        self.folder = Path(folder)
        self._sources: list = []                                   # (slot, name, () -> (messages, tools))

    def register(self, slot: int, name: str, source) -> None:
        self._sources = [s for s in self._sources if s[1] != name] + [(slot, name, source)]

    def warm(self, url: str, engine_key: str) -> dict[str, str]:
        """Bring every fixed prompt into the model's memory. Returns what was done for each: restored, read or failed."""
        self.folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        done = {}
        for slot, name, source in self._sources:
            started = time.monotonic()
            try:
                messages, tools = source()
                key = hashlib.sha256((engine_key + json.dumps([messages, tools], ensure_ascii=False)).encode()).hexdigest()[:16]
                file = self.folder / f'{name}-{key}.bin'
                done[name] = 'restored' if file.is_file() and self._restore(url, slot, file) else self._read(
                    url, slot, name, file, messages, tools)
            except Exception as error:
                logger.warning('fixed prompt %s not ready: %s', name, error)
                done[name] = 'failed'
            logger.info('fixed prompt %s: %s in %.2f s', name, done[name], time.monotonic() - started)
        return done

    def _restore(self, url: str, slot: int, file: Path) -> bool:
        try:
            return _post(f'{url}/slots/{slot}?action=restore', {'filename': file.name}, 20).get('n_restored', 0) > 0
        except (OSError, ValueError):
            file.unlink(missing_ok=True)                            # half written, or from another engine
            return False

    def _read(self, url: str, slot: int, name: str, file: Path, messages: list, tools: list) -> str:
        body = {'messages': messages + [{'role': 'user', 'content': '。'}], 'max_tokens': 1, 'temperature': 0, 'id_slot': slot,
                'cache_prompt': True}
        _post(f'{url}/v1/chat/completions', body | ({'tools': tools} if tools else {}), 120)
        _post(f'{url}/slots/{slot}?action=save', {'filename': file.name}, 30)
        for old in self.folder.glob(f'{name}-*.bin'):
            if old != file:
                old.unlink(missing_ok=True)
        os.chmod(file, 0o600)                                       # holds the user's profile
        return 'read'


def _post(url: str, body: dict, timeout: float) -> dict:
    request = urllib.request.Request(url, json.dumps(body).encode(), {'Content-Type': 'application/json'})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.load(response)
