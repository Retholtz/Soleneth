"""
Soleneth - Frozen/Source Path Resolution Helpers

Separates read-only bundled resources (located in sys._MEIPASS when frozen)
from writable application data/config directories (located next to sys.executable
when frozen, or at the repository root when running from source).
"""

import os
import sys


def is_frozen() -> bool:
    """Returns True when running inside a PyInstaller/frozen executable."""
    return bool(getattr(sys, "frozen", False))


def get_bundle_dir() -> str:
    """
    Returns the root directory containing bundled read-only resources
    (ui/static, ui/sounds, assets/, models/).
    """
    if is_frozen():
        if hasattr(sys, "_MEIPASS"):
            return sys._MEIPASS
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def get_resource_dir() -> str:
    """
    Alias for get_bundle_dir(): read-only bundled resource root
    (sys._MEIPASS or executable folder when frozen, repo root in dev mode).
    """
    return get_bundle_dir()


def get_app_dir() -> str:
    """
    Returns the application directory (next to sys.executable when frozen,
    or the repository root when running from source).
    """
    if is_frozen():
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def get_user_data_dir() -> str:
    """
    Returns the guaranteed-writable per-user data directory:
    - Frozen builds: %LOCALAPPDATA%\\Soleneth (created on demand)
    - Source/dev builds: repository root
    """
    if is_frozen():
        base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
        user_dir = os.path.join(base, "Soleneth")
        os.makedirs(user_dir, exist_ok=True)
        return user_dir
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def resource_path(*parts: str) -> str:
    """Joins path components relative to the bundled read-only resource root."""
    return os.path.join(get_bundle_dir(), *parts)


def app_path(*parts: str) -> str:
    """Joins path components relative to the application directory."""
    return os.path.join(get_app_dir(), *parts)


def user_data_path(*parts: str) -> str:
    """Joins path components relative to the writable per-user data directory."""
    return os.path.join(get_user_data_dir(), *parts)


def get_webview_cache_dir() -> str:
    """
    Returns the dedicated writable WebView2 user data directory at
    %LOCALAPPDATA%\\Soleneth\\WebView2 (created on demand).
    """
    base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    cache_dir = os.path.join(base, "Soleneth", "WebView2")
    os.makedirs(cache_dir, exist_ok=True)
    return cache_dir


def get_logs_dir() -> str:
    """
    Returns the guaranteed-writable logs directory
    (%LOCALAPPDATA%\\Soleneth\\logs when frozen, repo_root/logs in dev mode).
    """
    logs_dir = user_data_path("logs")
    os.makedirs(logs_dir, exist_ok=True)
    return logs_dir


def get_outputs_dir(job_id: str = "") -> str:
    """
    Returns the guaranteed-writable outputs directory for document/presentation jobs:
    - Frozen builds: %LOCALAPPDATA%\\Soleneth\\outputs[\\<job_id>]
    - Source/dev builds: <repo_root>\\outputs[\\<job_id>]
    """
    clean_job = "".join(c if (c.isalnum() or c in ("-", "_")) else "_" for c in str(job_id or "").strip()).strip("_")
    out_dir = user_data_path("outputs", clean_job) if clean_job else user_data_path("outputs")
    os.makedirs(out_dir, exist_ok=True)
    return out_dir
