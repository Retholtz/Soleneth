"""
Soleneth - Optional LAN Companion Deck Server (aiohttp)
Serves the mobile-first Browser PWA, REST snapshot/action endpoints, and real-time
WebSocket fan-out over local Wi-Fi when enabled in Settings.
"""

import asyncio
import base64
import hashlib
import hmac
import io
import json
import os
import re
import secrets
import shutil
import socket
import struct
import subprocess
import threading
import time
import wave
from typing import Any, Callable, Dict, Optional, Set, Tuple
from urllib.parse import quote

import numpy as np
from aiohttp import WSCloseCode, WSMsgType, web

from core.logger import get_logger
from core.paths import resource_path

logger = get_logger("CompanionServer")

COMPANION_COOKIE_NAME = "soleneth_companion_session"
COMPANION_PENDING_2FA_COOKIE = "soleneth_companion_pending_2fa"
COMPANION_UI_VERSION = 23
NO_CACHE_HEADERS = {
    "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
    "Pragma": "no-cache",
    "Expires": "0",
}
LOCKOUT_MAX_FAILURES = 5
LOCKOUT_DURATION_SEC = 900
PENDING_2FA_TTL_SEC = 120
VALID_SESSION_TTL_HOURS = (6, 12, 24, 168, 720)
MAX_VOICE_BYTES = 5 * 1024 * 1024
MAX_VOICE_SECONDS = 30.5

ALLOWED_ACTIONS = frozenset(
    {
        "set_active_plotter_route",
        "copy_next_system",
        "skip_plotter_hop",
        "clear_plotter_route",
        "refresh_snapshot",
        "trigger_macro",
        "trigger_bind",
        "toggle_chitchat",
        "get_chatter_settings",
        "update_chatter_settings",
        "sync_document_to_drive",
        "extension_action",
        "preview_game_module",
        "exit_game_preview",
        "media_control",
        "media_refresh",
        "cycle_hud_mode",
        "cycle_hud_tab",
    }
)
DEBOUNCED_EVENTS = frozenset(
    {
        "game_telemetry_update",
        "ed_plotter_update",
        "project_update",
    }
)
DEBOUNCE_WINDOW_SEC = 0.5


# ------------------------------------------------------------------
# RFC 6238 TOTP & Audio Normalization Helpers
# ------------------------------------------------------------------

def generate_totp_secret() -> str:
    """Generates a 160-bit Base32 TOTP secret without padding."""
    return base64.b32encode(secrets.token_bytes(20)).decode("ascii").rstrip("=")


def build_totp_uri(secret: str, device_name: str, issuer: str = "Soleneth") -> str:
    """Builds a standard otpauth:// URI compatible with Google Authenticator."""
    clean_issuer = str(issuer or "Soleneth").strip() or "Soleneth"
    clean_dev = str(device_name or "PC").strip() or "PC"
    label = f"{quote(clean_issuer, safe='')}:{quote(clean_dev, safe='')}"
    return (
        f"otpauth://totp/{label}"
        f"?secret={quote(str(secret or '').strip().upper(), safe='')}"
        f"&issuer={quote(clean_issuer, safe='')}"
    )


