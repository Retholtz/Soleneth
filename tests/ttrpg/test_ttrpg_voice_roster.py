"""
Phase 1 Unit Tests: Unified Living TTRPG Voice Roster & Emotive Speech Pipeline
"""
import asyncio
import os
import tempfile
import unittest
from collections import OrderedDict
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from core.engine import (
    SolenethEngine,
    extract_stage_direction_delivery,
    parse_character_roster_segments_ex,
    parse_ttrpg_voice_segments_ex,
)
from core.ttrpg_service import TTRPGService


class _DummyLiveSession:
    def __init__(self):
        self.sent_texts = []

    async def send_client_content(self, turns=None, turn_complete=True):
        if turns and getattr(turns, "parts", None):
            for p in turns.parts:
                if getattr(p, "text", None):
                    self.sent_texts.append(p.text)

    def receive(self):
        async def _gen():
            part = SimpleNamespace(inline_data=SimpleNamespace(data=b"\x00\x01" * 16))
            sc = SimpleNamespace(model_turn=SimpleNamespace(parts=[part]), turn_complete=True)
            yield SimpleNamespace(server_content=sc)
        return _gen()


class _DummyLiveCtx:
    def __init__(self, session):
        self.session = session
        self.exited = False

    async def __aenter__(self):
        return self.session

    async def __aexit__(self, exc_type, exc, tb):
        self.exited = True


