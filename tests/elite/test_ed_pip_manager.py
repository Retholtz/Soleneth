import unittest
from unittest.mock import MagicMock, patch

from assets.game_modules.elite_dangerous.extension import EliteDangerousExtension
from assets.game_modules.elite_dangerous.pip_manager import (
    PipManager,
    _PIP_PATHS,
    _step_half_pips,
    format_pips,
    parse_pip_voice_command,
    plan_pip_keystrokes,
    resolve_pip_target,
    resolve_power_binds,
)
from core.game_macro_runner import MacroRunner


def _ed_profile(
    *,
    reset_bind=None,
    sys_bind=None,
    eng_bind=None,
    wep_bind=None,
    srv_reset=None,
    srv_sys=None,
    srv_eng=None,
    srv_wep=None,
):
    keybinds = {}
    if reset_bind is not None:
        keybinds["balance power"] = reset_bind
    if sys_bind is not None:
        keybinds["divert power to systems"] = sys_bind
    if eng_bind is not None:
        keybinds["divert power to engines"] = eng_bind
    if wep_bind is not None:
        keybinds["divert power to weapons"] = wep_bind
    if srv_reset is not None:
        keybinds["buggy balance pips"] = srv_reset
    if srv_sys is not None:
        keybinds["buggy shield pips"] = srv_sys
    if srv_eng is not None:
        keybinds["buggy engine pips"] = srv_eng
    if srv_wep is not None:
        keybinds["buggy weapon pips"] = srv_wep
    return {
        "display_name": "Elite Dangerous",
        "module_id": "elite_dangerous",
        "keybinds": keybinds,
    }


def _default_ship_profile():
    return _ed_profile(
        reset_bind={"key": "down", "modifiers": [], "action_id": "ResetPowerDistribution", "device": "keyboard"},
        sys_bind={"key": "left", "modifiers": [], "action_id": "IncreaseSystemsPower", "device": "keyboard"},
        eng_bind={"key": "up", "modifiers": [], "action_id": "IncreaseEnginesPower", "device": "keyboard"},
        wep_bind={"key": "right", "modifiers": [], "action_id": "IncreaseWeaponsPower", "device": "keyboard"},
        srv_reset={"key": "s", "modifiers": ["ctrl"], "action_id": "ResetPowerDistribution_Buggy", "device": "keyboard"},
        srv_sys={"key": "a", "modifiers": ["ctrl"], "action_id": "IncreaseSystemsPower_Buggy", "device": "keyboard"},
        srv_eng={"key": "w", "modifiers": ["ctrl"], "action_id": "IncreaseEnginesPower_Buggy", "device": "keyboard"},
        srv_wep={"key": "d", "modifiers": ["ctrl"], "action_id": "IncreaseWeaponsPower_Buggy", "device": "keyboard"},
    )


class _DummyTelemetry:
    def __init__(self, flags=None, live=None):
        self._flags = dict(flags or {})
        self._live = dict(live or {})

    def get_state_flags(self):
        return dict(self._flags)

    def get_live_state(self):
        return dict(self._live)


class _DummyDispatcher:
    def __init__(self):
        self.tools = {}

    def register(self, name, description="", parameters=None):
        def _decorator(fn):
            self.tools[name] = fn
            return fn
        return _decorator


