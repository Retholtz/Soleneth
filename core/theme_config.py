"""
Soleneth - Theme Configuration Sanitization
Validates and normalizes UI theme identifiers, custom color overrides,
and user-saved theme presets stored under config["ui"].
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

VALID_BASE_MODES = ("auto", "dark", "light")
VALID_STANDARD_THEMES = ("system", "dark", "light", "custom")

MAX_CUSTOM_PRESETS = 50
MAX_PRESET_NAME_LEN = 40

ALLOWED_THEME_COLOR_KEYS = (
    # Core surfaces
    "bg_core",
    "bg_panel",
    "bg_card",
    "bg_input",
    # Core text
    "text_main",
    "text_secondary",
    "text_dim",
    # Core accents & borders
    "win_accent",
    "border_subtle",
    "accent_cyan",
    "accent_emerald",
    "accent_amber",
    "accent_rose",
    # Core status
    "status_green",
    "status_yellow",
    "status_red",
    # Optional advanced overrides
    "bg_hover",
    "bg_elevated",
    "bg_deep",
    "text_bright",
    "win_accent_hover",
    "border_focus",
    "status_gray",
)

_ALLOWED_COLOR_KEY_SET = frozenset(ALLOWED_THEME_COLOR_KEYS)
_HEX_SHORT_RE = re.compile(r"^#([0-9a-fA-F]{3})$")
_HEX_FULL_RE = re.compile(r"^#([0-9a-fA-F]{6})$")
_PRESET_SLUG_RE = re.compile(r"^[a-zA-Z0-9_-]{1,64}$")
_NON_SLUG_RE = re.compile(r"[^a-z0-9_-]+")


def normalize_hex_color(value: Any) -> Optional[str]:
    """Accepts #rgb (expanded to #rrggbb) or #rrggbb (lowercased). Returns None if invalid."""
    if not isinstance(value, str):
        return None
    s = value.strip()
    m_full = _HEX_FULL_RE.match(s)
    if m_full:
        return f"#{m_full.group(1).lower()}"
    m_short = _HEX_SHORT_RE.match(s)
    if m_short:
        chars = m_short.group(1).lower()
        return f"#{chars[0]}{chars[0]}{chars[1]}{chars[1]}{chars[2]}{chars[2]}"
    return None


def _normalize_base_mode(raw: Any) -> str:
    val = str(raw or "auto").strip().lower()
    return val if val in VALID_BASE_MODES else "auto"


def _slugify_preset_name(name: str) -> str:
    slug = _NON_SLUG_RE.sub("_", name.strip().lower()).strip("_")
    if not slug:
        slug = "preset"
    return f"user_{slug}"[:64]


def sanitize_ui_theme_id(raw: Any) -> str:
    """
    Allows 'system', 'dark', 'light', 'custom', or 'preset:<slug>'
    where <slug> matches ^[a-zA-Z0-9_-]{1,64}$. Falls back to 'system'.
    """
    if not isinstance(raw, str):
        return "system"
    val = raw.strip()
    low = val.lower()
    if low in VALID_STANDARD_THEMES:
        return low
    if low.startswith("preset:"):
        slug = val[7:].strip()
        if _PRESET_SLUG_RE.match(slug):
            return f"preset:{slug}"
    return "system"


def sanitize_custom_theme(raw: Any) -> Dict[str, Any]:
    """
    Returns {'base': 'auto'|'dark'|'light', 'colors': {valid_key: '#rrggbb', ...}}.
    Gracefully accepts either nested {'base': ..., 'colors': {...}} or flat {key: '#rrggbb'}.
    """
    if not isinstance(raw, dict):
        return {"base": "auto", "colors": {}}

    base = _normalize_base_mode(raw.get("base"))
    raw_colors = raw.get("colors") if isinstance(raw.get("colors"), dict) else raw

    clean_colors: Dict[str, str] = {}
    if isinstance(raw_colors, dict):
        for k, v in raw_colors.items():
            if not isinstance(k, str):
                continue
            if k not in _ALLOWED_COLOR_KEY_SET:
                continue
            hex_val = normalize_hex_color(v)
            if hex_val is not None:
                clean_colors[k] = hex_val

    return {"base": base, "colors": clean_colors}


