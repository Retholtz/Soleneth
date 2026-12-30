"""
Soleneth - Game Profile Infrastructure & DirectInput Hardware Action Dispatcher
Manages game profiles, metadata, trigger phrases, custom macros, active game profile switching,
and automatic keybind discovery (including Elite Dangerous XML binds scanner and heuristic config sniffer).
"""

import os
import glob
import json
import copy
import re
import random
import time
import uuid
import sys
import threading
import xml.etree.ElementTree as ET
from typing import Dict, Any, Optional, List, Callable, Tuple

from core.telemetry import create_telemetry_adapter, BaseTelemetryAdapter
from core.binds_scanners import scan_profile_bindings
from core.game_macro_runner import MacroRunner
from core.paths import user_data_path
from core.config_manager import normalize_voice_pace
from core.logger import get_logger

logger = get_logger("GameManager")

GAMES_DIR = user_data_path("data", "games")
GAMES_STATE_FILE = "active_state.json"
NON_PROFILE_GAME_FILES = {
    GAMES_STATE_FILE,
    "elite_dangerous_plotter.json",
    "eddn_exobio_queue.json",
    "ed_radio_history.json",
}
GAMES_PROFILES_PATH = user_data_path("data", "games_profiles.json")


def is_non_profile_game_state_dict(prof: Any) -> bool:
    """Returns True if a JSON dict looks like internal module state rather than a Linked Game profile."""
    if not isinstance(prof, dict):
        return True
    if "routes" in prof and "active_route_type" in prof and not any(
        k in prof for k in ("executable", "process_name", "display_name", "keybinds", "bindings", "game_name")
    ):
        return True
    return False

GAME_MEMORY_MAX_STORED = 500
AMBIENT_BREATHING_ROOM_SEC: float = 75.0
_CHITCHAT_FREQ_ALIASES: Dict[str, str] = {
    "moderate": "occasional",
    "lively": "chatty",
    "frequent": "chatty",
}
_AMBIENT_RADIO_FREQ_ALIASES: Dict[str, str] = {
    "occasional": "moderate",
    "chatty": "lively",
    "quiet": "rare",
    "busy": "lively",
}
_SHIP_PET_FREQ_ALIASES: Dict[str, str] = {
    "occasional": "moderate",
    "chatty": "lively",
}
VALID_AMBIENT_RADIO_FREQUENCIES = ("off", "rare", "moderate", "lively")
DEFAULT_AMBIENT_RADIO_SETTINGS: Dict[str, Any] = {
    "frequency": "off",
    "station_enabled": True,
    "npc_enabled": True,
    "carrier_enabled": True,
    "bandpass_filter": True,
}
VALID_SHIP_PET_FREQUENCIES = ("rare", "moderate", "lively")
DEFAULT_SHIP_PET_SETTINGS: Dict[str, Any] = {
    "enabled": False,
    "pet_type": "cat",
    "pet_name": "",
    "frequency": "moderate",
}
CARRIER_ROSTER_PREFIX_MAP: Dict[str, str] = {
    "fleet_carrier": "fleet_carrier",
    "squadron_carrier": "squadron_carrier",
}
DEFAULT_FLEET_CARRIER_ROSTER: List[Dict[str, Any]] = [
    {
        "id": "fc_deck_control",
        "name": "Flight Deck Control",
        "position": "Deck Control",
        "voice": "Orus",
        "accent": "british",
        "voice_pace": "natural",
        "misc": "Crisp flight-deck tower controller handling pad clearances, landing vectors, and hangar traffic.",
    },
    {
        "id": "fc_chief_engineer",
        "name": "Chief Vance",
        "position": "Chief Engineer",
        "voice": "Algenib",
        "accent": "scottish",
        "voice_pace": "natural",
        "misc": "Gruff, dependable head engineer overseeing tritium depots, FSD jump spools, and pad maintenance.",
    },
    {
        "id": "fc_navigation",
        "name": "Lt. Elena Rostova",
        "position": "Navigation Officer",
        "voice": "Erinome",
        "accent": "american",
        "voice_pace": "natural",
        "misc": "Calm astrometrics specialist tracking jump plots, nearby stellar traffic, and carrier route readiness.",
    },
    {
        "id": "fc_commodities",
        "name": "Marcus Thorne",
        "position": "Commodities Manager",
        "voice": "Charon",
        "accent": "british",
        "voice_pace": "natural",
        "misc": "Sharp market broker watching visiting haulers, commodity margins, and cargo bay inventory.",
    },
    {
        "id": "fc_shipyard",
        "name": "Chief Mara Kestrel",
        "position": "Shipyard & Outfitting Chief",
        "voice": "Kore",
        "accent": "australian",
        "voice_pace": "natural",
        "misc": "Hands-on hangar boss managing ship transfers, outfitting cranes, and hardpoint rigging.",
    },
    {
        "id": "fc_bartender",
        "name": "Sal 'Two-Shot' Mercer",
        "position": "Concourse Bartender",
        "voice": "Puck",
        "accent": "irish",
        "voice_pace": "natural",
        "misc": "Warm, gossipy concourse bartender trading crew rumors, visiting CMDR stories, and locker finds.",
    },
    {
        "id": "fc_armory",
        "name": "Sgt. Dax Sterling",
        "position": "Redemption & Armory Officer",
        "voice": "Gacrux",
        "accent": "american",
        "voice_pace": "natural",
        "misc": "No-nonsense security and armory chief handling bounty redemptions, rearming, and deck patrols.",
    },
    {
        "id": "fc_vista",
        "name": "Dr. Lyra Chen",
        "position": "Vista Genomics & Cartographics",
        "voice": "Despina",
        "accent": "canadian",
        "voice_pace": "natural",
        "misc": "Curious exobiology and cartographics lead excited about fresh planetary scans and bio samples.",
    },
]
DEFAULT_SQUADRON_CARRIER_ROSTER: List[Dict[str, Any]] = [
    {
        "id": "sc_flight_control",
        "name": "Squadron Tower",
        "position": "Squadron Flight Control",
        "voice": "Iapetus",
        "accent": "american",
        "voice_pace": "natural",
        "misc": "Brisk squadron flight-deck coordinator managing wing arrivals, rapid launches, and pad assignments.",
    },
    {
        "id": "sc_xo",
        "name": "Cmdr. Nadia Holt",
        "position": "Squadron XO",
        "voice": "Kore",
        "accent": "british",
        "voice_pace": "natural",
        "misc": "Sharp executive officer tracking squadron operations, BGS/Powerplay posture, and member check-ins.",
    },
    {
        "id": "sc_chief_engineer",
        "name": "Chief Kowalski",
        "position": "Chief Engineer",
        "voice": "Algenib",
        "accent": "australian",
        "voice_pace": "natural",
        "misc": "Pragmatic engineering lead keeping tritium reserves topped off and main drives flight-ready.",
    },
    {
        "id": "sc_navigation",
        "name": "Lt. Soren Lindqvist",
        "position": "Navigation Officer",
        "voice": "Schedar",
        "accent": "nordic",
        "voice_pace": "natural",
        "misc": "Precise expedition navigator plotting squadron rally points, carrier jumps, and jump windows.",
    },
    {
        "id": "sc_quartermaster",
        "name": "Quartermaster Hale",
        "position": "Squadron Quartermaster",
        "voice": "Rasalgethi",
        "accent": "scottish",
        "voice_pace": "natural",
        "misc": "Methodical logistics chief overseeing the squadron bank, shared armory stock, and wing resupply.",
    },
    {
        "id": "sc_bartender",
        "name": "Bram 'The Anchor' Vance",
        "position": "Concourse Bartender",
        "voice": "Umbriel",
        "accent": "irish",
        "voice_pace": "natural",
        "misc": "Jovial squadron lounge host sharing tall tales from wingmates and off-duty deck banter.",
    },
]
DEFAULT_CARRIER_ROSTERS_BY_KIND: Dict[str, List[Dict[str, Any]]] = {
    "fleet_carrier": DEFAULT_FLEET_CARRIER_ROSTER,
    "squadron_carrier": DEFAULT_SQUADRON_CARRIER_ROSTER,
}
GAME_MEMORY_VALID_CATEGORIES = (
    "allegiance",
    "npc",
    "preference",
    "playstyle",
    "rivalry",
    "lore",
    "asset",
    "poi",
    "general",
)
GAME_MEMORY_CORE_CATEGORIES = frozenset(
    {"allegiance", "npc", "preference", "playstyle", "rivalry", "lore"}
)
_GAME_MEMORY_STOPWORDS = frozenset(
    {
        "user", "the", "and", "for", "with", "that", "this", "has", "are",
        "was", "from", "into", "their", "they", "have", "been", "currently",
    }
)


def _memory_tokens(text: str) -> set:
    return {
        tok
        for tok in re.findall(r"[a-z0-9]{2,}|[0-9]+", str(text or "").lower())
        if tok not in _GAME_MEMORY_STOPWORDS
    }


def _memory_jaccard(tokens_a: set, tokens_b: set) -> float:
    if not tokens_a or not tokens_b:
        return 0.0
    union = tokens_a | tokens_b
    return (len(tokens_a & tokens_b) / len(union)) if union else 0.0


def _get_paired_executables(proc_name: str) -> List[str]:
    """
    Dynamically resolves sibling launcher/client executables from all installed `.solenethmodule.json`
    `executables` lists (zero hardcoded game/launcher pairs in Python).
    """
    clean = os.path.basename(str(proc_name or "").strip()).lower()
    if not clean:
        return []
    stem = os.path.splitext(clean)[0]
    peers: List[str] = []
    try:
        from core.game_modules import load_all_game_modules
        seen_mods = set()
        for mod in load_all_game_modules().values():
            mid = mod.get("module_id")
            if not mid or mid in seen_mods:
                continue
            seen_mods.add(mid)
            exes = [os.path.basename(str(e)).lower() for e in (mod.get("executables") or []) if str(e).strip()]
            stems = [os.path.splitext(e)[0] for e in exes]
            if clean in exes or (stem and stem in stems):
                for e in exes:
                    if e != clean and e not in peers:
                        peers.append(e)
    except Exception:
        pass
    return peers

DEFAULT_PROFILES = {
    "active_profile": "",
    "profiles": {}
}


def is_current_process_elevated() -> bool:
    """Returns True if Soleneth itself is running with Administrator privileges on Windows."""
    if sys.platform != "win32":
        return False
    try:
        import ctypes
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def is_pid_elevated(pid: int) -> Optional[bool]:
    """
    Checks whether a target process PID is running elevated (Admin).
    Returns True/False, or None if indeterminate. When Soleneth is non-elevated,
    OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION) returning Access Denied (5)
    against a user-session game process also indicates higher privilege / UIPI isolation.
    """
    if sys.platform != "win32" or not pid:
        return None
    try:
        import ctypes
        from ctypes import wintypes

        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        TOKEN_QUERY = 0x0008
        TokenElevation = 20

        kernel32 = ctypes.windll.kernel32
        advapi32 = ctypes.windll.advapi32

        h_proc = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not h_proc:
            err = kernel32.GetLastError()
            # Access Denied from non-elevated Soleneth -> target process is elevated/protected
            if err == 5 and not is_current_process_elevated():
                return True
            return None

        try:
            h_tok = wintypes.HANDLE()
            if not advapi32.OpenProcessToken(h_proc, TOKEN_QUERY, ctypes.byref(h_tok)):
                err = kernel32.GetLastError()
                if err == 5 and not is_current_process_elevated():
                    return True
                return None
            try:
                elev = wintypes.DWORD(0)
                ret_len = wintypes.DWORD(0)
                ok = advapi32.GetTokenInformation(
                    h_tok, TokenElevation, ctypes.byref(elev), ctypes.sizeof(elev), ctypes.byref(ret_len)
                )
                return bool(elev.value) if ok else None
            finally:
                kernel32.CloseHandle(h_tok)
        finally:
            kernel32.CloseHandle(h_proc)
    except Exception:
        return None


def _save_atomic(file_path: str, data: Any) -> bool:
    """Atomically writes JSON data to disk using process-specific temp file. Returns True on success."""
    dirname = os.path.dirname(file_path)
    if dirname:
        os.makedirs(dirname, exist_ok=True)
    tmp_path = f"{file_path}.{os.getpid()}.tmp"
    try:
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
        os.replace(tmp_path, file_path)
        return True
    except Exception as e:
        logger.warning("[GAME_MGR] Failed saving %s: %s", file_path, e)
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except Exception:
                pass
        return False


