"""
core/game_setup_helper.py - Game-Agnostic Guided Setup Helper Engine.

Validates and sanitizes declarative `setup_helper` definitions from `module.json`,
builds a smart default helper for games without a custom definition, evaluates
live keybind check rules (including dual-slot Primary + Secondary bindings),
and aggregates per-machine setup readiness state without executing arbitrary code.
"""

import copy
import os
from typing import Any, Dict, List, Optional, Tuple

from core.binds_scanners.declarative import scan_declarative_bindings
from core.logger import get_logger

logger = get_logger("GameSetupHelper")

ALLOWED_WIDGET_TYPES = frozenset({
    "performance_mode",
    "executable_check",
    "keybind_check",
    "sync_checklist",
    "eddn_prefs",
    "profile_prefs",
    "chitchat",
    "callouts",
    "rosters",
    "info_note",
})

ALLOWED_SYNC_TASK_TYPES = frozenset({
    "sync_keybinds",
    "scan_pois",
    "extension_action",
    "detect_carrier",
})

ALLOWED_CARRIER_KINDS = frozenset({
    "fleet_carrier",
    "squadron_carrier",
})

ALLOWED_NOTE_TONES = frozenset({
    "info",
    "tip",
    "warning",
})

MAX_STEPS = 6
MAX_WIDGETS_PER_STEP = 8
MAX_RULES_PER_CHECK = 24
MAX_TASKS_PER_CHECKLIST = 16
MAX_FIELD_HINTS = 20


def _clean_field_hints(raw: Any) -> Dict[str, Dict[str, str]]:
    """Sanitizes optional per-game field_hints dict (text + optional recommended note)."""
    if not isinstance(raw, dict):
        return {}
    out: Dict[str, Dict[str, str]] = {}
    for k, v in raw.items():
        if len(out) >= MAX_FIELD_HINTS:
            break
        key = _clean_str(k, 64).lower()
        if not key:
            continue
        if isinstance(v, str):
            text = _clean_str(v, 600)
            if text:
                out[key] = {"text": text}
        elif isinstance(v, dict):
            text = _clean_str(v.get("text") or v.get("description") or "", 600)
            rec = _clean_str(v.get("recommended") or "", 160)
            if text or rec:
                entry: Dict[str, str] = {}
                if text:
                    entry["text"] = text
                if rec:
                    entry["recommended"] = rec
                out[key] = entry
    return out


def _clean_str(val: Any, max_len: int = 400) -> str:
    return str(val or "").strip()[:max_len]


def _clean_str_list(val: Any, lower: bool = False, max_items: int = 16) -> List[str]:
    if not isinstance(val, list):
        return []
    out: List[str] = []
    seen = set()
    for item in val:
        s = str(item or "").strip()
        if not s:
            continue
        if lower:
            s = s.lower()
        if s in seen:
            continue
        seen.add(s)
        out.append(s)
        if len(out) >= max_items:
            break
    return out


