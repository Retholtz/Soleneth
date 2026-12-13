"""Tests for Elite Dangerous curated fast-path keybind catalog and safety guards."""

import difflib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch


MODULE_PATH = (
    Path(__file__).resolve().parents[2]
    / "assets"
    / "game_modules"
    / "elite_dangerous"
    / "module.json"
)

NEW_CURATED_CATEGORIES = {
    "ToggleReverseThrottleInput",
    "SetSpeedMinus25",
    "SetSpeedMinus50",
    "SetSpeedMinus75",
    "SetSpeedMinus100",
    "DisableRotationCorrectToggle",
    "RadarIncreaseRange",
    "RadarDecreaseRange",
    "HMDReset",
    "WeaponColourToggle",
    "EngineColourToggle",
    "HeadLookToggle",
    "HeadLookReset",
    "CyclePreviousHostileTarget",
    "CyclePreviousSubsystem",
    "TargetWingman0",
    "TargetWingman1",
    "TargetWingman2",
    "SelectTargetsTarget",
    "WingNavLock",
    "OpenOrders",
    "QuickCommsPanel",
    "OpenCodexGoToDiscovery",
    "GalaxyMapHome",
    "FriendsMenu",
    "Pause",
    "GalnetAudio_Play_Pause",
    "GalnetAudio_SkipForward",
    "GalnetAudio_SkipBackward",
    "GalnetAudio_ClearQueue",
    "ExplorationFSSDiscoveryScan",
    "ExplorationFSSQuit",
    "ExplorationFSSTarget",
    "ExplorationFSSZoomIn",
    "ExplorationFSSZoomOut",
    "ExplorationSAAChangeScannedAreaViewToggle",
    "ExplorationSAAExitThirdPerson",
    "ExplorationSAANextGenus",
    "ExplorationSAAPreviousGenus",
    "ToggleDriveAssist",
    "AutoBreakBuggyButton",
    "HeadlightsBuggyButton",
    "ToggleBuggyTurretButton",
    "BuggyToggleReverseThrottleInput",
    "BuggyCycleFireGroupNext",
    "BuggyCycleFireGroupPrevious",
    "ToggleCargoScoop_Buggy",
    "IncreaseEnginesPower_Buggy",
    "IncreaseWeaponsPower_Buggy",
    "IncreaseSystemsPower_Buggy",
    "ResetPowerDistribution_Buggy",
    "HumanoidToggleFlashlightButton",
    "HumanoidToggleNightVisionButton",
    "HumanoidToggleShieldsButton",
    "HumanoidHealthPack",
    "HumanoidBattery",
    "HumanoidReloadButton",
    "HumanoidHideWeaponButton",
    "HumanoidSwitchToRechargeTool",
    "HumanoidSwitchToCompAnalyser",
    "HumanoidSwitchToSuitTool",
    "HumanoidToggleToolModeButton",
    "HumanoidToggleMissionHelpPanelButton",
    "HumanoidOpenAccessPanelButton",
    "HumanoidItemWheelButton",
    "HumanoidEmoteWheelButton",
    "HumanoidPing",
    "PhotoCameraToggle",
    "ToggleFreeCam",
    "FreeCamToggleHUD",
    "QuitCamera",
    "VanityCameraScrollLeft",
    "VanityCameraScrollRight",
    "ToggleRotationLock",
}

DESTRUCTIVE_TAGS = (
    "EjectAllCargo",
    "EjectAllCargo_Buggy",
    "SelfDestruct",
    "HumanoidThrowGrenadeButton",
    "HumanoidClearAuthorityLevel",
)


