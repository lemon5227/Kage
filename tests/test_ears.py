import numpy as np
import pytest

from core import people
from core.ears import KageEars, Loudness, Microphone, QuietMicrophone, after_name, as_hints, open_microphone, tidy


@pytest.fixture(autouse=True)
def no_names(monkeypatch):
    monkeypatch.setattr(people, '_names', [])


VOICE, QUIET = np.full(1600, 0.012, np.float32), np.zeros(1600, np.float32) + 0.0002      # rms 390 and 7


class Recognizer:
    """Each audio chunk 'says' what the script has for it; the last words only come out when the stream is finished."""

    def create_stream(self):
        return Stream()

    def is_ready(self, stream):
        return False

    def is_endpoint(self, stream):
        return False

    def get_result(self, stream):
        return ''.join(stream.words if stream.done else stream.words[:-1])


class Stream:
    def __init__(self):
        self.words, self.done = [], False

    def accept_waveform(self, rate, audio):
        if isinstance(audio, Said):
            self.words.append(audio.words)

    def input_finished(self):
        self.done = True


class Said(np.ndarray):
    pass


def said(words):
    chunk = VOICE.copy().view(Said)
    chunk.words = words
    return chunk


class Mic:
    def __init__(self, *chunks):
        self.chunks = list(chunks)
        self.cleared = 0

    def read(self):
        return self.chunks.pop(0) if self.chunks else QUIET

    def clear(self):
        self.chunks.clear()

    def refresh(self):
        pass


PAUSE = [QUIET] * 8


def ears(*chunks):
    return KageEars(Recognizer(), Mic(*[QUIET] * 20, *chunks))


def test_name_and_request_in_one_breath():
    e = ears(said('Hey Kage，'), said(' 今天天气'), said('如何？'), *PAUSE)
    assert e.wait_for_wakeword()
    assert e.listen() == '今天天气如何？'


def test_the_name_first_and_the_request_after_a_pause():
    e = ears(said('Hey'), said(' K'), *PAUSE, *PAUSE, said('打开'), said('微信'), *PAUSE)
    assert e.wait_for_wakeword()                  # "Hey K" is only believed once the sentence has ended
    assert e.listen() == '打开微信'


def test_talk_that_is_not_for_kage_is_ignored():
    assert not ears(said('今天天气'), said('如何？'), *PAUSE).wait_for_wakeword(0.05)


def test_listening_gives_up_when_nobody_speaks_and_stops_for_typed_text():
    assert ears().listen(timeout_sec=0.02) == ''
    assert ears(said('打开'), said('微信'), *PAUSE).listen(stop=lambda: True) == ''


def test_the_words_so_far_are_shown_without_the_name():
    shown = []
    e = ears(said('Hey Kage，'), said('打开'), said('微信'), *PAUSE)
    e.on_partial = shown.append
    e.listen()
    assert shown == ['打开']


def test_her_own_voice_is_dropped():
    e = ears(said('今天'), said('多云'), *PAUSE)
    e.forget(echo_s=0)
    assert e.listen(timeout_sec=0.02) == ''


def test_while_she_speaks_only_a_greeting_with_her_name_counts():
    assert not ears(said('Kage 在这'), said('。'), *PAUSE).wait_for_wakeword(0.05, while_speaking=True)
    assert ears(said('气温六度 Hey Kage'), said('停')).wait_for_wakeword(0.05, while_speaking=True)


# What the real recognizer wrote for synthetic voices (2026-12-23).
@pytest.mark.parametrize('heard, request_', [
    ('Hey Kage', ''), ('Hey K', ''), ('嘿咔咔', ''), ('嘿， K 哥', ''), ('Hey Kage Kage， 打开微信', '打开微信'),
    ('嘿， 凯奇， 今天天气如何？', '今天天气如何？'), ('你好， Kage， 帮我放首歌', '帮我放首歌'), ('Kage， 现在几点了？', '现在几点了？')])
def test_ways_to_call_her(heard, request_):
    assert after_name(heard) == request_


