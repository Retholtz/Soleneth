"""
Soleneth - Shared Vision Snapshot & Keybind Extraction Pipeline
Captures a desktop/game/3rd-party window and uses Gemini Vision to extract
structured DirectInput keybind rows for review and smart-merge import.
"""

from __future__ import annotations

import json
import re
import sys
import time
from typing import Any, Dict, List, Optional, Tuple

from core.logger import get_logger

logger = get_logger("VisionKeybinds")

if sys.platform == "win32":
    import win32gui
    import win32process
else:
    win32gui = None
    win32process = None

try:
    import psutil
except ImportError:
    psutil = None


_CANONICAL_MODIFIER_ORDER = ["Ctrl", "Shift", "Alt", "Win"]

_MODIFIER_ALIASES: Dict[str, str] = {
    "ctrl": "Ctrl",
    "control": "Ctrl",
    "lctrl": "Ctrl",
    "rctrl": "Ctrl",
    "l-ctrl": "Ctrl",
    "r-ctrl": "Ctrl",
    "left ctrl": "Ctrl",
    "right ctrl": "Ctrl",
    "left_ctrl": "Ctrl",
    "right_ctrl": "Ctrl",
    "leftcontrol": "Ctrl",
    "rightcontrol": "Ctrl",
    "left control": "Ctrl",
    "right control": "Ctrl",
    "shift": "Shift",
    "lshift": "Shift",
    "rshift": "Shift",
    "l-shift": "Shift",
    "r-shift": "Shift",
    "left shift": "Shift",
    "right shift": "Shift",
    "left_shift": "Shift",
    "right_shift": "Shift",
    "leftshift": "Shift",
    "rightshift": "Shift",
    "alt": "Alt",
    "lalt": "Alt",
    "ralt": "Alt",
    "l-alt": "Alt",
    "r-alt": "Alt",
    "left alt": "Alt",
    "right alt": "Alt",
    "left_alt": "Alt",
    "right_alt": "Alt",
    "leftalt": "Alt",
    "rightalt": "Alt",
    "win": "Win",
    "lwin": "Win",
    "rwin": "Win",
    "windows": "Win",
    "super": "Win",
    "meta": "Win",
    "cmd": "Win",
}

