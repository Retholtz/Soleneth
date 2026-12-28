"""
core/in_app_media_service.py - Embedded Edge WebView2 Streaming Media Service
Hosts a persistent child Microsoft.Web.WebView2.WinForms.WebView2 control directly
inside Soleneth's single floating HUD overlay window ("Soleneth Overlay").

Design guarantees:
  - Single OS window & single VR quad: NO separate media player OS window exists.
  - Child WebView2 is visible ONLY when the HUD is in Media Mode ("media"), flexing
    between two sub-modes:
      * "pip"  (compact borderless 16:9 corner video with hover-only drag/expand/back/close)
      * "full" (larger floating player for sign-in, playlists, and browsing)
  - In Dot / Mini / Normal / Max modes the child WebView2 is hidden (Visible=False)
    while audio continues seamlessly in the background.
  - Copies UserDataFolder and AdditionalBrowserArguments verbatim from the parent
    overlay WebView2 so both controls share one WebView2 Environment cleanly.
  - All WinForms & CoreWebView2 operations run strictly on the WinForms STA UI thread.
  - Every streaming service defaults to enabled=False so unconfigured users fall back
    automatically to opening their regular web browser.
"""

from __future__ import annotations

import json
import re
import threading
import time
import urllib.parse
from typing import Any, Callable, Dict, Optional, Tuple

import requests

from core.logger import get_logger

logger = get_logger("InAppMedia")

OVERLAY_WINDOW_TITLE = "Soleneth Overlay"
MEDIA_WINDOW_TITLE = OVERLAY_WINDOW_TITLE  # Backward-compatible alias

def build_service_icon_url(domain: str) -> str:
    """Returns a 64x64 runtime favicon URL for a streaming service domain."""
    d = str(domain or "").strip().lower()
    if not d:
        return ""
    return f"https://www.google.com/s2/favicons?domain={urllib.parse.quote(d, safe='')}&sz=64"


STREAMING_SERVICES: Dict[str, Dict[str, Any]] = {
    # Music Services
    "youtube_music": {
        "key": "youtube_music",
        "label": "YouTube Music",
        "media_kind": "music",
        "url": "https://music.youtube.com",
        "cookie_hosts": ["https://music.youtube.com"],
        "can_pip": True,
        "icon": "🎵",
        "icon_domain": "music.youtube.com",
        "brand_color": "#FF0000",
        "badge_text": "YM",
    },
    "pandora": {
        "key": "pandora",
        "label": "Pandora",
        "media_kind": "music",
        "url": "https://www.pandora.com",
        "cookie_hosts": ["https://www.pandora.com"],
        "can_pip": False,
        "icon": "📻",
        "icon_domain": "pandora.com",
        "brand_color": "#00A0EE",
        "badge_text": "P",
    },
    "spotify": {
        "key": "spotify",
        "label": "Spotify",
        "media_kind": "music",
        "url": "https://open.spotify.com",
        "cookie_hosts": ["https://open.spotify.com", "https://accounts.spotify.com"],
        "can_pip": False,
        "icon": "🎧",
        "icon_domain": "open.spotify.com",
        "brand_color": "#1DB954",
        "badge_text": "S",
    },
    "apple_music": {
        "key": "apple_music",
        "label": "Apple Music",
        "media_kind": "music",
        "url": "https://music.apple.com",
        "cookie_hosts": ["https://music.apple.com"],
        "can_pip": False,
        "icon": "🍎",
        "icon_domain": "music.apple.com",
        "brand_color": "#FA243C",
        "badge_text": "AM",
    },
    # Video & Live TV Services
    "youtube": {
        "key": "youtube",
        "label": "YouTube",
        "media_kind": "video",
        "url": "https://www.youtube.com",
        "cookie_hosts": ["https://www.youtube.com"],
        "can_pip": True,
        "icon": "▶️",
        "icon_domain": "youtube.com",
        "brand_color": "#FF0000",
        "badge_text": "YT",
    },
    "youtube_tv": {
        "key": "youtube_tv",
        "label": "YouTube TV",
        "media_kind": "video",
        "url": "https://tv.youtube.com",
        "cookie_hosts": ["https://tv.youtube.com"],
        "can_pip": True,
        "icon": "📺",
        "icon_domain": "tv.youtube.com",
        "brand_color": "#FF0000",
        "badge_text": "TV",
    },
    "netflix": {
        "key": "netflix",
        "label": "Netflix",
        "media_kind": "video",
        "url": "https://www.netflix.com",
        "cookie_hosts": ["https://www.netflix.com"],
        "can_pip": True,
        "icon": "🎬",
        "icon_domain": "netflix.com",
        "brand_color": "#E50914",
        "badge_text": "N",
    },
    "amazon_prime": {
        "key": "amazon_prime",
        "label": "Amazon Prime",
        "media_kind": "video",
        "url": "https://www.amazon.com/gp/video/storefront",
        "cookie_hosts": ["https://www.amazon.com", "https://www.primevideo.com"],
        "can_pip": True,
        "icon": "🎞️",
        "icon_domain": "primevideo.com",
        "brand_color": "#00A8E1",
        "badge_text": "PV",
    },
    "disney_plus": {
        "key": "disney_plus",
        "label": "Disney+",
        "media_kind": "video",
        "url": "https://www.disneyplus.com",
        "cookie_hosts": ["https://www.disneyplus.com"],
        "can_pip": True,
        "icon": "✨",
        "icon_domain": "disneyplus.com",
        "brand_color": "#113CCF",
        "badge_text": "D+",
    },
    "hulu": {
        "key": "hulu",
        "label": "Hulu",
        "media_kind": "video",
        "url": "https://www.hulu.com",
        "cookie_hosts": ["https://www.hulu.com"],
        "can_pip": True,
        "icon": "🟢",
        "icon_domain": "hulu.com",
        "brand_color": "#1CE783",
        "badge_text": "h",
    },
    "espn": {
        "key": "espn",
        "label": "ESPN",
        "media_kind": "video",
        "url": "https://www.espn.com/watch/",
        "cookie_hosts": ["https://www.espn.com"],
        "can_pip": True,
        "icon": "🏈",
        "icon_domain": "espn.com",
        "brand_color": "#E52534",
        "badge_text": "E",
    },
    "twitch": {
        "key": "twitch",
        "label": "Twitch",
        "media_kind": "video",
        "url": "https://www.twitch.tv",
        "cookie_hosts": ["https://www.twitch.tv"],
        "can_pip": True,
        "icon": "🟣",
        "icon_domain": "twitch.tv",
        "brand_color": "#9146FF",
        "badge_text": "Tw",
    },
    "max": {
        "key": "max",
        "label": "Max",
        "media_kind": "video",
        "url": "https://play.max.com",
        "cookie_hosts": ["https://play.max.com", "https://www.max.com"],
        "can_pip": True,
        "icon": "🎭",
        "icon_domain": "max.com",
        "brand_color": "#002BE7",
        "badge_text": "M",
    },
    "peacock": {
        "key": "peacock",
        "label": "Peacock",
        "media_kind": "video",
        "url": "https://www.peacocktv.com",
        "cookie_hosts": ["https://www.peacocktv.com"],
        "can_pip": True,
        "icon": "🦚",
        "icon_domain": "peacocktv.com",
        "brand_color": "#F5B700",
        "badge_text": "Pk",
    },
    "paramount_plus": {
        "key": "paramount_plus",
        "label": "Paramount+",
        "media_kind": "video",
        "url": "https://www.paramountplus.com",
        "cookie_hosts": ["https://www.paramountplus.com"],
        "can_pip": True,
        "icon": "⛰️",
        "icon_domain": "paramountplus.com",
        "brand_color": "#0064FF",
        "badge_text": "P+",
    },
    "apple_tv": {
        "key": "apple_tv",
        "label": "Apple TV+",
        "media_kind": "video",
        "url": "https://tv.apple.com",
        "cookie_hosts": ["https://tv.apple.com", "https://idmsa.apple.com"],
        "can_pip": True,
        "icon": "📺",
        "icon_domain": "tv.apple.com",
        "brand_color": "#A3AAAE",
        "badge_text": "TV+",
    },
}

for _svc_meta in STREAMING_SERVICES.values():
    _svc_meta["icon_url"] = build_service_icon_url(_svc_meta.get("icon_domain", ""))

SERVICE_ORDER = [
    "youtube_music",
    "pandora",
    "spotify",
    "apple_music",
    "youtube",
    "youtube_tv",
    "netflix",
    "amazon_prime",
    "disney_plus",
    "hulu",
    "espn",
    "twitch",
    "max",
    "peacock",
    "paramount_plus",
    "apple_tv",
]

_VIDEO_STREAMERS = {
    "netflix",
    "amazon_prime",
    "disney_plus",
    "hulu",
    "espn",
    "twitch",
    "max",
    "peacock",
    "paramount_plus",
    "apple_tv",
}

_SERVICE_ALIASES = {
    "youtube_music": "youtube_music",
    "ytmusic": "youtube_music",
    "yt_music": "youtube_music",
    "music": "youtube_music",
    "pandora": "pandora",
    "spotify": "spotify",
    "apple_music": "apple_music",
    "applemusic": "apple_music",
    "apple": "apple_music",
    "youtube": "youtube",
    "yt": "youtube",
    "youtube_tv": "youtube_tv",
    "yttv": "youtube_tv",
    "yt_tv": "youtube_tv",
    "netflix": "netflix",
    "amazon_prime": "amazon_prime",
    "amazon_prime_video": "amazon_prime",
    "prime_video": "amazon_prime",
    "primevideo": "amazon_prime",
    "prime": "amazon_prime",
    "amazon": "amazon_prime",
    "disney_plus": "disney_plus",
    "disneyplus": "disney_plus",
    "disney": "disney_plus",
    "hulu": "hulu",
    "espn": "espn",
    "espn_plus": "espn",
    "espnplus": "espn",
    "twitch": "twitch",
    "max": "max",
    "hbo": "max",
    "hbo_max": "max",
    "hbomax": "max",
    "peacock": "peacock",
    "peacock_tv": "peacock",
    "peacocktv": "peacock",
    "paramount_plus": "paramount_plus",
    "paramountplus": "paramount_plus",
    "paramount": "paramount_plus",
    "apple_tv": "apple_tv",
    "appletv": "apple_tv",
    "apple_tv_plus": "apple_tv",
    "appletvplus": "apple_tv",
    "apple_tv+": "apple_tv",
}

