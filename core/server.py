# pyright: reportGeneralTypeIssues=false
import asyncio
from collections import deque
from concurrent.futures import ThreadPoolExecutor
import copy
import json
import logging
import time
import threading
import sys
import datetime
import os
import uvicorn
from uuid import uuid4
from typing import Any, Awaitable, Callable, Optional
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from starlette.websockets import WebSocketState
from core.agentic_loop import kept
from core.avatar_animation import AvatarAnimation
from core.audio_orchestrator import AudioOrchestrator
from core.background_lane import BackgroundLane
from core.own_window import ORIGINS, OwnWindowOnly
from core.job_notes import JobNotes, left_over
from core.background_worker import BackgroundWorker
from core.dialog_state_machine import DialogStateMachine
from core.ears import REQUEST_WAIT_S
from core.local_model_runtime import LocalModelRuntime
from core.model_broker import ModelBroker
from core.speech_engine import Speech, mouth_speak as _mouth_speak_engine
from core.trace import log
from core.turn import Reply, Turn, handle_turn
from core.typed_text import TypedText
from core import config as config_store
from core.routes import models as model_routes

logger = logging.getLogger(__name__)



def _env_truthy(name: str) -> bool:
    v = str(os.environ.get(name, "")).strip().lower()
    return v in ("1", "true", "yes", "on")


def _enable_timestamped_stdio() -> None:
    """Prefix each stdout/stderr line with a timestamp.

    This is useful for interactive debugging and performance tracing.
    Enable with `KAGE_LOG_TS=1`.
    """

    class _TSWriter:
        def __init__(self, underlying):
            self._u = underlying
            self._at_line_start = True

        def write(self, s):
            try:
                text = str(s)
            except Exception:
                text = ""
            if not text:
                return 0

            out = []
            for part in text.splitlines(True):
                if self._at_line_start and part not in ("\n", "\r\n"):
                    ts = datetime.datetime.now().strftime("%H:%M:%S.%f")[:-3]
                    out.append(f"[{ts}] ")
                out.append(part)
                self._at_line_start = part.endswith("\n")
            return self._u.write("".join(out))

        def flush(self):
            return self._u.flush()

        def isatty(self):
            try:
                return self._u.isatty()
            except Exception:
                return False

    # Avoid double-wrapping
    if not isinstance(sys.stdout, _TSWriter):
        sys.stdout = _TSWriter(sys.stdout)
    if not isinstance(sys.stderr, _TSWriter):
        sys.stderr = _TSWriter(sys.stderr)


if _env_truthy("KAGE_LOG_TS"):
    _enable_timestamped_stdio()


# Import Kage Core Components
# Assuming this file is core/server.py, we need to adjust paths if necessary
# Ensure we can import from the same directory or parent
current_dir = os.path.dirname(os.path.abspath(__file__))
parent_dir = os.path.dirname(current_dir)
if parent_dir not in sys.path:
    sys.path.append(parent_dir)

from contextlib import asynccontextmanager

# Global Instance (Lazy Load)
kage_server = None
_main_loop: asyncio.AbstractEventLoop | None = None
_runtime_lock = threading.Lock()
_runtime_state: dict[str, Any] = {
    "status": "idle",  # idle|booting|ready|error
    "stage": "idle",
    "started_at": None,
    "error": None,
    "updated_at": time.time(),
}


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Startup: Load Models (ONLY in Main Process)
    global kage_server
    global _main_loop
    _main_loop = asyncio.get_running_loop()
    mode = os.environ.get("KAGE_MODE", "runtime").strip().lower()
    if mode == "control":
        logger.info("Lifespan Startup: control mode (skip heavy init)")
    else:
        if kage_server is None:
            logger.info("Lifespan Startup: initializing KageServer...")
            kage_server = KageServer(config=config_store.load_effective_config())
        # Optionally auto-start the main loop (mic / wakeword) even without a
        # websocket client connected.
        autostart_env = str(os.environ.get("KAGE_AUTOSTART", "")).strip().lower()
        always_listen_env = str(os.environ.get("KAGE_ALWAYS_LISTEN", "")).strip().lower()
        if autostart_env in ("1", "true", "yes", "on") or always_listen_env in ("1", "true", "yes", "on"):
            try:
                kage_server.ensure_main_loop_started()
                logger.info("Main loop autostart enabled")
            except Exception as e:
                logger.warning("Failed to autostart main loop: %s", e, exc_info=True)
    try:
        yield
    finally:
        from core.routes.browser_demonstrations import close_service as close_demonstrations
        await close_demonstrations()
        from core.routes.browser_tasks import close_service
        await close_service()
        if kage_server:
            kage_server.is_running = False
            try:
                await kage_server.background_worker.stop()
            except Exception as exc:
                logger.warning("background_worker.stop() failed during shutdown: %s", exc)
            logger.info("Lifespan Shutdown: stopping KageServer...")

app = FastAPI(lifespan=lifespan)

