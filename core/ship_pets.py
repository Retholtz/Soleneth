"""
core/ship_pets.py - Ambient & Telemetry-Reactive Ship Pets Engine

Discovers audio clips (`.opus`, `.ogg`, `.mp3`, `.wav`, `.flac`) from
`data/game_modules/<module_id>/sounds/pets/<pet_type>/` (plus any bundled
`assets/game_modules/<module_id>/sounds/pets/<pet_type>/` fallback), classifies
each clip by its filename behavior prefix (e.g., `Cat_Breaking_Glass_02.opus` ->
`cat_breaking_glass`), schedules natural ambient & live-telemetry pet moments
on Soleneth's shared `TTSManager` floor, and triggers varied AI-driven Ship Crew
reactions right after notable clips finish playing.
"""

from __future__ import annotations

import collections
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

logger = get_logger("ShipPets")

SHIP_PET_FREQUENCY_INTERVALS: Dict[str, Tuple[float, float]] = {
    "rare": (240.0, 480.0),      # 4-8 min
    "moderate": (120.0, 270.0),  # 2-4.5 min
    "lively": (60.0, 150.0),     # 1-2.5 min
}

DEFAULT_SUPPRESS_WHEN_FLAGS: Tuple[str, ...] = (
    "on_foot",
    "in_srv",
    "in_fighter",
    "in_taxi",
    "in_menu_or_loading",
)

_TRAILING_INDEX_RE = re.compile(r"(?:[_\-\s]+\d+)+$")
_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")

