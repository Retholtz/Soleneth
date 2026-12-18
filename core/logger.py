"""
Soleneth - Central Logging & Diagnostic Subsystem
Provides persistent rotating file logging (logs/soleneth_debug.log),
real-time log streaming into pywebview UI, memory history buffer,
and performance latency tracking.
"""

import collections
import copy
import datetime
import json
import logging
from logging.handlers import RotatingFileHandler
import os
import platform
import sys
import threading
import zipfile
from typing import Any, Callable, Dict, List, Optional

from core.paths import get_user_data_dir, is_frozen, user_data_path

# Writable per-user root directory (%LOCALAPPDATA%\Soleneth when frozen, repo root from source)
_WORKSPACE_ROOT = get_user_data_dir()
_LOGS_DIR = os.path.join(_WORKSPACE_ROOT, "logs")
_LOG_FILE = os.path.join(_LOGS_DIR, "soleneth_debug.log")

# In-memory circular buffer for UI initial load (stores last 200 formatted entries)
_LOG_BUFFER = collections.deque(maxlen=200)
_LOG_BUFFER_LOCK = threading.Lock()

# Registered UI streaming callbacks
_UI_CALLBACKS: List[Callable[[dict], None]] = []
_CALLBACKS_LOCK = threading.Lock()


class _UIStreamHandler(logging.Handler):
    """Custom logging handler that buffers logs and emits them to registered UI callbacks."""
    def emit(self, record):
        try:
            msg = self.format(record)
            log_entry = {
                "time": self.formatter.formatTime(record, "%H:%M:%S") if self.formatter else record.asctime,
                "level": record.levelname,
                "name": record.name,
                "message": record.getMessage(),
                "formatted": msg
            }

            with _LOG_BUFFER_LOCK:
                _LOG_BUFFER.append(log_entry)

            with _CALLBACKS_LOCK:
                callbacks = list(_UI_CALLBACKS)

            for cb in callbacks:
                try:
                    cb(log_entry)
                except Exception:
                    pass
        except Exception:
            self.handleError(record)


_LOGGING_INITIALIZED = False
_INIT_LOCK = threading.Lock()
_EXCEPTION_HOOKS_INSTALLED = False
_HOOK_LOCK = threading.Lock()


def setup_logging(level: int = logging.INFO) -> logging.Logger:
    """
    Initializes root Soleneth logger with rotating file handler (5MB, 3 backups),
    console stream handler, and UI bridge handler.
    """
    global _LOGGING_INITIALIZED
    with _INIT_LOCK:
        if _LOGGING_INITIALIZED:
            return logging.getLogger("Soleneth")

        os.makedirs(_LOGS_DIR, exist_ok=True)

        root_logger = logging.getLogger("Soleneth")
        root_logger.setLevel(logging.DEBUG)
        root_logger.propagate = False

        # Suppress noisy third-party SDK AFC / non-text-part advisory loggers
        logging.getLogger("google_genai.models").setLevel(logging.ERROR)
        logging.getLogger("google_genai.types").setLevel(logging.ERROR)

        # Formatter with millisecond timestamp, process ID, level, module and message
        formatter = logging.Formatter(
            fmt="[%(asctime)s.%(msecs)03d] [PID:%(process)d] [%(levelname)s] [%(name)s] %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S"
        )

        # 1. Rotating File Handler (5 MB max, 3 backups)
        file_handler = RotatingFileHandler(
            _LOG_FILE,
            maxBytes=5 * 1024 * 1024,
            backupCount=3,
            encoding="utf-8"
        )
        file_handler.setLevel(logging.DEBUG)
        file_handler.setFormatter(formatter)
        root_logger.addHandler(file_handler)

        # 2. Console Stream Handler
        console_handler = logging.StreamHandler(sys.stdout)
        console_handler.setLevel(level)
        console_handler.setFormatter(formatter)
        root_logger.addHandler(console_handler)

        # 3. UI Bridge Stream Handler
        ui_handler = _UIStreamHandler()
        ui_handler.setLevel(logging.DEBUG)
        ui_handler.setFormatter(formatter)
        root_logger.addHandler(ui_handler)

        _LOGGING_INITIALIZED = True
        root_logger.info("Soleneth Logging Subsystem initialized. Log file: %s", _LOG_FILE)
        return root_logger


def get_logger(name: str) -> logging.Logger:
    """Returns a namespaced logger under the Soleneth hierarchy (e.g. Soleneth.Engine)."""
    if not _LOGGING_INITIALIZED:
        setup_logging()
    if name.startswith("Soleneth.") or name == "Soleneth":
        return logging.getLogger(name)
    return logging.getLogger(f"Soleneth.{name}")


