import sys
import os

# Debug Print for Bootloader
print("🦖 Kage Bootloader: Initializing...", flush=True)

import uvicorn
import asyncio

# Imports moved to main() to prevent import-time side effects
# from core.server import app, kage_server

# --- Path Setup ---
current_dir = os.path.dirname(os.path.abspath(__file__))
sys.path.append(os.path.join(current_dir, "core"))

CLOSING_S = 8


def _single_instance():
    """Hold an exclusive lock for the life of the process; a second Kage server exits at once instead of
    loading models and writing the same logs (two ran side by side on 10-25, one stuck downloading for hours)."""
    import fcntl
    lock_dir = os.path.expanduser("~/.kage/run")
    os.makedirs(lock_dir, exist_ok=True)
    os.chmod(os.path.dirname(lock_dir), 0o700)       # memories, usage log, conversations: this user only
    handle = open(os.path.join(lock_dir, "server.lock"), "a+")
    import time
    for _ in range(CLOSING_S * 10):                 # reopened at once: the last one is still closing
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            break
        except BlockingIOError:
            time.sleep(0.1)
    else:
        handle.seek(0)
        owner = handle.read().strip() or "?"
        print(f"❌ Kage is already running (pid {owner}); not starting a second server.", flush=True)
        sys.exit(1)
    handle.seek(0)
    handle.truncate()
    handle.write(str(os.getpid()))
    handle.flush()
    return handle            # keep a reference: the lock lives as long as the file stays open


def _quit(*why):
    """Asked to end: the model server is a process of its own and would stay in memory."""
    try:
        print("── ended:", "the window is gone" if why == ("window",) else "asked to end", flush=True)
        from core.local_model_runtime import LocalModelRuntime
        LocalModelRuntime(os.path.expanduser("~/.kage"), lambda _: None).stop_orphan()
    except Exception:
        import traceback
        traceback.print_exc()
    finally:
        os._exit(0)


def _keep_running():
    """Until told to end, or until the window that started this backend is gone (KAGE_APP_PID)."""
    import time
    app = int(os.environ.get("KAGE_APP_PID") or 0)
    while not app or os.getppid() == app:
        time.sleep(1)
    _quit("window")


def main():
    # Set before the sound library loads: SDL takes over an unhandled SIGTERM and then ignores it.
    import signal
    signal.signal(signal.SIGTERM, _quit)
    _instance_lock = _single_instance()  # noqa: F841
    print("\n================================================")
    print("   👻 Project Kage (Shadow) - Phase 4: The Body")
    print("================================================")
    print("🚀 Starting Kage Backend Server...")
    print("   WebSocket: ws://127.0.0.1:12345/ws")
    print("------------------------------------------------")

    # Start uvicorn in background thread (non-blocking)
    import threading
    
    def run_server():
        print("🦖 Kage Bootloader: Importing Core Server (in thread)...", flush=True)
        from core.server import app
        print("🦖 Kage Bootloader: Core Server Imported.", flush=True)
        uvicorn.run(app, host="127.0.0.1", port=int(os.environ.get("KAGE_PORT") or 12345), log_level="warning")
    
    server_thread = threading.Thread(target=run_server, daemon=True)
    server_thread.start()
    print("🚀 Server started in background thread")

    # Check if Tauri is handling the tray (set by run.sh when using Tauri frontend)
    # Also skip in frozen mode (PyInstaller) since Tauri handles the tray
    skip_tray = (
        os.environ.get("KAGE_NO_TRAY", "").lower() in ("1", "true", "yes") or
        getattr(sys, 'frozen', False)  # Skip tray in PyInstaller bundle
    )
    
    if skip_tray:
        print("🔧 Skipping Python tray (Tauri handles it)")
        # Just keep server running without tray
        try:
            _keep_running()
        except KeyboardInterrupt:
            print("\n⚠️ Server Stopped.")
    else:
        # Start System Tray on main thread (macOS requirement)
        try:
            from core.tray import KageTray
            
            def on_quit():
                print("\n⚠️ Quit from tray menu")
                os._exit(0)
            
            tray = KageTray(on_quit=on_quit)
            print("🎯 System Tray started (right-click for menu)")
            tray.run()  # This blocks on main thread
        except Exception as e:
            print(f"⚠️ Tray not available: {e}")
            # If tray fails, just keep server running
            try:
                while True:
                    import time
                    time.sleep(1)
            except KeyboardInterrupt:
                print("\n⚠️ Server Stopped.")

if __name__ == "__main__":
    # Fix for PyInstaller multiprocessing on macOS/Windows
    import multiprocessing
    multiprocessing.freeze_support()
    from core import run_log
    run_log.start()

    print("🦖 Kage Bootloader: Importing Core Server...", flush=True)
    # Move import here so it doesn't run in child processes before freeze_support
    from core.server import app
    print("🦖 Kage Bootloader: Core Server Imported.", flush=True)

    main()