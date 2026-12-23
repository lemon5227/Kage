"""The user's own characters: nothing paid for is lost, and money is asked for before it is spent."""
import io
import threading
import time

import numpy as np
from PIL import Image
import pytest

from core.characters import banana, rig, split
from core.characters.studio import Studio, StudioError
from core.evolution.teacher_budget import balance_usd


def png(size=(8, 8)):
    data = io.BytesIO()
    Image.new('RGBA', size, 'red').save(data, 'PNG')
    return data.getvalue()


def layer(box, size):
    image = np.zeros((*size, 4), np.uint8)
    x0, y0, x1, y1 = box
    image[y0:y1, x0:x1] = (200, 150, 120, 255)
    data = io.BytesIO()
    Image.fromarray(image).save(data, 'PNG')
    return data.getvalue()


@pytest.fixture
def studio(tmp_path, monkeypatch):
    monkeypatch.setenv('KAGE_TEACHER_LEDGER', str(tmp_path / 'ledger.sqlite'))
    key = tmp_path / 'gemini.json'
    key.write_text('{"api_key": "x"}')
    monkeypatch.setattr(banana, 'KEY_FILE', key)
    monkeypatch.setattr(rig, 'build', lambda layers, out, name: out.mkdir(exist_ok=True))
    monkeypatch.setattr(rig, 'finish', lambda *_: None)
    calls = []

    def generate(prompt, images=(), *, run_id, max_images=1, **_):
        calls.append(max_images)
        ledger = banana._ledger()
        with banana._lock:
            reservation = ledger.reserve(1, banana._tokens(banana.reserve_usd(max_images)), run_id=run_id)
        fault = studio.fault(prompt, images)
        banana._settle(ledger, reservation, 0.04)
        if isinstance(fault, Exception):
            raise fault
        names = next((n for n, p in (split.BODY, split.FACE, split.EXTRA) if p == prompt), ['picture'])
        box = lambda n: layer((300, 100, 560, 480), (1152, 864)) if n == 'head' else png()
        return [box(n) for n in names][:fault], {}, 0.04
    monkeypatch.setattr(banana, 'generate', generate)
    studio = Studio(tmp_path / 'characters')
    studio.calls, studio.fault = calls, lambda *_: None
    return studio


def settled(studio, character_id):
    for _ in range(300):
        state = studio.get(character_id)
        if state['status'] not in ('drawing', 'splitting'):
            return state
        time.sleep(0.02)
    raise AssertionError(state)


def test_a_character_from_words_to_ready(studio):
    state = settled(studio, studio.draw('绫', '棕色大波浪', 2)['id'])
    assert (state['status'], state['pictures']) == ('picking', ['picture-1.png', 'picture-2.png'])
    state = settled(studio, studio.build(state['id'], 'picture-2.png')['id'])
    assert (state['status'], state['layers_done'], state['label']) == ('ready', 13, '绫')
    assert state['spent_usd'] == pytest.approx(0.20, abs=0.01)       # 2 pictures + 3 split calls


def test_a_missing_layer_costs_only_its_own_group_again(studio):
    state = settled(studio, studio.draw('', 'x', 1)['id'])
    studio.fault = lambda prompt, _: -1 if prompt == split.FACE[1] else None
    state = settled(studio, studio.build(state['id'], 'picture-1.png')['id'])
    assert state['status'] == 'failed' and '5 层' in state['error']
    studio.fault = lambda *_: None
    before = len(studio.calls)
    assert settled(studio, studio.resume(state['id'])['id'])['status'] == 'ready'
    assert len(studio.calls) == before + 1


def test_a_failed_picture_does_not_lose_the_others(studio):
    faults = [RuntimeError('refused')]
    studio.fault = lambda *_: faults.pop() if faults else None
    state = settled(studio, studio.draw('', 'x', 3)['id'])
    assert state['status'] == 'picking' and len(state['pictures']) == 2 and 'refused' in state['error']


def test_closing_kage_halfway_can_be_resumed(studio, tmp_path):
    state = settled(studio, studio.draw('', 'x', 1)['id'])
    studio._save({**state, 'status': 'splitting', 'picked': 'picture-1.png'})
    again = Studio(tmp_path / 'characters')
    assert again.get(state['id'])['status'] == 'stopped'
    assert settled(again, again.resume(state['id'])['id'])['status'] == 'ready'


def test_no_money_no_key_no_start(studio, monkeypatch):
    monkeypatch.setenv('KAGE_TEACHER_CAP_USD', '0.10')
    with pytest.raises(StudioError, match='余额不够'):
        studio.draw('', 'x', 4)
    banana.KEY_FILE.unlink()
    with pytest.raises(StudioError, match='密钥'):
        studio.draw('', 'x', 1)
    assert studio.calls == [] and studio.list() == []


def test_one_character_at_a_time(studio):
    gate = threading.Event()
    studio.fault = lambda *_: gate.wait(5) and None
    first = studio.draw('', 'x', 1)
    with pytest.raises(StudioError, match='正在做另一个'):
        studio.draw('', 'y', 1)
    gate.set()
    assert settled(studio, first['id'])['status'] == 'picking'


def test_reading_the_balance_leaves_calls_in_flight_alone(studio):
    ledger = banana._ledger()
    reservation = ledger.reserve(1, banana._tokens(1.0))
    assert balance_usd() == pytest.approx(3.0, abs=0.01)             # held at its cap
    states = lambda: [row[0] for row in ledger._connection().execute('SELECT state FROM evolution_budget')]
    assert states() == ['pending']
    banana._settle(ledger, reservation, 0.25)
    assert balance_usd() == pytest.approx(3.75, abs=0.01) and states() == ['settled']


def test_ids_cannot_leave_the_folder(studio):
    for bad in ('../x', 'my-1', 'my-20261223181246/../..'):
        with pytest.raises(StudioError):
            studio.folder(bad)


def test_saved_key_is_private(studio):
    banana.save_key('new')
    assert banana.KEY_FILE.stat().st_mode & 0o777 == 0o600


def test_a_neck_drawn_on_the_head_is_removed_and_a_head_without_one_is_left_alone():
    import numpy as np
    from core.characters.rig import trim_neck
    plain = np.zeros((200, 200, 4), np.float32)
    for x in range(40, 160):                            # a V-shaped jaw with a dark outline
        row = 150 - abs(x - 100) // 2
        plain[20:row, x] = (240, 220, 200, 255)
        plain[row:row + 3, x] = (40, 20, 20, 255)
    necked = plain.copy()
    necked[..., 3][100:170, 75:125] = 255
    necked[..., :3][(plain[..., 3] == 0) & (necked[..., 3] > 0)] = (190, 150, 140)
    assert (trim_neck(plain.copy()) == plain).all()
    left = trim_neck(necked)[..., 3]
    assert abs(int((left > 128).sum()) - int((plain[..., 3] > 128).sum())) < 60
