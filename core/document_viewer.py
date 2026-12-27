"""
core/document_viewer.py - Unified Document Hub Backend & Native HTML Renderers

Provides safe, path-traversal-hardened listing, metadata extraction, deletion,
and rich zero-dependency HTML rendering for Soleneth's 4 document libraries:
  - Dossiers (`data/dossiers/*.md`)
  - DOCX     (`data/docx/*.docx`)
  - PPTX     (`data/pptx/*.pptx`)
  - XLSX     (`data/xlsx/*.xlsx`, `.csv`)

All user/document strings are strictly HTML-escaped before rendering so WebView2
previews and `window.print()` PDF exports remain XSS-safe and print-ready.
"""

from __future__ import annotations

import base64
import csv
import datetime
import html
import json
import os
import re
import threading
import time
from collections import OrderedDict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import quote
import secrets

from core.logger import get_logger
from core.paths import user_data_path

logger = get_logger("DocumentViewer")

# Process-wide state tracking whichever document is currently open in the Documents viewer panel
_ACTIVE_VIEWER_DOC: Optional[Dict[str, str]] = None
_DRIVE_SYNC_LEDGER_LOCK = threading.RLock()
DRIVE_SYNC_LEDGER_FILENAME = "drive_sync_ledger.json"
DRIVE_SYNC_LEDGER_SCHEMA_VERSION = 2

# Lazy loopback-only HTTP server for streaming local PDFs into Edge WebView2's native PDF viewer
_PDF_SERVER_LOCK = threading.RLock()
_PDF_SERVER: Optional[ThreadingHTTPServer] = None
_PDF_SERVER_PORT: int = 0
_PDF_TOKEN_MAP: "OrderedDict[str, str]" = OrderedDict()
_PDF_PATH_TO_TOKEN: Dict[str, str] = {}
_PDF_TOKEN_CACHE_LIMIT = 64


class _LocalPdfRequestHandler(BaseHTTPRequestHandler):
    """Serves token-authorized local PDF files strictly on 127.0.0.1 for in-app viewing."""

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return

    def _resolve_authorized_path(self) -> Optional[str]:
        parts = self.path.split("?", 1)[0].split("/")
        # Expected: /pdf/<token> or /pdf/<token>/<filename>
        if len(parts) < 3 or parts[1] != "pdf":
            return None
        token = parts[2].strip()
        if not token:
            return None
        with _PDF_SERVER_LOCK:
            fp = _PDF_TOKEN_MAP.get(token)
        if not fp or not os.path.isfile(fp):
            return None
        return fp

    def _send_pdf_headers(self, filepath: str, content_len: int) -> None:
        base_name = os.path.basename(filepath)
        ascii_name = re.sub(r'[^A-Za-z0-9._ -]+', '_', base_name).strip() or "document.pdf"
        self.send_response(200)
        self.send_header("Content-Type", "application/pdf")
        self.send_header("Content-Disposition", f'inline; filename="{ascii_name}"')
        self.send_header("Content-Length", str(content_len))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()

    def do_HEAD(self) -> None:  # noqa: N802
        fp = self._resolve_authorized_path()
        if not fp:
            self.send_response(404)
            self.end_headers()
            return
        try:
            self._send_pdf_headers(fp, os.path.getsize(fp))
        except OSError:
            self.send_response(404)
            self.end_headers()

    def do_GET(self) -> None:  # noqa: N802
        fp = self._resolve_authorized_path()
        if not fp:
            self.send_response(404)
            self.end_headers()
            return
        try:
            with open(fp, "rb") as fh:
                data = fh.read()
            self._send_pdf_headers(fp, len(data))
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            return
        except OSError:
            try:
                self.send_response(404)
                self.end_headers()
            except Exception:
                pass


def _ensure_local_pdf_server() -> int:
    """Starts the ephemeral 127.0.0.1 PDF server lazily if not already running and returns its port."""
    global _PDF_SERVER, _PDF_SERVER_PORT
    with _PDF_SERVER_LOCK:
        if _PDF_SERVER is not None and _PDF_SERVER_PORT:
            return _PDF_SERVER_PORT
        server = ThreadingHTTPServer(("127.0.0.1", 0), _LocalPdfRequestHandler)
        server.daemon_threads = True
        port = int(server.server_address[1])
        thread = threading.Thread(
            target=server.serve_forever,
            name="SolenethLocalPdfServer",
            daemon=True,
        )
        thread.start()
        _PDF_SERVER = server
        _PDF_SERVER_PORT = port
        logger.info("[DOC_VIEWER] Started loopback PDF viewer server on 127.0.0.1:%d", port)
        return port


def register_local_pdf_url(filepath: str) -> str:
    """Registers a local PDF file path with an unguessable loopback token and returns its HTTP URL."""
    abs_fp = os.path.abspath(filepath or "")
    if not abs_fp or not os.path.isfile(abs_fp):
        raise FileNotFoundError(f"PDF file not found: {filepath}")
    port = _ensure_local_pdf_server()
    norm_key = os.path.normcase(abs_fp)
    with _PDF_SERVER_LOCK:
        existing_token = _PDF_PATH_TO_TOKEN.get(norm_key)
        if existing_token and existing_token in _PDF_TOKEN_MAP:
            _PDF_TOKEN_MAP.move_to_end(existing_token)
            token = existing_token
        else:
            token = secrets.token_urlsafe(24)
            _PDF_TOKEN_MAP[token] = abs_fp
            _PDF_PATH_TO_TOKEN[norm_key] = token
            while len(_PDF_TOKEN_MAP) > _PDF_TOKEN_CACHE_LIMIT:
                evicted_tok, evicted_fp = _PDF_TOKEN_MAP.popitem(last=False)
                evicted_key = os.path.normcase(evicted_fp)
                if _PDF_PATH_TO_TOKEN.get(evicted_key) == evicted_tok:
                    _PDF_PATH_TO_TOKEN.pop(evicted_key, None)
    return f"http://127.0.0.1:{port}/pdf/{token}/{quote(os.path.basename(abs_fp))}"


def shutdown_local_pdf_server() -> None:
    """Stops the loopback PDF viewer server and clears registered tokens."""
    global _PDF_SERVER, _PDF_SERVER_PORT
    with _PDF_SERVER_LOCK:
        srv = _PDF_SERVER
        _PDF_SERVER = None
        _PDF_SERVER_PORT = 0
        _PDF_TOKEN_MAP.clear()
        _PDF_PATH_TO_TOKEN.clear()
    if srv is not None:
        try:
            srv.shutdown()
            srv.server_close()
        except Exception:
            pass


def find_matching_lecture_spec(filename: str = "", category: str = "pptx") -> Optional[str]:
    """
    Finds the exact `outputs/<job_id>/lecture_spec.json` corresponding to a given compiled `.pptx`/`.docx`
    filename (or the most recently modified live `lecture_spec.json` whose compiled artifact still exists in
    `data/pptx/` or `data/docx/`). Prevents accidentally reviving deleted older presentation builds.
    """
    outputs_root = os.path.abspath(user_data_path("outputs"))
    if not os.path.isdir(outputs_root):
        return None

    target_base = os.path.basename(str(filename or "").strip()).lower()
    live_pptx = set()
    live_docx = set()
    pptx_dir = os.path.abspath(user_data_path("data", "pptx"))
    docx_dir = os.path.abspath(user_data_path("data", "docx"))
    if os.path.isdir(pptx_dir):
        live_pptx = {f.lower() for f in os.listdir(pptx_dir) if f.lower().endswith(".pptx")}
    if os.path.isdir(docx_dir):
        live_docx = {f.lower() for f in os.listdir(docx_dir) if f.lower().endswith(".docx")}

    exact_match: Optional[str] = None
    live_candidates: List[Tuple[float, str]] = []
    all_candidates: List[Tuple[float, str]] = []

    for job_name in os.listdir(outputs_root):
        job_dir = os.path.join(outputs_root, job_name)
        if not os.path.isdir(job_dir):
            continue
        spec_fp = os.path.join(job_dir, "lecture_spec.json")
        if not os.path.isfile(spec_fp):
            continue
        spec_mtime = os.path.getmtime(spec_fp)
        all_candidates.append((spec_mtime, spec_fp))

        job_files = {f.lower() for f in os.listdir(job_dir) if os.path.isfile(os.path.join(job_dir, f))}
        if target_base and target_base in job_files:
            exact_match = spec_fp
            break
        if (job_files & live_pptx) or (job_files & live_docx):
            live_candidates.append((spec_mtime, spec_fp))

    if exact_match:
        return exact_match
    if live_candidates:
        live_candidates.sort(key=lambda x: x[0], reverse=True)
        return live_candidates[0][1]
    if all_candidates and not target_base:
        all_candidates.sort(key=lambda x: x[0], reverse=True)
        return all_candidates[0][1]
    return None


def set_active_viewer_document(
    category: str,
    filename: str,
    file_path: str,
    title: str = "",
) -> Dict[str, str]:
    """Records the document currently open in Soleneth's Documents viewer panel so Soleneth knows what 'this file' refers to."""
    global _ACTIVE_VIEWER_DOC
    cat = normalize_category(category)
    linked_spec = find_matching_lecture_spec(filename, cat) if cat in ("pptx", "docx") else None
    _ACTIVE_VIEWER_DOC = {
        "category": cat,
        "filename": os.path.basename(filename),
        "file_path": os.path.abspath(file_path),
        "title": title or _clean_title_from_filename(filename),
        "lecture_spec_path": linked_spec or "",
    }
    return dict(_ACTIVE_VIEWER_DOC)


def clear_active_viewer_document(filename: Optional[str] = None) -> None:
    """Clears the active viewer document (or only if it matches `filename`)."""
    global _ACTIVE_VIEWER_DOC
    if _ACTIVE_VIEWER_DOC is None:
        return
    if filename is None or _ACTIVE_VIEWER_DOC.get("filename") == os.path.basename(filename):
        _ACTIVE_VIEWER_DOC = None


