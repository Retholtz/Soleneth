"""
Tests for Part B: VR HUD Fine Adjustments, Voice Control & Context-Aware Presets:
- `normalize_vr_opacity` & opacity propagation to OpenVR + OpenXR backends
- `nudge_vr_hud()` clamping & per-(headset, game_id) isolation
- Zero-latency pure-Python `parse_vr_hud_voice_command()` (no LLM required)
- Named presets (Combat, Exploration, Docked + custom save/apply/delete)
- Telemetry-driven `vr_hud_preset` trigger action with opt-in toggle & 3-second debounce
- HotkeyManager VR reset safety-net hotkey (`Ctrl+Alt+R` gated by `is_vr_active`)
"""

import ctypes
import os
import tempfile
import unittest
from unittest.mock import MagicMock

from core.config_manager import sync_config_schema
from core.game_manager import GameManager
from core.game_triggers import GameTriggerEngine
from core.hotkey_manager import HotkeyManager
from ui.openxr_overlay_backend import (
    SOLENETH_XR_HEADER_SIZE,
    SOLENETH_XR_SHM_MAGIC,
    SolenethVRSharedHeader,
    OpenXRLayerSharedMem,
    OpenXROverlayBackend,
)
from ui.vr_overlay_manager import (
    DEFAULT_VR_PRESETS,
    DEFAULT_VR_SETTINGS,
    OpenVROverlayBackend,
    VROverlayBackend,
    VROverlayManager,
    normalize_vr_opacity,
    parse_vr_hud_voice_command,
)


class _SpyVRBackend(VROverlayBackend):
    name = "spy_vr"

    def __init__(self, hmd_model: str = "Quest 3"):
        self.hmd_model = hmd_model
        self.connected = False
        self.overlays = {}
        self.shown = set()
        self.alphas = {}
        self.transforms = {}

    def is_available(self) -> bool:
        return True

    def is_runtime_active(self) -> bool:
        return True

    def connect(self) -> bool:
        self.connected = True
        return True

    def disconnect(self) -> None:
        self.connected = False

    def poll_events(self) -> bool:
        return True

    def get_hmd_model_name(self) -> str:
        return self.hmd_model

    def get_hmd_pose(self):
        return [
            [1.0, 0.0, 0.0, 0.0],
            [0.0, 1.0, 0.0, 1.2],
            [0.0, 0.0, 1.0, 0.0],
        ]

    def ensure_overlay(self, key: str, name: str, sort_order: int = 100) -> bool:
        self.overlays[key] = name
        return True

    def show_overlay(self, key: str) -> None:
        self.shown.add(key)

    def hide_overlay(self, key: str) -> None:
        self.shown.discard(key)

    def set_overlay_rgba(self, key: str, rgba_bytes: bytes, width: int, height: int) -> None:
        pass

    def set_overlay_transform(self, key: str, anchor: str, mat_3x4, width_m: float, curvature: float = 0.0) -> None:
        self.transforms[key] = (anchor, mat_3x4, width_m, curvature)

    def set_overlay_alpha(self, key: str, alpha: float) -> None:
        self.alphas[key] = float(alpha)


