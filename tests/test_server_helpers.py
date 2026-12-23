import asyncio
import pytest

from core.dialog_state_machine import DialogStateSnapshot
from core.config import with_config_defaults
from core.server import KageServer


def test_with_config_defaults_adds_local_runtime_defaults():
    cfg = with_config_defaults({"model": {"path": "Qwen/Qwen3-4B-GGUF"}})

    runtime = cfg["model"]["local_runtime"]
    assert runtime["engine"] == "llama.cpp"
    assert runtime["host"] == "127.0.0.1"
    assert runtime["port"] == 18080
    assert runtime["ctx"] == 8192
    assert runtime["reasoning"] == "off"
    broker = cfg["model"]["broker"]
    assert broker["routing_provider"] == "local"
    assert broker["background_provider"] == "local"
    assert len(cfg["model"]["local_profiles"]) >= 2
    assert cfg["model"]["local_profiles"][0]["model"] == "Qwen/Qwen3-4B-GGUF"


def test_with_config_defaults_preserves_overrides():
    cfg = with_config_defaults({"model": {"local_runtime": {"port": 9009, "ngl": 42}}})

    runtime = cfg["model"]["local_runtime"]
    assert runtime["port"] == 9009
    assert runtime["ngl"] == 42
    assert runtime["engine"] == "llama.cpp"


def test_with_config_defaults_preserves_existing_profiles():
    cfg = with_config_defaults(
        {
            "model": {
                "local_profiles": [
                    {"id": "custom", "label": "Custom", "model": "foo/bar"}
                ]
            }
        }
    )

    assert cfg["model"]["local_profiles"] == [{"id": "custom", "label": "Custom", "model": "foo/bar"}]


def test_state_payload_includes_dialog_snapshot():
    server = object.__new__(KageServer)

    class DialogStateStub:
        @staticmethod
        def snapshot():
            return DialogStateSnapshot(
                pending_action=object(),
                pending_kind="confirm_tool",
            )

    server.dialog_state = DialogStateStub()

    payload = server._state_payload("THINKING")

    assert payload == {
        "state": "THINKING",
        "dialog_phase": "awaiting_confirmation",
        "pending_kind": "confirm_tool",
    }


def test_job_event_payload_includes_dialog_snapshot():
    server = object.__new__(KageServer)

    class DialogStateStub:
        @staticmethod
        def snapshot():
            return DialogStateSnapshot(
                pending_action=None,
                pending_kind="",
            )

    server.dialog_state = DialogStateStub()

    payload = server._job_event_payload("created", {"job_id": "j1", "status": "queued"})

    assert payload == {
        "event": "created",
        "job": {"job_id": "j1", "status": "queued"},
        "dialog_phase": "idle",
        "pending_kind": "",
    }


def test_audio_event_payload_includes_dialog_snapshot():
    server = object.__new__(KageServer)

    class DialogStateStub:
        @staticmethod
        def snapshot():
            return DialogStateSnapshot(
                pending_action=None,
                pending_kind="",
            )

    server.dialog_state = DialogStateStub()

    payload = server._audio_event_payload("speech_activity", source="voice_barge_in")

    assert payload == {
        "event": "speech_activity",
        "source": "voice_barge_in",
        "dialog_phase": "idle",
        "pending_kind": "",
    }


def test_background_completion_notification_only_when_idle():
    server = object.__new__(KageServer)
    server.active_websocket = object()
    server._ui_state = "IDLE"

    text = server._background_completion_notification(
        "completed",
        {"task_type": "multi_step_or_long_task", "notify_on_finish": True},
    )

    assert "完成了" in text

    server._ui_state = "SPEAKING"
    text_busy = server._background_completion_notification(
        "completed",
        {"task_type": "multi_step_or_long_task", "notify_on_finish": True},
    )

    assert text_busy == ""


def test_background_completion_notification_handles_failure():
    server = object.__new__(KageServer)
    server.active_websocket = object()
    server._ui_state = "IDLE"

    text = server._background_completion_notification(
        "failed",
        {"task_type": "cleanup", "notify_on_finish": True},
    )

    assert "没做成" in text


@pytest.mark.parametrize('task_status,check_available,check_passed,expected', [
    ('completed', True, True, '通过'),
    ('failed', True, False, '未通过检查'),
    ('failed', True, None, '执行失败，目标未确认'),
    ('failed', False, None, '执行失败，目标未确认'),
    ('unknown', False, None, '待确认'),
    ('stopped', True, None, '已停止'),
])
def test_browser_notification_uses_checked_task_status(task_status, check_available, check_passed, expected):
    server = object.__new__(KageServer)
    server.active_websocket = object()
    server._ui_state = 'IDLE'
    text = server._background_completion_notification('completed', {
        'task_type': 'browser_experiment', 'status': task_status,
        'result': {'task_status': task_status, 'check_available': check_available,
                   'check_passed': check_passed}, 'notify_on_finish': True,
    })
    assert expected in text
    if task_status != 'completed':
        assert '完成了' not in text