class TestEliteBindsCuration(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with MODULE_PATH.open("r", encoding="utf-8") as f:
            cls.module_data = json.load(f)
        cls.binds_scanner = cls.module_data["binds_scanner"]
        cls.actions = cls.binds_scanner["actions"]
        cls.sequences = cls.module_data.get("sequences", {})

    def test_valid_json_and_expected_curated_count(self):
        self.assertGreaterEqual(len(self.actions), 130)
        self.assertTrue(NEW_CURATED_CATEGORIES.issubset(set(self.actions.keys())))

    def test_zero_exact_duplicate_phrases_or_aliases_across_actions(self):
        phrase_owners = {}
        for aid, spec in self.actions.items():
            phrases = [spec["phrase"]]
            phrases.extend(spec.get("aliases") or [])
            for var in spec.get("variants") or []:
                phrases.append(var["phrase"])
                phrases.extend(var.get("aliases") or [])
            for raw_p in phrases:
                clean = str(raw_p).lower().strip()
                self.assertTrue(clean, f"Empty phrase/alias in {aid}")
                phrase_owners.setdefault(clean, set()).add(aid)

        duplicates = {p: sorted(owners) for p, owners in phrase_owners.items() if len(owners) > 1}
        self.assertEqual(duplicates, {}, f"Duplicate phrases/aliases found across actions: {duplicates}")

    def test_destructive_binds_excluded_from_curation_and_auto_import(self):
        from core.binds_scanners.declarative import scan_declarative_bindings

        for tag in DESTRUCTIVE_TAGS:
            self.assertNotIn(tag, self.actions)

        nodes = [
            f'<{tag}><Primary Device="Keyboard" Key="Key_F1" /><Secondary Device="{{NoDevice}}" Key="" /></{tag}>'
            for tag in DESTRUCTIVE_TAGS
        ]
        nodes.append(
            '<HumanoidHealthPack><Primary Device="Keyboard" Key="Key_H" /><Secondary Device="{NoDevice}" Key="" /></HumanoidHealthPack>'
        )
        xml_body = '<?xml version="1.0" encoding="UTF-8"?><Root PresetName="Custom">' + "".join(nodes) + "</Root>"

        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "Custom.4.2.binds").write_text(xml_body, encoding="utf-8")
            spec = dict(self.binds_scanner)
            spec["dir"] = tmp
            binds = scan_declarative_bindings({}, spec)

        imported_ids = {v.get("action_id") for v in binds.values()}
        for tag in DESTRUCTIVE_TAGS:
            self.assertNotIn(tag, imported_ids)
        self.assertIn("use medkit", binds)
        self.assertEqual(binds["use medkit"]["key"], "h")

    def test_new_curated_categories_have_no_fuzzy_collisions(self):
        entries = []
        for aid, spec in self.actions.items():
            is_new = aid in NEW_CURATED_CATEGORIES
            entries.append((aid, is_new, spec["phrase"].lower().strip()))
            for al in spec.get("aliases") or []:
                entries.append((aid, is_new, str(al).lower().strip()))
            for var in spec.get("variants") or []:
                entries.append((aid, is_new, var["phrase"].lower().strip()))
                for al in var.get("aliases") or []:
                    entries.append((aid, is_new, str(al).lower().strip()))
        for sname, sspec in self.sequences.items():
            entries.append((f"SEQ:{sname}", False, sname.lower().strip()))
            for al in sspec.get("aliases") or []:
                entries.append((f"SEQ:{sname}", False, str(al).lower().strip()))

        collisions = []
        for i in range(len(entries)):
            o1, n1, p1 = entries[i]
            w1 = p1.split()
            if len(w1) > 6 or len(p1) < 4 or len(p1) > 48:
                continue
            for j in range(i + 1, len(entries)):
                o2, n2, p2 = entries[j]
                if o1 == o2 or (not n1 and not n2):
                    continue
                w2 = p2.split()
                if len(w2) > 6 or len(p2) < 4 or len(p2) > 48:
                    continue
                if abs(len(p1) - len(p2)) > max(6, len(p1) // 2) and abs(len(p2) - len(p1)) > max(6, len(p2) // 2):
                    continue
                if abs(len(w1) - len(w2)) > 1:
                    continue
                ratio = difflib.SequenceMatcher(None, p1, p2).ratio()
                if ratio >= 0.80:
                    collisions.append((ratio, o1, p1, o2, p2))

        self.assertEqual(collisions, [], f"Fuzzy collisions (>=0.80) detected for new actions: {collisions}")

    def test_scanner_and_macro_runner_preconditions_end_to_end(self):
        from core.binds_scanners.declarative import scan_declarative_bindings
        from core.game_macro_runner import MacroRunner

        sample_binds = [
            ("ToggleReverseThrottleInput", "Key_R"),
            ("TargetWingman0", "Key_7"),
            ("ExplorationFSSDiscoveryScan", "Key_J"),
            ("AutoBreakBuggyButton", "Key_X"),
            ("HumanoidHealthPack", "Key_H"),
            ("PhotoCameraToggle", "Key_F10"),
        ]
        nodes = [
            f'<{tag}><Primary Device="Keyboard" Key="{key}" /><Secondary Device="{{NoDevice}}" Key="" /></{tag}>'
            for tag, key in sample_binds
        ]
        xml_body = '<?xml version="1.0" encoding="UTF-8"?><Root PresetName="Custom">' + "".join(nodes) + "</Root>"

        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "Custom.4.2.binds").write_text(xml_body, encoding="utf-8")
            spec = dict(self.binds_scanner)
            spec["dir"] = tmp
            binds = scan_declarative_bindings({}, spec)

        self.assertIn("reverse throttle", binds)
        self.assertIn("wingman alpha", binds)
        self.assertIn("fss discovery scan", binds)
        self.assertIn("engage srv handbrake", binds)
        self.assertIn("use medkit", binds)
        self.assertIn("camera suite", binds)

        profile = {
            "display_name": "Elite Dangerous",
            "module_id": "elite_dangerous",
            "keybinds": binds,
        }
        runner = MacroRunner()

        adapter = MagicMock()
        adapter.get_live_state.return_value = {}
        adapter.get_state_flags.return_value = {"on_foot": False, "in_srv": True, "srv_handbrake": True}

        with patch("core.game_macro_runner.os_controls.send_directinput_key", return_value=True) as mock_send:
            res_medkit_skip = runner.execute_action("use medkit", profile, telemetry_adapter=adapter)
            self.assertEqual(res_medkit_skip["status"], "condition_skipped")
            self.assertFalse(mock_send.called)

            res_hb_skip = runner.execute_action("engage srv handbrake", profile, telemetry_adapter=adapter)
            self.assertEqual(res_hb_skip["status"], "condition_skipped")
            self.assertFalse(mock_send.called)

            adapter.get_state_flags.return_value = {"on_foot": True, "in_srv": True, "srv_handbrake": False}

            res_medkit_ok = runner.execute_action("use medkit", profile, telemetry_adapter=adapter)
            self.assertEqual(res_medkit_ok["status"], "executed")
            mock_send.assert_called_with("h")

            res_hb_ok = runner.execute_action("engage srv handbrake", profile, telemetry_adapter=adapter)
            self.assertEqual(res_hb_ok["status"], "executed")
            mock_send.assert_called_with("x")


