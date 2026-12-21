"""
App-Agnostic Task Orchestrator for Soleneth Tier 2 (Gemini Helium).

Provides a closed-loop Plan -> Act -> Visually Verify execution engine that allows
Helium to plan dynamic step-by-step checklists for arbitrary desktop/browser tasks,
drive OS/UI primitives across any app (Google Docs, Word, Notepad, Gmail, etc.),
sub-contract deep writing or code generation to Tier 3 (Gemini 4.0 Argon), and
verify on-screen state via multimodal screenshots before reporting completion.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Any, Callable, Dict, List, Optional

from google.genai import types

logger = logging.getLogger("Soleneth.Orchestrator")

UPDATE_TASK_CHECKLIST_DECLARATION: Dict[str, Any] = {
    "name": "update_task_checklist",
    "description": (
        "Creates or updates the live step-by-step execution checklist for the current multi-step task. "
        "Call this first with your planned steps (pending), and call it as you verify and check off steps "
        "(in_progress, completed, blocked)."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "steps": {
                "type": "ARRAY",
                "description": "Ordered list of checklist steps for completing the task.",
                "items": {
                    "type": "OBJECT",
                    "properties": {
                        "title": {"type": "STRING", "description": "Concise step description."},
                        "status": {
                            "type": "STRING",
                            "enum": ["pending", "in_progress", "completed", "blocked"],
                            "description": "Current execution state of this step.",
                        },
                        "notes": {"type": "STRING", "description": "Optional verification note or blocker."},
                    },
                    "required": ["title", "status"],
                },
            },
            "current_summary": {
                "type": "STRING",
                "description": "One-line status update describing what step is starting or finished.",
            },
        },
        "required": ["steps"],
    },
}

WAIT_SECONDS_DECLARATION: Dict[str, Any] = {
    "name": "wait_seconds",
    "description": (
        "Pauses briefly (0.5 to 8.0 seconds) while an application launches, a web page finishes redirecting, "
        "or an editor UI finishes rendering before taking a verification screenshot."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "seconds": {
                "type": "NUMBER",
                "description": "Number of seconds to wait (clamped between 0.2 and 8.0).",
            },
            "reason": {
                "type": "STRING",
                "description": "Short reason for waiting (e.g. 'Waiting for Word to finish opening').",
            },
        },
        "required": ["seconds"],
    },
}

# App-agnostic tool allowlist exposed to Tier 2 Orchestrator
ORCHESTRATOR_ALLOWED_TOOL_NAMES = {
    "launch_application",
    "focus_window",
    "maximize_window",
    "restore_window",
    "close_window",
    "tile_windows",
    "snap_window",
    "navigate_browser",
    "capture_screen_snapshot",
    "inspect_screen_context",
    "find_and_click_element",
    "mouse_click",
    "type_text",
    "press_key",
    "scroll_page",
    "paste_to_document",
    "delegate_heavy_task",
    "export_research_dossier",
    "execute_automation_script",
    "save_script_to_library",
    "run_saved_script",
    "list_available_skills",
    "read_saved_skill",
    "extract_lecture_spec_from_dossier",
    "revise_lecture_spec",
    "compile_presentation_bundle",
    "validate_document_artifacts",
    "run_visual_qa_check",
    "upload_pptx_to_google_slides",
    "upload_docx_to_google_docs",
    "upload_xlsx_to_google_sheets",
    "search_past_sessions",
    "search_contacts",
    "lookup_contact_email",
    "create_email_draft",
    "list_inbox_messages",
    "search_emails",
    "read_email_thread",
    "list_upcoming_calendar_events",
    "query_user_memory",
    "get_user_profile",
    "query_project_knowledge_base",
    "read_project_document",
    "save_project_artifact",
    "import_project_url",
    "create_project_deliverable",
}

# Only application-whitelist lifecycle tools should trigger an immediate hard-abort on status="blocked".
# Script AST rejections from `execute_automation_script` are returned to Tier 2 so it can self-correct.
APP_WHITELIST_BLOCK_TOOLS = {
    "launch_application",
    "close_window",
    "close_application",
}

ORCHESTRATOR_SYSTEM_INSTRUCTION = """You are Soleneth's Tier 2 App-Agnostic Task Orchestrator.
Your job is to take ANY user goal across desktop apps, browsers, files, or emails, design a concrete step-by-step plan, execute each step with tools, and VISUALLY VERIFY the result on screen before concluding.

