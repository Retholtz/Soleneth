"""
Shared Runtime File, SQLite & Network Sandbox Bootstrap for Child Python Scripts.

Enforces identical protected-path restrictions in both source/dev subprocesses
(`python -m core.script_bootstrap <script>`) and frozen executable runs
(`Soleneth.exe --run-script <script>`). When invoked with `--read-only-game-data`,
additionally confines filesystem reads to declared game roots + ephemeral scratch,
forces SQLite connections to `PRAGMA query_only = ON`, and restricts outbound HTTP
strictly to HTTPS hosts declared in `SOLENETH_GAME_ALLOWED_HOSTS`.
"""

import builtins
import io
import ipaddress
import os
import pathlib
import runpy
import sqlite3
import sys
import traceback
import urllib.parse
from typing import Iterable, List, Optional


_SENSITIVE_BASENAMES = {
    ".env",
    "config.json",
    "oauth_tokens.json",
    "token_vault.json",
    "token_vault.enc",
}

_GAME_DATA_EXTRA_SENSITIVE_BASENAMES = {
    "user_profile.db",
    "chat_index.db",
    "telemetry.db",
}

_SENSITIVE_PREFIXES = (
    ".env.",
    "token_vault",
)


def _norm_path(path_str: str) -> str:
    return os.path.normcase(os.path.realpath(os.path.abspath(path_str)))


def _build_protected_roots() -> tuple[list[str], list[str]]:
    project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    exe_dir = os.path.dirname(os.path.abspath(sys.executable))
    meipass_dir = getattr(sys, "_MEIPASS", None) or ""

    security_candidates = [
        os.path.join(project_root, "security"),
        os.path.join(os.getcwd(), "security"),
        os.path.join(exe_dir, "security"),
    ]
    if meipass_dir:
        security_candidates.append(os.path.join(meipass_dir, "security"))

    security_roots: list[str] = []
    for candidate in security_candidates:
        if candidate:
            norm = _norm_path(candidate)
            if norm not in security_roots:
                security_roots.append(norm)

    write_candidates = [
        os.environ.get("SYSTEMROOT", r"C:\Windows"),
        os.environ.get("PROGRAMFILES", r"C:\Program Files"),
        os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)"),
        meipass_dir,
        exe_dir if getattr(sys, "frozen", False) else "",
        *security_roots,
    ]
    write_roots: list[str] = []
    for candidate in write_candidates:
        if candidate:
            norm = _norm_path(candidate)
            if norm not in write_roots:
                write_roots.append(norm)

    return security_roots, write_roots


def _build_python_runtime_roots() -> list[str]:
    candidates = [
        sys.prefix,
        sys.base_prefix,
        getattr(sys, "_MEIPASS", "") or "",
        os.path.dirname(os.path.abspath(sys.executable)),
    ]
    roots: list[str] = []
    for candidate in candidates:
        if candidate:
            norm = _norm_path(candidate)
            if norm not in roots:
                roots.append(norm)
    return roots


def _parse_path_list(raw: str) -> list[str]:
    roots: list[str] = []
    for part in (raw or "").split(os.pathsep):
        cleaned = part.strip()
        if cleaned:
            norm = _norm_path(cleaned)
            if norm not in roots:
                roots.append(norm)
    return roots


def _parse_allowed_hosts(raw: str) -> set[str]:
    hosts: set[str] = set()
    for part in (raw or "").split(","):
        cleaned = part.strip().lower().strip(".")
        if cleaned:
            hosts.add(cleaned)
    return hosts


