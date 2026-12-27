"""
Elite Dangerous Deterministic Power Pip Manager.

Provides zero-API, fast-path voice control and an LLM tool for setting exact
[SYS, ENG, WEP] power distributor pips:
- "All pips to X" / "Full power to X" / "Max X" -> deterministic 4-1-1 / 1-4-1 / 1-1-4
- "Balance pips" / "Balance power" / "Balance power grid" -> 2-2-2 (ResetPowerDistribution)
- Arbitrary numeric splits -> e.g. "3 pips to shields and 3 to weapons" -> 3-0-3,
  "all pips to shields, rest to engines" -> 4-2-0, "pips 4 2 0" -> 4-2-0
- Relative nudges -> e.g. "add 2 pips to weapons", "1 pip to engines"

All absolute targets are planned via a precomputed BFS table over Elite's exact
half-pip state graph starting from the reset state (2-2-2 = (4, 4, 4) in half-pips),
using only strict full-pip (need == 2) transitions so every tap behaves identically
with zero cap-rounding ambiguity across all 61 valid half-pip states.
"""

from __future__ import annotations

from collections import deque
import re
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

from core.logger import get_logger

logger = get_logger("EDPipManager")

BUCKETS: Tuple[str, str, str] = ("sys", "eng", "wep")
BUCKET_LABELS: Dict[str, str] = {
    "sys": "Systems",
    "eng": "Engines",
    "wep": "Weapons",
}
BUCKET_INDEX: Dict[str, int] = {"sys": 0, "eng": 1, "wep": 2}

# Alias map for spoken/written bucket names
_BUCKET_ALIASES: Dict[str, str] = {
    "sys": "sys",
    "system": "sys",
    "systems": "sys",
    "shield": "sys",
    "shields": "sys",
    "eng": "eng",
    "engine": "eng",
    "engines": "eng",
    "thruster": "eng",
    "thrusters": "eng",
    "wep": "wep",
    "weps": "wep",
    "weap": "wep",
    "weapon": "wep",
    "weapons": "wep",
    "gun": "wep",
    "guns": "wep",
}

_BUCKET_WORD_RE = (
    r"(?:systems?|shields?|sys|engines?|thrusters?|eng|weapons?|weaps?|weps?|guns?)"
)

_NON_KEYBOARD_PREFIXES = (
    "gamepad_",
    "pad_",
    "btn_",
    "mouse_",
    "joy_",
    "pos_",
    "neg_",
    "wheel_",
    "scroll_",
)

_NUMBER_WORDS: Dict[str, str] = {
    "zero": "0",
    "none": "0",
    "no": "0",
    "one": "1",
    "two": "2",
    "three": "3",
    "four": "4",
    "five": "5",
    "six": "6",
    "seven": "7",
    "eight": "8",
    "nine": "9",
    "ten": "10",
}

# Total half-pips = 12 (6.0 pips); max per bucket = 8 half-pips (4.0 pips); reset = (4, 4, 4)
_HALF_PIP_TOTAL = 12
_HALF_PIP_MAX = 8
_RESET_HALF_PIPS: Tuple[int, int, int] = (4, 4, 4)

INVALID_DISTRIBUTION_MSG = "Power distributor holds 6 pips total (max 4 per system)."


def _step_half_pips(
    state: Tuple[int, int, int],
    idx: int,
) -> Optional[Tuple[int, int, int]]:
    """
    Applies a single strict full-pip (need == 2 half-pips) tap to bucket `idx`.
    Returns None if bucket `idx` already has >= 7 half-pips (3.5 or 4.0) so every
    transition used in our BFS table is guaranteed cap-ambiguity-free.
    """
    p = [state[0], state[1], state[2]]
    if _HALF_PIP_MAX - p[idx] < 2:
        return None
    others = [i for i in (0, 1, 2) if i != idx]
    j, k = others[0], others[1]
    if p[j] >= 1 and p[k] >= 1:
        p[j] -= 1
        p[k] -= 1
        p[idx] += 2
    elif p[j] == 0:
        if p[k] < 2:
            return None
        p[k] -= 2
        p[idx] += 2
    else:
        if p[j] < 2:
            return None
        p[j] -= 2
        p[idx] += 2
    return (p[0], p[1], p[2])


def _build_pip_paths() -> Dict[Tuple[int, int, int], Tuple[str, ...]]:
    """Precomputes shortest strict keystroke paths from reset (4, 4, 4) to all 61 valid half-pip states."""
    paths: Dict[Tuple[int, int, int], Tuple[str, ...]] = {_RESET_HALF_PIPS: ()}
    queue: deque[Tuple[int, int, int]] = deque([_RESET_HALF_PIPS])
    while queue:
        cur = queue.popleft()
        cur_path = paths[cur]
        for idx, bname in enumerate(BUCKETS):
            nxt = _step_half_pips(cur, idx)
            if nxt is not None and nxt not in paths:
                paths[nxt] = cur_path + (bname,)
                queue.append(nxt)
    return paths


