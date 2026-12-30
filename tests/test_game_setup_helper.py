import json
import os
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from core.game_modules import validate_game_module
from core.game_setup_helper import (
    build_default_setup_helper,
    build_game_setup_state,
    evaluate_keybind_checks,
    sanitize_setup_helper,
)
from core.sync_service import extract_portable_config, merge_portable_config


def _write_binds_xml(directory: str, ui_bindings: dict) -> str:
    """Writes a minimal Elite Dangerous style XML .binds file for testing."""
    lines = ['<?xml version="1.0" encoding="UTF-8" ?>', '<Root PresetName="Custom">']
    for action_id, slots in ui_bindings.items():
        lines.append(f'  <{action_id}>')
        prim = slots.get("primary")
        sec = slots.get("secondary")
        if prim:
            lines.append(f'    <Primary Device="{prim[0]}" Key="{prim[1]}" />')
        else:
            lines.append('    <Primary Device="{NoDevice}" Key="" />')
        if sec:
            lines.append(f'    <Secondary Device="{sec[0]}" Key="{sec[1]}" />')
        else:
            lines.append('    <Secondary Device="{NoDevice}" Key="" />')
        lines.append(f'  </{action_id}>')
    lines.append('</Root>')
    path = os.path.join(directory, "Custom.4.0.binds")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines))
    return path


class TestGameSetupHelperSanitizer(unittest.TestCase):
    def test_sanitize_drops_unknown_widgets_and_sync_types(self):
        raw = {
            "title": "Test Helper",
            "auto_open_on_first_install": True,
            "steps": [
                {
                    "id": "s1",
                    "title": "Step 1",
                    "widgets": [
                        {"type": "evil_script_exec", "code": "os.system('calc')"},
                        {
                            "type": "sync_checklist",
                            "tasks": [
                                {"id": "ok1", "type": "sync_keybinds", "label": "Sync Binds"},
                                {"id": "bad1", "type": "run_shell", "label": "Bad"},
                                {"id": "bad2", "type": "extension_action", "action": ""},
                                {"id": "ok2", "type": "detect_carrier", "roster_kind": "fleet_carrier"},
                                {"id": "bad3", "type": "detect_carrier", "roster_kind": "invalid_kind"},
                            ],
                        },
                    ],
                }
            ],
        }
        cleaned = sanitize_setup_helper(raw)
        self.assertIsNotNone(cleaned)
        widgets = cleaned["steps"][0]["widgets"]
        self.assertEqual(len(widgets), 1)
        self.assertEqual(widgets[0]["type"], "sync_checklist")
        task_ids = [t["id"] for t in widgets[0]["tasks"]]
        self.assertEqual(task_ids, ["ok1", "ok2"])

    def test_build_default_setup_helper_for_generic_game(self):
        mod = {
            "module_id": "test_sim",
            "display_name": "Test Sim",
            "special_instructions": "Set fullscreen borderless.",
            "binds_scanner": {"format": "ini", "dir": "C:/nope"},
            "default_pois": [{"id": "hub", "name": "Hub", "system": "Home"}],
        }
        spec = build_default_setup_helper(mod, {"display_name": "Test Sim"})
        self.assertFalse(spec["auto_open_on_first_install"])
        self.assertEqual(len(spec["steps"]), 3)
        self.assertTrue(any(w["type"] == "info_note" for w in spec["steps"][0]["widgets"]))
        self.assertTrue(any(w["type"] == "sync_checklist" for w in spec["steps"][1]["widgets"]))

    def test_ed_module_json_validates_with_3_step_setup_helper(self):
        ed_path = os.path.join(
            os.path.dirname(os.path.dirname(__file__)),
            "assets",
            "game_modules",
            "elite_dangerous",
            "module.json",
        )
        with open(ed_path, "r", encoding="utf-8") as fh:
            raw = json.load(fh)
        ok, sanitized, err = validate_game_module(raw)
        self.assertTrue(ok, f"module.json validation failed: {err}")
        self.assertIn("setup_helper", sanitized)
        self.assertEqual(len(sanitized["setup_helper"]["steps"]), 3)
        self.assertTrue(sanitized["setup_helper"]["auto_open_on_first_install"])

        step3_widgets = {w["type"]: w for w in sanitized["setup_helper"]["steps"][2]["widgets"]}
        prof_hints = step3_widgets["profile_prefs"].get("field_hints", {})
        for key in ("navigation_mode", "guidance_level", "confirmation_level", "response_length"):
            self.assertIn(key, prof_hints)
        self.assertIn("Search Bar", prof_hints["navigation_mode"].get("recommended", ""))
        self.assertIn("Walkthrough", prof_hints["guidance_level"].get("recommended", ""))

        fake_mgr = MagicMock()
        fake_mgr.data = {"profiles": {"elite_dangerous": {"display_name": "Elite Dangerous"}}}
        state = build_game_setup_state("elite_dangerous", fake_mgr, sanitized, {})
        self.assertEqual(state["default_navigation_mode"], "search_bar")
        step1_types = [w["type"] for w in sanitized["setup_helper"]["steps"][0]["widgets"]]
        self.assertIn("executable_check", step1_types)

        cc_hints = step3_widgets["chitchat"].get("field_hints", {})
        for key in ("web_discovery", "translate_english", "radio_bandpass"):
            self.assertIn(key, cc_hints)

    def test_sanitize_field_hints_preserves_valid_and_drops_malformed(self):
        raw = {
            "steps": [
                {
                    "id": "s1",
                    "title": "Step",
                    "widgets": [
                        {
                            "type": "profile_prefs",
                            "field_hints": {
                                "guidance_level": {"text": "Help level", "recommended": "Walkthrough"},
                                "response_length": "Simple explanation",
                                "empty_bad": {"text": "", "recommended": ""},
                                "non_str_bad": 12345,
                            },
                        }
                    ],
                }
            ]
        }
        cleaned = sanitize_setup_helper(raw)
        hints = cleaned["steps"][0]["widgets"][0]["field_hints"]
        self.assertEqual(hints["guidance_level"], {"text": "Help level", "recommended": "Walkthrough"})
        self.assertEqual(hints["response_length"], {"text": "Simple explanation"})
        self.assertNotIn("empty_bad", hints)
        self.assertNotIn("non_str_bad", hints)


