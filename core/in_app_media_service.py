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
            settings.AreDefaultScriptDialogsEnabled = False
            settings.IsScriptEnabled = True
            settings.IsWebMessageEnabled = True
            settings.IsZoomControlEnabled = True

            def _on_script_dialog(s, a):
                try:
                    kind_s = str(getattr(a, "Kind", ""))
                    if any(tok in kind_s for tok in ("Beforeunload", "Confirm", "Alert")):
                        a.Accept()
                        logger.debug(f"[IN-APP MEDIA] Auto-accepted WebView2 dialog ({kind_s}).")
                except Exception as ex:
                    logger.debug(f"[IN-APP MEDIA] ScriptDialogOpening error: {ex}")

            try:
                core.ScriptDialogOpening += _on_script_dialog
            except Exception as ex:
                logger.debug(f"[IN-APP MEDIA] Could not hook ScriptDialogOpening: {ex}")

            try:
                core.AddScriptToExecuteOnDocumentCreatedAsync(
                    "(function(){"
                    "try{Object.defineProperty(window,'onbeforeunload',{get:function(){return null;},set:function(){},configurable:true});}catch(_){}"
                    "try{var _origAdd=window.addEventListener;window.addEventListener=function(t,l,o){if(String(t).toLowerCase()==='beforeunload')return;return _origAdd.apply(this,arguments);};}catch(_){}"
                    "})();"
                )
            except Exception as ex:
                logger.debug(f"[IN-APP MEDIA] Could not install beforeunload guard: {ex}")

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
                    if s_ref is not None:
                        if s_ref.is_child_visible() and s_ref.get_media_submode() == "pip":
                            threading.Thread(
                                target=lambda: s_ref._apply_pip_css(True),
                                daemon=True,
                                name="Soleneth-PiPCSSReapply",
                            ).start()
                        if s_ref.is_active():
                            def _reapply_vol_after_nav():
                                time.sleep(0.25)
                                try:
                                    s_ref._apply_volume_js(s_ref.get_volume())
                                except Exception:
                                    pass
                            threading.Thread(
                                target=_reapply_vol_after_nav,
                                daemon=True,
                                name="Soleneth-MediaVolReapply",
                            ).start()
                except Exception as ex:
                    logger.debug(f"[IN-APP MEDIA] NavigationCompleted reapply error: {ex}")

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


def _normalize_playlist_match_key(text: str) -> str:
    """Lowercases and strips non-alphanumeric chars so 'Cardio Pop' matches 'CardioPop'."""
    return re.sub(r"[^a-z0-9]+", "", str(text or "").lower())


def _normalize_ytmusic_playlist_url(href: str) -> str:
    """Normalizes YouTube Music playlist links (including browse/VL<id>) to canonical playlist URLs."""
    raw = str(href or "").strip()
    if not raw:
        return ""
    m_vl = re.search(r"browse/VL([A-Za-z0-9_-]+)", raw)
    if m_vl:
        return f"https://music.youtube.com/playlist?list={m_vl.group(1)}"
    if raw.startswith("/"):
        return f"https://music.youtube.com{raw}"
    if raw.startswith("http"):
        return raw
    return f"https://music.youtube.com/{raw.lstrip('/')}"


def _match_playlist_in_map(
    playlists: Dict[str, Dict[str, str]],
    query_name: str,
    allow_substring: bool = True,
) -> Optional[Dict[str, str]]:
    """Matches query_name against cached/scanned playlists, prioritizing exact normalized matches."""
    if not playlists or not query_name:
        return None
    q_clean = str(query_name or "").strip()
    cand_keys = []
    full_key = _normalize_playlist_match_key(q_clean)
    if full_key:
        cand_keys.append(full_key)
    stripped_my = re.sub(r"^my\s+", "", q_clean, flags=re.IGNORECASE).strip()
    if stripped_my and stripped_my != q_clean:
        my_key = _normalize_playlist_match_key(stripped_my)
        if my_key and my_key not in cand_keys:
            cand_keys.append(my_key)
    if not cand_keys:
        return None

    for ck in cand_keys:
        if ck in playlists:
            return playlists[ck]

    if not allow_substring:
        return None

    best_match = None
    best_diff = None
    for ck in cand_keys:
        for pk, entry in playlists.items():
            if ck in pk or pk in ck:
                diff = abs(len(pk) - len(ck))
                if best_diff is None or diff < best_diff:
                    best_diff = diff
                    best_match = entry
    return best_match


