"""
ui/vr_overlay_manager.py - Pluggable VR Overlay Manager (Dot + Mini/Normal/Max HUD).

Provides a runtime-agnostic `VROverlayBackend` interface and a native
`OpenVROverlayBackend` (SteamVR `IVROverlay`) that manages BOTH:
  - Soleneth's Status Dot (`soleneth.desktop.status_dot`) using safe-FOV corner math
  - Soleneth's Floating HUD (`soleneth.desktop.hud_panel`, Mini / Normal / Max) by
    capturing the live WebView2 overlay window into a curved 3D VR quad

Because the compositor backend is abstracted behind `VROverlayBackend`, Phase 3
(OpenXR `XR_EXTX_overlay` / OpenXR API Layer) can plug directly into this same
manager without duplicating any 3D math, capture, or HUD lifecycle logic.
"""

from __future__ import annotations

import copy
import math
import os
import re
import sys
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

from core.logger import get_logger
from ui.dot_overlay import (
    normalize_dot_position,
    normalize_dot_size,
    resolve_status_bucket,
    resolve_status_color,
    sanitize_hud_colors,
)
from ui.vr_dot_overlay import (
    DEFAULT_FOV_TANGENTS,
    VALID_VR_DOT_ANCHORS,
    _build_billboard_matrix34,
    compute_safe_fov_tangents,
    is_openvr_available,
    is_steamvr_running,
    normalize_vr_dot_anchor,
    normalize_vr_dot_depth,
    normalize_vr_dot_inset,
    normalize_vr_dot_scale,
    normalize_vr_dot_x,
    normalize_vr_dot_y,
    render_dot_rgba,
    resolve_vr_dot_transform,
)

logger = get_logger("VROverlayManager")

VALID_VR_HUD_ANCHORS = VALID_VR_DOT_ANCHORS  # ("hmd", "cockpit", "wrist_left", "wrist_right")

# Unified default VR overlay settings (shared across Dot, Mini, Normal, and Max)
DEFAULT_VR_SETTINGS: Dict[str, Any] = {
    "vr_enabled": True,
    "vr_anchor": "cockpit",
    "vr_x": 0.0,
    "vr_y": -0.12,
    "vr_depth": 1.25,
    "vr_scale": 1.00,
    "vr_opacity": 0.95,
    "vr_curvature": 0.12,
    "vr_yaw": 0.0,
    "vr_pitch": 0.0,
    "vr_roll": 0.0,
    "vr_wrist_auto_hide": True,
    "vr_wrist_smoothing": 0.60,
    "vr_hmd_smoothing": 0.60,
    "vr_runtime": "auto",
}

DEFAULT_VR_PRESETS: Dict[str, Dict[str, Any]] = {
    "Combat": {
        "name": "Combat",
        "hud_mode": "mini",
        "vr_anchor": "cockpit",
        "vr_x": 0.32,
        "vr_y": -0.26,
        "vr_depth": 1.45,
        "vr_scale": 0.80,
        "vr_opacity": 0.72,
        "vr_curvature": 0.08,
        "vr_yaw": -12.0,
        "vr_pitch": 5.0,
        "vr_roll": 0.0,
        "builtin": True,
    },
    "Exploration": {
        "name": "Exploration",
        "hud_mode": "normal",
        "vr_anchor": "cockpit",
        "vr_x": 0.0,
        "vr_y": -0.14,
        "vr_depth": 1.30,
        "vr_scale": 1.00,
        "vr_opacity": 0.92,
        "vr_curvature": 0.12,
        "vr_yaw": 0.0,
        "vr_pitch": 0.0,
        "vr_roll": 0.0,
        "builtin": True,
    },
    "Docked": {
        "name": "Docked",
        "hud_mode": "max",
        "vr_anchor": "cockpit",
        "vr_x": 0.0,
        "vr_y": -0.06,
        "vr_depth": 1.05,
        "vr_scale": 1.20,
        "vr_opacity": 0.98,
        "vr_curvature": 0.16,
        "vr_yaw": 0.0,
        "vr_pitch": 0.0,
        "vr_roll": 0.0,
        "builtin": True,
    },
}

# Base physical quad width (meters) at depth = 1.35 m and vr_hud_scale = 1.0
_HUD_BASE_WIDTH_M: Dict[str, float] = {
    "mini": 0.34,
    "normal": 0.62,
    "max": 0.78,
    "media": 0.82,
}


def normalize_vr_hud_anchor(anchor: Any) -> str:
    """Normalizes VR HUD anchor mode (defaults to 'cockpit' for comfortable reading)."""
    if anchor is None or str(anchor).strip() == "":
        return "cockpit"
    return normalize_vr_dot_anchor(anchor)


def normalize_vr_hud_depth(depth_m: Any) -> float:
    """Clamps VR HUD focal depth in meters to [0.30, 5.00] (default 1.35 m)."""
    try:
        val = float(depth_m)
    except (TypeError, ValueError):
        val = 1.35
    return round(max(0.30, min(5.00, val)), 2)


def normalize_vr_hud_scale(scale: Any) -> float:
    """Clamps VR HUD scale multiplier to [0.40, 2.50] (default 1.00)."""
    try:
        val = float(scale)
    except (TypeError, ValueError):
        val = 1.00
    return round(max(0.40, min(2.50, val)), 2)


def normalize_vr_hud_offset_x(offset_x: Any) -> float:
    """Clamps VR HUD horizontal offset in meters to [-3.50, 3.50] (default 0.00 m)."""
    try:
        val = float(offset_x)
    except (TypeError, ValueError):
        val = 0.0
    return round(max(-3.50, min(3.50, val)), 2)


def normalize_vr_hud_offset_y(offset_y: Any) -> float:
    """Clamps VR HUD vertical offset in meters to [-2.50, 2.50] (default -0.18 m)."""
    try:
        val = float(offset_y)
    except (TypeError, ValueError):
        val = -0.18
    return round(max(-2.50, min(2.50, val)), 2)


def normalize_vr_hud_curvature(curvature: Any) -> float:
    """Clamps VR HUD ergonomic quad curvature to [0.00, 0.50] (default 0.12)."""
    try:
        val = float(curvature)
    except (TypeError, ValueError):
        val = 0.12
    return round(max(0.0, min(0.50, val)), 2)


def normalize_vr_yaw(deg: Any) -> float:
    """Clamps VR overlay yaw (turn left/right) in degrees to [-60.0, 60.0] (default 0.0)."""
    try:
        val = float(deg)
    except (TypeError, ValueError):
        val = 0.0
    return round(max(-60.0, min(60.0, val)), 1)


def normalize_vr_pitch(deg: Any) -> float:
    """Clamps VR overlay pitch (tilt down/up) in degrees to [-45.0, 45.0] (default 0.0)."""
    try:
        val = float(deg)
    except (TypeError, ValueError):
        val = 0.0
    return round(max(-45.0, min(45.0, val)), 1)


def normalize_vr_roll(deg: Any) -> float:
    """Clamps VR overlay roll (bank/level left/right) in degrees to [-45.0, 45.0] (default 0.0)."""
    try:
        val = float(deg)
    except (TypeError, ValueError):
        val = 0.0
    return round(max(-45.0, min(45.0, val)), 1)


def normalize_vr_wrist_smoothing(val: Any) -> float:
    """Clamps VR wrist tremor stabilization factor to [0.00, 0.95] (default 0.60)."""
    try:
        v = float(val)
    except (TypeError, ValueError):
        v = 0.60
    return round(max(0.0, min(0.95, v)), 2)


def normalize_vr_hmd_smoothing(val: Any) -> float:
    """Clamps VR HMD-locked head tremor stabilization factor to [0.00, 0.95] (default 0.60)."""
    try:
        v = float(val)
    except (TypeError, ValueError):
        v = 0.60
    return round(max(0.0, min(0.95, v)), 2)


def normalize_vr_opacity(val: Any) -> float:
    """Clamps VR overlay opacity (alpha) to [0.20, 1.00] (default 0.95)."""
    try:
        v = float(val)
    except (TypeError, ValueError):
        v = 0.95
    return round(max(0.20, min(1.00, v)), 2)


def normalize_headset_key(raw: Any) -> str:
    """Normalizes an HMD model string into a safe profile key (fallback 'default_hmd')."""
    s = re.sub(r"[^a-z0-9]+", "_", str(raw or "").strip().lower()).strip("_")
    if not s or s in ("none", "unknown", "default"):
        return "default_hmd"
    return s


def normalize_game_slot(game_id: Any) -> str:
    """Normalizes a game_id into a safe per-game VR profile slot (fallback 'default')."""
    s = re.sub(r"[^a-z0-9_]+", "_", str(game_id or "").strip().lower()).strip("_")
    return s or "default"


def _mat33_to_quat(m: List[List[float]]) -> Tuple[float, float, float, float]:
    """Converts upper-left 3x3 rotation matrix of a 3x4 affine matrix to unit quaternion (w, x, y, z)."""
    m00, m01, m02 = m[0][0], m[0][1], m[0][2]
    m10, m11, m12 = m[1][0], m[1][1], m[1][2]
    m20, m21, m22 = m[2][0], m[2][1], m[2][2]
    tr = m00 + m11 + m22
    if tr > 0.0:
        s = math.sqrt(tr + 1.0) * 2.0
        w = 0.25 * s
        x = (m21 - m12) / s
        y = (m02 - m20) / s
        z = (m10 - m01) / s
    elif m00 > m11 and m00 > m22:
        s = math.sqrt(max(1e-12, 1.0 + m00 - m11 - m22)) * 2.0
        w = (m21 - m12) / s
        x = 0.25 * s
        y = (m01 + m10) / s
        z = (m02 + m20) / s
    elif m11 > m22:
        s = math.sqrt(max(1e-12, 1.0 + m11 - m00 - m22)) * 2.0
        w = (m02 - m20) / s
        x = (m01 + m10) / s
        y = 0.25 * s
        z = (m12 + m21) / s
    else:
        s = math.sqrt(max(1e-12, 1.0 + m22 - m00 - m11)) * 2.0
        w = (m10 - m01) / s
        x = (m02 + m20) / s
        y = (m12 + m21) / s
        z = 0.25 * s
    norm = math.sqrt(w * w + x * x + y * y + z * z)
    if norm < 1e-8:
        return (1.0, 0.0, 0.0, 0.0)
    return (w / norm, x / norm, y / norm, z / norm)


def _quat_to_mat33(q: Tuple[float, float, float, float]) -> List[List[float]]:
    w, x, y, z = q
    return [
        [1.0 - 2.0 * (y * y + z * z), 2.0 * (x * y - z * w), 2.0 * (x * z + y * w)],
        [2.0 * (x * y + z * w), 1.0 - 2.0 * (x * x + z * z), 2.0 * (y * z - x * w)],
        [2.0 * (x * z - y * w), 2.0 * (y * z + x * w), 1.0 - 2.0 * (x * x + y * y)],
    ]


def _quat_slerp(
    q1: Tuple[float, float, float, float],
    q2: Tuple[float, float, float, float],
    t: float,
) -> Tuple[float, float, float, float]:
    t = max(0.0, min(1.0, float(t)))
    dot = q1[0] * q2[0] + q1[1] * q2[1] + q1[2] * q2[2] + q1[3] * q2[3]
    if dot < 0.0:
        q2 = (-q2[0], -q2[1], -q2[2], -q2[3])
        dot = -dot
    if dot > 0.9995:
        res = tuple(q1[i] + t * (q2[i] - q1[i]) for i in range(4))
    else:
        theta_0 = math.acos(max(-1.0, min(1.0, dot)))
        sin_0 = math.sin(theta_0)
        s1 = math.sin((1.0 - t) * theta_0) / sin_0
        s2 = math.sin(t * theta_0) / sin_0
        res = tuple(s1 * q1[i] + s2 * q2[i] for i in range(4))
    norm = math.sqrt(sum(c * c for c in res))
    if norm < 1e-8:
        return (1.0, 0.0, 0.0, 0.0)
    return (res[0] / norm, res[1] / norm, res[2] / norm, res[3] / norm)


def smooth_matrix34(
    prev_mat: Optional[List[List[float]]],
    target_mat: List[List[float]],
    smoothing: float = 0.60,
    dt: float = 0.016,
) -> List[List[float]]:
    """
    Applies tremor-stabilizing position LERP + quaternion SLERP with a subtle
    micro-jitter deadzone from `prev_mat` toward `target_mat`.
    - `smoothing == 0.0`: instant 1:1 tracking (no smoothing).
    - `smoothing == 0.60`: absorbs minor hand tremor while following deliberate motion smoothly.
    - `smoothing == 0.95`: heavy stabilization for rock-steady reading.
    """
    s = normalize_vr_wrist_smoothing(smoothing)
    if prev_mat is None or s <= 0.0:
        return [list(row) for row in target_mat]

    dt_clamped = max(0.004, min(0.15, float(dt)))
    # Base time constant scales smoothly from ~0.02s (light) to ~0.35s (heavy)
    tau = 0.015 + (s ** 1.6) * 0.34
    base_alpha = 1.0 - math.exp(-dt_clamped / tau)

    # Micro-tremor deadzone: damp tiny <4mm / <2deg jitters even more strongly
    dx = target_mat[0][3] - prev_mat[0][3]
    dy = target_mat[1][3] - prev_mat[1][3]
    dz = target_mat[2][3] - prev_mat[2][3]
    pos_delta = math.sqrt(dx * dx + dy * dy + dz * dz)
    pos_deadzone = 0.004 * s
    pos_alpha = base_alpha * (0.18 if pos_delta < pos_deadzone else 1.0)

    q_prev = _mat33_to_quat(prev_mat)
    q_targ = _mat33_to_quat(target_mat)
    dot = abs(q_prev[0] * q_targ[0] + q_prev[1] * q_targ[1] + q_prev[2] * q_targ[2] + q_prev[3] * q_targ[3])
    ang_deg = math.degrees(2.0 * math.acos(max(-1.0, min(1.0, dot))))
    rot_deadzone = 2.2 * s
    rot_alpha = base_alpha * (0.15 if ang_deg < rot_deadzone else 1.0)

    q_out = _quat_slerp(q_prev, q_targ, rot_alpha)
    r33 = _quat_to_mat33(q_out)
    return [
        [r33[0][0], r33[0][1], r33[0][2], prev_mat[0][3] + pos_alpha * dx],
        [r33[1][0], r33[1][1], r33[1][2], prev_mat[1][3] + pos_alpha * dy],
        [r33[2][0], r33[2][1], r33[2][2], prev_mat[2][3] + pos_alpha * dz],
    ]


def _apply_euler_rad(
    mat_3x4: List[List[float]],
    yaw_rad: float = 0.0,
    pitch_rad: float = 0.0,
    roll_rad: float = 0.0,
) -> List[List[float]]:
    """Internal helper applying unclamped local intrinsic Yaw (Y), Pitch (X), Roll (Z) radians."""
    if abs(yaw_rad) < 1e-7 and abs(pitch_rad) < 1e-7 and abs(roll_rad) < 1e-7:
        return [list(row) for row in mat_3x4]

    cy, sy = math.cos(yaw_rad), math.sin(yaw_rad)
    cp, sp = math.cos(pitch_rad), math.sin(pitch_rad)
    cr, sr = math.cos(roll_rad), math.sin(roll_rad)

    ry = [[cy, 0.0, sy, 0.0], [0.0, 1.0, 0.0, 0.0], [-sy, 0.0, cy, 0.0]]
    rx = [[1.0, 0.0, 0.0, 0.0], [0.0, cp, -sp, 0.0], [0.0, sp, cp, 0.0]]
    rz = [[cr, -sr, 0.0, 0.0], [sr, cr, 0.0, 0.0], [0.0, 0.0, 1.0, 0.0]]
    rot = _mat34_mul(_mat34_mul(ry, rx), rz)
    return _mat34_mul(mat_3x4, rot)


def apply_local_euler_deg(
    mat_3x4: List[List[float]],
    yaw_deg: float = 0.0,
    pitch_deg: float = 0.0,
    roll_deg: float = 0.0,
) -> List[List[float]]:
    """
    Applies local intrinsic Yaw (Y), Pitch (X), and Roll (Z) rotation in degrees
    around the overlay's own center without altering its 3D translation.
    """
    return _apply_euler_rad(
        mat_3x4,
        yaw_rad=math.radians(normalize_vr_yaw(yaw_deg)),
        pitch_rad=math.radians(normalize_vr_pitch(pitch_deg)),
        roll_rad=math.radians(normalize_vr_roll(roll_deg)),
    )


def _summarize_pose(pose: Optional[List[List[float]]]) -> Optional[Dict[str, Any]]:
    """Extracts a compact [x, y, z] position and horizontal yaw (degrees) from a 3x4 pose matrix."""
    if pose is None:
        return None
    try:
        pos = [round(float(pose[0][3]), 3), round(float(pose[1][3]), 3), round(float(pose[2][3]), 3)]
        fwd_x = -float(pose[0][2])
        fwd_z = -float(pose[2][2])
        yaw_deg = round(math.degrees(math.atan2(-fwd_x, -fwd_z)), 1)
        return {"pos": pos, "yaw_deg": yaw_deg}
    except Exception:
        return None


def compute_wrist_facing_metrics(
    hmd_pose: Optional[List[List[float]]],
    controller_pose: Optional[List[List[float]]],
    local_overlay_mat: List[List[float]],
) -> Optional[Tuple[float, float]]:
    """
    Computes `(facing_dot, gaze_dot)` between a wrist-docked overlay and the HMD eyes.
    Returns None if either pose is missing or degenerate.
    """
    if hmd_pose is None or controller_pose is None or local_overlay_mat is None:
        return None
    try:
        world_ov = _mat34_mul(controller_pose, local_overlay_mat)
        ox, oy, oz = float(world_ov[0][3]), float(world_ov[1][3]), float(world_ov[2][3])
        nx, ny, nz = float(world_ov[0][2]), float(world_ov[1][2]), float(world_ov[2][2])
        n_len = math.sqrt(nx * nx + ny * ny + nz * nz)
        if n_len < 1e-6:
            return None
        nx, ny, nz = nx / n_len, ny / n_len, nz / n_len

        hx, hy, hz = float(hmd_pose[0][3]), float(hmd_pose[1][3]), float(hmd_pose[2][3])
        # HMD forward is local -Z
        fx, fy, fz = -float(hmd_pose[0][2]), -float(hmd_pose[1][2]), -float(hmd_pose[2][2])
        f_len = math.sqrt(fx * fx + fy * fy + fz * fz)
        if f_len < 1e-6:
            return None
        fx, fy, fz = fx / f_len, fy / f_len, fz / f_len

        # Vector from overlay to eyes
        vx, vy, vz = hx - ox, hy - oy, hz - oz
        dist = math.sqrt(vx * vx + vy * vy + vz * vz)
        if dist < 1e-4:
            return (1.0, 1.0)
        vx, vy, vz = vx / dist, vy / dist, vz / dist

        facing_dot = nx * vx + ny * vy + nz * vz
        gaze_dot = fx * (-vx) + fy * (-vy) + fz * (-vz)
        return (facing_dot, gaze_dot)
    except Exception:
        return None


