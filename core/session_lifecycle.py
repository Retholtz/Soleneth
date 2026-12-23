"""
Soleneth - Rolling Session Compactor & Lifecycle Manager (Layer B)
Tracks session age, turn telemetry, and tool token weight.
Generates asynchronous background conversation state summaries and orchestrates
silent WebSocket session re-anchoring without audio stream interruption.
"""

import asyncio
import json
import os
import tempfile
import threading
import time
from typing import Any, Dict, List, Optional

from google import genai
from google.genai import types
from core.logger import get_logger
from core.context_sanitizer import sanitize_turn_history

logger = get_logger("SessionLifecycle")

# Default rotation trigger thresholds (tuned for gemini-live-1 caching + ContextWindowCompressionConfig)
DEFAULT_MAX_TURNS = 40                 # Rotate after 40 turns so warm cached Live context lasts across longer chats
DEFAULT_MAX_DURATION_SECONDS = 450.0   # 7.5 minutes (preserves warm cache nearly 2x longer while preempting ~540s GoAway)
DEFAULT_MAX_TOOL_CHARS = 18000         # 18k characters of tool stdout/tracebacks

COMPACTOR_PROMPT = """Summarize the active desktop context and conversation state into exactly 4-6 concise bullet points:
- Active user tasks or pending desktop workflows.
- Key facts established in this session.
- Any active window states or working files currently in focus.
Omit greetings and small talk. Keep it purely operational."""

GAME_COMPACTOR_PROMPT = """Summarize the active in-game co-pilot context and tactical conversation state into the following structured facets (keep each concise and under 25 words):
- ACTIVE GAME & UNIVERSE: Current game title, universe setting, and player role (do NOT invent sci-fi titles like 'Commander' unless explicitly configured for this game).
- PRIMARY OBJECTIVE: Current quest, mission, or high-level player goal.
- IMMEDIATE SUB-TASK: The exact action or sub-goal being tackled right now.
- LOCATION & VESSEL/STATUS: Current coordinates, zone, or character/vehicle condition.
- KEY RECENT DECISIONS & TACTICAL DIRECTIVES: Critical rules, navigation choices, or commands given in the last 10 minutes.
- NOTABLE DISCOVERIES/INTEL: Landmarks, items, or clues mentioned recently.

Preserve exact recent system/planet/moon designations (e.g., '59 Virginis 7 g a'), target biologicals/species/commodities, and current destination verbatim so short spoken follow-ups resolve cleanly.
Omit conversational pleasantries, greetings, and system metadata. Output only the structured facets above."""

TTRPG_COMPACTOR_PROMPT = """Summarize the active tabletop roleplaying campaign state into the following structured Game Master working-memory facets (keep each concise and under 25 words):
- ACTIVE CAMPAIGN & SCENE LOCATION: Current campaign title, immediate setting, room, or travel location.
- PARTY STATUS & CONDITIONS: Active party members, notable injuries, buffs, spell/resource notes, or separated heroes.
- ACTIVE QUEST / CONFLICT: Current immediate goal, threat, combat state, or investigation focus.
- KEY RECENT DECISIONS & NPC INTERACTIONS: Important promises, alliances, combat outcomes, or NPC reactions from recent turns.
- NOTABLE CLUES, LOOT & UNRESOLVED HOOKS: Discovered clues, items, rumors, or immediate choices facing the party.

Stay strictly within the tabletop campaign world. Omit real-world desktop tasks, sci-fi/video-game references, greetings, and system metadata. Output only the structured facets above."""


def _make_domain_session_id(workspace_type: str, context_id: str = "default") -> str:
    ws = str(workspace_type or "general").strip().lower()
    if ws == "ttrpg":
        ws = "campaign"
    ctx_safe = "".join(c if (c.isalnum() or c in ("_", "-")) else "_" for c in str(context_id or "default").strip()).strip("_") or "default"
    stamp = time.strftime("%Y%m%d_%H%M%S")
    if ws == "game":
        return f"game_{ctx_safe}_{stamp}"
    if ws == "campaign":
        return f"campaign_{ctx_safe}_{stamp}"
    if ws == "project":
        return f"project_{ctx_safe}_{stamp}"
    return f"session_{stamp}"


