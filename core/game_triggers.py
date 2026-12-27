"""
core/game_triggers.py - 100% Game-Agnostic Event Triggers (When/If -> Then) & Companion Chit-Chat Engine.

- GameTriggerEngine: Listens to live telemetry events, evaluates optional condition guards,
  respects Spotter-Only safety mode and per-rule cooldowns, and executes matching actions
  strictly sequentially in a background queue (keybind, macro, key_sequence, ui_task, speak).
- CompanionChitChatManager: Delivers organic, non-intrusive companion banter triggered by
  notable telemetry events or idle cruising, with optional Screen Peek and optional Casual Profanity.
"""

import asyncio
from datetime import datetime, timezone
import json
import os
import queue
import random
import re
import tempfile
import threading
import time
import uuid
from typing import Any, Callable, Dict, List, Optional, Tuple

from core.logger import get_logger

logger = get_logger("GameTriggers")

_CMDR_DECORATE_NAME_RE = re.compile(r"\$cmdr_decorate:#name=([^;]+);?", re.IGNORECASE)
_CMDR_PREFIX_OR_CREW_RE = re.compile(r"(?:^|\b)(?:crew\s+)?cmdr\.?\s+(.+)$", re.IGNORECASE)


def _normalize_commander_name(raw_name: Any) -> str:
    """Normalizes a Commander name, stripping leading CMDR/Commander prefixes."""
    s = re.sub(r"\s+", " ", str(raw_name or "").strip())
    if not s:
        return ""
    s = re.sub(r"^(?:cmdr|commander)\.?\s+", "", s, flags=re.IGNORECASE).strip()
    if s.lower() in ("unknown", "none", "—", "-"):
        return ""
    return s


def _parse_cmdr_target(pilot_loc: Any = "", pilot_raw: Any = "") -> Tuple[bool, str]:
    """
    Detects human CMDR targets (including 'Crew CMDR <Name>' and
    '$RolePanel2_crew; $cmdr_decorate:#name=<Name>;') and returns (is_player, cmdr_name).
    """
    raw_s = str(pilot_raw or "").strip()
    loc_s = str(pilot_loc or "").strip()
    for cand in (raw_s, loc_s):
        if not cand:
            continue
        m = _CMDR_DECORATE_NAME_RE.search(cand)
        if m:
            return True, _normalize_commander_name(m.group(1))
    for cand in (loc_s, raw_s):
        if not cand:
            continue
        m = _CMDR_PREFIX_OR_CREW_RE.search(cand)
        if m:
            return True, _normalize_commander_name(m.group(1))
    if "$cmdr_decorate" in raw_s.lower() or "$cmdr_decorate" in loc_s.lower():
        return True, ""
    return False, ""


def _resolve_current_vehicle_label(state: Dict[str, Any]) -> str:
    """Returns a friendly spoken label for the player's current vehicle when away from the main ship."""
    tokens = " ".join(
        str(state.get(k) or "").strip().lower()
        for k in ("srv_type", "ship_type", "ship_display_name")
    )
    if "lander01" in tokens or "nomad" in tokens:
        return "the Nomad"
    if "scorpion" in tokens or "combat_multicrew_srv" in tokens:
        return "the Scorpion"
    if "scarab" in tokens or "testbuggy" in tokens:
        return "the Scarab"
    if state.get("in_fighter"):
        return "the fighter"
    if state.get("in_srv"):
        return "the SRV"
    if state.get("on_foot"):
        return "on foot"
    return ""


_SLF_SHIP_CODES = (
    "empire_fighter",
    "federation_fighter",
    "independent_fighter",
    "gdn_hybrid_fighter",
)
_SLF_SHIP_EXACT_NAMES = frozenset({
    "gu-97",
    "gu-97 imperial fighter",
    "imperial fighter",
    "f63 condor",
    "condor",
    "taipan",
    "taipan fighter",
    "xg7 trident",
    "trident",
    "xg8 javelin",
    "javelin",
    "xg9 lance",
    "lance",
})
_SLF_SHIP_SUBSTRINGS = (
    "gu-97",
    "f63 condor",
    "taipan",
    "imperial fighter",
    "xg7 trident",
    "xg8 javelin",
    "xg9 lance",
)


def _is_slf_ship(raw_ship_code: Any = "", ship_display: Any = "") -> bool:
    """Returns True only for Ship-Launched Fighters (excludes Fer-de-Lance)."""
    code = str(raw_ship_code or "").strip().lower()
    disp = str(ship_display or "").strip().lower()
    if any(tok in code for tok in _SLF_SHIP_CODES):
        return True
    if disp in _SLF_SHIP_EXACT_NAMES:
        return True
    if any(tok in disp for tok in _SLF_SHIP_SUBSTRINGS):
        return True
    return False


def evaluate_trigger_condition(condition: str, state: Optional[Dict[str, Any]], flags: Optional[Dict[str, bool]] = None) -> bool:
    """
    Safely evaluates a simple boolean guard expression against telemetry state/flags.
    Supports:
      - `state.docked`, `!state.hardpoints_deployed`, `not state.in_combat`
      - `state.fuel_pct < 25`, `state.hull >= 80`, `state.star_system == Sol`
      - Compound `and` / `&&` clauses
    Returns True if condition is empty or satisfied.
    """
    cond = str(condition or "").strip()
    if not cond:
        return True

    st = dict(state or {})
    if isinstance(flags, dict):
        for fk, fv in flags.items():
            st.setdefault(fk, fv)

    clauses = [c.strip() for c in re.split(r"\s+(?:and|&&)\s+", cond, flags=re.IGNORECASE) if c.strip()]
    for clause in clauses:
        neg = False
        if clause.startswith("!"):
            neg = True
            clause = clause[1:].strip()
        elif clause.lower().startswith("not "):
            neg = True
            clause = clause[4:].strip()

        # Comparison operator?
        cmp_match = re.match(r"^(?:state\.)?([A-Za-z0-9_]+)\s*(==|!=|<=|>=|<|>)\s*(.+)$", clause)
        if cmp_match:
            key, op, raw_rhs = cmp_match.group(1), cmp_match.group(2), cmp_match.group(3).strip().strip("'\"")
            lhs = st.get(key)
            ok = False
            try:
                lhs_f = float(lhs)
                rhs_f = float(raw_rhs)
                if op == "==":
                    ok = lhs_f == rhs_f
                elif op == "!=":
                    ok = lhs_f != rhs_f
                elif op == "<":
                    ok = lhs_f < rhs_f
                elif op == "<=":
                    ok = lhs_f <= rhs_f
                elif op == ">":
                    ok = lhs_f > rhs_f
                elif op == ">=":
                    ok = lhs_f >= rhs_f
            except (TypeError, ValueError):
                lhs_s = str(lhs if lhs is not None else "").strip().lower()
                rhs_s = raw_rhs.lower()
                if op == "==":
                    ok = lhs_s == rhs_s
                elif op == "!=":
                    ok = lhs_s != rhs_s
            if neg:
                ok = not ok
            if not ok:
                return False
            continue

        # Simple truthy flag check
        key = clause[6:] if clause.lower().startswith("state.") else clause
        val = bool(st.get(key, False))
        if neg:
            val = not val
        if not val:
            return False

    return True


def _dispatch_engine_proactive_prompt(
    engine: Any,
    prompt: str,
    voice_name: Optional[str] = None,
    voice_accent: Optional[str] = None,
    topic_hint: Optional[str] = None,
    character_id: Optional[str] = None,
) -> bool:
    """Safely schedules `engine.inject_tactical_alert(prompt, ...)` on the engine's asyncio loop."""
    if engine is None or not prompt:
        return False
    if not getattr(engine, "is_running", False):
        return False
    if getattr(engine, "is_speaking", False) or getattr(engine, "_is_speaking", False):
        return False
    coro_fn = getattr(engine, "inject_tactical_alert", None)
    if not callable(coro_fn):
        return False
    loop = getattr(engine, "loop", None) or getattr(engine, "_loop", None)
    try:
        if loop is not None and getattr(loop, "is_running", lambda: False)():
            try:
                coro = coro_fn(
                    prompt,
                    voice_name=voice_name,
                    voice_accent=voice_accent,
                    topic_hint=topic_hint,
                    character_id=character_id,
                )
            except TypeError:
                coro = coro_fn(prompt)
            asyncio.run_coroutine_threadsafe(coro, loop)
            return True
    except Exception as e:
        logger.debug("[TRIGGERS] Failed scheduling proactive prompt: %s", e)
    return False


def _is_game_process_actively_running(game_manager: Any, game_id: str) -> bool:
    """
    Returns True only when the target game is actually running.
    Prevents Chit-Chat, Vision Screen Peek, In-Game Chat Relay, and automatic background
    triggers from firing while the user is just chatting or browsing tabs with no game open.
    """
    if not game_manager or not game_id:
        return False
    prof = game_manager.get_profile(game_id) if hasattr(game_manager, "get_profile") else None
    has_proc_spec = bool(
        isinstance(prof, dict)
        and (str(prof.get("process_name") or "").strip() or str(prof.get("executable") or "").strip())
    )
    if hasattr(game_manager, "is_game_running") and callable(game_manager.is_game_running):
        if has_proc_spec:
            try:
                return bool(game_manager.is_game_running(game_id))
            except Exception:
                return False
    return bool(getattr(game_manager, "game_mode_enabled", False))


def _resolve_ed_neutron_boost_multiplier(
    raw_event: Optional[Dict[str, Any]],
    state_snapshot: Optional[Dict[str, Any]],
    game_manager: Any,
    active_neutron_route: Optional[Dict[str, Any]] = None,
) -> float:
    """Cross-checks live FSD / ship telemetry to determine the exact neutron boost multiplier (6x Mk II vs 4x standard)."""
    if isinstance(raw_event, dict) and raw_event.get("BoostValue") is not None:
        try:
            bv = float(raw_event["BoostValue"])
            if bv > 1.0:
                return bv
        except (TypeError, ValueError):
            pass

    st = state_snapshot if isinstance(state_snapshot, dict) else {}
    if st.get("has_mkii_fsd"):
        return 6.0

    mods = st.get("ship_modules")
    if isinstance(mods, list):
        for m in mods:
            item_low = str((m.get("item") or m.get("Item") or "") if isinstance(m, dict) else m).strip().lower()
            if "overchargebooster_mkii" in item_low:
                return 6.0

    plotter = getattr(game_manager, "ed_plotter", None) if game_manager is not None else None
    p_tel: Dict[str, Any] = {}
    if plotter is not None:
        try:
            raw_ptel = getattr(plotter, "telemetry", None)
            if isinstance(raw_ptel, dict):
                p_tel = raw_ptel
            elif hasattr(plotter, "get_snapshot"):
                snap = plotter.get_snapshot() or {}
                if isinstance(snap.get("telemetry"), dict):
                    p_tel = snap["telemetry"]
        except Exception:
            p_tel = {}

    if p_tel.get("has_mkii_fsd"):
        return 6.0

    if isinstance(active_neutron_route, dict) and active_neutron_route.get("supercharge_multiplier") is not None:
        try:
            rm = float(active_neutron_route["supercharge_multiplier"])
            if rm > 1.0:
                return rm
        except (TypeError, ValueError):
            pass

    ship_blob = " ".join(
        str(v or "")
        for v in (
            st.get("ship_type"),
            st.get("ship_display_name"),
            st.get("ship_name"),
            p_tel.get("ship_type"),
            p_tel.get("ship_name"),
        )
    ).lower()
    if "caspian" in ship_blob or "explorer_nx" in ship_blob:
        return 6.0

    if st.get("supercharge_boost_value") is not None:
        try:
            sb = float(st["supercharge_boost_value"])
            if sb > 1.0:
                return sb
        except (TypeError, ValueError):
            pass

    return 4.0


ED_NEUTRON_HIGHWAY_QUIET_RANGE_SEC: Tuple[float, float] = (140.0, 210.0)
ED_RECENT_REFUEL_NOTICE_SUPPRESS_SEC: float = 180.0
_ED_KGBFOAM_STAR_RE = re.compile(r"^[KGBFOAM](?:[0-9]|\s|\(|$)")


def _is_ed_kgbfoam_star(star_class: Any) -> bool:
    """Returns True for Elite Dangerous scoopable KGBFOAM star classes (never matches MS carbon stars, N, D, L/T/Y, etc.)."""
    sc = str(star_class or "").strip().upper()
    if not sc:
        return False
    return bool(_ED_KGBFOAM_STAR_RE.match(sc))


def _get_active_ed_neutron_route(game_manager: Any) -> Optional[Dict[str, Any]]:
    """Returns the active Neutron Superhighway route dict if one is active with remaining hops, else None."""
    plotter = getattr(game_manager, "ed_plotter", None) if game_manager is not None else None
    if plotter is None or not hasattr(plotter, "get_snapshot"):
        return None
    try:
        snap = plotter.get_snapshot() or {}
        if snap.get("active_route_type") != "neutron":
            return None
        n_cand = (snap.get("routes") or {}).get("neutron")
        if not isinstance(n_cand, dict):
            return None
        n_hops = n_cand.get("hops") or []
        if any(isinstance(h, dict) and h.get("status") != "completed" for h in n_hops):
            return n_cand
    except Exception:
        return None
    return None


_ED_NEUTRON_BOOST_STYLES: Tuple[Tuple[str, str], ...] = (
    (
        "ultra_short",
        "LENGTH: ULTRA-SHORT (3-8 words max, one punchy line). Give a crisp cockpit confirmation that the supercharge is locked and we can pull clear (e.g., 'Boost locked — clear the cone.' or 'Drive's hot, punch it.'). Do NOT mention the multiplier, percentage, or light-years.",
    ),
    (
        "ultra_short",
        "LENGTH: ULTRA-SHORT (4-9 words max, one clipped line). Confirm the drive drank the jet stream and we're ready to jump in your own words. Skip all numbers and multipliers, and do NOT say 'pull us clear of the jet cone' verbatim.",
    ),
    (
        "short",
        "LENGTH: SHORT (1 brisk sentence, ~10-18 words). Focus on ship handling — steadying out of the relativistic plume or shrugging off the turbulence now that the FSD is charged. Do NOT mention the boost multiplier or percentage.",
    ),
    (
        "short",
        "LENGTH: SHORT (1 conversational sentence, ~10-18 words). Comment on our highway rhythm and momentum — another clean scoop in the books and ready to slingshot forward. Skip citing numbers or multipliers.",
    ),
    (
        "short",
        "LENGTH: SHORT (1 crisp sentence, ~10-18 words). Confirm the drive is fully supercharged and ready to throw us downrange; you may optionally mention the exact boost strength only if it sounds completely natural.",
    ),
    (
        "long",
        "LENGTH: LONGER (2-3 vivid sentences). Take a brief breath to appreciate the sheer power or eerie beauty of riding a spinning neutron star's magnetic jet stream as we clear the cone. Keep phrasing fresh and conversational — avoid stock catchphrases or reciting stats unless it flows naturally.",
    ),
    (
        "long",
        "LENGTH: LONGER (2-3 relaxed sentences). Give a colorful bridge check-in after clearing the plume — comment on how smoothly the drive is handling the highway, how we're eating up the distance, or a touch of dry co-pilot humor. Skip reciting the multiplier unless it genuinely adds to the line.",
    ),
)

_ED_NEUTRON_STARTJUMP_STYLES: Tuple[Tuple[str, str], ...] = (
    (
        "ultra_short",
        "LENGTH: ULTRA-SHORT (4-10 words max, one snappy line). Give a quick astrogation callout that we're jumping to the next neutron star. Do NOT recite the destination, remaining light-years, or boost multiplier.",
    ),
    (
        "ultra_short",
        "LENGTH: ULTRA-SHORT (4-10 words max, one clipped line). Quick readiness cue as the FSD spools up for the next plume (e.g., 'Spooling for the next neutron — brace for the cone.'). Skip all numbers and multipliers.",
    ),
    (
        "short",
        "LENGTH: SHORT (1 brisk sentence, ~10-18 words). Announce FSD spin-up for the next neutron star with a fresh angle (turbulence prep, clipping the outer tail, or keeping our stride). Do NOT mention the boost multiplier or remaining light-years.",
    ),
    (
        "short",
        "LENGTH: SHORT (1 conversational sentence, ~10-18 words). Note the jump into the next neutron waypoint and our steady pace along the highway. Skip mentioning the boost multiplier.",
    ),
    (
        "long",
        "LENGTH: LONGER (2-3 relaxed sentences). Give a warm, varied long-haul nav check-in as the drive charges — remark on our progress across the galaxy, how the ship is holding up, or the rhythm of neutron-hopping. Do NOT recycle stock phrasing like 'shave a massive chunk' and only mention boost strength if it flows naturally.",
    ),
    (
        "long",
        "LENGTH: LONGER (2-3 atmospheric sentences). Share an evocative co-pilot remark while the FSD spools for the next neutron drop — the hum of the drive, witchspace anticipation, or the sight of another spinning pulsar ahead. Skip reciting the multiplier unless it fits naturally.",
    ),
)