_PIP_PATHS: Dict[Tuple[int, int, int], Tuple[str, ...]] = _build_pip_paths()


def _to_half_pips(val: Any) -> Optional[int]:
    """Converts a numeric pip value in [0.0, 4.0] (0.5 step) to integer half-pips, or None if invalid."""
    if isinstance(val, bool) or val is None:
        return None
    try:
        f = float(val)
    except (TypeError, ValueError):
        return None
    doubled = f * 2.0
    rounded = round(doubled)
    if abs(doubled - rounded) > 1e-6:
        return None
    return int(rounded)


def format_pips(pips: Tuple[float, float, float]) -> str:
    """Formats a [SYS, ENG, WEP] tuple concisely, e.g. '4-1-1', '2-2-2', '3-1.5-1.5'."""
    parts: List[str] = []
    for v in pips:
        f = float(v)
        if abs(f - round(f)) < 1e-6:
            parts.append(str(int(round(f))))
        else:
            parts.append(f"{f:.1f}")
    return "-".join(parts)


def plan_pip_keystrokes(target_pips: Tuple[float, float, float]) -> Tuple[str, ...]:
    """
    Returns the deterministic keystroke plan starting with `'reset'` to reach `target_pips`
    in `[SYS, ENG, WEP]` order.
    Examples:
        (2, 2, 2) -> ("reset",)
        (4, 1, 1) -> ("reset", "sys", "sys")
        (1, 4, 1) -> ("reset", "eng", "eng")
        (1, 1, 4) -> ("reset", "wep", "wep")
        (3, 0, 3) -> ("reset", "sys", "sys", "wep", "wep")
        (4, 2, 0) -> ("reset", "sys", "sys", "eng", "eng", "sys")
    """
    if len(target_pips) != 3:
        raise ValueError(f"Expected 3 pip values [SYS, ENG, WEP], got {target_pips!r}")
    half_vals: List[int] = []
    for v in target_pips:
        hp = _to_half_pips(v)
        if hp is None or hp < 0 or hp > _HALF_PIP_MAX:
            raise ValueError(INVALID_DISTRIBUTION_MSG)
        half_vals.append(hp)
    key = (half_vals[0], half_vals[1], half_vals[2])
    if sum(key) != _HALF_PIP_TOTAL or key not in _PIP_PATHS:
        raise ValueError(INVALID_DISTRIBUTION_MSG)
    return ("reset",) + _PIP_PATHS[key]


def resolve_pip_target(
    assignments: Dict[str, float],
    *,
    rest_bucket: Optional[str] = None,
) -> Tuple[Optional[Tuple[float, float, float]], Optional[str]]:
    """
    Resolves partial or full `[sys, eng, wep]` pip assignments into a valid
    `(sys, eng, wep)` float tuple summing to 6.0 with each bucket in `[0.0, 4.0]`
    in 0.5-pip increments.

    Returns `(target_tuple, None)` on success or `(None, error_message)` on invalid input.
    """
    half_map: Dict[str, int] = {}
    for raw_k, raw_v in (assignments or {}).items():
        b = _BUCKET_ALIASES.get(str(raw_k or "").strip().lower())
        if b is None:
            return None, f"Unknown power system '{raw_k}'."
        hp = _to_half_pips(raw_v)
        if hp is None or hp < 0 or hp > _HALF_PIP_MAX:
            return None, INVALID_DISTRIBUTION_MSG
        half_map[b] = hp

    rb: Optional[str] = None
    if rest_bucket is not None:
        rb = _BUCKET_ALIASES.get(str(rest_bucket).strip().lower())
        if rb is None:
            return None, f"Unknown power system '{rest_bucket}'."

    if not half_map:
        if rb is not None:
            return None, INVALID_DISTRIBUTION_MSG
        return (2.0, 2.0, 2.0), None

    total_assigned = sum(half_map.values())
    if total_assigned > _HALF_PIP_TOTAL:
        return None, INVALID_DISTRIBUTION_MSG

    remaining = _HALF_PIP_TOTAL - total_assigned
    unassigned = [b for b in BUCKETS if b not in half_map]

    if len(unassigned) == 0:
        if total_assigned != _HALF_PIP_TOTAL:
            return None, INVALID_DISTRIBUTION_MSG
    elif len(unassigned) == 1:
        only = unassigned[0]
        if remaining > _HALF_PIP_MAX:
            return None, INVALID_DISTRIBUTION_MSG
        half_map[only] = remaining
    elif len(unassigned) == 2:
        if rb is not None and rb in unassigned:
            other = [b for b in unassigned if b != rb][0]
            rb_val = min(_HALF_PIP_MAX, remaining)
            other_val = remaining - rb_val
            if other_val > _HALF_PIP_MAX:
                return None, INVALID_DISTRIBUTION_MSG
            half_map[rb] = rb_val
            half_map[other] = other_val
        else:
            # Split remaining symmetrically across the two unassigned buckets in half-pip units
            half_each = remaining // 2
            rem_odd = remaining - (half_each * 2)
            # In Elite, total is 12 (even) and every integer pip is even (0,2,4,6,8), so
            # integer single-bucket inputs always split evenly in half-pips (e.g. 4->1/1, 3->1.5/1.5, 2->2/2, 0->3/3).
            v1 = half_each + rem_odd
            v2 = half_each
            if v1 > _HALF_PIP_MAX or v2 > _HALF_PIP_MAX:
                return None, INVALID_DISTRIBUTION_MSG
            half_map[unassigned[0]] = v1
            half_map[unassigned[1]] = v2

    result_key = (half_map["sys"], half_map["eng"], half_map["wep"])
    if sum(result_key) != _HALF_PIP_TOTAL or result_key not in _PIP_PATHS:
        return None, INVALID_DISTRIBUTION_MSG

    return (result_key[0] / 2.0, result_key[1] / 2.0, result_key[2] / 2.0), None


