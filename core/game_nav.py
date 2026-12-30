"""
Soleneth - Universal Vision-Action Game Agent & HUD Discovery Engine
Game-agnostic closed-loop observation engine that dynamically reads HUD legends,
evaluates viewports, executes physical primitives (pan, zoom, click), and verifies goals.
"""

import io
import re
import time
import json
from typing import Optional, Tuple, Dict, Any, List, Callable
import mss
from PIL import Image, ImageGrab

from core.logger import get_logger
from core.screen_stream import ensure_thread_desktop

logger = get_logger("GameNav")
from tools.os_controls import (
    pulse_key,
    move_cursor_to_point,
    click_mouse,
    drag_viewport,
    zoom_viewport,
    send_directinput_key,
    send_directinput_combo,
    move_mouse_absolute,
    click_mouse_button,
    drag_mouse_relative,
    send_gamepad_button
)


def should_target_next_hop_instead_of_plot(hop_res: Any, telemetry_state: Optional[Dict[str, Any]] = None) -> bool:
    """
    Determines whether plotting the next waypoint should click 'Set Target' directly
    (single-jump hops, bypassing Elite's A* route solver & 3D camera pan) instead of
    'Plot Route' (multi-jump legs, macro spines, carriers, or out-of-range off-route recovery).
    """
    if not isinstance(hop_res, dict):
        return False
    active_rt = str(hop_res.get("active_route_type") or "").strip().lower()
    cur_hop = hop_res.get("active_next_hop")
    if not active_rt or active_rt == "carrier" or not isinstance(cur_hop, dict):
        return False

    tel: Dict[str, Any] = dict(hop_res.get("telemetry") or {})
    if isinstance(telemetry_state, dict):
        for k, v in telemetry_state.items():
            if v is not None and v != "":
                tel[k] = v

    cur_sys = str(tel.get("star_system") or "").strip()
    routes_map = hop_res.get("routes") if isinstance(hop_res.get("routes"), dict) else {}
    rt_route = routes_map.get(active_rt) if isinstance(routes_map.get(active_rt), dict) else {}
    hops_list = rt_route.get("hops") if isinstance(rt_route.get("hops"), list) else []

    def _first_positive_float(*vals: Any) -> float:
        for v in vals:
            if v is None or v == "":
                continue
            try:
                f = float(v)
                if f > 0.0:
                    return f
            except (TypeError, ValueError):
                continue
        return 0.0

    if active_rt == "cargo":
        jump_range = _first_positive_float(
            tel.get("laden_jump_range"),
            tel.get("current_jump_range"),
            tel.get("jump_range_ly"),
            tel.get("max_jump_range"),
        )
    else:
        jump_range = _first_positive_float(
            tel.get("current_jump_range"),
            tel.get("laden_jump_range"),
            tel.get("jump_range_ly"),
            tel.get("max_jump_range"),
            rt_route.get("safe_jump_range"),
        )

    boost_mult = _first_positive_float(
        tel.get("fsd_boost_multiplier"),
        rt_route.get("supercharge_multiplier"),
    )
    if boost_mult <= 0.0:
        ship_blob = f"{tel.get('ship_type') or ''} {tel.get('ship_name') or ''}".lower()
        if bool(tel.get("has_mkii_fsd")) or "caspian" in ship_blob or "explorer_nx" in ship_blob:
            boost_mult = 6.0
        else:
            boost_mult = 4.0

    if isinstance(telemetry_state, dict) and "fsd_supercharged" in telemetry_state and telemetry_state["fsd_supercharged"] is not None:
        is_supercharged = bool(telemetry_state["fsd_supercharged"])
    else:
        is_supercharged = bool(tel.get("fsd_supercharged") or tel.get("is_supercharged"))

    prev_hop: Dict[str, Any] = {}
    prev_sys = ""
    cur_hop_sys = str(cur_hop.get("system") or "").strip()
    cur_idx = cur_hop.get("index")
    matched_idx: Optional[int] = None
    if cur_idx is not None and hops_list:
        for i, h in enumerate(hops_list):
            if isinstance(h, dict) and h.get("index") == cur_idx:
                matched_idx = i
                break
    if matched_idx is None and cur_hop_sys and hops_list:
        for i, h in enumerate(hops_list):
            if isinstance(h, dict) and str(h.get("system") or "").strip().lower() == cur_hop_sys.lower() and h.get("status") != "completed":
                matched_idx = i
                break
    if matched_idx is not None and matched_idx > 0 and isinstance(hops_list[matched_idx - 1], dict):
        prev_hop = hops_list[matched_idx - 1]
        prev_sys = str(prev_hop.get("system") or "").strip()

    is_on_route = (not prev_sys) or (not cur_sys) or (cur_sys.lower() == prev_sys.lower())

    if active_rt == "neutron":
        if cur_hop.get("is_macro_spine"):
            return False
        raw_j = cur_hop.get("jumps_to_next")
        if raw_j is not None:
            try:
                if int(raw_j) > 1:
                    return False
            except (TypeError, ValueError):
                pass
        if is_on_route:
            try:
                dist_ly = float(cur_hop.get("distance_ly") or 0.0)
            except (TypeError, ValueError):
                dist_ly = 0.0
            if dist_ly > 0.0 and jump_range > 0.5:
                at_neutron_star = str(tel.get("star_class") or "").strip().upper() == "N" or bool(prev_hop.get("is_neutron"))
                can_boost = is_supercharged or at_neutron_star
                allowed_range = (jump_range * max(1.0, boost_mult)) if can_boost else jump_range
                return dist_ly <= allowed_range
            return True
        cur_star_pos = tel.get("star_pos")
        hop_coords = cur_hop.get("coords") if cur_hop.get("coords") is not None else cur_hop.get("star_pos")
        if (
            isinstance(cur_star_pos, list)
            and len(cur_star_pos) == 3
            and isinstance(hop_coords, list)
            and len(hop_coords) == 3
            and jump_range > 0.5
        ):
            try:
                dx = float(cur_star_pos[0]) - float(hop_coords[0])
                dy = float(cur_star_pos[1]) - float(hop_coords[1])
                dz = float(cur_star_pos[2]) - float(hop_coords[2])
                actual_dist = (dx * dx + dy * dy + dz * dz) ** 0.5
                safe_base = jump_range - 0.5
                is_boosted = is_supercharged or str(tel.get("star_class") or "").strip().upper() == "N"
                allowed_range = safe_base * max(1.0, boost_mult) if is_boosted else safe_base
                return actual_dist <= allowed_range
            except (TypeError, ValueError):
                return False
        return False

    if active_rt in ("cargo", "xeno", "riches", "shadow"):
        try:
            dist_ly = float(cur_hop.get("distance_ly") or 0.0)
        except (TypeError, ValueError):
            dist_ly = 0.0
        return bool(is_on_route and dist_ly > 0.0 and jump_range > 0.5 and dist_ly <= (jump_range - 0.5))

    return False


def _is_launcher_exe(name: str) -> bool:
    """Returns True if an executable or process name looks like a launcher (e.g. EDLaunch.exe)."""
    base = str(name or "").strip().replace("\\", "/").rsplit("/", 1)[-1].lower()
    if not base:
        return False
    stem = base[:-4] if base.endswith(".exe") else base
    return stem.endswith("launch") or stem.endswith("launcher")


def resolve_preferred_game_process(
    profile: Optional[Dict[str, Any]] = None,
    module_data: Optional[Dict[str, Any]] = None,
    fallback: str = "",
) -> str:
    """
    Resolves the preferred runtime executable/process target for window lookup and focus.
    Prefers non-launcher `.exe` entries from profile/module `executables` when the
    profile's `process_name` is blank or points at a launcher (e.g. EDLaunch.exe).
    """
    prof = profile if isinstance(profile, dict) else {}
    mod = module_data if isinstance(module_data, dict) else {}

    primary = str(prof.get("process_name") or prof.get("executable") or "").strip()
    exe_candidates: List[str] = []
    for src in (prof.get("executables") or [], mod.get("executables") or []):
        if isinstance(src, (list, tuple)):
            for item in src:
                s = str(item or "").strip()
                if s and s not in exe_candidates:
                    exe_candidates.append(s)

    if not primary or _is_launcher_exe(primary):
        for cand in exe_candidates:
            if cand.lower().endswith(".exe") and not _is_launcher_exe(cand):
                return cand
        for cand in exe_candidates:
            if not _is_launcher_exe(cand):
                return cand

    if primary:
        return primary
    disp = str(prof.get("display_name") or "").strip()
    return disp or str(fallback or "").strip()


