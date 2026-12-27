"""
core/game_extensions.py - Tier 2 Opt-In Shareable Python Game Extensions Loader.

Allows community developers to share optional `.py` extensions alongside pure-JSON
`.solenethmodule.json` files when a game requires custom logic beyond declarative JSON
(e.g., async job-polling APIs, binary shared-memory/UDP telemetry, custom tools).

Security model:
- Pure JSON `.solenethmodule.json` files remain 100% zero-code and auto-load safely.
- Any `.py` extension in `data/game_extensions/<module_id>/` is DISABLED by default
  until explicitly trusted by the user via `trust_game_extension(module_id)`.
- Trust records store the SHA-256 hash of the `.py` file; any modification to the
  file automatically invalidates trust until re-approved.
- Uses `importlib.util.spec_from_file_location` so community `.py` extensions work
  seamlessly both in source mode and inside PyInstaller builds.
"""

import base64
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import sys
import types
from typing import Any, Callable, Dict, List, Optional, Tuple, Union

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from core.logger import get_logger
from core.paths import resource_path, user_data_path

logger = get_logger("GameExtensions")

TRUST_REGISTRY_FILENAME = "trusted_extensions.json"
OFFICIAL_PUBLIC_KEY_B64 = "nT55d1N3glNDCj/HGS4QciGaMcRVgSa13tuf5vOQn5A="
_SHA256_HEX_RE = re.compile(r"^[0-9a-fA-F]{64}$")
_FORBIDDEN_EXT_SUFFIXES = frozenset({".pyc", ".pyd", ".dll", ".exe"})