_MOOD_KEYWORDS = (
    "classical",
    "music",
    "playlist",
    "mix",
    "radio",
    "ambient",
    "jazz",
    "lo-fi",
    "lofi",
    "piano",
    "strings",
    "string",
    "instrumental",
    "chill",
    "study",
    "workout",
    "relaxing",
    "focus",
    "soundtrack",
    "beats",
    "acoustic",
    "orchestra",
    "symphony",
    "baroque",
    "sleep",
    "calm",
)

# Win32 constants
_WM_NCLBUTTONDOWN = 0x00A1
_HTCAPTION = 2

_CACHED_USER32 = None
_HOOKS_INSTALLED = False
_REGISTERED_MEDIA_SERVICE: Optional["InAppMediaService"] = None
_REGISTERED_OVERLAY_TITLE: str = OVERLAY_WINDOW_TITLE


def normalize_service_key(name: Optional[str], default: str = "youtube_music") -> str:
    if not name:
        return default if default in STREAMING_SERVICES else "youtube_music"
    cleaned = str(name).strip().lower().replace("-", "_").replace(" ", "_")
    if cleaned in ("", "default", "auto"):
        return default if default in STREAMING_SERVICES else "youtube_music"
    return _SERVICE_ALIASES.get(cleaned, cleaned)


def detect_service_from_url(url: str) -> Optional[str]:
    """Infers the canonical streaming service key from a live page URL."""
    raw = str(url or "").strip().lower()
    if not raw or raw == "about:blank":
        return None
    try:
        parsed = urllib.parse.urlparse(raw)
        host = (parsed.hostname or "").lower()
        path = (parsed.path or "").lower()
    except Exception:
        host = raw
        path = ""
    if not host:
        return None
    if host.startswith("music.youtube.") or ".music.youtube." in host:
        return "youtube_music"
    if host.startswith("tv.youtube.") or ".tv.youtube." in host:
        return "youtube_tv"
    if host == "youtu.be" or "youtube.com" in host or "youtube-nocookie.com" in host:
        return "youtube"
    if "spotify.com" in host:
        return "spotify"
    if "pandora.com" in host:
        return "pandora"
    if "music.apple.com" in host:
        return "apple_music"
    if "tv.apple.com" in host:
        return "apple_tv"
    if "netflix.com" in host:
        return "netflix"
    if "primevideo.com" in host or ("amazon." in host and ("/gp/video" in path or "/video" in path or "instant-video" in raw)):
        return "amazon_prime"
    if "disneyplus.com" in host:
        return "disney_plus"
    if "hulu.com" in host:
        return "hulu"
    if "espn.com" in host:
        return "espn"
    if "twitch.tv" in host:
        return "twitch"
    if "max.com" in host:
        return "max"
    if "peacocktv.com" in host:
        return "peacock"
    if "paramountplus.com" in host:
        return "paramount_plus"
    return None


def _get_user32():
    global _CACHED_USER32
    if _CACHED_USER32 is not None:
        return _CACHED_USER32
    import ctypes
    from ctypes import wintypes

    u32 = ctypes.WinDLL("user32", use_last_error=True)
    u32.GetDpiForWindow.argtypes = [wintypes.HWND]
    u32.GetDpiForWindow.restype = wintypes.UINT
    u32.ReleaseCapture.argtypes = []
    u32.ReleaseCapture.restype = wintypes.BOOL
    u32.SendMessageW.argtypes = [wintypes.HWND, ctypes.c_uint, wintypes.WPARAM, wintypes.LPARAM]
    u32.SendMessageW.restype = wintypes.LPARAM
    _CACHED_USER32 = u32
    return u32


def _get_dpi_scale(hwnd: int) -> float:
    try:
        if hwnd:
            dpi = int(_get_user32().GetDpiForWindow(hwnd))
            if dpi > 0:
                return dpi / 96.0
    except Exception:
        pass
    return 1.0


def register_active_media_service(service: "InAppMediaService") -> None:
    global _REGISTERED_MEDIA_SERVICE
    _REGISTERED_MEDIA_SERVICE = service


def install_edgechrome_media_hooks(overlay_window_title: str = OVERLAY_WINDOW_TITLE) -> None:
    """
    Idempotently hooks EdgeChrome.on_webview_ready for the floating HUD overlay window
    to embed a hidden child WebView2 control inside the same WinForms Form.
    All other Soleneth windows remain completely unaffected.
    """
    global _HOOKS_INSTALLED, _REGISTERED_OVERLAY_TITLE
    _REGISTERED_OVERLAY_TITLE = overlay_window_title
    if _HOOKS_INSTALLED:
        return

    try:
        import webview.platforms.edgechromium as ec
    except Exception as exc:
        logger.debug(f"[IN-APP MEDIA] EdgeChrome module unavailable: {exc}")
        return

    orig_ready = ec.EdgeChrome.on_webview_ready

    def _patched_ready(self, sender, args):
        result = orig_ready(self, sender, args)
        try:
            if args.IsSuccess and getattr(self.pywebview_window, "title", "") == _REGISTERED_OVERLAY_TITLE:
                _create_embedded_media_webview(
                    parent_edge=self,
                    parent_form=self.form,
                    parent_wv=sender,
                )
        except Exception as exc:
            logger.warning(f"[IN-APP MEDIA] Failed embedding child Media WebView2: {exc}")
        return result

    ec.EdgeChrome.on_webview_ready = _patched_ready
    _HOOKS_INSTALLED = True
    logger.info(f"[IN-APP MEDIA] Installed embedded Media WebView2 hook on '{overlay_window_title}'.")


_CHILD_WV_CREATED_FORMS: set = set()


def _should_recover_process_failed(
    kind_str: str,
    source_url: str,
    last_ts: float,
    now_ts: float,
    cooldown: float = 5.0,
) -> bool:
    """Returns True when a child WebView2 renderer crash should trigger a one-shot reload."""
    kind = str(kind_str or "")
    if "BrowserProcessExited" in kind or "RenderProcess" not in kind:
        return False
    url = str(source_url or "").strip().lower()
    if not url.startswith(("http://", "https://")):
        return False
    return (float(now_ts) - float(last_ts)) >= float(cooldown)


def _create_embedded_media_webview(parent_edge: Any, parent_form: Any, parent_wv: Any) -> None:
    """Creates the hidden child WebView2 inside overlay_window's Form on the STA UI thread."""
    if parent_form is None:
        return
    fid = id(parent_form)
    if fid in _CHILD_WV_CREATED_FORMS:
        return
    _CHILD_WV_CREATED_FORMS.add(fid)

    try:
        import System.Drawing as SD
        from Microsoft.Web.WebView2.WinForms import (
            CoreWebView2CreationProperties,
            WebView2,
        )
    except Exception as exc:
        logger.warning(f"[IN-APP MEDIA] Could not import WinForms WebView2 types: {exc}")
        return

    svc = _REGISTERED_MEDIA_SERVICE
    hwnd = 0
    try:
        hwnd = int(parent_form.Handle.ToInt64())
    except Exception:
        pass

    child_wv = WebView2()
    props = CoreWebView2CreationProperties()
    try:
        parent_props = getattr(parent_wv, "CreationProperties", None)
        udf = getattr(parent_edge, "user_data_folder", None) or (
            getattr(parent_props, "UserDataFolder", None) if parent_props is not None else None
        )
        if udf:
            props.UserDataFolder = udf
        props.set_IsInPrivateModeEnabled(False)
        extra_args = getattr(parent_props, "AdditionalBrowserArguments", None) if parent_props is not None else None
        if extra_args:
            props.AdditionalBrowserArguments = extra_args
    except Exception as exc:
        logger.debug(f"[IN-APP MEDIA] Copying CreationProperties partial: {exc}")

    child_wv.CreationProperties = props
    child_wv.Visible = False
    child_wv.Bounds = SD.Rectangle(0, 0, 1, 1)
    child_wv.DefaultBackgroundColor = SD.Color.FromArgb(255, 15, 19, 28)

    parent_form.Controls.Add(child_wv)
    child_wv.BringToFront()

    sync_sched = getattr(parent_edge, "syncContextTaskScheduler", None)

    def _on_form_resize(s, e):
        s_ref = _REGISTERED_MEDIA_SERVICE
        if s_ref is not None and s_ref.is_child_visible():
            s_ref._apply_child_bounds_ui()

    try:
        parent_form.Resize += _on_form_resize
    except Exception:
        pass

    if svc is not None:
        svc._attach_parent_handles(
            hwnd=hwnd,
            form=parent_form,
            child_wv=child_wv,
            sync_scheduler=sync_sched,
        )

    def _on_child_ready(sender, args):
        try:
            if not args.IsSuccess:
                logger.error(f"[IN-APP MEDIA] Child WebView2 init failed: {args.InitializationException}")
                return
            core = sender.CoreWebView2
            settings = core.Settings
            settings.AreDefaultScriptDialogsEnabled = True
            settings.IsScriptEnabled = True
            settings.IsWebMessageEnabled = True
            settings.IsZoomControlEnabled = True

            def _on_new_win(s, a):
                try:
                    a.Handled = True
                    uri = str(a.Uri or "").strip()
                    if uri.lower().startswith(("https://", "http://")):
                        core.Navigate(uri)
                    elif uri:
                        logger.debug(f"[IN-APP MEDIA] Ignored non-HTTP popup URI: {uri}")
                except Exception as ex:
                    logger.debug(f"[IN-APP MEDIA] Child popup redirect error: {ex}")

            core.NewWindowRequested += _on_new_win

            last_recovery = [0.0]

            def _on_process_failed(s, a):
                try:
                    kind_str = str(getattr(a, "ProcessFailedKind", ""))
                    reason_str = str(getattr(a, "Reason", ""))
                    src_url = str(getattr(core, "Source", "") or "").strip()
                    logger.warning(
                        f"[IN-APP MEDIA] Child WebView2 ProcessFailed "
                        f"(kind={kind_str}, reason={reason_str}, url={src_url})"
                    )
                    now = time.monotonic()
                    if _should_recover_process_failed(kind_str, src_url, last_recovery[0], now):
                        last_recovery[0] = now
                        s_ref = _REGISTERED_MEDIA_SERVICE
                        if s_ref is not None:
                            def _recover(target_url=src_url, svc_ref=s_ref):
                                time.sleep(0.35)
                                svc_ref._navigate_url(target_url)

                            threading.Thread(
                                target=_recover,
                                daemon=True,
                                name="Soleneth-MediaProcessRecover",
                            ).start()
                except Exception as ex:
                    logger.debug(f"[IN-APP MEDIA] ProcessFailed handler error: {ex}")

            try:
                core.ProcessFailed += _on_process_failed
            except Exception as ex:
                logger.debug(f"[IN-APP MEDIA] Could not hook ProcessFailed: {ex}")

            def _on_nav_completed(s, a):
                try:
                    s_ref = _REGISTERED_MEDIA_SERVICE
                    if s_ref is not None and s_ref.is_child_visible() and s_ref.get_media_submode() == "pip":
                        threading.Thread(
                            target=lambda: s_ref._apply_pip_css(True),
                            daemon=True,
                            name="Soleneth-PiPCSSReapply",
                        ).start()
                except Exception as ex:
                    logger.debug(f"[IN-APP MEDIA] NavigationCompleted PiP reapply error: {ex}")

            try:
                core.NavigationCompleted += _on_nav_completed
            except Exception as ex:
                logger.debug(f"[IN-APP MEDIA] Could not hook NavigationCompleted: {ex}")

            _attach_media_permission_hook(core)
            _attach_media_webmessage_hook(core, parent_form, _REGISTERED_MEDIA_SERVICE)

            s_ref = _REGISTERED_MEDIA_SERVICE
            if s_ref is not None:
                s_ref._attach_core_webview(core)
            logger.info(f"[IN-APP MEDIA] Embedded child Media WebView2 ready inside HUD (HWND=0x{hwnd:X}).")
        except Exception as exc:
            logger.warning(f"[IN-APP MEDIA] Child WebView2 ready handler error: {exc}")

    child_wv.CoreWebView2InitializationCompleted += _on_child_ready
    child_wv.EnsureCoreWebView2Async(None)