def _validate_game_https_url(url: str, allowed_hosts: set[str]) -> None:
    """Enforces HTTPS-only requests to public hostnames listed in active game's allowed hosts."""
    parsed = urllib.parse.urlparse(str(url or "").strip())
    if parsed.scheme.lower() != "https":
        raise PermissionError(f"Only HTTPS URLs are permitted in game_data scripts (got '{parsed.scheme or 'none'}').")

    host = (parsed.hostname or "").lower().strip(".")
    if not host or host == "localhost" or host.endswith(".local"):
        raise PermissionError(f"Blocked non-public host '{host}' in game_data script.")

    try:
        ipaddress.ip_address(host)
        raise PermissionError(f"Direct IP address requests ('{host}') are blocked in game_data scripts.")
    except ValueError:
        pass

    if not allowed_hosts:
        raise PermissionError("Outbound HTTP request blocked: no allowed_hosts configured for active game.")

    for pattern in allowed_hosts:
        if pattern.startswith("*."):
            suffix = pattern[1:]  # '.domain.tld'
            if host.endswith(suffix) and len(host) > len(suffix):
                return
        elif host == pattern:
            return

    raise PermissionError(
        f"Outbound HTTP request blocked: host '{host}' is not in active game's allowed hosts ({sorted(allowed_hosts)})."
    )


def _is_sensitive_basename(resolved_path: str, *, include_app_dbs: bool = False) -> Optional[str]:
    base = os.path.basename(resolved_path).lower()
    if ":" in base:
        base = base.split(":", 1)[0]
    if base in _SENSITIVE_BASENAMES:
        return base
    if include_app_dbs and base in _GAME_DATA_EXTRA_SENSITIVE_BASENAMES:
        return base
    for prefix in _SENSITIVE_PREFIXES:
        if base.startswith(prefix):
            return base
    if "oauth" in base and "token" in base:
        return base
    return None


def _is_under_any_root(resolved_path: str, roots: Iterable[str]) -> bool:
    for root in roots:
        try:
            if os.path.commonpath([root, resolved_path]) == root:
                return True
        except ValueError:
            continue
    return False


def _is_write_mode(mode: str) -> bool:
    return any(ch in str(mode) for ch in ("w", "a", "x", "+"))


def _check_path_access(
    file_arg,
    mode: str = "r",
    *,
    allowed_script_path: Optional[str] = None,
    security_roots: Optional[list[str]] = None,
    write_roots: Optional[list[str]] = None,
    read_only_game_data: bool = False,
    game_read_roots: Optional[list[str]] = None,
    game_scratch_root: Optional[str] = None,
    python_runtime_roots: Optional[list[str]] = None,
) -> None:
    if isinstance(file_arg, int):
        return
    if not isinstance(file_arg, (str, bytes, os.PathLike)):
        return

    raw_path = os.fsdecode(os.fspath(file_arg))
    if not raw_path:
        return

    resolved = _norm_path(raw_path)

    sensitive_name = _is_sensitive_basename(resolved, include_app_dbs=read_only_game_data)
    if sensitive_name:
        raise PermissionError(
            f"Access to sensitive configuration/token file '{sensitive_name}' is blocked in sandboxed scripts."
        )

    sec_roots, wr_roots = (
        (security_roots, write_roots)
        if security_roots is not None and write_roots is not None
        else _build_protected_roots()
    )

    if _is_under_any_root(resolved, sec_roots):
        raise PermissionError(
            f"Access to protected security directory is blocked in sandboxed scripts: {raw_path}"
        )

    # Allow reading the target script itself so runpy can load it cleanly.
    if allowed_script_path and not _is_write_mode(mode) and resolved == allowed_script_path:
        return

    if _is_write_mode(mode) and _is_under_any_root(resolved, wr_roots):
        raise PermissionError(
            f"Write access to protected system/install directory is blocked: {raw_path}"
        )

    if read_only_game_data:
        scratch_list = [game_scratch_root] if game_scratch_root else []
        if _is_write_mode(mode):
            if not scratch_list or not _is_under_any_root(resolved, scratch_list):
                raise PermissionError(
                    f"Write access outside ephemeral game scratch directory is blocked in read-only mode: {raw_path}"
                )
            return

        allowed_reads = [*(game_read_roots or []), *scratch_list, *(python_runtime_roots or [])]
        if not allowed_reads or not _is_under_any_root(resolved, allowed_reads):
            raise PermissionError(
                f"Read access outside declared game telemetry/data directories is blocked in read-only mode: {raw_path}"
            )


