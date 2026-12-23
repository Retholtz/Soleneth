"""
tools/project_tools.py - Agent Tools for Workspace Knowledge Retrieval
Allows Soleneth to read files, ingest URLs, save research artifacts, and query NotebookLM.
"""
import os
from typing import Dict, Any, Optional
from core.project_service import ProjectService
from core.notebooklm_service import NotebookLMService


def register_project_tools(dispatcher, project_service: ProjectService, notebook_service: NotebookLMService):

    def _get_target_project(explicit_id: Optional[str] = None) -> Optional[str]:
        return explicit_id or project_service.data.get("active_project")

    # 1. Query Project Knowledge (Hybrid: NotebookLM RAG + Local Fallback)
    async def query_project_knowledge_base(query: str, project_id: Optional[str] = None) -> Dict[str, Any]:
        """
        Queries the current project's knowledge base and document repository.
        Uses NotebookLM semantic chunk retrieval if linked, otherwise inspects local documents.
        """
        pid = _get_target_project(project_id)
        if not pid or pid not in project_service.data["projects"]:
            return {"status": "error", "message": "No active project selected."}

        p_data = project_service.data["projects"][pid]
        nb_cfg = p_data.get("notebooklm", {})

        # Route A: Query Cloud NotebookLM RAG
        if nb_cfg.get("sync_enabled") and nb_cfg.get("notebook_id") and notebook_service.is_configured():
            chunks = await notebook_service.retrieve_relevant_chunks(nb_cfg["notebook_id"], query, top_k=4)
            if chunks:
                formatted_passages = []
                for c in chunks:
                    source_title = c.get("sourceDisplayName", "Document")
                    text = c.get("text", "")
                    formatted_passages.append(f"[{source_title}]: {text}")
                return {
                    "status": "success",
                    "mode": "notebooklm_rag",
                    "project_id": pid,
                    "results": formatted_passages
                }

        # Route B: Local Document List
        files = project_service.list_files(pid)
        return {
            "status": "success",
            "mode": "local_manifest",
            "project_id": pid,
            "message": f"NotebookLM unlinked. Project contains {len(files)} files.",
            "available_files": [f["filename"] for f in files]
        }

    def _notify_safe(event_type: str, payload: Dict[str, Any]) -> None:
        notify_fn = getattr(dispatcher, "notify", None)
        if callable(notify_fn):
            try:
                notify_fn(event_type, payload)
            except Exception:
                pass

    # 2. Read Local Document
    async def read_project_document(
        filename: str,
        project_id: Optional[str] = None,
        start_char: int = 0,
        max_chars: int = 80000,
        start_page: Optional[int] = None,
        end_page: Optional[int] = None,
        start_line: Optional[int] = None,
        end_line: Optional[int] = None,
    ) -> Dict[str, Any]:
        """Reads text (char or line range) of a project file, attaching PDF/image binaries natively for multimodal reading."""
        pid = _get_target_project(project_id)
        if not pid:
            return {"status": "error", "message": "No active project selected."}

        try:
            target = project_service.resolve_project_file_path(pid, filename)
        except PermissionError:
            return {"status": "error", "message": f"Access denied: invalid filename '{filename}'."}

        if not os.path.exists(target):
            return {"status": "error", "message": f"File '{filename}' does not exist in project '{pid}'."}

        try:
            full_content = project_service.extract_file_text(target) or ""
            total_chars = len(full_content)
            if start_line is not None or end_line is not None:
                all_lines = full_content.splitlines()
                total_lines = len(all_lines)
                sl = max(1, int(start_line or 1))
                el = min(total_lines, int(end_line if end_line is not None else min(total_lines, sl + 199)))
                if total_lines == 0 or sl > total_lines:
                    sliced = ""
                    el = max(sl, 0)
                else:
                    sliced = "\n".join(f"{i}: {all_lines[i - 1]}" for i in range(sl, max(sl, el) + 1))
                res: Dict[str, Any] = {
                    "status": "success",
                    "filename": filename,
                    "content": sliced,
                    "total_chars": total_chars,
                    "total_lines": total_lines,
                    "start_line": sl,
                    "end_line": el,
                    "truncated": el < total_lines,
                }
            else:
                start = max(0, int(start_char or 0))
                limit = max(1000, int(max_chars or 80000))
                sliced = full_content[start:start + limit]
                truncated = (start + len(sliced)) < total_chars
                res = {
                    "status": "success",
                    "filename": filename,
                    "content": sliced,
                    "total_chars": total_chars,
                    "start_char": start,
                    "truncated": truncated,
                }

            ext = os.path.splitext(filename)[1].lower()
            max_inline_bytes = 18 * 1024 * 1024
            if ext == ".pdf":
                pmeta = project_service.inspect_pdf_metadata(target)
                res["page_count"] = int(pmeta.get("page_count") or 0)
                res["is_scanned"] = bool(pmeta.get("is_scanned"))
                if (
                    start_page is not None
                    or end_page is not None
                    or pmeta.get("is_scanned")
                    or int(pmeta.get("size_bytes") or 0) <= 15 * 1024 * 1024
                ):
                    pdf_bytes, sp, ep, total_pages = project_service.slice_pdf_pages_bytes(
                        target,
                        start_page=start_page,
                        end_page=end_page,
                    )
                    res["page_count"] = total_pages
                    if len(pdf_bytes) <= max_inline_bytes:
                        res["_binary_parts"] = [
                            {"mime_type": "application/pdf", "data": pdf_bytes, "filename": filename}
                        ]
                        res["multimodal_attached"] = True
                        res["pages_attached"] = f"{sp}-{ep}"
                    else:
                        res["multimodal_attached"] = False
                        res["hint"] = (
                            f"PDF slice ({len(pdf_bytes) // (1024 * 1024)} MB) exceeds the 18 MB inline limit. "
                            "Call read_project_document again with a narrower start_page/end_page range (e.g. 5-10 pages at a time)."
                        )
            elif ext in (".png", ".jpg", ".jpeg", ".webp", ".gif"):
                img_mime_map = {
                    ".png": "image/png",
                    ".jpg": "image/jpeg",
                    ".jpeg": "image/jpeg",
                    ".webp": "image/webp",
                    ".gif": "image/gif",
                }
                size_bytes = os.path.getsize(target)
                if size_bytes <= max_inline_bytes:
                    with open(target, "rb") as fh:
                        raw_bytes = fh.read()
                    res["_binary_parts"] = [
                        {"mime_type": img_mime_map[ext], "data": raw_bytes, "filename": filename}
                    ]
                    res["multimodal_attached"] = True
                else:
                    res["multimodal_attached"] = False
                    res["hint"] = "Image exceeds the 18 MB inline attachment limit."

            return res
        except Exception as e:
            return {"status": "error", "message": f"Failed reading file: {e}"}

    # 2b. Search Within a Project Text/Code File
    async def search_project_file(
        filename: str,
        query: str,
        project_id: Optional[str] = None,
        context_lines: int = 3,
        max_matches: int = 12,
        is_regex: bool = False,
        case_sensitive: bool = False,
    ) -> Dict[str, Any]:
        """Searches a single project file for matching lines with surrounding numbered context."""
        import re as _re

        pid = _get_target_project(project_id)
        if not pid:
            return {"status": "error", "message": "No active project selected."}

        try:
            target = project_service.resolve_project_file_path(pid, filename)
        except PermissionError:
            return {"status": "error", "message": f"Access denied: invalid filename '{filename}'."}

        if not os.path.isfile(target):
            return {"status": "error", "message": f"File '{filename}' does not exist in project '{pid}'."}

        clean_query = str(query or "")
        if not clean_query:
            return {"status": "error", "message": "Search query cannot be empty."}

        try:
            ext = os.path.splitext(target)[1].lower()
            if ext in (".pdf", ".docx", ".pptx", ".xlsx", ".xlsm"):
                text = project_service.extract_file_text(target) or ""
            else:
                with open(target, "r", encoding="utf-8", errors="replace") as fh:
                    text = fh.read()

            lines = text.splitlines()
            ctx = max(0, min(15, int(context_lines if context_lines is not None else 3)))
            limit = max(1, min(50, int(max_matches if max_matches is not None else 12)))

            matcher = None
            if is_regex:
                flags = 0 if case_sensitive else _re.IGNORECASE
                try:
                    matcher = _re.compile(clean_query, flags)
                except _re.error as rx_err:
                    return {"status": "error", "message": f"Invalid regex query: {rx_err}"}

            needle = clean_query if case_sensitive else clean_query.lower()
            matches = []
            total_matches = 0
            for idx, line in enumerate(lines, start=1):
                hit = bool(matcher.search(line)) if matcher is not None else (needle in (line if case_sensitive else line.lower()))
                if hit:
                    total_matches += 1
                    if len(matches) < limit:
                        s_idx = max(1, idx - ctx)
                        e_idx = min(len(lines), idx + ctx)
                        snippet = "\n".join(
                            f"{ln}: {lines[ln - 1]}" for ln in range(s_idx, e_idx + 1)
                        )
                        matches.append({"line": idx, "snippet": snippet})

            return {
                "status": "success",
                "filename": filename,
                "total_lines": len(lines),
                "match_count": total_matches,
                "truncated": total_matches > limit,
                "matches": matches,
            }
        except Exception as e:
            return {"status": "error", "message": f"Failed searching file: {e}"}

    # 2c. Targeted Exact-Match Patch for Project Text/Code Files
    async def patch_project_file(
        filename: str,
        target: str,
        replacement: str,
        project_id: Optional[str] = None,
        replace_all: bool = False,
    ) -> Dict[str, Any]:
        """Performs an atomic exact-string replacement inside a project text/code/HTML file."""
        pid = _get_target_project(project_id)
        if not pid:
            return {"status": "error", "message": "No active project selected."}

        try:
            target_path = project_service.resolve_project_file_path(pid, filename)
        except PermissionError:
            return {"status": "error", "message": f"Access denied: invalid filename '{filename}'."}

        if not os.path.isfile(target_path):
            return {"status": "error", "message": f"File '{filename}' does not exist in project '{pid}'."}

        binary_exts = {
            ".pdf", ".docx", ".pptx", ".xlsx", ".xlsm",
            ".png", ".jpg", ".jpeg", ".webp", ".gif", ".zip", ".exe", ".dll",
        }
        ext = os.path.splitext(target_path)[1].lower()
        if ext in binary_exts:
            return {"status": "error", "message": f"patch_project_file only supports text/code files (got '{ext}')."}

        if not target:
            return {"status": "error", "message": "Target text cannot be empty."}

        try:
            with open(target_path, "r", encoding="utf-8") as fh:
                original = fh.read()
        except Exception as e:
            return {"status": "error", "message": f"Failed reading file as UTF-8: {e}"}

        count = original.count(target)
        if count == 0:
            return {
                "status": "error",
                "message": (
                    f"Target text not found in '{filename}'. "
                    "Call search_project_file first to verify exact text."
                ),
            }
        if count > 1 and not replace_all:
            return {
                "status": "error",
                "message": (
                    f"Target text matched {count} times in '{filename}'. "
                    "Provide more surrounding lines to make target unique, or pass replace_all=True."
                ),
            }

        updated = original.replace(target, replacement) if replace_all else original.replace(target, replacement, 1)
        replacements = count if replace_all else 1
        encoded = updated.encode("utf-8")

        tmp_path = f"{target_path}.tmp"
        try:
            with open(tmp_path, "wb") as tf:
                tf.write(encoded)
            os.replace(tmp_path, target_path)
        except Exception as e:
            try:
                if os.path.exists(tmp_path):
                    os.remove(tmp_path)
            except OSError:
                pass
            return {"status": "error", "message": f"Failed writing patched file: {e}"}

        existing_meta = next(
            (m for m in project_service.list_files(pid) if str(m.get("filename") or "").lower() == os.path.basename(target_path).lower()),
            {},
        )
        project_service.add_file(
            project_id=pid,
            filename=os.path.basename(target_path),
            content_bytes=encoded,
            source_type=str(existing_meta.get("source_type") or "upload"),
            source_url=existing_meta.get("source_url"),
            documents_hub_category=existing_meta.get("documents_hub_category"),
            documents_hub_filename=existing_meta.get("documents_hub_filename"),
        )
        _notify_safe("project_update", {"project_id": pid})
        return {
            "status": "success",
            "filename": os.path.basename(target_path),
            "replacements": replacements,
            "total_lines": len(updated.splitlines()),
            "size_bytes": len(encoded),
        }

    # 3. Save Research / Code Artifact (Project Folder Only)
    async def save_project_artifact(filename: str, content: str, project_id: Optional[str] = None) -> Dict[str, Any]:
        """Saves an agent-generated markdown report, notes, or code file into the active project."""
        pid = _get_target_project(project_id)
        if not pid:
            return {"status": "error", "message": "No active project selected."}

        meta = project_service.add_file(
            project_id=pid,
            filename=filename,
            content_bytes=content.encode("utf-8"),
            source_type="agent_artifact"
        )

        # Sync to NotebookLM if active
        p_data = project_service.data["projects"].get(pid, {})
        nb_cfg = p_data.get("notebooklm", {})
        if nb_cfg.get("sync_enabled") and nb_cfg.get("notebook_id"):
            await notebook_service.batch_create_sources(
                nb_cfg["notebook_id"],
                [{"displayName": filename, "textContent": content}]
            )

        _notify_safe("project_update", {"project_id": pid})
        return {"status": "success", "saved": meta}

    # 4. Create Project Deliverable (Project-Only or Dual-Save to Documents Hub + Project)
    async def create_project_deliverable(
        title: str,
        content_markdown: str = "",
        format: str = "md",
        save_to_documents_hub: bool = False,
        category: str = "general",
        source_file_path: Optional[str] = None,
        project_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Creates a formatted project deliverable (.md, dossier, .docx, .pptx, or .xlsx).
        - If save_to_documents_hub=True: saves into Soleneth's Documents Hub (`data/{dossiers,docx,pptx,xlsx}/`)
          AND mirrors a copy into `data/projects/<pid>/files/`.
        - If save_to_documents_hub=False: saves ONLY into `data/projects/<pid>/files/`.
        """
        import re
        import shutil
        from core.document_viewer import get_category_dir, normalize_category

        pid = _get_target_project(project_id)
        if not pid or pid not in project_service.data.get("projects", {}):
            return {"status": "error", "message": "No active project selected."}

        fmt = str(format or "md").strip().lower()
        if fmt in ("doc", "docs", "word"):
            fmt = "docx"
        elif fmt in ("markdown",):
            fmt = "md"
        elif fmt in ("dossiers",):
            fmt = "dossier"
        elif fmt in ("ppt", "slides", "presentation"):
            fmt = "pptx"
        elif fmt in ("xls", "excel", "sheets", "spreadsheet"):
            fmt = "xlsx"

        clean_title = str(title or "Deliverable").strip() or "Deliverable"
        safe_stem = re.sub(r'[<>:"/\\|?*\x00-\x1f\s]+', "_", clean_title).strip("._")[:64] or "Deliverable"

        if fmt in ("md", "dossier"):
            body = str(content_markdown or "").strip()
            if not body:
                return {"status": "error", "message": "content_markdown is required for markdown/dossier deliverables."}

            if save_to_documents_hub:
                from tools.dossier_exporter import export_research_dossier
                d_res = export_research_dossier(
                    title=clean_title,
                    content_markdown=body,
                    category=category or "general",
                    open_immediately=False,
                )
                if d_res.get("status") != "success":
                    return d_res
                hub_fp = d_res["file_path"]
                hub_fn = d_res.get("filename") or os.path.basename(hub_fp)
                mir_res = project_service.mirror_file_to_project(
                    project_id=pid,
                    source_path=hub_fp,
                    source_type="agent_artifact",
                    documents_hub_category="dossiers",
                    documents_hub_filename=hub_fn,
                )
                _notify_safe("documents_updated", {"category": "dossiers", "filename": hub_fn})
                _notify_safe("project_update", {"project_id": pid})
                return {
                    "status": "success",
                    "format": fmt,
                    "saved_to_documents_hub": True,
                    "documents_hub_category": "dossiers",
                    "documents_hub_path": hub_fp,
                    "project_file": mir_res.get("saved"),
                    "project_id": pid,
                }
            else:
                fname = f"{safe_stem}.md"
                meta = project_service.add_file(
                    project_id=pid,
                    filename=fname,
                    content_bytes=body.encode("utf-8"),
                    source_type="agent_artifact",
                )
                _notify_safe("project_update", {"project_id": pid})
                return {
                    "status": "success",
                    "format": "md",
                    "saved_to_documents_hub": False,
                    "project_file": meta,
                    "project_path": os.path.join(project_service.get_project_dir(pid), meta["filename"]),
                    "project_id": pid,
                }

        if fmt == "docx":
            body = str(content_markdown or "").strip()
            from core.document_compiler import compile_markdown_to_docx
            if body:
                if save_to_documents_hub:
                    comp = compile_markdown_to_docx(title=clean_title, markdown_content=body)
                    if comp.get("status") != "success":
                        return comp
                    hub_fp = comp["file_path"]
                    hub_fn = comp["filename"]
                    mir_res = project_service.mirror_file_to_project(
                        project_id=pid,
                        source_path=hub_fp,
                        source_type="agent_artifact",
                        documents_hub_category="docx",
                        documents_hub_filename=hub_fn,
                    )
                    _notify_safe("documents_updated", {"category": "docx", "filename": hub_fn})
                    _notify_safe("project_update", {"project_id": pid})
                    return {
                        "status": "success",
                        "format": "docx",
                        "saved_to_documents_hub": True,
                        "documents_hub_category": "docx",
                        "documents_hub_path": hub_fp,
                        "project_file": mir_res.get("saved"),
                        "project_id": pid,
                    }
                else:
                    p_dir = project_service.get_project_dir(pid)
                    comp = compile_markdown_to_docx(
                        title=clean_title,
                        markdown_content=body,
                        output_dir=p_dir,
                        filename=f"{safe_stem}.docx",
                    )
                    if comp.get("status") != "success":
                        return comp
                    with open(comp["file_path"], "rb") as f:
                        raw_bytes = f.read()
                    meta = project_service.add_file(
                        project_id=pid,
                        filename=comp["filename"],
                        content_bytes=raw_bytes,
                        source_type="agent_artifact",
                    )
                    _notify_safe("project_update", {"project_id": pid})
                    return {
                        "status": "success",
                        "format": "docx",
                        "saved_to_documents_hub": False,
                        "project_file": meta,
                        "project_path": comp["file_path"],
                        "project_id": pid,
                    }
            elif source_file_path and os.path.isfile(source_file_path):
                fmt = "docx"  # fall through to source_file_path handler below
            else:
                return {"status": "error", "message": "Either content_markdown or a valid source_file_path is required for docx."}

        if fmt in ("pptx", "xlsx", "docx"):
            if not source_file_path or not os.path.isfile(source_file_path):
                return {"status": "error", "message": f"source_file_path is required and must exist on disk for format='{fmt}'."}
            hub_cat = normalize_category(fmt)
            hub_fn = os.path.basename(source_file_path)
            hub_fp = None
            if save_to_documents_hub:
                hub_dir = get_category_dir(hub_cat, ensure_exists=True)
                dest_fp = os.path.join(hub_dir, hub_fn)
                if os.path.abspath(source_file_path) != os.path.abspath(dest_fp):
                    shutil.copy2(source_file_path, dest_fp)
                hub_fp = dest_fp
                _notify_safe("documents_updated", {"category": hub_cat, "filename": hub_fn})
            mir_res = project_service.mirror_file_to_project(
                project_id=pid,
                source_path=hub_fp or source_file_path,
                source_type="agent_artifact",
                documents_hub_category=hub_cat if save_to_documents_hub else None,
                documents_hub_filename=hub_fn if save_to_documents_hub else None,
            )
            _notify_safe("project_update", {"project_id": pid})
            return {
                "status": "success",
                "format": fmt,
                "saved_to_documents_hub": bool(save_to_documents_hub),
                "documents_hub_category": hub_cat if save_to_documents_hub else None,
                "documents_hub_path": hub_fp,
                "project_file": mir_res.get("saved"),
                "project_id": pid,
            }

        return {"status": "error", "message": f"Unsupported deliverable format: '{format}'."}

    # 5. Import Web URL
    async def import_project_url(url: str, project_id: Optional[str] = None) -> Dict[str, Any]:
        """Scrapes and converts a web page or online documentation directly into a markdown document in the project."""
        pid = _get_target_project(project_id)
        if not pid:
            return {"status": "error", "message": "No active project selected."}

        res = await project_service.import_url(pid, url)
        if isinstance(res, dict) and res.get("status") == "success":
            _notify_safe("project_update", {"project_id": pid})
        return res

    # Register tools
    dispatcher.register_tool(
        name="query_project_knowledge_base",
        description="Searches project documents and retrieves ranked semantic passages from NotebookLM or local files.",
        parameters={
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Search prompt or question to resolve against project docs."},
                "project_id": {"type": "string", "description": "Optional project identifier. Uses active project if omitted."}
            },
            "required": ["query"]
        },
        handler=query_project_knowledge_base
    )

    dispatcher.register_tool(
        name="read_project_document",
        description=(
            "Reads a document stored inside the active project, including native multimodal PDF reading "
            "(scanned pages, handwritten edits, diagrams, tables) and images, plus optional character slicing, "
            "1-indexed line-range slicing (start_line/end_line) for code/HTML/text files, "
            "or PDF page-range selection (start_page/end_page)."
        ),
        parameters={
            "type": "object",
            "properties": {
                "filename": {"type": "string", "description": "Name of the file to open (e.g. 'notes.md', 'Scan.pdf', or 'policy.docx')."},
                "project_id": {"type": "string", "description": "Optional project identifier."},
                "start_char": {"type": "integer", "description": "Optional character offset for paginated text reads (default 0)."},
                "max_chars": {"type": "integer", "description": "Maximum text characters to return (default 80000)."},
                "start_line": {"type": "integer", "description": "Optional 1-indexed first line to read (with line numbers)."},
                "end_line": {"type": "integer", "description": "Optional 1-indexed last line (inclusive) to read."},
                "start_page": {"type": "integer", "description": "Optional 1-indexed first PDF page to attach for multimodal inspection."},
                "end_page": {"type": "integer", "description": "Optional 1-indexed last PDF page (inclusive) to attach for multimodal inspection."}
            },
            "required": ["filename"]
        },
        handler=read_project_document
    )

    dispatcher.register_tool(
        name="search_project_file",
        description=(
            "Searches inside a single project file for a substring or regex and returns matching "
            "1-indexed line numbers with surrounding context. Use this instead of reading whole large files."
        ),
        parameters={
            "type": "object",
            "properties": {
                "filename": {"type": "string", "description": "Project filename to search (e.g. 'index.html')."},
                "query": {"type": "string", "description": "Substring or regex pattern to find."},
                "project_id": {"type": "string", "description": "Optional project identifier."},
                "context_lines": {"type": "integer", "description": "Lines of context before/after each match (default 3)."},
                "max_matches": {"type": "integer", "description": "Maximum match snippets to return (default 12)."},
                "is_regex": {"type": "boolean", "description": "Treat query as regex when true (default false)."},
                "case_sensitive": {"type": "boolean", "description": "Case-sensitive search when true (default false)."}
            },
            "required": ["filename", "query"]
        },
        handler=search_project_file
    )

    dispatcher.register_tool(
        name="patch_project_file",
        description=(
            "Applies a targeted exact-match replacement inside a project text/code/HTML file atomically. "
            "Prefer this over writing Python scripts for small edits."
        ),
        parameters={
            "type": "object",
            "properties": {
                "filename": {"type": "string", "description": "Project filename to edit (e.g. 'index.html')."},
                "target": {"type": "string", "description": "Exact existing text to replace (include surrounding lines if needed to be unique)."},
                "replacement": {"type": "string", "description": "Replacement text."},
                "project_id": {"type": "string", "description": "Optional project identifier."},
                "replace_all": {"type": "boolean", "description": "Replace every occurrence if true (default false)."}
            },
            "required": ["filename", "target", "replacement"]
        },
        handler=patch_project_file
    )

    dispatcher.register_tool(
        name="save_project_artifact",
        description="Saves a generated markdown report, notes, or code file directly into the active project repository only.",
        parameters={
            "type": "object",
            "properties": {
                "filename": {"type": "string", "description": "File name (e.g. 'summary.md', 'script.py')."},
                "content": {"type": "string", "description": "Text or code content to save."},
                "project_id": {"type": "string", "description": "Optional project identifier."}
            },
            "required": ["filename", "content"]
        },
        handler=save_project_artifact
    )

    dispatcher.register_tool(
        name="create_project_deliverable",
        description=(
            "Creates a polished project deliverable (.md, dossier, styled .docx Word document, .pptx, or .xlsx). "
            "Set save_to_documents_hub=True ONLY when the user explicitly asks to place the document in Soleneth's "
            "Documents section (Docs/DOCX, Dossiers, PPTX, XLSX) — which saves it in BOTH Documents Hub and the Project list. "
            "Keep save_to_documents_hub=False to save solely in the Project folder."
        ),
        parameters={
            "type": "object",
            "properties": {
                "title": {"type": "string", "description": "Clear human-readable title for the deliverable."},
                "content_markdown": {"type": "string", "description": "Full structured Markdown body (for md, dossier, or docx)."},
                "format": {
                    "type": "string",
                    "enum": ["md", "dossier", "docx", "pptx", "xlsx"],
                    "description": "Output format: 'md', 'dossier' (Documents -> Dossiers), 'docx' (Documents -> DOCX), 'pptx', or 'xlsx'."
                },
                "save_to_documents_hub": {
                    "type": "boolean",
                    "description": "True to save in Documents Hub AND mirror to project files; False (default) to save only in project files."
                },
                "category": {"type": "string", "description": "Optional dossier category (defaults to 'general')."},
                "source_file_path": {"type": "string", "description": "Optional path to an already-generated .pptx/.xlsx/.docx to mirror."},
                "project_id": {"type": "string", "description": "Optional project identifier."}
            },
            "required": ["title"]
        },
        handler=create_project_deliverable
    )

    dispatcher.register_tool(
        name="import_project_url",
        description="Scrapes a web page or documentation link and adds it as a structured Markdown file in the project.",
        parameters={
            "type": "object",
            "properties": {
                "url": {"type": "string", "description": "Web URL to scrape and store."},
                "project_id": {"type": "string", "description": "Optional project identifier."}
            },
            "required": ["url"]
        },
        handler=import_project_url
    )
