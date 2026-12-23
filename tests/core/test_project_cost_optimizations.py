"""Tests for Project Agent cost optimizations: targeted loading, prefix caching, and surgical file tools."""

from __future__ import annotations

import os
import shutil
import tempfile
import unittest

from PIL import Image

from core.notebooklm_service import NotebookLMService
from core.project_agent import (
    ProjectReasoningRunner,
    extract_mentioned_project_files,
    should_eager_load_project_docs,
)
from core.project_service import ProjectService
from core.session_manager import SessionManager
from tools.dispatcher import ToolDispatcher
from tools.project_tools import register_project_tools


class TestProjectCostOptimizations(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.test_dir = tempfile.mkdtemp(prefix="soleneth_proj_cost_")
        self.project_svc = ProjectService(
            base_dir=os.path.join(self.test_dir, "data", "projects"),
            manifest_path=os.path.join(self.test_dir, "data", "projects.json"),
        )
        self.session_mgr = SessionManager(
            sessions_dir=os.path.join(self.test_dir, "data", "sessions")
        )
        self.project_svc.create_project("web_site", "Soleneth Web Site", "Landing page", "")

        # Populate representative files mirroring the real project
        self.project_svc.add_file("web_site", "Discord.md", b"Discord invite: https://discord.gg/test", source_type="upload")
        self.project_svc.add_file("web_site", "Soleneth_-_YouTube.md", b"YouTube: https://youtube.com/@soleneth", source_type="upload")
        self.project_svc.add_file("web_site", "site_blueprint.md", b"BLUEPRINT SECRET SENTINEL", source_type="upload")
        self.project_svc.add_file("web_site", "GitHub_-_Retholtz_Soleneth.md", b"GITHUB SENTINEL", source_type="upload")
        big_html = "<!DOCTYPE html><html><body>" + ("<div class='line'>hello</div>\n" * 1200) + "<a href='mailto:support@soleneth.com'>Email Support</a></body></html>"
        self.project_svc.add_file("web_site", "index.html", big_html.encode("utf-8"), source_type="upload")

        # Add an unrelated PNG screenshot
        img_path = os.path.join(self.test_dir, "shot.png")
        Image.new("RGB", (64, 64), color=(10, 20, 30)).save(img_path, format="PNG")
        with open(img_path, "rb") as fh:
            self.project_svc.add_file("web_site", "mockup.png", fh.read(), source_type="upload")

        self.filenames = [f["filename"] for f in self.project_svc.list_files("web_site")]
        self.runner = ProjectReasoningRunner(
            client_getter=lambda: None,
            config_getter=lambda: {},
            project_service=self.project_svc,
            dispatcher=ToolDispatcher(config_getter=lambda: {}),
            session_mgr=self.session_mgr,
            notify_fn=lambda *a, **kw: None,
        )

    def tearDown(self):
        shutil.rmtree(self.test_dir, ignore_errors=True)

    def test_non_eager_turn_sends_zero_inline_docs_or_images(self):
        prompt = "Add a Copy button to the email support card."
        self.assertFalse(should_eager_load_project_docs(prompt, self.filenames))
        contents, bundle = self.runner._build_conversation_contents(
            project_id="web_site",
            user_text=prompt,
            eager_docs=False,
            project_filenames=self.filenames,
        )
        self.assertEqual(bundle["mode"], "manifest_only")
        self.assertEqual(bundle["included_files"], [])
        self.assertEqual(len(contents), 1)
        self.assertEqual(contents[0].parts[0].text, prompt)
        self.assertEqual(len(contents[0].parts), 1)

    def test_targeted_loading_stubs_large_html_and_skips_unrelated_files_and_images(self):
        prompt = "Add Discord and YouTube links to index.html"
        mentioned = extract_mentioned_project_files(prompt, self.filenames)
        self.assertIn("Discord.md", mentioned)
        self.assertIn("Soleneth_-_YouTube.md", mentioned)
        self.assertIn("index.html", mentioned)
        self.assertNotIn("site_blueprint.md", mentioned)
        self.assertNotIn("mockup.png", mentioned)

        contents, bundle = self.runner._build_conversation_contents(
            project_id="web_site",
            user_text=prompt,
            eager_docs=True,
            project_filenames=self.filenames,
        )
        self.assertEqual(bundle["mode"], "targeted")
        txt = contents[0].parts[0].text
        # Mentioned markdown files included verbatim
        self.assertIn("https://discord.gg/test", txt)
        self.assertIn("https://youtube.com/@soleneth", txt)
        # Large index.html stubbed instead of dumping 35+ KB inline
        self.assertIn("Large code/HTML file omitted from inline context", txt)
        self.assertNotIn("<div class='line'>hello</div>", txt)
        # Unrelated files and images completely omitted
        self.assertNotIn("BLUEPRINT SECRET SENTINEL", txt)
        self.assertNotIn("GITHUB SENTINEL", txt)
        self.assertEqual(len(contents[0].parts), 1)

    def test_prefix_cache_places_docs_before_history(self):
        self.session_mgr.history = [
            {"role": "user", "parts": [{"text": "Earlier user question"}]},
            {"role": "model", "parts": [{"text": "Earlier model answer"}]},
        ]
        prompt = "Add Discord link"
        contents, bundle = self.runner._build_conversation_contents(
            project_id="web_site",
            user_text=prompt,
            eager_docs=True,
            project_filenames=self.filenames,
        )
        self.assertEqual(bundle["mode"], "targeted")
        # contents[0] = stable doc prefix, contents[1] = model ack, contents[2..3] = history, contents[4] = current prompt
        self.assertEqual(len(contents), 5)
        self.assertIn("https://discord.gg/test", contents[0].parts[0].text)
        self.assertEqual(contents[1].role, "model")
        self.assertEqual(contents[2].parts[0].text, "Earlier user question")
        self.assertEqual(contents[4].parts[0].text, prompt)

    async def test_search_read_lines_and_patch_project_file_tools(self):
        dispatcher = ToolDispatcher(config_getter=lambda: {})
        nb_svc = NotebookLMService(api_key="")
        register_project_tools(dispatcher, self.project_svc, nb_svc)
        try:
            # 1. Search finds mailto with numbered snippet
            s_res = await dispatcher.dispatch("search_project_file", {
                "filename": "index.html",
                "query": "support@soleneth.com",
                "project_id": "web_site",
                "context_lines": 1,
            })
            self.assertEqual(s_res["status"], "success")
            self.assertEqual(s_res["match_count"], 1)
            line_no = s_res["matches"][0]["line"]
            self.assertIn("support@soleneth.com", s_res["matches"][0]["snippet"])

            # 2. Line-range read returns numbered lines cleanly
            r_res = await dispatcher.dispatch("read_project_document", {
                "filename": "index.html",
                "project_id": "web_site",
                "start_line": max(1, line_no - 2),
                "end_line": line_no,
            })
            self.assertEqual(r_res["status"], "success")
            self.assertIn(f"{line_no}:", r_res["content"])

            # 3. Not-found patch fails cleanly
            miss = await dispatcher.dispatch("patch_project_file", {
                "filename": "index.html",
                "target": "NONEXISTENT_TOKEN_XYZ",
                "replacement": "abc",
                "project_id": "web_site",
            })
            self.assertEqual(miss["status"], "error")

            # 4. Ambiguous patch fails unless replace_all=True
            amb = await dispatcher.dispatch("patch_project_file", {
                "filename": "index.html",
                "target": "<div class='line'>hello</div>",
                "replacement": "<div>hi</div>",
                "project_id": "web_site",
            })
            self.assertEqual(amb["status"], "error")
            self.assertIn("matched 1200 times", amb["message"])

            # 5. Unique exact patch succeeds atomically
            ok = await dispatcher.dispatch("patch_project_file", {
                "filename": "index.html",
                "target": "<a href='mailto:support@soleneth.com'>Email Support</a>",
                "replacement": "<a href='mailto:support@soleneth.com'>Email Us</a><button>Copy</button>",
                "project_id": "web_site",
            })
            self.assertEqual(ok["status"], "success")
            self.assertEqual(ok["replacements"], 1)
            idx_path = self.project_svc.resolve_project_file_path("web_site", "index.html")
            with open(idx_path, "r", encoding="utf-8") as fh:
                updated = fh.read()
            self.assertIn("<button>Copy</button>", updated)

            # 6. Path traversal rejected
            trav = await dispatcher.dispatch("patch_project_file", {
                "filename": "../projects.json",
                "target": "a",
                "replacement": "b",
                "project_id": "web_site",
            })
            self.assertEqual(trav["status"], "error")
            self.assertIn("Access denied", trav["message"])
        finally:
            await nb_svc.close()


if __name__ == "__main__":
    unittest.main()