def _install_http_domain_guard(allowed_hosts: set[str]) -> None:
    try:
        import requests

        if not getattr(requests.Session.request, "_soleneth_game_guarded", False):
            orig_req = requests.Session.request
            orig_send = requests.Session.send

            def _guarded_request(self, method, url, *args, **kwargs):
                _validate_game_https_url(url, allowed_hosts)
                return orig_req(self, method, url, *args, **kwargs)

            def _guarded_send(self, request, *args, **kwargs):
                _validate_game_https_url(getattr(request, "url", ""), allowed_hosts)
                return orig_send(self, request, *args, **kwargs)

            _guarded_request._soleneth_game_guarded = True
            _guarded_send._soleneth_game_guarded = True
            requests.Session.request = _guarded_request
            requests.Session.send = _guarded_send
    except ImportError:
        pass

    try:
        import httpx

        if not getattr(httpx.Client.send, "_soleneth_game_guarded", False):
            orig_httpx_send = httpx.Client.send
            orig_httpx_async_send = httpx.AsyncClient.send

            def _guarded_httpx_send(self, request, *args, **kwargs):
                _validate_game_https_url(str(getattr(request, "url", "")), allowed_hosts)
                return orig_httpx_send(self, request, *args, **kwargs)

            async def _guarded_httpx_async_send(self, request, *args, **kwargs):
                _validate_game_https_url(str(getattr(request, "url", "")), allowed_hosts)
                return await orig_httpx_async_send(self, request, *args, **kwargs)

            _guarded_httpx_send._soleneth_game_guarded = True
            _guarded_httpx_async_send._soleneth_game_guarded = True
            httpx.Client.send = _guarded_httpx_send
            httpx.AsyncClient.send = _guarded_httpx_async_send
    except ImportError:
        pass


