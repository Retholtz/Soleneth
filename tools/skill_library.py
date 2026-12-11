"""
Soleneth - Skill Library & Persistent Memory
Provides storage, dynamic retrieval, validation, and execution of reusable automation routines.
Saved skills are stored in scripts/library/ and indexed in skills_catalog.json,
allowing the agent to recall and execute them with zero latency and sync across devices via Git.
"""

import ast
import datetime
import difflib
import json
import os
import re
import shutil
from typing import Dict, List, Optional

from core.paths import get_user_data_dir, resource_path, user_data_path
from security.ast_gatekeeper import validate_python_script, validate_python_code
from tools.script_runner import ScriptRunner

CATALOG_PATH = user_data_path("scripts", "skills_catalog.json")
LIBRARY_DIR = user_data_path("scripts", "library")
BUNDLED_LIBRARY_DIR = resource_path("scripts", "library")

_SIDE_EFFECT_GUI_IMPORTS = frozenset({
    "win32gui",
    "win32api",
    "tools.gui_primitives",
    "tools.os_controls",
    "tools.screen_vision",
})


def has_side_effect_gui_imports(code: str) -> bool:
    """Returns True if the script imports desktop GUI/OS automation helpers."""
    if not code:
        return False
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return False
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                name = (alias.name or "").strip()
                if name in _SIDE_EFFECT_GUI_IMPORTS or name.split(".")[0] in _SIDE_EFFECT_GUI_IMPORTS:
                    return True
        elif isinstance(node, ast.ImportFrom):
            mod = (node.module or "").strip()
            if mod in _SIDE_EFFECT_GUI_IMPORTS:
                return True
            for alias in node.names:
                sub = (alias.name or "").strip()
                if mod and sub and f"{mod}.{sub}" in _SIDE_EFFECT_GUI_IMPORTS:
                    return True
    return False


def promote_cached_script(source_script_path: str, intent_label: str, script_hash: str) -> bool:
    """
    Validates AST safety, copies the cached script into scripts/library/, 
    normalizes filename, and updates skills_catalog.json.
    """
    if not os.path.exists(source_script_path):
        print(f"[WARN] [SKILL_LIBRARY] Cannot promote missing file: {source_script_path}")
        return False

    with open(source_script_path, "r", encoding="utf-8") as f:
        code = f.read()

    # 1. AST Validation & Security Check
    is_safe, error_msg = validate_python_code(code)
    if not is_safe:
        print(f"[ERROR] [SKILL_LIBRARY] Promotion aborted. AST security check failed: {error_msg}")
        return False

    os.makedirs(LIBRARY_DIR, exist_ok=True)
    os.makedirs(os.path.dirname(os.path.abspath(CATALOG_PATH)), exist_ok=True)

    # 2. Generate clean slug filename
    slug = re.sub(r'[^a-zA-Z0-9_]+', '_', intent_label.strip().lower())
    slug = slug.strip('_')[:32]
    if not slug:
        slug = f"skill_{script_hash}"

    target_filename = f"{slug}.py"
    target_path = os.path.join(LIBRARY_DIR, target_filename)

    # If file exists with same name, differentiate with hash
    if os.path.exists(target_path):
        target_filename = f"{slug}_{script_hash[:6]}.py"
        target_path = os.path.join(LIBRARY_DIR, target_filename)

    # 3. Copy file to permanent library
    shutil.copy2(source_script_path, target_path)

    # 4. Update skills_catalog.json (CATALOG_PATH)
    catalog = {}
    if os.path.exists(CATALOG_PATH):
        try:
            with open(CATALOG_PATH, "r", encoding="utf-8") as f:
                catalog = json.load(f)
        except Exception:
            catalog = {"skills": []}

    skills_list = catalog.get("skills", [])

    # Check if already present
    existing_entry = next((s for s in skills_list if s.get("filename") == target_filename), None)
    if not existing_entry:
        skills_list.append({
            "name": slug,
            "filename": target_filename,
            "path": target_path,
            "intent": intent_label,
            "hash": script_hash,
            "promoted_by": "frequency_tracker"
        })
        catalog["skills"] = skills_list

        with open(CATALOG_PATH, "w", encoding="utf-8") as f:
            json.dump(catalog, f, indent=2)

    # Also sync to scripts/library/skills_catalog.json for SkillLibrary runtime lookup
    lib_catalog_path = os.path.join(LIBRARY_DIR, "skills_catalog.json")
    try:
        lib_catalog = {}
        if os.path.exists(lib_catalog_path):
            with open(lib_catalog_path, "r", encoding="utf-8") as f:
                loaded = json.load(f)
                if isinstance(loaded, dict):
                    lib_catalog = loaded
        now_iso = datetime.datetime.now().isoformat()
        skill_key = os.path.splitext(target_filename)[0]
        lib_catalog[skill_key] = {
            "description": intent_label.strip() or f"Auto-promoted skill: {slug}",
            "parameters": {},
            "file": target_filename,
            "intent": intent_label,
            "hash": script_hash,
            "promoted_by": "frequency_tracker",
            "created_at": lib_catalog.get(skill_key, {}).get("created_at", now_iso),
            "updated_at": now_iso
        }
        with open(lib_catalog_path, "w", encoding="utf-8") as f:
            json.dump(lib_catalog, f, indent=2)
    except Exception:
        pass

    print(f"[INFO] [SKILL_LIBRARY] Auto-promoted cached script '{target_filename}' to permanent library.")

    # Update telemetry record
    from core.telemetry_db import mark_script_as_promoted
    mark_script_as_promoted(script_hash)
    return True


