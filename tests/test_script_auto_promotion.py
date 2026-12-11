import os
import shutil
import unittest
import tempfile
import json
from unittest.mock import patch

import core.telemetry_db as telemetry_db_mod
import tools.skill_library as skill_library_mod
from core.telemetry_db import init_telemetry_db, record_script_execution
from tools.skill_library import promote_cached_script


class TestScriptAutoPromotion(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.mkdtemp(prefix="soleneth_autopromo_")
        self.temp_db_path = os.path.join(self.temp_dir, "telemetry.db")
        self.temp_lib_dir = os.path.join(self.temp_dir, "scripts", "library")
        self.temp_cat_path = os.path.join(self.temp_dir, "scripts", "skills_catalog.json")
        self.temp_cache_dir = os.path.join(self.temp_dir, "scripts", "cache")
        os.makedirs(self.temp_lib_dir, exist_ok=True)
        os.makedirs(self.temp_cache_dir, exist_ok=True)

        self._patches = [
            patch.object(telemetry_db_mod, "get_default_telemetry_db_path", return_value=self.temp_db_path),
            patch.object(skill_library_mod, "CATALOG_PATH", self.temp_cat_path),
            patch.object(skill_library_mod, "LIBRARY_DIR", self.temp_lib_dir),
            patch.object(skill_library_mod, "BUNDLED_LIBRARY_DIR", self.temp_lib_dir),
        ]
        for p in self._patches:
            p.start()

        init_telemetry_db()
        self.dummy_script = os.path.join(self.temp_dir, "test_clean_task.py")
        with open(self.dummy_script, "w", encoding="utf-8") as f:
            f.write("# Clean task\nprint('Execution OK')\n")

    def test_frequency_auto_promotion_threshold(self):
        intent = "test_clean_automation"

        res1 = record_script_execution(self.dummy_script, intent, success=True, returncode=0, duration_ms=120)
        self.assertFalse(res1["should_promote"])
        self.assertEqual(res1["clean_runs"], 1)

        res2 = record_script_execution(self.dummy_script, intent, success=True, returncode=0, duration_ms=115)
        self.assertFalse(res2["should_promote"])
        self.assertEqual(res2["clean_runs"], 2)

        res3 = record_script_execution(self.dummy_script, intent, success=True, returncode=0, duration_ms=118)
        self.assertTrue(res3["should_promote"])
        self.assertEqual(res3["clean_runs"], 3)

        promoted = promote_cached_script(self.dummy_script, intent, res3["script_hash"])
        self.assertTrue(promoted)

        with open(self.temp_cat_path, "r", encoding="utf-8") as f:
            catalog = json.load(f)
        matches = [s for s in catalog.get("skills", []) if s.get("intent") == intent]
        self.assertGreaterEqual(len(matches), 1)
        for m in matches:
            self.assertTrue(m["path"].startswith(self.temp_lib_dir))

    def test_failure_resets_consecutive_clean_runs(self):
        intent = "test_reset_on_error"
        script_file = os.path.join(self.temp_dir, "test_reset_script.py")
        with open(script_file, "w", encoding="utf-8") as f:
            f.write("# Reset test\nprint('Step 1')\n")

        r1 = record_script_execution(script_file, intent, success=True, returncode=0, duration_ms=80)
        self.assertEqual(r1["clean_runs"], 1)

        r2 = record_script_execution(script_file, intent, success=True, returncode=0, duration_ms=85)
        self.assertEqual(r2["clean_runs"], 2)

        r_err = record_script_execution(script_file, intent, success=False, returncode=1, duration_ms=90)
        self.assertEqual(r_err["clean_runs"], 0)
        self.assertFalse(r_err["should_promote"])

        r_next = record_script_execution(script_file, intent, success=True, returncode=0, duration_ms=82)
        self.assertEqual(r_next["clean_runs"], 1)
        self.assertFalse(r_next["should_promote"])

    def test_ast_revalidation_blocks_unsafe_promotion(self):
        unsafe_script = os.path.join(self.temp_dir, "unsafe_task.py")
        with open(unsafe_script, "w", encoding="utf-8") as f:
            f.write("import os\nos.system('echo unsafe')\n")

        promoted = promote_cached_script(unsafe_script, "unsafe_intent", "deadbeef12345678")
        self.assertFalse(promoted)

    def test_execute_cached_script_end_to_end(self):
        from tools.script_runner import execute_cached_script

        cached_script = os.path.join(self.temp_cache_dir, "test_e2e_cached_task.py")
        with open(cached_script, "w", encoding="utf-8") as f:
            f.write("# End-to-end cached script\nprint('E2E_CACHE_OK')\n")

        intent = "test_e2e_cache_intent"
        for _ in range(3):
            rc, out, err = execute_cached_script(cached_script, intent_label=intent, timeout_seconds=10)
            self.assertEqual(rc, 0)
            self.assertIn("E2E_CACHE_OK", out)

        with open(self.temp_cat_path, "r", encoding="utf-8") as f:
            catalog = json.load(f)
        matches = [s for s in catalog.get("skills", []) if s.get("intent") == intent]
        self.assertGreaterEqual(len(matches), 1)

    def tearDown(self):
        for p in reversed(self._patches):
            p.stop()
        shutil.rmtree(self.temp_dir, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
