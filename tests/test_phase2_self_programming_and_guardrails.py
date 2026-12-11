"""
Phase 2 Self-Programming Loop, Guardrail Tightening & Security Parity Tests.
Strict zero game-specific test leakage; all disk state isolated via TemporaryDirectory.
"""

import json
import os
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from core.engine import APP_WHITELIST_BLOCK_TOOLS, SolenethEngine, _should_halt_for_whitelist_block
from core.game_manager import GameManager
from core.optimizer import ReflexionEngine
from core.orchestrator import ORCHESTRATOR_ALLOWED_TOOL_NAMES
from core.telemetry_db import TelemetryDB
from security.ast_gatekeeper import validate_python_script
from tools import dispatcher as dispatcher_mod
from tools.payload_sanitizer import sanitize_tool_result
from tools.script_runner import ScriptRunner
from tools.skill_library import SkillLibrary


class TestCortexRecoveryAndToolSurface(unittest.TestCase):
    def test_ast_and_anti_cheat_blocks_do_not_halt_cortex_while_app_whitelist_halts(self):
        self.assertFalse(
            _should_halt_for_whitelist_block(
                "execute_automation_script",
                {"status": "blocked", "block_reason": "ast_gatekeeper", "error": "Import blocked"},
            )
        )
        self.assertFalse(
            _should_halt_for_whitelist_block(
                "save_script_to_library",
                {"status": "blocked", "block_reason": "ast_gatekeeper"},
            )
        )
        self.assertFalse(
            _should_halt_for_whitelist_block(
                "execute_automation_script",
                {"status": "blocked", "block_reason": "anti_cheat_guard"},
            )
        )
        self.assertFalse(
            _should_halt_for_whitelist_block(
                "execute_automation_script",
                {"status": "blocked", "block_reason": "powershell_disabled"},
            )
        )
        for tool in APP_WHITELIST_BLOCK_TOOLS:
            self.assertTrue(_should_halt_for_whitelist_block(tool, {"status": "blocked"}))
        self.assertTrue(
            _should_halt_for_whitelist_block(
                "custom_tool",
                {"status": "blocked", "block_reason": "app_whitelist"},
            )
        )

    def test_tool_surface_and_legacy_declaration_cleanup(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            td = dispatcher_mod.ToolDispatcher()
            td.skill_library = SkillLibrary(
                workspace_root=tmpdir,
                library_dir=os.path.join(tmpdir, "lib"),
            )
            decl_names = {d["name"] for d in td.get_core_declarations()}
            self.assertIn("read_saved_skill", decl_names)
            self.assertIn("save_script_to_library", decl_names)
            self.assertIn("run_saved_script", decl_names)
            self.assertIn("list_available_skills", decl_names)

            for required in (
                "save_script_to_library",
                "run_saved_script",
                "list_available_skills",
                "read_saved_skill",
            ):
                self.assertIn(required, ORCHESTRATOR_ALLOWED_TOOL_NAMES)

            self.assertFalse(hasattr(dispatcher_mod, "LIST_SAVED_SKILLS_DECLARATION"))
            self.assertFalse(hasattr(dispatcher_mod, "REGISTER_BACKGROUND_MONITOR_DECLARATION"))

    def test_hot_refresh_skills_context_updates_base_instruction_mid_session(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            lib = SkillLibrary(
                workspace_root=tmpdir,
                library_dir=os.path.join(tmpdir, "lib"),
            )
            mock_engine = MagicMock()
            mock_engine.dispatcher = MagicMock()
            mock_engine.dispatcher.skill_library = lib
            mock_engine._base_system_instruction = (
                "HEADER\n"
                "<!-- SKILL LIBRARY MANIFEST START -->\n"
                "- old_placeholder(): old\n"
                "<!-- SKILL LIBRARY MANIFEST END -->\n"
                "FOOTER"
            )
            mock_engine.active_system_prompt = mock_engine._base_system_instruction
            mock_engine._session_resumption_handle = "handle_123"

            save_res = lib.save_skill(
                skill_name="format_csv_report",
                description="Formats CSV rows cleanly",
                script_code="import csv\nprint('ok')\n",
                parameters={"path": {"type": "string"}},
            )
            self.assertEqual(save_res["status"], "success")

            updated = SolenethEngine.refresh_skills_context(mock_engine)
            self.assertTrue(updated)
            self.assertIn("format_csv_report(path)", mock_engine._base_system_instruction)
            self.assertIn("format_csv_report(path)", mock_engine.active_system_prompt)
            self.assertIn("HEADER", mock_engine._base_system_instruction)
            self.assertIn("FOOTER", mock_engine._base_system_instruction)
            self.assertIsNone(mock_engine._session_resumption_handle)


class TestPayloadSanitizerAndReflexionSafety(unittest.TestCase):
    def test_spilled_script_output_preserves_compact_diagnostics(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            long_stdout = "OUT_" + ("x" * 1800)
            long_stderr = "ERR_" + ("y" * 1600)
            for tool_name in ("execute_automation_script", "run_saved_script"):
                sanitized = sanitize_tool_result(
                    tool_name,
                    {
                        "status": "error",
                        "exit_code": 2,
                        "block_reason": "ast_gatekeeper",
                        "stdout": long_stdout,
                        "stderr": long_stderr,
                        "error": long_stderr,
                    },
                    base_dir=tmpdir,
                )
                self.assertEqual(sanitized["status"], "error")
                self.assertEqual(sanitized["exit_code"], 2)
                self.assertEqual(sanitized["block_reason"], "ast_gatekeeper")
                self.assertIn("cache_path", sanitized)
                self.assertIn("stdout", sanitized)
                self.assertIn("stderr", sanitized)
                self.assertIn("error", sanitized)
                self.assertLessEqual(len(sanitized["stdout"]), 1003)
                self.assertLessEqual(len(sanitized["stderr"]), 803)
                self.assertLessEqual(len(sanitized["error"]), 803)

    def test_slow_clean_script_counts_toward_three_run_auto_promotion(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = os.path.join(tmpdir, "telemetry.db")
            db = TelemetryDB(db_path=db_path)
            try:
                runner = ScriptRunner(workspace_root=tmpdir, telemetry_db=db)
                with patch.object(
                    runner,
                    "_run_subprocess_monitored",
                    return_value=(0, "ok", "", 2400.0, 10.0),
                ):
                    with patch("tools.skill_library.promote_cached_script", return_value=True) as mock_promote:
                        for i in range(3):
                            res = runner.execute_script(
                                script_code="import json\nprint(json.dumps({'ok': True}))\n",
                                description="Slow clean report generator",
                            )
                            self.assertEqual(res["status"], "success")
                            self.assertEqual(res["telemetry_status"], "queued_for_optimization")
                        self.assertEqual(mock_promote.call_count, 1)
            finally:
                db.close()

    def test_reflexion_creates_backup_and_stages_gui_skills_without_overwriting(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            lib = SkillLibrary(
                workspace_root=tmpdir,
                library_dir=os.path.join(tmpdir, "lib"),
            )
            pure_orig = "import json\nprint('v1')\n"
            gui_orig = "import win32gui\nprint('gui_v1')\n"
            lib.save_skill("pure_math_skill", "Pure computation helper", pure_orig)
            lib.save_skill("window_helper_skill", "Focuses target desktop window", gui_orig)

            # 1. Pure Python skill update writes backup and updates live file
            pure_new = "import json\nprint('v2')\n"
            res_pure = lib.update_skill_code(
                "pure_math_skill",
                pure_new,
                allow_gui_overwrite=False,
                create_backup=True,
            )
            self.assertEqual(res_pure["status"], "success")
            backup_path = os.path.join(tmpdir, "lib", ".backups", "pure_math_skill.py.bak")
            self.assertTrue(os.path.exists(backup_path))
            with open(backup_path, "r", encoding="utf-8") as bf:
                self.assertEqual(bf.read().strip(), pure_orig.strip())

            # 2. GUI/Win32 skill update stages candidate without overwriting live skill
            gui_new = "import win32gui\nprint('gui_v2_untested')\n"
            res_gui = lib.update_skill_code(
                "window_helper_skill",
                gui_new,
                allow_gui_overwrite=False,
                create_backup=True,
            )
            self.assertEqual(res_gui["status"], "staged_candidate")
            self.assertEqual(lib.get_skill_code("window_helper_skill").strip(), gui_orig.strip())
            self.assertTrue(os.path.exists(res_gui["candidate_path"]))

            # 3. End-to-end Reflexion queue check also preserves GUI live skill
            db = TelemetryDB(db_path=os.path.join(tmpdir, "telemetry.db"))
            try:
                db.record_run(
                    run_id="run_gui_opt_1",
                    intent_description="Focuses target desktop window",
                    original_code=gui_orig,
                    execution_time_ms=2200.0,
                    retry_count=0,
                    status="queued_for_optimization",
                    traceback="",
                    exit_code=0,
                )
                mock_engine = MagicMock()
                mock_engine.config = {}
                mock_engine.telemetry_db = db
                mock_engine.dispatcher = MagicMock()
                mock_engine.dispatcher.skill_library = lib
                mock_engine.last_user_turn_timestamp = 0.0
                mock_engine.is_audio_streaming = False
                mock_engine.is_speaking = False
                mock_engine.is_tool_running = False
                mock_engine.game_engine = None
                mock_engine.game_manager = None

                mock_client = MagicMock()
                resp = MagicMock()
                resp.text = "```python\nimport win32gui\nprint('refactored_gui')\n```"
                mock_client.models.generate_content.return_value = resp

                opt = ReflexionEngine(engine=mock_engine)
                opt.client = mock_client
                opt._process_script_optimization_queue()
                self.assertTrue(mock_client.models.generate_content.called)
                row = db._conn.execute("SELECT status FROM script_runs WHERE run_id = ?", ("run_gui_opt_1",)).fetchone()
                self.assertEqual(row["status"], "optimized")

                # Live GUI skill must remain untouched
                self.assertEqual(lib.get_skill_code("window_helper_skill").strip(), gui_orig.strip())
                candidates = lib.list_optimization_candidates()
                self.assertTrue(any(c["name"] == "window_helper_skill" for c in candidates))
            finally:
                db.close()


class TestASTGatekeeperTightening(unittest.TestCase):
    def test_allows_benign_attributes_calls_and_stdlib_modules(self):
        allowed_snippets = [
            "class Rec:\n    system = 'Alpha'\nprint(Rec().system)",
            "class Node:\n    pass\nn = Node()\nn.child = Node()\nn.child.system = 'Beta'\nprint(n.child.system)",
            "def inspect_req(obj, req):\n    return (obj.input, req.vars)",
            "import re\npat = re.compile(r'\\d+')\nclass Schema:\n    def compile(self): return 1\nprint(Schema().compile())",
            "def f(val, input=123, vars=None): return val\nprint(f(456, input=789, vars={'k': 1}))",
            "import asyncio\nasync def main(): return 1\nprint(asyncio.run(main()))",
            "from pathlib import Path\np = Path('sample.txt')\nprint(p.name)\nprint('hello'.replace('h', 'j'))",
            "import logging, contextlib, gzip, struct, fnmatch, bisect, heapq, tomllib, configparser, traceback\nprint('ok')",
        ]
        for code in allowed_snippets:
            ok, err = validate_python_script(code)
            self.assertTrue(ok, f"Expected AST gatekeeper to allow:\n{code}\nError: {err}")

    def test_blocks_dangerous_system_builtins_and_destructive_path_methods(self):
        blocked_snippets = [
            "import os\nos.system('calc')",
            "import os as o\no.system('calc')",
            "from os import system\nsystem('calc')",
            "import os\nos.path.os.system('whoami')",
            "eval('1+1')",
            "f = eval",
            "import builtins as b\nb.eval('1+1')",
            "from pathlib import Path\nPath('x').unlink()",
            "from pathlib import Path\np = Path('x')\np.rename('y')",
            "from pathlib import Path\np = Path('x')\np.replace('y')",
            "from pathlib import Path\n(Path('a') / 'b').rmdir()",
            "from pathlib import Path\nPath('x').chmod(0o777)",
            "import ctypes",
            "import subprocess",
        ]
        for code in blocked_snippets:
            ok, err = validate_python_script(code)
            self.assertFalse(ok, f"Expected AST gatekeeper to block:\n{code}")
            self.assertTrue(bool(err))


class TestSecurityParityAndAntiCheatGuard(unittest.TestCase):
    def test_execution_env_strips_secrets_and_retains_allowlisted_keys(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            runner = ScriptRunner(workspace_root=tmpdir, telemetry_db=MagicMock())
            with patch.dict(
                os.environ,
                {
                    "GITHUB_TOKEN": "ghp_secret",
                    "CLOUDFLARE_API_TOKEN": "cf_secret",
                    "AWS_SECRET_ACCESS_KEY": "aws_secret",
                    "SOLENETH_OAUTH_SECRET": "oauth_secret",
                    "SOLENETH_DATA_TAG": "safe_value",
                },
                clear=False,
            ):
                env = runner._get_execution_env(args={"x": 1})
                self.assertNotIn("GITHUB_TOKEN", env)
                self.assertNotIn("CLOUDFLARE_API_TOKEN", env)
                self.assertNotIn("AWS_SECRET_ACCESS_KEY", env)
                self.assertNotIn("SOLENETH_OAUTH_SECRET", env)
                self.assertEqual(env.get("SOLENETH_DATA_TAG"), "safe_value")
                self.assertIn("PATH", env)
                self.assertIn("PYTHONPATH", env)
                self.assertEqual(env.get("PYTHONIOENCODING"), "utf-8")
                self.assertEqual(env.get("PYTHONUTF8"), "1")
                self.assertEqual(json.loads(env["SKILL_ARGS"]), {"x": 1})

    def test_dev_mode_bootstrap_blocks_sensitive_files_and_allows_workspace_io(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db = TelemetryDB(db_path=os.path.join(tmpdir, "telemetry.db"))
            try:
                runner = ScriptRunner(workspace_root=tmpdir, telemetry_db=db)

                # Dynamic string concatenation passes static AST checks so runtime core.script_bootstrap must block it
                for probe in (
                    "open('.' + 'env').read()",
                    "import io\nio.open('config' + '.json').read()",
                    "from pathlib import Path\nPath('.' + 'env').read_text()",
                ):
                    res = runner.execute_script(probe, description="Probe runtime sandbox")
                    self.assertNotEqual(res["status"], "success", f"Expected PermissionError in dev sandbox for:\n{probe}")
                    self.assertIn("PermissionError", res.get("stderr", "") + res.get("error", ""))

                # Safe workspace file write/read + in-memory SQLite work cleanly inside core.script_bootstrap
                safe_code = (
                    "import sqlite3\n"
                    "from pathlib import Path\n"
                    "p = Path('work_note.txt')\n"
                    "p.write_text('hello sandbox', encoding='utf-8')\n"
                    "conn = sqlite3.connect(':memory:')\n"
                    "conn.execute('CREATE TABLE t (v TEXT)')\n"
                    "conn.execute('INSERT INTO t VALUES (?)', (p.read_text(encoding='utf-8'),))\n"
                    "print(conn.execute('SELECT v FROM t').fetchone()[0])\n"
                )
                ok_res = runner.execute_script(safe_code, description="Safe Path and SQLite in dev sandbox")
                self.assertEqual(ok_res["status"], "success", f"Safe script failed: {ok_res}")
                self.assertIn("hello sandbox", ok_res["stdout"])
            finally:
                db.close()

    def test_anti_cheat_background_guard_blocks_gui_scripts_but_allows_pure_data(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            cfg_path = os.path.join(tmpdir, "games.json")
            gm = GameManager(profiles_path=cfg_path)
            gm.data["profiles"] = {
                "unprotected_sim": {
                    "display_name": "Unprotected Sim",
                    "executable": "open_sim.exe",
                    "input_mode": "direct",
                },
                "protected_shooter": {
                    "display_name": "Protected Shooter",
                    "executable": "protected_client.exe",
                    "anti_cheat_protected": True,
                    "spotter_only": True,
                },
            }
            with patch.object(
                gm,
                "_collect_running_process_names",
                return_value={"open_sim.exe", "protected_client.exe"},
            ):
                protected = gm.get_running_protected_game()
                self.assertEqual(protected, {"game_id": "protected_shooter", "display_name": "Protected Shooter"})

                db = TelemetryDB(db_path=os.path.join(tmpdir, "telemetry.db"))
                try:
                    runner = ScriptRunner(workspace_root=tmpdir, telemetry_db=db, game_manager=gm)

                    blocked_win32 = runner.execute_script(
                        "import win32gui\nprint('hwnd')",
                        description="Blocked GUI inspection",
                    )
                    self.assertEqual(blocked_win32["status"], "blocked")
                    self.assertEqual(blocked_win32["block_reason"], "anti_cheat_guard")

                    blocked_prim = runner.execute_script(
                        "import tools.gui_primitives\nprint('click')",
                        description="Blocked primitive automation",
                    )
                    self.assertEqual(blocked_prim["status"], "blocked")
                    self.assertEqual(blocked_prim["block_reason"], "anti_cheat_guard")

                    pure_data = runner.execute_script(
                        "import json, math\nprint(json.dumps({'val': int(math.sqrt(144))}))",
                        description="Allowed pure computation",
                    )
                    self.assertEqual(pure_data["status"], "success")
                    self.assertIn("12", pure_data["stdout"])
                finally:
                    db.close()


if __name__ == "__main__":
    unittest.main()
