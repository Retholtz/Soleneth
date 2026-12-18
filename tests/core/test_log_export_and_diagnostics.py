import json
import logging
import os
import re
import tempfile
import threading
import time
import unittest
import zipfile
from unittest.mock import MagicMock, patch

import numpy as np

from core import logger as soleneth_logger
from core.gui_bridge import GuiBridge
from core.paths import get_app_dir
from ui.hud_window import HudWindow
from ui.vr_overlay_manager import (
    is_blank_or_uniform_capture,
    render_vr_hud_fallback_rgba,
)


class _EventHook:
    def __init__(self):
        self._handlers = []

    def __iadd__(self, fn):
        self._handlers.append(fn)
        return self


class _FakeWindow:
    def __init__(self):
        self.events = MagicMock()
        self.events.closing = _EventHook()
        self.events.minimized = _EventHook()
        self.events.restored = _EventHook()
        self.events.moved = _EventHook()
        self.destroy = MagicMock()
        self.hide = MagicMock()
        self.evaluate_js = MagicMock()


class TestLogExportAndDiagnostics(unittest.TestCase):
    def test_setup_logging_keeps_root_at_debug_and_console_at_info(self):
        sol_logger = logging.getLogger("Soleneth")
        orig_handlers = list(sol_logger.handlers)
        orig_level = sol_logger.level
        orig_init = soleneth_logger._LOGGING_INITIALIZED
        orig_log_file = soleneth_logger._LOG_FILE
        orig_logs_dir = soleneth_logger._LOGS_DIR

        with tempfile.TemporaryDirectory() as tmpdir:
            try:
                sol_logger.handlers.clear()
                soleneth_logger._LOGGING_INITIALIZED = False
                soleneth_logger._LOGS_DIR = tmpdir
                soleneth_logger._LOG_FILE = os.path.join(tmpdir, "soleneth_debug.log")

                root = soleneth_logger.setup_logging(level=logging.INFO)
                self.assertEqual(root.level, logging.DEBUG)

                stream_handlers = [
                    h for h in root.handlers
                    if type(h) is logging.StreamHandler
                ]
                self.assertTrue(stream_handlers)
                self.assertEqual(stream_handlers[0].level, logging.INFO)

                soleneth_logger.get_logger("TestSub").debug("debug_probe_message")
                for h in root.handlers:
                    h.flush()

                with open(soleneth_logger._LOG_FILE, "r", encoding="utf-8") as fh:
                    contents = fh.read()
                self.assertIn("debug_probe_message", contents)
            finally:
                for h in list(sol_logger.handlers):
                    try:
                        h.close()
                    except Exception:
                        pass
                sol_logger.handlers.clear()
                for h in orig_handlers:
                    sol_logger.addHandler(h)
                sol_logger.setLevel(orig_level)
                soleneth_logger._LOGGING_INITIALIZED = orig_init
                soleneth_logger._LOGS_DIR = orig_logs_dir
                soleneth_logger._LOG_FILE = orig_log_file

    def test_sanitize_config_for_export_redacts_secrets_preserves_benign_fields(self):
        sample = {
            "api": {
                "api_key": "AIzaSyFakeKey123456",
                "empty_key": "",
                "agent_name": "Soleneth",
                "max_tokens": 4096,
                "token_budget": 100000,
                "tokens_per_minute": 60000,
                "context_tokens": 32000,
            },
            "sync": {
                "client_secret": "super-secret-value",
                "refresh_token": "1//0refresh",
                "access_token": "ya29.access",
                "enabled": True,
            },
            "companion": {
                "tunnel_token": "eyJhFakeTunnelToken",
                "password": "my-password",
            },
            "email_monitor": {
                "enabled": False,
                "app_password": "abcd efgh ijkl mnop",
                "folder": "INBOX",
            },
            "ui": {
                "hud_mode": "normal",
                "vr_runtime": "auto",
            },
            "custom_list": [
                "DPAPI:encrypted_blob",
                "sk-ant-12345",
                "ghp_githubtoken",
                "Bearer abc123",
                "normal_value",
            ],
        }

        sanitized = soleneth_logger.sanitize_config_for_export(sample)

        self.assertEqual(sanitized["api"]["api_key"], "[REDACTED]")
        self.assertEqual(sanitized["api"]["empty_key"], "")
        self.assertEqual(sanitized["api"]["agent_name"], "Soleneth")
        self.assertEqual(sanitized["api"]["max_tokens"], 4096)
        self.assertEqual(sanitized["api"]["token_budget"], 100000)
        self.assertEqual(sanitized["api"]["tokens_per_minute"], 60000)
        self.assertEqual(sanitized["api"]["context_tokens"], 32000)

        self.assertEqual(sanitized["sync"]["client_secret"], "[REDACTED]")
        self.assertEqual(sanitized["sync"]["refresh_token"], "[REDACTED]")
        self.assertEqual(sanitized["sync"]["access_token"], "[REDACTED]")
        self.assertTrue(sanitized["sync"]["enabled"])

        self.assertEqual(sanitized["companion"]["tunnel_token"], "[REDACTED]")
        self.assertEqual(sanitized["companion"]["password"], "[REDACTED]")

        self.assertFalse(sanitized["email_monitor"]["enabled"])
        self.assertEqual(sanitized["email_monitor"]["app_password"], "[REDACTED]")
        self.assertEqual(sanitized["email_monitor"]["folder"], "INBOX")

        self.assertEqual(sanitized["ui"]["hud_mode"], "normal")
        self.assertEqual(sanitized["ui"]["vr_runtime"], "auto")

        self.assertEqual(
            sanitized["custom_list"],
            ["[REDACTED]", "[REDACTED]", "[REDACTED]", "[REDACTED]", "normal_value"],
        )

    def test_export_diagnostic_logs_zip_bundles_logs_diagnostics_and_sanitized_config(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            logs_dir = os.path.join(tmpdir, "logs")
            os.makedirs(logs_dir, exist_ok=True)
            with open(os.path.join(logs_dir, "soleneth_debug.log"), "w", encoding="utf-8") as fh:
                fh.write("[INFO] debug log line\n")
            with open(os.path.join(logs_dir, "soleneth_debug.log.1"), "w", encoding="utf-8") as fh:
                fh.write("[INFO] rotated log line\n")
            with open(os.path.join(logs_dir, "startup.log"), "w", encoding="utf-8") as fh:
                fh.write("[FATAL] startup sample\n")

            bridge = MagicMock()
            bridge.get_raw_config.return_value = {
                "api": {"api_key": "AIzaSecret", "agent_name": "Soleneth"},
                "ui": {"hud_mode": "normal", "minimize_to_tray": True, "vr_runtime": "auto"},
            }
            bridge._current_hud_mode = "normal"
            bridge._overlay_visible = True
            bridge._engine = MagicMock(is_running=False)
            bridge.get_game_mode.return_value = {"game_mode_enabled": False, "active_profile": "", "is_running": False}

            hud_bridge = MagicMock()
            hud_bridge.get_vr_status.return_value = {"connected": False, "vr_runtime_pref": "auto"}

            zip_path = os.path.join(tmpdir, "exports", "diag.zip")
            res = soleneth_logger.export_diagnostic_logs_zip(
                zip_path,
                bridge=bridge,
                hud_bridge=hud_bridge,
                logs_dir=logs_dir,
            )

            self.assertTrue(res["success"])
            self.assertTrue(os.path.isfile(zip_path))
            with zipfile.ZipFile(zip_path, "r") as zf:
                names = set(zf.namelist())
                self.assertIn("logs/soleneth_debug.log", names)
                self.assertIn("logs/soleneth_debug.log.1", names)
                self.assertIn("logs/startup.log", names)
                self.assertIn("system_diagnostics.json", names)
                self.assertIn("config_sanitized.json", names)
                self.assertIn("README_DIAGNOSTICS.txt", names)

                diag = json.loads(zf.read("system_diagnostics.json").decode("utf-8"))
                self.assertIn("app_version", diag)
                self.assertIn("vr", diag)
                self.assertEqual(diag["hud"]["hud_mode"], "normal")

                cfg = json.loads(zf.read("config_sanitized.json").decode("utf-8"))
                self.assertEqual(cfg["api"]["api_key"], "[REDACTED]")
                self.assertEqual(cfg["api"]["agent_name"], "Soleneth")

    def test_gui_bridge_export_log_files_dialog_handles_export_extension_and_cancel(self):
        bridge = GuiBridge.__new__(GuiBridge)
        bridge._window = MagicMock()
        bridge._hud_bridge = None
        bridge.get_raw_config = MagicMock(return_value={"ui": {"hud_mode": "normal"}})

        with tempfile.TemporaryDirectory() as tmpdir:
            raw_dest = os.path.join(tmpdir, "my_logs_bundle")
            bridge._window.create_file_dialog.return_value = (raw_dest,)

            with patch("core.gui_bridge.export_diagnostic_logs_zip", return_value={"success": True, "exported_path": raw_dest + ".zip"}) as mock_exp:
                res = bridge.export_log_files_dialog()
                self.assertTrue(res["success"])
                mock_exp.assert_called_once()
                self.assertTrue(mock_exp.call_args[0][0].endswith(".zip"))

            bridge._window.create_file_dialog.return_value = None
            cancel_res = bridge.export_log_files_dialog()
            self.assertFalse(cancel_res["success"])
            self.assertTrue(cancel_res["cancelled"])

    def test_is_blank_or_uniform_capture_rejects_black_grey_and_accepts_rendered_hud(self):
        black = np.zeros((180, 440, 4), dtype=np.uint8)
        black[:, :, 3] = 255
        self.assertEqual(is_blank_or_uniform_capture(black), (True, "all_black"))

        slate_grey = np.full((180, 440, 4), [18, 22, 32, 255], dtype=np.uint8)
        self.assertEqual(is_blank_or_uniform_capture(slate_grey), (True, "uniform_blank"))

        mid_grey = np.full((180, 440, 4), [128, 128, 128, 255], dtype=np.uint8)
        self.assertEqual(is_blank_or_uniform_capture(mid_grey), (True, "uniform_blank"))

        border_only = np.full((180, 440, 4), [18, 22, 32, 255], dtype=np.uint8)
        border_only[0, :, :3] = 200
        border_only[-1, :, :3] = 200
        border_only[:, 0, :3] = 200
        border_only[:, -1, :3] = 200
        self.assertEqual(is_blank_or_uniform_capture(border_only), (True, "uniform_blank"))

        for mode in ("mini", "normal", "max"):
            rgba_bytes, w, h = render_vr_hud_fallback_rgba(
                mode=mode,
                agent_name="Soleneth",
                state="listening",
                caption_lines=["Commander: Status check", "[Soleneth] Systems nominal."],
            )
            arr = np.frombuffer(rgba_bytes, dtype=np.uint8).reshape((h, w, 4))
            self.assertEqual(is_blank_or_uniform_capture(arr), (False, "ok"))

    def test_static_ui_export_button_and_overlay_theme_contrast(self):
        root = get_app_dir()
        with open(os.path.join(root, "ui", "static", "index.html"), "r", encoding="utf-8") as fh:
            index_html = fh.read()
        with open(os.path.join(root, "ui", "static", "style.css"), "r", encoding="utf-8") as fh:
            style_css = fh.read()
        with open(os.path.join(root, "ui", "static", "overlay.html"), "r", encoding="utf-8") as fh:
            overlay_html = fh.read()

        actions_match = re.search(r'<div class="settings-actions">(.*?)</div>', index_html, re.S)
        self.assertIsNotNone(actions_match)
        self.assertIn('id="btnExportLogsSettings"', actions_match.group(1))
        self.assertIn("Export Log Files", actions_match.group(1))

        css_match = re.search(r"\.settings-actions\s*\{([^}]*)\}", style_css, re.S)
        self.assertIsNotNone(css_match)
        self.assertIn("justify-content: space-between", css_match.group(1))

        exchange_match = re.search(r"\.exchange-body\s*\{([^}]*)\}", overlay_html, re.S)
        self.assertIsNotNone(exchange_match)
        self.assertIn("color: var(--text-main)", exchange_match.group(1))
        self.assertNotIn("#f1f5f9", exchange_match.group(1))

        turn_match = re.search(r"\.turn-body\s*\{([^}]*)\}", overlay_html, re.S)
        self.assertIsNotNone(turn_match)
        self.assertIn("color: var(--text-main)", turn_match.group(1))
        self.assertNotIn("#f1f5f9", turn_match.group(1))

    def test_cleanup_arms_watchdog_before_audio_ducking_and_does_not_hang(self):
        call_order = []
        release_duck = threading.Event()

        def slow_duck_shutdown():
            call_order.append("duck_shutdown")
            release_duck.wait(timeout=10.0)

        duck_svc = MagicMock()
        duck_svc.shutdown.side_effect = slow_duck_shutdown

        bridge = MagicMock()
        bridge.get_raw_config.return_value = {"ui": {"minimize_to_tray": False}}
        bridge.get_overlay_position.return_value = (100, 100)
        bridge._is_shutting_down = False
        bridge._engine = MagicMock()
        bridge._engine.audio_ducking_service = duck_svc

        main_win = _FakeWindow()
        main_win.native = MagicMock()
        main_win.native.IsDisposed = False
        main_win.native.Disposing = False
        main_win.native.InvokeRequired = False
        overlay_win = _FakeWindow()

        with patch("ui.hud_window.webview.create_window", side_effect=[main_win, overlay_win]), \
             patch("ui.hud_window.SystemTrayManager", return_value=MagicMock()), \
             patch("ui.hud_window.clamp_window_position", return_value=(100, 100)):
            hud = HudWindow(bridge=bridge)

        mock_timer = MagicMock()

        def fake_timer(*args, **kwargs):
            call_order.append("watchdog_armed")
            return mock_timer

        try:
            with patch("ui.hud_window.threading.Timer", side_effect=fake_timer):
                t0 = time.perf_counter()
                hud._cleanup_before_window_close(destroy_main=False)
                elapsed = time.perf_counter() - t0
        finally:
            release_duck.set()

        self.assertLess(elapsed, 2.0)
        self.assertEqual(call_order[:2], ["watchdog_armed", "duck_shutdown"])
        mock_timer.start.assert_called_once()


if __name__ == "__main__":
    unittest.main()