def classify_personal_playlist_query(query: str, is_playlist: bool = False) -> Tuple[str, str, bool]:
    """
    Classifies a music query as a personal library playlist request.
    Returns (kind, playlist_name, wants_shuffle) where kind in ('liked', 'custom', 'none').
    """
    clean_q = str(query or "").strip()
    if not clean_q:
        return ("none", "", False)
    q_lower = clean_q.lower()
    wants_shuffle = bool(re.search(r"\bshuffle\b", q_lower))

    if (
        re.search(r"\b(?:my\s+)?(?:liked|thumbs?\s*up|favou?rite)s?\s+(?:songs?|music|tracks?|playlist|videos?)\b", q_lower)
        or re.fullmatch(r"(?:(?:play|shuffle|open|start|switch\s+to|put\s+on)\s+)?(?:my\s+)?liked(?:\s+playlist)?", q_lower)
    ):
        return ("liked", "Liked Music", wants_shuffle)

    stripped = re.sub(
        r"^(?:play|shuffle|open|start|switch\s+to|change\s+to|put\s+on)\s+",
        "",
        clean_q,
        flags=re.IGNORECASE,
    ).strip()

    if is_playlist:
        pl_name = re.sub(r"\s+playlist$", "", stripped, flags=re.IGNORECASE).strip(" '\" \t.,!?")
        if pl_name:
            return ("custom", pl_name, wants_shuffle)

    patterns = (
        r"^(?:my\s+)?playlist\s+(?:called|named)\s+(.+)$",
        r"^my\s+playlist\s+(.+)$",
        r"^my\s+(.+?)\s+playlist$",
        r"^(.+?)\s+playlist$",
    )
    for pat in patterns:
        m = re.match(pat, stripped, flags=re.IGNORECASE)
        if m:
            name = m.group(1).strip(" '\" \t.,!?")
            if name:
                return ("custom", name, wants_shuffle)

    # LLM often strips the word 'playlist' from "Switch to our music playlist" -> "our music"
    if re.match(r"^(?:my|our)\s+\S", stripped, flags=re.IGNORECASE):
        return ("custom", stripped.strip(" '\" \t.,!?"), wants_shuffle)

    return ("none", clean_q, wants_shuffle)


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


def _parse_duration_seconds(label: str) -> Optional[int]:
    """Parses YouTube length labels like '4:32' or '2:15:10' into total seconds."""
    raw = str(label or "").strip()
    if not raw or not re.fullmatch(r"\d+(?::\d{1,2}){1,2}", raw):
        return None
    parts = [int(p) for p in raw.split(":")]
    if len(parts) == 2:
        return parts[0] * 60 + parts[1]
    if len(parts) == 3:
        return parts[0] * 3600 + parts[1] * 60 + parts[2]
    return None