def compute_totp(
    secret: str,
    for_time: Optional[float] = None,
    period: int = 30,
    digits: int = 6,
) -> Tuple[str, int]:
    """Computes an RFC 6238 TOTP code and time-step index using SHA-1."""
    clean_secret = "".join(ch for ch in str(secret or "").upper() if ch not in (" ", "-"))
    if not clean_secret:
        raise ValueError("Empty TOTP secret")
    pad_len = (-len(clean_secret)) % 8
    padded = clean_secret + ("=" * pad_len)
    key = base64.b32decode(padded, casefold=True)
    ts = time.time() if for_time is None else float(for_time)
    step = int(ts // int(period))
    msg = struct.pack(">Q", step)
    digest = hmac.new(key, msg, hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    binary = struct.unpack(">I", digest[offset:offset + 4])[0] & 0x7FFFFFFF
    code_int = binary % (10 ** int(digits))
    return f"{code_int:0{int(digits)}d}", step


def verify_totp_code(
    secret: str,
    code: str,
    for_time: Optional[float] = None,
    valid_window: int = 1,
    last_accepted_step: Optional[int] = None,
    period: int = 30,
) -> Tuple[bool, Optional[int]]:
    """
    Verifies a 6-digit RFC 6238 TOTP code within +/- valid_window time-steps,
    enforcing replay protection against last_accepted_step.
    """
    clean_code = "".join(ch for ch in str(code or "") if not ch.isspace())
    if len(clean_code) != 6 or not clean_code.isdigit() or not str(secret or "").strip():
        return False, None
    ts = time.time() if for_time is None else float(for_time)
    base_step = int(ts // int(period))
    for offset in range(-int(valid_window), int(valid_window) + 1):
        step_time = (base_step + offset) * int(period)
        try:
            expected_code, step = compute_totp(secret, for_time=step_time, period=period, digits=6)
        except Exception:
            return False, None
        if hmac.compare_digest(clean_code, expected_code):
            if last_accepted_step is not None and step <= int(last_accepted_step):
                return False, None
            return True, step
    return False, None


def _pcm_to_wav_16k_mono(samples: np.ndarray, src_rate: int, nchannels: int) -> bytes:
    """Converts PCM float/int samples from src_rate/nchannels into 16 kHz, 16-bit mono WAV bytes."""
    if src_rate <= 0 or nchannels <= 0:
        raise ValueError("Invalid audio sample rate or channel count")
    arr = np.asarray(samples, dtype=np.float32)
    if nchannels > 1:
        usable = (len(arr) // nchannels) * nchannels
        arr = arr[:usable].reshape(-1, nchannels).mean(axis=1)
    if len(arr) == 0:
        raise ValueError("Empty audio frames")
    duration_sec = len(arr) / float(src_rate)
    if duration_sec > MAX_VOICE_SECONDS:
        raise ValueError("Audio exceeds 30 second limit")

    if int(src_rate) != 16000:
        target_len = max(1, int(round(len(arr) * (16000.0 / float(src_rate)))))
        x_old = np.linspace(0.0, 1.0, num=len(arr), endpoint=False)
        x_new = np.linspace(0.0, 1.0, num=target_len, endpoint=False)
        arr = np.interp(x_new, x_old, arr).astype(np.float32)

    pcm_i16 = np.clip(np.round(arr), -32768.0, 32767.0).astype("<i2")
    out_buf = io.BytesIO()
    with wave.open(out_buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(16000)
        wf.writeframes(pcm_i16.tobytes())
    return out_buf.getvalue()


def normalize_audio_to_16k_mono_wav(raw_bytes: bytes, content_type: str = "") -> bytes:
    """
    Decodes an incoming WAV, WebM, or MP4/AAC audio payload and normalizes it
    to 16 kHz, 16-bit signed mono RIFF WAV bytes.
    """
    if not raw_bytes:
        raise ValueError("Empty audio payload")
    if len(raw_bytes) > MAX_VOICE_BYTES:
        raise ValueError("Audio exceeds 5 MB limit")

    # 1. Native RIFF/WAVE decoding (supports 8, 16, 24, 32-bit PCM)
    if len(raw_bytes) >= 12 and raw_bytes[:4] == b"RIFF" and raw_bytes[8:12] == b"WAVE":
        try:
            with wave.open(io.BytesIO(raw_bytes), "rb") as wf:
                nchannels = wf.getnchannels()
                sampwidth = wf.getsampwidth()
                framerate = wf.getframerate()
                nframes = wf.getnframes()
                frames = wf.readframes(nframes)
            if sampwidth == 1:
                arr_u8 = np.frombuffer(frames, dtype=np.uint8).astype(np.float32)
                samples = (arr_u8 - 128.0) * 256.0
            elif sampwidth == 2:
                samples = np.frombuffer(frames, dtype="<i2").astype(np.float32)
            elif sampwidth == 3:
                raw_u8 = np.frombuffer(frames, dtype=np.uint8)
                usable = (len(raw_u8) // 3) * 3
                triplets = raw_u8[:usable].reshape(-1, 3).astype(np.int32)
                vals = triplets[:, 0] | (triplets[:, 1] << 8) | (triplets[:, 2] << 16)
                vals = np.where(vals & 0x800000, vals - 0x1000000, vals)
                samples = (vals / 256.0).astype(np.float32)
            elif sampwidth == 4:
                samples = (np.frombuffer(frames, dtype="<i4").astype(np.float64) / 65536.0).astype(np.float32)
            else:
                raise ValueError(f"Unsupported WAV sample width: {sampwidth}")
            return _pcm_to_wav_16k_mono(samples, framerate, nchannels)
        except wave.Error as exc:
            raise ValueError(f"Invalid WAV audio: {exc}") from exc

    # 2. miniaudio decoding (mp3/flac/vorbis/wav)
    try:
        import miniaudio  # type: ignore

        decoded = miniaudio.decode(
            raw_bytes,
            output_format=miniaudio.SampleFormat.SIGNED16,
            nchannels=1,
            sample_rate=16000,
        )
        samples = np.frombuffer(decoded.samples, dtype=np.int16).astype(np.float32)
        return _pcm_to_wav_16k_mono(samples, int(decoded.sample_rate or 16000), int(decoded.nchannels or 1))
    except ValueError:
        raise
    except Exception:
        pass

    # 3. soundfile / audio_codec decoding (opus/ogg/mp3/flac/wav without requiring ffmpeg)
    try:
        from core.audio_codec import decode_audio_bytes_to_pcm16

        pcm_16k = decode_audio_bytes_to_pcm16(raw_bytes, target_sample_rate=16000)
        if pcm_16k and len(pcm_16k) >= 2:
            samples = np.frombuffer(pcm_16k, dtype="<i2").astype(np.float32)
            return _pcm_to_wav_16k_mono(samples, 16000, 1)
    except Exception:
        pass

    # 4. ffmpeg subprocess fallback for WebM/AAC/MP4 when available
    ffmpeg_bin = shutil.which("ffmpeg")
    if ffmpeg_bin:
        try:
            proc = subprocess.run(
                [
                    ffmpeg_bin,
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-i",
                    "pipe:0",
                    "-ac",
                    "1",
                    "-ar",
                    "16000",
                    "-sample_fmt",
                    "s16",
                    "-t",
                    "30",
                    "-f",
                    "wav",
                    "pipe:1",
                ],
                input=raw_bytes,
                capture_output=True,
                timeout=10.0,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            if proc.returncode == 0 and proc.stdout and len(proc.stdout) > 44:
                return normalize_audio_to_16k_mono_wav(proc.stdout, "audio/wav")
        except Exception:
            pass

    raise ValueError("Unsupported audio format. Send WAV, WebM, or MP4 audio.")


def detect_lan_ipv4() -> str:
    """
    Detects the host PC's primary LAN IPv4 address using a non-transmitting
    outbound UDP socket probe to 8.8.8.8:80. Falls back to 127.0.0.1.
    """
    sock = None
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.settimeout(0.5)
        sock.connect(("8.8.8.8", 80))
        ip = sock.getsockname()[0]
        if ip and not ip.startswith("127."):
            return ip
        return ip or "127.0.0.1"
    except OSError:
        return "127.0.0.1"
    finally:
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass


class CompanionServer:
    """Lightweight background aiohttp HTTP + WebSocket server for the LAN Companion Deck."""

    def __init__(
        self,
        snapshot_provider: Callable[[], Dict[str, Any]],
        action_handler: Callable[[str, Dict[str, Any]], Dict[str, Any]],
        pin: str,
        session_token: str,
        static_dir: Optional[str] = None,
        assets_dir: Optional[str] = None,
        on_client_count_changed: Optional[Callable[[int], None]] = None,
        session_ttl_hours: int = 168,
        totp_enabled: bool = False,
        totp_secret: Optional[str] = None,
        text_command_handler: Optional[Callable[[str], Dict[str, Any]]] = None,
        voice_command_handler: Optional[Callable[[bytes], Dict[str, Any]]] = None,
        on_sessions_changed: Optional[Callable[[int], None]] = None,
        stop_playback_handler: Optional[Callable[[], None]] = None,
        documents_list_handler: Optional[Callable[[str, str], Dict[str, Any]]] = None,
        document_content_handler: Optional[Callable[[str, str], Dict[str, Any]]] = None,
        sessions_store: Any = None,
        time_fn: Callable[[], float] = time.time,
        context_provider: Optional[Callable[[], Dict[str, Any]]] = None,
        mode_switch_handler: Optional[Callable[[str, Dict[str, Any]], Dict[str, Any]]] = None,
        module_manager: Any = None,
        read_aloud_handler: Optional[Callable[[str, str], Dict[str, Any]]] = None,
    ):
        self._snapshot_provider = snapshot_provider
        self._action_handler = action_handler
        self._pin = str(pin or "")
        self._session_token = str(session_token or "")
        self._static_dir = static_dir or resource_path("ui", "static")
        self._assets_dir = assets_dir or resource_path("assets")
        self._on_client_count_changed = on_client_count_changed
        self._text_command_handler = text_command_handler
        self._voice_command_handler = voice_command_handler
        self._on_sessions_changed = on_sessions_changed
        self._stop_playback_handler = stop_playback_handler
        self._documents_list_handler = documents_list_handler
        self._document_content_handler = document_content_handler
        self._sessions_store = sessions_store
        self._time_fn = time_fn
        self._context_provider = context_provider
        self._mode_switch_handler = mode_switch_handler
        self._module_manager = module_manager
        self._read_aloud_handler = read_aloud_handler
        self._preview_module_id: Optional[str] = None
        self._live_game_active: bool = False

        self._lifecycle_lock = threading.RLock()
        self._auth_lock = threading.RLock()
        self._tts_lock = threading.RLock()

        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._thread: Optional[threading.Thread] = None
        self._runner: Optional[web.AppRunner] = None
        self._site: Optional[web.TCPSite] = None
        self._clients: Set[web.WebSocketResponse] = set()
        self._phone_tts_clients: Set[web.WebSocketResponse] = set()
        self._debounce_handles: Dict[str, asyncio.TimerHandle] = {}
        self._debounce_payloads: Dict[str, Dict[str, Any]] = {}
        self._last_debounced_sent: Dict[str, float] = {}

        self._running = False
        self._host = "0.0.0.0"
        self._bound_port: Optional[int] = None

        try:
            ttl_val = int(session_ttl_hours)
        except (TypeError, ValueError):
            ttl_val = 168
        self._session_ttl_hours = ttl_val if ttl_val in VALID_SESSION_TTL_HOURS else 168
        self._totp_enabled = bool(totp_enabled and totp_secret)
        self._totp_secret: Optional[str] = str(totp_secret or "").strip() or None
        self._last_totp_step: Optional[int] = None

        self._sessions: Dict[str, Dict[str, Any]] = {}
        self._pending_2fa: Dict[str, Dict[str, Any]] = {}
        self._auth_failures: Dict[str, Dict[str, Any]] = {}
        self._load_persisted_sessions()

    @property
    def is_running(self) -> bool:
        with self._lifecycle_lock:
            return self._running

    @property
    def connected_count(self) -> int:
        return len(self._clients)

    @property
    def active_session_count(self) -> int:
        with self._auth_lock:
            self._prune_expired_sessions()
            return len(self._sessions)

    @property
    def bound_port(self) -> Optional[int]:
        with self._lifecycle_lock:
            return self._bound_port

    @property
    def host(self) -> str:
        with self._lifecycle_lock:
            return self._host

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def start(self, port: int = 8765, host: str = "0.0.0.0") -> Tuple[bool, Optional[str]]:
        """Starts the companion server on a dedicated background thread/event loop."""
        with self._lifecycle_lock:
            if self._running:
                return True, None

            ready_evt = threading.Event()
            start_error: Dict[str, Optional[str]] = {"err": None}
            bound_info: Dict[str, Optional[int]] = {"port": None}

            loop = asyncio.new_event_loop()
            self._loop = loop
            self._host = host

            async def _boot():
                app = self._build_app()
                runner = web.AppRunner(app, access_log=None)
                await runner.setup()
                site = web.TCPSite(runner, host, int(port), reuse_address=True)
                await site.start()
                self._runner = runner
                self._site = site
                actual_port = int(port)
                if site._server and site._server.sockets:
                    actual_port = int(site._server.sockets[0].getsockname()[1])
                bound_info["port"] = actual_port

            def _thread_main():
                asyncio.set_event_loop(loop)
                try:
                    loop.run_until_complete(_boot())
                except Exception as exc:
                    start_error["err"] = str(exc)
                    ready_evt.set()
                    try:
                        loop.close()
                    except Exception:
                        pass
                    return

                with self._lifecycle_lock:
                    self._bound_port = bound_info["port"]
                    self._running = True
                ready_evt.set()

                try:
                    loop.run_forever()
                finally:
                    try:
                        pending = asyncio.all_tasks(loop)
                        for task in pending:
                            task.cancel()
                        if pending:
                            loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
                    except Exception:
                        pass
                    try:
                        loop.close()
                    except Exception:
                        pass

            thread = threading.Thread(
                target=_thread_main,
                daemon=True,
                name="Soleneth-CompanionServer",
            )
            self._thread = thread
            thread.start()

        if not ready_evt.wait(timeout=5.0):
            self.stop()
            return False, "Timed out starting LAN Companion server."

        if start_error["err"]:
            with self._lifecycle_lock:
                self._running = False
                self._loop = None
                self._thread = None
                self._runner = None
                self._site = None
                self._bound_port = None
            return False, start_error["err"]

        lan_ip = detect_lan_ipv4()
        logger.info(
            f"[COMPANION] LAN Companion server listening on {host}:{self._bound_port} "
            f"(LAN URL host: http://{lan_ip}:{self._bound_port}/companion)"
        )
        return True, None

    def stop(self) -> None:
        """Cleanly closes active WebSockets, stops the server, and releases the bound port."""
        with self._lifecycle_lock:
            loop = self._loop
            thread = self._thread
            runner = self._runner
            was_running = self._running
            self._running = False
            self._bound_port = None

        if loop is not None and not loop.is_closed():
            done_evt = threading.Event()

            async def _shutdown():
                try:
                    # Cancel pending debounce timers
                    for handle in list(self._debounce_handles.values()):
                        try:
                            handle.cancel()
                        except Exception:
                            pass
                    self._debounce_handles.clear()
                    self._debounce_payloads.clear()
                    self._last_debounced_sent.clear()

                    # Close every open WebSocket BEFORE runner.cleanup() so cleanup never hangs
                    self._clear_all_phone_tts()
                    clients = list(self._clients)
                    self._clients.clear()
                    for ws in clients:
                        try:
                            if not ws.closed:
                                await ws.close(code=WSCloseCode.GOING_AWAY, message=b"Server stopped")
                        except Exception:
                            pass

                    if runner is not None:
                        try:
                            await asyncio.wait_for(runner.cleanup(), timeout=2.5)
                        except Exception:
                            pass
                finally:
                    done_evt.set()
                    loop.stop()

            try:
                loop.call_soon_threadsafe(lambda: asyncio.ensure_future(_shutdown()))
                done_evt.wait(timeout=3.5)
            except RuntimeError:
                pass

        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=3.0)

        with self._lifecycle_lock:
            self._loop = None
            self._thread = None
            self._runner = None
            self._site = None

        if was_running:
            self._notify_client_count(0)
            logger.info("[COMPANION] LAN Companion server stopped.")

    def _drop_all_ws_clients(self, close_reason: bytes = b"Session terminated") -> None:
        """Closes every active Companion WebSocket connection on the server event loop."""
        self._clear_all_phone_tts()
        loop = self._loop
        if self.is_running and loop is not None and not loop.is_closed():
            async def _drop():
                clients = list(self._clients)
                self._clients.clear()
                for ws in clients:
                    try:
                        if not ws.closed:
                            await ws.close(code=WSCloseCode.POLICY_VIOLATION, message=close_reason)
                    except Exception:
                        pass
                self._notify_client_count(0)

            try:
                loop.call_soon_threadsafe(lambda: asyncio.ensure_future(_drop()))
            except RuntimeError:
                pass

    # ------------------------------------------------------------------
    # Phone-Side TTS Audio Routing & Binary Streaming
    # ------------------------------------------------------------------

    def has_active_phone_tts(self) -> bool:
        """Returns True when the server is running and >=1 WS client has phone TTS active."""
        if not self._running:
            return False
        with self._tts_lock:
            return len(self._phone_tts_clients) > 0

    def _clear_phone_tts_client(self, ws: web.WebSocketResponse) -> None:
        with self._tts_lock:
            self._phone_tts_clients.discard(ws)

    def _clear_all_phone_tts(self) -> None:
        with self._tts_lock:
            self._phone_tts_clients.clear()

    def stream_tts_pcm(self, pcm_bytes: bytes) -> bool:
        """Non-blockingly streams a 16-bit PCM chunk as binary WebSocket frames to opted-in phones."""
        if not pcm_bytes or not self._running:
            return False
        with self._tts_lock:
            if not self._phone_tts_clients:
                return False
        loop = self._loop
        if loop is None or loop.is_closed():
            return False
        try:
            loop.call_soon_threadsafe(
                lambda data=pcm_bytes: asyncio.ensure_future(self._send_bytes_to_phone_tts(data))
            )
            return True
        except RuntimeError:
            return False

    async def _send_bytes_to_phone_tts(self, pcm_bytes: bytes) -> None:
        with self._tts_lock:
            targets = list(self._phone_tts_clients)
        if not targets:
            return
        stale: list[web.WebSocketResponse] = []
        for ws in targets:
            if ws.closed:
                stale.append(ws)
                continue
            try:
                await ws.send_bytes(pcm_bytes)
            except Exception:
                stale.append(ws)
        if stale:
            with self._tts_lock:
                for ws in stale:
                    self._phone_tts_clients.discard(ws)
            for ws in stale:
                self._clients.discard(ws)
            self._notify_client_count(len(self._clients))

    def broadcast_tts_control(
        self,
        event_type: str,
        all_clients: bool = False,
        **fields: Any,
    ) -> None:
        """Broadcasts top-level TTS control JSON frames (tts_start / tts_end / tts_flush)."""
        if not self._running or not self._clients:
            return
        loop = self._loop
        if loop is None or loop.is_closed():
            return
        payload = {"type": event_type, **fields}
        message = json.dumps(payload, default=str)
        try:
            loop.call_soon_threadsafe(
                lambda msg=message, all_c=all_clients: asyncio.ensure_future(
                    self._send_tts_control(msg, all_c)
                )
            )
        except RuntimeError:
            pass

    async def _send_tts_control(self, message: str, all_clients: bool) -> None:
        if all_clients:
            await self._send_to_all(message)
            return
        with self._tts_lock:
            targets = list(self._phone_tts_clients)
        stale: list[web.WebSocketResponse] = []
        for ws in targets:
            if ws.closed:
                stale.append(ws)
                continue
            try:
                await ws.send_str(message)
            except Exception:
                stale.append(ws)
        if stale:
            with self._tts_lock:
                for ws in stale:
                    self._phone_tts_clients.discard(ws)
            for ws in stale:
                self._clients.discard(ws)
            self._notify_client_count(len(self._clients))

    def _notify_sessions_changed(self, count: int) -> None:
        cb = self._on_sessions_changed
        if callable(cb):
            try:
                cb(int(count))
            except Exception:
                pass

    def update_session_ttl(self, hours: int) -> None:
        try:
            ttl = int(hours)
        except (TypeError, ValueError):
            ttl = 168
        with self._auth_lock:
            self._session_ttl_hours = ttl if ttl in VALID_SESSION_TTL_HOURS else 168

    def update_totp(
        self,
        enabled: bool,
        secret: Optional[str],
        initial_last_step: Optional[int] = None,
    ) -> None:
        with self._auth_lock:
            clean_secret = str(secret or "").strip() or None
            self._totp_enabled = bool(enabled and clean_secret)
            self._totp_secret = clean_secret if self._totp_enabled else None
            self._last_totp_step = initial_last_step

    def _load_persisted_sessions(self) -> None:
        store = getattr(self, "_sessions_store", None)
        if store is None or not callable(getattr(store, "get_secret", None)):
            return
        try:
            raw = store.get_secret("companion_sessions")
            if not raw:
                return
            data = json.loads(raw)
            if not isinstance(data, dict):
                return
            now = self._time_fn()
            restored: Dict[str, Dict[str, Any]] = {}
            for sid, rec in data.items():
                if isinstance(sid, str) and isinstance(rec, dict) and float(rec.get("expires_at", 0.0)) > now:
                    restored[sid] = rec
            with self._auth_lock:
                self._sessions = restored
                if len(restored) != len(data):
                    self._persist_sessions_locked()
        except Exception as exc:
            logger.debug(f"[COMPANION] Could not restore persisted sessions: {exc}")

    def _persist_sessions_locked(self) -> None:
        store = getattr(self, "_sessions_store", None)
        if store is None:
            return
        try:
            if self._sessions:
                if callable(getattr(store, "save_secret", None)):
                    store.save_secret("companion_sessions", json.dumps(self._sessions))
            elif callable(getattr(store, "delete_secret", None)):
                store.delete_secret("companion_sessions")
        except Exception as exc:
            logger.debug(f"[COMPANION] Could not persist sessions: {exc}")

    def revoke_all_sessions(self) -> int:
        """Clears all active and pending sessions and closes active WebSockets immediately."""
        with self._auth_lock:
            revoked = len(self._sessions)
            self._sessions.clear()
            self._pending_2fa.clear()
            self._persist_sessions_locked()
        self._drop_all_ws_clients(b"Sessions revoked")
        self._notify_sessions_changed(0)
        return revoked

    def update_auth(self, pin: str, session_token: str, disconnect_existing: bool = True) -> None:
        """Atomically updates PIN and session token, optionally disconnecting existing clients."""
        with self._auth_lock:
            self._pin = str(pin or "")
            self._session_token = str(session_token or "")
            if disconnect_existing:
                self._sessions.clear()
                self._pending_2fa.clear()
                self._persist_sessions_locked()

        if disconnect_existing:
            self._drop_all_ws_clients(b"Auth regenerated")
            self._notify_sessions_changed(0)

    # ------------------------------------------------------------------
    # Broadcast & Debounce
    # ------------------------------------------------------------------

    def broadcast(self, event_type: str, data: Any) -> None:
        """
        Thread-safe, non-blocking fan-out to connected WebSocket clients.
        Does zero work when the server is stopped or no phones are connected.
        """
        if not self._running or not self._clients:
            return
        loop = self._loop
        if loop is None or loop.is_closed():
            return

        payload_data = data if data is not None else {}
        if event_type in DEBOUNCED_EVENTS:
            try:
                loop.call_soon_threadsafe(self._schedule_debounced, event_type, payload_data)
            except RuntimeError:
                pass
            return

        message = json.dumps({"type": event_type, "data": payload_data}, default=str)
        try:
            loop.call_soon_threadsafe(lambda: asyncio.ensure_future(self._send_to_all(message)))
        except RuntimeError:
            pass

    def _schedule_debounced(self, event_type: str, data: Any) -> None:
        if not self._running or not self._clients or self._loop is None:
            return

        now = time.monotonic()
        last_sent = self._last_debounced_sent.get(event_type, 0.0)
        elapsed = now - last_sent

        if elapsed >= DEBOUNCE_WINDOW_SEC and event_type not in self._debounce_handles:
            self._last_debounced_sent[event_type] = now
            message = json.dumps({"type": event_type, "data": data}, default=str)
            asyncio.ensure_future(self._send_to_all(message))
            return

        self._debounce_payloads[event_type] = data
        if event_type in self._debounce_handles:
            return

        delay = max(0.05, DEBOUNCE_WINDOW_SEC - elapsed)

        def _flush():
            self._debounce_handles.pop(event_type, None)
            latest = self._debounce_payloads.pop(event_type, None)
            if latest is None or not self._running or not self._clients:
                return
            self._last_debounced_sent[event_type] = time.monotonic()
            msg = json.dumps({"type": event_type, "data": latest}, default=str)
            asyncio.ensure_future(self._send_to_all(msg))

        self._debounce_handles[event_type] = self._loop.call_later(delay, _flush)

    async def _send_to_all(self, message: str) -> None:
        if not self._clients:
            return
        stale: list[web.WebSocketResponse] = []
        for ws in list(self._clients):
            if ws.closed:
                stale.append(ws)
                continue
            try:
                await ws.send_str(message)
            except Exception:
                stale.append(ws)
        if stale:
            for ws in stale:
                self._clients.discard(ws)
            self._notify_client_count(len(self._clients))

    def _notify_client_count(self, count: int) -> None:
        cb = self._on_client_count_changed
        if callable(cb):
            try:
                cb(int(count))
            except Exception:
                pass

    # ------------------------------------------------------------------
    # Authentication, Lockout & Session Helpers
    # ------------------------------------------------------------------

    def _verify_token(self, candidate: Optional[str]) -> bool:
        if not candidate:
            return False
        with self._auth_lock:
            expected = self._session_token
        if not expected:
            return False
        return hmac.compare_digest(str(candidate), expected)

    def _verify_pin(self, candidate: Optional[str]) -> bool:
        if not candidate:
            return False
        with self._auth_lock:
            expected = self._pin
        if not expected:
            return False
        return hmac.compare_digest(str(candidate).strip(), expected)

    def _prune_expired_sessions(self) -> None:
        now = self._time_fn()
        changed = False
        for sid in list(self._sessions.keys()):
            if float(self._sessions[sid].get("expires_at", 0.0)) <= now:
                self._sessions.pop(sid, None)
                changed = True
        for pid in list(self._pending_2fa.keys()):
            if float(self._pending_2fa[pid].get("expires_at", 0.0)) <= now:
                self._pending_2fa.pop(pid, None)
        if changed:
            self._persist_sessions_locked()
            self._notify_sessions_changed(len(self._sessions))

    def _get_lockout_remaining(self, client_ip: str) -> int:
        now = self._time_fn()
        with self._auth_lock:
            rec = self._auth_failures.get(client_ip)
            if not rec:
                return 0
            locked_until = float(rec.get("locked_until", 0.0))
            if locked_until > now:
                return max(1, int(locked_until - now))
            if locked_until > 0.0:
                # Lockout window expired cleanly
                self._auth_failures.pop(client_ip, None)
            return 0

    def _record_auth_failure(self, client_ip: str) -> int:
        now = self._time_fn()
        with self._auth_lock:
            rec = self._auth_failures.get(client_ip)
            if not rec or (rec.get("locked_until", 0.0) and float(rec["locked_until"]) <= now):
                rec = {"count": 0, "locked_until": 0.0}
            rec["count"] = int(rec.get("count", 0)) + 1
            if rec["count"] >= LOCKOUT_MAX_FAILURES:
                rec["locked_until"] = now + float(LOCKOUT_DURATION_SEC)
                self._auth_failures[client_ip] = rec
                return LOCKOUT_DURATION_SEC
            self._auth_failures[client_ip] = rec
            return 0

    def _clear_auth_failures(self, client_ip: str) -> None:
        with self._auth_lock:
            self._auth_failures.pop(client_ip, None)

    def _create_session(self, request: Optional[web.Request] = None) -> Tuple[str, int]:
        now = self._time_fn()
        sid = secrets.token_urlsafe(32)
        with self._auth_lock:
            ttl_sec = int(self._session_ttl_hours) * 3600
            self._prune_expired_sessions()
            self._sessions[sid] = {
                "created_at": now,
                "expires_at": now + float(ttl_sec),
                "ip": self._get_client_ip(request) if request is not None else "unknown",
                "user_agent": str(request.headers.get("User-Agent", ""))[:180] if request is not None else "",
            }
            self._persist_sessions_locked()
            count = len(self._sessions)
        self._notify_sessions_changed(count)
        return sid, ttl_sec

    def _create_pending_2fa(self, request: Optional[web.Request] = None) -> str:
        now = self._time_fn()
        pid = secrets.token_urlsafe(24)
        with self._auth_lock:
            self._prune_expired_sessions()
            self._pending_2fa[pid] = {
                "created_at": now,
                "expires_at": now + float(PENDING_2FA_TTL_SEC),
                "ip": self._get_client_ip(request) if request is not None else "unknown",
                "user_agent": str(request.headers.get("User-Agent", ""))[:180] if request is not None else "",
            }
        return pid

    def _is_valid_session_id(self, sid: Optional[str]) -> bool:
        if not sid:
            return False
        now = self._time_fn()
        with self._auth_lock:
            self._prune_expired_sessions()
            rec = self._sessions.get(str(sid))
            return bool(rec and float(rec.get("expires_at", 0.0)) > now)

    def _is_valid_pending_2fa(self, pid: Optional[str]) -> bool:
        if not pid:
            return False
        now = self._time_fn()
        with self._auth_lock:
            self._prune_expired_sessions()
            rec = self._pending_2fa.get(str(pid))
            return bool(rec and float(rec.get("expires_at", 0.0)) > now)

    def _is_authenticated(self, request: web.Request) -> bool:
        # 1. Server-side opaque session cookie
        if self._is_valid_session_id(request.cookies.get(COMPANION_COOKIE_NAME)):
            return True
        # 2. Direct token access ONLY permitted when TOTP 2FA is disabled
        with self._auth_lock:
            totp_on = self._totp_enabled
        if not totp_on:
            if self._verify_token(request.query.get("token")):
                return True
            if self._verify_token(request.headers.get("X-Companion-Token")):
                return True
            auth_hdr = request.headers.get("Authorization", "")
            if auth_hdr.startswith("Bearer "):
                if self._verify_token(auth_hdr[7:].strip()):
                    return True
        return False

    @staticmethod
    def _get_client_ip(request: web.Request) -> str:
        cf_ip = request.headers.get("CF-Connecting-IP")
        if cf_ip:
            return cf_ip.strip()
        xff = request.headers.get("X-Forwarded-For")
        if xff:
            return xff.split(",")[0].strip()
        return str(request.remote or "unknown")

    @staticmethod
    def _is_https_request(request: Optional[web.Request]) -> bool:
        if request is None:
            return False
        if request.scheme == "https":
            return True
        proto = request.headers.get("X-Forwarded-Proto", "").split(",")[0].strip().lower()
        if proto == "https":
            return True
        cf_visitor = request.headers.get("CF-Visitor", "").lower()
        return "https" in cf_visitor

    def _set_session_cookie(
        self,
        response: web.StreamResponse,
        session_id: str,
        ttl_sec: int,
        request: Optional[web.Request] = None,
    ) -> None:
        response.set_cookie(
            COMPANION_COOKIE_NAME,
            session_id,
            httponly=True,
            secure=self._is_https_request(request),
            samesite="Lax",
            path="/",
            max_age=ttl_sec,
        )

    def _set_pending_2fa_cookie(
        self,
        response: web.StreamResponse,
        pending_id: str,
        request: Optional[web.Request] = None,
    ) -> None:
        response.set_cookie(
            COMPANION_PENDING_2FA_COOKIE,
            pending_id,
            httponly=True,
            secure=self._is_https_request(request),
            samesite="Lax",
            path="/",
            max_age=PENDING_2FA_TTL_SEC,
        )

    # ------------------------------------------------------------------
    # App & Routes
    # ------------------------------------------------------------------

    def _build_app(self) -> web.Application:
        app = web.Application(client_max_size=MAX_VOICE_BYTES + 512 * 1024)
        app.router.add_get("/", self._handle_root_redirect)
        app.router.add_get("/companion", self._handle_companion_html)
        app.router.add_get("/companion/", self._handle_companion_html)
        app.router.add_get("/companion/companion.css", self._handle_companion_css)
        app.router.add_get("/companion/companion.js", self._handle_companion_js)
        app.router.add_get("/companion/manifest.json", self._handle_manifest)
        app.router.add_get("/companion/sw.js", self._handle_service_worker)
        app.router.add_get("/companion/icon.png", self._handle_icon)
        app.router.add_get("/companion/icon-192.png", self._handle_icon_192)
        app.router.add_get("/companion/icon-512.png", self._handle_icon_512)
        app.router.add_post("/api/companion/auth", self._handle_auth)
        app.router.add_get("/api/companion/snapshot", self._handle_snapshot)
        app.router.add_post("/api/companion/action", self._handle_action)
        app.router.add_get("/api/companion/documents", self._handle_documents_list)
        app.router.add_get("/api/companion/documents/content", self._handle_document_content)
        app.router.add_get("/api/companion/context", self._handle_context_get)
        app.router.add_get("/api/companion/campaigns", self._handle_campaigns_list)
        app.router.add_get("/api/companion/projects", self._handle_projects_list)
        app.router.add_post("/api/companion/projects/create", self._handle_project_create)
        app.router.add_get("/api/companion/projects/{project_id}", self._handle_project_details)
        app.router.add_post("/api/companion/projects/{project_id}/instructions", self._handle_project_instructions)
        app.router.add_post("/api/companion/projects/{project_id}/import-url", self._handle_project_import_url)
        app.router.add_post("/api/companion/projects/{project_id}/upload", self._handle_project_upload)
        app.router.add_get("/api/companion/projects/{project_id}/file", self._handle_project_file_read)
        app.router.add_delete("/api/companion/projects/{project_id}/file", self._handle_project_file_delete)
        app.router.add_get("/api/companion/games", self._handle_games_list)
        app.router.add_get("/api/companion/game-panel/{game_id}", self._handle_game_companion_panel)
        app.router.add_get("/api/companion/ttrpg/character/{char_id}", self._handle_ttrpg_character_sheet)
        app.router.add_get("/api/companion/modules/local", self._handle_modules_local)
        app.router.add_get("/api/companion/modules/repo", self._handle_modules_repo)
        app.router.add_post("/api/companion/modules/install", self._handle_modules_install)
        app.router.add_get("/api/companion/modules/{module_id}/download", self._handle_module_download)
        app.router.add_post("/api/companion/command", self._handle_text_command)
        app.router.add_post("/api/companion/voice", self._handle_voice_command)
        app.router.add_get("/ws/companion", self._handle_ws)
        return app

    async def _handle_root_redirect(self, request: web.Request) -> web.Response:
        raise web.HTTPFound("/companion")

    def _read_static_file(self, filename: str) -> Optional[bytes]:
        target = os.path.realpath(os.path.join(self._static_dir, filename))
        base = os.path.realpath(self._static_dir)
        if not target.startswith(base + os.sep) and target != base:
            return None
        if not os.path.isfile(target):
            return None
        with open(target, "rb") as f:
            return f.read()

    async def _handle_companion_html(self, request: web.Request) -> web.Response:
        if "token" in request.query:
            resp = web.HTTPFound("/companion", headers={"Cache-Control": "no-store"})
            if self._verify_token(request.query.get("token")):
                with self._auth_lock:
                    totp_on = self._totp_enabled
                if totp_on:
                    pid = self._create_pending_2fa(request)
                    self._set_pending_2fa_cookie(resp, pid, request)
                    resp.del_cookie(COMPANION_COOKIE_NAME, path="/")
                else:
                    sid, ttl_sec = self._create_session(request)
                    self._set_session_cookie(resp, sid, ttl_sec, request)
                    resp.del_cookie(COMPANION_PENDING_2FA_COOKIE, path="/")
            raise resp

        raw = self._read_static_file("companion.html")
        if raw is None:
            return web.Response(status=404, text="Companion UI not found.")
        html_text = re.sub(
            r"(companion\.(?:css|js)\?v=)\d+",
            rf"\g<1>{COMPANION_UI_VERSION}",
            raw.decode("utf-8"),
        )
        return web.Response(
            body=html_text.encode("utf-8"),
            content_type="text/html",
            charset="utf-8",
            headers=NO_CACHE_HEADERS,
        )

    async def _handle_companion_css(self, request: web.Request) -> web.Response:
        raw = self._read_static_file("companion.css")
        if raw is None:
            return web.Response(status=404, text="companion.css not found.")
        return web.Response(
            body=raw,
            content_type="text/css",
            charset="utf-8",
            headers=NO_CACHE_HEADERS,
        )

    async def _handle_companion_js(self, request: web.Request) -> web.Response:
        raw = self._read_static_file("companion.js")
        if raw is None:
            return web.Response(status=404, text="companion.js not found.")
        return web.Response(
            body=raw,
            content_type="application/javascript",
            charset="utf-8",
            headers=NO_CACHE_HEADERS,
        )

    async def _handle_manifest(self, request: web.Request) -> web.Response:
        manifest = {
            "id": "/companion",
            "name": "Soleneth Companion Deck",
            "short_name": "Soleneth Deck",
            "start_url": "/companion",
            "scope": "/companion",
            "display": "standalone",
            "orientation": "any",
            "background_color": "#0b0f19",
            "theme_color": "#0b0f19",
            "icons": [
                {
                    "src": "/companion/icon-192.png",
                    "sizes": "192x192",
                    "type": "image/png",
                    "purpose": "any",
                },
                {
                    "src": "/companion/icon-192.png",
                    "sizes": "192x192",
                    "type": "image/png",
                    "purpose": "maskable",
                },
                {
                    "src": "/companion/icon-512.png",
                    "sizes": "512x512",
                    "type": "image/png",
                    "purpose": "any",
                },
                {
                    "src": "/companion/icon-512.png",
                    "sizes": "512x512",
                    "type": "image/png",
                    "purpose": "maskable",
                },
            ],
        }
        return web.json_response(manifest)

    async def _handle_service_worker(self, request: web.Request) -> web.Response:
        sw_js = (
            "self.addEventListener('install', () => { self.skipWaiting(); });\n"
            "self.addEventListener('activate', (event) => { event.waitUntil(self.clients.claim()); });\n"
            "self.addEventListener('fetch', () => {});\n"
        )
        return web.Response(
            text=sw_js,
            content_type="application/javascript",
            charset="utf-8",
            headers={
                "Cache-Control": "no-cache",
                "Service-Worker-Allowed": "/companion",
            },
        )

    def _render_square_icon_png(self, size: int) -> Optional[bytes]:
        cache = getattr(self, "_icon_cache", None)
        if isinstance(cache, dict) and size in cache:
            return cache[size]

        icon_path = os.path.realpath(os.path.join(self._assets_dir, "icon.png"))
        base = os.path.realpath(self._assets_dir)
        if not icon_path.startswith(base + os.sep) or not os.path.isfile(icon_path):
            return None

        png_bytes: Optional[bytes] = None
        try:
            import io
            from PIL import Image

            with Image.open(icon_path) as raw_img:
                img = raw_img.convert("RGBA")
                if img.width != img.height:
                    side = max(img.width, img.height)
                    square = Image.new("RGBA", (side, side), (0, 0, 0, 0))
                    square.paste(img, ((side - img.width) // 2, (side - img.height) // 2))
                    img = square
                resample = getattr(getattr(Image, "Resampling", Image), "LANCZOS", Image.BICUBIC)
                resized = img.resize((int(size), int(size)), resample)
                buf = io.BytesIO()
                resized.save(buf, format="PNG")
                png_bytes = buf.getvalue()
        except Exception:
            try:
                with open(icon_path, "rb") as f:
                    png_bytes = f.read()
            except Exception:
                png_bytes = None

        if png_bytes:
            if not isinstance(cache, dict):
                cache = {}
                self._icon_cache = cache
            cache[size] = png_bytes
        return png_bytes

    async def _handle_icon(self, request: web.Request) -> web.Response:
        icon_path = os.path.realpath(os.path.join(self._assets_dir, "icon.png"))
        base = os.path.realpath(self._assets_dir)
        if not icon_path.startswith(base + os.sep) or not os.path.isfile(icon_path):
            return web.Response(status=404, text="Icon not found.")
        with open(icon_path, "rb") as f:
            return web.Response(
                body=f.read(),
                content_type="image/png",
                headers={"Cache-Control": "public, max-age=86400"},
            )

    async def _handle_icon_192(self, request: web.Request) -> web.Response:
        data = self._render_square_icon_png(192)
        if not data:
            return web.Response(status=404, text="Icon not found.")
        return web.Response(
            body=data,
            content_type="image/png",
            headers={"Cache-Control": "public, max-age=86400"},
        )

    async def _handle_icon_512(self, request: web.Request) -> web.Response:
        data = self._render_square_icon_png(512)
        if not data:
            return web.Response(status=404, text="Icon not found.")
        return web.Response(
            body=data,
            content_type="image/png",
            headers={"Cache-Control": "public, max-age=86400"},
        )

    def _lockout_response(self, remaining_sec: int) -> web.Response:
        return web.json_response(
            {
                "ok": False,
                "error": f"Too many failed attempts. Locked out for {remaining_sec} seconds.",
                "retry_after": int(remaining_sec),
            },
            status=429,
        )

    def _verify_and_consume_totp(self, totp_code: str) -> bool:
        now = self._time_fn()
        with self._auth_lock:
            secret = self._totp_secret
            last_step = self._last_totp_step
        ok, step = verify_totp_code(
            secret or "",
            totp_code,
            for_time=now,
            valid_window=1,
            last_accepted_step=last_step,
        )
        if ok and step is not None:
            with self._auth_lock:
                self._last_totp_step = step
            return True
        return False

    async def _handle_auth(self, request: web.Request) -> web.Response:
        client_ip = self._get_client_ip(request)
        locked_rem = self._get_lockout_remaining(client_ip)
        if locked_rem > 0:
            return self._lockout_response(locked_rem)

        try:
            body = await request.json()
        except Exception:
            return web.json_response({"ok": False, "error": "Invalid JSON body"}, status=400)

        if not isinstance(body, dict):
            return web.json_response({"ok": False, "error": "Invalid JSON body"}, status=400)

        pin = str(body.get("pin") or "").strip()
        totp_code = str(body.get("totp_code") or body.get("code") or "").strip()
        pending_pid = request.cookies.get(COMPANION_PENDING_2FA_COOKIE)

        with self._auth_lock:
            totp_on = self._totp_enabled

        # Path A: Completing pending 2FA step after QR scan or PIN verification
        if totp_code and not pin:
            if not totp_on or not self._is_valid_pending_2fa(pending_pid):
                rem = self._record_auth_failure(client_ip)
                if rem > 0:
                    return self._lockout_response(rem)
                return web.json_response(
                    {"ok": False, "error": "2FA session expired. Re-enter PIN."},
                    status=401,
                )
            if not self._verify_and_consume_totp(totp_code):
                rem = self._record_auth_failure(client_ip)
                if rem > 0:
                    return self._lockout_response(rem)
                return web.json_response(
                    {
                        "ok": False,
                        "error": "Invalid or already-used authenticator code",
                        "requires_2fa": True,
                    },
                    status=401,
                )
            self._clear_auth_failures(client_ip)
            with self._auth_lock:
                self._pending_2fa.pop(str(pending_pid), None)
            sid, ttl_sec = self._create_session(request)
            resp = web.json_response({"ok": True})
            self._set_session_cookie(resp, sid, ttl_sec, request)
            resp.del_cookie(COMPANION_PENDING_2FA_COOKIE, path="/")
            return resp

        # Path B: PIN verification (with optional simultaneous TOTP code)
        if not self._verify_pin(pin):
            rem = self._record_auth_failure(client_ip)
            if rem > 0:
                return self._lockout_response(rem)
            return web.json_response({"ok": False, "error": "Invalid PIN"}, status=401)

        if totp_on:
            if totp_code:
                if not self._verify_and_consume_totp(totp_code):
                    rem = self._record_auth_failure(client_ip)
                    if rem > 0:
                        return self._lockout_response(rem)
                    return web.json_response(
                        {
                            "ok": False,
                            "error": "Invalid or already-used authenticator code",
                            "requires_2fa": True,
                        },
                        status=401,
                    )
            else:
                self._clear_auth_failures(client_ip)
                pid = self._create_pending_2fa(request)
                resp = web.json_response(
                    {
                        "ok": False,
                        "requires_2fa": True,
                        "message": "Enter 6-digit Google Authenticator code",
                    }
                )
                self._set_pending_2fa_cookie(resp, pid, request)
                return resp

        self._clear_auth_failures(client_ip)
        sid, ttl_sec = self._create_session(request)
        resp = web.json_response({"ok": True})
        self._set_session_cookie(resp, sid, ttl_sec, request)
        resp.del_cookie(COMPANION_PENDING_2FA_COOKIE, path="/")
        return resp

    async def _handle_snapshot(self, request: web.Request) -> web.Response:
        if not self._is_authenticated(request):
            with self._auth_lock:
                totp_on = self._totp_enabled
            pending_ok = bool(
                totp_on
                and self._is_valid_pending_2fa(request.cookies.get(COMPANION_PENDING_2FA_COOKIE))
            )
            return web.json_response(
                {
                    "error": "Unauthorized",
                    "requires_2fa": pending_ok,
                    "totp_enabled": totp_on,
                },
                status=401,
            )
        try:
            snap = self._snapshot_provider()
            if isinstance(snap, dict):
                snap.setdefault("ui_version", COMPANION_UI_VERSION)
        except Exception as exc:
            logger.warning(f"[COMPANION] Snapshot error: {exc}")
            return web.json_response({"error": "Snapshot unavailable"}, status=500)
        return web.json_response(snap)

    async def _handle_action(self, request: web.Request) -> web.Response:
        if not self._is_authenticated(request):
            return web.json_response({"error": "Unauthorized"}, status=401)
        try:
            body = await request.json()
        except Exception:
            return web.json_response({"ok": False, "error": "Invalid JSON body"}, status=400)

        if not isinstance(body, dict):
            return web.json_response({"ok": False, "error": "Invalid action payload"}, status=400)

        action = str(body.get("action") or "").strip()
        if action not in ALLOWED_ACTIONS:
            return web.json_response({"ok": False, "error": f"Action '{action}' is not allowed"}, status=400)

        payload = body.get("payload") if isinstance(body.get("payload"), dict) else {}
        if action == "preview_game_module":
            mid = str(payload.get("module_id") or payload.get("game_id") or "").strip()
            res = await self._enter_preview_mode(mid)
            return web.json_response(res)
        if action == "exit_game_preview":
            res = await self._exit_preview_mode()
            return web.json_response(res)
        if action in ("trigger_macro", "trigger_bind") and (payload.get("preview_mode") or (self._preview_module_id and not self._live_game_active)):
            return web.json_response(
                {"ok": False, "preview_mode": True, "error": "Preview Mode — desktop macro not sent"},
                status=200,
            )
        try:
            result = self._action_handler(action, payload)
        except Exception as exc:
            logger.warning(f"[COMPANION] Action '{action}' error: {exc}")
            return web.json_response({"ok": False, "error": str(exc)}, status=500)
        return web.json_response(result if isinstance(result, dict) else {"ok": True})

    async def _handle_documents_list(self, request: web.Request) -> web.Response:
        if not self._is_authenticated(request):
            return web.json_response({"error": "Unauthorized"}, status=401)
        handler = self._documents_list_handler
        if not callable(handler):
            return web.json_response({"success": True, "category": "dossiers", "documents": [], "total": 0})
        category = str(request.query.get("category") or "dossiers").strip()
        query = str(request.query.get("q") or "").strip()
        try:
            res = await asyncio.to_thread(handler, category, query)
        except Exception as exc:
            logger.warning(f"[COMPANION] Documents list error: {exc}")
            return web.json_response({"success": False, "error": str(exc), "documents": []}, status=500)
        return web.json_response(res if isinstance(res, dict) else {"success": True, "documents": []})

    async def _handle_document_content(self, request: web.Request) -> web.Response:
        if not self._is_authenticated(request):
            return web.json_response({"error": "Unauthorized"}, status=401)
        category = str(request.query.get("category") or "dossiers").strip()
        filename = str(request.query.get("filename") or "").strip()
        if not filename:
            return web.json_response({"success": False, "error": "Missing filename"}, status=400)
        handler = self._document_content_handler
        if not callable(handler):
            return web.json_response({"success": False, "error": "Document reader unavailable"}, status=500)
        try:
            res = await asyncio.to_thread(handler, category, filename)
        except Exception as exc:
            logger.warning(f"[COMPANION] Document content error: {exc}")
            return web.json_response({"success": False, "error": str(exc)}, status=500)
        if isinstance(res, dict) and not res.get("success"):
            return web.json_response(res, status=404)
        return web.json_response(res if isinstance(res, dict) else {"success": False, "error": "Not found"})

    def _build_context_response(self) -> Dict[str, Any]:
        ctx: Dict[str, Any] = {
            "mode": "chat",
            "context_id": "default",
            "title": "General Chat",
            "live_game_running": bool(self._live_game_active),
            "live_game_id": "",
            "live_game_name": "",
            "preview_mode": False,
            "preview_module_id": "",
            "preview_module_name": "",
            "preview_hud_schema": None,
        }
        if callable(self._context_provider):
            try:
                provided = self._context_provider()
                if isinstance(provided, dict):
                    ctx.update(provided)
            except Exception as exc:
                logger.debug(f"[COMPANION] context_provider error: {exc}")

        if ctx.get("live_game_running"):
            self._live_game_active = True
            self._preview_module_id = None
            ctx["mode"] = "game_live"
            ctx["preview_mode"] = False
            ctx["preview_module_id"] = ""
            ctx["preview_module_name"] = ""
            ctx["preview_hud_schema"] = None
        elif self._preview_module_id:
            mod = self._module_manager.get_local_module(self._preview_module_id) if self._module_manager else None
            resolved_name = (
                str(ctx.get("preview_module_name") or "").strip()
                or (mod.get("name") if isinstance(mod, dict) else "")
                or self._preview_module_id
            )
            ctx["mode"] = "game_preview"
            ctx["preview_mode"] = True
            ctx["preview_module_id"] = self._preview_module_id
            ctx["preview_module_name"] = resolved_name
            ctx["title"] = f"Preview: {resolved_name}"
            ctx["preview_hud_schema"] = mod.get("hud_schema") if isinstance(mod, dict) else None
        return ctx

    def notify_game_launched(self, game_id: str, game_name: str = "") -> None:
        """Auto hot-swap: clears any preview mode and switches connected phones to game_live."""
        self._live_game_active = True
        self._preview_module_id = None
        payload = {"game_id": str(game_id or ""), "game_name": str(game_name or game_id or "")}
        self.broadcast("game_launched", payload)
        self.broadcast("context_updated", self._build_context_response())

    def notify_game_closed(self, game_id: str = "") -> None:
        """Auto hot-swap: leaves game_live and returns connected phones to default HUD."""
        self._live_game_active = False
        self.broadcast("game_closed", {"game_id": str(game_id or "")})
        self.broadcast("context_updated", self._build_context_response())

    async def _handle_context_get(self, request: web.Request) -> web.Response:
        if not self._is_authenticated(request):
            return web.json_response({"error": "Unauthorized"}, status=401)
        return web.json_response({"ok": True, **self._build_context_response()})

    async def _handle_campaigns_list(self, request: web.Request) -> web.Response:
        if not self._is_authenticated(request):
            return web.json_response({"error": "Unauthorized"}, status=401)
        handler = self._mode_switch_handler
        if not callable(handler):
            return web.json_response({"ok": True, "campaigns": [], "active_campaign": ""})
        try:
            res = await asyncio.to_thread(handler, "list_campaigns", {})
        except Exception as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=500)
        return web.json_response(res if isinstance(res, dict) else {"ok": True, "campaigns": []})

    async def _handle_projects_list(self, request: web.Request) -> web.Response:
        if not self._is_authenticated(request):
            return web.json_response({"error": "Unauthorized"}, status=401)
        handler = self._mode_switch_handler
        if not callable(handler):
            return web.json_response({"ok": True, "projects": [], "active_project": ""})
        try:
            res = await asyncio.to_thread(handler, "list_projects", {})
        except Exception as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=500)
        return web.json_response(res if isinstance(res, dict) else {"ok": True, "projects": []})

    async def _handle_project_create(self, request: web.Request) -> web.Response:
        if not self._is_authenticated(request):
            return web.json_response({"error": "Unauthorized"}, status=401)
        handler = self._mode_switch_handler
        if not callable(handler):
            return web.json_response({"ok": False, "error": "Project service unavailable"}, status=500)
        try:
            body = await request.json()
        except Exception:
            return web.json_response({"ok": False, "error": "Invalid JSON body"}, status=400)
        name = str((body or {}).get("name") or "").strip()
        description = str((body or {}).get("description") or "").strip()
        if not name:
            return web.json_response({"ok": False, "error": "Project name is required"}, status=400)
        try:
            res = await asyncio.to_thread(handler, "create_project", {"name": name, "description": description})
            if isinstance(res, dict) and res.get("ok"):
                ctx = self._build_context_response()
                self.broadcast("context_updated", ctx)
                try:
                    snap = self._snapshot_provider()
                    self.broadcast("full_snapshot", snap)
                except Exception:
                    pass
                res = {**res, "context": ctx}
        except Exception as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=500)
        status = 200 if (isinstance(res, dict) and res.get("ok")) else 400
        return web.json_response(res if isinstance(res, dict) else {"ok": False}, status=status)

    async def _handle_project_details(self, request: web.Request) -> web.Response:
        if not self._is_authenticated(request):
            return web.json_response({"error": "Unauthorized"}, status=401)
        handler = self._mode_switch_handler
        if not callable(handler):
            return web.json_response({"ok": False, "error": "Project service unavailable"}, status=500)
        pid = str(request.match_info.get("project_id") or "").strip()
        try:
            res = await asyncio.to_thread(handler, "get_project_details", {"project_id": pid})
        except Exception as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=500)
        status = 200 if (isinstance(res, dict) and res.get("ok")) else 404
        return web.json_response(res if isinstance(res, dict) else {"ok": False}, status=status)

    async def _handle_project_instructions(self, request: web.Request) -> web.Response:
        if not self._is_authenticated(request):
            return web.json_response({"error": "Unauthorized"}, status=401)
        handler = self._mode_switch_handler
        if not callable(handler):
            return web.json_response({"ok": False, "error": "Project service unavailable"}, status=500)
        pid = str(request.match_info.get("project_id") or "").strip()
        try:
            body = await request.json()
        except Exception:
            return web.json_response({"ok": False, "error": "Invalid JSON body"}, status=400)
        instructions = str((body or {}).get("custom_instructions") or "")
        try:
            res = await asyncio.to_thread(
                handler,
                "update_project_instructions",
                {"project_id": pid, "custom_instructions": instructions},
            )
            if isinstance(res, dict) and res.get("ok"):
                try:
                    snap = self._snapshot_provider()
                    self.broadcast("full_snapshot", snap)
                except Exception:
                    pass
        except Exception as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=500)
        status = 200 if (isinstance(res, dict) and res.get("ok")) else 400
        return web.json_response(res if isinstance(res, dict) else {"ok": False}, status=status)

    async def _handle_project_import_url(self, request: web.Request) -> web.Response:
        if not self._is_authenticated(request):
            return web.json_response({"error": "Unauthorized"}, status=401)
        handler = self._mode_switch_handler
        if not callable(handler):
            return web.json_response({"ok": False, "error": "Project service unavailable"}, status=500)
        pid = str(request.match_info.get("project_id") or "").strip()
        try:
            body = await request.json()
        except Exception:
            return web.json_response({"ok": False, "error": "Invalid JSON body"}, status=400)
        url = str((body or {}).get("url") or "").strip()
        if not url:
            return web.json_response({"ok": False, "error": "URL is required"}, status=400)
        try:
            res = await asyncio.to_thread(handler, "import_project_url", {"project_id": pid, "url": url})
            if isinstance(res, dict) and res.get("ok"):
                self.broadcast("context_updated", self._build_context_response())
                try:
                    self.broadcast("full_snapshot", self._snapshot_provider())
                except Exception:
                    pass
        except Exception as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=500)
        status = 200 if (isinstance(res, dict) and res.get("ok")) else 400
        return web.json_response(res if isinstance(res, dict) else {"ok": False}, status=status)

    async def _handle_project_upload(self, request: web.Request) -> web.Response:
        if not self._is_authenticated(request):
            return web.json_response({"error": "Unauthorized"}, status=401)
        handler = self._mode_switch_handler
        if not callable(handler):
            return web.json_response({"ok": False, "error": "Project service unavailable"}, status=500)
        pid = str(request.match_info.get("project_id") or "").strip()
        try:
            body = await request.json()
        except Exception:
            return web.json_response({"ok": False, "error": "Invalid JSON body"}, status=400)
        filename = str((body or {}).get("filename") or "").strip()
        content_base64 = str((body or {}).get("content_base64") or "").strip()
        if not filename or not content_base64:
            return web.json_response({"ok": False, "error": "filename and content_base64 are required"}, status=400)
        try:
            res = await asyncio.to_thread(
                handler,
                "upload_project_file",
                {"project_id": pid, "filename": filename, "content_base64": content_base64},
            )
            if isinstance(res, dict) and res.get("ok"):
                self.broadcast("context_updated", self._build_context_response())
                try:
                    self.broadcast("full_snapshot", self._snapshot_provider())
                except Exception:
                    pass
        except Exception as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=500)
        status = 200 if (isinstance(res, dict) and res.get("ok")) else 400
        return web.json_response(res if isinstance(res, dict) else {"ok": False}, status=status)

    async def _handle_project_file_read(self, request: web.Request) -> web.Response:
        if not self._is_authenticated(request):
            return web.json_response({"error": "Unauthorized"}, status=401)
        handler = self._mode_switch_handler
        if not callable(handler):
            return web.json_response({"ok": False, "error": "Project service unavailable"}, status=500)
        pid = str(request.match_info.get("project_id") or "").strip()
        filename = str(request.query.get("filename") or "").strip()
        if not filename:
            return web.json_response({"ok": False, "error": "filename query parameter is required"}, status=400)
        try:
            res = await asyncio.to_thread(handler, "read_project_file", {"project_id": pid, "filename": filename})
        except Exception as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=500)
        status = 200 if (isinstance(res, dict) and res.get("ok")) else 404
        return web.json_response(res if isinstance(res, dict) else {"ok": False}, status=status)

    async def _handle_project_file_delete(self, request: web.Request) -> web.Response:
        if not self._is_authenticated(request):
            return web.json_response({"error": "Unauthorized"}, status=401)
        handler = self._mode_switch_handler
        if not callable(handler):
            return web.json_response({"ok": False, "error": "Project service unavailable"}, status=500)
        pid = str(request.match_info.get("project_id") or "").strip()
        filename = str(request.query.get("filename") or "").strip()
        if not filename:
            try:
                body = await request.json()
                filename = str((body or {}).get("filename") or "").strip()
            except Exception:
                filename = ""
        if not filename:
            return web.json_response({"ok": False, "error": "filename is required"}, status=400)
        try:
            res = await asyncio.to_thread(handler, "delete_project_file", {"project_id": pid, "filename": filename})
            if isinstance(res, dict) and res.get("ok"):
                self.broadcast("context_updated", self._build_context_response())
                try:
                    self.broadcast("full_snapshot", self._snapshot_provider())
                except Exception:
                    pass
        except Exception as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=500)
        status = 200 if (isinstance(res, dict) and res.get("ok")) else 400
        return web.json_response(res if isinstance(res, dict) else {"ok": False}, status=status)

    async def _handle_games_list(self, request: web.Request) -> web.Response:
        if not self._is_authenticated(request):
            return web.json_response({"error": "Unauthorized"}, status=401)
        handler = self._mode_switch_handler
        if callable(handler):
            try:
                res = await asyncio.to_thread(handler, "list_games", {})
                if isinstance(res, dict) and isinstance(res.get("games"), list):
                    return web.json_response({"ok": True, "games": res["games"]})
            except Exception as exc:
                return web.json_response({"ok": False, "error": str(exc), "games": []}, status=500)
        if self._module_manager is not None:
            try:
                mods = await asyncio.to_thread(self._module_manager.list_local_modules)
                return web.json_response({"ok": True, "games": mods})
            except Exception as exc:
                return web.json_response({"ok": False, "error": str(exc), "games": []}, status=500)
        return web.json_response({"ok": True, "games": []})

    async def _handle_game_companion_panel(self, request: web.Request) -> web.Response:
        if not self._is_authenticated(request):
            return web.json_response({"error": "Unauthorized"}, status=401)
        game_id = str(request.match_info.get("game_id") or "").strip()
        if not game_id:
            return web.json_response({"ok": False, "has_panel": False, "error": "Missing game_id"}, status=400)
        info = None
        handler = self._mode_switch_handler
        if callable(handler):
            try:
                res = await asyncio.to_thread(handler, "get_game_companion_panel", {"game_id": game_id})
                if isinstance(res, dict) and "has_panel" in res:
                    info = res
            except Exception as exc:
                logger.debug(f"[COMPANION] game-panel handler error for '{game_id}': {exc}")
        if info is None:
            try:
                from core.game_modules import get_game_companion_panel
                info = await asyncio.to_thread(get_game_companion_panel, game_id)
            except Exception as exc:
                return web.json_response({"ok": False, "has_panel": False, "error": str(exc)}, status=500)
        return web.json_response(
            {
                "ok": True,
                "game_id": game_id,
                "has_panel": bool(info.get("has_panel")),
                "panel_label": str(info.get("panel_label") or "Bridge"),
                "html": info.get("html"),
            },
            headers=NO_CACHE_HEADERS,
        )

    async def _handle_ttrpg_character_sheet(self, request: web.Request) -> web.Response:
        if not self._is_authenticated(request):
            return web.json_response({"error": "Unauthorized"}, status=401)
        char_id = str(request.match_info.get("char_id") or "").strip()
        if not char_id:
            return web.json_response({"ok": False, "error": "Missing character ID"}, status=400)
        handler = self._mode_switch_handler
        if not callable(handler):
            return web.json_response({"ok": False, "error": "TTRPG service unavailable"}, status=500)
        try:
            res = await asyncio.to_thread(handler, "get_character_sheet", {"char_id": char_id})
        except Exception as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=500)
        if not isinstance(res, dict) or not res.get("ok"):
            return web.json_response(res if isinstance(res, dict) else {"ok": False, "error": "Character not found"}, status=404)
        return web.json_response(res)

    async def _handle_modules_local(self, request: web.Request) -> web.Response:
        if not self._is_authenticated(request):
            return web.json_response({"error": "Unauthorized"}, status=401)
        if self._module_manager is None:
            return web.json_response({"ok": True, "modules": []})
        try:
            mods = await asyncio.to_thread(self._module_manager.list_local_modules)
            if callable(self._mode_switch_handler):
                try:
                    gres = await asyncio.to_thread(self._mode_switch_handler, "list_games", {})
                    linked_games = gres.get("games") if isinstance(gres, dict) else None
                    if isinstance(linked_games, list) and linked_games:
                        allowed_ids = set()
                        for g in linked_games:
                            if not isinstance(g, dict):
                                continue
                            for key_field in ("id", "module_id"):
                                val = str(g.get(key_field) or "").strip().lower()
                                if val:
                                    allowed_ids.add(val)
                                    if val.endswith("_64"):
                                        allowed_ids.add(val[:-3])
                        if allowed_ids:
                            mods = [
                                m for m in mods
                                if isinstance(m, dict) and str(m.get("id") or "").strip().lower() in allowed_ids
                            ]
                except Exception:
                    pass
        except Exception as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=500)
        return web.json_response({"ok": True, "modules": mods})

    async def _handle_modules_repo(self, request: web.Request) -> web.Response:
        if not self._is_authenticated(request):
            return web.json_response({"error": "Unauthorized"}, status=401)
        if self._module_manager is None:
            return web.json_response({"ok": True, "modules": [], "offline": True})
        force = str(request.query.get("refresh") or "").strip().lower() in ("1", "true", "yes")
        try:
            res = await asyncio.to_thread(self._module_manager.list_repo_modules, force)
        except Exception as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=500)
        return web.json_response(res if isinstance(res, dict) else {"ok": True, "modules": []})

    async def _handle_modules_install(self, request: web.Request) -> web.Response:
        if not self._is_authenticated(request):
            return web.json_response({"error": "Unauthorized"}, status=401)
        if self._module_manager is None:
            return web.json_response({"ok": False, "error": "Module manager unavailable"}, status=500)
        try:
            body = await request.json()
        except Exception:
            return web.json_response({"ok": False, "error": "Invalid JSON body"}, status=400)
        module_id = str((body or {}).get("module_id") or "").strip()
        download_url = str((body or {}).get("download_url") or "").strip() or None
        panel_url = str((body or {}).get("panel_url") or "").strip() or None
        companion_panel_url = str((body or {}).get("companion_panel_url") or "").strip() or None
        hud_url = str((body or {}).get("hud_url") or "").strip() or None
        if not module_id:
            return web.json_response({"ok": False, "error": "Missing module_id"}, status=400)
        try:
            res = await asyncio.to_thread(
                self._module_manager.install_repo_module,
                module_id,
                download_url,
                panel_url,
                companion_panel_url,
                None,
                None,
                hud_url,
            )
        except Exception as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=500)
        status = 200 if res.get("ok") else 400
        return web.json_response(res, status=status)

    async def _handle_module_download(self, request: web.Request) -> web.StreamResponse:
        if not self._is_authenticated(request):
            return web.json_response({"error": "Unauthorized"}, status=401)
        if self._module_manager is None:
            return web.json_response({"error": "Module manager unavailable"}, status=404)
        module_id = str(request.match_info.get("module_id") or "").strip()
        fpath = await asyncio.to_thread(self._module_manager.get_local_module_file_path, module_id)
        if not fpath or not os.path.isfile(fpath):
            return web.json_response({"error": f"Module '{module_id}' not found"}, status=404)
        safe_dl_name = f"{module_id}.solenethmodule.json"
        with open(fpath, "rb") as f:
            raw = f.read()
        return web.Response(
            body=raw,
            content_type="application/json",
            headers={"Content-Disposition": f'attachment; filename="{safe_dl_name}"'},
        )

    async def _dispatch_text_command(self, text: str) -> Dict[str, Any]:
        handler = self._text_command_handler
        if not callable(handler):
            return {"success": False, "error": "Text command handler unavailable"}
        res = await asyncio.to_thread(handler, text)
        return res if isinstance(res, dict) else {"success": True}

    async def _handle_text_command(self, request: web.Request) -> web.Response:
        if not self._is_authenticated(request):
            return web.json_response({"error": "Unauthorized"}, status=401)
        try:
            body = await request.json()
        except Exception:
            return web.json_response({"success": False, "error": "Invalid JSON body"}, status=400)
        if not isinstance(body, dict):
            return web.json_response({"success": False, "error": "Invalid payload"}, status=400)
        text = str(body.get("text") or "").strip()
        if not text:
            return web.json_response({"success": False, "error": "Text cannot be empty"}, status=400)
        try:
            res = await self._dispatch_text_command(text)
            status_code = 200 if res.get("success", True) else 500
            return web.json_response(res, status=status_code)
        except Exception as exc:
            logger.warning(f"[COMPANION] Text command error: {exc}")
            return web.json_response({"success": False, "error": str(exc)}, status=500)

    async def _handle_voice_command(self, request: web.Request) -> web.Response:
        if not self._is_authenticated(request):
            return web.json_response({"error": "Unauthorized"}, status=401)

        raw_audio = b""
        content_type = str(request.headers.get("Content-Type") or "").lower()
        try:
            if content_type.startswith("multipart/"):
                reader = await request.multipart()
                while True:
                    part = await reader.next()
                    if part is None:
                        break
                    if part.name in ("audio", "file", "voice") or not raw_audio:
                        part_ct = str(part.headers.get("Content-Type") or "").lower()
                        if part_ct:
                            content_type = part_ct
                        chunks = []
                        total = 0
                        while True:
                            chunk = await part.read_chunk(65536)
                            if not chunk:
                                break
                            total += len(chunk)
                            if total > MAX_VOICE_BYTES:
                                return web.json_response(
                                    {"success": False, "error": "Audio exceeds 5 MB limit"},
                                    status=413,
                                )
                            chunks.append(chunk)
                        raw_audio = b"".join(chunks)
                        if part.name in ("audio", "file", "voice"):
                            break
            else:
                raw_audio = await request.read()
        except web.HTTPRequestEntityTooLarge:
            return web.json_response({"success": False, "error": "Audio exceeds 5 MB limit"}, status=413)
        except Exception as exc:
            return web.json_response({"success": False, "error": f"Failed reading audio: {exc}"}, status=400)

        if not raw_audio:
            return web.json_response({"success": False, "error": "Empty audio payload"}, status=400)
        if len(raw_audio) > MAX_VOICE_BYTES:
            return web.json_response({"success": False, "error": "Audio exceeds 5 MB limit"}, status=413)

        try:
            wav_bytes = await asyncio.to_thread(normalize_audio_to_16k_mono_wav, raw_audio, content_type)
        except ValueError as exc:
            return web.json_response({"success": False, "error": str(exc)}, status=400)
        except Exception as exc:
            logger.warning(f"[COMPANION] Voice normalization failed: {exc}")
            return web.json_response({"success": False, "error": "Could not decode audio"}, status=400)

        handler = self._voice_command_handler
        if not callable(handler):
            return web.json_response({"success": False, "queued": False, "error": "Voice handler unavailable"}, status=500)

        try:
            res = await asyncio.to_thread(handler, wav_bytes)
        except Exception as exc:
            logger.warning(f"[COMPANION] Voice dispatch error: {exc}")
            return web.json_response({"success": False, "queued": False, "error": str(exc)}, status=500)

        if isinstance(res, dict) and not res.get("success", True):
            return web.json_response(res, status=500)
        return web.json_response({"success": True, "queued": True})

    async def _enter_preview_mode(self, mid: str) -> Dict[str, Any]:
        clean_mid = str(mid or "").strip()
        mod = None
        resolved_id = ""
        if callable(self._mode_switch_handler) and clean_mid:
            try:
                gres = await asyncio.to_thread(self._mode_switch_handler, "resolve_game", {"game_id": clean_mid})
                if isinstance(gres, dict) and gres.get("ok") and isinstance(gres.get("game"), dict):
                    ginfo = gres["game"]
                    resolved_id = str(ginfo.get("id") or clean_mid)
                    mod_id_hint = str(ginfo.get("module_id") or resolved_id)
                    if self._module_manager:
                        mod = self._module_manager.get_local_module(mod_id_hint) or self._module_manager.get_local_module(resolved_id)
                    if mod is None:
                        mod = {
                            "id": resolved_id,
                            "name": str(ginfo.get("name") or resolved_id),
                            "version": "1.0.0",
                            "description": "",
                            "hud_schema": {"module_id": mod_id_hint, "display_name": str(ginfo.get("name") or resolved_id), "companion_tabs": [], "macros": []},
                        }
            except Exception:
                pass
        if not resolved_id and self._module_manager and clean_mid:
            mod = self._module_manager.get_local_module(clean_mid)
            if isinstance(mod, dict):
                resolved_id = mod["id"]
        if not resolved_id:
            return {"ok": False, "error": f"Module '{clean_mid}' not found"}

        # Set _preview_module_id BEFORE calling set_mode so any tabs_updated broadcast
        # emitted inside set_mode already reflects preview mode and the custom panel.
        self._preview_module_id = resolved_id
        if callable(self._mode_switch_handler):
            try:
                await asyncio.to_thread(self._mode_switch_handler, "set_mode", {"mode": "game_preview"})
            except Exception:
                pass

        ctx = self._build_context_response()
        snap = None
        try:
            snap = self._snapshot_provider()
            if isinstance(snap, dict):
                snap["context"] = ctx
                snap.setdefault("ui_version", COMPANION_UI_VERSION)
        except Exception:
            snap = None
        self.broadcast("context_updated", ctx)
        if snap is not None:
            self.broadcast("full_snapshot", snap)
        return {"ok": True, "context": ctx, "snapshot": snap, "module": mod}

    async def _exit_preview_mode(self) -> Dict[str, Any]:
        self._preview_module_id = None
        ctx = self._build_context_response()
        snap = None
        try:
            snap = self._snapshot_provider()
            if isinstance(snap, dict):
                snap["context"] = ctx
                snap.setdefault("ui_version", COMPANION_UI_VERSION)
        except Exception:
            snap = None
        self.broadcast("context_updated", ctx)
        if snap is not None:
            self.broadcast("full_snapshot", snap)
        return {"ok": True, "context": ctx, "snapshot": snap}

    async def _handle_ws(self, request: web.Request) -> web.StreamResponse:
        # Must reject BEFORE ws.prepare(request) so unauthenticated upgrade returns HTTP 401
        if not self._is_authenticated(request):
            return web.Response(status=401, text="Unauthorized")

        ws = web.WebSocketResponse(heartbeat=20.0)
        await ws.prepare(request)

        self._clients.add(ws)
        self._notify_client_count(len(self._clients))

        try:
            try:
                snap = self._snapshot_provider()
                await ws.send_str(json.dumps({"type": "full_snapshot", "data": snap}, default=str))
            except Exception as exc:
                logger.warning(f"[COMPANION] Initial snapshot push failed: {exc}")

            async for msg in ws:
                if msg.type == WSMsgType.TEXT:
                    try:
                        parsed = json.loads(msg.data)
                    except Exception:
                        continue
                    if not isinstance(parsed, dict):
                        continue
                    mtype = parsed.get("type")
                    if mtype == "ping":
                        await ws.send_str(json.dumps({"type": "pong", "ts": time.time()}))
                    elif mtype == "request_snapshot":
                        snap = self._snapshot_provider()
                        await ws.send_str(json.dumps({"type": "full_snapshot", "data": snap}, default=str))
                    elif mtype == "text_command":
                        text = str(parsed.get("text") or "").strip()
                        if text:
                            try:
                                res = await self._dispatch_text_command(text)
                                await ws.send_str(
                                    json.dumps({"type": "command_ack", "ok": bool(res.get("success", True))})
                                )
                            except Exception as exc:
                                await ws.send_str(
                                    json.dumps({"type": "command_ack", "ok": False, "error": str(exc)})
                                )
                    elif mtype == "set_audio_route":
                        phone_tts = bool(parsed.get("phone_tts", False))
                        with self._tts_lock:
                            if phone_tts:
                                self._phone_tts_clients.add(ws)
                            else:
                                self._phone_tts_clients.discard(ws)
                        await ws.send_str(json.dumps({"type": "audio_route_ack", "phone_tts": phone_tts}))
                    elif mtype == "stop_playback":
                        stop_fn = self._stop_playback_handler
                        if callable(stop_fn):
                            try:
                                await asyncio.to_thread(stop_fn)
                            except Exception as exc:
                                logger.warning(f"[COMPANION] stop_playback error: {exc}")
                        self.broadcast_tts_control("tts_flush", all_clients=True)
                    elif mtype == "set_mode":
                        req_mode = str(parsed.get("mode") or "chat").strip().lower()
                        self._preview_module_id = None
                        res = {"ok": True}
                        if callable(self._mode_switch_handler):
                            res = await asyncio.to_thread(self._mode_switch_handler, "set_mode", {"mode": req_mode})
                        ctx = self._build_context_response()
                        self.broadcast("context_updated", ctx)
                        snap = None
                        try:
                            snap = self._snapshot_provider()
                            self.broadcast("full_snapshot", snap)
                        except Exception:
                            pass
                        await ws.send_str(json.dumps({"type": "mode_ack", "ok": bool(res.get("ok", True)), "context": ctx, "snapshot": snap}, default=str))
                    elif mtype == "select_campaign":
                        cid = str(parsed.get("campaign_id") or "").strip()
                        self._preview_module_id = None
                        res = {"ok": False, "error": "Mode switch handler unavailable"}
                        if callable(self._mode_switch_handler):
                            res = await asyncio.to_thread(self._mode_switch_handler, "select_campaign", {"campaign_id": cid})
                        ctx = self._build_context_response()
                        self.broadcast("context_updated", ctx)
                        snap = None
                        try:
                            snap = self._snapshot_provider()
                            self.broadcast("full_snapshot", snap)
                        except Exception:
                            pass
                        await ws.send_str(json.dumps({"type": "campaign_selected", "ok": bool(res.get("ok", False)), "context": ctx, "snapshot": snap, "result": res}, default=str))
                    elif mtype == "select_project":
                        pid = str(parsed.get("project_id") or "").strip()
                        self._preview_module_id = None
                        res = {"ok": False, "error": "Mode switch handler unavailable"}
                        if callable(self._mode_switch_handler):
                            res = await asyncio.to_thread(self._mode_switch_handler, "select_project", {"project_id": pid})
                        ctx = self._build_context_response()
                        self.broadcast("context_updated", ctx)
                        snap = None
                        try:
                            snap = self._snapshot_provider()
                            self.broadcast("full_snapshot", snap)
                        except Exception:
                            pass
                        await ws.send_str(json.dumps({"type": "project_selected", "ok": bool(res.get("ok", False)), "context": ctx, "snapshot": snap, "result": res}, default=str))
                    elif mtype == "create_project":
                        pname = str(parsed.get("name") or "").strip()
                        pdesc = str(parsed.get("description") or "").strip()
                        self._preview_module_id = None
                        res = {"ok": False, "error": "Project service unavailable"}
                        if callable(self._mode_switch_handler) and pname:
                            res = await asyncio.to_thread(self._mode_switch_handler, "create_project", {"name": pname, "description": pdesc})
                        ctx = self._build_context_response()
                        snap = None
                        if isinstance(res, dict) and res.get("ok"):
                            self.broadcast("context_updated", ctx)
                            try:
                                snap = self._snapshot_provider()
                                self.broadcast("full_snapshot", snap)
                            except Exception:
                                pass
                        await ws.send_str(json.dumps({"type": "project_created", "ok": bool(res.get("ok", False)), "context": ctx, "snapshot": snap, "result": res}, default=str))
                    elif mtype == "read_document_aloud":
                        doc_id = str(parsed.get("doc_id") or parsed.get("filename") or "").strip()
                        category = str(parsed.get("category") or "dossiers").strip()
                        res = {"ok": False, "error": "Read-aloud unavailable"}
                        if callable(self._read_aloud_handler) and doc_id:
                            res = await asyncio.to_thread(self._read_aloud_handler, category, doc_id)
                        await ws.send_str(json.dumps({"type": "read_aloud_ack", **res}, default=str))
                    elif mtype == "preview_game_module":
                        mid = str(parsed.get("module_id") or parsed.get("game_id") or "").strip()
                        res = await self._enter_preview_mode(mid)
                        await ws.send_str(json.dumps({"type": "preview_ack", **res}, default=str))
                    elif mtype == "exit_game_preview":
                        res = await self._exit_preview_mode()
                        await ws.send_str(json.dumps({"type": "preview_ack", **res}, default=str))
                    elif mtype == "trigger_macro":
                        is_prev = bool(parsed.get("preview_mode")) or bool(self._preview_module_id and not self._live_game_active)
                        if is_prev:
                            await ws.send_str(json.dumps({"type": "macro_ack", "ok": False, "preview_mode": True, "error": "Preview Mode — desktop macro not sent"}))
                        else:
                            macro_id = str(parsed.get("macro_id") or "").strip()
                            res = await asyncio.to_thread(self._action_handler, "trigger_macro", {"macro_id": macro_id})
                            await ws.send_str(json.dumps({"type": "macro_ack", **(res if isinstance(res, dict) else {"ok": True})}, default=str))
                elif msg.type == WSMsgType.ERROR:
                    break
        finally:
            self._clear_phone_tts_client(ws)
            self._clients.discard(ws)
            self._notify_client_count(len(self._clients))

        return ws


