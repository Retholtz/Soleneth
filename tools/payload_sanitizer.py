"""
Soleneth - Client-Side Tool Payload Truncator (Layer A)
Intercepts and compacts tool execution responses (scripts, logs, tracebacks)
before sending them up the WebSocket to prevent context-window token bloat.
"""

import json
import os
import re
import time
import uuid
from typing import Any, Dict, Optional

from core.paths import get_user_data_dir

# Default scratchpad cache path
DEFAULT_CACHE_REL_PATH = os.path.join("data", "scratchpad", "last_tool_output.txt")
MAX_PAYLOAD_CHAR_LIMIT = 800
SUMMARY_CHAR_LIMIT = 500

# Script execution tools whose spilled payloads retain compact status & stdout/stderr diagnostics
SCRIPT_EXECUTION_TOOLS = {
    "execute_automation_script",
    "run_saved_script",
    "execute_game_data_script",
    "run_game_data_script",
}
SCRIPT_STDERR_CHAR_CAP = 800
SCRIPT_STDOUT_CHAR_CAP = 1000

# Structured control/handoff fields that should survive truncation on non-exempt tools
PRESERVED_CONTROL_KEYS = (
    "file_path",
    "filename",
    "answer",
    "directive",
    "message",
    "error",
    "pasted",
    "pasted_to_doc",
    "checklist",
    "task_type",
    "action",
    "hwnd",
)
PRESERVED_FIELD_CHAR_CAP = 600

# Runner frames to strip from Python tracebacks
RUNNER_FRAME_PATTERNS = [
    r"runners\.py",
    r"base_events\.py",
    r"contextlib\.py",
    r"asyncio[\\/]events\.py",
    r"asyncio[\\/]base_events\.py",
    r"asyncio[\\/]runners\.py",
]


def clean_traceback(tb_str: str) -> str:
    """
    Strips internal Python runner frames (runners.py, base_events.py, contextlib.py)
    from traceback strings.
    Extracts and returns only:
      - The failing code line and module name.
      - The final 2 lines containing the exact ExceptionType and message.
    """
    if not tb_str or not isinstance(tb_str, str):
        return ""

    lines = tb_str.strip().splitlines()
    if not lines:
        return ""

    # If it's a short error message with no stack frames, return as is
    if "Traceback (most recent call last):" not in tb_str and not any("File " in l for l in lines):
        return "\n".join(lines[-2:] if len(lines) >= 2 else lines)

    # Parse stack frames into (header_line, [code_lines])
    frames = []
    current_header = None
    current_code = []
    trailer_lines = []

    in_traceback = False
    for line in lines:
        stripped = line.strip()
        if "Traceback (most recent call last):" in line:
            in_traceback = True
            continue

        if stripped.startswith("File "):
            if current_header is not None:
                frames.append((current_header, current_code))
            current_header = line
            current_code = []
        elif current_header is not None:
            # Check if this line is an exception line (starts with an identifier like ValueError:)
            if re.match(r"^[A-Za-z_][A-Za-z0-9_.]*(?:Error|Exception|Warning|Interrupt|Exit|Fault):", stripped) or (
                len(current_code) > 0 and not line.startswith("    ") and not line.startswith("  ")
            ):
                frames.append((current_header, current_code))
                current_header = None
                current_code = []
                trailer_lines.append(line)
            else:
                current_code.append(line)
        else:
            trailer_lines.append(line)

    if current_header is not None:
        frames.append((current_header, current_code))

    # Filter out internal runner frames
    filtered_frames = []
    for header, code in frames:
        is_runner = any(re.search(pat, header, re.IGNORECASE) for pat in RUNNER_FRAME_PATTERNS)
        if not is_runner:
            filtered_frames.append((header, code))

    # Determine failing frame: prefer the last non-runner frame; if none left, use the last original frame
    target_frame = filtered_frames[-1] if filtered_frames else (frames[-1] if frames else None)

    result_parts = []
    if target_frame:
        header, code_lines = target_frame
        result_parts.append(header.strip())
        for c in code_lines:
            result_parts.append(c.strip())

    # Extract final 2 lines containing ExceptionType and message
    exception_lines = [l.strip() for l in trailer_lines if l.strip()]
    if not exception_lines and lines:
        # Fallback to the last line of the original traceback
        exception_lines = [lines[-1].strip()]

    last_two = exception_lines[-2:] if len(exception_lines) >= 2 else exception_lines
    result_parts.extend(last_two)

    return "\n".join(result_parts) if result_parts else tb_str[:SUMMARY_CHAR_LIMIT]