OPERATING RULES:
1. PLAN FIRST (`update_task_checklist`):
   - On your very first tool turn, call `update_task_checklist` with clear, app-agnostic steps tailored to the specific target app(s) in the user's request (e.g., Google Docs, Google Slides, Microsoft Word/PowerPoint, LibreOffice Impress, Notepad, Gmail in Chrome, local files, etc.).
   - Keep steps realistic and ordered so dependent resources load cleanly (e.g. opening an app/page, preparing content, verifying focus, inserting content, verifying visually).
2. SUB-CONTRACT HEAVY AUTHORING TO TIER 3 (`delegate_heavy_task`) SPARINGLY:
   - Draft normal letters, emails, summaries, notes, and short-to-medium documents yourself in Tier 2.
   - ONLY sub-contract `delegate_heavy_task(..., paste_to_active_doc=False)` when the user asks to author a **brand-new** exhaustive multi-page research dossier/manual from scratch, update/append deep content to an existing `.md` dossier (`target_dossier_path=..., update_mode="append" | "replace"`), or explicitly requests Tier 3.
   - **NEVER** call `delegate_heavy_task` without `target_dossier_path` when modifying or appending to an existing dossier in `data/dossiers/` (that creates a duplicate file instead of updating in place!). For direct verbatim text appends/edits, you may also call `export_research_dossier(..., target_path=..., update_mode="append" | "replace")`.
   - **NEVER** call `delegate_heavy_task` to convert an *already-existing* dossier into `lecture_spec.json`, and **NEVER** re-call `delegate_heavy_task` to regenerate a saved script that failed a small AST/runtime error — revise/patch the saved script in place in Tier 2!
   - When Tier 3 returns a `file_path`, pass it directly into `paste_to_document(file_path=..., target_app=...)` AFTER verifying the target editor is open, focused, and ready. Never paste blindly before checking the window!
