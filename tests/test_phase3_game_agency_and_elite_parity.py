"""
Phase 3 Game Mode Safe Agency (Read-Only Data Sandbox), Tool Leak Closure,
Write-Only Clipboard Handoff, and Elite Dangerous Tool Parity Tests.
"""

import json
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from core.game_engine import GameEngine
from core.game_manager import GameManager
from core.script_bootstrap import _validate_game_https_url
from security.ast_gatekeeper import validate_python_script
from tools.dispatcher import ToolDispatcher
from tools.game_data_scripts import GameDataScriptStore
from tools.game_tools import register_game_tools
from tools.script_runner import ScriptRunner


class TestToolSurfaceAndDesktopIsolation(unittest.TestCase):
    def test_restored_and_sandbox_tools_registered_and_isolated_from_desktop(self):
        expected_restored = {
            "get_current_game_status",
            "pan_and_mark_map_location",
            "pan_game_map",
            "place_map_marker",
            "center_map_on_player",
            "spot_and_guide_map_landmark",
            "recall_game_memory",
            "calibrate_hud_bars",
            "adjust_vr_hud",
            "list_game_macros",
            "delete_game_macro",
            "save_game_trigger",
            "list_game_triggers",
        }
        expected_new = {
            "execute_game_data_script",
            "save_game_data_script",
            "run_game_data_script",
            "list_game_data_scripts",
            "copy_game_text_to_clipboard",
        }
        self.assertTrue(expected_restored <= GameEngine.CORE_GAME_TOOL_NAMES)
        self.assertTrue(expected_new <= GameEngine.CORE_GAME_TOOL_NAMES)

        with tempfile.TemporaryDirectory() as tmpdir:
            prof_path = os.path.join(tmpdir, "games.json")
            dispatcher = ToolDispatcher()
            ge = GameEngine(dispatcher=dispatcher, profiles_path=prof_path)
            try:
                ge.register_tools(dispatcher)
                ge.manager.game_mode_enabled = False

                mock_engine = MagicMock()
                mock_engine.game_engine = ge
                mock_engine.game_mgr = ge.manager
                dispatcher.engine = mock_engine
                dispatcher.game_engine = ge

                desktop_names = {d["name"] for d in dispatcher.get_core_declarations()}
                self.assertIn("adjust_vr_hud", desktop_names)
                self.assertIn("toggle_game_mode", desktop_names)

                leaked_game = (expected_restored - {"adjust_vr_hud"}) & desktop_names
                self.assertEqual(leaked_game, set(), f"Restored game tools leaked to Desktop: {leaked_game}")

                leaked_new = expected_new & desktop_names
                self.assertEqual(leaked_new, set(), f"Sandbox/clipboard tools leaked to Desktop: {leaked_new}")

                leaked_ext = set(ge._extension_tool_names) & desktop_names
                self.assertEqual(leaked_ext, set(), f"Extension tools leaked to Desktop: {leaked_ext}")
            finally:
                ge.stop()