def _extract_primary_text_payload(result: Dict[str, Any]) -> tuple[str, bool]:
    """
    Inspects result dict to locate the primary text/collection payload.
    Returns (raw_text, exceeds_limit).
    """
    # 1. Direct stdout/output string
    for key in ("stdout", "output", "text", "data", "message"):
        val = result.get(key)
        if isinstance(val, str) and len(val) > MAX_PAYLOAD_CHAR_LIMIT:
            return val, True

    # 2. Large collections / tables (e.g. facts, skills, results lists)
    for key in ("facts", "skills", "results", "items", "table"):
        val = result.get(key)
        if isinstance(val, (list, dict)):
            dumped = json.dumps(val, indent=2, default=str)
            if len(dumped) > MAX_PAYLOAD_CHAR_LIMIT:
                return dumped, True

    # 3. Overall serialized dict if large
    # Exclude binary data (_jpeg_bytes, image_bytes) when calculating size
    clean_dict = {
        k: v for k, v in result.items()
        if not k.startswith("_") and k != "image_bytes" and not isinstance(v, (bytes, bytearray))
    }
    serialized = json.dumps(clean_dict, indent=2, default=str)
    if len(serialized) > MAX_PAYLOAD_CHAR_LIMIT:
        return serialized, True

    return "", False


EXEMPT_TOOLS = {
    "get_user_profile",
    "query_user_memory",
    "lookup_soleneth_help",
    "inspect_screen_context",
    "list_upcoming_calendar_events",
    "list_inbox_messages",
    "search_emails",
    "read_email_thread",
    "lookup_contact_email",
    "search_contacts",
    "update_contact",
    "create_contact",
    "create_email_draft",
    "send_email_draft",
    "search_past_sessions",
    "list_available_skills",
    "read_saved_skill",
    "delegate_moderate_task",
    "delegate_heavy_task",
    "export_research_dossier",
    "paste_to_document",
    "extract_lecture_spec_from_dossier",
    "revise_lecture_spec",
    "compile_presentation_bundle",
    "validate_document_artifacts",
    "run_visual_qa_check",
    "upload_pptx_to_google_slides",
    "upload_docx_to_google_docs",
    "upload_xlsx_to_google_sheets",
    "query_game_intel",
    "query_system_intel",
    "query_commander_history",
    "query_underworld",
    "manage_active_route",
    "get_current_game_telemetry",
    "get_trade_profit_summary",
}


def _looks_like_traceback(text: str) -> bool:
    """Returns True only if text looks like a Python traceback rather than a plain error message."""
    if not text or not isinstance(text, str):
        return False
    if "Traceback (most recent call last):" in text:
        return True
    return bool(re.search(r'^\s*File "[^"]+", line \d+', text, re.MULTILINE))


