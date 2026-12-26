"""Work done in the background: under the same rules as in front, told when nobody is talking, and a "确认" reaches it."""
import asyncio
from collections import deque
from types import SimpleNamespace

from core.typed_text import TypedText
from core.agentic_loop import LoopResult
from core.server import KageServer
from core.session_state import SessionState
from core.tools import file_ops
from core.turn import Reply
from core.interaction_state import make_pending_confirm_tool

ASKED = '批量把桌面的截图删掉'


def make_server(pending_said=()):
    server = object.__new__(KageServer)
    server.said, server.logged = [], []
    server.is_running, server._heartbeat_enabled, server._text_only_mode, server._ui_state = True, False, True, 'IDLE'
    server.ears, server.mouth, server._active_turn_id, server._stuck_hearing = None, None, None, None
    server.active_websocket = object()
    server._background_done, server._voice_jobs = deque(), set()
    server.session = SessionState()
    server.facts = SimpleNamespace(note=lambda *a: None)
    server.activity_log = SimpleNamespace(record=lambda **k: server.logged.append(k))
    server._log_server_event = lambda *a, **k: None

    async def speak(text, *a):
        server.said.append(text)

    async def nothing(*a, **k):
        pass
    server.mouth_speak, server.send_message, server.send_state = speak, nothing, nothing
    return server


def run_for(server, seconds=0.3, typed=()):
    async def go():
        server._text_input_queue = TypedText()
        for text in typed:
            await server._text_input_queue.put(('t', text))
        loop = asyncio.create_task(server.run_loop())
        await asyncio.sleep(seconds)
        server.is_running = False
        await asyncio.wait_for(loop, 3)
    asyncio.run(go())


TRASH = make_pending_confirm_tool('fs_trash', {'path': '/tmp/a.png'})
QUESTION = Reply('要把 /tmp/a.png 移到废纸篓。确认就说“确认”，不要就说“取消”。', 'need_confirmation', pending=TRASH)
ROW = {'name': 'fs_move', 'arguments': {'src': 'a'}, 'success': True, 'result': '{}'}


def test_a_question_from_the_background_can_be_answered(monkeypatch):
    server = make_server()
    server._background_done.append((ASKED, QUESTION, 10, False))
    run_for(server)
    assert QUESTION.text in server.said[0] and server.session.pending_action is TRASH


def test_the_result_is_told_after_the_request_in_front_and_remembered(monkeypatch):
    server = make_server()
    server._background_done.append((ASKED, Reply('搬好了 12 张。', 'agentic_loop', [ROW]), 10, False))

    async def answer(text, emotion):
        server.said.append('前台：' + text)
    server._answer = answer
    run_for(server, typed=['几点了'])
    assert server.said[0] == '前台：几点了' and '搬好了 12 张。' in server.said[1]
    last = server.session.get_history(tools=True)[-1] if hasattr(server.session, 'load_from_file') else server.session.get_history()[-1]
    assert last['role'] == 'assistant' and '搬好了 12 张。' in last['content']
    assert server.logged[0]['request'] == ASKED and server.logged[0]['tools'] == [ROW]


def test_nothing_is_lost_while_no_window_is_open():
    server = make_server()
    server.active_websocket = None
    server._background_done.append((ASKED, Reply('搬好了。', 'agentic_loop'), 10, False))
    run_for(server)
    assert server.said == [] and len(server._background_done) == 1


def test_an_ordinary_result_does_not_drop_a_question_that_waits():
    server = make_server()
    server.session.pending_action = TRASH
    server._background_done.append((ASKED, Reply('搬好了。', 'agentic_loop'), 10, False))
    run_for(server)
    assert server.session.pending_action is TRASH


def process(server, app, runner):
    server.assistant = app
    return asyncio.run(server._process_background_job({'job_id': 'j', 'input_text': ASKED}, context=runner))