class GameExtension:
    """
    Base class for shareable Tier 2 community Python game extensions.
    Subclasses may override any subset of hooks; unused hooks return None.
    """

    module_id: str = ""
    version: str = "1.0.0"
    author: str = ""
    description: str = ""

    def scan_binds(self, profile: Dict[str, Any]) -> Optional[Dict[str, dict]]:
        """Optional custom keybinds scanner. Return dict of phrase -> bind spec, or None to fall back."""
        return None

    def query_intel(
        self,
        query: str,
        category: str = "market",
        location: Optional[str] = None,
        telemetry: Optional[Dict[str, Any]] = None,
        profile: Optional[Dict[str, Any]] = None,
    ) -> Optional[Dict[str, Any]]:
        """Optional custom intel provider. Return result dict with 'status'/'intel', or None to fall back."""
        return None

    def normalize_intel_query(
        self,
        query: str,
        category: str,
        intel_endpoints: Optional[Dict[str, Any]] = None,
        telemetry: Optional[Dict[str, Any]] = None,
        profile: Optional[Dict[str, Any]] = None,
    ) -> Tuple[str, str]:
        """Optional hook to normalize or remap `(query, category)` before declarative REST intel dispatch."""
        return query, category

    def create_telemetry_adapter(
        self,
        game_id: str,
        profile: Optional[Dict[str, Any]] = None,
        on_milestone: Optional[Callable[..., None]] = None,
    ) -> Optional[Any]:
        """Optional custom telemetry adapter instance (subclassing BaseTelemetryAdapter), or None."""
        return None

    def register_tools(self, dispatcher: Any, game_manager: Any, engine: Any = None) -> List[str]:
        """Optional extra tool registrations. Return list of registered tool names."""
        return []

    def matches_game(self, game_id: str, profile: Optional[Dict[str, Any]] = None) -> bool:
        """Returns True if this extension applies to `game_id` / `profile`."""
        norm_mod = _normalize_module_id(self.module_id)
        if not norm_mod:
            return False
        if isinstance(profile, dict):
            prof_mod = _normalize_module_id(profile.get("module_id") or "")
            if prof_mod and prof_mod == norm_mod:
                return True
        norm_gid = _normalize_module_id(game_id)
        return norm_gid == norm_mod or norm_gid.startswith(f"{norm_mod}_")

    def start(self, game_manager: Any, engine: Any = None) -> None:
        """Optional lifecycle hook called when GameEngine initializes active extensions."""
        return None

    def stop(self) -> None:
        """Optional lifecycle hook called during GameEngine shutdown."""
        return None

    def on_telemetry_event(
        self,
        game_id: str,
        event_type: str,
        raw_event: Dict[str, Any],
        state_snapshot: Dict[str, Any],
    ) -> None:
        """Optional hook called on every live telemetry/journal event for matching games."""
        return None

    def handle_bridge_action(
        self,
        action: str,
        payload: Dict[str, Any],
        game_manager: Any = None,
        engine: Any = None,
    ) -> Optional[Dict[str, Any]]:
        """Optional generic bridge dispatcher for game-specific UI/panel actions."""
        return None

    def intercept_voice_command(
        self,
        raw_prompt: str,
        clean_cmd: str,
        *,
        game_id: str,
        game_manager: Any = None,
        game_engine: Any = None,
        agent_name: str = "Soleneth",
    ) -> Optional[Dict[str, Any]]:
        """
        Optional zero-API fast-path voice command interceptor for game-specific actions.
        Return a dict with keys (`handled`, `action_type`, `user_message`, `tts_message`,
        `skip_llm`, `details`) or None if not handled.
        """
        return None

    def get_callout_toggles(self) -> List[Dict[str, Any]]:
        """Return module-specific callout toggles: [{"key": str, "label": str, "icon": str, "default": bool, "description": str}]."""
        return []

    def on_callout_settings_changed(self, game_id: str, settings: Dict[str, bool]) -> None:
        """Optional hook called when per-game module callout toggles are updated."""
        return None

    def get_poi_extra_section(self, game_id: str) -> Optional[Dict[str, Any]]:
        """Optional descriptor for a game-specific extension section rendered beneath POIs & Saved Locations."""
        return None

    def describe_cargo_context(self, state_snapshot: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]:
        """
        Optional game-specific cargo/inventory value & risk classification for commentary filters.
        Returns a dict with `highest_tier`, `has_notable_cargo`, `prompt_guidance`, etc., plus
        optional commentary-filtering keys (`commentary_items`, `commentary_tons`,
        `ignored_utility_only`, `suppress_cargo_commentary`), or None.
        """
        return None

    def get_crew_voice_filter_profile(
        self,
        state_snapshot: Optional[Dict[str, Any]] = None,
        profile: Optional[Dict[str, Any]] = None,
    ) -> Optional[Dict[str, Any]]:
        """
        Optional hook returning a voice DSP filter spec (e.g. secure remote comms link)
        for crew TTS when the player is away from the crew/bridge, or None for clean audio.
        """
        return None

    def describe_chitchat_context(
        self,
        state_snapshot: Optional[Dict[str, Any]] = None,
        event_type: str = "",
        profile: Optional[Dict[str, Any]] = None,
    ) -> Optional[Dict[str, Any]]:
        """
        Optional hook returning a game-specific chatter context override dict:
        {
            "context_mode": str,                  # key into module chitchat_context_decks
            "phase_override": str,                # replaces generic docked/cruising phase string
            "grounding": str,                     # extra grounding rules appended to prompt
            "suppress_cargo_grounding": bool,     # hides ship cargo hold grounding
            "suppress_route_grounding": bool,     # hides ship route plotter grounding
            "suppress_ship_status_context": bool, # omits empty-cargo summary in idle loop
        }
        Return None for default behavior.
        """
        return None

    def describe_chitchat_grounding(
        self,
        state_snapshot: Optional[Dict[str, Any]] = None,
        event_type: str = "",
        game_id: str = "",
        theme_seed: str = "",
        context_note: str = "",
        banter_angle: str = "",
    ) -> str:
        """
        Optional hook returning live game-specific grounding rules appended to crew
        chatter prompts (e.g. docking facility type, active system bodies, engineer
        unlock progress). Return "" for no extra grounding.
        """
        return ""

    def resolve_event_chatter_routing(
        self,
        game_id: str,
        event_type: str,
        raw_event: Dict[str, Any],
        state_snapshot: Dict[str, Any],
    ) -> Optional[str]:
        """
        Optional hook allowing an extension that handles ambient/ATC callouts on telemetry
        events to coordinate speaker ownership with CompanionChitChatManager.
        Return "suppress" (extension handled or rolled quiet), "force_crew" (extension
        rolled Ship Crew so ChitChat should bypass event_prob/cooldown gating), or None.
        """
        return None

    def enrich_panel_telemetry(
        self,
        game_id: str,
        telemetry: Dict[str, Any],
        game_manager: Any = None,
    ) -> Optional[Dict[str, Any]]:
        """Optional hook allowing an active extension to attach extra read-only telemetry blocks for the custom panel."""
        return None

    def describe_live_telemetry_context(
        self,
        game_id: str,
        state_snapshot: Optional[Dict[str, Any]] = None,
        profile: Optional[Dict[str, Any]] = None,
    ) -> str:
        """Optional concise live objectives/missions/context summary injected into PTT telemetry and contextual crew chatter."""
        return ""

    def get_system_prompt_hint(
        self,
        game_id: str,
        profile: Optional[Dict[str, Any]] = None,
    ) -> str:
        """Optional extra in-character tool/workflow guidance appended to the Game Mode system prompt."""
        return ""

    def get_data_sandbox_config(
        self,
        game_id: str,
        profile: Optional[Dict[str, Any]] = None,
        game_manager: Any = None,
    ) -> Optional[Dict[str, Any]]:
        """
        Optional declarative read-only Game Data Sandbox config for `game_id`:
        return dict with `allowed_hosts`, `read_roots`, `telemetry_dir`, and/or `data_dir`.
        """
        return None


def get_extensions_dir(base_dir: Optional[str] = None) -> str:
    path = base_dir or user_data_path("data", "game_extensions")
    os.makedirs(path, exist_ok=True)
    return path