# ------------------------------------------------------------------
# Normalized Declarative Data-Source Resolver
# ------------------------------------------------------------------

def _extract_cargo_source(
    game_mgr: Any = None,
    gui_bridge: Any = None,
    game_id: Optional[str] = None,
    adapter_state: Optional[dict] = None,
) -> Dict[str, Any]:
    st = adapter_state
    if st is None and game_mgr is not None:
        adapter = getattr(game_mgr, "active_telemetry_adapter", None)
        if adapter is not None and hasattr(adapter, "get_state"):
            try:
                st = adapter.get_state()
            except Exception:
                st = None

    # Fallback: read declarative native_file Cargo.json on disk when game isn't actively running yet
    if st is None and game_mgr is not None:
        try:
            gid = str(game_id or (getattr(game_mgr, "data", {}) or {}).get("active_profile") or "").strip()
            prof = game_mgr.get_profile(gid) if (gid and hasattr(game_mgr, "get_profile")) else None
            if gid:
                from core.game_modules import get_module_for_game
                mod = get_module_for_game(gid, profile=prof) or {}
                tel = mod.get("telemetry") if isinstance(mod.get("telemetry"), dict) else {}
                tel_dir = str(tel.get("dir") or "").strip()
                comp_files = [str(f) for f in (tel.get("companion_files") or [])]
                if tel_dir and "Cargo.json" in comp_files:
                    cargo_path = os.path.join(os.path.expandvars(tel_dir), "Cargo.json")
                    if os.path.isfile(cargo_path):
                        with open(cargo_path, "r", encoding="utf-8") as cf:
                            cdata = json.load(cf)
                        if isinstance(cdata, dict):
                            st = {
                                "cargo_count": cdata.get("Count", 0),
                                "cargo_items": cdata.get("Inventory") or [],
                            }
                            plotter = getattr(game_mgr, "ed_plotter", None)
                            if plotter is not None and hasattr(plotter, "get_snapshot"):
                                psnap = plotter.get_snapshot() or {}
                                cap = (psnap.get("telemetry") or {}).get("cargo_capacity")
                                if cap is not None:
                                    st["cargo_capacity"] = cap
        except Exception:
            pass

    if isinstance(st, dict) and (
        st.get("cargo_items") is not None
        or st.get("cargo_count") is not None
        or st.get("cargo_capacity") is not None
    ):
        raw_items = st.get("cargo_items") or []
        items = []
        for it in raw_items:
            if not isinstance(it, dict):
                continue
            name = str(it.get("name") or it.get("Name_Localised") or it.get("Name") or "").strip()
            if not name:
                continue
            try:
                cnt = max(0, int(it.get("count") or it.get("Count") or 0))
            except (TypeError, ValueError):
                cnt = 0
            items.append({
                "name": name,
                "count": cnt,
                "stolen": bool(it.get("stolen", False)),
            })
        try:
            cap = max(0, int(st.get("cargo_capacity") or 0))
        except (TypeError, ValueError):
            cap = 0
        try:
            cnt_total = max(0, int(st.get("cargo_count") or sum(x["count"] for x in items)))
        except (TypeError, ValueError):
            cnt_total = sum(x["count"] for x in items)
        return {
            "source": "cargo",
            "used": cnt_total,
            "max": cap,
            "count": cnt_total,
            "capacity": cap,
            "items": items,
        }

    # Optional TTRPG campaign fallback ONLY when actively in a TTRPG campaign workspace
    eng = (getattr(gui_bridge, "_engine", None) or getattr(gui_bridge, "engine", None)) if gui_bridge is not None else None
    ws_type = getattr(eng, "active_workspace_type", None) if eng is not None else None
    ttrpg = getattr(gui_bridge, "ttrpg_service", None) if gui_bridge is not None else None
    if ws_type == "campaign" and ttrpg is not None and getattr(ttrpg, "active_campaign_id", None):
        state = getattr(ttrpg, "active_state", None) or {}
        chars = state.get("characters") or {}
        if isinstance(chars, dict) and chars:
            focused_id = state.get("focused_speaker_id") or state.get("party_caller_id")
            char_obj = chars.get(focused_id) if focused_id in chars else next(iter(chars.values()))
            if isinstance(char_obj, dict):
                raw_inv = char_obj.get("inventory") or []
                t_items = []
                for entry in raw_inv:
                    if isinstance(entry, dict):
                        nm = str(entry.get("name") or "").strip()
                        if not nm:
                            continue
                        try:
                            qty = max(1, int(entry.get("qty") or entry.get("count") or 1))
                        except (TypeError, ValueError):
                            qty = 1
                        t_items.append({"name": nm, "count": qty})
                    elif isinstance(entry, str) and entry.strip():
                        t_items.append({"name": entry.strip(), "count": 1})
                cnt_t = sum(x["count"] for x in t_items)
                return {
                    "source": "ttrpg",
                    "character_name": str(char_obj.get("name") or "Character"),
                    "used": cnt_t,
                    "max": 0,
                    "count": cnt_t,
                    "capacity": 0,
                    "items": t_items,
                }

    return {"source": "cargo", "used": 0, "max": 0, "count": 0, "capacity": 0, "items": []}


