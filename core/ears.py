"""Listening: one microphone stream that stays open, one small streaming recognizer for both the name and the request.

The same recognizer hears "Hey Kage" and what follows, so "Hey Kage, 今天天气怎么样" works in one breath. Speech heard while
Kage is asleep is only checked for the name: it is not logged, stored or sent anywhere.
"""
from __future__ import annotations

from collections import deque
import logging
import math
import os
from pathlib import Path
import queue
import re
import subprocess
import threading
import time

import numpy as np

from core import people

logger = logging.getLogger(__name__)
RATE, CHUNK = 16000, 1600                   # 100 ms
MODEL = 'sherpa-onnx-x-asr-480ms-streaming-zipformer-transducer-zh-en-punct-int8-2026-06-05'
SPEECH_FOLDER = Path.home() / '.kage/speech'
END_SILENCE_S = 0.7                         # a pause this long ends the sentence
STEADY_NOISE_END_S = 0.8                    # with music or a fan on it never gets quiet: end when no new words come
NEARER = 0.35                               # softer than this share of the speaker's voice: somebody else, a video
LONGEST_S, LONGEST_UNCALLED_S = 25, 12      # talk without any pause: from her name on, and for a sentence without it
REOPEN_S = 60                               # follows a change of microphone (AirPods) while nobody is speaking
REQUEST_WAIT_S = 8                          # how long Kage waits for the next sentence before going back to sleep

_GREETING = r'(?:hey|hei|hi|hello|okay|ok|嘿|嗨|黑|喂|诶|欸|哎|你好)[\s,，.。!！]*'
_NAME = r'(?:kage|cage|凯奇)(?![a-z])'
# How the recognizer writes the name when it is said another way; only believed right after a greeting.
_NAME_LIKE = (r'(?:kage|cage|kag[a-z]*|kaka|ka|k\s?哥|kate|key|page|k|凯奇|卡[哥给嘎盖卡]|咔咔)(?![a-z])'
              r'|卡(?=[\s,，.。!！?？]|$)')
_CALL = re.compile(rf'(?:{_GREETING}(?:{_NAME_LIKE})|^\s*{_NAME})(?:[\s,，]*{_NAME})*[\s,，.。!！?？、]*', re.I)
_CLEAR_CALL = re.compile(rf'(?:{_GREETING}|^\s*){_NAME}', re.I)
_CLEAR_GREETED_CALL = re.compile(rf'{_GREETING}{_NAME}', re.I)
_CJK_SPACE = re.compile(r'(?<=[\u3000-\u303f\u4e00-\u9fff\uff00-\uffef])\s+(?=[\u3000-\u303f\u4e00-\u9fff\uff00-\uffef])'
                        r'|(?<=[\u3000-\u303f\uff00-\uffef])\s+')


def after_name(text: str) -> str | None:
    """What was said after calling Kage ('' for only the name), or None when Kage was not called."""
    calls = list(_CALL.finditer(text))
    return text[calls[-1].end():].strip() if calls else None


def tidy(text: str) -> str:
    return _CJK_SPACE.sub('', text).strip()


