"""
Unit tests for Windows native spellcheck service, bridge RPC wiring,
right-click spellcheck menu integration, and 4-line Projects chat textarea.
"""

from pathlib import Path
from unittest import TestCase
from unittest.mock import MagicMock, patch

from core.spellcheck import SpellCheckService, check_and_suggest
from ui.hud_window import HUDBridge

ROOT = Path(__file__).resolve().parents[2]


class TestSpellCheckService(TestCase):
    def test_real_windows_spellcheck_misspelled_words(self):
        cases = {
            "suggustions": "suggestions",
            "sentance": "sentence",
            "recieve": "receive",
        }
        for typo, expected in cases.items():
            res = check_and_suggest(typo)
            self.assertTrue(res["available"], f"Spellcheck unavailable for {typo!r}")
            self.assertTrue(res["misspelled"], f"Expected {typo!r} to be flagged as misspelled")
            self.assertIn(expected, res["suggestions"], f"Expected {expected!r} in suggestions for {typo!r}: {res}")

    def test_real_windows_spellcheck_valid_and_non_alpha(self):
        ok = check_and_suggest("hello")
        self.assertTrue(ok["available"])
        self.assertFalse(ok["misspelled"])
        self.assertEqual(ok["suggestions"], [])

        for raw in ("", "   ", "12345", "?!...", None):
            res = check_and_suggest(raw)
            self.assertFalse(res["misspelled"])
            self.assertEqual(res["suggestions"], [])

    def test_add_and_ignore_use_mocked_checker(self):
        svc = SpellCheckService()
        mock_checker = MagicMock()
        svc._checker = mock_checker

        add_res = svc.add_to_dictionary("Soleneth")
        self.assertEqual(add_res, {"success": True, "word": "Soleneth"})
        mock_checker.Add.assert_called_once_with("Soleneth")

        ign_res = svc.ignore_word("Soleneth")
        self.assertEqual(ign_res, {"success": True, "word": "Soleneth"})
        mock_checker.Ignore.assert_called_once_with("Soleneth")

        bad_add = svc.add_to_dictionary("1234")
        self.assertFalse(bad_add["success"])
        bad_ign = svc.ignore_word("   ")
        self.assertFalse(bad_ign["success"])

    def test_unavailable_checker_graceful_fallback(self):
        svc = SpellCheckService()
        svc._unavailable_reason = "COM unavailable"

        res = svc.check_and_suggest("sentance")
        self.assertEqual(
            res,
            {"word": "sentance", "misspelled": False, "suggestions": [], "available": False},
        )
        self.assertFalse(svc.add_to_dictionary("Soleneth")["success"])
        self.assertFalse(svc.ignore_word("Soleneth")["success"])


class TestSpellCheckBridgeWiring(TestCase):
    def test_gui_bridge_spellcheck_methods(self):
        from core.gui_bridge import GuiBridge

        dummy = object.__new__(GuiBridge)
        with (
            patch("core.spellcheck.check_and_suggest", return_value={"word": "teh", "misspelled": True, "suggestions": ["the"], "available": True}) as mock_chk,
            patch("core.spellcheck.add_to_dictionary", return_value={"success": True, "word": "Soleneth"}) as mock_add,
            patch("core.spellcheck.ignore_word", return_value={"success": True, "word": "Soleneth"}) as mock_ign,
        ):
            self.assertEqual(dummy.get_spellcheck_suggestions("teh")["suggestions"], ["the"])
            self.assertTrue(dummy.spellcheck_add_word("Soleneth")["success"])
            self.assertTrue(dummy.spellcheck_ignore_word("Soleneth")["success"])
            mock_chk.assert_called_once_with("teh")
            mock_add.assert_called_once_with("Soleneth")
            mock_ign.assert_called_once_with("Soleneth")

    def test_hud_bridge_spellcheck_relays(self):
        mock_bridge = MagicMock()
        mock_bridge.get_raw_config.return_value = {"ui": {}}
        mock_bridge.get_spellcheck_suggestions.return_value = {"word": "teh", "misspelled": True, "suggestions": ["the"], "available": True}
        mock_bridge.spellcheck_add_word.return_value = {"success": True, "word": "Soleneth"}
        mock_bridge.spellcheck_ignore_word.return_value = {"success": True, "word": "Soleneth"}

        hud = HUDBridge(window=None, bridge=mock_bridge)
        self.assertEqual(hud.get_spellcheck_suggestions("teh")["suggestions"], ["the"])
        self.assertTrue(hud.spellcheck_add_word("Soleneth")["success"])
        self.assertTrue(hud.spellcheck_ignore_word("Soleneth")["success"])
        mock_bridge.get_spellcheck_suggestions.assert_called_once_with("teh")
        mock_bridge.spellcheck_add_word.assert_called_once_with("Soleneth")
        mock_bridge.spellcheck_ignore_word.assert_called_once_with("Soleneth")