@pytest.mark.parametrize('heard', [
    '可以看看今天的新闻吗？', '黑咖啡还是拿铁', '你好， 请问几点关门？', '他跟我说， K 哥去不去？', '嘿， 哥哥你回来了', "Hey guys, what's up?",
    '喂， 听得到吗？', '你好可爱啊', 'The page is loading.', '看看外面下雨了没有', '嘿， 你在干嘛呢？', '把这一页打印出来', '你好卡片怎么用'])
def test_ordinary_talk_does_not_call_her(heard):
    assert after_name(heard) is None


def test_a_quiet_speaker_still_counts_as_loud():
    loud = Loudness()
    assert not any(loud(QUIET) for _ in range(20))
    assert loud(VOICE) == 2                            # rms 390: the fixed level used before was 1200


def test_tidy():
    assert tidy('你好， 请问 Google Chrome 在哪？') == '你好，请问 Google Chrome 在哪？'


def test_it_is_known_whether_her_name_was_said():
    e = ears(said('Hey Kage'), said('打开微信'), *PAUSE, said('对呀'), *PAUSE)
    assert (e.listen(), e.called) == ('打开微信', True)
    assert (e.listen(), e.called) == ('对呀', False)
    e = ears(said('Hey Kage'), *PAUSE, said('对呀'), *PAUSE)               # the name, a pause, then the request
    assert (e.listen(), e.called) == ('对呀', True)


def test_known_names_are_given_to_the_recognizer():
    known = frozenset('路普方王')
    assert as_hints(['路普方', '王龘', 'Wenbo yan', 'a/b'], known) == '路 普 方/Wenbo yan'
    assert as_hints([], known) == ''


def test_names_are_remembered_newest_first(monkeypatch, tmp_path):
    monkeypatch.setattr(people, 'FILE', tmp_path / 'data/people.json')
    monkeypatch.setattr(people, '_names', None)
    for name in ('张三', '路普方', '张三'):
        people.remember(name)
    monkeypatch.setattr(people, '_names', None)
    assert people.names() == ['张三', '路普方']


def soft(words):
    chunk = (VOICE * 0.25).view(Said)
    chunk.words = words
    return chunk


def test_she_is_called_while_a_video_goes_on():
    video = [soft('解说') if i % 3 else QUIET for i in range(60)]
    e = ears(*video, said('Hey'), said(' K，'), said('现在'), said('几点了'), said('？'), *video)
    assert e.wait_for_wakeword() and e.listen().startswith('现在几点了？')
    assert len(e._mic.chunks) > 40                      # not when the video ends


def test_talk_without_a_pause_and_without_her_name_is_dropped():
    e = ears(*[said('解说') if i % 3 else QUIET for i in range(200)])
    assert e.listen() == '' and len(e._mic.chunks) > 5


def helper(tmp_path, script):
    program = tmp_path / 'kage-mic'
    program.write_text('#!/bin/sh\n' + script)
    program.chmod(0o755)
    return str(program)


def test_the_echo_free_microphone_is_used_when_the_app_brings_it(monkeypatch, tmp_path):
    monkeypatch.setenv('KAGE_MIC', helper(tmp_path, 'head -c 6400 /dev/zero; sleep 5'))
    mic = open_microphone()
    assert isinstance(mic, QuietMicrophone) and len(mic.read()) == len(mic.read()) == 1600
    mic.close()
    monkeypatch.setenv('KAGE_MIC', '/nowhere')
    assert type(open_microphone()) is Microphone


def test_it_starts_again_after_the_microphone_changed(tmp_path):
    mic = QuietMicrophone(helper(tmp_path, 'head -c 3200 /dev/zero'))
    assert len(mic.read()) == 1600 and mic.read() is None and len(mic.read()) == 1600
    mic.close()


def test_a_helper_that_cannot_work_is_reported(tmp_path):
    with pytest.raises(OSError):
        QuietMicrophone(helper(tmp_path, 'exit 1')).read()


def test_the_microphone_level_follows_the_sound():
    levels = []
    e = ears(np.zeros(1600, np.float32), said('打开'), np.zeros(1600, np.float32))
    e.on_level = levels.append
    e.wait_for_wakeword(0.02)
    assert levels[0] == 0 and max(levels) >= 2 and all(0 <= level <= 4 for level in levels)
