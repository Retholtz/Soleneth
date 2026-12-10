"""
Soleneth - Main Application Entrypoint & Session Orchestrator
Initializes background asyncio loop for Gemini Live Multimodal WebSocket session,
attaches GUI bridge, and launches PyWebView HUD overlay.
"""

import asyncio
import os
import signal
import sys
import threading
from pathlib import Path
from typing import Any, Optional

_WIN_CTRL_HANDLER_REF = None


def strip_mark_of_the_web(target_dir: Path) -> int:
    """Removes NTFS Zone.Identifier alternate data streams from extracted binaries."""
    if os.name != "nt" or not target_dir.exists():
        return 0
    cleared = 0
    for root, _, files in os.walk(target_dir):
        for filename in files:
            ads_path = f"{os.path.join(root, filename)}:Zone.Identifier"
            try:
                if os.path.exists(ads_path):
                    os.remove(ads_path)
                    cleared += 1
            except OSError:
                pass
    return cleared


# Fast-path sandboxed Python script runner mode (--run-script <path> [args_json]):
# Placed BEFORE strip_mark_of_the_web() and GUI imports so child script runs start
# immediately without walking _internal/ or launching WebView2/audio.
if len(sys.argv) >= 3 and sys.argv[1] == "--run-script":
    import builtins as _builtins
    import runpy

    _orig_open = _builtins.open
    _exe_dir = os.path.realpath(os.path.dirname(os.path.abspath(sys.executable)))
    _meipass_dir = os.path.realpath(getattr(sys, "_MEIPASS", "")) if getattr(sys, "_MEIPASS", None) else ""
    _protected_write_roots = [
        os.path.realpath(p)
        for p in (
            os.environ.get("SYSTEMROOT", r"C:\Windows"),
            os.environ.get("PROGRAMFILES", r"C:\Program Files"),
            os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)"),
            _meipass_dir,
            _exe_dir if getattr(sys, "frozen", False) else "",
        )
        if p
    ]
    _sensitive_basenames = {".env", "config.json"}

    def _safe_script_open(file, mode="r", *args, **kwargs):
        if isinstance(file, (str, bytes, os.PathLike)):
            raw_path = os.fsdecode(file)
            resolved = os.path.realpath(os.path.abspath(raw_path))
            base_lower = os.path.basename(resolved).lower()
            if base_lower in _sensitive_basenames:
                raise PermissionError(f"Access to sensitive configuration file '{base_lower}' is blocked in sandboxed scripts.")
            is_write = any(ch in str(mode) for ch in ("w", "a", "x", "+"))
            if is_write:
                for root in _protected_write_roots:
                    try:
                        if os.path.commonpath([root, resolved]) == root:
                            raise PermissionError(f"Write access to protected system/install directory is blocked: {resolved}")
                    except ValueError:
                        continue
        return _orig_open(file, mode, *args, **kwargs)

    _builtins.open = _safe_script_open

    _script_path = sys.argv[2]
    _script_args = sys.argv[3:]
    sys.argv = [_script_path] + _script_args
    try:
        runpy.run_path(_script_path, run_name="__main__")
        sys.exit(0)
    except SystemExit as _se:
        sys.exit(_se.code if isinstance(_se.code, int) else 0)
    except Exception:
        import traceback
        traceback.print_exc()
        sys.exit(1)

# Fast-path API cost breakdown CLI mode (--cost-report): prints feature-level USD spend
# from SQLite api_usage_log and exits without launching WebView2 or audio.
if "--cost-report" in sys.argv:
    from core.api_telemetry import format_cost_report
    print(format_cost_report())
    sys.exit(0)

# Fast-path staged self-updater helper mode (--apply-update): runs outside the live
# install directory without initializing WebView2, audio, or the single-instance mutex.
if "--apply-update" in sys.argv:
    from core.updater import apply_update_from_helper_cli
    sys.exit(apply_update_from_helper_cli(sys.argv[1:]))

