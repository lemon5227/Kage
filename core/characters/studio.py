"""The user's own characters: one folder each in ~/.kage/characters, from the first picture to the finished rig.

  <id>/state.json  picture-N.png  layers-N/  rig/rig.json + parts + portrait.png  check.png

Work runs in a thread and every step is saved, so nothing paid for is lost when Kage is closed halfway.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
import logging
import os
from pathlib import Path
import re
import shutil
import threading
import time

from core.characters import banana, draw, rig, split
from core.evolution.budget import BudgetExhaustedError

logger = logging.getLogger(__name__)
ID = re.compile(r'my-[0-9]{14}')
MAX_PICTURES = 4
PICTURE_USD, SPLIT_USD = 0.05, 0.50         # what the user is told; the ledger books the real cost
BUSY = ('drawing', 'splitting')


class StudioError(Exception):
    """A message for the user."""


def _layers(folder: Path, picture: str) -> Path:
    return folder / picture.replace('picture', 'layers').removesuffix('.png')    # kept per picture


class Studio:
    def __init__(self, root):
        self.root = Path(root)
        self._lock = threading.Lock()
        self._pool = ThreadPoolExecutor(1, thread_name_prefix='character')
        self._running: str | None = None

    # -- reading

    def folder(self, character_id: str) -> Path:
        folder = self.root / character_id
        if not ID.fullmatch(character_id) or not (folder / 'state.json').is_file():
            raise StudioError('找不到这个角色')
        return folder

    def list(self) -> list[dict]:
        ids = sorted((p.parent.name for p in self.root.glob('my-*/state.json')), reverse=True)
        return [self.get(i) for i in ids]

    def get(self, character_id: str) -> dict:
        folder = self.folder(character_id)
        state = json.loads((folder / 'state.json').read_text())
        if state['status'] in BUSY and self._running != character_id:      # Kage was closed in the middle
            state.update(status='stopped', error='上次做到一半 Kage 关掉了。可以接着做，已经付过钱的部分不会再收。')
        state['pictures'] = sorted(p.name for p in folder.glob('picture-*.png'))
        layers = _layers(folder, state['picked'] or 'picture-0.png')
        state['layers_done'] = sum((layers / f'{n}.png').exists() for n in split.LAYERS)
        state['layers_total'] = len(split.LAYERS)
        return state

    def budget(self) -> dict:
        key = banana.KEY_FILE.is_file()
        return {'has_key': key, 'left_usd': round(banana.left(), 2), 'picture_usd': PICTURE_USD,
                'split_usd': SPLIT_USD, 'max_pictures': MAX_PICTURES}

    # -- work

    def draw(self, label: str, look: str, count: int) -> dict:
        label, look = label.strip()[:20], look.strip()[:600]
        if not look:
            raise StudioError('先选几个标签，或者写一句描述')
        count = max(1, min(MAX_PICTURES, count))
        self._afford(count * banana.reserve_usd(1))
        character_id = time.strftime('my-%Y%m%d%H%M%S')
        state = {'id': character_id, 'label': label or '新角色', 'look': look, 'count': count, 'status': 'drawing',
                 'picked': None, 'error': None, 'spent_usd': 0.0}
        with self._start(character_id):
            (self.root / character_id).mkdir(parents=True)
            self._save(state)
        self._pool.submit(self._run, character_id, self._draw)
        return self.get(character_id)

    def build(self, character_id: str, picture: str) -> dict:
        folder = self.folder(character_id)
        if not re.fullmatch(r'picture-[0-9]\.png', picture) or not (folder / picture).is_file():
            raise StudioError('先选一张图')
        state = self.get(character_id)
        self._afford(split.missing_usd(_layers(folder, picture)))
        with self._start(character_id):
            self._save({**state, 'status': 'splitting', 'picked': picture, 'error': None})
        self._pool.submit(self._run, character_id, self._build)
        return self.get(character_id)

    def resume(self, character_id: str) -> dict:
        """Go on after an error or a restart. Only what is missing is paid for."""
        state = self.get(character_id)
        if state['picked']:
            return self.build(character_id, state['picked'])
        self._afford((state['count'] - len(state['pictures'])) * banana.reserve_usd(1))
        with self._start(character_id):
            self._save({**state, 'status': 'drawing', 'error': None})
        self._pool.submit(self._run, character_id, self._draw)
        return self.get(character_id)

    def rename(self, character_id: str, label: str) -> dict:
        label = label.strip()[:20]
        if not label:
            raise StudioError('名字不能是空的')
        with self._lock:
            state = json.loads((self.folder(character_id) / 'state.json').read_text())
            self._save({**state, 'label': label})
        return self.get(character_id)

    def delete(self, character_id: str) -> None:
        """Into the Trash: the pictures cost money, so a wrong click must be recoverable."""
        folder = self.folder(character_id)
        if self._running == character_id:
            raise StudioError('还在制作，等它做完再删')
        trash = Path('~/.Trash').expanduser()
        shutil.move(str(folder), str(trash / f'Kage-{character_id}-{int(time.time())}'))

    # -- inside

    def _afford(self, usd: float) -> None:
        if usd <= 0:
            return
        if not banana.KEY_FILE.is_file():
            raise StudioError('还没有 Gemini 密钥，画不了图')
        left = banana.left()
        if left < usd:
            raise StudioError(f'余额不够：还剩 ${left:.2f}，这一步要先留出 ${usd:.2f}')

    def _start(self, character_id: str):
        studio = self

        class Slot:
            def __enter__(self):
                studio._lock.acquire()
                if studio._running:
                    studio._lock.release()
                    raise StudioError('正在做另一个角色，等它做完再开始')
                studio._running = character_id

            def __exit__(self, kind, *_):
                if kind:
                    studio._running = None
                studio._lock.release()
        return Slot()

    def _run(self, character_id: str, work) -> None:
        folder = self.root / character_id
        state = json.loads((folder / 'state.json').read_text())
        before = banana.left()
        try:
            changes = work(folder, state)
        except split.WrongLayerCount as error:
            changes = {'status': 'failed', 'error': f'拆图时应该给 {error.asked} 层，这次给了 {error.got} 层，用不了。'
                                                    '再试一次只重付这一组，其他图层留着。'}
        except BudgetExhaustedError:
            changes = {'status': 'failed', 'error': '余额不够了。已经做好的部分留着。'}
        except Exception as error:
            logger.exception('character %s failed', character_id)
            changes = {'status': 'failed', 'error': str(error)[:300]}
        spent = max(0.0, before - banana.left())
        with self._lock:
            state = json.loads((folder / 'state.json').read_text())        # the label may have changed meanwhile
            self._save({**state, 'spent_usd': round(state['spent_usd'] + spent, 3), **changes})
            self._running = None

    @staticmethod
    def _draw(folder: Path, state: dict) -> dict:
        _, errors = draw.draw(folder, [state['look']] * state['count'], run_id=f'avatar-draw-{state["id"]}')
        if errors and not list(folder.glob('picture-*.png')):
            raise errors[0]
        return {'status': 'picking', 'error': f'有 {len(errors)} 张没画成：{str(errors[0])[:200]}' if errors else None}

    @staticmethod
    def _build(folder: Path, state: dict) -> dict:
        layers = _layers(folder, state['picked'])
        split.split(folder / state['picked'], layers)
        rig.build(layers, folder / 'rig', state['id'])
        rig.finish(layers, folder / 'rig', folder / 'check.png')
        return {'status': 'ready', 'error': None}

    def _save(self, state: dict) -> None:
        for derived in ('pictures', 'layers_done', 'layers_total'):
            state.pop(derived, None)
        path = self.root / state['id'] / 'state.json'
        temporary = path.with_suffix('.tmp')
        temporary.write_text(json.dumps(state, ensure_ascii=False, indent=1))
        os.replace(temporary, path)
