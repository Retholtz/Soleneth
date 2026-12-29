"""
core/sync_service.py - Cross-Device Sync via Google Drive (Desktop <-> Laptop).

Strictly partitions Soleneth state into:
  - Portable State (synced via `Soleneth_Sync/` in Google Drive):
      * Portable subset of config.json (agent identity, voice/accent, pipeline/model
        preferences, wake/sleep/kill phrases, chitchat, UI theme & colors)
      * User memories (`data/user_profile.db` exported/imported as canonical JSON)
      * Game profiles, Character Rosters, per-game STT lexicons, triggers, macros,
        and scratchpads (`data/games/`, `data/scratchpad/`)
      * TTRPG campaigns, character vault, and homebrew (`data/campaigns/`, `data/vault/`,
        `data/homebrew/`, `data/campaigns.json`)
      * Custom `.solenethmodule.json` modules (`data/game_modules/`) & auto-promoted
        custom scripts (`scripts/library/`)
  - Machine-Local State (NEVER synced — excluded by allowlist + denylist):
      * API keys, OAuth tokens, DPAPI secrets, `token_vault`
      * Audio input/output device IDs, mic/speaker names, loopback settings, controller bindings
      * Monitor indices, desktop window coordinates (`hud_positions`, `overlay_x`, `overlay_y`)
      * VR HUD per-headset offsets, profiles, presets, and runtime settings (`vr_*`)
      * Local file paths, Steam library paths, game install/executable/binds/journal paths
      * Companion Deck LAN port, PIN, and session tokens
      * Logs, telemetry DBs, and WebView2 / model caches
"""

from __future__ import annotations

import copy
import datetime
import hashlib
import io
import json
import os
import re
import socket
import sqlite3
import threading
import uuid
import zipfile
from typing import Any, Callable, Dict, List, Optional, Tuple

import requests

from core.config_manager import save_config_atomic, sync_config_schema
from core.logger import get_logger
from core.paths import get_user_data_dir
from core.user_memory import configure_sqlite_connection, init_memory_db

logger = get_logger("SyncService")

SYNC_SCHEMA_VERSION = 1
SYNC_PARENT_FOLDER_NAME = "Soleneth"
SYNC_FOLDER_NAME = "Soleneth_Sync"
MANIFEST_FILENAME = "sync_manifest.json"
MAX_PRE_SYNC_BACKUPS = 10

BUNDLE_CONFIG = "portable_config.json"
BUNDLE_MEMORY = "user_memory.json"
BUNDLE_GAMES = "game_profiles.json"
BUNDLE_TTRPG = "ttrpg_campaigns.zip"
BUNDLE_MODULES = "custom_modules.zip"

ALL_BUNDLES = (
    BUNDLE_CONFIG,
    BUNDLE_MEMORY,
    BUNDLE_GAMES,
    BUNDLE_TTRPG,
    BUNDLE_MODULES,
)

# Strict allowlist of portable config keys
PORTABLE_TOP_LEVEL_KEYS = frozenset({
    "agent_name",
    "pipeline_mode",
    "wake_phrase",
    "sleep_phrase",
    "stop_listening_phrase",
    "kill_phrase",
    "always_on_mode",
    "tts_endpoint",
    "tts_model_endpoint",
    "stt_endpoint",
    "stt_model_endpoint",
    "tts_voice",
    "tts_speed",
    "voice_playback_speed",
    "voice_accent",
    "voice_favorites",
    "wake_word_enabled",
    "idle_timeout_seconds",
    "vad_trailing_silence_ms",
    "primary_model_endpoint",
    "ttrpg_model_endpoint",
    "ttrpg_thinking_level",
    "tier1_fast_model",
    "tier2_moderate_model",
    "tier2_moderate_level",
    "tier2_heavy_model",
    "tier3_heavy_model",
    "tier2_thinking_level",
    "tier3_thinking_level",
    "tier2_thinking_budget",
    "mode",
    "ptt_type",
    "ptt_key",
    "ptt_key_display",
    "ptt_vk",
    "ptt_modifiers",
    "hud_mode",
    "hud_mode_hotkey",
    "hud_mode_key_display",
    "hud_mode_vk",
    "hud_mode_modifiers",
    "software_gate",
    "preferred_language",
})

PORTABLE_NESTED_ALLOWLIST: Dict[str, Optional[frozenset]] = {
    "api": frozenset({
        "agent_name",
        "wake_phrase",
        "sleep_phrase",
        "always_on_mode",
        "voice_name",
        "voice_speed",
        "voice_playback_speed",
        "voice_accent",
        "tts_endpoint",
        "tts_model_id",
        "stt_endpoint",
        "stt_model_id",
        "pipeline_mode",
        "model_id",
        "live_model_id",
        "moderate_model_id",
        "tier2_moderate_level",
        "ttrpg_model_id",
        "ttrpg_thinking_level",
        "pro_model_id",
        "tier2_thinking_level",
        "tier3_thinking_level",
    }),
    "audio": frozenset({
        "wake_phrase",
        "sleep_phrase",
        "stop_listening_phrase",
        "kill_phrase",
        "safe_phrase",
        "mode",
        "ptt_type",
        "ptt_key",
        "ptt_key_display",
        "ptt_vk",
        "ptt_modifiers",
        "always_on_mode",
        "wake_word_enabled",
        "idle_timeout_seconds",
        "vad_trailing_silence_ms",
        "software_gate",
        "preferred_language",
        "ducking_enabled",
        "ducking_level",
    }),
    "ui": frozenset({
        "theme",
        "custom_theme",
        "custom_theme_presets",
        "hud_mode",
        "dot_size",
        "dot_position",
        "hud_opacity",
        "hud_colors",
        "floating_overlay",
        "minimize_to_tray",
        "hud_mode_hotkey",
        "hud_mode_key_display",
        "hud_mode_vk",
        "hud_mode_modifiers",
    }),
    # None -> include non-denied keys recursively
    "user": None,
    "chitchat": None,
    "economy": None,
}

MACHINE_LOCAL_DENY_SECTIONS = frozenset({
    "security",
    "companion_deck",
    "sync",
    "hardware_telemetry",
    "vision",
    "paths",
    "steam",
    "oauth",
    "tokens",
})

