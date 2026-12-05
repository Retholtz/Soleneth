import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


class TestCustomPanelSandbox(unittest.TestCase):
    def test_panel_discovery_precedence_and_size_limit(self):
        from core.game_modules import CUSTOM_PANEL_MAX_BYTES, get_game_custom_panel, validate_game_module

        ed_panel = get_game_custom_panel("elite_dangerous")
        self.assertTrue(ed_panel["has_panel"])
        self.assertEqual(ed_panel["panel_label"], "Bridge")
        self.assertIsNotNone(ed_panel["html"])
        self.assertIn("Waiting for Elite Dangerous Telemetry", ed_panel["html"])

        cd_panel = get_game_custom_panel("crimson_desert")
        self.assertFalse(cd_panel["has_panel"])
        self.assertIsNone(cd_panel["html"])

        # Precedence: user data/game_modules/elite_dangerous/panel.html beats bundled assets/
        with tempfile.TemporaryDirectory() as tmp:
            override_dir = Path(tmp) / "elite_dangerous"
            override_dir.mkdir(parents=True, exist_ok=True)
            (override_dir / "panel.html").write_text("<html><body>CUSTOM OVERRIDE PANEL</body></html>", encoding="utf-8")

            overridden = get_game_custom_panel("elite_dangerous", extra_dirs=[tmp])
            self.assertTrue(overridden["has_panel"])
            self.assertIn("CUSTOM OVERRIDE PANEL", overridden["html"])

            # Size guard > 1 MB
            (override_dir / "panel.html").write_text("X" * (CUSTOM_PANEL_MAX_BYTES + 64), encoding="utf-8")
            oversized = get_game_custom_panel("elite_dangerous", extra_dirs=[tmp])
            self.assertFalse(oversized["has_panel"])
            self.assertIsNone(oversized["html"])

        # validate_game_module preserves panel_label capped at 24 chars
        ok, clean, msg = validate_game_module({
            "module_id": "test_game",
            "display_name": "Test Game",
            "panel_label": "Very Long Custom Panel Label Name",
        })
        self.assertTrue(ok, msg)
        self.assertEqual(len(clean["panel_label"]), 24)

    def test_csp_injection_and_sandbox_isolation(self):
        from core.game_modules import inject_panel_csp

        with_head = "<!DOCTYPE html><html><head><title>Test</title></head><body>Hi</body></html>"
        injected = inject_panel_csp(with_head)
        self.assertIn("Content-Security-Policy", injected)
        self.assertIn("default-src 'none'", injected)
        self.assertIn("connect-src 'none'", injected)
        self.assertLess(injected.index("Content-Security-Policy"), injected.index("<title>"))

        no_head = "<div>Bare fragment</div>"
        injected_bare = inject_panel_csp(no_head)
        self.assertTrue(injected_bare.startswith('<meta http-equiv="Content-Security-Policy"'))

        js = (REPO_ROOT / "ui" / "static" / "games_tab.js").read_text(encoding="utf-8")
        self.assertIn("setAttribute('sandbox', 'allow-scripts')", js)
        self.assertIn("referrerPolicy = 'no-referrer'", js)
        for forbidden in ("allow-same-origin", "allow-popups", "allow-top-navigation", "allow-forms", "allow-modals"):
            self.assertNotIn(forbidden, js)
        self.assertNotIn("customPanelSlot.innerHTML", js)
        self.assertIn("mountedPanelIframe.srcdoc = ''", js)

    def test_bridge_security_allowlist_and_spotter_guard(self):
        from core.gui_bridge import GUIBridge

        mock_gm = MagicMock()
        mock_gm.data = {"active_profile": "valorant"}
        mock_gm.get_input_mode.return_value = "spotter_only"

        bridge = GUIBridge.__new__(GUIBridge)
        bridge.game_mgr = mock_gm
        bridge._engine = None
        bridge.engine = None
        bridge.send_chat_message = MagicMock(return_value={"success": True})

        blocked = bridge.panel_trigger_bind("valorant", "fire weapon")
        self.assertFalse(blocked["ok"])
        self.assertIn("Spotter-Only", blocked["error"])
        mock_gm.trigger_action.assert_not_called()

        mock_gm.get_input_mode.return_value = "autonomous"
        mock_gm.trigger_action.return_value = {"status": "executed"}
        allowed = bridge.panel_trigger_bind("elite_dangerous", "deploy landing gear")
        self.assertTrue(allowed["ok"])
        mock_gm.trigger_action.assert_called_once()

        long_chat = "A" * 700
        bridge.panel_send_chat(long_chat)
        sent_arg = bridge.send_chat_message.call_args[0][0]
        self.assertEqual(len(sent_arg), 500)

        js = (REPO_ROOT / "ui" / "static" / "games_tab.js").read_text(encoding="utf-8")
        self.assertIn("event.source !== mountedPanelIframe.contentWindow", js)
        self.assertIn("['soleneth:action', 'soleneth:toast', 'soleneth:trigger_bind', 'soleneth:speak', 'soleneth:send_chat']", js)
        self.assertIn("PANEL_ACTION_MAX_BURST = 5", js)
        self.assertIn("PANEL_ACTION_WINDOW_MS = 2000", js)

    def test_collapsible_sidebars_and_header_toggle_wired(self):
        html = (REPO_ROOT / "ui" / "static" / "index.html").read_text(encoding="utf-8")
        css = (REPO_ROOT / "ui" / "static" / "style.css").read_text(encoding="utf-8")
        app_js = (REPO_ROOT / "ui" / "static" / "app.js").read_text(encoding="utf-8")
        games_js = (REPO_ROOT / "ui" / "static" / "games_tab.js").read_text(encoding="utf-8")

        for tab_id in ("games", "projects", "roleplay", "stored_chats"):
            self.assertIn(f'data-sidebar-collapse="{tab_id}"', html)
            self.assertIn(f'data-sidebar-reopen="{tab_id}"', html)
            self.assertIn(f"{tab_id}:", app_js)

        self.assertIn("soleneth.sidebarCollapsed.", app_js)
        self.assertIn(".workspace-sidebar-collapsed", css)
        self.assertIn(".roleplay-layout.rp-sidebar-collapsed", css)
        self.assertIn("id=\"game-view-mode-toggle\"", html)
        self.assertIn("id=\"game-sandboxed-panel-container\"", html)
        self.assertNotIn("id=\"game-custom-panel-slot\"", html)
        self.assertIn("setTemporaryCollapse('games', true)", games_js)
        self.assertIn("restoreUserPreference('games')", games_js)

    def test_unified_desktop_and_phone_postmessage_bridge(self):
        from core.gui_bridge import GUIBridge

        mock_gm = MagicMock()
        mock_gm.data = {"active_profile": "elite_dangerous"}
        mock_gm.get_input_mode.return_value = "autonomous"
        mock_gm.trigger_action.return_value = {"status": "executed", "ack": "Deployed."}

        bridge = GUIBridge.__new__(GUIBridge)
        bridge.game_mgr = mock_gm
        bridge._engine = None
        bridge.engine = None
        bridge.send_chat_message = MagicMock(return_value={"success": True})

        ok_bind = bridge.panel_companion_action("trigger_bind", {"phrase": "deploy landing gear"})
        self.assertTrue(ok_bind["ok"])
        self.assertEqual(ok_bind["status"], "executed")

        ok_chat = bridge.panel_companion_action("send_chat", {"text": "Status report"})
        self.assertTrue(ok_chat["ok"])
        bridge.send_chat_message.assert_called_once_with("Status report")

        rejected = bridge.panel_companion_action("exec_shell", {"cmd": "whoami"})
        self.assertFalse(rejected["ok"])
        self.assertEqual(rejected["status"], "rejected")

        games_js = (REPO_ROOT / "ui" / "static" / "games_tab.js").read_text(encoding="utf-8")
        self.assertIn("DESKTOP_PANEL_ALLOWED_ACTIONS", games_js)
        self.assertIn("type: 'soleneth:action_result'", games_js)

        comp_js = (REPO_ROOT / "ui" / "static" / "companion.js").read_text(encoding="utf-8")
        self.assertIn("event.source !== iframe.contentWindow", comp_js)
        self.assertIn("COMPANION_ACTION_MAX_BURST = 5", comp_js)
        self.assertIn("COMPANION_ACTION_WINDOW_MS = 2000", comp_js)
        self.assertIn("status: 'rate_limited'", comp_js)
        self.assertIn("cache: 'no-store'", comp_js)
        self.assertIn("mountCompanionCustomPanel(nextGid, true)", comp_js)


if __name__ == "__main__":
    unittest.main()
