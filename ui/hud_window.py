"""
Soleneth - UI Subsystem: HUD Window Runner
Manages pywebview window initialization, styling, floating HUD overlay, system tray, and GUI lifecycle.
"""

import json
import os
import sys
import threading
import time
import webview
from pathlib import Path
from typing import Optional

from core.config_manager import has_configured_api_key
from core.logger import get_logger
from core.paths import get_resource_dir, get_webview_cache_dir
from core.screen_stream import ensure_thread_desktop
from ui.tray import SystemTrayManager

logger = get_logger("HudWindow")


_CACHED_USER32 = None


def _get_user32():
    """
    Returns an isolated, 64-bit-typed ctypes.WinDLL('user32') handle.
    Unlike pywin32's win32gui (which holds the Python GIL during cross-thread
    SetWindowLong/SetWindowPos calls and can deadlock against WinForms/WebView2),
    ctypes.WinDLL ALWAYS releases the GIL before invoking Win32 APIs.
    """
    global _CACHED_USER32
    if _CACHED_USER32 is not None:
        return _CACHED_USER32
    import ctypes
    from ctypes import wintypes

    u32 = ctypes.WinDLL("user32", use_last_error=True)
    u32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
    u32.FindWindowW.restype = wintypes.HWND
    u32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    u32.ShowWindow.restype = wintypes.BOOL
    u32.SetWindowPos.argtypes = [
        wintypes.HWND,
        wintypes.HWND,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.UINT,
    ]
    u32.SetWindowPos.restype = wintypes.BOOL
    u32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    u32.GetWindowRect.restype = wintypes.BOOL
    u32.IsWindow.argtypes = [wintypes.HWND]
    u32.IsWindow.restype = wintypes.BOOL
    u32.IsWindowVisible.argtypes = [wintypes.HWND]
    u32.IsWindowVisible.restype = wintypes.BOOL
    if hasattr(u32, "GetWindowLongPtrW"):
        u32.GetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
        u32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
        u32.SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
        u32.SetWindowLongPtrW.restype = ctypes.c_ssize_t
    else:
        u32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
        u32.GetWindowLongW.restype = ctypes.c_long
        u32.SetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_long]
        u32.SetWindowLongW.restype = ctypes.c_long
    u32.SetLayeredWindowAttributes.argtypes = [
        wintypes.HWND,
        wintypes.COLORREF,
        ctypes.c_ubyte,
        wintypes.DWORD,
    ]
    u32.SetLayeredWindowAttributes.restype = wintypes.BOOL
    _CACHED_USER32 = u32
    return u32


def _get_win_exstyle(u32, hwnd: int, gwl_exstyle: int) -> int:
    if hasattr(u32, "GetWindowLongPtrW"):
        return int(u32.GetWindowLongPtrW(int(hwnd), int(gwl_exstyle)))
    return int(u32.GetWindowLongW(int(hwnd), int(gwl_exstyle)))


def _set_win_exstyle(u32, hwnd: int, gwl_exstyle: int, new_style: int) -> int:
    if hasattr(u32, "SetWindowLongPtrW"):
        return int(u32.SetWindowLongPtrW(int(hwnd), int(gwl_exstyle), int(new_style)))
    return int(u32.SetWindowLongW(int(hwnd), int(gwl_exstyle), int(new_style)))


def force_foreground_window(hwnd: int, maximize: bool = False):
    """
    Brings a window to the foreground and unminimizes/maximizes it reliably on Windows,
    bypassing foreground lock restrictions by attaching input threads.
    """
    if sys.platform != "win32" or not hwnd:
        return
    try:
        import ctypes
        import win32con

        user32 = ctypes.windll.user32
        u32 = _get_user32()
        user32.AllowSetForegroundWindow(-1)

        cur_thread_id = user32.GetCurrentThreadId()
        fore_hwnd = user32.GetForegroundWindow()
        fore_thread_id = user32.GetWindowThreadProcessId(fore_hwnd, 0) if fore_hwnd else 0

        attached = False
        if fore_thread_id and fore_thread_id != cur_thread_id:
            attached = bool(user32.AttachThreadInput(cur_thread_id, fore_thread_id, True))

        try:
            cmd = win32con.SW_MAXIMIZE if maximize else win32con.SW_RESTORE
            u32.ShowWindow(int(hwnd), cmd)
            user32.BringWindowToTop(hwnd)
            user32.SetForegroundWindow(hwnd)
        finally:
            if attached:
                user32.AttachThreadInput(cur_thread_id, fore_thread_id, False)
    except Exception as e:
        logger.warning("force_foreground_window error: %s", e)


def _get_overlay_hwnd(window: Optional[webview.Window]) -> Optional[int]:
    """Safely resolves the native Win32 HWND for the HUD overlay window."""
    if sys.platform != "win32" or not window:
        return None
    try:
        native = getattr(window, "native", None)
        if native is not None and hasattr(native, "Handle"):
            try:
                hwnd = int(native.Handle.ToInt64())
                if hwnd:
                    return hwnd
            except Exception:
                pass
        u32 = _get_user32()
        hwnd = u32.FindWindowW(None, "Soleneth Overlay")
        return int(hwnd) if hwnd else None
    except Exception:
        return None


def _get_dpi_scale_for_window(window: Optional[webview.Window] = None) -> float:
    """Returns the effective DPI scale factor (e.g. 1.0, 1.25, 1.5, 2.0) for the overlay window or primary display."""
    if sys.platform == "win32":
        try:
            import ctypes
            hwnd = _get_overlay_hwnd(window)
            if hwnd:
                dpi = ctypes.windll.user32.GetDpiForWindow(int(hwnd))
                if dpi and dpi >= 96:
                    return float(dpi) / 96.0
        except Exception:
            pass
    try:
        monitors = get_monitor_work_areas()
        primary = next((m for m in monitors if m.get("is_primary")), monitors[0])
        scale = float(primary.get("scale", 1.0) or 1.0)
        if scale > 0:
            return scale
    except Exception:
        pass
    return 1.0


def _get_overlay_physical_rect(window: Optional[webview.Window]) -> Optional[tuple[int, int, int, int]]:
    """Returns (x, y, width, height) of the overlay window in Win32 physical screen pixels."""
    if sys.platform == "win32" and window is not None:
        hwnd = _get_overlay_hwnd(window)
        if hwnd:
            try:
                import win32gui
                left, top, right, bottom = win32gui.GetWindowRect(hwnd)
                return (int(left), int(top), max(1, int(right - left)), max(1, int(bottom - top)))
            except Exception:
                pass
    if window is not None:
        try:
            x = getattr(window, "x", None)
            y = getattr(window, "y", None)
            w = getattr(window, "width", None)
            h = getattr(window, "height", None)
            if x is not None and y is not None and w is not None and h is not None:
                scale = _get_dpi_scale_for_window(window)
                return (
                    int(round(x * scale)),
                    int(round(y * scale)),
                    max(1, int(round(w * scale))),
                    max(1, int(round(h * scale))),
                )
        except Exception:
            pass
    return None


def move_overlay_physical(window: Optional[webview.Window], phys_x: int, phys_y: int) -> bool:
    """
    Moves the HUD overlay to exact Win32 physical screen coordinates (phys_x, phys_y)
    without pywebview WinForms double-multiplying by DPI scale.
    Falls back to DPI-adjusted window.move() when no native HWND exists (e.g. unit tests / non-Windows).
    """
    if window is None:
        return False
    if sys.platform == "win32":
        hwnd = _get_overlay_hwnd(window)
        if hwnd:
            try:
                import ctypes
                SWP_NOSIZE = 0x0001
                SWP_NOZORDER = 0x0004
                SWP_NOACTIVATE = 0x0010
                ctypes.windll.user32.SetWindowPos(
                    int(hwnd),
                    0,
                    int(phys_x),
                    int(phys_y),
                    0,
                    0,
                    SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE,
                )
                return True
            except Exception:
                pass
    try:
        scale = _get_dpi_scale_for_window(window)
        window.move(int(round(phys_x / scale)), int(round(phys_y / scale)))
        return True
    except Exception:
        return False


def set_overlay_bounds_physical(
    window: Optional[webview.Window],
    phys_x: int,
    phys_y: int,
    phys_w: int,
    phys_h: int,
) -> bool:
    """
    Sets the HUD overlay's exact physical position AND size atomically via Win32 SetWindowPos.
    Works even while the window is hidden (unlike pywebview's @_shown_call resize()), preventing
    any 1-frame flash of stale bounds when revealing the overlay (e.g. Dot -> Mini).
    """
    if window is None:
        return False
    w = max(1, int(phys_w))
    h = max(1, int(phys_h))
    if sys.platform == "win32":
        hwnd = _get_overlay_hwnd(window)
        if hwnd:
            try:
                u32 = _get_user32()
                SWP_NOZORDER = 0x0004
                SWP_NOACTIVATE = 0x0010
                u32.SetWindowPos(
                    int(hwnd),
                    0,
                    int(phys_x),
                    int(phys_y),
                    w,
                    h,
                    SWP_NOZORDER | SWP_NOACTIVATE,
                )
                return True
            except Exception:
                pass
    return move_overlay_physical(window, phys_x, phys_y)


def show_overlay_no_activate(window: Optional[webview.Window], mode: str = "normal") -> bool:
    """
    Reveals or keeps the HUD overlay topmost WITHOUT calling WinForms Form.Activate(),
    preventing Ctrl+Space mode switches (especially Mini -> Normal -> Max) from stealing
    focus from fullscreen/borderless games or popping the OS mouse cursor onto the screen.
    Falls back to window.show() when no native HWND exists (non-Windows / unit test mocks).
    """
    if window is None:
        return False
    if sys.platform == "win32":
        hwnd = _get_overlay_hwnd(window)
        if hwnd:
            try:
                import win32con
                u32 = _get_user32()
                if u32.IsWindowVisible(int(hwnd)):
                    u32.SetWindowPos(
                        int(hwnd),
                        win32con.HWND_TOPMOST,
                        0, 0, 0, 0,
                        win32con.SWP_NOMOVE | win32con.SWP_NOSIZE | win32con.SWP_NOACTIVATE,
                    )
                    return True

                events = getattr(window, "events", None)
                shown_ev = getattr(events, "shown", None) if events is not None else None
                shown_before = bool(shown_ev is not None and hasattr(shown_ev, "is_set") and shown_ev.is_set())
                if shown_before:
                    u32.ShowWindow(int(hwnd), win32con.SW_SHOWNOACTIVATE)
                    u32.SetWindowPos(
                        int(hwnd),
                        win32con.HWND_TOPMOST,
                        0, 0, 0, 0,
                        win32con.SWP_NOMOVE | win32con.SWP_NOSIZE | win32con.SWP_NOACTIVATE | win32con.SWP_SHOWWINDOW,
                    )
                    return True

                # First-ever reveal of a hidden=True pywebview window so events.shown fires:
                # temporarily add WS_EX_NOACTIVATE before window.show(), then restore mode shape.
                ex_style = _get_win_exstyle(u32, hwnd, win32con.GWL_EXSTYLE)
                _set_win_exstyle(u32, hwnd, win32con.GWL_EXSTYLE, ex_style | win32con.WS_EX_NOACTIVATE)
                try:
                    window.show()
                finally:
                    apply_hud_window_shape(window, mode)
                return True
            except Exception as err:
                logger.warning("show_overlay_no_activate error: %s", err)
    try:
        window.show()
        return True
    except Exception:
        return False


def hide_overlay_no_activate(window: Optional[webview.Window]) -> bool:
    """Hides the native overlay HWND directly (ensures SW_SHOWNOACTIVATE windows hide cleanly)."""
    if window is None or sys.platform != "win32":
        return False
    hwnd = _get_overlay_hwnd(window)
    if not hwnd:
        return False
    try:
        import win32con
        u32 = _get_user32()
        if u32.IsWindowVisible(int(hwnd)):
            u32.ShowWindow(int(hwnd), win32con.SW_HIDE)
            return True
    except Exception:
        pass
    return False


def apply_hud_window_shape(window: Optional[webview.Window], mode: str):
    """
    Applies OS-level window styling for the HUD overlay.
    Avoids Win32 GDI SetWindowRgn which conflicts with Chromium/WebView2
    DirectComposition GPU rendering and causes the overlay window to render blank.
    On Windows 11+, requests native DWM rounded corners via DwmSetWindowAttribute;
    CSS border-radius handles visual card rounding across all modes.
    """
    if sys.platform != "win32" or not window:
        return
    try:
        import ctypes

        u32 = _get_user32()
        hwnd = None
        if hasattr(window, "native") and window.native and hasattr(window.native, "Handle"):
            try:
                hwnd = int(window.native.Handle.ToInt64())
            except Exception:
                hwnd = None
        if not hwnd:
            hwnd = int(u32.FindWindowW(None, "Soleneth Overlay") or 0)
        if not hwnd:
            return

        # On Windows 11+ (build >= 22000), enable DWM native rounded corners cleanly for card modes
        norm_mode = (mode or "").lower()
        try:
            DWMWA_WINDOW_CORNER_PREFERENCE = 33
            DWMWCP_ROUND = 2
            ctypes.windll.dwmapi.DwmSetWindowAttribute(
                ctypes.c_void_p(hwnd),
                DWMWA_WINDOW_CORNER_PREFERENCE,
                ctypes.byref(ctypes.c_int(DWMWCP_ROUND)),
                ctypes.sizeof(ctypes.c_int)
            )
        except Exception:
            pass

        # Apply WS_EX_TOOLWINDOW so the floating HUD overlay doesn't pollute Windows 11 Alt+Tab / taskbar,
        # and WS_EX_NOACTIVATE in mini mode so it never steals game focus.
        # Uses GIL-releasing ctypes User32 calls (NEVER win32gui.SetWindowLong/SetWindowPos, which hold
        # the Python GIL while sending cross-thread WM_STYLECHANGING and deadlock WinForms/WebView2).
        try:
            import win32con
            ex_style = _get_win_exstyle(u32, hwnd, win32con.GWL_EXSTYLE)
            new_style = (ex_style | win32con.WS_EX_TOOLWINDOW) & ~win32con.WS_EX_APPWINDOW
            if norm_mode == "mini":
                new_style |= win32con.WS_EX_NOACTIVATE
            else:
                new_style &= ~win32con.WS_EX_NOACTIVATE
            new_style &= ~win32con.WS_EX_TRANSPARENT
            if new_style != ex_style:
                _set_win_exstyle(u32, hwnd, win32con.GWL_EXSTYLE, new_style)
                u32.SetWindowPos(
                    hwnd,
                    win32con.HWND_TOPMOST,
                    0, 0, 0, 0,
                    win32con.SWP_NOMOVE | win32con.SWP_NOSIZE | win32con.SWP_NOACTIVATE | win32con.SWP_FRAMECHANGED
                )
        except Exception:
            pass
    except Exception as e:
        logger.warning("Failed to apply window shape: %s", e)