# --- Voice Command Parsing ------------------------------------------------

_POLITE_PREFIX_RE = re.compile(
    r"^(?:(?:please|can\s+you|could\s+you|would\s+you|will\s+you|go\s+ahead\s+and|let'?s)\s+)+",
    re.IGNORECASE,
)

_LEAD_VERB_RE = (
    r"(?:(?:put|set|divert|route|shift|move|send|transfer|push|give(?:\s+me)?|switch|allocate|redirect)\s+)?"
)

_BALANCE_RE = re.compile(
    r"^(?:"
    r"(?:balance|equalize|equalise|reset|even(?:\s+out)?|center|centre|normalize|normalise|default)"
    r"\s+(?:(?:the|my|our|ship(?:'s)?|buggy|srv)\s+)*"
    r"(?:pips?|power(?:\s+(?:grid|distribution|distributor))?|grid|capacitors?)"
    r"|"
    r"(?:pips?|power(?:\s+grid)?)\s+(?:balanced|reset|equalized|equalised|even)"
    r")$",
    re.IGNORECASE,
)

_MAX_SINGLE_RE = re.compile(
    rf"^{_LEAD_VERB_RE}"
    r"(?:all|full|max(?:imum)?|max\s+out)"
    r"(?:\s+(?:the|my|our))?"
    r"(?:\s+(?:pips?|power))?"
    r"(?:\s+(?:to|in|into|on|for))?"
    r"(?:\s+the)?"
    rf"\s+({_BUCKET_WORD_RE})$",
    re.IGNORECASE,
)

_MAX_SINGLE_REV_RE = re.compile(
    rf"^{_LEAD_VERB_RE}(?:the\s+)?({_BUCKET_WORD_RE})\s+(?:at\s+|to\s+)?(?:full|max(?:imum|ed)?|all)$",
    re.IGNORECASE,
)

_MAX_AND_REST_RE = re.compile(
    rf"^{_LEAD_VERB_RE}"
    r"(?:all|full|max(?:imum)?|max\s+out)"
    r"(?:\s+(?:the|my|our))?"
    r"(?:\s+(?:pips?|power))?"
    r"(?:\s+(?:to|in|into|on|for))?"
    r"(?:\s+the)?"
    rf"\s+({_BUCKET_WORD_RE})"
    r"(?:\s*(?:,|and|then)\s*|\s+)"
    rf"(?:(?:the\s+)?(?:rest|remainder|remaining|others?)(?:\s+(?:pips?|power))?\s+(?:to|in|into|on|for)\s+(?:the\s+)?({_BUCKET_WORD_RE}))$",
    re.IGNORECASE,
)

_NUM_AND_REST_RE = re.compile(
    rf"^{_LEAD_VERB_RE}"
    r"(-?\d+(?:\.\d+)?)"
    r"(?:\s+(?:pips?|power))?"
    r"\s+(?:to|in|into|on|for)\s+(?:the\s+)?"
    rf"({_BUCKET_WORD_RE})"
    r"(?:\s*(?:,|and|then)\s*|\s+)"
    rf"(?:(?:the\s+)?(?:rest|remainder|remaining|others?)(?:\s+(?:pips?|power))?\s+(?:to|in|into|on|for)\s+(?:the\s+)?({_BUCKET_WORD_RE}))$",
    re.IGNORECASE,
)

_BUCKET_NUM_AND_REST_RE = re.compile(
    rf"^{_LEAD_VERB_RE}(?:the\s+)?({_BUCKET_WORD_RE})\s+(?:to|at)\s+(-?\d+(?:\.\d+)?)(?:\s+pips?)?"
    r"(?:\s*(?:,|and|then)\s*|\s+)"
    rf"(?:(?:the\s+)?(?:rest|remainder|remaining|others?)(?:\s+(?:pips?|power))?\s+(?:to|in|into|on|for)\s+(?:the\s+)?({_BUCKET_WORD_RE}))$",
    re.IGNORECASE,
)

