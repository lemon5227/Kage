"""The parts one request needs, built once. The server owns one; the scorer builds one per case."""
from __future__ import annotations

import asyncio
import logging
import time

from core import intent as intents
from core.agentic_loop import AgenticLoop
from core.prompt_builder import PromptBuilder
from core.tool_executor import ToolExecutor
from core.tool_registry import register_everyday_tools

logger = logging.getLogger(__name__)


class Cache:
    """Values with the time they were stored; the reader says how old is too old."""

    def __init__(self):
        self._items: dict[str, tuple[float, object]] = {}

    def get(self, key: str, ttl: float):
        stored = self._items.get(key)
        return stored[1] if stored and time.monotonic() - stored[0] < ttl else None

    def set(self, key: str, value) -> None:
        if len(self._items) > 500:
            self._items.clear()
        self._items[key] = (time.monotonic(), value)

LOOP_HISTORY = 60            # more than is sent: core.prompt_builder keeps the start in place while the talk grows


class Assistant:
    can_run_in_background = False
    topic = None                 # the last weather or calendar question, for "那后天呢" (core.turn)
    desktop = None               # core.computer_use.desktop_service: the last desktop task can be corrected
    doc_scope = True             # document edits only on files the request names

    def __init__(self, *, model, registry, memory, identity, session, profile=None, activity_log=None, trajectories=None,
                 experience=None, executor=None, private_model=None, direct=None, memory_cfg: dict | None = None):
        self.model, self.memory, self.session, self.activity_log = model, memory, session, activity_log
        self.private_model = private_model or model          # local in every mode: mail and WeChat content
        self.direct = direct                                # core.direct_steps
        self.trajectories, self.experience, self.cache = trajectories, experience, Cache()
        register_everyday_tools(registry)
        self.tools = executor or ToolExecutor(registry)
        self.loop = AgenticLoop(model, self.tools, PromptBuilder(identity, memory, registry, profile, memory_cfg), session)
        self.loop.history = lambda: self.session.get_history(private=self.stays_here, tools=True, limit=LOOP_HISTORY)

    @property
    def stays_here(self) -> bool:
        """Whether the model that answers is this computer's own."""
        mine, private = self.model, self.private_model
        return mine is private or type(mine) is type(private) and getattr(mine, 'base_url', 0) == getattr(private, 'base_url', 1)

    def history(self) -> list[dict]:
        """The conversation as the answering model may read it: a cloud model never gets mail or WeChat turns."""
        return self.session.get_history(private=self.stays_here)

    def saw_private(self) -> bool:
        return self.stays_here and self.session.has_private()

    async def classify(self, text: str) -> intents.Intent:
        return await intents.classify(text, self.private_model)

    def local_city(self) -> str:
        from core.weather_service import local_city, resolve_coords
        city = local_city(self.cache)
        place = resolve_coords(city, self.cache) if city else None
        return place[2] if place else city                  # "布达佩斯", not "Budapest"

    async def earlier_experience(self, text: str) -> str:
        """How a similar task was done before, if the user or a teacher approved that run."""
        if self.experience is None:
            return ''
        try:
            from core.evolution.real_memory import render
            hit, score = await asyncio.to_thread(self.experience.retrieve, text)
        except Exception:
            logger.warning('experience lookup failed', exc_info=True)
            return ''
        if hit is None:
            return ''
        if self.trajectories is not None:
            self.trajectories.annotate(experience_from=hit['id'], experience_similarity=score)
        return render(hit)


def evaluation_app(case: dict, home, meter, cache: dict, install_stand_ins):
    """scripts/assistant_eval.py: the whole path of a request, with the cloud left out."""
    from core.identity_store import IdentityStore
    from core.memory import MemorySystem
    from core.session_state import SessionState
    from core.tool_registry import create_default_registry
    from core.turn import Turn, handle_turn
    memory = MemorySystem()
    for line in case.get('memories', []):
        memory.add_memory(content=line, importance=3, type='fact')
    registry = create_default_registry(memory_system=memory)
    install_stand_ins(registry, case, home)
    identity = IdentityStore()
    identity.ensure_files_exist()
    app = Assistant(model=meter, registry=registry, memory=memory, identity=identity, session=SessionState())

    async def classify(text: str) -> intents.Intent:
        return intents.settle(text, intents.local(text, meter) or intents.rules(text))
    app.classify = classify

    async def turn(text: str):
        reply = await handle_turn(Turn(text), app)
        return reply.text, reply.tools
    return turn
