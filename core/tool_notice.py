"""Tell the avatar window which tool the foreground turn is running, so its motion shows the real work."""
from __future__ import annotations


class NoticingExecutor:
    """Wraps a ToolExecutor. ``notify(phase, name)`` gets 'start' and 'end' around every call.

    ``quiet`` is the unwrapped executor: background runners use it, so idle practice never moves the avatar.
    """

    def __init__(self, inner, notify):
        self.quiet = inner
        self._notify = notify

    def __getattr__(self, name):
        return getattr(self.quiet, name)

    async def execute(self, name, *args, **kwargs):
        await self._notify('start', str(name))
        try:
            return await self.quiet.execute(name, *args, **kwargs)
        finally:
            await self._notify('end', str(name))