def sanitize_custom_theme_presets(raw: Any) -> List[Dict[str, Any]]:
    """
    Validates a list (max 50) of user theme presets:
    {'id': str, 'name': str, 'base': str, 'colors': dict}.
    Deduplicates IDs, trims names to 1-40 chars, and drops empty entries.
    """
    if not isinstance(raw, list):
        return []

    seen_ids = set()
    presets: List[Dict[str, Any]] = []

    for item in raw:
        if len(presets) >= MAX_CUSTOM_PRESETS:
            break
        if not isinstance(item, dict):
            continue

        raw_name = item.get("name")
        if not isinstance(raw_name, str):
            continue
        name = raw_name.strip()[:MAX_PRESET_NAME_LEN].strip()
        if not name:
            continue

        sanitized = sanitize_custom_theme(item)
        if not sanitized["colors"]:
            continue

        raw_id = item.get("id")
        if isinstance(raw_id, str) and _PRESET_SLUG_RE.match(raw_id.strip()):
            base_id = raw_id.strip()
        else:
            base_id = _slugify_preset_name(name)

        preset_id = base_id
        suffix = 2
        while preset_id in seen_ids:
            suffix_str = f"_{suffix}"
            preset_id = f"{base_id[:64 - len(suffix_str)]}{suffix_str}"
            suffix += 1
        seen_ids.add(preset_id)

        presets.append({
            "id": preset_id,
            "name": name,
            "base": sanitized["base"],
            "colors": sanitized["colors"],
        })

    return presets


# ---------------------------------------------------------------------------
# Cross-Surface Theme Resolution (Overlay / Companion / Game Panels)
# ---------------------------------------------------------------------------

