"""She starts talking after the first sentence, keeps going when one fails, and stops at once when asked something new."""
import asyncio
import time
from types import SimpleNamespace

import pytest

from core.avatar_animation import AvatarAnimation
from core.speech_engine import Speech, mouth_speak, sentences


def test_sentences():
    assert sentences('今天有雨，3.5到8度。记得带伞，路上小心一点！') == ['今天有雨，3.5到8度。', '记得带伞，路上小心一点！']
    assert sentences('好的。我现在就去看看桌面。') == ['好的。我现在就去看看桌面。']                  # too short to stand alone
    assert sentences('看 github.com/a.b?x=1 和 3.14，U.S. 也行') == ['看 github.com/a.b?x=1 和 3.14，U.S. 也行']
    assert sentences('他说：“走吧，我们现在就出发。”然后大家都跟着出去了。') == ['他说：“走吧，我们现在就出发。”', '然后大家都跟着出去了。']
    long = '，'.join(['这是一段没有句号的话'] * 12)
    assert ''.join(sentences(long)) == long and all(len(s) <= 60 for s in sentences(long))
    assert sentences('') == [] and sentences('I like it. It works well today.') == ['I like it.', 'It works well today.']


class Mouth:
    def __init__(self, fail=(), length=0.02):
        self.made, self.played, self.dropped, self.fail, self.length = [], [], [], fail, length

    async def generate_speech_file(self, text, emotion='neutral'):
        self.made.append(text)
        await asyncio.sleep(0.01)
        return None if text in self.fail else text

    def play_audio_file(self, path, stopped=lambda: False):
        end = time.monotonic() + self.length
        while time.monotonic() < end and not stopped():
            time.sleep(0.005)
        self.played.append(path)

    def discard(self, path):
        self.dropped.append(path)


@pytest.fixture
def server():
    s = SimpleNamespace(_speech_revision=0, _text_only_mode=False, _ui_state='THINKING', mouth=Mouth(), ears=None, sent=[],
                        avatar_animation=AvatarAnimation(), audio_orchestrator=SimpleNamespace(should_enable_voice_barge_in=lambda **k: False))

    async def send_message(kind, data):
        s.sent.append((kind, data))

    async def send_state(state):
        s._ui_state = state
        s.sent.append(('state', state))
    s.send_message, s.send_state = send_message, send_state
    return s


A, B, C = '第一句话说在这里。', '第二句话说在这里。', '第三句话说在这里。'


def test_one_bad_sentence_is_skipped_and_the_text_is_whole(server):
    server.mouth.fail = (B,)
    assert asyncio.run(mouth_speak(server, A + B + C)) is True
    assert server.mouth.played == [A, C]
    assert [d['text'] for kind, d in server.sent if kind == 'speech'] == [A + B + C]
    assert [d for kind, d in server.sent if kind == 'state'] == ['SPEAKING', 'IDLE'] and server.talking is False


def test_a_new_request_stops_her_within_200_ms(server):
    server.mouth.length = 5

    async def run():
        talking = asyncio.create_task(mouth_speak(server, A + B + C))
        await asyncio.sleep(0.1)
        server._speech_revision += 1
        started = time.monotonic()
        assert await talking is False
        return time.monotonic() - started
    assert asyncio.run(run()) < 0.2
    assert server.mouth.played == [A] and set(server.mouth.dropped) == {B, C}
    assert ('state', 'IDLE') not in server.sent                       # the new request owns the state now


def test_the_first_sentence_is_heard_while_the_rest_is_written(server):
    async def run():
        speech = Speech(server)
        for piece in ('第一句话', '说在这里。第二', '句话说在'):
            speech.feed(piece)
        await asyncio.sleep(0.1)
        assert server.mouth.played == [A]
        speech.feed('这里。')
        return await speech.finish(A + B)
    assert asyncio.run(run()) is True
    assert server.mouth.played == [A, B] and [d['text'] for k, d in server.sent if k == 'speech'] == [A + B]


def test_when_the_answer_changed_she_starts_over(server):
    async def run():
        speech = Speech(server)
        speech.feed(A)
        await asyncio.sleep(0.005)
        return await speech.finish(C)
    assert asyncio.run(run()) is True
    assert server.mouth.played[-1] == C


def test_the_model_answer_is_streamed_and_returned_whole(monkeypatch):
    import io
    import json
    from core import model_provider as mp
    events = [{'choices': [{'delta': {'content': piece}}]} for piece in ('冬天', '很冷。')]
    events += [{'choices': [{'delta': {}, 'finish_reason': 'stop'}]}, {'choices': [], 'usage': {'prompt_tokens': 7, 'completion_tokens': 3}}]
    raw = ''.join(f'data: {json.dumps(e)}\n\n' for e in events) + 'data: [DONE]\n\n'
    monkeypatch.setattr('urllib.request.urlopen', lambda *a, **k: io.BytesIO(raw.encode()))
    monkeypatch.setattr(mp, 'wake_local_model', lambda url: None)
    got = []
    answer = mp.OpenAICompatibleProvider('k', 'm', 'http://x').generate([], on_text=got.append)
    assert got == ['冬天', '很冷。'] and answer.text == '冬天很冷。' and answer.error is None


def test_reasoning_is_never_said():
    from core.skills.chat import _answer_only
    said = []
    piece = _answer_only(said.append)
    for text in ('<thi', 'nk>我先想一想这个问题', '</think>答案'):
        piece(text)
    assert said == []
    piece = _answer_only(said.append)
    for text in ('冬天很冷', '，多穿一点再出门', '。'):
        piece(text)
    assert ''.join(said) == '冬天很冷，多穿一点再出门。'


def test_playing_waits_instead_of_spinning_and_deletes_its_file(monkeypatch, tmp_path):
    from core import mouth as m
    monkeypatch.setattr(m.pygame.mixer, 'init', lambda: None)
    busy = iter([True] * 5 + [False])
    monkeypatch.setattr(m.pygame.mixer, 'music', SimpleNamespace(load=lambda p: None, play=lambda: None, stop=lambda: None,
                                                                 unload=lambda: None, get_busy=lambda: next(busy)))
    path = tmp_path / 'a.mp3'
    path.write_text('x')
    started = time.monotonic()
    assert m.KageMouth().play_audio_file(str(path)) is True
    assert time.monotonic() - started > 0.1 and not path.exists()


def test_an_interrupted_answer_can_still_be_read(server):
    async def run():
        speech = Speech(server)
        speech.feed(A)
        await asyncio.sleep(0.05)
        server._speech_revision += 1                            # she is interrupted while the model still writes
        return await speech.finish(A + B)
    assert asyncio.run(run()) is False
    assert [d['text'] for kind, d in server.sent if kind == 'speech'] == [A + B]