def apply_hud_window_opacity(window: Optional[webview.Window], opacity: float) -> bool:
    """
    Applies native desktop window opacity (0.20..1.00) to the floating HUD overlay HWND
    using GIL-releasing ctypes calls (`WS_EX_LAYERED` + `SetLayeredWindowAttributes`).
    Removes `WS_EX_LAYERED` at 100% opacity to avoid layered-window overhead.
    """
    from ui.dot_overlay import normalize_hud_opacity

    if sys.platform != "win32" or not window:
        return False
    norm_opacity = normalize_hud_opacity(opacity)
    hwnd = _get_overlay_hwnd(window)
    if not hwnd:
        return False
    try:
        u32 = _get_user32()
        GWL_EXSTYLE = -20
        WS_EX_LAYERED = 0x00080000
        LWA_ALPHA = 0x00000002
        alpha_byte = max(51, min(255, int(round(norm_opacity * 255.0))))
        ex_style = _get_win_exstyle(u32, hwnd, GWL_EXSTYLE)
        if alpha_byte >= 255:
            if ex_style & WS_EX_LAYERED:
                u32.SetLayeredWindowAttributes(int(hwnd), 0, 255, LWA_ALPHA)
                _set_win_exstyle(u32, hwnd, GWL_EXSTYLE, ex_style & ~WS_EX_LAYERED)
            return True
        if not (ex_style & WS_EX_LAYERED):
            _set_win_exstyle(u32, hwnd, GWL_EXSTYLE, ex_style | WS_EX_LAYERED)
        u32.SetLayeredWindowAttributes(int(hwnd), 0, alpha_byte, LWA_ALPHA)
        return True
    except Exception as e:
        logger.warning("Failed to apply HUD window opacity: %s", e)
        return False


def get_monitor_work_areas() -> list:
    """
    Returns a list of connected monitor work areas (excluding taskbars)
    in the same physical screen coordinate space used by DPI-aware WinForms/PyWebView.
    """
    monitors = []
    if sys.platform == "win32":
        try:
            import win32api
            import ctypes
            for hmon, _, _ in win32api.EnumDisplayMonitors():
                info = win32api.GetMonitorInfo(hmon)
                work = info.get("Work") or info.get("rcWork") or info.get("Monitor")
                is_primary = bool(info.get("Flags", 0) & 1)
                if work:
                    scale = 1.0
                    try:
                        dpi_x = ctypes.c_uint()
                        dpi_y = ctypes.c_uint()
                        ctypes.windll.shcore.GetDpiForMonitor(int(hmon), 0, ctypes.byref(dpi_x), ctypes.byref(dpi_y))
                        if dpi_x.value > 0:
                            scale = dpi_x.value / 96.0
                    except Exception:
                        pass

                    # Process is Per-Monitor DPI v2 aware: keep work area coordinates in physical
                    # screen pixels so mixed-DPI origins and WinForms window.x/window.y match 1:1.
                    monitors.append({
                        "left": int(work[0]),
                        "top": int(work[1]),
                        "right": int(work[2]),
                        "bottom": int(work[3]),
                        "scale": scale,
                        "is_primary": is_primary
                    })
        except Exception:
            pass

    if not monitors:
        try:
            for s in webview.screens:
                monitors.append({
                    "left": s.x,
                    "top": s.y,
                    "right": s.x + s.width,
                    "bottom": s.y + s.height,
                    "is_primary": (s.x == 0 and s.y == 0)
                })
        except Exception:
            pass

    if not monitors:
        monitors.append({"left": 0, "top": 0, "right": 1920, "bottom": 1080, "is_primary": True})
    return monitors


def clamp_window_position(
    x: Optional[int],
    y: Optional[int],
    width: int = 210,
    height: int = 56,
    margin: int = 16
) -> tuple[int, int]:
    """
    Ensures that a window of given width and height is completely visible on
    the most appropriate active monitor's work area, with a safe margin.
    If coordinates are missing, off-screen, or invalid, defaults to the
    top-right corner of the primary display.
    """
    monitors = get_monitor_work_areas()
    primary = next((m for m in monitors if m["is_primary"]), monitors[0])

    if x is None or y is None:
        def_x = primary["right"] - width - 24
        def_y = primary["top"] + 24
        return (int(def_x), int(def_y))

    x, y = int(x), int(y)

    # Find monitor that has the largest overlap with the window rectangle
    best_mon = None
    best_area = 0
    for m in monitors:
        iw = max(0, min(x + width, m["right"]) - max(x, m["left"]))
        ih = max(0, min(y + height, m["bottom"]) - max(y, m["top"]))
        area = iw * ih
        if area > best_area:
            best_area = area
            best_mon = m

    # If zero overlap with any monitor, find the closest monitor
    if best_area <= 0 or not best_mon:
        cx, cy = x + width / 2, y + height / 2
        closest_mon = None
        min_dist = float("inf")
        for m in monitors:
            mcx = (m["left"] + m["right"]) / 2
            mcy = (m["top"] + m["bottom"]) / 2
            dist = (cx - mcx) ** 2 + (cy - mcy) ** 2
            if dist < min_dist:
                min_dist = dist
                closest_mon = m
        best_mon = closest_mon or primary

    min_x = best_mon["left"] + margin
    max_x = max(min_x, best_mon["right"] - width - margin)
    clamped_x = max(min_x, min(x, max_x))

    min_y = best_mon["top"] + margin
    max_y = max(min_y, best_mon["bottom"] - height - margin)
    clamped_y = max(min_y, min(y, max_y))

    return (int(clamped_x), int(clamped_y))


def _fit_media_size_16_9(width: int, submode: str = "pip") -> tuple[int, int]:
    """Returns (width, height) whose embedded video viewport is exact 16:9 after chrome insets."""
    is_pip = str(submode or "pip").strip().lower() == "pip"
    min_w, max_w = (240, 1600) if is_pip else (480, 1920)
    chrome_w = 12
    chrome_h = 12 if is_pip else 44
    w = max(min_w, min(max_w, int(round(float(width)))))
    h = int(round(((w - chrome_w) * 9.0) / 16.0)) + chrome_h
    return (w, h)


