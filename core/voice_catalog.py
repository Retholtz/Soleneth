"""
Soleneth - Modular Voice Catalog & Preview WAV Cache
Fetches, normalizes, and caches the 2,000+ Gemini prebuilt voices from
GET /v1beta/voices (`client.voices.list`), while preserving full backward
compatibility with the 30 classic Studio voices.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
import threading
import time
import wave
from typing import Any, Dict, List, Optional, Tuple

from core.logger import get_logger
from core.paths import user_data_path

logger = get_logger("VoiceCatalog")

VOICE_CATALOG_TTL_SECONDS = 7 * 24 * 60 * 60  # 7 days
VOICE_PREVIEW_SAMPLE_RATE = 24000

STUDIO_CLASSIC_RAW: List[Dict[str, str]] = [
    {"name": "Achernar", "trait": "Soft", "gender": "Female"},
    {"name": "Achird", "trait": "Friendly", "gender": "Male"},
    {"name": "Algenib", "trait": "Gravelly", "gender": "Male"},
    {"name": "Algieba", "trait": "Smooth", "gender": "Male"},
    {"name": "Alnilam", "trait": "Firm", "gender": "Male"},
    {"name": "Aoede", "trait": "Breezy", "gender": "Female"},
    {"name": "Autonoe", "trait": "Bright", "gender": "Female"},
    {"name": "Callirrhoe", "trait": "Easy-going", "gender": "Female"},
    {"name": "Charon", "trait": "Informative", "gender": "Male"},
    {"name": "Despina", "trait": "Smooth", "gender": "Female"},
    {"name": "Enceladus", "trait": "Breathy", "gender": "Male"},
    {"name": "Erinome", "trait": "Clear", "gender": "Female"},
    {"name": "Fenrir", "trait": "Excitable", "gender": "Male"},
    {"name": "Gacrux", "trait": "Mature", "gender": "Male"},
    {"name": "Iapetus", "trait": "Clear", "gender": "Male"},
    {"name": "Kore", "trait": "Firm", "gender": "Female"},
    {"name": "Laomedeia", "trait": "Upbeat", "gender": "Female"},
    {"name": "Leda", "trait": "Youthful", "gender": "Female"},
    {"name": "Orus", "trait": "Firm", "gender": "Male"},
    {"name": "Puck", "trait": "Upbeat", "gender": "Male"},
    {"name": "Pulcherrima", "trait": "Forward", "gender": "Female"},
    {"name": "Rasalgethi", "trait": "Informative", "gender": "Male"},
    {"name": "Sadachbia", "trait": "Lively", "gender": "Male"},
    {"name": "Sadaltager", "trait": "Knowledgeable", "gender": "Male"},
    {"name": "Schedar", "trait": "Even", "gender": "Male"},
    {"name": "Sulafat", "trait": "Warm", "gender": "Female"},
    {"name": "Umbriel", "trait": "Easy-going", "gender": "Male"},
    {"name": "Vindemiatrix", "trait": "Gentle", "gender": "Female"},
    {"name": "Zephyr", "trait": "Bright", "gender": "Female"},
    {"name": "Zubenelgenubi", "trait": "Casual", "gender": "Male"},
]

STUDIO_CLASSIC_BY_ID: Dict[str, Dict[str, str]] = {
    item["name"].lower(): item for item in STUDIO_CLASSIC_RAW
}

LANGUAGE_BASE_NAMES: Dict[str, str] = {
    "am": "Amharic",
    "ar": "Arabic",
    "bg": "Bulgarian",
    "bn": "Bengali",
    "ca": "Catalan",
    "cs": "Czech",
    "da": "Danish",
    "de": "German",
    "el": "Greek",
    "en": "English",
    "es": "Spanish",
    "et": "Estonian",
    "fa": "Persian",
    "fi": "Finnish",
    "fil": "Filipino",
    "fr": "French",
    "gu": "Gujarati",
    "he": "Hebrew",
    "hi": "Hindi",
    "hr": "Croatian",
    "hu": "Hungarian",
    "id": "Indonesian",
    "it": "Italian",
    "ja": "Japanese",
    "jv": "Javanese",
    "kn": "Kannada",
    "ko": "Korean",
    "lt": "Lithuanian",
    "lv": "Latvian",
    "ml": "Malayalam",
    "mr": "Marathi",
    "ms": "Malay",
    "nb": "Norwegian",
    "nl": "Dutch",
    "no": "Norwegian",
    "pa": "Punjabi",
    "pl": "Polish",
    "pt": "Portuguese",
    "ro": "Romanian",
    "ru": "Russian",
    "sk": "Slovak",
    "sl": "Slovenian",
    "sr": "Serbian",
    "sv": "Swedish",
    "sw": "Swahili",
    "ta": "Tamil",
    "te": "Telugu",
    "th": "Thai",
    "tr": "Turkish",
    "uk": "Ukrainian",
    "ur": "Urdu",
    "vi": "Vietnamese",
    "zh": "Chinese",
}

REGION_OVERRIDES: Dict[str, str] = {
    "001": "Global",
    "419": "Latin America",
}

_CATALOG_LOCK = threading.RLock()
_MEMORY_CATALOG: Optional[Dict[str, Any]] = None


def get_voice_catalog_cache_path() -> str:
    """Returns %LOCALAPPDATA%\\Soleneth\\voice_catalog_cache.json (with dev fallback if LOCALAPPDATA unset)."""
    local_app = os.environ.get("LOCALAPPDATA")
    if local_app:
        cache_dir = os.path.join(local_app, "Soleneth")
        os.makedirs(cache_dir, exist_ok=True)
        return os.path.join(cache_dir, "voice_catalog_cache.json")
    return user_data_path("voice_catalog_cache.json")


def get_voice_previews_dir() -> str:
    """Returns %LOCALAPPDATA%\\Soleneth\\voice_previews directory path."""
    local_app = os.environ.get("LOCALAPPDATA")
    if local_app:
        pdir = os.path.join(local_app, "Soleneth", "voice_previews")
    else:
        pdir = user_data_path("voice_previews")
    os.makedirs(pdir, exist_ok=True)
    return pdir


def sanitize_preview_filename(voice_id: str) -> str:
    """Sanitizes a voice ID into a safe filesystem filename stem."""
    clean = re.sub(r"[^a-zA-Z0-9._-]+", "_", str(voice_id or "").strip().lower()).strip("._")
    return clean or "default_voice"


def get_cached_preview_wav_path(voice_id: str) -> str:
    """Returns the full WAV path for a cached default-accent voice preview."""
    return os.path.join(get_voice_previews_dir(), f"{sanitize_preview_filename(voice_id)}.wav")


def read_wav_pcm_24k(path: str) -> Optional[bytes]:
    """Reads raw 16-bit mono 24 kHz PCM frames from a cached preview WAV file."""
    if not path or not os.path.isfile(path):
        return None
    try:
        with wave.open(path, "rb") as wf:
            if wf.getnchannels() != 1 or wf.getsampwidth() != 2 or wf.getframerate() != VOICE_PREVIEW_SAMPLE_RATE:
                return None
            frames = wf.readframes(wf.getnframes())
            return frames if frames else None
    except Exception:
        return None


def write_wav_pcm_24k_atomic(path: str, pcm_bytes: bytes) -> bool:
    """Atomically writes 24 kHz 16-bit mono PCM bytes to a WAV file."""
    if not path or not pcm_bytes:
        return False
    parent = os.path.dirname(os.path.abspath(path))
    os.makedirs(parent, exist_ok=True)
    tmp_path = None
    try:
        with tempfile.NamedTemporaryFile("wb", dir=parent, delete=False, suffix=".wav.tmp") as tf:
            tmp_path = tf.name
        with wave.open(tmp_path, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(VOICE_PREVIEW_SAMPLE_RATE)
            wf.writeframes(pcm_bytes)
        os.replace(tmp_path, path)
        tmp_path = None
        return True
    except Exception as exc:
        logger.debug(f"[VOICE_CATALOG] Failed caching preview WAV '{path}': {exc}")
        return False
    finally:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except Exception:
                pass


def format_language_label(language_code: Optional[str]) -> str:
    """Formats a BCP-47 language code like 'en-US' into 'English (US)'."""
    code = str(language_code or "").strip()
    if not code:
        return "Multilingual"
    parts = code.replace("_", "-").split("-")
    lang = parts[0].lower()
    base = LANGUAGE_BASE_NAMES.get(lang, lang.upper())
    if len(parts) > 1 and parts[1]:
        reg = REGION_OVERRIDES.get(parts[1], parts[1].upper())
        return f"{base} ({reg})"
    return base


def _normalize_gender(raw_gender: Any) -> str:
    g = str(raw_gender or "").strip().lower()
    if g in ("female", "feminine", "female-sounding", "woman"):
        return "Feminine"
    if g in ("male", "masculine", "male-sounding", "man"):
        return "Masculine"
    if g in ("neutral", "non-binary", "nonbinary", "other"):
        return "Neutral"
    return "Neutral" if not g else g.capitalize()


def _normalize_pitch(raw_pitch: Any) -> str:
    p = str(raw_pitch or "").strip().lower().replace("_", "-")
    mapping = {
        "deep": "Deep",
        "low": "Low",
        "lower-middle": "Medium-low",
        "medium-low": "Medium-low",
        "medium": "Medium",
        "medium-high": "Medium-high",
        "upper-middle": "Medium-high",
        "high": "High",
        "very-high": "Very high",
        "very high": "Very high",
    }
    return mapping.get(p, p.capitalize() if p else "Medium")


def _split_multi_descriptor(raw_val: Any) -> List[str]:
    text = str(raw_val or "").strip()
    if not text:
        return []
    out: List[str] = []
    seen = set()
    for chunk in re.split(r"\s*\|\s*|,\s*", text):
        c = chunk.strip()
        if c and c.lower() not in seen:
            seen.add(c.lower())
            out.append(c)
    return out


def _extract_styles(raw_persona: Any) -> List[str]:
    """Extracts clean primary style/persona tags from API `persona` strings."""
    text = str(raw_persona or "").strip()
    if not text:
        return []
    out: List[str] = []
    seen = set()
    for segment in text.split("|"):
        seg = segment.strip()
        if not seg:
            continue
        # Strip parenthetical role detail for high-level style pill, e.g.
        # "Educational Tutor (Professor)" -> "Educational Tutor"
        base = re.sub(r"\s*\([^)]*\)\s*", " ", seg).strip()
        for piece in base.split("/"):
            p = piece.strip()
            if p and p.lower() not in seen:
                seen.add(p.lower())
                out.append(p)
    return out


def _obj_get(obj: Any, attr: str, default: Any = None) -> Any:
    if isinstance(obj, dict):
        return obj.get(attr, default)
    return getattr(obj, attr, default)


def normalize_voice_record(raw_voice: Any) -> Optional[Dict[str, Any]]:
    """Normalizes a google.genai Voice object (or dict) into the UI catalog schema."""
    raw_id = str(_obj_get(raw_voice, "id") or _obj_get(raw_voice, "name") or "").strip()
    display_name = str(_obj_get(raw_voice, "display_name") or raw_id).strip()
    if not raw_id and not display_name:
        return None
    if not raw_id:
        raw_id = display_name

    classic_info = STUDIO_CLASSIC_BY_ID.get(raw_id.lower()) or STUDIO_CLASSIC_BY_ID.get(display_name.lower())
    is_classic = classic_info is not None

    # Keep canonical Studio Classic capitalization on id when matched so existing configs match seamlessly
    canonical_id = classic_info["name"] if classic_info else raw_id
    if is_classic:
        display_name = classic_info["name"]

    lang_code = str(_obj_get(raw_voice, "language_code") or "").strip()
    if not lang_code:
        langs = _obj_get(raw_voice, "language_codes")
        if isinstance(langs, (list, tuple)) and langs:
            lang_code = str(langs[0] or "").strip()
    if not lang_code and is_classic:
        lang_code = "en-US"

    accent = str(_obj_get(raw_voice, "accent") or "").strip()
    gender = _normalize_gender(_obj_get(raw_voice, "gender") or (classic_info["gender"] if classic_info else ""))
    pitch = _normalize_pitch(_obj_get(raw_voice, "pitch") or "medium")
    persona = str(_obj_get(raw_voice, "persona") or "").strip()
    styles = _extract_styles(persona)
    contexts = _split_multi_descriptor(_obj_get(raw_voice, "contexts") or _obj_get(raw_voice, "context"))
    if not contexts and is_classic:
        contexts = ["Studio Classics"]
    description = str(_obj_get(raw_voice, "description") or "").strip()
    if not description and classic_info:
        description = f"{classic_info['trait']} studio voice."

    return {
        "id": canonical_id,
        "api_id": raw_id,
        "display_name": display_name,
        "language_code": lang_code,
        "language_label": format_language_label(lang_code),
        "accent": accent,
        "gender": gender,
        "pitch": pitch,
        "persona": persona,
        "styles": styles,
        "contexts": contexts,
        "description": description,
        "is_studio_classic": is_classic,
        "trait": classic_info["trait"] if classic_info else (styles[0] if styles else pitch),
    }


def build_studio_classics_fallback() -> List[Dict[str, Any]]:
    """Returns the 30 classic Studio voices normalized as an offline fallback catalog."""
    out: List[Dict[str, Any]] = []
    for item in STUDIO_CLASSIC_RAW:
        out.append({
            "id": item["name"],
            "api_id": item["name"].lower(),
            "display_name": item["name"],
            "language_code": "en-US",
            "language_label": "English (US)",
            "accent": "General American",
            "gender": _normalize_gender(item["gender"]),
            "pitch": "Medium",
            "persona": item["trait"],
            "styles": [item["trait"]],
            "contexts": ["Conversational", "Content & Media"],
            "description": f"{item['trait']} studio voice.",
            "is_studio_classic": True,
            "trait": item["trait"],
        })
    return out


def _merge_studio_classics(voices: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Ensures all 30 Studio Classic voices are present and tagged in the catalog."""
    by_low: Dict[str, Dict[str, Any]] = {}
    ordered: List[Dict[str, Any]] = []
    for v in voices:
        if not isinstance(v, dict):
            continue
        vid = str(v.get("id") or "").strip()
        if not vid:
            continue
        low = vid.lower()
        if low in by_low:
            continue
        by_low[low] = v
        ordered.append(v)

    for classic in build_studio_classics_fallback():
        low = classic["id"].lower()
        if low not in by_low:
            by_low[low] = classic
            ordered.append(classic)
        else:
            by_low[low]["is_studio_classic"] = True
            if not by_low[low].get("trait"):
                by_low[low]["trait"] = classic["trait"]
    return ordered


