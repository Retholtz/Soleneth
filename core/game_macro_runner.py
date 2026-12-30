"""
core/game_macro_runner.py - State-Conditioned & Composite Visual/Keystroke Macro Execution Engine.

Executes atomic keybinds with precondition checking (idempotency) and multi-step sequences
supporting:
- `press`: key + modifiers, optional `hold_ms`, `repeat`, `interval_ms`
- `trigger_bind`: resolves & triggers a synced profile keybind by phrase/action_id
- `vision_click`: captures screen, locates a UI element via Gemini Vision, and clicks/holds it
- `click`: mouse button click (optional x, y)
- `type` / `paste`: DirectInput typing or clipboard paste (Ctrl+V)
- `wait`: timed delay
"""

import ast
import difflib
import re
import time
import threading
from typing import Dict, Any, Optional, List, Tuple, Callable

from core.logger import get_logger
from core.telemetry.base import BaseTelemetryAdapter
import tools.os_controls as os_controls

logger = get_logger("MacroRunner")

VALID_STEP_ACTIONS = {"press", "trigger_bind", "vision_click", "ui_task", "click", "type", "paste", "wait"}


def normalize_macro_step(step: Any) -> Optional[Dict[str, Any]]:
    """
    Normalizes both canonical step dicts (`{"action": "wait", "delay_ms": 500}`)
    and common LLM shorthand dicts (`{"wait": 500}`, `{"trigger_bind": {"phrase": "left panel"}}`,
    `{"press": "space"}`, `{"vision_click": "Auto Launch"}`).
    """
    if not isinstance(step, dict) or not step:
        return None
    if step.get("action"):
        out = dict(step)
        out["action"] = str(out["action"]).lower().strip()
        return out

    # Shorthand form: single known action key (e.g. {"wait": 500} or {"trigger_bind": {"phrase": "..."}})
    for act in VALID_STEP_ACTIONS:
        if act in step:
            val = step[act]
            out = {k: v for k, v in step.items() if k != act}
            out["action"] = act
            if isinstance(val, dict):
                out.update(val)
            elif act == "wait" and isinstance(val, (int, float)):
                out["delay_ms"] = val
            elif act == "press" and isinstance(val, str):
                out["key"] = val
            elif act == "trigger_bind" and isinstance(val, str):
                out["phrase"] = val
            elif act == "vision_click" and isinstance(val, str):
                out["target"] = val
            elif act == "ui_task" and isinstance(val, str):
                out["goal"] = val
            elif act in ("type", "paste") and isinstance(val, str):
                out["text"] = val
            elif act == "click" and isinstance(val, str):
                out["button"] = val
            return out

    # Infer action from characteristic keys if "action" was omitted
    if "target" in step or "element" in step:
        return {"action": "vision_click", **step}
    if "phrase" in step or "bind" in step:
        return {"action": "trigger_bind", **step}
    if "key" in step:
        return {"action": "press", **step}
    if "text" in step:
        return {"action": "type", **step}
    if "delay_ms" in step and len(step) == 1:
        return {"action": "wait", **step}
    return None


def normalize_and_validate_macro_steps(
    raw_steps: Any,
    profile: Optional[Dict[str, Any]] = None,
) -> Tuple[List[Dict[str, Any]], List[str]]:
    """
    Normalizes a list of macro steps and validates `trigger_bind` references against `profile["keybinds"]`.
    Returns `(normalized_steps, errors)`.
    """
    if not isinstance(raw_steps, list) or not raw_steps:
        return [], ["Macro must include at least one step."]

    normalized: List[Dict[str, Any]] = []
    errors: List[str] = []
    available_binds = list((profile.get("keybinds") or {}).keys()) if isinstance(profile, dict) else []

    for idx, raw_step in enumerate(raw_steps, 1):
        step = normalize_macro_step(raw_step)
        if not step or step.get("action") not in VALID_STEP_ACTIONS:
            errors.append(
                f"Step #{idx} has invalid format ({raw_step!r}). Use one of: {', '.join(sorted(VALID_STEP_ACTIONS))}."
            )
            continue
        act = step["action"]
        if act == "trigger_bind" and isinstance(profile, dict) and available_binds:
            b_phrase = str(step.get("phrase") or step.get("bind") or "").strip()
            if not b_phrase or _resolve_bind_entry(b_phrase, profile) is None:
                suggestions = difflib.get_close_matches(b_phrase.lower(), available_binds, n=4, cutoff=0.35)
                hint = f" Closest synced binds: {suggestions}" if suggestions else ""
                errors.append(f"Step #{idx} references unknown keybind '{b_phrase}'.{hint}")
                continue
        elif act == "press" and not str(step.get("key") or "").strip():
            errors.append(f"Step #{idx} ('press') is missing a 'key' value.")
            continue
        elif act == "vision_click" and not str(step.get("target") or step.get("element") or "").strip():
            errors.append(f"Step #{idx} ('vision_click') is missing a 'target' UI description.")
            continue
        elif act == "ui_task" and not str(step.get("goal") or "").strip():
            errors.append(f"Step #{idx} ('ui_task') is missing a 'goal' description.")
            continue
        normalized.append(step)

    return normalized, errors


def evaluate_condition(condition_str: str, state_flags: Dict[str, Any]) -> bool:
    """
    Safely evaluates simple or compound boolean precondition expressions against `state_flags`
    using a strictly allowlisted AST walker (no eval()).
    Examples:
        "!state.landing_gear_down" -> True if landing_gear_down is False
        "state.docked" -> True if docked is True
        "state.shields_up == false" -> True if shields_up is False
        "state.in_srv or state.on_foot" -> True if either flag is True
        "(state.docked or state.landed) and state.in_main_ship" -> Compound boolean logic
    """
    if not condition_str or not isinstance(condition_str, str):
        return True

    raw = condition_str.strip()
    if not raw:
        return True
    try:
        # Normalize JS/C-style boolean tokens into valid Python boolean syntax (outside !=)
        py_expr = re.sub(r"&&", " and ", raw)
        py_expr = re.sub(r"\|\|", " or ", py_expr)
        py_expr = re.sub(r"!(?!=)", " not ", py_expr)
        py_expr = re.sub(r"\btrue\b", "True", py_expr, flags=re.IGNORECASE)
        py_expr = re.sub(r"\bfalse\b", "False", py_expr, flags=re.IGNORECASE).strip()

        tree = ast.parse(py_expr, mode="eval")

        def _eval_node(node: ast.AST) -> Any:
            if isinstance(node, ast.Expression):
                return bool(_eval_node(node.body))
            if isinstance(node, ast.BoolOp):
                if isinstance(node.op, ast.And):
                    return all(bool(_eval_node(v)) for v in node.values)
                if isinstance(node.op, ast.Or):
                    return any(bool(_eval_node(v)) for v in node.values)
                raise ValueError("Unsupported boolean operator")
            if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
                return not bool(_eval_node(node.operand))
            if isinstance(node, ast.Compare) and len(node.ops) == 1 and len(node.comparators) == 1:
                left = _eval_node(node.left)
                right = _eval_node(node.comparators[0])
                op = node.ops[0]
                if isinstance(op, ast.Eq):
                    return bool(left) == bool(right) if isinstance(right, bool) else left == right
                if isinstance(op, ast.NotEq):
                    return bool(left) != bool(right) if isinstance(right, bool) else left != right
                raise ValueError("Unsupported comparison operator")
            if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == "state":
                return state_flags.get(node.attr, False)
            if isinstance(node, ast.Constant) and isinstance(node.value, (bool, int, float, str)):
                return node.value
            raise ValueError(f"Unsupported AST node: {type(node).__name__}")

        return bool(_eval_node(tree))
    except Exception as e:
        logger.warning(f"Error evaluating condition '{condition_str}': {e}")
        return True