def test_background_work_goes_through_the_same_steps_as_in_front(monkeypatch):
    seen = []

    async def run(turn, app):
        seen.append((turn.text, app.loop, app.trajectories, app.can_run_in_background))
        return QUESTION
    monkeypatch.setattr('core.skills.task.run', run)
    server, front = make_server(), SimpleNamespace(loop='front', trajectories='front', direct='front', can_run_in_background=True)
    result = process(server, front, 'its own')
    assert seen == [(ASKED, 'its own', None, True)] and front.loop == 'front'
    assert result['final_text'] == QUESTION.text
    (request, reply, _, voice, _job), = server._background_done
    assert (request, reply, voice) == (ASKED, QUESTION, False)


def test_a_crash_is_told_too(monkeypatch):
    async def run(turn, app):
        raise RuntimeError('no model')
    monkeypatch.setattr('core.skills.task.run', run)
    server = make_server()
    try:
        process(server, SimpleNamespace(loop=1, trajectories=1, direct=1), 'its own')
    except RuntimeError:
        pass
    assert '没做成' in server._background_done[0][1].text


def test_each_request_keeps_its_own_file_rules(tmp_path):
    """They were one global: a request that ended in front took the protection from the work still running behind it."""
    from core.skills.task import _within
    mine = tmp_path / 'a.txt'
    mine.write_text('x')
    app, checks = SimpleNamespace(doc_scope=True), []

    async def behind():
        await asyncio.sleep(0.05)                       # the one in front starts and ends meanwhile
        checks.append(file_ops._out_of_scope(str(mine)))
        checks.append(file_ops.not_the_named_file('fs_move', {'src': str(tmp_path / 'b.pdf')}))
        return LoopResult('')

    async def front():
        return LoopResult('')

    async def go():
        file_ops.set_doc_scope([])
        await asyncio.gather(_within('改 a.txt，移走 没有的.pdf', [str(mine)], app, behind()), _within('几点了', [], app, front()))
        checks.append(file_ops._out_of_scope(str(mine)))
    try:
        import core.computer_use.desktop_service as desktop
        before, desktop.missing_files = desktop.missing_files, lambda text: ['没有的.pdf'] if '没有的' in text else []
        asyncio.run(go())
    finally:
        desktop.missing_files = before
        file_ops.set_doc_scope(None)
    assert checks[0] is None and '没有找到' in checks[1]
    assert checks[2] is not None                         # after the request nothing may be edited again


def test_what_was_left_when_kage_closed_is_told_once_and_not_done_again(tmp_path):
    from core.job_notes import JobNotes
    notes = JobNotes(tmp_path / 'background.json')
    notes.note('a', ASKED)
    notes.note('b', '整理下载', '整理好了 5 个。')
    server = make_server()
    server.job_notes = notes
    run_for(server)
    assert '还没做完' in server.said[0] and ASKED in server.said[0] and '整理好了 5 个。' in server.said[1]
    assert notes.all() == {} and (tmp_path / 'background.json').stat().st_mode & 0o077 == 0
    server = make_server()
    server.job_notes = notes
    run_for(server)
    assert server.said == []


def test_a_result_stays_noted_until_it_is_told(tmp_path):
    from core.job_notes import JobNotes
    notes = JobNotes(tmp_path / 'background.json')
    notes.note('a', ASKED, '搬好了。')
    server = make_server()
    server.job_notes, server.active_websocket = notes, None                    # no window: nobody to tell
    run_for(server)
    assert list(notes.all()) == ['a']


def test_a_question_nobody_answered_is_not_asked_again_after_a_restart(monkeypatch, tmp_path):
    from core.job_notes import JobNotes, left_over

    async def run(turn, app):
        return QUESTION
    monkeypatch.setattr('core.skills.task.run', run)
    server = make_server()
    server.job_notes = JobNotes(tmp_path / 'background.json')
    process(server, SimpleNamespace(loop='front', trajectories=None, direct=None, can_run_in_background=True), 'its own')
    (note,) = server.job_notes.all().values()
    assert '还没做完' in left_over(note) and '确认' not in left_over(note)
