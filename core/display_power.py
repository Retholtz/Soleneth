"""
Soleneth - Win32 Display Power Monitor & Headless Phone Companion Guard
Tracks Windows console display power state (`GUID_CONSOLE_DISPLAY_STATE`: On / Off / Dimmed)
so Phone Companion interactions never wake a sleeping PC monitor unless the user disables
`keep_screen_asleep` or physically wakes the computer.
"""

from __future__ import annotations

import ctypes
import os
import sys
import threading
import time
from ctypes import wintypes
from typing import Any, Callable, List, Optional

from core.logger import get_logger

logger = get_logger("DisplayPower")

WM_POWERBROADCAST = 0x0218
PBT_APMRESUMESUSPEND = 0x0007
PBT_APMRESUMEAUTOMATIC = 0x0012
PBT_POWERSETTINGCHANGE = 0x8013
DEVICE_NOTIFY_WINDOW_HANDLE = 0x00000000
HWND_MESSAGE = -3
WM_CLOSE = 0x0010
WM_DESTROY = 0x0002

POWER_REQUEST_CONTEXT_VERSION = 0
POWER_REQUEST_CONTEXT_SIMPLE_STRING = 0x00000001
POWER_REQUEST_SYSTEM_REQUIRED = 1
POWER_REQUEST_EXECUTION_REQUIRED = 3

if sys.platform == "win32":
    class GUID(ctypes.Structure):
        _fields_ = [
            ("Data1", wintypes.DWORD),
            ("Data2", wintypes.WORD),
            ("Data3", wintypes.WORD),
            ("Data4", ctypes.c_ubyte * 8),
        ]

    # GUID_CONSOLE_DISPLAY_STATE: {6FE69556-704A-47A0-8F24-C28D936FDA47}
    GUID_CONSOLE_DISPLAY_STATE = GUID(
        0x6FE69556,
        0x704A,
        0x47A0,
        (ctypes.c_ubyte * 8)(0x8F, 0x24, 0xC2, 0x8D, 0x93, 0x6F, 0xDA, 0x47),
    )

    class POWERBROADCAST_SETTING(ctypes.Structure):
        _fields_ = [
            ("PowerSetting", GUID),
            ("DataLength", wintypes.DWORD),
            ("Data", ctypes.c_ubyte * 4),
        ]

    class POWER_REASON_CONTEXT(ctypes.Structure):
        _fields_ = [
            ("Version", wintypes.ULONG),
            ("Flags", wintypes.DWORD),
            ("SimpleReasonString", wintypes.LPWSTR),
        ]
else:
    GUID = None
    GUID_CONSOLE_DISPLAY_STATE = None
    POWERBROADCAST_SETTING = None
    POWER_REASON_CONTEXT = None


_STATE_MAP = {
    0: "off",
    1: "on",
    2: "dimmed",
}


