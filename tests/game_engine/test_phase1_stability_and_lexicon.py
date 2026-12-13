"""Unit tests for Phase 1 silent bug fixes, voice-hijack guardrails, and self-learning STT lexicon."""

import asyncio
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from core.engine import SolenethEngine
from core.game_engine import GameEngine
from core.game_macro_runner import MacroRunner
from core.game_manager import GameManager, _save_atomic
from core.local_stt import _resolve_stt_model_dir, apply_game_stt_corrections
from tools.dispatcher import ToolDispatcher
from tools.game_tools import register_game_tools
from ui.vr_overlay_manager import parse_vr_hud_voice_command


class TestPhase1SilentBugs(unittest.TestCase):
    def setUp(self):
        os.environ["SOLENETH_TESTING"] = "1"

    def test_elite_extension_start_runs_past_capabilities_and_xeno_kwargs(self):
        from assets.game_modules.elite_dangerous import extension as ed_ext

        self.assertTrue(hasattr(ed_ext, "threading"))
        ext = ed_ext.EliteDangerousExtension()
        self.assertTrue(hasattr(ext, "_read_modules_info_capabilities"))

        fake_gm = MagicMock()
        fake_gm.get_profile.return_value = {"journal_dir": ""}
        fake_gm.active_telemetry_adapter = None
        fake_gm.ed_plotter = MagicMock()
        fake_gm.eddn_worker = MagicMock()
        fake_gm.ed_journal_indexer = MagicMock()
        fake_gm.ed_journal_indexer.db_path = ""

        with patch.object(ed_ext, "EliteCalloutsEngine") as mock_callouts_cls, \
             patch.object(ed_ext, "AmbientRadioEngine") as mock_radio_cls, \
             patch.object(ext.bgs_powerplay, "seed_from_journal_dir"):
            ext.start(fake_gm, engine=MagicMock())

        mock_radio_cls.assert_called_once()
        mock_callouts_cls.assert_called_once()
        mock_callouts_cls.return_value.start.assert_called_once()

        # Verify Xeno survey Bridge action passes source_system / destination_system
        mock_plotter = MagicMock()
        mock_plotter.plot_xeno_survey.return_value = {"ok": True, "route": []}
        ext.plotter = mock_plotter
        fake_gm.ed_plotter = mock_plotter
        res = ext.handle_bridge_action(
            "plot_spansh_route",
            {"route_type": "xeno", "source": "Sol", "destination": "Colonia"},
            game_manager=fake_gm,
        )
        self.assertTrue(res["ok"])
        kwargs = mock_plotter.plot_xeno_survey.call_args.kwargs
        self.assertEqual(kwargs.get("source_system"), "Sol")
        self.assertEqual(kwargs.get("destination_system"), "Colonia")
        self.assertNotIn("source", kwargs)
        self.assertNotIn("destination", kwargs)

    def test_local_stt_model_dir_and_single_pass_non_recursive_rewrite(self):
        # _resolve_stt_model_dir must import cleanly with no ImportError warnings
        with patch("core.local_stt.logger.warning") as mock_warn:
            mdir = _resolve_stt_model_dir()
        self.assertIsNotNone(mdir)
        mock_warn.assert_not_called()

        # Single-pass alternation must not recursively mutate "super cruise" when "cruise" is also present
        corrections = {
            "super cruise": "supercruise",
            "cruise": "enter supercruise",
            "friendship drive": "frame shift drive",
        }
        self.assertEqual(apply_game_stt_corrections("super cruise now", corrections), "supercruise now")
        self.assertEqual(
            apply_game_stt_corrections("Engage friendship drive!", corrections),
            "Engage frame shift drive!",
        )

    def test_learned_ui_recipes_persist_and_active_telemetry_recall_and_save_atomic(self):
        with tempfile.TemporaryDirectory() as tmp:
            prof_path = os.path.join(tmp, "games.json")
            with open(prof_path, "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "active_profile": "space_sim",
                        "profiles": {
                            "space_sim": {
                                "display_name": "Space Sim",
                                "keybinds": {},
                                "sequences": {
                                    "dock_seq": {
                                        "steps": [{"action": "ui_task", "goal": "request docking"}]
                                    }
                                },
                                "game_memories": [
                                    {
                                        "id": "m_ship",
                                        "category": "asset",
                                        "fact": "Corvette Whisper runs cargo in Sol.",
                                        "source": "reflexion",
                                        "pinned": False,
                                        "ephemeral": False,
                                        "timestamp": 1.0,
                                    },
                                    *[
                                        {
                                            "id": f"m_{i}",
                                            "category": "preference",
                                            "fact": f"Pref_{i} alpha beta gamma",
                                            "source": "reflexion",
                                            "pinned": False,
                                            "ephemeral": False,
                                            "timestamp": float(i + 2),
                                        }
                                        for i in range(30)
                                    ],
                                ],
                            }
                        },
                    },
                    f,
                )

            gm = GameManager(profiles_path=prof_path)
            self.assertIs(gm.macro_runner._game_manager, gm)

            # Tier B contextual recall via active_telemetry_adapter
            adapter = MagicMock()
            adapter.get_live_state.return_value = {"ship": "Whisper", "system": "Sol"}
            gm.active_telemetry_adapter = adapter
            selected, _ = gm.select_game_memories_for_prompt("space_sim", max_core=25, max_contextual=8)
            self.assertIn("Corvette Whisper runs cargo in Sol.", {m["fact"] for m in selected})

            # MacroRunner persists learned_ui_recipes via _save_profiles()
            fake_nav = MagicMock()
            fake_nav.complete_ui_task.return_value = {
                "status": "verified_done",
                "learned_recipe": {"actions": [{"action": "KEYS", "keys": ["1"]}]},
            }
            with patch("core.game_nav.UniversalGameNavigator", return_value=fake_nav):
                seq_res = gm.macro_runner._run_sequence(
                    "dock_seq",
                    {"steps": [{"action": "ui_task", "goal": "request docking"}], "sync": True},
                    gm.get_profile("space_sim"),
                    {},
                    vision_client=MagicMock(),
                )
            self.assertEqual(seq_res["status"], "executed")
            gm_reloaded = GameManager(profiles_path=prof_path)
            self.assertIn("request docking", gm_reloaded.get_profile("space_sim").get("learned_ui_recipes", {}))

            # _save_atomic returns False on write error and add/delete_stt_lexicon_entry propagate failure + rollback
            with patch("builtins.open", side_effect=OSError("disk full")):
                self.assertFalse(_save_atomic(os.path.join(tmp, "fail.json"), {"a": 1}))
            with patch.object(gm, "_save_profiles", return_value=False):
                bad_add = gm.add_stt_lexicon_entry("space_sim", "docking request", "request docking")
                self.assertFalse(bad_add["success"])
                self.assertNotIn("docking request", gm.get_profile("space_sim").get("stt_corrections", {}))

                gm.get_profile("space_sim").setdefault("stt_corrections", {})["old phrase"] = {
                    "corrected": "target phrase",
                    "source": "manual",
                }
                bad_del = gm.delete_stt_lexicon_entry("space_sim", "old phrase")
                self.assertFalse(bad_del["success"])
                self.assertIn("old phrase", gm.get_profile("space_sim")["stt_corrections"])
            gm.close()

    def test_dispatcher_heavy_task_blocked_in_game_mode(self):
        with patch("core.engine.DesktopNotificationWatcher", return_value=MagicMock()), \
             patch("core.engine.LiveStreamService", return_value=MagicMock()), \
             patch("core.engine.SteamService", return_value=MagicMock()), \
             patch("core.engine.GameEngine", return_value=MagicMock()):
            eng = SolenethEngine(config_getter=lambda: {})
        self.assertIs(eng.dispatcher.game_engine, eng.game_engine)
        eng.game_engine.is_game_mode_active.return_value = True
        eng.dispatcher.genai_client = MagicMock()

        res = asyncio.run(
            eng.dispatcher.execute_heavy_task(
                task_type="research_dossier",
                title="Test",
                instructions="Test",
            )
        )
        self.assertEqual(res["status"], "blocked_in_game_mode")