class TestFsdPreFlightAndLlmCommentary(unittest.TestCase):
    def _build_fsd_profile(self):
        return {
            "display_name": "Elite Dangerous",
            "module_id": "elite_dangerous",
            "keybinds": {
                "frame shift drive": {"key": "j", "modifiers": [], "action_id": "HyperSuperCombination"},
                "enter supercruise": {"key": "k", "modifiers": [], "action_id": "Supercruise"},
                "hyperspace jump": {"key": "h", "modifiers": [], "action_id": "Hyperspace"},
                "deploy hardpoints": {"key": "u", "modifiers": [], "action_id": "DeployHardpointToggle"},
                "deploy landing gear": {"key": "l", "modifiers": [], "action_id": "LandingGearToggle"},
                "toggle cargo scoop": {"key": "home", "modifiers": [], "action_id": "ToggleCargoScoop"},
            },
        }

    def test_blocked_fsd_states_return_llm_commentary_without_hardcoded_ack(self):
        from core.game_macro_runner import MacroRunner

        runner = MacroRunner()
        profile = self._build_fsd_profile()
        blocked_cases = [
            ({"fsd_mass_locked": True}, "mass locked"),
            ({"fsd_cooldown": True}, "cooldown"),
            ({"docked": True}, "docked"),
            ({"landed": True}, "landed"),
            ({"fsd_charging": True}, "already charging"),
            ({"in_srv": True}, "not at the ship's helm"),
        ]
        for flags, expected_reason in blocked_cases:
            adapter = MagicMock()
            adapter.get_live_state.return_value = {}
            adapter.get_state_flags.return_value = dict(flags)
            with patch("core.game_macro_runner.os_controls.send_directinput_key", return_value=True) as mock_send:
                for phrase in ("frame shift drive", "enter supercruise", "hyperspace jump"):
                    res = runner.execute_action(phrase, profile, telemetry_adapter=adapter)
                    self.assertEqual(res["status"], "condition_skipped", f"{phrase} with {flags}")
                    self.assertTrue(res.get("llm_commentary"))
                    self.assertEqual(res.get("ack"), "")
                    self.assertIn(expected_reason, res.get("reason", ""))
                    self.assertFalse(mock_send.called)

    def test_game_engine_intercept_hands_blocked_fsd_to_llm(self):
        from core.game_engine import GameEngine
        from core.game_macro_runner import MacroRunner

        profile = self._build_fsd_profile()
        runner = MacroRunner()
        adapter = MagicMock()
        adapter.get_live_state.return_value = {}
        adapter.get_state_flags.return_value = {"fsd_mass_locked": True}

        with tempfile.TemporaryDirectory() as tmp:
            pfile = Path(tmp) / "profiles.json"
            ge = GameEngine(profiles_path=str(pfile))
            try:
                mgr = MagicMock()
                mgr.data = {"active_profile": "elite_dangerous"}
                mgr.get_input_mode.return_value = "autonomous"
                mgr.get_confirmation_level.return_value = "verbose"
                mgr.is_game_mode_active.return_value = True
                mgr.ed_plotter = None
                mgr.active_telemetry_adapter = None
                mgr.get_profile.return_value = profile
                mgr.trigger_action.side_effect = (
                    lambda phrase, vision_client=None, model_endpoint=None: runner.execute_action(
                        phrase, profile, telemetry_adapter=adapter
                    )
                )
                ge.manager = mgr

                with patch("core.game_macro_runner.os_controls.send_directinput_key", return_value=True) as mock_send:
                    res = ge.intercept_voice_turn("engage fsd")
                self.assertTrue(res.handled)
                self.assertEqual(res.action_type, "fast_path_macro")
                self.assertFalse(res.skip_llm)
                self.assertIsNone(res.tts_message)
                self.assertIn("mass locked", res.llm_prompt_context)
                self.assertFalse(mock_send.called)
            finally:
                ge.stop()

    def test_hardpoints_retracted_and_awaited_before_fsd(self):
        from core.game_macro_runner import MacroRunner

        runner = MacroRunner()
        profile = self._build_fsd_profile()
        state = {"hardpoints_deployed": True}
        sent_keys = []

        def _fake_send(key, **_kwargs):
            sent_keys.append(key)
            if key == "u":
                state["hardpoints_deployed"] = False
            return True

        adapter = MagicMock()
        adapter.get_live_state.return_value = {}
        adapter.get_state_flags.side_effect = lambda: dict(state)

        with patch("core.game_macro_runner.os_controls.send_directinput_key", side_effect=_fake_send):
            res = runner.execute_action("engage fsd", profile, telemetry_adapter=adapter)

        self.assertEqual(res["status"], "executed")
        self.assertEqual(sent_keys, ["u", "j"])

    def test_all_deployed_systems_retracted_in_order_before_fsd(self):
        from core.game_macro_runner import MacroRunner

        runner = MacroRunner()
        profile = self._build_fsd_profile()
        state = {
            "hardpoints_deployed": True,
            "landing_gear_down": True,
            "cargo_scoop_open": True,
        }
        sent_keys = []

        def _fake_send(key, **_kwargs):
            sent_keys.append(key)
            if key == "u":
                state["hardpoints_deployed"] = False
            elif key == "l":
                state["landing_gear_down"] = False
            elif key == "home":
                state["cargo_scoop_open"] = False
            return True

        adapter = MagicMock()
        adapter.get_live_state.return_value = {}
        adapter.get_state_flags.side_effect = lambda: dict(state)

        with patch("core.game_macro_runner.os_controls.send_directinput_key", side_effect=_fake_send):
            res = runner.execute_action("hyperspace jump", profile, telemetry_adapter=adapter)

        self.assertEqual(res["status"], "executed")
        self.assertEqual(sent_keys, ["u", "l", "home", "h"])

    def test_clean_flight_and_supercruise_drop_send_only_fsd_key(self):
        from core.game_macro_runner import MacroRunner

        runner = MacroRunner()
        profile = self._build_fsd_profile()
        adapter = MagicMock()
        adapter.get_live_state.return_value = {}
        adapter.get_state_flags.return_value = {
            "hardpoints_deployed": False,
            "landing_gear_down": False,
            "cargo_scoop_open": False,
            "supercruise": False,
        }

        with patch("core.game_macro_runner.os_controls.send_directinput_key", return_value=True) as mock_send:
            res_fsd = runner.execute_action("frame shift drive", profile, telemetry_adapter=adapter)
            self.assertEqual(res_fsd["status"], "executed")
            self.assertEqual([c.args[0] for c in mock_send.call_args_list], ["j"])

        adapter.get_state_flags.return_value = {
            "hardpoints_deployed": False,
            "landing_gear_down": False,
            "cargo_scoop_open": False,
            "supercruise": True,
        }

        with patch("core.game_macro_runner.os_controls.send_directinput_key", return_value=True) as mock_send:
            res_sc = runner.execute_action("enter supercruise", profile, telemetry_adapter=adapter)
            self.assertEqual(res_sc["status"], "executed")
            self.assertEqual([c.args[0] for c in mock_send.call_args_list], ["k"])


