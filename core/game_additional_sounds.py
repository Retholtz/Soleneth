"""
core/game_additional_sounds.py - Game-Agnostic Ambient & Telemetry-Reactive Sound Engine

Discovers audio clips (`.opus`, `.ogg`, `.mp3`, `.wav`, `.flac`) from
`data/game_modules/<module_id>/sounds/<subdir>/` (plus any bundled
`assets/game_modules/<module_id>/sounds/<subdir>/` fallback), loads declarative
behavior catalogs and telemetry event reactions from the active game module
(`<module_dir>/sound_catalog.json`, inline `ship_pets` / `additional_sounds`
manifest sections, or pack-local `catalog.json`), schedules natural ambient and
reactive moments on Soleneth's shared `TTSManager` floor, and triggers varied
AI-driven companion/crew reactions after notable clips finish playing.
"""

from __future__ import annotations

import collections
import json
import os
import random
import re
import threading
import time
from typing import Any, Callable, Deque, Dict, List, Optional, Tuple

from core.audio_codec import DEFAULT_PCM_SAMPLE_RATE, decode_audio_file_to_pcm16, is_supported_audio_file
from core.game_modules import get_game_modules_dirs, get_module_for_game, get_user_modules_dir
from core.logger import get_logger
from core.tts_manager import PRIORITY_AMBIENT

logger = get_logger("GameAdditionalSounds")

ADDITIONAL_SOUND_FREQUENCY_INTERVALS: Dict[str, Tuple[float, float]] = {
    "rare": (300.0, 600.0),      # 5-10 min
    "moderate": (180.0, 420.0),  # 3-7 min (Occasional)
    "lively": (60.0, 240.0),     # 1-4 min (Chatty)
    "occasional": (180.0, 420.0),
    "chatty": (60.0, 240.0),
}
SHIP_PET_FREQUENCY_INTERVALS = ADDITIONAL_SOUND_FREQUENCY_INTERVALS

DEFAULT_SUPPRESS_WHEN_FLAGS: Tuple[str, ...] = (
    "in_menu_or_loading",
)

_TRAILING_INDEX_RE = re.compile(r"(?:[_\-\s]+\d+)+$")
_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")


def parse_clip_behavior(filename: str) -> str:
    """
    Normalizes an audio clip filename into its behavior category key.
    Examples:
      `Example_Alert_04.opus` -> `example_alert`
      `Companion_Bark_10.opus` -> `companion_bark`
    """
    base = os.path.splitext(os.path.basename(str(filename or "")))[0].strip().lower()
    if not base:
        return "unknown"
    base = _TRAILING_INDEX_RE.sub("", base).strip()
    norm = _NON_ALNUM_RE.sub("_", base).strip("_")
    return norm or "unknown"


parse_pet_clip_behavior = parse_clip_behavior


def _sanitize_catalog_filename(raw_name: Any, default: str = "sound_catalog.json") -> str:
    raw = str(raw_name or "").strip().replace("\\", "/")
    if not raw:
        return default
    base = os.path.basename(raw)
    if not base or base in (".", "..") or base != raw:
        return default
    return base