def is_wrist_overlay_facing_user(
    hmd_pose: Optional[List[List[float]]],
    controller_pose: Optional[List[List[float]]],
    local_overlay_mat: List[List[float]],
    currently_visible: bool = False,
) -> bool:
    """
    Determines whether a wrist-docked overlay is turned palm-up / facing the user's
    eyes so the HUD automatically appears when glancing at your wrist and hides
    when your arm/wrist drops down. Uses hysteresis to prevent edge flicker.
    """
    metrics = compute_wrist_facing_metrics(hmd_pose, controller_pose, local_overlay_mat)
    if metrics is None:
        return False
    facing_dot, gaze_dot = metrics
    if currently_visible:
        return facing_dot >= 0.18 and gaze_dot >= 0.20
    return facing_dot >= 0.32 and gaze_dot >= 0.30


def _mat34_mul(a: List[List[float]], b: List[List[float]]) -> List[List[float]]:
    """Multiplies two 3x4 affine transform matrices (treating each as 4x4 with bottom row [0,0,0,1])."""
    out = [[0.0] * 4 for _ in range(3)]
    for r in range(3):
        for c in range(3):
            out[r][c] = a[r][0] * b[0][c] + a[r][1] * b[1][c] + a[r][2] * b[2][c]
        out[r][3] = a[r][0] * b[0][3] + a[r][1] * b[1][3] + a[r][2] * b[2][3] + a[r][3]
    return out


def _build_yaw_aligned_origin(hmd_pose: List[List[float]]) -> List[List[float]]:
    """
    Extracts the HMD's position and horizontal yaw (keeping the HUD perfectly
    level with the horizon even if the user tilts their head when recentering).
    """
    hx, hy, hz = float(hmd_pose[0][3]), float(hmd_pose[1][3]), float(hmd_pose[2][3])
    # HMD local forward is -Z -> column 2 negated
    fwd_x = -float(hmd_pose[0][2])
    fwd_z = -float(hmd_pose[2][2])
    horiz_len = math.hypot(fwd_x, fwd_z)
    if horiz_len < 1e-6:
        fwd_x, fwd_z = 0.0, -1.0
    else:
        fwd_x /= horiz_len
        fwd_z /= horiz_len
    # Local +Z points opposite to forward; local +X = world_up x local_Z
    zx, zz = -fwd_x, -fwd_z
    xx, xz = zz, -zx  # (0,1,0) x (zx, 0, zz) = (zz, 0, -zx)
    return [
        [xx, 0.0, zx, hx],
        [0.0, 1.0, 0.0, hy],
        [xz, 0.0, zz, hz],
    ]


def resolve_vr_hud_transform(
    anchor: str = "cockpit",
    depth_m: float = 1.35,
    offset_x: float = 0.0,
    offset_y: float = -0.18,
    hud_mode: str = "normal",
    vr_scale: float = 1.00,
    recenter_pose: Optional[List[List[float]]] = None,
    yaw_deg: float = 0.0,
    pitch_deg: float = 0.0,
    roll_deg: float = 0.0,
) -> Tuple[List[List[float]], float]:
    """
    Computes `(matrix_3x4, width_meters)` for the VR HUD (`mini`, `normal`, `max`).

    - `cockpit`: Anchored in seated space at `(offset_x, offset_y, -depth_m)`,
      optionally transformed by the user's yaw-aligned `recenter_pose`.
    - `hmd`: Head-locked at `(offset_x, offset_y, -depth_m)` billboarded toward eyes.
    - `wrist_left` / `wrist_right`: Compact forearm panel facing the viewer.
    """
    anc = normalize_vr_hud_anchor(anchor)
    d = normalize_vr_hud_depth(depth_m)
    ox = normalize_vr_hud_offset_x(offset_x)
    oy = normalize_vr_hud_offset_y(offset_y)
    scale = normalize_vr_hud_scale(vr_scale)
    mode = str(hud_mode or "normal").strip().lower()
    base_w = _HUD_BASE_WIDTH_M.get(mode, _HUD_BASE_WIDTH_M["normal"])

    if anc in ("wrist_left", "wrist_right"):
        x_off = 0.09 if anc == "wrist_left" else -0.09
        y_off = 0.05
        z_off = 0.08
        mat = _build_billboard_matrix34(
            pos=(x_off, y_off, z_off),
            target=(x_off * 2.0, y_off + 0.35, z_off + 0.25),
        )
        # Automatically align upright when user turns palm up:
        # 90 deg CW (-90) for left wrist, 90 deg CCW (+90) for right wrist.
        wrist_base_roll = -90.0 if anc == "wrist_left" else 90.0
        mat = _apply_euler_rad(
            mat,
            yaw_rad=math.radians(normalize_vr_yaw(yaw_deg)),
            pitch_rad=math.radians(normalize_vr_pitch(pitch_deg)),
            roll_rad=math.radians(wrist_base_roll + normalize_vr_roll(roll_deg)),
        )
        wrist_base = 0.16 if mode == "mini" else (0.24 if mode == "normal" else 0.30)
        width_m = round(wrist_base * scale, 4)
        return mat, max(0.10, min(0.60, width_m))

    local_mat = _build_billboard_matrix34(pos=(ox, oy, -d), target=(0.0, 0.0, 0.0))
    local_mat = apply_local_euler_deg(local_mat, yaw_deg=yaw_deg, pitch_deg=pitch_deg, roll_deg=roll_deg)
    if anc == "cockpit" and recenter_pose is not None:
        origin = _build_yaw_aligned_origin(recenter_pose)
        mat = _mat34_mul(origin, local_mat)
    else:
        mat = local_mat

    width_m = round(base_w * (d / 1.35) * scale, 4)
    return mat, max(0.15, min(2.50, width_m))


_ROUNDED_MASK_CACHE: Dict[Tuple[int, int, int], Any] = {}
_LAST_CAPTURE_STATUS: str = "init"


def get_last_capture_status() -> str:
    """Returns the most recent capture_hwnd_rgba() status tag for diagnostics."""
    return _LAST_CAPTURE_STATUS


def is_blank_or_uniform_capture(rgba_arr) -> Tuple[bool, str]:
    """
    Detects blank/unpainted WebView2 PrintWindow captures (all-black frames or
    solid-color background rectangles like #121620 / #202020 / #808080) so VR
    can seamlessly fall back to Soleneth's native Pillow HUD renderer.
    """
    if rgba_arr is None or getattr(rgba_arr, "ndim", 0) < 3 or rgba_arr.shape[0] < 1 or rgba_arr.shape[1] < 1:
        return (True, "invalid_rect")
    rgb = rgba_arr[:, :, :3]
    if int(rgb.max()) <= 3:
        return (True, "all_black")
    h, w = int(rgb.shape[0]), int(rgb.shape[1])
    inner = rgb[4:-4, 4:-4] if (h > 12 and w > 12) else rgb
    ptp = int((inner.max(axis=(0, 1)) - inner.min(axis=(0, 1))).max())
    if ptp <= 6:
        return (True, "uniform_blank")
    return (False, "ok")


