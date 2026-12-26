"""What the user types, waiting to be answered. ``arrived`` wakes whoever is waiting for something else meanwhile."""
import asyncio


class TypedText(asyncio.Queue):
    def __init__(self):
        super().__init__()
        self.arrived = asyncio.Event()

    def _put(self, item):
        super()._put(item)
        self.arrived.set()

    def _get(self):
        item = super()._get()
        if not self._queue:
            self.arrived.clear()
        return item