class Loudness:
    """How each 100 ms chunk compares with this room, on this microphone. A fixed level misses quiet speakers.

    2: loud enough to be somebody speaking here, 1: something, 0: nothing.
    """

    def __init__(self):
        self._recent = deque(maxlen=100)        # 10 s

    def __call__(self, chunk: np.ndarray) -> int:
        self.level = level = math.sqrt(float(np.mean(np.square(chunk)))) * 32768
        self._recent.append(level)
        room = sorted(self._recent)[len(self._recent) // 10]
        return 2 if level > max(80, min(3 * room, 600)) else int(level > max(30, min(1.5 * room, 300)))


class Microphone:
    def __init__(self):
        self._chunks: queue.Queue = queue.Queue()
        self._audio = self._stream = None
        self._opened = 0.0
        self._silent = 0

    def read(self) -> np.ndarray | None:
        """The next 100 ms, or None when the microphone gave nothing."""
        if self._stream is None:
            self._open()
        try:
            data = self._chunks.get(timeout=1)
        except queue.Empty:                     # unplugged, or the Mac slept
            self.close()
            return None
        self._silent = 0 if any(data) else self._silent + 1
        if self._silent == 50:
            logger.warning('麦克风只有静音：到“系统设置 > 隐私与安全性 > 麦克风”里允许 Kage')
        return np.frombuffer(data, np.int16).astype(np.float32) / 32768

    def _open(self) -> None:
        import pyaudio
        self._audio = pyaudio.PyAudio()         # a new one sees the current default microphone
        self.clear()

        def store(data, *_):
            self._chunks.put(data)
            return None, pyaudio.paContinue
        try:
            self._stream = self._audio.open(format=pyaudio.paInt16, channels=1, rate=RATE, input=True,
                                            frames_per_buffer=CHUNK, stream_callback=store)
        except OSError:
            self.close()
            time.sleep(1)
            raise
        self._opened = time.monotonic()

    def refresh(self) -> None:
        if self._stream is not None and time.monotonic() - self._opened > REOPEN_S:
            self.close()

    def clear(self) -> None:
        while not self._chunks.empty():
            self._chunks.get_nowait()

    def close(self) -> None:
        stream, audio, self._stream, self._audio = self._stream, self._audio, None, None
        if stream is not None:
            stream.close()
        if audio is not None:
            audio.terminate()


def load_recognizer(folder: Path):
    import sentencepiece
    import sherpa_onnx
    pieces = sentencepiece.SentencePieceProcessor(model_file=str(folder / 'bpe.model'))
    vocab, names = folder / 'bpe.vocab', folder / 'names.txt'
    vocab.write_text(''.join(f'{pieces.id_to_piece(i)}\t{pieces.get_score(i)}\n' for i in range(pieces.get_piece_size())))
    names.write_text('Kage\nHey Kage\n')
    return sherpa_onnx.OnlineRecognizer.from_transducer(
        tokens=str(folder / 'tokens.txt'), encoder=str(folder / 'encoder.int8.onnx'),
        decoder=str(folder / 'decoder.onnx'), joiner=str(folder / 'joiner.int8.onnx'), num_threads=1,
        decoding_method='modified_beam_search', hotwords_file=str(names), hotwords_score=2.0,
        modeling_unit='bpe', bpe_vocab=str(vocab), enable_endpoint_detection=True,
        rule1_min_trailing_silence=10, rule2_min_trailing_silence=STEADY_NOISE_END_S, rule3_min_utterance_length=60)


class QuietMicrophone(Microphone):
    """The same, without what this Mac plays itself: a video, music, her own voice (kage-mic.swift next to the app)."""

    def __init__(self, program: str):
        super().__init__()
        self._program, self._helper = program, None

    def read(self) -> np.ndarray | None:
        if self._helper is None:
            self._open()
        try:
            data = self._chunks.get(timeout=1)
        except queue.Empty:
            if self._heard or self._helper.poll() is not None:      # else the system is still asking for permission
                self.close()
            return None
        if data is None:                        # it ended: another microphone, or it cannot work here
            worked = self._heard
            self.close()
            if not worked:
                raise OSError('麦克风没有声音：到“系统设置 > 隐私与安全性 > 麦克风”里允许 Kage')
            return None
        self._heard = True
        return np.frombuffer(data, np.int16).astype(np.float32) / 32768

    def _open(self) -> None:
        self.clear()
        self._heard = False
        self._chunks = chunks = queue.Queue()
        self._helper = helper = subprocess.Popen([self._program], stdout=subprocess.PIPE)

        def store():
            while len(data := helper.stdout.read(CHUNK * 2)) == CHUNK * 2:
                chunks.put(data)
            chunks.put(None)
        threading.Thread(target=store, daemon=True).start()

    def refresh(self) -> None:
        """It notices a new microphone itself."""

    def close(self) -> None:
        helper, self._helper = self._helper, None
        if helper is not None:
            helper.kill()
            helper.wait()


def open_microphone() -> Microphone:
    program = os.environ.get('KAGE_MIC', '')
    return QuietMicrophone(program) if os.access(program, os.X_OK) else Microphone()


def known_characters(folder: Path) -> frozenset[str]:
    try:
        lines = (folder / 'tokens.txt').read_text().splitlines()
    except OSError:
        return frozenset()
    return frozenset(line.split(' ')[0].removeprefix('▁') for line in lines)


def as_hints(names: list[str], known) -> str:
    """Names in the form the recognizer wants: 路普方 -> 路 普 方. One character it does not know would void them all."""
    spaced = [re.sub(r'(?<=[\u4e00-\u9fff])(?=[\u4e00-\u9fff])', ' ', name.strip()) for name in names]
    return '/'.join(name for name in spaced if len(name) > 1 and '/' not in name
                    and all(char in known for char in re.findall(r'[\u4e00-\u9fff]', name)))


class KageEars:
    wakeword_enabled = True
    called = False                              # whether her name came with what listen() returned

    def __init__(self, recognizer=None, microphone=None):
        self._recognizer = recognizer or load_recognizer(SPEECH_FOLDER / MODEL)
        self._mic = microphone or open_microphone()
        self._loud = Loudness()
        self._known = known_characters(SPEECH_FOLDER / MODEL)
        self._lock = threading.Lock()           # speaking and listening overlap for a moment
        self.on_partial = lambda text: None     # the words so far, while Kage is awake
        self.on_level = lambda level: None      # 0 (quiet) to 4 (loud), every 100 ms; -1: only digital silence arrives
        self._levels, self._last = deque([0.0] * 12, maxlen=12), deque(maxlen=4)         # loudness and sound just before now
        self._caller = 0.0                      # how loud the person was who called her: while awake, softer talk is not for her
        self._finished = None                   # a sentence that ended while waiting for the name
        self._new_sentence()

    def _new_sentence(self) -> None:
        hints = as_hints(people.names(), self._known)
        self._stream = self._recognizer.create_stream(hints) if hints else self._recognizer.create_stream()
        self._text, self._spoke, self._quiet = '', False, 0
        self._before = deque(maxlen=5)          # held back while the room is silent, so idling costs nothing
        self._active = False
        self._speaker = 0.0                     # how loud the person speaking this sentence is
        self._after_name: list | None = None    # what was heard since her name, and how much of it was loud
        self._loud_after = 0
        self._length = 0                        # chunks since the sentence began, or since her name in it

    def _decode(self) -> None:
        while self._recognizer.is_ready(self._stream):
            self._recognizer.decode_stream(self._stream)
        self._text = self._recognizer.get_result(self._stream).strip()

    def _hear(self) -> str | None:
        """Take in 100 ms. Returns the sentence when it just ended ('' for a noise without words)."""
        chunk = self._mic.read()
        if chunk is None:
            return None
        level, strength = self._loud(chunk), self._loud.level
        dead = getattr(self._mic, '_silent', 0) >= 50
        self.on_level(-1 if dead else level if level < 2 else 2 + (strength > 300) + (strength > 1000))
        if level == 2 and self._active and NEARER * strength > sorted(self._levels)[-3]:
            self._new_sentence()                # somebody near begins to speak while a video or others go on
            self._before.extend(self._last)
        self._last.append(chunk)
        self._levels.append(strength)
        self._speaker = max(self._speaker, sorted(self._levels)[-4])
        if strength < NEARER * self._speaker:
            level = min(level, 1)
        if strength < NEARER * self._caller:
            level = 0
        self._quiet = 0 if level == 2 else self._quiet + 1
        self._spoke = self._spoke or level == 2
        self._before.append(chunk)
        if level == 0 and not self._active:
            return None
        self._active = True
        while self._before:
            self._stream.accept_waveform(RATE, self._before.popleft())
        if self._after_name is None and after_name(self._text) is not None:
            self._after_name, self._caller = list(self._last)[:-1], self._speaker
        if self._after_name is not None:
            self._after_name.append(chunk)
            self._loud_after += level == 2
        names = len(_CLEAR_CALL.findall(self._text))
        self._decode()
        self._length += bool(self._text)
        if len(_CLEAR_CALL.findall(self._text)) > names:
            self._length = 0
        if self._spoke and self._quiet >= END_SILENCE_S * RATE / CHUNK:
            self._stream.accept_waveform(RATE, np.zeros(int(0.66 * RATE), np.float32))     # push out the last words now
            self._stream.input_finished()
            self._decode()
        elif (not self._recognizer.is_endpoint(self._stream)        # words come late: after only the name, trust the loudness
              or (self._quiet < 4 and after_name(self._text) == '')) and (self._spoke or self._text or self._quiet < 20):
            return None
        sentence = self._text
        if self._loud_after >= 4 and after_name(sentence) == '':        # the recognizer dropped the words after the name
            sentence += '，' + self._again(self._after_name)
        self._new_sentence()
        return sentence

    def _again(self, sound: list) -> str:
        self._stream = self._recognizer.create_stream()
        for chunk in (*sound, np.zeros(int(0.66 * RATE), np.float32)):
            self._stream.accept_waveform(RATE, chunk)
        self._stream.input_finished()
        self._decode()
        return self._text

    def wait_for_wakeword(self, timeout_sec: float = 0.3, while_speaking: bool = False) -> bool:
        """True as soon as Kage is called. Call it again and again: nothing said in between is lost.

        `listen()` then goes on in the same sentence. While Kage speaks she hears herself, so the name alone is not enough.
        """
        clear = _CLEAR_GREETED_CALL if while_speaking else _CLEAR_CALL
        until = time.monotonic() + timeout_sec
        if not while_speaking:
            self._caller = 0.0
        with self._lock:
            while time.monotonic() < until:
                sentence = self._hear()
                if sentence and (clear.search(sentence) if while_speaking else after_name(sentence) is not None):
                    self._finished = sentence
                    return True
                if clear.search(self._text):
                    return True
            if not self._spoke and not self._text:
                self._mic.refresh()
        return False

    def listen(self, timeout_sec: float = REQUEST_WAIT_S, stop=lambda: False) -> str:
        """The next sentence without the name, or '' when nobody began to speak in time or `stop()` said so."""
        until = time.monotonic() + timeout_sec
        shown, self.called = '', False
        with self._lock:
            while not stop():
                sentence = self._finished or self._hear()
                self._finished = None
                if sentence:
                    rest = after_name(sentence)
                    self.called = self.called or rest is not None
                    request = tidy(sentence if rest is None else rest)
                    if request:
                        return request
                    until = time.monotonic() + timeout_sec          # only the name so far
                elif self._text:
                    rest = after_name(self._text)
                    if self._length > (LONGEST_UNCALLED_S if rest is None else LONGEST_S) * RATE / CHUNK:
                        self.called = rest is not None
                        self._new_sentence()
                        return tidy(rest or '')
                    words = tidy(self._text if rest is None else rest)
                    if words and words != shown:
                        shown = words
                        self.on_partial(words)
                elif time.monotonic() > until and not self._spoke:
                    break
        return ''

    def forget(self, echo_s: float = 0.25) -> None:
        """Drop what was heard so far: Kage's own voice."""
        if not self._lock.acquire(timeout=1):
            return                                    # the microphone is still being opened: nothing was heard
        try:
            time.sleep(echo_s)
            self._mic.clear()
            self._finished = None
            self._new_sentence()
        finally:
            self._lock.release()
