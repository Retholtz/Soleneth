import ctypes
import math
import os
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock

from ui.vr_overlay_manager import (
    OpenVROverlayBackend,
    VROverlayBackend,
    VROverlayManager,
    compute_wrist_facing_metrics,
    is_wrist_overlay_facing_user,
)


def _pose_facing_backward_z_plus():
    """HMD at origin facing +Z (180 degrees opposite default -Z)."""
    return [
        [-1.0, 0.0, 0.0, 0.0],
        [0.0, 1.0, 0.0, 0.0],
        [0.0, 0.0, -1.0, 0.0],
    ]


def _pose_facing_forward_z_minus():
    """HMD at origin facing -Z (standard forward)."""
    return [
        [1.0, 0.0, 0.0, 0.0],
        [0.0, 1.0, 0.0, 0.0],
        [0.0, 0.0, 1.0, 0.0],
    ]


class _FakeRecenterVRBackend(VROverlayBackend):
    name = "fake_recenter"

    def __init__(self):
        self.connected = False
        self.alive = True
        self.overlays = {}
        self.shown = set()
        self.transforms = {}
        self.textures = {}
        self.hmd_pose = _pose_facing_backward_z_plus()
        self.controller_pose = None
        self.pending_recenter = None
        self.hmd_idle = False

    def is_available(self) -> bool:
        return True

    def is_runtime_active(self) -> bool:
        return True

    def connect(self) -> bool:
        self.connected = True
        return True

    def disconnect(self) -> None:
        self.connected = False
        self.shown.clear()
        self.overlays.clear()

    def poll_events(self) -> bool:
        return self.alive

    def consume_recenter_request(self):
        r = self.pending_recenter
        self.pending_recenter = None
        return r

    def is_hmd_idle(self) -> bool:
        return self.hmd_idle

    def get_hmd_pose(self):
        return self.hmd_pose

    def get_controller_pose(self, anchor: str):
        return self.controller_pose

    def ensure_overlay(self, key: str, name: str, sort_order: int = 100) -> bool:
        self.overlays[key] = (name, sort_order)
        return True

    def show_overlay(self, key: str) -> None:
        self.shown.add(key)

    def hide_overlay(self, key: str) -> None:
        self.shown.discard(key)

    def set_overlay_rgba(self, key: str, rgba_bytes: bytes, width: int, height: int) -> None:
        self.textures[key] = (len(rgba_bytes), width, height)

    def set_overlay_transform(self, key: str, anchor: str, mat_3x4, width_m: float, curvature: float = 0.0) -> None:
        self.transforms[key] = (anchor, mat_3x4, width_m, curvature)


class _FakeMat34:
    def __init__(self, mat):
        self.m = mat


class _FakePose:
    def __init__(self, valid=False, connected=True, mat=None):
        self.bPoseIsValid = valid
        self.bDeviceIsConnected = connected
        self.mDeviceToAbsoluteTracking = _FakeMat34(mat or _pose_facing_forward_z_minus())


class _FakePoseArrayFactory:
    def __init__(self, count):
        self._count = count

    def __mul__(self, other):
        return self

    def __call__(self):
        return [_FakePose() for _ in range(self._count)]


class _FakeVREvent:
    def __init__(self):
        self.eventType = 0
        self.trackedDeviceIndex = 0


class _FakeHmdMatrix34:
    def __init__(self):
        self.m = [[0.0] * 4 for _ in range(3)]