def get_active_viewer_document() -> Optional[Dict[str, str]]:
    """Returns the currently open viewer document if it still exists on disk."""
    global _ACTIVE_VIEWER_DOC
    if not _ACTIVE_VIEWER_DOC:
        return None
    fp = _ACTIVE_VIEWER_DOC.get("file_path") or ""
    if not fp or not os.path.isfile(fp):
        _ACTIVE_VIEWER_DOC = None
        return None
    return dict(_ACTIVE_VIEWER_DOC)


def format_active_viewer_context() -> str:
    """Formats a concise 1-line grounding block for Tier 1 / Tier 2 when a document is open in the viewer."""
    doc = get_active_viewer_document()
    if not doc:
        return ""
    spec_part = f" | linked_lecture_spec: {doc['lecture_spec_path']}" if doc.get("lecture_spec_path") else ""
    return (
        f"[ACTIVE DOCUMENT OPEN IN VIEWER: category={doc['category']} | filename='{doc['filename']}' | "
        f"path='{doc['file_path']}'{spec_part} — If the user asks to edit, revise, fix a slide/section, or sync "
        f"'this file' / 'the presentation' / 'the handout' / 'the spreadsheet', target THIS exact document and its linked_lecture_spec!]"
    )


_ACTIVE_VIEWER_CTX_RE = re.compile(
    r"^\s*\[ACTIVE DOCUMENT OPEN IN VIEWER:[^\]]*\]\s*",
    re.IGNORECASE,
)


def strip_active_viewer_context(text: Optional[str]) -> str:
    """Removes any leading `[ACTIVE DOCUMENT OPEN IN VIEWER: ...]` grounding header."""
    raw = str(text or "")
    if not raw:
        return ""
    return _ACTIVE_VIEWER_CTX_RE.sub("", raw, count=1).strip()

DOC_CATEGORIES: Dict[str, Dict[str, Any]] = {
    "dossiers": {
        "subdir": ("data", "dossiers"),
        "extensions": (".md",),
        "label": "Dossiers",
        "singular": "Dossier",
        "plural": "Dossiers",
    },
    "docx": {
        "subdir": ("data", "docx"),
        "extensions": (".docx",),
        "label": "DOCX",
        "singular": "Word Doc",
        "plural": "Word Docs",
    },
    "pptx": {
        "subdir": ("data", "pptx"),
        "extensions": (".pptx",),
        "label": "PPTX",
        "singular": "Presentation",
        "plural": "Presentations",
    },
    "xlsx": {
        "subdir": ("data", "xlsx"),
        "extensions": (".xlsx", ".xlsm", ".csv"),
        "label": "XLSX",
        "singular": "Spreadsheet",
        "plural": "Spreadsheets",
    },
    "pdf": {
        "subdir": ("data", "pdf"),
        "extensions": (".pdf",),
        "label": "PDF",
        "singular": "PDF",
        "plural": "PDFs",
    },
}


def normalize_category(category: str) -> str:
    cat = str(category or "dossiers").strip().lower()
    if cat in ("doc", "docs", "word"):
        return "docx"
    if cat in ("ppt", "slides", "presentation", "presentations"):
        return "pptx"
    if cat in ("xls", "excel", "sheets", "spreadsheet", "spreadsheets", "csv"):
        return "xlsx"
    if cat in ("pdf", "pdfs"):
        return "pdf"
    if cat in DOC_CATEGORIES:
        return cat
    return "dossiers"


def get_category_dir(category: str, ensure_exists: bool = True) -> str:
    cat = normalize_category(category)
    target = os.path.abspath(user_data_path(*DOC_CATEGORIES[cat]["subdir"]))
    if ensure_exists:
        os.makedirs(target, exist_ok=True)
    return target


def safe_document_path(category: str, filename: str) -> Optional[str]:
    """Resolves a filename strictly inside `data/<category>/` with path-traversal protection."""
    cat = normalize_category(category)
    raw = str(filename or "").strip()
    if not raw or "/" in raw or "\\" in raw or ".." in raw:
        return None
    base_dir = get_category_dir(cat, ensure_exists=True)
    candidate = os.path.abspath(os.path.join(base_dir, os.path.basename(raw)))
    try:
        if os.path.commonpath([base_dir, candidate]) != base_dir:
            return None
    except ValueError:
        return None
    allowed_exts = DOC_CATEGORIES[cat]["extensions"]
    if not any(candidate.lower().endswith(ext) for ext in allowed_exts):
        return None
    return candidate


def _get_drive_sync_ledger_path() -> str:
    """Returns the resolved path to the Google Drive document sync ledger."""
    return os.path.abspath(user_data_path("data", DRIVE_SYNC_LEDGER_FILENAME))


def _drive_sync_key(category: str, filename: str) -> str:
    return f"{normalize_category(category)}::{os.path.basename(str(filename or '').strip())}"


