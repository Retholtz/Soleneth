"""Tests for sandboxed HTML preview support in the Project Document Viewer."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

from core.document_viewer import render_file_preview

REPO_ROOT = Path(__file__).resolve().parents[2]


class TestHtmlViewerPreview(unittest.TestCase):
    def test_render_file_preview_html_and_htm(self):
        sample_html = (
            "<!DOCTYPE html>\n"
            "<html>\n"
            "<head><title>Soleneth &amp; Co — Landing Page</title></head>\n"
            "<body><h1>Hello</h1><script>window.x=1;</script></body>\n"
            "</html>\n"
        )
        with tempfile.TemporaryDirectory() as tmp:
            for ext in (".html", ".htm"):
                fp = os.path.join(tmp, f"index{ext}")
                with open(fp, "w", encoding="utf-8") as fh:
                    fh.write(sample_html)
                res = render_file_preview(fp)
                self.assertEqual(res["status"], "success")
                doc = res["document"]
                self.assertEqual(doc["preview_kind"], "html")
                self.assertEqual(doc["title"], "Soleneth & Co — Landing Page")
                self.assertIn("HTML", doc["meta_summary"])
                self.assertEqual(doc["raw_html"], sample_html)
                self.assertIn("&lt;script&gt;window.x=1;&lt;/script&gt;", doc["source_html"])
                self.assertEqual(doc["rendered_html"], doc["source_html"])

    def test_frontend_html_viewer_wired_safely(self):
        index_html = (REPO_ROOT / "ui" / "static" / "index.html").read_text(encoding="utf-8")
        projects_js = (REPO_ROOT / "ui" / "static" / "projects.js").read_text(encoding="utf-8")
        style_css = (REPO_ROOT / "ui" / "static" / "style.css").read_text(encoding="utf-8")

        self.assertIn('id="projDocHtmlModeBtn"', index_html)
        self.assertIn("renderProjDocHtmlView", projects_js)
        self.assertIn("is-html-mode", projects_js)
        self.assertIn("doc-html-iframe", projects_js)
        self.assertIn("allow-scripts allow-forms allow-modals", projects_js)
        self.assertNotIn("allow-same-origin", projects_js)
        self.assertIn("iframe.srcdoc = projDocViewerRawHtml", projects_js)
        self.assertIn(".doc-html-iframe", style_css)
        self.assertIn(".dossier-paper-page.is-html-mode", style_css)


if __name__ == "__main__":
    unittest.main()