class TestChatInputsAndSpellcheckUI(TestCase):
    def test_index_html_chat_inputs_and_projects_textarea(self):
        html = (ROOT / "ui" / "static" / "index.html").read_text(encoding="utf-8")
        self.assertIn(
            '<textarea id="projectChatInput" class="chat-input project-chat-textarea" rows="4" wrap="soft" spellcheck="true"',
            html,
        )
        self.assertIn('id="chatTextInput" class="chat-input" spellcheck="true"', html)
        self.assertIn('id="rpStoryChatInput" class="chat-input" spellcheck="true"', html)
        self.assertIn('<script src="spellcheck_menu.js?v=1"></script>', html)

    def test_overlay_html_spellcheck_integration(self):
        html = (ROOT / "ui" / "static" / "overlay.html").read_text(encoding="utf-8")
        self.assertIn('id="hudChatInput" class="hud-chat-input" spellcheck="true"', html)
        self.assertIn('<script src="spellcheck_menu.js?v=1"></script>', html)
        self.assertIn('#solenethSpellcheckMenu', html)
        self.assertIn('window.SolenethSpellcheck.isOpen()', html)

    def test_projects_js_enter_submit_and_shift_enter_newline(self):
        js = (ROOT / "ui" / "static" / "projects.js").read_text(encoding="utf-8")
        self.assertIn("e.key === 'Enter' && !e.shiftKey", js)
        self.assertIn("window.SolenethSpellcheck.isOpen()", js)

    def test_app_js_and_roleplay_js_guards(self):
        app_js = (ROOT / "ui" / "static" / "app.js").read_text(encoding="utf-8")
        self.assertIn('e.target.closest("#solenethSpellcheckMenu")', app_js)
        self.assertIn("window.SolenethSpellcheck.isOpen()", app_js)

        rp_js = (ROOT / "ui" / "static" / "roleplay.js").read_text(encoding="utf-8")
        self.assertIn("window.SolenethSpellcheck.isOpen()", rp_js)

    def test_style_css_project_textarea_4_lines_and_wrap(self):
        css = (ROOT / "ui" / "static" / "style.css").read_text(encoding="utf-8")
        self.assertIn(".dedicated-chat-form .project-chat-textarea", css)
        self.assertIn("calc(4 * 1.45em + 16px)", css)
        self.assertIn("white-space: pre-wrap;", css)
        self.assertIn("overflow-wrap: break-word;", css)
        self.assertIn(".spellcheck-context-menu", css)

    def test_spellcheck_menu_js_exists_and_exposes_api(self):
        js = (ROOT / "ui" / "static" / "spellcheck_menu.js").read_text(encoding="utf-8")
        self.assertIn("window.SolenethSpellcheck", js)
        self.assertIn("get_spellcheck_suggestions", js)
        self.assertIn("spellcheck_add_word", js)
        self.assertIn("spellcheck_ignore_word", js)
        self.assertIn("findWordAtPoint", js)
        self.assertIn("execCommand(\"insertText\"", js)
