"""What Kage can do for each kind of request. Every skill: ``async run(turn, app) -> Reply | None`` (None: not mine)."""
from core.skills import chat, desktop, instant, task, video, weather

BY_INTENT = {'weather': weather.run, 'chat': chat.run, **{name: desktop.run for name in desktop.INTENTS}}
__all__ = ['BY_INTENT', 'instant', 'task', 'video']