def _extract_profile_npc_names(profile: Dict[str, Any], state_flags: Dict[str, Any]) -> List[str]:
    """
    Game-agnostic helper extracting active NPC / crew names from:
    1. Live telemetry `state_flags.get('crew_name')` (e.g. CrewAssign / companion events), and
    2. Per-game Memory entries in the `NPC / Crew` category (`profile['game_memories']`).
    Returns a deduplicated list of display-cased names and single-word tokens (e.g. 'Stark').
    """
    names: List[str] = []
    seen: set = set()

    def _add(raw_name: str):
        clean = str(raw_name or "").strip().strip(".,!?;:\"'()")
        if not clean or len(clean) < 2 or len(clean) > 40:
            return
        low = clean.lower()
        if low not in seen:
            seen.add(low)
            names.append(clean)
        parts = [p.strip(".,!?;:\"'()") for p in clean.split() if len(p.strip(".,!?;:\"'()")) >= 3]
        for p in parts:
            pl = p.lower()
            if pl not in seen and pl not in ("npc", "crew", "pilot", "hired", "fighter", "companion", "the", "our", "my"):
                seen.add(pl)
                names.append(p)

    crew_val = state_flags.get("crew_name") if isinstance(state_flags, dict) else None
    if isinstance(crew_val, str) and crew_val.strip():
        _add(crew_val)

    mems = profile.get("game_memories") if isinstance(profile, dict) else None
    if isinstance(mems, list):
        for m in mems:
            if not isinstance(m, dict):
                continue
            cat = str(m.get("category") or "").lower()
            fact = str(m.get("fact") or m.get("text") or "").strip()
            if not fact:
                continue
            fact_low = fact.lower()
            is_npc_cat = any(k in cat for k in ("npc", "crew", "companion", "wing", "pilot"))
            is_npc_fact = any(k in fact_low for k in ("hired npc", "npc crew", "fighter pilot", "slf pilot", "crewmate", "crew member"))
            if not is_npc_cat and not is_npc_fact:
                continue
            # Handle "Hired NPC is Ailany Stark" / "Fighter pilot: Ailany Stark"
            m_after = re.search(
                r"(?:hired\s+npc|npc\s+crew|crew\s+pilot|fighter\s+pilot|slf\s+pilot|crewmate|crew\s+member)\s*(?:is|named|:|-|—)\s*([A-Za-z][A-Za-z0-9'\-]+(?:\s+[A-Za-z][A-Za-z0-9'\-]+)?)",
                fact,
                flags=re.IGNORECASE,
            )
            if m_after:
                _add(m_after.group(1))
                continue
            # Extract leading name before delimiter (e.g. "Stark - hired NPC fighter pilot" or "Stark: pilot")
            m_lead = re.match(r"^([A-Za-z][A-Za-z0-9'\-]{1,24}(?:\s+[A-Za-z][A-Za-z0-9'\-]{1,24})?)\s*(?:[-:—(]|\bis\b|\bpilots\b|\bflies\b)", fact)
            if m_lead and m_lead.group(1).lower() not in ("hired npc", "npc crew", "fighter pilot", "crew member"):
                _add(m_lead.group(1))
            elif len(fact.split()) <= 3:
                _add(fact)
            else:
                # Fallback: capitalized proper-noun tokens inside NPC/Crew memory facts
                for tok in re.findall(r"\b[A-Z][a-z]{2,20}\b", fact):
                    if tok.lower() not in ("the", "hired", "crew", "pilot", "fighter", "ship", "npc", "commander", "captain", "member", "active"):
                        _add(tok)
    return names


def _substitute_npc_template(seq_item: Any, npc_name: str) -> Any:
    """Shallow-clones a sequence definition and replaces `{npc_name}` in ack and step goals."""
    if not isinstance(seq_item, dict) or not npc_name:
        return seq_item
    cloned = dict(seq_item)
    if isinstance(cloned.get("ack"), str):
        cloned["ack"] = cloned["ack"].replace("{npc_name}", npc_name)
    if isinstance(cloned.get("condition_skip_ack"), str):
        cloned["condition_skip_ack"] = cloned["condition_skip_ack"].replace("{npc_name}", npc_name)
    if isinstance(cloned.get("description"), str):
        cloned["description"] = cloned["description"].replace("{npc_name}", npc_name)
    steps = cloned.get("steps")
    if isinstance(steps, list):
        new_steps = []
        for st in steps:
            if isinstance(st, dict):
                st_c = dict(st)
                if isinstance(st_c.get("goal"), str):
                    st_c["goal"] = st_c["goal"].replace("{npc_name}", npc_name)
                if isinstance(st_c.get("target"), str):
                    st_c["target"] = st_c["target"].replace("{npc_name}", npc_name)
                new_steps.append(st_c)
            else:
                new_steps.append(st)
        cloned["steps"] = new_steps
    return cloned