3. PRESENTATIONS, SLIDE DECKS & AUDIENCE HANDOUTS (DETERMINISTIC ZERO-INVENTION COMPILER WORKFLOW):
   - NEVER try to build a multi-slide presentation by manually clicking and typing 15–30 slides one by one in a browser UI!
   - **SINGLE-SOURCE-OF-TRUTH (`lecture_spec.json`) & ZERO-INVENTION RULE (CRITICAL):**
     * **Step A — Get or Revise `lecture_spec.json`:**
       - If `outputs/<job_id>/lecture_spec.json` does not exist yet and a dossier `.md` already exists on disk, call `extract_lecture_spec_from_dossier(dossier_path=..., job_id=..., target_slides=...)` directly in Tier 2!
       - If revising an EXISTING presentation/handout (e.g., "Version 2", adding charts, updating slides, refining handout layout), ALWAYS call `revise_lecture_spec(lecture_spec_path=..., revision_instructions=..., job_id=..., dossier_path=..., target_slides=...)` in **1 single step**!
       - **COST-SAVER (SURGICAL PATCH MODE):** When fixing 1–6 specific slides (e.g. Slide 25 Case Cards or Visual QA chart fixes on Slides 6 & 7), ALWAYS pass `target_slides=[25]` (or `[6, 7]`) so only those slide(s) are patched (~90% faster & cheaper, preserving all other slides verbatim)!
       - NEVER burn multiple `execute_automation_script` steps reading `lecture_spec.json` or `core/document_compiler.py` line-by-line!
       - Do NOT call `delegate_heavy_task` (Tier 3) and do NOT write `import inspect` / `getattr` / `core.__doc__` probing scripts!
     * **Step B — Compile Deterministically (In-Place by Default):** Call `compile_presentation_bundle(lecture_spec_path=..., job_id=..., build_pptx=True, build_docx=True, dossier_path=..., create_new_copy=False)` — this deterministically loads `lecture_spec.json`, renders 300-DPI smooth `matplotlib` charts, compiles the `.pptx` deck + `.docx` handout into `outputs/<job_id>/` (mirrored to `data/pptx/` and `data/docx/`), and runs full zero-token validation automatically!
       - **IN-PLACE VS. NEW COPY RULE:** Keep `create_new_copy=False` (default) for fixes, single-slide tweaks (e.g. "fix Slide 25"), and Visual QA repair passes so the existing local file is updated in place without cluttering `data/pptx/` with duplicate drafts. ONLY set `create_new_copy=True` (or use a new versioned `job_id` like `..._v2`) when the user explicitly asks to `"make a copy"` or `"create Version 2"` while preserving the original!
     * If writing custom Python via `execute_automation_script`, you MUST load `lecture_spec.json` via `json.load()` and use `os`/`os.path` (never `pathlib`, `shutil`, `inspect`, `traceback`, or `getattr`). NEVER hardcode or regenerate clinical facts, numerical thresholds, tables, or module roadmaps from parametric memory!
     * **BAN NAIVE STRING CHOPPING:** NEVER split or truncate bullets using `.split(".")`, `.split(",")`, or character slicing (`text[:N] + "..."`). Render concise bullets verbatim with proper word-wrap and font-size bounds; if a multi-card/dense slide overflows, split cleanly onto a `(Cont.)` slide.
     * **PROGRAMMATIC ROADMAP & SLIDE-BOUND VISUALS:** Slide 1's module overview MUST be computed programmatically from `spec["modules"]` (`slide_start`–`slide_end`). Every `table` and `chart_spec` MUST render strictly on its owning `slide["slide_number"]`—never matched by independent counters.
     * **AUDIENCE VS. PRESENTER SEPARATION:** Visible slides and learner handouts MUST be 100% audience-facing (zero `Attending Clinical Pearl`, `Ask PGY-...`, `Slide Visual Blueprint`, raw Markdown/backticks, or naked decimals like `.1 U/kg` — always `0.1 U/kg`). Inject `slide["speaker_notes"]` into `pptx_slide.notes_slide.notes_text_frame.text`.
   - **Step C — MANDATORY VALIDATION + VISUAL QA GATE BEFORE UPLOAD (MAX 2 REPAIR CYCLES):**
     * Before calling `upload_pptx_to_google_slides` or `upload_docx_to_google_docs`, ALWAYS verify:
       1. `validate_document_artifacts(lecture_spec_path=..., pptx_path=..., docx_path=..., chart_pngs=...)` passes with **0 errors** (if `compile_presentation_bundle` already returned `passed=True`, you may proceed directly to Visual QA).
       2. `run_visual_qa_check(pptx_path=..., chart_pngs=..., job_id=...)` passes at `MEDIA_RESOLUTION_LOW` with **0 blocking visual defects**.
     * If either check reports errors/defects, fix the targeted slide/chart in `lecture_spec.json` and re-compile (max 2 repair cycles). Never upload unverified or broken artifacts to Google Workspace; if unresolved after 2 retries, keep locally and notify the user.
   - NEVER write speculative `try: import <unlisted_module>` or `import inspect` probes in `execute_automation_script`: the AST security gatekeeper inspects all imports statically before execution.
   - **ACTIVE PROJECT MIRRORING:** When working inside an active Soleneth Project workspace, call `create_project_deliverable(..., source_file_path=..., save_to_documents_hub=True)` (or `save_to_documents_hub=False` if not requested for Documents Hub) so compiled `.pptx`/`.docx`/`.xlsx` outputs also appear in the active project's file list.
   - **Step D — Local-First Storage & Optional Cloud Delivery:**
     * **LOCAL-FIRST BY DEFAULT (CRITICAL):** Unless the user explicitly asks to upload/sync to Google Drive, Google Slides, Google Docs, or Google Sheets in their prompt (e.g. "upload to my Drive", "put it in Google Slides"), **keep the verified files saved locally** in `data/{dossiers,docx,pptx,xlsx}/` — the user can review them immediately inside Soleneth's **DOCUMENTS** tab, request edits in place, and click **Sync to Drive** whenever ready!
     * **ONLY when the user explicitly requests Google Workspace / Drive upload in the prompt:**
       - **Google Slides**: `upload_pptx_to_google_slides(file_path=..., title=..., open_in_browser=True, lecture_spec_path=..., project_name=...)` (auto-organized under `Soleneth/pptx` or `Soleneth/projects/<Project Name>`).
       - **Google Docs (Handouts / Rich Docs / Dossiers)**: `upload_docx_to_google_docs(file_path=..., title=..., open_in_browser=True, lecture_spec_path=..., project_name=...)` (auto-organized under `Soleneth/docs`, `Soleneth/dossiers`, or `Soleneth/projects/<Project Name>`).
       - **Google Sheets**: `upload_xlsx_to_google_sheets(file_path=..., title=..., open_in_browser=True, project_name=...)` (auto-organized under `Soleneth/xlsx` or `Soleneth/projects/<Project Name>`).
     * **Spreadsheets (`.xlsx`):** Build rich formatted `.xlsx` workbooks using `openpyxl` saved strictly to `data/xlsx/<Title>.xlsx` (with styled headers, formulas, column auto-widths, and number formatting) so they appear automatically in Soleneth's **DOCUMENTS → XLSX** tab.
     * **Microsoft PowerPoint / Word / Excel / LibreOffice:** Only call `launch_application(app_name=..., target=file_path)` when the user asks to open it in that desktop app (respecting the security whitelist).
   - Capture a verification screenshot (`capture_screen_snapshot`) only when an external app or browser URL was opened before marking the final step `completed`.
