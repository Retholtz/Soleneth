"""
Soleneth - Tier 3: Sandboxed Script Runner with Telemetry Instrumentation
Executes dynamically generated Python and PowerShell automation scripts in the background
with pre-execution AST safety gatekeeping, isolated subprocess containment,
and runtime telemetry capture for the asynchronous Reflexion Engine.
"""

import ast
import datetime
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from typing import Dict, Optional, Any, List, Tuple

import psutil

from core.logger import get_logger
from core.startup_runner import SAFE_SUBPROCESS_ENV_KEYS
from core.telemetry_db import TelemetryDB, record_script_execution
from security.ast_gatekeeper import validate_python_script

logger = get_logger("ScriptRunner")

_EXTRA_SAFE_ENV_KEYS = frozenset({
    "COMPUTERNAME",
    "USERNAME",
    "SYSTEMDRIVE",
    "COMMONPROGRAMFILES",
    "VIRTUAL_ENV",
    "SKILL_ARGS",
})
_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_SECRET_KEY_MARKERS = ("KEY", "SECRET", "TOKEN", "PASS", "CRED", "AUTH")
_SENSITIVE_AUTOMATION_IMPORTS = frozenset({
    "win32gui",
    "win32api",
    "win32com",
    "tools.gui_primitives",
    "tools.os_controls",
    "psutil",
})


def check_polling_loop(code: str) -> bool:
    """
    Detects repetitive polling loops (e.g. while loops with time.sleep or busy-wait).
    """
    if not code:
        return False
    try:
        tree = ast.parse(code)
        for node in ast.walk(tree):
            if isinstance(node, ast.While):
                for sub in ast.walk(node):
                    if isinstance(sub, ast.Call):
                        # Matches time.sleep(...) or sleep(...)
                        if isinstance(sub.func, ast.Attribute) and sub.func.attr == "sleep":
                            return True
                        if isinstance(sub.func, ast.Name) and sub.func.id == "sleep":
                            return True
    except Exception:
        # Fallback regex for syntax variants or PowerShell scripts
        if re.search(r"\bwhile\b[\s\S]*?\b(sleep|Start-Sleep)\b", code, re.IGNORECASE):
            return True
    return False


def check_unreleased_com(code: str) -> bool:
    """
    Detects COM automation usage (win32com.client.Dispatch, EnsureDispatch, etc.)
    that lacks proper cleanup (try...finally block calling Quit() or Close()).
    """
    if not code:
        return False
    if "win32com" not in code and "Dispatch" not in code:
        return False
    try:
        tree = ast.parse(code)
        uses_com = False
        has_finally_cleanup = False
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                func = node.func
                if isinstance(func, ast.Attribute) and func.attr in ("Dispatch", "EnsureDispatch", "GetActiveObject"):
                    uses_com = True
            elif isinstance(node, ast.Try):
                if node.finalbody:
                    for f_node in node.finalbody:
                        for sub in ast.walk(f_node):
                            if isinstance(sub, ast.Call):
                                if isinstance(sub.func, ast.Attribute) and sub.func.attr in ("Quit", "quit", "Close", "close", "Release"):
                                    has_finally_cleanup = True
        if uses_com and not has_finally_cleanup:
            return True
    except Exception:
        # Fallback heuristic
        if ("Dispatch(" in code or "EnsureDispatch(" in code) and "finally:" not in code:
            return True
    return False


def prune_script_cache(cache_dir: Optional[str] = None, max_age_days: int = 7) -> int:
    """
    Deletes files in scripts/cache/ whose last modified time is older than max_age_days.
    Gracefully handles locked or in-use files. Returns the count of deleted files.
    """
    if cache_dir is None:
        from core.paths import user_data_path
        cache_dir = user_data_path("scripts", "cache")

    if not os.path.exists(cache_dir):
        return 0

    cutoff_time = time.time() - (max_age_days * 86400.0)
    pruned_count = 0

    for root, _, files in os.walk(cache_dir):
        for fname in files:
            if fname.startswith("auto_script_") or fname.endswith((".py", ".ps1", ".txt")):
                fpath = os.path.join(root, fname)
                try:
                    mtime = os.path.getmtime(fpath)
                    if mtime < cutoff_time:
                        os.remove(fpath)
                        pruned_count += 1
                        logger.debug(f"[CACHE PRUNE] Deleted expired cache file: {fname}")
                except (OSError, PermissionError) as e:
                    logger.debug(f"[CACHE PRUNE] Skipped locked file {fname}: {e}")
                except Exception as e:
                    logger.warning(f"[CACHE PRUNE] Error pruning {fname}: {e}")

    logger.info(f"[CACHE PRUNE] Cache maintenance complete. Pruned {pruned_count} files older than {max_age_days} days.")
    return pruned_count


