"""
Tests for Display-Aware Headless Phone Companion:
1. DisplayPowerMonitor state transitions (off/on/dimmed), on_display_on callback,
   keep_screen_asleep toggle, and companion turn TTL gating.
2. GuiBridge.show_overlay() defers overlay_win.show() when display is off.
3. SolenethEngine._emit_tts_pcm_chunk() suppresses desktop/HDMI audio when display is off
   during a Phone Companion turn (while still streaming PCM to Phone TTS when active).
4. focus_window, send_directinput_key, send_directinput_combo, and panel_trigger_bind
   skip desktop-waking calls when display is off during a Phone Companion turn.
5. Config default (`keep_screen_asleep=True`) and Settings UI hooks.
"""

import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from core.config_manager import load_config
from core.display_power import (
    get_display_power_monitor,
    is_system_keep_awake,
    mark_companion_activity,
    set_system_keep_awake,
    should_suppress_desktop_wake,
)
from core.engine import SolenethEngine
from core.gui_bridge import GuiBridge
from tools import os_controls


class TestDisplayPowerHeadlessCompanion(unittest.TestCase):
    def setUp(self):
        self.mon = get_display_power_monitor()
        self.mon.reset_for_test()

    def tearDown(self):
        self.mon.reset_for_test()

    def test_state_transitions_and_on_display_on_callback(self):
        woke = []
        self.mon.register_on_display_on(lambda: woke.append("woke"))

        self.assertEqual(self.mon.get_display_state(), "on")
        self.assertFalse(self.mon.is_display_off())

        # Off -> suppressed during companion turn
        self.mon._handle_power_setting_value(0)
        self.assertTrue(self.mon.is_display_off())
        self.assertFalse(should_suppress_desktop_wake(require_companion_turn=True))
        self.assertTrue(should_suppress_desktop_wake(require_companion_turn=False))

        mark_companion_activity(30.0)
        self.assertTrue(should_suppress_desktop_wake(require_companion_turn=True))

        # Disable keep_screen_asleep -> suppression lifts
        self.mon.set_keep_screen_asleep(False)
        self.assertFalse(should_suppress_desktop_wake(require_companion_turn=True))
        self.mon.set_keep_screen_asleep(True)

        # Dimmed -> not off
        self.mon._handle_power_setting_value(2)
        self.assertEqual(self.mon.get_display_state(), "dimmed")
        self.assertFalse(self.mon.is_display_off())
        self.assertEqual(woke, [])

        # Back to Off then On -> fires callback
        self.mon._handle_power_setting_value(0)
        self.mon._handle_power_setting_value(1)
        self.assertEqual(self.mon.get_display_state(), "on")
        self.assertEqual(woke, ["woke"])

    def test_show_overlay_defers_when_display_off(self):
        bridge = GuiBridge.__new__(GuiBridge)
        overlay_win = MagicMock()
        bridge._overlay_window = overlay_win
        bridge._current_hud_mode = "normal"
        bridge._hud_bridge = None

        self.mon.set_display_state_for_test("off")
        res = bridge.show_overlay()
        self.assertTrue(res["success"])
        self.assertTrue(res.get("deferred"))
        self.assertTrue(bridge._deferred_overlay_show)
        overlay_win.show.assert_not_called()

        # When display turns back ON, show_overlay works normally
        self.mon.set_display_state_for_test("on")
        bridge.set_mode = MagicMock()
        bridge.get_hud_size = MagicMock(return_value=(400, 300))
        bridge.get_overlay_position = MagicMock(return_value=(100, 100))
        with patch("ui.hud_window.clamp_window_position", return_value=(100, 100)), \
             patch("ui.hud_window.move_overlay_physical"), \
             patch("ui.hud_window._get_dpi_scale_for_window", return_value=1.0):
            res2 = bridge.show_overlay()
        self.assertTrue(res2["success"])
        self.assertFalse(res2.get("deferred", False))
        overlay_win.show.assert_called_once()

    def test_tts_suppresses_pc_audio_when_display_off_and_routes_to_phone_when_active(self):
        eng = SolenethEngine.__new__(SolenethEngine)
        eng.audio_player = MagicMock()
        eng.audio = MagicMock()
        eng._companion_server = None
        eng._phone_tts_utterance_active = False

        self.mon.set_display_state_for_test("off")
        mark_companion_activity(30.0)

        # Phone TTS not active -> suppress PC speaker/HDMI audio
        routed = eng._emit_tts_pcm_chunk(b"\x01\x02" * 64)
        self.assertFalse(routed)
        eng.audio_player.enqueue_chunk.assert_not_called()
        eng.audio.write_output_chunk.assert_not_called()

        # Phone TTS active -> streams to phone, PC speakers still untouched
        fake_srv = MagicMock()
        fake_srv.has_active_phone_tts.return_value = True
        eng._companion_server = fake_srv
        routed2 = eng._emit_tts_pcm_chunk(b"\x03\x04" * 64)
        self.assertTrue(routed2)
        fake_srv.stream_tts_pcm.assert_called_once()
        eng.audio_player.enqueue_chunk.assert_not_called()

        # Display ON, phone TTS off -> plays on desktop normally
        eng._companion_server = None
        self.mon.set_display_state_for_test("on")
        routed3 = eng._emit_tts_pcm_chunk(b"\x05\x06" * 64)
        self.assertFalse(routed3)
        eng.audio_player.enqueue_chunk.assert_called_once()
        eng.audio.write_output_chunk.assert_called_once()

    def test_focus_window_sendinput_and_panel_bind_blocked_while_display_off(self):
        self.mon.set_display_state_for_test("off")
        mark_companion_activity(30.0)

        with patch("tools.os_controls.find_hwnd_by_query") as mock_find, \
             patch("tools.os_controls._send_scancode_event") as mock_scancode:
            fw_res = os_controls.focus_window("Notepad", auto_launch=False)
            k_res = os_controls.send_directinput_key("f1")
            c_res = os_controls.send_directinput_combo(["ctrl"], "f1")

        self.assertEqual(fw_res["status"], "blocked_display_asleep")
        self.assertFalse(k_res)
        self.assertFalse(c_res)
        mock_find.assert_not_called()
        mock_scancode.assert_not_called()

        bridge = GuiBridge.__new__(GuiBridge)
        bridge.game_mgr = MagicMock()
        bridge._focus_active_game_window = MagicMock()
        bind_res = bridge.panel_trigger_bind("test_game", "open map")
        self.assertFalse(bind_res["ok"])
        self.assertEqual(bind_res["status"], "display_asleep")
        bridge._focus_active_game_window.assert_not_called()
        bridge.game_mgr.trigger_action.assert_not_called()

    def test_config_default_and_settings_ui_hooks(self):
        tmp = tempfile.TemporaryDirectory()
        try:
            cfg_path = os.path.join(tmp.name, "config.json")
            cfg = load_config(cfg_path)
            self.assertTrue(cfg["companion_deck"]["keep_screen_asleep"])
        finally:
            tmp.cleanup()

        with open("ui/static/index.html", "r", encoding="utf-8") as f:
            html = f.read()
        self.assertIn('id="chk-companion-keep-screen-asleep"', html)

        with open("ui/static/settings.js", "r", encoding="utf-8") as f:
            js = f.read()
        self.assertIn("chk-companion-keep-screen-asleep", js)
        self.assertIn("set_companion_keep_screen_asleep", js)

    def test_system_keep_awake_and_system_resume_hooks(self):
        resumed = []
        self.mon.register_on_system_resume(lambda: resumed.append("resumed"))
        self.mon._handle_system_resume()
        self.assertEqual(resumed, ["resumed"])

        with patch.object(self.mon, "_acquire_os_power_request", return_value=True) as mock_acq, \
             patch.object(self.mon, "_release_os_power_request") as mock_rel:
            self.assertTrue(set_system_keep_awake(True))
            self.assertTrue(is_system_keep_awake())
            mock_acq.assert_called_once()
            self.assertFalse(set_system_keep_awake(False))
            self.assertFalse(is_system_keep_awake())
            mock_rel.assert_called_once()

    def test_companion_lifecycle_toggles_system_keep_awake(self):
        import json
        import shutil

        tdir = tempfile.mkdtemp(prefix="soleneth_pwr_")
        try:
            cfg_path = os.path.join(tdir, "config.json")
            with open(cfg_path, "w", encoding="utf-8") as f:
                json.dump({"companion_deck": {"enabled": False, "port": 0}}, f)
            mock_eng = MagicMock()
            mock_eng.game_mgr = MagicMock()
            mock_eng.program_mgr = MagicMock()
            mock_eng.project_service = None
            mock_eng.notebooklm_service = None
            mock_eng.ttrpg_service = None
            bridge = GuiBridge(config_path=cfg_path, engine=mock_eng)
            try:
                self.assertFalse(is_system_keep_awake())
                st = bridge.set_companion_deck_enabled(True, port=0, connection_mode="lan_only")
                self.assertTrue(st["running"])
                self.assertTrue(st["system_keep_awake"])
                self.assertTrue(is_system_keep_awake())

                st2 = bridge.set_companion_deck_enabled(False)
                self.assertFalse(st2["running"])
                self.assertFalse(st2["system_keep_awake"])
                self.assertFalse(is_system_keep_awake())

                bridge.set_companion_deck_enabled(True, port=0, connection_mode="lan_only")
                self.assertTrue(is_system_keep_awake())
                bridge.stop_companion_deck()
                self.assertFalse(is_system_keep_awake())
            finally:
                bridge.stop_companion_deck()
                try:
                    bridge._is_shutting_down = True
                    bridge._js_event_queue.put_nowait(None)
                except Exception:
                    pass
        finally:
            shutil.rmtree(tdir, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
