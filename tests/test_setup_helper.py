import os
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from core.config_manager import has_configured_api_key, sync_config_schema
from core.sync_service import extract_portable_config, merge_portable_config


class TestSetupHelperConfigAndSync(unittest.TestCase):
    def test_sync_config_schema_defaults_setup_completed_false(self):
        cfg = sync_config_schema({})
        self.assertIn("setup_completed", cfg)
        self.assertFalse(cfg["setup_completed"])

        cfg_done = sync_config_schema({"setup_completed": True})
        self.assertTrue(cfg_done["setup_completed"])

    def test_has_configured_api_key(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertFalse(has_configured_api_key({}))
            self.assertFalse(has_configured_api_key({"api": {"api_key_encrypted": ""}}))

            with patch("core.config_manager.unprotect_secret", return_value="AIzaSyFakeKey12345"):
                self.assertTrue(has_configured_api_key({"api": {"api_key_encrypted": "enc_blob"}}))

            with patch("core.config_manager.unprotect_secret", return_value="   "):
                self.assertFalse(has_configured_api_key({"api": {"api_key_encrypted": "enc_blob"}}))

        with patch.dict(os.environ, {"GEMINI_API_KEY": "AIzaSyEnvKey99999"}, clear=True):
            self.assertTrue(has_configured_api_key({}))

    def test_setup_completed_is_strictly_machine_local(self):
        local_cfg = {
            "agent_name": "Soleneth",
            "setup_completed": True,
            "api": {"api_key_encrypted": "SECRET_ENC"},
        }
        portable = extract_portable_config(local_cfg)
        self.assertNotIn("setup_completed", portable)
        self.assertNotIn("api_key_encrypted", portable.get("api", {}))

        # Merging incoming portable config containing setup_completed=True must NOT flip local False -> True
        incoming = {"agent_name": "Soleneth", "setup_completed": True}
        fresh_machine = {"agent_name": "Soleneth", "setup_completed": False}
        merged = merge_portable_config(fresh_machine, incoming)
        self.assertFalse(merged["setup_completed"])

        # And pulling from a machine without setup_completed must preserve local True
        merged_existing = merge_portable_config({"agent_name": "Soleneth", "setup_completed": True}, {"agent_name": "Nova"})
        self.assertTrue(merged_existing["setup_completed"])


class TestSetupHelperBridgeApi(unittest.TestCase):
    def _make_bridge(self, tmpdir):
        from core.gui_bridge import GuiBridge

        cfg_path = os.path.join(tmpdir, "config.json")
        fake_engine = MagicMock()
        fake_engine.is_running = False
        fake_engine.genai_client = object()
        fake_engine.game_mgr = MagicMock()
        fake_engine.program_mgr = MagicMock()
        fake_engine.audio = None
        bridge = GuiBridge(config_path=cfg_path, engine=fake_engine)
        return bridge, fake_engine

    def test_save_setup_api_key_trims_encrypts_and_clears_client(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            bridge, fake_engine = self._make_bridge(tmpdir)
            with patch("core.gui_bridge.protect_secret", side_effect=lambda s: f"ENC:{s}"), \
                 patch("core.gui_bridge.unprotect_secret", side_effect=lambda s: s.replace("ENC:", "", 1)):
                res = bridge.save_setup_api_key('  "AIzaSyTestKey1234"  ')
                self.assertTrue(res["success"])
                self.assertTrue(res["has_key"])
                self.assertIsNone(fake_engine.genai_client)
                self.assertEqual(bridge._config["api"]["api_key_encrypted"], "ENC:AIzaSyTestKey1234")
                cfg = bridge.get_config()
                self.assertTrue(cfg["api"]["has_key"])
                self.assertNotIn("AIzaSyTestKey1234", cfg["api"]["api_key_display"])

    def test_save_setup_api_key_rejects_empty_or_masked(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            bridge, _ = self._make_bridge(tmpdir)
            self.assertFalse(bridge.save_setup_api_key("")["success"])
            self.assertFalse(bridge.save_setup_api_key("   ")["success"])
            self.assertFalse(bridge.save_setup_api_key("****")["success"])
            self.assertFalse(bridge.save_setup_api_key("••••")["success"])

    def test_test_gemini_api_key_categories(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            bridge, _ = self._make_bridge(tmpdir)

            # 1. Missing key
            with patch.dict(os.environ, {}, clear=True):
                res = bridge.test_gemini_api_key("")
                self.assertFalse(res["success"])
                self.assertEqual(res["category"], "missing")

            # 2. Valid key
            ok_client = MagicMock()
            ok_client.models.generate_content.return_value = MagicMock()
            with patch("core.engine._create_genai_client", return_value=ok_client):
                res = bridge.test_gemini_api_key("AIzaSyValidKey")
                self.assertTrue(res["success"])
                self.assertEqual(res["category"], "ok")

            # 3. Invalid key (401/400) — raw key must NOT leak
            secret_val = "AIzaSySUPERSECRETKEY9999"
            bad_client = MagicMock()
            bad_client.models.generate_content.side_effect = RuntimeError(
                f"400 API_KEY_INVALID: bad key {secret_val}"
            )
            with patch("core.engine._create_genai_client", return_value=bad_client):
                res = bridge.test_gemini_api_key(secret_val)
                self.assertFalse(res["success"])
                self.assertEqual(res["category"], "invalid_key")
                self.assertNotIn(secret_val, res["message"])

            # 4. Billing / Quota (429 / 402)
            quota_client = MagicMock()
            quota_client.models.generate_content.side_effect = RuntimeError(
                "429 RESOURCE_EXHAUSTED: Quota exceeded for project"
            )
            with patch("core.engine._create_genai_client", return_value=quota_client):
                res = bridge.test_gemini_api_key("AIzaSyQuotaKey")
                self.assertFalse(res["success"])
                self.assertEqual(res["category"], "billing_or_quota")
                self.assertIn("billing_url", res)

            # 5. Network error
            net_client = MagicMock()
            net_client.models.generate_content.side_effect = ConnectionError("timed out connecting")
            with patch("core.engine._create_genai_client", return_value=net_client):
                res = bridge.test_gemini_api_key("AIzaSyNetKey")
                self.assertFalse(res["success"])
                self.assertEqual(res["category"], "network")


class TestInitializeWindowTrayGuard(unittest.TestCase):
    def test_start_minimized_overridden_without_api_key(self):
        import main

        mock_win = MagicMock()
        with patch("main.load_config", return_value={"start_minimized": True, "api": {}}), \
             patch("main.has_configured_api_key", return_value=False):
            main.initialize_window(mock_win)
            mock_win.show.assert_called_once()
            mock_win.minimize.assert_not_called()

    def test_start_minimized_honored_with_api_key(self):
        import main

        mock_win = MagicMock()
        with patch("main.load_config", return_value={"start_minimized": True, "api": {"api_key_encrypted": "x"}}), \
             patch("main.has_configured_api_key", return_value=True):
            main.initialize_window(mock_win)
            mock_win.minimize.assert_called_once()
            mock_win.show.assert_not_called()


class TestSetupHelperFrontendBootstrapGuards(unittest.TestCase):
    def _read_static(self, filename: str) -> str:
        repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(repo_root, "ui", "static", filename), "r", encoding="utf-8") as fh:
            return fh.read()

    def test_app_js_waits_for_get_config_before_bootstrapping_ui(self):
        app_js = self._read_static("app.js")
        self.assertIn("function isPywebviewApiReady()", app_js)
        self.assertIn('typeof window.pywebview.api.get_config === "function"', app_js)
        self.assertIn("if (isPywebviewApiReady())", app_js)
        # Ensure the old blind 3000ms fallback inside the bootstrap block is gone
        start = app_js.index("function isPywebviewApiReady()")
        end = app_js.index("function updateSilenceDisplay(")
        bootstrap_block = app_js[start:end]
        self.assertNotIn("setTimeout(", bootstrap_block)
        self.assertNotIn("3000", bootstrap_block)

    def test_app_js_guards_setup_helper_auto_open_on_config_loaded(self):
        app_js = self._read_static("app.js")
        self.assertIn("let configLoaded = await this.loadConfig();", app_js)
        self.assertIn(
            'if (configLoaded && this.currentConfig && typeof this.currentConfig === "object")',
            app_js,
        )
        self.assertIn("Skipping Setup Helper auto-open because config could not be loaded", app_js)
        # toggleAssistant should attempt loadConfig() if currentConfig is missing
        self.assertIn(
            'if (!this.currentConfig && typeof window.pywebview.api.get_config === "function")',
            app_js,
        )

    def test_overlay_html_waits_for_populated_pywebview_api(self):
        overlay_html = self._read_static("overlay.html")
        self.assertIn("Object.keys(window.pywebview.api).length > 0", overlay_html)
        self.assertIn("if (isOverlayApiReady())", overlay_html)


if __name__ == "__main__":
    unittest.main()
