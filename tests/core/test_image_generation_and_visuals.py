"""
Unit tests for Soleneth's end-to-end AI Image Generation & Hybrid Visuals subsystem.
Covers config schema, model discovery, telemetry pricing, tool gating, image_gen service,
Markdown/DOCX/PPTX embedding, document viewer preview, and UI wiring order.
"""

from __future__ import annotations

import io
import os
import tempfile
import types
import unittest
from unittest.mock import MagicMock

from PIL import Image


def _make_png_bytes(width: int = 320, height: int = 180, color=(20, 90, 160)) -> bytes:
    buf = io.BytesIO()
    img = Image.new("RGB", (width, height), color)
    img.save(buf, format="PNG")
    return buf.getvalue()


def _make_mock_image_response(png_bytes: bytes, text_note: str = "Diagram generated"):
    part_text = types.SimpleNamespace(text=text_note, inline_data=None)
    part_img = types.SimpleNamespace(
        text=None,
        inline_data=types.SimpleNamespace(data=png_bytes, mime_type="image/png"),
    )
    content = types.SimpleNamespace(parts=[part_text, part_img])
    cand = types.SimpleNamespace(content=content)
    return types.SimpleNamespace(candidates=[cand])


class TestImageGenerationConfigAndTelemetry(unittest.TestCase):
    def test_config_schema_defaults_and_clamping(self):
        from core.config_manager import DEFAULT_CURATED_MODELS, sync_config_schema

        cfg = {}
        sync_config_schema(cfg)
        self.assertEqual(cfg["image_model_endpoint"], "gemini-nano-banana-3")
        self.assertEqual(cfg["api"]["image_model_id"], "gemini-nano-banana-3")
        self.assertEqual(cfg["image_resolution"], "1K")
        self.assertEqual(cfg["api"]["image_resolution"], "1K")
        self.assertIs(cfg["chat_images_enabled"], False)
        self.assertIs(cfg["api"]["chat_images_enabled"], False)
        self.assertIs(cfg["doc_images_enabled"], True)
        self.assertIs(cfg["api"]["doc_images_enabled"], True)
        self.assertEqual(cfg["max_doc_images"], 3)
        self.assertEqual(cfg["max_pptx_images"], 5)

        img_opts = [o["id"] for o in DEFAULT_CURATED_MODELS["image_options"]]
        self.assertEqual(img_opts, ["gemini-nano-banana-3", "gemini-3-pro-image", "custom"])

        # Clamp out-of-range caps & invalid resolution
        cfg_oob = {
            "image_resolution": "8K",
            "max_doc_images": 99,
            "max_pptx_images": 0,
            "chat_images_enabled": True,
            "doc_images_enabled": False,
        }
        sync_config_schema(cfg_oob)
        self.assertEqual(cfg_oob["image_resolution"], "1K")
        self.assertEqual(cfg_oob["max_doc_images"], 8)
        self.assertEqual(cfg_oob["max_pptx_images"], 1)
        self.assertIs(cfg_oob["chat_images_enabled"], True)
        self.assertIs(cfg_oob["doc_images_enabled"], False)

    def test_model_discovery_image_options(self):
        from core.model_discovery import get_image_model_options

        opts = get_image_model_options()
        ids = [o["id"] for o in opts]
        self.assertEqual(ids, ["gemini-nano-banana-3", "gemini-3-pro-image", "custom"])

    def test_api_telemetry_feature_tag_and_pricing(self):
        from core.api_telemetry import VALID_FEATURE_TAGS, get_model_pricing_per_million

        self.assertIn("image_generation", VALID_FEATURE_TAGS)
        self.assertEqual(get_model_pricing_per_million("gemini-nano-banana-3"), (1.50, 0.15, 30.00))
        self.assertEqual(get_model_pricing_per_million("gemini-3-pro-image"), (2.00, 0.20, 120.00))