def _extract_construction_sites_source(
    game_mgr: Any = None,
    game_id: Optional[str] = None,
    adapter_state: Optional[dict] = None,
) -> Dict[str, Any]:
    if game_mgr is None:
        return {"projects": []}

    gid = str(game_id or (getattr(game_mgr, "data", {}) or {}).get("active_profile") or "").strip()
    prof = game_mgr.get_profile(gid) if (gid and hasattr(game_mgr, "get_profile")) else None

    st = adapter_state
    if st is None:
        adapter = getattr(game_mgr, "active_telemetry_adapter", None)
        if adapter is not None and hasattr(adapter, "get_state"):
            try:
                st = adapter.get_state()
            except Exception:
                st = None

    merged: Dict[str, Dict[str, Any]] = {}
    if isinstance(prof, dict) and isinstance(prof.get("tracked_projects"), dict):
        for pid, pdata in prof["tracked_projects"].items():
            if isinstance(pdata, dict):
                merged[str(pid)] = dict(pdata)

    if isinstance(st, dict) and isinstance(st.get("active_projects"), dict):
        for pid, pdata in st["active_projects"].items():
            if isinstance(pdata, dict):
                merged[str(pid)] = dict(pdata)

    known_pois = prof.get("known_pois") if isinstance(prof, dict) and isinstance(prof.get("known_pois"), dict) else {}

    projects_out = []
    for pid, pdata in sorted(
        merged.items(),
        key=lambda kv: -float((kv[1] or {}).get("updated_at") or 0.0),
    ):
        if bool(pdata.get("complete", False)) or bool(pdata.get("failed", False)):
            continue

        eid = str(pdata.get("entity_id") or "").strip()
        aliases = []
        for pv in known_pois.values():
            if not isinstance(pv, dict):
                continue
            if eid and str(pv.get("entity_id") or "").strip() == eid:
                aliases = [str(a) for a in (pv.get("aliases") or []) if str(a).strip()]
                break

        resources_out = []
        total_req = 0
        total_deliv = 0
        for r in (pdata.get("resources") or []):
            if not isinstance(r, dict):
                continue
            rname = str(r.get("name") or "").strip()
            if not rname:
                continue
            req = max(0, int(r.get("required") or 0))
            deliv = max(0, int(r.get("delivered", r.get("provided", 0)) or 0))
            rem = max(0, int(r.get("remaining") if r.get("remaining") is not None else (req - deliv)))
            total_req += req
            total_deliv += min(req, deliv) if req > 0 else deliv
            resources_out.append({
                "name": rname,
                "required": req,
                "delivered": deliv,
                "remaining": rem,
            })

        rem_total = int(pdata.get("remaining_total") if pdata.get("remaining_total") is not None else sum(x["remaining"] for x in resources_out))
        if total_req > 0 and rem_total <= 0:
            continue

        pct = pdata.get("progress_pct")
        if pct is None:
            pct = round((total_deliv / float(total_req)) * 100.0, 1) if total_req > 0 else 0.0

        site_num = len(projects_out) + 1
        projects_out.append({
            "id": pid,
            "label": str(pdata.get("label") or "Construction Site"),
            "site_number": site_num,
            "aliases": aliases,
            "name": str(pdata.get("name") or pid),
            "system": str(pdata.get("system") or ""),
            "progress_pct": float(pct),
            "complete": False,
            "total_required": total_req,
            "total_delivered": total_deliv,
            "remaining_total": rem_total,
            "resources": resources_out,
        })

    return {"projects": projects_out}