class UniversalGameNavigator:
    """
    Game-agnostic agent that autonomously inspects UI legends,
    evaluates viewports, executes physical primitives, and verifies outcomes.
    """

    def __init__(
        self,
        client=None,
        model_endpoint: str = "gemini-helium",
        target_process: str = "",
        map_controls: Optional[Dict[str, Any]] = None,
        game_name: str = "",
        keybinds: Optional[Dict[str, Any]] = None,
        telemetry_adapter=None,
    ):
        from core.model_discovery import resolve_model_profile
        self.client = client
        self.model_endpoint = resolve_model_profile(model_endpoint, default_model="gemini-helium")[0]
        self.target_process = target_process
        self.map_controls = map_controls or {}
        self.game_name = (game_name or "").strip()
        self.keybinds = keybinds or {}
        self.telemetry_adapter = telemetry_adapter
        self._last_capture_origin: Tuple[int, int] = (0, 0)

    def _resolve_target_hwnd_and_candidate(self, target_process: Optional[str] = None) -> Tuple[Optional[int], str]:
        """Resolves the active game window HWND and matching process candidate (preferring non-launcher siblings)."""
        proc = str(target_process or getattr(self, "target_process", "") or "").strip()
        if not proc:
            return None, ""
        candidates: List[str] = []
        if _is_launcher_exe(proc):
            try:
                from core.game_manager import _get_paired_executables
                for sib in _get_paired_executables(proc):
                    s = str(sib or "").strip()
                    if s and not _is_launcher_exe(s) and s not in candidates:
                        candidates.append(s)
            except Exception:
                pass
        if proc not in candidates:
            candidates.append(proc)
        try:
            import win32gui
            from tools.os_controls import find_window_hwnd

            for cand in candidates:
                hwnd = find_window_hwnd(cand)
                if hwnd and win32gui.IsWindow(hwnd):
                    return int(hwnd), cand
        except Exception:
            pass
        return None, ""

    def _resolve_target_hwnd(self, target_process: Optional[str] = None) -> Optional[int]:
        """Resolves the active game window HWND for `target_process`."""
        hwnd, _ = self._resolve_target_hwnd_and_candidate(target_process)
        return hwnd

    def _get_target_window_rect(self, target_process: Optional[str] = None) -> Optional[Tuple[int, int, int, int]]:
        """Returns `(left, top, right, bottom)` for the non-minimized game window, or None if unavailable."""
        hwnd = self._resolve_target_hwnd(target_process)
        if not hwnd:
            return None
        try:
            import win32gui
            if not win32gui.IsWindow(hwnd) or win32gui.IsIconic(hwnd):
                return None
            l, t, r, b = win32gui.GetWindowRect(hwnd)
            if r > l and b > t:
                return (int(l), int(t), int(r), int(b))
        except Exception:
            pass
        return None

    def _is_point_inside_game_window(
        self,
        px: int,
        py: int,
        target_process: Optional[str] = None,
    ) -> Tuple[bool, Optional[Tuple[int, int, int, int]]]:
        """
        Checks whether absolute desktop coordinates `(px, py)` fall inside the game window bounds.
        Returns `(is_inside, rect)`; if no window rect is resolvable (e.g. non-Windows or headless tests),
        returns `(True, None)` so callers degrade gracefully.
        """
        rect = self._get_target_window_rect(target_process)
        if rect is None:
            return True, None
        l, t, r, b = rect
        m = 2 if (r - l) > 20 and (b - t) > 20 else 0
        return ((l + m) <= px <= (r - m) and (t + m) <= py <= (b - m)), rect

    def _focus_game_window_safe(
        self,
        target_process: Optional[str] = None,
        wait_sec: float = 0.15,
    ) -> Dict[str, Any]:
        """
        Safely focuses the active game window without auto-launching or disrupting focus
        when the game window is already in the foreground.
        """
        proc = str(target_process or getattr(self, "target_process", "") or "").strip()
        if not proc:
            return {"status": "skipped"}

        hwnd, matched_cand = self._resolve_target_hwnd_and_candidate(proc)
        if hwnd:
            try:
                import win32gui
                if win32gui.GetForegroundWindow() == hwnd:
                    title = ""
                    try:
                        title = win32gui.GetWindowText(hwnd) or ""
                    except Exception:
                        pass
                    logger.info(
                        "[GAME_NAV] Target window already foreground: proc=%r hwnd=%s title=%r",
                        matched_cand or proc,
                        hwnd,
                        title,
                    )
                    return {"status": "already_focused", "hwnd": hwnd, "title": title}
            except Exception:
                pass

        focus_target = matched_cand if (matched_cand and matched_cand != proc) else proc
        try:
            from tools.os_controls import focus_window
            res = focus_window(focus_target, auto_launch=False)
        except Exception as e:
            logger.debug("[GAME_NAV] Focus window attempt failed for %r: %s", focus_target, e)
            return {"status": "error", "message": str(e)}

        status = res.get("status") if isinstance(res, dict) else ("success" if res else "unknown")
        focused_hwnd = res.get("hwnd") if isinstance(res, dict) else hwnd
        focused_title = res.get("title") if isinstance(res, dict) else ""
        logger.info(
            "[GAME_NAV] Focus target=%r -> status=%s hwnd=%s title=%r",
            focus_target,
            status,
            focused_hwnd,
            focused_title,
        )
        if wait_sec > 0 and status in ("success", "warning"):
            time.sleep(wait_sec)
        return res if isinstance(res, dict) else {"status": status}

    def _resolve_target_monitor(self, sct) -> Dict[str, int]:
        """
        Resolves the monitor dictionary containing the active game window (if `target_process`
        is open on a secondary monitor), falling back cleanly to the primary monitor.
        """
        monitors = getattr(sct, "monitors", None) or []
        if len(monitors) <= 1:
            return monitors[0] if monitors else {"left": 0, "top": 0, "width": 1920, "height": 1080}

        default_mon = monitors[1]
        proc = (self.target_process or "").strip()
        if not proc:
            return default_mon

        try:
            rect = self._get_target_window_rect(proc)
            if rect:
                l, t, r, b = rect
                cx = (l + r) // 2
                cy = (t + b) // 2
                for mon in monitors[1:]:
                    ml, mt = mon["left"], mon["top"]
                    if ml <= cx < ml + mon["width"] and mt <= cy < mt + mon["height"]:
                        return mon
        except Exception:
            pass
        return default_mon

    def _norm_to_screen_px(self, x_norm: float, y_norm: float, width: int, height: int) -> Tuple[int, int]:
        """Converts normalized 0-1000 viewport coordinates to absolute desktop physical coordinates."""
        ox, oy = self._last_capture_origin
        px = ox + int((float(x_norm) / 1000.0) * width)
        py = oy + int((float(y_norm) / 1000.0) * height)
        return px, py

    def _build_low_latency_json_config(self, fast_mode: bool = False):
        """Returns a low-latency JSON GenerateContentConfig (temperature=0.0, minimal/zero thinking)."""
        try:
            from google.genai import types
            from core.model_discovery import build_thinking_config, resolve_model_profile

            cfg_kwargs: Dict[str, Any] = {
                "response_mime_type": "application/json",
                "temperature": 0.0,
                "max_output_tokens": 900,
            }
            # Always disable thinking on structured UI vision JSON steps so thinking tokens
            # never truncate the JSON response (and keep vision steps fast & cheap).
            base_ep, _ = resolve_model_profile(self.model_endpoint, default_model="gemini-3.8-flash")
            think_cfg = build_thinking_config(base_ep, thinking_level="none", thinking_budget=0)
            if think_cfg is None and hasattr(types, "ThinkingConfig"):
                think_cfg = types.ThinkingConfig(thinking_budget=0)
            if think_cfg is not None:
                cfg_kwargs["thinking_config"] = think_cfg
            return types.GenerateContentConfig(**cfg_kwargs)
        except Exception:
            return {"response_mime_type": "application/json", "temperature": 0.0}

    def _call_vision_json(
        self,
        img_bytes: bytes,
        prompt: str,
        fast_mode: bool = False,
        resolution: str = "medium",
        sub_action: str = "vision_step",
        loop_step: int = 1,
        roi_bbox: Optional[Tuple[float, float, float, float]] = None,
    ) -> Dict[str, Any]:
        """
        Executes a low-latency structured-JSON multimodal call with explicit per-image
        `media_resolution` ('low' ~280 tok, 'medium' ~560 tok default, 'high' ~1,120 tok OCR only),
        optional ROI panel cropping, automatic single-retry flex from 'medium' -> 'high' if text
        is reported unreadable, and `cockpit_control` cost attribution.
        """
        from core.api_telemetry import api_feature_context, crop_image_roi, make_image_part

        work_bytes = crop_image_roi(img_bytes, roi_bbox) if roi_bbox else img_bytes

        def _invoke(res_level: str, step_idx: int) -> Dict[str, Any]:
            part = make_image_part(work_bytes, resolution=res_level, mime_type="image/jpeg")
            contents = [part, prompt]
            with api_feature_context("cockpit_control", sub_action, loop_step=step_idx, keep_latest_images=1):
                res = self.client.models.generate_content(
                    model=self.model_endpoint,
                    contents=contents,
                    config=self._build_low_latency_json_config(fast_mode=fast_mode),
                )
            raw_text = res.text.strip() if res and hasattr(res, "text") and res.text else ""
            if raw_text.startswith("```"):
                raw_text = re.sub(r"^```(?:json)?\s*", "", raw_text)
                raw_text = re.sub(r"\s*```$", "", raw_text)
            return json.loads(raw_text) if raw_text else {}

        parsed = _invoke(resolution, loop_step)
        # Automatic single retry flexing medium -> high ONLY if the model reports text was unreadable
        if (
            str(resolution).lower() == "medium"
            and isinstance(parsed, dict)
            and bool(parsed.get("unreadable"))
        ):
            parsed = _invoke("high", loop_step)
        return parsed

    def _fetch_landmark_web_context(self, landmark_description: str) -> str:
        """
        Optionally fetches a concise 1-2 sentence regional bearing hint via Google Search
        so fog-of-war / unmarked landmarks (e.g. 'Legendary Bear') can be dead-reckoned accurately.
        """
        if not self.client or not self.game_name or not landmark_description:
            return ""
        try:
            from google.genai import types

            cfg_kwargs: Dict[str, Any] = {
                "tools": [types.Tool(google_search=types.GoogleSearch())],
                "temperature": 0.0,
            }
            if hasattr(types, "ThinkingConfig"):
                try:
                    cfg_kwargs["thinking_config"] = types.ThinkingConfig(thinking_level="low")
                except Exception:
                    pass
            prompt = (
                f'In the video game "{self.game_name}", where on the world map is "{landmark_description}" located? '
                f"Reply in 1-2 short sentences naming the region/province, nearby major landmarks, and cardinal direction."
            )
            from core.api_telemetry import api_feature_context
            with api_feature_context("game_web_inquiry", "landmark_bearing"):
                res = self.client.models.generate_content(
                    model=self.model_endpoint,
                    contents=prompt,
                    config=types.GenerateContentConfig(**cfg_kwargs),
                )
            return (res.text or "").strip() if res and hasattr(res, "text") else ""
        except Exception:
            return ""

    def capture_viewport(self, max_dim: int = 1280) -> tuple[bytes, int, int]:
        """
        Captures the monitor containing the active game window (multi-monitor aware),
        downscales the JPEG to `<= max_dim` for low-latency vision grounding, and returns
        `(jpeg_bytes, viewport_width, viewport_height)` while recording `_last_capture_origin`.
        """
        ensure_thread_desktop()
        try:
            with mss.mss() as sct:
                monitor = self._resolve_target_monitor(sct)
                shot = sct.grab(monitor)
                img = Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")
                orig_w, orig_h = monitor["width"], monitor["height"]
                self._last_capture_origin = (int(monitor.get("left", 0)), int(monitor.get("top", 0)))
                if max_dim and max(img.size) > max_dim:
                    img.thumbnail((max_dim, max_dim), Image.Resampling.LANCZOS)
                buf = io.BytesIO()
                img.save(buf, format="JPEG", quality=80)
                return buf.getvalue(), orig_w, orig_h
        except Exception:
            try:
                img = ImageGrab.grab()
                w, h = img.size
                self._last_capture_origin = (0, 0)
                if max_dim and max(img.size) > max_dim:
                    img.thumbnail((max_dim, max_dim), Image.Resampling.LANCZOS)
                buf = io.BytesIO()
                img.save(buf, format="JPEG", quality=80)
                return buf.getvalue(), w, h
            except Exception:
                self._last_capture_origin = (0, 0)
                return b"", 1920, 1080

    def discover_hud_controls(self, img_bytes: bytes) -> Dict[str, Any]:
        """
        Reads visible UI hints, button prompts, and legends on the screen.
        Determines how to center, pan, zoom, and place waypoints dynamically.
        """
        prompt = """
        Examine this active game screen and read all visible UI prompts, legends, or footer tooltips.
        Identify the controls for:
        1. "waypoint": The mouse click or key used to place a pin or destination (e.g., "right_click", "left_click", or a key name).
        2. "pan": The mouse button used to pan/drag the map canvas (e.g. "right", "left", or "middle").
        3. "center_player": The key used to snap back to the player character or origin, if visible.
        4. "zoom": The method used to zoom ("mouse_wheel" or specific buttons).
        5. "close_map": Key or button to exit.

        Return strictly a JSON object:
        {
            "waypoint_button": "right" or "left" or null,
            "pan_button": "right" or "left" or null,
            "center_player_key": "r" or null,
            "zoom_method": "mouse_wheel",
            "detected_prompts": ["list of text prompts seen"]
        }
        """
        if not self.client:
            return {"waypoint_button": "right", "pan_button": "right", "center_player_key": None, "zoom_method": "mouse_wheel"}

        try:
            parsed = self._call_vision_json(img_bytes, prompt)
            if "pan_button" not in parsed or not parsed["pan_button"]:
                parsed["pan_button"] = "right"
            return parsed
        except Exception as e:
            print(f"[WARN] [NAV_DISCOVERY] HUD read error: {e}")
            return {"waypoint_button": "right", "pan_button": "right", "center_player_key": None, "zoom_method": "mouse_wheel"}

    def evaluate_viewport_step(
        self,
        img_bytes: bytes,
        target_description: str,
        web_context: str = ""
    ) -> Dict[str, Any]:
        """
        Observes the screen and reasons about the next best physical action.
        Supports dead-reckoning projection into fog-of-war / uncharted regions.
        """
        prompt = f"""
        You are an autonomous game copilot navigating an in-game interface.
        Goal: Locate and place a marker on "{target_description}".
        
        Additional Background/Intel:
        {web_context or "None provided."}

        Look at the current screen capture:
        1. If the target landmark/POI is visible, return its normalized coordinates (0-1000) and action "CLICK_TARGET".
        2. If the target landmark is inside an UNCHARTED or FOG-OF-WAR area where the specific icon is hidden:
           - Look for the parent regional label (e.g. province name), border, or nearest visible landmark.
           - Estimate the projected point inside that territory (dead-reckoning).
           - Return action "CLICK_TARGET" with the estimated coordinates and note "DEAD_RECKONING" in analysis.
        3. If the viewport is zoomed in too far to see the territory, recommend action "ZOOM_OUT".
        4. If you see the general territory or a regional clue in a specific direction, recommend action "PAN" with direction (north, south, east, west) and distance.
        5. If you have arrived at the centered target region, recommend action "ZOOM_IN" to get precision.
        6. If a marker was just placed, evaluate whether it accurately landed on or near the target. If accurate, return action "VERIFIED_DONE".

        Return ONLY a JSON object:
        {{
            "analysis": "Brief 1-sentence assessment of current view (note if dead-reckoning was used)",
            "action": "CLICK_TARGET" | "ZOOM_OUT" | "ZOOM_IN" | "PAN" | "CENTER_ORIGIN" | "VERIFIED_DONE",
            "point": [y_normalized, x_normalized] or null,
            "pan_direction": "north" | "south" | "east" | "west" | null,
            "magnitude": integer (e.g. 3-6 for zoom notches, 200-400 for pan pixels)
        }}
        """
        if not self.client:
            return {"action": "VERIFIED_DONE"}

        try:
            return self._call_vision_json(img_bytes, prompt)
        except Exception as e:
            print(f"[ERROR] [NAV_EVAL] Vision evaluation failed: {e}")
            return {"action": "VERIFIED_DONE"}

    def run_vision_navigation_loop(
        self,
        target_description: str,
        web_context: str = "",
        max_iterations: int = 6
    ) -> Dict[str, Any]:
        """
        Adaptive observe-reason-act-verify loop.
        Learns UI controls on the fly and adjusts until the goal is verified.
        """
        print(f"[INFO] [NAV_LOOP] Starting autonomous vision navigation for: '{target_description}'")

        # 0. Enrich unmarked landmarks with a quick regional web hint if none provided
        effective_web_context = (web_context or "").strip()
        if not effective_web_context and self.game_name:
            effective_web_context = self._fetch_landmark_web_context(target_description)

        # 1. Capture initial frame and discover HUD controls
        frame_bytes, width, height = self.capture_viewport()
        hud_info = self.discover_hud_controls(frame_bytes)
        print(f"[INFO] [NAV_LOOP] Discovered HUD Controls: {hud_info}")

        ctrl = getattr(self, "map_controls", {}) or {}
        waypoint_cfg = ctrl.get("marker_method")
        if waypoint_cfg == "left_click":
            waypoint_btn = "left"
        elif waypoint_cfg == "right_click":
            waypoint_btn = "right"
        else:
            waypoint_btn = hud_info.get("waypoint_button") or "right"

        pan_cfg = ctrl.get("pan_method")
        if pan_cfg == "left_drag":
            pan_btn = "left"
        elif pan_cfg == "right_drag":
            pan_btn = "right"
        else:
            pan_btn = hud_info.get("pan_button") or "left"

        center_key = ctrl.get("center_player_key") or hud_info.get("center_player_key")

        # Anchor origin if a key was spotted
        if center_key:
            pulse_key(center_key)
            time.sleep(0.3)

        # 2. Iterative Exploration Loop
        for iteration in range(1, max_iterations + 1):
            frame_bytes, width, height = self.capture_viewport()
            decision = self.evaluate_viewport_step(frame_bytes, target_description, effective_web_context)
            action = decision.get("action")
            print(f"[LOOP #{iteration}] Assessment: {decision.get('analysis')} | Action: {action}")

            if action == "VERIFIED_DONE":
                return {"status": "success", "iterations": iteration, "target": target_description}

            elif action == "ZOOM_OUT":
                notches = decision.get("magnitude", 5)
                zoom_viewport(-abs(notches))
                time.sleep(0.4)

            elif action == "ZOOM_IN":
                notches = decision.get("magnitude", 4)
                zoom_viewport(abs(notches))
                time.sleep(0.4)

            elif action == "PAN":
                direction = decision.get("pan_direction", "north")
                dist = decision.get("magnitude", 300)
                if ctrl.get("preferred_input") == "gamepad":
                    from tools.os_controls import send_gamepad_stick
                    stick_map = {
                        "north": (0.0, 1.0),
                        "south": (0.0, -1.0),
                        "east": (1.0, 0.0),
                        "west": (-1.0, 0.0),
                    }
                    sx, sy = stick_map.get(direction.lower(), (0.0, 0.0))
                    if sx != 0.0 or sy != 0.0:
                        send_gamepad_stick("right", sx, sy, duration_sec=0.35)
                        time.sleep(0.4)
                    else:
                        drag_viewport(0, 0, button=pan_btn)
                else:
                    delta_map = {
                        "north": (0, dist),
                        "south": (0, -dist),
                        "east": (-dist, 0),
                        "west": (dist, 0)
                    }
                    dx, dy = delta_map.get(direction.lower(), (0, 0))
                    drag_viewport(dx, dy, button=pan_btn)
                    time.sleep(0.4)

            elif action == "CENTER_ORIGIN":
                if center_key:
                    pulse_key(center_key)
                time.sleep(0.3)

            elif action == "CLICK_TARGET":
                pt = decision.get("point")
                if pt:
                    y_norm, x_norm = pt
                    target_px, target_py = self._norm_to_screen_px(x_norm, y_norm, width, height)
                    inside, win_rect = self._is_point_inside_game_window(target_px, target_py)
                    if not inside:
                        logger.warning(
                            "[GAME_NAV] Refused out-of-bounds Vision CLICK_TARGET (%d, %d) outside game window %s",
                            target_px,
                            target_py,
                            win_rect,
                        )
                        continue
                    move_cursor_to_point(target_px, target_py, screen_width=width, screen_height=height)
                    time.sleep(0.1)
                    click_mouse(waypoint_btn)
                    print(f"[INFO] [NAV_LOOP] Placed waypoint at ({target_px}, {target_py}) using {waypoint_btn} button.")
                    time.sleep(0.4)  # UI settle time before next verification pass

        return {"status": "partial", "message": "Max iterations reached without verified completion."}

    def spot_and_guide_map_location(self, landmark_description: str) -> Dict[str, Any]:
        """
        Co-Pilot Spotter mode: Observes the in-game world map via computer vision,
        identifies target landmark position or regional bearings, and returns actionable
        spoken guidance for the player without artificial cursor manipulation.
        """
        img_bytes, width, height = self.capture_viewport()
        is_map = self.is_map_screen(img_bytes)
        if not is_map:
            return {
                "status": "map_not_open",
                "found": False,
                "spoken_guidance": f"Open your world map and let me know, and I'll spot {landmark_description} for you."
            }

        if not self.client:
            return {
                "status": "no_vision_client",
                "found": False,
                "spoken_guidance": f"I see your map, but vision analysis is unavailable. Look for {landmark_description} on your regional markers."
            }

        prompt = f"""
        You are an expert in-game co-pilot and tactical spotter looking at the player's active world map screenshot.
        Target Destination or Landmark: "{landmark_description}"

        Analyze the current visible map screen:
        1. Is the target destination, quest marker, or landmark visibly present on this screen view?
        2. If visible, describe where it is located on the screen relative to the player character or central landmarks (e.g. "top-right corner", "due east of the river", "center screen near the fortress").
        3. If it is NOT visible, identify which general cardinal direction (north, south, east, west, northeast, etc.) the player should pan their map to reach that territory, based on visible region names, roads, or terrain features.
        4. Provide a clear, natural, spoken co-pilot sentence advising the player where to look or to place their waypoint marker.

        Return strictly a JSON object:
        {{
            "found_on_screen": true or false,
            "relative_location": "description of location or bearing",
            "spoken_guidance": "Concise in-character sentence advising player where to look or mark (e.g. 'I see it! Drop your marker just east of the ruined tower icon.' or 'Pan your map northeast toward Silver Wolf Mountain, right past the river.')"
        }}
        """
        try:
            data = self._call_vision_json(img_bytes, prompt)
            return {
                "status": "success",
                "found": data.get("found_on_screen", False),
                "relative_location": data.get("relative_location", ""),
                "spoken_guidance": data.get("spoken_guidance", f"Check your map markers around {landmark_description}.")
            }
        except Exception as e:
            return {
                "status": "error",
                "found": False,
                "error": str(e),
                "spoken_guidance": f"I'm scanning the map, but having trouble identifying {landmark_description}. Check your quest icons."
            }

    def _resolve_keyboard_bind(self, candidate_phrases: list[str], fallback_key: str = "") -> Tuple[str, list[str]]:
        """
        Resolves a keyboard key & modifiers from synced profile `keybinds` matching any
        candidate voice phrase, alias, or raw `action_id` (always preferring Keyboard binds).
        """
        kb = getattr(self, "keybinds", None) or {}
        wanted = [str(p).strip().lower() for p in candidate_phrases if str(p).strip()]
        for w in wanted:
            entry = kb.get(w)
            if isinstance(entry, dict):
                dev = str(entry.get("device") or "keyboard").lower()
                if dev == "keyboard" and entry.get("key"):
                    return str(entry["key"]).lower().strip(), list(entry.get("modifiers") or [])
        for phrase, entry in kb.items():
            if not isinstance(entry, dict) or not entry.get("key"):
                continue
            dev = str(entry.get("device") or "keyboard").lower()
            if dev != "keyboard":
                continue
            act_id = str(entry.get("action_id") or "").strip().lower()
            aliases = [str(a).strip().lower() for a in (entry.get("aliases") or [])]
            if phrase.lower().strip() in wanted or act_id in wanted or any(a in wanted for a in aliases):
                return str(entry["key"]).lower().strip(), list(entry.get("modifiers") or [])
        return fallback_key, []

    def locate_ui_element_point(self, element_hint: str) -> Optional[Tuple[int, int]]:
        """Locates a UI control (e.g. search bar, plot route button) on the current viewport via vision."""
        if not self.client or not element_hint:
            return None
        img_bytes, width, height = self.capture_viewport()
        if not img_bytes:
            return None
        prompt = f"""
Analyze this in-game map/navigation interface screenshot.
Locate the exact center of the UI element described as: "{element_hint}".
Return ONLY a JSON object:
{{"found": true, "point": [y_center_normalized, x_center_normalized]}}
Values must be normalized between 0 and 1000.
If the element is not visible on screen, return {{"found": false}}.
"""
        try:
            data = self._call_vision_json(img_bytes, prompt)
            if data.get("found") and isinstance(data.get("point"), list) and len(data["point"]) == 2:
                y_norm, x_norm = data["point"]
                return self._norm_to_screen_px(x_norm, y_norm, width, height)
        except Exception as e:
            print(f"[DEBUG] [GAME_NAV] UI element grounding failed for '{element_hint}': {e}")
        return None

    def check_is_map_explicit(self, img_bytes: bytes) -> Optional[bool]:
        """
        Determines if screen is confirmed map interface.
        Returns True if map, False if confirmed NOT map, or None if indeterminate.
        """
        if not self.client or not img_bytes:
            return None
        try:
            prompt = (
                "Inspect this screenshot from a video game. Is this currently an in-game world map, "
                "territory map, or navigation map interface? "
                "Return strictly JSON: {\"is_map\": true} or {\"is_map\": false}"
            )
            data = self._call_vision_json(img_bytes, prompt)
            if "is_map" in data:
                return bool(data["is_map"])
            return None
        except Exception as e:
            print(f"[DEBUG] [GAME_NAV] Map screen explicit check: {e}")
            return None

    def is_map_screen(self, img_bytes: bytes) -> bool:
        """Determines if the captured screen is already displaying an in-game world map."""
        res = self.check_is_map_explicit(img_bytes)
        return bool(res) if res is not None else False

    def search_and_route_destination(
        self,
        destination_name: str,
        map_key: str = "m",
        search_focus_key: str = "",
        plot_key: str = "space",
        target_process: Optional[str] = None,
        route_action: str = "plot",
    ) -> Dict[str, Any]:
        """
        Declarative Keyboard & Mouse Search-Bar Navigation for games with text-searchable maps
        (e.g. Elite Dangerous Galaxy Map, StarMap, etc.).

        Reads optional `map_controls["search_routing"]` recipe from the game's `.solenethmodule.json`:
        - Dynamically resolves map-open keyboard key from synced keybinds (never assumes 'm' if bound otherwise)
        - Copies destination to clipboard as instant backup and pastes via Ctrl+V (or DirectInput typing)
        - Focuses search bar via configured hotkey or vision-grounded mouse click
        - Submits search and triggers route plotting (or direct `"target"` lock when `route_action="target"`)
          via vision-grounded click/hold or configured key
        - Optionally verifies plotted route or target lock via live telemetry
          (e.g. NavRoute.json `route_destination` or Status.json `destination_name`)
        """
        from tools.os_controls import send_directinput_combo, send_directinput_string

        action_mode = "target" if str(route_action or "").strip().lower() == "target" else "plot"
        is_target_mode = (action_mode == "target")

        dest_clean = str(destination_name or "").strip()
        if not dest_clean:
            return {"status": "error", "message": "Destination name cannot be empty."}

        ctrl = getattr(self, "map_controls", {}) or {}
        routing_cfg = ctrl.get("search_routing") if isinstance(ctrl.get("search_routing"), dict) else {}

        # 0. Copy destination to clipboard immediately (fast paste + reliable manual backup)
        clipboard_copied = False
        try:
            from tools.clipboard import set_clipboard_text
            clipboard_copied = bool(set_clipboard_text(dest_clean))
        except Exception:
            clipboard_copied = False

        proc = target_process or getattr(self, "target_process", "")
        if proc:
            self._focus_game_window_safe(proc, wait_sec=0.15)

        # 1. Resolve map-open keyboard bind dynamically from synced binds
        map_candidates = []
        if routing_cfg.get("map_open_action"):
            map_candidates.append(str(routing_cfg["map_open_action"]))
        if isinstance(routing_cfg.get("map_open_actions"), list):
            map_candidates.extend(str(x) for x in routing_cfg["map_open_actions"])
        if not map_candidates:
            map_candidates = ["open galaxy map", "galaxy map open", "open map"]

        fallback_map_key = str(routing_cfg.get("map_key") or map_key or "m")
        resolved_map_key, resolved_map_mods = self._resolve_keyboard_bind(map_candidates, fallback_key=fallback_map_key)
        open_wait = float(routing_cfg.get("open_wait_sec") or 0.9)

        # Open map if not already visible (fast telemetry GuiFocus check first -> avoids ~3s Vision screenshot)
        # Also short-circuit cleanly if live telemetry reports we are already in the requested star system.
        map_is_open: Optional[bool] = None
        open_tel_field = str(routing_cfg.get("map_open_telemetry_field") or "").strip()
        open_tel_val = routing_cfg.get("map_open_telemetry_value")
        adapter_open = getattr(self, "telemetry_adapter", None)
        if adapter_open is not None and hasattr(adapter_open, "get_state"):
            try:
                cur_state = adapter_open.get_state() or {}
                cur_sys = str(cur_state.get("star_system") or "").strip()
                if cur_sys and cur_sys.lower() == dest_clean.lower():
                    logger.info("[GAME_NAV] Already in target system %r — skipping Galaxy Map routing.", cur_sys)
                    return {
                        "status": "success",
                        "destination": dest_clean,
                        "route_action": action_mode,
                        "clipboard_copied": clipboard_copied,
                        "verified": True,
                        "already_in_system": True,
                        "message": f"You are already in '{cur_sys}'.",
                    }
                if open_tel_field and open_tel_val is not None:
                    cur_open_val = cur_state.get(open_tel_field)
                    if cur_open_val is not None:
                        map_is_open = (cur_open_val == open_tel_val)
            except Exception:
                map_is_open = None
        if map_is_open is None:
            initial_frame, _, _ = self.capture_viewport()
            map_is_open = self.is_map_screen(initial_frame)
        logger.info(
            "[GAME_NAV] search_and_route_destination start: dest=%r mode=%s proc=%r map_is_open=%s",
            dest_clean,
            action_mode,
            proc,
            map_is_open,
        )
        if not map_is_open:
            if resolved_map_key:
                if resolved_map_mods:
                    send_directinput_combo(resolved_map_mods, resolved_map_key, hold_duration=0.12)
                else:
                    send_directinput_key(resolved_map_key, duration_sec=0.12)
                time.sleep(open_wait)

        missing_binds: List[str] = []

        def _press_resolved_bind(key_name: str, mods: List[str], hold_s: float) -> None:
            if mods:
                send_directinput_combo(mods, key_name, hold_duration=hold_s)
            else:
                send_directinput_key(key_name, duration_sec=hold_s)

        def _exec_routing_step(step_spec: Any) -> bool:
            """
            Executes a declarative routing step:
            1. `bind_actions`: strictly pulls the user's synced keybind from profile (no hardcoded default overrides).
            2. `gamepad`: optional ViGEmBus button (only when explicitly configured without `bind_actions`).
            3. `key`: explicit key when no `bind_actions` is used.
            Supports optional `repeat` count to press the same key multiple times cleanly.
            """
            if isinstance(step_spec, str) and step_spec.strip():
                send_directinput_key(step_spec.strip(), duration_sec=0.1)
                time.sleep(0.35)
                return True
            if not isinstance(step_spec, dict):
                return False
            hold_s = max(0.05, float(step_spec.get("hold_ms") or 100) / 1000.0)
            wait_s = max(0.05, float(step_spec.get("delay_ms") or 350) / 1000.0)
            try:
                repeat_count = max(1, int(step_spec.get("repeat") or 1))
            except (TypeError, ValueError):
                repeat_count = 1
            sent = False

            bind_actions = step_spec.get("bind_actions")
            if isinstance(bind_actions, list) and bind_actions:
                r_key, r_mods = self._resolve_keyboard_bind([str(a) for a in bind_actions if str(a).strip()], fallback_key="")
                if r_key:
                    for _ in range(repeat_count):
                        _press_resolved_bind(r_key, r_mods, hold_s)
                        time.sleep(wait_s)
                    return True
                else:
                    label = str(bind_actions[0])
                    if label not in missing_binds:
                        missing_binds.append(label)
                    return False
            else:
                for _ in range(repeat_count):
                    step_sent = False
                    if step_spec.get("gamepad"):
                        try:
                            from tools.os_controls import send_gamepad_button
                            step_sent = bool(send_gamepad_button(str(step_spec["gamepad"]).strip(), duration_sec=hold_s))
                        except Exception:
                            step_sent = False
                    if not step_sent and (step_spec.get("fallback_key") or step_spec.get("key")):
                        k = str(step_spec.get("fallback_key") or step_spec.get("key")).strip()
                        if k:
                            send_directinput_key(k, duration_sec=hold_s)
                            step_sent = True
                    if step_sent:
                        sent = True
                        time.sleep(wait_s)
                    else:
                        break
            return sent

        # 2. Pre-resolve plot/target keybind so missing binds abort before running search retries
        eff_focus_key = str(routing_cfg.get("search_focus_key") or search_focus_key or "").strip()
        search_hint = str(routing_cfg.get("search_box_visual_hint") or "").strip()
        pre_steps = routing_cfg.get("pre_input_steps")
        input_method = str(routing_cfg.get("input_method") or ("clipboard_paste" if routing_cfg else "directinput")).lower()
        submit_key = str(routing_cfg["submit_key"] if "submit_key" in routing_cfg else "enter").strip()
        select_wait = float(routing_cfg.get("select_result_wait_sec") or 0.9)
        target_post_keys = routing_cfg.get("target_post_input_keys") if is_target_mode else None
        used_target_post_keys = isinstance(target_post_keys, list) and len(target_post_keys) > 0
        post_keys = target_post_keys if used_target_post_keys else routing_cfg.get("post_input_keys")

        if is_target_mode:
            plot_hint = str(routing_cfg.get("target_visual_hint") or "").strip()
            plot_hold_sec = float(routing_cfg.get("target_hold_sec") or 0.12)
            plot_bind_actions = routing_cfg.get("target_bind_actions") or routing_cfg.get("plot_bind_actions")
            prefer_key_first = bool(routing_cfg.get("prefer_target_key_first", False))
        else:
            plot_hint = str(routing_cfg.get("plot_visual_hint") or "").strip()
            plot_hold_sec = float(routing_cfg.get("plot_hold_sec") or 0.15)
            plot_bind_actions = routing_cfg.get("plot_bind_actions")
            prefer_key_first = bool(routing_cfg.get("prefer_plot_key_first", False))
        eff_plot_mods: List[str] = []
        if isinstance(plot_bind_actions, list) and plot_bind_actions:
            eff_plot_key, eff_plot_mods = self._resolve_keyboard_bind(
                [str(a) for a in plot_bind_actions if str(a).strip()],
                fallback_key="",
            )
            if not eff_plot_key:
                missing_binds.append(str(plot_bind_actions[0]))
        else:
            eff_plot_key = str(routing_cfg.get("plot_key") if "plot_key" in routing_cfg else plot_key or "").strip()
        if missing_binds:
            return {
                "status": "missing_keybinds",
                "missing_keybinds": missing_binds,
                "destination": dest_clean,
                "route_action": action_mode,
                "message": (
                    f"Missing synced keybind(s) required for map navigation: {', '.join(missing_binds)}. "
                    f"Please run 'Scan / Sync Keybinds' in the Games tab (and verify Special Instructions)."
                ),
            }

        retry_cfg = routing_cfg.get("result_retry") if isinstance(routing_cfg.get("result_retry"), dict) else {}
        extra_down_step = retry_cfg.get("extra_down_step") or {
            "bind_actions": ["ui panel down", "UI_Down"],
            "hold_ms": 90,
            "delay_ms": 220,
        }

        def _run_search_and_select(attempt_idx: int) -> Optional[Dict[str, Any]]:
            focused_via_steps = False
            focused_via_vision = False

            if isinstance(pre_steps, list) and pre_steps:
                all_ok = True
                for ps in pre_steps:
                    if not _exec_routing_step(ps):
                        all_ok = False
                        break
                focused_via_steps = all_ok
                if missing_binds:
                    return {
                        "status": "missing_keybinds",
                        "missing_keybinds": missing_binds,
                        "destination": dest_clean,
                        "message": (
                            f"Missing synced keybind(s) required for map navigation: {', '.join(missing_binds)}. "
                            f"Please run 'Scan / Sync Keybinds' in the Games tab (and verify Special Instructions)."
                        ),
                    }

            if not focused_via_steps and search_hint and self.client:
                pt = self.locate_ui_element_point(search_hint)
                if pt:
                    inside, win_rect = self._is_point_inside_game_window(pt[0], pt[1], proc)
                    if not inside:
                        logger.warning(
                            "[GAME_NAV] Refused out-of-bounds Vision search click (%d, %d) outside game window %s",
                            pt[0],
                            pt[1],
                            win_rect,
                        )
                    else:
                        move_mouse_absolute(pt[0], pt[1])
                        time.sleep(0.1)
                        click_mouse_button("left", hold_duration=0.06)
                        time.sleep(0.2)
                        focused_via_vision = True

            if not focused_via_steps and not focused_via_vision and eff_focus_key:
                send_directinput_key(eff_focus_key, duration_sec=0.1)
                time.sleep(0.3)

            # Enter destination (Clipboard Ctrl+A + Ctrl+V preferred for speed & exact punctuation, else DirectInput typing)
            if input_method == "clipboard_paste" and clipboard_copied:
                send_directinput_combo(["ctrl"], "a", hold_duration=0.05)
                time.sleep(0.06)
                send_directinput_combo(["ctrl"], "v", hold_duration=0.06)
                time.sleep(0.25)
            else:
                send_directinput_string(dest_clean, delay_sec=0.04)
                time.sleep(0.2)

            if submit_key:
                send_directinput_key(submit_key, duration_sec=0.1)
            time.sleep(select_wait)

            # On autocomplete retry attempts (attempt_idx >= 2), step down extra slots in the dropdown
            for _ in range(max(0, attempt_idx - 1)):
                _exec_routing_step(extra_down_step)

            if isinstance(post_keys, list) and post_keys:
                for pk in post_keys:
                    _exec_routing_step(pk)
            elif routing_cfg.get("confirm_dropdown_enter"):
                send_directinput_key("enter", duration_sec=0.1)
                time.sleep(0.6)
            return None

        pre_plot_move_center = bool(routing_cfg.get("pre_plot_move_center", False))
        pre_plot_nudge = routing_cfg.get("pre_plot_mouse_nudge")

        def _apply_pre_plot_cursor_nudge():
            from tools.os_controls import nudge_mouse_relative
            if pre_plot_move_center:
                try:
                    win_rect = self._get_target_window_rect(proc)
                    if win_rect:
                        cx = (win_rect[0] + win_rect[2]) // 2
                        cy = (win_rect[1] + win_rect[3]) // 2
                    else:
                        _, vw, vh = self.capture_viewport()
                        cx, cy = self._norm_to_screen_px(500, 500, vw, vh)
                    move_mouse_absolute(cx, cy)
                    time.sleep(0.08)
                except Exception:
                    pass
            if isinstance(pre_plot_nudge, (list, tuple)) and len(pre_plot_nudge) == 2:
                nudge_mouse_relative(int(pre_plot_nudge[0]), int(pre_plot_nudge[1]))
                time.sleep(0.14)
            elif pre_plot_nudge:
                nudge_mouse_relative(12, 8)
                time.sleep(0.14)

        def _try_plot_via_vision() -> bool:
            if not (plot_hint and self.client):
                return False
            from tools.os_controls import nudge_mouse_relative
            plot_pt = self.locate_ui_element_point(plot_hint)
            logger.info(
                "[GAME_NAV] Vision fallback triggered for %s %r (pt=%s)",
                action_mode,
                dest_clean,
                plot_pt,
            )
            if not plot_pt:
                return False
            inside, win_rect = self._is_point_inside_game_window(plot_pt[0], plot_pt[1], proc)
            if not inside:
                logger.warning(
                    "[GAME_NAV] Refused out-of-bounds Vision %s click (%d, %d) outside game window %s",
                    action_mode,
                    plot_pt[0],
                    plot_pt[1],
                    win_rect,
                )
                return False
            move_mouse_absolute(plot_pt[0], plot_pt[1])
            nudge_mouse_relative(1, 0)
            time.sleep(0.16)
            click_mouse_button("left", hold_duration=max(0.08, plot_hold_sec))
            time.sleep(0.4)
            return True

        def _try_plot_via_key() -> bool:
            if not eff_plot_key:
                return False
            if is_target_mode and not prefer_key_first:
                fallback_prep_steps = routing_cfg.get("target_fallback_key_prep_steps") or []
                if used_target_post_keys and isinstance(fallback_prep_steps, list) and fallback_prep_steps:
                    time.sleep(1.5)
                    for fk in fallback_prep_steps:
                        _exec_routing_step(fk)
            _apply_pre_plot_cursor_nudge()
            key_hold = max(0.08, plot_hold_sec) if is_target_mode else max(0.15, plot_hold_sec)
            _press_resolved_bind(eff_plot_key, eff_plot_mods, key_hold)
            time.sleep(0.4)
            return True

        if is_target_mode:
            verify_field = str(
                routing_cfg.get("target_verify_telemetry_field")
                or routing_cfg.get("verify_telemetry_field")
                or ""
            ).strip()
            alt_verify_field = str(routing_cfg.get("verify_telemetry_field") or "").strip()
            verify_timeout = float(routing_cfg.get("target_verify_timeout_sec") or 2.5)
        else:
            verify_field = str(routing_cfg.get("verify_telemetry_field") or "").strip()
            alt_verify_field = str(routing_cfg.get("target_verify_telemetry_field") or "").strip()
            verify_timeout = float(routing_cfg.get("verify_timeout_sec") or 2.5)

        def _poll_plot_outcome(
            timeout_sec: float,
            baseline_val: str = "",
            baseline_alt: str = "",
        ) -> Tuple[str, str, Any]:
            adapter_local = getattr(self, "telemetry_adapter", None)
            if not (verify_field and adapter_local is not None and hasattr(adapter_local, "get_state")):
                return "no_change", "", None
            dest_low = dest_clean.lower()
            base_low = baseline_val.lower()
            base_alt_low = baseline_alt.lower()
            last_seen = ""
            deadline_local = time.time() + max(0.02, timeout_sec)
            while True:
                try:
                    st = adapter_local.get_state() or {}
                    val = str(st.get(verify_field) or "").strip()
                    alt_val = (
                        str(st.get(alt_verify_field) or "").strip()
                        if (alt_verify_field and alt_verify_field != verify_field)
                        else ""
                    )
                    if val and val.lower() == dest_low:
                        return "matched", val, (1 if is_target_mode else st.get("route_jumps"))
                    if alt_val and alt_val.lower() == dest_low:
                        return "matched", alt_val, (1 if is_target_mode else st.get("route_jumps"))
                    if val and val.lower() != base_low and val.lower() != dest_low:
                        return "mismatch", val, st.get("route_jumps")
                    if (
                        alt_val
                        and alt_val.lower() != base_alt_low
                        and alt_val.lower() != dest_low
                        and not val
                    ):
                        return "mismatch", alt_val, None
                    last_seen = val or alt_val
                except Exception:
                    break
                if time.time() >= deadline_local:
                    break
                time.sleep(0.2)
            return "no_change", last_seen, None

        adapter = getattr(self, "telemetry_adapter", None)
        verification_expected = bool(verify_field and adapter is not None and hasattr(adapter, "get_state"))
        retry_enabled = bool(retry_cfg.get("enabled")) and verification_expected and prefer_key_first and bool(eff_plot_key)
        max_attempts = max(1, min(10, int(retry_cfg.get("max_attempts") or 6))) if retry_enabled else 1
        max_no_change = max(1, min(max_attempts, int(retry_cfg.get("max_no_change_attempts") or 2)))

        verified_route = None
        route_jumps = None
        attempts_used = 0
        consecutive_no_change = 0
        seen_mismatches: List[str] = []

        for attempt in range(1, max_attempts + 1):
            baseline_val = ""
            baseline_alt = ""
            if verification_expected:
                try:
                    st_base = adapter.get_state() or {}
                    baseline_val = str(st_base.get(verify_field) or "").strip()
                    if alt_verify_field and alt_verify_field != verify_field:
                        baseline_alt = str(st_base.get(alt_verify_field) or "").strip()
                except Exception:
                    pass

            search_err = _run_search_and_select(attempt)
            if search_err is not None:
                return search_err

            attempts_used = attempt
            if prefer_key_first and eff_plot_key:
                _try_plot_via_key()
                if not verification_expected:
                    break
                outcome, actual_val, jumps = _poll_plot_outcome(
                    min(2.5, verify_timeout),
                    baseline_val=baseline_val,
                    baseline_alt=baseline_alt,
                )
                if outcome == "matched":
                    verified_route, route_jumps = actual_val, jumps
                    logger.info(
                        "[GAME_NAV] Keyboard %s verified for %r on attempt %d/%d (jumps=%s)",
                        action_mode,
                        dest_clean,
                        attempt,
                        max_attempts,
                        route_jumps,
                    )
                    break
                if outcome == "mismatch":
                    consecutive_no_change = 0
                    if actual_val and actual_val not in seen_mismatches:
                        seen_mismatches.append(actual_val)
                    if attempt < max_attempts:
                        logger.info(
                            "[GAME_NAV] Autocomplete mismatch on attempt %d/%d for %r: got %r — retrying slot #%d",
                            attempt,
                            max_attempts,
                            dest_clean,
                            actual_val,
                            attempt + 1,
                        )
                        continue
                    logger.info(
                        "[GAME_NAV] Autocomplete mismatch on final attempt %d/%d for %r: got %r",
                        attempt,
                        max_attempts,
                        dest_clean,
                        actual_val,
                    )
                    break

                # outcome == "no_change"
                consecutive_no_change += 1
                if plot_hint and self.client and attempt == 1:
                    logger.info(
                        "[GAME_NAV] Keyboard %s unverified after timeout for %r — attempting Vision fallback",
                        action_mode,
                        dest_clean,
                    )
                    if _try_plot_via_vision():
                        v_out, v_val, v_jumps = _poll_plot_outcome(
                            verify_timeout,
                            baseline_val=baseline_val,
                            baseline_alt=baseline_alt,
                        )
                        if v_out == "matched":
                            verified_route, route_jumps = v_val, v_jumps
                            break
                        if v_out == "mismatch" and v_val and v_val not in seen_mismatches:
                            seen_mismatches.append(v_val)
                            consecutive_no_change = 0
                            if attempt < max_attempts:
                                continue
                if consecutive_no_change >= max_no_change:
                    if retry_enabled:
                        logger.info(
                            "[GAME_NAV] Stopping search retry for %r after %d consecutive attempt(s) with no telemetry change",
                            dest_clean,
                            consecutive_no_change,
                        )
                    break
                if attempt < max_attempts:
                    logger.info(
                        "[GAME_NAV] No telemetry change on attempt %d/%d for %r — retrying slot #%d",
                        attempt,
                        max_attempts,
                        dest_clean,
                        attempt + 1,
                    )
            else:
                plotted_via_vision = _try_plot_via_vision()
                if plotted_via_vision and verification_expected:
                    outcome, actual_val, jumps = _poll_plot_outcome(
                        min(2.5, verify_timeout),
                        baseline_val=baseline_val,
                        baseline_alt=baseline_alt,
                    )
                    if outcome == "matched":
                        verified_route, route_jumps = actual_val, jumps
                    elif eff_plot_key:
                        _try_plot_via_key()
                        outcome2, actual_val2, jumps2 = _poll_plot_outcome(
                            verify_timeout,
                            baseline_val=baseline_val,
                            baseline_alt=baseline_alt,
                        )
                        if outcome2 == "matched":
                            verified_route, route_jumps = actual_val2, jumps2
                elif not plotted_via_vision:
                    _try_plot_via_key()
                    if verification_expected:
                        outcome, actual_val, jumps = _poll_plot_outcome(
                            verify_timeout,
                            baseline_val=baseline_val,
                            baseline_alt=baseline_alt,
                        )
                        if outcome == "matched":
                            verified_route, route_jumps = actual_val, jumps
                break

        if verified_route:
            if routing_cfg.get("close_map_on_verified") and resolved_map_key:
                try:
                    time.sleep(0.25)
                    _press_resolved_bind(resolved_map_key, resolved_map_mods, 0.12)
                except Exception:
                    pass
            status = "success"
            if is_target_mode:
                msg = f"Target locked and confirmed on '{verified_route}'."
            else:
                jump_note = f" ({route_jumps} jumps)" if route_jumps is not None else ""
                msg = f"Route plotted and confirmed to '{verified_route}'{jump_note}."
        elif verification_expected:
            status = "partial"
            if seen_mismatches:
                msg = (
                    f"Tried {attempts_used} search result(s) for '{dest_clean}' "
                    f"(saw: {', '.join(seen_mismatches)}), but telemetry did not confirm '{dest_clean}'."
                )
            elif is_target_mode:
                msg = (
                    f"Entered '{dest_clean}' in the map search bar and attempted to target system, "
                    f"but live telemetry did not confirm the target lock yet."
                )
            else:
                msg = (
                    f"Entered '{dest_clean}' in the map search bar and attempted to plot, "
                    f"but live telemetry did not confirm the plotted route yet."
                )
            if clipboard_copied:
                msg += f" ('{dest_clean}' is on your clipboard.)"
        else:
            status = "success"
            if is_target_mode:
                msg = f"Entered destination '{dest_clean}' into navigation search and targeted system."
            else:
                msg = f"Entered destination '{dest_clean}' into navigation search and plotted route."
            if clipboard_copied and routing_cfg:
                msg += f" ('{dest_clean}' is also on your clipboard.)"

        res: Dict[str, Any] = {
            "status": status,
            "destination": dest_clean,
            "route_action": action_mode,
            "clipboard_copied": clipboard_copied,
            "verified": bool(verified_route),
            "attempts": attempts_used,
            "message": msg,
        }
        if seen_mismatches:
            res["mismatched_systems"] = seen_mismatches
        if route_jumps is not None:
            res["route_jumps"] = route_jumps
        return res

    def align_and_sweep_row(
        self,
        slots: List[str],
        target_slot: int = 0,
        pre_keys: Optional[List[str]] = None,
        sweep_keys: Optional[List[str]] = None,
        align_left_key: str = "left",
        align_right_key: str = "right",
        row_description: str = "top service icon row",
        abort_on_user_input: bool = True,
        pre_wait_ms: int = 220,
        arrow_interval_ms: int = 200,
        space_dwell_ms: int = 380,
        space_hold_ms: int = 250,
        skip_vision: bool = False,
        roi_bbox: Optional[Tuple[float, float, float, float]] = None,
    ) -> Dict[str, Any]:
        """
        Ultra-fast 1-shot hybrid visual align + deterministic sweep (~2.5-3.2s total):
        1. Sends optional `pre_keys` immediately (e.g. ['up'] to jump onto the icon row).
        2. Makes ONE low-res Vision check to identify which 0-based slot in `slots` is highlighted.
        3. Sends exact alignment arrows to reach `target_slot`, followed immediately by `sweep_keys`.
        100% game-agnostic: slot names, keys, and sweep steps are driven declaratively by module JSON.
        """
        if not skip_vision and (not self.client or not slots):
            return {"status": "error", "message": "Missing vision client or slot list for ui_align_sweep."}
        proc = getattr(self, "target_process", "")
        if proc:
            self._focus_game_window_safe(proc, wait_sec=0.08)

        def _read_cursor_pos() -> Optional[Tuple[int, int]]:
            try:
                import win32api
                pt = win32api.GetCursorPos()
                return (int(pt[0]), int(pt[1]))
            except Exception:
                try:
                    import ctypes
                    class _PT(ctypes.Structure):
                        _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]
                    p = _PT()
                    if ctypes.windll.user32.GetCursorPos(ctypes.byref(p)):
                        return (int(p.x), int(p.y))
                except Exception:
                    pass
                return None

        expected_cursor = _read_cursor_pos() if abort_on_user_input else None

        def _user_moved_mouse() -> bool:
            if not abort_on_user_input or expected_cursor is None:
                return False
            cur = _read_cursor_pos()
            if cur is None:
                return False
            return abs(cur[0] - expected_cursor[0]) > 45 or abs(cur[1] - expected_cursor[1]) > 45

        if _user_moved_mouse():
            return {"status": "aborted_user_active", "message": "Yielded before pre_keys (user moved mouse)."}

        def _send_nav_key(key_expr: str, hold_s: float = 0.08) -> None:
            k_clean = str(key_expr or "").strip().lower()
            if not k_clean:
                return
            pulse_key(k_clean, hold_s)

        sent_keys: List[str] = []
        for k in (pre_keys or []):
            kn = str(k).strip().lower()
            if kn:
                _send_nav_key(kn, hold_s=0.08)
                sent_keys.append(kn)
                time.sleep(max(120, arrow_interval_ms) / 1000.0)
        if pre_keys:
            time.sleep(max(120, pre_wait_ms) / 1000.0)

        if _user_moved_mouse():
            return {"status": "aborted_user_active", "message": "Yielded before sweep (user moved mouse)."}

        if skip_vision:
            slot_idx = int(target_slot)
            logger.info("[GAME_NAV] ui_align_sweep skip_vision=True pre=%s -> clamped to slot=%s (0ms, $0.00)", sent_keys, slot_idx)
        else:
            frame_bytes, _w, _h = self.capture_viewport()
            slot_lines = "\n".join(f"  - slot {idx}: {desc}" for idx, desc in enumerate(slots))
            prompt = (
                f"You are inspecting a live menu in '{self.game_name or 'Active Game'}'.\n"
                f"Look ONLY at the {row_description}. Its icons from left to right are:\n"
                f"{slot_lines}\n\n"
                f"Which 0-based slot index is CURRENTLY HIGHLIGHTED / SELECTED (bright white/active highlight box)?\n"
                f"- Return slot index 0..{len(slots) - 1} if one of those icons is clearly highlighted.\n"
                f"- Return -1 if the menu is NOT visible, or if a different button below/outside that row is highlighted.\n"
                f'Return ONLY JSON: {{"slot": 0, "highlighted_label": "short name", "observation": "brief note"}}'
            )
            try:
                decision = self._call_vision_json(
                    frame_bytes,
                    prompt,
                    fast_mode=True,
                    resolution="low",
                    sub_action="ui_align_sweep",
                    loop_step=1,
                    roi_bbox=roi_bbox,
                )
            except TypeError:
                decision = self._call_vision_json(frame_bytes, prompt)

            if not isinstance(decision, dict):
                return {"status": "cannot_complete", "message": "Vision slot check failed."}

            raw_slot = decision.get("slot")
            try:
                slot_idx = int(raw_slot)
            except Exception:
                slot_idx = -1
            obs = str(decision.get("observation") or decision.get("highlighted_label") or "").strip()
            logger.info(
                "[GAME_NAV] ui_align_sweep pre=%s -> detected slot=%s (%s)",
                sent_keys,
                slot_idx,
                obs[:100],
            )

            if slot_idx < 0 or slot_idx >= len(slots):
                return {
                    "status": "cannot_complete",
                    "steps_executed": len(sent_keys),
                    "message": f"Target row not highlighted (slot={slot_idx}: {obs}). Aborted safely without pressing Space.",
                }

            if _user_moved_mouse():
                return {"status": "aborted_user_active", "message": "Yielded before sweep (user moved mouse)."}

        align_keys: List[str] = []
        delta = slot_idx - int(target_slot)
        if delta > 0:
            align_keys = [align_left_key] * delta
        elif delta < 0:
            align_keys = [align_right_key] * (-delta)

        batch = align_keys + [str(k).strip().lower() for k in (sweep_keys or []) if str(k).strip()]
        logger.info("[GAME_NAV] ui_align_sweep executing deterministic batch: %s", batch)
        for i, key_name in enumerate(batch):
            if _user_moved_mouse():
                return {"status": "aborted_user_active", "steps_executed": i, "message": "Yielded mid-sweep (user moved mouse)."}
            is_confirm_key = key_name in ("space", "enter", "return")
            hold_s = max(0.08, space_hold_ms / 1000.0) if is_confirm_key else 0.08
            _send_nav_key(key_name, hold_s=hold_s)
            if i < len(batch) - 1:
                dwell = space_dwell_ms if is_confirm_key else arrow_interval_ms
                time.sleep(dwell / 1000.0)

        return {
            "status": "verified_done",
            "verified": True,
            "steps_executed": 1,
            "detected_slot": slot_idx,
            "keys_executed": sent_keys + batch,
            "message": f"Aligned from slot {slot_idx} to {target_slot} and executed {batch}.",
        }

    def complete_ui_task(
        self,
        goal: str,
        max_steps: int = 6,
        preferred_input: str = "auto",
        target_process: Optional[str] = None,
        learned_recipe: Optional[Dict[str, Any]] = None,
        abort_on_user_input: bool = False,
        allow_cleanup_keys: bool = True,
        verify_event_check: Optional[Callable[[float], Any]] = None,
        default_cleanup_keys: Optional[List[str]] = None,
        verify_event_wait_ms: int = 1800,
        deny_event_check: Optional[Callable[[float], Any]] = None,
        instant_cleanup_before_verify: bool = False,
        instant_post_keys: Optional[List[str]] = None,
        no_retry_on_failure: bool = False,
        max_attempts: Optional[int] = None,
        failure_callout: Optional[str] = None,
        deny_callout: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Universal Closed-Loop Vision UI/Menu Navigator (100% game-agnostic).

        Features:
        - Fast Self-Learning Replay: If a previously verified `learned_recipe` exists for `goal`,
          replays its action steps directly (~0.8s) and performs a 1-shot Vision verification.
          If verification fails (e.g. cursor started in a different position), seamlessly falls back
          to the adaptive step-by-step Vision loop.
        - Strict Action-Button Verification: Never claims a task is "already done" while the target
          button/icon is still visibly enabled, lit, or displays a non-zero cost (even 10 CR).
        - Automatic Panel Cleanup: Closes any temporary side panel/overlay opened during the task
          via `cleanup_keys` so the player's view returns cleanly to gameplay.
        """
        from tools.os_controls import nudge_mouse_relative

        fail_fast = bool(no_retry_on_failure) or (max_attempts is not None and int(max_attempts) <= 1)
        clean_failure_callout = str(failure_callout or "").strip()
        clean_deny_callout = str(deny_callout or "").strip()
        _NO_RETRY_NOTE = " Do NOT retry automatically — wait for the player to request it again."

        _DENY_REASON_PHRASES = {
            "nospace": "no landing pads available",
            "toofar": "out of range — move within 7.5 kilometers",
            "distance": "out of range — move within 7.5 kilometers",
            "activefighter": "fighter is still deployed",
            "offences": "active offences or bounty on record",
            "hostile": "station is hostile",
            "jumpinprogress": "carrier jump in progress",
            "restrictedaccess": "docking access is restricted",
            "noreason": "",
            "unknown": "",
            "": "",
        }

        def _format_deny_reason(raw_reason: str) -> str:
            raw_clean = str(raw_reason or "").strip()
            key = re.sub(r"[\s_\-]+", "", raw_clean.lower())
            if key in _DENY_REASON_PHRASES:
                return _DENY_REASON_PHRASES[key]
            return raw_clean

        def _compose_deny_callout(base_callout: str, stn_txt: str, raw_reason: str) -> str:
            human = _format_deny_reason(raw_reason)
            if base_callout:
                low_base = base_callout.lower()
                if human and human.lower() not in low_base and str(raw_reason or "").strip().lower() not in low_base:
                    return f"{base_callout.rstrip('.!?')} — {human}."
                return base_callout
            return f"Request refused{stn_txt}: {human or raw_reason}."

        def _cleanup_default_panels() -> List[str]:
            if default_cleanup_keys:
                return _run_cleanup_keys(default_cleanup_keys)
            if isinstance(learned_recipe, dict) and learned_recipe.get("cleanup_keys"):
                return _run_cleanup_keys(learned_recipe.get("cleanup_keys"))
            return []

        clean_goal = str(goal or "").strip()
        if not clean_goal:
            return {"status": "error", "message": "UI task goal cannot be empty."}
        if not self.client:
            return {"status": "error", "message": "Vision client unavailable for closed-loop UI navigation."}

        proc = target_process or getattr(self, "target_process", "")
        if proc:
            self._focus_game_window_safe(proc, wait_sec=0.1)

        def _format_synced_ui_binds() -> str:
            """
            Builds a concise, 100% game-agnostic summary of the player's ACTUAL synced UI, panel,
            menu, tab, page, and map keybinds so Vision never guesses default keys (like W/S/A/D or 1/E).
            """
            if not isinstance(self.keybinds, dict) or not self.keybinds:
                return ""
            ui_keywords = (
                "ui", "panel", "menu", "tab", "page", "select", "back", "close",
                "left", "right", "up", "down", "next", "prev", "previous",
                "map", "inventory", "journal", "codex", "comms", "role",
                "navigation", "systems", "pause", "escape", "confirm", "cancel",
                "cycle", "focus", "interact", "recall", "dismiss", "board", "deploy",
            )
            scored: List[Tuple[int, str]] = []
            seen_entries: set = set()
            for phrase, info in self.keybinds.items():
                if not isinstance(info, dict):
                    continue
                k = str(info.get("key") or "").strip().lower()
                if not k:
                    continue
                # Skip non-keyboard tokens that cannot be typed via KEYS (Vision can still CLICK)
                if k.startswith(("gamepad_", "pad_", "btn_", "joy_", "mouse_", "wheel_", "scroll_")):
                    continue
                mods = [str(m).strip().lower() for m in (info.get("modifiers") or []) if str(m).strip()]
                key_expr = "+".join(mods + [k]) if mods else k
                p_low = str(phrase).strip().lower()
                desc = str(info.get("description") or "").strip()
                desc_low = desc.lower()
                aliases_low = " ".join(str(a).lower() for a in (info.get("aliases") or []))
                hay = f"{p_low} {desc_low} {aliases_low}"
                score = 0
                if any(tok in p_low or tok in desc_low for tok in ("ui ", "panel", "tab", "page", "select", "back", "close menu")):
                    score += 3
                if any(kw in hay for kw in ui_keywords):
                    score += 1
                if score <= 0:
                    continue
                dedup_key = (p_low, key_expr)
                if dedup_key in seen_entries:
                    continue
                seen_entries.add(dedup_key)
                label = f"{phrase} ({desc})" if desc and desc_low != p_low else str(phrase)
                scored.append((score, f"  - {label}: \"{key_expr}\""))
            if not scored:
                return ""
            scored.sort(key=lambda item: (-item[0], item[1]))
            lines = [line for _, line in scored[:28]]
            return (
                "PLAYER'S ACTUAL SYNCED UI / PANEL KEYBINDS (STRICT — ALWAYS use these exact keys/combos "
                "instead of assuming default W/S/A/D, 1/2/3/4, or Q/E keys; modifier combos like \"shift+g\" or \"ctrl+1\" are supported):\n"
                + "\n".join(lines)
                + "\n"
            )

        synced_ui_binds_block = _format_synced_ui_binds()

        def _press_key_or_combo(key_expr: str, hold_s: float = 0.08) -> None:
            raw = str(key_expr or "").strip().lower()
            if not raw:
                return
            if "+" in raw and len(raw) > 1:
                parts = [p.strip() for p in raw.split("+") if p.strip()]
                if len(parts) >= 2:
                    mods = parts[:-1]
                    base_k = parts[-1]
                    send_directinput_combo(mods, base_k, hold_duration=hold_s)
                    return
            send_directinput_key(raw, duration_sec=hold_s)

        def _get_cursor_pos() -> Optional[Tuple[int, int]]:
            try:
                import win32api
                pt = win32api.GetCursorPos()
                return (int(pt[0]), int(pt[1]))
            except Exception:
                return None

        expected_cursor: Optional[Tuple[int, int]] = _get_cursor_pos() if abort_on_user_input else None

        def _user_took_over() -> bool:
            if not abort_on_user_input or expected_cursor is None:
                return False
            cur = _get_cursor_pos()
            if cur is None:
                return False
            dx = abs(cur[0] - expected_cursor[0])
            dy = abs(cur[1] - expected_cursor[1])
            return (dx > 90) or (dy > 90)

        def _run_cleanup_keys(ckeys: Any) -> List[str]:
            executed_cleanup: List[str] = []
            if not allow_cleanup_keys:
                return executed_cleanup
            if isinstance(ckeys, list) and ckeys:
                clean_ckeys = [str(k).strip().lower() for k in ckeys if str(k).strip()]
                for idx, ck in enumerate(clean_ckeys[:3]):
                    _press_key_or_combo(ck, hold_s=0.08)
                    executed_cleanup.append(ck)
                    if idx < len(clean_ckeys[:3]) - 1:
                        time.sleep(0.12)
                if executed_cleanup:
                    time.sleep(0.15)
            return executed_cleanup

        def _unpack_ev(res: Any) -> Tuple[Optional[str], Dict[str, Any]]:
            if isinstance(res, tuple) and res:
                ev_n = str(res[0] or "").strip().lower()
                pl = dict(res[1]) if len(res) > 1 and isinstance(res[1], dict) else {}
                return (ev_n or None), pl
            if isinstance(res, str) and res.strip():
                return res.strip().lower(), {}
            return None, {}

        def _check_telemetry_verified(since_mono: float, max_wait_ms: Optional[int] = None) -> Optional[str]:
            if not callable(verify_event_check):
                return None
            wait_cap = max(0, int(verify_event_wait_ms if max_wait_ms is None else max_wait_ms))
            deadline = time.monotonic() + (wait_cap / 1000.0)
            while True:
                try:
                    ev_name, _ = _unpack_ev(verify_event_check(since_mono))
                except Exception:
                    ev_name = None
                if ev_name:
                    return ev_name
                rem = deadline - time.monotonic()
                if rem <= 0.0:
                    return None
                time.sleep(min(0.04, rem))

        def _poll_telemetry_outcome(since_mono: float, max_wait_ms: int) -> Tuple[Optional[str], Optional[str], Dict[str, Any]]:
            wait_cap = max(0, int(max_wait_ms))
            deadline = time.monotonic() + (wait_cap / 1000.0)
            saw_requested: Optional[Tuple[str, Dict[str, Any]]] = None
            req_followup_deadline: Optional[float] = None
            while True:
                if callable(deny_event_check):
                    try:
                        d_ev, d_pl = _unpack_ev(deny_event_check(since_mono))
                    except Exception:
                        d_ev, d_pl = None, {}
                    if d_ev:
                        return "denied", d_ev, d_pl
                if callable(verify_event_check):
                    try:
                        v_ev, v_pl = _unpack_ev(verify_event_check(since_mono))
                    except Exception:
                        v_ev, v_pl = None, {}
                    if v_ev:
                        if v_ev != "dockingrequested":
                            return "granted", v_ev, v_pl
                        if saw_requested is None:
                            saw_requested = (v_ev, v_pl)
                            req_followup_deadline = min(deadline, time.monotonic() + 1.2)
                now = time.monotonic()
                active_deadline = req_followup_deadline if req_followup_deadline is not None else deadline
                rem = active_deadline - now
                if rem <= 0.0:
                    if saw_requested is not None:
                        return "requested", saw_requested[0], saw_requested[1]
                    return None, None, {}
                time.sleep(min(0.05, rem))

        def _execute_recorded_action(act_spec: Dict[str, Any], vw: int, vh: int, skip_tail_wait: bool = False) -> None:
            nonlocal expected_cursor
            atype = str(act_spec.get("action") or "").upper()
            if atype == "KEYS":
                keys_list = act_spec.get("keys") or []
                hold_s = max(0.05, min(1.5, float(act_spec.get("hold_ms") or 80) / 1000.0))
                int_s = max(0.05, min(0.6, float(act_spec.get("interval_ms") or 130) / 1000.0))
                for idx, kname in enumerate(keys_list):
                    _press_key_or_combo(str(kname).strip().lower(), hold_s=hold_s)
                    if idx < len(keys_list) - 1:
                        time.sleep(int_s)
            elif atype == "CLICK":
                pt = act_spec.get("point")
                if isinstance(pt, (list, tuple)) and len(pt) == 2:
                    px, py = self._norm_to_screen_px(float(pt[1]), float(pt[0]), vw, vh)
                    inside, win_rect = self._is_point_inside_game_window(px, py, proc)
                    if not inside:
                        logger.warning(
                            "[GAME_NAV] Refused out-of-bounds replay CLICK (%d, %d) outside game window %s",
                            px,
                            py,
                            win_rect,
                        )
                        return
                    btn = str(act_spec.get("button") or "left").lower().strip()
                    hold_s = max(0.05, min(1.5, float(act_spec.get("hold_ms") or 90) / 1000.0))
                    move_mouse_absolute(px, py)
                    nudge_mouse_relative(1, 0)
                    time.sleep(0.16)
                    click_mouse_button(btn, hold_duration=hold_s)
                    if abort_on_user_input:
                        expected_cursor = _get_cursor_pos()
            if not skip_tail_wait:
                wait_s = max(0.15, min(1.0, float(act_spec.get("wait_ms") or 300) / 1000.0))
                time.sleep(wait_s)

        history: List[str] = []
        recorded_actions: List[Dict[str, Any]] = []

        # 0. Fast-Path Self-Learning Replay + Telemetry Short-Circuit / 1-Shot Visual Verification
        if isinstance(learned_recipe, dict) and isinstance(learned_recipe.get("actions"), list) and learned_recipe["actions"]:
            if _user_took_over():
                return {
                    "status": "aborted_user_active",
                    "verified": False,
                    "goal": clean_goal,
                    "steps_executed": 0,
                    "message": f"Yielded '{clean_goal}' because player is actively using the mouse.",
                }
            _, vw, vh = self.capture_viewport()
            replay_start_mono = time.monotonic()
            replay_acts = list(learned_recipe["actions"])
            for r_idx, r_act in enumerate(replay_acts):
                if _user_took_over():
                    return {
                        "status": "aborted_user_active",
                        "verified": False,
                        "goal": clean_goal,
                        "steps_executed": 0,
                        "message": f"Yielded '{clean_goal}' because player moved the mouse.",
                    }
                if isinstance(r_act, dict):
                    is_last = (r_idx == len(replay_acts) - 1)
                    _execute_recorded_action(
                        r_act,
                        vw,
                        vh,
                        skip_tail_wait=bool(is_last and (callable(verify_event_check) or callable(deny_event_check))),
                    )
            if instant_cleanup_before_verify and (callable(verify_event_check) or callable(deny_event_check)):
                time.sleep(0.05)
                ckeys = default_cleanup_keys or learned_recipe.get("cleanup_keys") or []
                ran_cleanup = _run_cleanup_keys(ckeys)
                ran_post = _run_cleanup_keys(instant_post_keys or []) if instant_post_keys else []
                outcome, ev_name, payload = _poll_telemetry_outcome(replay_start_mono, verify_event_wait_ms)
                if outcome == "granted":
                    pad = payload.get("LandingPad")
                    stn = str(payload.get("StationName") or "").strip()
                    pad_txt = f"Pad {pad}" if pad else "a landing pad"
                    stn_txt = f" at {stn}" if stn else ""
                    return {
                        "status": "verified_done",
                        "verified": True,
                        "just_executed": True,
                        "replayed_recipe": True,
                        "verified_by_telemetry": ev_name,
                        "instant_post_keys_ran": bool(ran_post),
                        "goal": clean_goal,
                        "steps_executed": len(replay_acts),
                        "cleanup_keys": ran_cleanup,
                        "observation": f"Docking clearance granted ({pad_txt}{stn_txt}).",
                        "message": (
                            f"Docking clearance granted for {pad_txt}{stn_txt} via {ev_name}. "
                            f"{'Throttle zeroed for autodock. ' if ran_post else ''}"
                            f"(Confirm concisely with the pad assignment — do NOT say it was 'already' done.)"
                        ),
                    }
                if outcome == "denied":
                    reason = str(payload.get("Reason") or "Unknown").strip()
                    stn = str(payload.get("StationName") or "").strip()
                    stn_txt = f" at {stn}" if stn else ""
                    deny_callout_txt = _compose_deny_callout(clean_deny_callout, stn_txt, reason)
                    return {
                        "status": "denied",
                        "verified": False,
                        "just_executed": True,
                        "replayed_recipe": True,
                        "do_not_retry": True,
                        "denied_by_telemetry": ev_name,
                        "deny_reason": reason,
                        "instant_post_keys_ran": bool(ran_post),
                        "goal": clean_goal,
                        "steps_executed": len(replay_acts),
                        "cleanup_keys": ran_cleanup,
                        "callout": deny_callout_txt,
                        "observation": f"Request refused{stn_txt}: {reason}.",
                        "message": f"{deny_callout_txt} (Reason: {reason}).{_NO_RETRY_NOTE}",
                    }
                if outcome == "requested":
                    return {
                        "status": "verified_done",
                        "verified": True,
                        "just_executed": True,
                        "replayed_recipe": True,
                        "verified_by_telemetry": ev_name,
                        "instant_post_keys_ran": bool(ran_post),
                        "goal": clean_goal,
                        "steps_executed": len(replay_acts),
                        "cleanup_keys": ran_cleanup,
                        "observation": "Request transmitted (awaiting confirmation).",
                        "message": (
                            f"Request transmitted via {ev_name}. "
                            f"{'Throttle zeroed. ' if ran_post else ''}"
                            f"Confirm briefly that the request was sent."
                        ),
                    }
                unconf_msg = (
                    clean_failure_callout
                    or f"Executed '{clean_goal}', but received no confirmation or denial event."
                )
                return {
                    "status": "unconfirmed",
                    "verified": False,
                    "just_executed": False,
                    "replayed_recipe": True,
                    "do_not_retry": True,
                    "instant_post_keys_ran": bool(ran_post),
                    "goal": clean_goal,
                    "steps_executed": len(replay_acts),
                    "cleanup_keys": ran_cleanup,
                    "callout": clean_failure_callout or f"'{clean_goal}' did not confirm in range — no retry attempted.",
                    "observation": "No confirmation or denial event received.",
                    "message": f"{unconf_msg}{_NO_RETRY_NOTE}",
                }
            matched_replay_ev = _check_telemetry_verified(replay_start_mono)
            if matched_replay_ev:
                ckeys = default_cleanup_keys or learned_recipe.get("cleanup_keys") or []
                ran_cleanup = _run_cleanup_keys(ckeys)
                return {
                    "status": "verified_done",
                    "verified": True,
                    "just_executed": True,
                    "replayed_recipe": True,
                    "verified_by_telemetry": matched_replay_ev,
                    "goal": clean_goal,
                    "steps_executed": len(replay_acts),
                    "cleanup_keys": ran_cleanup,
                    "observation": f"Confirmed via live telemetry event '{matched_replay_ev}'.",
                    "message": (
                        f"Completed '{clean_goal}' just now (telemetry verified via {matched_replay_ev}). "
                        f"(Confirm naturally that it just succeeded — do NOT say it was 'already' done.)"
                    ),
                }
            verify_frame, _, _ = self.capture_viewport()
            replay_verify_prompt = f"""
Inspect this live game screenshot right after replaying a saved UI sequence for the goal: "{clean_goal}".
{synced_ui_binds_block}CRITICAL RULES:
- Do NOT say completed=true if the target action button/icon is still visibly ENABLED, LIT, or shows ANY non-zero cost (even a tiny cost like 10 CR, or even if a resource bar looks almost full).
- Only return completed=true if the target button is now visibly DISABLED / GREYED OUT / 0 cost, OR a clear confirmation banner/state change shows the action just succeeded.
- If a temporary side panel/menu is still open on screen that should be closed to return to gameplay, list the player's actual key(s) to close it in "cleanup_keys" (otherwise []).

Return ONLY JSON:
{{"completed": true or false, "observation": "Brief 1-sentence confirmation of what just succeeded or what is still needed", "cleanup_keys": []}}
"""
            try:
                replay_check = self._call_vision_json(
                    verify_frame,
                    replay_verify_prompt,
                    fast_mode=True,
                    resolution="low",
                    sub_action="ui_replay_verify",
                    loop_step=1,
                ) or {}
            except TypeError:
                replay_check = self._call_vision_json(verify_frame, replay_verify_prompt) or {}
            if bool(replay_check.get("completed")):
                ckeys = replay_check.get("cleanup_keys") or learned_recipe.get("cleanup_keys") or []
                ran_cleanup = _run_cleanup_keys(ckeys)
                obs = str(replay_check.get("observation") or f"Completed '{clean_goal}'.").strip()
                return {
                    "status": "verified_done",
                    "verified": True,
                    "just_executed": True,
                    "replayed_recipe": True,
                    "goal": clean_goal,
                    "steps_executed": len(learned_recipe["actions"]),
                    "cleanup_keys": ran_cleanup,
                    "observation": obs,
                    "message": (
                        f"Completed '{clean_goal}' just now via learned fast replay: {obs} "
                        f"(Confirm naturally that it just succeeded — do NOT say it was 'already' done.)"
                    ),
                }
            if fail_fast:
                ran_cleanup = _cleanup_default_panels()
                fail_obs = str(replay_check.get("observation") or "No confirmation").strip()
                fail_msg = clean_failure_callout or f"'{clean_goal}' did not confirm ({fail_obs})."
                return {
                    "status": "failed",
                    "verified": False,
                    "just_executed": False,
                    "replayed_recipe": True,
                    "do_not_retry": True,
                    "goal": clean_goal,
                    "steps_executed": len(replay_acts),
                    "cleanup_keys": ran_cleanup,
                    "callout": clean_failure_callout or f"'{clean_goal}' failed ({fail_obs}).",
                    "observation": fail_obs,
                    "message": f"{fail_msg}{_NO_RETRY_NOTE}",
                }
            history.append(
                f"Fast replay did not confirm completion ({replay_check.get('observation') or 'adapting from current screen'})"
            )

        capped_steps = max(1, min(10, int(max_steps or 6)))
        pref = str(preferred_input or "auto").lower().strip()
        input_hint = (
            "Prefer KEYBOARD menu navigation (KEYS) relative to the currently highlighted item whenever a highlight cursor is visible; use CLICK only if keyboard navigation is unclear."
            if pref == "keyboard"
            else (
                "Prefer direct mouse CLICK on the visible button/icon."
                if pref == "mouse"
                else "Choose whichever is cleaner and more reliable on this screen: KEYBOARD navigation ('KEYS') relative to the visibly highlighted item/tab (great for 3D cockpit/console menus where highlight cursors remember position), OR direct mouse 'CLICK' on an unambiguous button."
            )
        )

        bg_safety_note = (
            "\n   - BACKGROUND TRIGGER SAFETY: If the player has already navigated into a different sub-menu (such as a Market, Trade, Outfitting, Inventory, Missions, or Map screen) where the target button is NOT visible, IMMEDIATELY return \"CANNOT_COMPLETE\" — NEVER press Escape/Back to close or leave the player's open screen!"
            if abort_on_user_input
            else ""
        )

        for step_num in range(1, capped_steps + 1):
            if _user_took_over():
                return {
                    "status": "aborted_user_active",
                    "verified": False,
                    "goal": clean_goal,
                    "steps_executed": len(recorded_actions),
                    "history": history,
                    "message": f"Yielded '{clean_goal}' because player is actively moving the mouse.",
                }
            frame_bytes, width, height = self.capture_viewport()
            prior_summary = "\n".join(f"  - Step {i + 1}: {h}" for i, h in enumerate(history)) or "  (none yet)"
            has_acted = len(recorded_actions) > 0
            verify_rule = (
                'Check if the action we JUST executed visibly succeeded (e.g., confirmation banner/message visible, target button turned disabled/greyed out/0 cost, or target screen opened).'
                if has_acted
                else 'Check if the GOAL is genuinely already complete with NOTHING left to click/activate.'
            )
            prompt = f"""
You are an autonomous visual UI/menu agent operating inside the game "{self.game_name or 'Active Game'}".
GOAL: "{clean_goal}"

{synced_ui_binds_block}Previous steps already executed in this attempt:
{prior_summary}

Carefully inspect the live screenshot:
1. Identify which menu item, icon, row, or tab is CURRENTLY HIGHLIGHTED / SELECTED (if any).
2. {verify_rule}
   STRICT VERIFICATION GUARD:
   - NEVER return "VERIFIED_DONE" if the target action button/icon (e.g. Refuel, Repair, Restock, Buy, Request, Confirm) is STILL VISIBLY ENABLED, LIT, or shows ANY non-zero cost (even a tiny cost like 10 CR, or even if a fuel/ammo/health bar looks almost full!). You MUST activate/press that button first!
   - Only return "VERIFIED_DONE" when the target button itself is visibly DISABLED / GREYED OUT / 0 cost, OR a clear confirmation banner/state change shows the action succeeded.
   - When returning "VERIFIED_DONE": if earlier steps opened a temporary side panel/overlay to perform this task (and the player should return to the main cockpit/gameplay view), set "cleanup_keys" to the player's actual synced key(s) that close that panel (or ["escape"] if no panel toggle bind is listed); otherwise set "cleanup_keys": [].
3. Check if the GOAL is IMPOSSIBLE from this screen and no obvious key opens the needed menu. If so, return action "CANNOT_COMPLETE" with a clear reason.{bg_safety_note}
4. Otherwise, decide the BEST NEXT ACTION to advance toward the goal:
   - {input_hint}
   - For "KEYS": list the exact ordered keys (or modifier combos like "shift+1") using the PLAYER'S ACTUAL SYNCED KEYBINDS above (never guess default W/S/A/D or 1/E/Q if a synced bind is listed — e.g. if UI Up/Down/Left/Right are bound to "up"/"down"/"left"/"right", emit those exact arrow key names!). You may batch 1-6 clear sequential keys in one step to reduce latency.
   - For "CLICK": return normalized [y, x] coordinates (0-1000 scale, center of target button/icon) and "button" ("left" or "right").

Return ONLY valid JSON:
{{
  "highlighted_now": "What is currently highlighted/focused on screen (or 'none')",
  "observation": "Brief 1-sentence assessment of current UI state",
  "action": "KEYS" | "CLICK" | "VERIFIED_DONE" | "CANNOT_COMPLETE",
  "keys": ["down", "space"],
  "hold_ms": 80,
  "interval_ms": 130,
  "point": [y_normalized, x_normalized],
  "button": "left",
  "wait_ms": 380,
  "cleanup_keys": [],
  "reason": "Only needed for VERIFIED_DONE or CANNOT_COMPLETE"
}}
"""
            try:
                decision = self._call_vision_json(
                    frame_bytes,
                    prompt,
                    fast_mode=True,
                    resolution="medium",
                    sub_action="complete_ui_task",
                    loop_step=step_num,
                )
            except TypeError:
                decision = self._call_vision_json(frame_bytes, prompt)
            if not isinstance(decision, dict) or not decision:
                return {
                    "status": "incomplete",
                    "goal": clean_goal,
                    "steps_executed": len(recorded_actions),
                    "history": history,
                    "message": f"Vision evaluation failed on step {step_num} while attempting '{clean_goal}'.",
                }

            action = str(decision.get("action") or "").upper().strip()
            obs = str(decision.get("observation") or "").strip()
            highlighted = str(decision.get("highlighted_now") or "").strip()
            logger.info(
                "[GAME_NAV] Step %d/%d '%s': highlighted='%s' action=%s keys=%s obs='%s'",
                step_num,
                capped_steps,
                clean_goal[:60],
                highlighted[:50],
                action,
                decision.get("keys") if action == "KEYS" else None,
                obs[:120],
            )

            if action == "VERIFIED_DONE":
                ran_cleanup = _run_cleanup_keys(decision.get("cleanup_keys"))
                raw_reason = str(decision.get("reason") or obs or f"Completed '{clean_goal}'.").strip()
                if recorded_actions:
                    msg = (
                        f"Completed '{clean_goal}' just now ({len(recorded_actions)} step(s)): {raw_reason} "
                        f"(Confirm naturally that it just succeeded — do NOT say it was 'already' done.)"
                    )
                    learned = {
                        "actions": recorded_actions,
                        "cleanup_keys": ran_cleanup,
                    }
                    return {
                        "status": "verified_done",
                        "verified": True,
                        "just_executed": True,
                        "already_done": False,
                        "goal": clean_goal,
                        "steps_executed": len(recorded_actions),
                        "cleanup_keys": ran_cleanup,
                        "learned_recipe": learned,
                        "history": history,
                        "observation": obs,
                        "message": msg,
                    }
                return {
                    "status": "verified_done",
                    "verified": True,
                    "just_executed": False,
                    "already_done": True,
                    "goal": clean_goal,
                    "steps_executed": 0,
                    "cleanup_keys": ran_cleanup,
                    "history": history,
                    "observation": obs,
                    "message": raw_reason,
                }

            if action == "CANNOT_COMPLETE":
                ran_cleanup = _cleanup_default_panels() if recorded_actions else []
                reason = str(decision.get("reason") or obs or f"Cannot complete '{clean_goal}' from current screen.").strip()
                base_cc_msg = clean_failure_callout or reason
                out_cc = {
                    "status": "cannot_complete",
                    "verified": False,
                    "goal": clean_goal,
                    "steps_executed": len(recorded_actions),
                    "cleanup_keys": ran_cleanup,
                    "history": history,
                    "observation": obs,
                    "message": f"{base_cc_msg}{_NO_RETRY_NOTE}" if fail_fast else base_cc_msg,
                }
                if fail_fast:
                    out_cc["do_not_retry"] = True
                if clean_failure_callout:
                    out_cc["callout"] = clean_failure_callout
                return out_cc

            wait_ms = max(180, min(1400, int(decision.get("wait_ms") or 380)))
            wait_sec = wait_ms / 1000.0

            if action == "KEYS":
                keys = decision.get("keys")
                if not isinstance(keys, list) or not keys:
                    history.append(f"Empty KEYS decision ({obs})")
                    continue
                hold_ms = max(60, min(1500, int(decision.get("hold_ms") or 90)))
                clean_keys = [str(k).strip().lower() for k in keys if str(k).strip()]
                default_iv = 380 if ("space" in clean_keys and len(clean_keys) > 1) else 250
                interval_ms = max(180, min(800, int(decision.get("interval_ms") or default_iv)))
                step_action_mono = time.monotonic()
                for idx, key_name in enumerate(clean_keys):
                    _press_key_or_combo(key_name, hold_s=hold_ms / 1000.0)
                    if idx < len(clean_keys) - 1:
                        sleep_ms = max(interval_ms, 400) if key_name == "space" else interval_ms
                        time.sleep(sleep_ms / 1000.0)
                recorded_actions.append({
                    "action": "KEYS",
                    "keys": clean_keys,
                    "hold_ms": hold_ms,
                    "interval_ms": interval_ms,
                    "wait_ms": wait_ms,
                })
                history.append(f"Highlighted='{highlighted}' -> KEYS {clean_keys} ({obs})")
                matched_ev = _check_telemetry_verified(step_action_mono)
                if matched_ev:
                    ran_cleanup = _run_cleanup_keys(default_cleanup_keys or [])
                    learned = {"actions": recorded_actions, "cleanup_keys": ran_cleanup}
                    return {
                        "status": "verified_done",
                        "verified": True,
                        "just_executed": True,
                        "already_done": False,
                        "verified_by_telemetry": matched_ev,
                        "goal": clean_goal,
                        "steps_executed": len(recorded_actions),
                        "cleanup_keys": ran_cleanup,
                        "learned_recipe": learned,
                        "history": history,
                        "observation": f"Confirmed via live telemetry event '{matched_ev}'.",
                        "message": (
                            f"Completed '{clean_goal}' just now via telemetry event '{matched_ev}'. "
                            f"(Confirm naturally that it just succeeded — do NOT say it was 'already' done.)"
                        ),
                    }
                if callable(deny_event_check):
                    d_ev, d_pl = _unpack_ev(deny_event_check(step_action_mono))
                    if d_ev:
                        ran_cleanup = _cleanup_default_panels()
                        reason = str(d_pl.get("Reason") or "Unknown").strip()
                        stn = str(d_pl.get("StationName") or "").strip()
                        stn_txt = f" at {stn}" if stn else ""
                        deny_callout_txt = _compose_deny_callout(clean_deny_callout, stn_txt, reason)
                        return {
                            "status": "denied",
                            "verified": False,
                            "just_executed": True,
                            "do_not_retry": True,
                            "denied_by_telemetry": d_ev,
                            "deny_reason": reason,
                            "goal": clean_goal,
                            "steps_executed": len(recorded_actions),
                            "cleanup_keys": ran_cleanup,
                            "history": history,
                            "callout": deny_callout_txt,
                            "observation": f"Request refused{stn_txt}: {reason}.",
                            "message": f"{deny_callout_txt} (Reason: {reason}).{_NO_RETRY_NOTE}",
                        }
                elapsed_ms = (time.monotonic() - step_action_mono) * 1000.0
                rem_wait_s = max(0.0, (wait_ms - elapsed_ms) / 1000.0) if callable(verify_event_check) else wait_sec
                if rem_wait_s > 0.0:
                    time.sleep(rem_wait_s)

            elif action == "CLICK":
                pt = decision.get("point")
                if not isinstance(pt, (list, tuple)) or len(pt) != 2:
                    history.append(f"Invalid CLICK coordinates ({obs})")
                    continue
                y_norm, x_norm = float(pt[0]), float(pt[1])
                px, py = self._norm_to_screen_px(x_norm, y_norm, width, height)
                inside, win_rect = self._is_point_inside_game_window(px, py, proc)
                if not inside:
                    logger.warning(
                        "[GAME_NAV] Refused out-of-bounds adaptive CLICK (%d, %d) outside game window %s",
                        px,
                        py,
                        win_rect,
                    )
                    history.append(f"Refused out-of-bounds CLICK ({px}, {py}) outside game window {win_rect}")
                    continue
                btn = str(decision.get("button") or "left").lower().strip()
                hold_ms = max(50, min(1500, int(decision.get("hold_ms") or 90)))
                move_mouse_absolute(px, py)
                nudge_mouse_relative(1, 0)
                time.sleep(0.16)
                step_action_mono = time.monotonic()
                click_mouse_button(btn, hold_duration=hold_ms / 1000.0)
                if abort_on_user_input:
                    expected_cursor = _get_cursor_pos()
                recorded_actions.append({
                    "action": "CLICK",
                    "point": [y_norm, x_norm],
                    "button": btn,
                    "hold_ms": hold_ms,
                    "wait_ms": wait_ms,
                })
                history.append(f"Highlighted='{highlighted}' -> CLICK({btn}) at ({px}, {py}) ({obs})")
                matched_ev = _check_telemetry_verified(step_action_mono)
                if matched_ev:
                    ran_cleanup = _run_cleanup_keys(default_cleanup_keys or [])
                    learned = {"actions": recorded_actions, "cleanup_keys": ran_cleanup}
                    return {
                        "status": "verified_done",
                        "verified": True,
                        "just_executed": True,
                        "already_done": False,
                        "verified_by_telemetry": matched_ev,
                        "goal": clean_goal,
                        "steps_executed": len(recorded_actions),
                        "cleanup_keys": ran_cleanup,
                        "learned_recipe": learned,
                        "history": history,
                        "observation": f"Confirmed via live telemetry event '{matched_ev}'.",
                        "message": (
                            f"Completed '{clean_goal}' just now via telemetry event '{matched_ev}'. "
                            f"(Confirm naturally that it just succeeded — do NOT say it was 'already' done.)"
                        ),
                    }
                if callable(deny_event_check):
                    d_ev, d_pl = _unpack_ev(deny_event_check(step_action_mono))
                    if d_ev:
                        ran_cleanup = _cleanup_default_panels()
                        reason = str(d_pl.get("Reason") or "Unknown").strip()
                        stn = str(d_pl.get("StationName") or "").strip()
                        stn_txt = f" at {stn}" if stn else ""
                        deny_callout_txt = _compose_deny_callout(clean_deny_callout, stn_txt, reason)
                        return {
                            "status": "denied",
                            "verified": False,
                            "just_executed": True,
                            "do_not_retry": True,
                            "denied_by_telemetry": d_ev,
                            "deny_reason": reason,
                            "goal": clean_goal,
                            "steps_executed": len(recorded_actions),
                            "cleanup_keys": ran_cleanup,
                            "history": history,
                            "callout": deny_callout_txt,
                            "observation": f"Request refused{stn_txt}: {reason}.",
                            "message": f"{deny_callout_txt} (Reason: {reason}).{_NO_RETRY_NOTE}",
                        }
                elapsed_ms = (time.monotonic() - step_action_mono) * 1000.0
                rem_wait_s = max(0.0, (wait_ms - elapsed_ms) / 1000.0) if callable(verify_event_check) else wait_sec
                if rem_wait_s > 0.0:
                    time.sleep(rem_wait_s)
            else:
                history.append(f"Unknown action '{action}' ({obs})")

        # Final visual verification pass after the last executed step
        final_frame, _, _ = self.capture_viewport()
        verify_prompt = f"""
Inspect this live game screenshot to verify whether the action we JUST executed for "{clean_goal}" succeeded.
{synced_ui_binds_block}CRITICAL: Do NOT return completed=true if the target action button is still visibly enabled/lit or shows a non-zero cost (even 10 CR).
If a temporary side panel/menu should now be closed to return to gameplay, include the player's actual synced close key(s) in "cleanup_keys" (otherwise []).
Return ONLY JSON:
{{"completed": true or false, "observation": "Brief 1-sentence confirmation or what is still missing", "cleanup_keys": []}}
"""
        try:
            final_check = self._call_vision_json(
                final_frame,
                verify_prompt,
                fast_mode=True,
                resolution="low",
                sub_action="ui_final_verify",
                loop_step=capped_steps + 1,
            ) or {}
        except TypeError:
            final_check = self._call_vision_json(final_frame, verify_prompt) or {}
        if bool(final_check.get("completed")):
            ran_cleanup = _run_cleanup_keys(final_check.get("cleanup_keys"))
            obs = str(final_check.get("observation") or f"Completed '{clean_goal}'.").strip()
            learned = {"actions": recorded_actions, "cleanup_keys": ran_cleanup} if recorded_actions else None
            out = {
                "status": "verified_done",
                "verified": True,
                "just_executed": bool(recorded_actions),
                "already_done": not bool(recorded_actions),
                "goal": clean_goal,
                "steps_executed": len(recorded_actions),
                "cleanup_keys": ran_cleanup,
                "history": history,
                "observation": obs,
                "message": (
                    f"Completed '{clean_goal}' just now: {obs} "
                    f"(Confirm naturally that it just succeeded — do NOT say it was 'already' done.)"
                    if recorded_actions
                    else obs
                ),
            }
            if learned:
                out["learned_recipe"] = learned
            return out

        ran_cleanup = _cleanup_default_panels() if (fail_fast or recorded_actions) else []
        fail_obs = str(final_check.get("observation") or "no visual confirmation")
        base_inc_msg = clean_failure_callout or (
            f"Executed {len(recorded_actions)} adaptive UI steps for '{clean_goal}', "
            f"but could not visually confirm completion: {fail_obs}."
        )
        out_inc = {
            "status": "incomplete",
            "verified": False,
            "goal": clean_goal,
            "steps_executed": len(recorded_actions),
            "cleanup_keys": ran_cleanup,
            "history": history,
            "observation": str(final_check.get("observation") or ""),
            "message": f"{base_inc_msg}{_NO_RETRY_NOTE}" if fail_fast else base_inc_msg,
        }
        if fail_fast:
            out_inc["do_not_retry"] = True
        if clean_failure_callout:
            out_inc["callout"] = clean_failure_callout
        return out_inc

    def route_to_map_bookmark(
        self,
        bookmark_number: int,
        category: str = "",
        target_process: Optional[str] = None,
        bookmark_label: str = "",
        in_game_name: str = "",
    ) -> Dict[str, Any]:
        """
        Universal Declarative Map Bookmark Navigator (100% game-agnostic).

        Reads `map_controls["bookmarks"]` from the active game module:
        - When `keyboard_navigation.enabled` is True (e.g. Elite Dangerous Odyssey), runs a
          pure-keyboard, zero-mouse, VR-safe sequence using synced keybinds.
        - Otherwise falls back to the Vision click-and-hold path with optional system search fallback.
        """
        from tools.os_controls import send_directinput_combo, nudge_mouse_relative

        try:
            idx_num = max(1, int(bookmark_number))
        except (TypeError, ValueError):
            return {"status": "error", "message": f"Invalid bookmark number: {bookmark_number!r}."}

        ctrl = getattr(self, "map_controls", {}) or {}
        bm_cfg = ctrl.get("bookmarks") if isinstance(ctrl.get("bookmarks"), dict) else {}
        routing_cfg = ctrl.get("search_routing") if isinstance(ctrl.get("search_routing"), dict) else {}
        kb_cfg = bm_cfg.get("keyboard_navigation") if isinstance(bm_cfg.get("keyboard_navigation"), dict) else {}
        use_keyboard_nav = bool(kb_cfg.get("enabled"))

        if not use_keyboard_nav and not self.client:
            return {"status": "error", "message": "Vision client unavailable for bookmark navigation."}

        default_cat = str(bm_cfg.get("default_category") or "favorites").strip()
        allowed_cats = [str(c).strip() for c in (bm_cfg.get("categories") or []) if str(c).strip()]
        cat_labels = bm_cfg.get("category_labels") if isinstance(bm_cfg.get("category_labels"), dict) else {}
        raw_cat = str(category or "").strip().lower().replace(" ", "_").replace("-", "_")
        if not raw_cat:
            resolved_cat = default_cat
        else:
            # Fuzzy match singular/plural category names (e.g. 'system' -> 'systems', 'favourite' -> 'favorites')
            resolved_cat = raw_cat
            if raw_cat in ("favourite", "favourites", "fav", "favs", "favorite", "favorites"):
                resolved_cat = default_cat
            else:
                for c in allowed_cats:
                    cl = c.lower()
                    cl_lbl = str(cat_labels.get(c) or "").strip().lower().replace(" ", "_").replace("-", "_")
                    if cl == raw_cat or cl_lbl == raw_cat or cl.rstrip("s") == raw_cat.rstrip("s") or (len(raw_cat) >= 4 and raw_cat in cl):
                        resolved_cat = c
                        break

        if allowed_cats and resolved_cat not in allowed_cats:
            if use_keyboard_nav:
                return {
                    "status": "invalid_category",
                    "category": raw_cat,
                    "message": f"Unknown bookmark category '{category}'. Available categories: {', '.join(allowed_cats)}.",
                }
            section_idx = 0
        else:
            section_idx = allowed_cats.index(resolved_cat) if (allowed_cats and resolved_cat in allowed_cats) else 0

        pretty_cat = str(cat_labels.get(resolved_cat) or resolved_cat.replace("_", " ").title()).strip()
        plot_hold_sec = float(bm_cfg.get("plot_hold_sec") or routing_cfg.get("plot_hold_sec") or 1.25)

        proc = target_process or getattr(self, "target_process", "")

        # Resolve map-open bind (shared by keyboard and Vision paths)
        map_candidates = []
        if routing_cfg.get("map_open_action"):
            map_candidates.append(str(routing_cfg["map_open_action"]))
        if isinstance(routing_cfg.get("map_open_actions"), list):
            map_candidates.extend(str(x) for x in routing_cfg["map_open_actions"])
        if not map_candidates:
            map_candidates = ["open galaxy map", "galaxy map open", "open map"]
        fallback_map_key = str(routing_cfg.get("map_key") or "m")
        resolved_map_key, resolved_map_mods = self._resolve_keyboard_bind(map_candidates, fallback_key=fallback_map_key)
        open_wait = float(routing_cfg.get("open_wait_sec") or 1.2)

        def _press_bind(key_name: str, mods: List[str], hold_s: float) -> None:
            if mods:
                send_directinput_combo(mods, key_name, hold_duration=hold_s)
            else:
                send_directinput_key(key_name, duration_sec=hold_s)

        # --- PURE KEYBOARD BOOKMARK NAVIGATION (Zero mouse, zero Vision, VR-safe) ---
        if use_keyboard_nav:
            missing_binds: List[str] = []

            def _resolve_required(actions: Any, label_fallback: str = "") -> Tuple[str, List[str]]:
                act_list = [str(a).strip() for a in (actions or []) if str(a).strip()]
                if not act_list:
                    return "", []
                k, mods = self._resolve_keyboard_bind(act_list, fallback_key="")
                if not k:
                    lbl = label_fallback or act_list[0]
                    if lbl not in missing_binds:
                        missing_binds.append(lbl)
                return k, mods

            open_steps_resolved: List[Tuple[str, List[str], float, float]] = []
            for st_spec in (kb_cfg.get("open_bookmarks_steps") or []):
                if isinstance(st_spec, dict) and st_spec.get("bind_actions"):
                    sk, sm = _resolve_required(st_spec["bind_actions"])
                    hs = max(0.05, float(st_spec.get("hold_ms") or 90) / 1000.0)
                    ds = max(0.05, float(st_spec.get("delay_ms") or 220) / 1000.0)
                    open_steps_resolved.append((sk, sm, hs, ds))

            first_cat_steps_resolved: List[Tuple[str, List[str], float, float]] = []
            cat_down_bind: Tuple[str, List[str]] = ("", [])
            cat_enter_bind: Tuple[str, List[str]] = ("", [])
            if section_idx == 0:
                for st_spec in (kb_cfg.get("first_category_enter_steps") or []):
                    if isinstance(st_spec, dict) and st_spec.get("bind_actions"):
                        sk, sm = _resolve_required(st_spec["bind_actions"])
                        hs = max(0.05, float(st_spec.get("hold_ms") or 90) / 1000.0)
                        ds = max(0.05, float(st_spec.get("delay_ms") or 220) / 1000.0)
                        first_cat_steps_resolved.append((sk, sm, hs, ds))
            else:
                cat_down_bind = _resolve_required(kb_cfg.get("category_step_down_actions") or ["ui panel down", "UI_Down"])
                cat_enter_bind = _resolve_required(kb_cfg.get("category_enter_actions") or ["ui panel select", "UI_Select"])

            item_down_bind: Tuple[str, List[str]] = ("", [])
            if idx_num > 1:
                item_down_bind = _resolve_required(kb_cfg.get("item_step_down_actions") or ["ui panel down", "UI_Down"])

            plot_bind = _resolve_required(kb_cfg.get("plot_bind_actions") or ["ui panel select", "UI_Select"])

            if not resolved_map_key:
                missing_binds.append(map_candidates[0])

            if missing_binds:
                return {
                    "status": "missing_keybinds",
                    "method": "keyboard",
                    "missing_keybinds": missing_binds,
                    "category": pretty_cat,
                    "bookmark_number": idx_num,
                    "message": (
                        f"Missing synced keybind(s) required for keyboard bookmark navigation: {', '.join(missing_binds)}. "
                        f"Please run 'Scan / Sync Keybinds' in the Games tab."
                    ),
                }

            if proc:
                self._focus_game_window_safe(proc, wait_sec=0.15)

            adapter = getattr(self, "telemetry_adapter", None)
            open_tel_field = str(routing_cfg.get("map_open_telemetry_field") or "").strip()
            open_tel_val = routing_cfg.get("map_open_telemetry_value")
            verify_route_field = str(routing_cfg.get("verify_telemetry_field") or "").strip()
            verify_dest_field = str(routing_cfg.get("target_verify_telemetry_field") or "").strip()
            prev_route = ""
            prev_dest = ""
            map_is_open = False
            if adapter is not None and hasattr(adapter, "get_state"):
                try:
                    st0 = adapter.get_state() or {}
                    if verify_route_field:
                        prev_route = str(st0.get(verify_route_field) or "").strip()
                    if verify_dest_field:
                        prev_dest = str(st0.get(verify_dest_field) or "").strip()
                    if open_tel_field and open_tel_val is not None:
                        map_is_open = (st0.get(open_tel_field) == open_tel_val)
                except Exception:
                    pass

            step_hold_s = max(0.05, float(kb_cfg.get("step_hold_ms") or 90) / 1000.0)
            step_delay_s = max(0.05, float(kb_cfg.get("step_delay_ms") or 200) / 1000.0)
            cat_enter_delay_s = max(0.08, float(kb_cfg.get("category_enter_delay_ms") or 320) / 1000.0)

            display_title = str(bookmark_label or in_game_name or f"{pretty_cat} #{idx_num}").strip()
            logger.info(
                "[GAME_NAV] Keyboard bookmark route: category=%s (section=%d) slot=%d label=%r map_open=%s",
                resolved_cat,
                section_idx,
                idx_num,
                display_title,
                map_is_open,
            )

            # 1. Guarantee fresh Galaxy Map cursor state
            if map_is_open and kb_cfg.get("reopen_if_already_open", True):
                _press_bind(resolved_map_key, resolved_map_mods, 0.12)
                time.sleep(0.65)
                _press_bind(resolved_map_key, resolved_map_mods, 0.12)
                time.sleep(open_wait)
            elif not map_is_open:
                _press_bind(resolved_map_key, resolved_map_mods, 0.12)
                time.sleep(open_wait)

            # 2. Open Bookmarks panel and focus inner category bar (★ Favourites)
            for sk, sm, hs, ds in open_steps_resolved:
                _press_bind(sk, sm, hs)
                time.sleep(ds)

            # 3. Enter target category & land on Bookmark #1
            if section_idx == 0:
                for sk, sm, hs, ds in first_cat_steps_resolved:
                    _press_bind(sk, sm, hs)
                    time.sleep(ds)
            else:
                for _ in range(section_idx):
                    _press_bind(cat_down_bind[0], cat_down_bind[1], step_hold_s)
                    time.sleep(step_delay_s)
                _press_bind(cat_enter_bind[0], cat_enter_bind[1], step_hold_s)
                time.sleep(cat_enter_delay_s)

            # 4. Move down to requested 1-indexed slot
            for _ in range(max(0, idx_num - 1)):
                _press_bind(item_down_bind[0], item_down_bind[1], step_hold_s)
                time.sleep(step_delay_s)

            # 5. Hold Select to plot route (zero mouse clicks!)
            _press_bind(plot_bind[0], plot_bind[1], max(0.15, plot_hold_sec))
            time.sleep(0.4)

            # 6. Verify via live telemetry if available
            verified_route = None
            route_jumps = None
            verify_timeout = float(routing_cfg.get("verify_timeout_sec") or 3.0)
            has_telemetry = bool((verify_route_field or verify_dest_field) and adapter is not None and hasattr(adapter, "get_state"))
            if has_telemetry:
                target_ign_low = str(in_game_name or "").strip().lower()
                deadline = time.time() + max(0.2, verify_timeout)
                while time.time() < deadline:
                    try:
                        st = adapter.get_state() or {}
                        r_val = str(st.get(verify_route_field) or "").strip() if verify_route_field else ""
                        d_val = str(st.get(verify_dest_field) or "").strip() if verify_dest_field else ""
                        if r_val and (
                            r_val.lower() != prev_route.lower()
                            or (target_ign_low and r_val.lower() == target_ign_low)
                        ):
                            verified_route = r_val
                            route_jumps = st.get("route_jumps")
                            break
                        if d_val and (
                            d_val.lower() != prev_dest.lower()
                            or (target_ign_low and d_val.lower() == target_ign_low)
                        ):
                            verified_route = d_val
                            route_jumps = st.get("route_jumps")
                            break
                    except Exception:
                        break
                    time.sleep(0.2)

            should_close = bool(bm_cfg.get("close_map_on_verified", routing_cfg.get("close_map_on_verified", False)))
            if should_close and (verified_route or not has_telemetry):
                try:
                    time.sleep(0.25)
                    _press_bind(resolved_map_key, resolved_map_mods, 0.12)
                except Exception:
                    pass

            dest_out = verified_route or in_game_name or display_title
            jump_note = f" ({route_jumps} jumps)" if route_jumps is not None else ""
            if verified_route:
                msg = f"Plotted route via {pretty_cat} bookmark #{idx_num} ('{display_title}') to '{verified_route}'{jump_note}."
            elif has_telemetry:
                msg = f"Selected {pretty_cat} bookmark #{idx_num} ('{display_title}') and held Select to plot (awaiting telemetry confirmation)."
            else:
                msg = f"Selected {pretty_cat} bookmark #{idx_num} ('{display_title}') and held Select to plot."

            return {
                "status": "success" if (verified_route or not has_telemetry) else "partial",
                "method": "keyboard",
                "verified": bool(verified_route),
                "category": pretty_cat,
                "category_id": resolved_cat,
                "section_index": section_idx,
                "bookmark_number": idx_num,
                "bookmark_title": display_title,
                "destination": dest_out,
                "route_jumps": route_jumps,
                "message": msg,
            }

        # --- VISION CLICK FALLBACK (For modules without keyboard_navigation) ---
        if proc:
            self._focus_game_window_safe(proc, wait_sec=0.12)

        init_frame, _, _ = self.capture_viewport()
        if not self.is_map_screen(init_frame):
            if resolved_map_key:
                _press_bind(resolved_map_key, resolved_map_mods, 0.12)
                time.sleep(open_wait)

        # 2. Ensure Bookmarks panel & target category tab are open (up to 3 quick vision steps)
        open_hint = str(bm_cfg.get("open_bookmarks_visual_hint") or "Bookmarks icon on the map sidebar").strip()
        target_entry: Optional[Dict[str, Any]] = None

        for _ in range(3):
            frame, vw, vh = self.capture_viewport()
            inspect_prompt = f"""
You are navigating the Bookmarks panel inside "{self.game_name or 'Active Game'}"'s map.
TARGET: Category "{pretty_cat}", Bookmark #{idx_num} (1-indexed from top of the list).
Available categories in order (if shown as vertical sidebar icons): {allowed_cats or [pretty_cat]}.

Inspect the live screenshot:
1. If the Bookmarks panel is NOT open yet, return state "NEED_OPEN_BOOKMARKS" and normalized [y, x] (0-1000) of the "{open_hint}".
2. If the Bookmarks panel IS open, check its category header (e.g. "FAVOURITES", "SYSTEMS", "BODIES", "STATIONS", etc.).
   - If the open category does NOT match "{pretty_cat}", return state "NEED_SWITCH_CATEGORY" and normalized [y, x] (0-1000) of the "{pretty_cat}" category icon/tab.
3. If the "{pretty_cat}" bookmark list IS visible:
   - Count down from the top (1, 2, 3...) to find item #{idx_num}.
   - Return state "FOUND_BOOKMARK" with:
     - "bookmark_title": the title text of item #{idx_num}
     - "system_name": the parent star system / routable region name printed beneath/inside item #{idx_num} (if visible, else "")
     - "point": [y_normalized, x_normalized] center of item #{idx_num}
   - If there are fewer than {idx_num} items visible in "{pretty_cat}", return state "NOT_FOUND".

Return ONLY JSON:
{{
  "state": "NEED_OPEN_BOOKMARKS" | "NEED_SWITCH_CATEGORY" | "FOUND_BOOKMARK" | "NOT_FOUND",
  "point": [y_normalized, x_normalized],
  "bookmark_title": "",
  "system_name": "",
  "observation": "1-sentence observation"
}}
"""
            try:
                info = self._call_vision_json(frame, inspect_prompt, fast_mode=True) or {}
            except TypeError:
                info = self._call_vision_json(frame, inspect_prompt) or {}

            st_code = str(info.get("state") or "").upper().strip()
            pt = info.get("point")

            if st_code in ("NEED_OPEN_BOOKMARKS", "NEED_SWITCH_CATEGORY") and isinstance(pt, (list, tuple)) and len(pt) == 2:
                px, py = self._norm_to_screen_px(float(pt[1]), float(pt[0]), vw, vh)
                inside, win_rect = self._is_point_inside_game_window(px, py, proc)
                if not inside:
                    logger.warning(
                        "[GAME_NAV] Refused out-of-bounds bookmark %s click (%d, %d) outside game window %s",
                        st_code,
                        px,
                        py,
                        win_rect,
                    )
                    return {
                        "status": "click_out_of_bounds",
                        "category": pretty_cat,
                        "bookmark_number": idx_num,
                        "message": f"Refused bookmark click outside game window bounds ({px}, {py}).",
                    }
                move_mouse_absolute(px, py)
                nudge_mouse_relative(1, 0)
                time.sleep(0.16)
                click_mouse_button("left", hold_duration=0.08)
                time.sleep(0.45)
                continue

            if st_code == "FOUND_BOOKMARK":
                target_entry = info
                break

            return {
                "status": "not_found",
                "category": pretty_cat,
                "bookmark_number": idx_num,
                "message": f"Could not find bookmark #{idx_num} under '{pretty_cat}': {info.get('observation') or 'not visible'}.",
            }

        if not target_entry:
            return {
                "status": "not_found",
                "category": pretty_cat,
                "bookmark_number": idx_num,
                "message": f"Could not open '{pretty_cat}' bookmarks or locate item #{idx_num}.",
            }

        bm_title = str(target_entry.get("bookmark_title") or f"{pretty_cat} #{idx_num}").strip()
        bm_system = str(target_entry.get("system_name") or "").strip()
        pt = target_entry.get("point")

        # 3. Click-and-hold bookmark item to plot route directly
        if isinstance(pt, (list, tuple)) and len(pt) == 2:
            _, vw, vh = self.capture_viewport()
            px, py = self._norm_to_screen_px(float(pt[1]), float(pt[0]), vw, vh)
            inside, win_rect = self._is_point_inside_game_window(px, py, proc)
            if not inside:
                logger.warning(
                    "[GAME_NAV] Refused out-of-bounds bookmark item click (%d, %d) outside game window %s",
                    px,
                    py,
                    win_rect,
                )
            else:
                move_mouse_absolute(px, py)
                nudge_mouse_relative(1, 0)
                time.sleep(0.16)
                click_mouse_button("left", hold_duration=max(0.15, plot_hold_sec))
                time.sleep(0.5)

        # 4. Verify via live telemetry if configured; if not locked in and we read the parent system name,
        #    automatically fall back to search_and_route_destination(bm_system)!
        verify_field = str(routing_cfg.get("verify_telemetry_field") or "").strip()
        adapter = getattr(self, "telemetry_adapter", None)
        verified_route = None
        route_jumps = None
        if verify_field and adapter is not None and hasattr(adapter, "get_state"):
            deadline = time.time() + 1.8
            while time.time() < deadline:
                try:
                    st = adapter.get_state() or {}
                    val = str(st.get(verify_field) or "").strip()
                    if val and (
                        (bm_system and val.lower() == bm_system.lower())
                        or val.lower() in bm_title.lower()
                        or bm_title.lower() in val.lower()
                    ):
                        verified_route = val
                        route_jumps = st.get("route_jumps")
                        break
                except Exception:
                    break
                time.sleep(0.2)

        if verified_route:
            jump_note = f" ({route_jumps} jumps)" if route_jumps is not None else ""
            return {
                "status": "success",
                "verified": True,
                "category": pretty_cat,
                "bookmark_number": idx_num,
                "bookmark_title": bm_title,
                "destination": verified_route,
                "route_jumps": route_jumps,
                "message": f"Plotted route via {pretty_cat} bookmark #{idx_num} ('{bm_title}') to '{verified_route}'{jump_note}.",
            }

        if bm_system:
            fallback_res = self.search_and_route_destination(destination_name=bm_system, target_process=proc)
            fallback_res["bookmark_title"] = bm_title
            fallback_res["category"] = pretty_cat
            fallback_res["bookmark_number"] = idx_num
            return fallback_res

        return {
            "status": "partial",
            "verified": False,
            "category": pretty_cat,
            "bookmark_number": idx_num,
            "bookmark_title": bm_title,
            "message": f"Selected {pretty_cat} bookmark #{idx_num} ('{bm_title}') and attempted to plot, but live telemetry has not confirmed the route yet.",
        }


class GameNavigator(UniversalGameNavigator):
    """
    Backwards-compatible interface extending UniversalGameNavigator.
    Supports existing direct-method callers and test suites while sharing universal primitives.
    """

    def __init__(
        self,
        client=None,
        model_endpoint: str = "gemini-helium",
        target_process: str = "",
        map_controls: Optional[Dict[str, Any]] = None,
        game_name: str = "",
        keybinds: Optional[Dict[str, Any]] = None,
        telemetry_adapter=None,
    ):
        super().__init__(
            client=client,
            model_endpoint=model_endpoint,
            target_process=target_process,
            map_controls=map_controls,
            game_name=game_name,
            keybinds=keybinds,
            telemetry_adapter=telemetry_adapter,
        )

    def capture_screen(self) -> Tuple[bytes, int, int]:
        """Captures the primary monitor and returns JPEG bytes and resolution (width, height)."""
        return self.capture_viewport()

    def pan_map(self, direction: str, distance: int = 350, button: Optional[str] = None):
        """Pans the map canvas toward a cardinal direction using relative mouse dragging or gamepad stick."""
        ctrl = getattr(self, "map_controls", {}) or {}
        preferred_input = ctrl.get("preferred_input", "mouse_keyboard")
        if preferred_input == "gamepad":
            from tools.os_controls import send_gamepad_stick
            stick_map = {
                "north": (0.0, 1.0),
                "south": (0.0, -1.0),
                "east": (1.0, 0.0),
                "west": (-1.0, 0.0),
                "northeast": (0.7, 0.7),
                "northwest": (-0.7, 0.7),
                "southeast": (0.7, -0.7),
                "southwest": (-0.7, -0.7),
            }
            sx, sy = stick_map.get(direction.lower().strip(), (0.0, 0.0))
            if sx != 0.0 or sy != 0.0:
                sent = send_gamepad_stick("right", sx, sy, duration_sec=0.35)
                if sent:
                    time.sleep(0.2)
                    return

        actual_button = button
        if not actual_button:
            pan_method = ctrl.get("pan_method")
            if pan_method == "right_drag":
                actual_button = "right"
            elif pan_method == "left_drag":
                actual_button = "left"
            else:
                actual_button = "left" if ctrl else "right"

        delta_map = {
            "north": (0, distance),
            "south": (0, -distance),
            "east": (-distance, 0),
            "west": (distance, 0),
            "northeast": (-int(distance * 0.7), int(distance * 0.7)),
            "northwest": (int(distance * 0.7), int(distance * 0.7)),
            "southeast": (-int(distance * 0.7), -int(distance * 0.7)),
            "southwest": (int(distance * 0.7), -int(distance * 0.7)),
        }
        dx, dy = delta_map.get(direction.lower().strip(), (0, 0))
        if dx != 0 or dy != 0:
            drag_mouse_relative(dx, dy, button=actual_button, steps=14)
            time.sleep(0.3)

    def locate_landmark_point(self, landmark_description: str, web_context: str = "") -> Optional[Tuple[int, int]]:
        """Uses visual grounding or regional dead-reckoning to find landmark coordinates."""
        if not self.client:
            print("[WARN] [GAME_NAV] No Gemini client provided for visual landmark grounding.")
            return None

        img_bytes, width, height = self.capture_screen()
        intel_block = f"\nRegional Intel / Known Location Hint:\n{web_context}\n" if web_context else ""
        prompt = f"""
Analyze this in-game world map screenshot. Locate the visual landmark, territory, or icon corresponding to: "{landmark_description}".{intel_block}
If the exact landmark or vendor icon is locked behind Fog-of-War or uncharted terrain:
- Identify the parent territory label (e.g. city or region name) or nearest visible boundary.
- Estimate the projected point inside that territory (dead-reckoning).

Return ONLY a JSON object:
{{"found": true, "point": [y_center_normalized, x_center_normalized]}}
Values must be normalized between 0 and 1000.
If neither the landmark nor its containing region/anchor can be found, return {{"found": false}}.
"""
        try:
            data = self._call_vision_json(img_bytes, prompt)
            if data.get("found") and "point" in data and len(data["point"]) == 2:
                y_norm, x_norm = data["point"]
                return self._norm_to_screen_px(x_norm, y_norm, width, height)
        except Exception as e:
            print(f"[ERROR] [GAME_NAV] Vision grounding failed: {e}")
        return None

    def verify_marker_placement(self, target_landmark: str) -> dict:
        """Captures a post-click screenshot to verify destination marker placement."""
        img_bytes, width, height = self.capture_screen()
        if not self.client or not img_bytes:
            return {"accurate": False, "marker_visible": False, "correction_needed": False, "correct_point": None}

        prompt = f"""
        Inspect this in-game map screenshot after a waypoint click was issued.
        Target Landmark: "{target_landmark}"

        Check whether an active destination beacon, waypoint pin, glowing beacon, or navigation path line is visibly present on or near the target landmark.
        Return strictly a JSON object:
        {{
            "marker_visible": true or false,
            "accurate": true or false,
            "correction_needed": true or false,
            "correct_point": [y_center_normalized, x_center_normalized] or null
        }}
        - If NO waypoint pin or navigation beacon is visible on the map, set "marker_visible": false and "accurate": false.
        - If a waypoint pin is clearly visible on or near the landmark, set "marker_visible": true and "accurate": true.
        - If a pin was placed far from the landmark, set "marker_visible": true, "accurate": false, "correction_needed": true, and provide the correct point.
        """
        try:
            return self._call_vision_json(img_bytes, prompt)
        except Exception as e:
            print(f"[WARN] [GAME_NAV] Marker verification parse error: {e}")
            return {"accurate": False, "marker_visible": False, "correction_needed": False, "correct_point": None}

    def pan_and_place_marker_verified(
        self,
        landmark_description: str,
        general_direction: Optional[str] = None,
        click_button: Optional[str] = None,
        pan_button: Optional[str] = None,
        use_gamepad: Optional[bool] = None,
        target_process: Optional[str] = None
    ) -> Dict[str, Any]:
        """Executes map opening (keyboard default), panning, visual localization, click, and verification."""
        ctrl = getattr(self, "map_controls", {}) or {}
        if click_button is None:
            marker_method = ctrl.get("marker_method")
            click_button = "left" if marker_method == "left_click" else "right"
        if pan_button is None:
            pan_method = ctrl.get("pan_method")
            if pan_method == "left_drag":
                pan_button = "left"
            elif pan_method == "right_drag":
                pan_button = "right"
            else:
                pan_button = "left" if ctrl else "right"
        if use_gamepad is None:
            use_gamepad = ctrl.get("preferred_input") == "gamepad"
        # 0. Ensure game window has foreground focus so DirectInput / SendInput registers
        proc = target_process or getattr(self, "target_process", "")
        if proc:
            self._focus_game_window_safe(proc, wait_sec=0.15)

        # 1. Open the in-game map if not already displayed
        initial_frame, width, height = self.capture_screen()
        already_map = self.is_map_screen(initial_frame)
        if not already_map:
            opened = False
            if use_gamepad:
                opened = send_gamepad_button("view", duration_sec=0.1)
            if not opened:
                send_directinput_key("m", duration_sec=0.1)
            time.sleep(0.6)

            # Post-open map screen validation
            check_frame, _, _ = self.capture_screen()
            is_map_result = self.check_is_map_explicit(check_frame)
            if is_map_result is False:
                # If explicit false, re-focus window and retry keypress once
                if proc:
                    self._focus_game_window_safe(proc, wait_sec=0.15)
                send_directinput_key("m", duration_sec=0.15)
                time.sleep(0.6)
                check_frame2, _, _ = self.capture_screen()
                if self.check_is_map_explicit(check_frame2) is False:
                    return {
                        "status": "map_not_open",
                        "success": False,
                        "landmark": landmark_description,
                        "message": (
                            "Attempted to open the map with 'm', but the map screen was not detected. "
                            "Please ensure the game window is focused and 'm' is bound to the map (or open the map manually)."
                        )
                    }
        else:
            print("[INFO] [GAME_NAV] Map screen is already open. Proceeding directly to navigation.")

        # 2. Panning towards target direction if requested
        if general_direction:
            self.pan_map(general_direction, distance=400, button=pan_button)

        # 3. Locate landmark on viewport (enrich with regional web hint on miss for fog-of-war dead-reckoning)
        coords = self.locate_landmark_point(landmark_description)
        web_hint = ""
        if not coords and self.game_name:
            web_hint = self._fetch_landmark_web_context(landmark_description)
            if web_hint:
                coords = self.locate_landmark_point(landmark_description, web_context=web_hint)
        if not coords and not general_direction:
            for test_dir in ["north", "south", "east", "west"]:
                self.pan_map(test_dir, distance=300, button=pan_button)
                coords = (
                    self.locate_landmark_point(landmark_description, web_context=web_hint)
                    if web_hint
                    else self.locate_landmark_point(landmark_description)
                )
                if coords:
                    break

        if not coords:
            return {
                "status": "not_found",
                "success": False,
                "message": f"Could not find '{landmark_description}' on the visible map viewport. Try panning toward the region or zooming out."
            }

        # 4. Click target coordinates (or gamepad button if in controller mode)
        px, py = coords
        if not use_gamepad:
            inside, win_rect = self._is_point_inside_game_window(px, py, proc)
            if not inside:
                logger.warning(
                    "[GAME_NAV] Refused out-of-bounds marker click (%d, %d) outside game window %s",
                    px,
                    py,
                    win_rect,
                )
                return {
                    "status": "click_out_of_bounds",
                    "success": False,
                    "landmark": landmark_description,
                    "placed_at": [px, py],
                    "message": f"Refused to click outside game window bounds at ({px}, {py}) for '{landmark_description}'.",
                }
        move_mouse_absolute(px, py)
        time.sleep(0.15)
        if use_gamepad:
            send_gamepad_button("a", duration_sec=0.1)
        else:
            click_mouse_button(click_button, hold_duration=0.08)

        # 5. Closed-Loop Verification & Auto-Correction
        time.sleep(0.4)
        verification = self.verify_marker_placement(landmark_description)

        marker_seen = (
            verification.get("marker_visible", False)
            or verification.get("accurate", False)
            or verification.get("correction_needed", False)
        )
        if not marker_seen:
            # First attempt may not have registered. Try alternate input
            if use_gamepad:
                print(f"[INFO] [GAME_NAV] Marker not confirmed with Gamepad 'A'. Retrying with Gamepad 'X' at ({px}, {py})...")
                send_gamepad_button("x", duration_sec=0.1)
            else:
                alt_btn = "left" if click_button == "right" else "right"
                print(f"[INFO] [GAME_NAV] Marker not confirmed with {click_button} click. Retrying with {alt_btn} click at ({px}, {py})...")
                inside, win_rect = self._is_point_inside_game_window(px, py, proc)
                if not inside:
                    logger.warning(
                        "[GAME_NAV] Refused out-of-bounds retry marker click (%d, %d) outside game window %s",
                        px,
                        py,
                        win_rect,
                    )
                else:
                    move_mouse_absolute(px, py)
                    time.sleep(0.1)
                    click_mouse_button(alt_btn, hold_duration=0.1)
            time.sleep(0.4)
            verification = self.verify_marker_placement(landmark_description)
            marker_seen = (
                verification.get("marker_visible", False)
                or verification.get("accurate", False)
                or verification.get("correction_needed", False)
            )

        if not marker_seen:
            print(f"[WARN] [GAME_NAV] Waypoint marker was not detected after attempts at ({px}, {py}).")
            return {
                "status": "marker_unverified",
                "success": False,
                "placed_at": [px, py],
                "landmark": landmark_description,
                "message": f"Issued waypoint placement at coordinates ({px}, {py}) for '{landmark_description}', but no active waypoint marker was detected on the map. The game may require a specific key or button to set waypoints."
            }

        # Auto-correction if marker landed far from landmark
        if verification.get("correction_needed") and verification.get("correct_point"):
            correct_pt = verification["correct_point"]
            if isinstance(correct_pt, (list, tuple)) and len(correct_pt) == 2:
                _, width, height = self.capture_screen()
                c_y_norm, c_x_norm = correct_pt
                corr_px, corr_py = self._norm_to_screen_px(c_x_norm, c_y_norm, width, height)

                if not use_gamepad:
                    inside, win_rect = self._is_point_inside_game_window(corr_px, corr_py, proc)
                    if not inside:
                        logger.warning(
                            "[GAME_NAV] Refused out-of-bounds auto-correction click (%d, %d) outside game window %s",
                            corr_px,
                            corr_py,
                            win_rect,
                        )
                        return {
                            "status": "click_out_of_bounds",
                            "success": False,
                            "placed_at": [corr_px, corr_py],
                            "initial_point": [px, py],
                            "landmark": landmark_description,
                            "message": f"Refused auto-correction click outside game window bounds at ({corr_px}, {corr_py}).",
                        }
                move_mouse_absolute(corr_px, corr_py)
                time.sleep(0.15)
                if use_gamepad:
                    send_gamepad_button("a", duration_sec=0.1)
                else:
                    click_mouse_button(click_button, hold_duration=0.08)
                time.sleep(0.3)

                return {
                    "status": "success",
                    "success": True,
                    "placed_at": [corr_px, corr_py],
                    "initial_point": [px, py],
                    "landmark": landmark_description,
                    "verified": True,
                    "auto_corrected": True,
                    "message": f"Waypoint placed and auto-corrected to ({corr_px}, {corr_py}) for '{landmark_description}'."
                }

        return {
            "status": "success",
            "success": True,
            "placed_at": [px, py],
            "landmark": landmark_description,
            "verified": True,
            "auto_corrected": False,
            "message": f"Waypoint successfully placed and verified at ({px}, {py}) for '{landmark_description}'."
        }

    def pan_and_place_marker(
        self,
        landmark_description: str,
        general_direction: Optional[str] = None,
        click_button: Optional[str] = None,
        use_gamepad: Optional[bool] = None,
        target_process: Optional[str] = None
    ) -> Dict[str, Any]:
        """Wrapper maintaining backwards-compatibility, executing verified placement."""
        return self.pan_and_place_marker_verified(
            landmark_description=landmark_description,
            general_direction=general_direction,
            click_button=click_button,
            use_gamepad=use_gamepad,
            target_process=target_process
        )
