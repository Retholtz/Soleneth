"""
Soleneth - Ephemeral HTTPS Tunnel Manager (Cloudflare Quick Tunnel)
Provides zero-router-config, zero-firewall-prompt HTTPS access for the Companion Deck
when local Wi-Fi-to-Wi-Fi traffic is blocked by AP Isolation, Wi-Fi 7 MLO, or AiMesh.
"""

import os
import re
import shutil
import subprocess
import sys
import threading
import time
from typing import Callable, Optional, Tuple

import requests

from core.logger import get_logger
from core.paths import resource_path, user_data_path

logger = get_logger("CompanionTunnel")

CLOUDFLARED_WIN64_URL = (
    "https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-windows-amd64.exe"
)
TRYCLOUDFLARE_RE = re.compile(r"https://[a-z0-9-]+\.trycloudflare\.com", re.IGNORECASE)


class CompanionTunnelManager:
    """Manages an optional ephemeral cloudflared Quick Tunnel targeting local loopback."""

    def __init__(
        self,
        binary_dir: Optional[str] = None,
        reconnect_base_delay: float = 2.0,
        reconnect_max_delay: float = 30.0,
    ):
        self._binary_dir = binary_dir
        self._lock = threading.RLock()
        self._stop_event = threading.Event()
        self._reconnect_event = threading.Event()
        self._reconnect_base_delay = max(0.01, float(reconnect_base_delay))
        self._reconnect_max_delay = max(self._reconnect_base_delay, float(reconnect_max_delay))
        self._proc: Optional[subprocess.Popen] = None
        self._worker: Optional[threading.Thread] = None

        self._status: str = "stopped"
        self._status_message: str = ""
        self._public_url: Optional[str] = None
        self._error: Optional[str] = None
        self._mode: str = "quick"
        self._named_token: Optional[str] = None
        self._named_url: Optional[str] = None
        self._on_state_changed: Optional[Callable[[], None]] = None
        self._reconnect_attempts: int = 0

    @property
    def status(self) -> str:
        with self._lock:
            return self._status

    @property
    def status_message(self) -> str:
        with self._lock:
            return self._status_message

    @property
    def public_url(self) -> Optional[str]:
        with self._lock:
            return self._public_url

    @property
    def error(self) -> Optional[str]:
        with self._lock:
            return self._error

    @property
    def mode(self) -> str:
        with self._lock:
            return self._mode

    @property
    def is_running(self) -> bool:
        with self._lock:
            return self._status == "running" and bool(self._public_url)

    def get_info(self) -> dict:
        with self._lock:
            return {
                "mode": self._mode,
                "status": self._status,
                "message": self._status_message,
                "public_url": self._public_url,
                "error": self._error,
            }

    def _target_binary_path(self) -> str:
        exe_name = "cloudflared.exe" if sys.platform == "win32" else "cloudflared"
        if self._binary_dir:
            return os.path.join(self._binary_dir, exe_name)
        return user_data_path("data", "bin", exe_name)

    def find_binary(self) -> Optional[str]:
        """Locates an existing cloudflared binary in PATH, user data dir, or bundled assets."""
        on_path = shutil.which("cloudflared")
        if on_path and os.path.isfile(on_path):
            return on_path

        exe_name = "cloudflared.exe" if sys.platform == "win32" else "cloudflared"
        candidates = [
            self._target_binary_path(),
            resource_path("assets", "bin", exe_name),
        ]
        for cand in candidates:
            if cand and os.path.isfile(cand) and os.path.getsize(cand) > 1_000_000:
                return cand
        return None

    def ensure_binary(
        self,
        on_status: Optional[Callable[[str], None]] = None,
    ) -> Tuple[Optional[str], Optional[str]]:
        """Finds or downloads the official cloudflared binary atomically."""
        existing = self.find_binary()
        if existing:
            return existing, None

        if sys.platform != "win32":
            return None, "Automatic cloudflared download is currently configured for Windows x64."

        dest_path = self._target_binary_path()
        os.makedirs(os.path.dirname(dest_path), exist_ok=True)
        tmp_path = f"{dest_path}.{os.getpid()}.tmp"

        try:
            if callable(on_status):
                on_status("Downloading Cloudflare Tunnel helper (one-time ~55 MB)...")

            with requests.get(CLOUDFLARED_WIN64_URL, stream=True, timeout=(10, 60), allow_redirects=True) as resp:
                resp.raise_for_status()
                total = int(resp.headers.get("content-length") or 0)
                downloaded = 0
                last_pct = -1
                with open(tmp_path, "wb") as f:
                    for chunk in resp.iter_content(chunk_size=131072):
                        if self._stop_event.is_set():
                            return None, "Tunnel download cancelled."
                        if not chunk:
                            continue
                        f.write(chunk)
                        downloaded += len(chunk)
                        if total > 0 and callable(on_status):
                            pct = int((downloaded * 100) / total)
                            if pct >= last_pct + 10 or pct == 100:
                                last_pct = pct
                                on_status(f"Downloading Cloudflare Tunnel helper ({pct}%)...")

            with open(tmp_path, "rb") as vf:
                magic = vf.read(2)
            if magic != b"MZ" or os.path.getsize(tmp_path) < 5_000_000:
                return None, "Downloaded cloudflared binary failed integrity check."

            os.replace(tmp_path, dest_path)
            logger.info(f"[COMPANION_TUNNEL] Installed cloudflared helper at {dest_path}")
            return dest_path, None
        except Exception as exc:
            logger.warning(f"[COMPANION_TUNNEL] Failed downloading cloudflared: {exc}")
            return None, f"Failed downloading Cloudflare Tunnel helper: {exc}"
        finally:
            if os.path.exists(tmp_path):
                try:
                    os.remove(tmp_path)
                except OSError:
                    pass

    def start_async(
        self,
        local_port: int,
        on_state_changed: Optional[Callable[[], None]] = None,
    ) -> None:
        """Starts the ephemeral HTTPS tunnel asynchronously without blocking the UI thread."""
        self.stop()

        with self._lock:
            self._stop_event.clear()
            self._mode = "quick"
            self._status = "starting"
            self._status_message = "Preparing HTTPS tunnel..."
            self._public_url = None
            self._error = None

        def _notify():
            if callable(on_state_changed):
                try:
                    on_state_changed()
                except Exception:
                    pass

        def _set_state(status: str, message: str = "", url: Optional[str] = None, err: Optional[str] = None):
            with self._lock:
                self._status = status
                self._status_message = message
                if url is not None:
                    self._public_url = url
                self._error = err
            _notify()

        def _worker():
            exe_path, err = self.ensure_binary(
                on_status=lambda msg: _set_state("downloading", msg)
            )
            if self._stop_event.is_set():
                return
            if err or not exe_path:
                _set_state("error", "Tunnel unavailable", err=err or "cloudflared unavailable")
                return

            cmd = [
                exe_path,
                "tunnel",
                "--no-autoupdate",
                "--protocol",
                "http2",
                "--url",
                f"http://127.0.0.1:{int(local_port)}",
            ]
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0
            found_url: Optional[str] = None
            recent_lines = []
            exit_code = None

            for attempt in range(2):
                if self._stop_event.is_set():
                    return
                if attempt > 0:
                    _set_state("starting", "Retrying HTTPS tunnel connection...")
                    if self._stop_event.wait(2.0):
                        return

                _set_state("starting", "Establishing encrypted HTTPS tunnel...")
                try:
                    proc = subprocess.Popen(
                        cmd,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.STDOUT,
                        text=True,
                        encoding="utf-8",
                        errors="replace",
                        creationflags=creationflags,
                    )
                except Exception as exc:
                    if attempt == 0:
                        recent_lines.append(str(exc))
                        continue
                    _set_state("error", "Failed to launch tunnel", err=str(exc))
                    return

                with self._lock:
                    if self._stop_event.is_set():
                        self._terminate_proc(proc)
                        return
                    self._proc = proc

                recent_lines = []
                deadline = time.monotonic() + 25.0
                timed_out = False

                try:
                    assert proc.stdout is not None
                    for raw_line in proc.stdout:
                        if self._stop_event.is_set():
                            break
                        line = raw_line.strip()
                        if line:
                            recent_lines.append(line)
                            if len(recent_lines) > 12:
                                recent_lines.pop(0)
                        match = TRYCLOUDFLARE_RE.search(line)
                        if match and not found_url:
                            found_url = match.group(0).rstrip("/")
                            logger.info(f"[COMPANION_TUNNEL] HTTPS tunnel active: {found_url}")
                            _set_state("running", "Encrypted HTTPS tunnel connected", url=found_url)
                        if not found_url and time.monotonic() > deadline:
                            timed_out = True
                            break
                except Exception as exc:
                    if self._stop_event.is_set():
                        return
                    recent_lines.append(str(exc))

                if self._stop_event.is_set():
                    return

                if timed_out:
                    self._terminate_proc(proc)
                    if attempt == 0:
                        continue
                    _set_state("error", "Timed out waiting for tunnel URL", err="Timed out establishing HTTPS tunnel.")
                    return

                exit_code = proc.poll()
                if found_url:
                    break
                if attempt == 0:
                    self._terminate_proc(proc)
                    continue

            if not self._stop_event.is_set():
                if not found_url:
                    tail = recent_lines[-1] if recent_lines else f"Exit code {exit_code}"
                    _set_state("error", "HTTPS tunnel exited unexpectedly", err=tail)
                else:
                    _set_state("error", "HTTPS tunnel disconnected", url=None, err=f"Tunnel process exited ({exit_code}).")

        t = threading.Thread(target=_worker, daemon=True, name="Soleneth-CompanionTunnel")
        with self._lock:
            self._worker = t
        t.start()
        _notify()

    def start_named_async(
        self,
        token: str,
        public_url: str,
        on_state_changed: Optional[Callable[[], None]] = None,
    ) -> None:
        """
        Starts a persistent Cloudflare Named Tunnel (`cloudflared tunnel run`) passing the
        tunnel token exclusively via the `TUNNEL_TOKEN` environment variable (never argv).
        """
        self.stop()

        clean_token = str(token or "").strip()
        clean_url = str(public_url or "").strip().rstrip("/")

        def _notify():
            if callable(on_state_changed):
                try:
                    on_state_changed()
                except Exception:
                    pass

        def _set_state(status: str, message: str = "", url: Optional[str] = None, err: Optional[str] = None):
            with self._lock:
                self._status = status
                self._status_message = message
                if url is not None:
                    self._public_url = url
                self._error = err
            _notify()

        if not clean_token:
            with self._lock:
                self._mode = "named"
            _set_state("error", "Tunnel token not configured", url=clean_url or None, err="Save a Cloudflare Tunnel Token in Settings.")
            return
        if not clean_url.lower().startswith("https://"):
            with self._lock:
                self._mode = "named"
            _set_state("error", "Static Public URL invalid", url=None, err="Static Public URL must start with https://")
            return

        with self._lock:
            self._stop_event.clear()
            self._reconnect_event.clear()
            self._mode = "named"
            self._status = "starting"
            self._status_message = "Preparing Named Tunnel..."
            self._public_url = clean_url
            self._error = None
            self._named_token = clean_token
            self._named_url = clean_url
            self._on_state_changed = on_state_changed
            self._reconnect_attempts = 0

        def _worker():
            exe_path, err = self.ensure_binary(
                on_status=lambda msg: _set_state("downloading", msg, url=clean_url)
            )
            if self._stop_event.is_set():
                return
            if err or not exe_path:
                _set_state("error", "Named Tunnel unavailable", url=clean_url, err=err or "cloudflared unavailable")
                return

            cmd = [
                exe_path,
                "tunnel",
                "--no-autoupdate",
                "run",
            ]
            child_env = {**os.environ, "TUNNEL_TOKEN": clean_token}
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0
            backoff_sec = self._reconnect_base_delay

            while not self._stop_event.is_set():
                self._reconnect_event.clear()
                attempt_msg = (
                    "Connecting Cloudflare Named Tunnel..."
                    if self._reconnect_attempts == 0
                    else "Reconnecting Cloudflare Named Tunnel..."
                )
                _set_state("starting", attempt_msg, url=clean_url)
                try:
                    proc = subprocess.Popen(
                        cmd,
                        env=child_env,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.STDOUT,
                        text=True,
                        encoding="utf-8",
                        errors="replace",
                        creationflags=creationflags,
                    )
                except Exception as exc:
                    safe_err = str(exc).replace(clean_token, "[REDACTED]")
                    _set_state("error", "Failed to launch Named Tunnel", url=clean_url, err=safe_err)
                    return

                with self._lock:
                    if self._stop_event.is_set():
                        self._terminate_proc(proc)
                        return
                    self._proc = proc

                connected_reported = False
                recent_lines = []
                start_ts = time.monotonic()

                try:
                    if proc.stdout is not None:
                        for raw_line in proc.stdout:
                            if self._stop_event.is_set():
                                break
                            line = raw_line.strip().replace(clean_token, "[REDACTED]")
                            if line:
                                recent_lines.append(line)
                                if len(recent_lines) > 12:
                                    recent_lines.pop(0)
                            lower = line.lower()
                            if not connected_reported and (
                                "registered tunnel connection" in lower
                                or ("connection" in lower and "registered" in lower)
                                or (time.monotonic() - start_ts >= 2.5 and proc.poll() is None)
                            ):
                                connected_reported = True
                                backoff_sec = self._reconnect_base_delay
                                logger.info(f"[COMPANION_TUNNEL] Named Tunnel connected: {clean_url}")
                                _set_state("running", "Cloudflare Named Tunnel connected", url=clean_url)
                    while not self._stop_event.is_set() and proc.poll() is None:
                        if not connected_reported and (time.monotonic() - start_ts >= 2.5):
                            connected_reported = True
                            backoff_sec = self._reconnect_base_delay
                            logger.info(f"[COMPANION_TUNNEL] Named Tunnel connected: {clean_url}")
                            _set_state("running", "Cloudflare Named Tunnel connected", url=clean_url)
                        self._stop_event.wait(0.25)
                except Exception as exc:
                    if not self._stop_event.is_set():
                        safe_err = str(exc).replace(clean_token, "[REDACTED]")
                        logger.warning(f"[COMPANION_TUNNEL] Named Tunnel stream error: {safe_err}")

                with self._lock:
                    if self._proc is proc:
                        self._proc = None

                if self._stop_event.is_set():
                    self._terminate_proc(proc)
                    break

                code = proc.poll()
                if code is None:
                    break

                uptime_sec = time.monotonic() - start_ts
                if connected_reported and uptime_sec >= 15.0:
                    backoff_sec = self._reconnect_base_delay
                self._reconnect_attempts += 1
                tail = recent_lines[-1] if recent_lines else f"Exit code {code}"
                logger.warning(
                    "[COMPANION_TUNNEL] Named Tunnel exited (code=%s, last='%s'); reconnecting in %.1fs...",
                    code,
                    tail,
                    backoff_sec,
                )
                _set_state("starting", "Reconnecting Cloudflare Named Tunnel...", url=clean_url, err=tail)

                if self._stop_event.is_set():
                    break
                woke = self._reconnect_event.wait(timeout=backoff_sec)
                self._reconnect_event.clear()
                if self._stop_event.is_set():
                    break
                if woke:
                    backoff_sec = self._reconnect_base_delay
                else:
                    backoff_sec = min(self._reconnect_max_delay, backoff_sec * 1.8)

        t = threading.Thread(target=_worker, daemon=True, name="Soleneth-CompanionNamedTunnel")
        with self._lock:
            self._worker = t
        t.start()
        _notify()

    @staticmethod
    def _terminate_proc(proc: Optional[subprocess.Popen]) -> None:
        if proc is None:
            return
        try:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=2.0)
                except subprocess.TimeoutExpired:
                    proc.kill()
        except Exception:
            pass

    def notify_system_resume(self) -> bool:
        """
        Called after Windows resumes from sleep/standby. Immediately wakes any pending
        Named Tunnel reconnect backoff or restarts a dead worker without disturbing
        an already-running cloudflared process.
        """
        with self._lock:
            if self._stop_event.is_set() or self._mode != "named":
                return False
            proc = self._proc
            if proc is not None and proc.poll() is None:
                return False
            worker = self._worker
            tok = self._named_token
            url = self._named_url
            cb = self._on_state_changed
            if worker is not None and worker.is_alive():
                self._reconnect_event.set()
                logger.info("[COMPANION_TUNNEL] System resume detected; waking Named Tunnel reconnect immediately.")
                return True

        if tok and url:
            logger.info("[COMPANION_TUNNEL] System resume detected; relaunching Named Tunnel worker.")
            self.start_named_async(tok, url, on_state_changed=cb)
            return True
        return False

    def stop(self) -> None:
        """Stops any active cloudflared subprocess and resets state cleanly."""
        self._stop_event.set()
        self._reconnect_event.set()
        with self._lock:
            proc = self._proc
            self._proc = None
            worker = self._worker
            self._worker = None
            self._public_url = None
            self._error = None
            self._status = "stopped"
            self._status_message = ""
            self._named_token = None
            self._named_url = None
            self._on_state_changed = None
            self._reconnect_attempts = 0

        self._terminate_proc(proc)
        if worker is not None and worker.is_alive() and worker is not threading.current_thread():
            worker.join(timeout=2.0)