# All 35 behavior categories matching Elite_Dangerous_Cat_V1.zip
CAT_BEHAVIOR_CATALOG: Dict[str, Dict[str, Any]] = {
    # --- High-Chaos Mishaps (70-90% crew reaction chance, lower ambient weight) ---
    "cat_breaking_glass": {
        "reaction_prob": 0.90,
        "ambient_weight": 0.40,
        "preferred_roles": ["first_officer", "science"],
        "scene_cue": "The ship's cat just knocked over and shattered something glass inside the ship.",
    },
    "cat_push_mug_on_floor": {
        "reaction_prob": 0.85,
        "ambient_weight": 0.45,
        "preferred_roles": ["first_officer", "navigation"],
        "scene_cue": "The ship's cat deliberately shoved a mug straight off a console or shelf onto the deck.",
    },
    "cat_jump_control_panel_alarm": {
        "reaction_prob": 0.90,
        "ambient_weight": 0.35,
        "preferred_roles": ["navigation", "first_officer"],
        "scene_cue": "The ship's cat leaped right onto the control panel and set off a momentary cockpit warning beep/alarm.",
    },
    "cat_computer_panel": {
        "reaction_prob": 0.80,
        "ambient_weight": 0.45,
        "preferred_roles": ["navigation", "first_officer"],
        "scene_cue": "The ship's cat is walking across and tapping buttons on a bridge computer console.",
    },
    "cat_computer_panel_angry": {
        "reaction_prob": 0.85,
        "ambient_weight": 0.40,
        "preferred_roles": ["navigation", "first_officer"],
        "scene_cue": "The ship's cat got irritated and swatted/hissed angrily right on top of the bridge computer panel.",
    },
    "cat_instrument_cluster_scratching": {
        "reaction_prob": 0.80,
        "ambient_weight": 0.40,
        "preferred_roles": ["navigation", "first_officer"],
        "scene_cue": "The ship's cat is audibly scratching at the flight instrument cluster.",
    },
    "cat_shock_wire": {
        "reaction_prob": 0.90,
        "ambient_weight": 0.35,
        "preferred_roles": ["tactical", "first_officer"],
        "scene_cue": "The ship's cat bit or pawed a live wire/conduit behind a panel and got a loud static zap (okay, just startled and indignant!).",
    },
    "cat_playing_no_good_cables": {
        "reaction_prob": 0.80,
        "ambient_weight": 0.45,
        "preferred_roles": ["tactical", "navigation"],
        "scene_cue": "The ship's cat is rummaging behind the console and batting/chewing on important ship cables.",
    },
    "cat_playing_no_good": {
        "reaction_prob": 0.70,
        "ambient_weight": 0.50,
        "preferred_roles": ["first_officer"],
        "scene_cue": "The ship's cat is up to sneaky mischief somewhere aboard the bridge where it definitely shouldn't be.",
    },
    "cat_vent": {
        "reaction_prob": 0.85,
        "ambient_weight": 0.45,
        "preferred_roles": ["first_officer", "science"],
        "scene_cue": "The ship's cat is rattling and echoing around inside the ship's ventilation ducts.",
    },
    "cat_crash": {
        "reaction_prob": 0.85,
        "ambient_weight": 0.40,
        "preferred_roles": ["first_officer", "tactical"],
        "scene_cue": "A loud crash just echoed from elsewhere on the ship as the cat knocked something heavy over.",
    },
    "cat_running_hall_crash": {
        "reaction_prob": 0.85,
        "ambient_weight": 0.40,
        "preferred_roles": ["first_officer"],
        "scene_cue": "The ship's cat sprinted down the corridor at top speed and crashed noisily into loose gear.",
    },
    "cat_zoomie_crash": {
        "reaction_prob": 0.85,
        "ambient_weight": 0.40,
        "preferred_roles": ["first_officer", "tactical"],
        "scene_cue": "The ship's cat had full-throttle zoomies and wiped out with a loud thud and clatter.",
    },
    "cat_scratching_door": {
        "reaction_prob": 0.70,
        "ambient_weight": 0.55,
        "preferred_roles": ["first_officer"],
        "scene_cue": "The ship's cat is loudly scratching at the closed bridge/cabin door demanding to be let in.",
    },
    # --- Playful / Mischievous (35-65% crew reaction chance) ---
    "cat_control_panel_purr": {
        "reaction_prob": 0.60,
        "ambient_weight": 0.75,
        "preferred_roles": ["navigation", "first_officer"],
        "scene_cue": "The ship's cat curled up purring loudly right on top of the warm control panel, blocking the instruments.",
    },
    "cat_zoomie": {
        "reaction_prob": 0.55,
        "ambient_weight": 0.80,
        "preferred_roles": ["first_officer", "science"],
        "scene_cue": "The ship's cat just erupted into wild, frantic zoomies tearing across the ship deck.",
    },
    "cat_running_halls": {
        "reaction_prob": 0.45,
        "ambient_weight": 0.85,
        "preferred_roles": ["first_officer"],
        "scene_cue": "The rapid patter of the ship's cat galloping down the metal corridor just echoed past the bridge.",
    },
    "cat_mylar_ratio_playing": {
        "reaction_prob": 0.55,
        "ambient_weight": 0.75,
        "preferred_roles": ["first_officer", "science"],
        "scene_cue": "The ship's cat is noisily batting and crinkling an empty metallic mylar ration pouch across the floor.",
    },
    "cat_playing_ball": {
        "reaction_prob": 0.35,
        "ambient_weight": 0.90,
        "preferred_roles": ["first_officer"],
        "scene_cue": "The ship's cat is happily chasing and batting a toy ball across the deck.",
    },
    "cat_hungry": {
        "reaction_prob": 0.50,
        "ambient_weight": 0.80,
        "preferred_roles": ["first_officer"],
        "scene_cue": "The ship's cat is pacing near the galley making dramatic, pleading hungry cries for dinner.",
    },
    "cat_meow_demanding_attention": {
        "reaction_prob": 0.45,
        "ambient_weight": 0.85,
        "preferred_roles": ["first_officer", "navigation"],
        "scene_cue": "The ship's cat just let out an insistent, demanding meow asking the crew for attention right now.",
    },
    "cat_scratching": {
        "reaction_prob": 0.40,
        "ambient_weight": 0.85,
        "preferred_roles": ["first_officer"],
        "scene_cue": "The ship's cat is vigorously sharpening its claws on the ship's upholstery or bulkhead padding.",
    },
    "cat_hallway_echo": {
        "reaction_prob": 0.45,
        "ambient_weight": 0.75,
        "preferred_roles": ["science", "first_officer"],
        "scene_cue": "A strangely loud, echoing meow from the ship's cat just bounced down the empty metal corridor.",
    },
    "cat_litter_box": {
        "reaction_prob": 0.40,
        "ambient_weight": 0.70,
        "preferred_roles": ["first_officer", "science"],
        "scene_cue": "The ship's cat is enthusiastically digging around in the zero-G litter box down the hall.",
    },
    "cat_hiss": {
        "reaction_prob": 0.65,
        "ambient_weight": 0.55,
        "preferred_roles": ["tactical", "first_officer"],
        "scene_cue": "The ship's cat just let out a sharp, defensive hiss at something.",
    },
    "cat_startle": {
        "reaction_prob": 0.60,
        "ambient_weight": 0.55,
        "preferred_roles": ["tactical", "first_officer"],
        "scene_cue": "The ship's cat was visibly startled and bolted with a yelp.",
    },
    "cat_grumpy": {
        "reaction_prob": 0.45,
        "ambient_weight": 0.75,
        "preferred_roles": ["first_officer"],
        "scene_cue": "The ship's cat let out a low, grumpy yowl clearly unimpressed with current flight operations.",
    },
    # --- Ambient Cozy Background (5-12% reaction chance, higher ambient weight) ---
    "cat_meow": {
        "reaction_prob": 0.10,
        "ambient_weight": 1.60,
        "preferred_roles": ["first_officer"],
        "scene_cue": "The ship's cat let out a casual meow nearby on the bridge.",
    },
    "cat_quiet_meow": {
        "reaction_prob": 0.05,
        "ambient_weight": 1.50,
        "preferred_roles": ["first_officer"],
        "scene_cue": "The ship's cat gave a soft, quiet little meow in the background.",
    },
    "cat_purr": {
        "reaction_prob": 0.12,
        "ambient_weight": 1.80,
        "preferred_roles": ["first_officer", "science"],
        "scene_cue": "The ship's cat is peacefully purring nearby on the bridge.",
    },
    "cat_sleepy_meow": {
        "reaction_prob": 0.10,
        "ambient_weight": 1.40,
        "preferred_roles": ["first_officer"],
        "scene_cue": "The ship's cat let out a drowsy, sleepy meow while napping.",
    },
    "cat_chirps": {
        "reaction_prob": 0.12,
        "ambient_weight": 1.50,
        "preferred_roles": ["science", "first_officer"],
        "scene_cue": "The ship's cat made cute little chattering chirps watching something flicker on the canopy.",
    },
    "cat_trill": {
        "reaction_prob": 0.10,
        "ambient_weight": 1.50,
        "preferred_roles": ["first_officer"],
        "scene_cue": "The ship's cat let out a friendly little greeting trill.",
    },
    "cat_eating": {
        "reaction_prob": 0.08,
        "ambient_weight": 1.30,
        "preferred_roles": ["first_officer"],
        "scene_cue": "The ship's cat is crunching away happily at its food bowl.",
    },
    "cat_water_dish": {
        "reaction_prob": 0.05,
        "ambient_weight": 1.30,
        "preferred_roles": ["first_officer"],
        "scene_cue": "The ship's cat is lapping quietly from its water dish.",
    },
}