class HUDBridge:
    """
    Exposes HUD-specific view mode and window resizing APIs to PyWebView.
    All internal non-RPC fields are prefixed with '_' to prevent pywebview reflection loops.
    """

    def __init__(self, window: Optional[webview.Window], bridge):
        self._window = window
        self._bridge = bridge
        self._mini_narrow_size = (176, 56)
        self._mini_wide_size = (245, 56)
        self._mini_fps_visible = False
        self._mode_lock = threading.Lock()
        self._drag_lock = threading.Lock()
        self._is_native_dragging = False
        self._cancel_drag_event = threading.Event()
        self._suppress_move_save_until = 0.0
        ui_cfg = (bridge.get_raw_config().get("ui", {}) if (bridge and hasattr(bridge, "get_raw_config")) else {}) or {}
        norm_raw = ui_cfg.get("hud_normal_size")
        max_raw = ui_cfg.get("hud_max_size")
        media_raw = ui_cfg.get("hud_media_size")
        media_pip_raw = ui_cfg.get("hud_media_pip_size")
        self._normal_size = (
            (max(200, int(norm_raw[0])), max(80, int(norm_raw[1])))
            if isinstance(norm_raw, (list, tuple)) and len(norm_raw) == 2
            else (440, 180)
        )
        self._max_size = (
            (max(200, int(max_raw[0])), max(80, int(max_raw[1])))
            if isinstance(max_raw, (list, tuple)) and len(max_raw) == 2
            else (560, 480)
        )
        self._media_size = (
            _fit_media_size_16_9(media_raw[0], "full")
            if isinstance(media_raw, (list, tuple)) and len(media_raw) == 2
            else _fit_media_size_16_9(880, "full")
        )
        self._media_pip_size = (
            _fit_media_size_16_9(media_pip_raw[0], "pip")
            if isinstance(media_pip_raw, (list, tuple)) and len(media_pip_raw) == 2
            else _fit_media_size_16_9(480, "pip")
        )
        self._dot_state = "standby"
        self._dot_colors = None
        from ui.dot_overlay import DEFAULT_HUD_OPACITY, normalize_hud_opacity
        self._hud_opacity = normalize_hud_opacity(ui_cfg.get("hud_opacity", DEFAULT_HUD_OPACITY))
        self._dot_form = None
        self._dot_bitmap = None
        self._dot_visible = False
        self._dot_last_phys_rect = None
        self._vr_manager = None
        self._vr_hud_captions = []
        self._last_vr_capture_source = None

    @property
    def _mini_size(self) -> tuple[int, int]:
        return self._mini_wide_size if self._mini_fps_visible else self._mini_narrow_size

    def get_agent_name(self) -> dict:
        """Returns configured agent name for the HUD overlay."""
        if hasattr(self._bridge, "get_agent_name"):
            try:
                res = self._bridge.get_agent_name()
                if isinstance(res, dict) and isinstance(res.get("agent_name"), str):
                    return {"success": True, "agent_name": res["agent_name"]}
            except Exception:
                pass
        name = self._bridge.get_raw_config().get("api", {}).get("agent_name", "Soleneth")
        return {"success": True, "agent_name": name if isinstance(name, str) else "Soleneth"}

    def get_overlay_config(self) -> dict:
        """Returns initial overlay configuration including agent name, hud mode, custom colors, and engine state."""
        from ui.dot_overlay import DEFAULT_HUD_OPACITY, DEFAULT_HUD_STATUS_COLORS, normalize_hud_opacity, sanitize_hud_colors

        cfg = self._bridge.get_raw_config()
        ui_cfg = cfg.get("ui", {}) or {}
        agent_name = cfg.get("api", {}).get("agent_name", "Soleneth")
        hud_mode = ui_cfg.get("hud_mode", "normal")
        ui_theme = ui_cfg.get("theme", "system")
        hud_colors = sanitize_hud_colors(ui_cfg.get("hud_colors") or DEFAULT_HUD_STATUS_COLORS)
        theme_payload = getattr(self._bridge, "_last_theme_payload", None)
        if not isinstance(theme_payload, dict):
            from core.theme_config import resolve_active_theme_payload

            win_is_dark = True
            try:
                win_is_dark = bool(self._bridge.get_windows_theme().get("is_dark", True))
            except Exception:
                pass
            theme_payload = resolve_active_theme_payload(ui_cfg, windows_is_dark=win_is_dark)
        is_running = getattr(self._bridge._engine, "is_running", False) if self._bridge._engine else False
        return {
            "success": True,
            "agent_name": agent_name,
            "hud_mode": hud_mode,
            "theme": ui_theme,
            "theme_payload": theme_payload,
            "hud_colors": hud_colors,
            "dot_size": ui_cfg.get("dot_size", 22),
            "dot_position": ui_cfg.get("dot_position", "top_right"),
            "dot_monitor": ui_cfg.get("dot_monitor", "auto"),
            "hud_opacity": normalize_hud_opacity(ui_cfg.get("hud_opacity", DEFAULT_HUD_OPACITY)),
            "vr_dot_enabled": bool(ui_cfg.get("vr_dot_enabled", True)),
            "vr_dot_anchor": ui_cfg.get("vr_dot_anchor", "hmd"),
            "vr_dot_inset": ui_cfg.get("vr_dot_inset", 0.62),
            "vr_dot_x": ui_cfg.get("vr_dot_x", 0.25),
            "vr_dot_y": ui_cfg.get("vr_dot_y", 0.18),
            "vr_dot_depth": ui_cfg.get("vr_dot_depth", 1.20),
            "vr_dot_scale": ui_cfg.get("vr_dot_scale", 1.00),
            "vr_hud_enabled": bool(ui_cfg.get("vr_hud_enabled", True)),
            "vr_hud_anchor": ui_cfg.get("vr_hud_anchor", "cockpit"),
            "vr_hud_depth": ui_cfg.get("vr_hud_depth", 1.35),
            "vr_hud_scale": ui_cfg.get("vr_hud_scale", 1.00),
            "vr_hud_offset_x": ui_cfg.get("vr_hud_offset_x", 0.0),
            "vr_hud_offset_y": ui_cfg.get("vr_hud_offset_y", -0.12),
            "vr_hud_curvature": ui_cfg.get("vr_hud_curvature", 0.12),
            "vr_hud_yaw": ui_cfg.get("vr_hud_yaw", 0.0),
            "vr_hud_pitch": ui_cfg.get("vr_hud_pitch", 0.0),
            "vr_hud_roll": ui_cfg.get("vr_hud_roll", 0.0),
            "vr_wrist_auto_hide": bool(ui_cfg.get("vr_wrist_auto_hide", True)),
            "vr_wrist_smoothing": ui_cfg.get("vr_wrist_smoothing", 0.60),
            "vr_hmd_smoothing": ui_cfg.get("vr_hmd_smoothing", 0.60),
            "vr_runtime": ui_cfg.get("vr_runtime", "auto"),
            "is_running": is_running,
            "state": "listening" if is_running else "standby",
        }

    def _save_bridge_overlay_pos(self, x: int, y: int, mode: Optional[str] = None) -> dict:
        """Helper to call bridge.save_overlay_position with explicit mode (fallback for legacy mocks)."""
        try:
            return self._bridge.save_overlay_position(int(x), int(y), mode=mode)
        except TypeError:
            return self._bridge.save_overlay_position(int(x), int(y))

    def _get_in_app_media_service(self):
        eng = getattr(self._bridge, "_engine", None) or getattr(self._bridge, "engine", None)
        return getattr(eng, "in_app_media_service", None) if eng is not None else None

    def _get_media_target_size(self) -> tuple[int, int]:
        svc = self._get_in_app_media_service()
        sub = svc.get_media_submode() if svc is not None else "pip"
        return self._media_pip_size if sub == "pip" else self._media_size

    def _sync_embedded_media_webview(self, visible: bool, submode: Optional[str] = None) -> None:
        svc = self._get_in_app_media_service()
        if svc is not None:
            try:
                svc.sync_child_webview_layout(visible=visible, submode=submode)
            except Exception:
                pass

    def _get_saved_mode_position(self, mode: str) -> tuple[Optional[int], Optional[int]]:
        """Reads the saved physical (x, y) position for a specific card mode ('mini', 'normal', 'max', 'media')."""
        norm_mode = str(mode or "normal").strip().lower()
        if norm_mode not in ("mini", "normal", "max", "media"):
            return (None, None)
        if hasattr(self._bridge, "get_overlay_position"):
            try:
                return self._bridge.get_overlay_position(norm_mode)
            except Exception:
                pass
        try:
            ui_cfg = (self._bridge.get_raw_config().get("ui", {}) if hasattr(self._bridge, "get_raw_config") else {}) or {}
            positions = ui_cfg.get("hud_positions")
            if isinstance(positions, dict):
                pos = positions.get(norm_mode)
                if isinstance(pos, (list, tuple)) and len(pos) == 2:
                    return (int(round(float(pos[0]))), int(round(float(pos[1]))))
        except Exception:
            pass
        return (None, None)

    def save_hud_position(self, x: Optional[int] = None, y: Optional[int] = None, mode: Optional[str] = None) -> dict:
        """Saves current HUD overlay window position (physical screen coordinates) for the active mode."""
        try:
            target_mode = str(
                mode or getattr(self, "_last_applied_mode", None) or self.get_hud_mode().get("mode", "normal")
            ).strip().lower()
            if target_mode not in ("mini", "normal", "max", "media"):
                return {"success": True, "mode": target_mode}
            if x is None or y is None:
                rect = _get_overlay_physical_rect(self._window)
                if rect:
                    x, y = rect[0], rect[1]
                elif self._window:
                    x = getattr(self._window, "x", None)
                    y = getattr(self._window, "y", None)
            if x is not None and y is not None:
                return self._save_bridge_overlay_pos(int(x), int(y), mode=target_mode)
        except Exception as e:
            return {"success": False, "error": str(e)}
        return {"success": False, "error": "Invalid coordinates"}

    def clamp_and_save_hud_position(self, mode: Optional[str] = None, margin: int = 8) -> dict:
        """Clamps the overlay back onto the nearest monitor work area if dragged/resized off-screen, then saves."""
        try:
            target_mode = str(
                mode or getattr(self, "_last_applied_mode", None) or self.get_hud_mode().get("mode", "normal")
            ).strip().lower()
            if not self._window:
                return {"success": False, "error": "Window not initialized"}
            rect = _get_overlay_physical_rect(self._window)
            if rect:
                x, y, w, h = rect
            else:
                scale = _get_dpi_scale_for_window(self._window)
                x = int(getattr(self._window, "x", 0) or 0)
                y = int(getattr(self._window, "y", 0) or 0)
                w = int(round((getattr(self._window, "width", None) or 480) * scale))
                h = int(round((getattr(self._window, "height", None) or 270) * scale))
            cx, cy = clamp_window_position(x, y, width=w, height=h, margin=int(margin))
            clamped = (cx != x or cy != y)
            if clamped:
                move_overlay_physical(self._window, cx, cy)
                self._suppress_move_save_until = time.monotonic() + 0.6
            self._save_bridge_overlay_pos(cx, cy, mode=target_mode)
            return {"success": True, "x": cx, "y": cy, "clamped": clamped}
        except Exception as e:
            return {"success": False, "error": str(e)}

    def _get_ui_dispatcher_form(self):
        """Returns a live WinForms Form on the pywebview UI thread for safe BeginInvoke calls."""
        for candidate in (getattr(self._bridge, "_window", None), self._window):
            native = getattr(candidate, "native", None) if candidate is not None else None
            if native is not None:
                try:
                    if not getattr(native, "IsDisposed", False) and not getattr(native, "Disposing", False):
                        if getattr(native, "IsHandleCreated", True):
                            return native
                except Exception:
                    continue
        return None

    def _run_on_ui_thread(self, fn) -> None:
        """Schedules fn() asynchronously on the pywebview WinForms UI thread without blocking."""
        if sys.platform != "win32":
            return
        host = self._get_ui_dispatcher_form()
        if host is None:
            return

        def _safe():
            try:
                fn()
            except Exception as err:
                logger.warning("HUD DOT UI error: %s", err)

        try:
            if getattr(host, "InvokeRequired", False) and hasattr(host, "BeginInvoke"):
                from System import Action
                host.BeginInvoke(Action(_safe))
            else:
                _safe()
        except Exception as err:
            logger.warning("HUD DOT dispatch error: %s", err)

    @staticmethod
    def _build_dot_bitmap(phys_d: int, hex_color: str, sd_mod=None, sd2d_mod=None):
        """
        Pre-renders a crisp, anti-aliased circular LED Bitmap on a TransparencyKey (#010203)
        canvas. Because WinForms paints BackgroundImage natively in .NET/GDI+, zero Python
        Paint callbacks ever run on the WinForms UI thread (preventing GIL deadlocks).
        """
        if sd_mod is None:
            import System.Drawing as sd_mod
        if sd2d_mod is None:
            import System.Drawing.Drawing2D as sd2d_mod

        Bitmap = sd_mod.Bitmap
        Color = sd_mod.Color
        Graphics = sd_mod.Graphics
        Pen = sd_mod.Pen
        SolidBrush = sd_mod.SolidBrush
        PixelOffsetMode = sd2d_mod.PixelOffsetMode
        SmoothingMode = sd2d_mod.SmoothingMode

        size = max(12, int(phys_d))
        bmp = Bitmap(size, size)
        gfx = Graphics.FromImage(bmp)
        brush = None
        highlight_brush = None
        rim_pen = None
        try:
            r = int(hex_color[1:3], 16)
            g = int(hex_color[3:5], 16)
            b = int(hex_color[5:7], 16)
            gfx.Clear(Color.FromArgb(1, 2, 3))
            gfx.SmoothingMode = SmoothingMode.AntiAlias
            gfx.PixelOffsetMode = PixelOffsetMode.HighQuality

            diameter = float(size) - 2.0
            if diameter < 4.0:
                diameter = float(size)
            ox = (float(size) - diameter) / 2.0
            oy = (float(size) - diameter) / 2.0

            brush = SolidBrush(Color.FromArgb(255, r, g, b))
            gfx.FillEllipse(brush, ox, oy, diameter, diameter)

            # Subtle top-left specular glass highlight
            hl_d = max(3.0, diameter * 0.36)
            hl_x = ox + diameter * 0.18
            hl_y = oy + diameter * 0.14
            highlight_brush = SolidBrush(Color.FromArgb(105, 255, 255, 255))
            gfx.FillEllipse(highlight_brush, hl_x, hl_y, hl_d, hl_d * 0.78)

            # Crisp 1px dark rim keeps the circle distinct on bright & dark games
            rim_pen = Pen(Color.FromArgb(220, 14, 18, 26), 1.25)
            gfx.DrawEllipse(rim_pen, ox, oy, diameter, diameter)
        finally:
            for obj in (rim_pen, highlight_brush, brush, gfx):
                if obj is not None:
                    try:
                        obj.Dispose()
                    except Exception:
                        pass
        return bmp

    def _update_dot_form_on_ui(self, px: int, py: int, phys_d: int, show: bool) -> None:
        """Creates/updates the tiny circular WinForms Dot Form on the UI thread (zero Python Paint hooks or UI-thread imports)."""
        if sys.platform != "win32":
            return
        from ui.dot_overlay import normalize_hud_opacity, resolve_status_color

        ui_cfg = self._bridge.get_raw_config().get("ui", {}) or {}
        colors = self._dot_colors if isinstance(self._dot_colors, dict) else ui_cfg.get("hud_colors")
        hex_color = resolve_status_color(self._dot_state, colors)
        dot_opacity = float(normalize_hud_opacity(self._hud_opacity))

        # Resolve ALL Python / .NET imports on the caller thread BEFORE BeginInvoke
        # so the WinForms STA UI thread never contends for Python's import lock during startup.
        try:
            import ctypes
            import win32con
            import System.Windows.Forms as WF
            import System.Drawing as SD
            import System.Drawing.Drawing2D as SD2D
            u32 = _get_user32()
        except Exception as err:
            logger.warning("HUD DOT import error: %s", err)
            return

        Color = SD.Color
        Point = SD.Point
        Size = SD.Size
        dim = max(12, int(phys_d))
        bmp = self._build_dot_bitmap(dim, hex_color, sd_mod=SD, sd2d_mod=SD2D)

        def _apply():
            form = self._dot_form
            if form is None or getattr(form, "IsDisposed", False):
                form = WF.Form()
                form.Text = "Soleneth Dot"
                form.FormBorderStyle = getattr(WF.FormBorderStyle, "None")
                form.ShowInTaskbar = False
                form.TopMost = True
                form.StartPosition = WF.FormStartPosition.Manual
                form.MinimumSize = Size(1, 1)
                form.BackgroundImageLayout = getattr(WF.ImageLayout, "None")
                key_color = Color.FromArgb(1, 2, 3)
                form.BackColor = key_color
                form.TransparencyKey = key_color
                self._dot_form = form

            old_bmp = self._dot_bitmap
            form.BackgroundImage = bmp
            self._dot_bitmap = bmp
            if old_bmp is not None:
                try:
                    old_bmp.Dispose()
                except Exception:
                    pass

            form.Location = Point(int(px), int(py))
            form.Size = Size(dim, dim)
            try:
                form.Opacity = dot_opacity
            except Exception:
                pass
            hwnd = int(form.Handle.ToInt64())

            # Disable Windows 11 DWM rounded border / shadow behind the circular TransparencyKey dot
            try:
                ctypes.windll.dwmapi.DwmSetWindowAttribute(
                    ctypes.c_void_p(hwnd), 2, ctypes.byref(ctypes.c_int(1)), ctypes.sizeof(ctypes.c_int)
                )  # DWMWA_NCRENDERING_POLICY = DWMNCRP_DISABLED
                ctypes.windll.dwmapi.DwmSetWindowAttribute(
                    ctypes.c_void_p(hwnd), 33, ctypes.byref(ctypes.c_int(1)), ctypes.sizeof(ctypes.c_int)
                )  # DWMWA_WINDOW_CORNER_PREFERENCE = DWMWCP_DONOTROUND
            except Exception:
                pass

            # Keep WS_EX_LAYERED (from TransparencyKey) + add TOOLWINDOW | NOACTIVATE | TRANSPARENT
            ex_style = _get_win_exstyle(u32, hwnd, win32con.GWL_EXSTYLE)
            new_style = (
                (ex_style | win32con.WS_EX_TOOLWINDOW | win32con.WS_EX_NOACTIVATE | win32con.WS_EX_TRANSPARENT)
                & ~win32con.WS_EX_APPWINDOW
            )
            if new_style != ex_style:
                _set_win_exstyle(u32, hwnd, win32con.GWL_EXSTYLE, new_style)

            flags = win32con.SWP_NOACTIVATE | (win32con.SWP_SHOWWINDOW if show else win32con.SWP_HIDEWINDOW)
            u32.SetWindowPos(
                hwnd,
                win32con.HWND_TOPMOST,
                int(px),
                int(py),
                dim,
                dim,
                flags,
            )
            if show:
                u32.ShowWindow(hwnd, win32con.SW_SHOWNOACTIVATE)
                form.Invalidate()
            else:
                u32.ShowWindow(hwnd, win32con.SW_HIDE)
            self._dot_visible = bool(show)

        self._dot_last_phys_rect = (int(px), int(py), dim)
        self._run_on_ui_thread(_apply)

    def append_vr_caption(self, speaker: str, text: str) -> None:
        """Records recent speech/response lines for the native PIL VR HUD fallback renderer."""
        clean = str(text or "").strip()
        if not clean:
            return
        sp = str(speaker or "").strip()
        if sp.startswith("[") and sp.endswith("]"):
            line = clean if clean.startswith(sp) else f"{sp} {clean}"
        else:
            prefix = f"{sp}: " if sp else ""
            line = f"{prefix}{clean}"
        if not self._vr_hud_captions or self._vr_hud_captions[-1] != line:
            self._vr_hud_captions.append(line)
            if len(self._vr_hud_captions) > 12:
                self._vr_hud_captions = self._vr_hud_captions[-12:]

    def _capture_vr_hud_frame(self):
        """
        Captures the live WebView2 HUD overlay window; automatically falls back to
        Soleneth's native Pillow HUD renderer if the desktop window is hidden, occluded
        behind an Exclusive Fullscreen game, or returns an all-black PrintWindow buffer.
        """
        from ui.vr_overlay_manager import (
            capture_hwnd_rgba,
            get_last_capture_status,
            render_vr_hud_fallback_rgba,
        )

        frame = capture_hwnd_rgba(_get_overlay_hwnd(self._window))
        if frame is not None:
            if getattr(self, "_last_vr_capture_source", None) != "live":
                self._last_vr_capture_source = "live"
                logger.info("VR HUD capture switched to live WebView2 PrintWindow (%dx%d).", frame[1], frame[2])
            return frame

        reason = get_last_capture_status()
        fallback_tag = f"fallback:{reason}"
        if getattr(self, "_last_vr_capture_source", None) != fallback_tag:
            self._last_vr_capture_source = fallback_tag
            logger.warning("VR HUD capture using native Pillow fallback (reason=%s).", reason)

        cfg = self._bridge.get_raw_config() or {}
        ui_cfg = cfg.get("ui", {}) or {}
        agent_name = cfg.get("api", {}).get("agent_name", "Soleneth")
        mode = getattr(self, "_last_applied_mode", None) or ui_cfg.get("hud_mode", "normal")
        if mode not in ("mini", "normal", "max", "media"):
            mode = "normal"
        colors = self._dot_colors if isinstance(self._dot_colors, dict) else ui_cfg.get("hud_colors")
        return render_vr_hud_fallback_rgba(
            mode=mode,
            agent_name=agent_name,
            state=self._dot_state,
            colors=colors,
            caption_lines=list(self._vr_hud_captions),
        )

    def log_overlay_error(self, source: str, message: str, detail: str = "") -> dict:
        """Receives unhandled JS errors from overlay.html and writes them to soleneth_debug.log."""
        clean_src = str(source or "overlay")[:200]
        clean_msg = str(message or "")[:1000]
        clean_det = str(detail or "").strip()[:2000]
        if clean_det:
            logger.error("[OVERLAY JS] [%s] %s | %s", clean_src, clean_msg, clean_det)
        else:
            logger.error("[OVERLAY JS] [%s] %s", clean_src, clean_msg)
        return {"success": True}

    def _persist_vr_manager_state(self, payload: dict) -> None:
        """Persists VROverlayManager per-headset/per-game profiles, presets, and active snapshot to config."""
        if not isinstance(payload, dict) or not getattr(self, "_bridge", None):
            return
        try:
            from core.config_manager import save_config_atomic
            lock = getattr(self._bridge, "_config_lock", None)
            cfg = getattr(self._bridge, "_config", None)
            cfg_path = getattr(self._bridge, "_config_path", None)
            if not isinstance(cfg, dict):
                return

            def _apply():
                ui_cfg = cfg.setdefault("ui", {})
                if isinstance(payload.get("vr_profiles"), dict):
                    ui_cfg["vr_profiles"] = payload["vr_profiles"]
                if isinstance(payload.get("vr_presets"), dict):
                    ui_cfg["vr_presets"] = payload["vr_presets"]
                snap = payload.get("snapshot")
                if isinstance(snap, dict):
                    for sk, uk in (
                        ("vr_enabled", "vr_hud_enabled"),
                        ("vr_anchor", "vr_hud_anchor"),
                        ("vr_x", "vr_hud_offset_x"),
                        ("vr_y", "vr_hud_offset_y"),
                        ("vr_depth", "vr_hud_depth"),
                        ("vr_scale", "vr_hud_scale"),
                        ("vr_opacity", "vr_opacity"),
                        ("vr_curvature", "vr_hud_curvature"),
                        ("vr_yaw", "vr_hud_yaw"),
                        ("vr_pitch", "vr_hud_pitch"),
                        ("vr_roll", "vr_hud_roll"),
                        ("vr_wrist_auto_hide", "vr_wrist_auto_hide"),
                        ("vr_wrist_smoothing", "vr_wrist_smoothing"),
                        ("vr_hmd_smoothing", "vr_hmd_smoothing"),
                    ):
                        if sk in snap:
                            ui_cfg[uk] = snap[sk]
                    ui_cfg["vr_dot_enabled"] = bool(snap.get("vr_enabled", True))
                    ui_cfg["vr_dot_anchor"] = snap.get("vr_anchor", ui_cfg.get("vr_dot_anchor", "cockpit"))
                    ui_cfg["vr_dot_x"] = snap.get("vr_x", ui_cfg.get("vr_dot_x", 0.0))
                    ui_cfg["vr_dot_y"] = snap.get("vr_y", ui_cfg.get("vr_dot_y", -0.12))
                    ui_cfg["vr_dot_depth"] = snap.get("vr_depth", ui_cfg.get("vr_dot_depth", 1.25))
                    ui_cfg["vr_dot_scale"] = snap.get("vr_scale", ui_cfg.get("vr_dot_scale", 1.0))
                if cfg_path:
                    save_config_atomic(cfg, cfg_path)

            if lock is not None:
                with lock:
                    _apply()
            else:
                _apply()
        except Exception:
            pass

    def _get_vr_manager(self):
        """Lazily creates the unified VR Overlay Manager (Dot + Mini/Normal/Max HUD)."""
        if self._vr_manager is None:
            from ui.vr_overlay_manager import VROverlayManager
            ui_cfg = self._bridge.get_raw_config().get("ui", {}) or {}
            mgr = VROverlayManager(
                hud_capture_fn=self._capture_vr_hud_frame,
                vr_runtime=ui_cfg.get("vr_runtime", "auto"),
                vr_profiles=ui_cfg.get("vr_profiles"),
                vr_presets=ui_cfg.get("vr_presets"),
                on_persist=self._persist_vr_manager_state,
            )
            mgr.configure_dot(
                enabled=bool(ui_cfg.get("vr_dot_enabled", True)),
                size=ui_cfg.get("dot_size", 22),
                position=ui_cfg.get("dot_position", "top_right"),
                anchor=ui_cfg.get("vr_dot_anchor", "hmd"),
                inset=ui_cfg.get("vr_dot_inset", 0.62),
                offset_x=ui_cfg.get("vr_dot_x", 0.25),
                offset_y=ui_cfg.get("vr_dot_y", 0.18),
                depth_m=ui_cfg.get("vr_dot_depth", 1.20),
                scale=ui_cfg.get("vr_dot_scale", 1.00),
                opacity=ui_cfg.get("vr_opacity", 0.95),
                colors=ui_cfg.get("hud_colors"),
            )
            mgr.configure_hud(
                enabled=bool(ui_cfg.get("vr_hud_enabled", True)),
                mode=ui_cfg.get("hud_mode", "normal"),
                anchor=ui_cfg.get("vr_hud_anchor", "cockpit"),
                depth_m=ui_cfg.get("vr_hud_depth", 1.25),
                scale=ui_cfg.get("vr_hud_scale", 1.00),
                offset_x=ui_cfg.get("vr_hud_offset_x", 0.0),
                offset_y=ui_cfg.get("vr_hud_offset_y", -0.12),
                curvature=ui_cfg.get("vr_hud_curvature", 0.12),
                yaw_deg=ui_cfg.get("vr_hud_yaw", 0.0),
                pitch_deg=ui_cfg.get("vr_hud_pitch", 0.0),
                roll_deg=ui_cfg.get("vr_hud_roll", 0.0),
                opacity=ui_cfg.get("vr_opacity", 0.95),
                wrist_auto_hide=bool(ui_cfg.get("vr_wrist_auto_hide", True)),
                wrist_smoothing=ui_cfg.get("vr_wrist_smoothing", 0.60),
                hmd_smoothing=ui_cfg.get("vr_hmd_smoothing", 0.60),
            )
            mgr.set_dot_state(self._dot_state)
            self._vr_manager = mgr
        return self._vr_manager

    def is_vr_active(self) -> bool:
        """Returns True if a VR runtime/overlay session is currently active."""
        if self._vr_manager is None:
            return False
        try:
            st = self._vr_manager.get_status()
            return bool(st.get("connected") or st.get("hmd_present") or st.get("hud_visible") or st.get("visible"))
        except Exception:
            return False

    def nudge_vr_hud(self, **deltas) -> dict:
        mgr = self._get_vr_manager()
        return mgr.nudge_vr_hud(**deltas)

    def set_vr_context(self, game_id: Optional[str] = None, headset_name: Optional[str] = None) -> dict:
        mgr = self._get_vr_manager()
        return mgr.set_active_context(headset_name=headset_name, game_id=game_id)

    def get_vr_presets(self, game_id: Optional[str] = None, seed_presets: Optional[dict] = None) -> dict:
        mgr = self._get_vr_manager()
        st = mgr.get_status()
        return {
            "success": True,
            "presets": mgr.list_presets(game_id=game_id, seed_presets=seed_presets),
            "active_preset": st.get("active_preset", ""),
            "headset_key": st.get("headset_key", "default_hmd"),
            "headset_name": st.get("headset_name", "Default HMD"),
            "game_id": game_id or st.get("game_id", "default"),
        }

    def apply_vr_preset(self, preset_name: str, game_id: Optional[str] = None, seed_presets: Optional[dict] = None) -> dict:
        mgr = self._get_vr_manager()
        return mgr.apply_preset(preset_name, game_id=game_id, seed_presets=seed_presets)

    def save_vr_preset(self, preset_name: str, game_id: Optional[str] = None, seed_presets: Optional[dict] = None) -> dict:
        mgr = self._get_vr_manager()
        return mgr.save_preset(preset_name, game_id=game_id, seed_presets=seed_presets)

    def delete_vr_preset(self, preset_name: str, game_id: Optional[str] = None, seed_presets: Optional[dict] = None) -> dict:
        mgr = self._get_vr_manager()
        return mgr.delete_preset(preset_name, game_id=game_id, seed_presets=seed_presets)

    def get_game_vr_profile(self, game_id: str) -> dict:
        mgr = self._get_vr_manager()
        st = mgr.get_status()
        return {
            "headset_key": st.get("headset_key", "default_hmd"),
            "headset_name": st.get("headset_name", "Default HMD"),
            "settings": mgr.get_profile_snapshot(game_id=game_id),
        }

    def save_game_vr_profile(self, game_id: str, settings: dict) -> dict:
        mgr = self._get_vr_manager()
        return mgr.save_profile_for_context(game_id=game_id, settings=settings)

    def reset_game_vr_profile(self, game_id: str) -> dict:
        mgr = self._get_vr_manager()
        return mgr.reset_profile_for_context(game_id=game_id)

    def get_vr_status(self) -> dict:
        """Returns VR backend availability, HMD presence, and Dot/HUD overlay states."""
        mgr = self._get_vr_manager()
        return {"success": True, **mgr.get_status()}

    def get_vr_dot_status(self) -> dict:
        """Backwards-compatible alias for get_vr_status()."""
        return self.get_vr_status()

    def recenter_vr_hud(self) -> dict:
        """Recenters the cockpit-anchored VR HUD & Dot to the user's current HMD gaze."""
        mgr = self._get_vr_manager()
        return mgr.recenter_hud()

    def reset_vr_settings(self) -> dict:
        """Resets all VR overlay settings (Dot + Mini/Normal/Max) to safe defaults and recenters."""
        mgr = self._get_vr_manager()
        return mgr.reset_defaults()

    def apply_vr_hud_layout(
        self,
        mode: Optional[str] = None,
        vr_hud_enabled: Optional[bool] = None,
        vr_hud_anchor: Optional[str] = None,
        vr_hud_depth: Optional[float] = None,
        vr_hud_scale: Optional[float] = None,
        vr_hud_offset_x: Optional[float] = None,
        vr_hud_offset_y: Optional[float] = None,
        vr_hud_curvature: Optional[float] = None,
        vr_hud_yaw: Optional[float] = None,
        vr_hud_pitch: Optional[float] = None,
        vr_hud_roll: Optional[float] = None,
        vr_opacity: Optional[float] = None,
        vr_wrist_auto_hide: Optional[bool] = None,
        vr_wrist_smoothing: Optional[float] = None,
        vr_hmd_smoothing: Optional[float] = None,
        vr_runtime: Optional[str] = None,
        show: bool = True,
    ) -> dict:
        """Syncs VR HUD panel settings and shows/hides the 3D HUD quad in VR."""
        ui_cfg = self._bridge.get_raw_config().get("ui", {}) or {}
        eff_mode = str(mode or getattr(self, "_last_applied_mode", None) or ui_cfg.get("hud_mode", "normal")).lower()
        enabled = bool(vr_hud_enabled if vr_hud_enabled is not None else ui_cfg.get("vr_hud_enabled", True))
        try:
            mgr = self._get_vr_manager()
            mgr.configure_hud(
                enabled=enabled,
                mode=eff_mode if eff_mode in ("mini", "normal", "max", "media") else None,
                anchor=vr_hud_anchor if vr_hud_anchor is not None else ui_cfg.get("vr_hud_anchor", "cockpit"),
                depth_m=vr_hud_depth if vr_hud_depth is not None else ui_cfg.get("vr_hud_depth", 1.25),
                scale=vr_hud_scale if vr_hud_scale is not None else ui_cfg.get("vr_hud_scale", 1.00),
                offset_x=vr_hud_offset_x if vr_hud_offset_x is not None else ui_cfg.get("vr_hud_offset_x", 0.0),
                offset_y=vr_hud_offset_y if vr_hud_offset_y is not None else ui_cfg.get("vr_hud_offset_y", -0.12),
                curvature=vr_hud_curvature if vr_hud_curvature is not None else ui_cfg.get("vr_hud_curvature", 0.12),
                yaw_deg=vr_hud_yaw if vr_hud_yaw is not None else ui_cfg.get("vr_hud_yaw", 0.0),
                pitch_deg=vr_hud_pitch if vr_hud_pitch is not None else ui_cfg.get("vr_hud_pitch", 0.0),
                roll_deg=vr_hud_roll if vr_hud_roll is not None else ui_cfg.get("vr_hud_roll", 0.0),
                opacity=vr_opacity if vr_opacity is not None else ui_cfg.get("vr_opacity", 0.95),
                wrist_auto_hide=bool(vr_wrist_auto_hide if vr_wrist_auto_hide is not None else ui_cfg.get("vr_wrist_auto_hide", True)),
                wrist_smoothing=vr_wrist_smoothing if vr_wrist_smoothing is not None else ui_cfg.get("vr_wrist_smoothing", 0.60),
                hmd_smoothing=vr_hmd_smoothing if vr_hmd_smoothing is not None else ui_cfg.get("vr_hmd_smoothing", 0.60),
                vr_runtime=vr_runtime if vr_runtime is not None else ui_cfg.get("vr_runtime", "auto"),
            )
            if show and enabled and eff_mode in ("mini", "normal", "max", "media"):
                mgr.show_hud(mode=eff_mode)
            else:
                mgr.hide_hud()
        except Exception:
            pass
        return {"success": True, "mode": eff_mode, "enabled": enabled}

    def hide_vr_hud(self) -> None:
        """Hides the 3D VR HUD overlay without affecting the desktop window."""
        if self._vr_manager is not None:
            try:
                self._vr_manager.hide_hud()
            except Exception:
                pass

    def hide_dot(self) -> None:
        """Hides the circular Dot Form (and VR Dot overlay if active) without affecting the WebView2 overlay window."""
        self._dot_visible = False
        if self._vr_manager is not None:
            try:
                self._vr_manager.hide_dot()
            except Exception:
                pass
        if sys.platform != "win32":
            return
        try:
            import win32con
            u32 = _get_user32()
        except Exception:
            return

        def _hide():
            form = self._dot_form
            if form is not None and not getattr(form, "IsDisposed", False):
                if getattr(form, "IsHandleCreated", False):
                    u32.ShowWindow(int(form.Handle.ToInt64()), win32con.SW_HIDE)

        self._run_on_ui_thread(_hide)

    def destroy_dot(self) -> None:
        """Disposes the circular Dot Form, its Bitmap, and the VR Overlay Manager cleanly during shutdown."""
        self._dot_visible = False
        if self._vr_manager is not None:
            try:
                self._vr_manager.destroy()
            except Exception:
                pass
            self._vr_manager = None

        def _dispose():
            form = self._dot_form
            self._dot_form = None
            bmp = self._dot_bitmap
            self._dot_bitmap = None
            if form is not None:
                try:
                    if not getattr(form, "IsDisposed", False):
                        form.BackgroundImage = None
                        form.Close()
                        form.Dispose()
                except Exception:
                    pass
            if bmp is not None:
                try:
                    bmp.Dispose()
                except Exception:
                    pass

        self._run_on_ui_thread(_dispose)

    def apply_hud_opacity(self, hud_opacity: Optional[float] = None) -> dict:
        """Applies desktop HUD opacity (0.20..1.00) to the overlay window and Dot Form."""
        from ui.dot_overlay import normalize_hud_opacity

        if hud_opacity is None:
            raw_cfg = self._bridge.get_raw_config() if (self._bridge and hasattr(self._bridge, "get_raw_config")) else {}
            ui_cfg = (raw_cfg or {}).get("ui", {}) or {}
            norm = normalize_hud_opacity(ui_cfg.get("hud_opacity", self._hud_opacity))
        else:
            norm = normalize_hud_opacity(hud_opacity)
        self._hud_opacity = norm
        apply_hud_window_opacity(self._window, norm)
        if sys.platform == "win32" and self._dot_form is not None:
            def _set_dot_opacity():
                form = self._dot_form
                if form is not None and not getattr(form, "IsDisposed", False):
                    form.Opacity = float(norm)

            self._run_on_ui_thread(_set_dot_opacity)
        return {"success": True, "hud_opacity": norm}

    def set_dot_status(self, state: Optional[str] = None, colors: Optional[dict] = None) -> None:
        """Updates active status state and/or custom color palette for the circular Dot Form and VR Dot."""
        if state is not None:
            self._dot_state = str(state or "standby").lower().strip()
        if isinstance(colors, dict):
            from ui.dot_overlay import sanitize_hud_colors
            self._dot_colors = sanitize_hud_colors(colors)
        if self._vr_manager is not None:
            try:
                if state is not None:
                    self._vr_manager.set_dot_state(self._dot_state)
                if self._dot_colors is not None:
                    self._vr_manager.configure_dot(colors=self._dot_colors)
            except Exception:
                pass
        if not self._dot_visible or getattr(self, "_last_applied_mode", None) != "dot":
            return
        if self._dot_last_phys_rect is not None:
            px, py, phys_d = self._dot_last_phys_rect
            self._update_dot_form_on_ui(px, py, phys_d, show=True)

    def apply_dot_layout(
        self,
        dot_size: Optional[int] = None,
        dot_position: Optional[str] = None,
        dot_monitor: Optional[str] = None,
        active_game_process: Optional[str] = None,
        vr_dot_enabled: Optional[bool] = None,
        vr_dot_anchor: Optional[str] = None,
        vr_dot_inset: Optional[float] = None,
        vr_dot_x: Optional[float] = None,
        vr_dot_y: Optional[float] = None,
        vr_dot_depth: Optional[float] = None,
        vr_dot_scale: Optional[float] = None,
    ) -> dict:
        """Positions, sizes, and displays the circular WinForms Dot indicator and mirrors it to OpenVR when active."""
        from ui.dot_overlay import (
            normalize_dot_position,
            normalize_dot_size,
            resolve_dot_position,
        )
        from ui.vr_dot_overlay import (
            normalize_vr_dot_anchor,
            normalize_vr_dot_depth,
            normalize_vr_dot_inset,
            normalize_vr_dot_scale,
            normalize_vr_dot_x,
            normalize_vr_dot_y,
        )

        ui_cfg = self._bridge.get_raw_config().get("ui", {}) or {}
        d_size = normalize_dot_size(dot_size if dot_size is not None else ui_cfg.get("dot_size", 22))
        d_pos = normalize_dot_position(dot_position if dot_position is not None else ui_cfg.get("dot_position", "top_right"))
        d_mon = str(dot_monitor if dot_monitor is not None else ui_cfg.get("dot_monitor", "auto"))

        v_enabled = bool(vr_dot_enabled if vr_dot_enabled is not None else ui_cfg.get("vr_dot_enabled", True))
        v_anchor = normalize_vr_dot_anchor(vr_dot_anchor if vr_dot_anchor is not None else ui_cfg.get("vr_dot_anchor", "hmd"))
        v_inset = normalize_vr_dot_inset(vr_dot_inset if vr_dot_inset is not None else ui_cfg.get("vr_dot_inset", 0.62))
        v_x = normalize_vr_dot_x(vr_dot_x if vr_dot_x is not None else ui_cfg.get("vr_dot_x", 0.25))
        v_y = normalize_vr_dot_y(vr_dot_y if vr_dot_y is not None else ui_cfg.get("vr_dot_y", 0.18))
        v_depth = normalize_vr_dot_depth(vr_dot_depth if vr_dot_depth is not None else ui_cfg.get("vr_dot_depth", 1.20))
        v_scale = normalize_vr_dot_scale(vr_dot_scale if vr_dot_scale is not None else ui_cfg.get("vr_dot_scale", 1.00))

        try:
            mgr = self._get_vr_manager()
            mgr.configure_dot(
                enabled=v_enabled,
                size=d_size,
                position=d_pos,
                anchor=v_anchor,
                inset=v_inset,
                offset_x=v_x,
                offset_y=v_y,
                depth_m=v_depth,
                scale=v_scale,
                colors=self._dot_colors if isinstance(self._dot_colors, dict) else ui_cfg.get("hud_colors"),
            )
            mgr.set_dot_state(self._dot_state)
            mgr.hide_hud()
            if v_enabled:
                mgr.show_dot()
            else:
                mgr.hide_dot()
        except Exception:
            pass

        game_rect = None
        if d_mon.lower() == "auto" and active_game_process and sys.platform == "win32":
            try:
                import win32gui
                from tools.os_controls import find_window_hwnd
                ghwnd = find_window_hwnd(active_game_process)
                if ghwnd and win32gui.IsWindow(ghwnd):
                    l, t, r, b = win32gui.GetWindowRect(ghwnd)
                    if r > l and b > t:
                        game_rect = (int(l), int(t), int(r), int(b))
            except Exception:
                game_rect = None

        scale = _get_dpi_scale_for_window(self._window)
        phys_d = max(12, int(round(d_size * scale)))
        monitors = get_monitor_work_areas()
        px, py = resolve_dot_position(
            d_pos,
            d_mon,
            phys_d,
            monitors=monitors,
            active_window_rect=game_rect,
        )
        self._update_dot_form_on_ui(px, py, phys_d, show=True)
        return {"success": True, "mode": "dot", "size": d_size, "x": px, "y": py}

    def prepare_overlay_bounds_before_show(self, mode: str) -> None:
        """
        Pre-sizes and pre-positions the hidden overlay HWND (and switches DOM CSS class)
        before overlay_win.show() so transitioning Dot -> Mini (or unhiding) never flashes
        1 frame of the previous mode's outline.
        """
        norm_mode = str(mode or "normal").strip().lower()
        if norm_mode not in ("mini", "normal", "max", "media") or not self._window:
            return
        with self._mode_lock:
            self._suppress_move_save_until = time.monotonic() + 0.75
            w, h = self._mini_wide_size if self._mini_fps_visible else self._mini_narrow_size
            if norm_mode == "normal":
                w, h = self._normal_size[0], self._normal_size[1]
            elif norm_mode == "max":
                w, h = self._max_size[0], self._max_size[1]
            elif norm_mode == "media":
                w, h = self._get_media_target_size()

            scale = _get_dpi_scale_for_window(self._window)
            phys_w = int(round(w * scale))
            phys_h = int(round(h * scale))
            saved_x, saved_y = self._get_saved_mode_position(norm_mode)
            cx, cy = clamp_window_position(saved_x, saved_y, width=phys_w, height=phys_h)

            set_overlay_bounds_physical(self._window, cx, cy, phys_w, phys_h)
            apply_hud_window_shape(self._window, norm_mode)
            apply_hud_window_opacity(self._window, self._hud_opacity)
            events = getattr(self._window, "events", None)
            loaded_ok = (events is None or not hasattr(events, "loaded") or not hasattr(events.loaded, "is_set") or events.loaded.is_set())
            if loaded_ok:
                try:
                    self._window.evaluate_js(
                        f"if (window.solenethOverlay && window.solenethOverlay.setMode) {{ window.solenethOverlay.setMode('{norm_mode}'); }}"
                    )
                except Exception:
                    pass

    def set_mode(self, mode: str) -> dict:
        """Resizes the HUD overlay window according to requested tier (dot, mini, normal, max, media)."""
        mode = mode.lower() if mode else "normal"
        if mode not in ("dot", "mini", "normal", "max", "media"):
            mode = "normal"
        if self._window:
            with self._mode_lock:
                self._last_applied_mode = mode
                self._suppress_move_save_until = time.monotonic() + 0.75
                if mode == "dot":
                    self._sync_embedded_media_webview(visible=False)
                    if hasattr(self._bridge, "_safe_hide_overlay_window"):
                        try:
                            self._bridge._safe_hide_overlay_window()
                        except Exception:
                            pass
                    self.apply_dot_layout()
                else:
                    self.hide_dot()
                    if mode != "media":
                        self._sync_embedded_media_webview(visible=False)
                    w, h = self._mini_wide_size if self._mini_fps_visible else self._mini_narrow_size
                    if mode == "normal":
                        w, h = self._normal_size[0], self._normal_size[1]
                    elif mode == "max":
                        w, h = self._max_size[0], self._max_size[1]
                    elif mode == "media":
                        w, h = self._get_media_target_size()

                    scale = _get_dpi_scale_for_window(self._window)
                    phys_w = int(round(w * scale))
                    phys_h = int(round(h * scale))

                    # Restore this mode's own independent saved anchor (or default top-right if never placed)
                    saved_x, saved_y = self._get_saved_mode_position(mode)
                    cx, cy = clamp_window_position(saved_x, saved_y, width=phys_w, height=phys_h)

                    # Use atomic SWP_NOACTIVATE SetWindowPos when a native Win32 HWND exists so
                    # pywebview's winforms resize() (SetWindowPos flag 64 / SWP_SHOWWINDOW) cannot
                    # steal foreground focus from games on Normal / Max mode switches.
                    if sys.platform == "win32" and _get_overlay_hwnd(self._window):
                        set_overlay_bounds_physical(self._window, cx, cy, phys_w, phys_h)
                    else:
                        # Resize FIRST, then move to exact physical (cx, cy) so WinForms BrowserForm.resize()
                        # cannot overwrite our target position with its stale Location.X/Y.
                        self._window.resize(w, h)
                        move_overlay_physical(self._window, cx, cy)
                    self._suppress_move_save_until = time.monotonic() + 0.75
                    apply_hud_window_shape(self._window, mode)
                    apply_hud_window_opacity(self._window, self._hud_opacity)
                    hub_open = False
                    if mode == "media":
                        svc = self._get_in_app_media_service()
                        hub_open = bool(svc is not None and hasattr(svc, "is_showing_hub") and svc.is_showing_hub())
                        self._sync_embedded_media_webview(visible=(not hub_open))
                    self.apply_vr_hud_layout(mode=mode, show=True)

                    # Ensure overlay JavaScript switches CSS classes and DOM layout immediately (only if loaded/shown)
                    events = getattr(self._window, "events", None)
                    loaded_ok = (events is None or not hasattr(events, "loaded") or not hasattr(events.loaded, "is_set") or events.loaded.is_set())
                    shown_ok = (events is None or not hasattr(events, "shown") or not hasattr(events.shown, "is_set") or events.shown.is_set())
                    if loaded_ok and shown_ok:
                        try:
                            self._window.evaluate_js(
                                f"if (window.solenethOverlay && window.solenethOverlay.setMode) {{ window.solenethOverlay.setMode('{mode}'); }}"
                            )
                            if mode == "media":
                                svc = self._get_in_app_media_service()
                                sub = "full" if hub_open else (svc.get_media_submode() if svc is not None else "pip")
                                self._window.evaluate_js(
                                    f"if (window.solenethOverlay && window.solenethOverlay.setMediaSubmode) {{ window.solenethOverlay.setMediaSubmode('{sub}'); }}"
                                )
                                self._window.evaluate_js(
                                    f"if (window.solenethOverlay && window.solenethOverlay.setMediaHubVisible) {{ window.solenethOverlay.setMediaHubVisible({'true' if hub_open else 'false'}); }}"
                                )
                        except Exception:
                            pass

        if hasattr(self._bridge, "on_hud_mode_changed"):
            self._bridge.on_hud_mode_changed(mode)
        return {"success": True, "mode": mode}

    def set_mini_fps_visible(self, visible: bool) -> dict:
        """Dynamically adjusts Mini Pill width: narrow (176px) when FPS is off, wider (245px) when FPS is on."""
        new_vis = bool(visible)
        if new_vis == self._mini_fps_visible:
            return {"success": True, "visible": new_vis}
        self._mini_fps_visible = new_vis
        try:
            cur_mode = self.get_hud_mode().get("mode", "normal")
            if cur_mode == "mini" and self._window:
                with self._mode_lock:
                    self._suppress_move_save_until = time.monotonic() + 0.75
                    w, h = self._mini_wide_size if new_vis else self._mini_narrow_size
                    scale = _get_dpi_scale_for_window(self._window)
                    rect = _get_overlay_physical_rect(self._window)
                    target_pos = None
                    if rect:
                        cur_x, cur_y = rect[0], rect[1]
                        cx, cy = clamp_window_position(
                            cur_x, cur_y,
                            width=int(round(w * scale)),
                            height=int(round(h * scale)),
                        )
                        target_pos = (cx, cy)
                    if sys.platform == "win32" and _get_overlay_hwnd(self._window):
                        phys_w = int(round(w * scale))
                        phys_h = int(round(h * scale))
                        if target_pos is not None:
                            set_overlay_bounds_physical(self._window, target_pos[0], target_pos[1], phys_w, phys_h)
                        elif rect:
                            set_overlay_bounds_physical(self._window, rect[0], rect[1], phys_w, phys_h)
                        else:
                            self._window.resize(w, h)
                    else:
                        self._window.resize(w, h)
                        if target_pos is not None:
                            move_overlay_physical(self._window, target_pos[0], target_pos[1])
                    self._suppress_move_save_until = time.monotonic() + 0.75
        except Exception as e:
            return {"success": False, "error": str(e)}
        return {"success": True, "visible": new_vis}

    def resize_overlay(self, width: int, height: int, x: Optional[int] = None, y: Optional[int] = None) -> dict:
        """Dynamically resizes (and optionally repositions in logical px) the HUD overlay window."""
        try:
            if self._window:
                self._suppress_move_save_until = time.monotonic() + 0.75
                w = max(100, int(width))
                h = max(40, int(height))
                scale = _get_dpi_scale_for_window(self._window)
                cur_mode = getattr(self, "_last_applied_mode", None) or self.get_hud_mode().get("mode", "normal")
                phys_w = int(round(w * scale))
                phys_h = int(round(h * scale))
                if sys.platform == "win32" and _get_overlay_hwnd(self._window):
                    rect = _get_overlay_physical_rect(self._window)
                    if x is not None or y is not None:
                        base_x = rect[0] if rect else 0
                        base_y = rect[1] if rect else 0
                        phys_x = int(round(int(x) * scale)) if x is not None else base_x
                        phys_y = int(round(int(y) * scale)) if y is not None else base_y
                        cx, cy = clamp_window_position(phys_x, phys_y, width=phys_w, height=phys_h)
                        set_overlay_bounds_physical(self._window, cx, cy, phys_w, phys_h)
                        self._save_bridge_overlay_pos(cx, cy, mode=cur_mode)
                    elif rect:
                        set_overlay_bounds_physical(self._window, rect[0], rect[1], phys_w, phys_h)
                    else:
                        self._window.resize(w, h)
                else:
                    self._window.resize(w, h)
                    if x is not None or y is not None:
                        cur_x = int(getattr(self._window, "x", 0) or 0)
                        cur_y = int(getattr(self._window, "y", 0) or 0)
                        phys_x = int(round((int(x) if x is not None else cur_x) * scale))
                        phys_y = int(round((int(y) if y is not None else cur_y) * scale))
                        cx, cy = clamp_window_position(
                            phys_x, phys_y,
                            width=phys_w,
                            height=phys_h,
                        )
                        move_overlay_physical(self._window, cx, cy)
                        self._save_bridge_overlay_pos(cx, cy, mode=cur_mode)
                apply_hud_window_shape(self._window, cur_mode)
                if cur_mode == "media":
                    svc = self._get_in_app_media_service()
                    if svc is not None and hasattr(svc, "refresh_child_bounds"):
                        svc.refresh_child_bounds()
                    elif svc is not None:
                        hub_open = bool(hasattr(svc, "is_showing_hub") and svc.is_showing_hub())
                        self._sync_embedded_media_webview(visible=(not hub_open))
                self._suppress_move_save_until = time.monotonic() + 0.75
                return {"success": True, "width": w, "height": h}
        except Exception as e:
            return {"success": False, "error": str(e)}
        return {"success": False, "error": "Window not initialized"}

    def save_hud_size(self, mode: str, width: int, height: int) -> dict:
        """Saves user-customized dimensions (and current location) for Normal, Max, or Media mode across sessions."""
        mode = mode.lower() if mode else "normal"
        try:
            w, h = max(200, min(1920, int(width))), max(80, min(1200, int(height)))
            if mode == "normal":
                self._normal_size = (w, h)
            elif mode == "max":
                self._max_size = (w, h)
            elif mode == "media":
                svc = self._get_in_app_media_service()
                sub = svc.get_media_submode() if svc is not None else "pip"
                w, h = _fit_media_size_16_9(w, sub)
                if sub == "pip":
                    self._media_pip_size = (w, h)
                else:
                    self._media_size = (w, h)
            if mode in ("normal", "max", "media") and hasattr(self._bridge, "save_hud_size"):
                self._bridge.save_hud_size(mode, w, h)
            if mode == "media":
                self.clamp_and_save_hud_position(mode="media", margin=8)
            else:
                self.save_hud_position(mode=mode)
            apply_hud_window_shape(self._window, mode)
            return {"success": True, "mode": mode, "width": w, "height": h}
        except Exception as e:
            return {"success": False, "error": str(e)}

    def get_window_bounds(self) -> dict:
        """Returns current overlay window bounds and user preferred sizes."""
        bounds = {"x": 0, "y": 0, "width": 440, "height": 180}
        try:
            if self._window:
                bounds["x"] = getattr(self._window, "x", 0)
                bounds["y"] = getattr(self._window, "y", 0)
                bounds["width"] = getattr(self._window, "width", 440)
                bounds["height"] = getattr(self._window, "height", 180)
        except Exception:
            pass
        bounds["normal_size"] = list(self._normal_size)
        bounds["max_size"] = list(self._max_size)
        bounds["media_size"] = list(self._media_size)
        bounds["media_pip_size"] = list(self._media_pip_size)
        return {"success": True, "bounds": bounds}

    def apply_shape(self, mode: Optional[str] = None) -> dict:
        """Explicitly re-applies the OS window clipping region for the active HUD mode."""
        cur_mode = mode or (self.get_hud_mode().get("mode", "normal"))
        apply_hud_window_shape(self._window, cur_mode)
        return {"success": True}

    @staticmethod
    def _is_primary_mouse_down(user32) -> bool:
        """Checks physical primary mouse button state (respecting swapped left/right mouse buttons)."""
        try:
            SM_SWAPBUTTON = 23
            VK_LBUTTON = 0x01
            VK_RBUTTON = 0x02
            primary_vk = VK_RBUTTON if user32.GetSystemMetrics(SM_SWAPBUTTON) else VK_LBUTTON
            return bool(user32.GetAsyncKeyState(primary_vk) & 0x8000)
        except Exception:
            return False

    def stop_drag(self) -> dict:
        """Signals any active native Win32 drag loop to terminate immediately."""
        cancel_ev = getattr(self, "_cancel_drag_event", None)
        if cancel_ev is not None:
            cancel_ev.set()
        return {"success": True}

    def start_drag(self) -> dict:
        """
        Starts a smooth, 120Hz native Win32 physical-coordinate drag loop using
        GetCursorPos + SetWindowPos while the primary mouse button is held.
        Eliminates WebView2 IPC choppiness, DPI double-scaling, and mouse-capture loss
        on frameless WS_EX_NOACTIVATE windows across multi-monitor HiDPI setups.
        """
        if sys.platform != "win32" or not self._window:
            return {"success": False, "error": "Not supported on this platform"}

        hwnd = _get_overlay_hwnd(self._window)
        if not hwnd:
            return {"success": False, "error": "Overlay HWND not found"}

        import ctypes
        from ctypes import wintypes
        import win32gui

        user32 = ctypes.windll.user32
        if not self._is_primary_mouse_down(user32):
            return {"success": False, "reason": "button_released"}

        drag_lock = getattr(self, "_drag_lock", None)
        if drag_lock is None:
            drag_lock = threading.Lock()
            self._drag_lock = drag_lock
        cancel_ev = getattr(self, "_cancel_drag_event", None)
        if cancel_ev is None:
            cancel_ev = threading.Event()
            self._cancel_drag_event = cancel_ev

        with drag_lock:
            if getattr(self, "_is_native_dragging", False):
                return {"success": True, "native": True}
            cancel_ev.clear()
            self._is_native_dragging = True

        def _drag_loop():
            VK_ESCAPE = 0x1B
            SWP_NOSIZE = 0x0001
            SWP_NOZORDER = 0x0004
            SWP_NOACTIVATE = 0x0010
            SWP_FLAGS = SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE

            pt = wintypes.POINT()
            try:
                if not user32.GetCursorPos(ctypes.byref(pt)):
                    return
                left, top, right, bottom = win32gui.GetWindowRect(hwnd)
                offset_x = int(pt.x) - int(left)
                offset_y = int(pt.y) - int(top)
                win_w = max(1, int(right - left))
                win_h = max(1, int(bottom - top))
                last_x, last_y = int(left), int(top)

                # Follow physical cursor at ~120Hz while primary mouse button remains pressed
                while not cancel_ev.is_set() and self._is_primary_mouse_down(user32):
                    if user32.GetAsyncKeyState(VK_ESCAPE) & 0x8000:
                        break
                    if not win32gui.IsWindow(hwnd) or not win32gui.IsWindowVisible(hwnd):
                        break
                    if user32.GetCursorPos(ctypes.byref(pt)):
                        nx = int(pt.x) - offset_x
                        ny = int(pt.y) - offset_y
                        if nx != last_x or ny != last_y:
                            user32.SetWindowPos(int(hwnd), 0, nx, ny, 0, 0, SWP_FLAGS)
                            last_x, last_y = nx, ny
                    time.sleep(0.008)

                # Re-read actual physical size (in case DPI changed across monitors) and clamp cleanly on release
                try:
                    fl, ft, fr, fb = win32gui.GetWindowRect(hwnd)
                    last_x, last_y = int(fl), int(ft)
                    win_w = max(1, int(fr - fl))
                    win_h = max(1, int(fb - ft))
                except Exception:
                    pass

                drag_mode = getattr(self, "_last_applied_mode", None) or self.get_hud_mode().get("mode", "normal")
                margin = 8 if drag_mode == "media" else 16
                cx, cy = clamp_window_position(last_x, last_y, width=win_w, height=win_h, margin=margin)
                if cx != last_x or cy != last_y:
                    user32.SetWindowPos(int(hwnd), 0, cx, cy, 0, 0, SWP_FLAGS)
                self._suppress_move_save_until = time.monotonic() + 0.6
                self._save_bridge_overlay_pos(cx, cy, mode=drag_mode)
            except Exception as e:
                logger.warning("HUD drag error: %s", e)
            finally:
                with drag_lock:
                    self._is_native_dragging = False
                try:
                    if self._window:
                        self._window.evaluate_js("window.__onNativeDragEnded && window.__onNativeDragEnded()")
                except Exception:
                    pass

        t = threading.Thread(target=_drag_loop, daemon=True, name="HudNativeDrag")
        t.start()
        return {"success": True, "native": True}

    def move_overlay(self, x: int, y: int) -> dict:
        """Moves the HUD overlay window to physical screen coordinates (x, y) with boundary clamping."""
        try:
            if self._window:
                rect = _get_overlay_physical_rect(self._window)
                if rect:
                    w, h = rect[2], rect[3]
                else:
                    scale = _get_dpi_scale_for_window(self._window)
                    w = int(round((getattr(self._window, "width", None) or 440) * scale))
                    h = int(round((getattr(self._window, "height", None) or 180) * scale))
                cx, cy = clamp_window_position(int(x), int(y), width=w, height=h)
                move_overlay_physical(self._window, cx, cy)
                return {"success": True, "x": cx, "y": cy}
        except Exception as e:
            return {"success": False, "error": str(e)}
        return {"success": False, "error": "Window not initialized"}

    def reset_overlay_position(self) -> dict:
        """Snaps the HUD overlay back to the top-right of the primary display."""
        return self._bridge.reset_overlay_position()

    def restore_main_window(self) -> dict:
        return self._bridge.restore_main_window()

    def hide_overlay(self) -> dict:
        return self._bridge.hide_overlay()

    def toggle_overlay(self) -> dict:
        return self._bridge.toggle_overlay()

    def toggle_mic_mute(self) -> dict:
        return self._bridge.toggle_mic_mute()

    def get_windows_theme(self) -> dict:
        return self._bridge.get_windows_theme()

    def get_hud_mode(self) -> dict:
        if hasattr(self._bridge, "get_hud_mode"):
            return self._bridge.get_hud_mode()
        return {"success": True, "mode": "normal"}

    def update_vad_silence(self, silence_ms: int) -> bool:
        """Relays dynamic silence threshold changes from HUD window to GuiBridge."""
        if hasattr(self._bridge, "update_vad_silence"):
            return self._bridge.update_vad_silence(silence_ms)
        return False

    def get_config(self) -> dict:
        """Relays get_config call from HUD window to GuiBridge."""
        if hasattr(self._bridge, "get_config"):
            return self._bridge.get_config()
        return {}

    def get_game_mode(self) -> dict:
        """Relays get_game_mode call from HUD overlay to GuiBridge."""
        if hasattr(self._bridge, "get_game_mode"):
            return self._bridge.get_game_mode()
        return {"game_mode_enabled": False, "is_active": False, "is_running": False, "active_profile": "", "display_name": ""}

    def get_hud_telemetry(self) -> dict:
        """Relays get_hud_telemetry call from HUD overlay to GuiBridge."""
        if hasattr(self._bridge, "get_hud_telemetry"):
            return self._bridge.get_hud_telemetry()
        return {"game_mode_enabled": False, "is_running": False, "fps_monitoring": False, "fps": None}

    def set_game_mode(self, enabled: bool) -> dict:
        """Relays set_game_mode call from HUD overlay to GuiBridge."""
        if hasattr(self._bridge, "set_game_mode"):
            return self._bridge.set_game_mode(enabled)
        return {"success": False}

    def toggle_game_mode(self) -> dict:
        """Relays toggle_game_mode call from HUD overlay to GuiBridge."""
        if hasattr(self._bridge, "toggle_game_mode"):
            return self._bridge.toggle_game_mode()
        return {"success": False}

    def send_text_message(self, text: str) -> dict:
        """Relays typed chat message from HUD overlay to GuiBridge."""
        if hasattr(self._bridge, "send_text_message"):
            return self._bridge.send_text_message(text)
        return {"success": False, "error": "Bridge not available"}

    def set_input_focused(self, focused: bool) -> dict:
        """Relays text input focus state from HUD overlay to GuiBridge."""
        if hasattr(self._bridge, "set_input_focused"):
            return self._bridge.set_input_focused(focused)
        return {"success": False}

    def get_spellcheck_suggestions(self, word: str) -> dict:
        """Relays spellcheck lookup from HUD overlay to GuiBridge."""
        if hasattr(self._bridge, "get_spellcheck_suggestions"):
            return self._bridge.get_spellcheck_suggestions(word)
        return {"word": word or "", "misspelled": False, "suggestions": [], "available": False}

    def spellcheck_add_word(self, word: str) -> dict:
        """Relays spellcheck add-to-dictionary from HUD overlay to GuiBridge."""
        if hasattr(self._bridge, "spellcheck_add_word"):
            return self._bridge.spellcheck_add_word(word)
        return {"success": False, "error": "Bridge not available"}

    def spellcheck_ignore_word(self, word: str) -> dict:
        """Relays spellcheck ignore-word from HUD overlay to GuiBridge."""
        if hasattr(self._bridge, "spellcheck_ignore_word"):
            return self._bridge.spellcheck_ignore_word(word)
        return {"success": False, "error": "Bridge not available"}

    def get_game_hud_panel(self, game_id: str) -> dict:
        """Discovers and loads optional `hud.html` + declarative `hud_tabs` metadata for `game_id`."""
        try:
            from core.game_modules import get_game_hud_panel
            gm = getattr(self._bridge, "game_mgr", None)
            prof = gm.get_profile(game_id) if (gm is not None and game_id) else None
            return get_game_hud_panel(game_id, profile=prof)
        except Exception as exc:
            return {
                "has_panel": False,
                "panel_label": "HUD",
                "html": None,
                "hud_tabs": [],
                "hud_tab_aliases": {},
                "voice_commands": {},
                "error": str(exc),
            }

    def get_hud_game_telemetry(self, game_id: str = "") -> dict:
        """Relays enriched game telemetry snapshot on-demand for active non-Chat HUD tabs."""
        if hasattr(self._bridge, "get_game_telemetry"):
            try:
                return self._bridge.get_game_telemetry()
            except Exception:
                pass
        return {}

    def dispatch_hud_panel_action(self, game_id: str, action: str, payload: Optional[dict] = None) -> dict:
        """Relays allowlisted actions from sandboxed `hud.html` iframe through GuiBridge."""
        if hasattr(self._bridge, "panel_companion_action"):
            pl = dict(payload) if isinstance(payload, dict) else {}
            if game_id and not pl.get("game_id"):
                pl["game_id"] = game_id
            return self._bridge.panel_companion_action(action, pl)
        return {"ok": False, "status": "unavailable", "message": "Bridge unavailable."}

    def get_hud_notes(self, game_id: str = "") -> dict:
        """Returns the active game profile's scratchpad/notes for the native HUD Notes tab."""
        gm = getattr(self._bridge, "game_mgr", None)
        if gm is None:
            return {"success": False, "game_id": "", "scratchpad": ""}
        gid = str(game_id or (getattr(gm, "data", {}) or {}).get("active_profile") or "").strip()
        if not gid:
            return {"success": True, "game_id": "", "scratchpad": ""}
        prof = gm.get_profile(gid) if hasattr(gm, "get_profile") else None
        raw = str((prof or {}).get("scratchpad_raw") or "")
        return {"success": True, "game_id": gid, "scratchpad": raw}

    def save_hud_notes(self, game_id: str, scratchpad_text: str) -> dict:
        """Persists edits from the native HUD Notes tab back to the game profile."""
        gm = getattr(self._bridge, "game_mgr", None)
        gid = str(game_id or ((getattr(gm, "data", {}) or {}).get("active_profile") if gm else "") or "").strip()
        if not gid:
            return {"success": False, "error": "No active game profile."}
        txt = str(scratchpad_text or "")
        if hasattr(self._bridge, "update_game_scratchpad"):
            res = self._bridge.update_game_scratchpad(gid, txt)
            return {"success": bool(res.get("success", True)), "game_id": gid, "scratchpad": txt}
        return {"success": False, "error": "Bridge unavailable."}

    def get_hud_media_state(self) -> dict:
        """Returns unified now-playing state for the dynamic [Music]/[Video] HUD tab."""
        if hasattr(self._bridge, "get_hud_media_state"):
            try:
                return self._bridge.get_hud_media_state()
            except Exception:
                pass
        return {"active": False}

    def hud_media_action(self, action: str, payload: Optional[dict] = None) -> dict:
        """Relays playback, volume, like, PiP, and stop/close actions from the HUD media tab."""
        if hasattr(self._bridge, "hud_media_action"):
            try:
                return self._bridge.hud_media_action(action, payload)
            except Exception as exc:
                return {"success": False, "error": str(exc)}
        return {"success": False, "error": "Bridge unavailable."}

    def set_media_submode(self, submode: str) -> dict:
        """Flexes HUD Media Mode between 'pip' and 'full' sub-modes."""
        if hasattr(self._bridge, "set_media_submode"):
            try:
                return self._bridge.set_media_submode(submode)
            except Exception as exc:
                return {"success": False, "error": str(exc)}
        return {"success": False, "error": "Bridge unavailable."}

    def exit_media_mode(self) -> dict:
        """Returns the HUD overlay from Media Mode back to the previous Normal/Max mode."""
        if hasattr(self._bridge, "exit_media_mode"):
            try:
                return self._bridge.exit_media_mode()
            except Exception as exc:
                return {"success": False, "error": str(exc)}
        return {"success": False, "error": "Bridge unavailable."}

    def get_media_hub_data(self) -> dict:
        """Returns linked streaming services grouped Music first then Video."""
        if hasattr(self._bridge, "get_media_hub_data"):
            try:
                return self._bridge.get_media_hub_data()
            except Exception:
                pass
        return {"has_linked": False, "music": [], "video": [], "showing_hub": True}

    def show_media_hub(self) -> dict:
        """Switches Media Mode to the linked services Media Hub Launcher."""
        if hasattr(self._bridge, "show_media_hub"):
            try:
                return self._bridge.show_media_hub()
            except Exception as exc:
                return {"success": False, "error": str(exc)}
        return {"success": False, "error": "Bridge unavailable."}

    def launch_media_hub_service(self, service_key: str) -> dict:
        """Launches a linked streaming service from the Media Hub Launcher."""
        if hasattr(self._bridge, "launch_media_hub_service"):
            try:
                return self._bridge.launch_media_hub_service(service_key)
            except Exception as exc:
                return {"success": False, "error": str(exc)}
        return {"success": False, "error": "Bridge unavailable."}


