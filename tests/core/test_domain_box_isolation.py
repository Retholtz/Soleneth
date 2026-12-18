"""
Regression & isolation tests for the 3-box domain architecture:
1. Chat Window + Projects share Stored Chats, chat_index.db, and global user_profile.db.
2. TTRPG runs in its own per-campaign discrete box (zero user_profile/chat_index/desktop persona/Game Mode bleed,
   GoogleSearch preserved for rules lookups).
3. Games run in their own per-game discrete box (stored in data/game_sessions/, Reflexion writes ONLY game_facts
   to game_memories, never Stored Chats or user_profile.db).
4. Passive Role-Play / Games tab browsing never hijacks active sessions or chat_event routing.
"""
import asyncio
import json
import os
import shutil
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

from tests._helpers import REPO_ROOT
from core.engine import SolenethEngine
from core.gui_bridge import GuiBridge
from core.manifest_indexer import (
    append_project_chat_turn,
    get_unprocessed_sessions,
    init_manifest_db,
    is_isolated_domain_session,
    list_stored_sessions,
)
from core.optimizer import ReflexionEngine
from core.project_agent import PROJECT_AGENT_ALLOWED_TOOLS, ProjectReasoningRunner
from core.project_service import ProjectService
from core.session_lifecycle import (
    GAME_COMPACTOR_PROMPT,
    TTRPG_COMPACTOR_PROMPT,
    SessionLifecycleManager,
)
from core.session_manager import SessionManager
from core.user_memory import get_all_facts, init_memory_db


