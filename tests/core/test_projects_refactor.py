"""
tests/core/test_projects_refactor.py - End-to-end unit tests for the Projects workspace refactor:
  1. General-purpose Markdown -> styled DOCX compiler (`compile_markdown_to_docx`)
  2. `ProjectReasoningRunner` (Hydrogen Medium default, Neon escalation, docs-first + on-demand web search)
  3. `execute_heavy_task` (Google Search grounding, auto-attached project files, Documents Hub vs project-only saving)
  4. `SolenethEngine` project wiring (`_build_system_instruction`, `_filter_tools_for_workspace`, `send_text`)
  5. `GuiBridge` in-app document preview (`get_project_file_preview`) & native file picker (`pick_and_upload_project_files`)
"""

import os
import shutil
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from core.document_compiler import compile_markdown_to_docx
from core.document_viewer import _render_docx_to_html
from core.gui_bridge import GuiBridge
from core.project_agent import (
    ProjectReasoningRunner,
    detect_documents_hub_request,
    should_eager_load_project_docs,
    should_enable_project_web_search,
    should_use_neon_directly,
)
from core.project_service import ProjectService
from core.session_manager import SessionManager
from tools.dispatcher import ToolDispatcher
from tools.project_tools import register_project_tools


class TestProjectsRefactor(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.test_dir = tempfile.mkdtemp(prefix="soleneth_proj_ref_")
        self.projects_dir = os.path.join(self.test_dir, "data", "projects")
        self.manifest_path = os.path.join(self.test_dir, "data", "projects.json")
        self.sessions_dir = os.path.join(self.test_dir, "data", "sessions")
        for sub in ("dossiers", "docx", "pptx", "xlsx", "scratchpad"):
            os.makedirs(os.path.join(self.test_dir, "data", sub), exist_ok=True)

        self.project_svc = ProjectService(base_dir=self.projects_dir, manifest_path=self.manifest_path)
        self.session_mgr = SessionManager(sessions_dir=self.sessions_dir)
        self.project_svc.create_project("oppe_policy", "OPPE Policy Revision", "Medical staff behavior policy", "")

    def tearDown(self):
        shutil.rmtree(self.test_dir, ignore_errors=True)

    def test_compile_markdown_to_docx_and_render_preview(self):
        md = (
            "# Tiered Physician Behavioral Intervention Proposal\n\n"
            "## Executive Summary\n"
            "This proposal introduces **intermediate tiers** and `OPPE` alignment.\n\n"
            "> Note: Grounded in institutional peer review standards.\n\n"
            "### Recommended Tiers\n"
            "- **Tier 1:** Informal peer conversation\n"
            "- **Tier 2:** Online CME modules + coaching\n\n"
            "| Tier | Trigger | Action |\n"
            "|---|---|---|\n"
            "| Tier 1 | Single minor incident | Peer awareness |\n"
            "| Tier 2 | Pattern of infractions | Structured remediation |\n"
        )
        out_dir = os.path.join(self.test_dir, "data", "docx")
        res = compile_markdown_to_docx("OPPE Policy Proposal", md, output_dir=out_dir)
        self.assertEqual(res["status"], "success")
        self.assertTrue(res["filename"].endswith(".docx"))
        self.assertTrue(os.path.isfile(res["file_path"]))

        import docx
        parsed = docx.Document(res["file_path"])
        all_text = "\n".join(p.text for p in parsed.paragraphs)
        self.assertIn("Tiered Physician Behavioral Intervention Proposal", all_text)
        self.assertIn("Executive Summary", all_text)
        self.assertIn("intermediate tiers", all_text)
        self.assertEqual(len(parsed.tables), 1)
        self.assertEqual(parsed.tables[0].cell(0, 0).text, "Tier")
        self.assertEqual(parsed.tables[0].cell(2, 2).text, "Structured remediation")

        html_out, plain_out, _ = _render_docx_to_html(res["file_path"])
        self.assertIn("Tiered Physician Behavioral Intervention Proposal", html_out)
        self.assertIn("<table", html_out)
        self.assertIn("Structured remediation", plain_out)

    def test_project_agent_heuristics(self):
        # Docs-only by default
        self.assertFalse(should_enable_project_web_search("Summarize the uploaded OPPE policy."))
        self.assertTrue(should_enable_project_web_search("Summarize the uploaded OPPE policy.", explicit_toggle=True))
        self.assertTrue(should_enable_project_web_search("Search and see if other hospitals have similar policies."))
        self.assertTrue(should_enable_project_web_search("Look for online programs for physician behavior."))

        # Eager doc loading
        self.assertTrue(should_eager_load_project_docs("Please review the policy I uploaded here."))
        self.assertTrue(should_eager_load_project_docs("Check St_Vincent_Policy.docx", ["St_Vincent_Policy.docx"]))
        self.assertFalse(should_eager_load_project_docs("Hello, what project am I in?", ["St_Vincent_Policy.docx"]))

        # Neon escalation
        self.assertFalse(should_use_neon_directly("Summarize this document", "auto"))
        self.assertTrue(should_use_neon_directly("Summarize this document", "neon_high"))
        self.assertTrue(should_use_neon_directly("Please use Neon to write this proposal", "auto"))

        # Documents Hub routing
        self.assertEqual(detect_documents_hub_request("Create in our document section (Docs) a policy revision"), (True, "docx"))
        self.assertEqual(detect_documents_hub_request("Place this into \\Documents\\Docs"), (True, "docx"))
        self.assertEqual(detect_documents_hub_request("Create a dossier for the committee"), (True, "dossier"))
        self.assertEqual(detect_documents_hub_request("Save notes inside the project"), (False, "md"))

    async def test_project_reasoning_runner_defaults_and_web_search_gating(self):
        self.project_svc.add_file(
            "oppe_policy",
            "Current_Policy.txt",
            b"Physician Advisory Committee currently uses The Book or a $5000 Columbus course.",
            source_type="upload",
        )
        cfg = {
            "tier2_moderate_model": "gemini-helium:medium",
            "tier3_heavy_model": "gemini-4-neon:high",
        }
        mock_client = MagicMock()
        mock_resp = MagicMock()
        mock_resp.text = "Reviewed Current_Policy.txt: options are The Book or the $5000 Columbus course."
        mock_resp.candidates = [SimpleNamespace(content=SimpleNamespace(parts=[SimpleNamespace(text=mock_resp.text, thought=False)]), grounding_metadata=None)]
        mock_resp.function_calls = []
        mock_client.models.generate_content.return_value = mock_resp

        dispatcher = ToolDispatcher(config_getter=lambda: cfg)
        events = []
        runner = ProjectReasoningRunner(
            client_getter=lambda: mock_client,
            config_getter=lambda: cfg,
            project_service=self.project_svc,
            dispatcher=dispatcher,
            session_mgr=self.session_mgr,
            notify_fn=lambda et, d: events.append((et, d)),
        )

        # 1. Default query: Hydrogen Medium, Web Search OFF, docs attached
        res1 = await runner.run_turn(project_id="oppe_policy", user_text="Please review our uploaded policy.")
        self.assertEqual(res1["status"], "success")
        self.assertEqual(res1["model"], "gemini-helium")
        self.assertEqual(res1["thinking_level"], "medium")
        self.assertFalse(res1["web_search"])

        call_kw1 = mock_client.models.generate_content.call_args[1]
        self.assertEqual(call_kw1["model"], "gemini-helium")
        cfg1 = call_kw1["config"]
        self.assertIn("medium", str(cfg1.thinking_config.thinking_level).lower())
        # GoogleSearch must NOT be in tools when web search is OFF
        self.assertFalse(any(getattr(t, "google_search", None) is not None for t in (cfg1.tools or [])))
        # Uploaded project file text must be attached into prompt contents
        user_payload1 = call_kw1["contents"][-1].parts[0].text
        self.assertIn("Current_Policy.txt", user_payload1)
        self.assertIn("Physician Advisory Committee", user_payload1)

        # 2. Explicit web search + Neon High mode
        res2 = await runner.run_turn(
            project_id="oppe_policy",
            user_text="Search other hospitals and online courses for intermediate options.",
            reasoning_mode_override="neon_high",
        )
        self.assertTrue(res2["web_search"])
        self.assertEqual(res2["model"], "gemini-4-neon")
        self.assertEqual(res2["thinking_level"], "high")
        cfg2 = mock_client.models.generate_content.call_args[1]["config"]
        self.assertTrue(any(getattr(t, "google_search", None) is not None for t in (cfg2.tools or [])))

        # Verify events stamped with workspace_type='project'
        assistant_ev = [d for et, d in events if et == "chat_event" and d.get("type") == "assistant"]
        self.assertGreaterEqual(len(assistant_ev), 2)
        self.assertEqual(assistant_ev[-1]["workspace_type"], "project")
        self.assertEqual(assistant_ev[-1]["context_id"], "oppe_policy")

    async def test_execute_heavy_task_project_docs_hub_and_search(self):
        self.project_svc.add_file(
            "oppe_policy",
            "St_Vincent_Policy.txt",
            b"Section 4.2: Physicians with behavioral concerns appear before PAC.",
            source_type="upload",
        )
        cfg = {"tier3_heavy_model": "gemini-4-neon:high"}
        dispatcher = ToolDispatcher(config_getter=lambda: cfg)
        dispatcher.project_service = self.project_svc
        dispatcher.engine = SimpleNamespace(
            active_workspace_type="project",
            active_workspace_context_id="oppe_policy",
            project_service=self.project_svc,
        )

        mock_client = MagicMock()
        mock_chunk = SimpleNamespace(web=SimpleNamespace(title="Vanderbilt CPPA", uri="https://cppa.example.org"))
        mock_cand = SimpleNamespace(grounding_metadata=SimpleNamespace(grounding_chunks=[mock_chunk]))
        mock_resp = MagicMock()
        mock_resp.text = "# OPPE Policy Revision Proposal\n\n## Synopsis\nGrounded in Section 4.2.\n"
        mock_resp.candidates = [mock_cand]
        mock_client.models.generate_content.return_value = mock_resp
        dispatcher.genai_client = mock_client

        # A) Dual-save to Documents -> DOCX + Project files when requested in Docs
        with patch("core.document_compiler.user_data_path", side_effect=lambda *p: os.path.join(self.test_dir, *p)), \
             patch("tools.dispatcher.paste_markdown_to_target_app") as mock_paste:
            res_hub = await dispatcher.execute_heavy_task(
                task_type="research_dossier",
                title="OPPE_Revision_Proposal",
                instructions="Create in our document section (Docs) a synopsis and policy revision.",
                use_google_search=True,
                project_id="oppe_policy",
                output_format="docx",
                save_to_documents_hub=True,
            )

        self.assertEqual(res_hub["status"], "success")
        self.assertTrue(res_hub["saved_to_documents_hub"])
        self.assertEqual(res_hub["documents_hub_category"], "docx")
        self.assertTrue(os.path.isfile(res_hub["file_path"]))
        self.assertIn(os.path.join("data", "docx"), res_hub["file_path"])
        # Mirrored into project list
        proj_files = {f["filename"] for f in self.project_svc.list_files("oppe_policy")}
        self.assertIn(res_hub["filename"], proj_files)
        # Never accidentally pasted into an external app for "Docs"
        mock_paste.assert_not_called()
        # GoogleSearch was attached and uploaded project file was injected
        gen_call = mock_client.models.generate_content.call_args[1]
        self.assertTrue(any(getattr(t, "google_search", None) is not None for t in (gen_call["config"].tools or [])))
        self.assertIn("Section 4.2: Physicians with behavioral concerns", gen_call["contents"])

        # B) Project-only save when save_to_documents_hub=False
        before_dossiers = set(os.listdir(os.path.join(self.test_dir, "data", "dossiers")))
        res_proj = await dispatcher.execute_heavy_task(
            task_type="research_dossier",
            title="Internal_PAC_Notes",
            instructions="Draft internal notes for the committee.",
            project_id="oppe_policy",
            output_format="md",
            save_to_documents_hub=False,
        )
        self.assertEqual(res_proj["status"], "success")
        self.assertFalse(res_proj["saved_to_documents_hub"])
        self.assertTrue(os.path.isfile(res_proj["file_path"]))
        self.assertIn("oppe_policy", res_proj["file_path"])
        after_dossiers = set(os.listdir(os.path.join(self.test_dir, "data", "dossiers")))
        self.assertEqual(before_dossiers, after_dossiers)

    async def test_create_project_deliverable_tool(self):
        from core.notebooklm_service import NotebookLMService
        dispatcher = ToolDispatcher(config_getter=lambda: {})
        nb_svc = NotebookLMService(api_key="")
        register_project_tools(dispatcher, self.project_svc, nb_svc)

        with patch("core.document_compiler.user_data_path", side_effect=lambda *p: os.path.join(self.test_dir, *p)), \
             patch("tools.dossier_exporter.DOSSIER_DIR", os.path.join(self.test_dir, "data", "dossiers")), \
             patch("tools.dossier_exporter.LATEST_DOSSIER_LINK", os.path.join(self.test_dir, "data", "scratchpad", "latest_dossier.md")):
            # 1. Dual-save dossier
            r1 = await dispatcher.dispatch("create_project_deliverable", {
                "title": "PAC Dossier",
                "content_markdown": "# PAC Dossier\n\nDetailed findings.",
                "format": "dossier",
                "save_to_documents_hub": True,
                "project_id": "oppe_policy",
            })
            self.assertEqual(r1["status"], "success")
            self.assertTrue(os.path.isfile(r1["documents_hub_path"]))
            self.assertIn(r1["project_file"]["filename"], {f["filename"] for f in self.project_svc.list_files("oppe_policy")})

            # 2. Project-only markdown
            r2 = await dispatcher.dispatch("create_project_deliverable", {
                "title": "Scratch Notes",
                "content_markdown": "# Scratch Notes\n\nLocal only.",
                "format": "md",
                "save_to_documents_hub": False,
                "project_id": "oppe_policy",
            })
            self.assertEqual(r2["status"], "success")
            self.assertFalse(r2["saved_to_documents_hub"])
            self.assertEqual(r2["project_file"]["filename"], "Scratch_Notes.md")

        await nb_svc.close()

    async def test_engine_project_wiring_and_send_text_isolation(self):
        from core.engine import SolenethEngine
        eng = object.__new__(SolenethEngine)
        eng.active_workspace_type = "project"
        eng.active_workspace_context_id = "oppe_policy"
        eng.project_service = self.project_svc
        eng.config_getter = lambda: {}
        eng._base_system_instruction = "Base assistant instruction."
        eng.ttrpg_service = None
        eng.game_engine = None
        eng.game_mgr = None
        eng.user_memory = None
        eng.is_ttrpg_session_active = lambda: False
        eng._inject_temporal_anchor = lambda s: s
        eng._resolve_active_game_primary_voice = lambda: (None, None)
        eng.get_voice_pace = lambda: "natural"

        self.project_svc.add_file("oppe_policy", "Policy.docx", b"fake", source_type="upload")
        sys_inst = eng._build_system_instruction()
        self.assertIn("[ACTIVE PROJECT WORKSPACE: OPPE Policy Revision (oppe_policy)]", sys_inst)
        self.assertIn("Policy.docx", sys_inst)

        # Tool filter preserves project + delegation + deliverable tools
        filtered = eng._filter_tools_for_workspace([
            {"name": "query_project_knowledge_base"},
            {"name": "create_project_deliverable"},
            {"name": "delegate_heavy_task"},
            {"name": "delegate_moderate_task"},
            {"name": "roll_dice"},
        ])
        filtered_names = {d["name"] for d in filtered}
        self.assertEqual(filtered_names, {
            "query_project_knowledge_base",
            "create_project_deliverable",
            "delegate_heavy_task",
            "delegate_moderate_task",
        })

        # send_text routes project turns directly to _handle_project_text_turn without Live WebSocket
        eng.conn_mgr = MagicMock()
        eng.notify = MagicMock()
        eng._ensure_live_connected = AsyncMock()
        eng._text_queue = AsyncMock()
        eng._handle_project_text_turn = AsyncMock(return_value={"status": "success"})

        await eng.send_text("Review the uploaded policy", web_search_override=False, reasoning_mode_override="auto")
        eng._ensure_live_connected.assert_not_called()
        eng._text_queue.put.assert_not_called()
        eng._handle_project_text_turn.assert_called_once()
        # Viewer context must NOT leak into clean_text
        called_text = eng._handle_project_text_turn.call_args[0][0]
        self.assertEqual(called_text, "Review the uploaded policy")

    def test_gui_bridge_in_app_preview_and_file_picker(self):
        self.project_svc.add_file(
            "oppe_policy",
            "Proposal.md",
            b"# Policy Proposal\n\n| Tier | Action |\n|---|---|\n| 1 | Mentorship |\n",
            source_type="agent_artifact",
        )
        bridge = object.__new__(GuiBridge)
        bridge.project_service = self.project_svc
        bridge._on_engine_event = MagicMock()
        bridge._broadcast_companion_tabs_updated = MagicMock()

        # In-app markdown preview returns rendered HTML + blocks traversal
        prev = bridge.get_project_file_preview("oppe_policy", "Proposal.md")
        self.assertEqual(prev["status"], "success")
        self.assertIn("Policy Proposal", prev["document"]["rendered_html"])
        self.assertIn("<table", prev["document"]["rendered_html"])
        self.assertTrue(prev["document"]["supports_rich_copy"])

        trav = bridge.get_project_file_preview("oppe_policy", "../projects.json")
        self.assertEqual(trav["status"], "error")
        self.assertIn("Access denied", trav["message"])

        # File picker upload ingests selected disk file
        sample_upload = os.path.join(self.test_dir, "Uploaded_Policy.txt")
        with open(sample_upload, "w", encoding="utf-8") as f:
            f.write("Hospital behavioral policy text.")
        mock_win = MagicMock()
        mock_win.create_file_dialog.return_value = [sample_upload]
        bridge._window = mock_win

        with patch.dict("sys.modules", {"webview": SimpleNamespace(OPEN_DIALOG=10)}):
            up_res = bridge.pick_and_upload_project_files("oppe_policy")
        self.assertEqual(up_res["status"], "success")
        self.assertEqual(up_res["count"], 1)
        self.assertIn("Uploaded_Policy.txt", {f["filename"] for f in self.project_svc.list_files("oppe_policy")})
        bridge._on_engine_event.assert_called_with("project_update", {"project_id": "oppe_policy"})

    def test_legacy_project_reasoning_modes_migrate_to_helium(self):
        self.project_svc.data["projects"]["oppe_policy"]["reasoning_mode"] = "hydrogen_medium"
        self.assertEqual(self.project_svc.get_reasoning_mode("oppe_policy"), "helium_medium")
        self.project_svc.update_project("oppe_policy", reasoning_mode="hydrogen_high")
        self.assertEqual(self.project_svc.get_reasoning_mode("oppe_policy"), "helium_high")

    def test_file_picker_defaults_to_all_files_and_image_preview_support(self):
        import io
        from pathlib import Path
        from PIL import Image
        from core.document_viewer import render_file_preview

        bridge = object.__new__(GuiBridge)
        bridge.project_service = self.project_svc
        bridge._on_engine_event = MagicMock()
        bridge._broadcast_companion_tabs_updated = MagicMock()

        # Generate a real PNG image larger than 4KB so len(bytes)//4 != 512
        img = Image.new("RGBA", (64, 32), (30, 144, 255, 255))
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        png_bytes = buf.getvalue()
        png_path = os.path.join(self.test_dir, "diagram.png")
        with open(png_path, "wb") as f:
            f.write(png_bytes)

        mock_win = MagicMock()
        mock_win.create_file_dialog.return_value = [png_path]
        bridge._window = mock_win

        with patch.dict("sys.modules", {"webview": SimpleNamespace(OPEN_DIALOG=10)}):
            up_res = bridge.pick_and_upload_project_files("oppe_policy")
        self.assertEqual(up_res["status"], "success")
        self.assertEqual(up_res["count"], 1)

        # Verify picker defaults to "All files (*.*)" first
        _, kwargs = mock_win.create_file_dialog.call_args
        self.assertEqual(kwargs["file_types"][0], "All files (*.*)")

        # Verify image token estimate uses multimodal heuristic (512), not raw bytes // 4
        meta = up_res["uploaded"][0]
        self.assertEqual(meta["estimated_tokens"], 512)

        # Verify PNG in-app preview returns image mode with dimensions and base64 data URI
        prev = bridge.get_project_file_preview("oppe_policy", "diagram.png")
        self.assertEqual(prev["status"], "success")
        doc = prev["document"]
        self.assertEqual(doc["preview_kind"], "image")
        self.assertEqual(doc["image_width"], 64)
        self.assertEqual(doc["image_height"], 32)
        self.assertEqual(doc["image_mime"], "image/png")
        self.assertIn("64 × 32 px", doc["meta_summary"])
        self.assertIn('<img class="doc-image-preview" src="data:image/png;base64,', doc["rendered_html"])

        # Verify SVG is safely base64-encoded inside <img> rather than inlined as raw markup
        svg_path = os.path.join(self.test_dir, "vector.svg")
        with open(svg_path, "w", encoding="utf-8") as f:
            f.write('<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>')
        svg_prev = render_file_preview(svg_path, filename="vector.svg")
        self.assertEqual(svg_prev["status"], "success")
        svg_doc = svg_prev["document"]
        self.assertEqual(svg_doc["preview_kind"], "image")
        self.assertEqual(svg_doc["image_mime"], "image/svg+xml")
        self.assertIn('<img class="doc-image-preview" src="data:image/svg+xml;base64,', svg_doc["rendered_html"])
        self.assertNotIn("<script>", svg_doc["rendered_html"])

        # Verify 3-column Projects table and CSS fixes
        root = Path(__file__).resolve().parents[2]
        html = (root / "ui" / "static" / "index.html").read_text(encoding="utf-8")
        self.assertIn('<th class="col-tokens">Tokens (Est.)</th>', html)
        self.assertIn('<th class="col-actions">Actions</th>', html)
        self.assertNotIn("<th>Type</th>", html)
        self.assertNotIn("<th>Source</th>", html)
        self.assertIn("Images, Code)", html)

        js = (root / "ui" / "static" / "projects.js").read_text(encoding="utf-8")
        self.assertIn('colspan="3"', js)
        self.assertNotIn('colspan="5"', js)
        self.assertIn("is-image-mode", js)
        self.assertIn("doc-source-sub", js)

        css = (root / "ui" / "static" / "style.css").read_text(encoding="utf-8")
        self.assertIn(".badge-count {\n  display: inline-flex;\n  align-items: center;\n  white-space: nowrap;", css)
        self.assertIn(".doc-image-preview", css)
        self.assertIn(".dossier-paper-page.is-image-mode", css)

    def test_project_max_steps_persistence_and_clamping(self):
        # Default is 12
        self.assertEqual(self.project_svc.get_max_steps("oppe_policy"), 12)

        # Updating to valid presets persists cleanly
        self.project_svc.update_project("oppe_policy", max_steps=20)
        self.assertEqual(self.project_svc.get_max_steps("oppe_policy"), 20)
        self.project_svc.update_project("oppe_policy", max_steps=30)
        self.assertEqual(self.project_svc.get_max_steps("oppe_policy"), 30)

        # Clamping out-of-range & invalid values
        self.project_svc.update_project("oppe_policy", max_steps=1)
        self.assertEqual(self.project_svc.get_max_steps("oppe_policy"), 4)
        self.project_svc.update_project("oppe_policy", max_steps=200)
        self.assertEqual(self.project_svc.get_max_steps("oppe_policy"), 30)
        self.project_svc.update_project("oppe_policy", max_steps="not_a_number")
        self.assertEqual(self.project_svc.get_max_steps("oppe_policy"), 12)

        # GuiBridge.update_project forwards max_steps
        bridge = object.__new__(GuiBridge)
        bridge.project_service = self.project_svc
        bridge._on_engine_event = MagicMock()
        bridge._broadcast_companion_tabs_updated = MagicMock()
        res = bridge.update_project("oppe_policy", max_steps=20)
        self.assertEqual(res["status"], "success")
        self.assertEqual(self.project_svc.get_max_steps("oppe_policy"), 20)

    async def test_project_agent_uses_project_max_steps_and_override(self):
        self.project_svc.update_project("oppe_policy", max_steps=5)
        cfg = {"tier2_medium_model": "gemini-helium:medium", "tier2_high_model": "gemini-helium:high"}
        dispatcher = ToolDispatcher(config_getter=lambda: cfg)
        dispatcher.dispatch = AsyncMock(return_value={"status": "success", "matches": []})

        fc_loop = SimpleNamespace(name="search_project_file", args={"filename": "index.html", "query": "ttrpg"})
        resp_loop = MagicMock()
        resp_loop.function_calls = [fc_loop]
        resp_loop.text = ""
        resp_loop.candidates = [SimpleNamespace(
            content=SimpleNamespace(role="model", parts=[SimpleNamespace(function_call=fc_loop)]),
            grounding_metadata=None,
            finish_reason="STOP",
        )]
        mock_client = MagicMock()
        mock_client.models.generate_content.return_value = resp_loop

        runner = ProjectReasoningRunner(
            client_getter=lambda: mock_client,
            config_getter=lambda: cfg,
            project_service=self.project_svc,
            dispatcher=dispatcher,
            session_mgr=self.session_mgr,
            notify_fn=lambda *a, **kw: None,
        )

        # Uses project-level max_steps (5)
        res1 = await runner.run_turn(project_id="oppe_policy", user_text="Inspect index.html")
        self.assertTrue(res1["hit_max_iterations"])
        self.assertEqual(res1["max_steps"], 5)
        self.assertEqual(res1["steps_used"], 5)
        self.assertIn("maximum step limit (5/5)", res1["answer"])

        # Explicit max_steps_override (4) overrides project setting (5)
        res2 = await runner.run_turn(project_id="oppe_policy", user_text="Inspect index.html", max_steps_override=4)
        self.assertTrue(res2["hit_max_iterations"])
        self.assertEqual(res2["max_steps"], 4)
        self.assertEqual(res2["steps_used"], 4)
        self.assertIn("maximum step limit (4/4)", res2["answer"])

    async def test_project_agent_checkpoint_wrapup_on_step_limit(self):
        cfg = {"tier2_medium_model": "gemini-helium:medium", "tier2_high_model": "gemini-helium:high"}
        dispatcher = ToolDispatcher(config_getter=lambda: cfg)
        dispatcher.dispatch = AsyncMock(return_value={"status": "success", "filename": "index.html"})

        fc_patch = SimpleNamespace(name="patch_project_file", args={"filename": "index.html"})
        resp_tool = MagicMock()
        resp_tool.function_calls = [fc_patch]
        resp_tool.text = ""
        resp_tool.candidates = [SimpleNamespace(
            content=SimpleNamespace(role="model", parts=[SimpleNamespace(function_call=fc_patch)]),
            grounding_metadata=None,
            finish_reason="STOP",
        )]

        checkpoint_md = (
            "### Completed So Far\n"
            "- Updated header navigation in `index.html`.\n"
            "### Remaining Work\n"
            "- Add About tab content and Buy Me a Coffee link.\n"
            "### Exact Next Step\n"
            "- Patch `#tab-about` section."
        )
        resp_wrapup = MagicMock()
        resp_wrapup.function_calls = []
        resp_wrapup.text = checkpoint_md
        resp_wrapup.candidates = [SimpleNamespace(
            content=SimpleNamespace(role="model", parts=[SimpleNamespace(text=checkpoint_md, thought=False)]),
            grounding_metadata=None,
            finish_reason="STOP",
        )]

        mock_client = MagicMock()
        mock_client.models.generate_content.side_effect = [resp_tool, resp_tool, resp_tool, resp_tool, resp_wrapup]

        events = []
        runner = ProjectReasoningRunner(
            client_getter=lambda: mock_client,
            config_getter=lambda: cfg,
            project_service=self.project_svc,
            dispatcher=dispatcher,
            session_mgr=self.session_mgr,
            notify_fn=lambda et, d: events.append((et, d)),
            max_iterations=4,
        )

        res = await runner.run_turn(project_id="oppe_policy", user_text="Update index.html")
        self.assertTrue(res["hit_max_iterations"])
        self.assertEqual(res["max_steps"], 4)
        self.assertEqual(res["steps_used"], 4)
        self.assertIn("maximum step limit (4/4)", res["answer"])
        self.assertIn("### Completed So Far", res["answer"])
        self.assertIn("### Remaining Work", res["answer"])
        self.assertIn("Continue", res["answer"])

        # 5th call (wrap-up) must have tools disabled
        wrapup_cfg = mock_client.models.generate_content.call_args_list[4][1]["config"]
        self.assertFalse(getattr(wrapup_cfg, "tools", None))

        # Assistant chat_event carries hit_max_iterations & max_steps
        assistant_ev = [d for et, d in events if et == "chat_event" and d.get("type") == "assistant"]
        self.assertEqual(len(assistant_ev), 1)
        self.assertTrue(assistant_ev[0]["hit_max_iterations"])
        self.assertEqual(assistant_ev[0]["max_steps"], 4)

        # Turn memory persisted checkpoint text
        self.assertTrue(self.session_mgr.history)
        self.assertEqual(self.session_mgr.history[-1]["role"], "model")
        self.assertIn("### Completed So Far", self.session_mgr.history[-1]["parts"][0]["text"])

    async def test_project_agent_checkpoint_deterministic_fallback_when_wrapup_fails(self):
        cfg = {"tier2_medium_model": "gemini-helium:medium", "tier2_high_model": "gemini-helium:high"}
        dispatcher = ToolDispatcher(config_getter=lambda: cfg)
        dispatcher.dispatch = AsyncMock(return_value={"status": "success", "filename": "index.html"})

        fc_patch = SimpleNamespace(name="patch_project_file", args={"filename": "index.html"})
        resp_tool = MagicMock()
        resp_tool.function_calls = [fc_patch]
        resp_tool.text = ""
        resp_tool.candidates = [SimpleNamespace(
            content=SimpleNamespace(role="model", parts=[SimpleNamespace(function_call=fc_patch)]),
            grounding_metadata=None,
            finish_reason="STOP",
        )]

        mock_client = MagicMock()
        mock_client.models.generate_content.side_effect = [
            resp_tool, resp_tool, resp_tool, resp_tool, RuntimeError("wrapup timeout")
        ]

        runner = ProjectReasoningRunner(
            client_getter=lambda: mock_client,
            config_getter=lambda: cfg,
            project_service=self.project_svc,
            dispatcher=dispatcher,
            session_mgr=self.session_mgr,
            notify_fn=lambda *a, **kw: None,
            max_iterations=4,
        )

        res = await runner.run_turn(project_id="oppe_policy", user_text="Update index.html")
        self.assertEqual(res["status"], "success")
        self.assertTrue(res["hit_max_iterations"])
        self.assertIn("maximum step limit (4/4)", res["answer"])
        self.assertIn("### Progress Summary", res["answer"])
        self.assertIn("index.html", res["answer"])
        self.assertIn("patch_project_file", res["answer"])


if __name__ == "__main__":
    unittest.main()
