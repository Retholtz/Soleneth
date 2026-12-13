"""
Unit tests for Tier 2 Delegation (Gemini 4 Argon Integration).
Validates on-demand task delegation for research dossiers, Python automation,
deep analysis, and ReflexionEngine configuration for thinking_level.
"""

import asyncio
import os
import shutil
import tempfile
import unittest
from unittest.mock import MagicMock, AsyncMock, patch

from tools.dispatcher import ToolDispatcher, DELEGATE_HEAVY_TASK_DECLARATION
from core.game_engine import GameEngine
from core.optimizer import ReflexionEngine
from core.config_manager import sync_config_schema


class TestTwoTierDelegation(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.test_dir = tempfile.mkdtemp()
        self.dossier_dir = os.path.join(self.test_dir, "dossiers")
        os.makedirs(self.dossier_dir, exist_ok=True)

        self.mock_config = {
            "primary_model_endpoint": "gemini-3.8-flash",
            "tier2_heavy_model": "gemini-4-argon",
            "tier2_thinking_level": "high",
            "tier2_thinking_budget": 2048,
            "api": {
                "model_id": "gemini-3.8-flash",
                "pro_model_id": "gemini-4-argon",
                "tier2_thinking_level": "high"
            }
        }
        self.dispatcher = ToolDispatcher(
            config_getter=lambda: self.mock_config
        )

    def tearDown(self):
        shutil.rmtree(self.test_dir, ignore_errors=True)

    def test_declarations_include_delegate_heavy_task(self):
        """Verifies delegate_heavy_task is present in core declarations and game tools."""
        core_decls = self.dispatcher.get_core_declarations()
        names = [d.get("name") for d in core_decls]
        self.assertIn("delegate_heavy_task", names)
        self.assertIn("export_research_dossier", names)

        # GameEngine core tools exclude Tier 2/3 desktop delegation tools
        self.assertNotIn("delegate_heavy_task", GameEngine.CORE_GAME_TOOL_NAMES)
        self.assertNotIn("export_research_dossier", GameEngine.CORE_GAME_TOOL_NAMES)

        # ToolDispatcher all declarations (sent to Gemini Live)
        all_decls = self.dispatcher.get_all_tool_declarations()
        all_names = [d.get("name") for d in all_decls]
        self.assertIn("delegate_heavy_task", all_names)
        self.assertIn("export_research_dossier", all_names)

    async def test_delegate_research_dossier_to_argon(self):
        """Verifies research dossier delegation passes thinking_level='high' to gemini-4-argon."""
        mock_client = MagicMock()
        mock_resp = MagicMock()
        mock_resp.text = "# Comprehensive Research Dossier\n\n| Item | Value |\n|---|---|\n| Test | Passed |\n"
        mock_client.models.generate_content.return_value = mock_resp
        self.dispatcher.genai_client = mock_client

        with patch("tools.dispatcher.export_research_dossier") as mock_export:
            mock_export.return_value = {
                "status": "success",
                "file_path": "/fake/path/dossier.md",
                "filename": "dossier.md",
                "char_count": len(mock_resp.text)
            }

            result = await self.dispatcher.dispatch("delegate_heavy_task", {
                "task_type": "research_dossier",
                "title": "Quantum_Computing_Analysis",
                "instructions": "Synthesize latest error-correction benchmarks.",
                "context_data": "Google Willow processor data."
            })

            self.assertEqual(result["status"], "success")
            self.assertEqual(result["task_type"], "research_dossier")
            self.assertEqual(result["file_path"], "/fake/path/dossier.md")

            # Check client call arguments
            call_kwargs = mock_client.models.generate_content.call_args[1]
            self.assertEqual(call_kwargs["model"], "gemini-4-argon")
            cfg = call_kwargs["config"]
            self.assertIn(str(cfg.thinking_config.thinking_level).lower(), ("high", "thinkinglevel.high", "'high'"))
            self.assertEqual(cfg.max_output_tokens, 65536)

            # Check export_research_dossier call
            mock_export.assert_called_once()
            export_kwargs = mock_export.call_args[1]
            self.assertEqual(export_kwargs["title"], "Quantum_Computing_Analysis")
            self.assertIn("| Item | Value |", export_kwargs["content_markdown"])

    async def test_delegate_heavy_task_pastes_when_requested(self):
        """Verifies delegate_heavy_task automatically invokes paste_markdown_to_target_app when paste_to_active_doc=True."""
        mock_client = MagicMock()
        mock_resp = MagicMock()
        mock_resp.text = "# Perfect Sourdough Guide\n\n| Day | Feeding |\n|---|---|\n| Day 1 | 50g flour + 50g water |\n"
        mock_client.models.generate_content.return_value = mock_resp
        self.dispatcher.genai_client = mock_client

        with patch("tools.dispatcher.paste_markdown_to_target_app") as mock_paste, \
             patch("tools.dispatcher.export_research_dossier") as mock_export:
            mock_export.return_value = {"status": "success", "file_path": "/fake/sourdough.md"}
            mock_paste.return_value = {"status": "success", "message": "Pasted"}

            result = await self.dispatcher.dispatch("delegate_heavy_task", {
                "task_type": "research_dossier",
                "title": "Sourdough_Guide",
                "instructions": "Create a detailed sourdough guide and paste into Google Docs.",
                "paste_to_active_doc": True,
                "target_app": "chrome"
            })

            self.assertEqual(result["status"], "success")
            self.assertTrue(result.get("pasted_to_doc"))
            mock_paste.assert_called_once()
            paste_args = mock_paste.call_args[0]
            self.assertIn("# Perfect Sourdough Guide", paste_args[0])

    async def test_delegate_python_automation_to_argon(self):
        """Verifies python automation task delegation generates and executes Python code."""
        mock_client = MagicMock()
        mock_resp = MagicMock()
        mock_resp.text = "```python\nimport sys\nprint('Argon script executed')\n```"
        mock_client.models.generate_content.return_value = mock_resp
        self.dispatcher.genai_client = mock_client

        with patch.object(self.dispatcher.script_runner, "execute_script") as mock_exec:
            mock_exec.return_value = {"status": "success", "stdout": "Argon script executed\n"}

            result = await self.dispatcher.dispatch("delegate_heavy_task", {
                "task_type": "python_automation",
                "title": "Clean Temp Files",
                "instructions": "Delete files older than 7 days in temp.",
                "execute_if_code": True
            })

            self.assertEqual(result["status"], "success")
            self.assertEqual(result["task_type"], "python_automation")
            self.assertIn("import sys", result["generated_code"])
            mock_exec.assert_called_once()

    async def test_delegate_deep_analysis_to_argon(self):
        """Verifies deep analysis delegation returns structured analysis."""
        mock_client = MagicMock()
        mock_resp = MagicMock()
        mock_resp.text = "Deep analytical findings with 3-step proof."
        mock_client.models.generate_content.return_value = mock_resp
        self.dispatcher.genai_client = mock_client

        result = await self.dispatcher.dispatch("delegate_heavy_task", {
            "task_type": "deep_analysis",
            "title": "Cryptographic Hash Comparison",
            "instructions": "Evaluate collision resistance."
        })

        self.assertEqual(result["status"], "success")
        self.assertEqual(result["task_type"], "deep_analysis")
        self.assertEqual(result["analysis"], "Deep analytical findings with 3-step proof.")


    async def test_export_dossier_shallow_stub_auto_enriches_via_argon(self):
        """Verifies that a shallow dossier stub passed to export_research_dossier auto-delegates to Argon."""
        mock_client = MagicMock()
        mock_resp = MagicMock()
        mock_resp.text = "# The Ultimate Sourdough Starter & Bread Guide (Argon High Reasoning)\n\n## Deep Science of Fermentation\nExhaustive details..."
        mock_client.models.generate_content.return_value = mock_resp
        self.dispatcher.genai_client = mock_client

        with patch("tools.dispatcher.export_research_dossier") as mock_export:
            mock_export.return_value = {
                "status": "success",
                "file_path": "/fake/path/sourdough.md",
                "filename": "sourdough.md",
                "char_count": len(mock_resp.text)
            }

            # Simulate Flash calling export_research_dossier with a 200-char stub
            result = await self.dispatcher.dispatch("export_research_dossier", {
                "title": "Sourdough_Guide_From_Scratch",
                "content_markdown": "# Sourdough Guide\nMix flour and water for 7 days.",
                "category": "general"
            })

            self.assertEqual(result["status"], "success")
            # Verified client was called because shallow stub was auto-enriched via Argon
            mock_client.models.generate_content.assert_called_once()
            call_kwargs = mock_client.models.generate_content.call_args[1]
            self.assertEqual(call_kwargs["model"], "gemini-4-argon")

    async def test_delegate_correspondence_omits_executive_summary(self):
        """Verifies that letters/resignation tasks route to correspondence prompt without executive summaries."""
        mock_client = MagicMock()
        mock_resp = MagicMock()
        mock_resp.text = "# Resignation Letter\n\nDear Stanley,\n\nPlease accept this letter as formal notice of my resignation...\n"
        mock_client.models.generate_content.return_value = mock_resp
        self.dispatcher.genai_client = mock_client

        with patch("tools.dispatcher.export_research_dossier") as mock_export:
            mock_export.return_value = {
                "status": "success",
                "file_path": "/fake/path/resignation.md",
                "filename": "resignation.md",
                "char_count": len(mock_resp.text)
            }

            result = await self.dispatcher.dispatch("delegate_heavy_task", {
                "task_type": "correspondence",
                "title": "Resignation Letter to Stanley Orlop",
                "instructions": "Let Stanley know he was a great mentor and friend.",
                "paste_to_active_doc": False
            })

            self.assertEqual(result["status"], "success")
            self.assertEqual(result["task_type"], "correspondence")
            mock_client.models.generate_content.assert_called_once()
            call_kwargs = mock_client.models.generate_content.call_args[1]
            prompt = call_kwargs["contents"]
            self.assertIn("STRICT PROHIBITION: DO NOT include an Executive Summary", prompt)
            self.assertIn("resignation", result["filename"].lower())

    async def test_paste_to_document_tool_dispatch(self):
        """Verifies paste_to_document dispatches to paste_markdown_to_target_app."""
        with patch("tools.dispatcher.paste_markdown_to_target_app") as mock_paste:
            mock_paste.return_value = {"status": "success", "message": "Pasted successfully"}
            result = await self.dispatcher.dispatch("paste_to_document", {
                "content_markdown": "# Quick Resignation\n\nDear Team, I am resigning effective Nov 1.",
                "target_app": "chrome"
            })
            self.assertEqual(result["status"], "success")
            mock_paste.assert_called_once()


class TestReflexionArgonConfig(unittest.TestCase):
    def test_reflexion_engine_argon_thinking_config(self):
        """Verifies ReflexionEngine defaults background optimization cleanly to Tier 2 (gemini-4-hydrogen, low)."""
        mock_engine = MagicMock()
        mock_engine.config = {
            "tier2_heavy_model": "gemini-4-argon",
            "tier2_thinking_level": "high",
            "tier2_thinking_budget": 2048,
        }
        engine = ReflexionEngine(engine=mock_engine)
        self.assertEqual(engine.heavy_model, "gemini-4-hydrogen")
        self.assertEqual(engine.thinking_level, "low")

        config = engine._build_generate_config(response_mime_type="application/json")
        self.assertIn(str(config.thinking_config.thinking_level).lower(), ("low", "thinkinglevel.low", "'low'"))
        self.assertEqual(config.max_output_tokens, 65536)
        self.assertEqual(config.response_mime_type, "application/json")

    def test_schema_sync_defaults_to_argon(self):
        """Verifies sync_config_schema defaults 3-tier endpoints cleanly to 4-live, Hydrogen Medium, and Neon High."""
        cfg = sync_config_schema({})
        self.assertEqual(cfg["primary_model_endpoint"], "gemini-4-live")
        self.assertEqual(cfg["tier2_moderate_model"], "gemini-4-hydrogen:medium")
        self.assertEqual(cfg["tier2_moderate_level"], "medium")
        self.assertEqual(cfg["tier3_heavy_model"], "gemini-4-neon:high")
        self.assertEqual(cfg["tier2_heavy_model"], "gemini-4-neon:high")
        self.assertEqual(cfg["tier2_thinking_level"], "high")
        self.assertEqual(cfg["tier3_thinking_level"], "high")
        self.assertEqual(cfg["api"]["pro_model_id"], "gemini-4-neon:high")


class TestProgramManagerWhitelist(unittest.TestCase):
    def test_program_manager_get_whitelist_names(self):
        """Verifies ProgramManager provides get_whitelist_names without AttributeError."""
        from core.program_manager import ProgramManager
        pm = ProgramManager()
        names = pm.get_whitelist_names()
        self.assertIsInstance(names, list)
        self.assertTrue(len(names) > 0)
        # Should include standard executables like chrome or notepad
        has_common = any("chrome" in n.lower() or "notepad" in n.lower() for n in names)
        self.assertTrue(has_common, "Expected common apps in program whitelist names")


class TestClipboardUtilities(unittest.TestCase):
    def test_clipboard_module_exports(self):
        """Verifies tools.clipboard and root clipboard provide necessary HTML/text functions."""
        import tools.clipboard as tc
        import clipboard as rc
        for mod in (tc, rc):
            self.assertTrue(callable(getattr(mod, "set_clipboard_html", None)))
            self.assertTrue(callable(getattr(mod, "set_clipboard_text", None)))
            self.assertTrue(callable(getattr(mod, "get_clipboard_text", None)))
            self.assertTrue(callable(getattr(mod, "format_windows_html_clipboard", None)))

        payload = tc.format_windows_html_clipboard("<p>Hello Soleneth</p>")
        self.assertIn(b"StartHTML:", payload)
        self.assertIn(b"<!--StartFragment--><p>Hello Soleneth</p><!--EndFragment-->", payload)

    def test_markdown_to_html_formatting(self):
        """Verifies markdown tables, headers, and lists are formatted into styled HTML with unescaped linebreaks."""
        from tools.clipboard import markdown_to_html_for_clipboard
        md = "# Heading 1\n## Heading 2\n- Item 1\n- Item 2\n\n| Day | Task |\n|---|---|\n| Day 1 | Feed 1.<br>Feed 2. |\n"
        html = markdown_to_html_for_clipboard(md)
        self.assertIn("<h1", html)
        self.assertIn("<h2", html)
        self.assertIn("<table", html)
        self.assertIn("<th", html)
        self.assertIn("white-space: nowrap", html)
        self.assertIn("<br/>", html)
        self.assertIn("Day 1", html)
        self.assertIn("<ul", html)

    def test_clean_markdown_typography(self):
        """Verifies LaTeX math, temperatures, operators, and chemical symbols are converted to clean Unicode."""
        from tools.clipboard import clean_markdown_typography
        raw = "Winter ($<19^\\circ\\text{C}$ / $66^\\circ\\text{F}$) with $CO_2$ and $H_2O$ and $\\pm 0.5^\\circ\\text{C}$"
        cleaned = clean_markdown_typography(raw)
        self.assertIn("<19°C", cleaned)
        self.assertIn("66°F", cleaned)
        self.assertIn("CO₂", cleaned)
        self.assertIn("H₂O", cleaned)
        self.assertIn("±0.5°C", cleaned)
        self.assertNotIn("\\circ", cleaned)
        self.assertNotIn("\\text", cleaned)

    def test_paste_markdown_to_target_app_accepts_target_app_kwarg(self):
        """Verifies paste_markdown_to_target_app accepts target_app without TypeError."""
        from tools.clipboard import paste_markdown_to_target_app
        with patch("tools.clipboard.set_clipboard_html", return_value=True), \
             patch("tools.os_controls.find_hwnd_by_query", return_value=12345), \
             patch("tools.os_controls.focus_window", return_value=True), \
             patch("tools.gui_primitives.GuiPrimitivesController.click", return_value={}), \
             patch("tools.gui_primitives.GuiPrimitivesController.press_key", return_value={}):
            res = paste_markdown_to_target_app("# Test Doc", target_app="chrome")
            self.assertEqual(res["status"], "success")
            self.assertEqual(res["app_name"], "chrome")

    def test_paste_markdown_auto_navigates_when_docs_not_open(self):
        """Verifies paste_markdown_to_target_app auto-navigates to docs.new when window is missing."""
        from tools.clipboard import paste_markdown_to_target_app
        call_seq = [None, 99999]  # First lookup returns None, second lookup after nav returns hwnd
        def fake_find_hwnd(*args, **kwargs):
            return call_seq.pop(0) if call_seq else 99999

        with patch("tools.clipboard.set_clipboard_html", return_value=True), \
             patch("tools.os_controls.find_hwnd_by_query", side_effect=fake_find_hwnd), \
             patch("tools.os_controls.navigate_browser") as mock_nav, \
             patch("tools.os_controls.focus_window", return_value=True), \
             patch("tools.gui_primitives.GuiPrimitivesController.click") as mock_click, \
             patch("tools.gui_primitives.GuiPrimitivesController.press_key", return_value={}), \
             patch("time.sleep", return_value=None):
            res = paste_markdown_to_target_app("# New Document", app_name="google docs")
            self.assertEqual(res["status"], "success")
            mock_nav.assert_called_with("https://docs.new")
            mock_click.assert_called_once()

    def test_paste_markdown_auto_navigates_when_target_app_is_chrome_and_docs_not_open(self):
        """Verifies paste_markdown_to_target_app auto-navigates to docs.new when target_app is generic chrome."""
        from tools.clipboard import paste_markdown_to_target_app
        # First lookup for "google docs" returns None; second lookup after nav returns hwnd
        call_seq = [None, 88888]
        def fake_find_hwnd(*args, **kwargs):
            return call_seq.pop(0) if call_seq else 88888

        with patch("tools.clipboard.set_clipboard_html", return_value=True), \
             patch("tools.os_controls.find_hwnd_by_query", side_effect=fake_find_hwnd), \
             patch("tools.os_controls.navigate_browser") as mock_nav, \
             patch("tools.os_controls.focus_window", return_value=True), \
             patch("tools.gui_primitives.GuiPrimitivesController.click") as mock_click, \
             patch("tools.gui_primitives.GuiPrimitivesController.press_key", return_value={}), \
             patch("time.sleep", return_value=None):
            res = paste_markdown_to_target_app("# Report", target_app="chrome")
            self.assertEqual(res["status"], "success")
            mock_nav.assert_called_with("https://docs.new")
            mock_click.assert_called_once()


class TestCompatibilityModules(unittest.TestCase):
    def test_heavy_reasoning_compatibility(self):
        """Verifies tools.heavy_reasoning exposes delegate_heavy_task."""
        from tools.heavy_reasoning import delegate_heavy_task
        self.assertTrue(callable(delegate_heavy_task))

    def test_os_controls_compatibility_aliases(self):
        """Verifies tools.os_controls exposes send_hotkey and type_text_to_foreground."""
        from tools.os_controls import send_hotkey, type_text_to_foreground
        self.assertTrue(callable(send_hotkey))
        self.assertTrue(callable(type_text_to_foreground))


class TestWakeWordWorkingChime(unittest.TestCase):
    def test_working_chime_exists_and_plays(self):
        """Verifies working chime sound file exists and play_chime_async handles 'working'."""
        import os
        from core.wake_word import play_chime_async, SOUNDS_DIR
        working_wav = os.path.join(SOUNDS_DIR, "working.wav")
        self.assertTrue(os.path.exists(working_wav), "working.wav must exist")
        # Ensure play_chime_async('working') does not raise
        play_chime_async("working")


class TestDispatcherDedupAndDossierExporter(unittest.TestCase):
    def test_tool_declarations_no_duplicates(self):
        from tools.dispatcher import ToolDispatcher
        dispatcher = ToolDispatcher()
        names = [d["name"] for d in dispatcher.get_core_declarations()]
        self.assertIn("list_available_skills", names)
        self.assertNotIn("list_saved_skills", names)
        self.assertIn("register_monitoring_task", names)
        self.assertNotIn("register_background_monitor", names)

    def test_dossier_export_file_creation_and_content(self):
        import os
        import tempfile
        import tools.dossier_exporter as de
        with tempfile.TemporaryDirectory() as tmpdir:
            dossier_dir = os.path.join(tmpdir, "dossiers")
            latest_link = os.path.join(tmpdir, "LATEST_DOSSIER.md")
            with patch.object(de, "DOSSIER_DIR", dossier_dir), \
                 patch.object(de, "LATEST_DOSSIER_LINK", latest_link):
                result = de.export_research_dossier(
                    title="Test Family Tree: Dr. Smith",
                    content_markdown="### Immediate Relatives\n- Brother: John\n- Sister: Mary\n- Location: Ohio",
                    category="genealogy",
                    open_immediately=False,
                )
                self.assertEqual(result["status"], "success")
                file_path = result["file_path"]
                self.assertTrue(os.path.exists(file_path))
                with open(file_path, "r", encoding="utf-8") as f:
                    content = f.read()
                self.assertIn("Test Family Tree: Dr. Smith", content)
                self.assertIn("Brother: John", content)
                self.assertTrue(os.path.exists(latest_link))
                with open(latest_link, "r", encoding="utf-8") as f:
                    self.assertEqual(content, f.read())

    def test_dossier_export_append_and_replace_in_place(self):
        """Verifies export_research_dossier updates existing files in place for append and replace modes."""
        import tools.dossier_exporter as de
        with tempfile.TemporaryDirectory() as tmpdir:
            dossier_dir = os.path.join(tmpdir, "dossiers")
            latest_link = os.path.join(tmpdir, "LATEST_DOSSIER.md")
            with patch.object(de, "DOSSIER_DIR", dossier_dir), \
                 patch.object(de, "LATEST_DOSSIER_LINK", latest_link):
                created = de.export_research_dossier(
                    title="Sappho Summary",
                    content_markdown="## 1. Executive Summary\nSappho of Lesbos.",
                    category="general",
                )
                self.assertEqual(created["status"], "success")
                orig_path = created["file_path"]

                # Append mode adds section to the exact same file without creating a second file
                appended = de.export_research_dossier(
                    title="Ignored Append Title",
                    content_markdown="## 5. References\n- Voigt, Eva-Maria (1971).",
                    category="general",
                    target_path=orig_path,
                    update_mode="append",
                )
                self.assertEqual(appended["status"], "success")
                self.assertTrue(appended["updated"])
                self.assertEqual(appended["update_mode"], "append")
                self.assertEqual(appended["file_path"], orig_path)
                self.assertEqual(len(os.listdir(dossier_dir)), 1)
                with open(orig_path, "r", encoding="utf-8") as f:
                    text_after_append = f.read()
                self.assertIn("Sappho of Lesbos.", text_after_append)
                self.assertIn("## 5. References", text_after_append)

                # Replace mode updates body in place while preserving original metadata header
                replaced = de.export_research_dossier(
                    title="Sappho Summary",
                    content_markdown="## 1. Executive Summary\nRevised Sappho overview.\n\n## 2. References\n- Neri (2021).",
                    category="general",
                    target_path=os.path.basename(orig_path),
                    update_mode="replace",
                )
                self.assertEqual(replaced["status"], "success")
                self.assertTrue(replaced["updated"])
                self.assertEqual(replaced["update_mode"], "replace")
                self.assertEqual(replaced["file_path"], orig_path)
                self.assertEqual(len(os.listdir(dossier_dir)), 1)
                with open(orig_path, "r", encoding="utf-8") as f:
                    text_after_replace = f.read()
                self.assertIn("Revised Sappho overview.", text_after_replace)
                self.assertIn("*Updated:", text_after_replace)
                self.assertNotIn("Sappho of Lesbos.", text_after_replace)

                # Non-existent target returns an error rather than silently creating a duplicate
                missing = de.export_research_dossier(
                    title="Missing",
                    content_markdown="Body",
                    target_path="does_not_exist.md",
                    update_mode="append",
                )
                self.assertEqual(missing["status"], "error")
                self.assertEqual(len(os.listdir(dossier_dir)), 1)


class TestDossierInPlaceDelegation(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.test_dir = tempfile.mkdtemp()
        self.dossier_dir = os.path.join(self.test_dir, "dossiers")
        self.latest_link = os.path.join(self.test_dir, "scratchpad", "latest_dossier.md")
        os.makedirs(self.dossier_dir, exist_ok=True)
        self.mock_config = {
            "primary_model_endpoint": "gemini-3.8-flash",
            "tier3_heavy_model": "gemini-4-neon:high",
            "tier2_heavy_model": "gemini-4-neon:high",
            "tier2_thinking_level": "high",
            "tier2_thinking_budget": 2048,
        }
        self.dispatcher = ToolDispatcher(config_getter=lambda: self.mock_config)

    def tearDown(self):
        shutil.rmtree(self.test_dir, ignore_errors=True)

    async def test_export_research_dossier_skips_enrichment_on_short_append(self):
        """Verifies short (<1500 char) direct dossier appends do not trigger shallow-stub regeneration."""
        import tools.dossier_exporter as de
        with patch.object(de, "DOSSIER_DIR", self.dossier_dir), \
             patch.object(de, "LATEST_DOSSIER_LINK", self.latest_link):
            created = de.export_research_dossier(
                title="Guide_Dossier",
                content_markdown="## Section 1\nOriginal content.",
                category="general",
            )
            orig_path = created["file_path"]
            self.dispatcher.genai_client = MagicMock()

            res = await self.dispatcher.dispatch("export_research_dossier", {
                "title": "Guide_Dossier",
                "content_markdown": "## References\n- Source A",
                "target_path": orig_path,
                "update_mode": "append",
            })
            self.assertEqual(res["status"], "success")
            self.assertTrue(res["updated"])
            self.assertEqual(res["file_path"], orig_path)
            self.dispatcher.genai_client.models.generate_content.assert_not_called()
            self.assertEqual(len(os.listdir(self.dossier_dir)), 1)

    async def test_delegate_heavy_task_infers_in_place_append_and_attaches_dossier(self):
        """Reproduces the Sappho scenario: omitting target_dossier_path still infers append, attaches source text, and updates in place."""
        import tools.dossier_exporter as de
        mock_client = MagicMock()
        mock_client.models.generate_content.side_effect = [
            MagicMock(text="## 1. Executive Summary\nSappho of Lesbos lived c. 630-570 BCE."),
            MagicMock(text="## 5. Extensive References\n- Voigt, E.-M. (1971). *Sappho et Alcaeus*."),
        ]
        self.dispatcher.genai_client = mock_client

        with patch.object(de, "DOSSIER_DIR", self.dossier_dir), \
             patch.object(de, "LATEST_DOSSIER_LINK", self.latest_link):
            r1 = await self.dispatcher.dispatch("delegate_heavy_task", {
                "task_type": "research_dossier",
                "title": "Executive Summary: Sappho",
                "instructions": "Create a comprehensive executive summary on Sappho.",
                "paste_to_active_doc": False,
            })
            self.assertEqual(r1["status"], "success")
            orig_path = r1["file_path"]

            # Follow-up immediately with same title + path only in instructions (just like the Sappho log)
            r2 = await self.dispatcher.dispatch("delegate_heavy_task", {
                "task_type": "research_dossier",
                "title": "Executive Summary: Sappho",
                "instructions": f"Update the existing dossier on Sappho ('{orig_path}') by appending an extensive list of references used.",
                "paste_to_active_doc": False,
            })
            self.assertEqual(r2["status"], "success")
            self.assertTrue(r2["updated"])
            self.assertEqual(r2["update_mode"], "append")
            self.assertEqual(r2["file_path"], orig_path)
            self.assertEqual(len(os.listdir(self.dossier_dir)), 1)

            # Verify Tier 3 received the original dossier text and append-only instructions
            second_prompt = mock_client.models.generate_content.call_args_list[1][1]["contents"]
            self.assertIn("AUTHORITATIVE SOURCE DOSSIER", second_prompt)
            self.assertIn("Sappho of Lesbos lived c. 630-570 BCE.", second_prompt)
            self.assertIn("APPENDING", second_prompt)

            with open(orig_path, "r", encoding="utf-8") as f:
                final_text = f.read()
            self.assertIn("Sappho of Lesbos lived c. 630-570 BCE.", final_text)
            self.assertIn("## 5. Extensive References", final_text)
            self.assertEqual(final_text.count("## 1. Executive Summary"), 1)

    async def test_delegate_heavy_task_uses_active_viewer_dossier_when_referenced(self):
        """Verifies active viewer dossier context allows in-place append when user refers to 'this dossier'."""
        import tools.dossier_exporter as de
        from core.document_viewer import clear_active_viewer_document, set_active_viewer_document

        mock_client = MagicMock()
        mock_client.models.generate_content.return_value = MagicMock(text="## Bibliography\n- Campbell (1982).")
        self.dispatcher.genai_client = mock_client

        with patch.object(de, "DOSSIER_DIR", self.dossier_dir), \
             patch.object(de, "LATEST_DOSSIER_LINK", self.latest_link):
            created = de.export_research_dossier(
                title="Sappho Paper",
                content_markdown="## Overview\nOriginal paper body.",
            )
            orig_path = created["file_path"]
            set_active_viewer_document("dossiers", os.path.basename(orig_path), orig_path, "Sappho Paper")
            try:
                res = await self.dispatcher.dispatch("delegate_heavy_task", {
                    "task_type": "research_dossier",
                    "title": "Add Bibliography",
                    "instructions": "Append a scholarly bibliography to the end of this dossier.",
                    "paste_to_active_doc": False,
                })
            finally:
                clear_active_viewer_document()

            self.assertEqual(res["status"], "success")
            self.assertTrue(res["updated"])
            self.assertEqual(res["file_path"], orig_path)
            self.assertEqual(len(os.listdir(self.dossier_dir)), 1)

    async def test_delegate_heavy_task_new_dossier_referencing_source_creates_second_file(self):
        """Verifies creating an explicitly NEW dossier from an existing source attaches the source but still creates a new file."""
        import tools.dossier_exporter as de
        mock_client = MagicMock()
        mock_client.models.generate_content.return_value = MagicMock(text="# Derived Guide\n\nNew standalone document.")
        self.dispatcher.genai_client = mock_client

        with patch.object(de, "DOSSIER_DIR", self.dossier_dir), \
             patch.object(de, "LATEST_DOSSIER_LINK", self.latest_link):
            src = de.export_research_dossier(
                title="Source Dossier",
                content_markdown="Key fact: Sappho composed in Aeolic Greek.",
            )
            res = await self.dispatcher.dispatch("delegate_heavy_task", {
                "task_type": "research_dossier",
                "title": "Teaching Guide",
                "instructions": f"Create a new dossier for high school students based on '{src['file_path']}'.",
                "paste_to_active_doc": False,
            })
            self.assertEqual(res["status"], "success")
            self.assertFalse(res["updated"])
            self.assertEqual(res["update_mode"], "create")
            self.assertNotEqual(res["file_path"], src["file_path"])
            self.assertEqual(len(os.listdir(self.dossier_dir)), 2)
            prompt = mock_client.models.generate_content.call_args[1]["contents"]
            self.assertIn("Sappho composed in Aeolic Greek.", prompt)


if __name__ == "__main__":
    unittest.main()