class TestImageGenerationToolGating(unittest.TestCase):
    def _make_stub_engine(self, *, chat_images_enabled: bool, workspace: str = "general"):
        from core.engine import SolenethEngine

        eng = SolenethEngine.__new__(SolenethEngine)
        eng.is_ttrpg_session_active = lambda: False
        eng.is_effective_game_mode_active = lambda: False
        eng.active_workspace_type = workspace
        eng.config_getter = lambda: {"chat_images_enabled": chat_images_enabled}
        return eng

    def test_filter_tools_strips_image_tool_when_off(self):
        decls = [
            {"name": "inspect_screen_context"},
            {"name": "generate_explanatory_image"},
            {"name": "query_project_knowledge_base"},
        ]

        eng_gen_off = self._make_stub_engine(chat_images_enabled=False, workspace="general")
        names_gen_off = {d["name"] for d in eng_gen_off._filter_tools_for_workspace(decls)}
        self.assertNotIn("generate_explanatory_image", names_gen_off)

        eng_gen_on = self._make_stub_engine(chat_images_enabled=True, workspace="general")
        names_gen_on = {d["name"] for d in eng_gen_on._filter_tools_for_workspace(decls)}
        self.assertIn("generate_explanatory_image", names_gen_on)

        eng_proj_off = self._make_stub_engine(chat_images_enabled=False, workspace="project")
        names_proj_off = {d["name"] for d in eng_proj_off._filter_tools_for_workspace(decls)}
        self.assertNotIn("generate_explanatory_image", names_proj_off)
        self.assertIn("query_project_knowledge_base", names_proj_off)

        eng_proj_on = self._make_stub_engine(chat_images_enabled=True, workspace="project")
        names_proj_on = {d["name"] for d in eng_proj_on._filter_tools_for_workspace(decls)}
        self.assertIn("generate_explanatory_image", names_proj_on)