def _sanitize_widget(raw_widget: Any) -> Optional[Dict[str, Any]]:
    if not isinstance(raw_widget, dict):
        return None
    w_type = str(raw_widget.get("type") or "").strip().lower()
    if w_type not in ALLOWED_WIDGET_TYPES:
        return None

    if w_type == "performance_mode":
        res = {
            "type": w_type,
            "recommend_economy": bool(raw_widget.get("recommend_economy", True)),
            "economy_note": _clean_str(
                raw_widget.get("economy_note")
                or "Economy Mode reduces API token usage during long gaming sessions with minimal latency trade-off."
            ),
            "recommend_local_stt": bool(raw_widget.get("recommend_local_stt", True)),
            "local_stt_note": _clean_str(
                raw_widget.get("local_stt_note")
                or "Parakeet Local STT (offline CPU) is recommended for English speakers for fast local ship/game keybinds at $0.00 STT cost."
            ),
            "include_telemetry": bool(raw_widget.get("include_telemetry", True)),
        }
        hints = _clean_field_hints(raw_widget.get("field_hints"))
        if hints:
            res["field_hints"] = hints
        return res

    if w_type == "executable_check":
        return {
            "type": w_type,
            "id": _clean_str(raw_widget.get("id") or "game_executable", 80) or "game_executable",
            "title": _clean_str(raw_widget.get("title") or "Game Executable Check", 120),
            "description": _clean_str(raw_widget.get("description") or "", 500),
            "expected_executables": _clean_str_list(raw_widget.get("expected_executables"), lower=False),
            "launcher_executables": _clean_str_list(raw_widget.get("launcher_executables"), lower=False),
        }

    if w_type == "keybind_check":
        raw_rules = raw_widget.get("rules")
        clean_rules: List[Dict[str, Any]] = []
        if isinstance(raw_rules, list):
            for rule in raw_rules[:MAX_RULES_PER_CHECK]:
                if not isinstance(rule, dict):
                    continue
                action_id = _clean_str(rule.get("action_id"), 120)
                if not action_id:
                    continue
                clean_rules.append({
                    "action_id": action_id,
                    "label": _clean_str(rule.get("label") or action_id, 120),
                    "expected_keys": _clean_str_list(rule.get("expected_keys"), lower=True),
                    "conflict_keys": _clean_str_list(rule.get("conflict_keys"), lower=True),
                })
        return {
            "type": w_type,
            "id": _clean_str(raw_widget.get("id") or "keybind_check", 80) or "keybind_check",
            "title": _clean_str(raw_widget.get("title") or "Keybind Check", 120),
            "description": _clean_str(raw_widget.get("description") or "", 500),
            "show_special_instructions": bool(raw_widget.get("show_special_instructions", True)),
            "rules": clean_rules,
        }

    if w_type == "sync_checklist":
        raw_tasks = raw_widget.get("tasks")
        clean_tasks: List[Dict[str, Any]] = []
        if isinstance(raw_tasks, list):
            for idx, task in enumerate(raw_tasks[:MAX_TASKS_PER_CHECKLIST]):
                if not isinstance(task, dict):
                    continue
                t_type = str(task.get("type") or "").strip().lower()
                if t_type not in ALLOWED_SYNC_TASK_TYPES:
                    continue
                t_entry: Dict[str, Any] = {
                    "id": _clean_str(task.get("id") or f"task_{idx + 1}", 80) or f"task_{idx + 1}",
                    "type": t_type,
                    "label": _clean_str(task.get("label") or t_type.replace("_", " ").title(), 120),
                    "description": _clean_str(task.get("description") or "", 300),
                    "optional": bool(task.get("optional", False)),
                }
                if t_type == "extension_action":
                    act = _clean_str(task.get("action"), 120)
                    if not act:
                        continue
                    t_entry["action"] = act
                    raw_payload = task.get("payload")
                    t_entry["payload"] = copy.deepcopy(raw_payload) if isinstance(raw_payload, dict) else {}
                elif t_type == "detect_carrier":
                    rk = str(task.get("roster_kind") or "fleet_carrier").strip().lower()
                    if rk not in ALLOWED_CARRIER_KINDS:
                        continue
                    t_entry["roster_kind"] = rk
                clean_tasks.append(t_entry)
        return {
            "type": w_type,
            "title": _clean_str(raw_widget.get("title") or "Sync Game Data", 120),
            "description": _clean_str(raw_widget.get("description") or "", 400),
            "allow_sync_all": bool(raw_widget.get("allow_sync_all", True)),
            "tasks": clean_tasks,
        }

    if w_type == "eddn_prefs":
        return {
            "type": w_type,
            "title": _clean_str(raw_widget.get("title") or "EDDN Community Data Sync", 120),
            "description": _clean_str(
                raw_widget.get("description")
                or "Share live market, shipyard, and exploration telemetry with the community network.",
                400,
            ),
        }

    if w_type == "profile_prefs":
        res = {
            "type": w_type,
            "include_callsign": bool(raw_widget.get("include_callsign", True)),
            "include_nav_mode": bool(raw_widget.get("include_nav_mode", True)),
            "include_guidance": bool(raw_widget.get("include_guidance", True)),
            "include_confirmations": bool(raw_widget.get("include_confirmations", True)),
            "include_response_length": bool(raw_widget.get("include_response_length", True)),
        }
        hints = _clean_field_hints(raw_widget.get("field_hints"))
        if hints:
            res["field_hints"] = hints
        return res

    if w_type == "chitchat":
        res = {
            "type": w_type,
            "include_ambient_radio": bool(raw_widget.get("include_ambient_radio", False)),
        }
        hints = _clean_field_hints(raw_widget.get("field_hints"))
        if hints:
            res["field_hints"] = hints
        return res

    if w_type == "callouts":
        return {
            "type": w_type,
            "title": _clean_str(raw_widget.get("title") or "Live Co-Pilot Callouts", 120),
            "description": _clean_str(
                raw_widget.get("description")
                or "Choose which in-game telemetry callouts your co-pilot speaks aloud.",
                400,
            ),
        }

    if w_type == "rosters":
        raw_kinds = raw_widget.get("carrier_kinds")
        carrier_kinds: List[str] = []
        if isinstance(raw_kinds, list):
            for rk in raw_kinds:
                clean_rk = str(rk or "").strip().lower()
                if clean_rk in ALLOWED_CARRIER_KINDS and clean_rk not in carrier_kinds:
                    carrier_kinds.append(clean_rk)
        return {
            "type": w_type,
            "include_character_roster": bool(raw_widget.get("include_character_roster", True)),
            "carrier_kinds": carrier_kinds,
        }

    if w_type == "info_note":
        tone = str(raw_widget.get("tone") or "info").strip().lower()
        if tone not in ALLOWED_NOTE_TONES:
            tone = "info"
        body = _clean_str(raw_widget.get("body") or "", 2000)
        if not body:
            return None
        return {
            "type": w_type,
            "title": _clean_str(raw_widget.get("title") or "Note", 120),
            "body": body,
            "tone": tone,
        }

    return None