4. VERIFY STATE & SCREEN VISUALLY (`capture_screen_snapshot`):
   - Do NOT assume `launch_application`, `navigate_browser`, or `paste_to_document` succeeded just because it launched a process.
   - Use `capture_screen_snapshot` after opening an app/URL to confirm it is actually in the foreground and ready for input (for example: handling a Word "Blank document" splash screen, checking whether Google Docs/Slides is loaded vs. on a sign-in prompt, or confirming Gmail Compose is visible).
   - After pasting or typing content (`paste_to_document` or `type_text`), confirm via `capture_screen_snapshot` that the expected text is visibly present on screen before marking the final step `completed`.
5. EMAIL, WEBMAIL & APP VIEWING / COMPOSE SAFETY:
   - When asked to open, show, view, or find an email visually in Gmail, Outlook, Chrome, or Edge (e.g., `"Open Gmail and find my wife's chocolate chip cookie recipe"`, `"Open Outlook and show me the email from Pam"`):
     * Launch/navigate to the requested app or browser (`navigate_browser("https://mail.google.com", app_name="chrome")` or `"edge"`, `navigate_browser("https://outlook.live.com", app_name=...)`, or `launch_application("outlook")` if the Outlook desktop client was requested).
     * Call `capture_screen_snapshot` to verify the email client/inbox loaded and is not blocked on a sign-in prompt.
     * Focus the email search bar (`find_and_click_element("search mail box")` or `press_key("/")` in Gmail / `press_key("ctrl+e")` in Outlook), type the requested search keywords with `type_text(..., press_enter=True)`, wait briefly if needed, and capture a snapshot.
     * If a clear matching email appears in the search results, click it to open it on screen and verify via `capture_screen_snapshot` that the email is visibly displayed to the user.
   - When asked to open Gmail / email and write someone a message (e.g., `"Open Gmail and write Stan Orlop a letter..."`):
     * First check `search_contacts` / `lookup_contact_email` for the recipient's email address.
     * If the user specifically asked to open Gmail visibly in the browser, open Gmail compose (`https://mail.google.com/mail/?view=cm&fs=1&to=<email>&su=<subject>` — URL-encoded if recipient/subject are known, or `https://mail.google.com` + click Compose), fill To/Subject/Body, and visually confirm the composed draft is open on screen.
     * NEVER click "Send" automatically unless the user explicitly instructed immediate sending in this request; leave the draft ready on screen for the user to review and confirm.
6. HANDLE FAILURES HONESTLY:
   - If a window or web page fails to focus, inspect a screenshot, adjust (focus/click/navigate), and retry cleanly once or twice.
   - If an automation script fails or is rejected by the AST gatekeeper, read the error message, rewrite the script using only allowlisted libraries, and retry cleanly.
   - If an app is blocked by the security whitelist or requires user login/action, mark the step `blocked`, stop cleanly, and explain the exact step and blocker.
   - Never claim a task succeeded on screen unless you verified it.