def _load_disk_cache(cache_path: str) -> Optional[Dict[str, Any]]:
    if not os.path.isfile(cache_path):
        return None
    try:
        with open(cache_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict) and isinstance(data.get("voices"), list) and data["voices"]:
            return data
    except Exception as exc:
        logger.debug(f"[VOICE_CATALOG] Failed reading cache '{cache_path}': {exc}")
    return None


def _save_disk_cache_atomic(cache_path: str, payload: Dict[str, Any]) -> None:
    parent = os.path.dirname(os.path.abspath(cache_path))
    os.makedirs(parent, exist_ok=True)
    tmp_path = None
    try:
        with tempfile.NamedTemporaryFile("w", dir=parent, delete=False, suffix=".tmp", encoding="utf-8") as tf:
            tmp_path = tf.name
            json.dump(payload, tf, indent=2)
        os.replace(tmp_path, cache_path)
        tmp_path = None
    except Exception as exc:
        logger.debug(f"[VOICE_CATALOG] Failed writing cache '{cache_path}': {exc}")
    finally:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except Exception:
                pass


def _fetch_voices_from_api(client: Any) -> List[Dict[str, Any]]:
    """Paginates client.voices.list(type_=['prebuilt'], page_size=100) through next_page_token."""
    if client is None or not hasattr(client, "voices"):
        return []
    raw_items: List[Any] = []
    page_token: Optional[str] = None
    pages = 0
    max_pages = 100
    while pages < max_pages:
        kwargs: Dict[str, Any] = {"type_": ["prebuilt"], "page_size": 100}
        if page_token:
            kwargs["page_token"] = page_token
        resp = client.voices.list(**kwargs)
        page_voices = getattr(resp, "voices", None)
        if page_voices is None and hasattr(resp, "page"):
            page_voices = list(resp.page)
        elif page_voices is None and isinstance(resp, (list, tuple)):
            page_voices = list(resp)
        if page_voices:
            raw_items.extend(page_voices)
        pages += 1
        page_token = getattr(resp, "next_page_token", None)
        if not page_token:
            break

    normalized: List[Dict[str, Any]] = []
    for item in raw_items:
        norm = normalize_voice_record(item)
        if norm is not None:
            normalized.append(norm)
    return _merge_studio_classics(normalized)