def register_ui_log_callback(cb: Callable[[dict], None]):
    """Registers a callback to receive real-time log entries for pywebview UI."""
    with _CALLBACKS_LOCK:
        if cb not in _UI_CALLBACKS:
            _UI_CALLBACKS.append(cb)


def unregister_ui_log_callback(cb: Callable[[dict], None]):
    """Unregisters a UI callback."""
    with _CALLBACKS_LOCK:
        if cb in _UI_CALLBACKS:
            _UI_CALLBACKS.remove(cb)


def get_recent_logs() -> List[dict]:
    """Returns a snapshot of the recent in-memory log buffer."""
    with _LOG_BUFFER_LOCK:
        return list(_LOG_BUFFER)


def clear_memory_logs():
    """Clears the in-memory log buffer."""
    with _LOG_BUFFER_LOCK:
        _LOG_BUFFER.clear()


def get_log_file_path() -> str:
    """Returns the absolute path to the active log file."""
    return _LOG_FILE


def get_logs_directory() -> str:
    """Returns the directory where log files are stored."""
    return _LOGS_DIR


def open_logs_folder() -> bool:
    """Opens the logs directory in Windows Explorer."""
    try:
        os.makedirs(_LOGS_DIR, exist_ok=True)
        if sys.platform == "win32":
            os.startfile(_LOGS_DIR)
            return True
        return False
    except Exception as e:
        get_logger("Logger").error("Failed to open logs directory: %s", e)
        return False


def install_exception_hooks() -> bool:
    """
    Idempotently wraps sys.excepthook and threading.excepthook so unhandled
    exceptions in the main or background threads are written to soleneth_debug.log.
    """
    global _EXCEPTION_HOOKS_INSTALLED
    if os.environ.get("SOLENETH_TESTING") == "1":
        return False
    with _HOOK_LOCK:
        if _EXCEPTION_HOOKS_INSTALLED:
            return True

        prev_sys_hook = sys.excepthook

        def _soleneth_sys_excepthook(exc_type, exc_value, exc_tb):
            try:
                get_logger("Unhandled").critical(
                    "Uncaught exception in main thread",
                    exc_info=(exc_type, exc_value, exc_tb),
                )
            except Exception:
                pass
            if callable(prev_sys_hook):
                try:
                    prev_sys_hook(exc_type, exc_value, exc_tb)
                except Exception:
                    pass

        sys.excepthook = _soleneth_sys_excepthook

        if hasattr(threading, "excepthook"):
            prev_thread_hook = threading.excepthook

            def _soleneth_thread_excepthook(args):
                try:
                    tname = getattr(args.thread, "name", "unknown") if getattr(args, "thread", None) else "unknown"
                    get_logger("Unhandled").critical(
                        "Uncaught exception in thread '%s'",
                        tname,
                        exc_info=(args.exc_type, args.exc_value, args.exc_traceback),
                    )
                except Exception:
                    pass
                if callable(prev_thread_hook):
                    try:
                        prev_thread_hook(args)
                    except Exception:
                        pass

            threading.excepthook = _soleneth_thread_excepthook

        _EXCEPTION_HOOKS_INSTALLED = True
        return True


_BENIGN_TOKEN_COUNT_KEYS = frozenset({
    "max_tokens",
    "token_budget",
    "tokens_per_minute",
    "context_tokens",
    "output_tokens",
    "input_tokens",
    "total_tokens",
})

_SECRET_KEY_MARKERS = (
    "api_key",
    "apikey",
    "secret",
    "password",
    "passwd",
    "credential",
    "private_key",
    "auth_code",
    "webhook",
    "dpapi",
    "client_secret",
    "refresh_token",
    "access_token",
    "id_token",
    "tunnel_token",
    "bearer",
    "oauth_token",
    "bot_token",
)

_SECRET_VALUE_PREFIXES = ("DPAPI:", "AIza", "sk-", "ghp_", "Bearer ")


def _is_secret_key(key_name: str) -> bool:
    low = str(key_name or "").strip().lower()
    if not low or low in _BENIGN_TOKEN_COUNT_KEYS:
        return False
    return any(marker in low for marker in _SECRET_KEY_MARKERS)


def _is_secret_string(val: str) -> bool:
    if not val:
        return False
    return any(val.startswith(prefix) for prefix in _SECRET_VALUE_PREFIXES)


