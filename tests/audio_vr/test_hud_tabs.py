"""
Tests for Work Order E: Agnostic HUD Tabs (`hud.html`), Multi-Input Tab Cycling,
Voice Fast-Path Routing & Overrides, and Elite Dangerous `hud.html` Structure.
"""

import asyncio
import ctypes
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from tests._helpers import REPO_ROOT


class TestHudTabsSystem(unittest.TestCase):
    def test_get_game_hud_panel_discovery_and_overrides(self):
        from core.game_modules import get_game_hud_panel, resolve_hud_tab_voice_commands

        ed = get_game_hud_panel("elite_dangerous")
        self.assertTrue(ed["has_panel"])
        self.assertIsInstance(ed["html"], str)
        self.assertIn("pane-construction", ed["html"])
        self.assertIn("pane-blueprints", ed["html"])
        tab_ids = [t["id"] for t in ed["hud_tabs"]]
        self.assertEqual(tab_ids, ["route", "construction", "blueprints"])
        self.assertTrue(all(t["hide_chat_input"] for t in ed["hud_tabs"]))
        self.assertIn("hud construction", ed["hud_tab_aliases"]["construction"])
        self.assertIn("hud blueprint", ed["hud_tab_aliases"]["blueprints"])

        # User per-game override supersedes module default cleanly
        prof = {
            "module_id": "elite_dangerous",
            "hud_tab_voice_commands": {
                "construction": ["build list", "colony haul"],
            },
        }
        resolved = resolve_hud_tab_voice_commands("elite_dangerous", profile=prof)
        self.assertEqual(resolved["construction"], ["build list", "colony haul"])
        # Non-overridden tabs retain module defaults
        self.assertIn("hud blueprint", resolved["blueprints"])
        self.assertIn("hud chat", resolved["chat"])

        # Game without hud.html returns has_panel=False
        cd = get_game_hud_panel("crimson_desert")
        self.assertFalse(cd["has_panel"])
        self.assertEqual(cd["hud_tabs"], [])

    def test_voice_fast_path_and_no_vr_preset_collision(self):
        from core.engine import SolenethEngine
        from core.game_engine import GameEngine
        from core.game_manager import GameManager

        with tempfile.TemporaryDirectory() as tmp:
            gm = GameManager(games_dir=tmp)
            gm.data["profiles"]["elite_dangerous"] = {
                "display_name": "Elite Dangerous",
                "module_id": "elite_dangerous",
                "executable": "EliteDangerous64.exe",
            }
            gm.data["active_profile"] = "elite_dangerous"
            gm.game_mode_enabled = True
            gm.is_game_mode_active = lambda: True

            fake_engine = MagicMock()
            ge = GameEngine.__new__(GameEngine)
            ge.manager = gm
            ge.engine = fake_engine
            ge.trigger_engine = MagicMock()
            ge.active_extensions = {}

            for phrase, expected_tab in (
                ("HUD Construction", "construction"),
                ("HUD Blueprint", "blueprints"),
                ("HUD Chat", "chat"),
                ("switch HUD to Construction", "construction"),
                ("switch HUD to Blueprints", "blueprints"),
            ):
                fake_engine.notify.reset_mock()
                res = ge.intercept_voice_turn(phrase, agent_name="Soleneth")
                self.assertTrue(res.handled, f"Expected handled for '{phrase}'")
                self.assertEqual(res.action_type, "hud_switch_tab")
                self.assertTrue(res.skip_llm)
                self.assertEqual(res.details["tab"], expected_tab)
                fake_engine.notify.assert_called_with(
                    "hud_switch_tab",
                    {"game_id": "elite_dangerous", "tab": expected_tab},
                )

            # Verify _maybe_handle_vr_hud_voice_command yields to match_hud_tab_voice_command
            eng = SolenethEngine.__new__(SolenethEngine)
            eng.game_engine = ge
            eng.vr_hud_handler = MagicMock()
            eng.notify = MagicMock()
            handled_by_vr = asyncio.run(
                eng._maybe_handle_vr_hud_voice_command("switch HUD to Construction", agent_name="Soleneth")
            )
            self.assertFalse(handled_by_vr)
            eng.vr_hud_handler.assert_not_called()

            # Verify user-edited per-game override in profile overrides module default
            set_res = gm.set_hud_tab_voice_commands(
                "elite_dangerous",
                {"blueprints": ["engineering wishlist"]},
            )
            self.assertTrue(set_res["success"])
            res_ov = ge.intercept_voice_turn("open engineering wishlist", agent_name="Soleneth")
            self.assertTrue(res_ov.handled)
            self.assertEqual(res_ov.action_type, "hud_switch_tab")
            self.assertEqual(res_ov.details["tab"], "blueprints")

            # Old module default alias for overridden tab should no longer hijack once overridden
            res_old = ge.match_hud_tab_voice_command("HUD Blueprint", agent_name="Soleneth")
            self.assertIsNone(res_old)

    def test_hotkey_manager_multi_binding_controller_poller_and_start(self):
        from core.hotkey_manager import HotkeyManager, KBDLLHOOKSTRUCT, WM_KEYDOWN, WM_KEYUP

        tab_cycles = []
        ptt_events = []
        gm_active = [True]

        hm = HotkeyManager(
            on_ptt_change=lambda v: ptt_events.append(("hold", v)),
            on_ptt_toggle=lambda: ptt_events.append(("toggle", True)),
            on_hud_tab_cycle=lambda: tab_cycles.append("cycle"),
            is_game_mode_active=lambda: gm_active[0],
        )
        # Always-On voice mode (self.enabled == False), Game-Mode-gated HOTAS/controller tab cycle
        hm.update_config(
            audio_cfg={"mode": "always_on", "ptt_controller_binding": "joy:0:3"},
            ui_cfg={
                "hud_tab_cycle_hotkey": "Ctrl+Tab",
                "hud_tab_cycle_vk": 0x09,
                "hud_tab_cycle_modifiers": ["Control"],
                "hud_tab_cycle_controller_binding": "joy:1:5",
                "hud_tab_cycle_controller_display": "Controller 2 · Btn 6",
            },
        )
        self.assertFalse(hm.enabled)
        self.assertTrue(hm._has_any_controller_binding())

        # Simulate pressing joy:1:5 -> fires on rising edge when Game Mode active, even with audio_mode=always_on
        pressed_set = set()
        hm._is_binding_pressed = lambda binding, mask, x, w: str(binding).lower() in pressed_set

        pressed_set.add("joy:1:5")
        hm._poll_controller_slots_once(None, None)
        # Held down -> should NOT re-fire on second tick
        hm._poll_controller_slots_once(None, None)
        self.assertEqual(len(tab_cycles), 1)

        # Release, disable Game Mode, press again -> fires universally across desktop & games
        pressed_set.clear()
        hm._poll_controller_slots_once(None, None)
        gm_active[0] = False
        pressed_set.add("joy:1:5")
        hm._poll_controller_slots_once(None, None)
        # Held down -> should NOT re-fire on second tick
        hm._poll_controller_slots_once(None, None)
        self.assertEqual(len(tab_cycles), 2)

        # PTT still works independently when audio.mode == "ptt"
        pressed_set.clear()
        hm._poll_controller_slots_once(None, None)
        hm.update_config(
            audio_cfg={"mode": "ptt", "ptt_type": "hold", "ptt_controller_binding": "joy:0:3"},
            ui_cfg={
                "hud_tab_cycle_hotkey": "Ctrl+Tab",
                "hud_tab_cycle_vk": 0x09,
                "hud_tab_cycle_modifiers": ["Control"],
                "hud_tab_cycle_controller_binding": "joy:1:5",
            },
        )
        self.assertTrue(hm.enabled)
        pressed_set.add("joy:0:3")
        hm._poll_controller_slots_once(None, None)
        pressed_set.clear()
        hm._poll_controller_slots_once(None, None)
        self.assertEqual(ptt_events, [("hold", True), ("hold", False)])

        # Verify universal keyboard hook for hud_tab_cycle_vk (fires in both desktop and Game Mode)
        hm._running = True
        hm._check_modifiers = lambda mods: mods == ["Control"]
        kb = KBDLLHOOKSTRUCT(vkCode=0x09, scanCode=0, flags=0, time=0, dwExtraInfo=None)
        ptr = ctypes.addressof(kb)
        with patch("ctypes.windll.user32.CallNextHookEx", return_value=0):
            gm_active[0] = False
            hm._low_level_keyboard_proc(0, WM_KEYDOWN, ptr)
            hm._low_level_keyboard_proc(0, WM_KEYUP, ptr)
            self.assertEqual(len(tab_cycles), 3)

            gm_active[0] = True
            hm._low_level_keyboard_proc(0, WM_KEYDOWN, ptr)
            hm._low_level_keyboard_proc(0, WM_KEYUP, ptr)
            self.assertEqual(len(tab_cycles), 4)

        # Verify start() launches gamepad poller when joy:* or hud_tab_cycle_controller_binding is configured
        hm._running = False
        with patch("threading.Thread") as mock_thread, patch.object(hm, "_ensure_gamepad_thread") as mock_gp:
            mock_thread.return_value = MagicMock()
            hm._ready_event.set()
            hm.config_getter = lambda: {
                "audio": {"mode": "always_on"},
                "ui": {"hud_tab_cycle_controller_binding": "joy:1:5"},
            }
            hm.start()
            mock_gp.assert_called_once()
            hm._running = False

    def test_overlay_and_elite_hud_html_structure_and_csp(self):
        overlay_html = (REPO_ROOT / "ui" / "static" / "overlay.html").read_text(encoding="utf-8")
        self.assertIn('id="hudTabBar"', overlay_html)
        self.assertIn('id="hudModuleFrame"', overlay_html)
        self.assertIn('sandbox="allow-scripts"', overlay_html)
        self.assertIn('get_game_hud_panel', overlay_html)
        self.assertIn('get_hud_game_telemetry', overlay_html)
        self.assertIn('hud_switch_tab', overlay_html)
        self.assertIn('hud_cycle_tab', overlay_html)
        self.assertIn('body.mode-mini .hud-tab-bar', overlay_html)
        self.assertIn('body.mode-dot .hud-tab-bar', overlay_html)
        self.assertNotIn('id="actionRow"', overlay_html)
        self.assertNotIn('id="agentActionText"', overlay_html)
        self.assertNotIn("previewHudGameId", overlay_html)

        hud_html = (REPO_ROOT / "assets" / "game_modules" / "elite_dangerous" / "hud.html").read_text(encoding="utf-8")
        self.assertIn("color-scheme: dark", hud_html)
        self.assertIn("background: transparent", hud_html)
        self.assertIn("pane-construction", hud_html)
        self.assertIn("pane-blueprints", hud_html)
        self.assertIn("All Projects", hud_html)
        self.assertIn("station_project_matches", hud_html)
        self.assertIn("ed_material_trades", hud_html)
        # Zero external CDN URLs or forbidden bridge/network calls
        self.assertIsNone(re.search(r"https?://", hud_html, re.IGNORECASE))
        self.assertNotIn("fetch(", hud_html)
        self.assertNotIn("pywebview", hud_html.lower())
        self.assertNotIn("XMLHttpRequest", hud_html)
        self.assertNotIn("WebSocket", hud_html)

    def test_index_html_hud_tabs_strictly_inside_vr_subtab(self):
        from html.parser import HTMLParser

        index_html = (REPO_ROOT / "ui" / "static" / "index.html").read_text(encoding="utf-8")
        self.assertEqual(index_html.count('data-game-section="hud_tabs"'), 1)
        self.assertEqual(index_html.count('id="table-game-hud-tabs"'), 1)
        self.assertEqual(index_html.count('id="tbody-game-hud-tabs"'), 1)
        self.assertEqual(index_html.count('id="hudTabCycleKeybindBtn"'), 1)
        self.assertEqual(index_html.count('id="hudTabCycleControllerBindBtn"'), 1)
        self.assertEqual(index_html.count('id="btnResetGameHudTabVoice"'), 1)

        # Parse tag nesting to verify hud_tabs is strictly inside #game-subtab-vr and outside #gameVrOverrideBody
        class _TreeFinder(HTMLParser):
            def __init__(self):
                super().__init__()
                self.stack = []
                self.hud_tabs_ancestors = None
                self.table_ancestors = None

            def handle_starttag(self, tag, attrs):
                attr_map = dict(attrs)
                self.stack.append((tag, attr_map.get("id", ""), attr_map.get("data-game-section", "")))
                if attr_map.get("data-game-section") == "hud_tabs":
                    self.hud_tabs_ancestors = list(self.stack)
                if attr_map.get("id") == "tbody-game-hud-tabs":
                    self.table_ancestors = list(self.stack)

            def handle_endtag(self, tag):
                for i in range(len(self.stack) - 1, -1, -1):
                    if self.stack[i][0] == tag:
                        del self.stack[i:]
                        break

        parser = _TreeFinder()
        parser.feed(index_html)
        self.assertIsNotNone(parser.hud_tabs_ancestors)
        ancestor_ids = [item[1] for item in parser.hud_tabs_ancestors]
        self.assertIn("game-subtab-vr", ancestor_ids)
        self.assertNotIn("gameVrOverrideBody", ancestor_ids)
        for other_sub in ("game-subtab-settings", "game-subtab-intel", "game-subtab-plotter", "game-subtab-controls", "game-subtab-memory", "game-subtab-lexicon", "game-subtab-third_party"):
            self.assertNotIn(other_sub, ancestor_ids)
        self.assertIsNotNone(parser.table_ancestors)
        self.assertIn("game-subtab-vr", [item[1] for item in parser.table_ancestors])

        # Verify Game Mode Focus Keybind UI was removed
        self.assertNotIn('id="gameModeKeybindBtn"', index_html)

        # Verify games_tab.js renders Edit only (no Test or Delete) in the HUD tabs table
        games_js = (REPO_ROOT / "ui" / "static" / "games_tab.js").read_text(encoding="utf-8")
        self.assertIn("formatHudTabDisplayLabel", games_js)
        self.assertNotIn("test_game_hud_tab", games_js)
        self.assertIn("reset_game_hud_tab_settings", games_js)
        start_idx = games_js.index("function renderGameHudTabSettings")
        end_idx = games_js.index("async function refreshGameHudTabSettings")
        render_block = games_js[start_idx:end_idx]
        self.assertNotIn("'Test'", render_block)
        self.assertIn("'Edit'", render_block)
        self.assertNotIn("'Delete'", render_block)

    def test_gui_bridge_hud_tab_settings_crud_and_voice_refresh(self):
        from core.game_engine import GameEngine
        from core.game_manager import GameManager
        from core.gui_bridge import GUIBridge

        with tempfile.TemporaryDirectory() as tmp:
            gm = GameManager(games_dir=tmp)
            gm.data["profiles"]["elite_dangerous"] = {
                "display_name": "Elite Dangerous",
                "module_id": "elite_dangerous",
                "executable": "EliteDangerous64.exe",
            }
            gm.data["active_profile"] = "elite_dangerous"
            gm.game_mode_enabled = True
            gm.is_game_mode_active = lambda: True
            gm.save_profile("elite_dangerous")

            bridge = GUIBridge.__new__(GUIBridge)
            bridge.game_mgr = gm
            bridge._config = {"ui": {}}
            bridge._config_lock = MagicMock()
            bridge._config_lock.__enter__ = lambda s: None
            bridge._config_lock.__exit__ = lambda s, *a: None
            bridge.get_raw_config = lambda: bridge._config

            ge = GameEngine.__new__(GameEngine)
            ge.manager = gm
            ge.engine = MagicMock()
            ge.trigger_engine = MagicMock()
            ge.active_extensions = {}

            res0 = bridge.get_game_hud_tab_settings("elite_dangerous")
            self.assertTrue(res0["success"])
            self.assertTrue(res0["has_panel"])
            self.assertEqual([t["id"] for t in res0["hud_tabs"]], ["route", "construction", "blueprints"])
            self.assertIn("hud chat", res0["voice_commands"]["chat"])
            self.assertIn("hud construction", res0["voice_commands"]["construction"])
            self.assertIn("hud blueprint", res0["voice_commands"]["blueprints"])
            self.assertFalse(res0["has_user_overrides"])

            # Empty phrases rejected cleanly
            bad_res = bridge.save_game_hud_tab_settings("elite_dangerous", {"tab_id": "construction", "phrases": ["  ", ""]})
            self.assertFalse(bad_res["success"])

            # Save single-tab override -> persists & updates voice matcher immediately
            saved = bridge.save_game_hud_tab_settings(
                "elite_dangerous",
                {"tab_id": "construction", "phrases": ["Colony Build", "Hauling View", "colony build"]},
            )
            self.assertTrue(saved["success"])
            self.assertTrue(saved["has_user_overrides"])
            self.assertEqual(saved["voice_commands"]["construction"], ["colony build", "hauling view"])
            self.assertIn("hud blueprint", saved["voice_commands"]["blueprints"])

            hit = ge.match_hud_tab_voice_command("open colony build", agent_name="Soleneth")
            self.assertIsNotNone(hit)
            self.assertEqual(hit["tab"], "construction")

            # Reset restores module defaults
            reset_res = bridge.reset_game_hud_tab_settings("elite_dangerous")
            self.assertTrue(reset_res["success"])
            self.assertFalse(reset_res["has_user_overrides"])
            self.assertIn("hud construction", reset_res["voice_commands"]["construction"])
            self.assertIsNone(ge.match_hud_tab_voice_command("open colony build", agent_name="Soleneth"))

    def test_documents_excluded_from_game_mode_hud_and_tab_data(self):
        """Documents tab and global Desktop dossiers/files must never appear in Game Mode HUD."""
        from core.game_modules import sanitize_companion_tabs, sanitize_hud_tabs
        from core.gui_bridge import GuiBridge

        # 1. sanitize_hud_tabs & sanitize_companion_tabs strip 'documents' even if persisted/configured
        cleaned_hud = sanitize_hud_tabs([
            {"id": "route", "label": "Route", "hide_chat_input": True},
            {"id": "documents", "label": "Documents", "hide_chat_input": False},
        ])
        self.assertEqual([t["id"] for t in cleaned_hud], ["route"])

        cleaned_comp = sanitize_companion_tabs([
            {"id": "documents", "label": "Documents", "widget": "documents", "source": "documents"},
            {"id": "controls", "label": "Controls", "widget": "controls", "source": "quick_controls"},
        ])
        self.assertEqual([t["id"] for t in cleaned_comp], ["controls"])

        # 2. GuiBridge._build_companion_tab_data never queries get_documents() in Game Mode
        bridge = GuiBridge.__new__(GuiBridge)
        bridge.game_mgr = MagicMock()
        bridge.game_mgr.game_mode_enabled = True
        bridge._engine = MagicMock(active_workspace_type="game")
        bridge._engine.is_ttrpg_session_active.return_value = False
        bridge.get_documents = MagicMock(return_value={"success": True, "documents": [{"filename": "secret.md"}]})

        tabs = [
            {"id": "hud", "label": "HUD", "widget": "hud", "source": "live_hud"},
            {"id": "documents", "label": "Documents", "widget": "documents", "source": "documents"},
        ]
        tab_data = bridge._build_companion_tab_data(tabs, "elite_dangerous", mode="game")
        self.assertNotIn("documents", tab_data)
        bridge.get_documents.assert_not_called()

        # 3. Chat mode still allows documents tab data
        chat_data = bridge._build_companion_tab_data(tabs, "", mode="chat")
        self.assertIn("documents", chat_data)
        bridge.get_documents.assert_called_once_with("dossiers")

    def test_elite_hud_and_companion_render_cargo_and_shadow_trade_details(self):
        """Both hud.html and companion.html must display Cargo Vector & Shadow Run items, ports, and destinations."""
        hud_html = (REPO_ROOT / "assets" / "game_modules" / "elite_dangerous" / "hud.html").read_text(encoding="utf-8")
        self.assertIn('activeSpanshType === "cargo"', hud_html)
        self.assertIn("buildCargoTradeSummary", hud_html)
        self.assertIn("resolveShadowDestination", hud_html)
        self.assertIn("buy_manifest_text", hud_html)
        self.assertIn("destination_station", hud_html)
        self.assertIn("isCargo", hud_html)
        # Ensure HUD security constraints remain intact after adding helpers
        self.assertIsNone(re.search(r"https?://", hud_html, re.IGNORECASE))
        self.assertNotIn("fetch(", hud_html)
        self.assertNotIn("pywebview", hud_html.lower())
        self.assertNotIn("XMLHttpRequest", hud_html)
        self.assertNotIn("WebSocket", hud_html)

        comp_html = (REPO_ROOT / "assets" / "game_modules" / "elite_dangerous" / "companion.html").read_text(encoding="utf-8")
        self.assertIn("deckState.selectedRouteType === 'cargo'", comp_html)
        self.assertIn("buildCargoTradeSummary", comp_html)
        self.assertIn("resolveShadowDestination", comp_html)
        self.assertIn("buy_manifest_text", comp_html)
        self.assertIn("destination_station", comp_html)


if __name__ == "__main__":
    unittest.main()