def _extract_quests_and_scratchpad_source(
    game_mgr: Any = None,
    game_id: Optional[str] = None,
) -> Dict[str, Any]:
    if game_mgr is None:
        return {
            "active_quest": "",
            "objectives": [],
            "notes": [],
            "scratchpad_raw": "",
            "updated_at": None,
        }

    gid = str(game_id or (getattr(game_mgr, "data", {}) or {}).get("active_profile") or "").strip()
    prof = game_mgr.get_profile(gid) if (gid and hasattr(game_mgr, "get_profile")) else None
    if not isinstance(prof, dict):
        return {
            "active_quest": "",
            "objectives": [],
            "notes": [],
            "scratchpad_raw": "",
            "updated_at": None,
        }

    sp = prof.get("scratchpad") if isinstance(prof.get("scratchpad"), dict) else {}
    raw_sp = str(prof.get("scratchpad_raw") or "").strip()
    active_quests = [str(q).strip() for q in (sp.get("active_quests") or []) if str(q).strip()]
    sp_notes = [str(n).strip() for n in (sp.get("notes") or []) if str(n).strip()]

    objectives = []
    notes = list(sp_notes)
    active_quest = active_quests[0] if active_quests else ""
    if len(active_quests) > 1:
        objectives.extend(active_quests[1:])

    if raw_sp:
        for raw_line in raw_sp.splitlines():
            line = raw_line.strip()
            if not line:
                continue
            if line.startswith(("-", "*", "•")):
                cleaned = line.lstrip("-*• ").strip()
                if cleaned and cleaned not in objectives:
                    objectives.append(cleaned)
            elif not active_quest:
                active_quest = line
            elif line not in notes and line != active_quest:
                notes.append(line)

    # Pull recent quest/vision/milestone co-pilot log entries if any
    latest_ts = prof.get("updated_at") or None
    copilot_log = prof.get("copilot_log") if isinstance(prof.get("copilot_log"), list) else []
    for entry in reversed(copilot_log[-10:]):
        if not isinstance(entry, dict):
            continue
        summary = str(entry.get("summary") or "").strip()
        if summary and summary not in notes:
            notes.append(summary)
        if not latest_ts and entry.get("timestamp"):
            latest_ts = entry.get("timestamp")

    return {
        "active_quest": active_quest,
        "objectives": objectives,
        "notes": notes[:15],
        "scratchpad_raw": raw_sp,
        "updated_at": latest_ts,
    }