class GameTriggerEngine:
    """
    Executes declarative `When / If -> Then` automation rules sequentially in a worker thread.
    """

    def __init__(
        self,
        game_manager: Any,
        engine: Any = None,
        vr_preset_callback: Optional[Callable[[str, str], Dict[str, Any]]] = None,
        vr_preset_debounce_sec: float = 3.0,
        clock: Optional[Callable[[], float]] = None,
    ):
        self.game_manager = game_manager
        self.engine = engine
        self.vr_preset_callback = vr_preset_callback
        self._vr_preset_debounce_sec = max(0.0, float(vr_preset_debounce_sec))
        self._clock = clock or time.monotonic
        self._vr_preset_last: Dict[str, Tuple[str, float]] = {}
        self._queue: "queue.Queue[Optional[Dict[str, Any]]]" = queue.Queue()
        self._cooldowns: Dict[str, float] = {}
        self._ed_neutron_next_allowed_ts: Optional[float] = None
        self._ed_neutron_route_key: str = ""
        self._ed_neutron_last_length_bucket: Optional[str] = None
        self._ed_neutron_last_style_idx: Dict[str, int] = {}
        self._ed_system_star_classes: Dict[str, str] = {}
        self._ed_last_fuel_notice_ts: Optional[float] = None
        self._lock = threading.Lock()
        self._running = True
        self._worker = threading.Thread(target=self._worker_loop, daemon=True, name="GameTriggerWorker")
        self._worker.start()

    def stop(self) -> None:
        self._running = False
        try:
            self._queue.put_nowait(None)
        except Exception:
            pass

    def handle_event(
        self,
        game_id: str,
        event_type: str,
        raw_event: Optional[Dict[str, Any]] = None,
        state_snapshot: Optional[Dict[str, Any]] = None,
    ) -> int:
        """
        Evaluates all enabled triggers for `game_id` against `event_type` and enqueues matches.
        Returns the number of rules enqueued.
        """
        if not self._running or not game_id or not event_type:
            return 0
        if not self.game_manager or not hasattr(self.game_manager, "get_triggers"):
            return 0
        if not _is_game_process_actively_running(self.game_manager, game_id):
            return 0

        triggers = self.game_manager.get_triggers(game_id)
        if not triggers:
            return 0

        ev_lower = str(event_type).strip().lower()
        if ev_lower == "startjump" and isinstance(raw_event, dict):
            sj_sys = str(raw_event.get("StarSystem") or "").strip().lower()
            sj_cls = str(raw_event.get("StarClass") or "").strip().upper()
            if sj_sys and sj_cls:
                with self._lock:
                    self._ed_system_star_classes[sj_sys] = sj_cls
                    if len(self._ed_system_star_classes) > 32:
                        oldest = next(iter(self._ed_system_star_classes))
                        self._ed_system_star_classes.pop(oldest, None)
        adapter = getattr(self.game_manager, "active_telemetry_adapter", None)
        flags = adapter.get_state_flags() if (adapter and hasattr(adapter, "get_state_flags")) else {}
        now = time.time()
        enqueued = 0

        for rule in triggers:
            if not isinstance(rule, dict) or not rule.get("enabled", False):
                continue
            rule_ev = str(rule.get("event") or "").strip().lower()
            if not rule_ev or rule_ev != ev_lower:
                continue

            # Condition guard
            cond = str(rule.get("condition") or "").strip()
            if cond and not evaluate_trigger_condition(cond, state_snapshot, flags):
                continue

            # Per-rule cooldown
            tid = str(rule.get("id") or rule.get("name") or "")
            cd_key = f"{game_id}:{tid}"
            cd_sec = max(0.0, float(rule.get("cooldown_sec") or 5.0))
            with self._lock:
                last_ts = self._cooldowns.get(cd_key, 0.0)
                if (now - last_ts) < cd_sec:
                    continue
                self._cooldowns[cd_key] = now

            self._queue.put({
                "game_id": game_id,
                "rule": dict(rule),
                "raw_event": dict(raw_event or {}),
                "state_snapshot": dict(state_snapshot or {}),
                "enqueued_at": now,
            })
            enqueued += 1

        return enqueued

    def _drain_pending_ui_tasks(self, game_id: str) -> int:
        """Drops any remaining queued background `ui_task` jobs for `game_id` so Soleneth yields immediately to the player."""
        kept: List[Any] = []
        dropped = 0
        while True:
            try:
                item = self._queue.get_nowait()
            except queue.Empty:
                break
            if item is None:
                kept.append(None)
                break
            r = item.get("rule") if isinstance(item, dict) else None
            if (
                isinstance(item, dict)
                and item.get("game_id") == game_id
                and isinstance(r, dict)
                and str(r.get("action_type") or "").strip().lower() == "ui_task"
            ):
                dropped += 1
            else:
                kept.append(item)
        for item in kept:
            self._queue.put(item)
        return dropped

    def _worker_loop(self) -> None:
        while self._running:
            try:
                job = self._queue.get(timeout=0.5)
            except queue.Empty:
                continue
            if job is None:
                break
            try:
                rule = job.get("rule") or {}
                atype = str(rule.get("action_type") or "").strip().lower()
                enq_ts = float(job.get("enqueued_at") or time.time())
                if atype == "ui_task" and (time.time() - enq_ts) > 20.0:
                    logger.info(
                        "[TRIGGERS] Dropping stale queued ui_task '%s' (age=%.1fs) so player controls are not interrupted.",
                        rule.get("name") or rule.get("id"),
                        time.time() - enq_ts,
                    )
                    continue
                res = self.execute_trigger_rule(
                    game_id=job["game_id"],
                    rule=rule,
                    raw_event=job.get("raw_event"),
                    state_snapshot=job.get("state_snapshot"),
                    is_test=False,
                )
                if atype == "ui_task" and isinstance(res, dict) and res.get("status") in ("aborted_user_active", "cannot_complete"):
                    dropped = self._drain_pending_ui_tasks(job["game_id"])
                    if dropped:
                        logger.info(
                            "[TRIGGERS] Yielded to player (%s); cleared %d remaining queued ui_task(s).",
                            res.get("status"),
                            dropped,
                        )
            except Exception as e:
                logger.warning("[TRIGGERS] Rule execution error: %s", e)

    def _should_fire_ed_neutron_highway_callout(self, active_neutron_route: Dict[str, Any]) -> bool:
        """Shared randomized quiet window across StartJump and JetConeBoost on an active Neutron Superhighway."""
        start_sys = str(active_neutron_route.get("start_system") or "").strip().lower()
        dest_sys = str(active_neutron_route.get("destination_system") or "").strip().lower()
        route_key = f"{start_sys}->{dest_sys}"
        with self._lock:
            now = float(self._clock())
            if route_key != self._ed_neutron_route_key:
                self._ed_neutron_route_key = route_key
                self._ed_neutron_next_allowed_ts = None
            if self._ed_neutron_next_allowed_ts is not None and now < self._ed_neutron_next_allowed_ts:
                return False
            lo, hi = ED_NEUTRON_HIGHWAY_QUIET_RANGE_SEC
            self._ed_neutron_next_allowed_ts = now + random.uniform(lo, hi)
            return True

    def _pick_ed_neutron_style(self, kind: str, styles: Tuple[Tuple[str, str], ...]) -> Tuple[str, str]:
        """Selects a callout style while avoiding back-to-back length buckets and exact prompt indices."""
        with self._lock:
            last_idx = self._ed_neutron_last_style_idx.get(kind)
            last_bucket = self._ed_neutron_last_length_bucket
            candidates = [
                idx for idx in range(len(styles))
                if idx != last_idx and styles[idx][0] != last_bucket
            ]
            if not candidates:
                candidates = [idx for idx in range(len(styles)) if idx != last_idx]
            if not candidates:
                candidates = list(range(len(styles)))
            chosen_idx = random.choice(candidates)
            bucket, directive = styles[chosen_idx]
            self._ed_neutron_last_style_idx[kind] = chosen_idx
            self._ed_neutron_last_length_bucket = bucket
            return (bucket, directive)

    def _is_current_system_scoopable(
        self,
        state_snapshot: Optional[Dict[str, Any]],
        active_neutron_route: Optional[Dict[str, Any]] = None,
    ) -> bool:
        """Returns True if the ship is currently in a scoopable KGBFOAM system based on live/cached telemetry."""
        st = state_snapshot if isinstance(state_snapshot, dict) else {}
        cur_sys = str(st.get("star_system") or "").strip()
        cur_low = cur_sys.lower()

        # 1. Check live state_snapshot next_star_* (matches current system after jump or when starSystem unset)
        next_sys = str(st.get("next_star_system") or "").strip().lower()
        next_cls = str(st.get("next_star_class") or "").strip()
        if next_cls and (not cur_low or not next_sys or next_sys == cur_low) and _is_ed_kgbfoam_star(next_cls):
            return True

        # 2. Check recently recorded StartJump destination classes
        if cur_low:
            with self._lock:
                cached_cls = self._ed_system_star_classes.get(cur_low)
            if _is_ed_kgbfoam_star(cached_cls):
                return True

        # 3. Check active Neutron Superhighway hop matching current system
        if cur_low and isinstance(active_neutron_route, dict):
            for h in (active_neutron_route.get("hops") or []):
                if not isinstance(h, dict):
                    continue
                if str(h.get("system") or "").strip().lower() == cur_low:
                    if h.get("must_refuel") or _is_ed_kgbfoam_star(h.get("star_class")):
                        return True

        # 4. Non-blocking check of cached EDSystemIntelManager primary star
        if cur_sys:
            try:
                from core.game_extensions import load_bundled_submodule
                intel_mod = load_bundled_submodule("elite_dangerous", "system_intel")
                if intel_mod and hasattr(intel_mod, "get_ed_system_intel_manager"):
                    snap = intel_mod.get_ed_system_intel_manager().get_cached_system_intel(cur_sys)
                    if isinstance(snap, dict):
                        for b in (snap.get("bodies") or []):
                            if isinstance(b, dict) and str(b.get("kind") or "").lower() == "star":
                                if _is_ed_kgbfoam_star(b.get("spectral_class") or b.get("subtype")):
                                    return True
                                break
            except Exception:
                pass

        return False

    def execute_trigger_rule(
        self,
        game_id: str,
        rule: Dict[str, Any],
        raw_event: Optional[Dict[str, Any]] = None,
        state_snapshot: Optional[Dict[str, Any]] = None,
        is_test: bool = False,
    ) -> Dict[str, Any]:
        """Executes a single trigger rule's THEN action (respects Spotter-Only safety mode)."""
        if not isinstance(rule, dict):
            return {"status": "error", "message": "Invalid trigger rule."}

        action_type = str(rule.get("action_type") or "keybind").strip().lower()
        rule_name = str(rule.get("name") or rule.get("id") or "Trigger")

        # Anti-cheat Spotter-Only safety enforcement
        input_mode = (
            self.game_manager.get_input_mode(game_id)
            if (self.game_manager and hasattr(self.game_manager, "get_input_mode"))
            else "autonomous"
        )
        if input_mode == "spotter_only" and action_type not in ("speak", "vr_hud_preset"):
            return {
                "status": "blocked_by_spotter_only",
                "rule": rule_name,
                "message": f"Trigger '{rule_name}' blocked in Spotter-Only (Anti-Cheat Safe) mode.",
            }

        delay_ms = max(0, int(rule.get("delay_ms") or 0))
        if delay_ms > 0 and not is_test:
            time.sleep(min(delay_ms, 15000) / 1000.0)

        logger.info("[TRIGGERS] Executing '%s' (type=%s, test=%s)", rule_name, action_type, is_test)

        # 1. Speak / Voice Callout (supports {field} template placeholders from telemetry state & raw event)
        if action_type == "speak":
            raw_text = str(rule.get("speak_text") or rule.get("action_value") or "").strip()
            if not raw_text:
                return {"status": "error", "message": "No callout text configured."}

            class _SafeFmt(dict):
                def __missing__(self, key):
                    return ""

            fmt_ctx = _SafeFmt()
            if isinstance(state_snapshot, dict):
                fmt_ctx.update(state_snapshot)
            if isinstance(raw_event, dict):
                fmt_ctx.update(raw_event)
            try:
                text = raw_text.format_map(fmt_ctx).strip()
            except Exception:
                text = raw_text
            prompt_txt = f"[AUTO-TRIGGER CALLOUT] Deliver this concise in-character update to the player right now: {text}"
            ev_low = str(
                (raw_event.get("event") if isinstance(raw_event, dict) else "")
                or rule.get("event")
                or rule.get("event_name")
                or ""
            ).strip().lower()

            active_neutron_route: Optional[Dict[str, Any]] = None
            dest_clause = ""
            rem_clause = ""
            if ev_low in ("jetconeboost", "startjump", "fuellevel"):
                active_neutron_route = _get_active_ed_neutron_route(self.game_manager)
                if active_neutron_route is None and ev_low in ("jetconeboost", "startjump"):
                    with self._lock:
                        self._ed_neutron_route_key = ""
                        self._ed_neutron_next_allowed_ts = None
                elif active_neutron_route is not None:
                    route_dest = str(active_neutron_route.get("destination_system") or "").strip()
                    rem_ly_raw = active_neutron_route.get("remaining_ly")
                    dest_clause = f" toward {route_dest}" if route_dest else ""
                    if rem_ly_raw is not None:
                        try:
                            rem_f = float(rem_ly_raw)
                            if rem_f > 0:
                                rem_clause = f" ({round(rem_f):,} LY remaining)"
                        except (TypeError, ValueError):
                            pass

            if ev_low == "jetconeboost":
                if active_neutron_route is not None and not is_test:
                    if not self._should_fire_ed_neutron_highway_callout(active_neutron_route):
                        logger.debug("[TRIGGERS] Throttled routine Neutron Highway JetConeBoost callout '%s'.", rule_name)
                        return {
                            "status": "throttled_highway_cadence",
                            "rule": rule_name,
                            "message": "Suppressed routine Neutron Highway callout.",
                        }
                bv = _resolve_ed_neutron_boost_multiplier(
                    raw_event, state_snapshot, self.game_manager, active_neutron_route=active_neutron_route
                )
                _, style_dir = self._pick_ed_neutron_style("jetconeboost", _ED_NEUTRON_BOOST_STYLES)
                if active_neutron_route is not None:
                    prompt_txt = (
                        f"[AUTO-TRIGGER CALLOUT] Neutron Superhighway supercharge complete{dest_clause}{rem_clause}. "
                        f"Base event: {text}. "
                        f"Deliver an in-character callout following this style — {style_dir} "
                        f"Vary your phrasing naturally and do NOT repeat stock phrases verbatim."
                    )
                else:
                    prompt_txt = (
                        f"[AUTO-TRIGGER CALLOUT] FSD jet-cone supercharge complete. "
                        f"Base event: {text}. "
                        f"Deliver an in-character callout following this style — {style_dir}"
                    )
                if bv > 1.0:
                    pct_inc = int(round((bv - 1.0) * 100))
                    forbid_4x = " Do NOT say 4x, 4-fold, or 300%." if bv >= 5.5 else ""
                    prompt_txt += (
                        f" [Fact guardrail (only if mentioning boost strength — do NOT force it into every line): "
                        f"FSD boost multiplier is {bv:g}x ({bv:g}-fold / +{pct_inc}% jump range).{forbid_4x}]"
                    )
            elif ev_low == "startjump" and isinstance(raw_event, dict):
                sc_raw = str(raw_event.get("StarClass") or "").strip().upper()
                dest_sys = str(
                    raw_event.get("StarSystem")
                    or (state_snapshot.get("next_star_system") if isinstance(state_snapshot, dict) else "")
                    or ""
                ).strip()
                if dest_sys and sc_raw:
                    with self._lock:
                        self._ed_system_star_classes[dest_sys.lower()] = sc_raw
                        if len(self._ed_system_star_classes) > 32:
                            oldest = next(iter(self._ed_system_star_classes))
                            self._ed_system_star_classes.pop(oldest, None)

                is_planned_refuel_hop = False
                if active_neutron_route is not None and dest_sys:
                    dest_low = dest_sys.lower()
                    n_hops = active_neutron_route.get("hops") or []
                    is_planned_refuel_hop = any(
                        isinstance(h, dict)
                        and str(h.get("system") or "").strip().lower() == dest_low
                        and bool(h.get("must_refuel"))
                        for h in n_hops
                    )

                fuel_pct_val: Optional[float] = None
                if isinstance(state_snapshot, dict) and state_snapshot.get("fuel_pct") is not None:
                    try:
                        fuel_pct_val = float(state_snapshot["fuel_pct"])
                    except (TypeError, ValueError):
                        fuel_pct_val = None

                if sc_raw == "N":
                    bv = _resolve_ed_neutron_boost_multiplier(
                        raw_event, state_snapshot, self.game_manager, active_neutron_route=active_neutron_route
                    )
                    pct_inc = int(round((bv - 1.0) * 100))
                    forbid_4x = " Do NOT say 4x, 4-fold, or 300%." if bv >= 5.5 else ""
                    neutron_fact = (
                        f" [Fact guardrail (only if mentioning boost strength — do NOT force it into every line): "
                        f"StarClass 'N' in Elite Dangerous is a Neutron Star (NOT a carbon star). "
                        f"This ship's FSD gets a {bv:g}x ({bv:g}-fold / +{pct_inc}%) neutron boost multiplier."
                        f"{forbid_4x}]"
                    )
                else:
                    neutron_fact = ""

                if active_neutron_route is not None and sc_raw == "N":
                    if fuel_pct_val is not None and fuel_pct_val < 25.0:
                        if not is_test:
                            with self._lock:
                                self._ed_last_fuel_notice_ts = float(self._clock())
                        prompt_txt = (
                            f"[AUTO-TRIGGER CALLOUT] You are riding an active Neutron Superhighway route"
                            f"{dest_clause}{rem_clause}. Frame Shift Drive is charging for neutron star "
                            f"{dest_sys or 'ahead'} to ride the jet cone, and fuel reserves are down to "
                            f"{int(round(fuel_pct_val))}%. Deliver a concise in-character nav update noting the "
                            f"neutron boost ahead while briefly flagging low fuel.{neutron_fact}"
                        )
                    else:
                        if not is_test:
                            if not self._should_fire_ed_neutron_highway_callout(active_neutron_route):
                                logger.debug("[TRIGGERS] Throttled routine Neutron Highway StartJump callout '%s'.", rule_name)
                                return {
                                    "status": "throttled_highway_cadence",
                                    "rule": rule_name,
                                    "message": "Suppressed routine Neutron Highway callout.",
                                }
                        _, style_dir = self._pick_ed_neutron_style("startjump", _ED_NEUTRON_STARTJUMP_STYLES)
                        prompt_txt = (
                            f"[AUTO-TRIGGER CALLOUT] Active Neutron Superhighway{dest_clause}{rem_clause}. "
                            f"Frame Shift Drive is charging for neutron star {dest_sys or 'ahead'}. "
                            f"Deliver an in-character nav update following this style — {style_dir} "
                            f"Do NOT warn that the star is non-scoopable or remind about fuel scooping — "
                            f"fuel stops are already handled on the route.{neutron_fact}"
                        )
                elif active_neutron_route is not None and is_planned_refuel_hop:
                    if not is_test:
                        with self._lock:
                            self._ed_last_fuel_notice_ts = float(self._clock())
                    prompt_txt = (
                        f"[AUTO-TRIGGER CALLOUT] Frame Shift Drive is charging for scheduled Neutron Superhighway "
                        f"refuel stop {dest_sys} (Class {sc_raw or 'KGBFOAM'} scoopable star). Deliver a brief "
                        f"in-character nav update letting the commander know this is our planned fuel-scoop pit stop "
                        f"to top off the tanks before resuming the neutron highway."
                    )
                elif sc_raw == "N":
                    prompt_txt += neutron_fact
            elif ev_low == "fuellevel":
                fuel_pct_val: Optional[float] = None
                raw_fp = (
                    (state_snapshot.get("fuel_pct") if isinstance(state_snapshot, dict) and state_snapshot.get("fuel_pct") is not None else None)
                )
                if raw_fp is None and isinstance(raw_event, dict):
                    raw_fp = raw_event.get("fuel_pct")
                if raw_fp is not None:
                    try:
                        fuel_pct_val = float(raw_fp)
                    except (TypeError, ValueError):
                        fuel_pct_val = None
                rule_id_low = str(rule.get("id") or "").strip().lower()
                is_critical = (fuel_pct_val is not None and fuel_pct_val < 10.0) or (
                    "critical" in rule_id_low or "_10" in rule_id_low
                )
                scooping_fuel = bool(state_snapshot.get("scooping_fuel")) if isinstance(state_snapshot, dict) else False
                if not scooping_fuel and self.game_manager is not None:
                    adapter_fl = getattr(self.game_manager, "active_telemetry_adapter", None)
                    if adapter_fl is not None and hasattr(adapter_fl, "get_state_flags"):
                        try:
                            scooping_fuel = bool((adapter_fl.get_state_flags() or {}).get("scooping_fuel"))
                        except Exception:
                            pass
                has_fuel_scoop = state_snapshot.get("has_fuel_scoop") if isinstance(state_snapshot, dict) else None
                if not is_test:
                    ad_flags_fl: Dict[str, Any] = {}
                    if self.game_manager is not None:
                        adapter_fl_v = getattr(self.game_manager, "active_telemetry_adapter", None)
                        if adapter_fl_v is not None and hasattr(adapter_fl_v, "get_state_flags"):
                            try:
                                ad_flags_fl = adapter_fl_v.get_state_flags() or {}
                            except Exception:
                                ad_flags_fl = {}
                    not_in_main_ship = any(
                        bool((state_snapshot.get(k) if isinstance(state_snapshot, dict) else None) is True)
                        or bool(ad_flags_fl.get(k) is True)
                        for k in ("in_srv", "in_fighter", "on_foot")
                    )
                    if not_in_main_ship:
                        logger.debug("[TRIGGERS] Suppressed '%s' while not in main ship (SRV/Nomad, Fighter, or On Foot).", rule_name)
                        return {
                            "status": "suppressed_not_in_main_ship",
                            "rule": rule_name,
                            "message": "Suppressed ship fuel warning while in SRV/Nomad, Fighter, or On Foot.",
                        }
                    if scooping_fuel:
                        logger.debug("[TRIGGERS] Suppressed '%s' while actively scooping fuel.", rule_name)
                        return {
                            "status": "suppressed_already_scooping",
                            "rule": rule_name,
                            "message": "Suppressed fuel warning while actively fuel scooping.",
                        }
                    if not is_critical:
                        if has_fuel_scoop is not False and self._is_current_system_scoopable(
                            state_snapshot, active_neutron_route=active_neutron_route
                        ):
                            logger.debug("[TRIGGERS] Suppressed routine '%s' in scoopable KGBFOAM system.", rule_name)
                            return {
                                "status": "suppressed_scoopable_system",
                                "rule": rule_name,
                                "message": "Suppressed routine low-fuel warning in scoopable KGBFOAM system.",
                            }
                        if isinstance(active_neutron_route, dict) and active_neutron_route.get("auto_refuel_active"):
                            logger.debug("[TRIGGERS] Suppressed routine '%s' while auto-refuel stop is active.", rule_name)
                            return {
                                "status": "suppressed_recent_refuel_callout",
                                "rule": rule_name,
                                "message": "Suppressed routine low-fuel warning while auto-refuel stop is active.",
                            }
                        now_mono = float(self._clock())
                        with self._lock:
                            last_notice = self._ed_last_fuel_notice_ts
                        if last_notice is not None and (now_mono - last_notice) < ED_RECENT_REFUEL_NOTICE_SUPPRESS_SEC:
                            logger.debug("[TRIGGERS] Suppressed routine '%s' after recent refuel callout.", rule_name)
                            return {
                                "status": "suppressed_recent_refuel_callout",
                                "rule": rule_name,
                                "message": "Suppressed routine low-fuel warning after recent refuel callout.",
                            }
                    with self._lock:
                        self._ed_last_fuel_notice_ts = float(self._clock())
            resolved_voice = None
            resolved_accent = None
            char_id = str(rule.get("character_id") or rule.get("character_role") or "").strip() or None
            topic_hint = f"{rule_name} {rule.get('event_name') or ''} {text}".strip()
            try:
                if self.game_manager and hasattr(self.game_manager, "resolve_roster_character"):
                    rc = self.game_manager.resolve_roster_character(
                        game_id,
                        char_id=char_id,
                        topic_hint=topic_hint,
                    )
                    if rc:
                        resolved_voice = rc.get("voice") or None
                        resolved_accent = rc.get("accent") or None
                        char_id = rc.get("id") or char_id
            except Exception:
                pass
            if self.engine is not None and getattr(self.engine, "tts_manager", None) is not None:
                try:
                    self.engine.tts_manager.preempt_ambient("game_alert")
                except Exception:
                    pass
            sent = _dispatch_engine_proactive_prompt(
                self.engine,
                prompt_txt,
                voice_name=resolved_voice,
                voice_accent=resolved_accent,
                topic_hint=topic_hint,
                character_id=char_id,
            )
            if not sent and self.engine is not None and getattr(self.engine, "is_running", False):
                # TTS is currently speaking (e.g. Chit-Chat): defer this When/Then callout (25s TTL)
                # so important triggers like KGBFOAM fire cleanly right after current speech finishes!
                def _deliver_after_tts(
                    eng_ref=self.engine,
                    p_txt=prompt_txt,
                    r_name=rule_name,
                    v_name=resolved_voice,
                    v_acc=resolved_accent,
                    t_hint=topic_hint,
                    c_id=char_id,
                ):
                    deadline = time.time() + 25.0
                    while time.time() < deadline:
                        if not getattr(eng_ref, "is_running", False):
                            return
                        busy = (
                            getattr(eng_ref, "is_speaking", False)
                            or getattr(eng_ref, "_is_speaking", False)
                            or getattr(eng_ref, "is_tool_executing", False)
                        )
                        if not busy:
                            time.sleep(0.8)
                            if (
                                getattr(eng_ref, "is_running", False)
                                and not getattr(eng_ref, "is_speaking", False)
                                and not getattr(eng_ref, "_is_speaking", False)
                            ):
                                _dispatch_engine_proactive_prompt(
                                    eng_ref,
                                    p_txt,
                                    voice_name=v_name,
                                    voice_accent=v_acc,
                                    topic_hint=t_hint,
                                    character_id=c_id,
                                )
                                logger.info("[TRIGGERS] Delivered deferred When/Then callout '%s' after TTS finished.", r_name)
                                return
                        time.sleep(0.4)
                threading.Thread(target=_deliver_after_tts, daemon=True, name="DeferredTriggerCallout").start()
            return {"status": "executed" if sent else "queued_after_tts", "rule": rule_name, "message": f"Callout: {text}"}

        # 2. Keybind (with optional hold_ms)
        if action_type == "keybind":
            phrase = str(rule.get("phrase") or rule.get("action_value") or "").strip()
            hold_ms = int(rule.get("hold_ms") or 0)
            if not phrase:
                return {"status": "error", "message": "No keybind phrase configured."}
            from core.game_macro_runner import MacroRunner
            prof = self.game_manager.get_profile(game_id) or {}
            runner = MacroRunner()
            step_cfg: Dict[str, Any] = {"action": "trigger_bind", "phrase": phrase}
            if hold_ms > 0:
                step_cfg["hold_ms"] = hold_ms
            err = runner._execute_single_step(step_cfg, prof)
            return err or {"status": "executed", "rule": rule_name, "message": f"Triggered '{phrase}'."}

        # 3. Saved Macro
        if action_type == "macro":
            macro_name = str(rule.get("macro_name") or rule.get("action_value") or "").strip()
            if not macro_name:
                return {"status": "error", "message": "No macro name configured."}
            from core.game_macro_runner import MacroRunner
            prof = self.game_manager.get_profile(game_id) or {}
            runner = MacroRunner()
            if hasattr(runner, "execute_macro"):
                res = runner.execute_macro(macro_name, prof)
                if res:
                    return res
            err = runner._execute_single_step({"action": "trigger_bind", "phrase": macro_name}, prof)
            return err or {"status": "executed", "rule": rule_name, "message": f"Triggered macro '{macro_name}'."}

        # 4b. Fast 1-Shot Vision Align + Deterministic Row Sweep (e.g. station top service icons)
        if action_type == "ui_align_sweep":
            slots = rule.get("slots") or []
            sweep_keys = rule.get("sweep_keys") or []
            if not slots or not sweep_keys:
                return {"status": "error", "message": "ui_align_sweep requires 'slots' and 'sweep_keys'."}
            client = None
            if self.engine is not None:
                client = getattr(self.engine, "genai_client", None) or getattr(self.engine, "client", None)
            if client is None:
                client = getattr(self.game_manager, "vision_client", None)
            if client is None:
                return {"status": "error", "message": "Vision client unavailable for ui_align_sweep."}
            from core.game_nav import UniversalGameNavigator
            prof = self.game_manager.get_profile(game_id) or {}
            nav = UniversalGameNavigator(
                client=client,
                model_endpoint="gemini-3.8-flash",
                target_process=prof.get("process_name") or "",
                map_controls=self.game_manager.get_map_controls(game_id) if hasattr(self.game_manager, "get_map_controls") else {},
                game_name=prof.get("display_name") or game_id,
                keybinds=prof.get("keybinds") or {},
                telemetry_adapter=getattr(self.game_manager, "active_telemetry_adapter", None),
            )
            res = nav.align_and_sweep_row(
                slots=list(slots),
                target_slot=int(rule.get("target_slot") or 0),
                pre_keys=list(rule.get("pre_keys") or []),
                sweep_keys=list(sweep_keys),
                align_left_key=str(rule.get("align_left_key") or "left"),
                align_right_key=str(rule.get("align_right_key") or "right"),
                row_description=str(rule.get("row_description") or "top service icon row"),
                abort_on_user_input=not is_test,
                pre_wait_ms=int(rule.get("pre_wait_ms") or 220),
                arrow_interval_ms=int(rule.get("arrow_interval_ms") or 200),
                space_dwell_ms=int(rule.get("space_dwell_ms") or 380),
                space_hold_ms=int(rule.get("space_hold_ms") or 250),
                skip_vision=bool(rule.get("skip_vision", False)),
                roi_bbox=tuple(rule["roi_bbox"]) if isinstance(rule.get("roi_bbox"), (list, tuple)) and len(rule["roi_bbox"]) == 4 else None,
            )
            logger.info(
                "[TRIGGERS] ui_align_sweep '%s' finished: status=%s msg=%s",
                rule_name,
                res.get("status") if isinstance(res, dict) else None,
                str(res.get("message") or "")[:140] if isinstance(res, dict) else "",
            )
            return res

        # 4. Raw Key / Click Sequence
        if action_type == "key_sequence":
            steps = rule.get("steps")
            if not isinstance(steps, list) or not steps:
                return {"status": "error", "message": "No key sequence steps configured."}
            from core.game_macro_runner import MacroRunner
            prof = self.game_manager.get_profile(game_id) or {}
            client = None
            if self.engine is not None:
                client = getattr(self.engine, "genai_client", None) or getattr(self.engine, "client", None)
            runner = MacroRunner()
            for st in steps:
                if isinstance(st, dict):
                    err = runner._execute_single_step(st, prof, vision_client=client)
                    if err:
                        return err
            return {"status": "executed", "rule": rule_name, "message": f"Executed {len(steps)} step(s) for '{rule_name}'."}

        # 5. Closed-loop Vision UI Task (e.g., Refuel ship, Repair ship, Restock ship)
        if action_type == "ui_task":
            goal = str(rule.get("goal") or rule.get("action_value") or "").strip()
            if not goal:
                return {"status": "error", "message": "No UI task goal configured."}
            client = None
            if self.engine is not None:
                client = getattr(self.engine, "genai_client", None) or getattr(self.engine, "client", None)
            if client is None:
                client = getattr(self.game_manager, "vision_client", None)
            if client is None:
                return {"status": "error", "message": "Vision client unavailable for UI task trigger."}
            from core.game_nav import UniversalGameNavigator
            prof = self.game_manager.get_profile(game_id) or {}
            target_proc = prof.get("process_name") or ""
            nav = UniversalGameNavigator(
                client=client,
                model_endpoint="gemini-3.8-flash",
                target_process=target_proc,
                map_controls=self.game_manager.get_map_controls(game_id) if hasattr(self.game_manager, "get_map_controls") else {},
                game_name=prof.get("display_name") or game_id,
                keybinds=prof.get("keybinds") or {},
                telemetry_adapter=getattr(self.game_manager, "active_telemetry_adapter", None),
            )
            goal_key = goal.lower().strip()
            # Never blind-replay or cache a recipe for station main menu dock services (cursor position
            # varies between starports, carriers, and construction sites — always verify visually!).
            skip_replay = (
                bool(rule.get("skip_recipe_cache"))
                or ("refuel" in goal_key and "station" in goal_key)
                or str(rule.get("id") or "") == "auto_dock_services"
            )
            learned = None if skip_replay else ((prof.get("learned_ui_recipes") or {}).get(goal_key) if isinstance(prof.get("learned_ui_recipes"), dict) else None)
            # Background triggers use strict yield-to-player safety: max 3 steps, abort immediately
            # if the player moves the mouse, and NEVER fire Escape/Back cleanup_keys that close open menus.
            res = nav.complete_ui_task(
                goal=goal,
                max_steps=4 if is_test else 3,
                preferred_input="auto",
                learned_recipe=learned,
                abort_on_user_input=not is_test,
                allow_cleanup_keys=is_test,
            )
            logger.info(
                "[TRIGGERS] ui_task '%s' finished: status=%s steps=%s msg=%s",
                rule_name,
                res.get("status") if isinstance(res, dict) else None,
                res.get("steps_executed") if isinstance(res, dict) else None,
                str(res.get("message") or "")[:140] if isinstance(res, dict) else "",
            )
            if (
                not skip_replay
                and isinstance(res, dict)
                and res.get("status") == "verified_done"
                and isinstance(res.get("learned_recipe"), dict)
                and res["learned_recipe"].get("actions")
            ):
                try:
                    prof.setdefault("learned_ui_recipes", {})[goal_key] = res["learned_recipe"]
                    self.game_manager._save_profiles(self.game_manager.data, target_game_id=game_id)
                except Exception:
                    pass
            return res

        # 6. Pre-Departure Best Trade Check (runs declarative intel_endpoints['trade'] & announces top profit haul)
        if action_type == "trade_check":
            prof = self.game_manager.get_profile(game_id) or {}
            st = dict(state_snapshot or {})
            adapter = getattr(self.game_manager, "active_telemetry_adapter", None) if self.game_manager else None
            tdir = getattr(adapter, "telemetry_dir", None) if adapter is not None else None
            if tdir and not st.get("_local_market_path"):
                mpath = os.path.join(str(tdir), "Market.json")
                if os.path.isfile(mpath):
                    st["_local_market_path"] = mpath

            if not is_test:
                # 6a. Suppress while an active Cargo Vector or Shadow Run route is still in progress
                plotter = getattr(self.game_manager, "ed_plotter", None) if self.game_manager else None
                if plotter is not None and hasattr(plotter, "get_snapshot"):
                    try:
                        snap = plotter.get_snapshot() or {}
                    except Exception:
                        snap = {}
                    active_rt = str(snap.get("active_route_type") or "").strip().lower()
                    if active_rt in ("cargo", "shadow"):
                        rt_data = (snap.get("routes") or {}).get(active_rt)
                        rt_hops = rt_data.get("hops") if isinstance(rt_data, dict) else None
                        if isinstance(rt_hops, list) and any(
                            isinstance(h, dict) and str(h.get("status") or "").strip().lower() not in ("completed", "passed")
                            for h in rt_hops
                        ):
                            logger.info("[TRIGGERS] trade_check '%s': suppressed while active %s route is in progress", rule_name, active_rt)
                            return {"status": "skipped", "rule": rule_name, "message": f"Suppressed while {active_rt} route is active."}

                # 6b. Merge live cargo metrics from adapter if missing, then suppress when cargo hold is full
                if adapter is not None and hasattr(adapter, "get_state"):
                    try:
                        ad_st = adapter.get_state() or {}
                        for ck in ("cargo_capacity", "cargo_count", "cargo_used", "cargo_free"):
                            if st.get(ck) is None and ad_st.get(ck) is not None:
                                st[ck] = ad_st.get(ck)
                    except Exception:
                        pass
                if st.get("cargo_free") is not None:
                    try:
                        if int(st["cargo_free"]) <= 0:
                            logger.info("[TRIGGERS] trade_check '%s': skipped (cargo_free=%s)", rule_name, st["cargo_free"])
                            return {"status": "skipped", "rule": rule_name, "message": "Cargo hold is full (0t free)."}
                    except (TypeError, ValueError):
                        pass
                if st.get("cargo_capacity") is not None:
                    try:
                        cap_int = int(st["cargo_capacity"])
                        used_raw = st.get("cargo_count") if st.get("cargo_count") is not None else (st.get("cargo_used") or 0)
                        used_int = int(used_raw or 0)
                        if cap_int <= 0 or used_int >= cap_int:
                            logger.info("[TRIGGERS] trade_check '%s': skipped (cargo hold full: %st / %st)", rule_name, used_int, cap_int)
                            return {"status": "skipped", "rule": rule_name, "message": f"Cargo hold is full ({used_int}t / {cap_int}t)."}
                    except (TypeError, ValueError):
                        pass

            raw_ev = dict(raw_event or {})
            dest_sys = str(raw_ev.get("destination_system") or st.get("route_destination") or "").strip()
            dest_stn = str(raw_ev.get("destination_station") or rule.get("destination_station") or "").strip()
            origin_stn = str(st.get("station") or "").strip()
            if not origin_stn or (not dest_sys and not dest_stn):
                return {"status": "skipped", "rule": rule_name, "message": "Need docked origin station and plotted destination."}
            try:
                from core.game_modules import get_module_for_game
                from core.game_intel import query_declarative_intel
                mod = get_module_for_game(game_id, profile=prof) or {}
                trade_ep = (mod.get("intel_endpoints") or {}).get("trade") or (prof.get("intel_endpoints") or {}).get("trade")
                if not isinstance(trade_ep, dict) or not trade_ep.get("url"):
                    return {"status": "error", "message": "No declarative trade endpoint configured for this game."}
                res = query_declarative_intel(
                    endpoint_spec=trade_ep,
                    query=dest_stn,
                    location=dest_sys,
                    telemetry_state=st,
                )
                rows = res.get("results") or []
                if res.get("status") != "success" or not rows:
                    logger.info("[TRIGGERS] trade_check '%s': no profitable trade (%s -> %s)", rule_name, origin_stn, dest_stn or dest_sys)
                    return {"status": "no_trade", "rule": rule_name, "message": "No profitable trade found for this route."}
                # Prefer highest-profit item with solid demand (>=100), else top overall
                best = next((r for r in rows if r.get("high_demand")), rows[0])
                min_profit = int(rule.get("min_profit_per_unit") or 500)
                if int(best.get("profit_per_unit") or 0) < min_profit:
                    logger.info("[TRIGGERS] trade_check '%s': best profit %s < min %s", rule_name, best.get("profit_per_unit"), min_profit)
                    return {"status": "skipped", "rule": rule_name, "message": "Best profit below threshold."}
                logger.info("[TRIGGERS] trade_check '%s': suggesting %s (+%s CR/t)", rule_name, best.get("commodity"), best.get("profit_per_unit"))
                dest_lbl = best.get("destination_station") or str(res.get("canonical_query") or dest_stn or dest_sys).split("->")[-1].strip()
                trip_part = (
                    f" — about {best['est_trip_profit']:,} credits for your {best['haul_qty']:,} free tons"
                    if best.get("est_trip_profit")
                    else ""
                )
                callout = (
                    f"Before we undock — if you have cargo space, load up on {best['commodity']} here at {origin_stn} "
                    f"(buy {best['buy_price']:,} CR) to sell at {dest_lbl} for +{best['profit_per_unit']:,} CR per ton{trip_part}!"
                )
                sent = _dispatch_engine_proactive_prompt(
                    self.engine,
                    f"[AUTO-TRIGGER CALLOUT] Deliver this concise, enthusiastic in-character trade tip to the player right now: {callout}",
                )
                return {"status": "executed" if sent else "queued", "rule": rule_name, "message": callout, "best_trade": best}
            except Exception as e:
                return {"status": "error", "rule": rule_name, "message": f"Trade check failed: {e}"}

        # 7. Telemetry-driven VR HUD Preset Switch (with 3s debounce + per-game opt-in)
        if action_type == "vr_hud_preset":
            preset_name = str(rule.get("preset_name") or rule.get("action_value") or "").strip()
            if not preset_name:
                return {"status": "error", "rule": rule_name, "message": "No VR HUD preset_name configured."}
            auto_enabled = True
            if not is_test and self.game_manager and hasattr(self.game_manager, "get_vr_preset_auto_switch"):
                auto_enabled = bool(self.game_manager.get_vr_preset_auto_switch(game_id))
            if not auto_enabled:
                return {
                    "status": "skipped_auto_switch_disabled",
                    "rule": rule_name,
                    "message": f"VR HUD preset auto-switch disabled for '{game_id}'.",
                }
            now_t = float(self._clock())
            target_low = preset_name.lower()
            with self._lock:
                prev = self._vr_preset_last.get(game_id)
                if prev is not None:
                    prev_name, prev_ts = prev
                    if prev_name == target_low:
                        return {
                            "status": "unchanged",
                            "rule": rule_name,
                            "preset_name": preset_name,
                        }
                    if not is_test and (now_t - prev_ts) < self._vr_preset_debounce_sec:
                        return {
                            "status": "debounced",
                            "rule": rule_name,
                            "preset_name": preset_name,
                            "message": f"VR HUD preset switch to '{preset_name}' debounced.",
                        }
                self._vr_preset_last[game_id] = (target_low, now_t)

            cb = self.vr_preset_callback
            if callable(cb):
                res = cb(game_id, preset_name) or {}
                return {
                    "status": "executed" if res.get("success", True) else "error",
                    "rule": rule_name,
                    "preset_name": preset_name,
                    "result": res,
                }
            handler = getattr(self.engine, "vr_hud_handler", None) if self.engine is not None else None
            if callable(handler):
                res = handler({"action": "preset", "preset_name": preset_name, "game_id": game_id}) or {}
                return {
                    "status": "executed" if res.get("success", True) else "error",
                    "rule": rule_name,
                    "preset_name": preset_name,
                    "result": res,
                }
            return {"status": "error", "rule": rule_name, "message": "VR HUD preset callback unavailable."}

        return {"status": "error", "message": f"Unsupported trigger action_type: '{action_type}'."}