def _get_rounded_rect_alpha_mask(width: int, height: int, radius_px: int):
    """
    Returns a cached 2D uint8 anti-aliased alpha mask (shape: height x width)
    that clips the 4 sharp corner triangles outside a rounded rectangle to alpha=0.
    """
    import numpy as np

    w, h = max(1, int(width)), max(1, int(height))
    r = max(0, min(int(radius_px), w // 2, h // 2))
    key = (w, h, r)
    cached = _ROUNDED_MASK_CACHE.get(key)
    if cached is not None:
        return cached

    mask = np.full((h, w), 255, dtype=np.uint8)
    if r >= 2:
        # Compute exact anti-aliased corner SDF for a single r x r quadrant and mirror to all 4 corners
        yy, xx = np.mgrid[0:r, 0:r].astype(np.float32)
        # Distance from inner corner center (r - 0.5, r - 0.5)
        cx = float(r) - 0.5
        dist = np.sqrt((cx - xx) ** 2 + (cx - yy) ** 2)
        cov = np.clip(float(r) - dist + 0.5, 0.0, 1.0)
        corner_u8 = np.round(cov * 255.0).astype(np.uint8)

        mask[0:r, 0:r] = corner_u8
        mask[0:r, w - r : w] = corner_u8[:, ::-1]
        mask[h - r : h, 0:r] = corner_u8[::-1, :]
        mask[h - r : h, w - r : w] = corner_u8[::-1, ::-1]

    if len(_ROUNDED_MASK_CACHE) > 24:
        _ROUNDED_MASK_CACHE.clear()
    _ROUNDED_MASK_CACHE[key] = mask
    return mask


def capture_hwnd_rgba(hwnd: Optional[int], corner_radius_logical: int = 14) -> Optional[Tuple[bytes, int, int]]:
    """
    Captures a live Win32/WebView2 window into a straight 32-bit RGBA byte buffer
    using `PrintWindow(..., PW_RENDERFULLCONTENT)` with GIL-releasing ctypes calls.
    Returns `(rgba_bytes, width, height)` or None if unavailable.
    """
    global _LAST_CAPTURE_STATUS
    if sys.platform != "win32" or not hwnd:
        _LAST_CAPTURE_STATUS = "no_hwnd"
        return None
    try:
        import ctypes
        from ctypes import wintypes
        import numpy as np

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)

        class BITMAPINFOHEADER(ctypes.Structure):
            _fields_ = [
                ("biSize", wintypes.DWORD),
                ("biWidth", wintypes.LONG),
                ("biHeight", wintypes.LONG),
                ("biPlanes", wintypes.WORD),
                ("biBitCount", wintypes.WORD),
                ("biCompression", wintypes.DWORD),
                ("biSizeImage", wintypes.DWORD),
                ("biXPelsPerMeter", wintypes.LONG),
                ("biYPelsPerMeter", wintypes.LONG),
                ("biClrUsed", wintypes.DWORD),
                ("biClrImportant", wintypes.DWORD),
            ]

        class BITMAPINFO(ctypes.Structure):
            _fields_ = [
                ("bmiHeader", BITMAPINFOHEADER),
                ("bmiColors", wintypes.DWORD * 3),
            ]

        user32.IsWindow.argtypes = [wintypes.HWND]
        user32.IsWindow.restype = wintypes.BOOL
        user32.IsWindowVisible.argtypes = [wintypes.HWND]
        user32.IsWindowVisible.restype = wintypes.BOOL
        user32.IsIconic.argtypes = [wintypes.HWND]
        user32.IsIconic.restype = wintypes.BOOL
        user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
        user32.GetWindowRect.restype = wintypes.BOOL
        user32.GetDC.argtypes = [wintypes.HWND]
        user32.GetDC.restype = wintypes.HDC
        user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
        user32.ReleaseDC.restype = ctypes.c_int
        user32.PrintWindow.argtypes = [wintypes.HWND, wintypes.HDC, wintypes.UINT]
        user32.PrintWindow.restype = wintypes.BOOL

        gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
        gdi32.CreateCompatibleDC.restype = wintypes.HDC
        gdi32.DeleteDC.argtypes = [wintypes.HDC]
        gdi32.DeleteDC.restype = wintypes.BOOL
        gdi32.CreateDIBSection.argtypes = [
            wintypes.HDC,
            ctypes.POINTER(BITMAPINFO),
            wintypes.UINT,
            ctypes.POINTER(ctypes.c_void_p),
            wintypes.HANDLE,
            wintypes.DWORD,
        ]
        gdi32.CreateDIBSection.restype = wintypes.HBITMAP
        gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
        gdi32.SelectObject.restype = wintypes.HGDIOBJ
        gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
        gdi32.DeleteObject.restype = wintypes.BOOL

        h = int(hwnd)
        if not user32.IsWindow(h) or not user32.IsWindowVisible(h) or user32.IsIconic(h):
            _LAST_CAPTURE_STATUS = "hidden_or_iconic"
            return None

        rect = wintypes.RECT()
        if not user32.GetWindowRect(h, ctypes.byref(rect)):
            _LAST_CAPTURE_STATUS = "invalid_rect"
            return None
        w = int(rect.right - rect.left)
        h_px = int(rect.bottom - rect.top)
        if w < 16 or h_px < 16 or w > 4096 or h_px > 4096:
            _LAST_CAPTURE_STATUS = "invalid_rect"
            return None

        hdc_screen = user32.GetDC(None)
        hdc_mem = gdi32.CreateCompatibleDC(hdc_screen)
        bmi = BITMAPINFO()
        bmi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
        bmi.bmiHeader.biWidth = w
        bmi.bmiHeader.biHeight = -h_px  # top-down
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 32
        bmi.bmiHeader.biCompression = 0  # BI_RGB

        bits_ptr = ctypes.c_void_p()
        hbmp = gdi32.CreateDIBSection(hdc_mem, ctypes.byref(bmi), 0, ctypes.byref(bits_ptr), None, 0)
        if not hbmp or not bits_ptr.value:
            gdi32.DeleteDC(hdc_mem)
            user32.ReleaseDC(None, hdc_screen)
            _LAST_CAPTURE_STATUS = "dib_failed"
            return None

        try:
            old_bmp = gdi32.SelectObject(hdc_mem, hbmp)
            PW_RENDERFULLCONTENT = 0x00000002
            ok = bool(user32.PrintWindow(h, hdc_mem, PW_RENDERFULLCONTENT))
            if not ok:
                ok = bool(user32.PrintWindow(h, hdc_mem, 0))
            if not ok:
                _LAST_CAPTURE_STATUS = "printwindow_failed"
                return None

            buf_size = w * h_px * 4
            raw = ctypes.string_at(bits_ptr.value, buf_size)
            bgra = np.frombuffer(raw, dtype=np.uint8).reshape((h_px, w, 4))
            # Convert BGRA -> RGBA and apply anti-aliased rounded-corner alpha mask
            # matching overlay.html's 14px CSS border-radius (scaled by window DPI)
            # so the 4 sharp corner triangles outside the border stay 100% transparent in VR.
            rgba = np.empty_like(bgra)
            rgba[:, :, 0] = bgra[:, :, 2]
            rgba[:, :, 1] = bgra[:, :, 1]
            rgba[:, :, 2] = bgra[:, :, 0]
            dpi_scale = 1.0
            try:
                user32.GetDpiForWindow.argtypes = [wintypes.HWND]
                user32.GetDpiForWindow.restype = wintypes.UINT
                dpi_val = int(user32.GetDpiForWindow(h) or 96)
                if dpi_val >= 96:
                    dpi_scale = dpi_val / 96.0
            except Exception:
                pass
            rad_px = max(0, int(round(corner_radius_logical * dpi_scale)))
            rgba[:, :, 3] = _get_rounded_rect_alpha_mask(w, h_px, rad_px)
            # Reject all-black or solid uniform PrintWindow captures (e.g. occluded/unpainted
            # WebView2 behind Exclusive Fullscreen games or GPU DirectComposition mismatch) so VR
            # never shows a solid grey/black rectangle and seamlessly uses the native fallback renderer.
            is_blank, blank_reason = is_blank_or_uniform_capture(rgba)
            if is_blank:
                _LAST_CAPTURE_STATUS = blank_reason
                return None
            _LAST_CAPTURE_STATUS = "live"
            return (rgba.tobytes(), w, h_px)
        finally:
            try:
                gdi32.SelectObject(hdc_mem, old_bmp)
            except Exception:
                pass
            gdi32.DeleteObject(hbmp)
            gdi32.DeleteDC(hdc_mem)
            user32.ReleaseDC(None, hdc_screen)
    except Exception:
        _LAST_CAPTURE_STATUS = "exception"
        return None


def render_vr_hud_fallback_rgba(
    mode: str = "normal",
    agent_name: str = "Soleneth",
    state: str = "standby",
    colors: Optional[Dict[str, str]] = None,
    caption_lines: Optional[List[str]] = None,
) -> Tuple[bytes, int, int]:
    """
    Renders a crisp, high-contrast native Pillow RGBA HUD card when live WebView2
    window capture (`PrintWindow`) is unavailable (e.g. desktop HUD hidden via
    `on_minimize`, occluded behind Exclusive Fullscreen, or GPU driver quirk).
    Guarantees VR headsets never display a solid black rectangle.
    """
    from PIL import Image, ImageDraw, ImageFont
    from ui.dot_overlay import hex_to_rgb

    m = str(mode or "normal").strip().lower()
    if m == "mini":
        w, h = 360, 112
    elif m == "max":
        w, h = 720, 540
    elif m == "media":
        w, h = 720, 405
    else:
        w, h = 640, 260

    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    bucket = resolve_status_bucket(state)
    hex_col = resolve_status_color(state, colors)
    r, g, b = hex_to_rgb(hex_col)
    accent = (r, g, b, 255)
    border_col = (r, g, b, 175)

    # Outer sleek rounded card frame
    draw.rounded_rectangle([2, 2, w - 3, h - 3], radius=18, fill=(14, 20, 32, 245), outline=border_col, width=3)

    def _load_font(size_px: int, bold: bool = False):
        candidates = (
            ("C:\\Windows\\Fonts\\segoeuib.ttf", "C:\\Windows\\Fonts\\arialbd.ttf")
            if bold
            else ("C:\\Windows\\Fonts\\segoeui.ttf", "C:\\Windows\\Fonts\\arial.ttf")
        )
        for fp in candidates:
            if os.path.isfile(fp):
                try:
                    return ImageFont.truetype(fp, size_px)
                except Exception:
                    pass
        return ImageFont.load_default()

    font_title = _load_font(26 if m == "mini" else 28, bold=True)
    font_badge = _load_font(20 if m == "mini" else 22, bold=True)
    font_body = _load_font(22 if m == "normal" else 21, bold=False)

    # Glowing status LED dot
    led_r = 12 if m == "mini" else 13
    led_cx = 34
    led_cy = (h // 2) if m == "mini" else 42
    draw.ellipse([led_cx - led_r - 4, led_cy - led_r - 4, led_cx + led_r + 4, led_cy + led_r + 4], fill=(r, g, b, 70))
    draw.ellipse([led_cx - led_r, led_cy - led_r, led_cx + led_r, led_cy + led_r], fill=accent)

    name_clean = str(agent_name or "Soleneth").strip()[:22]
    status_label = bucket.upper()

    if m == "mini":
        draw.text((62, led_cy - 28), name_clean, fill=(238, 244, 255, 255), font=font_title)
        draw.text((62, led_cy + 4), status_label, fill=accent, font=font_badge)
    else:
        # Header bar
        draw.text((62, 24), name_clean, fill=(238, 244, 255, 255), font=font_title)
        # Right-aligned status badge
        try:
            bbox = draw.textbbox((0, 0), status_label, font=font_badge)
            tw = bbox[2] - bbox[0]
        except Exception:
            tw = len(status_label) * 12
        draw.text((w - tw - 26, 28), status_label, fill=accent, font=font_badge)
        draw.line([(20, 74), (w - 20, 74)], fill=(255, 255, 255, 35), width=2)

        # Body lines (latest transcripts / captions or ready hint)
        lines = [str(ln).strip() for ln in (caption_lines or []) if str(ln).strip()]
        if not lines:
            lines = [f"{name_clean} VR HUD active — status: {status_label.lower()}."]

        # Simple word-wrap into available card area
        max_chars = 46 if m == "normal" else 54
        wrapped: List[str] = []
        for raw_ln in lines[-8:]:
            words = raw_ln.split()
            cur = ""
            for wd in words:
                cand = f"{cur} {wd}".strip() if cur else wd
                if len(cand) <= max_chars:
                    cur = cand
                else:
                    if cur:
                        wrapped.append(cur)
                    cur = wd[:max_chars]
            if cur:
                wrapped.append(cur)

        max_rows = 5 if m == "normal" else 14
        y_cursor = 92
        line_h = 30
        for row_txt in wrapped[-max_rows:]:
            if y_cursor + line_h > h - 16:
                break
            draw.text((24, y_cursor), row_txt, fill=(215, 226, 242, 255), font=font_body)
            y_cursor += line_h

    return (img.tobytes(), w, h)


class VROverlayBackend:
    """Runtime-agnostic interface for VR compositor overlay backends (OpenVR, OpenXR, etc.)."""

    name: str = "none"

    def is_available(self) -> bool:
        return False

    def is_runtime_active(self) -> bool:
        return False

    def connect(self) -> bool:
        return False

    def disconnect(self) -> None:
        pass

    def poll_events(self) -> bool:
        """Polls compositor events. Returns False if the VR runtime requested shutdown."""
        return True

    def consume_recenter_request(self) -> Optional[str]:
        """Returns and clears any runtime-initiated recenter reason (e.g. SeatedZeroPoseReset)."""
        return None

    def is_hmd_idle(self) -> bool:
        """Returns True if the runtime reports the HMD is currently idle/on-desk."""
        return False

    def get_fov_tangents(self) -> Tuple[float, float, float, float]:
        return DEFAULT_FOV_TANGENTS

    def get_hmd_pose(self) -> Optional[List[List[float]]]:
        return None

    def get_controller_pose(self, anchor: str) -> Optional[List[List[float]]]:
        return None

    def ensure_overlay(self, key: str, name: str, sort_order: int = 100) -> bool:
        return False

    def show_overlay(self, key: str) -> None:
        pass

    def hide_overlay(self, key: str) -> None:
        pass

    def set_overlay_rgba(self, key: str, rgba_bytes: bytes, width: int, height: int) -> None:
        pass

    def set_overlay_transform(
        self,
        key: str,
        anchor: str,
        mat_3x4: List[List[float]],
        width_m: float,
        curvature: float = 0.0,
    ) -> None:
        pass

    def set_overlay_alpha(self, key: str, alpha: float) -> None:
        pass

    def get_hmd_model_name(self) -> str:
        return "default_hmd"


class _D3D11TextureUploader:
    """
    Lightweight pure-ctypes Direct3D 11 GPU texture uploader for SteamVR's
    `IVROverlay.setOverlayTexture(TextureType_DirectX)`.

    Eliminates OpenVR `SetOverlayRaw` IPC size limits and `OverlayError_RequestFailed`
    when rendering full-resolution Normal / Max HUD panels or rapidly cycling modes.
    Verified against Windows SDK `d3d11.h` COM vtable indices:
      - IUnknown::Release = 2
      - ID3D11Device::CreateTexture2D = 5
      - ID3D11DeviceContext::UpdateSubresource = 48
      - ID3D11DeviceContext::Flush = 111
    """

    def __init__(self, adapter_index: int = -1):
        self._device = None
        self._context = None
        self._adapter_index = int(adapter_index)
        self._textures: Dict[str, Tuple[Any, int, int]] = {}  # key -> (c_void_p, w, h)
        self._init_failed = False

    def set_adapter_index(self, adapter_index: int) -> None:
        idx = int(adapter_index)
        if idx != self._adapter_index:
            self._adapter_index = idx
            if self._device is not None:
                self.release_all()
            self._init_failed = False

    @staticmethod
    def _com_call(ptr, slot: int, restype, argtypes, *args):
        import ctypes
        vtable = ctypes.cast(ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)))[0]
        fn = ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)(vtable[slot])
        return fn(ptr, *args)

    def _resolve_dxgi_adapter(self, adapter_index: int):
        """Resolves IDXGIAdapter1* for SteamVR's active DXGI adapter index (from getDXGIOutputInfo)."""
        if adapter_index < 0 or sys.platform != "win32":
            return None
        factory = None
        try:
            import ctypes
            from ctypes import wintypes

            class GUID(ctypes.Structure):
                _fields_ = [
                    ("Data1", wintypes.DWORD),
                    ("Data2", wintypes.WORD),
                    ("Data3", wintypes.WORD),
                    ("Data4", ctypes.c_ubyte * 8),
                ]

            # IID_IDXGIFactory1 = {770aae78-f26f-4dba-a829-253c83d1b387} (verified in dxgi.h)
            iid_factory1 = GUID(
                0x770AAE78,
                0xF26F,
                0x4DBA,
                (ctypes.c_ubyte * 8)(0xA8, 0x29, 0x25, 0x3C, 0x83, 0xD1, 0xB3, 0x87),
            )
            dxgi = ctypes.WinDLL("dxgi")
            dxgi.CreateDXGIFactory1.argtypes = [ctypes.POINTER(GUID), ctypes.POINTER(ctypes.c_void_p)]
            dxgi.CreateDXGIFactory1.restype = ctypes.c_long

            fac_ptr = ctypes.c_void_p()
            hr = dxgi.CreateDXGIFactory1(ctypes.byref(iid_factory1), ctypes.byref(fac_ptr))
            if hr != 0 or not fac_ptr.value:
                return None
            factory = fac_ptr

            # IDXGIFactory1::EnumAdapters1 is vtable slot 12 (verified in dxgi.h)
            adapter_ptr = ctypes.c_void_p()
            hr2 = self._com_call(
                factory,
                12,
                ctypes.c_long,
                [wintypes.UINT, ctypes.POINTER(ctypes.c_void_p)],
                int(adapter_index),
                ctypes.byref(adapter_ptr),
            )
            if hr2 != 0 or not adapter_ptr.value:
                return None
            return adapter_ptr
        except Exception as exc:
            logger.debug("DXGI adapter %s lookup failed (%r); using default adapter.", adapter_index, exc)
            return None
        finally:
            if factory is not None:
                try:
                    from ctypes import wintypes
                    self._com_call(factory, 2, wintypes.ULONG, [])
                except Exception:
                    pass

    def _ensure_device(self) -> bool:
        if self._device is not None and self._context is not None:
            return True
        if self._init_failed or sys.platform != "win32":
            return False
        adapter_ptr = None
        try:
            import ctypes
            from ctypes import wintypes

            d3d11 = ctypes.WinDLL("d3d11")
            dev = ctypes.c_void_p()
            ctx = ctypes.c_void_p()
            fl = wintypes.UINT()
            D3D_DRIVER_TYPE_UNKNOWN = 0
            D3D_DRIVER_TYPE_HARDWARE = 1
            D3D11_SDK_VERSION = 7

            # Pin D3D11 device to SteamVR's active DXGI adapter so Direct Mode wired
            # headsets (e.g. HP Reverb G2 / Oasis on dGPU) never get an iGPU texture!
            if self._adapter_index >= 0:
                adapter_ptr = self._resolve_dxgi_adapter(self._adapter_index)

            if adapter_ptr is not None:
                hr = d3d11.D3D11CreateDevice(
                    adapter_ptr,
                    D3D_DRIVER_TYPE_UNKNOWN,
                    None,
                    0,
                    None,
                    0,
                    D3D11_SDK_VERSION,
                    ctypes.byref(dev),
                    ctypes.byref(fl),
                    ctypes.byref(ctx),
                )
            else:
                hr = d3d11.D3D11CreateDevice(
                    None,
                    D3D_DRIVER_TYPE_HARDWARE,
                    None,
                    0,
                    None,
                    0,
                    D3D11_SDK_VERSION,
                    ctypes.byref(dev),
                    ctypes.byref(fl),
                    ctypes.byref(ctx),
                )
            if hr != 0 or not dev.value or not ctx.value:
                self._init_failed = True
                logger.warning("D3D11CreateDevice failed (adapter=%s, hr=0x%08x); falling back to SetOverlayRaw.", self._adapter_index, hr & 0xFFFFFFFF)
                return False
            self._device = dev
            self._context = ctx
            logger.info(
                "Initialized native D3D11 GPU texture uploader for OpenVR (adapter=%s, pinned=%s, feature_level=0x%x).",
                self._adapter_index,
                adapter_ptr is not None,
                fl.value,
            )
            return True
        except Exception as exc:
            self._init_failed = True
            logger.warning("D3D11 uploader unavailable (%r); falling back to SetOverlayRaw.", exc)
            return False
        finally:
            if adapter_ptr is not None:
                try:
                    from ctypes import wintypes
                    self._com_call(adapter_ptr, 2, wintypes.ULONG, [])
                except Exception:
                    pass

    def upload_rgba(self, key: str, rgba_bytes: bytes, width: int, height: int) -> Optional[int]:
        """Uploads straight 32-bit RGBA bytes into a GPU `ID3D11Texture2D` and returns its pointer."""
        if not self._ensure_device():
            return None
        try:
            import ctypes
            from ctypes import wintypes

            w, h = int(width), int(height)
            expected = w * h * 4
            if w < 1 or h < 1 or len(rgba_bytes) < expected:
                return None

            c_buf = (ctypes.c_ubyte * expected).from_buffer_copy(rgba_bytes[:expected])
            existing = self._textures.get(key)
            if existing is not None and existing[1] == w and existing[2] == h:
                tex = existing[0]
                # ID3D11DeviceContext::UpdateSubresource (slot 48)
                self._com_call(
                    self._context,
                    48,
                    None,
                    [ctypes.c_void_p, wintypes.UINT, ctypes.c_void_p, ctypes.c_void_p, wintypes.UINT, wintypes.UINT],
                    tex,
                    0,
                    None,
                    ctypes.addressof(c_buf),
                    w * 4,
                    0,
                )
            else:
                if existing is not None:
                    try:
                        self._com_call(existing[0], 2, wintypes.ULONG, [])
                    except Exception:
                        pass
                    self._textures.pop(key, None)

                class DXGI_SAMPLE_DESC(ctypes.Structure):
                    _fields_ = [("Count", wintypes.UINT), ("Quality", wintypes.UINT)]

                class D3D11_TEXTURE2D_DESC(ctypes.Structure):
                    _fields_ = [
                        ("Width", wintypes.UINT),
                        ("Height", wintypes.UINT),
                        ("MipLevels", wintypes.UINT),
                        ("ArraySize", wintypes.UINT),
                        ("Format", wintypes.UINT),
                        ("SampleDesc", DXGI_SAMPLE_DESC),
                        ("Usage", wintypes.UINT),
                        ("BindFlags", wintypes.UINT),
                        ("CPUAccessFlags", wintypes.UINT),
                        ("MiscFlags", wintypes.UINT),
                    ]

                class D3D11_SUBRESOURCE_DATA(ctypes.Structure):
                    _fields_ = [
                        ("pSysMem", ctypes.c_void_p),
                        ("SysMemPitch", wintypes.UINT),
                        ("SysMemSlicePitch", wintypes.UINT),
                    ]

                DXGI_FORMAT_R8G8B8A8_UNORM = 28
                D3D11_USAGE_DEFAULT = 0
                D3D11_BIND_SHADER_RESOURCE = 8
                D3D11_BIND_RENDER_TARGET = 32

                desc = D3D11_TEXTURE2D_DESC(
                    w,
                    h,
                    1,
                    1,
                    DXGI_FORMAT_R8G8B8A8_UNORM,
                    DXGI_SAMPLE_DESC(1, 0),
                    D3D11_USAGE_DEFAULT,
                    D3D11_BIND_SHADER_RESOURCE | D3D11_BIND_RENDER_TARGET,
                    0,
                    0,
                )
                init = D3D11_SUBRESOURCE_DATA(ctypes.addressof(c_buf), w * 4, 0)
                tex = ctypes.c_void_p()
                # ID3D11Device::CreateTexture2D (slot 5)
                hr = self._com_call(
                    self._device,
                    5,
                    ctypes.c_long,
                    [ctypes.POINTER(D3D11_TEXTURE2D_DESC), ctypes.POINTER(D3D11_SUBRESOURCE_DATA), ctypes.POINTER(ctypes.c_void_p)],
                    ctypes.byref(desc),
                    ctypes.byref(init),
                    ctypes.byref(tex),
                )
                if hr != 0 or not tex.value:
                    logger.warning("D3D11 CreateTexture2D(%s, %dx%d) failed (hr=0x%08x).", key, w, h, hr & 0xFFFFFFFF)
                    return None
                self._textures[key] = (tex, w, h)

            # ID3D11DeviceContext::Flush (slot 111) so GPU texture is ready for SteamVR compositor
            self._com_call(self._context, 111, None, [])
            return int(tex.value)
        except Exception as exc:
            logger.warning("D3D11 upload_rgba(%s) error: %r", key, exc)
            return None

    def release_all(self) -> None:
        try:
            from ctypes import wintypes
            for tex, _, _ in list(self._textures.values()):
                try:
                    self._com_call(tex, 2, wintypes.ULONG, [])
                except Exception:
                    pass
            self._textures.clear()
            if self._context is not None:
                try:
                    self._com_call(self._context, 2, wintypes.ULONG, [])
                except Exception:
                    pass
                self._context = None
            if self._device is not None:
                try:
                    self._com_call(self._device, 2, wintypes.ULONG, [])
                except Exception:
                    pass
                self._device = None
        except Exception:
            pass