class ScriptRunner:
    """Manages secure generation, background execution, and telemetry instrumentation of automation scripts."""

    def __init__(
        self,
        workspace_root: Optional[str] = None,
        telemetry_db: Optional[TelemetryDB] = None,
        game_manager: Any = None,
        game_manager_getter: Any = None,
    ):
        from core.paths import get_user_data_dir, is_frozen
        self.workspace_root = workspace_root or get_user_data_dir()
        self.cache_dir = os.path.join(self.workspace_root, "scripts", "cache")
        os.makedirs(self.cache_dir, exist_ok=True)

        self.telemetry_db = telemetry_db or TelemetryDB()
        self.game_manager = game_manager
        self.game_manager_getter = game_manager_getter

        # Locate active Python interpreter: frozen builds always use --run-script bridge first
        if is_frozen():
            self.python_exe = sys.executable
            self._use_frozen_script_flag = True
        else:
            venv_python = os.path.join(self.workspace_root, ".venv", "Scripts", "python.exe")
            if os.path.exists(venv_python):
                self.python_exe = venv_python
                self._use_frozen_script_flag = False
            else:
                self.python_exe = sys.executable
                self._use_frozen_script_flag = False

        # Tracks recent failures per intent for traceback-driven self-correction tracking
        # Schema: {intent_key: {"count": int, "tracebacks": List[str], "last_time": float}}
        self._failure_history: Dict[str, Dict[str, Any]] = {}
        self._history_lock = threading.Lock()

    def _build_python_cmd(self, script_file: str, args: Optional[dict] = None) -> List[str]:
        if getattr(self, "_use_frozen_script_flag", False):
            cmd = [self.python_exe, "--run-script", script_file]
        else:
            cmd = [self.python_exe, "-m", "core.script_bootstrap", script_file]
        if args is not None:
            cmd.append(json.dumps(args))
        return cmd

    def _build_game_data_cmd(self, script_file: str, args: Optional[dict] = None) -> List[str]:
        if getattr(self, "_use_frozen_script_flag", False):
            cmd = [self.python_exe, "--run-script", "--read-only-game-data", script_file]
        else:
            cmd = [self.python_exe, "-m", "core.script_bootstrap", "--read-only-game-data", script_file]
        if args is not None:
            cmd.append(json.dumps(args))
        return cmd

    def _get_game_data_execution_env(
        self,
        game_id: str,
        sandbox_config: Optional[Dict[str, Any]],
        scratch_dir: str,
        args: Optional[dict] = None,
    ) -> dict:
        allowed_keys = set(SAFE_SUBPROCESS_ENV_KEYS) | _EXTRA_SAFE_ENV_KEYS
        env: Dict[str, str] = {}
        for key, val in os.environ.items():
            if key.upper() in allowed_keys:
                env[key] = val

        # Strip arbitrary PYTHONPATH entries; expose repo root only for core.script_bootstrap.
        env["PYTHONPATH"] = _REPO_ROOT
        env["PYTHONIOENCODING"] = "utf-8"
        env["PYTHONUTF8"] = "1"
        if args is not None:
            env["SKILL_ARGS"] = json.dumps(args)

        cfg = sandbox_config if isinstance(sandbox_config, dict) else {}
        read_roots = [str(p) for p in (cfg.get("read_roots") or []) if str(p).strip()]
        allowed_hosts = [str(h).strip().lower() for h in (cfg.get("allowed_hosts") or []) if str(h).strip()]
        env["SOLENETH_GAME_ID"] = str(game_id or "")
        env["SOLENETH_GAME_READ_ROOTS"] = os.pathsep.join(read_roots)
        env["SOLENETH_GAME_TELEMETRY_DIR"] = str(cfg.get("telemetry_dir") or "")
        env["SOLENETH_GAME_DATA_DIR"] = str(cfg.get("data_dir") or "")
        env["SOLENETH_GAME_SCRATCH_DIR"] = str(scratch_dir or "")
        env["SOLENETH_GAME_ALLOWED_HOSTS"] = ",".join(allowed_hosts)
        return env

    def _get_execution_env(self, args: Optional[dict] = None) -> dict:
        allowed_keys = set(SAFE_SUBPROCESS_ENV_KEYS) | _EXTRA_SAFE_ENV_KEYS
        env: Dict[str, str] = {}
        for key, val in os.environ.items():
            key_upper = key.upper()
            if key_upper in allowed_keys:
                env[key] = val
            elif key_upper.startswith("SOLENETH_") and not any(m in key_upper for m in _SECRET_KEY_MARKERS):
                env[key] = val
        python_path = env.get("PYTHONPATH", "")
        path_parts = []
        for candidate in (self.workspace_root, _REPO_ROOT, *(python_path.split(os.pathsep) if python_path else [])):
            if candidate and candidate not in path_parts:
                path_parts.append(candidate)
        env["PYTHONPATH"] = os.pathsep.join(path_parts)
        env["PYTHONIOENCODING"] = "utf-8"
        env["PYTHONUTF8"] = "1"
        if args is not None:
            env["SKILL_ARGS"] = json.dumps(args)
        return env

    @staticmethod
    def _extract_imported_modules(code: str) -> set[str]:
        modules: set[str] = set()
        if not code:
            return modules
        try:
            tree = ast.parse(code)
        except SyntaxError:
            return modules
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    name = (alias.name or "").strip()
                    if name:
                        modules.add(name)
                        modules.add(name.split(".")[0])
            elif isinstance(node, ast.ImportFrom):
                mod = (node.module or "").strip()
                if mod:
                    modules.add(mod)
                    modules.add(mod.split(".")[0])
                    for alias in node.names:
                        sub = (alias.name or "").strip()
                        if sub and sub != "*":
                            modules.add(f"{mod}.{sub}")
        return modules

    def _resolve_game_manager(self) -> Any:
        if self.game_manager is not None:
            return self.game_manager
        if callable(self.game_manager_getter):
            try:
                return self.game_manager_getter()
            except Exception:
                return None
        return None

    def _check_anti_cheat_guard(self, code: str) -> Optional[Dict[str, Any]]:
        imported = self._extract_imported_modules(code)
        matched = [
            mod for mod in imported
            if mod in _SENSITIVE_AUTOMATION_IMPORTS or mod.startswith("win32com.")
        ]
        if not matched:
            return None
        gm = self._resolve_game_manager()
        if not gm or not hasattr(gm, "get_running_protected_game"):
            return None
        try:
            protected = gm.get_running_protected_game()
        except Exception:
            protected = None
        if not protected:
            return None
        game_name = protected.get("display_name") or protected.get("game_id") or "protected game"
        msg = (
            f"Blocked GUI/OS automation script ({', '.join(sorted(set(matched)))}) because "
            f"anti-cheat-protected game '{game_name}' is currently running in the background. "
            "Pure data, math, and HTTP scripts remain allowed."
        )
        return {
            "status": "blocked",
            "block_reason": "anti_cheat_guard",
            "exit_code": 1,
            "error": msg,
            "message": msg,
        }

    def _run_subprocess_monitored(
        self,
        cmd: List[str],
        timeout: int,
        env: dict,
        peak_mb_out: Optional[List[float]] = None
    ) -> Tuple[int, str, str, float, float]:
        """
        Executes subprocess while sampling peak memory usage (MB) and wall-clock duration.
        Returns: (exit_code, stdout, stderr, elapsed_ms, peak_mb)
        """
        t0 = time.perf_counter()
        peak_mb = peak_mb_out if peak_mb_out is not None else [0.0]
        stop_monitor = threading.Event()

        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            cwd=self.workspace_root,
            env=env
        )

        def monitor_memory():
            try:
                ps_proc = psutil.Process(proc.pid)
                while not stop_monitor.is_set():
                    try:
                        mem = ps_proc.memory_info().rss / (1024 * 1024)
                        if mem > peak_mb[0]:
                            peak_mb[0] = mem
                    except (psutil.NoSuchProcess, psutil.AccessDenied):
                        break
                    time.sleep(0.01)
            except Exception:
                pass

        monitor_thread = threading.Thread(target=monitor_memory, daemon=True)
        monitor_thread.start()

        try:
            stdout, stderr = proc.communicate(timeout=max(1, min(120, timeout)))
            elapsed_ms = (time.perf_counter() - t0) * 1000
            stop_monitor.set()
            monitor_thread.join(timeout=0.1)
            exit_code = proc.returncode
            return exit_code, stdout or "", stderr or "", elapsed_ms, float(peak_mb[0])
        except subprocess.TimeoutExpired:
            stop_monitor.set()
            elapsed_ms = (time.perf_counter() - t0) * 1000
            try:
                parent = psutil.Process(proc.pid)
                for child in parent.children(recursive=True):
                    try:
                        child.kill()
                    except Exception:
                        pass
            except Exception:
                pass
            try:
                proc.kill()
                proc.wait(timeout=2)
            except Exception:
                pass
            monitor_thread.join(timeout=0.1)
            raise

    def execute_script(
        self,
        script_code: str,
        script_type: str = "python",
        description: str = "",
        args: Optional[dict] = None,
        timeout: int = 30,
        run_id: Optional[str] = None
    ) -> Dict:
        """
        Validates safety via AST gatekeeper (for Python), executes script in a background subprocess,
        records runtime telemetry, evaluates optimization queue rules, and returns immediately.

        Args:
            script_code: The raw script source code.
            script_type: 'python' or 'powershell'. Default is 'python'.
            description: Brief summary of what the script accomplishes.
            args: Optional dictionary of arguments passed to the script via SKILL_ARGS and CLI JSON.
            timeout: Maximum execution time in seconds.
            run_id: Optional explicit run identifier for tracing.

        Returns:
            Dict containing status, stdout, stderr, traceback, exit_code, duration_ms, and telemetry metrics.
        """
        script_clean = (script_code or "").strip()
        if not script_clean:
            logger.error("[SCRIPT ERROR] Script code cannot be empty.")
            return {
                "status": "error",
                "script_type": script_type,
                "error": "Script code cannot be empty.",
                "message": "Script execution aborted: No code provided."
            }

        st_lower = script_type.lower().strip()
        intent_key = description.strip().lower() or "unspecified_script_task"
        active_run_id = run_id or f"run_{uuid.uuid4().hex[:12]}"

        logger.info(f"[SCRIPT INVOKE] Type: {st_lower} | Desc: '{description}' | Args: {json.dumps(args or {}, default=str)}")
        logger.debug(f"[SCRIPT CODE]\n{script_clean}")

        # 1. Security Gatekeeper validation
        if st_lower in ("powershell", "ps1"):
            logger.warning("[SCRIPT BLOCKED] PowerShell script execution rejected by security policy (use Python).")
            return {
                "status": "blocked",
                "block_reason": "powershell_disabled",
                "script_type": st_lower,
                "description": description,
                "error": "PowerShell execution is disabled for security; please write a Python script instead.",
                "message": "PowerShell scripts are disabled by the safety gatekeeper. Rewrite the automation using Python (`script_type='python'`).",
                "execution_time_ms": 0.0,
                "retry_count": 0,
                "exit_code": 1,
                "traceback_history": ["PowerShell execution disabled; use Python."],
                "memory_peak_mb": 0.0,
                "run_id": active_run_id
            }
        elif st_lower == "python":
            is_safe, error_msg = validate_python_script(script_clean)
            if not is_safe:
                logger.warning(f"[SCRIPT BLOCKED] AST Gatekeeper rejected script: {error_msg}")
                # Record blocked attempt
                self.telemetry_db.record_run(
                    run_id=active_run_id,
                    intent_description=description,
                    original_code=script_clean,
                    execution_time_ms=0.0,
                    retry_count=0,
                    status="failed",
                    traceback=f"AST Gatekeeper Rejected: {error_msg}",
                    exit_code=1,
                    memory_peak_mb=0.0
                )
                return {
                    "status": "blocked",
                    "block_reason": "ast_gatekeeper",
                    "script_type": "python",
                    "description": description,
                    "error": f"AST Gatekeeper Rejected: {error_msg}",
                    "message": f"Script execution was blocked by the safety gatekeeper: {error_msg}",
                    "execution_time_ms": 0.0,
                    "retry_count": 0,
                    "exit_code": 1,
                    "traceback_history": [f"AST Gatekeeper Rejected: {error_msg}"],
                    "memory_peak_mb": 0.0,
                    "run_id": active_run_id
                }
            ac_block = self._check_anti_cheat_guard(script_clean)
            if ac_block:
                logger.warning(f"[SCRIPT BLOCKED] Anti-cheat background guard rejected script: {ac_block['error']}")
                return {
                    **ac_block,
                    "script_type": "python",
                    "description": description,
                    "execution_time_ms": 0.0,
                    "retry_count": 0,
                    "traceback_history": [ac_block["error"]],
                    "memory_peak_mb": 0.0,
                    "run_id": active_run_id,
                }
        else:
            logger.error(f"[SCRIPT ERROR] Unsupported script type '{script_type}'.")
            return {
                "status": "error",
                "script_type": script_type,
                "error": f"Unsupported script type '{script_type}'. Must be 'python'."
            }

        # 2. Cache script for logging and auditability
        ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        script_file = os.path.join(self.cache_dir, f"auto_script_{ts}.py")

        try:
            with open(script_file, "w", encoding="utf-8") as f:
                f.write(script_clean)
            logger.info(f"[SCRIPT CACHED] Saved to: {script_file}")
        except Exception as e:
            logger.error(f"[SCRIPT ERROR] Failed to save script to cache: {e}")
            return {
                "status": "error",
                "script_type": script_type,
                "error": f"Failed to save script to cache: {e}"
            }

        # 3. Build execution command
        cmd = self._build_python_cmd(script_file, args)

        # 4. Execute with runtime metrics instrumentation
        t0 = time.perf_counter()
        peak_mb_holder = [0.0]
        peak_mb = 0.0
        try:
            exit_code, stdout_raw, stderr_raw, elapsed_ms, peak_mb = self._run_subprocess_monitored(
                cmd=cmd,
                timeout=timeout,
                env=self._get_execution_env(args),
                peak_mb_out=peak_mb_holder
            )

            stdout = (stdout_raw or "").strip()
            stderr = (stderr_raw or "").strip()
            success = (exit_code == 0)

            # Cap output lengths for LLM context
            if len(stdout) > 2500:
                stdout = stdout[:2500] + "\n... [truncated]"
            if len(stderr) > 1500:
                stderr = stderr[:1500] + "\n... [truncated]"

            # Track traceback-driven self-correction history
            now = time.perf_counter()
            with self._history_lock:
                if not success:
                    # Record failure attempt for this intent
                    hist = self._failure_history.get(intent_key, {"count": 0, "tracebacks": [], "last_time": now})
                    hist["count"] += 1
                    err_entry = stderr if stderr else f"Exit code {exit_code}"
                    hist["tracebacks"].append(err_entry)
                    hist["last_time"] = now
                    self._failure_history[intent_key] = hist

                    retry_count = hist["count"]
                    traceback_history = list(hist["tracebacks"])
                    status = "failed"
                else:
                    # Successful recovery: check if this was a retry
                    hist = self._failure_history.pop(intent_key, None)
                    if hist and (now - hist.get("last_time", 0) < 180.0):
                        retry_count = hist.get("count", 0)
                        traceback_history = list(hist.get("tracebacks", []))
                    else:
                        retry_count = 0
                        traceback_history = []

                    # 5. Queuing Rule Evaluation
                    has_loop = check_polling_loop(script_clean)
                    has_unreleased = check_unreleased_com(script_clean)
                    is_slow = (elapsed_ms > 1500.0)
                    has_prior_retries = (retry_count >= 1)

                    if is_slow or has_prior_retries or has_loop or has_unreleased:
                        status = "queued_for_optimization"
                        reason = []
                        if is_slow: reason.append(f"Runtime > 1500ms ({elapsed_ms:.1f}ms)")
                        if has_prior_retries: reason.append(f"Retries >= 1 ({retry_count})")
                        if has_loop: reason.append("Polling loop detected")
                        if has_unreleased: reason.append("Unreleased COM handle detected")
                        logger.info(f"[REFLEXION QUEUE] Script '{active_run_id}' flagged for optimization: {', '.join(reason)}")
                    else:
                        status = "success"

            # 6. Record run in local telemetry database
            combined_traceback = "\n---\n".join(traceback_history) if traceback_history else stderr
            self.telemetry_db.record_run(
                run_id=active_run_id,
                intent_description=description,
                original_code=script_clean,
                execution_time_ms=elapsed_ms,
                retry_count=retry_count,
                status=status,
                traceback=combined_traceback,
                exit_code=exit_code,
                memory_peak_mb=peak_mb
            )

            # 7. Frequency-based auto-promotion evaluation for cached Python scripts
            if st_lower == "python" and ("scripts\\cache" in script_file or "scripts/cache" in script_file):
                clean_exec = bool(success)
                stats = self.telemetry_db.record_script_execution(
                    script_path=script_file,
                    intent_label=description or intent_key,
                    success=clean_exec,
                    returncode=exit_code if clean_exec else 1,
                    duration_ms=elapsed_ms
                )
                if stats.get("should_promote"):
                    from tools.skill_library import promote_cached_script
                    promote_cached_script(
                        source_script_path=script_file,
                        intent_label=description or intent_key,
                        script_hash=stats.get("script_hash")
                    )

            if success:
                logger.info(
                    f"[SCRIPT SUCCESS] Duration: {elapsed_ms:.1f}ms | PeakMem: {peak_mb:.1f}MB | "
                    f"Retries: {retry_count} | Queue: {status} | Output: {stdout[:300] if stdout else '(none)'}"
                )
                msg = f"Script executed successfully." + (f" ({description})" if description else "")
                if stdout:
                    msg += f" Output: {stdout}"
            else:
                logger.error(
                    f"[SCRIPT FAILED] Duration: {elapsed_ms:.1f}ms | ExitCode: {exit_code} | "
                    f"Retries: {retry_count} | Stderr: {stderr or stdout}"
                )
                msg = f"Script failed (exit code {exit_code})."
                if stderr:
                    msg += f" Traceback: {stderr}"
                elif stdout:
                    msg += f" Output: {stdout}"

            return {
                "status": "success" if success else "error",
                "script_type": st_lower,
                "exit_code": exit_code,
                "duration_ms": round(elapsed_ms, 1),
                "execution_time_ms": round(elapsed_ms, 1),
                "retry_count": retry_count,
                "traceback_history": traceback_history,
                "memory_peak_mb": round(peak_mb, 2),
                "run_id": active_run_id,
                "telemetry_status": status,
                "description": description,
                "file": script_file,
                "stdout": stdout,
                "stderr": stderr,
                "traceback": stderr if not success else "",
                "error": stderr if not success else "",
                "message": msg
            }

        except subprocess.TimeoutExpired:
            elapsed_ms = (time.perf_counter() - t0) * 1000
            peak_val = float(peak_mb_holder[0])
            logger.error(f"[SCRIPT TIMEOUT] Duration: {elapsed_ms:.1f}ms (Limit: {timeout}s) | File: {script_file}")
            self.telemetry_db.record_run(
                run_id=active_run_id,
                intent_description=description,
                original_code=script_clean,
                execution_time_ms=elapsed_ms,
                retry_count=0,
                status="failed",
                traceback=f"Execution timed out after {timeout} seconds.",
                exit_code=1,
                memory_peak_mb=peak_val
            )
            return {
                "status": "timeout",
                "script_type": st_lower,
                "exit_code": 1,
                "duration_ms": round(elapsed_ms, 1),
                "execution_time_ms": round(elapsed_ms, 1),
                "retry_count": 0,
                "traceback_history": [f"Execution timed out after {timeout} seconds."],
                "memory_peak_mb": round(peak_val, 2),
                "run_id": active_run_id,
                "telemetry_status": "failed",
                "description": description,
                "file": script_file,
                "error": f"Execution timed out after {timeout} seconds.",
                "message": f"Script timed out after {timeout} seconds."
            }
        except Exception as e:
            elapsed_ms = (time.perf_counter() - t0) * 1000
            peak_val = float(peak_mb_holder[0])
            logger.error(f"[SCRIPT ERROR] Duration: {elapsed_ms:.1f}ms | Error: {e}")
            self.telemetry_db.record_run(
                run_id=active_run_id,
                intent_description=description,
                original_code=script_clean,
                execution_time_ms=elapsed_ms,
                retry_count=0,
                status="failed",
                traceback=str(e),
                exit_code=1,
                memory_peak_mb=peak_val
            )
            return {
                "status": "error",
                "script_type": st_lower,
                "exit_code": 1,
                "duration_ms": round(elapsed_ms, 1),
                "execution_time_ms": round(elapsed_ms, 1),
                "retry_count": 0,
                "traceback_history": [str(e)],
                "memory_peak_mb": round(peak_val, 2),
                "run_id": active_run_id,
                "telemetry_status": "failed",
                "description": description,
                "file": script_file,
                "error": str(e),
                "traceback": str(e),
                "message": f"Script failed to run: {e}"
            }

    def execute_script_file(
        self,
        script_file: str,
        args: Optional[dict] = None,
        description: str = "",
        timeout: int = 30
    ) -> Dict:
        """
        Executes an existing script file from the Skill Library with arguments and telemetry tracking.
        """
        t0 = time.perf_counter()  # Ensure t0 is scoped to entire method execution
        if not os.path.exists(script_file):
            logger.error(f"[SKILL ERROR] Script file not found: {script_file}")
            return {
                "status": "error",
                "error": f"Script file not found: {script_file}",
                "message": f"Skill execution failed: '{script_file}' does not exist."
            }

        file_name = os.path.basename(script_file)
        logger.info(f"[SKILL INVOKE] File: {file_name} | Desc: '{description}' | Args: {json.dumps(args or {}, default=str)}")

        # Safety validation for all scripts executed via Python interpreter
        try:
            with open(script_file, "r", encoding="utf-8") as f:
                code = f.read()
            is_safe, error_msg = validate_python_script(code)
            if not is_safe:
                logger.warning(f"[SKILL BLOCKED] AST Gatekeeper rejected {file_name}: {error_msg}")
                return {
                    "status": "blocked",
                    "block_reason": "ast_gatekeeper",
                    "error": f"AST Gatekeeper Rejected: {error_msg}",
                    "message": f"Skill execution was blocked by the safety gatekeeper: {error_msg}"
                }
            ac_block = self._check_anti_cheat_guard(code)
            if ac_block:
                logger.warning(f"[SKILL BLOCKED] Anti-cheat background guard rejected {file_name}: {ac_block['error']}")
                return ac_block
        except Exception as e:
            logger.error(f"[SKILL ERROR] Failed reading script {file_name}: {e}")
            return {"status": "error", "error": f"Failed reading script: {e}"}

        cmd = self._build_python_cmd(script_file, args)

        try:
            exit_code, stdout_raw, stderr_raw, elapsed_ms, peak_mb = self._run_subprocess_monitored(
                cmd=cmd,
                timeout=timeout,
                env=self._get_execution_env(args)
            )

            stdout = (stdout_raw or "").strip()
            stderr = (stderr_raw or "").strip()
            success = (exit_code == 0)

            if len(stdout) > 2500:
                stdout = stdout[:2500] + "\n... [truncated]"
            if len(stderr) > 1500:
                stderr = stderr[:1500] + "\n... [truncated]"

            if success:
                logger.info(f"[SKILL SUCCESS] {file_name} | Duration: {elapsed_ms:.1f}ms | PeakMem: {peak_mb:.1f}MB | ExitCode: 0")
                msg = f"Skill '{file_name}' executed successfully." + (f" ({description})" if description else "")
                if stdout:
                    msg += f" Output: {stdout}"
            else:
                logger.error(f"[SKILL FAILED] {file_name} | Duration: {elapsed_ms:.1f}ms | ExitCode: {exit_code} | Stderr: {stderr or stdout}")
                msg = f"Skill '{file_name}' failed (exit code {exit_code})."
                if stderr:
                    msg += f" Traceback: {stderr}"
                elif stdout:
                    msg += f" Output: {stdout}"

            return {
                "status": "success" if success else "error",
                "exit_code": exit_code,
                "duration_ms": round(elapsed_ms, 1),
                "execution_time_ms": round(elapsed_ms, 1),
                "memory_peak_mb": round(peak_mb, 2),
                "description": description,
                "file": script_file,
                "stdout": stdout,
                "stderr": stderr,
                "traceback": stderr if not success else "",
                "error": stderr if not success else "",
                "message": msg
            }

        except subprocess.TimeoutExpired:
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            logger.error(f"[SKILL TIMEOUT] {file_name} | Duration: {elapsed_ms:.1f}ms (Limit: {timeout}s)")
            return {
                "status": "timeout",
                "success": False,
                "duration_ms": round(elapsed_ms, 1),
                "execution_time_ms": round(elapsed_ms, 1),
                "description": description,
                "file": script_file,
                "error": f"Execution timed out after {timeout} seconds.",
                "message": f"Skill timed out after {timeout} seconds."
            }
        except Exception as e:
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            logger.error(f"[SKILL ERROR] {file_name} | Duration: {elapsed_ms:.1f}ms | Error: {e}")
            return {
                "status": "error",
                "success": False,
                "duration_ms": round(elapsed_ms, 1),
                "execution_time_ms": round(elapsed_ms, 1),
                "description": description,
                "file": script_file,
                "error": str(e),
                "traceback": str(e),
                "message": f"Skill failed to run: {e}"
            }

    def execute_game_data_script(
        self,
        script_code: str,
        game_id: str = "",
        sandbox_config: Optional[Dict[str, Any]] = None,
        description: str = "",
        args: Optional[dict] = None,
        timeout: int = 30,
    ) -> Dict[str, Any]:
        """
        Validates and executes a read-only Game Data Python script inside an ephemeral
        scratch directory with `profile="game_data"` AST checks and `--read-only-game-data`
        runtime filesystem, SQLite, and HTTPS domain enforcement.
        """
        script_clean = (script_code or "").strip()
        if not script_clean:
            return {"status": "error", "exit_code": 1, "error": "Script code cannot be empty."}

        is_safe, error_msg = validate_python_script(script_clean, profile="game_data")
        if not is_safe:
            hint = ""
            if "urllib.request" in error_msg or "http.client" in error_msg:
                hint = " Use 'requests' or 'httpx' for allowed HTTPS API requests instead."
            return {
                "status": "blocked",
                "block_reason": "ast_gatekeeper",
                "exit_code": 1,
                "description": description,
                "error": f"AST Gatekeeper Rejected: {error_msg}{hint}",
                "message": f"Game data script blocked by safety policy: {error_msg}{hint}",
            }

        clamped_timeout = max(5, min(45, int(timeout or 30)))
        safe_gid = re.sub(r"[^a-zA-Z0-9_-]+", "_", str(game_id or "game")).strip("_") or "game"
        scratch_dir = tempfile.mkdtemp(prefix=f"soleneth_gd_{safe_gid}_")
        script_file = os.path.join(scratch_dir, "query_script.py")
        t0 = time.perf_counter()

        try:
            with open(script_file, "w", encoding="utf-8") as f:
                f.write(script_clean + "\n")

            cmd = self._build_game_data_cmd(script_file, args)
            env = self._get_game_data_execution_env(game_id, sandbox_config, scratch_dir, args=args)

            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                cwd=scratch_dir,
                env=env,
            )
            try:
                stdout_raw, stderr_raw = proc.communicate(timeout=clamped_timeout)
                elapsed_ms = (time.perf_counter() - t0) * 1000.0
                exit_code = int(proc.returncode or 0)
            except subprocess.TimeoutExpired:
                elapsed_ms = (time.perf_counter() - t0) * 1000.0
                try:
                    proc.kill()
                    proc.wait(timeout=2)
                except Exception:
                    pass
                return {
                    "status": "timeout",
                    "exit_code": 1,
                    "duration_ms": round(elapsed_ms, 1),
                    "description": description,
                    "error": f"Game data query timed out after {clamped_timeout}s.",
                    "message": f"Game data query timed out after {clamped_timeout}s.",
                }

            stdout = (stdout_raw or "").strip()
            stderr = (stderr_raw or "").strip()
            if len(stdout) > 2500:
                stdout = stdout[:2500] + "\n... [truncated]"
            if len(stderr) > 1500:
                stderr = stderr[:1500] + "\n... [truncated]"

            success = (exit_code == 0)
            msg = (
                f"Game data query succeeded." + (f" ({description})" if description else "")
                if success
                else f"Game data query failed (exit code {exit_code})."
            )
            if success and stdout:
                msg += f" Output: {stdout}"
            elif not success and stderr:
                msg += f" Error: {stderr}"

            return {
                "status": "success" if success else "error",
                "exit_code": exit_code,
                "duration_ms": round(elapsed_ms, 1),
                "description": description,
                "stdout": stdout,
                "stderr": stderr,
                "error": stderr if not success else "",
                "message": msg,
            }
        except Exception as e:
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            return {
                "status": "error",
                "exit_code": 1,
                "duration_ms": round(elapsed_ms, 1),
                "description": description,
                "error": str(e),
                "message": f"Game data query failed to execute: {e}",
            }
        finally:
            shutil.rmtree(scratch_dir, ignore_errors=True)


