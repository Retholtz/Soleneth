"""
Soleneth - UI Subsystem: System Tray Manager
Provides system tray integration via pystray with quick actions:
- Restore/Open Soleneth
- Toggle Floating HUD Overlay
- Mute/Unmute Microphone
- Exit Application
"""

import os
import threading
from typing import Callable, Optional
from PIL import Image, ImageDraw
import pystray

from core.paths import resource_path


def create_tray_icon_image(size: int = 64) -> Image.Image:
    """Loads the bundled Soleneth icon or falls back to a procedural orb."""
    icon_path = resource_path("assets", "icon.png")
    if os.path.isfile(icon_path):
        try:
            with Image.open(icon_path) as src:
                return src.convert("RGBA").resize((size, size), Image.Resampling.LANCZOS)
        except Exception:
            pass

    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    # Outer circle background (dark glass)
    draw.ellipse((2, 2, size - 3, size - 3), fill=(18, 22, 32, 240), outline=(0, 210, 255, 200), width=2)

    # Inner glowing cyan orb
    pad = size // 4
    draw.ellipse((pad, pad, size - pad, size - pad), fill=(0, 220, 255, 255))

    # Core white specular center
    core_pad = size // 3
    draw.ellipse((core_pad, core_pad, size - core_pad, size - core_pad), fill=(255, 255, 255, 220))

    return img


class SystemTrayManager:
    """Manages the Windows taskbar notification tray icon and menu."""

    def __init__(
        self,
        on_open_main: Callable[[], None],
        on_toggle_overlay: Callable[[], None],
        on_toggle_mute: Callable[[], None],
        on_set_hud_mode: Optional[Callable[[str], None]] = None,
        on_cycle_hud_mode: Optional[Callable[[], None]] = None,
        on_reset_overlay: Optional[Callable[[], None]] = None,
        on_maximize_main: Optional[Callable[[], None]] = None,
        on_exit: Optional[Callable[[], None]] = None,
        title: str = "Soleneth"
    ):
        self.on_open_main = on_open_main
        self.on_maximize_main = on_maximize_main
        self.on_toggle_overlay = on_toggle_overlay
        self.on_toggle_mute = on_toggle_mute
        self.on_set_hud_mode = on_set_hud_mode
        self.on_cycle_hud_mode = on_cycle_hud_mode
        self.on_reset_overlay = on_reset_overlay
        self.on_exit = on_exit or (lambda: None)
        self.title = title
        self._icon: Optional[pystray.Icon] = None
        self._is_running = False

    def start(self):
        """Initializes and runs the tray icon detached in a background thread."""
        if self._is_running:
            return

        icon_image = create_tray_icon_image()

        def _action_open(icon, item):
            self.on_open_main()

        def _action_maximize(icon, item):
            if self.on_maximize_main:
                self.on_maximize_main()
            else:
                self.on_open_main()

        def _action_toggle_overlay(icon, item):
            self.on_toggle_overlay()

        def _action_reset_overlay(icon, item):
            if self.on_reset_overlay:
                self.on_reset_overlay()

        def _action_mute(icon, item):
            self.on_toggle_mute()

        def _action_exit(icon, item):
            # Running on pystray's own Win32 message-loop thread: stop the icon directly
            # instead of joining a thread that waits for this pump (avoids 1.0s self-deadlock),
            # and dispatch app teardown off the tray thread.
            self._is_running = False
            try:
                icon.stop()
            except Exception:
                pass
            threading.Thread(target=self.on_exit, name="TrayExitWorker", daemon=True).start()

        menu = pystray.Menu(
            pystray.MenuItem("Open Soleneth", _action_open, default=True),
            pystray.MenuItem("Maximize Soleneth", _action_maximize),
            pystray.MenuItem("Toggle Floating Overlay", _action_toggle_overlay),
            pystray.MenuItem("Reset Overlay Position", _action_reset_overlay),
            pystray.MenuItem(
                "HUD Mode",
                pystray.Menu(
                    pystray.MenuItem("Dot Mode (Corner Indicator)", lambda icon, item: self.on_set_hud_mode("dot") if self.on_set_hud_mode else None),
                    pystray.MenuItem("Mini Mode (Pill)", lambda icon, item: self.on_set_hud_mode("mini") if self.on_set_hud_mode else None),
                    pystray.MenuItem("Normal Mode (Card)", lambda icon, item: self.on_set_hud_mode("normal") if self.on_set_hud_mode else None),
                    pystray.MenuItem("Max Mode (Transcript)", lambda icon, item: self.on_set_hud_mode("max") if self.on_set_hud_mode else None),
                    pystray.MenuItem("Media Mode (Player / Hub)", lambda icon, item: self.on_set_hud_mode("media") if self.on_set_hud_mode else None),
                    pystray.Menu.SEPARATOR,
                    pystray.MenuItem("Cycle HUD Mode (Ctrl+Space)", lambda icon, item: self.on_cycle_hud_mode() if self.on_cycle_hud_mode else None),
                )
            ),
            pystray.MenuItem("Mute Microphone", _action_mute),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Exit", _action_exit)
        )

        self._icon = pystray.Icon(
            name="soleneth",
            icon=icon_image,
            title=self.title,
            menu=menu
        )

        self._is_running = True
        self._icon.run_detached()

    def stop(self):
        """Removes the icon from the system tray safely without blocking shutdown."""
        if self._icon and self._is_running:
            self._is_running = False
            try:
                def _do_stop():
                    try:
                        self._icon.stop()
                    except Exception:
                        pass

                t = threading.Thread(target=_do_stop, daemon=True)
                t.start()
                t.join(timeout=1.0)
            except Exception:
                pass

