"""
Soleneth - Dynamic User Knowledge Store & Preferences
Manages personalized user facts, toggleable proactive notifications,
and alert deduplication history in data/user_profile.db.
"""

import datetime
import hashlib
import json
import os
import random
import sqlite3
import threading
import time
from typing import Dict, List, Optional, Any

import contextlib
from core.logger import get_logger

logger = get_logger("UserMemory")

DEFAULT_DB_REL_PATH = os.path.join("data", "user_profile.db")
MEMORY_DB_PATH = DEFAULT_DB_REL_PATH


def configure_sqlite_connection(conn: sqlite3.Connection):
    """Configures Write-Ahead Logging, synchronous mode, and busy timeout for SQLite concurrency."""
    try:
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        conn.execute("PRAGMA busy_timeout=5000;")
    except Exception as e:
        logger.debug(f"[USER MEMORY] PRAGMA configuration note: {e}")


@contextlib.contextmanager
def _open_connection(target_path: str):
    """Opens a SQLite connection and ensures it is deterministically closed upon context exit."""
    conn = sqlite3.connect(target_path, timeout=10.0)
    try:
        yield conn
    finally:
        try:
            conn.close()
        except Exception:
            pass


def _resolve_db_path(db_path: Optional[str] = None) -> str:
    if db_path is not None:
        return db_path
    if os.path.isabs(MEMORY_DB_PATH):
        return MEMORY_DB_PATH
    from core.paths import get_user_data_dir
    base_dir = get_user_data_dir()
    return os.path.join(base_dir, MEMORY_DB_PATH)