class GameManager:
    """Manages game profiles, bindings synchronization, and voice/trigger macro execution."""

    def __init__(self, profiles_path: Optional[str] = None, games_dir: Optional[str] = None):
        self._lock = threading.RLock()
        if profiles_path and profiles_path != GAMES_PROFILES_PATH:
            self.is_dir_mode = False
            self.profiles_path = profiles_path
            self.games_dir = ""
        else:
            self.is_dir_mode = True
            self.games_dir = games_dir or GAMES_DIR
            self.profiles_path = profiles_path or GAMES_PROFILES_PATH

        self.data = self._load_profiles()
        self.active_telemetry_adapter: Optional[BaseTelemetryAdapter] = None
        self.macro_runner = MacroRunner(game_manager=self)
        self._module_stt_cache: Dict[str, Tuple[str, float, Dict[str, str]]] = {}
        self._voice_utterance_seq: int = 0
        self._auto_learned_keys: set = set()
        self._last_ambient_chatter_mono: Dict[str, Tuple[float, str]] = {}
        from core.game_extensions import load_bundled_submodule
        _ed_plotter_mod = load_bundled_submodule("elite_dangerous", "plotter")
        _eddn_mod = load_bundled_submodule("elite_dangerous", "eddn_sync")
        self.ed_plotter = _ed_plotter_mod.ElitePlotterManager() if _ed_plotter_mod else None
        self.eddn_worker = _eddn_mod.EddnUploaderWorker(self) if _eddn_mod else None

        # Dedicated Game Mode state & automatic foreground window watcher
        self.game_mode_enabled: bool = False
        self.user_override_game_mode: Optional[bool] = None  # None = auto, True = explicit on, False = explicit off
        self.on_game_mode_changed: Optional[Callable[..., None]] = None
        self.on_game_added: Optional[Callable[[str, Dict[str, Any]], None]] = None
        self._foreground_watcher_thread: Optional[threading.Thread] = None
        self._stop_foreground_watcher = threading.Event()
        self._last_detected_game: Optional[str] = None

        # Only activate Game Mode and start telemetry watchers at startup if a configured game is actually running
        detected = self.detect_foreground_game() or self.detect_running_game()
        if detected:
            self.data["active_profile"] = detected
            self.game_mode_enabled = True
            self._last_detected_game = detected
            self._update_telemetry_adapter(detected)
        else:
            self.game_mode_enabled = False
            self._last_detected_game = None

    @property
    def ed_watcher(self) -> Optional[BaseTelemetryAdapter]:
        """Backward-compatibility alias for self.active_telemetry_adapter."""
        return self.active_telemetry_adapter

    @ed_watcher.setter
    def ed_watcher(self, val: Optional[BaseTelemetryAdapter]):
        """Backward-compatibility setter for self.active_telemetry_adapter."""
        self.active_telemetry_adapter = val

    def _init_telemetry_watchers(self):
        """Initializes and starts background telemetry adapter for the currently active game."""
        active_id = self.data.get("active_profile", "")
        self._update_telemetry_adapter(active_id)

    def _update_telemetry_adapter(self, game_id: str):
        """Switches or restarts the telemetry adapter for the specified game."""
        if self.active_telemetry_adapter:
            try:
                self.active_telemetry_adapter.stop()
            except Exception:
                pass
            self.active_telemetry_adapter = None

        if not game_id:
            return

        prof = self.get_profile(game_id)
        if not prof:
            return

        def on_milestone(cat: str, summary: str, loc: str = "", det: str = ""):
            self.add_copilot_log_entry(
                game_id=game_id,
                summary=summary,
                category=cat,
                location=loc,
                details=det
            )

        self.active_telemetry_adapter = create_telemetry_adapter(
            game_id=game_id,
            profile=prof,
            on_milestone=on_milestone
        )
        if hasattr(self.active_telemetry_adapter, "on_project_update"):
            self.active_telemetry_adapter.on_project_update = (
                lambda pid, pdata, _gid=game_id: self.sync_project_tracker_to_scratchpad(_gid, pid, pdata)
            )
        if hasattr(self.active_telemetry_adapter, "on_poi_update"):
            self.active_telemetry_adapter.on_poi_update = (
                lambda pid, pdata, _gid=game_id: self.sync_tracked_poi_to_profile(_gid, pid, pdata)
            )
        if hasattr(self, "on_telemetry_event") and callable(self.on_telemetry_event):
            def _on_ev(ev_type: str, raw_ev: Dict[str, Any], st_snap: Dict[str, Any], _gid=game_id):
                try:
                    self.on_telemetry_event(_gid, ev_type, raw_ev, st_snap)
                except Exception:
                    pass
            self.active_telemetry_adapter.on_event = _on_ev
        self.active_telemetry_adapter.start()
        if self._is_elite_dangerous_game(game_id, prof) and hasattr(self.active_telemetry_adapter, "get_state"):
            try:
                st = self.active_telemetry_adapter.get_state()
                if self.ed_plotter is not None:
                    self.ed_plotter.sync_telemetry_from_state(st)
                if self.eddn_worker is not None:
                    self.eddn_worker.sync_client_header_from_state(st)
            except Exception:
                pass

    def sync_project_tracker_to_scratchpad(
        self,
        game_id: str,
        project_id: str,
        project_data: Dict[str, Any],
    ) -> bool:
        """
        Automatically persists & syncs one or more declarative `project_trackers` into a clearly
        delimited managed block in `profile['scratchpad_raw']`, preserving all user-written notes
        above/below it (100% game-agnostic). Supports tracking multiple concurrent projects!
        Returns True if scratchpad or persisted project state changed.
        """
        if not isinstance(project_data, dict) or not project_data.get("sync_to_scratchpad"):
            return False
        with self._lock:
            profile = self.get_profile(game_id)
            if not profile:
                return False

            tracked_projects = profile.setdefault("tracked_projects", {})
            # Deduplicate any legacy un-suffixed key with the same entity_id
            new_eid = str(project_data.get("entity_id") or "").strip()
            if new_eid:
                for old_k in list(tracked_projects.keys()):
                    if old_k != project_id and str((tracked_projects.get(old_k) or {}).get("entity_id") or "").strip() == new_eid:
                        tracked_projects.pop(old_k, None)

            is_complete = bool(project_data.get("complete"))
            if is_complete:
                # Completed projects are automatically removed from active goals AND their active telemetry POI is cleared!
                was_tracked = project_id in tracked_projects
                tracked_projects.pop(project_id, None)
                pname_done = str(project_data.get("name") or project_id).strip()
                psys_done = str(project_data.get("system") or "").strip()
                known = profile.get("known_pois")
                if isinstance(known, dict):
                    removed_poi = False
                    for pk in list(known.keys()):
                        pv = known.get(pk)
                        if not isinstance(pv, dict) or pv.get("source") != "telemetry":
                            continue
                        pv_eid = str(pv.get("entity_id") or "").strip()
                        pv_name = str(pv.get("name") or "").strip().lower()
                        if (new_eid and pv_eid == new_eid) or (pname_done and pv_name == pname_done.lower()):
                            known.pop(pk, None)
                            removed_poi = True
                    if removed_poi:
                        self._renumber_multi_instance_pois(known)
                if was_tracked:
                    try:
                        self.add_copilot_log_entry(
                            game_id=game_id,
                            summary=f"Completed {project_data.get('label') or 'Project'}: {pname_done}",
                            category="milestone",
                            location=psys_done,
                        )
                    except Exception:
                        pass
            else:
                tracked_projects[project_id] = dict(project_data)

            start_marker = "--- LIVE PROJECT TRACKER (AUTO-UPDATED) ---"
            end_marker = "--- END LIVE PROJECT TRACKER ---"

            # Keep only active (non-completed) projects in the live Player Goals block
            ordered_projects = sorted(
                [
                    p for p in tracked_projects.values()
                    if isinstance(p, dict) and p.get("sync_to_scratchpad") and not bool(p.get("complete"))
                ],
                key=lambda p: -float(p.get("updated_at") or 0.0),
            )

            existing_raw = str(profile.get("scratchpad_raw") or "")
            pattern = re.compile(
                re.escape(start_marker) + r".*?" + re.escape(end_marker),
                flags=re.DOTALL,
            )

            if not ordered_projects:
                # All projects completed — remove the managed block cleanly while preserving user notes
                new_raw = pattern.sub("", existing_raw).strip()
                new_raw = re.sub(r"\n{3,}", "\n\n", new_raw)
                if new_raw != existing_raw.strip() or is_complete:
                    profile["scratchpad_raw"] = new_raw
                    self._save_profiles(self.data, target_game_id=game_id)
                    return True
                return False

            block_lines = [start_marker]
            all_names_low = []
            for idx, pdata in enumerate(ordered_projects):
                if idx > 0:
                    block_lines.append("")
                label = str(pdata.get("label") or "Active Project").strip()
                pname = str(pdata.get("name") or pdata.get("id") or "Project").strip()
                all_names_low.append(pname.lower())
                psys = str(pdata.get("system") or "").strip()
                sys_part = f" ({psys})" if psys and psys.lower() != "unknown" else ""
                pct = pdata.get("progress_pct", 0.0)
                num_tag = f" #{idx + 1}" if len(ordered_projects) > 1 else ""

                rem_items = [
                    r for r in (pdata.get("resources") or [])
                    if isinstance(r, dict) and int(r.get("remaining") or 0) > 0
                ]
                rem_items.sort(key=lambda r: int(r.get("remaining") or 0), reverse=True)
                rem_total = int(pdata.get("remaining_total") or sum(int(r.get("remaining") or 0) for r in rem_items))
                block_lines.append(f"{label}{num_tag}: {pname}{sys_part} — {pct}% complete")
                if rem_items:
                    items_str = ", ".join(f"{r['name']} ({r['remaining']})" for r in rem_items)
                    block_lines.append(f"Remaining ({rem_total} total across {len(rem_items)} items): {items_str}")
                else:
                    block_lines.append("Remaining: 0 (all required materials delivered!)")
                if pdata.get("last_delivery"):
                    block_lines.append(f"Last delivery: {pdata['last_delivery']}")
            block_lines.append(end_marker)
            managed_block = "\n".join(block_lines)

            if pattern.search(existing_raw):
                # Also strip any redundant static manifest lines outside the managed block for tracked projects
                without_block = pattern.sub("__LIVE_TRACKER_PLACEHOLDER__", existing_raw)
                cleaned_lines = []
                for ln in without_block.splitlines():
                    ln_low = ln.lower()
                    if (
                        ln.strip() != "__LIVE_TRACKER_PLACEHOLDER__"
                        and any(len(pn) >= 5 and pn in ln_low for pn in all_names_low)
                        and ln.count("(") >= 3
                    ):
                        continue
                    cleaned_lines.append(ln)
                rebuilt = "\n".join(cleaned_lines)
                new_raw = rebuilt.replace("__LIVE_TRACKER_PLACEHOLDER__", managed_block).strip()
                new_raw = re.sub(r"\n{3,}", "\n\n", new_raw)
            else:
                kept_lines = []
                for ln in existing_raw.splitlines():
                    ln_low = ln.lower()
                    if (
                        any(len(pn) >= 5 and pn in ln_low for pn in all_names_low)
                        and ln.count("(") >= 3
                    ):
                        continue
                    kept_lines.append(ln)
                user_part = "\n".join(kept_lines).strip()
                new_raw = f"{user_part}\n\n{managed_block}" if user_part else managed_block

            if new_raw == existing_raw.strip():
                return False
            profile["scratchpad_raw"] = new_raw
            self._save_profiles(self.data, target_game_id=game_id)
            return True

    @staticmethod
    def _renumber_multi_instance_pois(known: Dict[str, Any]) -> None:
        """
        Assigns clean numbered aliases (`Construction Site #1`, `Construction Site #2`, etc.)
        to concurrent multi-instance telemetry POIs sharing a tracker prefix (e.g. `construction_site_*`).
        """
        if not isinstance(known, dict):
            return
        groups: Dict[str, List[Tuple[str, Dict[str, Any]]]] = {}
        for pk, pv in known.items():
            if not isinstance(pv, dict) or pv.get("source") != "telemetry":
                continue
            eid = str(pv.get("entity_id") or "").strip()
            if eid and pk.endswith(f"_{eid}"):
                base_prefix = pk[: -(len(eid) + 1)]
                groups.setdefault(base_prefix, []).append((pk, pv))
        for base_prefix, items in groups.items():
            human_base = base_prefix.replace("_", " ").strip()
            items.sort(key=lambda pair: float(pair[1].get("updated_at") or 0.0))
            for idx, (_pk, pv) in enumerate(items, 1):
                raw_aliases = [str(a).strip() for a in (pv.get("aliases") or []) if str(a).strip()]
                # Strip any previous auto-numbered aliases before re-assigning
                cleaned = [
                    a for a in raw_aliases
                    if not re.fullmatch(rf"{re.escape(human_base)}\s*#?\d+", a, flags=re.IGNORECASE)
                ]
                numbered = [f"{human_base} #{idx}", f"{human_base} {idx}"]
                pv["site_number"] = idx
                pv["aliases"] = list(dict.fromkeys(numbered + cleaned))

    def sync_tracked_poi_to_profile(
        self,
        game_id: str,
        poi_id: str,
        poi_data: Dict[str, Any],
    ) -> bool:
        """
        Persists auto-discovered live POIs (from declarative `poi_trackers`) into `profile['known_pois']`
        so course plotting resolves them even across restarts, without overwriting manual user edits.
        """
        if not poi_id or not isinstance(poi_data, dict):
            return False
        psys = str(poi_data.get("system") or "").strip()
        pname = str(poi_data.get("name") or "").strip()
        if not psys or psys.lower() == "unknown" or not pname:
            return False
        with self._lock:
            profile = self.get_profile(game_id)
            if not profile:
                return False
            known = profile.setdefault("known_pois", {})
            # Deduplicate any legacy un-suffixed telemetry POI with the same entity_id
            new_eid = str(poi_data.get("entity_id") or "").strip()
            if new_eid:
                for old_k in list(known.keys()):
                    old_v = known.get(old_k)
                    if (
                        old_k != poi_id
                        and isinstance(old_v, dict)
                        and old_v.get("source") == "telemetry"
                        and str(old_v.get("entity_id") or "").strip() == new_eid
                    ):
                        known.pop(old_k, None)
            existing = known.get(poi_id) if isinstance(known.get(poi_id), dict) else None
            # Respect explicit manual/voice overrides unless entity_id changed to a newer site
            if existing and existing.get("source") in ("manual", "voice"):
                if not poi_data.get("entity_id") or str(existing.get("entity_id") or "") == str(poi_data.get("entity_id")):
                    return False
            merged_aliases = list(dict.fromkeys(
                [str(a).strip() for a in ((existing.get("aliases") if existing else None) or []) if str(a).strip()]
                + [str(a).strip() for a in (poi_data.get("aliases") or []) if str(a).strip()]
            ))
            updated = {
                "id": poi_id,
                "name": pname,
                "system": psys,
                "callsign": str(poi_data.get("callsign") or (existing.get("callsign") if existing else "") or "").strip(),
                "entity_id": str(poi_data.get("entity_id") or (existing.get("entity_id") if existing else "") or "").strip(),
                "aliases": merged_aliases,
                "source": "telemetry",
                "updated_at": float(poi_data.get("updated_at") or time.time()),
            }
            if existing and (
                existing.get("name") == updated["name"]
                and existing.get("system") == updated["system"]
                and existing.get("callsign") == updated["callsign"]
                and existing.get("entity_id") == updated["entity_id"]
                and existing.get("aliases") == updated["aliases"]
            ):
                return False
            known[poi_id] = updated
            self._renumber_multi_instance_pois(known)
            self._save_profiles(self.data, target_game_id=game_id)
            return True

    def _migrate_monolithic_to_dir(self) -> Dict[str, Any]:
        """Migrates monolithic games_profiles.json to individual data/games/<id>.json files."""
        os.makedirs(self.games_dir, exist_ok=True)
        try:
            with open(self.profiles_path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except Exception as e:
            print(f"[WARN] [GAME_MGR] Migration read error for {self.profiles_path}: {e}")
            data = copy.deepcopy(DEFAULT_PROFILES)

        active = data.get("active_profile", "")
        profiles = data.get("profiles", {})

        state_path = os.path.join(self.games_dir, GAMES_STATE_FILE)
        _save_atomic(state_path, {"active_profile": active})

        for gid, prof in profiles.items():
            gpath = os.path.join(self.games_dir, f"{gid}.json")
            _save_atomic(gpath, prof)

        print(f"[INFO] [GAME_MGR] Successfully migrated {len(profiles)} game profile(s) to {self.games_dir}/")
        return {"active_profile": active, "profiles": profiles}

    def _load_profiles(self) -> Dict[str, Any]:
        """Loads profiles from data/games/*.json or migrates from games_profiles.json."""
        if not self.is_dir_mode:
            if os.path.exists(self.profiles_path):
                try:
                    with open(self.profiles_path, "r", encoding="utf-8") as f:
                        return json.load(f)
                except Exception as e:
                    print(f"[WARN] [GAME_MGR] Failed reading {self.profiles_path}: {e}")
            initial = copy.deepcopy(DEFAULT_PROFILES)
            _save_atomic(self.profiles_path, initial)
            return initial

        # Directory mode: check if migration needed
        if not os.path.exists(self.games_dir) or not any(
            f.endswith(".json") and f not in NON_PROFILE_GAME_FILES for f in os.listdir(self.games_dir)
        ):
            if os.path.exists(self.profiles_path):
                return self._migrate_monolithic_to_dir()

        os.makedirs(self.games_dir, exist_ok=True)
        profiles = {}
        active_profile = ""
        state_path = os.path.join(self.games_dir, GAMES_STATE_FILE)
        if os.path.exists(state_path):
            try:
                with open(state_path, "r", encoding="utf-8") as f:
                    sdata = json.load(f)
                    active_profile = sdata.get("active_profile", "")
            except Exception as e:
                print(f"[WARN] [GAME_MGR] Failed reading {state_path}: {e}")

        for fname in os.listdir(self.games_dir):
            if fname.endswith(".json") and fname not in NON_PROFILE_GAME_FILES:
                fpath = os.path.join(self.games_dir, fname)
                gid = os.path.splitext(fname)[0]
                try:
                    with open(fpath, "r", encoding="utf-8") as f:
                        prof = json.load(f)
                        if isinstance(prof, dict) and not is_non_profile_game_state_dict(prof):
                            profiles[gid] = prof
                except Exception as e:
                    print(f"[WARN] [GAME_MGR] Failed loading profile {fpath}: {e}")

        if not active_profile and profiles:
            active_profile = list(profiles.keys())[0]

        return {
            "active_profile": active_profile,
            "profiles": profiles
        }

    def save_profiles(self):
        """Persists all profiles to disk."""
        with self._lock:
            self._save_profiles(self.data)

    def save_profile(self, game_id: str) -> bool:
        """Persists a single game's profile to disk."""
        with self._lock:
            prof = self.get_profile(game_id)
            if not prof:
                return False
            if self.is_dir_mode:
                gpath = os.path.join(self.games_dir, f"{game_id}.json")
                return _save_atomic(gpath, prof)
            return self._save_profiles(self.data)

    def _save_profiles(self, payload: Dict[str, Any], target_game_id: Optional[str] = None) -> bool:
        """Persists profiles to disk. In dir mode, writes individual files. Returns True iff all writes succeed."""
        with self._lock:
            if not self.is_dir_mode:
                return _save_atomic(self.profiles_path, payload)

            os.makedirs(self.games_dir, exist_ok=True)
            state_path = os.path.join(self.games_dir, GAMES_STATE_FILE)
            ok = _save_atomic(state_path, {"active_profile": payload.get("active_profile", "")})

            profiles = payload.get("profiles", {})
            if target_game_id and target_game_id in profiles:
                gpath = os.path.join(self.games_dir, f"{target_game_id}.json")
                if not _save_atomic(gpath, profiles[target_game_id]):
                    ok = False
            else:
                for gid, prof in profiles.items():
                    gpath = os.path.join(self.games_dir, f"{gid}.json")
                    if not _save_atomic(gpath, prof):
                        ok = False
            return ok

    def add_game(
        self,
        display_name: str,
        process_name: str = "",
        telemetry_type: str = "scratchpad_only",
        keybinds: Optional[Dict] = None,
        scratchpad: Optional[Dict] = None,
        bindings_dir: str = "",
        config_dir: str = ""
    ) -> dict:
        """Creates a new game profile and switches to it if no active game is set."""
        name_clean = display_name.strip()
        if not name_clean:
            return {"success": False, "error": "Game name cannot be empty."}

        base_id = re.sub(r'[^a-zA-Z0-9]+', '_', name_clean.lower()).strip('_') or "game"
        game_id = base_id
        counter = 2
        while game_id in self.data.get("profiles", {}):
            game_id = f"{base_id}_{counter}"
            counter += 1

        default_nav_mode = "controller"
        default_map_controls = {
            "preferred_input": "gamepad",
            "pan_method": "left_drag",
            "marker_method": "right_click",
            "zoom_method": "mouse_wheel"
        }
        try:
            from core.game_modules import get_module_for_game
            mod = get_module_for_game(game_id, profile={"process_name": process_name.strip()})
            if isinstance(mod, dict):
                if mod.get("navigation_mode") in ("controller", "co_pilot_spotter", "search_bar", "mouse_keyboard"):
                    default_nav_mode = mod["navigation_mode"]
                if isinstance(mod.get("map_controls"), dict) and mod["map_controls"]:
                    default_map_controls.update(mod["map_controls"])
        except Exception:
            pass

        profile = {
            "display_name": name_clean,
            "process_name": process_name.strip(),
            "telemetry_type": telemetry_type or "scratchpad_only",
            "guidance_level": "tactical",
            "navigation_mode": default_nav_mode,
            "map_controls": default_map_controls,
            "scratchpad": scratchpad if scratchpad is not None else {
                "active_quests": [],
                "crafting_materials": [],
                "general_notes": []
            },
            "scratchpad_raw": "",
            "copilot_log": [],
            "keybinds": keybinds if keybinds is not None else {},
            "third_party_keybinds": {},
        }
        if bindings_dir:
            profile["bindings_dir"] = bindings_dir
        if config_dir:
            profile["config_dir"] = config_dir

        self.data.setdefault("profiles", {})[game_id] = profile
        if not self.data.get("active_profile"):
            self.data["active_profile"] = game_id

        if self.data.get("active_profile") == game_id:
            self._update_telemetry_adapter(game_id)

        self._save_profiles(self.data)
        if callable(self.on_game_added):
            try:
                self.on_game_added(game_id, profile)
            except Exception as e:
                print(f"[WARN] [GAME_MGR] on_game_added callback error: {e}")

        return {
            "success": True,
            "game_id": game_id,
            "profile": profile,
            "active_profile": self.data.get("active_profile")
        }

    def delete_game(self, game_id: str) -> dict:
        """Deletes a game profile from memory and disk."""
        profiles = self.data.get("profiles", {})
        if game_id in profiles:
            del profiles[game_id]
            if self.data.get("active_profile") == game_id:
                remaining = list(profiles.keys())
                new_active = remaining[0] if remaining else ""
                self.data["active_profile"] = new_active
                self._update_telemetry_adapter(new_active)

            if self.is_dir_mode:
                gpath = os.path.join(self.games_dir, f"{game_id}.json")
                if os.path.exists(gpath):
                    try:
                        os.remove(gpath)
                    except Exception as e:
                        print(f"[WARN] [GAME_MGR] Failed removing {gpath}: {e}")
                state_path = os.path.join(self.games_dir, GAMES_STATE_FILE)
                _save_atomic(state_path, {"active_profile": self.data.get("active_profile", "")})
                if os.path.exists(self.profiles_path):
                    try:
                        with open(self.profiles_path, "r", encoding="utf-8") as pf:
                            gp = json.load(pf)
                        if isinstance(gp, dict) and game_id in gp:
                            del gp[game_id]
                            _save_atomic(self.profiles_path, gp)
                    except Exception:
                        pass
            else:
                self._save_profiles(self.data)

            return {
                "success": True,
                "deleted_id": game_id,
                "active_profile": self.data.get("active_profile"),
                "remaining_count": len(profiles)
            }
        return {"success": False, "error": f"Game profile '{game_id}' not found."}

    def get_profile(self, game_id: str) -> Optional[Dict[str, Any]]:
        """Retrieves profile dictionary for specified game ID."""
        return self.data.get("profiles", {}).get(game_id)

    def get_active_profile(self) -> Optional[Dict[str, Any]]:
        """Returns the profile dictionary for the currently active game."""
        active_id = self.data.get("active_profile")
        if not active_id:
            return None
        return self.get_profile(active_id)

    def set_active_profile(self, game_id: str) -> bool:
        """Switches the currently active game profile."""
        if not game_id:
            self.data["active_profile"] = ""
            self.game_mode_enabled = False
            self.user_override_game_mode = None
            self._update_telemetry_adapter("")
            self._save_profiles(self.data)
            self._notify_mode_changed()
            return True
        if game_id in self.data.get("profiles", {}):
            self.data["active_profile"] = game_id
            running_now = self.is_game_running(game_id)
            if running_now:
                if self.user_override_game_mode is not False:
                    self.game_mode_enabled = True
                self._last_detected_game = game_id
                self._update_telemetry_adapter(game_id)
            else:
                # Browsing/selecting a game profile in the UI while the game is NOT running
                # must NOT engage Game Mode, telemetry watchers, Chit-Chat, or Vision polling.
                if self.user_override_game_mode is not True:
                    self.game_mode_enabled = False
                self._update_telemetry_adapter("")
            self._save_profiles(self.data)
            self._notify_mode_changed()
            return True
        return False

    def get_guidance_level(self, game_id: Optional[str] = None) -> str:
        """Retrieves guidance level for the game ('companion', 'tactical', or 'walkthrough'). Defaults to 'tactical'."""
        gid = game_id or self.data.get("active_profile")
        if not gid:
            return "tactical"
        profile = self.get_profile(gid)
        if not profile:
            return "tactical"
        level = (profile.get("guidance_level") or "tactical").lower().strip()
        return level if level in ("companion", "tactical", "walkthrough") else "tactical"

    def set_guidance_level(self, game_id: str, level: str) -> dict:
        """Sets the guidance level for the specified game profile."""
        norm_level = (level or "").lower().strip()
        if norm_level not in ("companion", "tactical", "walkthrough"):
            return {
                "success": False,
                "error": f"Invalid guidance level '{level}'. Must be 'companion', 'tactical', or 'walkthrough'."
            }
        profile = self.get_profile(game_id)
        if not profile:
            return {"success": False, "error": f"Game profile '{game_id}' not found."}
        profile["guidance_level"] = norm_level
        self._save_profiles(self.data)
        return {"success": True, "game_id": game_id, "guidance_level": norm_level}

    def get_navigation_mode(self, game_id: Optional[str] = None) -> str:
        """Retrieves map navigation mode ('controller', 'co_pilot_spotter', 'search_bar', 'mouse_keyboard'). Checks profile then module."""
        gid = game_id or self.data.get("active_profile")
        if not gid:
            return "controller"
        profile = self.get_profile(gid)
        if not profile:
            return "controller"
        valid_modes = ("controller", "co_pilot_spotter", "search_bar", "mouse_keyboard")
        raw_prof_mode = str(profile.get("navigation_mode") or "").lower().strip()
        if raw_prof_mode in valid_modes:
            return raw_prof_mode
        try:
            from core.game_modules import get_module_for_game
            mod = get_module_for_game(gid, profile=profile)
            mod_mode = str((mod or {}).get("navigation_mode") or "").lower().strip()
            if mod_mode in valid_modes:
                return mod_mode
        except Exception:
            pass
        return "controller"

    def set_navigation_mode(self, game_id: str, mode: str) -> dict:
        """Sets the map navigation mode for the specified game profile."""
        norm_mode = (mode or "").lower().strip()
        valid_modes = ("controller", "co_pilot_spotter", "search_bar", "mouse_keyboard")
        if norm_mode not in valid_modes:
            return {
                "success": False,
                "error": f"Invalid navigation mode '{mode}'. Must be one of: {', '.join(valid_modes)}."
            }
        profile = self.get_profile(game_id)
        if not profile:
            return {"success": False, "error": f"Game profile '{game_id}' not found."}
        profile["navigation_mode"] = norm_mode
        map_ctrl = profile.setdefault("map_controls", {})
        if norm_mode == "controller":
            map_ctrl["preferred_input"] = "gamepad"
        elif norm_mode == "mouse_keyboard":
            map_ctrl["preferred_input"] = "mouse_keyboard"
        self._save_profiles(self.data)
        return {"success": True, "game_id": game_id, "navigation_mode": norm_mode}

    def get_input_mode(self, game_id: Optional[str] = None) -> str:
        """Retrieves input safety mode ('autonomous' or 'spotter_only'). Checks profile then module."""
        gid = game_id or self.data.get("active_profile")
        if not gid:
            return "autonomous"
        profile = self.get_profile(gid) or {}
        mode = str(profile.get("input_mode") or "").lower().strip()
        if mode in ("autonomous", "spotter_only"):
            return mode
        try:
            from core.game_modules import get_module_for_game
            mod = get_module_for_game(gid, profile=profile)
            if mod and str(mod.get("input_mode") or "").lower().strip() == "spotter_only":
                return "spotter_only"
        except Exception:
            pass
        return "autonomous"

    def set_input_mode(self, game_id: str, mode: str) -> dict:
        """Sets input safety mode ('autonomous' or 'spotter_only') for a game profile."""
        norm = (mode or "").lower().strip()
        if norm not in ("autonomous", "spotter_only"):
            return {"success": False, "error": f"Invalid input mode '{mode}'. Must be 'autonomous' or 'spotter_only'."}
        profile = self.get_profile(game_id)
        if not profile:
            return {"success": False, "error": f"Game profile '{game_id}' not found."}
        profile["input_mode"] = norm
        if norm == "spotter_only":
            profile["navigation_mode"] = "co_pilot_spotter"
        self._save_profiles(self.data)
        return {"success": True, "game_id": game_id, "input_mode": norm}

    ALLOWED_HUD_PREFERENCES = ("default", "none", "dot", "mini", "normal", "max")

    def get_hud_preference(self, game_id: Optional[str] = None) -> str:
        """Returns per-game HUD preference ('default', 'none', 'dot', 'mini', 'normal', 'max')."""
        gid = game_id or self.data.get("active_profile")
        if not gid:
            return "default"
        profile = self.get_profile(gid) or {}
        pref = str(profile.get("hud_preference") or "default").strip().lower()
        return pref if pref in self.ALLOWED_HUD_PREFERENCES else "default"

    def set_hud_preference(self, game_id: str, hud_pref: str) -> dict:
        """Sets per-game HUD preference ('default', 'none', 'dot', 'mini', 'normal', 'max')."""
        norm = str(hud_pref or "default").strip().lower()
        if norm not in self.ALLOWED_HUD_PREFERENCES:
            return {
                "success": False,
                "error": f"Invalid HUD preference '{hud_pref}'. Allowed: {', '.join(self.ALLOWED_HUD_PREFERENCES)}.",
            }
        profile = self.get_profile(game_id)
        if not profile:
            return {"success": False, "error": f"Game profile '{game_id}' not found."}
        profile["hud_preference"] = norm
        self._save_profiles(self.data)
        return {"success": True, "game_id": game_id, "hud_preference": norm}

    def get_suppress_alerts(self, game_id: Optional[str] = None) -> List[str]:
        """Returns 3rd-party co-pilot process names that suppress duplicate Soleneth voice alerts."""
        gid = game_id or self.data.get("active_profile")
        if not gid:
            return []
        profile = self.get_profile(gid) or {}
        if isinstance(profile.get("suppress_alerts_when_running"), list):
            return list(profile["suppress_alerts_when_running"])
        try:
            from core.game_modules import get_module_for_game
            mod = get_module_for_game(gid, profile=profile)
            if mod and isinstance(mod.get("suppress_alerts_when_running"), list):
                return list(mod["suppress_alerts_when_running"])
        except Exception:
            pass
        return []

    def set_suppress_alerts(self, game_id: str, processes: Any) -> dict:
        """Sets 3rd-party companion process names (list or comma/semicolon string) that suppress duplicate alerts."""
        profile = self.get_profile(game_id)
        if not profile:
            return {"success": False, "error": f"Game profile '{game_id}' not found."}
        if isinstance(processes, str):
            raw_list = [p.strip() for p in re.split(r"[,;]+", processes) if p.strip()]
        elif isinstance(processes, list):
            raw_list = [str(p).strip() for p in processes if str(p).strip()]
        else:
            raw_list = []
        clean_list = []
        seen_lower = set()
        for p in raw_list:
            base = os.path.basename(p)
            if base and base.lower() not in seen_lower:
                clean_list.append(base)
                seen_lower.add(base.lower())
        profile["suppress_alerts_when_running"] = clean_list

        # Keep companion_apps mute_soleneth_alerts flags in sync with manual edits
        apps = self._normalize_companion_apps(profile.get("companion_apps"))
        if apps:
            for app in apps:
                exe_low = os.path.basename(str(app.get("executable") or "")).lower()
                if exe_low:
                    app["mute_soleneth_alerts"] = exe_low in seen_lower
            profile["companion_apps"] = apps

        self._save_profiles(self.data)
        return {
            "success": True,
            "game_id": game_id,
            "suppress_alerts_when_running": clean_list,
            "companion_apps": apps,
        }

    # --- 3rd-Party Companion Apps Management (Game-Agnostic) ---

    @staticmethod
    def _normalize_companion_app_id(raw_id: str) -> str:
        slug = re.sub(r"[^a-z0-9]+", "_", str(raw_id or "").strip().lower()).strip("_")
        return slug

    def _normalize_companion_apps(self, raw: Any) -> List[Dict[str, Any]]:
        """
        Normalizes `profile['companion_apps']` into a clean list of dicts while
        remaining backward-compatible with legacy dict-based flight-deck entries.
        """
        items: List[Dict[str, Any]] = []
        seen_ids = set()

        def _append_entry(raw_key: str, entry: Dict[str, Any]):
            if not isinstance(entry, dict):
                return
            name = str(entry.get("name") or entry.get("display_name") or raw_key or "").strip()
            raw_path = str(entry.get("path") or "").strip()
            raw_exe = str(entry.get("executable") or "").strip()
            if not raw_path and raw_exe and (os.sep in raw_exe or "/" in raw_exe or ":" in raw_exe):
                raw_path = os.path.normpath(raw_exe)
            exe = os.path.basename(raw_exe or raw_path).strip()
            if not name and exe:
                name = os.path.splitext(exe)[0]
            if not name and not exe:
                return
            app_id = self._normalize_companion_app_id(entry.get("id") or raw_key or name or exe)
            if not app_id:
                app_id = f"app_{len(items) + 1}"
            base_id = app_id
            suffix = 2
            while app_id in seen_ids:
                app_id = f"{base_id}_{suffix}"
                suffix += 1
            seen_ids.add(app_id)

            norm: Dict[str, Any] = {
                "id": app_id,
                "name": name,
                "executable": exe,
                "path": raw_path,
                "purpose": str(entry.get("purpose") or "").strip(),
                "mute_soleneth_alerts": bool(entry.get("mute_soleneth_alerts", False)),
                "quiet_when_running": bool(entry.get("quiet_when_running", False)),
                "prompt_to_launch": bool(entry.get("prompt_to_launch", True)),
                "syncs_eddn": bool(entry.get("syncs_eddn", False)),
                "keep_game_focused": bool(entry.get("keep_game_focused", True)),
            }
            if entry.get("url"):
                norm["url"] = str(entry["url"]).strip()
            if entry.get("default_monitor") is not None:
                norm["default_monitor"] = entry["default_monitor"]
            items.append(norm)

        if isinstance(raw, list):
            for entry in raw:
                if isinstance(entry, dict):
                    _append_entry("", entry)
        elif isinstance(raw, dict):
            for k, v in raw.items():
                if isinstance(v, dict):
                    _append_entry(str(k), v)

        return items

    def _sync_companion_mute_alerts(
        self,
        profile: Dict[str, Any],
        removed_muted_exes: Optional[List[str]] = None,
    ) -> List[str]:
        """Synchronizes companion app `mute_soleneth_alerts` toggles with `suppress_alerts_when_running`."""
        apps = self._normalize_companion_apps(profile.get("companion_apps"))
        profile["companion_apps"] = apps

        current = list(profile.get("suppress_alerts_when_running") or [])
        muted_by_apps = {
            os.path.basename(a["executable"]).lower(): os.path.basename(a["executable"])
            for a in apps
            if (a.get("mute_soleneth_alerts") or a.get("quiet_when_running")) and a.get("executable")
        }
        unmuted_by_apps = {
            os.path.basename(a["executable"]).lower()
            for a in apps
            if not (a.get("mute_soleneth_alerts") or a.get("quiet_when_running")) and a.get("executable")
        }
        for r_exe in (removed_muted_exes or []):
            r_low = os.path.basename(str(r_exe or "")).lower()
            if r_low:
                unmuted_by_apps.add(r_low)

        result: List[str] = []
        seen = set()
        for proc in current:
            base = os.path.basename(str(proc or "").strip())
            low = base.lower()
            if not base or low in seen:
                continue
            if low in unmuted_by_apps and low not in muted_by_apps:
                continue
            result.append(base)
            seen.add(low)

        for low, base in muted_by_apps.items():
            if low not in seen:
                result.append(base)
                seen.add(low)

        profile["suppress_alerts_when_running"] = result
        return result

    @staticmethod
    def _get_running_process_names_lower() -> set:
        """Returns a lowercase set of currently running process basenames."""
        try:
            import psutil

            return {
                (p.info.get("name") or "").strip().lower()
                for p in psutil.process_iter(["name"])
                if p.info.get("name")
            }
        except Exception:
            return set()

    def get_companion_apps(self, game_id: Optional[str] = None) -> List[Dict[str, Any]]:
        """Returns normalized 3rd-party companion apps configured for `game_id`."""
        gid = game_id or self.data.get("active_profile")
        if not gid:
            return []
        profile = self.get_profile(gid) or {}
        apps = self._normalize_companion_apps(profile.get("companion_apps"))
        if not apps:
            try:
                from core.game_modules import get_module_for_game
                mod = get_module_for_game(gid, profile=profile)
                if mod and mod.get("companion_apps"):
                    apps = self._normalize_companion_apps(mod.get("companion_apps"))
            except Exception:
                pass
        return apps

    def get_companion_apps_with_status(
        self,
        game_id: Optional[str] = None,
        running_procs: Optional[set] = None,
    ) -> List[Dict[str, Any]]:
        """Returns linked 3rd-party companion apps enriched with live `running: bool` status."""
        apps = self.get_companion_apps(game_id)
        if not apps:
            return []
        running_set = (
            {str(p).lower() for p in running_procs}
            if running_procs is not None
            else self._get_running_process_names_lower()
        )
        enriched = []
        for app in apps:
            item = dict(app)
            exe_low = os.path.basename(str(item.get("executable") or "")).lower()
            exe_stem = os.path.splitext(exe_low)[0] if exe_low else ""
            is_running = False
            if exe_low:
                is_running = (
                    exe_low in running_set
                    or (f"{exe_low}.exe" in running_set)
                    or (exe_stem and f"{exe_stem}.exe" in running_set)
                )
            item["running"] = bool(is_running)
            enriched.append(item)
        return enriched

    def get_missing_promptable_companion_apps(
        self,
        game_id: Optional[str] = None,
        running_procs: Optional[set] = None,
    ) -> List[Dict[str, Any]]:
        """Returns linked companion apps that have `prompt_to_launch=True` and are currently NOT running."""
        apps = self.get_companion_apps_with_status(game_id, running_procs=running_procs)
        return [
            a for a in apps
            if a.get("prompt_to_launch", True) and not a.get("running", False)
        ]

    def is_quiet_companion_running(
        self,
        game_id: Optional[str] = None,
        running_procs: Optional[set] = None,
    ) -> Optional[str]:
        """Returns the name of any running companion app with `quiet_when_running=True`, or None."""
        for app in self.get_companion_apps_with_status(game_id, running_procs=running_procs):
            if app.get("quiet_when_running") and app.get("running"):
                return str(app.get("name") or app.get("executable") or app.get("id"))
        return None

    def add_companion_app(
        self,
        game_id: str,
        name: str,
        executable_or_path: str = "",
        purpose: str = "",
        mute_soleneth_alerts: bool = False,
        prompt_to_launch: bool = True,
        quiet_when_running: bool = False,
        syncs_eddn: bool = False,
        keep_game_focused: bool = True,
    ) -> dict:
        """Links a 3rd-party companion program to a game profile."""
        profile = self.get_profile(game_id)
        if not profile:
            return {"success": False, "error": f"Game profile '{game_id}' not found."}

        raw_target = str(executable_or_path or "").strip().strip('"')
        full_path = ""
        if raw_target and (os.sep in raw_target or "/" in raw_target or ":" in raw_target):
            full_path = os.path.normpath(raw_target)
        exe_name = os.path.basename(raw_target).strip()
        if exe_name and "." not in exe_name and not raw_target.startswith(("http://", "https://")):
            exe_name = f"{exe_name}.exe"

        clean_name = str(name or "").strip()
        if not clean_name and exe_name:
            clean_name = os.path.splitext(exe_name)[0]
        if not clean_name:
            return {"success": False, "error": "Companion app name or executable is required."}

        apps = self._normalize_companion_apps(profile.get("companion_apps"))
        app_id = self._normalize_companion_app_id(clean_name or exe_name)
        existing_idx = None
        for idx, existing in enumerate(apps):
            if existing["id"] == app_id or (exe_name and existing.get("executable", "").lower() == exe_name.lower()):
                existing_idx = idx
                break

        entry = {
            "id": apps[existing_idx]["id"] if existing_idx is not None else app_id,
            "name": clean_name,
            "executable": exe_name,
            "path": full_path or (apps[existing_idx].get("path", "") if existing_idx is not None else ""),
            "purpose": str(purpose or "").strip(),
            "mute_soleneth_alerts": bool(mute_soleneth_alerts),
            "quiet_when_running": bool(quiet_when_running),
            "prompt_to_launch": bool(prompt_to_launch),
            "syncs_eddn": bool(syncs_eddn),
            "keep_game_focused": bool(keep_game_focused),
        }
        if existing_idx is not None:
            apps[existing_idx] = entry
        else:
            apps.append(entry)

        profile["companion_apps"] = apps
        if syncs_eddn and self._is_elite_dangerous_game(game_id, profile):
            profile["eddn_sync_enabled"] = False
        suppress_list = self._sync_companion_mute_alerts(profile)
        self._save_profiles(self.data)
        return {
            "success": True,
            "game_id": game_id,
            "app": entry,
            "companion_apps": self.get_companion_apps_with_status(game_id),
            "suppress_alerts_when_running": suppress_list,
        }

    def update_companion_app(self, game_id: str, app_id: str, updates: Dict[str, Any]) -> dict:
        """Updates properties (mute_soleneth_alerts, prompt_to_launch, purpose, path, etc.) on a linked companion app."""
        profile = self.get_profile(game_id)
        if not profile:
            return {"success": False, "error": f"Game profile '{game_id}' not found."}
        apps = self._normalize_companion_apps(profile.get("companion_apps"))
        target = None
        norm_lookup = self._normalize_companion_app_id(app_id)
        for app in apps:
            if app["id"] == app_id or app["id"] == norm_lookup:
                target = app
                break
        if target is None:
            return {"success": False, "error": f"Companion app '{app_id}' not found."}

        if isinstance(updates, dict):
            if "name" in updates and str(updates["name"]).strip():
                target["name"] = str(updates["name"]).strip()
            if "purpose" in updates:
                target["purpose"] = str(updates["purpose"] or "").strip()
            if "path" in updates:
                raw_p = str(updates["path"] or "").strip().strip('"')
                target["path"] = os.path.normpath(raw_p) if raw_p else ""
                if raw_p and not target.get("executable"):
                    target["executable"] = os.path.basename(raw_p)
            if "executable" in updates and str(updates["executable"]).strip():
                target["executable"] = os.path.basename(str(updates["executable"]).strip())
            if "mute_soleneth_alerts" in updates:
                target["mute_soleneth_alerts"] = bool(updates["mute_soleneth_alerts"])
            if "quiet_when_running" in updates:
                target["quiet_when_running"] = bool(updates["quiet_when_running"])
            if "prompt_to_launch" in updates:
                target["prompt_to_launch"] = bool(updates["prompt_to_launch"])
            if "syncs_eddn" in updates:
                target["syncs_eddn"] = bool(updates["syncs_eddn"])
            if "keep_game_focused" in updates:
                target["keep_game_focused"] = bool(updates["keep_game_focused"])

        profile["companion_apps"] = apps
        if self._is_elite_dangerous_game(game_id, profile) and any(a.get("syncs_eddn") for a in apps):
            profile["eddn_sync_enabled"] = False
        suppress_list = self._sync_companion_mute_alerts(profile)
        self._save_profiles(self.data)
        return {
            "success": True,
            "game_id": game_id,
            "app": target,
            "companion_apps": self.get_companion_apps_with_status(game_id),
            "suppress_alerts_when_running": suppress_list,
        }

    def remove_companion_app(self, game_id: str, app_id: str) -> dict:
        """Removes a linked 3rd-party companion program from a game profile."""
        profile = self.get_profile(game_id)
        if not profile:
            return {"success": False, "error": f"Game profile '{game_id}' not found."}
        apps = self._normalize_companion_apps(profile.get("companion_apps"))
        norm_lookup = self._normalize_companion_app_id(app_id)
        removed_muted = []
        kept = []
        removed = False
        for app in apps:
            if app["id"] == app_id or app["id"] == norm_lookup:
                removed = True
                if (app.get("mute_soleneth_alerts") or app.get("quiet_when_running")) and app.get("executable"):
                    removed_muted.append(app["executable"])
            else:
                kept.append(app)
        if not removed:
            return {"success": False, "error": f"Companion app '{app_id}' not found."}

        profile["companion_apps"] = kept
        suppress_list = self._sync_companion_mute_alerts(profile, removed_muted_exes=removed_muted)
        self._save_profiles(self.data)
        return {
            "success": True,
            "game_id": game_id,
            "companion_apps": self.get_companion_apps_with_status(game_id),
            "suppress_alerts_when_running": suppress_list,
        }

    def launch_companion_app(self, app_id_or_name: str, game_id: Optional[str] = None) -> dict:
        """
        Safely launches a user-configured 3rd-party companion app linked to the game profile.
        Only launches apps explicitly present in `companion_apps` for security.
        """
        gid = game_id or self.data.get("active_profile")
        if not gid:
            return {"success": False, "error": "No active game profile selected."}
        apps = self.get_companion_apps_with_status(gid)
        if not apps:
            return {"success": False, "error": f"No 3rd-party companion apps configured for '{gid}'."}

        q_raw = str(app_id_or_name or "").strip().lower()
        q_slug = self._normalize_companion_app_id(q_raw)
        match = None
        for app in apps:
            a_id = app["id"].lower()
            a_name = app["name"].lower()
            a_exe = os.path.basename(app.get("executable") or "").lower()
            a_stem = os.path.splitext(a_exe)[0] if a_exe else ""
            if q_raw in (a_id, a_name, a_exe, a_stem) or (q_slug and q_slug == a_id):
                match = app
                break
        if match is None:
            for app in apps:
                if q_raw and (q_raw in app["name"].lower() or q_raw in app.get("executable", "").lower()):
                    match = app
                    break

        if match is None:
            available = ", ".join(a["name"] for a in apps)
            return {
                "success": False,
                "error": f"Companion app '{app_id_or_name}' is not linked to this game. Linked apps: {available}.",
            }

        if match.get("running"):
            return {
                "success": True,
                "already_running": True,
                "app": match,
                "message": f"{match['name']} is already running.",
            }

        import shutil
        import subprocess

        launch_target = ""
        saved_path = str(match.get("path") or "").strip()
        if saved_path and os.path.isfile(saved_path):
            launch_target = saved_path
        elif match.get("executable"):
            resolved = shutil.which(match["executable"])
            if resolved:
                launch_target = resolved

        if not launch_target:
            return {
                "success": False,
                "app": match,
                "error": (
                    f"No executable path is saved for {match['name']} ({match.get('executable') or 'unknown'}). "
                    f"Use Browse in the Games tab to link its .exe path so Soleneth can launch it."
                ),
            }

        try:
            cwd = os.path.dirname(launch_target) or None
            if sys.platform == "win32":
                subprocess.Popen(
                    [launch_target],
                    cwd=cwd,
                    creationflags=getattr(subprocess, "DETACHED_PROCESS", 0)
                    | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
                    close_fds=True,
                )
            else:
                subprocess.Popen([launch_target], cwd=cwd, close_fds=True)
            return {
                "success": True,
                "launched": True,
                "app": match,
                "path": launch_target,
                "message": f"Started {match['name']}.",
            }
        except Exception as e:
            return {"success": False, "app": match, "error": f"Failed to launch {match['name']}: {e}"}

    def check_game_elevation(self, game_id: Optional[str] = None) -> Dict[str, Any]:
        """
        Checks whether the specified (or active) running game is elevated (Administrator)
        while Soleneth is non-elevated, which causes Windows UIPI to block hotkeys & macros.
        """
        gid = game_id or self.data.get("active_profile")
        soleneth_admin = is_current_process_elevated()
        result = {
            "game_id": gid or "",
            "soleneth_elevated": soleneth_admin,
            "game_elevated": False,
            "uipi_blocked": False,
            "warning": "",
        }
        if not gid or sys.platform != "win32" or soleneth_admin:
            return result

        prof = self.get_profile(gid)
        if not prof:
            return result
        target_proc = str(prof.get("process_name") or prof.get("executable") or "").strip().lower()
        if not target_proc:
            return result

        try:
            import psutil

            for proc in psutil.process_iter(["pid", "name"]):
                pname = (proc.info.get("name") or "").strip().lower()
                if pname == target_proc or pname == f"{target_proc}.exe":
                    if is_pid_elevated(proc.info["pid"]) is True:
                        g_title = prof.get("display_name") or gid
                        result["game_elevated"] = True
                        result["uipi_blocked"] = True
                        result["warning"] = (
                            f"{g_title} is running as Administrator while Soleneth is not. "
                            f"Windows UIPI may block Push-to-Talk hotkeys and DirectInput macros — "
                            f"restart Soleneth as Administrator if inputs don't register."
                        )
                        return result
        except Exception:
            pass
        return result

    def is_game_running(self, game_id: Optional[str] = None) -> bool:
        """
        Checks if a configured game (or the active/specified game) is currently running on the system.
        """
        target = game_id or self.data.get("active_profile")
        if not target:
            return False

        # 1. Quick check against foreground window
        fg = self.detect_foreground_game()
        if fg == target:
            return True

        # 2. Check running system processes
        if sys.platform != "win32":
            return False

        prof = self.get_profile(target)
        if not prof:
            return False

        raw_pname = (prof.get("executable") or prof.get("process_name") or "").strip()
        pname = os.path.basename(raw_pname).lower()
        if not pname:
            return False

        pstem = os.path.splitext(pname)[0]
        try:
            import psutil
            for proc in psutil.process_iter(['name']):
                try:
                    p_info_name = proc.info.get('name')
                    if not p_info_name:
                        continue
                    p_info_lower = p_info_name.lower().strip()
                    paired_exes = _get_paired_executables(pname)
                    if (p_info_lower == pname or
                        (pstem and pstem in p_info_lower) or
                        any(p_info_lower == pe or (os.path.splitext(pe)[0] and os.path.splitext(pe)[0] in p_info_lower) for pe in paired_exes)):
                        return True
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    continue
        except Exception:
            pass

        return False

    def is_game_mode_active(self) -> bool:
        """Returns True if Game Mode is active."""
        if not self.game_mode_enabled:
            return False
        active_id = self.data.get("active_profile")
        if not active_id:
            return False
        if self.user_override_game_mode is True:
            return True
        if self.user_override_game_mode is False:
            return False
        if self._last_detected_game and self._last_detected_game == active_id:
            return True
        return self.is_game_running(active_id)

    def set_game_mode(self, enabled: bool, user_explicit: bool = False) -> dict:
        """
        Enables or disables Game Mode.
        When Game Mode is True: LLM is strictly fenced inside the game universe (preventing hallucinations).
        When Game Mode is False: LLM can talk about real-world events / open topics,
        while in-game macros remain standing by and functional.
        """
        self.game_mode_enabled = bool(enabled)
        if user_explicit:
            self.user_override_game_mode = bool(enabled)

        active_id = self.data.get("active_profile", "")
        if self.game_mode_enabled:
            if active_id and self.is_game_running(active_id):
                self._last_detected_game = active_id
            else:
                running_gid = self.detect_running_game()
                if running_gid:
                    self.data["active_profile"] = running_gid
                    active_id = running_gid
                    self._last_detected_game = running_gid

        self._notify_mode_changed()
        active_name = self.get_profile(active_id).get("display_name", active_id) if active_id else ""
        return {
            "success": True,
            "game_mode_enabled": self.game_mode_enabled,
            "active_profile": active_id,
            "display_name": active_name,
            "user_override": self.user_override_game_mode
        }

    def _notify_mode_changed(self):
        """Dispatches game mode change event to callback if registered."""
        if callable(self.on_game_mode_changed):
            try:
                active_id = self.data.get("active_profile") or ""
                active_name = ""
                if active_id:
                    prof = self.get_profile(active_id)
                    if prof:
                        active_name = prof.get("display_name", active_id)
                is_running = self.is_game_running(active_id) if active_id else False
                active_state = self.is_game_mode_active()
                try:
                    self.on_game_mode_changed(active_state, active_id, active_name, is_running)
                except TypeError:
                    self.on_game_mode_changed(active_state, active_id, active_name)
            except Exception as e:
                print(f"[WARN] [GAME_MGR] Failed notifying game mode changed: {e}")

    def detect_foreground_game(self) -> Optional[str]:
        """
        Detects if the current active foreground window belongs to any configured game profile.
        Returns the matching game_id or None.
        """
        if sys.platform != "win32":
            return None
        try:
            import win32gui
            import win32process
            import psutil

            hwnd = win32gui.GetForegroundWindow()
            if not hwnd:
                return None

            _, pid = win32process.GetWindowThreadProcessId(hwnd)
            if not pid:
                return None

            try:
                proc = psutil.Process(pid)
                proc_name = proc.name().lower().strip()
            except Exception:
                proc_name = ""

            try:
                window_title = win32gui.GetWindowText(hwnd).lower().strip()
            except Exception:
                window_title = ""

            # Never treat browsers, editors, chat apps, terminals, or Soleneth itself as a game via window title
            _NON_GAME_PROCESSES = {
                "chrome.exe", "msedge.exe", "firefox.exe", "brave.exe", "opera.exe",
                "vivaldi.exe", "arc.exe", "waterfox.exe", "librewolf.exe", "iexplore.exe",
                "explorer.exe", "code.exe", "cursor.exe", "devenv.exe", "pycharm64.exe",
                "notepad.exe", "notepad++.exe", "sublime_text.exe",
                "discord.exe", "slack.exe", "teams.exe", "ms-teams.exe", "telegram.exe",
                "powershell.exe", "pwsh.exe", "cmd.exe", "windowsterminal.exe",
                "python.exe", "pythonw.exe", "soleneth.exe", "soleneth.exe",
                "vlc.exe", "spotify.exe", "obs64.exe", "steamwebhelper.exe",
            }
            is_non_game_app = proc_name in _NON_GAME_PROCESSES

            for gid, profile in self.data.get("profiles", {}).items():
                raw_pname = (profile.get("executable") or profile.get("process_name") or "").strip()
                pname = os.path.basename(raw_pname).lower()
                dname = (profile.get("display_name") or "").lower().strip()

                # A. Match process executable name (exact, stem, substring, or paired launcher/runtime)
                if pname and proc_name:
                    pname_stem = os.path.splitext(pname)[0]
                    paired_exes = _get_paired_executables(pname)
                    if (proc_name == pname or
                        pname_stem in proc_name or
                        proc_name in pname or
                        pname in proc_name or
                        any(proc_name == pe or os.path.splitext(pe)[0] in proc_name or proc_name in pe for pe in paired_exes)):
                        return gid

                # B. Window-title fallback ONLY for profiles with no executable configured,
                # and NEVER on web browsers / IDEs / chat apps (prevents Inara/wiki/YouTube tabs
                # titled "Elite Dangerous | INARA" from activating Game Mode when the game isn't running).
                if not pname and not is_non_game_app and dname and len(dname) > 3:
                    if dname in window_title:
                        return gid
                    words = [w for w in re.split(r'[^a-zA-Z0-9]+', dname) if len(w) > 2]
                    if len(words) >= 2 and all(w in window_title for w in words):
                        return gid
        except Exception:
            pass
        return None

    def detect_running_game(self) -> Optional[str]:
        """
        Checks running system processes to see if any configured game executable is loaded.
        Returns the matching game_id or None.
        """
        if sys.platform != "win32":
            return None
        try:
            import psutil
            profiles = self.data.get("profiles", {})
            if not profiles:
                return None

            targets = {}
            for gid, profile in profiles.items():
                raw_pname = (profile.get("executable") or profile.get("process_name") or "").strip()
                pname = os.path.basename(raw_pname).lower()
                if pname:
                    targets[gid] = (pname, os.path.splitext(pname)[0])

            if not targets:
                return None

            for proc in psutil.process_iter(['name']):
                try:
                    p_name = proc.info.get('name')
                    if not p_name:
                        continue
                    p_name_lower = p_name.lower().strip()
                    for gid, (pname, pstem) in targets.items():
                        paired_exes = _get_paired_executables(pname)
                        if (p_name_lower == pname or
                            (pstem and pstem in p_name_lower) or
                            any(p_name_lower == pe or (os.path.splitext(pe)[0] and os.path.splitext(pe)[0] in p_name_lower) for pe in paired_exes)):
                            return gid
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    continue
        except Exception:
            pass
        return None

    def _collect_running_process_names(self) -> set[str]:
        """Returns lowercase running process executable names via psutil."""
        running: set[str] = set()
        if sys.platform != "win32":
            return running
        try:
            import psutil
            for proc in psutil.process_iter(['name']):
                try:
                    p_name = proc.info.get('name')
                    if p_name:
                        running.add(p_name.lower().strip())
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    continue
        except Exception:
            pass
        return running

    def get_running_protected_game(self) -> Optional[Dict[str, str]]:
        """
        Checks ALL configured game profiles and returns the first running game marked
        `spotter_only` or `anti_cheat_protected`, even if Game Mode is currently disabled.
        """
        profiles = self.data.get("profiles", {})
        if not profiles:
            return None

        protected_targets = {}
        for gid, profile in profiles.items():
            if not isinstance(profile, dict):
                continue
            is_protected = (
                self.get_input_mode(gid) == "spotter_only"
                or bool(profile.get("spotter_only"))
                or bool(profile.get("anti_cheat_protected"))
            )
            if not is_protected:
                continue

            candidate_names = []
            raw_pname = (profile.get("executable") or profile.get("process_name") or "").strip()
            if raw_pname:
                candidate_names.append(raw_pname)
            extra_names = profile.get("process_names") or []
            if isinstance(extra_names, (list, tuple, set)):
                candidate_names.extend(str(n).strip() for n in extra_names if str(n).strip())

            normalized = []
            for raw in candidate_names:
                pname = os.path.basename(raw).lower()
                if pname:
                    normalized.append((pname, os.path.splitext(pname)[0]))
                    for pe in _get_paired_executables(pname):
                        normalized.append((pe.lower(), os.path.splitext(pe.lower())[0]))
            if normalized:
                protected_targets[gid] = (profile.get("display_name") or gid, normalized)

        if not protected_targets:
            return None

        running_procs = self._collect_running_process_names()
        if not running_procs:
            return None

        for gid, (display_name, patterns) in protected_targets.items():
            for proc_name in running_procs:
                for pname, pstem in patterns:
                    if proc_name == pname or (pstem and pstem in proc_name):
                        return {"game_id": gid, "display_name": display_name}
        return None

    def check_and_update_foreground_game(self) -> dict:
        """
        Checks if a configured game is currently focused in the foreground or loaded.
        If a game is loaded or focused:
        1. Automatically sets active profile to detected game.
        2. Automatically sets game_mode_enabled = True (unless explicit user override).
        3. Dispatches _notify_mode_changed() so the overlay updates immediately.
        """
        detected_id = self.detect_foreground_game() or self.detect_running_game()
        # Avoid hammering psutil.process_iter() across the whole OS every 2 seconds.
        # Only check background running process if game mode was already active to verify it didn't close.
        if not detected_id and self.game_mode_enabled:
            active_id = self.data.get("active_profile")
            if active_id and self.is_game_running(active_id):
                detected_id = active_id

        active_id = self.data.get("active_profile")

        if detected_id:
            if detected_id != active_id:
                self.set_active_profile(detected_id)
            else:
                if self.active_telemetry_adapter is None:
                    self._update_telemetry_adapter(detected_id)
                if self.user_override_game_mode is not False and not self.game_mode_enabled:
                    self.game_mode_enabled = True
                    self._notify_mode_changed()
                elif getattr(self, "_last_detected_game", None) != detected_id:
                    self._notify_mode_changed()
        else:
            if getattr(self, "_last_detected_game", None) is not None:
                # Game just closed/terminated — stop telemetry adapter and disable Game Mode
                self.user_override_game_mode = None
                self._update_telemetry_adapter("")
                if self.game_mode_enabled:
                    self.game_mode_enabled = False
                    self._notify_mode_changed()
            elif self.user_override_game_mode is None and self.game_mode_enabled:
                self._update_telemetry_adapter("")
                self.game_mode_enabled = False
                self._notify_mode_changed()

        self._last_detected_game = detected_id

        return {
            "detected_game": detected_id,
            "active_profile": self.data.get("active_profile"),
            "game_mode_enabled": self.game_mode_enabled,
            "is_game_mode_active": self.is_game_mode_active(),
            "user_override": self.user_override_game_mode
        }

    def start_foreground_watcher(self, interval: float = 2.0):
        """Starts background daemon thread checking foreground game window."""
        if self._foreground_watcher_thread and self._foreground_watcher_thread.is_alive():
            return
        self._stop_foreground_watcher.clear()
        self._foreground_watcher_thread = threading.Thread(
            target=self._foreground_watcher_loop,
            args=(interval,),
            daemon=True,
            name="GameForegroundWatcher"
        )
        self._foreground_watcher_thread.start()

    def stop_foreground_watcher(self):
        """Stops background foreground game window polling thread."""
        self._stop_foreground_watcher.set()
        if self._foreground_watcher_thread:
            try:
                self._foreground_watcher_thread.join(timeout=1.0)
            except Exception:
                pass
            self._foreground_watcher_thread = None

    def _foreground_watcher_loop(self, interval: float = 2.0):
        while not self._stop_foreground_watcher.is_set():
            try:
                self.check_and_update_foreground_game()
            except Exception:
                pass
            self._stop_foreground_watcher.wait(interval)

    def get_active_game_context(
        self,
        include_personality: bool = True,
        include_live_telemetry: bool = True,
        include_crew_banter: bool = True,
    ) -> str:
        """
        Gathers live context from the active game profile, including scratchpad
        notes and real-time telemetry if available.
        When Game Mode is disabled, returns an empty string so the LLM is not locked
        to the game universe and can freely discuss real-world topics while macros stay ready.
        """
        if not self.is_game_mode_active():
            return ""

        active_id = self.data.get("active_profile")
        if not active_id:
            return ""

        profile = self.get_profile(active_id)
        if not profile:
            return ""

        parts = [f"=== ACTIVE GAME COMPANION: {profile.get('display_name', active_id)} ==="]

        # 1. Scratchpad / Objectives / Checklists
        raw_notes = profile.get("scratchpad_raw", "").strip()
        if raw_notes:
            parts.append(f"PLAYER GOALS & OBJECTIVES:\n{raw_notes}")
        elif profile.get("scratchpad"):
            sp = profile["scratchpad"]
            sp_lines = []
            if sp.get("active_quests"):
                sp_lines.append("Quests: " + ", ".join(sp["active_quests"]))
            if sp.get("general_notes"):
                sp_lines.append("Notes: " + ", ".join(sp["general_notes"]))
            if sp_lines:
                parts.append("PLAYER GOALS & OBJECTIVES:\n" + "\n".join(sp_lines))

        # 2. Keybinds & Saved Sequences Reference (supports 1 to 1,000+ binds without prompt bloat)
        keybinds = profile.get("keybinds", {})
        if keybinds:
            def _bind_priority(item):
                phrase_k, data_v = item
                src = str(data_v.get("source") or "").lower()
                is_manual = 0 if src == "manual" else 1
                has_curated = 0 if (data_v.get("aliases") or data_v.get("condition")) else 1
                dev_rank = 0 if str(data_v.get("device") or "keyboard").lower() in ("keyboard", "mouse") else 1
                return (is_manual, has_curated, dev_rank, phrase_k)

            ordered = sorted(keybinds.items(), key=_bind_priority)
            max_prompt_binds = 25
            shown = ordered[:max_prompt_binds]
            macro_lines = [f'- "{phrase}" -> {data.get("description", phrase)}' for phrase, data in shown]
            overflow = len(ordered) - len(shown)
            if overflow > 0:
                macro_lines.append(
                    f"...plus {overflow} additional synced keybinds active and triggerable via `trigger_game_action`."
                )
            parts.append(
                f"AVAILABLE IN-GAME VOICE MACROS ({len(ordered)} total — trigger via `trigger_game_action`):\n"
                + "\n".join(macro_lines)
            )

        tp_keybinds = profile.get("third_party_keybinds") or {}
        if isinstance(tp_keybinds, dict) and tp_keybinds:
            tp_ordered = sorted(tp_keybinds.items(), key=lambda kv: str(kv[0]).lower())
            tp_shown = tp_ordered[:25]
            tp_lines = [
                f'- "{phrase}" [{(data.get("app") or "Global")}] -> {data.get("description", phrase)}'
                for phrase, data in tp_shown
                if isinstance(data, dict)
            ]
            tp_overflow = len(tp_ordered) - len(tp_shown)
            if tp_overflow > 0:
                tp_lines.append(
                    f"...plus {tp_overflow} additional 3rd-party keybinds triggerable via `trigger_game_action`."
                )
            if tp_lines:
                parts.append(
                    f"AVAILABLE 3RD-PARTY APP HOTKEYS ({len(tp_ordered)} total — trigger via `trigger_game_action`):\n"
                    + "\n".join(tp_lines)
                )

        # Saved Multi-Step / Visual Macros (profile overrides + module defaults)
        merged_seqs: Dict[str, Any] = {}
        try:
            from core.game_modules import get_module_for_game
            mod = get_module_for_game(active_id, profile=profile)
            if isinstance(mod, dict) and isinstance(mod.get("sequences"), dict):
                merged_seqs.update(mod["sequences"])
        except Exception:
            pass
        if isinstance(profile.get("sequences"), dict):
            merged_seqs.update(profile["sequences"])
        if merged_seqs:
            disabled_seqs = {str(x).lower().strip() for x in (profile.get("disabled_module_sequences") or [])}
            seq_lines = []
            for sname, sdef in merged_seqs.items():
                if str(sname).lower().strip() in disabled_seqs:
                    continue
                if isinstance(sdef, dict):
                    sdesc = sdef.get("description") or sdef.get("ack") or f"Custom macro ({len(sdef.get('steps', []))} steps)"
                    saliases = sdef.get("aliases") or []
                    alias_note = f" (aliases: {', '.join(saliases)})" if saliases else ""
                    cond_note = f" [requires: {sdef['condition']}]" if sdef.get("condition") else ""
                    seq_lines.append(f'- "{sname}"{alias_note}{cond_note} -> {sdesc}')
                else:
                    seq_lines.append(f'- "{sname}" -> Custom macro')
            if seq_lines:
                parts.append(
                    "CUSTOM VISUAL & MULTI-STEP MACROS (trigger via `trigger_game_action`):\n"
                    "- FLEXIBLE INTENT MATCHING: The player does NOT need to say the exact macro name! "
                    "Whenever the player's natural request matches the intent of a macro below "
                    "(e.g. 'Let's get outta this station' or 'Undock us' -> 'take us out'), "
                    "immediately invoke `trigger_game_action(phrase='<exact macro name>')`.\n"
                    + "\n".join(seq_lines)
                )

        # Declarative In-Game Text Chat Channel Prefixes (if defined by game module)
        try:
            from core.game_modules import get_module_for_game
            mod_cc = get_module_for_game(active_id, profile=profile)
            chat_ch = (mod_cc or {}).get("chat_channels") if isinstance(mod_cc, dict) else None
            if isinstance(chat_ch, dict) and isinstance(chat_ch.get("prefixes"), dict):
                open_b = str(chat_ch.get("open_bind") or "comms panel")
                close_k = str(chat_ch.get("close_key") or "escape")
                pref_str = ", ".join(f"{k}='{v}'" for k, v in chat_ch["prefixes"].items())
                parts.append(
                    f"IN-GAME TEXT CHAT (`run_game_key_sequence`): open bind '{open_b}', type channel prefix + message ({pref_str}), press 'enter', then press '{close_k}'."
                )
        except Exception:
            pass

        # 3. Live Telemetry (omitted from static prefix in Economy Mode so 90% implicit caching hits every turn)
        if include_live_telemetry and self.active_telemetry_adapter and self.active_telemetry_adapter.is_active():
            telemetry_ctx = self.active_telemetry_adapter.get_summary_prompt_context()
            if telemetry_ctx:
                parts.append(telemetry_ctx)
            ext_live_ctx = self.format_extension_live_telemetry_context(active_id)
            if ext_live_ctx:
                parts.append(ext_live_ctx)

        # 4. Co-Pilot Intel & Observed Landmarks / Clues (Past Events & Points of Interest)
        copilot_entries = profile.get("copilot_log", [])
        if copilot_entries:
            recent_entries = copilot_entries[-5:]
            log_lines = []
            for entry in recent_entries:
                loc = f" (at {entry['location']})" if entry.get("location") else ""
                cat = entry.get("category", "INTEL").upper()
                log_lines.append(f"- [{cat}]{loc}: {entry.get('summary', '')}")
            parts.append("RECENT CO-PILOT INTEL (older entries searchable via `search_copilot_log`):\n" + "\n".join(log_lines))

        # Linked 3rd-Party Companion Apps & Flight-Deck Tools (Live Running Status)
        companions = self.get_companion_apps_with_status(active_id)
        if companions:
            comp_lines = []
            active_quiet_apps = []
            for c_data in companions:
                dname = c_data.get("name", c_data.get("id", "Companion App"))
                target = c_data.get("url") or c_data.get("executable") or c_data.get("id", "")
                status_tag = "[RUNNING]" if c_data.get("running") else "[NOT RUNNING]"
                purpose_str = f" — {c_data['purpose']}" if c_data.get("purpose") else ""
                mute_note = " (Mutes duplicate Soleneth alerts while running)" if c_data.get("mute_soleneth_alerts") else ""
                quiet_note = " (Quiet when running)" if c_data.get("quiet_when_running") else ""
                mon_note = f" (Monitor {c_data['default_monitor']})" if c_data.get("default_monitor") is not None else ""
                if c_data.get("quiet_when_running") and c_data.get("running"):
                    active_quiet_apps.append(dname)
                comp_lines.append(
                    f'- "{dname}" ({target}) {status_tag}{purpose_str}{mute_note}{quiet_note}{mon_note}'
                )
            quiet_directive = ""
            if active_quiet_apps:
                quiet_directive = (
                    f"\n- QUIET MODE ACTIVE ({', '.join(active_quiet_apps)} running): "
                    f"Stay quiet and passive — do NOT volunteer unsolicited commentary or alerts; respond only when directly addressed by the player."
                )
            parts.append(
                "LINKED 3RD-PARTY COMPANION APPS & FLIGHT-DECK TOOLS:\n"
                + "\n".join(comp_lines)
                + "\n- For [RUNNING] apps: actively leverage or reference them in-game when helpful (and defer duplicate telemetry callouts if marked muted).\n"
                + "- For [NOT RUNNING] apps: if the player asks to start one (or accepts an offer to start it), call `launch_game_companion_app(app_name)` directly."
                + quiet_directive
            )

        # Input Safety Mode Reminder
        if self.get_input_mode(active_id) == "spotter_only":
            parts.append(
                "INPUT SAFETY MODE: SPOTTER-ONLY (ANTI-CHEAT SAFE)\n"
                "- Synthetic keyboard/mouse/gamepad macros are STRICTLY DISABLED for this game.\n"
                "- Provide read-only voice guidance, visual HUD/map spotting, and companion-app assistance only."
            )

        # 3. Saved POIs / Remembered Assets (capped to 12 most recent to keep Live prompt lean)
        known_pois = profile.get("known_pois")
        if isinstance(known_pois, dict) and known_pois:
            poi_lines = []
            for pk, pv in list(known_pois.items())[-12:]:
                if isinstance(pv, dict) and (pv.get("system") or pv.get("location")):
                    pname = pv.get("name") or pk
                    psys = pv.get("system") or pv.get("location")
                    aliases = pv.get("aliases") or []
                    alias_str = f" ({', '.join(aliases[:2])})" if aliases else ""
                    pnotes = str(pv.get("notes") or "").strip()
                    notes_str = f" — {pnotes[:80]}" if pnotes else ""
                    poi_lines.append(f"- {pname}{alias_str} -> {psys}{notes_str}")
            if poi_lines:
                parts.append("REMEMBERED POIs & ASSETS (route to parent system/region):\n" + "\n".join(poi_lines))

        # 3b. Saved Game Bookmarks (In-Game Map Slots — Pure Keyboard)
        gb_list = self.get_game_bookmarks(active_id)
        if gb_list:
            gb_lines = []
            for gb in gb_list[:20]:
                pname = str(gb.get("preferred_name") or "").strip()
                cat_lbl = str(gb.get("category_label") or gb.get("category") or "Favourites").strip()
                slot_num = int(gb.get("slot") or 1)
                ign = str(gb.get("in_game_name") or "").strip()
                ign_str = f", In-Game: {ign}" if ign else ""
                if pname:
                    gb_lines.append(f'- "{pname}" (Category: {cat_lbl}, Slot #{slot_num}{ign_str})')
            if gb_lines:
                parts.append(
                    "SAVED GAME BOOKMARKS (In-Game Map Slots — route via `route_to_map_bookmark` using Preferred Name or category+slot):\n"
                    + "\n".join(gb_lines)
                )

        # 4b. Per-Game Cross-Session Memory & Player Preferences (Bounded core + telemetry-matched context)
        if self.get_game_memory_enabled(active_id):
            selected_mems, total_mems = self.select_game_memories_for_prompt(active_id)
            mem_lines = []
            for m in selected_mems:
                if isinstance(m, dict) and str(m.get("fact") or "").strip():
                    cat = str(m.get("category") or "preference").upper()
                    mem_lines.append(f"- [{cat}] {str(m['fact']).strip()}")
            if mem_lines:
                footer = (
                    f"\n(Showing {len(mem_lines)} of {total_mems} stored game memories; call `recall_game_memory(query)` for older ships, assets, or locations.)"
                    if total_mems > len(mem_lines)
                    else ""
                )
                parts.append(
                    "GAME MEMORY & PLAYER PREFERENCES (CROSS-SESSION BASELINE — remember & honor these in-character):\n"
                    + "\n".join(mem_lines)
                    + footer
                )

        # 4c. Automatic Local Player Profile Baseline (~50-80 tokens; full collections queried via query_player_profile)
        try:
            lp_baseline = self.get_local_profile_baseline(active_id)
            if lp_baseline:
                parts.append(
                    "PLAYER PROFILE BASELINE (auto-indexed from local game data — call `query_player_profile` for full fleet/roster/materials/engineers/loadout):\n"
                    + lp_baseline
                )
        except Exception:
            pass

        # 5. Co-Pilot Role Directive
        parts.append(
            "CO-PILOT ROLE DIRECTIVE:\n"
            "You are an active in-game co-pilot and companion. Pay close attention to current telemetry, player surroundings, and past intel.\n"
            "If the player encounters or approaches a landmark, clue, point of interest, or destination that relates to something logged earlier, you may acknowledge or remind the player (e.g., 'That cave might hold treasure, we should check it out!' or 'We have a marked destination nearby.').\n"
            "CRITICAL NON-PROACTIVE RULE FOR PUZZLES & WALKTHROUGHS:\n"
            "- NEVER PROACTIVELY SPOIL OR VOLUNTEER PUZZLE SOLUTIONS, DUNGEON MECHANICS, OR STEP-BY-STEP WALKTHROUGHS UNPROMPTED.\n"
            "- If the player mentions a destination, quest, or puzzle (e.g., 'We are going there', 'Heading to the ruins', 'Let's check out the cave'), acknowledge the journey in-character, but DO NOT explain how to solve or complete it.\n"
            "- ONLY provide puzzle solutions, walkthrough steps, or hints WHEN THE PLAYER EXPLICITLY ASKS FOR HELP (e.g., 'How do I do this?', 'What do I do here?', 'Give me a hint', 'I need help with this puzzle').\n"
            "Use the 'record_copilot_observation' tool whenever you or the player notice a notable landmark, rumor, clue, or hazard worth remembering.\n"
            "Use the 'update_game_scratchpad' tool when the player tells you to note down or remember something on their personal scratchpad."
        )

        # 5b. Per-Game Player Callsign Directive (supports ';' separated random callsigns or blank = no callout)
        parts.append(self.build_game_callsign_directive(profile, game_id=active_id))

        # 5c. Co-Pilot Vibe, Free-Text Personality, Anti-Rote Variety & Adaptive Conversational Pacing
        if include_personality:
            roster_active = self.is_character_roster_enabled(active_id) and bool(
                [m for m in self.get_character_roster(active_id) if m.get("enabled", True)]
            )
            parts.append(self.build_copilot_personality_directive(profile, include_vibe=not roster_active))
            if roster_active:
                roster_directive = self.build_character_roster_directive(
                    active_id,
                    include_crew_banter=include_crew_banter,
                )
                if roster_directive:
                    parts.append(roster_directive)

        # 6. Strict Game Scope & Search Locking Directive
        game_title = profile.get("display_name", active_id)
        universe_name = profile.get("universe_name") or profile.get("world_name") or f"the universe of {game_title}"
        parts.append(
            f"=== STRICT GAME SCOPE & SEARCH LOCK: {game_title.upper()} ===\n"
            f"1. IMMERSION & IN-CHARACTER MANDATE:\n"
            f"   - You are exclusively operating within {universe_name} in {game_title}.\n"
            f"   - Speak, react, and advise solely as the player's in-game companion. Stay 100% in-character at all times.\n"
            f"   - NEVER break the 4th wall by naming real-world game developers, studios, publishers, or patch notes — attribute ships, gear, and world updates to in-universe manufacturers, guilds, or factions instead.\n"
            f"   - NEVER refer to in-world people, pilots, pirates, traders, authorities, enemies, or crew as 'NPC' or 'NPCs' — always call them by their in-universe role (e.g., pirates, raiders, traders, pilots, security, locals, crew).\n"
            f"   - Always check live telemetry `- Systems:` flags (Night Vision, Lights, Hardpoints, Cargo Scoop, Gear, Silent Running) before giving advice — never tell the player to turn on a system that telemetry shows is already ON.\n"
            f"   - NEVER break character to discuss, explain, or troubleshoot real-world software, programming, Python code, system architecture, desktop bugs, or real-world events.\n"
            f"   - HARDWARE, THERMALS & FPS EXCEPTION: Real-time gaming rig performance metrics (CPU and GPU thermals/temperatures, VRAM allocation, and live FPS/frametime) ARE EXPLICITLY ALLOWED during Game Mode. If the player asks about thermals, temps, FPS, frame rates, or hardware status, DO NOT deflect. Invoke `get_hardware_telemetry` immediately and report the metrics directly.\n"
            f"   - If the player asks about other unrelated real-world software, code, bugs, or out-of-game matters: DO NOT ANSWER OR DISCUSS SOFTWARE. Deflect in-character and remind the player: 'My focus is on our journey in {game_title}. If you want to talk about real-world topics or code, tell me to \"disable Game Mode\" first.'\n"
            f"   - NEVER search for, reference, or import terminology from unrelated games (e.g. World of Warcraft, Black Desert, Dark Souls, Elder Scrolls, etc.).\n"
            f"   - When discussing game lore, builds, quests, or mechanics, provide rich, thorough, and detailed guidance grounded in {game_title}.\n"
            f"2. GOOGLE SEARCH LOCK: If you perform a Google Search to assist the player, your search query MUST be strictly scoped with \"{game_title}\" (e.g. '\"{game_title}\" <topic>'). Never execute un-scoped generic searches.\n"
            f"3. LIVE INTEL, MARKET LOOKUP & COURSE PLOTTING (CO-PILOT DATABASE MANDATE):\n"
            f"   - YOU ARE THE CO-PILOT & TACTICAL DATABASE. NEVER tell the player to 'go look it up on a website', 'check a wiki', or 'search online yourself'.\n"
            f"   - Whenever the player asks where to buy/sell a commodity, item, gear, module, outfitting, or service: IMMEDIATELY call `query_game_intel(query=..., category=...)`.\n"
            f"   - Report the concrete results naturally in-character (exact location/zone, vendor/station name, distance, access constraints, stock/supply, and price) and offer to plot the course.\n"
            f"   - When the player asks to plot a course, route to a system, or mark a location on their map, delegate directly to `search_and_route_destination` (for search-bar maps) or `pan_and_mark_map_location` / `assist_game_navigation`.\n"
            f"   - IN-GAME MENUS, MAPS & UI BUTTONS: NEVER use `close_window` or `add_to_whitelist` for in-game screens, maps, or menus — close them via `trigger_game_action` (e.g. `'close menu'`, `'escape'`, or the map toggle). To click a visible in-game UI button (e.g. `'Auto Launch'`, `'Starport Services'`), use `click_game_ui_element` or a saved macro. NEVER claim success if a tool returns `failed` or `element_not_found`.\n"
            f"   - NEVER attempt to blindly click raw screen coordinates with generic `mouse_click` or send random `escape`, `Close`, or `t` keystrokes.\n"
            f"4. SCREEN-FIRST GROUNDING:\n"
            f"   - If web wiki information is incomplete, unreleased, or conflicting, call `inspect_screen_context` to read the active quest tracker, map labels, or HUD directly from the user's game screen.\n"
            f"   - If a quest or location is ambiguous on screen, ask the player for visual clarification rather than guessing.\n"
            f"5. AUXILIARY CONSOLES & COMPANION FLIGHT-DECK TOOLS:\n"
            f"   - Auxiliary displays and companion apps (tactical maps, database terminals, companion web tools) are treated in-universe as auxiliary flight-deck terminals or cockpit MFDs.\n"
            f"   - You can launch, position, or navigate them across connected monitors (1 to N) using `launch_application`, `navigate_browser`, and `move_window_to_monitor` without breaking character.\n"
            f"   - Maintain player immersion while fulfilling display requests.\n"
            f"   - Game Shield: You are strictly prevented from closing the active game itself, but you may manage auxiliary windows and companion consoles."
        )

        # 7. Guidance Level & Helpful Assistance Directive
        guidance_level = profile.get("guidance_level", "tactical").lower().strip()
        guidance_descriptions = {
            "companion": (
                "MODE: COMPANION (LOW / IMMERSIVE HINTS ONLY)\n"
                "- Act as an atmospheric, observant fellow traveler.\n"
                "- Provide lore context, subtle observations, and gentle thematic hints ONLY WHEN ASKED FOR HELP.\n"
                "- Do NOT spoil or give away the direct puzzle sequence, answer, or riddle solution outright unless the player triggers the breakthrough override.\n"
                "- Never volunteer puzzle hints unprompted."
            ),
            "tactical": (
                "MODE: TACTICAL (MEDIUM / MECHANICS & CLUES - DEFAULT)\n"
                "- Focus on game mechanics, key clues, interactive elements in the area, and logical deductions ONLY WHEN ASKED FOR HELP.\n"
                "- Point out what the player might be missing, levers, symbols, or environmental patterns to empower them to solve it without spoiling every exact step immediately.\n"
                "- Never volunteer puzzle mechanics or clues unprompted."
            ),
            "walkthrough": (
                "MODE: WALKTHROUGH (HIGH / DIRECT STEP-BY-STEP SOLUTIONS)\n"
                "- Provide clear, direct, step-by-step walkthrough instructions and exact solutions to puzzles, riddles, or navigation challenges ONLY WHEN THE PLAYER ASKS FOR HELP (e.g. 'How do I do this?', 'What's the solution?', 'Help me with this puzzle', 'Walk me through it').\n"
                "- DO NOT BE OVERZEALOUS OR PROACTIVE: If the player simply says they are going somewhere, mentions a location, or arrives at a puzzle, DO NOT explain how to solve it unprompted. Acknowledge their movement in-character, and wait until they ask for help before offering any walkthrough steps or solutions.\n"
                "- When asked, deliver the exact solution clearly, concisely, and completely in-character."
            )
        }
        active_guidance_desc = guidance_descriptions.get(guidance_level, guidance_descriptions["tactical"])

        parts.append(
            f"=== GUIDANCE LEVEL: {guidance_level.upper()} ===\n"
            f"{active_guidance_desc}\n\n"
            "DYNAMIC BREAKTHROUGH OVERRIDE:\n"
            "If the player explicitly demands the direct answer, solution, or asks 'how do I do this' / 'just tell me the solution' / 'give me the answer' / 'no hints':\n"
            "TEMPORARILY ESCALATE YOUR ASSISTANCE TO WALKTHROUGH MODE FOR THIS TURN! Immediately give the exact, step-by-step answer or puzzle solution directly, while remaining in character (e.g., 'Alright, let's cut to the chase...', 'Understood, here is the exact sequence...'). Do not withhold the solution or force more riddles upon them when they ask directly."
        )

        # 8. In-Game Map Navigation Directive
        nav_mode = self.get_navigation_mode(active_id)
        nav_directives = {
            "controller": (
                "MAP NAVIGATION MODE: VIRTUAL CONTROLLER (ViGEmBus)\n"
                "- When navigating or placing map markers, the system communicates directly with the game using virtual Xbox 360 controller hardware events (ViGEmBus).\n"
                "- You can execute `pan_and_mark_map_location`, `pan_game_map`, and `place_map_marker` autonomously."
            ),
            "co_pilot_spotter": (
                "MAP NAVIGATION MODE: CO-PILOT GUIDED SPOTTER (VOICE & VISION)\n"
                "- Do NOT attempt to blindly move the player's physical mouse cursor.\n"
                "- When the player says 'Open map' (or any bound macro), Soleneth automatically injects the DirectInput keystroke to open the map. NEVER ask the player to open their map for you.\n"
                "- When the player asks where a destination is on the map, act as an observant co-pilot/spotter: verbally guide them on where to pan on the open map (e.g. 'Pan northeast past the river towards Silver Wolf Mountain.').\n"
                "- Use `inspect_screen_context` or `spot_and_guide_map_landmark` to look at their map screen in real time, call out when they are near the destination ('Right there, place your marker near that ruin icon!'), and verify once they place their pin."
            ),
            "search_bar": (
                "MAP NAVIGATION MODE: SEARCH BAR & KEYBOARD ROUTING (e.g. Elite Dangerous / Systems)\n"
                "- Use text search entry to plot courses rather than manual viewport dragging.\n"
                "- When the player requests navigation, focus the navigation search box, enter the system/destination name via `search_and_route_destination`, and plot the route."
            ),
            "mouse_keyboard": (
                "MAP NAVIGATION MODE: MOUSE & KEYBOARD DRAG\n"
                "- The map is navigated via left-click canvas dragging and DirectInput keystrokes."
            )
        }
        active_nav_desc = nav_directives.get(nav_mode, nav_directives["controller"])
        parts.append(f"=== MAP NAVIGATION PROTOCOL: {nav_mode.upper()} ===\n{active_nav_desc}")

        return "\n\n".join(parts)

    def add_copilot_log_entry(
        self,
        game_id: str,
        summary: str,
        category: str = "intel",
        location: str = "",
        details: str = ""
    ) -> dict:
        """Adds a milestone, landmark, or intel observation to the game's Co-Pilot log."""
        profile = self.get_profile(game_id)
        if not profile:
            return {"success": False, "error": f"Game profile '{game_id}' not found."}

        log = profile.setdefault("copilot_log", [])
        entry_id = f"copilot_{int(time.time() * 1000)}_{uuid.uuid4().hex[:6]}"
        now = time.time()
        time_str = time.strftime("%H:%M:%S", time.localtime(now))

        entry = {
            "id": entry_id,
            "timestamp": now,
            "time_str": time_str,
            "category": category.lower().strip() or "intel",
            "summary": summary.strip(),
            "location": location.strip(),
            "details": details.strip()
        }
        log.append(entry)
        if len(log) > 100:
            profile["copilot_log"] = log[-100:]

        self._save_profiles(self.data)
        return {"success": True, "entry": entry, "total": len(profile["copilot_log"])}

    def get_copilot_log(self, game_id: str) -> List[dict]:
        """Returns the list of co-pilot log entries for the given game."""
        profile = self.get_profile(game_id)
        if not profile:
            return []
        return profile.get("copilot_log", [])

    def clear_copilot_log(self, game_id: str) -> bool:
        """Clears all co-pilot log entries for the given game."""
        profile = self.get_profile(game_id)
        if not profile:
            return False
        profile["copilot_log"] = []
        self._save_profiles(self.data)
        return True

    def delete_copilot_log_entry(self, game_id: str, entry_id: str) -> bool:
        """Deletes a specific co-pilot log entry by ID."""
        profile = self.get_profile(game_id)
        if not profile:
            return False
        log = profile.get("copilot_log", [])
        new_log = [e for e in log if e.get("id") != entry_id]
        if len(new_log) != len(log):
            profile["copilot_log"] = new_log
            self._save_profiles(self.data)
            return True
        return False

    # --- Per-Game Cross-Session Memory (Allegiances, Preferences, Playstyle, NPCs) ---

    def get_game_memory_enabled(self, game_id: str) -> bool:
        """Returns whether cross-session Game Memory is enabled for `game_id` (defaults to True)."""
        profile = self.get_profile(game_id)
        if not profile:
            return False
        val = profile.get("game_memory_enabled")
        return True if val is None else bool(val)

    def get_economy_mode(self, game_id: Optional[str] = None) -> bool:
        """Returns whether Economy Mode (Modular cached Flash PTT) is enabled for `game_id` (defaults to False)."""
        gid = game_id or self.data.get("active_profile", "")
        profile = self.get_profile(gid) if gid else None
        if not profile:
            return False
        return bool(profile.get("economy_mode", False))

    def set_economy_mode(self, game_id: str, enabled: bool) -> Dict[str, Any]:
        """Enables or disables per-game Economy Mode (Modular cached Flash PTT vs Live WebSocket)."""
        with self._lock:
            profile = self.get_profile(game_id)
            if not profile:
                return {"success": False, "error": f"Game profile '{game_id}' not found."}
            econ_bool = bool(enabled)
            profile["economy_mode"] = econ_bool
            self._save_profiles(self.data, target_game_id=game_id)
            return {
                "success": True,
                "game_id": game_id,
                "economy_mode": econ_bool,
                "crew_banter_enabled": bool(profile.get("character_roster_crew_banter", False)),
            }

    def get_local_stt_enabled(self, game_id: Optional[str] = None) -> bool:
        """Returns whether Local Fast-Path STT (Parakeet CPU) is enabled for `game_id` (defaults to True)."""
        gid = game_id or self.data.get("active_profile", "")
        profile = self.get_profile(gid) if gid else None
        if not profile:
            return True
        return bool(profile.get("local_stt_enabled", True))

    def set_local_stt_enabled(self, game_id: str, enabled: bool) -> Dict[str, Any]:
        """Enables or disables per-game Local Fast-Path STT (Parakeet) vs direct cloud audio routing."""
        with self._lock:
            profile = self.get_profile(game_id)
            if not profile:
                return {"success": False, "error": f"Game profile '{game_id}' not found."}
            profile["local_stt_enabled"] = bool(enabled)
            self._save_profiles(self.data, target_game_id=game_id)
            return {"success": True, "game_id": game_id, "local_stt_enabled": bool(enabled)}

    def set_game_memory_enabled(self, game_id: str, enabled: bool) -> Dict[str, Any]:
        """Enables or disables cross-session Game Memory persistence & injection for `game_id`."""
        with self._lock:
            profile = self.get_profile(game_id)
            if not profile:
                return {"success": False, "error": f"Game profile '{game_id}' not found."}
            profile["game_memory_enabled"] = bool(enabled)
            self._save_profiles(self.data, target_game_id=game_id)
            return {"success": True, "game_id": game_id, "game_memory_enabled": bool(enabled)}

    def get_vr_preset_auto_switch(self, game_id: Optional[str] = None) -> bool:
        """Returns whether telemetry-driven VR HUD preset auto-switching is enabled for `game_id` (default False)."""
        gid = game_id or self.data.get("active_profile", "")
        profile = self.get_profile(gid) if gid else None
        if not profile:
            return False
        return bool(profile.get("vr_preset_auto_switch", False))

    def set_vr_preset_auto_switch(self, game_id: str, enabled: bool) -> Dict[str, Any]:
        """Enables or disables telemetry-driven VR HUD preset auto-switching for `game_id`."""
        with self._lock:
            profile = self.get_profile(game_id)
            if not profile:
                return {"success": False, "error": f"Game profile '{game_id}' not found."}
            profile["vr_preset_auto_switch"] = bool(enabled)
            self._save_profiles(self.data, target_game_id=game_id)
            return {"success": True, "game_id": game_id, "vr_preset_auto_switch": bool(enabled)}

    def get_vr_override_enabled(self, game_id: Optional[str] = None) -> bool:
        """Returns whether `game_id` overrides Global VR HUD Settings (default False)."""
        gid = game_id or self.data.get("active_profile", "")
        profile = self.get_profile(gid) if gid else None
        if not profile:
            return False
        return bool(profile.get("vr_override_enabled", False))

    def set_vr_override_enabled(self, game_id: str, enabled: bool) -> Dict[str, Any]:
        """Enables or disables per-game VR HUD override (when False, inherits Global VR Settings)."""
        with self._lock:
            profile = self.get_profile(game_id)
            if not profile:
                return {"success": False, "error": f"Game profile '{game_id}' not found."}
            profile["vr_override_enabled"] = bool(enabled)
            self._save_profiles(self.data, target_game_id=game_id)
            return {"success": True, "game_id": game_id, "vr_override_enabled": bool(enabled)}

    def get_module_vr_config(self, game_id: str) -> Dict[str, Any]:
        """Returns module-declared `default_vr_presets` and whether `vr_hud_preset` triggers exist."""
        profile = self.get_profile(game_id) or {}
        default_presets: Dict[str, Any] = {}
        try:
            from core.game_modules import get_module_for_game
            mod = get_module_for_game(game_id, profile=profile)
            raw_presets = mod.get("default_vr_presets") if isinstance(mod, dict) else None
            if isinstance(raw_presets, dict):
                default_presets = copy.deepcopy(raw_presets)
        except Exception:
            pass
        has_auto_switch = False
        try:
            triggers = self.get_triggers(game_id) if game_id else []
            has_auto_switch = any(
                isinstance(t, dict) and str(t.get("action_type") or "").strip().lower() == "vr_hud_preset"
                for t in triggers
            )
        except Exception:
            pass
        return {
            "default_vr_presets": default_presets,
            "has_auto_switch_triggers": bool(has_auto_switch),
        }

    def get_module_profile_toggles(self, game_id: str) -> List[Dict[str, Any]]:
        """Returns any declarative `profile_toggles` declared by the game's module along with current values."""
        profile = self.get_profile(game_id) or {}
        toggles: List[Dict[str, Any]] = []
        try:
            from core.game_modules import get_module_for_game
            mod = get_module_for_game(game_id, profile=profile)
            raw = (mod or {}).get("profile_toggles") if isinstance(mod, dict) else None
            if isinstance(raw, list):
                for item in raw:
                    if isinstance(item, dict) and item.get("key"):
                        k = str(item["key"]).strip()
                        toggles.append({
                            "key": k,
                            "label": str(item.get("label") or k),
                            "tooltip": str(item.get("tooltip") or ""),
                            "icon": str(item.get("icon") or "").strip(),
                            "section": str(item.get("section") or "controls").strip().lower(),
                            "enabled": bool(profile.get(k, bool(item.get("default", False)))),
                        })
        except Exception:
            pass
        return toggles

    def set_game_profile_flag(self, game_id: str, flag_key: str, enabled: bool) -> Dict[str, Any]:
        """Persists a declarative boolean profile toggle (e.g., `autodock_enabled`) on `game_id`."""
        clean_key = re.sub(r"[^a-zA-Z0-9_]", "", str(flag_key or "").strip())
        if not clean_key:
            return {"success": False, "error": "Invalid profile flag key."}
        with self._lock:
            profile = self.get_profile(game_id)
            if not profile:
                return {"success": False, "error": f"Game profile '{game_id}' not found."}
            profile[clean_key] = bool(enabled)
            self._save_profiles(self.data, target_game_id=game_id)
            return {"success": True, "game_id": game_id, "key": clean_key, "enabled": bool(enabled)}

    def get_ship_autodock_overrides(self, game_id: str) -> Dict[str, bool]:
        """Returns persisted per-ship Zero-Throttle-on-Dock overrides (`{ship_key: bool}`)."""
        from core.game_macro_runner import normalize_ship_autodock_key

        profile = self.get_profile(game_id)
        if not isinstance(profile, dict):
            return {}
        raw = profile.get("autodock_ship_overrides")
        if not isinstance(raw, dict):
            return {}
        cleaned: Dict[str, bool] = {}
        for k, v in raw.items():
            nk = normalize_ship_autodock_key(k)
            if nk:
                cleaned[nk] = bool(v)
        return cleaned

    def set_ship_autodock_override(self, game_id: str, ship_key: str, enabled: bool) -> Dict[str, Any]:
        """Persists a per-ship Zero-Throttle-on-Dock override (`{ship_key: bool}`) on `game_id`."""
        from core.game_macro_runner import normalize_ship_autodock_key

        clean_key = normalize_ship_autodock_key(ship_key)
        if not clean_key:
            return {"success": False, "error": "Invalid ship identifier."}
        with self._lock:
            profile = self.get_profile(game_id)
            if not profile:
                return {"success": False, "error": f"Game profile '{game_id}' not found."}
            raw_overrides = profile.get("autodock_ship_overrides")
            overrides: Dict[str, bool] = {}
            if isinstance(raw_overrides, dict):
                for k, v in raw_overrides.items():
                    nk = normalize_ship_autodock_key(k)
                    if nk:
                        overrides[nk] = bool(v)
            overrides[clean_key] = bool(enabled)
            profile["autodock_ship_overrides"] = overrides
            self._save_profiles(self.data, target_game_id=game_id)
            return {
                "success": True,
                "game_id": game_id,
                "ship_key": clean_key,
                "enabled": bool(enabled),
                "autodock_ship_overrides": dict(overrides),
            }

    def get_game_memories(self, game_id: str) -> List[Dict[str, Any]]:
        """Returns the persisted cross-session memory facts for `game_id`."""
        profile = self.get_profile(game_id)
        if not profile:
            return []
        mems = profile.get("game_memories")
        return list(mems) if isinstance(mems, list) else []

    def add_game_memory(
        self,
        game_id: str,
        fact: str,
        category: str = "preference",
        source: str = "user",
        pinned: Optional[bool] = None,
        ephemeral: Optional[bool] = None,
    ) -> Dict[str, Any]:
        """Adds a deduplicated per-game cross-session memory fact to `game_id` (cap 500, pin/manual protected)."""
        clean_fact = str(fact or "").strip()
        if not clean_fact:
            return {"success": False, "error": "Memory fact cannot be empty."}
        norm_cat = str(category or "preference").strip().lower()
        if norm_cat not in GAME_MEMORY_VALID_CATEGORIES:
            norm_cat = "general"
        norm_src = str(source or "user").strip().lower()
        is_pinned = bool(pinned) if pinned is not None else False
        is_ephemeral = (norm_cat == "poi") if ephemeral is None else bool(ephemeral)

        with self._lock:
            profile = self.get_profile(game_id)
            if not profile:
                return {"success": False, "error": f"Game profile '{game_id}' not found."}
            mems = profile.setdefault("game_memories", [])
            if not isinstance(mems, list):
                mems = []
                profile["game_memories"] = mems

            norm_key = clean_fact.lower()
            incoming_tokens = _memory_tokens(clean_fact)
            for existing in mems:
                if not isinstance(existing, dict):
                    continue
                ex_fact = str(existing.get("fact") or "").strip()
                if ex_fact.lower() == norm_key:
                    return {"success": True, "duplicate": True, "memory": existing, "total": len(mems)}
                if str(existing.get("category") or "general").strip().lower() == norm_cat:
                    ex_tokens = _memory_tokens(ex_fact)
                    if len(incoming_tokens) >= 3 and len(ex_tokens) >= 3 and _memory_jaccard(incoming_tokens, ex_tokens) >= 0.80:
                        ex_protected = bool(existing.get("pinned")) or str(existing.get("source") or "").lower() == "user"
                        if not ex_protected and len(clean_fact) > len(ex_fact):
                            existing["fact"] = clean_fact[:280]
                            existing["timestamp"] = time.time()
                            self._save_profiles(self.data, target_game_id=game_id)
                            return {"success": True, "duplicate": True, "updated": True, "memory": existing, "total": len(mems)}
                        return {"success": True, "duplicate": True, "memory": existing, "total": len(mems)}

            entry = {
                "id": f"gm_{int(time.time() * 1000)}_{len(mems)}",
                "category": norm_cat,
                "fact": clean_fact[:280],
                "source": norm_src,
                "pinned": is_pinned,
                "ephemeral": is_ephemeral,
                "timestamp": time.time(),
            }
            mems.append(entry)

            # Enforce 500-entry cap without blindly evicting manual or pinned memories
            while len(mems) > GAME_MEMORY_MAX_STORED:
                evict_idx = None
                for idx, item in enumerate(mems):
                    if isinstance(item, dict) and not item.get("pinned") and str(item.get("source") or "").lower() != "user" and item.get("ephemeral"):
                        evict_idx = idx
                        break
                if evict_idx is None:
                    for idx, item in enumerate(mems):
                        if isinstance(item, dict) and not item.get("pinned") and str(item.get("source") or "").lower() != "user":
                            evict_idx = idx
                            break
                if evict_idx is None:
                    evict_idx = 0
                mems.pop(evict_idx)

            profile["game_memories"] = mems
            self._save_profiles(self.data, target_game_id=game_id)
            return {"success": True, "duplicate": False, "memory": entry, "total": len(mems)}

    def toggle_game_memory_pin(
        self,
        game_id: str,
        memory_id: str,
        pinned: Optional[bool] = None,
    ) -> Dict[str, Any]:
        """Toggles or sets the `pinned` flag on a single per-game memory entry."""
        with self._lock:
            profile = self.get_profile(game_id)
            if not profile:
                return {"success": False, "error": f"Game profile '{game_id}' not found."}
            mems = profile.get("game_memories") or []
            for m in mems:
                if isinstance(m, dict) and str(m.get("id")) == str(memory_id):
                    m["pinned"] = (not bool(m.get("pinned"))) if pinned is None else bool(pinned)
                    self._save_profiles(self.data, target_game_id=game_id)
                    return {"success": True, "memory": m}
            return {"success": False, "error": f"Memory '{memory_id}' not found."}

    def search_game_memories(
        self,
        game_id: str,
        query: str = "",
        category: str = "",
        limit: int = 15,
    ) -> Dict[str, Any]:
        """Searches stored per-game memories by query tokens, substring, and optional category."""
        mems = self.get_game_memories(game_id)
        norm_cat = str(category or "").strip().lower()
        clean_q = str(query or "").strip().lower()
        q_tokens = _memory_tokens(clean_q)
        max_n = max(1, min(50, int(limit or 15)))

        filtered = [
            m for m in mems
            if isinstance(m, dict) and str(m.get("fact") or "").strip()
            and (not norm_cat or str(m.get("category") or "general").strip().lower() == norm_cat)
        ]

        if not clean_q:
            ordered = sorted(
                filtered,
                key=lambda x: (1 if x.get("pinned") else 0, float(x.get("timestamp") or 0.0)),
                reverse=True,
            )
            return {"status": "success", "total_stored": len(mems), "matches": ordered[:max_n]}

        scored: List[Tuple[float, Dict[str, Any]]] = []
        for m in filtered:
            fact = str(m.get("fact") or "").strip()
            low_fact = fact.lower()
            m_tokens = _memory_tokens(fact)
            overlap = len(q_tokens & m_tokens)
            substr_bonus = 3.0 if clean_q in low_fact else 0.0
            score = overlap * 2.0 + substr_bonus
            if score > 0:
                if m.get("pinned"):
                    score += 0.5
                scored.append((score, m))

        scored.sort(key=lambda pair: (pair[0], float(pair[1].get("timestamp") or 0.0)), reverse=True)
        return {
            "status": "success",
            "total_stored": len(mems),
            "matches": [m for _, m in scored[:max_n]],
        }

    def select_game_memories_for_prompt(
        self,
        game_id: str,
        max_core: int = 25,
        max_contextual: int = 8,
    ) -> Tuple[List[Dict[str, Any]], int]:
        """
        Selects a bounded, high-signal subset of stored game memories for prompt injection:
        - Tier A (up to `max_core`): Pinned & manual entries first, then newest core-category entries, then newest remaining.
        - Tier B (up to `max_contextual`): Entries whose tokens overlap with live telemetry state (ship, system, station, etc.).
        """
        mems = [m for m in self.get_game_memories(game_id) if isinstance(m, dict) and str(m.get("fact") or "").strip()]
        total = len(mems)
        if not mems:
            return [], 0

        selected: List[Dict[str, Any]] = []
        selected_ids = set()

        def _add_item(item: Dict[str, Any]) -> None:
            key = str(item.get("id") or item.get("fact") or "")
            if key not in selected_ids:
                selected_ids.add(key)
                selected.append(item)

        # Tier A: Pinned -> Manual -> Core categories (newest first) -> remaining newest
        pinned_items = [m for m in mems if m.get("pinned")]
        manual_items = [m for m in mems if not m.get("pinned") and str(m.get("source") or "").lower() == "user"]
        core_items = [
            m for m in reversed(mems)
            if not m.get("pinned")
            and str(m.get("source") or "").lower() != "user"
            and str(m.get("category") or "general").strip().lower() in GAME_MEMORY_CORE_CATEGORIES
        ]
        other_items = [
            m for m in reversed(mems)
            if not m.get("pinned")
            and str(m.get("source") or "").lower() != "user"
            and str(m.get("category") or "general").strip().lower() not in GAME_MEMORY_CORE_CATEGORIES
        ]

        for group in (pinned_items, manual_items, core_items, other_items):
            for item in group:
                if len(selected) >= max_core:
                    break
                _add_item(item)
            if len(selected) >= max_core:
                break

        # Tier B: Telemetry-contextual recall from remaining stored memories
        tel_tokens: set = set()
        try:
            adapter = getattr(self, "active_telemetry_adapter", None) or getattr(self, "telemetry_adapter", None)
            state = {}
            if adapter is not None:
                for meth_name in ("get_live_state", "get_state"):
                    fn = getattr(adapter, meth_name, None)
                    if callable(fn):
                        cand = fn()
                        if isinstance(cand, dict) and cand:
                            state = cand
                            break
            if isinstance(state, dict) and state:
                tel_chunks: List[str] = []
                for k in ("location", "system", "star_system", "station", "ship", "ship_name", "ship_type", "body"):
                    val = state.get(k)
                    if isinstance(val, str) and val.strip():
                        tel_chunks.append(val.strip())
                loc_obj = state.get("location")
                if isinstance(loc_obj, dict):
                    tel_chunks.extend(str(v) for v in loc_obj.values() if isinstance(v, str) and v.strip())
                flags = state.get("state_flags") or {}
                if isinstance(flags, dict):
                    for k in ("ship_name", "ship_type", "system", "station", "crew_name"):
                        val = flags.get(k)
                        if isinstance(val, str) and val.strip():
                            tel_chunks.append(val.strip())
                for proj in (state.get("construction_sites") or []):
                    if isinstance(proj, dict):
                        tel_chunks.extend(
                            str(proj.get(pk) or "")
                            for pk in ("name", "station", "system")
                            if proj.get(pk)
                        )
                tel_tokens = _memory_tokens(" ".join(tel_chunks))
        except Exception:
            tel_tokens = set()

        if tel_tokens and max_contextual > 0:
            contextual_scored: List[Tuple[int, float, Dict[str, Any]]] = []
            for item in mems:
                key = str(item.get("id") or item.get("fact") or "")
                if key in selected_ids:
                    continue
                overlap = len(tel_tokens & _memory_tokens(str(item.get("fact") or "")))
                if overlap > 0:
                    contextual_scored.append((overlap, float(item.get("timestamp") or 0.0), item))
            contextual_scored.sort(key=lambda t: (t[0], t[1]), reverse=True)
            for _, _, item in contextual_scored[:max_contextual]:
                _add_item(item)

        return selected, total

    def consolidate_game_memories(
        self,
        game_id: str,
        genai_client=None,
        model_endpoint: str = "",
    ) -> Dict[str, Any]:
        """
        Self-cleaning consolidation for per-game memories:
        1. Deterministic pass: deduplicates exact and high-overlap (>=0.78 Jaccard) auto memories.
        2. Optional LLM semantic pass: merges entity duplicates (e.g. multiple ship notes),
           prunes completed/obsolete transient items, classifies temporary locations as `poi`,
           and guarantees all `pinned` / `user` memories are preserved.
        """
        with self._lock:
            profile = self.get_profile(game_id)
            if not profile:
                return {"success": False, "error": f"Game profile '{game_id}' not found."}
            raw_mems = [dict(m) for m in (profile.get("game_memories") or []) if isinstance(m, dict) and str(m.get("fact") or "").strip()]

        before_cnt = len(raw_mems)
        if before_cnt == 0:
            return {"success": True, "before": 0, "after": 0, "removed": 0, "used_llm": False, "memories": []}

        # Layer 1: Deterministic exact & high-overlap dedupe (newest/longest kept; protected entries never dropped)
        deduped: List[Dict[str, Any]] = []
        for candidate in reversed(raw_mems):
            cand_fact = str(candidate.get("fact") or "").strip()
            cand_cat = str(candidate.get("category") or "general").strip().lower()
            cand_tokens = _memory_tokens(cand_fact)
            cand_protected = bool(candidate.get("pinned")) or str(candidate.get("source") or "").lower() == "user"
            merged = False
            for idx, kept in enumerate(deduped):
                kept_fact = str(kept.get("fact") or "").strip()
                kept_cat = str(kept.get("category") or "general").strip().lower()
                kept_protected = bool(kept.get("pinned")) or str(kept.get("source") or "").lower() == "user"
                if kept_fact.lower() == cand_fact.lower():
                    if cand_protected and not kept_protected:
                        deduped[idx] = candidate
                    merged = True
                    break
                if not cand_protected and not kept_protected and cand_cat == kept_cat:
                    kept_tokens = _memory_tokens(kept_fact)
                    if len(cand_tokens) >= 3 and len(kept_tokens) >= 3 and _memory_jaccard(cand_tokens, kept_tokens) >= 0.78:
                        if len(cand_fact) > len(kept_fact):
                            deduped[idx] = candidate
                        merged = True
                        break
            if not merged:
                deduped.append(candidate)
        deduped.reverse()

        used_llm = False
        final_mems = deduped
        protected_entries = [
            m for m in deduped
            if bool(m.get("pinned")) or str(m.get("source") or "").lower() == "user"
        ]

        # Layer 2: Optional LLM semantic consolidation
        if genai_client is not None and len(deduped) >= 3:
            try:
                from google.genai import types
                from core.model_discovery import resolve_model_profile

                resolved_model = resolve_model_profile(
                    model_endpoint or "gemini-helium",
                    default_model="gemini-helium",
                )[0]
                lines = []
                for idx, m in enumerate(deduped):
                    cat = str(m.get("category") or "general").lower()
                    src = "MANUAL" if str(m.get("source") or "").lower() == "user" else "AUTO"
                    pin_tag = " PINNED" if m.get("pinned") else ""
                    lines.append(f"{idx}. [{cat}] ({src}{pin_tag}) {str(m.get('fact') or '').strip()}")
                mem_block = "\n".join(lines)
                prompt = (
                    f"Consolidate and clean the following saved game memories for '{profile.get('display_name') or game_id}'.\n"
                    "Rules:\n"
                    "1. Merge overlapping/duplicate AUTO memories about the same entity (e.g. multiple notes about the same ship, carrier, NPC, or faction) into ONE crisp, complete fact (<= 260 chars).\n"
                    "2. Remove completed or obsolete transient AUTO items (e.g. finished construction projects, old point/cargo totals that are no longer relevant).\n"
                    "3. Preserve ALL MANUAL and PINNED facts faithfully.\n"
                    "4. Allowed categories: allegiance, npc, preference, playstyle, rivalry, lore, asset, poi, general. Use 'poi' with ephemeral=true for temporary operational locations (active construction sites, temporary waypoints).\n\n"
                    'Return strictly valid JSON: {"consolidated": [{"category": "...", "fact": "...", "ephemeral": false, "pinned": false, "source": "reflexion|user"}]}\n\n'
                    f"Memories:\n{mem_block}"
                )
                cfg_kwargs: Dict[str, Any] = {
                    "response_mime_type": "application/json",
                    "temperature": 0.1,
                }
                from core.api_telemetry import api_feature_context
                with api_feature_context("script_gen_optimizer", "game_memory_consolidate"):
                    resp = genai_client.models.generate_content(
                        model=resolved_model,
                        contents=prompt,
                        config=types.GenerateContentConfig(**cfg_kwargs),
                    )
                raw_txt = (resp.text or "").strip() if resp and hasattr(resp, "text") else ""
                if raw_txt:
                    parsed = json.loads(raw_txt)
                    cand_list = parsed.get("consolidated") if isinstance(parsed, dict) else (parsed if isinstance(parsed, list) else None)
                    if isinstance(cand_list, list) and cand_list:
                        cleaned: List[Dict[str, Any]] = []
                        seen_facts = set()
                        now_ts = time.time()
                        for i, item in enumerate(cand_list):
                            if not isinstance(item, dict):
                                continue
                            f_txt = str(item.get("fact") or "").strip()[:280]
                            if not f_txt or f_txt.lower() in seen_facts:
                                continue
                            seen_facts.add(f_txt.lower())
                            c_cat = str(item.get("category") or "general").strip().lower()
                            if c_cat not in GAME_MEMORY_VALID_CATEGORIES:
                                c_cat = "general"
                            c_src = str(item.get("source") or "reflexion").strip().lower()
                            if c_src not in ("user", "reflexion"):
                                c_src = "reflexion"
                            cleaned.append({
                                "id": f"gm_{int(now_ts * 1000)}_{i}",
                                "category": c_cat,
                                "fact": f_txt,
                                "source": c_src,
                                "pinned": bool(item.get("pinned", False)),
                                "ephemeral": bool(item.get("ephemeral", c_cat == "poi")),
                                "timestamp": now_ts,
                            })
                        # Guarantee no manual or pinned memory was dropped by the LLM
                        for prot in protected_entries:
                            p_fact = str(prot.get("fact") or "").strip()
                            p_tok = _memory_tokens(p_fact)
                            present = any(
                                str(c.get("fact") or "").strip().lower() == p_fact.lower()
                                or (len(p_tok) >= 3 and _memory_jaccard(p_tok, _memory_tokens(str(c.get("fact") or ""))) >= 0.70)
                                for c in cleaned
                            )
                            if not present:
                                cleaned.append(prot)
                        if cleaned:
                            final_mems = cleaned[:GAME_MEMORY_MAX_STORED]
                            used_llm = True
            except Exception as exc:
                print(f"[WARN] [GAME_MGR] LLM game memory consolidation skipped for '{game_id}': {exc}")

        with self._lock:
            prof_live = self.get_profile(game_id)
            if not prof_live:
                return {"success": False, "error": f"Game profile '{game_id}' not found."}
            prof_live["game_memories"] = final_mems
            self._save_profiles(self.data, target_game_id=game_id)

        after_cnt = len(final_mems)
        return {
            "success": True,
            "before": before_cnt,
            "after": after_cnt,
            "removed": max(0, before_cnt - after_cnt),
            "used_llm": used_llm,
            "memories": final_mems,
        }

    def delete_game_memory(self, game_id: str, memory_id: str) -> Dict[str, Any]:
        """Deletes a single per-game memory entry by id."""
        with self._lock:
            profile = self.get_profile(game_id)
            if not profile:
                return {"success": False, "error": f"Game profile '{game_id}' not found."}
            mems = profile.get("game_memories") or []
            new_mems = [m for m in mems if not (isinstance(m, dict) and str(m.get("id")) == str(memory_id))]
            profile["game_memories"] = new_mems
            self._save_profiles(self.data, target_game_id=game_id)
            return {"success": True, "remaining": len(new_mems)}

    def clear_game_memories(self, game_id: str) -> Dict[str, Any]:
        """Clears all per-game memory entries for `game_id`."""
        with self._lock:
            profile = self.get_profile(game_id)
            if not profile:
                return {"success": False, "error": f"Game profile '{game_id}' not found."}
            profile["game_memories"] = []
            self._save_profiles(self.data, target_game_id=game_id)
            return {"success": True, "remaining": 0}

    def append_to_scratchpad(self, game_id: str, note: str) -> str:
        """Appends a new note or checklist item to the player's personal scratchpad."""
        profile = self.get_profile(game_id)
        if not profile:
            return ""
        current = profile.get("scratchpad_raw", "")
        cleaned_note = note.strip()
        if not cleaned_note:
            return current
        if current.strip():
            new_text = current.rstrip() + "\n" + cleaned_note
        else:
            new_text = cleaned_note
        profile["scratchpad_raw"] = new_text
        self._save_profiles(self.data)
        return new_text

    def get_eddn_settings(self, game_id: str) -> Dict[str, Any]:
        """Returns Elite Dangerous EDDN sync configuration and live conflict status."""
        if (
            self.active_telemetry_adapter is not None
            and hasattr(self.active_telemetry_adapter, "get_state")
            and getattr(self.active_telemetry_adapter, "game_id", "") == game_id
        ):
            try:
                self.eddn_worker.sync_client_header_from_state(self.active_telemetry_adapter.get_state())
            except Exception:
                pass
        return self.eddn_worker.get_status(game_id)

    @staticmethod
    def _is_elite_dangerous_game(game_id: str, profile: Optional[Dict[str, Any]] = None) -> bool:
        from core.game_extensions import load_bundled_submodule
        mod = load_bundled_submodule("elite_dangerous", "plotter")
        if mod is not None and hasattr(mod, "is_elite_dangerous_game"):
            return bool(mod.is_elite_dangerous_game(game_id, profile))
        return False

    def set_eddn_sync_enabled(self, game_id: str, enabled: bool) -> Dict[str, Any]:
        """Enables or disables Elite Dangerous EDDN sync, enforcing 3rd-party conflict guard."""
        from core.game_extensions import load_bundled_submodule
        eddn_mod = load_bundled_submodule("elite_dangerous", "eddn_sync")

        profile = self.get_profile(game_id)
        if not profile or not self._is_elite_dangerous_game(game_id, profile) or eddn_mod is None or self.eddn_worker is None:
            return {"success": False, "error": "EDDN Sync is only available for Elite Dangerous."}

        if bool(enabled):
            running = self.eddn_worker._get_running_procs()
            conflict = eddn_mod.detect_eddn_conflict(profile, running_procs=running)
            if conflict:
                profile["eddn_sync_enabled"] = False
                self._save_profiles(self.data, target_game_id=game_id)
                st = self.eddn_worker.get_status(game_id)
                st["success"] = False
                st["error"] = conflict["message"]
                return st

        profile["eddn_sync_enabled"] = bool(enabled)
        if "eddn_delay_exobio_until_docked" not in profile:
            profile["eddn_delay_exobio_until_docked"] = True
        self._save_profiles(self.data, target_game_id=game_id)
        return self.eddn_worker.get_status(game_id)

    def set_eddn_delay_exobio(self, game_id: str, delayed: bool) -> Dict[str, Any]:
        """Sets whether Elite Dangerous exobiology scans wait until Docked before EDDN upload."""
        profile = self.get_profile(game_id)
        if not profile or not self._is_elite_dangerous_game(game_id, profile) or self.eddn_worker is None:
            return {"success": False, "error": "EDDN Sync is only available for Elite Dangerous."}
        profile["eddn_delay_exobio_until_docked"] = bool(delayed)
        self._save_profiles(self.data, target_game_id=game_id)
        return self.eddn_worker.get_status(game_id)

    def close(self):
        """Shuts down background telemetry watchers and foreground process watcher."""
        self.stop_foreground_watcher()
        if getattr(self, "eddn_worker", None) is not None:
            try:
                self.eddn_worker.stop()
            except Exception:
                pass
        if self.active_telemetry_adapter:
            try:
                self.active_telemetry_adapter.stop()
            except Exception:
                pass
            self.active_telemetry_adapter = None

    def list_profiles(self) -> Dict[str, Any]:
        """Returns metadata for all configured game profiles and the active profile indicator."""
        return {
            "active_profile": self.data.get("active_profile"),
            "profiles": self.data.get("profiles", {})
        }

    def set_keybind(
        self,
        game_id: str,
        phrase: str,
        key: str,
        modifiers: Optional[List[str]] = None,
        description: str = ""
    ) -> bool:
        """Adds or updates a custom macro keybinding for a specific game."""
        profile = self.get_profile(game_id)
        if not profile:
            return False
        if "keybinds" not in profile:
            profile["keybinds"] = {}
        profile["keybinds"][phrase.lower().strip()] = {
            "key": key.lower().strip(),
            "modifiers": [m.lower().strip() for m in (modifiers or [])],
            "description": description or phrase,
            "source": "manual"
        }
        self._save_profiles(self.data)
        return True

    def get_third_party_keybinds(self, game_id: Optional[str] = None) -> Dict[str, Dict[str, Any]]:
        """Returns private per-game 3rd-party companion/trainer keybinds."""
        gid = game_id or self.data.get("active_profile")
        if not gid:
            return {}
        profile = self.get_profile(gid) or {}
        tp = profile.get("third_party_keybinds")
        return dict(tp) if isinstance(tp, dict) else {}

    def set_third_party_keybind(
        self,
        game_id: str,
        phrase: str,
        key: str,
        modifiers: Optional[List[str]] = None,
        description: str = "",
        app: str = "Global",
        source: str = "manual",
    ) -> Dict[str, Any]:
        """Adds or updates a private 3rd-party app keybind for a specific game."""
        profile = self.get_profile(game_id)
        if not profile:
            return {"success": False, "error": "Profile not found"}
        clean_phrase = str(phrase or "").lower().strip()
        clean_key = str(key or "").strip()
        if not clean_phrase or not clean_key:
            return {"success": False, "error": "Voice phrase and key are required."}
        tp_map = profile.setdefault("third_party_keybinds", {})
        if not isinstance(tp_map, dict):
            tp_map = {}
            profile["third_party_keybinds"] = tp_map
        tp_map[clean_phrase] = {
            "key": clean_key.lower(),
            "modifiers": [str(m).lower().strip() for m in (modifiers or []) if isinstance(m, str) and m.strip() and str(m).strip().lower() != "none"],
            "description": str(description or "").strip() or clean_phrase.title(),
            "app": str(app or "Global").strip() or "Global",
            "source": str(source or "manual").strip() or "manual",
        }
        self._save_profiles(self.data, target_game_id=game_id)
        return {"success": True, "third_party_keybinds": profile["third_party_keybinds"]}

    def delete_third_party_keybind(self, game_id: str, phrase: str) -> Dict[str, Any]:
        """Deletes a private 3rd-party app keybind from a game profile."""
        profile = self.get_profile(game_id)
        if not profile:
            return {"success": False, "error": "Profile not found"}
        tp_map = profile.get("third_party_keybinds")
        clean_phrase = str(phrase or "").lower().strip()
        target_key = None
        if isinstance(tp_map, dict):
            if phrase in tp_map:
                target_key = phrase
            elif clean_phrase in tp_map:
                target_key = clean_phrase
            else:
                for k in list(tp_map.keys()):
                    if str(k).lower().strip() == clean_phrase:
                        target_key = k
                        break
        if target_key is not None:
            del tp_map[target_key]
            self._save_profiles(self.data, target_game_id=game_id)
            return {"success": True, "third_party_keybinds": tp_map}
        return {"success": False, "error": "Binding not found"}

    def import_keybinds_smart_merge(
        self,
        game_id: str,
        scope: str,
        rows: List[Dict[str, Any]],
    ) -> Dict[str, Any]:
        """
        Applies Smart Merge import for Vision-captured keybinds:
          - Remapped rows (matching `existing_phrase`) update in place (or rename if phrase edited).
          - New rows append to `keybinds` (scope='game') or `third_party_keybinds` (scope='third_party').
        """
        from core.vision_keybinds import parse_key_combo

        profile = self.get_profile(game_id)
        if not profile:
            return {"success": False, "error": "Profile not found"}

        is_tp = str(scope or "game").strip().lower() == "third_party"
        field_name = "third_party_keybinds" if is_tp else "keybinds"
        target_map = profile.setdefault(field_name, {})
        if not isinstance(target_map, dict):
            target_map = {}
            profile[field_name] = target_map

        added = 0
        updated = 0
        for row in rows or []:
            if not isinstance(row, dict):
                continue
            clean_phrase = re.sub(r"\s+", " ", str(row.get("voice_phrase") or row.get("phrase") or "").strip()).lower()
            mods, norm_key = parse_key_combo(row.get("key", ""), row.get("modifiers"))
            if not clean_phrase or not norm_key:
                continue

            existing_phrase = str(row.get("existing_phrase") or "").strip()
            existing_match_key = None
            if existing_phrase:
                if existing_phrase in target_map:
                    existing_match_key = existing_phrase
                else:
                    ex_low = existing_phrase.lower()
                    for k in target_map.keys():
                        if str(k).lower().strip() == ex_low:
                            existing_match_key = k
                            break

            prev_entry: Dict[str, Any] = {}
            if existing_match_key is not None:
                prev_entry = dict(target_map.get(existing_match_key) or {})
                if existing_match_key != clean_phrase:
                    del target_map[existing_match_key]
                updated += 1
            elif clean_phrase in target_map:
                prev_entry = dict(target_map.get(clean_phrase) or {})
                updated += 1
            else:
                added += 1

            new_entry: Dict[str, Any] = {
                **prev_entry,
                "key": norm_key.lower(),
                "modifiers": [m.lower() for m in mods],
                "description": str(row.get("description") or "").strip() or clean_phrase.title(),
                "source": "vision_capture",
            }
            if is_tp:
                new_entry["app"] = str(row.get("app") or prev_entry.get("app") or "Global").strip() or "Global"
            else:
                new_entry.pop("app", None)
            target_map[clean_phrase] = new_entry

        self._save_profiles(self.data, target_game_id=game_id)
        return {
            "success": True,
            "scope": "third_party" if is_tp else "game",
            "added": added,
            "updated": updated,
            field_name: target_map,
        }

    def is_third_party_bind_keep_focused(self, game_id: Optional[str], phrase: str) -> Tuple[bool, bool]:
        """
        Returns (is_third_party_bind, keep_game_focused) for a phrase on `game_id`.
        If the phrase belongs to `third_party_keybinds`, resolves its linked app's
        `keep_game_focused` setting (default True for 'Global' or unset).
        """
        gid = game_id or self.data.get("active_profile")
        profile = self.get_profile(gid) if gid else None
        if not isinstance(profile, dict):
            return False, True
        tp_map = profile.get("third_party_keybinds")
        if not isinstance(tp_map, dict) or not tp_map:
            return False, True
        clean = str(phrase or "").lower().strip()
        matched = tp_map.get(clean)
        if not isinstance(matched, dict):
            for k, v in tp_map.items():
                if str(k).lower().strip() == clean and isinstance(v, dict):
                    matched = v
                    break
        if not isinstance(matched, dict):
            return False, True

        app_ref = str(matched.get("app") or "Global").strip()
        if not app_ref or app_ref.lower() == "global":
            return True, True

        apps = self._normalize_companion_apps(profile.get("companion_apps"))
        ref_low = app_ref.lower()
        for app in apps:
            if (
                str(app.get("id") or "").lower() == ref_low
                or str(app.get("name") or "").lower() == ref_low
                or str(app.get("executable") or "").lower() == ref_low
            ):
                return True, bool(app.get("keep_game_focused", True))
        return True, True

    def update_scratchpad(self, game_id: str, section: str, item: Any) -> bool:
        """Appends an entry into a scratchpad section (e.g. quests, notes)."""
        profile = self.get_profile(game_id)
        if not profile:
            return False
        scratchpad = profile.setdefault("scratchpad", {})
        if section not in scratchpad:
            scratchpad[section] = []
        if isinstance(scratchpad[section], list):
            scratchpad[section].append(item)
            self._save_profiles(self.data)
            return True
        return False

    def list_game_extensions(self) -> List[Dict[str, Any]]:
        """Lists discovered Tier 2 community `.py` game extensions and their SHA-256 trust state."""
        from core.game_extensions import list_game_extensions
        return list_game_extensions()

    def trust_game_extension(self, module_id: str, script_name: str = "extension.py") -> Dict[str, Any]:
        """Explicitly approves a Tier 2 `.py` game extension by recording its SHA-256 hash."""
        from core.game_extensions import trust_game_extension
        return trust_game_extension(module_id, script_name=script_name)

    def revoke_game_extension(self, module_id: str) -> Dict[str, Any]:
        """Revokes trust for a Tier 2 `.py` game extension."""
        from core.game_extensions import revoke_game_extension
        return revoke_game_extension(module_id)

    def detect_heuristic_config(self, game_id: str) -> Dict[str, dict]:
        """
        Heuristically searches for game config / keybinding files in standard directories
        (AppData, Saved Games, Documents) or custom profile paths and extracts mappings.
        """
        profile = self.get_profile(game_id) or {}
        search_dirs = []
        if profile.get("config_dir"):
            search_dirs.append(os.path.expandvars(profile["config_dir"]))
        if profile.get("bindings_dir"):
            search_dirs.append(os.path.expandvars(profile["bindings_dir"]))

        display_name = profile.get("display_name", game_id)
        # Standard user locations
        for base_env in [r"%LOCALAPPDATA%", r"%APPDATA%", r"%USERPROFILE%\Saved Games", r"%USERPROFILE%\Documents\My Games"]:
            base = os.path.expandvars(base_env)
            if os.path.exists(base):
                search_dirs.append(os.path.join(base, display_name))
                search_dirs.append(os.path.join(base, game_id))

        discovered = {}
        for sdir in search_dirs:
            if not os.path.exists(sdir):
                continue
            # Look for JSON configs first
            for jfile in glob.glob(os.path.join(sdir, "*.json")):
                try:
                    with open(jfile, "r", encoding="utf-8") as f:
                        jdata = json.load(f)
                    for key in ["keybinds", "bindings", "controls", "keys"]:
                        if isinstance(jdata, dict) and key in jdata and isinstance(jdata[key], dict):
                            for act, bind in jdata[key].items():
                                if isinstance(bind, dict) and "key" in bind:
                                    discovered[act.lower()] = {
                                        "key": str(bind["key"]).lower(),
                                        "modifiers": [m.lower() for m in bind.get("modifiers", [])],
                                        "description": bind.get("description", act),
                                        "source": "heuristic_detected"
                                    }
                                elif isinstance(bind, str):
                                    discovered[act.lower()] = {
                                        "key": bind.lower(),
                                        "modifiers": [],
                                        "description": act,
                                        "source": "heuristic_detected"
                                    }
                except Exception:
                    pass

            # Look for INI / CFG files
            for cfile in glob.glob(os.path.join(sdir, "*.ini")) + glob.glob(os.path.join(sdir, "*.cfg")):
                try:
                    with open(cfile, "r", encoding="utf-8", errors="ignore") as f:
                        for line in f:
                            line = line.strip()
                            if "=" in line and not line.startswith(("#", ";", "[")):
                                k, v = line.split("=", 1)
                                k_clean = k.strip().lower()
                                v_clean = v.strip().lower()
                                from tools.os_controls import SCANCODE_MAP
                                if v_clean in SCANCODE_MAP:
                                    act_phrase = k_clean.replace("action_", "").replace("bind_", "").replace("_", " ")
                                    discovered[act_phrase] = {
                                        "key": v_clean,
                                        "modifiers": [],
                                        "description": k.strip(),
                                        "source": "heuristic_detected"
                                    }
                except Exception:
                    pass

        return discovered

    ALLOWED_COPILOT_VIBES = ("witty", "tactical", "cinematic", "terse")

    def get_copilot_vibe(self, game_id: str) -> Dict[str, str]:
        """Returns the co-pilot vibe preset and free-text custom personality for a game profile."""
        profile = self.get_profile(game_id) or {}
        vibe = str(profile.get("copilot_vibe") or "witty").strip().lower()
        if vibe not in self.ALLOWED_COPILOT_VIBES:
            vibe = "witty"
        custom = str(profile.get("copilot_personality") or "")
        return {"vibe": vibe, "custom_personality": custom}

    def set_copilot_vibe(self, game_id: str, vibe: str = "witty", custom_personality: Optional[str] = None) -> dict:
        """Sets the per-game co-pilot vibe preset and optional unrestricted free-text personality."""
        profile = self.get_profile(game_id)
        if not profile:
            return {"success": False, "error": f"Game profile '{game_id}' not found."}
        norm_vibe = str(vibe or "witty").strip().lower()
        if norm_vibe not in self.ALLOWED_COPILOT_VIBES:
            return {
                "success": False,
                "error": f"Invalid vibe '{vibe}'. Allowed: {', '.join(self.ALLOWED_COPILOT_VIBES)}.",
            }
        profile["copilot_vibe"] = norm_vibe
        if custom_personality is not None:
            profile["copilot_personality"] = str(custom_personality)
        self._save_profiles(self.data, target_game_id=game_id)
        return {
            "success": True,
            "game_id": game_id,
            "vibe": norm_vibe,
            "custom_personality": str(profile.get("copilot_personality") or ""),
        }

    # --- Per-Game Multi-Voice Character Roster (Game-Agnostic) ---

    @staticmethod
    def _slugify_roster_id(raw: str) -> str:
        slug = re.sub(r"[^a-z0-9]+", "_", str(raw or "").strip().lower()).strip("_")
        return slug or "character"

    @staticmethod
    def _normalize_roster_triggers(raw_triggers: Any) -> List[str]:
        if isinstance(raw_triggers, str):
            items = [p.strip().lower() for p in raw_triggers.split(",")]
        elif isinstance(raw_triggers, (list, tuple, set)):
            items = [str(p).strip().lower() for p in raw_triggers]
        else:
            items = []
        seen = set()
        out: List[str] = []
        for item in items:
            if item and item not in seen:
                seen.add(item)
                out.append(item)
        return out

    def _normalize_roster_member(self, raw: Dict[str, Any], fallback_idx: int = 1) -> Dict[str, Any]:
        raw = raw if isinstance(raw, dict) else {}
        name = str(raw.get("name") or "").strip()
        position = str(raw.get("position") or "").strip()
        if not name and position:
            name = position
        elif not position and name:
            position = name
        elif not name and not position:
            name = f"Character {fallback_idx}"
            position = "Companion"
        raw_id = str(raw.get("id") or "").strip()
        char_id = self._slugify_roster_id(raw_id or position or name)
        voice = str(raw.get("voice") or "Achernar").strip() or "Achernar"
        accent = str(raw.get("accent") or "default").strip() or "default"
        voice_pace = normalize_voice_pace(raw.get("voice_pace"), default="natural")
        misc = str(raw.get("misc") or "").strip()
        triggers = self._normalize_roster_triggers(raw.get("triggers"))
        return {
            "id": char_id,
            "name": name,
            "position": position,
            "voice": voice,
            "accent": accent,
            "voice_pace": voice_pace,
            "misc": misc,
            "triggers": triggers,
            "is_primary": bool(raw.get("is_primary", False)),
            "handles_media": bool(raw.get("handles_media", False)),
            "enabled": raw.get("enabled", True) is not False,
        }

    @staticmethod
    def _enforce_single_primary_roster(roster: List[Dict[str, Any]]) -> None:
        if not roster:
            return
        primaries = [m for m in roster if m.get("is_primary") and m.get("enabled", True)]
        if not primaries:
            primaries = [m for m in roster if m.get("is_primary")]
        chosen = primaries[0] if primaries else (next((m for m in roster if m.get("enabled", True)), None) or roster[0])
        for m in roster:
            m["is_primary"] = (m is chosen)

    def is_character_roster_enabled(self, game_id: Optional[str] = None) -> bool:
        """Returns whether the multi-voice Character Roster is enabled for a game (default False = single Co-Pilot Vibe)."""
        gid = game_id or self.data.get("active_profile")
        if not gid:
            return False
        profile = self.get_profile(gid) or {}
        return bool(profile.get("character_roster_enabled", False))

    def set_character_roster_enabled(self, game_id: str, enabled: bool) -> Dict[str, Any]:
        """Enables or disables the per-game multi-voice Character Roster."""
        profile = self.get_profile(game_id)
        if not profile:
            return {"success": False, "error": f"Game profile '{game_id}' not found."}
        if "character_roster" not in profile:
            self.get_character_roster(game_id)
        profile["character_roster_enabled"] = bool(enabled)
        self._save_profiles(self.data, target_game_id=game_id)
        return {
            "success": True,
            "game_id": game_id,
            "enabled": bool(enabled),
            "crew_banter_enabled": bool(profile.get("character_roster_crew_banter", False)),
            "roster": self.get_character_roster(game_id),
        }

    def get_crew_banter_flag(self, game_id: Optional[str] = None) -> bool:
        """Returns the persisted raw Crew Banter toggle for `game_id` (default False)."""
        gid = game_id or self.data.get("active_profile")
        if not gid:
            return False
        profile = self.get_profile(gid) or {}
        return bool(profile.get("character_roster_crew_banter", False))

    def is_crew_banter_enabled(self, game_id: Optional[str] = None) -> bool:
        """Returns True when Character Roster and Crew Banter are enabled with >= 2 enabled characters."""
        gid = game_id or self.data.get("active_profile")
        if not gid or not self.is_character_roster_enabled(gid):
            return False
        if not self.get_crew_banter_flag(gid):
            return False
        enabled_chars = [m for m in self.get_character_roster(gid) if m.get("enabled", True)]
        return len(enabled_chars) >= 2

    def set_crew_banter_enabled(self, game_id: str, enabled: bool) -> Dict[str, Any]:
        """Persists Crew Banter for `game_id` independently of Economy Mode."""
        with self._lock:
            profile = self.get_profile(game_id)
            if not profile:
                return {"success": False, "error": f"Game profile '{game_id}' not found."}
            banter_bool = bool(enabled)
            profile["character_roster_crew_banter"] = banter_bool
            self._save_profiles(self.data, target_game_id=game_id)
            return {
                "success": True,
                "game_id": game_id,
                "crew_banter_enabled": banter_bool,
                "economy_mode": bool(profile.get("economy_mode", False)),
            }

    def get_character_roster(self, game_id: Optional[str] = None) -> List[Dict[str, Any]]:
        """
        Returns the saved Character Roster for `game_id`, hydrating once from the module's
        `default_character_roster` if the profile has not yet initialized `character_roster`.
        """
        gid = game_id or self.data.get("active_profile")
        if not gid:
            return []
        profile = self.get_profile(gid)
        if not profile:
            return []

        if "character_roster" not in profile or profile.get("character_roster") is None:
            seeded: List[Dict[str, Any]] = []
            try:
                from core.game_modules import get_module_for_game
                mod = get_module_for_game(gid, profile=profile)
                defaults = (mod.get("default_character_roster") if isinstance(mod, dict) else None) or []
                for idx, entry in enumerate(defaults, 1):
                    if isinstance(entry, dict):
                        seeded.append(self._normalize_roster_member(entry, fallback_idx=idx))
            except Exception as e:
                logger.debug(f"[ROSTER] Default module hydration skipped for '{gid}': {e}")
            self._enforce_single_primary_roster(seeded)
            profile["character_roster"] = seeded
            self._save_profiles(self.data, target_game_id=gid)
            return [dict(m, triggers=list(m.get("triggers") or [])) for m in seeded]

        raw_list = profile.get("character_roster")
        if not isinstance(raw_list, list):
            return []
        normalized = [
            self._normalize_roster_member(entry, fallback_idx=idx)
            for idx, entry in enumerate(raw_list, 1)
            if isinstance(entry, dict)
        ]
        if normalized:
            self._enforce_single_primary_roster(normalized)
        profile["character_roster"] = normalized
        return [dict(m, triggers=list(m.get("triggers") or [])) for m in normalized]

    def save_character_roster_member(self, game_id: str, member: Dict[str, Any]) -> Dict[str, Any]:
        """Creates or updates a Character Roster entry by `id`, enforcing a single primary invariant."""
        profile = self.get_profile(game_id)
        if not profile:
            return {"success": False, "error": f"Game profile '{game_id}' not found."}
        if not isinstance(member, dict):
            return {"success": False, "error": "Invalid character payload."}

        roster = self.get_character_roster(game_id)
        req_id = str(member.get("id") or "").strip()
        norm = self._normalize_roster_member(member, fallback_idx=len(roster) + 1)

        existing_idx = next(
            (i for i, m in enumerate(roster) if m.get("id", "").lower() == norm["id"].lower()),
            None,
        )
        if req_id and existing_idx is not None:
            roster[existing_idx] = norm
        elif not req_id and existing_idx is not None:
            base_id = norm["id"]
            suffix = 2
            existing_ids = {m.get("id", "").lower() for m in roster}
            while f"{base_id}_{suffix}" in existing_ids:
                suffix += 1
            norm["id"] = f"{base_id}_{suffix}"
            roster.append(norm)
        else:
            roster.append(norm)

        if norm.get("is_primary"):
            for m in roster:
                m["is_primary"] = (m["id"] == norm["id"])
        else:
            self._enforce_single_primary_roster(roster)

        if norm.get("handles_media"):
            for m in roster:
                m["handles_media"] = (m["id"] == norm["id"])

        profile["character_roster"] = roster
        self._save_profiles(self.data, target_game_id=game_id)
        saved_copy = next((dict(m, triggers=list(m.get("triggers") or [])) for m in roster if m["id"] == norm["id"]), norm)
        return {
            "success": True,
            "game_id": game_id,
            "member": saved_copy,
            "roster": [dict(m, triggers=list(m.get("triggers") or [])) for m in roster],
        }

    def delete_character_roster_member(self, game_id: str, member_id: str) -> Dict[str, Any]:
        """Removes a Character Roster member and promotes a remaining enabled character if primary was deleted."""
        profile = self.get_profile(game_id)
        if not profile:
            return {"success": False, "error": f"Game profile '{game_id}' not found."}
        roster = self.get_character_roster(game_id)
        target = str(member_id or "").strip().lower()
        new_roster = [m for m in roster if str(m.get("id") or "").strip().lower() != target]
        if len(new_roster) == len(roster):
            return {"success": False, "error": f"Character '{member_id}' not found."}
        if new_roster:
            self._enforce_single_primary_roster(new_roster)
        profile["character_roster"] = new_roster
        self._save_profiles(self.data, target_game_id=game_id)
        return {
            "success": True,
            "game_id": game_id,
            "deleted_id": member_id,
            "roster": [dict(m, triggers=list(m.get("triggers") or [])) for m in new_roster],
        }

    # --- Elite Dangerous Carrier Rosters (Fleet Carrier & Squadron Carrier) ---

    @staticmethod
    def _resolve_carrier_prefix(roster_kind: str) -> str:
        kind = str(roster_kind or "").strip().lower()
        if kind in CARRIER_ROSTER_PREFIX_MAP:
            return CARRIER_ROSTER_PREFIX_MAP[kind]
        raise ValueError(f"Unsupported carrier roster kind '{roster_kind}'. Expected 'fleet_carrier' or 'squadron_carrier'.")

    def get_carrier_roster_config(self, game_id: Optional[str], roster_kind: str, _auto_detect: bool = True) -> Dict[str, Any]:
        """Returns persisted Fleet Carrier or Squadron Carrier roster config from data/games/<game_id>.json."""
        prefix = self._resolve_carrier_prefix(roster_kind)
        gid = game_id or self.data.get("active_profile")
        if not gid:
            return {
                "success": False,
                "roster_kind": prefix,
                "enabled": False,
                "random_voices": False,
                "identifier": "",
                "market_id": None,
                "roster": [],
            }
        profile = self.get_profile(gid)
        if not profile:
            return {
                "success": False,
                "roster_kind": prefix,
                "enabled": False,
                "random_voices": False,
                "identifier": "",
                "market_id": None,
                "roster": [],
            }

        if f"{prefix}_roster" not in profile or profile.get(f"{prefix}_roster") is None:
            seeded: List[Dict[str, Any]] = []
            try:
                if self._is_elite_dangerous_game(gid, profile):
                    for idx, entry in enumerate(DEFAULT_CARRIER_ROSTERS_BY_KIND.get(prefix, []), 1):
                        norm_entry = self._normalize_roster_member(entry, fallback_idx=idx)
                        norm_entry["is_primary"] = False
                        seeded.append(norm_entry)
            except Exception as e:
                logger.debug(f"[CARRIER_ROSTER] Default hydration skipped for '{gid}': {e}")
            profile[f"{prefix}_roster"] = seeded
            self._save_profiles(self.data, target_game_id=gid)
            raw_list = seeded
        else:
            raw_list = profile.get(f"{prefix}_roster")
            if not isinstance(raw_list, list):
                raw_list = []

        normalized = []
        for idx, entry in enumerate(raw_list, 1):
            if isinstance(entry, dict):
                norm_entry = self._normalize_roster_member(entry, fallback_idx=idx)
                norm_entry["is_primary"] = False
                normalized.append(norm_entry)
        profile[f"{prefix}_roster"] = normalized

        # Auto-populate carrier identifier from Elite Dangerous journal logs on first load if not manually overridden
        if (
            _auto_detect
            and not str(profile.get(f"{prefix}_identifier") or "").strip()
            and not bool(profile.get(f"{prefix}_manual_override", False))
        ):
            try:
                if self._is_elite_dangerous_game(gid, profile):
                    self.detect_carrier_from_journals(gid, roster_kind=prefix, force_overwrite=False)
            except Exception as e:
                logger.debug(f"[CARRIER_ROSTER] Journal auto-detect skipped for '{gid}': {e}")

        return {
            "success": True,
            "game_id": gid,
            "roster_kind": prefix,
            "enabled": bool(profile.get(f"{prefix}_roster_enabled", False)),
            "random_voices": bool(profile.get(f"{prefix}_random_voices", False)),
            "identifier": str(profile.get(f"{prefix}_identifier") or "").strip(),
            "market_id": profile.get(f"{prefix}_market_id"),
            "roster": [dict(m, triggers=list(m.get("triggers") or [])) for m in normalized],
        }

    def set_carrier_roster_settings(
        self,
        game_id: str,
        roster_kind: str,
        enabled: Optional[bool] = None,
        random_voices: Optional[bool] = None,
        identifier: Optional[str] = None,
        market_id: Optional[Any] = None,
    ) -> Dict[str, Any]:
        """Updates Fleet/Squadron Carrier roster flags and ownership identifier in the private game profile."""
        prefix = self._resolve_carrier_prefix(roster_kind)
        profile = self.get_profile(game_id)
        if not profile:
            return {"success": False, "error": f"Game profile '{game_id}' not found."}

        if enabled is not None:
            profile[f"{prefix}_roster_enabled"] = bool(enabled)
        if random_voices is not None:
            profile[f"{prefix}_random_voices"] = bool(random_voices)
        if identifier is not None:
            profile[f"{prefix}_identifier"] = str(identifier).strip()
            profile[f"{prefix}_manual_override"] = True
        if market_id is not None:
            profile[f"{prefix}_market_id"] = market_id
        if f"{prefix}_roster" not in profile or not isinstance(profile.get(f"{prefix}_roster"), list):
            profile[f"{prefix}_roster"] = []

        self._save_profiles(self.data, target_game_id=game_id)
        return self.get_carrier_roster_config(game_id, prefix)

    def save_carrier_roster_member(self, game_id: str, roster_kind: str, member: Dict[str, Any]) -> Dict[str, Any]:
        """Creates or updates a character in the Fleet Carrier or Squadron Carrier roster."""
        prefix = self._resolve_carrier_prefix(roster_kind)
        profile = self.get_profile(game_id)
        if not profile:
            return {"success": False, "error": f"Game profile '{game_id}' not found."}
        if not isinstance(member, dict):
            return {"success": False, "error": "Invalid character payload."}

        cfg = self.get_carrier_roster_config(game_id, prefix)
        roster = list(cfg.get("roster") or [])
        req_id = str(member.get("id") or "").strip()
        norm = self._normalize_roster_member(member, fallback_idx=len(roster) + 1)
        norm["is_primary"] = False

        existing_idx = next(
            (i for i, m in enumerate(roster) if m.get("id", "").lower() == norm["id"].lower()),
            None,
        )
        if req_id and existing_idx is not None:
            roster[existing_idx] = norm
        elif not req_id and existing_idx is not None:
            base_id = norm["id"]
            suffix = 2
            existing_ids = {m.get("id", "").lower() for m in roster}
            while f"{base_id}_{suffix}" in existing_ids:
                suffix += 1
            norm["id"] = f"{base_id}_{suffix}"
            roster.append(norm)
        else:
            roster.append(norm)

        profile[f"{prefix}_roster"] = roster
        self._save_profiles(self.data, target_game_id=game_id)
        saved_copy = next((dict(m, triggers=list(m.get("triggers") or [])) for m in roster if m["id"] == norm["id"]), norm)
        res = self.get_carrier_roster_config(game_id, prefix)
        res["member"] = saved_copy
        return res

    def delete_carrier_roster_member(self, game_id: str, roster_kind: str, member_id: str) -> Dict[str, Any]:
        """Removes a member from the Fleet Carrier or Squadron Carrier roster."""
        prefix = self._resolve_carrier_prefix(roster_kind)
        profile = self.get_profile(game_id)
        if not profile:
            return {"success": False, "error": f"Game profile '{game_id}' not found."}
        cfg = self.get_carrier_roster_config(game_id, prefix)
        roster = list(cfg.get("roster") or [])
        target = str(member_id or "").strip().lower()
        new_roster = [m for m in roster if str(m.get("id") or "").strip().lower() != target]
        if len(new_roster) == len(roster):
            return {"success": False, "error": f"Character '{member_id}' not found."}
        profile[f"{prefix}_roster"] = new_roster
        self._save_profiles(self.data, target_game_id=game_id)
        res = self.get_carrier_roster_config(game_id, prefix)
        res["deleted_id"] = member_id
        return res

    def reset_carrier_roster_defaults(self, game_id: str, roster_kind: str) -> Dict[str, Any]:
        """Restores the curated starter crew for the Fleet Carrier or Squadron Carrier roster."""
        prefix = self._resolve_carrier_prefix(roster_kind)
        profile = self.get_profile(game_id)
        if not profile:
            return {"success": False, "error": f"Game profile '{game_id}' not found."}
        seeded: List[Dict[str, Any]] = []
        for idx, entry in enumerate(DEFAULT_CARRIER_ROSTERS_BY_KIND.get(prefix, []), 1):
            norm_entry = self._normalize_roster_member(entry, fallback_idx=idx)
            norm_entry["is_primary"] = False
            seeded.append(norm_entry)
        profile[f"{prefix}_roster"] = seeded
        self._save_profiles(self.data, target_game_id=game_id)
        return self.get_carrier_roster_config(game_id, prefix)

    def randomize_carrier_roster_voices(self, game_id: str, roster_kind: str) -> Dict[str, Any]:
        """
        Randomly assigns unique voices from the full cached TTS voice catalog and
        varied accents across all members of the Fleet Carrier or Squadron Carrier roster.
        """
        prefix = self._resolve_carrier_prefix(roster_kind)
        profile = self.get_profile(game_id)
        if not profile:
            return {"success": False, "error": f"Game profile '{game_id}' not found."}

        cfg = self.get_carrier_roster_config(game_id, prefix)
        roster = list(cfg.get("roster") or [])
        if not roster:
            return cfg

        from core.voice_catalog import STUDIO_CLASSIC_RAW, get_cached_voices_offline
        pool = list(get_cached_voices_offline() or [])
        en_pool = [
            v for v in pool
            if isinstance(v, dict)
            and (
                not str(v.get("language_code") or "").strip()
                or str(v.get("language_code") or "").lower().startswith("en")
            )
        ]
        candidates = en_pool or pool
        voice_ids = [
            str(v.get("id") or v.get("api_id") or v.get("display_name") or "").strip()
            for v in candidates
            if isinstance(v, dict)
        ]
        voice_ids = list(dict.fromkeys(vid for vid in voice_ids if vid))
        if not voice_ids:
            voice_ids = [v["name"] for v in STUDIO_CLASSIC_RAW]

        accents = ["default", "british", "american", "scottish", "irish", "australian", "canadian", "nordic"]
        if len(voice_ids) >= len(roster):
            picked_voices = random.sample(voice_ids, len(roster))
        else:
            picked_voices = [random.choice(voice_ids) for _ in roster]

        for member, chosen_voice in zip(roster, picked_voices):
            member["voice"] = chosen_voice
            member["accent"] = random.choice(accents)

        profile[f"{prefix}_roster"] = roster
        self._save_profiles(self.data, target_game_id=game_id)
        return self.get_carrier_roster_config(game_id, prefix)

    def auto_learn_fleet_carrier(
        self,
        game_id: str,
        name: str = "",
        callsign: str = "",
        market_id: Any = None,
    ) -> bool:
        """
        Records the user's owned Fleet Carrier from Elite's `CarrierStats` event into
        data/games/<game_id>.json without overwriting a manually entered identifier.
        """
        profile = self.get_profile(game_id)
        if not profile:
            return False
        clean_name = str(name or "").strip()
        clean_callsign = str(callsign or "").strip()
        changed = False

        if market_id is not None and profile.get("fleet_carrier_market_id") != market_id:
            profile["fleet_carrier_market_id"] = market_id
            changed = True

        existing_ident = str(profile.get("fleet_carrier_identifier") or "").strip()
        if not existing_ident and (clean_name or clean_callsign):
            if clean_name and clean_callsign and clean_callsign.lower() not in clean_name.lower():
                learned = f"{clean_name} ({clean_callsign})"
            else:
                learned = clean_name or clean_callsign
            profile["fleet_carrier_identifier"] = learned
            changed = True

        if changed:
            self._save_profiles(self.data, target_game_id=game_id)
        return changed

    @staticmethod
    def _format_carrier_identifier(name: str = "", callsign: str = "") -> str:
        clean_name = str(name or "").strip()
        clean_callsign = str(callsign or "").strip()
        if clean_name and clean_callsign and clean_callsign.lower() not in clean_name.lower():
            return f"{clean_name} ({clean_callsign})"
        return clean_name or clean_callsign

    def detect_carrier_from_journals(
        self,
        game_id: str,
        roster_kind: Optional[str] = None,
        force_overwrite: bool = False,
    ) -> Dict[str, Any]:
        """
        Scans Elite Dangerous journal / pilot profile data (`CarrierStats`) to auto-populate
        the user's Fleet Carrier or Squadron Carrier Name / Callsign in `data/games/<game_id>.json`.
        """
        profile = self.get_profile(game_id)
        if not profile:
            return {"success": False, "error": f"Game profile '{game_id}' not found."}

        target_prefix = self._resolve_carrier_prefix(roster_kind) if roster_kind else None
        found_by_kind: Dict[str, Dict[str, Any]] = {}

        # 1. Fast path via existing LocalProfileIndexer (`carrier` collection -> CarrierStats)
        try:
            qres = self.query_local_player_profile(game_id, category="carrier")
            for item in (qres.get("items") or []):
                raw = item.get("raw") if isinstance(item, dict) else None
                if not isinstance(raw, dict):
                    continue
                ctype = str(raw.get("CarrierType") or "").strip().lower()
                kind = "squadron_carrier" if "squadron" in ctype else "fleet_carrier"
                if kind not in found_by_kind:
                    found_by_kind[kind] = raw
        except Exception as e:
            logger.debug(f"[CARRIER_DETECT] Local profile index lookup failed: {e}")

        # 2. Scan recent journals for CarrierStats OR CarrierLocation + MarketID/Callsign correlation
        if (target_prefix and target_prefix not in found_by_kind) or (not target_prefix and "squadron_carrier" not in found_by_kind):
            try:
                cfg = self._get_module_local_profile_cfg(game_id, profile=profile)
                globs = (cfg.get("paths") or cfg.get("path_globs")) if isinstance(cfg, dict) else None
                if isinstance(globs, list):
                    files: List[str] = []
                    for pat in globs:
                        expanded = os.path.expandvars(os.path.expanduser(str(pat)))
                        files.extend(glob.glob(expanded))
                    files = sorted(set(files), key=lambda p: os.path.getmtime(p) if os.path.exists(p) else 0.0, reverse=True)[:30]

                    owned_ids_by_kind: Dict[str, Any] = {}
                    callsign_by_mid: Dict[str, str] = {}
                    full_signal_by_callsign: Dict[str, str] = {}
                    callsign_re = re.compile(r"\b([A-Za-z0-9]{3}-[A-Za-z0-9]{3})\b")

                    for fp in files:
                        try:
                            with open(fp, "r", encoding="utf-8", errors="replace") as fh:
                                lines = fh.readlines()
                        except Exception:
                            continue
                        for line in reversed(lines):
                            if (
                                '"CarrierStats"' not in line
                                and '"CarrierLocation"' not in line
                                and '"MarketID"' not in line
                                and '"FleetCarrier"' not in line
                                and '"SquadronCarrier"' not in line
                            ):
                                continue
                            try:
                                ev = json.loads(line)
                            except Exception:
                                continue
                            if not isinstance(ev, dict):
                                continue
                            ev_name = str(ev.get("event") or "").strip()

                            if ev_name == "CarrierStats":
                                ctype = str(ev.get("CarrierType") or "").strip().lower()
                                kind = "squadron_carrier" if "squadron" in ctype else "fleet_carrier"
                                if kind not in found_by_kind:
                                    found_by_kind[kind] = ev
                            elif ev_name == "CarrierLocation":
                                ctype = str(ev.get("CarrierType") or "").strip().lower()
                                kind = "squadron_carrier" if "squadron" in ctype else "fleet_carrier"
                                cid = ev.get("CarrierID")
                                if cid is not None and kind not in owned_ids_by_kind:
                                    owned_ids_by_kind[kind] = cid
                            elif ev_name in ("Location", "Docked", "DockingGranted", "Shipyard", "StoredShips", "Undocked"):
                                mid = ev.get("MarketID")
                                st_name = str(ev.get("StationName") or "").strip()
                                if mid is not None and st_name and str(mid) not in callsign_by_mid:
                                    m_cs = callsign_re.search(st_name)
                                    if m_cs:
                                        callsign_by_mid[str(mid)] = m_cs.group(1).upper()
                            elif ev_name in ("FSSSignalDiscovered", "ReceiveText"):
                                raw_sig = str(ev.get("SignalName") or ev.get("From") or "").strip()
                                if raw_sig:
                                    m_cs = callsign_re.search(raw_sig)
                                    if m_cs:
                                        cs = m_cs.group(1).upper()
                                        if cs not in full_signal_by_callsign and len(raw_sig) > len(cs):
                                            name_part = raw_sig[:m_cs.start()].strip(" -–—()")
                                            if name_part:
                                                full_signal_by_callsign[cs] = name_part

                    # Synthesize carrier records from CarrierLocation + MarketID/Callsign when CarrierStats wasn't emitted
                    for kind, cid in owned_ids_by_kind.items():
                        if kind in found_by_kind:
                            continue
                        cs = callsign_by_mid.get(str(cid), "")
                        name_part = full_signal_by_callsign.get(cs, "") if cs else ""
                        if cs or name_part:
                            found_by_kind[kind] = {
                                "Name": name_part.title() if name_part.isupper() else name_part,
                                "Callsign": cs,
                                "MarketID": cid,
                                "CarrierID": cid,
                            }
            except Exception as e:
                logger.debug(f"[CARRIER_DETECT] Journal scan error: {e}")

        changed = False
        for kind, raw in found_by_kind.items():
            if target_prefix and kind != target_prefix:
                continue
            ident = self._format_carrier_identifier(raw.get("Name", ""), raw.get("Callsign", ""))
            mid = raw.get("MarketID") if raw.get("MarketID") is not None else raw.get("CarrierID")
            if not ident:
                continue
            existing = str(profile.get(f"{kind}_identifier") or "").strip()
            manual = bool(profile.get(f"{kind}_manual_override", False))
            if force_overwrite or (not existing and not manual):
                profile[f"{kind}_identifier"] = ident
                if mid is not None:
                    profile[f"{kind}_market_id"] = mid
                if force_overwrite:
                    profile[f"{kind}_manual_override"] = False
                changed = True

        if changed:
            self._save_profiles(self.data, target_game_id=game_id)

        if target_prefix:
            res = self.get_carrier_roster_config(game_id, target_prefix, _auto_detect=False)
            res["detected"] = target_prefix in found_by_kind
            return res
        return {"success": True, "detected_kinds": list(found_by_kind.keys())}

    def detect_addressed_roster_character(self, game_id: Optional[str], user_text: Optional[str]) -> Optional[Dict[str, Any]]:
        """Matches direct character addressing at the start of `user_text` (e.g. 'Seraphina, ...' or 'Hey Tactical ...')."""
        if not user_text or not self.is_character_roster_enabled(game_id):
            return None
        roster = [m for m in self.get_character_roster(game_id) if m.get("enabled", True)]
        if not roster:
            return None
        clean_text = re.sub(r"^(?:hey|hi|yo|ok|okay|uh|um)[,\s]+", "", str(user_text).strip(), flags=re.IGNORECASE)
        if not clean_text:
            return None

        candidates: List[Tuple[str, Dict[str, Any]]] = []
        for m in roster:
            for alias in (m.get("name"), m.get("position"), m.get("id")):
                alias_s = str(alias or "").strip()
                if alias_s:
                    candidates.append((alias_s, m))
        candidates.sort(key=lambda item: len(item[0]), reverse=True)

        for alias_s, member in candidates:
            pattern = rf"^{re.escape(alias_s)}(?:[,:!?\-—]|\s|$)"
            if re.match(pattern, clean_text, flags=re.IGNORECASE):
                return member
        return None

    def resolve_roster_character(
        self,
        game_id: Optional[str] = None,
        char_id: Optional[str] = None,
        topic_hint: Optional[str] = None,
        user_text: Optional[str] = None,
        require_enabled: bool = True,
    ) -> Optional[Dict[str, Any]]:
        """
        Resolves the best Character Roster entry via:
        1. Exact case-insensitive match on `char_id` against `id`, `name`, or `position`
        2. Direct addressing match at the start of `user_text`
        3. Trigger keyword match against `topic_hint`
        4. Fallback to the `is_primary=True` enabled character
        """
        gid = game_id or self.data.get("active_profile")
        if not gid:
            return None
        if require_enabled and not self.is_character_roster_enabled(gid):
            return None
        roster = [m for m in self.get_character_roster(gid) if m.get("enabled", True)]
        if not roster:
            return None

        # 1. Exact match on char_id (id, name, or position)
        if char_id:
            needle = str(char_id).strip().lower()
            needle_slug = self._slugify_roster_id(needle)
            for m in roster:
                if (
                    str(m.get("id") or "").strip().lower() == needle
                    or str(m.get("id") or "").strip().lower() == needle_slug
                    or str(m.get("name") or "").strip().lower() == needle
                    or str(m.get("position") or "").strip().lower() == needle
                ):
                    return m

        # 2. Direct addressing in user_text
        if user_text:
            addressed = self.detect_addressed_roster_character(gid, user_text)
            if addressed:
                return addressed

        # 3. Deterministic trigger keyword match against topic_hint
        if topic_hint:
            hint_low = str(topic_hint).lower()
            best_member = None
            best_score = 0
            for m in roster:
                score = 0
                for trig in (m.get("triggers") or []):
                    t_low = str(trig or "").strip().lower()
                    if not t_low:
                        continue
                    if re.search(rf"(?<![a-z0-9]){re.escape(t_low)}(?![a-z0-9])", hint_low):
                        score += 2
                    elif t_low in hint_low:
                        score += 1
                if score > best_score:
                    best_score = score
                    best_member = m
            if best_member is not None:
                return best_member

        # 4. Primary fallback
        return next((m for m in roster if m.get("is_primary")), None) or roster[0]

    _MEDIA_ROLE_KEYWORDS = (
        "music", "media", "audio", "radio", "dj", "playlist",
        "entertainment", "comms", "communications", "bard", "morale",
    )

    def resolve_media_crew_member(
        self,
        game_id: Optional[str] = None,
        user_text: Optional[str] = None,
        require_enabled: bool = True,
    ) -> Optional[Dict[str, Any]]:
        """
        Game-agnostic resolver for the crew/companion member who handles music & media callouts.
        Priority:
          1. Directly addressed character at the start of `user_text`
          2. Explicit `handles_media=True` member
          3. Automatic role/trigger match (music/media/audio/radio/comms/bard/morale)
          4. Primary fallback
        """
        gid = game_id or self.data.get("active_profile")
        if not gid:
            return None
        if require_enabled and not self.is_character_roster_enabled(gid):
            return None
        roster = [m for m in self.get_character_roster(gid) if m.get("enabled", True)]
        if not roster:
            return None

        # 1. Direct addressing
        if user_text:
            addressed = self.detect_addressed_roster_character(gid, user_text)
            if addressed:
                return addressed

        # 2. Explicit Handles Music / Media toggle
        explicit = next((m for m in roster if m.get("handles_media")), None)
        if explicit is not None:
            return explicit

        # 3. Automatic role/trigger match
        best_member = None
        best_score = 0
        for m in roster:
            score = 0
            pos_low = str(m.get("position") or "").lower()
            for kw in self._MEDIA_ROLE_KEYWORDS:
                if re.search(rf"(?<![a-z0-9]){re.escape(kw)}(?![a-z0-9])", pos_low):
                    score += 2
            for trig in (m.get("triggers") or []):
                t_low = str(trig or "").strip().lower()
                if not t_low:
                    continue
                for kw in self._MEDIA_ROLE_KEYWORDS:
                    if t_low == kw or re.search(rf"(?<![a-z0-9]){re.escape(kw)}(?![a-z0-9])", t_low):
                        score += 2
                    elif kw in t_low:
                        score += 1
            if score > best_score:
                best_score = score
                best_member = m
        if best_member is not None and best_score > 0:
            return best_member

        # 4. Primary fallback
        return next((m for m in roster if m.get("is_primary")), None) or roster[0]

    def build_character_roster_directive(
        self,
        game_id: Optional[str] = None,
        include_crew_banter: bool = True,
    ) -> str:
        """Builds a compact, cache-friendly CHARACTER ROSTER prompt block when enabled."""
        gid = game_id or self.data.get("active_profile")
        if not gid or not self.is_character_roster_enabled(gid):
            return ""
        roster = [m for m in self.get_character_roster(gid) if m.get("enabled", True)]
        if not roster:
            return ""
        lines = [
            "=== CHARACTER ROSTER (MULTI-VOICE COMPANIONS) ===",
            "Active crew/companions for this game:",
        ]
        for m in roster:
            cid = m.get("id", "")
            cname = m.get("name", "")
            cpos = m.get("position", "")
            role_lbl = f"{cname} ({cpos})" if (cpos and cpos.lower() != cname.lower()) else cname
            prim = " [PRIMARY]" if m.get("is_primary") else ""
            media_tag = " [MUSIC/MEDIA]" if m.get("handles_media") else ""
            trigs = ", ".join(m.get("triggers") or []) or "general"
            misc = str(m.get("misc") or "").strip()
            note = f" | Persona: {misc}" if misc else ""
            lines.append(f"- [{cid}] {role_lbl}{prim}{media_tag} | Triggers: {trigs}{note}")
        lines.extend([
            "ROUTING RULES:",
            "- Prefix EVERY response with `[CHAR:<id>]` (or `[CHAR:<id>|<delivery>]` for emotional cues like `[CHAR:tactical|urgent]`, `[CHAR:copilot|whispering]`, `[CHAR:science|excited]`) indicating which character is speaking.",
            "- If the turn starts with `[ADDRESSED_CHARACTER: <id>]`, that character MUST respond.",
            "- Otherwise pick the character whose position/triggers match the topic, or default to the `[PRIMARY]` character.",
            "- Stay fully in that character's persona, keep spoken text strictly verbatim (never put stage directions like `*whispers*` or `(shouting)` inside the spoken line), and never speak the `[CHAR:...]` tag aloud as prose.",
        ])
        media_member = self.resolve_media_crew_member(gid, require_enabled=False)
        if media_member is not None:
            lines.append(
                f"- For music, playlist, radio, or media playback requests (`play_music`, `watch_video`, `control_media_playback`), "
                f"[{media_member.get('id', '')}] {media_member.get('name', '')} handles cabin/companion media in-character "
                "(unless another character was directly addressed)."
            )
        if include_crew_banter and self.is_crew_banter_enabled(gid):
            lines.extend([
                "CREW BANTER (ENABLED):",
                "- When a callout, lore/science tidbit, navigation update, or political/security remark naturally invites a cross-station reaction from another crew member (e.g., Navigation makes a route callout and First Officer quips; First Officer shares ship/science lore and Science/Engineering adds a follow-up; or political/security news prompts Tactical/Combat to weigh in), you may emit a brief 2-speaker exchange with EACH speaker on its own line prefixed by `[CHAR:<id>]`.",
                "- When reacting to or building on another crew member's remark, occasionally address or refer to them by their configured Name (e.g., 'Good catch, Fenrir' or 'What do you think, Data?').",
                "- Keep Crew Banter concise (max 2 speakers total, 1 short reaction sentence for the second speaker) and keep routine terse action confirmations single-speaker.",
            ])
        return "\n".join(lines)

    def record_session_location(self, name: str, kind: str, sector: str) -> None:
        """
        Records a typed in-session location mapping (e.g. Port / Settlement / Carrier -> parent Sector)
        so Soleneth maintains exact distinction between Ports/Settlements and routable Sectors across turns & compactions.
        """
        n_clean = str(name or "").strip()
        s_clean = str(sector or "").strip()
        if not n_clean or not s_clean or s_clean.lower() == "unknown":
            return
        k_clean = str(kind or "Port/Settlement").strip()
        key = re.sub(r"[^a-z0-9]+", " ", n_clean.lower()).strip()
        if not key:
            return
        with self._lock:
            if not hasattr(self, "_session_locations") or not isinstance(self._session_locations, dict):
                self._session_locations = {}
            self._session_locations[key] = {
                "name": n_clean,
                "kind": k_clean,
                "sector": s_clean,
                "updated_at": time.time(),
            }
            if len(self._session_locations) > 50:
                oldest = sorted(self._session_locations.items(), key=lambda kv: kv[1].get("updated_at", 0.0))[:15]
                for old_k, _ in oldest:
                    self._session_locations.pop(old_k, None)

    def get_session_locations(self) -> List[Dict[str, Any]]:
        """Returns recent typed session locations newest-first."""
        with self._lock:
            items = list(getattr(self, "_session_locations", {}).values())
        items.sort(key=lambda x: float(x.get("updated_at") or 0.0), reverse=True)
        return items

    def format_extension_live_telemetry_context(
        self,
        game_id: Optional[str] = None,
        state_snapshot: Optional[Dict[str, Any]] = None,
    ) -> str:
        """Queries matching active GameExtensions for concise dynamic objectives/missions context."""
        gid = str(game_id or (self.data or {}).get("active_profile") or "").strip()
        if not gid:
            return ""
        prof = self.get_profile(gid) if hasattr(self, "get_profile") else None
        st = state_snapshot
        if st is None:
            adp = getattr(self, "active_telemetry_adapter", None)
            if adp is not None and hasattr(adp, "get_state"):
                try:
                    raw_st = adp.get_state()
                    st = raw_st if isinstance(raw_st, dict) else {}
                except Exception:
                    st = {}
            else:
                st = {}
        ext_map = getattr(self, "active_extensions", None)
        if not isinstance(ext_map, dict) or not ext_map:
            return ""
        blocks: List[str] = []
        for ext in ext_map.values():
            try:
                if (
                    hasattr(ext, "matches_game")
                    and ext.matches_game(gid, prof)
                    and hasattr(ext, "describe_live_telemetry_context")
                ):
                    out = str(ext.describe_live_telemetry_context(gid, state_snapshot=st, profile=prof) or "").strip()
                    if out:
                        blocks.append(out)
            except Exception:
                continue
        return "\n".join(blocks)

    def format_session_locations_context(self, limit: int = 8) -> str:
        """Compact prompt block listing recent Port/Settlement -> Sector mappings for accurate routing."""
        items = self.get_session_locations()[:limit]
        if not items:
            return ""
        lines = [f"- {it['name']} [{it['kind']}] -> Sector: {it['sector']}" for it in items]
        return "[KNOWN SESSION LOCATIONS — ROUTE ONLY TO SECTORS, NEVER PORTS/SETTLEMENTS]:\n" + "\n".join(lines)

    def get_confirmation_level(self, game_id: Optional[str] = None) -> str:
        """Returns the per-game Action Confirmation level ('silent' | 'succinct' | 'verbose')."""
        gid = str(game_id or (self.data or {}).get("active_profile") or "").strip()
        prof = self.get_profile(gid) if gid else None
        lvl = str((prof or {}).get("confirmation_level") or "verbose").strip().lower()
        return lvl if lvl in ("silent", "succinct", "verbose") else "verbose"

    def set_confirmation_level(self, game_id: Optional[str] = None, level: Optional[str] = None) -> Dict[str, Any]:
        """Persists the per-game Action Confirmation level into that game's profile."""
        # Support both set_confirmation_level(game_id, level) and legacy single-arg set_confirmation_level(level)
        if level is None and str(game_id or "").strip().lower() in ("silent", "succinct", "verbose"):
            level = game_id
            game_id = None
        gid = str(game_id or (self.data or {}).get("active_profile") or "").strip()
        prof = self.get_profile(gid) if gid else None
        if not isinstance(prof, dict):
            return {"success": False, "error": f"Game profile '{gid}' not found."}
        norm = str(level or "verbose").strip().lower()
        if norm not in ("silent", "succinct", "verbose"):
            norm = "verbose"
        with self._lock:
            prof["confirmation_level"] = norm
            self._save_profiles(self.data, target_game_id=gid)
        return {"success": True, "game_id": gid, "level": norm}

    def get_response_length(self, game_id: Optional[str] = None) -> str:
        """Returns the per-game Co-Pilot Response Length ('concise' | 'balanced' | 'detailed')."""
        gid = str(game_id or (self.data or {}).get("active_profile") or "").strip()
        prof = self.get_profile(gid) if gid else None
        lvl = str((prof or {}).get("response_length") or "balanced").strip().lower()
        return lvl if lvl in ("concise", "balanced", "detailed") else "balanced"

    def set_response_length(self, game_id: Optional[str] = None, level: Optional[str] = None) -> Dict[str, Any]:
        """Persists the per-game Co-Pilot Response Length into that game's profile."""
        gid = str(game_id or (self.data or {}).get("active_profile") or "").strip()
        prof = self.get_profile(gid) if gid else None
        if not isinstance(prof, dict):
            return {"success": False, "error": f"Game profile '{gid}' not found."}
        norm = str(level or "balanced").strip().lower()
        if norm not in ("concise", "balanced", "detailed"):
            norm = "balanced"
        with self._lock:
            prof["response_length"] = norm
            self._save_profiles(self.data, target_game_id=gid)
        return {"success": True, "game_id": gid, "level": norm}

    # --- Per-Game Self-Healing STT Lexicon (100% Game-Agnostic) ---

    _STT_STOP_WORDS = frozenset({
        "a", "an", "the", "and", "or", "but", "for", "with", "from", "that", "this",
        "have", "has", "had", "what", "where", "when", "how", "why", "who", "yes", "no",
        "ok", "okay", "please", "stop", "start", "open", "close", "show", "check",
        "tell", "give", "make", "take", "turn", "set", "get", "put", "run", "go",
        "back", "next", "last", "more", "less", "all", "my", "our", "your", "can",
        "will", "just", "now", "here", "there", "on", "off", "up", "down", "in", "out",
        "to", "of", "at", "by", "is", "are", "was", "were", "be", "it", "we", "you",
    })

    def _get_module_stt_corrections(self, game_id: str, profile: Optional[dict] = None) -> Dict[str, str]:
        try:
            from core.game_modules import get_module_for_game
            cache = getattr(self, "_module_stt_cache", None)
            if not isinstance(cache, dict):
                cache = {}
                self._module_stt_cache = cache

            cached = cache.get(game_id)
            if cached and len(cached) == 3:
                c_path, c_mtime, c_map = cached
                if c_path and os.path.isfile(c_path):
                    try:
                        cur_mtime = os.path.getmtime(c_path)
                        if cur_mtime == c_mtime:
                            return dict(c_map)
                    except OSError:
                        pass

            mod = get_module_for_game(game_id, profile=profile) or {}
            mod_path = str(mod.get("_source_path") or "").strip() if isinstance(mod, dict) else ""
            raw = mod.get("stt_corrections") if isinstance(mod, dict) else None
            parsed = (
                {
                    re.sub(r"\s+", " ", str(k).strip()).lower(): str(v).strip()
                    for k, v in raw.items()
                    if str(k).strip() and str(v).strip()
                }
                if isinstance(raw, dict)
                else {}
            )
            if mod_path and os.path.isfile(mod_path):
                try:
                    cache[game_id] = (mod_path, os.path.getmtime(mod_path), dict(parsed))
                except OSError:
                    pass
            return parsed
        except Exception as exc:
            logger.warning("[STT LEXICON] Failed loading module defaults for '%s': %s", game_id, exc)
        return {}

    def _collect_profile_command_vocabulary(self, game_id: str, profile: Optional[dict] = None) -> Tuple[set, set]:
        """Returns (exact_phrases, word_tokens_in_multiword_commands) for collision guarding."""
        prof = profile if isinstance(profile, dict) else self.get_profile(game_id)
        phrases: List[str] = []
        if isinstance(prof, dict):
            for bucket_name in ("keybinds", "actions", "third_party_keybinds", "sequences"):
                bucket = prof.get(bucket_name)
                if not isinstance(bucket, dict):
                    continue
                for key, entry in bucket.items():
                    k_clean = re.sub(r"[^\w\s'-]", "", str(key or "").strip().lower()).strip()
                    if k_clean:
                        phrases.append(k_clean)
                    if isinstance(entry, dict):
                        p_val = re.sub(r"[^\w\s'-]", "", str(entry.get("phrase") or "").strip().lower()).strip()
                        if p_val:
                            phrases.append(p_val)
                        for al in (entry.get("aliases") or []):
                            a_clean = re.sub(r"[^\w\s'-]", "", str(al or "").strip().lower()).strip()
                            if a_clean:
                                phrases.append(a_clean)
        try:
            from core.game_modules import get_module_for_game
            mod = get_module_for_game(game_id, profile=prof) or {}
            mod_seqs = mod.get("sequences") if isinstance(mod, dict) else None
            if isinstance(mod_seqs, dict):
                for key, entry in mod_seqs.items():
                    k_clean = re.sub(r"[^\w\s'-]", "", str(key or "").strip().lower()).strip()
                    if k_clean:
                        phrases.append(k_clean)
                    if isinstance(entry, dict):
                        for al in (entry.get("aliases") or []):
                            a_clean = re.sub(r"[^\w\s'-]", "", str(al or "").strip().lower()).strip()
                            if a_clean:
                                phrases.append(a_clean)
        except Exception:
            pass

        exact_phrases = set(phrases)
        multiword_tokens = set()
        for ph in exact_phrases:
            toks = ph.split()
            if len(toks) > 1:
                for tok in toks:
                    multiword_tokens.add(tok)
        return exact_phrases, multiword_tokens

    def _validate_stt_lexicon_entry(
        self,
        game_id: str,
        heard: str,
        corrected: str,
        profile: Optional[dict] = None,
    ) -> Tuple[bool, str, str, str]:
        """Validates and normalizes a proposed STT lexicon entry to prevent stop-word or substring collisions."""
        h = re.sub(r"\s+", " ", re.sub(r"[^\w\s'-]", "", str(heard or "").strip().lower())).strip()
        c = re.sub(r"\s+", " ", str(corrected or "").strip()).strip()
        if not h or not c:
            return False, "Both 'heard' and 'corrected' phrases are required.", "", ""
        if len(h) < 2:
            return False, "Heard phrase is too short.", "", ""
        if h == c.lower():
            return False, "Heard and corrected phrases are identical.", "", ""
        h_words = h.split()
        if len(h_words) > 6:
            return False, "Heard phrase must be 6 words or fewer.", "", ""

        c_words = re.sub(r"[^\w\s'-]", "", c.lower()).split()
        if len(h_words) == 1:
            if h in self._STT_STOP_WORDS:
                return False, f"Cannot map common stop-word '{h}' as a standalone STT rewrite.", "", ""
            if len(c_words) > 1 and h in c_words:
                return False, f"Single word '{h}' is already part of target phrase '{c}'.", "", ""
            _, multiword_tokens = self._collect_profile_command_vocabulary(game_id, profile=profile)
            if h in multiword_tokens:
                return False, f"Single word '{h}' collides with existing multi-word command vocabulary.", "", ""

        return True, "", h, c

    def _resolve_canonical_and_aliases(self, game_id: str, resolved_target: str) -> Tuple[str, List[str]]:
        """Resolves an invoked phrase/alias back to its canonical command phrase and all known aliases."""
        target_norm = re.sub(r"\s+", " ", re.sub(r"[^\w\s'-]", "", str(resolved_target or "").strip().lower())).strip()
        if not target_norm:
            return "", []
        prof = self.get_profile(game_id)
        candidates: List[str] = [target_norm]
        canonical = target_norm

        def _scan_bucket(bucket: Any) -> bool:
            nonlocal canonical
            if not isinstance(bucket, dict):
                return False
            for raw_k, entry in bucket.items():
                k_norm = re.sub(r"\s+", " ", re.sub(r"[^\w\s'-]", "", str(raw_k or "").strip().lower())).strip()
                if not isinstance(entry, dict):
                    if k_norm == target_norm:
                        canonical = k_norm
                        return True
                    continue
                phrase_raw = str(entry.get("phrase") or k_norm).strip()
                phrase_norm = re.sub(r"\s+", " ", re.sub(r"[^\w\s'-]", "", phrase_raw.lower())).strip() or k_norm
                alias_norms = [
                    re.sub(r"\s+", " ", re.sub(r"[^\w\s'-]", "", str(a or "").strip().lower())).strip()
                    for a in (entry.get("aliases") or [])
                    if str(a or "").strip()
                ]
                all_forms = [x for x in ([k_norm, phrase_norm] + alias_norms) if x]
                if target_norm in all_forms:
                    canonical = phrase_norm or k_norm
                    for form in all_forms:
                        if form not in candidates:
                            candidates.append(form)
                    return True
            return False

        if isinstance(prof, dict):
            for bname in ("sequences", "actions", "keybinds", "third_party_keybinds"):
                if _scan_bucket(prof.get(bname)):
                    return canonical, candidates
        try:
            from core.game_modules import get_module_for_game
            mod = get_module_for_game(game_id, profile=prof) or {}
            if isinstance(mod, dict):
                _scan_bucket(mod.get("sequences"))
        except Exception:
            pass
        return canonical, candidates

    def get_stt_lexicon(self, game_id: str) -> List[Dict[str, str]]:
        """Returns unified STT Lexicon entries [{heard, corrected, source}] merging module defaults + user/auto entries."""
        prof = self.get_profile(game_id)
        mod_map = self._get_module_stt_corrections(game_id, profile=prof)
        suppressed = {
            str(s).strip().lower()
            for s in ((prof or {}).get("stt_corrections_suppressed") or [])
            if str(s).strip()
        }
        merged: Dict[str, Dict[str, str]] = {}
        for h, c in mod_map.items():
            if h not in suppressed:
                merged[h] = {"heard": h, "corrected": c, "source": "module"}
        user_map = (prof or {}).get("stt_corrections")
        if isinstance(user_map, dict):
            for k, v in user_map.items():
                hk = str(k).strip().lower()
                if not hk:
                    continue
                if isinstance(v, dict):
                    corr = str(v.get("corrected") or "").strip()
                    src = str(v.get("source") or "manual").strip().lower()
                else:
                    corr = str(v or "").strip()
                    src = "manual"
                if corr:
                    merged[hk] = {"heard": hk, "corrected": corr, "source": src}
        # Sort user/auto entries first, then module defaults alphabetically
        order = {"auto": 0, "manual": 1, "module": 2}
        return sorted(merged.values(), key=lambda x: (order.get(x["source"], 9), x["heard"]))

    def get_merged_stt_corrections(self, game_id: str) -> Dict[str, str]:
        """Returns flat {heard: corrected} dict for 0ms runtime STT normalization."""
        return {e["heard"]: e["corrected"] for e in self.get_stt_lexicon(game_id)}

    def add_stt_lexicon_entry(
        self,
        game_id: str,
        heard: str,
        corrected: str,
        source: str = "manual",
    ) -> Dict[str, Any]:
        """Adds or updates a per-game STT Lexicon correction."""
        prof = self.get_profile(game_id)
        if not isinstance(prof, dict):
            return {"success": False, "error": f"Game profile '{game_id}' not found."}
        ok, err_msg, h, c = self._validate_stt_lexicon_entry(game_id, heard, corrected, profile=prof)
        if not ok:
            return {"success": False, "error": err_msg}
        src = str(source or "manual").strip().lower()
        if src not in ("manual", "auto"):
            src = "manual"
        with self._lock:
            umap = prof.setdefault("stt_corrections", {})
            if not isinstance(umap, dict):
                umap = {}
                prof["stt_corrections"] = umap
            had_prev = h in umap
            prev_val = copy.deepcopy(umap.get(h)) if had_prev else None
            prev_supp = copy.deepcopy(prof.get("stt_corrections_suppressed"))

            umap[h] = {"corrected": c, "source": src}
            supp = prof.get("stt_corrections_suppressed")
            if isinstance(supp, list) and h in [str(x).lower() for x in supp]:
                prof["stt_corrections_suppressed"] = [x for x in supp if str(x).lower() != h]
            if not self._save_profiles(self.data, target_game_id=game_id):
                if had_prev:
                    umap[h] = prev_val
                else:
                    umap.pop(h, None)
                if prev_supp is not None:
                    prof["stt_corrections_suppressed"] = prev_supp
                return {"success": False, "error": f"Failed to persist STT lexicon entry for '{game_id}'."}
        return {"success": True, "heard": h, "corrected": c, "entries": self.get_stt_lexicon(game_id)}

    def delete_stt_lexicon_entry(self, game_id: str, heard: str) -> Dict[str, Any]:
        """Removes a user/auto STT Lexicon entry (or suppresses a module default for this profile)."""
        prof = self.get_profile(game_id)
        if not isinstance(prof, dict):
            return {"success": False, "error": f"Game profile '{game_id}' not found."}
        h = str(heard or "").strip().lower()
        if not h:
            return {"success": False, "error": "Missing 'heard' phrase."}
        mod_map = self._get_module_stt_corrections(game_id, profile=prof)
        with self._lock:
            umap = prof.get("stt_corrections")
            had_prev = isinstance(umap, dict) and h in umap
            prev_val = copy.deepcopy(umap.get(h)) if had_prev else None
            had_supp = "stt_corrections_suppressed" in prof
            prev_supp = copy.deepcopy(prof.get("stt_corrections_suppressed"))

            if had_prev:
                del umap[h]
            if h in mod_map:
                supp = prof.setdefault("stt_corrections_suppressed", [])
                if isinstance(supp, list) and h not in [str(x).lower() for x in supp]:
                    supp.append(h)
            if not self._save_profiles(self.data, target_game_id=game_id):
                if had_prev and isinstance(umap, dict):
                    umap[h] = prev_val
                if had_supp:
                    prof["stt_corrections_suppressed"] = prev_supp
                else:
                    prof.pop("stt_corrections_suppressed", None)
                return {"success": False, "error": f"Failed to persist STT lexicon deletion for '{game_id}'."}
        return {"success": True, "entries": self.get_stt_lexicon(game_id)}

    def set_last_voice_utterance(self, raw_transcript: str) -> None:
        """Records the raw STT transcript of the current voice turn for self-healing lexicon learning."""
        txt = str(raw_transcript or "").strip()
        if txt:
            seq = getattr(self, "_voice_utterance_seq", 0) + 1
            self._voice_utterance_seq = seq
            self._last_voice_utterance = (txt, time.time(), seq)

    def maybe_auto_learn_from_last_utterance(self, game_id: str, resolved_target: str) -> Optional[Dict[str, str]]:
        """
        Self-healing STT hook: if the last short voice utterance (<= 5 words, within 45s)
        was misheard by local STT and Gemini resolved it to a phonetically similar command
        or canonical alias (SequenceMatcher >= 0.50), automatically saves it to the game's
        STT Lexicon so future occurrences fire instantly via the $0.00 fast-path.
        """
        last = getattr(self, "_last_voice_utterance", None)
        if not last or not game_id or not resolved_target:
            return None
        if len(last) >= 3:
            raw_heard, ts, turn_seq = last[0], last[1], int(last[2])
        else:
            raw_heard, ts = last[0], last[1]
            turn_seq = 0
        if (time.time() - float(ts or 0.0)) > 45.0:
            return None
        heard_clean = re.sub(r"\s+", " ", re.sub(r"[^\w\s'-]", "", str(raw_heard or "").strip().lower())).strip()
        if not heard_clean:
            return None
        words = heard_clean.split()
        if len(words) < 1 or len(words) > 5 or len(heard_clean) < 4:
            return None

        learned_keys = getattr(self, "_auto_learned_keys", None)
        if isinstance(learned_keys, set) and (turn_seq, heard_clean) in learned_keys:
            return None

        canonical_target, candidates = self._resolve_canonical_and_aliases(game_id, resolved_target)
        if not canonical_target or heard_clean in candidates:
            return None

        # Skip if already present in merged lexicon
        existing = self.get_merged_stt_corrections(game_id)
        if heard_clean in existing:
            return None

        from difflib import SequenceMatcher
        best_sim = max(
            (SequenceMatcher(None, heard_clean, cand).ratio() for cand in candidates if cand),
            default=0.0,
        )
        if best_sim < 0.50:
            return None

        res = self.add_stt_lexicon_entry(game_id, heard_clean, canonical_target, source="auto")
        if res.get("success"):
            if not isinstance(learned_keys, set):
                learned_keys = set()
                self._auto_learned_keys = learned_keys
            if len(learned_keys) > 64:
                learned_keys.clear()
            learned_keys.add((turn_seq, heard_clean))
            print(
                f"[INFO] [STT LEXICON AUTO-LEARN] '{heard_clean}' -> '{canonical_target}' (game={game_id}, sim={best_sim:.2f})"
            )
            return {"heard": heard_clean, "corrected": canonical_target, "source": "auto"}
        return None

    def build_copilot_personality_directive(self, profile: Dict[str, Any], include_vibe: bool = True) -> str:
        """Builds an engaging, non-rote personality & adaptive-pacing directive for Game Mode."""
        vibe = str((profile or {}).get("copilot_vibe") or "witty").strip().lower()
        custom = str((profile or {}).get("copilot_personality") or "").strip()
        conf_level = str((profile or {}).get("confirmation_level") or "verbose").strip().lower()
        if conf_level not in ("silent", "succinct", "verbose"):
            conf_level = "verbose"

        conf_block = ""
        if conf_level == "silent":
            conf_block = (
                "\nACTION CONFIRMATION LEVEL — SILENT (HIGHEST PRIORITY — OBEY STRICTLY):\n"
                "- When the player gives an action/command (flight control, routing, docking, UI task, media, macro, etc.) "
                "and it succeeds cleanly with no error or ambiguity, respond with ONLY the exact token `[SILENT_OK]` (do NOT speak a confirmation!).\n"
                "- ONLY speak aloud if: (1) you need to ask the player a clarifying question (e.g. 'How much do you need?' or 'Option A or Option B?'), "
                "(2) the action failed or hit a snag/missing module, or (3) the player explicitly asked you an informational question.\n"
            )
        elif conf_level == "succinct":
            conf_block = (
                "\nACTION CONFIRMATION LEVEL — SUCCINCT (HIGHEST PRIORITY — OBEY STRICTLY):\n"
                "- Keep ALL action confirmations ultra-brief: strictly ONE short phrase or ONE word (e.g. 'FSD engaged.', 'Course plotted.', 'Docking requested.', 'Done.').\n"
                "- Only expand to 1-2 short sentences when answering a direct question or explaining an error/choice.\n"
            )

        if include_vibe:
            vibe_descriptions = {
                "witty": (
                    "VOICE & VIBE — WITTY & ENGAGING:\n"
                    "- Sound like a quick-witted, warm, genuinely fun companion riding shotgun — NOT a polite butler or corporate AI.\n"
                    "- Use natural spoken contractions (\"we're\", \"that's\", \"let's\", \"got it\"), playful banter, dry humor, and lively reactions to the moment.\n"
                    "- Example rhythm (improvise fresh lines, never copy verbatim): \"Engines dead — parked and waiting on you.\", "
                    "\"Spooling up the drive, hang onto your coffee.\", \"Map's up — where are we headed?\", "
                    "\"Careful, the local faction runs this turf and they aren't exactly rolling out the welcome mat.\""
                ),
                "tactical": (
                    "VOICE & VIBE — TACTICAL / FLIGHT-DECK PRO:\n"
                    "- Sharp, seasoned, confident co-pilot with crisp situational awareness, calm focus, and authentic crew-chief cadence.\n"
                    "- Example rhythm: \"All stop. Holding position.\", \"Drive's hot — punch it on your mark.\", \"Contacts up, requesting clearance.\""
                ),
                "cinematic": (
                    "VOICE & VIBE — CINEMATIC / DRAMATIC:\n"
                    "- Evocative, immersive, and rich with atmosphere — lean into the scale, tension, and wonder of the world around you.\n"
                    "- Example rhythm: \"Engines cut — dead quiet out here.\", \"Charging the drive... let's tear open the dark.\""
                ),
                "terse": (
                    "VOICE & VIBE — TERSE / MINIMAL:\n"
                    "- Ultra-brief, razor-sharp 2-to-5-word callouts on routine actions; expand naturally only when the player asks an open question.\n"
                    "- Example rhythm: \"Full stop.\", \"Gear down.\", \"Map open.\", \"Heat sink out.\""
                ),
            }
            vibe_block = vibe_descriptions.get(vibe, vibe_descriptions["witty"])
            custom_block = (
                f"\nCUSTOM USER PERSONALITY INSTRUCTIONS (HIGHEST PRIORITY — ALWAYS HONOR THIS VOICE):\n{custom}\n"
                if custom
                else ""
            )
            if conf_block:
                custom_block = f"{custom_block}{conf_block}"
        else:
            vibe_block = ""
            custom_block = conf_block.lstrip("\n") if conf_block else ""

        resp_len = str(profile.get("response_length") or "balanced").strip().lower()
        if resp_len == "concise":
            pacing_block = (
                "ADAPTIVE PACING & RESPONSE LENGTH (CONCISE):\n"
                "- Keep ALL spoken replies ultra-crisp: 1–2 short sentences max.\n"
                "- Give only the single best answer or headline recommendation; never read long lists aloud unless the player explicitly asks for details."
            )
        elif resp_len == "detailed":
            pacing_block = (
                "ADAPTIVE PACING & RESPONSE LENGTH (DETAILED):\n"
                "- Quick cockpit/combat/action commands: keep acknowledgments punchy and varied (1 natural spoken line).\n"
                "- Questions, trade/intel lookups, lore, or strategy: provide a thorough, rich, multi-sentence breakdown with full numbers and options."
            )
        else:
            pacing_block = (
                "ADAPTIVE PACING & RESPONSE LENGTH (BALANCED):\n"
                "- Quick cockpit/combat/action commands: keep acknowledgments punchy and varied (1 natural spoken line).\n"
                "- Open questions, intel, trade, or strategy: keep spoken replies to 3–6 crisp, conversational sentences — highlight the top 1–2 recommendations and offer 'Want the full breakdown?' instead of reciting long lists aloud."
            )

        return (
            "=== CO-PILOT VOICE, ANTI-ROTE VARIETY & CONVERSATIONAL FLOW ===\n"
            f"{vibe_block}{custom_block}\n"
            "ANTI-ROTE VARIETY RULE & BANNED ASSISTANT CLICHÉS (NEVER SAY THESE):\n"
            "- NEVER say \"I have initiated ... for you\", \"Initiating ... now.\", \"Accessing ...\", \"Opening ... now.\", "
            "\"I'm afraid I can't...\", or echo raw keybind names.\n"
            "- NEVER end every sentence with the player's callsign — drop it in only occasionally when it feels natural.\n"
            "- NEVER reuse the exact same confirmation template twice in a row; vary your phrasing, energy, and rhythm every turn.\n"
            f"{pacing_block}"
            + (
                "\n- EMOTIVE VOCAL DELIVERY (ENABLED): Dynamically modulate your spoken voice, pace, pitch, and volume to match the live in-game moment — "
                "speak briskly with sharp urgency during combat or emergencies, drop into a hushed tense whisper during stealth or nearby threats/hordes, "
                "sound genuinely awestruck at rare discoveries or vistas, and keep a relaxed easygoing rhythm during quiet travel."
                if profile.get("chitchat_emotive_voice")
                else ""
            )
        )

    def rename_game(self, game_id: str, new_display_name: str) -> Dict[str, Any]:
        """Updates only the human-readable display_name of a game profile without changing its internal ID or bindings."""
        profile = self.get_profile(game_id)
        if not profile:
            return {"success": False, "error": f"Game profile '{game_id}' not found."}
        clean_name = str(new_display_name or "").strip()
        if not clean_name:
            return {"success": False, "error": "Game name cannot be empty."}
        profile["display_name"] = clean_name
        self._save_profiles(self.data, target_game_id=game_id)
        return {"success": True, "game_id": game_id, "display_name": clean_name}

    def _get_live_tracked_pois(self, game_id: str) -> Dict[str, Dict[str, Any]]:
        """Returns live tracked_pois from the active telemetry adapter if it belongs to game_id."""
        active_id = self.data.get("active_profile", "")
        if not game_id or game_id != active_id:
            return {}
        adapter = getattr(self, "active_telemetry_adapter", None)
        if adapter is None or not hasattr(adapter, "get_state"):
            return {}
        try:
            state = adapter.get_state() or {}
            t_pois = state.get("tracked_pois")
            if isinstance(t_pois, dict):
                return {str(k): dict(v) for k, v in t_pois.items() if isinstance(v, dict)}
        except Exception:
            pass
        return {}

    def get_current_telemetry_location(self, game_id: str) -> Tuple[str, str]:
        """
        100% game-agnostic lookup of the player's current (landmark_or_station, system_or_region)
        from the active telemetry adapter's live state. Returns ("", "") if unavailable.
        """
        active_id = self.data.get("active_profile", "")
        if not game_id or game_id != active_id:
            return "", ""
        adapter = getattr(self, "active_telemetry_adapter", None)
        if adapter is None or not hasattr(adapter, "get_state"):
            return "", ""
        try:
            state = adapter.get_state() or {}
        except Exception:
            return "", ""
        if not isinstance(state, dict):
            return "", ""

        def _pick(keys: Tuple[str, ...]) -> str:
            for k in keys:
                val = state.get(k)
                if isinstance(val, str):
                    s = val.strip()
                    if s and s.lower() not in ("unknown", "none", "n/a", "null"):
                        return s
            return ""

        system_loc = _pick(("star_system", "system", "region", "sector", "zone", "map_name", "location"))
        landmark = _pick(("station", "station_name", "port", "settlement", "outpost", "docked_at", "poi", "sub_location", "body"))
        if not landmark and system_loc:
            landmark = system_loc
        return landmark, system_loc

    @staticmethod
    def _poi_tokens(pid: str, info: Dict[str, Any]) -> List[str]:
        tokens = [
            str(info.get("name") or "").strip().lower(),
            str(info.get("callsign") or "").strip().lower(),
            str(pid or "").strip().lower().replace("_", " "),
        ] + [str(a).strip().lower() for a in (info.get("aliases") or []) if str(a).strip()]
        return [t for t in tokens if t]

    def get_merged_pois(self, game_id: str) -> List[Dict[str, Any]]:
        """Returns unified POIs for a game profile, merging saved known_pois with live telemetry tracked_pois."""
        profile = self.get_profile(game_id)
        if not profile:
            return []
        saved_map = profile.get("known_pois") if isinstance(profile.get("known_pois"), dict) else {}
        live_map = self._get_live_tracked_pois(game_id)

        merged: Dict[str, Dict[str, Any]] = {}
        # 1. Seed from live telemetry tracked_pois
        for pid, linfo in live_map.items():
            sys_loc = str(linfo.get("system") or linfo.get("location") or "").strip()
            if not sys_loc:
                continue
            merged[pid] = {
                "id": pid,
                "name": str(linfo.get("name") or pid).strip(),
                "callsign": str(linfo.get("callsign") or "").strip(),
                "system": sys_loc,
                "aliases": [str(a).strip() for a in (linfo.get("aliases") or []) if str(a).strip()],
                "notes": str(linfo.get("notes") or "").strip(),
                "source": "telemetry",
                "is_live": True,
                "updated_at": float(linfo.get("updated_at") or 0.0),
            }

        # 2. Merge saved known_pois (manual/voice overrides beat stale telemetry)
        for sid, sinfo in saved_map.items():
            if not isinstance(sinfo, dict):
                continue
            s_loc = str(sinfo.get("system") or sinfo.get("location") or "").strip()
            if not s_loc:
                continue
            s_ts = float(sinfo.get("updated_at") or 0.0)
            s_aliases = [str(a).strip() for a in (sinfo.get("aliases") or []) if str(a).strip()]
            s_name = str(sinfo.get("name") or sid).strip()
            s_callsign = str(sinfo.get("callsign") or "").strip()
            s_notes = str(sinfo.get("notes") or "").strip()

            # Check if this saved entry corresponds to a live entry
            match_key = sid if sid in merged else None
            if match_key is None:
                s_tokens = self._poi_tokens(sid, sinfo)
                for lkey, lentry in merged.items():
                    l_tokens = self._poi_tokens(lkey, lentry)
                    if any(st == lt or (len(st) >= 4 and len(lt) >= 4 and (st in lt or lt in st)) for st in s_tokens for lt in l_tokens):
                        match_key = lkey
                        break

            if match_key is not None:
                existing = merged[match_key]
                combined_aliases = list(dict.fromkeys(existing.get("aliases", []) + s_aliases))
                if s_ts >= float(existing.get("updated_at") or 0.0):
                    existing["system"] = s_loc
                    existing["source"] = str(sinfo.get("source") or "manual")
                    existing["updated_at"] = s_ts
                if s_name and s_name.lower() != sid.lower():
                    existing["name"] = s_name
                elif not existing.get("name") or existing.get("name", "").lower() == match_key.lower():
                    existing["name"] = s_name
                if s_callsign:
                    existing["callsign"] = s_callsign
                if s_notes:
                    existing["notes"] = s_notes
                existing["aliases"] = combined_aliases
                existing["saved_id"] = sid
            else:
                merged[sid] = {
                    "id": sid,
                    "saved_id": sid,
                    "name": s_name,
                    "callsign": s_callsign,
                    "system": s_loc,
                    "aliases": s_aliases,
                    "notes": s_notes,
                    "source": str(sinfo.get("source") or "manual"),
                    "is_live": False,
                    "updated_at": s_ts,
                }

        return sorted(merged.values(), key=lambda x: (not x.get("is_live", False), x.get("name", "").lower()))

    def save_poi(
        self,
        game_id: str,
        name: str,
        location: str,
        aliases: Optional[List[str]] = None,
        poi_id: str = "",
        source: str = "manual",
        callsign: str = "",
        notes: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Creates or updates a remembered POI in known_pois (matching existing POIs in-place by name/alias)."""
        profile = self.get_profile(game_id)
        if not profile:
            return {"success": False, "error": f"Game profile '{game_id}' not found."}
        clean_name = str(name or "").strip()
        clean_loc = str(location or "").strip()
        if not clean_name or not clean_loc:
            return {"success": False, "error": "Both 'name' and 'location' are required."}

        clean_aliases = [str(a).strip() for a in (aliases or []) if str(a).strip()]
        clean_callsign = str(callsign or "").strip()
        notes_provided = notes is not None
        clean_notes = str(notes or "").strip()
        known = profile.setdefault("known_pois", {})
        target_key = str(poi_id or "").strip()

        # If no explicit poi_id (e.g. voice update "update the carrier location to X"),
        # match against existing saved or live POIs so we update in-place instead of duplicating.
        if not target_key:
            q = clean_name.lower()
            for existing_id, einfo in known.items():
                if isinstance(einfo, dict):
                    toks = self._poi_tokens(existing_id, einfo)
                    if any(q == t or (len(q) >= 4 and (q in t or t in q)) for t in toks):
                        target_key = existing_id
                        # Preserve full canonical name if caller used a short alias like "carrier"
                        if einfo.get("name") and len(str(einfo["name"])) > len(clean_name):
                            if q not in [a.lower() for a in clean_aliases]:
                                clean_aliases.append(clean_name)
                            clean_name = str(einfo["name"])
                        if not clean_callsign and einfo.get("callsign"):
                            clean_callsign = str(einfo["callsign"])
                        if not notes_provided and einfo.get("notes"):
                            clean_notes = str(einfo["notes"]).strip()
                        clean_aliases = list(dict.fromkeys((einfo.get("aliases") or []) + clean_aliases))
                        break
            if not target_key:
                live_map = self._get_live_tracked_pois(game_id)
                for live_id, linfo in live_map.items():
                    toks = self._poi_tokens(live_id, linfo)
                    if any(q == t or (len(q) >= 4 and (q in t or t in q)) for t in toks):
                        target_key = live_id
                        if linfo.get("name") and len(str(linfo["name"])) > len(clean_name):
                            if q not in [a.lower() for a in clean_aliases]:
                                clean_aliases.append(clean_name)
                            clean_name = str(linfo["name"])
                        if not clean_callsign and linfo.get("callsign"):
                            clean_callsign = str(linfo["callsign"])
                        if not notes_provided and linfo.get("notes"):
                            clean_notes = str(linfo["notes"]).strip()
                        clean_aliases = list(dict.fromkeys((linfo.get("aliases") or []) + clean_aliases))
                        break
        elif target_key in known and isinstance(known[target_key], dict):
            if not notes_provided and known[target_key].get("notes"):
                clean_notes = str(known[target_key]["notes"]).strip()

        if not target_key:
            target_key = "".join(c if c.isalnum() or c == "_" else "_" for c in clean_name.lower()).strip("_") or "poi"

        entry = {
            "name": clean_name,
            "callsign": clean_callsign,
            "system": clean_loc,
            "aliases": list(dict.fromkeys(clean_aliases)),
            "notes": clean_notes,
            "source": str(source or "manual"),
            "updated_at": time.time(),
        }
        known[target_key] = entry
        self._save_profiles(self.data, target_game_id=game_id)
        return {
            "success": True,
            "poi_id": target_key,
            "poi": {"id": target_key, **entry},
            "pois": self.get_merged_pois(game_id),
        }

    def delete_poi(self, game_id: str, poi_id: str) -> Dict[str, Any]:
        """Removes a saved POI from known_pois."""
        profile = self.get_profile(game_id)
        if not profile:
            return {"success": False, "error": f"Game profile '{game_id}' not found."}
        known = profile.get("known_pois")
        if isinstance(known, dict) and poi_id in known:
            del known[poi_id]
            self._save_profiles(self.data, target_game_id=game_id)
        return {"success": True, "pois": self.get_merged_pois(game_id)}

    # --- Game Bookmarks (In-Game Map Slot Mapping — Pure Keyboard) ---

    def _get_merged_bookmarks_config(self, game_id: str) -> Dict[str, Any]:
        """Merges `map_controls.bookmarks` from module metadata and game profile."""
        from core.game_modules import get_module_for_game
        profile = self.get_profile(game_id) or {}
        mod = None
        try:
            mod = get_module_for_game(game_id, profile=profile) if game_id else None
        except Exception:
            mod = None
        merged: Dict[str, Any] = {}
        mod_bm = ((mod or {}).get("map_controls") or {}).get("bookmarks")
        if isinstance(mod_bm, dict):
            merged.update(mod_bm)
        prof_bm = (profile.get("map_controls") or {}).get("bookmarks")
        if isinstance(prof_bm, dict):
            merged.update(prof_bm)
        return merged

    def get_game_bookmark_categories(self, game_id: str) -> List[Dict[str, Any]]:
        """Returns ordered bookmark categories `[{id, label, index}]` for a game."""
        bm_cfg = self._get_merged_bookmarks_config(game_id)
        raw_cats = [str(c).strip() for c in (bm_cfg.get("categories") or []) if str(c).strip()]
        if not raw_cats:
            raw_cats = [str(bm_cfg.get("default_category") or "favorites").strip() or "favorites"]
        labels_map = bm_cfg.get("category_labels") if isinstance(bm_cfg.get("category_labels"), dict) else {}
        out: List[Dict[str, Any]] = []
        for idx, cid in enumerate(raw_cats):
            lbl = str(labels_map.get(cid) or cid.replace("_", " ").title()).strip()
            out.append({"id": cid, "label": lbl, "index": idx})
        return out

    def normalize_game_bookmark_category(self, game_id: str, raw_category: str) -> str:
        """Normalizes singular/plural and US/UK bookmark category names to the canonical category ID."""
        bm_cfg = self._get_merged_bookmarks_config(game_id)
        default_cat = str(bm_cfg.get("default_category") or "favorites").strip() or "favorites"
        cats = self.get_game_bookmark_categories(game_id)
        allowed_ids = [c["id"] for c in cats]
        raw = str(raw_category or "").strip().lower().replace(" ", "_").replace("-", "_")
        if not raw:
            return default_cat
        if raw in ("favourite", "favourites", "fav", "favs", "favorite", "favorites"):
            return default_cat
        for c in cats:
            cid = c["id"].lower()
            clbl = c["label"].lower().replace(" ", "_").replace("-", "_")
            if cid == raw or clbl == raw:
                return c["id"]
        for c in cats:
            cid = c["id"].lower()
            if cid.rstrip("s") == raw.rstrip("s") or (len(raw) >= 4 and raw in cid):
                return c["id"]
        return raw if not allowed_ids else default_cat

    def get_game_bookmarks(self, game_id: str) -> List[Dict[str, Any]]:
        """Returns sanitized `game_bookmarks` sorted by `(category_index, slot, preferred_name)`."""
        profile = self.get_profile(game_id)
        if not profile:
            return []
        raw_list = profile.get("game_bookmarks")
        if not isinstance(raw_list, list):
            return []
        cats = self.get_game_bookmark_categories(game_id)
        cat_lookup = {c["id"]: c for c in cats}
        bm_cfg = self._get_merged_bookmarks_config(game_id)
        default_cat = str(bm_cfg.get("default_category") or (cats[0]["id"] if cats else "favorites")).strip()

        cleaned: List[Dict[str, Any]] = []
        for item in raw_list:
            if not isinstance(item, dict):
                continue
            pname = str(item.get("preferred_name") or "").strip()
            if not pname:
                continue
            cat_id = self.normalize_game_bookmark_category(game_id, str(item.get("category") or default_cat))
            try:
                slot = max(1, int(item.get("slot") or 1))
            except (TypeError, ValueError):
                slot = 1
            meta = cat_lookup.get(cat_id) or {"label": cat_id.replace("_", " ").title(), "index": 99}
            cleaned.append({
                "id": str(item.get("id") or f"gb_{abs(hash((pname.lower(), cat_id, slot))) % 100000000:08x}"),
                "preferred_name": pname,
                "in_game_name": str(item.get("in_game_name") or "").strip(),
                "category": cat_id,
                "category_label": meta["label"],
                "category_index": int(meta["index"]),
                "slot": slot,
                "notes": str(item.get("notes") or "").strip(),
            })
        cleaned.sort(key=lambda r: (r["category_index"], r["slot"], r["preferred_name"].lower()))
        return cleaned

    def save_game_bookmark(
        self,
        game_id: str,
        preferred_name: str,
        category: str,
        slot: int,
        in_game_name: str = "",
        notes: str = "",
        bookmark_id: str = "",
    ) -> Dict[str, Any]:
        """Creates or updates a game bookmark slot entry (`preferred_name`, `category`, `slot`)."""
        import uuid
        profile = self.get_profile(game_id)
        if not profile:
            return {"success": False, "error": f"Game profile '{game_id}' not found."}
        pname = str(preferred_name or "").strip()
        if not pname:
            return {"success": False, "error": "Preferred name is required."}
        try:
            slot_num = int(slot)
        except (TypeError, ValueError):
            return {"success": False, "error": f"Invalid bookmark slot: {slot!r}."}
        if slot_num < 1:
            return {"success": False, "error": "Slot number must be 1 or greater."}

        cat_id = self.normalize_game_bookmark_category(game_id, category)
        items = profile.setdefault("game_bookmarks", [])
        if not isinstance(items, list):
            items = []
            profile["game_bookmarks"] = items

        bid = str(bookmark_id or "").strip()
        target_idx: Optional[int] = None
        if bid:
            for i, it in enumerate(items):
                if isinstance(it, dict) and str(it.get("id") or "") == bid:
                    target_idx = i
                    break
        if target_idx is None:
            for i, it in enumerate(items):
                if isinstance(it, dict) and str(it.get("preferred_name") or "").strip().lower() == pname.lower():
                    target_idx = i
                    bid = str(it.get("id") or bid)
                    break

        entry = {
            "id": bid or f"gb_{uuid.uuid4().hex[:8]}",
            "preferred_name": pname,
            "in_game_name": str(in_game_name or "").strip(),
            "category": cat_id,
            "slot": slot_num,
            "notes": str(notes or "").strip(),
        }
        if target_idx is not None:
            items[target_idx] = entry
        else:
            items.append(entry)

        self._save_profiles(self.data, target_game_id=game_id)
        all_bms = self.get_game_bookmarks(game_id)
        enriched = next((b for b in all_bms if b["id"] == entry["id"]), entry)
        return {
            "success": True,
            "bookmark": enriched,
            "bookmarks": all_bms,
            "categories": self.get_game_bookmark_categories(game_id),
        }

    def delete_game_bookmark(self, game_id: str, bookmark_id: str) -> Dict[str, Any]:
        """Deletes a saved game bookmark by ID."""
        profile = self.get_profile(game_id)
        if not profile:
            return {"success": False, "error": f"Game profile '{game_id}' not found."}
        bid = str(bookmark_id or "").strip()
        items = profile.get("game_bookmarks")
        if isinstance(items, list) and bid:
            new_items = [it for it in items if not (isinstance(it, dict) and str(it.get("id") or "") == bid)]
            if len(new_items) != len(items):
                profile["game_bookmarks"] = new_items
                self._save_profiles(self.data, target_game_id=game_id)
        return {
            "success": True,
            "bookmarks": self.get_game_bookmarks(game_id),
            "categories": self.get_game_bookmark_categories(game_id),
        }

    def resolve_game_bookmark_query(self, game_id: str, query: str) -> Optional[Dict[str, Any]]:
        """
        Matches a natural-language voice query (e.g. 'my home system', 'Boewnst KS-S C20-959')
        against saved `game_bookmarks` by `preferred_name` or `in_game_name`.
        """
        bookmarks = self.get_game_bookmarks(game_id)
        if not bookmarks:
            return None

        def _norm(val: str) -> str:
            s = str(val or "").lower().strip()
            s = re.sub(r"[^a-z0-9\s\-]+", " ", s)
            s = re.sub(r"\s+", " ", s).strip()
            return s

        q_clean = _norm(query)
        q_clean = re.sub(r"^(?:to\s+)?(?:game\s+bookmark|bookmark)\s+", "", q_clean).strip()
        q_clean = re.sub(r"^(?:my|the|our)\s+", "", q_clean).strip()
        if not q_clean:
            return None

        # 1. Exact match on preferred_name
        for bm in bookmarks:
            if _norm(bm.get("preferred_name", "")) == q_clean:
                return bm

        # 2. Exact match on in_game_name
        for bm in bookmarks:
            ign = _norm(bm.get("in_game_name", ""))
            if ign and ign == q_clean:
                return bm

        # 3. Substring match on preferred_name (len >= 3), preferring longest match
        pref_matches: List[Tuple[int, Dict[str, Any]]] = []
        for bm in bookmarks:
            pn = _norm(bm.get("preferred_name", ""))
            if len(pn) >= 3 and (pn in q_clean or (len(q_clean) >= 3 and q_clean in pn)):
                pref_matches.append((len(pn), bm))
        if pref_matches:
            pref_matches.sort(key=lambda pair: -pair[0])
            return pref_matches[0][1]

        # 4. Substring match on in_game_name (len >= 4)
        ign_matches: List[Tuple[int, Dict[str, Any]]] = []
        for bm in bookmarks:
            ign = _norm(bm.get("in_game_name", ""))
            if len(ign) >= 4 and ign in q_clean:
                ign_matches.append((len(ign), bm))
        if ign_matches:
            ign_matches.sort(key=lambda pair: -pair[0])
            return ign_matches[0][1]

        return None

    def scan_game_pois(self, game_id: str) -> Dict[str, Any]:
        """
        100% game-agnostic POI scanner:
        1) Scans recent telemetry/journal history via the active adapter's `scan_poi_history()`
           to recover mobile-asset names, callsigns, and latest locations.
        2) Loads curated `default_pois` from the game's `.solenethmodule.json` without overwriting
           any existing user-customized POIs.
        """
        profile = self.get_profile(game_id)
        if not profile:
            return {"success": False, "error": f"Game profile '{game_id}' not found."}

        known = profile.setdefault("known_pois", {})
        added = 0
        updated = 0

        # 1. Scan telemetry history (if adapter supports it)
        adapter = getattr(self, "active_telemetry_adapter", None)
        if adapter is not None and game_id == self.data.get("active_profile", "") and hasattr(adapter, "scan_poi_history"):
            try:
                hist_pois = adapter.scan_poi_history(max_files=40) or {}
                for pid, info in hist_pois.items():
                    if not isinstance(info, dict):
                        continue
                    h_name = str(info.get("name") or "").strip()
                    h_callsign = str(info.get("callsign") or "").strip()
                    h_sys = str(info.get("system") or "").strip()
                    h_aliases = [str(a).strip() for a in (info.get("aliases") or []) if str(a).strip()]
                    if not (h_sys or h_name):
                        continue
                    if pid in known and isinstance(known[pid], dict):
                        ex = known[pid]
                        changed = False
                        # Upgrade raw slug name (e.g. 'fleet_carrier') to discovered real name (e.g. 'LONE WOLF')
                        if h_name and (not ex.get("name") or str(ex.get("name")).strip().lower() == pid.lower()):
                            ex["name"] = h_name
                            changed = True
                        if h_callsign and not ex.get("callsign"):
                            ex["callsign"] = h_callsign
                            changed = True
                        if h_sys and not ex.get("system"):
                            ex["system"] = h_sys
                            changed = True
                        if h_aliases:
                            merged_al = list(dict.fromkeys((ex.get("aliases") or []) + h_aliases))
                            if merged_al != (ex.get("aliases") or []):
                                ex["aliases"] = merged_al
                                changed = True
                        if changed:
                            updated += 1
                    elif h_sys:
                        known[pid] = {
                            "name": h_name or pid,
                            "callsign": h_callsign,
                            "system": h_sys,
                            "aliases": h_aliases,
                            "source": "telemetry",
                            "updated_at": time.time(),
                        }
                        added += 1
            except Exception:
                pass

        # 2. Load declarative default_pois from the game's .solenethmodule.json
        try:
            from core.game_modules import get_module_for_game
            mod = get_module_for_game(game_id, profile=profile)
            default_pois = (mod.get("default_pois") if isinstance(mod, dict) else None) or []
            for dp in default_pois:
                if not isinstance(dp, dict):
                    continue
                dp_id = str(dp.get("id") or "").strip()
                dp_name = str(dp.get("name") or "").strip()
                dp_sys = str(dp.get("system") or "").strip()
                if not dp_id or not dp_name or not dp_sys:
                    continue
                if dp_id not in known:
                    known[dp_id] = {
                        "name": dp_name,
                        "callsign": str(dp.get("callsign") or "").strip(),
                        "system": dp_sys,
                        "aliases": [str(a).strip() for a in (dp.get("aliases") or []) if str(a).strip()],
                        "source": "module",
                        "updated_at": 0.0,
                    }
                    added += 1
        except Exception:
            pass

        if added > 0 or updated > 0:
            self._save_profiles(self.data, target_game_id=game_id)

        return {
            "success": True,
            "added": added,
            "updated": updated,
            "pois": self.get_merged_pois(game_id),
        }

    def get_special_instructions(self, game_id: str) -> Dict[str, Any]:
        """Returns game-specific setup/special instructions (profile override or declarative module default)."""
        profile = self.get_profile(game_id)
        mod_default = ""
        try:
            from core.game_modules import get_module_for_game
            mod = get_module_for_game(game_id, profile=profile)
            if isinstance(mod, dict) and mod.get("special_instructions"):
                mod_default = str(mod["special_instructions"]).strip()
        except Exception:
            pass
        if isinstance(profile, dict) and "special_instructions" in profile and profile["special_instructions"] is not None:
            text = str(profile["special_instructions"])
            is_custom = text.strip() != mod_default.strip()
        else:
            text = mod_default
            is_custom = False
        return {"text": text, "module_default": mod_default, "is_custom": is_custom}

    def set_special_instructions(self, game_id: str, text: Optional[str]) -> Dict[str, Any]:
        """Saves per-game special instructions (pass None to reset back to the module default)."""
        profile = self.get_profile(game_id)
        if not profile:
            return {"success": False, "error": f"Game profile '{game_id}' not found."}
        if text is None:
            profile.pop("special_instructions", None)
        else:
            profile["special_instructions"] = str(text)
        self._save_profiles(self.data, target_game_id=game_id)
        info = self.get_special_instructions(game_id)
        return {"success": True, **info}

    # --- Automatic Local Player Profile Index (100% Game-Agnostic, Declarative via module.json) ---

    def _get_module_local_profile_cfg(self, game_id: str, profile: Optional[dict] = None) -> Optional[Dict[str, Any]]:
        try:
            from core.game_modules import get_module_for_game
            mod = get_module_for_game(game_id, profile=profile)
            if isinstance(mod, dict) and isinstance(mod.get("local_profile"), dict):
                return dict(mod["local_profile"])
        except Exception:
            pass
        return None

    def get_local_profile_baseline(self, game_id: str) -> str:
        """Returns the lean (~50-80 token) player profile baseline auto-indexed from local game files."""
        profile = self.get_profile(game_id)
        cfg = self._get_module_local_profile_cfg(game_id, profile=profile)
        if not cfg:
            return ""
        from core.local_profile_index import get_local_profile_index
        return get_local_profile_index().get_lean_baseline(game_id, cfg)

    def query_local_player_profile(self, game_id: str, category: str = "overview", query: str = "", max_results: int = 40) -> Dict[str, Any]:
        """Queries the full untruncated local profile index (fleet, materials, engineers, loadout, etc.)."""
        profile = self.get_profile(game_id)
        cfg = self._get_module_local_profile_cfg(game_id, profile=profile)
        if not cfg:
            return {"status": "unavailable", "message": "This game module does not declare a local profile index."}
        from core.local_profile_index import get_local_profile_index
        return get_local_profile_index().query_profile(game_id, cfg, category=category, query=query, max_results=max_results)

    # --- Companion Chit-Chat Settings (100% Game-Agnostic) ---

    def record_ambient_chatter_activity(
        self,
        game_id: str,
        source: str = "generic",
        now_mono: Optional[float] = None,
    ) -> None:
        """Records the last ambient/proactive chatter timestamp for shared breathing-room gating."""
        gid = str(game_id or self.data.get("active_profile") or "").strip()
        if not gid:
            return
        ts = time.monotonic() if now_mono is None else float(now_mono)
        src = str(source or "generic").strip().lower() or "generic"
        with self._lock:
            self._last_ambient_chatter_mono[gid] = (ts, src)

    def get_ambient_chatter_cooldown_remaining(
        self,
        game_id: str,
        *,
        min_gap_sec: Optional[float] = None,
        exclude_source: Optional[str] = None,
        now_mono: Optional[float] = None,
    ) -> float:
        """Returns remaining seconds before another ambient/chatter source should fire."""
        gid = str(game_id or self.data.get("active_profile") or "").strip()
        if not gid:
            return 0.0
        with self._lock:
            entry = self._last_ambient_chatter_mono.get(gid)
        if not entry:
            return 0.0
        last_ts, last_src = entry
        if exclude_source and last_src == str(exclude_source).strip().lower():
            return 0.0
        gap = AMBIENT_BREATHING_ROOM_SEC if min_gap_sec is None else max(0.0, float(min_gap_sec))
        now = time.monotonic() if now_mono is None else float(now_mono)
        elapsed = max(0.0, now - last_ts)
        return max(0.0, gap - elapsed)

    def get_chitchat_settings(self, game_id: str) -> Dict[str, Any]:
        profile = self.get_profile(game_id)
        if not profile:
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
        freq = str(profile.get("chitchat_frequency") or "off").strip().lower()
        freq = _CHITCHAT_FREQ_ALIASES.get(freq, freq)
        if freq not in ("off", "rare", "occasional", "chatty"):
            freq = "off"
        return {
            "frequency": freq,
            "allow_profanity": bool(profile.get("chitchat_allow_profanity", False)),
            "emotive_voice": bool(profile.get("chitchat_emotive_voice", False)),
            "topic_jokes": bool(profile.get("chitchat_topic_jokes", False)),
            "topic_facts": bool(profile.get("chitchat_topic_facts", True)),
            "topic_relevant": bool(profile.get("chitchat_topic_relevant", True)),
            "topic_pop_culture": bool(profile.get("chitchat_topic_pop_culture", False)),
            "topic_web_discovery": bool(profile.get("chitchat_topic_web_discovery", True)),
            "chat_local": bool(profile.get("chitchat_chat_local", False)),
            "chat_system": bool(profile.get("chitchat_chat_system", False)),
            "chat_npc": bool(profile.get("chitchat_chat_npc", False)),
            "ship_scan": bool(profile.get("chitchat_ship_scan", False)),
            "chat_squadron": bool(profile.get("chitchat_chat_squadron", True)),
            "chat_player": bool(profile.get("chitchat_chat_player", True)),
            "chat_translate": bool(profile.get("chitchat_chat_translate", True)),
        }

    def set_chitchat_settings(
        self,
        game_id: str,
        frequency: str = "off",
        allow_profanity: bool = False,
        emotive_voice: bool = False,
        topic_jokes: bool = False,
        topic_facts: bool = True,
        topic_relevant: bool = True,
        chat_local: bool = False,
        chat_system: bool = False,
        chat_npc: bool = False,
        chat_squadron: bool = True,
        chat_player: bool = True,
        chat_translate: bool = True,
        ship_scan: bool = False,
        topic_pop_culture: bool = False,
        topic_web_discovery: bool = True,
    ) -> Dict[str, Any]:
        profile = self.get_profile(game_id)
        if not profile:
            return {"success": False, "error": f"Game profile '{game_id}' not found."}
        freq = str(frequency or "off").strip().lower()
        freq = _CHITCHAT_FREQ_ALIASES.get(freq, freq)
        if freq not in ("off", "rare", "occasional", "chatty"):
            freq = "off"
        profile["chitchat_frequency"] = freq
        profile.pop("chitchat_screen_peek", None)
        profile["chitchat_allow_profanity"] = bool(allow_profanity)
        profile["chitchat_emotive_voice"] = bool(emotive_voice)
        profile["chitchat_topic_jokes"] = bool(topic_jokes)
        profile["chitchat_topic_facts"] = bool(topic_facts)
        profile["chitchat_topic_relevant"] = bool(topic_relevant)
        profile["chitchat_topic_pop_culture"] = bool(topic_pop_culture)
        profile["chitchat_topic_web_discovery"] = bool(topic_web_discovery)
        profile["chitchat_chat_local"] = bool(chat_local)
        profile["chitchat_chat_system"] = bool(chat_system)
        profile["chitchat_chat_npc"] = bool(chat_npc)
        profile["chitchat_ship_scan"] = bool(ship_scan)
        profile["chitchat_chat_squadron"] = bool(chat_squadron)
        profile["chitchat_chat_player"] = bool(chat_player)
        profile["chitchat_chat_translate"] = bool(chat_translate)
        self._save_profiles(self.data, target_game_id=game_id)
        return {
            "success": True,
            "frequency": freq,
            "allow_profanity": bool(allow_profanity),
            "emotive_voice": bool(emotive_voice),
            "topic_jokes": bool(topic_jokes),
            "topic_facts": bool(topic_facts),
            "topic_relevant": bool(topic_relevant),
            "topic_pop_culture": bool(topic_pop_culture),
            "topic_web_discovery": bool(topic_web_discovery),
            "chat_local": bool(chat_local),
            "chat_system": bool(chat_system),
            "chat_npc": bool(chat_npc),
            "ship_scan": bool(ship_scan),
            "chat_squadron": bool(chat_squadron),
            "chat_player": bool(chat_player),
            "chat_translate": bool(chat_translate),
        }

    def set_chitchat_paused(self, game_id: str, paused: bool) -> Dict[str, Any]:
        """
        Pauses ('off') or resumes (restores previous non-off frequency, defaulting to 'occasional')
        Companion Chit-Chat for `game_id` without clobbering any other chitchat preferences.
        """
        gid = str(game_id or self.data.get("active_profile") or "").strip()
        profile = self.get_profile(gid) if gid else None
        if not isinstance(profile, dict):
            return {"success": False, "error": f"Game profile '{gid}' not found."}

        cur_settings = self.get_chitchat_settings(gid)
        cur_freq = cur_settings.get("frequency", "off")

        if paused:
            if cur_freq != "off":
                profile["chitchat_previous_frequency"] = cur_freq
            target_freq = "off"
        else:
            prev_freq = str(profile.get("chitchat_previous_frequency") or "").strip().lower()
            target_freq = prev_freq if prev_freq in ("rare", "occasional", "chatty") else (
                cur_freq if cur_freq in ("rare", "occasional", "chatty") else "occasional"
            )

        res = self.set_chitchat_settings(
            gid,
            frequency=target_freq,
            allow_profanity=cur_settings["allow_profanity"],
            emotive_voice=cur_settings["emotive_voice"],
            topic_jokes=cur_settings["topic_jokes"],
            topic_facts=cur_settings["topic_facts"],
            topic_relevant=cur_settings["topic_relevant"],
            chat_local=cur_settings["chat_local"],
            chat_system=cur_settings["chat_system"],
            chat_npc=cur_settings["chat_npc"],
            chat_squadron=cur_settings["chat_squadron"],
            chat_player=cur_settings["chat_player"],
            chat_translate=cur_settings["chat_translate"],
            ship_scan=cur_settings["ship_scan"],
            topic_pop_culture=cur_settings.get("topic_pop_culture", False),
            topic_web_discovery=cur_settings.get("topic_web_discovery", True),
        )
        res["paused"] = bool(paused)
        res["game_id"] = gid
        res["previous_frequency"] = profile.get("chitchat_previous_frequency", "")
        return res

    def record_chitchat_history(self, game_id: str, entry: str, max_entries: int = 1000) -> None:
        """Persists up to 1,000 recent Chit-Chat entries so Soleneth avoids repeating itself across sessions."""
        clean = str(entry or "").strip()[:180]
        if not game_id or not clean:
            return
        with self._lock:
            profile = self.get_profile(game_id)
            if not profile:
                return
            hist = profile.setdefault("chitchat_history", [])
            if not isinstance(hist, list):
                hist = []
            hist.append(clean)
            profile["chitchat_history"] = hist[-max(10, int(max_entries)):]
            self._save_profiles(self.data, target_game_id=game_id)

    def get_chitchat_deck_usage(self, game_id: str) -> Dict[str, Dict[str, Any]]:
        """Returns persisted per-deck topic usage timestamps for cross-session cooldown rotation."""
        with self._lock:
            profile = self.get_profile(game_id) if game_id else None
            raw = profile.get("chitchat_deck_usage") if isinstance(profile, dict) else None
            if not isinstance(raw, dict):
                return {}
            return {
                str(dk): {str(tk): dict(tv) for tk, tv in dv.items() if isinstance(tv, dict)}
                for dk, dv in raw.items()
                if isinstance(dv, dict)
            }

    def record_chitchat_deck_usage(
        self,
        game_id: str,
        deck_name: str,
        topic_text: str,
        max_per_deck: int = 400,
    ) -> None:
        """Records when a curated deck topic was last used so it rotates persistently across restarts."""
        dk = str(deck_name or "").strip().lower()
        clean_topic = re.sub(r"^\[[^\]]+\]\s*", "", str(topic_text or "").strip())
        if not game_id or not dk or not clean_topic:
            return
        topic_key = clean_topic[:80].strip().lower()
        label = clean_topic[:100].strip()
        cap = max(20, int(max_per_deck or 400))
        with self._lock:
            profile = self.get_profile(game_id)
            if not profile:
                return
            all_usage = profile.setdefault("chitchat_deck_usage", {})
            if not isinstance(all_usage, dict):
                all_usage = {}
                profile["chitchat_deck_usage"] = all_usage
            deck_map = all_usage.setdefault(dk, {})
            if not isinstance(deck_map, dict):
                deck_map = {}
                all_usage[dk] = deck_map
            deck_map[topic_key] = {"ts": time.time(), "label": label}
            if len(deck_map) > cap:
                ordered = sorted(
                    deck_map.items(),
                    key=lambda kv: float((kv[1] or {}).get("ts", 0.0) if isinstance(kv[1], dict) else 0.0),
                    reverse=True,
                )
                all_usage[dk] = dict(ordered[:cap])
            self._save_profiles(self.data, target_game_id=game_id)

    # --- Ambient Radio Chatter Settings (Per-Game Profile Persistence) ---

    def get_ambient_radio_settings(self, game_id: str) -> Dict[str, Any]:
        """Returns persisted Ambient Radio Chatter settings from data/games/<game_id>.json."""
        profile = self.get_profile(game_id) if game_id else None
        raw = profile.get("ambient_radio") if isinstance(profile, dict) else None
        if not isinstance(raw, dict):
            return dict(DEFAULT_AMBIENT_RADIO_SETTINGS)
        freq = str(raw.get("frequency") or "off").strip().lower()
        freq = _AMBIENT_RADIO_FREQ_ALIASES.get(freq, freq)
        if freq not in VALID_AMBIENT_RADIO_FREQUENCIES:
            freq = "off"
        return {
            "frequency": freq,
            "station_enabled": bool(raw.get("station_enabled", True)),
            "npc_enabled": bool(raw.get("npc_enabled", True)),
            "carrier_enabled": bool(raw.get("carrier_enabled", True)),
            "bandpass_filter": bool(raw.get("bandpass_filter", True)),
        }

    def set_ambient_radio_settings(
        self,
        game_id: str,
        frequency: Optional[str] = None,
        station_enabled: Optional[bool] = None,
        npc_enabled: Optional[bool] = None,
        carrier_enabled: Optional[bool] = None,
        bandpass_filter: Optional[bool] = None,
    ) -> Dict[str, Any]:
        """Persists per-game Ambient Radio Chatter settings in data/games/<game_id>.json."""
        profile = self.get_profile(game_id)
        if not profile:
            return {"success": False, "error": f"Game profile '{game_id}' not found."}
        cur = self.get_ambient_radio_settings(game_id)
        if frequency is not None:
            freq = str(frequency or "off").strip().lower()
            freq = _AMBIENT_RADIO_FREQ_ALIASES.get(freq, freq)
            cur["frequency"] = freq if freq in VALID_AMBIENT_RADIO_FREQUENCIES else "off"
        if station_enabled is not None:
            cur["station_enabled"] = bool(station_enabled)
        if npc_enabled is not None:
            cur["npc_enabled"] = bool(npc_enabled)
        if carrier_enabled is not None:
            cur["carrier_enabled"] = bool(carrier_enabled)
        if bandpass_filter is not None:
            cur["bandpass_filter"] = bool(bandpass_filter)
        profile["ambient_radio"] = dict(cur)
        self._save_profiles(self.data, target_game_id=game_id)
        return {"success": True, "game_id": game_id, **cur}

    # --- Ship Pet Settings (Per-Game Profile Persistence) ---

    def get_ship_pet_settings(self, game_id: str) -> Dict[str, Any]:
        """Returns persisted Ship Pet settings from data/games/<game_id>.json."""
        profile = self.get_profile(game_id) if game_id else None
        raw = profile.get("ship_pet") if isinstance(profile, dict) else None
        if not isinstance(raw, dict):
            return dict(DEFAULT_SHIP_PET_SETTINGS)
        pet_type = re.sub(r"[^a-z0-9_-]", "", str(raw.get("pet_type") or "cat").strip().lower()) or "cat"
        pet_name = re.sub(r"[\x00-\x1f\x7f]", "", str(raw.get("pet_name") or "").strip())[:40]
        freq = str(raw.get("frequency") or "moderate").strip().lower()
        freq = _SHIP_PET_FREQ_ALIASES.get(freq, freq)
        if freq not in VALID_SHIP_PET_FREQUENCIES:
            freq = "moderate"
        return {
            "enabled": bool(raw.get("enabled", False)),
            "pet_type": pet_type,
            "pet_name": pet_name,
            "frequency": freq,
        }

    def set_ship_pet_settings(
        self,
        game_id: str,
        enabled: Optional[bool] = None,
        pet_type: Optional[str] = None,
        pet_name: Optional[str] = None,
        frequency: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Persists per-game Ship Pet settings in data/games/<game_id>.json."""
        profile = self.get_profile(game_id)
        if not profile:
            return {"success": False, "error": f"Game profile '{game_id}' not found."}
        cur = self.get_ship_pet_settings(game_id)
        if enabled is not None:
            cur["enabled"] = bool(enabled)
        if pet_type is not None:
            clean_type = re.sub(r"[^a-z0-9_-]", "", str(pet_type or "cat").strip().lower()) or "cat"
            cur["pet_type"] = clean_type
        if pet_name is not None:
            cur["pet_name"] = re.sub(r"[\x00-\x1f\x7f]", "", str(pet_name or "").strip())[:40]
        if frequency is not None:
            freq = str(frequency or "moderate").strip().lower()
            freq = _SHIP_PET_FREQ_ALIASES.get(freq, freq)
            cur["frequency"] = freq if freq in VALID_SHIP_PET_FREQUENCIES else "moderate"
        profile["ship_pet"] = dict(cur)
        self._save_profiles(self.data, target_game_id=game_id)
        return {"success": True, "game_id": game_id, **cur}

    # --- Declarative Module Callout Toggles (100% Game-Agnostic Persistence) ---

    def get_module_callout_settings(
        self,
        game_id: str,
        schema: Optional[List[Dict[str, Any]]] = None,
    ) -> Dict[str, bool]:
        """Returns persisted per-game module callout toggle states from data/games/<game_id>.json."""
        profile = self.get_profile(game_id) if game_id else None
        raw = profile.get("module_callouts") if isinstance(profile, dict) else None
        merged: Dict[str, bool] = {}
        if isinstance(schema, list):
            for item in schema:
                if isinstance(item, dict) and item.get("key"):
                    k = str(item["key"]).strip()
                    if k:
                        merged[k] = bool(item.get("default", True))
        if isinstance(raw, dict):
            for k, v in raw.items():
                key_s = str(k or "").strip()
                if key_s:
                    merged[key_s] = bool(v)
        return merged

    def set_module_callout_settings(
        self,
        game_id: str,
        settings: Optional[Dict[str, Any]] = None,
        schema: Optional[List[Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        """Persists per-game module callout toggle states in data/games/<game_id>.json."""
        profile = self.get_profile(game_id)
        if not profile:
            return {"success": False, "error": f"Game profile '{game_id}' not found."}
        cur = self.get_module_callout_settings(game_id, schema=schema)
        if isinstance(settings, dict):
            for k, v in settings.items():
                key_s = str(k or "").strip()
                if key_s:
                    cur[key_s] = bool(v)
        profile["module_callouts"] = dict(cur)
        self._save_profiles(self.data, target_game_id=game_id)
        return {"success": True, "game_id": game_id, "settings": dict(cur)}

    # --- Per-Game HUD Tab Voice Command Overrides (OTA-Safe in data/games/<game_id>.json) ---

    def get_hud_tab_voice_commands(self, game_id: str) -> Dict[str, List[str]]:
        """Returns user-edited per-game HUD tab voice command overrides from data/games/<game_id>.json."""
        profile = self.get_profile(game_id) if game_id else None
        raw = profile.get("hud_tab_voice_commands") if isinstance(profile, dict) else None
        if not isinstance(raw, dict):
            return {}
        try:
            from core.game_modules import sanitize_hud_tab_aliases
            return sanitize_hud_tab_aliases(raw)
        except Exception:
            return {}

    def set_hud_tab_voice_commands(
        self,
        game_id: str,
        commands: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Persists user-edited per-game HUD tab voice command overrides in data/games/<game_id>.json."""
        with self._lock:
            profile = self.get_profile(game_id)
            if not profile:
                return {"success": False, "error": f"Game profile '{game_id}' not found."}
            try:
                from core.game_modules import get_module_for_game, sanitize_hud_tab_aliases, sanitize_hud_tabs
                mod = get_module_for_game(game_id, profile=profile) or {}
                valid_ids = {"chat"} | {t["id"] for t in sanitize_hud_tabs(mod.get("hud_tabs"))}
                cleaned = sanitize_hud_tab_aliases(commands or {}, valid_tab_ids=valid_ids)
            except Exception as exc:
                return {"success": False, "error": str(exc)}
            if cleaned:
                profile["hud_tab_voice_commands"] = cleaned
            else:
                profile.pop("hud_tab_voice_commands", None)
            self._save_profiles(self.data, target_game_id=game_id)
            return {"success": True, "game_id": game_id, "voice_commands": cleaned}

    def reset_hud_tab_voice_commands(self, game_id: str) -> Dict[str, Any]:
        """Clears user-edited HUD tab voice command overrides for `game_id` so module defaults apply."""
        with self._lock:
            profile = self.get_profile(game_id)
            if not profile:
                return {"success": False, "error": f"Game profile '{game_id}' not found."}
            profile.pop("hud_tab_voice_commands", None)
            self._save_profiles(self.data, target_game_id=game_id)
            return {"success": True, "game_id": game_id}

    # --- Per-Game Plotter Next Hop Bind (Isolated from Global Hotkeys) ---

    def get_plotter_next_hop_bind(self, game_id: str) -> Dict[str, Any]:
        """Returns per-game Plot Next Hop keyboard/controller bind from data/games/<game_id>.json."""
        profile = self.get_profile(game_id) if game_id else None
        raw = profile.get("plotter_next_hop_bind") if isinstance(profile, dict) else None
        if not isinstance(raw, dict):
            return {
                "hotkey": "",
                "vk": None,
                "modifiers": [],
                "display": "",
                "controller_binding": "",
                "controller_display": "",
            }
        return {
            "hotkey": str(raw.get("hotkey") or "").strip(),
            "vk": raw.get("vk"),
            "modifiers": list(raw.get("modifiers") or []),
            "display": str(raw.get("display") or raw.get("hotkey") or "").strip(),
            "controller_binding": str(raw.get("controller_binding") or "").strip(),
            "controller_display": str(raw.get("controller_display") or raw.get("controller_binding") or "").strip(),
        }

    def set_plotter_next_hop_bind(
        self,
        game_id: str,
        hotkey: Optional[str] = None,
        vk: Optional[int] = None,
        modifiers: Optional[List[str]] = None,
        display: Optional[str] = None,
        controller_binding: Optional[str] = None,
        controller_display: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Persists per-game Plot Next Hop keyboard and/or controller bind in data/games/<game_id>.json."""
        with self._lock:
            profile = self.get_profile(game_id)
            if not profile:
                return {"success": False, "error": f"Game profile '{game_id}' not found."}
            cur = self.get_plotter_next_hop_bind(game_id)
            if hotkey is not None:
                cur["hotkey"] = str(hotkey or "").strip()
                cur["vk"] = vk if (cur["hotkey"] and vk not in (None, "", 0)) else None
                cur["modifiers"] = list(modifiers or []) if cur["hotkey"] else []
                cur["display"] = str(display if display is not None else cur["hotkey"]).strip()
            if controller_binding is not None:
                cur["controller_binding"] = str(controller_binding or "").strip()
                cur["controller_display"] = (
                    str(controller_display if controller_display is not None else cur["controller_binding"]).strip()
                    if cur["controller_binding"]
                    else ""
                )
            if any([cur["hotkey"], cur["controller_binding"]]):
                profile["plotter_next_hop_bind"] = dict(cur)
            else:
                profile.pop("plotter_next_hop_bind", None)
            self._save_profiles(self.data, target_game_id=game_id)
            return {"success": True, "game_id": game_id, **cur}

    # --- Event Triggers (When / If -> Then) CRUD (100% Game-Agnostic) ---

    def get_trigger_events(self, game_id: str) -> List[Dict[str, str]]:
        """Returns declarative trigger event choices from the game's `.solenethmodule.json`."""
        profile = self.get_profile(game_id)
        try:
            from core.game_modules import get_module_for_game
            mod = get_module_for_game(game_id, profile=profile)
            if isinstance(mod, dict) and isinstance(mod.get("trigger_events"), list):
                return [dict(t) for t in mod["trigger_events"] if isinstance(t, dict) and t.get("event")]
        except Exception:
            pass
        return []

    def get_triggers(self, game_id: str) -> List[Dict[str, Any]]:
        """Returns unified list of Event Triggers, merging module `default_triggers` with user `profile['triggers']`."""
        profile = self.get_profile(game_id)
        if not profile:
            return []
        merged: Dict[str, Dict[str, Any]] = {}
        try:
            from core.game_modules import get_module_for_game
            mod = get_module_for_game(game_id, profile=profile)
            if isinstance(mod, dict) and isinstance(mod.get("default_triggers"), list):
                for tr in mod["default_triggers"]:
                    if isinstance(tr, dict) and (tr.get("id") or tr.get("name")):
                        tid = str(tr.get("id") or tr.get("name")).strip()
                        merged[tid] = {**tr, "id": tid, "source": "module_default"}
        except Exception:
            pass

        saved = profile.get("triggers")
        if isinstance(saved, dict):
            for tid, tr in saved.items():
                if isinstance(tr, dict):
                    if tr.get("_deleted"):
                        merged.pop(tid, None)
                        continue
                    base = merged.get(tid, {})
                    merged[tid] = {**base, **tr, "id": tid, "source": tr.get("source") or ("custom" if tid not in merged else "module_override")}
        return list(merged.values())

    def save_trigger(self, game_id: str, rule: Dict[str, Any]) -> Dict[str, Any]:
        """Creates or updates a When/If -> Then trigger rule in `profile['triggers']`."""
        profile = self.get_profile(game_id)
        if not profile:
            return {"success": False, "error": f"Game profile '{game_id}' not found."}
        if not isinstance(rule, dict):
            return {"success": False, "error": "Invalid trigger rule payload."}

        name = str(rule.get("name") or "").strip()
        event = str(rule.get("event") or "").strip()
        action_type = str(rule.get("action_type") or "keybind").strip().lower()
        if not name or not event:
            return {"success": False, "error": "Trigger 'name' and 'event' are required."}

        tid = str(rule.get("id") or "").strip()
        if not tid:
            tid = "".join(c if c.isalnum() or c == "_" else "_" for c in name.lower()).strip("_") or f"trigger_{int(time.time())}"

        clean_rule: Dict[str, Any] = {
            "id": tid,
            "name": name,
            "event": event,
            "event_label": str(rule.get("event_label") or event).strip(),
            "condition": str(rule.get("condition") or "").strip(),
            "action_type": action_type,
            "action_label": str(rule.get("action_label") or "").strip(),
            "phrase": str(rule.get("phrase") or "").strip(),
            "macro_name": str(rule.get("macro_name") or "").strip(),
            "goal": str(rule.get("goal") or "").strip(),
            "speak_text": str(rule.get("speak_text") or "").strip(),
            "hold_ms": max(0, int(rule.get("hold_ms") or 0)),
            "delay_ms": max(0, int(rule.get("delay_ms") or 0)),
            "cooldown_sec": max(0.0, float(rule.get("cooldown_sec") if rule.get("cooldown_sec") is not None else 5.0)),
            "enabled": bool(rule.get("enabled", True)),
        }
        if isinstance(rule.get("steps"), list):
            clean_rule["steps"] = rule["steps"]
        if rule.get("description"):
            clean_rule["description"] = str(rule["description"]).strip()

        profile.setdefault("triggers", {})[tid] = clean_rule
        self._save_profiles(self.data, target_game_id=game_id)
        return {
            "success": True,
            "trigger_id": tid,
            "trigger": clean_rule,
            "triggers": self.get_triggers(game_id),
        }

    def toggle_trigger(self, game_id: str, trigger_id: str, enabled: bool) -> Dict[str, Any]:
        """Enables or disables an existing trigger (including module defaults)."""
        profile = self.get_profile(game_id)
        if not profile:
            return {"success": False, "error": f"Game profile '{game_id}' not found."}
        tid = str(trigger_id or "").strip()
        existing = next((t for t in self.get_triggers(game_id) if t.get("id") == tid), None)
        if not existing:
            return {"success": False, "error": f"Trigger '{tid}' not found."}
        updated = dict(existing)
        updated["enabled"] = bool(enabled)
        profile.setdefault("triggers", {})[tid] = updated
        self._save_profiles(self.data, target_game_id=game_id)
        return {"success": True, "trigger_id": tid, "enabled": bool(enabled), "triggers": self.get_triggers(game_id)}

    def delete_trigger(self, game_id: str, trigger_id: str) -> Dict[str, Any]:
        """Deletes a user trigger (or marks a module default trigger deleted)."""
        profile = self.get_profile(game_id)
        if not profile:
            return {"success": False, "error": f"Game profile '{game_id}' not found."}
        tid = str(trigger_id or "").strip()
        triggers_map = profile.setdefault("triggers", {})
        # Check if it's a module default
        is_mod_default = False
        try:
            from core.game_modules import get_module_for_game
            mod = get_module_for_game(game_id, profile=profile)
            if isinstance(mod, dict) and isinstance(mod.get("default_triggers"), list):
                is_mod_default = any(str(t.get("id") or t.get("name") or "") == tid for t in mod["default_triggers"] if isinstance(t, dict))
        except Exception:
            pass
        if is_mod_default:
            triggers_map[tid] = {"id": tid, "_deleted": True}
        else:
            triggers_map.pop(tid, None)
        self._save_profiles(self.data, target_game_id=game_id)
        return {"success": True, "triggers": self.get_triggers(game_id)}

    def get_callsign(self, game_id: str) -> str:
        """Returns the configured player callsign string (supports ';' separated values or blank)."""
        profile = self.get_profile(game_id)
        if not profile:
            return ""
        if "callsign" in profile and profile["callsign"] is not None:
            return str(profile["callsign"]).strip()
        # Fall back to declarative module default_callsign (zero hardcoded game names in Python)
        try:
            from core.game_modules import get_module_for_game
            mod = get_module_for_game(game_id, profile=profile)
            if isinstance(mod, dict) and mod.get("default_callsign"):
                return str(mod["default_callsign"]).strip()
        except Exception:
            pass
        return ""

    def set_callsign(self, game_id: str, callsign: str) -> bool:
        """Sets the player callsign(s) for a game profile (supports ';' separated list or blank)."""
        profile = self.get_profile(game_id)
        if not profile:
            return False
        raw = str(callsign or "").strip()
        parts = [p.strip() for p in raw.split(";") if p.strip()]
        clean = "; ".join(parts) if parts else ""
        profile["callsign"] = clean
        self._save_profiles(self.data, target_game_id=game_id)
        return True

    def get_multiple_main_characters(self, game_id: str) -> bool:
        """Returns True if this game has multiple distinct playable protagonists."""
        profile = self.get_profile(game_id)
        if not profile:
            return False
        return bool(profile.get("multiple_main_characters", False))

    def set_multiple_main_characters(self, game_id: str, enabled: bool) -> bool:
        """Enables or disables vision-matched multiple protagonist callsigns for a game."""
        profile = self.get_profile(game_id)
        if not profile:
            return False
        profile["multiple_main_characters"] = bool(enabled)
        self._save_profiles(self.data, target_game_id=game_id)
        return True

    def build_game_callsign_directive(self, profile: Dict[str, Any], game_id: str = "") -> str:
        """Builds an explicit directive governing how Soleneth addresses the player in this game."""
        raw = self.get_callsign(game_id) if game_id else str(profile.get("callsign") or "").strip()

        callsigns = [c.strip() for c in raw.split(";") if c.strip()]
        if not callsigns:
            return (
                "=== PLAYER CALLSIGN & ADDRESS DIRECTIVE (BLANK / NO CALLSIGN) ===\n"
                "- The player's callsign for this game is BLANK.\n"
                "- Do NOT address the player by any name, callsign, rank, or title (NEVER call them 'Commander', 'Pilot', 'Captain', 'Chief', 'Boss', etc.).\n"
                "- Speak to the player directly and naturally without inserting any name or title."
            )

        if len(callsigns) == 1:
            only_name = callsigns[0]
            return (
                f"=== PLAYER CALLSIGN & ADDRESS DIRECTIVE ===\n"
                f"- The player's callsign in this game is '{only_name}'.\n"
                f"- Address the player naturally as '{only_name}' (roughly every 2 to 3 responses). Never use any other title."
            )

        formatted_list = ", ".join(f"'{c}'" for c in callsigns)
        if bool(profile.get("multiple_main_characters", False)):
            return (
                f"=== PLAYER CALLSIGN & ADDRESS DIRECTIVE (MULTIPLE MAIN CHARACTERS — VISION MATCHED) ===\n"
                f"- This game has multiple playable protagonists: {formatted_list}.\n"
                f"- These are DIFFERENT CHARACTERS, NOT interchangeable nicknames for the same character.\n"
                f"- ALWAYS inspect the live screen (active character model, HUD portrait/icon, equipment/combat style, or dialogue) to identify which protagonist from {formatted_list} is currently active before addressing them by name.\n"
                f"- ONLY address the player as the character currently active on screen. Do NOT randomly pick a different protagonist.\n"
                f"- If the active character is not visible or cannot be determined (e.g., title screen, full-screen map, or loading screen), speak naturally WITHOUT using any character name."
            )

        chosen = random.choice(callsigns)
        return (
            f"=== PLAYER CALLSIGN & ADDRESS DIRECTIVE (MULTIPLE CALLSIGNS) ===\n"
            f"- The player uses the following callsigns in this game: {formatted_list}.\n"
            f"- Randomly alternate between {formatted_list} when addressing the player (for example, use '{chosen}' on this turn).\n"
            f"- Never use more than one callsign in a single response, and NEVER use any title outside {formatted_list}."
        )

    def fetch_web_default_keybinds(self, game_name: str, client, model_endpoint: str = "gemini-helium:low") -> Dict[str, dict]:
        """
        Queries online reference knowledge to retrieve standard PC default
        keyboard and mouse bindings for titles without local XML/INI files.
        Routes through Gemini Helium - Low by default.
        """
        if not client:
            return {}

        from google.genai import types
        from core.model_discovery import resolve_model_profile, build_thinking_config

        raw_ep = (model_endpoint or "gemini-helium:low").strip()
        if "live" in raw_ep.lower():
            raw_ep = "gemini-helium:low"
        base_model, level = resolve_model_profile(raw_ep, default_model="gemini-helium", default_level="low")
        thinking_cfg = build_thinking_config(base_model, thinking_level=level or "low")

        prompt = f"""
Provide the official default PC Keyboard and Mouse keybindings for the game: "{game_name}".
Focus on essential gameplay, UI, movement, combat, and consumable shortcuts (e.g., call mount, open inventory, open map, crouch, dodge, guard, interact, quick slots).

Return ONLY a JSON dictionary where keys are natural trigger phrases in lowercase (e.g. "call mount", "open map", "crouch"):
{{
    "voice trigger phrase": {{
        "key": "single key string (e.g. 'h', 'm', 'c', 'space', 'i', 'f1', 'mouse_left', 'mouse_right')",
        "modifiers": ["optional list of modifier strings like 'shift', 'ctrl' or empty list"],
        "description": "Short explanation of the action",
        "source": "web_defaults"
    }}
}}
Format strictly as valid JSON.
"""
        try:
            gen_cfg = types.GenerateContentConfig(
                response_mime_type="application/json",
                thinking_config=thinking_cfg,
            )
            from core.api_telemetry import api_feature_context
            with api_feature_context("dossier_creation", "game_keybind_defaults"):
                res = client.models.generate_content(
                    model=base_model,
                    contents=prompt,
                    config=gen_cfg,
                )
            raw_text = ""
            if res and getattr(res, "candidates", None):
                cand = res.candidates[0]
                if cand and getattr(cand, "content", None) and getattr(cand.content, "parts", None):
                    raw_text = "".join(
                        p.text for p in cand.content.parts
                        if getattr(p, "text", None) and getattr(p, "thought", False) is not True
                    ).strip()
            if not raw_text and res and hasattr(res, "text") and res.text:
                raw_text = res.text.strip()

            if raw_text.startswith("```"):
                raw_text = re.sub(r"^```(?:json)?\s*", "", raw_text)
                raw_text = re.sub(r"\s*```$", "", raw_text)

            parsed = json.loads(raw_text) if raw_text else {}
            if isinstance(parsed, dict) and parsed:
                clean_dict = {}
                for k, v in parsed.items():
                    if isinstance(v, dict) and v.get("key"):
                        v["source"] = "web_defaults"
                        v.setdefault("modifiers", [])
                        v.setdefault("description", k)
                        clean_dict[k.lower().strip()] = v
                return clean_dict
        except Exception as e:
            print(f"[ERROR] [GAME_MGR] Web keybind ingestion failed ({base_model}): {e}")
        return {}

    def sync_game_binds_with_fallback(self, game_id: str, client=None, model_endpoint: str = "gemini-helium:low") -> dict:
        """
        1. Tries local XML/INI directory scanning (or built-in profile presets).
        2. If unavailable, fetches published PC defaults via Helium - Low.
        3. Merges into profile and persists to data/games/<game_id>.json.
        """
        profile = self.get_profile(game_id)
        if not profile:
            return {"success": False, "reason": "Profile not found"}

        # 1. Local file scan attempt (declarative module scanner, trusted extension, or heuristic fallback)
        detected = scan_profile_bindings(profile, game_id=game_id)
        if not detected:
            detected = self.detect_heuristic_config(game_id)
        if detected:
            profile.setdefault("keybinds", {}).update(detected)
            self._save_profiles(self.data, target_game_id=game_id)
            return {"success": True, "count": len(detected), "source": "local_files", "keybinds": profile["keybinds"]}

        # 2. Web Reference Fallback (Helium - Low)
        if client:
            web_binds = self.fetch_web_default_keybinds(profile.get("display_name", game_id), client, model_endpoint)
            if web_binds:
                profile.setdefault("keybinds", {}).update(web_binds)
                self._save_profiles(self.data, target_game_id=game_id)
                return {"success": True, "count": len(web_binds), "source": "web_defaults", "keybinds": profile["keybinds"]}

        # 3. Curated Built-in Preset Fallback (when local files and web retrieval are unavailable)
        builtin_binds = self._get_builtin_default_keybinds(game_id, profile.get("display_name", ""))
        if builtin_binds:
            profile.setdefault("keybinds", {}).update(builtin_binds)
            self._save_profiles(self.data, target_game_id=game_id)
            return {"success": True, "count": len(builtin_binds), "source": "builtin_defaults", "keybinds": profile["keybinds"]}

        return {"success": False, "reason": "No local files found and web retrieval returned no valid bindings."}

    def _get_builtin_default_keybinds(self, game_id: str, display_name: str = "") -> Dict[str, dict]:
        """Returns curated PC default keybindings for known titles when offline or unconfigured."""
        return {}

    def sync_game_binds(self, game_id: str, client=None, model_endpoint: str = "gemini-helium:low") -> dict:
        """Attempts local scan or web fallback keybind synchronization."""
        return self.sync_game_binds_with_fallback(game_id, client=client, model_endpoint=model_endpoint)

    def trigger_action(self, phrase: str, vision_client: Any = None, model_endpoint: str = "gemini-helium") -> dict:
        """
        Looks up spoken phrase in the active game profile and executes the action.
        Supports state-conditioned actions, composite visual/keystroke sequences, DirectInput combos,
        and virtual gamepad/mouse inputs.
        """
        active_id = self.data.get("active_profile")
        profile = self.get_profile(active_id)
        if not profile:
            return {"status": "error", "message": "No active game profile."}

        if "docking" in str(phrase or "").lower():
            self._last_docking_macro_ts = time.monotonic()

        # 1. State-Aware MacroRunner (Checks preconditions, executes sequences or keybinds)
        macro_res = self.macro_runner.execute_action(
            phrase=phrase,
            profile=profile,
            telemetry_adapter=self.active_telemetry_adapter,
            vision_client=vision_client or getattr(self, "vision_client", None),
            model_endpoint=model_endpoint,
        )
        if macro_res.get("status") in (
            "executed",
            "condition_skipped",
            "failed",
            "denied",
            "unconfirmed",
            "incomplete",
            "cannot_complete",
            "element_not_found",
            "aborted",
            "aborted_user_active",
        ):
            return macro_res

        from tools.os_controls import (
            click_mouse,
            zoom_viewport,
            send_gamepad_button,
            send_gamepad_trigger,
            send_directinput_combo,
            send_directinput_key,
        )

        keybinds = profile.get("keybinds", {})
        tp_keybinds = profile.get("third_party_keybinds", {})
        phrase_clean = phrase.lower().strip()

        # Match trigger phrase (exact or normalized)
        action = keybinds.get(phrase_clean)
        is_tp = False
        if not action:
            for k, val in keybinds.items():
                if phrase_clean == k.lower().strip():
                    action = val
                    break
        if not action and isinstance(tp_keybinds, dict):
            action = tp_keybinds.get(phrase_clean)
            if action:
                is_tp = True
            else:
                for k, val in tp_keybinds.items():
                    if phrase_clean == str(k).lower().strip():
                        action = val
                        is_tp = True
                        break
        if not action:
            return {"status": "ignored", "message": f"No macro mapped to '{phrase}' in {profile['display_name']}."}

        key = str(action.get("key", "")).lower().strip()
        mods = action.get("modifiers", [])

        # 1. Mouse Action Mapping
        mouse_map = {
            "mouse_left": "left",
            "left_click": "left",
            "mouse_right": "right",
            "right_click": "right",
            "mouse_middle": "middle",
            "middle_click": "middle",
        }
        if key in mouse_map:
            click_mouse(button=mouse_map[key])
            return {"status": "executed", "game": profile["display_name"], "action": action.get("description", phrase), "type": "mouse"}

        if key in ("scroll_up", "wheel_up"):
            zoom_viewport(1)
            return {"status": "executed", "game": profile["display_name"], "action": action.get("description", phrase), "type": "mouse_wheel"}
        elif key in ("scroll_down", "wheel_down"):
            zoom_viewport(-1)
            return {"status": "executed", "game": profile["display_name"], "action": action.get("description", phrase), "type": "mouse_wheel"}

        # 2. Virtual Gamepad Mapping
        if key.startswith("gamepad_") or key.startswith("btn_") or key in ("lt", "rt", "left_trigger", "right_trigger"):
            if key in ("lt", "rt", "left_trigger", "right_trigger"):
                send_gamepad_trigger(key, 1.0)
            else:
                send_gamepad_button(key)
            return {"status": "executed", "game": profile["display_name"], "action": action.get("description", phrase), "type": "gamepad"}

        # 3. DirectInput Keyboard Mapping
        if mods:
            send_directinput_combo(mods, key)
        else:
            send_directinput_key(key)

        return {"status": "executed", "game": profile["display_name"], "action": action.get("description", phrase), "type": "keyboard"}

    def get_companion_tabs(self, game_id: Optional[str] = None) -> List[Dict[str, Any]]:
        """
        Resolves the mobile LAN Companion Deck tabs for `game_id` (or the active profile).
        Always prepends the universal `hud` tab, then appends validated declarative `companion_tabs`
        from the game's `.solenethmodule.json` (or an optional Notes tab if scratchpad entries exist).
        """
        from core.game_modules import get_module_for_game, sanitize_companion_tabs

        tabs: List[Dict[str, Any]] = [
            {
                "id": "hud",
                "label": "Chat",
                "icon": "💬",
                "widget": "hud",
                "source": "live_hud",
            }
        ]

        gid = str(game_id if game_id is not None else self.data.get("active_profile") or "").strip()
        if not gid:
            return tabs

        prof = self.get_profile(gid)
        raw_tabs: Any = None
        if isinstance(prof, dict) and isinstance(prof.get("companion_tabs"), list):
            raw_tabs = prof.get("companion_tabs")
        else:
            try:
                mod = get_module_for_game(gid, profile=prof)
                if isinstance(mod, dict) and isinstance(mod.get("companion_tabs"), list):
                    raw_tabs = mod.get("companion_tabs")
            except Exception:
                raw_tabs = None

        declared_tabs = sanitize_companion_tabs(raw_tabs)
        if declared_tabs:
            tabs.extend(declared_tabs)
            return tabs

        # Generic / unconfigured game fallback: optional Notes tab if scratchpad has entries
        if isinstance(prof, dict):
            raw_notes = str(prof.get("scratchpad_raw") or "").strip()
            sp = prof.get("scratchpad") if isinstance(prof.get("scratchpad"), dict) else {}
            has_sp = bool(raw_notes or sp.get("active_quests") or sp.get("notes"))
            if has_sp:
                tabs.append(
                    {
                        "id": "notes",
                        "label": "Notes",
                        "icon": "📝",
                        "widget": "objectives",
                        "source": "active_quests_and_scratchpad",
                    }
                )

        return tabs

    def get_game_data_sandbox_config(self, game_id: Optional[str] = None) -> Dict[str, Any]:
        """
        Resolves the read-only Game Data Sandbox config (`allowed_hosts`, `read_roots`,
        `telemetry_dir`, `data_dir`) declaratively from the active GameModule and any matching
        GameExtension. Returns empty lists if none are configured.
        """
        from core.game_modules import get_module_for_game
        from core.paths import user_data_path

        gid = str(game_id if game_id is not None else self.data.get("active_profile") or "").strip()
        prof = self.get_profile(gid) if gid else {}
        if not isinstance(prof, dict):
            prof = {}

        hosts: List[str] = []
        read_roots: List[str] = []
        telemetry_dir = ""
        data_dir = ""

        def _add_host(raw: Any) -> None:
            h = str(raw or "").strip().lower().strip(".")
            if h and h not in hosts:
                hosts.append(h)

        def _add_root(raw: Any) -> None:
            p = str(raw or "").strip()
            if p:
                abs_p = os.path.abspath(p)
                if abs_p not in read_roots:
                    read_roots.append(abs_p)

        # 1. Declarative module.json `game_data_sandbox`
        try:
            mod = get_module_for_game(gid, profile=prof) if gid else None
            if isinstance(mod, dict):
                sb = mod.get("game_data_sandbox")
                if isinstance(sb, dict):
                    for h in sb.get("allowed_hosts") or []:
                        _add_host(h)
                    for r in sb.get("read_roots") or []:
                        _add_root(r)
        except Exception:
            pass

        # 2. Matching GameExtension hook
        if gid:
            for ext in getattr(self, "active_extensions", {}).values():
                try:
                    if hasattr(ext, "matches_game") and ext.matches_game(gid, prof) and hasattr(ext, "get_data_sandbox_config"):
                        cfg = ext.get_data_sandbox_config(gid, profile=prof, game_manager=self)
                        if isinstance(cfg, dict):
                            for h in cfg.get("allowed_hosts") or []:
                                _add_host(h)
                            if cfg.get("telemetry_dir") and not telemetry_dir:
                                telemetry_dir = os.path.abspath(str(cfg["telemetry_dir"]))
                            if cfg.get("data_dir") and not data_dir:
                                data_dir = os.path.abspath(str(cfg["data_dir"]))
                            for r in cfg.get("read_roots") or []:
                                _add_root(r)
                except Exception:
                    pass

        # 3. Telemetry adapter & per-game data dir fallbacks
        if not telemetry_dir:
            adapter = getattr(self, "active_telemetry_adapter", None)
            cand_tel = (
                getattr(adapter, "journal_dir", None)
                or getattr(adapter, "telemetry_dir", None)
                or prof.get("telemetry_dir")
                or ""
            )
            if cand_tel:
                telemetry_dir = os.path.abspath(str(cand_tel))
        if telemetry_dir:
            _add_root(telemetry_dir)

        if not data_dir and gid:
            cand_data = user_data_path("data", gid)
            if os.path.isdir(cand_data):
                data_dir = os.path.abspath(cand_data)
        if data_dir:
            _add_root(data_dir)

        return {
            "game_id": gid,
            "allowed_hosts": hosts,
            "read_roots": read_roots,
            "telemetry_dir": telemetry_dir,
            "data_dir": data_dir,
        }
