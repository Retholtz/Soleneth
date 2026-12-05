"""
core/module_manager.py - Unified Local & GitHub Repo Game Module Registry

Standardizes local `.solenethmodule.json` discovery (with read-only fallback for legacy
`.aethermodule.json`), provides a TTL-cached GitHub Repo index browser, and safely
validates and installs declarative JSON modules from trusted GitHub hosts.
"""

from __future__ import annotations

import glob
import json
import os
import re
import threading
import time
import urllib.parse
import urllib.request
from typing import Any, Callable, Dict, List, Optional, Tuple

from core.game_modules import (
    _load_module_entry,
    _normalize_id,
    get_game_modules_dirs,
    get_user_modules_dir,
    load_all_game_modules,
    sanitize_companion_tabs,
)
from core.logger import get_logger

logger = get_logger("ModuleManager")

DEFAULT_MODULE_REPO_INDEX_URL = (
    "https://raw.githubusercontent.com/soleneth-ai/soleneth-modules/main/index.json"
)
ALLOWED_REPO_HOSTS = frozenset({"raw.githubusercontent.com", "github.com"})
REPO_CACHE_TTL_SECONDS = 600.0  # 10 minutes
MAX_MODULE_BYTES = 2 * 1024 * 1024  # 2 MB


def is_trusted_repo_url(url: str) -> bool:
    """Returns True only for HTTPS URLs hosted on raw.githubusercontent.com or github.com."""
    raw = str(url or "").strip()
    if not raw:
        return False
    try:
        parsed = urllib.parse.urlparse(raw)
        if parsed.scheme.lower() != "https":
            return False
        host = (parsed.hostname or "").strip().lower()
        return host in ALLOWED_REPO_HOSTS
    except Exception:
        return False


def _parse_version_tuple(raw: Any) -> Tuple[int, ...]:
    nums = re.findall(r"\d+", str(raw or "0"))
    return tuple(int(n) for n in nums) if nums else (0,)


def is_newer_version(remote_ver: Any, local_ver: Any) -> bool:
    return _parse_version_tuple(remote_ver) > _parse_version_tuple(local_ver)


def _extract_hud_schema(mod_data: Dict[str, Any]) -> Dict[str, Any]:
    """Builds a safe declarative HUD preview schema from a loaded module JSON."""
    tabs = sanitize_companion_tabs(mod_data.get("companion_tabs"))
    raw_macros = mod_data.get("macros") or mod_data.get("voice_macros") or mod_data.get("default_macros") or {}
    macros_list: List[Dict[str, str]] = []
    if isinstance(raw_macros, dict):
        for k, v in raw_macros.items():
            if isinstance(v, dict):
                macros_list.append({
                    "id": str(k),
                    "label": str(v.get("label") or v.get("name") or k).strip(),
                    "description": str(v.get("description") or v.get("voice_phrase") or "").strip(),
                })
            else:
                macros_list.append({"id": str(k), "label": str(k), "description": ""})
    elif isinstance(raw_macros, list):
        for item in raw_macros:
            if isinstance(item, dict) and (item.get("id") or item.get("name")):
                mid = str(item.get("id") or item.get("name")).strip()
                macros_list.append({
                    "id": mid,
                    "label": str(item.get("label") or item.get("name") or mid).strip(),
                    "description": str(item.get("description") or "").strip(),
                })

    tel = mod_data.get("telemetry") if isinstance(mod_data.get("telemetry"), dict) else {}
    return {
        "module_id": str(mod_data.get("module_id") or ""),
        "display_name": str(mod_data.get("display_name") or mod_data.get("name") or mod_data.get("module_id") or ""),
        "companion_tabs": tabs,
        "macros": macros_list,
        "telemetry_provider": str(tel.get("provider_type") or tel.get("provider") or "none"),
        "input_mode": str(mod_data.get("input_mode") or "autonomous"),
    }