_KEY_ALIASES: Dict[str, str] = {
    "esc": "Escape",
    "escape": "Escape",
    "ret": "Enter",
    "return": "Enter",
    "enter": "Enter",
    "space": "Space",
    "spacebar": "Space",
    "space bar": "Space",
    "bksp": "Backspace",
    "backspace": "Backspace",
    "back space": "Backspace",
    "tab": "Tab",
    "caps": "CapsLock",
    "capslock": "CapsLock",
    "caps lock": "CapsLock",
    "del": "Delete",
    "delete": "Delete",
    "ins": "Insert",
    "insert": "Insert",
    "home": "Home",
    "end": "End",
    "pgup": "PageUp",
    "pageup": "PageUp",
    "page up": "PageUp",
    "page_up": "PageUp",
    "pgdn": "PageDown",
    "pgdown": "PageDown",
    "pagedown": "PageDown",
    "page down": "PageDown",
    "page_down": "PageDown",
    "up": "Up",
    "uparrow": "Up",
    "up arrow": "Up",
    "arrow up": "Up",
    "down": "Down",
    "downarrow": "Down",
    "down arrow": "Down",
    "arrow down": "Down",
    "left": "Left",
    "leftarrow": "Left",
    "left arrow": "Left",
    "arrow left": "Left",
    "right": "Right",
    "rightarrow": "Right",
    "right arrow": "Right",
    "arrow right": "Right",
    "numlock": "NumLock",
    "num lock": "NumLock",
    "num+": "NumpadAdd",
    "num +": "NumpadAdd",
    "numpad+": "NumpadAdd",
    "numpad +": "NumpadAdd",
    "numpad add": "NumpadAdd",
    "numpad_add": "NumpadAdd",
    "numpadadd": "NumpadAdd",
    "num add": "NumpadAdd",
    "numplus": "NumpadAdd",
    "numpad plus": "NumpadAdd",
    "num-": "NumpadSubtract",
    "num -": "NumpadSubtract",
    "numpad-": "NumpadSubtract",
    "numpad -": "NumpadSubtract",
    "numpad subtract": "NumpadSubtract",
    "numpad_subtract": "NumpadSubtract",
    "numpadsubtract": "NumpadSubtract",
    "num minus": "NumpadSubtract",
    "numpad minus": "NumpadSubtract",
    "num*": "NumpadMultiply",
    "num *": "NumpadMultiply",
    "numpad*": "NumpadMultiply",
    "numpad *": "NumpadMultiply",
    "numpad multiply": "NumpadMultiply",
    "numpad_multiply": "NumpadMultiply",
    "numpadmultiply": "NumpadMultiply",
    "num/": "NumpadDivide",
    "num /": "NumpadDivide",
    "numpad/": "NumpadDivide",
    "numpad /": "NumpadDivide",
    "numpad divide": "NumpadDivide",
    "numpad_divide": "NumpadDivide",
    "numpaddivide": "NumpadDivide",
    "num.": "NumpadDecimal",
    "num .": "NumpadDecimal",
    "numpad.": "NumpadDecimal",
    "numpad .": "NumpadDecimal",
    "numpad decimal": "NumpadDecimal",
    "numpad_decimal": "NumpadDecimal",
    "numpaddecimal": "NumpadDecimal",
    "numpad del": "NumpadDecimal",
    "num enter": "NumpadEnter",
    "numpad enter": "NumpadEnter",
    "numpad_enter": "NumpadEnter",
    "numpadenter": "NumpadEnter",
    "minus": "-",
    "equals": "=",
    "equal": "=",
    "semicolon": ";",
    "apostrophe": "'",
    "quote": "'",
    "grave": "`",
    "tilde": "`",
    "backslash": "\\",
    "comma": ",",
    "period": ".",
    "slash": "/",
    "leftbracket": "[",
    "rightbracket": "]",
    "mouse_left": "mouse_left",
    "left click": "mouse_left",
    "left_click": "mouse_left",
    "lmb": "mouse_left",
    "mouse_right": "mouse_right",
    "right click": "mouse_right",
    "right_click": "mouse_right",
    "rmb": "mouse_right",
    "mouse_middle": "mouse_middle",
    "middle click": "mouse_middle",
    "middle_click": "mouse_middle",
    "mmb": "mouse_middle",
    "wheel_up": "wheel_up",
    "scroll_up": "wheel_up",
    "wheel_down": "wheel_down",
    "scroll_down": "wheel_down",
}


def normalize_modifier(raw: Any) -> Optional[str]:
    """Normalizes a single modifier token to canonical form ('Ctrl', 'Shift', 'Alt', 'Win') or None."""
    if raw is None:
        return None
    s = re.sub(r"\s+", " ", str(raw).strip()).lower()
    if not s or s in ("none", "null", "n/a", "-"):
        return None
    if s in _MODIFIER_ALIASES:
        return _MODIFIER_ALIASES[s]
    collapsed = s.replace("-", " ").replace("_", " ")
    return _MODIFIER_ALIASES.get(collapsed)


def normalize_key_name(raw: Any) -> str:
    """Normalizes OCR/human key labels into Soleneth's DirectInput key vocabulary."""
    s = re.sub(r"\s+", " ", str(raw or "").strip())
    if not s:
        return ""
    low = s.lower()
    if low in ("none", "null", "n/a", "unbound"):
        return ""

    # Check if standalone key is actually a modifier label (e.g., L-Shift)
    mod = normalize_modifier(s)
    if mod:
        return mod

    if low in _KEY_ALIASES:
        return _KEY_ALIASES[low]

    # Numpad digits: "Num 1", "Numpad 1", "Num1", "Numpad_1", "KP_1", "Keypad 1"
    m_num = re.match(r"^(?:num(?:pad)?|kp|keypad)[\s_\-]*([0-9])$", low)
    if m_num:
        return f"Numpad{m_num.group(1)}"

    # Function keys F1-F24
    m_fn = re.match(r"^f([1-9]|1[0-9]|2[0-4])$", low)
    if m_fn:
        return f"F{m_fn.group(1)}"

    # Single character (A-Z, 0-9, punctuation)
    if len(s) == 1:
        return s.upper() if s.isalpha() else s

    # Fallback: preserve clean stripped token
    return s


