"""Saying an answer: sentence by sentence, the first one heard while the rest is still being written or synthesized.

``mouth_speak`` says a finished text. ``Speech`` also takes the text in pieces, as the model writes it. A higher
``server._speech_revision`` (a new request, "Hey Kage", another speech) ends the current one within a few hundredths of a
second, and nothing of it is played afterwards.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import random
import re

from core.response_sanitizer import sanitize_for_speech_text

logger = logging.getLogger(__name__)
SHORTEST, LONGEST, AHEAD = 8, 60, 2
# A sentence ends at a stop that is followed by something else. A dot counts only before a space, and not after a single
# letter ("U.S. "), so numbers and addresses stay whole.
STOP = re.compile(r'(?:[。！？；…\n]+|[!?]+(?=\s|$|[\u4e00-\u9fff”’」』）)])|(?<!\b[A-Z])\.(?=\s))[”’」』）)"\']*')
PAUSE = re.compile(r'[，,、：:]\s*')


def _next(text: str, final: bool) -> int:
    """Length of the first piece that can be said now; 0 when more text is needed."""
    for stop in STOP.finditer(text):
        end = stop.end()
        if end == len(text) and not final:                   # a closing quote may still follow
            break
        if end > LONGEST:
            break
        if len(text[:end].strip()) >= SHORTEST:
            return end
    if len(text) > LONGEST:
        pauses = [p.end() for p in PAUSE.finditer(text[:LONGEST]) if p.end() >= SHORTEST]
        return pauses[-1] if pauses else LONGEST
    return len(text) if final else 0


def sentences(text: str) -> list[str]:
    parts = []
    while text.strip():
        end = _next(text, final=True)
        parts.append(text[:end].strip())
        text = text[end:]
    return parts


class Speech:
    def __init__(self, server, emotion: str = 'neutral'):
        self.server, self.emotion = server, emotion
        self.heard_text, self._rest = '', ''                 # everything fed so far; what is not cut into sentences yet
        self._loop = asyncio.get_running_loop()
        self._texts: asyncio.Queue = asyncio.Queue()
        self._audio: asyncio.Queue = asyncio.Queue(maxsize=AHEAD)
        self._work: list[asyncio.Task] = []
        self._revision = None

    @property
    def stopped(self) -> bool:
        return self._revision is not None and self._revision != self.server._speech_revision

    def feed(self, piece: str) -> None:
        """More of the answer. May be called from the thread the model runs in."""
        self._loop.call_soon_threadsafe(self._add, piece)

    def _add(self, piece: str) -> None:
        if not piece or self.stopped:
            return
        if self._revision is None:
            self.server._speech_revision += 1
            self._revision = self.server._speech_revision
            self.server.talking = True
            self._work = [asyncio.create_task(self._synthesize()), asyncio.create_task(self._play())]
        self.heard_text += piece
        self._rest += piece
        while end := _next(self._rest, final=False):
            self._texts.put_nowait(self._rest[:end])
            self._rest = self._rest[end:]

    async def finish(self, text: str) -> bool:
        """The whole answer is known: say what is left of it. False when she was interrupted."""
        await asyncio.sleep(0)                               # pieces handed over from the model's thread
        text = sanitize_for_speech_text(text)
        if not text:
            return True
        if self.stopped:                                     # interrupted: it can still be read
            await self.server.send_message('speech', {'text': text, 'emotion': self.emotion})
            await self._end()
            return False
        if self._revision is not None and not _same_start(self.heard_text, text):
            self.server._speech_revision += 1                # the answer became another one: say that instead
            await self._end()
            return await Speech(self.server, self.emotion).finish(text)
        await self.server.send_message('speech', {'text': text, 'emotion': self.emotion})
        if self._revision is None:
            self._add(text)
        elif len(_plain(text)) > len(_plain(self.heard_text)):
            logger.info('the answer ends with words that were not streamed')
        if self._rest.strip():
            for part in sentences(self._rest):
                self._texts.put_nowait(part)
        self._texts.put_nowait(None)
        await self._end()
        if self.stopped:
            return False
        if self.server.ears is not None:
            await asyncio.to_thread(self.server.ears.forget)          # her own voice
        await self.server.send_state('IDLE')
        return True

    async def _end(self) -> None:
        for result in await asyncio.gather(*self._work, return_exceptions=True):
            if isinstance(result, Exception):
                logger.error('speech failed', exc_info=result)
        if self._revision in (None, self.server._speech_revision):
            self.server.talking = False

    async def _next_audio(self) -> str | None:
        """The next sentence to play; None at the end or as soon as she is interrupted."""
        while not self.stopped:
            with contextlib.suppress(asyncio.TimeoutError):
                return await asyncio.wait_for(self._audio.get(), 0.1)
        return None

    async def _synthesize(self) -> None:
        while (text := await self._texts.get()) is not None:
            path = await self.server.mouth.generate_speech_file(text.strip(), self.emotion)
            if path is None:
                logger.warning('one sentence could not be synthesized (%d characters)', len(text))
                continue
            try:
                await self._audio.put(path)
            except asyncio.CancelledError:
                self.server.mouth.discard(path)
                raise
        await self._audio.put(None)

    async def _play(self) -> None:
        server, listening = self.server, None
        try:
            while (path := await self._next_audio()) is not None:
                if listening is None:
                    listening = await self._begin()
                await asyncio.to_thread(server.mouth.play_audio_file, path, lambda: self.stopped)
        finally:
            self._work[0].cancel()                                  # after an interruption it may still be at work
            await asyncio.gather(self._work[0], return_exceptions=True)
            while not self._audio.empty():
                if path := self._audio.get_nowait():
                    server.mouth.discard(path)
            if listening:
                listening.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await listening

    async def _begin(self):
        """The first sound is ready: face, movement and mouth start with it."""
        server, animation = self.server, self.server.avatar_animation
        animation.update_motion_cooldown(self.heard_text)
        await _send_random_motion(server, self.emotion)
        await server.send_message('expression', {'name': animation.select_expression(self.emotion),
                                                 'duration': animation.calculate_expression_duration(self.heard_text)})
        await server.send_state('SPEAKING')
        if server.audio_orchestrator.should_enable_voice_barge_in(text_only_mode=False, ears=server.ears):
            return asyncio.create_task(server._monitor_voice_barge_in(self._revision))
        return False


def _plain(text: str) -> str:
    return ''.join(text.split())


def _same_start(said: str, whole: str) -> bool:
    return _plain(whole).startswith(_plain(said))


async def mouth_speak(server, text: str, emotion: str = 'neutral') -> bool:
    """Say a finished text. False when she was interrupted."""
    text = sanitize_for_speech_text(text)
    if not text:
        return True
    if server._text_only_mode or server.mouth is None:
        server._speech_revision += 1
        await server.send_message('speech', {'text': text, 'emotion': emotion})
        await server.send_state('IDLE')
        return True
    return await Speech(server, emotion).finish(text)


async def _send_random_motion(server, emotion: str | None = None) -> None:
    emotion_key = emotion or ''
    index = server.avatar_animation.select_motion(emotion_key)
    if index is None:
        return
    weights = server.avatar_animation.expression.emotion_weights.get(emotion_key, server.avatar_animation.motion.weights)
    group = random.choices(list(weights), weights=list(weights.values()), k=1)[0]
    await server.send_message('motion', {'group': group, 'index': index})