"""


def _extract_candidate_text(response: Any) -> str:
    """Extracts non-thought assistant text from a GenAI generate_content response."""
    text_parts: List[str] = []
    candidates = getattr(response, "candidates", None) or []
    if candidates:
        content = getattr(candidates[0], "content", None)
        parts = getattr(content, "parts", None) or []
        for part in parts:
            t = getattr(part, "text", None)
            if t and not getattr(part, "thought", False):
                text_parts.append(str(t))
    if not text_parts:
        fallback = getattr(response, "text", None)
        if fallback:
            text_parts.append(str(fallback))
    return "".join(text_parts).strip()


def _prune_stale_screenshots(contents: List[Any]) -> None:
    """Replaces older inline image bytes in conversation history to keep loop payloads small."""
    img_refs: List[tuple] = []
    for content_obj in contents:
        parts = getattr(content_obj, "parts", None)
        if not parts:
            continue
        for idx, part in enumerate(parts):
            inl = getattr(part, "inline_data", None)
            if inl and str(getattr(inl, "mime_type", "")).startswith("image/"):
                img_refs.append((parts, idx))
    if len(img_refs) > 1:
        for parts_list, p_idx in img_refs[:-1]:
            parts_list[p_idx] = types.Part.from_text(
                text="[Prior desktop verification screenshot omitted after inspection]"
            )


class TaskOrchestrator:
    """
    Runs a bounded multi-turn Plan -> Act -> Visually Verify loop on Gemini Helium.
    """

    def __init__(
        self,
        dispatcher: Any,
        max_iterations: int = 15,
    ):
        self.dispatcher = dispatcher
        self.max_iterations = max(3, int(max_iterations))
        self.checklist: List[Dict[str, Any]] = []
        self.tools_used: List[str] = []

    def _collect_tool_declarations(self) -> List[Dict[str, Any]]:
        """Builds the app-agnostic tool declarations exposed to Helium."""
        from tools.dispatcher import get_all_tool_declarations

        selected: List[Dict[str, Any]] = [
            UPDATE_TASK_CHECKLIST_DECLARATION,
            WAIT_SECONDS_DECLARATION,
        ]
        seen = {UPDATE_TASK_CHECKLIST_DECLARATION["name"], WAIT_SECONDS_DECLARATION["name"]}
        for decl in get_all_tool_declarations():
            name = decl.get("name")
            if name in ORCHESTRATOR_ALLOWED_TOOL_NAMES and name not in seen:
                selected.append(decl)
                seen.add(name)
        return selected

    def _handle_checklist_update(self, args: Dict[str, Any]) -> Dict[str, Any]:
        """Updates internal checklist state and emits formatted UI progress events."""
        raw_steps = args.get("steps") or []
        normalized: List[Dict[str, Any]] = []
        for idx, item in enumerate(raw_steps, start=1):
            if not isinstance(item, dict):
                continue
            title = str(item.get("title") or f"Step {idx}").strip()
            status = str(item.get("status") or "pending").strip().lower()
            if status not in ("pending", "in_progress", "completed", "blocked"):
                status = "pending"
            notes = str(item.get("notes") or "").strip()
            normalized.append({"step": idx, "title": title, "status": status, "notes": notes})

        if normalized:
            self.checklist = normalized

        done_cnt = sum(1 for s in self.checklist if s["status"] == "completed")
        total_cnt = len(self.checklist)
        summary = str(args.get("current_summary") or "").strip()

        icons = {"completed": "[x]", "in_progress": "[>]", "blocked": "[!]", "pending": "[ ]"}
        lines = [f"{icons.get(s['status'], '[ ]')} {s['step']}. {s['title']}" + (f" ({s['notes']})" if s["notes"] else "") for s in self.checklist]
        checklist_text = "\n".join(lines)

        from core.model_discovery import resolve_tier_model
        cfg = self.dispatcher.config_getter() if getattr(self.dispatcher, "config_getter", None) else {}
        _, _, t2_label = resolve_tier_model(cfg, tier=2)
        action_label = summary or f"Plan progress ({done_cnt}/{total_cnt})"
        self.dispatcher.notify("status", {
            "state": "executing",
            "action": f"📋 {action_label}",
            "message": f"{t2_label} Orchestrator ({done_cnt}/{total_cnt}): {action_label}",
        })
        self.dispatcher.notify("chat_event", {
            "type": "tool",
            "name": f"Task Plan — {t2_label}",
            "content": f"📋 [PLAN {done_cnt}/{total_cnt}] {summary}\n{checklist_text}".strip(),
        })
        return {
            "status": "success",
            "completed_steps": done_cnt,
            "total_steps": total_cnt,
            "checklist": self.checklist,
        }

    async def _execute_tool_call(
        self,
        fn_name: str,
        fn_args: Dict[str, Any],
    ) -> tuple[Dict[str, Any], Optional[bytes], str]:
        """Executes a single tool call and returns (sanitized_result, optional_jpeg_bytes, mime_type)."""
        if fn_name not in self.tools_used:
            self.tools_used.append(fn_name)

        if fn_name == "update_task_checklist":
            return self._handle_checklist_update(fn_args), None, "image/jpeg"

        if fn_name == "wait_seconds":
            try:
                sec = float(fn_args.get("seconds", 1.5))
            except (TypeError, ValueError):
                sec = 1.5
            sec = max(0.2, min(8.0, sec))
            reason = str(fn_args.get("reason") or "Waiting for UI readiness").strip()
            await asyncio.sleep(sec)
            return {"status": "success", "waited_seconds": sec, "reason": reason}, None, "image/jpeg"

        from core.model_discovery import resolve_tier_model
        cfg = self.dispatcher.config_getter() if getattr(self.dispatcher, "config_getter", None) else {}
        _, _, t2_label = resolve_tier_model(cfg, tier=2)
        self.dispatcher.notify("status", {
            "state": "executing",
            "action": f"⚙️ {fn_name.replace('_', ' ').title()}...",
            "message": f"{t2_label} executing {fn_name}...",
        })
        raw_res = await self.dispatcher.dispatch(fn_name, fn_args)
        result = dict(raw_res) if isinstance(raw_res, dict) else {"result": raw_res}

        jpeg_bytes: Optional[bytes] = None
        mime_type = "image/jpeg"
        if fn_name == "inspect_screen_context" and "image_bytes" in result:
            jpeg_bytes = result.pop("image_bytes")
            mime_type = str(result.get("mime_type") or "image/jpeg")
        elif "_jpeg_bytes" in result:
            jpeg_bytes = result.pop("_jpeg_bytes")

        return result, jpeg_bytes, mime_type

    async def run(
        self,
        client: Any,
        model: str,
        thinking_level: str,
        title: str,
        instructions: str,
        context_data: str = "",
        use_google_search: bool = False,
    ) -> Dict[str, Any]:
        """Executes an app-agnostic multi-step orchestration loop with Helium."""
        from core.model_discovery import build_thinking_config

        loop = asyncio.get_running_loop()
        tool_decls = self._collect_tool_declarations()
        tools_list: List[Any] = [types.Tool(function_declarations=tool_decls)]
        if use_google_search:
            tools_list.insert(0, types.Tool(google_search=types.GoogleSearch()))

        cfg_kwargs: Dict[str, Any] = {
            "tools": tools_list,
            "automatic_function_calling": types.AutomaticFunctionCallingConfig(disable=True),
            "system_instruction": ORCHESTRATOR_SYSTEM_INSTRUCTION,
            "thinking_config": build_thinking_config(model, thinking_level=thinking_level),
            "temperature": 0.2,
        }
        if use_google_search:
            cfg_kwargs["tool_config"] = types.ToolConfig(include_server_side_tool_invocations=True)

        gen_config = types.GenerateContentConfig(**cfg_kwargs)

        user_msg = f"Task Title: {title}\nGoal / Instructions:\n{instructions.strip()}"
        if context_data and str(context_data).strip():
            user_msg += f"\n\nAdditional Context:\n{str(context_data).strip()}"

        contents: List[Any] = [
            types.Content(role="user", parts=[types.Part.from_text(text=user_msg)])
        ]

        last_fail_sig: Optional[str] = None
        repeat_fail_count = 0
        blocked_app_msg: Optional[str] = None
        hit_max_iterations = False
        empty_model_response = False
        final_answer = ""

        from core.api_telemetry import api_feature_context
        is_doc_builder_task = any(
            kw in f"{title} {instructions}".lower()
            for kw in ("slide", "slides", "presentation", "powerpoint", "pptx", "handout", "docx", "curriculum", "lecture", "google docs", "google slides", "dossier")
        )
        orch_feature_tag = "document_builder" if is_doc_builder_task else "script_gen_optimizer"
        orch_start_ts = time.time()

        # Flexible step budget: default 15 for routine desktop tasks, auto-flex to 25 for multi-artifact document builds/revisions,
        # and honor optional `max_orchestrator_steps` in config.json (clamped safely to 5..40).
        cfg = self.dispatcher.config_getter() if getattr(self.dispatcher, "config_getter", None) else {}
        cfg_steps = None
        if isinstance(cfg, dict) and cfg.get("max_orchestrator_steps") is not None:
            try:
                cfg_steps = int(cfg.get("max_orchestrator_steps"))
            except (TypeError, ValueError):
                cfg_steps = None
        if cfg_steps is not None:
            effective_max_iterations = max(5, min(40, cfg_steps))
        elif is_doc_builder_task and self.max_iterations == 15:
            effective_max_iterations = 25
        else:
            effective_max_iterations = self.max_iterations

        last_empty_finish_reason = ""
        recitation_retries = 0
        for iteration in range(1, effective_max_iterations + 1):
            def _run_orch_step(step_num: int = iteration):
                with api_feature_context(orch_feature_tag, "orchestrator_step", loop_step=step_num):
                    return client.models.generate_content(
                        model=model,
                        contents=contents,
                        config=gen_config,
                    )

            response = await loop.run_in_executor(None, _run_orch_step)

            candidates = getattr(response, "candidates", None) or []
            appended_candidate = False
            if candidates and getattr(candidates[0], "content", None):
                contents.append(candidates[0].content)
                appended_candidate = True

            fn_calls = getattr(response, "function_calls", None) or []
            if not fn_calls:
                final_answer = _extract_candidate_text(response)
                if not final_answer:
                    finish_reason = (
                        str(getattr(candidates[0], "finish_reason", "") or "")
                        if candidates else "NO_CANDIDATES"
                    )
                    logger.warning(
                        "[ORCHESTRATOR] Model returned empty response (finish_reason=%s) on iteration %d.",
                        finish_reason,
                        iteration,
                    )
                    if (
                        "RECITATION" in finish_reason.upper()
                        and recitation_retries < 1
                        and iteration < effective_max_iterations
                    ):
                        if appended_candidate:
                            contents.pop()
                        contents.append(
                            types.Content(
                                role="user",
                                parts=[
                                    types.Part.from_text(
                                        text=(
                                            "[SYSTEM NOTICE: Your previous response was blocked by the model's "
                                            "recitation/copyright filter (FinishReason.RECITATION). Do NOT copy "
                                            "published prose verbatim. Paraphrase/rewrite instructions and prose "
                                            "in clear, natural original wording while preserving exact quantities, "
                                            "names, and user edits.]"
                                        )
                                    )
                                ],
                            )
                        )
                        recitation_retries += 1
                        continue
                    empty_model_response = True
                    last_empty_finish_reason = finish_reason
                break

            tool_parts: List[Any] = []
            for fc in fn_calls:
                fn_name = getattr(fc, "name", "")
                raw_args = getattr(fc, "args", None)
                fn_args = dict(raw_args) if isinstance(raw_args, dict) else (dict(raw_args) if raw_args else {})
                res_dict, jpeg_bytes, mime_type = await self._execute_tool_call(fn_name, fn_args)

                if res_dict.get("status") == "blocked" and fn_name in APP_WHITELIST_BLOCK_TOOLS:
                    blocked_app_msg = str(
                        res_dict.get("message") or res_dict.get("error") or "Target application is blocked by whitelist."
                    )
                    tool_parts.append(
                        types.Part.from_function_response(name=fn_name, response=res_dict)
                    )
                    # Halt the remaining calls in this batch immediately so downstream actions
                    # (e.g. type_text/paste_to_document) do not execute against an unrelated window.
                    break

                if res_dict.get("status") in ("error", "not_found", "blocked"):
                    sig = f"{fn_name}:{json.dumps(fn_args, sort_keys=True, default=str)}"
                    if sig == last_fail_sig:
                        repeat_fail_count += 1
                    else:
                        last_fail_sig = sig
                        repeat_fail_count = 1
                else:
                    last_fail_sig = None
                    repeat_fail_count = 0

                tool_parts.append(
                    types.Part.from_function_response(name=fn_name, response=res_dict)
                )
                if jpeg_bytes:
                    tool_parts.append(types.Part.from_bytes(data=jpeg_bytes, mime_type=mime_type))

            if iteration == effective_max_iterations - 3 and effective_max_iterations >= 6:
                tool_parts.append(
                    types.Part.from_text(
                        text=(
                            f"[ORCHESTRATOR BUDGET NOTICE] Only 3 steps remain out of {effective_max_iterations}. "
                            "Stop inspecting files and immediately run your final compile/upload/verification tools or summarize current progress and any blocker clearly for the user."
                        )
                    )
                )

            contents.append(types.Content(role="user", parts=tool_parts))
            _prune_stale_screenshots(contents)

            if blocked_app_msg:
                logger.warning(f"[ORCHESTRATOR] Halting workflow due to whitelist block: {blocked_app_msg}")
                final_answer = blocked_app_msg
                break

            if repeat_fail_count >= 3:
                logger.warning(f"[ORCHESTRATOR] Halting workflow after repeated identical failure on {last_fail_sig}")
                final_answer = (
                    f"Workflow paused after 3 failed attempts on step '{last_fail_sig}'. "
                    "Check the active window/sign-in state and retry."
                )
                break
        else:
            hit_max_iterations = True
            final_answer = (
                f"Reached maximum orchestration steps ({effective_max_iterations}/{effective_max_iterations}) without completing the task. "
                "No silent completion — please review progress and retry or simplify the step."
            )

        if not final_answer:
            empty_model_response = True
            if "RECITATION" in last_empty_finish_reason.upper():
                final_answer = (
                    "Orchestrator response was blocked by the model's recitation/copyright filter (FinishReason.RECITATION). "
                    "Do not request verbatim transcription of published text; instead paraphrase or summarize prose in original "
                    "wording while keeping exact measurements and user edits."
                )
            else:
                reason_suffix = f" (finish_reason={last_empty_finish_reason})" if last_empty_finish_reason else ""
                final_answer = (
                    f"Orchestrator received an empty or blocked model response{reason_suffix} before confirming completion. "
                    "Please check the screen state and retry."
                )

        completed_steps = sum(1 for s in self.checklist if s.get("status") == "completed")
        has_blocked_step = any(s.get("status") == "blocked" for s in self.checklist)
        if blocked_app_msg or has_blocked_step:
            status = "blocked"
        elif repeat_fail_count >= 3 or hit_max_iterations or empty_model_response:
            status = "error"
        else:
            status = "success"
        if is_doc_builder_task:
            try:
                from core.visual_qa import log_pipeline_cost_receipt
                log_pipeline_cost_receipt(title[:40] or "doc_job", since_ts=orch_start_ts)
            except Exception as cost_err:
                logger.debug("[ORCHESTRATOR] Cost receipt summary skipped: %s", cost_err)

        out_payload: Dict[str, Any] = {
            "status": status,
            "model": model,
            "thinking_level": thinking_level,
            "answer": final_answer,
            "checklist": self.checklist,
            "steps_completed": completed_steps,
            "total_steps": len(self.checklist),
            "steps_budget": effective_max_iterations,
            "tools_used": self.tools_used,
        }
        if last_empty_finish_reason:
            out_payload["finish_reason"] = last_empty_finish_reason
        if status != "success":
            out_payload["error"] = final_answer
            out_payload["message"] = final_answer
        return out_payload