def test_browser_job_event_updates_panel_without_starting_speech():
    server = object.__new__(KageServer)
    server.active_websocket = object()
    server._ui_state = 'IDLE'
    server._speech_revision = 7
    server._job_event_payload = lambda event, job: {'event': event, 'job': job}
    logged = []
    server._log_server_event = lambda *args, **kwargs: logged.append((args, kwargs))
    sent = []
    spoken = []

    async def send_message(kind, payload):
        sent.append((kind, payload))

    async def mouth_speak(text, _emotion):
        spoken.append(text)
        server._speech_revision += 1
        server._ui_state = 'SPEAKING'

    server.send_message = send_message
    server.mouth_speak = mouth_speak
    browser = {'task_type': 'browser_experiment', 'job_id': 'browser-1', 'status': 'completed',
               'result': {'task_status': 'completed', 'check_available': True, 'check_passed': True}}
    asyncio.run(server._notify_job_event('completed', browser))

    assert sent == [('job', {'event': 'completed', 'job': browser})]
    assert spoken == []
    assert server._speech_revision == 7
    assert server._ui_state == 'IDLE'
    assert logged == [(('job.browser_event',), {
        'event': 'completed', 'job_id': 'browser-1',
        'task_type': 'browser_experiment', 'task_status': 'completed',
    })]

    ordinary = {'task_type': 'cleanup', 'job_id': 'ordinary-1', 'status': 'completed'}
    asyncio.run(server._notify_job_event('completed', ordinary))
    assert sent[-1] == ('job', {'event': 'completed', 'job': ordinary})
    assert len(spoken) == 1 and '完成了' in spoken[0]
    assert server._speech_revision == 8
    assert server._ui_state == 'SPEAKING'


def test_interrupt_speech_updates_state_when_playing():
    server = object.__new__(KageServer)
    server._speech_revision = 0
    server._ui_state = "SPEAKING"

    class MouthStub:
        @staticmethod
        def stop_playback():
            return True

    states = []

    async def fake_send_state(state):
        states.append(state)

    logged = {}

    def fake_log_server_event(event, **fields):
        logged["event"] = event
        logged["fields"] = fields

    server.mouth = MouthStub()
    server.send_state = fake_send_state
    server._log_server_event = fake_log_server_event

    interrupted = asyncio.run(server.interrupt_speech(reason="text_input"))

    assert interrupted is True
    assert states == ["LISTENING"]
    assert logged["event"] == "speech.interrupt"
    assert logged["fields"]["reason"] == "text_input"


def test_a_replaced_window_does_not_cut_off_the_new_one():
    server = object.__new__(KageServer)
    old, new = object(), object()
    server.active_websocket = new
    asyncio.run(server.disconnect(old))
    assert server.active_websocket is new
    asyncio.run(server.disconnect(new))
    assert server.active_websocket is None


def test_calling_her_name_while_she_speaks_stops_her():
    server = object.__new__(KageServer)
    server._speech_revision = 1
    server._ui_state = "SPEAKING"
    heard = iter([False, True])
    server.ears = type("Ears", (), {"wait_for_wakeword": staticmethod(lambda timeout, while_speaking: next(heard))})()
    reasons, events = [], []

    async def interrupt_speech(reason):
        reasons.append(reason)

    async def notify(event, **fields):
        events.append(event)
    server.interrupt_speech, server._notify_audio_event = interrupt_speech, notify
    asyncio.run(server._monitor_voice_barge_in(1))
    assert reasons == ["voice_barge_in"] and events == ["speech_activity"]


def _proactive_server(*, websocket=True, ui_state="IDLE", text_only=False):
    server = object.__new__(KageServer)
    server.active_websocket = object() if websocket else None
    server._ui_state = ui_state
    server._text_only_mode = text_only
    sent, spoken = [], []

    async def send_message(type_, data):
        sent.append((type_, data))

    async def mouth_speak(text, emotion="neutral"):
        spoken.append(text)

    server.send_message = send_message
    server.mouth_speak = mouth_speak
    server._log_server_event = lambda *a, **k: None
    return server, sent, spoken


def test_proactive_notifications_are_sent_and_spoken_when_idle():
    server, sent, spoken = _proactive_server()
    notes = [{"type": "天气检查", "content": "要带伞", "timestamp": "t"}]

    asyncio.run(server._deliver_proactive_notifications(notes))

    assert sent == [("proactive", {"event": "heartbeat", "notification": notes[0]})]
    assert spoken == ["要带伞"]


def test_proactive_notifications_do_not_interrupt_busy_or_text_only_ui():
    for kwargs in ({"ui_state": "SPEAKING"}, {"text_only": True}, {"websocket": False}):
        server, sent, spoken = _proactive_server(**kwargs)
        asyncio.run(server._deliver_proactive_notifications([{"type": "x", "content": "hi"}]))
        assert spoken == [], kwargs
        assert len(sent) == 1


def test_proactive_notification_without_content_is_not_spoken():
    server, sent, spoken = _proactive_server()
    asyncio.run(server._deliver_proactive_notifications([{"type": "x", "content": "  "}]))
    assert spoken == []
    assert len(sent) == 1