def install_runtime_sandbox(
    allowed_script_path: Optional[str] = None,
    read_only_game_data: bool = False,
) -> None:
    """Patches file, SQLite, and (when read_only_game_data=True) HTTPS entrypoints in this child process."""
    if getattr(builtins.open, "_soleneth_sandboxed", False):
        return

    allowed_norm = _norm_path(allowed_script_path) if allowed_script_path else None
    security_roots, write_roots = _build_protected_roots()
    game_read_roots = _parse_path_list(os.environ.get("SOLENETH_GAME_READ_ROOTS", "")) if read_only_game_data else []
    scratch_raw = (os.environ.get("SOLENETH_GAME_SCRATCH_DIR") or "").strip()
    game_scratch_root = _norm_path(scratch_raw) if (read_only_game_data and scratch_raw) else None
    python_runtime_roots = _build_python_runtime_roots() if read_only_game_data else []
    allowed_hosts = _parse_allowed_hosts(os.environ.get("SOLENETH_GAME_ALLOWED_HOSTS", "")) if read_only_game_data else set()

    orig_builtin_open = builtins.open
    orig_io_open = io.open
    orig_path_open = pathlib.Path.open
    orig_path_read_text = pathlib.Path.read_text
    orig_path_read_bytes = pathlib.Path.read_bytes
    orig_path_write_text = pathlib.Path.write_text
    orig_path_write_bytes = pathlib.Path.write_bytes
    orig_sqlite_connect = sqlite3.connect

    def _guard(target, mode="r"):
        _check_path_access(
            target,
            mode=mode,
            allowed_script_path=allowed_norm,
            security_roots=security_roots,
            write_roots=write_roots,
            read_only_game_data=read_only_game_data,
            game_read_roots=game_read_roots,
            game_scratch_root=game_scratch_root,
            python_runtime_roots=python_runtime_roots,
        )

    def _safe_builtin_open(file, mode="r", *args, **kwargs):
        effective_mode = kwargs.get("mode", mode) if "mode" in kwargs else mode
        _guard(file, str(effective_mode))
        return orig_builtin_open(file, mode, *args, **kwargs)

    def _safe_io_open(file, mode="r", *args, **kwargs):
        effective_mode = kwargs.get("mode", mode) if "mode" in kwargs else mode
        _guard(file, str(effective_mode))
        return orig_io_open(file, mode, *args, **kwargs)

    def _safe_path_open(self, mode="r", *args, **kwargs):
        effective_mode = kwargs.get("mode", mode) if "mode" in kwargs else mode
        _guard(self, str(effective_mode))
        return orig_path_open(self, mode, *args, **kwargs)

    def _safe_path_read_text(self, *args, **kwargs):
        _guard(self, "r")
        return orig_path_read_text(self, *args, **kwargs)

    def _safe_path_read_bytes(self):
        _guard(self, "rb")
        return orig_path_read_bytes(self)

    def _safe_path_write_text(self, data, *args, **kwargs):
        _guard(self, "w")
        return orig_path_write_text(self, data, *args, **kwargs)

    def _safe_path_write_bytes(self, data):
        _guard(self, "wb")
        return orig_path_write_bytes(self, data)

    def _safe_sqlite_connect(database, *args, **kwargs):
        if isinstance(database, (str, bytes, os.PathLike)):
            raw_db = os.fsdecode(os.fspath(database))
            if raw_db and raw_db != ":memory:":
                db_path = raw_db
                db_mode = "r" if read_only_game_data else "r+"
                if raw_db.lower().startswith("file:"):
                    uri_body = raw_db[5:]
                    if "?" in uri_body:
                        uri_body, uri_query = uri_body.split("?", 1)
                        if "mode=ro" in uri_query.lower():
                            db_mode = "r"
                    if uri_body.startswith("///"):
                        uri_body = uri_body[3:]
                    elif uri_body.startswith("//"):
                        uri_body = uri_body[2:]
                    db_path = uri_body
                if db_path and db_path != ":memory:":
                    _guard(db_path, db_mode)
                    if read_only_game_data:
                        norm_db = _norm_path(db_path)
                        in_scratch = bool(game_scratch_root and _is_under_any_root(norm_db, [game_scratch_root]))
                        if not in_scratch:
                            if not os.path.exists(db_path):
                                raise PermissionError(
                                    f"Creating new SQLite databases in read-only game directories is blocked: {db_path}"
                                )
                            conn = orig_sqlite_connect(database, *args, **kwargs)
                            conn.execute("PRAGMA query_only = ON;")
                            return conn
        return orig_sqlite_connect(database, *args, **kwargs)

    _safe_builtin_open._soleneth_sandboxed = True
    _safe_io_open._soleneth_sandboxed = True

    builtins.open = _safe_builtin_open
    io.open = _safe_io_open
    pathlib.Path.open = _safe_path_open
    pathlib.Path.read_text = _safe_path_read_text
    pathlib.Path.read_bytes = _safe_path_read_bytes
    pathlib.Path.write_text = _safe_path_write_text
    pathlib.Path.write_bytes = _safe_path_write_bytes
    sqlite3.connect = _safe_sqlite_connect

    if read_only_game_data:
        _install_http_domain_guard(allowed_hosts)


def run_sandboxed_script(
    script_path: str,
    script_args: Optional[List[str]] = None,
    read_only_game_data: bool = False,
) -> int:
    """Installs runtime filesystem/SQLite/network guards and executes the target Python script."""
    abs_script = os.path.abspath(script_path)
    project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    if project_root and project_root not in sys.path:
        sys.path.insert(0, project_root)

    sys.argv = [script_path] + list(script_args or [])
    install_runtime_sandbox(
        allowed_script_path=abs_script,
        read_only_game_data=read_only_game_data,
    )

    try:
        runpy.run_path(script_path, run_name="__main__")
        return 0
    except SystemExit as se:
        return se.code if isinstance(se.code, int) else 0
    except Exception:
        traceback.print_exc()
        return 1


def main(argv: Optional[List[str]] = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    read_only_game_data = False
    while args and args[0] == "--read-only-game-data":
        read_only_game_data = True
        args.pop(0)
    if not args:
        sys.stderr.write("Usage: python -m core.script_bootstrap [--read-only-game-data] <script_path> [args...]\n")
        return 2
    return run_sandboxed_script(args[0], args[1:], read_only_game_data=read_only_game_data)


if __name__ == "__main__":
    sys.exit(main())