def _split_combo_tokens(raw_expr: str) -> List[str]:
    """Splits a combo expression on '+' while preserving literal '+' or 'Numpad +'."""
    expr = str(raw_expr or "").strip()
    if not expr:
        return []
    if expr in ("+", "++"):
        return ["+"]
    # Replace trailing '++' (e.g. 'Ctrl++') or '+ +' before splitting
    placeholder = "__LITERAL_PLUS__"
    expr_safe = re.sub(r"\+\s*\+$", f"+{placeholder}", expr)
    expr_safe = re.sub(r"(?i)(num(?:pad)?)\s*\+", lambda m: f"{m.group(1)}{placeholder}", expr_safe)
    parts = [p.strip().replace(placeholder, "+") for p in expr_safe.split("+")]
    return [p for p in parts if p]


def parse_key_combo(raw_key: Any, raw_modifiers: Any = None) -> Tuple[List[str], str]:
    """
    Parses and normalizes a key + optional modifiers (either pre-split or combined
    like 'Ctrl + F1' or 'L-Shift + Num 1') into (canonical_modifiers, canonical_key).
    """
    mods_found: List[str] = []

    def _add_mod(m_str: Optional[str]) -> None:
        if m_str and m_str not in mods_found:
            mods_found.append(m_str)

    # 1. Parse explicit modifiers argument
    if isinstance(raw_modifiers, str):
        for tok in re.split(r"[,+]", raw_modifiers):
            _add_mod(normalize_modifier(tok))
    elif isinstance(raw_modifiers, (list, tuple)):
        for item in raw_modifiers:
            _add_mod(normalize_modifier(item))

    # 2. Parse raw_key (may contain inline modifiers like "Ctrl + F1")
    key_str = str(raw_key or "").strip()
    tokens = _split_combo_tokens(key_str)
    primary_token = ""

    if len(tokens) > 1:
        for tok in tokens[:-1]:
            mod = normalize_modifier(tok)
            if mod:
                _add_mod(mod)
        primary_token = tokens[-1]
    elif len(tokens) == 1:
        primary_token = tokens[0]

    norm_key = normalize_key_name(primary_token)

    ordered_mods = [m for m in _CANONICAL_MODIFIER_ORDER if m in mods_found]
    return ordered_mods, norm_key


def parse_vision_keybinds_json(raw_text: Any) -> List[Dict[str, Any]]:
    """
    Safely parses Gemini Vision JSON output into normalized keybind rows.
    Handles markdown fences, wrapper dicts, combined key strings, and malformed JSON gracefully.
    """
    if raw_text is None:
        return []
    if isinstance(raw_text, (list, dict)):
        parsed_obj = raw_text
    else:
        txt = str(raw_text).strip()
        if not txt:
            return []
        if txt.startswith("```"):
            txt = re.sub(r"^```(?:json)?\s*", "", txt, flags=re.IGNORECASE)
            txt = re.sub(r"\s*```$", "", txt)
            txt = txt.strip()
        parsed_obj = None
        try:
            parsed_obj = json.loads(txt)
        except Exception:
            # Attempt extracting first JSON array or object substring
            m_arr = re.search(r"\[[\s\S]*\]", txt)
            if m_arr:
                try:
                    parsed_obj = json.loads(m_arr.group(0))
                except Exception:
                    parsed_obj = None
            if parsed_obj is None:
                m_obj = re.search(r"\{[\s\S]*\}", txt)
                if m_obj:
                    try:
                        parsed_obj = json.loads(m_obj.group(0))
                    except Exception:
                        parsed_obj = None

    if isinstance(parsed_obj, dict):
        for candidate_key in ("keybinds", "bindings", "controls", "items", "rows"):
            if isinstance(parsed_obj.get(candidate_key), list):
                parsed_obj = parsed_obj[candidate_key]
                break

    if not isinstance(parsed_obj, list):
        return []

    rows: List[Dict[str, Any]] = []
    seen_phrases = set()
    for item in parsed_obj:
        if not isinstance(item, dict):
            continue
        raw_phrase = (
            item.get("voice_phrase")
            or item.get("phrase")
            or item.get("action")
            or item.get("name")
            or ""
        )
        voice_phrase = re.sub(r"\s+", " ", str(raw_phrase).strip()).lower()
        raw_key = item.get("key") or item.get("hotkey") or item.get("binding") or ""
        raw_mods = item.get("modifiers") if "modifiers" in item else item.get("mods")
        mods, norm_key = parse_key_combo(raw_key, raw_mods)
        if not voice_phrase or not norm_key:
            continue
        if voice_phrase in seen_phrases:
            continue
        seen_phrases.add(voice_phrase)
        desc = str(item.get("description") or item.get("action_description") or voice_phrase.title()).strip()
        rows.append(
            {
                "voice_phrase": voice_phrase,
                "modifiers": mods,
                "key": norm_key,
                "description": desc,
            }
        )
    return rows