_TRIPLE_RE = re.compile(
    r"^(?:(?:set|put|switch|allocate|divert)\s+)?(?:the\s+)?(?:pips?|power)(?:\s+(?:to|at))?\s+"
    r"(-?\d+(?:\.\d+)?)\s*[/,\-\s]+\s*(-?\d+(?:\.\d+)?)\s*[/,\-\s]+\s*(-?\d+(?:\.\d+)?)$",
    re.IGNORECASE,
)

# Relative nudge patterns: "add 2 pips to weapons", "2 more pips to shields", "1 pip to engines"
_RELATIVE_ADD_RE = re.compile(
    r"^(?:add|give(?:\s+me)?|put|shift|move|push|divert|bump)\s+"
    r"(\d+)\s+more\s+(?:pips?\s+)?(?:to|in|into|on)\s+(?:the\s+)?"
    rf"({_BUCKET_WORD_RE})$",
    re.IGNORECASE,
)

_RELATIVE_ADD_VERB_RE = re.compile(
    r"^(?:add|bump)\s+(\d+)\s+(?:pips?\s+)?(?:to|in|into|on)\s+(?:the\s+)?"
    rf"({_BUCKET_WORD_RE})$",
    re.IGNORECASE,
)

_RELATIVE_MORE_RE = re.compile(
    r"^(\d+)\s+more\s+(?:pips?\s+)?(?:to|in|into|on)\s+(?:the\s+)?"
    rf"({_BUCKET_WORD_RE})$",
    re.IGNORECASE,
)

_RELATIVE_ONE_PIP_RE = re.compile(
    rf"^(?:put\s+|divert\s+|route\s+|give\s+me\s+|send\s+|shift\s+)?1\s+pip\s+(?:to|in|into|on)\s+(?:the\s+)?({_BUCKET_WORD_RE})$",
    re.IGNORECASE,
)

# Clause matchers for arbitrary multi-bucket or single-bucket numeric splits
_CLAUSE_NUM_FIRST_RE = re.compile(
    r"^(-?\d+(?:\.\d+)?)"
    r"(?:\s+(?:pips?|power))?"
    r"\s+(?:to|in|into|on|for)\s+(?:the\s+)?"
    rf"({_BUCKET_WORD_RE})$",
    re.IGNORECASE,
)

_CLAUSE_BUCKET_FIRST_RE = re.compile(
    rf"^(?:the\s+)?({_BUCKET_WORD_RE})\s+(?:(?:to|at)\s+)?(-?\d+(?:\.\d+)?)(?:\s+pips?)?$",
    re.IGNORECASE,
)


