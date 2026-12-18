"""
Unit tests for HUD Overlay Window movement/clamping, Model Endpoints dropdowns,
and frontend JavaScript asset integrity.
"""

import os
import unittest
from unittest.mock import MagicMock, patch
from ui.hud_window import get_monitor_work_areas, clamp_window_position, HUDBridge, HudWindow


class TestHUDOverlayAndEndpoints(unittest.TestCase):

    def test_get_monitor_work_areas_structure(self):
        """Verifies get_monitor_work_areas returns valid logical geometry."""
        work_areas = get_monitor_work_areas()
        self.assertIsInstance(work_areas, list)
        self.assertGreater(len(work_areas), 0)
        for mon in work_areas:
            self.assertIn("left", mon)
            self.assertIn("top", mon)
            self.assertIn("right", mon)
            self.assertIn("bottom", mon)
            self.assertIn("is_primary", mon)
            self.assertGreater(mon["right"], mon["left"])
            self.assertGreater(mon["bottom"], mon["top"])
            self.assertIsInstance(mon["left"], int)
            self.assertIsInstance(mon["right"], int)

    def test_clamp_window_position_default(self):
        """None coordinates should snap to the top-right corner of the primary display."""
        work_areas = get_monitor_work_areas()
        primary = next((m for m in work_areas if m["is_primary"]), work_areas[0])

        cx, cy = clamp_window_position(None, None, width=440, height=180, margin=16)
        expected_x = primary["right"] - 440 - 24
        expected_y = primary["top"] + 24
        self.assertEqual(cx, int(expected_x))
        self.assertEqual(cy, int(expected_y))

    def test_clamp_window_position_out_of_bounds(self):
        """Coordinates pushed far beyond the display edges must be clamped within safe margins."""
        work_areas = get_monitor_work_areas()
        primary = next((m for m in work_areas if m["is_primary"]), work_areas[0])

        # Far beyond right/bottom
        cx, cy = clamp_window_position(99999, 99999, width=440, height=180, margin=16)
        self.assertLessEqual(cx, primary["right"] - 440 - 16)
        self.assertLessEqual(cy, primary["bottom"] - 180 - 16)

        # Far beyond left/top
        cx, cy = clamp_window_position(-99999, -99999, width=440, height=180, margin=16)
        self.assertGreaterEqual(cx, primary["left"] + 16)
        self.assertGreaterEqual(cy, primary["top"] + 16)

    def test_hud_bridge_move_overlay_clamping(self):
        """HUDBridge.move_overlay should clamp coordinates and move the window without disk writes."""
        mock_win = MagicMock()
        mock_win.width = 440
        mock_win.height = 180
        mock_bridge = MagicMock()

        hud = HUDBridge(mock_win, mock_bridge)
        with patch("ui.hud_window._get_overlay_hwnd", return_value=None):
            res = hud.move_overlay(50000, 50000)

        self.assertTrue(res["success"])
        mock_win.move.assert_called_once()
        called_x, called_y = mock_win.move.call_args[0]
        # Should be clamped within bounds
        self.assertLess(called_x, 50000)
        self.assertLess(called_y, 50000)
        # Should NOT call save_overlay_position synchronously during move
        mock_bridge.save_overlay_position.assert_not_called()

    def test_hud_bridge_start_drag(self):
        """HUDBridge.start_drag returns a dict response without throwing."""
        mock_win = MagicMock()
        mock_bridge = MagicMock()
        hud = HUDBridge(mock_win, mock_bridge)

        res = hud.start_drag()
        self.assertIsInstance(res, dict)
        self.assertIn("success", res)

    def test_html_endpoints_populated(self):
        """Ensures index.html includes option elements and reasoning sliders for primary, moderate, and heavy models."""
        path = "ui/static/index.html"
        self.assertTrue(os.path.exists(path), f"File {path} must exist")
        with open(path, "r", encoding="utf-8") as f:
            content = f.read()

        self.assertIn('id="select-primary-model"', content)
        self.assertIn('id="select-moderate-model"', content)
        self.assertIn('id="select-heavy-model"', content)
        self.assertIn('id="select-ttrpg-model"', content)
        self.assertNotIn('id="rp-ttrpg-model-select"', content)
        self.assertIn('value="gemini-live-1"', content)
        self.assertIn('>Gemini Live 1</option>', content)
        self.assertIn('value="gemini-3.8-flash"', content)
        self.assertIn('value="gemini-helium"', content)
        self.assertIn('>Gemini Helium</option>', content)
        self.assertIn('>Gemini Helium (Default)</option>', content)
        self.assertIn('value="gemini-4-neon"', content)
        self.assertIn('>Gemini Neon (Default)</option>', content)
        self.assertIn('>Gemini Neon</option>', content)
        self.assertIn('value="gemini-4-carbon"', content)
        self.assertIn('>Gemini Carbon</option>', content)
        self.assertIn('value="custom"', content)
        self.assertIn('id="input-primary-custom-model"', content)
        self.assertIn('id="input-moderate-custom-model"', content)
        self.assertIn('id="input-heavy-custom-model"', content)
        self.assertIn('id="input-ttrpg-custom-model"', content)
        self.assertIn('id="slider-moderate-level"', content)
        self.assertIn('id="slider-heavy-level"', content)
        self.assertIn('id="slider-ttrpg-level"', content)
        self.assertIn('id="ttrpg-reasoning-slider-box"', content)

    def test_settings_js_default_models_defined(self):
        """Ensures settings.js defines default fallback model arrays."""
        path = "ui/static/settings.js"
        self.assertTrue(os.path.exists(path), f"File {path} must exist")
        with open(path, "r", encoding="utf-8") as f:
            content = f.read()

        self.assertIn("DEFAULT_CHAT_MODELS", content)
        self.assertIn("DEFAULT_MODERATE_MODELS", content)
        self.assertIn("DEFAULT_HEAVY_MODELS", content)
        self.assertIn("DEFAULT_TTRPG_MODELS", content)
        self.assertIn("gemini-live-1", content)
        self.assertIn("gemini-3.8-flash", content)
        self.assertIn("gemini-helium", content)
        self.assertIn("gemini-4-neon", content)
        self.assertIn("gemini-4-carbon", content)

    def test_app_js_no_duplicate_declarations(self):
        """Ensures app.js does not redeclare block-scoped variables."""
        path = "ui/static/app.js"
        self.assertTrue(os.path.exists(path))
        with open(path, "r", encoding="utf-8") as f:
            content = f.read()

        # Count declarations of heavySel to guarantee no SyntaxError: Identifier 'heavySel' has already been declared
        self.assertEqual(content.count("const heavySel ="), 1)
        self.assertEqual(content.count("let heavySel ="), 0)
        self.assertEqual(content.count("var heavySel ="), 0)

    def test_hud_bridge_send_text_and_input_focus(self):
        """HUDBridge should relay send_text_message and set_input_focused to GuiBridge."""
        mock_win = MagicMock()
        mock_bridge = MagicMock()
        mock_bridge.send_text_message.return_value = {"success": True}
        mock_bridge.set_input_focused.return_value = {"success": True}

        hud = HUDBridge(mock_win, mock_bridge)

        res_focus = hud.set_input_focused(True)
        self.assertTrue(res_focus["success"])
        mock_bridge.set_input_focused.assert_called_once_with(True)

        res_msg = hud.send_text_message("Hello Soleneth")
        self.assertTrue(res_msg["success"])
        mock_bridge.send_text_message.assert_called_once_with("Hello Soleneth")

    def test_overlay_html_max_mode_chat_input(self):
        """Ensures overlay.html includes the message box in Max Mode only and omits the redundant bottom actionRow."""
        path = "ui/static/overlay.html"
        self.assertTrue(os.path.exists(path), f"File {path} must exist")
        with open(path, "r", encoding="utf-8") as f:
            content = f.read()

        self.assertIn('id="hudChatForm"', content)
        self.assertIn('id="hudChatInput"', content)
        self.assertIn('id="hudSendChatBtn"', content)
        self.assertIn('placeholder="Type a message or speak into your microphone..."', content)
        self.assertIn("body.mode-max .hud-chat-form", content)
        self.assertIn("body.mode-normal .hud-chat-form", content)
        self.assertIn("body.mode-mini .hud-chat-form", content)

        # Ensure redundant bottom actionRow ("Soleneth on standby") is removed globally
        self.assertNotIn('id="actionRow"', content)
        self.assertNotIn('id="agentActionText"', content)
        pane_idx = content.index('id="transcript-pane"')
        form_idx = content.index('id="hudChatForm"')
        self.assertLess(pane_idx, form_idx)

    def test_webview_pdf_default_preference_seeded(self):
        """Verifies HudWindow._ensure_webview_pdf_default_preference seeds 'Save as PDF' as the default print destination."""
        import json
        import shutil
        import tempfile

        tmp = tempfile.mkdtemp()
        try:
            HudWindow._ensure_webview_pdf_default_preference(tmp)
            pref_path = os.path.join(tmp, "EBWebView", "Default", "Preferences")
            self.assertTrue(os.path.isfile(pref_path))
            with open(pref_path, "r", encoding="utf-8") as f:
                prefs = json.load(f)
            app_state_str = prefs["printing"]["print_preview_sticky_settings"]["appState"]
            app_state = json.loads(app_state_str)
            self.assertEqual(app_state["recentDestinations"][0]["id"], "Save as PDF")
            self.assertEqual(app_state["recentDestinations"][0]["origin"], "local")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_overlay_html_removes_pywebview_drag_region_and_guards_stuck_mouse(self):
        """Regression test: overlay.html must not use pywebview-drag-region and must guard against stuck drags/resizes."""
        path = "ui/static/overlay.html"
        with open(path, "r", encoding="utf-8") as f:
            content = f.read()

        self.assertNotIn("pywebview-drag-region", content)
        self.assertIn("window.pywebview.api.start_drag()", content)
        self.assertIn("setPointerCapture", content)
        self.assertIn("(e.buttons & 1) === 0", content)
        self.assertIn("__onNativeDragEnded", content)
        self.assertIn("lostpointercapture", content)
        self.assertIn("Escape", content)

    def test_hud_bridge_start_drag_rejects_released_button_and_stop_drag(self):
        """Regression test: start_drag rejects stale calls when primary mouse is up, and stop_drag cancels active drag."""
        from ui import hud_window

        mock_win = MagicMock()
        mock_bridge = MagicMock()
        hud = HUDBridge(mock_win, mock_bridge)

        with patch.object(hud_window.sys, "platform", "win32"), \
             patch.object(hud_window, "_get_overlay_hwnd", return_value=123456), \
             patch("ctypes.windll.user32.GetSystemMetrics", return_value=0), \
             patch("ctypes.windll.user32.GetAsyncKeyState", return_value=0):
            res = hud.start_drag()
            self.assertFalse(res.get("success"))
            self.assertEqual(res.get("reason"), "button_released")
            self.assertFalse(hud._is_native_dragging)

        stop_res = hud.stop_drag()
        self.assertTrue(stop_res.get("success"))
        self.assertTrue(hud._cancel_drag_event.is_set())


if __name__ == "__main__":
    unittest.main()