PET_BEHAVIOR_CATALOGS: Dict[str, Dict[str, Dict[str, Any]]] = {
    "cat": CAT_BEHAVIOR_CATALOG,
}

# Maps lowercase Elite Dangerous telemetry event names to (behavior_keys, chance, cooldown_sec)
ED_EVENT_PET_REACTIONS: Dict[str, Tuple[List[str], float, float]] = {
    "interdicted": (["cat_startle", "cat_hiss"], 0.70, 90.0),
    "underattack": (["cat_startle", "cat_hiss"], 0.65, 90.0),
    "hulldamage": (["cat_startle", "cat_hiss", "cat_crash"], 0.65, 90.0),
    "heatwarning": (["cat_grumpy", "cat_hiss", "cat_startle"], 0.55, 120.0),
    "jetconeboost": (["cat_startle", "cat_grumpy"], 0.40, 180.0),
    "docked": (["cat_purr", "cat_trill", "cat_sleepy_meow", "cat_chirps"], 0.35, 180.0),
    "touchdown": (["cat_purr", "cat_trill", "cat_grumpy"], 0.35, 180.0),
}


def parse_pet_clip_behavior(filename: str) -> str:
    """
    Normalizes a pet audio clip filename into its behavior category key.
    Examples:
      `Cat_Breaking_Glass_04.opus` -> `cat_breaking_glass`
      `Cat_Meow_10.opus` -> `cat_meow`
      `Cat_Jump_Control_Panel_Alarm_02.opus` -> `cat_jump_control_panel_alarm`
    """
    base = os.path.splitext(os.path.basename(str(filename or "")))[0].strip().lower()
    if not base:
        return "unknown"
    base = _TRAILING_INDEX_RE.sub("", base).strip()
    norm = _NON_ALNUM_RE.sub("_", base).strip("_")
    return norm or "unknown"


