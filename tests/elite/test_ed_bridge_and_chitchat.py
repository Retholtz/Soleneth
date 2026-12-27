import json
import random
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from core.companion_server import ALLOWED_ACTIONS, resolve_companion_tab_data
from core.game_engine import GameEngine
from core.game_manager import GameManager
from core.game_modules import get_module_for_game, sanitize_companion_tabs
from core.game_triggers import CompanionChitChatManager, roll_banter_speaker_count
from core.gui_bridge import GuiBridge
from core.telemetry.declarative import DeclarativeFileTelemetryAdapter


class TestEliteDangerousBridgeAndChitChat(unittest.TestCase):
    def test_panel_html_pips_and_ship_titles(self):
        panel_path = Path("assets/game_modules/elite_dangerous/panel.html")
        html = panel_path.read_text(encoding="utf-8")
        # Full-pip (0..4) to half-pip (0..8) conversion
        self.assertIn("(Number(pipsVal) || 0) * 2", html)
        # Formal ship titles
        self.assertIn("krait_mkii: 'Krait Mark II'", html)
        self.assertIn("panthermkii: 'Panther Clipper'", html)
        self.assertIn("formatShipType(t.ship_type, t.ship_display_name)", html)
        # All Quick Bridge Controls present in desktop panel.html
        for expected_phrase in (
            "frame shift drive",
            "enter supercruise",
            "toggle flight assist",
            "deploy heat sink",
            "fire chaff",
            "toggle ship lights",
            "open galaxy map",
            "open system map",
            "silent running",
            "plot next jump",
            "use shield cell",
        ):
            self.assertIn(f'data-phrase="{expected_phrase}"', html)
        for expected_sec in ("Ship State", "Navigation", "Combat / Heat"):
            self.assertIn(expected_sec, html)
        # Ship State order: Night Vision -> Ship Lights -> Landing Gear -> Cargo Scoop
        nv_idx = html.index('id="btnNightVision"')
        lights_idx = html.index('id="btnLights"')
        gear_idx = html.index('id="btnGear"')
        scoop_idx = html.index('id="btnScoop"')
        self.assertTrue(nv_idx < lights_idx < gear_idx < scoop_idx)

    def test_declarative_ship_display_name_and_crew_rehydration(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tdir = Path(tmpdir)
            # Older journal holds CrewAssign
            old_j = tdir / "Journal.2026-12-01T100000.01.log"
            old_j.write_text(
                json.dumps({"event": "CrewAssign", "Name": "Ailany Stark", "Role": "Active"}) + "\n",
                encoding="utf-8",
            )
            # Current journal has Loadout with krait_mkii, no CrewAssign
            cur_j = tdir / "Journal.2026-12-05T110000.01.log"
            cur_j.write_text(
                json.dumps({"event": "Loadout", "Ship": "krait_mkii", "ShipName": "Shadowslayer"}) + "\n",
                encoding="utf-8",
            )
            # Ensure mtime order puts cur_j last
            import os
            os.utime(old_j, (1000, 1000))
            os.utime(cur_j, (2000, 2000))

            mod = get_module_for_game("elite_dangerous")
            prof = {
                "display_name": "Elite Dangerous",
                "module_id": "elite_dangerous",
                "telemetry": dict(mod["telemetry"], dir=str(tdir)),
            }
            adapter = DeclarativeFileTelemetryAdapter("elite_dangerous_64", profile=prof, journal_dir=str(tdir))
            adapter._current_file = str(cur_j)
            adapter._file_handle = open(cur_j, "r", encoding="utf-8")
            try:
                adapter._rehydrate_initial_state()
                st = adapter.get_state()
                self.assertEqual(st.get("ship_display_name"), "Krait Mark II")
                self.assertEqual(st.get("crew_name"), "Ailany Stark")

                # Switch to Panther Clipper via LoadGame
                adapter._parse_event_line(
                    json.dumps({"event": "LoadGame", "Ship": "panthermkii", "ShipName": "Big Haul"})
                )
                self.assertEqual(adapter.get_state().get("ship_display_name"), "Panther Clipper")

                # Unknown ship falls back to source string
                adapter._parse_event_line(
                    json.dumps({"event": "Loadout", "Ship": "experimental_hull_x", "ShipName": "Proto"})
                )
                self.assertEqual(adapter.get_state().get("ship_display_name"), "experimental_hull_x")
            finally:
                adapter._file_handle.close()

    def test_roll_banter_speaker_count_distribution_and_prompt(self):
        with patch("core.game_triggers.random.random", side_effect=[0.01, 0.50, 0.20, 0.50]):
            self.assertEqual(roll_banter_speaker_count(4), 3)
            self.assertEqual(roll_banter_speaker_count(4), 2)
            self.assertEqual(roll_banter_speaker_count(4), 1)

        # Statistical sanity over 5000 trials (~3% >=3, ~32% ==2, ~65% ==1)
        rng = random.Random(42)
        with patch("core.game_triggers.random.random", side_effect=rng.random):
            counts = [roll_banter_speaker_count(4) for _ in range(5000)]
        c1 = sum(1 for c in counts if c == 1)
        c2 = sum(1 for c in counts if c == 2)
        c3p = sum(1 for c in counts if c >= 3)
        self.assertTrue(0.60 <= c1 / 5000 <= 0.70, f"solo ratio out of range: {c1/5000}")
        self.assertTrue(0.27 <= c2 / 5000 <= 0.37, f"duo ratio out of range: {c2/5000}")
        self.assertTrue(0.01 <= c3p / 5000 <= 0.05, f"ensemble ratio out of range: {c3p/5000}")

        # Verify _build_chitchat_prompt reflects solo vs duo vs 3+
        gm = MagicMock()
        gm.get_callsign.return_value = "Commander"
        gm.get_profile.return_value = {"display_name": "Elite Dangerous", "chitchat_history": []}
        gm.is_character_roster_enabled.return_value = True
        gm.is_crew_banter_enabled.return_value = True
        gm.get_character_roster.return_value = [
            {"id": "first_officer", "name": "Seraphina", "position": "First Officer", "enabled": True},
            {"id": "navigation", "name": "Fenrir", "position": "Navigation", "enabled": True},
            {"id": "tactical", "name": "Worf", "position": "Tactical", "enabled": True},
            {"id": "science", "name": "Data", "position": "Science", "enabled": True},
        ]
        mgr = CompanionChitChatManager(gm, engine=None)
        mgr.stop()
        settings = {
            "frequency": "chatty",
            "allow_profanity": False,
            "emotive_voice": False,
            "topic_relevant": True,
        }
        with patch("core.game_triggers.roll_banter_speaker_count", return_value=1):
            p1 = mgr._build_chitchat_prompt("elite_dangerous_64", "Event=FSDJump", settings)
            self.assertIn("SINGLE SPEAKER ONLY", p1)
        with patch("core.game_triggers.roll_banter_speaker_count", return_value=2):
            p2 = mgr._build_chitchat_prompt("elite_dangerous_64", "Event=FSDJump", settings)
            self.assertIn("2 SPEAKERS", p2)
        with patch("core.game_triggers.roll_banter_speaker_count", return_value=3):
            p3 = mgr._build_chitchat_prompt("elite_dangerous_64", "Event=FSDJump", settings)
            self.assertIn("3-SPEAKER BRIDGE ENSEMBLE", p3)

    def test_voice_command_kill_and_resume_chitchat(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            prof_path = Path(tmpdir) / "games.json"
            prof_path.write_text(
                json.dumps(
                    {
                        "active_profile": "elite_dangerous_64",
                        "game_mode_enabled": True,
                        "profiles": {
                            "elite_dangerous_64": {
                                "display_name": "Elite Dangerous",
                                "chitchat_frequency": "chatty",
                                "chitchat_ship_scan": True,
                                "keybinds": {},
                            }
                        },
                    }
                ),
                encoding="utf-8",
            )
            ge = GameEngine(profiles_path=str(prof_path))
            ge.chitchat_manager.stop()
            try:
                res_off = ge.intercept_voice_turn("Kill Chit Chat")
                self.assertTrue(res_off.handled)
                self.assertEqual(res_off.action_type, "chitchat_toggle")
                self.assertTrue(res_off.skip_llm)
                st_off = ge.manager.get_chitchat_settings("elite_dangerous_64")
                self.assertEqual(st_off["frequency"], "off")
                self.assertNotIn("screen_peek", st_off)
                self.assertTrue(st_off["ship_scan"])

                res_on = ge.intercept_voice_turn("Resume Chit Chat")
                self.assertTrue(res_on.handled)
                self.assertEqual(res_on.action_type, "chitchat_toggle")
                st_on = ge.manager.get_chitchat_settings("elite_dangerous_64")
                self.assertEqual(st_on["frequency"], "chatty")

                # Also test variant "Enough Chatter"
                res_enough = ge.intercept_voice_turn("Enough chatter")
                self.assertTrue(res_enough.handled)
                self.assertEqual(ge.manager.get_chitchat_settings("elite_dangerous_64")["frequency"], "off")
            finally:
                ge.stop()

    def test_scanned_npc_session_temp_log_and_slf_single_nod_plus_redeploy(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            gm = MagicMock()
            gm.game_mode_enabled = True
            gm.is_game_running.return_value = True
            gm.should_suppress_alerts.return_value = False
            gm.get_profile.return_value = {
                "display_name": "Elite Dangerous",
                "process_name": "EliteDangerous64.exe",
                "chitchat_frequency": "chatty",
                "chitchat_ship_scan": True,
            }
            adapter = MagicMock()
            adapter._current_file = str(Path(tmpdir) / "Journal.2026-12-05T110000.01.log")
            adapter.get_state.return_value = {"crew_name": "Ailany Stark", "slf_deployed": True, "slf_player_controlled": False}
            gm.active_telemetry_adapter = adapter

            eng = MagicMock()
            eng.is_running = True
            eng.is_speaking = False
            eng._is_speaking = False
            eng.is_user_speaking = False
            eng._user_speaking = False
            eng.is_tool_executing = False
            eng.tts_manager = None
            eng._get_tts_playback_lock.return_value.locked.return_value = False

            mgr = CompanionChitChatManager(gm, engine=eng, scan_log_dir=tmpdir)
            mgr.stop()

            with patch("core.game_triggers._dispatch_engine_proactive_prompt", return_value=True) as mock_disp:
                # 1. Scan Bob Jones -> comments once
                ok1 = mgr.on_telemetry_event(
                    "elite_dangerous_64",
                    "ShipTargeted",
                    {"TargetLocked": True, "ScanStage": 3, "PilotName": "Bob Jones", "Ship": "cobra_mkiii"},
                    {"crew_name": "Ailany Stark"},
                )
                self.assertTrue(ok1)
                self.assertEqual(mock_disp.call_count, 1)

                # Reset anti-burst timer and re-scan Bob Jones -> blocked by session temp log!
                mgr._last_ship_scan_ts = 0.0
                ok2 = mgr.on_telemetry_event(
                    "elite_dangerous_64",
                    "ShipTargeted",
                    {"TargetLocked": True, "ScanStage": 3, "PilotName": "Bob Jones", "Ship": "cobra_mkiii"},
                    {"crew_name": "Ailany Stark"},
                )
                self.assertFalse(ok2)
                self.assertEqual(mock_disp.call_count, 1)

                # 2. Scan own SLF pilot -> 1 friendly nod, then silent on repeat!
                ok_slf1 = mgr.on_telemetry_event(
                    "elite_dangerous_64",
                    "ShipTargeted",
                    {"TargetLocked": True, "ScanStage": 3, "PilotName": "Ailany Stark", "Ship": "empire_fighter", "LegalStatus": "Clean"},
                    {"crew_name": "Ailany Stark", "slf_deployed": True},
                )
                self.assertTrue(ok_slf1)
                self.assertIn("OWN deployed hired NPC fighter pilot", mock_disp.call_args[0][1])

                mgr._last_ship_scan_ts = 0.0
                ok_slf2 = mgr.on_telemetry_event(
                    "elite_dangerous_64",
                    "ShipTargeted",
                    {"TargetLocked": True, "ScanStage": 3, "PilotName": "Ailany Stark", "Ship": "empire_fighter", "LegalStatus": "Clean"},
                    {"crew_name": "Ailany Stark", "slf_deployed": True},
                )
                self.assertFalse(ok_slf2)

                # 3. Switch to a new journal file -> new session allows Bob Jones again
                adapter._current_file = str(Path(tmpdir) / "Journal.2026-12-06T090000.01.log")
                mgr._last_ship_scan_ts = 0.0
                ok3 = mgr.on_telemetry_event(
                    "elite_dangerous_64",
                    "ShipTargeted",
                    {"TargetLocked": True, "ScanStage": 3, "PilotName": "Bob Jones", "Ship": "cobra_mkiii"},
                    {"crew_name": "Ailany Stark"},
                )
                self.assertTrue(ok3)

            # 4. FighterDestroyed + LaunchFighter (post-loss redeploy) triggers priority awareness
            with patch("core.game_triggers.random.random", return_value=0.99), \
                 patch.object(mgr, "_dispatch_or_defer_chat_prompt", return_value=True) as mock_defer:
                destroyed_ok = mgr.on_telemetry_event(
                    "elite_dangerous_64",
                    "FighterDestroyed",
                    {"event": "FighterDestroyed"},
                    {"crew_name": "Ailany Stark"},
                )
                self.assertTrue(destroyed_ok)
                # Wait briefly for background ChitChatEventWorker
                deadline = time.time() + 2.0
                while mock_defer.call_count < 1 and time.time() < deadline:
                    time.sleep(0.02)
                self.assertEqual(mock_defer.call_count, 1)
                self.assertIn("destroyed", mock_defer.call_args[0][1].lower())

                redeploy_ok = mgr.on_telemetry_event(
                    "elite_dangerous_64",
                    "LaunchFighter",
                    {"event": "LaunchFighter", "PlayerControlled": False},
                    {"crew_name": "Ailany Stark"},
                )
                self.assertTrue(redeploy_ok)
                deadline = time.time() + 2.0
                while mock_defer.call_count < 2 and time.time() < deadline:
                    time.sleep(0.02)
                self.assertEqual(mock_defer.call_count, 2)
                self.assertIn("redeployed", mock_defer.call_args[0][1].lower())

    def test_panel_trigger_bind_focuses_game_window_first(self):
        bridge = GuiBridge.__new__(GuiBridge)
        bridge.game_mgr = MagicMock()
        bridge.game_mgr.data = {"active_profile": "elite_dangerous_64"}
        bridge.game_mgr.get_input_mode.return_value = "autonomous"
        bridge.game_mgr.get_profile.return_value = {
            "display_name": "Elite Dangerous",
            "process_name": "EliteDangerous64.exe",
        }
        bridge.game_mgr.trigger_action.return_value = {"status": "executed", "ack": "Landing gear deployed."}

        with patch("tools.os_controls.focus_window", return_value={"status": "success", "focused": True}) as mock_focus, \
             patch("core.gui_bridge.time.sleep"):
            res = bridge.panel_trigger_bind("elite_dangerous_64", "deploy landing gear")

        self.assertTrue(res["ok"])
        self.assertTrue(res["focused"])
        mock_focus.assert_called_once_with("EliteDangerous64.exe", auto_launch=False)
        bridge.game_mgr.trigger_action.assert_called_once_with("deploy landing gear", vision_client=None)

    def test_companion_controls_widget_actions_and_scrollable_footer(self):
        self.assertIn("trigger_bind", ALLOWED_ACTIONS)
        self.assertIn("toggle_chitchat", ALLOWED_ACTIONS)

        mod = get_module_for_game("elite_dangerous")
        sanitized = sanitize_companion_tabs(mod.get("companion_tabs"))
        self.assertTrue(any(t["widget"] == "controls" and t["source"] == "quick_controls" for t in sanitized))

        q_list = mod.get("companion_quick_controls") or []
        q_ids = {c["id"] for c in q_list}
        self.assertTrue(
            {
                "night_vision", "ship_lights", "landing_gear", "cargo_scoop",
                "fsd_drive", "supercruise", "galaxy_map", "system_map", "request_docking", "plot_next_jump",
                "hardpoints", "flight_assist", "silent_running", "shield_cell", "heatsink", "chaff",
            }.issubset(q_ids)
        )
        ship_state_ids = [c["id"] for c in q_list if c.get("section") == "Ship State"]
        self.assertEqual(ship_state_ids, ["night_vision", "ship_lights", "landing_gear", "cargo_scoop"])
        sections = [c.get("section") for c in q_list]
        self.assertIn("Ship State", sections)
        self.assertIn("Navigation", sections)
        self.assertIn("Combat / Heat", sections)

        # Verify quick_controls resolver reflects live flags and chitchat status
        gm = MagicMock()
        gm.data = {"active_profile": "elite_dangerous_64"}
        gm.get_profile.return_value = {
            "display_name": "Elite Dangerous",
            "module_id": "elite_dangerous",
            "chitchat_frequency": "chatty",
        }
        gm.get_chitchat_settings.return_value = {"frequency": "chatty"}
        adapter = MagicMock()
        adapter.get_state.return_value = {}
        adapter.get_state_flags.return_value = {"landing_gear_down": True, "hardpoints_deployed": False}
        gm.active_telemetry_adapter = adapter

        resolved = resolve_companion_tab_data("quick_controls", game_mgr=gm, game_id="elite_dangerous_64")
        gear_btn = next(c for c in resolved["controls"] if c["id"] == "landing_gear")
        self.assertTrue(gear_btn["active"])
        self.assertEqual(gear_btn["label"], "Retract Landing Gear")
        self.assertEqual(gear_btn["phrase"], "retract landing gear")
        self.assertFalse(resolved["chitchat"]["paused"])

        # Verify _handle_companion_action for trigger_bind and toggle_chitchat
        bridge = GuiBridge.__new__(GuiBridge)
        bridge.game_mgr = gm
        bridge._on_engine_event = MagicMock()
        bridge._companion_server = None
        bridge.panel_trigger_bind = MagicMock(return_value={"ok": True, "focused": True, "result": {"status": "executed", "ack": "Gear deployed"}})
        gm.set_chitchat_paused.return_value = {"success": True, "paused": True, "frequency": "off"}

        r_bind = bridge._handle_companion_action("trigger_bind", {"phrase": "deploy landing gear", "game_id": "elite_dangerous_64"})
        self.assertTrue(r_bind["ok"])
        self.assertEqual(r_bind["message"], "Gear deployed")

        r_cc = bridge._handle_companion_action("toggle_chitchat", {"paused": True, "game_id": "elite_dangerous_64"})
        self.assertTrue(r_cc["ok"])
        self.assertEqual(r_cc["frequency"], "off")

        # Verify CSS scrollable footer rules & Companion UI cache-busting version
        css = Path("ui/static/companion.css").read_text(encoding="utf-8")
        self.assertIn("overflow-x: auto", css)
        self.assertIn("min-width: 74px", css)
        from core.companion_server import COMPANION_UI_VERSION
        comp_js = Path("ui/static/companion.js").read_text(encoding="utf-8")
        self.assertIn(f"CLIENT_UI_VERSION = {COMPANION_UI_VERSION}", comp_js)

    def test_loading_screen_suppresses_shields_offline_and_emits_flag_changes(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tp = Path(tmpdir)
            status_path = tp / "Status.json"
            status_path.write_text(json.dumps({"Flags": 0}), encoding="utf-8")
            mod = get_module_for_game("elite_dangerous")
            prof = {"display_name": "Elite Dangerous", "telemetry": dict(mod["telemetry"], dir=tmpdir)}
            adp = DeclarativeFileTelemetryAdapter("elite_dangerous_64", profile=prof, journal_dir=tmpdir)
            adp._parse_event_line(json.dumps({"event": "Loadout", "Ship": "krait_mkii", "ShipName": "Shadowslayer"}))

            events = []
            adp.on_event = lambda ev_t, raw_e, st_s: events.append((ev_t, dict(raw_e), dict(st_s)))

            # Poll Flags=0 (Main Menu / Loading) -> shields_up stays None, in_menu_or_loading True
            adp._poll_status_file()
            st_loading = adp.get_state()
            self.assertTrue(st_loading["in_menu_or_loading"])
            self.assertIsNone(st_loading.get("shields_up"))
            ctx_loading = adp.get_summary_prompt_context()
            self.assertIn("Main Menu / Loading Screen", ctx_loading)
            self.assertNotIn("Shields: OFFLINE", ctx_loading)

            # Now ship loads with Night Vision + Shields Up -> emits StatusFlagsChanged
            status_path.write_text(json.dumps({"Flags": 8 | 268435456}), encoding="utf-8")
            adp._poll_status_file()
            st_live = adp.get_state()
            self.assertFalse(st_live["in_menu_or_loading"])
            self.assertTrue(st_live["shields_up"])
            self.assertTrue(any(ev_t == "StatusFlagsChanged" and raw_e["flags"].get("night_vision") for ev_t, raw_e, _ in events))

        # ChitChat prompt includes explicit loading-screen ship-status suppression
        gm = MagicMock()
        gm.get_callsign.return_value = "Commander"
        gm.get_profile.return_value = {"display_name": "Elite Dangerous", "chitchat_history": []}
        gm.is_character_roster_enabled.return_value = False
        mgr = CompanionChitChatManager(gm, engine=None)
        mgr.stop()
        prompt = mgr._build_chitchat_prompt(
            "elite_dangerous_64",
            "Idle banter",
            {"frequency": "chatty"},
            state_snapshot={"in_menu_or_loading": True},
        )
        self.assertIn("DO NOT comment on ship status", prompt)

    def test_npc_chat_relay_includes_exact_cargo_capacity(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            gm = MagicMock()
            gm.game_mode_enabled = True
            gm.is_game_running.return_value = True
            gm.should_suppress_alerts.return_value = False
            gm.get_profile.return_value = {
                "display_name": "Elite Dangerous",
                "process_name": "EliteDangerous64.exe",
                "chitchat_frequency": "chatty",
                "chitchat_chat_npc": True,
            }
            eng = MagicMock()
            eng.is_running = True
            eng.is_speaking = False
            eng._is_speaking = False
            eng.is_user_speaking = False
            eng._user_speaking = False
            eng.is_tool_executing = False
            eng.tts_manager = None
            eng._get_tts_playback_lock.return_value.locked.return_value = False

            mgr = CompanionChitChatManager(gm, engine=eng, scan_log_dir=tmpdir)
            mgr.stop()
            with patch.object(mgr, "_dispatch_or_defer_chat_prompt", return_value=True) as mock_disp:
                ok = mgr.on_telemetry_event(
                    "elite_dangerous_64",
                    "ReceiveText",
                    {"Channel": "npc", "From": "Pirate", "Message": "Drop your cargo!"},
                    {"cargo_count": 0, "cargo_capacity": 24},
                )
            self.assertTrue(ok)
            sent_prompt = mock_disp.call_args[0][1]
            self.assertIn("0t / 24t capacity", sent_prompt)
            self.assertIn("NEVER invent a cargo capacity", sent_prompt)

    def test_plot_next_jump_quick_control(self):
        bridge = GuiBridge.__new__(GuiBridge)
        bridge.game_mgr = MagicMock()
        bridge.game_mgr.data = {"active_profile": "elite_dangerous_64"}
        bridge.game_mgr.get_input_mode.return_value = "autonomous"
        bridge.game_mgr.get_profile.return_value = {
            "display_name": "Elite Dangerous",
            "module_id": "elite_dangerous",
            "process_name": "EliteDangerous64.exe",
            "keybinds": {},
        }
        bridge.game_mgr.active_telemetry_adapter = None
        bridge._sync_ed_plotter_state_from_adapter = MagicMock()
        bridge._focus_active_game_window = MagicMock(return_value=True)

        # 1. No active route -> returns ok=False with helpful message
        bridge.game_mgr.ed_plotter.copy_next_hop.return_value = {"success": False, "error": "No active route selected."}
        res_empty = bridge.panel_trigger_bind("elite_dangerous_64", "plot next jump")
        self.assertFalse(res_empty["ok"])
        self.assertIn("No active route", res_empty["result"]["message"])

        # 2. Active hop -> focuses ED and calls GameNavigator.search_and_route_destination
        bridge.game_mgr.ed_plotter.copy_next_hop.return_value = {"success": True, "system": "Jackson's Lighthouse"}
        with patch("core.game_nav.GameNavigator") as mock_nav_cls:
            mock_nav = mock_nav_cls.return_value
            mock_nav.search_and_route_destination.return_value = {"status": "verified_done", "message": "Plotted."}
            res_ok = bridge.ed_plotter_plot_next_hop(async_run=False)
        self.assertTrue(res_ok["ok"])
        self.assertEqual(res_ok["system"], "Jackson's Lighthouse")
        bridge._focus_active_game_window.assert_called_once_with("elite_dangerous_64")
        mock_nav.search_and_route_destination.assert_called_once_with(destination_name="Jackson's Lighthouse")

    def test_panel_switch_tab_voice_commands(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            prof_path = Path(tmpdir) / "games.json"
            prof_path.write_text(
                json.dumps(
                    {
                        "active_profile": "elite_dangerous_64",
                        "game_mode_enabled": True,
                        "profiles": {
                            "elite_dangerous_64": {
                                "display_name": "Elite Dangerous",
                                "keybinds": {},
                            }
                        },
                    }
                ),
                encoding="utf-8",
            )
            mock_eng = MagicMock()
            mock_on_notify = MagicMock()
            ge = GameEngine(profiles_path=str(prof_path), engine=mock_eng, on_notify=mock_on_notify)
            ge.chitchat_manager.stop()
            ge.set_game_mode(True, user_explicit=True)
            try:
                for phrase, expected_tab in (
                    ("System Panel", "system"),
                    ("open ship panel", "ship"),
                    ("switch to engineering panel", "engineering"),
                    ("construction tab", "construction"),
                    ("bridge panel", "bridge"),
                ):
                    mock_eng.notify.reset_mock()
                    mock_on_notify.reset_mock()
                    res = ge.intercept_voice_turn(phrase)
                    self.assertTrue(res.handled, f"Expected handled for '{phrase}'")
                    self.assertEqual(res.action_type, "panel_switch_tab")
                    self.assertEqual(res.details["tab"], expected_tab)
                    mock_eng.notify.assert_called_once_with(
                        "panel_switch_tab",
                        {"game_id": "elite_dangerous_64", "tab": expected_tab},
                    )
                    mock_on_notify.assert_not_called()
            finally:
                ge.stop()

    def test_desktop_panel_html_icarus_tabs_and_badges(self):
        panel_path = Path("assets/game_modules/elite_dangerous/panel.html")
        html = panel_path.read_text(encoding="utf-8")
        for expected in (
            "Night Vision",
            "Landing Gear",
            "Cargo Scoop",
            "deck-state-pill",
            "● ON",
            "○ OFF",
            'data-tab="bridge"',
            'data-tab="ship"',
            'data-tab="system"',
            'data-tab="engineering"',
            'data-tab="construction"',
            "soleneth:switch_panel_tab",
            "formatLoadoutEntry",
            "formatLoadoutSlot",
            "formatLoadoutItem",
            "formatFleetEntry",
            "Multi-Cannon",
            "Bi-Weave Shield Generator",
        ):
            self.assertIn(expected, html)

    def test_stored_fleet_inherits_parent_location_for_ships_here(self):
        from core.local_profile_index import LocalProfileIndex

        with tempfile.TemporaryDirectory() as tmpdir:
            journal = Path(tmpdir) / "Journal.2026-12-05T140000.01.log"
            journal.write_text(
                "\n".join(
                    [
                        json.dumps(
                            {
                                "timestamp": "2026-12-05T14:00:00Z",
                                "event": "LoadGame",
                                "Commander": "TestCMDR",
                                "Ship": "krait_mkii",
                                "Ship_Localised": "Krait Mk II",
                                "ShipName": "Shadowslayer",
                                "ShipIdent": "R-1075",
                                "Credits": 1000000,
                            }
                        ),
                        json.dumps(
                            {
                                "timestamp": "2026-12-05T14:01:00Z",
                                "event": "StoredShips",
                                "StarSystem": "Col 285 Sector SJ-Q d5-68",
                                "StationName": "T9J-44F",
                                "ShipsHere": [
                                    {"ShipID": 90, "ShipType": "lakonminer", "ShipType_Localised": "Type-11 Prospector"},
                                ],
                                "ShipsRemote": [
                                    {"ShipID": 48, "ShipType": "Python", "Name": "ROBIGO RACER", "StarSystem": "Robigo"},
                                    {"ShipID": 55, "ShipType": "Mandalay", "Name": "NOMAD", "InTransit": True},
                                ],
                            }
                        ),
                    ]
                ),
                encoding="utf-8",
            )
            mod = get_module_for_game("elite_dangerous")
            lp_cfg = dict(mod["local_profile"])
            lp_cfg["paths"] = [str(journal)]
            idx = LocalProfileIndex()
            res = idx.query_profile("elite_dangerous", lp_cfg, category="fleet")
            self.assertEqual(res["status"], "success")
            txt = res["results"]
            self.assertIn("Type-11 Prospector — Location: Col 285 Sector SJ-Q d5-68 (T9J-44F)", txt)
            self.assertIn('Python "ROBIGO RACER" — Location: Robigo', txt)
            self.assertIn('Mandalay "NOMAD" — Location: In Transit', txt)

    def test_panel_html_system_explorer_and_route_plotter_tabs(self):
        html = Path("assets/game_modules/elite_dangerous/panel.html").read_text(encoding="utf-8")
        for expected in (
            'data-tab="system"',
            'data-tab="route"',
            'id="pane-system"',
            'id="pane-route"',
            'id="sysInspectorPane"',
            'id="sysTreeList"',
            "renderSystemTab",
            "renderRouteTab",
            "route: 'route'",
            "plotter: 'route'",
            "skip_plotter_hop",
            "clear_plotter_route",
            "soleneth:action_result",
        ):
            self.assertIn(expected, html)

    def test_ed_system_intel_merges_edsm_and_journal_scans(self):
        from core.game_extensions import load_bundled_submodule
        EDSystemIntelManager = load_bundled_submodule("elite_dangerous", "system_intel").EDSystemIntelManager

        with tempfile.TemporaryDirectory() as tmpdir:
            journal = Path(tmpdir) / "Journal.2026-12-05T150000.01.log"
            journal.write_text(
                "\n".join(
                    [
                        json.dumps({
                            "event": "Location",
                            "StarSystem": "Maia",
                            "SystemAllegiance": "Independent",
                            "SystemSecurity_Localised": "Medium Security",
                        }),
                        json.dumps({
                            "event": "Scan",
                            "StarSystem": "Maia",
                            "BodyName": "Maia A 3 a",
                            "PlanetClass": "Rocky body",
                            "DistanceFromArrivalLS": 1137.4,
                            "Landable": True,
                            "SurfaceGravity": 4.903325,
                            "SurfaceTemperature": 931.2,
                            "Radius": 3692000.0,
                            "Materials": [{"Name": "iron", "Percent": 19.24}],
                        }),
                        json.dumps({
                            "event": "FSSBodySignals",
                            "BodyName": "Maia A 3 a",
                            "Signals": [
                                {"Type": "$SAA_SignalType_Biological;", "Type_Localised": "Biological", "Count": 2},
                                {"Type": "$SAA_SignalType_Geological;", "Type_Localised": "Geological", "Count": 1},
                            ],
                        }),
                        json.dumps({
                            "event": "ScanOrganic",
                            "StarSystem": "Maia",
                            "BodyName": "Maia A 3 a",
                            "Genus_Localised": "Bacterium",
                            "Species_Localised": "Bacterium Aurasus",
                        }),
                        json.dumps({
                            "event": "Docked",
                            "StarSystem": "Maia",
                            "StationName": "Obsidian Orbital",
                            "StationType": "Orbis",
                            "BodyName": "Maia A 2 a",
                            "DistFromStarLS": 631.0,
                            "StationServices": ["Dock", "Market", "Outfitting"],
                        }),
                        json.dumps({
                            "event": "ApproachSettlement",
                            "StarSystem": "Maia",
                            "Name": "Palin Research Centre",
                            "BodyName": "Maia A 3 a",
                        }),
                    ]
                ),
                encoding="utf-8",
            )

            def fake_edsm(endpoint: str, system_name: str, timeout_sec: float = 5.0):
                self.assertEqual(system_name, "Maia")
                if endpoint == "system":
                    return {
                        "name": "Maia",
                        "coords": {"x": -81.78, "y": -149.43, "z": -343.37},
                        "information": {
                            "allegiance": "Independent",
                            "government": "Cooperative",
                            "economy": "Industrial",
                            "security": "Medium",
                            "population": 139152,
                            "faction": "Hagglebeard's Heroes",
                        },
                    }
                if endpoint == "bodies":
                    return {
                        "name": "Maia",
                        "bodies": [
                            {"name": "Maia A", "type": "Star", "subType": "B (Blue-White) Star", "distanceToArrival": 0},
                            {"name": "Maia A 3 a", "type": "Planet", "subType": "Rocky body", "distanceToArrival": 1137, "isLandable": True},
                        ],
                    }
                if endpoint == "stations":
                    return {
                        "name": "Maia",
                        "stations": [
                            {"name": "Obsidian Orbital", "type": "Orbis Starport", "body": {"name": "Maia A 2 a"}, "distanceToArrival": 631, "services": ["Market", "Shipyard"]},
                            {"name": "Darnielle's Progress", "type": "Planetary Outpost", "body": {"name": "Maia A 2 a"}, "distanceToArrival": 631, "services": ["Market"]},
                        ],
                    }
                return {}

            mgr = EDSystemIntelManager(edsm_fetcher=fake_edsm, journal_paths=[str(journal)])
            intel = mgr.build_system_intel_sync("Maia", fetch_edsm=True)
            self.assertEqual(intel["star_system"], "Maia")
            self.assertIn("EDSM", intel["source"])
            self.assertIn("Journal", intel["source"])
            self.assertEqual(intel["system_info"]["population"], 139152)
            body_by_name = {b["name"]: b for b in intel["bodies"]}
            self.assertIn("Maia A", body_by_name)
            self.assertIn("Maia A 3 a", body_by_name)
            b3a = body_by_name["Maia A 3 a"]
            self.assertEqual(b3a["bio_signals"], 2)
            self.assertEqual(b3a["geo_signals"], 1)
            self.assertTrue(any("Bacterium" in sp for sp in b3a["bio_species"]))
            st_names = {s["name"] for s in intel["stations"]}
            self.assertIn("Obsidian Orbital", st_names)
            self.assertIn("Palin Research Centre", st_names)
            self.assertIn("Darnielle's Progress", st_names)

    def test_panel_action_skip_and_clear_plotter(self):
        bridge = GuiBridge.__new__(GuiBridge)
        bridge.game_mgr = MagicMock()
        bridge.game_mgr.ed_plotter.skip_hop.return_value = {"success": True, "current_hop_index": 2}
        bridge.game_mgr.ed_plotter.clear_route.return_value = {"success": True}
        bridge.game_mgr.ed_plotter.get_snapshot.return_value = {"active_route_type": "neutron", "routes": {}}
        bridge._sync_ed_plotter_state_from_adapter = MagicMock()
        bridge._broadcast_companion_plotter = MagicMock()

        res_skip = bridge.panel_companion_action("skip_plotter_hop", {"route_type": "neutron"})
        self.assertTrue(res_skip["ok"])
        bridge.game_mgr.ed_plotter.skip_hop.assert_called_once_with("neutron")
        self.assertIsInstance(res_skip.get("plotter"), dict)

        res_clear = bridge.panel_companion_action("clear_plotter_route", {"route_type": "neutron"})
        self.assertTrue(res_clear["ok"])
        bridge.game_mgr.ed_plotter.clear_route.assert_called_once_with("neutron")
        self.assertIsInstance(res_clear.get("plotter"), dict)

    def test_ed_system_intel_merges_spansh_eddn_and_survives_edsm_partial_failure(self):
        from core.game_extensions import load_bundled_submodule
        EDSystemIntelManager = load_bundled_submodule("elite_dangerous", "system_intel").EDSystemIntelManager

        with tempfile.TemporaryDirectory() as tmpdir:
            journal = Path(tmpdir) / "Journal.2026-12-05T151000.01.log"
            journal.write_text(
                "\n".join(
                    [
                        json.dumps({
                            "event": "Location",
                            "StarSystem": "HIP 74989",
                            "SystemAddress": 1183364256490,
                        }),
                        json.dumps({
                            "event": "FSSSignalDiscovered",
                            "StarSystem": "HIP 74989",
                            "SystemAddress": 1183364256490,
                            "SignalName": "Wyatt Platform",
                            "SignalType": "Outpost",
                            "IsStation": True,
                        }),
                    ]
                ),
                encoding="utf-8",
            )

            def fake_edsm(endpoint: str, system_name: str, timeout_sec: float = 5.0):
                if endpoint == "system":
                    raise RuntimeError("HTTP 404")
                if endpoint == "bodies":
                    return {"name": "HIP 74989", "bodies": [{"name": "HIP 74989", "type": "Star", "subType": "G Star"}]}
                return {"name": "HIP 74989", "stations": []}

            def fake_spansh(id64: int, timeout_sec: float = 6.0):
                self.assertEqual(id64, 1183364256490)
                return {
                    "system": {
                        "name": "HIP 74989",
                        "id64": 1183364256490,
                        "allegiance": "Alliance",
                        "government": "Corporate",
                        "primaryEconomy": "Extraction",
                        "secondaryEconomy": "Military",
                        "security": "Low",
                        "population": 2394568,
                        "controllingPower": "Nakato Kaine",
                        "powerState": "Exploited",
                        "bodyCount": 5,
                        "bodies": [
                            {"name": "HIP 74989", "type": "Star", "subType": "G (White-Yellow) Star"},
                            {
                                "name": "HIP 74989 1 a",
                                "type": "Planet",
                                "subType": "Icy body",
                                "distanceToArrival": 1757,
                                "signals": {
                                    "signals": {"$SAA_SignalType_Biological;": 3},
                                    "genuses": ["Bacterium", "Stratum"],
                                },
                                "stations": [
                                    {
                                        "name": "Zillig Reach",
                                        "type": "Coriolis Starport",
                                        "distanceToArrival": 9.2,
                                        "landingPads": {"large": 7, "medium": 14, "small": 11},
                                        "services": ["Market", "Refuel"],
                                    }
                                ],
                            },
                        ],
                        "stations": [
                            {
                                "name": "Great Point",
                                "type": "Outpost",
                                "distanceToArrival": 3075.7,
                                "landingPads": {"large": 0, "medium": 1, "small": 2},
                            }
                        ],
                    }
                }

            mgr = EDSystemIntelManager(edsm_fetcher=fake_edsm, journal_paths=[str(journal)], spansh_fetcher=fake_spansh)
            intel = mgr.build_system_intel_sync("HIP 74989", fetch_edsm=True)
            self.assertIn("Spansh (EDDN)", intel["source"])
            self.assertIn("EDSM", intel["source"])
            self.assertIn("Journal", intel["source"])
            self.assertEqual(intel["system_info"].get("controlling_power"), "Nakato Kaine")
            self.assertEqual(intel["system_info"].get("power_state"), "Exploited")
            body_by_name = {b["name"]: b for b in intel["bodies"]}
            self.assertEqual(body_by_name["HIP 74989 1 a"]["bio_signals"], 3)
            self.assertEqual(body_by_name["HIP 74989 1 a"]["bio_species"], ["Bacterium", "Stratum"])
            st_by_name = {s["name"]: s for s in intel["stations"]}
            self.assertEqual(st_by_name["Zillig Reach"]["max_pad"], "L")
            self.assertEqual(st_by_name["Zillig Reach"]["body_name"], "HIP 74989 1 a")
            self.assertEqual(st_by_name["Great Point"]["max_pad"], "M")
            self.assertIn("Wyatt Platform", st_by_name)
            html = Path("assets/game_modules/elite_dangerous/panel.html").read_text(encoding="utf-8")
            self.assertIn("['Powerplay', powerTxt]", html)

    def test_local_profile_materials_uncapped_includes_encoded(self):
        from core.local_profile_index import LocalProfileIndex

        raw_mats = [{"Name": f"raw_mat_{i}", "Count": i + 1} for i in range(25)]
        mfg_mats = [{"Name": f"mfg_mat_{i}", "Count": i + 1} for i in range(30)]
        enc_mats = [{"Name": "anomalousfsdtelemetry", "Name_Localised": "Anomalous FSD Telemetry", "Count": 18}]

        with tempfile.TemporaryDirectory() as tmpdir:
            journal = Path(tmpdir) / "Journal.2026-12-05T152000.01.log"
            journal.write_text(
                json.dumps({
                    "event": "Materials",
                    "Raw": raw_mats,
                    "Manufactured": mfg_mats,
                    "Encoded": enc_mats,
                }) + "\n",
                encoding="utf-8",
            )
            mod = get_module_for_game("elite_dangerous")
            lp_cfg = dict(mod["local_profile"])
            lp_cfg["paths"] = [str(journal)]
            idx = LocalProfileIndex()
            res_default = idx.query_profile("elite_dangerous", lp_cfg, category="materials")
            self.assertNotIn("[Encoded]", res_default["results"])
            res_uncapped = idx.query_profile("elite_dangerous", lp_cfg, category="materials", max_results=500)
            self.assertIn("[Encoded] Anomalous FSD Telemetry: 18", res_uncapped["results"])

    def test_panel_html_materials_grade_filters_and_title_case(self):
        html = Path("assets/game_modules/elite_dangerous/panel.html").read_text(encoding="utf-8")
        for expected in (
            'data-mat-grade="all"',
            'data-mat-grade="1"',
            'data-mat-grade="2"',
            'data-mat-grade="3"',
            'data-mat-grade="4"',
            'data-mat-grade="5"',
            "ED_MATERIAL_GRADES",
            "titleCaseMaterialName",
            "parseMaterialLine",
        ):
            self.assertIn(expected, html)

    def test_ed_material_traders_spansh_classification_and_cache(self):
        from core.game_extensions import load_bundled_submodule
        EDSystemIntelManager = load_bundled_submodule("elite_dangerous", "system_intel").EDSystemIntelManager

        def fake_traders(ref_sys: str, timeout_sec: float = 6.0):
            self.assertEqual(ref_sys, "HIP 74989")
            return {
                "results": [
                    {
                        "name": "Herodotus Dock",
                        "system_name": "32 Mu Serpentis",
                        "type": "Coriolis Starport",
                        "primary_economy": "High Tech",
                        "secondary_economy": "Refinery",
                        "has_large_pad": True,
                        "distance": 23.06,
                        "distance_to_arrival": 1452,
                    },
                    {
                        "name": "Robinson Dock",
                        "system_name": "HR 5791",
                        "type": "Outpost",
                        "primary_economy": "Industrial",
                        "has_large_pad": False,
                        "distance": 23.22,
                        "distance_to_arrival": 1155,
                    },
                    {
                        "name": "Zillig Reach",
                        "system_name": "HIP 74989",
                        "type": "Coriolis Starport",
                        "primary_economy": "Extraction",
                        "has_large_pad": True,
                        "distance": 0.0,
                        "distance_to_arrival": 9,
                    },
                ]
            }

        mgr = EDSystemIntelManager(traders_fetcher=fake_traders)
        res = mgr.build_material_traders_sync("HIP 74989")
        self.assertEqual(res["reference_system"], "HIP 74989")
        self.assertEqual(res["source"], "Spansh (EDDN)")
        traders = res["traders"]
        self.assertEqual([t["name"] for t in traders], ["Zillig Reach", "Herodotus Dock", "Robinson Dock"])
        self.assertEqual(traders[0]["trader_type"], "Raw")
        self.assertEqual(traders[1]["trader_type"], "Encoded")
        self.assertEqual(traders[2]["trader_type"], "Manufactured")
        self.assertEqual(traders[0]["max_pad"], "L")
        self.assertEqual(traders[2]["max_pad"], "M")

    def test_panel_html_engineers_and_materials_tabs(self):
        html = Path("assets/game_modules/elite_dangerous/panel.html").read_text(encoding="utf-8")
        for expected in (
            'data-tab="engineering"',
            'data-tab="materials"',
            'id="pane-engineering"',
            'id="pane-materials"',
            "ED_ENGINEERS_CATALOG",
            "renderEngineersTab",
            "renderMaterialsTab",
            'id="matTraderList"',
            "data-trader-type",
            'data-eng-scope="ship"',
            'data-eng-scope="suit"',
        ):
            self.assertIn(expected, html)

    def test_companion_html_scaled_controls_and_system_tab(self):
        html = Path("assets/game_modules/elite_dangerous/companion.html").read_text(encoding="utf-8")
        for expected in (
            'data-subtab="system"',
            'id="pane-system"',
            "renderSystemPane",
            "clamp(",
            "ctrl-sec-header",
            "SUBTAB_ORDER",
            "touch-action: pan-y",
            "touchstart",
            "touchend",
        ):
            self.assertIn(expected, html)
        cargo_pos = html.index('data-subtab="cargo"')
        sys_pos = html.index('data-subtab="system"')
        route_pos = html.index('data-subtab="route"')
        self.assertTrue(cargo_pos < sys_pos < route_pos)

    def test_panel_html_respects_desktop_theme_setting(self):
        html = Path("assets/game_modules/elite_dangerous/panel.html").read_text(encoding="utf-8")
        games_js = Path("ui/static/games_tab.js").read_text(encoding="utf-8")
        app_js = Path("ui/static/app.js").read_text(encoding="utf-8")
        for expected in (
            ':root[data-theme="light"]',
            ':root[data-theme="dark"]',
            "@media (prefers-color-scheme: light)",
            "applyPanelTheme",
            "soleneth:theme",
        ):
            self.assertIn(expected, html)
        self.assertIn("syncSandboxedPanelTheme", games_js)
        self.assertIn("_getResolvedDesktopTheme", games_js)
        self.assertIn("soleneth:theme", games_js)
        self.assertIn("syncSandboxedPanelTheme", app_js)

    def test_plotter_and_eddn_state_do_not_load_as_game_profiles(self):
        from core.game_extensions import load_bundled_submodule

        plotter_mod = load_bundled_submodule("elite_dangerous", "plotter")
        eddn_mod = load_bundled_submodule("elite_dangerous", "eddn_sync")

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_path = Path(tmpdir)
            games_dir = tmp_path / "data" / "games"
            games_dir.mkdir(parents=True, exist_ok=True)
            (games_dir / "elite_dangerous_64.json").write_text(
                json.dumps({"display_name": "Elite Dangerous", "executable": "EliteDangerous64.exe"}),
                encoding="utf-8",
            )
            # Legacy plotter state + queue files placed in data/games/
            legacy_plotter = games_dir / "elite_dangerous_plotter.json"
            legacy_plotter.write_text(
                json.dumps({"active_route_type": "neutron", "routes": {"neutron": {"hops": []}}}),
                encoding="utf-8",
            )
            legacy_queue = games_dir / "eddn_exobio_queue.json"
            legacy_queue.write_text(json.dumps([{"event": "ScanOrganic"}]), encoding="utf-8")
            stray_shape = games_dir / "some_stray_plotter.json"
            stray_shape.write_text(
                json.dumps({"active_route_type": None, "routes": {"neutron": None}}),
                encoding="utf-8",
            )

            # GameManager ignores non-profile JSON files inside data/games/
            gm = GameManager(games_dir=str(games_dir))
            self.assertEqual(set(gm.data["profiles"].keys()), {"elite_dangerous_64"})

            # Default plotter & eddn paths redirect out of data/games/ and migrate legacy files cleanly
            def fake_udp(*parts):
                return str(tmp_path.joinpath(*parts))

            with patch.object(plotter_mod, "user_data_path", side_effect=fake_udp), \
                 patch.object(eddn_mod, "user_data_path", side_effect=fake_udp):
                epm = plotter_mod.ElitePlotterManager()
                eu = eddn_mod.EddnUploaderWorker(gm, start_worker=False)

            self.assertIn("game_extensions", epm.state_path)
            self.assertNotIn(str(games_dir), epm.state_path)
            self.assertTrue(Path(epm.state_path).is_file())
            self.assertFalse(legacy_plotter.exists())

            self.assertIn("game_extensions", eu.queue_path)
            self.assertNotIn(str(games_dir), eu.queue_path)
            self.assertTrue(Path(eu.queue_path).is_file())
            self.assertFalse(legacy_queue.exists())
            self.assertEqual(len(eu.exobio_queue), 1)

    def test_phone_companion_matches_device_theme_and_has_drawer_toggle(self):
        shell_html = Path("ui/static/companion.html").read_text(encoding="utf-8")
        shell_css = Path("ui/static/companion.css").read_text(encoding="utf-8")
        shell_js = Path("ui/static/companion.js").read_text(encoding="utf-8")
        deck_html = Path("assets/game_modules/elite_dangerous/companion.html").read_text(encoding="utf-8")

        self.assertIn('id="companionThemeBtn"', shell_html)
        self.assertIn('id="metaThemeColor"', shell_html)
        # Toggle placed after wakeLockBtn / audioRouteBtn in drawer footer
        self.assertTrue(shell_html.index('id="wakeLockBtn"') < shell_html.index('id="companionThemeBtn"'))

        for expected_css in (
            ':root[data-theme="light"]',
            "@media (prefers-color-scheme: light)",
            ".theme-cycle-btn",
        ):
            self.assertIn(expected_css, shell_css)

        for expected_js in (
            "prefers-color-scheme: light",
            "applyCompanionTheme",
            "postCompanionTheme",
            "soleneth:theme",
            "soleneth_companion_theme_pref",
        ):
            self.assertIn(expected_js, shell_js)

        for expected_deck in (
            ':root[data-theme="light"]',
            ':root[data-theme="dark"]',
            "@media (prefers-color-scheme: light)",
            "applyDeckTheme",
            "soleneth:theme",
        ):
            self.assertIn(expected_deck, deck_html)

    def test_local_profile_engineers_merges_mid_session_delta_updates(self):
        from core.local_profile_index import LocalProfileIndex

        with tempfile.TemporaryDirectory() as tmpdir:
            journal = Path(tmpdir) / "Journal.2026-12-26T120000.01.log"
            lines = [
                json.dumps({
                    "timestamp": "2026-12-26T12:00:00Z",
                    "event": "EngineerProgress",
                    "Engineers": [
                        {"Engineer": "Rosa Dayette", "Progress": "Invited"},
                        {"Engineer": "Felicity Farseer", "Progress": "Unlocked", "Rank": 3, "RankProgress": 25},
                        {"Engineer": "Eleanor Bresa", "Progress": "Known"},
                    ],
                }),
                json.dumps({
                    "timestamp": "2026-12-26T12:15:00Z",
                    "event": "EngineerProgress",
                    "Engineer": "Rosa Dayette",
                    "Progress": "Unlocked",
                }),
                json.dumps({
                    "timestamp": "2026-12-26T12:20:00Z",
                    "event": "EngineerProgress",
                    "Engineer": "Felicity Farseer",
                    "Progress": "Unlocked",
                    "Rank": 5,
                    "RankProgress": 0,
                }),
                json.dumps({
                    "timestamp": "2026-12-26T12:25:00Z",
                    "event": "EngineerProgress",
                    "Engineer": "Uma Laszlo",
                    "Progress": "Known",
                }),
            ]
            journal.write_text("\n".join(lines) + "\n", encoding="utf-8")

            mod = get_module_for_game("elite_dangerous")
            lp_cfg = dict(mod["local_profile"])
            lp_cfg["paths"] = [str(journal)]
            idx = LocalProfileIndex()

            res = idx.query_profile("elite_dangerous", lp_cfg, category="engineers")
            self.assertEqual(res["status"], "success")
            self.assertEqual(res["total_indexed"], 4)
            txt = res["results"]
            self.assertIn("Rosa Dayette: Unlocked", txt)
            self.assertIn("Felicity Farseer: Unlocked (Grade 5)", txt)
            self.assertIn("Eleanor Bresa: Known", txt)
            self.assertIn("Uma Laszlo: Known", txt)

    def test_engineer_chitchat_grounding_cross_references_all_statuses_and_skips_non_ed_topics(self):
        from core.game_extensions import load_bundled_extension

        ext = load_bundled_extension("elite_dangerous")
        ext.game_manager = None
        ext._live_engineer_progress = {}
        ext._has_live_engineer_snapshot = False

        # Load a bulk EngineerProgress snapshot via live telemetry
        ext.on_telemetry_event(
            "elite_dangerous_64",
            "EngineerProgress",
            {
                "event": "EngineerProgress",
                "Engineers": [
                    {"Engineer": "Rosa Dayette", "Progress": "Unlocked"},
                    {"Engineer": "Baltanos", "Progress": "Unlocked"},
                    {"Engineer": "Eleanor Bresa", "Progress": "Known"},
                    {"Engineer": "Yi Shen", "Progress": "Known"},
                    {"Engineer": "Mel Brandon", "Progress": "Unlocked", "Rank": 5, "RankProgress": 0},
                    {"Engineer": "Etienne Dorn", "Progress": "Unlocked", "Rank": 5, "RankProgress": 0},
                    {"Engineer": "Felicity Farseer", "Progress": "Unlocked", "Rank": 3, "RankProgress": 60},
                    {"Engineer": "Oden Geiger", "Progress": "Invited"},
                    {"Engineer": "Lei Cheung", "Progress": "Unlocked", "Rank": 4, "RankProgress": 10},
                    {"Engineer": "Professor Palin", "Progress": "Unlocked", "Rank": 5, "RankProgress": 0},
                ],
            },
            {"star_system": "Sol"},
        )

        # 1. Exact Rosa Dayette lore seed cross-references Rosa + Colonia group
        rosa_seed = "[LORE] Rosa Dayette and the quirky Colonia engineers demanding rare culinary recipes and faction favors"
        g_rosa = ext.describe_chitchat_grounding(
            {"star_system": "Sol"},
            theme_seed=rosa_seed,
            banter_angle="fact",
        )
        self.assertIn("Rosa Dayette", g_rosa)
        self.assertIn("UNLOCKED (Odyssey suit/weapon engineer — no grade tiers", g_rosa)
        self.assertIn("Baltanos", g_rosa)
        self.assertIn("Eleanor Bresa", g_rosa)
        self.assertIn("KNOWN ONLY", g_rosa)
        self.assertIn("Yi Shen", g_rosa)
        self.assertIn("Mel Brandon", g_rosa)
        self.assertIn("Etienne Dorn", g_rosa)
        self.assertIn("Grade 5/5 (maxed)", g_rosa)
        self.assertIn("STRICT ENGINEER ACCURACY RULE", g_rosa)

        # 2. Partial ship grade, INVITED, UNKNOWN, and alias normalization
        g_mixed = ext.format_engineer_chitchat_grounding(
            {"star_system": "Sol"},
            theme_seed="Comparing Felicity Farseer, Oden Geiger, Uma Laszlo, Lei Chung, and Professor Ishmael Palin",
            banter_angle="fact",
        )
        self.assertIn("Felicity Farseer", g_mixed)
        self.assertIn("Grade 3/5 (60% toward Grade 4)", g_mixed)
        self.assertIn("Oden Geiger", g_mixed)
        self.assertIn("INVITED (invitation received; unlock requirement NOT yet completed)", g_mixed)
        self.assertIn("Uma Laszlo", g_mixed)
        self.assertIn("UNKNOWN (NOT yet discovered by the Commander)", g_mixed)
        self.assertIn("Lei Chung", g_mixed)
        self.assertIn("Grade 4/5 (10% toward Grade 5)", g_mixed)
        self.assertIn("Professor Palin", g_mixed)
        self.assertIn("Grade 5/5 (maxed)", g_mixed)

        # 3. Live EngineerProgress delta flips Oden Geiger from INVITED -> UNLOCKED
        ext.on_telemetry_event(
            "elite_dangerous_64",
            "EngineerProgress",
            {"event": "EngineerProgress", "Engineer": "Oden Geiger", "Progress": "Unlocked"},
            {"star_system": "Candiaei"},
        )
        g_oden = ext.format_engineer_chitchat_grounding(
            {"star_system": "Candiaei"},
            theme_seed="Oden Geiger",
            banter_angle="fact",
        )
        self.assertIn("Oden Geiger", g_oden)
        self.assertIn("UNLOCKED (Odyssey suit/weapon engineer", g_oden)

        # 4. EngineerCraft does NOT downgrade a Grade 5 ship engineer when crafting Level 1
        ext.on_telemetry_event(
            "elite_dangerous_64",
            "EngineerCraft",
            {"event": "EngineerCraft", "Engineer": "Professor Palin", "Level": 1},
            {"star_system": "Arque"},
        )
        g_palin = ext.format_engineer_chitchat_grounding(
            {"star_system": "Arque"},
            theme_seed="Professor Palin",
            banter_angle="fact",
        )
        self.assertIn("Grade 5/5 (maxed)", g_palin)

        # 5. Non-ED engineering topics (real-world / Old Earth / pop culture) add 0 tokens
        self.assertEqual(
            ext.format_engineer_chitchat_grounding(
                {"star_system": "Sol"},
                theme_seed="[REAL-WORLD SPACE/SCIENCE] The Mercury Seven astronauts convincing engineers to put a window",
                banter_angle="fact",
            ),
            "",
        )
        self.assertEqual(
            ext.format_engineer_chitchat_grounding(
                {"star_system": "Sol"},
                theme_seed="[OLD EARTH HISTORY] The first transatlantic telegraph cable taking engineers nearly a decade",
                banter_angle="fact",
            ),
            "",
        )
        self.assertEqual(
            ext.format_engineer_chitchat_grounding(
                {"star_system": "Sol"},
                theme_seed="Ringworld (dizzying mega-engineering scale)",
                banter_angle="pop_culture",
            ),
            "",
        )

        # 6. End-to-end CompanionChitChatManager._build_chitchat_prompt includes COMMANDER ENGINEER STATUS
        gm = MagicMock()
        gm.game_mode_enabled = True
        gm.should_suppress_alerts.return_value = False
        gm.get_callsign.return_value = "Commander"
        gm.is_character_roster_enabled.return_value = False
        gm.get_chitchat_deck_usage.return_value = {}
        gm.get_profile.return_value = {
            "display_name": "Elite Dangerous",
            "module_id": "elite_dangerous",
            "chitchat_history": [],
        }
        gm.active_extensions = {"elite_dangerous": ext}
        eng = MagicMock()
        eng.is_running = True
        mgr = CompanionChitChatManager(gm, engine=eng)
        mgr.stop()
        prompt = mgr._build_chitchat_prompt(
            "elite_dangerous_64",
            "Cruising through supercruise in Sol",
            {"emotive_voice": False, "profanity": "off"},
            banter_angle="fact",
            theme_seed=rosa_seed,
            state_snapshot={"star_system": "Sol"},
        )
        self.assertIn("COMMANDER ENGINEER STATUS", prompt)
        self.assertIn("Rosa Dayette", prompt)
        self.assertIn("UNLOCKED (Odyssey suit/weapon engineer", prompt)


class TestElitePanelTabsAndUIContracts(unittest.TestCase):
    def test_voice_fast_path_tab_regex_aliases(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            prof_path = Path(tmpdir) / "games.json"
            prof_path.write_text(
                json.dumps({
                    "active_profile": "elite_dangerous_64",
                    "game_mode_enabled": True,
                    "profiles": {"elite_dangerous_64": {"display_name": "Elite Dangerous", "keybinds": {}}},
                }),
                encoding="utf-8",
            )
            mock_eng = MagicMock()
            ge = GameEngine(profiles_path=str(prof_path), engine=mock_eng)
            ge.chitchat_manager.stop()
            ge.set_game_mode(True, user_explicit=True)
            try:
                cases = (
                    ("materials panel", "materials"),
                    ("open the materials tab", "materials"),
                    ("engineering panel", "engineering"),
                    ("bgs panel", "bgs_pp"),
                    ("show powerplay tab", "bgs_pp"),
                    ("switch to power play screen", "bgs_pp"),
                    ("factions panel", "bgs_pp"),
                    ("shopping panel", "shopping"),
                    ("open wishlist tab", "shopping"),
                    ("shopping list panel", "shopping"),
                    ("cart screen", "shopping"),
                    ("career tab", "career"),
                    ("open my stats panel", "career"),
                    ("show ranks panel", "career"),
                    ("switch to codex screen", "career"),
                    ("massacre tab", "missions"),
                    ("commander screen", "career"),
                    ("cmdr tab", "career"),
                    ("history panel", "career"),
                    ("missions screen", "missions"),
                    ("reputation tab", "career"),
                )
                for phrase, expected_tab in cases:
                    mock_eng.notify.reset_mock()
                    res = ge.intercept_voice_turn(phrase)
                    self.assertTrue(res.handled, f"Expected handled for '{phrase}'")
                    self.assertEqual(res.action_type, "panel_switch_tab")
                    self.assertEqual(res.details["tab"], expected_tab, f"Mismatch for '{phrase}'")
            finally:
                ge.stop()

    def test_construction_ship_loads_helper(self):
        from assets.game_modules.elite_dangerous.extension import compute_construction_ship_loads
        self.assertIsNone(compute_construction_ship_loads(1000, 0))
        self.assertIsNone(compute_construction_ship_loads(1000, -10))
        self.assertIsNone(compute_construction_ship_loads(1000, None))
        self.assertEqual(compute_construction_ship_loads(0, 720), 0)
        self.assertEqual(compute_construction_ship_loads(-5, 720), 0)
        self.assertEqual(compute_construction_ship_loads(720, 720), 1)
        self.assertEqual(compute_construction_ship_loads(1440, 720), 2)
        self.assertEqual(compute_construction_ship_loads(721, 720), 2)
        self.assertEqual(compute_construction_ship_loads(1, 784), 1)

    def test_panel_companion_ui_parity_career_and_csp(self):
        import re
        from tests._helpers import REPO_ROOT as repo_root
        mod = json.loads((repo_root / "assets/game_modules/elite_dangerous/module.json").read_text(encoding="utf-8"))
        aliases = mod.get("panel_tab_aliases", {})
        for al in ("career", "commander", "cmdr", "history", "stats", "reputation", "ranks", "codex"):
            self.assertEqual(aliases.get(al), ["career", "Career"])
        for al in ("missions", "mission", "contracts", "massacre", "community goal", "community goals", "cg", "cgs"):
            self.assertEqual(aliases.get(al), ["missions", "Missions"])
        self.assertEqual([t["id"] for t in mod.get("companion_tabs", [])], ["controls", "inventory", "plotter", "projects", "piracy", "career"])

        panel_html = (repo_root / "assets/game_modules/elite_dangerous/panel.html").read_text(encoding="utf-8")
        companion_html = (repo_root / "assets/game_modules/elite_dangerous/companion.html").read_text(encoding="utf-8")

        p_tabs = re.findall(r'class="icarus-tab-btn[^"]*"\s+data-tab="([^"]+)"', panel_html)
        c_tabs = re.findall(r'class="subtab-btn[^"]*"\s+data-subtab="([^"]+)"', companion_html)
        self.assertEqual(len(p_tabs), 11)
        self.assertEqual(len(c_tabs), 12)
        self.assertEqual(p_tabs[-4:], ["bgs_pp", "missions", "piracy", "career"])
        self.assertEqual(c_tabs[-5:], ["bgs_pp", "missions", "piracy", "career", "chatter"])

        self.assertIn("String(h.star_class || '')", panel_html)
        self.assertNotIn("['K', 'G', 'B', 'F', 'O', 'A', 'M'].some((c) => star.toUpperCase()", panel_html)

        for tok in ("chkAutoSwitchTabs", "unsoldRiskBox", "constructionMarketBanner", "shipCargoDetails", "shipCarrierDetails", "shipStoredModDetails", "careerRanksCard", "careerStatsCard", "routeBookmarksDetails", "45000"):
            self.assertIn(tok, panel_html)
        for tok in ("chkPhoneAutoSwitch", "phoneConstructionMarketBanner", "phoneShipCarrierDetails", "phoneShipStoredModDetails", "phoneCareerRanksCard", "phoneCareerStatsCard", "phoneRouteBookmarksDetails", "45000"):
            self.assertIn(tok, companion_html)

        p_ship = panel_html.split('id="pane-ship"', 1)[1].split('id="pane-system"', 1)[0]
        p_bgs = panel_html.split('id="pane-bgs_pp"', 1)[1].split('id="pane-missions"', 1)[0]
        p_missions = panel_html.split('id="pane-missions"', 1)[1].split('<!-- === END MISSIONS TAB === -->', 1)[0]
        p_career = panel_html.split('id="pane-career"', 1)[1].split('<!-- === END CAREER TAB === -->', 1)[0]
        self.assertNotIn("Commander Career History", p_ship)
        self.assertNotIn("massacreStackDetails", p_bgs)
        self.assertNotIn("bgsCommunityGoalsCard", p_bgs)
        self.assertNotIn("massacreStackDetails", p_career)
        self.assertIn("missionsActiveCard", p_missions)
        self.assertIn("massacreStackDetails", p_missions)
        self.assertIn("bgsCommunityGoalsCard", p_missions)
        self.assertIn("careerStatsCard", p_career)
        self.assertIn("careerRanksCard", p_career)
        self.assertIn("switchPanelTab('missions'", panel_html)

        c_ship = companion_html.split('id="pane-ship"', 1)[1].split('id="pane-cargo"', 1)[0]
        c_bgs = companion_html.split('id="pane-bgs_pp"', 1)[1].split('id="pane-missions"', 1)[0]
        c_missions = companion_html.split('id="pane-missions"', 1)[1].split('<!-- === END MISSIONS TAB === -->', 1)[0]
        c_career = companion_html.split('id="pane-career"', 1)[1].split('<!-- === END CAREER TAB === -->', 1)[0]
        self.assertNotIn("Commander Career History", c_ship)
        self.assertNotIn("phoneMassacreStackDetails", c_bgs)
        self.assertNotIn("phoneCgCard", c_bgs)
        self.assertNotIn("phoneMassacreStackDetails", c_career)
        self.assertIn("phoneMissionsCard", c_missions)
        self.assertIn("phoneMassacreStackDetails", c_missions)
        self.assertIn("phoneCgCard", c_missions)
        self.assertIn("phoneCareerStatsCard", c_career)
        self.assertIn("switchSubTab('missions'", companion_html)

        forbidden = [
            re.compile(r"(?i)\b(?:src|href|action)\s*=\s*[\"']\s*https?://"),
            re.compile(r"(?i)url\(\s*[\"']?\s*https?://"),
            re.compile(r"\bfetch\s*\("),
            re.compile(r"\bXMLHttpRequest\b"),
            re.compile(r"\bWebSocket\b"),
            re.compile(r"\bEventSource\b"),
            re.compile(r"\bsendBeacon\s*\("),
            re.compile(r"\bwindow\.open\s*\("),
            re.compile(r"(?i)\bpywebview\b"),
            re.compile(r"(?i)\ballow-same-origin\b"),
        ]
        for label, html in (("panel.html", panel_html), ("companion.html", companion_html)):
            for pat in forbidden:
                self.assertIsNone(pat.search(html), f"Forbidden pattern {pat.pattern} matched in {label}")

    def test_plot_next_jump_hybrid_target_vs_plot_routing(self):
        def _make_bridge():
            bridge = GuiBridge.__new__(GuiBridge)
            bridge.game_mgr = MagicMock()
            bridge.game_mgr.data = {"active_profile": "elite_dangerous_64"}
            bridge.game_mgr.get_input_mode.return_value = "autonomous"
            bridge.game_mgr.get_profile.return_value = {
                "display_name": "Elite Dangerous",
                "module_id": "elite_dangerous",
                "process_name": "EliteDangerous64.exe",
                "keybinds": {},
            }
            bridge.game_mgr.active_telemetry_adapter = None
            bridge._sync_ed_plotter_state_from_adapter = MagicMock()
            bridge._focus_active_game_window = MagicMock(return_value=True)
            return bridge

        # 1. Resolved single-jump Neutron Superhighway hop -> uses Target System
        b1 = _make_bridge()
        b1.game_mgr.ed_plotter.copy_next_hop.return_value = {
            "success": True,
            "system": "Byoomi RX-S d4-3235",
            "active_route_type": "neutron",
            "active_next_hop": {"index": 1, "system": "Byoomi RX-S d4-3235", "jumps_to_next": 1, "is_macro_spine": False},
            "routes": {
                "neutron": {
                    "hops": [
                        {"index": 0, "system": "Current Neutron", "status": "completed"},
                        {"index": 1, "system": "Byoomi RX-S d4-3235", "jumps_to_next": 1, "is_macro_spine": False, "status": "pending"},
                    ]
                }
            },
            "telemetry": {"star_system": "Current Neutron", "jump_range_ly": 70.26, "fsd_boost_multiplier": 6.0},
        }
        with patch("core.game_nav.GameNavigator") as mock_nav_cls:
            mock_nav = mock_nav_cls.return_value
            mock_nav.search_and_route_destination.return_value = {"status": "success", "verified": True, "route_action": "target"}
            r1 = b1.ed_plotter_plot_next_hop(async_run=False)
        self.assertTrue(r1["ok"])
        self.assertEqual(r1["route_action"], "target")
        mock_nav.search_and_route_destination.assert_called_once_with(destination_name="Byoomi RX-S d4-3235", route_action="target")

        # 2. Macro-spine Neutron hop or jumps_to_next > 1 -> uses Plot Route
        for bad_hop in (
            {"index": 1, "system": "Distant Spine", "jumps_to_next": 1, "is_macro_spine": True},
            {"index": 1, "system": "Multi Hop", "jumps_to_next": 3, "is_macro_spine": False},
        ):
            b2 = _make_bridge()
            b2.game_mgr.ed_plotter.copy_next_hop.return_value = {
                "success": True,
                "system": bad_hop["system"],
                "active_route_type": "neutron",
                "active_next_hop": bad_hop,
                "routes": {"neutron": {"hops": [{"index": 0, "system": "Start", "status": "completed"}, bad_hop]}},
                "telemetry": {"star_system": "Start", "jump_range_ly": 70.26},
            }
            with patch("core.game_nav.GameNavigator") as mock_nav_cls:
                mock_nav = mock_nav_cls.return_value
                mock_nav.search_and_route_destination.return_value = {"status": "success", "verified": True}
                r2 = b2.ed_plotter_plot_next_hop(async_run=False)
            self.assertEqual(r2["route_action"], "plot")
            mock_nav.search_and_route_destination.assert_called_once_with(destination_name=bad_hop["system"])

        # 3. Off-route Neutron hop beyond current single-jump range -> uses Plot Route
        b3 = _make_bridge()
        b3.game_mgr.ed_plotter.copy_next_hop.return_value = {
            "success": True,
            "system": "Target Neutron",
            "active_route_type": "neutron",
            "active_next_hop": {
                "index": 1,
                "system": "Target Neutron",
                "jumps_to_next": 1,
                "is_macro_spine": False,
                "coords": [300.0, 0.0, 0.0],
            },
            "routes": {"neutron": {"hops": [{"index": 0, "system": "Prev Neutron", "status": "completed"}, {"index": 1, "system": "Target Neutron", "status": "pending"}]}},
            "telemetry": {"star_system": "Detour Star", "star_pos": [0.0, 0.0, 0.0], "jump_range_ly": 70.0, "fsd_supercharged": False},
        }
        with patch("core.game_nav.GameNavigator") as mock_nav_cls:
            mock_nav = mock_nav_cls.return_value
            mock_nav.search_and_route_destination.return_value = {"status": "success", "verified": True}
            r3 = b3.ed_plotter_plot_next_hop(async_run=False)
        self.assertEqual(r3["route_action"], "plot")
        mock_nav.search_and_route_destination.assert_called_once_with(destination_name="Target Neutron")

        # 4. Multi-jump Cargo Vector leg -> Plot Route; single-jump Cargo Vector leg -> Target System
        b4 = _make_bridge()
        b4.game_mgr.ed_plotter.copy_next_hop.return_value = {
            "success": True,
            "system": "Trade Dest",
            "active_route_type": "cargo",
            "active_next_hop": {"index": 1, "system": "Trade Dest", "distance_ly": 120.0},
            "routes": {"cargo": {"hops": [{"index": 0, "system": "Trade Src", "status": "completed"}, {"index": 1, "system": "Trade Dest", "distance_ly": 120.0}]}},
            "telemetry": {"star_system": "Trade Src", "jump_range_ly": 45.0},
        }
        with patch("core.game_nav.GameNavigator") as mock_nav_cls:
            mock_nav = mock_nav_cls.return_value
            mock_nav.search_and_route_destination.return_value = {"status": "success", "verified": True}
            r4 = b4.ed_plotter_plot_next_hop(async_run=False)
        self.assertEqual(r4["route_action"], "plot")
        mock_nav.search_and_route_destination.assert_called_once_with(destination_name="Trade Dest")

        b5 = _make_bridge()
        b5.game_mgr.ed_plotter.copy_next_hop.return_value = {
            "success": True,
            "system": "Nearby Trade",
            "active_route_type": "cargo",
            "active_next_hop": {"index": 1, "system": "Nearby Trade", "distance_ly": 25.0},
            "routes": {"cargo": {"hops": [{"index": 0, "system": "Trade Src", "status": "completed"}, {"index": 1, "system": "Nearby Trade", "distance_ly": 25.0}]}},
            "telemetry": {"star_system": "Trade Src", "jump_range_ly": 45.0},
        }
        with patch("core.game_nav.GameNavigator") as mock_nav_cls:
            mock_nav = mock_nav_cls.return_value
            mock_nav.search_and_route_destination.return_value = {"status": "success", "verified": True}
            r5 = b5.ed_plotter_plot_next_hop(async_run=False)
        self.assertEqual(r5["route_action"], "target")
        mock_nav.search_and_route_destination.assert_called_once_with(destination_name="Nearby Trade", route_action="target")

        # 5. Fleet Carrier route -> Plot Route
        b6 = _make_bridge()
        b6.game_mgr.ed_plotter.copy_next_hop.return_value = {
            "success": True,
            "system": "Carrier Stop",
            "active_route_type": "carrier",
            "active_next_hop": {"index": 1, "system": "Carrier Stop", "distance_ly": 490.0},
            "routes": {"carrier": {"hops": [{"index": 0, "system": "Carrier Start"}, {"index": 1, "system": "Carrier Stop"}]}},
            "telemetry": {"star_system": "Carrier Start", "jump_range_ly": 70.0},
        }
        with patch("core.game_nav.GameNavigator") as mock_nav_cls:
            mock_nav = mock_nav_cls.return_value
            mock_nav.search_and_route_destination.return_value = {"status": "success", "verified": True}
            r6 = b6.ed_plotter_plot_next_hop(async_run=False)
        self.assertEqual(r6["route_action"], "plot")
        mock_nav.search_and_route_destination.assert_called_once_with(destination_name="Carrier Stop")

    def test_voice_plot_next_route_hop_uses_hybrid_target_vs_plot(self):
        from core.game_engine import GameEngine

        def _make_ge(tel_state, hop_snapshot):
            ge = GameEngine.__new__(GameEngine)
            ge.engine = None
            ge.manager = MagicMock()
            ge.manager.data = {"active_profile": "elite_dangerous_64"}
            ge.manager.get_input_mode.return_value = "autonomous"
            ge.manager.get_profile.return_value = {
                "display_name": "Elite Dangerous",
                "module_id": "elite_dangerous",
                "process_name": "EliteDangerous64.exe",
                "keybinds": {},
            }
            ge.manager.vision_client = None
            adapter = MagicMock()
            adapter.get_state.return_value = tel_state
            ge.manager.active_telemetry_adapter = adapter
            ge.manager.ed_plotter.copy_next_hop.return_value = hop_snapshot
            return ge, adapter

        # 1. Single-jump Neutron hop via voice -> calls Target System and syncs telemetry via get_state()
        ge1, adp1 = _make_ge(
            {"star_system": "Current Neutron", "jump_range_ly": 70.26, "fsd_boost_multiplier": 6.0},
            {
                "success": True,
                "system": "Byoomi RX-S d4-3235",
                "active_route_type": "neutron",
                "active_next_hop": {"index": 1, "system": "Byoomi RX-S d4-3235", "jumps_to_next": 1, "is_macro_spine": False},
                "routes": {
                    "neutron": {
                        "hops": [
                            {"index": 0, "system": "Current Neutron", "status": "completed"},
                            {"index": 1, "system": "Byoomi RX-S d4-3235", "jumps_to_next": 1, "is_macro_spine": False},
                        ]
                    }
                },
                "telemetry": {},
            },
        )
        with patch("core.game_nav.GameNavigator") as mock_nav_cls:
            mock_nav = mock_nav_cls.return_value
            mock_nav.search_and_route_destination.return_value = {"status": "success", "verified": True}
            res1 = ge1.plot_next_route_hop(async_run=False)
        self.assertTrue(res1["ok"])
        self.assertEqual(res1["route_action"], "target")
        self.assertIn("Targeted next hop", res1["ack"])
        ge1.manager.ed_plotter.sync_telemetry_from_state.assert_called_once()
        adp1.get_state.assert_called_once()
        mock_nav.search_and_route_destination.assert_called_once_with(destination_name="Byoomi RX-S d4-3235", route_action="target")

        # 2. Multi-jump Cargo Vector hop via voice -> uses Plot Route
        ge2, _ = _make_ge(
            {"star_system": "Trade Src", "jump_range_ly": 45.0},
            {
                "success": True,
                "system": "Trade Dest",
                "active_route_type": "cargo",
                "active_next_hop": {"index": 1, "system": "Trade Dest", "distance_ly": 120.0},
                "routes": {"cargo": {"hops": [{"index": 0, "system": "Trade Src"}, {"index": 1, "system": "Trade Dest", "distance_ly": 120.0}]}},
                "telemetry": {},
            },
        )
        with patch("core.game_nav.GameNavigator") as mock_nav_cls:
            mock_nav = mock_nav_cls.return_value
            mock_nav.search_and_route_destination.return_value = {"status": "success", "verified": True}
            res2 = ge2.plot_next_route_hop(async_run=False)
        self.assertTrue(res2["ok"])
        self.assertEqual(res2["route_action"], "plot")
        self.assertIn("Plotted next hop", res2["ack"])
        mock_nav.search_and_route_destination.assert_called_once_with(destination_name="Trade Dest")

    def test_hybrid_target_vs_plot_uses_real_telemetry_and_checks_on_route_distance(self):
        from core.game_nav import should_target_next_hop_instead_of_plot

        # 1. On-route Neutron hop labeled jumps_to_next=1 beyond 6x boosted range (445 > 421.56) -> Plot Route
        hop_over = {
            "active_route_type": "neutron",
            "active_next_hop": {"index": 2, "system": "Too Far Neutron", "jumps_to_next": 1, "is_macro_spine": False, "distance_ly": 445.0},
            "routes": {
                "neutron": {
                    "hops": [
                        {"index": 1, "system": "Prev Neutron", "is_neutron": True, "status": "completed"},
                        {"index": 2, "system": "Too Far Neutron", "jumps_to_next": 1, "is_macro_spine": False, "distance_ly": 445.0, "status": "current"},
                    ]
                }
            },
            "telemetry": {
                "star_system": "Prev Neutron",
                "current_jump_range": 70.26,
                "laden_jump_range": 70.26,
                "has_mkii_fsd": True,
                "is_supercharged": True,
            },
        }
        self.assertFalse(should_target_next_hop_instead_of_plot(hop_over))

        # 2. Same ship at a Neutron Star with distance_ly=418.0 (<= 421.56) even before JetConeBoost -> Set Target
        hop_boost_ok = {
            **hop_over,
            "active_next_hop": {"index": 2, "system": "Reachable Neutron", "jumps_to_next": 1, "is_macro_spine": False, "distance_ly": 418.0},
            "routes": {
                "neutron": {
                    "hops": [
                        {"index": 1, "system": "Prev Neutron", "is_neutron": True, "status": "completed"},
                        {"index": 2, "system": "Reachable Neutron", "jumps_to_next": 1, "is_macro_spine": False, "distance_ly": 418.0, "status": "current"},
                    ]
                }
            },
        }
        self.assertTrue(should_target_next_hop_instead_of_plot(hop_boost_ok, {"star_system": "Prev Neutron", "fsd_supercharged": False}))

        # 3. Non-neutron star unboosted: 120 LY (> 70.26) -> Plot Route; 65 LY (<= 70.26) -> Set Target
        def _make_unboosted(dist_ly):
            return {
                "active_route_type": "neutron",
                "active_next_hop": {"index": 2, "system": "Next Hop", "jumps_to_next": 1, "is_macro_spine": False, "distance_ly": dist_ly},
                "routes": {
                    "neutron": {
                        "hops": [
                            {"index": 1, "system": "Fuel Star", "is_neutron": False, "status": "completed"},
                            {"index": 2, "system": "Next Hop", "jumps_to_next": 1, "is_macro_spine": False, "distance_ly": dist_ly, "status": "current"},
                        ]
                    }
                },
                "telemetry": {
                    "star_system": "Fuel Star",
                    "current_jump_range": 70.26,
                    "laden_jump_range": 70.26,
                    "has_mkii_fsd": True,
                    "is_supercharged": False,
                },
            }

        self.assertFalse(should_target_next_hop_instead_of_plot(_make_unboosted(120.0), {"fsd_supercharged": False, "star_class": "K"}))
        self.assertTrue(should_target_next_hop_instead_of_plot(_make_unboosted(65.0), {"fsd_supercharged": False, "star_class": "K"}))

        # 4. Real telemetry keys (laden_jump_range, no jump_range_ly) on Cargo Vector
        cargo_base = {
            "active_route_type": "cargo",
            "routes": {"cargo": {"hops": [{"index": 1, "system": "Src", "status": "completed"}, {"index": 2, "system": "Dst", "distance_ly": 30.0}]}},
            "telemetry": {"star_system": "Src", "laden_jump_range": 45.0, "current_jump_range": 52.0},
        }
        self.assertTrue(should_target_next_hop_instead_of_plot({**cargo_base, "active_next_hop": {"index": 2, "system": "Dst", "distance_ly": 30.0}}))
        self.assertFalse(should_target_next_hop_instead_of_plot({**cargo_base, "active_next_hop": {"index": 2, "system": "Dst", "distance_ly": 60.0}}))

        # 5. Off-route supercharged 6x Caspian Explorer with coords: 380 LY -> Set Target; 450 LY -> Plot Route
        def _make_off_route(x_coord):
            return {
                "active_route_type": "neutron",
                "active_next_hop": {"index": 2, "system": "Detour Target", "jumps_to_next": 1, "is_macro_spine": False, "coords": [x_coord, 0.0, 0.0]},
                "routes": {
                    "neutron": {
                        "hops": [
                            {"index": 1, "system": "Prev Neutron", "is_neutron": True, "status": "completed"},
                            {"index": 2, "system": "Detour Target", "jumps_to_next": 1, "is_macro_spine": False, "status": "current"},
                        ]
                    }
                },
                "telemetry": {
                    "star_system": "Detour Star",
                    "star_pos": [0.0, 0.0, 0.0],
                    "current_jump_range": 70.26,
                    "has_mkii_fsd": True,
                    "is_supercharged": True,
                },
            }

        self.assertTrue(should_target_next_hop_instead_of_plot(_make_off_route(380.0)))
        self.assertFalse(should_target_next_hop_instead_of_plot(_make_off_route(450.0)))

    def test_chitchat_prompt_grounds_empty_and_loaded_cargo(self):
        from assets.game_modules.elite_dangerous.extension import EliteDangerousExtension

        ext = EliteDangerousExtension()
        gm = MagicMock()
        gm.get_callsign.return_value = "Commander"
        gm.get_profile.return_value = {
            "display_name": "Elite Dangerous",
            "module_id": "elite_dangerous",
            "chitchat_history": [
                "goal_checkin: Just twelve limpets rattling around the cargo bay, Commander.",
            ],
        }
        gm.is_character_roster_enabled.return_value = False
        gm.is_crew_banter_enabled.return_value = False
        gm.active_extensions = {"elite_dangerous": ext}
        gm.active_telemetry_adapter = None
        gm.ed_plotter = None

        mgr = CompanionChitChatManager(gm, engine=None)
        mgr.stop()
        settings = {
            "frequency": "chatty",
            "allow_profanity": False,
            "emotive_voice": False,
            "topic_relevant": True,
        }

        # Case A: Empty hold -> explicit empty grounding + stale anti-repetition warning + extension guidance
        p_empty = mgr._build_chitchat_prompt(
            "elite_dangerous_64",
            "Event=FSDJump, Location=Los",
            settings,
            banter_angle="recent_discovery_callback",
            state_snapshot={
                "star_system": "Los",
                "cargo_count": 0,
                "cargo_items": [],
                "cargo_capacity": 4,
            },
        )
        self.assertIn("LIVE CARGO HOLD (ground truth): COMPLETELY EMPTY (0t / 4t capacity)", p_empty)
        self.assertIn("NEVER carry over cargo mentioned in past remarks", p_empty)
        self.assertIn("OUTDATED past remarks — NOT current ship state, cargo, or location", p_empty)
        self.assertIn("Hold is empty (0t).", p_empty)
        empty_grounding = p_empty.split("LIVE CARGO HOLD", 1)[1].split("Sound like", 1)[0]
        self.assertNotIn("limpet", empty_grounding.lower())

        # Case B: Limpets-only hold -> suppressed completely from commentary grounding & goal_checkin riff cue
        p_loaded = mgr._build_chitchat_prompt(
            "elite_dangerous_64",
            "Event=FSDJump, Location=Los",
            settings,
            banter_angle="goal_checkin",
            state_snapshot={
                "star_system": "Los",
                "cargo_count": 12,
                "cargo_items": [{"name": "Limpet", "count": 12}],
                "cargo_capacity": 16,
            },
        )
        self.assertNotIn("LIVE CARGO HOLD", p_loaded)
        self.assertNotIn("UTILITY / NULL-VALUE", p_loaded)
        self.assertNotIn("player's live cargo", p_loaded)

        # Case B2: Mixed hold (Gold x10 + Limpet x12) -> shows Gold x10 and 10t only
        p_mixed = mgr._build_chitchat_prompt(
            "elite_dangerous_64",
            "Event=FSDJump, Location=Los",
            settings,
            banter_angle="goal_checkin",
            state_snapshot={
                "star_system": "Los",
                "cargo_count": 22,
                "cargo_items": [
                    {"name": "Gold", "count": 10},
                    {"name": "Limpet", "count": 12},
                ],
                "cargo_capacity": 64,
            },
        )
        self.assertIn("LIVE CARGO HOLD (ground truth — 10t / 64t capacity): Gold x10", p_mixed)
        self.assertNotIn("Limpet x12", p_mixed)
        self.assertIn("player's live cargo (only if non-empty)", p_mixed)

        # Case C: Partial state_snapshot missing cargo keys falls back to adapter.get_state()
        adapter = MagicMock()
        adapter.get_state.return_value = {
            "star_system": "Los",
            "cargo_count": 0,
            "cargo_items": [],
            "cargo_capacity": 4,
        }
        gm.active_telemetry_adapter = adapter
        p_fallback = mgr._build_chitchat_prompt(
            "elite_dangerous_64",
            "Event=Docked, Location=Los",
            settings,
            banter_angle="goal_checkin",
            state_snapshot={"star_system": "Los"},
        )
        self.assertIn("LIVE CARGO HOLD (ground truth): COMPLETELY EMPTY (0t / 4t capacity)", p_fallback)

        # Case D: Non-cargo game (no cargo keys) and loading screen suppress LIVE CARGO HOLD
        gm.active_telemetry_adapter = None
        gm.active_extensions = {}
        p_non_cargo = mgr._build_chitchat_prompt(
            "other_game",
            "Event=SceneChange",
            settings,
            state_snapshot={"zone": "Tavern"},
        )
        self.assertNotIn("LIVE CARGO HOLD", p_non_cargo)

        gm.active_extensions = {"elite_dangerous": ext}
        p_loading = mgr._build_chitchat_prompt(
            "elite_dangerous_64",
            "Event=LoadGame",
            settings,
            state_snapshot={
                "in_menu_or_loading": True,
                "cargo_count": 0,
                "cargo_items": [],
                "cargo_capacity": 4,
            },
        )
        self.assertNotIn("LIVE CARGO HOLD", p_loading)

    def test_declarative_commander_notoriety_and_station_legal_fields(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tdir = Path(tmpdir)
            cur_j = tdir / "Journal.2026-12-21T090000.01.log"
            cur_j.write_text("", encoding="utf-8")
            mod = get_module_for_game("elite_dangerous")
            prof = {
                "display_name": "Elite Dangerous",
                "module_id": "elite_dangerous",
                "telemetry": dict(mod["telemetry"], dir=str(tdir)),
            }
            adapter = DeclarativeFileTelemetryAdapter("elite_dangerous_64", profile=prof, journal_dir=str(tdir))
            adapter._parse_event_line(json.dumps({"event": "LoadGame", "Commander": "Retholtz", "Ship": "krait_mkii"}))
            adapter._parse_event_line(json.dumps({"event": "Statistics", "Crime": {"Notoriety": 4}}))
            adapter._parse_event_line(json.dumps({
                "event": "Docked",
                "StarSystem": "Sol",
                "StationName": "Mars High",
                "StationType": "Orbis",
                "StationFaction": {"Name": "Mother Gaia"},
                "StationAllegiance": "Federation",
                "StationGovernment_Localised": "Democracy",
                "Wanted": True,
                "ActiveFine": True,
            }))
            st = adapter.get_state()
            self.assertEqual(st.get("commander_name"), "Retholtz")
            self.assertEqual(st.get("notoriety"), 4)
            self.assertEqual(st.get("station_faction"), "Mother Gaia")
            self.assertEqual(st.get("station_allegiance"), "Federation")
            self.assertEqual(st.get("station_government"), "Democracy")
            self.assertTrue(st.get("station_wanted"))
            self.assertTrue(st.get("station_active_fine"))

            adapter._parse_event_line(json.dumps({"event": "Undocked", "StationName": "Mars High"}))
            st2 = adapter.get_state()
            self.assertIsNone(st2.get("station_faction"))
            self.assertFalse(st2.get("station_wanted"))
            self.assertFalse(st2.get("station_active_fine"))

            adapter._parse_event_line(json.dumps({"event": "Commander", "Name": "Retholtz Jr"}))
            self.assertEqual(adapter.get_state().get("commander_name"), "Retholtz Jr")

    def test_chitchat_respects_extension_routing_suppress_and_force_crew(self):
        gm = MagicMock()
        gm.game_mode_enabled = True
        gm.should_suppress_alerts.return_value = False
        gm.get_callsign.return_value = "Boss"
        gm.get_profile.return_value = {
            "display_name": "Elite Dangerous",
            "module_id": "elite_dangerous",
            "chitchat_frequency": "rare",
            "chitchat_history": [],
        }
        gm.is_character_roster_enabled.return_value = False
        gm.get_chitchat_deck_usage.return_value = {}

        ext = MagicMock()
        ext.matches_game.return_value = True
        ext.describe_chitchat_context.return_value = None
        ext.describe_chitchat_grounding.return_value = ""
        ext.describe_cargo_context.return_value = None
        gm.active_extensions = {"elite_dangerous": ext}

        eng = MagicMock()
        eng.is_running = True
        eng.is_speaking = False
        eng._is_speaking = False
        eng.is_user_speaking = False
        eng._user_speaking = False
        eng.is_tool_executing = False
        eng.tts_manager = None
        eng._get_tts_playback_lock.return_value = MagicMock(locked=lambda: False)

        mgr = CompanionChitChatManager(gm, engine=eng)
        mgr.stop()
        # Simulate recent chatter cooldown + 0% event probability so normal path would skip
        mgr._last_chitchat_ts = time.time()
        mgr._next_cooldown_sec = 9999.0

        with patch("core.game_triggers._is_game_process_actively_running", return_value=True), \
             patch("core.game_triggers._dispatch_engine_proactive_prompt", return_value=True) as mock_disp, \
             patch("core.game_triggers.random.random", return_value=0.99):
            # 1. suppress => returns False and does not dispatch
            ext.resolve_event_chatter_routing.return_value = "suppress"
            res_sup = mgr.on_telemetry_event(
                "elite_dangerous_64",
                "Docked",
                {"event": "Docked", "StationName": "Mars High", "StarSystem": "Sol"},
                {"star_system": "Sol", "station": "Mars High", "docked": True},
            )
            self.assertFalse(res_sup)
            mock_disp.assert_not_called()

            # 2. force_crew => bypasses cooldown and event_prob, dispatches crew prompt with landed rule
            ext.resolve_event_chatter_routing.return_value = "force_crew"
            res_force = mgr.on_telemetry_event(
                "elite_dangerous_64",
                "Docked",
                {"event": "Docked", "StationName": "Mars High", "StarSystem": "Sol"},
                {"star_system": "Sol", "station": "Mars High", "docked": True},
            )
            self.assertTrue(res_force)
            deadline = time.time() + 2.0
            while not mock_disp.called and time.time() < deadline:
                time.sleep(0.02)
            self.assertTrue(mock_disp.called)
            prompt_sent = mock_disp.call_args[0][1]
            self.assertIn("already touched down", prompt_sent.lower())

    def test_extension_grounding_injects_departure_settlement_raid_details(self):
        from core.game_extensions import load_bundled_extension
        ext = load_bundled_extension("elite_dangerous")
        fake_radio = MagicMock()
        fake_radio.get_departure_raid_grounding.return_value = (
            "SETTLEMENT RAID / DARK SITE (ground truth for departure from Lorenz's Installation): "
            "Power Regulator was PULLED and 7 on-foot kills were logged."
        )
        ext.ambient_radio = fake_radio
        g_undock = ext.describe_chitchat_grounding({"star_system": "Los"}, event_type="Undocked")
        self.assertIn("Power Regulator was PULLED", g_undock)
        self.assertIn("7 on-foot kills", g_undock)

    def test_no_lore_mashup_on_direct_events_or_standalone_idle_topics(self):
        gm = MagicMock()
        gm.game_mode_enabled = True
        gm.should_suppress_alerts.return_value = False
        gm.get_callsign.return_value = "Boss"
        gm.is_character_roster_enabled.return_value = False
        gm.get_chitchat_deck_usage.return_value = {}
        gm.active_extensions = {}
        fresh_log = [{"id": "log_heist_1", "summary": "Completed heist at Lorenz's Installation", "timestamp": time.time()}]
        gm.get_profile.return_value = {
            "display_name": "Elite Dangerous",
            "module_id": "elite_dangerous",
            "chitchat_frequency": "chatty",
            "chitchat_topic_facts": True,
            "chitchat_topic_relevant": True,
            "chitchat_history": [],
            "copilot_log": fresh_log,
            "scratchpad_raw": "Deliver heist loot",
        }
        eng = MagicMock()
        eng.is_running = True
        eng.is_speaking = False
        eng._is_speaking = False
        eng.is_user_speaking = False
        eng._user_speaking = False
        eng.is_tool_executing = False
        eng.tts_manager = None
        eng._get_tts_playback_lock.return_value = MagicMock(locked=lambda: False)

        mgr = CompanionChitChatManager(gm, engine=eng)
        mgr.stop()

        # 1. MissionCompleted unpacks title, faction, and reward
        ctx_mc = mgr._enrich_event_context(
            "MissionCompleted",
            {
                "event": "MissionCompleted",
                "LocalisedName": "Acquire a sample from Lorenz's Installation",
                "Faction": "Colonia Council",
                "Reward": 520000,
            },
            {"star_system": "Colonia", "station": "Barthwal Synthetics Plant"},
        )
        self.assertIn("Acquire a sample from Lorenz's Installation", ctx_mc)
        self.assertIn("Colonia Council", ctx_mc)
        self.assertIn("520,000 Cr", ctx_mc)

        # 2. force_crew Undocked uses 'banter' angle and does NOT pull random lore theme
        with patch("core.game_triggers._is_game_process_actively_running", return_value=True), \
             patch("core.game_triggers._dispatch_engine_proactive_prompt", return_value=True) as mock_disp, \
             patch.object(mgr, "_resolve_extension_chatter_routing", return_value="force_crew"), \
             patch.object(mgr, "_pick_idle_banter_angle", side_effect=AssertionError("Must not roll idle lore on direct event!")):
            ok = mgr.on_telemetry_event(
                "elite_dangerous_64",
                "Undocked",
                {"event": "Undocked", "StationName": "Lorenz's Installation"},
                {"star_system": "Los"},
            )
            self.assertTrue(ok)
            deadline = time.time() + 2.0
            while not mock_disp.called and time.time() < deadline:
                time.sleep(0.02)
            self.assertTrue(mock_disp.called)
            sent_p = mock_disp.call_args[0][1]
            self.assertIn("Stay strictly focused on the immediate event", sent_p)
            self.assertNotIn("Generation Ships", sent_p)

        # 3. Standalone idle 'fact' turn must NOT consume copilot_log or staple Recent discovery onto lore
        mgr._running = True
        mgr._last_idle_topic_ts = 0.0
        mgr._last_chitchat_ts = 0.0
        mgr._next_idle_sec = 0.0
        mgr._active_freq_rolled = "chatty"
        captured_idle = []

        def _capture_prompt(_eng, prompt):
            captured_idle.append(prompt)
            mgr._running = False
            return True

        with patch.object(mgr, "_can_chitchat_now", return_value=True), \
             patch.object(mgr, "_pick_idle_banter_angle", return_value=("fact", "[LORE] Ancient sub-light Generation Ships")), \
             patch("core.game_triggers._dispatch_engine_proactive_prompt", side_effect=_capture_prompt), \
             patch("core.game_triggers.time.sleep", return_value=None):
            mgr._idle_loop()

        self.assertEqual(len(captured_idle), 1)
        self.assertIn("Ancient sub-light Generation Ships", captured_idle[0])
        self.assertNotIn("Recent discovery:", captured_idle[0])
        self.assertNotIn("Lorenz's Installation", captured_idle[0])
        # Milestone remains unconsumed for a future relevant-info turn
        self.assertEqual(mgr._last_mentioned_copilot_log_id, "")

    def test_active_mission_context_and_accept_redirect_crew_quips(self):
        from assets.game_modules.elite_dangerous.extension import EliteDangerousExtension
        from assets.game_modules.elite_dangerous.mission_tracker import MissionTracker
        from core.game_manager import GameManager

        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "history.db"
            now_ts = 1_700_000_000.0
            tracker = MissionTracker(db_path=str(db_path), clock=lambda: now_ts)

            # Active on-foot assassination matching current settlement
            tracker.handle_journal_event("MissionAccepted", {
                "timestamp": "2023-11-14T22:10:00Z",
                "MissionID": 101,
                "Name": "Mission_OnFoot_AssassinationIllegal_MB",
                "LocalisedName": "Eliminate Theodore Garza",
                "Faction": "Ukraine Colonist Alliance",
                "Target": "Theodore Garza",
                "DestinationSystem": "Kojeara",
                "DestinationSettlement": "Malyarenko's Mineralogical",
                "Expiry": "2023-11-15T05:00:00Z",
                "Reward": 173677,
            })
            # Redirected contract ready for turn-in in another system
            tracker.handle_journal_event("MissionAccepted", {
                "timestamp": "2023-11-14T22:00:00Z",
                "MissionID": 102,
                "Name": "Mission_OnFoot_ProductionHeist_MB",
                "LocalisedName": "Acquire a sample from Lorenz's Installation",
                "Faction": "Jaques",
                "DestinationSystem": "Ratraii",
                "DestinationSettlement": "Lorenz's Installation",
                "Expiry": "2023-11-15T05:00:00Z",
                "Reward": 195247,
            })
            tracker.handle_journal_event("MissionRedirected", {
                "timestamp": "2023-11-14T22:12:00Z",
                "MissionID": 102,
                "NewDestinationStation": "Barthwal Synthetics Plant",
                "NewDestinationSystem": "Colonia",
            })
            # Expired mission -> excluded
            tracker.handle_journal_event("MissionAccepted", {
                "timestamp": "2023-11-13T00:00:00Z",
                "MissionID": 103,
                "Name": "Mission_Courier",
                "LocalisedName": "Old Expired Courier",
                "DestinationSystem": "Sol",
                "Expiry": "2023-11-13T05:00:00Z",
                "Reward": 50000,
            })

            # 1. MissionTracker formatter prioritizes current site/system, marks redirected, excludes expired
            summary = tracker.format_active_missions_for_prompt(
                current_system="Kojeara",
                current_station="Malyarenko's Mineralogical",
                max_items=4,
            )
            self.assertIn("ACTIVE MISSIONS (2):", summary)
            self.assertIn("Eliminate Theodore Garza [on-foot]", summary)
            self.assertIn("Malyarenko's Mineralogical in Kojeara", summary)
            self.assertIn("Ukraine Colonist Alliance", summary)
            self.assertIn("173,677 Cr", summary)
            self.assertIn("READY FOR TURN-IN at Barthwal Synthetics Plant (Colonia)", summary)
            self.assertNotIn("Old Expired Courier", summary)
            # Current settlement mission appears first
            self.assertLess(summary.index("Eliminate Theodore Garza"), summary.index("Acquire a sample"))

            # 2. Extension & GameManager live telemetry helper
            ext = EliteDangerousExtension()
            ext.mission_tracker = tracker
            gm = MagicMock()
            gm.data = {"active_profile": "elite_dangerous_64"}
            gm.get_profile.return_value = {
                "display_name": "Elite Dangerous",
                "module_id": "elite_dangerous",
                "chitchat_frequency": "chatty",
                "chitchat_history": [],
            }
            gm.get_callsign.return_value = "Commander"
            gm.is_character_roster_enabled.return_value = False
            gm.is_crew_banter_enabled.return_value = False
            gm.active_extensions = {"elite_dangerous": ext}
            gm.active_telemetry_adapter = MagicMock()
            gm.active_telemetry_adapter.get_state.return_value = {
                "star_system": "Kojeara",
                "station": "Malyarenko's Mineralogical",
            }
            gm.game_mode_enabled = True
            gm.should_suppress_alerts.return_value = False
            gm.get_chitchat_deck_usage.return_value = {}
            ext.game_manager = gm

            ext_ctx = ext.describe_live_telemetry_context(
                "elite_dangerous_64",
                state_snapshot={"star_system": "Kojeara", "station": "Malyarenko's Mineralogical"},
            )
            self.assertIn("Eliminate Theodore Garza", ext_ctx)

            gm_ctx = GameManager.format_extension_live_telemetry_context(gm, "elite_dangerous_64")
            self.assertIn("ACTIVE MISSIONS (2):", gm_ctx)
            self.assertIn("Eliminate Theodore Garza", gm_ctx)

            # 3. CompanionChitChatManager includes ACTIVE MISSIONS on contextual angles, omits on standalone idle topics
            eng = MagicMock()
            eng.is_running = True
            eng.is_speaking = False
            eng._is_speaking = False
            eng.is_user_speaking = False
            eng._user_speaking = False
            eng.is_tool_executing = False
            eng.tts_manager = None
            eng._get_tts_playback_lock.return_value = MagicMock(locked=lambda: False)

            mgr = CompanionChitChatManager(gm, engine=eng)
            mgr.stop()
            settings = {"frequency": "chatty", "allow_profanity": False, "emotive_voice": False, "topic_relevant": True}
            st_snap = {"star_system": "Kojeara", "station": "Malyarenko's Mineralogical"}

            for ctx_angle in ("banter", "goal_checkin", "scenic_observation"):
                p = mgr._build_chitchat_prompt(
                    "elite_dangerous_64",
                    "Event=ApproachSettlement",
                    settings,
                    banter_angle=ctx_angle,
                    state_snapshot=st_snap,
                )
                self.assertIn("ACTIVE MISSIONS (2):", p, f"Expected missions on angle {ctx_angle}")

            for idle_angle in ("fact", "joke", "pop_culture", "game_news"):
                p = mgr._build_chitchat_prompt(
                    "elite_dangerous_64",
                    "Event=FSDJump",
                    settings,
                    banter_angle=idle_angle,
                    theme_seed="[LORE] Generation Ships" if idle_angle == "fact" else "space humor",
                    state_snapshot=st_snap,
                )
                self.assertNotIn("ACTIVE MISSIONS", p, f"Must omit missions on standalone angle {idle_angle}")

            # 4. _enrich_event_context unpacks MissionAccepted and MissionRedirected
            ctx_acc = mgr._enrich_event_context(
                "MissionAccepted",
                {
                    "event": "MissionAccepted",
                    "LocalisedName": "Eliminate Theodore Garza",
                    "Faction": "Ukraine Colonist Alliance",
                    "Target": "Theodore Garza",
                    "DestinationSettlement": "Malyarenko's Mineralogical",
                    "DestinationSystem": "Kojeara",
                    "Reward": 173677,
                },
                st_snap,
            )
            self.assertIn("Accepted mission 'Eliminate Theodore Garza'", ctx_acc)
            self.assertIn("Ukraine Colonist Alliance", ctx_acc)
            self.assertIn("Malyarenko's Mineralogical (Kojeara)", ctx_acc)
            self.assertIn("173,677 Cr", ctx_acc)

            ctx_red = mgr._enrich_event_context(
                "MissionRedirected",
                {
                    "event": "MissionRedirected",
                    "LocalisedName": "Eliminate Theodore Garza",
                    "NewDestinationStation": "TolaGarf's Junkyard",
                    "NewDestinationSystem": "Kojeara",
                    "OldDestinationStation": "Malyarenko's Mineralogical",
                },
                st_snap,
            )
            self.assertIn("redirected", ctx_red.lower())
            self.assertIn("TolaGarf's Junkyard (Kojeara)", ctx_red)
            self.assertIn("was Malyarenko's Mineralogical", ctx_red)

            # 5. on_telemetry_event fires Crew quips on MissionAccepted/MissionRedirected with anti-spam cooldowns
            mgr._last_chitchat_ts = 0.0
            with patch("core.game_triggers._is_game_process_actively_running", return_value=True), \
                 patch("core.game_triggers._dispatch_engine_proactive_prompt", return_value=True) as mock_disp, \
                 patch.object(mgr, "_resolve_extension_chatter_routing", return_value=None):
                ok_sup = mgr.on_telemetry_event(
                    "elite_dangerous_64",
                    "MissionAccepted",
                    {"event": "MissionAccepted", "LocalisedName": "Eliminate Theodore Garza"},
                    {"in_menu_or_loading": True},
                )
                self.assertFalse(ok_sup)
                self.assertNotIn("elite_dangerous_64", mgr._last_mission_accept_quip_ts)

                ok_acc1 = mgr.on_telemetry_event(
                    "elite_dangerous_64",
                    "MissionAccepted",
                    {"event": "MissionAccepted", "LocalisedName": "Eliminate Theodore Garza", "Faction": "Ukraine Colonist Alliance"},
                    st_snap,
                )
                self.assertTrue(ok_acc1)
                deadline = time.time() + 2.0
                while not mock_disp.called and time.time() < deadline:
                    time.sleep(0.02)
                self.assertTrue(mock_disp.called)
                self.assertIn("Accepted mission 'Eliminate Theodore Garza'", mock_disp.call_args[0][1])

                # Rapid second MissionAccepted inside 45s cooldown is suppressed
                mgr._last_chitchat_ts = 0.0
                ok_acc2 = mgr.on_telemetry_event(
                    "elite_dangerous_64",
                    "MissionAccepted",
                    {"event": "MissionAccepted", "LocalisedName": "Second Contract"},
                    st_snap,
                )
                self.assertFalse(ok_acc2)

                # MissionRedirected fires cleanly (and rapid second within 20s is suppressed)
                mock_disp.reset_mock()
                mgr._last_chitchat_ts = 0.0
                ok_red1 = mgr.on_telemetry_event(
                    "elite_dangerous_64",
                    "MissionRedirected",
                    {
                        "event": "MissionRedirected",
                        "LocalisedName": "Eliminate Theodore Garza",
                        "NewDestinationStation": "TolaGarf's Junkyard",
                        "NewDestinationSystem": "Kojeara",
                    },
                    st_snap,
                )
                self.assertTrue(ok_red1)
                deadline = time.time() + 2.0
                while not mock_disp.called and time.time() < deadline:
                    time.sleep(0.02)
                self.assertTrue(mock_disp.called)
                self.assertIn("TolaGarf's Junkyard (Kojeara)", mock_disp.call_args[0][1])

                mgr._last_chitchat_ts = 0.0
                ok_red2 = mgr.on_telemetry_event(
                    "elite_dangerous_64",
                    "MissionRedirected",
                    {"event": "MissionRedirected", "LocalisedName": "Second Redirect"},
                    st_snap,
                )
                self.assertFalse(ok_red2)

            tracker.close()

    def test_shiptargeted_persists_normalizes_resets_and_match_equals_bool_strict(self):
        from core.telemetry.declarative import DeclarativeFileTelemetryAdapter

        mod_path = Path(__file__).resolve().parents[2] / "assets" / "game_modules" / "elite_dangerous" / "module.json"
        mod_cfg = json.loads(mod_path.read_text(encoding="utf-8"))

        with tempfile.TemporaryDirectory() as tmpdir:
            adapter = DeclarativeFileTelemetryAdapter(
                game_id="elite_dangerous_64",
                profile={"telemetry": mod_cfg["telemetry"]},
                journal_dir=tmpdir,
            )

            # Stage 0: Vulture locked
            adapter._parse_event_line(json.dumps({
                "event": "ShipTargeted",
                "TargetLocked": True,
                "Ship": "vulture",
                "Ship_Localised": "Vulture",
                "ScanStage": 0,
            }))
            st = adapter.get_state()
            self.assertTrue(st["target_locked"])
            self.assertEqual(st["target_ship"], "Vulture")
            self.assertIsNone(st["target_pilot"])

            # Stage 3: Full scan data populates
            adapter._parse_event_line(json.dumps({
                "event": "ShipTargeted",
                "TargetLocked": True,
                "Ship": "vulture",
                "Ship_Localised": "Vulture",
                "ScanStage": 3,
                "PilotName": "$npc_name_decorate:#name=Spec Ops Wing Delta;",
                "PilotName_Localised": "Spec Ops Wing Delta",
                "PilotRank": "Elite",
                "ShieldHealth": 64.5,
                "HullHealth": 88.2,
                "Faction": "Aisling's Angels",
                "LegalStatus": "Lawless",
                "Bounty": 125000,
                "Subsystem": "$int_powerplant_size4_class5_name;",
                "Subsystem_Localised": "Power Plant",
                "SubsystemHealth": 73.0,
            }))
            st = adapter.get_state()
            self.assertEqual(st["target_pilot"], "Spec Ops Wing Delta")
            self.assertEqual(st["target_rank"], "Elite")
            self.assertAlmostEqual(st["target_shield_pct"], 64.5)
            self.assertAlmostEqual(st["target_hull_pct"], 88.2)
            self.assertEqual(st["target_faction"], "Aisling's Angels")
            self.assertEqual(st["target_legal_status"], "Lawless")
            self.assertEqual(st["target_bounty"], 125000)
            self.assertEqual(st["target_subsystem"], "Power Plant")
            self.assertAlmostEqual(st["target_subsystem_health"], 73.0)

            # New target Stage 0 without Ship_Localised normalizes name and clears old target stats
            adapter._parse_event_line(json.dumps({
                "event": "ShipTargetted",
                "TargetLocked": True,
                "Ship": "empire_courier",
                "ScanStage": 0,
            }))
            st = adapter.get_state()
            self.assertTrue(st["target_locked"])
            self.assertEqual(st["target_ship"], "Imperial Courier")
            self.assertIsNone(st["target_pilot"])
            self.assertIsNone(st["target_rank"])
            self.assertIsNone(st["target_shield_pct"])
            self.assertIsNone(st["target_hull_pct"])
            self.assertIsNone(st["target_faction"])
            self.assertIsNone(st["target_legal_status"])
            self.assertIsNone(st["target_bounty"])
            self.assertIsNone(st["target_subsystem"])
            self.assertIsNone(st["target_subsystem_health"])

            # Bool strictness: ScanStage=False must NOT trigger Stage 0 reset
            adapter._parse_event_line(json.dumps({
                "event": "ShipTargeted",
                "TargetLocked": True,
                "Ship": "empire_courier",
                "ScanStage": 1,
                "PilotName_Localised": "CMDR Test",
            }))
            adapter._parse_event_line(json.dumps({
                "event": "ShipTargeted",
                "TargetLocked": True,
                "Ship": "empire_courier",
                "ScanStage": False,
            }))
            self.assertEqual(adapter.get_state()["target_pilot"], "CMDR Test")

            # Bool strictness: TargetLocked=0 must NOT match TargetLocked=false unlock handler
            adapter._parse_event_line(json.dumps({
                "event": "ShipTargeted",
                "TargetLocked": 0,
            }))
            self.assertTrue(adapter.get_state()["target_locked"])
            self.assertEqual(adapter.get_state()["target_ship"], "Imperial Courier")

            # Explicit TargetLocked=false clears everything
            adapter._parse_event_line(json.dumps({
                "event": "ShipTargeted",
                "TargetLocked": False,
            }))
            st = adapter.get_state()
            self.assertFalse(st["target_locked"])
            self.assertIsNone(st["target_ship"])
            self.assertIsNone(st["target_pilot"])

            # Instance-change events clear target state
            for ev_name in ("SupercruiseEntry", "FSDJump", "Docked", "Died"):
                adapter._parse_event_line(json.dumps({
                    "event": "ShipTargeted",
                    "TargetLocked": True,
                    "Ship": "vulture",
                    "Ship_Localised": "Vulture",
                    "ScanStage": 0,
                }))
                self.assertTrue(adapter.get_state()["target_locked"])
                adapter._parse_event_line(json.dumps({"event": ev_name}))
                st = adapter.get_state()
                self.assertFalse(st["target_locked"], msg=f"{ev_name} did not clear target_locked")
                self.assertIsNone(st["target_ship"], msg=f"{ev_name} did not clear target_ship")

    def test_underattack_enrichment_grounds_in_locked_target_telemetry(self):
        from core.game_triggers import CompanionChitChatManager

        mgr = MagicMock()
        cc = CompanionChitChatManager(mgr, engine=None)
        cc.stop()

        ctx_locked = cc._enrich_event_context(
            "UnderAttack",
            {"Target": "You"},
            {
                "star_system": "Karid",
                "shields_up": True,
                "hull_health": 0.92,
                "target_locked": True,
                "target_ship": "Vulture",
                "target_pilot": "Spec Ops Wing Delta",
                "target_rank": "Elite",
                "target_shield_pct": 45.0,
                "target_hull_pct": 80.0,
                "target_legal_status": "Lawless",
                "target_subsystem": "Power Plant",
            },
        )
        self.assertIn("taking hostile fire", ctx_locked)
        self.assertIn("Own ship: shields online, hull 92%", ctx_locked)
        self.assertIn("Currently locked target (sensors): Vulture", ctx_locked)
        self.assertIn("STRICT COMBAT GROUNDING: Sensors confirm our locked target is a Vulture", ctx_locked)

        ctx_unlocked = cc._enrich_event_context(
            "UnderAttack",
            {"Target": "You"},
            {"star_system": "Karid", "shields_up": False, "hull_health": 0.55, "target_locked": False},
        )
        self.assertIn("Own ship: shields DOWN, hull 55%", ctx_unlocked)
        self.assertIn("No enemy ship model is confirmed on sensors", ctx_unlocked)
        self.assertIn("NEVER invent or guess a specific ship model", ctx_unlocked)

        ctx_fighter = cc._enrich_event_context(
            "UnderAttack",
            {"Target": "Fighter"},
            {"star_system": "Karid", "target_locked": False},
        )
        self.assertIn("Ship-Launched Fighter is taking hostile fire", ctx_fighter)

    def test_cz_generic_shiptargeted_dedup_allows_distinct_ships_while_named_pilot_dedups(self):
        from core.game_triggers import CompanionChitChatManager

        with tempfile.TemporaryDirectory() as tmpdir:
            prof_path = Path(tmpdir) / "games.json"
            prof_path.write_text(
                json.dumps({
                    "active_profile": "elite_dangerous_64",
                    "profiles": {
                        "elite_dangerous_64": {
                            "display_name": "Elite Dangerous",
                            "process_name": "EliteDangerous64.exe",
                            "chitchat_frequency": "chatty",
                            "chitchat_ship_scan": True,
                        }
                    },
                }),
                encoding="utf-8",
            )
            ge = GameEngine(profiles_path=str(prof_path))
            ge.manager.game_mode_enabled = True
            ge.manager.active_telemetry_adapter = None
            ge.engine = MagicMock(is_running=True)
            cc = CompanionChitChatManager(ge.manager, engine=ge.engine, scan_log_dir=tmpdir)
            cc.stop()
            try:
                with patch("core.game_triggers._is_game_process_actively_running", return_value=True), \
                     patch.object(cc, "_dispatch_or_defer_chat_prompt", return_value=True) as mock_disp:
                    # 1. Generic CZ role label with Vulture -> dispatched
                    self.assertTrue(cc.on_telemetry_event("elite_dangerous_64", "ShipTargeted", {
                        "TargetLocked": True,
                        "ScanStage": 3,
                        "PilotName_Localised": "Imperial Navy Vessel",
                        "Ship": "vulture",
                        "Ship_Localised": "Vulture",
                        "LegalStatus": "Lawless",
                    }, {}))
                    # 2. Same generic CZ label with Python -> ALSO dispatched (distinct ship)
                    cc._last_ship_scan_ts = 0.0
                    self.assertTrue(cc.on_telemetry_event("elite_dangerous_64", "ShipTargeted", {
                        "TargetLocked": True,
                        "ScanStage": 3,
                        "PilotName_Localised": "Imperial Navy Vessel",
                        "Ship": "python",
                        "Ship_Localised": "Python",
                        "LegalStatus": "Lawless",
                    }, {}))
                    # 3. Same generic CZ label with Vulture again -> suppressed
                    cc._last_ship_scan_ts = 0.0
                    self.assertFalse(cc.on_telemetry_event("elite_dangerous_64", "ShipTargeted", {
                        "TargetLocked": True,
                        "ScanStage": 3,
                        "PilotName_Localised": "Imperial Navy Vessel",
                        "Ship": "vulture",
                        "Ship_Localised": "Vulture",
                        "LegalStatus": "Lawless",
                    }, {}))
                    # 4. Named pilot "Bob Jones" -> dispatched once, suppressed on repeat even with different ship
                    cc._last_ship_scan_ts = 0.0
                    self.assertTrue(cc.on_telemetry_event("elite_dangerous_64", "ShipTargeted", {
                        "TargetLocked": True,
                        "ScanStage": 3,
                        "PilotName_Localised": "Bob Jones",
                        "Ship": "cobra_mkiii",
                        "Ship_Localised": "Cobra MkIII",
                        "LegalStatus": "Wanted",
                    }, {}))
                    cc._last_ship_scan_ts = 0.0
                    self.assertFalse(cc.on_telemetry_event("elite_dangerous_64", "ShipTargeted", {
                        "TargetLocked": True,
                        "ScanStage": 3,
                        "PilotName_Localised": "Bob Jones",
                        "Ship": "python",
                        "Ship_Localised": "Python",
                        "LegalStatus": "Wanted",
                    }, {}))
                    self.assertEqual(mock_disp.call_count, 3)
            finally:
                ge.stop()

    def test_own_ship_target_recognition_in_nomad_and_srv_telemetry_mapping(self):
        from core.game_triggers import CompanionChitChatManager
        from core.telemetry.declarative import DeclarativeFileTelemetryAdapter

        mod_path = Path(__file__).resolve().parents[2] / "assets" / "game_modules" / "elite_dangerous" / "module.json"
        mod_cfg = json.loads(mod_path.read_text(encoding="utf-8"))

        with tempfile.TemporaryDirectory() as tmpdir:
            adapter = DeclarativeFileTelemetryAdapter(
                game_id="elite_dangerous_64",
                profile={"telemetry": mod_cfg["telemetry"]},
                journal_dir=tmpdir,
            )
            adapter._parse_event_line(json.dumps({
                "event": "LoadGame",
                "Commander": "Retholtz",
                "Ship": "Lander01",
                "Ship_Localised": "Nomad",
            }))
            st = adapter.get_state()
            self.assertEqual(st["ship_display_name"], "Nomad")
            self.assertEqual(st["commander_name"], "Retholtz")

            adapter._parse_event_line(json.dumps({
                "event": "LaunchSRV",
                "SRVType": "lander01",
                "SRVType_Localised": "Nomad",
            }))
            self.assertEqual(adapter.get_state()["srv_type"], "Nomad")

            adapter._parse_event_line(json.dumps({
                "event": "DockSRV",
                "SRVType": "lander01",
                "SRVType_Localised": "Nomad",
            }))
            self.assertIsNone(adapter.get_state().get("srv_type"))

            prof_path = Path(tmpdir) / "games.json"
            prof_path.write_text(
                json.dumps({
                    "active_profile": "elite_dangerous_64",
                    "profiles": {
                        "elite_dangerous_64": {
                            "display_name": "Elite Dangerous",
                            "process_name": "EliteDangerous64.exe",
                            "chitchat_frequency": "chatty",
                            "chitchat_ship_scan": True,
                        }
                    },
                }),
                encoding="utf-8",
            )
            ge = GameEngine(profiles_path=str(prof_path))
            ge.manager.game_mode_enabled = True
            ge.manager.active_telemetry_adapter = adapter
            ge.engine = MagicMock(is_running=True)
            cc = CompanionChitChatManager(ge.manager, engine=ge.engine, scan_log_dir=tmpdir)
            cc.stop()
            try:
                own_ship_ev = {
                    "event": "ShipTargeted",
                    "TargetLocked": True,
                    "Ship": "explorer_nx",
                    "Ship_Localised": "Caspian Explorer",
                    "ScanStage": 3,
                    "PilotName": "$RolePanel2_crew; $cmdr_decorate:#name=Retholtz;",
                    "PilotName_Localised": "Crew CMDR Retholtz",
                    "PilotRank": "Elite",
                    "ShieldHealth": 100.0,
                    "HullHealth": 100.0,
                    "Power": "Aisling Duval",
                    "LegalStatus": "Clean",
                }
                with patch("core.game_triggers._is_game_process_actively_running", return_value=True), \
                     patch.object(cc, "_dispatch_or_defer_chat_prompt", return_value=True) as mock_disp:
                    # 1. Own parked ship while in Nomad -> OWN MOTHERSHIP playful check-in
                    self.assertTrue(cc.on_telemetry_event(
                        "elite_dangerous_64",
                        "ShipTargeted",
                        own_ship_ev,
                        {"in_srv": True, "ship_type": "Lander01"},
                    ))
                    prompt = mock_disp.call_args[0][1]
                    self.assertIn("OWN MOTHERSHIP", prompt)
                    self.assertIn("the Nomad", prompt)
                    self.assertNotIn("Pilot=Human player", prompt)
                    self.assertNotIn("Power=Aisling Duval", prompt)
                    self.assertNotIn("Rank=Elite", prompt)

                    # 2. Repeat lock on own ship in same session -> deduplicated
                    cc._last_ship_scan_ts = 0.0
                    self.assertFalse(cc.on_telemetry_event(
                        "elite_dangerous_64",
                        "ShipTargeted",
                        own_ship_ev,
                        {"in_srv": True, "ship_type": "Lander01"},
                    ))

                    # 3. Another player's crewed ship -> normal Human player contact
                    cc._last_ship_scan_ts = 0.0
                    other_ev = dict(
                        own_ship_ev,
                        PilotName="$RolePanel2_crew; $cmdr_decorate:#name=OtherGuy;",
                        PilotName_Localised="Crew CMDR OtherGuy",
                    )
                    self.assertTrue(cc.on_telemetry_event(
                        "elite_dangerous_64",
                        "ShipTargeted",
                        other_ev,
                        {"in_srv": True, "ship_type": "Lander01"},
                    ))
                    other_prompt = mock_disp.call_args[0][1]
                    self.assertNotIn("OWN MOTHERSHIP", other_prompt)
                    self.assertIn("Pilot=Human player Crew CMDR OtherGuy", other_prompt)
            finally:
                ge.stop()

    def test_own_slf_pilot_target_recognition_uses_memory_name_and_excludes_fer_de_lance(self):
        from core.game_triggers import CompanionChitChatManager, _is_slf_ship

        self.assertTrue(_is_slf_ship("empire_fighter", "Gu-97"))
        self.assertTrue(_is_slf_ship("gdn_hybrid_fighter_v3", "Lance"))
        self.assertFalse(_is_slf_ship("ferdelance", "Fer-de-Lance"))

        with tempfile.TemporaryDirectory() as tmpdir:
            prof_path = Path(tmpdir) / "games.json"
            prof_path.write_text(
                json.dumps({
                    "active_profile": "elite_dangerous_64",
                    "profiles": {
                        "elite_dangerous_64": {
                            "display_name": "Elite Dangerous",
                            "process_name": "EliteDangerous64.exe",
                            "chitchat_frequency": "chatty",
                            "chitchat_ship_scan": True,
                            "game_memories": [
                                {
                                    "category": "npc",
                                    "fact": "User has a crew member and fighter pilot named Stark.",
                                }
                            ],
                        }
                    },
                }),
                encoding="utf-8",
            )
            ge = GameEngine(profiles_path=str(prof_path))
            ge.manager.game_mode_enabled = True
            ge.manager.active_telemetry_adapter = None
            ge.engine = MagicMock(is_running=True)
            cc = CompanionChitChatManager(ge.manager, engine=ge.engine, scan_log_dir=tmpdir)
            cc.stop()
            try:
                slf_ev = {
                    "event": "ShipTargeted",
                    "TargetLocked": True,
                    "Ship": "empire_fighter",
                    "Ship_Localised": "Gu-97",
                    "ScanStage": 3,
                    "PilotName": "$RolePanel2_crew; $cmdr_decorate:#name=Retholtz;",
                    "PilotName_Localised": "Crew CMDR Retholtz",
                    "PilotRank": "Elite",
                    "SquadronID": "TTSV",
                    "ShieldHealth": 100.0,
                    "HullHealth": 100.0,
                    "LegalStatus": "Clean",
                    "Power": "Aisling Duval",
                }
                with patch("core.game_triggers._is_game_process_actively_running", return_value=True), \
                     patch.object(cc, "_dispatch_or_defer_chat_prompt", return_value=True) as mock_disp:
                    # 1. Own SLF (Gu-97) even when slf_deployed is unset -> OWN SLF PILOT using memory name Stark
                    self.assertTrue(cc.on_telemetry_event(
                        "elite_dangerous_64",
                        "ShipTargeted",
                        slf_ev,
                        {"commander_name": "Retholtz"},
                    ))
                    slf_prompt = mock_disp.call_args[0][1]
                    self.assertIn("OWN SLF PILOT", slf_prompt)
                    self.assertIn("OWN deployed hired NPC fighter pilot (Stark)", slf_prompt)
                    self.assertIn("Pilot=Stark", slf_prompt)
                    self.assertIn("Ship=Gu-97", slf_prompt)
                    self.assertNotIn("OWN MOTHERSHIP", slf_prompt)
                    self.assertNotIn("Pilot=Human player", slf_prompt)
                    self.assertNotIn("Power=Aisling Duval", slf_prompt)
                    self.assertNotIn("Rank=Elite", slf_prompt)

                    # 2. Repeat lock on own SLF in same session -> deduplicated
                    cc._last_ship_scan_ts = 0.0
                    self.assertFalse(cc.on_telemetry_event(
                        "elite_dangerous_64",
                        "ShipTargeted",
                        slf_ev,
                        {"commander_name": "Retholtz"},
                    ))

                    # 3. Own Fer-de-Lance is classified as OWN MOTHERSHIP, NOT as an SLF
                    cc._last_ship_scan_ts = 0.0
                    fdl_ev = dict(slf_ev, Ship="ferdelance", Ship_Localised="Fer-de-Lance")
                    self.assertTrue(cc.on_telemetry_event(
                        "elite_dangerous_64",
                        "ShipTargeted",
                        fdl_ev,
                        {"commander_name": "Retholtz", "in_srv": True, "ship_type": "Lander01"},
                    ))
                    fdl_prompt = mock_disp.call_args[0][1]
                    self.assertIn("OWN MOTHERSHIP", fdl_prompt)
                    self.assertNotIn("OWN SLF PILOT", fdl_prompt)
            finally:
                ge.stop()


if __name__ == "__main__":
    unittest.main()