def resolve_youtube_target(
    query: str,
    prefer_music: bool = True,
    radio_audio_only: bool = True,
    prefer_guide: bool = False,
) -> Dict[str, Any]:
    """
    Lightweight HTTP resolver (<1s) returning a videoId, optional playlistId,
    and whether the query represents a mood/genre/playlist mix.
    When prefer_music=True and radio_audio_only=True, queries YouTube Music's
    Songs-only index first to prefer studio audio tracks (ATV) with a continuous
    Radio queue (&list=RDAMVM<id>) and avoid music videos.
    When prefer_music=False and prefer_guide=True, skips multi-hour livestreams/VODs
    and prefers the first concise walkthrough clip (30s–25m).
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

        if not prefer_music and prefer_guide and vids:
            seen_vids = set()
            for m in re.finditer(r'"videoId":"([A-Za-z0-9_-]{11})"', text):
                cand = m.group(1)
                if cand in seen_vids:
                    continue
                seen_vids.add(cand)
                window = text[m.end():m.end() + 4000]
                lm = re.search(r'"lengthText"\s*:\s*\{\s*(?:"accessibility"[^}]*\}\s*,\s*)?"simpleText"\s*:\s*"(\d+(?::\d{1,2}){1,2})"', window)
                if not lm:
                    lm = re.search(r'"lengthText"\s*:[\s\S]{0,400}?"simpleText"\s*:\s*"(\d+(?::\d{1,2}){1,2})"', window)
                dur = _parse_duration_seconds(lm.group(1)) if lm else None
                if dur is not None and 30 <= dur <= 1500:
                    video_id = cand
                    break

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
        self._pre_mute_volume_pct: int = 80
        self._user_set_volume: bool = False
        self._muted: bool = False
        self._last_title: str = ""
        self._last_artist: str = ""
        self._last_artwork: str = ""
        self._last_liked: bool = False
        self._ytmusic_playlist_cache: Dict[str, Dict[str, str]] = {}
        self._ytmusic_playlist_cache_ts: float = 0.0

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
        if getattr(self, "_user_set_volume", False):
            self._apply_volume_js(self._volume_pct)
        st = self.get_now_playing_state()
        if st:
            self._emit_state(st)
        return st

    # --- Playback ---
    def _apply_volume_js(self, pct: int) -> None:
        clamped = max(0, min(100, int(pct)))
        vol = max(0.0, min(1.0, float(clamped) / 100.0))
        muted = "true" if clamped <= 0 else "false"
        self._eval_js(
            "(function(){"
            f"var target={{vol:{vol:.3f},pct:{clamped},muted:{muted}}};"
            "window.__solenethMediaVol=target;"
            "function applyTarget(el){"
            "  try{"
            "    if(el&&el.tagName&&(el.tagName==='VIDEO'||el.tagName==='AUDIO')){"
            "      if(Math.abs((el.volume||0)-target.vol)>0.015) el.volume=target.vol;"
            "      if(Boolean(el.muted)!==target.muted) el.muted=target.muted;"
            "    }"
            "  }catch(_){}"
            "}"
            "function syncPlayerApi(){"
            "  try{"
            "    var mp=document.getElementById('movie_player');"
            "    if(mp&&typeof mp.setVolume==='function'){"
            "      mp.setVolume(target.pct);"
            "      if(target.muted&&typeof mp.mute==='function') mp.mute();"
            "      else if(!target.muted&&typeof mp.unMute==='function') mp.unMute();"
            "    }"
            "  }catch(_){}"
            "}"
            "syncPlayerApi();"
            "document.querySelectorAll('audio,video').forEach(applyTarget);"
            "if(!window.__solenethVolGuardInstalled){"
            "  window.__solenethVolGuardInstalled=true;"
            "  window.__solenethLastUserVolClick=0;"
            "  var markUser=function(e){if(e&&e.isTrusted)window.__solenethLastUserVolClick=Date.now();};"
            "  document.addEventListener('pointerdown',markUser,true);"
            "  document.addEventListener('mousedown',markUser,true);"
            "  var guard=function(e){"
            "    var t=window.__solenethMediaVol;"
            "    if(!t)return;"
            "    if((Date.now()-(window.__solenethLastUserVolClick||0))<=1500)return;"
            "    var el=e&&e.target;"
            "    if(el&&el.tagName&&(el.tagName==='VIDEO'||el.tagName==='AUDIO')){"
            "      try{"
            "        if(Math.abs((el.volume||0)-t.vol)>0.015) el.volume=t.vol;"
            "        if(Boolean(el.muted)!==t.muted) el.muted=t.muted;"
            "      }catch(_){}"
            "    }"
            "    try{"
            "      var mp=document.getElementById('movie_player');"
            "      if(mp&&typeof mp.setVolume==='function'&&typeof mp.getVolume==='function'){"
            "        if(Math.abs((Number(mp.getVolume())||0)-t.pct)>2) mp.setVolume(t.pct);"
            "      }"
            "    }catch(_){}"
            "  };"
            "  ['volumechange','play','playing','loadedmetadata','durationchange'].forEach(function(ev){"
            "    document.addEventListener(ev,guard,true);"
            "  });"
            "}"
            "})();"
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

    def _try_autoplay_playlist_js(self, service_key: str, shuffle: bool = False) -> bool:
        """Clicks the Play or Shuffle button on a YouTube Music or Spotify playlist page."""
        js = f"""
        (function() {{
            var svc = {json.dumps(service_key)};
            var wantsShuffle = {"true" if shuffle else "false"};
            var playing = false;
            document.querySelectorAll('audio,video').forEach(function(el) {{
                if (!el.paused && !el.ended && el.readyState >= 2) playing = true;
            }});
            if (playing) return true;

            var sels = [];
            if (svc === 'youtube_music') {{
                if (wantsShuffle) {{
                    sels.push(
                        'ytmusic-responsive-header-renderer button[aria-label="Shuffle" i]',
                        'ytmusic-responsive-header-renderer button[aria-label^="Shuffle " i]',
                        'button[aria-label="Shuffle" i]'
                    );
                }}
                sels.push(
                    'ytmusic-responsive-header-renderer ytmusic-play-button-renderer button',
                    'ytmusic-responsive-header-renderer ytmusic-play-button-renderer',
                    'ytmusic-responsive-header-renderer button[aria-label="Play" i]',
                    'ytmusic-responsive-header-renderer button[aria-label="Play all" i]',
                    'ytmusic-detail-header-renderer button[aria-label="Play" i]',
                    'ytmusic-detail-header-renderer button[aria-label="Play all" i]',
                    'button[aria-label="Play all" i]',
                    'ytmusic-responsive-list-item-renderer ytmusic-play-button-renderer button',
                    'ytmusic-responsive-list-item-renderer ytmusic-play-button-renderer'
                );
            }} else if (svc === 'spotify') {{
                sels.push(
                    '[data-testid="action-bar-row"] [data-testid="play-button"]',
                    '[data-testid="play-button"]'
                );
            }}
            var blocked = ['edit', 'playlist', 'add', 'save', 'share', 'download', 'delete'];
            for (var i = 0; i < sels.length; i++) {{
                var matches = document.querySelectorAll(sels[i]);
                for (var j = 0; j < matches.length; j++) {{
                    var btn = matches[j];
                    var lbl = (btn.getAttribute('aria-label') || '').toLowerCase();
                    if (!lbl) {{
                        var innerBtn = btn.querySelector && btn.querySelector('button');
                        if (innerBtn) lbl = (innerBtn.getAttribute('aria-label') || '').toLowerCase();
                    }}
                    var skip = false;
                    for (var k = 0; k < blocked.length; k++) {{
                        if (lbl.indexOf(blocked[k]) !== -1) {{ skip = true; break; }}
                    }}
                    if (skip) continue;
                    btn.click();
                    return true;
                }}
            }}
            return false;
        }})();
        """
        return bool(self._eval_js(js))

    def _find_ytmusic_library_playlist(self, playlist_name: str, timeout_sec: float = 5.0) -> Optional[Dict[str, str]]:
        """Scans (and caches) signed-in YouTube Music library playlists for a fuzzy title match."""
        target_key = _normalize_playlist_match_key(playlist_name)
        if not target_key:
            return None

        # Fast path: check fresh in-memory cache first (<1ms, zero navigation)
        if self._ytmusic_playlist_cache and (time.time() - self._ytmusic_playlist_cache_ts) < 600.0:
            cached = _match_playlist_in_map(self._ytmusic_playlist_cache, playlist_name, allow_substring=True)
            if cached:
                return cached

        try:
            self._eval_js("window.onbeforeunload = null;", timeout=0.6)
            self._navigate_url("https://music.youtube.com/library/playlists")
        except Exception as exc:
            logger.debug(f"[IN-APP MEDIA] Failed navigating to YTM library playlists: {exc}")
            return None

        deadline = time.time() + max(1.0, float(timeout_sec))
        scrolled = False
        time.sleep(1.0)
        scan_js = """
        (function() {
            var out = [];
            var seen = {};
            var cards = document.querySelectorAll('ytmusic-two-row-item-renderer');
            for (var i = 0; i < cards.length; i++) {
                var a = cards[i].querySelector('a[href*="playlist?list="], a[href*="browse/VL"]');
                var t = cards[i].querySelector('.title, yt-formatted-string.title');
                if (a && t) {
                    var href = a.getAttribute('href') || '';
                    var title = (t.textContent || '').trim();
                    if (href && title && !seen[href]) {
                        seen[href] = 1;
                        out.push({title: title, href: href});
                    }
                }
            }
            var links = document.querySelectorAll('a[href*="playlist?list="], a[href*="browse/VL"]');
            for (var j = 0; j < links.length; j++) {
                var lh = links[j].getAttribute('href') || '';
                var lt = (links[j].textContent || '').trim();
                if (lh && lt && !seen[lh]) {
                    seen[lh] = 1;
                    out.push({title: lt, href: lh});
                }
            }
            return JSON.stringify(out);
        })();
        """
        while time.time() < deadline:
            raw = self._eval_js(scan_js)
            items = []
            if isinstance(raw, str) and raw.strip():
                try:
                    items = json.loads(raw)
                except Exception:
                    items = []
            elif isinstance(raw, list):
                items = raw

            if items:
                scanned: Dict[str, Dict[str, str]] = {}
                for it in items:
                    if not isinstance(it, dict):
                        continue
                    title = str(it.get("title") or "").strip()
                    href = str(it.get("href") or "").strip()
                    cand_key = _normalize_playlist_match_key(title)
                    full_url = _normalize_ytmusic_playlist_url(href)
                    if cand_key and full_url and cand_key not in scanned:
                        scanned[cand_key] = {"title": title, "url": full_url}
                if scanned:
                    self._ytmusic_playlist_cache = scanned
                    self._ytmusic_playlist_cache_ts = time.time()
                    hit = _match_playlist_in_map(scanned, playlist_name, allow_substring=True)
                    if hit:
                        return hit
            if not scrolled and (deadline - time.time()) < (timeout_sec * 0.55):
                scrolled = True
                try:
                    self._eval_js("window.scrollTo(0, document.body.scrollHeight || 1200);", timeout=0.6)
                except Exception:
                    pass
            time.sleep(0.5)
        return None

    def _find_spotify_library_playlist(self, playlist_name: str, timeout_sec: float = 4.0) -> Optional[Dict[str, str]]:
        """Scans the signed-in Spotify web player library sidebar for a fuzzy playlist match."""
        target_key = _normalize_playlist_match_key(playlist_name)
        if not target_key:
            return None
        try:
            cur_url = str(self._eval_js("location.href || ''", timeout=1.0) or "")
            if "open.spotify.com" not in cur_url.lower():
                self._navigate_url("https://open.spotify.com")
                time.sleep(1.2)
        except Exception:
            pass

        deadline = time.time() + max(1.0, float(timeout_sec))
        scan_js = """
        (function() {
            var out = [];
            var seen = {};
            var links = document.querySelectorAll('a[href*="/playlist/"]');
            for (var i = 0; i < links.length; i++) {
                var href = links[i].getAttribute('href') || '';
                var title = (links[i].textContent || links[i].getAttribute('aria-label') || '').trim();
                if (href && title && !seen[href]) {
                    seen[href] = 1;
                    out.push({title: title, href: href});
                }
            }
            return JSON.stringify(out);
        })();
        """
        while time.time() < deadline:
            raw = self._eval_js(scan_js)
            items = []
            if isinstance(raw, str) and raw.strip():
                try:
                    items = json.loads(raw)
                except Exception:
                    items = []
            elif isinstance(raw, list):
                items = raw
            if items:
                exact_match = None
                substr_match = None
                for it in items:
                    if not isinstance(it, dict):
                        continue
                    title = str(it.get("title") or "").strip()
                    href = str(it.get("href") or "").strip()
                    cand_key = _normalize_playlist_match_key(title)
                    if not cand_key or not href:
                        continue
                    full_url = f"https://open.spotify.com{href}" if href.startswith("/") else href
                    if cand_key == target_key:
                        exact_match = {"title": title, "url": full_url}
                        break
                    if substr_match is None and (target_key in cand_key or cand_key in target_key):
                        substr_match = {"title": title, "url": full_url}
                if exact_match:
                    return exact_match
                if substr_match:
                    return substr_match
            time.sleep(0.5)
        return None

    def play_query(
        self,
        query: str,
        service_key: Optional[str] = None,
        open_pip: Optional[bool] = None,
        direct_url: Optional[str] = None,
        prefer_guide: bool = False,
        is_playlist: bool = False,
    ) -> Dict[str, Any]:
        if self._core_wv2 is None and self._child_wv is None and self._window is None:
            return {"status": "error", "message": "Embedded media player is not ready yet."}

        clean_q = str(query or "").strip()
        clean_direct_url = str(direct_url or "").strip()
        has_direct_url = clean_direct_url.lower().startswith(("http://", "https://"))
        inferred_svc = detect_service_from_url(clean_direct_url) if has_direct_url else None
        if inferred_svc and (not service_key or str(service_key).strip().lower() in ("", "default", "auto")):
            svc = inferred_svc
        else:
            svc = normalize_service_key(service_key, default=self.get_default_service())
        if svc not in STREAMING_SERVICES:
            svc = self.get_default_service()
        meta = STREAMING_SERVICES[svc]
        radio_only = self.is_radio_audio_only()

        resolved: Dict[str, Any] = {}
        target_url = meta["url"]
        is_personal_playlist = False
        matched_playlist_title = ""
        wants_shuffle = False
        if has_direct_url:
            target_url = clean_direct_url
        elif svc == "youtube_music":
            if clean_q:
                pl_kind, pl_name, wants_shuffle = classify_personal_playlist_query(clean_q, is_playlist=is_playlist)
                if pl_kind == "liked":
                    target_url = "https://music.youtube.com/playlist?list=LM"
                    is_personal_playlist = True
                    matched_playlist_title = "Liked Music"
                elif pl_kind == "custom":
                    found = self._find_ytmusic_library_playlist(pl_name)
                    if found:
                        target_url = found["url"]
                        is_personal_playlist = True
                        matched_playlist_title = found["title"]
                    else:
                        resolved = resolve_youtube_target(clean_q, prefer_music=True, radio_audio_only=radio_only)
                        target_url = resolved.get("url") or f"https://music.youtube.com/search?q={urllib.parse.quote_plus(clean_q)}"
                else:
                    cached_exact = (
                        _match_playlist_in_map(self._ytmusic_playlist_cache, clean_q, allow_substring=False)
                        if self._ytmusic_playlist_cache
                        else None
                    )
                    if cached_exact:
                        target_url = cached_exact["url"]
                        is_personal_playlist = True
                        matched_playlist_title = cached_exact["title"]
                    else:
                        resolved = resolve_youtube_target(clean_q, prefer_music=True, radio_audio_only=radio_only)
                        target_url = resolved.get("url") or f"https://music.youtube.com/search?q={urllib.parse.quote_plus(clean_q)}"
        elif svc == "youtube":
            if clean_q:
                resolved = resolve_youtube_target(clean_q, prefer_music=False, radio_audio_only=False, prefer_guide=prefer_guide)
                target_url = resolved.get("url") or f"https://www.youtube.com/results?search_query={urllib.parse.quote_plus(clean_q)}"
        elif svc == "spotify":
            if clean_q:
                pl_kind, pl_name, wants_shuffle = classify_personal_playlist_query(clean_q)
                if pl_kind == "liked":
                    target_url = "https://open.spotify.com/collection/tracks"
                    is_personal_playlist = True
                    matched_playlist_title = "Liked Songs"
                elif pl_kind == "custom":
                    found = self._find_spotify_library_playlist(pl_name)
                    if found:
                        target_url = found["url"]
                        is_personal_playlist = True
                        matched_playlist_title = found["title"]
                    else:
                        suffix = "/tracks" if radio_only else ""
                        target_url = f"https://open.spotify.com/search/{urllib.parse.quote(clean_q)}{suffix}"
                else:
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
            self._eval_js("window.onbeforeunload = null;", timeout=0.6)
            self._navigate_url(target_url)
        except Exception as exc:
            logger.error(f"[IN-APP MEDIA] Failed loading '{target_url}': {exc}")
            return {"status": "error", "message": f"Failed loading {meta['label']}: {exc}"}

        # YouTube / YouTube TV auto-open in 16:9 PiP without stealing focus; TV/Movie apps open in Full Media Mode; music stays hidden
        is_video_streamer = svc in _VIDEO_STREAMERS
        if open_pip is True or (open_pip is None and svc in ("youtube_tv", "youtube")):
            with self._lock:
                self._media_submode = "pip"
            self._emit_ui_action("enter_media_mode", {"submode": "pip", "activate": False})
        elif open_pip is False and svc == "youtube":
            with self._lock:
                self._media_submode = "full"
            self._emit_ui_action("enter_media_mode", {"submode": "full", "activate": True})
        elif is_video_streamer:
            with self._lock:
                self._media_submode = "full"
            self._emit_ui_action("enter_media_mode", {"submode": "full", "activate": True})
        elif not self._child_visible:
            self.sync_child_webview_layout(visible=False)

        verified = False
        song_mode_checked = False
        if svc != "youtube_tv" and not is_video_streamer:
            max_wait = 8.0 if svc == "youtube_music" else (6.0 if svc in ("spotify", "pandora") else 4.5)
            deadline = time.time() + max_wait
            time.sleep(1.2)
            while time.time() < deadline:
                try:
                    self._apply_volume_js(self._volume_pct)
                    if svc == "youtube_music" and radio_only and not song_mode_checked:
                        if self._ensure_ytmusic_song_mode_js():
                            song_mode_checked = True
                    clicked = (
                        self._try_autoplay_playlist_js(svc, shuffle=wants_shuffle)
                        if is_personal_playlist
                        else False
                    )
                    if not clicked:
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
            if not verified:
                logger.warning(
                    f"[IN-APP MEDIA] Playback did not confirm 'Playing' within {max_wait:.1f}s "
                    f"for {meta['label']} (query='{clean_q}')."
                )

        state = self.get_now_playing_state() or {"active": True}
        self._emit_state(state)

        display_title = state.get("title") or clean_q or meta["label"]
        display_artist = state.get("artist") or meta["label"]
        if svc == "youtube_tv" or is_video_streamer:
            msg = f"Opened {meta['label']} in HUD Media Mode."
        elif matched_playlist_title:
            msg = f"Playing your playlist '{matched_playlist_title}' in-app on {meta['label']}."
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
            self._user_set_volume = True
            self._muted = (clamped <= 0)
            if clamped > 0:
                self._pre_mute_volume_pct = clamped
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

    def _skip_track_with_fallback(self, direction: str, svc: str) -> Tuple[bool, str]:
        """Advances next/previous track reliably across Full Media Mode, PiP, and background playback.
        Prefers visible player-bar buttons, falls back to #movie_player / playerApi_ on YouTube/YTMusic,
        and returns False if nothing advanced so MediaControllerService falls back to WinRT SMTC / media keys."""
        is_next = (direction == "next")
        if is_next:
            msg_ok = "Skipped to next track."
            msg_fail = "Next control did not advance track."
            yt_api_method = "nextVideo"
            sels_map = {
                "spotify": ['[data-testid="control-button-skip-forward"]', 'button[aria-label*="Next" i]'],
                "pandora": ['[data-qa="skip_button"]', '.SkipButton', 'button[aria-label*="Skip" i]', 'button[aria-label*="Next" i]'],
                "youtube": ['.ytp-next-button', 'a.ytp-next-button', '#movie_player .ytp-next-button', 'button[aria-label*="Next" i]'],
                "apple_music": ['button[aria-label*="Next" i]', '[data-testid="next-button"]'],
                "default": [
                    'ytmusic-player-bar .next-button',
                    'ytmusic-player-bar tp-yt-paper-icon-button.next-button',
                    'ytmusic-player-bar button[aria-label*="Next" i]',
                    '.next-button',
                    'button[aria-label*="Next" i]',
                ],
            }
        else:
            msg_ok = "Returned to previous track."
            msg_fail = "Previous control did not change track."
            yt_api_method = "previousVideo"
            sels_map = {
                "spotify": ['[data-testid="control-button-skip-back"]', 'button[aria-label*="Previous" i]'],
                "pandora": ['[data-qa="replay_button"]', '.ReplayButton', 'button[aria-label*="Replay" i]', 'button[aria-label*="Previous" i]'],
                "youtube": ['.ytp-prev-button', 'a.ytp-prev-button', '#movie_player .ytp-prev-button', 'button[aria-label*="Previous" i]'],
                "apple_music": ['button[aria-label*="Previous" i]', '[data-testid="previous-button"]'],
                "default": [
                    'ytmusic-player-bar .previous-button',
                    'ytmusic-player-bar tp-yt-paper-icon-button.previous-button',
                    'ytmusic-player-bar button[aria-label*="Previous" i]',
                    '.previous-button',
                    'button[aria-label*="Previous" i]',
                ],
            }

        sels = sels_map.get(svc, sels_map["default"])
        is_yt_family = svc in ("youtube_music", "youtube")

        def _parse_js_dict(raw: Any) -> Optional[Dict[str, Any]]:
            if isinstance(raw, dict):
                return raw
            if isinstance(raw, str) and raw.strip().startswith("{"):
                try:
                    val = json.loads(raw)
                    return val if isinstance(val, dict) else None
                except Exception:
                    return None
            return None

        def _read_snap() -> Dict[str, Any]:
            raw = self._eval_js(
                "(function(){"
                "var t='';var u=location.href||'';var ct=0;"
                "try{var ms=navigator.mediaSession&&navigator.mediaSession.metadata;if(ms&&ms.title)t=ms.title;}catch(_){}"
                "if(!t){try{var e=document.querySelector('ytmusic-player-bar .title,h1.ytd-watch-metadata yt-formatted-string,[data-testid=\"context-item-link\"]');if(e)t=(e.textContent||'').trim();}catch(_){}}"
                "try{var m=document.querySelector('video,audio');if(m&&isFinite(m.currentTime))ct=Number(m.currentTime)||0;}catch(_){}"
                "return JSON.stringify({title:t,url:u,time:ct});"
                "})();"
            )
            return _parse_js_dict(raw) or {}

        snap_before = _read_snap()
        click_raw = self._eval_js(f"""
        (function(){{
            var sels = {json.dumps(sels)};
            function isVisible(el) {{
                try {{
                    var r = el.getBoundingClientRect();
                    if (!r || r.width <= 0 || r.height <= 0) return false;
                    var cs = window.getComputedStyle(el);
                    return cs.display !== 'none' && cs.visibility !== 'hidden' && cs.opacity !== '0';
                }} catch (_) {{ return false; }}
            }}
            function tryClick(el) {{
                if (!el) return false;
                if (el.disabled || el.getAttribute('aria-disabled') === 'true') return false;
                var inner = el.querySelector && el.querySelector('button');
                if (inner && !inner.disabled && inner.getAttribute('aria-disabled') !== 'true') {{
                    inner.click();
                    return true;
                }}
                if (el.shadowRoot) {{
                    var sb = el.shadowRoot.querySelector('button');
                    if (sb && !sb.disabled && sb.getAttribute('aria-disabled') !== 'true') {{
                        sb.click();
                        return true;
                    }}
                }}
                if (typeof el.click === 'function') {{
                    el.click();
                    return true;
                }}
                return false;
            }}
            for (var pass = 0; pass < 2; pass++) {{
                for (var i = 0; i < sels.length; i++) {{
                    var nodes = document.querySelectorAll(sels[i]);
                    for (var j = 0; j < nodes.length; j++) {{
                        var el = nodes[j];
                        if (pass === 0 && !isVisible(el)) continue;
                        if (pass === 1 && isVisible(el)) continue;
                        if (tryClick(el)) {{
                            return JSON.stringify({{clicked: true, method: (pass === 0 ? 'dom_visible:' : 'dom_hidden:') + sels[i]}});
                        }}
                    }}
                }}
            }}
            return JSON.stringify({{clicked: false, method: 'none'}});
        }})();
        """)

        parsed_click = _parse_js_dict(click_raw)
        if parsed_click is not None:
            clicked = bool(parsed_click.get("clicked"))
            method = str(parsed_click.get("method") or "none")
        else:
            clicked = bool(click_raw)
            method = "dom_bool" if clicked else "none"

        def _did_change(before: Dict[str, Any], after: Dict[str, Any]) -> bool:
            if not before or not after:
                return False
            if before.get("title") and after.get("title") and before.get("title") != after.get("title"):
                return True
            if before.get("url") and after.get("url") and before.get("url") != after.get("url"):
                return True
            if not is_next:
                bt = float(before.get("time") or 0.0)
                at = float(after.get("time") or 0.0)
                if bt > 2.0 and at < bt - 1.5:
                    return True
            return False

        if clicked:
            time.sleep(0.35)
        snap_after = _read_snap() if is_yt_family else {}
        changed = _did_change(snap_before, snap_after) if (snap_before and snap_after) else False

        if is_yt_family and (not clicked or (snap_before and snap_after and not changed)):
            api_raw = self._eval_js(f"""
            (function(){{
                try {{
                    var mp = document.getElementById('movie_player');
                    if (mp && typeof mp.{yt_api_method} === 'function') {{
                        mp.{yt_api_method}();
                        return JSON.stringify({{clicked: true, method: 'movie_player.{yt_api_method}'}});
                    }}
                }} catch (_) {{}}
                try {{
                    var bar = document.querySelector('ytmusic-player-bar');
                    var api = bar && bar.playerApi_;
                    if (api && typeof api.{yt_api_method} === 'function') {{
                        api.{yt_api_method}();
                        return JSON.stringify({{clicked: true, method: 'playerApi_.{yt_api_method}'}});
                    }}
                }} catch (_) {{}}
                return JSON.stringify({{clicked: false, method: 'yt_api_missing'}});
            }})();
            """)
            parsed_api = _parse_js_dict(api_raw)
            if parsed_api is not None:
                if parsed_api.get("clicked"):
                    clicked = True
                    method = str(parsed_api.get("method") or method)
                    time.sleep(0.35)
            elif bool(api_raw):
                clicked = True
                method = f"yt_api.{yt_api_method}"
                time.sleep(0.35)

        logger.info(
            f"[IN-APP MEDIA] control('{direction}') svc={svc} submode={self._media_submode} "
            f"clicked={clicked} method={method}"
        )
        if not clicked:
            return False, msg_fail

        if getattr(self, "_user_set_volume", False):
            self._apply_volume_js(self._volume_pct)
        self._emit_state()

        def _post_skip_sync():
            time.sleep(1.0)
            try:
                if getattr(self, "_user_set_volume", False):
                    self._apply_volume_js(self.get_volume())
                self._emit_state()
            except Exception:
                pass

        threading.Thread(
            target=_post_skip_sync,
            daemon=True,
            name=f"Soleneth-Media{direction.title()}Sync",
        ).start()
        return True, msg_ok

    def control(self, action: str, value: Optional[int] = None) -> Tuple[bool, str]:
        raw_act = str(action or "").strip().lower()
        act = raw_act
        parsed_val = value
        if ":" in raw_act:
            act_part, val_part = raw_act.split(":", 1)
            act = act_part.strip()
            if parsed_val is None:
                try:
                    parsed_val = int(float(val_part.strip()))
                except Exception:
                    parsed_val = None

        if act in ("show_hub", "media_hub"):
            self.show_media_hub()
            return True, "Opened Media Hub."
        if act in ("show_pip", "pip_on"):
            self._emit_ui_action("enter_media_mode", {"submode": "pip", "activate": False})
            self._emit_state()
            return True, "Switched HUD to Media PiP."
        if act in ("show_media_full", "media_full", "open_media_full"):
            self._emit_ui_action("enter_media_mode", {"submode": "full", "activate": True})
            self._emit_state()
            return True, "Switched HUD to Full Media Mode."
        if act in ("hide_pip", "pip_off", "exit_media", "exit_media_mode"):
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

        if act in ("seek_forward", "fast_forward"):
            delta = max(1, min(300, int(parsed_val if parsed_val is not None else 15)))
            self._eval_js(
                f"document.querySelectorAll('video,audio').forEach(function(el){{try{{if(isFinite(el.duration))el.currentTime=Math.min(el.duration,el.currentTime+{delta});else el.currentTime+={delta};}}catch(_){{}}}});"
            )
            return True, f"Skipped ahead {delta} seconds."

        if act in ("seek_back", "rewind"):
            delta = max(1, min(300, int(parsed_val if parsed_val is not None else 15)))
            self._eval_js(
                f"document.querySelectorAll('video,audio').forEach(function(el){{try{{el.currentTime=Math.max(0,el.currentTime-{delta});}}catch(_){{}}}});"
            )
            return True, f"Rewound {delta} seconds."

        if act in ("restart", "start_over"):
            self._eval_js(
                "document.querySelectorAll('video,audio').forEach(function(el){try{el.currentTime=0;}catch(_){}});"
            )
            return True, "Restarted playback."

        if act == "mute":
            with self._lock:
                if self._volume_pct > 0:
                    self._pre_mute_volume_pct = self._volume_pct
                self._muted = True
            self._eval_js("document.querySelectorAll('video,audio').forEach(function(el){try{el.muted=true;}catch(_){}});")
            self._emit_state()
            return True, "Muted media."

        if act == "unmute":
            with self._lock:
                self._muted = False
                restore_vol = self._volume_pct if self._volume_pct > 0 else (self._pre_mute_volume_pct or 80)
                self._volume_pct = restore_vol
            self._apply_volume_js(restore_vol)
            self._emit_state()
            return True, "Unmuted media."

        if act == "volume_up":
            delta = max(1, min(100, int(parsed_val if parsed_val is not None else 15)))
            new_vol = self.set_volume(self._volume_pct + delta)
            return True, f"Media volume set to {new_vol}%."

        if act == "volume_down":
            delta = max(1, min(100, int(parsed_val if parsed_val is not None else 15)))
            new_vol = self.set_volume(self._volume_pct - delta)
            return True, f"Media volume set to {new_vol}%."

        if act == "set_volume":
            target = 80 if parsed_val is None else int(parsed_val)
            new_vol = self.set_volume(target)
            return True, f"Media volume set to {new_vol}%."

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
            return self._skip_track_with_fallback("next", svc)

        if act in ("previous", "prev", "previous_track"):
            return self._skip_track_with_fallback("previous", svc)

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
                var vt = window.__solenethMediaVol;
                var allowClamp = Boolean(vt && (Date.now() - (window.__solenethLastUserVolClick || 0)) > 1500);
                for (var i = 0; i < els.length; i++) {{
                    if (allowClamp) {{
                        try {{
                            if (Math.abs((els[i].volume || 0) - vt.vol) > 0.015) els[i].volume = vt.vol;
                            if (Boolean(els[i].muted) !== vt.muted) els[i].muted = vt.muted;
                        }} catch (_) {{}}
                    }}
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
