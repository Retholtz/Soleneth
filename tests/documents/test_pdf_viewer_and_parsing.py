"""
tests/documents/test_pdf_viewer_and_parsing.py
Verifies:
  1. Loopback-only native PDF viewer server + Documents Hub 'pdf' category + render_file_preview
  2. ProjectService PDF metadata inspection, realistic scanned-PDF token estimation, page slicing,
     and multimodal file collection
  3. read_project_document native multimodal PDF attachment (full + page-sliced)
  4. ProjectReasoningRunner multimodal attachment (parts[0] stays text), tool _binary_parts forwarding,
     RECITATION auto-retry, honest max-iteration error reporting, and detect_documents_hub_request
  5. WorkflowOrchestrator RECITATION auto-retry and transparent finish_reason error surfacing
"""

import os
import shutil
import tempfile
import unittest
import urllib.error
import urllib.request
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from PIL import Image

from core.document_viewer import (
    get_document_details,
    list_documents,
    normalize_category,
    render_file_preview,
    shutdown_local_pdf_server,
)
from core.orchestrator import TaskOrchestrator
from core.project_agent import ProjectReasoningRunner, detect_documents_hub_request
from core.project_service import ProjectService
from core.session_manager import SessionManager
from tools.dispatcher import ToolDispatcher
from tools.project_tools import register_project_tools


def _make_scanned_pdf(path: str, page_count: int = 1) -> None:
    imgs = [Image.new("RGB", (200, 260), color=(250 - i * 10, 250, 250)) for i in range(page_count)]
    if page_count == 1:
        imgs[0].save(path, format="PDF")
    else:
        imgs[0].save(path, format="PDF", save_all=True, append_images=imgs[1:])