class OpenVROverlayBackend(VROverlayBackend):
    """Native SteamVR / OpenVR `IVROverlay` backend sharing one session for Dot & HUD."""

    name: str = "openvr"

    def __init__(self, use_d3d11: bool = True):
        self._openvr = None
        self._vr_sys = None
        self._vr_overlay = None
        self._handles: Dict[str, Any] = {}
        self._last_dims: Dict[str, Tuple[int, int]] = {}
        self._fov_tangents = DEFAULT_FOV_TANGENTS
        self._logged_errors: set = set()
        self._logged_upload_paths: set = set()
        self._hmd_model_name: str = "default_hmd"
        self._quit_cooldown_until: float = 0.0
        self._pending_recenter_reason: Optional[str] = None
        self._last_controller_diag: Dict[str, str] = {}
        self._d3d11 = _D3D11TextureUploader() if (use_d3d11 and sys.platform == "win32") else None

    def _log_once(self, tag: str, msg: str, *args) -> None:
        if tag not in self._logged_errors:
            self._logged_errors.add(tag)
            logger.warning(msg, *args)

    def is_available(self) -> bool:
        return is_openvr_available()

    def is_runtime_active(self) -> bool:
        if not self.is_available():
            self._log_once(
                "no_openvr_pkg",
                "OpenVR/SteamVR backend unavailable: 'openvr' package is not installed in %s.",
                sys.executable,
            )
            return False
        if time.monotonic() < self._quit_cooldown_until:
            return False
        if not is_steamvr_running():
            return False
        try:
            import openvr
            return bool(openvr.isRuntimeInstalled() and openvr.isHmdPresent())
        except Exception:
            return False

    def connect(self) -> bool:
        if time.monotonic() < self._quit_cooldown_until or not is_steamvr_running():
            return False
        try:
            import openvr
            self._openvr = openvr
            self._vr_sys = openvr.init(openvr.VRApplication_Overlay)
            self._vr_overlay = openvr.IVROverlay()
            adapter_idx = -1
            if self._d3d11 is not None and hasattr(self._vr_sys, "getDXGIOutputInfo"):
                try:
                    adapter_idx = int(self._vr_sys.getDXGIOutputInfo())
                    self._d3d11.set_adapter_index(adapter_idx)
                except Exception:
                    adapter_idx = -1
            try:
                l_proj = self._vr_sys.getProjectionRaw(openvr.Eye_Left)
                r_proj = self._vr_sys.getProjectionRaw(openvr.Eye_Right)
                self._fov_tangents = compute_safe_fov_tangents(l_proj, r_proj)
            except Exception:
                self._fov_tangents = DEFAULT_FOV_TANGENTS
            try:
                hmd_idx = getattr(openvr, "k_unTrackedDeviceIndex_Hmd", 0)
                model_str = ""
                if hasattr(self._vr_sys, "getStringTrackedDeviceProperty") and hasattr(openvr, "Prop_ModelNumber_String"):
                    model_str = str(self._vr_sys.getStringTrackedDeviceProperty(hmd_idx, openvr.Prop_ModelNumber_String) or "").strip()
                    if not model_str and hasattr(openvr, "Prop_ManufacturerName_String"):
                        model_str = str(self._vr_sys.getStringTrackedDeviceProperty(hmd_idx, openvr.Prop_ManufacturerName_String) or "").strip()
                self._hmd_model_name = model_str or "default_hmd"
            except Exception:
                self._hmd_model_name = "default_hmd"
            logger.info(
                "Connected to OpenVR overlay compositor (HMD=%s, dxgi_adapter=%s, FOV tangents=%s).",
                self._hmd_model_name,
                adapter_idx,
                self._fov_tangents,
            )
            return True
        except Exception as exc:
            logger.debug("OpenVR connect skipped/retrying: %s", exc)
            self.disconnect()
            return False

    def disconnect(self) -> None:
        if self._vr_overlay is not None:
            for handle in list(self._handles.values()):
                try:
                    self._vr_overlay.hideOverlay(handle)
                except Exception:
                    pass
                try:
                    self._vr_overlay.destroyOverlay(handle)
                except Exception:
                    pass
        self._handles.clear()
        self._last_dims.clear()
        self._vr_overlay = None
        if self._d3d11 is not None:
            self._d3d11.release_all()
        if self._vr_sys is not None and self._openvr is not None:
            try:
                self._openvr.shutdown()
            except Exception:
                pass
        self._vr_sys = None
        self._hmd_model_name = "default_hmd"
        self._pending_recenter_reason = None
        self._last_controller_diag.clear()

    def get_diagnostics(self) -> Dict[str, Any]:
        return {"controller_diag": dict(self._last_controller_diag)}

    def consume_recenter_request(self) -> Optional[str]:
        reason = self._pending_recenter_reason
        self._pending_recenter_reason = None
        return reason

    def is_hmd_idle(self) -> bool:
        if self._vr_sys is None or self._openvr is None:
            return False
        fn = getattr(self._vr_sys, "getTrackedDeviceActivityLevel", None)
        if not callable(fn):
            return False
        try:
            hmd_idx = getattr(self._openvr, "k_unTrackedDeviceIndex_Hmd", 0)
            lvl = fn(hmd_idx)
            idle_levels = {
                getattr(self._openvr, "k_EDeviceActivityLevel_Idle", None),
                getattr(self._openvr, "k_EDeviceActivityLevel_Idle_Timeout", None),
                getattr(self._openvr, "k_EDeviceActivityLevel_Standby", None),
            }
            idle_levels.discard(None)
            return lvl in idle_levels
        except Exception:
            return False

    def get_hmd_model_name(self) -> str:
        return self._hmd_model_name or "default_hmd"

    def poll_events(self) -> bool:
        if self._vr_sys is None or self._openvr is None:
            return False
        try:
            ev = self._openvr.VREvent_t()
            ev_quit = getattr(self._openvr, "VREvent_Quit", None)
            ev_seated_reset = getattr(self._openvr, "VREvent_SeatedZeroPoseReset", None)
            ev_standing_reset = getattr(self._openvr, "VREvent_StandingZeroPoseReset", None)
            ev_user_started = getattr(self._openvr, "VREvent_TrackedDeviceUserInteractionStarted", None)
            hmd_idx = getattr(self._openvr, "k_unTrackedDeviceIndex_Hmd", 0)

            while self._vr_sys.pollNextEvent(ev):
                et = getattr(ev, "eventType", None)
                if ev_quit is not None and et == ev_quit:
                    logger.info("Received OpenVR quit event; releasing VR overlays.")
                    self._quit_cooldown_until = time.monotonic() + 8.0
                    return False
                if (ev_seated_reset is not None and et == ev_seated_reset) or (
                    ev_standing_reset is not None and et == ev_standing_reset
                ):
                    self._pending_recenter_reason = "steamvr_zero_pose_reset"
                elif ev_user_started is not None and et == ev_user_started:
                    if getattr(ev, "trackedDeviceIndex", hmd_idx) == hmd_idx:
                        self._pending_recenter_reason = "hmd_worn_started"
            return True
        except Exception:
            return False

    def get_fov_tangents(self) -> Tuple[float, float, float, float]:
        return self._fov_tangents

    def get_hmd_pose(self) -> Optional[List[List[float]]]:
        if self._vr_sys is None or self._openvr is None:
            return None
        try:
            pose_array = (self._openvr.TrackedDevicePose_t * self._openvr.k_unMaxTrackedDeviceCount)()
            poses = self._vr_sys.getDeviceToAbsoluteTrackingPose(
                self._openvr.TrackingUniverseSeated,
                0.0,
                pose_array,
            )
            hmd = poses[self._openvr.k_unTrackedDeviceIndex_Hmd]
            if not getattr(hmd, "bPoseIsValid", False):
                return None
            m = hmd.mDeviceToAbsoluteTracking.m
            return [[float(m[r][c]) for c in range(4)] for r in range(3)]
        except Exception:
            return None

    def _resolve_controller_device_index(self, anchor: str, poses=None) -> int:
        invalid = getattr(self._openvr, "k_unTrackedDeviceIndexInvalid", 0xFFFFFFFF)
        if self._vr_sys is None or self._openvr is None or anchor not in ("wrist_left", "wrist_right"):
            return invalid
        role = (
            self._openvr.TrackedControllerRole_LeftHand
            if anchor == "wrist_left"
            else self._openvr.TrackedControllerRole_RightHand
        )
        ctrl_idx = self._vr_sys.getTrackedDeviceIndexForControllerRole(role)
        if ctrl_idx is not None and ctrl_idx != invalid:
            self._last_controller_diag[anchor] = f"role_ok(idx={ctrl_idx})"
            return int(ctrl_idx)

        cls_fn = getattr(self._vr_sys, "getTrackedDeviceClass", None)
        ctrl_cls = getattr(self._openvr, "TrackedDeviceClass_Controller", None)
        if not callable(cls_fn) or ctrl_cls is None:
            self._last_controller_diag[anchor] = "not_found(no_device_class_api)"
            return invalid

        max_devs = int(getattr(self._openvr, "k_unMaxTrackedDeviceCount", 64) or 64)
        prop_hint = getattr(self._openvr, "Prop_ControllerRoleHint_Int32", None)
        get_int_prop = getattr(self._vr_sys, "getInt32TrackedDeviceProperty", None)
        is_conn_fn = getattr(self._vr_sys, "isTrackedDeviceConnected", None)

        valid_controllers: List[int] = []
        for idx in range(1, max_devs):
            try:
                if cls_fn(idx) != ctrl_cls:
                    continue
                if poses is not None and idx < len(poses):
                    if not getattr(poses[idx], "bDeviceIsConnected", True) or not getattr(poses[idx], "bPoseIsValid", False):
                        continue
                elif callable(is_conn_fn) and not is_conn_fn(idx):
                    continue
                if prop_hint is not None and callable(get_int_prop):
                    try:
                        if get_int_prop(idx, prop_hint) == role:
                            self._last_controller_diag[anchor] = f"scan_hint(idx={idx})"
                            return idx
                    except Exception:
                        pass
                valid_controllers.append(idx)
            except Exception:
                continue

        if valid_controllers:
            chosen = (
                valid_controllers[1]
                if (anchor == "wrist_right" and len(valid_controllers) > 1)
                else valid_controllers[0]
            )
            self._last_controller_diag[anchor] = f"scan_fallback(idx={chosen}, found={len(valid_controllers)})"
            return chosen

        self._last_controller_diag[anchor] = "not_found(controllers_detected=0)"
        return invalid

    def get_controller_pose(self, anchor: str) -> Optional[List[List[float]]]:
        if self._vr_sys is None or self._openvr is None or anchor not in ("wrist_left", "wrist_right"):
            return None
        try:
            pose_array = (self._openvr.TrackedDevicePose_t * self._openvr.k_unMaxTrackedDeviceCount)()
            poses = self._vr_sys.getDeviceToAbsoluteTrackingPose(
                self._openvr.TrackingUniverseSeated,
                0.0,
                pose_array,
            )
            ctrl_idx = self._resolve_controller_device_index(anchor, poses=poses)
            invalid = getattr(self._openvr, "k_unTrackedDeviceIndexInvalid", 0xFFFFFFFF)
            if ctrl_idx == invalid or ctrl_idx < 0 or ctrl_idx >= len(poses):
                return None
            ctrl = poses[ctrl_idx]
            if not getattr(ctrl, "bPoseIsValid", False):
                self._last_controller_diag[anchor] = f"pose_invalid(idx={ctrl_idx})"
                return None
            m = ctrl.mDeviceToAbsoluteTracking.m
            return [[float(m[r][c]) for c in range(4)] for r in range(3)]
        except Exception:
            return None

    def ensure_overlay(self, key: str, name: str, sort_order: int = 100) -> bool:
        if key in self._handles:
            return True
        if self._vr_overlay is None:
            return False
        try:
            handle = self._vr_overlay.createOverlay(key, name)
            self._vr_overlay.setOverlayAlpha(handle, 1.0)
            self._vr_overlay.setOverlaySortOrder(handle, int(sort_order))
            self._handles[key] = handle
            logger.info("Created OpenVR overlay '%s' (handle=%s).", key, handle)
            return True
        except Exception as exc:
            self._log_once(f"create:{key}", "OpenVR createOverlay(%s) failed: %s", key, exc)
            return False

    def show_overlay(self, key: str) -> None:
        handle = self._handles.get(key)
        if handle is not None and self._vr_overlay is not None:
            try:
                self._vr_overlay.showOverlay(handle)
            except Exception as exc:
                self._log_once(f"show:{key}", "OpenVR showOverlay(%s) error: %s", key, exc)

    def hide_overlay(self, key: str) -> None:
        handle = self._handles.get(key)
        if handle is not None and self._vr_overlay is not None:
            try:
                self._vr_overlay.hideOverlay(handle)
            except Exception:
                pass

    def set_overlay_alpha(self, key: str, alpha: float) -> None:
        handle = self._handles.get(key)
        if handle is not None and self._vr_overlay is not None and hasattr(self._vr_overlay, "setOverlayAlpha"):
            try:
                self._vr_overlay.setOverlayAlpha(handle, float(max(0.0, min(1.0, alpha))))
            except Exception as exc:
                self._log_once(f"alpha:{key}", "OpenVR setOverlayAlpha(%s) error: %s", key, exc)

    def set_overlay_rgba(self, key: str, rgba_bytes: bytes, width: int, height: int) -> None:
        handle = self._handles.get(key)
        if handle is None or self._vr_overlay is None:
            return
        import ctypes

        w, h = int(width), int(height)
        data = rgba_bytes

        # Preferred path: Native D3D11 GPU texture via SetOverlayTexture (no IPC cap, crisp Normal/Max HUD)
        if self._d3d11 is not None and self._openvr is not None and hasattr(self._vr_overlay, "setOverlayTexture"):
            tex_ptr = self._d3d11.upload_rgba(key, data, w, h)
            if tex_ptr:
                try:
                    vr_tex = self._openvr.Texture_t()
                    vr_tex.handle = tex_ptr
                    vr_tex.eType = self._openvr.TextureType_DirectX
                    vr_tex.eColorSpace = self._openvr.ColorSpace_Auto
                    self._vr_overlay.setOverlayTexture(handle, vr_tex)
                    self._last_dims[key] = (w, h)
                    upload_tag = (key, "d3d11")
                    if upload_tag not in self._logged_upload_paths:
                        self._logged_upload_paths.add(upload_tag)
                        logger.info("OpenVR first D3D11 texture upload succeeded (%s, %dx%d).", key, w, h)
                    return
                except Exception as exc:
                    self._log_once(
                        f"d3d11:{key}",
                        "OpenVR setOverlayTexture(%s, %dx%d) error: %r; falling back to SetOverlayRaw",
                        key, w, h, exc,
                    )

        # Fallback path: SetOverlayRaw (used if D3D11 is unavailable or mocked in tests)
        prev_dims = self._last_dims.get(key)
        if prev_dims is not None and prev_dims != (w, h):
            try:
                if hasattr(self._vr_overlay, "clearOverlayTexture"):
                    self._vr_overlay.clearOverlayTexture(handle)
            except Exception:
                pass

        try:
            c_buf = (ctypes.c_ubyte * len(data)).from_buffer_copy(data)
            self._vr_overlay.setOverlayRaw(handle, c_buf, w, h, 4)
            self._last_dims[key] = (w, h)
            upload_tag = (key, "raw")
            if upload_tag not in self._logged_upload_paths:
                self._logged_upload_paths.add(upload_tag)
                logger.info("OpenVR first SetOverlayRaw upload succeeded (%s, %dx%d).", key, w, h)
        except Exception as exc:
            self._log_once(
                f"raw:{key}",
                "OpenVR setOverlayRaw(%s, %dx%d) error: %r",
                key, w, h, exc,
            )

    def _to_hmd_mat34(self, mat_3x4: List[List[float]]):
        hmd_mat = self._openvr.HmdMatrix34_t()
        for r in range(3):
            for c in range(4):
                hmd_mat.m[r][c] = float(mat_3x4[r][c])
        return hmd_mat

    def set_overlay_transform(
        self,
        key: str,
        anchor: str,
        mat_3x4: List[List[float]],
        width_m: float,
        curvature: float = 0.0,
    ) -> None:
        handle = self._handles.get(key)
        if handle is None or self._vr_overlay is None or self._vr_sys is None or self._openvr is None:
            return
        try:
            self._vr_overlay.setOverlayWidthInMeters(handle, float(width_m))
            if hasattr(self._vr_overlay, "setOverlayCurvature"):
                self._vr_overlay.setOverlayCurvature(handle, float(max(0.0, min(1.0, curvature))))

            hmd_mat = self._to_hmd_mat34(mat_3x4)
            if anchor == "cockpit":
                self._vr_overlay.setOverlayTransformAbsolute(
                    handle,
                    self._openvr.TrackingUniverseSeated,
                    hmd_mat,
                )
            elif anchor in ("wrist_left", "wrist_right"):
                ctrl_idx = self._resolve_controller_device_index(anchor)
                invalid = getattr(self._openvr, "k_unTrackedDeviceIndexInvalid", 0xFFFFFFFF)
                if ctrl_idx != invalid:
                    self._vr_overlay.setOverlayTransformTrackedDeviceRelative(handle, ctrl_idx, hmd_mat)
                else:
                    fb_mat = _build_billboard_matrix34(pos=(0.0, -0.12, -1.25), target=(0.0, 0.0, 0.0))
                    self._vr_overlay.setOverlayWidthInMeters(handle, float(max(0.30, width_m)))
                    self._vr_overlay.setOverlayTransformTrackedDeviceRelative(
                        handle,
                        self._openvr.k_unTrackedDeviceIndex_Hmd,
                        self._to_hmd_mat34(fb_mat),
                    )
            else:
                self._vr_overlay.setOverlayTransformTrackedDeviceRelative(
                    handle,
                    self._openvr.k_unTrackedDeviceIndex_Hmd,
                    hmd_mat,
                )
        except Exception as exc:
            self._log_once(f"xform:{key}", "OpenVR transform update(%s) error: %s", key, exc)