def get_behavior_profile(pet_type: str, behavior_key: str) -> Dict[str, Any]:
    """Looks up the reaction profile for `(pet_type, behavior_key)` with a clean fallback."""
    pt = str(pet_type or "cat").strip().lower()
    bk = str(behavior_key or "").strip().lower()
    catalog = PET_BEHAVIOR_CATALOGS.get(pt, {})
    entry = catalog.get(bk)
    if entry:
        return {
            "behavior_key": bk,
            "reaction_prob": float(entry["reaction_prob"]),
            "ambient_weight": float(entry["ambient_weight"]),
            "preferred_roles": list(entry.get("preferred_roles") or []),
            "scene_cue": str(entry["scene_cue"]),
        }
    human = bk.replace("_", " ").strip() or f"{pt} noise"
    return {
        "behavior_key": bk or "unknown",
        "reaction_prob": 0.35,
        "ambient_weight": 0.80,
        "preferred_roles": ["first_officer"],
        "scene_cue": f"The ship's {pt} just made a sound ({human}) aboard the ship.",
    }


def resolve_game_module_id(game_id: str, game_manager: Any = None) -> str:
    """Resolves the canonical module_id for a game profile (defaults to `elite_dangerous` for ED)."""
    gid = str(game_id or "").strip()
    prof = None
    if game_manager is not None and gid and hasattr(game_manager, "get_profile"):
        try:
            prof = game_manager.get_profile(gid)
        except Exception:
            prof = None
    mod = get_module_for_game(gid, prof) if gid else None
    if isinstance(mod, dict) and mod.get("module_id"):
        return str(mod["module_id"]).strip().lower()
    if isinstance(prof, dict):
        mid = str(prof.get("module_id") or "").strip().lower()
        if mid:
            return mid
        disp = str(prof.get("display_name") or "").strip().lower()
        if "elite dangerous" in disp:
            return "elite_dangerous"
    if "elite" in gid.lower():
        return "elite_dangerous"
    return re.sub(r"[^a-z0-9_-]", "", gid.lower())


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


def resolve_ship_pet_suppression_rules(
    game_id: str,
    game_manager: Any = None,
) -> Tuple[Tuple[str, ...], Tuple[str, ...]]:
    """
    Returns `(suppress_when_flags, require_flags)` declared in the game module's
    `ship_pets` block, falling back to `DEFAULT_SUPPRESS_WHEN_FLAGS` when a
    module omits `suppress_when_flags`. An explicit empty list (`[]`) disables
    default suppress flags for that game.
    """
    gid = str(game_id or "").strip()
    prof = None
    if game_manager is not None and gid and hasattr(game_manager, "get_profile"):
        try:
            prof = game_manager.get_profile(gid)
        except Exception:
            prof = None
    mod = get_module_for_game(gid, prof) if gid else None
    ship_pets_cfg = (
        mod.get("ship_pets")
        if isinstance(mod, dict) and isinstance(mod.get("ship_pets"), dict)
        else {}
    )
    if "suppress_when_flags" in ship_pets_cfg and isinstance(ship_pets_cfg["suppress_when_flags"], list):
        suppress = tuple(
            str(f).strip()
            for f in ship_pets_cfg["suppress_when_flags"]
            if str(f).strip()
        )
    else:
        suppress = DEFAULT_SUPPRESS_WHEN_FLAGS

    if "require_flags" in ship_pets_cfg and isinstance(ship_pets_cfg["require_flags"], list):
        require = tuple(
            str(f).strip()
            for f in ship_pets_cfg["require_flags"]
            if str(f).strip()
        )
    else:
        require = ()

    return suppress, require