class TestVRHudControlsAndPresets(unittest.TestCase):
    def setUp(self):
        os.environ["SOLENETH_TESTING"] = "1"

    def test_opacity_normalization_and_backend_propagation(self):
        self.assertEqual(normalize_vr_opacity(0.05), 0.20)
        self.assertEqual(normalize_vr_opacity(1.50), 1.00)
        self.assertEqual(normalize_vr_opacity(0.734), 0.73)

        cfg = sync_config_schema({"ui": {"vr_opacity": 0.1}})
        self.assertEqual(cfg["ui"]["vr_opacity"], 0.20)

        # OpenVR mock propagation
        ovr_backend = OpenVROverlayBackend(use_d3d11=False)
        ovr_backend._vr_overlay = MagicMock()
        ovr_backend._handles[VROverlayManager.HUD_KEY] = 77
        ovr_backend.set_overlay_alpha(VROverlayManager.HUD_KEY, 0.65)
        ovr_backend._vr_overlay.setOverlayAlpha.assert_called_once_with(77, 0.65)

        # OpenXR shared memory alpha propagation
        buf = bytearray(SOLENETH_XR_HEADER_SIZE + 64)
        shm = OpenXRLayerSharedMem(tagname="Local\\TestUnused")
        shm._mm = buf
        shm._hdr = SolenethVRSharedHeader.from_buffer(buf)
        shm._hdr.magic = SOLENETH_XR_SHM_MAGIC
        shm._hdr.layer_heartbeat_ms = 9999999999999
        oxr = OpenXROverlayBackend(shm=shm)
        oxr._connected = True
        oxr.ensure_overlay(VROverlayManager.HUD_KEY, "HUD")
        oxr.show_overlay(VROverlayManager.HUD_KEY)
        oxr.set_overlay_alpha(VROverlayManager.HUD_KEY, 0.55)
        self.assertAlmostEqual(shm._hdr.alpha, 0.55, places=3)

    def test_nudge_vr_hud_clamping_and_per_headset_game_isolation(self):
        persisted = []
        backend = _SpyVRBackend(hmd_model="Quest 3")
        mgr = VROverlayManager(
            backend=backend,
            hud_capture_fn=lambda: (bytes(16 * 16 * 4), 16, 16),
            on_persist=lambda p: persisted.append(p),
        )
        mgr.show_hud("normal")
        mgr.step_once(now=1.0)

        # Headset auto-detected on connect -> quest_3
        self.assertEqual(mgr.get_status()["headset_key"], "quest_3")

        # Nudge within bounds + test extreme clamping
        mgr.set_active_context(headset_name="Quest 3", game_id="elite_dangerous")
        res1 = mgr.nudge_vr_hud(dx=-0.04, dy=0.10, dz=0.05, d_scale=-0.10, d_opacity=-0.20, d_yaw=15.0)
        self.assertTrue(res1["success"])
        s1 = res1["settings"]
        self.assertAlmostEqual(s1["vr_x"], -0.04, places=2)
        self.assertAlmostEqual(s1["vr_opacity"], 0.75, places=2)
        self.assertEqual(s1["vr_yaw"], 15.0)

        mgr.step_once(now=1.2)
        self.assertAlmostEqual(backend.alphas[VROverlayManager.HUD_KEY], 0.75, places=2)

        # Clamp limits
        res_clamp = mgr.nudge_vr_hud(dx=-99.0, dy=99.0, dz=-99.0, d_scale=99.0, d_opacity=-5.0, d_yaw=500.0)
        sc = res_clamp["settings"]
        self.assertEqual(sc["vr_x"], -3.50)
        self.assertEqual(sc["vr_y"], 2.50)
        self.assertEqual(sc["vr_depth"], 0.30)
        self.assertEqual(sc["vr_scale"], 2.50)
        self.assertEqual(sc["vr_opacity"], 0.20)
        self.assertEqual(sc["vr_yaw"], 60.0)

        # Switching to MSFS on Quest 3 has independent default offsets
        mgr.set_active_context(headset_name="Quest 3", game_id="msfs")
        mgr.nudge_vr_hud(dx=0.25)
        self.assertAlmostEqual(mgr.get_transform_snapshot()["vr_x"], 0.25, places=2)

        # Switching to HP Reverb G2 for Elite Dangerous is isolated from Quest 3 Elite Dangerous
        mgr.set_active_context(headset_name="HP Reverb G2", game_id="elite_dangerous")
        self.assertEqual(mgr.get_transform_snapshot()["vr_x"], DEFAULT_VR_SETTINGS["vr_x"])

        # Switching back to Quest 3 + Elite Dangerous restores its saved calibrated slot
        mgr.set_active_context(headset_name="Quest 3", game_id="elite_dangerous")
        self.assertEqual(mgr.get_transform_snapshot()["vr_x"], -3.50)
        self.assertTrue(len(persisted) >= 3)
        mgr.destroy()

    def test_zero_latency_relative_voice_parser(self):
        # Position commands
        c1 = parse_vr_hud_voice_command("move HUD slightly left")
        self.assertEqual(c1["action"], "nudge")
        self.assertEqual(c1["deltas"], {"dx": -0.04})

        c2 = parse_vr_hud_voice_command("Hey Soleneth, move the HUD a lot right!")
        self.assertEqual(c2["action"], "nudge")
        self.assertEqual(c2["deltas"], {"dx": 0.22})

        c3 = parse_vr_hud_voice_command("push the HUD back")
        self.assertEqual(c3["deltas"], {"dz": 0.10})

        c4 = parse_vr_hud_voice_command("pull HUD slightly closer")
        self.assertEqual(c4["deltas"], {"dz": -0.04})

        # Scale & opacity
        c5 = parse_vr_hud_voice_command("scale down 10%")
        self.assertEqual(c5["action"], "nudge")
        self.assertEqual(c5["deltas"], {"d_scale": -0.10})

        c6 = parse_vr_hud_voice_command("make the HUD more transparent")
        self.assertLess(c6["deltas"]["d_opacity"], 0.0)

        c7 = parse_vr_hud_voice_command("make the HUD slightly brighter")
        self.assertGreater(c7["deltas"]["d_opacity"], 0.0)

        # Rotation
        c8 = parse_vr_hud_voice_command("tilt HUD slightly up")
        self.assertEqual(c8["deltas"], {"d_pitch": 3.0})

        # Reset & recenter safety net
        c9 = parse_vr_hud_voice_command("reset HUD")
        self.assertEqual(c9["action"], "reset")

        c10 = parse_vr_hud_voice_command("recenter HUD")
        self.assertEqual(c10["action"], "recenter")

        # Named presets
        c11 = parse_vr_hud_voice_command("Soleneth, switch VR HUD to Combat preset")
        self.assertEqual(c11["action"], "preset")
        self.assertEqual(c11["preset_name"], "combat")

        c12 = parse_vr_hud_voice_command("Docked mode")
        self.assertEqual(c12["action"], "preset")
        self.assertEqual(c12["preset_name"], "docked")

        # Non-HUD gameplay / chatter phrases must NOT be hijacked
        self.assertIsNone(parse_vr_hud_voice_command("move left"))
        self.assertIsNone(parse_vr_hud_voice_command("deploy hardpoints"))
        self.assertIsNone(parse_vr_hud_voice_command("what is the temperature outside"))

    def test_named_presets_and_telemetry_auto_switch_debounce(self):
        backend = _SpyVRBackend()
        mgr = VROverlayManager(backend=backend)
        presets = mgr.list_presets()
        self.assertIn("Combat", presets)
        self.assertIn("Exploration", presets)
        self.assertIn("Docked", presets)

        # Apply built-in Combat preset
        res_apply = mgr.apply_preset("Combat")
        self.assertTrue(res_apply["success"])
        self.assertEqual(res_apply["hud_mode"], "mini")
        self.assertAlmostEqual(mgr.get_transform_snapshot()["vr_opacity"], DEFAULT_VR_PRESETS["Combat"]["vr_opacity"])

        # Save custom preset, modify HUD, then reload custom preset
        mgr.nudge_vr_hud(dx=0.55)
        expected_x = round(DEFAULT_VR_PRESETS["Combat"]["vr_x"] + 0.55, 2)
        res_save = mgr.save_preset("Mining")
        self.assertTrue(res_save["success"])
        self.assertIn("Mining", mgr.list_presets())
        mgr.reset_defaults()
        self.assertEqual(mgr.get_transform_snapshot()["vr_x"], DEFAULT_VR_SETTINGS["vr_x"])
        self.assertTrue(mgr.apply_preset("Mining")["success"])
        self.assertAlmostEqual(mgr.get_transform_snapshot()["vr_x"], expected_x, places=2)
        self.assertTrue(mgr.delete_preset("Mining")["success"])
        self.assertNotIn("Mining", mgr.list_presets())

        # Telemetry trigger auto-switch: opt-in toggle + 3s debounce
        fake_clock = [100.0]
        auto_flag = {"enabled": False}
        fake_gm = MagicMock()
        fake_gm.get_input_mode.return_value = "spotter_only"
        fake_gm.get_vr_preset_auto_switch.side_effect = lambda gid: auto_flag["enabled"]
        switched = []

        te = GameTriggerEngine(
            game_manager=fake_gm,
            vr_preset_callback=lambda gid, p: (switched.append((gid, p)) or {"success": True}),
            vr_preset_debounce_sec=3.0,
            clock=lambda: fake_clock[0],
        )
        try:
            rule_combat = {"id": "r1", "action_type": "vr_hud_preset", "preset_name": "Combat"}
            rule_docked = {"id": "r2", "action_type": "vr_hud_preset", "preset_name": "Docked"}

            # Default OFF -> skipped
            r_off = te.execute_trigger_rule("elite_dangerous", rule_combat, is_test=False)
            self.assertEqual(r_off["status"], "skipped_auto_switch_disabled")
            self.assertEqual(switched, [])

            # Turn ON -> works even in spotter_only mode
            auto_flag["enabled"] = True
            r_on = te.execute_trigger_rule("elite_dangerous", rule_combat, is_test=False)
            self.assertEqual(r_on["status"], "executed")
            self.assertEqual(switched, [("elite_dangerous", "Combat")])

            # Rapid change 1.0s later -> debounced
            fake_clock[0] = 101.0
            r_deb = te.execute_trigger_rule("elite_dangerous", rule_docked, is_test=False)
            self.assertEqual(r_deb["status"], "debounced")
            self.assertEqual(len(switched), 1)

            # After 3.0s debounce window -> executes
            fake_clock[0] = 103.5
            r_ok = te.execute_trigger_rule("elite_dangerous", rule_docked, is_test=False)
            self.assertEqual(r_ok["status"], "executed")
            self.assertEqual(switched, [("elite_dangerous", "Combat"), ("elite_dangerous", "Docked")])
        finally:
            te.stop()
            mgr.destroy()

    def test_hotkey_vr_reset_fires_only_when_vr_active(self):
        triggered = []
        vr_state = {"active": False}
        hm = HotkeyManager(
            on_vr_hud_reset=lambda: triggered.append("reset"),
            is_vr_active=lambda: vr_state["active"],
            config_getter=lambda: {"ui": {"vr_reset_hotkey": "Ctrl+Alt+R", "vr_reset_hotkey_enabled": True}},
        )
        self.assertEqual(hm.vr_reset_vk, 0x52)
        self.assertEqual(hm.vr_reset_modifiers, ["Control", "Alt"])
        hm._running = True
        hm._check_modifiers = lambda mods=None: mods == ["Control", "Alt"]

        from core.hotkey_manager import KBDLLHOOKSTRUCT, WM_KEYDOWN, WM_KEYUP
        import time
        from unittest.mock import patch

        kb = KBDLLHOOKSTRUCT(vkCode=0x52)
        ptr = ctypes.addressof(kb)

        with patch.object(ctypes.windll.user32, "CallNextHookEx", return_value=0):
            # VR inactive -> hotkey does not fire
            hm._low_level_keyboard_proc(0, WM_KEYDOWN, ptr)
            hm._low_level_keyboard_proc(0, WM_KEYUP, ptr)
            time.sleep(0.05)
            self.assertEqual(triggered, [])

            # VR active -> hotkey fires
            vr_state["active"] = True
            hm._low_level_keyboard_proc(0, WM_KEYDOWN, ptr)
            hm._low_level_keyboard_proc(0, WM_KEYUP, ptr)
            time.sleep(0.05)
            self.assertEqual(triggered, ["reset"])

    def test_game_manager_vr_override_and_module_presets(self):
        with tempfile.TemporaryDirectory() as tmp:
            profiles_path = os.path.join(tmp, "game_profiles.json")
            games_dir = os.path.join(tmp, "games")
            gm = GameManager(profiles_path=profiles_path, games_dir=games_dir)

            gm.add_game(
                display_name="Elite Dangerous",
                process_name="EliteDangerous64.exe",
            )
            gm.add_game(
                display_name="Generic Sandbox",
                process_name="Sandbox.exe",
            )

            # Opt-in override defaults to False
            self.assertFalse(gm.get_vr_override_enabled("elite_dangerous"))
            self.assertFalse(gm.get_vr_override_enabled("generic_sandbox"))

            res_on = gm.set_vr_override_enabled("elite_dangerous", True)
            self.assertTrue(res_on["success"])
            self.assertTrue(gm.get_vr_override_enabled("elite_dangerous"))

            res_off = gm.set_vr_override_enabled("elite_dangerous", False)
            self.assertTrue(res_off["success"])
            self.assertFalse(gm.get_vr_override_enabled("elite_dangerous"))

            ed_vr = gm.get_module_vr_config("elite_dangerous")
            self.assertTrue(ed_vr["has_auto_switch_triggers"])
            self.assertEqual(
                set(ed_vr["default_vr_presets"].keys()),
                {"Combat", "Exploration", "Docked", "On Foot"},
            )
            self.assertEqual(ed_vr["default_vr_presets"]["On Foot"]["vr_anchor"], "wrist_left")

            gen_vr = gm.get_module_vr_config("generic_sandbox")
            self.assertFalse(gen_vr["has_auto_switch_triggers"])
            self.assertEqual(gen_vr["default_vr_presets"], {})

    def test_vr_manager_per_context_snapshot_save_reset_and_empty_seed_fallback(self):
        backend = _SpyVRBackend(hmd_model="Quest 3")
        mgr = VROverlayManager(backend=backend)
        try:
            # Non-trigger / non-module game with seed_presets={} gets clean Default preset only
            clean_presets = mgr.list_presets(headset_key="quest_3", game_id="msfs", seed_presets={})
            self.assertEqual(list(clean_presets.keys()), ["Default"])

            # Save custom profile for msfs and verify snapshot reflects it while default stays untouched
            saved = mgr.save_profile_for_context(
                "msfs",
                {
                    "vr_anchor": "wrist_left",
                    "vr_x": -0.22,
                    "vr_opacity": 0.72,
                    "vr_scale": 0.84,
                },
                headset_key="quest_3",
            )
            self.assertTrue(saved["success"])
            snap = mgr.get_profile_snapshot(headset_key="quest_3", game_id="msfs")
            self.assertEqual(snap["vr_anchor"], "wrist_left")
            self.assertAlmostEqual(snap["vr_x"], -0.22, places=2)
            self.assertAlmostEqual(snap["vr_opacity"], 0.72, places=2)

            # Default profile still uses cockpit anchor
            def_snap = mgr.get_profile_snapshot(headset_key="quest_3", game_id="default")
            self.assertEqual(def_snap["vr_anchor"], "cockpit")

            # Reset removes msfs override and restores fallback to global defaults
            reset_res = mgr.reset_profile_for_context("msfs", headset_key="quest_3")
            self.assertTrue(reset_res["success"])
            snap_after = mgr.get_profile_snapshot(headset_key="quest_3", game_id="msfs")
            self.assertEqual(snap_after["vr_anchor"], "cockpit")
        finally:
            mgr.destroy()

    def test_voice_command_on_foot_preset(self):
        cmd = parse_vr_hud_voice_command("switch VR HUD to On Foot mode")
        self.assertIsNotNone(cmd)
        self.assertEqual(cmd["action"], "preset")
        self.assertEqual(cmd["preset_name"].lower(), "on foot")


if __name__ == "__main__":
    unittest.main()