def _utc_iso_from_ts(ts: float) -> str:
    """Returns an ISO-8601 UTC string (`YYYY-MM-DDTHH:MM:SSZ`) for `ts > 0`, else empty string."""
    try:
        val = float(ts or 0.0)
    except (TypeError, ValueError):
        return ""
    if val <= 0.0:
        return ""
    return datetime.datetime.fromtimestamp(val, tz=datetime.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def parse_drive_sync_ledger_payload(raw: Any) -> Dict[str, Any]:
    """
    Normalizes a Drive sync ledger payload into the v2 timestamped envelope:
      {"schema_version": 2, "updated_at": <float>, "updated_at_utc": <str>, "entries": {...}}
    Accepts bytes, str, or dict, and remains backwards-compatible with legacy v1 flat dicts.
    """
    data: Any = raw
    if isinstance(raw, (bytes, bytearray)):
        try:
            data = json.loads(raw.decode("utf-8"))
        except Exception:
            data = {}
    elif isinstance(raw, str):
        try:
            data = json.loads(raw)
        except Exception:
            data = {}

    if not isinstance(data, dict):
        return {
            "schema_version": DRIVE_SYNC_LEDGER_SCHEMA_VERSION,
            "updated_at": 0.0,
            "updated_at_utc": "",
            "entries": {},
        }

    is_v2 = isinstance(data.get("entries"), dict)
    raw_entries = data["entries"] if is_v2 else data
    entries: Dict[str, Dict[str, Any]] = {
        str(k): dict(v)
        for k, v in raw_entries.items()
        if isinstance(v, dict)
    }

    updated_at = 0.0
    updated_at_utc = ""
    if is_v2:
        raw_ts = data.get("updated_at")
        if raw_ts is not None:
            try:
                parsed_ts = float(raw_ts)
                if parsed_ts > 0.0:
                    updated_at = parsed_ts
            except (TypeError, ValueError):
                pass
        raw_utc = str(data.get("updated_at_utc") or "").strip()
        if raw_utc:
            updated_at_utc = raw_utc
            if updated_at <= 0.0:
                try:
                    updated_at = datetime.datetime.fromisoformat(raw_utc.replace("Z", "+00:00")).timestamp()
                except Exception:
                    updated_at = 0.0

    if updated_at <= 0.0 and entries:
        synced_times = []
        for e in entries.values():
            try:
                synced_times.append(float(e.get("synced_at") or 0.0))
            except (TypeError, ValueError):
                pass
        if synced_times:
            updated_at = max(synced_times)

    if not updated_at_utc and updated_at > 0.0:
        updated_at_utc = _utc_iso_from_ts(updated_at)

    return {
        "schema_version": DRIVE_SYNC_LEDGER_SCHEMA_VERSION,
        "updated_at": updated_at,
        "updated_at_utc": updated_at_utc,
        "entries": entries,
    }


def get_drive_sync_ledger_envelope(ledger_path: Optional[str] = None) -> Dict[str, Any]:
    """Loads the persisted timestamped Drive sync ledger envelope safely."""
    target_path = os.path.abspath(ledger_path) if ledger_path else _get_drive_sync_ledger_path()
    with _DRIVE_SYNC_LEDGER_LOCK:
        if not os.path.isfile(target_path):
            return {
                "schema_version": DRIVE_SYNC_LEDGER_SCHEMA_VERSION,
                "updated_at": 0.0,
                "updated_at_utc": "",
                "entries": {},
            }
        try:
            with open(target_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            env = parse_drive_sync_ledger_payload(data)
            if env["updated_at"] <= 0.0 and env["entries"]:
                try:
                    mtime = float(os.path.getmtime(target_path))
                except OSError:
                    mtime = 0.0
                if mtime > 0.0:
                    env["updated_at"] = mtime
                    env["updated_at_utc"] = _utc_iso_from_ts(mtime)
            return env
        except Exception as e:
            logger.warning(f"[DOC_VIEWER] Failed reading Drive sync ledger: {e}")
            return {
                "schema_version": DRIVE_SYNC_LEDGER_SCHEMA_VERSION,
                "updated_at": 0.0,
                "updated_at_utc": "",
                "entries": {},
            }


def save_drive_sync_ledger_envelope(envelope: Dict[str, Any], ledger_path: Optional[str] = None) -> Dict[str, Any]:
    """Atomically persists a normalized v2 Drive sync ledger envelope preserving its timestamp."""
    normalized = parse_drive_sync_ledger_payload(envelope)
    target_path = os.path.abspath(ledger_path) if ledger_path else _get_drive_sync_ledger_path()
    parent_dir = os.path.dirname(target_path)
    tmp_path = f"{target_path}.tmp.{os.getpid()}.{threading.get_ident()}"
    with _DRIVE_SYNC_LEDGER_LOCK:
        os.makedirs(parent_dir, exist_ok=True)
        try:
            with open(tmp_path, "w", encoding="utf-8") as f:
                json.dump(normalized, f, indent=2, ensure_ascii=False, sort_keys=True)
            os.replace(tmp_path, target_path)
        finally:
            if os.path.exists(tmp_path):
                try:
                    os.remove(tmp_path)
                except OSError:
                    pass
    return normalized


def _load_drive_sync_ledger(ledger_path: Optional[str] = None) -> Dict[str, Dict[str, Any]]:
    """Loads the persisted document sync ledger entries safely (returning `{}` if missing or corrupt)."""
    return dict(get_drive_sync_ledger_envelope(ledger_path=ledger_path)["entries"])


def _save_drive_sync_ledger(
    entries: Dict[str, Dict[str, Any]],
    *,
    updated_at: Optional[float] = None,
    ledger_path: Optional[str] = None,
) -> Dict[str, Any]:
    """Atomically persists the document sync ledger wrapped in a monotonically timestamped v2 envelope."""
    with _DRIVE_SYNC_LEDGER_LOCK:
        if updated_at is None:
            prev_ts = float(get_drive_sync_ledger_envelope(ledger_path=ledger_path).get("updated_at") or 0.0)
            ts = max(time.time(), prev_ts + 0.001)
        else:
            ts = float(updated_at)
        envelope = {
            "schema_version": DRIVE_SYNC_LEDGER_SCHEMA_VERSION,
            "updated_at": ts,
            "updated_at_utc": _utc_iso_from_ts(ts),
            "entries": entries,
        }
        return save_drive_sync_ledger_envelope(envelope, ledger_path=ledger_path)


def reconcile_drive_sync_ledger_envelopes(
    local_env: Dict[str, Any],
    remote_env: Optional[Dict[str, Any]],
) -> Tuple[str, Dict[str, Any]]:
    """
    Compares local and remote `drive_sync_ledger.json` envelopes by timestamp to pick the Source of Truth.
    Returns `(action, chosen_envelope)` where `action` is `'pull'`, `'push'`, or `'noop'`.
    """
    local_norm = parse_drive_sync_ledger_payload(local_env)
    if remote_env is None:
        if local_norm["updated_at"] > 0.0 or local_norm["entries"]:
            if local_norm["updated_at"] <= 0.0:
                now = time.time()
                local_norm["updated_at"] = now
                local_norm["updated_at_utc"] = _utc_iso_from_ts(now)
            return ("push", local_norm)
        return ("noop", local_norm)

    remote_norm = parse_drive_sync_ledger_payload(remote_env)
    local_ts = float(local_norm["updated_at"] or 0.0)
    remote_ts = float(remote_norm["updated_at"] or 0.0)

    if remote_ts > local_ts + 0.001:
        return ("pull", remote_norm)
    if local_ts > remote_ts + 0.001:
        return ("push", local_norm)

    # Tie-breaker (within 1 ms)
    if remote_norm["entries"] == local_norm["entries"]:
        return ("noop", local_norm)
    if remote_norm["entries"] and not local_norm["entries"]:
        return ("pull", remote_norm)
    if local_norm["entries"] and not remote_norm["entries"]:
        return ("push", local_norm)
    return ("pull", remote_norm)


def get_drive_sync_entry(category: str, filename: str) -> Optional[Dict[str, Any]]:
    """Returns the persisted Drive sync record for `(category, filename)`, if present."""
    key = _drive_sync_key(category, filename)
    entry = _load_drive_sync_ledger().get(key)
    return dict(entry) if isinstance(entry, dict) else None


def record_drive_sync(
    category: str,
    filename: str,
    *,
    drive_file_id: str,
    drive_url: str,
    drive_folder: str = "",
    drive_title: str = "",
    file_path: Optional[str] = None,
) -> Dict[str, Any]:
    """Records a successful Google Drive sync for a document under `(category, filename)`."""
    cat = normalize_category(category)
    base_name = os.path.basename(str(filename or "").strip())
    resolved_fp = os.path.abspath(os.path.expanduser(file_path)) if file_path else safe_document_path(cat, base_name)
    synced_mtime = 0.0
    synced_size: Optional[int] = None
    if resolved_fp and os.path.isfile(resolved_fp):
        try:
            st = os.stat(resolved_fp)
            synced_mtime = float(st.st_mtime)
            synced_size = int(st.st_size)
        except OSError:
            pass

    entry: Dict[str, Any] = {
        "category": cat,
        "filename": base_name,
        "drive_file_id": str(drive_file_id or "").strip(),
        "drive_url": str(drive_url or "").strip(),
        "drive_folder": str(drive_folder or "").strip(),
        "drive_title": str(drive_title or "").strip(),
        "synced_mtime": synced_mtime,
        "synced_size": synced_size,
        "synced_at": time.time(),
    }
    key = _drive_sync_key(cat, base_name)
    with _DRIVE_SYNC_LEDGER_LOCK:
        ledger = _load_drive_sync_ledger()
        ledger[key] = entry
        _save_drive_sync_ledger(ledger)
    return dict(entry)


def record_drive_sync_for_path(
    file_path: str,
    *,
    drive_file_id: str,
    drive_url: str,
    drive_folder: str = "",
    drive_title: str = "",
) -> Optional[Dict[str, Any]]:
    """Records a Drive sync if `file_path` resides directly inside one of Soleneth's 4 document directories."""
    raw_fp = str(file_path or "").strip()
    if not raw_fp:
        return None
    abs_fp = os.path.abspath(os.path.expanduser(raw_fp))
    doc_dir = os.path.normcase(os.path.dirname(abs_fp))
    for cat in DOC_CATEGORIES:
        cat_dir = os.path.normcase(os.path.abspath(get_category_dir(cat, ensure_exists=False)))
        if doc_dir == cat_dir:
            return record_drive_sync(
                cat,
                os.path.basename(abs_fp),
                drive_file_id=drive_file_id,
                drive_url=drive_url,
                drive_folder=drive_folder,
                drive_title=drive_title,
                file_path=abs_fp,
            )
    return None


def remove_drive_sync_entry(category: str, filename: str) -> None:
    """Removes a document's entry from the Drive sync ledger after local deletion."""
    key = _drive_sync_key(category, filename)
    with _DRIVE_SYNC_LEDGER_LOCK:
        ledger = _load_drive_sync_ledger()
        if key in ledger:
            del ledger[key]
            _save_drive_sync_ledger(ledger)


def rename_drive_sync_entry(category: str, old_filename: str, new_filename: str) -> None:
    """Migrates a ledger entry to the new filename after rename, keeping old synced_mtime so it marks outdated."""
    cat = normalize_category(category)
    old_key = _drive_sync_key(cat, old_filename)
    new_base = os.path.basename(str(new_filename or "").strip())
    new_key = _drive_sync_key(cat, new_base)
    with _DRIVE_SYNC_LEDGER_LOCK:
        ledger = _load_drive_sync_ledger()
        entry = ledger.pop(old_key, None)
        if isinstance(entry, dict):
            updated = dict(entry)
            updated["category"] = cat
            updated["filename"] = new_base
            ledger[new_key] = updated
            _save_drive_sync_ledger(ledger)


def compute_drive_sync_fields(
    category: str,
    filename: str,
    current_mtime: float,
    current_size: Optional[int] = None,
    ledger_entries: Optional[Dict[str, Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Computes `drive_synced`, `drive_sync_state` (`unsynced`/`synced`/`outdated`), and Drive link metadata."""
    entries = ledger_entries if isinstance(ledger_entries, dict) else _load_drive_sync_ledger()
    entry = entries.get(_drive_sync_key(category, filename))
    if not isinstance(entry, dict):
        return {
            "drive_synced": False,
            "drive_sync_state": "unsynced",
            "drive_file_id": "",
            "drive_url": "",
            "drive_folder": "",
            "drive_synced_at": 0.0,
        }

    drive_file_id = str(entry.get("drive_file_id") or "").strip()
    drive_url = str(entry.get("drive_url") or "").strip()
    if not drive_file_id and not drive_url:
        return {
            "drive_synced": False,
            "drive_sync_state": "unsynced",
            "drive_file_id": "",
            "drive_url": "",
            "drive_folder": "",
            "drive_synced_at": 0.0,
        }

    synced_mtime = float(entry.get("synced_mtime") or 0.0)
    cur_mtime = float(current_mtime or 0.0)
    mtime_unchanged = abs(cur_mtime - synced_mtime) <= 1.5

    synced_size = entry.get("synced_size")
    size_unchanged = True
    if isinstance(current_size, int) and isinstance(synced_size, int):
        size_unchanged = current_size == synced_size

    state = "synced" if (mtime_unchanged and size_unchanged) else "outdated"
    return {
        "drive_synced": True,
        "drive_sync_state": state,
        "drive_file_id": drive_file_id,
        "drive_url": drive_url,
        "drive_folder": str(entry.get("drive_folder") or "").strip(),
        "drive_synced_at": float(entry.get("synced_at") or 0.0),
    }


def _format_size(num_bytes: int) -> str:
    if num_bytes < 1024:
        return f"{num_bytes} B"
    if num_bytes < 1024 * 1024:
        return f"{num_bytes / 1024:.1f} KB"
    return f"{num_bytes / (1024 * 1024):.2f} MB"


def _clean_title_from_filename(filename: str) -> str:
    stem = os.path.splitext(filename)[0]
    stem = re.sub(r"^\d{8}_\d{6}_", "", stem)
    return stem.replace("_", " ").strip() or filename


def _extract_datetime_from_file(filepath: str, filename: str) -> Tuple[str, str, float]:
    mtime = os.path.getmtime(filepath)
    m = re.match(r"^(\d{4})(\d{2})(\d{2})_(\d{2})(\d{2})(\d{2})_", filename)
    if m:
        date_str = f"{m.group(1)}-{m.group(2)}-{m.group(3)}"
        time_str = f"{m.group(4)}:{m.group(5)}:{m.group(6)}"
    else:
        lt = time.localtime(mtime)
        date_str = time.strftime("%Y-%m-%d", lt)
        time_str = time.strftime("%H:%M:%S", lt)
    return date_str, time_str, mtime


def _quick_office_summary(category: str, filepath: str) -> Tuple[str, str]:
    """Returns `(preview_text, badge_meta)` quickly for sidebar cards."""
    size_str = _format_size(os.path.getsize(filepath))
    try:
        if category == "docx":
            import docx
            d = docx.Document(filepath)
            first_line = ""
            for p in d.paragraphs:
                t = (p.text or "").strip()
                if t:
                    first_line = t[:120]
                    break
            meta = f"{len(d.paragraphs)} paras · {len(d.tables)} tables · {size_str}"
            return first_line or "Microsoft Word Document (.docx)", meta

        if category == "pptx":
            from pptx import Presentation
            prs = Presentation(filepath)
            first_title = ""
            if len(prs.slides) > 0:
                for sh in prs.slides[0].shapes:
                    if getattr(sh, "has_text_frame", False):
                        t = (sh.text_frame.text or "").strip().splitlines()
                        if t:
                            first_title = t[0][:120]
                            break
            meta = f"{len(prs.slides)} slides · {size_str}"
            return first_title or "PowerPoint Presentation (.pptx)", meta

        if category == "xlsx":
            if filepath.lower().endswith(".csv"):
                with open(filepath, "r", encoding="utf-8", errors="replace") as cf:
                    row_cnt = sum(1 for _ in cf)
                return "Comma-Separated Values (.csv)", f"{row_cnt} rows · {size_str}"
            import openpyxl
            wb = openpyxl.load_workbook(filepath, read_only=True, data_only=True)
            sheets = list(wb.sheetnames)
            wb.close()
            preview = f"Sheets: {', '.join(sheets[:4])}" + ("…" if len(sheets) > 4 else "")
            meta = f"{len(sheets)} sheet{'s' if len(sheets) != 1 else ''} · {size_str}"
            return preview or "Excel Workbook (.xlsx)", meta

        if category == "pdf":
            page_count = 0
            is_scanned = False
            first_line = ""
            try:
                from core.project_service import ProjectService
                pmeta = ProjectService.inspect_pdf_metadata(filepath)
                page_count = int(pmeta.get("page_count") or 0)
                is_scanned = bool(pmeta.get("is_scanned"))
                if not is_scanned:
                    extracted = ProjectService.extract_file_text(filepath) or ""
                    for ln in extracted.splitlines():
                        s = ln.strip()
                        if s:
                            first_line = s[:120]
                            break
            except Exception:
                import pypdf
                reader = pypdf.PdfReader(filepath)
                page_count = len(reader.pages)
            if page_count > 0:
                kind_lbl = "Scanned PDF" if is_scanned else "PDF"
                meta = f"{page_count} page{'s' if page_count != 1 else ''} · {kind_lbl} · {size_str}"
            else:
                meta = f"PDF · {size_str}"
            preview = first_line or ("Scanned PDF document" if is_scanned else "Portable Document Format (.pdf)")
            return preview, meta
    except Exception as e:
        logger.debug(f"[DOC_VIEWER] Quick summary fallback for {filepath}: {e}")
    return f"{category.upper()} document", size_str


def list_documents(category: str = "dossiers", query: Optional[str] = None) -> List[Dict[str, Any]]:
    """Lists all documents in the selected category folder, newest first."""
    cat = normalize_category(category)
    ledger = _load_drive_sync_ledger()
    if cat == "dossiers":
        from tools.dossier_exporter import list_dossiers
        items = list_dossiers(query=query)
        for it in items:
            it["doc_type"] = "dossiers"
            it["meta_summary"] = f"{it.get('word_count', 0)} words · {str(it.get('category', 'general')).upper()}"
            fname = str(it.get("filename") or "")
            fpath = safe_document_path("dossiers", fname)
            cur_size = os.path.getsize(fpath) if fpath and os.path.isfile(fpath) else None
            it.update(
                compute_drive_sync_fields(
                    "dossiers",
                    fname,
                    float(it.get("mtime") or 0.0),
                    current_size=cur_size,
                    ledger_entries=ledger,
                )
            )
        return items

    folder = get_category_dir(cat, ensure_exists=True)
    allowed_exts = DOC_CATEGORIES[cat]["extensions"]
    q = str(query or "").strip().lower()
    results: List[Dict[str, Any]] = []

    for fname in os.listdir(folder):
        if not any(fname.lower().endswith(ext) for ext in allowed_exts):
            continue
        fpath = os.path.join(folder, fname)
        if not os.path.isfile(fpath):
            continue
        title = _clean_title_from_filename(fname)
        date_str, time_str, mtime = _extract_datetime_from_file(fpath, fname)
        preview, meta_summary = _quick_office_summary(cat, fpath)
        if q and not (q in title.lower() or q in fname.lower() or q in preview.lower()):
            continue
        size_bytes = os.path.getsize(fpath)
        results.append({
            "doc_type": cat,
            "filename": fname,
            "file_path": fpath,
            "title": title,
            "preview": preview,
            "date": date_str,
            "time": time_str,
            "mtime": mtime,
            "size_bytes": size_bytes,
            "meta_summary": meta_summary,
            "category": cat.upper(),
            **compute_drive_sync_fields(
                cat,
                fname,
                mtime,
                current_size=size_bytes,
                ledger_entries=ledger,
            ),
        })

    results.sort(key=lambda x: x.get("mtime", 0), reverse=True)
    return results


def _render_docx_to_html(filepath: str) -> Tuple[str, str, str]:
    """Renders a `.docx` file to clean, print-ready HTML + plain text copy + meta summary."""
    import docx
    from docx.oxml.table import CT_Tbl
    from docx.oxml.text.paragraph import CT_P
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    doc = docx.Document(filepath)
    parts: List[str] = ['<div class="doc-word-root">']
    plain_lines: List[str] = []
    word_count = 0
    in_list = False

    def _close_list():
        nonlocal in_list
        if in_list:
            parts.append("</ul>")
            in_list = False

    def _render_runs(paragraph) -> str:
        run_html: List[str] = []
        for run in paragraph.runs:
            txt = html.escape(run.text or "")
            if not txt:
                continue
            styles: List[str] = []
            if run.font and run.font.color and run.font.color.rgb:
                styles.append(f"color:#{run.font.color.rgb}")
            if run.bold:
                txt = f"<strong>{txt}</strong>"
            if run.italic:
                txt = f"<em>{txt}</em>"
            if run.underline:
                txt = f"<u>{txt}</u>"
            if styles:
                txt = f'<span style="{";".join(styles)}">{txt}</span>'
            run_html.append(txt)
        return "".join(run_html) if run_html else html.escape(paragraph.text or "")

    # Extract embedded images from paragraph XML if present
    def _extract_para_images(paragraph) -> List[str]:
        imgs: List[str] = []
        try:
            blips = paragraph._element.xpath(".//*[local-name()='blip']")
            for blip in blips:
                r_id = blip.get("{http://schemas.openxmlformats.org/officeDocument/2006/relationships}embed")
                if r_id and r_id in doc.part.related_parts:
                    img_part = doc.part.related_parts[r_id]
                    ctype = getattr(img_part, "content_type", "image/png") or "image/png"
                    if ctype.startswith("image/"):
                        b64 = base64.b64encode(img_part.blob).decode("ascii")
                        imgs.append(f'<div class="doc-img-wrap"><img src="data:{ctype};base64,{b64}" alt="Embedded image" /></div>')
        except Exception:
            pass
        return imgs

    for child in doc.element.body.iterchildren():
        if isinstance(child, CT_P):
            p = Paragraph(child, doc)
            raw_txt = (p.text or "").strip()
            img_tags = _extract_para_images(p)
            if not raw_txt and not img_tags:
                continue
            word_count += len(raw_txt.split())
            if raw_txt:
                plain_lines.append(raw_txt)
            style_name = (p.style.name if p.style else "") or ""
            low_style = style_name.lower()
            inner = _render_runs(p)

            if "list" in low_style or low_style.startswith("bullet"):
                if not in_list:
                    parts.append("<ul>")
                    in_list = True
                parts.append(f"<li>{inner}</li>")
            else:
                _close_list()
                if "heading 1" in low_style or low_style == "title":
                    parts.append(f"<h1>{inner}</h1>")
                elif "heading 2" in low_style or low_style == "subtitle":
                    parts.append(f"<h2>{inner}</h2>")
                elif "heading 3" in low_style:
                    parts.append(f"<h3>{inner}</h3>")
                elif "heading" in low_style:
                    parts.append(f"<h4>{inner}</h4>")
                elif inner.strip():
                    parts.append(f"<p>{inner}</p>")
            for im in img_tags:
                _close_list()
                parts.append(im)

        elif isinstance(child, CT_Tbl):
            _close_list()
            tbl = Table(child, doc)
            if not tbl.rows:
                continue
            parts.append('<div class="dossier-table-wrap"><table class="doc-word-table">')
            for r_i, row in enumerate(tbl.rows):
                tag = "th" if r_i == 0 else "td"
                if r_i == 0:
                    parts.append("<thead><tr>")
                elif r_i == 1:
                    parts.append("<tbody><tr>")
                else:
                    parts.append("<tr>")
                row_vals = []
                for cell in row.cells:
                    c_txt = (cell.text or "").strip()
                    word_count += len(c_txt.split())
                    row_vals.append(c_txt)
                    cell_html = "<br>".join(html.escape(line) for line in c_txt.splitlines()) if c_txt else "&nbsp;"
                    parts.append(f"<{tag}>{cell_html}</{tag}>")
                plain_lines.append(" | ".join(row_vals))
                parts.append("</tr>")
                if r_i == 0:
                    parts.append("</thead>")
            if len(tbl.rows) > 1:
                parts.append("</tbody>")
            parts.append("</table></div>")

    _close_list()
    parts.append("</div>")
    meta = f"{word_count} words · {len(doc.tables)} tables · {_format_size(os.path.getsize(filepath))}"
    return "\n".join(parts), "\n".join(plain_lines), meta


def _render_pptx_to_html(filepath: str) -> Tuple[str, str, str]:
    """
    Renders a `.pptx` deck as true 16:9 proportional visual canvases matching PowerPoint / Google Slides:
    every rectangle, card header, textbox, native table, and embedded chart PNG is positioned at its
    exact `(left%, top%, width%, height%)` coordinates in slide z-order with real `.pptx` fills, borders,
    alignment, and proportional `cqw` typography, plus toggleable Speaker Notes underneath each slide.
    """
    from pptx import Presentation
    from pptx.enum.dml import MSO_FILL
    from pptx.enum.shapes import MSO_AUTO_SHAPE_TYPE, MSO_SHAPE_TYPE
    from pptx.enum.text import PP_ALIGN

    prs = Presentation(filepath)
    total_slides = len(prs.slides)
    slide_w = float(prs.slide_width or 12192000)   # default 13.333 in (960 pt)
    slide_h = float(prs.slide_height or 6858000)   # default 7.5 in
    slide_w_pt = max(360.0, slide_w / 12700.0)
    aspect_ratio = slide_w / max(1.0, slide_h)

    def _safe_rgb_hex(color_format) -> Optional[str]:
        try:
            if color_format is not None and getattr(color_format, "rgb", None) is not None:
                return f"#{color_format.rgb}"
        except Exception:
            pass
        return None

    def _shape_fill_hex(shape) -> Optional[str]:
        try:
            fill = shape.fill
            if fill is not None and fill.type == MSO_FILL.SOLID:
                return _safe_rgb_hex(fill.fore_color)
        except Exception:
            pass
        return None

    def _shape_border_css(shape) -> str:
        try:
            line = shape.line
            if line is not None and line.fill is not None and line.fill.type == MSO_FILL.SOLID:
                col = _safe_rgb_hex(line.color)
                if col:
                    w_pt = (line.width / 12700.0) if getattr(line, "width", None) else 1.0
                    px = max(1.0, min(3.0, w_pt))
                    return f"border:{px:.1f}px solid {col};"
        except Exception:
            pass
        return ""

    def _font_cqw(font_obj, fallback_pt: float = 12.0) -> float:
        pt = fallback_pt
        try:
            if font_obj is not None and font_obj.size is not None:
                pt = float(font_obj.size.pt)
        except Exception:
            pass
        return max(0.75, min(6.0, (pt / slide_w_pt) * 100.0))

    def _align_css(align_val) -> str:
        if align_val == PP_ALIGN.CENTER:
            return "center"
        if align_val == PP_ALIGN.RIGHT:
            return "right"
        if align_val == PP_ALIGN.JUSTIFY:
            return "justify"
        return "left"

    def _render_text_frame_html(tf, default_pt: float = 12.0, default_color: str = "#1e293b") -> Tuple[str, List[str]]:
        p_html: List[str] = []
        raw_lines: List[str] = []
        for p in tf.paragraphs:
            txt_plain = (p.text or "").strip()
            if not txt_plain:
                continue
            raw_lines.append(txt_plain)
            p_align = _align_css(p.alignment)
            p_cqw = _font_cqw(p.font, fallback_pt=default_pt)
            p_color = _safe_rgb_hex(p.font.color) if p.font else None
            p_bold = bool(p.font.bold) if p.font and p.font.bold is not None else False
            p_italic = bool(p.font.italic) if p.font and p.font.italic is not None else False
            sp_after_cqw = 0.35
            try:
                if p.space_after is not None:
                    sp_after_cqw = max(0.0, min(1.8, (float(p.space_after.pt) / slide_w_pt) * 100.0))
            except Exception:
                pass
            ln_sp = 1.18
            try:
                if isinstance(p.line_spacing, (int, float)) and 0.9 <= float(p.line_spacing) <= 2.2:
                    ln_sp = float(p.line_spacing)
            except Exception:
                pass

            runs_out: List[str] = []
            if p.runs:
                for run in p.runs:
                    r_txt = html.escape(run.text or "")
                    if not r_txt:
                        continue
                    r_styles: List[str] = []
                    r_col = _safe_rgb_hex(run.font.color) if run.font else None
                    if r_col:
                        r_styles.append(f"color:{r_col}")
                    if run.font and run.font.size is not None:
                        r_styles.append(f"font-size:{_font_cqw(run.font, default_pt):.3f}cqw")
                    if run.font and run.font.bold:
                        r_styles.append("font-weight:700")
                    if run.font and run.font.italic:
                        r_styles.append("font-style:italic")
                    if run.font and run.font.underline:
                        r_styles.append("text-decoration:underline")
                    if r_styles:
                        runs_out.append(f'<span style="{";".join(r_styles)}">{r_txt}</span>')
                    else:
                        runs_out.append(r_txt)
            inner = "".join(runs_out) if runs_out else html.escape(p.text or "")
            p_styles = [
                f"text-align:{p_align}",
                f"font-size:{p_cqw:.3f}cqw",
                f"line-height:{ln_sp:.2f}",
                f"margin:0 0 {sp_after_cqw:.3f}cqw 0",
                f"color:{p_color or default_color}",
            ]
            if p_bold:
                p_styles.append("font-weight:700")
            if p_italic:
                p_styles.append("font-style:italic")
            p_html.append(f'<div class="doc-pptx-p" style="{";".join(p_styles)}">{inner}</div>')
        return "".join(p_html), raw_lines

    parts: List[str] = [
        '<div class="doc-pptx-deck">',
        '<div class="doc-pptx-controls no-print">'
        f'<span class="doc-pptx-summary">📽️ {total_slides} Slides · True 16:9 Slide Canvas</span>'
        '<label class="doc-notes-toggle"><input type="checkbox" id="togglePptxNotesChk" checked /> Show Speaker Notes</label>'
        '</div>',
    ]
    plain_lines: List[str] = []
    img_count = 0
    tbl_count = 0

    for idx, slide in enumerate(prs.slides, start=1):
        slide_bg = "#ffffff"
        try:
            if slide.background and slide.background.fill and slide.background.fill.type == MSO_FILL.SOLID:
                bg_hex = _safe_rgb_hex(slide.background.fill.fore_color)
                if bg_hex:
                    slide_bg = bg_hex
        except Exception:
            pass

        shape_layers: List[str] = []
        slide_plain: List[str] = []

        for z_idx, sh in enumerate(slide.shapes, start=1):
            try:
                left_pct = (float(sh.left or 0) / slide_w) * 100.0
                top_pct = (float(sh.top or 0) / slide_h) * 100.0
                w_pct = (float(sh.width or 0) / slide_w) * 100.0
                h_pct = (float(sh.height or 0) / slide_h) * 100.0
            except Exception:
                continue
            if w_pct <= 0.05 or h_pct <= 0.05:
                continue

            pos_css = (
                f"left:{left_pct:.3f}%;top:{top_pct:.3f}%;"
                f"width:{w_pct:.3f}%;height:{h_pct:.3f}%;z-index:{z_idx};"
            )

            # 1. Embedded Picture / Chart PNG
            if sh.shape_type == MSO_SHAPE_TYPE.PICTURE:
                try:
                    blob = sh.image.blob
                    ctype = sh.image.content_type or "image/png"
                    if ctype.startswith("image/"):
                        b64 = base64.b64encode(blob).decode("ascii")
                        shape_layers.append(
                            f'<div class="doc-pptx-layer doc-pptx-layer-img" style="{pos_css}">'
                            f'<img src="data:{ctype};base64,{b64}" alt="Slide {idx} visual" />'
                            f'</div>'
                        )
                        img_count += 1
                except Exception:
                    pass
                continue

            # 2. Native PowerPoint Table
            if getattr(sh, "has_table", False):
                tbl = sh.table
                tbl_count += 1
                t_parts = [f'<div class="doc-pptx-layer doc-pptx-layer-tbl" style="{pos_css}"><table class="doc-pptx-canvas-table">']
                for r_i, row in enumerate(tbl.rows):
                    t_parts.append("<tr>")
                    row_plain = []
                    for cell in row.cells:
                        c_bg = _shape_fill_hex(cell)
                        c_styles = []
                        if c_bg:
                            c_styles.append(f"background:{c_bg}")
                        default_col = "#ffffff" if (r_i == 0 and c_bg) else "#1e293b"
                        c_html, c_lines = _render_text_frame_html(cell.text_frame, default_pt=10.5, default_color=default_col)
                        row_plain.append(" ".join(c_lines))
                        tag = "th" if r_i == 0 else "td"
                        st_attr = f' style="{";".join(c_styles)}"' if c_styles else ""
                        t_parts.append(f"<{tag}{st_attr}>{c_html or '&nbsp;'}</{tag}>")
                    if any(row_plain):
                        slide_plain.append(" | ".join(row_plain))
                    t_parts.append("</tr>")
                t_parts.append("</table></div>")
                shape_layers.append("".join(t_parts))
                continue

            # 3. Rectangle / Card / TextBox / AutoShape
            bg_hex = _shape_fill_hex(sh)
            border_css = _shape_border_css(sh)
            radius_css = ""
            try:
                if sh.shape_type == MSO_SHAPE_TYPE.AUTO_SHAPE and sh.auto_shape_type == MSO_AUTO_SHAPE_TYPE.ROUNDED_RECTANGLE:
                    radius_css = "border-radius:0.55cqw;"
            except Exception:
                pass

            inner_html = ""
            if getattr(sh, "has_text_frame", False):
                default_col = "#ffffff" if (bg_hex and bg_hex.lower() in ("#0b2545", "#134074", "#008080")) else "#1e293b"
                inner_html, lines_txt = _render_text_frame_html(sh.text_frame, default_pt=12.0, default_color=default_col)
                slide_plain.extend(lines_txt)

            if not bg_hex and not border_css and not inner_html:
                continue

            extra_css = (f"background:{bg_hex};" if bg_hex else "") + border_css + radius_css
            pad_css = "padding:0.25cqw 0.35cqw;" if inner_html else ""
            shape_layers.append(
                f'<div class="doc-pptx-layer doc-pptx-layer-box" style="{pos_css}{extra_css}{pad_css}">'
                f'{inner_html}'
                f'</div>'
            )

        slide_label = slide_plain[0] if slide_plain else f"Slide {idx}"
        plain_lines.append(f"--- Slide {idx}: {slide_label} ---")
        for ln in slide_plain[1:]:
            plain_lines.append(f"  {ln}")

        parts.append('<section class="doc-pptx-slide-frame">')
        parts.append(
            f'<div class="doc-pptx-frame-bar no-print">'
            f'<span>Slide {idx} of {total_slides}</span>'
            f'</div>'
        )
        parts.append(
            f'<div class="doc-pptx-canvas" style="aspect-ratio:{aspect_ratio:.4f};background:{slide_bg};">'
            + "".join(shape_layers)
            + "</div>"
        )

        # Speaker Notes panel underneath the 16:9 canvas
        notes_txt = ""
        try:
            if slide.has_notes_slide and slide.notes_slide.notes_text_frame:
                notes_txt = (slide.notes_slide.notes_text_frame.text or "").strip()
        except Exception:
            notes_txt = ""
        if notes_txt:
            plain_lines.append(f"  [Notes] {notes_txt}")
            parts.append(
                f'<div class="doc-pptx-notes">'
                f'<div class="doc-pptx-notes-label">Speaker Notes</div>'
                f'<div class="doc-pptx-notes-body">{html.escape(notes_txt).replace(chr(10), "<br>")}</div>'
                f'</div>'
            )
        parts.append("</section>")

    parts.append("</div>")
    meta = f"{total_slides} slides · {img_count} visuals · {tbl_count} tables · {_format_size(os.path.getsize(filepath))}"
    return "\n".join(parts), "\n".join(plain_lines), meta


def _render_xlsx_to_html(filepath: str, max_rows: int = 500, max_cols: int = 40) -> Tuple[str, str, str]:
    """Renders an `.xlsx` (or `.csv`) spreadsheet as an interactive multi-sheet grid with formula tooltips."""
    plain_lines: List[str] = []

    if filepath.lower().endswith(".csv"):
        with open(filepath, "r", encoding="utf-8", errors="replace", newline="") as cf:
            rows = list(csv.reader(cf))
        truncated = len(rows) > max_rows
        rows = rows[:max_rows]
        parts = ['<div class="doc-xlsx-root">', '<div class="doc-xlsx-sheet active" data-sheet-idx="0">']
        parts.append('<div class="doc-xlsx-sheet-print-title">CSV Data</div>')
        parts.append('<div class="dossier-table-wrap"><table class="doc-xlsx-grid">')
        for r_i, row in enumerate(rows):
            tag = "th" if r_i == 0 else "td"
            if r_i == 0:
                parts.append("<thead><tr><th class=\"doc-xlsx-rowhdr\">#</th>")
            elif r_i == 1:
                parts.append("<tbody><tr><td class=\"doc-xlsx-rowhdr\">1</td>")
            else:
                parts.append(f"<tr><td class=\"doc-xlsx-rowhdr\">{r_i}</td>")
            for cell_v in row[:max_cols]:
                parts.append(f"<{tag}>{html.escape(str(cell_v))}</{tag}>")
            plain_lines.append("\t".join(row[:max_cols]))
            parts.append("</tr>")
            if r_i == 0:
                parts.append("</thead>")
        if len(rows) > 1:
            parts.append("</tbody>")
        parts.append("</table></div>")
        if truncated:
            parts.append(f'<div class="doc-xlsx-trunc-note">Showing first {max_rows} rows. Open in Excel for full file.</div>')
        parts.append("</div></div>")
        meta = f"CSV · {len(rows)} rows · {_format_size(os.path.getsize(filepath))}"
        return "\n".join(parts), "\n".join(plain_lines), meta

    import openpyxl
    from openpyxl.utils import get_column_letter

    wb_vals = openpyxl.load_workbook(filepath, data_only=True)
    try:
        wb_forms = openpyxl.load_workbook(filepath, data_only=False)
    except Exception:
        wb_forms = wb_vals

    sheet_names = list(wb_vals.sheetnames)
    parts: List[str] = ['<div class="doc-xlsx-root">']

    # Interactive sheet tabs bar
    parts.append('<div class="doc-xlsx-tabs no-print" role="tablist">')
    for s_i, sname in enumerate(sheet_names):
        act = " active" if s_i == 0 else ""
        parts.append(
            f'<button type="button" class="doc-xlsx-tab-btn{act}" data-xlsx-sheet="{s_i}">'
            f'{html.escape(sname)}</button>'
        )
    parts.append("</div>")

    total_cells_rows = 0
    for s_i, sname in enumerate(sheet_names):
        ws_v = wb_vals[sname]
        ws_f = wb_forms[sname] if sname in wb_forms.sheetnames else ws_v
        n_rows = min(ws_v.max_row or 0, max_rows)
        n_cols = min(ws_v.max_column or 0, max_cols)
        total_cells_rows += ws_v.max_row or 0
        plain_lines.append(f"=== Sheet: {sname} ===")

        # Build merged-cell span maps
        merge_top_left: Dict[Tuple[int, int], Tuple[int, int]] = {}
        merge_covered: set = set()
        for rng in ws_v.merged_cells.ranges:
            if rng.min_row <= n_rows and rng.min_col <= n_cols:
                rs = min(rng.max_row, n_rows) - rng.min_row + 1
                cs = min(rng.max_col, n_cols) - rng.min_col + 1
                merge_top_left[(rng.min_row, rng.min_col)] = (rs, cs)
                for rr in range(rng.min_row, min(rng.max_row, n_rows) + 1):
                    for cc in range(rng.min_col, min(rng.max_col, n_cols) + 1):
                        if (rr, cc) != (rng.min_row, rng.min_col):
                            merge_covered.add((rr, cc))

        act = " active" if s_i == 0 else ""
        parts.append(f'<div class="doc-xlsx-sheet{act}" data-sheet-idx="{s_i}">')
        parts.append(f'<div class="doc-xlsx-sheet-print-title">Sheet: {html.escape(sname)}</div>')

        if n_rows == 0 or n_cols == 0:
            parts.append('<div class="doc-xlsx-empty">Empty worksheet.</div></div>')
            continue

        parts.append('<div class="dossier-table-wrap"><table class="doc-xlsx-grid"><thead><tr><th class="doc-xlsx-rowhdr"></th>')
        for c in range(1, n_cols + 1):
            parts.append(f'<th class="doc-xlsx-colhdr">{get_column_letter(c)}</th>')
        parts.append("</tr></thead><tbody>")

        for r in range(1, n_rows + 1):
            parts.append(f'<tr><td class="doc-xlsx-rowhdr">{r}</td>')
            row_txt_vals: List[str] = []
            for c in range(1, n_cols + 1):
                if (r, c) in merge_covered:
                    continue
                cell_v = ws_v.cell(row=r, column=c)
                cell_f = ws_f.cell(row=r, column=c)
                val = cell_v.value
                raw_f = cell_f.value
                formula_tip = ""
                if isinstance(raw_f, str) and raw_f.startswith("="):
                    formula_tip = f' title="Formula: {html.escape(raw_f)}"'
                    if val is None:
                        val = raw_f

                disp = ""
                is_num = False
                if val is None:
                    disp = ""
                elif isinstance(val, bool):
                    disp = "TRUE" if val else "FALSE"
                elif isinstance(val, (int, float)):
                    is_num = True
                    disp = f"{val:,.2f}".rstrip("0").rstrip(".") if isinstance(val, float) else f"{val:,}"
                else:
                    disp = str(val)
                row_txt_vals.append(disp)

                span_attrs = ""
                if (r, c) in merge_top_left:
                    rs, cs = merge_top_left[(r, c)]
                    if rs > 1:
                        span_attrs += f' rowspan="{rs}"'
                    if cs > 1:
                        span_attrs += f' colspan="{cs}"'

                styles: List[str] = []
                if is_num:
                    styles.append("text-align:right")
                if cell_v.font and cell_v.font.bold:
                    styles.append("font-weight:700")
                if r == 1 and not styles:
                    styles.append("font-weight:600")
                try:
                    fill = cell_v.fill
                    if fill and fill.fill_type == "solid" and fill.start_color and fill.start_color.type == "rgb":
                        rgb_hex = str(fill.start_color.rgb or "")
                        if len(rgb_hex) == 8 and rgb_hex.upper() not in ("00000000", "FFFFFFFF"):
                            styles.append(f"background-color:#{rgb_hex[2:]}")
                except Exception:
                    pass

                style_attr = f' style="{";".join(styles)}"' if styles else ""
                parts.append(f'<td{span_attrs}{style_attr}{formula_tip}>{html.escape(disp) if disp else "&nbsp;"}</td>')
            if any(row_txt_vals):
                plain_lines.append("\t".join(row_txt_vals))
            parts.append("</tr>")

        parts.append("</tbody></table></div>")
        if (ws_v.max_row or 0) > max_rows or (ws_v.max_column or 0) > max_cols:
            parts.append(
                f'<div class="doc-xlsx-trunc-note">Showing first {n_rows} rows × {n_cols} columns '
                f'(full sheet: {ws_v.max_row} × {ws_v.max_column}). Click Open to view in Excel.</div>'
            )
        parts.append("</div>")

    wb_vals.close()
    if wb_forms is not wb_vals:
        try:
            wb_forms.close()
        except Exception:
            pass

    parts.append("</div>")
    meta = f"{len(sheet_names)} sheet{'s' if len(sheet_names) != 1 else ''} · {total_cells_rows} rows · {_format_size(os.path.getsize(filepath))}"
    return "\n".join(parts), "\n".join(plain_lines), meta


_IMAGE_PREVIEW_EXTS = (
    ".png",
    ".jpg",
    ".jpeg",
    ".webp",
    ".gif",
    ".bmp",
    ".ico",
    ".svg",
    ".tif",
    ".tiff",
)

_IMAGE_MIME_MAP = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
    ".bmp": "image/bmp",
    ".ico": "image/x-icon",
    ".svg": "image/svg+xml",
    ".tif": "image/png",
    ".tiff": "image/png",
}

_IMAGE_MAX_RAW_BYTES = 20 * 1024 * 1024


def _render_image_to_html(filepath: str) -> Tuple[str, str, str, int, int, str]:
    """Renders a local image file as a base64 data URI inside an XSS-safe <img> tag."""
    import io

    base_name = os.path.basename(filepath)
    ext = os.path.splitext(base_name)[1].lower()
    ext_label = ext.lstrip(".").upper() or "IMAGE"
    file_size = os.path.getsize(filepath)
    size_str = _format_size(file_size)
    mime = _IMAGE_MIME_MAP.get(ext, "image/png")

    with open(filepath, "rb") as fh:
        raw_bytes = fh.read()

    img_w = 0
    img_h = 0
    out_bytes = raw_bytes

    if ext != ".svg":
        try:
            from PIL import Image

            with Image.open(io.BytesIO(raw_bytes)) as img:
                img_w, img_h = img.size
                needs_convert = ext in (".tif", ".tiff")
                needs_downscale = file_size > _IMAGE_MAX_RAW_BYTES
                if needs_convert or needs_downscale:
                    work = img.copy()
                    if needs_downscale:
                        work.thumbnail((2400, 2400))
                        img_w, img_h = work.size
                    buf = io.BytesIO()
                    if ext in (".jpg", ".jpeg") and not needs_convert:
                        if work.mode not in ("RGB", "L"):
                            work = work.convert("RGB")
                        work.save(buf, format="JPEG", quality=88)
                        mime = "image/jpeg"
                    else:
                        if work.mode in ("CMYK", "P"):
                            work = work.convert("RGBA")
                        work.save(buf, format="PNG")
                        mime = "image/png"
                    out_bytes = buf.getvalue()
        except Exception as exc:
            logger.debug(f"[DOC_VIEWER] Pillow metadata/conversion fallback for '{base_name}': {exc}")

    b64 = base64.b64encode(out_bytes).decode("ascii")
    rendered_html = (
        '<div class="doc-image-viewer-shell">'
        f'<img class="doc-image-preview" src="data:{mime};base64,{b64}" '
        f'alt="{html.escape(base_name, quote=True)}" />'
        '</div>'
    )
    if img_w > 0 and img_h > 0:
        meta_info = f"{img_w} × {img_h} px · {ext_label} · {size_str}"
    else:
        meta_info = f"{ext_label} · {size_str}"
    return rendered_html, "", meta_info, img_w, img_h, mime


def _render_pdf_to_html(filepath: str) -> Tuple[str, str, str, str, int, bool]:
    """Renders a local PDF using Edge WebView2's native PDF viewer via a loopback-only URL."""
    base_name = os.path.basename(filepath)
    size_str = _format_size(os.path.getsize(filepath))
    pdf_url = register_local_pdf_url(filepath)

    from core.project_service import ProjectService
    plain_text = ProjectService.extract_file_text(filepath) or ""
    pmeta = ProjectService.inspect_pdf_metadata(filepath)
    page_count = int(pmeta.get("page_count") or 0)
    is_scanned = bool(pmeta.get("is_scanned"))

    if page_count > 0:
        kind_lbl = "Scanned PDF" if is_scanned else "PDF"
        meta_info = f"{page_count} page{'s' if page_count != 1 else ''} · {kind_lbl} · {size_str}"
    else:
        meta_info = f"PDF · {size_str}"

    rendered_html = (
        '<div class="doc-pdf-viewer-shell">'
        f'<iframe class="doc-pdf-iframe" src="{html.escape(pdf_url, quote=True)}" '
        f'title="{html.escape(base_name, quote=True)}"></iframe>'
        '</div>'
    )
    return rendered_html, plain_text, meta_info, pdf_url, page_count, is_scanned


def get_document_details(category: str, filename: str) -> Dict[str, Any]:
    """Loads metadata, plain-text copy, and rich HTML preview for any supported document."""
    cat = normalize_category(category)
    if cat == "dossiers":
        from tools.dossier_exporter import get_dossier_details
        res = get_dossier_details(filename)
        if res.get("status") == "success":
            d = res["dossier"]
            d["doc_type"] = "dossiers"
            d["meta_summary"] = f"{d.get('date', '')} {d.get('time', '')} · {str(d.get('category', 'general')).upper()} · {d.get('word_count', 0)} words"
            fp = d.get("file_path") or ""
            cur_size = os.path.getsize(fp) if fp and os.path.isfile(fp) else None
            d.update(
                compute_drive_sync_fields(
                    "dossiers",
                    str(d.get("filename") or filename),
                    float(d.get("mtime") or 0.0),
                    current_size=cur_size,
                )
            )
            return {"status": "success", "document": d}
        return {"status": "error", "message": res.get("message", "Dossier not found.")}

    fpath = safe_document_path(cat, filename)
    if not fpath or not os.path.isfile(fpath):
        return {"status": "error", "message": f"Document not found: {filename}"}

    title = _clean_title_from_filename(filename)
    date_str, time_str, mtime = _extract_datetime_from_file(fpath, filename)
    size_bytes = os.path.getsize(fpath)

    extra_fields: Dict[str, Any] = {}
    try:
        if cat == "docx":
            rendered_html, plain_text, meta_info = _render_docx_to_html(fpath)
        elif cat == "pptx":
            rendered_html, plain_text, meta_info = _render_pptx_to_html(fpath)
        elif cat == "xlsx":
            rendered_html, plain_text, meta_info = _render_xlsx_to_html(fpath)
        elif cat == "pdf":
            rendered_html, plain_text, meta_info, pdf_url, page_count, is_scanned = _render_pdf_to_html(fpath)
            extra_fields = {
                "preview_kind": "pdf",
                "pdf_url": pdf_url,
                "page_count": page_count,
                "is_scanned": is_scanned,
            }
        else:
            return {"status": "error", "message": f"Unsupported document category: {cat}"}
    except Exception as e:
        logger.error(f"[DOC_VIEWER] Failed rendering {cat}/{filename}: {e}")
        return {"status": "error", "message": f"Could not render {filename}: {e}"}

    base_name = os.path.basename(fpath)
    return {
        "status": "success",
        "document": {
            "doc_type": cat,
            "filename": base_name,
            "file_path": fpath,
            "title": title,
            "date": date_str,
            "time": time_str,
            "mtime": mtime,
            "category": cat.upper(),
            "meta_summary": f"{date_str} {time_str} · {cat.upper()} · {meta_info}",
            "rendered_html": rendered_html,
            "plain_text": plain_text,
            "content_markdown": plain_text,
            **extra_fields,
            **compute_drive_sync_fields(cat, base_name, mtime, current_size=size_bytes),
        },
    }


def delete_document_file(category: str, filename: str) -> Dict[str, Any]:
    """Deletes a document strictly within `data/<category>/` and cleans up orphaned `outputs/<job_id>/` specs."""
    cat = normalize_category(category)
    clear_active_viewer_document(filename)
    if cat == "dossiers":
        from tools.dossier_exporter import delete_dossier_file
        res = delete_dossier_file(filename)
        if res.get("status") == "success":
            remove_drive_sync_entry(cat, res.get("filename") or filename)
        return res

    fpath = safe_document_path(cat, filename)
    if not fpath or not os.path.isfile(fpath):
        return {"status": "error", "message": f"Document not found: {filename}"}
    try:
        base_name = os.path.basename(fpath)
        os.remove(fpath)
        remove_drive_sync_entry(cat, base_name)
        logger.info(f"[DOC_VIEWER] Deleted {cat} file: {fpath}")

        # Prevent stale lecture_spec revival: if this deleted .pptx/.docx belonged to an outputs/<job_id>/
        # folder that now has no remaining mirrored .pptx/.docx in data/, clean up that stale copy/folder.
        if cat in ("pptx", "docx"):
            try:
                import shutil
                outputs_root = os.path.abspath(user_data_path("outputs"))
                pptx_dir = os.path.abspath(user_data_path("data", "pptx"))
                docx_dir = os.path.abspath(user_data_path("data", "docx"))
                live_pptx = {f.lower() for f in os.listdir(pptx_dir)} if os.path.isdir(pptx_dir) else set()
                live_docx = {f.lower() for f in os.listdir(docx_dir)} if os.path.isdir(docx_dir) else set()
                if os.path.isdir(outputs_root):
                    for job_name in os.listdir(outputs_root):
                        job_dir = os.path.join(outputs_root, job_name)
                        if not os.path.isdir(job_dir):
                            continue
                        job_copy = os.path.join(job_dir, base_name)
                        if os.path.isfile(job_copy):
                            os.remove(job_copy)
                            remaining = {f.lower() for f in os.listdir(job_dir) if os.path.isfile(os.path.join(job_dir, f))}
                            if not (remaining & live_pptx) and not (remaining & live_docx):
                                shutil.rmtree(job_dir, ignore_errors=True)
                                logger.info(f"[DOC_VIEWER] Cleaned orphaned build folder: {job_dir}")
            except Exception as clean_err:
                logger.debug(f"[DOC_VIEWER] Orphan cleanup skipped: {clean_err}")

        return {"status": "success", "deleted": base_name, "category": cat}
    except Exception as e:
        logger.error(f"[DOC_VIEWER] Delete failed for {fpath}: {e}")
        return {"status": "error", "message": str(e)}


def rename_document_file(category: str, filename: str, new_title: str) -> Dict[str, Any]:
    """
    Safely renames a document in `data/<category>/` to match `new_title`:
    - Preserves any leading `YYYYMMDD_HHMMSS_` timestamp prefix on the filename for stable chronological sorting.
    - For Markdown dossiers (`.md`), also updates the top `# Heading` line so the rendered page and sidebar
      reflect the clean human-readable title immediately (e.g. removing underscores).
    - For `.pptx`/`.docx`, also renames any matching mirrored file in `outputs/<job_id>/` so `lecture_spec.json`
      linking remains intact.
    """
    cat = normalize_category(category)
    clean_title = re.sub(r"[\r\n\t]+", " ", str(new_title or "")).strip()
    if not clean_title:
        return {"status": "error", "message": "New title cannot be empty."}
    if len(clean_title) > 140:
        clean_title = clean_title[:140].strip()

    fpath = safe_document_path(cat, filename)
    if not fpath or not os.path.isfile(fpath):
        return {"status": "error", "message": f"Document not found: {filename}"}

    old_base = os.path.basename(fpath)
    ext = os.path.splitext(old_base)[1]
    ts_m = re.match(r"^(\d{8}_\d{6}_)", old_base)
    ts_prefix = ts_m.group(1) if ts_m else ""

    # Build a clean, safe Windows filename stem from new_title
    safe_stem = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "", clean_title)
    safe_stem = re.sub(r"\s+", "_", safe_stem).strip("._ ")
    if not safe_stem:
        return {"status": "error", "message": "New title contains no valid filename characters."}

    new_base = f"{ts_prefix}{safe_stem}{ext}"
    new_path = safe_document_path(cat, new_base)
    if not new_path:
        return {"status": "error", "message": "Invalid target filename."}

    if os.path.abspath(new_path).lower() != os.path.abspath(fpath).lower() and os.path.exists(new_path):
        return {"status": "error", "message": f"A file named '{new_base}' already exists."}

    try:
        # For Markdown dossiers, update the first `# Heading` line so the displayed title & page header match
        if cat == "dossiers":
            with open(fpath, "r", encoding="utf-8", errors="replace") as f:
                content = f.read()
            lines = content.splitlines()
            updated_heading = False
            for i, ln in enumerate(lines[:10]):
                if re.match(r"^\s*#\s+.+", ln):
                    lines[i] = f"# {clean_title}"
                    updated_heading = True
                    break
            if updated_heading:
                with open(fpath, "w", encoding="utf-8") as f:
                    f.write("\n".join(lines) + ("\n" if content.endswith("\n") else ""))

        if os.path.abspath(new_path) != os.path.abspath(fpath):
            os.rename(fpath, new_path)

        # Keep outputs/<job_id>/ mirrored filename in sync for .pptx / .docx
        if cat in ("pptx", "docx") and new_base != old_base:
            try:
                outputs_root = os.path.abspath(user_data_path("outputs"))
                if os.path.isdir(outputs_root):
                    for job_name in os.listdir(outputs_root):
                        job_dir = os.path.join(outputs_root, job_name)
                        if not os.path.isdir(job_dir):
                            continue
                        old_job_copy = os.path.join(job_dir, old_base)
                        if os.path.isfile(old_job_copy):
                            new_job_copy = os.path.join(job_dir, new_base)
                            if not os.path.exists(new_job_copy):
                                os.rename(old_job_copy, new_job_copy)
            except Exception as sync_err:
                logger.debug(f"[DOC_VIEWER] Output mirror rename skipped: {sync_err}")

        # Migrate any existing Drive sync ledger entry to the new filename
        if new_base != old_base:
            rename_drive_sync_entry(cat, old_base, new_base)

        # Refresh active viewer document state if this file is currently open
        active = get_active_viewer_document()
        if active and active.get("filename") == old_base:
            set_active_viewer_document(cat, new_base, new_path, title=clean_title)

        logger.info(f"[DOC_VIEWER] Renamed {cat} '{old_base}' -> '{new_base}' (title='{clean_title}')")
        return {
            "status": "success",
            "category": cat,
            "old_filename": old_base,
            "new_filename": new_base,
            "title": clean_title,
            "file_path": new_path,
        }
    except Exception as e:
        logger.error(f"[DOC_VIEWER] Rename failed for {fpath}: {e}")
        return {"status": "error", "message": str(e)}


def render_file_preview(filepath: str, filename: str = "") -> Dict[str, Any]:
    """
    Renders an arbitrary project file on disk (.md, .docx, .pptx, .xlsx, .csv, .pdf, .txt, code)
    into XSS-safe print-ready HTML for the in-app Document Preview modal.
    """
    abs_fp = os.path.abspath(filepath or "")
    if not abs_fp or not os.path.isfile(abs_fp):
        return {"status": "error", "message": f"File not found: {filename or filepath}"}

    base_name = os.path.basename(filename or abs_fp)
    ext = os.path.splitext(base_name)[1].lower()
    title = _clean_title_from_filename(base_name)
    date_str, time_str, mtime = _extract_datetime_from_file(abs_fp, base_name)
    size_str = _format_size(os.path.getsize(abs_fp))

    rendered_html = ""
    plain_text = ""
    meta_info = size_str
    preview_kind = "text"
    supports_rich_copy = False
    extra_fields: Dict[str, Any] = {}

    try:
        if ext in (".md", ".markdown"):
            with open(abs_fp, "r", encoding="utf-8", errors="replace") as f:
                plain_text = f.read()
            from tools.clipboard import markdown_to_html_for_clipboard
            rendered_html = markdown_to_html_for_clipboard(plain_text, base_dir=os.path.dirname(abs_fp))
            for line in plain_text.splitlines()[:10]:
                s = line.strip()
                if s.startswith("# "):
                    title = s[2:].strip() or title
                    break
            word_count = len(plain_text.split())
            meta_info = f"{word_count} words · Markdown · {size_str}"
            preview_kind = "markdown"
            supports_rich_copy = True

        elif ext == ".docx":
            rendered_html, plain_text, meta_info = _render_docx_to_html(abs_fp)
            preview_kind = "docx"

        elif ext == ".pptx":
            rendered_html, plain_text, meta_info = _render_pptx_to_html(abs_fp)
            preview_kind = "pptx"

        elif ext in (".xlsx", ".xlsm", ".csv"):
            rendered_html, plain_text, meta_info = _render_xlsx_to_html(abs_fp)
            preview_kind = "xlsx"

        elif ext == ".pdf":
            rendered_html, plain_text, meta_info, pdf_url, page_count, is_scanned = _render_pdf_to_html(abs_fp)
            preview_kind = "pdf"
            extra_fields = {
                "pdf_url": pdf_url,
                "page_count": page_count,
                "is_scanned": is_scanned,
            }

        elif ext in _IMAGE_PREVIEW_EXTS:
            rendered_html, plain_text, meta_info, img_w, img_h, img_mime = _render_image_to_html(abs_fp)
            preview_kind = "image"
            extra_fields = {
                "image_width": img_w,
                "image_height": img_h,
                "image_mime": img_mime,
            }

        elif ext in (".html", ".htm"):
            with open(abs_fp, "r", encoding="utf-8", errors="replace") as f:
                plain_text = f.read()
            title_match = re.search(r"<title[^>]*>(.*?)</title>", plain_text, re.IGNORECASE | re.DOTALL)
            if title_match:
                extracted_title = re.sub(r"\s+", " ", html.unescape(title_match.group(1))).strip()
                if extracted_title:
                    title = extracted_title
            source_html = f'<div class="doc-word-root"><pre class="proj-code-preview"><code>{html.escape(plain_text)}</code></pre></div>'
            rendered_html = source_html
            meta_info = f"{len(plain_text.splitlines())} lines · HTML · {size_str}"
            preview_kind = "html"
            extra_fields = {
                "raw_html": plain_text,
                "source_html": source_html,
            }

        elif ext in (".txt", ".rtf", ".log", ".json", ".py", ".js", ".ts", ".css", ".xml", ".yaml", ".yml", ".ini", ".cfg", ".sql", ".sh", ".ps1"):
            if ext == ".rtf":
                from core.project_service import ProjectService
                plain_text = ProjectService.extract_file_text(abs_fp) or ""
            else:
                with open(abs_fp, "r", encoding="utf-8", errors="replace") as f:
                    plain_text = f.read()
            if ext in (".txt", ".rtf"):
                paras = [
                    f"<p>{html.escape(block.strip()).replace(chr(10), '<br>')}</p>"
                    for block in re.split(r"\n\s*\n", plain_text.strip())
                    if block.strip()
                ]
                body_html = "".join(paras) if paras else "<p><em>(Empty text file)</em></p>"
                rendered_html = f'<div class="doc-word-root">{body_html}</div>'
            else:
                rendered_html = f'<div class="doc-word-root"><pre class="proj-code-preview"><code>{html.escape(plain_text)}</code></pre></div>'
            meta_info = f"{len(plain_text.splitlines())} lines · {ext.lstrip('.').upper()} · {size_str}"
            preview_kind = "code" if ext not in (".txt", ".rtf") else "text"

        else:
            rendered_html = (
                '<div class="doc-word-root">'
                f'<p>In-app preview is not available for <strong>{html.escape(ext or "this")}</strong> files ({size_str}). '
                'Click <strong>Open External App</strong> in the toolbar to launch it with your default application.</p>'
                '</div>'
            )
            preview_kind = "binary"

    except Exception as e:
        logger.error(f"[DOC_VIEWER] Preview rendering failed for '{base_name}': {e}")
        return {"status": "error", "message": f"Could not render preview for {base_name}: {e}"}

    return {
        "status": "success",
        "document": {
            "filename": base_name,
            "file_path": abs_fp,
            "title": title,
            "ext": ext,
            "date": date_str,
            "time": time_str,
            "mtime": mtime,
            "preview_kind": preview_kind,
            "supports_rich_copy": supports_rich_copy,
            "meta_summary": f"{date_str} {time_str} · {meta_info}",
            "rendered_html": rendered_html,
            "plain_text": plain_text,
            "content_markdown": plain_text if ext in (".md", ".markdown") else plain_text,
            **extra_fields,
        },
    }
