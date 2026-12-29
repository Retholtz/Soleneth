"""
Tests for Dot HUD Mode, Dot Size/Corner/Monitor positioning, 5 Custom HUD Status Colors,
and Per-Game HUD Preference ('default', 'none', 'dot', 'mini', 'normal', 'max').
"""

import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import MagicMock

from core.config_manager import sync_config_schema
from core.game_manager import GameManager
from ui.dot_overlay import (
    DEFAULT_HUD_OPACITY,
    DEFAULT_HUD_STATUS_COLORS,
    DotOverlayWindow,
    normalize_dot_position,
    normalize_dot_size,
    normalize_hud_opacity,
    render_dot_bgra,
    resolve_dot_position,
    resolve_status_color,
    sanitize_hud_colors,
)

from tests._helpers import REPO_ROOT


class TestDotOverlayGeometryAndRendering(unittest.TestCase):
    def test_colors_sanitization_and_buckets(self):
        self.assertEqual(
            set(DEFAULT_HUD_STATUS_COLORS.keys()),
            {"standby", "listening", "thinking", "executing", "speaking"},
        )
        custom = sanitize_hud_colors({
            "standby": "#112233",
            "listening": "#00ff00",
            "thinking": "not-a-hex",
            "executing": "#ffaa00",
            "speaking": "#abcdef",
        })
        self.assertEqual(custom["standby"], "#112233")
        self.assertEqual(custom["listening"], "#00ff00")
        self.assertEqual(custom["thinking"], DEFAULT_HUD_STATUS_COLORS["thinking"])
        self.assertEqual(custom["executing"], "#ffaa00")
        self.assertEqual(custom["speaking"], "#abcdef")

        self.assertEqual(resolve_status_color("idle", custom), "#112233")
        self.assertEqual(resolve_status_color("hearing", custom), "#00ff00")
        self.assertEqual(resolve_status_color("executing", custom), "#ffaa00")
        self.assertEqual(resolve_status_color("speaking", custom), "#abcdef")
        self.assertEqual(resolve_status_color("error", custom), "#ef476f")

    def test_dot_size_clamping_and_multi_monitor_corners(self):
        self.assertEqual(normalize_dot_size(4), 12)
        self.assertEqual(normalize_dot_size(120), 48)
        self.assertEqual(normalize_dot_size(24), 24)
        self.assertEqual(normalize_dot_position("upper_left"), "top_left")
        self.assertEqual(normalize_dot_position("lower_right"), "bottom_right")

        monitors = [
            {"left": 0, "top": 0, "right": 2560, "bottom": 1400, "is_primary": True},
            {"left": 2560, "top": 0, "right": 4480, "bottom": 1040, "is_primary": False},
        ]
        # Primary top_left
        self.assertEqual(resolve_dot_position("top_left", "1", 40, monitors=monitors, margin=16), (16, 16))
        # Monitor 2 bottom_right
        self.assertEqual(
            resolve_dot_position("bottom_right", "2", 40, monitors=monitors, margin=16),
            (4480 - 40 - 16, 1040 - 40 - 16),
        )
        # Auto monitor follows active game window on Monitor 2
        self.assertEqual(
            resolve_dot_position(
                "top_right",
                "auto",
                40,
                monitors=monitors,
                active_window_rect=(2600, 50, 4400, 1000),
                margin=16,
            ),
            (4480 - 40 - 16, 16),
        )

    def test_render_dot_bgra_transparent_corners_and_opaque_core(self):
        bgra, canvas = render_dot_bgra(22, "#00d2ff", is_standby=False, pulse_phase=0.5)
        self.assertGreater(canvas, 22)
        self.assertEqual(len(bgra), canvas * canvas * 4)
        # Top-left corner pixel must be fully transparent (zero dark box!)
        self.assertEqual(bgra[3], 0)
        # Center pixel must be nearly opaque and cyan-tinted (B > 200, G > 180)
        mid = canvas // 2
        idx = (mid * canvas + mid) * 4
        b, g, r, a = bgra[idx], bgra[idx + 1], bgra[idx + 2], bgra[idx + 3]
        self.assertGreater(a, 240)
        self.assertGreater(b, 200)
        self.assertGreater(g, 180)

    def test_normalize_hud_opacity_clamping_and_defaults(self):
        self.assertEqual(DEFAULT_HUD_OPACITY, 1.0)
        self.assertEqual(normalize_hud_opacity(None), 1.0)
        self.assertEqual(normalize_hud_opacity("invalid"), 1.0)
        self.assertEqual(normalize_hud_opacity(float("nan")), 1.0)
        self.assertEqual(normalize_hud_opacity(float("inf")), 1.0)
        self.assertEqual(normalize_hud_opacity(float("-inf")), 1.0)
        self.assertEqual(normalize_hud_opacity(0.05), 0.20)
        self.assertEqual(normalize_hud_opacity(0.19), 0.20)
        self.assertEqual(normalize_hud_opacity(1.5), 1.00)
        self.assertEqual(normalize_hud_opacity(0.64), 0.64)
        self.assertEqual(normalize_hud_opacity("0.72"), 0.72)