def sanitize_setup_helper(raw_helper: Any) -> Optional[Dict[str, Any]]:
    """Validates and sanitizes a declarative `setup_helper` dict from `module.json`."""
    if not isinstance(raw_helper, dict):
        return None
    raw_steps = raw_helper.get("steps")
    if not isinstance(raw_steps, list) or not raw_steps:
        return None

    clean_steps: List[Dict[str, Any]] = []
    for idx, step in enumerate(raw_steps[:MAX_STEPS]):
        if not isinstance(step, dict):
            continue
        raw_widgets = step.get("widgets")
        if not isinstance(raw_widgets, list):
            continue
        clean_widgets: List[Dict[str, Any]] = []
        for rw in raw_widgets[:MAX_WIDGETS_PER_STEP]:
            sw = _sanitize_widget(rw)
            if sw is not None:
                clean_widgets.append(sw)
        if not clean_widgets:
            continue
        step_title = _clean_str(step.get("title") or f"Step {idx + 1}", 120)
        clean_steps.append({
            "id": _clean_str(step.get("id") or f"step_{idx + 1}", 80) or f"step_{idx + 1}",
            "title": step_title,
            "short_label": _clean_str(step.get("short_label") or step_title, 48),
            "description": _clean_str(step.get("description") or "", 400),
            "widgets": clean_widgets,
        })

    if not clean_steps:
        return None

    return {
        "title": _clean_str(raw_helper.get("title") or "", 120),
        "subtitle": _clean_str(raw_helper.get("subtitle") or "", 240),
        "auto_open_on_first_install": bool(raw_helper.get("auto_open_on_first_install", True)),
        "steps": clean_steps,
    }