def format_combo_label(modifiers: Any, key: Any) -> str:
    """Formats a key combo for UI diff badges (e.g., 'Ctrl + F1' or 'Tab')."""
    mods, norm_key = parse_key_combo(key, modifiers)
    if not norm_key:
        return ""
    if mods:
        return " + ".join([*mods, norm_key])
    return norm_key


def _combo_signature(modifiers: Any, key: Any) -> Tuple[Tuple[str, ...], str]:
    mods, norm_key = parse_key_combo(key, modifiers)
    return (tuple(sorted(m.lower() for m in mods)), norm_key.lower())


def classify_vision_keybinds(
    extracted: List[Dict[str, Any]],
    existing_keybinds: Optional[Dict[str, Dict[str, Any]]],
) -> List[Dict[str, Any]]:
    """
    Classifies extracted rows against existing keybinds using Smart Merge semantics:
      - Exact Match (same action/phrase and same key combo): merge_status='synced', checked_default=False
      - Remapped Binding (same action/phrase, different key combo): merge_status='remapped', checked_default=True, diff_label='I → Tab'
      - New Binding: merge_status='new', checked_default=True
    """
    existing = existing_keybinds if isinstance(existing_keybinds, dict) else {}

    by_phrase: Dict[str, Tuple[str, Dict[str, Any]]] = {}
    by_desc: Dict[str, Tuple[str, Dict[str, Any]]] = {}
    for ph, entry in existing.items():
        if not isinstance(entry, dict):
            continue
        ph_norm = re.sub(r"\s+", " ", str(ph).strip()).lower()
        if ph_norm:
            by_phrase[ph_norm] = (str(ph), entry)
        desc_norm = re.sub(r"\s+", " ", str(entry.get("description") or "").strip()).lower()
        if desc_norm and desc_norm not in by_desc:
            by_desc[desc_norm] = (str(ph), entry)

    classified: List[Dict[str, Any]] = []
    for row in extracted or []:
        if not isinstance(row, dict):
            continue
        mods, norm_key = parse_key_combo(row.get("key", ""), row.get("modifiers"))
        phrase = re.sub(r"\s+", " ", str(row.get("voice_phrase") or "").strip()).lower()
        desc = str(row.get("description") or phrase.title()).strip()
        desc_norm = re.sub(r"\s+", " ", desc).lower()
        if not phrase or not norm_key:
            continue

        match = by_phrase.get(phrase) or (by_desc.get(desc_norm) if desc_norm else None)
        new_sig = _combo_signature(mods, norm_key)
        new_label = format_combo_label(mods, norm_key)

        if match is not None:
            existing_phrase, existing_entry = match
            old_sig = _combo_signature(existing_entry.get("modifiers"), existing_entry.get("key", ""))
            old_label = format_combo_label(existing_entry.get("modifiers"), existing_entry.get("key", ""))
            if new_sig == old_sig:
                merge_status = "synced"
                checked_default = False
                diff_label = ""
            else:
                merge_status = "remapped"
                checked_default = True
                diff_label = f"{old_label} → {new_label}" if old_label else new_label
        else:
            existing_phrase = ""
            old_label = ""
            merge_status = "new"
            checked_default = True
            diff_label = ""

        classified.append(
            {
                "voice_phrase": phrase,
                "modifiers": mods,
                "key": norm_key,
                "description": desc,
                "merge_status": merge_status,
                "checked_default": checked_default,
                "existing_phrase": existing_phrase,
                "old_combo": old_label,
                "new_combo": new_label,
                "diff_label": diff_label,
            }
        )
    return classified