def roll_banter_speaker_count(enabled_crew_count: int) -> int:
    """
    Rolls the target number of crew speakers for a Crew Banter turn:
    - ~3% chance of 3+ speakers (when >= 3 enabled crew exist)
    - ~32% chance of 2 speakers (when >= 2 enabled crew exist)
    - ~65% chance of 1 solo speaker
    """
    if enabled_crew_count <= 1:
        return 1
    r = random.random()
    if r < 0.03 and enabled_crew_count >= 3:
        if enabled_crew_count >= 4 and random.random() < 0.25:
            return 4
        return 3
    if r < 0.35:
        return 2
    return 1


class CompanionChitChatManager:
    """
    100% game-agnostic proactive companion banter engine.
    Reacts organically to telemetry events & quiet cruising, with optional Screen Peek
    and optional Casual Profanity.
    """

    FREQUENCY_PROFILES: Dict[str, Dict[str, Any]] = {
        "off": {
            "cooldown_range": (999999.0, 999999.0),
            "event_prob": 0.0,
            "idle_range": (999999.0, 999999.0),
        },
        "rare": {
            "cooldown_range": (300.0, 600.0),
            "event_prob": 0.22,
            "idle_range": (300.0, 600.0),
        },
        "occasional": {
            "cooldown_range": (180.0, 420.0),
            "event_prob": 0.42,
            "idle_range": (180.0, 420.0),
        },
        "chatty": {
            "cooldown_range": (60.0, 240.0),
            "event_prob": 0.65,
            "idle_range": (60.0, 240.0),
        },
    }

    _JOKE_THEMES: List[str] = [
        "equipment, engineering, or gear quirks",
        "navigation, travel mishaps, or getting lost",
        "cargo hauling, loot hoarding, or merchant haggling",
        "station/town life, locals, or dock/tavern banter",
        "companion/co-pilot dry wit and wordplay",
        "hazards, close calls, or rookie mistakes",
    ]
    _FACT_THEMES: List[str] = [
        "real-world science, physics, or natural phenomena related to what's around us",
        "in-universe lore, history, or faction trivia",
        "technology, vessel/weapon design, or survival craft trivia",
        "strange anomalies, landmarks, or historical exploration parallels",
    ]
    _FREE_ROAM_DOMAINS: Tuple[str, ...] = (
        "an obscure, astonishing NASA, ESA, or JAXA mission save, test flight, or deep-space probe anomaly",
        "a famous or unsung astronomer, astrophysicist, mathematician, or orbital-mechanics pioneer",
        "a vivid Old Earth maritime, aviation, polar, or cartography history parallel to deep-space travel",
        "living galactic player community culture — rescue squads, colonization highway builders, deep-space expeditions, or racing clubs",
        "an unexpected corner of in-universe lore, superpower politics, rare commodities, or unresolved frontier mysteries",
        "an exotic astrophysical phenomenon (pulsars, rogue worlds, Lagrange points, magnetars, gravitational lensing, tidal locking)",
        "real-world engineering ingenuity, shipyard craft, or classic spacer traditions and superstitions",
        "a surprising historical invention, communications breakthrough, or scientific accident that reshaped exploration",
    )

    def __init__(
        self,
        game_manager: Any,
        engine: Any = None,
        scan_log_dir: Optional[str] = None,
        web_discovery_fetcher: Optional[Callable[[str, Dict[str, Any]], Optional[List[Dict[str, str]]]]] = None,
    ):
        self.game_manager = game_manager
        self.engine = engine
        self._scan_log_dir = scan_log_dir or tempfile.gettempdir()
        self._session_scan_token: str = uuid.uuid4().hex[:12]
        self._slf_destroyed_map: Dict[str, bool] = {}
        self._last_slf_notice_ts: Dict[str, float] = {}
        self._last_mission_accept_quip_ts: Dict[str, float] = {}
        self._last_mission_redirect_quip_ts: Dict[str, float] = {}
        self._last_passenger_comms_quip_ts: Dict[str, float] = {}
        self._last_interdicted_ts: Dict[str, float] = {}
        self._last_hazard_ts: Dict[str, float] = {}
        self._last_chitchat_ts: float = 0.0
        self._last_idle_topic_ts: float = time.time()
        self._last_route_dock_callout: Dict[str, Tuple[str, float]] = {}
        self._last_chat_relay_ts: float = 0.0
        self._last_event_ts: float = time.time()
        self._last_profanity_ts: float = 0.0
        self._session_chitchat_count: int = 0
        self._pending_history_tag: Optional[Tuple[str, str, float]] = None
        self._next_cooldown_sec: float = 0.0
        self._next_idle_sec: float = 0.0
        self._active_freq_rolled: str = ""
        self._recent_topics: List[str] = []
        self._recent_angles: List[str] = []
        self._recent_spoken_lines: List[str] = []
        self._last_mentioned_copilot_log_id: str = ""
        self._last_scenic_ts: float = 0.0
        self._news_cache: Dict[str, Tuple[float, List[Dict[str, str]]]] = {}
        self._web_discovery_fetcher = web_discovery_fetcher
        self._web_discovery_cache: Dict[str, Tuple[float, List[Dict[str, str]]]] = {}
        self._web_discovery_inflight: set = set()
        self._web_discovery_fail_ts: Dict[str, float] = {}
        self._visited_locations: set = set()
        self._joke_theme_idx: int = random.randint(0, len(self._JOKE_THEMES) - 1)
        self._fact_theme_idx: int = random.randint(0, len(self._FACT_THEMES) - 1)
        self._banter_idx: int = random.randint(0, 7)
        self._bucket_idx: int = random.randint(0, 2)
        self._relevant_idx: int = random.randint(0, 3)
        self._fact_kind_idx: int = random.randint(0, 4)
        self._free_roam_idx: int = random.randint(0, 7)
        self._pop_freeroam_toggle: int = 0
        self._pop_culture_turn_idx: int = 0
        self._deck_queues: Dict[Tuple[str, str], List[str]] = {}
        self._lock = threading.Lock()
        self._running = True
        self._idle_thread = threading.Thread(target=self._idle_loop, daemon=True, name="CompanionChitChatLoop")
        self._idle_thread.start()

    def stop(self) -> None:
        self._running = False

    def _roll_timers_locked(self, freq: str) -> None:
        cfg = self.FREQUENCY_PROFILES.get(freq, self.FREQUENCY_PROFILES["off"])
        c_lo, c_hi = cfg["cooldown_range"]
        i_lo, i_hi = cfg["idle_range"]
        self._next_cooldown_sec = random.uniform(c_lo, c_hi)
        self._next_idle_sec = random.uniform(i_lo, i_hi)
        self._active_freq_rolled = freq

    def _get_settings(self, game_id: str) -> Dict[str, Any]:
        prof = self.game_manager.get_profile(game_id) if (self.game_manager and game_id) else None
        if not isinstance(prof, dict):
            return {
                "frequency": "off",
                "allow_profanity": False,
                "emotive_voice": False,
                "topic_jokes": False,
                "topic_facts": True,
                "topic_relevant": True,
                "topic_pop_culture": False,
                "topic_web_discovery": True,
                "chat_local": False,
                "chat_system": False,
                "chat_npc": False,
                "ship_scan": False,
                "chat_squadron": True,
                "chat_player": True,
                "chat_translate": True,
            }
        freq = str(prof.get("chitchat_frequency") or "off").strip().lower()
        freq = {"moderate": "occasional", "lively": "chatty", "frequent": "chatty"}.get(freq, freq)
        if freq not in self.FREQUENCY_PROFILES:
            freq = "off"
        return {
            "frequency": freq,
            "allow_profanity": bool(prof.get("chitchat_allow_profanity", False)),
            "emotive_voice": bool(prof.get("chitchat_emotive_voice", False)),
            "topic_jokes": bool(prof.get("chitchat_topic_jokes", False)),
            "topic_facts": bool(prof.get("chitchat_topic_facts", True)),
            "topic_relevant": bool(prof.get("chitchat_topic_relevant", True)),
            "topic_pop_culture": bool(prof.get("chitchat_topic_pop_culture", False)),
            "topic_web_discovery": bool(prof.get("chitchat_topic_web_discovery", True)),
            "chat_local": bool(prof.get("chitchat_chat_local", False)),
            "chat_system": bool(prof.get("chitchat_chat_system", False)),
            "chat_npc": bool(prof.get("chitchat_chat_npc", False)),
            "ship_scan": bool(prof.get("chitchat_ship_scan", False)),
            "chat_squadron": bool(prof.get("chitchat_chat_squadron", True)),
            "chat_player": bool(prof.get("chitchat_chat_player", True)),
            "chat_translate": bool(prof.get("chitchat_chat_translate", True)),
        }

    def record_spoken_chitchat(self, game_id: str, spoken_text: str) -> None:
        """
        Captures a concise summary of EVERY spoken Chit-Chat turn into a 120-item session buffer
        and the 1,000-item cross-session `chitchat_history` so Soleneth stays fresh over long sessions.
        """
        clean = re.sub(r"\s+", " ", str(spoken_text or "").strip())
        if not clean or len(clean) < 12:
            return
        angle_label = "banter"
        with self._lock:
            pending = self._pending_history_tag
            if pending:
                p_gid, p_angle, p_ts = pending
                if p_gid == game_id and (time.time() - p_ts) <= 60.0:
                    angle_label = p_angle
                self._pending_history_tag = None
            summary = f"{angle_label}: {clean[:150]}"
            self._recent_spoken_lines.append(summary)
            if len(self._recent_spoken_lines) > 120:
                self._recent_spoken_lines = self._recent_spoken_lines[-120:]
        if hasattr(self.game_manager, "record_chitchat_history"):
            self.game_manager.record_chitchat_history(game_id, f"{angle_label}: {clean[:150]}")

    @staticmethod
    def _classify_chat_channel(raw_channel: str) -> str:
        """Maps any game's chat channel name into one of 5 universal buckets."""
        ch = str(raw_channel or "").strip().lower()
        if ch in ("npc", "station", "ai", "world", "bot"):
            return "npc"
        if ch in ("squadron", "guild", "clan", "fleet", "corp", "alliance"):
            return "squadron"
        if ch in ("starsystem", "system", "zone", "region", "global", "general", "trade"):
            return "system"
        if ch in ("local", "area", "say", "proximity", "instance"):
            return "local"
        if ch in ("player", "wing", "party", "friend", "direct", "whisper", "tell", "dm", "voicechat"):
            return "player"
        return "local"

    def _is_suppressed_by_companion(self, game_id: str) -> bool:
        if not self.game_manager or not hasattr(self.game_manager, "should_suppress_alerts"):
            return False
        try:
            return bool(self.game_manager.should_suppress_alerts(game_id))
        except Exception:
            return False

    def _can_chitchat_now(self, game_id: str, settings: Dict[str, Any]) -> bool:
        if settings["frequency"] == "off":
            return False
        if not self.engine or not getattr(self.engine, "is_running", False):
            return False
        if not getattr(self.game_manager, "game_mode_enabled", False):
            return False
        if not _is_game_process_actively_running(self.game_manager, game_id):
            return False
        if getattr(self.engine, "is_speaking", False) or getattr(self.engine, "_is_speaking", False):
            return False
        if getattr(self.engine, "is_user_speaking", False) or getattr(self.engine, "_user_speaking", False):
            return False
        if self._is_suppressed_by_companion(game_id):
            return False
        if self.game_manager and hasattr(self.game_manager, "get_ambient_chatter_cooldown_remaining"):
            try:
                rem = self.game_manager.get_ambient_chatter_cooldown_remaining(game_id)
                if isinstance(rem, (int, float)) and rem > 0.0:
                    return False
            except Exception:
                pass
        freq = settings["frequency"]
        with self._lock:
            if self._active_freq_rolled != freq or self._next_cooldown_sec <= 0:
                self._roll_timers_locked(freq)
            if self._last_chitchat_ts > 0 and (time.time() - self._last_chitchat_ts) < self._next_cooldown_sec:
                return False
        return True

    @staticmethod
    def _resolve_emotive_cue(
        event_type: str = "",
        state_snapshot: Optional[Dict[str, Any]] = None,
        peek_mood: str = "calm",
        urgent: bool = False,
        suppress_combat_mood: bool = False,
    ) -> str:
        """Maps live gameplay context/mood to a native-audio vocal delivery stage direction."""
        ev = str(event_type or "").lower()
        st = state_snapshot or {}
        mood = str(peek_mood or "calm").lower()

        if mood == "stealth":
            return " [VOCAL DELIVERY: Drop your voice into a hushed, low, tense whisper — quiet and cautious, like whispering 'Psst, be careful...' right next to them.]"
        if (
            mood == "combat"
            or urgent
            or ev in ("underattack", "interdicted", "shieldstate", "hulldamage", "heatwarning", "heatdamage", "fighterdestroyed", "died")
            or (not suppress_combat_mood and st.get("in_combat"))
            or st.get("overheating")
        ):
            return " [VOCAL DELIVERY: Speak at a brisk, slightly frantic, adrenaline-charged combat pace — sharp and urgent.]"
        if mood == "awe" or ev in ("jetconeboost", "codexentry", "fssallbodiesfound", "saascancomplete", "scanorganic"):
            return " [VOCAL DELIVERY: Sound genuinely awestruck, warm, and slightly breathless at the sight/discovery.]"
        if mood == "celebration" or ev in ("bounty", "missioncompleted", "missionredirected", "escapeinterdiction", "marketsell"):
            return " [VOCAL DELIVERY: Upbeat, confident, and celebratory energy.]"
        return " [VOCAL DELIVERY: Relaxed, warm, conversational co-pilot pace.]"

    def _should_allow_profanity_now(
        self,
        settings: Dict[str, Any],
        urgent: bool = False,
        peek_mood: str = "calm",
        event_type: str = "",
        banter_angle: str = "",
    ) -> bool:
        """
        Sparsely gates casual profanity so it sounds genuinely organic — never on startup/first line,
        never back-to-back (10-minute cooldown), never on routine jokes/facts/calm docking, and only
        occasionally on truly intense, startling, or awe-inspiring moments.
        """
        if not settings.get("allow_profanity"):
            return False
        if banter_angle in ("joke", "fact", "pop_culture"):
            return False
        now = time.time()
        with self._lock:
            # Never open the session with profanity, and enforce a 10-minute cooldown between expletives
            if self._session_chitchat_count <= 0:
                return False
            if self._last_profanity_ts > 0 and (now - self._last_profanity_ts) < 600.0:
                return False
        ev = str(event_type or "").lower()
        mood = str(peek_mood or "calm").lower()
        is_intense = urgent or mood == "combat" or ev in (
            "underattack", "interdicted", "shieldstate", "hulldamage", "heatwarning", "heatdamage", "fighterdestroyed", "died"
        )
        is_dramatic = mood in ("awe", "stealth") or ev in ("jetconeboost", "escapeinterdiction")
        prob = 0.30 if is_intense else (0.12 if is_dramatic else 0.0)
        if prob <= 0.0:
            return False
        if random.random() < prob:
            with self._lock:
                self._last_profanity_ts = now
            return True
        return False

    def _fetch_game_news_item(self, game_id: str) -> Optional[Dict[str, str]]:
        """
        100% game-agnostic live news fetcher driven by module `news_feed` config (`url`, `label`, `format`).
        Caches articles for 3 hours in memory and picks one unshared recent headline (deduped against
        both in-session history and persistent `chitchat_history`).
        """
        try:
            from core.game_modules import get_module_for_game
            prof = self.game_manager.get_profile(game_id) if (self.game_manager and game_id) else None
            mod = get_module_for_game(game_id, profile=prof) or {}
            nf = mod.get("news_feed") if isinstance(mod.get("news_feed"), dict) else None
            if not nf or not nf.get("url"):
                return None
            url = str(nf["url"]).strip()
            label = str(nf.get("label") or "Game News").strip()
            fmt = str(nf.get("format") or "auto").strip().lower()
            now = time.time()

            with self._lock:
                cached = self._news_cache.get(game_id)
            articles: List[Dict[str, str]] = []
            if cached and (now - cached[0]) < 10800.0:
                articles = list(cached[1])
            else:
                import urllib.request
                import json as _json
                req = urllib.request.Request(url, headers={"User-Agent": "Soleneth/1.0"})
                with urllib.request.urlopen(req, timeout=6) as resp:
                    raw_body = resp.read().decode("utf-8", errors="ignore")
                if fmt in ("drupal_jsonapi", "json", "auto") and raw_body.lstrip().startswith(("{", "[")):
                    parsed = _json.loads(raw_body)
                    items = parsed.get("data") if isinstance(parsed, dict) else (parsed if isinstance(parsed, list) else [])
                    for item in (items or [])[:20]:
                        if not isinstance(item, dict):
                            continue
                        attrs = item.get("attributes") if isinstance(item.get("attributes"), dict) else item
                        title = str(attrs.get("title") or attrs.get("headline") or "").strip()
                        body_raw = attrs.get("body")
                        if isinstance(body_raw, dict):
                            body_txt = str(body_raw.get("value") or body_raw.get("processed") or "")
                        else:
                            body_txt = str(body_raw or attrs.get("summary") or attrs.get("description") or "")
                        body_clean = re.sub(r"<[^>]+>", " ", body_txt)
                        body_clean = re.sub(r"\s+", " ", body_clean).strip()[:260]
                        dt = str(attrs.get("field_galnet_date") or attrs.get("date") or attrs.get("published_at") or "").strip()
                        if title:
                            articles.append({"title": title, "summary": body_clean, "date": dt, "label": label})
                elif fmt in ("rss", "xml", "auto") and "<item" in raw_body.lower():
                    import xml.etree.ElementTree as ET
                    root = ET.fromstring(raw_body)
                    for item in root.findall(".//item")[:20]:
                        title = (item.findtext("title") or "").strip()
                        desc = re.sub(r"<[^>]+>", " ", (item.findtext("description") or "")).strip()[:260]
                        dt = (item.findtext("pubDate") or "").strip()
                        if title:
                            articles.append({"title": title, "summary": desc, "date": dt, "label": label})
                with self._lock:
                    self._news_cache[game_id] = (now, list(articles))

            if not articles:
                return None

            hist_blob = " ".join(str(x).lower() for x in ((prof or {}).get("chitchat_history") or [])[-250:])
            with self._lock:
                sess_blob = " ".join(self._recent_spoken_lines[-120:]).lower()
            combined_seen = hist_blob + " " + sess_blob
            unseen = [a for a in articles if a["title"].lower()[:36] not in combined_seen]
            if not unseen:
                return None
            return unseen[0]
        except Exception as e:
            logger.debug("[CHITCHAT] Game news fetch skipped for '%s': %s", game_id, e)
            return None

    @staticmethod
    def _parse_web_discovery_json(raw: str) -> List[Dict[str, str]]:
        """Parses a plain or fenced JSON array of web discovery talking points."""
        txt = str(raw or "").strip()
        if not txt:
            return []
        if txt.startswith("```"):
            txt = re.sub(r"^```[a-zA-Z]*\s*|\s*```$", "", txt, flags=re.DOTALL).strip()
        parsed: Any = None
        try:
            parsed = json.loads(txt)
        except Exception:
            m_arr = re.search(r"\[.*\]", txt, flags=re.DOTALL)
            if not m_arr:
                return []
            try:
                parsed = json.loads(m_arr.group(0))
            except Exception:
                return []
        if not isinstance(parsed, list):
            return []
        out: List[Dict[str, str]] = []
        for row in parsed:
            if not isinstance(row, dict):
                continue
            headline = str(row.get("headline") or row.get("title") or "").strip()[:140]
            detail = str(row.get("detail") or row.get("summary") or "").strip()[:320]
            category = str(row.get("category") or "general").strip().lower()[:32]
            if not headline or not detail:
                continue
            out.append({"category": category, "headline": headline, "detail": detail})
            if len(out) >= 12:
                break
        return out

    def _pick_unseen_web_item(
        self,
        items: List[Dict[str, str]],
        combined_seen: str,
    ) -> Optional[Dict[str, str]]:
        if not items:
            return None
        avoid_words = self._extract_salient_words(combined_seen) if combined_seen else set()
        for it in items:
            hl_low = str(it.get("headline") or "").strip().lower()
            if not hl_low:
                continue
            if hl_low[:36] in combined_seen:
                continue
            if avoid_words and len(self._extract_salient_words(hl_low) & avoid_words) >= 3:
                continue
            return it
        return None

    def _fetch_web_discovery_item(self, game_id: str, settings: Dict[str, Any]) -> Optional[Dict[str, str]]:
        """
        Batched low-cost live web discovery pool (1 grounded search per ~45 min TTL).
        Pulls fresh community/news items, NASA/astronomy headlines, and 'On This Day' history
        facts, deduped against persistent `chitchat_history`.
        """
        if not settings.get("topic_web_discovery", True):
            return None
        now = time.time()
        prof = self.game_manager.get_profile(game_id) if (self.game_manager and game_id) else {}
        hist_list = (prof or {}).get("chitchat_history") or []
        hist_blob = " ".join(str(x).lower() for x in hist_list[-250:])
        with self._lock:
            sess_blob = " ".join(self._recent_spoken_lines[-120:]).lower()
            cached = self._web_discovery_cache.get(game_id)
            fail_ts = float(self._web_discovery_fail_ts.get(game_id, 0.0) or 0.0)
            in_flight = game_id in self._web_discovery_inflight
        combined_seen = (hist_blob + " " + sess_blob).strip()

        if cached and (now - cached[0]) < 2700.0:
            hit = self._pick_unseen_web_item(cached[1], combined_seen)
            if hit is not None:
                return hit

        if in_flight or (fail_ts > 0.0 and (now - fail_ts) < 600.0):
            return None

        with self._lock:
            if game_id in self._web_discovery_inflight:
                return None
            self._web_discovery_inflight.add(game_id)
        try:
            items: List[Dict[str, str]] = []
            if callable(self._web_discovery_fetcher):
                raw_res = self._web_discovery_fetcher(game_id, dict(prof or {}))
                if isinstance(raw_res, list):
                    items = [
                        {
                            "category": str(r.get("category") or "general").strip().lower()[:32],
                            "headline": str(r.get("headline") or r.get("title") or "").strip()[:140],
                            "detail": str(r.get("detail") or r.get("summary") or "").strip()[:320],
                        }
                        for r in raw_res
                        if isinstance(r, dict)
                        and str(r.get("headline") or r.get("title") or "").strip()
                        and str(r.get("detail") or r.get("summary") or "").strip()
                    ][:12]
            else:
                cli = (
                    getattr(self.engine, "client", None)
                    or getattr(self.engine, "genai_client", None)
                ) if self.engine else None
                if cli is None:
                    with self._lock:
                        self._web_discovery_fail_ts[game_id] = now
                    return None
                from google.genai import types
                from core.api_telemetry import api_feature_context

                today_str = datetime.now(timezone.utc).strftime("%B %d, %Y")
                month_day = datetime.now(timezone.utc).strftime("%B %d")
                game_title = str((prof or {}).get("display_name") or game_id or "this game").strip()
                universe_name = str((prof or {}).get("universe_name") or (prof or {}).get("world_name") or "").strip()
                scope_lbl = f"{game_title} ({universe_name})" if universe_name else game_title
                recent_avoid = "; ".join(str(x)[:80] for x in hist_list[-20:])
                avoid_line = f"Avoid topics already mentioned recently: {recent_avoid}." if recent_avoid else ""
                is_ed = "elite" in game_title.lower() or "elite" in str(game_id or "").lower()
                community_spec = (
                    "4 current Elite Dangerous community pulse items (active official or unofficial Community Goals, "
                    "Trailblazers community colonization bridges/pathways, active Powerplay 2.0 campaigns, "
                    "or recent Fuel Rats / Hull Seals / Canonn / Distant Worlds news)"
                    if is_ed
                    else f"4 fresh recent community news items, player discoveries, or milestones for {scope_lbl}"
                )
                search_prompt = (
                    f"Today's date is {today_str}. Search the web and compile 10 fresh, verified, genuinely interesting "
                    f"conversational talking points for a co-pilot in {scope_lbl}:\n"
                    f"- {community_spec}\n"
                    f"- 3 recent real-world NASA, ESA, JWST, or astronomy headlines\n"
                    f"- 3 'On This Day' ({month_day}) spaceflight, astronomy, or Old Earth exploration history highlights\n"
                    f"{avoid_line}\n"
                    "Return ONLY a valid JSON array of objects with exact keys: "
                    '[{"category": "community"|"space_news"|"on_this_day"|"history", '
                    '"headline": "short catchy title", "detail": "1-2 concise factual sentences"}].'
                )
                model_name = "gemini-2.5-flash"
                if hasattr(self.engine, "_get_tier1_fast_model"):
                    try:
                        model_name = self.engine._get_tier1_fast_model(prefer_fast=True) or model_name
                    except Exception:
                        pass
                cfg = types.GenerateContentConfig(
                    temperature=0.4,
                    max_output_tokens=1600,
                    tools=[types.Tool(google_search=types.GoogleSearch())],
                )
                with api_feature_context("game_ptt_copilot", "chitchat_web_discovery"):
                    resp = cli.models.generate_content(
                        model=model_name,
                        contents=search_prompt,
                        config=cfg,
                    )
                items = self._parse_web_discovery_json(getattr(resp, "text", "") or "")

            if not items:
                with self._lock:
                    self._web_discovery_fail_ts[game_id] = now
                return None
            with self._lock:
                self._web_discovery_cache[game_id] = (now, list(items))
                self._web_discovery_fail_ts.pop(game_id, None)
            return self._pick_unseen_web_item(items, combined_seen)
        except Exception as e:
            logger.debug("[CHITCHAT] Web discovery fetch skipped for '%s': %s", game_id, e)
            with self._lock:
                self._web_discovery_fail_ts[game_id] = now
            return None
        finally:
            with self._lock:
                self._web_discovery_inflight.discard(game_id)

    _SALIENT_STOPWORDS = frozenset({
        "about", "above", "after", "again", "against", "always", "around", "because",
        "before", "being", "below", "between", "could", "every", "first", "found",
        "front", "getting", "going", "great", "having", "inside", "just", "known",
        "large", "later", "light", "little", "local", "might", "never", "other",
        "pilot", "pilots", "planet", "power", "quiet", "really", "right", "running",
        "sector", "ship", "ships", "since", "small", "space", "still", "story",
        "system", "systems", "their", "there", "these", "thing", "things", "think",
        "those", "through", "trying", "under", "using", "where", "which", "while",
        "world", "worlds", "would", "years", "banter", "cargo", "station", "commander",
        "credit", "credits", "flight", "galaxy", "orbit", "orbital", "route", "trade",
        "history", "classic", "modern", "famous", "across", "among", "during",
    })

    @classmethod
    def _extract_salient_words(cls, text: str) -> set:
        return {
            w for w in re.findall(r"[a-z]{5,}", str(text or "").lower())
            if w not in cls._SALIENT_STOPWORDS
        }

    def _draw_from_deck_locked(
        self,
        game_id: str,
        deck_name: str,
        items: List[str],
        avoid_blob: str = "",
        deck_usage: Optional[Dict[str, Any]] = None,
    ) -> str:
        """
        Draws a non-repeating topic from a shuffled per-game deck, preferring unseen items
        with zero semantic keyword overlap first, then keyword-adjacent items, and finally
        oldest-used items based on persisted `chitchat_deck_usage` timestamps.
        """
        clean_items = [str(x).strip() for x in (items or []) if str(x).strip()]
        if not clean_items:
            return ""
        usage = deck_usage if isinstance(deck_usage, dict) else {}
        avoid_words = self._extract_salient_words(avoid_blob) if avoid_blob else set()
        key = (str(game_id or "default"), deck_name)
        queue = self._deck_queues.get(key)
        if not queue:
            unseen_clean: List[str] = []
            seen_entries: List[Tuple[int, float, float, str]] = []
            for it in clean_items:
                norm_k = it[:80].strip().lower()
                rec = usage.get(norm_k)
                used_ts = 0.0
                in_usage = isinstance(rec, dict)
                if in_usage:
                    try:
                        used_ts = float(rec.get("ts") or 0.0)
                    except (TypeError, ValueError):
                        used_ts = 0.0
                in_blob = bool(avoid_blob and it[:24].lower() in avoid_blob)
                overlap = 0
                if avoid_words:
                    cand_words = self._extract_salient_words(it)
                    overlap = len(cand_words & avoid_words)
                semantic_hit = overlap >= 2
                if not in_usage and not in_blob and not semantic_hit:
                    unseen_clean.append(it)
                else:
                    bucket_rank = 2 if in_usage else 1
                    seen_entries.append((bucket_rank, used_ts, overlap + random.random(), it))
            random.shuffle(unseen_clean)
            seen_entries.sort(key=lambda t: (t[0], t[1], t[2]))
            queue = unseen_clean + [t[3] for t in seen_entries]
        picked = queue.pop(0)
        self._deck_queues[key] = queue
        return picked

    def _pick_idle_banter_angle(
        self,
        settings: Dict[str, Any],
        game_id: str = "",
        allow_scenic: bool = True,
        context_mode: str = "",
    ) -> Tuple[str, str]:
        """
        Selects a balanced, non-repetitive banter angle across all enabled topic buckets
        (Jokes / Facts & Lore / Relevant Info / Pop Culture), drawing from module-curated
        lore, real-world trivia, pop culture, joke, and optional context-mode decks with
        persistent cross-session cooldown rotation.
        """
        now = time.time()
        mod: Dict[str, Any] = {}
        prof: Dict[str, Any] = {}
        all_deck_usage: Dict[str, Dict[str, Any]] = {}
        if game_id and self.game_manager:
            try:
                from core.game_modules import get_module_for_game
                prof = self.game_manager.get_profile(game_id) or {}
                mod = get_module_for_game(game_id, profile=prof) or {}
            except Exception:
                mod = {}
            if hasattr(self.game_manager, "get_chitchat_deck_usage"):
                try:
                    all_deck_usage = self.game_manager.get_chitchat_deck_usage(game_id) or {}
                except Exception:
                    all_deck_usage = {}

        ctx_mode_clean = str(context_mode or "").strip().lower()
        ctx_decks = mod.get("chitchat_context_decks") if isinstance(mod.get("chitchat_context_decks"), dict) else {}
        active_ctx_deck = ctx_decks.get(ctx_mode_clean) if ctx_mode_clean else None
        ctx_jokes: List[str] = []
        ctx_banter: List[str] = []
        if isinstance(active_ctx_deck, list):
            ctx_jokes = [str(x).strip() for x in active_ctx_deck if str(x).strip()]
            ctx_banter = list(ctx_jokes)
        elif isinstance(active_ctx_deck, dict):
            if isinstance(active_ctx_deck.get("jokes"), list):
                ctx_jokes = [str(x).strip() for x in active_ctx_deck["jokes"] if str(x).strip()]
            if isinstance(active_ctx_deck.get("banter"), list):
                ctx_banter = [str(x).strip() for x in active_ctx_deck["banter"] if str(x).strip()]

        buckets: List[str] = []
        if settings.get("topic_jokes", False):
            buckets.append("joke")
        if settings.get("topic_facts", True):
            buckets.append("fact")
        if settings.get("topic_relevant", True):
            buckets.append("relevant")
        pop_enabled = bool(settings.get("topic_pop_culture", False))
        if not buckets:
            buckets = ["pop_culture"] if pop_enabled else ["relevant"]

        rel_pool: List[str] = ["goal_checkin", "recent_discovery_callback"]
        if isinstance(mod.get("news_feed"), dict) and mod["news_feed"].get("url"):
            rel_pool.append("game_news")
        if settings.get("topic_web_discovery", True):
            rel_pool.append("web_discovery")
        with self._lock:
            scenic_ok = allow_scenic and (now - self._last_scenic_ts) >= 720.0
        if scenic_ok:
            rel_pool.append("scenic_observation")

        hist_blob = " ".join(str(x).lower() for x in (prof.get("chitchat_history") or [])[-250:])
        used_deck_name = ""
        used_deck_topic = ""

        with self._lock:
            avoid_blob = (hist_blob + " " + " ".join(self._recent_spoken_lines[-120:]).lower()).strip()
            if pop_enabled and buckets != ["pop_culture"]:
                self._pop_culture_turn_idx += 1
                if (self._pop_culture_turn_idx % 4) == 0 and (not self._recent_angles or self._recent_angles[-1] != "pop_culture"):
                    bucket = "pop_culture"
                else:
                    bucket = buckets[self._bucket_idx % len(buckets)]
                    self._bucket_idx += 1
            else:
                bucket = buckets[self._bucket_idx % len(buckets)]
                self._bucket_idx += 1

            if bucket == "relevant":
                recent_cats = list(self._recent_angles[-3:])
                fresh_rel = [a for a in rel_pool if a not in recent_cats]
                if not fresh_rel:
                    fresh_rel = [a for a in rel_pool if not recent_cats or a != recent_cats[-1]] or rel_pool
                angle = fresh_rel[self._relevant_idx % len(fresh_rel)]
                self._relevant_idx += 1
            else:
                angle = bucket

            self._banter_idx += 1
            self._recent_angles.append(angle)
            if len(self._recent_angles) > 25:
                self._recent_angles = self._recent_angles[-25:]
            if angle == "scenic_observation":
                self._last_scenic_ts = now

            theme_seed = ""
            if angle == "joke":
                if ctx_jokes:
                    dk = f"ctx_{ctx_mode_clean}_joke"
                    picked_j = self._draw_from_deck_locked(
                        game_id, dk, ctx_jokes, avoid_blob=avoid_blob, deck_usage=all_deck_usage.get(dk)
                    )
                    if picked_j:
                        theme_seed = picked_j
                        used_deck_name = dk
                        used_deck_topic = picked_j
                if not theme_seed:
                    joke_deck = mod.get("chitchat_joke_topics") if isinstance(mod.get("chitchat_joke_topics"), list) else []
                    if joke_deck:
                        picked_j = self._draw_from_deck_locked(
                            game_id, "joke", joke_deck, avoid_blob=avoid_blob, deck_usage=all_deck_usage.get("joke")
                        )
                        if picked_j:
                            theme_seed = picked_j
                            used_deck_name = "joke"
                            used_deck_topic = picked_j
                if not theme_seed:
                    theme_seed = self._JOKE_THEMES[self._joke_theme_idx % len(self._JOKE_THEMES)]
                    self._joke_theme_idx += 1
            elif angle == "pop_culture":
                pop_deck = mod.get("chitchat_pop_culture_topics") if isinstance(mod.get("chitchat_pop_culture_topics"), list) else []
                use_free_roam = len(pop_deck) >= 15 and (self._pop_freeroam_toggle % 2) == 1
                self._pop_freeroam_toggle += 1
                if pop_deck and not use_free_roam:
                    picked_p = self._draw_from_deck_locked(
                        game_id, "pop_culture", pop_deck, avoid_blob=avoid_blob, deck_usage=all_deck_usage.get("pop_culture")
                    )
                    if picked_p:
                        theme_seed = picked_p
                        used_deck_name = "pop_culture"
                        used_deck_topic = picked_p
            elif angle in ("goal_checkin", "recent_discovery_callback", "scenic_observation") and ctx_banter:
                dk = f"ctx_{ctx_mode_clean}_banter"
                picked_b = self._draw_from_deck_locked(
                    game_id, dk, ctx_banter, avoid_blob=avoid_blob, deck_usage=all_deck_usage.get(dk)
                )
                if picked_b:
                    theme_seed = picked_b
                    used_deck_name = dk
                    used_deck_topic = picked_b
            elif angle == "fact":
                lore_deck = mod.get("chitchat_lore_topics") if isinstance(mod.get("chitchat_lore_topics"), list) else []
                community_deck = mod.get("chitchat_community_topics") if isinstance(mod.get("chitchat_community_topics"), list) else []
                rw_deck = (
                    mod.get("chitchat_realworld_trivia_topics")
                    if isinstance(mod.get("chitchat_realworld_trivia_topics"), list)
                    else []
                )
                earth_deck = (
                    mod.get("chitchat_earth_history_topics")
                    if isinstance(mod.get("chitchat_earth_history_topics"), list)
                    else []
                )
                avail_fact_decks: List[Tuple[str, str, List[str]]] = []
                if lore_deck:
                    avail_fact_decks.append(("lore", "[LORE]", lore_deck))
                if community_deck:
                    avail_fact_decks.append(("community", "[COMMUNITY & GALAXY]", community_deck))
                if rw_deck:
                    avail_fact_decks.append(("realworld", "[REAL-WORLD SPACE/SCIENCE]", rw_deck))
                if earth_deck:
                    avail_fact_decks.append(("earth_history", "[OLD EARTH HISTORY]", earth_deck))
                avail_fact_decks.append(("free_roam", "[FREE-ROAM]", []))
                if avail_fact_decks:
                    dk_name, dk_tag, dk_items = avail_fact_decks[self._fact_kind_idx % len(avail_fact_decks)]
                    self._fact_kind_idx += 1
                    if dk_name == "free_roam":
                        domain = self._FREE_ROAM_DOMAINS[self._free_roam_idx % len(self._FREE_ROAM_DOMAINS)]
                        self._free_roam_idx += 1
                        theme_seed = f"[FREE-ROAM] {domain}"
                    else:
                        picked_f = self._draw_from_deck_locked(
                            game_id, dk_name, dk_items, avoid_blob=avoid_blob, deck_usage=all_deck_usage.get(dk_name)
                        )
                        if picked_f:
                            theme_seed = f"{dk_tag} {picked_f}"
                            used_deck_name = dk_name
                            used_deck_topic = picked_f
                if not theme_seed:
                    theme_seed = self._FACT_THEMES[self._fact_theme_idx % len(self._FACT_THEMES)]
                    self._fact_theme_idx += 1

        if used_deck_name and used_deck_topic and game_id and hasattr(self.game_manager, "record_chitchat_deck_usage"):
            try:
                self.game_manager.record_chitchat_deck_usage(game_id, used_deck_name, used_deck_topic)
            except Exception:
                pass
        return angle, theme_seed

    @staticmethod
    def _join_natural_items(items: List[str]) -> str:
        clean = [str(x).strip() for x in items if str(x).strip()]
        if not clean:
            return ""
        if len(clean) == 1:
            return clean[0]
        if len(clean) == 2:
            return f"{clean[0]} and {clean[1]}"
        return ", ".join(clean[:-1]) + f", and {clean[-1]}"

    def _build_docked_trade_route_callout(
        self,
        game_id: str,
        raw_event: Optional[Dict[str, Any]],
        state_snapshot: Optional[Dict[str, Any]],
    ) -> Optional[Tuple[str, str]]:
        """Builds a crew trade-stop callout prompt when docking at a Cargo Vector or Shadow Run stop."""
        plotter = getattr(self.game_manager, "ed_plotter", None) if self.game_manager else None
        if plotter is None or not hasattr(plotter, "get_snapshot"):
            return None
        try:
            snap = plotter.get_snapshot() or {}
        except Exception:
            return None

        active_rt = str(snap.get("active_route_type") or "").strip().lower()
        if active_rt not in ("cargo", "shadow"):
            return None
        route = (snap.get("routes") or {}).get(active_rt)
        hops = route.get("hops") if isinstance(route, dict) else None
        if not isinstance(hops, list) or not hops:
            return None

        ev = raw_event or {}
        st = state_snapshot or {}
        ev_sys = str(ev.get("StarSystem") or st.get("star_system") or "").strip()
        ev_stn = str(ev.get("StationName") or st.get("station") or "").strip()
        if not ev_sys:
            return None
        ev_sys_low = ev_sys.lower()
        ev_stn_low = ev_stn.lower()

        def _matches(hop: Any) -> bool:
            if not isinstance(hop, dict):
                return False
            h_sys = str(hop.get("system") or "").strip().lower()
            h_stn = str(hop.get("station") or "").strip().lower()
            return h_sys == ev_sys_low and (not h_stn or not ev_stn_low or h_stn == ev_stn_low)

        cur_idx = next((i for i, h in enumerate(hops) if isinstance(h, dict) and h.get("status") == "current"), None)
        matched_idx: Optional[int] = None
        if cur_idx is not None:
            if cur_idx - 1 >= 0 and _matches(hops[cur_idx - 1]):
                matched_idx = cur_idx - 1
            elif _matches(hops[cur_idx]):
                matched_idx = cur_idx
        elif _matches(hops[-1]):
            matched_idx = len(hops) - 1

        if matched_idx is None:
            return None

        hop = hops[matched_idx]
        next_hop = hops[matched_idx + 1] if (matched_idx + 1 < len(hops) and isinstance(hops[matched_idx + 1], dict)) else None
        prev_hop = hops[matched_idx - 1] if (matched_idx > 0 and isinstance(hops[matched_idx - 1], dict)) else None
        is_final = bool(hop.get("is_final_destination"))

        sell_desc = ""
        buy_desc = ""
        dest_sys = ""
        dest_stn = ""
        is_smuggle = False

        if active_rt == "cargo":
            if prev_hop and isinstance(prev_hop.get("buy_manifest"), list):
                sell_items = [
                    str(it.get("commodity") or "").strip()
                    for it in prev_hop["buy_manifest"]
                    if isinstance(it, dict) and str(it.get("commodity") or "").strip()
                ]
                sell_desc = self._join_natural_items(sell_items)
            if not is_final:
                if isinstance(hop.get("buy_manifest"), list) and hop["buy_manifest"]:
                    buy_parts: List[str] = []
                    for it in hop["buy_manifest"]:
                        if not isinstance(it, dict):
                            continue
                        comm = str(it.get("commodity") or "").strip()
                        if not comm:
                            continue
                        try:
                            amt = int(it.get("amount") or 0)
                        except (TypeError, ValueError):
                            amt = 0
                        buy_parts.append(f"{amt}t {comm}" if amt > 0 else comm)
                    buy_desc = self._join_natural_items(buy_parts)
                if not buy_desc:
                    raw_bm = str(hop.get("buy_manifest_text") or "").strip()
                    if raw_bm and "sell all" not in raw_bm.lower():
                        raw_bm = re.sub(r"^sell\s+.+?[·•]\s*buy\s+", "", raw_bm, flags=re.IGNORECASE)
                        raw_bm = re.sub(r"^buy\s+", "", raw_bm, flags=re.IGNORECASE)
                        raw_bm = raw_bm.split("→")[0].strip()
                        buy_desc = raw_bm
                if next_hop:
                    dest_sys = str(next_hop.get("system") or "").strip()
                    dest_stn = str(next_hop.get("station") or "").strip()
        else:
            raw_sell = str(hop.get("sell_hint") or "").strip()
            sell_desc = re.sub(r"^sell\s+", "", raw_sell, flags=re.IGNORECASE).strip()
            raw_buy = str(hop.get("buy_hint") or "").strip()
            buy_desc = re.sub(r"^buy\s+", "", raw_buy, flags=re.IGNORECASE).strip()
            dest_sys = str(
                hop.get("destination_system")
                or (next_hop.get("system") if (next_hop and not is_final) else "")
                or ""
            ).strip()
            dest_stn = str(
                hop.get("destination_station")
                or (next_hop.get("station") if (next_hop and not is_final) else "")
                or ""
            ).strip()
            is_smuggle = (
                str(hop.get("leg_type") or "").strip().lower() == "illegal"
                or "black market" in raw_sell.lower()
            )

        if not sell_desc and not buy_desc:
            return None

        if dest_stn and dest_sys:
            dest_desc = f"{dest_stn} here in {dest_sys}" if dest_sys.lower() == ev_sys_low else f"{dest_stn} in {dest_sys}"
        else:
            dest_desc = dest_stn or dest_sys

        raw_callsign = self.game_manager.get_callsign(game_id) if hasattr(self.game_manager, "get_callsign") else ""
        callsigns = [c.strip() for c in str(raw_callsign or "").split(";") if c.strip()]
        callsign = random.choice(callsigns) if callsigns else "Captain"

        if sell_desc and buy_desc:
            dest_clause = f" for {dest_desc}" if dest_desc else ""
            sample_line = f"{callsign}, after we sell the {sell_desc}, load up on {buy_desc} next{dest_clause}."
        elif buy_desc:
            dest_clause = f" for {dest_desc}" if dest_desc else ""
            sample_line = f"{callsign}, load up on {buy_desc} here{dest_clause}."
        else:
            sample_line = f"{callsign}, we're at the final stop — unload the {sell_desc} to wrap up the run."

        route_lbl = "Shadow Run" if active_rt == "shadow" else "Cargo Vector"
        smuggle_note = "; keep it low-key for the Black Market drop" if (active_rt == "shadow" and is_smuggle) else ""
        prompt = (
            f"[AUTO-TRIGGER CALLOUT] ({route_lbl} stop at {ev_stn or ev_sys} in {ev_sys}) "
            f"Deliver this concise, natural 1-sentence in-character crew callout to {callsign} "
            f"(keep ONLY these exact commodity and destination names; do not invent extra items or numbers{smuggle_note}) "
            f"right now: {sample_line}"
        )
        dedup_key = f"{active_rt}:{matched_idx}:{ev_sys_low}:{ev_stn_low}"
        return dedup_key, prompt

    def _resolve_locked_destination(self, state_snapshot: Optional[Dict[str, Any]] = None) -> str:
        """Returns the live locked in-system destination from Status.json (`destination_name`), or empty string."""
        st = state_snapshot if isinstance(state_snapshot, dict) else {}
        dest = str(st.get("destination_name") or "").strip()
        if not dest and self.game_manager and getattr(self.game_manager, "active_telemetry_adapter", None):
            adapter = self.game_manager.active_telemetry_adapter
            if hasattr(adapter, "get_state"):
                try:
                    full_st = adapter.get_state()
                    if isinstance(full_st, dict):
                        dest = str(full_st.get("destination_name") or "").strip()
                except Exception:
                    dest = ""
        if not dest or (dest.startswith("$") and dest.endswith(";")):
            return ""
        return dest

    def _format_live_route_grounding(self, state_snapshot: Optional[Dict[str, Any]] = None) -> str:
        """Builds a strict ground-truth route hop & locked-destination summary for crew banter."""
        st = dict(state_snapshot or {})
        parts: List[str] = []

        plotter = getattr(self.game_manager, "ed_plotter", None) if self.game_manager else None
        if plotter is not None and hasattr(plotter, "get_snapshot"):
            try:
                snap = plotter.get_snapshot() or {}
                active_rt = snap.get("active_route_type")
                route = (snap.get("routes") or {}).get(active_rt) if active_rt else None
                hops = route.get("hops") if isinstance(route, dict) else None
                if isinstance(hops, list) and hops:
                    cur_idx = next((i for i, h in enumerate(hops) if isinstance(h, dict) and h.get("status") == "current"), None)
                    if cur_idx is None:
                        cur_idx = next(
                            (i for i, h in enumerate(hops) if isinstance(h, dict) and h.get("status") not in ("completed", "passed")),
                            len(hops),
                        )
                    rem_hops = hops[cur_idx:]
                    is_multi = any(isinstance(h, dict) and int(h.get("jumps_to_next") or 0) > 0 for h in hops)
                    rem_jumps = (
                        sum(max(0, int(h.get("jumps_to_next") or 0)) for h in rem_hops if isinstance(h, dict))
                        if is_multi
                        else len(rem_hops)
                    )
                    dest = str(route.get("destination_system") or hops[-1].get("system") or "").strip()
                    next_hop_obj = rem_hops[0] if (rem_hops and isinstance(rem_hops[0], dict)) else {}
                    next_sys = str(next_hop_obj.get("system") or "").strip()
                    next_stn = str(next_hop_obj.get("station") or "").strip()
                    lbl = str(snap.get("active_route_label") or active_rt or "Plotter").strip()
                    if dest and rem_jumps > 0:
                        if active_rt in ("cargo", "shadow") and next_hop_obj:
                            stop_lbl = f"{next_sys} ({next_stn})" if next_stn else next_sys
                            trade_bits: List[str] = []
                            if active_rt == "cargo":
                                bm_txt = str(next_hop_obj.get("buy_manifest_text") or "").strip()
                                if bm_txt:
                                    trade_bits.append(bm_txt)
                                follow_hop = rem_hops[1] if (len(rem_hops) > 1 and isinstance(rem_hops[1], dict)) else None
                                if follow_hop and not next_hop_obj.get("is_final_destination"):
                                    f_sys = str(follow_hop.get("system") or "").strip()
                                    f_stn = str(follow_hop.get("station") or "").strip()
                                    if f_sys or f_stn:
                                        trade_bits.append(f"→ {f_sys} ({f_stn})" if f_stn else f"→ {f_sys}")
                            else:
                                sh = str(next_hop_obj.get("sell_hint") or "").strip()
                                bh = str(next_hop_obj.get("buy_hint") or "").strip()
                                if sh:
                                    trade_bits.append(sh)
                                if bh:
                                    trade_bits.append(bh)
                                ds = str(next_hop_obj.get("destination_system") or "").strip()
                                dp = str(next_hop_obj.get("destination_station") or "").strip()
                                if ds:
                                    trade_bits.append(f"→ {ds} ({dp})" if dp else f"→ {ds}")
                            trade_note = f" [{', '.join(trade_bits)}]" if trade_bits else ""
                            parts.append(f"{lbl} ({len(rem_hops)} stops left, current stop {stop_lbl}{trade_note})")
                        else:
                            nxt_note = f", next waypoint {next_sys}" if next_sys and next_sys.lower() != dest.lower() else ""
                            parts.append(f"{lbl} to {dest} ({rem_jumps} jumps remaining{nxt_note})")
            except Exception:
                pass

        locked_dest = self._resolve_locked_destination(st)
        if locked_dest:
            parts.append(f"Locked Nav Destination (Status.json): {locked_dest}")

        nav_dest = str(st.get("route_destination") or "").strip()
        try:
            nav_jumps = int(st.get("route_jumps") or 0)
        except (TypeError, ValueError):
            nav_jumps = 0
        if nav_dest and nav_jumps > 0:
            unit = "jump" if nav_jumps == 1 else "jumps"
            parts.append(f"In-game nav course to {nav_dest} ({nav_jumps} {unit} remaining)")

        if not parts:
            return ""
        dest_rule = (
            f" STRICT DESTINATION ACCURACY: The ship's nav computer is locked onto '{locked_dest}' — "
            "NEVER claim we are heading to, approaching, or 'dead ahead' of a different station or body."
            if locked_dest
            else ""
        )
        return (
            " LIVE ROUTE PLOTTER (ground truth — if mentioning hops/jumps remaining, ONLY cite these exact numbers): "
            + "; ".join(parts)
            + "."
            + dest_rule
        )

    def _format_live_cargo_grounding(
        self,
        game_id: str,
        state_snapshot: Optional[Dict[str, Any]] = None,
        cargo_info: Optional[Dict[str, Any]] = None,
    ) -> str:
        """Builds a strict ground-truth cargo hold summary and guidance for proactive crew banter."""
        st = dict(state_snapshot or {})
        if st.get("in_menu_or_loading"):
            return ""
        adapter = getattr(self.game_manager, "active_telemetry_adapter", None) if self.game_manager else None
        cargo_keys = ("cargo_items", "cargo_manifest", "cargo_count", "cargo_used", "cargo_capacity")
        if adapter is not None and any(st.get(k) is None for k in cargo_keys) and hasattr(adapter, "get_state"):
            try:
                full_st = adapter.get_state()
                if isinstance(full_st, dict):
                    for k in cargo_keys:
                        if st.get(k) is None and full_st.get(k) is not None:
                            st[k] = full_st.get(k)
            except Exception:
                pass

        c_items = st.get("cargo_items") if st.get("cargo_items") is not None else st.get("cargo_manifest")
        c_count = st.get("cargo_count") if st.get("cargo_count") is not None else st.get("cargo_used")
        if c_items is None and c_count is None:
            return ""

        if cargo_info is None:
            cargo_info = self._resolve_cargo_context(game_id, st)
        if isinstance(cargo_info, dict) and cargo_info.get("suppress_cargo_commentary"):
            return ""

        c_cap = st.get("cargo_capacity")
        cap_part = ""
        if c_cap is not None and not isinstance(c_cap, bool):
            try:
                cap_int = int(c_cap)
                if cap_int > 0:
                    cap_part = f" / {cap_int}t capacity"
            except (TypeError, ValueError):
                pass

        item_entries: List[str] = []
        item_total = 0
        commentary_items = cargo_info.get("commentary_items") if isinstance(cargo_info, dict) else None
        if isinstance(commentary_items, list) and commentary_items:
            for it in commentary_items:
                if not isinstance(it, dict):
                    continue
                name = str(it.get("name") or it.get("Name_Localised") or it.get("Name") or "").strip()
                raw_cnt = it.get("count") if it.get("count") is not None else it.get("Count", 0)
                try:
                    cnt = int(raw_cnt or 0)
                except (TypeError, ValueError):
                    cnt = 0
                if name and cnt > 0:
                    item_total += cnt
                    if len(item_entries) < 8:
                        item_entries.append(f"{name} x{cnt}")
            try:
                c_tons = int(cargo_info.get("commentary_tons") or 0)
            except (TypeError, ValueError):
                c_tons = 0
            count_i = c_tons if c_tons > 0 else max(0, item_total)
        else:
            if isinstance(c_items, list):
                for it in c_items:
                    if not isinstance(it, dict):
                        continue
                    name = str(it.get("name") or it.get("Name_Localised") or it.get("Name") or "").strip()
                    raw_cnt = it.get("count") if it.get("count") is not None else it.get("Count", 0)
                    try:
                        cnt = int(raw_cnt or 0)
                    except (TypeError, ValueError):
                        cnt = 0
                    if name and cnt > 0:
                        item_total += cnt
                        if len(item_entries) < 8:
                            item_entries.append(f"{name} x{cnt}")
            elif isinstance(c_items, dict):
                for k, v in c_items.items():
                    name = str(k or "").strip()
                    try:
                        cnt = int(v or 0)
                    except (TypeError, ValueError):
                        cnt = 0
                    if name and cnt > 0:
                        item_total += cnt
                        if len(item_entries) < 8:
                            item_entries.append(f"{name} x{cnt}")

            if c_count is not None and not isinstance(c_count, bool):
                try:
                    count_i = max(0, int(c_count))
                except (TypeError, ValueError):
                    count_i = max(0, item_total)
            else:
                count_i = max(0, item_total)

        top_items = ", ".join(item_entries)
        if not top_items and count_i <= 0:
            grounding = (
                f" LIVE CARGO HOLD (ground truth): COMPLETELY EMPTY (0t{cap_part}). "
                f"STRICT ACCURACY: Our cargo hold is EMPTY — NEVER invent cargo, NEVER claim we are carrying canisters/commodities/goods, "
                f"and NEVER carry over cargo mentioned in past remarks."
            )
        elif top_items:
            tons_lbl = f"{count_i}t" if count_i > 0 else "loaded"
            grounding = (
                f" LIVE CARGO HOLD (ground truth — {tons_lbl}{cap_part}): {top_items}. "
                f"STRICT ACCURACY: If you mention cargo or tonnage, ONLY cite the exact items and counts listed here — "
                f"NEVER invent items or carry over old cargo from past remarks."
            )
        else:
            grounding = (
                f" LIVE CARGO HOLD (ground truth): {count_i}t onboard{cap_part} (manifest unspecified). "
                f"STRICT ACCURACY: Do not invent specific cargo item names or carry over old cargo from past remarks."
            )

        if isinstance(cargo_info, dict) and str(cargo_info.get("prompt_guidance") or "").strip():
            grounding += f" {str(cargo_info['prompt_guidance']).strip()}"
        return grounding

    def _build_chitchat_prompt(
        self,
        game_id: str,
        context_note: str,
        settings: Dict[str, Any],
        screen_note: str = "",
        urgent: bool = False,
        banter_angle: str = "",
        theme_seed: str = "",
        event_type: str = "",
        state_snapshot: Optional[Dict[str, Any]] = None,
        peek_mood: str = "calm",
        news_item: Optional[Dict[str, str]] = None,
        web_item: Optional[Dict[str, str]] = None,
        ext_ctx: Optional[Dict[str, Any]] = None,
    ) -> str:
        callsign = self.game_manager.get_callsign(game_id) if hasattr(self.game_manager, "get_callsign") else ""
        allow_swear_now = self._should_allow_profanity_now(
            settings=settings,
            urgent=urgent,
            peek_mood=peek_mood,
            event_type=event_type,
            banter_angle=banter_angle,
        )
        profanity_rule = (
            " A single brief, understated casual expletive is okay here ONLY if it genuinely fits the moment — keep it natural and never over-the-top."
            if allow_swear_now
            else " Keep language clean (no profanity on this line)."
        )
        prof = self.game_manager.get_profile(game_id) if (self.game_manager and game_id) else {}
        hist_entries = [str(x) for x in ((prof or {}).get("chitchat_history") or [])[-35:] if str(x).strip()]
        with self._lock:
            session_spoken = list(self._recent_spoken_lines[-20:])
            session_recent = list(self._recent_topics[-10:])
        avoid_bits = list(dict.fromkeys(session_spoken + hist_entries + session_recent))
        recent_avoid = (
            f" STRICT ANTI-REPETITION (OUTDATED past remarks — NOT current ship state, cargo, or location; "
            f"NEVER pull facts, cargo items, or callbacks from this list; do NOT repeat, paraphrase, or recycle ANY of these last {min(len(avoid_bits), 30)} remarks): "
            f"{'; '.join(avoid_bits[-30:])}."
            if avoid_bits
            else ""
        )
        # Compact cross-session theme banlist from persisted deck usage (low token cost vs raw transcripts)
        recent_themes_avoid = ""
        try:
            deck_usage_map = (
                self.game_manager.get_chitchat_deck_usage(game_id)
                if hasattr(self.game_manager, "get_chitchat_deck_usage")
                else ((prof or {}).get("chitchat_deck_usage") if isinstance((prof or {}).get("chitchat_deck_usage"), dict) else {})
            )
            if isinstance(deck_usage_map, dict) and deck_usage_map:
                clean_seed_cmp = re.sub(r"^\[[^\]]+\]\s*", "", str(theme_seed or "").strip())[:80].lower()
                theme_rows: List[Tuple[float, str]] = []
                for dv in deck_usage_map.values():
                    if not isinstance(dv, dict):
                        continue
                    for tk, tv in dv.items():
                        if not isinstance(tv, dict):
                            continue
                        lbl = str(tv.get("label") or tk).strip()[:55]
                        if not lbl:
                            continue
                        if clean_seed_cmp and (str(tk).strip().lower() == clean_seed_cmp or lbl.lower() == clean_seed_cmp[:55]):
                            continue
                        try:
                            t_ts = float(tv.get("ts") or 0.0)
                        except (TypeError, ValueError):
                            t_ts = 0.0
                        theme_rows.append((t_ts, lbl))
                if theme_rows:
                    theme_rows.sort(key=lambda r: r[0], reverse=True)
                    dedup_labels = list(dict.fromkeys(r[1] for r in theme_rows[:65]))
                    if dedup_labels:
                        recent_themes_avoid = (
                            " RECENTLY COVERED THEMES/FRANCHISES (DO NOT recycle or reuse any of these): "
                            + "; ".join(dedup_labels)
                            + "."
                        )
        except Exception:
            recent_themes_avoid = ""
        recent_concepts_avoid = ""
        try:
            older_hist = [str(x) for x in ((prof or {}).get("chitchat_history") or [])[-120:-30] if str(x).strip()]
            if older_hist:
                last30_low = " ".join(avoid_bits[-30:]).lower()
                concepts: List[str] = []
                for line in reversed(older_hist):
                    body = line.split(":", 1)[-1] if ":" in line else line
                    for m in re.finditer(r"\b([A-Z][a-zA-Z0-9'-]+(?:\s+[A-Z][a-zA-Z0-9'-]+){0,2})\b", body):
                        phrase = m.group(1).strip()
                        if len(phrase) < 5 or phrase.lower() in ("commander", "system", "station", "empire", "federation", "alliance", "quiet"):
                            continue
                        if phrase.lower() in last30_low:
                            continue
                        if phrase not in concepts:
                            concepts.append(phrase)
                        if len(concepts) >= 25:
                            break
                    if len(concepts) >= 25:
                        break
                if concepts:
                    recent_concepts_avoid = (
                        " EARLIER SESSION TOPICS (do NOT rehash these either): "
                        + ", ".join(concepts)
                        + "."
                    )
        except Exception:
            recent_concepts_avoid = ""
        screen_part = f" Live visual sight: {screen_note}." if screen_note else ""
        news_hint = ""
        if banter_angle == "game_news" and isinstance(news_item, dict) and news_item.get("title"):
            news_hint = (
                f" Bring up this fresh {news_item.get('label', 'in-universe news')} story casually like a real co-pilot catching up on the wire — "
                f"Headline: \"{news_item['title']}\" ({news_item.get('date', 'recent')}). "
                f"Summary: {news_item.get('summary', '')}. React in 1-2 natural, conversational sentences (do NOT read it like a news anchor!)."
            )
        web_hint = ""
        if banter_angle == "web_discovery" and isinstance(web_item, dict) and web_item.get("headline"):
            cat_lbl = str(web_item.get("category") or "dispatch").replace("_", " ")
            web_hint = (
                f" LIVE WEB DISCOVERY ({cat_lbl}): Bring up \"{web_item['headline']}\" — "
                f"{web_item.get('detail', '')} — casually over comms like a real co-pilot catching up on fresh news or history. "
                "React in 1-2 natural, conversational sentences. NEVER say 'I searched the web' or read it like a news anchor!"
            )
        if theme_seed.startswith("[FREE-ROAM] "):
            clean_domain = theme_seed[len("[FREE-ROAM] "):].strip()
            fact_hint = (
                f" OPEN-ENDED CREATIVE FLEX: Choose ANY completely original, specific, lesser-known real-world fact, person, "
                f"event, or story from this broad domain: {clean_domain}. "
                "Pick something genuinely surprising that you have NOT mentioned anywhere in the recent memory lists below, "
                "and tie it naturally to our flight in 1-2 warm, human co-pilot sentences. "
                "Stay cohesively on this single topic — do NOT bolt on an unrelated comment about another mission or event."
            )
        elif theme_seed.startswith("[REAL-WORLD SPACE/SCIENCE] "):
            clean_seed = theme_seed[len("[REAL-WORLD SPACE/SCIENCE] "):].strip()
            fact_hint = (
                f" Flex your deepest curiosity and share ONE surprising, lesser-known real-world astronomy, NASA, spaceflight, "
                f"or science pioneer insight tied to: {clean_seed}. "
                "Go beyond the textbook headline — bring out a vivid specific detail and weave a clever tie to our flight right now in 1-2 conversational sentences. "
                "Stay cohesively on this single topic — do NOT bolt on an unrelated comment about another mission or event."
            )
        elif theme_seed.startswith("[COMMUNITY & GALAXY] "):
            clean_seed = theme_seed[len("[COMMUNITY & GALAXY] "):].strip()
            fact_hint = (
                f" Share ONE vivid, authentic remark celebrating Elite Dangerous's living Commander community, player-led initiatives, "
                f"or galactic milestones inspired by: {clean_seed}. "
                "Sound like a proud veteran spacer talking about legendary fellow pilots (rescue squads, colonization highway builders, "
                "deep-space expeditions, racing clubs, or community goals) in 1-2 natural sentences. "
                "Stay cohesively on this single topic — do NOT bolt on an unrelated comment about another mission or event."
            )
        elif theme_seed.startswith("[OLD EARTH HISTORY] "):
            clean_seed = theme_seed[len("[OLD EARTH HISTORY] "):].strip()
            fact_hint = (
                f" Flex your knowledge of Old Earth history! Use this as a creative springboard: {clean_seed}. "
                "Share ONE vivid, lesser-known historical parallel comparing how ancient explorers, sailors, aviators, or inventors solved "
                "the same kind of challenge we face out among the stars today, in 1-2 warm conversational sentences. "
                "Stay cohesively on this single topic — do NOT bolt on an unrelated comment about another mission or event."
            )
        elif theme_seed.startswith("[LORE] "):
            clean_seed = theme_seed[len("[LORE] "):].strip()
            fact_hint = (
                f" Use this Elite Dangerous lore/history seed as a creative springboard: {clean_seed}. "
                "Share ONE specific, surprising angle or lesser-known consequence like a veteran pilot who actually lived through galaxy history, "
                "in 1-2 natural sentences (do NOT open with 'Quiet stretches...'). "
                "Stay cohesively on this single topic — do NOT bolt on an unrelated comment about another mission or event."
            )
        else:
            fact_hint = (
                f" Share ONE genuinely interesting, concise in-universe lore tidbit or setting fact "
                f"(theme angle: {theme_seed or 'setting lore'}). Keep it conversational (1-2 sentences), stay strictly in-universe, and do NOT talk about stars/coronas. "
                "Stay cohesively on this single topic — do NOT bolt on an unrelated comment about another mission or event."
            )

        game_title = str((prof or {}).get("display_name") or game_id or "this game").strip()
        universe_name = str((prof or {}).get("universe_name") or (prof or {}).get("world_name") or "").strip()
        game_scope_lbl = f"{game_title} ({universe_name})" if universe_name else game_title

        st_chk = dict(state_snapshot or {})
        if not st_chk and self.game_manager and getattr(self.game_manager, "active_telemetry_adapter", None):
            try:
                st_chk = self.game_manager.active_telemetry_adapter.get_state() or {}
            except Exception:
                st_chk = {}
        active_ext_ctx = ext_ctx if isinstance(ext_ctx, dict) else self._get_extension_chitchat_context(game_id, st_chk, event_type=event_type)
        suppress_combat_mood = bool(active_ext_ctx and active_ext_ctx.get("suppress_combat_mood"))
        emotive_part = (
            self._resolve_emotive_cue(
                event_type=event_type,
                state_snapshot=st_chk,
                peek_mood=peek_mood,
                urgent=urgent,
                suppress_combat_mood=suppress_combat_mood,
            )
            if settings.get("emotive_voice")
            else (
                " Tone: hushed/urgent wingman warning (e.g. 'Pssst, watch out...' or 'Heads up!')."
                if urgent
                else ""
            )
        )
        suppress_cargo = bool(active_ext_ctx and active_ext_ctx.get("suppress_cargo_grounding"))
        suppress_route = bool(active_ext_ctx and active_ext_ctx.get("suppress_route_grounding"))
        cargo_info = None if suppress_cargo else self._resolve_cargo_context(game_id, st_chk)
        suppress_cargo_for_banter = suppress_cargo or bool(
            isinstance(cargo_info, dict) and cargo_info.get("suppress_cargo_commentary")
        )

        clean_angle_seed = str(theme_seed or "").strip()
        if clean_angle_seed and banter_angle in ("scenic_observation", "goal_checkin", "recent_discovery_callback"):
            situational_hint = (
                f" Situational banter angle: {clean_angle_seed}. "
                "Weave it naturally into 1-2 conversational sentences fitting the moment (NEVER open with 'Quiet stretches...')."
            )
        else:
            situational_hint = ""

        pop_culture_hint = (
            f" Drop ONE clever, playful POP CULTURE reference, wink, or iconic nod specifically tied to: {clean_angle_seed}. "
            f"Connect it naturally to what is happening right now in {game_scope_lbl} in 1-2 crisp in-character sentences "
            "(do NOT drift back to unrelated franchises or repeat clichés). "
            "Stay cohesively on this single topic — do NOT bolt on an unrelated comment about another mission or event."
            if clean_angle_seed
            else (
                f" Drop ONE clever, playful POP CULTURE reference, wink, or iconic character/quote nod that strictly matches "
                f"the genre and tone of {game_scope_lbl} (e.g., sci-fi/space-opera films, TV, and books for space games; "
                f"fantasy/medieval epics for fantasy games — NEVER cross genres like referencing Spock in a medieval fantasy game). "
                f"You have full creative freedom to pick any fitting franchise, anime, game, novel, or iconic character tied naturally to what is happening right now; "
                f"rotate widely across diverse sci-fi works and invent a completely original observation instead of repeating tired parsec-record or 'bad feeling' lines. "
                f"Keep it crisp (1-2 sentences) and in-character. "
                f"Stay cohesively on this single topic — do NOT bolt on an unrelated comment about another mission or event."
            )
        )

        angle_hints = {
            "banter": (
                " Stay strictly focused on the immediate event in Context above (1-2 cohesive, witty in-character sentences). "
                "If 2+ crew members speak, Speaker 2 MUST react directly to Speaker 1's remark about this same event — "
                "NEVER pivot mid-thought to unrelated history, lore, or trivia."
            ),
            "scenic_observation": situational_hint or " Focus on a fresh atmospheric detail of our immediate surroundings (NEVER open with 'Quiet stretches...' or generic 'corona/furnace' clichés).",
            "goal_checkin": situational_hint or (
                " Riff naturally on the current situation, local setting, or active goal (NEVER open with 'Quiet stretches...')."
                if suppress_cargo
                else (
                    " Riff specifically on the plotted route, current system politics/Powerplay, or active goal (NEVER open with 'Quiet stretches...' or talk about stars/coronas)."
                    if suppress_cargo_for_banter
                    else " Riff specifically on the player's live cargo (only if non-empty), plotted route, current system politics/Powerplay, or active goal (NEVER open with 'Quiet stretches...' or talk about stars/coronas)."
                )
            ),
            "recent_discovery_callback": situational_hint or " Call back specifically to a recent location, discovery, or session milestone from the context (NEVER open with 'Quiet stretches...' or talk about stars/coronas).",
            "game_news": news_hint or " Share a casual in-universe rumor or current-events remark.",
            "web_discovery": web_hint or " Share a fresh, surprising space, community, or historical tidbit.",
            "joke": (
                f" Tell ONE unmistakable, punchy in-universe JOKE with a clear setup and punchline fitting this game's setting "
                f"(premise: {clean_angle_seed or 'co-pilot humor'}). If 2+ crew members speak, Speaker 1 delivers the joke and Speaker 2 laughs, groans, or tops the punchline! "
                "Keep it crisp (1-2 sentences), and NEVER open with 'Quiet stretches...' or talk about stars/coronas. "
                "Keep jokes strictly consistent with live telemetry — NEVER pretend to read fake telemetry or contradict the player's actual gear, consumables, or ship status for a punchline. "
                "Stay cohesively on this single topic — do NOT bolt on an unrelated comment about another mission or event."
            ),
            "fact": fact_hint,
            "pop_culture": pop_culture_hint,
        }
        angle_part = angle_hints.get(banter_angle, "")
        anti_cliche_rule = (
            " NEVER open with cliché filler like 'Quiet stretches like this...', 'Nice and quiet out here...', "
            "or unprompted Generation Ship riffs. NEVER recycle Imperial-vs-Federal polishing-vs-welding jokes "
            "or tired parsec-record smuggling-run clichés."
        )
        addr = f" (you may address them as {callsign.split(';')[0].strip()})" if callsign else ""
        roster_banter_part = ""
        try:
            gm = self.game_manager
            if gm and hasattr(gm, "is_character_roster_enabled") and gm.is_character_roster_enabled(game_id):
                enabled_crew = [m for m in gm.get_character_roster(game_id) if m.get("enabled", True)]
                if enabled_crew:
                    crew_summary = "; ".join(
                        f"[{m.get('id')}] {m.get('name')} ({m.get('position')})"
                        for m in enabled_crew
                    )
                    if hasattr(gm, "is_crew_banter_enabled") and gm.is_crew_banter_enabled(game_id):
                        target_speakers = roll_banter_speaker_count(len(enabled_crew))
                        if target_speakers == 1:
                            roster_banter_part = (
                                f"\nCHARACTER ROSTER ({crew_summary}): "
                                "SINGLE SPEAKER ONLY — prefix your response with ONE `[CHAR:<id>]` tag for the most relevant crew member "
                                "and do NOT add a reply or follow-up line from another crew member."
                            )
                        elif target_speakers == 2:
                            roster_banter_part = (
                                f"\nCREW BANTER ACTIVE (2 SPEAKERS — {crew_summary}): "
                                "Prefix each speaker's line with `[CHAR:<id>]`. Have one crew member make the initial remark "
                                "and a second crew member chime in with 1 short follow-up sentence on a new `[CHAR:<id2>]` line (max 2 speakers). "
                                "When responding to each other, occasionally address or reference the other crew member by their configured Name."
                            )
                        else:
                            roster_banter_part = (
                                f"\nCREW BANTER ACTIVE ({target_speakers}-SPEAKER BRIDGE ENSEMBLE — {crew_summary}): "
                                f"Prefix each speaker's line with `[CHAR:<id>]`. Emit a rare, lively {target_speakers}-speaker bridge exchange "
                                f"({target_speakers} separate `[CHAR:<id>]` lines, 1 brief punchy sentence each) where crew members riff off each other "
                                "and occasionally address each other by their configured Name."
                            )
                    else:
                        roster_banter_part = (
                            f"\nCHARACTER ROSTER ({crew_summary}): "
                            "SINGLE SPEAKER ONLY — prefix your line with `[CHAR:<id>]` for the speaking crew member."
                        )
        except Exception:
            pass
        route_grounding = "" if suppress_route else self._format_live_route_grounding(st_chk)
        cargo_grounding = (
            ""
            if suppress_cargo_for_banter
            else self._format_live_cargo_grounding(game_id, st_chk, cargo_info=cargo_info)
        )
        grounding_seed_parts = [str(theme_seed or "").strip()]
        if isinstance(news_item, dict):
            grounding_seed_parts.append(str(news_item.get("title") or "").strip())
            grounding_seed_parts.append(str(news_item.get("summary") or "").strip())
        if isinstance(web_item, dict):
            grounding_seed_parts.append(str(web_item.get("headline") or "").strip())
            grounding_seed_parts.append(str(web_item.get("detail") or "").strip())
        grounding_seed = " ".join(p for p in grounding_seed_parts if p)
        ext_grounding = self._get_extension_chitchat_grounding(
            game_id,
            st_chk,
            event_type=event_type,
            theme_seed=grounding_seed,
            context_note=context_note,
            banter_angle=banter_angle,
        )
        mission_grounding = ""
        if banter_angle not in ("fact", "joke", "pop_culture", "game_news", "web_discovery"):
            mission_ctx = self._get_extension_live_telemetry_context(game_id, st_chk)
            if mission_ctx:
                mission_grounding = f" {mission_ctx}"
        ctx_grounding = f" {str(active_ext_ctx.get('grounding') or '').strip()}" if (active_ext_ctx and active_ext_ctx.get("grounding")) else ""
        loading_guard = (
            " GAME IS CURRENTLY LOADING / AT MAIN MENU: Keep banter fun and general, "
            "and DO NOT comment on ship status, shields, hull, fuel, or cockpit systems until the player is loaded in-game."
            if st_chk.get("in_menu_or_loading")
            else ""
        )
        ship_pet_grounding = ""
        try:
            gm_pet = self.game_manager
            if gm_pet and hasattr(gm_pet, "get_ship_pet_settings"):
                pet_cfg = gm_pet.get_ship_pet_settings(game_id) or {}
                if pet_cfg.get("enabled"):
                    from core.game_additional_sounds import is_ship_pet_allowed

                    pet_st_chk = dict(st_chk) if isinstance(st_chk, dict) else {}
                    if not isinstance(pet_st_chk.get("state_flags"), dict):
                        adapter_pet = getattr(gm_pet, "active_telemetry_adapter", None)
                        if adapter_pet is not None and hasattr(adapter_pet, "get_state_flags"):
                            try:
                                raw_flags = adapter_pet.get_state_flags()
                                if isinstance(raw_flags, dict):
                                    pet_st_chk["state_flags"] = dict(raw_flags)
                            except Exception:
                                pass
                    if is_ship_pet_allowed(game_id, pet_st_chk, gm_pet):
                        p_type = str(pet_cfg.get("pet_type") or "cat").strip().lower()
                        p_name = str(pet_cfg.get("pet_name") or "").strip()
                        if p_name:
                            ship_pet_grounding = (
                                f" SHIP PET ABOARD: A ship {p_type} named '{p_name}' lives aboard the ship "
                                "(only mention them organically when it fits — never force it into every remark)."
                            )
                        else:
                            ship_pet_grounding = (
                                f" SHIP PET ABOARD: A ship {p_type} lives aboard the ship "
                                "(only mention them organically when it fits — never force it into every remark)."
                            )
        except Exception:
            ship_pet_grounding = ""
        return (
            f"[COMPANION CHIT-CHAT] Game: {game_scope_lbl} (stay strictly in-universe). "
            f"Make a spontaneous, natural 1-2 sentence in-character co-pilot remark{addr} "
            f"fitting the moment. Context: {context_note}.{screen_part}{emotive_part}{angle_part}{anti_cliche_rule}"
            f"{profanity_rule}{recent_avoid}{recent_themes_avoid}{recent_concepts_avoid}{route_grounding}{cargo_grounding}{ext_grounding}{mission_grounding}{ctx_grounding}{ship_pet_grounding}{loading_guard} Sound like a real human wingman/co-pilot, NOT an AI assistant. "
            f"NEVER refer to pilots, pirates, traders, authorities, enemies, or crew as 'NPC' or 'NPCs' — always use in-universe roles (e.g. 'a pirate', 'traders', 'local pilots', 'security').{roster_banter_part}"
        )

    def dispatch_ship_pet_reaction(
        self,
        game_id: str,
        *,
        pet_name: str,
        pet_type: str,
        behavior_key: str,
        scene_cue: str,
        preferred_roles: Optional[List[str]] = None,
        event_context: str = "",
        state_snapshot: Optional[Dict[str, Any]] = None,
    ) -> bool:
        """
        Generates and dispatches a varied, AI-driven in-character Ship Crew reaction
        immediately after a notable Ship Pet audio clip finishes playing.
        """
        eng = self.engine
        if eng is None or not getattr(eng, "is_running", False):
            return False
        if (
            getattr(eng, "is_speaking", False)
            or getattr(eng, "_is_speaking", False)
            or getattr(eng, "is_user_speaking", False)
            or getattr(eng, "_user_speaking", False)
            or getattr(eng, "is_tool_executing", False)
        ):
            return False
        if self.game_manager and hasattr(self.game_manager, "should_suppress_alerts"):
            try:
                if self.game_manager.should_suppress_alerts(game_id):
                    return False
            except Exception:
                pass

        settings = self._get_settings(game_id) if hasattr(self, "_get_settings") else {}
        prof = self.game_manager.get_profile(game_id) if (self.game_manager and game_id) else {}
        game_title = str((prof or {}).get("display_name") or game_id or "this game").strip()
        universe_name = str((prof or {}).get("universe_name") or (prof or {}).get("world_name") or "").strip()
        game_scope_lbl = f"{game_title} ({universe_name})" if universe_name else game_title

        st = dict(state_snapshot or {})
        ship_name = str(
            st.get("ship_display_name") or st.get("ship_name") or st.get("ship") or "the ship"
        ).strip()
        clean_type = str(pet_type or "cat").strip().lower() or "cat"
        clean_name = str(pet_name or "").strip()
        pet_ref = f"{clean_name} (the ship's {clean_type})" if clean_name else f"the ship's {clean_type}"

        beh_low = str(behavior_key or "").strip().lower()
        is_chaotic = any(
            tok in beh_low
            for tok in ("breaking_glass", "shock_wire", "crash", "alarm", "angry", "mug", "cables", "hiss", "startle")
        )
        allow_swear_now = self._should_allow_profanity_now(
            settings=settings,
            urgent=is_chaotic,
            peek_mood="combat" if is_chaotic else "calm",
            event_type=event_context or beh_low,
            banter_angle="banter",
        )
        profanity_rule = (
            " A single brief, understated casual expletive is okay ONLY if it genuinely fits the moment."
            if allow_swear_now
            else " Keep language clean (no profanity on this line)."
        )
        emotive_part = (
            self._resolve_emotive_cue(
                event_type=event_context or beh_low,
                state_snapshot=st,
                peek_mood="combat" if is_chaotic else "calm",
                urgent=is_chaotic,
            )
            if settings.get("emotive_voice")
            else ""
        )

        hist_entries = [str(x) for x in ((prof or {}).get("chitchat_history") or [])[-20:] if str(x).strip()]
        with self._lock:
            session_spoken = list(self._recent_spoken_lines[-15:])
        avoid_bits = list(dict.fromkeys(session_spoken + hist_entries))
        recent_avoid = (
            f" ANTI-REPETITION (do NOT recycle phrasing from these recent remarks): {'; '.join(avoid_bits[-20:])}."
            if avoid_bits
            else ""
        )

        event_note = f" (This just happened right around a live game event: {event_context}.)" if event_context else ""

        resolved_voice: Optional[str] = None
        resolved_accent: Optional[str] = None
        chosen_char_id: Optional[str] = None
        roster_dir = ""
        try:
            gm = self.game_manager
            if gm and hasattr(gm, "is_character_roster_enabled") and gm.is_character_roster_enabled(game_id):
                enabled_crew = [m for m in gm.get_character_roster(game_id) if m.get("enabled", True)]
                if enabled_crew:
                    preferred_set = {str(r).strip().lower() for r in (preferred_roles or []) if str(r).strip()}
                    matched_member = None
                    if preferred_set:
                        for pref_role in (preferred_roles or []):
                            pr_low = str(pref_role).strip().lower()
                            for m in enabled_crew:
                                mid_low = str(m.get("id") or "").strip().lower()
                                pos_low = str(m.get("position") or "").strip().lower()
                                if mid_low == pr_low or pr_low.replace("_", " ") in pos_low:
                                    matched_member = m
                                    break
                            if matched_member:
                                break
                    if matched_member is None:
                        matched_member = next(
                            (m for m in enabled_crew if m.get("is_primary")),
                            enabled_crew[0],
                        )
                    chosen_char_id = str(matched_member.get("id") or "").strip() or None
                    resolved_voice = matched_member.get("voice") or None
                    resolved_accent = matched_member.get("accent") or None

                    crew_summary = "; ".join(
                        f"[{m.get('id')}] {m.get('name')} ({m.get('position')})"
                        for m in enabled_crew
                    )
                    banter_on = bool(hasattr(gm, "is_crew_banter_enabled") and gm.is_crew_banter_enabled(game_id))
                    target_speakers = min(2, roll_banter_speaker_count(len(enabled_crew))) if banter_on else 1
                    if target_speakers >= 2 and len(enabled_crew) >= 2:
                        roster_dir = (
                            f"\nCREW BANTER ACTIVE (2 SPEAKERS — {crew_summary}): "
                            f"Prefix each speaker's line with `[CHAR:<id>]`. Lead with `[{chosen_char_id}]` "
                            "reacting naturally to what the pet just did, then have ONE other crew member chime in "
                            "with a short, witty 1-sentence follow-up on a new `[CHAR:<id2>]` line."
                        )
                    else:
                        roster_dir = (
                            f"\nCHARACTER ROSTER ({crew_summary}): "
                            f"SINGLE SPEAKER ONLY — prefix your line with `[CHAR:{chosen_char_id}]` and do NOT add a second speaker."
                        )
        except Exception:
            pass

        prompt = (
            f"[COMPANION CHIT-CHAT — SHIP PET REACTION] Game: {game_scope_lbl} (stay strictly in-universe). "
            f"Aboard {ship_name}, the crew just heard {pet_ref} make a noise right now: {scene_cue}{event_note} "
            f"React spontaneously in 1-2 short, natural, varied in-character sentences (like real crewmates who actually heard it happen). "
            f"Invent a fresh reaction every time — NEVER repeat generic stock lines."
            f"{emotive_part}{profanity_rule}{recent_avoid}{roster_dir}"
        )
        dispatched = _dispatch_engine_proactive_prompt(
            eng,
            prompt,
            voice_name=resolved_voice,
            voice_accent=resolved_accent,
            topic_hint=f"ship pet {clean_type} {beh_low}",
            character_id=chosen_char_id,
        )
        if dispatched:
            now_react = time.time()
            with self._lock:
                self._last_chitchat_ts = now_react
                self._session_chitchat_count += 1
                self._pending_history_tag = (game_id, "ship_pet", now_react)
                freq = str(settings.get("frequency") or "").strip().lower()
                if freq in self.FREQUENCY_PROFILES:
                    self._roll_timers_locked(freq)
            if self.game_manager and hasattr(self.game_manager, "record_ambient_chatter_activity"):
                try:
                    self.game_manager.record_ambient_chatter_activity(game_id, source="crew")
                except Exception:
                    pass
        return dispatched

    @staticmethod
    def _is_routine_security_scan_chatter(code_low: str, msg_low: str, sender_low: str) -> bool:
        """Returns True for repetitive local security/police cargo scan & clean-bill broadcasts."""
        if code_low.startswith(("$police_", "$military_", "$bounty_")):
            if any(tok in code_low for tok in ("scan", "clean", "clear", "carryon", "movealong", "nothing", "free")):
                return True
        scan_phrases = (
            "scan detected",
            "scanning your",
            "submit to a scan",
            "nothing to see here",
            "carry on, commander",
            "all clear",
            "clean scan",
            "no bounties",
            "you are free to go",
            "proceed, commander",
            "cargo scan",
            "ship scan",
        )
        return any(p in msg_low for p in scan_phrases)

    @staticmethod
    def _is_cargo_related_npc_chatter(code_low: str, msg_low: str, sender_low: str) -> bool:
        """Returns True when an NPC broadcast actually concerns cargo, scanning, piracy, or smuggling."""
        code_tokens = (
            "pirate",
            "cargo",
            "scan",
            "smuggl",
            "contraband",
            "police",
            "bounty",
            "hatch",
            "jettison",
            "haul",
        )
        if any(tok in code_low for tok in code_tokens):
            return True
        if "what do you have" in msg_low:
            return True
        return bool(
            re.search(
                r"\b(cargo|hold|haul|scan|scanning|jettison|contraband|illegal|smuggl\w*|manifest|freight|loot|goodies|valuable|pirate|tons?)\b",
                msg_low,
            )
        )

    def _get_extension_chitchat_context(
        self,
        game_id: str,
        state_snapshot: Dict[str, Any],
        event_type: str = "",
    ) -> Optional[Dict[str, Any]]:
        """Queries the matching active GameExtension for optional chatter context overrides (game-agnostic)."""
        prof = None
        if self.game_manager and hasattr(self.game_manager, "get_profile"):
            try:
                prof = self.game_manager.get_profile(game_id)
            except Exception:
                prof = None
        ext_maps = []
        gm_exts = getattr(self.game_manager, "active_extensions", None) if self.game_manager else None
        if isinstance(gm_exts, dict):
            ext_maps.append(gm_exts)
        ge = getattr(self.engine, "game_engine", None) if self.engine else None
        ge_exts = getattr(ge, "active_extensions", None) if ge else None
        if isinstance(ge_exts, dict) and ge_exts is not gm_exts:
            ext_maps.append(ge_exts)
        for emap in ext_maps:
            for ext in emap.values():
                try:
                    if hasattr(ext, "matches_game") and ext.matches_game(game_id, prof) and hasattr(ext, "describe_chitchat_context"):
                        res = ext.describe_chitchat_context(state_snapshot, event_type=event_type, profile=prof)
                        if isinstance(res, dict):
                            return res
                except Exception:
                    continue
        return None

    def _get_extension_chitchat_grounding(
        self,
        game_id: str,
        state_snapshot: Dict[str, Any],
        event_type: str = "",
        theme_seed: str = "",
        context_note: str = "",
        banter_angle: str = "",
    ) -> str:
        """Queries the matching active GameExtension for live facility/setting grounding rules (game-agnostic)."""
        prof = None
        if self.game_manager and hasattr(self.game_manager, "get_profile"):
            try:
                prof = self.game_manager.get_profile(game_id)
            except Exception:
                prof = None
        ext_maps = []
        gm_exts = getattr(self.game_manager, "active_extensions", None) if self.game_manager else None
        if isinstance(gm_exts, dict):
            ext_maps.append(gm_exts)
        ge = getattr(self.engine, "game_engine", None) if self.engine else None
        ge_exts = getattr(ge, "active_extensions", None) if ge else None
        if isinstance(ge_exts, dict) and ge_exts is not gm_exts:
            ext_maps.append(ge_exts)
        for emap in ext_maps:
            for ext in emap.values():
                try:
                    if hasattr(ext, "matches_game") and ext.matches_game(game_id, prof) and hasattr(ext, "describe_chitchat_grounding"):
                        try:
                            out = str(
                                ext.describe_chitchat_grounding(
                                    state_snapshot,
                                    event_type=event_type,
                                    game_id=game_id,
                                    theme_seed=theme_seed,
                                    context_note=context_note,
                                    banter_angle=banter_angle,
                                )
                                or ""
                            )
                        except TypeError:
                            out = str(ext.describe_chitchat_grounding(state_snapshot, event_type=event_type) or "")
                        if out:
                            return out
                except Exception:
                    continue
        return ""

    def _get_extension_live_telemetry_context(
        self,
        game_id: str,
        state_snapshot: Dict[str, Any],
    ) -> str:
        """Queries matching active GameExtensions for live objectives/missions context (game-agnostic)."""
        prof = None
        if self.game_manager and hasattr(self.game_manager, "get_profile"):
            try:
                prof = self.game_manager.get_profile(game_id)
            except Exception:
                prof = None
        ext_maps = []
        gm_exts = getattr(self.game_manager, "active_extensions", None) if self.game_manager else None
        if isinstance(gm_exts, dict):
            ext_maps.append(gm_exts)
        ge = getattr(self.engine, "game_engine", None) if self.engine else None
        ge_exts = getattr(ge, "active_extensions", None) if ge else None
        if isinstance(ge_exts, dict) and ge_exts is not gm_exts:
            ext_maps.append(ge_exts)
        blocks: List[str] = []
        for emap in ext_maps:
            for ext in emap.values():
                try:
                    if (
                        hasattr(ext, "matches_game")
                        and ext.matches_game(game_id, prof)
                        and hasattr(ext, "describe_live_telemetry_context")
                    ):
                        out = str(ext.describe_live_telemetry_context(game_id, state_snapshot=state_snapshot, profile=prof) or "").strip()
                        if out and out not in blocks:
                            blocks.append(out)
                except Exception:
                    continue
        return " ".join(blocks)

    def _resolve_extension_chatter_routing(
        self,
        game_id: str,
        event_type: str,
        raw_event: Dict[str, Any],
        state_snapshot: Optional[Dict[str, Any]],
    ) -> Optional[str]:
        """Queries the matching active GameExtension for event chatter ownership routing (game-agnostic)."""
        prof = None
        if self.game_manager and hasattr(self.game_manager, "get_profile"):
            try:
                prof = self.game_manager.get_profile(game_id)
            except Exception:
                prof = None
        ext_maps = []
        gm_exts = getattr(self.game_manager, "active_extensions", None) if self.game_manager else None
        if isinstance(gm_exts, dict):
            ext_maps.append(gm_exts)
        ge = getattr(self.engine, "game_engine", None) if self.engine else None
        ge_exts = getattr(ge, "active_extensions", None) if ge else None
        if isinstance(ge_exts, dict) and ge_exts is not gm_exts:
            ext_maps.append(ge_exts)
        st = state_snapshot if isinstance(state_snapshot, dict) else {}
        for emap in ext_maps:
            for ext in emap.values():
                try:
                    if hasattr(ext, "matches_game") and ext.matches_game(game_id, prof) and hasattr(ext, "resolve_event_chatter_routing"):
                        res = ext.resolve_event_chatter_routing(game_id, event_type, raw_event, st)
                        if res in ("suppress", "force_crew"):
                            return res
                except Exception:
                    continue
        return None

    def _resolve_cargo_context(self, game_id: str, state_snapshot: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """Queries the matching active GameExtension for cargo/inventory value & risk guidance (100% game-agnostic)."""
        prof = None
        if self.game_manager and hasattr(self.game_manager, "get_profile"):
            try:
                prof = self.game_manager.get_profile(game_id)
            except Exception:
                prof = None
        st = dict(state_snapshot or {})
        adapter = getattr(self.game_manager, "active_telemetry_adapter", None) if self.game_manager else None
        cargo_keys = ("cargo_items", "cargo_manifest", "cargo_count", "cargo_used", "cargo_capacity")
        if adapter is not None and any(st.get(k) is None for k in cargo_keys) and hasattr(adapter, "get_state"):
            try:
                full_st = adapter.get_state()
                if isinstance(full_st, dict):
                    for k in cargo_keys:
                        if st.get(k) is None and full_st.get(k) is not None:
                            st[k] = full_st.get(k)
            except Exception:
                pass

        ext_maps = []
        gm_exts = getattr(self.game_manager, "active_extensions", None) if self.game_manager else None
        if isinstance(gm_exts, dict):
            ext_maps.append(gm_exts)
        ge = getattr(self.engine, "game_engine", None) if self.engine else None
        ge_exts = getattr(ge, "active_extensions", None) if ge else None
        if isinstance(ge_exts, dict) and ge_exts is not gm_exts:
            ext_maps.append(ge_exts)

        for emap in ext_maps:
            for ext in emap.values():
                try:
                    if hasattr(ext, "matches_game") and ext.matches_game(game_id, prof) and hasattr(ext, "describe_cargo_context"):
                        res = ext.describe_cargo_context(st)
                        if isinstance(res, dict):
                            return res
                except Exception:
                    continue
        return None

    def _get_session_scan_id(self, game_id: str) -> str:
        """
        Derives a session key for the temporary scanned-NPC log so it resets automatically
        on each new game session/journal file while surviving mid-session Soleneth restarts.
        """
        adapter = getattr(self.game_manager, "active_telemetry_adapter", None) if self.game_manager else None
        cur_file = getattr(adapter, "_current_file", None) if adapter is not None else None
        if isinstance(cur_file, str) and cur_file.strip():
            return os.path.basename(cur_file.strip())
        return f"mem:{game_id}:{self._session_scan_token}"

    def _get_scan_log_path(self, game_id: str) -> str:
        safe_gid = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(game_id or "default")).strip("_") or "default"
        return os.path.join(self._scan_log_dir, f"soleneth_scanned_npcs_{safe_gid}.json")

    def _load_session_scan_log(self, game_id: str) -> Dict[str, Any]:
        session_id = self._get_session_scan_id(game_id)
        path = self._get_scan_log_path(game_id)
        default_doc: Dict[str, Any] = {
            "session_id": session_id,
            "scanned_targets": {},
            "own_crew_nod_done": False,
            "own_ship_nod_done": False,
        }
        try:
            if os.path.isfile(path):
                with open(path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if isinstance(data, dict) and data.get("session_id") == session_id:
                    targets = data.get("scanned_targets")
                    return {
                        "session_id": session_id,
                        "scanned_targets": dict(targets) if isinstance(targets, dict) else {},
                        "own_crew_nod_done": bool(data.get("own_crew_nod_done", False)),
                        "own_ship_nod_done": bool(data.get("own_ship_nod_done", False)),
                    }
        except Exception as e:
            logger.debug("[CHITCHAT] Failed loading session scan log: %s", e)
        return default_doc

    def _save_session_scan_log(self, game_id: str, data: Dict[str, Any]) -> None:
        path = self._get_scan_log_path(game_id)
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            tmp_path = f"{path}.tmp"
            with open(tmp_path, "w", encoding="utf-8") as f:
                json.dump(data, f)
            os.replace(tmp_path, path)
        except Exception as e:
            logger.debug("[CHITCHAT] Failed saving session scan log: %s", e)

    def _detect_emergency_drop(
        self,
        game_id: str,
        event_type: str,
        raw_event: Optional[Dict[str, Any]],
        state_snapshot: Optional[Dict[str, Any]],
    ) -> Tuple[bool, str]:
        """Detects non-routine emergency SupercruiseExit drops (star exclusion, interdiction, hull/heat hazard)."""
        if str(event_type or "").strip().lower() != "supercruiseexit":
            return False, ""
        ev = raw_event if isinstance(raw_event, dict) else {}
        st = state_snapshot if isinstance(state_snapshot, dict) else {}
        if str(ev.get("BodyType") or "").strip().lower() == "star":
            return True, "star_exclusion"
        now = time.time()
        with self._lock:
            interdict_age = now - float(self._last_interdicted_ts.get(game_id, 0.0) or 0.0)
            hazard_age = now - float(self._last_hazard_ts.get(game_id, 0.0) or 0.0)
        if bool(st.get("being_interdicted")) or interdict_age <= 8.0:
            return True, "interdiction"
        if hazard_age <= 6.0:
            return True, "hazard"
        return False, ""

    def _enrich_event_context(
        self,
        event_type: str,
        raw_event: Optional[Dict[str, Any]],
        state_snapshot: Optional[Dict[str, Any]],
        slf_redeployed_after_loss: bool = False,
        emergency_drop_reason: str = "",
    ) -> str:
        ev = raw_event or {}
        st = state_snapshot or {}
        loc = st.get("star_system") or st.get("zone") or st.get("region") or ev.get("StarSystem") or ""
        stn = st.get("station") or ev.get("StationName") or ""
        bits = [f"Event={event_type}"]
        if loc:
            bits.append(f"Location={loc}")
        locked_dest = self._resolve_locked_destination(st)
        if locked_dest and not st.get("docked"):
            bits.append(f"LockedDestination={locked_dest}")
        ev_type_low = str(event_type or "").strip().lower()
        if ev_type_low == "docked":
            bits.append("Ship has already touched down and is secured on the landing pad (do NOT say proceed to pad or approach)")
        elif ev_type_low == "undocked":
            bits.append("Ship just released clamps and lifted off the pad for departure")
        elif ev_type_low == "missioncompleted":
            m_title = str(ev.get("LocalisedName") or ev.get("Name") or "").strip()
            m_fac = str(ev.get("Faction") or "").strip()
            m_reward = ev.get("Reward")
            if m_title or m_fac or m_reward:
                m_parts = [f"Completed mission '{m_title}'" if m_title else "Completed a mission"]
                if m_fac:
                    m_parts.append(f"for {m_fac}")
                if m_reward is not None:
                    try:
                        r_val = int(m_reward)
                        if r_val > 0:
                            m_parts.append(f"payout {r_val:,} Cr")
                    except (TypeError, ValueError):
                        pass
                bits.append(", ".join(m_parts))
        elif ev_type_low == "missionaccepted":
            m_title = str(ev.get("LocalisedName") or ev.get("Name") or "").strip()
            m_fac = str(ev.get("Faction") or "").strip()
            m_target = str(ev.get("Target_Localised") or ev.get("Target") or "").strip()
            m_target_fac = str(ev.get("TargetFaction") or "").strip()
            m_site = str(ev.get("DestinationSettlement") or ev.get("DestinationStation") or "").strip()
            m_sys = str(ev.get("DestinationSystem") or "").strip()
            m_comm = str(ev.get("Commodity_Localised") or ev.get("Commodity") or "").strip()
            m_cnt = ev.get("Count")
            m_reward = ev.get("Reward")
            m_parts = [f"Accepted mission '{m_title}'" if m_title else "Accepted a new mission"]
            if m_fac:
                m_parts.append(f"for {m_fac}")
            if m_target and m_target.lower() not in m_title.lower():
                m_parts.append(f"target {m_target}")
            elif m_target_fac:
                m_parts.append(f"target faction {m_target_fac}")
            if m_cnt is not None and ev.get("PassengerCount") is None and m_comm:
                pass
            if ev.get("PassengerCount") is not None:
                try:
                    p_cnt = max(0, int(ev.get("PassengerCount") or 0))
                except (TypeError, ValueError):
                    p_cnt = 0
                p_type = str(ev.get("PassengerType") or "passengers").strip()
                p_wanted = bool(ev.get("PassengerWanted"))
                p_vips = bool(ev.get("PassengerVIPs"))
                p_status = (
                    "ILLEGAL/WANTED passenger (security scan triggers station fire — stealth needed!)"
                    if p_wanted
                    else "CLEAN passenger(s)"
                )
                p_tier = "VIP / High-Maintenance charter" if p_vips else "Bulk passenger charter"
                m_parts.append(f"{p_cnt}x {p_type} — {p_status}, {p_tier}")
            if m_comm:
                try:
                    c_int = int(m_cnt or 0)
                    m_parts.append(f"cargo {c_int}x {m_comm}" if c_int > 0 else f"cargo {m_comm}")
                except (TypeError, ValueError):
                    m_parts.append(f"cargo {m_comm}")
            if m_site and m_sys:
                m_parts.append(f"destination {m_site} ({m_sys})")
            elif m_site:
                m_parts.append(f"destination {m_site}")
            elif m_sys:
                m_parts.append(f"destination {m_sys}")
            if m_reward is not None:
                try:
                    r_val = int(m_reward)
                    if r_val > 0:
                        m_parts.append(f"payout {r_val:,} Cr")
                except (TypeError, ValueError):
                    pass
            bits.append(", ".join(m_parts))
        elif ev_type_low == "missionredirected":
            m_title = str(ev.get("LocalisedName") or ev.get("Name") or "").strip()
            new_stn = str(ev.get("NewDestinationStation") or "").strip()
            new_sys = str(ev.get("NewDestinationSystem") or "").strip()
            old_stn = str(ev.get("OldDestinationStation") or "").strip()
            old_sys = str(ev.get("OldDestinationSystem") or "").strip()
            head = f"Mission objective updated / redirected for '{m_title}'" if m_title else "Mission objective updated / redirected"
            if new_stn and new_sys:
                head += f" — now report to {new_stn} ({new_sys})"
            elif new_stn:
                head += f" — now report to {new_stn}"
            elif new_sys:
                head += f" — now report to {new_sys}"
            if old_stn:
                head += f" (was {old_stn})"
            elif old_sys and old_sys != new_sys:
                head += f" (was {old_sys})"
            bits.append(head)
        elif ev_type_low == "passengercommsupdate":
            p_kind = str(ev.get("kind") or "update").strip().lower()
            p_sender = str(ev.get("sender") or "Passenger").strip()
            p_msg = str(ev.get("message") or "").strip()[:140]
            p_cnt = int(ev.get("total_passengers") or 0)
            p_tags: List[str] = []
            if ev.get("has_wanted"):
                p_tags.append("ILLEGAL/WANTED")
            else:
                p_tags.append("CLEAN")
            if ev.get("has_high_maintenance"):
                p_tags.append("HIGH-MAINTENANCE VIP")
            elif ev.get("has_vips"):
                p_tags.append("VIP")
            kind_lbl = {
                "demand": "mid-flight demand",
                "complaint": "complaint/dissatisfaction",
                "scan_panic": "scan panic",
                "hostile_warning": "hostile pursuit warning",
                "beacon_update": "sightseeing beacon update",
            }.get(p_kind, "cabin message")
            bits.append(
                f"Passenger {kind_lbl} from {p_sender} ({p_cnt}x {'/'.join(p_tags)}): \"{p_msg}\""
            )
        if stn:
            bits.append(f"Port/Site={stn}")
            with self._lock:
                stn_key = f"{loc}:{stn}".lower()
                if stn_key not in self._visited_locations:
                    self._visited_locations.add(stn_key)
                    if str(event_type).lower() in ("docked", "approachsettlement", "touchdown"):
                        bits.append(f"First time arriving at '{stn}' this session")
        sec = str(ev.get("SystemSecurity_Localised") or ev.get("SystemSecurity") or "").strip()
        if sec and any(tok in sec.lower() for tok in ("criminal", "anarchy", "lawless")):
            bits.append("Dangerous Criminal Sector / unpoliced territory")
        if ev.get("TotalSale") is not None or isinstance(ev.get("_trade_summary"), dict):
            tsum = ev.get("_trade_summary") if isinstance(ev.get("_trade_summary"), dict) else None
            if tsum is not None:
                c_disp = str(tsum.get("commodity_display") or "Cargo")
                cnt = int(tsum.get("count") or 0)
                gross = int(tsum.get("total_sale") or 0)
                cost_b = int(tsum.get("cost_basis") or 0)
                net_p = int(tsum.get("net_profit") or 0)
                ppu = int(tsum.get("profit_per_unit") or 0)
                bm_tag = " on the Black Market" if tsum.get("black_market") else ""
                sess_net = int(tsum.get("session_net_profit") or net_p)
                if cost_b > 0:
                    profit_lbl = f"NET PROFIT={net_p:+,} Cr ({ppu:+,} Cr/t)" if net_p >= 0 else f"NET LOSS={net_p:,} Cr ({ppu:,} Cr/t)"
                    bits.append(
                        f"Sold {cnt}t of {c_disp}{bm_tag}: {profit_lbl} | Gross sale={gross:,} Cr | "
                        f"Purchase cost={cost_b:,} Cr | Session cumulative net profit={sess_net:+,} Cr "
                        f"(IMPORTANT: announce the NET PROFIT/LOSS after subtracting purchase cost, NOT the gross sale figure)"
                    )
                else:
                    bits.append(
                        f"Sold {cnt}t of {c_disp}{bm_tag} for {gross:,} Cr (zero recorded buy cost — mined/salvaged/untracked cargo)"
                    )
            else:
                gross = int(ev.get("TotalSale") or 0)
                cnt = int(ev.get("Count") or 0)
                avg_paid = float(ev.get("AvgPricePaid") or 0.0)
                c_raw = str(ev.get("Type_Localised") or ev.get("Type") or "Cargo").strip()
                c_disp = c_raw.replace("_", " ").title() if c_raw == c_raw.lower() else c_raw
                if avg_paid > 0 and cnt > 0:
                    cost_b = int(round(avg_paid * cnt))
                    net_p = gross - cost_b
                    ppu = int(round(net_p / cnt))
                    bits.append(
                        f"Sold {cnt}t of {c_disp}: NET PROFIT={net_p:+,} Cr ({ppu:+,} Cr/t) | "
                        f"Gross sale={gross:,} Cr | Purchase cost={cost_b:,} Cr "
                        f"(IMPORTANT: announce the NET PROFIT after subtracting purchase cost, NOT the gross sale figure)"
                    )
                else:
                    bits.append(f"Trade sale payout={gross:,} Cr ({cnt}t of {c_disp})")
        if str(event_type).lower() == "repairall" and ev.get("Cost"):
            bits.append(f"Ship repaired after minor hull/module damage (repair bill={ev.get('Cost')} credits — great moment to quip about auto-dock scraping the slot or a rough landing)")
        if str(event_type).lower() == "hulldamage" and ev.get("Health") is not None:
            try:
                hp = round(float(ev.get("Health")) * 100)
                bits.append(f"Hull integrity dropped to {hp}%")
            except Exception:
                pass
        if emergency_drop_reason == "star_exclusion":
            body_lbl = str(ev.get("Body") or st.get("star_system") or "the star").strip()
            bits.append(
                f"EMERGENCY DROP out of supercruise — hit star exclusion zone at {body_lbl}! "
                f"Rough, forced emergency stop (NOT a smooth drop); check heat and hull immediately"
            )
        elif emergency_drop_reason == "interdiction":
            bits.append(
                "FORCED DROP from FSD interdiction — tactical alert, combat/evasion drop (NOT a routine smooth drop)"
            )
        elif emergency_drop_reason == "hazard":
            bits.append(
                "EMERGENCY DROP out of supercruise under hull/heat stress — rough forced emergency stop (NOT a smooth drop)"
            )
        if str(event_type).lower() == "interdicted":
            interdictor = str(ev.get("Interdictor") or "hostile contact").strip()
            faction = str(ev.get("Faction") or "").strip()
            fac_part = f" ({faction})" if faction else ""
            if ev.get("Submitted"):
                bits.append(f"Commander submitted to FSD interdiction by {interdictor}{fac_part}")
            else:
                bits.append(f"FORCED EMERGENCY PULL OUT OF HYPERSPACE/SUPERCRUISE by FSD interdictor {interdictor}{fac_part} — battle stations!")
        if str(event_type).lower() == "escapeinterdiction":
            interdictor = str(ev.get("Interdictor") or "hostile contact").strip()
            bits.append(f"Evaded FSD interdiction from {interdictor} — back on vector")
        if str(event_type).lower() == "fighterdestroyed":
            bits.append(
                "Our deployed Ship-Launched Fighter (SLF) was just destroyed! "
                "(Note: our hired NPC pilot flies via telepresence from the mothership so she is unharmed — react to losing the fighter bay asset)"
            )
        if str(event_type).lower() == "launchfighter" and not ev.get("PlayerControlled", False):
            crew_n = str(st.get("crew_name") or "").strip()
            crew_part = f" ({crew_n})" if crew_n else ""
            if slf_redeployed_after_loss:
                bits.append(
                    f"Our hired NPC fighter pilot{crew_part} just redeployed in a fresh SLF after the previous fighter was destroyed — acknowledge her getting back into the fight"
                )
            else:
                bits.append(f"Our hired NPC fighter pilot{crew_part} just launched in our Ship-Launched Fighter")
        if ev_type_low == "underattack":
            ua_target = str(ev.get("Target") or "").strip().lower()
            if ua_target == "fighter":
                bits.append("Our deployed Ship-Launched Fighter is taking hostile fire")
            elif ua_target == "mothership":
                bits.append("Our mothership is taking hostile fire while we are flying the fighter")
            else:
                bits.append("Our ship is taking hostile fire")
        if ev_type_low == "shieldstate":
            if ev.get("ShieldsUp") is False:
                bits.append("Our shields just went offline!")
            elif ev.get("ShieldsUp") is True:
                bits.append("Our shields are back online")
        if ev_type_low == "bounty":
            b_ship = str(ev.get("Target_Localised") or ev.get("Target") or "").strip()
            b_reward = ev.get("TotalReward")
            if b_reward is None:
                b_reward = ev.get("Reward")
            if b_ship:
                b_msg = f"Hostile {b_ship} destroyed"
                try:
                    b_val = int(b_reward) if b_reward is not None else 0
                    if b_val > 0:
                        b_msg += f" (bounty {b_val:,} Cr)"
                except (TypeError, ValueError):
                    pass
                bits.append(b_msg)
        if ev_type_low in ("underattack", "hulldamage", "shieldstate", "heatwarning", "heatdamage", "fighterdestroyed"):
            own_parts: List[str] = []
            if "shields_up" in st and isinstance(st.get("shields_up"), bool):
                own_parts.append("shields online" if st["shields_up"] else "shields DOWN")
            hull_val = st.get("hull_health")
            if isinstance(hull_val, (int, float)) and not isinstance(hull_val, bool):
                own_parts.append(f"hull {round(float(hull_val) * 100)}%")
            if st.get("overheating"):
                own_parts.append("overheating")
            if own_parts:
                bits.append("Own ship: " + ", ".join(own_parts))
            t_ship = str(st.get("target_ship") or "").strip() if st.get("target_locked") else ""
            if t_ship:
                t_parts = [t_ship]
                t_pilot = str(st.get("target_pilot") or "").strip()
                t_rank = str(st.get("target_rank") or "").strip()
                t_legal = str(st.get("target_legal_status") or "").strip()
                t_sub = str(st.get("target_subsystem") or "").strip()
                t_sh = st.get("target_shield_pct")
                t_hu = st.get("target_hull_pct")
                if t_pilot:
                    t_parts.append(f"pilot={t_pilot}")
                if t_rank:
                    t_parts.append(f"rank={t_rank}")
                if isinstance(t_sh, (int, float)) and not isinstance(t_sh, bool):
                    t_parts.append(f"shields={round(float(t_sh))}%")
                if isinstance(t_hu, (int, float)) and not isinstance(t_hu, bool):
                    t_parts.append(f"hull={round(float(t_hu))}%")
                if t_legal:
                    t_parts.append(f"status={t_legal}")
                if t_sub:
                    t_parts.append(f"subsystem={t_sub}")
                bits.append("Currently locked target (sensors): " + ", ".join(t_parts))
                bits.append(
                    f"STRICT COMBAT GROUNDING: Sensors confirm our locked target is a {t_ship} "
                    "(incoming fire may be from this contact or another nearby hostile). "
                    "NEVER invent or guess a different ship class/model or specific enemy weapon types not listed in telemetry"
                )
            else:
                bits.append(
                    "STRICT COMBAT GROUNDING: No enemy ship model is confirmed on sensors — "
                    "refer only to 'hostile(s)' or 'incoming fire'; NEVER invent or guess a specific ship model "
                    "(e.g. Imperial Cutter, Python, Anaconda) or specific enemy weapon types"
                )
        if ev.get("Message_Localised") and ev.get("From"):
            bits.append(f"Incoming hail from {ev.get('From')}: {str(ev.get('Message_Localised'))[:90]}")
        return ", ".join(bits)

    def _is_engine_busy_for_proactive(self) -> bool:
        if not self.engine:
            return True
        if (
            getattr(self.engine, "is_speaking", False)
            or getattr(self.engine, "_is_speaking", False)
            or getattr(self.engine, "is_user_speaking", False)
            or getattr(self.engine, "_user_speaking", False)
            or getattr(self.engine, "is_tool_executing", False)
        ):
            return True
        tts_mgr = getattr(self.engine, "tts_manager", None)
        if tts_mgr is not None and hasattr(tts_mgr, "has_ambient_activity"):
            try:
                if tts_mgr.has_ambient_activity(recent_grace_sec=8.0):
                    return True
            except Exception:
                pass
        lock_fn = getattr(self.engine, "_get_tts_playback_lock", None)
        if callable(lock_fn):
            try:
                if lock_fn().locked():
                    return True
            except Exception:
                pass
        return False

    def _dispatch_or_defer_chat_prompt(self, game_id: str, prompt: str, ttl_sec: float = 15.0) -> bool:
        """
        Dispatches a post-spam-filter chat/scan prompt immediately when idle, or holds it in a
        single-slot deferred buffer (15s TTL) while Soleneth is speaking or running a tool so real
        NPC hails aren't silently dropped without ever piling up a stale queue.
        """
        if not self._is_engine_busy_for_proactive():
            return _dispatch_engine_proactive_prompt(self.engine, prompt)

        now = time.time()
        start_worker = False
        with self._lock:
            self._deferred_proactive = (now, float(ttl_sec), game_id, prompt)
            if not getattr(self, "_deferred_flush_active", False):
                self._deferred_flush_active = True
                start_worker = True

        if start_worker:
            def _flush_deferred():
                try:
                    while True:
                        time.sleep(1.0)
                        with self._lock:
                            pending = getattr(self, "_deferred_proactive", None)
                            if not pending:
                                self._deferred_flush_active = False
                                return
                            enq_ts, ttl, p_gid, p_prompt = pending
                            if (time.time() - enq_ts) > ttl:
                                self._deferred_proactive = None
                                self._deferred_flush_active = False
                                return
                        if not self.engine or not getattr(self.engine, "is_running", False):
                            with self._lock:
                                self._deferred_proactive = None
                                self._deferred_flush_active = False
                            return
                        if self._is_engine_busy_for_proactive():
                            continue
                        # Short settle pause after tool/speech completes
                        time.sleep(1.5)
                        with self._lock:
                            pending = getattr(self, "_deferred_proactive", None)
                            self._deferred_proactive = None
                            self._deferred_flush_active = False
                        if not pending:
                            return
                        enq_ts, ttl, p_gid, p_prompt = pending
                        if (time.time() - enq_ts) > ttl or self._is_engine_busy_for_proactive():
                            return
                        if self._is_suppressed_by_companion(p_gid):
                            return
                        _dispatch_engine_proactive_prompt(self.engine, p_prompt)
                        return
                except Exception:
                    with self._lock:
                        self._deferred_flush_active = False

            threading.Thread(target=_flush_deferred, daemon=True, name="DeferredChitChatFlush").start()
        return True

    def on_telemetry_event(
        self,
        game_id: str,
        event_type: str,
        raw_event: Optional[Dict[str, Any]] = None,
        state_snapshot: Optional[Dict[str, Any]] = None,
    ) -> bool:
        """Potentially emits an organic event-triggered chit-chat remark or filtered in-game chat relay."""
        ev_dict = raw_event if isinstance(raw_event, dict) else {}
        ev_raw_low = str(event_type or "").strip().lower()

        # Priority Route Trade-Stop Callout when docking on an active Cargo Vector or Shadow Run
        # (active trade-navigation guidance runs even when casual chitchat frequency is "off")
        if ev_raw_low == "docked":
            if (
                self.engine
                and getattr(self.engine, "is_running", False)
                and getattr(self.game_manager, "game_mode_enabled", False)
                and _is_game_process_actively_running(self.game_manager, game_id)
                and not self._is_suppressed_by_companion(game_id)
            ):
                route_callout = self._build_docked_trade_route_callout(game_id, ev_dict, state_snapshot)
                if route_callout is not None:
                    dedup_key, callout_prompt = route_callout
                    now = time.time()
                    should_fire = False
                    with self._lock:
                        prev_key, prev_ts = self._last_route_dock_callout.get(game_id, ("", 0.0))
                        if dedup_key != prev_key or (now - prev_ts) >= 20.0:
                            self._last_route_dock_callout[game_id] = (dedup_key, now)
                            self._last_chitchat_ts = now
                            should_fire = True
                    if should_fire:
                        return self._dispatch_or_defer_chat_prompt(game_id, callout_prompt, ttl_sec=20.0)
                    return False

        settings = self._get_settings(game_id)
        if settings["frequency"] == "off":
            return False

        # Dedicated In-Game Chat Window Channel Filtering (Local / System / NPC / Squadron / Player + Translate)
        if ev_raw_low == "interdicted":
            with self._lock:
                self._last_interdicted_ts[game_id] = time.time()
        elif ev_raw_low in ("hulldamage", "heatwarning", "heatdamage"):
            with self._lock:
                self._last_hazard_ts[game_id] = time.time()
        is_chat_ev = bool(
            ev_dict.get("Channel") is not None
            and (ev_dict.get("Message_Localised") or ev_dict.get("Message"))
        )
        if is_chat_ev:
            bucket = self._classify_chat_channel(str(ev_dict.get("Channel") or ""))
            if not settings.get(f"chat_{bucket}", False):
                return False
            if not self.engine or not getattr(self.engine, "is_running", False):
                return False
            if not getattr(self.game_manager, "game_mode_enabled", False):
                return False
            if not _is_game_process_actively_running(self.game_manager, game_id):
                return False
            if self._is_suppressed_by_companion(game_id):
                return False
            raw_msg_code = str(ev_dict.get("Message") or "").strip()
            msg_txt = str(ev_dict.get("Message_Localised") or raw_msg_code or "").strip()[:240]
            raw_sender = str(ev_dict.get("From_Localised") or ev_dict.get("From") or "").strip()
            if not msg_txt:
                return False

            # Filter out system/channel-join & station-protocol boilerplate that games log on the NPC channel
            # (prevents false callouts like "Someone entered the sector" or "Carrier left the no-fire zone").
            msg_low = msg_txt.lower()
            code_low = raw_msg_code.lower()
            if (
                code_low.startswith("$comms_entered:")
                or msg_low.startswith("entered channel:")
                or code_low.startswith("$station_docking_")
                or code_low.startswith("$dockingchatter_")
                or code_low.startswith("$dockingoffencecleared")
                or code_low.startswith("$station_nofirezone_")
                or "no fire zone entered" in msg_low
                or "no fire zone exited" in msg_low
                or "observe starport protocol" in msg_low
                or "observe station protocol" in msg_low
                or (not raw_sender and ("entered channel" in msg_low or "channel:" in msg_low))
            ):
                return False

            now = time.time()
            # Anti-spam dedup for NPC chatter templates (20 min cooldown per repeated template/line)
            if bucket == "npc":
                tpl_key = (code_low if code_low.startswith("$") else msg_low)[:100]
                with self._lock:
                    seen_map = getattr(self, "_recent_npc_templates", None)
                    if seen_map is None:
                        seen_map = {}
                        self._recent_npc_templates = seen_map
                    last_tpl_ts = seen_map.get(tpl_key, 0.0)
                    if (now - last_tpl_ts) < 1200.0:
                        return False
                    seen_map[tpl_key] = now
                    if len(seen_map) > 120:
                        # Prune oldest entries
                        for k_old in sorted(seen_map, key=seen_map.get)[:40]:
                            seen_map.pop(k_old, None)

            st = dict(state_snapshot or {})
            adapter = getattr(self.game_manager, "active_telemetry_adapter", None) if self.game_manager else None
            tdir = getattr(adapter, "telemetry_dir", None) if adapter is not None else None
            if tdir and not st.get("_local_market_path"):
                mpath = os.path.join(str(tdir), "Market.json")
                if os.path.isfile(mpath):
                    st["_local_market_path"] = mpath
            if not st and self.game_manager and getattr(self.game_manager, "active_telemetry_adapter", None):
                try:
                    st = self.game_manager.active_telemetry_adapter.get_live_state() or {}
                except Exception:
                    st = {}
            cargo_info = self._resolve_cargo_context(game_id, st) if bucket == "npc" else None
            npc_ext_ctx = self._get_extension_chitchat_context(game_id, st, event_type=event_type) if bucket == "npc" else None
            npc_suppress_cargo = bool(npc_ext_ctx and npc_ext_ctx.get("suppress_cargo_grounding"))

            if bucket == "npc" and self._is_routine_security_scan_chatter(code_low, msg_low, raw_sender.lower()):
                if isinstance(cargo_info, dict) and not cargo_info.get("has_notable_cargo"):
                    return False
                scan_cooldown = 180.0 if isinstance(cargo_info, dict) else 600.0
                with self._lock:
                    last_scan_ts = float(getattr(self, "_last_security_scan_chatter_ts", 0.0) or 0.0)
                    if (now - last_scan_ts) < scan_cooldown:
                        return False
                    self._last_security_scan_chatter_ts = now

            # Short 4s anti-burst gate for live Player/Squadron chat; 60s for NPC commentary, 25s for System/Local
            min_gap = 4.0 if bucket in ("player", "squadron") else (60.0 if bucket == "npc" else 25.0)
            with self._lock:
                if (now - self._last_chat_relay_ts) < min_gap:
                    return False
                self._last_chat_relay_ts = now
            sender = raw_sender or "Comms"
            translate_rule = (
                " If the message is in a foreign (non-English) language, translate it naturally into English "
                "(e.g., \"[Sender] just said, '<English translation>'\")."
                if settings.get("chat_translate", True)
                else ""
            )
            if bucket == "npc":
                # Attach live cargo/inventory facts only when relevant or notable, using commentary-filtered items
                cargo_related = self._is_cargo_related_npc_chatter(code_low, msg_low, raw_sender.lower())
                cargo_note = ""
                c_items = st.get("cargo_items") or st.get("cargo_manifest")
                c_count = st.get("cargo_count") if st.get("cargo_count") is not None else st.get("cargo_used")
                c_cap = st.get("cargo_capacity")
                if c_cap is None and self.game_manager and getattr(self.game_manager, "active_telemetry_adapter", None):
                    try:
                        c_cap = (self.game_manager.active_telemetry_adapter.get_state() or {}).get("cargo_capacity")
                    except Exception:
                        c_cap = None
                try:
                    cap_part = f" / {int(c_cap)}t capacity" if c_cap is not None and int(c_cap) > 0 else ""
                except (TypeError, ValueError):
                    cap_part = ""

                if npc_suppress_cargo:
                    cargo_note = " (Active combat / weapons hot — do NOT mention cargo hold, goods, or empty cargo bay.)"
                elif isinstance(cargo_info, dict):
                    if cargo_info.get("suppress_cargo_commentary"):
                        if cargo_related:
                            cargo_note = (
                                " Live cargo hold: no commercial or tradeable cargo onboard "
                                "(effectively empty for trade/piracy — do NOT invent cargo)."
                            )
                    elif cargo_info.get("commentary_items"):
                        if cargo_related or cargo_info.get("has_notable_cargo"):
                            c_list = cargo_info["commentary_items"]
                            top_items = ", ".join(
                                f"{it.get('name', '?')} x{it.get('count', 0)}"
                                for it in c_list[:6]
                                if isinstance(it, dict) and int(it.get("count") or 0) > 0
                            )
                            c_tons = cargo_info.get("commentary_tons")
                            if top_items:
                                cargo_note = f" Live cargo manifest ({c_tons or 'loaded'}t{cap_part}): {top_items}."
                            if cargo_info.get("prompt_guidance"):
                                cargo_note += f" {cargo_info['prompt_guidance']}"
                    elif cargo_related:
                        total_i = int(cargo_info.get("total_tons") or 0)
                        cargo_note = (
                            f" Live cargo hold: {total_i}t onboard{cap_part}."
                            if total_i > 0
                            else f" Live cargo hold: completely empty (0t{cap_part})."
                        )
                        if cargo_info.get("prompt_guidance"):
                            cargo_note += f" {cargo_info['prompt_guidance']}"
                elif cargo_related:
                    if isinstance(c_items, list) and c_items:
                        top_items = ", ".join(
                            f"{it.get('name', '?')} x{it.get('count', 0)}"
                            for it in c_items[:6]
                            if isinstance(it, dict) and int(it.get("count") or 0) > 0
                        )
                        if top_items:
                            cargo_note = f" Live cargo manifest ({c_count or 'loaded'}t{cap_part}): {top_items}."
                    elif isinstance(c_items, dict) and c_items:
                        top_items = ", ".join(f"{k} x{v}" for k, v in list(c_items.items())[:6])
                        cargo_note = f" Live cargo manifest ({c_count or 'loaded'}t{cap_part}): {top_items}."
                    elif c_count is not None:
                        cargo_note = (
                            f" Live cargo hold: {int(c_count)}t onboard{cap_part}."
                            if int(c_count) > 0
                            else f" Live cargo hold: completely empty (0t{cap_part})."
                        )

                accuracy_rule = (
                    " STRICT ACCURACY: If you mention cargo, tonnage, or ship state, use ONLY the exact numbers in the Live cargo manifest/hold above "
                    "(NEVER invent a cargo capacity or tonnage, and NEVER say the hold is empty if cargo is onboard)."
                    if cargo_note
                    else ""
                )
                chat_prompt = (
                    f"[IN-GAME CHAT RELAY — NPC CHATTER] "
                    f"Background NPC ({sender}) just broadcast: \"{msg_txt}\".{cargo_note} "
                    f"Do NOT read their message verbatim! Instead, react with a quick, witty 1-sentence in-character "
                    f"co-pilot comment or eye-roll riffing on what they said (e.g. mocking a cruise liner bragging about "
                    f"being in the top 1%, or reacting casually to station traffic)."
                    f"{accuracy_rule}"
                )
            else:
                chat_prompt = (
                    f"[IN-GAME CHAT RELAY — {bucket.upper()} CHANNEL] "
                    f"Sender: {sender} | Raw message: \"{msg_txt}\". "
                    f"Briefly and naturally relay/summarize what {sender} said in the {bucket} chat to the player in 1 short sentence."
                    f"{translate_rule}"
                )
            return self._dispatch_or_defer_chat_prompt(game_id, chat_prompt, ttl_sec=15.0)

        # Dedicated Target / Ship Scan Commentary (e.g. ShipTargeted ScanStage >= 3 or generic target_scan events)
        ev_low = str(event_type or "").strip().lower()
        is_target_scan = bool(
            ev_low in ("shiptargeted", "shiptargetted", "target_scan", "ship_scan")
            or (ev_dict.get("TargetLocked") is True and ev_dict.get("ScanStage") is not None)
        )
        if is_target_scan:
            if not settings.get("ship_scan", False):
                return False
            if ev_dict.get("TargetLocked") is False:
                return False
            # Wait for full scan completion (ScanStage >= 3) when scan stages are reported
            scan_stage = ev_dict.get("ScanStage")
            if scan_stage is not None:
                try:
                    if int(scan_stage) < 3:
                        return False
                except Exception:
                    return False
            if not self.engine or not getattr(self.engine, "is_running", False):
                return False
            if not getattr(self.game_manager, "game_mode_enabled", False):
                return False
            if not _is_game_process_actively_running(self.game_manager, game_id):
                return False
            if self._is_suppressed_by_companion(game_id):
                return False

            pilot_raw = str(ev_dict.get("PilotName") or "").strip()
            pilot_loc = str(ev_dict.get("PilotName_Localised") or "").strip()
            pilot = pilot_loc or pilot_raw
            ship = str(ev_dict.get("Ship_Localised") or ev_dict.get("Ship") or "").strip()
            raw_ship_code = str(ev_dict.get("Ship") or "").strip().lower()
            if not pilot and not ship:
                return False
            if pilot.startswith("$") and pilot_loc:
                pilot = pilot_loc

            is_player, target_cmdr_name = _parse_cmdr_target(pilot_loc, pilot_raw)
            rank = str(ev_dict.get("PilotRank") or "").strip()
            legal = str(ev_dict.get("LegalStatus") or "").strip()
            bounty = ev_dict.get("Bounty")
            faction = str(ev_dict.get("Faction") or "").strip()
            power = str(ev_dict.get("Power") or "").strip()
            shield = ev_dict.get("ShieldHealth")
            hull = ev_dict.get("HullHealth")

            # Merge live adapter state for crew, commander identity, and vehicle context
            merged_state = dict(state_snapshot or {})
            adapter = getattr(self.game_manager, "active_telemetry_adapter", None) if self.game_manager else None
            if adapter is not None and hasattr(adapter, "get_state"):
                try:
                    ad_st = adapter.get_state() or {}
                    for k_fb in (
                        "crew_name",
                        "slf_deployed",
                        "slf_player_controlled",
                        "commander_name",
                        "in_srv",
                        "in_fighter",
                        "on_foot",
                        "in_main_ship",
                        "ship_type",
                        "ship_display_name",
                        "ship_name",
                        "srv_type",
                    ):
                        if k_fb not in merged_state or not merged_state.get(k_fb):
                            if k_fb in ad_st:
                                merged_state[k_fb] = ad_st[k_fb]
                except Exception:
                    pass

            prof_obj = self.game_manager.get_profile(game_id) if (self.game_manager and game_id) else {}
            own_cmdr_name = _normalize_commander_name(merged_state.get("commander_name"))
            if not own_cmdr_name:
                radio = getattr(self.game_manager, "ambient_radio", None) if self.game_manager else None
                if radio is not None and hasattr(radio, "_get_ctx"):
                    try:
                        own_cmdr_name = _normalize_commander_name((radio._get_ctx(game_id) or {}).get("commander_name"))
                    except Exception:
                        pass
            if not own_cmdr_name and isinstance(prof_obj, dict):
                own_cmdr_name = _normalize_commander_name(prof_obj.get("commander_name"))

            known_npcs: List[str] = []
            try:
                from core.game_macro_runner import _extract_profile_npc_names
                known_npcs = _extract_profile_npc_names(prof_obj or {}, merged_state)
            except Exception:
                known_npcs = []
            npc_crew_display_name = (
                str(merged_state.get("crew_name") or "").strip()
                or (str(known_npcs[0]).strip() if known_npcs else "")
            )

            is_slf_target = _is_slf_ship(raw_ship_code, ship)
            is_own_cmdr_target = bool(
                is_player
                and own_cmdr_name
                and target_cmdr_name
                and own_cmdr_name.lower() == target_cmdr_name.lower()
            )
            is_own_ship = bool(is_own_cmdr_target and not is_slf_target)
            is_own_crew = bool(is_own_cmdr_target and is_slf_target)

            if not is_own_crew and pilot and not is_player:
                pilot_low = pilot.lower()
                pilot_tokens = {t.strip(".,!?;:\"'()") for t in pilot_low.split() if len(t.strip(".,!?;:\"'()")) >= 3}
                for npc_tok in known_npcs:
                    nl = str(npc_tok or "").strip().lower()
                    if not nl:
                        continue
                    if nl == pilot_low or (len(nl) >= 4 and (nl in pilot_low or nl in pilot_tokens)):
                        is_own_crew = True
                        break

            # Heuristic fallback: if our NPC SLF is deployed and we target a Clean allied SLF with no bounty
            if not is_own_crew and not is_player and merged_state.get("slf_deployed") and not merged_state.get("slf_player_controlled"):
                if is_slf_target and (not legal or legal.lower() == "clean") and not bounty:
                    is_own_crew = True

            now = time.time()
            # Normalize by pilot name (fallback to ship) so cycling back onto "Bob Jones" never repeats this session;
            # include ship class for generic CZ/military/authority role labels so distinct ship classes still get called out.
            norm_pilot = re.sub(r"\s+", " ", pilot.lower()).strip() if pilot else ""
            generic_role_labels = {
                "imperial navy vessel",
                "federal navy ship",
                "alliance defence force",
                "system defence force",
                "system authority vessel",
                "internal security service",
                "allied police forces",
                "federal security service",
            }
            generic_role_prefixes = ("spec ops", "warzone ", "combat ", "patrol ")
            is_generic_role = bool(
                norm_pilot
                and (norm_pilot in generic_role_labels or norm_pilot.startswith(generic_role_prefixes))
            )
            if is_generic_role:
                target_key = f"{norm_pilot}|{ship.lower()}" if ship else norm_pilot
            else:
                target_key = norm_pilot or f"ship:{ship.lower()}"

            with self._lock:
                scan_log = self._load_session_scan_log(game_id)
                scanned_targets = scan_log["scanned_targets"]

                if is_own_ship:
                    # Single playful crew nod per session when targeting our own mothership
                    if scan_log.get("own_ship_nod_done"):
                        return False
                    scan_log["own_ship_nod_done"] = True
                    scanned_targets[f"own_ship:{target_key}"] = now
                    self._save_session_scan_log(game_id, scan_log)
                    self._last_ship_scan_ts = now
                elif is_own_crew:
                    # Single friendly nod per session for our own SLF pilot; silent on all repeat scans
                    if scan_log.get("own_crew_nod_done"):
                        return False
                    scan_log["own_crew_nod_done"] = True
                    scanned_targets[f"own_crew:{target_key}"] = now
                    self._save_session_scan_log(game_id, scan_log)
                    self._last_ship_scan_ts = now
                else:
                    if target_key in scanned_targets:
                        return False
                    last_scan_ts = getattr(self, "_last_ship_scan_ts", 0.0)
                    if (now - last_scan_ts) < 25.0:
                        return False
                    scanned_targets[target_key] = now
                    self._save_session_scan_log(game_id, scan_log)
                    self._last_ship_scan_ts = now

            if is_own_ship:
                facts = [
                    f"Relation=OUR OWN MOTHERSHIP (belongs to Commander {own_cmdr_name} — NOT another commander or stranger)"
                ]
                if ship:
                    facts.append(f"Ship={ship}")
                if shield is not None:
                    try:
                        s_pct = round(float(shield))
                        facts.append("Shields=NONE (0%, shieldless!)" if s_pct <= 0 else f"Shields={s_pct}%")
                    except Exception:
                        pass
                if hull is not None:
                    try:
                        facts.append(f"Hull={round(float(hull))}%")
                    except Exception:
                        pass

                vehicle_label = _resolve_current_vehicle_label(merged_state)
                if vehicle_label == "on foot":
                    vehicle_clause = " while the Commander is out on foot"
                elif vehicle_label:
                    vehicle_clause = f" while the Commander is out in {vehicle_label}"
                else:
                    vehicle_clause = ""
                play_vehicle = vehicle_label if (vehicle_label and vehicle_label != "on foot") else "the rover"
                scan_prompt = (
                    f"[IN-GAME TARGET SCAN — OWN MOTHERSHIP] "
                    f"The Commander just targeted our OWN ship ({ship or 'our ship'}){vehicle_clause}: {', '.join(facts)}. "
                    f"CRITICAL: This is OUR OWN ship belonging to the Commander — NEVER comment that it belongs to another commander or treat it as an outside contact! "
                    f"Give ONE warm, playful 1-sentence in-character crew check-in from aboard our ship "
                    f"(e.g., letting them know we're keeping the coffee hot for when they get back, telling them to let us know when they're done playing in {play_vehicle}, "
                    f"or joking about keeping the helm warm — vary it naturally)."
                )
            elif is_own_crew:
                crew_label = npc_crew_display_name or (pilot if (pilot and not is_player) else "our hired NPC fighter pilot")
                facts = [
                    f"Pilot={crew_label}",
                    "Relation=OUR OWN HIRED NPC CREW / DEPLOYED FIGHTER PILOT (friendly wingman — NOT another Commander, enemy, or stranger)",
                ]
                if ship:
                    facts.append(f"Ship={ship}")
                if shield is not None:
                    try:
                        s_pct = round(float(shield))
                        facts.append("Shields=NONE (0%, shieldless!)" if s_pct <= 0 else f"Shields={s_pct}%")
                    except Exception:
                        pass
                if hull is not None:
                    try:
                        facts.append(f"Hull={round(float(hull))}%")
                    except Exception:
                        pass
                pilot_ref = f" ({npc_crew_display_name})" if npc_crew_display_name else ""
                scan_prompt = (
                    f"[IN-GAME TARGET SCAN — OWN SLF PILOT] "
                    f"Sensors just scanned our OWN deployed hired NPC fighter pilot{pilot_ref}: {', '.join(facts)}. "
                    f"CRITICAL: This is OUR OWN hired NPC crewmate flying our deployed fighter — NEVER treat her as another Commander, an Elite Powerplay contact, or an enemy! "
                    f"Give her ONE brief, friendly 1-sentence nod as our friendly crewmate/SLF wingman "
                    f"(e.g., checking her shields/hull, greeting {npc_crew_display_name or 'her'} by name, or wishing her good hunting)."
                )
            else:
                facts = []
                if pilot:
                    facts.append(f"Pilot={'Human player ' + pilot if is_player else pilot}")
                if ship:
                    facts.append(f"Ship={ship}")
                if rank:
                    facts.append(f"Rank={rank}")
                if legal:
                    facts.append(f"Status={legal}")
                if bounty:
                    try:
                        facts.append(f"Bounty={int(bounty):,} cr")
                    except Exception:
                        facts.append(f"Bounty={bounty}")
                if shield is not None:
                    try:
                        s_pct = round(float(shield))
                        facts.append("Shields=NONE (0%, shieldless!)" if s_pct <= 0 else f"Shields={s_pct}%")
                    except Exception:
                        pass
                if hull is not None:
                    try:
                        facts.append(f"Hull={round(float(hull))}%")
                    except Exception:
                        pass
                if faction:
                    facts.append(f"Faction={faction}")
                if power:
                    facts.append(f"Power={power}")

                scan_prompt = (
                    f"[IN-GAME TARGET SCAN] "
                    f"Sensors just completed a full scan on target: {', '.join(facts)}. "
                    f"Make a quick, natural 1-sentence in-character co-pilot observation about this contact "
                    f"(e.g., remarking on a funny/notable pilot name, Wanted status/bounty, flying shieldless or damaged, "
                    f"ship class, or spotting another human Commander). Keep it punchy and conversational — do not list every field robotically."
                )
            return self._dispatch_or_defer_chat_prompt(game_id, scan_prompt, ttl_sec=15.0)

        # Dedicated SLF Destroyed & Post-Loss Redeployment Awareness
        is_slf_destroyed_ev = (ev_low == "fighterdestroyed")
        is_npc_slf_launch_ev = (ev_low == "launchfighter" and not bool(ev_dict.get("PlayerControlled", False)))
        slf_redeployed_after_loss = False
        is_priority_slf_event = False

        if is_slf_destroyed_ev:
            with self._lock:
                self._slf_destroyed_map[game_id] = True
                last_slf_ts = self._last_slf_notice_ts.get(f"{game_id}:destroyed", 0.0)
                if (time.time() - last_slf_ts) >= 5.0:
                    self._last_slf_notice_ts[f"{game_id}:destroyed"] = time.time()
                    is_priority_slf_event = True
        elif is_npc_slf_launch_ev:
            with self._lock:
                if self._slf_destroyed_map.get(game_id):
                    self._slf_destroyed_map[game_id] = False
                    slf_redeployed_after_loss = True
                    last_redep_ts = self._last_slf_notice_ts.get(f"{game_id}:redeploy", 0.0)
                    if (time.time() - last_redep_ts) >= 5.0:
                        self._last_slf_notice_ts[f"{game_id}:redeploy"] = time.time()
                        is_priority_slf_event = True

        ext_route = self._resolve_extension_chatter_routing(game_id, event_type, ev_dict, state_snapshot)
        if ext_route == "suppress":
            return False
        is_force_crew = ext_route == "force_crew"

        # Brief anti-spam Crew quip gating for MissionAccepted / MissionRedirected / PassengerCommsUpdate
        is_priority_mission_event = False
        is_mission_quip_ev = ev_low in ("missionaccepted", "missionredirected", "passengercommsupdate")
        if is_mission_quip_ev:
            if (state_snapshot or {}).get("in_menu_or_loading"):
                return False
            now_m = time.time()
            with self._lock:
                if ev_low == "missionaccepted":
                    if (now_m - self._last_mission_accept_quip_ts.get(game_id, 0.0)) < 45.0:
                        return False
                    if (now_m - self._last_chitchat_ts) < 8.0:
                        return False
                elif ev_low == "passengercommsupdate":
                    if (now_m - self._last_passenger_comms_quip_ts.get(game_id, 0.0)) < 45.0:
                        return False
                    if (now_m - self._last_chitchat_ts) < 8.0:
                        return False
                else:
                    if (now_m - self._last_mission_redirect_quip_ts.get(game_id, 0.0)) < 20.0:
                        return False
                    if (now_m - self._last_chitchat_ts) < 5.0:
                        return False
            is_priority_mission_event = True

        is_priority_event = is_priority_slf_event or is_force_crew or is_priority_mission_event

        if is_priority_event:
            if (
                not self.engine
                or not getattr(self.engine, "is_running", False)
                or not getattr(self.game_manager, "game_mode_enabled", False)
                or not _is_game_process_actively_running(self.game_manager, game_id)
                or self._is_suppressed_by_companion(game_id)
            ):
                return False
            if is_priority_mission_event:
                now_m_ok = time.time()
                with self._lock:
                    if ev_low == "missionaccepted":
                        self._last_mission_accept_quip_ts[game_id] = now_m_ok
                    elif ev_low == "passengercommsupdate":
                        self._last_passenger_comms_quip_ts[game_id] = now_m_ok
                    else:
                        self._last_mission_redirect_quip_ts[game_id] = now_m_ok
        else:
            if not self._can_chitchat_now(game_id, settings):
                return False

        # Check module's declarative chitchat_events list (if defined)
        allowed_events = None
        try:
            from core.game_modules import get_module_for_game
            mod = get_module_for_game(game_id, profile=self.game_manager.get_profile(game_id))
            if isinstance(mod, dict) and isinstance(mod.get("chitchat_events"), list) and mod["chitchat_events"]:
                allowed_events = {str(e).lower() for e in mod["chitchat_events"]}
        except Exception:
            pass
        if not is_priority_event and allowed_events is not None and str(event_type).lower() not in allowed_events:
            return False

        cfg = self.FREQUENCY_PROFILES[settings["frequency"]]
        if not is_priority_event and random.random() > cfg["event_prob"]:
            return False

        ev_low_banter = str(event_type or "").lower()
        is_emerg_drop, emerg_reason = self._detect_emergency_drop(
            game_id,
            event_type,
            raw_event,
            state_snapshot,
        )
        is_combat_or_urgent_ev = is_emerg_drop or ev_low_banter in (
            "underattack", "interdicted", "shieldstate", "hulldamage", "heatwarning", "heatdamage",
            "fighterdestroyed", "died", "escapeinterdiction", "bounty", "repairall",
        )
        is_direct_event_callout = is_combat_or_urgent_ev or is_force_crew or ev_low_banter in (
            "marketsell", "missionaccepted", "missionredirected", "missioncompleted", "passengercommsupdate",
            "codexentry", "fssallbodiesfound", "saascancomplete", "scanorganic", "docked", "undocked",
        )
        # On direct outcome events (combat, emergencies, trade sales, major scans), keep banter directly about the event.
        # On routine travel events, rotate cleanly across Jokes, Facts/Lore, and Relevant Info.
        ext_ctx = self._get_extension_chitchat_context(game_id, state_snapshot or {}, event_type=event_type)
        ctx_mode = str((ext_ctx or {}).get("context_mode") or "").strip()
        angle, theme_seed = (
            ("banter" if not is_combat_or_urgent_ev else "scenic_observation", "")
            if is_direct_event_callout
            else self._pick_idle_banter_angle(settings, game_id=game_id, allow_scenic=True, context_mode=ctx_mode)
        )

        with self._lock:
            self._last_chitchat_ts = time.time()
            self._session_chitchat_count += 1
            self._roll_timers_locked(settings["frequency"])
            self._recent_topics.append(f"{event_type}:{angle}")
            if len(self._recent_topics) > 60:
                self._recent_topics = self._recent_topics[-60:]
        if self.game_manager and hasattr(self.game_manager, "record_ambient_chatter_activity"):
            try:
                self.game_manager.record_ambient_chatter_activity(game_id, source="crew")
            except Exception:
                pass

        def _run_bg():
            nonlocal angle, theme_seed
            news_item = None
            web_item = None
            if angle == "game_news":
                news_item = self._fetch_game_news_item(game_id)
                if not news_item:
                    angle = "goal_checkin"
                    theme_seed = ""
            elif angle == "web_discovery":
                web_item = self._fetch_web_discovery_item(game_id, settings)
                if not web_item:
                    angle = "fact"
                    with self._lock:
                        domain = self._FREE_ROAM_DOMAINS[self._free_roam_idx % len(self._FREE_ROAM_DOMAINS)]
                        self._free_roam_idx += 1
                    theme_seed = f"[FREE-ROAM] {domain}"
            ctx_note = self._enrich_event_context(
                event_type,
                raw_event,
                state_snapshot,
                slf_redeployed_after_loss=slf_redeployed_after_loss,
                emergency_drop_reason=emerg_reason,
            )
            with self._lock:
                self._pending_history_tag = (game_id, angle, time.time())
            if angle == "game_news" and news_item and hasattr(self.game_manager, "record_chitchat_history"):
                self.game_manager.record_chitchat_history(game_id, f"game_news: {news_item['title'][:120]}")
            elif angle == "web_discovery" and web_item and hasattr(self.game_manager, "record_chitchat_history"):
                self.game_manager.record_chitchat_history(game_id, f"web_discovery: {web_item['headline'][:120]}")
            prompt = self._build_chitchat_prompt(
                game_id,
                ctx_note,
                settings,
                screen_note="",
                urgent=bool(is_emerg_drop),
                banter_angle=angle,
                theme_seed=theme_seed,
                event_type=event_type,
                state_snapshot=state_snapshot,
                peek_mood="combat" if is_combat_or_urgent_ev else "calm",
                news_item=news_item,
                web_item=web_item,
                ext_ctx=ext_ctx,
            )
            if is_priority_event:
                self._dispatch_or_defer_chat_prompt(game_id, prompt, ttl_sec=15.0)
            else:
                _dispatch_engine_proactive_prompt(self.engine, prompt)

        threading.Thread(target=_run_bg, daemon=True, name="ChitChatEventWorker").start()
        return True

    def _consume_fresh_copilot_discovery(
        self,
        prof: Dict[str, Any],
        max_age_sec: float = 300.0,
    ) -> str:
        """Returns the latest copilot_log summary at most once, and only if within max_age_sec."""
        log_entries = prof.get("copilot_log") or []
        if not log_entries or not isinstance(log_entries[-1], dict):
            return ""
        latest = log_entries[-1]
        summary = str(latest.get("summary") or "").strip()[:140]
        if not summary:
            return ""
        ts = latest.get("timestamp")
        if ts is not None:
            try:
                if (time.time() - float(ts)) > max_age_sec:
                    return ""
            except (TypeError, ValueError):
                pass
        entry_key = str(latest.get("id") or summary).strip()
        with self._lock:
            if entry_key == getattr(self, "_last_mentioned_copilot_log_id", ""):
                return ""
            self._last_mentioned_copilot_log_id = entry_key
        return summary

    def _idle_loop(self) -> None:
        while self._running:
            time.sleep(15.0)
            if not self._running or not self.game_manager:
                continue
            active_id = self.game_manager.data.get("active_profile", "")
            if not active_id:
                continue
            settings = self._get_settings(active_id)
            if not self._can_chitchat_now(active_id, settings):
                continue

            adapter = getattr(self.game_manager, "active_telemetry_adapter", None)

            # Idle topic cadence (Jokes, Lore/Facts, Relevant Info) runs on its own timer so frequent
            # jump/scan telemetry events never starve it; only require a brief 30s breathing gap after recent speech.
            with self._lock:
                if self._active_freq_rolled != settings["frequency"] or self._next_idle_sec <= 0:
                    self._roll_timers_locked(settings["frequency"])
                idle_target = self._next_idle_sec
                last_idle = self._last_idle_topic_ts
                last_spoken = self._last_chitchat_ts

            now_ts = time.time()
            if (now_ts - last_idle) < idle_target:
                continue
            if last_spoken > 0 and (now_ts - last_spoken) < 30.0:
                continue

            prof = self.game_manager.get_profile(active_id) or {}
            st = adapter.get_state() if (adapter and hasattr(adapter, "get_state")) else {}
            ext_ctx = self._get_extension_chitchat_context(active_id, st)
            ctx_mode = str((ext_ctx or {}).get("context_mode") or "").strip()

            angle, theme_seed = self._pick_idle_banter_angle(
                settings,
                game_id=active_id,
                allow_scenic=True,
                context_mode=ctx_mode,
            )
            news_item = None
            web_item = None
            if angle == "game_news":
                news_item = self._fetch_game_news_item(active_id)
                if not news_item:
                    angle = "goal_checkin"
                    theme_seed = ""
            elif angle == "web_discovery":
                web_item = self._fetch_web_discovery_item(active_id, settings)
                if not web_item:
                    angle = "fact"
                    with self._lock:
                        domain = self._FREE_ROAM_DOMAINS[self._free_roam_idx % len(self._FREE_ROAM_DOMAINS)]
                        self._free_roam_idx += 1
                    theme_seed = f"[FREE-ROAM] {domain}"
            with self._lock:
                now_fire = time.time()
                self._last_idle_topic_ts = now_fire
                self._last_chitchat_ts = now_fire
                self._session_chitchat_count += 1
                self._roll_timers_locked(settings["frequency"])
                self._pending_history_tag = (active_id, angle, now_fire)
            if self.game_manager and hasattr(self.game_manager, "record_ambient_chatter_activity"):
                try:
                    self.game_manager.record_ambient_chatter_activity(active_id, source="crew")
                except Exception:
                    pass

            loc = st.get("star_system") or st.get("zone") or st.get("region") or prof.get("display_name") or "current area"
            stn = str(st.get("station") or "").strip()
            body = str(st.get("body") or "").strip()
            locked_dest = self._resolve_locked_destination(st)
            if ext_ctx and ext_ctx.get("phase_override"):
                phase_ctx = str(ext_ctx["phase_override"]).strip()
            elif st.get("docked") and stn:
                phase_ctx = f"Docked at {stn} in {loc}"
            elif st.get("landed") and body:
                phase_ctx = f"Landed on {body} in {loc}"
            elif st.get("supercruise"):
                phase_ctx = (
                    f"Cruising through supercruise in {loc} toward locked destination {locked_dest}"
                    if locked_dest
                    else f"Cruising through supercruise in {loc}"
                )
            elif stn:
                phase_ctx = f"In normal space near {stn} in {loc}"
                if locked_dest and stn.lower() != locked_dest.lower():
                    phase_ctx += f" (locked destination: {locked_dest})"
            else:
                phase_ctx = f"Operating in {loc}"
                if locked_dest:
                    phase_ctx += f" (locked destination: {locked_dest})"

            suppress_ship_ctx = bool(ext_ctx and ext_ctx.get("suppress_ship_status_context"))
            suppress_cargo_ctx = bool(ext_ctx and ext_ctx.get("suppress_cargo_grounding"))
            is_standalone_topic = angle in ("fact", "joke", "pop_culture", "game_news", "web_discovery")
            ctx_parts = [phase_ctx]
            if settings.get("topic_relevant", True) and not is_standalone_topic:
                goals = str(prof.get("scratchpad_raw") or "").strip()[:160]
                recent_log = self._consume_fresh_copilot_discovery(prof)
                active_ev_summary = str(st.get("active_events_summary") or "").strip()
                if not suppress_ship_ctx and not suppress_cargo_ctx:
                    idle_cargo_info = self._resolve_cargo_context(active_id, st)
                    if isinstance(idle_cargo_info, dict):
                        if idle_cargo_info.get("suppress_cargo_commentary"):
                            pass
                        elif idle_cargo_info.get("commentary_items"):
                            cargo_items = [
                                f"{it.get('name')} x{it.get('count')}"
                                for it in (idle_cargo_info.get("commentary_items") or [])[:5]
                                if isinstance(it, dict) and it.get("name") and int(it.get("count") or 0) > 0
                            ]
                            if cargo_items:
                                ctx_parts.append(f"Cargo hold: {', '.join(cargo_items)}")
                        elif int(idle_cargo_info.get("total_tons") or 0) == 0:
                            c_cap = st.get("cargo_capacity")
                            cap_str = ""
                            if c_cap is not None and not isinstance(c_cap, bool):
                                try:
                                    if int(c_cap) > 0:
                                        cap_str = f" / {int(c_cap)}t"
                                except (TypeError, ValueError):
                                    pass
                            ctx_parts.append(f"Cargo hold: Empty (0{cap_str or 't'})")
                    else:
                        cargo_items = [
                            f"{it.get('name')} x{it.get('count')}"
                            for it in (st.get("cargo_items") or [])[:5]
                            if isinstance(it, dict) and it.get("name") and int(it.get("count") or 0) > 0
                        ]
                        if cargo_items:
                            ctx_parts.append(f"Cargo hold: {', '.join(cargo_items)}")
                        elif st.get("cargo_count") is not None and int(st.get("cargo_count") or 0) == 0:
                            c_cap = st.get("cargo_capacity")
                            cap_str = ""
                            if c_cap is not None and not isinstance(c_cap, bool):
                                try:
                                    if int(c_cap) > 0:
                                        cap_str = f" / {int(c_cap)}t"
                                except (TypeError, ValueError):
                                    pass
                            ctx_parts.append(f"Cargo hold: Empty (0{cap_str or 't'})")
                ctrl_pow = str(st.get("controlling_power") or "").strip()
                pp_state = str(st.get("powerplay_state") or "").strip()
                if ctrl_pow and not suppress_ship_ctx:
                    ctx_parts.append(f"System power: {ctrl_pow}" + (f" ({pp_state})" if pp_state else ""))
                ledger_getter = getattr(self.game_manager, "get_trade_ledger", None)
                if callable(ledger_getter) and not suppress_ship_ctx and not suppress_cargo_ctx and ctx_mode != "combat":
                    try:
                        tsum = ledger_getter(active_id).get_summary(session_only=True, recent_limit=1)
                        if tsum.get("sell_count", 0) > 0:
                            ctx_parts.append(f"Session net trade profit: {tsum['net_profit']:+,} Cr")
                    except Exception:
                        pass
                if goals and ctx_mode != "combat":
                    ctx_parts.append(f"Player goals: {goals}")
                if active_ev_summary and ctx_mode != "combat":
                    ctx_parts.append(f"Active event progress: {active_ev_summary}")
                if recent_log and ctx_mode != "combat":
                    ctx_parts.append(f"Recent discovery: {recent_log}")
            prompt = self._build_chitchat_prompt(
                active_id,
                " | ".join(ctx_parts),
                settings,
                screen_note="",
                urgent=False,
                banter_angle=angle,
                theme_seed=theme_seed,
                state_snapshot=st,
                peek_mood="combat" if ctx_mode == "combat" else "calm",
                news_item=news_item,
                web_item=web_item,
                ext_ctx=ext_ctx,
            )
            if angle == "game_news" and news_item and hasattr(self.game_manager, "record_chitchat_history"):
                self.game_manager.record_chitchat_history(active_id, f"game_news: {news_item['title'][:120]}")
            elif angle == "web_discovery" and web_item and hasattr(self.game_manager, "record_chitchat_history"):
                self.game_manager.record_chitchat_history(active_id, f"web_discovery: {web_item['headline'][:120]}")
            _dispatch_engine_proactive_prompt(self.engine, prompt)