def _normalize_pip_text(raw: str) -> str:
    """Normalizes punctuation, polite prefixes, STT typos, and number words WITHOUT touching 'to'."""
    s = str(raw or "").strip().lower()
    if not s:
        return ""
    s = re.sub(r"[.!?;:\"'`]+", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    s = _POLITE_PREFIX_RE.sub("", s).strip()

    # Targeted STT typo fixes
    s = re.sub(r"\bpower\s+gird\b", "power grid", s)
    if re.search(r"\b(?:all|full|max|balance|reset|equalize|equalise|\d|one|two|three|four)\b", s):
        s = re.sub(r"\bpeeps\b", "pips", s)

    # Fractional number words first (e.g. "two and a half" -> "2.5")
    for word, digit in (("zero", "0"), ("one", "1"), ("two", "2"), ("three", "3"), ("four", "4")):
        s = re.sub(rf"\b{word}\s+and\s+a\s+half\b", f"{digit}.5", s)
    s = re.sub(r"\b(\d+)\s+and\s+a\s+half\b", r"\1.5", s)
    s = re.sub(r"\bhalf\s+(?:a\s+)?pip\b", "0.5 pip", s)

    # Whole number words (strictly word-bounded; NEVER convert "to" -> "2")
    for word, digit in _NUMBER_WORDS.items():
        s = re.sub(rf"\b{word}\b", digit, s)

    # Normalize hyphens between digits (e.g. "3-0-3") while leaving word hyphens spaced
    s = re.sub(r"(?<=[a-z])\-(?=[a-z])", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s


def _make_absolute_result(
    mode: str,
    target: Tuple[float, float, float],
    *,
    primary_bucket: Optional[str] = None,
) -> Dict[str, Any]:
    plan = plan_pip_keystrokes(target)
    return {
        "ok": True,
        "mode": mode,
        "target": target,
        "target_str": format_pips(target),
        "plan": plan,
        "primary_bucket": primary_bucket,
    }


def _parse_numeric_clauses(text: str) -> Optional[Dict[str, Any]]:
    """
    Parses multi-bucket and single-bucket numeric pip clauses such as:
    - "3 pips to shields and 3 to weapons"
    - "set shields to 3 and weapons to 3"
    - "4 to engines, 2 to shields"
    - "3 pips to shields, 2 to engines, 1 to weapons"
    - "3 pips to shields and 2 to weapons"
    - "4 pips to engines" / "3 pips to shields" / "0 pips to weapons"
    """
    # Strip optional leading verb and optional "pips"/"power" cue (e.g. "set pips 3 to shields and 3 to weapons")
    stripped = re.sub(
        r"^(?:(?:put|set|divert|route|shift|move|send|transfer|push|give(?:\s+me)?|switch|allocate|redirect)\s+)?",
        "",
        text,
        flags=re.IGNORECASE,
    ).strip()
    has_explicit_set_verb = bool(
        re.match(
            r"^(?:put|set|switch|allocate|redirect)\s+",
            text,
            flags=re.IGNORECASE,
        )
    )
    stripped = re.sub(r"^(?:the\s+)?(?:pips?|power)(?:\s+to)?\s+(?=-?\d|\b(?:sys|system|systems|shield|shields|eng|engine|engines|thruster|thrusters|wep|weps|weap|weapon|weapons|gun|guns)\b)", "", stripped, flags=re.IGNORECASE).strip()

    # Split on commas / "and" / "then"
    raw_parts = [p.strip() for p in re.split(r"\s*(?:,|;|\band\b|\bthen\b)\s*", stripped, flags=re.IGNORECASE) if p.strip()]
    if not raw_parts:
        return None

    # Allow whitespace-separated pairs without commas, e.g. "4 to engines 2 to shields"
    parts: List[str] = []
    pair_re = re.compile(
        rf"(-?\d+(?:\.\d+)?(?:\s+(?:pips?|power))?\s+(?:to|in|into|on|for)\s+(?:the\s+)?{_BUCKET_WORD_RE}"
        rf"|(?:the\s+)?{_BUCKET_WORD_RE}\s+(?:to|at)\s+-?\d+(?:\.\d+)?(?:\s+pips?)?)",
        re.IGNORECASE,
    )
    for rp in raw_parts:
        if _CLAUSE_NUM_FIRST_RE.match(rp) or _CLAUSE_BUCKET_FIRST_RE.match(rp):
            parts.append(rp)
        else:
            found = [m.group(1).strip() for m in pair_re.finditer(rp)]
            if found and re.sub(r"\s+", " ", " ".join(found)).strip().lower() == re.sub(r"\s+", " ", rp).strip().lower():
                parts.extend(found)
            else:
                return None

    if len(parts) > 3:
        return None

    assignments: Dict[str, float] = {}
    has_pip_word = bool(re.search(r"\b(?:pips?|power)\b", text, flags=re.IGNORECASE))
    saw_preposition = False

    for part in parts:
        m1 = _CLAUSE_NUM_FIRST_RE.match(part)
        m2 = _CLAUSE_BUCKET_FIRST_RE.match(part)
        if m1:
            val_str, raw_bucket = m1.group(1), m1.group(2)
            saw_preposition = True
        elif m2:
            raw_bucket, val_str = m2.group(1), m2.group(2)
            if re.search(r"\b(?:to|at)\b", part, flags=re.IGNORECASE):
                saw_preposition = True
        else:
            return None

        bucket = _BUCKET_ALIASES.get(raw_bucket.lower())
        if bucket is None:
            return None
        try:
            val = float(val_str)
        except ValueError:
            return None
        if bucket in assignments:
            return {
                "ok": False,
                "status": "invalid_distribution",
                "message": INVALID_DISTRIBUTION_MSG,
            }
        assignments[bucket] = val

    # Guard against bare ambiguous phrases that lack pip/power/verb/prep cues
    if len(assignments) == 1 and not has_pip_word and not has_explicit_set_verb and not saw_preposition:
        return None

    target, err = resolve_pip_target(assignments)
    if err or target is None:
        return {
            "ok": False,
            "status": "invalid_distribution",
            "message": err or INVALID_DISTRIBUTION_MSG,
        }

    primary_b = next(iter(assignments)) if len(assignments) == 1 else None
    mode = "max_single" if (len(assignments) == 1 and next(iter(assignments.values())) == 4.0) else "split"
    return _make_absolute_result(mode, target, primary_bucket=primary_b)


def parse_pip_voice_command(text: str) -> Optional[Dict[str, Any]]:
    """
    Parses spoken/text Elite Dangerous power pip commands.
    Returns a structured dict on match (`ok: True` for executable commands,
    `ok: False` for recognized-but-invalid pip counts), or `None` if the phrase
    is not a pip management command and should fall through normally.
    """
    clean = _normalize_pip_text(text)
    if not clean:
        return None

    # 1. Balance / Reset -> 2-2-2
    if _BALANCE_RE.match(clean):
        return _make_absolute_result("balance", (2.0, 2.0, 2.0))

    # 2. All/Max + "rest to <bucket2>"
    m_mr = _MAX_AND_REST_RE.match(clean)
    if m_mr:
        b1 = _BUCKET_ALIASES.get(m_mr.group(1).lower())
        b2 = _BUCKET_ALIASES.get(m_mr.group(2).lower())
        if b1 and b2 and b1 != b2:
            target, err = resolve_pip_target({b1: 4.0}, rest_bucket=b2)
            if err or target is None:
                return {"ok": False, "status": "invalid_distribution", "message": err or INVALID_DISTRIBUTION_MSG}
            return _make_absolute_result("split", target, primary_bucket=b1)
        if b1 and b2 and b1 == b2:
            target, _ = resolve_pip_target({b1: 4.0})
            if target is not None:
                return _make_absolute_result("max_single", target, primary_bucket=b1)

    # 3. <num> [pips] to <bucket1> and [the] rest to <bucket2>
    m_nr = _NUM_AND_REST_RE.match(clean) or _BUCKET_NUM_AND_REST_RE.match(clean)
    if m_nr:
        if _NUM_AND_REST_RE.match(clean):
            val_str, raw_b1, raw_b2 = m_nr.group(1), m_nr.group(2), m_nr.group(3)
        else:
            raw_b1, val_str, raw_b2 = m_nr.group(1), m_nr.group(2), m_nr.group(3)
        b1 = _BUCKET_ALIASES.get(raw_b1.lower())
        b2 = _BUCKET_ALIASES.get(raw_b2.lower())
        if b1 and b2 and b1 != b2:
            try:
                val = float(val_str)
            except ValueError:
                return {"ok": False, "status": "invalid_distribution", "message": INVALID_DISTRIBUTION_MSG}
            target, err = resolve_pip_target({b1: val}, rest_bucket=b2)
            if err or target is None:
                return {"ok": False, "status": "invalid_distribution", "message": err or INVALID_DISTRIBUTION_MSG}
            return _make_absolute_result("split", target, primary_bucket=b1)

    # 4. All / Full / Max single bucket -> 4-1-1 / 1-4-1 / 1-1-4
    m_max = _MAX_SINGLE_RE.match(clean) or _MAX_SINGLE_REV_RE.match(clean)
    if m_max:
        b = _BUCKET_ALIASES.get(m_max.group(1).lower())
        if b:
            target, _ = resolve_pip_target({b: 4.0})
            if target is not None:
                return _make_absolute_result("max_single", target, primary_bucket=b)

    # 5. Ordered triple with explicit cue: "pips 4 2 0", "set power to 3-0-3"
    m_tri = _TRIPLE_RE.match(clean)
    if m_tri:
        try:
            vals = (float(m_tri.group(1)), float(m_tri.group(2)), float(m_tri.group(3)))
        except ValueError:
            return {"ok": False, "status": "invalid_distribution", "message": INVALID_DISTRIBUTION_MSG}
        target, err = resolve_pip_target({"sys": vals[0], "eng": vals[1], "wep": vals[2]})
        if err or target is None:
            return {"ok": False, "status": "invalid_distribution", "message": err or INVALID_DISTRIBUTION_MSG}
        return _make_absolute_result("split", target)

    # 6. Relative nudges: "add 2 pips to weapons", "2 more pips to shields", "1 pip to engines"
    m_rel = _RELATIVE_ADD_RE.match(clean) or _RELATIVE_ADD_VERB_RE.match(clean) or _RELATIVE_MORE_RE.match(clean)
    if m_rel:
        count = int(m_rel.group(1))
        b = _BUCKET_ALIASES.get(m_rel.group(2).lower())
        if b:
            if count < 1 or count > 4:
                return {"ok": False, "status": "invalid_distribution", "message": INVALID_DISTRIBUTION_MSG}
            return {
                "ok": True,
                "mode": "relative",
                "bucket": b,
                "count": count,
                "plan": tuple([b] * count),
            }

    m_one = _RELATIVE_ONE_PIP_RE.match(clean)
    if m_one:
        b = _BUCKET_ALIASES.get(m_one.group(1).lower())
        if b:
            return {
                "ok": True,
                "mode": "relative",
                "bucket": b,
                "count": 1,
                "plan": (b,),
            }

    # 7. Explicit multi-bucket or single-bucket numeric splits
    return _parse_numeric_clauses(clean)


# --- Bind Resolution & Execution ------------------------------------------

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


_SHIP_BIND_ALIASES: Dict[str, Tuple[str, ...]] = {
    "reset": ("ResetPowerDistribution", "balance power", "balance pips", "reset power", "equalize power"),
    "sys": ("IncreaseSystemsPower", "divert power to systems", "power to systems", "pips to systems", "power to shields"),
    "eng": ("IncreaseEnginesPower", "divert power to engines", "power to engines", "pips to engines"),
    "wep": ("IncreaseWeaponsPower", "divert power to weapons", "power to weapons", "pips to weapons"),
}

_SRV_BIND_ALIASES: Dict[str, Tuple[str, ...]] = {
    "reset": ("ResetPowerDistribution_Buggy", "buggy balance pips"),
    "sys": ("IncreaseSystemsPower_Buggy", "buggy shield pips"),
    "eng": ("IncreaseEnginesPower_Buggy", "buggy engine pips"),
    "wep": ("IncreaseWeaponsPower_Buggy", "buggy weapon pips"),
}

_BIND_DISPLAY_NAMES: Dict[str, str] = {
    "reset": "Balance Power Distribution (ResetPowerDistribution)",
    "sys": "Power to Systems (IncreaseSystemsPower)",
    "eng": "Power to Engines (IncreaseEnginesPower)",
    "wep": "Power to Weapons (IncreaseWeaponsPower)",
}


def resolve_power_binds(
    profile: Optional[Dict[str, Any]],
    *,
    in_srv: bool = False,
) -> Dict[str, Optional[Tuple[str, List[str]]]]:
    """
    Returns keyboard `(key, modifiers)` tuples for `reset`, `sys`, `eng`, and `wep`.
    In SRV mode (`in_srv=True`), prefers `*_Buggy` action IDs and falls back to ship binds.
    """
    out: Dict[str, Optional[Tuple[str, List[str]]]] = {
        "reset": None,
        "sys": None,
        "eng": None,
        "wep": None,
    }
    if not isinstance(profile, dict):
        return out
    from core.game_macro_runner import _resolve_bind_entry

    for slot in ("reset", "sys", "eng", "wep"):
        candidates = (_SRV_BIND_ALIASES[slot] + _SHIP_BIND_ALIASES[slot]) if in_srv else _SHIP_BIND_ALIASES[slot]
        for alias in candidates:
            entry = _resolve_bind_entry(alias, profile, allow_fuzzy=False)
            kb = _extract_keyboard_bind(entry)
            if kb is not None:
                out[slot] = kb
                break
    return out


def _read_vehicle_flags(telemetry_adapter: Any) -> Tuple[bool, bool]:
    """Returns `(in_srv, on_foot)` from the telemetry adapter if available."""
    if telemetry_adapter is None:
        return False, False
    merged: Dict[str, Any] = {}
    for getter in ("get_live_state", "get_state_flags"):
        fn = getattr(telemetry_adapter, getter, None)
        if callable(fn):
            try:
                data = fn()
                if isinstance(data, dict):
                    merged.update(data)
            except Exception:
                pass
    return bool(merged.get("in_srv")), bool(merged.get("on_foot"))


def _default_key_sender(key: str, modifiers: List[str], hold_sec: float = 0.05) -> bool:
    import tools.os_controls as os_controls

    if modifiers:
        return bool(os_controls.send_directinput_combo(modifiers, key, hold_duration=hold_sec))
    return bool(os_controls.send_directinput_key(key, duration_sec=hold_sec))


class PipManager:
    """
    Thread-safe deterministic power pip executor with preemption so rapid
    back-to-back commands never interleave keystrokes.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._gen_lock = threading.Lock()
        self._generation: int = 0
        self._abort_event = threading.Event()

    def _bump_generation(self) -> int:
        with self._gen_lock:
            self._generation += 1
            self._abort_event.set()
            return self._generation

    def apply_pip_command(
        self,
        cmd_or_text: Any,
        *,
        profile: Optional[Dict[str, Any]] = None,
        telemetry_adapter: Any = None,
        key_sender: Optional[Callable[[str, List[str]], bool]] = None,
        hold_sec: float = 0.05,
        interval_sec: float = 0.06,
    ) -> Dict[str, Any]:
        """
        Executes a parsed pip command dict or raw voice command string deterministically.
        Never skips based on potentially stale `Status.json` pip reads.
        """
        t_start = time.monotonic()

        if isinstance(cmd_or_text, dict):
            parsed = cmd_or_text
        else:
            parsed = parse_pip_voice_command(str(cmd_or_text or ""))

        if not parsed:
            return {
                "ok": False,
                "status": "unrecognized",
                "message": f"Could not parse power pip command '{cmd_or_text}'.",
                "taps": 0,
            }

        if not parsed.get("ok"):
            return {
                "ok": False,
                "status": str(parsed.get("status") or "invalid_distribution"),
                "message": str(parsed.get("message") or INVALID_DISTRIBUTION_MSG),
                "taps": 0,
            }

        in_srv, on_foot = _read_vehicle_flags(telemetry_adapter)
        if on_foot:
            return {
                "ok": False,
                "status": "on_foot",
                "message": "Cannot adjust ship power pips while on foot.",
                "taps": 0,
            }

        binds = resolve_power_binds(profile, in_srv=in_srv)
        mode = str(parsed.get("mode") or "")
        plan: Tuple[str, ...] = tuple(parsed.get("plan") or ())
        target: Optional[Tuple[float, float, float]] = parsed.get("target")
        target_str = str(parsed.get("target_str") or (format_pips(target) if target else ""))
        fallback_without_reset = False

        if mode == "relative":
            bucket = str(parsed.get("bucket") or "")
            count = int(parsed.get("count") or 0)
            if binds.get(bucket) is None:
                return {
                    "ok": False,
                    "status": "no_bind",
                    "message": f"Missing keyboard keybind for {_BIND_DISPLAY_NAMES.get(bucket, bucket)}.",
                    "taps": 0,
                }
            plan = tuple([bucket] * count)
        else:
            if not plan and target is not None:
                plan = plan_pip_keystrokes(target)
            if "reset" in plan and binds.get("reset") is None:
                primary_b = parsed.get("primary_bucket")
                if mode == "max_single" and primary_b and binds.get(primary_b) is not None:
                    plan = (primary_b, primary_b, primary_b, primary_b)
                    fallback_without_reset = True
                else:
                    return {
                        "ok": False,
                        "status": "no_bind",
                        "message": f"Missing keyboard keybind for {_BIND_DISPLAY_NAMES['reset']}.",
                        "taps": 0,
                    }
            missing = [slot for slot in dict.fromkeys(plan) if binds.get(slot) is None]
            if missing:
                names = ", ".join(_BIND_DISPLAY_NAMES.get(s, s) for s in missing)
                return {
                    "ok": False,
                    "status": "no_bind",
                    "message": f"Missing keyboard keybind for {names}.",
                    "taps": 0,
                }

        my_gen = self._bump_generation()

        if key_sender is not None:
            sender = key_sender
        else:
            def _sender(k: str, mods: List[str]) -> bool:
                return _default_key_sender(k, mods, hold_sec=hold_sec)
            sender = _sender

        taps_sent = 0
        with self._lock:
            with self._gen_lock:
                if my_gen != self._generation:
                    return {
                        "ok": False,
                        "status": "preempted",
                        "message": "Pip command superseded by a newer request.",
                        "taps": 0,
                    }
                self._abort_event.clear()

            for idx, slot in enumerate(plan):
                if self._abort_event.is_set() or my_gen != self._generation:
                    return {
                        "ok": False,
                        "status": "preempted",
                        "message": "Pip command superseded by a newer request.",
                        "taps": taps_sent,
                    }
                kb = binds[slot]
                assert kb is not None
                key, mods = kb
                sent = bool(sender(key, mods))
                if not sent:
                    return {
                        "ok": False,
                        "status": "input_failed",
                        "message": f"Failed sending key '{key}' for {slot}.",
                        "taps": taps_sent,
                    }
                taps_sent += 1
                if idx < len(plan) - 1 and interval_sec > 0:
                    if self._abort_event.wait(interval_sec):
                        return {
                            "ok": False,
                            "status": "preempted",
                            "message": "Pip command superseded by a newer request.",
                            "taps": taps_sent,
                        }

        elapsed_ms = int((time.monotonic() - t_start) * 1000)
        logger.info(
            "[PIPS] mode=%s target=%s srv=%s plan=%s fallback_no_reset=%s taps=%d (%dms)",
            mode,
            target_str or parsed.get("bucket"),
            in_srv,
            ",".join(plan),
            fallback_without_reset,
            taps_sent,
            elapsed_ms,
        )

        result: Dict[str, Any] = {
            "ok": True,
            "status": "applied",
            "mode": mode,
            "plan": plan,
            "taps": taps_sent,
            "in_srv": in_srv,
            "fallback_without_reset": fallback_without_reset,
            "elapsed_ms": elapsed_ms,
        }
        if target is not None:
            result["target"] = target
            result["target_str"] = target_str
        if mode == "relative":
            result["bucket"] = parsed.get("bucket")
            result["count"] = int(parsed.get("count") or taps_sent)
            b_label = BUCKET_LABELS.get(str(parsed.get("bucket") or ""), str(parsed.get("bucket") or ""))
            result["message"] = f"Added {taps_sent} pip{'s' if taps_sent != 1 else ''} to {b_label}."
        elif mode == "balance":
            result["message"] = "Power balanced to 2-2-2."
        elif mode == "max_single" and parsed.get("primary_bucket"):
            b_label = BUCKET_LABELS.get(str(parsed["primary_bucket"]), "")
            result["message"] = f"Full power to {b_label} ({target_str})."
        else:
            result["message"] = f"Pips set to {target_str}."
        return result
