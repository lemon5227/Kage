"""What was done is kept with the conversation: after a restart the model still sees the tool calls, not only "移好了"."""
import json
from types import SimpleNamespace

from core.agentic_loop import AgenticLoop, kept
from core.session_manager import SessionManager

MOVED = {'name': 'fs_move', 'arguments': {'src': '~/Desktop/a.txt', 'dest_dir': '~/Documents'}, 'success': True,
         'result': '{"success": true}', 'outcome': 'ok', 'error_type': None, 'error_message': None, 'step': 1}


def restarted(tmp_path, *turns):
    """A loop in a new process, after these (request, answer, tools, private) turns."""
    before = SessionManager(str(tmp_path))
    for request, answer, tools, private in turns:
        before.add_turn('user', request, private=private)
        before.add_turn('assistant', answer, private=private, tools=kept(tools))
    after = SessionManager(str(tmp_path))
    after.load_from_file()
    loop = AgenticLoop(None, None, SimpleNamespace(registry=SimpleNamespace(has_tool=lambda name: name in ('fs_move', 'fs_write'))), after)
    loop.history = lambda: after.get_history(tools=True)
    return loop, after


def test_after_a_restart_the_calls_are_still_there(tmp_path):
    loop, _ = restarted(tmp_path, ('移一下 a.txt', '移好了。', [MOVED], False))
    user, call, result, answer = loop._history()
    assert (user['role'], call['role'], result['role'], answer['content']) == ('user', 'assistant', 'tool', '移好了。')
    made = call['tool_calls'][0]
    assert made['function']['name'] == 'fs_move' and json.loads(made['function']['arguments']) == MOVED['arguments']
    assert result['tool_call_id'] == made['id']


def test_the_same_history_reads_the_same_every_time(tmp_path):
    loop, _ = restarted(tmp_path, ('移一下 a.txt', '移好了。', [MOVED], False))
    assert loop._history() == loop._history()            # else the model's cache is worth nothing


def test_a_failed_call_is_shown_as_failed(tmp_path):
    failed = MOVED | {'success': False, 'outcome': 'error', 'error_type': 'NotFound', 'error_message': '没有这个文件', 'result': ''}
    loop, _ = restarted(tmp_path, ('移一下 a.txt', '没做成。', [failed], False))
    assert '没有这个文件' in loop._history()[2]['content']


def test_long_texts_are_cut_and_mail_is_not_kept(tmp_path):
    long = MOVED | {'name': 'fs_write', 'arguments': {'path': 'a.txt', 'content': '字' * 5000}, 'result': '果' * 5000}
    restarted(tmp_path, ('写 a.txt', '写好了。', [long], False), ('看看邮件', '有一封信。', [MOVED | {'result': '信的内容'}], True))
    lines = [json.loads(line) for line in (tmp_path / 'sessions/current.jsonl').read_text().splitlines()]
    assert len(json.dumps(lines[1], ensure_ascii=False)) < 1500
    assert 'tools' not in lines[3] and '信的内容' not in json.dumps(lines, ensure_ascii=False)


def test_steps_that_are_no_tools_of_the_model_and_old_files_stay_words(tmp_path):
    loop, session = restarted(tmp_path, ('打开某页', '好了。', [MOVED | {'name': 'inner_step'}], False), ('在吗', '在。', [], False))
    assert [m['role'] for m in loop._history()] == ['user', 'assistant'] * 2
    assert all(set(turn) == {'role', 'content'} for turn in session.get_history())       # what other readers get


# --- the start of the conversation stays put, so the model's cache stays good ------------------------------------------
def starts_of(session, turns, text=lambda i: f'第 {i} 句'):
    from core.prompt_builder import PromptBuilder
    builder, sent = PromptBuilder(None, None, None), []
    for i in range(turns):
        sent.append(builder._window(session.get_history(limit=60)))
        session.add_turn('user', text(i))
        session.add_turn('assistant', '好的。')
    return sent


def test_a_long_conversation_is_only_added_to():
    session = SessionManager('', persist=False)
    for i in range(100):
        session.add_turn('user', f'以前 {i}')
        session.add_turn('assistant', '嗯。')
    sent = starts_of(session, 45)
    assert len(sent[0]) == 20
    moved = sum(later[:len(earlier)] != earlier for earlier, later in zip(sent, sent[1:]))
    assert moved <= 2                                    # it was 44: every request read everything again


def test_the_same_words_again_do_not_move_the_start():
    session = SessionManager('', persist=False)
    for _ in range(40):
        session.add_turn('user', '在吗')
        session.add_turn('assistant', '在。')
    sent = starts_of(session, 15, lambda i: '在吗')
    assert max(len(messages) for messages in sent) <= 60 and len(sent[0]) == 20


def test_asking_the_same_again_does_not_change_the_earlier_turn(tmp_path):
    loop, session = restarted(tmp_path, ('移一下 a.txt', '移好了。', [MOVED], False), ('在吗', '在。', [], False))
    seen = [loop._history()]
    for note in ('【现在是 10:00】', '【现在是 10:05】'):
        loop._remember('移一下 a.txt', '移好了。', [{'role': 'user', 'content': '移一下 a.txt\n' + note}, {'role': 'assistant', 'content': '移好了。'}])
        session.add_turn('user', '移一下 a.txt')
        session.add_turn('assistant', '移好了。', tools=kept([MOVED]))
        seen.append(loop._history())
    assert all(later[:len(earlier)] == earlier for earlier, later in zip(seen, seen[1:]))
    assert '10:05' in seen[-1][-2]['content']


def work(i, size):
    """One turn as it is really sent: request with its note, call, a long result, answer."""
    return [{'role': 'user', 'content': f'第 {i} 件事' + '注' * 300}, {'role': 'assistant', 'content': '', 'tool_calls': [{'id': str(i)}]},
            {'role': 'tool', 'content': '果' * size}, {'role': 'assistant', 'content': f'第 {i} 件做好了'}]


def test_when_it_gets_too_long_enough_goes_at_once():
    """Half of the messages went, but the short old ones, so nearly all of the text stayed and the next request dropped again."""
    from core.prompt_builder import PromptBuilder
    builder = PromptBuilder(None, None, None)
    history = [{'role': role, 'content': f'以前 {i}'} for i in range(10) for role in ('user', 'assistant')]
    sent = []
    for i in range(16):
        sent.append(builder._window(list(history)))
        history += work(i, 500)
    moved = [later[:len(earlier)] != earlier for earlier, later in zip(sent, sent[1:])]
    assert sum(moved) <= 6 and not any(a and b for a, b in zip(moved, moved[1:]))


def test_the_last_turn_always_stays():
    from core.prompt_builder import PromptBuilder
    last = work(1, 4000)
    assert PromptBuilder(None, None, None)._window(work(0, 4000) + last) == last