BUILTIN_THEME_PRESETS: Dict[str, Dict[str, Any]] = {
    "windows_dark": {
        "name": "Windows Dark",
        "base": "dark",
        "colors": {
            "bg_core": "#202020",
            "bg_panel": "#262626",
            "bg_card": "#2d2d2d",
            "bg_input": "#1f1f1f",
            "bg_hover": "#383838",
            "bg_elevated": "#1e293b",
            "bg_deep": "#0f172a",
            "border_subtle": "#3d3d3d",
            "border_focus": "#0078d4",
            "win_accent": "#0078d4",
            "win_accent_hover": "#1084d8",
            "status_green": "#107c41",
            "status_yellow": "#d83b01",
            "status_red": "#e81123",
            "status_gray": "#767676",
            "text_main": "#ffffff",
            "text_secondary": "#cbd5e1",
            "text_dim": "#a6a6a6",
            "text_bright": "#ffffff",
            "accent_cyan": "#38bdf8",
            "accent_emerald": "#34d399",
            "accent_amber": "#fbbf24",
            "accent_rose": "#fca5a5",
        },
    },
    "windows_light": {
        "name": "Windows Light",
        "base": "light",
        "colors": {
            "bg_core": "#f1f5f9",
            "bg_panel": "#f8fafc",
            "bg_card": "#ffffff",
            "bg_input": "#ffffff",
            "bg_hover": "#e2e8f0",
            "bg_elevated": "#f1f5f9",
            "bg_deep": "#e2e8f0",
            "border_subtle": "#cbd5e1",
            "border_focus": "#0078d4",
            "win_accent": "#0078d4",
            "win_accent_hover": "#0066b4",
            "status_green": "#107c41",
            "status_yellow": "#d83b01",
            "status_red": "#e81123",
            "status_gray": "#767676",
            "text_main": "#0f172a",
            "text_secondary": "#1e293b",
            "text_dim": "#475569",
            "text_bright": "#020617",
            "accent_cyan": "#0369a1",
            "accent_emerald": "#047857",
            "accent_amber": "#b45309",
            "accent_rose": "#b91c1c",
        },
    },
    "midnight_slate": {
        "name": "Midnight Slate",
        "base": "dark",
        "colors": {
            "bg_core": "#0f172a",
            "bg_panel": "#162033",
            "bg_card": "#1e293b",
            "bg_input": "#0b1220",
            "border_subtle": "#334155",
            "win_accent": "#38bdf8",
            "status_green": "#10b981",
            "status_yellow": "#f59e0b",
            "status_red": "#ef4444",
            "text_main": "#f1f5f9",
            "text_secondary": "#cbd5e1",
            "text_dim": "#94a3b8",
            "accent_cyan": "#38bdf8",
            "accent_emerald": "#34d399",
            "accent_amber": "#fbbf24",
            "accent_rose": "#fb7185",
        },
    },
    "cyberpunk_neon": {
        "name": "Cyberpunk Pink",
        "base": "dark",
        "colors": {
            "bg_core": "#0b0c15",
            "bg_panel": "#131524",
            "bg_card": "#1a1d30",
            "bg_input": "#090a12",
            "border_subtle": "#2f2a52",
            "win_accent": "#e11d8f",
            "status_green": "#06d6a0",
            "status_yellow": "#facc15",
            "status_red": "#ff4d6d",
            "text_main": "#f5f3ff",
            "text_secondary": "#d8b4fe",
            "text_dim": "#9ca3c9",
            "accent_cyan": "#00d2ff",
            "accent_emerald": "#06d6a0",
            "accent_amber": "#facc15",
            "accent_rose": "#ff4d6d",
        },
    },
    "cyberpunk_blue": {
        "name": "Cyberpunk Blue",
        "base": "dark",
        "colors": {
            "bg_core": "#080b12",
            "bg_panel": "#0e1422",
            "bg_card": "#141d30",
            "bg_input": "#060910",
            "border_subtle": "#1f3554",
            "win_accent": "#00b4ff",
            "status_green": "#06d6a0",
            "status_yellow": "#facc15",
            "status_red": "#ff4d6d",
            "text_main": "#eef6ff",
            "text_secondary": "#b8d4f0",
            "text_dim": "#7a95b5",
            "accent_cyan": "#00e5ff",
            "accent_emerald": "#06d6a0",
            "accent_amber": "#fbbf24",
            "accent_rose": "#ff4d6d",
        },
    },
    "warm_parchment": {
        "name": "Warm Parchment",
        "base": "light",
        "colors": {
            "bg_core": "#f4ede2",
            "bg_panel": "#faf6ef",
            "bg_card": "#fffdf9",
            "bg_input": "#ffffff",
            "border_subtle": "#d6cab8",
            "win_accent": "#b45309",
            "status_green": "#15803d",
            "status_yellow": "#c2410c",
            "status_red": "#b91c1c",
            "text_main": "#231914",
            "text_secondary": "#43342b",
            "text_dim": "#6b5a4e",
            "accent_cyan": "#0f766e",
            "accent_emerald": "#15803d",
            "accent_amber": "#b45309",
            "accent_rose": "#be123c",
        },
    },
    "rose_blossom": {
        "name": "Rose Blossom",
        "base": "light",
        "colors": {
            "bg_core": "#fdf2f8",
            "bg_panel": "#fce7f3",
            "bg_card": "#ffffff",
            "bg_input": "#ffffff",
            "border_subtle": "#f3c6dd",
            "win_accent": "#db2777",
            "status_green": "#15803d",
            "status_yellow": "#c2410c",
            "status_red": "#be123c",
            "text_main": "#3b1025",
            "text_secondary": "#6b2145",
            "text_dim": "#8c4a6b",
            "accent_cyan": "#0369a1",
            "accent_emerald": "#047857",
            "accent_amber": "#b45309",
            "accent_rose": "#be123c",
        },
    },
    "lavender_mist": {
        "name": "Lavender Mist",
        "base": "light",
        "colors": {
            "bg_core": "#f5f3ff",
            "bg_panel": "#ede9fe",
            "bg_card": "#ffffff",
            "bg_input": "#ffffff",
            "border_subtle": "#d8ccfb",
            "win_accent": "#7c3aed",
            "status_green": "#15803d",
            "status_yellow": "#c2410c",
            "status_red": "#b91c1c",
            "text_main": "#1e1238",
            "text_secondary": "#3e2a66",
            "text_dim": "#65528a",
            "accent_cyan": "#0369a1",
            "accent_emerald": "#047857",
            "accent_amber": "#b45309",
            "accent_rose": "#be123c",
        },
    },
    "arctic_sky": {
        "name": "Arctic Sky",
        "base": "light",
        "colors": {
            "bg_core": "#eef6fb",
            "bg_panel": "#e3f0f8",
            "bg_card": "#ffffff",
            "bg_input": "#ffffff",
            "border_subtle": "#bfd9ea",
            "win_accent": "#0284c7",
            "status_green": "#15803d",
            "status_yellow": "#c2410c",
            "status_red": "#be123c",
            "text_main": "#0c2438",
            "text_secondary": "#244763",
            "text_dim": "#4b6b84",
            "accent_cyan": "#0369a1",
            "accent_emerald": "#047857",
            "accent_amber": "#b45309",
            "accent_rose": "#be123c",
        },
    },
    "royal_amethyst": {
        "name": "Royal Amethyst",
        "base": "dark",
        "colors": {
            "bg_core": "#140e24",
            "bg_panel": "#1c1433",
            "bg_card": "#251b42",
            "bg_input": "#0f0a1c",
            "border_subtle": "#3e2f66",
            "win_accent": "#a855f7",
            "status_green": "#10b981",
            "status_yellow": "#f59e0b",
            "status_red": "#f43f5e",
            "text_main": "#f5f3ff",
            "text_secondary": "#ddd6fe",
            "text_dim": "#a799cc",
            "accent_cyan": "#38bdf8",
            "accent_emerald": "#34d399",
            "accent_amber": "#fbbf24",
            "accent_rose": "#f472b6",
        },
    },
    "emerald_forest": {
        "name": "Emerald Forest",
        "base": "dark",
        "colors": {
            "bg_core": "#0d1915",
            "bg_panel": "#12221c",
            "bg_card": "#182d25",
            "bg_input": "#09130f",
            "border_subtle": "#28463a",
            "win_accent": "#10b981",
            "status_green": "#22c55e",
            "status_yellow": "#eab308",
            "status_red": "#f43f5e",
            "text_main": "#ecfdf5",
            "text_secondary": "#a7f3d0",
            "text_dim": "#7fa896",
            "accent_cyan": "#2dd4bf",
            "accent_emerald": "#34d399",
            "accent_amber": "#fbbf24",
            "accent_rose": "#fda4af",
        },
    },
    "solarized_dark": {
        "name": "Solarized Dark",
        "base": "dark",
        "colors": {
            "bg_core": "#002b36",
            "bg_panel": "#073642",
            "bg_card": "#0a404e",
            "bg_input": "#00212b",
            "border_subtle": "#1e5160",
            "win_accent": "#268bd2",
            "status_green": "#859900",
            "status_yellow": "#b58900",
            "status_red": "#dc322f",
            "text_main": "#eee8d5",
            "text_secondary": "#d3cbb7",
            "text_dim": "#93a1a1",
            "accent_cyan": "#2aa198",
            "accent_emerald": "#859900",
            "accent_amber": "#b58900",
            "accent_rose": "#d33682",
        },
    },
    "high_contrast": {
        "name": "High Contrast Dark",
        "base": "dark",
        "colors": {
            "bg_core": "#000000",
            "bg_panel": "#0a0a0a",
            "bg_card": "#121212",
            "bg_input": "#000000",
            "border_subtle": "#64748b",
            "win_accent": "#38bdf8",
            "status_green": "#22c55e",
            "status_yellow": "#facc15",
            "status_red": "#ff4d4f",
            "text_main": "#ffffff",
            "text_secondary": "#e2e8f0",
            "text_dim": "#cbd5e1",
            "accent_cyan": "#7dd3fc",
            "accent_emerald": "#4ade80",
            "accent_amber": "#fde047",
            "accent_rose": "#fca5a5",
        },
    },
}