class TestPhase1VoiceHijackGuardrails(unittest.TestCase):
    def setUp(self):
        os.environ["SOLENETH_TESTING"] = "1"
        self.tmpdir = tempfile.TemporaryDirectory()
        self.prof_path = os.path.join(self.tmpdir.name, "games.json")
        with open(self.prof_path, "w", encoding="utf-8") as f:
            json.dump(
                {
                    "active_profile": "space_sim",
                    "profiles": {
                        "space_sim": {
                            "display_name": "Space Sim",
                            "guidance_level": "companion",
                            "navigation_mode": "controller",
                            "input_mode": "autonomous",
                            "keybinds": {
                                "left panel": {
                                    "key": "1",
                                    "aliases": ["navigation panel"],
                                    "description": "Focus Left Panel",
                                },
                                "combat mode": {
                                    "key": "m",
                                    "description": "Toggle Combat Mode",
                                },
                            },
                            "sequences": {},
                        }
                    },
                },
                f,
            )
        self.ge = GameEngine(profiles_path=self.prof_path)
        self.ge.manager.game_mode_enabled = True
        self.ge.manager.user_override_game_mode = True
        self.ge.manager.ed_plotter = MagicMock()
        self.ge.manager.ed_plotter.get_active_route_info.return_value = {
            "route_type": "neutron",
            "total_hops": 5,
            "current_hop_index": 1,
        }
        self.ge.manager.active_telemetry_adapter = MagicMock()
        self.ge.manager.active_telemetry_adapter.get_live_state.return_value = {
            "cargo_manifest": [{"name": "gold", "count": 4}],
            "cargo_used": 4,
            "cargo_capacity": 64,
            "station": "Marusek Hub",
            "star_system": "LP 45-128",
            "docked": True,
        }

    def tearDown(self):
        self.ge.stop()
        self.tmpdir.cleanup()

    def test_tier_control_ignored_in_game_mode_for_element_phrases(self):
        with patch("core.engine.DesktopNotificationWatcher", return_value=MagicMock()), \
             patch("core.engine.LiveStreamService", return_value=MagicMock()), \
             patch("core.engine.SteamService", return_value=MagicMock()), \
             patch("core.engine.GameEngine", return_value=MagicMock()):
            eng = SolenethEngine(config_getter=lambda: {})
        eng.game_engine.is_game_mode_active.return_value = True

        self.assertIsNone(eng.parse_tier_control_command("use hydrogen"))
        self.assertIsNone(eng.parse_tier_control_command("switch to neon"))
        self.assertIsNone(eng.parse_tier_control_command("use carbon for synthesis"))
        self.assertIsNotNone(eng.parse_tier_control_command("switch model to hydrogen for this next task"))

        # Outside Game Mode, normal tier switching works
        eng.game_engine.is_game_mode_active.return_value = False
        self.assertIsNotNone(eng.parse_tier_control_command("switch to neon"))

    def test_vr_hud_protects_combat_mode_and_interrogatives(self):
        self.assertIsNone(parse_vr_hud_voice_command("combat mode"))
        self.assertIsNone(parse_vr_hud_voice_command("Why is my HUD so dim?"))
        self.assertIsNone(parse_vr_hud_voice_command("Is my HUD too dim?"))

        self.assertEqual(parse_vr_hud_voice_command("hud combat mode")["preset_name"], "combat")
        self.assertEqual(parse_vr_hud_voice_command("vr combat mode")["preset_name"], "combat")
        self.assertEqual(parse_vr_hud_voice_command("Docked mode")["preset_name"], "docked")
        self.assertLess(parse_vr_hud_voice_command("make the HUD more transparent")["deltas"]["d_opacity"], 0.0)

    def test_navigation_panel_hits_bound_keybind_not_tab_switch(self):
        with patch("tools.os_controls.send_directinput_key") as mock_key:
            res = self.ge.intercept_voice_turn("navigation panel")
        self.assertTrue(res.handled)
        self.assertEqual(res.action_type, "fast_path_macro")
        mock_key.assert_called_once_with("1")

    def test_unanchored_conversational_queries_reach_llm(self):
        bypass_phrases = [
            "Should I disable game mode to check email?",
            "Record that station in my scratchpad",
            "What is the best map navigation mode?",
            "I want the next neutron star to be scoopable, check our fuel first",
            "Check my cargo and tell me where to sell it",
            "What does this station sell?",
        ]
        for phrase in bypass_phrases:
            res = self.ge.intercept_voice_turn(phrase)
            self.assertFalse(res.handled, f"Phrase unexpectedly hijacked: {phrase!r} -> {res.action_type}")

        # Direct status readout & imperative controls still work
        self.assertEqual(self.ge._classify_telemetry_data_pop("check my cargo"), "cargo")
        self.assertTrue(self.ge._match_next_hop_voice_command("next hop"))
        res_mode = self.ge.intercept_voice_turn("disable game mode")
        self.assertTrue(res_mode.handled)
        self.assertEqual(res_mode.action_type, "mode_toggle")

    def test_live_websocket_partial_chunk_does_not_fire_before_finalized(self):
        with patch("core.engine.DesktopNotificationWatcher", return_value=MagicMock()), \
             patch("core.engine.LiveStreamService", return_value=MagicMock()), \
             patch("core.engine.SteamService", return_value=MagicMock()), \
             patch("core.engine.GameEngine", return_value=self.ge):
            eng = SolenethEngine(config_getter=lambda: {})

        async def _run():
            # Simulate a live session emitting an incomplete partial chunk followed by finalized model_turn
            session = MagicMock()
            chunk1 = SimpleNamespace(
                tool_call=None,
                session_resumption_update=None,
                go_away=None,
                server_content=SimpleNamespace(
                    input_transcription=SimpleNamespace(text="combat", finished=False),
                    model_turn=None,
                    output_transcription=None,
                    grounding_metadata=None,
                    turn_complete=False,
                    interrupted=False,
                ),
            )
            chunk2 = SimpleNamespace(
                tool_call=None,
                session_resumption_update=None,
                go_away=None,
                server_content=SimpleNamespace(
                    input_transcription=SimpleNamespace(text=" mode question?", finished=False),
                    model_turn=SimpleNamespace(parts=[]),
                    output_transcription=None,
                    grounding_metadata=None,
                    turn_complete=True,
                    interrupted=False,
                ),
            )

            async def _recv():
                yield chunk1
                yield chunk2
                eng.is_running = False

            session.receive = _recv
            eng.is_running = True
            eng.session = session

            with patch.object(self.ge, "intercept_voice_turn_async", wraps=self.ge.intercept_voice_turn_async) as spy_intercept:
                await eng._async_receive_loop(session, kill_phrase="cancel", agent_name="Soleneth")

            # Must NOT have fired on partial chunk1 ("combat"); called once on finalized "combat mode question?"
            self.assertEqual(spy_intercept.call_count, 1)
            self.assertEqual(spy_intercept.call_args[0][0], "combat mode question?")

        asyncio.run(_run())