def list_visible_windows(exclude_titles: Tuple[str, ...] = ("Soleneth",)) -> List[Dict[str, Any]]:
    """Enumerates visible desktop windows with non-empty titles and process names."""
    if sys.platform != "win32" or win32gui is None:
        return []

    from tools.os_controls import SHELL_EXCLUDED_CLASSES, _get_window_class_safe, _is_window_cloaked

    results: List[Dict[str, Any]] = []
    excl_low = tuple(t.lower() for t in exclude_titles if t)

    def _enum_cb(hwnd: int, _extra: Any) -> bool:
        try:
            if not win32gui.IsWindowVisible(hwnd):
                return True
            title = (win32gui.GetWindowText(hwnd) or "").strip()
            if not title:
                return True
            if any(title.lower() == ex or title.lower().startswith(f"{ex} ") or title.lower().startswith(f"{ex}-") for ex in excl_low):
                return True
            cls_name = _get_window_class_safe(hwnd)
            if cls_name in SHELL_EXCLUDED_CLASSES:
                return True
            if _is_window_cloaked(hwnd):
                return True
            rect = win32gui.GetWindowRect(hwnd)
            if not rect or (rect[2] - rect[0]) < 80 or (rect[3] - rect[1]) < 60:
                return True

            proc_name = ""
            if win32process is not None and psutil is not None:
                try:
                    _, pid = win32process.GetWindowThreadProcessId(hwnd)
                    if pid:
                        proc_name = psutil.Process(pid).name() or ""
                except Exception:
                    proc_name = ""

            results.append(
                {
                    "hwnd": int(hwnd),
                    "title": title,
                    "process_name": proc_name,
                    "is_minimized": bool(win32gui.IsIconic(hwnd)),
                }
            )
        except Exception:
            pass
        return True

    try:
        win32gui.EnumWindows(_enum_cb, None)
    except Exception as exc:
        logger.debug("[VISION_KEYBINDS] EnumWindows failed: %s", exc)

    results.sort(key=lambda w: (w["is_minimized"], w["title"].lower()))
    return results


def pick_default_window_hwnd(
    windows: List[Dict[str, Any]],
    scope: str = "game",
    profile: Optional[Dict[str, Any]] = None,
) -> int:
    """Picks the best default HWND from `windows` based on tab scope and game profile."""
    if not windows or not isinstance(profile, dict):
        return 0

    if str(scope or "").lower() == "third_party":
        apps = profile.get("companion_apps") or []
        exe_targets = {
            str(a.get("executable") or "").strip().lower()
            for a in apps
            if isinstance(a, dict) and a.get("executable")
        }
        name_targets = [
            str(a.get("name") or "").strip().lower()
            for a in apps
            if isinstance(a, dict) and a.get("name")
        ]
        for w in windows:
            pname = str(w.get("process_name") or "").strip().lower()
            title = str(w.get("title") or "").strip().lower()
            if pname and pname in exe_targets:
                return int(w["hwnd"])
            if any(nt and nt in title for nt in name_targets):
                return int(w["hwnd"])
        return 0

    game_exe = str(profile.get("process_name") or profile.get("executable") or "").strip().lower()
    game_name = str(profile.get("display_name") or "").strip().lower()
    for w in windows:
        pname = str(w.get("process_name") or "").strip().lower()
        title = str(w.get("title") or "").strip().lower()
        if game_exe and pname == game_exe:
            return int(w["hwnd"])
        if game_name and game_name in title:
            return int(w["hwnd"])
    return 0


def capture_target_window_jpeg(
    hwnd: int = 0,
    delay_sec: float = 0.0,
    max_dim: int = 1440,
    quality: int = 80,
) -> Tuple[bytes, Dict[str, Any]]:
    """
    Captures a compressed JPEG snapshot of the specified window (or foreground/primary monitor).
    If `delay_sec > 0`, waits first so the user can focus a fullscreen game or trainer window,
    then captures the active foreground window.
    """
    from core.screen_stream import ScreenStreamer

    delay = min(max(float(delay_sec or 0.0), 0.0), 10.0)
    target_hwnd = int(hwnd or 0)
    if delay > 0.0:
        time.sleep(delay)
        if win32gui is not None:
            try:
                fg = int(win32gui.GetForegroundWindow() or 0)
                if fg and win32gui.IsWindow(fg):
                    target_hwnd = fg
            except Exception:
                pass

    streamer = ScreenStreamer()
    if target_hwnd and win32gui is not None and win32gui.IsWindow(target_hwnd):
        return streamer.capture_window_snapshot_sync(target_hwnd, max_dim=max_dim, quality=quality)
    return streamer.capture_frame_sync(target="auto", max_dim=max_dim, quality=quality)