class TestEDPipManagerMath(unittest.TestCase):
    def test_exhaustive_all_61_half_pip_states_reachable_without_cap_ambiguity(self):
        all_states = [
            (s, e, w)
            for s in range(9)
            for e in range(9)
            for w in range(9)
            if s + e + w == 12
        ]
        self.assertEqual(len(all_states), 61)
        self.assertEqual(len(_PIP_PATHS), 61)

        idx_map = {"sys": 0, "eng": 1, "wep": 2}
        for s, e, w in all_states:
            target = (s / 2.0, e / 2.0, w / 2.0)
            plan = plan_pip_keystrokes(target)
            self.assertEqual(plan[0], "reset")
            cur = (4, 4, 4)
            for step in plan[1:]:
                nxt = _step_half_pips(cur, idx_map[step])
                self.assertIsNotNone(nxt, f"Ambiguous/invalid step {step} from {cur} for target {target}")
                cur = nxt
            self.assertEqual(cur, (s, e, w), f"Plan {plan} landed on {cur} instead of {(s, e, w)}")

    def test_canonical_plans(self):
        self.assertEqual(plan_pip_keystrokes((2, 2, 2)), ("reset",))
        self.assertEqual(plan_pip_keystrokes((4, 1, 1)), ("reset", "sys", "sys"))
        self.assertEqual(plan_pip_keystrokes((1, 4, 1)), ("reset", "eng", "eng"))
        self.assertEqual(plan_pip_keystrokes((1, 1, 4)), ("reset", "wep", "wep"))
        self.assertEqual(plan_pip_keystrokes((3, 0, 3)), ("reset", "sys", "sys", "wep", "wep"))
        self.assertEqual(plan_pip_keystrokes((4, 2, 0)), ("reset", "sys", "sys", "eng", "eng", "sys"))

    def test_format_pips(self):
        self.assertEqual(format_pips((4.0, 1.0, 1.0)), "4-1-1")
        self.assertEqual(format_pips((2.0, 2.0, 2.0)), "2-2-2")
        self.assertEqual(format_pips((3.0, 0.0, 3.0)), "3-0-3")
        self.assertEqual(format_pips((3.0, 1.5, 1.5)), "3-1.5-1.5")

    def test_resolve_pip_target_variants_and_validation(self):
        self.assertEqual(resolve_pip_target({"shields": 3, "weapons": 3}), ((3.0, 0.0, 3.0), None))
        self.assertEqual(resolve_pip_target({"sys": 3, "wep": 2}), ((3.0, 1.0, 2.0), None))
        self.assertEqual(resolve_pip_target({"sys": 4}, rest_bucket="eng"), ((4.0, 2.0, 0.0), None))
        self.assertEqual(resolve_pip_target({"sys": 3}, rest_bucket="wep"), ((3.0, 0.0, 3.0), None))
        self.assertEqual(resolve_pip_target({"sys": 1}, rest_bucket="eng"), ((1.0, 4.0, 1.0), None))
        self.assertEqual(resolve_pip_target({"eng": 4}), ((1.0, 4.0, 1.0), None))
        self.assertEqual(resolve_pip_target({"sys": 3}), ((3.0, 1.5, 1.5), None))
        self.assertEqual(resolve_pip_target({"wep": 0}), ((3.0, 3.0, 0.0), None))
        self.assertEqual(resolve_pip_target({"sys": 2}), ((2.0, 2.0, 2.0), None))

        # Invalid cases
        for bad in (
            {"sys": 5},
            {"sys": 4, "wep": 4},
            {"sys": 3, "eng": 2, "wep": 2},
            {"sys": 1, "eng": 1, "wep": 1},
            {"sys": 2.3},
            {"sys": -1},
            {"sys": 0, "wep": 0},  # leaves 6 for eng (> 4)
        ):
            target, err = resolve_pip_target(bad)
            self.assertIsNone(target, f"Expected error for {bad}")
            self.assertIsNotNone(err)