class VROverlayManager:
    """
    Unified thread-safe VR Overlay Manager for both the Status Dot and the
    Mini/Normal/Max HUD panel, backed by a pluggable `VROverlayBackend`.
    """

    DOT_KEY = "soleneth.desktop.status_dot"
    DOT_NAME = "Soleneth Status Dot"
    HUD_KEY = "soleneth.desktop.hud_panel"
    HUD_NAME = "Soleneth HUD"

    def __init__(
        self,
        backend: Optional[VROverlayBackend] = None,
        hud_capture_fn: Optional[Callable[[], Optional[Tuple[bytes, int, int]]]] = None,
        vr_runtime: str = "auto",
        vr_profiles: Optional[Dict[str, Any]] = None,
        vr_presets: Optional[Dict[str, Any]] = None,
        on_persist: Optional[Callable[[Dict[str, Any]], None]] = None,
    ):
        self._lock = threading.Lock()
        if backend is not None:
            self._backend: VROverlayBackend = backend
        else:
            from ui.openxr_overlay_backend import CompositeVRBackend
            self._backend = CompositeVRBackend(preference=vr_runtime)
        self._hud_capture_fn = hud_capture_fn
        self._on_persist = on_persist
        self._vr_profiles: Dict[str, Dict[str, Dict[str, Any]]] = (
            copy.deepcopy(vr_profiles) if isinstance(vr_profiles, dict) else {}
        )
        self._vr_presets: Dict[str, Dict[str, Dict[str, Dict[str, Any]]]] = (
            copy.deepcopy(vr_presets) if isinstance(vr_presets, dict) else {}
        )
        self._active_headset_name: str = "Default HMD"
        self._active_headset_key: str = "default_hmd"
        self._active_game_id: str = "default"
        self._active_preset: str = ""

        # Dot configuration & state (shares unified defaults with HUD so all 4 tiers sit together)
        self._dot_enabled = DEFAULT_VR_SETTINGS["vr_enabled"]
        self._dot_visible = False
        self._dot_size = 22
        self._dot_position = "top_right"
        self._dot_anchor = DEFAULT_VR_SETTINGS["vr_anchor"]
        self._dot_inset = 0.62
        self._dot_x = DEFAULT_VR_SETTINGS["vr_x"]
        self._dot_y = DEFAULT_VR_SETTINGS["vr_y"]
        self._dot_depth = DEFAULT_VR_SETTINGS["vr_depth"]
        self._dot_scale = DEFAULT_VR_SETTINGS["vr_scale"]
        self._dot_colors = sanitize_hud_colors(None)
        self._dot_state = "standby"
        self._dot_dirty = True
        self._dot_pose_dirty = True
        self._dot_recenter_requested = False
        self._dot_recenter_pose: Optional[List[List[float]]] = None

        # HUD configuration & state
        self._hud_enabled = DEFAULT_VR_SETTINGS["vr_enabled"]
        self._hud_visible = False
        self._hud_mode = "normal"
        self._hud_anchor = DEFAULT_VR_SETTINGS["vr_anchor"]
        self._hud_depth = DEFAULT_VR_SETTINGS["vr_depth"]
        self._hud_scale = DEFAULT_VR_SETTINGS["vr_scale"]
        self._hud_offset_x = DEFAULT_VR_SETTINGS["vr_x"]
        self._hud_offset_y = DEFAULT_VR_SETTINGS["vr_y"]
        self._hud_curvature = DEFAULT_VR_SETTINGS["vr_curvature"]
        self._hud_yaw = DEFAULT_VR_SETTINGS["vr_yaw"]
        self._hud_pitch = DEFAULT_VR_SETTINGS["vr_pitch"]
        self._hud_roll = DEFAULT_VR_SETTINGS["vr_roll"]
        self._opacity = DEFAULT_VR_SETTINGS["vr_opacity"]
        self._opacity_dirty = True
        self._wrist_auto_hide = DEFAULT_VR_SETTINGS["vr_wrist_auto_hide"]
        self._wrist_smoothing = DEFAULT_VR_SETTINGS["vr_wrist_smoothing"]
        self._hmd_smoothing = DEFAULT_VR_SETTINGS["vr_hmd_smoothing"]
        self._hud_pose_dirty = True
        self._hud_recenter_requested = False
        self._hud_recenter_pose: Optional[List[List[float]]] = None
        self._last_dot_local_mat: Optional[List[List[float]]] = None
        self._last_hud_local_mat: Optional[List[List[float]]] = None
        self._last_dot_width_m: float = 0.04
        self._last_hud_width_m: float = 0.62
        self._smoothed_dot_world_mat: Optional[List[List[float]]] = None
        self._smoothed_hud_world_mat: Optional[List[List[float]]] = None
        self._smoothed_hmd_pose: Optional[List[List[float]]] = None
        self._last_step_t: Optional[float] = None
        self._dot_refresh_ticks: int = 0
        self._hud_refresh_ticks: int = 0

        # Runtime state
        self._connected = False
        self._hmd_present = False
        self._destroyed = False
        self._dot_shown_in_vr = False
        self._hud_shown_in_vr = False
        self._dot_pulse_phase = 0.0
        self._last_dot_frame_t = 0.0
        self._last_hud_frame_t = 0.0
        self._last_recenter_reason: str = "none"
        self._was_hmd_idle: bool = False
        self._wrist_controller_tracked: bool = False
        self._wrist_status_reason: str = "n/a"
        self._last_logged_wrist_state: Optional[str] = None
        self._logged_no_hmd_pose: bool = False

        self._thread: Optional[threading.Thread] = None
        self._stop_event = threading.Event()

    def set_hud_capture_fn(self, fn: Optional[Callable[[], Optional[Tuple[bytes, int, int]]]]) -> None:
        with self._lock:
            self._hud_capture_fn = fn

    def get_status(self) -> Dict[str, Any]:
        diag = (
            self._backend.get_diagnostics()
            if hasattr(self._backend, "get_diagnostics")
            else {
                "vr_runtime_pref": "auto",
                "active_backend": self._backend.name,
                "openvr_installed": self._backend.is_available(),
                "openxr_installed": False,
                "openxr_runtime_configured": False,
                "openxr_runtime_name": "None",
                "openxr_extx_overlay": False,
            }
        )
        with self._lock:
            return {
                **diag,
                "connected": self._connected,
                "hmd_present": self._hmd_present,
                "enabled": self._dot_enabled,
                "visible": self._dot_visible,
                "anchor": self._dot_anchor,
                "position": self._dot_position,
                "inset": self._dot_inset,
                "dot_x": self._dot_x,
                "dot_y": self._dot_y,
                "depth_m": self._dot_depth,
                "scale": self._dot_scale,
                "state": self._dot_state,
                "hud_enabled": self._hud_enabled,
                "hud_visible": self._hud_visible,
                "hud_mode": self._hud_mode,
                "hud_anchor": self._hud_anchor,
                "hud_depth_m": self._hud_depth,
                "hud_scale": self._hud_scale,
                "hud_offset_x": self._hud_offset_x,
                "hud_offset_y": self._hud_offset_y,
                "hud_curvature": self._hud_curvature,
                "hud_yaw": self._hud_yaw,
                "hud_pitch": self._hud_pitch,
                "hud_roll": self._hud_roll,
                "opacity": self._opacity,
                "vr_opacity": self._opacity,
                "wrist_auto_hide": self._wrist_auto_hide,
                "wrist_smoothing": self._wrist_smoothing,
                "hmd_smoothing": self._hmd_smoothing,
                "cockpit_recenter_pose": _summarize_pose(self._hud_recenter_pose),
                "last_recenter_reason": self._last_recenter_reason,
                "wrist_controller_tracked": self._wrist_controller_tracked,
                "wrist_status_reason": self._wrist_status_reason,
                "headset_key": self._active_headset_key,
                "headset_name": self._active_headset_name,
                "game_id": self._active_game_id,
                "active_preset": self._active_preset,
                "presets": self._ensure_preset_slot_locked(self._active_headset_key, self._active_game_id),
            }

    def configure_dot(
        self,
        enabled: Optional[bool] = None,
        size: Optional[int] = None,
        position: Optional[str] = None,
        anchor: Optional[str] = None,
        inset: Optional[float] = None,
        offset_x: Optional[float] = None,
        offset_y: Optional[float] = None,
        depth_m: Optional[float] = None,
        scale: Optional[float] = None,
        opacity: Optional[float] = None,
        colors: Optional[Dict[str, str]] = None,
    ) -> None:
        should_start = False
        with self._lock:
            if enabled is not None:
                self._dot_enabled = bool(enabled)
            if size is not None:
                self._dot_size = normalize_dot_size(size)
                self._dot_pose_dirty = True
            if position is not None:
                self._dot_position = normalize_dot_position(position)
                self._dot_pose_dirty = True
            if anchor is not None:
                new_anc = normalize_vr_dot_anchor(anchor)
                if new_anc != self._dot_anchor and new_anc == "cockpit":
                    self._dot_recenter_requested = True
                self._dot_anchor = new_anc
                self._dot_pose_dirty = True
            if inset is not None:
                self._dot_inset = normalize_vr_dot_inset(inset)
                self._dot_pose_dirty = True
            if offset_x is not None:
                self._dot_x = normalize_vr_dot_x(offset_x)
                self._dot_pose_dirty = True
            if offset_y is not None:
                self._dot_y = normalize_vr_dot_y(offset_y)
                self._dot_pose_dirty = True
            if depth_m is not None:
                self._dot_depth = normalize_vr_dot_depth(depth_m)
                self._dot_pose_dirty = True
            if scale is not None:
                self._dot_scale = normalize_vr_dot_scale(scale)
                self._dot_pose_dirty = True
            if opacity is not None:
                self._opacity = normalize_vr_opacity(opacity)
                self._opacity_dirty = True
            if colors is not None:
                self._dot_colors = sanitize_hud_colors(colors)
            self._dot_dirty = True
            should_start = (self._dot_enabled and self._dot_visible) and not self._destroyed
        if should_start and os.environ.get("SOLENETH_TESTING") != "1":
            self._ensure_thread_started()

    def configure_hud(
        self,
        enabled: Optional[bool] = None,
        mode: Optional[str] = None,
        anchor: Optional[str] = None,
        depth_m: Optional[float] = None,
        scale: Optional[float] = None,
        offset_x: Optional[float] = None,
        offset_y: Optional[float] = None,
        curvature: Optional[float] = None,
        yaw_deg: Optional[float] = None,
        pitch_deg: Optional[float] = None,
        roll_deg: Optional[float] = None,
        opacity: Optional[float] = None,
        wrist_auto_hide: Optional[bool] = None,
        wrist_smoothing: Optional[float] = None,
        hmd_smoothing: Optional[float] = None,
        vr_runtime: Optional[str] = None,
    ) -> None:
        should_start = False
        with self._lock:
            if enabled is not None:
                self._hud_enabled = bool(enabled)
            if mode is not None:
                clean_m = str(mode or "normal").strip().lower()
                if clean_m in ("mini", "normal", "max", "media"):
                    self._hud_mode = clean_m
                    self._hud_pose_dirty = True
            if anchor is not None:
                new_anc = normalize_vr_hud_anchor(anchor)
                if new_anc != self._hud_anchor and new_anc == "cockpit":
                    self._hud_recenter_requested = True
                self._hud_anchor = new_anc
                self._hud_pose_dirty = True
            if depth_m is not None:
                self._hud_depth = normalize_vr_hud_depth(depth_m)
                self._hud_pose_dirty = True
            if scale is not None:
                self._hud_scale = normalize_vr_hud_scale(scale)
                self._hud_pose_dirty = True
            if offset_x is not None:
                self._hud_offset_x = normalize_vr_hud_offset_x(offset_x)
                self._hud_pose_dirty = True
            if offset_y is not None:
                self._hud_offset_y = normalize_vr_hud_offset_y(offset_y)
                self._hud_pose_dirty = True
            if curvature is not None:
                self._hud_curvature = normalize_vr_hud_curvature(curvature)
                self._hud_pose_dirty = True
            if yaw_deg is not None:
                self._hud_yaw = normalize_vr_yaw(yaw_deg)
                self._hud_pose_dirty = True
                self._dot_pose_dirty = True
            if pitch_deg is not None:
                self._hud_pitch = normalize_vr_pitch(pitch_deg)
                self._hud_pose_dirty = True
                self._dot_pose_dirty = True
            if roll_deg is not None:
                self._hud_roll = normalize_vr_roll(roll_deg)
                self._hud_pose_dirty = True
                self._dot_pose_dirty = True
            if opacity is not None:
                self._opacity = normalize_vr_opacity(opacity)
                self._opacity_dirty = True
            if wrist_auto_hide is not None:
                self._wrist_auto_hide = bool(wrist_auto_hide)
            if wrist_smoothing is not None:
                self._wrist_smoothing = normalize_vr_wrist_smoothing(wrist_smoothing)
                self._hud_pose_dirty = True
                self._dot_pose_dirty = True
            if hmd_smoothing is not None:
                self._hmd_smoothing = normalize_vr_hmd_smoothing(hmd_smoothing)
                if self._hmd_smoothing <= 0.0:
                    self._smoothed_hmd_pose = None
                self._hud_pose_dirty = True
                self._dot_pose_dirty = True
            if vr_runtime is not None and hasattr(self._backend, "set_preference"):
                if self._backend.set_preference(vr_runtime):
                    self._connected = False
                    self._dot_shown_in_vr = False
                    self._hud_shown_in_vr = False
                    self._dot_pose_dirty = True
                    self._hud_pose_dirty = True
            should_start = (self._hud_enabled and self._hud_visible) and not self._destroyed
        if should_start and os.environ.get("SOLENETH_TESTING") != "1":
            self._ensure_thread_started()

    def set_dot_state(self, state: str) -> None:
        clean = str(state or "standby").strip().lower()
        with self._lock:
            if self._dot_state != clean:
                self._dot_state = clean
                self._dot_dirty = True

    def show_dot(self) -> None:
        with self._lock:
            if self._destroyed:
                return
            self._dot_visible = True
            self._dot_dirty = True
            self._dot_pose_dirty = True
            should_start = self._dot_enabled
        if should_start and os.environ.get("SOLENETH_TESTING") != "1":
            self._ensure_thread_started()

    def hide_dot(self) -> None:
        with self._lock:
            self._dot_visible = False
            self._dot_dirty = True

    def show_hud(self, mode: Optional[str] = None) -> None:
        with self._lock:
            if self._destroyed:
                return
            if mode in ("mini", "normal", "max", "media"):
                self._hud_mode = mode
            self._hud_visible = True
            self._hud_pose_dirty = True
            should_start = self._hud_enabled
        if should_start and os.environ.get("SOLENETH_TESTING") != "1":
            self._ensure_thread_started()

    def hide_hud(self) -> None:
        with self._lock:
            self._hud_visible = False

    def recenter_hud(self) -> dict:
        """Recenters cockpit-anchored VR HUD and VR Dot to the user's current gaze direction."""
        with self._lock:
            self._hud_recenter_requested = True
            self._hud_pose_dirty = True
            self._dot_recenter_requested = True
            self._dot_pose_dirty = True
            connected = self._connected
        return {"success": True, "connected": connected}

    def reset_defaults(self) -> dict:
        """Resets unified VR Overlay settings (Dot + Mini/Normal/Max) to safe defaults and recenters."""
        with self._lock:
            d = DEFAULT_VR_SETTINGS
            self._dot_enabled = d["vr_enabled"]
            self._dot_anchor = d["vr_anchor"]
            self._dot_x = d["vr_x"]
            self._dot_y = d["vr_y"]
            self._dot_depth = d["vr_depth"]
            self._dot_scale = d["vr_scale"]
            self._dot_dirty = True
            self._dot_pose_dirty = True
            self._dot_recenter_requested = True

            self._hud_enabled = d["vr_enabled"]
            self._hud_anchor = d["vr_anchor"]
            self._hud_offset_x = d["vr_x"]
            self._hud_offset_y = d["vr_y"]
            self._hud_depth = d["vr_depth"]
            self._hud_scale = d["vr_scale"]
            self._hud_curvature = d["vr_curvature"]
            self._hud_yaw = d["vr_yaw"]
            self._hud_pitch = d["vr_pitch"]
            self._hud_roll = d["vr_roll"]
            self._opacity = d["vr_opacity"]
            self._opacity_dirty = True
            self._wrist_auto_hide = d["vr_wrist_auto_hide"]
            self._wrist_smoothing = d["vr_wrist_smoothing"]
            self._hmd_smoothing = d["vr_hmd_smoothing"]
            self._smoothed_dot_world_mat = None
            self._smoothed_hud_world_mat = None
            self._smoothed_hmd_pose = None
            self._hud_pose_dirty = True
            self._hud_recenter_requested = True
            self._active_preset = ""
            self._save_current_to_profile_locked()
            persist_payload = self._build_persist_payload_locked()
            connected = self._connected
        self._emit_persist(persist_payload)
        return {"success": True, "connected": connected, "defaults": dict(DEFAULT_VR_SETTINGS)}

    def _build_snapshot_locked(self) -> Dict[str, Any]:
        return {
            "vr_enabled": bool(self._hud_enabled),
            "vr_anchor": self._hud_anchor,
            "vr_x": float(self._hud_offset_x),
            "vr_y": float(self._hud_offset_y),
            "vr_depth": float(self._hud_depth),
            "vr_scale": float(self._hud_scale),
            "vr_opacity": float(self._opacity),
            "vr_curvature": float(self._hud_curvature),
            "vr_yaw": float(self._hud_yaw),
            "vr_pitch": float(self._hud_pitch),
            "vr_roll": float(self._hud_roll),
            "vr_wrist_auto_hide": bool(self._wrist_auto_hide),
            "vr_wrist_smoothing": float(self._wrist_smoothing),
            "vr_hmd_smoothing": float(self._hmd_smoothing),
        }

    def get_transform_snapshot(self) -> Dict[str, Any]:
        with self._lock:
            return self._build_snapshot_locked()

    def _apply_snapshot_locked(self, data: Dict[str, Any]) -> None:
        if not isinstance(data, dict):
            return
        if "vr_enabled" in data:
            self._hud_enabled = bool(data["vr_enabled"])
            self._dot_enabled = bool(data["vr_enabled"])
        anc = data.get("vr_anchor") or data.get("vr_hud_anchor")
        if anc is not None:
            norm_anc = normalize_vr_hud_anchor(anc)
            self._hud_anchor = norm_anc
            self._dot_anchor = norm_anc
        if "vr_x" in data or "vr_hud_offset_x" in data:
            x = normalize_vr_hud_offset_x(data.get("vr_x", data.get("vr_hud_offset_x")))
            self._hud_offset_x = x
            self._dot_x = normalize_vr_dot_x(x)
        if "vr_y" in data or "vr_hud_offset_y" in data:
            y = normalize_vr_hud_offset_y(data.get("vr_y", data.get("vr_hud_offset_y")))
            self._hud_offset_y = y
            self._dot_y = normalize_vr_dot_y(y)
        if "vr_depth" in data or "vr_hud_depth" in data:
            d = normalize_vr_hud_depth(data.get("vr_depth", data.get("vr_hud_depth")))
            self._hud_depth = d
            self._dot_depth = normalize_vr_dot_depth(d)
        if "vr_scale" in data or "vr_hud_scale" in data:
            s = normalize_vr_hud_scale(data.get("vr_scale", data.get("vr_hud_scale")))
            self._hud_scale = s
            self._dot_scale = normalize_vr_dot_scale(s)
        if "vr_opacity" in data:
            self._opacity = normalize_vr_opacity(data["vr_opacity"])
            self._opacity_dirty = True
        if "vr_curvature" in data or "vr_hud_curvature" in data:
            self._hud_curvature = normalize_vr_hud_curvature(data.get("vr_curvature", data.get("vr_hud_curvature")))
        if "vr_yaw" in data or "vr_hud_yaw" in data:
            self._hud_yaw = normalize_vr_yaw(data.get("vr_yaw", data.get("vr_hud_yaw")))
        if "vr_pitch" in data or "vr_hud_pitch" in data:
            self._hud_pitch = normalize_vr_pitch(data.get("vr_pitch", data.get("vr_hud_pitch")))
        if "vr_roll" in data or "vr_hud_roll" in data:
            self._hud_roll = normalize_vr_roll(data.get("vr_roll", data.get("vr_hud_roll")))
        if "vr_wrist_auto_hide" in data:
            self._wrist_auto_hide = bool(data["vr_wrist_auto_hide"])
        if "vr_wrist_smoothing" in data:
            self._wrist_smoothing = normalize_vr_wrist_smoothing(data["vr_wrist_smoothing"])
        if "vr_hmd_smoothing" in data:
            self._hmd_smoothing = normalize_vr_hmd_smoothing(data["vr_hmd_smoothing"])
        if data.get("hud_mode") in ("mini", "normal", "max", "media"):
            self._hud_mode = str(data["hud_mode"])
        self._hud_pose_dirty = True
        self._dot_pose_dirty = True
        self._dot_dirty = True

    def _save_current_to_profile_locked(self) -> None:
        hk = self._active_headset_key or "default_hmd"
        gid = self._active_game_id or "default"
        self._vr_profiles.setdefault(hk, {})[gid] = self._build_snapshot_locked()

    def _build_persist_payload_locked(self) -> Dict[str, Any]:
        snap = self._build_snapshot_locked()
        return {
            "vr_profiles": copy.deepcopy(self._vr_profiles),
            "vr_presets": copy.deepcopy(self._vr_presets),
            "headset_key": self._active_headset_key,
            "headset_name": self._active_headset_name,
            "game_id": self._active_game_id,
            "snapshot": snap,
            "hud_mode": self._hud_mode,
        }

    def _emit_persist(self, payload: Dict[str, Any]) -> None:
        cb = self._on_persist
        if callable(cb):
            try:
                cb(payload)
            except Exception as exc:
                logger.debug("VR persist callback failed: %s", exc)

    def _resolve_profile_locked(self, headset_key: str, game_id: str) -> Optional[Dict[str, Any]]:
        hk_map = self._vr_profiles.get(headset_key)
        if isinstance(hk_map, dict):
            if isinstance(hk_map.get(game_id), dict):
                return hk_map[game_id]
            if isinstance(hk_map.get("default"), dict):
                return hk_map["default"]
        def_map = self._vr_profiles.get("default_hmd")
        if isinstance(def_map, dict):
            if isinstance(def_map.get(game_id), dict):
                return def_map[game_id]
            if isinstance(def_map.get("default"), dict):
                return def_map["default"]
        return None

    def set_active_context(
        self,
        headset_name: Optional[str] = None,
        game_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Switches active (headset, game_id) context and loads saved VR offsets if present."""
        with self._lock:
            if headset_name is not None:
                raw_h = str(headset_name).strip()
                self._active_headset_name = raw_h or "Default HMD"
                self._active_headset_key = normalize_headset_key(raw_h)
            if game_id is not None:
                self._active_game_id = normalize_game_slot(game_id)
            prof = self._resolve_profile_locked(self._active_headset_key, self._active_game_id)
            if prof is not None:
                self._apply_snapshot_locked(prof)
            else:
                self._apply_snapshot_locked(DEFAULT_VR_SETTINGS)
            snap = self._build_snapshot_locked()
            hk = self._active_headset_key
            hn = self._active_headset_name
            gid = self._active_game_id
        return {
            "success": True,
            "headset_key": hk,
            "headset_name": hn,
            "game_id": gid,
            "loaded_saved": prof is not None,
            "settings": snap,
        }

    def save_current_to_profile(self) -> Dict[str, Any]:
        """Saves current VR HUD offsets/opacity into the active (headset, game_id) slot."""
        with self._lock:
            self._save_current_to_profile_locked()
            payload = self._build_persist_payload_locked()
            hk = self._active_headset_key
            gid = self._active_game_id
            snap = dict(payload["snapshot"])
        self._emit_persist(payload)
        return {"success": True, "headset_key": hk, "game_id": gid, "settings": snap}

    def nudge_vr_hud(
        self,
        dx: float = 0.0,
        dy: float = 0.0,
        dz: float = 0.0,
        d_scale: float = 0.0,
        d_yaw: float = 0.0,
        d_pitch: float = 0.0,
        d_roll: float = 0.0,
        d_opacity: float = 0.0,
        d_curvature: float = 0.0,
    ) -> Dict[str, Any]:
        """Applies relative deltas to the live VR HUD + Dot, clamps via normalizers, and persists."""
        with self._lock:
            self._hud_offset_x = normalize_vr_hud_offset_x(self._hud_offset_x + float(dx or 0.0))
            self._hud_offset_y = normalize_vr_hud_offset_y(self._hud_offset_y + float(dy or 0.0))
            self._hud_depth = normalize_vr_hud_depth(self._hud_depth + float(dz or 0.0))
            self._hud_scale = normalize_vr_hud_scale(self._hud_scale + float(d_scale or 0.0))
            self._hud_yaw = normalize_vr_yaw(self._hud_yaw + float(d_yaw or 0.0))
            self._hud_pitch = normalize_vr_pitch(self._hud_pitch + float(d_pitch or 0.0))
            self._hud_roll = normalize_vr_roll(self._hud_roll + float(d_roll or 0.0))
            self._hud_curvature = normalize_vr_hud_curvature(self._hud_curvature + float(d_curvature or 0.0))
            self._opacity = normalize_vr_opacity(self._opacity + float(d_opacity or 0.0))

            # Keep Status Dot synchronized with unified VR offsets
            self._dot_x = normalize_vr_dot_x(self._hud_offset_x)
            self._dot_y = normalize_vr_dot_y(self._hud_offset_y)
            self._dot_depth = normalize_vr_dot_depth(self._hud_depth)
            self._dot_scale = normalize_vr_dot_scale(self._hud_scale)

            self._hud_pose_dirty = True
            self._dot_pose_dirty = True
            self._opacity_dirty = True
            self._active_preset = ""
            self._save_current_to_profile_locked()
            payload = self._build_persist_payload_locked()
            hk = self._active_headset_key
            gid = self._active_game_id
            snap = dict(payload["snapshot"])
        self._emit_persist(payload)
        return {"success": True, "headset_key": hk, "game_id": gid, "settings": snap}

    def _ensure_preset_slot_locked(
        self,
        headset_key: Optional[str] = None,
        game_id: Optional[str] = None,
        seed_presets: Optional[Dict[str, Dict[str, Any]]] = None,
    ) -> Dict[str, Dict[str, Any]]:
        hk = normalize_headset_key(headset_key) if headset_key else (self._active_headset_key or "default_hmd")
        gid = normalize_game_slot(game_id) if game_id else (self._active_game_id or "default")
        hk_map = self._vr_presets.setdefault(hk, {})
        if gid not in hk_map or not isinstance(hk_map.get(gid), dict):
            if seed_presets is None:
                hk_map[gid] = copy.deepcopy(DEFAULT_VR_PRESETS)
            elif len(seed_presets) > 0:
                hk_map[gid] = copy.deepcopy(seed_presets)
            else:
                hk_map[gid] = {
                    "Default": {
                        "name": "Default",
                        "hud_mode": "normal",
                        "vr_anchor": DEFAULT_VR_SETTINGS["vr_anchor"],
                        "vr_x": DEFAULT_VR_SETTINGS["vr_x"],
                        "vr_y": DEFAULT_VR_SETTINGS["vr_y"],
                        "vr_depth": DEFAULT_VR_SETTINGS["vr_depth"],
                        "vr_scale": DEFAULT_VR_SETTINGS["vr_scale"],
                        "vr_opacity": DEFAULT_VR_SETTINGS["vr_opacity"],
                        "vr_curvature": DEFAULT_VR_SETTINGS["vr_curvature"],
                        "vr_yaw": DEFAULT_VR_SETTINGS["vr_yaw"],
                        "vr_pitch": DEFAULT_VR_SETTINGS["vr_pitch"],
                        "vr_roll": DEFAULT_VR_SETTINGS["vr_roll"],
                        "builtin": True,
                    }
                }
        return copy.deepcopy(hk_map[gid])

    def list_presets(
        self,
        headset_key: Optional[str] = None,
        game_id: Optional[str] = None,
        seed_presets: Optional[Dict[str, Dict[str, Any]]] = None,
    ) -> Dict[str, Dict[str, Any]]:
        with self._lock:
            return self._ensure_preset_slot_locked(headset_key, game_id, seed_presets=seed_presets)

    def save_preset(
        self,
        name: str,
        settings: Optional[Dict[str, Any]] = None,
        headset_key: Optional[str] = None,
        game_id: Optional[str] = None,
        seed_presets: Optional[Dict[str, Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        clean_name = str(name or "").strip()
        if not clean_name:
            return {"success": False, "error": "Preset name is required."}
        with self._lock:
            hk = normalize_headset_key(headset_key) if headset_key else (self._active_headset_key or "default_hmd")
            gid = normalize_game_slot(game_id) if game_id else (self._active_game_id or "default")
            self._ensure_preset_slot_locked(hk, gid, seed_presets=seed_presets)
            slot = self._vr_presets[hk][gid]
            # Replace case-insensitive match if updating an existing preset
            existing_key = next((k for k in slot if k.lower() == clean_name.lower()), clean_name)
            snap = dict(settings) if isinstance(settings, dict) else self._get_profile_snapshot_locked(hk, gid)
            preset_entry = {
                "name": existing_key,
                "hud_mode": str(snap.get("hud_mode") or self._hud_mode or "normal"),
                "vr_anchor": normalize_vr_hud_anchor(snap.get("vr_anchor", self._hud_anchor)),
                "vr_x": normalize_vr_hud_offset_x(snap.get("vr_x", self._hud_offset_x)),
                "vr_y": normalize_vr_hud_offset_y(snap.get("vr_y", self._hud_offset_y)),
                "vr_depth": normalize_vr_hud_depth(snap.get("vr_depth", self._hud_depth)),
                "vr_scale": normalize_vr_hud_scale(snap.get("vr_scale", self._hud_scale)),
                "vr_opacity": normalize_vr_opacity(snap.get("vr_opacity", self._opacity)),
                "vr_curvature": normalize_vr_hud_curvature(snap.get("vr_curvature", self._hud_curvature)),
                "vr_yaw": normalize_vr_yaw(snap.get("vr_yaw", self._hud_yaw)),
                "vr_pitch": normalize_vr_pitch(snap.get("vr_pitch", self._hud_pitch)),
                "vr_roll": normalize_vr_roll(snap.get("vr_roll", self._hud_roll)),
                "builtin": bool(slot.get(existing_key, {}).get("builtin", False)),
            }
            slot[existing_key] = preset_entry
            self._active_preset = existing_key
            payload = self._build_persist_payload_locked()
            presets_copy = copy.deepcopy(slot)
        self._emit_persist(payload)
        return {
            "success": True,
            "preset_name": existing_key,
            "preset": preset_entry,
            "presets": presets_copy,
        }

    def apply_preset(
        self,
        name: str,
        headset_key: Optional[str] = None,
        game_id: Optional[str] = None,
        seed_presets: Optional[Dict[str, Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        target = str(name or "").strip().lower()
        if not target:
            return {"success": False, "error": "Preset name is required."}
        with self._lock:
            hk = normalize_headset_key(headset_key) if headset_key else (self._active_headset_key or "default_hmd")
            gid = normalize_game_slot(game_id) if game_id else (self._active_game_id or "default")
            self._ensure_preset_slot_locked(hk, gid, seed_presets=seed_presets)
            slot = self._vr_presets[hk][gid]
            matched_key = next((k for k in slot if k.lower() == target), None)
            if matched_key is None:
                # Also allow partial match like "combat preset" or "combat mode"
                trimmed = re.sub(r"\s+(?:preset|mode)$", "", target).strip()
                matched_key = next((k for k in slot if k.lower() == trimmed), None)
            if matched_key is None:
                return {"success": False, "error": f"VR HUD preset '{name}' not found."}
            preset_data = copy.deepcopy(slot[matched_key])
            self._vr_profiles.setdefault(hk, {})[gid] = {
                **self._build_snapshot_locked(),
                "vr_anchor": normalize_vr_hud_anchor(preset_data.get("vr_anchor", self._hud_anchor)),
                "vr_x": normalize_vr_hud_offset_x(preset_data.get("vr_x", self._hud_offset_x)),
                "vr_y": normalize_vr_hud_offset_y(preset_data.get("vr_y", self._hud_offset_y)),
                "vr_depth": normalize_vr_hud_depth(preset_data.get("vr_depth", self._hud_depth)),
                "vr_scale": normalize_vr_hud_scale(preset_data.get("vr_scale", self._hud_scale)),
                "vr_opacity": normalize_vr_opacity(preset_data.get("vr_opacity", self._opacity)),
                "vr_curvature": normalize_vr_hud_curvature(preset_data.get("vr_curvature", self._hud_curvature)),
                "vr_yaw": normalize_vr_yaw(preset_data.get("vr_yaw", self._hud_yaw)),
                "vr_pitch": normalize_vr_pitch(preset_data.get("vr_pitch", self._hud_pitch)),
                "vr_roll": normalize_vr_roll(preset_data.get("vr_roll", self._hud_roll)),
            }
            if hk == self._active_headset_key and gid == self._active_game_id:
                self._apply_snapshot_locked(preset_data)
                self._active_preset = matched_key
            payload = self._build_persist_payload_locked()
            snap = copy.deepcopy(self._vr_profiles[hk][gid])
        self._emit_persist(payload)
        return {
            "success": True,
            "preset_name": matched_key,
            "hud_mode": preset_data.get("hud_mode", self._hud_mode),
            "settings": snap,
        }

    def delete_preset(
        self,
        name: str,
        headset_key: Optional[str] = None,
        game_id: Optional[str] = None,
        seed_presets: Optional[Dict[str, Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        target = str(name or "").strip().lower()
        if not target:
            return {"success": False, "error": "Preset name is required."}
        with self._lock:
            hk = normalize_headset_key(headset_key) if headset_key else (self._active_headset_key or "default_hmd")
            gid = normalize_game_slot(game_id) if game_id else (self._active_game_id or "default")
            self._ensure_preset_slot_locked(hk, gid, seed_presets=seed_presets)
            slot = self._vr_presets[hk][gid]
            matched_key = next((k for k in slot if k.lower() == target), None)
            if matched_key is None:
                return {"success": False, "error": f"VR HUD preset '{name}' not found."}
            slot.pop(matched_key, None)
            if self._active_preset == matched_key:
                self._active_preset = ""
            payload = self._build_persist_payload_locked()
            presets_copy = copy.deepcopy(slot)
        self._emit_persist(payload)
        return {"success": True, "deleted": matched_key, "presets": presets_copy}

    def _get_profile_snapshot_locked(self, hk: str, gid: str) -> Dict[str, Any]:
        """Must be called with `self._lock` held."""
        hk_map = self._vr_profiles.get(hk) or {}
        if isinstance(hk_map.get(gid), dict):
            return copy.deepcopy(hk_map[gid])
        if isinstance(hk_map.get("default"), dict):
            return copy.deepcopy(hk_map["default"])
        return self._build_snapshot_locked()

    def get_profile_snapshot(
        self,
        headset_key: Optional[str] = None,
        game_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Returns the saved VR snapshot for `(headset_key, game_id)`, falling back to global default."""
        with self._lock:
            hk = normalize_headset_key(headset_key) if headset_key else (self._active_headset_key or "default_hmd")
            gid = normalize_game_slot(game_id) if game_id else (self._active_game_id or "default")
            return self._get_profile_snapshot_locked(hk, gid)

    def save_profile_for_context(
        self,
        game_id: str,
        settings: Dict[str, Any],
        headset_key: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Normalizes and saves `settings` into `vr_profiles[hk][game_id]`, updating live if active."""
        with self._lock:
            hk = normalize_headset_key(headset_key) if headset_key else (self._active_headset_key or "default_hmd")
            gid = normalize_game_slot(game_id)
            base = self._resolve_profile_locked(hk, gid) or self._build_snapshot_locked()
            merged = dict(base)
            if isinstance(settings, dict):
                if "vr_enabled" in settings:
                    merged["vr_enabled"] = bool(settings["vr_enabled"])
                anc = settings.get("vr_anchor", settings.get("vr_hud_anchor"))
                if anc is not None:
                    merged["vr_anchor"] = normalize_vr_hud_anchor(anc)
                if "vr_x" in settings or "vr_hud_offset_x" in settings:
                    merged["vr_x"] = normalize_vr_hud_offset_x(settings.get("vr_x", settings.get("vr_hud_offset_x")))
                if "vr_y" in settings or "vr_hud_offset_y" in settings:
                    merged["vr_y"] = normalize_vr_hud_offset_y(settings.get("vr_y", settings.get("vr_hud_offset_y")))
                if "vr_depth" in settings or "vr_hud_depth" in settings:
                    merged["vr_depth"] = normalize_vr_hud_depth(settings.get("vr_depth", settings.get("vr_hud_depth")))
                if "vr_scale" in settings or "vr_hud_scale" in settings:
                    merged["vr_scale"] = normalize_vr_hud_scale(settings.get("vr_scale", settings.get("vr_hud_scale")))
                if "vr_opacity" in settings:
                    merged["vr_opacity"] = normalize_vr_opacity(settings["vr_opacity"])
                if "vr_curvature" in settings or "vr_hud_curvature" in settings:
                    merged["vr_curvature"] = normalize_vr_hud_curvature(settings.get("vr_curvature", settings.get("vr_hud_curvature")))
                if "vr_yaw" in settings or "vr_hud_yaw" in settings:
                    merged["vr_yaw"] = normalize_vr_yaw(settings.get("vr_yaw", settings.get("vr_hud_yaw")))
                if "vr_pitch" in settings or "vr_hud_pitch" in settings:
                    merged["vr_pitch"] = normalize_vr_pitch(settings.get("vr_pitch", settings.get("vr_hud_pitch")))
                if "vr_roll" in settings or "vr_hud_roll" in settings:
                    merged["vr_roll"] = normalize_vr_roll(settings.get("vr_roll", settings.get("vr_hud_roll")))
                if "vr_wrist_auto_hide" in settings:
                    merged["vr_wrist_auto_hide"] = bool(settings["vr_wrist_auto_hide"])
                if "vr_wrist_smoothing" in settings:
                    merged["vr_wrist_smoothing"] = normalize_vr_wrist_smoothing(settings["vr_wrist_smoothing"])
                if "vr_hmd_smoothing" in settings:
                    merged["vr_hmd_smoothing"] = normalize_vr_hmd_smoothing(settings["vr_hmd_smoothing"])
            self._vr_profiles.setdefault(hk, {})[gid] = merged
            if hk == self._active_headset_key and gid == self._active_game_id:
                self._apply_snapshot_locked(merged)
            payload = self._build_persist_payload_locked()
        self._emit_persist(payload)
        return {"success": True, "headset_key": hk, "game_id": gid, "settings": copy.deepcopy(merged)}

    def reset_profile_for_context(
        self,
        game_id: str,
        headset_key: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Removes custom VR override for `game_id` so it inherits global defaults."""
        with self._lock:
            hk = normalize_headset_key(headset_key) if headset_key else (self._active_headset_key or "default_hmd")
            gid = normalize_game_slot(game_id)
            hk_map = self._vr_profiles.get(hk)
            if isinstance(hk_map, dict) and gid != "default":
                hk_map.pop(gid, None)
            fallback = copy.deepcopy((hk_map or {}).get("default") or DEFAULT_VR_SETTINGS)
            if hk == self._active_headset_key and gid == self._active_game_id:
                self._apply_snapshot_locked(fallback)
                self._active_preset = ""
            payload = self._build_persist_payload_locked()
        self._emit_persist(payload)
        return {"success": True, "headset_key": hk, "game_id": gid, "settings": fallback}

    def destroy(self) -> None:
        with self._lock:
            self._dot_visible = False
            self._hud_visible = False
            self._destroyed = True
        self._stop_event.set()
        t = self._thread
        if t is not None and t.is_alive() and threading.current_thread() is not t:
            try:
                t.join(timeout=1.5)
            except Exception:
                pass
        try:
            def _disconnect_backend():
                try:
                    self._backend.disconnect()
                except Exception:
                    pass

            disc_t = threading.Thread(target=_disconnect_backend, daemon=True, name="VRBackendDisconnect")
            disc_t.start()
            disc_t.join(timeout=1.0)
        except Exception:
            pass
        with self._lock:
            self._connected = False

    def _ensure_thread_started(self) -> None:
        if not self._backend.is_available():
            logger.warning(
                "VR overlay disabled: neither 'openvr' nor Soleneth OpenXR layer is available in this Python environment (%s).",
                sys.executable,
            )
            return
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._loop,
            daemon=True,
            name="SolenethVROverlayManager",
        )
        self._thread.start()

    def step_once(self, now: Optional[float] = None) -> float:
        """
        Executes a single VR overlay pump tick (useful for deterministic unit tests
        as well as the background loop). Returns suggested sleep duration in seconds.
        """
        now_t = time.monotonic() if now is None else float(now)

        with self._lock:
            want_dot = self._dot_enabled and self._dot_visible
            want_hud = self._hud_enabled and self._hud_visible
            dot_dirty = self._dot_dirty
            dot_pose_dirty = self._dot_pose_dirty
            dot_size = self._dot_size
            dot_pos = self._dot_position
            dot_anchor = self._dot_anchor
            dot_inset = self._dot_inset
            dot_x = self._dot_x
            dot_y = self._dot_y
            dot_depth = self._dot_depth
            dot_scale = self._dot_scale
            dot_colors = dict(self._dot_colors)
            dot_state = self._dot_state
            dot_recenter_req = self._dot_recenter_requested
            dot_recenter_pose = self._dot_recenter_pose

            hud_mode = self._hud_mode
            hud_anchor = self._hud_anchor
            hud_depth = self._hud_depth
            hud_scale = self._hud_scale
            hud_ox = self._hud_offset_x
            hud_oy = self._hud_offset_y
            hud_curv = self._hud_curvature
            hud_yaw = self._hud_yaw
            hud_pitch = self._hud_pitch
            hud_roll = self._hud_roll
            opacity = self._opacity
            opacity_dirty = self._opacity_dirty
            wrist_auto_hide = self._wrist_auto_hide
            wrist_smoothing = self._wrist_smoothing
            hmd_smoothing = self._hmd_smoothing
            hud_pose_dirty = self._hud_pose_dirty
            recenter_req = self._hud_recenter_requested
            recenter_pose = self._hud_recenter_pose
            capture_fn = self._hud_capture_fn

            self._dot_dirty = False
            self._dot_pose_dirty = False
            self._dot_recenter_requested = False
            self._hud_pose_dirty = False
            self._hud_recenter_requested = False
            self._opacity_dirty = False

        if not want_dot and not want_hud:
            if self._connected:
                if self._dot_shown_in_vr:
                    self._backend.hide_overlay(self.DOT_KEY)
                    self._dot_shown_in_vr = False
                if self._hud_shown_in_vr:
                    self._backend.hide_overlay(self.HUD_KEY)
                    self._hud_shown_in_vr = False
            self._smoothed_hmd_pose = None
            return 0.25

        if not self._connected:
            active = self._backend.is_runtime_active()
            with self._lock:
                self._hmd_present = active
            if not active:
                return 2.5
            if not self._backend.connect():
                return 3.0
            hmd_model = self._backend.get_hmd_model_name() if hasattr(self._backend, "get_hmd_model_name") else "default_hmd"
            new_hk = normalize_headset_key(hmd_model)
            with self._lock:
                self._connected = True
                if new_hk and new_hk != self._active_headset_key:
                    self._active_headset_name = str(hmd_model or "Default HMD")
                    self._active_headset_key = new_hk
                    prof = self._resolve_profile_locked(new_hk, self._active_game_id)
                    if prof is not None:
                        self._apply_snapshot_locked(prof)
                        hud_mode = self._hud_mode
                        hud_anchor = self._hud_anchor
                        hud_depth = self._hud_depth
                        hud_scale = self._hud_scale
                        hud_ox = self._hud_offset_x
                        hud_oy = self._hud_offset_y
                        hud_curv = self._hud_curvature
                        hud_yaw = self._hud_yaw
                        hud_pitch = self._hud_pitch
                        hud_roll = self._hud_roll
                        opacity = self._opacity
                        dot_anchor = self._dot_anchor
                        dot_x = self._dot_x
                        dot_y = self._dot_y
                        dot_depth = self._dot_depth
                        dot_scale = self._dot_scale
            dot_dirty = True
            dot_pose_dirty = True
            hud_pose_dirty = True
            opacity_dirty = True

        if not self._backend.poll_events():
            self._backend.disconnect()
            with self._lock:
                self._connected = False
                self._hud_recenter_pose = None
                self._dot_recenter_pose = None
                self._last_recenter_reason = "disconnected"
            self._smoothed_hmd_pose = None
            self._smoothed_hud_world_mat = None
            self._smoothed_dot_world_mat = None
            self._was_hmd_idle = False
            self._last_logged_wrist_state = None
            self._logged_no_hmd_pose = False
            self._dot_shown_in_vr = False
            self._hud_shown_in_vr = False
            return 2.0

        auto_recenter_reason: Optional[str] = None
        backend_recenter = (
            self._backend.consume_recenter_request()
            if hasattr(self._backend, "consume_recenter_request")
            else None
        )
        is_idle = (
            bool(self._backend.is_hmd_idle())
            if hasattr(self._backend, "is_hmd_idle")
            else False
        )
        if self._was_hmd_idle and not is_idle:
            backend_recenter = backend_recenter or "hmd_idle_to_active"
        self._was_hmd_idle = is_idle
        if backend_recenter:
            recenter_req = True
            dot_recenter_req = True
            auto_recenter_reason = backend_recenter
            logger.info("Auto-recentering VR cockpit overlays (reason=%s).", backend_recenter)

        dt = 0.016 if self._last_step_t is None else max(0.004, min(0.15, now_t - self._last_step_t))
        self._last_step_t = now_t

        # Compute smoothed HMD world pose once per tick when HMD-locked stabilization is active
        hmd_smoothed_needed = hmd_smoothing > 0.0 and (
            (want_dot and dot_anchor == "hmd") or (want_hud and hud_anchor == "hmd")
        )
        if hmd_smoothed_needed:
            raw_hmd_p = self._backend.get_hmd_pose()
            if raw_hmd_p is not None:
                self._smoothed_hmd_pose = smooth_matrix34(
                    self._smoothed_hmd_pose, raw_hmd_p, smoothing=hmd_smoothing, dt=dt
                )
        else:
            self._smoothed_hmd_pose = None

        # --- 1. Status Dot Overlay ---
        if want_dot:
            if self._backend.ensure_overlay(self.DOT_KEY, self.DOT_NAME, sort_order=100):
                # Auto-anchor cockpit Dot to current HMD gaze on first show (or explicit recenter)
                if dot_recenter_req or (dot_anchor == "cockpit" and dot_recenter_pose is None):
                    pose = self._backend.get_hmd_pose()
                    if pose is not None:
                        dot_recenter_pose = pose
                        recenter_pose = pose
                        reason = auto_recenter_reason or ("manual_recenter" if dot_recenter_req else "initial_auto")
                        with self._lock:
                            self._dot_recenter_pose = pose
                            self._hud_recenter_pose = pose
                            self._last_recenter_reason = reason
                        self._logged_no_hmd_pose = False
                        logger.info(
                            "Latched VR cockpit recenter pose (reason=%s, pose=%s, hmd_idle=%s).",
                            reason,
                            _summarize_pose(pose),
                            is_idle,
                        )
                        dot_pose_dirty = True
                        hud_pose_dirty = True
                    elif not self._logged_no_hmd_pose:
                        self._logged_no_hmd_pose = True
                        logger.warning("VR cockpit auto-anchor skipped: get_hmd_pose() returned None; using raw TrackingUniverseSeated origin.")

                dot_uses_smoothed_hmd = (dot_anchor == "hmd" and hmd_smoothing > 0.0 and self._smoothed_hmd_pose is not None)
                if dot_pose_dirty or self._last_dot_local_mat is None:
                    fov = self._backend.get_fov_tangents()
                    mat, width_m = resolve_vr_dot_transform(
                        position=dot_pos,
                        anchor=dot_anchor,
                        depth_m=dot_depth,
                        inset=dot_inset,
                        fov_tangents=fov,
                        dot_size=dot_size,
                        vr_scale=dot_scale,
                        offset_x=dot_x,
                        offset_y=dot_y,
                        recenter_pose=dot_recenter_pose,
                    )
                    mat = apply_local_euler_deg(mat, yaw_deg=hud_yaw, pitch_deg=hud_pitch, roll_deg=hud_roll)
                    self._last_dot_local_mat = mat
                    self._last_dot_width_m = width_m
                    if not (dot_anchor in ("wrist_left", "wrist_right") and wrist_smoothing > 0.0) and not dot_uses_smoothed_hmd:
                        self._smoothed_dot_world_mat = None
                        self._backend.set_overlay_transform(self.DOT_KEY, dot_anchor, mat, width_m, curvature=0.0)

                dot_should_show = True
                ctrl_p_dot = None
                if dot_anchor in ("wrist_left", "wrist_right"):
                    ctrl_p_dot = self._backend.get_controller_pose(dot_anchor)
                    if wrist_auto_hide:
                        hmd_p = self._backend.get_hmd_pose()
                        dot_should_show = is_wrist_overlay_facing_user(
                            hmd_p,
                            ctrl_p_dot,
                            self._last_dot_local_mat,
                            currently_visible=self._dot_shown_in_vr,
                        )

                if dot_should_show:
                    if dot_anchor in ("wrist_left", "wrist_right"):
                        if ctrl_p_dot is not None and wrist_smoothing > 0.0:
                            target_world = _mat34_mul(ctrl_p_dot, self._last_dot_local_mat)
                            self._smoothed_dot_world_mat = smooth_matrix34(
                                self._smoothed_dot_world_mat, target_world, smoothing=wrist_smoothing, dt=dt
                            )
                            self._backend.set_overlay_transform(
                                self.DOT_KEY, "cockpit", self._smoothed_dot_world_mat, self._last_dot_width_m, curvature=0.0
                            )
                        elif ctrl_p_dot is None:
                            fb_dot_mat, fb_dot_w = resolve_vr_dot_transform(
                                position=dot_pos,
                                anchor="hmd",
                                depth_m=dot_depth,
                                inset=dot_inset,
                                fov_tangents=self._backend.get_fov_tangents(),
                                dot_size=dot_size,
                                vr_scale=dot_scale,
                                offset_x=dot_x,
                                offset_y=dot_y,
                            )
                            self._backend.set_overlay_transform(
                                self.DOT_KEY, "hmd", fb_dot_mat, fb_dot_w, curvature=0.0
                            )
                    elif dot_uses_smoothed_hmd and self._last_dot_local_mat is not None:
                        dot_world = _mat34_mul(self._smoothed_hmd_pose, self._last_dot_local_mat)
                        self._backend.set_overlay_transform(
                            self.DOT_KEY, "cockpit", dot_world, self._last_dot_width_m, curvature=0.0
                        )

                    bucket = resolve_status_bucket(dot_state)
                    is_standby = (bucket == "standby")
                    hex_col = resolve_status_color(dot_state, dot_colors)

                    need_initial_show = not self._dot_shown_in_vr
                    if need_initial_show:
                        self._backend.show_overlay(self.DOT_KEY)
                        self._dot_shown_in_vr = True
                        self._dot_refresh_ticks = 3
                        dot_dirty = True

                    if self._dot_refresh_ticks > 0:
                        self._dot_refresh_ticks -= 1
                        dot_dirty = True

                    if need_initial_show or opacity_dirty or self._dot_refresh_ticks > 0:
                        if hasattr(self._backend, "set_overlay_alpha"):
                            self._backend.set_overlay_alpha(self.DOT_KEY, opacity)

                    if not is_standby and (now_t - self._last_dot_frame_t >= 0.085):
                        self._dot_pulse_phase = (self._dot_pulse_phase + 0.24) % (2.0 * math.pi)
                        dot_dirty = True

                    # Upload texture AFTER show_overlay (and for 3 initial ticks) so SteamVR
                    # latches the D3D11 texture reliably on first boot even in standby mode.
                    if dot_dirty:
                        rgba_bytes, canvas = render_dot_rgba(
                            dot_size,
                            hex_col,
                            is_standby=is_standby,
                            pulse_phase=self._dot_pulse_phase,
                        )
                        self._backend.set_overlay_rgba(self.DOT_KEY, rgba_bytes, canvas, canvas)
                        self._last_dot_frame_t = now_t
                elif self._dot_shown_in_vr:
                    self._backend.hide_overlay(self.DOT_KEY)
                    self._dot_shown_in_vr = False
                    self._smoothed_dot_world_mat = None
        elif self._dot_shown_in_vr:
            self._backend.hide_overlay(self.DOT_KEY)
            self._dot_shown_in_vr = False
            self._smoothed_dot_world_mat = None

        # --- 2. HUD Panel Overlay (Mini / Normal / Max) ---
        if want_hud:
            if self._backend.ensure_overlay(self.HUD_KEY, self.HUD_NAME, sort_order=90):
                # Auto-anchor cockpit HUD to current HMD gaze on first show (or explicit recenter)
                if recenter_req or (hud_anchor == "cockpit" and recenter_pose is None):
                    pose = self._backend.get_hmd_pose()
                    if pose is not None:
                        recenter_pose = pose
                        reason = auto_recenter_reason or ("manual_recenter" if recenter_req else "initial_auto")
                        with self._lock:
                            self._hud_recenter_pose = pose
                            self._dot_recenter_pose = pose
                            self._last_recenter_reason = reason
                        self._logged_no_hmd_pose = False
                        logger.info(
                            "Latched VR cockpit recenter pose (reason=%s, pose=%s, hmd_idle=%s).",
                            reason,
                            _summarize_pose(pose),
                            is_idle,
                        )
                        hud_pose_dirty = True
                    elif not self._logged_no_hmd_pose:
                        self._logged_no_hmd_pose = True
                        logger.warning("VR cockpit auto-anchor skipped: get_hmd_pose() returned None; using raw TrackingUniverseSeated origin.")

                eff_curv = hud_curv if hud_mode in ("normal", "max", "media") else 0.0
                hud_uses_smoothed_hmd = (hud_anchor == "hmd" and hmd_smoothing > 0.0 and self._smoothed_hmd_pose is not None)
                if hud_pose_dirty or self._last_hud_local_mat is None:
                    mat, width_m = resolve_vr_hud_transform(
                        anchor=hud_anchor,
                        depth_m=hud_depth,
                        offset_x=hud_ox,
                        offset_y=hud_oy,
                        hud_mode=hud_mode,
                        vr_scale=hud_scale,
                        recenter_pose=recenter_pose,
                        yaw_deg=hud_yaw,
                        pitch_deg=hud_pitch,
                        roll_deg=hud_roll,
                    )
                    self._last_hud_local_mat = mat
                    self._last_hud_width_m = width_m
                    if not (hud_anchor in ("wrist_left", "wrist_right") and wrist_smoothing > 0.0) and not hud_uses_smoothed_hmd:
                        self._smoothed_hud_world_mat = None
                        self._backend.set_overlay_transform(self.HUD_KEY, hud_anchor, mat, width_m, curvature=eff_curv)

                hud_should_show = True
                ctrl_p_hud = None
                if hud_anchor in ("wrist_left", "wrist_right"):
                    ctrl_p_hud = self._backend.get_controller_pose(hud_anchor)
                    ctrl_tracked = ctrl_p_hud is not None
                    if wrist_auto_hide:
                        hmd_p = self._backend.get_hmd_pose()
                        metrics = compute_wrist_facing_metrics(hmd_p, ctrl_p_hud, self._last_hud_local_mat)
                        hud_should_show = is_wrist_overlay_facing_user(
                            hmd_p,
                            ctrl_p_hud,
                            self._last_hud_local_mat,
                            currently_visible=self._hud_shown_in_vr,
                        )
                        if not ctrl_tracked:
                            wrist_state_tag = "no_controller_pose"
                            wrist_reason = "no_controller_pose"
                        elif hmd_p is None:
                            wrist_state_tag = "no_hmd_pose"
                            wrist_reason = "no_hmd_pose"
                        elif hud_should_show:
                            wrist_state_tag = "tracked_visible"
                            wrist_reason = (
                                f"tracked_visible(facing={metrics[0]:.2f},gaze={metrics[1]:.2f})"
                                if metrics is not None
                                else "tracked_visible"
                            )
                        else:
                            wrist_state_tag = "auto_hidden"
                            wrist_reason = (
                                f"auto_hidden(facing={metrics[0]:.2f},gaze={metrics[1]:.2f})"
                                if metrics is not None
                                else "auto_hidden"
                            )
                    else:
                        hud_should_show = True
                        if ctrl_tracked:
                            wrist_state_tag = "tracked_visible"
                            wrist_reason = "tracked_visible(auto_hide=off)"
                        else:
                            wrist_state_tag = "fallback_no_controller"
                            wrist_reason = "fallback_no_controller"

                    with self._lock:
                        self._wrist_controller_tracked = ctrl_tracked
                        self._wrist_status_reason = wrist_reason

                    if wrist_state_tag != self._last_logged_wrist_state:
                        self._last_logged_wrist_state = wrist_state_tag
                        diag_detail = ""
                        if hasattr(self._backend, "get_diagnostics"):
                            try:
                                diag_detail = str(self._backend.get_diagnostics().get("openvr_controller_diag") or self._backend.get_diagnostics().get("controller_diag") or "")
                            except Exception:
                                diag_detail = ""
                        if wrist_state_tag in ("no_controller_pose", "fallback_no_controller"):
                            logger.warning(
                                "Wrist HUD ('%s') has no tracked controller pose (%s; diag=%s).",
                                hud_anchor,
                                wrist_reason,
                                diag_detail,
                            )
                        else:
                            logger.info(
                                "Wrist HUD ('%s') state -> %s (%s).",
                                hud_anchor,
                                wrist_state_tag,
                                wrist_reason,
                            )
                else:
                    self._last_logged_wrist_state = None
                    with self._lock:
                        self._wrist_controller_tracked = False
                        self._wrist_status_reason = "n/a"

                if hud_should_show:
                    if hud_anchor in ("wrist_left", "wrist_right"):
                        if ctrl_p_hud is not None and wrist_smoothing > 0.0:
                            target_world = _mat34_mul(ctrl_p_hud, self._last_hud_local_mat)
                            self._smoothed_hud_world_mat = smooth_matrix34(
                                self._smoothed_hud_world_mat, target_world, smoothing=wrist_smoothing, dt=dt
                            )
                            self._backend.set_overlay_transform(
                                self.HUD_KEY, "cockpit", self._smoothed_hud_world_mat, self._last_hud_width_m, curvature=eff_curv
                            )
                        elif ctrl_p_hud is None:
                            self._smoothed_hud_world_mat = None
                            fb_mat, fb_w = resolve_vr_hud_transform(
                                anchor="hmd",
                                depth_m=hud_depth,
                                offset_x=hud_ox,
                                offset_y=hud_oy,
                                hud_mode=hud_mode,
                                vr_scale=hud_scale,
                                yaw_deg=hud_yaw,
                                pitch_deg=hud_pitch,
                                roll_deg=hud_roll,
                            )
                            self._backend.set_overlay_transform(
                                self.HUD_KEY, "hmd", fb_mat, fb_w, curvature=eff_curv
                            )
                    elif hud_uses_smoothed_hmd and self._last_hud_local_mat is not None:
                        hud_world = _mat34_mul(self._smoothed_hmd_pose, self._last_hud_local_mat)
                        self._backend.set_overlay_transform(
                            self.HUD_KEY, "cockpit", hud_world, self._last_hud_width_m, curvature=eff_curv
                        )

                    need_initial_hud_show = not self._hud_shown_in_vr
                    if need_initial_hud_show:
                        self._backend.show_overlay(self.HUD_KEY)
                        self._hud_shown_in_vr = True
                        self._hud_refresh_ticks = 3

                    # Re-confirm transform + texture for 3 ticks after show_overlay (startup or
                    # Game Mode hide/re-show) so SteamVR latches the exact saved VR position reliably.
                    if self._hud_refresh_ticks > 0:
                        self._hud_refresh_ticks -= 1
                        if (
                            not (hud_anchor in ("wrist_left", "wrist_right") and (wrist_smoothing > 0.0 or ctrl_p_hud is None))
                            and not hud_uses_smoothed_hmd
                            and self._last_hud_local_mat is not None
                        ):
                            self._backend.set_overlay_transform(
                                self.HUD_KEY, hud_anchor, self._last_hud_local_mat, self._last_hud_width_m, curvature=eff_curv
                            )
                        force_hud_frame = True
                    else:
                        force_hud_frame = False

                    if need_initial_hud_show or opacity_dirty or force_hud_frame:
                        if hasattr(self._backend, "set_overlay_alpha"):
                            self._backend.set_overlay_alpha(self.HUD_KEY, opacity)

                    hud_frame_interval = 0.033 if hud_mode == "media" else 0.08
                    if capture_fn is not None and (need_initial_hud_show or force_hud_frame or (now_t - self._last_hud_frame_t >= hud_frame_interval)):
                        frame = capture_fn()
                        if frame is not None:
                            rgba_bytes, fw, fh = frame
                            self._backend.set_overlay_rgba(self.HUD_KEY, rgba_bytes, fw, fh)
                            self._last_hud_frame_t = now_t
                elif self._hud_shown_in_vr:
                    self._backend.hide_overlay(self.HUD_KEY)
                    self._hud_shown_in_vr = False
                    self._smoothed_hud_world_mat = None
        elif self._hud_shown_in_vr:
            self._backend.hide_overlay(self.HUD_KEY)
            self._hud_shown_in_vr = False
            self._smoothed_hud_world_mat = None

        wrist_smoothed_active = (
            wrist_smoothing > 0.0
            and (
                (self._dot_shown_in_vr and dot_anchor in ("wrist_left", "wrist_right"))
                or (self._hud_shown_in_vr and hud_anchor in ("wrist_left", "wrist_right"))
            )
        )
        hmd_smoothed_active = (
            hmd_smoothing > 0.0
            and (
                (self._dot_shown_in_vr and dot_anchor == "hmd")
                or (self._hud_shown_in_vr and hud_anchor == "hmd")
            )
        )
        if wrist_smoothed_active or hmd_smoothed_active:
            return 0.016  # ~60 Hz buttery-smooth wrist / HMD-locked stabilization
        wrist_active = (
            (want_dot and dot_anchor in ("wrist_left", "wrist_right") and wrist_auto_hide)
            or (want_hud and hud_anchor in ("wrist_left", "wrist_right") and wrist_auto_hide)
        )
        if self._dot_refresh_ticks > 0 or self._hud_refresh_ticks > 0:
            return 0.05
        return 0.06 if (want_hud or wrist_active or (want_dot and resolve_status_bucket(dot_state) != "standby")) else 0.15

    def _loop(self) -> None:
        try:
            while not self._stop_event.is_set():
                wait_s = self.step_once()
                self._stop_event.wait(wait_s)
        finally:
            try:
                self._backend.disconnect()
            except Exception:
                pass
            with self._lock:
                self._connected = False
            self._dot_shown_in_vr = False
            self._hud_shown_in_vr = False


_VR_HUD_SMALL_WORDS = ("slightly", "a little bit", "a little", "a bit", "a touch", "tiny bit", "just a bit")
_VR_HUD_LARGE_WORDS = ("a lot", "way", "far", "much", "significantly")


def parse_vr_hud_voice_command(text: str, agent_name: str = "Soleneth") -> Optional[Dict[str, Any]]:
    """
    Zero-latency pure-Python parser for relative VR HUD voice commands, safety-net
    reset/recenter, and named VR preset switching. Returns None if `text` is not a VR HUD command.
    """
    raw = str(text or "").strip()
    if not raw:
        return None

    low = raw.lower().strip()
    # Strip trailing punctuation
    low = re.sub(r"[.!?,;:]+$", "", low).strip()
    # Strip leading wake phrase / agent name / polite prefix
    ag = re.escape(str(agent_name or "Soleneth").strip().lower() or "soleneth")
    low = re.sub(rf"^(?:hey\s+|ok\s+|okay\s+|hi\s+)?{ag}[\s,:-]+", "", low).strip()
    low = re.sub(r"^(?:please|can you|could you|would you)\s+", "", low).strip()
    if not low:
        return None

    # 1. Safety Net: "reset [the] [vr] hud / overlay"
    if re.fullmatch(r"(?:please\s+)?reset\s+(?:the\s+)?(?:vr\s+)?(?:hud|overlay)(?:\s+position|\s+settings)?", low):
        return {
            "action": "reset",
            "spoken_ack": "VR HUD reset to defaults.",
            "ui_message": "VR HUD reset to default position.",
        }

    # 2. Recenter: "recenter [the] [vr] hud / overlay"
    if re.fullmatch(r"(?:please\s+)?(?:re-?center|center)\s+(?:the\s+)?(?:vr\s+)?(?:hud|overlay)", low):
        return {
            "action": "recenter",
            "spoken_ack": "VR HUD recentered.",
            "ui_message": "VR HUD recentered to your gaze.",
        }

    # 3. Preset switching
    # Explicit HUD/VR preset commands: "switch VR HUD to Combat preset", "load HUD preset Docked", "Docked mode"
    m_preset = re.match(
        r"^(?:switch|change|set|load|activate|use)\s+(?:the\s+)?(?:vr\s+)?(?:hud|overlay)\s+(?:to\s+|preset\s+(?:to\s+)?)?([a-z0-9 _-]{2,32}?)(?:\s+(?:preset|mode))?$",
        low,
    )
    if not m_preset:
        m_preset = re.match(
            r"^(?:switch|change|set|load|activate|use)\s+(?:to\s+)?(?:the\s+)?([a-z0-9 _-]{2,32}?)\s+(?:vr\s+)?(?:hud\s+)?preset$",
            low,
        )
    if not m_preset:
        # Built-in quick mode phrases: "Docked mode", "Exploration preset", "On Foot mode";
        # require explicit HUD/VR/overlay context for "combat mode" so bound game toggles are not shadowed.
        m_preset = re.match(
            r"^(exploration|docked|on\s+foot)\s+(?:vr\s+)?(?:hud\s+)?(?:preset|mode)$",
            low,
        )
    if not m_preset:
        m_preset = re.match(
            r"^(combat)\s+(?:vr\s+)?(?:hud\s+)?preset$",
            low,
        )
    if not m_preset:
        m_preset = re.match(
            r"^(?:(?:vr|hud|overlay)\s+(combat)\s+mode|(combat)\s+(?:vr|hud|overlay)\s+mode)$",
            low,
        )
    if m_preset:
        preset_name = (
            next((g for g in m_preset.groups() if g), "")
            if len(m_preset.groups()) > 1
            else (m_preset.group(1) or "")
        ).strip()
        if preset_name:
            return {
                "action": "preset",
                "preset_name": preset_name,
                "spoken_ack": f"Switched VR HUD to {preset_name.title()} preset.",
                "ui_message": f"VR HUD preset: {preset_name.title()}",
            }

    # Explicit scale percentage command: "scale down 10%" / "scale up 15 percent" / "scale the HUD down 10%"
    m_scale_pct_early = re.fullmatch(
        r"scale\s+(?:(?:the\s+)?(?:vr\s+)?(?:hud|overlay)\s+)?(up|down)\s+(?:by\s+)?(\d+(?:\.\d+)?)\s*(?:%|percent)",
        low,
    )
    if m_scale_pct_early:
        direction = 1.0 if m_scale_pct_early.group(1) == "up" else -1.0
        pct = float(m_scale_pct_early.group(2)) / 100.0
        delta = round(direction * pct, 4)
        return {
            "action": "nudge",
            "deltas": {"d_scale": delta},
            "spoken_ack": f"HUD scaled {'up' if direction > 0 else 'down'}.",
            "ui_message": f"VR HUD scale {delta:+.2f}x",
        }

    # All relative spatial/opacity/rotation commands must explicitly reference HUD / overlay
    if not re.search(r"\b(?:hud|overlay)\b", low):
        return None

    # Reject interrogatives/questions (e.g. "Why is my HUD so dim?", "Is my HUD too dim?")
    raw_trimmed = str(text or "").strip()
    if raw_trimmed.endswith("?") or re.match(
        r"^(?:why|what|how|where|when|who|is|are|was|were|do|does|did|should|could|would|can\s+you\s+tell)\b",
        low,
    ):
        return None

    # Determine magnitude bucket
    pos_step = 0.10
    scale_step = 0.10
    angle_step = 8.0
    opacity_step = 0.15
    mag_label = ""
    for w in _VR_HUD_SMALL_WORDS:
        if re.search(rf"\b{re.escape(w)}\b", low):
            pos_step, scale_step, angle_step, opacity_step = 0.04, 0.05, 3.0, 0.08
            mag_label = "slightly "
            break
    else:
        for w in _VR_HUD_LARGE_WORDS:
            if re.search(rf"\b{re.escape(w)}\b", low):
                pos_step, scale_step, angle_step, opacity_step = 0.22, 0.20, 15.0, 0.25
                mag_label = "farther "
                break

    # 4. Opacity: imperative phrases only ("make the HUD [slightly] more transparent / dimmer / brighter / more opaque")
    _opacity_imp = re.match(
        r"^(?:make|set|turn|adjust|dim|brighten|fade|darken|lighten|increase|decrease|lower|raise|more|less)\b",
        low,
    ) or re.match(
        r"^(?:the\s+)?(?:vr\s+)?(?:hud|overlay)\s+(?:more\s+|less\s+|slightly\s+|a\s+lot\s+)?(?:transparent|dimmer|dim|fainter|brighter|opaque|clearer)\b",
        low,
    )
    if _opacity_imp and re.search(r"\b(?:more\s+transparent|less\s+opaque|dimmer|dim|fainter|transparent)\b", low):
        return {
            "action": "nudge",
            "deltas": {"d_opacity": round(-opacity_step, 3)},
            "spoken_ack": "HUD dimmed.",
            "ui_message": f"VR HUD opacity {int(round(-opacity_step * 100)):+d}%",
        }
    if _opacity_imp and re.search(r"\b(?:brighter|more\s+opaque|less\s+transparent|clearer|opaque)\b", low):
        return {
            "action": "nudge",
            "deltas": {"d_opacity": round(opacity_step, 3)},
            "spoken_ack": "HUD brightened.",
            "ui_message": f"VR HUD opacity {int(round(opacity_step * 100)):+d}%",
        }

    # 5. Scale: "scale [the HUD] up/down [N%]" or "make the HUD [slightly] bigger/smaller"
    m_scale_pct = re.search(r"\bscale\s+(?:(?:the\s+)?(?:vr\s+)?(?:hud|overlay)\s+)?(up|down)\s+(?:by\s+)?(\d+(?:\.\d+)?)\s*(?:%|percent)\b", low)
    if m_scale_pct:
        direction = 1.0 if m_scale_pct.group(1) == "up" else -1.0
        pct = float(m_scale_pct.group(2)) / 100.0
        delta = round(direction * pct, 4)
        return {
            "action": "nudge",
            "deltas": {"d_scale": delta},
            "spoken_ack": f"HUD scaled {'up' if direction > 0 else 'down'}.",
            "ui_message": f"VR HUD scale {delta:+.2f}x",
        }
    if re.search(r"\b(?:bigger|larger|scale\s+(?:(?:the\s+)?(?:vr\s+)?(?:hud|overlay)\s+)?up|enlarge|increase\s+size)\b", low):
        return {
            "action": "nudge",
            "deltas": {"d_scale": scale_step},
            "spoken_ack": "HUD scaled up.",
            "ui_message": f"VR HUD scale +{scale_step:.2f}x",
        }
    if re.search(r"\b(?:smaller|scale\s+(?:(?:the\s+)?(?:vr\s+)?(?:hud|overlay)\s+)?down|shrink|decrease\s+size)\b", low):
        return {
            "action": "nudge",
            "deltas": {"d_scale": -scale_step},
            "spoken_ack": "HUD scaled down.",
            "ui_message": f"VR HUD scale -{scale_step:.2f}x",
        }

    # 6. Rotation: "tilt/angle/turn [the] [vr] hud [mag] (up|down|left|right)" or "roll/bank hud (left|right)"
    if re.search(r"\b(?:roll|bank)\b", low):
        if re.search(r"\bleft\b", low):
            return {
                "action": "nudge",
                "deltas": {"d_roll": angle_step},
                "spoken_ack": "HUD rolled left.",
                "ui_message": f"VR HUD roll +{angle_step:.0f}°",
            }
        if re.search(r"\bright\b", low):
            return {
                "action": "nudge",
                "deltas": {"d_roll": -angle_step},
                "spoken_ack": "HUD rolled right.",
                "ui_message": f"VR HUD roll -{angle_step:.0f}°",
            }
    if re.search(r"\b(?:tilt|angle|turn|rotate|pitch|yaw)\b", low):
        if re.search(r"\bup\b", low):
            return {
                "action": "nudge",
                "deltas": {"d_pitch": angle_step},
                "spoken_ack": "HUD tilted up.",
                "ui_message": f"VR HUD pitch +{angle_step:.0f}°",
            }
        if re.search(r"\bdown\b", low):
            return {
                "action": "nudge",
                "deltas": {"d_pitch": -angle_step},
                "spoken_ack": "HUD tilted down.",
                "ui_message": f"VR HUD pitch -{angle_step:.0f}°",
            }
        if re.search(r"\bleft\b", low):
            return {
                "action": "nudge",
                "deltas": {"d_yaw": angle_step},
                "spoken_ack": "HUD angled left.",
                "ui_message": f"VR HUD yaw +{angle_step:.0f}°",
            }
        if re.search(r"\bright\b", low):
            return {
                "action": "nudge",
                "deltas": {"d_yaw": -angle_step},
                "spoken_ack": "HUD angled right.",
                "ui_message": f"VR HUD yaw -{angle_step:.0f}°",
            }

    # 7. Depth: "push/move/bring/pull [the] [vr] hud [mag] (back|further|farther|away|closer|forward|nearer)"
    if re.search(r"\b(?:back|further|farther|away)\b", low):
        return {
            "action": "nudge",
            "deltas": {"dz": pos_step},
            "spoken_ack": f"Moved HUD {mag_label}back.",
            "ui_message": f"VR HUD depth +{pos_step:.2f} m",
        }
    if re.search(r"\b(?:closer|forward|nearer)\b", low):
        return {
            "action": "nudge",
            "deltas": {"dz": -pos_step},
            "spoken_ack": f"Brought HUD {mag_label}closer.",
            "ui_message": f"VR HUD depth -{pos_step:.2f} m",
        }

    # 8. Lateral & vertical translation: "move/nudge/shift [the] [vr] hud [mag] (left|right|up|down)" or "raise/lower [the] hud"
    if re.search(r"\bleft\b", low):
        return {
            "action": "nudge",
            "deltas": {"dx": -pos_step},
            "spoken_ack": f"Moved HUD {mag_label}left.",
            "ui_message": f"VR HUD X -{pos_step:.2f} m",
        }
    if re.search(r"\bright\b", low):
        return {
            "action": "nudge",
            "deltas": {"dx": pos_step},
            "spoken_ack": f"Moved HUD {mag_label}right.",
            "ui_message": f"VR HUD X +{pos_step:.2f} m",
        }
    if re.search(r"\b(?:up|higher)\b", low) or re.search(r"\braise\b", low):
        return {
            "action": "nudge",
            "deltas": {"dy": pos_step},
            "spoken_ack": f"Moved HUD {mag_label}up.",
            "ui_message": f"VR HUD Y +{pos_step:.2f} m",
        }
    if re.search(r"\b(?:down|lower)\b", low):
        return {
            "action": "nudge",
            "deltas": {"dy": -pos_step},
            "spoken_ack": f"Moved HUD {mag_label}down.",
            "ui_message": f"VR HUD Y -{pos_step:.2f} m",
        }

    return None