# Our window may read the answers; nobody else gets in at all (added last = asked first)
app.add_middleware(
    CORSMiddleware,
    allow_origins=list(ORIGINS),
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
app.add_middleware(OwnWindowOnly)

_local_runtime = LocalModelRuntime(
    user_dir=config_store.user_dir(),
    managed_model_getter=model_routes.managed_model,
)


def _get_kage_server():
    """Get the running KageServer instance."""
    return kage_server


# --- Mount Modular API Routers ---
from core.routes.system import router as system_router
from core.routes.models import router as models_router
from core.routes.memory import router as memory_router
from core.routes.browser_tasks import router as browser_tasks_router

app.include_router(system_router)
app.include_router(models_router)
app.include_router(memory_router)
app.include_router(browser_tasks_router)
from core.routes.browser_demonstrations import router as browser_demonstrations_router
app.include_router(browser_demonstrations_router)
from core.routes.trajectories import router as trajectories_router
app.include_router(trajectories_router)
from core.routes.characters import router as characters_router
app.include_router(characters_router)
from core.routes.launch import router as launch_router
app.include_router(launch_router)

class KageServer:
    _stuck_hearing: asyncio.Task | None = None          # a microphone call that does not return (see _hear)
    job_notes = JobNotes()
    _mic_level: int | None = None                       # what the window shows: 0-4, -1 = hears nothing, None = not opened

    def __init__(self, config: dict | None = None):
        logger.info("Initializing Kage Server (Heavy Load)...")

        # Lazy imports to keep Control Plane startup fast
        from core.memory import MemorySystem
        from core.mouth import KageMouth
        from core.ears import KageEars
        from core.tool_registry import create_default_registry

        # New modules
        from core.identity_store import IdentityStore
        from core.session_manager import SessionManager
        from core.tool_executor import ToolExecutor
        from core.heartbeat import Heartbeat
        from core.proactive_sources import ImportantDateSource, make_remember_date_handler
        from core.tool_registry import ToolDefinition

        cfg = config or {}
        voice = cfg.get("voice", {}).get("tts_voice") or "zh-CN-XiaoxiaoNeural"
        self._wakeword_enabled_cfg = bool(cfg.get("wakeword", {}).get("enabled", True))
        self._text_only_mode = _env_truthy("KAGE_TEXT_ONLY") or _env_truthy("KAGE_BENCH_TEXT_ONLY")
        # Runtime override for quick testing without editing config files.
        # If enabled, skip wake word and enter always-listen mode.
        always_listen_env = str(os.environ.get("KAGE_ALWAYS_LISTEN", "")).strip().lower()
        wakeword_env = str(os.environ.get("KAGE_WAKEWORD", "")).strip().lower()
        if always_listen_env in ("1", "true", "yes", "on"):
            self._wakeword_enabled_cfg = False
        elif wakeword_env in ("0", "false", "no", "off"):
            self._wakeword_enabled_cfg = False

        # The speech model takes most of the start: load it beside everything else.
        hearing = None if self._text_only_mode else ThreadPoolExecutor(1, "hearing").submit(KageEars)

        # --- Identity Store ---
        logger.info("Loading identity store...")
        self.identity_store = IdentityStore()
        self.identity_store.ensure_files_exist()

        logger.info("Loading memory...")
        self.memory = MemorySystem()
        # --- Session persistence ---
        logger.info("Loading session manager...")
        self.session_manager = SessionManager()
        self.session_manager.load_from_file()

        self.model_broker = ModelBroker(cfg)
        realtime_profile = self.model_broker.profile("realtime")
        background_profile = self.model_broker.profile("background")

        logger.info("Realtime model provider: %s (%s)", realtime_profile.mode, realtime_profile.name)
        logger.info("Background model provider: %s (%s)", background_profile.mode, background_profile.name)

        if self._text_only_mode:
            logger.info("Text-only mode enabled: skip TTS/ASR init")
            self.mouth = None
            self.ears = None
        else:
            logger.info("Initializing TTS voice: %s", voice)
            self.mouth = KageMouth(voice=voice)

            logger.info("Loading ASR models...")
            self.ears = hearing.result()

        # --- Tool Registry ---
        logger.info("Loading tool registry...")
        self.tool_registry = create_default_registry(memory_system=self.memory)
        # NOTE: Runtime uses unified ToolRegistry + ToolExecutor + AgenticLoop.
        # Keep runtime tool surface small and deterministic.
        self.tools = None

        # --- Tool Executor (使用新的 Tool_Registry) ---
        self.tool_executor = ToolExecutor(tool_registry=self.tool_registry)

        # --- Model Providers by role ---
        self.routing_model_provider = self.model_broker.routing_provider
        self.realtime_model_provider = self.model_broker.realtime_provider
        self.background_model_provider = self.model_broker.background_provider
        self.model_provider = self.background_model_provider
        self.fallback_model_provider = self.model_broker.fallback_provider

        # --- Prompt Builder (使用新的 Tool_Registry) ---
        from core.memory_profile import MemoryProfile
        memory_profile = MemoryProfile(identity_store=self.identity_store)
        self.identity_store.set_memory_profile(memory_profile)

        # Dates the user asks to be reminded of feed the proactive ImportantDateSource.
        self.tool_registry.register(ToolDefinition(
            name="remember_date",
            description=(
                "记住用户希望被提醒的重要日期（生日、纪念日、截止日期等），到期前一天和当天会主动提醒。"
                "date 用 YYYY-MM-DD；每年重复的日期用 MM-DD 或设置 repeat_yearly=true。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "date": {"type": "string", "description": "YYYY-MM-DD 或 MM-DD"},
                    "event": {"type": "string", "description": "事件名，如“妈妈生日”"},
                    "reminder": {"type": "string", "description": "提醒时说的话（可选）", "default": ""},
                    "repeat_yearly": {"type": "boolean", "description": "是否每年重复", "default": False},
                },
                "required": ["date", "event"],
            },
            handler=make_remember_date_handler(memory_profile),
            safety_level="SAFE",
        ))

        # --- Usage log (10-25): every turn, its outcome, and how the user did what Kage failed ---
        from core.activity_log import ActivityLog
        self.activity_log = ActivityLog()
        # In the app, document edits are allowed only on files a request names (set per turn; empty otherwise).
        from core.tools.file_ops import set_doc_scope
        set_doc_scope([])

        # --- Websites through OpenCLI (D5): read commands, writes only after the user confirms ---
        try:
            from core.tools import opencli_tool
            opencli_tool.binary()
            opencli_tool.register(self.tool_registry)
        except Exception:
            logger.info("OpenCLI not available; website tools not registered")

        # --- macOS apps through accessibility (G0): desktop_task / desktop_learn ---
        if sys.platform == "darwin":
            try:
                from core.computer_use.desktop_service import DesktopService, register_desktop_tools
                self.desktop_service = DesktopService(self.model_provider)
                register_desktop_tools(self.tool_registry, self.desktop_service)
            except Exception:
                logger.warning("Desktop tools unavailable", exc_info=True)

        # --- Usage-time trajectories (A2): real turns recorded locally for later learning ---
        from core.trajectories import DEFAULT_ROOT as TRAJ_ROOT, RecordingProvider, TrajectoryRecorder
        traj_cfg = cfg.get("trajectories", {}) if isinstance(cfg.get("trajectories", {}), dict) else {}
        self.trajectories = TrajectoryRecorder(traj_cfg.get("root", TRAJ_ROOT),
                                               enabled=bool(traj_cfg.get("enabled", True)))
        from core.evolution.real_memory import RealExperience
        self.real_experience = RealExperience(self.trajectories.root)

        # --- The assistant: every request goes through it (core.turn) ---
        from core.assistant import Assistant
        from core.direct_steps import DirectSteps
        from core.facts import FactQueue
        from core.tool_notice import NoticingExecutor
        self.assistant = Assistant(
            model=self.model_provider, private_model=self.model_broker.private_provider, registry=self.tool_registry, memory=self.memory, identity=self.identity_store,
            session=self.session_manager, profile=memory_profile, activity_log=self.activity_log,
            trajectories=self.trajectories, experience=self.real_experience, direct=DirectSteps(),
            executor=NoticingExecutor(self.tool_executor,
                                      lambda phase, name: self.send_message("tool", {"phase": phase, "name": name})),
            memory_cfg=cfg.get("memory", {}) if isinstance(cfg.get("memory", {}), dict) else {})
        self.assistant.can_run_in_background = True
        self.assistant.desktop = getattr(self, "desktop_service", None)
        self.agentic_loop, self.prompt_builder = self.assistant.loop, self.assistant.loop.prompt
        self.agentic_loop.model = RecordingProvider(self.agentic_loop.model, self.trajectories)
        self.facts = FactQueue(self.memory, memory_profile)
        from core.intent import LOCAL_PROMPT
        _local_runtime.prompts.register(0, "intent", lambda: ([{"role": "system", "content": LOCAL_PROMPT}], []))
        _local_runtime.prompts.register(1, "tasks", self.prompt_builder.prefix)

        # --- Idle-time self-evolution (opt-in via evolution.auto) ---
        from core.evolution.scheduler import EvolutionScheduler
        from core.evolution.notices import DEFAULT_PATH as NOTICES_PATH, NoticeSource, NoticeStore
        evolution_cfg = cfg.get("evolution", {}) if isinstance(cfg.get("evolution", {}), dict) else {}
        self._notices_path = os.path.expanduser(str(evolution_cfg.get("notices_path", NOTICES_PATH)))
        self._evolution_cfg = evolution_cfg
        self.evolution_scheduler = EvolutionScheduler(evolution_cfg, self.session_manager)
        # A4: idle practice on variants of the user's real file tasks (opt-in: evolution.practice).
        from core.evolution.real_practice import PracticeScheduler
        self.practice_scheduler = PracticeScheduler(
            evolution_cfg, last_user_time=self.session_manager.get_last_user_time,
            model_ready=lambda: bool(_local_runtime.status().get("running")),
            start_round=self._practice_round, notices=NoticeStore(self._notices_path))
        # Promoted skills enter the daily registry only after the user accepts (adopt_skill).
        from core.skill_adoption import SkillAdoption
        self.skill_adoption = SkillAdoption(self.tool_registry)
        try:
            restored = self.skill_adoption.restore()
            if restored:
                logger.info("Restored adopted skills: %s", ", ".join(restored))
        except Exception:
            logger.warning("Adopted skill restore failed", exc_info=True)

        # --- Heartbeat ---
        heartbeat_cfg = cfg.get("heartbeat", {})
        heartbeat_interval = heartbeat_cfg.get("interval_minutes", 30)
        heartbeat_enabled = heartbeat_cfg.get("enabled", True)
        # D2: daily schedule brief (default 12:30); a 10-minute heartbeat keeps it at most 10 minutes late.
        from core.calendar_brief import DailyBriefSource
        brief_cfg = cfg.get("daily_brief", {}) if isinstance(cfg.get("daily_brief", {}), dict) else {}
        daily_brief = DailyBriefSource(brief_cfg) if sys.platform == "darwin" else None
        if daily_brief is not None and daily_brief.enabled:
            heartbeat_interval = min(int(heartbeat_interval), 10)
        self.heartbeat = Heartbeat(
            tool_executor=self.tool_executor,
            session_manager=self.session_manager,
            interval_minutes=heartbeat_interval,
            on_notifications=self._deliver_proactive_notifications,
            proactive_config=heartbeat_cfg,
            sources=[ImportantDateSource(lambda: memory_profile), self.evolution_scheduler,
                     NoticeSource(NoticeStore(self._notices_path)), self.practice_scheduler,
                     *([daily_brief] if daily_brief is not None else [])],
        )
        self._heartbeat_enabled = heartbeat_enabled
        # action.type -> async handler(action); filled by proactive triggers that offer a follow-up.
        self._proactive_action_handlers: dict[str, Callable[[dict[str, Any]], Awaitable[Any]]] = {
            "start_teaching": self._start_teaching,
            "adopt_skill": self._adopt_skill,
            "notice_reply": self._notice_reply,
            "real_teacher_retry": self._real_teacher_retry,
        }

        # Short-lived interactive dialog state unified with SessionManager
        self.session = self.session_manager
        self.dialog_state = DialogStateMachine(self.session)
        self.background_lane = BackgroundLane()
        self._background_done: deque = deque()          # (request, Reply, ms, asked by voice), told by the main loop
        self._voice_jobs: set[str] = set()
        self.audio_orchestrator = AudioOrchestrator(
            wakeword_enabled_cfg=self._wakeword_enabled_cfg,
        )
        self.background_agentic_loop = self.agentic_loop.create_isolated_runner(
            model_provider=self.background_model_provider,
        )
        self.background_worker = BackgroundWorker(
            lane=self.background_lane,
            processor=self._process_background_job,
            on_event=self._notify_job_event,
            context_factory=lambda: self.agentic_loop.create_isolated_runner(
                model_provider=self.background_model_provider,
            ),
        )
        
        self.active_websocket: WebSocket | None = None
        self.is_running = True
        self._main_loop_task: asyncio.Task | None = None
        self._ui_state = "IDLE"
        self._speech_revision = 0
        self.talking = False                 # from the first sentence being synthesized to the last one played
        # Live2D animation config (extracted to independent module)
        self.avatar_animation = AvatarAnimation()
        self._last_motion_time = 0.0  # kept for backward compat during transition
        self._text_input_queue: asyncio.Queue = TypedText()
        self._active_turn_id: str | None = None
        logger.info("Kage Server Ready!")

    # ... (Rest of KageServer methods - same as before) ...
    async def connect(self, websocket: WebSocket):
        if self.active_websocket and self.active_websocket is not websocket:
            try:
                await self.active_websocket.close()
            except Exception:
                pass
        if websocket.application_state != WebSocketState.CONNECTED:
            await websocket.accept()
        self.active_websocket = websocket
        # Reset per-connection interactive pending state to avoid leaking
        # multi-turn confirmation context across clients/bench cases.
        try:
            self.dialog_state.clear_pending()
        except Exception:
            pass
        logger.info("Client connected!")
        await self.send_message("mic", {"level": self._mic_level})
        await self.send_state("IDLE")

    async def disconnect(self, websocket: WebSocket):
        if self.active_websocket is websocket:          # a window that was replaced must not cut off its successor
            self.active_websocket = None
        logger.info("Client disconnected")

    def reload_model_broker(self) -> None:
        """Rebuild ModelBroker from the latest on-disk config and update
        every cached provider reference so the next turn uses the new
        settings — no process restart needed.

        Safe to call from a settings-save handler. Failure is loud (we
        re-raise) so the caller can report `reload: failed: ...` to the UI.
        """
        cfg = config_store.load_effective_config()
        broker = ModelBroker(cfg)

        # Replace the broker first so any code paths that grab providers
        # via `self.model_broker.foo_provider` see the new ones immediately.
        self.model_broker = broker
        self.routing_model_provider = broker.routing_provider
        self.realtime_model_provider = broker.realtime_provider
        self.background_model_provider = broker.background_provider
        self.model_provider = self.background_model_provider
        self.fallback_model_provider = broker.fallback_provider

        # AgenticLoop holds its own ref. Update it so the next run() call
        # uses the new provider — otherwise the loop would keep using the
        # provider captured at __init__ time.
        agentic = getattr(self, "agentic_loop", None)
        if agentic is not None:
            self.assistant.model = self.background_model_provider
            self.assistant.private_model = self.model_broker.private_provider
            agentic.model = self.background_model_provider
            if getattr(self, "trajectories", None) is not None:
                from core.trajectories import RecordingProvider
                agentic.model = RecordingProvider(agentic.model, self.trajectories)

        logger.info(
            "ModelBroker reloaded — modes: routing=%s realtime=%s background=%s fallback=%s",
            self.model_broker.profile("routing").mode,
            self.model_broker.profile("realtime").mode,
            self.model_broker.profile("background").mode,
            self.model_broker.profile("fallback_cloud").mode,
        )

    def ensure_main_loop_started(self):
        """Start the main loop once; keep it running across reconnects."""
        self.background_worker.ensure_started()
        if getattr(self, "_learning", None) is None:
            self._learning = asyncio.create_task(self._learn_when_idle())
            self._weather = asyncio.create_task(self._keep_weather_ready())
            self._resting = asyncio.create_task(self._rest_when_unused())
            self._waking = asyncio.create_task(asyncio.to_thread(_local_runtime.wake))      # read the fixed prompts now
        if self._main_loop_task is not None and not self._main_loop_task.done():
            return
        self._main_loop_task = asyncio.create_task(self.run_loop())

    async def _learn_when_idle(self) -> None:
        """Read finished conversations for lasting facts once the user has been quiet for two minutes."""
        while True:
            await asyncio.sleep(60)
            try:
                quiet = time.time() - (self.session_manager.get_last_user_time() or 0) > 120
                if quiet and self._ui_state == "IDLE" and self.facts.waiting() and _local_runtime.status().get("running"):
                    await asyncio.to_thread(self.facts.drain, self.background_model_provider)
            except Exception:
                logger.warning("Learning from conversations failed", exc_info=True)

    async def _rest_when_unused(self) -> None:
        """Give the model's memory back while nobody talks to her. Hearing her name or a typed word brings it back."""
        while True:
            await asyncio.sleep(60)
            try:
                await asyncio.to_thread(_local_runtime.sleep_if_unused)
            except Exception:
                logger.warning("Unloading the model failed", exc_info=True)

    async def _keep_weather_ready(self) -> None:
        """Local weather, fetched before it is asked for while the user is around."""
        from core.skills.weather import FRESH_S, prefetch
        while True:
            try:
                if time.time() - (self.session_manager.get_last_user_time() or time.time()) < 3600:
                    await prefetch(self.assistant)
            except Exception:
                logger.info("weather prefetch failed", exc_info=True)
            await asyncio.sleep(FRESH_S - 30)

    async def send_message(self, type_: str, data: dict):
        if self.active_websocket:
            try:
                payload = {"type": type_, **data}
                if self._active_turn_id and type_ in ("speech", "transcription", "state", "expression", "motion"):
                    payload["turn_id"] = str(self._active_turn_id)
                await self.active_websocket.send_json(payload)
            except Exception:
                logger.warning("Send Error: %s", exc_info=True)

    def _state_payload(self, state: str) -> dict[str, str]:
        snapshot = self.dialog_state.snapshot()
        return {
            "state": str(state or ""),
            "dialog_phase": snapshot.phase,
            "pending_kind": snapshot.pending_kind,
        }

    def _dialog_trace_fields(self) -> dict[str, str]:
        snapshot = self.dialog_state.snapshot()
        return {
            "dialog_phase": snapshot.phase,
            "pending_kind": snapshot.pending_kind,
        }

    def _job_event_payload(self, event: str, job: dict[str, Any]) -> dict[str, Any]:
        payload = {
            "event": str(event or ""),
            "job": dict(job or {}),
        }
        payload.update(self._dialog_trace_fields())
        return payload

    def _audio_event_payload(self, event: str, **fields) -> dict[str, Any]:
        payload = {
            "event": str(event or ""),
        }
        payload.update(fields)
        payload.update(self._dialog_trace_fields())
        return payload

    def _log_server_event(self, event: str, **fields) -> None:
        payload = self._dialog_trace_fields()
        payload.update(fields)
        log("server", event, **payload)

    async def send_state(self, state: str):
        """States: IDLE, LISTENING, THINKING, SPEAKING"""
        self._ui_state = str(state or "IDLE")
        await self.send_message("state", self._state_payload(state))

    async def _notify_job_event(self, event: str, job: dict[str, Any]) -> None:
        await self.send_message("job", self._job_event_payload(event, job))
        if job.get('task_type') in {'browser_experiment', 'browser_demonstration'}:
            result = job.get('result') if isinstance(job.get('result'), dict) else {}
            self._log_server_event(
                "job.browser_event",
                event=event,
                job_id=str(job.get("job_id") or ""),
                task_type=str(job.get("task_type")),
                task_status=str(result.get('task_status') or job.get('status') or ''),
            )
            if event in ("completed", "failed"):
                if job.get('task_type') == 'browser_experiment' and str(job.get('status') or '') in ('failed', 'unknown'):
                    scheduler = getattr(self, "evolution_scheduler", None)
                    if scheduler is not None:
                        try:
                            scheduler.note_failure(job)
                        except Exception:
                            logger.warning("Could not record failure for evolution", exc_info=True)
                await self._maybe_request_teaching(job)

    async def _deliver_proactive_notifications(self, notifications: list[dict[str, Any]]) -> None:
        """Deliver heartbeat notifications: always as a UI event, spoken only when idle.

        Speaking follows the background-completion rule: a connected UI in IDLE state,
        so a proactive message never talks over the user or an ongoing reply.
        """
        for notification in notifications:
            await self.send_message("proactive", {"event": "heartbeat", "notification": notification})
            self._log_server_event("proactive.delivered", source=str(notification.get("type") or ""))
            content = str(notification.get("content") or "").strip()
            if (
                content
                and self.active_websocket is not None
                and not self._text_only_mode
                and str(self._ui_state or "IDLE") == "IDLE"
            ):
                await self.mouth_speak(content, "neutral")

    async def _maybe_request_teaching(self, job: dict[str, Any]) -> None:
        """After a browser task fails or ends unchecked, offer to learn from a demonstration."""
        heartbeat = getattr(self, "heartbeat", None)
        if heartbeat is None:
            return
        try:
            from core.computer_use.demonstration import demonstration_tasks
            from core.computer_use.task_worker import task_catalog
            from core.proactive_sources import teach_request_for_job

            catalog = task_catalog()
            note = teach_request_for_job(
                job,
                lambda task_id: (catalog.get(task_id) or {}).get("family"),
                frozenset(demonstration_tasks()),
            )
            if note is None or heartbeat.policy.was_sent(note["source"], float(note["dedup_seconds"])):
                return
            await heartbeat.deliver_now([note])
        except Exception:
            logger.warning("Teaching request skipped", exc_info=True)

    async def _start_teaching(self, action: dict[str, Any]) -> None:
        """User accepted a teaching request: open a recorded demonstration session."""
        from core.routes import browser_demonstrations

        job = await browser_demonstrations._get_service().submit(
            {"task_id": str(action.get("task_id") or ""), "source_kind": "human_declared"}
        )
        await self.send_message("proactive", {"event": "teaching_started", "job": job})

    async def _notice_reply(self, action: dict[str, Any]) -> None:
        # Learning-loop notices (help request / adoption confirm): record the user's yes.
        from core.evolution.notices import record_reply
        record_reply(os.path.join(os.path.dirname(self._notices_path), "notice_replies.jsonl"), action)

    async def _adopt_skill(self, action: dict[str, Any]) -> None:
        """User accepted a learned skill: adopt the candidate the scheduler recorded as promoted.

        The candidate is looked up again in the scheduler log by run id, so only a
        Promoter-promoted candidate can ever be adopted.
        """
        run_id = str(action.get("run_id") or "")
        rows = [r for r in self.evolution_scheduler.runs()
                if r.get("event") == "finished" and r.get("run_id") == run_id and r.get("promoted")]
        if not rows or not isinstance(rows[-1].get("active_candidate"), dict):
            await self.send_message("proactive", {"event": "skill_adoption_failed", "run_id": run_id,
                                                  "error": "no promoted candidate for this run"})
            return
        try:
            row = await asyncio.to_thread(self.skill_adoption.adopt, rows[-1]["active_candidate"], source_run=run_id)
        except Exception as exc:
            await self.send_message("proactive", {"event": "skill_adoption_failed", "run_id": run_id,
                                                  "error": f"{type(exc).__name__}: {exc}"})
            return
        await self.send_message("proactive", {"event": "skill_adopted", "run_id": run_id, "tools": row["tools"]})

    async def handle_proactive_feedback(self, message: dict[str, Any]) -> Optional[dict[str, Any]]:
        """Apply a ``proactive_feedback`` message from the UI.

        ``accept`` on a notification that carries an ``action`` runs the handler
        registered for that action type (e.g. open teaching, adopt a skill); the
        user's click is the consent, the model never triggers these handlers.
        """
        action = str(message.get("action") or "")
        heartbeat = getattr(self, "heartbeat", None)
        if heartbeat is None or action not in ("accept", "snooze", "mute"):
            return None
        notification = heartbeat.record_feedback(str(message.get("id") or ""), action)
        if notification is None:
            return None
        self._log_server_event("proactive.feedback", source=str(notification.get("source") or ""), action=action)
        follow = notification.get("action") if isinstance(notification.get("action"), dict) else None
        if action == "accept" and follow:
            handler = getattr(self, "_proactive_action_handlers", {}).get(str(follow.get("type") or ""))
            if handler is not None:
                try:
                    await handler(follow)
                except Exception:
                    logger.warning("Proactive action %s failed", follow.get("type"), exc_info=True)
        return notification

    async def handle_turn_feedback(self, message: dict[str, Any]) -> Optional[dict[str, Any]]:
        """👍/👎 from the UI on a finished task turn: the label stored with its trajectory."""
        value = str(message.get("value") or "")
        turn_id = str(message.get("turn_id") or "")
        if value not in ("up", "down") or not turn_id:
            return None
        record = await asyncio.to_thread(self.trajectories.feedback, turn_id, value)
        self._log_server_event("turn.feedback", turn_id=turn_id, value=value, found=record is not None)
        if value == "down" and record is not None:
            await asyncio.to_thread(self.assistant.direct.forget, str(record.get("user_input") or ""))
        if value == "down" and record is not None and record.get("source") == "real":
            await self._offer_teacher_redo(record)
        return record

    async def _offer_teacher_redo(self, record: dict[str, Any]) -> None:
        """A3: after a 👎, offer to have the teacher redo the task; nothing runs until the user accepts."""
        from core.evolution.real_teacher import teacher_available
        from core.proactive import make_notification
        heartbeat = getattr(self, "heartbeat", None)
        if heartbeat is None:
            return
        task = str(record.get("user_input") or "")[:80]
        if teacher_available():
            note = make_notification("learning:help", f"这次没做好\n“{task}”我没完成好。要我请老师示范一次吗？"
                                     "老师会重新做这件事，我会记住做法。", type_="help_request",
                                     action={"type": "real_teacher_retry", "turn_id": record["id"]})
        else:
            note = make_notification("learning:help", f"这次没做好\n“{task}”我没完成好。方便的话示范一次给我看吗？",
                                     type_="help_request")
        await heartbeat.reply_now([note])

    async def _practice_round(self, *, variants: int, k_seeds: int) -> dict:
        """One idle practice round: teacher-made variants, solved by the local model with file tools only."""
        from core.evolution.real_practice import PRACTICE_TOOLS, practice_round
        from core.evolution.real_teacher import LedgeredTeacher
        from core.tool_executor import ToolExecutor
        from core.tool_registry import ToolRegistry
        from core.trajectories import RecordingProvider
        registry = ToolRegistry()
        for name in PRACTICE_TOOLS:
            if self.tool_registry.has_tool(name):
                registry.register(self.tool_registry._tools[name])
        executor = ToolExecutor(tool_registry=registry)
        daily = float((getattr(self, "_evolution_cfg", {}) or {}).get("real_teacher_daily_usd", 0.05))
        teacher = LedgeredTeacher(daily_usd=daily, run_id="practice")

        def make_runner(recorder):
            return self.agentic_loop.create_isolated_runner(
                model_provider=RecordingProvider(self.background_model_provider, recorder), tool_executor=executor)
        summary = await practice_round(store=self.trajectories, teacher=teacher, make_runner=make_runner,
                                       variants=variants, k_seeds=k_seeds)
        self._log_server_event("practice.round", tasks=summary["tasks"], passed=summary["passed"],
                               errors=len(summary["errors"]))
        return summary

    async def _real_teacher_retry(self, action: dict[str, Any]) -> None:
        """The user accepted: the teacher redoes the task once; its steps are kept as a teacher trajectory."""
        from core.evolution.real_teacher import DailyCapReached, LedgeredTeacher
        from core.trajectories import RecordingProvider, TrajectoryRecorder
        record = self.trajectories.get(str(action.get("turn_id") or ""))
        if record is None:
            return
        daily = float((getattr(self, "_evolution_cfg", {}) or {}).get("real_teacher_daily_usd", 0.05))
        recorder = TrajectoryRecorder(self.trajectories.root, enabled=self.trajectories.enabled)
        teacher_id = f"{record['id']}-teacher"
        try:
            teacher = LedgeredTeacher(daily_usd=daily, run_id=teacher_id)
        except Exception as exc:
            await self.send_message("proactive", {"event": "teacher_failed", "error": f"{type(exc).__name__}"})
            return
        runner = self.agentic_loop.create_isolated_runner(model_provider=RecordingProvider(teacher, recorder))
        recorder.begin(teacher_id, str(record.get("user_input") or ""), source="teacher", parent=record["id"])
        result, error = None, None
        await self.send_message("proactive", {"event": "teacher_started", "turn_id": record["id"]})
        try:
            result = await runner.run(user_input=str(record.get("user_input") or ""), current_emotion="neutral")
        except DailyCapReached:
            error = "daily_cap"
        except Exception as exc:
            error = type(exc).__name__
            logger.warning("Teacher redo failed", exc_info=True)
        finally:
            done = recorder.finish(str(getattr(result, "final_text", "") or ""),
                                   list(getattr(result, "tool_calls_executed", None) or []))
        if error == "daily_cap" or (result is None and error):
            text = ("今天请老师的额度用完了。方便的话你示范一次，我照着学。" if error == "daily_cap"
                    else "请老师重做时出错了，这次先记下，之后再试。")
            await self.send_message("proactive", {"event": "teacher_failed", "error": error})
            await self.mouth_speak(text, "neutral")
            return
        await self.mouth_speak(f"老师重做好了：{str(result.final_text or '')[:200]}", "neutral")
        if done is not None and done.get("kind") == "task":
            await self.send_message("turn_review", {"turn_id": done["id"], "auto_check": done.get("auto_check", {})})

    async def _notify_audio_event(self, event: str, **fields) -> None:
        await self.send_message("audio", self._audio_event_payload(event, **fields))

    async def interrupt_speech(self, reason: str = "user_input") -> bool:
        self._speech_revision += 1
        if self.mouth is None:
            return False
        interrupted = await asyncio.to_thread(self.mouth.stop_playback)
        if interrupted:
            self._log_server_event("speech.interrupt", reason=reason)
            await self.send_state("LISTENING")
        return bool(interrupted)

    async def _monitor_voice_barge_in(self, speech_revision: int) -> None:
        """"Hey Kage" while she speaks stops her; the main loop then listens on in the same sentence."""
        while speech_revision == self._speech_revision and str(self._ui_state or "") == "SPEAKING" and not self._stuck_hearing:
            if await asyncio.to_thread(self.ears.wait_for_wakeword, 0.3, True):
                if speech_revision == self._speech_revision:
                    await self._notify_audio_event("speech_activity", source="voice_barge_in")
                    await self.interrupt_speech(reason="voice_barge_in")
                return

    async def _process_background_job(self, job: dict[str, Any], context: Any = None) -> dict[str, Any]:
        """The same steps and rules as a request in front, with a model loop of its own. `_tell_finished` says the result."""
        from core.skills import task
        job_id, request, started = str(job.get("job_id") or ""), str(job.get("input_text") or ""), time.monotonic()
        behind = copy.copy(self.assistant)
        behind.loop = context or self.background_agentic_loop
        behind.trajectories = behind.direct = None               # these follow one request at a time: the one in front
        reply = Reply("没做成，出了点问题。要我再试一次就直接说。", "background_failed")
        try:
            reply = await task.run(Turn(request, id=job_id), behind)
        finally:
            self._background_done.append((request, reply, int((time.monotonic() - started) * 1000), job_id in self._voice_jobs, job_id))
            self._voice_jobs.discard(job_id)
            # A question is not kept: after a restart nothing waits for its "确认" any more.
            self.job_notes.note(job_id, request, "" if reply.pending is not None else
                                "做完了，内容不留在文件里，要看就再问我一次。" if reply.private else reply.text)
        return {"final_text": reply.text, "tool_calls_executed": len(reply.tools)}

    async def _tell_finished(self) -> bool:
        """Say how one background task ended. True when it asks something and the user was talking, not typing."""
        request, reply, elapsed_ms, by_voice, *job_id = self._background_done.popleft()
        self._active_turn_id = f"job-{uuid4().hex[:8]}"
        if reply.pending is not None:
            self.session.pending_action = reply.pending
        text = f"后台那件事：{reply.text}"
        await self.mouth_speak(text)
        for told in job_id:
            self.job_notes.told(told)
        self.session.add_turn("assistant", text, private=reply.private, tools=kept(reply.tools))
        self._log_turn(request, reply, elapsed_ms)
        return by_voice and reply.pending is not None

    async def _hear(self, listen, *args, **kwargs):
        """What the microphone gives, or None as soon as something is typed.

        Opening it blocks for as long as the system's permission question stays open. Until that call returns it is
        not opened again."""
        if self._stuck_hearing is None:
            hearing = asyncio.create_task(asyncio.to_thread(listen, *args, **kwargs))
        else:
            hearing, listen = self._stuck_hearing, None
        typed = asyncio.create_task(self._text_input_queue.arrived.wait())
        try:
            await asyncio.wait({hearing, typed}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            typed.cancel()
        if not hearing.done():                               # typed: it is answered now, the microphone ends by itself
            self._stuck_hearing = hearing
            return None
        self._stuck_hearing = None
        return hearing.result() if listen else None          # what an abandoned call heard is out of date

    async def run_loop(self):
        """The Main Async Event Loop"""
        logger.info("Starting Main Loop...")
        
        # Start heartbeat if enabled
        if self._heartbeat_enabled:
            try:
                await self.heartbeat.start()
                logger.info("Heartbeat started")
            except Exception:
                logger.warning("Heartbeat start failed", exc_info=True)

        # Initial Greeting
        greeting = "Kage 在这。"
        if not self._text_only_mode:
            await self.mouth_speak(greeting)

        self._background_done.extend((note["request"], Reply(left_over(note), "background_left"), 0, False, job_id)
                                     for job_id, note in self.job_notes.all().items())

        # 会话状态
        in_conversation = False  # 刚用声音说完一轮：不喊名字也可以接着说
        listen_until = 0.0       # 接着说的时限；旁边的人说话不会把它延长
        heard_nothing_for = 0    # seconds between tries while the microphone cannot be opened
        if self.ears is not None:
            loop = asyncio.get_running_loop()
            self.ears.on_partial = lambda text: asyncio.run_coroutine_threadsafe(
                self.send_message("hearing", {"text": text}), loop)

            def level_changed(level: int) -> None:
                if level != self._mic_level:
                    self._mic_level = level
                    asyncio.run_coroutine_threadsafe(self.send_message("mic", {"level": level}), loop)
            self.ears.on_level = level_changed
        
        while self.is_running:
            try:
                self._active_turn_id = None
                # --- Check for text input from WebSocket (CLI / frontend) ---
                text_from_ws = None
                turn_id = None
                try:
                    text_from_ws = self._text_input_queue.get_nowait()
                except asyncio.QueueEmpty:
                    pass

                if text_from_ws:
                    if isinstance(text_from_ws, tuple) and len(text_from_ws) >= 2:
                        turn_id = str(text_from_ws[0] or "").strip() or None
                        user_input = str(text_from_ws[1] or "")
                    else:
                        user_input = str(text_from_ws)
                    voice_emotion = "neutral"
                    in_conversation = False      # whoever types is not talking to her
                    self._active_turn_id = turn_id or f"ws-{uuid4().hex[:8]}"
                    print(f"👤 [Text] Master: {user_input}")
                    await self.send_message("transcription", {"text": user_input})
                elif self._background_done and self.active_websocket is not None:
                    in_conversation = await self._tell_finished()
                    listen_until = time.monotonic() + REQUEST_WAIT_S
                    continue
                else:
                    if self._text_only_mode:
                        # Benchmark/CLI mode: no mic capture, text-only loop.
                        try:                              # wakes now and then to tell of finished background work
                            await asyncio.wait_for(self._text_input_queue.arrived.wait(), 0.25)
                        except asyncio.TimeoutError:
                            pass
                        continue

                    ears = self.ears
                    if ears is None:
                        # Defensive: if ASR failed to initialize, keep loop alive
                        # without touching microphone paths.
                        await asyncio.sleep(0.05)
                        continue

                    follow_up, wait_s = in_conversation, REQUEST_WAIT_S
                    # 检查是否需要等待唤醒词
                    if self.audio_orchestrator.should_wait_for_wakeword(in_conversation=in_conversation, ears=ears):
                            # 0. Wake Word Phase (待机模式)
                            # Use short timeout so we can check text_input_queue frequently
                            if self._ui_state != "IDLE":
                                await self.send_state("IDLE")
                            wakeword_detected = await self._hear(ears.wait_for_wakeword, 0.3)

                            if not wakeword_detected:
                                # 超时，回到循环顶部检查文字输入队列
                                continue

                            # Answer with a look and a short sound, not a sentence: the request is often already being
                            # said ("Hey Kage, 今天天气怎么样") and speaking now would talk over it.
                            self._waking = asyncio.create_task(asyncio.to_thread(_local_runtime.wake))
                            await self.send_state("LISTENING")
                            await self.send_message("expression", {"name": "f02", "duration": 1.5})  # surprised
                            await asyncio.to_thread(self.mouth.chime)
                            in_conversation = True
                    else:
                        await self.send_state("LISTENING")
                        if follow_up:
                            wait_s = max(0.1, listen_until - time.monotonic())
                    listen_result = await self._hear(ears.listen, wait_s, stop=lambda: not self._text_input_queue.empty())

                    outcome = self.audio_orchestrator.normalize_listen_result(listen_result)
                    user_input = outcome.text
                    voice_emotion = outcome.emotion
                    self._active_turn_id = f"voice-{int(time.time() * 1000)}"
                    
                    if not user_input:
                        idle_decision = self.audio_orchestrator.decide_after_empty_input(
                            in_conversation=in_conversation,
                            ears=ears,
                        )
                        if in_conversation and not idle_decision.keep_in_conversation:
                            print("💤 No speech detected, returning to wake word mode")
                        in_conversation = idle_decision.keep_in_conversation
                        await self.send_state(idle_decision.next_ui_state)
                        await asyncio.sleep(idle_decision.sleep_sec)
                        continue
                    if follow_up and not ears.called and not await self._said_to_kage(user_input):
                        await self.send_message("hearing", {"text": ""})        # not kept, not logged
                        continue
                    
                    print(f"👤 Master: {user_input}")
                    await self.send_message("transcription", {"text": user_input})

                heard_nothing_for = 0
                try:
                    await self._answer(str(user_input), str(voice_emotion or "neutral"))
                except Exception as e:
                    logger.exception("Turn failed")
                    log("server", "turn.error", error=str(e))
                    await self.mouth_speak("刚才出了点问题，这句没处理成，再说一遍好吗？")
                listen_until = time.monotonic() + REQUEST_WAIT_S
            except Exception as e:                  # no microphone, or it was taken away: typing still works
                if not heard_nothing_for:
                    logger.exception("Listening failed")
                    log("server", "listen.error", error=str(e))
                heard_nothing_for = min(heard_nothing_for * 2 or 1, 30)
                in_conversation = False
                self._mic_level = -1
                await self.send_message("mic", {"level": -1})
                await self.send_state("IDLE")
                retry = time.monotonic() + heard_nothing_for
                while self.is_running and self._text_input_queue.empty() and time.monotonic() < retry:
                    await asyncio.sleep(0.1)

    async def _said_to_kage(self, text: str) -> bool:
        from core import wechat_sender
        from core.addressed import to_kage
        if wechat_sender.wants_text():              # she asked what to write; nothing is sent without "确认"
            return True
        return await asyncio.to_thread(to_kage, text, self.assistant.history(), self.assistant.private_model,
                                       self.session.pending_action is not None or wechat_sender.has_draft())

    async def _answer(self, text: str, emotion: str) -> None:
        """One request: decide and act (core.turn), then say, remember and log it, once."""
        started = time.monotonic()
        await self.send_state("THINKING")
        speech = None if self._text_only_mode or self.mouth is None else Speech(self, emotion)
        reply = await handle_turn(Turn(text, on_text=speech.feed if speech else None, id=str(self._active_turn_id or f"turn-{uuid4().hex[:8]}"), emotion=emotion,
                                       history=self.assistant.history()), self.assistant)
        self.session.pending_action = reply.pending
        if reply.background:
            job = self.background_lane.submit(task_type=reply.background, input_text=text, notify_on_finish=True)
            if str(self._active_turn_id or "").startswith("voice-"):
                self._voice_jobs.add(job["job_id"])
            self.job_notes.note(job["job_id"], text)
            await self._notify_job_event("created", job)
        if reply.review is not None:                 # one click tells whether the task was done right
            await self.send_message("turn_review", {"turn_id": reply.review["id"],
                                                    "auto_check": reply.review.get("auto_check", {})})
        spoken = time.monotonic()
        await (speech.finish(reply.text) if speech else self.mouth_speak(reply.text, emotion))
        self._finish_turn(text, reply, elapsed_ms=int((spoken - started) * 1000))

    def _finish_turn(self, text: str, reply, *, elapsed_ms: int) -> None:
        self.session.add_turn("user", text, private=reply.private)
        self.session.add_turn("assistant", reply.text, private=reply.private, tools=kept(reply.tools))
        if reply.path in ("agentic_loop", "chat_direct") and not reply.private:
            self.facts.note(text, reply.text)
        self._log_turn(text, reply, elapsed_ms)

    def _log_turn(self, text: str, reply, elapsed_ms: int) -> None:
        self._log_server_event("turn.done", path=reply.path, elapsed_ms=elapsed_ms, **reply.timings)
        try:
            self.activity_log.record(request=text, reply=reply.text, path=reply.path, tools=reply.tools,
                                     timings={"total_ms": elapsed_ms, **reply.timings})
        except Exception:
            logger.warning("activity log failed", exc_info=True)

    # NOTE: Legacy tool-loop/router removed. The runtime uses AgenticLoop + ToolExecutor.

    async def mouth_speak(self, text, emotion="neutral"):
        """Delegate to speech_engine module."""
        await _mouth_speak_engine(self, text, emotion)

@app.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket):
    global kage_server
    mode = os.environ.get("KAGE_MODE", "runtime").strip().lower()
    if not kage_server:
        if mode == "control":
            # In control mode, do not auto-init heavy runtime. Wait for /api/runtime/start.
            await websocket.accept()
            await websocket.send_json({"type": "state", "state": "BOOTING"})

            timeout_sec = 90
            start = time.time()
            while kage_server is None and (time.time() - start) < timeout_sec:
                await asyncio.sleep(0.2)

            if kage_server is None:
                await websocket.send_json({"type": "state", "state": "ERROR", "error": "runtime start timeout"})
                await websocket.close()
                return
        else:
            # Fallback if accessed via direct uvicorn without lifespan
            print("⚠️ Lazy Init triggered via Websocket (Fallback)")
            kage_server = KageServer(config=config_store.load_effective_config())

    await kage_server.connect(websocket)
    try:
        kage_server.ensure_main_loop_started()
        while True:
            raw = await websocket.receive_text()
            # Handle text_input messages from CLI / frontend
            try:
                msg = json.loads(raw)
                if msg.get("type") == "text_input" and msg.get("text", "").strip():
                    if kage_server.audio_orchestrator.should_interrupt_for_text_input(getattr(kage_server, "_ui_state", "")) or kage_server.talking:
                        try:
                            await kage_server.interrupt_speech(reason="text_input")
                        except Exception:
                            pass
                    if hasattr(kage_server, "_text_input_queue"):
                        incoming_turn_id = str(msg.get("turn_id") or "").strip()
                        if not incoming_turn_id:
                            incoming_turn_id = f"ws-{uuid4().hex[:8]}"
                        await kage_server._text_input_queue.put((incoming_turn_id, msg["text"].strip()))
                elif msg.get("type") == "proactive_feedback":
                    await kage_server.handle_proactive_feedback(msg)
                elif msg.get("type") == "turn_feedback":
                    await kage_server.handle_turn_feedback(msg)
            except (json.JSONDecodeError, Exception):
                pass
    except WebSocketDisconnect:
        await kage_server.disconnect(websocket)
    except Exception as e:
        print(f"WebSocket Error: {e}")
        try:
            await kage_server.disconnect(websocket)
        except Exception:
            pass

if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=12345)