def _fuzzy_match_phrase(clean: str, candidates: Dict[str, Any], threshold: float = 0.80) -> Optional[Tuple[str, Any, float]]:
    """
    Game-agnostic phonetic/fuzzy fallback for short cockpit voice commands (<= 6 words).
    Catches minor single-word STT slips (e.g. 'night version' -> 'night vision',
    'engage home shift drive' -> 'engage frame shift drive') without misfiring on
    longer conversational questions.
    """
    if not clean or len(clean) > 48:
        return None
    words = clean.split()
    if len(words) > 6 or len(clean) < 4:
        return None

    best_key = None
    best_val = None
    best_score = 0.0
    for key, val in candidates.items():
        k_low = str(key or "").lower().strip()
        if not k_low or abs(len(k_low) - len(clean)) > max(6, len(k_low) // 2):
            continue
        k_words = k_low.split()
        # Require same or adjacent word count to prevent partial-phrase collisions
        if abs(len(k_words) - len(words)) > 1:
            continue
        score = difflib.SequenceMatcher(None, clean, k_low).ratio()
        if score >= threshold and score > best_score:
            # For multi-word phrases, require at least half the words to align closely (>= 0.65),
            # or an exact word match with a phonetic neighbor (>= 0.55) when overall ratio >= 0.80
            if len(k_words) >= 2:
                aligned = sum(
                    1 for kw in k_words
                    if max((difflib.SequenceMatcher(None, kw, uw).ratio() for uw in words), default=0.0) >= 0.65
                )
                exact_hits = sum(1 for kw in k_words if kw in words)
                near_hits = sum(
                    1 for kw in k_words
                    if max((difflib.SequenceMatcher(None, kw, uw).ratio() for uw in words), default=0.0) >= 0.55
                )
                if aligned < max(1, (len(k_words) + 1) // 2) and not (exact_hits >= 1 and near_hits >= len(k_words)):
                    continue
            best_score = score
            best_key = k_low
            best_val = val
    if best_key is not None:
        return best_key, best_val, best_score
    return None


def _resolve_bind_entry(phrase: str, profile: Dict[str, Any], allow_fuzzy: bool = True) -> Optional[Dict[str, Any]]:
    clean = str(phrase or "").lower().strip()
    if not clean:
        return None
    actions = profile.get("actions", {}) or {}
    keybinds = profile.get("keybinds", {}) or {}
    tp_keybinds = profile.get("third_party_keybinds", {}) or {}

    entry = actions.get(clean) or keybinds.get(clean)
    if entry:
        return entry
    if isinstance(tp_keybinds, dict) and clean in tp_keybinds and isinstance(tp_keybinds[clean], dict):
        return {**tp_keybinds[clean], "_is_third_party": True}

    alias_map: Dict[str, Any] = {}
    combined_items: List[Tuple[str, Any, bool]] = [
        *((k, v, False) for k, v in actions.items()),
        *((k, v, False) for k, v in keybinds.items()),
        *((k, v, True) for k, v in (tp_keybinds.items() if isinstance(tp_keybinds, dict) else ())),
    ]
    for name, item, is_tp in combined_items:
        if not isinstance(item, dict):
            continue
        tagged_item = {**item, "_is_third_party": True} if is_tp else item
        n_low = str(name).lower().strip()
        alias_map[n_low] = tagged_item
        aliases = [str(a).lower().strip() for a in (item.get("aliases") or [])]
        for a in aliases:
            if a:
                alias_map[a] = tagged_item
        act_id = str(item.get("action_id") or "").lower().strip()
        if clean == n_low or clean in aliases or (act_id and clean == act_id):
            return tagged_item
    if not allow_fuzzy:
        return None
    fuzzy = _fuzzy_match_phrase(clean, alias_map, threshold=0.80)
    if fuzzy:
        matched_k, matched_item, score = fuzzy
        logger.info(f"[MACRO FUZZY] Matched '{clean}' -> keybind '{matched_k}' (score={score:.2f})")
        return matched_item
    return None


def _resolve_third_party_focus_policy(profile: Dict[str, Any], action_def: Dict[str, Any]) -> Tuple[bool, str]:
    """
    Returns (keep_game_focused, focus_target) for a 3rd-party keybind entry.
    Defaults to keep_game_focused=True for Global hotkeys or when the linked app has it enabled.
    """
    app_ref = str(action_def.get("app") or "Global").strip()
    if not app_ref or app_ref.lower() == "global":
        return True, ""
    apps = profile.get("companion_apps")
    if isinstance(apps, dict):
        apps_iter = [{"id": k, **(v if isinstance(v, dict) else {})} for k, v in apps.items()]
    elif isinstance(apps, list):
        apps_iter = [a for a in apps if isinstance(a, dict)]
    else:
        apps_iter = []
    ref_low = app_ref.lower()
    for app in apps_iter:
        if (
            str(app.get("id") or "").lower() == ref_low
            or str(app.get("name") or "").lower() == ref_low
            or str(app.get("executable") or "").lower() == ref_low
        ):
            keep_focused = bool(app.get("keep_game_focused", True))
            target = str(app.get("executable") or app.get("name") or app_ref).strip()
            return keep_focused, target
    return True, app_ref


def _format_bind_key_combo(entry: Optional[Dict[str, Any]]) -> Optional[str]:
    if not isinstance(entry, dict):
        return None
    k = str(entry.get("key") or "").strip().lower()
    if not k:
        return None
    mods = [str(m).strip().lower() for m in (entry.get("modifiers") or []) if str(m).strip()]
    return "+".join([*mods, k]) if mods else k


def normalize_ship_autodock_key(raw_name: Any) -> str:
    """Normalizes a ship custom name or localized model label into a stable per-ship key."""
    s = str(raw_name or "").strip().lower()
    if not s or s in ("unknown", "none", "null", "—", "-"):
        return ""
    s = re.sub(r"\s+", " ", s).strip()
    s = re.sub(r"\bmark\s+(i+|iv|v|vi+)\b", r"mk \1", s)
    return s


def resolve_active_ship_autodock_key(state_flags: Optional[Dict[str, Any]]) -> Tuple[str, str]:
    """
    Resolves `(canonical_key, display_label)` for the currently piloted ship from telemetry state.
    Prefers custom `ship_name`, falling back to `ship_display_name` / `ship_type` / `ship`.
    """
    st = state_flags if isinstance(state_flags, dict) else {}
    for field in ("ship_name", "ship_display_name", "ship_type", "ship"):
        raw = str(st.get(field) or "").strip()
        norm = normalize_ship_autodock_key(raw)
        if norm:
            return norm, raw
    return "", ""


_MODULE_SHIP_DISPLAY_CACHE: Dict[str, Dict[str, str]] = {}


def _resolve_module_ship_display_alias(
    profile: Optional[Dict[str, Any]],
    raw_ship_type: Any,
) -> str:
    """Looks up a module's ship_display_name value_map alias for raw internal ship IDs (e.g. mediumsmuggler01 -> Copperhead)."""
    raw_low = str(raw_ship_type or "").strip().lower()
    if not raw_low or not isinstance(profile, dict):
        return ""
    mod_key = str(profile.get("module_id") or profile.get("display_name") or "").strip()
    if not mod_key:
        return ""
    cache_key = mod_key.lower()
    vmap = _MODULE_SHIP_DISPLAY_CACHE.get(cache_key)
    if vmap is None:
        vmap = {}
        try:
            from core.game_modules import get_module_for_game
            mod = get_module_for_game(mod_key, profile=profile) or {}
            tel = mod.get("telemetry") if isinstance(mod, dict) else None
            if isinstance(tel, dict):
                handlers = (tel.get("event_handlers") or []) + (tel.get("event_rules") or [])
                for er in handlers:
                    if not isinstance(er, dict):
                        continue
                    for dr in (er.get("derived_rules") or []):
                        if (
                            isinstance(dr, dict)
                            and dr.get("target_state") == "ship_display_name"
                            and isinstance(dr.get("value_map"), dict)
                        ):
                            for mk, mv in dr["value_map"].items():
                                k_clean = str(mk or "").strip().lower()
                                v_clean = str(mv or "").strip()
                                if k_clean and v_clean:
                                    vmap[k_clean] = v_clean
        except Exception:
            pass
        _MODULE_SHIP_DISPLAY_CACHE[cache_key] = vmap
    return vmap.get(raw_low, "")


def is_ship_autodock_enabled(
    profile: Optional[Dict[str, Any]],
    state_flags: Optional[Dict[str, Any]] = None,
) -> bool:
    """
    Returns True if Zero-Throttle-on-Dock is enabled for the active ship (defaults to True
    unless explicitly disabled in `profile['autodock_ship_overrides']`).
    """
    prof = profile if isinstance(profile, dict) else {}
    overrides = prof.get("autodock_ship_overrides")
    if not isinstance(overrides, dict) or not overrides:
        return True
    st = state_flags if isinstance(state_flags, dict) else {}
    candidates: List[str] = []
    for field in ("ship_name", "ship_display_name", "ship_type", "ship"):
        norm = normalize_ship_autodock_key(st.get(field))
        if norm and norm not in candidates:
            candidates.append(norm)
    for field in ("ship_type", "ship"):
        alias = _resolve_module_ship_display_alias(prof, st.get(field))
        norm_alias = normalize_ship_autodock_key(alias)
        if norm_alias and norm_alias not in candidates:
            candidates.append(norm_alias)
    for key in candidates:
        if key in overrides:
            return bool(overrides[key])
    # Fallback normalized key scan in case stored overrides had un-normalized casing/spacing
    for raw_k, val in overrides.items():
        if normalize_ship_autodock_key(raw_k) in candidates:
            return bool(val)
    return True


def should_zero_throttle_on_dock(
    profile: Optional[Dict[str, Any]],
    state_flags: Optional[Dict[str, Any]] = None,
) -> bool:
    """Returns True only when the active ship has a Docking Computer (`has_autodock`), Silent Running is OFF, and its toggle is ON."""
    st = state_flags if isinstance(state_flags, dict) else {}
    if bool(st.get("silent_running")):
        return False
    if not bool(st.get("has_autodock")):
        return False
    return is_ship_autodock_enabled(profile, st)


def resolve_ui_task_telemetry_config(
    goal: str,
    profile: Optional[Dict[str, Any]],
    telemetry_adapter: Any = None,
    step: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    Resolves telemetry verification/denial checks, cleanup keys, and instant post-keys
    for a `ui_task` from either an explicit sequence step or a matching module/profile sequence.
    """
    prof = profile if isinstance(profile, dict) else {}
    target_step = step if isinstance(step, dict) else None
    if target_step is None and goal and prof:
        clean_goal = str(goal).strip().lower()
        disabled_seqs = {str(x).lower().strip() for x in (prof.get("disabled_module_sequences") or [])}
        merged: Dict[str, Any] = {}
        try:
            from core.game_modules import get_module_for_game
            mod = get_module_for_game(prof.get("module_id") or prof.get("display_name") or "", profile=prof)
            if isinstance(mod, dict) and isinstance(mod.get("sequences"), dict):
                for sk, sv in mod["sequences"].items():
                    if str(sk).lower().strip() not in disabled_seqs:
                        merged[sk] = sv
        except Exception:
            pass
        if isinstance(prof.get("sequences"), dict):
            merged.update(prof["sequences"])

        for seq_name, seq_val in merged.items():
            if not isinstance(seq_val, dict):
                continue
            names = [str(seq_name).lower().strip()] + [str(a).lower().strip() for a in (seq_val.get("aliases") or [])]
            steps_list = seq_val.get("steps") or []
            matched_seq = clean_goal in names
            if not matched_seq:
                for st in steps_list:
                    norm_st = normalize_macro_step(st)
                    if norm_st and norm_st.get("action") == "ui_task" and str(norm_st.get("goal") or "").strip().lower() == clean_goal:
                        target_step = norm_st
                        break
            if matched_seq and target_step is None:
                for st in steps_list:
                    norm_st = normalize_macro_step(st)
                    if norm_st and norm_st.get("action") == "ui_task":
                        target_step = norm_st
                        break
            if target_step is not None:
                break

    out: Dict[str, Any] = {
        "verify_event_check": None,
        "deny_event_check": None,
        "default_cleanup_keys": None,
        "instant_cleanup_before_verify": False,
        "verify_event_wait_ms": 1800,
        "instant_post_keys": None,
        "no_retry_on_failure": False,
        "max_attempts": None,
        "failure_callout": "",
        "deny_callout": "",
    }
    if not isinstance(target_step, dict):
        return out

    def _build_ev_checker(raw_events: Any) -> Optional[Callable[[float], Any]]:
        if not (isinstance(raw_events, (list, tuple, set)) and raw_events and telemetry_adapter is not None):
            return None
        ev_list = [str(e).strip() for e in raw_events if str(e).strip()]
        if not ev_list:
            return None
        if hasattr(telemetry_adapter, "get_event_since"):
            return lambda since_mono, _evs=ev_list: telemetry_adapter.get_event_since(_evs, since_mono)
        if hasattr(telemetry_adapter, "has_event_since"):
            return lambda since_mono, _evs=ev_list: telemetry_adapter.has_event_since(_evs, since_mono)
        return None

    out["verify_event_check"] = _build_ev_checker(target_step.get("verify_on_events"))
    out["deny_event_check"] = _build_ev_checker(target_step.get("deny_on_events"))

    cleanup_keys: Optional[List[str]] = None
    cleanup_bind = str(target_step.get("cleanup_bind") or "").strip()
    if cleanup_bind and prof:
        combo = _format_bind_key_combo(_resolve_bind_entry(cleanup_bind, prof))
        if combo:
            cleanup_keys = [combo]
    if not cleanup_keys and isinstance(target_step.get("cleanup_keys"), list):
        raw_ck = [str(k).strip().lower() for k in target_step["cleanup_keys"] if str(k).strip()]
        if raw_ck:
            cleanup_keys = raw_ck
    out["default_cleanup_keys"] = cleanup_keys

    out["no_retry_on_failure"] = bool(target_step.get("no_retry_on_failure", False))
    try:
        raw_ma = target_step.get("max_attempts")
        out["max_attempts"] = int(raw_ma) if raw_ma is not None else None
    except (TypeError, ValueError):
        out["max_attempts"] = None
    out["failure_callout"] = str(target_step.get("failure_callout") or "").strip()
    out["deny_callout"] = str(target_step.get("deny_callout") or "").strip()

    instant_before = bool(target_step.get("instant_cleanup_before_verify", False))
    out["instant_cleanup_before_verify"] = instant_before
    try:
        out["verify_event_wait_ms"] = max(200, int(target_step.get("verify_wait_ms") or 1800))
    except (TypeError, ValueError):
        out["verify_event_wait_ms"] = 1800

    live_flags: Dict[str, Any] = {}
    if telemetry_adapter is not None:
        try:
            ls = telemetry_adapter.get_live_state() if hasattr(telemetry_adapter, "get_live_state") else {}
            if isinstance(ls, dict):
                live_flags.update(ls)
        except Exception:
            pass
        try:
            tf = telemetry_adapter.get_state_flags() if hasattr(telemetry_adapter, "get_state_flags") else {}
            if isinstance(tf, dict):
                live_flags.update(tf)
        except Exception:
            pass

    if instant_before and "docking" in str(goal or "").lower() and should_zero_throttle_on_dock(prof, live_flags):
        stop_combo = _format_bind_key_combo(_resolve_bind_entry("all stop", prof))
        if stop_combo:
            out["instant_post_keys"] = [stop_combo]

    return out


def resolve_ui_task_telemetry_hooks(
    goal: str,
    profile: Optional[Dict[str, Any]],
    telemetry_adapter: Any = None,
    step: Optional[Dict[str, Any]] = None,
) -> Tuple[Optional[Callable[[float], Optional[str]]], Optional[List[str]]]:
    """
    Backward-compatible helper returning `(verify_str_check, default_cleanup_keys)` for a `ui_task`.
    """
    cfg = resolve_ui_task_telemetry_config(goal, profile, telemetry_adapter=telemetry_adapter, step=step)
    raw_chk = cfg.get("verify_event_check")
    if not callable(raw_chk):
        return None, cfg.get("default_cleanup_keys")

    def _str_chk(since_mono: float) -> Optional[str]:
        res = raw_chk(since_mono)
        if isinstance(res, tuple) and res:
            return res[0]
        return res if isinstance(res, str) else None

    return _str_chk, cfg.get("default_cleanup_keys")


class MacroRunner:
    """Manages state-aware keybind triggering and composite visual/keystroke sequence execution."""

    def __init__(self, game_manager: Any = None):
        self._abort_event = threading.Event()
        self._active_sequence_thread: Optional[threading.Thread] = None
        self._game_manager = game_manager

    def abort_running_sequence(self) -> None:
        """Signals any running macro sequence to abort immediately."""
        self._abort_event.set()
        logger.info("Macro sequence abort signal set.")

    def execute_action(
        self,
        phrase: str,
        profile: Dict[str, Any],
        telemetry_adapter: Optional[BaseTelemetryAdapter] = None,
        vision_client: Any = None,
        model_endpoint: str = "gemini-helium",
    ) -> Dict[str, Any]:
        """
        Executes a spoken macro or action phrase against profile keybinds/sequences.
        Evaluates preconditions using telemetry state flags when available.
        """
        clean_phrase = str(phrase or "").lower().strip().strip(".,!?;:\"'")
        # Merge live telemetry state (e.g. destination_name, fuel_pct) with boolean state_flags
        # so conditions like `state.supercruise and state.destination_name` evaluate accurately!
        state_flags: Dict[str, Any] = {}
        if telemetry_adapter:
            try:
                live_st = telemetry_adapter.get_live_state() if hasattr(telemetry_adapter, "get_live_state") else {}
                if isinstance(live_st, dict):
                    state_flags.update(live_st)
            except Exception:
                pass
            try:
                fl = telemetry_adapter.get_state_flags() if hasattr(telemetry_adapter, "get_state_flags") else {}
                if isinstance(fl, dict):
                    state_flags.update(fl)
            except Exception:
                pass
        state_flags["ship_autodock_enabled"] = is_ship_autodock_enabled(profile, state_flags)

        # Merge module default sequences with user profile sequences (profile wins; respect disabled defaults)
        disabled_seqs = {str(x).lower().strip() for x in (profile.get("disabled_module_sequences") or [])}
        merged_sequences: Dict[str, Any] = {}
        try:
            from core.game_modules import get_module_for_game
            mod = get_module_for_game(profile.get("module_id") or profile.get("display_name") or "", profile=profile)
            if isinstance(mod, dict) and isinstance(mod.get("sequences"), dict):
                for k, v in mod["sequences"].items():
                    if str(k).lower().strip() not in disabled_seqs:
                        merged_sequences[k] = v
        except Exception:
            pass
        if isinstance(profile.get("sequences"), dict):
            merged_sequences.update(profile["sequences"])

        # 1. Check for Context-Aware Composite Sequence match (case-insensitive names & aliases)
        # If multiple sequences share a name/alias (e.g. different vehicle/mode contexts), prefer
        # the first variant whose `condition` is satisfied by current `state_flags`, then an
        # unconditional match, falling back to the first match so `condition_skip_ack` still fires.
        matched_candidates: List[Tuple[str, Any]] = []
        seq_alias_map: Dict[str, Tuple[str, Any]] = {}
        npc_names = _extract_profile_npc_names(profile, state_flags)
        default_npc_display = npc_names[0] if npc_names else "your NPC crew"

        for seq_name, item in merged_sequences.items():
            sname_low = str(seq_name).lower().strip()
            raw_aliases = [str(a).lower().strip() for a in (item.get("aliases") or [])] if isinstance(item, dict) else []
            expanded_aliases: List[Tuple[str, Any]] = []
            for a in raw_aliases:
                if not a:
                    continue
                if "{npc_name}" in a:
                    for n_disp in npc_names:
                        exp = a.replace("{npc_name}", n_disp.lower())
                        expanded_aliases.append((exp, _substitute_npc_template(item, n_disp)))
                else:
                    expanded_aliases.append((a, _substitute_npc_template(item, default_npc_display)))

            item_default = _substitute_npc_template(item, default_npc_display)
            seq_alias_map[sname_low] = (sname_low, item_default)
            if sname_low == clean_phrase:
                matched_candidates.append((sname_low, item_default))
            for exp_alias, exp_item in expanded_aliases:
                seq_alias_map[exp_alias] = (sname_low, exp_item)
                if clean_phrase == exp_alias:
                    matched_candidates.append((sname_low, exp_item))

        # Only fuzzy-match sequences if there is NO exact keybind/alias match
        # (prevents 'engage supercruise' from fuzzy-matching 'engage supercruise assist' over the exact keybind!).
        if not matched_candidates and seq_alias_map and not _resolve_bind_entry(clean_phrase, profile, allow_fuzzy=False):
            fuzzy_seq = _fuzzy_match_phrase(clean_phrase, seq_alias_map, threshold=0.80)
            if fuzzy_seq:
                matched_alias, (sname_low, item), score = fuzzy_seq
                logger.info(f"[MACRO FUZZY] Matched '{clean_phrase}' -> sequence '{sname_low}' via '{matched_alias}' (score={score:.2f})")
                matched_candidates.append((sname_low, item))

        seq_def = None
        seq_matched_name = clean_phrase
        if matched_candidates:
            conditioned_hit = None
            unconditional_hit = None
            for cand_name, cand_item in matched_candidates:
                cond = cand_item.get("condition") if isinstance(cand_item, dict) else None
                if cond:
                    if evaluate_condition(cond, state_flags):
                        conditioned_hit = (cand_name, cand_item)
                        break
                elif unconditional_hit is None:
                    unconditional_hit = (cand_name, cand_item)
            chosen = conditioned_hit or unconditional_hit or matched_candidates[0]
            seq_matched_name, seq_def = chosen
        if seq_def is not None:
            return self._run_sequence(
                seq_matched_name,
                seq_def,
                profile,
                state_flags,
                vision_client=vision_client,
                model_endpoint=model_endpoint,
                telemetry_adapter=telemetry_adapter,
            )

        # 2. Check for Atomic Keybind/Action match (case-insensitive names & aliases)
        action_def = _resolve_bind_entry(clean_phrase, profile)
        if not action_def:
            return {"status": "not_found", "message": f"No action or sequence configured for '{phrase}'."}

        # 3. Check Precondition
        condition = action_def.get("condition")
        if condition:
            is_satisfied = evaluate_condition(condition, state_flags)
            if not is_satisfied:
                skip_ack = action_def.get("condition_skip_ack") or f"Action '{phrase}' skipped (already in target state)."
                logger.info(f"Precondition '{condition}' not met for '{phrase}'. Skipping.")
                return {
                    "status": "condition_skipped",
                    "action": phrase,
                    "condition": condition,
                    "ack": skip_ack,
                    "message": skip_ack
                }

        # 4. Execute Action (Mouse or Keyboard)
        key = str(action_def.get("key", "")).lower().strip()
        modifiers = action_def.get("modifiers", [])
        ack = action_def.get("ack") or action_def.get("description") or f"Executed {phrase}"
        game_title = profile.get("display_name", "")
        is_tp_bind = bool(action_def.get("_is_third_party"))
        keep_game_focused = True
        tp_focus_target = ""
        if is_tp_bind:
            keep_game_focused, tp_focus_target = _resolve_third_party_focus_policy(profile, action_def)
            if not keep_game_focused and tp_focus_target:
                try:
                    os_controls.focus_window(tp_focus_target, auto_launch=False)
                except Exception as exc:
                    logger.debug("[MACRO] 3rd-party focus_window('%s') failed: %s", tp_focus_target, exc)

        mouse_map = {
            "mouse_left": "left",
            "left_click": "left",
            "mouse_right": "right",
            "right_click": "right",
            "mouse_middle": "middle",
            "middle_click": "middle",
        }
        if key in mouse_map:
            os_controls.click_mouse(button=mouse_map[key])
            return {
                "status": "executed",
                "game": game_title,
                "action": action_def.get("description", phrase),
                "type": "mouse",
                "device": "mouse",
                "ack": ack,
                "is_third_party": is_tp_bind,
                "keep_game_focused": keep_game_focused,
                "app": action_def.get("app", "Global") if is_tp_bind else "",
                "message": f"Successfully triggered '{phrase}'."
            }

        # Gamepad bypass to allow GameManager gamepad logic
        if key.startswith("gamepad_") or key.startswith("pad_") or key.startswith("btn_") or key in ("lt", "rt", "left_trigger", "right_trigger", "wheel_up", "wheel_down", "scroll_up", "scroll_down"):
            return {"status": "unhandled_device", "key": key, "action": phrase}

        success = False
        if key:
            if modifiers:
                success = os_controls.send_directinput_combo(modifiers, key)
            else:
                success = os_controls.send_directinput_key(key)

        return {
            "status": "executed" if success else "failed",
            "game": game_title,
            "action": action_def.get("description", phrase),
            "key": key,
            "modifiers": modifiers,
            "ack": ack,
            "type": "keyboard",
            "device": "keyboard",
            "is_third_party": is_tp_bind,
            "keep_game_focused": keep_game_focused,
            "app": action_def.get("app", "Global") if is_tp_bind else "",
            "message": f"Successfully triggered '{phrase}'." if success else f"Failed sending input for '{phrase}'."
        }

    def _execute_single_step(
        self,
        step: Dict[str, Any],
        profile: Dict[str, Any],
        vision_client: Any = None,
        model_endpoint: str = "gemini-helium",
        telemetry_adapter: Any = None,
        seq_ctx: Optional[Dict[str, Any]] = None,
    ) -> Optional[Dict[str, Any]]:
        """Executes a single macro step. Returns an error dict if a guarded step fails & aborts."""
        norm = normalize_macro_step(step)
        if norm is None:
            return None
        step = norm
        action_type = str(step.get("action") or "press").lower().strip()
        delay_ms = float(step.get("delay_ms") if step.get("delay_ms") is not None else 100)

        if action_type == "press":
            k = str(step.get("key") or "").lower().strip()
            mods = step.get("modifiers") or []
            hold_sec = max(0.02, float(step.get("hold_ms") or 80) / 1000.0)
            repeat = max(1, min(50, int(step.get("repeat") or 1)))
            interval_sec = max(0.0, float(step.get("interval_ms") if step.get("interval_ms") is not None else 50) / 1000.0)
            if k:
                for idx in range(repeat):
                    if self._abort_event.is_set():
                        break
                    if mods:
                        sent = os_controls.send_directinput_combo(mods, k, hold_duration=hold_sec)
                    else:
                        sent = os_controls.send_directinput_key(k, duration_sec=hold_sec)
                    if sent is False:
                        return {
                            "status": "failed",
                            "message": f"Failed sending key '{k}' (unknown scancode or input suppressed).",
                        }
                    if idx < repeat - 1 and interval_sec > 0:
                        if self._abort_event.wait(interval_sec):
                            break

        elif action_type == "trigger_bind":
            bind_phrase = str(step.get("phrase") or step.get("bind") or "").strip()
            if seq_ctx and seq_ctx.get("instant_post_keys_ran") and bind_phrase.lower() == "all stop":
                return None
            repeat = max(1, min(50, int(step.get("repeat") or 1)))
            interval_sec = max(0.0, float(step.get("interval_ms") if step.get("interval_ms") is not None else 50) / 1000.0)
            hold_ms_raw = step.get("hold_ms")
            hold_sec = max(0.02, float(hold_ms_raw) / 1000.0) if hold_ms_raw is not None else None
            entry = _resolve_bind_entry(bind_phrase, profile)
            if not entry and step.get("fallback_key"):
                fb_key = str(step.get("fallback_key") or "").lower().strip()
                if fb_key:
                    entry = {"key": fb_key, "modifiers": []}
            if not entry:
                if step.get("abort_if_not_found"):
                    return {"status": "failed", "message": f"Referenced bind '{bind_phrase}' not found in profile."}
            else:
                k = str(entry.get("key") or "").lower().strip()
                mods = entry.get("modifiers") or []
                for idx in range(repeat):
                    if self._abort_event.is_set():
                        break
                    if k:
                        if mods:
                            if hold_sec is not None:
                                sent = os_controls.send_directinput_combo(mods, k, hold_duration=hold_sec)
                            else:
                                sent = os_controls.send_directinput_combo(mods, k)
                        else:
                            if hold_sec is not None:
                                sent = os_controls.send_directinput_key(k, duration_sec=hold_sec)
                            else:
                                sent = os_controls.send_directinput_key(k)
                        if sent is False:
                            return {
                                "status": "failed",
                                "message": f"Failed triggering bind '{bind_phrase}' (key '{k}' unknown or suppressed).",
                            }
                    if idx < repeat - 1 and interval_sec > 0:
                        if self._abort_event.wait(interval_sec):
                            break

        elif action_type == "ui_task":
            goal = str(step.get("goal") or "").strip()
            max_steps = max(1, min(10, int(step.get("max_steps") or 6)))
            pref_input = str(step.get("preferred_input") or "auto").strip().lower()
            abort_failed = bool(step.get("abort_if_not_found", True))
            if not goal:
                if abort_failed:
                    return {"status": "failed", "message": "ui_task step missing 'goal' description."}
            elif not vision_client:
                if abort_failed:
                    return {"status": "failed", "message": f"Vision client unavailable to complete UI task '{goal}'."}
            else:
                from core.game_nav import UniversalGameNavigator
                proc = profile.get("process_name") or profile.get("display_name") or ""
                nav = UniversalGameNavigator(
                    client=vision_client,
                    model_endpoint=model_endpoint,
                    target_process=proc,
                    game_name=profile.get("display_name", ""),
                    keybinds=profile.get("keybinds") or {},
                )
                learned = (profile.get("learned_ui_recipes") or {}).get(goal.lower()) if isinstance(profile.get("learned_ui_recipes"), dict) else None
                tel_cfg = resolve_ui_task_telemetry_config(
                    goal,
                    profile,
                    telemetry_adapter=telemetry_adapter,
                    step=step,
                )
                ui_res = nav.complete_ui_task(
                    goal=goal,
                    max_steps=max_steps,
                    preferred_input=pref_input,
                    learned_recipe=learned,
                    verify_event_check=tel_cfg["verify_event_check"],
                    deny_event_check=tel_cfg["deny_event_check"],
                    default_cleanup_keys=tel_cfg["default_cleanup_keys"],
                    instant_cleanup_before_verify=tel_cfg["instant_cleanup_before_verify"],
                    instant_post_keys=tel_cfg["instant_post_keys"],
                    verify_event_wait_ms=tel_cfg["verify_event_wait_ms"],
                    no_retry_on_failure=bool(tel_cfg.get("no_retry_on_failure")),
                    max_attempts=tel_cfg.get("max_attempts"),
                    failure_callout=tel_cfg.get("failure_callout") or None,
                    deny_callout=tel_cfg.get("deny_callout") or None,
                )
                if seq_ctx is not None and isinstance(ui_res, dict):
                    if ui_res.get("instant_post_keys_ran"):
                        seq_ctx["instant_post_keys_ran"] = True
                    if ui_res.get("status") == "verified_done" and ui_res.get("message"):
                        seq_ctx["ui_task_message"] = ui_res["message"]
                if (
                    isinstance(ui_res, dict)
                    and ui_res.get("status") == "verified_done"
                    and isinstance(ui_res.get("learned_recipe"), dict)
                    and ui_res["learned_recipe"].get("actions")
                    and isinstance(profile, dict)
                ):
                    try:
                        profile.setdefault("learned_ui_recipes", {})[goal.lower()] = ui_res["learned_recipe"]
                        gm = getattr(self, "_game_manager", None)
                        if gm is not None and hasattr(gm, "_save_profiles") and isinstance(getattr(gm, "data", None), dict):
                            profiles = gm.data.get("profiles") or {}
                            target_gid = None
                            for gid, p_obj in profiles.items():
                                if p_obj is profile:
                                    target_gid = gid
                                    break
                            if not target_gid:
                                target_gid = gm.data.get("active_profile")
                            gm._save_profiles(gm.data, target_game_id=target_gid)
                    except Exception as exc:
                        logger.warning("[MACRO] Failed persisting learned UI recipe for '%s': %s", goal, exc)
                if not isinstance(ui_res, dict) or ui_res.get("status") != "verified_done":
                    if abort_failed or (isinstance(ui_res, dict) and ui_res.get("status") == "denied"):
                        err_out = {
                            "status": ui_res.get("status", "failed") if isinstance(ui_res, dict) else "failed",
                            "message": (ui_res.get("message") if isinstance(ui_res, dict) else None) or f"UI task '{goal}' did not complete.",
                        }
                        if isinstance(ui_res, dict) and ui_res.get("deny_reason"):
                            err_out["deny_reason"] = ui_res["deny_reason"]
                        if isinstance(ui_res, dict) and ui_res.get("callout"):
                            err_out["callout"] = ui_res["callout"]
                        elif tel_cfg.get("failure_callout"):
                            err_out["callout"] = tel_cfg["failure_callout"]
                        if (
                            (isinstance(ui_res, dict) and (ui_res.get("do_not_retry") or ui_res.get("status") in ("denied", "unconfirmed")))
                            or bool(tel_cfg.get("no_retry_on_failure"))
                        ):
                            err_out["do_not_retry"] = True
                        return err_out

        elif action_type == "vision_click":
            target = str(step.get("target") or step.get("element") or "").strip()
            btn = str(step.get("button") or "left").lower().strip()
            hold_sec = max(0.04, float(step.get("hold_ms") or 80) / 1000.0)
            abort_missing = bool(step.get("abort_if_not_found", True))
            if not target:
                if abort_missing:
                    return {"status": "failed", "message": "vision_click step missing 'target' description."}
            elif not vision_client:
                if abort_missing:
                    return {"status": "failed", "message": f"Vision client unavailable to locate '{target}' on screen."}
            else:
                from core.game_nav import UniversalGameNavigator, resolve_preferred_game_process
                proc = resolve_preferred_game_process(profile)
                nav = UniversalGameNavigator(
                    client=vision_client,
                    model_endpoint=model_endpoint,
                    target_process=proc,
                    game_name=profile.get("display_name", ""),
                )
                if proc:
                    nav._focus_game_window_safe(proc, wait_sec=0.12)
                pt = nav.locate_ui_element_point(target)
                if not pt:
                    if abort_missing:
                        return {
                            "status": "element_not_found",
                            "message": f"Could not find UI element '{target}' on screen.",
                        }
                else:
                    inside, win_rect = nav._is_point_inside_game_window(pt[0], pt[1], proc)
                    if not inside:
                        logger.warning(
                            "[MACRO] Refused out-of-bounds vision_click (%d, %d) outside game window %s",
                            pt[0],
                            pt[1],
                            win_rect,
                        )
                        return {
                            "status": "click_out_of_bounds",
                            "message": f"Refused click for '{target}' outside game window bounds ({pt[0]}, {pt[1]}).",
                        }
                    os_controls.move_mouse_absolute(pt[0], pt[1])
                    if hasattr(os_controls, "nudge_mouse_relative"):
                        os_controls.nudge_mouse_relative(1, 0)
                    time.sleep(0.18)
                    os_controls.click_mouse_button(btn, hold_duration=hold_sec)

        elif action_type == "type":
            txt = str(step.get("text") or "")
            if txt:
                os_controls.send_directinput_string(txt)

        elif action_type == "paste":
            txt = str(step.get("text") or "")
            if txt:
                try:
                    from tools.clipboard import set_clipboard_text
                    if set_clipboard_text(txt):
                        os_controls.send_directinput_combo(["ctrl"], "v", hold_duration=0.06)
                    else:
                        os_controls.send_directinput_string(txt)
                except Exception:
                    os_controls.send_directinput_string(txt)

        elif action_type == "click":
            btn = str(step.get("button") or "left").lower().strip()
            if step.get("x") is not None and step.get("y") is not None:
                os_controls.move_mouse_absolute(int(step["x"]), int(step["y"]))
                time.sleep(0.08)
            hold_sec = max(0.04, float(step.get("hold_ms") or 80) / 1000.0)
            os_controls.click_mouse_button(btn, hold_duration=hold_sec)

        elif action_type == "wait":
            pass

        if delay_ms and delay_ms > 0:
            self._abort_event.wait(delay_ms / 1000.0)
        return None

    def _run_sequence(
        self,
        name: str,
        seq_def: Any,
        profile: Dict[str, Any],
        state_flags: Dict[str, Any],
        vision_client: Any = None,
        model_endpoint: str = "gemini-helium",
        telemetry_adapter: Any = None,
    ) -> Dict[str, Any]:
        """Runs a multi-step macro sequence with timing, vision verification, and abort safety."""
        if isinstance(seq_def, dict):
            cond_checks = seq_def.get("condition_checks")
            if isinstance(cond_checks, list):
                for chk in cond_checks:
                    if not isinstance(chk, dict):
                        continue
                    chk_expr = str(chk.get("when") or "").strip()
                    if chk_expr and evaluate_condition(chk_expr, state_flags):
                        chk_reason = str(chk.get("reason") or chk.get("message") or "").strip()
                        use_llm = bool(chk.get("llm_commentary") or seq_def.get("llm_commentary_on_skip"))
                        if use_llm:
                            reason_out = chk_reason or f"Sequence '{name}' blocked by ship state."
                            return {
                                "status": "condition_skipped",
                                "action": name,
                                "reason": reason_out,
                                "ack": "",
                                "message": f"Action '{name}' blocked: {reason_out}. Respond briefly in character without retrying.",
                                "llm_commentary": True,
                            }
                        chk_msg = str(chk.get("message") or seq_def.get("condition_skip_ack") or f"Sequence '{name}' skipped.").strip()
                        return {"status": "condition_skipped", "action": name, "ack": chk_msg, "message": chk_msg}
            condition = seq_def.get("condition")
            if condition and not evaluate_condition(condition, state_flags):
                skip_ack = seq_def.get("condition_skip_ack") or f"Sequence '{name}' skipped (condition not met)."
                return {"status": "condition_skipped", "action": name, "ack": skip_ack, "message": skip_ack}
            steps = seq_def.get("steps", [])
            ack = seq_def.get("ack", f"Executing sequence {name}.")
            explicit_sync = seq_def.get("sync")
            temp_guard = seq_def.get("temporary_flag_guard") if isinstance(seq_def.get("temporary_flag_guard"), dict) else None
        elif isinstance(seq_def, list):
            steps = seq_def
            ack = f"Executing sequence {name}."
            explicit_sync = None
            temp_guard = None
        else:
            return {"status": "error", "message": "Invalid sequence format."}

        guard_flag_name = str(temp_guard.get("flag") or "").strip() if temp_guard else ""
        guard_toggle_action = str(temp_guard.get("toggle_action") or "").strip() if temp_guard else ""
        guard_settle_sec = max(0.0, float(temp_guard.get("settle_sec") if temp_guard and temp_guard.get("settle_sec") is not None else 0.8))
        need_temp_toggle = False
        if guard_flag_name and guard_toggle_action and _resolve_bind_entry(guard_toggle_action, profile) is not None:
            cur_flag_val = False
            if isinstance(state_flags, dict) and guard_flag_name in state_flags:
                cur_flag_val = bool(state_flags.get(guard_flag_name))
            elif telemetry_adapter is not None:
                try:
                    tf = telemetry_adapter.get_state_flags() if hasattr(telemetry_adapter, "get_state_flags") else {}
                    if isinstance(tf, dict) and guard_flag_name in tf:
                        cur_flag_val = bool(tf.get(guard_flag_name))
                    else:
                        ls = telemetry_adapter.get_live_state() if hasattr(telemetry_adapter, "get_live_state") else {}
                        if isinstance(ls, dict):
                            cur_flag_val = bool(ls.get(guard_flag_name))
                except Exception:
                    cur_flag_val = False
            need_temp_toggle = not cur_flag_val

        def _fire_guard_toggle() -> Optional[Dict[str, Any]]:
            return self._execute_single_step(
                {"action": "trigger_bind", "phrase": guard_toggle_action, "delay_ms": 0},
                profile,
                vision_client=vision_client,
                model_endpoint=model_endpoint,
                telemetry_adapter=telemetry_adapter,
            )

        has_vision_step = any(
            isinstance(s, dict) and str(s.get("action") or "").lower().strip() == "vision_click"
            for s in steps
        )
        run_sync = bool(explicit_sync) if explicit_sync is not None else has_vision_step

        # Abort and cleanly join any prior running sequence so keypresses never interleave
        prev_thread = self._active_sequence_thread
        if prev_thread is not None and prev_thread.is_alive():
            self._abort_event.set()
            prev_thread.join(timeout=0.5)

        self._abort_event.clear()

        def _get_current_flags() -> Dict[str, Any]:
            cur = dict(state_flags) if isinstance(state_flags, dict) else {}
            if telemetry_adapter is not None:
                try:
                    ls = telemetry_adapter.get_live_state() if hasattr(telemetry_adapter, "get_live_state") else {}
                    if isinstance(ls, dict):
                        cur.update(ls)
                except Exception:
                    pass
                try:
                    tf = telemetry_adapter.get_state_flags() if hasattr(telemetry_adapter, "get_state_flags") else {}
                    if isinstance(tf, dict):
                        cur.update(tf)
                except Exception:
                    pass
            return cur

        def _wait_for_step_condition(step: Dict[str, Any]) -> None:
            wait_cond = str(step.get("wait_until_condition") or "").strip()
            if not wait_cond or telemetry_adapter is None:
                return
            try:
                timeout_sec = max(0.2, float(step.get("wait_timeout_ms") or 2500) / 1000.0)
            except (TypeError, ValueError):
                timeout_sec = 2.5
            deadline = time.monotonic() + timeout_sec
            while not self._abort_event.is_set():
                if evaluate_condition(wait_cond, _get_current_flags()):
                    break
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                if self._abort_event.wait(min(0.1, remaining)):
                    break

        if run_sync:
            seq_ctx: Dict[str, Any] = {}
            toggled_on = False
            try:
                if need_temp_toggle:
                    g_err = _fire_guard_toggle()
                    if g_err is not None:
                        return {
                            "status": g_err.get("status", "failed"),
                            "action": name,
                            "message": g_err.get("message", f"Sequence '{name}' guard toggle failed."),
                        }
                    toggled_on = True
                    if guard_settle_sec > 0 and self._abort_event.wait(guard_settle_sec):
                        return {"status": "aborted", "action": name, "message": f"Sequence '{name}' aborted."}
                for step in steps:
                    if self._abort_event.is_set():
                        return {"status": "aborted", "action": name, "message": f"Sequence '{name}' aborted."}
                    if not isinstance(step, dict):
                        continue
                    req_flag = step.get("if_profile_flag")
                    if req_flag and not bool(profile.get(str(req_flag))):
                        continue
                    if_cond = str(step.get("if_condition") or "").strip()
                    if if_cond and not evaluate_condition(if_cond, _get_current_flags()):
                        continue
                    err = self._execute_single_step(
                        step,
                        profile,
                        vision_client=vision_client,
                        model_endpoint=model_endpoint,
                        telemetry_adapter=telemetry_adapter,
                        seq_ctx=seq_ctx,
                    )
                    if err is not None:
                        err_res = {
                            "status": err.get("status", "failed"),
                            "action": name,
                            "message": err.get("message", f"Sequence '{name}' failed."),
                        }
                        if err.get("deny_reason"):
                            err_res["deny_reason"] = err["deny_reason"]
                        if err.get("callout"):
                            err_res["callout"] = err["callout"]
                        if err.get("do_not_retry"):
                            err_res["do_not_retry"] = True
                        return err_res
                    _wait_for_step_condition(step)
            finally:
                if toggled_on:
                    _fire_guard_toggle()
            return {
                "status": "executed",
                "action": name,
                "step_count": len(steps),
                "ack": ack,
                "message": seq_ctx.get("ui_task_message") or f"Sequence '{name}' completed ({len(steps)} steps).",
            }

        def step_worker():
            toggled_on = False
            try:
                if need_temp_toggle:
                    g_err = _fire_guard_toggle()
                    if g_err is not None:
                        logger.warning(f"Sequence '{name}' guard toggle failed: {g_err.get('message')}")
                        return
                    toggled_on = True
                    if guard_settle_sec > 0 and self._abort_event.wait(guard_settle_sec):
                        logger.info(f"Sequence '{name}' aborted during guard settle.")
                        return
                for step in steps:
                    if self._abort_event.is_set():
                        logger.info(f"Sequence '{name}' aborted by user.")
                        break
                    if not isinstance(step, dict):
                        continue
                    req_flag = step.get("if_profile_flag")
                    if req_flag and not bool(profile.get(str(req_flag))):
                        continue
                    if_cond = str(step.get("if_condition") or "").strip()
                    if if_cond and not evaluate_condition(if_cond, _get_current_flags()):
                        continue
                    err = self._execute_single_step(
                        step,
                        profile,
                        vision_client=vision_client,
                        model_endpoint=model_endpoint,
                        telemetry_adapter=telemetry_adapter,
                    )
                    if err is not None:
                        logger.warning(f"Sequence '{name}' stopped on step error: {err.get('message')}")
                        break
                    _wait_for_step_condition(step)
            finally:
                if toggled_on:
                    _fire_guard_toggle()

        thread = threading.Thread(target=step_worker, daemon=True, name=f"SeqRunner_{name}")
        thread.start()
        self._active_sequence_thread = thread

        return {
            "status": "executed",
            "action": name,
            "step_count": len(steps),
            "ack": ack,
            "message": f"Sequence '{name}' started ({len(steps)} steps)."
        }