class TestPdfViewerAndParsing(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp_dir = tempfile.mkdtemp(prefix="soleneth_pdf_test_")
        for sub in ("dossiers", "docx", "pptx", "xlsx", "pdf", "scratchpad"):
            os.makedirs(os.path.join(self.temp_dir, "data", sub), exist_ok=True)
        self.projects_dir = os.path.join(self.temp_dir, "data", "projects")
        self.manifest_path = os.path.join(self.temp_dir, "data", "projects.json")
        self.sessions_dir = os.path.join(self.temp_dir, "data", "sessions")
        self.project_svc = ProjectService(base_dir=self.projects_dir, manifest_path=self.manifest_path)
        self.session_mgr = SessionManager(sessions_dir=self.sessions_dir)
        self.project_svc.create_project("recipe_test", "Recipe Test", "Scanned recipe edits", "")

    def tearDown(self):
        shutdown_local_pdf_server()
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_local_pdf_server_and_documents_hub_pdf_category(self):
        pdf_path = os.path.join(self.temp_dir, "data", "pdf", "20261221_170000_Scanned_Recipe.pdf")
        _make_scanned_pdf(pdf_path, page_count=1)
        with open(pdf_path, "rb") as fh:
            expected_bytes = fh.read()

        self.assertEqual(normalize_category("pdf"), "pdf")
        self.assertEqual(normalize_category("pdfs"), "pdf")

        preview = render_file_preview(pdf_path)
        self.assertEqual(preview["status"], "success")
        doc = preview["document"]
        self.assertEqual(doc["preview_kind"], "pdf")
        self.assertTrue(doc["is_scanned"])
        self.assertEqual(doc["page_count"], 1)
        self.assertIn('<iframe class="doc-pdf-iframe"', doc["rendered_html"])
        pdf_url = doc["pdf_url"]
        self.assertTrue(pdf_url.startswith("http://127.0.0.1:"))

        # Streamed bytes and headers match disk file exactly
        with urllib.request.urlopen(pdf_url, timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            self.assertEqual(resp.headers.get("Content-Type"), "application/pdf")
            self.assertTrue((resp.headers.get("Content-Disposition") or "").startswith("inline"))
            self.assertEqual(resp.read(), expected_bytes)

        # Invalid token must return 404
        base_url = pdf_url.split("/pdf/", 1)[0]
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(f"{base_url}/pdf/invalid_token_12345/bad.pdf", timeout=5)
        self.assertEqual(ctx.exception.code, 404)

        # Documents Hub 'pdf' category listing and detail loading
        with patch(
            "core.document_viewer.user_data_path",
            side_effect=lambda *parts: os.path.join(self.temp_dir, *parts),
        ):
            items = list_documents("pdf")
            self.assertEqual(len(items), 1)
            self.assertEqual(items[0]["filename"], "20261221_170000_Scanned_Recipe.pdf")
            self.assertIn("1 page", items[0]["meta_summary"])

            det = get_document_details("pdf", "20261221_170000_Scanned_Recipe.pdf")
            self.assertEqual(det["status"], "success")
            self.assertEqual(det["document"]["preview_kind"], "pdf")
            self.assertTrue(det["document"]["is_scanned"])
            self.assertEqual(det["document"]["page_count"], 1)
            self.assertIn('<iframe class="doc-pdf-iframe"', det["document"]["rendered_html"])

    async def test_project_service_and_read_project_document_multimodal(self):
        tmp_pdf = os.path.join(self.temp_dir, "Scan_2page.pdf")
        _make_scanned_pdf(tmp_pdf, page_count=2)
        with open(tmp_pdf, "rb") as fh:
            raw_pdf = fh.read()

        meta = self.project_svc.add_file("recipe_test", "Scan_2page.pdf", raw_pdf, source_type="upload")
        self.assertEqual(meta["estimated_tokens"], 2400)

        saved_path = self.project_svc.resolve_project_file_path("recipe_test", "Scan_2page.pdf")
        pmeta = self.project_svc.inspect_pdf_metadata(saved_path)
        self.assertEqual(pmeta["page_count"], 2)
        self.assertTrue(pmeta["is_scanned"])
        self.assertEqual(pmeta["text_chars"], 0)

        sliced_bytes, sp, ep, total = self.project_svc.slice_pdf_pages_bytes(saved_path, start_page=2, end_page=2)
        self.assertEqual((sp, ep, total), (2, 2, 2))
        sliced_path = os.path.join(self.temp_dir, "sliced.pdf")
        with open(sliced_path, "wb") as fh:
            fh.write(sliced_bytes)
        self.assertEqual(self.project_svc.inspect_pdf_metadata(sliced_path)["page_count"], 1)

        mm_files = self.project_svc.collect_project_multimodal_files("recipe_test")
        self.assertEqual(len(mm_files), 1)
        self.assertEqual(mm_files[0]["mime_type"], "application/pdf")

        # Non-empty informative block in text context for scanned PDF
        ctx_bundle = self.project_svc.collect_project_documents_context("recipe_test")
        self.assertIn("Scan_2page.pdf", ctx_bundle["included_files"])
        self.assertIn("scanned/image PDF", ctx_bundle["text"])

        # read_project_document attaches _binary_parts
        from core.notebooklm_service import NotebookLMService
        dispatcher = ToolDispatcher(config_getter=lambda: {})
        nb_svc = NotebookLMService(api_key="")
        register_project_tools(dispatcher, self.project_svc, nb_svc)
        try:
            res = await dispatcher.dispatch("read_project_document", {
                "filename": "Scan_2page.pdf",
                "project_id": "recipe_test",
                "start_page": 1,
                "end_page": 1,
            })
            self.assertEqual(res["status"], "success")
            self.assertTrue(res["multimodal_attached"])
            self.assertEqual(res["pages_attached"], "1-1")
            self.assertEqual(len(res["_binary_parts"]), 1)
            self.assertEqual(res["_binary_parts"][0]["mime_type"], "application/pdf")
        finally:
            await nb_svc.close()

    def test_detect_documents_hub_request_recipe_phrasing(self):
        prompt = (
            "My wife has this recipe and the font is too small and she has made some edits. "
            "Can you reformat it with the edits into a nice DOC file and put it in the Doc section of our Documents please"
        )
        self.assertEqual(detect_documents_hub_request(prompt), (True, "docx"))

    async def test_project_runner_multimodal_recitation_and_max_iterations(self):
        tmp_pdf = os.path.join(self.temp_dir, "Scan_2page.pdf")
        _make_scanned_pdf(tmp_pdf, page_count=2)
        with open(tmp_pdf, "rb") as fh:
            raw_pdf = fh.read()
        self.project_svc.add_file("recipe_test", "Scan_2page.pdf", raw_pdf, source_type="upload")

        cfg = {"tier2_moderate_model": "gemini-helium:medium"}
        dispatcher = ToolDispatcher(config_getter=lambda: cfg)

        # 1. Multimodal attachment keeps parts[0] as text and puts PDF in parts[1:]
        #    AND RECITATION auto-retry recovers cleanly
        resp_recit = MagicMock()
        resp_recit.text = ""
        resp_recit.function_calls = []
        resp_recit.candidates = [SimpleNamespace(content=SimpleNamespace(parts=[]), finish_reason="FinishReason.RECITATION", grounding_metadata=None)]

        resp_ok = MagicMock()
        resp_ok.text = "Reformatted recipe saved with all handwritten edits."
        resp_ok.function_calls = []
        resp_ok.candidates = [
            SimpleNamespace(
                content=SimpleNamespace(parts=[SimpleNamespace(text=resp_ok.text, thought=False)]),
                finish_reason="FinishReason.STOP",
                grounding_metadata=None,
            )
        ]

        mock_client = MagicMock()
        mock_client.models.generate_content.side_effect = [resp_recit, resp_ok]

        runner = ProjectReasoningRunner(
            client_getter=lambda: mock_client,
            config_getter=lambda: cfg,
            project_service=self.project_svc,
            dispatcher=dispatcher,
            session_mgr=self.session_mgr,
            notify_fn=lambda *a, **kw: None,
            max_iterations=6,
        )
        res = await runner.run_turn(project_id="recipe_test", user_text="Please reformat this scanned recipe with edits.")
        self.assertEqual(res["status"], "success")
        self.assertIn("Reformatted recipe", res["answer"])
        self.assertEqual(mock_client.models.generate_content.call_count, 2)

        first_call_contents = mock_client.models.generate_content.call_args_list[0][1]["contents"]
        last_user_parts = first_call_contents[-1].parts
        self.assertTrue(last_user_parts[0].text)
        self.assertGreaterEqual(len(last_user_parts), 2)
        self.assertEqual(last_user_parts[1].inline_data.mime_type, "application/pdf")

        # 2. Tool _binary_parts forwarded in tool_parts & stripped from FunctionResponse
        from core.notebooklm_service import NotebookLMService
        nb_svc = NotebookLMService(api_key="")
        register_project_tools(dispatcher, self.project_svc, nb_svc)
        try:
            fc_read = SimpleNamespace(name="read_project_document", args={"filename": "Scan_2page.pdf", "project_id": "recipe_test"})
            resp_tool = MagicMock()
            resp_tool.function_calls = [fc_read]
            resp_tool.candidates = [SimpleNamespace(content=SimpleNamespace(role="model", parts=[SimpleNamespace(function_call=fc_read)]), grounding_metadata=None)]
            mock_client2 = MagicMock()
            mock_client2.models.generate_content.side_effect = [resp_tool, resp_ok]
            runner2 = ProjectReasoningRunner(
                client_getter=lambda: mock_client2,
                config_getter=lambda: cfg,
                project_service=self.project_svc,
                dispatcher=dispatcher,
                session_mgr=self.session_mgr,
                notify_fn=lambda *a, **kw: None,
                max_iterations=6,
            )
            res2 = await runner2.run_turn(project_id="recipe_test", user_text="Read the scan.")
            self.assertEqual(res2["status"], "success")
            second_call_contents = mock_client2.models.generate_content.call_args_list[1][1]["contents"]
            fn_resp_parts = second_call_contents[-1].parts
            fn_resp_dict = fn_resp_parts[0].function_response.response
            self.assertNotIn("_binary_parts", fn_resp_dict)
            self.assertEqual(fn_resp_parts[1].inline_data.mime_type, "application/pdf")
        finally:
            await nb_svc.close()

        # 3. Max-iteration exhaustion returns clear error instead of misleading empty summary message
        fc_loop = SimpleNamespace(name="query_project_knowledge_base", args={"query": "x"})
        resp_loop = MagicMock()
        resp_loop.function_calls = [fc_loop]
        resp_loop.candidates = [SimpleNamespace(content=SimpleNamespace(role="model", parts=[SimpleNamespace(function_call=fc_loop)]), grounding_metadata=None)]
        mock_client3 = MagicMock()
        mock_client3.models.generate_content.return_value = resp_loop
        runner3 = ProjectReasoningRunner(
            client_getter=lambda: mock_client3,
            config_getter=lambda: cfg,
            project_service=self.project_svc,
            dispatcher=dispatcher,
            session_mgr=self.session_mgr,
            notify_fn=lambda *a, **kw: None,
            max_iterations=4,
        )
        res3 = await runner3.run_turn(project_id="recipe_test", user_text="Check everything.")
        self.assertIn("maximum step limit (4/4)", res3["answer"])
        self.assertNotIn("Project reasoning completed, but", res3["answer"])

    async def test_orchestrator_recitation_retry_and_error_surface(self):
        dispatcher = ToolDispatcher(config_getter=lambda: {})

        def _make_empty_recit():
            r = MagicMock()
            r.function_calls = []
            r.text = ""
            r.candidates = [SimpleNamespace(content=SimpleNamespace(parts=[]), finish_reason="FinishReason.RECITATION")]
            return r

        def _make_ok(txt):
            r = MagicMock()
            r.function_calls = []
            r.text = txt
            r.candidates = [SimpleNamespace(content=SimpleNamespace(parts=[SimpleNamespace(text=txt, thought=False)]), finish_reason="FinishReason.STOP")]
            return r

        # A) First call RECITATION, second call succeeds with paraphrased text
        client_recover = MagicMock()
        client_recover.models.generate_content.side_effect = [_make_empty_recit(), _make_ok("Paraphrased instructions ready.")]
        orch1 = TaskOrchestrator(dispatcher=dispatcher, max_iterations=5)
        res1 = await orch1.run(
            client=client_recover,
            model="gemini-helium",
            thinking_level="medium",
            title="Recipe task",
            instructions="Rewrite recipe",
        )
        self.assertEqual(res1["status"], "success")
        self.assertIn("Paraphrased instructions", res1["answer"])
        self.assertEqual(client_recover.models.generate_content.call_count, 2)

        # B) Repeated RECITATION surfaces finish_reason clearly
        client_fail = MagicMock()
        client_fail.models.generate_content.side_effect = [_make_empty_recit(), _make_empty_recit()]
        orch2 = TaskOrchestrator(dispatcher=dispatcher, max_iterations=5)
        res2 = await orch2.run(
            client=client_fail,
            model="gemini-helium",
            thinking_level="medium",
            title="Recipe task",
            instructions="Copy verbatim",
        )
        self.assertEqual(res2["status"], "error")
        self.assertIn("FinishReason.RECITATION", res2["answer"])
        self.assertEqual(res2.get("finish_reason"), "FinishReason.RECITATION")


if __name__ == "__main__":
    unittest.main()
