"""
core/project_agent.py - Reasoning-First Project Workspace Agent

Routes Projects tab conversations through Tier 2 (Helium Medium/High) by default
with seamless ramp-up to Tier 3 (Neon High), docs-first grounding, on-demand
Google Search grounding, and dual-save / project-only deliverable placement.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import time
from typing import Any, Dict, List, Optional, Tuple

from google.genai import types

from core.api_telemetry import api_feature_context
from core.logger import get_logger
from core.model_discovery import build_thinking_config, format_model_display_name, resolve_tier_model
from core.project_service import DEFAULT_PROJECT_MAX_STEPS, normalize_project_max_steps

logger = get_logger("ProjectAgent")

PROJECT_AGENT_ALLOWED_TOOLS = {
    "query_project_knowledge_base",
    "read_project_document",
    "search_project_file",
    "patch_project_file",
    "save_project_artifact",
    "create_project_deliverable",
    "import_project_url",
    "delegate_heavy_task",
    "delegate_moderate_task",
    "export_research_dossier",
    "compile_presentation_bundle",
    "extract_lecture_spec_from_dossier",
    "revise_lecture_spec",
    "generate_explanatory_image",
    "execute_automation_script",
    "remember_user_fact",
    "query_user_memory",
    "get_user_profile",
    "search_past_sessions",
}

_WEB_SEARCH_PATTERNS = re.compile(
    r"\b("
    r"search\s+(?:the\s+)?(?:web|online|internet)"
    r"|web\s+search"
    r"|google\s+(?:search|it|for|this)"
    r"|search\s+and\s+see"
    r"|look\s+up\s+online"
    r"|find\s+online"
    r"|expand\s+(?:your\s+|the\s+)?search"
    r"|other\s+hospitals?"
    r"|other\s+(?:health\s+)?systems?"
    r"|other\s+(?:medical\s+centers?|institutions?|organizations?)"
    r"|online\s+(?:programs?|courses?|modules?|curriculum|curricula)"
    r"|external\s+(?:programs?|courses?|policies|benchmarks?|sources?|options?)"
    r"|industry\s+standards?"
    r"|national\s+(?:benchmarks?|standards?|guidelines?)"
    r")\b",
    re.IGNORECASE,
)

_EAGER_DOC_PATTERNS = re.compile(
    r"\b("
    r"review|analyze|analyse|summarize|summarise|synopsis|"
    r"compare|policy|uploaded|document|documents|"
    r"attachment|attach(?:ed)?|pdf|docx|proposal|draft|report|"
    r"recipe|scan|scanned|handwrit\w*|reformat|remake|transcrib\w*|form|image|photo|"
    r"all\s+(?:the\s+)?files|every\s+(?:file|document)|whole\s+project|entire\s+project"
    r")\b",
    re.IGNORECASE,
)

_BROAD_PROJECT_REVIEW_RE = re.compile(
    r"\b("
    r"all\s+(?:the\s+)?files|every\s+(?:file|document)|whole\s+project|entire\s+project|"
    r"review|analyze|analyse|summarize|summarise|synopsis|compare|audit|policy|reformat|remake"
    r")\b",
    re.IGNORECASE,
)

_MULTIMODAL_INTENT_RE = re.compile(
    r"\b(pdf|scan|scanned|image|images|photo|picture|screenshot|diagram|handwrit\w*|recipe|visual|page\s*\d+|pages?)\b",
    re.IGNORECASE,
)

_ALL_FILES_RE = re.compile(
    r"\b(all\s+(?:the\s+)?files|every\s+(?:file|document)|whole\s+project|entire\s+project)\b",
    re.IGNORECASE,
)

_FILENAME_STOP_TOKENS = frozenset({
    "file", "files", "site", "page", "main", "data", "docs", "info",
    "notes", "test", "soleneth", "github", "project", "readme", "home",
    "html", "json", "text", "copy", "draft", "final", "document", "report",
})

_NEON_ESCALATION_PATTERNS = re.compile(
    r"\b(use\s+neon|switch\s+to\s+neon|use\s+tier\s*3|use\s+carbon|use\s+argon|neon\s+mode)\b",
    re.IGNORECASE,
)


def extract_mentioned_project_files(
    user_text: str,
    project_filenames: Optional[List[str]] = None,
) -> List[str]:
    """Returns project filenames referenced by exact basename, stem, or distinctive stem token."""
    low = str(user_text or "").lower()
    if not low or not project_filenames:
        return []
    matched: List[str] = []
    seen = set()
    for fn in project_filenames:
        raw_fn = str(fn or "").strip()
        base = os.path.basename(raw_fn).lower()
        if not base or base in seen:
            continue
        stem = base.rsplit(".", 1)[0] if "." in base else base
        hit = base in low or (len(stem) >= 4 and stem in low)
        if not hit:
            for tok in re.split(r"[^a-z0-9]+", stem):
                if len(tok) >= 4 and tok not in _FILENAME_STOP_TOKENS:
                    if re.search(rf"\b{re.escape(tok)}\b", low):
                        hit = True
                        break
        if hit:
            matched.append(raw_fn)
            seen.add(base)
    return matched


def should_enable_project_web_search(
    user_text: str,
    explicit_toggle: Optional[bool] = None,
) -> bool:
    """
    Projects default strictly to uploaded/project documents only.
    Web search is enabled when the user explicitly toggles Web Search ON or asks
    in their prompt to search online / check external hospitals, courses, or sources.
    """
    if explicit_toggle is True:
        return True
    return bool(_WEB_SEARCH_PATTERNS.search(str(user_text or "")))


def should_eager_load_project_docs(
    user_text: str,
    project_filenames: Optional[List[str]] = None,
) -> bool:
    """Returns True when the user asks to review/analyze project files or names one."""
    text = str(user_text or "")
    if _EAGER_DOC_PATTERNS.search(text):
        return True
    return bool(extract_mentioned_project_files(text, project_filenames))


def should_use_neon_directly(user_text: str, reasoning_mode: str = "auto") -> bool:
    """Returns True if the project mode or prompt explicitly selects Tier 3 Neon."""
    mode = str(reasoning_mode or "auto").strip().lower()
    if mode == "neon_high":
        return True
    return bool(_NEON_ESCALATION_PATTERNS.search(str(user_text or "")))


def detect_documents_hub_request(user_text: str) -> Tuple[bool, str]:
    """
    Detects whether the user asked to place a deliverable in Soleneth's Documents Hub
    (Dossiers, Docs/DOCX, PPTX, XLSX) vs. keeping it solely in the project folder.
    Returns `(save_to_documents_hub, target_format)`.
    """
    text = str(user_text or "")
    low = text.lower()

    explicit_hub = bool(re.search(
        r"("
        r"documents?\s+(?:section|tab|hub|directory)|"
        r"document\s+data\s+directory|"
        r"doc(?:s|x)?\s+section\s+(?:of|in)\s+(?:our\s+|the\s+)?documents?|"
        r"(?:put|save|place|export|add|remake|recreate|create)\b.{0,50}\b(?:in|into|to)\s+(?:our\s+|the\s+)?documents?\b|"
        r"[\\/]+documents?[\\/]+(?:docs|dossiers|pptx|xlsx|pdf)|"
        r"\b(?:in|into)\s+(?:our\s+|the\s+)?doc(?:s|x)?\b|"
        r"\(docs?\)"
        r")",
        low,
    ))

    if re.search(r"\b(pptx|powerpoint|slide\s*deck|presentation\s+slides?)\b", low):
        has_hub_intent = explicit_hub or bool(re.search(r"\b(create|build|generate|make|save|put)\b.*\b(pptx|powerpoint)\b", low))
        return has_hub_intent, "pptx"

    if re.search(r"\b(xlsx|excel|spreadsheet|workbook)\b", low):
        has_hub_intent = explicit_hub or bool(re.search(r"\b(create|build|generate|make|save|put)\b.*\b(xlsx|excel|spreadsheet)\b", low))
        return has_hub_intent, "xlsx"

    if re.search(r"\b(dossier|dossiers)\b", low):
        has_hub_intent = explicit_hub or bool(re.search(r"\b(create|build|generate|write|save|export|put)\b.*\bdossier\b", low))
        return has_hub_intent, "dossier"

    if explicit_hub or re.search(r"\b(docx|word\s+doc(?:ument)?|doc\s+file)\b", low):
        has_hub_intent = explicit_hub or bool(re.search(r"\b(create|build|generate|write|save|put)\b.*\b(docx|word\s+doc(?:ument)?|doc\s+file)\b", low))
        return has_hub_intent, "docx"

    return False, "md"


def _extract_response_text(response: Any) -> str:
    text_parts: List[str] = []
    candidates = getattr(response, "candidates", None) or []
    if candidates:
        content = getattr(candidates[0], "content", None)
        parts = getattr(content, "parts", None) or []
        for part in parts:
            t = getattr(part, "text", None)
            if isinstance(t, str) and t and not getattr(part, "thought", False):
                text_parts.append(t)
    if not text_parts:
        fallback = getattr(response, "text", None)
        if isinstance(fallback, str) and fallback:
            text_parts.append(fallback)
    return "".join(text_parts).strip()


def _extract_grounding_links(response: Any) -> List[Tuple[str, str]]:
    links: List[Tuple[str, str]] = []
    seen = set()
    try:
        cands = getattr(response, "candidates", None) or []
        if not cands:
            return links
        gm = getattr(cands[0], "grounding_metadata", None)
        for ch in (getattr(gm, "grounding_chunks", None) or []):
            web = getattr(ch, "web", None)
            if not web:
                continue
            uri = str(getattr(web, "uri", "") or "").strip()
            title = str(getattr(web, "title", "") or uri).strip()
            if uri and uri not in seen:
                seen.add(uri)
                links.append((title, uri))
    except Exception:
        pass
    return links


class ProjectReasoningRunner:
    """
    Runs a dedicated multi-turn reasoning & tool-use loop for the Projects workspace
    on Gemini Helium (Medium/High) or Gemini Neon (High).
    """

    def __init__(
        self,
        *,
        client_getter: Any,
        config_getter: Any,
        project_service: Any,
        dispatcher: Any,
        session_mgr: Any,
        notify_fn: Any,
        max_iterations: Optional[int] = None,
    ):
        self._client_getter = client_getter
        self._config_getter = config_getter
        self.project_service = project_service
        self.dispatcher = dispatcher
        self.session_mgr = session_mgr
        self.notify = notify_fn
        self._explicit_max_iterations: Optional[int] = (
            normalize_project_max_steps(max_iterations) if max_iterations is not None else None
        )
        self.max_iterations: int = (
            self._explicit_max_iterations if self._explicit_max_iterations is not None else DEFAULT_PROJECT_MAX_STEPS
        )

    def _resolve_model_and_level(
        self,
        user_text: str,
        project_id: str,
        reasoning_mode_override: Optional[str] = None,
    ) -> Tuple[str, str, str]:
        cfg = self._config_getter() if callable(self._config_getter) else {}
        mode = str(
            reasoning_mode_override
            or (self.project_service.get_reasoning_mode(project_id) if hasattr(self.project_service, "get_reasoning_mode") else "auto")
            or "auto"
        ).strip().lower()

        if should_use_neon_directly(user_text, mode):
            base_model, lvl, _ = resolve_tier_model(cfg, tier=3)
            eff_lvl = "high" if lvl not in ("high", "xhigh") else lvl
            return base_model, eff_lvl, format_model_display_name(base_model)

        base_model, _, _ = resolve_tier_model(cfg, tier=2)
        if mode == "helium_high":
            return base_model, "high", format_model_display_name(base_model)
        # Default ("auto" or "helium_medium"): Helium Medium
        return base_model, "medium", format_model_display_name(base_model)

    def _collect_tool_declarations(self) -> List[Dict[str, Any]]:
        from tools.dispatcher import get_all_tool_declarations

        all_decls = (
            self.dispatcher.get_all_tool_declarations()
            if hasattr(self.dispatcher, "get_all_tool_declarations")
            else get_all_tool_declarations()
        )
        cfg = self._config_getter() if callable(self._config_getter) else {}
        api_cfg = cfg.get("api", {}) if isinstance(cfg, dict) else {}
        chat_images_enabled = bool(
            cfg.get("chat_images_enabled", api_cfg.get("chat_images_enabled", False))
        ) if isinstance(cfg, dict) else False
        selected: List[Dict[str, Any]] = []
        seen = set()
        for decl in all_decls:
            name = decl.get("name")
            if name == "generate_explanatory_image" and not chat_images_enabled:
                continue
            if name in PROJECT_AGENT_ALLOWED_TOOLS and name not in seen:
                selected.append(decl)
                seen.add(name)
        return selected

    def _build_project_agent_instruction(
        self,
        *,
        project_id: str,
        allow_web_search: bool,
        reasoning_mode: str,
        save_to_hub: bool,
        target_format: str,
    ) -> str:
        ws_prompt = self.project_service.build_project_system_prompt(project_id)
        web_rule = (
            "- **WEB SEARCH ENABLED FOR THIS TURN:** You have live Google Search enabled. Perform thorough real-world web searches "
            "to find specific programs, providers, pricing, peer hospital policies, accreditation details, and cite verified URLs."
            if allow_web_search
            else "- **DOCS-ONLY MODE (WEB SEARCH OFF):** Answer strictly from the uploaded project documents and project files. "
                 "Do NOT speculate or invent external hospital policies or course pricing from memory; if external research is needed, "
                 "state clearly what is in the project documents and offer to search the web if the user requests it."
        )
        deliverable_rule = (
            f"- **DELIVERABLE PLACEMENT (REQUESTED IN DOCUMENTS HUB -> {target_format.upper()}):** "
            f"The user asked to place a deliverable into Soleneth's Documents section ({target_format.upper()}). "
            f"You MUST save it using `create_project_deliverable(..., format='{target_format}', save_to_documents_hub=True, project_id='{project_id}')` "
            f"(or `delegate_heavy_task(..., project_id='{project_id}', output_format='{target_format}', save_to_documents_hub=True, paste_to_active_doc=False)`), "
            f"so it is created in BOTH Documents/{target_format.upper()} AND this project's file list."
            if save_to_hub
            else f"- **DELIVERABLE PLACEMENT (PROJECT-ONLY DEFAULT):** Unless the user explicitly asks to place an output in Soleneth's "
                 f"Documents section (Dossiers, Docs/DOCX, PPTX, XLSX), save generated files ONLY into this project via "
                 f"`create_project_deliverable(..., save_to_documents_hub=False, project_id='{project_id}')` or `save_project_artifact(...)`."
        )
        ramp_rule = (
            "- **THINKING RAMP-UP TO NEON:** For comprehensive multi-page policy revisions, deep research dossiers, executive "
            "proposals, or complex multi-source synthesis, escalate drafting to Tier 3 Neon via "
            "`delegate_heavy_task(task_type='research_dossier', title=..., instructions=..., project_id=..., "
            f"use_google_search={str(allow_web_search)}, output_format='{target_format}', "
            f"save_to_documents_hub={str(save_to_hub)}, paste_to_active_doc=False)` AFTER you have reviewed the project files "
            "and gathered any needed web findings (or let Neon run grounded web research directly)."
            if reasoning_mode != "neon_high"
            else "- **NEON HIGH MODE ACTIVE:** Synthesize exhaustive, publication-grade, concrete recommendations grounded verbatim "
                 "in the project documents and verified web results, then save the deliverable with `create_project_deliverable`."
        )

        cfg = self._config_getter() if callable(self._config_getter) else {}
        api_cfg = cfg.get("api", {}) if isinstance(cfg, dict) else {}
        chat_images_enabled = bool(
            cfg.get("chat_images_enabled", api_cfg.get("chat_images_enabled", False))
        ) if isinstance(cfg, dict) else False
        img_rule = (
            "\n6. **INLINE EXPLANATORY IMAGES:** You have `generate_explanatory_image(prompt, caption, aspect_ratio)` enabled. "
            "Use it when the user asks for a diagram/illustration or when a clean conceptual visual clarifies the explanation.\n"
            if chat_images_enabled
            else ""
        )
        return (
            f"{ws_prompt}\n"
            f"### PROJECT WORKSPACE REASONING PROTOCOL:\n"
            f"1. **MANDATORY DOCUMENT GROUNDING:** Never guess or invent what is inside an uploaded project file. "
            f"Read the attached project file extracts carefully (and call `read_project_document` if a file was truncated or needs deeper inspection).\n"
            f"2. **TOKEN-EFFICIENT TARGETED EDITING:** For edits to existing HTML/code/text files, prefer "
            f"`search_project_file(filename, query)` -> `read_project_document(filename, start_line=..., end_line=...)` -> "
            f"`patch_project_file(filename, target, replacement)` instead of reading entire large files or running multi-step Python inspection scripts.\n"
            f"3. **NATIVE MULTIMODAL PDF & IMAGE READING:** Scanned PDFs, PDFs with handwritten edits, and project images "
            f"are attached natively as binary parts or returned by `read_project_document(filename, start_page=..., end_page=...)`. "
            f"Read them directly — NEVER delegate PDF reading to `delegate_moderate_task` or open files in Chrome to take screenshots.\n"
            f"4. **COPYRIGHT / RECITATION SAFETY:** When reformatting or adapting published source material (e.g., printed recipes, "
            f"articles, forms) with user edits, write clean, natural original wording for instructions and prose while preserving exact "
            f"measurements, ingredients, factual details, and every user edit — do NOT ask tools for verbatim copying of published prose.\n"
            f"5. **EXTERNAL RESEARCH POLICY:**\n{web_rule}\n"
            f"6. **DELIVERABLE CREATION & PLACEMENT:**\n{deliverable_rule}\n"
            f"7. **REASONING ESCALATION:**\n{ramp_rule}\n"
            f"8. **HONESTY & PRECISION:** Cite exact section names, thresholds, and committee roles from the uploaded document(s), "
            f"give concrete named programs/policies when web search is enabled, and tell the user the exact filename(s) and location(s) saved.\n"
            f"{img_rule}"
        )

    def _build_conversation_contents(
        self,
        *,
        project_id: str,
        user_text: str,
        eager_docs: bool,
        project_filenames: Optional[List[str]] = None,
    ) -> Tuple[List[Any], Dict[str, Any]]:
        contents: List[Any] = []
        raw_hist = list(getattr(self.session_mgr, "history", []) or [])
        hist_turns: List[Any] = []
        for turn in raw_hist[-16:]:
            if not isinstance(turn, dict):
                continue
            role = "model" if turn.get("role") == "model" else "user"
            parts = turn.get("parts") or []
            texts = [str(p.get("text") or "") for p in parts if isinstance(p, dict) and p.get("text")]
            joined = "\n".join(texts).strip()
            if joined:
                hist_turns.append(types.Content(role=role, parts=[types.Part.from_text(text=joined)]))

        doc_bundle: Dict[str, Any] = {
            "text": "",
            "included_files": [],
            "truncated_files": [],
            "total_tokens": 0,
            "mode": "manifest_only",
        }
        mm_parts: List[Any] = []

        if eager_docs:
            filenames = list(project_filenames or [])
            if not filenames and hasattr(self.project_service, "list_files"):
                filenames = [
                    str(f.get("filename") or "")
                    for f in (self.project_service.list_files(project_id) or [])
                    if f.get("filename")
                ]

            mentioned = extract_mentioned_project_files(user_text, filenames)
            is_broad_review = bool(_BROAD_PROJECT_REVIEW_RE.search(user_text))
            all_files_req = bool(_ALL_FILES_RE.search(user_text))
            code_cap = None if is_broad_review else 24000

            if hasattr(self.project_service, "collect_project_documents_context"):
                if mentioned and not all_files_req:
                    doc_bundle = dict(
                        self.project_service.collect_project_documents_context(
                            project_id,
                            max_tokens=30000,
                            target_filenames=mentioned,
                            only_target_filenames=True,
                            max_single_code_file_chars=code_cap,
                        )
                    )
                    doc_bundle["mode"] = "targeted"
                else:
                    doc_bundle = dict(
                        self.project_service.collect_project_documents_context(
                            project_id,
                            max_tokens=60000,
                            max_single_code_file_chars=code_cap,
                        )
                    )
                    doc_bundle["mode"] = "full"

            mm_exts = {".pdf", ".png", ".jpg", ".jpeg", ".webp", ".gif"}
            mentioned_mm = [f for f in mentioned if os.path.splitext(f)[1].lower() in mm_exts]
            all_are_mm = bool(filenames) and all(os.path.splitext(f)[1].lower() in mm_exts for f in filenames)
            wants_mm = bool(mentioned_mm) or bool(_MULTIMODAL_INTENT_RE.search(user_text)) or all_are_mm

            if wants_mm and hasattr(self.project_service, "collect_project_multimodal_files"):
                try:
                    mm_kwargs: Dict[str, Any] = {}
                    if mentioned_mm and not all_files_req and not bool(_MULTIMODAL_INTENT_RE.search(user_text)):
                        mm_kwargs["target_filenames"] = mentioned_mm
                        mm_kwargs["only_target_filenames"] = True
                    mm_files = self.project_service.collect_project_multimodal_files(project_id, **mm_kwargs)
                    for mm in mm_files:
                        fp = mm.get("file_path") or ""
                        mime = mm.get("mime_type") or ""
                        if not fp or not mime or not os.path.isfile(fp):
                            continue
                        try:
                            with open(fp, "rb") as fh:
                                raw_bytes = fh.read()
                            if raw_bytes:
                                mm_parts.append(types.Part.from_bytes(data=raw_bytes, mime_type=mime))
                        except Exception as mm_read_err:
                            logger.warning("[PROJECT_AGENT] Could not read multimodal file '%s': %s", fp, mm_read_err)
                except Exception as mm_err:
                    logger.warning("[PROJECT_AGENT] Multimodal collection failed for project '%s': %s", project_id, mm_err)

        doc_ctx = (doc_bundle.get("text") or "").strip()
        if doc_ctx or mm_parts:
            ctx_prefix = (
                f"[ATTACHED PROJECT DOCUMENTS CONTEXT — READ VERBATIM]\n"
                f"{doc_ctx}\n"
                f"[END ATTACHED PROJECT DOCUMENTS CONTEXT]"
                if doc_ctx
                else "[ATTACHED PROJECT MULTIMODAL FILES]"
            )
            if hist_turns:
                # Prefix-cache friendly: keep stable document context BEFORE rolling conversation history
                contents.append(types.Content(
                    role="user",
                    parts=[types.Part.from_text(text=ctx_prefix)] + mm_parts,
                ))
                contents.append(types.Content(
                    role="model",
                    parts=[types.Part.from_text(text="Acknowledged. I have the attached project documents in context.")],
                ))
                contents.extend(hist_turns)
                contents.append(types.Content(
                    role="user",
                    parts=[types.Part.from_text(text=user_text.strip())],
                ))
            else:
                turn_payload = f"{ctx_prefix}\n\nUSER REQUEST:\n{user_text.strip()}"
                contents.append(types.Content(
                    role="user",
                    parts=[types.Part.from_text(text=turn_payload)] + mm_parts,
                ))
        else:
            contents.extend(hist_turns)
            contents.append(types.Content(
                role="user",
                parts=[types.Part.from_text(text=user_text.strip())],
            ))
        return contents, doc_bundle

    async def run_turn(
        self,
        *,
        project_id: str,
        user_text: str,
        display_text: Optional[str] = None,
        web_search_override: Optional[bool] = None,
        reasoning_mode_override: Optional[str] = None,
        max_steps_override: Optional[int] = None,
    ) -> Dict[str, Any]:
        clean_text = (user_text or "").strip()
        if not clean_text:
            return {"status": "error", "message": "Empty project message."}

        if max_steps_override is not None:
            eff_max_steps = normalize_project_max_steps(max_steps_override)
        elif self._explicit_max_iterations is not None:
            eff_max_steps = self._explicit_max_iterations
        elif hasattr(self.project_service, "get_max_steps"):
            eff_max_steps = normalize_project_max_steps(self.project_service.get_max_steps(project_id))
        else:
            eff_max_steps = self.max_iterations

        client = self._client_getter() if callable(self._client_getter) else None
        if client is None and hasattr(self.dispatcher, "_get_or_init_genai_client"):
            client = self.dispatcher._get_or_init_genai_client()
        if client is None:
            err_msg = "GenAI API client is not configured or initialized."
            self.notify("chat_event", {
                "type": "error",
                "content": err_msg,
                "workspace_type": "project",
                "context_id": project_id,
            })
            return {"status": "error", "message": err_msg}

        eff_mode = str(
            reasoning_mode_override
            or (self.project_service.get_reasoning_mode(project_id) if hasattr(self.project_service, "get_reasoning_mode") else "auto")
            or "auto"
        ).strip().lower()
        model_id, thinking_lvl, model_label = self._resolve_model_and_level(
            clean_text, project_id, reasoning_mode_override=eff_mode
        )
        allow_web = should_enable_project_web_search(clean_text, explicit_toggle=web_search_override)
        files = self.project_service.list_files(project_id) if hasattr(self.project_service, "list_files") else []
        filenames = [f.get("filename") for f in files if f.get("filename")]
        eager_docs = should_eager_load_project_docs(clean_text, filenames)
        save_to_hub, target_format = detect_documents_hub_request(clean_text)

        sys_inst = self._build_project_agent_instruction(
            project_id=project_id,
            allow_web_search=allow_web,
            reasoning_mode=eff_mode,
            save_to_hub=save_to_hub,
            target_format=target_format,
        )
        contents, doc_bundle = self._build_conversation_contents(
            project_id=project_id,
            user_text=clean_text,
            eager_docs=eager_docs,
            project_filenames=filenames,
        )
        doc_mode = str(doc_bundle.get("mode") or ("full" if eager_docs else "manifest_only"))
        inc_cnt = len(doc_bundle.get("included_files") or [])
        if doc_mode == "targeted":
            docs_badge = f"Targeted ({inc_cnt})"
        elif doc_mode == "full":
            docs_badge = "Full"
        else:
            docs_badge = "Manifest only"
        self.notify("status", {
            "state": "thinking",
            "action": f"🧠 {model_label} ({thinking_lvl}): Analyzing project...",
            "message": f"Project Agent ({model_id}, thinking={thinking_lvl}, web_search={'ON' if allow_web else 'OFF'})",
        })
        self.notify("chat_event", {
            "type": "tool",
            "name": f"{model_label} ({thinking_lvl.upper()})",
            "content": (
                f"🧠 [PROJECT AGENT] Model: {model_label} ({thinking_lvl}) | "
                f"Docs attached: {docs_badge} | "
                f"Web Search: {'ON' if allow_web else 'OFF'} | "
                f"Max Steps: {eff_max_steps}"
            ),
            "workspace_type": "project",
            "context_id": project_id,
        })

        tool_decls = self._collect_tool_declarations()
        tools_list: List[Any] = []
        if allow_web:
            tools_list.append(types.Tool(google_search=types.GoogleSearch()))
        if tool_decls:
            tools_list.append(types.Tool(function_declarations=tool_decls))

        cfg_kwargs: Dict[str, Any] = {
            "system_instruction": sys_inst,
            "thinking_config": build_thinking_config(model_id, thinking_level=thinking_lvl),
            "temperature": 0.35,
            "automatic_function_calling": types.AutomaticFunctionCallingConfig(disable=True),
        }
        if tools_list:
            cfg_kwargs["tools"] = tools_list
        if allow_web:
            try:
                cfg_kwargs["tool_config"] = types.ToolConfig(include_server_side_tool_invocations=True)
            except Exception:
                pass

        loop = asyncio.get_running_loop()
        final_answer = ""
        grounding_links: List[Tuple[str, str]] = []
        used_neon = "neon" in model_id.lower()
        used_tools: List[str] = []
        step_actions: List[str] = []
        modified_files: List[str] = []
        steps_used = 0
        recitation_retries = 0
        last_finish_reason = ""
        last_tool_error = ""
        hit_max_iterations = False

        for step in range(1, eff_max_steps + 1):
            steps_used = step
            gen_config = types.GenerateContentConfig(**cfg_kwargs)

            def _call_model(s: int = step, cfg_obj: types.GenerateContentConfig = gen_config):
                with api_feature_context("dossier_creation", "project_reasoning_turn", loop_step=s):
                    return client.models.generate_content(
                        model=model_id,
                        contents=list(contents),
                        config=cfg_obj,
                    )

            try:
                response = await loop.run_in_executor(None, _call_model)
            except Exception as api_err:
                # Fallback if endpoint rejects combined GoogleSearch + function_declarations
                if allow_web and tool_decls and len(tools_list) > 1:
                    logger.warning("[PROJECT_AGENT] Retrying step without inline GoogleSearch tool_config: %s", api_err)
                    cfg_kwargs.pop("tool_config", None)
                    cfg_kwargs["tools"] = [types.Tool(function_declarations=tool_decls)]
                    gen_config_fb = types.GenerateContentConfig(**cfg_kwargs)
                    response = await loop.run_in_executor(
                        None,
                        lambda: _call_model(step, gen_config_fb),
                    )
                else:
                    raise

            grounding_links.extend(_extract_grounding_links(response))
            candidates = getattr(response, "candidates", None) or []
            appended_candidate = False
            if candidates and getattr(candidates[0], "content", None):
                contents.append(candidates[0].content)
                appended_candidate = True

            fn_calls = getattr(response, "function_calls", None) or []
            if not fn_calls:
                final_answer = _extract_response_text(response)
                finish_reason = (
                    str(getattr(candidates[0], "finish_reason", "") or "")
                    if candidates else "NO_CANDIDATES"
                )
                if (
                    not final_answer
                    and "RECITATION" in finish_reason.upper()
                    and recitation_retries < 1
                    and step < eff_max_steps
                ):
                    logger.warning(
                        "[PROJECT_AGENT] Model response blocked by %s on step %d; retrying with paraphrase guidance.",
                        finish_reason,
                        step,
                    )
                    if appended_candidate:
                        contents.pop()
                    contents.append(types.Content(
                        role="user",
                        parts=[types.Part.from_text(text=(
                            "[SYSTEM NOTICE: Your previous response was blocked by Gemini's recitation/copyright filter "
                            "(FinishReason.RECITATION). Do NOT reproduce published prose verbatim. Rewrite/paraphrase all "
                            "instructions and narrative text in clean, natural original wording while preserving every exact "
                            "measurement, ingredient, factual detail, and user/handwritten edit. Still create any requested "
                            "deliverable tool call now.]"
                        ))],
                    ))
                    recitation_retries += 1
                    continue
                last_finish_reason = finish_reason
                break

            tool_parts: List[Any] = []
            for fc in fn_calls:
                fn_name = str(getattr(fc, "name", "") or "").strip()
                if fn_name and fn_name not in used_tools:
                    used_tools.append(fn_name)
                raw_args = getattr(fc, "args", None)
                fn_args = dict(raw_args) if isinstance(raw_args, dict) else (dict(raw_args) if raw_args else {})

                # Inject active project context into project/heavy calls when omitted
                if fn_name in (
                    "query_project_knowledge_base",
                    "read_project_document",
                    "search_project_file",
                    "patch_project_file",
                    "save_project_artifact",
                    "create_project_deliverable",
                    "import_project_url",
                    "delegate_heavy_task",
                ):
                    fn_args.setdefault("project_id", project_id)
                if fn_name == "delegate_heavy_task":
                    used_neon = True
                    fn_args.setdefault("use_google_search", allow_web)
                    fn_args.setdefault("paste_to_active_doc", False)
                    if save_to_hub:
                        fn_args.setdefault("save_to_documents_hub", True)
                        fn_args.setdefault("output_format", target_format if target_format in ("docx", "dossier", "md") else "dossier")
                elif fn_name == "create_project_deliverable" and save_to_hub:
                    fn_args.setdefault("save_to_documents_hub", True)
                    if "format" not in fn_args and target_format in ("docx", "dossier", "pptx", "xlsx"):
                        fn_args["format"] = target_format

                self.notify("status", {
                    "state": "executing",
                    "action": f"⚙️ {fn_name.replace('_', ' ').title()}...",
                    "message": f"Project Agent executing {fn_name}...",
                })
                raw_res = await self.dispatcher.dispatch(fn_name, fn_args)
                res_dict = dict(raw_res) if isinstance(raw_res, dict) else {"result": raw_res}
                binary_parts = res_dict.pop("_binary_parts", None)
                jpeg_bytes = res_dict.pop("_jpeg_bytes", None)
                status_tag = str(res_dict.get("status") or "ok")
                hint = str(
                    fn_args.get("filename")
                    or fn_args.get("file_path")
                    or fn_args.get("url")
                    or fn_args.get("query")
                    or ""
                ).strip()
                if len(hint) > 60:
                    hint = hint[:57] + "..."
                step_actions.append(
                    f"Step {step}: {fn_name}({hint}) -> {status_tag}" if hint else f"Step {step}: {fn_name}() -> {status_tag}"
                )
                if (
                    fn_name in ("patch_project_file", "save_project_artifact", "create_project_deliverable", "import_project_url")
                    and status_tag == "success"
                ):
                    saved_dict = res_dict.get("saved") if isinstance(res_dict.get("saved"), dict) else {}
                    meta_dict = res_dict.get("metadata") if isinstance(res_dict.get("metadata"), dict) else {}
                    saved_fn = str(
                        fn_args.get("filename")
                        or saved_dict.get("filename")
                        or meta_dict.get("filename")
                        or res_dict.get("filename")
                        or ""
                    ).strip()
                    if saved_fn and saved_fn not in modified_files:
                        modified_files.append(saved_fn)
                if res_dict.get("status") in ("error", "blocked"):
                    last_tool_error = str(
                        res_dict.get("message") or res_dict.get("error") or f"{fn_name} returned {res_dict.get('status')}"
                    )

                tool_parts.append(types.Part.from_function_response(name=fn_name, response=res_dict))
                for bp in (binary_parts or []):
                    if isinstance(bp, dict) and bp.get("data") and bp.get("mime_type"):
                        tool_parts.append(types.Part.from_bytes(data=bp["data"], mime_type=bp["mime_type"]))
                if jpeg_bytes:
                    tool_parts.append(types.Part.from_bytes(data=jpeg_bytes, mime_type="image/jpeg"))

            if step == eff_max_steps - 2 and eff_max_steps >= 5:
                tool_parts.append(types.Part.from_text(text=(
                    f"[PROJECT AGENT BUDGET NOTICE] Only 2 steps remain out of {eff_max_steps}. "
                    "Immediately create any requested deliverable and provide your final summary now."
                )))

            contents.append(types.Content(role="user", parts=tool_parts))
        else:
            hit_max_iterations = True

        if not final_answer:
            if hit_max_iterations:
                checkpoint_text = ""
                try:
                    wrapup_cfg_kwargs = {
                        k: v for k, v in cfg_kwargs.items()
                        if k not in ("tools", "tool_config")
                    }
                    wrapup_contents = list(contents)
                    wrapup_contents.append(types.Content(
                        role="user",
                        parts=[types.Part.from_text(text=(
                            f"[SYSTEM CHECKPOINT — STEP LIMIT {eff_max_steps}/{eff_max_steps} REACHED]\n"
                            "You have reached the maximum step limit for this turn and tools are now disabled. "
                            "Do NOT attempt to call any tools. Write a concise, factual progress checkpoint so the user can resume seamlessly:\n"
                            "### Completed So Far\n"
                            "- Exact edits/files already saved on disk or findings gathered.\n"
                            "### Remaining Work\n"
                            "- What still needs to be completed.\n"
                            "### Exact Next Step\n"
                            "- The single concrete action to perform first when resumed."
                        ))],
                    ))
                    wrapup_cfg = types.GenerateContentConfig(**wrapup_cfg_kwargs)

                    def _call_wrapup(cfg_obj: types.GenerateContentConfig = wrapup_cfg):
                        with api_feature_context("dossier_creation", "project_checkpoint_wrapup", loop_step=eff_max_steps + 1):
                            return client.models.generate_content(
                                model=model_id,
                                contents=wrapup_contents,
                                config=cfg_obj,
                            )

                    wrapup_resp = await loop.run_in_executor(None, _call_wrapup)
                    checkpoint_text = _extract_response_text(wrapup_resp)
                except Exception as wrap_err:
                    logger.warning("[PROJECT_AGENT] Checkpoint wrap-up failed: %s", wrap_err)

                fallback_lines: List[str] = []
                if modified_files:
                    fallback_lines.append(f"- **Files updated on disk:** {', '.join(modified_files)}")
                if step_actions:
                    fallback_lines.append("- **Recent actions:**")
                    for act in step_actions[-6:]:
                        fallback_lines.append(f"  - {act}")
                fallback_summary = ("### Progress Summary\n" + "\n".join(fallback_lines)) if fallback_lines else ""

                err_detail = f" Last tool error: {last_tool_error}" if last_tool_error else ""
                header = (
                    f"Project reasoning reached its maximum step limit ({eff_max_steps}/{eff_max_steps}) "
                    f"before finishing.{err_detail}"
                )
                summary_block = checkpoint_text or fallback_summary
                if summary_block:
                    final_answer = (
                        f"{header}\n\n"
                        f"{summary_block}\n\n"
                        "Click **Continue** below to resume from this checkpoint with a fresh step budget."
                    )
                else:
                    final_answer = (
                        f"{header} Please check project files or retry with a more specific step."
                    )
            elif "RECITATION" in last_finish_reason.upper():
                final_answer = (
                    "The model response was blocked by Gemini's recitation/copyright filter (FinishReason.RECITATION) "
                    "while reproducing published text verbatim. Try asking Soleneth to paraphrase or rewrite the "
                    "instructions in your own wording while keeping all measurements and edits."
                )
            elif last_finish_reason and last_finish_reason not in ("STOP", "FinishReason.STOP"):
                final_answer = (
                    f"Project reasoning stopped before producing a final summary "
                    f"(finish_reason={last_finish_reason}). Check the project files list for generated deliverables."
                )
            else:
                final_answer = (
                    "Project reasoning completed, but the model returned an empty final summary. "
                    "Check the project files list for generated deliverables."
                )

        if grounding_links and "http" not in final_answer:
            seen_u = set()
            src_lines = []
            for ttl, uri in grounding_links:
                if uri not in seen_u:
                    seen_u.add(uri)
                    src_lines.append(f"- [{ttl}]({uri})")
            if src_lines:
                final_answer = final_answer.rstrip() + "\n\n**Sources:**\n" + "\n".join(src_lines[:10])

        if self.session_mgr is not None:
            try:
                self.session_mgr.append_turn("user", (display_text or clean_text).strip())
                self.session_mgr.append_turn("model", final_answer)
            except Exception as sess_err:
                logger.warning("[PROJECT_AGENT] Failed persisting project turn: %s", sess_err)

        try:
            from core.manifest_indexer import append_project_chat_turn
            proj_meta = (self.project_service.data.get("projects") or {}).get(project_id, {}) if getattr(self, "project_service", None) else {}
            proj_name = str(proj_meta.get("name") or project_id).strip()
            append_project_chat_turn(
                project_id=project_id,
                display_name=proj_name,
                user_text=(display_text or clean_text).strip(),
                assistant_text=final_answer,
                tools_used=used_tools,
            )
        except Exception as mirror_err:
            logger.debug("[PROJECT_AGENT] Failed mirroring project turn to Stored Chats: %s", mirror_err)

        agent_tag = "Soleneth · Neon" if used_neon else f"Soleneth · {model_label}"
        self.notify("chat_event", {
            "type": "assistant",
            "agent_name": agent_tag,
            "content": final_answer,
            "workspace_type": "project",
            "context_id": project_id,
            "hit_max_iterations": hit_max_iterations,
            "max_steps": eff_max_steps,
        })
        self.notify("status", {
            "state": "standby",
            "action": "Ready",
            "message": "Project response ready.",
        })
        return {
            "status": "success",
            "model": model_id,
            "thinking_level": thinking_lvl,
            "web_search": allow_web,
            "answer": final_answer,
            "hit_max_iterations": hit_max_iterations,
            "max_steps": eff_max_steps,
            "steps_used": steps_used,
        }
