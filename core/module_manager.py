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
from pathlib import Path
import re
import shutil
import tempfile
import threading
import time
import urllib.parse
import urllib.request
from typing import Any, Callable, Dict, List, Optional, Tuple

from core.game_extensions import (
    _is_safe_manifest_rel_path,
    invalidate_extension_cache,
    verify_signed_extension_dir,
)

from core.game_modules import (
    CUSTOM_PANEL_MAX_BYTES,
    _load_module_entry,
    _normalize_id,
    get_game_companion_panel,
    get_game_custom_panel,
    get_game_hud_panel,
    get_game_modules_dirs,
    get_user_modules_dir,
    load_all_game_modules,
    sanitize_companion_tabs,
)
from core.logger import get_logger
from core.paths import user_data_path

logger = get_logger("ModuleManager")

DEFAULT_MODULE_REPO_INDEX_URL = (
    "https://raw.githubusercontent.com/Retholtz/Soleneth-Modules/main/index.json"
)
ALLOWED_REPO_HOSTS = frozenset({"raw.githubusercontent.com", "github.com"})
REPO_CACHE_TTL_SECONDS = 600.0  # 10 minutes
MAX_MODULE_BYTES = 2 * 1024 * 1024  # 2 MB
MAX_PANEL_BYTES = CUSTOM_PANEL_MAX_BYTES  # 1 MB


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
    author_str = str(mod_data.get("author") or "Soleneth").strip()
    author_id = _normalize_id(
        mod_data.get("_installed_author_id")
        or mod_data.get("author_id")
        or ("soleneth" if author_str.lower() == "soleneth" else author_str)
    ) or "community"
    package_id = str(mod_data.get("_installed_package_id") or f"{mod_id}/{author_id}").strip()
    return {
        "id": mod_id,
        "game_id": mod_id,
        "author_id": author_id,
        "package_id": package_id,
        "official": author_id == "soleneth",
        "name": str(mod_data.get("display_name") or mod_data.get("name") or mod_id.replace("_", " ").title()).strip(),
        "version": str(mod_data.get("version") or mod_data.get("schema_version") or "1.0.0").strip(),
        "description": str(mod_data.get("description") or mod_data.get("summary") or "").strip(),
        "author": author_str,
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
        cache_path: Optional[str] = None,
        auto_update_setter: Optional[Callable[[str, bool], None]] = None,
    ):
        self._config_getter = config_getter
        self._extra_dirs = list(extra_dirs or [])
        self._user_modules_dir = user_modules_dir
        self._on_modules_updated = on_modules_updated
        self._http_fetcher = http_fetcher or self._default_http_fetch
        self._cache_path = cache_path
        self._auto_update_setter = auto_update_setter
        self._auto_update_overrides: Dict[str, bool] = {}
        self._lock = threading.RLock()
        self._repo_cache: Optional[List[Dict[str, Any]]] = None
        self._repo_cache_ts: float = 0.0
        self._repo_cache_url: str = ""
        self._bg_refresh_inflight: bool = False

    @staticmethod
    def _normalize_auto_update_key(package_id: str, game_id: str = "") -> str:
        raw = str(package_id or "").strip().lower()
        if "/" in raw:
            parts = raw.split("/", 1)
            g = _normalize_id(parts[0])
            a = _normalize_id(parts[1])
            if g and a:
                return f"{g}/{a}"
        return _normalize_id(raw or game_id)

    def get_auto_update_map(self) -> Dict[str, bool]:
        result: Dict[str, bool] = {}
        if callable(self._config_getter):
            try:
                cfg = self._config_getter() or {}
                raw_map = (cfg.get("modules") or {}).get("auto_update")
                if isinstance(raw_map, dict):
                    for k, v in raw_map.items():
                        nk = self._normalize_auto_update_key(str(k))
                        if nk:
                            result[nk] = bool(v)
            except Exception:
                pass
        with self._lock:
            for k, v in self._auto_update_overrides.items():
                result[k] = bool(v)
        return result

    def is_auto_update_enabled(self, package_id: str, game_id: str = "") -> bool:
        au_map = self.get_auto_update_map()
        pkg_key = self._normalize_auto_update_key(package_id)
        if pkg_key:
            return bool(au_map.get(pkg_key, False))
        gid_key = self._normalize_auto_update_key("", game_id)
        return bool(au_map.get(gid_key, False)) if gid_key else False

    def set_module_auto_update(self, package_id: str, enabled: bool) -> Dict[str, Any]:
        key = self._normalize_auto_update_key(package_id)
        if not key:
            return {"ok": False, "error": "Invalid package_id."}
        val = bool(enabled)
        with self._lock:
            self._auto_update_overrides[key] = val
        if callable(self._auto_update_setter):
            try:
                self._auto_update_setter(key, val)
            except Exception as exc:
                logger.warning(f"[MODULES] Failed persisting auto_update for '{key}': {exc}")
                return {"ok": False, "error": f"Failed saving auto-update preference: {exc}"}
        return {"ok": True, "package_id": key, "auto_update": val}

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

    def _get_cache_path(self) -> str:
        if self._cache_path:
            return self._cache_path
        return user_data_path("data", "module_repo_cache.json")

    def _load_disk_cache(self, url: str) -> Optional[Tuple[List[Dict[str, Any]], float]]:
        cache_file = self._get_cache_path()
        if not cache_file or not os.path.isfile(cache_file):
            return None
        try:
            with open(cache_file, "r", encoding="utf-8") as f:
                payload = json.load(f)
            if not isinstance(payload, dict):
                return None
            cached_url = str(payload.get("repo_url") or "").strip()
            if cached_url and url and cached_url != url:
                return None
            raw_mods = payload.get("modules")
            if not isinstance(raw_mods, list):
                return None
            entries = [dict(m) for m in raw_mods if isinstance(m, dict) and m.get("id") and m.get("download_url")]
            fetched_at = float(payload.get("fetched_at") or 0.0)
            return entries, fetched_at
        except Exception as exc:
            logger.debug(f"[MODULES] Disk cache read failed ({cache_file}): {exc}")
            return None

    def _save_disk_cache(self, url: str, entries: List[Dict[str, Any]], fetched_at: float) -> None:
        cache_file = self._get_cache_path()
        if not cache_file:
            return
        try:
            parent = os.path.dirname(os.path.abspath(cache_file))
            if parent:
                os.makedirs(parent, exist_ok=True)
            tmp_path = f"{cache_file}.{os.getpid()}.tmp"
            with open(tmp_path, "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "repo_url": url,
                        "fetched_at": fetched_at,
                        "modules": entries,
                    },
                    f,
                    indent=2,
                )
            os.replace(tmp_path, cache_file)
        except Exception as exc:
            logger.debug(f"[MODULES] Disk cache write failed ({cache_file}): {exc}")

    def _is_path_in_user_dir(self, fpath: str, user_dir: str) -> bool:
        try:
            abs_f = os.path.abspath(fpath)
            abs_u = os.path.abspath(user_dir)
            return os.path.commonpath([abs_f, abs_u]) == abs_u
        except Exception:
            return False

    def _discover_local_modules_with_origins(self) -> Tuple[Dict[str, Dict[str, Any]], Dict[str, Dict[str, bool]]]:
        """
        Loads all local `.solenethmodule.json`, `<game>/module.json`, and read-only
        legacy `.aethermodule.json` files. Deduplicates by canonical `module_id` and
        tracks whether each module has a bundled default and/or a user override.
        """
        by_id: Dict[str, Dict[str, Any]] = {}
        origins: Dict[str, Dict[str, bool]] = {}
        user_dir = self._get_target_user_dir()

        search_dirs = list(get_game_modules_dirs())
        for d in self._extra_dirs:
            norm = os.path.normpath(d)
            if norm not in search_dirs and os.path.isdir(norm):
                search_dirs.append(norm)
        if self._user_modules_dir and os.path.isdir(self._user_modules_dir):
            norm_u = os.path.normpath(self._user_modules_dir)
            if norm_u not in search_dirs:
                search_dirs.append(norm_u)

        def _record(mid: str, data: Dict[str, Any], fpath: str) -> None:
            by_id[mid] = data
            orig = origins.setdefault(mid, {"is_bundled": False, "has_user_override": False})
            if self._is_path_in_user_dir(fpath, user_dir):
                orig["has_user_override"] = True
            else:
                orig["is_bundled"] = True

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
                            _record(mid, data, fpath)
                except Exception as exc:
                    logger.debug(f"[MODULES] Failed loading legacy module '{fpath}': {exc}")

            # 2. Standard flat *.solenethmodule.json
            for fpath in sorted(glob.glob(os.path.join(mod_dir, "*.solenethmodule.json"))):
                try:
                    entry = _load_module_entry(fpath, mod_dir)
                    if entry:
                        mid, data = entry
                        _record(mid, data, fpath)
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
                                _record(mid, data, mf_path)
                        except Exception as exc:
                            logger.debug(f"[MODULES] Failed loading folder module '{mf_path}': {exc}")
                        break

        for mid, orig in origins.items():
            if os.path.isfile(os.path.join(user_dir, f"{mid}.solenethmodule.json")):
                orig["has_user_override"] = True

        return by_id, origins

    def _discover_raw_local_modules(self) -> Dict[str, Dict[str, Any]]:
        by_id, _ = self._discover_local_modules_with_origins()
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

    def _enrich_repo_entry(
        self,
        item: Dict[str, Any],
        local_by_id: Dict[str, Dict[str, Any]],
        origins: Dict[str, Dict[str, bool]],
    ) -> Dict[str, Any]:
        item_copy = dict(item)
        raw_id = str(item_copy.get("id") or "").strip()
        game_id = _normalize_id(item_copy.get("game_id") or item_copy.get("module_id") or raw_id)
        author_str = str(item_copy.get("author") or "Community").strip()
        author_id = _normalize_id(
            item_copy.get("author_id")
            or ("soleneth" if author_str.lower() == "soleneth" else author_str)
        ) or "community"
        official = bool(item_copy.get("official")) if "official" in item_copy else (author_id == "soleneth")
        package_id = str(item_copy.get("package_id") or f"{game_id}/{author_id}").strip()
        has_panel = bool(item_copy.get("has_panel", False))
        has_comp = bool(item_copy.get("has_companion_panel", False))
        has_hud = bool(item_copy.get("has_hud", False))
        has_ext = bool(item_copy.get("has_extension", False))

        raw_features = item_copy.get("features")
        features = (
            [str(f).strip() for f in raw_features if str(f).strip()]
            if isinstance(raw_features, list)
            else []
        )
        if not features:
            if official:
                features.append("Official")
            if has_panel:
                features.append("Desktop Panel")
            if has_comp:
                features.append("Phone Companion")
            if has_hud:
                features.append("HUD Overlay")
            if has_ext:
                features.append("Signed Extension")

        stats = dict(item_copy.get("stats")) if isinstance(item_copy.get("stats"), dict) else {}

        local = local_by_id.get(game_id)
        orig = origins.get(game_id, {})
        game_installed = local is not None
        same_pack = bool(
            local and (
                local.get("package_id") == package_id
                or local.get("author_id") == author_id
            )
        )
        installed_ver = local["version"] if same_pack else None

        item_copy["game_id"] = game_id
        item_copy["author_id"] = author_id
        item_copy["package_id"] = package_id
        item_copy["official"] = official
        item_copy["updated_at"] = str(item_copy.get("updated_at") or "").strip()
        item_copy["features"] = features
        item_copy["stats"] = stats

        item_copy["installed"] = same_pack
        item_copy["installed_other_author"] = bool(game_installed and not same_pack)
        item_copy["game_installed"] = game_installed
        item_copy["installed_version"] = installed_ver
        item_copy["local_version"] = installed_ver or ""
        item_copy["installed_game_version"] = local["version"] if local else None
        item_copy["installed_game_author"] = local.get("author") if local else None
        item_copy["installed_game_author_id"] = local.get("author_id") if local else None
        item_copy["installed_game_package_id"] = local.get("package_id") if local else None
        item_copy["update_available"] = bool(
            same_pack and is_newer_version(item_copy["version"], installed_ver)
        )
        item_copy["auto_update"] = self.is_auto_update_enabled(package_id, game_id)
        item_copy["is_bundled"] = bool(orig.get("is_bundled", False))
        item_copy["has_user_override"] = bool(orig.get("has_user_override", False))
        item_copy["has_panel"] = has_panel
        item_copy["panel_label"] = str(item_copy.get("panel_label") or "").strip()[:24] or "Dashboard"
        item_copy["panel_url"] = str(item_copy.get("panel_url") or "").strip() or None
        item_copy["has_companion_panel"] = has_comp
        item_copy["companion_panel_label"] = (
            str(item_copy.get("companion_panel_label") or item_copy.get("panel_label") or "").strip()[:24] or "Deck"
        )
        item_copy["companion_panel_url"] = str(item_copy.get("companion_panel_url") or "").strip() or None
        item_copy["has_hud"] = has_hud
        item_copy["hud_url"] = str(item_copy.get("hud_url") or "").strip() or None

        panel_extra_dirs = list(self._extra_dirs)
        if self._user_modules_dir:
            panel_extra_dirs.append(self._user_modules_dir)
        try:
            local_panel = get_game_custom_panel(game_id, extra_dirs=panel_extra_dirs or None)
            item_copy["local_has_panel"] = bool(local_panel.get("has_panel"))
        except Exception:
            item_copy["local_has_panel"] = False
        try:
            local_comp = get_game_companion_panel(
                game_id,
                extra_dirs=panel_extra_dirs or None,
                include_html=False,
            )
            item_copy["local_has_companion_panel"] = bool(local_comp.get("has_panel"))
        except Exception:
            item_copy["local_has_companion_panel"] = False
        try:
            local_hud = get_game_hud_panel(
                game_id,
                extra_dirs=panel_extra_dirs or None,
                include_html=False,
            )
            item_copy["local_has_hud"] = bool(local_hud.get("has_panel"))
        except Exception:
            item_copy["local_has_hud"] = False
        return item_copy

    def _get_local_summary_and_origins(self) -> Tuple[Dict[str, Dict[str, Any]], Dict[str, Dict[str, bool]]]:
        with self._lock:
            raw_map, origins = self._discover_local_modules_with_origins()
            local_by_id = {mid: _module_dict_to_summary(mid, data) for mid, data in raw_map.items()}
            return local_by_id, origins

    def list_repo_modules(self, force_refresh: bool = False) -> Dict[str, Any]:
        """
        Fetches and caches (10-min TTL + persistent disk cache) the configured GitHub Repo `index.json`.
        Falls back to disk cache if offline or timed out, and annotates each entry with
        `installed`, `installed_version`, `update_available`, `is_bundled`, and `has_user_override`.
        """
        url = self.get_repo_index_url()
        if not url:
            return {
                "ok": True,
                "modules": [],
                "offline": True,
                "from_cache": False,
                "last_synced": None,
                "update_count": 0,
                "message": "GitHub module repository URL is not configured.",
            }
        if not is_trusted_repo_url(url):
            return {
                "ok": False,
                "modules": [],
                "offline": True,
                "from_cache": False,
                "last_synced": None,
                "update_count": 0,
                "error": "Configured module_repo_index_url is not on a trusted GitHub host.",
            }

        now = time.time()
        entries: Optional[List[Dict[str, Any]]] = None
        from_cache = False
        offline = False
        stale_cache = False
        last_synced: Optional[float] = None
        message = ""

        with self._lock:
            if (
                not force_refresh
                and self._repo_cache is not None
                and self._repo_cache_url == url
                and (now - self._repo_cache_ts) < REPO_CACHE_TTL_SECONDS
            ):
                entries = [dict(e) for e in self._repo_cache]
                from_cache = True
                last_synced = self._repo_cache_ts

        if entries is None and not force_refresh:
            disk = self._load_disk_cache(url)
            if disk is not None:
                disk_entries, disk_ts = disk
                if (now - disk_ts) < REPO_CACHE_TTL_SECONDS:
                    entries = disk_entries
                    from_cache = True
                    last_synced = disk_ts
                    with self._lock:
                        self._repo_cache = [dict(e) for e in disk_entries]
                        self._repo_cache_ts = disk_ts
                        self._repo_cache_url = url

        if entries is None:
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
                    game_id = _normalize_id(item.get("game_id") or item.get("module_id") or mid)
                    author_str = str(item.get("author") or "Community").strip()
                    author_id = _normalize_id(
                        item.get("author_id")
                        or ("soleneth" if author_str.lower() == "soleneth" else author_str)
                    ) or "community"
                    official = bool(item.get("official")) if "official" in item else (author_id == "soleneth")
                    package_id = str(item.get("package_id") or f"{game_id}/{author_id}").strip()
                    updated_at = str(item.get("updated_at") or "").strip()
                    raw_panel_url = str(item.get("panel_url") or "").strip() or None
                    has_panel = bool(item.get("has_panel", False))
                    panel_label = str(item.get("panel_label") or "").strip()[:24] or "Dashboard"
                    raw_comp_url = str(item.get("companion_panel_url") or "").strip() or None
                    has_comp_panel = bool(item.get("has_companion_panel", False))
                    comp_panel_label = (
                        str(item.get("companion_panel_label") or item.get("panel_label") or "").strip()[:24] or "Deck"
                    )
                    has_hud = bool(item.get("has_hud", False))
                    raw_hud_url = str(item.get("hud_url") or "").strip() or None
                    has_extension = bool(item.get("has_extension", False))
                    ext_sig_url = str(item.get("extension_sig_url") or "").strip() or None
                    ext_files = item.get("extension_files")

                    raw_features = item.get("features")
                    features = (
                        [str(f).strip() for f in raw_features if str(f).strip()]
                        if isinstance(raw_features, list)
                        else []
                    )
                    if not features:
                        if official:
                            features.append("Official")
                        if has_panel:
                            features.append("Desktop Panel")
                        if has_comp_panel:
                            features.append("Phone Companion")
                        if has_hud:
                            features.append("HUD Overlay")
                        if has_extension:
                            features.append("Signed Extension")

                    stats = dict(item.get("stats")) if isinstance(item.get("stats"), dict) else {}

                    entries.append({
                        "id": mid,
                        "package_id": package_id,
                        "game_id": game_id,
                        "author_id": author_id,
                        "official": official,
                        "name": str(item.get("name") or item.get("display_name") or game_id.replace("_", " ").title()).strip(),
                        "version": str(item.get("version") or "1.0.0").strip(),
                        "description": str(item.get("description") or "").strip(),
                        "author": author_str,
                        "updated_at": updated_at,
                        "process_names": list(item.get("process_names") or []),
                        "game_ids": list(item.get("game_ids") or []),
                        "download_url": dl_url,
                        "has_panel": has_panel,
                        "panel_label": panel_label,
                        "panel_url": raw_panel_url,
                        "has_companion_panel": has_comp_panel,
                        "companion_panel_label": comp_panel_label,
                        "companion_panel_url": raw_comp_url,
                        "has_hud": has_hud,
                        "hud_url": raw_hud_url,
                        "has_extension": has_extension,
                        "extension_sig_url": ext_sig_url,
                        "extension_files": ext_files,
                        "features": features,
                        "stats": stats,
                    })
                entries.sort(
                    key=lambda e: (e["game_id"], 0 if e["official"] else 1, e["author_id"])
                )
                with self._lock:
                    self._repo_cache = [dict(e) for e in entries]
                    self._repo_cache_ts = now
                    self._repo_cache_url = url
                self._save_disk_cache(url, entries, now)
                last_synced = now
            except Exception as exc:
                logger.debug(f"[MODULES] Repo fetch unavailable ({url}): {exc}")
                offline = True
                fallback_entries: Optional[List[Dict[str, Any]]] = None
                fallback_ts: Optional[float] = None
                with self._lock:
                    if self._repo_cache is not None and self._repo_cache_url == url:
                        fallback_entries = [dict(e) for e in self._repo_cache]
                        fallback_ts = self._repo_cache_ts
                if fallback_entries is None:
                    disk = self._load_disk_cache(url)
                    if disk is not None:
                        fallback_entries, fallback_ts = disk
                        with self._lock:
                            self._repo_cache = [dict(e) for e in fallback_entries]
                            self._repo_cache_ts = fallback_ts
                            self._repo_cache_url = url
                if fallback_entries is not None:
                    entries = fallback_entries
                    from_cache = True
                    stale_cache = True
                    last_synced = fallback_ts
                    message = "Offline — showing cached GitHub module catalog."
                else:
                    return {
                        "ok": True,
                        "modules": [],
                        "offline": True,
                        "from_cache": False,
                        "last_synced": None,
                        "update_count": 0,
                        "message": "GitHub module repository is currently unreachable and no local cache is available.",
                        "repo_url": url,
                    }

        local_by_id, origins = self._get_local_summary_and_origins()
        enriched = [self._enrich_repo_entry(item, local_by_id, origins) for item in entries]
        update_count = sum(1 for item in enriched if item.get("update_available"))

        result: Dict[str, Any] = {
            "ok": True,
            "modules": enriched,
            "offline": offline,
            "from_cache": from_cache,
            "last_synced": last_synced,
            "update_count": update_count,
            "repo_url": url,
        }
        if stale_cache:
            result["stale_cache"] = True
        if message:
            result["message"] = message
        return result

    def _trigger_background_cache_refresh(self) -> None:
        with self._lock:
            if self._bg_refresh_inflight:
                return
            self._bg_refresh_inflight = True

        def _worker() -> None:
            try:
                self.list_repo_modules(force_refresh=False)
            except Exception as exc:
                logger.debug(f"[MODULES] Background repo cache refresh failed: {exc}")
            finally:
                with self._lock:
                    self._bg_refresh_inflight = False

        threading.Thread(target=_worker, daemon=True, name="ModuleRepoCacheRefresh").start()

    def match_repo_module(self, name: str = "", exe_name: str = "") -> Optional[Dict[str, Any]]:
        """
        Matches a game name or executable against the cached GitHub module index
        without blocking on network requests. Triggers a background refresh if cache is empty/stale.
        Priority 1: Exact case-insensitive executable basename match against `process_names`.
        Priority 2: Case-insensitive normalized match against `id`, `game_ids`, or `name`.
        """
        clean_exe = os.path.basename(str(exe_name or "").strip().replace("\\", "/")).lower()
        raw_name = str(name or "").strip()
        norm_name = _normalize_id(raw_name)
        if not clean_exe and len(norm_name) < 2:
            return None

        url = self.get_repo_index_url()
        if not url or not is_trusted_repo_url(url):
            return None

        now = time.time()
        entries: Optional[List[Dict[str, Any]]] = None
        is_stale = False

        with self._lock:
            if self._repo_cache is not None and self._repo_cache_url == url:
                entries = [dict(e) for e in self._repo_cache]
                is_stale = (now - self._repo_cache_ts) >= REPO_CACHE_TTL_SECONDS

        if entries is None:
            disk = self._load_disk_cache(url)
            if disk is not None:
                disk_entries, disk_ts = disk
                entries = disk_entries
                is_stale = (now - disk_ts) >= REPO_CACHE_TTL_SECONDS
                with self._lock:
                    self._repo_cache = [dict(e) for e in disk_entries]
                    self._repo_cache_ts = disk_ts
                    self._repo_cache_url = url

        if entries is None:
            self._trigger_background_cache_refresh()
            return None

        if is_stale:
            self._trigger_background_cache_refresh()

        matched: Optional[Dict[str, Any]] = None

        # Priority 1: Exact case-insensitive match against process_names
        if clean_exe:
            for item in entries:
                procs = {
                    os.path.basename(str(p).strip().replace("\\", "/")).lower()
                    for p in (item.get("process_names") or [])
                    if str(p).strip()
                }
                if clean_exe in procs:
                    matched = item
                    break

        # Priority 2: Normalized match against id, game_ids, or name
        if matched is None and len(norm_name) >= 2:
            for item in entries:
                item_id = _normalize_id(item.get("id") or "")
                item_name_norm = _normalize_id(item.get("name") or "")
                aliases = {_normalize_id(str(a)) for a in (item.get("game_ids") or []) if str(a).strip()}
                if norm_name == item_id or norm_name == item_name_norm or norm_name in aliases:
                    matched = item
                    break

        if matched is None and len(norm_name) >= 3:
            low_name = raw_name.lower()
            for item in entries:
                item_id = _normalize_id(item.get("id") or "")
                item_name = str(item.get("name") or "")
                item_name_norm = _normalize_id(item_name)
                if (
                    norm_name in item_id
                    or norm_name in item_name_norm
                    or (low_name and low_name in item_name.lower())
                ):
                    matched = item
                    break

        if matched is None:
            return None

        matched_game_id = _normalize_id(matched.get("game_id") or matched.get("id") or "")
        pack_count = sum(
            1
            for item in entries
            if _normalize_id(item.get("game_id") or item.get("id") or "") == matched_game_id
        )
        local_by_id, origins = self._get_local_summary_and_origins()
        enriched = self._enrich_repo_entry(matched, local_by_id, origins)
        enriched["available_pack_count"] = max(1, pack_count)
        return enriched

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

    def _validate_and_fetch_panel(self, panel_url: str) -> str:
        """Downloads and validates a custom `panel.html` (HTTPS GitHub only, UTF-8, <= 1 MB)."""
        clean_url = str(panel_url or "").strip()
        if not is_trusted_repo_url(clean_url):
            raise ValueError("Untrusted panel download host. Only HTTPS GitHub URLs are allowed.")
        raw_bytes = self._http_fetcher(clean_url, 15.0)
        if not raw_bytes:
            raise ValueError("Empty custom panel HTML payload.")
        if len(raw_bytes) > MAX_PANEL_BYTES:
            raise ValueError("Custom panel HTML exceeds 1 MB safety limit.")
        try:
            return raw_bytes.decode("utf-8")
        except Exception as exc:
            raise ValueError(f"Custom panel HTML must be valid UTF-8 text: {exc}") from exc

    def _find_cached_repo_entry(self, raw_key: str) -> Optional[Dict[str, Any]]:
        raw_clean = str(raw_key or "").strip()
        clean_id = _normalize_id(raw_clean)
        if not raw_clean and not clean_id:
            return None

        def _match_in_list(items: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
            for item in items:
                if raw_clean and str(item.get("package_id") or "").strip() == raw_clean:
                    return dict(item)
            for item in items:
                if clean_id and _normalize_id(item.get("id") or "") == clean_id:
                    return dict(item)
            for item in items:
                if clean_id and _normalize_id(item.get("game_id") or item.get("id") or "") == clean_id:
                    return dict(item)
            return None

        url = self.get_repo_index_url()
        with self._lock:
            if self._repo_cache is not None and (not url or self._repo_cache_url == url):
                hit = _match_in_list(self._repo_cache)
                if hit is not None:
                    return hit
        if url:
            disk = self._load_disk_cache(url)
            if disk is not None:
                hit = _match_in_list(disk[0])
                if hit is not None:
                    return hit
        return None

    def _remove_user_subdir_file(self, user_dir: str, mod_id: str, filename: str) -> bool:
        """Deletes a single file in `data/game_modules/<mod_id>/` and prunes the folder if empty."""
        abs_user = os.path.abspath(user_dir)
        mod_subdir = os.path.abspath(os.path.join(abs_user, mod_id))
        if os.path.dirname(mod_subdir) != abs_user:
            return False
        fpath = os.path.join(mod_subdir, filename)
        removed = False
        if os.path.isfile(fpath):
            try:
                os.remove(fpath)
                removed = True
            except OSError as exc:
                logger.debug(f"[MODULES] Failed removing '{fpath}': {exc}")
        if os.path.isdir(mod_subdir):
            try:
                if not os.listdir(mod_subdir):
                    os.rmdir(mod_subdir)
            except OSError:
                pass
        return removed

    def _remove_user_panel_files(self, user_dir: str, mod_id: str) -> bool:
        """Deletes `panel.html`, `companion.html`, and `hud.html` in `data/game_modules/<mod_id>/` and prunes empty dir."""
        rem_panel = self._remove_user_subdir_file(user_dir, mod_id, "panel.html")
        rem_comp = self._remove_user_subdir_file(user_dir, mod_id, "companion.html")
        rem_hud = self._remove_user_subdir_file(user_dir, mod_id, "hud.html")
        return rem_panel or rem_comp or rem_hud

    @staticmethod
    def _write_user_subdir_html(user_dir: str, mod_id: str, filename: str, html_text: str) -> None:
        abs_user = os.path.abspath(user_dir)
        panel_dir = os.path.abspath(os.path.join(abs_user, mod_id))
        if os.path.dirname(panel_dir) != abs_user:
            raise ValueError("Unsafe panel directory path.")
        os.makedirs(panel_dir, exist_ok=True)
        dest_path = os.path.join(panel_dir, filename)
        tmp_path = dest_path + ".tmp"
        try:
            with open(tmp_path, "w", encoding="utf-8") as pf:
                pf.write(html_text)
            os.replace(tmp_path, dest_path)
        except Exception:
            try:
                if os.path.exists(tmp_path):
                    os.remove(tmp_path)
            except OSError:
                pass
            raise

    @staticmethod
    def _normalize_extension_files(raw_files: Any) -> Dict[str, str]:
        """Normalizes `extension_files` from `index.json` into `{rel_posix_path: https_url}`."""
        normalized: Dict[str, str] = {}
        if isinstance(raw_files, dict):
            pairs = list(raw_files.items())
        elif isinstance(raw_files, list):
            pairs = []
            for entry in raw_files:
                if isinstance(entry, dict):
                    rel = entry.get("path") or entry.get("file") or entry.get("name")
                    url = entry.get("url") or entry.get("download_url")
                    pairs.append((rel, url))
                elif isinstance(entry, str):
                    url = entry.strip()
                    fname = os.path.basename(urllib.parse.urlparse(url).path)
                    pairs.append((fname, url))
        else:
            return {}

        for rel_raw, url_raw in pairs:
            rel = str(rel_raw or "").strip()
            url = str(url_raw or "").strip()
            if not _is_safe_manifest_rel_path(rel):
                raise ValueError(f"Unsafe extension file path in index: {rel_raw!r}")
            if not is_trusted_repo_url(url):
                raise ValueError(f"Untrusted extension download URL for '{rel}': {url!r}")
            normalized[rel] = url
        return normalized

    def _stage_and_install_signed_extension(
        self,
        module_id: str,
        user_dir: str,
        sig_url: Optional[str],
        raw_ext_files: Any,
    ) -> Tuple[bool, str]:
        """
        Downloads `extension_sig_url` and `extension_files` into an isolated staging directory,
        verifies Ed25519 signature + strict 1-to-1 file parity before touching `data/game_modules/`,
        and on success replaces only `.py` files + `extension.sig.json` while preserving user data
        (such as `history.db`, user configs, or caches).
        """
        clean_sig_url = str(sig_url or "").strip()
        if not clean_sig_url or not is_trusted_repo_url(clean_sig_url):
            reason = "Missing or untrusted extension_sig_url."
            logger.warning("[MODULES] Security warning: Aborted extension update for '%s': %s", module_id, reason)
            return False, reason

        try:
            ext_files_map = self._normalize_extension_files(raw_ext_files)
        except Exception as exc:
            reason = str(exc)
            logger.warning("[MODULES] Security warning: Aborted extension update for '%s': %s", module_id, reason)
            return False, reason

        if not ext_files_map:
            reason = "extension_files is empty."
            logger.warning("[MODULES] Security warning: Aborted extension update for '%s': %s", module_id, reason)
            return False, reason

        abs_user = os.path.abspath(user_dir)
        target_mod_dir = os.path.abspath(os.path.join(abs_user, module_id))
        if os.path.dirname(target_mod_dir) != abs_user:
            return False, "Unsafe target module directory path."

        with tempfile.TemporaryDirectory(prefix=f"soleneth_stage_{module_id}_") as staging_dir:
            staging_root = os.path.realpath(staging_dir)
            try:
                sig_bytes = self._http_fetcher(clean_sig_url, 15.0)
                if not sig_bytes or len(sig_bytes) > MAX_MODULE_BYTES:
                    raise ValueError("Invalid or oversized extension.sig.json payload.")
                with open(os.path.join(staging_root, "extension.sig.json"), "wb") as sf:
                    sf.write(sig_bytes)

                for rel_posix, file_url in ext_files_map.items():
                    file_bytes = self._http_fetcher(file_url, 15.0)
                    if file_bytes is None or len(file_bytes) > MAX_MODULE_BYTES:
                        raise ValueError(f"Invalid or oversized extension file '{rel_posix}'.")
                    dest_stage = os.path.realpath(os.path.join(staging_root, *rel_posix.split("/")))
                    if not dest_stage.startswith(staging_root + os.sep):
                        raise ValueError(f"Path traversal detected for '{rel_posix}'.")
                    os.makedirs(os.path.dirname(dest_stage), exist_ok=True)
                    with open(dest_stage, "wb") as df:
                        df.write(file_bytes)
            except Exception as exc:
                reason = f"Download staging failed: {exc}"
                logger.warning("[MODULES] Security warning: Aborted extension update for '%s': %s", module_id, reason)
                return False, reason

            verified, reason = verify_signed_extension_dir(Path(staging_root), module_id)
            if not verified:
                logger.warning(
                    "[MODULES] Security warning: Ed25519 signature verification failed for '%s' (%s). "
                    "Aborting Python extension update; existing files and user data left untouched.",
                    module_id,
                    reason,
                )
                return False, reason

            # Verified: commit ONLY .py files and extension.sig.json, removing stale .py files
            # while strictly preserving local user data files (history.db, caches, configs, HTML).
            os.makedirs(target_mod_dir, exist_ok=True)
            manifest_keys = set(ext_files_map.keys())

            for root, dirs, filenames in os.walk(target_mod_dir):
                dirs[:] = [d for d in dirs if d != "__pycache__"]
                for fname in filenames:
                    if not fname.lower().endswith(".py"):
                        continue
                    fpath = os.path.join(root, fname)
                    rel_existing = Path(fpath).relative_to(target_mod_dir).as_posix()
                    if rel_existing not in manifest_keys:
                        try:
                            os.remove(fpath)
                        except OSError:
                            pass

            for rel_posix in manifest_keys:
                src_file = os.path.join(staging_root, *rel_posix.split("/"))
                dst_file = os.path.realpath(os.path.join(target_mod_dir, *rel_posix.split("/")))
                if not dst_file.startswith(os.path.realpath(target_mod_dir) + os.sep):
                    return False, f"Unsafe target file path '{rel_posix}'."
                os.makedirs(os.path.dirname(dst_file), exist_ok=True)
                tmp_dst = dst_file + ".tmp"
                shutil.copyfile(src_file, tmp_dst)
                os.replace(tmp_dst, dst_file)

            sig_dst = os.path.join(target_mod_dir, "extension.sig.json")
            sig_tmp = sig_dst + ".tmp"
            shutil.copyfile(os.path.join(staging_root, "extension.sig.json"), sig_tmp)
            os.replace(sig_tmp, sig_dst)

            invalidate_extension_cache(module_id)
            logger.info("[MODULES] Verified and installed signed Ed25519 extension for '%s' (%d files).", module_id, len(manifest_keys))
            return True, reason

    @staticmethod
    def _build_preview_manifest_summary(data: Dict[str, Any]) -> Dict[str, Any]:
        """Builds a compact read-only summary of a module.json for the Preview Module modal."""
        proc_names = data.get("process_names") or data.get("executables") or []
        if isinstance(proc_names, str):
            proc_names = [proc_names]
        executables = [str(p).strip() for p in proc_names if str(p).strip()]

        tel = data.get("telemetry") if isinstance(data.get("telemetry"), dict) else {}
        telemetry_summary = {
            "provider_type": str(tel.get("provider_type") or tel.get("adapter") or "none").strip(),
            "poll_interval_sec": tel.get("poll_interval_sec"),
            "hud_bar_count": len(tel.get("hud_bars")) if isinstance(tel.get("hud_bars"), list) else 0,
            "alert_rule_count": len(tel.get("alert_rules")) if isinstance(tel.get("alert_rules"), dict) else 0,
            "http_endpoint": str(tel.get("http_endpoint") or "").strip(),
        }

        kb_items: List[Dict[str, str]] = []
        keybinds_raw = data.get("keybinds") if isinstance(data.get("keybinds"), dict) else {}
        for k_name, k_def in keybinds_raw.items():
            if isinstance(k_def, dict):
                mods = [str(m).strip() for m in (k_def.get("modifiers") or []) if str(m).strip()]
                key_str = "+".join(mods + ([str(k_def.get("key")).strip()] if k_def.get("key") else []))
                desc = str(k_def.get("description") or "").strip()
            else:
                key_str = str(k_def or "").strip()
                desc = ""
            kb_items.append({"name": str(k_name).strip(), "key": key_str, "description": desc})

        binds_scanner = data.get("binds_scanner") if isinstance(data.get("binds_scanner"), dict) else {}
        scanner_actions = binds_scanner.get("actions") if isinstance(binds_scanner.get("actions"), dict) else {}
        for a_key, a_def in scanner_actions.items():
            phrase = str(a_def.get("phrase") or a_key).strip() if isinstance(a_def, dict) else str(a_key)
            desc = str(a_def.get("description") or "XML Keybind Scanner action").strip() if isinstance(a_def, dict) else ""
            kb_items.append({"name": phrase, "key": "auto-scan", "description": desc})

        triggers_raw = data.get("default_triggers") if isinstance(data.get("default_triggers"), list) else []
        triggers_preview = []
        for t in triggers_raw[:30]:
            if not isinstance(t, dict):
                continue
            triggers_preview.append({
                "id": str(t.get("id") or "").strip(),
                "name": str(t.get("name") or t.get("id") or "").strip(),
                "event": str(t.get("event") or "").strip(),
                "action_type": str(t.get("action_type") or "").strip(),
                "enabled": bool(t.get("enabled", True)),
            })

        sequences_raw = data.get("sequences") if isinstance(data.get("sequences"), dict) else {}
        sequences_preview = []
        for s_name, s_def in list(sequences_raw.items())[:20]:
            steps = s_def.get("steps") if isinstance(s_def, dict) and isinstance(s_def.get("steps"), list) else []
            aliases = s_def.get("aliases") if isinstance(s_def, dict) and isinstance(s_def.get("aliases"), list) else []
            sequences_preview.append({
                "name": str(s_name).strip(),
                "step_count": len(steps),
                "aliases": [str(a).strip() for a in aliases if str(a).strip()][:5],
            })

        vr_raw = data.get("default_vr_presets") if isinstance(data.get("default_vr_presets"), dict) else {}
        vr_presets = [str(k).strip() for k in vr_raw.keys() if str(k).strip()]

        comp_tabs_raw = data.get("companion_tabs") if isinstance(data.get("companion_tabs"), list) else []
        companion_tabs = [
            {
                "id": str(t.get("id") or "").strip(),
                "label": str(t.get("label") or t.get("id") or "").strip(),
                "icon": str(t.get("icon") or "").strip(),
                "widget": str(t.get("widget") or "").strip(),
                "source": str(t.get("source") or "").strip(),
            }
            for t in comp_tabs_raw
            if isinstance(t, dict)
        ]

        hud_tabs_raw = data.get("hud_tabs") if isinstance(data.get("hud_tabs"), list) else []
        hud_tabs = [
            {
                "id": str(t.get("id") or "").strip(),
                "label": str(t.get("label") or t.get("id") or "").strip(),
                "hide_chat_input": bool(t.get("hide_chat_input", False)),
            }
            for t in hud_tabs_raw
            if isinstance(t, dict)
        ]

        roster_raw = data.get("default_character_roster") if isinstance(data.get("default_character_roster"), list) else []
        characters = [
            {
                "name": str(c.get("name") or c.get("id") or "").strip(),
                "position": str(c.get("position") or "").strip(),
                "voice": str(c.get("voice") or "").strip(),
            }
            for c in roster_raw
            if isinstance(c, dict)
        ]

        pois_raw = data.get("default_pois") if isinstance(data.get("default_pois"), list) else []
        resources_raw = data.get("companion_resources") if isinstance(data.get("companion_resources"), dict) else {}
        companion_resources = []
        for r_key, r_val in resources_raw.items():
            if isinstance(r_val, dict):
                companion_resources.append({
                    "category": str(r_key).strip(),
                    "name": str(r_val.get("name") or r_val.get("domain") or r_key).strip(),
                    "domain": str(r_val.get("domain") or "").strip(),
                })

        return {
            "executables": executables,
            "telemetry": telemetry_summary,
            "keybinds": kb_items[:40],
            "keybind_total": len(kb_items),
            "triggers": triggers_preview,
            "trigger_total": len(triggers_raw),
            "sequences": sequences_preview,
            "sequence_total": len(sequences_raw),
            "vr_presets": vr_presets,
            "companion_tabs": companion_tabs,
            "hud_tabs": hud_tabs,
            "characters": characters,
            "poi_count": len(pois_raw),
            "companion_resources": companion_resources,
            "special_instructions": str(data.get("special_instructions") or "").strip(),
            "universe_name": str(data.get("universe_name") or "").strip(),
            "input_mode": str(data.get("input_mode") or "autonomous").strip(),
        }

    def preview_repo_module(
        self,
        module_id: str,
        download_url: Optional[str] = None,
        panel_url: Optional[str] = None,
        companion_panel_url: Optional[str] = None,
        hud_url: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Fetches and validates a remote module pack strictly in memory (zero disk writes)
        so users can inspect its metadata and live sandboxed HTML panels before installing
        or overwriting their active pack for that game.
        """
        raw_key = str(module_id or "").strip()
        clean_id = _normalize_id(raw_key)
        if not raw_key and not clean_id:
            return {"ok": False, "error": "Invalid module_id."}

        repo_entry = self._find_cached_repo_entry(raw_key)
        target_url = str(download_url or "").strip()
        if not target_url and repo_entry:
            target_url = str(repo_entry.get("download_url") or "").strip()

        if not target_url:
            repo_res = self.list_repo_modules(force_refresh=False)
            for item in repo_res.get("modules") or []:
                if (
                    str(item.get("package_id") or "").strip() == raw_key
                    or _normalize_id(item.get("id") or "") == clean_id
                    or _normalize_id(item.get("game_id") or "") == clean_id
                ):
                    repo_entry = dict(item)
                    target_url = str(item.get("download_url") or "").strip()
                    break

        if not target_url:
            return {"ok": False, "error": f"Module '{raw_key or clean_id}' not found in repository index."}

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

        game_id = _normalize_id(data.get("module_id") or (repo_entry or {}).get("game_id") or clean_id) or clean_id
        author_str = str(data.get("author") or (repo_entry or {}).get("author") or "Community").strip()
        author_id = _normalize_id(
            (repo_entry or {}).get("author_id")
            or data.get("author_id")
            or ("soleneth" if author_str.lower() == "soleneth" else author_str)
        ) or "community"
        package_id = str((repo_entry or {}).get("package_id") or f"{game_id}/{author_id}").strip()
        base_entry = dict(repo_entry) if repo_entry else {
            "id": clean_id or game_id,
            "game_id": game_id,
            "author_id": author_id,
            "package_id": package_id,
            "official": author_id == "soleneth",
            "name": str(data.get("display_name") or data.get("name") or game_id.replace("_", " ").title()).strip(),
            "version": str(data.get("version") or "1.0.0").strip(),
            "description": str(data.get("description") or "").strip(),
            "author": author_str,
            "updated_at": "",
            "process_names": list(data.get("process_names") or data.get("executables") or []),
            "download_url": target_url,
            "has_panel": bool(panel_url),
            "panel_label": str(data.get("panel_label") or "Dashboard").strip()[:24] or "Dashboard",
            "panel_url": panel_url or None,
            "has_companion_panel": bool(companion_panel_url),
            "companion_panel_label": str(
                data.get("companion_panel_label") or data.get("panel_label") or "Deck"
            ).strip()[:24] or "Deck",
            "companion_panel_url": companion_panel_url or None,
            "has_hud": bool(hud_url),
            "hud_url": hud_url or None,
            "has_extension": False,
        }

        local_by_id, origins = self._get_local_summary_and_origins()
        enriched_entry = self._enrich_repo_entry(base_entry, local_by_id, origins)
        current_installed = local_by_id.get(game_id)

        resolved_panel_url = str(panel_url or enriched_entry.get("panel_url") or "").strip()
        resolved_comp_url = str(companion_panel_url or enriched_entry.get("companion_panel_url") or "").strip()
        resolved_hud_url = str(hud_url or enriched_entry.get("hud_url") or "").strip()

        panel_errors: Dict[str, str] = {}
        panel_html: Optional[str] = None
        if resolved_panel_url and (panel_url or enriched_entry.get("has_panel")):
            try:
                panel_html = self._validate_and_fetch_panel(resolved_panel_url)
            except Exception as exc:
                panel_errors["panel"] = str(exc)

        companion_html: Optional[str] = None
        if resolved_comp_url and (companion_panel_url or enriched_entry.get("has_companion_panel")):
            try:
                companion_html = self._validate_and_fetch_panel(resolved_comp_url)
            except Exception as exc:
                panel_errors["companion"] = str(exc)

        hud_html: Optional[str] = None
        if resolved_hud_url and (hud_url or enriched_entry.get("has_hud")):
            try:
                hud_html = self._validate_and_fetch_panel(resolved_hud_url)
            except Exception as exc:
                panel_errors["hud"] = str(exc)

        return {
            "ok": True,
            "entry": enriched_entry,
            "manifest_summary": self._build_preview_manifest_summary(data),
            "panels": {
                "has_panel": bool(panel_html),
                "panel_label": enriched_entry.get("panel_label") or "Dashboard",
                "panel_html": panel_html,
                "has_companion_panel": bool(companion_html),
                "companion_panel_label": enriched_entry.get("companion_panel_label") or "Deck",
                "companion_panel_html": companion_html,
                "has_hud": bool(hud_html),
                "hud_html": hud_html,
                "errors": panel_errors,
            },
            "current_installed": current_installed,
        }

    def install_repo_module(
        self,
        module_id: str,
        download_url: Optional[str] = None,
        panel_url: Optional[str] = None,
        companion_panel_url: Optional[str] = None,
        extension_sig_url: Optional[str] = None,
        extension_files: Optional[Any] = None,
        hud_url: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Downloads, validates, and installs a `.solenethmodule.json` (plus optional `panel.html`,
        `companion.html`, and `hud.html`) from the configured GitHub repository into
        `data/game_modules/`, reloads the registry, and broadcasts `modules_updated`.
        """
        raw_key = str(module_id or "").strip()
        clean_id = _normalize_id(raw_key)
        if not raw_key and not clean_id:
            return {"ok": False, "error": "Invalid module_id."}

        repo_entry = self._find_cached_repo_entry(raw_key)
        target_url = str(download_url or "").strip()
        if not target_url and repo_entry:
            target_url = str(repo_entry.get("download_url") or "").strip()
        if not target_url:
            repo_res = self.list_repo_modules(force_refresh=False)
            for item in repo_res.get("modules") or []:
                if (
                    str(item.get("package_id") or "").strip() == raw_key
                    or _normalize_id(item.get("id") or "") == clean_id
                    or _normalize_id(item.get("game_id") or "") == clean_id
                ):
                    repo_entry = dict(item)
                    target_url = str(item.get("download_url") or "").strip()
                    break

        if not target_url:
            return {"ok": False, "error": f"Module '{raw_key or clean_id}' not found in repository index."}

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

        # Check optional panel, companion & HUD sync before committing files so untrusted/oversized payloads reject cleanly
        explicit_panel_url = str(panel_url or "").strip()
        repo_has_panel = bool(repo_entry and repo_entry.get("has_panel"))
        repo_panel_url = str((repo_entry or {}).get("panel_url") or "").strip()
        resolved_panel_url = explicit_panel_url or (repo_panel_url if repo_has_panel else "")
        should_install_panel = bool(explicit_panel_url or (repo_has_panel and repo_panel_url))

        explicit_comp_url = str(companion_panel_url or "").strip()
        repo_has_comp = bool(repo_entry and repo_entry.get("has_companion_panel"))
        repo_comp_url = str((repo_entry or {}).get("companion_panel_url") or "").strip()
        resolved_comp_url = explicit_comp_url or (repo_comp_url if repo_has_comp else "")
        should_install_comp = bool(explicit_comp_url or (repo_has_comp and repo_comp_url))

        explicit_hud_url = str(hud_url or "").strip()
        repo_has_hud = bool(repo_entry and repo_entry.get("has_hud"))
        repo_hud_url = str((repo_entry or {}).get("hud_url") or "").strip()
        resolved_hud_url = explicit_hud_url or (repo_hud_url if repo_has_hud else "")
        should_install_hud = bool(explicit_hud_url or (repo_has_hud and repo_hud_url))

        panel_html: Optional[str] = None
        if should_install_panel:
            try:
                panel_html = self._validate_and_fetch_panel(resolved_panel_url)
            except Exception as exc:
                return {"ok": False, "error": str(exc)}

        companion_html: Optional[str] = None
        if should_install_comp:
            try:
                companion_html = self._validate_and_fetch_panel(resolved_comp_url)
            except Exception as exc:
                return {"ok": False, "error": str(exc)}

        hud_html: Optional[str] = None
        if should_install_hud:
            try:
                hud_html = self._validate_and_fetch_panel(resolved_hud_url)
            except Exception as exc:
                return {"ok": False, "error": str(exc)}

        final_id = _normalize_id(
            data.get("module_id") or (repo_entry or {}).get("game_id") or clean_id
        ) or clean_id
        resolved_author_id = _normalize_id(
            (repo_entry or {}).get("author_id")
            or data.get("author_id")
            or ("soleneth" if str(data.get("author") or "").strip().lower() == "soleneth" else str(data.get("author") or "community"))
        ) or "community"
        data["module_id"] = final_id
        data["author_id"] = resolved_author_id
        data["_installed_author_id"] = resolved_author_id
        data["_installed_package_id"] = str(
            (repo_entry or {}).get("package_id") or f"{final_id}/{resolved_author_id}"
        )
        data["_installed_from_url"] = target_url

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

        panel_installed = False
        if panel_html is not None:
            try:
                self._write_user_subdir_html(user_dir, final_id, "panel.html", panel_html)
                panel_installed = True
            except Exception as exc:
                return {"ok": False, "error": f"Failed writing custom panel HTML: {exc}"}
        else:
            self._remove_user_subdir_file(user_dir, final_id, "panel.html")

        companion_installed = False
        if companion_html is not None:
            try:
                self._write_user_subdir_html(user_dir, final_id, "companion.html", companion_html)
                companion_installed = True
            except Exception as exc:
                return {"ok": False, "error": f"Failed writing companion panel HTML: {exc}"}
        else:
            self._remove_user_subdir_file(user_dir, final_id, "companion.html")

        hud_installed = False
        if hud_html is not None:
            try:
                self._write_user_subdir_html(user_dir, final_id, "hud.html", hud_html)
                hud_installed = True
            except Exception as exc:
                return {"ok": False, "error": f"Failed writing HUD panel HTML: {exc}"}
        else:
            self._remove_user_subdir_file(user_dir, final_id, "hud.html")

        # Stage, verify (Ed25519), and apply official Python extension update if declared
        repo_has_ext = bool(repo_entry and repo_entry.get("has_extension"))
        resolved_sig_url = str(extension_sig_url or (repo_entry or {}).get("extension_sig_url") or "").strip()
        resolved_ext_files = extension_files if extension_files is not None else (repo_entry or {}).get("extension_files")
        should_sync_ext = bool(repo_has_ext or (resolved_sig_url and resolved_ext_files))

        extension_installed = False
        extension_verified = False
        extension_message = ""
        if should_sync_ext:
            extension_verified, extension_message = self._stage_and_install_signed_extension(
                module_id=final_id,
                user_dir=user_dir,
                sig_url=resolved_sig_url,
                raw_ext_files=resolved_ext_files,
            )
            extension_installed = extension_verified

        # Reload registry
        try:
            load_all_game_modules(extra_dirs=[user_dir])
        except Exception:
            pass

        installed_summary = self.get_local_module(final_id) or _module_dict_to_summary(final_id, {**data, "_source_path": target_path})
        payload = {
            "module_id": final_id,
            "module": installed_summary,
            "panel_installed": panel_installed,
            "companion_panel_installed": companion_installed,
            "hud_installed": hud_installed,
            "extension_installed": extension_installed,
            "extension_verified": extension_verified,
            "local_modules": self.list_local_modules(),
        }
        if callable(self._on_modules_updated):
            try:
                self._on_modules_updated(payload)
            except Exception as cb_err:
                logger.debug(f"[MODULES] on_modules_updated callback error: {cb_err}")

        logger.info(
            f"[MODULES] Installed module '{final_id}' ({data['_installed_package_id']}) to {target_path} "
            f"(panel_installed={panel_installed}, companion_panel_installed={companion_installed}, hud_installed={hud_installed})"
        )
        return {
            "ok": True,
            "module": installed_summary,
            "file_path": target_path,
            "extension_installed": extension_installed,
            "extension_verified": extension_verified,
            "extension_message": extension_message if should_sync_ext else "",
            "panel_installed": panel_installed,
            "companion_panel_installed": companion_installed,
            "hud_installed": hud_installed,
        }

    def update_all_installed_modules(
        self,
        force_refresh: bool = False,
        only_auto_update: bool = False,
    ) -> Dict[str, Any]:
        """
        Batch-updates installed repository modules that have a newer version available.
        When `only_auto_update=True`, updates only packs where the user enabled auto-update.
        """
        repo_res = self.list_repo_modules(force_refresh=bool(force_refresh))
        modules = repo_res.get("modules") or []
        if not repo_res.get("ok") or (repo_res.get("offline") and not modules):
            return {
                "ok": bool(repo_res.get("ok")),
                "updated": [],
                "failed": [],
                "updated_count": 0,
                "failed_count": 0,
                "offline": bool(repo_res.get("offline")),
                "only_auto_update": bool(only_auto_update),
                "error": repo_res.get("error") or "",
            }

        targets = [
            m for m in modules
            if m.get("installed")
            and m.get("update_available")
            and (not only_auto_update or bool(m.get("auto_update")))
        ]

        updated: List[Dict[str, Any]] = []
        failed: List[Dict[str, Any]] = []
        for m in targets:
            res = self.install_repo_module(
                m.get("package_id") or m.get("id"),
                download_url=m.get("download_url"),
                panel_url=m.get("panel_url"),
                companion_panel_url=m.get("companion_panel_url"),
                hud_url=m.get("hud_url"),
            )
            if res.get("ok"):
                updated.append({
                    "id": m.get("id"),
                    "package_id": m.get("package_id"),
                    "game_id": m.get("game_id"),
                    "name": m.get("name"),
                    "from_version": m.get("installed_version") or "",
                    "to_version": m.get("version") or "",
                })
            else:
                failed.append({
                    "id": m.get("id"),
                    "package_id": m.get("package_id"),
                    "game_id": m.get("game_id"),
                    "name": m.get("name"),
                    "error": res.get("error") or "Update failed.",
                })

        return {
            "ok": len(failed) == 0,
            "updated": updated,
            "failed": failed,
            "updated_count": len(updated),
            "failed_count": len(failed),
            "offline": bool(repo_res.get("offline")),
            "only_auto_update": bool(only_auto_update),
        }

    def uninstall_user_module(self, module_id: str) -> Dict[str, Any]:
        """
        Safely removes only the user-installed override file in `data/game_modules/<module_id>.solenethmodule.json`
        and any downloaded `panel.html` / `companion.html` / `hud.html`, never touching bundled `assets/game_modules/`
        or personal profiles in `data/games/`.
        """
        clean_id = _normalize_id(module_id)
        if not clean_id:
            return {"ok": False, "error": "Invalid module_id."}

        user_dir = os.path.abspath(self._get_target_user_dir())
        target_path = os.path.abspath(os.path.join(user_dir, f"{clean_id}.solenethmodule.json"))
        if os.path.dirname(target_path) != user_dir:
            return {"ok": False, "error": "Unsafe module path."}

        has_json = os.path.isfile(target_path)
        has_panel = os.path.isfile(os.path.join(user_dir, clean_id, "panel.html"))
        has_companion = os.path.isfile(os.path.join(user_dir, clean_id, "companion.html"))
        has_hud = os.path.isfile(os.path.join(user_dir, clean_id, "hud.html"))

        if not has_json and not has_panel and not has_companion and not has_hud:
            return {"ok": False, "error": f"No user-installed override found for '{clean_id}'."}

        if has_json:
            try:
                os.remove(target_path)
            except Exception as exc:
                return {"ok": False, "error": f"Failed removing module override: {exc}"}

        panel_removed = self._remove_user_subdir_file(user_dir, clean_id, "panel.html")
        companion_removed = self._remove_user_subdir_file(user_dir, clean_id, "companion.html")
        hud_removed = self._remove_user_subdir_file(user_dir, clean_id, "hud.html")

        try:
            load_all_game_modules(extra_dirs=[user_dir])
        except Exception:
            pass

        fallback = self.get_local_module(clean_id)
        payload = {
            "module_id": clean_id,
            "removed": True,
            "panel_removed": panel_removed,
            "companion_panel_removed": companion_removed,
            "hud_removed": hud_removed,
            "reverted_to_bundled": fallback is not None,
            "module": fallback,
            "local_modules": self.list_local_modules(),
        }
        if callable(self._on_modules_updated):
            try:
                self._on_modules_updated(payload)
            except Exception as cb_err:
                logger.debug(f"[MODULES] on_modules_updated callback error: {cb_err}")

        logger.info(
            f"[MODULES] Uninstalled user override '{clean_id}' ({target_path}, "
            f"panel_removed={panel_removed}, companion_panel_removed={companion_removed}, hud_removed={hud_removed})"
        )
        return {
            "ok": True,
            "module_id": clean_id,
            "removed_path": target_path,
            "panel_removed": panel_removed,
            "companion_panel_removed": companion_removed,
            "hud_removed": hud_removed,
            "reverted_to_bundled": fallback is not None,
            "module": fallback,
        }