class TestEDPipVoiceParser(unittest.TestCase):
    def test_balance_and_stt_typos(self):
        for phrase in (
            "balance pips",
            "balance power",
            "balance power grid",
            "balance power gird",
            "balance the power grid",
            "equalize power",
            "equalise pips",
            "reset power",
            "reset pips",
            "reset power grid",
            "even out power",
            "center pips",
            "pips balanced",
            "Please balance the power gird!",
        ):
            res = parse_pip_voice_command(phrase)
            self.assertIsNotNone(res, f"Failed to parse {phrase!r}")
            self.assertTrue(res["ok"], f"Unexpected error for {phrase!r}: {res}")
            self.assertEqual(res["mode"], "balance")
            self.assertEqual(res["target"], (2.0, 2.0, 2.0))
            self.assertEqual(res["plan"], ("reset",))

    def test_all_full_max_single(self):
        cases = {
            "all pips to engines": (1.0, 4.0, 1.0),
            "full pips to engines": (1.0, 4.0, 1.0),
            "max engines": (1.0, 4.0, 1.0),
            "all power to engines": (1.0, 4.0, 1.0),
            "engines full": (1.0, 4.0, 1.0),
            "please divert all pips to thrusters": (1.0, 4.0, 1.0),
            "all peeps to engines": (1.0, 4.0, 1.0),
            "all pips to weapons": (1.0, 1.0, 4.0),
            "max weapons": (1.0, 1.0, 4.0),
            "weapons maxed": (1.0, 1.0, 4.0),
            "all pips to shields": (4.0, 1.0, 1.0),
            "all pips to systems": (4.0, 1.0, 1.0),
            "full power to shields": (4.0, 1.0, 1.0),
            "shields max": (4.0, 1.0, 1.0),
            "put max power in systems": (4.0, 1.0, 1.0),
        }
        for phrase, expected in cases.items():
            res = parse_pip_voice_command(phrase)
            self.assertIsNotNone(res, f"Failed to parse {phrase!r}")
            self.assertTrue(res["ok"], f"Unexpected error for {phrase!r}: {res}")
            self.assertEqual(res["target"], expected, f"Wrong target for {phrase!r}")
            self.assertEqual(res["mode"], "max_single")

    def test_splits_rest_triples_and_word_numbers(self):
        cases = {
            "3 pips to shields and 3 to weapons": (3.0, 0.0, 3.0),
            "three pips to shields and three to weapons": (3.0, 0.0, 3.0),
            "set shields to 3 and weapons to 3": (3.0, 0.0, 3.0),
            "4 to engines, 2 to shields": (2.0, 4.0, 0.0),
            "3 pips to shields, 2 to engines, 1 to weapons": (3.0, 2.0, 1.0),
            "3 pips to shields and 2 to weapons": (3.0, 1.0, 2.0),
            "all pips to shields, rest to engines": (4.0, 2.0, 0.0),
            "3 pips to shields and the rest to weapons": (3.0, 0.0, 3.0),
            "pips 4 2 0": (4.0, 2.0, 0.0),
            "set power to 3-0-3": (3.0, 0.0, 3.0),
            "power 1/4/1": (1.0, 4.0, 1.0),
            "four pips to engines": (1.0, 4.0, 1.0),
            "3 pips to shields": (3.0, 1.5, 1.5),
            "two and a half pips to shields and three and a half to weapons": (2.5, 0.0, 3.5),
            "zero pips to weapons": (3.0, 3.0, 0.0),
            "no pips to weapons": (3.0, 3.0, 0.0),
            "2 pips to systems": (2.0, 2.0, 2.0),
        }
        for phrase, expected in cases.items():
            res = parse_pip_voice_command(phrase)
            self.assertIsNotNone(res, f"Failed to parse {phrase!r}")
            self.assertTrue(res["ok"], f"Unexpected error for {phrase!r}: {res}")
            self.assertEqual(res["target"], expected, f"Wrong target for {phrase!r}")

    def test_relative_nudges(self):
        for phrase, bucket, count in (
            ("1 pip to engines", "eng", 1),
            ("one pip to engines", "eng", 1),
            ("add 2 pips to weapons", "wep", 2),
            ("2 more pips to shields", "sys", 2),
            ("give me 3 more pips to engines", "eng", 3),
        ):
            res = parse_pip_voice_command(phrase)
            self.assertIsNotNone(res, f"Failed to parse {phrase!r}")
            self.assertTrue(res["ok"])
            self.assertEqual(res["mode"], "relative")
            self.assertEqual(res["bucket"], bucket)
            self.assertEqual(res["count"], count)
            self.assertEqual(res["plan"], tuple([bucket] * count))

    def test_invalid_distributions_return_error_not_none(self):
        for phrase in (
            "4 pips to shields and 4 to weapons",
            "5 pips to engines",
            "pips 4 4 4",
            "3 pips to shields and 3 to engines and 1 to weapons",
        ):
            res = parse_pip_voice_command(phrase)
            self.assertIsNotNone(res, f"Expected validation error dict for {phrase!r}")
            self.assertFalse(res["ok"])
            self.assertEqual(res["status"], "invalid_distribution")

    def test_strict_non_collision(self):
        for phrase in (
            "divert power to engines",
            "power to engines",
            "pips to engines",
            "power to shields",
            "pips to weapons",
            "full throttle",
            "full stop",
            "all stop",
            "full reverse",
            "target shields",
            "target power plant",
            "deploy weapons",
            "retract weapons",
            "balance",
            "reset vr headset",
            "reset headlook",
            "reset map cursor",
        ):
            self.assertIsNone(parse_pip_voice_command(phrase), f"Should NOT match {phrase!r}")