class TestDomainBoxIsolation(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp_dir = tempfile.mkdtemp()
        self.sessions_dir = os.path.join(self.temp_dir, "sessions")
        self.chats_dir = os.path.join(self.temp_dir, "chats")
        self.game_sessions_dir = os.path.join(self.temp_dir, "game_sessions")
        self.manifest_db_path = os.path.join(self.temp_dir, "chat_index.db")
        self.memory_db_path = os.path.join(self.temp_dir, "user_profile.db")
        os.makedirs(self.chats_dir, exist_ok=True)
        os.makedirs(self.game_sessions_dir, exist_ok=True)
        init_manifest_db(self.manifest_db_path)
        init_memory_db(self.memory_db_path)

    def tearDown(self):
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def _make_stub_engine(self) -> SolenethEngine:
        eng = SolenethEngine.__new__(SolenethEngine)
        eng.is_running = True
        eng._ttrpg_session_active = False
        eng._reset_context_flag = False
        eng._rotation_scheduled = False
        eng._pending_tool_response_until = 0.0
        eng._in_active_turn = False
        eng._is_transcribing = False
        eng._is_audio_streaming = False
        eng._is_speaking = False
        eng._is_tool_running = False
        eng.is_tool_executing = False
        eng._last_proactive_callout = None
        eng._frozen_economy_sys_inst = ""
        eng._telemetry_paused_game_id = ""
        eng.audio = None
        eng.audio_player = None
        eng.active_workspace_type = "general"
        eng.active_workspace_context_id = "default"
        eng.base_system_prompt = "You are Soleneth, a desktop assistant."
        eng._base_system_instruction = eng.base_system_prompt
        eng.active_system_prompt = eng.base_system_prompt
        eng.config_getter = lambda: {"api": {"agent_name": "Soleneth"}, "user": {"name": "Michael"}}
        eng._get_user_personality_instruction = lambda: "GLOBAL_DESKTOP_PERSONA_MARKER"
        eng.get_voice_pace = lambda: "natural"
        eng.session_mgr = SessionManager(sessions_dir=self.sessions_dir)
        eng.session_lifecycle = SessionLifecycleManager(
            chats_dir=self.chats_dir,
            game_sessions_dir=self.game_sessions_dir,
        )
        eng.session_lifecycle.on_turn_recorded = eng._on_lifecycle_turn_recorded
        eng.ttrpg_service = MagicMock()
        eng.ttrpg_service.active_campaign_id = "elf_hunt"
        eng.ttrpg_service.manifest = {
            "active_campaign": "elf_hunt",
            "campaigns": {"elf_hunt": {"title": "Elf Hunt"}},
        }
        eng.ttrpg_service.build_gm_context_prompt.return_value = "UNIVERSAL TABLETOP ROLEPLAYING ENGINE — ELF HUNT"
        eng.ttrpg_service.build_gm_system_prompt.return_value = "UNIVERSAL TABLETOP ROLEPLAYING ENGINE — ELF HUNT"
        eng.game_mgr = MagicMock()
        eng.game_mgr.is_game_mode_active.return_value = True
        eng.game_mgr.data = {"active_profile": "elite_dangerous_64"}
        eng.game_mgr.get_profile.return_value = {"display_name": "Elite Dangerous"}
        eng.game_mgr.get_economy_mode.return_value = True
        eng.game_mgr.get_active_game_context.return_value = "ELITE_DANGEROUS_SHIP_CONTEXT"
        eng.game_mgr.is_character_roster_enabled.return_value = True
        eng.game_mgr.resolve_roster_character.return_value = {"voice": "Fenrir", "accent": "british"}
        eng.game_engine = MagicMock()
        eng.game_engine.is_game_mode_active.return_value = True
        eng.game_engine.manager = eng.game_mgr
        eng.game_engine.build_system_instruction.return_value = "IN-CHARACTER GAME MODE — ELITE DANGEROUS"
        eng.game_engine.filter_tools.side_effect = lambda decls: [
            d for d in decls if d.get("name") in {"get_current_game_telemetry", "trigger_game_action"}
        ]
        eng.project_service = ProjectService(
            base_dir=os.path.join(self.temp_dir, "projects"),
            manifest_path=os.path.join(self.temp_dir, "projects.json"),
        )
        eng.dispatcher = MagicMock()
        eng.dispatcher.get_core_declarations.return_value = []
        eng.invalidate_live_session = MagicMock()
        eng.request_live_session_rotation = MagicMock(return_value=True)
        eng.telemetry_service = MagicMock()
        eng.telemetry_service.enabled = True
        eng.telemetry_service.active_game_id = "elite_dangerous_64"
        eng.user_memory = None
        eng.on_event = None
        return eng

    def test_ttrpg_takes_precedence_over_game_mode_and_isolates_tools_and_persona(self):
        eng = self._make_stub_engine()
        # Even with Game Mode returning True on game_mgr/game_engine, activating TTRPG overrides everything
        eng.set_ttrpg_session_active(True)

        self.assertEqual(eng.get_active_domain(), "ttrpg")
        self.assertFalse(eng.is_effective_game_mode_active())
        self.assertFalse(eng.is_game_economy_mode_active())
        self.assertIsNone(eng._get_active_roster_game_id())
        self.assertEqual(
            eng._apply_active_game_stt_corrections("open cargo scoop"),
            "open cargo scoop",
        )
        eng.telemetry_service.set_enabled.assert_called_with("elite_dangerous_64", False)

        # System prompt must be TTRPG GM without global desktop persona or Elite Dangerous bleed
        sys_inst = eng._build_system_instruction()
        self.assertIn("UNIVERSAL TABLETOP ROLEPLAYING ENGINE", sys_inst)
        self.assertNotIn("ELITE DANGEROUS", sys_inst)
        self.assertNotIn("GLOBAL_DESKTOP_PERSONA_MARKER", sys_inst)

        # Tool fencing must prioritize TTRPG and strip global user_memory tools
        decls = [
            {"name": "roll_dice"},
            {"name": "read_campaign_document"},
            {"name": "get_current_game_telemetry"},
            {"name": "remember_user_fact"},
            {"name": "forget_user_fact"},
            {"name": "query_user_memory"},
            {"name": "get_user_profile"},
            {"name": "navigate_browser"},
        ]
        filtered = eng._filter_tools_for_workspace(decls)
        names = {d["name"] for d in filtered}
        self.assertEqual(names, {"roll_dice", "read_campaign_document"})

    async def test_inject_tactical_alert_suppressed_during_ttrpg(self):
        eng = self._make_stub_engine()
        eng.set_ttrpg_session_active(True)
        eng.post_proactive_event = MagicMock()
        await eng.inject_tactical_alert("[COMPANION CHIT-CHAT] Commander, shields are holding.")
        eng.post_proactive_event.assert_not_called()

    def test_passive_browse_does_not_hijack_session_or_chat_events(self):
        eng = self._make_stub_engine()
        eng.game_mgr.is_game_mode_active.return_value = False
        eng.game_engine.is_game_mode_active.return_value = False

        # Start with a general turn
        eng.session_lifecycle.record_turn("user", "Open my GitHub repository")
        self.assertEqual(eng.session_mgr.active_session_id, "general_default")
        self.assertEqual(len(eng.session_mgr.history), 1)

        # Passively browse Role-Play tab (adventure NOT active)
        eng.set_active_workspace("campaign", "elf_hunt", "Elf Hunt")
        self.assertEqual(eng.get_active_domain(), "general")
        self.assertEqual(eng.session_mgr.active_session_id, "general_default")

        # Outgoing chat_event without explicit workspace_type must still tag as general:default
        captured = []
        eng.on_event = lambda et, d: captured.append((et, dict(d)))
        eng.notify("chat_event", {"type": "assistant", "content": "Opening Chrome now."})
        self.assertEqual(captured[-1][1]["workspace_type"], "general")
        self.assertEqual(captured[-1][1]["context_id"], "default")

        # Subsequent recorded turn goes to general_default, NOT campaign_elf_hunt
        eng.session_lifecycle.record_turn("assistant", "Opened GitHub in Chrome.")
        self.assertFalse(os.path.exists(os.path.join(self.sessions_dir, "campaign_elf_hunt.json")))

    async def test_session_lifecycle_domain_routing_and_zero_carryover(self):
        mgr = SessionLifecycleManager(
            chats_dir=self.chats_dir,
            game_sessions_dir=self.game_sessions_dir,
        )
        # 1. General chat flushes to data/chats/
        mgr.switch_domain("general", "default", "Desktop Assistant")
        mgr.record_turn("user", "Check my calendar")
        mgr.record_turn("assistant", "No events today.")
        gen_id = mgr.flush_session_to_disk()
        self.assertIsNotNone(gen_id)
        self.assertTrue(os.path.isfile(os.path.join(self.chats_dir, f"{gen_id}.json")))

        # 2. Switching to Game flushes previous, hard-clears turns, and writes ONLY to data/game_sessions/
        mgr.switch_domain("game", "elite_dangerous_64", "Elite Dangerous")
        self.assertEqual(len(mgr.get_raw_turns()), 0)
        self.assertEqual(mgr.last_summary, "")
        mgr.record_turn("user", "Plot route to Sol")
        mgr.record_turn("assistant", "Route plotted to Sol, Commander.")
        game_id = mgr.flush_session_to_disk()
        self.assertIsNotNone(game_id)
        self.assertTrue(os.path.isfile(os.path.join(self.game_sessions_dir, f"{game_id}.json")))
        self.assertFalse(os.path.isfile(os.path.join(self.chats_dir, f"{game_id}.json")))

        # 3. Switching to TTRPG hard-clears turns and NEVER writes to data/chats/
        mgr.switch_domain("campaign", "elf_hunt", "Elf Hunt")
        self.assertEqual(len(mgr.get_raw_turns()), 0)
        mgr.record_turn("user", "Shadow searches Johan's hall")
        mgr.record_turn("assistant", "Shadow spots a ledger on the oak table.")
        self.assertIsNone(mgr.flush_session_to_disk())
        self.assertEqual(len([f for f in os.listdir(self.chats_dir) if "elf_hunt" in f]), 0)

        # 4. TTRPG compactor prompt & framing
        mock_client = MagicMock()
        mock_resp = MagicMock()
        mock_part = MagicMock()
        mock_part.text = "- ACTIVE CAMPAIGN & SCENE LOCATION: Elf Hunt — Johan Petry's Hall"
        mock_part.thought = False
        mock_cand = MagicMock()
        mock_cand.content.parts = [mock_part]
        mock_resp.candidates = [mock_cand]
        mock_client.aio.models.generate_content = AsyncMock(return_value=mock_resp)

        summary = await mgr.generate_session_summary(
            mock_client,
            is_ttrpg_mode=True,
            campaign_title="Elf Hunt",
        )
        sent_prompt = mock_client.aio.models.generate_content.call_args.kwargs["contents"]
        self.assertIn(TTRPG_COMPACTOR_PROMPT, sent_prompt)
        self.assertNotIn(GAME_COMPACTOR_PROMPT, sent_prompt)
        compacted = mgr.build_compacted_instruction("BASE_GM", summary=summary, is_ttrpg_mode=True)
        self.assertIn("ACTIVE TABLETOP CAMPAIGN STATE & GM WORKING MEMORY", compacted)

    def test_stored_chats_excludes_game_and_campaign_and_includes_projects(self):
        # General chat
        with open(os.path.join(self.chats_dir, "session_gen.json"), "w", encoding="utf-8") as f:
            json.dump({
                "session_id": "session_gen",
                "workspace_type": "general",
                "context_id": "default",
                "start_time": 100.0,
                "end_time": 110.0,
                "turns": [{"role": "user", "text": "Hello desktop"}],
            }, f)

        # Project chat mirrored via append_project_chat_turn
        append_project_chat_turn(
            project_id="oppe_policy",
            display_name="OPPE Policy Revision",
            user_text="Review section 4",
            assistant_text="Section 4 updated.",
            chats_dir=self.chats_dir,
        )

        # Legacy leaked game + campaign transcripts inside chats_dir
        with open(os.path.join(self.chats_dir, "session_leaked_game.json"), "w", encoding="utf-8") as f:
            json.dump({
                "session_id": "session_leaked_game",
                "game_id": "elite_dangerous_64",
                "start_time": 200.0,
                "turns": [{"role": "user", "text": "Deploy hardpoints"}],
            }, f)
        with open(os.path.join(self.chats_dir, "session_leaked_ttrpg.json"), "w", encoding="utf-8") as f:
            json.dump({
                "session_id": "session_leaked_ttrpg",
                "workspace_type": "campaign",
                "context_id": "elf_hunt",
                "start_time": 210.0,
                "turns": [{"role": "user", "text": "Cast Eldritch Blast"}],
            }, f)

        stored = list_stored_sessions(chats_dir=self.chats_dir, db_path=self.manifest_db_path)
        sids = {s["session_id"] for s in stored}
        self.assertIn("session_gen", sids)
        self.assertTrue(any(s.startswith("project_oppe_policy_") for s in sids))
        self.assertNotIn("session_leaked_game", sids)
        self.assertNotIn("session_leaked_ttrpg", sids)

        unproc = get_unprocessed_sessions(limit=10, chats_dir=self.chats_dir, db_path=self.manifest_db_path)
        unproc_names = {os.path.basename(p) for p in unproc}
        self.assertNotIn("session_leaked_game.json", unproc_names)
        self.assertNotIn("session_leaked_ttrpg.json", unproc_names)
        self.assertTrue(is_isolated_domain_session({"workspace_type": "campaign"}))
        self.assertTrue(is_isolated_domain_session({"game_id": "elite_dangerous_64"}))
        self.assertFalse(is_isolated_domain_session({"workspace_type": "project", "game_id": ""}))

    def test_reflexion_pauses_in_ttrpg_and_routes_game_facts_only_to_game_mgr(self):
        eng = self._make_stub_engine()
        eng.last_user_turn_timestamp = time.time() - 120.0
        eng.game_mgr.is_game_mode_active.return_value = False
        eng.game_engine.is_game_mode_active.return_value = False
        eng.user_memory = MagicMock()
        eng.user_memory.db_path = self.memory_db_path
        eng.game_mgr.get_game_memories.return_value = []
        eng.game_mgr.get_game_memory_enabled.return_value = True
        eng.game_mgr.add_game_memory.return_value = {"success": True, "duplicate": False}

        reflexion = ReflexionEngine(engine=eng)

        # 1. Idle check returns False while TTRPG session is active
        eng._ttrpg_session_active = True
        self.assertFalse(reflexion._is_engine_idle())
        eng._ttrpg_session_active = False
        self.assertTrue(reflexion._is_engine_idle())

        # 2. Legacy isolated game file placed in chats_dir must NOT write to user_profile.db or chat_index.db
        leaked_chat = os.path.join(self.chats_dir, "session_legacy_ed.json")
        with open(leaked_chat, "w", encoding="utf-8") as f:
            json.dump({
                "session_id": "session_legacy_ed",
                "game_id": "elite_dangerous_64",
                "turns": [
                    {"role": "user", "text": "Dock at Jameson Memorial"},
                    {"role": "assistant", "text": "Docking request granted, Commander."},
                ],
            }, f)

        # 3. Isolated game session in game_sessions_dir writes ONLY to game_mgr.add_game_memory
        game_file = os.path.join(self.game_sessions_dir, "game_elite_dangerous_64_test.json")
        with open(game_file, "w", encoding="utf-8") as f:
            json.dump({
                "session_id": "game_elite_dangerous_64_test",
                "workspace_type": "game",
                "context_id": "elite_dangerous_64",
                "game_id": "elite_dangerous_64",
                "turns": [
                    {"role": "user", "text": "Remember my Panther Clipper carries 1298 tons."},
                    {"role": "assistant", "text": "Logged your Panther Clipper capacity, Commander."},
                ],
            }, f)

        mock_client = MagicMock()
        mock_resp = MagicMock()
        mock_resp.text = json.dumps({
            "game_facts": [
                {"category": "asset", "fact": "Panther Clipper carries 1,298 tons of cargo."}
            ]
        })
        mock_client.models.generate_content.return_value = mock_resp
        reflexion.client = mock_client

        with patch("core.manifest_indexer.get_default_chats_dir", return_value=self.chats_dir), \
             patch("core.manifest_indexer.get_default_db_path", return_value=self.manifest_db_path), \
             patch("core.user_memory.MEMORY_DB_PATH", self.memory_db_path):
            reflexion._process_unindexed_sessions()
            reflexion._process_unindexed_game_sessions(game_sessions_dir=self.game_sessions_dir)

        eng.game_mgr.add_game_memory.assert_called_once()
        self.assertEqual(len(get_all_facts(db_path=self.memory_db_path)), 0)
        with sqlite3.connect(self.manifest_db_path) as conn:
            cnt = conn.execute("SELECT count(*) FROM session_manifests").fetchone()[0]
        self.assertEqual(cnt, 0)

    def test_gui_bridge_end_ttrpg_captures_only_campaign_turns(self):
        eng = self._make_stub_engine()
        eng.game_mgr.is_game_mode_active.return_value = False
        eng.game_engine.is_game_mode_active.return_value = False
        eng.game_mgr.game_mode_enabled = False

        bridge = GuiBridge.__new__(GuiBridge)
        bridge._engine = eng
        bridge.engine = eng
        bridge._config = {}
        bridge._config_lock = MagicMock()
        bridge._config_lock.__enter__ = MagicMock(return_value=None)
        bridge._config_lock.__exit__ = MagicMock(return_value=False)
        bridge._companion_server = None
        bridge._on_engine_event = MagicMock()
        bridge._broadcast_companion_tabs_updated = MagicMock()
        bridge.game_mgr = eng.game_mgr
        bridge.ttrpg_service = eng.ttrpg_service

        # Prior desktop turn must be wiped on entering TTRPG
        eng.session_lifecycle.record_turn("user", "Open my email")
        bridge.set_ttrpg_session_active(True)
        self.assertEqual(len(eng.session_lifecycle.get_raw_turns()), 0)

        # Play two TTRPG turns
        eng.session_lifecycle.record_turn("user", "Shadow inspects the chest")
        eng.session_lifecycle.record_turn("assistant", "Shadow finds a silver key inside.")

        # Ending TTRPG must capture ONLY those 2 campaign turns BEFORE clearing lifecycle
        bridge.set_ttrpg_session_active(False)
        eng.ttrpg_service.auto_summarize_session_to_journal.assert_called_once()
        captured_turns = eng.ttrpg_service.auto_summarize_session_to_journal.call_args[0][0]
        self.assertEqual(len(captured_turns), 2)
        self.assertEqual(captured_turns[0]["content"], "Shadow inspects the chest")
        self.assertEqual(len(eng.session_lifecycle.get_raw_turns()), 0)
        self.assertEqual(eng.get_active_domain(), "general")

    def test_project_runner_allows_search_past_sessions(self):
        self.assertIn("search_past_sessions", PROJECT_AGENT_ALLOWED_TOOLS)

    async def test_project_runner_mirrors_turns_to_stored_chats(self):
        proj_svc = ProjectService(
            base_dir=os.path.join(self.temp_dir, "proj_files"),
            manifest_path=os.path.join(self.temp_dir, "proj_manifest.json"),
        )
        proj_svc.create_project("oppe_test", "OPPE Policy", description="Policy work")
        sess_mgr = SessionManager(sessions_dir=self.sessions_dir)
        sess_mgr.switch_session("project", "oppe_test", "OPPE Policy")

        mock_client = MagicMock()
        mock_part = MagicMock()
        mock_part.text = "Reviewed policy section 2."
        mock_part.thought = False
        mock_cand = MagicMock()
        mock_cand.content.parts = [mock_part]
        mock_resp = MagicMock()
        mock_resp.candidates = [mock_cand]
        mock_resp.function_calls = []
        mock_client.models.generate_content.return_value = mock_resp

        dispatcher = MagicMock()
        dispatcher.get_all_tool_declarations.return_value = []
        runner = ProjectReasoningRunner(
            client_getter=lambda: mock_client,
            config_getter=lambda: {},
            project_service=proj_svc,
            dispatcher=dispatcher,
            session_mgr=sess_mgr,
            notify_fn=lambda et, d: None,
        )

        with patch("core.manifest_indexer.get_default_chats_dir", return_value=self.chats_dir):
            res = await runner.run_turn(project_id="oppe_test", user_text="Summarize section 2")

        self.assertEqual(res["status"], "success")
        stored = list_stored_sessions(chats_dir=self.chats_dir, db_path=self.manifest_db_path)
        self.assertEqual(len(stored), 1)
        self.assertEqual(stored[0]["workspace_type"], "project")
        self.assertEqual(stored[0]["context_id"], "oppe_test")
        self.assertEqual(stored[0]["turn_count"], 2)

    def test_search_past_sessions_skips_isolated_game_and_campaign_files(self):
        from tools.memory_tools import search_past_sessions
        with open(os.path.join(self.chats_dir, "session_game_leak.json"), "w", encoding="utf-8") as f:
            json.dump({
                "session_id": "session_game_leak",
                "workspace_type": "game",
                "game_id": "elite_dangerous_64",
                "turns": [{"role": "user", "text": "Jameson Memorial docking clearance"}],
            }, f)
        with open(os.path.join(self.chats_dir, "session_gen_match.json"), "w", encoding="utf-8") as f:
            json.dump({
                "session_id": "session_gen_match",
                "workspace_type": "general",
                "turns": [{"role": "user", "text": "Jameson Irish whiskey tasting notes"}],
            }, f)

        with patch("core.paths.get_user_data_dir", return_value=self.temp_dir), \
             patch("core.manifest_indexer.get_default_db_path", return_value=self.manifest_db_path):
            os.makedirs(os.path.join(self.temp_dir, "data"), exist_ok=True)
            shutil.copytree(self.chats_dir, os.path.join(self.temp_dir, "data", "chats"), dirs_exist_ok=True)
            out = search_past_sessions("Jameson", db_path=None)
        self.assertIn("session_gen_match", out)
        self.assertNotIn("session_game_leak", out)

    def test_frontend_tab_and_story_bubble_isolation(self):
        app_js = (REPO_ROOT / "ui" / "static" / "app.js").read_text(encoding="utf-8")
        roleplay_js = (REPO_ROOT / "ui" / "static" / "roleplay.js").read_text(encoding="utf-8")

        self.assertNotIn('set_active_workspace("game", "__active__"', app_js)
        self.assertNotIn('set_active_workspace("campaign", "__active__"', app_js)
        self.assertIn("item.workspace_type !== 'campaign'", roleplay_js)
        self.assertIn("ttrpgData.active_campaign", roleplay_js)

    def test_general_desktop_chat_filters_domain_and_tier2_pipeline_tools(self):
        eng = self._make_stub_engine()
        eng.game_mgr.is_game_mode_active.return_value = False
        eng.game_engine.is_game_mode_active.return_value = False
        eng.set_active_workspace("general", "default", "Desktop Assistant")
        decls = [
            {"name": "navigate_browser"},
            {"name": "search_emails"},
            {"name": "delegate_moderate_task"},
            {"name": "delegate_heavy_task"},
            {"name": "export_research_dossier"},
            {"name": "toggle_game_mode"},
            # Should be stripped in General Desktop Chat:
            {"name": "roll_dice"},
            {"name": "manage_party_inventory"},
            {"name": "grant_loot"},
            {"name": "query_game_intel"},
            {"name": "plot_cargo_vector"},
            {"name": "save_game_trigger"},
            {"name": "save_project_artifact"},
            {"name": "compile_presentation_bundle"},
            {"name": "upload_pptx_to_google_slides"},
        ]
        filtered_names = {d["name"] for d in eng._filter_tools_for_workspace(decls)}
        self.assertEqual(
            filtered_names,
            {
                "navigate_browser",
                "search_emails",
                "delegate_moderate_task",
                "delegate_heavy_task",
                "export_research_dossier",
                "toggle_game_mode",
            },
        )


if __name__ == "__main__":
    unittest.main()
