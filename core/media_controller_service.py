"""
core/media_controller_service.py - Windows System Media Transport Controls (SMTC) Client
Provides non-blocking playback controls and track metadata inspection across media players.
"""
import asyncio
import base64
import threading
import weakref
from collections import OrderedDict
from dataclasses import dataclass
from typing import Optional, Dict, Any, Tuple, Callable
from core.logger import get_logger

logger = get_logger("MediaController")

# Import PyWinRT components to permit mock testing on non-Windows environments
try:
    from winrt.windows.media.control import (
        GlobalSystemMediaTransportControlsSessionManager as SMTCManager,
        GlobalSystemMediaTransportControlsSessionPlaybackStatus as PlaybackStatus
    )
    WINRT_MEDIA_AVAILABLE = True
except ImportError:
    WINRT_MEDIA_AVAILABLE = False
    SMTCManager = None
    PlaybackStatus = None

try:
    from winrt.windows.storage.streams import DataReader
    WINRT_STREAMS_AVAILABLE = True
except ImportError:
    WINRT_STREAMS_AVAILABLE = False
    DataReader = None


_MUSIC_HINTS = (
    "youtube music",
    "ytmusic",
    "spotify",
    "pandora",
    "apple music",
    "tidal",
    "soundcloud",
    "musicbee",
    "foobar",
    "aimp",
    "amazon music",
    "deezer",
    "winamp",
)

_VIDEO_HINTS = (
    "youtube tv",
    "tv.youtube",
    "netflix",
    "disney",
    "hulu",
    "prime video",
    "amazon prime",
    "espn",
    "twitch",
    "plex",
    "mpv",
    "vlc",
    "max.com",
    "peacock",
    "paramount",
    "apple tv",
    "tv.apple",
    "youtube",
)


def classify_media_kind(
    app_id: str = "",
    title: str = "",
    artist: str = "",
    playback_type: str = "",
) -> str:
    """Classifies a media session as 'music' or 'video' for dynamic HUD tab labeling."""
    blob = f"{app_id} {title} {artist}".lower()
    # Check music-specific tokens before generic 'youtube'
    for tok in _MUSIC_HINTS:
        if tok in blob:
            return "music"
    for tok in _VIDEO_HINTS:
        if tok in blob:
            return "video"
    pt = str(playback_type or "").strip().lower()
    if pt == "video":
        return "video"
    return "music"


def _friendly_service_label(app_id: str, title: str = "", artist: str = "") -> str:
    blob = f"{app_id} {title} {artist}".lower()
    if "youtube music" in blob or "ytmusic" in blob:
        return "YouTube Music"
    if "youtube tv" in blob or "tv.youtube" in blob:
        return "YouTube TV"
    if "spotify" in blob:
        return "Spotify"
    if "pandora" in blob:
        return "Pandora"
    if "apple tv" in blob or "tv.apple" in blob:
        return "Apple TV+"
    if "netflix" in blob:
        return "Netflix"
    if "disney" in blob:
        return "Disney+"
    if "hulu" in blob:
        return "Hulu"
    if "prime video" in blob:
        return "Prime Video"
    if "espn" in blob:
        return "ESPN"
    if "twitch" in blob:
        return "Twitch"
    if "youtube" in blob:
        return "YouTube"
    if "chrome" in blob:
        return "Chrome"
    if "msedge" in blob or "edge" in blob:
        return "Edge"
    if "firefox" in blob:
        return "Firefox"
    if "vlc" in blob:
        return "VLC"
    clean = str(app_id or "").strip()
    if clean.endswith(".exe"):
        clean = clean[:-4]
    if "!" in clean:
        clean = clean.split("!")[0]
    if "." in clean:
        clean = clean.split(".")[-1]
    return clean.strip().title() or "Media"


@dataclass
class MediaTrackInfo:
    title: str = "Unknown Title"
    artist: str = "Unknown Artist"
    album_title: str = ""
    playback_status: str = "Unknown"  # "Playing" | "Paused" | "Stopped" | "Closed"
    source_app_id: str = ""
    artwork_url: str = ""
    media_kind: str = "music"  # "music" | "video"
    source: str = "external"  # "in_app" | "external"
    service_key: str = ""
    service_label: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "title": self.title,
            "artist": self.artist,
            "album_title": self.album_title,
            "playback_status": self.playback_status,
            "source_app_id": self.source_app_id,
            "artwork_url": self.artwork_url,
            "media_kind": self.media_kind,
            "source": self.source,
            "service_key": self.service_key,
            "service_label": self.service_label,
        }


