from __future__ import annotations

import json
import logging
import os
import shutil
import signal
import subprocess
import threading
import time
import urllib.request
from dataclasses import dataclass
from typing import Any, Callable

from core.prompt_store import PromptStore

logger = logging.getLogger(__name__)
SLOTS = 2                    # 0: short prompts (routing, chat), 1: tasks
PROMPT_CACHE_MB = 512        # llama-server keeps every prompt it has seen, by default up to 8 GB
SLEEP_AFTER_MIN = 10
_active: "LocalModelRuntime | None" = None


def wake_local_model(url: str) -> None:
    """Called before a request to `url`: starts the local model again if it was unloaded while nobody needed it."""
    if _active is not None and str(url or "").startswith(_active.url):
        _active.wake()


ManagedModelGetter = Callable[[str], dict | None]


@dataclass
class RuntimeStartResult:
    ok: bool
    payload: dict[str, Any]


class LocalModelRuntime:
    """Manage a local llama.cpp-compatible inference server process.

    Process lifecycle and command construction. The process is stopped after ten quiet minutes and comes back in
    about a second when something needs it, with its fixed prompts restored from disk (`prompts`).
    """

    def __init__(
        self,
        user_dir: str,
        managed_model_getter: ManagedModelGetter,
        which: Callable[[str], str | None] | None = None,
        path_exists: Callable[[str], bool] | None = None,
        popen_factory: Callable[..., subprocess.Popen] | None = None,
        clock: Callable[[], float] | None = None,
    ):
        self.user_dir = str(user_dir)
        self._get_managed_model = managed_model_getter
        self._which = which or shutil.which
        self._path_exists = path_exists or os.path.exists
        self._popen_factory = popen_factory or subprocess.Popen
        self._clock = clock or time.time
        self._lock = threading.Lock()
        self._proc: subprocess.Popen | None = None
        self._log_handle = None
        self._payload: dict[str, Any] | None = None        # how to start it again
        self._wake_lock = threading.Lock()
        self._warm = False
        self._last_task, self._last_used = -1, self._clock()
        self.prompts = PromptStore(os.path.join(self.user_dir, "cache", "prompts"))
        self._state: dict[str, Any] = {
            "status": "stopped",  # stopped|starting|running|sleeping|error
            "pid": None,
            "host": "127.0.0.1",
            "port": 18080,
            "model_id": None,
            "model_path": None,
            "started_at": None,
            "updated_at": self._clock(),
            "error": None,
            "cmd": None,
            "log_path": os.path.join(self.user_dir, "llama-server.log"),
        }

    @property
    def _pid_path(self) -> str:
        return os.path.join(self.user_dir, "run", "llama-server.pid")

    def stop_orphan(self) -> None:
        """Stop the server of an earlier Kage that was killed: it still holds the port and the memory."""
        try:
            with open(self._pid_path, encoding="utf-8") as handle:
                pid = int(handle.read())
        except (OSError, ValueError):
            return
        os.unlink(self._pid_path)
        name = subprocess.run(["ps", "-o", "comm=", "-p", str(pid)], capture_output=True, text=True).stdout
        if "llama-server" not in name:
            return
        try:
            os.kill(pid, signal.SIGTERM)
            for _ in range(50):
                time.sleep(0.1)
                try:
                    if os.waitpid(pid, os.WNOHANG)[0]:      # started by this process: ended, but still listed
                        return
                except ChildProcessError:
                    pass
                os.kill(pid, 0)
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass

    @property
    def url(self) -> str:
        return f"http://{self._state['host']}:{self._state['port']}"

    @property
    def asleep(self) -> bool:
        return self._state["status"] == "sleeping"

    def wake(self, timeout: float = 30) -> bool:
        """Make the model answer: start it if it is asleep, wait until it is loaded, restore the fixed prompts."""
        if self._warm and self.is_running():
            self._last_used = self._clock()
            return True
        with self._wake_lock:
            if self._payload is None or not (self.is_running() or self.asleep):
                return False                                       # never started, or stopped by the user
            if self._warm and self.is_running():
                return True
            started = time.monotonic()
            if not self.is_running() and not self.start(self._payload).ok:
                return False
            while not self._healthy():
                if time.monotonic() - started > timeout or not self.is_running():
                    return False
                time.sleep(0.05)
            self.prompts.warm(self.url, self._engine_key())
            self._warm, self._last_used = True, self._clock()
            logger.info("local model ready in %.2f s", time.monotonic() - started)
            return True

    def sleep_if_unused(self) -> bool:
        """Unload the model when no program has asked it anything for a while. Checked against the server's own request
        counter, so programs that talk to it directly count too."""
        minutes = float((self._payload or {}).get("sleep_after_minutes", SLEEP_AFTER_MIN))
        if minutes <= 0 or not self._warm or not self.is_running():
            return False
        try:
            with urllib.request.urlopen(self.url + "/slots", timeout=3) as reply:
                slots = json.load(reply)
        except (OSError, ValueError):
            return False
        task = max((int(s.get("id_task") or 0) for s in slots), default=0)
        if any(s.get("is_processing") for s in slots) or task != self._last_task:
            self._last_task, self._last_used = task, self._clock()
        if self._clock() - self._last_used < minutes * 60:
            return False
        with self._wake_lock, self._lock:
            if self._clock() - self._last_used < minutes * 60:          # asked in the meantime
                return False
            self._stop_locked()
            self._state["status"] = "sleeping"
        logger.info("local model unloaded after %g quiet minutes", minutes)
        return True

    def _healthy(self) -> bool:
        try:
            with urllib.request.urlopen(self.url + "/health", timeout=1) as reply:
                return reply.status == 200
        except OSError:
            return False

    def _engine_key(self) -> str:
        cmd = self._state["cmd"] or []
        files = [os.path.realpath(p) for p in (cmd[0], cmd[2])] if len(cmd) > 2 else []
        return json.dumps([cmd[3:], [(p, os.path.getsize(p), int(os.path.getmtime(p))) for p in files if os.path.exists(p)]])

    def is_running(self) -> bool:
        proc = self._proc
        if proc is None:
            return False
        try:
            rc = proc.poll()
            if rc is not None:
                # Process has exited — clean up log handle
                self._close_log_handle()
                self._proc = None
                self._state.update({"status": "stopped", "pid": None, "updated_at": self._clock()})
                return False
            return True
        except Exception:
            return False

    def status(self) -> dict[str, Any]:
        with self._lock:
            st = dict(self._state)
            st["running"] = self.is_running()
            if st["status"] == "running" and not st["running"]:
                st["status"] = "stopped"
            return st

    def find_binary(self, explicit: str | None = None) -> str | None:
        if explicit:
            path = str(explicit).strip()
            if path and self._path_exists(path) and os.access(path, os.X_OK):
                return path
        return self._which("llama-server")

    def resolve_model(self, payload: dict[str, Any]) -> tuple[str | None, str | None, str | None]:
        model_id = str(payload.get("model_id") or "").strip() or None
        model_path = str(payload.get("model_path") or "").strip() or None
        if model_id:
            entry = self._get_managed_model(model_id)
            if not entry:
                return (None, None, "model_id not found")
            path = str(entry.get("path") or "").strip()
            if not path:
                return (None, None, "model has no path")
            return (model_id, path, None)
        if model_path:
            model_path = os.path.expanduser(model_path)
            if not self._path_exists(model_path):
                return (None, None, "model_path not found")
            return (None, model_path, None)
        return (None, None, "model_id or model_path required")

    def build_command(self, llama_bin: str, model_path: str, payload: dict[str, Any]) -> list[str]:
        host = str(payload.get("host") or "127.0.0.1").strip() or "127.0.0.1"
        port = int(payload.get("port") or 18080)
        ctx = int(payload.get("ctx") or 8192)
        max_tokens = int(payload.get("max_tokens") or 1024)
        temp = float(payload.get("temp") or 0.7)
        top_p = float(payload.get("top_p") or 0.8)
        top_k = int(payload.get("top_k") or 20)
        min_p = float(payload.get("min_p") or 0)
        presence_penalty = float(payload.get("presence_penalty") or 1.5)
        ngl = int(payload.get("ngl") or 99)
        reasoning = str(payload.get("reasoning") or "off").strip().lower() or "off"
        cache_type_k = str(payload.get("cache_type_k") or "q8_0").strip().lower() or "q8_0"
        cache_type_v = str(payload.get("cache_type_v") or "q8_0").strip().lower() or "q8_0"
        cmd = [
            llama_bin,
            "-m",
            str(model_path),
            "--jinja",
            "--host",
            host,
            "--port",
            str(port),
            "-ngl",
            str(ngl),
            "--flash-attn",
            "auto",
            "-c",
            str(ctx),
            "-n",
            str(max_tokens),
            "--temp",
            str(temp),
            "--top-p",
            str(top_p),
            "--top-k",
            str(top_k),
            "--min-p",
            str(min_p),
            "--presence-penalty",
            str(presence_penalty),
            "--no-context-shift",
            "--reasoning",
            reasoning,
            "--cache-type-k",
            cache_type_k,
            "--cache-type-v",
            cache_type_v,
            "-np",
            str(SLOTS),
            "--kv-unified",               # both slots share -c; without it each gets only half
            "--no-cache-idle-slots",      # and neither is emptied when the other one gets a request
            "--cache-ram",
            str(int(payload.get("prompt_cache_mb") or PROMPT_CACHE_MB)),
            "--slot-save-path",
            str(self.prompts.folder) + os.sep,
        ]
        return cmd

    def start(self, payload: dict[str, Any]) -> RuntimeStartResult:
        global _active
        host = str(payload.get("host") or "127.0.0.1").strip() or "127.0.0.1"
        port = int(payload.get("port") or 18080)
        force_restart = bool(payload.get("force_restart") or False)

        model_id, model_path, err = self.resolve_model(payload)
        if err:
            return RuntimeStartResult(False, {"error": err})

        llama_bin = self.find_binary(payload.get("binary_path"))
        if not llama_bin:
            return RuntimeStartResult(
                False,
                {"error": "llama-server not found in PATH (install llama.cpp or provide binary_path)"},
            )

        with self._lock:
            if self.is_running():
                same_target = (
                    str(self._state.get("model_path") or "").strip() == str(model_path or "").strip()
                    and int(self._state.get("port") or 0) == port
                    and str(self._state.get("host") or "") == host
                )
                if not force_restart and same_target:
                    return RuntimeStartResult(True, dict(self._state))
                if not force_restart:
                    return RuntimeStartResult(False, {"error": "llama-server already running (use force_restart=true)"})

            self._stop_locked()
            self.stop_orphan()

            os.makedirs(os.path.dirname(self._pid_path), exist_ok=True)
            os.makedirs(self.prompts.folder, mode=0o700, exist_ok=True)
            log_path = str(self._state.get("log_path") or os.path.join(self.user_dir, "llama-server.log"))
            cmd = self.build_command(llama_bin, str(model_path), payload)

            self._state.update(
                {
                    "status": "starting",
                    "error": None,
                    "host": host,
                    "port": port,
                    "model_id": model_id,
                    "model_path": model_path,
                    "cmd": cmd,
                    "updated_at": self._clock(),
                }
            )

            try:
                self._log_handle = open(log_path, "a", encoding="utf-8")
                self._proc = self._popen_factory(
                    cmd,
                    stdout=self._log_handle,
                    stderr=subprocess.STDOUT,
                    start_new_session=True,
                    # Refuses web pages: its default answers any site. In the environment, not as an option,
                    # because an older llama-server would not start with an option it does not know.
                    env={**os.environ, "LLAMA_ARG_CORS_ORIGINS": "localhost"},
                )
                with open(self._pid_path, "w", encoding="utf-8") as handle:
                    handle.write(str(self._proc.pid))
                self._state.update(
                    {
                        "status": "running",
                        "pid": self._proc.pid,
                        "started_at": self._clock(),
                        "updated_at": self._clock(),
                        "log_path": log_path,
                    }
                )
                self._payload = {**payload, "force_restart": False}
                self._last_task, self._last_used = -1, self._clock()
                _active = self
                return RuntimeStartResult(True, dict(self._state))
            except Exception as exc:
                self._state.update(
                    {
                        "status": "error",
                        "error": str(exc),
                        "updated_at": self._clock(),
                    }
                )
                self._close_log_handle()
                self._proc = None
                return RuntimeStartResult(False, dict(self._state))

    def stop(self) -> dict[str, Any]:
        with self._lock:
            self._stop_locked()
            return dict(self._state)

    def _stop_locked(self) -> None:
        self._warm = False
        proc = self._proc
        if proc is None or proc.poll() is not None:
            self._proc = None
            self._close_log_handle()
            self._state.update({"status": "stopped", "pid": None, "updated_at": self._clock()})
            return
        try:
            proc.terminate()
            proc.wait(timeout=5)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
        self._proc = None
        self._close_log_handle()
        self._state.update({"status": "stopped", "pid": None, "updated_at": self._clock()})

    def _close_log_handle(self) -> None:
        handle = self._log_handle
        self._log_handle = None
        if handle is None:
            return
        try:
            handle.close()
        except Exception:
            pass