class TestEDPipExecutionAndIntegration(unittest.TestCase):
    def test_deterministic_execution_ignores_stale_status_pips(self):
        mgr = PipManager()
        sent = []
        prof = _default_ship_profile()
        # Even though Status.json claims we are already at 1-4-1, still execute deterministically!
        tel = _DummyTelemetry(flags={"in_srv": False, "on_foot": False}, live={"pips": [1.0, 4.0, 1.0]})
        res = mgr.apply_pip_command(
            "all pips to engines",
            profile=prof,
            telemetry_adapter=tel,
            key_sender=lambda k, m: (sent.append((k, m)) or True),
            interval_sec=0.0,
        )
        self.assertTrue(res["ok"])
        self.assertEqual(res["status"], "applied")
        self.assertEqual(res["target_str"], "1-4-1")
        self.assertEqual(sent, [("down", []), ("up", []), ("up", [])])

    def test_srv_binds_preferred_and_on_foot_refused(self):
        mgr = PipManager()
        prof = _default_ship_profile()
        sent = []
        srv_tel = _DummyTelemetry(flags={"in_srv": True, "on_foot": False})
        res_srv = mgr.apply_pip_command(
            "3 pips to shields and 3 to weapons",
            profile=prof,
            telemetry_adapter=srv_tel,
            key_sender=lambda k, m: (sent.append((k, m)) or True),
            interval_sec=0.0,
        )
        self.assertTrue(res_srv["ok"])
        self.assertTrue(res_srv["in_srv"])
        self.assertEqual(
            sent,
            [
                ("s", ["ctrl"]),
                ("a", ["ctrl"]),
                ("a", ["ctrl"]),
                ("d", ["ctrl"]),
                ("d", ["ctrl"]),
            ],
        )

        # On foot refused
        sent.clear()
        foot_tel = _DummyTelemetry(flags={"in_srv": False, "on_foot": True})
        res_foot = mgr.apply_pip_command(
            "all pips to engines",
            profile=prof,
            telemetry_adapter=foot_tel,
            key_sender=lambda k, m: (sent.append((k, m)) or True),
            interval_sec=0.0,
        )
        self.assertFalse(res_foot["ok"])
        self.assertEqual(res_foot["status"], "on_foot")
        self.assertEqual(sent, [])

    def test_secondary_keyboard_fallback_and_missing_reset_behavior(self):
        prof_sec = _ed_profile(
            reset_bind={
                "key": "gamepad_dpad_down",
                "device": "gamepad",
                "action_id": "ResetPowerDistribution",
                "secondary": {"key": "down", "device": "keyboard", "modifiers": ["shift"]},
            },
            eng_bind={"key": "up", "device": "keyboard", "action_id": "IncreaseEnginesPower", "modifiers": []},
        )
        resolved = resolve_power_binds(prof_sec, in_srv=False)
        self.assertEqual(resolved["reset"], ("down", ["shift"]))
        self.assertEqual(resolved["eng"], ("up", []))

        # Missing reset bind: max_single falls back to 4x taps of target bucket
        prof_no_reset = _ed_profile(
            eng_bind={"key": "up", "device": "keyboard", "action_id": "IncreaseEnginesPower", "modifiers": []},
            sys_bind={"key": "left", "device": "keyboard", "action_id": "IncreaseSystemsPower", "modifiers": []},
            wep_bind={"key": "right", "device": "keyboard", "action_id": "IncreaseWeaponsPower", "modifiers": []},
        )
        mgr = PipManager()
        sent = []
        res_max = mgr.apply_pip_command(
            "all pips to engines",
            profile=prof_no_reset,
            key_sender=lambda k, m: (sent.append((k, m)) or True),
            interval_sec=0.0,
        )
        self.assertTrue(res_max["ok"])
        self.assertTrue(res_max["fallback_without_reset"])
        self.assertEqual(sent, [("up", []), ("up", []), ("up", []), ("up", [])])

        # Missing reset bind: balance and split return no_bind
        for cmd in ("balance pips", "3 pips to shields and 3 to weapons"):
            res_err = mgr.apply_pip_command(
                cmd,
                profile=prof_no_reset,
                key_sender=lambda k, m: True,
                interval_sec=0.0,
            )
            self.assertFalse(res_err["ok"])
            self.assertEqual(res_err["status"], "no_bind")
            self.assertIn("ResetPowerDistribution", res_err["message"])

    def test_extension_intercept_and_tool_registration(self):
        ext = EliteDangerousExtension()
        prof = _default_ship_profile()
        gm = MagicMock()
        gm.get_profile.return_value = prof
        gm.active_telemetry_adapter = _DummyTelemetry(flags={"in_srv": False, "on_foot": False})
        gm.get_confirmation_level.return_value = "verbose"
        gm.data = {"active_profile": "elite_dangerous", "profiles": {"elite_dangerous": prof}}
        ext.game_manager = gm

        with patch("assets.game_modules.elite_dangerous.pip_manager._default_key_sender", return_value=True) as mock_send:
            # 1. Voice intercept: all pips to engines (verbose)
            out = ext.intercept_voice_command(
                "all pips to engines",
                "all pips to engines",
                game_id="elite_dangerous",
                game_manager=gm,
            )
            self.assertIsNotNone(out)
            self.assertTrue(out["handled"])
            self.assertTrue(out["skip_llm"])
            self.assertEqual(out["action_type"], "extension_fast_command")
            self.assertIn("1-4-1", out["tts_message"])
            self.assertEqual([c.args[:2] for c in mock_send.call_args_list], [("down", []), ("up", []), ("up", [])])

            # 2. Succinct confirmation
            mock_send.reset_mock()
            gm.get_confirmation_level.return_value = "succinct"
            out_s = ext.intercept_voice_command(
                "balance power grid",
                "balance power grid",
                game_id="elite_dangerous",
                game_manager=gm,
            )
            self.assertEqual(out_s["tts_message"], "Balanced.")
            self.assertEqual(mock_send.call_count, 1)

            # 3. Silent confirmation
            mock_send.reset_mock()
            gm.get_confirmation_level.return_value = "silent"
            out_q = ext.intercept_voice_command(
                "3 pips to shields and 3 to weapons",
                "3 pips to shields and 3 to weapons",
                game_id="elite_dangerous",
                game_manager=gm,
            )
            self.assertIsNone(out_q["tts_message"])
            self.assertEqual(mock_send.call_count, 5)

            # 4. Non-pip command falls through to subsystem targeter (returns None for unrelated)
            self.assertIsNone(
                ext.intercept_voice_command(
                    "divert power to engines",
                    "divert power to engines",
                    game_id="elite_dangerous",
                    game_manager=gm,
                )
            )

            # 5. Tool registration & execution
            disp = _DummyDispatcher()
            registered = ext.register_tools(disp, gm)
            self.assertIn("set_power_pips", registered)
            self.assertIn("set_power_pips", disp.tools)

            mock_send.reset_mock()
            res_cmd = disp.tools["set_power_pips"](command="all pips to weapons")
            self.assertTrue(res_cmd["ok"])
            self.assertEqual(res_cmd["target_str"], "1-1-4")
            self.assertEqual([c.args[:2] for c in mock_send.call_args_list], [("down", []), ("right", []), ("right", [])])

            mock_send.reset_mock()
            res_num = disp.tools["set_power_pips"](sys=3, wep=3)
            self.assertTrue(res_num["ok"])
            self.assertEqual(res_num["target_str"], "3-0-3")
            self.assertEqual(mock_send.call_count, 5)

            res_bad = disp.tools["set_power_pips"](sys=4, eng=4)
            self.assertFalse(res_bad["ok"])
            self.assertEqual(res_bad["status"], "invalid_distribution")

    def test_macro_runner_resolves_module_sequences_not_fuzzy_single_tap(self):
        runner = MacroRunner()
        prof = _default_ship_profile()
        ship_tel = _DummyTelemetry(flags={"in_srv": False, "on_foot": False})
        srv_tel = _DummyTelemetry(flags={"in_srv": True, "on_foot": False})

        with patch("core.game_macro_runner.os_controls.send_directinput_key", return_value=True) as mock_key, \
             patch("core.game_macro_runner.os_controls.send_directinput_combo", return_value=True) as mock_combo:
            res_eng = runner.execute_action("all pips to engines", prof, telemetry_adapter=ship_tel)
            self.assertEqual(res_eng["status"], "executed")
            self.assertEqual(res_eng["action"], "all pips to engines")
            self.assertEqual([c.args[0] for c in mock_key.call_args_list], ["down", "up", "up"])

            mock_key.reset_mock()
            res_bal = runner.execute_action("balance power grid", prof, telemetry_adapter=ship_tel)
            self.assertEqual(res_bal["status"], "executed")
            self.assertEqual(res_bal["action"], "balance pips")
            self.assertEqual([c.args[0] for c in mock_key.call_args_list], ["down"])

            mock_key.reset_mock()
            res_sh = runner.execute_action("all pips to shields", prof, telemetry_adapter=ship_tel)
            self.assertEqual(res_sh["status"], "executed")
            self.assertEqual(res_sh["action"], "all pips to systems")
            self.assertEqual([c.args[0] for c in mock_key.call_args_list], ["down", "left", "left"])

            mock_key.reset_mock()
            res_wep = runner.execute_action("all pips to weapons", prof, telemetry_adapter=ship_tel)
            self.assertEqual(res_wep["status"], "executed")
            self.assertEqual(res_wep["action"], "all pips to weapons")
            self.assertEqual([c.args[0] for c in mock_key.call_args_list], ["down", "right", "right"])

            # SRV variant selects buggy sequence
            mock_key.reset_mock()
            mock_combo.reset_mock()
            res_srv = runner.execute_action("all pips to engines", prof, telemetry_adapter=srv_tel)
            self.assertEqual(res_srv["status"], "executed")
            self.assertEqual(res_srv["action"], "buggy all pips to engines")
            self.assertEqual([(c.args[0], c.args[1]) for c in mock_combo.call_args_list], [(["ctrl"], "s"), (["ctrl"], "w"), (["ctrl"], "w")])


if __name__ == "__main__":
    unittest.main()