class MediaControllerService:
    def __init__(self, verbal_ack: bool = True):
        self.verbal_ack = verbal_ack
        self._manager = None
        self._loop_locks: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock]" = weakref.WeakKeyDictionary()
        self._loop_locks_guard = threading.Lock()
        self.in_app_service = None
        self._state_change_cb: Optional[Callable[[Dict[str, Any]], None]] = None
        self._dismissed_external_sig: Optional[Tuple[str, str]] = None
        self._external_pre_mute_vol: Dict[str, int] = {}
        self._thumb_cache: "OrderedDict[Tuple[str, str, str], str]" = OrderedDict()

    def _get_async_lock(self) -> asyncio.Lock:
        """Returns an asyncio.Lock bound to the currently running event loop."""
        loop = asyncio.get_running_loop()
        with self._loop_locks_guard:
            lock = self._loop_locks.get(loop)
            if lock is None:
                lock = asyncio.Lock()
                self._loop_locks[loop] = lock
            return lock

    def attach_in_app_service(self, in_app_service) -> None:
        self.in_app_service = in_app_service

    def set_state_change_callback(self, cb: Optional[Callable[[Dict[str, Any]], None]]) -> None:
        self._state_change_cb = cb

    def _emit_state(self, state: Dict[str, Any]) -> None:
        cb = self._state_change_cb
        if cb:
            try:
                cb(state)
            except Exception as exc:
                logger.debug(f"[MEDIA] state callback error: {exc}")

    def is_supported(self) -> bool:
        return WINRT_MEDIA_AVAILABLE

    async def _get_manager(self):
        """Retrieves or initializes the WinRT SMTC session manager."""
        if not self.is_supported():
            return None
        try:
            return await SMTCManager.request_async()
        except Exception as e:
            logger.error(f"[MEDIA] Failed to request SMTC Session Manager: {e}")
            return None

    async def _resolve_session(self):
        """Gets current focused media session, falling back to any active session."""
        mgr = await self._get_manager()
        if not mgr:
            return None

        # 1. Primary: check all sessions and prioritize any actively playing session
        try:
            sessions = mgr.get_sessions()
            if sessions:
                for s in sessions:
                    try:
                        p_info = s.get_playback_info()
                        if p_info and getattr(p_info, "playback_status", None) == 4:  # 4 = Playing
                            return s
                    except Exception:
                        pass
        except Exception:
            pass

        # 2. Secondary: current focused session if it has valid playback info
        try:
            cur = mgr.get_current_session()
            if cur:
                p_info = cur.get_playback_info()
                if p_info and getattr(p_info, "playback_status", None) != 0:  # != Closed
                    return cur
        except Exception:
            pass

        # 3. Tertiary: any session with status != Closed
        try:
            sessions = mgr.get_sessions()
            if sessions:
                for s in sessions:
                    try:
                        p_info = s.get_playback_info()
                        if p_info and getattr(p_info, "playback_status", None) != 0:
                            return s
                    except Exception:
                        pass
                if len(sessions) > 0:
                    return sessions[0]
        except Exception:
            pass

        return None

    def _parse_playback_status(self, raw_status: Any) -> str:
        # Standard WinRT GlobalSystemMediaTransportControlsSessionPlaybackStatus
        status_map = {
            0: "Closed",
            1: "Opened",
            2: "Changing",
            3: "Stopped",
            4: "Playing",
            5: "Paused"
        }
        try:
            val = getattr(raw_status, "value", int(raw_status))
            return status_map.get(val, "Unknown")
        except Exception:
            return "Unknown"

    def _parse_media_title(self, title: str, proc_name: str = "") -> Optional[Tuple[MediaTrackInfo, str]]:
        """
        Parses track and artist from a window title across YouTube Music, Spotify, YouTube, etc.
        Returns (MediaTrackInfo, source_type).
        """
        title = title.strip()
        if not title:
            return None

        proc_lower = proc_name.lower()
        title_lower = title.lower()

        # 1. YouTube Music with bullet (e.g. "Song • Artist - YouTube Music - Google Chrome" or "Song • Artist")
        if "•" in title:
            parts = title.split("•")
            track_title = parts[0].strip()
            rest = parts[1].strip()
            for suffix in [" - youtube music", " - google chrome", " - microsoft edge", " - brave"]:
                idx = rest.lower().find(suffix)
                if idx != -1:
                    rest = rest[:idx].strip()
            if track_title and rest:
                return MediaTrackInfo(
                    title=track_title,
                    artist=rest,
                    playback_status="Playing",
                    source_app_id=proc_name or "YouTube Music"
                ), "youtube_music"

        # 2. YouTube Music with hyphen
        if "youtube music" in title_lower:
            clean = title
            for suffix in [" - google chrome", " - microsoft edge", " - brave"]:
                idx = clean.lower().find(suffix)
                if idx != -1:
                    clean = clean[:idx].strip()
            idx = clean.lower().find(" - youtube music")
            if idx != -1:
                clean = clean[:idx].strip()
                parts = clean.split(" - ")
                if len(parts) >= 2:
                    return MediaTrackInfo(
                        title=parts[0].strip(),
                        artist=parts[1].strip(),
                        playback_status="Playing",
                        source_app_id=proc_name or "YouTube Music"
                    ), "youtube_music"
                elif clean.lower() != "youtube music":
                    return MediaTrackInfo(
                        title=clean,
                        artist="YouTube Music",
                        playback_status="Playing",
                        source_app_id=proc_name or "YouTube Music"
                    ), "youtube_music"

            # Check if title is e.g. "Artist - YouTube Music"
            if clean.lower().endswith("youtube music"):
                prefix = clean[:clean.lower().rfind("youtube music")].rstrip(" -").strip()
                if prefix:
                    return MediaTrackInfo(
                        title=prefix,
                        artist="YouTube Music",
                        playback_status="Playing",
                        source_app_id=proc_name or "YouTube Music"
                    ), "youtube_music"
            return None

        # 3. Regular YouTube tab (e.g. "Song Title - YouTube - Google Chrome")
        if " - youtube" in title_lower:
            clean = title
            for suffix in [" - google chrome", " - microsoft edge", " - brave"]:
                idx = clean.lower().find(suffix)
                if idx != -1:
                    clean = clean[:idx].strip()
            idx = clean.lower().find(" - youtube")
            if idx != -1:
                clean = clean[:idx].strip()
            return MediaTrackInfo(
                title=clean,
                artist="YouTube",
                playback_status="Playing",
                source_app_id=proc_name or "YouTube"
            ), "youtube"

        # 4. Spotify
        if "spotify" in proc_lower or "spotify" in title_lower:
            if title_lower not in ("spotify", "spotify free", "spotify premium"):
                parts = title.split(" - ")
                if len(parts) >= 2:
                    return MediaTrackInfo(
                        title=" - ".join(parts[1:]).strip(),
                        artist=parts[0].strip(),
                        playback_status="Playing",
                        source_app_id="Spotify.exe"
                    ), "spotify"

        return None

    def _find_media_window(self) -> Tuple[Optional[int], Optional[MediaTrackInfo]]:
        """Scans open windows to find an active media player window handle (HWND) and track info."""
        try:
            from core.screen_stream import ensure_thread_desktop
            ensure_thread_desktop()
        except Exception:
            pass

        try:
            import win32gui
            import win32process
            import psutil

            candidates = []

            def enum_cb(hwnd, _):
                try:
                    if win32gui.IsWindowVisible(hwnd) or win32gui.IsIconic(hwnd):
                        title = win32gui.GetWindowText(hwnd) or ""
                        if title.strip():
                            _, pid = win32process.GetWindowThreadProcessId(hwnd)
                            proc_name = ""
                            try:
                                proc_name = psutil.Process(pid).name()
                            except Exception:
                                pass

                            res = self._parse_media_title(title, proc_name)
                            if res:
                                info, kind = res
                                candidates.append((hwnd, info, kind, 0))
                            elif "youtube music" in title.lower() or "spotify" in title.lower():
                                kind = "youtube_music" if "youtube music" in title.lower() else "spotify"
                                candidates.append((hwnd, None, kind, 1))
                except Exception:
                    pass
                return True  # Crucial: Always return True to avoid pywintypes error 122

            try:
                win32gui.EnumWindows(enum_cb, None)
            except Exception:
                pass

            if candidates:
                # Prioritize entries with full track info first, then YouTube Music / Spotify
                candidates.sort(key=lambda c: (c[3], 0 if c[2] in ("youtube_music", "spotify") else 1))
                best = candidates[0]
                return best[0], best[1]

            return None, None
        except Exception as e:
            logger.debug(f"[MEDIA] Failed to scan window media: {e}")
            return None, None

    def _get_window_title_media_info(self) -> Optional[MediaTrackInfo]:
        """Fallback to inspect window titles (e.g. Chrome YouTube Music, Spotify desktop)."""
        _, info = self._find_media_window()
        return info

    def _send_media_key(self, action: str) -> bool:
        """
        Sends hardware Windows multimedia extended keystroke via SendInput (matching physical
        multimedia keyboards like Razer/Logitech with KEYEVENTF_EXTENDEDKEY).
        """
        try:
            import ctypes
            from ctypes import wintypes

            try:
                from core.screen_stream import ensure_thread_desktop
                ensure_thread_desktop()
            except Exception:
                pass

            # Virtual-Key codes
            VK_MEDIA_NEXT_TRACK = 0xB0
            VK_MEDIA_PREV_TRACK = 0xB1
            VK_MEDIA_STOP = 0xB2
            VK_MEDIA_PLAY_PAUSE = 0xB3

            key_map = {
                "play": VK_MEDIA_PLAY_PAUSE,
                "pause": VK_MEDIA_PLAY_PAUSE,
                "toggle": VK_MEDIA_PLAY_PAUSE,
                "toggle_play_pause": VK_MEDIA_PLAY_PAUSE,
                "resume": VK_MEDIA_PLAY_PAUSE,
                "next": VK_MEDIA_NEXT_TRACK,
                "skip": VK_MEDIA_NEXT_TRACK,
                "next_track": VK_MEDIA_NEXT_TRACK,
                "previous": VK_MEDIA_PREV_TRACK,
                "prev": VK_MEDIA_PREV_TRACK,
                "previous_track": VK_MEDIA_PREV_TRACK,
                "stop": VK_MEDIA_STOP,
            }
            vk = key_map.get(action.lower().strip())
            if not vk:
                return False

            ULONG_PTR = ctypes.c_size_t
            INPUT_KEYBOARD = 1
            KEYEVENTF_EXTENDEDKEY = 0x0001
            KEYEVENTF_KEYUP = 0x0002

            class KEYBDINPUT(ctypes.Structure):
                _fields_ = [
                    ("wVk", wintypes.WORD),
                    ("wScan", wintypes.WORD),
                    ("dwFlags", wintypes.DWORD),
                    ("time", wintypes.DWORD),
                    ("dwExtraInfo", ULONG_PTR),
                ]

            class _INPUT_UNION(ctypes.Union):
                _fields_ = [
                    ("ki", KEYBDINPUT),
                    ("padding", ctypes.c_byte * 32),
                ]

            class INPUT(ctypes.Structure):
                _anonymous_ = ("_u",)
                _fields_ = [
                    ("type", wintypes.DWORD),
                    ("_u", _INPUT_UNION),
                ]

            scan = ctypes.windll.user32.MapVirtualKeyW(vk, 0)

            # Key Down with EXTENDEDKEY flag
            down = INPUT()
            down.type = INPUT_KEYBOARD
            down.ki = KEYBDINPUT(vk, scan, KEYEVENTF_EXTENDEDKEY, 0, 0)

            # Key Up with EXTENDEDKEY | KEYUP flags
            up = INPUT()
            up.type = INPUT_KEYBOARD
            up.ki = KEYBDINPUT(vk, scan, KEYEVENTF_EXTENDEDKEY | KEYEVENTF_KEYUP, 0, 0)

            inputs = (INPUT * 2)(down, up)
            sent = ctypes.windll.user32.SendInput(2, inputs, ctypes.sizeof(INPUT))
            if sent == 2:
                logger.info(f"[MEDIA] SendInput dispatched extended media key 0x{vk:X} (scan 0x{scan:X})")
                return True
            else:
                logger.warning(f"[MEDIA] SendInput failed (sent={sent}, err={ctypes.GetLastError()})")
                return False
        except Exception as e:
            logger.warning(f"[MEDIA] Hardware media key dispatch failed: {e}")
            return False

    def _send_media_command(self, action: str, target_hwnd: Optional[int] = None) -> bool:
        """
        Sends transport command directly to target media window using WM_APPCOMMAND,
        and broadcasts multimedia virtual key.
        """
        action = action.lower().strip()
        WM_APPCOMMAND = 0x0319
        APPCOMMAND_MEDIA_NEXTTRACK = 11
        APPCOMMAND_MEDIA_PREVTRACK = 12
        APPCOMMAND_MEDIA_STOP = 13
        APPCOMMAND_MEDIA_PLAY_PAUSE = 14

        app_cmd_map = {
            "play": APPCOMMAND_MEDIA_PLAY_PAUSE,
            "pause": APPCOMMAND_MEDIA_PLAY_PAUSE,
            "toggle": APPCOMMAND_MEDIA_PLAY_PAUSE,
            "toggle_play_pause": APPCOMMAND_MEDIA_PLAY_PAUSE,
            "resume": APPCOMMAND_MEDIA_PLAY_PAUSE,
            "next": APPCOMMAND_MEDIA_NEXTTRACK,
            "skip": APPCOMMAND_MEDIA_NEXTTRACK,
            "next_track": APPCOMMAND_MEDIA_NEXTTRACK,
            "previous": APPCOMMAND_MEDIA_PREVTRACK,
            "prev": APPCOMMAND_MEDIA_PREVTRACK,
            "previous_track": APPCOMMAND_MEDIA_PREVTRACK,
            "stop": APPCOMMAND_MEDIA_STOP,
        }
        cmd = app_cmd_map.get(action)

        dispatched = False
        # 1. Direct window messaging via WM_APPCOMMAND if window handle is known
        if target_hwnd and cmd:
            try:
                import win32gui
                l_param = cmd << 16
                win32gui.PostMessage(target_hwnd, WM_APPCOMMAND, target_hwnd, l_param)
                logger.info(f"[MEDIA] Dispatched WM_APPCOMMAND (0x{cmd:X}) to HWND {target_hwnd}")
                dispatched = True
            except Exception as e:
                logger.warning(f"[MEDIA] Direct WM_APPCOMMAND to HWND {target_hwnd} failed: {e}")

        # 2. Only fall back to global hardware media key if direct window messaging was not dispatched
        # (sending both causes double-toggles / double-skips on players handling both events)
        if dispatched:
            return True
        return self._send_media_key(action)

    def _get_action_success_msg(self, action: str) -> str:
        action = action.lower().strip()
        if action in ("play", "resume"):
            return "Resumed playback."
        elif action == "pause":
            return "Paused playback."
        elif action in ("toggle", "toggle_play_pause"):
            return "Toggled playback."
        elif action in ("next", "skip", "next_track"):
            return "Skipped to next track."
        elif action in ("previous", "prev", "previous_track"):
            return "Returned to previous track."
        elif action in ("stop", "close"):
            return "Stopped media playback."
        elif action in ("like", "thumbs_up"):
            return "Liked track."
        elif action in ("show_media_full", "media_full", "open_media_full"):
            return "Switched to Full Media Mode."
        elif action in ("show_pip", "pip_on"):
            return "Showing video Picture-in-Picture."
        elif action in ("hide_pip", "pip_off", "exit_media", "exit_media_mode"):
            return "Video hidden."
        return f"Executed {action}."

    # --- SMTC helpers ---
    def _parse_playback_type(self, playback_info: Any, media_props: Any) -> str:
        type_map = {0: "Unknown", 1: "Music", 2: "Video", 3: "Image"}
        for obj in (playback_info, media_props):
            if obj is None:
                continue
            try:
                raw = getattr(obj, "playback_type", None)
            except Exception:
                continue
            if raw is not None:
                try:
                    val = getattr(raw, "value", raw)
                    mapped = type_map.get(int(val), "Unknown")
                    if mapped != "Unknown":
                        return mapped
                except Exception:
                    pass
        return "Unknown"

    async def _extract_thumbnail_data_url(
        self,
        media_props: Any,
        cache_key: Tuple[str, str, str],
    ) -> str:
        if cache_key in self._thumb_cache:
            self._thumb_cache.move_to_end(cache_key)
            return self._thumb_cache[cache_key]
        if not WINRT_STREAMS_AVAILABLE or media_props is None:
            return ""
        thumb = getattr(media_props, "thumbnail", None)
        if thumb is None:
            return ""
        try:
            stream = await thumb.open_read_async()
            if stream is None:
                return ""
            try:
                size = int(getattr(stream, "size", 0) or 0)
                if size <= 0 or size > 2 * 1024 * 1024:
                    return ""
                reader = DataReader(stream)
                await reader.load_async(size)
                buf = bytearray(size)
                reader.read_bytes(buf)
                try:
                    reader.detach_stream()
                except Exception:
                    pass
                ctype = str(getattr(stream, "content_type", "") or "").strip()
                if not ctype.startswith("image/"):
                    ctype = "image/png" if buf[:4] == b"\x89PNG" else "image/jpeg"
                data_url = f"data:{ctype};base64,{base64.b64encode(bytes(buf)).decode('ascii')}"
                self._thumb_cache[cache_key] = data_url
                self._thumb_cache.move_to_end(cache_key)
                while len(self._thumb_cache) > 12:
                    self._thumb_cache.popitem(last=False)
                return data_url
            finally:
                try:
                    stream.close()
                except Exception:
                    pass
        except Exception as exc:
            logger.debug(f"[MEDIA] Thumbnail read failed: {exc}")
            return ""

    # --- Per-App Volume Control via pycaw ---
    def _find_pycaw_sessions(self, source_app_id: str):
        app_low = str(source_app_id or "").strip().lower()
        if not app_low:
            return []
        tokens = [app_low]
        if "!" in app_low:
            tokens.append(app_low.split("!")[0])
        if app_low.endswith(".exe"):
            tokens.append(app_low[:-4])
        for alias in ("chrome", "msedge", "edge", "firefox", "spotify", "vlc", "opera", "brave", "music", "webview"):
            if alias in app_low and alias not in tokens:
                tokens.append(alias)

        try:
            try:
                from pycaw.pycaw import AudioUtilities, ISimpleAudioVolume
            except OSError as e:
                if getattr(e, "winerror", None) == -2147417850 or "Cannot change thread mode" in str(e):
                    import sys
                    sys.coinit_flags = 0
                    from pycaw.pycaw import AudioUtilities, ISimpleAudioVolume
                else:
                    return []
        except Exception:
            return []

        matched = []
        try:
            sessions = AudioUtilities.GetAllSessions()
            for s in sessions or []:
                try:
                    proc = getattr(s, "Process", None)
                    pname = (proc.name() if proc is not None else "") or ""
                    p_low = pname.lower()
                    if not p_low:
                        continue
                    if any(tok and (tok in p_low or p_low.replace(".exe", "") == tok) for tok in tokens):
                        vol = s._ctl.QueryInterface(ISimpleAudioVolume)
                        if vol is not None:
                            matched.append(vol)
                except Exception:
                    continue
        except Exception as exc:
            logger.debug(f"[MEDIA] pycaw session scan failed: {exc}")
        return matched

    def get_external_app_volume(self, source_app_id: str) -> Optional[int]:
        vols = self._find_pycaw_sessions(source_app_id)
        if not vols:
            return None
        try:
            return int(round(max(0.0, min(1.0, float(vols[0].GetMasterVolume()))) * 100))
        except Exception:
            return None

    def set_external_app_volume(self, source_app_id: str, pct: int) -> bool:
        clamped = max(0, min(100, int(pct)))
        vols = self._find_pycaw_sessions(source_app_id)
        if not vols:
            return False
        ok = False
        level = float(clamped) / 100.0
        for v in vols:
            try:
                v.SetMasterVolume(level, None)
                v.SetMute(clamped <= 0, None)
                ok = True
            except Exception:
                pass
        return ok

    # --- Metadata Query ---
    def _infer_browser_window_hint(self, app_id: str, title: str) -> str:
        """For generic browser SMTC sessions, matches window title to identify site (YouTube, YouTube TV, Netflix, etc.)."""
        app_low = str(app_id or "").lower()
        if not any(b in app_low for b in ("chrome", "msedge", "edge", "brave", "firefox", "opera")):
            return ""
        t_low = str(title or "").strip().lower()
        if not t_low:
            return ""
        try:
            import win32gui

            matched_titles = []

            def _cb(hwnd, _):
                try:
                    if win32gui.IsWindowVisible(hwnd) or win32gui.IsIconic(hwnd):
                        wtitle = (win32gui.GetWindowText(hwnd) or "").strip()
                        if wtitle and t_low[:24] in wtitle.lower():
                            matched_titles.append(wtitle)
                except Exception:
                    pass
                return True

            win32gui.EnumWindows(_cb, None)
            if matched_titles:
                return " ".join(matched_titles[:2])
        except Exception:
            pass
        return ""

    async def get_current_media_info(self) -> Optional[MediaTrackInfo]:
        """Retrieves current track title, artist, album, and playback status."""
        if self.in_app_service is not None and self.in_app_service.is_active():
            st = await asyncio.to_thread(self.in_app_service.get_now_playing_state)
            if st and st.get("active"):
                return MediaTrackInfo(
                    title=st.get("title", "Unknown Title"),
                    artist=st.get("artist", "Unknown Artist"),
                    album_title=st.get("album_title", ""),
                    playback_status=st.get("playback_status", "Playing"),
                    source_app_id="Soleneth.InAppPlayer",
                    artwork_url=st.get("artwork_url", ""),
                    media_kind=st.get("tab_kind", "music"),
                    source="in_app",
                    service_key=st.get("service_key", ""),
                    service_label=st.get("service_label", ""),
                )

        # 1. Primary: Try WinRT SMTC session
        if self.is_supported():
            async with self._get_async_lock():
                try:
                    session = await self._resolve_session()
                    if session:
                        playback_info = session.get_playback_info()
                        status_str = "Unknown"
                        if playback_info:
                            status_str = self._parse_playback_status(playback_info.playback_status)

                        media_props = await session.try_get_media_properties_async()
                        if media_props and (media_props.title or "").strip():
                            app_id = ""
                            try:
                                app_id = session.source_app_user_model_id or ""
                            except Exception:
                                pass
                            title = media_props.title or "Unknown Title"
                            artist = media_props.artist or "Unknown Artist"
                            ptype = self._parse_playback_type(playback_info, media_props)
                            mkind = classify_media_kind(app_id, title, artist, ptype)
                            return MediaTrackInfo(
                                title=title,
                                artist=artist,
                                album_title=media_props.album_title or "",
                                playback_status=status_str,
                                source_app_id=app_id,
                                media_kind=mkind,
                                source="external",
                                service_label=_friendly_service_label(app_id, title, artist),
                            )
                except Exception as e:
                    logger.debug(f"[MEDIA] WinRT query failed: {e}")

        # 2. Fallback: Inspect open window titles (YouTube Music PWA/Chrome, Spotify, etc.)
        window_info = self._get_window_title_media_info()
        if window_info:
            window_info.media_kind = classify_media_kind(
                window_info.source_app_id, window_info.title, window_info.artist
            )
            window_info.service_label = _friendly_service_label(
                window_info.source_app_id, window_info.title, window_info.artist
            )
            return window_info

        return None

    async def get_hud_media_state(self) -> Dict[str, Any]:
        """Returns unified now-playing state for the dynamic [Music] / [Video] HUD tab."""
        in_app_state = None
        if self.in_app_service is not None and self.in_app_service.is_active():
            in_app_state = await asyncio.to_thread(self.in_app_service.get_now_playing_state)
            if in_app_state and in_app_state.get("active"):
                # If JS metadata already gave us artwork + title, return immediately
                if in_app_state.get("artwork_url") and in_app_state.get("title"):
                    return in_app_state

        if not self.is_supported():
            return in_app_state if (in_app_state and in_app_state.get("active")) else {"active": False}

        async with self._get_async_lock():
            try:
                session = await self._resolve_session()
                if not session:
                    return in_app_state if (in_app_state and in_app_state.get("active")) else {"active": False}

                app_id = ""
                try:
                    app_id = str(session.source_app_user_model_id or "")
                except Exception:
                    pass

                pinfo = session.get_playback_info()
                status_str = self._parse_playback_status(pinfo.playback_status) if pinfo else "Unknown"
                mprops = await session.try_get_media_properties_async()
                title = str(getattr(mprops, "title", "") or "").strip() if mprops else ""
                artist = str(getattr(mprops, "artist", "") or "").strip() if mprops else ""
                album = str(getattr(mprops, "album_title", "") or "").strip() if mprops else ""

                # If in-app player is already active, backfill any missing JS metadata/art from SMTC
                if in_app_state and in_app_state.get("active"):
                    if title and not in_app_state.get("title"):
                        in_app_state["title"] = title
                    if artist and not in_app_state.get("artist"):
                        in_app_state["artist"] = artist
                    if not in_app_state.get("artwork_url") and mprops is not None:
                        in_app_state["artwork_url"] = await self._extract_thumbnail_data_url(
                            mprops, (app_id, title, artist)
                        )
                    return in_app_state

                if status_str not in ("Playing", "Paused") or not title:
                    return {"active": False}

                is_webview2 = "msedgewebview2" in app_id.lower()
                sig = (app_id.lower(), title.lower())
                if status_str == "Playing":
                    if self._dismissed_external_sig is not None:
                        self._dismissed_external_sig = None
                elif status_str == "Paused" and self._dismissed_external_sig == sig:
                    return {"active": False}

                art_url = await self._extract_thumbnail_data_url(mprops, (app_id, title, artist))

                # Auto-adopt manual playback started inside Soleneth's own media window
                if (
                    is_webview2
                    and status_str == "Playing"
                    and self.in_app_service is not None
                    and hasattr(self.in_app_service, "adopt_manual_playback")
                ):
                    adopted = await asyncio.to_thread(
                        self.in_app_service.adopt_manual_playback, title, artist, art_url
                    )
                    if adopted and adopted.get("active"):
                        return adopted

                ptype = self._parse_playback_type(pinfo, mprops)
                hint = self._infer_browser_window_hint(app_id, title)
                mkind = classify_media_kind(f"{app_id} {hint}", title, artist, ptype)
                svc_label = _friendly_service_label(f"{app_id} {hint}", title, artist)
                vol = await asyncio.to_thread(self.get_external_app_volume, app_id)

                return {
                    "active": True,
                    "tab_kind": mkind,
                    "source": "external",
                    "source_app_id": app_id,
                    "service_key": "",
                    "service_label": svc_label,
                    "title": title,
                    "artist": artist or svc_label,
                    "album_title": album,
                    "artwork_url": art_url,
                    "playback_status": status_str,
                    "volume": vol,
                    "liked": False,
                    "can_like": False,
                    "can_pip": False,
                    "is_pip": False,
                }
            except Exception as exc:
                logger.debug(f"[MEDIA] get_hud_media_state failed: {exc}")
                return in_app_state if (in_app_state and in_app_state.get("active")) else {"active": False}

    @staticmethod
    def _parse_action_and_value(action: str) -> Tuple[str, Optional[int]]:
        raw = str(action or "").strip().lower()
        if ":" not in raw:
            return raw, None
        act, val_s = raw.split(":", 1)
        try:
            return act.strip(), int(float(val_s.strip()))
        except Exception:
            return act.strip(), None

    @staticmethod
    def _timedelta_to_ticks(val: Any) -> Optional[int]:
        if val is None:
            return None
        try:
            if hasattr(val, "total_seconds"):
                return int(round(val.total_seconds() * 10_000_000))
            if hasattr(val, "duration"):
                return int(val.duration)
            return int(val)
        except Exception:
            return None

    # --- Transport Commands ---
    async def execute_transport_command(self, action: str, fallback_to_media_key: bool = True) -> Tuple[bool, str]:
        """
        Executes a playback transport action:
        Supports play, pause, toggle, next, previous, stop, close, like, thumbs_up,
        show_pip, hide_pip, toggle_pip, show_media_full, show_hub, seek_forward[:sec],
        seek_back[:sec], restart, mute, unmute, volume_up[:delta], volume_down[:delta],
        and set_volume[:pct].
        Returns (success: bool, status_message: str)
        """
        raw_action = str(action or "").strip().lower()
        base_action, val = self._parse_action_and_value(raw_action)
        msg = self._get_action_success_msg(base_action)

        # 0. In-app player takes priority whenever active (or for HUD media actions / stop while loaded)
        hud_actions = (
            "show_pip", "hide_pip", "toggle_pip", "pip_on", "pip_off",
            "exit_media", "exit_media_mode",
            "show_media_full", "media_full", "open_media_full", "show_hub", "media_hub",
        )
        if self.in_app_service is not None and (
            self.in_app_service.is_active()
            or base_action in hud_actions
            or (base_action in ("stop", "close") and bool(getattr(self.in_app_service, "_loaded_service", "")))
        ):
            ok, in_app_msg = await asyncio.to_thread(self.in_app_service.control, raw_action)
            if ok or base_action in hud_actions or base_action in ("like", "thumbs_up", "stop", "close"):
                return ok, in_app_msg

        if not self.is_supported() and not fallback_to_media_key:
            return False, "WinRT media controls are not available on this platform."

        # 1. Try WinRT SMTC session if available
        if self.is_supported():
            async with self._get_async_lock():
                session = await self._resolve_session()
                if session:
                    success = False
                    try:
                        app_id = ""
                        title = ""
                        try:
                            app_id = str(session.source_app_user_model_id or "").lower()
                            mp = await session.try_get_media_properties_async()
                            title = str(getattr(mp, "title", "") or "").lower() if mp else ""
                        except Exception:
                            pass

                        if base_action in ("play", "resume"):
                            self._dismissed_external_sig = None
                            success = await session.try_play_async()
                        elif base_action == "pause":
                            success = await session.try_pause_async()
                        elif base_action in ("toggle", "toggle_play_pause"):
                            self._dismissed_external_sig = None
                            success = await session.try_toggle_play_pause_async()
                        elif base_action in ("next", "skip", "next_track"):
                            success = await session.try_skip_next_async()
                        elif base_action in ("previous", "prev", "previous_track"):
                            success = await session.try_skip_previous_async()
                        elif base_action in ("seek_forward", "fast_forward", "seek_back", "rewind", "restart", "start_over"):
                            tl = session.get_timeline_properties()
                            pos_ticks = self._timedelta_to_ticks(getattr(tl, "position", None))
                            start_ticks = self._timedelta_to_ticks(getattr(tl, "start_time", None)) or 0
                            end_ticks = self._timedelta_to_ticks(getattr(tl, "end_time", None))
                            if base_action in ("restart", "start_over"):
                                target_ticks = start_ticks
                                msg = "Restarted playback."
                            elif pos_ticks is not None:
                                secs = max(1, min(300, int(val if val is not None else 15)))
                                delta_ticks = secs * 10_000_000
                                if base_action in ("seek_forward", "fast_forward"):
                                    target_ticks = pos_ticks + delta_ticks
                                    if end_ticks is not None and end_ticks > start_ticks:
                                        target_ticks = min(end_ticks, target_ticks)
                                    msg = f"Skipped ahead {secs} seconds."
                                else:
                                    target_ticks = max(start_ticks, pos_ticks - delta_ticks)
                                    msg = f"Rewound {secs} seconds."
                            else:
                                return False, "Active media player does not report timeline position."
                            success = bool(await session.try_change_playback_position_async(int(target_ticks)))
                        elif base_action in ("mute", "unmute", "volume_up", "volume_down", "set_volume"):
                            cur_vol = await asyncio.to_thread(self.get_external_app_volume, app_id)
                            if cur_vol is None:
                                cur_vol = 80
                            if base_action == "mute":
                                if cur_vol > 0:
                                    self._external_pre_mute_vol[app_id] = int(cur_vol)
                                target_vol = 0
                                msg = "Muted media."
                            elif base_action == "unmute":
                                target_vol = self._external_pre_mute_vol.get(app_id, cur_vol if cur_vol > 0 else 80)
                                msg = "Unmuted media."
                            elif base_action == "volume_up":
                                delta = max(1, min(100, int(val if val is not None else 15)))
                                target_vol = min(100, int(cur_vol) + delta)
                                msg = f"Media volume set to {target_vol}%."
                            elif base_action == "volume_down":
                                delta = max(1, min(100, int(val if val is not None else 15)))
                                target_vol = max(0, int(cur_vol) - delta)
                                msg = f"Media volume set to {target_vol}%."
                            else:
                                target_vol = max(0, min(100, int(val if val is not None else 80)))
                                msg = f"Media volume set to {target_vol}%."
                            await asyncio.to_thread(self.set_external_app_volume, app_id, target_vol)
                            return True, msg
                        elif base_action in ("stop", "close"):
                            self._dismissed_external_sig = (app_id, title)
                            try:
                                success = await session.try_pause_async()
                            except Exception:
                                success = False
                            if not success:
                                try:
                                    success = await session.try_stop_async()
                                except Exception:
                                    success = False
                            # Dismiss HUD tab immediately even if external app already paused
                            self._emit_state({"active": False})
                            logger.info(f"[MEDIA] External media dismissed via '{raw_action}'.")
                            return True, msg
                        else:
                            return False, f"Unsupported media command: '{raw_action}'."

                        if success:
                            logger.info(f"[MEDIA] Command '{raw_action}' succeeded via WinRT SMTC.")
                            return True, msg
                    except Exception as e:
                        logger.debug(f"[MEDIA] SMTC transport failed: {e}")

        # 2. Fallback: Direct WM_APPCOMMAND to target media window + hardware media key
        if fallback_to_media_key:
            target_hwnd, info = self._find_media_window()
            if base_action in ("stop", "close"):
                if info:
                    self._dismissed_external_sig = ((info.source_app_id or "").lower(), (info.title or "").lower())
                self._send_media_command("stop", target_hwnd=target_hwnd)
                self._emit_state({"active": False})
                return True, msg
            if self._send_media_command(base_action, target_hwnd=target_hwnd):
                logger.info(f"[MEDIA] Command '{raw_action}' succeeded via direct media command (HWND: {target_hwnd}).")
                return True, msg

        return False, "No active media playback session detected."