class TestGameDataSandboxASTAndRuntime(unittest.TestCase):
    def test_game_data_ast_profile_allows_read_only_data_and_blocks_gui_writes(self):
        allowed = [
            "import json, math, statistics, datetime\nprint(math.sqrt(16))",
            "import sqlite3, csv\nfrom pathlib import Path\nprint(Path('sample.json').name)",
            "import requests\nprint(requests.codes.ok)",
        ]
        for code in allowed:
            ok, err = validate_python_script(code, profile="game_data")
            self.assertTrue(ok, f"Expected game_data AST to allow:\n{code}\nError: {err}")

        blocked = [
            "import win32gui",
            "import win32api",
            "import win32com.client",
            "import win32clipboard",
            "import ctypes",
            "import psutil",
            "import mss",
            "from PIL import Image",
            "import tools.gui_primitives",
            "import tools.os_controls",
            "import tools.screen_vision",
            "import tools.clipboard",
            "import subprocess",
            "import socket",
            "open('out.txt', 'w').write('x')",
            "from pathlib import Path\nPath('out.txt').write_text('x')",
            "import os\nos.makedirs('new_dir')",
        ]
        for code in blocked:
            ok, err = validate_python_script(code, profile="game_data")
            self.assertFalse(ok, f"Expected game_data AST to block:\n{code}")
            self.assertTrue(bool(err))

    def test_runtime_sandbox_read_only_db_files_and_https_allowlist(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            read_root = os.path.join(tmpdir, "game_telemetry")
            outside_root = os.path.join(tmpdir, "outside")
            os.makedirs(read_root, exist_ok=True)
            os.makedirs(outside_root, exist_ok=True)

            json_file = os.path.join(read_root, "Cargo.json")
            with open(json_file, "w", encoding="utf-8") as f:
                json.dump({"Inventory": [{"Name": "Gold", "Count": 4}]}, f)

            db_file = os.path.join(read_root, "game_state.db")
            conn = sqlite3.connect(db_file)
            conn.execute("CREATE TABLE items (name TEXT, qty INT)")
            conn.execute("INSERT INTO items VALUES ('Platinum', 12)")
            conn.commit()
            conn.close()

            outside_file = os.path.join(outside_root, "secret.txt")
            with open(outside_file, "w", encoding="utf-8") as f:
                f.write("top_secret")

            sandbox_cfg = {
                "read_roots": [read_root],
                "telemetry_dir": read_root,
                "data_dir": read_root,
                "allowed_hosts": ["api.allowed.example"],
            }
            runner = ScriptRunner(workspace_root=tmpdir, telemetry_db=MagicMock())

            # 1. Valid read of JSON + SQLite SELECT succeeds
            ok_script = (
                "import json, os, sqlite3\n"
                f"data = json.load(open({json_file!r}, 'r', encoding='utf-8'))\n"
                f"c = sqlite3.connect({db_file!r})\n"
                "row = c.execute('SELECT name, qty FROM items').fetchone()\n"
                "print(json.dumps({'cargo': data['Inventory'][0]['Name'], 'db': list(row)}))\n"
            )
            res_ok = runner.execute_game_data_script(
                ok_script,
                game_id="sample_sim",
                sandbox_config=sandbox_cfg,
                description="Read JSON and SQLite",
            )
            self.assertEqual(res_ok["status"], "success", f"Expected read script to pass: {res_ok}")
            self.assertIn("Gold", res_ok["stdout"])
            self.assertIn("Platinum", res_ok["stdout"])

            # 2. SQLite write blocked (PRAGMA query_only = ON)
            res_db_wr = runner.execute_game_data_script(
                f"import sqlite3\nc = sqlite3.connect({db_file!r})\nc.execute(\"INSERT INTO items VALUES ('Hack', 1)\")\n",
                game_id="sample_sim",
                sandbox_config=sandbox_cfg,
            )
            self.assertNotEqual(res_db_wr["status"], "success")
            self.assertIn("readonly", res_db_wr["stderr"].lower())

            # 3. Dynamic open write outside scratch blocked
            target_out_expr = repr(os.path.join(outside_root, "bad")) + " + '.txt'"
            res_wr = runner.execute_game_data_script(
                f"m = 'w'\nopen({target_out_expr}, m).write('x')\n",
                game_id="sample_sim",
                sandbox_config=sandbox_cfg,
            )
            self.assertNotEqual(res_wr["status"], "success")
            self.assertIn("PermissionError", res_wr["stderr"])

            # 4. Reading .env blocked
            res_env = runner.execute_game_data_script(
                "open('.' + 'env', 'r').read()\n",
                game_id="sample_sim",
                sandbox_config=sandbox_cfg,
            )
            self.assertNotEqual(res_env["status"], "success")
            self.assertIn("PermissionError", res_env["stderr"])

            # 5. HTTP unlisted host & localhost/IP blocked; allowlisted HTTPS host passes validator
            res_evil = runner.execute_game_data_script(
                "import requests\nrequests.get('https://evil.example.com/data', timeout=2)\n",
                game_id="sample_sim",
                sandbox_config=sandbox_cfg,
            )
            self.assertNotEqual(res_evil["status"], "success")
            self.assertIn("PermissionError", res_evil["stderr"])

            res_local = runner.execute_game_data_script(
                "import requests\nrequests.get('http://127.0.0.1:8080/', timeout=2)\n",
                game_id="sample_sim",
                sandbox_config=sandbox_cfg,
            )
            self.assertNotEqual(res_local["status"], "success")
            self.assertIn("PermissionError", res_local["stderr"])

            _validate_game_https_url("https://api.allowed.example/v1/query", {"api.allowed.example"})
            with self.assertRaises(PermissionError):
                _validate_game_https_url("http://api.allowed.example/v1/query", {"api.allowed.example"})
            with self.assertRaises(PermissionError):
                _validate_game_https_url("https://192.168.1.10/admin", {"192.168.1.10"})

    def test_per_game_data_script_persistence_and_write_only_clipboard(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            store_dir = os.path.join(tmpdir, "scripts", "game_data")
            lib_dir = os.path.join(tmpdir, "scripts", "library")
            os.makedirs(lib_dir, exist_ok=True)
            store = GameDataScriptStore(base_dir=store_dir)

            gm = GameManager(profiles_path=os.path.join(tmpdir, "games.json"))
            gm.data["active_profile"] = "test_sim"
            gm.data["profiles"] = {"test_sim": {"display_name": "Test Sim", "process_name": "sim.exe"}}

            dispatcher = ToolDispatcher()
            dispatcher.game_data_store = store
            dispatcher.script_runner = ScriptRunner(workspace_root=tmpdir, telemetry_db=MagicMock())
            tools = register_game_tools(dispatcher, gm)

            save_res = tools["save_game_data_script"](
                name="calc_ratio",
                description="Calculates cargo margin ratio",
                script_code="import json\nprint(json.dumps({'ratio': 2.5}))\n",
            )
            self.assertEqual(save_res["status"], "success")
            self.assertTrue(save_res["file"].startswith(os.path.realpath(store_dir)))
            self.assertEqual(os.listdir(lib_dir), [])

            list_res = tools["list_game_data_scripts"]()
            self.assertEqual(list_res["count"], 1)
            self.assertEqual(list_res["scripts"][0]["name"], "calc_ratio")

            run_res = tools["run_game_data_script"](name="calc_ratio")
            self.assertEqual(run_res["status"], "success")
            self.assertIn("2.5", run_res["stdout"])

            # Write-only clipboard handoff tests
            with patch("tools.clipboard.set_clipboard_text", return_value=True) as mock_set, patch(
                "tools.clipboard.get_clipboard_text", return_value="PRIVATE_CLIPBOARD"
            ) as mock_get:
                clip_ok = tools["copy_game_text_to_clipboard"]("Sol\n\r\tStation", label="system")
                self.assertEqual(clip_ok["status"], "success")
                self.assertEqual(clip_ok["text"], "Sol Station")
                mock_set.assert_called_once_with("Sol Station", record_history=False)
                mock_get.assert_not_called()

                clip_empty = tools["copy_game_text_to_clipboard"]("   \n\t  ")
                self.assertEqual(clip_empty["status"], "error")

                clip_long = tools["copy_game_text_to_clipboard"]("A" * 161)
                self.assertEqual(clip_long["status"], "error")


class TestEliteDangerousParityAndSandboxConfig(unittest.TestCase):
    def test_module_json_and_extension_sandbox_config_and_parity_tools(self):
        from assets.game_modules.elite_dangerous.extension import EliteDangerousExtension

        mod_path = Path("assets/game_modules/elite_dangerous/module.json")
        mod_json = json.loads(mod_path.read_text(encoding="utf-8"))
        sb = mod_json.get("game_data_sandbox") or {}
        self.assertIn("spansh.co.uk", sb.get("allowed_hosts", []))

        with tempfile.TemporaryDirectory() as tmpdir:
            ext = EliteDangerousExtension()
            gm = MagicMock()
            gm.get_profile.return_value = {"module_id": "elite_dangerous", "journal_dir": tmpdir}
            adapter = MagicMock()
            adapter.journal_dir = tmpdir
            gm.active_telemetry_adapter = adapter
            indexer = MagicMock()
            indexer.db_path = os.path.join(tmpdir, "history.db")
            indexer.query_history.return_value = {"success": True, "summary": {}}
            ext.journal_indexer = indexer
            gm.ed_journal_indexer = indexer

            cfg = ext.get_data_sandbox_config("elite_dangerous_64", profile={"module_id": "elite_dangerous"}, game_manager=gm)
            self.assertIsNotNone(cfg)
            self.assertIn("spansh.co.uk", cfg["allowed_hosts"])
            self.assertIn(os.path.abspath(tmpdir), cfg["read_roots"])

            disp = ToolDispatcher()
            added = ext.register_tools(disp, gm)
            for name in ("query_underworld", "query_system_intel", "manage_active_route", "plot_road_to_riches", "query_commander_history"):
                self.assertIn(name, added)

            # query_commander_history("summary") invokes catch_up()
            disp._custom_handlers["query_commander_history"](query_type="summary")
            indexer.catch_up.assert_called_once()

            # query_underworld full mode parity
            mock_uw = MagicMock()
            mock_uw.find_criminal_systems.return_value = {
                "success": True,
                "systems": [{"name": "AnarchyOne", "security_tier": "high"}],
            }
            mock_uw.find_record_cleaners.return_value = {
                "success": True,
                "stations": [{"name": "Cleaner Base", "system": "CleanSys"}],
            }
            mock_uw.plan_smuggling_corridor.return_value = {
                "success": True,
                "corridors": [{"source_system": "BuySys", "drop_system": "SellSys", "hops": [{"source_system": "BuySys", "source_station": "A", "drop_system": "SellSys", "drop_station": "B"}]}],
            }
            mock_uw.start_run.return_value = {
                "success": True,
                "target_system": "BuySys",
                "active_smuggling_run": {"run_id": "r1", "current_leg_index": 1, "total_legs": 2, "current_leg": {"system": "BuySys"}},
            }
            mock_uw.get_active_run.return_value = {"run_id": "r1", "mode": "corridor", "current_leg_index": 1, "total_legs": 2, "current_leg": {"system": "BuySys"}}
            mock_uw.advance_run.return_value = {"success": True, "target_system": "SellSys", "active_smuggling_run": {"run_id": "r1", "current_leg_index": 2}}
            mock_uw.continue_shadow_run.return_value = {"success": True, "added_hops": 5, "target_system": "ShadowNext", "active_smuggling_run": {"run_id": "r1"}}
            mock_uw.clear_run.return_value = {"success": True, "active_smuggling_run": None}
            ext.underworld = mock_uw

            with patch.object(ext, "_get_live_underworld_context", return_value={
                "system_name": "Sol", "station_name": "", "star_pos": [0, 0, 0],
                "min_pad": "M", "jump_range_ly": 50.0, "cargo_capacity": 256,
                "station_is_criminal": False, "docked": False,
            }), patch.object(ext, "_copy_system_to_clipboard", return_value=True) as mock_copy:
                uw_fn = disp._custom_handlers["query_underworld"]

                r_crim = uw_fn(mode="criminal_systems", security_filter="high", copy_top_target=True)
                self.assertEqual(r_crim["copied_system"], "AnarchyOne")
                self.assertTrue(r_crim["clipboard_copied"])

                r_clean = uw_fn(mode="record_cleaners", high_criminal_only=True, copy_top_target=True)
                self.assertEqual(r_clean["copied_system"], "CleanSys")

                r_start = uw_fn(mode="start_corridor")
                self.assertTrue(r_start["started"])
                self.assertEqual(r_start["target_system"], "BuySys")

                r_stat = uw_fn(mode="run_status")
                self.assertTrue(r_stat["active"])

                r_adv = uw_fn(mode="advance_run")
                self.assertTrue(r_adv["clipboard_copied"])
                mock_copy.assert_any_call("SellSys", gm)

                r_cont = uw_fn(mode="continue_shadow_run", extra_hops=4)
                self.assertEqual(r_cont["added_hops"], 5)

                r_clr = uw_fn(mode="clear_run")
                self.assertIsNone(r_clr["active_smuggling_run"])

            # plot_road_to_riches forwards max_ls
            with patch.object(ext, "handle_bridge_action", return_value={"success": True}) as mock_bridge:
                disp._custom_handlers["plot_road_to_riches"](max_results=12, max_ls=2000)
                mock_bridge.assert_called_once()
                self.assertEqual(mock_bridge.call_args[0][0], "plot_spansh_route")
                self.assertEqual(mock_bridge.call_args[0][1]["max_ls"], 2000)

            # query_system_intel & manage_active_route
            fake_intel = MagicMock()
            fake_intel.get_cached_system_intel.return_value = None
            fake_intel.build_system_intel_sync.return_value = {"bodies": [{"name": "Sol 1"}], "stations": []}
            fake_intel.build_material_traders_sync.return_value = {"traders": [{"name": "Trader Hub"}]}
            with patch("assets.game_modules.elite_dangerous.system_intel.get_ed_system_intel_manager", return_value=fake_intel):
                r_sys = disp._custom_handlers["query_system_intel"](query_type="system_summary", system_name="Sol")
                self.assertTrue(r_sys["success"])
                r_tr = disp._custom_handlers["query_system_intel"](query_type="material_traders", system_name="Sol")
                self.assertTrue(r_tr["success"])

            ext.plotter = MagicMock()
            ext.plotter.get_snapshot.return_value = {"active_route_type": "neutron", "routes": {"neutron": {"hops": []}}, "last_copied_hop": "Jackson's Lighthouse"}
            ext.plotter.copy_next_hop.return_value = {"success": True, "system": "Jackson's Lighthouse"}
            ext.plotter.skip_hop.return_value = {"success": True, "clipboard_copied": True}
            rt_fn = disp._custom_handlers["manage_active_route"]
            self.assertEqual(rt_fn(action="status")["active_route_type"], "neutron")
            self.assertEqual(rt_fn(action="copy_next_hop")["system"], "Jackson's Lighthouse")
            self.assertTrue(rt_fn(action="skip_hop")["success"])


if __name__ == "__main__":
    unittest.main()