_PAYLOAD_EXTRA_KEYS = ("bg_glass", "win_accent_glow", "accent_violet")
_ALLOWED_PAYLOAD_TOKEN_KEYS = _ALLOWED_COLOR_KEY_SET | frozenset(_PAYLOAD_EXTRA_KEYS)
_RGBA_RE = re.compile(
    r"^rgba\(\s*(\d{1,3})\s*,\s*(\d{1,3})\s*,\s*(\d{1,3})\s*,\s*(0|1|0?\.\d+)\s*\)$"
)


def _hex_to_rgb(hex_color: str) -> tuple[int, int, int]:
    hx = normalize_hex_color(hex_color) or "#202020"
    return int(hx[1:3], 16), int(hx[3:5], 16), int(hx[5:7], 16)


def _rgb_to_hex(r: float, g: float, b: float) -> str:
    def _clamp(v: float) -> int:
        return max(0, min(255, int(round(v))))
    return f"#{_clamp(r):02x}{_clamp(g):02x}{_clamp(b):02x}"


def _relative_luminance(hex_color: str) -> float:
    r, g, b = _hex_to_rgb(hex_color)

    def _chan(c: int) -> float:
        s = c / 255.0
        return s / 12.92 if s <= 0.03928 else ((s + 0.055) / 1.055) ** 2.4

    return 0.2126 * _chan(r) + 0.7152 * _chan(g) + 0.0722 * _chan(b)


