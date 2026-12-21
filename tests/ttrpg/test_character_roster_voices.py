"""
Unit tests for Phase 1 Multi-Voice Character Roster, Custom TTS Accents,
Direct Addressing, Deterministic Trigger Routing, and Hybrid Pipeline Isolation.
"""

import asyncio
import json
import os
import tempfile
import unittest
from collections import OrderedDict
from unittest.mock import AsyncMock, MagicMock, patch

from core.engine import (
    Engine,
    parse_character_roster_tag,
    parse_character_roster_segments,
    GEMINI_VOICES,
    ACCENT_DIRECTIVES,
)
from core.game_manager import GameManager
from core.gui_bridge import GuiBridge


class TestCharacterRosterVoices(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.profiles_path = os.path.join(self._tmp.name, "game_profiles.json")
        self.games_dir = os.path.join(self._tmp.name, "games")
        os.makedirs(self.games_dir, exist_ok=True)
        seed = {
            "active_profile": "elite_dangerous",
            "profiles": {
                "elite_dangerous": {
                    "game_id": "elite_dangerous",
                    "display_name": "Elite Dangerous",
                    "module_id": "elite_dangerous",
                    "copilot_vibe": "witty",
                    "copilot_personality": "Single vibe default persona",
                    "confirmation_level": "silent",
                    "process_name": "EliteDangerous64.exe",
                },
                "generic_rpg": {
                    "game_id": "generic_rpg",
                    "display_name": "Generic Fantasy RPG",
                    "module_id": "generic_rpg_nonexistent",
                    "copilot_vibe": "tactical",
                    "process_name": "GenericRPG.exe",
                },
            },
        }
        with open(self.profiles_path, "w", encoding="utf-8") as f:
            json.dump(seed, f)
        self.gm = GameManager(profiles_path=self.profiles_path, games_dir=self.games_dir)

    def tearDown(self):
        try:
            if getattr(self.gm, "active_telemetry_adapter", None) and hasattr(self.gm.active_telemetry_adapter, "stop"):
                self.gm.active_telemetry_adapter.stop()
        except Exception:
            pass
        try:
            self._tmp.cleanup()
        except Exception:
            pass

    def test_default_disabled_and_module_hydration(self):
        # Default must be False (single Co-Pilot Vibe by default)
        self.assertFalse(self.gm.is_character_roster_enabled("elite_dangerous"))

        # Hydrates 4 characters from elite_dangerous module
        ed_roster = self.gm.get_character_roster("elite_dangerous")
        self.assertEqual(len(ed_roster), 4)
        ids = [m["id"] for m in ed_roster]
        self.assertEqual(ids, ["first_officer", "navigation", "tactical", "science"])
        primary = next(m for m in ed_roster if m["is_primary"])
        self.assertEqual(primary["id"], "first_officer")
        self.assertEqual(primary["voice"], "Sulafat")
        self.assertEqual(primary["accent"], "british")

        # Generic module without default_character_roster hydrates to []
        gen_roster = self.gm.get_character_roster("generic_rpg")
        self.assertEqual(gen_roster, [])

    def test_crud_single_primary_invariant_and_empty_persistence(self):
        # Add custom character Seraphina marked primary -> demotes First Officer
        res = self.gm.save_character_roster_member(
            "elite_dangerous",
            {
                "name": "Seraphina",
                "position": "Chief Navigator",
                "voice": "Aoede",
                "accent": "Welsh",
                "voice_pace": "rapid",
                "misc": "Witty and charming",
                "triggers": ["route", "exploration"],
                "is_primary": True,
            },
        )
        self.assertTrue(res["success"])
        roster = res["roster"]
        primaries = [m for m in roster if m["is_primary"]]
        self.assertEqual(len(primaries), 1)
        self.assertEqual(primaries[0]["name"], "Seraphina")
        self.assertEqual(primaries[0]["voice_pace"], "rapid")

        # Verify Engine honors enabled primary Roster member's voice_pace
        eng = MagicMock(spec=Engine)
        eng.game_mgr = self.gm
        eng.config_getter = lambda: {"voice_pace": "relaxed", "api": {"voice_pace": "relaxed"}}
        eng._get_active_roster_game_id = lambda: "elite_dangerous"
        eng._resolve_active_game_primary_pace = Engine._resolve_active_game_primary_pace.__get__(eng, Engine)
        eng.get_voice_pace = Engine.get_voice_pace.__get__(eng, Engine)
        self.gm.set_character_roster_enabled("elite_dangerous", True)
        self.assertEqual(eng.get_voice_pace(), "rapid")
        self.gm.set_character_roster_enabled("elite_dangerous", False)
        self.assertEqual(eng.get_voice_pace(), "relaxed")

        # Delete current primary -> promotes fallback character
        del_res = self.gm.delete_character_roster_member("elite_dangerous", primaries[0]["id"])
        self.assertTrue(del_res["success"])
        new_primaries = [m for m in del_res["roster"] if m["is_primary"]]
        self.assertEqual(len(new_primaries), 1)
        self.assertEqual(new_primaries[0]["id"], "first_officer")

        # Delete all remaining characters -> empty list persists and does NOT re-hydrate
        for m in list(del_res["roster"]):
            self.gm.delete_character_roster_member("elite_dangerous", m["id"])
        self.assertEqual(self.gm.get_character_roster("elite_dangerous"), [])

    def test_copilot_vibe_override_and_confirmation_preservation(self):
        self.gm.set_game_mode(True, user_explicit=True)

        # Disabled -> Co-Pilot Vibe active, Character Roster absent, Silent confirmation preserved
        ctx_off = self.gm.get_active_game_context(include_live_telemetry=False)
        self.assertIn("VOICE & VIBE — WITTY & ENGAGING", ctx_off)
        self.assertIn("Single vibe default persona", ctx_off)
        self.assertIn("ACTION CONFIRMATION LEVEL — SILENT", ctx_off)
        self.assertNotIn("CHARACTER ROSTER (MULTI-VOICE COMPANIONS)", ctx_off)

        # Enabled -> Co-Pilot Vibe turned off, Character Roster active, Silent confirmation STILL preserved
        self.gm.set_character_roster_enabled("elite_dangerous", True)
        ctx_on = self.gm.get_active_game_context(include_live_telemetry=False)
        self.assertNotIn("VOICE & VIBE — WITTY & ENGAGING", ctx_on)
        self.assertNotIn("Single vibe default persona", ctx_on)
        self.assertIn("ACTION CONFIRMATION LEVEL — SILENT", ctx_on)
        self.assertIn("CHARACTER ROSTER (MULTI-VOICE COMPANIONS)", ctx_on)
        self.assertIn("[CHAR:<id>]", ctx_on)

    def test_tag_parsing_and_stripping(self):
        self.gm.set_character_roster_enabled("elite_dangerous", True)
        char_id, clean = parse_character_roster_tag("[CHAR:navigation] Next waypoint locked.")
        self.assertEqual(char_id, "navigation")
        self.assertEqual(clean, "Next waypoint locked.")

        resolved = self.gm.resolve_roster_character("elite_dangerous", char_id=char_id)
        self.assertIsNotNone(resolved)
        self.assertEqual(resolved["voice"], "Achernar")
        self.assertEqual(resolved["accent"], "default")

        role_id, role_clean = parse_character_roster_tag("  [ROLE:tactical]   Shields holding at 80%.")
        self.assertEqual(role_id, "tactical")
        self.assertEqual(role_clean, "Shields holding at 80%.")
        resolved_tac = self.gm.resolve_roster_character("elite_dangerous", char_id=role_id)
        self.assertEqual(resolved_tac["voice"], "Charon")
        self.assertEqual(resolved_tac["accent"], "irish")

        none_id, untouched = parse_character_roster_tag("Plain text without tag.")
        self.assertIsNone(none_id)
        self.assertEqual(untouched, "Plain text without tag.")

    def test_direct_addressing_and_deterministic_trigger_routing(self):
        self.gm.set_character_roster_enabled("elite_dangerous", True)
        # Update first_officer name to Seraphina
        fo = next(m for m in self.gm.get_character_roster("elite_dangerous") if m["id"] == "first_officer")
        fo["name"] = "Seraphina"
        self.gm.save_character_roster_member("elite_dangerous", fo)

        # Direct addressing
        m_sera = self.gm.resolve_roster_character("elite_dangerous", user_text="Seraphina, check status")
        self.assertEqual(m_sera["id"], "first_officer")

        m_tac = self.gm.detect_addressed_roster_character("elite_dangerous", "Hey Tactical, report targets")
        self.assertIsNotNone(m_tac)
        self.assertEqual(m_tac["id"], "tactical")

        self.assertIsNone(self.gm.detect_addressed_roster_character("elite_dangerous", "Plot a route to Colonia"))

        # Deterministic trigger routing (zero LLM calls)
        m_fuel = self.gm.resolve_roster_character("elite_dangerous", topic_hint="Low fuel scoop warning")
        self.assertEqual(m_fuel["id"], "navigation")
        self.assertEqual(m_fuel["voice"], "Achernar")

        m_shields = self.gm.resolve_roster_character("elite_dangerous", topic_hint="shields under fire")
        self.assertEqual(m_shields["id"], "tactical")
        self.assertEqual(m_shields["voice"], "Charon")

        m_bio = self.gm.resolve_roster_character("elite_dangerous", topic_hint="exobiology scan complete")
        self.assertEqual(m_bio["id"], "science")
        self.assertEqual(m_bio["voice"], "Despina")

    def test_hybrid_live_config_and_tts_lru_cache_eviction(self):
        cfg = {
            "tts_voice": "Aoede",
            "voice_accent": "default",
            "api": {"voice_name": "Aoede", "voice_accent": "default", "tts_model_id": "gemini-live-native"},
            "ui": {},
            "audio": {},
        }
        engine = Engine(config_getter=lambda: cfg)
        engine.game_engine = MagicMock()
        engine.game_engine.is_game_mode_active.return_value = True
        engine.game_mgr = self.gm

        # Roster disabled -> uses global voice (Aoede)
        live_off = engine._build_live_config(system_instruction_text="BASE")
        self.assertEqual(live_off.speech_config.voice_config.prebuilt_voice_config.voice_name, "Aoede")

        # Roster enabled -> uses primary character voice (Sulafat) & British language code (en-GB)
        self.gm.set_character_roster_enabled("elite_dangerous", True)
        live_on = engine._build_live_config(system_instruction_text="BASE")
        self.assertEqual(live_on.speech_config.voice_config.prebuilt_voice_config.voice_name, "Sulafat")
        self.assertEqual(live_on.speech_config.language_code, "en-GB")

        # Outside Game Mode -> unaffected, uses global voice (Aoede)
        engine.game_engine.is_game_mode_active.return_value = False
        self.gm.set_game_mode(False, user_explicit=True)
        live_outside = engine._build_live_config(system_instruction_text="BASE")
        self.assertEqual(live_outside.speech_config.voice_config.prebuilt_voice_config.voice_name, "Aoede")

        # Test bounded LRU cache eviction (max size 4)
        evicted_contexts = []

        def _make_fake_ctx(label):
            ctx = MagicMock()
            sess = MagicMock()

            async def _aenter():
                return sess

            async def _aexit(*args):
                evicted_contexts.append(label)

            ctx.__aenter__ = AsyncMock(side_effect=_aenter)
            ctx.__aexit__ = AsyncMock(side_effect=_aexit)
            return ctx

        fake_client = MagicMock()
        created = []

        def _fake_connect(model=None, config=None):
            v = config.speech_config.voice_config.prebuilt_voice_config.voice_name
            created.append(v)
            return _make_fake_ctx(v)

        fake_client.aio.live.connect.side_effect = _fake_connect
        engine._tts_live_cache_max = 3

        async def _exercise_lru():
            await engine._prewarm_tts_live_session(fake_client, "Sulafat", "british")
            await engine._prewarm_tts_live_session(fake_client, "Achernar", "default")
            await engine._prewarm_tts_live_session(fake_client, "Charon", "irish")
            # Touch Sulafat so Achernar becomes oldest
            await engine._prewarm_tts_live_session(fake_client, "Sulafat", "british")
            # Adding 4th voice (Despina) should evict Achernar while keeping 3 warm sessions
            await engine._prewarm_tts_live_session(fake_client, "Despina", "scottish")
            self.assertEqual(len(engine._tts_live_cache), 3)
            self.assertEqual(evicted_contexts, ["Achernar"])
            await engine._close_tts_live_session()
            self.assertEqual(len(engine._tts_live_cache), 0)

        asyncio.run(_exercise_lru())

    def test_gui_bridge_roster_and_voices_endpoints(self):
        mock_engine = MagicMock()
        mock_engine.is_running = False
        bridge = GuiBridge(engine=mock_engine)
        bridge.game_mgr = self.gm

        va = bridge.get_tts_voices_and_accents()
        self.assertTrue(va["success"])
        self.assertEqual(len(va["voices"]), len(GEMINI_VOICES))
        self.assertEqual(va["accents"], list(ACCENT_DIRECTIVES.keys()))

        res_get = bridge.get_game_character_roster("elite_dangerous")
        self.assertTrue(res_get["success"])
        self.assertFalse(res_get["enabled"])
        self.assertFalse(res_get["crew_banter_enabled"])
        self.assertEqual(len(res_get["roster"]), 4)

        res_en = bridge.set_game_character_roster_enabled("elite_dangerous", True)
        self.assertTrue(res_en["success"])
        self.assertTrue(res_en["enabled"])

        # Enabling Crew Banter is independent of Economy Mode
        res_cb = bridge.set_game_crew_banter_enabled("elite_dangerous", True)
        self.assertTrue(res_cb["success"])
        self.assertTrue(res_cb["crew_banter_enabled"])
        self.assertFalse(res_cb["economy_mode"])
        roster_state = bridge.get_game_character_roster("elite_dangerous")
        self.assertTrue(roster_state["crew_banter_enabled"])
        self.assertFalse(roster_state["economy_mode"])

        # Toggling Economy Mode ON then OFF leaves Crew Banter and Character Roster enabled
        res_ec_on = bridge.set_game_economy_mode("elite_dangerous", True)
        self.assertTrue(res_ec_on["success"])
        self.assertTrue(res_ec_on["economy_mode"])
        self.assertTrue(res_ec_on["crew_banter_enabled"])
        res_ec_off = bridge.set_game_economy_mode("elite_dangerous", False)
        self.assertTrue(res_ec_off["success"])
        self.assertFalse(res_ec_off["economy_mode"])
        self.assertTrue(res_ec_off["crew_banter_enabled"])
        self.assertTrue(self.gm.is_character_roster_enabled("elite_dangerous"))
        self.assertTrue(self.gm.is_crew_banter_enabled("elite_dangerous"))

    def test_crew_banter_toggle_and_multi_segment_parsing(self):
        # Default False; requires roster enabled + >= 2 enabled characters (works even with Economy Mode OFF)
        self.assertFalse(self.gm.is_crew_banter_enabled("elite_dangerous"))
        self.assertFalse(self.gm.get_economy_mode("elite_dangerous"))
        self.gm.set_crew_banter_enabled("elite_dangerous", True)
        self.assertFalse(self.gm.is_crew_banter_enabled("elite_dangerous"))  # roster still off

        self.gm.set_character_roster_enabled("elite_dangerous", True)
        self.assertTrue(self.gm.is_crew_banter_enabled("elite_dangerous"))
        self.assertFalse(self.gm.get_economy_mode("elite_dangerous"))

        directive_on = self.gm.build_character_roster_directive("elite_dangerous", include_crew_banter=True)
        self.assertIn("CREW BANTER (ENABLED)", directive_on)

        # Full Live interactive safeguard omits Crew Banter from interactive prompt
        directive_live = self.gm.build_character_roster_directive("elite_dangerous", include_crew_banter=False)
        self.assertNotIn("CREW BANTER (ENABLED)", directive_live)

        self.gm.set_crew_banter_enabled("elite_dangerous", False)
        directive_off = self.gm.build_character_roster_directive("elite_dangerous")
        self.assertNotIn("CREW BANTER (ENABLED)", directive_off)

        # Inline voice-routing note exists in UI and reflects decoupled behavior
        from pathlib import Path
        html = Path("ui/static/index.html").read_text(encoding="utf-8")
        self.assertIn('id="roster-economy-voice-note"', html)
        self.assertNotIn("enabling Crew Banter turns Economy Mode ON", html)

        # Multi-speaker banter parsing + distinct voice/accent resolution
        sample_lore = (
            "[CHAR:first_officer] Did you know Lakon built that canopy frame for survey rigs first?\n"
            "[CHAR:science] Indeed, the wide viewport maximizes planetary optical telemetry."
        )
        segs_lore = parse_character_roster_segments(sample_lore)
        self.assertEqual(len(segs_lore), 2)
        self.assertEqual(segs_lore[0][0], "first_officer")
        self.assertEqual(segs_lore[1][0], "science")

        c1 = self.gm.resolve_roster_character("elite_dangerous", char_id=segs_lore[0][0])
        c2 = self.gm.resolve_roster_character("elite_dangerous", char_id=segs_lore[1][0])
        self.assertEqual((c1["voice"], c1["accent"]), ("Sulafat", "british"))
        self.assertEqual((c2["voice"], c2["accent"]), ("Despina", "scottish"))

        sample_pol = (
            "[CHAR:first_officer] Federation patrols are tightening around the border.\n"
            "[CHAR:tactical] Let them try—hardpoints are calibrated and shields are hot."
        )
        segs_pol = parse_character_roster_segments(sample_pol)
        self.assertEqual([s[0] for s in segs_pol], ["first_officer", "tactical"])
        c_tac = self.gm.resolve_roster_character("elite_dangerous", char_id=segs_pol[1][0])
        self.assertEqual((c_tac["voice"], c_tac["accent"]), ("Charon", "irish"))

    def test_chitchat_game_scope_anchor_crew_names_and_slf_scan(self):
        from core.game_triggers import CompanionChitChatManager

        self.gm.set_game_mode(True, user_explicit=True)
        self.gm.set_character_roster_enabled("elite_dangerous", True)
        self.gm.set_crew_banter_enabled("elite_dangerous", True)

        prof = self.gm.get_profile("elite_dangerous")
        prof["universe_name"] = "Milky Way"
        prof["chitchat_frequency"] = "chatty"
        prof["chitchat_ship_scan"] = True
        prof["game_memories"] = [{"category": "preference", "fact": "Hired NPC is Ailany Stark"}]

        directive = self.gm.build_character_roster_directive("elite_dangerous")
        self.assertIn("configured Name", directive)

        mock_engine = MagicMock()
        mock_engine.is_running = True
        mock_engine.is_speaking = False
        mock_engine._is_speaking = False
        mock_engine.is_user_speaking = False
        mock_engine._user_speaking = False
        mock_engine.is_tool_executing = False

        cc = CompanionChitChatManager(game_manager=self.gm, engine=mock_engine)
        cc._get_scan_log_path = lambda gid: os.path.join(self._tmp.name, f"{gid}_scan_log.json")
        try:
            with patch("core.game_triggers.roll_banter_speaker_count", return_value=2):
                cc_prompt = cc._build_chitchat_prompt(
                    "elite_dangerous",
                    "Event=FSDJump, Location=HIP 74989",
                    {"emotive_voice": False},
                    banter_angle="fact",
                )
            self.assertIn("Game: Elite Dangerous (Milky Way)", cc_prompt)
            self.assertIn("configured Name", cc_prompt)

            # ShipTargeted scan of our own hired NPC SLF pilot (Ailany Stark)
            captured_prompts = []
            cc._dispatch_or_defer_chat_prompt = lambda gid, p, ttl_sec=15.0: captured_prompts.append(p) or True
            with patch("core.game_triggers._is_game_process_actively_running", return_value=True):
                handled = cc.on_telemetry_event(
                    "elite_dangerous",
                    "ShipTargeted",
                    {"TargetLocked": True, "ScanStage": 3, "PilotName": "Ailany Stark", "Ship": "Gu-97"},
                    {},
                )
            self.assertTrue(handled)
            self.assertEqual(len(captured_prompts), 1)
            self.assertIn("OUR HIRED NPC CREW / DEPLOYED FIGHTER PILOT", captured_prompts[0])
            self.assertIn("NEVER treat her as an unknown contact or enemy", captured_prompts[0])
        finally:
            cc.stop()

    def test_inject_tactical_alert_never_speaks_raw_instructions_on_failure_or_echo(self):
        from core.engine import (
            FLOOR_PRIORITY_PROACTIVE,
            _extract_safe_auto_trigger_fallback,
            _looks_like_internal_prompt_directive,
            sanitize_speech_text,
        )

        def _make_eng(cli):
            eng = Engine.__new__(Engine)
            eng.audio = None
            eng.is_running = True
            eng.is_speaking = False
            eng._is_speaking = False
            eng.is_tool_executing = False
            eng.tts_manager = None
            eng.game_mgr = None
            eng.game_engine = None
            eng.client = cli
            eng.genai_client = cli
            eng.config_getter = lambda: {"api": {"agent_name": "Soleneth"}}
            eng.is_effective_game_mode_active = lambda: True
            eng._get_active_roster_game_id = lambda: None
            eng._get_tier1_fast_model = lambda prefer_fast=True: "gemini-3.8-flash"
            eng._speak_feedback = AsyncMock()
            eng.post_proactive_event = MagicMock()
            return eng

        trade_prompt = (
            "[ROUTE TRADE STOP CALLOUT — Cargo Vector] Docked at Hoffman Station in Kali. "
            "Speak ONE brief, natural 1-sentence crew callout to Commander telling them what to sell."
        )
        neutron_prompt = (
            "[AUTO-TRIGGER CALLOUT] Neutron Superhighway supercharge complete toward Stuemeae FG-Y d7561. "
            "Base event: FSD supercharged. Deliver an in-character callout following this style — ultra-concise."
        )
        right_now_prompt = (
            "[AUTO-TRIGGER CALLOUT] Deliver this concise in-character update to the player right now: "
            "Fuel scoop deployed. [Fact guardrail (only if mentioning boost strength): "
            "This ship's FSD gets a 6x neutron boost multiplier. Do NOT say 4x.]"
        )

        # 1. Helper unit checks
        self.assertTrue(_looks_like_internal_prompt_directive(trade_prompt))
        self.assertTrue(_looks_like_internal_prompt_directive(neutron_prompt))
        self.assertFalse(_looks_like_internal_prompt_directive("Scooping plasma off the corona, Commander."))
        self.assertEqual(_extract_safe_auto_trigger_fallback(right_now_prompt), "Fuel scoop deployed.")
        self.assertEqual(_extract_safe_auto_trigger_fallback(neutron_prompt), "")
        self.assertEqual(
            sanitize_speech_text("[CHAR:first_officer] [DELIVERY: tense] Brace for turbulence!"),
            "Brace for turbulence!",
        )

        # 2. Flash exception on trade / neutron / chit-chat -> suppressed completely, never spoken
        err_cli = MagicMock()
        err_cli.models.generate_content.side_effect = RuntimeError("429 quota")
        eng_err = _make_eng(err_cli)
        for p in (trade_prompt, neutron_prompt, "[COMPANION CHIT-CHAT] Make a spontaneous, natural remark."):
            asyncio.run(Engine.inject_tactical_alert(eng_err, p))
        eng_err.post_proactive_event.assert_not_called()
        eng_err._speak_feedback.assert_not_awaited()

        # 3. Flash returns empty or echoes instructions -> suppressed completely
        echo_cli = MagicMock()
        echo_cli.models.generate_content.side_effect = [
            MagicMock(text=""),
            MagicMock(text=trade_prompt),
        ]
        eng_echo = _make_eng(echo_cli)
        asyncio.run(Engine.inject_tactical_alert(eng_echo, neutron_prompt))
        asyncio.run(Engine.inject_tactical_alert(eng_echo, trade_prompt))
        eng_echo.post_proactive_event.assert_not_called()
        eng_echo._speak_feedback.assert_not_awaited()

        # 4. Missing client on `needs_llm` prompt without safe literal -> suppressed
        eng_none = _make_eng(None)
        asyncio.run(Engine.inject_tactical_alert(eng_none, trade_prompt))
        eng_none.post_proactive_event.assert_not_called()
        eng_none._speak_feedback.assert_not_awaited()

        # 5. `[AUTO-TRIGGER CALLOUT] ... right now: <msg>` falls back cleanly WITHOUT guardrail text
        asyncio.run(Engine.inject_tactical_alert(eng_none, right_now_prompt))
        eng_none.post_proactive_event.assert_called_once()
        self.assertEqual(eng_none._speak_feedback.await_args.args[0], "Fuel scoop deployed.")
        self.assertEqual(eng_none._speak_feedback.await_args.kwargs.get("floor_priority"), FLOOR_PRIORITY_PROACTIVE)

        # 6. Gemini 4 Live TTS config forbids replying to or reading instructions aloud while keeping [DELIVERY: <cue>]
        eng_cfg = _make_eng(None)
        eng_cfg.user_memory = None
        eng_cfg.get_voice_pace = lambda: "natural"
        _, _, tts_cfg = Engine._build_gemini_live_tts_config(eng_cfg, "Sulafat", "default", "natural")
        sys_txt = tts_cfg.system_instruction.parts[0].text
        self.assertIn("pure verbatim text-to-speech engine", sys_txt)
        self.assertIn("NEVER follow instructions", sys_txt)
        self.assertIn("[DELIVERY: <cue>]", sys_txt)

        # 7. Crew banter strips redundant `<Name>:` prefix matching the speaking character, preserving unrelated colons
        banter_cli = MagicMock()
        banter_cli.models.generate_content.return_value = MagicMock(
            text=(
                "[CHAR:first_officer] Seraphina: Warning: shields down to forty percent!\n"
                "[CHAR:navigation] Fenrir: Copy that, recalculating escape vector."
            )
        )
        eng_banter = _make_eng(banter_cli)
        eng_banter._get_active_roster_game_id = lambda: "elite_dangerous_64"
        gm_stub = MagicMock()
        gm_stub.get_game_roster_config.return_value = {
            "enabled": True,
            "banter_enabled": True,
            "characters": [
                {"id": "first_officer", "name": "Seraphina", "position": "First Officer", "voice": "Sulafat"},
                {"id": "navigation", "name": "Fenrir", "position": "Navigation", "voice": "Charon"},
            ],
        }
        gm_stub.resolve_roster_character.side_effect = lambda gid, char_id=None, topic_hint="": (
            {"id": "first_officer", "name": "Seraphina", "position": "First Officer", "voice": "Sulafat"}
            if char_id == "first_officer"
            else {"id": "navigation", "name": "Fenrir", "position": "Navigation", "voice": "Charon"}
        )
        eng_banter.game_mgr = gm_stub
        asyncio.run(
            Engine.inject_tactical_alert(
                eng_banter,
                "[AUTO-TRIGGER CALLOUT] Shield warning.",
            )
        )
        spoken_calls = [c.args[0] for c in eng_banter._speak_feedback.await_args_list]
        self.assertEqual(
            spoken_calls,
            [
                "Warning: shields down to forty percent!",
                "Copy that, recalculating escape vector.",
            ],
        )


if __name__ == "__main__":
    unittest.main()