def test_one_request_is_said_remembered_and_logged_once(monkeypatch, tmp_path):
    from types import SimpleNamespace

    from core.session_state import SessionState
    from core.turn import Reply
    server = object.__new__(KageServer)
    server._text_only_mode = True
    said, sent, noted, logged = [], [], [], []
    server.session, server.assistant, server._active_turn_id = SessionState(), SimpleNamespace(history=list), 't1'
    server.facts = SimpleNamespace(note=lambda a, b: noted.append((a, b)))
    server.activity_log = SimpleNamespace(record=lambda **k: logged.append(k))
    server._log_server_event = lambda *a, **k: None

    async def speak(text, emotion):
        said.append(text)

    async def send(*a, **k):
        sent.append(a)
    server.mouth_speak, server.send_message, server.send_state = speak, send, send
    pending = object()

    async def handle(turn, app):
        assert turn.id == 't1' and app is server.assistant
        return Reply('做好了', 'agentic_loop', [{'name': 'x'}], pending=pending, review={'id': 't1'})
    monkeypatch.setattr('core.server.handle_turn', handle)
    asyncio.run(server._answer('做件事', 'neutral'))
    assert said == ['做好了'] and noted == [('做件事', '做好了')] and server.session.pending_action is pending
    assert [t['content'] for t in server.session.get_history()] == ['做件事', '做好了']
    assert len(logged) == 1 and logged[0]['path'] == 'agentic_loop' and logged[0]['tools'] == [{'name': 'x'}]
    assert ('turn_review', {'turn_id': 't1', 'auto_check': {}}) in sent


def test_without_a_microphone_she_stays_quiet_and_typing_works(monkeypatch):
    """No input device: nothing is said about it again and again, tries get rarer, and typed text is answered."""
    from types import SimpleNamespace
    server = object.__new__(KageServer)
    said, answered, tries = [], [], []

    class Ears:
        on_partial = None

        def wait_for_wakeword(self, seconds):
            tries.append(1)
            raise OSError('no input device')

    async def nothing(*a, **k):
        pass

    async def speak(text, *a):
        said.append(text)

    async def answer(text, emotion):
        answered.append(text)
        server.is_running = False
    server.is_running, server._heartbeat_enabled, server._text_only_mode, server._ui_state = True, False, False, 'IDLE'
    server.ears, server._active_turn_id = Ears(), None
    server.audio_orchestrator = SimpleNamespace(should_wait_for_wakeword=lambda **k: True)
    server.mouth_speak, server._answer, server.send_state, server.send_message = speak, answer, nothing, nothing

    async def go():
        server._text_input_queue = asyncio.Queue()
        loop = asyncio.create_task(server.run_loop())
        await asyncio.sleep(1.3)
        await server._text_input_queue.put(('t1', '你好'))
        await asyncio.wait_for(loop, 3)
    asyncio.run(go())
    assert said == ['Kage 在这。'] and answered == ['你好'] and len(tries) <= 3


def test_typing_is_answered_while_the_microphone_waits_for_permission():
    """Opening the microphone blocks until the user answers the system's question; that must not block typing."""
    import threading
    from types import SimpleNamespace
    server = object.__new__(KageServer)
    answered, opened, allowed = [], [], threading.Event()

    class Ears:
        on_partial = None

        def wait_for_wakeword(self, seconds):
            opened.append(1)
            allowed.wait(8)
            return False

    async def nothing(*a, **k):
        pass

    async def answer(text, emotion):
        answered.append(text)
        server.is_running = len(answered) < 2
    server.is_running, server._heartbeat_enabled, server._text_only_mode, server._ui_state = True, False, False, 'IDLE'
    server.ears, server._active_turn_id = Ears(), None
    server.audio_orchestrator = SimpleNamespace(should_wait_for_wakeword=lambda **k: True)
    server.mouth_speak, server._answer, server.send_state, server.send_message = nothing, answer, nothing, nothing

    async def go():
        server._text_input_queue = asyncio.Queue()
        loop = asyncio.create_task(server.run_loop())
        await asyncio.sleep(0.2)
        for text in ('你好', '在吗'):
            await server._text_input_queue.put(('t', text))
            await asyncio.sleep(1.5)
        try:
            await asyncio.wait_for(loop, 1)
        finally:
            allowed.set()
    asyncio.run(go())
    assert answered == ['你好', '在吗'] and len(opened) == 1       # and it is not opened a second time meanwhile


def test_an_answer_ends_although_the_microphone_is_stuck():
    """The thread that opens the microphone holds the ears' lock; forgetting her own voice must not wait for it."""
    import threading
    import time

    from core.ears import KageEars
    ears = object.__new__(KageEars)
    ears._lock = threading.Lock()
    ears._lock.acquire()                                  # another thread is inside, waiting for the system
    done = threading.Thread(target=ears.forget, daemon=True)
    started = time.monotonic()
    done.start()
    done.join(3)
    assert not done.is_alive() and time.monotonic() - started < 1.5