def _get_ttrpg_context(gui_bridge: Any = None) -> Tuple[Optional[str], Dict[str, Any], Dict[str, Any]]:
    ttrpg = getattr(gui_bridge, "ttrpg_service", None) if gui_bridge is not None else None
    if ttrpg is None:
        return None, {}, {}
    cid = getattr(ttrpg, "active_campaign_id", None)
    if not cid:
        manifest = getattr(ttrpg, "manifest", None) or {}
        cid = manifest.get("active_campaign")
    if not cid:
        return None, {}, {}
    manifest = getattr(ttrpg, "manifest", None) or {}
    meta = (manifest.get("campaigns") or {}).get(cid, {})
    state = getattr(ttrpg, "active_state", None) or {}
    return str(cid), (meta if isinstance(meta, dict) else {}), (state if isinstance(state, dict) else {})


def _extract_ttrpg_party_source(gui_bridge: Any = None) -> Dict[str, Any]:
    cid, meta, state = _get_ttrpg_context(gui_bridge)
    if not cid:
        return {"campaign_title": "TTRPG", "characters": [], "initiative_order": [], "current_round": 1, "active_turn_index": 0}

    chars_map = state.get("characters") if isinstance(state.get("characters"), dict) else {}
    focused_id = state.get("focused_speaker_id") or state.get("party_caller_id")
    characters_out = []
    for char_id, c in chars_map.items():
        if not isinstance(c, dict):
            continue
        vitals = c.get("vitals") if isinstance(c.get("vitals"), dict) else {}
        health_v = vitals.get("health") if isinstance(vitals.get("health"), dict) else {}
        guard_v = vitals.get("guard") if isinstance(vitals.get("guard"), dict) else {}

        raw_cur_hp = (
            health_v.get("current")
            if health_v.get("current") is not None
            else (
                c.get("current_health")
                if c.get("current_health") is not None
                else (c.get("hp_current") if c.get("hp_current") is not None else c.get("hp", 0))
            )
        )
        raw_max_hp = (
            health_v.get("max")
            if health_v.get("max") is not None
            else (
                c.get("max_health")
                if c.get("max_health") is not None
                else (c.get("hp_max") if c.get("hp_max") is not None else c.get("max_hp", raw_cur_hp))
            )
        )
        cur_hp = int(raw_cur_hp or 0)
        max_hp = int(raw_max_hp or cur_hp or 0)
        temp_hp = int(c.get("temp_hp") or health_v.get("temp") or 0)
        ac = (
            c.get("armor_class")
            if c.get("armor_class") is not None
            else (guard_v.get("current") if guard_v.get("current") is not None else c.get("guard", 10))
        )
        slots_summary = []
        raw_slots = c.get("spell_slots") if isinstance(c.get("spell_slots"), dict) else {}
        for sk, sv in sorted(raw_slots.items()):
            if isinstance(sv, dict):
                tot = int(sv.get("total") or sv.get("max") or 0)
                rem = int(sv.get("remaining") if sv.get("remaining") is not None else max(0, tot - int(sv.get("used") or 0)))
                if tot > 0:
                    lvl = str(sk).replace("level_", "L")
                    slots_summary.append(f"{lvl}: {rem}/{tot}")
        pact = c.get("pact_slots") if isinstance(c.get("pact_slots"), dict) else {}
        if pact and int(pact.get("count") or 0) > 0:
            p_tot = int(pact.get("count") or 0)
            p_rem = int(pact.get("remaining") if pact.get("remaining") is not None else max(0, p_tot - int(pact.get("used") or 0)))
            p_lvl = int(pact.get("level") or 1)
            slots_summary.append(f"Pact L{p_lvl}: {p_rem}/{p_tot}")
        characters_out.append({
            "id": str(char_id),
            "name": str(c.get("name") or char_id),
            "player_name": str(c.get("player_name") or ""),
            "class_and_level": str(c.get("class_and_level") or c.get("archetype") or ""),
            "species": str(c.get("species") or ""),
            "current_health": cur_hp,
            "max_health": max(1, max_hp) if max_hp > 0 else max(1, cur_hp),
            "temp_hp": temp_hp,
            "armor_class": int(ac or 10),
            "speed": str(c.get("speed") or ""),
            "initiative": str(c.get("initiative") or ""),
            "conditions": [str(cond) for cond in (c.get("conditions") or []) if str(cond).strip()],
            "spell_slots": slots_summary,
            "is_focused": (str(char_id) == str(focused_id)),
        })

    return {
        "campaign_id": cid,
        "campaign_title": str(meta.get("title") or cid),
        "dice_mode": str(meta.get("dice_mode") or "digital"),
        "current_round": int(state.get("current_round") or 1),
        "active_turn_index": int(state.get("active_turn_index") or 0),
        "initiative_order": list(state.get("initiative_order") or []),
        "characters": characters_out,
    }


