"""After an answer the microphone hears everybody in the room: only what is said to Kage gets an answer."""
from collections import deque
import asyncio
from types import SimpleNamespace

import pytest

from core.typed_text import TypedText
from core import addressed
from core.audio_orchestrator import AudioOrchestrator
from core.server import KageServer
from core.session_state import SessionState


class Model:
    def __init__(self, letter='B', error=None):
        self.letter, self.error, self.asked = letter, error, []

    def generate(self, messages, **_):
        self.asked.append(messages[-1]['content'])
        return SimpleNamespace(text='' if self.error else self.letter, error=self.error)


HISTORY = [{'role': 'user', 'content': '今天天气怎么样'}, {'role': 'assistant', 'content': '今天多云。'}]


def test_the_model_judges_with_the_last_exchange_in_view():
    model = Model('A')
    assert addressed.to_kage('适合跑步吗', HISTORY, model)
    assert all(words in model.asked[0] for words in ('今天天气怎么样', '今天多云。', '适合跑步吗'))
    assert not addressed.to_kage('哎，对呀', HISTORY, Model('B'))
    assert not addressed.to_kage('哎，对呀', HISTORY, Model(error='down'))         # unsure: her name still works


@pytest.mark.parametrize('text', ['撤销', '声音小一点', '明天天气怎么样'])
def test_plain_commands_need_no_model(text):
    model = Model()
    assert addressed.to_kage(text, HISTORY, model) and not model.asked


def test_yes_counts_only_when_she_asked():
    assert addressed.to_kage('对', HISTORY, Model(), waiting=True)
    assert addressed.to_kage('好啊', [HISTORY[0], {'role': 'assistant', 'content': '要不要放点音乐？'}], Model())
    assert not addressed.to_kage('对', HISTORY, Model())


def converse(script, letters='', typed=None, wakeword=True):
    """Run the real loop. script: what each listen() hears, as (words, her name was said) or None for silence.
    Returns the requests answered, the times allowed for each listen, and what the window was told."""
    server = object.__new__(KageServer)
    answered, waits, shown, judged = [], [], [], iter(letters)
    heard = iter(script)

    class Ears:
        wakeword_enabled, on_partial, called, wakes = True, None, False, 0

        def wait_for_wakeword(self, seconds):
            self.wakes += 1
            if self.wakes > (0 if typed else 1):
                server.is_running = False
                return False
            return True

        def listen(self, timeout_sec=8, stop=None):
            waits.append(timeout_sec)
            said = next(heard, 'end')
            if said == 'end':
                server.is_running = False
            text, self.called = said if isinstance(said, tuple) else ('', False)
            return text

    async def nothing(*a, **k):
        pass

    async def answer(text, emotion):
        answered.append(text)

    async def send(kind, data):
        shown.append((kind, data.get('text')))
    model = SimpleNamespace(generate=lambda **k: SimpleNamespace(text=next(judged), error=None))
    server._background_done = deque()
    server.is_running, server._heartbeat_enabled, server._text_only_mode, server._ui_state = True, False, False, 'IDLE'
    server.ears, server._active_turn_id, server._stuck_hearing = Ears(), None, None
    server.session = SessionState()
    server.assistant = SimpleNamespace(history=lambda: HISTORY, private_model=model)
    server.audio_orchestrator = AudioOrchestrator(wakeword_enabled_cfg=wakeword)
    server.mouth = SimpleNamespace(chime=lambda: None)
    server.mouth_speak, server._answer, server.send_state, server.send_message = nothing, answer, nothing, send

    async def go():
        server._text_input_queue = TypedText()
        if typed:
            await server._text_input_queue.put(('t', typed))
        await asyncio.wait_for(server.run_loop(), 5)
    asyncio.run(go())
    return answered, waits, shown


def test_after_a_typed_request_the_microphone_waits_for_her_name():
    answered, waits, _ = converse([('哎，王者计算，不是在什么天上', False)], 'A', typed='桌面有什么')
    assert answered == ['桌面有什么'] and waits == []


def test_talk_to_others_is_not_answered_and_not_shown():
    answered, _, shown = converse([('今天天气怎么样', False), ('哎，对呀', False), None], 'B')
    assert answered == ['今天天气怎么样']
    assert ('transcription', '哎，对呀') not in shown and shown[-1] == ('hearing', '')        # its words leave the screen


def test_a_follow_up_without_her_name_is_answered():
    assert converse([('今天天气怎么样', False), ('适合跑步吗', False), None], 'A')[0] == ['今天天气怎么样', '适合跑步吗']


def test_her_name_is_enough():
    assert converse([('今天天气怎么样', False), ('哎，对呀', True), None])[0] == ['今天天气怎么样', '哎，对呀']


def test_talk_nearby_does_not_keep_her_listening():
    _, waits, _ = converse([('今天天气怎么样', False)] + [('哎，对呀', False)] * 3 + [None], 'BBB')
    assert waits[1] <= 8 and all(later < earlier for earlier, later in zip(waits[1:], waits[2:]))


def test_with_the_name_switched_off_everything_is_a_request():
    assert converse([('哎，对呀', False), ('一路', False)], wakeword=False)[0] == ['哎，对呀', '一路']
