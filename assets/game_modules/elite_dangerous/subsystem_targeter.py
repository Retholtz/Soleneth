"""
Elite Dangerous Closed-Loop Target Subsystem Selector.

Provides zero-API, fast-path voice targeting of specific ship subsystems
(e.g. "Target Power Plant", "Target FSD", "Lock onto Drives", "Target Cargo Hatch")
by pulsing `CyclePreviousSubsystem` / `CycleNextSubsystem` and watching live
`ShipTargeted` journal events until the requested subsystem is locked.
"""

from __future__ import annotations

import re
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

from core.logger import get_logger

logger = get_logger("EDSubsystemTargeter")

# Each entry: key, display_name, preferred_direction ("prev" | "next"), aliases, localised_tokens, raw_tokens
SUBSYSTEM_CATALOG: Tuple[Dict[str, Any], ...] = (
    # Core Internals (reached fastest cycling backwards via CyclePreviousSubsystem)
    {
        "key": "power_plant",
        "display_name": "Power Plant",
        "preferred_direction": "prev",
        "aliases": ("power plant", "powerplant", "pp", "reactor", "power core", "power"),
        "localised_tokens": ("power plant",),
        "raw_tokens": ("powerplant",),
    },
    {
        "key": "fsd",
        "display_name": "Frame Shift Drive",
        "preferred_direction": "prev",
        "aliases": (
            "fsd",
            "frame shift drive",
            "frameshift drive",
            "frame shift",
            "frameshift",
            "hyperdrive",
            "jump drive",
            "warp drive",
        ),
        "localised_tokens": ("frame shift drive", "fsd"),
        "raw_tokens": ("hyperdrive",),
    },
    {
        "key": "thrusters",
        "display_name": "Thrusters",
        "preferred_direction": "prev",
        "aliases": ("thrusters", "thruster", "drives", "drive", "engines", "engine", "main thrusters"),
        "localised_tokens": ("thrusters", "drives", "drive"),
        "raw_tokens": ("engine", "_drive_"),
    },
    {
        "key": "power_distributor",
        "display_name": "Power Distributor",
        "preferred_direction": "prev",
        "aliases": ("power distributor", "distributor", "distro", "capacitor", "power distro"),
        "localised_tokens": ("power distributor",),
        "raw_tokens": ("powerdistributor",),
    },
    {
        "key": "life_support",
        "display_name": "Life Support",
        "preferred_direction": "prev",
        "aliases": ("life support", "canopy", "oxygen"),
        "localised_tokens": ("life support",),
        "raw_tokens": ("lifesupport",),
    },
    {
        "key": "sensors",
        "display_name": "Sensors",
        "preferred_direction": "prev",
        "aliases": ("sensors", "sensor", "scanner"),
        "localised_tokens": ("sensors",),
        "raw_tokens": ("sensors",),
    },
    # Optional Internals
    {
        "key": "shield_generator",
        "display_name": "Shield Generator",
        "preferred_direction": "prev",
        "aliases": ("shield generator", "shields", "shield", "shield gen", "bi-weave", "prismatic"),
        "localised_tokens": ("shield generator",),
        "raw_tokens": ("shieldgenerator",),
    },
    {
        "key": "cargo_hatch",
        "display_name": "Cargo Hatch",
        "preferred_direction": "prev",
        "aliases": ("cargo hatch", "cargo bay", "cargo door", "hatch"),
        "localised_tokens": ("cargo hatch",),
        "raw_tokens": ("modularcargobaydoor",),
    },
    {
        "key": "shield_cell_bank",
        "display_name": "Shield Cell Bank",
        "preferred_direction": "prev",
        "aliases": ("shield cell bank", "shield cell", "scb", "cell bank"),
        "localised_tokens": ("shield cell bank",),
        "raw_tokens": ("shieldcellbank",),
    },
    {
        "key": "fsd_interdictor",
        "display_name": "FSD Interdictor",
        "preferred_direction": "prev",
        "aliases": ("interdictor", "fsd interdictor"),
        "localised_tokens": ("interdictor",),
        "raw_tokens": ("fsdinterdictor",),
    },
    {
        "key": "fighter_bay",
        "display_name": "Fighter Hangar",
        "preferred_direction": "prev",
        "aliases": ("fighter bay", "fighter hangar", "slf bay", "fighter"),
        "localised_tokens": ("fighter hangar", "fighter bay"),
        "raw_tokens": ("fighterbay",),
    },
    # Utilities (reached fastest cycling forward via CycleNextSubsystem)
    {
        "key": "point_defence",
        "display_name": "Point Defence",
        "preferred_direction": "next",
        "aliases": ("point defence", "point defense", "pd turret", "pdt"),
        "localised_tokens": ("point defence", "point defense"),
        "raw_tokens": ("plasmapointdefence",),
    },
    {
        "key": "chaff",
        "display_name": "Chaff Launcher",
        "preferred_direction": "next",
        "aliases": ("chaff", "chaff launcher"),
        "localised_tokens": ("chaff",),
        "raw_tokens": ("chafflauncher",),
    },
    {
        "key": "heat_sink",
        "display_name": "Heat Sink Launcher",
        "preferred_direction": "next",
        "aliases": ("heat sink", "heatsink", "heat sink launcher"),
        "localised_tokens": ("heat sink",),
        "raw_tokens": ("heatsinklauncher",),
    },
    {
        "key": "ecm",
        "display_name": "Electronic Countermeasure",
        "preferred_direction": "next",
        "aliases": ("ecm", "electronic countermeasure"),
        "localised_tokens": ("electronic countermeasure", "ecm"),
        "raw_tokens": ("electroniccountermeasure",),
    },
    {
        "key": "shield_booster",
        "display_name": "Shield Booster",
        "preferred_direction": "next",
        "aliases": ("shield booster", "booster", "boosters"),
        "localised_tokens": ("shield booster",),
        "raw_tokens": ("shieldbooster",),
    },
    # Common Weapons / Hardpoints
    {
        "key": "multi_cannon",
        "display_name": "Multi-Cannon",
        "preferred_direction": "next",
        "aliases": ("multi-cannon", "multicannon", "multi cannon", "mc"),
        "localised_tokens": ("multi-cannon", "multicannon"),
        "raw_tokens": ("multicannon",),
    },
    {
        "key": "beam_laser",
        "display_name": "Beam Laser",
        "preferred_direction": "next",
        "aliases": ("beam laser", "beam lasers", "beam"),
        "localised_tokens": ("beam laser",),
        "raw_tokens": ("beamlaser",),
    },
    {
        "key": "pulse_laser",
        "display_name": "Pulse Laser",
        "preferred_direction": "next",
        "aliases": ("pulse laser", "pulse lasers", "pulse"),
        "localised_tokens": ("pulse laser",),
        "raw_tokens": ("pulselaser",),
    },
    {
        "key": "burst_laser",
        "display_name": "Burst Laser",
        "preferred_direction": "next",
        "aliases": ("burst laser", "burst lasers", "burst"),
        "localised_tokens": ("burst laser",),
        "raw_tokens": ("burstlaser",),
    },
    {
        "key": "railgun",
        "display_name": "Railgun",
        "preferred_direction": "next",
        "aliases": ("railgun", "rail gun", "rails"),
        "localised_tokens": ("railgun", "rail gun"),
        "raw_tokens": ("railgun",),
    },
    {
        "key": "plasma_accelerator",
        "display_name": "Plasma Accelerator",
        "preferred_direction": "next",
        "aliases": ("plasma accelerator", "plasma", "pa"),
        "localised_tokens": ("plasma accelerator",),
        "raw_tokens": ("plasmaaccelerator",),
    },
    {
        "key": "frag_cannon",
        "display_name": "Fragment Cannon",
        "preferred_direction": "next",
        "aliases": ("frag cannon", "fragment cannon", "frags"),
        "localised_tokens": ("fragment cannon", "frag cannon"),
        "raw_tokens": ("slugshot", "fragcannon"),
    },
    {
        "key": "missile_rack",
        "display_name": "Missile Rack",
        "preferred_direction": "next",
        "aliases": ("missile rack", "missiles", "missile", "seeker rack", "seekers"),
        "localised_tokens": ("missile rack", "seeker missile", "dumbfire"),
        "raw_tokens": ("missilerack", "mrp"),
    },
    {
        "key": "torpedo",
        "display_name": "Torpedo Pylon",
        "preferred_direction": "next",
        "aliases": ("torpedo", "torpedoes", "torpedo pylon"),
        "localised_tokens": ("torpedo",),
        "raw_tokens": ("torpedo",),
    },
    {
        "key": "cannon",
        "display_name": "Cannon",
        "preferred_direction": "next",
        "aliases": ("cannon", "cannons"),
        "localised_tokens": ("cannon",),
        "raw_tokens": ("_cannon", "hpt_cannon"),
    },
    {
        "key": "mining_laser",
        "display_name": "Mining Laser",
        "preferred_direction": "next",
        "aliases": ("mining laser", "mining lasers"),
        "localised_tokens": ("mining laser",),
        "raw_tokens": ("mininglaser",),
    },
    {
        "key": "weapons",
        "display_name": "Weapons",
        "preferred_direction": "next",
        "aliases": ("weapons", "weapon", "hardpoints", "hardpoint", "guns", "turrets"),
        "localised_tokens": (
            "laser",
            "cannon",
            "railgun",
            "plasma",
            "missile",
            "torpedo",
            "repeater",
            "fragment",
            "flak",
            "flechette",
            "shard",
            "gauss",
        ),
        "raw_tokens": ("hpt_",),
    },
)