class TestImageGenService(unittest.TestCase):
    def test_generate_image_file_passes_image_config_and_saves_png(self):
        from core.image_gen import generate_image_file

        png = _make_png_bytes()
        mock_client = MagicMock()
        mock_client.models.generate_content.return_value = _make_mock_image_response(png)

        with tempfile.TemporaryDirectory() as tmp:
            res = generate_image_file(
                mock_client,
                "Clean schematic diagram of a REST API gateway",
                tmp,
                model_id="gemini-nano-banana-3",
                aspect_ratio="16:9",
                image_size="2K",
                filename_prefix="api_test",
                sub_action="unit_test",
            )
            self.assertEqual(res["status"], "success")
            self.assertTrue(os.path.isfile(res["file_path"]))
            self.assertTrue(res["data_url"].startswith("data:image/png;base64,"))
            self.assertEqual(res["image_size"], "2K")
            self.assertEqual(res["aspect_ratio"], "16:9")

            call_kwargs = mock_client.models.generate_content.call_args.kwargs
            self.assertEqual(call_kwargs["model"], "gemini-nano-banana-3")
            gen_cfg = call_kwargs["config"]
            self.assertEqual(gen_cfg.image_config.aspect_ratio, "16:9")
            self.assertEqual(gen_cfg.image_config.image_size, "2K")

    def test_resolve_markdown_image_placeholders_cap_disabled_and_errors(self):
        from core.image_gen import resolve_markdown_image_placeholders

        png = _make_png_bytes()
        md = (
            "# Report\n\n"
            "<!-- IMAGE: Prompt 1 | Figure One -->\n\n"
            "<!-- IMAGE: Prompt 2 | Figure Two -->\n\n"
            "<!-- IMAGE: Prompt 3 | Figure Three -->\n\n"
            "<!-- IMAGE: Prompt 4 | Figure Four -->\n"
        )

        mock_client = MagicMock()
        mock_client.models.generate_content.return_value = _make_mock_image_response(png)

        with tempfile.TemporaryDirectory() as tmp:
            imgs_dir = os.path.join(tmp, "images")
            out_md, recs = resolve_markdown_image_placeholders(
                mock_client,
                md,
                imgs_dir,
                cfg={"doc_images_enabled": True, "max_doc_images": 2},
                relative_prefix="images",
            )
            self.assertEqual(len(recs), 2)
            self.assertEqual(mock_client.models.generate_content.call_count, 2)
            self.assertIn("![Figure One](images/", out_md)
            self.assertIn("![Figure Two](images/", out_md)
            self.assertNotIn("<!-- IMAGE:", out_md)
            self.assertNotIn("Figure Three", out_md)

            # Disabled strips all markers without calling client
            mock_client.models.generate_content.reset_mock()
            off_md, off_recs = resolve_markdown_image_placeholders(
                mock_client,
                md,
                imgs_dir,
                cfg={"doc_images_enabled": False},
            )
            self.assertEqual(len(off_recs), 0)
            self.assertEqual(mock_client.models.generate_content.call_count, 0)
            self.assertNotIn("<!-- IMAGE:", off_md)

            # Exception degrades gracefully without crashing
            err_client = MagicMock()
            err_client.models.generate_content.side_effect = RuntimeError("quota hit")
            err_md, err_recs = resolve_markdown_image_placeholders(
                err_client,
                md,
                imgs_dir,
                cfg={"doc_images_enabled": True, "max_doc_images": 2},
            )
            self.assertEqual(len(err_recs), 0)
            self.assertNotIn("<!-- IMAGE:", err_md)
            self.assertIn("# Report", err_md)

    def test_generate_slide_visuals_skips_chart_slides_and_respects_cap(self):
        from core.image_gen import generate_slide_visuals_for_spec

        png = _make_png_bytes()
        mock_client = MagicMock()
        mock_client.models.generate_content.return_value = _make_mock_image_response(png)

        spec = {
            "slides": [
                {
                    "slide_number": 1,
                    "title": "Hero Slide",
                    "image_spec": {"prompt": "Hero visual", "caption": "Hero", "aspect_ratio": "16:9"},
                },
                {
                    "slide_number": 2,
                    "title": "Chart Slide",
                    "chart_spec": {"title": "Metrics", "chart_type": "bar", "series": [{"name": "A", "x": [1], "y": [2]}]},
                    "image_spec": {"prompt": "Should be skipped", "caption": "Skip"},
                },
                {
                    "slide_number": 3,
                    "title": "Concept A",
                    "image_spec": {"prompt": "Concept A diagram", "caption": "A"},
                },
                {
                    "slide_number": 4,
                    "title": "Concept B (Over Cap)",
                    "image_spec": {"prompt": "Concept B diagram", "caption": "B"},
                },
            ]
        }

        with tempfile.TemporaryDirectory() as tmp:
            recs = generate_slide_visuals_for_spec(
                mock_client,
                spec,
                tmp,
                cfg={"doc_images_enabled": True, "max_pptx_images": 2},
            )
            self.assertEqual(len(recs), 2)
            self.assertTrue(os.path.isfile(spec["slides"][0]["image_path"]))
            self.assertNotIn("image_path", spec["slides"][1])
            self.assertTrue(os.path.isfile(spec["slides"][2]["image_path"]))
            self.assertNotIn("image_path", spec["slides"][3])