def sanitize_config_for_export(cfg: Any, _parent_is_secret: bool = False) -> Any:
    """
    Recursively deep-copies a configuration structure and redacts sensitive leaf
    strings (API keys, OAuth tokens, passwords, DPAPI blobs) to '[REDACTED]'.
    Empty strings are preserved so callers can distinguish unset vs configured values.
    """
    if isinstance(cfg, dict):
        out: Dict[Any, Any] = {}
        for k, v in cfg.items():
            key_secret = _is_secret_key(str(k))
            out[k] = sanitize_config_for_export(v, _parent_is_secret=key_secret)
        return out
    if isinstance(cfg, list):
        return [sanitize_config_for_export(item, _parent_is_secret=_parent_is_secret) for item in cfg]
    if isinstance(cfg, tuple):
        return [sanitize_config_for_export(item, _parent_is_secret=_parent_is_secret) for item in cfg]
    if isinstance(cfg, str):
        if not cfg:
            return ""
        if _parent_is_secret or _is_secret_string(cfg):
            return "[REDACTED]"
        return cfg
    return copy.deepcopy(cfg)


def collect_system_diagnostics(bridge=None, hud_bridge=None, logs_dir: Optional[str] = None) -> Dict[str, Any]:
    """Collects non-sensitive system, monitor, HUD, and VR runtime diagnostics."""
    target_logs_dir = logs_dir or _LOGS_DIR
    app_version = "unknown"
    app_channel = "unknown"
    try:
        from core.version import APP_CHANNEL, APP_VERSION
        app_version = APP_VERSION
        app_channel = APP_CHANNEL
    except Exception:
        pass

    log_files: List[Dict[str, Any]] = []
    try:
        if os.path.isdir(target_logs_dir):
            for fname in sorted(os.listdir(target_logs_dir)):
                fpath = os.path.join(target_logs_dir, fname)
                if os.path.isfile(fpath):
                    st = os.stat(fpath)
                    log_files.append({
                        "name": fname,
                        "size_bytes": int(st.st_size),
                        "mtime": datetime.datetime.fromtimestamp(
                            st.st_mtime, tz=datetime.timezone.utc
                        ).isoformat(),
                    })
    except Exception as exc:
        log_files.append({"error": str(exc)})

    monitors: Any = []
    try:
        from ui.hud_window import get_monitor_work_areas
        monitors = get_monitor_work_areas()
    except Exception as exc:
        monitors = {"error": str(exc)}

    raw_cfg: Dict[str, Any] = {}
    if bridge is not None and hasattr(bridge, "get_raw_config"):
        try:
            raw_cfg = bridge.get_raw_config() or {}
        except Exception:
            raw_cfg = {}
    ui_cfg = raw_cfg.get("ui", {}) if isinstance(raw_cfg, dict) else {}

    last_capture_status = "unknown"
    try:
        from ui.vr_overlay_manager import get_last_capture_status
        last_capture_status = get_last_capture_status()
    except Exception:
        pass

    hud_info: Dict[str, Any] = {
        "hud_mode": getattr(bridge, "_current_hud_mode", None) or ui_cfg.get("hud_mode", "normal"),
        "overlay_visible": bool(getattr(bridge, "_overlay_visible", False)),
        "minimize_to_tray": bool(ui_cfg.get("minimize_to_tray", True)),
        "floating_overlay": ui_cfg.get("floating_overlay", "on_minimize"),
        "theme": ui_cfg.get("theme", "system"),
        "last_vr_capture_status": last_capture_status,
    }

    vr_info: Dict[str, Any] = {}
    effective_hud_bridge = hud_bridge or (getattr(bridge, "_hud_bridge", None) if bridge is not None else None)
    if effective_hud_bridge is not None and hasattr(effective_hud_bridge, "get_vr_status"):
        try:
            vr_info = dict(effective_hud_bridge.get_vr_status() or {})
        except Exception as exc:
            vr_info = {"error": str(exc)}
    try:
        from ui.vr_dot_overlay import is_steamvr_running
        vr_info["steamvr_process_running"] = bool(is_steamvr_running())
    except Exception:
        pass

    engine_info: Dict[str, Any] = {}
    eng = getattr(bridge, "_engine", None) if bridge is not None else None
    if eng is not None:
        try:
            engine_info["is_running"] = bool(getattr(eng, "is_running", False))
        except Exception:
            pass
    if bridge is not None and hasattr(bridge, "get_game_mode"):
        try:
            gm = bridge.get_game_mode() or {}
            engine_info["game_mode_enabled"] = bool(gm.get("game_mode_enabled", False))
            engine_info["active_game_id"] = str(gm.get("active_profile") or gm.get("game_id") or "")
            engine_info["game_running"] = bool(gm.get("is_running", False))
        except Exception:
            pass

    return {
        "exported_at_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "app_version": app_version,
        "app_channel": app_channel,
        "frozen": bool(is_frozen()),
        "python_version": sys.version,
        "platform": sys.platform,
        "os_version": platform.platform(),
        "machine": platform.machine(),
        "logs_dir": os.path.abspath(target_logs_dir),
        "log_files": log_files,
        "monitors": monitors,
        "hud": hud_info,
        "vr": vr_info,
        "engine": engine_info,
    }