class SkillLibrary:
    """Manages persistent repository of automation skills with dynamic fuzzy retrieval."""

    def __init__(self, workspace_root: Optional[str] = None, library_dir: Optional[str] = None):
        self.workspace_root = workspace_root or get_user_data_dir()
        self.library_dir = library_dir or os.path.join(self.workspace_root, "scripts", "library")
        os.makedirs(self.library_dir, exist_ok=True)
        self.catalog_file = os.path.join(self.library_dir, "skills_catalog.json")
        # Read-only bundled skills (sys._MEIPASS/scripts/library when frozen)
        self.bundled_library_dir = resource_path("scripts", "library") if library_dir is None else self.library_dir
        self.bundled_catalog_file = os.path.join(self.bundled_library_dir, "skills_catalog.json")
        self.script_runner = ScriptRunner(self.workspace_root)
        self._ensure_catalog()

    def _has_distinct_bundled_dir(self) -> bool:
        return os.path.realpath(self.bundled_library_dir) != os.path.realpath(self.library_dir)

    def _resolve_skill_file(self, filename: str) -> Optional[str]:
        """Resolves a skill script file, preferring user library over read-only bundled library."""
        user_path = os.path.join(self.library_dir, filename)
        if os.path.exists(user_path):
            return user_path
        if self._has_distinct_bundled_dir():
            bundled_path = os.path.join(self.bundled_library_dir, filename)
            if os.path.exists(bundled_path):
                return bundled_path
        return None

    def _ensure_catalog(self):
        """Initializes empty user skills_catalog.json if missing."""
        if not os.path.exists(self.catalog_file):
            self._save_user_catalog({})

    def _load_user_catalog(self) -> Dict[str, dict]:
        """Loads only the writable user skills catalog."""
        try:
            if os.path.exists(self.catalog_file):
                with open(self.catalog_file, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    if isinstance(data, dict):
                        return data
        except Exception as e:
            print(f"[SKILL_LIBRARY] Warning: Failed to read {self.catalog_file}: {e}")
        return {}

    def _load_catalog(self) -> Dict[str, dict]:
        """Loads merged skills catalog: read-only bundled skills overlaid by user skills."""
        merged: Dict[str, dict] = {}
        if self._has_distinct_bundled_dir() and os.path.exists(self.bundled_catalog_file):
            try:
                with open(self.bundled_catalog_file, "r", encoding="utf-8") as f:
                    bundled = json.load(f)
                    if isinstance(bundled, dict):
                        merged.update(bundled)
            except Exception as e:
                print(f"[SKILL_LIBRARY] Warning: Failed to read bundled catalog {self.bundled_catalog_file}: {e}")
        merged.update(self._load_user_catalog())
        return merged

    def _save_user_catalog(self, user_catalog: Dict[str, dict]):
        """Persists writable user skills catalog and synchronizes the top-level router catalog."""
        try:
            os.makedirs(self.library_dir, exist_ok=True)
            with open(self.catalog_file, "w", encoding="utf-8") as f:
                json.dump(user_catalog, f, indent=2)
            # Keep user scripts/skills_catalog.json synchronized so ToolDispatcher hot-reloads immediately
            root_catalog_path = os.path.join(self.workspace_root, "scripts", "skills_catalog.json")
            os.makedirs(os.path.dirname(root_catalog_path), exist_ok=True)
            skills_list = []
            for s_name, s_meta in user_catalog.items():
                if isinstance(s_meta, dict):
                    fname = s_meta.get("file", f"{s_name}.py")
                    skills_list.append({
                        "name": s_name,
                        "filename": fname,
                        "path": os.path.join(self.library_dir, fname),
                        "intent": s_meta.get("intent", s_meta.get("description", "")),
                        "description": s_meta.get("description", ""),
                        "parameters": s_meta.get("parameters", {}),
                    })
            with open(root_catalog_path, "w", encoding="utf-8") as f:
                json.dump({"skills": skills_list}, f, indent=2)
        except Exception as e:
            print(f"[SKILL_LIBRARY] Error saving catalog: {e}")

    def _save_catalog(self, catalog: Dict[str, dict]):
        """Backwards-compatible alias that writes strictly to the writable user catalog."""
        self._save_user_catalog(catalog)

    def get_skills_manifest(self) -> List[dict]:
        """Returns structured list of available skills with metadata."""
        catalog = self._load_catalog()
        manifest = []
        seen_names = set()
        for name, meta in catalog.items():
            if not isinstance(meta, dict):
                continue
            fname = meta.get("file", f"{name}.py")
            script_path = self._resolve_skill_file(fname)
            if script_path and os.path.exists(script_path):
                manifest.append({
                    "name": name,
                    "description": meta.get("description", meta.get("intent", "")),
                    "parameters": meta.get("parameters", {}),
                    "file": fname,
                    "created_at": meta.get("created_at"),
                    "updated_at": meta.get("updated_at")
                })
                seen_names.add(name)
        return manifest

    def find_relevant_skills(self, query: str, top_k: int = 5) -> List[dict]:
        """
        Lightweight local retrieval using token overlap and difflib fuzzy matching
        against skill names and descriptions to prevent context window bloat.
        """
        manifest = self.get_skills_manifest()
        if not manifest:
            return []

        q_clean = (query or "").strip().lower()
        if not q_clean:
            return manifest[:top_k]

        q_tokens = set(re.findall(r"\w+", q_clean))
        scored = []

        for skill in manifest:
            name = skill["name"].lower()
            desc = skill.get("description", "").lower()
            combined_text = f"{name} {desc}"
            skill_tokens = set(re.findall(r"\w+", combined_text))

            # 1. Token overlap score (Jaccard similarity)
            overlap = len(q_tokens & skill_tokens)
            token_score = (overlap / len(q_tokens)) if q_tokens else 0.0

            # 2. Substring & fuzzy ratio matching
            fuzzy_name = difflib.SequenceMatcher(None, q_clean, name).ratio()
            fuzzy_desc = difflib.SequenceMatcher(None, q_clean, desc).ratio() if len(q_clean) < 80 else 0.0
            contains_bonus = 0.4 if (name in q_clean or any(t in name for t in q_tokens if len(t) > 2)) else 0.0

            total_score = (token_score * 0.5) + (fuzzy_name * 0.3) + (fuzzy_desc * 0.1) + contains_bonus
            scored.append((total_score, skill))

        scored.sort(key=lambda x: x[0], reverse=True)
        if q_clean:
            filtered = [item[1] for item in scored if item[0] >= 0.15]
            return filtered[:top_k]
        return [item[1] for item in scored[:top_k]]

    def get_manifest_summary(
        self,
        query: Optional[str] = None,
        max_compact: int = 15,
        top_k: int = 5
    ) -> str:
        """
        Returns a clean plain-text summary of skills.
        If catalog <= max_compact (15), provides all skills.
        If catalog > max_compact, dynamically selects top_k most relevant skills and includes fallback tool instruction.
        """
        manifest = self.get_skills_manifest()
        if not manifest:
            return "No skills currently in library."

        total_count = len(manifest)
        if total_count <= max_compact:
            selected_skills = manifest
            header_notice = ""
        else:
            selected_skills = self.find_relevant_skills(query or "", top_k=top_k)
            header_notice = (
                f"\n(Surfacing top {len(selected_skills)} of {total_count} saved skills. "
                "To search and inspect additional skills, invoke `list_available_skills(query)`.)"
            )

        lines = []
        for s in selected_skills:
            params = s.get("parameters", {})
            param_desc = ", ".join(params.keys()) if isinstance(params, dict) else ""
            lines.append(f"- `{s['name']}({param_desc})`: {s.get('description', '')}")

        summary = "\n".join(lines)
        if header_notice:
            summary += header_notice
        return summary

    def find_matching_skill_name(self, intent_description: str, threshold: float = 0.60) -> Optional[str]:
        """
        Checks if an intent description closely matches an existing skill in the library.
        Returns the skill_name if matched, else None.
        """
        manifest = self.get_skills_manifest()
        if not manifest or not intent_description:
            return None

        clean_intent = intent_description.strip().lower()
        intent_tokens = set(re.findall(r"\w+", clean_intent))

        best_match = None
        best_score = 0.0

        for s in manifest:
            name = s["name"].lower()
            desc = s.get("description", "").lower()
            name_tokens = set(re.findall(r"\w+", name))
            desc_tokens = set(re.findall(r"\w+", desc))

            # Direct name in intent
            if name.replace("_", " ") in clean_intent or clean_intent in name.replace("_", " "):
                return s["name"]

            # Token overlap against description
            combined_tokens = name_tokens | desc_tokens
            overlap = len(intent_tokens & combined_tokens)
            token_score = overlap / max(1, len(intent_tokens))

            fuzzy_score = difflib.SequenceMatcher(None, clean_intent, desc).ratio()
            combined_score = max(token_score, fuzzy_score)

            if combined_score > best_score and combined_score >= threshold:
                best_score = combined_score
                best_match = s["name"]

        return best_match

    def update_skill_code(
        self,
        skill_name: str,
        script_code: str,
        *,
        allow_gui_overwrite: bool = True,
        create_backup: bool = True,
    ) -> dict:
        """Updates the source code and timestamp of an existing skill safely."""
        clean_name = re.sub(r"[^a-zA-Z0-9_]", "_", skill_name.strip().lower())
        catalog = self._load_catalog()

        if clean_name not in catalog:
            return {"status": "not_found", "error": f"Skill '{skill_name}' not found."}

        clean_code = (script_code or "").strip()
        if not clean_code:
            return {"status": "error", "error": "script_code cannot be empty."}

        is_safe, error_msg = validate_python_script(clean_code)
        if not is_safe:
            return {
                "status": "blocked",
                "block_reason": "ast_gatekeeper",
                "error": f"AST Gatekeeper Rejected: {error_msg}",
            }

        try:
            compile(clean_code, f"<skill:{clean_name}>", "exec")
        except SyntaxError as syn_err:
            return {"status": "syntax_error", "error": f"Syntax validation failed: {syn_err}"}

        filename = catalog[clean_name].get("file", f"{clean_name}.py")
        script_path = os.path.join(self.library_dir, filename)

        existing_code = ""
        resolved_existing = self._resolve_skill_file(filename)
        if resolved_existing and os.path.exists(resolved_existing):
            try:
                with open(resolved_existing, "r", encoding="utf-8") as ef:
                    existing_code = ef.read()
            except Exception:
                existing_code = ""

        if not allow_gui_overwrite and (
            has_side_effect_gui_imports(existing_code) or has_side_effect_gui_imports(clean_code)
        ):
            cand_dir = os.path.join(self.library_dir, ".candidates")
            os.makedirs(cand_dir, exist_ok=True)
            cand_path = os.path.join(cand_dir, f"{clean_name}.py")
            try:
                with open(cand_path, "w", encoding="utf-8") as cf:
                    cf.write(clean_code)
                return {
                    "status": "staged_candidate",
                    "skill_name": clean_name,
                    "candidate_path": cand_path,
                    "message": f"Staged GUI/OS skill refactor for '{clean_name}' to candidates directory instead of overwriting active skill.",
                }
            except Exception as e:
                return {"status": "error", "error": str(e)}

        try:
            if create_backup and existing_code:
                backup_dir = os.path.join(self.library_dir, ".backups")
                os.makedirs(backup_dir, exist_ok=True)
                backup_path = os.path.join(backup_dir, f"{clean_name}.py.bak")
                with open(backup_path, "w", encoding="utf-8") as bf:
                    bf.write(existing_code)

            with open(script_path, "w", encoding="utf-8") as f:
                f.write(clean_code)

            user_catalog = self._load_user_catalog()
            entry = dict(catalog[clean_name])
            entry["updated_at"] = datetime.datetime.now().isoformat()
            user_catalog[clean_name] = entry
            self._save_user_catalog(user_catalog)

            return {
                "status": "success",
                "skill_name": clean_name,
                "file": script_path,
                "message": f"Successfully updated skill '{clean_name}' with optimized code."
            }
        except Exception as e:
            return {"status": "error", "error": str(e)}

    def stage_optimization_candidate(self, slug: str, script_code: str, intent: str = "") -> str:
        """Persists a validated Reflexion optimization candidate into scripts/library/.candidates/."""
        clean_slug = re.sub(r"[^a-zA-Z0-9_]", "_", (slug or "candidate").strip().lower()).strip("_") or "candidate"
        cand_dir = os.path.join(self.library_dir, ".candidates")
        os.makedirs(cand_dir, exist_ok=True)
        cand_path = os.path.join(cand_dir, f"{clean_slug}.py")
        header = f"# Reflexion optimization candidate | intent: {intent.strip()}\n" if intent else ""
        with open(cand_path, "w", encoding="utf-8") as f:
            f.write(header + (script_code or "").strip() + "\n")
        return cand_path

    def list_optimization_candidates(self) -> List[Dict[str, str]]:
        """Lists staged Reflexion optimization candidates on disk."""
        cand_dir = os.path.join(self.library_dir, ".candidates")
        if not os.path.isdir(cand_dir):
            return []
        out: List[Dict[str, str]] = []
        for fname in sorted(os.listdir(cand_dir)):
            if fname.endswith(".py"):
                out.append({
                    "name": fname[:-3],
                    "file": fname,
                    "path": os.path.join(cand_dir, fname),
                })
        return out

    def run_skill(self, skill_name: str, args: Optional[dict] = None) -> dict:
        """Executes a saved skill from the library with arguments."""
        clean_name = skill_name.lower().strip()
        catalog = self._load_catalog()

        if clean_name not in catalog:
            # Check case-insensitive / partial match
            matched = [k for k in catalog if k.lower() == clean_name or clean_name in k.lower()]
            if matched:
                clean_name = matched[0]
            else:
                available = list(catalog.keys())
                return {
                    "status": "not_found",
                    "error": f"Skill '{skill_name}' not found in library.",
                    "available_skills": available,
                    "message": f"Skill '{skill_name}' does not exist. Available skills: {available}"
                }

        meta = catalog[clean_name]
        filename = meta.get("file", f"{clean_name}.py")
        script_path = self._resolve_skill_file(filename)

        if not script_path or not os.path.exists(script_path):
            return {
                "status": "error",
                "error": f"Script file '{filename}' missing from {self.library_dir}",
                "message": f"Skill file '{filename}' is missing from the repository."
            }

        desc = meta.get("description", f"Run skill {clean_name}")
        res = self.script_runner.execute_script_file(script_path, args=args, description=desc)
        res["skill_name"] = clean_name
        return res

    def save_skill(
        self,
        skill_name: str,
        description: str,
        script_code: str,
        parameters: Optional[dict] = None
    ) -> dict:
        """Saves a tested script into the permanent writable user Skill Library."""
        clean_name = re.sub(r"[^a-zA-Z0-9_]", "_", skill_name.strip().lower())
        if not clean_name:
            return {"status": "error", "error": "Invalid skill_name."}

        clean_code = (script_code or "").strip()
        if not clean_code:
            return {"status": "error", "error": "script_code cannot be empty."}

        # Validate with AST gatekeeper
        is_safe, error_msg = validate_python_script(clean_code)
        if not is_safe:
            return {
                "status": "blocked",
                "block_reason": "ast_gatekeeper",
                "error": f"AST Gatekeeper Rejected: {error_msg}",
                "message": f"Cannot save skill: {error_msg}"
            }

        filename = f"{clean_name}.py"
        script_path = os.path.join(self.library_dir, filename)

        try:
            with open(script_path, "w", encoding="utf-8") as f:
                f.write(clean_code)

            user_catalog = self._load_user_catalog()
            now_iso = datetime.datetime.now().isoformat()
            user_catalog[clean_name] = {
                "description": description.strip() or f"Automation skill: {clean_name}",
                "parameters": parameters or {},
                "file": filename,
                "created_at": user_catalog.get(clean_name, {}).get("created_at", now_iso),
                "updated_at": now_iso
            }
            self._save_user_catalog(user_catalog)

            return {
                "status": "success",
                "skill_name": clean_name,
                "file": script_path,
                "message": f"Successfully saved skill '{clean_name}' to permanent library."
            }
        except Exception as e:
            return {"status": "error", "error": str(e), "message": f"Failed to save skill: {e}"}

    def get_skill_code(self, skill_name: str) -> str:
        """Loads Python code for a designated skill, enforcing path boundaries across user and bundled dirs."""
        if not skill_name.endswith(".py"):
            file_name = skill_name + ".py"
        else:
            file_name = skill_name

        search_dirs = [os.path.realpath(self.library_dir)]
        if self._has_distinct_bundled_dir():
            search_dirs.append(os.path.realpath(self.bundled_library_dir))

        def _check_and_read(target_name: str) -> Optional[str]:
            for base_dir in search_dirs:
                candidate_path = os.path.realpath(os.path.join(base_dir, target_name))
                if not candidate_path.startswith(base_dir + os.sep) and candidate_path != base_dir:
                    raise PermissionError(f"Access denied: Path traversal detected for '{skill_name}'")
                if os.path.exists(candidate_path):
                    with open(candidate_path, "r", encoding="utf-8") as f:
                        return f.read()
            return None

        code = _check_and_read(file_name)
        if code is not None:
            return code

        clean_name = re.sub(r"[^a-zA-Z0-9_-]", "_", skill_name).strip("_").lower()
        catalog = self._load_catalog()
        meta = catalog.get(clean_name) or catalog.get(skill_name)
        if meta and meta.get("file"):
            code = _check_and_read(meta["file"])
            if code is not None:
                return code

        raise FileNotFoundError(f"Skill '{skill_name}' does not exist in library.")