def _compute_sha256(file_path: str) -> str:
    h = hashlib.sha256()
    with open(file_path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _trust_registry_path(base_dir: Optional[str] = None) -> str:
    return os.path.join(get_extensions_dir(base_dir), TRUST_REGISTRY_FILENAME)


def _load_trust_registry(base_dir: Optional[str] = None) -> Dict[str, Any]:
    reg_path = _trust_registry_path(base_dir)
    if not os.path.isfile(reg_path):
        return {}
    try:
        with open(reg_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_trust_registry(registry: Dict[str, Any], base_dir: Optional[str] = None) -> None:
    reg_path = _trust_registry_path(base_dir)
    os.makedirs(os.path.dirname(reg_path), exist_ok=True)
    tmp_path = f"{reg_path}.{os.getpid()}.tmp"
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(registry, f, indent=2)
    os.replace(tmp_path, reg_path)


def _normalize_module_id(module_id: str) -> str:
    return "".join(c if c.isalnum() or c == "_" else "_" for c in str(module_id or "").strip().lower()).strip("_")


def resolve_extension_script(
    module_id: str,
    script_name: str = "extension.py",
    base_dir: Optional[str] = None,
) -> Optional[str]:
    """
    Safely resolves a `.py` extension path inside `data/game_extensions/<module_id>/`.
    Prevents directory traversal outside the extension folder.
    """
    norm_id = _normalize_module_id(module_id)
    if not norm_id:
        return None
    safe_script = os.path.basename(str(script_name or "extension.py").strip())
    if not safe_script.endswith(".py"):
        return None

    ext_root = os.path.realpath(get_extensions_dir(base_dir))
    candidate = os.path.realpath(os.path.join(ext_root, norm_id, safe_script))
    if not candidate.startswith(ext_root + os.sep):
        return None
    if os.path.isfile(candidate):
        return candidate

    # Fallback: check plugin.py if default extension.py wasn't found
    if safe_script == "extension.py":
        alt = os.path.realpath(os.path.join(ext_root, norm_id, "plugin.py"))
        if alt.startswith(ext_root + os.sep) and os.path.isfile(alt):
            return alt
    return None


def list_game_extensions(base_dir: Optional[str] = None) -> List[Dict[str, Any]]:
    """Discovers all installed `.py` game extensions and reports their SHA-256 trust status."""
    ext_root = get_extensions_dir(base_dir)
    registry = _load_trust_registry(base_dir)
    items: List[Dict[str, Any]] = []

    if not os.path.isdir(ext_root):
        return items

    for entry in sorted(os.listdir(ext_root)):
        subdir = os.path.join(ext_root, entry)
        if not os.path.isdir(subdir):
            continue
        script_path = resolve_extension_script(entry, base_dir=base_dir)
        if not script_path:
            continue
        sha = _compute_sha256(script_path)
        trust_rec = registry.get(entry) if isinstance(registry.get(entry), dict) else {}
        is_trusted = bool(trust_rec.get("trusted") and trust_rec.get("sha256") == sha)
        hash_changed = bool(trust_rec.get("trusted") and trust_rec.get("sha256") and trust_rec.get("sha256") != sha)
        items.append({
            "module_id": entry,
            "script_path": script_path,
            "sha256": sha,
            "trusted": is_trusted,
            "hash_changed": hash_changed,
        })
    return items


def trust_game_extension(
    module_id: str,
    script_name: str = "extension.py",
    base_dir: Optional[str] = None,
) -> Dict[str, Any]:
    """Explicitly trusts a `.py` extension by recording its current SHA-256 hash."""
    norm_id = _normalize_module_id(module_id)
    script_path = resolve_extension_script(norm_id, script_name=script_name, base_dir=base_dir)
    if not script_path:
        return {"success": False, "error": f"No Python extension found for '{module_id}'."}

    sha = _compute_sha256(script_path)
    registry = _load_trust_registry(base_dir)
    registry[norm_id] = {
        "trusted": True,
        "sha256": sha,
        "script": os.path.basename(script_path),
    }
    _save_trust_registry(registry, base_dir=base_dir)
    _LOADED_EXTENSIONS.pop((norm_id, script_path), None)
    return {"success": True, "module_id": norm_id, "sha256": sha, "trusted": True}


def revoke_game_extension(module_id: str, base_dir: Optional[str] = None) -> Dict[str, Any]:
    """Revokes trust for a `.py` extension and clears any cached instance."""
    norm_id = _normalize_module_id(module_id)
    registry = _load_trust_registry(base_dir)
    registry.pop(norm_id, None)
    _save_trust_registry(registry, base_dir=base_dir)
    for key in list(_LOADED_EXTENSIONS.keys()):
        if key[0] == norm_id:
            _LOADED_EXTENSIONS.pop(key, None)
    return {"success": True, "module_id": norm_id, "trusted": False}


def import_game_extension(
    module_id: str,
    source_py_path: str,
    base_dir: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Imports a user-supplied `.py` community extension into `data/game_extensions/<module_id>/extension.py`.
    Imported extensions start UNTRUSTED by default until the user explicitly approves their SHA-256 hash.
    """
    import shutil

    norm_id = _normalize_module_id(module_id)
    if not norm_id:
        return {"success": False, "error": "Invalid game/module ID for extension import."}
    src = str(source_py_path or "").strip()
    if not src or not os.path.isfile(src):
        return {"success": False, "error": f"Source Python file not found: {src}"}
    if not src.lower().endswith(".py"):
        return {"success": False, "error": "Community extensions must be Python (.py) files."}
    if os.path.getsize(src) <= 0:
        return {"success": False, "error": "Selected Python extension file is empty."}

    ext_root = os.path.realpath(get_extensions_dir(base_dir))
    target_dir = os.path.realpath(os.path.join(ext_root, norm_id))
    if not target_dir.startswith(ext_root + os.sep):
        return {"success": False, "error": "Invalid extension directory path."}
    os.makedirs(target_dir, exist_ok=True)
    dest_path = os.path.join(target_dir, "extension.py")

    try:
        shutil.copyfile(src, dest_path)
    except Exception as exc:
        return {"success": False, "error": f"Failed copying extension file: {exc}"}

    # Revoke any prior trust so the newly imported file requires explicit SHA-256 approval
    revoke_game_extension(norm_id, base_dir=base_dir)
    sha = _compute_sha256(dest_path)
    return {
        "success": True,
        "module_id": norm_id,
        "script_path": dest_path,
        "sha256": sha,
        "trusted": False,
        "message": f"Imported Python extension for '{norm_id}'. Click 'Trust & Enable' after reviewing to activate it.",
    }


def delete_game_extension(module_id: str, base_dir: Optional[str] = None) -> Dict[str, Any]:
    """Revokes trust and removes an installed `.py` game extension from disk."""
    norm_id = _normalize_module_id(module_id)
    if not norm_id:
        return {"success": False, "error": "Invalid module ID."}
    revoke_game_extension(norm_id, base_dir=base_dir)
    ext_root = os.path.realpath(get_extensions_dir(base_dir))
    target_dir = os.path.realpath(os.path.join(ext_root, norm_id))
    if not target_dir.startswith(ext_root + os.sep):
        return {"success": False, "error": "Invalid extension directory path."}
    removed = False
    for fname in ("extension.py", "plugin.py"):
        fpath = os.path.join(target_dir, fname)
        if os.path.isfile(fpath):
            try:
                os.remove(fpath)
                removed = True
            except Exception as exc:
                return {"success": False, "error": f"Failed deleting {fname}: {exc}"}
    try:
        if os.path.isdir(target_dir) and not os.listdir(target_dir):
            os.rmdir(target_dir)
    except Exception:
        pass
    return {"success": True, "module_id": norm_id, "removed": removed}


# Cache: (module_id, script_path) -> (sha256, GameExtension instance)
_LOADED_EXTENSIONS: Dict[tuple, tuple] = {}


def load_trusted_extension(
    module_id: str,
    script_name: str = "extension.py",
    base_dir: Optional[str] = None,
) -> Optional[GameExtension]:
    """
    Loads and returns a `GameExtension` instance ONLY if the `.py` file exists
    AND its current SHA-256 matches the user's explicit trust registry entry.
    """
    norm_id = _normalize_module_id(module_id)
    if not norm_id:
        return None
    script_path = resolve_extension_script(norm_id, script_name=script_name, base_dir=base_dir)
    if not script_path:
        return None

    current_sha = _compute_sha256(script_path)
    registry = _load_trust_registry(base_dir)
    trust_rec = registry.get(norm_id)
    if not isinstance(trust_rec, dict) or not trust_rec.get("trusted"):
        return None
    if trust_rec.get("sha256") != current_sha:
        logger.warning(
            "Extension '%s' hash mismatch (file modified since approval); skipping load until re-trusted.",
            norm_id,
        )
        return None

    cache_key = (norm_id, script_path)
    cached = _LOADED_EXTENSIONS.get(cache_key)
    if cached and cached[0] == current_sha:
        return cached[1]

    try:
        spec = importlib.util.spec_from_file_location(f"soleneth_game_ext_{norm_id}", script_path)
        if spec is None or spec.loader is None:
            return None
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        ext_instance: Optional[GameExtension] = None
        if hasattr(mod, "create_extension") and callable(mod.create_extension):
            ext_instance = mod.create_extension()
        elif hasattr(mod, "EXTENSION") and isinstance(mod.EXTENSION, GameExtension):
            ext_instance = mod.EXTENSION
        else:
            for attr in vars(mod).values():
                if isinstance(attr, type) and issubclass(attr, GameExtension) and attr is not GameExtension:
                    ext_instance = attr()
                    break

        if ext_instance is not None:
            if not getattr(ext_instance, "module_id", ""):
                ext_instance.module_id = norm_id
            _LOADED_EXTENSIONS[cache_key] = (current_sha, ext_instance)
            logger.info("Loaded trusted Tier 2 game extension '%s' (%s).", norm_id, os.path.basename(script_path))
        return ext_instance
    except Exception as e:
        logger.warning("Failed loading trusted game extension '%s': %s", norm_id, e)
        return None


# =========================================================================
# Official Ed25519 Signature Verification & Unified Extension Precedence
# =========================================================================

_OTA_NS = "soleneth_ext"
_BUNDLED_NS = "soleneth_bundled_ext"
_BUNDLED_EXTENSIONS: Dict[tuple, GameExtension] = {}
_OTA_EXTENSIONS: Dict[tuple, GameExtension] = {}


def get_synced_modules_dir(base_dir: Optional[str] = None) -> str:
    """Returns the writable OTA synced module root (`data/game_modules/`)."""
    path = base_dir or user_data_path("data", "game_modules")
    os.makedirs(path, exist_ok=True)
    return path


def _has_python_files(ext_dir: Union[Path, str]) -> bool:
    p = Path(ext_dir)
    if not p.is_dir():
        return False
    for root, dirs, files in os.walk(p):
        dirs[:] = [d for d in dirs if d != "__pycache__"]
        if any(f.endswith(".py") for f in files):
            return True
    return False


def _is_safe_manifest_rel_path(rel_path: Any) -> bool:
    if not isinstance(rel_path, str) or not rel_path.strip():
        return False
    raw = rel_path.strip()
    if raw.startswith("/") or raw.startswith("\\") or "\\" in raw or ":" in raw:
        return False
    parts = raw.split("/")
    if any(part in ("", ".", "..") for part in parts):
        return False
    return raw.endswith(".py")


def verify_signed_extension_dir(
    ext_dir: Union[Path, str],
    expected_module_id: str,
) -> Tuple[bool, str]:
    """
    Verifies an extension directory against `extension.sig.json` using the
    embedded `OFFICIAL_PUBLIC_KEY_B64` Ed25519 key and strict 1-to-1 file parity.
    """
    ext_path = Path(ext_dir)
    if not ext_path.is_dir():
        return False, f"Extension directory does not exist: {ext_path}"

    sig_path = ext_path / "extension.sig.json"
    if not sig_path.is_file():
        return False, "Missing extension.sig.json"

    try:
        data = json.loads(sig_path.read_text(encoding="utf-8"))
    except Exception as exc:
        return False, f"Invalid extension.sig.json: {exc}"

    if not isinstance(data, dict):
        return False, "extension.sig.json must be a JSON object"
    if type(data.get("schema_version")) is not int or data.get("schema_version") != 1:
        return False, "Unsupported or missing schema_version (expected 1)"
    if data.get("algorithm") != "ed25519":
        return False, "Unsupported or missing algorithm (expected 'ed25519')"
    if data.get("module_id") != expected_module_id:
        return False, f"module_id mismatch (expected '{expected_module_id}', got '{data.get('module_id')}')"

    files_manifest = data.get("files")
    if not isinstance(files_manifest, dict) or not files_manifest:
        return False, "Manifest 'files' must be a non-empty dictionary"

    for rel_key, digest in files_manifest.items():
        if not _is_safe_manifest_rel_path(rel_key):
            return False, f"Unsafe or invalid manifest file path: {rel_key!r}"
        if not isinstance(digest, str) or not _SHA256_HEX_RE.match(digest):
            return False, f"Invalid SHA-256 digest for '{rel_key}'"

    sig_b64 = data.get("signature")
    if not isinstance(sig_b64, str) or not sig_b64.strip():
        return False, "Missing or empty 'signature'"

    try:
        sig_bytes = base64.b64decode(sig_b64.strip(), validate=True)
    except Exception as exc:
        return False, f"Invalid Base64 signature: {exc}"

    try:
        pub_bytes = base64.b64decode(OFFICIAL_PUBLIC_KEY_B64.strip(), validate=True)
        pub_key = Ed25519PublicKey.from_public_bytes(pub_bytes)
    except Exception as exc:
        return False, f"Invalid official public key: {exc}"

    # Scan ext_dir recursively for .py files (skipping __pycache__) and reject binary executables/bytecode
    ext_root_real = os.path.realpath(str(ext_path))
    disk_py_files: Dict[str, Path] = {}
    for root, dirs, filenames in os.walk(ext_root_real):
        dirs[:] = [d for d in dirs if d != "__pycache__"]
        for fname in filenames:
            fpath = Path(root) / fname
            low_name = fname.lower()
            ext_suffix = os.path.splitext(low_name)[1]
            if ext_suffix in _FORBIDDEN_EXT_SUFFIXES:
                return False, f"Forbidden compiled/binary file present: {fname}"
            if low_name.endswith(".py"):
                rel_posix = fpath.relative_to(ext_root_real).as_posix()
                disk_py_files[rel_posix] = fpath

    manifest_keys = set(files_manifest.keys())
    disk_keys = set(disk_py_files.keys())
    missing_on_disk = sorted(manifest_keys - disk_keys)
    if missing_on_disk:
        return False, f"Manifest file(s) missing on disk: {', '.join(missing_on_disk)}"
    extra_on_disk = sorted(disk_keys - manifest_keys)
    if extra_on_disk:
        return False, f"Unsigned .py file(s) not in manifest: {', '.join(extra_on_disk)}"

    # Verify raw-byte SHA-256 of every .py file
    for rel_posix, fpath in disk_py_files.items():
        expected_hex = files_manifest[rel_posix].lower()
        actual_hex = hashlib.sha256(fpath.read_bytes()).hexdigest().lower()
        if actual_hex != expected_hex:
            return False, f"SHA-256 mismatch for '{rel_posix}'"

    payload = {
        "schema_version": data["schema_version"],
        "module_id": data["module_id"],
        "algorithm": data["algorithm"],
        "files": data["files"],
    }
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    try:
        pub_key.verify(sig_bytes, canonical)
    except InvalidSignature:
        return False, "Ed25519 signature verification failed (InvalidSignature)"
    except Exception as exc:
        return False, f"Ed25519 signature verification error: {exc}"

    return True, "Verified official Ed25519 signature"


def get_bundled_modules_dir(base_dir: Optional[str] = None) -> str:
    return base_dir or resource_path("assets", "game_modules")


def resolve_bundled_extension_script(
    module_id: str,
    script_name: str = "extension.py",
    base_dir: Optional[str] = None,
) -> Optional[str]:
    norm_id = _normalize_module_id(module_id)
    if not norm_id:
        return None
    safe_script = os.path.basename(str(script_name or "extension.py").strip())
    if not safe_script.endswith(".py"):
        return None
    mod_root = os.path.realpath(get_bundled_modules_dir(base_dir))
    candidate = os.path.realpath(os.path.join(mod_root, norm_id, safe_script))
    if not candidate.startswith(mod_root + os.sep):
        return None
    return candidate if os.path.isfile(candidate) else None


def _ensure_namespace_package(root_ns: str, norm_id: str, mod_dir: str) -> str:
    if root_ns not in sys.modules:
        root_pkg = types.ModuleType(root_ns)
        root_pkg.__path__ = [os.path.dirname(mod_dir)]
        sys.modules[root_ns] = root_pkg
    pkg_name = f"{root_ns}.{norm_id}"
    pkg = sys.modules.get(pkg_name)
    if pkg is None:
        pkg = types.ModuleType(pkg_name)
        pkg.__path__ = [mod_dir]
        sys.modules[pkg_name] = pkg
    else:
        pkg.__path__ = [mod_dir]
    return pkg_name


def _load_submodule_from_dir(root_ns: str, norm_id: str, mod_dir: str, submodule_name: str) -> Optional[Any]:
    sub_clean = os.path.splitext(os.path.basename(str(submodule_name or "").strip()))[0]
    if not norm_id or not sub_clean:
        return None
    real_mod_dir = os.path.realpath(mod_dir)
    script_path = os.path.realpath(os.path.join(real_mod_dir, f"{sub_clean}.py"))
    if not script_path.startswith(real_mod_dir + os.sep) or not os.path.isfile(script_path):
        return None

    pkg_name = _ensure_namespace_package(root_ns, norm_id, real_mod_dir)
    full_name = f"{pkg_name}.{sub_clean}"
    existing = sys.modules.get(full_name)
    if existing is not None and os.path.realpath(getattr(existing, "__file__", "") or "") == script_path:
        return existing

    try:
        spec = importlib.util.spec_from_file_location(full_name, script_path)
        if spec is None or spec.loader is None:
            return None
        mod = importlib.util.module_from_spec(spec)
        mod.__package__ = pkg_name
        sys.modules[full_name] = mod
        spec.loader.exec_module(mod)
        return mod
    except Exception as e:
        sys.modules.pop(full_name, None)
        logger.warning("Failed loading extension submodule '%s.%s': %s", norm_id, sub_clean, e)
        return None


def _instantiate_extension_from_module(mod: Any, norm_id: str) -> Optional[GameExtension]:
    ext_instance: Optional[GameExtension] = None
    if hasattr(mod, "create_extension") and callable(mod.create_extension):
        ext_instance = mod.create_extension()
    elif hasattr(mod, "EXTENSION") and isinstance(mod.EXTENSION, GameExtension):
        ext_instance = mod.EXTENSION
    else:
        for attr in vars(mod).values():
            if isinstance(attr, type) and issubclass(attr, GameExtension) and attr is not GameExtension:
                ext_instance = attr()
                break
    if ext_instance is not None and not getattr(ext_instance, "module_id", ""):
        ext_instance.module_id = norm_id
    return ext_instance


def invalidate_extension_cache(module_id: str) -> None:
    """Clears cached extension instances and `sys.modules` entries for `module_id`."""
    norm_id = _normalize_module_id(module_id)
    if not norm_id:
        return
    for cache in (_OTA_EXTENSIONS, _BUNDLED_EXTENSIONS, _LOADED_EXTENSIONS):
        for key in [k for k in cache if k[0] == norm_id]:
            cache.pop(key, None)
    for prefix in (f"{_OTA_NS}.{norm_id}", f"{_BUNDLED_NS}.{norm_id}"):
        for mod_name in [m for m in sys.modules if m == prefix or m.startswith(prefix + ".")]:
            sys.modules.pop(mod_name, None)


def _resolve_ota_verified_dir(norm_id: str, synced_dir: Optional[str] = None) -> Optional[str]:
    ota_root = os.path.realpath(get_synced_modules_dir(synced_dir))
    ota_dir = os.path.realpath(os.path.join(ota_root, norm_id))
    if not ota_dir.startswith(ota_root + os.sep) or not _has_python_files(ota_dir):
        return None
    ok, reason = verify_signed_extension_dir(ota_dir, norm_id)
    if ok:
        return ota_dir
    logger.warning("Unsigned or tampered OTA extension '%s' in '%s' blocked from auto-trust (%s).", norm_id, ota_dir, reason)
    return None


def load_extension_submodule(
    module_id: str,
    submodule_name: str,
    synced_dir: Optional[str] = None,
    ext_base_dir: Optional[str] = None,
    bundled_dir: Optional[str] = None,
) -> Optional[Any]:
    """
    Loads a Python submodule following strict trust precedence:
    1. Verified Ed25519 OTA signed extension (`data/game_modules/<module_id>/`)
    2. Manually SHA-256 trusted Tier 2 community extension (`data/game_extensions/<module_id>/`)
    3. Bundled first-party fallback (`assets/game_modules/<module_id>/`)
    """
    norm_id = _normalize_module_id(module_id)
    if not norm_id:
        return None

    # 1. Verified Ed25519 OTA extension
    ota_dir = _resolve_ota_verified_dir(norm_id, synced_dir=synced_dir)
    if ota_dir is not None:
        mod = _load_submodule_from_dir(_OTA_NS, norm_id, ota_dir, submodule_name)
        if mod is not None:
            return mod

    # 2. Tier 2 Community / manually SHA-256 trusted extension (if extension.py is trusted)
    ext_script = resolve_extension_script(norm_id, base_dir=ext_base_dir)
    if ext_script and load_trusted_extension(norm_id, base_dir=ext_base_dir) is not None:
        mod = _load_submodule_from_dir(f"soleneth_tier2_ext", norm_id, os.path.dirname(ext_script), submodule_name)
        if mod is not None:
            return mod

    # 3. Bundled first-party fallback
    mod_root = os.path.realpath(get_bundled_modules_dir(bundled_dir))
    mod_dir = os.path.realpath(os.path.join(mod_root, norm_id))
    if mod_dir.startswith(mod_root + os.sep) and os.path.isdir(mod_dir):
        return _load_submodule_from_dir(_BUNDLED_NS, norm_id, mod_dir, submodule_name)
    return None


def load_bundled_submodule(
    module_id: str,
    submodule_name: str,
    base_dir: Optional[str] = None,
) -> Optional[Any]:
    """
    Loads an extension submodule. When `base_dir` is omitted, applies the full
    precedence (Verified OTA -> Trusted Tier 2 -> Bundled first-party).
    """
    if base_dir is not None:
        norm_id = _normalize_module_id(module_id)
        if not norm_id:
            return None
        mod_root = os.path.realpath(get_bundled_modules_dir(base_dir))
        mod_dir = os.path.realpath(os.path.join(mod_root, norm_id))
        if not mod_dir.startswith(mod_root + os.sep):
            return None
        return _load_submodule_from_dir(_BUNDLED_NS, norm_id, mod_dir, submodule_name)
    return load_extension_submodule(module_id, submodule_name)


def list_bundled_extensions(base_dir: Optional[str] = None) -> List[Dict[str, Any]]:
    """Discovers first-party bundled `.py` extensions in `assets/game_modules/`."""
    mod_root = get_bundled_modules_dir(base_dir)
    items: List[Dict[str, Any]] = []
    if not os.path.isdir(mod_root):
        return items
    for entry in sorted(os.listdir(mod_root)):
        subdir = os.path.join(mod_root, entry)
        if not os.path.isdir(subdir):
            continue
        script_path = resolve_bundled_extension_script(entry, base_dir=base_dir)
        if script_path:
            items.append({
                "module_id": _normalize_module_id(entry),
                "script_path": script_path,
                "bundled": True,
                "trusted": True,
            })
    return items


def load_bundled_extension(
    module_id: str,
    script_name: str = "extension.py",
    base_dir: Optional[str] = None,
) -> Optional[GameExtension]:
    """Loads an auto-trusted first-party `GameExtension` from `assets/game_modules/<module_id>/`."""
    norm_id = _normalize_module_id(module_id)
    if not norm_id:
        return None
    script_path = resolve_bundled_extension_script(norm_id, script_name=script_name, base_dir=base_dir)
    if not script_path:
        return None

    cache_key = (norm_id, script_path)
    if cache_key in _BUNDLED_EXTENSIONS:
        return _BUNDLED_EXTENSIONS[cache_key]

    sub_name = os.path.splitext(os.path.basename(script_path))[0]
    mod = _load_submodule_from_dir(_BUNDLED_NS, norm_id, os.path.dirname(script_path), sub_name)
    if mod is None:
        return None

    try:
        ext_instance = _instantiate_extension_from_module(mod, norm_id)
        if ext_instance is not None:
            _BUNDLED_EXTENSIONS[cache_key] = ext_instance
            logger.info("Loaded bundled first-party game extension '%s' (%s).", norm_id, os.path.basename(script_path))
        return ext_instance
    except Exception as e:
        logger.warning("Failed instantiating bundled game extension '%s': %s", norm_id, e)
        return None


def _load_ota_signed_extension(
    module_id: str,
    script_name: str = "extension.py",
    synced_dir: Optional[str] = None,
) -> Optional[GameExtension]:
    norm_id = _normalize_module_id(module_id)
    if not norm_id:
        return None
    ota_dir = _resolve_ota_verified_dir(norm_id, synced_dir=synced_dir)
    if ota_dir is None:
        return None
    safe_script = os.path.basename(str(script_name or "extension.py").strip())
    if not safe_script.endswith(".py"):
        return None
    script_path = os.path.realpath(os.path.join(ota_dir, safe_script))
    if not script_path.startswith(ota_dir + os.sep) or not os.path.isfile(script_path):
        return None

    cache_key = (norm_id, script_path)
    if cache_key in _OTA_EXTENSIONS:
        return _OTA_EXTENSIONS[cache_key]

    sub_name = os.path.splitext(safe_script)[0]
    mod = _load_submodule_from_dir(_OTA_NS, norm_id, ota_dir, sub_name)
    if mod is None:
        return None
    try:
        ext_instance = _instantiate_extension_from_module(mod, norm_id)
        if ext_instance is not None:
            _OTA_EXTENSIONS[cache_key] = ext_instance
            logger.info("Loaded verified Ed25519 OTA game extension '%s' (%s).", norm_id, safe_script)
        return ext_instance
    except Exception as e:
        logger.warning("Failed instantiating verified OTA extension '%s': %s", norm_id, e)
        return None


def load_game_extension(
    module_id: str,
    script_name: str = "extension.py",
    base_dir: Optional[str] = None,
    synced_dir: Optional[str] = None,
    bundled_dir: Optional[str] = None,
) -> Optional[GameExtension]:
    """
    Unified extension resolver following strict precedence:
    1. Verified Ed25519 OTA Signed Extension (`data/game_modules/<module_id>/`)
    2. Manually SHA-256 Trusted Tier 2 Community Extension (`data/game_extensions/<module_id>/`)
    3. Bundled First-Party Fallback (`assets/game_modules/<module_id>/`)
    """
    ota_ext = _load_ota_signed_extension(module_id, script_name=script_name, synced_dir=synced_dir)
    if ota_ext is not None:
        return ota_ext

    ext = load_trusted_extension(module_id, script_name=script_name, base_dir=base_dir)
    if ext is not None:
        return ext

    return load_bundled_extension(module_id, script_name=script_name, base_dir=bundled_dir)


def load_all_active_extensions(
    base_dir: Optional[str] = None,
    synced_dir: Optional[str] = None,
    bundled_dir: Optional[str] = None,
) -> Dict[str, GameExtension]:
    """
    Loads all active extensions respecting precedence:
    Bundled First-Party < Trusted Tier 2 Community < Verified Ed25519 OTA Signed.
    """
    active: Dict[str, GameExtension] = {}
    for info in list_bundled_extensions(base_dir=bundled_dir):
        mid = info["module_id"]
        ext = load_bundled_extension(mid, base_dir=bundled_dir)
        if ext is not None:
            active[mid] = ext

    for info in list_game_extensions(base_dir=base_dir):
        if not info.get("trusted"):
            continue
        mid = info["module_id"]
        ext = load_trusted_extension(mid, base_dir=base_dir)
        if ext is not None:
            active[mid] = ext

    ota_root = get_synced_modules_dir(synced_dir)
    if os.path.isdir(ota_root):
        for entry in sorted(os.listdir(ota_root)):
            sub = os.path.join(ota_root, entry)
            if not os.path.isdir(sub):
                continue
            mid = _normalize_module_id(entry)
            if not mid:
                continue
            ota_ext = _load_ota_signed_extension(mid, synced_dir=synced_dir)
            if ota_ext is not None:
                active[mid] = ota_ext
    return active


def list_all_game_extensions(
    base_dir: Optional[str] = None,
    synced_dir: Optional[str] = None,
    bundled_dir: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """
    Lists all discovered extensions (Verified OTA Signed, Tier 2 Community/Modified,
    and Bundled First-Party) with explicit trust badges for the Settings UI.
    """
    by_id: Dict[str, Dict[str, Any]] = {}

    for b in list_bundled_extensions(base_dir=bundled_dir):
        mid = b["module_id"]
        by_id[mid] = {
            "module_id": mid,
            "script_path": b["script_path"],
            "sha256": _compute_sha256(b["script_path"]),
            "trusted": True,
            "hash_changed": False,
            "auto_trusted": True,
            "origin": "bundled",
            "trust_tier": "official_signed",
            "trust_badge": "Official Signed (Auto-Trusted)",
            "can_revoke": False,
            "can_delete": False,
        }

    for item in list_game_extensions(base_dir=base_dir):
        mid = item["module_id"]
        by_id[mid] = {
            **item,
            "auto_trusted": False,
            "origin": "community",
            "trust_tier": "community_modified",
            "trust_badge": "Community / Modified (SHA-256 Gate)",
            "can_revoke": bool(item.get("trusted")),
            "can_delete": True,
        }

    ota_root = get_synced_modules_dir(synced_dir)
    if os.path.isdir(ota_root):
        for entry in sorted(os.listdir(ota_root)):
            subdir = os.path.join(ota_root, entry)
            if not os.path.isdir(subdir) or not _has_python_files(subdir):
                continue
            mid = _normalize_module_id(entry)
            if not mid:
                continue
            ok, reason = verify_signed_extension_dir(subdir, mid)
            ext_py = os.path.join(subdir, "extension.py")
            sha = _compute_sha256(ext_py) if os.path.isfile(ext_py) else ""
            if ok:
                by_id[mid] = {
                    "module_id": mid,
                    "script_path": ext_py if os.path.isfile(ext_py) else subdir,
                    "sha256": sha,
                    "trusted": True,
                    "hash_changed": False,
                    "auto_trusted": True,
                    "origin": "ota_signed",
                    "trust_tier": "official_signed",
                    "trust_badge": "Official Signed (Auto-Trusted)",
                    "can_revoke": False,
                    "can_delete": False,
                }
            else:
                # Unsigned or locally modified OTA folder: NEVER auto-trust
                by_id[mid] = {
                    "module_id": mid,
                    "script_path": ext_py if os.path.isfile(ext_py) else subdir,
                    "sha256": sha,
                    "trusted": False,
                    "hash_changed": True,
                    "auto_trusted": False,
                    "origin": "ota_modified",
                    "trust_tier": "community_modified",
                    "trust_badge": "Community / Modified (SHA-256 Gate)",
                    "verify_error": reason,
                    "can_revoke": False,
                    "can_delete": False,
                }

    return [by_id[k] for k in sorted(by_id.keys())]