class TestTTRPGVoiceRosterPhase1(unittest.TestCase):
    def _make_engine_stub(self, svc: TTRPGService):
        eng = SolenethEngine.__new__(SolenethEngine)
        eng.ttrpg_service = svc
        eng.is_running = True
        eng._kill_playback_flag = False
        eng._text_queue = asyncio.Queue()
        eng.active_workspace_type = "campaign"
        eng.active_workspace_context_id = "test_camp"
        eng.config_getter = lambda: {
            "api": {"voice_name": "Sulafat", "voice_accent": "British", "live_model": "gemini-live-1"},
            "voice_pace": "brisk",
        }
        eng.user_memory = None
        eng._tts_live_cache = OrderedDict()
        eng._tts_live_lock = None
        eng._tts_playback_lock = None
        eng.notify = MagicMock()
        eng._handle_tts_failure = MagicMock()
        eng._prewarm_tts_live_session = AsyncMock()
        return eng

    def test_dm_global_inheritance_and_explicit_native_override(self):
        with tempfile.TemporaryDirectory() as tmp:
            svc = TTRPGService(storage_dir=tmp)
            svc.create_campaign(title="Inherit Test", dm_voice="", dm_accent="", dm_pace="")
            eng = self._make_engine_stub(svc)

            voices_cfg = svc.get_active_campaign_voices()
            self.assertEqual(voices_cfg["dm_voice"], "")
            self.assertEqual(voices_cfg["dm_accent"], "")
            self.assertEqual(voices_cfg["dm_pace"], "")
            self.assertTrue(voices_cfg["voice_roster_enabled"])

            # Empty DM overrides inherit live Global Settings dynamically
            _, queued = eng._resolve_ttrpg_turn_segments(
                assistant_text="[DM] The rain lashes the cobblestones.",
                ttrpg_voices=voices_cfg,
                voice_name="Sulafat",
                voice_accent="British",
                voice_pace="brisk",
                emit_chat_events=False,
            )
            self.assertEqual(len(queued), 1)
            seg_text, seg_v, seg_acc, seg_pace, seg_style = queued[0]
            self.assertEqual(seg_v, "Sulafat")
            self.assertEqual(seg_acc, "British")
            self.assertEqual(seg_pace, "brisk")
            self.assertEqual(seg_style, "")

            # Explicit dm_accent="default" resolves to Native ("default"), NOT Global "British"
            svc.save_campaign_voices(dm_accent="default")
            voices_native = svc.get_active_campaign_voices()
            self.assertEqual(voices_native["dm_accent"], "default")
            _, queued_native = eng._resolve_ttrpg_turn_segments(
                assistant_text="[DM] Now in native voice.",
                ttrpg_voices=voices_native,
                voice_name="Sulafat",
                voice_accent="British",
                voice_pace="brisk",
                emit_chat_events=False,
            )
            self.assertEqual(queued_native[0][2], "default")

    def test_global_override_toggle_disables_campaign_cast(self):
        with tempfile.TemporaryDirectory() as tmp:
            svc = TTRPGService(storage_dir=tmp)
            svc.create_campaign(
                title="Toggle Test",
                dm_voice="Charon",
                dm_accent="Scottish",
                dm_pace="relaxed",
                voice_roster_enabled=False,
                npc_voices=[{"name": "Johan", "voice": "Algenib", "accent": "Cockney", "pace": "rapid"}],
            )
            eng = self._make_engine_stub(svc)
            voices_cfg = svc.get_active_campaign_voices()
            self.assertFalse(voices_cfg["voice_roster_enabled"])

            _, queued = eng._resolve_ttrpg_turn_segments(
                assistant_text="[DM] Johan leans in.\n[NPC:Johan|whispering] Stay back.",
                ttrpg_voices=voices_cfg,
                voice_name="Sulafat",
                voice_accent="British",
                voice_pace="natural",
                emit_chat_events=False,
            )
            self.assertEqual(len(queued), 2)
            for _, v, acc, pace, _ in queued:
                self.assertEqual(v, "Sulafat")
                self.assertEqual(acc, "British")
                self.assertEqual(pace, "natural")
            self.assertEqual(queued[1][4], "whispering")

    def test_on_the_fly_auto_casting_alias_matching_and_event(self):
        with tempfile.TemporaryDirectory() as tmp:
            svc = TTRPGService(storage_dir=tmp)
            events = []
            svc.on_voices_updated = lambda payload: events.append(payload)
            svc.create_campaign(title="Living Cast", dm_voice="Algenib")
            eng = self._make_engine_stub(svc)

            # Turn 1: Unregistered NPC "Johan" with male cues in turn text + whispering modifier
            voices_cfg = svc.get_active_campaign_voices()
            _, queued_1 = eng._resolve_ttrpg_turn_segments(
                assistant_text="[DM] The veteran ranger Johan lowers his hood and whispers.\n[NPC:Johan|whispering] Stay back, they're right behind the ridge.",
                ttrpg_voices=voices_cfg,
                voice_name="Algenib",
                voice_accent="default",
                voice_pace="natural",
                emit_chat_events=False,
            )
            self.assertEqual(len(queued_1), 2)
            npc_text, npc_voice, _, _, npc_style = queued_1[1]
            self.assertEqual(npc_text, "Stay back, they're right behind the ridge.")
            self.assertEqual(npc_style, "whispering")
            self.assertNotEqual(npc_voice.lower(), "algenib")  # Distinct from DM voice
            self.assertEqual(len(events), 1)
            self.assertEqual(events[0]["newly_casted"][0]["name"], "Johan")
            self.assertTrue(events[0]["newly_casted"][0]["auto_assigned"])

            # Verify male voice selected from catalog
            from core.voice_catalog import resolve_voice_metadata
            meta = resolve_voice_metadata(npc_voice)
            if meta:
                self.assertEqual(meta.get("gender"), "Masculine")

            # Turn 2: Alias "Johan the Ranger" matches existing Johan without duplicating
            voices_cfg_2 = svc.get_active_campaign_voices()
            _, queued_2 = eng._resolve_ttrpg_turn_segments(
                assistant_text="[NPC:Johan the Ranger] Follow my tracks.",
                ttrpg_voices=voices_cfg_2,
                voice_name="Algenib",
                voice_accent="default",
                voice_pace="natural",
                emit_chat_events=False,
            )
            self.assertEqual(queued_2[0][1], npc_voice)
            self.assertEqual(len(svc.get_active_campaign_voices()["npc_voices"]), 1)

    def test_pdf_ingestion_seeds_npcs_and_respects_locked_entries(self):
        with tempfile.TemporaryDirectory() as tmp:
            svc = TTRPGService(storage_dir=tmp)
            res = svc.create_campaign(
                title="Elfhunt Campaign",
                npc_voices=[
                    {
                        "name": "Johan Petry",
                        "role": "Locked Custom Ranger",
                        "voice": "Puck",
                        "accent": "Scottish",
                        "pace": "brisk",
                        "aliases": ["Johan"],
                        "locked": True,
                    }
                ],
            )
            cid = res["campaign"]["id"]
            files_dir = svc.get_campaign_files_dir(cid)
            mod_path = os.path.join(files_dir, "Elfhunt_Adventure.txt")
            with open(mod_path, "w", encoding="utf-8") as f:
                f.write("Elfhunt adventure module text in Camp Highmore with Johan Petry and Chief Filip.")
            svc.active_state.setdefault("documents", {})["Elfhunt_Adventure.txt"] = {"category": "campaign"}

            # Force fallback path (no network Gemini client)
            svc.client_getter = lambda: None
            with patch.object(svc, "_get_genai_client", return_value=None):
                synopsis = svc.extract_campaign_synopsis(campaign_id=cid)

            self.assertTrue(synopsis.get("key_npcs"))
            cast = svc.get_campaign_voices(cid)["npc_voices"]
            # Should have seeded the other Elfhunt NPCs
            self.assertGreaterEqual(len(cast), 6)
            # Locked Johan Petry must remain untouched
            johan = next(n for n in cast if n["name"] == "Johan Petry")
            self.assertEqual(johan["voice"], "Puck")
            self.assertEqual(johan["accent"], "Scottish")
            self.assertTrue(johan["locked"])

    def test_emotive_parsing_stage_direction_stripping_and_live_cache_reuse(self):
        segs = parse_ttrpg_voice_segments_ex("[NPC:Johan|whispering] *hushed* Stay back.")
        self.assertEqual(len(segs), 1)
        tag, clean_text, style = segs[0]
        self.assertEqual(tag, "NPC:Johan")
        self.assertEqual(clean_text, "Stay back.")
        self.assertEqual(style, "whispering")

        # Fallback stage direction without explicit |style
        clean_t2, style2 = extract_stage_direction_delivery("(out of breath) Watch the flank!")
        self.assertEqual(clean_t2, "Watch the flank!")
        self.assertEqual(style2, "out of breath")

        # Game Mode multi-character emotive tag parsing
        gm_segs = parse_character_roster_segments_ex("[CHAR:tactical|urgent] *tensely* Shields at forty percent!")
        self.assertEqual(gm_segs[0], ("tactical", "Shields at forty percent!", "urgent"))

        # Verify cached _tts_live_cache key stays identical & outbound text carries [DELIVERY: whispering]
        with tempfile.TemporaryDirectory() as tmp:
            svc = TTRPGService(storage_dir=tmp)
            eng = self._make_engine_stub(svc)

            key_a, _, cfg_a = eng._build_gemini_live_tts_config("Fenrir", "default", "natural")
            key_b, _, _ = eng._build_gemini_live_tts_config("Fenrir", "default", "natural")
            self.assertEqual(key_a, key_b)
            sys_txt = cfg_a.system_instruction.parts[0].text
            self.assertIn("[DELIVERY: <cue>]", sys_txt)

            dummy_session = _DummyLiveSession()
            dummy_ctx = _DummyLiveCtx(dummy_session)
            eng._tts_live_cache[key_a] = (dummy_ctx, dummy_session)

            pcm_chunks = []
            dummy_client = MagicMock()
            asyncio.run(
                eng._stream_synthesize_speech_unlocked(
                    text="Stay back.",
                    tts_engine="gemini_live",
                    voice_name="Fenrir",
                    client=dummy_client,
                    on_pcm_chunk=lambda c: pcm_chunks.append(c),
                    voice_accent="default",
                    voice_pace="natural",
                    voice_style="whispering",
                )
            )
            self.assertEqual(dummy_session.sent_texts, ["[DELIVERY: whispering]\n<speak>\nStay back.\n</speak>"])
            self.assertTrue(len(pcm_chunks) > 0)
            # Pre-warmed session was popped and used without calling live.connect
            dummy_client.aio.live.connect.assert_not_called()

    def test_save_campaign_voices_sets_reset_context_flag(self):
        from core.gui_bridge import GuiBridge

        with tempfile.TemporaryDirectory() as tmp:
            svc = TTRPGService(storage_dir=tmp)
            svc.create_campaign(title="Context Sync Campaign")

            bridge = GuiBridge.__new__(GuiBridge)
            bridge.ttrpg_service = svc
            bridge.engine = SimpleNamespace(_reset_context_flag=False)
            emitted = []
            bridge._on_engine_event = lambda ev, data: emitted.append((ev, data))

            res = bridge.save_campaign_voices(
                dm_voice="Charon",
                dm_accent="British",
                dm_pace="brisk",
                voice_roster_enabled=True,
                npc_voices=[{"name": "Barkeep", "voice": "Algenib", "accent": "Cockney", "pace": "natural"}],
            )
            self.assertTrue(res["success"])
            self.assertTrue(bridge.engine._reset_context_flag)
            self.assertTrue(any(ev == "ttrpg_voices_updated" for ev, _ in emitted))


if __name__ == "__main__":
    unittest.main()