MACHINE_LOCAL_KEY_SUBSTRINGS: Tuple[str, ...] = (
    "api_key",
    "encrypted",
    "secret",
    "setup_completed",
    "game_setup_completed",
    "token",
    "password",
    "pin",
    "oauth",
    "device_id",
    "device_index",
    "device_name",
    "input_device",
    "output_device",
    "mic_",
    "speaker_",
    "loopback",
    "monitor",
    "window_x",
    "window_y",
    "overlay_x",
    "overlay_y",
    "hud_positions",
    "hud_normal_size",
    "hud_max_size",
    "vr_",
    "steam_path",
    "steam_library",
    "install_dir",
    "local_path",
    "executable_path",
    "binds_path",
    "journal_dir",
    "cache_dir",
    "log_dir",
    "ptt_controller_",
)

GAME_LOCAL_PATH_KEYS = frozenset({
    "executable_path",
    "install_dir",
    "binds_path",
    "journal_dir",
    "save_dir",
    "steam_library_path",
    "local_paths",
    "vr_preset_auto_switch",
    "vr_override_enabled",
})


def is_machine_local_key(key: str) -> bool:
    """Returns True if `key` matches any machine-local / security denylist rule."""
    low = str(key or "").strip().lower()
    if not low:
        return True
    if low in MACHINE_LOCAL_DENY_SECTIONS:
        return True
    return any(sub in low for sub in MACHINE_LOCAL_KEY_SUBSTRINGS)


def _sanitize_recursive(obj: Any) -> Any:
    """Recursively strips any dict entries whose keys match machine-local denylist rules."""
    if isinstance(obj, dict):
        cleaned: Dict[str, Any] = {}
        for k, v in obj.items():
            if is_machine_local_key(str(k)):
                continue
            cleaned[k] = _sanitize_recursive(v)
        return cleaned
    if isinstance(obj, list):
        return [_sanitize_recursive(item) for item in obj]
    return copy.deepcopy(obj)


def extract_portable_config(full_config: Dict[str, Any]) -> Dict[str, Any]:
    """
    Extracts strictly the portable subset of `config.json` using an explicit allowlist
    combined with recursive denylist filtering so secrets, audio devices, monitor bounds,
    VR offsets, and LAN tokens can never leak into Drive sync bundles.
    """
    if not isinstance(full_config, dict):
        return {}
    portable: Dict[str, Any] = {}

    for key in sorted(PORTABLE_TOP_LEVEL_KEYS):
        if key in full_config and not is_machine_local_key(key):
            portable[key] = _sanitize_recursive(full_config[key])

    for sec_name, allowed_keys in PORTABLE_NESTED_ALLOWLIST.items():
        if sec_name in MACHINE_LOCAL_DENY_SECTIONS:
            continue
        raw_sec = full_config.get(sec_name)
        if not isinstance(raw_sec, dict):
            continue
        if allowed_keys is None:
            sec_out = _sanitize_recursive(raw_sec)
        else:
            sec_out = {}
            for k in sorted(allowed_keys):
                if k in raw_sec and not is_machine_local_key(k):
                    sec_out[k] = _sanitize_recursive(raw_sec[k])
        if sec_out:
            portable[sec_name] = sec_out

    return portable


def merge_portable_config(local_config: Dict[str, Any], portable_config: Dict[str, Any]) -> Dict[str, Any]:
    """
    Merges an incoming portable config payload onto `local_config`, strictly sanitizing
    the incoming payload first so machine-local keys, secrets, audio devices, monitors,
    VR offsets, and `sync` metadata on the local machine are 100% preserved.
    """
    merged = copy.deepcopy(local_config) if isinstance(local_config, dict) else {}
    safe_incoming = extract_portable_config(portable_config if isinstance(portable_config, dict) else {})

    for key, val in safe_incoming.items():
        if key in PORTABLE_NESTED_ALLOWLIST and isinstance(val, dict):
            existing_sec = merged.get(key)
            if not isinstance(existing_sec, dict):
                existing_sec = {}
            else:
                existing_sec = copy.deepcopy(existing_sec)
            existing_sec.update(copy.deepcopy(val))
            merged[key] = existing_sec
        elif key in PORTABLE_TOP_LEVEL_KEYS and not is_machine_local_key(key):
            merged[key] = copy.deepcopy(val)

    return sync_config_schema(merged)


def strip_local_paths_from_game_profile(profile: Dict[str, Any]) -> Dict[str, Any]:
    """Returns a copy of a game profile with machine-local filesystem paths removed."""
    if not isinstance(profile, dict):
        return {}
    out: Dict[str, Any] = {}
    for k, v in profile.items():
        low = str(k).lower()
        if k in GAME_LOCAL_PATH_KEYS or is_machine_local_key(low):
            continue
        out[k] = copy.deepcopy(v)
    return out


def merge_game_profile_preserving_local_paths(
    local_prof: Optional[Dict[str, Any]],
    incoming_prof: Dict[str, Any],
) -> Dict[str, Any]:
    """Applies an incoming portable game profile while preserving existing local paths/toggles."""
    sanitized = strip_local_paths_from_game_profile(incoming_prof)
    merged = copy.deepcopy(sanitized)
    if isinstance(local_prof, dict):
        for k in GAME_LOCAL_PATH_KEYS:
            if k in local_prof:
                merged[k] = copy.deepcopy(local_prof[k])
    return merged


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _utc_now_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _canonical_json_bytes(obj: Any) -> bytes:
    return json.dumps(obj, sort_keys=True, indent=2, ensure_ascii=False).encode("utf-8")


def _deterministic_zip_from_sources(sources: List[Tuple[str, str]]) -> bytes:
    """
    Creates a deterministic ZIP archive from `(arc_prefix, fs_path)` entries.
    Uses sorted relative paths and fixed ZipInfo timestamps so unchanged trees hash identically.
    """
    buf = io.BytesIO()
    entries: List[Tuple[str, bytes]] = []

    skip_names = {"__pycache__", ".DS_Store", "Thumbs.db"}
    skip_suffixes = (".pyc", ".pyo", ".tmp", ".log", ".db-wal", ".db-shm", ".lock")

    for arc_prefix, fs_path in sources:
        if not os.path.exists(fs_path):
            continue
        if os.path.isfile(fs_path):
            with open(fs_path, "rb") as f:
                entries.append((arc_prefix.replace("\\", "/"), f.read()))
        elif os.path.isdir(fs_path):
            for root, dirs, files in os.walk(fs_path):
                dirs[:] = sorted(d for d in dirs if d not in skip_names and not d.startswith("."))
                for fname in sorted(files):
                    if fname in skip_names or any(fname.lower().endswith(sfx) for sfx in skip_suffixes):
                        continue
                    full_p = os.path.join(root, fname)
                    rel_p = os.path.relpath(full_p, fs_path).replace("\\", "/")
                    arc_p = f"{arc_prefix.rstrip('/')}/{rel_p}"
                    with open(full_p, "rb") as f:
                        entries.append((arc_p, f.read()))

    entries.sort(key=lambda item: item[0])
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for arc_name, raw_bytes in entries:
            zi = zipfile.ZipInfo(filename=arc_name, date_time=(2020, 1, 1, 0, 0, 0))
            zi.compress_type = zipfile.ZIP_DEFLATED
            zf.writestr(zi, raw_bytes)
    return buf.getvalue()