_ALIAS_TO_SPEC: Dict[str, Dict[str, Any]] = {}
for _spec in SUBSYSTEM_CATALOG:
    for _alias in _spec["aliases"]:
        _ALIAS_TO_SPEC[_alias.lower()] = _spec

_RESERVED_NON_SUBSYSTEM_PHRASES = frozenset({
    "next",
    "previous",
    "prior",
    "ahead",
    "highest threat",
    "threat",
    "hostile",
    "nearest hostile",
    "wingman",
    "wing",
    "system",
    "next system",
    "hop",
    "next hop",
    "route",
    "ship",
    "target",
    "subsystem",
    "subsystems",
    "next subsystem",
    "previous subsystem",
    "prior subsystem",
    "next target",
    "previous target",
    "prior target",
    "next hostile",
    "previous hostile",
    "next ship",
    "previous ship",
    "wingman target",
    "wingmans target",
    "wingman's target",
})

_RESERVED_PREFIXES = (
    "next ",
    "previous ",
    "prior ",
    "wingman ",
    "highest threat",
)

_VOICE_CMD_RE = re.compile(
    r"^(?:(?:please|can\s+you|could\s+you|go\s+ahead\s+and)\s+)?"
    r"(?:target|sub[\s-]*target|lock(?:\s+on(?:to)?)?|aim(?:\s+(?:at|for))?|select|focus(?:\s+on)?|hit|take\s+out)"
    r"\s+(?:(?:the|their|its|enemy|hostile|target(?:'s)?)\s+)?"
    r"(.+?)"
    r"(\s+(?:subsystem|sub[\s-]*target|module)s?)?"
    r"[.!?\s]*$",
    re.IGNORECASE,
)

