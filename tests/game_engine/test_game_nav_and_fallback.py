"""
Soleneth - Test Suite for Visual Map Drag/Pan & Online Keybind Fallback Ingestion
Verifies low-level mouse dragging, GameNavigator visual grounding and waypoint placement,
and GameManager web reference keybind fallback ingestion.
"""

import os
import json
import tempfile
import unittest
from unittest.mock import patch, MagicMock

from tools.os_controls import drag_mouse_relative, move_mouse_absolute, click_mouse_button
from core.game_nav import GameNavigator
from core.game_manager import GameManager
from tools.dispatcher import ToolDispatcher
from tools.game_tools import register_game_tools
from core.gui_bridge import GUIBridge


class MockClient:
    def __init__(self, response_text: str):
        self.models = MagicMock()
        mock_res = MagicMock()
        mock_res.text = response_text
        self.models.generate_content.return_value = mock_res


class TestGameNavAndFallback(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.mkdtemp()
        self.test_json = os.path.join(self.temp_dir, "test_profiles_nav.json")
        self.mgr = GameManager(profiles_path=self.test_json)

    def tearDown(self):
        self.mgr.close()
        for f in os.listdir(self.temp_dir):
            try:
                os.remove(os.path.join(self.temp_dir, f))
            except Exception:
                pass
        try:
            os.rmdir(self.temp_dir)
        except Exception:
            pass

    # --- 1. Mouse Dragging & OS Controls Tests ---

    @patch("ctypes.windll.user32.SendInput")
    def test_drag_mouse_relative(self, mock_send):
        drag_mouse_relative(100, -200, button="right", steps=5, step_delay=0.001)
        # down (1) + 5 steps + up (1) = 7 SendInput calls
        self.assertEqual(mock_send.call_count, 7)

    @patch("ctypes.windll.user32.SetCursorPos")
    def test_move_mouse_absolute(self, mock_set_pos):
        mock_set_pos.return_value = 1
        res = move_mouse_absolute(500, 300)
        self.assertTrue(res)
        mock_set_pos.assert_called_with(500, 300)

    @patch("ctypes.windll.user32.SendInput")
    def test_click_mouse_button(self, mock_send):
        res = click_mouse_button("right", hold_duration=0.005)
        self.assertTrue(res)
        # down (1) + up (1) = 2 SendInput calls
        self.assertEqual(mock_send.call_count, 2)

    # --- 2. GameNavigator Visual Map Panning & Marker Tests ---

    def test_pan_map_deltas(self):
        nav = GameNavigator()
        with patch("core.game_nav.drag_mouse_relative") as mock_drag:
            # North pan (dx=0, dy=+350)
            nav.pan_map("north", distance=350, button="right")
            mock_drag.assert_called_with(0, 350, button="right", steps=14)

            # East pan (dx=-350, dy=0)
            nav.pan_map("east", distance=350, button="right")
            mock_drag.assert_called_with(-350, 0, button="right", steps=14)

    def test_locate_landmark_point_success(self):
        # Model returns normalized point [y, x] = [450, 600]
        json_resp = '{"found": true, "point": [450, 600]}'
        client = MockClient(json_resp)
        nav = GameNavigator(client=client, model_endpoint="gemini-2.5-flash")

        # Mock screen resolution to 1920x1080
        with patch.object(nav, "capture_screen", return_value=(b"fake_jpeg", 1920, 1080)):
            coords = nav.locate_landmark_point("Legendary Bear Mount")
            self.assertIsNotNone(coords)
            # x = (600/1000)*1920 = 1152, y = (450/1000)*1080 = 486
            self.assertEqual(coords, (1152, 486))

    def test_locate_landmark_point_not_found(self):
        json_resp = '{"found": false}'
        client = MockClient(json_resp)
        nav = GameNavigator(client=client)

        with patch.object(nav, "capture_screen", return_value=(b"fake_jpeg", 1920, 1080)):
            coords = nav.locate_landmark_point("Nonexistent Cave")
            self.assertIsNone(coords)

    def test_pan_and_place_marker_full_flow(self):
        json_resp = '{"found": true, "point": [500, 500]}'
        client = MockClient(json_resp)
        nav = GameNavigator(client=client)

        with patch.object(nav, "capture_screen", return_value=(b"fake_jpeg", 1000, 1000)), \
             patch("core.game_nav.send_gamepad_button", return_value=False) as mock_pad, \
             patch("core.game_nav.send_directinput_key") as mock_key, \
             patch("core.game_nav.move_mouse_absolute") as mock_move, \
             patch("core.game_nav.click_mouse_button") as mock_click, \
             patch.object(nav, "verify_marker_placement", return_value={"accurate": True, "correction_needed": False}):

            res = nav.pan_and_place_marker("Legendary Bear Mount", general_direction="north", use_gamepad=True)
            self.assertEqual(res["status"], "success")
            self.assertEqual(res["placed_at"], [500, 500])
            self.assertTrue(res.get("verified"))
            self.assertFalse(res.get("auto_corrected"))
            # Gamepad view tried, returned False, so fallback 'm' pulsed
            mock_pad.assert_any_call("view", duration_sec=0.1)
            mock_key.assert_called_with("m", duration_sec=0.1)
            # Cursor moved to 500, 500
            mock_move.assert_called_with(500, 500)
            # In gamepad mode, marker is placed using gamepad 'a'
            mock_pad.assert_any_call("a", duration_sec=0.1)

    def test_pan_and_place_marker_keyboard_default(self):
        json_resp = '{"found": true, "point": [500, 500]}'
        client = MockClient(json_resp)
        nav = GameNavigator(client=client)

        with patch.object(nav, "capture_screen", return_value=(b"fake_jpeg", 1000, 1000)), \
             patch("core.game_nav.send_gamepad_button") as mock_pad, \
             patch("core.game_nav.send_directinput_key") as mock_key, \
             patch("core.game_nav.move_mouse_absolute"), \
             patch("core.game_nav.click_mouse_button"), \
             patch.object(nav, "verify_marker_placement", return_value={"accurate": True, "correction_needed": False}):

            res = nav.pan_and_place_marker("Legendary Bear Mount")
            self.assertEqual(res["status"], "success")
            # Defaults to keyboard 'm' without touching gamepad
            mock_pad.assert_not_called()
            mock_key.assert_called_with("m", duration_sec=0.1)

    def test_pan_and_place_marker_with_gamepad_success(self):
        json_resp = '{"found": true, "point": [400, 300]}'
        client = MockClient(json_resp)
        nav = GameNavigator(client=client)

        with patch.object(nav, "capture_screen", return_value=(b"fake_jpeg", 1000, 1000)), \
             patch("core.game_nav.send_gamepad_button", return_value=True) as mock_pad, \
             patch("core.game_nav.send_directinput_key") as mock_key, \
             patch("core.game_nav.move_mouse_absolute") as mock_move, \
             patch("core.game_nav.click_mouse_button") as mock_click, \
             patch.object(nav, "verify_marker_placement", return_value={"accurate": True, "correction_needed": False}):

            res = nav.pan_and_place_marker_verified("Kweiden Camp", use_gamepad=True)
            self.assertEqual(res["status"], "success")
            self.assertEqual(res["placed_at"], [300, 400])
            mock_pad.assert_any_call("view", duration_sec=0.1)
            mock_pad.assert_any_call("a", duration_sec=0.1)
            # Keyboard 'm' should NOT be called when gamepad succeeded
            mock_key.assert_not_called()

    def test_verify_marker_placement_accurate(self):
        verify_json = '{"accurate": true, "correction_needed": false, "correct_point": null}'
        client = MockClient(verify_json)
        nav = GameNavigator(client=client)

        with patch.object(nav, "capture_screen", return_value=(b"fake_jpeg", 1920, 1080)):
            res = nav.verify_marker_placement("Hidden Cave")
            self.assertTrue(res.get("accurate"))
            self.assertFalse(res.get("correction_needed"))

    def test_pan_and_place_marker_auto_correction(self):
        find_resp = '{"found": true, "point": [500, 500]}'
        verify_resp = {"accurate": False, "correction_needed": True, "correct_point": [550, 620]}
        client = MockClient(find_resp)
        nav = GameNavigator(client=client)

        with patch.object(nav, "capture_screen", return_value=(b"fake_jpeg", 1000, 1000)), \
             patch("core.game_nav.send_gamepad_button", return_value=False), \
             patch("core.game_nav.send_directinput_key"), \
             patch("core.game_nav.move_mouse_absolute") as mock_move, \
             patch("core.game_nav.click_mouse_button") as mock_click, \
             patch.object(nav, "verify_marker_placement", return_value=verify_resp):

            res = nav.pan_and_place_marker("Legendary Bear Mount")
            self.assertEqual(res["status"], "success")
            self.assertTrue(res.get("auto_corrected"))
            self.assertTrue(res.get("verified"))
            self.assertEqual(res["initial_point"], [500, 500])
            # Auto-corrected to (620, 550)
            self.assertEqual(res["placed_at"], [620, 550])
            # Mouse moved to initial, then corrected
            self.assertEqual(mock_move.call_count, 2)
            mock_move.assert_called_with(620, 550)
            # Clicked twice (initial + correction)
            self.assertEqual(mock_click.call_count, 2)

    def test_send_gamepad_button_and_admin_check(self):
        from tools.os_controls import send_gamepad_button, is_running_as_admin
        # Test admin check returns boolean
        admin_status = is_running_as_admin()
        self.assertIsInstance(admin_status, bool)

        # Test send_gamepad_button unknown key
        self.assertFalse(send_gamepad_button("nonexistent_button_xyz"))

    # --- 3. Web Default Keybind Ingestion Tests ---

    def test_fetch_web_default_keybinds(self):
        sample_web_binds = {
            "call mount": {
                "key": "h",
                "modifiers": [],
                "description": "Call or mount active companion horse/bear"
            },
            "crouch": {
                "key": "c",
                "modifiers": [],
                "description": "Crouch or slide while sprinting"
            },
            "open map": {
                "key": "m",
                "modifiers": [],
                "description": "Toggle world map"
            }
        }
        client = MockClient(json.dumps(sample_web_binds))
        binds = self.mgr.fetch_web_default_keybinds("Crimson Desert", client, "gemini-2.5-flash")
        self.assertIn("call mount", binds)
        self.assertEqual(binds["call mount"]["key"], "h")
        self.assertEqual(binds["call mount"]["source"], "web_defaults")

    def test_sync_game_binds_with_fallback(self):
        self.mgr.add_game("Crimson Desert", "CrimsonDesert64.exe")
        self.mgr.set_active_profile("crimson_desert")

        sample_web_binds = {
            "call mount": {"key": "h", "modifiers": [], "description": "Call mount"},
            "open inventory": {"key": "i", "modifiers": [], "description": "Inventory"}
        }
        client = MockClient(json.dumps(sample_web_binds))

        res = self.mgr.sync_game_binds_with_fallback("crimson_desert", client, "gemini-2.5-flash")
        self.assertTrue(res["success"])
        self.assertEqual(res["source"], "web_defaults")
        self.assertEqual(res["count"], 2)

        # Verify persisted into profile
        prof = self.mgr.get_profile("crimson_desert")
        self.assertIn("call mount", prof["keybinds"])
        self.assertEqual(prof["keybinds"]["call mount"]["key"], "h")

    # --- 4. Tool & GuiBridge Exposure Tests ---

    def test_tool_pan_and_mark_map_location(self):
        dispatcher = ToolDispatcher()
        tools = register_game_tools(dispatcher, self.mgr)
        self.assertIn("pan_and_mark_map_location", dispatcher._custom_handlers)

        with patch("core.game_nav.GameNavigator.pan_and_place_marker") as mock_nav_call:
            mock_nav_call.return_value = {"status": "success", "placed_at": [600, 400]}
            res = tools["pan_and_mark_map_location"]("Ancient Crypt", "northeast")
            self.assertEqual(res["status"], "success")
            mock_nav_call.assert_called_with("Ancient Crypt", "northeast")

    def test_gui_bridge_sync_with_fallback(self):
        mock_engine = MagicMock()
        mock_engine.client = MockClient(json.dumps({"call mount": {"key": "h", "modifiers": []}}))
        mock_engine.config = {"primary_model_endpoint": "gemini-2.5-flash"}
        bridge = GUIBridge(mock_engine)
        bridge.game_mgr = self.mgr

        self.mgr.add_game("Crimson Desert")
        sync_res = bridge.sync_game_bindings("crimson_desert")
        self.assertTrue(sync_res["success"])
        self.assertEqual(sync_res["source"], "web_defaults")

    # --- 5. Game Mode & Context Fencing Tests ---

    @patch("tools.os_controls.send_directinput_key")
    def test_game_mode_fencing_and_macro_retention(self, mock_key):
        self.mgr.add_game("Elite Dangerous", process_name="EliteDangerous64.exe", keybinds={
            "deploy landing gear": {"key": "l", "modifiers": [], "description": "Toggle landing gear"}
        })
        self.mgr.set_active_profile("elite_dangerous")
        self.mgr.set_game_mode(True, user_explicit=True)

        # 1. Game Mode Enabled: Context is strictly locked to Elite Dangerous
        self.assertTrue(self.mgr.is_game_mode_active())
        ctx = self.mgr.get_active_game_context()
        self.assertIn("=== ACTIVE GAME COMPANION: Elite Dangerous ===", ctx)
        self.assertIn("STRICT GAME SCOPE & SEARCH LOCK: ELITE DANGEROUS", ctx)

        # 2. User says "disable game mode": Cognitive context is cleared (unfenced for open chat)
        res = self.mgr.set_game_mode(False, user_explicit=True)
        self.assertFalse(self.mgr.is_game_mode_active())
        self.assertEqual(self.mgr.get_active_game_context(), "")

        # 3. Macro Dispatcher remains standing by and executes in-game macros seamlessly!
        macro_res = self.mgr.trigger_action("deploy landing gear")
        self.assertEqual(macro_res.get("status"), "executed")
        mock_key.assert_called_with("l")

        # 4. User re-enables game mode
        self.mgr.set_game_mode(True, user_explicit=True)
        self.assertTrue(self.mgr.is_game_mode_active())
        ctx_re = self.mgr.get_active_game_context()
        self.assertIn("=== ACTIVE GAME COMPANION: Elite Dangerous ===", ctx_re)

    def test_gui_bridge_game_mode_controls(self):
        mock_engine = MagicMock()
        bridge = GUIBridge(mock_engine)
        bridge.game_mgr = self.mgr

        self.mgr.add_game("Elite Dangerous", process_name="EliteDangerous64.exe")
        self.mgr.set_active_profile("elite_dangerous")
        self.mgr.set_game_mode(True, user_explicit=True)

        status = bridge.get_game_mode()
        self.assertTrue(status["is_active"])
        self.assertEqual(status["active_profile"], "elite_dangerous")

        # Toggle Game Mode via bridge
        tog_res = bridge.toggle_game_mode()
        self.assertFalse(tog_res["game_mode_enabled"])
        self.assertFalse(bridge.get_game_mode()["is_active"])

        # Set explicitly via bridge
        set_res = bridge.set_game_mode(True)
        self.assertTrue(set_res["game_mode_enabled"])
        self.assertTrue(bridge.get_game_mode()["is_active"])

    def test_toggle_game_mode_tool(self):
        dispatcher = ToolDispatcher()
        tools = register_game_tools(dispatcher, self.mgr)
        self.assertIn("toggle_game_mode", dispatcher._custom_handlers)

        self.mgr.add_game("Crimson Desert")
        self.mgr.set_active_profile("crimson_desert")

        # Call toggle tool to disable
        res_off = tools["toggle_game_mode"](False)
        self.assertFalse(res_off["game_mode_enabled"])
        self.assertFalse(self.mgr.is_game_mode_active())

        # Call toggle tool to re-enable
        res_on = tools["toggle_game_mode"](True)
        self.assertTrue(res_on["game_mode_enabled"])
        self.assertTrue(self.mgr.is_game_mode_active())

    def test_game_mode_auto_enable_and_status_booleans(self):
        from ui.hud_window import HUDBridge
        self.mgr.add_game("Crimson Desert")
        
        # When active profile is set, game mode auto-engages and listener is notified
        notifications = []
        def on_changed(enabled, gid, gname):
            notifications.append((enabled, gid, gname))
        self.mgr.on_game_mode_changed = on_changed

        with patch.object(self.mgr, "is_game_running", return_value=True):
            self.mgr.set_active_profile("crimson_desert")
            self.assertTrue(self.mgr.game_mode_enabled)
            self.assertTrue(self.mgr.is_game_mode_active())
        self.assertEqual(len(notifications), 1)
        self.assertEqual(notifications[0], (True, "crimson_desert", "Crimson Desert"))

        # Test get_current_game_status tool returns explicit booleans
        dispatcher = ToolDispatcher()
        tools = register_game_tools(dispatcher, self.mgr)
        status = tools["get_current_game_status"]()
        self.assertTrue(status["game_mode_enabled"])
        self.assertTrue(status["is_game_mode_active"])
        self.assertEqual(status["active_profile"], "crimson_desert")
        self.assertEqual(status["game"], "Crimson Desert")

        # Test HUDBridge delegation for overlay
        mock_bridge = MagicMock()
        mock_bridge.get_game_mode.return_value = {
            "game_mode_enabled": True,
            "is_active": True,
            "active_profile": "crimson_desert",
            "display_name": "Crimson Desert"
        }
        mock_bridge.get_agent_name.return_value = {"agent_name": "Soleneth"}
        hud_bridge = HUDBridge(window=None, bridge=mock_bridge)
        gm_res = hud_bridge.get_game_mode()
        self.assertTrue(gm_res["game_mode_enabled"])
        self.assertTrue(gm_res["is_active"])
        self.assertEqual(hud_bridge.get_agent_name()["agent_name"], "Soleneth")

    def test_strict_universe_lock_prompt_and_tool_filtering(self):
        from core.engine import Engine
        engine = Engine(config_getter=lambda: {"api": {"system_instruction": "You are Soleneth desktop assistant."}})
        engine.game_mgr = self.mgr
        if getattr(engine, "game_engine", None) is not None:
            engine.game_engine.manager = self.mgr
        self.mgr.add_game("Crimson Desert")
        self.mgr.data["profiles"]["crimson_desert"]["universe_name"] = "Pywel"
        self.mgr.set_active_profile("crimson_desert")
        self.mgr.set_game_mode(True, user_explicit=True)
        self.assertTrue(self.mgr.is_game_mode_active())

        # 1. System instruction when Game Mode is active
        sys_inst = engine._build_system_instruction()
        self.assertIn("IN-CHARACTER GAME MODE — CRIMSON DESERT", sys_inst)
        self.assertIn("UNIVERSE IMMERSION: You are completely immersed in Pywel", sys_inst)
        self.assertIn("Pywel", sys_inst)
        self.assertIn("disable Game Mode", sys_inst)
        # User-configured personality is preserved in-character during Game Mode
        self.assertIn("USER-CONFIGURED PERSONALITY & INSTRUCTIONS (Apply in-character as it applies to this mode):", sys_inst)
        self.assertIn("You are Soleneth desktop assistant.", sys_inst)

        # 2. Tool declarations when Game Mode is active
        cfg = engine._execute_turn_modular("what should I do next?")
        tool_names = [fn.name for t in cfg.tools if t.function_declarations for fn in t.function_declarations]
        self.assertIn("trigger_game_action", tool_names)
        self.assertIn("get_current_game_status", tool_names)
        # Companion tools allowed, desktop automation scripts filtered out
        self.assertIn("navigate_browser", tool_names)
        self.assertIn("launch_application", tool_names)
        self.assertNotIn("run_saved_script", tool_names)

        # 3. When Game Mode is toggled off
        self.mgr.set_game_mode(False, user_explicit=True)
        self.assertFalse(self.mgr.is_game_mode_active())
        sys_inst_off = engine._build_system_instruction()
        self.assertIn("You are Soleneth desktop assistant.", sys_inst_off)
        self.assertNotIn("IN-CHARACTER GAME MODE ENGAGED", sys_inst_off)
        engine.shutdown()

    def test_game_mode_boot_standby_and_dynamic_process_lifecycle(self):
        """Verifies that boot without running game stays in standby, auto-engages when game runs, and disengages on game close."""
        import tempfile
        import uuid
        tmp_json = os.path.join(tempfile.gettempdir(), f"test_games_{uuid.uuid4().hex[:8]}.json")
        initial_data = {
            "active_profile": "crimson_desert",
            "profiles": {
                "crimson_desert": {
                    "display_name": "Crimson Desert",
                    "process_name": "CrimsonDesert.exe",
                    "universe_name": "Pywel"
                }
            }
        }
        with open(tmp_json, "w", encoding="utf-8") as f:
            json.dump(initial_data, f)

        try:
            # 1. Boot up with no game process running
            with patch.object(GameManager, "detect_foreground_game", return_value=None), \
                 patch.object(GameManager, "detect_running_game", return_value=None):
                mgr = GameManager(profiles_path=tmp_json)
                self.assertFalse(mgr.game_mode_enabled)
                self.assertFalse(mgr.is_game_mode_active())
                self.assertFalse(mgr.is_game_running("crimson_desert"))

            # 2. Game starts running
            with patch.object(mgr, "detect_foreground_game", return_value="crimson_desert"), \
                 patch.object(mgr, "detect_running_game", return_value="crimson_desert"):
                status = mgr.check_and_update_foreground_game()
                self.assertTrue(mgr.game_mode_enabled)
                self.assertTrue(mgr.is_game_mode_active())
                self.assertEqual(status["detected_game"], "crimson_desert")

            # 3. Game closes
            with patch.object(mgr, "detect_foreground_game", return_value=None), \
                 patch.object(mgr, "detect_running_game", return_value=None):
                status_closed = mgr.check_and_update_foreground_game()
                self.assertFalse(mgr.game_mode_enabled)
                self.assertFalse(mgr.is_game_mode_active())
                self.assertIsNone(status_closed["detected_game"])
        finally:
            if os.path.exists(tmp_json):
                os.remove(tmp_json)

    def test_chat_context_invalidation_on_game_mode_toggle(self):
        """Verifies that toggling game mode sets the context reset flag on the engine."""
        from core.engine import Engine
        engine = Engine(config_getter=lambda: {"api": {"system_instruction": "You are Soleneth."}})
        engine.game_mgr = self.mgr
        self.mgr.add_game("Crimson Desert")
        self.mgr.set_active_profile("crimson_desert")
        self.mgr.set_game_mode(True, user_explicit=True)

        # Initial active state
        self.assertTrue(self.mgr.is_game_mode_active())
        engine._reset_context_flag = False

        # 1. Turning off Game Mode triggers context reset flag
        bridge = GUIBridge(engine)
        bridge.game_mgr = self.mgr
        bridge.set_game_mode(False)
        self.assertFalse(self.mgr.is_game_mode_active())
        self.assertTrue(engine._reset_context_flag)

        # 2. Reset flag consumed
        engine._reset_context_flag = False

        # 3. Toggling Game Mode back on triggers context reset flag
        bridge.toggle_game_mode()
        self.assertTrue(self.mgr.is_game_mode_active())
        self.assertTrue(engine._reset_context_flag)

        engine.shutdown()

    def test_pan_and_place_marker_focuses_target_process(self):
        """Verifies that pan_and_place_marker focuses target_process before input injection."""
        json_resp = '{"found": true, "point": [500, 500]}'
        client = MockClient(json_resp)
        nav = GameNavigator(client=client, target_process="CrimsonDesert.exe")

        with patch.object(nav, "capture_screen", return_value=(b"fake_jpeg", 1000, 1000)), \
             patch("tools.os_controls.focus_window") as mock_focus, \
             patch("core.game_nav.send_directinput_key"), \
             patch("core.game_nav.move_mouse_absolute"), \
             patch("core.game_nav.click_mouse_button"), \
             patch.object(nav, "verify_marker_placement", return_value={"accurate": True, "correction_needed": False}):

            res = nav.pan_and_place_marker("Camp Outpost")
            self.assertEqual(res["status"], "success")
            mock_focus.assert_called_with("CrimsonDesert.exe", auto_launch=False)

    def test_pan_and_place_marker_aborts_when_map_fails_to_open(self):
        """Verifies that pan_and_place_marker aborts with map_not_open when screen is confirmed not a map."""
        json_resp = '{"is_map": false}'
        client = MockClient(json_resp)
        nav = GameNavigator(client=client)

        with patch.object(nav, "capture_screen", return_value=(b"fake_jpeg", 1000, 1000)), \
             patch("core.game_nav.send_directinput_key"):

            res = nav.pan_and_place_marker("Camp Outpost")
            self.assertEqual(res["status"], "map_not_open")
            self.assertFalse(res["success"])
            self.assertIn("Attempted to open the map with 'm'", res["message"])


class TestGameEngineCoreAndBridgeCRUD(unittest.TestCase):
    def setUp(self):
        import shutil
        self._tmp_dir = tempfile.mkdtemp(prefix="soleneth_ge_crud_")
        self.test_json = os.path.join(self._tmp_dir, "games_profiles.json")
        self.mgr = GameManager(profiles_path=self.test_json)

    def tearDown(self):
        import shutil
        self.mgr.close()
        shutil.rmtree(self._tmp_dir, ignore_errors=True)

    def test_scancode_dictionary_coverage(self):
        from tools.os_controls import SCANCODE_MAP
        for k in ("w", "i", "h", "delete", "shift"):
            self.assertIn(k, SCANCODE_MAP)

    def test_profile_crud_keybinds_and_scratchpad(self):
        self.assertEqual(self.mgr.data.get("profiles"), {})
        self.assertEqual(self.mgr.data.get("active_profile"), "")
        self.assertIsNone(self.mgr.get_active_profile())

        res = self.mgr.add_game("Star Citizen", process_name="StarCitizen.exe", keybinds={"quantum drive": {"key": "b", "modifiers": [], "description": "Engage QT"}})
        self.assertTrue(res["success"])
        self.mgr.add_game("Cyberpunk 2077", process_name="Cyberpunk2077.exe")
        self.assertEqual(self.mgr.data["active_profile"], "star_citizen")
        self.assertTrue(self.mgr.set_active_profile("cyberpunk_2077"))
        self.assertFalse(self.mgr.set_active_profile("non_existent_game"))

        self.assertTrue(self.mgr.set_keybind("cyberpunk_2077", phrase="dodge roll", key="space", modifiers=["alt"], description="Quick evasive roll"))
        g_cp = self.mgr.get_profile("cyberpunk_2077")
        self.assertEqual(g_cp["keybinds"]["dodge roll"]["modifiers"], ["alt"])
        self.assertTrue(self.mgr.update_scratchpad("cyberpunk_2077", "active_quests", "Defeat the Mountain Beast"))
        self.assertIn("Defeat the Mountain Beast", g_cp["scratchpad"]["active_quests"])

        with patch("tools.os_controls._send_scancode_event") as mock_send:
            trig = self.mgr.trigger_action("quantum drive")
            self.assertIn(trig["status"], ("executed", "ignored"))
        self.mgr.set_active_profile("star_citizen")
        with patch("tools.os_controls._send_scancode_event") as mock_send:
            ok = self.mgr.trigger_action("quantum drive")
            self.assertEqual(ok["status"], "executed")
            self.assertTrue(mock_send.called)
        self.assertEqual(self.mgr.trigger_action("unknown gesture")["status"], "ignored")

        self.assertTrue(self.mgr.delete_game("star_citizen")["success"])
        self.assertEqual(self.mgr.data["active_profile"], "cyberpunk_2077")
        self.assertTrue(self.mgr.delete_game("cyberpunk_2077")["success"])
        self.assertEqual(self.mgr.data["active_profile"], "")

    def test_elite_dangerous_binds_xml_parser(self):
        import shutil
        temp_dir = tempfile.mkdtemp(prefix="ed_binds_test_")
        try:
            binds_file = os.path.join(temp_dir, "Custom.4.0.binds")
            with open(binds_file, "w", encoding="utf-8") as f:
                f.write("""<?xml version="1.0" encoding="UTF-8"?>
<Root PresetName="Custom">
    <DeployHeatSink><Primary Device="Keyboard" Key="Key_V" /><Secondary Device="{NoDevice}" Key="" /></DeployHeatSink>
    <ToggleFlightAssist><Primary Device="Keyboard" Key="Key_Z" /><Secondary Device="{NoDevice}" Key="" /></ToggleFlightAssist>
    <ChargeECM><Primary Device="Keyboard" Key="Key_C"><Modifier Device="Keyboard" Key="Key_LeftShift" /></Primary></ChargeECM>
    <IncreaseEnginesPower><Primary Device="Keyboard" Key="Key_Up" /></IncreaseEnginesPower>
</Root>""")
            self.mgr.add_game("Elite Dangerous", bindings_dir=temp_dir)
            from core.binds_scanners import scan_profile_bindings
            discovered = scan_profile_bindings(self.mgr.get_profile("elite_dangerous"), game_id="elite_dangerous")
            self.assertEqual(discovered["deploy heat sink"]["key"], "v")
            self.assertEqual(discovered["charge ecm"]["modifiers"], ["leftshift"])
            self.assertEqual(discovered["divert power to engines"]["key"], "up")
            sync_res = self.mgr.sync_game_binds("elite_dangerous")
            self.assertTrue(sync_res["success"])
            self.assertGreaterEqual(sync_res["count"], 4)
        finally:
            shutil.rmtree(temp_dir, ignore_errors=True)

    def test_directinput_key_validation_and_recall_fighter_macro(self):
        from tools.os_controls import SCANCODE_MAP, send_directinput_key, send_directinput_combo
        from core.game_macro_runner import MacroRunner
        from core.api_telemetry import VALID_FEATURE_TAGS, api_feature_context

        self.assertFalse(send_directinput_key("nonexistent_key_123"))
        with patch("tools.os_controls._send_scancode_event") as mock_send:
            self.assertTrue(send_directinput_key("w", duration_sec=0.001))
            self.assertTrue(mock_send.called)
            self.assertTrue(send_directinput_combo(["shift"], "delete", hold_duration=0.001))
            for i in range(10):
                self.assertEqual(SCANCODE_MAP[f"num{i}"], SCANCODE_MAP[f"numpad_{i}"])
                self.assertEqual(SCANCODE_MAP[f"num_{i}"], SCANCODE_MAP[f"numpad_{i}"])
            mock_send.reset_mock()
            self.assertTrue(send_directinput_key("num0", duration_sec=0.001))
            self.assertEqual(mock_send.call_args_list[0].args, (0x52, 0))
            self.assertFalse(send_directinput_combo(["shift"], "nonexistent_key_123", hold_duration=0.001))

        runner = MacroRunner()
        profile = {
            "display_name": "Elite Dangerous",
            "module_id": "elite_dangerous",
            "keybinds": {
                "order request dock": {
                    "key": "numpad_0", "modifiers": [], "description": "Order Request Dock",
                    "source": "auto_detected", "action_id": "OrderRequestDock", "device": "keyboard",
                }
            },
        }
        fail_res = runner._run_sequence(name="bad_key", seq_def={"steps": [{"action": "press", "key": "nonexistent_key_123", "delay_ms": 0}], "sync": True}, profile=profile, state_flags={})
        self.assertEqual(fail_res["status"], "failed")
        with patch("tools.os_controls.send_directinput_key", return_value=True) as mock_key:
            self.assertEqual(runner.execute_action("recall fighter", profile=profile)["status"], "executed")
            mock_key.assert_called_once_with("numpad_0")
        self.assertIn("elite_ambient_radio", VALID_FEATURE_TAGS)
        with api_feature_context("elite_ambient_radio", "radio_chatter") as ctx:
            self.assertEqual(ctx["feature_tag"], "elite_ambient_radio")

    def test_gui_bridge_game_crud_and_macro_dispatch(self):
        bridge = GUIBridge(MagicMock())
        bridge.game_mgr = self.mgr
        add_res = bridge.add_game_profile("Star Citizen", "StarCitizen.exe")
        self.assertTrue(add_res["success"])
        self.assertIn("star_citizen", bridge.get_game_profiles()["profiles"])
        self.assertTrue(bridge.save_game_keybind("star_citizen", "open inventory", "i", [], "Open Inventory")["success"])
        with patch("tools.os_controls._send_scancode_event") as mock_send:
            res = bridge.test_game_macro("open inventory")
            self.assertEqual(res["status"], "executed")
            self.assertTrue(mock_send.called)
        self.assertTrue(bridge.update_game_scratchpad("star_citizen", "Note 1")["success"])
        self.assertFalse(bridge.set_active_game_profile("invalid_game_xyz")["success"])
        self.assertFalse(bridge.add_game_profile("   ")["success"])
        self.assertTrue(bridge.delete_game_profile("star_citizen")["success"])

    def test_complete_ui_task_no_retry_and_game_mode_low_latency_thinking_and_history_cap(self):
        from core.engine import Engine
        from core.game_nav import UniversalGameNavigator

        # 1. complete_ui_task fail-fast skips multi-step adaptive retry loop when no_retry_on_failure=True
        vision_calls = []

        class _FakeModels:
            def generate_content(self, **kwargs):
                vision_calls.append(kwargs)
                r = MagicMock()
                r.text = '{"completed": false, "observation": "Button unavailable"}'
                return r

        fake_client = MagicMock(models=_FakeModels())
        nav = UniversalGameNavigator(client=fake_client, model_endpoint="gemini-3.8-flash:low")
        nav.capture_viewport = lambda: (b"\xff\xd8fake", 1280, 720)
        with patch("core.game_nav.send_directinput_key", return_value=True), \
             patch("tools.os_controls.focus_window", return_value=True):
            ui_res = nav.complete_ui_task(
                goal="Request Clearance",
                learned_recipe={"actions": [{"action": "KEYS", "keys": ["space"]}], "cleanup_keys": ["1"]},
                default_cleanup_keys=["1"],
                no_retry_on_failure=True,
                max_attempts=1,
                failure_callout="Request failed, no retry.",
            )
        self.assertEqual(ui_res["status"], "failed")
        self.assertEqual(ui_res["callout"], "Request failed, no retry.")
        self.assertEqual(len(vision_calls), 1)

        # Vision JSON config enforces thinking_budget=0 even when :low suffix was passed
        vcfg = nav._build_low_latency_json_config()
        self.assertEqual(vcfg.thinking_config.thinking_budget, 0)

        # 2. Game Mode disables thinking on routine turns & caps history at 16 entries
        engine = Engine(config_getter=lambda: {
            "primary_model_endpoint": "gemini-helium:high",
            "tier1_thinking_budget": 1024,
            "api": {"system_instruction": "Desktop prompt"},
        })
        engine.game_mgr = self.mgr
        if getattr(engine, "game_engine", None) is not None:
            engine.game_engine.manager = self.mgr
        self.mgr.add_game("Space Sim")
        self.mgr.set_active_profile("space_sim")
        self.mgr.set_game_mode(True, user_explicit=True)

        gm_cfg = engine._execute_turn_modular("where can I buy fuel")
        self.assertIsNotNone(gm_cfg.thinking_config)
        self.assertEqual(gm_cfg.thinking_config.thinking_budget, 0)

        # Verify Desktop mode leaves user's configured thinking untouched when Game Mode is off
        self.mgr.set_game_mode(False, user_explicit=True)
        desk_cfg = engine._execute_turn_modular("summarize this document")
        self.assertIsNotNone(desk_cfg.thinking_config)
        self.assertIsNotNone(desk_cfg.thinking_config.thinking_level)

        # Verify Game Mode history trimmer keeps <= 16 entries on clean user boundary
        fake_hist = []
        for i in range(25):
            fake_hist.append({"role": "user", "parts": [{"text": f"q{i}"}]})
            fake_hist.append({"role": "model", "parts": [{"text": f"a{i}"}]})
        fake_chat = MagicMock(_curated_history=list(fake_hist), _comprehensive_history=list(fake_hist))
        Engine._trim_game_mode_chat_history(fake_chat, max_turns=16)
        self.assertLessEqual(len(fake_chat._curated_history), 16)
        self.assertEqual(fake_chat._curated_history[0]["role"], "user")
        engine.shutdown()

    def test_docking_denied_and_unconfirmed_never_retry_and_surface_reason(self):
        import threading
        import time as _time
        from core.game_nav import UniversalGameNavigator
        from core.telemetry.base import NoOpTelemetryAdapter
        from core.game_macro_runner import resolve_ui_task_telemetry_config
        from core.game_engine import GameEngine

        # 1. complete_ui_task composes deny_callout + human-readable Reason and marks do_not_retry=True
        prof = {
            "display_name": "Elite Dangerous",
            "module_id": "elite_dangerous",
            "keybinds": {
                "nav panel": {"key": "1", "modifiers": []},
                "all stop": {"key": "x", "modifiers": []},
            },
            "learned_ui_recipes": {
                "request docking": {
                    "actions": [{"action": "KEYS", "keys": ["space"], "wait_ms": 200}],
                    "cleanup_keys": ["1"],
                }
            },
        }
        adapter_denied = NoOpTelemetryAdapter("elite_dangerous_64")
        cfg_denied = resolve_ui_task_telemetry_config("Request Docking", prof, telemetry_adapter=adapter_denied)
        nav = UniversalGameNavigator(client=MagicMock(), target_process="")

        def _fake_key_denied(k, duration_sec=0.05):
            if k == "space":
                def _emit():
                    _time.sleep(0.05)
                    adapter_denied.record_event_timestamp(
                        "DockingDenied",
                        {"Reason": "NoSpace", "StationName": "Jaques Station"},
                    )
                threading.Thread(target=_emit, daemon=True).start()
            return True

        with patch("core.game_nav.send_directinput_key", side_effect=_fake_key_denied), \
             patch("tools.os_controls.focus_window", return_value=True):
            res_denied = nav.complete_ui_task(
                goal="Request Docking",
                learned_recipe=prof["learned_ui_recipes"]["request docking"],
                verify_event_check=cfg_denied["verify_event_check"],
                deny_event_check=cfg_denied["deny_event_check"],
                default_cleanup_keys=cfg_denied["default_cleanup_keys"],
                instant_cleanup_before_verify=cfg_denied["instant_cleanup_before_verify"],
                instant_post_keys=cfg_denied["instant_post_keys"],
                verify_event_wait_ms=800,
                no_retry_on_failure=cfg_denied["no_retry_on_failure"],
                max_attempts=cfg_denied["max_attempts"],
                failure_callout=cfg_denied["failure_callout"],
                deny_callout=cfg_denied["deny_callout"],
            )
        self.assertEqual(res_denied["status"], "denied")
        self.assertTrue(res_denied["do_not_retry"])
        self.assertIn("Docking denied, Commander — no landing pads available.", res_denied["callout"])
        self.assertIn("NoSpace", res_denied["message"])
        self.assertIn("Do NOT retry", res_denied["message"])

        # 2. GameManager.trigger_action preserves denied & unconfirmed instead of falling back to 'ignored'
        self.mgr.add_game("Elite Dangerous")
        self.mgr.set_active_profile("elite_dangerous")
        denied_payload = {
            "status": "denied",
            "action": "request docking",
            "deny_reason": "NoSpace",
            "callout": "Docking denied, Commander — no landing pads available.",
            "message": "Docking denied, Commander — no landing pads available. (Reason: NoSpace).",
            "do_not_retry": True,
        }
        with patch.object(self.mgr.macro_runner, "execute_action", return_value=dict(denied_payload)):
            trig_denied = self.mgr.trigger_action("request docking")
        self.assertEqual(trig_denied["status"], "denied")
        self.assertTrue(trig_denied["do_not_retry"])
        self.assertIn("no landing pads available", trig_denied["callout"])

        unconfirmed_payload = {
            "status": "unconfirmed",
            "action": "request docking",
            "callout": "Docking request failed, Commander — check range and ask me again when ready.",
            "message": "Docking request failed, Commander — check range and ask me again when ready.",
            "do_not_retry": True,
        }
        with patch.object(self.mgr.macro_runner, "execute_action", return_value=dict(unconfirmed_payload)):
            trig_unconf = self.mgr.trigger_action("request docking")
        self.assertEqual(trig_unconf["status"], "unconfirmed")
        self.assertTrue(trig_unconf["do_not_retry"])

        # 3. Voice fast-path intercepts denied & unconfirmed cleanly (handled=True, skip_llm=True)
        ge = GameEngine(profiles_path=self.test_json)
        if ge.manager is not self.mgr:
            ge.manager.close()
        ge.manager = self.mgr
        for sample_payload, expected_substr in (
            (denied_payload, "no landing pads available"),
            (unconfirmed_payload, "check range"),
        ):
            with patch.object(self.mgr.macro_runner, "execute_action", return_value=dict(sample_payload)):
                ic_res = ge.intercept_voice_turn("Request docking.")
            self.assertTrue(ic_res.handled)
            self.assertTrue(ic_res.skip_llm)
            self.assertIn(expected_substr, ic_res.tts_message)

        # 4. trigger_game_action & complete_game_ui_task tool wrappers preserve do_not_retry & no-retry directive
        disp = ToolDispatcher()
        tools = register_game_tools(disp, self.mgr, engine=None)
        for sample_payload in (denied_payload, unconfirmed_payload):
            with patch.object(self.mgr.macro_runner, "execute_action", return_value=dict(sample_payload)):
                tool_res = tools["trigger_game_action"](phrase="request docking")
            self.assertIn(tool_res["status"], ("denied", "unconfirmed"))
            self.assertTrue(tool_res["do_not_retry"])
            self.assertIn("Do NOT retry", tool_res["message"])

    def test_trim_game_mode_chat_history_preserves_streamed_multi_chunk_turns(self):
        from core.engine import SolenethEngine as Engine

        # Simulate 4 user exchanges where each streamed model answer produced 12 separate Content chunks
        # (52 raw entries total — well above old raw-entry cap of 16, yet only 4 exchanges!)
        streamed_hist = []
        for i in range(4):
            streamed_hist.append({"role": "user", "parts": [{"text": f"turn {i} material trader loop"}]})
            for c in range(12):
                streamed_hist.append({"role": "model", "parts": [{"text": f"chunk {i}-{c}"}]})
        fake_chat = MagicMock(_curated_history=list(streamed_hist), _comprehensive_history=list(streamed_hist))
        removed = Engine._trim_game_mode_chat_history(fake_chat)
        self.assertEqual(removed, 0)
        self.assertEqual(len(fake_chat._curated_history), 52)
        self.assertEqual(fake_chat._curated_history[0]["parts"][0]["text"], "turn 0 material trader loop")

        # When 15 exchanges exist (above default 12 exchanges), keeps the latest 12 cleanly on a user boundary
        long_hist = []
        for i in range(15):
            long_hist.append({"role": "user", "parts": [{"text": f"u{i}"}]})
            long_hist.append({"role": "model", "parts": [{"text": f"m{i}a"}]})
            long_hist.append({"role": "model", "parts": [{"text": f"m{i}b"}]})
        long_chat = MagicMock(_curated_history=list(long_hist), _comprehensive_history=list(long_hist))
        Engine._trim_game_mode_chat_history(long_chat)
        self.assertEqual(long_chat._curated_history[0]["role"], "user")
        self.assertEqual(long_chat._curated_history[0]["parts"][0]["text"], "u3")


class TestNavigationFocusAndClickGuards(unittest.TestCase):
    def test_find_window_hwnd_alias_exported(self):
        from tools.os_controls import find_hwnd_by_query, find_window_hwnd
        self.assertIs(find_window_hwnd, find_hwnd_by_query)

    def test_find_hwnd_by_query_prefers_elite_game_over_browser_and_launcher(self):
        import tools.os_controls as osc

        windows = [
            (101, "Elite Dangerous | INARA - Google Chrome", "chrome.exe", 1001),
            (102, "Elite Dangerous Launcher", "EDLaunch.exe", 1002),
            (103, "Elite - Dangerous (CLIENT)", "EliteDangerous64.exe", 1003),
        ]
        by_hwnd = {h: (t, p, pid) for h, t, p, pid in windows}
        pid_to_name = {pid: p for _, _, p, pid in windows}

        def fake_enum(cb, _extra):
            for h, *_ in windows:
                cb(h, None)

        fake_win32gui = MagicMock()
        fake_win32gui.EnumWindows.side_effect = fake_enum
        fake_win32gui.GetWindowText.side_effect = lambda h: by_hwnd[h][0]
        fake_win32gui.IsWindowVisible.return_value = True
        fake_win32gui.GetClassName.return_value = "GameWindow"
        fake_win32gui.GetWindowLong.return_value = 0
        fake_win32gui.IsIconic.return_value = False
        fake_win32gui.GetWindowRect.return_value = (0, 0, 1280, 720)

        fake_win32process = MagicMock()
        fake_win32process.GetWindowThreadProcessId.side_effect = lambda h: (1, by_hwnd[h][2])

        def make_proc(pid):
            m = MagicMock()
            m.name.return_value = pid_to_name[pid]
            return m

        fake_psutil = MagicMock()
        fake_psutil.Process.side_effect = make_proc

        with patch.object(osc, "win32gui", fake_win32gui), \
             patch.object(osc, "win32process", fake_win32process), \
             patch.object(osc, "psutil", fake_psutil), \
             patch.object(osc, "_is_window_cloaked", return_value=False), \
             patch.object(osc, "ensure_thread_desktop"):
            self.assertEqual(osc.find_hwnd_by_query("Elite Dangerous"), 103)
            self.assertEqual(osc.find_hwnd_by_query("EliteDangerous64.exe"), 103)

    def test_resolve_preferred_game_process_prefers_runtime_over_launcher(self):
        from core.game_nav import resolve_preferred_game_process

        mod = {"executables": ["EliteDangerous64.exe", "EDLaunch.exe"]}
        self.assertEqual(
            resolve_preferred_game_process({"process_name": "EDLaunch.exe", "display_name": "Elite Dangerous"}, mod),
            "EliteDangerous64.exe",
        )
        self.assertEqual(
            resolve_preferred_game_process({"process_name": "", "display_name": "Elite Dangerous"}, mod),
            "EliteDangerous64.exe",
        )
        self.assertEqual(
            resolve_preferred_game_process({"process_name": "CustomClient.exe"}, mod),
            "CustomClient.exe",
        )

    def test_focus_game_window_safe_skips_when_already_foreground_and_disables_autolaunch(self):
        nav = GameNavigator(target_process="EliteDangerous64.exe")

        with patch.object(nav, "_resolve_target_hwnd_and_candidate", return_value=(777, "EliteDangerous64.exe")), \
             patch("win32gui.GetForegroundWindow", return_value=777), \
             patch("win32gui.GetWindowText", return_value="Elite - Dangerous (CLIENT)"), \
             patch("tools.os_controls.focus_window") as mock_focus:
            res = nav._focus_game_window_safe(wait_sec=0.0)
            self.assertEqual(res["status"], "already_focused")
            mock_focus.assert_not_called()

        with patch.object(nav, "_resolve_target_hwnd_and_candidate", return_value=(777, "EliteDangerous64.exe")), \
             patch("win32gui.GetForegroundWindow", return_value=999), \
             patch("tools.os_controls.focus_window", return_value={"status": "success", "hwnd": 777, "title": "Elite - Dangerous (CLIENT)"}) as mock_focus:
            res = nav._focus_game_window_safe(wait_sec=0.0)
            self.assertEqual(res["status"], "success")
            mock_focus.assert_called_once_with("EliteDangerous64.exe", auto_launch=False)

    def test_search_and_route_vision_fallback_respects_game_window_bounds(self):
        map_controls = {
            "search_routing": {
                "map_open_telemetry_field": "gui_focus",
                "map_open_telemetry_value": 6,
                "prefer_plot_key_first": True,
                "plot_bind_actions": ["ui panel select", "UI_Select"],
                "plot_visual_hint": "Plot Route button",
                "verify_telemetry_field": "route_destination",
                "verify_timeout_sec": 0.25,
                "input_method": "clipboard_paste",
                "open_wait_sec": 0.01,
                "select_result_wait_sec": 0.01,
            }
        }
        tel = MagicMock()
        tel.get_state.return_value = {"gui_focus": 6, "route_destination": ""}
        nav = GameNavigator(
            client=MockClient('{"found": true}'),
            target_process="EliteDangerous64.exe",
            map_controls=map_controls,
            keybinds={"ui panel select": {"key": "space", "device": "keyboard", "action_id": "UI_Select"}},
            telemetry_adapter=tel,
        )

        # VR mirror window occupies (100, 100) to (740, 460). Vision returns (1200, 700) outside bounds -> must refuse click.
        with patch.object(nav, "_focus_game_window_safe"), \
             patch.object(nav, "_get_target_window_rect", return_value=(100, 100, 740, 460)), \
             patch.object(nav, "locate_ui_element_point", return_value=(1200, 700)), \
             patch("tools.os_controls.send_directinput_combo"), \
             patch("core.game_nav.send_directinput_key"), \
             patch("core.game_nav.move_mouse_absolute") as mock_move, \
             patch("core.game_nav.click_mouse_button") as mock_click, \
             patch("tools.clipboard.set_clipboard_text", return_value=True), \
             patch("core.game_nav.time.sleep"):
            nav.search_and_route_destination("Sol")
            mock_move.assert_not_called()
            mock_click.assert_not_called()

        # Coordinates inside VR mirror window -> click proceeds normally.
        with patch.object(nav, "_focus_game_window_safe"), \
             patch.object(nav, "_get_target_window_rect", return_value=(100, 100, 740, 460)), \
             patch.object(nav, "locate_ui_element_point", return_value=(500, 300)), \
             patch("tools.os_controls.send_directinput_combo"), \
             patch("tools.os_controls.nudge_mouse_relative"), \
             patch("core.game_nav.send_directinput_key"), \
             patch("core.game_nav.move_mouse_absolute") as mock_move, \
             patch("core.game_nav.click_mouse_button") as mock_click, \
             patch("tools.clipboard.set_clipboard_text", return_value=True), \
             patch("core.game_nav.time.sleep"):
            nav.search_and_route_destination("Sol")
            mock_move.assert_called_with(500, 300)
            mock_click.assert_called_once()

    def test_route_to_map_bookmark_refuses_out_of_bounds_click_and_falls_back_to_system_search(self):
        client = MockClient(json.dumps({
            "state": "FOUND_BOOKMARK",
            "point": [900, 900],
            "bookmark_title": "Home Base",
            "system_name": "Sol",
        }))
        nav = GameNavigator(
            client=client,
            target_process="EliteDangerous64.exe",
            map_controls={"search_routing": {"verify_telemetry_field": "route_destination"}},
        )

        with patch.object(nav, "_focus_game_window_safe"), \
             patch.object(nav, "capture_viewport", return_value=(b"fake", 1920, 1080)), \
             patch.object(nav, "is_map_screen", return_value=True), \
             patch.object(nav, "_get_target_window_rect", return_value=(100, 100, 740, 460)), \
             patch("core.game_nav.move_mouse_absolute") as mock_move, \
             patch("core.game_nav.click_mouse_button") as mock_click, \
             patch.object(nav, "search_and_route_destination", return_value={"status": "success", "destination": "Sol"}) as mock_fallback:
            res = nav.route_to_map_bookmark(1, category="favorites")
            mock_move.assert_not_called()
            mock_click.assert_not_called()
            mock_fallback.assert_called_once_with(destination_name="Sol", target_process="EliteDangerous64.exe")
            self.assertEqual(res["status"], "success")
            self.assertEqual(res["bookmark_title"], "Home Base")


class TestKeyboardGameBookmarks(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.mkdtemp(prefix="soleneth_gbm_")
        self.profiles_path = os.path.join(self.temp_dir, "games_profiles.json")
        self.mgr = GameManager(profiles_path=self.profiles_path)
        self.mgr.add_game("Elite Dangerous", "EliteDangerous64.exe")
        self.mgr.set_active_profile("elite_dangerous")

        ed_path = os.path.join(
            os.path.dirname(os.path.dirname(os.path.dirname(__file__))),
            "assets",
            "game_modules",
            "elite_dangerous",
            "module.json",
        )
        with open(ed_path, "r", encoding="utf-8") as fh:
            self.ed_mod = json.load(fh)
        self.ed_keybinds = {
            "open galaxy map": {"key": "g", "modifiers": ["shift"], "device": "keyboard", "action_id": "GalaxyMapOpen"},
            "ui panel left": {"key": "left", "modifiers": [], "device": "keyboard", "action_id": "UI_Left"},
            "ui panel right": {"key": "right", "modifiers": [], "device": "keyboard", "action_id": "UI_Right"},
            "ui panel down": {"key": "down", "modifiers": [], "device": "keyboard", "action_id": "UI_Down"},
            "ui panel select": {"key": "space", "modifiers": [], "device": "keyboard", "action_id": "UI_Select"},
        }

    def tearDown(self):
        import shutil
        self.mgr.close()
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_ed_module_json_is_keyboard_only_and_validates(self):
        from core.game_modules import validate_game_module
        ok, sanitized, err = validate_game_module(self.ed_mod)
        self.assertTrue(ok, f"module.json invalid: {err}")
        sr = sanitized["map_controls"]["search_routing"]
        self.assertNotIn("search_box_visual_hint", sr)
        self.assertNotIn("plot_visual_hint", sr)
        self.assertNotIn("target_visual_hint", sr)
        bm = sanitized["map_controls"]["bookmarks"]
        self.assertTrue(bm["keyboard_navigation"]["enabled"])

    def test_game_bookmarks_crud_and_preferred_name_resolution(self):
        res = self.mgr.save_game_bookmark(
            "elite_dangerous",
            preferred_name="Home System",
            category="system",
            slot=2,
            in_game_name="Boewnst KS-S C20-959",
            notes="Main base",
        )
        self.assertTrue(res["success"])
        bm = res["bookmark"]
        self.assertEqual(bm["category"], "systems")
        self.assertEqual(bm["category_label"], "Systems")
        self.assertEqual(bm["slot"], 2)

        self.assertEqual(self.mgr.resolve_game_bookmark_query("elite_dangerous", "my home system")["id"], bm["id"])
        self.assertEqual(self.mgr.resolve_game_bookmark_query("elite_dangerous", "Boewnst KS-S C20-959")["id"], bm["id"])
        self.assertEqual(self.mgr.resolve_game_bookmark_query("elite_dangerous", "Home System")["id"], bm["id"])
        self.assertIsNone(self.mgr.resolve_game_bookmark_query("elite_dangerous", "Beagle Point"))

        # Context includes saved Game Bookmarks & respects module search_bar default
        self.mgr.set_game_mode(True, user_explicit=True)
        prof = self.mgr.get_profile("elite_dangerous")
        prof.pop("navigation_mode", None)
        ctx = self.mgr.get_active_game_context()
        self.assertIn("SAVED GAME BOOKMARKS", ctx)
        self.assertIn('"Home System"', ctx)
        self.assertIn("PROTOCOL: SEARCH_BAR", ctx)

        del_res = self.mgr.delete_game_bookmark("elite_dangerous", bm["id"])
        self.assertTrue(del_res["success"])
        self.assertEqual(len(self.mgr.get_game_bookmarks("elite_dangerous")), 0)

    def _run_kb_bookmark(self, category, slot, map_already_open=False, tel_state_seq=None):
        events = []

        def fake_key(k, duration_sec=0.08):
            events.append(("key", k, round(duration_sec, 2)))
            return True

        def fake_combo(mods, k, hold_duration=0.08):
            events.append(("combo", "+".join(mods) + "+" + k, round(hold_duration, 2)))
            return True

        tel = MagicMock()
        if tel_state_seq is not None:
            tel.get_state.side_effect = tel_state_seq
        else:
            tel.get_state.return_value = {"gui_focus": 6 if map_already_open else 0, "route_destination": ""}

        nav = GameNavigator(
            client=None,
            target_process="EliteDangerous64.exe",
            map_controls=self.ed_mod["map_controls"],
            keybinds=self.ed_keybinds,
            telemetry_adapter=tel,
        )
        with patch.object(nav, "_focus_game_window_safe"), \
             patch("core.game_nav.send_directinput_key", side_effect=fake_key), \
             patch("tools.os_controls.send_directinput_combo", side_effect=fake_combo), \
             patch("core.game_nav.move_mouse_absolute") as mock_move, \
             patch("core.game_nav.click_mouse_button") as mock_click, \
             patch("core.game_nav.time.sleep"):
            res = nav.route_to_map_bookmark(slot, category=category, bookmark_label="Test BM")
            mock_move.assert_not_called()
            mock_click.assert_not_called()
        return res, events

    def test_exact_keyboard_sequence_favorites_slot_1(self):
        seq = [
            {"gui_focus": 0, "route_destination": ""},
            {"gui_focus": 6, "route_destination": "Col 285 Sector SJ-Q d5-68"},
        ]
        res, events = self._run_kb_bookmark("favorites", 1, tel_state_seq=seq)
        self.assertEqual(res["status"], "success")
        self.assertEqual(res["method"], "keyboard")
        self.assertTrue(res["verified"])
        names = [e[1] for e in events]
        self.assertEqual(names, ["shift+g", "left", "space", "right", "right", "space", "shift+g"])
        self.assertEqual(events[5][2], 1.25)

    def test_exact_keyboard_sequence_systems_slot_2(self):
        seq = [
            {"gui_focus": 0, "route_destination": ""},
            {"gui_focus": 6, "route_destination": "Boewnst KS-S C20-959"},
        ]
        res, events = self._run_kb_bookmark("systems", 2, tel_state_seq=seq)
        self.assertEqual(res["status"], "success")
        self.assertTrue(res["verified"])
        names = [e[1] for e in events]
        self.assertEqual(names, ["shift+g", "left", "space", "right", "down", "space", "down", "space", "shift+g"])
        self.assertEqual(events[7][2], 1.25)

    def test_exact_keyboard_sequence_bodies_slot_1(self):
        seq = [
            {"gui_focus": 0, "route_destination": ""},
            {"gui_focus": 6, "route_destination": "HIP 16613"},
        ]
        res, events = self._run_kb_bookmark("bodies", 1, tel_state_seq=seq)
        self.assertEqual(res["status"], "success")
        names = [e[1] for e in events]
        self.assertEqual(names, ["shift+g", "left", "space", "right", "down", "down", "space", "space", "shift+g"])
        self.assertEqual(events[7][2], 1.25)

    def test_already_open_map_reopens_for_clean_focus(self):
        seq = [
            {"gui_focus": 6, "route_destination": ""},
            {"gui_focus": 6, "route_destination": "Sol"},
        ]
        res, events = self._run_kb_bookmark("favorites", 1, map_already_open=True, tel_state_seq=seq)
        self.assertEqual(res["status"], "success")
        names = [e[1] for e in events]
        self.assertEqual(names[:2], ["shift+g", "shift+g"])

    def test_missing_keybinds_aborts_without_sending_keys(self):
        nav = GameNavigator(
            client=None,
            target_process="EliteDangerous64.exe",
            map_controls=self.ed_mod["map_controls"],
            keybinds={},
        )
        with patch.object(nav, "_focus_game_window_safe"), \
             patch("core.game_nav.send_directinput_key") as mock_k, \
             patch("tools.os_controls.send_directinput_combo") as mock_c:
            res = nav.route_to_map_bookmark(2, category="systems")
            self.assertEqual(res["status"], "missing_keybinds")
            mock_k.assert_not_called()
            mock_c.assert_not_called()

    def test_tools_route_by_preferred_name_and_intercept_search_route(self):
        self.mgr.save_game_bookmark(
            "elite_dangerous",
            preferred_name="Home System",
            category="systems",
            slot=2,
            in_game_name="Boewnst KS-S C20-959",
        )
        disp = ToolDispatcher()
        tools = register_game_tools(disp, self.mgr, engine=None)

        with patch("core.game_nav.GameNavigator.route_to_map_bookmark", return_value={"status": "success", "method": "keyboard", "destination": "Boewnst KS-S C20-959"}) as mock_bm:
            r1 = tools["search_and_route_destination"](destination_name="my home system")
            self.assertEqual(r1["status"], "success")
            mock_bm.assert_called_once_with(
                bookmark_number=2,
                category="systems",
                bookmark_label="Home System",
                in_game_name="Boewnst KS-S C20-959",
            )

        with patch("core.game_nav.GameNavigator.route_to_map_bookmark", return_value={"status": "success", "method": "keyboard", "destination": "Boewnst KS-S C20-959"}) as mock_bm2:
            r2 = tools["route_to_map_bookmark"](bookmark_name="home system")
            self.assertEqual(r2["status"], "success")
            mock_bm2.assert_called_once_with(
                bookmark_number=2,
                category="systems",
                bookmark_label="Home System",
                in_game_name="Boewnst KS-S C20-959",
            )

    def test_gui_bridge_game_bookmarks_and_panel_actions(self):
        bridge = GUIBridge(engine=None)
        bridge.game_mgr = self.mgr

        save_res = bridge.panel_companion_action("save_game_bookmark", {
            "game_id": "elite_dangerous",
            "preferred_name": "Lone Wolf",
            "category": "favorites",
            "slot": 1,
            "in_game_name": "LONE WOLF T9J-44F",
        })
        self.assertTrue(save_res["ok"])
        self.assertEqual(save_res["action"], "save_game_bookmark")
        bid = save_res["bookmark"]["id"]

        list_res = bridge.panel_companion_action("list_game_bookmarks", {"game_id": "elite_dangerous"})
        self.assertTrue(list_res["ok"])
        self.assertEqual(len(list_res["bookmarks"]), 1)
        self.assertTrue(list_res["keyboard_enabled"])

        del_res = bridge.panel_companion_action("delete_game_bookmark", {"game_id": "elite_dangerous", "bookmark_id": bid})
        self.assertTrue(del_res["ok"])
        self.assertEqual(len(del_res["bookmarks"]), 0)


class TestSearchResultRetry(unittest.TestCase):
    def setUp(self):
        ed_path = os.path.join(
            os.path.dirname(os.path.dirname(os.path.dirname(__file__))),
            "assets",
            "game_modules",
            "elite_dangerous",
            "module.json",
        )
        with open(ed_path, "r", encoding="utf-8") as fh:
            self.ed_mod = json.load(fh)
        self.ed_keybinds = {
            "open galaxy map": {"key": "g", "modifiers": ["shift"], "device": "keyboard", "action_id": "GalaxyMapOpen"},
            "ui panel up": {"key": "up", "modifiers": [], "device": "keyboard", "action_id": "UI_Up"},
            "ui panel down": {"key": "down", "modifiers": [], "device": "keyboard", "action_id": "UI_Down"},
            "ui panel select": {"key": "space", "modifiers": [], "device": "keyboard", "action_id": "UI_Select"},
            "galaxy cam yaw left": {"key": "q", "modifiers": [], "device": "keyboard", "action_id": "CamYawLeft"},
        }

    def _make_nav(self, tel):
        import copy
        mc = copy.deepcopy(self.ed_mod["map_controls"])
        mc["search_routing"]["verify_timeout_sec"] = 0.05
        return GameNavigator(
            client=None,
            target_process="EliteDangerous64.exe",
            map_controls=mc,
            keybinds=self.ed_keybinds,
            telemetry_adapter=tel,
        )

    def _run_search(self, nav, dest, attempt_routes):
        """
        Simulates telemetry returning `attempt_routes[i]` after the i-th plot key hold
        (keys recorded per attempt by splitting on plot hold duration == 1.25s).
        """
        state = {"star_system": "Col 285 Sector SJ-Q d5-68", "gui_focus": 0, "route_destination": "", "route_jumps": 0}
        plot_count = {"n": 0}
        down_counts = []
        cur_attempt_downs = {"c": 0}
        events = []

        def fake_key(k, duration_sec=0.08):
            events.append((k, round(duration_sec, 2)))
            if k == "down":
                cur_attempt_downs["c"] += 1
            elif k == "space" and round(duration_sec, 2) == 1.25:
                down_counts.append(cur_attempt_downs["c"])
                cur_attempt_downs["c"] = 0
                idx = plot_count["n"]
                plot_count["n"] += 1
                if idx < len(attempt_routes):
                    state["route_destination"] = attempt_routes[idx]
                    state["route_jumps"] = 4
            return True

        def fake_combo(mods, k, hold_duration=0.08):
            events.append(("+".join(mods) + "+" + k, round(hold_duration, 2)))
            return True

        nav.telemetry_adapter.get_state.side_effect = lambda: dict(state)

        with patch.object(nav, "_focus_game_window_safe"), \
             patch("core.game_nav.send_directinput_key", side_effect=fake_key), \
             patch("tools.os_controls.send_directinput_combo", side_effect=fake_combo), \
             patch("tools.clipboard.set_clipboard_text", return_value=True), \
             patch("core.game_nav.time.sleep"):
            res = nav.search_and_route_destination(dest)
        return res, down_counts, events

    def test_ed_module_result_retry_config_validates(self):
        from core.game_modules import validate_game_module
        ok, sanitized, err = validate_game_module(self.ed_mod)
        self.assertTrue(ok, f"module.json invalid: {err}")
        retry = sanitized["map_controls"]["search_routing"]["result_retry"]
        self.assertTrue(retry["enabled"])
        self.assertEqual(retry["max_attempts"], 6)
        self.assertEqual(retry["max_no_change_attempts"], 2)

    def test_sol_retries_past_solibamba_and_verifies(self):
        tel = MagicMock()
        nav = self._make_nav(tel)
        res, down_counts, events = self._run_search(nav, "Sol", ["Solibamba", "Sol"])
        self.assertEqual(res["status"], "success")
        self.assertTrue(res["verified"])
        self.assertEqual(res["attempts"], 2)
        self.assertEqual(res["mismatched_systems"], ["Solibamba"])
        self.assertEqual(down_counts, [1, 2])
        self.assertEqual(events[-1][0], "shift+g")

    def test_no_change_stops_after_2_consecutive_attempts(self):
        tel = MagicMock()
        nav = self._make_nav(tel)
        res, down_counts, _ = self._run_search(nav, "Sol", ["", "", "", "", "", ""])
        self.assertEqual(res["status"], "partial")
        self.assertFalse(res["verified"])
        self.assertEqual(res["attempts"], 2)
        self.assertEqual(down_counts, [1, 2])

    def test_max_attempts_caps_at_6_on_repeated_mismatches(self):
        tel = MagicMock()
        nav = self._make_nav(tel)
        wrongs = ["Solibamba", "Solati", "Sola", "Solitude", "Solstice", "Solaris", "Sol"]
        res, down_counts, _ = self._run_search(nav, "Sol", wrongs)
        self.assertEqual(res["status"], "partial")
        self.assertFalse(res["verified"])
        self.assertEqual(res["attempts"], 6)
        self.assertEqual(down_counts, [1, 2, 3, 4, 5, 6])
        self.assertEqual(res["mismatched_systems"], wrongs[:6])
        self.assertIn("Solibamba", res["message"])

    def test_mismatch_resets_consecutive_no_change_counter(self):
        tel = MagicMock()
        nav = self._make_nav(tel)
        res, down_counts, _ = self._run_search(nav, "Sol", ["", "Solibamba", "Sol"])
        self.assertEqual(res["status"], "success")
        self.assertTrue(res["verified"])
        self.assertEqual(res["attempts"], 3)
        self.assertEqual(down_counts, [1, 2, 3])

    def test_already_in_target_system_short_circuits(self):
        tel = MagicMock()
        tel.get_state.return_value = {"star_system": "Sol", "gui_focus": 0}
        nav = self._make_nav(tel)
        with patch.object(nav, "_focus_game_window_safe"), \
             patch("core.game_nav.send_directinput_key") as mock_k, \
             patch("tools.os_controls.send_directinput_combo") as mock_c, \
             patch("tools.clipboard.set_clipboard_text", return_value=True):
            res = nav.search_and_route_destination("Sol")
        self.assertEqual(res["status"], "success")
        self.assertTrue(res["already_in_system"])
        mock_k.assert_not_called()
        mock_c.assert_not_called()


class TestSyntheticInputTagGuard(unittest.TestCase):
    def test_send_scancode_event_stamps_soleneth_tag(self):
        import ctypes
        import tools.os_controls as osc

        captured = []

        def fake_send_input(_n, inp_ptr, _cb):
            inp_obj = ctypes.cast(inp_ptr, ctypes.POINTER(osc.INPUT)).contents
            captured.append(inp_obj.ki.dwExtraInfo)
            return 1

        with patch("core.screen_stream.ensure_thread_desktop"), \
             patch.object(osc, "ensure_thread_desktop"), \
             patch("ctypes.windll.user32.SendInput", side_effect=fake_send_input):
            osc._send_scancode_event(0x39, 0)
        self.assertEqual(captured, [osc.SOLENETH_SYNTHETIC_INPUT_TAG])

    def test_hotkey_manager_ignores_soleneth_synthetic_keystrokes(self):
        import ctypes
        from core.hotkey_manager import HotkeyManager, KBDLLHOOKSTRUCT, WM_KEYDOWN, SOLENETH_SYNTHETIC_INPUT_TAG

        hm = HotkeyManager()
        hm._running = True
        hm.enabled = True
        hm.target_vk = 0x20  # Space
        hm.target_modifiers = []
        hm.on_ptt_press = MagicMock()
        hm.on_ptt_down = MagicMock()

        def _fire(extra_info):
            kb = KBDLLHOOKSTRUCT(vkCode=0x20, scanCode=0x39, flags=0, time=0, dwExtraInfo=extra_info)
            with patch("ctypes.windll.user32.CallNextHookEx", return_value=0), \
                 patch.object(hm, "_is_soleneth_foreground", return_value=False), \
                 patch.object(hm, "_dispatch_callback") as mock_disp:
                hm._low_level_keyboard_proc(0, WM_KEYDOWN, ctypes.addressof(kb))
                return mock_disp.call_count

        # Soleneth's own Space keystroke must be ignored
        self.assertEqual(_fire(SOLENETH_SYNTHETIC_INPUT_TAG), 0)
        # Physical Space keystroke (dwExtraInfo == 0) must still dispatch PTT
        self.assertGreater(_fire(0), 0)


if __name__ == "__main__":
    unittest.main()