class TestPerShipAutodockZeroThrottle(unittest.TestCase):
    def test_module_profile_toggles_removed_and_docking_requires_has_autodock(self):
        with MODULE_PATH.open("r", encoding="utf-8") as f:
            mod = json.load(f)
        self.assertEqual(mod.get("profile_toggles"), [])
        req_dock = mod["sequences"]["request docking"]
        step_conds = [s.get("if_condition") for s in req_dock["steps"] if isinstance(s, dict) and s.get("if_condition")]
        self.assertEqual(
            step_conds,
            [
                "state.has_autodock and state.ship_autodock_enabled",
                "state.has_autodock and state.ship_autodock_enabled",
            ],
        )

    def test_should_zero_throttle_on_dock_respects_has_autodock_and_per_ship_overrides(self):
        from core.game_macro_runner import should_zero_throttle_on_dock, resolve_ui_task_telemetry_config

        profile = {
            "display_name": "Elite Dangerous",
            "module_id": "elite_dangerous",
            "keybinds": {"all stop": {"key": "x", "modifiers": []}},
            "autodock_ship_overrides": {"copperhead": False},
        }

        # 1. Ship with Docking Computer and no override -> defaults to ON
        self.assertTrue(should_zero_throttle_on_dock(profile, {"has_autodock": True, "ship_name": "BAT II"}))
        # 2. Ship without Docking Computer -> NEVER zero throttle even if override is absent/True
        self.assertFalse(should_zero_throttle_on_dock(profile, {"has_autodock": False, "ship_name": "BAT II"}))
        # 3. Smuggling ship Copperhead explicitly OFF -> skips zero throttle even with Docking Computer
        self.assertFalse(should_zero_throttle_on_dock(profile, {"has_autodock": True, "ship_name": "Copperhead"}))
        # 4. Unnamed ship with Mark/Mk normalization -> matches override
        profile_mk = {
            "autodock_ship_overrides": {"kestrel mk ii": False},
        }
        self.assertFalse(
            should_zero_throttle_on_dock(profile_mk, {"has_autodock": True, "ship_display_name": "Kestrel Mark II"})
        )

        # 5. resolve_ui_task_telemetry_config uses live telemetry + per-ship override
        adapter = MagicMock()
        adapter.get_live_state.return_value = {"ship_name": "BAT II"}
        adapter.get_state_flags.return_value = {"has_autodock": True}
        cfg_bat = resolve_ui_task_telemetry_config("Request Docking", profile, telemetry_adapter=adapter)
        self.assertEqual(cfg_bat["instant_post_keys"], ["x"])

        adapter.get_live_state.return_value = {"ship_name": "Copperhead"}
        cfg_cop = resolve_ui_task_telemetry_config("Request Docking", profile, telemetry_adapter=adapter)
        self.assertIsNone(cfg_cop["instant_post_keys"])

        adapter.get_live_state.return_value = {"ship_name": "BAT II"}
        adapter.get_state_flags.return_value = {"has_autodock": False}
        cfg_no_dc = resolve_ui_task_telemetry_config("Request Docking", profile, telemetry_adapter=adapter)
        self.assertIsNone(cfg_no_dc["instant_post_keys"])

    def test_voice_toggle_updates_per_ship_autodock_override_persistently(self):
        from core.game_engine import GameEngine

        with tempfile.TemporaryDirectory() as tmp:
            pfile = Path(tmp) / "profiles.json"
            ge = GameEngine(profiles_path=str(pfile))
            try:
                ge.manager.add_game("Elite Dangerous", process_name="EliteDangerous64.exe")
                ge.manager.set_active_profile("elite_dangerous")
                ge.manager.set_game_mode(True, user_explicit=True)

                adapter = MagicMock()
                adapter.get_live_state.return_value = {"ship_name": "Copperhead"}
                adapter.get_state_flags.return_value = {"has_autodock": True}
                ge.manager.active_telemetry_adapter = adapter

                res_off = ge.intercept_voice_turn("turn off zero throttle on docking")
                self.assertTrue(res_off.handled)
                self.assertTrue(res_off.skip_llm)
                self.assertIn("disabled", res_off.tts_message.lower())
                self.assertIn("Copperhead", res_off.tts_message)
                self.assertEqual(ge.manager.get_ship_autodock_overrides("elite_dangerous"), {"copperhead": False})

                res_on = ge.intercept_voice_turn("turn on zero throttle on docking")
                self.assertTrue(res_on.handled)
                self.assertTrue(res_on.skip_llm)
                self.assertIn("enabled", res_on.tts_message.lower())
                self.assertIn("Copperhead", res_on.tts_message)
                self.assertEqual(ge.manager.get_ship_autodock_overrides("elite_dangerous"), {"copperhead": True})

                # When ship lacks Docking Computer, enabling still persists and warns in TTS
                adapter.get_state_flags.return_value = {"has_autodock": False}
                res_warn = ge.intercept_voice_turn("enable zero throttle on dock")
                self.assertTrue(res_warn.handled)
                self.assertIn("no Docking Computer", res_warn.tts_message)
            finally:
                ge.stop()


if __name__ == "__main__":
    unittest.main()