_NON_KEYBOARD_PREFIXES = ("gamepad_", "pad_", "btn_", "mouse_", "joy_", "pos_", "neg_", "wheel_", "scroll_")


def _normalize_phrase(text: str) -> str:
    s = str(text or "").strip().lower()
    s = re.sub(r"[.,!?;:\"'`_]+", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s


def resolve_subsystem_spec(name: str, *, allow_dynamic: bool = False) -> Optional[Dict[str, Any]]:
    """Resolves a spoken or tool-supplied subsystem phrase into a catalog spec dict."""
    norm = _normalize_phrase(name)
    if not norm:
        return None
    norm = re.sub(r"\s+(?:subsystem|sub[\s-]*target|module)s?$", "", norm).strip()
    if not norm:
        return None
    if norm in _ALIAS_TO_SPEC:
        return dict(_ALIAS_TO_SPEC[norm])
    # Also check hyphen/space collapsed match (e.g. "multicannon" vs "multi cannon")
    collapsed = norm.replace("-", " ")
    collapsed = re.sub(r"\s+", " ", collapsed).strip()
    if collapsed in _ALIAS_TO_SPEC:
        return dict(_ALIAS_TO_SPEC[collapsed])
    if allow_dynamic and len(norm) >= 3 and norm not in _RESERVED_NON_SUBSYSTEM_PHRASES:
        return {
            "key": re.sub(r"[^a-z0-9]+", "_", norm).strip("_") or "custom",
            "display_name": norm.title(),
            "preferred_direction": "prev",
            "aliases": (norm,),
            "localised_tokens": (norm,),
            "raw_tokens": (re.sub(r"[^a-z0-9]+", "", norm),),
        }
    return None


def parse_target_subsystem_voice_command(text: str) -> Optional[Dict[str, Any]]:
    """
    Parses voice phrases like "target power plant", "lock onto their fsd",
    "aim for drives", "subtarget cargo hatch", or "target collector limpet subsystem".
    Returns the matching subsystem spec dict or None if the phrase should fall through.
    """
    clean = str(text or "").strip()
    if not clean:
        return None
    m = _VOICE_CMD_RE.match(clean)
    if not m:
        return None
    raw_target = _normalize_phrase(m.group(1))
    explicit_suffix = bool(m.group(2))
    if not raw_target:
        return None
    if raw_target in _RESERVED_NON_SUBSYSTEM_PHRASES:
        return None
    if any(raw_target.startswith(pref) for pref in _RESERVED_PREFIXES):
        return None
    return resolve_subsystem_spec(raw_target, allow_dynamic=explicit_suffix)


def _is_keyboard_key(key: Any, device: Any = "") -> bool:
    k = str(key or "").strip().lower()
    if not k:
        return False
    dev = str(device or "").strip().lower()
    if dev and dev not in ("keyboard", "kbd"):
        return False
    if k.startswith(_NON_KEYBOARD_PREFIXES):
        return False
    return True


def _extract_keyboard_bind(entry: Optional[Dict[str, Any]]) -> Optional[Tuple[str, List[str]]]:
    """Extracts an injectable keyboard `(key, modifiers)` pair from a profile bind entry."""
    if not isinstance(entry, dict):
        return None
    prim_key = str(entry.get("key") or "").strip().lower()
    prim_dev = str(entry.get("device") or "").strip().lower()
    if _is_keyboard_key(prim_key, prim_dev):
        mods = [str(m).strip().lower() for m in (entry.get("modifiers") or []) if str(m).strip()]
        return prim_key, mods
    sec = entry.get("secondary")
    if isinstance(sec, dict):
        sec_key = str(sec.get("key") or "").strip().lower()
        sec_dev = str(sec.get("device") or "").strip().lower()
        if _is_keyboard_key(sec_key, sec_dev):
            sec_mods = [str(m).strip().lower() for m in (sec.get("modifiers") or []) if str(m).strip()]
            return sec_key, sec_mods
    return None


def resolve_subsystem_cycle_binds(profile: Optional[Dict[str, Any]]) -> Dict[str, Optional[Tuple[str, List[str]]]]:
    """Returns keyboard `(key, modifiers)` tuples for `prev` and `next` subsystem cycle binds."""
    out: Dict[str, Optional[Tuple[str, List[str]]]] = {"prev": None, "next": None}
    if not isinstance(profile, dict):
        return out
    from core.game_macro_runner import _resolve_bind_entry

    for prev_alias in ("CyclePreviousSubsystem", "previous subsystem", "prior subsystem"):
        entry = _resolve_bind_entry(prev_alias, profile, allow_fuzzy=False)
        kb = _extract_keyboard_bind(entry)
        if kb is not None:
            out["prev"] = kb
            break

    for next_alias in ("CycleNextSubsystem", "next subsystem"):
        entry = _resolve_bind_entry(next_alias, profile, allow_fuzzy=False)
        kb = _extract_keyboard_bind(entry)
        if kb is not None:
            out["next"] = kb
            break

    return out


def _matches_subsystem(spec: Dict[str, Any], localised: str, raw: str) -> bool:
    loc_low = str(localised or "").strip().lower()
    raw_low = str(raw or "").strip().lower()
    if not loc_low and not raw_low:
        return False
    for tok in (spec.get("localised_tokens") or ()):
        t = str(tok or "").strip().lower()
        if t and t in loc_low:
            return True
    for tok in (spec.get("raw_tokens") or ()):
        t = str(tok or "").strip().lower()
        if t and t in raw_low:
            return True
    # Special case: "cannon" should NOT falsely match "multi-cannon" or "fragment cannon"
    return False


def _subsystem_matches_spec(spec: Dict[str, Any], localised: str, raw: str) -> bool:
    key = str(spec.get("key") or "")
    loc_low = str(localised or "").strip().lower()
    raw_low = str(raw or "").strip().lower()
    if key == "cannon":
        if "multi-cannon" in loc_low or "multicannon" in loc_low or "fragment cannon" in loc_low or "frag cannon" in loc_low:
            return False
    if key == "thrusters":
        if "frame shift" in loc_low or "hyperdrive" in raw_low or "fsd" in loc_low or "fsd" in raw_low:
            return False
    return _matches_subsystem(spec, localised, raw)


def _norm_sub_id(localised: str, raw: str) -> str:
    return (str(localised or "").strip().lower() or str(raw or "").strip().lower())


def _safe_float(val: Any) -> Optional[float]:
    if val is None:
        return None
    try:
        return float(val)
    except (TypeError, ValueError):
        return None


def _default_key_sender(key: str, modifiers: List[str]) -> bool:
    import tools.os_controls as os_controls

    if modifiers:
        return bool(os_controls.send_directinput_combo(modifiers, key, hold_duration=0.045))
    return bool(os_controls.send_directinput_key(key, duration_sec=0.045))


class SubsystemTargeter:
    """
    Thread-safe tracker for Elite Dangerous `ShipTargeted` subsystem state with a
    closed-loop keyboard cycler to lock a requested subsystem with zero API calls.
    """

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._cond = threading.Condition(self._lock)
        self._event_seq: int = 0
        self._has_live_event: bool = False
        self._target_locked: bool = False
        self._scan_stage: Optional[int] = None
        self._ship_name: str = ""
        self._subsystem_raw: str = ""
        self._subsystem_localised: str = ""
        self._subsystem_health: Optional[float] = None
        self._seek_generation: int = 0

    def handle_journal_event(self, event_type: str, raw_event: Optional[Dict[str, Any]]) -> None:
        ev_low = str(event_type or (raw_event or {}).get("event") or "").strip().lower()
        if ev_low not in ("shiptargeted", "shiptargetted"):
            return
        if not isinstance(raw_event, dict):
            return
        with self._cond:
            locked = bool(raw_event.get("TargetLocked", False))
            self._target_locked = locked
            if not locked:
                self._scan_stage = None
                self._ship_name = ""
                self._subsystem_raw = ""
                self._subsystem_localised = ""
                self._subsystem_health = None
            else:
                if "ScanStage" in raw_event and raw_event.get("ScanStage") is not None:
                    try:
                        self._scan_stage = int(raw_event["ScanStage"])
                    except (TypeError, ValueError):
                        pass
                ship = str(raw_event.get("Ship_Localised") or raw_event.get("Ship") or "").strip()
                if ship:
                    self._ship_name = ship
                self._subsystem_raw = str(raw_event.get("Subsystem") or raw_event.get("SubSystem") or "").strip()
                self._subsystem_localised = str(
                    raw_event.get("Subsystem_Localised") or raw_event.get("SubSystem_Localised") or ""
                ).strip()
                self._subsystem_health = _safe_float(
                    raw_event.get("SubsystemHealth")
                    if raw_event.get("SubsystemHealth") is not None
                    else raw_event.get("SubSystemHealth")
                )
            self._event_seq += 1
            self._has_live_event = True
            self._cond.notify_all()

    def _snapshot_state(self, telemetry_adapter: Any = None) -> Dict[str, Any]:
        with self._lock:
            if self._has_live_event:
                return {
                    "target_locked": self._target_locked,
                    "scan_stage": self._scan_stage,
                    "ship_name": self._ship_name,
                    "subsystem_raw": self._subsystem_raw,
                    "subsystem_localised": self._subsystem_localised,
                    "subsystem_health": self._subsystem_health,
                }
        live: Dict[str, Any] = {}
        if telemetry_adapter is not None and hasattr(telemetry_adapter, "get_live_state"):
            try:
                cand = telemetry_adapter.get_live_state()
                if isinstance(cand, dict):
                    live = cand
            except Exception:
                live = {}
        cur_sub = str(live.get("target_subsystem") or "").strip()
        return {
            "target_locked": bool(live.get("target_locked", False)),
            "scan_stage": None,
            "ship_name": str(live.get("target_ship") or "").strip(),
            "subsystem_raw": cur_sub,
            "subsystem_localised": cur_sub,
            "subsystem_health": _safe_float(live.get("target_subsystem_health")),
        }

    def target_subsystem(
        self,
        spec_or_name: Any,
        *,
        profile: Optional[Dict[str, Any]] = None,
        telemetry_adapter: Any = None,
        key_sender: Optional[Callable[[str, List[str]], bool]] = None,
        max_steps: int = 28,
        per_step_timeout_sec: float = 1.25,
        total_timeout_sec: float = 15.0,
    ) -> Dict[str, Any]:
        """
        Cycles target subsystems in Elite Dangerous until `spec_or_name` is locked.
        Returns a structured dict with `ok`, `status`, `message`, `subsystem`, `health_pct`, `steps`, `elapsed_ms`.
        """
        t_start = time.monotonic()
        if isinstance(spec_or_name, dict) and spec_or_name.get("display_name"):
            spec = spec_or_name
        else:
            spec = resolve_subsystem_spec(str(spec_or_name or ""), allow_dynamic=True)
        if not spec:
            return {
                "ok": False,
                "status": "unknown_subsystem",
                "message": "Unrecognized subsystem name.",
                "steps": 0,
            }

        display_name = str(spec["display_name"])
        snap = self._snapshot_state(telemetry_adapter=telemetry_adapter)

        if not snap["target_locked"]:
            return {
                "ok": False,
                "status": "no_target",
                "message": "No ship targeted.",
                "steps": 0,
            }

        cur_loc = snap["subsystem_localised"]
        cur_raw = snap["subsystem_raw"]
        cur_health = snap["subsystem_health"]
        scan_stage = snap["scan_stage"]

        if scan_stage is not None and scan_stage < 3 and not cur_loc and not cur_raw:
            return {
                "ok": False,
                "status": "scan_incomplete",
                "message": "Target scan incomplete — face the ship to finish scanning first.",
                "steps": 0,
            }

        if _subsystem_matches_spec(spec, cur_loc, cur_raw):
            return {
                "ok": True,
                "status": "already_targeted",
                "subsystem": cur_loc or display_name,
                "health_pct": round(cur_health, 1) if cur_health is not None else None,
                "steps": 0,
                "elapsed_ms": int((time.monotonic() - t_start) * 1000),
            }

        binds = resolve_subsystem_cycle_binds(profile)
        pref_dir = "next" if str(spec.get("preferred_direction") or "prev").lower() == "next" else "prev"
        alt_dir = "prev" if pref_dir == "next" else "next"
        if binds.get(pref_dir) is not None:
            chosen_dir = pref_dir
            bind_key, bind_mods = binds[pref_dir]  # type: ignore[misc]
        elif binds.get(alt_dir) is not None:
            chosen_dir = alt_dir
            bind_key, bind_mods = binds[alt_dir]  # type: ignore[misc]
        else:
            return {
                "ok": False,
                "status": "no_bind",
                "message": (
                    "Bind 'Cycle Next Subsystem' (or 'Cycle Previous Subsystem') to a keyboard key "
                    "in Elite Dangerous and re-sync keybinds."
                ),
                "steps": 0,
            }

        if telemetry_adapter is not None and callable(getattr(telemetry_adapter, "request_fast_poll", None)):
            try:
                telemetry_adapter.request_fast_poll(duration_sec=float(total_timeout_sec) + 1.0)
            except Exception:
                pass

        sender = key_sender or _default_key_sender
        started_with_sub = bool(cur_loc or cur_raw)
        initial_norm = _norm_sub_id(cur_loc, cur_raw)
        empty_wraps = 0
        step_cap = max(1, int(max_steps or 28))

        logger.info(
            "[SUBSYSTEM] Seeking '%s' via '%s' (bind=%s%s, start='%s'/%s).",
            display_name,
            chosen_dir,
            ("+".join(bind_mods) + "+") if bind_mods else "",
            bind_key,
            cur_loc or "",
            cur_raw or "",
        )

        with self._cond:
            self._seek_generation += 1
            my_gen = self._seek_generation

        for step in range(1, step_cap + 1):
            elapsed = time.monotonic() - t_start
            if elapsed >= total_timeout_sec:
                logger.info(
                    "[SUBSYSTEM] Timeout seeking '%s' after %d step(s) (%.2fs).",
                    display_name,
                    step - 1,
                    elapsed,
                )
                return {
                    "ok": False,
                    "status": "timeout",
                    "message": f"Timed out searching for {display_name}.",
                    "steps": step - 1,
                    "direction": chosen_dir,
                    "elapsed_ms": int(elapsed * 1000),
                }

            with self._cond:
                if my_gen != self._seek_generation:
                    return {
                        "ok": False,
                        "status": "superseded",
                        "message": "Subsystem target cancelled by newer request.",
                        "steps": step - 1,
                    }
                prev_seq = self._event_seq

            sent = sender(bind_key, bind_mods)
            if sent is False:
                return {
                    "ok": False,
                    "status": "send_failed",
                    "message": f"Failed sending subsystem cycle key '{bind_key}'.",
                    "steps": step,
                    "direction": chosen_dir,
                }

            with self._cond:
                deadline = time.monotonic() + max(0.05, float(per_step_timeout_sec))
                while self._event_seq <= prev_seq and self._seek_generation == my_gen:
                    rem = deadline - time.monotonic()
                    if rem <= 0.0:
                        break
                    self._cond.wait(timeout=rem)

                if self._seek_generation != my_gen:
                    return {
                        "ok": False,
                        "status": "superseded",
                        "message": "Subsystem target cancelled by newer request.",
                        "steps": step,
                    }

                if self._event_seq <= prev_seq:
                    elapsed_ms = int((time.monotonic() - t_start) * 1000)
                    logger.info(
                        "[SUBSYSTEM] No telemetry response seeking '%s' at step %d (%dms) — aborting to avoid overshoot.",
                        display_name,
                        step,
                        elapsed_ms,
                    )
                    return {
                        "ok": False,
                        "status": "no_response",
                        "message": f"No subsystem telemetry response from game while seeking {display_name}.",
                        "steps": step,
                        "direction": chosen_dir,
                        "elapsed_ms": elapsed_ms,
                    }

                locked_now = self._target_locked
                scan_now = self._scan_stage
                loc_now = self._subsystem_localised
                raw_now = self._subsystem_raw
                health_now = self._subsystem_health

            logger.debug(
                "[SUBSYSTEM] Step %d -> loc='%s' raw='%s' hp=%s",
                step,
                loc_now,
                raw_now,
                health_now,
            )

            if not locked_now:
                logger.info("[SUBSYSTEM] Target lost seeking '%s' at step %d.", display_name, step)
                return {
                    "ok": False,
                    "status": "target_lost",
                    "message": "Target lost while cycling subsystems.",
                    "steps": step,
                    "direction": chosen_dir,
                    "elapsed_ms": int((time.monotonic() - t_start) * 1000),
                }

            if scan_now is not None and scan_now < 3 and not loc_now and not raw_now:
                logger.info("[SUBSYSTEM] Scan incomplete seeking '%s' at step %d.", display_name, step)
                return {
                    "ok": False,
                    "status": "scan_incomplete",
                    "message": "Target scan incomplete — face the ship to finish scanning first.",
                    "steps": step,
                    "direction": chosen_dir,
                    "elapsed_ms": int((time.monotonic() - t_start) * 1000),
                }

            if _subsystem_matches_spec(spec, loc_now, raw_now):
                elapsed_ms = int((time.monotonic() - t_start) * 1000)
                logger.info(
                    "[SUBSYSTEM] Locked '%s' (hp=%s) in %d step(s) (%dms).",
                    loc_now or display_name,
                    health_now,
                    step,
                    elapsed_ms,
                )
                return {
                    "ok": True,
                    "status": "targeted",
                    "subsystem": loc_now or display_name,
                    "health_pct": round(health_now, 1) if health_now is not None else None,
                    "steps": step,
                    "direction": chosen_dir,
                    "elapsed_ms": elapsed_ms,
                }

            cur_norm = _norm_sub_id(loc_now, raw_now)
            if not cur_norm:
                empty_wraps += 1
                if (not started_with_sub and empty_wraps >= 1) or empty_wraps >= 2:
                    return {
                        "ok": False,
                        "status": "not_found",
                        "message": f"No {display_name} found on target.",
                        "steps": step,
                        "direction": chosen_dir,
                        "elapsed_ms": int((time.monotonic() - t_start) * 1000),
                    }
            elif started_with_sub and empty_wraps >= 1 and cur_norm == initial_norm:
                return {
                    "ok": False,
                    "status": "not_found",
                    "message": f"No {display_name} found on target.",
                    "steps": step,
                    "direction": chosen_dir,
                    "elapsed_ms": int((time.monotonic() - t_start) * 1000),
                }

        return {
            "ok": False,
            "status": "not_found",
            "message": f"No {display_name} found on target after {step_cap} subsystems.",
            "steps": step_cap,
            "direction": chosen_dir,
            "elapsed_ms": int((time.monotonic() - t_start) * 1000),
        }