def _shift_lightness(hex_color: str, delta: float) -> str:
    import colorsys

    r, g, b = _hex_to_rgb(hex_color)
    h, l, s = colorsys.rgb_to_hls(r / 255.0, g / 255.0, b / 255.0)
    next_l = max(0.0, min(1.0, l + delta))
    nr, ng, nb = colorsys.hls_to_rgb(h, next_l, s)
    return _rgb_to_hex(nr * 255.0, ng * 255.0, nb * 255.0)


def _rgba(hex_color: str, alpha: float) -> str:
    r, g, b = _hex_to_rgb(hex_color)
    return f"rgba({r}, {g}, {b}, {alpha})"


def _build_derived_tokens(
    raw_colors: Dict[str, Any], base_pref: str = "auto", preset_id: Optional[str] = None
) -> tuple[str, Dict[str, str]]:
    sanitized = sanitize_custom_theme({"base": base_pref, "colors": raw_colors})
    raw = sanitized["colors"]
    bp = sanitized["base"]
    if bp in ("light", "dark"):
        resolved_base = bp
    else:
        resolved_base = "light" if _relative_luminance(raw.get("bg_core", "#202020")) >= 0.4 else "dark"

    fallback = BUILTIN_THEME_PRESETS["windows_light" if resolved_base == "light" else "windows_dark"]["colors"]
    is_light = resolved_base == "light"

    tokens: Dict[str, str] = {}
    for k in ALLOWED_THEME_COLOR_KEYS:
        if k in raw:
            tokens[k] = raw[k]
        elif k in fallback:
            tokens[k] = fallback[k]

    # Auto-derive advanced tokens only when not explicitly set
    tokens["bg_hover"] = raw.get("bg_hover") or _shift_lightness(tokens["bg_card"], -0.07 if is_light else 0.06)
    tokens["bg_elevated"] = raw.get("bg_elevated") or _shift_lightness(tokens["bg_panel"], -0.03 if is_light else 0.04)
    tokens["bg_deep"] = raw.get("bg_deep") or _shift_lightness(tokens["bg_core"], -0.06 if is_light else -0.05)
    tokens["text_bright"] = raw.get("text_bright") or (_shift_lightness(tokens["text_main"], -0.05) if is_light else "#ffffff")
    tokens["win_accent_hover"] = raw.get("win_accent_hover") or _shift_lightness(tokens["win_accent"], -0.07 if is_light else 0.07)
    tokens["border_focus"] = raw.get("border_focus") or tokens["win_accent"]
    tokens["status_gray"] = raw.get("status_gray") or _shift_lightness(tokens["text_dim"], 0.08 if is_light else -0.10)

    tokens["win_accent_glow"] = _rgba(tokens["win_accent"], 0.22 if is_light else 0.32)
    tokens["bg_glass"] = _rgba(tokens["bg_deep"], 0.92 if is_light else 0.78)
    accent_violet = "#7c3aed" if is_light else "#c084fc"
    if preset_id == "warm_parchment":
        accent_violet = "#6d28d9"
    elif preset_id == "rose_blossom":
        accent_violet = "#9333ea"
    elif preset_id in ("lavender_mist", "arctic_sky"):
        accent_violet = "#6d28d9"
    elif preset_id in ("cyberpunk_neon", "royal_amethyst"):
        accent_violet = "#c084fc"
    elif preset_id == "cyberpunk_blue":
        accent_violet = "#a78bfa"
    tokens["accent_violet"] = accent_violet

    return resolved_base, tokens