class SessionLifecycleManager:
    """
    Monitors session metrics (turns, elapsed time, tool payload size).
    Executes non-blocking background LLM compaction and coordinates
    seamless WebSocket rotation.
    """

    def __init__(
        self,
        rotation_threshold_turns: int = DEFAULT_MAX_TURNS,
        rotation_threshold_duration: float = DEFAULT_MAX_DURATION_SECONDS,
        rotation_threshold_tool_chars: int = DEFAULT_MAX_TOOL_CHARS,
        chats_dir: Optional[str] = None,
        game_sessions_dir: Optional[str] = None,
    ):
        self.rotation_threshold_turns = rotation_threshold_turns
        self.rotation_threshold_duration = rotation_threshold_duration
        self.rotation_threshold_tool_chars = rotation_threshold_tool_chars

        from core.paths import get_user_data_dir
        base_dir = get_user_data_dir()
        self.chats_dir = chats_dir or os.path.join(base_dir, "data", "chats")
        os.makedirs(self.chats_dir, exist_ok=True)
        if game_sessions_dir is not None:
            self.game_sessions_dir = game_sessions_dir
        elif chats_dir is not None:
            self.game_sessions_dir = os.path.join(os.path.dirname(os.path.abspath(chats_dir)), "game_sessions")
        else:
            self.game_sessions_dir = os.path.join(base_dir, "data", "game_sessions")

        self._lock = threading.RLock()
        self.workspace_type: str = "general"
        self.context_id: str = "default"
        self.display_name: str = ""
        self.session_id: str = f"session_{time.strftime('%Y%m%d_%H%M%S')}"
        self.active_game_id: str = ""
        self.raw_transcript: List[Dict[str, Any]] = []

        self.turn_count: int = 0
        self.session_start_time: float = time.time()
        self.tool_execution_chars: int = 0
        self.turn_history: List[Dict[str, str]] = []
        self.last_summary: str = ""
        self._rotation_in_progress: bool = False
        self.rotation_started_at: float = 0.0
        self.total_rotations: int = 0

    def switch_domain(
        self,
        workspace_type: str,
        context_id: str = "default",
        display_name: str = "",
    ) -> None:
        """
        Transitions the lifecycle manager into a discrete session domain box
        (general, project, game, campaign), flushing any pending turns of the previous
        domain first and hard-clearing in-memory turn buffers so zero context bleeds across boxes.
        """
        norm_ws = str(workspace_type or "general").strip().lower()
        if norm_ws == "ttrpg":
            norm_ws = "campaign"
        if norm_ws not in ("general", "project", "game", "campaign"):
            norm_ws = "general"
        norm_ctx = str(context_id or "default").strip() or "default"
        norm_disp = str(display_name or "").strip()

        with self._lock:
            changed = (
                norm_ws != self.workspace_type
                or norm_ctx != self.context_id
                or (norm_ws == "game" and norm_ctx != self.active_game_id)
            )
            has_pending = bool(self.raw_transcript)

        if changed and has_pending:
            self.flush_session_to_disk(rotate_file=True)

        with self._lock:
            self.workspace_type = norm_ws
            self.context_id = norm_ctx
            self.display_name = norm_disp
            self.active_game_id = norm_ctx if norm_ws == "game" else ""
            if changed:
                self.turn_history.clear()
                self.raw_transcript.clear()
                self.last_summary = ""
                self.turn_count = 0
                self.tool_execution_chars = 0
                self.session_start_time = time.time()
                new_id = _make_domain_session_id(norm_ws, norm_ctx)
                if new_id == self.session_id:
                    import datetime
                    new_id = f"{new_id}_{datetime.datetime.now().strftime('%f')}"
                self.session_id = new_id
                logger.info(f"[LIFECYCLE] Switched domain box -> {norm_ws}:{norm_ctx} (session_id={self.session_id})")

    @property
    def rotation_in_progress(self) -> bool:
        with self._lock:
            if self._rotation_in_progress:
                if time.time() - self.rotation_started_at > 120.0:
                    print("[WARN] [SESSION] Stale rotation lock expired (>120s). Resetting lock.")
                    logger.warning("[SESSION] Stale rotation lock expired (>120s). Resetting lock.")
                    self._rotation_in_progress = False
                    self.rotation_started_at = 0.0
            return self._rotation_in_progress

    @rotation_in_progress.setter
    def rotation_in_progress(self, value: bool):
        with self._lock:
            self._rotation_in_progress = bool(value)
            if value:
                self.rotation_started_at = time.time()
            else:
                self.rotation_started_at = 0.0

    def record_turn(self, role: str, content: str, tools_used: Optional[List[str]] = None):
        """Records a user utterance or model response in turn history and raw transcript."""
        clean_content = str(content).strip()
        if not clean_content:
            return

        turn_timestamp = time.time()
        with self._lock:
            turn_data = {
                "turn_id": len(self.raw_transcript) + 1,
                "timestamp": turn_timestamp,
                "role": role,
                "text": clean_content,
                "tools_used": list(tools_used) if tools_used else []
            }
            self.raw_transcript.append(turn_data)

            self.turn_history.append({
                "role": role,
                "content": clean_content,
                "timestamp": turn_timestamp
            })

            # Cap retained turns in memory to avoid unbounded growth
            if len(self.turn_history) > 60:
                self.turn_history = self.turn_history[-40:]

            if role in ("user", "assistant", "model"):
                self.turn_count += 1
                logger.debug(f"[LIFECYCLE] Turn #{self.turn_count} ({role}): {clean_content[:80]}...")

            cb = getattr(self, "on_turn_recorded", None)
            if callable(cb):
                try:
                    cb(role, clean_content)
                except Exception as e:
                    logger.debug(f"[LIFECYCLE] on_turn_recorded hook error: {e}")

    def get_raw_turns(self) -> List[Dict[str, Any]]:
        """Returns the raw in-memory turn history for the current session."""
        with self._lock:
            return list(self.turn_history)

    def get_active_context_turns(self) -> List[Dict[str, Any]]:
        """
        Retrieves the in-memory turns for the current session,
        running the surgical refusal cleansing pass before handoff to the LLM.
        """
        raw_turns = self.get_raw_turns()
        return sanitize_turn_history(raw_turns)

    def record_tool_chars(self, char_count: int):
        """Accumulates tool payload character count to gauge token consumption."""
        with self._lock:
            self.tool_execution_chars += max(0, char_count)

    def get_elapsed_seconds(self) -> float:
        """Returns seconds elapsed since current session started."""
        return time.time() - self.session_start_time

    def get_seed_turns_for_chat(
        self,
        max_turns: int = 6,
        max_chars_per_turn: int = 800,
    ) -> List[Dict[str, str]]:
        """
        Returns recent sanitized conversation turns normalized for `client.chats.create(history=...)`:
        strictly alternating `user` -> `model` roles, starting with `user` and ending with `model`.
        """
        raw = self.get_active_context_turns()
        if not raw or max_turns <= 0:
            return []
        recent = raw[-int(max_turns):]
        normalized: List[Dict[str, str]] = []
        for t in recent:
            raw_role = str(t.get("role") or "").strip().lower()
            role = "model" if raw_role in ("assistant", "model") else "user"
            text = str(t.get("content") or "").strip()
            if not text:
                continue
            if max_chars_per_turn > 0 and len(text) > max_chars_per_turn:
                text = text[:max_chars_per_turn].rstrip() + "..."
            if normalized and normalized[-1]["role"] == role:
                merged = f"{normalized[-1]['content']}\n{text}"
                if max_chars_per_turn > 0 and len(merged) > max_chars_per_turn:
                    merged = merged[:max_chars_per_turn].rstrip() + "..."
                normalized[-1]["content"] = merged
            else:
                normalized.append({"role": role, "content": text})
        while normalized and normalized[0]["role"] != "user":
            normalized.pop(0)
        while normalized and normalized[-1]["role"] != "model":
            normalized.pop()
        return normalized

    def needs_rotation(
        self,
        duration_override: Optional[float] = None,
        turns_override: Optional[int] = None,
        tool_chars_override: Optional[int] = None,
    ) -> bool:
        """
        Checks whether the session has reached the rotation threshold:
          - turn_count >= turns_override (or configured limit)
          - duration >= duration_override (or configured limit)
          - tool execution chars >= tool_chars_override (or configured limit)
        """
        with self._lock:
            if self.rotation_in_progress:
                return False

            max_turns = int(turns_override) if turns_override is not None else self.rotation_threshold_turns
            if self.turn_count >= max_turns:
                logger.info(f"[LIFECYCLE] NEEDS_ROTATION: turn_count ({self.turn_count}) >= threshold ({max_turns})")
                return True

            max_dur = float(duration_override) if duration_override is not None else self.rotation_threshold_duration
            elapsed = self.get_elapsed_seconds()
            if elapsed >= max_dur:
                logger.info(f"[LIFECYCLE] NEEDS_ROTATION: elapsed ({elapsed:.0f}s) >= threshold ({max_dur:.0f}s)")
                return True

            max_tool_chars = int(tool_chars_override) if tool_chars_override is not None else self.rotation_threshold_tool_chars
            if self.tool_execution_chars >= max_tool_chars:
                logger.info(f"[LIFECYCLE] NEEDS_ROTATION: tool_chars ({self.tool_execution_chars}) >= threshold ({max_tool_chars})")
                return True

            return False

    def rotate_session(self):
        """Executes session rotation with concurrency flag protection."""
        self.rotation_in_progress = True
        self.rotation_started_at = time.time()
        try:
            self._execute_session_rotation()
        finally:
            self.rotation_in_progress = False

    def _execute_session_rotation(self):
        self.flush_session_to_disk()
        self.reset_metrics()


    async def generate_session_summary(
        self,
        client: Optional[genai.Client],
        model: str = "gemini-3.8-flash",
        is_game_mode: bool = False,
        game_title: str = "",
        active_game_context: str = "",
        is_ttrpg_mode: bool = False,
        campaign_title: str = "",
        active_campaign_context: str = "",
    ) -> str:
        """
        Asynchronously compacts the active conversation history using a fast, non-blocking call to gemini-3.8-flash.
        Supports three isolated schemas: TTRPG Campaign GM, Video Game Co-Pilot, and Desktop/Project Assistant.
        """
        active_turns = self.get_active_context_turns()
        if not active_turns:
            if is_ttrpg_mode:
                camp_label = campaign_title or "Active Campaign"
                return (
                    f"- ACTIVE CAMPAIGN & SCENE LOCATION: {camp_label}\n"
                    f"- PARTY STATUS & CONDITIONS: Ready for action.\n"
                    f"- ACTIVE QUEST / CONFLICT: Awaiting party action.\n"
                    f"- KEY RECENT DECISIONS & NPC INTERACTIONS: Session initialized.\n"
                    f"- NOTABLE CLUES, LOOT & UNRESOLVED HOOKS: None logged yet."
                )
            if is_game_mode:
                game_label = game_title or "Active Game"
                return (
                    f"- ACTIVE GAME & UNIVERSE: {game_label}\n"
                    f"- PRIMARY OBJECTIVE: Standing by for player orders.\n"
                    f"- IMMEDIATE SUB-TASK: In-game co-pilot initialized.\n"
                    f"- LOCATION & VESSEL/STATUS: Operational.\n"
                    f"- KEY RECENT DECISIONS & TACTICAL DIRECTIVES: Follow player direct instructions.\n"
                    f"- NOTABLE DISCOVERIES/INTEL: None logged yet."
                )
            return "- Session newly initialized; no prior actions."

        # Format transcript lines for the compactor
        transcript_lines = []
        for t in active_turns[-30:]:
            role_label = "User" if t["role"] == "user" else "Assistant"
            transcript_lines.append(f"{role_label}: {t['content']}")
        transcript_text = "\n".join(transcript_lines)

        if is_ttrpg_mode:
            camp_header = f"Active Campaign: {campaign_title}\n" if campaign_title else ""
            if active_campaign_context:
                camp_header += f"Current Campaign Context:\n{active_campaign_context}\n"
            full_prompt = (
                f"Below is the recent tabletop roleplaying dialogue and Game Master narration:\n"
                f"---\n"
                f"{camp_header}"
                f"{transcript_text}\n"
                f"---\n\n"
                f"{TTRPG_COMPACTOR_PROMPT}"
            )
        elif is_game_mode:
            game_header = f"Active Game: {game_title}\n" if game_title else ""
            if active_game_context:
                game_header += f"Current In-Game Context:\n{active_game_context}\n"
            full_prompt = (
                f"Below is the recent in-game dialogue and tactical action history:\n"
                f"---\n"
                f"{game_header}"
                f"{transcript_text}\n"
                f"---\n\n"
                f"{GAME_COMPACTOR_PROMPT}"
            )
        else:
            full_prompt = (
                f"Below is the recent conversation and desktop task history:\n"
                f"---\n"
                f"{transcript_text}\n"
                f"---\n\n"
                f"{COMPACTOR_PROMPT}"
            )

        logger.info(f"[LIFECYCLE COMPACTOR] Generating state summary via {model} (is_ttrpg_mode={is_ttrpg_mode}, is_game_mode={is_game_mode}, {len(active_turns)} turns)...")

        summary_text = ""
        if client:
            def _build_compactor_config():
                try:
                    return types.GenerateContentConfig(
                        temperature=0.2,
                        max_output_tokens=1024,
                        thinking_config=types.ThinkingConfig(thinking_budget=0),
                    )
                except Exception:
                    return types.GenerateContentConfig(
                        temperature=0.2,
                        max_output_tokens=1024,
                    )

            def _extract_summary_text(resp_obj) -> str:
                if resp_obj and resp_obj.candidates and resp_obj.candidates[0].content and resp_obj.candidates[0].content.parts:
                    return "".join(
                        p.text for p in resp_obj.candidates[0].content.parts
                        if getattr(p, "text", None) and getattr(p, "thought", False) is not True
                    ).strip()
                return ""

            compactor_cfg = _build_compactor_config()
            from core.api_telemetry import api_feature_context
            try:
                # Use client.aio for non-blocking async generation
                with api_feature_context("dossier_creation", "session_compaction"):
                    resp = await client.aio.models.generate_content(
                        model=model,
                        contents=full_prompt,
                        config=compactor_cfg
                    )
                summary_text = _extract_summary_text(resp)
            except Exception as compactor_err:
                logger.warning(f"[LIFECYCLE COMPACTOR] {model} failed: {compactor_err}. Attempting fallback...")
                from core.model_discovery import build_thinking_config, resolve_model_profile
                primary_base, _ = resolve_model_profile(model, default_model="gemini-3.8-flash")
                fallback_candidates = [
                    cand for cand in ("gemini-3.8-flash", "gemini-helium")
                    if cand != primary_base
                ]
                for fb_model in fallback_candidates:
                    try:
                        fb_cfg = types.GenerateContentConfig(
                            temperature=0.2,
                            max_output_tokens=1024,
                            thinking_config=build_thinking_config(fb_model, thinking_level="low"),
                        )
                        with api_feature_context("dossier_creation", "session_compaction_fallback"):
                            resp = await client.aio.models.generate_content(
                                model=fb_model,
                                contents=full_prompt,
                                config=fb_cfg
                            )
                        summary_text = _extract_summary_text(resp)
                        if summary_text:
                            break
                    except Exception as fb_err:
                        logger.error(f"[LIFECYCLE COMPACTOR] Fallback LLM '{fb_model}' failed: {fb_err}")

        # If LLM generation failed or client was None, construct deterministic operational summary
        if not summary_text:
            if is_ttrpg_mode:
                camp_label = campaign_title or "Active Campaign"
                recent_user = [t["content"] for t in active_turns if t["role"] == "user"]
                last_action = recent_user[-1].replace("\n", " ")[:100] if recent_user else "Awaiting party decision."
                summary_text = (
                    f"- ACTIVE CAMPAIGN & SCENE LOCATION: {camp_label}\n"
                    f"- PARTY STATUS & CONDITIONS: Active in scene.\n"
                    f"- ACTIVE QUEST / CONFLICT: Continuing current campaign encounter.\n"
                    f"- KEY RECENT DECISIONS & NPC INTERACTIONS: {last_action}\n"
                    f"- NOTABLE CLUES, LOOT & UNRESOLVED HOOKS: Check campaign journal and state."
                )
            elif is_game_mode:
                game_label = game_title or "Active Game"
                recent_user = [t["content"] for t in active_turns if t["role"] == "user"]
                last_order = recent_user[-1].replace("\n", " ")[:100] if recent_user else "Standing by for player orders."
                summary_text = (
                    f"- ACTIVE GAME & UNIVERSE: {game_label}\n"
                    f"- PRIMARY OBJECTIVE: In-game co-pilot support for {game_label}.\n"
                    f"- IMMEDIATE SUB-TASK: {last_order}\n"
                    f"- LOCATION & VESSEL/STATUS: Operational.\n"
                    f"- KEY RECENT DECISIONS & TACTICAL DIRECTIVES: Seamlessly continuing gameplay.\n"
                    f"- NOTABLE DISCOVERIES/INTEL: Retrieved from active telemetry."
                )
            else:
                recent_turns = active_turns[-6:]
                bullets = []
                for t in recent_turns:
                    r = "User asked" if t["role"] == "user" else "Assistant performed"
                    snippet = t["content"].replace("\n", " ")[:120]
                    bullets.append(f"- {r}: {snippet}")
                summary_text = "\n".join(bullets[:5]) if bullets else "- Ongoing user session continuing without prior tasks."

        self.last_summary = summary_text
        logger.info(f"[LIFECYCLE COMPACTOR] State summary produced ({len(summary_text)} chars):\n{summary_text}")
        return summary_text

    def build_compacted_instruction(
        self,
        base_instruction: str,
        summary: Optional[str] = None,
        is_game_mode: bool = False,
        is_ttrpg_mode: bool = False,
    ) -> str:
        """
        Appends the state summary into the system instruction for the newly rotated session.
        Applies TTRPG Campaign GM, Game Co-Pilot, or Desktop/Project framing respectively.
        """
        active_summary = summary or self.last_summary
        if not active_summary:
            return base_instruction

        if is_ttrpg_mode:
            compacted_block = (
                "\n\n================================================================================\n"
                "ACTIVE TABLETOP CAMPAIGN STATE & GM WORKING MEMORY:\n"
                "The following structured facets represent the continuous state of our tabletop campaign from previous turns:\n"
                f"{active_summary}\n\n"
                "DIRECTIVE: Stay strictly in-character as the Game Master for this campaign. Seamlessly continue narrating without re-introducing the campaign or breaking immersion.\n"
                "================================================================================\n"
            )
        elif is_game_mode:
            compacted_block = (
                "\n\n================================================================================\n"
                "ACTIVE IN-GAME TACTICAL STATE & CO-PILOT WORKING MEMORY (TWO-TIER ROTATION):\n"
                "The following structured facets represent the continuous state of our gameplay from previous session turns:\n"
                f"{active_summary}\n\n"
                "DIRECTIVE: Stay in-character as the dedicated co-pilot. Seamlessly continue assisting without greeting the player again or dropping active mission context.\n"
                "================================================================================\n"
            )
        else:
            compacted_block = (
                "\n\nACTIVE DESKTOP CONTEXT & CONVERSATION STATE (ROLLING CONTEXT COMPACTOR):\n"
                "The following bullet points summarize the active state and pending workflows from the previous session turns:\n"
                f"{active_summary}\n\n"
                "DIRECTIVE: Seamlessly continue assisting the user without re-introducing yourself, greeting them again, or losing context of the above state."
            )

        return base_instruction + compacted_block

    def build_reconnect_continuity_instruction(
        self,
        base_instruction: str,
        is_game_mode: bool = False,
        is_ttrpg_mode: bool = False,
        max_recent_turns: int = 6,
    ) -> str:
        """
        Builds a continuity-preserving system_instruction for fresh Standby/fallback Live connects
        by combining the latest compacted session summary (`last_summary`) with the last few
        sanitized conversation turns (compatible with gemini-live-1 without send_client_content).
        """
        out = self.build_compacted_instruction(
            base_instruction,
            summary=self.last_summary,
            is_game_mode=is_game_mode,
            is_ttrpg_mode=is_ttrpg_mode,
        )
        recent = self.get_active_context_turns()[-max(0, int(max_recent_turns or 0)):] if max_recent_turns else []
        if recent:
            lines = []
            for t in recent:
                role_lbl = "Assistant" if str(t.get("role", "")).lower() in ("assistant", "model") else "User"
                snippet = str(t.get("content", "") or "").replace("\n", " ").strip()[:300]
                if snippet:
                    lines.append(f"- {role_lbl}: {snippet}")
            if lines:
                out += (
                    "\n\nRECENT CONVERSATION TURNS (CONTINUING ACTIVE SESSION — DO NOT RE-GREET OR FORGET PRIOR TOPIC):\n"
                    + "\n".join(lines)
                )
        return out

    def flush_session_to_disk(self, rotate_file: bool = False) -> Optional[str]:
        """
        Writes current session turns to raw JSON transcript on disk, isolated by domain:
        - `campaign` (TTRPG): never written to `data/chats/` (TTRPG lives in `data/sessions/` & campaign journal).
        - `game`: written to `data/game_sessions/` so Reflexion can extract per-game memories without polluting Stored Chats.
        - `general` / `project`: written to `data/chats/` for Stored Chats & `chat_index.db`.
        """
        with self._lock:
            if not self.raw_transcript:
                return None

            ws_type = str(getattr(self, "workspace_type", "general") or "general").strip().lower()
            if ws_type == "ttrpg":
                ws_type = "campaign"
            ctx_id = str(getattr(self, "context_id", "default") or "default").strip() or "default"
            disp_name = str(getattr(self, "display_name", "") or "").strip()
            game_id = str(self.active_game_id or "").strip()
            if ws_type != "campaign" and game_id and ws_type != "game":
                ws_type = "game"
                if ctx_id == "default":
                    ctx_id = game_id

            if ws_type == "campaign":
                self.raw_transcript.clear()
                if rotate_file:
                    new_id = _make_domain_session_id("campaign", ctx_id)
                    if new_id == self.session_id:
                        import datetime
                        new_id = f"{new_id}_{datetime.datetime.now().strftime('%f')}"
                    self.session_id = new_id
                return None

            target_dir = self.game_sessions_dir if ws_type == "game" else self.chats_dir
            flushed_count = len(self.raw_transcript)
            current_id = self.session_id
            filepath = os.path.join(target_dir, f"{current_id}.json")
            new_turns = list(self.raw_transcript)

        # Merge with any previously flushed turns for this same logical session_id
        merged_turns = new_turns
        existing_start_t = None
        prev_data: Optional[Dict[str, Any]] = None
        if os.path.isfile(filepath):
            try:
                with open(filepath, "r", encoding="utf-8") as ef:
                    prev_data = json.load(ef)
                prev_turns = prev_data.get("turns") if isinstance(prev_data, dict) else None
                if isinstance(prev_turns, list) and prev_turns:
                    existing_start_t = prev_data.get("start_time")
                    base_id = len(prev_turns)
                    reindexed = []
                    for offset, t in enumerate(new_turns, 1):
                        t_copy = dict(t)
                        t_copy["turn_id"] = base_id + offset
                        reindexed.append(t_copy)
                    merged_turns = prev_turns + reindexed
            except Exception:
                merged_turns = new_turns

        start_t = existing_start_t if existing_start_t is not None else (
            merged_turns[0]["timestamp"] if merged_turns else self.session_start_time
        )
        end_t = merged_turns[-1]["timestamp"] if merged_turns else time.time()
        resolved_gid = (game_id or ctx_id) if ws_type == "game" else ""
        if ws_type == "game" and not resolved_gid and isinstance(prev_data, dict):
            resolved_gid = str(prev_data.get("game_id", "") or "")
        payload = {
            "session_id": current_id,
            "workspace_type": ws_type,
            "context_id": ctx_id,
            "display_name": disp_name or (resolved_gid if ws_type == "game" else ctx_id),
            "start_time": start_t,
            "end_time": end_t,
            "game_id": resolved_gid,
            "turns": merged_turns,
        }

        # Perform disk I/O outside self._lock so concurrent turn recording is never blocked
        tmp_path = None
        try:
            os.makedirs(target_dir, exist_ok=True)
            with tempfile.NamedTemporaryFile(
                "w", dir=target_dir, delete=False, suffix=".tmp", encoding="utf-8"
            ) as f:
                tmp_path = f.name
                json.dump(payload, f, indent=2)
            os.replace(tmp_path, filepath)
            tmp_path = None
            logger.info(f"[SESSION] Persisted raw session transcript to {filepath} ({len(merged_turns)} total turns)")
        except Exception as e:
            logger.error(f"[SESSION ERROR] Failed to save session transcript to {filepath}: {e}")
            return None
        finally:
            if tmp_path and os.path.exists(tmp_path):
                try:
                    os.remove(tmp_path)
                except Exception:
                    pass

        logger.debug(f"[MANIFEST] Session {filepath} queued for idle Reflexion extraction.")

        with self._lock:
            if self.session_id == current_id:
                if rotate_file:
                    new_id = _make_domain_session_id(ws_type, ctx_id)
                    if new_id == current_id:
                        import datetime
                        new_id = f"{new_id}_{datetime.datetime.now().strftime('%f')}"
                    self.session_id = new_id
                # Preserve any new turns appended while disk I/O was in flight
                self.raw_transcript = self.raw_transcript[flushed_count:]
        return current_id

    def start_new_session(self) -> Optional[str]:
        """Flushes the current session and starts a fresh chat log file."""
        return self.flush_session_to_disk(rotate_file=True)

    def reset_metrics(self, clear_rotation_lock: bool = False, retain_recent: int = 2):
        """Resets turn count, elapsed time, and tool chars after successful silent reconnect."""
        # Append unpersisted turns into the same unified session file before resetting WebSocket metrics
        self.flush_session_to_disk(rotate_file=False)
        with self._lock:
            self.turn_count = 0
            self.session_start_time = time.time()
            self.tool_execution_chars = 0
            if int(retain_recent) <= 0:
                self.turn_history.clear()
                self.last_summary = ""
            else:
                # Retain last N turns to bridge same-domain prompt continuity (sanitized of any refusals)
                self.turn_history = sanitize_turn_history(self.turn_history[-int(retain_recent):])
            self.total_rotations += 1
            if clear_rotation_lock:
                self.rotation_in_progress = False
            logger.info(f"[LIFECYCLE] Metrics reset. Total lifetime rotations: {self.total_rotations}")