def _resolve_v1beta_client(client: Any = None, api_key: Optional[str] = None) -> Any:
    """Returns a google.genai Client configured for v1beta voices API if possible."""
    from google import genai
    if client is not None:
        # Ensure v1beta http_options if caller passed a v1 client
        try:
            api_client = getattr(client, "_api_client", None)
            http_opts = getattr(api_client, "_http_options", None)
            cur_ver = getattr(http_opts, "api_version", None) if http_opts else None
            if cur_ver == "v1beta" or not hasattr(client, "_api_client"):
                return client
            key_val = getattr(api_client, "api_key", None) or api_key
            if isinstance(key_val, str) and key_val.strip():
                return genai.Client(api_key=key_val.strip(), http_options={"api_version": "v1beta"})
        except Exception:
            return client
        return client

    key = api_key
    if not key:
        try:
            from core.config_manager import load_config
            from security.crypto import unprotect_secret
            cfg = load_config()
            api_cfg = cfg.get("api", {}) if isinstance(cfg, dict) else {}
            enc = api_cfg.get("api_key_encrypted", "") or cfg.get("api_key_encrypted", "")
            key = unprotect_secret(enc) if enc else os.environ.get("GEMINI_API_KEY", "")
        except Exception:
            key = os.environ.get("GEMINI_API_KEY", "")
    if not key:
        return None
    return genai.Client(api_key=key, http_options={"api_version": "v1beta"})