class TestConfigAndGameHudPreference(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.profiles_path = os.path.join(self._tmp.name, "games_profiles.json")
        self.gm = GameManager(profiles_path=self.profiles_path)
        self.gm.add_game("Elite Dangerous", "EliteDangerous64.exe")

    def tearDown(self):
        if getattr(self, "gm", None) and hasattr(self.gm, "close"):
            self.gm.close()
        self._tmp.cleanup()

    def test_config_schema_defaults_and_dot_mode(self):
        cfg = {"ui": {"hud_mode": "dot", "dot_size": 30, "dot_position": "bottom_left", "dot_monitor": "2"}}
        synced = sync_config_schema(cfg)
        self.assertEqual(synced["ui"]["hud_mode"], "dot")
        self.assertEqual(synced["ui"]["dot_size"], 30)
        self.assertEqual(synced["ui"]["dot_position"], "bottom_left")
        self.assertEqual(synced["ui"]["dot_monitor"], "2")
        self.assertEqual(synced["ui"]["hud_opacity"], 1.0)
        self.assertEqual(synced["ui"]["hud_colors"], DEFAULT_HUD_STATUS_COLORS)

        synced_custom = sync_config_schema({"ui": {"hud_opacity": 0.05}})
        self.assertEqual(synced_custom["ui"]["hud_opacity"], 0.20)
        synced_mid = sync_config_schema({"ui": {"hud_opacity": 0.68}})
        self.assertEqual(synced_mid["ui"]["hud_opacity"], 0.68)

        from core.sync_service import PORTABLE_NESTED_ALLOWLIST
        self.assertIn("hud_opacity", PORTABLE_NESTED_ALLOWLIST["ui"])

    def test_game_manager_hud_preference_crud(self):
        self.assertEqual(self.gm.get_hud_preference("elite_dangerous"), "default")
        for pref in ("none", "dot", "mini", "normal", "max", "default"):
            res = self.gm.set_hud_preference("elite_dangerous", pref)
            self.assertTrue(res["success"])
            self.assertEqual(self.gm.get_hud_preference("elite_dangerous"), pref)
        bad = self.gm.set_hud_preference("elite_dangerous", "invalid_tier")
        self.assertFalse(bad["success"])

    def test_gui_bridge_dot_cycle_and_per_game_override_restore(self):
        from core.gui_bridge import GuiBridge

        os.environ["SOLENETH_TESTING"] = "1"
        bridge = GuiBridge.__new__(GuiBridge)
        bridge._config_lock = threading.Lock()
        bridge._config = sync_config_schema({"ui": {"hud_mode": "normal", "floating_overlay": "always"}})
        bridge._config_path = os.path.join(self._tmp.name, "config.json")
        bridge._current_hud_mode = "normal"
        bridge._overlay_visible = True
        bridge._overlay_window = MagicMock()
        bridge._hud_bridge = MagicMock()
        bridge._dot_overlay = None
        bridge._engine = None
        bridge.game_mgr = self.gm
        bridge._is_shutting_down = False
        bridge.on_hud_mode_changed = MagicMock()
        bridge._on_engine_event = MagicMock()
        bridge.get_raw_config = lambda: bridge._config

        # Cycle order: normal -> max -> dot -> mini -> normal
        self.assertEqual(bridge.cycle_hud_mode(), "max")
        self.assertEqual(bridge.cycle_hud_mode(), "dot")
        bridge._hud_bridge.set_mode.assert_called_with("dot")
        self.assertEqual(bridge.cycle_hud_mode(), "mini")
        bridge._hud_bridge.set_mode.assert_called_with("mini")
        self.assertEqual(bridge.cycle_hud_mode(), "normal")

        # Per-game HUD preference: 'dot' while running -> restores 'normal' when game closes
        self.gm.set_hud_preference("elite_dangerous", "dot")
        bridge._apply_game_hud_preference("elite_dangerous", is_running=True)
        self.assertEqual(bridge._current_hud_mode, "dot")
        bridge._hud_bridge.set_mode.assert_called_with("dot")
        # Global saved config hud_mode must NOT have been overwritten by the temporary game override
        self.assertEqual(bridge._config["ui"]["hud_mode"], "normal")

        bridge._apply_game_hud_preference("elite_dangerous", is_running=False)
        self.assertEqual(bridge._current_hud_mode, "normal")
        self.assertTrue(bridge._overlay_visible)

        # Per-game HUD preference: 'none' hides overlay while running -> restores when game exits
        self.gm.set_hud_preference("elite_dangerous", "none")
        bridge._apply_game_hud_preference("elite_dangerous", is_running=True)
        self.assertFalse(bridge._overlay_visible)
        bridge._apply_game_hud_preference("elite_dangerous", is_running=False)
        self.assertTrue(bridge._overlay_visible)

    def test_startup_dot_mode_does_not_call_hide_on_unshown_pywebview_window(self):
        from core.gui_bridge import GuiBridge
        from types import SimpleNamespace

        os.environ["SOLENETH_TESTING"] = "1"
        unshown_ev = threading.Event()  # NOT set -> mimics hidden=True pywebview window at startup!
        unloaded_ev = threading.Event()
        unshown_overlay = MagicMock()
        unshown_overlay.native = MagicMock()
        unshown_overlay.events = SimpleNamespace(shown=unshown_ev, loaded=unloaded_ev)
        unshown_overlay.hide.side_effect = AssertionError("Must never call hide() on an unshown pywebview window!")
        unshown_overlay.evaluate_js.side_effect = AssertionError("Must never call evaluate_js() on an unshown/unloaded overlay!")

        bridge = GuiBridge.__new__(GuiBridge)
        bridge._config_lock = threading.RLock()
        bridge._config = sync_config_schema({"ui": {"hud_mode": "dot", "floating_overlay": "always"}})
        bridge._config_path = os.path.join(self._tmp.name, "config.json")
        bridge._current_hud_mode = "dot"
        bridge._overlay_visible = False
        bridge._overlay_window = unshown_overlay
        bridge._hud_bridge = MagicMock()
        bridge._dot_overlay = None
        bridge._engine = None
        bridge.game_mgr = self.gm
        bridge._is_shutting_down = False
        bridge._js_lock = threading.Lock()
        bridge._on_engine_event = MagicMock()
        bridge.get_raw_config = lambda: bridge._config

        # Startup applyWindowsTheme() calls set_overlay_theme() before overlay is shown — must not deadlock!
        theme_res = bridge.set_overlay_theme("dark")
        self.assertTrue(theme_res["success"])
        unshown_overlay.evaluate_js.assert_not_called()

        # hide_overlay() before shown must NOT call overlay.hide()
        bridge.hide_overlay()
        unshown_overlay.hide.assert_not_called()

        # show_overlay() in dot mode displays the circular WinForms Dot without flashing/hiding unshown WebView2 overlay
        res = bridge.show_overlay()
        self.assertTrue(res["success"])
        self.assertTrue(bridge._overlay_visible)
        unshown_overlay.show.assert_not_called()
        unshown_overlay.hide.assert_not_called()
        bridge._hud_bridge.set_mode.assert_called_with("dot")

    def test_frontend_hooks_present(self):
        html = (REPO_ROOT / "ui" / "static" / "index.html").read_text(encoding="utf-8")
        overlay = (REPO_ROOT / "ui" / "static" / "overlay.html").read_text(encoding="utf-8")
        app_js = (REPO_ROOT / "ui" / "static" / "app.js").read_text(encoding="utf-8")
        games_js = (REPO_ROOT / "ui" / "static" / "games_tab.js").read_text(encoding="utf-8")

        for el_id in (
            "dotPositionSelect",
            "dotMonitorSelect",
            "dotSizeSlider",
            "desktopHudOpacitySlider",
            "desktopHudOpacityVal",
            "hudColorStandby",
            "hudColorListening",
            "hudColorThinking",
            "hudColorExecuting",
            "hudColorSpeaking",
            "btnResetHudColors",
            "select-game-hud-pref",
        ):
            self.assertIn(el_id, html, f"Missing element id '{el_id}' in index.html")

        # Dot Indicator Size and Desktop HUD Opacity share the same 2-column .form-grid row
        dot_marker = html.index('for="dotSizeSlider"')
        dot_group_start = html.rindex('<div class="form-group', 0, dot_marker)
        dot_group_tag = html[dot_group_start:html.index('>', dot_group_start) + 1]
        self.assertNotIn("full", dot_group_tag, "Dot Indicator Size must not use 'full' so Desktop HUD Opacity shares its row")

        self.assertIn("applyCustomStatusColors", overlay)
        self.assertIn("modeDotBtn", overlay)
        self.assertIn("preview_hud_settings", app_js)
        self.assertIn("hud_opacity", app_js)
        self.assertIn("set_game_hud_preference", games_js)

    def test_apply_hud_window_opacity_and_bridge_wiring(self):
        from unittest.mock import patch
        from core.gui_bridge import GuiBridge
        from ui.hud_window import HUDBridge, apply_hud_window_opacity

        GWL_EXSTYLE = -20
        WS_EX_LAYERED = 0x00080000
        LWA_ALPHA = 0x00000002

        fake_win = MagicMock()
        fake_u32 = MagicMock()

        # 0.50 adds WS_EX_LAYERED and calls SetLayeredWindowAttributes(hwnd, 0, 128, LWA_ALPHA)
        with patch("ui.hud_window.sys.platform", "win32"), \
             patch("ui.hud_window._get_overlay_hwnd", return_value=777), \
             patch("ui.hud_window._get_user32", return_value=fake_u32), \
             patch("ui.hud_window._get_win_exstyle", return_value=0x00000080), \
             patch("ui.hud_window._set_win_exstyle") as mock_set_style:
            self.assertTrue(apply_hud_window_opacity(fake_win, 0.5))
            mock_set_style.assert_called_once_with(fake_u32, 777, GWL_EXSTYLE, 0x00000080 | WS_EX_LAYERED)
            fake_u32.SetLayeredWindowAttributes.assert_called_once_with(777, 0, 128, LWA_ALPHA)

        # 1.00 when WS_EX_LAYERED is set resets alpha to 255 and removes WS_EX_LAYERED
        fake_u32.reset_mock()
        with patch("ui.hud_window.sys.platform", "win32"), \
             patch("ui.hud_window._get_overlay_hwnd", return_value=777), \
             patch("ui.hud_window._get_user32", return_value=fake_u32), \
             patch("ui.hud_window._get_win_exstyle", return_value=0x00000080 | WS_EX_LAYERED), \
             patch("ui.hud_window._set_win_exstyle") as mock_set_style:
            self.assertTrue(apply_hud_window_opacity(fake_win, 1.0))
            fake_u32.SetLayeredWindowAttributes.assert_called_once_with(777, 0, 255, LWA_ALPHA)
            mock_set_style.assert_called_once_with(fake_u32, 777, GWL_EXSTYLE, 0x00000080)

        # 1.00 when WS_EX_LAYERED is absent does not modify exstyle
        fake_u32.reset_mock()
        with patch("ui.hud_window.sys.platform", "win32"), \
             patch("ui.hud_window._get_overlay_hwnd", return_value=777), \
             patch("ui.hud_window._get_user32", return_value=fake_u32), \
             patch("ui.hud_window._get_win_exstyle", return_value=0x00000080), \
             patch("ui.hud_window._set_win_exstyle") as mock_set_style:
            self.assertTrue(apply_hud_window_opacity(fake_win, 1.0))
            mock_set_style.assert_not_called()
            fake_u32.SetLayeredWindowAttributes.assert_not_called()

        # HUDBridge.get_overlay_config + apply_hud_opacity
        bridge_mock = MagicMock()
        bridge_mock.get_raw_config.return_value = {"ui": {"hud_opacity": 0.72}}
        hud_b = HUDBridge(fake_win, bridge_mock)
        self.assertEqual(hud_b.get_overlay_config()["hud_opacity"], 0.72)

        with patch("ui.hud_window.apply_hud_window_opacity") as mock_apply:
            res = hud_b.apply_hud_opacity(0.6)
            self.assertEqual(res, {"success": True, "hud_opacity": 0.6})
            mock_apply.assert_called_once_with(fake_win, 0.6)

        # GuiBridge.preview_hud_settings dispatches hud_opacity to hud_bridge.apply_hud_opacity
        gb = GuiBridge.__new__(GuiBridge)
        gb._config_lock = threading.Lock()
        gb._config = sync_config_schema({"ui": {"hud_opacity": 1.0}})
        gb._config_path = None
        gb._hud_bridge = MagicMock()
        gb._overlay_visible = True
        gb._current_hud_mode = "normal"
        gb._on_engine_event = MagicMock()
        gb.get_raw_config = lambda: gb._config
        prev_res = gb.preview_hud_settings({"hud_opacity": 0.6})
        self.assertTrue(prev_res["success"])
        gb._hud_bridge.apply_hud_opacity.assert_called_once_with(0.6)

    def test_no_activate_show_and_resize_prevent_focus_loss(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        from ui.hud_window import HUDBridge, show_overlay_no_activate

        fake_u32 = MagicMock()
        fake_win = MagicMock()
        fake_win.events = SimpleNamespace(shown=threading.Event(), loaded=threading.Event())
        fake_win.events.shown.set()
        fake_win.events.loaded.set()

        # Case 1: Already visible HWND (e.g. Mini -> Normal -> Max) must NOT call window.show()
        fake_u32.IsWindowVisible.return_value = True
        with patch("ui.hud_window.sys.platform", "win32"), \
             patch("ui.hud_window._get_overlay_hwnd", return_value=12345), \
             patch("ui.hud_window._get_user32", return_value=fake_u32):
            self.assertTrue(show_overlay_no_activate(fake_win, "normal"))
            fake_win.show.assert_not_called()
            self.assertTrue(fake_u32.SetWindowPos.called)

        # Case 2: Previously shown then hidden HWND (e.g. Dot -> Mini/Normal) uses SW_SHOWNOACTIVATE
        fake_u32.reset_mock()
        fake_u32.IsWindowVisible.return_value = False
        with patch("ui.hud_window.sys.platform", "win32"), \
             patch("ui.hud_window._get_overlay_hwnd", return_value=12345), \
             patch("ui.hud_window._get_user32", return_value=fake_u32):
            self.assertTrue(show_overlay_no_activate(fake_win, "max"))
            fake_win.show.assert_not_called()
            fake_u32.ShowWindow.assert_called_once_with(12345, 4)  # SW_SHOWNOACTIVATE == 4

        # Case 3: HUDBridge.set_mode('normal'/'max') uses atomic set_overlay_bounds_physical instead of window.resize()
        bridge_mock = MagicMock()
        bridge_mock.get_raw_config.return_value = {"ui": {}}
        bridge_mock.get_overlay_position.return_value = (100, 100)
        hud_b = HUDBridge(fake_win, bridge_mock)
        with patch("ui.hud_window.sys.platform", "win32"), \
             patch("ui.hud_window._get_overlay_hwnd", return_value=12345), \
             patch("ui.hud_window.set_overlay_bounds_physical") as mock_bounds, \
             patch("ui.hud_window.apply_hud_window_shape"):
            hud_b.set_mode("normal")
            hud_b.set_mode("max")
            fake_win.resize.assert_not_called()
            self.assertEqual(mock_bounds.call_count, 2)


if __name__ == "__main__":
    unittest.main()