class TestPhase1SelfLearningLexicon(unittest.TestCase):
    def setUp(self):
        os.environ["SOLENETH_TESTING"] = "1"
        self.tmpdir = tempfile.TemporaryDirectory()
        self.prof_path = os.path.join(self.tmpdir.name, "games.json")
        with open(self.prof_path, "w", encoding="utf-8") as f:
            json.dump(
                {
                    "active_profile": "space_sim",
                    "profiles": {
                        "space_sim": {
                            "display_name": "Space Sim",
                            "keybinds": {
                                "frame shift drive": {
                                    "key": "j",
                                    "aliases": ["engage fsd", "jump"],
                                    "description": "Toggle Drive",
                                },
                                "request docking": {
                                    "key": "d",
                                    "aliases": [],
                                    "description": "Docking",
                                },
                            },
                            "sequences": {},
                            "stt_corrections_suppressed": ["friendship drive"],
                        }
                    },
                },
                f,
            )
        self.gm = GameManager(profiles_path=self.prof_path)

    def tearDown(self):
        self.gm.close()
        self.tmpdir.cleanup()

    def test_learn_stt_alias_tool_validation_unsuppression_and_hot_reload(self):
        self.assertIn("learn_stt_alias", GameEngine.CORE_GAME_TOOL_NAMES)
        dispatcher = ToolDispatcher()
        tools = register_game_tools(dispatcher, self.gm)
        self.assertIn("learn_stt_alias", tools)

        # Un-suppresses matching entry, persists atomically, and hot-reloads immediately
        ok = tools["learn_stt_alias"](heard_phrase="friendship drive", corrected_phrase="frame shift drive")
        self.assertEqual(ok["status"], "success")
        self.assertNotIn("friendship drive", self.gm.get_profile("space_sim").get("stt_corrections_suppressed", []))
        merged = self.gm.get_merged_stt_corrections("space_sim")
        self.assertEqual(merged.get("friendship drive"), "frame shift drive")
        self.assertEqual(apply_game_stt_corrections("engage friendship drive", merged), "engage frame shift drive")

        # Rejects stop-words and high-collision single-word fragments
        stop_err = tools["learn_stt_alias"](heard_phrase="check", corrected_phrase="request docking")
        self.assertEqual(stop_err["status"], "error")
        coll_err = tools["learn_stt_alias"](heard_phrase="shift", corrected_phrase="frame shift drive")
        self.assertEqual(coll_err["status"], "error")
        long_err = tools["learn_stt_alias"](heard_phrase="one two three four five six seven", corrected_phrase="frame shift drive")
        self.assertEqual(long_err["status"], "error")

    def test_auto_learn_canonical_alias_45s_ttl_and_compound_turn(self):
        # Simulate 30s elapsed (passes 45s TTL) + LLM invoking short alias "engage fsd" for "engage fsd drive" -> canonical match
        self.gm.set_last_voice_utterance("engage effessdee")
        raw, _, seq = self.gm._last_voice_utterance
        self.gm._last_voice_utterance = (raw, time.time() - 30.0, seq)

        # Spoken mishearing close to canonical phrase "frame shift drive" while LLM invoked alias "engage fsd"
        self.gm.set_last_voice_utterance("french shift drive")
        raw2, _, seq2 = self.gm._last_voice_utterance
        self.gm._last_voice_utterance = (raw2, time.time() - 30.0, seq2)
        learned = self.gm.maybe_auto_learn_from_last_utterance("space_sim", "engage fsd")
        self.assertIsNotNone(learned)
        self.assertEqual(learned["corrected"], "frame shift drive")
        # _last_voice_utterance is preserved for compound multi-tool turns
        self.assertIsNotNone(self.gm._last_voice_utterance)

    def test_live_elite_profile_cleaned_of_cruise_and_bulk_suppression(self):
        from tests._helpers import REPO_ROOT
        live_ed = REPO_ROOT / "data" / "games" / "elite_dangerous_64.json"
        if not live_ed.is_file():
            self.skipTest("elite_dangerous_64.json not present")
        data = json.loads(live_ed.read_text(encoding="utf-8"))
        self.assertNotIn("cruise", data.get("stt_corrections", {}))
        self.assertEqual(data.get("stt_corrections_suppressed", []), [])


if __name__ == "__main__":
    unittest.main()