def _extract_ttrpg_inventory_source(gui_bridge: Any = None) -> Dict[str, Any]:
    cid, meta, state = _get_ttrpg_context(gui_bridge)
    if not cid:
        return {"source": "ttrpg", "characters": [], "stored_items": []}

    chars_map = state.get("characters") if isinstance(state.get("characters"), dict) else {}
    focused_id = state.get("focused_speaker_id") or state.get("party_caller_id")
    characters_inv = []
    for char_id, c in chars_map.items():
        if not isinstance(c, dict):
            continue
        raw_inv = c.get("inventory") or []
        items = []
        for entry in raw_inv:
            if isinstance(entry, dict):
                nm = str(entry.get("name") or "").strip()
                if not nm:
                    continue
                try:
                    qty = max(1, int(entry.get("qty") or entry.get("count") or 1))
                except (TypeError, ValueError):
                    qty = 1
                items.append({
                    "name": nm,
                    "count": qty,
                    "weight": entry.get("weight"),
                    "notes": str(entry.get("notes") or ""),
                })
            elif isinstance(entry, str) and entry.strip():
                items.append({"name": entry.strip(), "count": 1})
        characters_inv.append({
            "id": str(char_id),
            "name": str(c.get("name") or char_id),
            "currency": c.get("currency") if isinstance(c.get("currency"), dict) else {},
            "weight_carried": c.get("weight_carried"),
            "items": items,
            "is_focused": (str(char_id) == str(focused_id)),
        })

    return {
        "source": "ttrpg",
        "campaign_title": str(meta.get("title") or cid),
        "focused_character_id": str(focused_id or (characters_inv[0]["id"] if characters_inv else "")),
        "characters": characters_inv,
        "stored_items": list(state.get("stored_items") or []),
    }