def _safe_extract_zip(zip_bytes: bytes, dest_root: str, allowed_prefixes: Tuple[str, ...]) -> int:
    """Safely extracts zip entries under `dest_root`, blocking Zip-Slip path traversal."""
    if not zip_bytes:
        return 0
    abs_root = os.path.abspath(dest_root)
    extracted = 0
    with zipfile.ZipFile(io.BytesIO(zip_bytes), "r") as zf:
        for info in zf.infolist():
            if info.is_dir():
                continue
            rel = info.filename.replace("\\", "/").lstrip("/")
            if not rel or ".." in rel.split("/"):
                continue
            if allowed_prefixes and not any(rel == p or rel.startswith(p.rstrip("/") + "/") for p in allowed_prefixes):
                continue
            target_path = os.path.abspath(os.path.join(abs_root, *rel.split("/")))
            if os.path.commonpath([abs_root, target_path]) != abs_root:
                logger.warning("[SYNC] Blocked unsafe zip path: %s", info.filename)
                continue
            os.makedirs(os.path.dirname(target_path), exist_ok=True)
            with zf.open(info, "r") as src, open(target_path, "wb") as dst:
                dst.write(src.read())
            extracted += 1
    return extracted


class GoogleDriveSyncClient:
    """
    Lightweight Google Drive REST v3 repository client reusing `OAuthManager`
    (`https://www.googleapis.com/auth/drive.file`, or `appDataFolder` when `use_appdata=True`).
    """

    FILES_URL = "https://www.googleapis.com/drive/v3/files"
    UPLOAD_URL = "https://www.googleapis.com/upload/drive/v3/files"

    def __init__(
        self,
        oauth_manager: Any,
        folder_name: str = SYNC_FOLDER_NAME,
        parent_folder_name: str = SYNC_PARENT_FOLDER_NAME,
        use_appdata: bool = False,
    ):
        self.oauth_manager = oauth_manager
        self.folder_name = folder_name or SYNC_FOLDER_NAME
        self.parent_folder_name = (
            SYNC_PARENT_FOLDER_NAME if parent_folder_name is None else str(parent_folder_name).strip()
        )
        self.use_appdata = bool(use_appdata)
        self._cached_folder_id: Optional[str] = None

    def _headers(self) -> Optional[Dict[str, str]]:
        if self.oauth_manager is None:
            return None
        token = self.oauth_manager.get_valid_access_token("google")
        if not token:
            return None
        return {"Authorization": f"Bearer {token}"}

    def is_connected(self) -> bool:
        return self._headers() is not None

    def _find_folder_in_parent(self, name: str, parent_id: str, headers: Dict[str, str]) -> Optional[str]:
        """Finds a non-trashed Drive folder by `name` inside `parent_id`."""
        escaped = name.replace("\\", "\\\\").replace("'", "\\'")
        q = (
            f"name = '{escaped}' and "
            f"mimeType = 'application/vnd.google-apps.folder' and "
            f"'{parent_id}' in parents and trashed = false"
        )
        r = requests.get(
            self.FILES_URL,
            headers=headers,
            params={"q": q, "fields": "files(id,name)", "pageSize": 5},
            timeout=15,
        )
        if r.ok and r.content:
            files = (r.json() or {}).get("files") or []
            if files and files[0].get("id"):
                return str(files[0]["id"])
        return None

    def _create_folder_in_parent(self, name: str, parent_id: str, headers: Dict[str, str]) -> Optional[str]:
        """Creates a Drive folder named `name` inside `parent_id`."""
        payload: Dict[str, Any] = {
            "name": name,
            "mimeType": "application/vnd.google-apps.folder",
        }
        if parent_id and parent_id != "root":
            payload["parents"] = [parent_id]
        r_create = requests.post(
            self.FILES_URL,
            headers={**headers, "Content-Type": "application/json; charset=UTF-8"},
            params={"fields": "id,name"},
            json=payload,
            timeout=15,
        )
        if r_create.ok and r_create.content:
            fid = str((r_create.json() or {}).get("id") or "").strip()
            if fid:
                return fid
        return None

    def ensure_sync_folder(self) -> Optional[str]:
        """
        Ensures `Soleneth/Soleneth_Sync` exists on Google Drive, migrating any legacy
        root-level `Soleneth_Sync` folder into `Soleneth/` automatically.
        """
        if self.use_appdata:
            return "appDataFolder"
        if self._cached_folder_id:
            return self._cached_folder_id
        headers = self._headers()
        if not headers:
            return None

        # 1. Ensure parent folder (`Soleneth`) exists under My Drive root
        parent_id = "root"
        if self.parent_folder_name:
            if hasattr(self.oauth_manager, "_ensure_drive_folder_path"):
                parent_id = self.oauth_manager._ensure_drive_folder_path([self.parent_folder_name], headers) or ""
            if not parent_id or parent_id == "root":
                parent_id = (
                    self._find_folder_in_parent(self.parent_folder_name, "root", headers)
                    or self._create_folder_in_parent(self.parent_folder_name, "root", headers)
                    or ""
                )
            if not parent_id:
                return None

        # 2. Check for `Soleneth_Sync` already inside `Soleneth/`
        existing_nested = self._find_folder_in_parent(self.folder_name, parent_id, headers)
        if existing_nested:
            self._cached_folder_id = existing_nested
            return existing_nested

        # 3. Auto-migrate a legacy root-level `Soleneth_Sync` folder into `Soleneth/`
        if parent_id != "root":
            legacy_root_id = self._find_folder_in_parent(self.folder_name, "root", headers)
            if legacy_root_id:
                try:
                    r_move = requests.patch(
                        f"{self.FILES_URL}/{legacy_root_id}",
                        headers=headers,
                        params={
                            "addParents": parent_id,
                            "removeParents": "root",
                            "fields": "id",
                        },
                        timeout=15,
                    )
                    if r_move.ok:
                        logger.info(
                            "[SYNC] Migrated legacy root '%s' folder (%s) into '%s/' (%s).",
                            self.folder_name,
                            legacy_root_id,
                            self.parent_folder_name,
                            parent_id,
                        )
                        self._cached_folder_id = legacy_root_id
                        return legacy_root_id
                except Exception as move_err:
                    logger.warning("[SYNC] Could not migrate legacy root '%s' folder: %s", self.folder_name, move_err)

        # 4. Create `Soleneth_Sync` inside `Soleneth/`
        created_id = None
        if hasattr(self.oauth_manager, "_ensure_drive_folder_path") and self.parent_folder_name:
            created_id = self.oauth_manager._ensure_drive_folder_path(
                [self.parent_folder_name, self.folder_name], headers
            )
        if not created_id:
            created_id = self._create_folder_in_parent(self.folder_name, parent_id, headers)
        if created_id:
            self._cached_folder_id = created_id
            return created_id
        return None

    def list_files(self, folder_id: str) -> Dict[str, Dict[str, Any]]:
        headers = self._headers()
        if not headers or not folder_id:
            return {}
        params: Dict[str, Any] = {
            "q": f"'{folder_id}' in parents and trashed = false",
            "fields": "files(id,name,modifiedTime,size)",
            "pageSize": 100,
        }
        if self.use_appdata:
            params["spaces"] = "appDataFolder"
        r = requests.get(self.FILES_URL, headers=headers, params=params, timeout=20)
        r.raise_for_status()
        out: Dict[str, Dict[str, Any]] = {}
        for f in (r.json() or {}).get("files") or []:
            name = str(f.get("name") or "").strip()
            if name:
                out[name] = dict(f)
        return out

    def download_bytes(self, file_id: str) -> bytes:
        headers = self._headers()
        if not headers:
            raise RuntimeError("Google Drive account is not authenticated.")
        r = requests.get(
            f"{self.FILES_URL}/{file_id}",
            headers=headers,
            params={"alt": "media"},
            timeout=30,
        )
        r.raise_for_status()
        return r.content

    def upload_bytes(
        self,
        folder_id: str,
        filename: str,
        content: bytes,
        mime_type: str = "application/octet-stream",
        existing_file_id: Optional[str] = None,
    ) -> str:
        headers = self._headers()
        if not headers:
            raise RuntimeError("Google Drive account is not authenticated.")
        if existing_file_id:
            r = requests.patch(
                f"{self.UPLOAD_URL}/{existing_file_id}",
                headers={**headers, "Content-Type": mime_type},
                params={"uploadType": "media", "fields": "id"},
                data=content,
                timeout=30,
            )
            r.raise_for_status()
            return str((r.json() or {}).get("id") or existing_file_id)

        boundary = f"SolenethSyncBoundary_{uuid.uuid4().hex}"
        meta = json.dumps({"name": filename, "parents": [folder_id]}).encode("utf-8")
        body = (
            f"--{boundary}\r\n"
            f"Content-Type: application/json; charset=UTF-8\r\n\r\n"
        ).encode("utf-8") + meta + (
            f"\r\n--{boundary}\r\n"
            f"Content-Type: {mime_type}\r\n\r\n"
        ).encode("utf-8") + content + f"\r\n--{boundary}--\r\n".encode("utf-8")

        r = requests.post(
            self.UPLOAD_URL,
            headers={**headers, "Content-Type": f"multipart/related; boundary={boundary}"},
            params={"uploadType": "multipart", "fields": "id"},
            data=body,
            timeout=30,
        )
        r.raise_for_status()
        return str((r.json() or {}).get("id") or "")