class TestKeybindChecks(unittest.TestCase):
    def _ed_check_widget(self):
        return [
            {
                "type": "keybind_check",
                "id": "ed_galaxy_map_ui_nav",
                "rules": [
                    {"action_id": "UI_Up", "label": "UI Panel Up", "expected_keys": ["up"], "conflict_keys": ["w"]},
                    {"action_id": "UI_Down", "label": "UI Panel Down", "expected_keys": ["down"], "conflict_keys": ["s"]},
                    {"action_id": "UI_Left", "label": "UI Panel Left", "expected_keys": ["left"], "conflict_keys": ["a"]},
                    {"action_id": "UI_Right", "label": "UI Panel Right", "expected_keys": ["right"], "conflict_keys": ["d"]},
                ],
            }
        ]

    def test_default_wasd_reports_conflict(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            _write_binds_xml(tmpdir, {
                "UI_Up": {"primary": ("Keyboard", "Key_W")},
                "UI_Down": {"primary": ("Keyboard", "Key_S")},
                "UI_Left": {"primary": ("Keyboard", "Key_A")},
                "UI_Right": {"primary": ("Keyboard", "Key_D")},
            })
            mod = {"binds_scanner": {"format": "xml_primary_secondary", "dir": tmpdir, "file_glob": "*.binds"}}
            res = evaluate_keybind_checks({}, mod, self._ed_check_widget())
            check = res["ed_galaxy_map_ui_nav"]
            self.assertEqual(check["overall_status"], "conflict")
            self.assertTrue(all(r["status"] == "conflict" for r in check["rules"]))

    def test_arrow_keys_report_ok(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            _write_binds_xml(tmpdir, {
                "UI_Up": {"primary": ("Keyboard", "Key_UpArrow")},
                "UI_Down": {"primary": ("Keyboard", "Key_DownArrow")},
                "UI_Left": {"primary": ("Keyboard", "Key_LeftArrow")},
                "UI_Right": {"primary": ("Keyboard", "Key_RightArrow")},
            })
            mod = {"binds_scanner": {"format": "xml_primary_secondary", "dir": tmpdir, "file_glob": "*.binds"}}
            res = evaluate_keybind_checks({}, mod, self._ed_check_widget())
            check = res["ed_galaxy_map_ui_nav"]
            self.assertEqual(check["overall_status"], "ok")
            self.assertTrue(all(r["status"] == "ok" for r in check["rules"]))

    def test_mixed_gamepad_primary_and_arrow_secondary_reports_ok(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            _write_binds_xml(tmpdir, {
                "UI_Up": {"primary": ("GamePad", "GamePad_DPadUp"), "secondary": ("Keyboard", "Key_UpArrow")},
                "UI_Down": {"primary": ("GamePad", "GamePad_DPadDown"), "secondary": ("Keyboard", "Key_DownArrow")},
                "UI_Left": {"primary": ("GamePad", "GamePad_DPadLeft"), "secondary": ("Keyboard", "Key_LeftArrow")},
                "UI_Right": {"primary": ("GamePad", "GamePad_DPadRight"), "secondary": ("Keyboard", "Key_RightArrow")},
            })
            mod = {
                "binds_scanner": {
                    "format": "xml_primary_secondary",
                    "dir": tmpdir,
                    "file_glob": "*.binds",
                    "device_priority": ["GamePad", "Keyboard"],
                }
            }
            res = evaluate_keybind_checks({}, mod, self._ed_check_widget())
            check = res["ed_galaxy_map_ui_nav"]
            self.assertEqual(check["overall_status"], "ok")

    def test_missing_binds_dir_reports_no_binds_file(self):
        mod = {"binds_scanner": {"format": "xml_primary_secondary", "dir": "C:/does_not_exist_soleneth_test", "file_glob": "*.binds"}}
        res = evaluate_keybind_checks({}, mod, self._ed_check_widget())
        self.assertEqual(res["ed_galaxy_map_ui_nav"]["overall_status"], "no_binds_file")


class TestGameSetupSyncAndBridge(unittest.TestCase):
    def test_game_setup_completed_is_machine_local(self):
        local_cfg = {
            "agent_name": "Soleneth",
            "game_setup_completed": {"elite_dangerous": True},
        }
        portable = extract_portable_config(local_cfg)
        self.assertNotIn("game_setup_completed", portable)

        merged = merge_portable_config(
            {"agent_name": "Soleneth", "game_setup_completed": {"elite_dangerous": False}},
            {"agent_name": "Soleneth", "game_setup_completed": {"elite_dangerous": True}},
        )
        self.assertFalse(merged["game_setup_completed"]["elite_dangerous"])

    def test_bridge_game_setup_completed_flips_auto_open(self):
        from core.gui_bridge import GuiBridge

        with tempfile.TemporaryDirectory() as tmpdir:
            cfg_path = os.path.join(tmpdir, "config.json")
            fake_engine = MagicMock()
            fake_engine.is_running = False
            fake_engine.game_mgr = MagicMock()
            fake_engine.game_mgr.data = {
                "active_profile": "elite_dangerous",
                "profiles": {
                    "elite_dangerous": {
                        "display_name": "Elite Dangerous",
                        "keybinds": {},
                        "pois": {},
                    }
                },
            }
            fake_engine.program_mgr = MagicMock()
            fake_engine.audio = None
            bridge = GuiBridge(config_path=cfg_path, engine=fake_engine)

            with patch.object(bridge, "_get_active_extension_for_game", return_value=None):
                before = bridge.get_game_setup_helper("elite_dangerous")
                self.assertTrue(before["success"])
                self.assertTrue(before["has_custom_helper"])
                self.assertTrue(before["auto_open_eligible"])

                saved = bridge.set_game_setup_completed("elite_dangerous", True)
                self.assertTrue(saved["success"])
                self.assertTrue(saved["completed"])

                after = bridge.get_game_setup_helper("elite_dangerous")
                self.assertTrue(after["setup_completed"])
                self.assertFalse(after["auto_open_eligible"])

    def test_set_guidance_level_clears_economy_cache(self):
        from core.gui_bridge import GuiBridge

        with tempfile.TemporaryDirectory() as tmpdir:
            cfg_path = os.path.join(tmpdir, "config.json")
            fake_engine = MagicMock()
            fake_engine.is_running = False
            fake_engine._reset_context_flag = False
            fake_engine._frozen_economy_sys_inst = "STALE_PROMPT"
            fake_engine.game_mgr = MagicMock()
            fake_engine.game_mgr.set_guidance_level.return_value = {
                "success": True,
                "game_id": "elite_dangerous",
                "guidance_level": "walkthrough",
            }
            fake_engine.program_mgr = MagicMock()
            fake_engine.audio = None
            bridge = GuiBridge(config_path=cfg_path, engine=fake_engine)

            res = bridge.set_guidance_level("elite_dangerous", "walkthrough")
            self.assertTrue(res["success"])
            self.assertTrue(fake_engine._reset_context_flag)
            self.assertEqual(fake_engine._frozen_economy_sys_inst, "")


class TestExecutableCheckAndAutoDetect(unittest.TestCase):
    def test_resolve_runtime_prefers_odyssey_over_horizons(self):
        from core.game_setup_helper import resolve_runtime_from_launcher_dir

        with tempfile.TemporaryDirectory() as tmp:
            launcher = os.path.join(tmp, "EDLaunch", "EDLaunch.exe")
            legacy = os.path.join(tmp, "EDLaunch", "Products", "elite-dangerous-64", "EliteDangerous64.exe")
            odyssey = os.path.join(tmp, "EDLaunch", "Products", "elite-dangerous-odyssey-64", "EliteDangerous64.exe")
            for p in (launcher, legacy, odyssey):
                os.makedirs(os.path.dirname(p), exist_ok=True)
                with open(p, "wb") as fh:
                    fh.write(b"MZ")

            resolved = resolve_runtime_from_launcher_dir(launcher)
            self.assertEqual(os.path.normpath(resolved), os.path.normpath(odyssey))

    def test_evaluate_executable_check_states(self):
        from core.game_setup_helper import evaluate_executable_check

        mod = {"executables": ["EliteDangerous64.exe", "EDLaunch.exe"]}
        self.assertEqual(evaluate_executable_check({"process_name": "EDLaunch.exe"}, mod)["status"], "launcher_conflict")
        self.assertEqual(evaluate_executable_check({"process_name": "EliteDangerous64.exe"}, mod)["status"], "ok")
        self.assertEqual(evaluate_executable_check({"process_name": ""}, mod)["status"], "missing")

    def test_bridge_auto_detect_updates_launcher_profile(self):
        from core.gui_bridge import GuiBridge

        with tempfile.TemporaryDirectory() as tmp:
            launcher = os.path.join(tmp, "EDLaunch", "EDLaunch.exe")
            odyssey = os.path.join(tmp, "EDLaunch", "Products", "elite-dangerous-odyssey-64", "EliteDangerous64.exe")
            for p in (launcher, odyssey):
                os.makedirs(os.path.dirname(p), exist_ok=True)
                with open(p, "wb") as fh:
                    fh.write(b"MZ")

            prof = {
                "display_name": "Elite Dangerous",
                "process_name": "EDLaunch.exe",
                "executable_path": launcher,
            }
            fake_engine = MagicMock()
            fake_engine.game_mgr = MagicMock()
            fake_engine.game_mgr.data = {"active_profile": "elite_dangerous", "profiles": {"elite_dangerous": prof}}
            fake_engine.game_mgr.get_profile.return_value = prof
            bridge = GuiBridge(config_path=os.path.join(tmp, "cfg.json"), engine=fake_engine)

            with patch("psutil.process_iter", return_value=[]):
                res = bridge.auto_detect_game_executable("elite_dangerous")
            self.assertTrue(res["success"])
            self.assertEqual(res["process_name"], "EliteDangerous64.exe")
            self.assertEqual(prof["process_name"], "EliteDangerous64.exe")
            self.assertEqual(res["executable_check"]["status"], "ok")


if __name__ == "__main__":
    unittest.main()