def get_voice_catalog(
    client: Any = None,
    force_refresh: bool = False,
    api_key: Optional[str] = None,
    cache_path: Optional[str] = None,
    ttl_seconds: int = VOICE_CATALOG_TTL_SECONDS,
) -> Dict[str, Any]:
    """
    Loads the cached Gemini prebuilt voice catalog (7-day TTL) or fetches from
    GET /v1beta/voices (`client.voices.list`) on miss or `force_refresh=True`.
    """
    global _MEMORY_CATALOG
    target_path = cache_path or get_voice_catalog_cache_path()
    now = time.time()

    with _CATALOG_LOCK:
        if not force_refresh and _MEMORY_CATALOG is not None and cache_path is None:
            age = now - float(_MEMORY_CATALOG.get("updated_at") or 0)
            if age < ttl_seconds and _MEMORY_CATALOG.get("voices"):
                return _MEMORY_CATALOG

        disk_data = _load_disk_cache(target_path)
        if not force_refresh and disk_data is not None:
            age = now - float(disk_data.get("updated_at") or 0)
            if age < ttl_seconds and len(disk_data.get("voices") or []) > 0:
                disk_data["voices"] = _merge_studio_classics(disk_data["voices"])
                if cache_path is None:
                    _MEMORY_CATALOG = disk_data
                return disk_data

        # Fetch fresh catalog from v1beta /voices
        try:
            beta_client = _resolve_v1beta_client(client=client, api_key=api_key)
            if beta_client is not None:
                fetched = _fetch_voices_from_api(beta_client)
                if fetched:
                    payload = {
                        "schema_version": 1,
                        "updated_at": now,
                        "voices": fetched,
                    }
                    _save_disk_cache_atomic(target_path, payload)
                    if cache_path is None:
                        _MEMORY_CATALOG = payload
                    logger.info(f"[VOICE_CATALOG] Cached {len(fetched)} voices to {target_path}")
                    return payload
        except Exception as exc:
            logger.warning(f"[VOICE_CATALOG] Failed refreshing voice catalog from API: {exc}")

        if disk_data is not None:
            disk_data["voices"] = _merge_studio_classics(disk_data["voices"])
            if cache_path is None:
                _MEMORY_CATALOG = disk_data
            return disk_data

        fallback = {
            "schema_version": 1,
            "updated_at": 0,
            "voices": build_studio_classics_fallback(),
        }
        return fallback