def export_diagnostic_logs_zip(
    dest_path: str,
    bridge=None,
    hud_bridge=None,
    logs_dir: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Bundles Soleneth rotating log files, startup.log, system/VR diagnostics, and
    redacted configuration into a single shareable .zip archive.
    """
    if not dest_path or not str(dest_path).strip():
        return {"success": False, "error": "Destination path is required."}

    out_path = os.path.abspath(str(dest_path).strip())
    parent_dir = os.path.dirname(out_path)
    if parent_dir:
        os.makedirs(parent_dir, exist_ok=True)

    # Flush active Soleneth log handlers before reading log files
    try:
        sol_logger = logging.getLogger("Soleneth")
        for handler in list(sol_logger.handlers):
            try:
                handler.flush()
            except Exception:
                pass
    except Exception:
        pass

    target_logs_dir = logs_dir or _LOGS_DIR
    candidate_logs = (
        "soleneth_debug.log",
        "soleneth_debug.log.1",
        "soleneth_debug.log.2",
        "soleneth_debug.log.3",
        "startup.log",
    )

    diagnostics = collect_system_diagnostics(bridge=bridge, hud_bridge=hud_bridge, logs_dir=target_logs_dir)

    raw_cfg: Optional[Dict[str, Any]] = None
    if bridge is not None and hasattr(bridge, "get_raw_config"):
        try:
            loaded = bridge.get_raw_config()
            if isinstance(loaded, dict):
                raw_cfg = loaded
        except Exception:
            raw_cfg = None
    if raw_cfg is None:
        cfg_file = user_data_path("config.json")
        if os.path.isfile(cfg_file):
            try:
                with open(cfg_file, "r", encoding="utf-8") as fh:
                    loaded = json.load(fh)
                    if isinstance(loaded, dict):
                        raw_cfg = loaded
            except Exception:
                raw_cfg = None

    sanitized_cfg = sanitize_config_for_export(raw_cfg if raw_cfg is not None else {})

    files_included: List[str] = []
    with zipfile.ZipFile(out_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for fname in candidate_logs:
            fpath = os.path.join(target_logs_dir, fname)
            if os.path.isfile(fpath):
                arcname = f"logs/{fname}"
                try:
                    with open(fpath, "rb") as lf:
                        zf.writestr(arcname, lf.read())
                    files_included.append(arcname)
                except Exception as exc:
                    zf.writestr(f"logs/{fname}.read_error.txt", str(exc))
                    files_included.append(f"logs/{fname}.read_error.txt")

        zf.writestr("system_diagnostics.json", json.dumps(diagnostics, indent=2, default=str))
        files_included.append("system_diagnostics.json")

        zf.writestr("config_sanitized.json", json.dumps(sanitized_cfg, indent=2, default=str))
        files_included.append("config_sanitized.json")

        readme_lines = [
            "Soleneth Diagnostic Export",
            "==========================",
            f"Version: {diagnostics.get('app_version')} ({diagnostics.get('app_channel')})",
            f"Exported (UTC): {diagnostics.get('exported_at_utc')}",
            f"OS: {diagnostics.get('os_version')}",
            "",
            "Included files:",
            *[f"  - {name}" for name in files_included],
            "  - README_DIAGNOSTICS.txt",
            "",
            "Note: API keys, OAuth tokens, passwords, and DPAPI-protected secrets",
            "in config_sanitized.json have been replaced with [REDACTED].",
        ]
        zf.writestr("README_DIAGNOSTICS.txt", "\n".join(readme_lines) + "\n")
        files_included.append("README_DIAGNOSTICS.txt")

    return {
        "success": True,
        "exported_path": out_path,
        "files_included": files_included,
        "size_bytes": os.path.getsize(out_path),
    }

