"""
Per-Game Read-Only Data Script Persistence Store (`tools/game_data_scripts.py`).

Stores reusable game-mode data query scripts strictly under
`user_data_path("scripts", "game_data", <game_id>)`, separated from signed
GameExtension plugins and desktop GUI automation skills (`scripts/library/`).
All scripts are validated with `profile="game_data"` AST gatekeeping and `compile()`.
"""

import datetime
import json
import os
import re
from typing import Any, Dict, List, Optional, Tuple

from core.paths import user_data_path
from security.ast_gatekeeper import validate_python_script


def _sanitize_slug(raw: str, default: str = "") -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9_-]+", "_", (raw or "").strip().lower()).strip("_")
    return cleaned or default


class GameDataScriptStore:
    """Manages per-game reusable read-only Python query scripts on disk."""

    def __init__(self, base_dir: Optional[str] = None):
        self.base_dir = os.path.abspath(base_dir or user_data_path("scripts", "game_data"))
        os.makedirs(self.base_dir, exist_ok=True)

    def _game_dir(self, game_id: str) -> str:
        safe_gid = _sanitize_slug(game_id)
        if not safe_gid:
            raise ValueError("Invalid or empty game_id.")
        gdir = os.path.realpath(os.path.join(self.base_dir, safe_gid))
        base_real = os.path.realpath(self.base_dir)
        if os.path.commonpath([base_real, gdir]) != base_real or gdir == base_real:
            raise PermissionError("Path traversal blocked for game_data directory.")
        os.makedirs(gdir, exist_ok=True)
        return gdir

    def _catalog_path(self, game_id: str) -> str:
        return os.path.join(self._game_dir(game_id), "catalog.json")

    def _load_catalog(self, game_id: str) -> Dict[str, Dict[str, Any]]:
        cpath = self._catalog_path(game_id)
        if not os.path.isfile(cpath):
            return {}
        try:
            with open(cpath, "r", encoding="utf-8") as f:
                data = json.load(f)
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def _save_catalog(self, game_id: str, catalog: Dict[str, Dict[str, Any]]) -> None:
        cpath = self._catalog_path(game_id)
        tmp_path = cpath + ".tmp"
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(catalog, f, indent=2)
        os.replace(tmp_path, cpath)

    def save_script(
        self,
        game_id: str,
        name: str,
        description: str,
        script_code: str,
    ) -> Dict[str, Any]:
        safe_name = _sanitize_slug(name)
        if not safe_name:
            return {"status": "error", "error": "Invalid script name."}

        clean_code = (script_code or "").strip()
        if not clean_code:
            return {"status": "error", "error": "script_code cannot be empty."}

        is_safe, err_msg = validate_python_script(clean_code, profile="game_data")
        if not is_safe:
            return {
                "status": "blocked",
                "block_reason": "ast_gatekeeper",
                "error": f"AST Gatekeeper Rejected: {err_msg}",
                "message": f"Cannot save game data script: {err_msg}",
            }

        try:
            compile(clean_code, f"<game_data:{safe_name}>", "exec")
        except SyntaxError as syn_err:
            return {
                "status": "error",
                "error": f"Syntax validation failed: {syn_err}",
                "message": f"Cannot save game data script due to syntax error: {syn_err}",
            }

        gdir = self._game_dir(game_id)
        filename = f"{safe_name}.py"
        target_path = os.path.realpath(os.path.join(gdir, filename))
        if os.path.commonpath([gdir, target_path]) != gdir:
            return {"status": "blocked", "error": "Invalid script path."}

        with open(target_path, "w", encoding="utf-8") as f:
            f.write(clean_code + "\n")

        catalog = self._load_catalog(game_id)
        now_iso = datetime.datetime.now().isoformat()
        existing = catalog.get(safe_name) or {}
        catalog[safe_name] = {
            "name": safe_name,
            "description": str(description or f"Read-only query script: {safe_name}").strip(),
            "file": filename,
            "created_at": existing.get("created_at", now_iso),
            "updated_at": now_iso,
        }
        self._save_catalog(game_id, catalog)

        return {
            "status": "success",
            "game_id": _sanitize_slug(game_id),
            "name": safe_name,
            "file": target_path,
            "message": f"Saved read-only game data script '{safe_name}'.",
        }

    def list_scripts(self, game_id: str) -> Dict[str, Any]:
        catalog = self._load_catalog(game_id)
        items: List[Dict[str, Any]] = []
        gdir = self._game_dir(game_id)
        for key in sorted(catalog.keys()):
            entry = catalog[key]
            if not isinstance(entry, dict):
                continue
            fname = str(entry.get("file") or f"{key}.py")
            if os.path.isfile(os.path.join(gdir, fname)):
                items.append({
                    "name": entry.get("name") or key,
                    "description": entry.get("description") or "",
                    "file": fname,
                    "updated_at": entry.get("updated_at") or "",
                })
        return {
            "status": "success",
            "game_id": _sanitize_slug(game_id),
            "count": len(items),
            "scripts": items,
        }

    def load_script(self, game_id: str, name: str) -> Tuple[Optional[str], Optional[Dict[str, Any]]]:
        safe_name = _sanitize_slug(name)
        if not safe_name:
            return None, None
        gdir = self._game_dir(game_id)
        catalog = self._load_catalog(game_id)
        meta = catalog.get(safe_name)
        filename = str((meta or {}).get("file") or f"{safe_name}.py")
        candidate = os.path.realpath(os.path.join(gdir, filename))
        if os.path.commonpath([gdir, candidate]) != gdir or not os.path.isfile(candidate):
            return None, meta
        with open(candidate, "r", encoding="utf-8") as f:
            return f.read(), meta

    def get_manifest_summary(self, game_id: str, max_items: int = 12) -> str:
        """Returns a compact list of saved read-only scripts for `game_id`, or empty string if none exist."""
        if not game_id or not str(game_id).strip():
            return ""
        try:
            listing = self.list_scripts(str(game_id).strip())
        except Exception:
            return ""
        items = listing.get("scripts") if isinstance(listing, dict) else None
        if not items:
            return ""

        limit = max(1, int(max_items or 12))
        shown = items[:limit]
        lines: List[str] = []
        for entry in shown:
            name = str(entry.get("name") or "").strip()
            if not name:
                continue
            desc = " ".join(str(entry.get("description") or "").split())
            if len(desc) > 110:
                desc = desc[:107].rstrip(" ,;:-") + "..."
            lines.append(f"- {name}: {desc}" if desc else f"- {name}")

        extra = len(items) - len(shown)
        if extra > 0:
            lines.append(f"(+{extra} more; call list_game_data_scripts)")
        return "\n".join(lines)