_hooked_perm_ids: set = set()
_hooked_msg_ids: set = set()


def _attach_media_permission_hook(core_wv2: Any) -> None:
    if core_wv2 is None or id(core_wv2) in _hooked_perm_ids:
        return
    try:
        from Microsoft.Web.WebView2.Core import (
            CoreWebView2PermissionKind,
            CoreWebView2PermissionState,
        )

        allow_state = CoreWebView2PermissionState.Allow
        allow_kinds = {
            str(CoreWebView2PermissionKind.Geolocation),
            str(CoreWebView2PermissionKind.Autoplay),
            str(CoreWebView2PermissionKind.MultipleAutomaticDownloads),
        }
    except Exception:
        allow_state = None
        allow_kinds = set()

    def _on_perm(sender, args):
        try:
            kind_str = str(args.PermissionKind)
            uri = str(args.Uri)
            if allow_state is not None and (
                kind_str in allow_kinds
                or "Geolocation" in kind_str
                or "Autoplay" in kind_str
                or "Media" in kind_str
            ):
                args.State = allow_state
                logger.debug(f"[IN-APP MEDIA] Allowed permission {kind_str} for {uri}")
        except Exception as exc:
            logger.debug(f"[IN-APP MEDIA] Permission handler error: {exc}")

    try:
        core_wv2.PermissionRequested += _on_perm
        _hooked_perm_ids.add(id(core_wv2))
    except Exception as exc:
        logger.debug(f"[IN-APP MEDIA] Failed attaching PermissionRequested: {exc}")


def _attach_media_webmessage_hook(core_wv2: Any, form: Any, service: Optional["InAppMediaService"]) -> None:
    if core_wv2 is None or id(core_wv2) in _hooked_msg_ids:
        return

    def _on_web_message(sender, args):
        try:
            raw = str(args.TryGetWebMessageAsString() or "")
        except Exception:
            try:
                raw = str(args.WebMessageAsJson or "").strip('"')
            except Exception:
                return
        if not raw.startswith("soleneth:"):
            return
        def _dispatch_async(svc_obj, act, pl=None):
            threading.Thread(
                target=svc_obj._emit_ui_action,
                args=(act, pl or {}),
                daemon=True,
                name=f"Soleneth-MediaUI-{act}",
            ).start()

        if raw == "soleneth:pip_drag":
            try:
                hwnd = int(form.Handle.ToInt64()) if form is not None else 0
                if hwnd:
                    u32 = _get_user32()
                    u32.ReleaseCapture()
                    u32.SendMessageW(hwnd, _WM_NCLBUTTONDOWN, _HTCAPTION, 0)
                    s_ref = _REGISTERED_MEDIA_SERVICE
                    if s_ref is not None:
                        _dispatch_async(s_ref, "save_media_position", {})
            except Exception as exc:
                logger.debug(f"[IN-APP MEDIA] PiP drag failed: {exc}")
        elif raw == "soleneth:pip_expand":
            s_ref = _REGISTERED_MEDIA_SERVICE
            if s_ref is not None:
                _dispatch_async(s_ref, "set_media_submode", {"submode": "full"})
        elif raw in ("soleneth:pip_back", "soleneth:pip_close"):
            s_ref = _REGISTERED_MEDIA_SERVICE
            if s_ref is not None:
                _dispatch_async(s_ref, "exit_media_mode", {})

    try:
        core_wv2.WebMessageReceived += _on_web_message
        _hooked_msg_ids.add(id(core_wv2))
    except Exception as exc:
        logger.debug(f"[IN-APP MEDIA] Failed attaching WebMessageReceived: {exc}")


def _resolve_ytmusic_audio_song(query: str) -> Optional[str]:
    """
    Queries YouTube Music's Songs-only search endpoint (WEB_REMIX) to pick an
    official studio audio track (MUSIC_VIDEO_TYPE_ATV) and avoid music videos.
    """
    clean_q = str(query or "").strip()
    if not clean_q:
        return None
    try:
        resp = requests.post(
            "https://music.youtube.com/youtubei/v1/search?prettyPrint=false",
            json={
                "context": {
                    "client": {
                        "clientName": "WEB_REMIX",
                        "clientVersion": "1.20250101.01.00",
                        "hl": "en",
                        "gl": "US",
                    }
                },
                "query": clean_q,
                "params": "EgWKAQIIAWoKEAkQBRAKEAMQBA%3D%3D",
            },
            headers={
                "User-Agent": (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
                ),
                "Origin": "https://music.youtube.com",
                "Referer": "https://music.youtube.com/",
            },
            timeout=6,
        )
        if not resp.ok or not resp.text:
            return None
        text = resp.text
        pairs = re.findall(r'"videoId":"([A-Za-z0-9_-]{11})"[^\}]{0,300}"musicVideoType":"([A-Z_]+)"', text)
        omv_ids = {vid for vid, mtype in pairs if mtype == "MUSIC_VIDEO_TYPE_OMV"}
        for vid, mtype in pairs:
            if mtype == "MUSIC_VIDEO_TYPE_ATV":
                return vid
        for vid in dict.fromkeys(re.findall(r'"videoId":"([A-Za-z0-9_-]{11})"', text)):
            if vid not in omv_ids:
                return vid
        return None
    except Exception as exc:
        logger.debug(f"[IN-APP MEDIA] YTMusic Songs-only resolve failed for '{clean_q}': {exc}")
        return None


def resolve_youtube_target(
    query: str,
    prefer_music: bool = True,
    radio_audio_only: bool = True,
) -> Dict[str, Any]:
    """
    Lightweight HTTP resolver (<1s) returning a videoId, optional playlistId,
    and whether the query represents a mood/genre/playlist mix.
    When prefer_music=True and radio_audio_only=True, queries YouTube Music's
    Songs-only index first to prefer studio audio tracks (ATV) with a continuous
    Radio queue (&list=RDAMVM<id>) and avoid music videos.
    """
    clean_q = str(query or "").strip()
    if not clean_q:
        return {"video_id": None, "playlist_id": None, "is_mix": False, "url": ""}

    q_lower = clean_q.lower()
    is_mix = any(re.search(rf"\b{re.escape(kw)}\b", q_lower) for kw in _MOOD_KEYWORDS)
    audio_mode = bool(prefer_music and radio_audio_only)

    if audio_mode:
        atv_id = _resolve_ytmusic_audio_song(clean_q)
        if atv_id:
            return {
                "video_id": atv_id,
                "playlist_id": f"RDAMVM{atv_id}",
                "is_mix": True,
                "audio_only": True,
                "url": f"https://music.youtube.com/watch?v={atv_id}&list=RDAMVM{atv_id}",
            }

    search_q = clean_q
    if audio_mode and not any(tok in q_lower for tok in ("audio", "song", "music", "playlist", "mix")):
        search_q = f"{clean_q} official audio"
    elif prefer_music and not any(tok in q_lower for tok in ("song", "audio", "music", "playlist", "mix")):
        search_q = f"{clean_q} song"

    try:
        url = "https://www.youtube.com/results?search_query=" + urllib.parse.quote_plus(search_q)
        resp = requests.get(
            url,
            headers={
                "User-Agent": (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
                ),
                "Accept-Language": "en-US,en;q=0.9",
            },
            timeout=6,
        )
        if not resp.ok or not resp.text:
            return {"video_id": None, "playlist_id": None, "is_mix": is_mix or audio_mode, "audio_only": audio_mode, "url": ""}

        text = resp.text
        vids = list(dict.fromkeys(re.findall(r'"videoId":"([A-Za-z0-9_-]{11})"', text)))
        video_id = vids[0] if vids else None

        playlist_id = None
        if is_mix:
            pids = list(dict.fromkeys(re.findall(r'"playlistId":"(PL[A-Za-z0-9_-]{12,}|RDCLAK5uy_[A-Za-z0-9_-]+)"', text)))
            if pids:
                playlist_id = pids[0]

        if prefer_music:
            if video_id and (is_mix or audio_mode):
                target_url = f"https://music.youtube.com/watch?v={video_id}&list=RDAMVM{video_id}"
                if audio_mode:
                    playlist_id = f"RDAMVM{video_id}"
                    is_mix = True
            elif video_id:
                target_url = f"https://music.youtube.com/watch?v={video_id}"
            elif playlist_id:
                target_url = f"https://music.youtube.com/playlist?list={playlist_id}"
            else:
                target_url = f"https://music.youtube.com/search?q={urllib.parse.quote_plus(clean_q)}"
        else:
            if video_id:
                target_url = f"https://www.youtube.com/watch?v={video_id}"
            else:
                target_url = f"https://www.youtube.com/results?search_query={urllib.parse.quote_plus(clean_q)}"

        return {
            "video_id": video_id,
            "playlist_id": playlist_id,
            "is_mix": is_mix,
            "audio_only": audio_mode,
            "url": target_url,
        }
    except Exception as exc:
        logger.debug(f"[IN-APP MEDIA] YouTube resolve failed for '{clean_q}': {exc}")
        return {"video_id": None, "playlist_id": None, "is_mix": is_mix or audio_mode, "audio_only": audio_mode, "url": ""}