def extract_keybinds_from_image(
    img_bytes: bytes,
    genai_client: Any,
    model_endpoint: str = "gemini-3.8-flash",
    context_hint: str = "",
) -> Dict[str, Any]:
    """
    Sends a compressed screenshot to Gemini Vision with a strict JSON schema prompt
    and returns normalized keybind candidates without writing anything to disk.
    """
    if not img_bytes:
        return {"success": False, "error": "Empty screenshot image.", "keybinds": [], "count": 0}
    if genai_client is None:
        return {
            "success": False,
            "error": "Gemini client unavailable. Configure your Gemini API key or start Soleneth.",
            "keybinds": [],
            "count": 0,
        }

    from core.api_telemetry import api_feature_context, make_image_part

    scope_note = f" Context: {context_hint.strip()}." if context_hint and context_hint.strip() else ""
    prompt = (
        "Analyze this screenshot of a game controls/keybindings menu, trainer, cheat table, or 3rd-party app hotkey list."
        f"{scope_note}\n"
        "Extract EVERY visible action/cheat/control row that has a keyboard or mouse binding.\n"
        "Return ONLY a JSON array matching this exact schema:\n"
        '[\n'
        '  {\n'
        '    "voice_phrase": "infinite health",\n'
        '    "modifiers": ["Ctrl"],\n'
        '    "key": "Numpad1",\n'
        '    "description": "Toggle infinite health"\n'
        '  }\n'
        ']\n'
        "Rules:\n"
        "- `voice_phrase`: short, natural lowercase spoken command (2-5 words, e.g. 'open map', 'infinite ammo').\n"
        "- `modifiers`: array of canonical modifier names from ['Ctrl', 'Shift', 'Alt', 'Win'], or [] when there is no modifier (never put 'None').\n"
        "- `key`: primary key normalized to DirectInput names: 'Numpad0'..'Numpad9', 'NumpadAdd', 'NumpadSubtract', 'NumpadMultiply', 'NumpadDivide', 'NumpadDecimal', 'NumpadEnter', 'F1'..'F12', 'Space', 'Escape', 'Enter', 'Tab', 'Backspace', 'Delete', 'Insert', 'Home', 'End', 'PageUp', 'PageDown', 'Up', 'Down', 'Left', 'Right', 'Shift', 'Ctrl', 'Alt', or single letter/digit ('A'..'Z', '0'..'9').\n"
        "- `description`: clear human-readable action description.\n"
        "- Skip unbound rows or decorative headers."
    )

    try:
        from google.genai import types
        from core.model_discovery import build_thinking_config

        cfg_kwargs: Dict[str, Any] = {
            "response_mime_type": "application/json",
            "temperature": 0.0,
            "max_output_tokens": 4096,
        }
        think_cfg = build_thinking_config(model_endpoint, thinking_level="none")
        if think_cfg is not None:
            cfg_kwargs["thinking_config"] = think_cfg
        gen_cfg = types.GenerateContentConfig(**cfg_kwargs)
    except Exception:
        gen_cfg = {"response_mime_type": "application/json", "temperature": 0.0}

    try:
        part = make_image_part(img_bytes, resolution="high", mime_type="image/jpeg")
        with api_feature_context("cockpit_control", "vision_keybinds", loop_step=1, keep_latest_images=1):
            res = genai_client.models.generate_content(
                model=model_endpoint,
                contents=[part, prompt],
                config=gen_cfg,
            )
        raw_text = res.text if res and hasattr(res, "text") else ""
        rows = parse_vision_keybinds_json(raw_text)
        return {"success": True, "keybinds": rows, "count": len(rows)}
    except Exception as exc:
        logger.warning("[VISION_KEYBINDS] Gemini Vision extraction failed: %s", exc)
        return {"success": False, "error": f"Vision extraction failed: {exc}", "keybinds": [], "count": 0}