def _extract_ttrpg_journal_source(gui_bridge: Any = None) -> Dict[str, Any]:
    cid, meta, state = _get_ttrpg_context(gui_bridge)
    if not cid:
        return {"campaign_title": "TTRPG", "active_quest": "", "current_location": "", "latest_recap": "", "clues": [], "journal": []}

    journal_raw = state.get("journal") if isinstance(state.get("journal"), list) else []
    journal_entries = []
    for item in journal_raw[-12:]:
        if isinstance(item, dict):
            journal_entries.append({
                "title": str(item.get("title") or item.get("summary") or "Session Note"),
                "text": str(item.get("content") or item.get("text") or item.get("summary") or ""),
                "timestamp": item.get("timestamp"),
            })
        elif isinstance(item, str) and item.strip():
            journal_entries.append({"title": "Note", "text": item.strip(), "timestamp": None})

    return {
        "campaign_title": str(meta.get("title") or cid),
        "active_quest": str(state.get("active_quest") or ""),
        "current_location": str(state.get("current_location") or ""),
        "latest_recap": str(state.get("latest_recap") or ""),
        "clues": [str(x) for x in (state.get("discovered_clues") or []) if str(x).strip()][:20],
        "journal": list(reversed(journal_entries)),
    }


def _extract_documents_source(gui_bridge: Any = None) -> Dict[str, Any]:
    """Returns initial Dossiers list for the Chat-mode Documents tab."""
    if gui_bridge is not None and callable(getattr(gui_bridge, "get_documents", None)):
        try:
            res = gui_bridge.get_documents("dossiers")
            if isinstance(res, dict) and res.get("success"):
                return {
                    "active_category": "dossiers",
                    "documents": list(res.get("documents") or []),
                }
        except Exception as exc:
            logger.debug(f"[COMPANION] documents source error: {exc}")
    return {"active_category": "dossiers", "documents": []}


def _extract_project_details_source(gui_bridge: Any = None) -> Dict[str, Any]:
    """Returns active project instructions and files/web links for Companion Project mode."""
    psvc = getattr(gui_bridge, "project_service", None) if gui_bridge is not None else None
    if psvc is None:
        return {"id": "", "name": "Project", "description": "", "custom_instructions": "", "files": []}
    eng = getattr(gui_bridge, "_engine", None) or getattr(gui_bridge, "engine", None)
    ws_type = str(getattr(eng, "active_workspace_type", "") or "").strip().lower() if eng is not None else ""
    ws_ctx = str(getattr(eng, "active_workspace_context_id", "") or "").strip() if eng is not None else ""
    pdata = getattr(psvc, "data", None) or {}
    pid = ""
    if ws_type == "project" and ws_ctx and ws_ctx != "default":
        pid = ws_ctx
    else:
        pid = str(pdata.get("active_project") or "")
    proj = (pdata.get("projects") or {}).get(pid, {}) if pid else {}
    files = []
    if pid and callable(getattr(psvc, "list_files", None)):
        try:
            files = list(psvc.list_files(pid) or [])
        except Exception as exc:
            logger.debug(f"[COMPANION] project_details list_files error: {exc}")
    return {
        "id": pid,
        "name": str((proj or {}).get("name") or pid or "Project"),
        "description": str((proj or {}).get("description") or ""),
        "custom_instructions": str((proj or {}).get("custom_instructions") or ""),
        "files": files,
    }


def _extract_quick_controls_source(
    game_mgr: Any = None,
    game_id: Optional[str] = None,
    adapter_state: Optional[dict] = None,
) -> Dict[str, Any]:
    """Resolves declarative `companion_quick_controls` plus live toggle flags and Chit-Chat mute status."""
    gid = str(game_id or (game_mgr.data.get("active_profile") if game_mgr else "") or "").strip()
    prof = game_mgr.get_profile(gid) if (game_mgr and gid and hasattr(game_mgr, "get_profile")) else None
    raw_controls: Any = None
    if isinstance(prof, dict) and isinstance(prof.get("companion_quick_controls"), list):
        raw_controls = prof.get("companion_quick_controls")
    elif gid:
        try:
            from core.game_modules import get_module_for_game
            mod = get_module_for_game(gid, profile=prof)
            if isinstance(mod, dict) and isinstance(mod.get("companion_quick_controls"), list):
                raw_controls = mod.get("companion_quick_controls")
        except Exception:
            raw_controls = None

    st = dict(adapter_state or {})
    flags: Dict[str, Any] = {}
    if game_mgr is not None:
        adapter = getattr(game_mgr, "active_telemetry_adapter", None)
        if adapter is not None:
            if not st and hasattr(adapter, "get_state"):
                try:
                    st = dict(adapter.get_state() or {})
                except Exception:
                    st = {}
            if hasattr(adapter, "get_state_flags"):
                try:
                    flags = dict(adapter.get_state_flags() or {})
                except Exception:
                    flags = {}

    controls_out: List[Dict[str, Any]] = []
    for item in (raw_controls or []):
        if not isinstance(item, dict):
            continue
        cid = str(item.get("id") or "").strip()
        label = str(item.get("label") or "").strip()
        phrase = str(item.get("phrase") or "").strip()
        if not cid or not label or not phrase:
            continue
        flag_name = str(item.get("state_flag") or "").strip()
        is_active = bool(flags.get(flag_name) or st.get(flag_name)) if flag_name else False
        active_label = str(item.get("active_label") or "").strip()
        active_phrase = str(item.get("active_phrase") or "").strip()
        controls_out.append({
            "id": cid,
            "section": str(item.get("section") or "Controls").strip(),
            "label": active_label if (is_active and active_label) else label,
            "phrase": active_phrase if (is_active and active_phrase) else phrase,
            "icon": str(item.get("icon") or "⚡").strip(),
            "active": is_active,
            "warn": bool(item.get("warn", False)),
            "state_flag": flag_name,
        })

    cc_info = {"frequency": "off", "paused": True, "previous_frequency": ""}
    if game_mgr is not None and gid and hasattr(game_mgr, "get_chitchat_settings"):
        try:
            cc = game_mgr.get_chitchat_settings(gid)
            freq = str(cc.get("frequency") or "off").strip().lower()
            cc_info = {
                "frequency": freq,
                "paused": freq == "off",
                "previous_frequency": str((prof or {}).get("chitchat_previous_frequency") or "").strip(),
            }
        except Exception:
            pass

    return {
        "game_id": gid,
        "controls": controls_out,
        "chitchat": cc_info,
    }


def resolve_companion_tab_data(
    source: str,
    game_mgr: Any = None,
    gui_bridge: Any = None,
    game_id: Optional[str] = None,
    adapter_state: Optional[dict] = None,
) -> Dict[str, Any]:
    """
    Normalized data-source resolver for declarative `companion_tabs`.
    Only computes data for the requested `source` key.
    """
    src = str(source or "").strip().lower()
    if src in ("", "live_hud"):
        return {}
    if src == "quick_controls":
        return _extract_quick_controls_source(
            game_mgr=game_mgr,
            game_id=game_id,
            adapter_state=adapter_state,
        )
    if src == "documents":
        return _extract_documents_source(gui_bridge=gui_bridge)
    if src == "project_details":
        return _extract_project_details_source(gui_bridge=gui_bridge)
    if src == "cargo":
        return _extract_cargo_source(
            game_mgr=game_mgr,
            gui_bridge=gui_bridge,
            game_id=game_id,
            adapter_state=adapter_state,
        )
    if src == "ed_plotter":
        if gui_bridge is not None and hasattr(gui_bridge, "get_ed_plotter_state"):
            try:
                res = gui_bridge.get_ed_plotter_state()
                return res if isinstance(res, dict) else {}
            except Exception as exc:
                logger.debug(f"[COMPANION] ed_plotter resolver error: {exc}")
                return {}
        return {}
    if src == "construction_sites":
        return _extract_construction_sites_source(
            game_mgr=game_mgr,
            game_id=game_id,
            adapter_state=adapter_state,
        )
    if src == "active_quests_and_scratchpad":
        return _extract_quests_and_scratchpad_source(game_mgr=game_mgr, game_id=game_id)
    if src == "ttrpg_party":
        return _extract_ttrpg_party_source(gui_bridge=gui_bridge)
    if src == "ttrpg_inventory":
        return _extract_ttrpg_inventory_source(gui_bridge=gui_bridge)
    if src == "ttrpg_journal":
        return _extract_ttrpg_journal_source(gui_bridge=gui_bridge)
    return {}