class TestDocumentAndPresentationEmbedding(unittest.TestCase):
    def test_docx_markdown_and_viewer_embed_local_png(self):
        import docx
        from core.document_compiler import compile_markdown_to_docx
        from core.document_viewer import render_file_preview
        from tools.clipboard import markdown_to_html_for_clipboard

        png = _make_png_bytes(400, 220, (30, 120, 190))

        with tempfile.TemporaryDirectory() as tmp:
            imgs_dir = os.path.join(tmp, "images")
            os.makedirs(imgs_dir, exist_ok=True)
            img_path = os.path.join(imgs_dir, "arch.png")
            with open(img_path, "wb") as f:
                f.write(png)

            md_text = "# Design Overview\n\nIntro paragraph.\n\n![System Architecture](images/arch.png)\n\nClosing note.\n"
            md_path = os.path.join(tmp, "design.md")
            with open(md_path, "w", encoding="utf-8") as f:
                f.write(md_text)

            # DOCX compilation embeds the image inline
            res = compile_markdown_to_docx(
                title="Design Overview",
                markdown_content=md_text,
                output_dir=tmp,
                filename="design.docx",
                base_dir=tmp,
            )
            self.assertEqual(res["status"], "success")
            parsed_docx = docx.Document(res["file_path"])
            self.assertGreaterEqual(len(parsed_docx.inline_shapes), 1)

            # Clipboard HTML & Document Viewer render base64 <figure><img><figcaption>
            html_out = markdown_to_html_for_clipboard(md_text, base_dir=tmp)
            self.assertIn("<figure", html_out)
            self.assertIn("data:image/png;base64,", html_out)
            self.assertIn("<figcaption", html_out)
            self.assertIn("System Architecture", html_out)

            preview = render_file_preview(md_path, filename="design.md")
            self.assertEqual(preview["status"], "success")
            self.assertIn("data:image/png;base64,", preview["document"]["rendered_html"])

    def test_pptx_embeds_conceptual_image_alongside_matplotlib_chart(self):
        from pptx import Presentation
        from pptx.enum.shapes import MSO_SHAPE_TYPE
        from core.document_compiler import compile_pptx_from_spec

        png = _make_png_bytes(640, 360, (15, 118, 110))

        with tempfile.TemporaryDirectory() as tmp:
            img_path = os.path.join(tmp, "concept.png")
            with open(img_path, "wb") as f:
                f.write(png)

            spec = {
                "metadata": {"title": "Hybrid Visual Deck", "subtitle": "Test", "total_slides": 2},
                "modules": [{"id": 1, "name": "Core", "slide_start": 1, "slide_end": 2}],
                "slides": [
                    {
                        "slide_number": 1,
                        "module_id": 1,
                        "title": "Conceptual Diagram",
                        "layout_type": "bullets_plus_image",
                        "bullets": ["Clean visual architecture overview."],
                        "image_path": img_path,
                        "image_caption": "Conceptual Pipeline",
                    },
                    {
                        "slide_number": 2,
                        "module_id": 1,
                        "title": "Quantitative Chart",
                        "layout_type": "bullets_plus_chart",
                        "bullets": ["Measured throughput comparison."],
                        "chart_spec": {
                            "title": "Throughput",
                            "chart_type": "bar",
                            "x_label": "Version",
                            "y_label": "Req/s",
                            "series": [{"name": "RPS", "x": ["v1", "v2"], "y": [100, 180]}],
                        },
                    },
                ],
            }

            out_pptx = os.path.join(tmp, "hybrid.pptx")
            charts_dir = os.path.join(tmp, "charts")
            saved_pptx, rendered_pngs, issues = compile_pptx_from_spec(spec, out_pptx, charts_dir)
            self.assertTrue(os.path.isfile(saved_pptx))
            self.assertEqual(len(rendered_pngs), 1)
            self.assertEqual(issues, [])

            prs = Presentation(saved_pptx)
            self.assertEqual(len(prs.slides), 2)
            slide1_pics = [s for s in prs.slides[0].shapes if s.shape_type == MSO_SHAPE_TYPE.PICTURE]
            slide2_pics = [s for s in prs.slides[1].shapes if s.shape_type == MSO_SHAPE_TYPE.PICTURE]
            self.assertGreaterEqual(len(slide1_pics), 1)
            self.assertGreaterEqual(len(slide2_pics), 1)


class TestImageGenerationUIWiring(unittest.TestCase):
    def test_settings_placement_and_required_ids(self):
        html_path = os.path.join(os.path.dirname(__file__), "..", "..", "ui", "static", "index.html")
        with open(html_path, "r", encoding="utf-8") as f:
            html_txt = f.read()

        idx_heavy = html_txt.find('id="select-heavy-model"')
        idx_image = html_txt.find('id="select-image-model"')
        idx_ttrpg = html_txt.find('id="select-ttrpg-model"')
        self.assertGreater(idx_heavy, 0)
        self.assertGreater(idx_image, idx_heavy, "Image model dropdown must appear after Tier 3 Heavy")
        self.assertGreater(idx_ttrpg, idx_image, "Image model dropdown must appear before TTRPG")

        required_ids = (
            "slider-image-resolution",
            "input-max-doc-images",
            "input-max-pptx-images",
            "toggle-settings-chat-images",
            "toggle-settings-doc-images",
            "chat-images-toggle",
            "chat-doc-visuals-toggle",
            "project-chat-images-toggle",
            "project-doc-visuals-toggle",
            "modal-image-lightbox",
        )
        for dom_id in required_ids:
            self.assertIn(f'id="{dom_id}"', html_txt, f"Missing required DOM id='{dom_id}'")


if __name__ == "__main__":
    unittest.main()