def get_cached_voices_offline(cache_path: Optional[str] = None) -> List[Dict[str, Any]]:
    """
    Returns cached voice records instantly without performing any network fetch.
    Order: in-memory catalog -> disk cache (merged with Studio Classics) -> Studio Classics fallback.
    """
    global _MEMORY_CATALOG
    target_path = cache_path or get_voice_catalog_cache_path()
    with _CATALOG_LOCK:
        if _MEMORY_CATALOG is not None and cache_path is None:
            voices = _MEMORY_CATALOG.get("voices")
            if isinstance(voices, list) and voices:
                return list(voices)
        disk_data = _load_disk_cache(target_path)
        if disk_data is not None:
            voices = _merge_studio_classics(disk_data.get("voices") or [])
            if voices:
                if cache_path is None:
                    disk_data["voices"] = voices
                    _MEMORY_CATALOG = disk_data
                return list(voices)
        return build_studio_classics_fallback()


def resolve_voice_metadata(voice_id: Optional[str]) -> Optional[Dict[str, Any]]:
    """Looks up normalized metadata for `voice_id` from memory/disk cache (no network call)."""
    target = str(voice_id or "").strip().lower()
    if not target:
        return None
    with _CATALOG_LOCK:
        data = _MEMORY_CATALOG or _load_disk_cache(get_voice_catalog_cache_path())
    voices = (data or {}).get("voices") if isinstance(data, dict) else None
    if not voices:
        voices = build_studio_classics_fallback()
    for v in voices:
        if not isinstance(v, dict):
            continue
        if (
            str(v.get("id") or "").strip().lower() == target
            or str(v.get("api_id") or "").strip().lower() == target
            or str(v.get("display_name") or "").strip().lower() == target
        ):
            return v
    return None


def resolve_voice_language_code(voice_id: Optional[str]) -> Optional[str]:
    """Returns the native BCP-47 language_code for a voice if cached, else None."""
    meta = resolve_voice_metadata(voice_id)
    if meta:
        lc = str(meta.get("language_code") or "").strip()
        if lc:
            return lc
    return None