def _make_fake_openvr():
    return SimpleNamespace(
        VREvent_t=_FakeVREvent,
        VREvent_Quit=700,
        VREvent_SeatedZeroPoseReset=801,
        VREvent_StandingZeroPoseReset=802,
        VREvent_TrackedDeviceUserInteractionStarted=803,
        k_unTrackedDeviceIndex_Hmd=0,
        k_unTrackedDeviceIndexInvalid=0xFFFFFFFF,
        k_unMaxTrackedDeviceCount=8,
        TrackingUniverseSeated=0,
        TrackedControllerRole_LeftHand=1,
        TrackedControllerRole_RightHand=2,
        TrackedDeviceClass_HMD=1,
        TrackedDeviceClass_Controller=2,
        Prop_ControllerRoleHint_Int32=3001,
        k_EDeviceActivityLevel_Idle=1,
        k_EDeviceActivityLevel_Idle_Timeout=2,
        k_EDeviceActivityLevel_Standby=3,
        k_EDeviceActivityLevel_UserInteraction=4,
        TrackedDevicePose_t=_FakePoseArrayFactory(8),
        HmdMatrix34_t=_FakeHmdMatrix34,
    )


class TestVRRecenterAndWristFixes(unittest.TestCase):
    def setUp(self):
        os.environ["SOLENETH_TESTING"] = "1"

    def test_openvr_poll_events_triggers_recenter_and_updates_cockpit_hud(self):
        fake_ov = _make_fake_openvr()
        backend = OpenVROverlayBackend(use_d3d11=False)
        backend._openvr = fake_ov

        for event_type, expected_reason in (
            (fake_ov.VREvent_SeatedZeroPoseReset, "steamvr_zero_pose_reset"),
            (fake_ov.VREvent_StandingZeroPoseReset, "steamvr_zero_pose_reset"),
            (fake_ov.VREvent_TrackedDeviceUserInteractionStarted, "hmd_worn_started"),
        ):
            queued = [(event_type, 0)]

            def _poll(ev, q=queued):
                if q:
                    et, idx = q.pop(0)
                    ev.eventType = et
                    ev.trackedDeviceIndex = idx
                    return True
                return False

            backend._vr_sys = MagicMock()
            backend._vr_sys.pollNextEvent.side_effect = _poll
            self.assertTrue(backend.poll_events())
            self.assertEqual(backend.consume_recenter_request(), expected_reason)
            self.assertIsNone(backend.consume_recenter_request())

        # Manager latches initial desk-backward (+Z) pose, then recenter event snaps to forward (-Z)
        mgr_backend = _FakeRecenterVRBackend()
        mgr = VROverlayManager(
            backend=mgr_backend,
            hud_capture_fn=lambda: (bytes(400 * 160 * 4), 400, 160),
        )
        mgr.configure_hud(enabled=True, mode="normal", anchor="cockpit", offset_x=0.0, offset_y=-0.12, depth_m=1.25)
        mgr.show_hud(mode="normal")
        mgr.step_once(now=1.0)
        _, mat1, _, _ = mgr_backend.transforms[VROverlayManager.HUD_KEY]
        self.assertGreater(mat1[2][3], 0.5)  # Behind forward user (+Z) because desk was backward

        # User puts HMD on facing forward (-Z) and SteamVR emits zero-pose / interaction event
        mgr_backend.hmd_pose = _pose_facing_forward_z_minus()
        mgr_backend.pending_recenter = "steamvr_zero_pose_reset"
        mgr.step_once(now=1.2)
        _, mat2, _, _ = mgr_backend.transforms[VROverlayManager.HUD_KEY]
        self.assertLess(mat2[2][3], -0.5)  # Now placed in front (-Z)
        status = mgr.get_status()
        self.assertEqual(status["last_recenter_reason"], "steamvr_zero_pose_reset")
        self.assertEqual(status["cockpit_recenter_pose"]["yaw_deg"], 0.0)
        mgr.destroy()

    def test_hmd_idle_to_active_transition_recenters_cockpit_and_disconnect_clears_pose(self):
        mgr_backend = _FakeRecenterVRBackend()
        mgr_backend.hmd_idle = True
        mgr_backend.hmd_pose = _pose_facing_backward_z_plus()

        mgr = VROverlayManager(
            backend=mgr_backend,
            hud_capture_fn=lambda: (bytes(400 * 160 * 4), 400, 160),
        )
        mgr.configure_hud(enabled=True, mode="normal", anchor="cockpit", depth_m=1.25)
        mgr.show_hud(mode="normal")
        mgr.step_once(now=1.0)
        _, mat1, _, _ = mgr_backend.transforms[VROverlayManager.HUD_KEY]
        self.assertGreater(mat1[2][3], 0.5)

        # User picks up HMD and puts it on -> idle transitions True -> False
        mgr_backend.hmd_idle = False
        mgr_backend.hmd_pose = _pose_facing_forward_z_minus()
        mgr.step_once(now=1.2)
        _, mat2, _, _ = mgr_backend.transforms[VROverlayManager.HUD_KEY]
        self.assertLess(mat2[2][3], -0.5)
        self.assertEqual(mgr.get_status()["last_recenter_reason"], "hmd_idle_to_active")

        # Disconnect clears recenter poses
        mgr_backend.alive = False
        mgr.step_once(now=1.4)
        self.assertIsNone(mgr._hud_recenter_pose)
        self.assertIsNone(mgr._dot_recenter_pose)
        self.assertEqual(mgr.get_status()["last_recenter_reason"], "disconnected")
        mgr.destroy()

    def test_openvr_controller_scan_fallback_when_role_invalid(self):
        fake_ov = _make_fake_openvr()
        backend = OpenVROverlayBackend(use_d3d11=False)
        backend._openvr = fake_ov

        poses = [_FakePose() for _ in range(8)]
        poses[3] = _FakePose(
            valid=True,
            connected=True,
            mat=[
                [1.0, 0.0, 0.0, -0.25],
                [0.0, 1.0, 0.0, -0.10],
                [0.0, 0.0, 1.0, -0.45],
            ],
        )

        vr_sys = MagicMock()
        vr_sys.getTrackedDeviceIndexForControllerRole.return_value = fake_ov.k_unTrackedDeviceIndexInvalid
        vr_sys.getDeviceToAbsoluteTrackingPose.return_value = poses
        vr_sys.getTrackedDeviceClass.side_effect = (
            lambda idx: fake_ov.TrackedDeviceClass_Controller if idx == 3 else fake_ov.TrackedDeviceClass_HMD
        )
        vr_sys.getInt32TrackedDeviceProperty.return_value = 0
        backend._vr_sys = vr_sys

        pose = backend.get_controller_pose("wrist_left")
        self.assertIsNotNone(pose)
        self.assertAlmostEqual(pose[0][3], -0.25, places=4)
        self.assertAlmostEqual(pose[2][3], -0.45, places=4)
        self.assertIn("scan_fallback", backend.get_diagnostics()["controller_diag"]["wrist_left"])

    def test_openvr_set_overlay_transform_wrist_without_controller_places_in_front_of_hmd(self):
        fake_ov = _make_fake_openvr()
        backend = OpenVROverlayBackend(use_d3d11=False)
        backend._openvr = fake_ov
        backend._vr_sys = MagicMock()
        backend._vr_sys.getTrackedDeviceIndexForControllerRole.return_value = fake_ov.k_unTrackedDeviceIndexInvalid
        backend._vr_sys.getTrackedDeviceClass.return_value = fake_ov.TrackedDeviceClass_HMD
        backend._vr_overlay = MagicMock()
        backend._handles[VROverlayManager.HUD_KEY] = 42

        wrist_local_behind = [
            [1.0, 0.0, 0.0, 0.09],
            [0.0, 1.0, 0.0, 0.05],
            [0.0, 0.0, 1.0, 0.08],
        ]
        backend.set_overlay_transform(VROverlayManager.HUD_KEY, "wrist_left", wrist_local_behind, 0.24)

        backend._vr_overlay.setOverlayTransformTrackedDeviceRelative.assert_called_once()
        _, dev_idx, hmd_mat = backend._vr_overlay.setOverlayTransformTrackedDeviceRelative.call_args[0]
        self.assertEqual(dev_idx, fake_ov.k_unTrackedDeviceIndex_Hmd)
        self.assertLess(hmd_mat.m[2][3], -0.5)

    def test_wrist_mode_missing_controller_smoothing_fallback_and_auto_hide_diagnostics(self):
        mgr_backend = _FakeRecenterVRBackend()
        mgr_backend.hmd_pose = _pose_facing_forward_z_minus()
        mgr_backend.controller_pose = None

        mgr = VROverlayManager(
            backend=mgr_backend,
            hud_capture_fn=lambda: (bytes(400 * 160 * 4), 400, 160),
        )

        # Auto-hide ON + no controller -> hidden with clear diagnostic status
        mgr.configure_hud(
            enabled=True,
            mode="normal",
            anchor="wrist_left",
            wrist_auto_hide=True,
            wrist_smoothing=0.60,
        )
        mgr.show_hud(mode="normal")
        mgr.step_once(now=1.0)
        self.assertNotIn(VROverlayManager.HUD_KEY, mgr_backend.shown)
        st = mgr.get_status()
        self.assertFalse(st["wrist_controller_tracked"])
        self.assertEqual(st["wrist_status_reason"], "no_controller_pose")

        # Auto-hide OFF + smoothing > 0 + no controller -> visible in front of HMD (z < 0)
        mgr.configure_hud(wrist_auto_hide=False, wrist_smoothing=0.60, depth_m=1.25)
        mgr.step_once(now=1.2)
        self.assertIn(VROverlayManager.HUD_KEY, mgr_backend.shown)
        anc, mat, _, _ = mgr_backend.transforms[VROverlayManager.HUD_KEY]
        self.assertEqual(anc, "hmd")
        self.assertLess(mat[2][3], -0.5)
        self.assertEqual(mgr.get_status()["wrist_status_reason"], "fallback_no_controller")
        mgr.destroy()

    def test_wrist_facing_thresholds_accept_reverb_wmr_angles_and_reject_dropped(self):
        hmd = _pose_facing_forward_z_minus()
        local_ov = _pose_facing_forward_z_minus()

        # Tilted ~68 deg off eye vector -> cos(68 deg) ~= 0.375 (fails old 0.50, passes new 0.32)
        theta = math.radians(68.0)
        ctrl_moderate_tilt = [
            [math.cos(theta), 0.0, math.sin(theta), 0.0],
            [0.0, 1.0, 0.0, -0.08],
            [-math.sin(theta), 0.0, math.cos(theta), -0.40],
        ]
        metrics = compute_wrist_facing_metrics(hmd, ctrl_moderate_tilt, local_ov)
        self.assertIsNotNone(metrics)
        self.assertGreater(metrics[0], 0.32)
        self.assertLess(metrics[0], 0.50)
        self.assertTrue(is_wrist_overlay_facing_user(hmd, ctrl_moderate_tilt, local_ov, currently_visible=False))

        # Hysteresis hold band: tilted ~77 deg -> cos(77 deg) ~= 0.225 (stays visible once open, won't open cold)
        theta_hold = math.radians(77.0)
        ctrl_hold = [
            [math.cos(theta_hold), 0.0, math.sin(theta_hold), 0.0],
            [0.0, 1.0, 0.0, -0.08],
            [-math.sin(theta_hold), 0.0, math.cos(theta_hold), -0.40],
        ]
        self.assertFalse(is_wrist_overlay_facing_user(hmd, ctrl_hold, local_ov, currently_visible=False))
        self.assertTrue(is_wrist_overlay_facing_user(hmd, ctrl_hold, local_ov, currently_visible=True))

        # Dropped wrist at side -> rejected in both states
        ctrl_dropped = [
            [1.0, 0.0, 0.0, -0.30],
            [0.0, -1.0, 0.0, -0.60],
            [0.0, 0.0, -1.0, -0.15],
        ]
        self.assertFalse(is_wrist_overlay_facing_user(hmd, ctrl_dropped, local_ov, currently_visible=False))
        self.assertFalse(is_wrist_overlay_facing_user(hmd, ctrl_dropped, local_ov, currently_visible=True))


if __name__ == "__main__":
    unittest.main()