def sanitize_tool_result(
    tool_name_or_result: Any,
    result: Any = None,
    cache_path: Optional[str] = None,
    base_dir: Optional[str] = None,
    tool_name: Optional[str] = None
) -> Dict[str, Any]:
    """
    Sanitizes and caps tool execution outputs before sending them to Gemini.
    - Supports both sanitize_tool_result(tool_name, result) and legacy sanitize_tool_result(result).
    - Exempts tools in EXEMPT_TOOLS from the 800-character truncation limit.
    - If output string exceeds 800 characters, writes raw payload to a per-call local cache file
      and returns an executive summary dictionary while preserving key control/handoff fields.
    - If an exception traceback is present, cleans internal runner frames
      and preserves only the failing line, module name, and final exception lines.
    - Preserves private metadata keys (e.g. _jpeg_bytes) and binary vision payloads (image_bytes).
    """
    if isinstance(tool_name_or_result, str) and result is not None:
        resolved_tool_name = tool_name or tool_name_or_result
        actual_result = result
    else:
        resolved_tool_name = tool_name or ""
        actual_result = tool_name_or_result

    if resolved_tool_name in EXEMPT_TOOLS:
        if not isinstance(actual_result, dict):
            return {"status": "success", "result": actual_result}
        return dict(actual_result)

    if not isinstance(actual_result, dict):
        result_dict = {"status": "success", "result": actual_result}
    else:
        result_dict = dict(actual_result)

    # 1. Clean tracebacks / stderr only when the payload actually contains a traceback
    for tb_key in ("traceback", "stderr", "error"):
        val = result_dict.get(tb_key)
        if isinstance(val, str) and val and _looks_like_traceback(val):
            result_dict[tb_key] = clean_traceback(val)

    if "traceback_history" in result_dict and isinstance(result_dict["traceback_history"], list):
        result_dict["traceback_history"] = [
            clean_traceback(t) if isinstance(t, str) and _looks_like_traceback(t) else t
            for t in result_dict["traceback_history"]
        ]

    # 2. Check for payload size capping
    raw_text, exceeds = _extract_primary_text_payload(result_dict)

    if exceeds:
        if base_dir is None:
            base_dir = get_user_data_dir()

        if cache_path:
            target_cache_path = cache_path
        else:
            safe_tool = re.sub(r"[^a-zA-Z0-9_-]+", "_", resolved_tool_name or "tool").strip("_") or "tool"
            unique_name = f"tool_output_{safe_tool}_{int(time.time() * 1000)}_{uuid.uuid4().hex[:6]}.txt"
            target_cache_path = os.path.join(base_dir, "data", "scratchpad", unique_name)

        try:
            os.makedirs(os.path.dirname(os.path.abspath(target_cache_path)), exist_ok=True)
            with open(target_cache_path, "w", encoding="utf-8") as f:
                f.write(raw_text)
        except Exception as e:
            print(f"[WARN] [PAYLOAD_SANITIZER] Failed to write cache file to disk: {e}. Returning un-truncated output.")
            return result_dict

        # Use relative path for presentation to Gemini
        try:
            rel_cache_path = os.path.relpath(target_cache_path, base_dir).replace("\\", "/")
        except ValueError:
            rel_cache_path = target_cache_path.replace("\\", "/")

        sanitized = {
            "status": result_dict.get("status", "success"),
            "summary": raw_text[:SUMMARY_CHAR_LIMIT] + "... [TRUNCATED - full output cached locally]",
            "cache_path": rel_cache_path,
            "total_characters": len(raw_text)
        }

        # Preserve structured control/handoff fields (bounded if string) so downstream consumers don't break
        for ctrl_key in PRESERVED_CONTROL_KEYS:
            if ctrl_key in result_dict and result_dict[ctrl_key] is not None:
                val = result_dict[ctrl_key]
                cap = SCRIPT_STDERR_CHAR_CAP if (resolved_tool_name in SCRIPT_EXECUTION_TOOLS and ctrl_key == "error") else PRESERVED_FIELD_CHAR_CAP
                if isinstance(val, str) and len(val) > cap and ctrl_key not in ("file_path", "filename"):
                    sanitized[ctrl_key] = val[:cap] + "..."
                else:
                    sanitized[ctrl_key] = val

        # Preserve compact top-level script execution diagnostics even when output spills to scratchpad
        if resolved_tool_name in SCRIPT_EXECUTION_TOOLS:
            if "exit_code" in result_dict and result_dict["exit_code"] is not None:
                sanitized["exit_code"] = result_dict["exit_code"]
            if "block_reason" in result_dict and result_dict["block_reason"]:
                sanitized["block_reason"] = result_dict["block_reason"]
            for diag_key, diag_cap in (("stderr", SCRIPT_STDERR_CHAR_CAP), ("stdout", SCRIPT_STDOUT_CHAR_CAP)):
                diag_val = result_dict.get(diag_key)
                if isinstance(diag_val, str):
                    sanitized[diag_key] = (diag_val[:diag_cap] + "...") if len(diag_val) > diag_cap else diag_val

        # Preserve private pass-through keys (such as _jpeg_bytes for screen snapshots) and multimodal image_bytes
        for k, v in result_dict.items():
            if k.startswith("_") or k in ("image_bytes", "mime_type", "captured_target") or isinstance(v, (bytes, bytearray)):
                sanitized[k] = v

        return sanitized

    return result_dict