_PIP_CSS_TEXT = r"""
html, body {
  overflow: hidden !important;
  background: #000 !important;
  margin: 0 !important;
  padding: 0 !important;
}
#masthead-container, ytd-masthead, #secondary, #below, #comments,
ytd-mini-guide-renderer, tp-yt-app-drawer, ytmusic-nav-bar,
ytmusic-player-bar, #guide, .ytp-chrome-top, ytd-banner-promo-renderer,
#cinematics, .ytd-watch-flexy#cinematics {
  display: none !important;
}
#movie_player, ytmusic-player {
  position: fixed !important;
  inset: 0 !important;
  width: 100vw !important;
  height: 100vh !important;
  max-width: 100vw !important;
  max-height: 100vh !important;
  margin: 0 !important;
  padding: 0 !important;
  z-index: 99999 !important;
  background: #000 !important;
}
#movie_player .html5-video-container {
  position: fixed !important;
  top: 0 !important;
  left: 0 !important;
  width: 100vw !important;
  height: 100vh !important;
}
#movie_player video, ytmusic-player video {
  position: fixed !important;
  top: 0 !important;
  left: 0 !important;
  width: 100vw !important;
  height: 100vh !important;
  max-width: 100vw !important;
  max-height: 100vh !important;
  object-fit: contain !important;
  opacity: 1 !important;
  visibility: visible !important;
}
#movie_player .ytp-chrome-bottom {
  z-index: 100001 !important;
  left: 12px !important;
  width: calc(100vw - 24px) !important;
}
"""