def execute_cached_script(script_path: str, intent_label: str = "adhoc_task", timeout_seconds: int = 30) -> tuple:
    """
    Executes a script in scripts/cache/ with subprocess isolation, 
    AST safety validation, and execution frequency tracking.
    """
    if not os.path.exists(script_path):
        return 1, "", f"Script file not found: {script_path}"

    try:
        with open(script_path, "r", encoding="utf-8") as f:
            code = f.read()
        is_safe, error_msg = validate_python_script(code)
        if not is_safe:
            return 1, "", f"AST Gatekeeper Rejected: {error_msg}"
    except Exception as e:
        return 1, "", f"Failed reading script: {e}"

    runner = ScriptRunner()
    t0 = time.perf_counter()
    try:
        returncode, stdout, stderr, execution_time_ms, _ = runner._run_subprocess_monitored(
            cmd=runner._build_python_cmd(script_path),
            timeout=timeout_seconds,
            env=runner._get_execution_env()
        )
    except subprocess.TimeoutExpired:
        returncode = 1
        stdout = ""
        stderr = f"Execution timed out after {timeout_seconds} seconds."
        execution_time_ms = (time.perf_counter() - t0) * 1000
    except Exception as e:
        returncode = 1
        stdout = ""
        stderr = str(e)
        execution_time_ms = (time.perf_counter() - t0) * 1000
    finally:
        runner.telemetry_db.close()

    success = (returncode == 0)

    # Record telemetry and evaluate auto-promotion
    if "scripts\\cache" in script_path or "scripts/cache" in script_path:
        stats = record_script_execution(
            script_path=script_path,
            intent_label=intent_label,
            success=success,
            returncode=returncode,
            duration_ms=execution_time_ms
        )

        if stats.get("should_promote"):
            from tools.skill_library import promote_cached_script
            promote_cached_script(
                source_script_path=script_path,
                intent_label=intent_label,
                script_hash=stats.get("script_hash")
            )

    return returncode, stdout, stderr