class DisplayPowerMonitor:
    """Thread-safe monitor of console display sleep state + Phone Companion headless suppression."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._display_state: str = "on"
        self._keep_screen_asleep: bool = True
        self._companion_active_until: float = 0.0
        self._on_display_on_callbacks: List[Callable[[], None]] = []
        self._on_system_resume_callbacks: List[Callable[[], None]] = []
        self._system_keep_awake_requested: bool = False
        self._power_request_handle: int = 0
        self._power_request_types_active: List[int] = []
        self._thread: Optional[threading.Thread] = None
        self._stop_event = threading.Event()
        self._hwnd: int = 0
        self._notify_handle: int = 0
        self._wndproc_ref: Any = None

    def register_on_display_on(self, callback: Callable[[], None]) -> None:
        """Registers a callback invoked whenever the monitor transitions from 'off' to 'on'."""
        if not callable(callback):
            return
        with self._lock:
            if callback not in self._on_display_on_callbacks:
                self._on_display_on_callbacks.append(callback)

    def register_on_system_resume(self, callback: Callable[[], None]) -> None:
        """Registers a callback invoked when Windows resumes from sleep/standby."""
        if not callable(callback):
            return
        with self._lock:
            if callback not in self._on_system_resume_callbacks:
                self._on_system_resume_callbacks.append(callback)

    def _handle_system_resume(self) -> None:
        logger.info("[DISPLAY_POWER] System resumed from sleep")
        with self._lock:
            callbacks = list(self._on_system_resume_callbacks)
        for cb in callbacks:
            try:
                cb()
            except Exception as exc:
                logger.debug("[DISPLAY_POWER] on_system_resume callback error: %s", exc)

    def set_system_keep_awake(
        self,
        enabled: bool,
        reason: str = "Soleneth Companion Deck (screen stays asleep)",
    ) -> bool:
        """Requests OS execution/system keep-awake without ever preventing the monitor from sleeping."""
        with self._lock:
            self._system_keep_awake_requested = bool(enabled)
            if self._system_keep_awake_requested:
                self._acquire_os_power_request(reason)
            else:
                self._release_os_power_request()
            return self._system_keep_awake_requested

    def is_system_keep_awake(self) -> bool:
        with self._lock:
            return self._system_keep_awake_requested

    def _acquire_os_power_request(self, reason: str) -> bool:
        if sys.platform != "win32" or POWER_REASON_CONTEXT is None:
            return False
        if os.environ.get("SOLENETH_TESTING") == "1" or "unittest" in sys.modules:
            return False
        with self._lock:
            if self._power_request_handle:
                return True
            try:
                kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
                kernel32.PowerCreateRequest.argtypes = [ctypes.POINTER(POWER_REASON_CONTEXT)]
                kernel32.PowerCreateRequest.restype = wintypes.HANDLE
                kernel32.PowerSetRequest.argtypes = [wintypes.HANDLE, ctypes.c_int]
                kernel32.PowerSetRequest.restype = wintypes.BOOL
                kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
                kernel32.CloseHandle.restype = wintypes.BOOL

                ctx = POWER_REASON_CONTEXT()
                ctx.Version = POWER_REQUEST_CONTEXT_VERSION
                ctx.Flags = POWER_REQUEST_CONTEXT_SIMPLE_STRING
                ctx.SimpleReasonString = str(reason or "Soleneth Companion Deck")
                handle = kernel32.PowerCreateRequest(ctypes.byref(ctx))
                if not handle or int(handle) in (-1, 0):
                    return False

                active_types: List[int] = []
                for req_type in (POWER_REQUEST_EXECUTION_REQUIRED, POWER_REQUEST_SYSTEM_REQUIRED):
                    try:
                        if kernel32.PowerSetRequest(wintypes.HANDLE(handle), req_type):
                            active_types.append(req_type)
                    except Exception:
                        pass

                if not active_types:
                    try:
                        kernel32.CloseHandle(wintypes.HANDLE(handle))
                    except Exception:
                        pass
                    return False

                self._power_request_handle = int(handle)
                self._power_request_types_active = active_types
                logger.info(
                    "[DISPLAY_POWER] Acquired OS system-awake power request (types=%s; display still allowed to sleep)",
                    active_types,
                )
                return True
            except Exception as exc:
                logger.debug("[DISPLAY_POWER] Failed acquiring OS power request: %s", exc)
                return False

    def _release_os_power_request(self) -> None:
        with self._lock:
            handle = self._power_request_handle
            active_types = list(self._power_request_types_active)
            self._power_request_handle = 0
            self._power_request_types_active = []
        if not handle or sys.platform != "win32":
            return
        try:
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.PowerClearRequest.argtypes = [wintypes.HANDLE, ctypes.c_int]
            kernel32.PowerClearRequest.restype = wintypes.BOOL
            kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
            kernel32.CloseHandle.restype = wintypes.BOOL
            for req_type in active_types:
                try:
                    kernel32.PowerClearRequest(wintypes.HANDLE(handle), req_type)
                except Exception:
                    pass
            kernel32.CloseHandle(wintypes.HANDLE(handle))
            logger.info("[DISPLAY_POWER] Released OS system-awake power request")
        except Exception as exc:
            logger.debug("[DISPLAY_POWER] Failed releasing OS power request: %s", exc)

    def get_display_state(self) -> str:
        with self._lock:
            return self._display_state

    def is_display_off(self) -> bool:
        with self._lock:
            return self._display_state == "off"

    def set_keep_screen_asleep(self, enabled: bool) -> None:
        with self._lock:
            self._keep_screen_asleep = bool(enabled)

    def is_keep_screen_asleep(self) -> bool:
        with self._lock:
            return self._keep_screen_asleep

    def mark_companion_activity(self, ttl_sec: float = 30.0) -> None:
        """Marks an active Phone Companion turn window so desktop-wake actions are guarded."""
        ttl = max(0.0, float(ttl_sec or 0.0))
        deadline = time.monotonic() + ttl
        with self._lock:
            if deadline > self._companion_active_until:
                self._companion_active_until = deadline

    def is_companion_turn_active(self) -> bool:
        with self._lock:
            return time.monotonic() < self._companion_active_until

    def should_suppress_desktop_wake(self, require_companion_turn: bool = True) -> bool:
        """
        Returns True when desktop-waking calls (ShowWindow, SendInput, focus_window, HDMI audio)
        should be suppressed because the PC display is off and Headless Companion mode is enabled.
        """
        with self._lock:
            if not self._keep_screen_asleep:
                return False
            if self._display_state != "off":
                return False
            if require_companion_turn and time.monotonic() >= self._companion_active_until:
                return False
            return True

    def _handle_power_setting_value(self, val: int) -> str:
        new_state = _STATE_MAP.get(int(val), "on")
        callbacks_to_run: List[Callable[[], None]] = []
        with self._lock:
            prev_state = self._display_state
            self._display_state = new_state
            if prev_state != new_state:
                logger.info("[DISPLAY_POWER] Display state changed: %s -> %s", prev_state, new_state)
            if prev_state == "off" and new_state == "on":
                logger.info("[DISPLAY_POWER] Display woke (ON)")
                callbacks_to_run = list(self._on_display_on_callbacks)

        for cb in callbacks_to_run:
            try:
                cb()
            except Exception as exc:
                logger.debug("[DISPLAY_POWER] on_display_on callback error: %s", exc)
        return new_state

    def set_display_state_for_test(self, state: str) -> str:
        """Deterministic helper for unit tests."""
        clean = str(state or "on").strip().lower()
        inv = {"off": 0, "on": 1, "dimmed": 2}
        return self._handle_power_setting_value(inv.get(clean, 1))

    def reset_for_test(self) -> None:
        """Resets monitor state between unit tests."""
        with self._lock:
            self._display_state = "on"
            self._keep_screen_asleep = True
            self._companion_active_until = 0.0
            self._on_display_on_callbacks.clear()
            self._on_system_resume_callbacks.clear()
            self._system_keep_awake_requested = False
        self._release_os_power_request()

    def start(self) -> bool:
        """Starts the hidden Win32 message-only window listener for GUID_CONSOLE_DISPLAY_STATE."""
        if sys.platform != "win32":
            return False
        if os.environ.get("SOLENETH_TESTING") == "1" or "unittest" in sys.modules:
            return False
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return True
            self._stop_event.clear()
            self._thread = threading.Thread(
                target=self._run_message_loop,
                name="Soleneth-DisplayPowerMonitor",
                daemon=True,
            )
            self._thread.start()
            return True

    def stop(self) -> None:
        """Stops the hidden Win32 message-only window listener cleanly."""
        self._stop_event.set()
        self._release_os_power_request()
        hwnd = 0
        with self._lock:
            hwnd = self._hwnd
        if sys.platform == "win32" and hwnd:
            try:
                user32 = ctypes.WinDLL("user32", use_last_error=True)
                user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
                user32.PostMessageW.restype = wintypes.BOOL
                user32.PostMessageW(wintypes.HWND(hwnd), WM_CLOSE, 0, 0)
            except Exception:
                pass
        thr = self._thread
        if thr is not None and thr.is_alive() and thr is not threading.current_thread():
            try:
                thr.join(timeout=1.5)
            except Exception:
                pass
        with self._lock:
            self._thread = None
            self._hwnd = 0
            self._notify_handle = 0

    def _run_message_loop(self) -> None:
        if sys.platform != "win32" or GUID_CONSOLE_DISPLAY_STATE is None or POWERBROADCAST_SETTING is None:
            return

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

        LRESULT = ctypes.c_ssize_t
        WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)

        class WNDCLASSEXW(ctypes.Structure):
            _fields_ = [
                ("cbSize", wintypes.UINT),
                ("style", wintypes.UINT),
                ("lpfnWndProc", WNDPROC),
                ("cbClsExtra", ctypes.c_int),
                ("cbWndExtra", ctypes.c_int),
                ("hInstance", wintypes.HINSTANCE),
                ("hIcon", wintypes.HICON),
                ("hCursor", wintypes.HANDLE),
                ("hbrBackground", wintypes.HBRUSH),
                ("lpszMenuName", wintypes.LPCWSTR),
                ("lpszClassName", wintypes.LPCWSTR),
                ("hIconSm", wintypes.HICON),
            ]

        kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
        kernel32.GetModuleHandleW.restype = wintypes.HMODULE

        user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        user32.DefWindowProcW.restype = LRESULT
        user32.RegisterClassExW.argtypes = [ctypes.POINTER(WNDCLASSEXW)]
        user32.RegisterClassExW.restype = wintypes.ATOM
        user32.UnregisterClassW.argtypes = [wintypes.LPCWSTR, wintypes.HINSTANCE]
        user32.UnregisterClassW.restype = wintypes.BOOL
        user32.CreateWindowExW.argtypes = [
            wintypes.DWORD,
            wintypes.LPCWSTR,
            wintypes.LPCWSTR,
            wintypes.DWORD,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            wintypes.HWND,
            wintypes.HMENU,
            wintypes.HINSTANCE,
            wintypes.LPVOID,
        ]
        user32.CreateWindowExW.restype = wintypes.HWND
        user32.DestroyWindow.argtypes = [wintypes.HWND]
        user32.DestroyWindow.restype = wintypes.BOOL
        user32.PostQuitMessage.argtypes = [ctypes.c_int]
        user32.PostQuitMessage.restype = None
        user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
        user32.GetMessageW.restype = wintypes.BOOL
        user32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
        user32.TranslateMessage.restype = wintypes.BOOL
        user32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
        user32.DispatchMessageW.restype = LRESULT
        user32.RegisterPowerSettingNotification.argtypes = [
            wintypes.HANDLE,
            ctypes.POINTER(GUID),
            wintypes.DWORD,
        ]
        user32.RegisterPowerSettingNotification.restype = wintypes.HANDLE
        user32.UnregisterPowerSettingNotification.argtypes = [wintypes.HANDLE]
        user32.UnregisterPowerSettingNotification.restype = wintypes.BOOL

        guid_bytes = bytes(GUID_CONSOLE_DISPLAY_STATE)

        def _wnd_proc(hwnd, msg, wparam, lparam):
            if msg == WM_POWERBROADCAST and int(wparam) in (PBT_APMRESUMEAUTOMATIC, PBT_APMRESUMESUSPEND):
                self._handle_system_resume()
                return 1
            if msg == WM_POWERBROADCAST and int(wparam) == PBT_POWERSETTINGCHANGE and lparam:
                try:
                    pbs = ctypes.cast(lparam, ctypes.POINTER(POWERBROADCAST_SETTING)).contents
                    if bytes(pbs.PowerSetting) == guid_bytes and pbs.DataLength >= 4:
                        val = int.from_bytes(bytes(pbs.Data[:4]), "little", signed=False)
                        self._handle_power_setting_value(val)
                except Exception as exc:
                    logger.debug("[DISPLAY_POWER] Failed parsing POWERBROADCAST_SETTING: %s", exc)
                return 1
            if msg == WM_CLOSE:
                try:
                    user32.DestroyWindow(hwnd)
                except Exception:
                    pass
                return 0
            if msg == WM_DESTROY:
                try:
                    user32.PostQuitMessage(0)
                except Exception:
                    pass
                return 0
            return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

        wndproc_cb = WNDPROC(_wnd_proc)
        self._wndproc_ref = wndproc_cb
        hinst = kernel32.GetModuleHandleW(None)
        cls_name = f"SolenethDisplayPowerMsg_{os.getpid()}_{threading.get_ident()}"

        wc = WNDCLASSEXW()
        wc.cbSize = ctypes.sizeof(WNDCLASSEXW)
        wc.lpfnWndProc = wndproc_cb
        wc.hInstance = hinst
        wc.lpszClassName = cls_name

        atom = user32.RegisterClassExW(ctypes.byref(wc))
        if not atom:
            logger.debug("[DISPLAY_POWER] RegisterClassExW failed (err=%s)", ctypes.get_last_error())
            return

        hwnd = user32.CreateWindowExW(
            0,
            cls_name,
            "SolenethDisplayPowerMonitor",
            0,
            0,
            0,
            0,
            0,
            wintypes.HWND(HWND_MESSAGE),
            None,
            hinst,
            None,
        )
        if not hwnd:
            logger.debug("[DISPLAY_POWER] CreateWindowExW failed (err=%s)", ctypes.get_last_error())
            try:
                user32.UnregisterClassW(cls_name, hinst)
            except Exception:
                pass
            return

        with self._lock:
            self._hwnd = int(hwnd)

        notify_handle = user32.RegisterPowerSettingNotification(
            wintypes.HANDLE(hwnd),
            ctypes.byref(GUID_CONSOLE_DISPLAY_STATE),
            DEVICE_NOTIFY_WINDOW_HANDLE,
        )
        with self._lock:
            self._notify_handle = int(notify_handle or 0)

        msg = wintypes.MSG()
        try:
            while not self._stop_event.is_set():
                ret = user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
                if ret <= 0:
                    break
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
        finally:
            if notify_handle:
                try:
                    user32.UnregisterPowerSettingNotification(wintypes.HANDLE(notify_handle))
                except Exception:
                    pass
            try:
                user32.UnregisterClassW(cls_name, hinst)
            except Exception:
                pass
            with self._lock:
                self._hwnd = 0
                self._notify_handle = 0


_MONITOR_SINGLETON: Optional[DisplayPowerMonitor] = None
_SINGLETON_LOCK = threading.Lock()


def get_display_power_monitor() -> DisplayPowerMonitor:
    global _MONITOR_SINGLETON
    if _MONITOR_SINGLETON is None:
        with _SINGLETON_LOCK:
            if _MONITOR_SINGLETON is None:
                _MONITOR_SINGLETON = DisplayPowerMonitor()
    return _MONITOR_SINGLETON


def is_display_off() -> bool:
    return get_display_power_monitor().is_display_off()


def is_keep_screen_asleep_enabled() -> bool:
    return get_display_power_monitor().is_keep_screen_asleep()


def set_keep_screen_asleep_enabled(enabled: bool) -> None:
    get_display_power_monitor().set_keep_screen_asleep(enabled)


def mark_companion_activity(ttl_sec: float = 30.0) -> None:
    get_display_power_monitor().mark_companion_activity(ttl_sec=ttl_sec)


def should_suppress_desktop_wake(require_companion_turn: bool = True) -> bool:
    return get_display_power_monitor().should_suppress_desktop_wake(require_companion_turn=require_companion_turn)


def set_system_keep_awake(
    enabled: bool,
    reason: str = "Soleneth Companion Deck (screen stays asleep)",
) -> bool:
    return get_display_power_monitor().set_system_keep_awake(enabled, reason=reason)


def is_system_keep_awake() -> bool:
    return get_display_power_monitor().is_system_keep_awake()