class InAppMediaService:
    """Manages the embedded child WebView2 streaming player inside Soleneth's HUD overlay."""

    def __init__(
        self,
        settings: Optional[Dict[str, Any]] = None,
        on_state_change: Optional[Callable[[Dict[str, Any]], None]] = None,
        on_ui_action: Optional[Callable[[str, Dict[str, Any]], None]] = None,
    ):
        self._settings = settings if settings is not None else {}
        self._on_state_change = on_state_change
        self._on_ui_action = on_ui_action
        self._window = None  # Optional mock window used in unit tests
        self._hwnd: int = 0
        self._form = None
        self._child_wv = None
        self._core_wv2 = None
        self._sync_scheduler = None
        self._pending_nav_url: str = ""

        self._lock = threading.RLock()
        self._active: bool = False
        self._paused: bool = False
        self._active_service: str = ""
        self._loaded_service: str = ""
        self._active_media_kind: str = "music"
        self._media_submode: str = "pip"  # "pip" | "full"
        self._child_visible: bool = False
        self._hub_view: bool = False
        self._volume_pct: int = 80
        self._last_title: str = ""
        self._last_artist: str = ""
        self._last_artwork: str = ""
        self._last_liked: bool = False

        register_active_media_service(self)

    # --- Settings helpers ---
    def _ensure_streaming_cfg(self) -> Dict[str, Any]:
        if self._settings is None:
            self._settings = {}
        integrations = self._settings.setdefault("integrations", {})
        media_cfg = integrations.setdefault("media_controller", {})
        streaming_cfg = media_cfg.setdefault("in_app_streaming", {})
        streaming_cfg.setdefault("default_service", "youtube_music")
        streaming_cfg.setdefault("radio_audio_only", True)
        svcs = streaming_cfg.setdefault("services", {})
        for k in SERVICE_ORDER:
            entry = svcs.setdefault(k, {})
            entry.setdefault("enabled", False)
            entry.setdefault("signed_in", False)
        return streaming_cfg

    def _persist_settings(self) -> None:
        try:
            from core.config import save_settings

            save_settings(self._settings)
        except Exception as exc:
            logger.warning(f"[IN-APP MEDIA] Failed saving settings: {exc}")

    def set_settings(self, settings: Dict[str, Any]) -> None:
        self._settings = settings

    def set_state_change_callback(self, cb: Optional[Callable[[Dict[str, Any]], None]]) -> None:
        self._on_state_change = cb

    def set_ui_action_callback(self, cb: Optional[Callable[[str, Dict[str, Any]], None]]) -> None:
        self._on_ui_action = cb

    def _emit_state(self, state: Optional[Dict[str, Any]] = None) -> None:
        cb = self._on_state_change
        if not cb:
            return
        try:
            payload = state if state is not None else (self.get_now_playing_state() or {"active": False})
            cb(payload)
        except Exception as exc:
            logger.debug(f"[IN-APP MEDIA] State callback error: {exc}")

    def _emit_ui_action(self, action: str, payload: Optional[Dict[str, Any]] = None) -> None:
        cb = self._on_ui_action
        if not cb:
            return
        pl = payload if isinstance(payload, dict) else {}

        def _run():
            try:
                cb(action, pl)
            except Exception as exc:
                logger.debug(f"[IN-APP MEDIA] UI action '{action}' error: {exc}")

        # Never run UI-action callbacks synchronously on the WinForms STA UI thread,
        # because downstream set_mode() calls pywebview.evaluate_js() which blocks
        # waiting for the STA message pump and would deadlock the HUD.
        try:
            if self._form is not None and not getattr(self._form, "IsDisposed", False) and not getattr(self._form, "InvokeRequired", True):
                threading.Thread(
                    target=_run,
                    daemon=True,
                    name=f"Soleneth-MediaUIAction-{action}",
                ).start()
                return
        except Exception:
            pass
        _run()

    # --- Native handles & lifecycle ---
    def set_window(self, window: Any) -> None:
        """Accepts a mock window object for tests or fallback."""
        self._window = window
        register_active_media_service(self)

    def _attach_parent_handles(self, hwnd: int, form: Any, child_wv: Any, sync_scheduler: Any = None) -> None:
        self._hwnd = int(hwnd or 0)
        self._form = form
        self._child_wv = child_wv
        self._sync_scheduler = sync_scheduler

    def _attach_core_webview(self, core_wv2: Any) -> None:
        self._core_wv2 = core_wv2
        pending = ""
        with self._lock:
            if self._pending_nav_url:
                pending = self._pending_nav_url
                self._pending_nav_url = ""
        if pending:
            self._navigate_url(pending)
        if self._child_visible:
            self.sync_child_webview_layout(visible=True, submode=self._media_submode)

    def dispose_child_webview(self) -> None:
        """Cleanly disposes the embedded child WebView2 control on the WinForms STA thread."""
        child = self._child_wv
        self._child_wv = None
        self._core_wv2 = None
        self._child_visible = False
        if child is None:
            return
        try:
            if not getattr(child, "IsDisposed", False) and not getattr(child, "Disposing", False):
                child.Dispose()
        except Exception:
            pass

    def _get_hwnd(self) -> int:
        if self._hwnd:
            return self._hwnd
        try:
            if self._form is not None and hasattr(self._form, "Handle"):
                return int(self._form.Handle.ToInt64())
        except Exception:
            pass
        return 0

    def _begin_invoke_ui(self, fn: Callable[[], None]) -> bool:
        try:
            from System import Action

            target = self._form
            if target is None:
                return False
            if getattr(target, "IsDisposed", False) or getattr(target, "Disposing", False):
                return False
            if not getattr(target, "IsHandleCreated", True):
                return False
            if not getattr(target, "InvokeRequired", True):
                fn()
                return True
            target.BeginInvoke(Action(fn))
            return True
        except Exception as exc:
            logger.debug(f"[IN-APP MEDIA] BeginInvoke failed: {exc}")
            return False

    # --- Media Mode sub-mode & child WebView2 layout ---
    def get_media_submode(self) -> str:
        with self._lock:
            return self._media_submode

    def set_media_submode(self, submode: str) -> str:
        norm = "full" if str(submode or "").strip().lower() == "full" else "pip"
        with self._lock:
            self._media_submode = norm
        if self._child_visible:
            self.sync_child_webview_layout(visible=True, submode=norm)
        self._emit_state()
        return norm

    def is_child_visible(self) -> bool:
        with self._lock:
            return self._child_visible

    def _apply_child_bounds_ui(self) -> None:
        """Positions/sizes child_wv inside overlay_window's Form. Must run on WinForms UI thread."""
        child = self._child_wv
        form = self._form
        if child is None or form is None:
            return
        try:
            if getattr(child, "IsDisposed", False) or getattr(form, "IsDisposed", False):
                return
            import System.Drawing as SD

            with self._lock:
                vis = self._child_visible
                sub = self._media_submode

            if not vis:
                child.Visible = False
                child.Bounds = SD.Rectangle(0, 0, 1, 1)
                return

            hwnd = self._get_hwnd()
            scale = _get_dpi_scale(hwnd)
            cs = form.ClientSize
            cw = int(cs.Width)
            ch = int(cs.Height)

            pad = max(6, int(round(6 * scale)))
            if sub == "pip":
                top_y = pad
            else:
                top_y = max(34, int(round(38 * scale)))

            bw = max(1, cw - 2 * pad)
            bh = max(1, ch - top_y - pad)
            child.Bounds = SD.Rectangle(pad, top_y, bw, bh)
            child.Visible = True
            child.BringToFront()
        except Exception as exc:
            logger.debug(f"[IN-APP MEDIA] _apply_child_bounds_ui failed: {exc}")

    def refresh_child_bounds(self) -> None:
        """Lightweight bounds update during interactive resize without re-injecting PiP CSS."""
        if self._child_visible and self._form is not None and self._child_wv is not None:
            self._begin_invoke_ui(self._apply_child_bounds_ui)

    def sync_child_webview_layout(self, visible: bool, submode: Optional[str] = None) -> None:
        """Shows/hides and positions the embedded child Media WebView2 inside the HUD overlay."""
        with self._lock:
            self._child_visible = bool(visible)
            if submode in ("pip", "full"):
                self._media_submode = submode
            eff_sub = self._media_submode

        if self._form is not None and self._child_wv is not None:
            self._begin_invoke_ui(self._apply_child_bounds_ui)

        # Inject edge-to-edge PiP CSS + hover-only drag/expand/back/close ONLY in PiP submode
        if visible and eff_sub == "pip":
            self._apply_pip_css(True)
        else:
            self._apply_pip_css(False)

    def hide_window_safely(self) -> None:
        """Backward-compatible helper: hides the embedded child Media WebView2 without stopping audio."""
        self.sync_child_webview_layout(visible=False)

    def _navigate_url(self, url: str) -> None:
        target = str(url or "").strip()
        if not target:
            return
        if self._core_wv2 is not None and self._form is not None:
            def _nav():
                try:
                    self._core_wv2.Navigate(target)
                except Exception as exc:
                    logger.warning(f"[IN-APP MEDIA] CoreWebView2.Navigate('{target}') failed: {exc}")
            if self._begin_invoke_ui(_nav):
                return
        elif self._child_wv is not None:
            with self._lock:
                self._pending_nav_url = target
            return
        if self._window is not None:
            self._window.load_url(target)

    def _eval_js(self, script: str, timeout: float = 2.5) -> Any:
        if self._core_wv2 is not None and self._form is not None:
            try:
                from System import Action, String
                from System.Threading.Tasks import Task, TaskScheduler
            except Exception as exc:
                logger.debug(f"[IN-APP MEDIA] CLR task imports unavailable: {exc}")
            else:
                if not getattr(self._form, "InvokeRequired", True):
                    try:
                        self._core_wv2.ExecuteScriptAsync(script)
                    except Exception as exc:
                        logger.debug(f"[IN-APP MEDIA] Direct ExecuteScriptAsync failed: {exc}")
                    return None

                ev = threading.Event()
                holder: Dict[str, Any] = {"value": None}
                scheduler = self._sync_scheduler

                def _on_done(task):
                    try:
                        raw = task.Result
                        if raw is not None and raw != "null":
                            holder["value"] = json.loads(raw)
                    except Exception:
                        pass
                    finally:
                        ev.set()

                def _exec():
                    try:
                        t = self._core_wv2.ExecuteScriptAsync(script)
                        sched = scheduler if scheduler is not None else TaskScheduler.FromCurrentSynchronizationContext()
                        t.ContinueWith(Action[Task[String]](_on_done), sched)
                    except Exception as exc:
                        logger.debug(f"[IN-APP MEDIA] ExecuteScriptAsync failed: {exc}")
                        ev.set()

                if self._begin_invoke_ui(_exec):
                    ev.wait(timeout)
                    return holder["value"]
                return None

        if self._window is None:
            return None
        try:
            return self._window.evaluate_js(script)
        except Exception as exc:
            logger.debug(f"[IN-APP MEDIA] evaluate_js error: {exc}")
            return None

    def _apply_pip_css(self, enable: bool) -> None:
        if self._core_wv2 is None and self._window is None:
            return
        if enable:
            css_json = json.dumps(_PIP_CSS_TEXT)
            js = f"""
            (function() {{
                var host = (location.hostname || '').toLowerCase();
                var isTv = host.indexOf('tv.youtube.') !== -1;
                var isYt = host.indexOf('youtube.com') !== -1;
                var stId = 'soleneth-pip-style';
                var existingSt = document.getElementById(stId);
                if (isYt && !isTv) {{
                    if (!existingSt) {{
                        var st = document.createElement('style');
                        st.id = stId;
                        st.textContent = {css_json};
                        (document.head || document.documentElement).appendChild(st);
                    }}
                }} else {{
                    if (!existingSt) {{
                        var cleanSt = document.createElement('style');
                        cleanSt.id = stId;
                        cleanSt.textContent = 'html, body {{ overflow: hidden !important; background: #000 !important; margin: 0 !important; padding: 0 !important; }}';
                        (document.head || document.documentElement).appendChild(cleanSt);
                    }}
                }}

                var barId = 'soleneth-pip-dragbar';
                if (!document.getElementById(barId) && document.body) {{
                    var bar = document.createElement('div');
                    bar.id = barId;
                    bar.style.cssText = 'position:fixed;top:0;left:0;right:0;height:26px;z-index:2147483647;display:flex;align-items:center;justify-content:space-between;padding:0 6px;background:linear-gradient(to bottom,rgba(0,0,0,0.78),rgba(0,0,0,0));opacity:0;transition:opacity 0.16s ease;cursor:move;user-select:none;-webkit-user-select:none;font-family:Segoe UI,system-ui,sans-serif;';
                    var grip = document.createElement('span');
                    grip.textContent = '⋮⋮';
                    grip.style.cssText = 'color:rgba(255,255,255,0.82);font-size:11px;letter-spacing:1px;pointer-events:none;';
                    var rightWrap = document.createElement('div');
                    rightWrap.style.cssText = 'display:flex;align-items:center;gap:4px;';

                    function makeBtn(txt, title, msg) {{
                        var b = document.createElement('button');
                        b.type = 'button';
                        b.textContent = txt;
                        b.title = title;
                        b.style.cssText = 'background:rgba(15,23,42,0.82);border:1px solid rgba(255,255,255,0.24);color:#fff;border-radius:4px;min-width:20px;height:18px;font-size:10px;line-height:1;cursor:pointer;display:flex;align-items:center;justify-content:center;padding:0 4px;';
                        b.addEventListener('mousedown', function(ev) {{ ev.stopPropagation(); }});
                        b.addEventListener('click', function(ev) {{
                            ev.stopPropagation();
                            if (window.chrome && window.chrome.webview) {{
                                window.chrome.webview.postMessage(msg);
                            }}
                        }});
                        return b;
                    }}

                    rightWrap.appendChild(makeBtn('⤢', 'Expand to Full Media Mode', 'soleneth:pip_expand'));
                    rightWrap.appendChild(makeBtn('↩', 'Back to HUD', 'soleneth:pip_back'));
                    rightWrap.appendChild(makeBtn('✕', 'Hide Video (Keep Audio)', 'soleneth:pip_close'));

                    bar.addEventListener('mouseenter', function() {{ bar.style.opacity = '1'; }});
                    bar.addEventListener('mouseleave', function() {{ bar.style.opacity = '0'; }});
                    bar.addEventListener('mousedown', function(ev) {{
                        if (ev.button === 0 && window.chrome && window.chrome.webview) {{
                            window.chrome.webview.postMessage('soleneth:pip_drag');
                        }}
                    }});
                    bar.appendChild(grip);
                    bar.appendChild(rightWrap);
                    document.body.appendChild(bar);
                }}
                try {{
                    window.dispatchEvent(new Event('resize'));
                    setTimeout(function() {{ window.dispatchEvent(new Event('resize')); }}, 150);
                }} catch (_) {{}}
                return true;
            }})();
            """
        else:
            js = """
            (function() {
                var el = document.getElementById('soleneth-pip-style');
                if (el && el.parentNode) el.parentNode.removeChild(el);
                var bar = document.getElementById('soleneth-pip-dragbar');
                if (bar && bar.parentNode) bar.parentNode.removeChild(bar);
                try {
                    window.dispatchEvent(new Event('resize'));
                    setTimeout(function() { window.dispatchEvent(new Event('resize')); }, 150);
                } catch (_) {}
                return true;
            })();
            """
        self._eval_js(js)

    # --- Account configuration API ---
    def get_default_service(self) -> str:
        cfg = self._ensure_streaming_cfg()
        val = normalize_service_key(cfg.get("default_service"), default="youtube_music")
        return val if val in STREAMING_SERVICES else "youtube_music"

    def is_radio_audio_only(self) -> bool:
        cfg = self._ensure_streaming_cfg()
        return bool(cfg.get("radio_audio_only", True))

    def set_radio_audio_only(self, enabled: bool) -> Dict[str, Any]:
        cfg = self._ensure_streaming_cfg()
        cfg["radio_audio_only"] = bool(enabled)
        self._persist_settings()
        return {"success": True, **self.get_accounts_status()}

    def is_service_enabled(self, service_key: str) -> bool:
        key = normalize_service_key(service_key)
        cfg = self._ensure_streaming_cfg()
        entry = cfg.get("services", {}).get(key, {})
        return bool(entry.get("enabled", False))

    def get_accounts_status(self) -> Dict[str, Any]:
        cfg = self._ensure_streaming_cfg()
        svcs_cfg = cfg.get("services", {})
        services_out = []
        for k in SERVICE_ORDER:
            meta = STREAMING_SERVICES[k]
            ent = svcs_cfg.get(k, {})
            services_out.append({
                "key": k,
                "label": meta["label"],
                "media_kind": meta["media_kind"],
                "url": meta["url"],
                "icon": meta["icon"],
                "icon_url": meta["icon_url"],
                "brand_color": meta["brand_color"],
                "badge_text": meta["badge_text"],
                "can_pip": meta["can_pip"],
                "enabled": bool(ent.get("enabled", False)),
                "signed_in": bool(ent.get("signed_in", False)),
                "is_active": bool(self._active and self._active_service == k),
            })
        return {
            "default_service": self.get_default_service(),
            "radio_audio_only": self.is_radio_audio_only(),
            "services": services_out,
        }

    def set_default_service(self, service_key: str) -> Dict[str, Any]:
        key = normalize_service_key(service_key)
        if key not in STREAMING_SERVICES or STREAMING_SERVICES[key]["media_kind"] != "music":
            return {"success": False, "error": f"Invalid default music service: {service_key}"}
        cfg = self._ensure_streaming_cfg()
        cfg["default_service"] = key
        self._persist_settings()
        return {"success": True, **self.get_accounts_status()}

    def set_service_enabled(self, service_key: str, enabled: bool) -> Dict[str, Any]:
        key = normalize_service_key(service_key)
        if key not in STREAMING_SERVICES:
            return {"success": False, "error": f"Unknown streaming service: {service_key}"}
        cfg = self._ensure_streaming_cfg()
        entry = cfg.setdefault("services", {}).setdefault(key, {})
        entry["enabled"] = bool(enabled)
        self._persist_settings()
        return {"success": True, **self.get_accounts_status()}

    def open_service_signin(self, service_key: str) -> Dict[str, Any]:
        key = normalize_service_key(service_key)
        if key not in STREAMING_SERVICES:
            return {"success": False, "error": f"Unknown streaming service: {service_key}"}

        meta = STREAMING_SERVICES[key]
        cfg = self._ensure_streaming_cfg()
        entry = cfg.setdefault("services", {}).setdefault(key, {})
        entry["enabled"] = True
        entry["signed_in"] = True
        self._persist_settings()

        with self._lock:
            self._loaded_service = key
            self._media_submode = "full"
            self._hub_view = False
            if self._active and self._active_service != key:
                self._active_service = key
                self._active_media_kind = meta["media_kind"]
                self._last_title = ""
                self._last_artist = ""
                self._last_artwork = ""

        self._navigate_url(meta["url"])
        self._emit_ui_action("enter_media_mode", {"submode": "full", "activate": True})
        if self._active:
            self._emit_state()
        return {
            "success": True,
            "service_key": key,
            "label": meta["label"],
            "message": f"Opened {meta['label']} inside HUD Media Mode. Sign in, then click Back to HUD.",
            **self.get_accounts_status(),
        }

    def open_player_window(self, service_key: Optional[str] = None) -> Dict[str, Any]:
        key = normalize_service_key(service_key, default=self._active_service or self.get_default_service())
        with self._lock:
            self._media_submode = "full"
            self._hub_view = False
        if key in STREAMING_SERVICES and (not self._active or self._active_service != key):
            with self._lock:
                self._loaded_service = key
                if self._active and self._active_service != key:
                    self._active_service = key
                    self._active_media_kind = STREAMING_SERVICES[key]["media_kind"]
                    self._last_title = ""
                    self._last_artist = ""
                    self._last_artwork = ""
            self._navigate_url(STREAMING_SERVICES[key]["url"])
        self._emit_ui_action("enter_media_mode", {"submode": "full", "activate": True})
        if self._active:
            self._emit_state()
        return {"success": True, "service_key": key}

    # --- Media Hub Launcher (Linked Services Only) ---
    def has_linked_services(self) -> bool:
        cfg = self._ensure_streaming_cfg()
        svcs = cfg.get("services", {})
        return any(bool((svcs.get(k) or {}).get("enabled", False)) for k in SERVICE_ORDER)

    def get_linked_services_hub(self) -> Dict[str, Any]:
        cfg = self._ensure_streaming_cfg()
        svcs = cfg.get("services", {})
        music = []
        video = []
        for k in SERVICE_ORDER:
            if not bool((svcs.get(k) or {}).get("enabled", False)):
                continue
            meta = STREAMING_SERVICES[k]
            item = {
                "key": k,
                "label": meta["label"],
                "icon": meta["icon"],
                "icon_url": meta["icon_url"],
                "brand_color": meta["brand_color"],
                "badge_text": meta["badge_text"],
                "media_kind": meta["media_kind"],
                "url": meta["url"],
                "is_active": bool(self._active and self._active_service == k),
            }
            if meta["media_kind"] == "music":
                music.append(item)
            else:
                video.append(item)
        return {
            "has_linked": bool(music or video),
            "music": music,
            "video": video,
            "active_service": self._active_service,
            "loaded_service": self._loaded_service,
            "showing_hub": self.is_showing_hub(),
        }

    def is_showing_hub(self) -> bool:
        with self._lock:
            return bool(self._hub_view or not (self._active or self._loaded_service))

    def show_media_hub(self) -> Dict[str, Any]:
        with self._lock:
            self._hub_view = True
            self._media_submode = "full"
        self.sync_child_webview_layout(visible=False)
        self._emit_ui_action("show_media_hub", {})
        return {"success": True, **self.get_linked_services_hub()}

    def launch_from_hub(self, service_key: str) -> Dict[str, Any]:
        key = normalize_service_key(service_key)
        if key not in STREAMING_SERVICES:
            return {"success": False, "error": f"Unknown streaming service: {service_key}"}
        meta = STREAMING_SERVICES[key]
        with self._lock:
            self._hub_view = False
            self._media_submode = "full"
            self._loaded_service = key
            if self._active and self._active_service != key:
                self._active_service = key
                self._active_media_kind = meta["media_kind"]
                self._last_title = ""
                self._last_artist = ""
                self._last_artwork = ""
        self._navigate_url(meta["url"])
        self._emit_ui_action("enter_media_mode", {"submode": "full", "activate": True})
        if self._active:
            self._emit_state()
        return {"success": True, "service_key": key, **self.get_linked_services_hub()}

    def disconnect_service(self, service_key: str) -> Dict[str, Any]:
        key = normalize_service_key(service_key)
        if key not in STREAMING_SERVICES:
            return {"success": False, "error": f"Unknown streaming service: {service_key}"}
        cfg = self._ensure_streaming_cfg()
        entry = cfg.setdefault("services", {}).setdefault(key, {})
        entry["enabled"] = False
        entry["signed_in"] = False
        self._persist_settings()

        if self._active and self._active_service == key:
            self.control("stop")

        hosts = STREAMING_SERVICES[key].get("cookie_hosts", [])
        if self._core_wv2 is not None and hosts:
            def _clear_cookies():
                try:
                    cm = self._core_wv2.CookieManager
                    for host in hosts:
                        try:
                            task = cm.GetCookiesAsync(host)

                            def _on_got_cookies(t=task):
                                try:
                                    for c in t.Result:
                                        cm.DeleteCookie(c)
                                except Exception:
                                    pass

                            try:
                                from System import Action
                                from System.Threading.Tasks import TaskScheduler
                                task.ContinueWith(
                                    Action[object](_on_got_cookies),
                                    TaskScheduler.FromCurrentSynchronizationContext(),
                                )
                            except Exception:
                                pass
                        except Exception:
                            pass
                except Exception as exc:
                    logger.debug(f"[IN-APP MEDIA] Cookie clear failed for {key}: {exc}")

            self._begin_invoke_ui(_clear_cookies)

        return {"success": True, "service_key": key, **self.get_accounts_status()}

    # --- Runtime State ---
    def is_active(self) -> bool:
        with self._lock:
            return self._active

    def has_media_session(self) -> bool:
        """True if media is actively playing/paused OR a service page is currently loaded in Media Mode."""
        with self._lock:
            return bool(self._active or self._loaded_service)

    def get_active_service(self) -> str:
        with self._lock:
            return self._active_service

    def adopt_manual_playback(
        self,
        title: str = "",
        artist: str = "",
        artwork_url: str = "",
    ) -> Optional[Dict[str, Any]]:
        """Promotes manual playback started inside Soleneth's embedded Media WebView2 into active state."""
        live_url = str(self._eval_js("location.href || ''", timeout=1.0) or "")
        detected = detect_service_from_url(live_url)
        with self._lock:
            svc = detected or self._loaded_service or self.get_default_service()
        if svc not in STREAMING_SERVICES:
            svc = self.get_default_service()
        meta = STREAMING_SERVICES[svc]
        with self._lock:
            self._active = True
            self._paused = False
            self._active_service = svc
            self._loaded_service = svc
            self._active_media_kind = meta["media_kind"]
            if title:
                self._last_title = title
            if artist:
                self._last_artist = artist
            if artwork_url:
                self._last_artwork = artwork_url
        return self.get_now_playing_state()

    # --- Playback ---
    def _apply_volume_js(self, pct: int) -> None:
        vol = max(0.0, min(1.0, float(pct) / 100.0))
        muted = "true" if pct <= 0 else "false"
        self._eval_js(
            f"(function(){{document.querySelectorAll('audio,video').forEach(function(el){{el.volume={vol:.3f};el.muted={muted};}});}})();"
        )

    def _try_autoplay_service_js(self, service_key: str) -> bool:
        js = f"""
        (function() {{
            var svc = {json.dumps(service_key)};
            var playing = false;
            document.querySelectorAll('audio,video').forEach(function(el) {{
                if (!el.paused && !el.ended && el.readyState >= 2) playing = true;
            }});
            if (playing) return true;

            if (svc === 'spotify') {{
                var sels = [
                    '[data-testid="top-result-card"] [data-testid="play-button"]',
                    '[data-testid="tracklist-row"] button[aria-label*="Play"]',
                    '[data-testid="play-button"]'
                ];
                for (var i = 0; i < sels.length; i++) {{
                    var btn = document.querySelector(sels[i]);
                    if (btn) {{ btn.click(); return true; }}
                }}
            }} else if (svc === 'pandora') {{
                var psels = [
                    '[data-qa="play_button"]',
                    '.PlayButton',
                    'button[aria-label*="Play "]',
                    'button[aria-label="Play"]'
                ];
                for (var j = 0; j < psels.length; j++) {{
                    var pb = document.querySelector(psels[j]);
                    if (pb) {{ pb.click(); return true; }}
                }}
            }} else if (svc === 'youtube_music') {{
                var yb = document.querySelector('#play-pause-button');
                if (yb) {{
                    var label = (yb.getAttribute('aria-label') || yb.getAttribute('title') || '').toLowerCase();
                    if (label.includes('play') && !label.includes('pause')) {{
                        yb.click();
                        return true;
                    }}
                }}
            }}

            var mediaEls = document.querySelectorAll('audio,video');
            for (var k = 0; k < mediaEls.length; k++) {{
                try {{ mediaEls[k].play(); return true; }} catch (_) {{}}
            }}
            return false;
        }})();
        """
        return bool(self._eval_js(js))

    def _ensure_ytmusic_song_mode_js(self) -> bool:
        """Flips YouTube Music's Song | Video toggle to Song mode when currently on Video."""
        js = """
        (function() {
            var toggle = document.querySelector('ytmusic-av-toggle');
            var btn = document.querySelector('ytmusic-av-toggle .song-button, ytmusic-av-toggle button[aria-label*="Song"], #av-id .song-button');
            if (!btn) return false;
            var pressed = btn.getAttribute('aria-pressed');
            var mode = toggle ? (toggle.getAttribute('playback-mode') || '') : '';
            if (pressed === 'false' || mode === 'OMV_PREFERRED') {
                btn.click();
                return true;
            }
            return false;
        })();
        """
        return bool(self._eval_js(js))

    def play_query(self, query: str, service_key: Optional[str] = None) -> Dict[str, Any]:
        if self._core_wv2 is None and self._child_wv is None and self._window is None:
            return {"status": "error", "message": "Embedded media player is not ready yet."}

        clean_q = str(query or "").strip()
        svc = normalize_service_key(service_key, default=self.get_default_service())
        if svc not in STREAMING_SERVICES:
            svc = self.get_default_service()
        meta = STREAMING_SERVICES[svc]
        radio_only = self.is_radio_audio_only()

        resolved: Dict[str, Any] = {}
        target_url = meta["url"]
        if svc == "youtube_music":
            if clean_q:
                resolved = resolve_youtube_target(clean_q, prefer_music=True, radio_audio_only=radio_only)
                target_url = resolved.get("url") or f"https://music.youtube.com/search?q={urllib.parse.quote_plus(clean_q)}"
        elif svc == "youtube":
            if clean_q:
                resolved = resolve_youtube_target(clean_q, prefer_music=False, radio_audio_only=False)
                target_url = resolved.get("url") or f"https://www.youtube.com/results?search_query={urllib.parse.quote_plus(clean_q)}"
        elif svc == "spotify":
            if clean_q:
                suffix = "/tracks" if radio_only else ""
                target_url = f"https://open.spotify.com/search/{urllib.parse.quote(clean_q)}{suffix}"
        elif svc == "pandora":
            if clean_q:
                target_url = f"https://www.pandora.com/search/{urllib.parse.quote(clean_q)}/all"
        elif svc == "apple_music":
            if clean_q:
                target_url = f"https://music.apple.com/us/search?term={urllib.parse.quote(clean_q)}"
        elif svc == "youtube_tv":
            target_url = "https://tv.youtube.com"
        elif svc == "netflix" and clean_q:
            target_url = f"https://www.netflix.com/search?q={urllib.parse.quote(clean_q)}"
        elif svc == "amazon_prime" and clean_q:
            target_url = f"https://www.amazon.com/s?k={urllib.parse.quote_plus(clean_q)}&i=instant-video"
        elif svc == "twitch" and clean_q:
            target_url = f"https://www.twitch.tv/search?term={urllib.parse.quote(clean_q)}"
        elif svc == "disney_plus" and clean_q:
            target_url = "https://www.disneyplus.com/search"
        elif svc == "apple_tv" and clean_q:
            target_url = f"https://tv.apple.com/us/search?term={urllib.parse.quote(clean_q)}"

        with self._lock:
            self._active = True
            self._paused = False
            self._hub_view = False
            self._active_service = svc
            self._loaded_service = svc
            self._active_media_kind = meta["media_kind"]
            self._last_title = clean_q or meta["label"]
            self._last_artist = meta["label"]
            self._last_artwork = ""
            self._last_liked = False

        try:
            self._navigate_url(target_url)
        except Exception as exc:
            logger.error(f"[IN-APP MEDIA] Failed loading '{target_url}': {exc}")
            return {"status": "error", "message": f"Failed loading {meta['label']}: {exc}"}

        # YouTube TV opens in PiP; TV/Movie apps open in Full Media Mode to pick a show/game; music stays hidden
        is_video_streamer = svc in _VIDEO_STREAMERS
        if svc == "youtube_tv":
            self._emit_ui_action("enter_media_mode", {"submode": "pip", "activate": False})
        elif is_video_streamer:
            self._emit_ui_action("enter_media_mode", {"submode": "full", "activate": True})
        elif not self._child_visible:
            self.sync_child_webview_layout(visible=False)

        verified = False
        song_mode_checked = False
        if svc != "youtube_tv" and not is_video_streamer:
            max_wait = 6.0 if svc in ("spotify", "pandora") else 4.5
            deadline = time.time() + max_wait
            time.sleep(1.2)
            while time.time() < deadline:
                try:
                    self._apply_volume_js(self._volume_pct)
                    if svc == "youtube_music" and radio_only and not song_mode_checked:
                        if self._ensure_ytmusic_song_mode_js():
                            song_mode_checked = True
                    clicked = self._try_autoplay_service_js(svc)
                    st = self.get_now_playing_state()
                    if st and st.get("playback_status") == "Playing":
                        verified = True
                        break
                    if clicked and svc in ("youtube_music", "youtube"):
                        time.sleep(0.5)
                        st2 = self.get_now_playing_state()
                        if st2 and st2.get("title") and st2.get("title") != meta["label"]:
                            verified = True
                            break
                except Exception:
                    pass
                time.sleep(0.6)

        state = self.get_now_playing_state() or {"active": True}
        self._emit_state(state)

        display_title = state.get("title") or clean_q or meta["label"]
        display_artist = state.get("artist") or meta["label"]
        if svc == "youtube_tv" or is_video_streamer:
            msg = f"Opened {meta['label']} in HUD Media Mode."
        elif verified:
            msg = f"Playing '{display_title}' by {display_artist} in-app on {meta['label']}."
        else:
            msg = f"Loaded '{clean_q or meta['label']}' in-app on {meta['label']}."

        return {
            "status": "success",
            "action": "play_music",
            "mode": "in_app",
            "service": svc,
            "query": clean_q,
            "video_id": resolved.get("video_id"),
            "url": target_url,
            "is_mix": bool(resolved.get("is_mix")),
            "playback_verified": verified,
            "track": {
                "title": display_title,
                "artist": display_artist,
                "playback_status": state.get("playback_status", "Playing"),
                "source_app_id": "Soleneth.InAppPlayer",
                "service_key": svc,
                "service_label": meta["label"],
                "media_kind": meta["media_kind"],
                "artwork_url": state.get("artwork_url", ""),
            },
            "message": msg,
        }

    # --- Controls ---
    def set_volume(self, pct: int) -> int:
        clamped = max(0, min(100, int(pct)))
        with self._lock:
            self._volume_pct = clamped
        if self._active:
            self._apply_volume_js(clamped)
            self._emit_state()
        return clamped

    def get_volume(self) -> int:
        with self._lock:
            return self._volume_pct

    def toggle_pip(self, force: Optional[bool] = None) -> Dict[str, Any]:
        with self._lock:
            enter_pip = (not (self._child_visible and self._media_submode == "pip")) if force is None else bool(force)
        if enter_pip:
            with self._lock:
                self._media_submode = "pip"
            self._emit_ui_action("enter_media_mode", {"submode": "pip", "activate": False})
        else:
            self._emit_ui_action("exit_media_mode", {})
        self._emit_state()
        return {"ok": True, "is_pip": enter_pip}

    def control(self, action: str) -> Tuple[bool, str]:
        act = str(action or "").strip().lower()
        if act in ("show_pip", "pip_on"):
            self._emit_ui_action("enter_media_mode", {"submode": "pip", "activate": False})
            self._emit_state()
            return True, "Switched HUD to Media PiP."
        if act in ("show_media_full", "media_full", "open_media_full"):
            self._emit_ui_action("enter_media_mode", {"submode": "full", "activate": True})
            self._emit_state()
            return True, "Switched HUD to Full Media Mode."
        if act in ("hide_pip", "pip_off", "exit_media"):
            self._emit_ui_action("exit_media_mode", {})
            self._emit_state()
            return True, "Returned to HUD (audio continues in background)."
        if act == "toggle_pip":
            res = self.toggle_pip()
            return True, "Switched HUD to Media PiP." if res.get("is_pip") else "Returned to HUD."

        if act in ("stop", "close"):
            self._eval_js("document.querySelectorAll('audio,video').forEach(function(el){try{el.pause();}catch(_){}});")
            self.sync_child_webview_layout(visible=False)
            if self._core_wv2 is not None or self._window is not None:
                try:
                    self._navigate_url("about:blank")
                except Exception:
                    pass
            with self._lock:
                self._active = False
                self._paused = False
                self._active_service = ""
                self._loaded_service = ""
                self._last_title = ""
                self._last_artist = ""
                self._last_artwork = ""
                self._last_liked = False
            self._emit_ui_action("exit_media_mode_if_active", {})
            self._emit_state({"active": False})
            return True, "Stopped media playback."

        if not self._active:
            return False, "No in-app media session is active."

        svc = self._active_service
        if act in ("play", "resume"):
            self._eval_js("""
            (function(){
                var handled = false;
                document.querySelectorAll('audio,video').forEach(function(el){try{el.play(); handled = true;}catch(_){}});
                if (!handled) {
                    var btn = document.querySelector('#play-pause-button, [data-testid="control-button-playpause"], [data-qa="play_button"]');
                    if (btn) btn.click();
                }
            })();
            """)
            with self._lock:
                self._paused = False
            self._emit_state()
            return True, "Resumed playback."

        if act == "pause":
            self._eval_js("""
            (function(){
                var handled = false;
                document.querySelectorAll('audio,video').forEach(function(el){try{el.pause(); handled = true;}catch(_){}});
                if (!handled) {
                    var btn = document.querySelector('#play-pause-button, [data-testid="control-button-playpause"], [data-qa="pause_button"]');
                    if (btn) btn.click();
                }
            })();
            """)
            with self._lock:
                self._paused = True
            self._emit_state()
            return True, "Paused playback."

        if act in ("toggle", "toggle_play_pause"):
            return self.control("play" if self._paused else "pause")

        if act in ("next", "skip", "next_track"):
            self._eval_js(f"""
            (function(){{
                var svc = {json.dumps(svc)};
                var sels = svc === 'spotify'
                    ? ['[data-testid="control-button-skip-forward"]']
                    : svc === 'pandora'
                        ? ['[data-qa="skip_button"]', '.SkipButton']
                        : svc === 'youtube'
                            ? ['.ytp-next-button']
                            : ['.next-button', 'tp-yt-paper-icon-button.next-button'];
                for (var i = 0; i < sels.length; i++) {{
                    var b = document.querySelector(sels[i]);
                    if (b) {{ b.click(); return true; }}
                }}
                return false;
            }})();
            """)
            time.sleep(0.25)
            self._emit_state()
            return True, "Skipped to next track."

        if act in ("previous", "prev", "previous_track"):
            self._eval_js(f"""
            (function(){{
                var svc = {json.dumps(svc)};
                var sels = svc === 'spotify'
                    ? ['[data-testid="control-button-skip-back"]']
                    : svc === 'pandora'
                        ? ['[data-qa="replay_button"]', '.ReplayButton']
                        : svc === 'youtube'
                            ? ['.ytp-prev-button']
                            : ['.previous-button', 'tp-yt-paper-icon-button.previous-button'];
                for (var i = 0; i < sels.length; i++) {{
                    var b = document.querySelector(sels[i]);
                    if (b) {{ b.click(); return true; }}
                }}
                return false;
            }})();
            """)
            time.sleep(0.25)
            self._emit_state()
            return True, "Returned to previous track."

        if act in ("like", "thumbs_up"):
            liked = self._eval_js(f"""
            (function(){{
                var svc = {json.dumps(svc)};
                var sels = svc === 'spotify'
                    ? ['[data-testid="add-button"]', 'button[aria-label*="Save to Your Library"]', 'button[aria-label*="Liked Songs"]']
                    : svc === 'pandora'
                        ? ['[data-qa="thumbs_up_button"]', '.ThumbUpButton', 'button[aria-label*="Thumb Up"]']
                        : svc === 'youtube'
                            ? ['like-button-view-model button', 'ytd-toggle-button-renderer button[aria-label*="like"]']
                            : ['ytmusic-like-button-renderer #button-shape-like button', 'ytmusic-like-button-renderer button[aria-label*="Like"]', 'tp-yt-paper-icon-button.like'];
                for (var i = 0; i < sels.length; i++) {{
                    var b = document.querySelector(sels[i]);
                    if (b) {{
                        b.click();
                        var pressed = b.getAttribute('aria-pressed');
                        return pressed === 'true' || pressed === null;
                    }}
                }}
                return null;
            }})();
            """)
            with self._lock:
                if liked is not None:
                    self._last_liked = bool(liked)
                else:
                    self._last_liked = not self._last_liked
            self._emit_state()
            return (
                (True, "Liked track." if self._last_liked else "Removed like.")
                if liked is not None
                else (False, "Like button not found on current page.")
            )

        return False, f"Unsupported media action: '{action}'."

    # --- Live metadata for HUD ---
    def get_now_playing_state(self) -> Optional[Dict[str, Any]]:
        with self._lock:
            if not self._active:
                return None
            svc = self._active_service
            meta = STREAMING_SERVICES.get(svc, STREAMING_SERVICES["youtube_music"])
            vol = self._volume_pct
            submode = self._media_submode
            child_vis = self._child_visible
            fallback_title = self._last_title or meta["label"]
            fallback_artist = self._last_artist or meta["label"]
            fallback_art = self._last_artwork
            fallback_liked = self._last_liked
            fallback_paused = self._paused

        raw = self._eval_js(f"""
        (function() {{
            var svc = {json.dumps(svc)};
            var out = {{
                title: "",
                artist: "",
                album: "",
                artwork: "",
                paused: null,
                liked: null,
                url: location.href || ""
            }};
            try {{
                var ms = navigator.mediaSession && navigator.mediaSession.metadata;
                if (ms) {{
                    out.title = ms.title || "";
                    out.artist = ms.artist || "";
                    out.album = ms.album || "";
                    if (ms.artwork && ms.artwork.length) {{
                        var pick = ms.artwork[ms.artwork.length - 1];
                        out.artwork = (pick && pick.src) ? pick.src : "";
                    }}
                }}
            }} catch (_) {{}}

            if (!out.title) {{
                if (svc === 'youtube_music') {{
                    var t = document.querySelector('ytmusic-player-bar .title');
                    var a = document.querySelector('ytmusic-player-bar .byline');
                    if (t) out.title = (t.textContent || '').trim();
                    if (a) out.artist = (a.textContent || '').trim().split('•')[0].trim();
                }} else if (svc === 'youtube') {{
                    var yt = document.querySelector('h1.ytd-watch-metadata yt-formatted-string');
                    var ya = document.querySelector('#owner #channel-name a');
                    if (yt) out.title = (yt.textContent || '').trim();
                    if (ya) out.artist = (ya.textContent || '').trim();
                }} else if (svc === 'spotify') {{
                    var st = document.querySelector('[data-testid="context-item-link"]');
                    var sa = document.querySelector('[data-testid="context-item-info-subtitles"]');
                    if (st) out.title = (st.textContent || '').trim();
                    if (sa) out.artist = (sa.textContent || '').trim();
                }} else if (svc === 'pandora') {{
                    var pt = document.querySelector('[data-qa="mini_track_title"], .Tuner__Audio__TrackDetail__title');
                    var pa = document.querySelector('[data-qa="mini_track_artist"], .Tuner__Audio__TrackDetail__artist');
                    if (pt) out.title = (pt.textContent || '').trim();
                    if (pa) out.artist = (pa.textContent || '').trim();
                }}
            }}

            try {{
                var els = document.querySelectorAll('video, audio');
                for (var i = 0; i < els.length; i++) {{
                    if (els[i].readyState >= 1 || els[i].currentSrc) {{
                        out.paused = els[i].paused;
                        if (!els[i].paused) break;
                    }}
                }}
            }} catch (_) {{}}

            try {{
                var lb = null;
                if (svc === 'youtube_music') lb = document.querySelector('ytmusic-like-button-renderer #button-shape-like button');
                else if (svc === 'youtube') lb = document.querySelector('like-button-view-model button');
                else if (svc === 'spotify') lb = document.querySelector('[data-testid="add-button"]');
                else if (svc === 'pandora') lb = document.querySelector('[data-qa="thumbs_up_button"], .ThumbUpButton');
                if (lb) {{
                    var ap = lb.getAttribute('aria-pressed');
                    if (ap === 'true' || ap === 'false') out.liked = (ap === 'true');
                }}
            }} catch (_) {{}}

            return JSON.stringify(out);
        }})();
        """)

        parsed = {}
        if isinstance(raw, str) and raw.strip():
            try:
                parsed = json.loads(raw)
            except Exception:
                parsed = {}
        elif isinstance(raw, dict):
            parsed = raw

        detected_svc = detect_service_from_url(str(parsed.get("url") or ""))
        if detected_svc and detected_svc in STREAMING_SERVICES and detected_svc != svc:
            svc = detected_svc
            meta = STREAMING_SERVICES[svc]
            with self._lock:
                self._active_service = svc
                self._loaded_service = svc
                self._active_media_kind = meta["media_kind"]

        title = str(parsed.get("title") or fallback_title or meta["label"]).strip()
        artist = str(parsed.get("artist") or fallback_artist or meta["label"]).strip()
        album = str(parsed.get("album") or "").strip()
        artwork = str(parsed.get("artwork") or fallback_art or "").strip()
        paused_val = parsed.get("paused")
        is_paused = fallback_paused if paused_val is None else bool(paused_val)
        liked_val = parsed.get("liked")
        is_liked = fallback_liked if liked_val is None else bool(liked_val)

        with self._lock:
            self._last_title = title
            self._last_artist = artist
            if artwork:
                self._last_artwork = artwork
            self._last_liked = is_liked
            self._paused = is_paused

        return {
            "active": True,
            "tab_kind": meta["media_kind"],
            "source": "in_app",
            "service_key": svc,
            "service_label": meta["label"],
            "icon_url": meta["icon_url"],
            "brand_color": meta["brand_color"],
            "badge_text": meta["badge_text"],
            "title": title,
            "artist": artist,
            "album_title": album,
            "artwork_url": artwork,
            "playback_status": "Paused" if is_paused else "Playing",
            "volume": vol,
            "liked": is_liked,
            "can_like": svc in ("youtube_music", "spotify", "pandora", "youtube"),
            "can_pip": bool(meta["can_pip"]),
            "can_open_media": True,
            "media_submode": submode,
            "is_media_visible": child_vis,
            "is_pip": bool(child_vis and submode == "pip"),
        }