def resolve_active_theme_payload(ui_cfg: Optional[Dict[str, Any]], windows_is_dark: bool = True) -> Dict[str, Any]:
    """
    Resolves config['ui'] into a canonical cross-surface payload for Overlay,
    Companion Deck, and sandboxed Game Panels.
    """
    cfg = ui_cfg if isinstance(ui_cfg, dict) else {}
    pref = sanitize_ui_theme_id(cfg.get("theme", "system"))
    custom_theme = sanitize_custom_theme(cfg.get("custom_theme"))
    user_presets = sanitize_custom_theme_presets(cfg.get("custom_theme_presets"))

    if pref.startswith("preset:"):
        target_id = pref[7:]
        user_match = next((p for p in user_presets if p["id"] == target_id), None)
        builtin_match = BUILTIN_THEME_PRESETS.get(target_id) if user_match is None else None
        match = user_match or builtin_match
        if match is not None:
            resolved_base, tokens = _build_derived_tokens(
                match["colors"], base_pref=match.get("base", "auto"), preset_id=target_id
            )
            return {
                "theme": resolved_base,
                "pref": f"preset:{target_id}",
                "label": match["name"],
                "is_custom": True,
                "tokens": tokens,
            }
        # Unknown/deleted preset: fall back to custom_theme if populated, else dark
        if custom_theme["colors"]:
            resolved_base, tokens = _build_derived_tokens(custom_theme["colors"], base_pref=custom_theme["base"])
            return {
                "theme": resolved_base,
                "pref": "custom",
                "label": "Custom Theme",
                "is_custom": True,
                "tokens": tokens,
            }
        return {
            "theme": "dark",
            "pref": "dark",
            "label": "Dark Theme",
            "is_custom": False,
            "tokens": None,
        }

    if pref == "custom":
        resolved_base, tokens = _build_derived_tokens(custom_theme["colors"], base_pref=custom_theme["base"])
        return {
            "theme": resolved_base,
            "pref": "custom",
            "label": "Custom Theme",
            "is_custom": True,
            "tokens": tokens,
        }

    if pref == "light":
        _, tokens = _build_derived_tokens(BUILTIN_THEME_PRESETS["windows_light"]["colors"], base_pref="light")
        return {"theme": "light", "pref": "light", "label": "Light Theme", "is_custom": False, "tokens": tokens}
    if pref == "dark":
        _, tokens = _build_derived_tokens(BUILTIN_THEME_PRESETS["windows_dark"]["colors"], base_pref="dark")
        return {"theme": "dark", "pref": "dark", "label": "Dark Theme", "is_custom": False, "tokens": tokens}

    resolved_base = "dark" if windows_is_dark else "light"
    preset_key = "windows_dark" if resolved_base == "dark" else "windows_light"
    _, tokens = _build_derived_tokens(BUILTIN_THEME_PRESETS[preset_key]["colors"], base_pref=resolved_base)
    return {
        "theme": resolved_base,
        "pref": "system",
        "label": f"System ({'Light' if resolved_base == 'light' else 'Dark'})",
        "is_custom": False,
        "tokens": tokens,
    }


def sanitize_theme_payload(raw: Any) -> Optional[Dict[str, Any]]:
    """Validates a live cross-surface theme payload sent from JS."""
    if not isinstance(raw, dict):
        return None
    mode = "light" if str(raw.get("theme", "")).strip().lower() == "light" else "dark"
    is_custom = bool(raw.get("is_custom", False))
    pref = sanitize_ui_theme_id(raw.get("pref", mode))
    raw_label = raw.get("label")
    label = raw_label.strip()[:60] if isinstance(raw_label, str) and raw_label.strip() else mode.title()

    clean_tokens: Optional[Dict[str, str]] = None
    if isinstance(raw.get("tokens"), dict):
        clean_tokens = {}
        for k, v in raw["tokens"].items():
            if not isinstance(k, str) or k not in _ALLOWED_PAYLOAD_TOKEN_KEYS or not isinstance(v, str):
                continue
            s = v.strip()
            hx = normalize_hex_color(s)
            if hx is not None:
                clean_tokens[k] = hx
            elif _RGBA_RE.match(s):
                clean_tokens[k] = s
        if not clean_tokens:
            clean_tokens = None
            is_custom = False

    return {
        "theme": mode,
        "pref": pref,
        "label": label,
        "is_custom": is_custom,
        "tokens": clean_tokens,
    }
