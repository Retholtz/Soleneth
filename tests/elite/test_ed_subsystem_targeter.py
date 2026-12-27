import tempfile
import threading
import time
import unittest
from unittest.mock import MagicMock

from assets.game_modules.elite_dangerous.subsystem_targeter import (
    SubsystemTargeter,
    parse_target_subsystem_voice_command,
    resolve_subsystem_cycle_binds,
)


def _ed_profile(prev_bind=None, next_bind=None):
    keybinds = {}
    if prev_bind is not None:
        keybinds["previous subsystem"] = prev_bind
    if next_bind is not None:
        keybinds["next subsystem"] = next_bind
    return {
        "display_name": "Elite Dangerous",
        "module_id": "elite_dangerous",
        "keybinds": keybinds,
    }


class TestEDSubsystemTargeter(unittest.TestCase):
    def test_voice_command_parsing_and_non_collision(self):
        cases = {
            "target power plant": "power_plant",
            "Target the power plant!": "power_plant",
            "lock onto their fsd": "fsd",
            "aim for drives": "thrusters",
            "target cargo hatch": "cargo_hatch",
            "target shields": "shield_generator",
            "subtarget power distributor": "power_distributor",
            "target collector limpet subsystem": "collector_limpet",
            "please focus on life support": "life_support",
        }
        for phrase, expected_key in cases.items():
            parsed = parse_target_subsystem_voice_command(phrase)
            self.assertIsNotNone(parsed, f"Expected match for {phrase!r}")
            self.assertEqual(parsed["key"], expected_key, f"Wrong key for {phrase!r}")

        # Must NOT collide with standard keybinds or unrelated chatter
        for non_match in (
            "next subsystem",
            "previous subsystem",
            "prior subsystem",
            "target ahead",
            "target highest threat",
            "next target",
            "previous target",
            "next hop",
            "target pirates",
            "target ship",
            "target subsystem",
            "target next subsystem",
            "target wingman's target",
        ):
            self.assertIsNone(
                parse_target_subsystem_voice_command(non_match),
                f"Should NOT match {non_match!r}",
            )

    def test_bind_resolution_and_fallback(self):
        # 1. Both bound -> both resolved
        p_both = _ed_profile(
            prev_bind={"key": "u", "modifiers": [], "action_id": "CyclePreviousSubsystem", "device": "keyboard"},
            next_bind={"key": "y", "modifiers": [], "action_id": "CycleNextSubsystem", "device": "keyboard"},
        )
        b_both = resolve_subsystem_cycle_binds(p_both)
        self.assertEqual(b_both["prev"], ("u", []))
        self.assertEqual(b_both["next"], ("y", []))

        # 2. Secondary keyboard fallback when primary is gamepad
        p_sec = _ed_profile(
            next_bind={
                "key": "gamepad_dpad_up",
                "device": "gamepad",
                "action_id": "CycleNextSubsystem",
                "secondary": {"key": "y", "device": "keyboard", "modifiers": ["shift"]},
            }
        )
        b_sec = resolve_subsystem_cycle_binds(p_sec)
        self.assertIsNone(b_sec["prev"])
        self.assertEqual(b_sec["next"], ("y", ["shift"]))

        # 3. Neither bound to keyboard -> returns no_bind
        targeter = SubsystemTargeter()
        targeter.handle_journal_event(
            "ShipTargeted",
            {"event": "ShipTargeted", "TargetLocked": True, "ScanStage": 3, "Ship": "anaconda"},
        )
        p_none = _ed_profile(
            next_bind={"key": "gamepad_dpad_up", "device": "gamepad", "action_id": "CycleNextSubsystem"}
        )
        res = targeter.target_subsystem("power_plant", profile=p_none, key_sender=lambda k, m: True)
        self.assertFalse(res["ok"])
        self.assertEqual(res["status"], "no_bind")

    def test_already_targeted_uses_zero_presses(self):
        targeter = SubsystemTargeter()
        targeter.handle_journal_event(
            "ShipTargeted",
            {
                "event": "ShipTargeted",
                "TargetLocked": True,
                "ScanStage": 3,
                "Ship": "viper",
                "Subsystem": "$int_powerplant_size3_class5_name;",
                "Subsystem_Localised": "Power Plant",
                "SubsystemHealth": 84.5,
            },
        )
        sent = []
        prof = _ed_profile(
            next_bind={"key": "y", "modifiers": [], "action_id": "CycleNextSubsystem", "device": "keyboard"}
        )
        res = targeter.target_subsystem(
            "power_plant",
            profile=prof,
            key_sender=lambda k, m: (sent.append((k, m)) or True),
        )
        self.assertTrue(res["ok"])
        self.assertEqual(res["status"], "already_targeted")
        self.assertEqual(res["subsystem"], "Power Plant")
        self.assertEqual(res["health_pct"], 84.5)
        self.assertEqual(res["steps"], 0)
        self.assertEqual(sent, [])

    def test_closed_loop_seek_prefers_prev_and_falls_back_to_next(self):
        # Forward ring contains duplicate Multi-cannon entries before Power Plant
        forward_ring = [
            ("$hpt_multicannon_gimbal_medium_name;", "Multi-cannon", 100.0),
            ("$hpt_multicannon_gimbal_medium_name;", "Multi-cannon", 95.0),
            ("$modularcargobaydoor_name;", "Cargo Hatch", 100.0),
            ("$int_engine_size5_class5_name;", "Thrusters", 91.2),
            ("$int_powerplant_size5_class5_name;", "Power Plant", 76.4),
            ("", "", None),
        ]

        # A) Only CycleNextSubsystem ('y') bound (matches user's ED profile)
        t_next = SubsystemTargeter()
        t_next.handle_journal_event(
            "ShipTargeted",
            {"event": "ShipTargeted", "TargetLocked": True, "ScanStage": 3, "Ship": "cobra"},
        )
        idx = {"i": -1}
        keys_next = []

        def _send_next(key, mods):
            keys_next.append((key, mods))
            idx["i"] = (idx["i"] + 1) % len(forward_ring)
            raw, loc, hp = forward_ring[idx["i"]]
            ev = {"event": "ShipTargeted", "TargetLocked": True, "ScanStage": 3, "Ship": "cobra"}
            if raw:
                ev.update({"Subsystem": raw, "Subsystem_Localised": loc, "SubsystemHealth": hp})
            t_next.handle_journal_event("ShipTargeted", ev)
            return True

        adapter = MagicMock()
        prof_only_next = _ed_profile(
            next_bind={"key": "y", "modifiers": [], "action_id": "CycleNextSubsystem", "device": "keyboard"}
        )
        res_next = t_next.target_subsystem(
            "power_plant",
            profile=prof_only_next,
            telemetry_adapter=adapter,
            key_sender=_send_next,
        )
        self.assertTrue(res_next["ok"])
        self.assertEqual(res_next["status"], "targeted")
        self.assertEqual(res_next["direction"], "next")
        self.assertEqual(res_next["steps"], 5)
        self.assertEqual(res_next["health_pct"], 76.4)
        self.assertEqual(len(keys_next), 5)
        adapter.request_fast_poll.assert_called_once()

        # B) Both bound: power_plant prefers 'prev' (2 steps backwards), point_defence prefers 'next'
        t_both = SubsystemTargeter()
        t_both.handle_journal_event(
            "ShipTargeted",
            {"event": "ShipTargeted", "TargetLocked": True, "ScanStage": 3, "Ship": "cobra"},
        )
        idx_b = {"i": len(forward_ring) - 1}  # blank

        def _send_both(key, mods):
            delta = -1 if key == "u" else 1
            idx_b["i"] = (idx_b["i"] + delta) % len(forward_ring)
            raw, loc, hp = forward_ring[idx_b["i"]]
            ev = {"event": "ShipTargeted", "TargetLocked": True, "ScanStage": 3, "Ship": "cobra"}
            if raw:
                ev.update({"Subsystem": raw, "Subsystem_Localised": loc, "SubsystemHealth": hp})
            t_both.handle_journal_event("ShipTargeted", ev)
            return True

        prof_both = _ed_profile(
            prev_bind={"key": "u", "modifiers": [], "action_id": "CyclePreviousSubsystem", "device": "keyboard"},
            next_bind={"key": "y", "modifiers": [], "action_id": "CycleNextSubsystem", "device": "keyboard"},
        )
        res_prev = t_both.target_subsystem("power_plant", profile=prof_both, key_sender=_send_both)
        self.assertTrue(res_prev["ok"])
        self.assertEqual(res_prev["direction"], "prev")
        self.assertEqual(res_prev["steps"], 1)

        res_pd = t_both.target_subsystem("point_defence", profile=prof_both, key_sender=_send_both)
        self.assertFalse(res_pd["ok"])
        self.assertEqual(res_pd["status"], "not_found")
        self.assertEqual(res_pd["direction"], "next")

    def test_wrap_around_not_found_and_early_aborts(self):
        prof = _ed_profile(
            next_bind={"key": "y", "modifiers": [], "action_id": "CycleNextSubsystem", "device": "keyboard"}
        )

        # 1. No target
        t = SubsystemTargeter()
        r_no = t.target_subsystem("power_plant", profile=prof, key_sender=lambda k, m: True)
        self.assertEqual(r_no["status"], "no_target")

        # 2. Scan incomplete (< 3)
        t.handle_journal_event("ShipTargeted", {"event": "ShipTargeted", "TargetLocked": True, "ScanStage": 2})
        r_scan = t.target_subsystem("power_plant", profile=prof, key_sender=lambda k, m: True)
        self.assertEqual(r_scan["status"], "scan_incomplete")

        # 3. Starting mid-list with Cargo Hatch, wraps through blank back to Cargo Hatch -> not_found
        ring = [
            ("$modularcargobaydoor_name;", "Cargo Hatch", 100.0),
            ("$hpt_pulselaser_fixed_small_name;", "Pulse Laser", 100.0),
            ("", "", None),
        ]
        t.handle_journal_event(
            "ShipTargeted",
            {
                "event": "ShipTargeted",
                "TargetLocked": True,
                "ScanStage": 3,
                "Subsystem": ring[0][0],
                "Subsystem_Localised": ring[0][1],
                "SubsystemHealth": ring[0][2],
            },
        )
        pos = {"i": 0}

        def _send_wrap(k, m):
            pos["i"] = (pos["i"] + 1) % len(ring)
            raw, loc, hp = ring[pos["i"]]
            ev = {"event": "ShipTargeted", "TargetLocked": True, "ScanStage": 3}
            if raw:
                ev.update({"Subsystem": raw, "Subsystem_Localised": loc, "SubsystemHealth": hp})
            t.handle_journal_event("ShipTargeted", ev)
            return True

        r_wrap = t.target_subsystem("fighter_bay", profile=prof, key_sender=_send_wrap)
        self.assertFalse(r_wrap["ok"])
        self.assertEqual(r_wrap["status"], "not_found")
        self.assertEqual(r_wrap["steps"], 3)

        # 4. Target lost mid-seek
        t2 = SubsystemTargeter()
        t2.handle_journal_event("ShipTargeted", {"event": "ShipTargeted", "TargetLocked": True, "ScanStage": 3})
        r_lost = t2.target_subsystem(
            "power_plant",
            profile=prof,
            key_sender=lambda k, m: (
                t2.handle_journal_event("ShipTargeted", {"event": "ShipTargeted", "TargetLocked": False}) or True
            ),
        )
        self.assertEqual(r_lost["status"], "target_lost")

        # 5. No telemetry response timeout
        t3 = SubsystemTargeter()
        t3.handle_journal_event("ShipTargeted", {"event": "ShipTargeted", "TargetLocked": True, "ScanStage": 3})
        r_timeout = t3.target_subsystem(
            "power_plant",
            profile=prof,
            key_sender=lambda k, m: True,
            per_step_timeout_sec=0.05,
        )
        self.assertEqual(r_timeout["status"], "no_response")

    def test_game_engine_zero_api_intercept_and_spotter_guard(self):
        from assets.game_modules.elite_dangerous.extension import EliteDangerousExtension
        from core.game_engine import GameEngine

        ext = EliteDangerousExtension()
        gm = MagicMock()
        prof = _ed_profile(
            next_bind={"key": "y", "modifiers": [], "action_id": "CycleNextSubsystem", "device": "keyboard"}
        )
        gm.data = {"active_profile": "elite_dangerous_64"}
        gm.get_profile.return_value = prof
        gm.get_input_mode.return_value = "full_automation"
        gm.get_confirmation_level.return_value = "verbose"
        gm.active_telemetry_adapter = None
        ext.game_manager = gm

        ext.on_telemetry_event(
            "elite_dangerous_64",
            "ShipTargeted",
            {
                "event": "ShipTargeted",
                "TargetLocked": True,
                "ScanStage": 3,
                "Subsystem": "$int_powerplant_size4_class5_name;",
                "Subsystem_Localised": "Power Plant",
                "SubsystemHealth": 92.0,
            },
            {},
        )

        ge = GameEngine.__new__(GameEngine)
        ge.manager = gm
        ge.engine = None
        ge.active_extensions = {"elite_dangerous": ext}
        ge.is_game_mode_active = lambda: True
        ge.chitchat_manager = None

        res = ge.intercept_voice_turn("target power plant")
        self.assertTrue(res.handled)
        self.assertTrue(res.skip_llm)
        self.assertEqual(res.action_type, "extension_fast_command")
        self.assertIn("Power Plant", res.user_message)
        self.assertEqual(res.details["status"], "already_targeted")

        # spotter_only mode blocks synthetic subsystem cycling
        gm.get_input_mode.return_value = "spotter_only"
        blocked = ge.intercept_voice_turn("target power plant")
        self.assertFalse(blocked.handled)

    def test_declarative_adapter_request_fast_poll(self):
        from core.telemetry.declarative import DeclarativeFileTelemetryAdapter

        with tempfile.TemporaryDirectory() as tmp:
            adapter = DeclarativeFileTelemetryAdapter(
                "elite_dangerous_64",
                profile={"telemetry_config": {"dir": tmp, "journal_glob": "Journal.*.log"}},
            )
            self.assertEqual(adapter._fast_poll_until, 0.0)
            adapter.request_fast_poll(2.0)
            self.assertGreater(adapter._fast_poll_until, time.monotonic() + 1.5)
            # Supports longer wrap-around seeks above the old 10s cap
            adapter.request_fast_poll(16.0)
            self.assertGreater(adapter._fast_poll_until, time.monotonic() + 14.0)

    def test_delayed_journal_write_does_not_overshoot(self):
        ring = [
            ("$int_fsdinterdictor_size1_class3_name;", "FSD Interdictor", 100.0),
            ("$int_shieldgenerator_size3_class5_name;", "Shield Generator", 100.0),
            ("$int_lifesupport_size2_class3_name;", "Life Support", 100.0),
            ("$int_powerplant_size3_class3_name;", "Power Plant", 100.0),
            ("$ext_drive_class2_a_name;", "Drive", 100.0),
        ]
        targeter = SubsystemTargeter()
        targeter.handle_journal_event(
            "ShipTargeted",
            {"event": "ShipTargeted", "TargetLocked": True, "ScanStage": 3, "Ship": "Viper Mk III"},
        )
        pos = {"i": -1}
        press_count = {"n": 0}
        timers = []

        def _send_delayed(k, m):
            press_count["n"] += 1
            pos["i"] = (pos["i"] + 1) % len(ring)
            raw, loc, hp = ring[pos["i"]]

            def _emit(_raw=raw, _loc=loc, _hp=hp):
                targeter.handle_journal_event(
                    "ShipTargeted",
                    {
                        "event": "ShipTargeted",
                        "TargetLocked": True,
                        "ScanStage": 3,
                        "Ship": "Viper Mk III",
                        "Subsystem": _raw,
                        "Subsystem_Localised": _loc,
                        "SubsystemHealth": _hp,
                    },
                )

            t = threading.Timer(0.55, _emit)
            timers.append(t)
            t.start()
            return True

        prof = _ed_profile(
            prev_bind={"key": "y", "modifiers": ["leftshift"], "action_id": "CyclePreviousSubsystem", "device": "keyboard"},
            next_bind={"key": "y", "modifiers": [], "action_id": "CycleNextSubsystem", "device": "keyboard"},
        )
        try:
            res = targeter.target_subsystem("power_plant", profile=prof, key_sender=_send_delayed)
        finally:
            for t in timers:
                t.cancel()

        self.assertTrue(res["ok"])
        self.assertEqual(res["status"], "targeted")
        self.assertEqual(res["subsystem"], "Power Plant")
        self.assertEqual(press_count["n"], 4)
        self.assertEqual(ring[pos["i"]][1], "Power Plant")

    def test_single_timeout_aborts_after_one_keypress(self):
        targeter = SubsystemTargeter()
        targeter.handle_journal_event(
            "ShipTargeted",
            {"event": "ShipTargeted", "TargetLocked": True, "ScanStage": 3, "Ship": "viper"},
        )
        sent = []
        prof = _ed_profile(
            next_bind={"key": "y", "modifiers": [], "action_id": "CycleNextSubsystem", "device": "keyboard"}
        )
        res = targeter.target_subsystem(
            "power_plant",
            profile=prof,
            key_sender=lambda k, m: (sent.append((k, m)) or True),
            per_step_timeout_sec=0.05,
        )
        self.assertFalse(res["ok"])
        self.assertEqual(res["status"], "no_response")
        self.assertEqual(len(sent), 1)
        self.assertEqual(res["steps"], 1)

    def test_real_elite_drive_token_matches_thrusters_not_fsd(self):
        from assets.game_modules.elite_dangerous.subsystem_targeter import (
            _subsystem_matches_spec,
            resolve_subsystem_spec,
        )

        thrusters = resolve_subsystem_spec("thrusters")
        self.assertTrue(_subsystem_matches_spec(thrusters, "Drive", "$ext_drive_class2_a_name;"))
        self.assertFalse(_subsystem_matches_spec(thrusters, "Frame Shift Drive", "$int_hyperdrive_size3_class3_name;"))
        self.assertFalse(_subsystem_matches_spec(thrusters, "FSD", "$int_hyperdrive_size3_class3_name;"))
        self.assertFalse(_subsystem_matches_spec(thrusters, "FSD Interdictor", "$int_fsdinterdictor_size1_class3_name;"))


if __name__ == "__main__":
    unittest.main()