# Run immediately on frozen builds before pythonnet / pywebview loads .NET DLLs
if getattr(sys, "frozen", False):
    strip_mark_of_the_web(Path(sys.executable).resolve().parent)

from core.screen_stream import ensure_thread_desktop, init_dpi_awareness
init_dpi_awareness()
ensure_thread_desktop()

from core.api_telemetry import (
    format_cost_report,
    get_process_session_id,
    install_genai_telemetry_hooks,
)
install_genai_telemetry_hooks()

from core.config_manager import load_config
from core.gui_bridge import GuiBridge
from core.paths import (
    get_app_dir,
    get_logs_dir,
    get_user_data_dir,
    get_webview_cache_dir,
    is_frozen,
    user_data_path,
)
from tools.script_runner import prune_script_cache
from ui.hud_window import HudWindow
from core.user_memory import (
    build_lexicon_instruction,
    add_dictionary_term,
    remove_dictionary_term,
    get_all_dictionary_terms,
)


def _log_fatal_startup_error(exc: BaseException, show_dialog: bool = True) -> None:
    """Writes full startup failure tracebacks to %LOCALAPPDATA%\\Soleneth\\logs\\startup.log."""
    import datetime
    import traceback

    tb_text = traceback.format_exc()
    try:
        base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
        logs_dir = os.path.join(base, "Soleneth", "logs")
        os.makedirs(logs_dir, exist_ok=True)
        log_path = os.path.join(logs_dir, "startup.log")
        timestamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with open(log_path, "a", encoding="utf-8") as fh:
            fh.write(f"\n[{timestamp}] FATAL STARTUP ERROR:\n{tb_text}\n")
    except Exception:
        pass

    if show_dialog and sys.platform == "win32":
        try:
            import ctypes
            ctypes.windll.user32.MessageBoxW(
                0,
                f"Soleneth failed to start.\n\n{exc}\n\nDetails were written to %LOCALAPPDATA%\\Soleneth\\logs\\startup.log.",
                "Soleneth Startup Error",
                0x10,
            )
        except Exception:
            pass


def initialize_window(window):
    """
    Checks start_minimized upon application boot to hide or minimize the
    main application window immediately.
    """
    cfg = load_config(user_data_path("config.json"))
    should_minimize = cfg.get("start_minimized", False)

    if should_minimize:
        # If running via pywebview or standard GUI window:
        print("[INFO] [GUI] Launching directly to minimized state per user preferences.")
        try:
            window.minimize()  # or window.hide() if system tray is active
        except Exception as e:
            print(f"[WARN] [GUI] Could not minimize window on start: {e}")
            window.show()
    else:
        window.show()

# ---------------------------------------------------------------------------
# Session Telemetry & Lifecycle State (Layer B Context Optimization)
# ---------------------------------------------------------------------------
turn_count: int = 0
session_start_time: float = 0.0
active_session: Any = None
active_engine: Any = None


def update_session_state(session: Any = None, turns: Optional[int] = None, start_time: Optional[float] = None):
    """Updates global session reference and telemetry metrics."""
    global active_session, turn_count, session_start_time
    if session is not None:
        active_session = session
    if turns is not None:
        turn_count = turns
    if start_time is not None:
        session_start_time = start_time


async def send_audio_loop(*args, **kwargs):
    """Module-level alias delegating to the active engine's send loop."""
    if active_engine and hasattr(active_engine, "_send_loop"):
        return await active_engine._send_loop(*args, **kwargs)


async def receive_audio_loop(*args, **kwargs):
    """Module-level alias delegating to the active engine's receive loop."""
    if active_engine and hasattr(active_engine, "_receive_loop"):
        return await active_engine._receive_loop(*args, **kwargs)


def run_asyncio_loop(loop: asyncio.AbstractEventLoop):
    """Runs the background asyncio event loop for Gemini Live and audio tasks."""
    ensure_thread_desktop()
    if sys.platform == "win32":
        try:
            import ctypes
            ctypes.windll.ole32.CoInitializeEx(None, 0)
        except Exception:
            pass
    asyncio.set_event_loop(loop)
    try:
        loop.run_forever()
    finally:
        if sys.platform == "win32":
            try:
                import ctypes
                ctypes.windll.ole32.CoUninitialize()
            except Exception:
                pass