class DriveSyncService:
    """
    Orchestrates conflict-safe Cross-Device Sync between Soleneth instances
    via Google Drive (`Soleneth/Soleneth_Sync/sync_manifest.json` + portable state bundles).
    """

    def __init__(
        self,
        oauth_manager: Any = None,
        config_getter: Optional[Callable[[], Dict[str, Any]]] = None,
        config_saver: Optional[Callable[[Dict[str, Any]], None]] = None,
        config_path: Optional[str] = None,
        user_data_dir: Optional[str] = None,
        drive_client: Optional[Any] = None,
        on_state_pulled: Optional[Callable[[], None]] = None,
    ):
        self._lock = threading.RLock()
        self.oauth_manager = oauth_manager
        self._user_data_dir = os.path.abspath(user_data_dir or get_user_data_dir())
        self._config_path = config_path or os.path.join(self._user_data_dir, "config.json")
        self._config_getter = config_getter
        self._config_saver = config_saver
        self._drive_client = drive_client
        self._on_state_pulled = on_state_pulled

        self._state: str = "idle"  # idle | syncing | conflict | error
        self._last_error: str = ""
        self._conflict_details: Optional[Dict[str, Any]] = None

    def _get_config(self) -> Dict[str, Any]:
        if callable(self._config_getter):
            cfg = self._config_getter()
            if isinstance(cfg, dict):
                return sync_config_schema(copy.deepcopy(cfg))
        if os.path.exists(self._config_path):
            try:
                with open(self._config_path, "r", encoding="utf-8") as f:
                    return sync_config_schema(json.load(f))
            except Exception:
                pass
        return sync_config_schema({})

    def _save_config(self, cfg: Dict[str, Any]) -> None:
        synced = sync_config_schema(cfg)
        if callable(self._config_saver):
            self._config_saver(synced)
        else:
            save_config_atomic(synced, self._config_path)

    def _get_drive_client(self) -> Any:
        if self._drive_client is not None:
            return self._drive_client
        cfg = self._get_config()
        use_appdata = bool((cfg.get("sync") or {}).get("use_appdata", False))
        return GoogleDriveSyncClient(
            oauth_manager=self.oauth_manager,
            folder_name=SYNC_FOLDER_NAME,
            use_appdata=use_appdata,
        )

    # ------------------------------------------------------------------
    # Bundle Export / Import Helpers
    # ------------------------------------------------------------------

    def _export_memory_bundle(self) -> bytes:
        db_path = os.path.join(self._user_data_dir, "data", "user_profile.db")
        payload: Dict[str, Any] = {
            "schema_version": SYNC_SCHEMA_VERSION,
            "user_facts": [],
            "notification_preferences": [],
            "custom_dictionary": [],
        }
        if os.path.isfile(db_path):
            init_memory_db(db_path)
            conn = sqlite3.connect(db_path, timeout=10.0)
            try:
                configure_sqlite_connection(conn)
                conn.row_factory = sqlite3.Row
                facts = [
                    dict(r)
                    for r in conn.execute(
                        "SELECT category, fact, source, confidence, updated_at, key, value, data_type "
                        "FROM user_facts ORDER BY category, key, fact;"
                    ).fetchall()
                ]
                prefs = [
                    dict(r)
                    for r in conn.execute(
                        "SELECT category, enabled, lead_time_days FROM notification_preferences ORDER BY category;"
                    ).fetchall()
                ]
                lexicon = [
                    dict(r)
                    for r in conn.execute(
                        "SELECT term, phonetic_guide, category FROM custom_dictionary ORDER BY term COLLATE NOCASE;"
                    ).fetchall()
                ]
                payload["user_facts"] = facts
                payload["notification_preferences"] = prefs
                payload["custom_dictionary"] = lexicon
            finally:
                conn.close()
        return _canonical_json_bytes(payload)

    def _apply_memory_bundle(self, raw_bytes: bytes) -> None:
        if not raw_bytes:
            return
        data = json.loads(raw_bytes.decode("utf-8"))
        db_path = os.path.join(self._user_data_dir, "data", "user_profile.db")
        os.makedirs(os.path.dirname(db_path), exist_ok=True)
        init_memory_db(db_path)
        conn = sqlite3.connect(db_path, timeout=10.0)
        try:
            configure_sqlite_connection(conn)
            with conn:
                conn.execute("DELETE FROM user_facts;")
                for item in data.get("user_facts") or []:
                    fact_txt = str(item.get("fact") or "").strip()
                    if not fact_txt:
                        continue
                    conn.execute(
                        """
                        INSERT OR REPLACE INTO user_facts
                        (category, fact, source, confidence, updated_at, key, value, data_type, last_updated)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP);
                        """,
                        (
                            item.get("category", "general"),
                            fact_txt,
                            item.get("source"),
                            item.get("confidence", 0.9),
                            item.get("updated_at"),
                            item.get("key"),
                            item.get("value"),
                            item.get("data_type", "string"),
                        ),
                    )
                for pref in data.get("notification_preferences") or []:
                    cat = str(pref.get("category") or "").strip()
                    if not cat:
                        continue
                    conn.execute(
                        """
                        INSERT OR REPLACE INTO notification_preferences (category, enabled, lead_time_days)
                        VALUES (?, ?, ?);
                        """,
                        (cat, int(pref.get("enabled", 1)), int(pref.get("lead_time_days", 7))),
                    )
                conn.execute("DELETE FROM custom_dictionary;")
                for term_row in data.get("custom_dictionary") or []:
                    term = str(term_row.get("term") or "").strip()
                    guide = str(term_row.get("phonetic_guide") or "").strip()
                    if not term or not guide:
                        continue
                    conn.execute(
                        """
                        INSERT OR REPLACE INTO custom_dictionary (term, phonetic_guide, category)
                        VALUES (?, ?, ?);
                        """,
                        (term, guide, term_row.get("category", "name")),
                    )
        finally:
            conn.close()

    def _export_games_bundle(self) -> bytes:
        games_dir = os.path.join(self._user_data_dir, "data", "games")
        legacy_path = os.path.join(self._user_data_dir, "data", "games_profiles.json")
        scratchpad_dir = os.path.join(self._user_data_dir, "data", "scratchpad")

        profiles: Dict[str, Dict[str, Any]] = {}
        active_profile = ""

        if os.path.isdir(games_dir):
            state_path = os.path.join(games_dir, "active_state.json")
            if os.path.isfile(state_path):
                try:
                    with open(state_path, "r", encoding="utf-8") as f:
                        st = json.load(f)
                        active_profile = str((st or {}).get("active_profile") or "")
                except Exception:
                    pass
            from core.game_manager import NON_PROFILE_GAME_FILES, is_non_profile_game_state_dict
            for fname in sorted(os.listdir(games_dir)):
                if not fname.endswith(".json") or fname in NON_PROFILE_GAME_FILES:
                    continue
                gid = fname[:-5]
                fpath = os.path.join(games_dir, fname)
                try:
                    with open(fpath, "r", encoding="utf-8") as f:
                        prof = json.load(f)
                    if isinstance(prof, dict) and not is_non_profile_game_state_dict(prof):
                        profiles[gid] = strip_local_paths_from_game_profile(prof)
                except Exception:
                    pass
        elif os.path.isfile(legacy_path):
            try:
                with open(legacy_path, "r", encoding="utf-8") as f:
                    leg = json.load(f) or {}
                active_profile = str(leg.get("active_profile") or "")
                for gid, prof in (leg.get("profiles") or {}).items():
                    if isinstance(prof, dict):
                        profiles[gid] = strip_local_paths_from_game_profile(prof)
            except Exception:
                pass

        scratchpads: Dict[str, str] = {}
        if os.path.isdir(scratchpad_dir):
            for fname in sorted(os.listdir(scratchpad_dir)):
                fpath = os.path.join(scratchpad_dir, fname)
                if os.path.isfile(fpath) and os.path.getsize(fpath) <= 512 * 1024:
                    try:
                        with open(fpath, "r", encoding="utf-8") as f:
                            scratchpads[fname] = f.read()
                    except Exception:
                        pass

        return _canonical_json_bytes({
            "schema_version": SYNC_SCHEMA_VERSION,
            "active_profile": active_profile,
            "profiles": profiles,
            "scratchpads": scratchpads,
        })

    def _apply_games_bundle(self, raw_bytes: bytes) -> None:
        if not raw_bytes:
            return
        data = json.loads(raw_bytes.decode("utf-8"))
        games_dir = os.path.join(self._user_data_dir, "data", "games")
        scratchpad_dir = os.path.join(self._user_data_dir, "data", "scratchpad")
        os.makedirs(games_dir, exist_ok=True)

        from core.game_manager import NON_PROFILE_GAME_FILES, is_non_profile_game_state_dict
        incoming_profiles = data.get("profiles") or {}
        if isinstance(incoming_profiles, dict):
            non_profile_gids = {os.path.splitext(f)[0] for f in NON_PROFILE_GAME_FILES}
            cleaned_incoming_gids = set()
            for gid, inc_prof in incoming_profiles.items():
                if not isinstance(inc_prof, dict) or is_non_profile_game_state_dict(inc_prof):
                    continue
                safe_gid = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(gid)).strip("._")
                if not safe_gid or safe_gid in non_profile_gids:
                    continue
                cleaned_incoming_gids.add(safe_gid)
                target_path = os.path.join(games_dir, f"{safe_gid}.json")
                local_prof = None
                if os.path.isfile(target_path):
                    try:
                        with open(target_path, "r", encoding="utf-8") as f:
                            local_prof = json.load(f)
                    except Exception:
                        local_prof = None
                merged = merge_game_profile_preserving_local_paths(local_prof, inc_prof)
                save_config_atomic(merged, target_path)

            # Remove stale cloud-deleted profiles while preserving non-profile files
            existing_files = {
                f[:-5] for f in os.listdir(games_dir)
                if f.endswith(".json") and f not in NON_PROFILE_GAME_FILES
            }
            for gone_gid in existing_files - cleaned_incoming_gids:
                try:
                    os.remove(os.path.join(games_dir, f"{gone_gid}.json"))
                except Exception:
                    pass

        scratchpads = data.get("scratchpads") or {}
        if isinstance(scratchpads, dict) and scratchpads:
            os.makedirs(scratchpad_dir, exist_ok=True)
            for fname, content in scratchpads.items():
                clean_name = os.path.basename(str(fname or "").strip())
                if not clean_name:
                    continue
                with open(os.path.join(scratchpad_dir, clean_name), "w", encoding="utf-8") as f:
                    f.write(str(content or ""))

    def _export_ttrpg_bundle(self) -> bytes:
        sources = [
            ("data/campaigns", os.path.join(self._user_data_dir, "data", "campaigns")),
            ("data/campaigns.json", os.path.join(self._user_data_dir, "data", "campaigns.json")),
            ("data/vault", os.path.join(self._user_data_dir, "data", "vault")),
            ("data/homebrew", os.path.join(self._user_data_dir, "data", "homebrew")),
        ]
        return _deterministic_zip_from_sources(sources)

    def _apply_ttrpg_bundle(self, raw_bytes: bytes) -> None:
        _safe_extract_zip(
            raw_bytes,
            self._user_data_dir,
            allowed_prefixes=("data/campaigns", "data/campaigns.json", "data/vault", "data/homebrew"),
        )

    def _export_modules_bundle(self) -> bytes:
        sources = [
            ("data/game_modules", os.path.join(self._user_data_dir, "data", "game_modules")),
            ("scripts/library", os.path.join(self._user_data_dir, "scripts", "library")),
        ]
        return _deterministic_zip_from_sources(sources)

    def _apply_modules_bundle(self, raw_bytes: bytes) -> None:
        _safe_extract_zip(
            raw_bytes,
            self._user_data_dir,
            allowed_prefixes=("data/game_modules", "scripts/library"),
        )

    def collect_local_bundles(self) -> Dict[str, Tuple[bytes, str]]:
        """Builds all portable state bundles and computes their deterministic SHA-256 hashes."""
        cfg = self._get_config()
        raw_bundles = {
            BUNDLE_CONFIG: _canonical_json_bytes(extract_portable_config(cfg)),
            BUNDLE_MEMORY: self._export_memory_bundle(),
            BUNDLE_GAMES: self._export_games_bundle(),
            BUNDLE_TTRPG: self._export_ttrpg_bundle(),
            BUNDLE_MODULES: self._export_modules_bundle(),
        }
        return {name: (data, _sha256_bytes(data)) for name, data in raw_bundles.items()}

    def _apply_downloaded_bundle(self, name: str, raw_bytes: bytes) -> None:
        if name == BUNDLE_CONFIG:
            incoming = json.loads(raw_bytes.decode("utf-8"))
            local_cfg = self._get_config()
            merged = merge_portable_config(local_cfg, incoming)
            self._save_config(merged)
        elif name == BUNDLE_MEMORY:
            self._apply_memory_bundle(raw_bytes)
        elif name == BUNDLE_GAMES:
            self._apply_games_bundle(raw_bytes)
        elif name == BUNDLE_TTRPG:
            self._apply_ttrpg_bundle(raw_bytes)
        elif name == BUNDLE_MODULES:
            self._apply_modules_bundle(raw_bytes)

    def create_pre_sync_backup(self) -> str:
        """
        Writes a rolling local backup (`backups/pre_sync_<ts>.zip`) before applying
        any cloud pull, retaining the newest `MAX_PRE_SYNC_BACKUPS` archives.
        """
        backups_dir = os.path.join(self._user_data_dir, "backups")
        os.makedirs(backups_dir, exist_ok=True)
        ts = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%d_%H%M%S_%f")
        backup_path = os.path.join(backups_dir, f"pre_sync_{ts}.zip")

        bundles = self.collect_local_bundles()
        with zipfile.ZipFile(backup_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for bname, (bbytes, _) in bundles.items():
                zf.writestr(bname, bbytes)
            if os.path.isfile(self._config_path):
                with open(self._config_path, "rb") as cf:
                    zf.writestr("config.local.json", cf.read())

        # Prune older backups keeping the newest MAX_PRE_SYNC_BACKUPS
        try:
            existing = sorted(
                f for f in os.listdir(backups_dir)
                if f.startswith("pre_sync_") and f.endswith(".zip")
            )
            if len(existing) > MAX_PRE_SYNC_BACKUPS:
                for old_name in existing[:-MAX_PRE_SYNC_BACKUPS]:
                    try:
                        os.remove(os.path.join(backups_dir, old_name))
                    except Exception:
                        pass
        except Exception:
            pass
        return backup_path

    # ------------------------------------------------------------------
    # Public Sync & Status API
    # ------------------------------------------------------------------

    def get_status(self) -> Dict[str, Any]:
        with self._lock:
            cfg = self._get_config()
            sync_cfg = cfg.get("sync") or {}
            client = self._get_drive_client()
            connected = False
            try:
                connected = bool(client.is_connected())
            except Exception:
                connected = False
            return {
                "success": True,
                "enabled": bool(sync_cfg.get("enabled", False)),
                "auto_sync_on_startup": bool(sync_cfg.get("auto_sync_on_startup", True)),
                "auto_sync_on_shutdown": bool(sync_cfg.get("auto_sync_on_shutdown", True)),
                "connected": connected,
                "last_sync_utc": str(sync_cfg.get("last_synced_utc") or ""),
                "device_id": str(sync_cfg.get("device_id") or ""),
                "device_name": str(sync_cfg.get("device_name") or socket.gethostname() or "Soleneth-PC"),
                "state": self._state,
                "conflict_details": copy.deepcopy(self._conflict_details),
                "last_error": self._last_error,
            }

    def set_enabled(
        self,
        enabled: bool,
        auto_sync_on_startup: Optional[bool] = None,
        auto_sync_on_shutdown: Optional[bool] = None,
    ) -> Dict[str, Any]:
        with self._lock:
            cfg = self._get_config()
            sync_cfg = cfg.setdefault("sync", {})
            sync_cfg["enabled"] = bool(enabled)
            if auto_sync_on_startup is not None:
                sync_cfg["auto_sync_on_startup"] = bool(auto_sync_on_startup)
            if auto_sync_on_shutdown is not None:
                sync_cfg["auto_sync_on_shutdown"] = bool(auto_sync_on_shutdown)
            self._save_config(cfg)
            return self.get_status()

    def sync_now(self, force_resolution: Optional[str] = None) -> Dict[str, Any]:
        """
        Executes a conflict-safe incremental sync against Google Drive (`Soleneth_Sync/`):
          - Clean Push: local portable hashes changed & cloud manifest matches local cursor
          - Clean Pull: cloud manifest advanced & local hashes unchanged (creates backup first)
          - Conflict: both changed since last_synced_utc -> pause and surface conflict_details
        """
        if force_resolution is not None and force_resolution not in ("keep_local", "keep_cloud"):
            return {"success": False, "error": f"Invalid conflict resolution: {force_resolution}"}

        with self._lock:
            client = self._get_drive_client()
            if not client.is_connected():
                self._state = "error"
                self._last_error = "Google account is not connected."
                return {"success": False, "state": "error", "error": self._last_error}

            self._state = "syncing"
            self._last_error = ""
            try:
                folder_id = client.ensure_sync_folder()
                if not folder_id:
                    raise RuntimeError("Could not locate or create 'Soleneth_Sync' folder in Google Drive.")

                cfg = self._get_config()
                sync_cfg = cfg.setdefault("sync", {})
                device_id = str(sync_cfg.get("device_id") or str(uuid.uuid4()))
                device_name = str(sync_cfg.get("device_name") or socket.gethostname() or "Soleneth-PC")
                last_synced_utc = str(sync_cfg.get("last_synced_utc") or "")
                last_synced_hashes = dict(sync_cfg.get("last_synced_hashes") or {})

                local_bundles = self.collect_local_bundles()
                local_hashes = {k: sha for k, (_, sha) in local_bundles.items()}

                remote_files = client.list_files(folder_id)
                manifest_entry = remote_files.get(MANIFEST_FILENAME)
                cloud_manifest: Optional[Dict[str, Any]] = None
                if manifest_entry and manifest_entry.get("id"):
                    raw_m = client.download_bytes(str(manifest_entry["id"]))
                    cloud_manifest = json.loads(raw_m.decode("utf-8"))

                cloud_bundles_meta = (cloud_manifest or {}).get("bundles") or {}
                cloud_hashes = {
                    k: str(v.get("sha256") or "")
                    for k, v in cloud_bundles_meta.items()
                    if isinstance(v, dict)
                }
                cloud_ts = str((cloud_manifest or {}).get("last_sync_utc") or "")

                if cloud_manifest is None:
                    local_changed = True
                    cloud_changed = False
                elif not last_synced_utc and not last_synced_hashes:
                    if local_hashes == cloud_hashes:
                        local_changed = False
                        cloud_changed = False
                    else:
                        # Fresh device joining an existing cloud sync -> clean pull
                        local_changed = False
                        cloud_changed = True
                else:
                    local_changed = (local_hashes != last_synced_hashes)
                    cloud_changed = (cloud_ts > last_synced_utc) or (cloud_hashes != last_synced_hashes)

                # Conflict detection
                if force_resolution is None and local_changed and cloud_changed:
                    local_diff = [
                        k for k in ALL_BUNDLES
                        if local_hashes.get(k) != last_synced_hashes.get(k)
                    ]
                    cloud_diff = [
                        k for k in ALL_BUNDLES
                        if cloud_hashes.get(k) != last_synced_hashes.get(k)
                    ]
                    self._state = "conflict"
                    self._conflict_details = {
                        "local_device_id": device_id,
                        "local_device_name": device_name,
                        "local_changed_bundles": local_diff,
                        "cloud_device_id": str((cloud_manifest or {}).get("last_device_id") or ""),
                        "cloud_device_name": str((cloud_manifest or {}).get("last_device_name") or "Remote Device"),
                        "cloud_last_sync_utc": cloud_ts,
                        "cloud_changed_bundles": cloud_diff,
                        "last_synced_utc": last_synced_utc,
                    }
                    return {
                        "success": False,
                        "action": "conflict",
                        "state": "conflict",
                        "conflict_details": copy.deepcopy(self._conflict_details),
                    }

                # Clean Pull or Force Keep Cloud
                if force_resolution == "keep_cloud" or (cloud_changed and not local_changed):
                    backup_path = self.create_pre_sync_backup()
                    downloaded: List[str] = []
                    for bname in ALL_BUNDLES:
                        c_sha = cloud_hashes.get(bname, "")
                        if not c_sha:
                            continue
                        if force_resolution == "keep_cloud" or c_sha != local_hashes.get(bname):
                            f_info = remote_files.get(bname)
                            if f_info and f_info.get("id"):
                                raw_b = client.download_bytes(str(f_info["id"]))
                                self._apply_downloaded_bundle(bname, raw_b)
                                downloaded.append(bname)

                    # Refresh local config cursor after portable_config merge
                    updated_cfg = self._get_config()
                    updated_sync = updated_cfg.setdefault("sync", {})
                    updated_sync["device_id"] = device_id
                    updated_sync["device_name"] = device_name
                    updated_sync["last_synced_utc"] = cloud_ts or _utc_now_iso()
                    # Recompute post-pull hashes so local machine matches cursor
                    post_bundles = self.collect_local_bundles()
                    updated_sync["last_synced_hashes"] = {k: sha for k, (_, sha) in post_bundles.items()}
                    updated_sync["drive_folder_id"] = folder_id
                    self._save_config(updated_cfg)

                    ledger_res = self._sync_document_drive_ledger()
                    self._conflict_details = None
                    self._state = "idle"
                    if callable(self._on_state_pulled):
                        try:
                            self._on_state_pulled()
                        except Exception as cb_err:
                            logger.debug("[SYNC] on_state_pulled callback error: %s", cb_err)
                    out_pulled: Dict[str, Any] = {
                        "success": True,
                        "action": "pulled",
                        "state": "idle",
                        "downloaded_bundles": downloaded,
                        "backup_path": backup_path,
                        "last_sync_utc": updated_sync["last_synced_utc"],
                    }
                    if ledger_res is not None:
                        out_pulled["ledger_sync"] = ledger_res
                    return out_pulled

                # Clean Push or Force Keep Local
                if force_resolution == "keep_local" or (local_changed and not cloud_changed):
                    now_utc = _utc_now_iso()
                    # Ensure manifest timestamp monotonically advances past previous cloud_ts
                    if cloud_ts and now_utc <= cloud_ts:
                        try:
                            dt = datetime.datetime.fromisoformat(cloud_ts.replace("Z", "+00:00"))
                            now_utc = (dt + datetime.timedelta(seconds=1)).isoformat().replace("+00:00", "Z")
                        except Exception:
                            pass

                    uploaded: List[str] = []
                    manifest_bundles: Dict[str, Any] = {}
                    for bname in ALL_BUNDLES:
                        bbytes, bsha = local_bundles[bname]
                        existing_meta = remote_files.get(bname)
                        existing_id = str(existing_meta["id"]) if (existing_meta and existing_meta.get("id")) else None
                        prev_cloud_sha = cloud_hashes.get(bname, "")
                        if bsha != prev_cloud_sha or existing_id is None:
                            mime = "application/zip" if bname.endswith(".zip") else "application/json"
                            client.upload_bytes(
                                folder_id=folder_id,
                                filename=bname,
                                content=bbytes,
                                mime_type=mime,
                                existing_file_id=existing_id,
                            )
                            uploaded.append(bname)
                            mod_ts = now_utc
                        else:
                            mod_ts = str((cloud_bundles_meta.get(bname) or {}).get("modified_utc") or now_utc)
                        manifest_bundles[bname] = {
                            "sha256": bsha,
                            "size": len(bbytes),
                            "modified_utc": mod_ts,
                        }

                    new_manifest = {
                        "schema_version": SYNC_SCHEMA_VERSION,
                        "last_device_id": device_id,
                        "last_device_name": device_name,
                        "last_sync_utc": now_utc,
                        "bundles": manifest_bundles,
                    }
                    existing_manifest_id = str(manifest_entry["id"]) if (manifest_entry and manifest_entry.get("id")) else None
                    client.upload_bytes(
                        folder_id=folder_id,
                        filename=MANIFEST_FILENAME,
                        content=_canonical_json_bytes(new_manifest),
                        mime_type="application/json",
                        existing_file_id=existing_manifest_id,
                    )

                    sync_cfg["device_id"] = device_id
                    sync_cfg["device_name"] = device_name
                    sync_cfg["last_synced_utc"] = now_utc
                    sync_cfg["last_synced_hashes"] = dict(local_hashes)
                    sync_cfg["drive_folder_id"] = folder_id
                    self._save_config(cfg)

                    ledger_res = self._sync_document_drive_ledger()
                    self._conflict_details = None
                    self._state = "idle"
                    out_pushed: Dict[str, Any] = {
                        "success": True,
                        "action": "pushed",
                        "state": "idle",
                        "uploaded_bundles": uploaded,
                        "last_sync_utc": now_utc,
                    }
                    if ledger_res is not None:
                        out_pushed["ledger_sync"] = ledger_res
                    return out_pushed

                # Up-to-date (no-op)
                if cloud_ts and cloud_ts != last_synced_utc:
                    sync_cfg["last_synced_utc"] = cloud_ts
                    sync_cfg["last_synced_hashes"] = dict(local_hashes)
                    sync_cfg["drive_folder_id"] = folder_id
                    self._save_config(cfg)
                ledger_res = self._sync_document_drive_ledger()
                self._conflict_details = None
                self._state = "idle"
                out_noop: Dict[str, Any] = {
                    "success": True,
                    "action": "noop",
                    "state": "idle",
                    "last_sync_utc": str(sync_cfg.get("last_synced_utc") or cloud_ts),
                }
                if ledger_res is not None:
                    out_noop["ledger_sync"] = ledger_res
                return out_noop
            except Exception as exc:
                self._state = "error"
                self._last_error = str(exc)
                logger.warning("[SYNC] Sync failed: %s", exc)
                return {
                    "success": False,
                    "action": "error",
                    "state": "error",
                    "error": self._last_error,
                }

    def _sync_document_drive_ledger(self) -> Optional[Dict[str, Any]]:
        """Reconciles `drive_sync_ledger.json` with `Drive/Soleneth/drive_sync_ledger.json` by timestamp."""
        sync_fn = getattr(self.oauth_manager, "sync_drive_ledger_with_cloud", None) if self.oauth_manager is not None else None
        if not callable(sync_fn):
            return None
        try:
            ledger_path = os.path.join(self._user_data_dir, "data", "drive_sync_ledger.json")
            res = sync_fn(ledger_path=ledger_path)
            return dict(res) if isinstance(res, dict) else None
        except Exception as exc:
            logger.warning("[SYNC] Document Drive ledger sync failed: %s", exc)
            return {"success": False, "action": "error", "error": str(exc)}

    def resolve_conflict(self, resolution: str) -> Dict[str, Any]:
        """Resolves a pending sync conflict using `'keep_local'` or `'keep_cloud'`."""
        clean = str(resolution or "").strip().lower()
        if clean not in ("keep_local", "keep_cloud"):
            return {"success": False, "error": "Resolution must be 'keep_local' or 'keep_cloud'."}
        return self.sync_now(force_resolution=clean)