def init_memory_db(db_path: Optional[str] = None):
    """Initializes SQLite user memory database and ensures user_facts schema supports fact batches."""
    target_path = _resolve_db_path(db_path)
    os.makedirs(os.path.dirname(os.path.abspath(target_path)), exist_ok=True)
    with _open_connection(target_path) as conn:
        try:
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute("PRAGMA synchronous=NORMAL;")
        except Exception:
            pass
        configure_sqlite_connection(conn)
        with conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS user_facts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    category TEXT,
                    fact TEXT UNIQUE,
                    source TEXT,
                    confidence REAL,
                    updated_at REAL,
                    key TEXT,
                    value TEXT,
                    data_type TEXT DEFAULT 'string',
                    last_updated DATETIME DEFAULT CURRENT_TIMESTAMP,
                    UNIQUE(category, key)
                );
            """)

            # Ensure columns exist if table was created previously with older schema
            cur = conn.execute("PRAGMA table_info(user_facts);")
            existing_cols = {row[1] for row in cur.fetchall()}
            if "fact" not in existing_cols:
                conn.execute("ALTER TABLE user_facts ADD COLUMN fact TEXT;")
            if "source" not in existing_cols:
                conn.execute("ALTER TABLE user_facts ADD COLUMN source TEXT;")
            if "confidence" not in existing_cols:
                conn.execute("ALTER TABLE user_facts ADD COLUMN confidence REAL;")
            if "updated_at" not in existing_cols:
                conn.execute("ALTER TABLE user_facts ADD COLUMN updated_at REAL;")
            if "key" not in existing_cols:
                conn.execute("ALTER TABLE user_facts ADD COLUMN key TEXT;")
            if "value" not in existing_cols:
                conn.execute("ALTER TABLE user_facts ADD COLUMN value TEXT;")
            if "data_type" not in existing_cols:
                conn.execute("ALTER TABLE user_facts ADD COLUMN data_type TEXT DEFAULT 'string';")
            if "last_updated" not in existing_cols:
                conn.execute("ALTER TABLE user_facts ADD COLUMN last_updated DATETIME DEFAULT CURRENT_TIMESTAMP;")

            conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_user_facts_fact ON user_facts(fact);")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_facts_category ON user_facts(category);")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_facts_key ON user_facts(key);")

            # Backfill legacy rows where fact is NULL
            conn.execute("""
                UPDATE user_facts
                SET fact = CASE
                    WHEN key IS NOT NULL AND value IS NOT NULL AND key != '' THEN key || ': ' || value
                    WHEN value IS NOT NULL AND value != '' THEN value
                    ELSE 'fact_' || id
                END,
                updated_at = COALESCE(updated_at, strftime('%s', last_updated), unixepoch())
                WHERE fact IS NULL OR fact = '';
            """)

            conn.execute("""
                CREATE TABLE IF NOT EXISTS notification_preferences (
                    category TEXT PRIMARY KEY,
                    enabled INTEGER DEFAULT 1,
                    lead_time_days INTEGER DEFAULT 7
                );
            """)

            conn.execute("""
                CREATE TABLE IF NOT EXISTS prompt_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    fact_id INTEGER,
                    prompt_text TEXT,
                    timestamp DATETIME DEFAULT CURRENT_TIMESTAMP
                );
            """)
            conn.execute("CREATE INDEX IF NOT EXISTS idx_prompt_history_fact ON prompt_history(fact_id);")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_prompt_history_time ON prompt_history(timestamp);")

            conn.execute("""
                CREATE TABLE IF NOT EXISTS custom_dictionary (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    term TEXT NOT NULL UNIQUE,
                    phonetic_guide TEXT NOT NULL,
                    category TEXT DEFAULT 'name',
                    created_at DATETIME DEFAULT CURRENT_TIMESTAMP
                );
            """)
            conn.execute("CREATE INDEX IF NOT EXISTS idx_custom_dict_term ON custom_dictionary(term);")

            # Seed default notification categories
            default_categories = [
                ('dates', 1, 7),
                ('interests', 1, 7),
                ('work', 1, 7),
                ('general', 1, 7),
            ]
            for cat, en, lead in default_categories:
                conn.execute("""
                    INSERT OR IGNORE INTO notification_preferences (category, enabled, lead_time_days)
                    VALUES (?, ?, ?);
                """, (cat, en, lead))


def _upsert_fact_row(
    conn: sqlite3.Connection,
    *,
    category: str,
    key: str,
    value: str,
    data_type: str,
    fact: str,
    source: Optional[str],
    confidence: Optional[float],
    updated_at: float,
    prefer_category_key: bool = True,
) -> int:
    """
    Inserts or updates a row in user_facts while safely reconciling both
    UNIQUE(fact) and UNIQUE(category, key) constraints without IntegrityError,
    preserving existing row IDs whenever possible.
    """
    row_ck = conn.execute(
        "SELECT id, key, source, confidence, data_type FROM user_facts WHERE category = ? AND key = ? LIMIT 1;",
        (category, key),
    ).fetchone()
    row_f = conn.execute(
        "SELECT id, key, source, confidence, data_type FROM user_facts WHERE fact = ? LIMIT 1;",
        (fact,),
    ).fetchone()

    ck_id = row_ck[0] if row_ck is not None else None
    f_id = row_f[0] if row_f is not None else None

    if ck_id is not None and f_id is not None and ck_id != f_id:
        if prefer_category_key:
            keep_row, keep_id, drop_id = row_ck, ck_id, f_id
        else:
            keep_row, keep_id, drop_id = row_f, f_id, ck_id
        conn.execute("DELETE FROM user_facts WHERE id = ?;", (drop_id,))
    elif ck_id is not None:
        keep_row, keep_id = row_ck, ck_id
    elif f_id is not None:
        keep_row, keep_id = row_f, f_id
    else:
        keep_row, keep_id = None, None

    if keep_id is not None:
        existing_key = keep_row[1]
        existing_source = keep_row[2]
        existing_conf = keep_row[3]
        existing_dtype = keep_row[4]
        final_key = key if prefer_category_key else (existing_key or key)
        final_source = source if source is not None else existing_source
        final_conf = confidence if confidence is not None else existing_conf
        final_dtype = data_type or existing_dtype or "string"
        conn.execute(
            """
            UPDATE user_facts
            SET category = ?, key = ?, value = ?, data_type = ?, fact = ?,
                source = ?, confidence = ?, updated_at = ?, last_updated = CURRENT_TIMESTAMP
            WHERE id = ?;
            """,
            (category, final_key, value, final_dtype, fact, final_source, final_conf, updated_at, keep_id),
        )
        return int(keep_id)

    cursor = conn.execute(
        """
        INSERT INTO user_facts (category, key, value, data_type, fact, source, confidence, updated_at, last_updated)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP);
        """,
        (category, key, value, data_type or "string", fact, source, confidence, updated_at),
    )
    return int(cursor.lastrowid or 0)


def add_fact_batch(facts: List[Dict[str, str]], source_session: str, db_path: Optional[str] = None):
    """Batch inserts or updates extracted user facts from a conversation session."""
    target_path = _resolve_db_path(db_path)
    init_memory_db(target_path)
    with _open_connection(target_path) as conn:
        configure_sqlite_connection(conn)
        with conn:
            for item in facts:
                fact_text = item.get("fact", "").strip()
                if not fact_text:
                    continue
                cat = item.get("category", "general")
                now_ts = time.time()
                key_text = item.get("key") or f"fact_{hashlib.md5(fact_text.encode('utf-8')).hexdigest()[:12]}"
                _upsert_fact_row(
                    conn,
                    category=cat,
                    key=key_text,
                    value=fact_text,
                    data_type="string",
                    fact=fact_text,
                    source=source_session,
                    confidence=0.9,
                    updated_at=now_ts,
                    prefer_category_key=False,
                )


def get_all_facts(db_path: Optional[str] = None) -> List[Dict[str, Any]]:
    """Retrieves all stored facts sorted by updated_at descending."""
    target_path = _resolve_db_path(db_path)
    init_memory_db(target_path)
    with _open_connection(target_path) as conn:
        configure_sqlite_connection(conn)
        conn.row_factory = sqlite3.Row
        cur = conn.execute("""
            SELECT id, category, key, value, data_type, fact, source, updated_at
            FROM user_facts
            WHERE fact IS NOT NULL AND fact != ''
            ORDER BY updated_at DESC
        """)
        return [dict(row) for row in cur.fetchall()]


def replace_facts(
    facts: List[Dict[str, Any]], 
    snapshot_ts: Optional[float] = None, 
    db_path: Optional[str] = None
):
    """
    Safely replaces reconciled facts in user_facts table while preserving row IDs
    for protected ('family', 'dates', explicit profile keys) and matched entries.
    If snapshot_ts is provided, only facts with updated_at <= snapshot_ts are eligible
    for pruning, preserving any new facts recorded while reconciliation was running.
    """
    target_path = _resolve_db_path(db_path)
    init_memory_db(target_path)
    with _open_connection(target_path) as conn:
        configure_sqlite_connection(conn)
        conn.row_factory = sqlite3.Row
        with conn:
            existing_rows = conn.execute("""
                SELECT id, category, key, value, data_type, fact, source, confidence, updated_at
                FROM user_facts
                WHERE fact IS NOT NULL AND fact != ''
            """).fetchall()

            by_fact: Dict[str, sqlite3.Row] = {}
            by_key: Dict[str, sqlite3.Row] = {}
            by_cat_key: Dict[tuple, sqlite3.Row] = {}
            protected_ids = set()
            for r in existing_rows:
                rid = int(r["id"])
                f_val = (r["fact"] or "").strip()
                k_val = (r["key"] or "").strip()
                c_val = (r["category"] or "").strip().lower()
                if f_val:
                    by_fact[f_val] = r
                if k_val:
                    by_cat_key[(c_val, k_val)] = r
                    if not k_val.startswith("fact_"):
                        by_key[k_val] = r
                is_newer_than_snapshot = (
                    snapshot_ts is not None
                    and r["updated_at"] is not None
                    and float(r["updated_at"]) > float(snapshot_ts)
                )
                if is_newer_than_snapshot or c_val in ("family", "dates") or (k_val and not k_val.startswith("fact_")):
                    protected_ids.add(rid)

            now_ts = time.time()
            prepared_items: List[Dict[str, Any]] = []
            kept_ids = set(protected_ids)

            for f in facts:
                fact_str = f.get("fact", "")
                if isinstance(fact_str, str):
                    fact_str = fact_str.strip()
                elif isinstance(fact_str, dict):
                    fact_str = json.dumps(fact_str)
                else:
                    fact_str = str(fact_str).strip()
                if not fact_str:
                    continue
                cat = str(f.get("category", "general")).strip()
                explicit_key = (f.get("key") or "").strip()
                explicit_val = f.get("value")

                matched_row = (
                    by_fact.get(fact_str)
                    or (by_cat_key.get((cat.lower(), explicit_key)) if explicit_key else None)
                    or (by_key.get(explicit_key) if explicit_key else None)
                )
                if not explicit_key and matched_row:
                    rk = (matched_row["key"] or "").strip()
                    if rk and not rk.startswith("fact_"):
                        explicit_key = rk
                if not explicit_key and ":" in fact_str:
                    prefix, rest = fact_str.split(":", 1)
                    prefix_clean = prefix.strip()
                    if prefix_clean in by_key:
                        explicit_key = prefix_clean
                        matched_row = matched_row or by_key[prefix_clean]
                        if explicit_val is None:
                            explicit_val = rest.strip()
                if explicit_val is None and explicit_key and fact_str.lower().startswith(f"{explicit_key.lower()}:"):
                    explicit_val = fact_str.split(":", 1)[1].strip()
                if explicit_val is None and matched_row and matched_row["value"]:
                    explicit_val = matched_row["value"]

                key_text = explicit_key or f"fact_{hashlib.md5(fact_str.encode('utf-8')).hexdigest()[:12]}"
                val_text = str(explicit_val).strip() if explicit_val is not None else fact_str
                if matched_row is not None:
                    kept_ids.add(int(matched_row["id"]))

                prepared_items.append({
                    "category": cat,
                    "key": key_text,
                    "value": val_text,
                    "data_type": (matched_row["data_type"] if matched_row and matched_row["data_type"] else "string"),
                    "fact": fact_str,
                    "confidence": f.get("confidence", 1.0),
                    "matched_row": matched_row,
                })

            # Delete only stale, non-protected rows that were not matched by reconciliation
            ids_to_delete = [int(r["id"]) for r in existing_rows if int(r["id"]) not in kept_ids]
            if ids_to_delete:
                placeholders = ",".join("?" for _ in ids_to_delete)
                conn.execute(f"DELETE FROM user_facts WHERE id IN ({placeholders});", ids_to_delete)

            # Upsert reconciled facts in-place (preserving IDs and avoiding dual-UNIQUE conflicts)
            for item in prepared_items:
                matched_row = item["matched_row"]
                if (
                    matched_row is not None
                    and snapshot_ts is not None
                    and matched_row["updated_at"] is not None
                    and float(matched_row["updated_at"]) > float(snapshot_ts)
                ):
                    continue
                _upsert_fact_row(
                    conn,
                    category=item["category"],
                    key=item["key"],
                    value=item["value"],
                    data_type=item["data_type"],
                    fact=item["fact"],
                    source="reconciliation",
                    confidence=item["confidence"],
                    updated_at=now_ts,
                    prefer_category_key=bool(matched_row is not None),
                )


class UserMemory:
    """Thread-safe SQLite store for arbitrary user facts, notification preferences, and proactive prompt history."""

    def __init__(self, db_path: Optional[str] = None):
        if db_path is None:
            from core.paths import get_user_data_dir
            base_dir = get_user_data_dir()
            self.db_path = os.path.join(base_dir, DEFAULT_DB_REL_PATH)
        else:
            self.db_path = db_path

        os.makedirs(os.path.dirname(os.path.abspath(self.db_path)), exist_ok=True)
        self._lock = threading.Lock()
        self._conn: Optional[sqlite3.Connection] = None
        self._init_db()

    def _get_connection(self) -> sqlite3.Connection:
        if self._conn is None:
            self._conn = sqlite3.connect(self.db_path, check_same_thread=False, timeout=10.0)
            self._conn.row_factory = sqlite3.Row
            try:
                self._conn.execute("PRAGMA journal_mode=WAL;")
                self._conn.execute("PRAGMA synchronous=NORMAL;")
            except Exception as e:
                logger.warning(f"[USER MEMORY] Could not set WAL mode: {e}")
            configure_sqlite_connection(self._conn)
        return self._conn

    def _init_db(self):
        with self._lock:
            init_memory_db(self.db_path)

    def remember_fact(self, category: str, key: str, value: str, data_type: str = "string") -> Dict[str, Any]:
        """Inserts or updates a user fact into user_facts."""
        cat_clean = category.strip().lower() or "general"
        key_clean = key.strip().lower().replace(" ", "_")
        val_clean = str(value).strip()
        type_clean = (data_type or "string").strip().lower()
        fact_str = f"{key_clean}: {val_clean}"
        now_ts = time.time()

        with self._lock:
            conn = self._get_connection()
            with conn:
                fact_id = _upsert_fact_row(
                    conn,
                    category=cat_clean,
                    key=key_clean,
                    value=val_clean,
                    data_type=type_clean,
                    fact=fact_str,
                    source=None,
                    confidence=None,
                    updated_at=now_ts,
                    prefer_category_key=True,
                )

        logger.info(f"[USER MEMORY] Stored fact [{cat_clean}] {key_clean} = '{val_clean}' ({type_clean})")
        return {
            "status": "success",
            "id": fact_id,
            "category": cat_clean,
            "key": key_clean,
            "value": val_clean,
            "data_type": type_clean,
            "message": f"Remembered: [{cat_clean}] {key_clean} = {val_clean}"
        }

    def forget_fact(self, category: str, key: str) -> Dict[str, Any]:
        """Removes the specified key from user_facts."""
        cat_clean = category.strip().lower()
        key_clean = key.strip().lower().replace(" ", "_")

        with self._lock:
            conn = self._get_connection()
            with conn:
                cursor = conn.execute("""
                    DELETE FROM user_facts WHERE category = ? AND key = ?;
                """, (cat_clean, key_clean))
                deleted = cursor.rowcount > 0

        logger.info(f"[USER MEMORY] Forgot fact [{cat_clean}] {key_clean} (deleted={deleted})")
        return {
            "status": "success" if deleted else "not_found",
            "deleted": deleted,
            "category": cat_clean,
            "key": key_clean,
            "message": f"Forgot fact [{cat_clean}] {key_clean}" if deleted else f"Fact [{cat_clean}] {key_clean} was not found."
        }

    def delete_fact_by_id(self, fact_id: int) -> Dict[str, Any]:
        """Removes a fact by its integer primary key."""
        with self._lock:
            conn = self._get_connection()
            with conn:
                cursor = conn.execute("DELETE FROM user_facts WHERE id = ?;", (fact_id,))
                deleted = cursor.rowcount > 0

        return {"status": "success" if deleted else "not_found", "deleted": deleted}

    def get_facts(self, category: Optional[str] = None) -> List[Dict[str, Any]]:
        """Returns list of stored facts, optionally filtered by category."""
        with self._lock:
            conn = self._get_connection()
            if category and category.strip():
                rows = conn.execute("""
                    SELECT id, category, key, value, data_type, last_updated, fact, updated_at
                    FROM user_facts
                    WHERE category = ?
                    ORDER BY category ASC, id ASC;
                """, (category.strip().lower(),)).fetchall()
            else:
                rows = conn.execute("""
                    SELECT id, category, key, value, data_type, last_updated, fact, updated_at
                    FROM user_facts
                    ORDER BY category ASC, id ASC;
                """).fetchall()

            res = []
            for r in rows:
                d = dict(r)
                if not d.get("key") and d.get("fact"):
                    d["key"] = d["fact"][:40]
                if not d.get("value") and d.get("fact"):
                    d["value"] = d["fact"]
                res.append(d)
            return res

    def query_facts(
        self,
        search_term: str,
        category: Optional[str] = None,
        limit: int = 5
    ) -> List[Dict[str, Any]]:
        """
        Performs an indexed text search (LIKE %search_term%) against user_facts.
        Searches key, value, and category, and returns a compact list of matching
        key-value pairs up to the specified limit (default 5).
        """
        clean_term = search_term.strip().lower()
        if not clean_term:
            return []

        pattern = f"%{clean_term}%"
        with self._lock:
            conn = self._get_connection()
            if category and category.strip():
                cat_clean = category.strip().lower()
                rows = conn.execute("""
                    SELECT category, key, value, data_type, fact
                    FROM user_facts
                    WHERE category = ? AND (key LIKE ? OR value LIKE ? OR fact LIKE ?)
                    ORDER BY id DESC
                    LIMIT ?;
                """, (cat_clean, pattern, pattern, pattern, max(1, limit))).fetchall()
            else:
                rows = conn.execute("""
                    SELECT category, key, value, data_type, fact
                    FROM user_facts
                    WHERE key LIKE ? OR value LIKE ? OR category LIKE ? OR fact LIKE ?
                    ORDER BY id DESC
                    LIMIT ?;
                """, (pattern, pattern, pattern, pattern, max(1, limit))).fetchall()

            return [
                {
                    "category": r["category"],
                    "key": r["key"] or (r["fact"][:40] if r["fact"] else ""),
                    "value": r["value"] or r["fact"] or ""
                }
                for r in rows
            ]

    def search_facts(self, search_term: str, category: Optional[str] = None, limit: int = 5) -> List[Dict[str, Any]]:
        """Alias for query_facts supporting search_facts(search_term) lookups."""
        return self.query_facts(search_term=search_term, category=category, limit=limit)

    def get_preferences(self) -> List[Dict[str, Any]]:
        """Returns all notification preference rows."""
        with self._lock:
            conn = self._get_connection()
            rows = conn.execute("""
                SELECT category, enabled, lead_time_days
                FROM notification_preferences
                ORDER BY category ASC;
            """).fetchall()
        return [dict(r) for r in rows]

    def update_preference(self, category: str, enabled: int, lead_time_days: Optional[int] = None) -> Dict[str, Any]:
        """Updates notification toggle and optional lead time for a category."""
        cat_clean = category.strip().lower()
        en_val = 1 if enabled else 0

        with self._lock:
            conn = self._get_connection()
            with conn:
                if lead_time_days is not None:
                    conn.execute("""
                        INSERT INTO notification_preferences (category, enabled, lead_time_days)
                        VALUES (?, ?, ?)
                        ON CONFLICT(category) DO UPDATE SET
                            enabled = excluded.enabled,
                            lead_time_days = excluded.lead_time_days;
                    """, (cat_clean, en_val, int(lead_time_days)))
                else:
                    conn.execute("""
                        INSERT INTO notification_preferences (category, enabled, lead_time_days)
                        VALUES (?, ?, 7)
                        ON CONFLICT(category) DO UPDATE SET
                            enabled = excluded.enabled;
                    """, (cat_clean, en_val))

        logger.info(f"[USER MEMORY] Updated preference [{cat_clean}]: enabled={en_val}, lead_time={lead_time_days}")
        return {"status": "success", "category": cat_clean, "enabled": en_val}

    def has_prompt_fired_today(self, fact_id: Optional[int] = None, prompt_text: Optional[str] = None) -> bool:
        """Checks if an alert for this fact or text was already logged today."""
        with self._lock:
            conn = self._get_connection()
            if fact_id is not None:
                row = conn.execute("""
                    SELECT id FROM prompt_history
                    WHERE fact_id = ? AND date(timestamp, 'localtime') = date('now', 'localtime')
                    LIMIT 1;
                """, (fact_id,)).fetchone()
                if row:
                    return True

            if prompt_text:
                row = conn.execute("""
                    SELECT id FROM prompt_history
                    WHERE prompt_text = ? AND date(timestamp, 'localtime') = date('now', 'localtime')
                    LIMIT 1;
                """, (prompt_text.strip(),)).fetchone()
                if row:
                    return True

        return False

    def record_prompt(self, fact_id: Optional[int], prompt_text: str) -> int:
        """Records a fired proactive prompt in prompt_history to prevent same-day duplicates."""
        with self._lock:
            conn = self._get_connection()
            with conn:
                cursor = conn.execute("""
                    INSERT INTO prompt_history (fact_id, prompt_text, timestamp)
                    VALUES (?, ?, CURRENT_TIMESTAMP);
                """, (fact_id, prompt_text.strip()))
                return cursor.lastrowid or 0

    def get_memory_summary(self, max_facts: int = 50) -> str:
        """Builds a compact bulleted summary of stored user facts grouped by category for LLM injection."""
        facts = self.get_facts()
        if not facts:
            return "No specific user profile facts recorded yet."

        by_category: Dict[str, List[str]] = {}
        for f in facts[:max_facts]:
            cat = f['category'].capitalize()
            k = f['key'].replace('_', ' ')
            v = f['value']
            by_category.setdefault(cat, []).append(f"{k}: {v}")

        lines = []
        for cat, items in by_category.items():
            lines.append(f"- {cat}: {', '.join(items)}")

        return "\n".join(lines)

    def get_user_name(self, default: str = "") -> str:
        """Retrieves the user's preferred name / callsign raw string if stored in user memory."""
        with self._lock:
            conn = self._get_connection()
            row = conn.execute("""
                SELECT value FROM user_facts
                WHERE key = 'user_name'
                ORDER BY last_updated DESC LIMIT 1;
            """).fetchone()
            if row and row["value"]:
                return str(row["value"]).strip()
        return default

    def get_user_names(self) -> List[str]:
        """
        Retrieves the user's preferred names / callsigns as a parsed list.
        Supports semicolon-separated names (e.g. 'Michael; Mike; Buddy').
        """
        raw = self.get_user_name(default="")
        if not raw:
            return []
        names = [n.strip() for n in raw.split(";") if n.strip()]
        return names

    def get_random_user_name(self, default: str = "User") -> str:
        """Returns a single random name/callsign from the user's preferred names list."""
        names = self.get_user_names()
        if names:
            return random.choice(names)
        return default

    def set_user_name(self, name: str) -> dict:
        """Saves or updates the user's preferred name(s) / callsign(s)."""
        raw = str(name).strip()
        parts = [p.strip() for p in raw.split(";") if p.strip()]
        clean = "; ".join(parts) if parts else raw
        return self.remember_fact(category="general", key="user_name", value=clean, data_type="string")

    def get_callsign_frequency(self, default: str = "often") -> str:
        """Retrieves the user's preferred callsign usage frequency ('never', 'seldom', 'often', 'always')."""
        with self._lock:
            conn = self._get_connection()
            row = conn.execute("""
                SELECT value FROM user_facts
                WHERE key = 'callsign_frequency'
                ORDER BY last_updated DESC LIMIT 1;
            """).fetchone()
            if row and row["value"]:
                val = str(row["value"]).strip().lower()
                if val in ("never", "seldom", "often", "always"):
                    return val
        return default

    def set_callsign_frequency(self, frequency: str) -> dict:
        """Saves or updates the user's preferred callsign usage frequency."""
        val = str(frequency).strip().lower()
        if val not in ("never", "seldom", "often", "always"):
            val = "often"
        return self.remember_fact(category="general", key="callsign_frequency", value=val, data_type="string")

    def build_user_identity_directive(self, frequency: Optional[str] = None) -> str:
        """Constructs a structured directive for addressing the user according to their configured frequency."""
        names = self.get_user_names()
        if not names:
            return ""

        freq = (frequency or self.get_callsign_frequency()).strip().lower()
        if freq not in ("never", "seldom", "often", "always"):
            freq = "often"

        if len(names) == 1:
            name_display = f"'{names[0]}'"
            sample_name = names[0]
            variation_instruction = (
                f"- CALLSIGN USAGE:\n"
                f"  * When addressing the user, use {name_display}."
            )
        else:
            name_display = ", ".join(f"'{n}'" for n in names)
            sample_name = random.choice(names)
            variation_instruction = (
                f"- CALLSIGN / NAME VARIATION:\n"
                f"  * The user has multiple preferred callsigns: {name_display}.\n"
                f"  * When you do address the user, randomly alternate between their preferred callsigns ({name_display}). Never use more than one callsign in a single response."
            )

        if freq == "never":
            frequency_guideline = (
                f"- CONVERSATIONAL ADDRESS DIRECTIVE (NEVER ADDRESS BY NAME):\n"
                f"  * Do NOT address the user by their name or callsign in spoken or written conversation.\n"
                f"  * Always answer and converse directly without inserting their name or callsign."
            )
            return (
                f"USER IDENTITY & ADDRESS DIRECTIVE:\n"
                f"The user's registered name(s) / callsign(s): {name_display}.\n"
                f"{frequency_guideline}\n"
            )

        elif freq == "seldom":
            frequency_guideline = (
                f"- NATURAL FREQUENCY (SELDOM / ~15-25% OF RESPONSES):\n"
                f"  * Address the user by their name or callsign only seldomly (roughly 1 in every 4 to 5 responses, about 15% to 25% of turns).\n"
                f"  * Most responses (about 75-85%) should simply answer or execute instructions directly without using their name.\n"
                f"  * Only occasionally weave their callsign in when it feels especially fitting or natural."
            )
        elif freq == "always":
            frequency_guideline = (
                f"- FREQUENCY (ALWAYS / EVERY RESPONSE):\n"
                f"  * Always address the user by their name or callsign in every response when speaking to them.\n"
                f"  * Weave their callsign naturally into every answer."
            )
        else:  # "often" (default)
            frequency_guideline = (
                f"- NATURAL & BALANCED FREQUENCY (OFTEN / ~40-50% OF RESPONSES):\n"
                f"  * Do NOT use the user's name in every single response back-to-back, as that feels forced and robotic.\n"
                f"  * You should address the user by their name or callsign roughly every 2 to 3 responses (about 40% to 50% of the time across the conversation).\n"
                f"  * Weave their callsigns naturally into answers, explanations, remarks, and confirmations (for example: \"That makes sense, {sample_name}\", \"Here is the latest data, {sample_name}\", \"You're spot on, {sample_name}\")."
            )

        directive = (
            f"USER IDENTITY & ADDRESS DIRECTIVE:\n"
            f"The user goes by the following preferred name(s) / callsign(s): {name_display}.\n"
            f"{frequency_guideline}\n"
            f"{variation_instruction}\n"
        )
        return directive

    def add_dictionary_term(self, term: str, phonetic_guide: str, category: str = "name") -> Dict[str, Any]:
        """Inserts or updates a custom lexicon entry for STT/TTS phonetic biasing."""
        term_clean = str(term).strip()
        phonetic_clean = str(phonetic_guide).strip()
        cat_clean = (category or "name").strip().lower()

        if not term_clean or not phonetic_clean:
            return {
                "status": "error",
                "message": "Both term and phonetic guide must be non-empty."
            }

        with self._lock:
            conn = self._get_connection()
            with conn:
                cursor = conn.execute("""
                    INSERT INTO custom_dictionary (term, phonetic_guide, category, created_at)
                    VALUES (?, ?, ?, CURRENT_TIMESTAMP)
                    ON CONFLICT(term) DO UPDATE SET
                        phonetic_guide = excluded.phonetic_guide,
                        category = excluded.category;
                """, (term_clean, phonetic_clean, cat_clean))
                term_id = cursor.lastrowid

            if not term_id or cursor.rowcount == 0:
                row = conn.execute("SELECT id FROM custom_dictionary WHERE term = ? COLLATE NOCASE", (term_clean,)).fetchone()
                term_id = row["id"] if row else 0

        logger.info(f"[USER MEMORY] Stored lexicon term '{term_clean}' -> '{phonetic_clean}' ({cat_clean})")
        return {
            "status": "success",
            "id": term_id,
            "term": term_clean,
            "phonetic_guide": phonetic_clean,
            "category": cat_clean,
            "message": f"Added term '{term_clean}' with phonetic guide '{phonetic_clean}'."
        }

    def remove_dictionary_term(self, term: str) -> Dict[str, Any]:
        """Removes a term from the custom lexicon dictionary."""
        term_clean = str(term).strip()
        with self._lock:
            conn = self._get_connection()
            with conn:
                cursor = conn.execute("DELETE FROM custom_dictionary WHERE term = ? COLLATE NOCASE;", (term_clean,))
                deleted = cursor.rowcount > 0

        logger.info(f"[USER MEMORY] Removed lexicon term '{term_clean}' (deleted={deleted})")
        return {
            "status": "success" if deleted else "not_found",
            "deleted": deleted,
            "term": term_clean,
            "message": f"Removed dictionary term '{term_clean}'." if deleted else f"Term '{term_clean}' was not found in dictionary."
        }

    def get_all_dictionary_terms(self) -> List[Dict[str, Any]]:
        """Returns all custom lexicon terms ordered alphabetically by term."""
        with self._lock:
            conn = self._get_connection()
            rows = conn.execute("""
                SELECT id, term, phonetic_guide, category, created_at
                FROM custom_dictionary
                ORDER BY term COLLATE NOCASE ASC;
            """).fetchall()
        return [dict(r) for r in rows]

    def build_lexicon_instruction(self) -> str:
        """Constructs a structured pronunciation and transcription guide block for system instructions."""
        terms = self.get_all_dictionary_terms()
        if not terms:
            return ""

        lines = ["\n[CUSTOM USER LEXICON & PRONUNCIATION GUIDE]"]
        lines.append("Use this lexicon to resolve ambiguous audio input (STT) and guide phonetic speech output (TTS):")
        for item in terms:
            lines.append(f"- Term: '{item['term']}' | Phonetic Sound: '{item['phonetic_guide']}' (Type: {item['category']})")
        lines.append("Always use the canonical spelling in text/tool calls, and adhere to the phonetic syllable stress when speaking.\n")
        return "\n".join(lines)

    def close(self):
        """Closes database connection safely."""
        with self._lock:
            if self._conn:
                try:
                    self._conn.close()
                except Exception:
                    pass
                self._conn = None

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.close()

    def __del__(self):
        try:
            self.close()
        except Exception:
            pass



# Default user memory singleton reference with double-checked locking
_MEMORY_SINGLETON: Optional[UserMemory] = None
_MEMORY_INIT_LOCK = threading.Lock()
_default_memory = _MEMORY_SINGLETON


def get_user_memory() -> UserMemory:
    """Double-checked locking singleton for UserMemory."""
    global _MEMORY_SINGLETON, _default_memory
    if _MEMORY_SINGLETON is None:
        with _MEMORY_INIT_LOCK:
            if _MEMORY_SINGLETON is None:
                _MEMORY_SINGLETON = UserMemory()
                _default_memory = _MEMORY_SINGLETON
    return _MEMORY_SINGLETON



def add_dictionary_term(term: str, phonetic_guide: str, category: str = "name") -> Dict[str, Any]:
    return get_user_memory().add_dictionary_term(term=term, phonetic_guide=phonetic_guide, category=category)


def remove_dictionary_term(term: str) -> Dict[str, Any]:
    return get_user_memory().remove_dictionary_term(term=term)


def get_all_dictionary_terms() -> List[Dict[str, Any]]:
    return get_user_memory().get_all_dictionary_terms()


def build_lexicon_instruction() -> str:
    return get_user_memory().build_lexicon_instruction()

