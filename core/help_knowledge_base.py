"""
core/help_knowledge_base.py - In-Memory SQLite FTS5 Help Knowledge Base

Loads bundled topic JSON files from `assets/help/*.json` (skipping `_*.json`
metadata/schema files) and indexes them into an in-memory SQLite FTS5 table
with Porter stemming and weighted BM25 ranking.

Authoring lives in plain JSON (editable in VS Code with `_schema.json`);
runtime search uses zero-lock `:memory:` SQLite FTS5 with graceful fallback
if a Python build lacks FTS5.
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import threading
from typing import Any, Dict, List, Optional, Tuple

from core.logger import get_logger
from core.paths import resource_path

logger = get_logger("HelpKnowledgeBase")

PROMPT_DIRECTIVE_START = "<!-- CAPABILITY HELP DIRECTIVE START -->"
PROMPT_DIRECTIVE_END = "<!-- CAPABILITY HELP DIRECTIVE END -->"

_BROAD_OVERVIEW_QUERIES = frozenset({
    "",
    "all",
    "overview",
    "help",
    "capabilities",
    "features",
    "what can you do",
    "what all can you do",
    "everything",
    "commands",
    "list",
    "menu",
    "directory",
    "guide",
})

# Stopwords exclude generic filler while keeping 2-char domain tokens
# (e.g., vr, ed, gm, dm, ui, os, ai, 2d, 3d, pc).
_STOPWORDS = frozenset({
    "a", "an", "the", "and", "or", "but", "of", "in", "on", "at", "to", "for",
    "by", "with", "from", "as", "is", "are", "was", "were", "be", "been", "being",
    "do", "does", "did", "can", "could", "would", "should", "will", "shall",
    "have", "has", "had", "how", "what", "when", "where", "which", "who", "why",
    "i", "me", "my", "you", "your", "it", "its", "this", "that", "these", "those",
    "set", "up", "use", "get", "tell", "show", "explain", "about", "please",
    "soleneth", "hey", "know", "want", "need", "like", "make", "into",
})

# Human-friendly category labels for compact prompt capability map
_CATEGORY_LABELS: Dict[str, str] = {
    "overview": "Modes & Architecture",
    "desktop": "Desktop Automation, Window Control, Floating HUD & Skill Library",
    "vr_hud": "VR HUD & 3D Overlay (OpenVR / SteamVR / OpenXR)",
    "gaming": "Game Companion Mode, Macros, Triggers, Map Nav & Game Modules (incl. Elite Dangerous)",
    "ttrpg": "Tabletop RPG GM Mode & Character Vault",
    "projects": "Projects Workspace, Research Dossiers & Document/Slide Generation",
    "voice_audio": "Audio, Wake Word, PTT, Ducking & Voice Biometrics",
    "integrations": "Media, Instant Replays, Livestreams, Email/Calendar, Notifications, Steam, Hardware Telemetry & Companion Deck",
    "memory_preferences": "User Memory, Briefings, Lexicon & Past Sessions",
    "settings_system": "Identity, AI Models, Themes, Startup, Google Drive Sync & Logs",
}


def _flatten_verbal_controls(items: Any) -> str:
    if not isinstance(items, list):
        return ""
    parts: List[str] = []
    for entry in items:
        if isinstance(entry, dict):
            say = str(entry.get("say", "")).strip()
            eff = str(entry.get("effect", "")).strip()
            if say or eff:
                parts.append(f"{say} {eff}".strip())
        elif isinstance(entry, str):
            parts.append(entry.strip())
    return " | ".join(parts)


def _flatten_manual_controls(items: Any) -> str:
    if not isinstance(items, list):
        return ""
    parts: List[str] = []
    for entry in items:
        if isinstance(entry, dict):
            loc = str(entry.get("location", "")).strip()
            ctrl = str(entry.get("control", "")).strip()
            if loc or ctrl:
                parts.append(f"{loc} {ctrl}".strip())
        elif isinstance(entry, str):
            parts.append(entry.strip())
    return " | ".join(parts)


def _flatten_strings(items: Any) -> str:
    if not isinstance(items, list):
        return ""
    return " | ".join(str(x).strip() for x in items if str(x).strip())


def _tokenize_query(text: str) -> List[str]:
    """Extracts safe alphanumeric search tokens, keeping short domain terms like 'vr', 'ed', 'gm'."""
    raw = re.findall(r"[a-zA-Z0-9_]+", (text or "").lower())
    keep_short = {"vr", "ed", "gm", "dm", "ui", "os", "ai", "2d", "3d", "pc", "ip", "qr"}
    tokens: List[str] = []
    seen = set()
    for tok in raw:
        if tok in _STOPWORDS:
            continue
        if len(tok) < 2 and tok not in keep_short:
            continue
        if len(tok) == 2 and tok not in keep_short and not any(ch.isdigit() for ch in tok):
            # Allow other 2-char alphanumeric tokens if needed, except common filler
            if tok in {"am", "an", "as", "at", "be", "by", "do", "go", "if", "in", "is", "it", "me", "my", "no", "of", "on", "or", "so", "to", "up", "us", "we"}:
                continue
        if tok not in seen:
            seen.add(tok)
            tokens.append(tok)
    return tokens


class HelpKnowledgeBase:
    """Thread-safe in-memory knowledge base backed by JSON topic files + SQLite FTS5."""

    def __init__(self, help_dir: Optional[str] = None):
        self.help_dir = help_dir or resource_path("assets", "help")
        self._lock = threading.RLock()
        self._topics: List[Dict[str, Any]] = []
        self._topics_by_id: Dict[str, Dict[str, Any]] = {}
        self._conn: Optional[sqlite3.Connection] = None
        self._fts_enabled: bool = False
        self.reload()

    def reload(self) -> int:
        """Loads all `*.json` topic files (ignoring `_*.json`) and rebuilds the FTS5 index."""
        loaded: List[Dict[str, Any]] = []
        by_id: Dict[str, Dict[str, Any]] = {}

        if os.path.isdir(self.help_dir):
            for fname in sorted(os.listdir(self.help_dir)):
                if not fname.lower().endswith(".json") or fname.startswith("_"):
                    continue
                fpath = os.path.join(self.help_dir, fname)
                if not os.path.isfile(fpath):
                    continue
                try:
                    with open(fpath, "r", encoding="utf-8") as f:
                        data = json.load(f)
                    if not isinstance(data, dict):
                        logger.warning(f"[HELP_KB] Skipping non-object JSON file: {fname}")
                        continue
                    topic_id = str(data.get("id") or "").strip()
                    title = str(data.get("title") or "").strip()
                    if not topic_id or not title:
                        logger.warning(f"[HELP_KB] Skipping '{fname}': missing required 'id' or 'title'.")
                        continue
                    if topic_id in by_id:
                        logger.warning(f"[HELP_KB] Duplicate topic id '{topic_id}' in '{fname}'; overriding.")
                        loaded = [t for t in loaded if t.get("id") != topic_id]
                    cleaned = {k: v for k, v in data.items() if k != "$schema"}
                    cleaned["id"] = topic_id
                    cleaned["title"] = title
                    loaded.append(cleaned)
                    by_id[topic_id] = cleaned
                except Exception as e:
                    logger.warning(f"[HELP_KB] Failed to load '{fname}': {e}")
        else:
            logger.warning(f"[HELP_KB] Help directory not found: {self.help_dir}")

        with self._lock:
            self._topics = loaded
            self._topics_by_id = by_id
            self._build_index()

        logger.info(
            f"[HELP_KB] Loaded {len(loaded)} help topic(s) from '{self.help_dir}' "
            f"(fts5={'enabled' if self._fts_enabled else 'fallback'})."
        )
        return len(loaded)

    def _build_index(self) -> None:
        if self._conn is not None:
            try:
                self._conn.close()
            except Exception:
                pass
            self._conn = None
        self._fts_enabled = False

        try:
            conn = sqlite3.connect(":memory:", check_same_thread=False)
            conn.execute(
                """
                CREATE VIRTUAL TABLE help_fts USING fts5(
                    topic_id UNINDEXED,
                    title,
                    aliases,
                    category,
                    overview,
                    verbal_controls,
                    manual_controls,
                    setup_steps,
                    details,
                    tokenize='porter unicode61'
                );
                """
            )
            rows = []
            for topic in self._topics:
                details = " | ".join(
                    part
                    for part in (
                        _flatten_strings(topic.get("prerequisites")),
                        _flatten_strings(topic.get("capabilities")),
                        _flatten_strings(topic.get("troubleshooting")),
                    )
                    if part
                )
                rows.append((
                    topic.get("id", ""),
                    topic.get("title", ""),
                    _flatten_strings(topic.get("aliases")),
                    str(topic.get("category", "")).replace("_", " "),
                    str(topic.get("overview", "")),
                    _flatten_verbal_controls(topic.get("verbal_controls")),
                    _flatten_manual_controls(topic.get("manual_controls")),
                    _flatten_strings(topic.get("setup_steps")),
                    details,
                ))
            conn.executemany(
                """
                INSERT INTO help_fts (
                    topic_id, title, aliases, category, overview,
                    verbal_controls, manual_controls, setup_steps, details
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                rows,
            )
            conn.commit()
            self._conn = conn
            self._fts_enabled = True
        except Exception as e:
            logger.warning(f"[HELP_KB] SQLite FTS5 unavailable, using fallback scorer: {e}")
            self._conn = None
            self._fts_enabled = False

    def available_categories(self) -> List[str]:
        with self._lock:
            seen = set()
            cats: List[str] = []
            for topic in self._topics:
                cat = str(topic.get("category", "")).strip()
                if cat and cat not in seen:
                    seen.add(cat)
                    cats.append(cat)
            return cats

    def list_topics(self, category: Optional[str] = None) -> List[Dict[str, str]]:
        norm_cat = (category or "").strip().lower()
        with self._lock:
            out: List[Dict[str, str]] = []
            for topic in self._topics:
                if norm_cat and str(topic.get("category", "")).strip().lower() != norm_cat:
                    continue
                out.append({
                    "id": str(topic.get("id", "")),
                    "title": str(topic.get("title", "")),
                    "category": str(topic.get("category", "")),
                    "overview": str(topic.get("overview", "")),
                })
            return out

    def get_topic(self, topic_id: str) -> Optional[Dict[str, Any]]:
        key = (topic_id or "").strip().lower()
        with self._lock:
            topic = self._topics_by_id.get(key)
            return dict(topic) if topic else None

    def _fallback_search(self, query: str, category: str = "", max_results: int = 2) -> List[Tuple[float, Dict[str, Any]]]:
        q_low = (query or "").strip().lower()
        tokens = _tokenize_query(query)
        norm_cat = (category or "").strip().lower()
        scored: List[Tuple[float, Dict[str, Any]]] = []

        for topic in self._topics:
            if norm_cat and str(topic.get("category", "")).strip().lower() != norm_cat:
                continue
            title = str(topic.get("title", "")).lower()
            aliases = [str(a).lower() for a in (topic.get("aliases") or [])]
            aliases_blob = " ".join(aliases)
            body_blob = " ".join([
                str(topic.get("category", "")).lower(),
                str(topic.get("overview", "")).lower(),
                _flatten_verbal_controls(topic.get("verbal_controls")).lower(),
                _flatten_manual_controls(topic.get("manual_controls")).lower(),
                _flatten_strings(topic.get("setup_steps")).lower(),
                _flatten_strings(topic.get("capabilities")).lower(),
                _flatten_strings(topic.get("troubleshooting")).lower(),
            ])

            score = 0.0
            if q_low:
                if q_low in aliases:
                    score += 20.0
                elif any(a and a in q_low for a in aliases):
                    score += 12.0
                if q_low in title:
                    score += 10.0

            for tok in tokens:
                if tok in title:
                    score += 6.0
                if tok in aliases_blob:
                    score += 5.0
                if tok in body_blob:
                    score += 1.5

            if score > 0:
                scored.append((score, dict(topic)))

        scored.sort(key=lambda pair: pair[0], reverse=True)
        return scored[:max_results]

    def search(self, query: str = "", category: str = "", max_results: int = 2) -> Dict[str, Any]:
        """
        Searches topics via in-memory SQLite FTS5 with safe query sanitization.
        Returns either a `catalog` overview for broad queries or detailed `matches`.
        """
        try:
            limit = int(max_results)
        except Exception:
            limit = 2
        limit = max(1, min(limit, 4))

        raw_query = str(query or "").strip()
        norm_query = re.sub(r"[^a-z0-9\s_]+", " ", raw_query.lower()).strip()
        norm_query = re.sub(r"\s+", " ", norm_query)
        norm_cat = str(category or "").strip().lower()

        cats = self.available_categories()
        with self._lock:
            total_topics = len(self._topics)

            # 1. Broad/overview queries return compact catalog (+ matching full cards if category specified)
            if norm_query in _BROAD_OVERVIEW_QUERIES:
                catalog = self.list_topics(category=norm_cat or None)
                matches: List[Dict[str, Any]] = []
                if norm_cat:
                    matches = [
                        dict(t)
                        for t in self._topics
                        if str(t.get("category", "")).strip().lower() == norm_cat
                    ][:limit]
                return {
                    "status": "success",
                    "mode": "catalog",
                    "query": raw_query,
                    "category": norm_cat or None,
                    "topics": catalog,
                    "matches": matches,
                    "available_categories": cats,
                    "total_topics": total_topics,
                }

            # 2. Exact topic ID match
            exact_id = norm_query.replace(" ", "_")
            if exact_id in self._topics_by_id:
                t = self._topics_by_id[exact_id]
                if not norm_cat or str(t.get("category", "")).strip().lower() == norm_cat:
                    return {
                        "status": "success",
                        "mode": "topics",
                        "query": raw_query,
                        "matches": [dict(t)],
                        "available_categories": cats,
                        "total_topics": total_topics,
                    }

            # 3. FTS5 weighted BM25 search with alias phrase boost
            tokens = _tokenize_query(raw_query)
            matched_topics: List[Dict[str, Any]] = []

            if self._fts_enabled and self._conn is not None and tokens:
                match_expr = " OR ".join(f'"{tok}"*' for tok in tokens)
                # Columns (after UNINDEXED topic_id):
                # title, aliases, category, overview, verbal_controls, manual_controls, setup_steps, details
                sql = """
                    SELECT topic_id, bm25(help_fts, 10.0, 9.0, 5.0, 3.0, 2.5, 2.5, 2.0, 1.5) AS score
                    FROM help_fts
                    WHERE help_fts MATCH ?
                    ORDER BY score ASC
                    LIMIT 12
                """
                try:
                    rows = self._conn.execute(sql, (match_expr,)).fetchall()
                    ranked: List[Tuple[float, Dict[str, Any]]] = []
                    for tid, bm25_score in rows:
                        topic = self._topics_by_id.get(tid)
                        if not topic:
                            continue
                        if norm_cat and str(topic.get("category", "")).strip().lower() != norm_cat:
                            continue
                        # bm25_score is negative (more negative = better); boost exact alias substring hits
                        adj_score = float(bm25_score)
                        aliases = [str(a).lower() for a in (topic.get("aliases") or [])]
                        if norm_query in aliases:
                            adj_score -= 12.0
                        elif any(a and len(a) >= 3 and a in norm_query for a in aliases):
                            adj_score -= 5.0
                        ranked.append((adj_score, dict(topic)))
                    ranked.sort(key=lambda pair: pair[0])
                    matched_topics = [topic for _, topic in ranked[:limit]]
                except sqlite3.OperationalError as e:
                    logger.debug(f"[HELP_KB] FTS5 query error for {match_expr!r}, using fallback: {e}")

            # 4. Graceful fallback if FTS5 disabled, failed, or returned nothing
            if not matched_topics:
                fb = self._fallback_search(raw_query, category=norm_cat, max_results=limit)
                matched_topics = [topic for _, topic in fb]

            return {
                "status": "success",
                "mode": "topics",
                "query": raw_query,
                "category": norm_cat or None,
                "matches": matched_topics,
                "available_categories": cats,
                "total_topics": total_topics,
            }

    def get_prompt_capability_index(self, agent_name: str = "Soleneth", mode: str = "general") -> str:
        """
        Builds a compact capability routing directive (~15 lines) injected into
        all workspace system prompts so the assistant knows it can look up its own
        capabilities, setup steps, voice commands, UI controls, and hotkeys.
        """
        safe_name = str(agent_name or "Soleneth").strip() or "Soleneth"
        cats = self.available_categories()
        domain_lines = [
            f"- {_CATEGORY_LABELS.get(cat, cat.replace('_', ' ').title())}"
            for cat in cats
            if cat != "overview"
        ]
        domains_block = "\n".join(domain_lines) if domain_lines else "- Desktop, Gaming, VR HUD, TTRPG, Projects, Audio & Integrations"

        lines = [
            PROMPT_DIRECTIVE_START,
            f"### {safe_name.upper()} SELF-HELP & CAPABILITY KNOWLEDGE BASE:",
            f"You have a built-in factual help reference (`lookup_soleneth_help`) covering {len(self._topics)} subsystems:",
            domains_block,
            "Rules:",
            "- Whenever the user asks what you can do, how a feature works, or how to set up or control something (by voice or manually in the UI/hotkeys), call `lookup_soleneth_help(query=...)` BEFORE answering.",
            "- Answer naturally in your own voice—keep spoken explanations concise and offer to go deeper if helpful—using ONLY controls, menus, settings, hotkeys, and capabilities grounded in the returned help data and `live_state`. Never invent buttons, tabs, or hotkeys.",
        ]
        if mode in ("game", "ttrpg"):
            lines.append(
                "- If the user asks an out-of-character question about app controls, VR HUD, hotkeys, or setup during this session, call `lookup_soleneth_help`, answer concisely, and return smoothly to the session."
            )
        lines.append(PROMPT_DIRECTIVE_END)
        return "\n".join(lines)
