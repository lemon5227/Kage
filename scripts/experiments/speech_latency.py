"""Time until her first sound for talked answers: whole answer first (old) against the streamed one. Plays nothing."""
import asyncio
import statistics
import sys
import time
from types import SimpleNamespace

sys.path.insert(0, '.')
from core.avatar_animation import AvatarAnimation
from core.model_provider import OpenAICompatibleProvider
from core.mouth import KageMouth
from core.skills.chat import messages
from core.speech_engine import Speech

ASKED = ('讲一句关于冬天的话', 'Python 的列表和元组有什么区别', '为什么天是蓝的', '用三句话介绍一下布达佩斯')


async def once(text: str, streamed: bool) -> tuple[float, int]:
    first = []

    async def quiet(*_a, **_k):
        return None
    mouth = KageMouth.__new__(KageMouth)
    mouth.voice, mouth._active_temp_files = 'zh-CN-XiaoxiaoNeural', set()

    def play(path, stopped):
        first.append(time.monotonic())
        mouth.discard(path)
    mouth.play_audio_file = play
    server = SimpleNamespace(_speech_revision=0, _text_only_mode=False, mouth=mouth, ears=None, send_message=quiet, send_state=quiet,
                             avatar_animation=AvatarAnimation(),
                             audio_orchestrator=SimpleNamespace(should_enable_voice_barge_in=lambda **k: False))
    model = OpenAICompatibleProvider('local', 'local-model', 'http://127.0.0.1:18080/v1')
    speech, started = Speech(server), time.monotonic()
    extra = {'on_text': speech.feed} if streamed else {}
    answer = await asyncio.to_thread(model.generate, messages=messages(text, []), max_tokens=400, temperature=0, **extra)
    if streamed:
        await speech.finish(answer.text)
    else:                                                     # the old way: one file for the whole answer
        path = await mouth.generate_speech_file(answer.text)
        play(path, None)
    return first[0] - started, len(answer.text)


async def main():
    await once(ASKED[0], True)                                # warm the prompt
    rows = {True: [], False: []}
    for text in ASKED:
        for streamed in (False, True):
            seconds, length = await once(text, streamed)
            rows[streamed].append(seconds)
            print(f"{'streamed' if streamed else 'whole   '} {seconds:5.2f}s  {length:3d} chars  {text}")
    print('median whole', round(statistics.median(rows[False]), 2), 'streamed', round(statistics.median(rows[True]), 2))


asyncio.run(main())