def _read_json_dict(path: str) -> Dict[str, Any]:
    if not path or not os.path.isfile(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except Exception as exc:
        logger.debug("[GAME_SOUNDS] Failed reading catalog '%s': %s", path, exc)
        return {}


def _merge_behavior_catalogs(dst: Dict[str, Dict[str, Dict[str, Any]]], src: Any) -> None:
    if not isinstance(src, dict):
        return
    for sound_type, entries in src.items():
        if not isinstance(entries, dict):
            continue
        st_key = str(sound_type or "").strip().lower()
        if not st_key:
            continue
        bucket = dst.setdefault(st_key, {})
        for beh_key, spec in entries.items():
            if not isinstance(spec, dict):
                continue
            bk_low = str(beh_key or "").strip().lower()
            if bk_low:
                bucket[bk_low] = dict(spec)


def _merge_event_reactions(dst: Dict[str, Any], src: Any) -> None:
    if not isinstance(src, dict):
        return
    for ev_name, spec in src.items():
        ev_low = str(ev_name or "").strip().lower()
        if ev_low and (isinstance(spec, dict) or isinstance(spec, (list, tuple))):
            dst[ev_low] = spec


def _normalize_event_reaction(spec: Any) -> Optional[Tuple[List[str], float, float]]:
    if isinstance(spec, dict):
        raw_behaviors = spec.get("behaviors")
        if not isinstance(raw_behaviors, (list, tuple)):
            return None
        behaviors = [str(b).strip().lower() for b in raw_behaviors if str(b).strip()]
        if not behaviors:
            return None
        try:
            prob = float(spec.get("probability", spec.get("prob", 0.5)))
        except (TypeError, ValueError):
            prob = 0.5
        try:
            cooldown = float(spec.get("cooldown_sec", spec.get("cooldown", 90.0)))
        except (TypeError, ValueError):
            cooldown = 90.0
        return behaviors, max(0.0, min(1.0, prob)), max(0.0, cooldown)
    if isinstance(spec, (list, tuple)) and len(spec) >= 3:
        raw_behaviors = spec[0]
        if not isinstance(raw_behaviors, (list, tuple)):
            return None
        behaviors = [str(b).strip().lower() for b in raw_behaviors if str(b).strip()]
        if not behaviors:
            return None
        try:
            prob = float(spec[1])
            cooldown = float(spec[2])
        except (TypeError, ValueError):
            return None
        return behaviors, max(0.0, min(1.0, prob)), max(0.0, cooldown)
    return None


def resolve_game_module_id(game_id: str, game_manager: Any = None) -> str:
    """Resolves the canonical module_id for a game profile without game-specific hardcoding."""
    gid = str(game_id or "").strip()
    prof = None
    if game_manager is not None and gid and hasattr(game_manager, "get_profile"):
        try:
            cand = game_manager.get_profile(gid)
            if isinstance(cand, dict):
                prof = cand
        except Exception:
            prof = None
    mod = get_module_for_game(gid, prof) if gid else None
    if isinstance(mod, dict) and mod.get("module_id"):
        return str(mod["module_id"]).strip().lower()
    if isinstance(prof, dict):
        mid = str(prof.get("module_id") or "").strip().lower()
        if mid:
            return mid
    return re.sub(r"[^a-z0-9_-]", "", gid.lower())


def load_module_sound_catalog(
    module_id: str = "",
    *,
    game_id: str = "",
    game_manager: Any = None,
) -> Dict[str, Any]:
    """
    Loads declarative sound behavior catalogs and telemetry event reactions for a module.

    Merge order (later overrides earlier):
      1. Bundled module `<catalog_file>` (default `sound_catalog.json`)
      2. User module `<catalog_file>`
      3. Inline `ship_pets` / `additional_sounds` blocks in `module.json`
    """
    gid = str(game_id or "").strip()
    prof = None
    if game_manager is not None and gid and hasattr(game_manager, "get_profile"):
        try:
            cand = game_manager.get_profile(gid)
            if isinstance(cand, dict):
                prof = cand
        except Exception:
            prof = None

    mod = get_module_for_game(gid, prof) if gid else None
    if not isinstance(mod, dict):
        mod = None

    mod_id = str(module_id or "").strip().lower()
    if not mod_id and mod is not None and mod.get("module_id"):
        mod_id = str(mod["module_id"]).strip().lower()
    if not mod_id and gid:
        mod_id = resolve_game_module_id(gid, game_manager)

    mod_clean = re.sub(r"[^a-z0-9_-]", "", mod_id)

    sp_cfg = mod.get("ship_pets") if (mod is not None and isinstance(mod.get("ship_pets"), dict)) else {}
    as_cfg = mod.get("additional_sounds") if (mod is not None and isinstance(mod.get("additional_sounds"), dict)) else {}
    catalog_filename = _sanitize_catalog_filename(
        as_cfg.get("catalog_file") or sp_cfg.get("catalog_file") or "sound_catalog.json"
    )

    behaviors: Dict[str, Dict[str, Dict[str, Any]]] = {}
    reactions: Dict[str, Any] = {}

    if mod_clean:
        candidate_dirs: List[str] = []
        for base in get_game_modules_dirs():
            cand_dir = os.path.join(base, mod_clean)
            if cand_dir not in candidate_dirs:
                candidate_dirs.append(cand_dir)
        user_dir = os.path.join(get_user_modules_dir(), mod_clean)
        if user_dir in candidate_dirs:
            candidate_dirs.remove(user_dir)
        candidate_dirs.append(user_dir)

        for folder in candidate_dirs:
            raw_cat = _read_json_dict(os.path.join(folder, catalog_filename))
            if not raw_cat:
                continue
            _merge_behavior_catalogs(behaviors, raw_cat.get("behavior_catalogs"))
            _merge_event_reactions(reactions, raw_cat.get("event_reactions"))

    for cfg_block in (sp_cfg, as_cfg):
        _merge_behavior_catalogs(behaviors, cfg_block.get("behavior_catalogs"))
        _merge_event_reactions(reactions, cfg_block.get("event_reactions"))

    return {
        "behavior_catalogs": behaviors,
        "event_reactions": reactions,
    }


def load_pack_behavior_catalog(pack_dir: str) -> Dict[str, Dict[str, Any]]:
    """Loads an optional pack-local `catalog.json` or `sound_catalog.json` inside a sound-pack directory."""
    if not pack_dir or not os.path.isdir(pack_dir):
        return {}
    for fname in ("catalog.json", "sound_catalog.json"):
        data = _read_json_dict(os.path.join(pack_dir, fname))
        if not data:
            continue
        raw_map = data.get("behaviors") if isinstance(data.get("behaviors"), dict) else data
        if isinstance(raw_map, dict):
            return {
                str(k).strip().lower(): dict(v)
                for k, v in raw_map.items()
                if str(k).strip() and isinstance(v, dict)
            }
    return {}


def get_behavior_profile(
    sound_type: str,
    behavior_key: str,
    *,
    module_id: str = "",
    game_id: str = "",
    game_manager: Any = None,
    clip_dir: str = "",
) -> Dict[str, Any]:
    """Looks up the reaction profile for `(sound_type, behavior_key)` from pack/module catalogs with a generic fallback."""
    pt = str(sound_type or "default").strip().lower()
    bk = str(behavior_key or "").strip().lower()

    entry: Optional[Dict[str, Any]] = None
    if clip_dir:
        pack_cat = load_pack_behavior_catalog(clip_dir)
        cand = pack_cat.get(bk)
        if isinstance(cand, dict):
            entry = cand

    if entry is None and (module_id or game_id):
        mod_cat = load_module_sound_catalog(module_id, game_id=game_id, game_manager=game_manager)
        by_type = (mod_cat.get("behavior_catalogs") or {}).get(pt)
        if isinstance(by_type, dict) and isinstance(by_type.get(bk), dict):
            entry = by_type[bk]

    if entry is not None:
        human = bk.replace("_", " ").strip() or f"{pt} sound"
        return {
            "behavior_key": bk,
            "reaction_prob": float(entry.get("reaction_prob", 0.35)),
            "ambient_weight": float(entry.get("ambient_weight", 0.80)),
            "preferred_roles": list(entry.get("preferred_roles") or []),
            "scene_cue": str(entry.get("scene_cue") or f"The companion {pt} just made a sound ({human})."),
        }

    human = bk.replace("_", " ").strip() or f"{pt} noise"
    return {
        "behavior_key": bk or "unknown",
        "reaction_prob": 0.35,
        "ambient_weight": 0.80,
        "preferred_roles": ["first_officer"],
        "scene_cue": f"The companion {pt} just made a sound ({human}).",
    }


def resolve_event_reactions(
    game_id: str,
    game_manager: Any = None,
    module_id: str = "",
) -> Dict[str, Tuple[List[str], float, float]]:
    """Returns normalized `{event_name_lower: (behaviors, probability, cooldown_sec)}` from module config."""
    mod_cat = load_module_sound_catalog(module_id, game_id=game_id, game_manager=game_manager)
    raw = mod_cat.get("event_reactions") or {}
    out: Dict[str, Tuple[List[str], float, float]] = {}
    if isinstance(raw, dict):
        for ev_name, spec in raw.items():
            norm = _normalize_event_reaction(spec)
            if norm is not None:
                out[str(ev_name).strip().lower()] = norm
    return out


def _state_flag_is_truthy(state_snapshot: Dict[str, Any], flag_name: str) -> bool:
    """Checks a boolean telemetry flag at top level or inside nested `state_flags` / `flags`."""
    if bool(state_snapshot.get(flag_name)):
        return True
    state_flags = state_snapshot.get("state_flags")
    if isinstance(state_flags, dict) and bool(state_flags.get(flag_name)):
        return True
    flags = state_snapshot.get("flags")
    if isinstance(flags, dict) and bool(flags.get(flag_name)):
        return True
    return False


def resolve_additional_sound_suppression_rules(
    game_id: str,
    game_manager: Any = None,
) -> Tuple[Tuple[str, ...], Tuple[str, ...]]:
    """
    Returns `(suppress_when_flags, require_flags)` declared in the game module's
    `ship_pets` / `additional_sounds` block, falling back to `DEFAULT_SUPPRESS_WHEN_FLAGS`
    when omitted. An explicit empty list (`[]`) disables default suppress flags.
    """
    gid = str(game_id or "").strip()
    prof = None
    if game_manager is not None and gid and hasattr(game_manager, "get_profile"):
        try:
            cand = game_manager.get_profile(gid)
            if isinstance(cand, dict):
                prof = cand
        except Exception:
            prof = None
    mod = get_module_for_game(gid, prof) if gid else None
    cfg: Dict[str, Any] = {}
    if isinstance(mod, dict):
        if isinstance(mod.get("ship_pets"), dict):
            cfg = mod["ship_pets"]
        elif isinstance(mod.get("additional_sounds"), dict):
            cfg = mod["additional_sounds"]

    if "suppress_when_flags" in cfg and isinstance(cfg["suppress_when_flags"], list):
        suppress = tuple(
            str(f).strip()
            for f in cfg["suppress_when_flags"]
            if str(f).strip()
        )
    else:
        suppress = DEFAULT_SUPPRESS_WHEN_FLAGS

    if "require_flags" in cfg and isinstance(cfg["require_flags"], list):
        require = tuple(
            str(f).strip()
            for f in cfg["require_flags"]
            if str(f).strip()
        )
    else:
        require = ()

    return suppress, require


resolve_ship_pet_suppression_rules = resolve_additional_sound_suppression_rules


def is_additional_sound_allowed(
    game_id: str,
    state_snapshot: Optional[Dict[str, Any]],
    game_manager: Any = None,
) -> bool:
    """Evaluates whether additional ambient/companion sounds are allowed under the active module's rules."""
    suppress_flags, require_flags = resolve_additional_sound_suppression_rules(game_id, game_manager)
    return GameAdditionalSoundsManager.is_allowed_for_flags(
        state_snapshot,
        suppress_flags=suppress_flags,
        require_flags=require_flags,
    )


is_ship_pet_allowed = is_additional_sound_allowed


class GameAdditionalSoundsManager:
    """Schedules ambient and telemetry-reactive sound-pack clips and AI companion/crew reactions."""

    def __init__(
        self,
        game_manager: Any,
        engine: Any = None,
        chitchat_manager: Any = None,
        module_manager: Any = None,
        *,
        start_thread: bool = True,
        min_reaction_cooldown_sec: float = 90.0,
        reaction_delay_sec: float = 0.45,
        clip_cache_ttl_sec: float = 30.0,
        rng: Optional[Callable[[], float]] = None,
    ):
        self.game_manager = game_manager
        self.engine = engine
        self.chitchat_manager = chitchat_manager
        self.module_manager = module_manager
        self.min_reaction_cooldown_sec = max(0.0, float(min_reaction_cooldown_sec))
        self.reaction_delay_sec = max(0.0, float(reaction_delay_sec))
        self.clip_cache_ttl_sec = max(0.0, float(clip_cache_ttl_sec))
        self._rng = rng or random.random

        self._lock = threading.RLock()
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None

        self._clip_cache: Dict[Tuple[str, str], Tuple[float, Dict[str, List[str]]]] = {}
        self._recent_clips: Deque[str] = collections.deque(maxlen=12)
        self._recent_behaviors: Deque[str] = collections.deque(maxlen=4)
        self._last_reaction_ts: float = 0.0
        self._event_cooldowns: Dict[str, float] = {}
        self._next_ambient_ts: float = 0.0

        if start_thread:
            self._start_ambient_thread()

    def _start_ambient_thread(self) -> None:
        with self._lock:
            if self._stop_event.is_set():
                return
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(
                    target=self._ambient_loop,
                    daemon=True,
                    name="GameAdditionalSoundsLoop",
                )
                self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        t = self._thread
        if t is not None and t.is_alive() and t is not threading.current_thread():
            t.join(timeout=1.5)

    def invalidate_clip_cache(self, module_id: str = "", sound_type: str = "") -> None:
        with self._lock:
            if not module_id:
                self._clip_cache.clear()
                return
            mod_low = str(module_id).strip().lower()
            st_low = str(sound_type or "").strip().lower()
            to_drop = [
                k for k in self._clip_cache
                if k[0] == mod_low and (not st_low or k[1] == st_low)
            ]
            for k in to_drop:
                self._clip_cache.pop(k, None)

    def _candidate_sound_dirs(self, module_id: str, sound_type: str) -> List[str]:
        mod_clean = re.sub(r"[^a-z0-9_-]", "", str(module_id or "").strip().lower())
        pt_clean = re.sub(r"[^a-z0-9_-]", "", str(sound_type or "cat").strip().lower()) or "cat"
        if not mod_clean:
            return []
        roots: List[str] = []
        if self.module_manager is not None and hasattr(self.module_manager, "get_module_sounds_dir"):
            try:
                roots.append(self.module_manager.get_module_sounds_dir(mod_clean, f"pets/{pt_clean}"))
            except Exception:
                pass
        else:
            roots.append(os.path.join(get_user_modules_dir(), mod_clean, "sounds", "pets", pt_clean))
        for base in get_game_modules_dirs():
            cand = os.path.join(base, mod_clean, "sounds", "pets", pt_clean)
            if cand not in roots:
                roots.append(cand)
        return [d for d in roots if os.path.isdir(d)]

    def discover_sound_clips(
        self,
        module_id: str,
        sound_type: str = "cat",
        *,
        use_cache: bool = True,
    ) -> Dict[str, List[str]]:
        """
        Scans user and bundled `sounds/pets/<sound_type>/` directories and returns
        `{behavior_key: [absolute_file_paths...]}`.
        """
        mod_low = str(module_id or "").strip().lower()
        pt_low = str(sound_type or "cat").strip().lower() or "cat"
        key = (mod_low, pt_low)
        now = time.monotonic()

        if use_cache and self.clip_cache_ttl_sec > 0:
            with self._lock:
                cached = self._clip_cache.get(key)
                if cached and (now - cached[0]) <= self.clip_cache_ttl_sec:
                    return {bk: list(paths) for bk, paths in cached[1].items()}

        grouped: Dict[str, List[str]] = {}
        seen_names: set[str] = set()
        for folder in self._candidate_sound_dirs(mod_low, pt_low):
            for root, _dirs, files in os.walk(folder):
                for fname in sorted(files):
                    if fname.startswith(".") or not is_supported_audio_file(fname):
                        continue
                    rel_key = fname.lower()
                    if rel_key in seen_names:
                        continue
                    seen_names.add(rel_key)
                    full = os.path.join(root, fname)
                    behavior = parse_clip_behavior(fname)
                    grouped.setdefault(behavior, []).append(full)

        with self._lock:
            self._clip_cache[key] = (now, {bk: list(paths) for bk, paths in grouped.items()})
        return grouped

    discover_pet_clips = discover_sound_clips

    def _get_settings(self, game_id: str) -> Dict[str, Any]:
        if self.game_manager is not None and hasattr(self.game_manager, "get_ship_pet_settings"):
            try:
                return dict(self.game_manager.get_ship_pet_settings(game_id) or {})
            except Exception:
                pass
        return {"enabled": False, "pet_type": "cat", "pet_name": "", "frequency": "moderate"}

    def _get_state_snapshot(self) -> Dict[str, Any]:
        gm = self.game_manager
        adapter = getattr(gm, "active_telemetry_adapter", None) if gm is not None else None
        snap: Dict[str, Any] = {}
        if adapter is not None and hasattr(adapter, "get_state"):
            try:
                st = adapter.get_state()
                if isinstance(st, dict):
                    snap = dict(st)
            except Exception:
                pass
        if adapter is not None and hasattr(adapter, "get_state_flags") and not isinstance(snap.get("state_flags"), dict):
            try:
                flags = adapter.get_state_flags()
                if isinstance(flags, dict):
                    snap["state_flags"] = dict(flags)
            except Exception:
                pass
        return snap

    @staticmethod
    def is_allowed_for_flags(
        state_snapshot: Optional[Dict[str, Any]],
        *,
        suppress_flags: Optional[Tuple[str, ...]] = None,
        require_flags: Optional[Tuple[str, ...]] = None,
    ) -> bool:
        """
        Returns False when any flag in `suppress_flags` (defaulting to
        `DEFAULT_SUPPRESS_WHEN_FLAGS`) is truthy or any flag in `require_flags`
        is falsy in `state_snapshot` (top-level or nested `state_flags`/`flags`).
        """
        st = state_snapshot if isinstance(state_snapshot, dict) else {}
        active_suppress = DEFAULT_SUPPRESS_WHEN_FLAGS if suppress_flags is None else suppress_flags
        for flag in active_suppress:
            if _state_flag_is_truthy(st, flag):
                return False
        for flag in (require_flags or ()):
            if not _state_flag_is_truthy(st, flag):
                return False
        return True

    is_aboard_ship = is_allowed_for_flags

    def is_sound_allowed_for_state(
        self,
        game_id: str,
        state_snapshot: Optional[Dict[str, Any]],
    ) -> bool:
        """Checks declarative suppression rules for `game_id` against `state_snapshot`."""
        return is_additional_sound_allowed(game_id, state_snapshot, self.game_manager)

    is_pet_allowed_for_state = is_sound_allowed_for_state

    def _pick_clip(
        self,
        clips_by_behavior: Dict[str, List[str]],
        sound_type: str,
        behavior_hints: Optional[List[str]] = None,
        *,
        module_id: str = "",
        game_id: str = "",
    ) -> Optional[Tuple[str, str]]:
        if not clips_by_behavior:
            return None

        candidate_keys: List[str] = []
        if behavior_hints:
            for h in behavior_hints:
                hl = str(h or "").strip().lower()
                if hl in clips_by_behavior and clips_by_behavior[hl]:
                    candidate_keys.append(hl)
        if not candidate_keys:
            candidate_keys = [k for k, v in clips_by_behavior.items() if v]
        if not candidate_keys:
            return None

        with self._lock:
            recent_beh = set(self._recent_behaviors)
            recent_clips = set(self._recent_clips)

        fresh_keys = [k for k in candidate_keys if k not in recent_beh]
        pool_keys = fresh_keys if fresh_keys else candidate_keys

        weights: List[float] = []
        for k in pool_keys:
            sample_dir = os.path.dirname(clips_by_behavior[k][0]) if clips_by_behavior[k] else ""
            prof = get_behavior_profile(
                sound_type,
                k,
                module_id=module_id,
                game_id=game_id,
                game_manager=self.game_manager,
                clip_dir=sample_dir,
            )
            weights.append(max(0.05, prof["ambient_weight"]))
        total_w = sum(weights)
        roll = self._rng() * total_w
        acc = 0.0
        chosen_beh = pool_keys[-1]
        for k, w in zip(pool_keys, weights):
            acc += w
            if roll <= acc:
                chosen_beh = k
                break

        files = list(clips_by_behavior.get(chosen_beh) or [])
        if not files:
            return None
        fresh_files = [f for f in files if f not in recent_clips]
        pick_pool = fresh_files if fresh_files else files
        idx = min(len(pick_pool) - 1, int(self._rng() * len(pick_pool)))
        chosen_file = pick_pool[idx]

        with self._lock:
            self._recent_behaviors.append(chosen_beh)
            self._recent_clips.append(chosen_file)
        return chosen_beh, chosen_file

    def _is_chitchat_paused(self, game_id: str) -> bool:
        gm = self.game_manager
        if gm is None:
            return False
        if hasattr(gm, "get_chitchat_settings"):
            try:
                cc = gm.get_chitchat_settings(game_id) or {}
                if str(cc.get("frequency") or "").strip().lower() == "off":
                    return True
            except Exception:
                pass
        return False

    def _get_tts_manager(self) -> Any:
        eng = self.engine
        return getattr(eng, "tts_manager", None) if eng is not None else None

    def _schedule_ambient_next(self, frequency: str) -> None:
        lo, hi = ADDITIONAL_SOUND_FREQUENCY_INTERVALS.get(frequency, ADDITIONAL_SOUND_FREQUENCY_INTERVALS["moderate"])
        delay = lo + (hi - lo) * self._rng()
        with self._lock:
            self._next_ambient_ts = time.monotonic() + delay

    def _ambient_loop(self) -> None:
        while not self._stop_event.wait(timeout=5.0):
            try:
                gm = self.game_manager
                if gm is None or not getattr(gm, "game_mode_enabled", False):
                    continue
                game_id = str((getattr(gm, "data", None) or {}).get("active_profile") or "").strip()
                if not game_id:
                    continue
                settings = self._get_settings(game_id)
                if not settings.get("enabled"):
                    continue
                if hasattr(gm, "is_game_running") and not gm.is_game_running(game_id):
                    continue
                now = time.monotonic()
                with self._lock:
                    nxt = self._next_ambient_ts
                if nxt <= 0.0:
                    self._schedule_ambient_next(settings.get("frequency", "moderate"))
                    continue
                if now < nxt:
                    continue

                if hasattr(gm, "get_ambient_chatter_cooldown_remaining"):
                    try:
                        rem = gm.get_ambient_chatter_cooldown_remaining(game_id)
                        if isinstance(rem, (int, float)) and rem > 0.0:
                            with self._lock:
                                self._next_ambient_ts = now + float(rem) + 5.0 + (10.0 * self._rng())
                            continue
                    except Exception:
                        pass

                self._schedule_ambient_next(settings.get("frequency", "moderate"))
                st = self._get_state_snapshot()
                if not self.is_sound_allowed_for_state(game_id, st):
                    continue
                if self._is_chitchat_paused(game_id):
                    continue
                tts = self._get_tts_manager()
                if tts is None:
                    continue
                if hasattr(tts, "is_higher_priority_active") and tts.is_higher_priority_active():
                    continue
                if hasattr(tts, "is_ambient_playing") and tts.is_ambient_playing():
                    continue
                self.trigger_sound_moment(game_id, state_snapshot=st)
            except Exception as exc:
                logger.debug("[GAME_SOUNDS] Ambient loop error: %s", exc)

    def on_telemetry_event(
        self,
        game_id: str,
        event_type: str,
        raw_event: Optional[Dict[str, Any]] = None,
        state_snapshot: Optional[Dict[str, Any]] = None,
    ) -> bool:
        """Handles live telemetry events using declarative module `event_reactions`."""
        if not game_id or not event_type:
            return False
        ev_low = str(event_type).strip().lower()
        event_map = resolve_event_reactions(game_id, self.game_manager)
        spec = event_map.get(ev_low)
        if not spec:
            return False

        settings = self._get_settings(game_id)
        if not settings.get("enabled"):
            return False
        if self._is_chitchat_paused(game_id):
            return False

        st = state_snapshot if isinstance(state_snapshot, dict) else self._get_state_snapshot()
        if not self.is_sound_allowed_for_state(game_id, st):
            return False

        behaviors, prob, cooldown_sec = spec
        now = time.monotonic()
        with self._lock:
            last_ts = self._event_cooldowns.get(ev_low, 0.0)
            if (now - last_ts) < cooldown_sec:
                return False

        if self._rng() >= prob:
            return False

        with self._lock:
            self._event_cooldowns[ev_low] = now

        return self.trigger_sound_moment(
            game_id,
            behavior_hints=behaviors,
            event_context=event_type,
            state_snapshot=st,
        )

    def trigger_sound_moment(
        self,
        game_id: str,
        *,
        behavior_hints: Optional[List[str]] = None,
        event_context: str = "",
        state_snapshot: Optional[Dict[str, Any]] = None,
        allow_crew_reaction: bool = True,
        start_worker: bool = True,
    ) -> bool:
        """
        Selects and queues a sound-pack clip via `TTSManager`, wiring an
        `on_play_complete` hook that triggers a varied AI crew/companion reaction
        after notable clips finish playing.
        """
        settings = self._get_settings(game_id)
        if not settings.get("enabled"):
            return False
        st = state_snapshot if isinstance(state_snapshot, dict) else self._get_state_snapshot()
        if not self.is_sound_allowed_for_state(game_id, st):
            return False

        tts = self._get_tts_manager()
        if tts is None or not hasattr(tts, "enqueue_audio_file"):
            return False
        if hasattr(tts, "is_ptt_or_user_active") and tts.is_ptt_or_user_active():
            return False

        mod_id = resolve_game_module_id(game_id, self.game_manager)
        pet_type = str(settings.get("pet_type") or "cat").strip().lower() or "cat"
        pet_name = str(settings.get("pet_name") or "").strip()
        clips = self.discover_pet_clips(mod_id, pet_type)
        picked = self._pick_clip(
            clips,
            pet_type,
            behavior_hints=behavior_hints,
            module_id=mod_id,
            game_id=game_id,
        )
        if not picked:
            return False

        behavior_key, clip_path = picked
        b_prof = get_behavior_profile(
            pet_type,
            behavior_key,
            module_id=mod_id,
            game_id=game_id,
            game_manager=self.game_manager,
            clip_dir=os.path.dirname(clip_path),
        )
        sender_lbl = pet_name or f"Ship {pet_type.title()}"

        def _on_done(played_ok: bool) -> None:
            if not played_ok or not allow_crew_reaction:
                return
            if self.chitchat_manager is None or not hasattr(self.chitchat_manager, "dispatch_ship_pet_reaction"):
                return
            if self._is_chitchat_paused(game_id):
                return
            if not self.is_sound_allowed_for_state(game_id, self._get_state_snapshot()):
                return
            if self._rng() >= b_prof["reaction_prob"]:
                return
            now = time.monotonic()
            with self._lock:
                if self._last_reaction_ts > 0.0 and (now - self._last_reaction_ts) < self.min_reaction_cooldown_sec:
                    return
                self._last_reaction_ts = now

            def _deliver_reaction() -> None:
                if self.reaction_delay_sec > 0.0:
                    time.sleep(self.reaction_delay_sec)
                try:
                    ok_react = bool(self.chitchat_manager.dispatch_ship_pet_reaction(
                        game_id,
                        pet_name=pet_name,
                        pet_type=pet_type,
                        behavior_key=behavior_key,
                        scene_cue=b_prof["scene_cue"],
                        preferred_roles=b_prof["preferred_roles"],
                        event_context=event_context,
                        state_snapshot=st,
                    ))
                    logger.info(
                        "[GAME_SOUNDS] Dispatching crew reaction for %s (behavior=%s, dispatched=%s).",
                        sender_lbl,
                        behavior_key,
                        ok_react,
                    )
                except Exception as exc:
                    logger.debug("[GAME_SOUNDS] Crew reaction dispatch error: %s", exc)

            if self.reaction_delay_sec <= 0.0:
                _deliver_reaction()
            else:
                threading.Thread(
                    target=_deliver_reaction,
                    daemon=True,
                    name="GameSoundCrewReaction",
                ).start()

        queued = bool(
            tts.enqueue_audio_file(
                clip_path,
                apply_bandpass=False,
                gain=0.80,
                channel="pet_sfx",
                sender=sender_lbl,
                text="",
                priority=PRIORITY_AMBIENT,
                start_worker=start_worker,
                on_play_complete=_on_done,
            )
        )
        if queued:
            if self.game_manager and hasattr(self.game_manager, "record_ambient_chatter_activity"):
                try:
                    self.game_manager.record_ambient_chatter_activity(game_id, source="ship_pet")
                except Exception:
                    pass
            logger.info(
                "[GAME_SOUNDS] Queued %s clip '%s' (behavior=%s, reaction_prob=%.2f, event=%s).",
                sender_lbl,
                os.path.basename(clip_path),
                behavior_key,
                b_prof["reaction_prob"],
                event_context or "ambient",
            )
        return queued

    trigger_pet_moment = trigger_sound_moment

    def play_test_sound(self, game_id: str, pet_type: Optional[str] = None) -> Dict[str, Any]:
        """Plays a random clip for the UI Test button (works whether engine is running or stopped)."""
        mod_id = resolve_game_module_id(game_id, self.game_manager)
        settings = self._get_settings(game_id)
        pt = re.sub(
            r"[^a-z0-9_-]",
            "",
            str(pet_type or settings.get("pet_type") or "cat").strip().lower(),
        ) or "cat"
        clips = self.discover_pet_clips(mod_id, pt, use_cache=False)
        picked = self._pick_clip(clips, pt, module_id=mod_id, game_id=game_id)
        if not picked:
            return {
                "success": False,
                "error": f"No {pt} sound clips installed yet. Click 'Download Sounds' first.",
            }

        behavior_key, clip_path = picked
        clip_name = os.path.basename(clip_path)
        pet_name = str(settings.get("pet_name") or "").strip() or f"Ship {pt.title()}"

        eng = self.engine
        tts = self._get_tts_manager()
        if eng is not None and getattr(eng, "is_running", False) and tts is not None and hasattr(tts, "enqueue_audio_file"):
            ok = bool(
                tts.enqueue_audio_file(
                    clip_path,
                    apply_bandpass=False,
                    gain=0.85,
                    channel="pet_sfx",
                    sender=pet_name,
                    priority=PRIORITY_AMBIENT,
                    start_worker=True,
                )
            )
            return {"success": ok, "clip": clip_name, "behavior": behavior_key, "pet_type": pt}

        try:
            pcm_bytes = decode_audio_file_to_pcm16(
                clip_path,
                target_sample_rate=DEFAULT_PCM_SAMPLE_RATE,
                gain=0.85,
                max_duration_sec=15.0,
            )
        except Exception as exc:
            return {"success": False, "error": f"Failed decoding clip '{clip_name}': {exc}"}

        def _play_direct() -> None:
            try:
                import numpy as np
                import sounddevice as sd

                arr_f32 = np.frombuffer(pcm_bytes, dtype="<i2").astype(np.float32) / 32768.0
                sd.play(arr_f32, DEFAULT_PCM_SAMPLE_RATE)
                sd.wait()
            except Exception as play_err:
                logger.debug("[GAME_SOUNDS] Direct test playback error: %s", play_err)

        threading.Thread(target=_play_direct, daemon=True, name="GameSoundTestPlay").start()
        return {"success": True, "clip": clip_name, "behavior": behavior_key, "pet_type": pt}


ShipPetManager = GameAdditionalSoundsManager