def main():
    base_dir = get_app_dir()
    get_user_data_dir()
    get_logs_dir()
    webview_cache_dir = get_webview_cache_dir()
    os.environ["WEBVIEW2_USER_DATA_FOLDER"] = webview_cache_dir

    # Check for elevation argument (--elevate or --admin)
    if "--elevate" in sys.argv or "--admin" in sys.argv:
        from tools.os_controls import is_running_as_admin
        if not is_running_as_admin():
            import ctypes
            print("[INFO] [ELEVATE] Elevating to Administrator privileges via Windows UAC...")
            clean_args = [a for a in sys.argv[1:] if a not in ("--elevate", "--admin")]
            if is_frozen():
                target_args = [f'"{a}"' if " " in a else a for a in clean_args]
            else:
                main_script = os.path.abspath(__file__)
                target_args = [f'"{main_script}"']
                for a in clean_args:
                    if not a.endswith("main.py"):
                        target_args.append(f'"{a}"' if " " in a else a)
            params = " ".join(target_args)
            elevate_exe = sys.executable
            if not is_frozen():
                venv_py = os.path.join(base_dir, ".venv", "Scripts", "python.exe")
                if os.path.isfile(venv_py):
                    elevate_exe = venv_py
            ret = ctypes.windll.shell32.ShellExecuteW(None, "runas", elevate_exe, params, base_dir, 1)
            if ret > 32:
                sys.exit(0)
            else:
                print(f"[WARN] [ELEVATE] User declined UAC prompt or elevation failed (code: {ret}). Continuing normal startup.")

    # Sweep leftover *.old / _internal.old / _update_staging artifacts from prior auto-updates
    try:
        from core.updater import cleanup_old_update_artifacts
        cleanup_old_update_artifacts(base_dir)
        if "--post-update" in sys.argv:
            def _deferred_cleanup():
                import time
                time.sleep(2.5)
                try:
                    cleanup_old_update_artifacts(base_dir)
                except Exception:
                    pass
            threading.Thread(target=_deferred_cleanup, daemon=True).start()
    except Exception:
        pass

    # Enforce Single-Instance application lock on Windows to prevent duplicate engines/voices
    _single_instance_mutex = None
    _kernel32 = None
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes
        import time
        ERROR_ALREADY_EXISTS = 183
        _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        _kernel32.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
        _kernel32.CreateMutexW.restype = wintypes.HANDLE
        _kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        _kernel32.CloseHandle.restype = wintypes.BOOL
        mutex_name = "Local\\Soleneth_SingleInstance_Mutex"
        post_update = "--post-update" in sys.argv
        max_attempts = 25 if post_update else 1
        for attempt in range(max_attempts):
            ctypes.set_last_error(0)
            _single_instance_mutex = _kernel32.CreateMutexW(None, False, mutex_name)
            last_err = ctypes.get_last_error()
            if last_err != ERROR_ALREADY_EXISTS:
                break
            if attempt + 1 < max_attempts:
                if _single_instance_mutex:
                    _kernel32.CloseHandle(_single_instance_mutex)
                    _single_instance_mutex = None
                time.sleep(0.2)
                continue
            print("[INFO] [SINGLE_INSTANCE] Soleneth is already running. Focusing existing window...")
            try:
                hwnd = ctypes.windll.user32.FindWindowW(None, "Soleneth")
                if hwnd:
                    ctypes.windll.user32.ShowWindow(hwnd, 9)  # SW_RESTORE
                    ctypes.windll.user32.SetForegroundWindow(hwnd)
            except Exception:
                pass
            sys.exit(0)

    # Check Windows runtime prerequisites (WebView2 & .NET) before launching GUI
    if sys.platform == "win32":
        try:
            from core.runtime_prereqs import check_windows_prerequisites, prompt_missing_prerequisites
            prereq_status = check_windows_prerequisites()
            if not prereq_status.get("ok", True):
                print(f"[WARN] [PREREQS] Missing runtime(s): {', '.join(prereq_status.get('missing', []))}")
                if not prompt_missing_prerequisites(prereq_status):
                    sys.exit(1)
        except SystemExit:
            raise
        except Exception as exc:
            print(f"[WARN] [PREREQS] Could not verify Windows runtimes: {exc}")

    print("=" * 60)
    print("           SOLENETH - MODULAR ARCHITECTURE")
    print("=" * 60)

    # 0. Fire-and-forget background cache maintenance (prunes scripts > 7 days old)
    threading.Thread(target=prune_script_cache, kwargs={"max_age_days": 7}, daemon=True).start()

    # 1. Create a dedicated asyncio event loop on a background worker thread
    loop = asyncio.new_event_loop()
    bg_thread = threading.Thread(target=run_asyncio_loop, args=(loop,), daemon=True)
    bg_thread.start()

    # 2. Initialize JSON-RPC GUI bridge
    config_path = user_data_path("config.json")
    bridge = GuiBridge(config_path=config_path, loop=loop)
    if hasattr(bridge._engine, "hotkey_manager") and bridge._engine.hotkey_manager:
        bridge._engine.hotkey_manager.start()

    def _emergency_ducking_shutdown() -> None:
        try:
            eng = getattr(bridge, "_engine", None)
            duck_svc = getattr(eng, "audio_ducking_service", None) if eng is not None else None
            if duck_svc is not None:
                if hasattr(duck_svc, "shutdown"):
                    duck_svc.shutdown()
                elif hasattr(duck_svc, "restore_all"):
                    duck_svc.restore_all()
        except Exception:
            pass

    for _sig in (getattr(signal, "SIGINT", None), getattr(signal, "SIGTERM", None)):
        if _sig is None:
            continue
        try:
            _prev_handler = signal.getsignal(_sig)

            def _make_sig_handler(sig_num, prev_h):
                def _sig_handler(signum, frame):
                    _emergency_ducking_shutdown()
                    if sig_num == signal.SIGINT:
                        if callable(prev_h):
                            prev_h(signum, frame)
                        else:
                            raise KeyboardInterrupt()
                    else:
                        if callable(prev_h):
                            prev_h(signum, frame)
                        else:
                            sys.exit(0)
                return _sig_handler

            signal.signal(_sig, _make_sig_handler(_sig, _prev_handler))
        except Exception:
            pass

    if sys.platform == "win32":
        try:
            import ctypes as _ctypes
            from ctypes import wintypes as _wintypes
            global _WIN_CTRL_HANDLER_REF
            _PHANDLER_ROUTINE = _ctypes.WINFUNCTYPE(_wintypes.BOOL, _wintypes.DWORD)

            @_PHANDLER_ROUTINE
            def _win_console_ctrl_handler(_ctrl_type: int) -> bool:
                _emergency_ducking_shutdown()
                return False  # Allow default Windows termination/logoff handling to proceed

            _WIN_CTRL_HANDLER_REF = _win_console_ctrl_handler
            _ctypes.windll.kernel32.SetConsoleCtrlHandler(_WIN_CTRL_HANDLER_REF, True)
        except Exception:
            pass

    if os.environ.get("SOLENETH_TESTING") != "1":
        try:
            sync_cfg = (bridge.get_raw_config() or {}).get("sync", {}) or {}
            if sync_cfg.get("enabled") and sync_cfg.get("auto_sync_on_startup", True):
                threading.Thread(
                    target=bridge.trigger_drive_sync_now,
                    daemon=True,
                    name="DriveStartupSync",
                ).start()
        except Exception:
            pass

    # 3. Create PyWebView HUD window runner (loading from ui/static/)
    hud = HudWindow(
        bridge=bridge,
        title="Soleneth",
        width=1040,
        height=760,
        min_width=880,
        min_height=620,
        on_init=initialize_window,
    )

    print("[HUD] WebView window initialized. Launching Soleneth...")

    try:
        # Start GUI main loop (blocks until window is closed)
        hud.start(debug=False)
    finally:
        import logging
        print("\n[SHUTDOWN] Window closed. Stopping assistant engine...")
        shutdown_watchdog = threading.Timer(4.0, os._exit, args=(0,))
        shutdown_watchdog.daemon = True
        shutdown_watchdog.start()
        # Immediately latch shutdown and restore any ducked audio sessions synchronously before any
        # async cleanup that could time out and hit os._exit(0) (which bypasses atexit).
        _emergency_ducking_shutdown()
        try:
            bridge.stop_audio_watcher()
        except Exception:
            pass
        try:
            bridge.stop_companion_deck()
        except Exception:
            pass
        try:
            bridge.stop_assistant()
        except Exception:
            pass
        if hasattr(bridge._engine, "hotkey_manager") and bridge._engine.hotkey_manager:
            try:
                bridge._engine.hotkey_manager.stop()
            except Exception:
                pass
        if hasattr(bridge._engine, "session_mgr") and bridge._engine.session_mgr:
            try:
                bridge._engine.session_mgr.save_current_session()
            except Exception:
                pass
        if hasattr(bridge._engine, "session_lifecycle") and bridge._engine.session_lifecycle:
            try:
                bridge._engine.session_lifecycle.flush_session_to_disk()
            except Exception:
                pass
        if hasattr(bridge._engine, "user_memory") and bridge._engine.user_memory:
            try:
                bridge._engine.user_memory.close()
            except Exception:
                pass
        if os.environ.get("SOLENETH_TESTING") != "1":
            try:
                sync_cfg = (bridge.get_raw_config() or {}).get("sync", {}) or {}
                if sync_cfg.get("enabled") and sync_cfg.get("auto_sync_on_shutdown", True):
                    sync_t = threading.Thread(
                        target=bridge.trigger_drive_sync_now,
                        daemon=True,
                        name="DriveShutdownSync",
                    )
                    sync_t.start()
                    sync_t.join(timeout=2.5)
            except Exception:
                pass
        if hasattr(bridge._engine, "telemetry_db") and bridge._engine.telemetry_db:
            try:
                bridge._engine.telemetry_db.close()
            except Exception:
                pass

        async def _graceful_drain_and_cancel():
            # Give in-flight cleanup tasks (e.g. close/disconnect coroutines scheduled by stop_assistant)
            # a short window to finish before force-cancelling remaining background tasks.
            pending = [t for t in asyncio.all_tasks(loop) if t is not asyncio.current_task()]
            if pending:
                done, still_pending = await asyncio.wait(pending, timeout=1.0)
                for t in still_pending:
                    t.cancel()
                if still_pending:
                    await asyncio.gather(*still_pending, return_exceptions=True)

        if loop.is_running():
            try:
                fut = asyncio.run_coroutine_threadsafe(_graceful_drain_and_cancel(), loop)
                fut.result(timeout=2.5)
            except Exception:
                pass
            loop.call_soon_threadsafe(loop.stop)

        # Final safety restore pass after the asyncio loop stops (just before os._exit)
        _emergency_ducking_shutdown()

        if _single_instance_mutex and sys.platform == "win32":
            try:
                if _kernel32 is not None:
                    _kernel32.CloseHandle(_single_instance_mutex)
                else:
                    import ctypes
                    ctypes.windll.kernel32.CloseHandle(_single_instance_mutex)
            except Exception:
                pass
        try:
            report_txt = format_cost_report(session_id=get_process_session_id())
            print("\n" + report_txt)
            logging.getLogger("Soleneth.ApiTelemetry").info("\n%s", report_txt)
        except Exception:
            pass
        try:
            logging.shutdown()
        except Exception:
            pass
        print("[SHUTDOWN] Clean exit.")
        sys.stdout.flush()
        sys.stderr.flush()
        shutdown_watchdog.cancel()
        os._exit(0)


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except Exception as _fatal_exc:
        _log_fatal_startup_error(_fatal_exc, show_dialog=True)
        sys.exit(1)