class HudWindow:
    """Encapsulates the PyWebView HUD interface, floating overlay, and system tray."""

    def __init__(
        self,
        bridge,
        title: str = "Soleneth",
        width: int = 1040,
        height: int = 760,
        min_width: int = 880,
        min_height: int = 620,
        on_init: Optional[object] = None,
    ):
        ensure_thread_desktop()
        self.bridge = bridge
        self.title = title
        self.width = width
        self.height = height
        self.min_width = min_width
        self.min_height = min_height
        self.on_init = on_init
        self._is_closing_permanently = False
        self._close_all_lock = threading.Lock()
        self._close_all_done = False
        if hasattr(self.bridge, "set_hud_window"):
            self.bridge.set_hud_window(self)

        # Ensure WebView2 user data folder is directed to writable %LOCALAPPDATA%\Soleneth\WebView2
        # and configure Chromium log level BEFORE calling webview.create_window() or webview.start().
        webview_cache_dir = get_webview_cache_dir()
        os.environ["WEBVIEW2_USER_DATA_FOLDER"] = webview_cache_dir
        self._configure_webview2_browser_args()
        try:
            from core.in_app_media_service import OVERLAY_WINDOW_TITLE, install_edgechrome_media_hooks
            install_edgechrome_media_hooks(OVERLAY_WINDOW_TITLE)
        except Exception as exc:
            logger.debug(f"[HUD] Could not install EdgeChrome media hooks: {exc}")

        # Determine path to static UI assets
        base_dir = get_resource_dir()
        self.html_path = os.path.join(base_dir, "ui", "static", "index.html")
        self.overlay_html_path = os.path.join(base_dir, "ui", "static", "overlay.html")
        self.html_url = Path(self.html_path).resolve().as_uri()
        self.overlay_html_url = Path(self.overlay_html_path).resolve().as_uri()

        # 1. Create Main Application Window
        self.window = webview.create_window(
            title=self.title,
            url=self.html_url,
            js_api=self.bridge,
            width=self.width,
            height=self.height,
            min_size=(self.min_width, self.min_height),
            background_color="#202020"
        )
        self.bridge.set_window(self.window)

        # 2. Create Floating HUD Overlay Window with dedicated HUDBridge
        # Keep overlay_window at normal/mini/max card dimensions even when cfg_mode == "dot"
        # (Dot Mode is rendered by HUDBridge's lightweight WinForms circular Form on the same UI thread).
        self.hud_bridge = HUDBridge(window=None, bridge=self.bridge)
        cfg_ui = self.bridge.get_raw_config().get("ui", {})
        cfg_mode = cfg_ui.get("hud_mode", "normal")
        init_pos_mode = cfg_mode if cfg_mode in ("mini", "normal", "max", "media") else "normal"
        init_scale = _get_dpi_scale_for_window(None)
        init_x, init_y = self.hud_bridge._get_saved_mode_position(init_pos_mode)
        init_w, init_h = self.hud_bridge._normal_size
        if cfg_mode == "mini":
            init_w, init_h = (176, 56)
        elif cfg_mode == "max":
            init_w, init_h = self.hud_bridge._max_size
        elif cfg_mode == "media":
            init_w, init_h = self.hud_bridge._get_media_target_size()
        phys_w = int(round(init_w * init_scale))
        phys_h = int(round(init_h * init_scale))
        cx, cy = clamp_window_position(init_x, init_y, width=phys_w, height=phys_h)

        # pywebview WinForms multiplies initial x/y by DPI scale internally, so pass logical coords
        logical_x = int(round(cx / init_scale))
        logical_y = int(round(cy / init_scale))

        overlay_kwargs = {
            "title": "Soleneth Overlay",
            "url": self.overlay_html_url,
            "js_api": self.hud_bridge,
            "width": init_w,
            "height": init_h,
            "x": logical_x,
            "y": logical_y,
            "min_size": (10, 10),
            "frameless": True,
            "on_top": True,
            "easy_drag": False,
            "hidden": True,
            "transparent": False,
            "background_color": "#121620"
        }

        self.overlay_window = webview.create_window(**overlay_kwargs)
        self.hud_bridge._window = self.overlay_window
        self.hud_bridge._last_applied_mode = cfg_mode
        self.bridge.set_overlay_window(self.overlay_window)
        self.bridge.set_hud_bridge(self.hud_bridge)
        self.dot_overlay = None
        self.media_window = None

        # Only re-persist on startup if a saved position had to be rescued from an off-screen monitor
        if cfg_mode != "dot" and init_x is not None and init_y is not None and (init_x != cx or init_y != cy):
            self.hud_bridge._save_bridge_overlay_pos(cx, cy, mode=init_pos_mode)

        # Wire window moved event for debounced position persistence (physical pixels, never mid-drag)
        self._pos_save_timer = None
        self._last_moved_pos = None

        def _save_debounced_pos():
            if getattr(self.hud_bridge, "_is_native_dragging", False):
                return
            if time.monotonic() < getattr(self.hud_bridge, "_suppress_move_save_until", 0.0):
                self._last_moved_pos = None
                return
            cur_mode = getattr(self.hud_bridge, "_last_applied_mode", None)
            if cur_mode not in ("mini", "normal", "max"):
                return
            if sys.platform == "win32":
                try:
                    import ctypes
                    # Do not snap/save while left mouse button is still held down
                    if ctypes.windll.user32.GetAsyncKeyState(0x01) & 0x8000:
                        return
                except Exception:
                    pass
            if self._last_moved_pos and self.overlay_window:
                mx, my, m_mode = self._last_moved_pos
                self._last_moved_pos = None
                if m_mode != cur_mode:
                    return
                rect = _get_overlay_physical_rect(self.overlay_window)
                if rect and (rect[0] != mx or rect[1] != my):
                    move_overlay_physical(self.overlay_window, mx, my)
                self.hud_bridge._save_bridge_overlay_pos(mx, my, mode=m_mode)

        def _on_overlay_moved(x, y):
            if getattr(self.hud_bridge, "_is_native_dragging", False):
                return
            if time.monotonic() < getattr(self.hud_bridge, "_suppress_move_save_until", 0.0):
                return
            cur_mode = getattr(self.hud_bridge, "_last_applied_mode", None)
            if cur_mode not in ("mini", "normal", "max"):
                return
            try:
                rect = _get_overlay_physical_rect(self.overlay_window)
                if rect:
                    px, py, pw, ph = rect
                else:
                    scale = _get_dpi_scale_for_window(self.overlay_window)
                    px = int(round(x * scale))
                    py = int(round(y * scale))
                    pw = int(round((getattr(self.overlay_window, "width", None) or 440) * scale))
                    ph = int(round((getattr(self.overlay_window, "height", None) or 180) * scale))
                cx, cy = clamp_window_position(px, py, width=pw, height=ph)
                self._last_moved_pos = (cx, cy, cur_mode)
                if self._pos_save_timer:
                    self._pos_save_timer.cancel()
                self._pos_save_timer = threading.Timer(0.5, _save_debounced_pos)
                self._pos_save_timer.daemon = True
                self._pos_save_timer.start()
            except Exception:
                pass

        self.overlay_window.events.moved += _on_overlay_moved

        def _is_windows_shutting_down() -> bool:
            if sys.platform != "win32":
                return False
            try:
                import ctypes
                # SM_SHUTTINGDOWN = 0x2000
                return bool(ctypes.windll.user32.GetSystemMetrics(0x2000))
            except Exception:
                return False

        # 3. Wire window close, minimize, and restore events
        def on_closing():
            if getattr(self, "_is_closing_permanently", False) or _is_windows_shutting_down():
                logger.info("[CLOSE] Main window closing permanently (forced/OS shutdown).")
                self._cleanup_before_window_close(destroy_main=False)
                return True
            raw_cfg = self.bridge.get_raw_config()
            cfg = raw_cfg.get("ui", {})
            has_key = has_configured_api_key(raw_cfg)
            if has_key and cfg.get("minimize_to_tray", True):
                logger.info("[CLOSE] Main window close intercepted by minimize_to_tray=True; hiding to tray.")
                self.window.hide()
                overlay_mode = cfg.get("floating_overlay", "on_minimize")
                if overlay_mode == "on_minimize":
                    self.bridge.show_overlay()
                return False  # Cancels window destruction to keep running in tray
            else:
                if not has_key:
                    logger.info("[CLOSE] Main window closing (no API key configured; minimize_to_tray locked); exiting Soleneth.")
                else:
                    logger.info("[CLOSE] Main window closing (minimize_to_tray=False); exiting Soleneth.")
                self._cleanup_before_window_close(destroy_main=False)
                return True

        def on_minimized():
            raw_cfg = self.bridge.get_raw_config()
            cfg = raw_cfg.get("ui", {})
            has_key = has_configured_api_key(raw_cfg)
            if has_key and cfg.get("minimize_to_tray", True):
                self.window.hide()
            overlay_mode = cfg.get("floating_overlay", "on_minimize")
            if has_key and overlay_mode == "on_minimize":
                self.bridge.show_overlay()

        def on_restored():
            cfg = self.bridge.get_raw_config().get("ui", {})
            overlay_mode = cfg.get("floating_overlay", "on_minimize")
            if overlay_mode == "on_minimize":
                self.bridge.hide_overlay()

        self.window.events.closing += on_closing
        self.window.events.minimized += on_minimized
        self.window.events.restored += on_restored

        # 4. Initialize System Tray Manager
        def _maximize_main_window():
            try:
                self.bridge.restore_main_window()
                hwnd = None
                native = getattr(self.window, "native", None)
                if native is not None and hasattr(native, "Handle"):
                    try:
                        hwnd = native.Handle.ToInt64()
                    except Exception:
                        hwnd = None
                if not hwnd and sys.platform == "win32":
                    import win32gui
                    hwnd = win32gui.FindWindow(None, self.title)
                if hwnd:
                    force_foreground_window(hwnd, maximize=True)
            except Exception as e:
                logger.warning("Tray maximize error: %s", e)

        self.tray = SystemTrayManager(
            on_open_main=self.bridge.restore_main_window,
            on_maximize_main=_maximize_main_window,
            on_toggle_overlay=self.bridge.toggle_overlay,
            on_toggle_mute=self.bridge.toggle_mic_mute,
            on_set_hud_mode=self.bridge.set_mode,
            on_cycle_hud_mode=self.bridge.cycle_hud_mode,
            on_reset_overlay=self.bridge.reset_overlay_position,
            on_exit=self.close_all,
            title="Soleneth"
        )

    def _on_started(self):
        """Called once pywebview event loop is ready."""
        if self.on_init and callable(self.on_init):
            try:
                self.on_init(self.window)
            except Exception as e:
                logger.warning("Error during window initialization hook: %s", e)
        else:
            try:
                from main import initialize_window
                initialize_window(self.window)
            except Exception:
                pass

        cfg = self.bridge.get_raw_config().get("ui", {})
        overlay_mode = cfg.get("floating_overlay", "on_minimize")
        raw_cfg = self.bridge.get_raw_config()
        should_show_overlay = overlay_mode == "always" or (
            raw_cfg.get("start_minimized", False)
            and has_configured_api_key(raw_cfg)
            and overlay_mode == "on_minimize"
        )
        if should_show_overlay:
            cur_mode = str(cfg.get("hud_mode", "normal") or "normal").lower()
            if cur_mode == "dot":
                for win_obj in (self.window, self.overlay_window):
                    ev = getattr(getattr(win_obj, "events", None), "loaded", None)
                    if isinstance(ev, threading.Event) or (ev is not None and hasattr(ev, "wait") and hasattr(ev, "is_set")):
                        try:
                            ev.wait(8.0)
                        except Exception:
                            pass
                time.sleep(0.25)
            self.bridge.show_overlay()
        elif bool(cfg.get("vr_hud_enabled", True)) or bool(cfg.get("vr_dot_enabled", True)):
            # Even when desktop overlay is set to "on_minimize", allow VR overlay to
            # auto-connect and show the configured tier as soon as SteamVR boots.
            cur_mode = str(cfg.get("hud_mode", "normal") or "normal").lower()
            try:
                mgr = self.hud_bridge._get_vr_manager()
                if cur_mode == "dot":
                    mgr.show_dot()
                elif cur_mode in ("mini", "normal", "max", "media"):
                    mgr.show_hud(mode=cur_mode)
            except Exception:
                pass

        # Hook Windows session/shutdown events so minimize_to_tray never blocks OS shutdown/logoff
        if sys.platform == "win32":
            self._register_windows_shutdown_hooks()
            try:
                from core.display_power import get_display_power_monitor

                disp_mon = get_display_power_monitor()
                keep_asleep = bool((raw_cfg.get("companion_deck") or {}).get("keep_screen_asleep", True))
                disp_mon.set_keep_screen_asleep(keep_asleep)

                def _restore_deferred_overlay_on_wake():
                    if getattr(self.bridge, "_deferred_overlay_show", False):
                        self.bridge._deferred_overlay_show = False
                        try:
                            self.bridge.show_overlay()
                        except Exception:
                            pass

                disp_mon.register_on_display_on(_restore_deferred_overlay_on_wake)
                if hasattr(self.bridge, "handle_companion_system_resume"):
                    disp_mon.register_on_system_resume(self.bridge.handle_companion_system_resume)
                disp_mon.start()
            except Exception as exc:
                logger.info("DisplayPowerMonitor init skipped: %s", exc)

    def _register_windows_shutdown_hooks(self):
        """Registers WinForms FormClosing & SystemEvents.SessionEnding hooks to allow clean OS shutdown."""
        try:
            native_form = getattr(self.window, "native", None)
            if native_form is not None and hasattr(native_form, "FormClosing"):
                def _on_native_form_closing(sender, e):
                    try:
                        reason = str(getattr(e, "CloseReason", ""))
                        if reason in ("WindowsShutDown", "ApplicationExitCall", "TaskManagerClosing"):
                            self._is_closing_permanently = True
                            e.Cancel = False
                            threading.Thread(target=self.close_all, daemon=True).start()
                    except Exception:
                        pass
                native_form.FormClosing += _on_native_form_closing
        except Exception as e:
            logger.warning("Could not attach native FormClosing hook: %s", e)

        try:
            from Microsoft.Win32 import SystemEvents
            def _on_session_ending(sender, e):
                try:
                    self._is_closing_permanently = True
                    e.Cancel = False
                    threading.Thread(target=self.close_all, daemon=True).start()
                except Exception:
                    pass
            self._session_ending_handler = _on_session_ending
            SystemEvents.SessionEnding += self._session_ending_handler
        except Exception as e:
            logger.warning("Could not attach SystemEvents.SessionEnding hook: %s", e)

    def _cleanup_before_window_close(self, destroy_main: bool = True):
        """Idempotently tears down tray, overlay, timers, and optionally destroys the main window."""
        with self._close_all_lock:
            if self._close_all_done:
                return
            self._close_all_done = True

        self._is_closing_permanently = True
        if hasattr(self.bridge, "_is_shutting_down"):
            self.bridge._is_shutting_down = True

        logger.info("[CLOSE] _cleanup_before_window_close(destroy_main=%s) started.", destroy_main)

        # Guarantee process termination if any COM/WinForms/WebView2 teardown call stalls
        # (only arm when a real native WinForms handle exists so test mocks don't terminate the runner).
        # Armed BEFORE audio ducking / VR teardown so a hung USB audio endpoint cannot block exit.
        has_native_ui = getattr(self.window, "native", None) is not None or getattr(self.overlay_window, "native", None) is not None
        if has_native_ui:
            watchdog = threading.Timer(3.5, os._exit, args=(0,))
            watchdog.daemon = True
            watchdog.start()
            self._shutdown_watchdog = watchdog

        # Latch and restore any ducked audio sessions with a bounded join so a stalled Windows
        # Core Audio / COM call (e.g. VR USB audio endpoint disappearing) never hangs shutdown.
        try:
            eng = getattr(self.bridge, "_engine", None)
            duck_svc = getattr(eng, "audio_ducking_service", None) if eng is not None else None
            if duck_svc is not None:
                def _run_duck_shutdown():
                    try:
                        if hasattr(duck_svc, "shutdown"):
                            duck_svc.shutdown()
                        elif hasattr(duck_svc, "restore_all"):
                            duck_svc.restore_all()
                    except Exception:
                        pass

                duck_t = threading.Thread(target=_run_duck_shutdown, daemon=True, name="AudioDuckingShutdown")
                duck_t.start()
                duck_t.join(timeout=1.2)
                if duck_t.is_alive():
                    logger.warning("[CLOSE] Audio ducking shutdown exceeded 1.2s timeout; continuing exit.")
        except Exception:
            pass

        if getattr(self, "_session_ending_handler", None) is not None:
            try:
                from Microsoft.Win32 import SystemEvents
                SystemEvents.SessionEnding -= self._session_ending_handler
                self._session_ending_handler = None
            except Exception:
                pass
        if hasattr(self, "_pos_save_timer") and self._pos_save_timer:
            try:
                self._pos_save_timer.cancel()
            except Exception:
                pass
        if hasattr(self, "_last_moved_pos") and self._last_moved_pos:
            try:
                if len(self._last_moved_pos) == 3:
                    mx, my, m_mode = self._last_moved_pos
                    self.hud_bridge._save_bridge_overlay_pos(mx, my, mode=m_mode)
                else:
                    mx, my = self._last_moved_pos
                    self.bridge.save_overlay_position(mx, my)
                self._last_moved_pos = None
            except Exception:
                pass
        try:
            if getattr(self, "hud_bridge", None) and hasattr(self.hud_bridge, "destroy_dot"):
                self.hud_bridge.destroy_dot()
        except Exception:
            pass
        try:
            from core.display_power import get_display_power_monitor

            get_display_power_monitor().stop()
        except Exception:
            pass
        try:
            if getattr(self, "dot_overlay", None):
                self.dot_overlay.destroy()
        except Exception:
            pass
        try:
            self.tray.stop()
        except Exception:
            pass

        def _dispose_webview_control(win_obj):
            """Explicitly disposes the underlying WinForms WebView2 control before Form teardown."""
            try:
                native = getattr(win_obj, "native", None) if win_obj is not None else None
                browser = getattr(native, "browser", None) if native is not None else None
                wv = getattr(browser, "webview", None) if browser is not None else None
                if wv is not None and not getattr(wv, "IsDisposed", False) and not getattr(wv, "Disposing", False):
                    wv.Dispose()
            except Exception:
                pass

        def _destroy_window_cleanly(win_obj):
            if win_obj is None:
                return
            _dispose_webview_control(win_obj)
            try:
                win_obj.destroy()
            except Exception:
                pass

        def _invoke_on_ui_or_direct(win_obj, fn):
            def _safe_run():
                try:
                    fn()
                except Exception:
                    pass

            native = getattr(win_obj, "native", None) if win_obj is not None else None
            if native is not None:
                try:
                    if getattr(native, "IsDisposed", False) or getattr(native, "Disposing", False):
                        return
                    if getattr(native, "InvokeRequired", False) and hasattr(native, "BeginInvoke"):
                        if getattr(native, "IsHandleCreated", True):
                            from System import Action
                            native.BeginInvoke(Action(_safe_run))
                            return
                except Exception:
                    return
            _safe_run()

        if destroy_main and sys.platform == "win32" and has_native_ui:
            try:
                from System.Windows.Forms import Application

                def _dispose_embedded_media():
                    try:
                        eng = getattr(self.bridge, "_engine", None) or getattr(self.bridge, "engine", None)
                        svc = getattr(eng, "in_app_media_service", None) if eng is not None else None
                        if svc is not None and hasattr(svc, "dispose_child_webview"):
                            svc.dispose_child_webview()
                    except Exception:
                        pass

                def _exit_winforms():
                    # Dispose embedded child media WebView2 and overlay first on the shared WinForms
                    # STA thread so WebView2 controllers shut down sequentially before Application.Exit().
                    _dispose_embedded_media()
                    _destroy_window_cleanly(self.overlay_window)
                    _destroy_window_cleanly(self.window)
                    try:
                        Application.Exit()
                    except Exception:
                        pass

                ui_target = self.window if getattr(self.window, "native", None) is not None else self.overlay_window
                _invoke_on_ui_or_direct(ui_target, _exit_winforms)
            except Exception:
                pass
        else:
            try:
                if self.overlay_window:
                    def _cleanup_overlay():
                        try:
                            eng = getattr(self.bridge, "_engine", None) or getattr(self.bridge, "engine", None)
                            svc = getattr(eng, "in_app_media_service", None) if eng is not None else None
                            if svc is not None and hasattr(svc, "dispose_child_webview"):
                                svc.dispose_child_webview()
                        except Exception:
                            pass
                        _destroy_window_cleanly(self.overlay_window)

                    _invoke_on_ui_or_direct(self.overlay_window, _cleanup_overlay)
            except Exception:
                pass
            if destroy_main:
                try:
                    if self.window:
                        _invoke_on_ui_or_direct(
                            self.window,
                            lambda: _destroy_window_cleanly(self.window),
                        )
                except Exception:
                    pass
            elif sys.platform == "win32" and has_native_ui and self.window:
                # When called from main window's on_closing, dispose its WebView2 control
                # on the UI thread before the Form finishes closing.
                _invoke_on_ui_or_direct(self.window, lambda: _dispose_webview_control(self.window))

    def close_all(self):
        """Cleanly closes all windows and stops tray."""
        self._cleanup_before_window_close(destroy_main=True)

    @staticmethod
    def _configure_webview2_browser_args() -> None:
        """
        Sets WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS to keep ElasticOverscroll disabled
        and set Chromium --log-level=3 (FATAL only) to suppress benign WebView2
        teardown noise such as window_impl.cc Chrome_WidgetWin_0 unregister errors.
        """
        existing = os.environ.get("WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS", "").strip()
        parts = existing.split() if existing else []
        if not any(p.startswith("--disable-features=") and "ElasticOverscroll" in p for p in parts):
            parts.append("--disable-features=ElasticOverscroll")
        if "--autoplay-policy=no-user-gesture-required" not in parts:
            parts.append("--autoplay-policy=no-user-gesture-required")
        if not any(p == "--log-level" or p.startswith("--log-level=") for p in parts):
            parts.append("--log-level=3")
        os.environ["WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"] = " ".join(parts)

    @staticmethod
    def _ensure_webview_pdf_default_preference(storage_dir: str) -> None:
        """
        Pre-configures WebView2's Chromium Preferences so Print Preview defaults
        to Chromium's built-in 'Save as PDF' destination instead of 'Microsoft Print to PDF'
        or slow WSD network printers.
        """
        try:
            pref_dir = os.path.join(storage_dir, "EBWebView", "Default")
            os.makedirs(pref_dir, exist_ok=True)
            pref_path = os.path.join(pref_dir, "Preferences")
            prefs = {}
            if os.path.isfile(pref_path):
                try:
                    with open(pref_path, "r", encoding="utf-8") as f:
                        loaded = json.load(f)
                        if isinstance(loaded, dict):
                            prefs = loaded
                except Exception:
                    prefs = {}

            save_as_pdf_dest = {
                "id": "Save as PDF",
                "origin": "local",
                "account": "",
                "capabilities": None,
                "displayName": "Save as PDF",
                "extensionId": "",
                "extensionName": "",
            }
            app_state = {
                "version": 2,
                "isGcpPromoDismissed": False,
                "recentDestinations": [save_as_pdf_dest],
            }
            printing_cfg = prefs.setdefault("printing", {})
            if not isinstance(printing_cfg, dict):
                printing_cfg = {}
                prefs["printing"] = printing_cfg
            sticky_cfg = printing_cfg.setdefault("print_preview_sticky_settings", {})
            if not isinstance(sticky_cfg, dict):
                sticky_cfg = {}
                printing_cfg["print_preview_sticky_settings"] = sticky_cfg
            sticky_cfg["appState"] = json.dumps(app_state, separators=(",", ":"))

            with open(pref_path, "w", encoding="utf-8") as f:
                json.dump(prefs, f, separators=(",", ":"))
        except Exception as e:
            print(f"[WARN] [HUD] Could not pre-seed WebView2 Save as PDF preference: {e}")

    def _clear_stale_webview_cache(self, storage_dir: str):
        """
        Clears WebView2 HTTP and V8 JS bytecode caches whenever any static UI asset
        (HTML/JS/CSS) changes on disk, preventing stale cached scripts from running
        across upgrades or local edits while preserving Preferences and Local Storage.
        """
        import shutil

        try:
            static_dir = os.path.dirname(self.html_path)
            sig_parts = []
            if os.path.isdir(static_dir):
                for fname in sorted(os.listdir(static_dir)):
                    if fname.endswith((".html", ".js", ".css")):
                        fpath = os.path.join(static_dir, fname)
                        try:
                            st = os.stat(fpath)
                            sig_parts.append(f"{fname}:{st.st_mtime_ns}:{st.st_size}")
                        except OSError:
                            pass
            current_sig = "|".join(sig_parts)
            stamp_path = os.path.join(storage_dir, ".ui_asset_stamp")
            prev_sig = ""
            if os.path.isfile(stamp_path):
                try:
                    with open(stamp_path, "r", encoding="utf-8") as f:
                        prev_sig = f.read().strip()
                except OSError:
                    prev_sig = ""

            if current_sig and current_sig != prev_sig:
                default_dir = os.path.join(storage_dir, "EBWebView", "Default")
                for cache_sub in ("Cache", "Code Cache"):
                    cache_path = os.path.join(default_dir, cache_sub)
                    if os.path.isdir(cache_path):
                        shutil.rmtree(cache_path, ignore_errors=True)
                os.makedirs(storage_dir, exist_ok=True)
                with open(stamp_path, "w", encoding="utf-8") as f:
                    f.write(current_sig)
                print("[HUD] Cleared stale WebView2 HTTP/JS cache after UI asset update.")
        except Exception as e:
            print(f"[WARN] [HUD] Could not refresh WebView2 static cache: {e}")

    def start(self, debug: bool = False):
        """Starts the PyWebView main GUI event loop and system tray."""
        import logging
        import traceback

        logging.getLogger("pywebview").setLevel(logging.DEBUG)
        storage_dir = get_webview_cache_dir()
        os.environ["WEBVIEW2_USER_DATA_FOLDER"] = storage_dir
        self._configure_webview2_browser_args()
        self._clear_stale_webview_cache(storage_dir)
        self._ensure_webview_pdf_default_preference(storage_dir)
        print(f"[HUD] Launching pywebview window from {self.html_url}...")
        logger.info("Launching pywebview window from %s", self.html_url)
        self.tray.start()
        try:
            webview.start(
                self._on_started,
                debug=debug,
                gui="edgechromium",
                private_mode=False,
                storage_path=storage_dir,
            )
        except Exception as exc:
            err_trace = traceback.format_exc()
            logging.getLogger("Soleneth").critical("PyWebView failed to initialize:\n%s", err_trace)
            if sys.platform == "win32":
                try:
                    import ctypes
                    ctypes.windll.user32.MessageBoxW(
                        0,
                        f"Soleneth UI failed to start. Please ensure Microsoft Edge WebView2 Runtime is installed.\n\nError: {exc}",
                        "Soleneth Startup Error",
                        0x10,
                    )
                except Exception:
                    pass
            raise
        finally:
            self._cleanup_before_window_close(destroy_main=False)
            watchdog = getattr(self, "_shutdown_watchdog", None)
            if watchdog is not None:
                try:
                    watchdog.cancel()
                except Exception:
                    pass
                self._shutdown_watchdog = None