def is_ship_pet_allowed(
    game_id: str,
    state_snapshot: Optional[Dict[str, Any]],
    game_manager: Any = None,
) -> bool:
    """Evaluates whether Ship Pets are allowed under the active game module's rules."""
    suppress_flags, require_flags = resolve_ship_pet_suppression_rules(game_id, game_manager)
    return ShipPetManager.is_aboard_ship(
        state_snapshot,
        suppress_flags=suppress_flags,
        require_flags=require_flags,
    )


class ShipPetManager:
    """Schedules ambient and telemetry-reactive Ship Pet audio clips and AI crew reactions."""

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
                    name="ShipPetAmbientLoop",
                )
                self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        t = self._thread
        if t is not None and t.is_alive() and t is not threading.current_thread():
            t.join(timeout=1.5)

    def invalidate_clip_cache(self, module_id: str = "", pet_type: str = "") -> None:
        with self._lock:
            if not module_id:
                self._clip_cache.clear()
                return
            mod_low = str(module_id).strip().lower()
            pt_low = str(pet_type or "").strip().lower()
            to_drop = [
                k for k in self._clip_cache
                if k[0] == mod_low and (not pt_low or k[1] == pt_low)
            ]
            for k in to_drop:
                self._clip_cache.pop(k, None)

    def _candidate_pet_dirs(self, module_id: str, pet_type: str) -> List[str]:
        mod_clean = re.sub(r"[^a-z0-9_-]", "", str(module_id or "").strip().lower())
        pt_clean = re.sub(r"[^a-z0-9_-]", "", str(pet_type or "cat").strip().lower()) or "cat"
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

    def discover_pet_clips(
        self,
        module_id: str,
        pet_type: str = "cat",
        *,
        use_cache: bool = True,
    ) -> Dict[str, List[str]]:
        """
        Scans user and bundled `sounds/pets/<pet_type>/` directories and returns
        `{behavior_key: [absolute_file_paths...]}`.
        """
        mod_low = str(module_id or "").strip().lower()
        pt_low = str(pet_type or "cat").strip().lower() or "cat"
        key = (mod_low, pt_low)
        now = time.monotonic()

        if use_cache and self.clip_cache_ttl_sec > 0:
            with self._lock:
                cached = self._clip_cache.get(key)
                if cached and (now - cached[0]) <= self.clip_cache_ttl_sec:
                    return {bk: list(paths) for bk, paths in cached[1].items()}

        grouped: Dict[str, List[str]] = {}
        seen_names: set[str] = set()
        for folder in self._candidate_pet_dirs(mod_low, pt_low):
            try:
                entries = sorted(os.listdir(folder))
            except OSError:
                continue
            for root, _dirs, files in os.walk(folder):
                for fname in sorted(files):
                    if fname.startswith(".") or not is_supported_audio_file(fname):
                        continue
                    rel_key = fname.lower()
                    if rel_key in seen_names:
                        continue
                    seen_names.add(rel_key)
                    full = os.path.join(root, fname)
                    behavior = parse_pet_clip_behavior(fname)
                    grouped.setdefault(behavior, []).append(full)
                # Keep deterministic order for top-level entries
                _ = entries

        with self._lock:
            self._clip_cache[key] = (now, {bk: list(paths) for bk, paths in grouped.items()})
        return grouped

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
    def is_aboard_ship(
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

    def is_pet_allowed_for_state(
        self,
        game_id: str,
        state_snapshot: Optional[Dict[str, Any]],
    ) -> bool:
        """Checks declarative `ship_pets` suppression rules for `game_id` against `state_snapshot`."""
        return is_ship_pet_allowed(game_id, state_snapshot, self.game_manager)

    def _pick_clip(
        self,
        clips_by_behavior: Dict[str, List[str]],
        pet_type: str,
        behavior_hints: Optional[List[str]] = None,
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

        # Avoid recently used behavior categories when alternatives exist
        fresh_keys = [k for k in candidate_keys if k not in recent_beh]
        pool_keys = fresh_keys if fresh_keys else candidate_keys

        weights = [max(0.05, get_behavior_profile(pet_type, k)["ambient_weight"]) for k in pool_keys]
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
        lo, hi = SHIP_PET_FREQUENCY_INTERVALS.get(frequency, SHIP_PET_FREQUENCY_INTERVALS["moderate"])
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

                self._schedule_ambient_next(settings.get("frequency", "moderate"))
                st = self._get_state_snapshot()
                if not self.is_pet_allowed_for_state(game_id, st):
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
                self.trigger_pet_moment(game_id, state_snapshot=st)
            except Exception as exc:
                logger.debug("[SHIP_PETS] Ambient loop error: %s", exc)

    def on_telemetry_event(
        self,
        game_id: str,
        event_type: str,
        raw_event: Optional[Dict[str, Any]] = None,
        state_snapshot: Optional[Dict[str, Any]] = None,
    ) -> bool:
        """Handles live telemetry events to trigger fitting reactive pet sounds."""
        if not game_id or not event_type:
            return False
        ev_low = str(event_type).strip().lower()
        spec = ED_EVENT_PET_REACTIONS.get(ev_low)
        if not spec:
            return False

        settings = self._get_settings(game_id)
        if not settings.get("enabled"):
            return False
        if self._is_chitchat_paused(game_id):
            return False

        st = state_snapshot if isinstance(state_snapshot, dict) else self._get_state_snapshot()
        if not self.is_pet_allowed_for_state(game_id, st):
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

        return self.trigger_pet_moment(
            game_id,
            behavior_hints=behaviors,
            event_context=event_type,
            state_snapshot=st,
        )

    def trigger_pet_moment(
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
        Selects and queues a Ship Pet sound clip via `TTSManager`, wiring an
        `on_play_complete` hook that triggers a varied AI crew reaction after
        notable clips finish playing.
        """
        settings = self._get_settings(game_id)
        if not settings.get("enabled"):
            return False
        st = state_snapshot if isinstance(state_snapshot, dict) else self._get_state_snapshot()
        if not self.is_pet_allowed_for_state(game_id, st):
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
        picked = self._pick_clip(clips, pet_type, behavior_hints=behavior_hints)
        if not picked:
            return False

        behavior_key, clip_path = picked
        b_prof = get_behavior_profile(pet_type, behavior_key)
        sender_lbl = pet_name or f"Ship {pet_type.title()}"

        def _on_done(played_ok: bool) -> None:
            if not played_ok or not allow_crew_reaction:
                return
            if self.chitchat_manager is None or not hasattr(self.chitchat_manager, "dispatch_ship_pet_reaction"):
                return
            if self._is_chitchat_paused(game_id):
                return
            if not self.is_pet_allowed_for_state(game_id, self._get_state_snapshot()):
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
                        "[SHIP_PETS] Dispatching crew reaction for %s (behavior=%s, dispatched=%s).",
                        sender_lbl,
                        behavior_key,
                        ok_react,
                    )
                except Exception as exc:
                    logger.debug("[SHIP_PETS] Crew reaction dispatch error: %s", exc)

            if self.reaction_delay_sec <= 0.0:
                _deliver_reaction()
            else:
                threading.Thread(
                    target=_deliver_reaction,
                    daemon=True,
                    name="ShipPetCrewReaction",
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
            logger.info(
                "[SHIP_PETS] Queued %s clip '%s' (behavior=%s, reaction_prob=%.2f, event=%s).",
                sender_lbl,
                os.path.basename(clip_path),
                behavior_key,
                b_prof["reaction_prob"],
                event_context or "ambient",
            )
        return queued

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
        picked = self._pick_clip(clips, pt)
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

        # Engine is stopped: decode and play directly via sounddevice on a daemon thread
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
                logger.debug("[SHIP_PETS] Direct test playback error: %s", play_err)

        threading.Thread(target=_play_direct, daemon=True, name="ShipPetTestPlay").start()
        return {"success": True, "clip": clip_name, "behavior": behavior_key, "pet_type": pt}