def _module_dict_to_summary(mod_id: str, mod_data: Dict[str, Any]) -> Dict[str, Any]:
    proc_names = mod_data.get("process_names") or mod_data.get("executables") or []
    if isinstance(proc_names, str):
        proc_names = [proc_names]
    proc_names = [str(p).strip() for p in proc_names if str(p).strip()]
    return {
        "id": mod_id,
        "name": str(mod_data.get("display_name") or mod_data.get("name") or mod_id.replace("_", " ").title()).strip(),
        "version": str(mod_data.get("version") or mod_data.get("schema_version") or "1.0.0").strip(),
        "description": str(mod_data.get("description") or mod_data.get("summary") or "").strip(),
        "author": str(mod_data.get("author") or "Soleneth").strip(),
        "process_names": proc_names,
        "file_path": str(mod_data.get("_source_path") or ""),
        "installed": True,
        "hud_schema": _extract_hud_schema(mod_data),
    }


class ModuleManager:
    """
    Manages local `.solenethmodule.json` (plus read-only `.aethermodule.json` fallback)
    and remote GitHub Repo module browsing, validation, and installation.
    """

    def __init__(
        self,
        config_getter: Optional[Callable[[], Dict[str, Any]]] = None,
        extra_dirs: Optional[List[str]] = None,
        user_modules_dir: Optional[str] = None,
        on_modules_updated: Optional[Callable[[Dict[str, Any]], None]] = None,
        http_fetcher: Optional[Callable[[str, float], bytes]] = None,
    ):
        self._config_getter = config_getter
        self._extra_dirs = list(extra_dirs or [])
        self._user_modules_dir = user_modules_dir
        self._on_modules_updated = on_modules_updated
        self._http_fetcher = http_fetcher or self._default_http_fetch
        self._lock = threading.RLock()
        self._repo_cache: Optional[List[Dict[str, Any]]] = None
        self._repo_cache_ts: float = 0.0
        self._repo_cache_url: str = ""

    def get_repo_index_url(self) -> str:
        if callable(self._config_getter):
            try:
                cfg = self._config_getter() or {}
                custom = str(
                    cfg.get("module_repo_index_url")
                    or (cfg.get("modules") or {}).get("repo_index_url")
                    or ""
                ).strip()
                if custom:
                    return custom
            except Exception:
                pass
        return DEFAULT_MODULE_REPO_INDEX_URL

    def _get_target_user_dir(self) -> str:
        if self._user_modules_dir:
            os.makedirs(self._user_modules_dir, exist_ok=True)
            return self._user_modules_dir
        return get_user_modules_dir()

    def _discover_raw_local_modules(self) -> Dict[str, Dict[str, Any]]:
        """
        Loads all local `.solenethmodule.json`, `<game>/module.json`, and read-only
        legacy `.aethermodule.json` files. Deduplicates by canonical `module_id`.
        """
        by_id: Dict[str, Dict[str, Any]] = {}
        search_dirs = list(get_game_modules_dirs())
        for d in self._extra_dirs:
            norm = os.path.normpath(d)
            if norm not in search_dirs and os.path.isdir(norm):
                search_dirs.append(norm)
        if self._user_modules_dir and os.path.isdir(self._user_modules_dir):
            norm_u = os.path.normpath(self._user_modules_dir)
            if norm_u not in search_dirs:
                search_dirs.append(norm_u)

        for mod_dir in search_dirs:
            # 1. Read-only fallback for legacy *.aethermodule.json (lowest precedence)
            for fpath in sorted(glob.glob(os.path.join(mod_dir, "*.aethermodule.json"))):
                try:
                    entry = _load_module_entry(fpath, mod_dir)
                    if entry:
                        mid, data = entry
                        mid = _normalize_id(mid.replace(".aethermodule", ""))
                        if mid:
                            data["module_id"] = mid
                            by_id[mid] = data
                except Exception as exc:
                    logger.debug(f"[MODULES] Failed loading legacy module '{fpath}': {exc}")

            # 2. Standard flat *.solenethmodule.json
            for fpath in sorted(glob.glob(os.path.join(mod_dir, "*.solenethmodule.json"))):
                try:
                    entry = _load_module_entry(fpath, mod_dir)
                    if entry:
                        mid, data = entry
                        by_id[mid] = data
                except Exception as exc:
                    logger.debug(f"[MODULES] Failed loading module '{fpath}': {exc}")

            # 3. Per-game folder packages <dir>/<game_id>/module.json (highest precedence within dir)
            try:
                subdirs = sorted(os.listdir(mod_dir))
            except OSError:
                subdirs = []
            for sub in subdirs:
                sub_path = os.path.join(mod_dir, sub)
                if not os.path.isdir(sub_path):
                    continue
                for mf_name in ("module.json", "manifest.json"):
                    mf_path = os.path.join(sub_path, mf_name)
                    if os.path.isfile(mf_path):
                        try:
                            entry = _load_module_entry(mf_path, sub_path)
                            if entry:
                                mid, data = entry
                                by_id[mid] = data
                        except Exception as exc:
                            logger.debug(f"[MODULES] Failed loading folder module '{mf_path}': {exc}")
                        break
        return by_id

    def list_local_modules(self) -> List[Dict[str, Any]]:
        with self._lock:
            raw_map = self._discover_raw_local_modules()
            items = [_module_dict_to_summary(mid, data) for mid, data in sorted(raw_map.items())]
            return items

    def get_local_module(self, module_id: str) -> Optional[Dict[str, Any]]:
        norm = _normalize_id(module_id)
        if not norm:
            return None
        with self._lock:
            raw_map = self._discover_raw_local_modules()
            data = raw_map.get(norm)
            if not data:
                return None
            return _module_dict_to_summary(norm, data)

    def get_local_module_file_path(self, module_id: str) -> Optional[str]:
        mod = self.get_local_module(module_id)
        if not mod:
            return None
        fpath = str(mod.get("file_path") or "").strip()
        return fpath if (fpath and os.path.isfile(fpath)) else None

    @staticmethod
    def _default_http_fetch(url: str, timeout: float = 10.0) -> bytes:
        req = urllib.request.Request(
            url,
            headers={"User-Agent": "Soleneth-ModuleManager/1.0", "Accept": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = resp.read(MAX_MODULE_BYTES + 1)
            if len(data) > MAX_MODULE_BYTES:
                raise ValueError("Payload exceeds 2 MB safety limit.")
            return data

    def list_repo_modules(self, force_refresh: bool = False) -> Dict[str, Any]:
        """
        Fetches and caches (10-min TTL) the configured GitHub Repo `index.json`.
        Annotates each entry with `installed` and `update_available` compared to local modules.
        """
        url = self.get_repo_index_url()
        if not url:
            return {
                "ok": True,
                "modules": [],
                "offline": True,
                "message": "GitHub module repository URL is not configured.",
            }
        if not is_trusted_repo_url(url):
            return {
                "ok": False,
                "modules": [],
                "offline": True,
                "error": "Configured module_repo_index_url is not on a trusted GitHub host.",
            }

        now = time.time()
        with self._lock:
            cached = (
                self._repo_cache
                if (
                    not force_refresh
                    and self._repo_cache is not None
                    and self._repo_cache_url == url
                    and (now - self._repo_cache_ts) < REPO_CACHE_TTL_SECONDS
                )
                else None
            )

        entries: List[Dict[str, Any]]
        if cached is not None:
            entries = [dict(e) for e in cached]
        else:
            try:
                raw_bytes = self._http_fetcher(url, 10.0)
                parsed = json.loads(raw_bytes.decode("utf-8"))
                raw_list = parsed.get("modules") if isinstance(parsed, dict) else parsed
                if not isinstance(raw_list, list):
                    raise ValueError("Repository index.json must contain a list of modules.")
                entries = []
                for item in raw_list:
                    if not isinstance(item, dict):
                        continue
                    mid = _normalize_id(item.get("id") or item.get("module_id") or item.get("name") or "")
                    dl_url = str(item.get("download_url") or item.get("url") or "").strip()
                    if not mid or not dl_url:
                        continue
                    entries.append({
                        "id": mid,
                        "name": str(item.get("name") or item.get("display_name") or mid.replace("_", " ").title()).strip(),
                        "version": str(item.get("version") or "1.0.0").strip(),
                        "description": str(item.get("description") or "").strip(),
                        "author": str(item.get("author") or "Community").strip(),
                        "process_names": list(item.get("process_names") or []),
                        "download_url": dl_url,
                    })
                with self._lock:
                    self._repo_cache = [dict(e) for e in entries]
                    self._repo_cache_ts = now
                    self._repo_cache_url = url
            except Exception as exc:
                logger.debug(f"[MODULES] Repo fetch unavailable ({url}): {exc}")
                return {
                    "ok": True,
                    "modules": [],
                    "offline": True,
                    "message": "GitHub module repository is currently unreachable or not yet published.",
                    "repo_url": url,
                }

        local_by_id = {m["id"]: m for m in self.list_local_modules()}
        enriched: List[Dict[str, Any]] = []
        for item in entries:
            local = local_by_id.get(item["id"])
            item_copy = dict(item)
            item_copy["installed"] = local is not None
            item_copy["local_version"] = local["version"] if local else ""
            item_copy["update_available"] = bool(local and is_newer_version(item_copy["version"], local["version"]))
            enriched.append(item_copy)

        return {
            "ok": True,
            "modules": enriched,
            "offline": False,
            "repo_url": url,
        }

    @staticmethod
    def validate_module_payload(raw_bytes: bytes) -> Dict[str, Any]:
        """Validates raw bytes as a declarative `.solenethmodule.json` payload (<= 2 MB, JSON dict)."""
        if not raw_bytes:
            raise ValueError("Empty module payload.")
        if len(raw_bytes) > MAX_MODULE_BYTES:
            raise ValueError("Module file exceeds 2 MB limit.")
        try:
            text = raw_bytes.decode("utf-8")
            data = json.loads(text)
        except Exception as exc:
            raise ValueError(f"Malformed JSON module payload: {exc}") from exc

        if not isinstance(data, dict):
            raise ValueError("Module payload must be a JSON object.")

        mod_id = _normalize_id(data.get("module_id") or data.get("id") or data.get("display_name") or data.get("name") or "")
        if not mod_id:
            raise ValueError("Module JSON must specify 'module_id' or 'display_name'.")
        data["module_id"] = mod_id
        return data

    def install_repo_module(
        self,
        module_id: str,
        download_url: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Downloads, validates, and installs a `.solenethmodule.json` from the configured
        GitHub repository into the local user modules directory, reloads the registry,
        and notifies listeners (`modules_updated`).
        """
        clean_id = _normalize_id(module_id)
        if not clean_id:
            return {"ok": False, "error": "Invalid module_id."}

        target_url = str(download_url or "").strip()
        if not target_url:
            repo_res = self.list_repo_modules(force_refresh=False)
            for item in repo_res.get("modules") or []:
                if item.get("id") == clean_id:
                    target_url = str(item.get("download_url") or "").strip()
                    break

        if not target_url:
            return {"ok": False, "error": f"Module '{clean_id}' not found in repository index."}

        if not is_trusted_repo_url(target_url):
            return {
                "ok": False,
                "error": "Untrusted module download host. Only HTTPS GitHub URLs are allowed.",
            }

        try:
            raw_bytes = self._http_fetcher(target_url, 15.0)
            data = self.validate_module_payload(raw_bytes)
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

        final_id = _normalize_id(data.get("module_id") or clean_id) or clean_id
        data["module_id"] = final_id
        user_dir = self._get_target_user_dir()
        target_path = os.path.join(user_dir, f"{final_id}.solenethmodule.json")
        tmp_path = target_path + ".tmp"

        try:
            with open(tmp_path, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2)
            os.replace(tmp_path, target_path)
        except Exception as exc:
            try:
                if os.path.exists(tmp_path):
                    os.remove(tmp_path)
            except OSError:
                pass
            return {"ok": False, "error": f"Failed writing module file: {exc}"}

        # Reload registry
        try:
            load_all_game_modules(extra_dirs=[user_dir])
        except Exception:
            pass

        installed_summary = self.get_local_module(final_id) or _module_dict_to_summary(final_id, {**data, "_source_path": target_path})
        payload = {
            "module_id": final_id,
            "module": installed_summary,
            "local_modules": self.list_local_modules(),
        }
        if callable(self._on_modules_updated):
            try:
                self._on_modules_updated(payload)
            except Exception as cb_err:
                logger.debug(f"[MODULES] on_modules_updated callback error: {cb_err}")

        logger.info(f"[MODULES] Installed module '{final_id}' to {target_path}")
        return {"ok": True, "module": installed_summary, "file_path": target_path}
