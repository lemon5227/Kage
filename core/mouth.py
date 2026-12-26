import asyncio
import edge_tts
import pygame
import os
import re
import subprocess
import tempfile
import threading
import time
import unicodedata


# Small tempo changes only. Shifting the pitch of a neural voice is what makes it sound synthetic.
CHIME = "/System/Library/Sounds/Tink.aiff"
BASE_RATE = "-4%"          # the pace the user chose by ear (2026-12-23)
EDGE_WAIT_S = 8            # for one sentence, normally a second or two; then the Mac's own voice speaks
RETRY_ONLINE_S = 60
EMOTION_RATE = {"happy": "+0%", "sad": "-10%", "angry": "+0%"}

_URL = re.compile(r'https?://(?:www\.)?([^/\s，。）)]+)[^\s，。）)]*')
_PATH = re.compile(r'(?<![\w.:/])(?:~|/)?(?:[^\s/`“”"\'，。？！、；：（）()]+)?/(?:[^\s/`“”"\'，。？！、；：（）()]+/)+([^\s/`“”"\'，。？！、；：（）()]*)')
_MARKDOWN = re.compile(r'\*\*|__|`+|^#+\s*|\s#{1,6}\s', re.M)
_BULLET = re.compile(r'\s+[-*•]\s+')
_LINK = re.compile(r'\[([^\]]+)\]\([^)]*\)')


def _last_part(match: re.Match) -> str:
    whole = match.group(0)
    if re.fullmatch(r'[\d/]+', whole):        # a date such as 2026/12/23
        return whole
    return match.group(1) or whole.rstrip('/').rsplit('/', 1)[-1]


def speakable(text: str) -> str:
    """The text as a person would read it aloud: pauses and numbers kept, markup, emoji and long paths not."""
    text = _LINK.sub(r'\1', str(text or ''))
    text = _URL.sub(r'\1', text)
    text = _PATH.sub(_last_part, text)
    text = _BULLET.sub('，', _MARKDOWN.sub('', text))
    text = text.replace('°C', '摄氏度').replace('℃', '摄氏度').replace('°', '度')
    text = ''.join(c for c in text if unicodedata.category(c) not in ('So', 'Sk', 'Cs', 'Co', 'Cn', 'Mn', 'Cf'))
    text = re.sub(r'\.{3,}|。{2,}', '…', text)
    text = re.sub(r'([^\w\s])\1{2,}', r'\1', text)      # "！！！！" -> "！"; never digits: 1000 is not 10
    text = re.sub(r'([：；，。！？])，', r'\1', text)
    return ' '.join(text.split())


class KageMouth:
    def __init__(self,voice="zh-CN-XiaoxiaoNeural"):
        # voice selection
        # zh-CN-XiaoyiNeural (可爱少女，适合机娘)
        # zh-CN-YunxiNeural (活泼少年)
        # zh-CN-XiaoxiaoNeural (温柔女性)
        self.voice = voice
        self.temp_audio_file = "temp_kage_speech.mp3"
        self._active_temp_files: set[str] = set()
        self._stop_event = threading.Event()
        self._offline_until = 0.0

        # init speaker
        pygame.mixer.init()
    
    async def generate_speech_file(self, text, emotion="neutral"):
        """Generates audio file and returns the path. Does NOT play it. Without the internet the Mac's own voice is used:
        a plainer voice is better than an answer nobody hears."""
        if not speakable(text):
            return None
        if time.monotonic() >= self._offline_until:
            path = await self._online(text, emotion)
            if path:
                return path
            self._offline_until = time.monotonic() + RETRY_ONLINE_S
        return await asyncio.to_thread(self._own_voice, text)

    def _own_voice(self, text) -> str | None:
        with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tmp:
            path = tmp.name
        self._active_temp_files.add(path)
        try:                                            # the text on stdin: it may begin with a dash
            subprocess.run(["say", "-v", "Tingting", "-o", path, "--file-format=WAVE", "--data-format=LEI16@22050", "-f", "-"],
                           input=speakable(text), text=True, check=True, capture_output=True, timeout=20)
            return path
        except (OSError, subprocess.SubprocessError) as e:
            self.discard(path)
            print(f"The Mac's own voice failed too: {e}")
            return None

    async def _online(self, text, emotion) -> str | None:
        temp_path = None
        try:
            communicate = edge_tts.Communicate(speakable(text), self.voice, rate=EMOTION_RATE.get(emotion, BASE_RATE))
            with tempfile.NamedTemporaryFile(suffix=".mp3", delete=False) as tmp:
                temp_path = tmp.name
            self._active_temp_files.add(temp_path)
            self.temp_audio_file = temp_path
            await asyncio.wait_for(communicate.save(temp_path), EDGE_WAIT_S)
            return temp_path
        except BaseException as e:                       # also a cancelled one: its file must not stay behind
            if temp_path:
                self.discard(temp_path)
            if not isinstance(e, Exception):
                raise
            print(f"The online voice failed, using the Mac's own: {type(e).__name__} {e}")
            return None

    def play_audio_file(self, file_path, stopped=lambda: False):
        """Play a generated file to its end, or until stop_playback() or `stopped` says so. The file is deleted."""
        if not file_path or not os.path.exists(file_path):
            return False
        self._stop_event.clear()
        try:
            pygame.mixer.music.load(file_path)
            pygame.mixer.music.play()
            while pygame.mixer.music.get_busy():
                if stopped() or self._stop_event.wait(0.03):
                    pygame.mixer.music.stop()
                    return False
            return True
        except pygame.error as e:
            print(f"Error playing audio: {e}")
            return False
        finally:
            try:
                pygame.mixer.music.unload()
            except pygame.error:
                pass
            self.discard(file_path)

    def discard(self, file_path):
        """Delete a sentence that was played or will not be."""
        self._active_temp_files.discard(file_path)
        try:
            os.remove(file_path)
        except OSError:
            pass

    @staticmethod
    def chime():
        """"I heard you", right away and without the network."""
        if os.path.exists(CHIME):
            subprocess.Popen(['afplay', '-v', '0.4', CHIME], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def cleanup_temp_files(self):
        """Clean up all active temporary audio files."""
        for p in list(self._active_temp_files):
            try:
                if os.path.exists(p):
                    os.remove(p)
            except OSError:
                pass
        self._active_temp_files.clear()

    def stop_playback(self):
        self._stop_event.set()
        try:
            if pygame.mixer.music.get_busy():
                pygame.mixer.music.stop()
                return True
        except Exception:
            pass
        return False