def build_default_setup_helper(
    module_data: Optional[Dict[str, Any]] = None,
    profile: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    Auto-generates a clean generic 3-step setup helper for games whose `module.json`
    does not declare a custom `setup_helper` block.
    """
    mod = module_data if isinstance(module_data, dict) else {}
    prof = profile if isinstance(profile, dict) else {}
    display_name = str(prof.get("display_name") or mod.get("display_name") or "Game").strip() or "Game"

    step1_widgets: List[Dict[str, Any]] = [
        {
            "type": "performance_mode",
            "recommend_economy": True,
            "economy_note": "Economy Mode reduces API token usage during long gaming sessions with minimal latency trade-off.",
            "recommend_local_stt": True,
            "local_stt_note": "Parakeet Local STT (offline CPU) is recommended for English speakers for fast local keybinds at $0.00 STT cost.",
            "include_telemetry": True,
        }
    ]
    special_notes = str(prof.get("special_instructions") or mod.get("special_instructions") or "").strip()
    if special_notes:
        step1_widgets.append({
            "type": "info_note",
            "title": "Special Setup Instructions",
            "body": special_notes,
            "tone": "info",
        })

    sync_tasks: List[Dict[str, Any]] = []
    if mod.get("binds_scanner"):
        sync_tasks.append({
            "id": "sync_keybinds",
            "type": "sync_keybinds",
            "label": "Sync Keybinds",
            "description": "Imports game keybindings from your local configuration files.",
            "optional": False,
        })
    if mod.get("default_pois") or mod.get("local_profile"):
        sync_tasks.append({
            "id": "scan_pois",
            "type": "scan_pois",
            "label": "Scan POIs",
            "description": "Loads notable locations and scans telemetry history for saved POIs.",
            "optional": False,
        })

    steps: List[Dict[str, Any]] = [
        {
            "id": "prereqs",
            "short_label": "Performance",
            "title": "Performance & Audio Setup",
            "description": f"Configure cost-saving and voice speed options for {display_name}.",
            "widgets": step1_widgets,
        }
    ]
    if sync_tasks:
        steps.append({
            "id": "sync",
            "short_label": "Sync Data",
            "title": "Sync Game Data",
            "description": "Pull your local keybinds and points of interest into Soleneth.",
            "widgets": [
                {
                    "type": "sync_checklist",
                    "title": "One-Click Data Sync",
                    "description": "Sync your local game files so Soleneth stays accurate.",
                    "allow_sync_all": True,
                    "tasks": sync_tasks,
                }
            ],
        })
    steps.append({
        "id": "copilot",
        "short_label": "Co-Pilot & Voices",
        "title": "Co-Pilot Personality, Callouts & Voices",
        "description": "Tailor how your co-pilot speaks, chimes in, and alerts you.",
        "widgets": [
            {
                "type": "profile_prefs",
                "include_callsign": True,
                "include_nav_mode": True,
                "include_guidance": True,
                "include_confirmations": True,
                "include_response_length": True,
            },
            {"type": "chitchat", "include_ambient_radio": False},
            {
                "type": "callouts",
                "title": "Live Co-Pilot Callouts",
                "description": "Choose which in-game telemetry callouts your co-pilot speaks aloud.",
            },
            {
                "type": "rosters",
                "include_character_roster": True,
                "carrier_kinds": [],
            },
        ],
    })

    return {
        "title": f"{display_name} Setup Helper",
        "subtitle": f"Quickly configure {display_name} on this PC",
        "auto_open_on_first_install": False,
        "steps": steps,
    }


def _extract_action_bindings_map(
    bindings_dict: Dict[str, Any],
) -> Dict[str, List[Tuple[str, str]]]:
    """
    Maps lower-cased `action_id` -> list of `(normalized_key, device_kind)` tuples,
    covering BOTH primary and secondary binding slots.
    """
    by_action: Dict[str, List[Tuple[str, str]]] = {}
    if not isinstance(bindings_dict, dict):
        return by_action
    for entry in bindings_dict.values():
        if not isinstance(entry, dict):
            continue
        act_id = str(entry.get("action_id") or "").strip().lower()
        if not act_id:
            continue
        bucket = by_action.setdefault(act_id, [])
        pk = str(entry.get("key") or "").strip().lower()
        pd = str(entry.get("device") or "keyboard").strip().lower()
        if pk:
            pair = (pk, pd)
            if pair not in bucket:
                bucket.append(pair)
        sec = entry.get("secondary")
        if isinstance(sec, dict):
            sk = str(sec.get("key") or "").strip().lower()
            sd = str(sec.get("device") or "keyboard").strip().lower()
            if sk:
                spair = (sk, sd)
                if spair not in bucket:
                    bucket.append(spair)
    return by_action


def _format_key_display(key: str) -> str:
    k = str(key or "").strip().lower()
    friendly = {
        "up": "Up Arrow",
        "down": "Down Arrow",
        "left": "Left Arrow",
        "right": "Right Arrow",
        "space": "Space",
        "enter": "Enter",
        "escape": "Esc",
        "pageup": "Page Up",
        "pagedown": "Page Down",
    }
    if k in friendly:
        return friendly[k]
    if k.startswith("gamepad_"):
        return k.replace("gamepad_", "Gamepad ").title()
    return k.upper() if len(k) == 1 else k.title()


def evaluate_keybind_checks(
    profile: Optional[Dict[str, Any]],
    module_data: Optional[Dict[str, Any]],
    check_widgets: List[Dict[str, Any]],
) -> Dict[str, Dict[str, Any]]:
    """
    Evaluates declarative `keybind_check` widgets against the user's live binds file
    (via `scan_declarative_bindings`) with fallback to synced `profile["keybinds"]`.
    """
    prof = profile if isinstance(profile, dict) else {}
    mod = module_data if isinstance(module_data, dict) else {}
    scanner_spec = mod.get("binds_scanner") if isinstance(mod.get("binds_scanner"), dict) else {}

    source = "none"
    scanned: Dict[str, Any] = {}
    binds_dir_exists = False

    if scanner_spec:
        raw_dir = (
            prof.get("bindings_dir")
            or ((prof.get("binds_config") or {}).get("dir") if isinstance(prof.get("binds_config"), dict) else None)
            or scanner_spec.get("dir")
            or ""
        )
        if raw_dir:
            expanded = os.path.expandvars(str(raw_dir))
            binds_dir_exists = os.path.exists(expanded)
        try:
            scanned = scan_declarative_bindings(prof, scanner_spec)
        except Exception as exc:
            logger.debug("[GameSetupHelper] Live binds scan error: %s", exc)
            scanned = {}
        if scanned:
            source = "disk"

    if not scanned and isinstance(prof.get("keybinds"), dict) and prof.get("keybinds"):
        scanned = prof.get("keybinds") or {}
        source = "profile"

    action_map = _extract_action_bindings_map(scanned)
    results: Dict[str, Dict[str, Any]] = {}

    for widget in check_widgets or []:
        if not isinstance(widget, dict) or widget.get("type") != "keybind_check":
            continue
        check_id = str(widget.get("id") or "keybind_check")
        rules = widget.get("rules") if isinstance(widget.get("rules"), list) else []

        rule_results: List[Dict[str, Any]] = []
        for rule in rules:
            action_id = str(rule.get("action_id") or "").strip()
            label = str(rule.get("label") or action_id)
            expected = [str(k).strip().lower() for k in (rule.get("expected_keys") or []) if str(k).strip()]
            conflicts = [str(k).strip().lower() for k in (rule.get("conflict_keys") or []) if str(k).strip()]

            bound_pairs = action_map.get(action_id.lower(), [])
            bound_keys = [k for k, _ in bound_pairs]
            bound_display = ", ".join(_format_key_display(k) for k in bound_keys) if bound_keys else "Unbound"

            has_expected = bool(expected and any(k in bound_keys for k in expected))
            conflict_found = [k for k in bound_keys if k in conflicts]

            if source == "none":
                status = "unbound"
            elif conflict_found and not has_expected:
                status = "conflict"
            elif has_expected:
                status = "ok"
            elif not bound_keys:
                status = "unbound"
            else:
                status = "mismatch"

            rule_results.append({
                "action_id": action_id,
                "label": label,
                "expected_keys": expected,
                "expected_display": " / ".join(_format_key_display(k) for k in expected) if expected else "",
                "conflict_keys": conflicts,
                "bound_keys": bound_keys,
                "bound_display": bound_display,
                "status": status,
            })

        if source == "none":
            overall = "no_binds_file"
        elif rule_results and all(r["status"] == "ok" for r in rule_results):
            overall = "ok"
        elif any(r["status"] == "conflict" for r in rule_results):
            overall = "conflict"
        else:
            overall = "incomplete"

        results[check_id] = {
            "id": check_id,
            "source": source,
            "binds_dir_exists": binds_dir_exists,
            "overall_status": overall,
            "rules": rule_results,
        }

    return results


def _is_launcher_basename(name: str) -> bool:
    base = os.path.basename(str(name or "").strip()).lower()
    if not base:
        return False
    stem = base[:-4] if base.endswith(".exe") else base
    return stem.endswith("launch") or stem.endswith("launcher")


def _extract_expected_and_launcher_exes(
    module_data: Optional[Dict[str, Any]],
    helper_spec: Optional[Dict[str, Any]] = None,
) -> Tuple[List[str], List[str]]:
    mod = module_data if isinstance(module_data, dict) else {}
    expected: List[str] = []
    launchers: List[str] = []

    if isinstance(helper_spec, dict):
        for step in (helper_spec.get("steps") or []):
            for w in (step.get("widgets") or []):
                if isinstance(w, dict) and w.get("type") == "executable_check":
                    for ex in (w.get("expected_executables") or []):
                        sx = str(ex or "").strip()
                        if sx and sx not in expected:
                            expected.append(sx)
                    for lx in (w.get("launcher_executables") or []):
                        sx = str(lx or "").strip()
                        if sx and sx not in launchers:
                            launchers.append(sx)

    for ex in (mod.get("executables") or []):
        sx = str(ex or "").strip()
        if not sx:
            continue
        if _is_launcher_basename(sx):
            if sx not in launchers:
                launchers.append(sx)
        else:
            if sx not in expected:
                expected.append(sx)

    return expected, launchers


def resolve_runtime_from_launcher_dir(
    selected_path: str,
    expected_executables: Optional[List[str]] = None,
) -> Optional[str]:
    """
    Given a launcher executable path (e.g. `.../EDLaunch/EDLaunch.exe`), searches its
    directory tree (depth <= 4) for the actual game runtime executable (e.g. `EliteDangerous64.exe`),
    preferring `odyssey` subdirectories when multiple clients are installed.
    """
    raw = str(selected_path or "").strip()
    if not raw:
        return None
    base_low = os.path.basename(raw).lower()
    targets = [str(x).strip().lower() for x in (expected_executables or []) if str(x).strip()]
    if not targets:
        if base_low == "edlaunch.exe":
            targets = ["elitedangerous64.exe"]
        else:
            return None

    target_set = set(targets)
    start_dir = raw if os.path.isdir(raw) else os.path.dirname(raw)
    if not start_dir or not os.path.isdir(start_dir):
        return None

    search_roots = [start_dir]
    parent_dir = os.path.dirname(start_dir)
    if parent_dir and os.path.isdir(parent_dir) and parent_dir != start_dir:
        # Only peek into sibling `Products` folder under parent to avoid wide disk walks
        sibling_products = os.path.join(parent_dir, "Products")
        if os.path.isdir(sibling_products):
            search_roots.append(sibling_products)

    matches: List[Tuple[int, str]] = []
    for root in search_roots:
        root_depth = root.rstrip("\\/").count(os.sep)
        try:
            for dirpath, dirnames, filenames in os.walk(root):
                cur_depth = dirpath.rstrip("\\/").count(os.sep) - root_depth
                if cur_depth > 4:
                    dirnames[:] = []
                    continue
                for fn in filenames:
                    if fn.lower() in target_set:
                        full = os.path.normpath(os.path.join(dirpath, fn))
                        low_full = full.lower()
                        score = 0
                        if "odyssey" in low_full:
                            score += 10
                        elif "elite-dangerous-64" in low_full:
                            score += 5
                        if "forc-fdev" in low_full or "legacy" in low_full:
                            score -= 5
                        matches.append((score, full))
        except Exception:
            continue

    if not matches:
        return None
    matches.sort(key=lambda pair: (-pair[0], len(pair[1])))
    return matches[0][1]


def _collect_steam_library_dirs() -> List[str]:
    libs: List[str] = []
    candidates = [
        os.path.join(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"), "Steam"),
        os.path.join(os.environ.get("ProgramFiles", r"C:\Program Files"), "Steam"),
    ]
    try:
        import winreg
        for root_key, subkey in (
            (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Valve\Steam"),
            (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Valve\Steam"),
        ):
            try:
                with winreg.OpenKey(root_key, subkey) as k:
                    val, _ = winreg.QueryValueEx(k, "SteamPath")
                    if val:
                        candidates.append(str(val))
            except OSError:
                continue
    except Exception:
        pass

    import re as _re
    for root in candidates:
        norm_r = os.path.normpath(root)
        if not os.path.isdir(norm_r):
            continue
        if norm_r not in libs:
            libs.append(norm_r)
        vdf = os.path.join(norm_r, "steamapps", "libraryfolders.vdf")
        if os.path.isfile(vdf):
            try:
                txt = open(vdf, "r", encoding="utf-8", errors="ignore").read()
                for m in _re.findall(r'"path"\s+"([^"]+)"', txt):
                    lp = os.path.normpath(m.replace("\\\\", "\\"))
                    if os.path.isdir(lp) and lp not in libs:
                        libs.append(lp)
            except Exception:
                continue
    return libs


def auto_detect_game_executable(
    game_id: str,
    profile: Optional[Dict[str, Any]],
    module_data: Optional[Dict[str, Any]],
    helper_spec: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    Auto-detects the actual runtime game executable (e.g. `EliteDangerous64.exe`),
    never returning a launcher like `EDLaunch.exe`.
    Priority:
      1. Live running process matching expected runtime `.exe`
      2. Sibling/Products directory scan starting from saved profile launcher path
      3. Registry / ProgramManager + Steam library folders + common Frontier paths
    """
    prof = profile if isinstance(profile, dict) else {}
    mod = module_data if isinstance(module_data, dict) else {}
    expected_exes, _ = _extract_expected_and_launcher_exes(mod, helper_spec)
    if not expected_exes:
        return {
            "found": False,
            "file_path": "",
            "process_name": "",
            "source": "none",
            "message": "No runtime executable defined for this game module.",
        }
    expected_low = {e.lower() for e in expected_exes}

    # 1. Live running process
    try:
        import psutil
        for proc in psutil.process_iter(["name", "exe"]):
            try:
                pname = str(proc.info.get("name") or "").strip()
                pexe = str(proc.info.get("exe") or "").strip()
                if pname.lower() in expected_low:
                    return {
                        "found": True,
                        "file_path": pexe,
                        "process_name": pname,
                        "source": "running_process",
                        "message": f"Detected running game client: {pname}",
                    }
            except (psutil.NoSuchProcess, psutil.AccessDenied, Exception):
                continue
    except Exception:
        pass

    # 2. Scan from saved profile path / directory (handles EDLaunch\EDLaunch.exe -> Products\...\EliteDangerous64.exe)
    for key in ("executable_path", "executable", "process_name"):
        saved = str(prof.get(key) or "").strip()
        if saved and (os.path.exists(saved) or os.path.isdir(os.path.dirname(saved))):
            resolved = resolve_runtime_from_launcher_dir(saved, expected_exes)
            if resolved and os.path.isfile(resolved):
                return {
                    "found": True,
                    "file_path": resolved,
                    "process_name": os.path.basename(resolved),
                    "source": "launcher_directory",
                    "message": f"Found game client at {resolved}",
                }

    # 3. Steam library folders + common Frontier / Epic locations + ProgramManager deep resolver
    disp_name = str(prof.get("display_name") or mod.get("display_name") or game_id or "").strip()
    common_dirs: List[str] = []
    for lib in _collect_steam_library_dirs():
        for folder_name in filter(None, [disp_name, "Elite Dangerous"]):
            cand_dir = os.path.join(lib, "steamapps", "common", folder_name)
            if os.path.isdir(cand_dir) and cand_dir not in common_dirs:
                common_dirs.append(cand_dir)
    for env_key, rel in (
        ("LOCALAPPDATA", r"Frontier_Developments\Products"),
        ("ProgramFiles(x86)", r"Frontier\EDLaunch\Products"),
        ("ProgramFiles", r"Frontier\EDLaunch\Products"),
        ("ProgramFiles", r"Epic Games\EliteDangerous\Products"),
    ):
        base = os.environ.get(env_key, "")
        if base:
            d = os.path.join(base, rel)
            if os.path.isdir(d) and d not in common_dirs:
                common_dirs.append(d)

    for cdir in common_dirs:
        resolved = resolve_runtime_from_launcher_dir(cdir, expected_exes)
        if resolved and os.path.isfile(resolved):
            return {
                "found": True,
                "file_path": resolved,
                "process_name": os.path.basename(resolved),
                "source": "library_scan",
                "message": f"Found game client at {resolved}",
            }

    try:
        from core.program_manager import ProgramManager
        pm_path = ProgramManager.resolve_program_path(disp_name)
        if pm_path and os.path.exists(pm_path):
            if os.path.basename(pm_path).lower() in expected_low:
                return {
                    "found": True,
                    "file_path": pm_path,
                    "process_name": os.path.basename(pm_path),
                    "source": "registry",
                    "message": f"Found game client at {pm_path}",
                }
            resolved = resolve_runtime_from_launcher_dir(pm_path, expected_exes)
            if resolved and os.path.isfile(resolved):
                return {
                    "found": True,
                    "file_path": resolved,
                    "process_name": os.path.basename(resolved),
                    "source": "registry_launcher_dir",
                    "message": f"Found game client at {resolved}",
                }
    except Exception:
        pass

    return {
        "found": False,
        "file_path": "",
        "process_name": "",
        "source": "not_found",
        "message": (
            f"Could not auto-detect {', '.join(expected_exes)}. "
            "Start the game once and click Auto-Detect again, or use Browse to locate it manually."
        ),
    }


def evaluate_executable_check(
    profile: Optional[Dict[str, Any]],
    module_data: Optional[Dict[str, Any]],
    helper_spec: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Evaluates whether the profile points to the runtime game client or a launcher."""
    prof = profile if isinstance(profile, dict) else {}
    mod = module_data if isinstance(module_data, dict) else {}
    expected_exes, launcher_exes = _extract_expected_and_launcher_exes(mod, helper_spec)
    expected_low = {e.lower() for e in expected_exes}
    launcher_low = {l.lower() for l in launcher_exes}

    current_proc = str(prof.get("process_name") or prof.get("executable") or "").strip()
    current_path = str(prof.get("executable_path") or "").strip()
    current_base = os.path.basename(current_proc or current_path).strip()
    current_low = current_base.lower()

    if not current_base:
        status = "missing"
    elif current_low in launcher_low or _is_launcher_basename(current_base):
        status = "launcher_conflict"
    elif not expected_low or current_low in expected_low:
        status = "ok"
    else:
        status = "mismatch"

    return {
        "status": status,
        "current_process": current_base,
        "current_path": current_path,
        "expected_executables": expected_exes,
        "launcher_executables": launcher_exes,
    }


def build_game_setup_state(
    game_id: str,
    game_mgr: Any,
    module_data: Optional[Dict[str, Any]],
    config: Optional[Dict[str, Any]],
    extension: Any = None,
) -> Dict[str, Any]:
    """Builds the full Setup Helper specification + live status payload for a game."""
    gid = str(game_id or "").strip()
    profiles = (getattr(game_mgr, "data", {}) or {}).get("profiles", {}) if game_mgr is not None else {}
    profile = profiles.get(gid) if isinstance(profiles, dict) and isinstance(profiles.get(gid), dict) else {}
    mod = module_data if isinstance(module_data, dict) else {}
    cfg = config if isinstance(config, dict) else {}

    raw_helper = mod.get("setup_helper")
    sanitized_custom = sanitize_setup_helper(raw_helper) if raw_helper else None
    if sanitized_custom is not None:
        helper_spec = sanitized_custom
        has_custom_helper = True
    else:
        helper_spec = build_default_setup_helper(mod, profile)
        has_custom_helper = False

    display_name = str(profile.get("display_name") or mod.get("display_name") or gid or "Game").strip()
    if not helper_spec.get("title"):
        helper_spec["title"] = f"{display_name} Setup Helper"
    if not helper_spec.get("subtitle"):
        helper_spec["subtitle"] = f"Get {display_name} configured cleanly on this PC"

    completed_map = cfg.get("game_setup_completed") if isinstance(cfg.get("game_setup_completed"), dict) else {}
    setup_completed = bool(completed_map.get(gid, False))
    auto_open_eligible = bool(
        has_custom_helper
        and helper_spec.get("auto_open_on_first_install", True)
        and not setup_completed
    )

    check_widgets = [
        w
        for step in (helper_spec.get("steps") or [])
        for w in (step.get("widgets") or [])
        if isinstance(w, dict) and w.get("type") == "keybind_check"
    ]
    keybind_checks = evaluate_keybind_checks(profile, mod, check_widgets)

    keybinds_map = profile.get("keybinds") if isinstance(profile.get("keybinds"), dict) else {}
    pois_data = profile.get("pois")
    if isinstance(pois_data, dict):
        pois_count = len(pois_data)
    elif isinstance(pois_data, list):
        pois_count = len(pois_data)
    else:
        pois_count = 0

    special_instructions = str(
        profile.get("special_instructions") or mod.get("special_instructions") or ""
    ).strip()

    return {
        "game_id": gid,
        "display_name": display_name,
        "has_custom_helper": has_custom_helper,
        "has_extension": extension is not None,
        "setup_completed": setup_completed,
        "auto_open_eligible": auto_open_eligible,
        "helper": helper_spec,
        "executable_check": evaluate_executable_check(profile, mod, helper_spec),
        "keybind_checks": keybind_checks,
        "keybinds_count": len(keybinds_map),
        "pois_count": pois_count,
        "telemetry_enabled": bool(profile.get("telemetry_enabled", False)),
        "economy_mode": bool(profile.get("economy_mode", False)),
        "local_stt_enabled": profile.get("local_stt_enabled", True) is not False,
        "default_navigation_mode": str(mod.get("navigation_mode") or "").strip(),
        "special_instructions": special_instructions,
    }
