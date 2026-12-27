"""
Unit tests for Elite Dangerous remote comms audio filter (on-foot & SRV),
on-foot/SRV chatter perspective & grounding suppression, module profile toggle
defaults, expanded curated decks, and persistent cross-session deck cooldowns.
"""

from __future__ import annotations

import asyncio
import json
import pathlib
import tempfile
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import numpy as np

from core.game_extensions import load_bundled_extension
from core.game_manager import GameManager
from core.game_modules import validate_game_module
from core.game_triggers import CompanionChitChatManager
from core.tts_manager import (
    StreamingSecureCommsFilter,
    apply_secure_comms_filter,
)


def _sine_pcm(freq_hz: float, duration_sec: float = 0.25, sr: int = 24000, amp: float = 0.5) -> bytes:
    t = np.linspace(0.0, duration_sec, int(sr * duration_sec), endpoint=False, dtype=np.float32)
    sig = amp * np.sin(2.0 * np.pi * freq_hz * t)
    return np.round(sig * 32767.0).astype(np.int16).tobytes()


def _rms(pcm_bytes: bytes) -> float:
    if not pcm_bytes:
        return 0.0
    arr = np.frombuffer(pcm_bytes, dtype=np.int16).astype(np.float32) / 32768.0
    return float(np.sqrt(np.mean(arr * arr)))


class TestSecureCommsDSP(unittest.TestCase):
    def test_apply_secure_comms_filter_edge_cases(self):
        self.assertEqual(apply_secure_comms_filter(b""), b"")
        self.assertEqual(apply_secure_comms_filter(b"\x01"), b"")
        short_pcm = _sine_pcm(1000.0, duration_sec=0.01)
        out_short = apply_secure_comms_filter(short_pcm)
        self.assertEqual(len(out_short), len(short_pcm))
        # Odd-length buffer trims trailing byte cleanly
        odd = short_pcm + b"\x7f"
        self.assertEqual(len(apply_secure_comms_filter(odd)), len(short_pcm))

    def test_apply_secure_comms_filter_bandpass_attenuation_and_chirp_flags(self):
        low = _sine_pcm(60.0)
        mid = _sine_pcm(1200.0)
        high = _sine_pcm(9000.0)

        rms_low_out = _rms(apply_secure_comms_filter(low, include_start_chirp=False, include_end_chirp=False))
        rms_mid_out = _rms(apply_secure_comms_filter(mid, include_start_chirp=False, include_end_chirp=False))
        rms_high_out = _rms(apply_secure_comms_filter(high, include_start_chirp=False, include_end_chirp=False))

        self.assertGreater(rms_mid_out, 0.20)
        self.assertLess(rms_low_out, rms_mid_out * 0.15)
        self.assertLess(rms_high_out, rms_mid_out * 0.15)

        # Chirps add measurable energy on silence when enabled vs disabled
        silence = bytes(24000 * 2 // 4)  # 250ms silence
        rms_no_chirp = _rms(apply_secure_comms_filter(silence, include_start_chirp=False, include_end_chirp=False))
        rms_with_chirp = _rms(apply_secure_comms_filter(silence, include_start_chirp=True, include_end_chirp=True))
        self.assertAlmostEqual(rms_no_chirp, 0.0, places=5)
        self.assertGreater(rms_with_chirp, 0.002)

    def test_streaming_secure_comms_filter_attenuates_out_of_band_and_preserves_length(self):
        low_pcm = _sine_pcm(60.0, duration_sec=0.3)
        mid_pcm = _sine_pcm(1200.0, duration_sec=0.3)
        high_pcm = _sine_pcm(9000.0, duration_sec=0.3)

        def _run_stream(pcm: bytes) -> bytes:
            flt = StreamingSecureCommsFilter(sample_rate=24000, low_hz=220.0, high_hz=4200.0, drive=1.18, include_start_chirp=False)
            chunks = [flt.process_chunk(pcm[i:i + 4800]) for i in range(0, len(pcm), 4800)]
            return b"".join(chunks)

        out_low = _run_stream(low_pcm)
        out_mid = _run_stream(mid_pcm)
        out_high = _run_stream(high_pcm)
        self.assertEqual(len(out_mid), len(mid_pcm))
        # Compare steady-state tail after filter settles
        tail_low = _rms(out_low[9600:])
        tail_mid = _rms(out_mid[9600:])
        tail_high = _rms(out_high[9600:])
        self.assertLess(tail_low, tail_mid * 0.25)
        self.assertLess(tail_high, tail_mid * 0.35)


class TestEliteRemoteCommsAndContext(unittest.TestCase):
    def setUp(self):
        self.ext = load_bundled_extension("elite_dangerous")
        self.assertIsNotNone(self.ext)

    def test_voice_filter_profile_respects_on_foot_srv_and_toggle(self):
        self.assertIsNone(self.ext.get_crew_voice_filter_profile({"on_foot": False, "in_srv": False}, {}))

        on_foot_cfg = self.ext.get_crew_voice_filter_profile({"on_foot": True, "in_srv": False}, {})
        self.assertIsInstance(on_foot_cfg, dict)
        self.assertEqual(on_foot_cfg["preset"], "secure_comms")

        srv_cfg = self.ext.get_crew_voice_filter_profile({"on_foot": False, "in_srv": True}, {})
        self.assertIsInstance(srv_cfg, dict)
        self.assertEqual(srv_cfg["preset"], "secure_comms")

        # Toggle bypass disables the filter
        self.assertIsNone(
            self.ext.get_crew_voice_filter_profile(
                {"on_foot": True, "in_srv": False},
                {"secure_comms_remote_filter": False},
            )
        )
        self.assertIsNone(
            self.ext.get_crew_voice_filter_profile(
                {"on_foot": False, "in_srv": True},
                {"secure_comms_remote_filter": False},
            )
        )

    def test_describe_chitchat_context_on_foot_and_srv_and_grounding_suppression(self):
        on_foot_state = {
            "on_foot": True,
            "on_foot_exterior": True,
            "very_cold": True,
            "star_system": "Los",
            "station": "Chua's Serenity",
            "station_type": "OnFootSettlement",
            "docked": True,
            "cargo_count": 0,
            "cargo_capacity": 4,
            "route_destination": "Sol",
            "route_jumps": 5,
        }
        ctx = self.ext.describe_chitchat_context(on_foot_state)
        self.assertEqual(ctx["context_mode"], "on_foot")
        self.assertTrue(ctx["suppress_cargo_grounding"])
        self.assertTrue(ctx["suppress_route_grounding"])
        self.assertTrue(ctx["suppress_ship_status_context"])
        self.assertTrue(ctx["prefer_screen_peek"])
        self.assertIn("ON FOOT", ctx["phase_override"])
        self.assertIn("extreme cold", ctx["phase_override"])

        # Docking-pad rule must be suppressed while on foot
        grounding = self.ext.describe_chitchat_grounding(on_foot_state)
        self.assertNotIn("EXPOSED OPEN EXTERIOR LANDING PADS", grounding)
        self.assertNotIn("DOCKING FACILITY", grounding)

        srv_state = {
            "in_srv": True,
            "on_foot": False,
            "star_system": "Los",
            "body": "Los A 1 b",
            "cargo_count": 0,
            "cargo_capacity": 4,
        }
        srv_ctx = self.ext.describe_chitchat_context(srv_state)
        self.assertEqual(srv_ctx["context_mode"], "srv")
        self.assertTrue(srv_ctx["suppress_cargo_grounding"])
        self.assertIn("single-seat SRV", srv_ctx["phase_override"])

        srv_grounding = self.ext.describe_chitchat_grounding(srv_state)
        self.assertNotIn("EXPOSED OPEN EXTERIOR LANDING PADS", srv_grounding)
        self.assertNotIn("DOCKING FACILITY", srv_grounding)

        # In ship returns None for context override and keeps docking rule
        ship_state = {
            "on_foot": False,
            "in_srv": False,
            "star_system": "Los",
            "station": "Chua's Serenity",
            "station_type": "OnFootSettlement",
        }
        self.assertIsNone(self.ext.describe_chitchat_context(ship_state))
        ship_grounding = self.ext.describe_chitchat_grounding(ship_state)
        self.assertIn("EXPOSED OPEN EXTERIOR LANDING PADS", ship_grounding)

    def test_chitchat_prompt_suppresses_ship_grounding_and_uses_context_deck(self):
        fake_mod = {
            "chitchat_joke_topics": ["ship mail-slot joke"],
            "chitchat_pop_culture_topics": ["The Expanse", "Dune"],
            "chitchat_context_decks": {
                "on_foot": {
                    "banter": ["bridge coffee getting cold"],
                    "jokes": ["forgetting suit flashlight during stealth"],
                },
                "srv": {
                    "banter": ["bouncing across crater rims"],
                    "jokes": ["spinning out on a 0.05G ice moon"],
                },
            },
        }
        gm = MagicMock()
        gm.get_profile.return_value = {
            "display_name": "Elite Dangerous",
            "chitchat_history": [],
            "chitchat_deck_usage": {},
        }
        gm.get_callsign.return_value = "Commander"
        gm.is_character_roster_enabled.return_value = False
        gm.get_chitchat_deck_usage.return_value = {}
        gm.active_extensions = {"elite_dangerous": self.ext}
        gm.active_telemetry_adapter = None

        mgr = CompanionChitChatManager(gm, engine=None)
        mgr.stop()

        settings = {
            "frequency": "occasional",
            "screen_peek": False,
            "allow_profanity": False,
            "emotive_voice": False,
            "topic_jokes": True,
            "topic_facts": False,
            "topic_relevant": False,
            "topic_pop_culture": False,
        }
        with patch("core.game_modules.get_module_for_game", return_value=fake_mod):
            ang_foot, seed_foot = mgr._pick_idle_banter_angle(settings, game_id="elite_dangerous_64", context_mode="on_foot")
            self.assertEqual(ang_foot, "joke")
            self.assertEqual(seed_foot, "forgetting suit flashlight during stealth")

            ang_srv, seed_srv = mgr._pick_idle_banter_angle(settings, game_id="elite_dangerous_64", context_mode="srv")
            self.assertEqual(ang_srv, "joke")
            self.assertEqual(seed_srv, "spinning out on a 0.05G ice moon")

        on_foot_state = {
            "on_foot": True,
            "on_foot_exterior": True,
            "star_system": "Los",
            "station": "Chua's Serenity",
            "station_type": "OnFootSettlement",
            "cargo_count": 0,
            "cargo_capacity": 4,
            "route_destination": "Sol",
            "route_jumps": 3,
        }
        prompt = mgr._build_chitchat_prompt(
            "elite_dangerous_64",
            "Commander is ON FOOT",
            settings,
            banter_angle="joke",
            theme_seed=seed_foot,
            state_snapshot=on_foot_state,
        )
        self.assertIn("ON-FOOT ENCRYPTED SUIT COMMS RULE", prompt)
        self.assertNotIn("LIVE CARGO HOLD", prompt)
        self.assertNotIn("COMPLETELY EMPTY", prompt)
        self.assertNotIn("LIVE ROUTE PLOTTER", prompt)
        self.assertNotIn("EXPOSED OPEN EXTERIOR LANDING PADS", prompt)


class TestPersistentDecksAndModuleValidation(unittest.TestCase):
    def test_module_json_validates_and_toggle_default_true(self):
        mod_path = pathlib.Path("assets/game_modules/elite_dangerous/module.json")
        raw = json.loads(mod_path.read_text(encoding="utf-8"))
        ok, sanitized, msg = validate_game_module(raw)
        self.assertTrue(ok, msg)

        self.assertGreaterEqual(len(sanitized["chitchat_lore_topics"]), 65)
        self.assertGreaterEqual(len(sanitized["chitchat_realworld_trivia_topics"]), 50)
        self.assertGreaterEqual(len(sanitized["chitchat_joke_topics"]), 40)
        self.assertGreaterEqual(len(sanitized["chitchat_pop_culture_topics"]), 45)
        self.assertIn("on_foot", sanitized["chitchat_context_decks"])
        self.assertIn("srv", sanitized["chitchat_context_decks"])
        self.assertGreaterEqual(len(sanitized["chitchat_context_decks"]["on_foot"]["banter"]), 20)
        self.assertGreaterEqual(len(sanitized["chitchat_context_decks"]["on_foot"]["jokes"]), 12)
        self.assertGreaterEqual(len(sanitized["chitchat_context_decks"]["srv"]["banter"]), 12)
        self.assertGreaterEqual(len(sanitized["chitchat_context_decks"]["srv"]["jokes"]), 10)

        toggles = sanitized.get("profile_toggles") or []
        sc_toggle = next((t for t in toggles if t.get("key") == "secure_comms_remote_filter"), None)
        self.assertIsNotNone(sc_toggle)
        self.assertTrue(sc_toggle.get("default"))

        # Check GameManager.get_module_profile_toggles honors default=True and override=False
        with tempfile.TemporaryDirectory() as tmp:
            gm = GameManager.__new__(GameManager)
            gm._lock = threading.RLock()
            gm.data = {
                "active_profile": "elite_dangerous_64",
                "profiles": {"elite_dangerous_64": {"display_name": "Elite Dangerous", "module_id": "elite_dangerous"}},
            }
            gm._save_profiles = lambda data, target_game_id=None: None
            with patch("core.game_modules.get_module_for_game", return_value=sanitized):
                ts_default = gm.get_module_profile_toggles("elite_dangerous_64")
                sc_entry = next(t for t in ts_default if t["key"] == "secure_comms_remote_filter")
                self.assertTrue(sc_entry["enabled"])
                self.assertEqual(sc_entry["section"], "voice")
                self.assertEqual(sc_entry["icon"], "🎧")

                gm.set_game_profile_flag("elite_dangerous_64", "secure_comms_remote_filter", False)
                ts_off = gm.get_module_profile_toggles("elite_dangerous_64")
                self.assertFalse(next(t for t in ts_off if t["key"] == "secure_comms_remote_filter")["enabled"])

        index_html = pathlib.Path("ui/static/index.html").read_text(encoding="utf-8")
        self.assertIn('id="game-module-voice-toggles-row"', index_html)
        self.assertIn('id="game-module-voice-toggles"', index_html)

    def test_companion_chatter_settings_and_html_parity_for_voice_toggles(self):
        from core.gui_bridge import GuiBridge

        mod_path = pathlib.Path("assets/game_modules/elite_dangerous/module.json")
        raw = json.loads(mod_path.read_text(encoding="utf-8"))
        ok, sanitized, msg = validate_game_module(raw)
        self.assertTrue(ok, msg)

        gm = GameManager.__new__(GameManager)
        gm._lock = threading.RLock()
        gm.data = {
            "active_profile": "elite_dangerous_64",
            "profiles": {"elite_dangerous_64": {"display_name": "Elite Dangerous", "module_id": "elite_dangerous"}},
        }
        gm._save_profiles = lambda data, target_game_id=None: None
        gm.get_chitchat_settings = lambda gid: {"frequency": "occasional"}
        gm.get_ambient_radio_settings = lambda gid: {"frequency": "moderate", "bandpass_filter": True}
        gm.get_module_callout_settings = lambda gid, schema=None: {}

        gb = GuiBridge.__new__(GuiBridge)
        gb.game_mgr = gm
        gb._engine = None
        gb._companion_server = None
        gb._is_shutting_down = False
        gb._js_event_queue = SimpleNamespace(put_nowait=lambda x: None)
        gb._ensure_js_dispatcher = lambda: None
        gb._get_active_extension_for_game = lambda gid: None

        with patch("core.game_modules.get_module_for_game", return_value=sanitized):
            snap = gb._handle_companion_action("get_chatter_settings", {"game_id": "elite_dangerous_64"})
            self.assertTrue(snap["ok"])
            self.assertIn("voice_toggles", snap)
            vt = next(t for t in snap["voice_toggles"] if t["key"] == "secure_comms_remote_filter")
            self.assertTrue(vt["enabled"])
            self.assertEqual(vt["section"], "voice")

            upd = gb._handle_companion_action(
                "update_chatter_settings",
                {
                    "game_id": "elite_dangerous_64",
                    "profile_flags": {"secure_comms_remote_filter": False},
                },
            )
            self.assertTrue(upd["ok"])
            vt_after = next(t for t in upd["voice_toggles"] if t["key"] == "secure_comms_remote_filter")
            self.assertFalse(vt_after["enabled"])

        comp_html = pathlib.Path("assets/game_modules/elite_dangerous/companion.html").read_text(encoding="utf-8")
        self.assertIn('id="phoneChatterVoiceBody"', comp_html)
        self.assertIn('data-vf-toggle=', comp_html)
        self.assertIn('secure_comms_remote_filter', comp_html)
        self.assertIn("['rare', 'Rare (4-8m)']", comp_html)
        self.assertIn("['lively', 'Lively (1-3m)']", comp_html)
        self.assertNotIn("['quiet', 'Quiet (4-8m)']", comp_html)
        self.assertNotIn("['busy', 'Busy (1-3m)']", comp_html)

    def test_persistent_pop_culture_deck_cycles_across_restarts_without_repeating(self):
        fake_mod = {
            "chitchat_pop_culture_topics": ["Franchise A", "Franchise B", "Franchise C", "Franchise D"],
        }
        profile_store = {
            "display_name": "Elite Dangerous",
            "chitchat_history": [],
            "chitchat_deck_usage": {},
        }
        gm = GameManager.__new__(GameManager)
        gm._lock = threading.RLock()
        gm.data = {"active_profile": "elite_dangerous_64", "profiles": {"elite_dangerous_64": profile_store}}
        gm._save_profiles = lambda data, target_game_id=None: None

        settings = {
            "frequency": "occasional",
            "screen_peek": False,
            "allow_profanity": False,
            "emotive_voice": False,
            "topic_jokes": False,
            "topic_facts": False,
            "topic_relevant": False,
            "topic_pop_culture": True,
        }
        picked = []
        with patch("core.game_modules.get_module_for_game", return_value=fake_mod):
            for _ in range(4):
                # Simulate fresh process restart on EVERY draw
                mgr = CompanionChitChatManager(gm, engine=None)
                mgr.stop()
                ang, seed = mgr._pick_idle_banter_angle(settings, game_id="elite_dangerous_64")
                self.assertEqual(ang, "pop_culture")
                picked.append(seed)

        self.assertEqual(set(picked), {"Franchise A", "Franchise B", "Franchise C", "Franchise D"})
        self.assertEqual(len(picked), 4)

    def test_record_chitchat_history_cap_1000_and_compact_prompt_window(self):
        profile_store = {"display_name": "Elite Dangerous", "chitchat_history": []}
        gm = GameManager.__new__(GameManager)
        gm._lock = threading.RLock()
        gm.data = {"active_profile": "elite_dangerous_64", "profiles": {"elite_dangerous_64": profile_store}}
        gm._save_profiles = lambda data, target_game_id=None: None

        for i in range(1050):
            gm.record_chitchat_history("elite_dangerous_64", f"banter: unique line number {i}")
        self.assertEqual(len(profile_store["chitchat_history"]), 1000)
        self.assertEqual(profile_store["chitchat_history"][0], "banter: unique line number 50")
        self.assertEqual(profile_store["chitchat_history"][-1], "banter: unique line number 1049")

        # Prompt anti-repetition window stays compact (<= 30 raw lines) + compact theme banlist
        gm.record_chitchat_deck_usage("elite_dangerous_64", "pop_culture", "Firefly")
        gm.active_extensions = {}
        gm.active_telemetry_adapter = None
        mgr = CompanionChitChatManager(gm, engine=None)
        mgr.stop()
        prompt = mgr._build_chitchat_prompt(
            "elite_dangerous_64",
            "Cruising",
            {
                "frequency": "occasional",
                "screen_peek": False,
                "allow_profanity": False,
                "emotive_voice": False,
                "topic_jokes": False,
                "topic_facts": False,
                "topic_relevant": True,
                "topic_pop_culture": True,
            },
            banter_angle="pop_culture",
            theme_seed="The Expanse",
            state_snapshot={},
        )
        self.assertIn("last 30 remarks", prompt)
        self.assertIn("RECENTLY COVERED THEMES/FRANCHISES", prompt)
        self.assertIn("Firefly", prompt)
        self.assertNotIn("unique line number 100;", prompt)


class TestEngineCrewVoiceFilterIntegration(unittest.TestCase):
    def test_resolve_and_apply_crew_comms_filter_economy_tts(self):
        from core.engine import SolenethEngine

        ext = load_bundled_extension("elite_dangerous")
        eng = SolenethEngine.__new__(SolenethEngine)
        eng.is_running = True
        eng._kill_playback_flag = False
        eng._tts_playback_lock = asyncio.Lock()
        eng._text_queue = asyncio.Queue()
        eng.config_getter = lambda: {}
        eng.is_effective_game_mode_active = lambda: True
        eng.is_game_economy_mode_active = lambda: True
        eng.get_voice_pace = lambda: "natural"
        eng._handle_tts_failure = MagicMock()

        adapter = SimpleNamespace(
            is_active=lambda: True,
            get_state=lambda: {"on_foot": True, "in_srv": False},
        )
        profile = {"display_name": "Elite Dangerous", "module_id": "elite_dangerous", "secure_comms_remote_filter": True}
        gm = SimpleNamespace(
            data={"active_profile": "elite_dangerous_64"},
            active_telemetry_adapter=adapter,
            active_extensions={"elite_dangerous": ext},
            get_profile=lambda gid: profile,
            is_game_mode_active=lambda: True,
        )
        eng.game_mgr = gm
        eng.game_engine = None

        cfg = eng._resolve_active_crew_voice_filter()
        self.assertIsInstance(cfg, dict)
        self.assertEqual(cfg["preset"], "secure_comms")

        # Toggle off -> None
        profile["secure_comms_remote_filter"] = False
        self.assertIsNone(eng._resolve_active_crew_voice_filter())
        profile["secure_comms_remote_filter"] = True

        # Non-game mode -> None
        eng.is_effective_game_mode_active = lambda: False
        self.assertIsNone(eng._resolve_active_crew_voice_filter())
        eng.is_effective_game_mode_active = lambda: True

        # Verify Economy REST TTS applies secure comms filter on crew speech and skips on ambient radio / preview
        low_pcm = _sine_pcm(60.0, duration_sec=0.25)

        class _FakeResp:
            def __init__(self, data: bytes):
                self.candidates = [SimpleNamespace(content=SimpleNamespace(parts=[SimpleNamespace(inline_data=SimpleNamespace(data=data))]))]

        async def _async_gen(**kw):
            return _FakeResp(low_pcm)

        fake_client = SimpleNamespace(
            models=SimpleNamespace(generate_content=lambda **kw: _FakeResp(low_pcm)),
            aio=SimpleNamespace(models=SimpleNamespace(generate_content=_async_gen)),
        )
        eng._extract_pcm_24k_from_audio_bytes = lambda raw: raw

        async def _run():
            crew_chunks = []
            await eng._stream_synthesize_speech_unlocked(
                text="Copy that, Commander.",
                tts_engine="gemini-3.8-flash-tts",
                voice_name="Seraphina",
                client=fake_client,
                on_pcm_chunk=crew_chunks.append,
                apply_crew_comms_filter=True,
            )
            ambient_chunks = []
            await eng._stream_synthesize_speech_unlocked(
                text="Pad 04 cleared.",
                tts_engine="gemini-3.8-flash-lite-tts",
                voice_name="Achernar",
                client=fake_client,
                on_pcm_chunk=ambient_chunks.append,
                feature_tag="elite_ambient_radio",
                apply_crew_comms_filter=False,
            )
            preview_chunks = []
            await eng._stream_synthesize_speech_unlocked(
                text="Preview line.",
                tts_engine="gemini-3.8-flash-tts",
                voice_name="Seraphina",
                client=fake_client,
                on_pcm_chunk=preview_chunks.append,
                allow_when_stopped=True,
            )
            return b"".join(crew_chunks), b"".join(ambient_chunks), b"".join(preview_chunks)

        crew_out, ambient_out, preview_out = asyncio.run(_run())
        self.assertEqual(len(crew_out), len(low_pcm))
        # Crew output has 60Hz heavily attenuated by secure comms filter; ambient & preview stay untouched
        self.assertLess(_rms(crew_out), _rms(low_pcm) * 0.25)
        self.assertEqual(ambient_out, low_pcm)
        self.assertEqual(preview_out, low_pcm)


class TestBackpackTelemetryAndStationProtocolFilter(unittest.TestCase):
    def setUp(self):
        self.ext = load_bundled_extension("elite_dangerous")
        self.assertIsNotNone(self.ext)

    def test_on_foot_jokes_remove_false_inventory_premises_and_keep_deck_size(self):
        mod_path = pathlib.Path("assets/game_modules/elite_dangerous/module.json")
        raw = json.loads(mod_path.read_text(encoding="utf-8"))
        ok, sanitized, msg = validate_game_module(raw)
        self.assertTrue(ok, msg)

        jokes = sanitized["chitchat_context_decks"]["on_foot"]["jokes"]
        self.assertGreaterEqual(len(jokes), 12)
        joined = "\n".join(jokes).lower()
        self.assertNotIn("forgetting a medkit", joined)
        self.assertNotIn("forty stolen cocktail recipes", joined)

    def test_declarative_adapter_polls_backpack_json_and_summarizes_on_foot(self):
        from core.game_modules import get_module_for_game
        from core.telemetry.declarative import DeclarativeFileTelemetryAdapter

        with tempfile.TemporaryDirectory() as tmpdir:
            tdir = pathlib.Path(tmpdir)
            (tdir / "Backpack.json").write_text(
                json.dumps(
                    {
                        "timestamp": "2026-12-20T21:28:16Z",
                        "event": "Backpack",
                        "Items": [{"Name": "healthmonitor", "Name_Localised": "Health Monitor", "Count": 1}],
                        "Components": [{"Name": "graphene", "Name_Localised": "Graphene", "Count": 3}],
                        "Consumables": [
                            {"Name": "healthpack", "Name_Localised": "Medkit", "Count": 1},
                            {"Name": "energycell", "Name_Localised": "Energy Cell", "Count": 2},
                        ],
                        "Data": [{"Name": "culinaryrecipes", "Name_Localised": "Culinary Recipes", "Count": 2}],
                    }
                ),
                encoding="utf-8",
            )
            mod = get_module_for_game("elite_dangerous")
            prof = {
                "display_name": "Elite Dangerous",
                "module_id": "elite_dangerous",
                "telemetry": dict(mod["telemetry"], dir=str(tdir)),
            }
            adapter = DeclarativeFileTelemetryAdapter("elite_dangerous_64", profile=prof, journal_dir=str(tdir))
            adapter.state["active"] = True
            adapter.flags["on_foot"] = True
            adapter._poll_companion_files()
            st = adapter.get_state()
            self.assertEqual(st["backpack_consumables"], [{"name": "Medkit", "count": 1}, {"name": "Energy Cell", "count": 2}])
            self.assertEqual(st["backpack_items"], [{"name": "Health Monitor", "count": 1}])
            self.assertEqual(st["backpack_components"], [{"name": "Graphene", "count": 3}])
            self.assertEqual(st["backpack_data"], [{"name": "Culinary Recipes", "count": 2}])

            summary = adapter.get_summary_prompt_context()
            self.assertIn("- Suit Backpack: Consumables: Medkit x1, Energy Cell x2", summary)
            self.assertIn("Items: Health Monitor x1", summary)
            self.assertIn("Data: Culinary Recipes x2", summary)
            self.assertIn("Components: Graphene x3", summary)

    def test_on_foot_chitchat_grounding_and_joke_prompt_rule(self):
        with_bp = {
            "on_foot": True,
            "on_foot_exterior": True,
            "star_system": "Los",
            "station": "Chua's Serenity",
            "backpack_consumables": [
                {"name": "Medkit", "count": 1},
                {"name": "Energy Cell", "count": 2},
            ],
            "backpack_data": [{"name": "Culinary Recipes", "count": 2}],
        }
        ctx_bp = self.ext.describe_chitchat_context(with_bp)
        self.assertIn("LIVE SUIT CONSUMABLES", ctx_bp["grounding"])
        self.assertIn("Medkit x1", ctx_bp["grounding"])
        self.assertIn("Energy Cell x2", ctx_bp["grounding"])
        self.assertIn("STRICT ACCURACY", ctx_bp["grounding"])
        self.assertIn("Culinary Recipes x2", ctx_bp["grounding"])

        without_bp = {
            "on_foot": True,
            "on_foot_exterior": True,
            "star_system": "Los",
            "station": "Chua's Serenity",
        }
        ctx_no_bp = self.ext.describe_chitchat_context(without_bp)
        self.assertNotIn("LIVE SUIT CONSUMABLES", ctx_no_bp["grounding"])
        self.assertIn("STRICT ACCURACY", ctx_no_bp["grounding"])

        gm = MagicMock()
        gm.get_profile.return_value = {"display_name": "Elite Dangerous", "chitchat_history": [], "chitchat_deck_usage": {}}
        gm.get_callsign.return_value = "Commander"
        gm.is_character_roster_enabled.return_value = False
        gm.get_chitchat_deck_usage.return_value = {}
        gm.active_extensions = {"elite_dangerous": self.ext}
        gm.active_telemetry_adapter = None

        mgr = CompanionChitChatManager(gm, engine=None)
        mgr.stop()
        prompt = mgr._build_chitchat_prompt(
            "elite_dangerous_64",
            "Commander is ON FOOT",
            {"frequency": "occasional", "screen_peek": False, "allow_profanity": False, "emotive_voice": False},
            banter_angle="joke",
            theme_seed="spending five minutes hunting for the settlement power switch",
            state_snapshot=with_bp,
        )
        self.assertIn("strictly consistent with live telemetry", prompt)
        self.assertIn("Medkit x1", prompt)

    def test_station_protocol_receive_text_filtered_while_real_npc_chatter_passes(self):
        gm = MagicMock()
        gm.game_mode_enabled = True
        gm.active_profile = "elite_dangerous_64"
        gm.get_profile.return_value = {"display_name": "Elite Dangerous", "process_name": "EliteDangerous64.exe"}
        gm.active_telemetry_adapter = None
        gm.active_extensions = {"elite_dangerous": self.ext}
        fake_eng = SimpleNamespace(is_running=True)
        mgr = CompanionChitChatManager(gm, engine=fake_eng)
        mgr.stop()
        mgr._get_settings = lambda gid: {"frequency": "chatty", "chat_npc": True, "chat_translate": True}
        mgr._is_suppressed_by_companion = lambda gid: False
        dispatched = []
        mgr._dispatch_or_defer_chat_prompt = lambda gid, prompt, ttl_sec=15.0: dispatched.append(prompt) or True

        with patch("core.game_triggers._is_game_process_actively_running", return_value=True):
            suppressed_events = [
                {
                    "event": "ReceiveText",
                    "From": "Chua's Serenity",
                    "Message": "$DockingChatter_Neutral;",
                    "Message_Localised": "Ensure to observe starport protocol during your visit, pilot.",
                    "Channel": "npc",
                },
                {
                    "event": "ReceiveText",
                    "From": "Jaques Station",
                    "Message": "$DockingChatter_Allied;",
                    "Message_Localised": "Welcome back, friend.",
                    "Channel": "npc",
                },
                {
                    "event": "ReceiveText",
                    "From": "Chua's Serenity",
                    "Message": "$STATION_docking_cancelled;",
                    "Message_Localised": "Docking request cancelled.",
                    "Channel": "npc",
                },
                {
                    "event": "ReceiveText",
                    "From": "Chua's Serenity",
                    "Message": "$DockingOffenceCleared;",
                    "Message_Localised": "Docking offence cleared.",
                    "Channel": "npc",
                },
            ]
            for ev in suppressed_events:
                self.assertFalse(mgr.on_telemetry_event("elite_dangerous_64", "ReceiveText", ev, {}), ev)
            self.assertEqual(dispatched, [])

            # Real NPC chatter still dispatches
            self.assertTrue(
                mgr.on_telemetry_event(
                    "elite_dangerous_64",
                    "ReceiveText",
                    {
                        "event": "ReceiveText",
                        "From": "Beluga Liner",
                        "Message": "$CruiseLiner_SCPatrol01;",
                        "Message_Localised": "This liner is in the top 1% of all liners out there.",
                        "Channel": "npc",
                    },
                    {},
                )
            )
            self.assertEqual(len(dispatched), 1)
            mgr._last_chat_relay_ts = 0.0

            # Pad block warning is not swallowed
            self.assertTrue(
                mgr.on_telemetry_event(
                    "elite_dangerous_64",
                    "ReceiveText",
                    {
                        "event": "ReceiveText",
                        "From": "Chua's Serenity",
                        "Message": "$DockingPadBlockWarningComms;",
                        "Message_Localised": "Pad loitering warning.",
                        "Channel": "npc",
                    },
                    {},
                )
            )
            self.assertEqual(len(dispatched), 2)


class TestCombatCargoSuppressionAndExpandedKnowledgeDecks(unittest.TestCase):
    def test_combat_weapons_deployed_suppresses_cargo_but_mining_allows_it(self):
        from core.game_extensions import load_bundled_submodule

        ext_mod = load_bundled_submodule("elite_dangerous", "extension")
        ext = load_bundled_extension("elite_dangerous")

        # Pure combat loadout
        c_cls = ext_mod.classify_ship_hardpoints([
            {"Slot": "LargeHardpoint1", "Item": "hpt_multicannon_gimbal_large"},
            {"Slot": "TinyHardpoint1", "Item": "hpt_heatsinklauncher_turret_tiny"},
            {"Slot": "Slot04_Size5", "Item": "int_passengercabin_size5_class2"},
        ])
        self.assertTrue(c_cls["has_weapons"])
        self.assertFalse(c_cls["has_mining_tools"])
        self.assertTrue(c_cls["has_passenger_cabin"])

        # Mining-only loadout
        m_cls = ext_mod.classify_ship_hardpoints([
            {"Slot": "MediumHardpoint1", "Item": "hpt_mininglaser_fixed_medium"},
            {"Slot": "MediumHardpoint2", "Item": "hpt_mining_abrblstr_fixed_medium"},
        ])
        self.assertFalse(m_cls["has_weapons"])
        self.assertTrue(m_cls["has_mining_tools"])

        # Combat ship with hardpoints deployed in normal space -> combat mode + suppress cargo
        combat_st = {
            "star_system": "Lave",
            "hardpoints_deployed": True,
            "analysis_mode": False,
            "has_weapons": True,
            "has_mining_tools": False,
            "docked": False,
            "supercruise": False,
            "on_foot": False,
            "in_srv": False,
            "cargo_count": 20,
            "cargo_items": [{"name": "Gold", "count": 20}],
        }
        self.assertTrue(ext.is_combat_weapons_deployed(combat_st))
        c_ctx = ext.describe_chitchat_context(combat_st)
        self.assertEqual(c_ctx["context_mode"], "combat")
        self.assertTrue(c_ctx["suppress_cargo_grounding"])
        self.assertTrue(c_ctx["suppress_route_grounding"])

        gm = MagicMock()
        gm.get_profile.return_value = {"display_name": "Elite Dangerous", "chitchat_history": [], "chitchat_deck_usage": {}}
        gm.get_callsign.return_value = "Commander"
        gm.get_chitchat_deck_usage.return_value = {}
        gm.is_character_roster_enabled.return_value = False
        gm.get_ship_pet_settings.return_value = {"enabled": False}
        gm.active_extensions = {"elite_dangerous": ext}
        gm.active_telemetry_adapter = None

        mgr = CompanionChitChatManager(gm, engine=None)
        mgr.stop()
        prompt = mgr._build_chitchat_prompt(
            "elite_dangerous_64",
            "Weapons HOT",
            {
                "frequency": "occasional",
                "allow_profanity": False,
                "emotive_voice": False,
                "topic_jokes": False,
                "topic_facts": False,
                "topic_relevant": True,
                "topic_pop_culture": False,
            },
            banter_angle="goal_checkin",
            state_snapshot=combat_st,
            ext_ctx=c_ctx,
        )
        self.assertIn("ACTIVE COMBAT / WEAPONS DEPLOYED RULE", prompt)
        self.assertNotIn("LIVE CARGO HOLD", prompt)
        self.assertNotIn("Gold x20", prompt)

        # Mining-only ship with hardpoints deployed -> NOT combat mode
        mining_st = dict(combat_st, has_weapons=False, has_mining_tools=True)
        self.assertFalse(ext.is_combat_weapons_deployed(mining_st))

        # Dual-role ship in Analysis Mode -> NOT combat mode; in Combat Mode -> combat mode
        dual_analysis = dict(combat_st, has_weapons=True, has_mining_tools=True, analysis_mode=True)
        dual_combat = dict(dual_analysis, analysis_mode=False)
        self.assertFalse(ext.is_combat_weapons_deployed(dual_analysis))
        self.assertTrue(ext.is_combat_weapons_deployed(dual_combat))

    def test_core_mining_hardpoints_and_ring_danger_do_not_trigger_combat_chitchat(self):
        from core.game_extensions import load_bundled_submodule

        ext_mod = load_bundled_submodule("elite_dangerous", "extension")
        ext = load_bundled_extension("elite_dangerous")
        ext._last_mining_activity_ts = 0.0
        ext._last_asteroid_cracked_ts = 0.0
        ext._last_real_combat_ts = 0.0

        # 1. Type-11 Prospector (lakonminer) loadout classification
        type11_mods = [
            {"Slot": "LargeMiningHardpoint1", "Item": "hpt_miningtoolv2_fixed_large"},
            {"Slot": "MediumMiningHardpoint1", "Item": "hpt_mining_subsurfdispmisle_fixed_medium"},
            {"Slot": "MediumMiningHardpoint2", "Item": "hpt_mining_seismchrgwarhd_fixed_medium"},
            {"Slot": "SmallMiningHardpoint1", "Item": "hpt_mining_abrblstr_fixed_small"},
            {"Slot": "MediumHardpoint3", "Item": "hpt_multicannon_gimbal_medium"},
        ]
        cls_t11 = ext_mod.classify_ship_hardpoints(type11_mods)
        self.assertTrue(cls_t11["has_weapons"])
        self.assertTrue(cls_t11["has_mining_tools"])

        mining_only_t11 = [
            {"Slot": "LargeMiningHardpoint1", "Item": "hpt_miningtoolv2_fixed_large"},
        ]
        cls_only = ext_mod.classify_ship_hardpoints(mining_only_t11)
        self.assertFalse(cls_only["has_weapons"])
        self.assertTrue(cls_only["has_mining_tools"])

        # 2. Core mining in Analysis Mode with ring proximity is_in_danger / in_combat -> NOT combat
        mining_core_st = {
            "star_system": "Col 285 Sector ZK-O d6-149",
            "hardpoints_deployed": True,
            "analysis_mode": True,
            "is_in_danger": True,
            "in_combat": True,
            "has_weapons": True,
            "has_mining_tools": True,
            "docked": False,
            "supercruise": False,
            "on_foot": False,
            "in_srv": False,
            "cargo_count": 120,
            "cargo_items": [{"name": "Platinum", "count": 120}],
        }
        self.assertFalse(ext.is_combat_weapons_deployed(mining_core_st))
        self.assertTrue(ext.is_mining_hardpoints_active(mining_core_st))
        m_ctx = ext.describe_chitchat_context(mining_core_st)
        self.assertIsInstance(m_ctx, dict)
        self.assertEqual(m_ctx["context_mode"], "")
        self.assertTrue(m_ctx["suppress_combat_mood"])
        self.assertIn("ACTIVE MINING OPERATIONS RULE", m_ctx["grounding"])

        # 3. End-to-end _build_chitchat_prompt suppresses combat rule & adrenaline vocal delivery, keeps Platinum cargo
        gm = MagicMock()
        gm.get_profile.return_value = {"display_name": "Elite Dangerous", "chitchat_history": [], "chitchat_deck_usage": {}}
        gm.get_callsign.return_value = "Commander"
        gm.get_chitchat_deck_usage.return_value = {}
        gm.is_character_roster_enabled.return_value = False
        gm.get_ship_pet_settings.return_value = {"enabled": False}
        gm.active_extensions = {"elite_dangerous": ext}
        gm.active_telemetry_adapter = None

        mgr = CompanionChitChatManager(gm, engine=None)
        mgr.stop()
        prompt = mgr._build_chitchat_prompt(
            "elite_dangerous_64",
            "Cracking a Platinum core asteroid",
            {
                "frequency": "occasional",
                "allow_profanity": False,
                "emotive_voice": True,
                "topic_jokes": False,
                "topic_facts": False,
                "topic_relevant": True,
                "topic_pop_culture": False,
            },
            banter_angle="goal_checkin",
            state_snapshot=mining_core_st,
            ext_ctx=m_ctx,
        )
        self.assertNotIn("ACTIVE COMBAT / WEAPONS DEPLOYED RULE", prompt)
        self.assertNotIn("adrenaline-charged combat pace", prompt)
        self.assertIn("ACTIVE MINING OPERATIONS RULE", prompt)
        self.assertIn("Platinum x120", prompt)

        # 4. Pure mining ship with is_in_danger / in_combat -> NOT combat
        pure_mining_st = dict(mining_core_st, has_weapons=False, has_mining_tools=True, analysis_mode=False)
        self.assertFalse(ext.is_combat_weapons_deployed(pure_mining_st))

        # 5. Dual-role ship actively mining in Combat Mode (no hostile target) -> NOT combat
        ext.on_telemetry_event("elite_dangerous_64", "ProspectedAsteroid", {"event": "ProspectedAsteroid"}, mining_core_st)
        dual_mining_combat_hud = dict(mining_core_st, analysis_mode=False, target_locked=False)
        self.assertFalse(ext.is_combat_weapons_deployed(dual_mining_combat_hud))

        # 6. AsteroidCracked followed by ShieldState(ShieldsUp=False) does NOT falsely trigger combat
        ext.on_telemetry_event("elite_dangerous_64", "AsteroidCracked", {"event": "AsteroidCracked"}, mining_core_st)
        ext.on_telemetry_event("elite_dangerous_64", "ShieldState", {"event": "ShieldState", "ShieldsUp": False}, mining_core_st)
        self.assertFalse(ext.is_combat_weapons_deployed(dual_mining_combat_hud))

        # 7a. Locking a Wanted hostile ship in Combat Mode flips to combat
        hostile_tgt_st = dict(
            dual_mining_combat_hud,
            target_locked=True,
            target_ship="Krait Mk II",
            target_legal_status="Wanted",
        )
        self.assertTrue(ext.is_combat_weapons_deployed(hostile_tgt_st))
        self.assertEqual(ext.describe_chitchat_context(hostile_tgt_st)["context_mode"], "combat")

        # 7b. Actual UnderAttack flips even Analysis Mode mining to combat
        ext.on_telemetry_event("elite_dangerous_64", "UnderAttack", {"event": "UnderAttack", "Target": "You"}, mining_core_st)
        self.assertTrue(ext.is_combat_weapons_deployed(mining_core_st))
        self.assertEqual(ext.describe_chitchat_context(mining_core_st)["context_mode"], "combat")

        # 8. SupercruiseEntry / FSDJump / Docked clears mining & combat timestamps
        ext.on_telemetry_event("elite_dangerous_64", "SupercruiseEntry", {"event": "SupercruiseEntry"}, {"star_system": "Col 285 Sector ZK-O d6-149"})
        self.assertEqual(ext._last_mining_activity_ts, 0.0)
        self.assertEqual(ext._last_asteroid_cracked_ts, 0.0)
        self.assertEqual(ext._last_real_combat_ts, 0.0)
        # Now deploying weapons in Combat Mode properly enters combat mode
        self.assertTrue(ext.is_combat_weapons_deployed(dual_mining_combat_hud))

        # Verify FSDJump & Docked also reset mining state
        ext.on_telemetry_event("elite_dangerous_64", "MiningRefined", {"event": "MiningRefined"}, mining_core_st)
        self.assertGreater(ext._last_mining_activity_ts, 0.0)
        ext.on_telemetry_event("elite_dangerous_64", "Docked", {"event": "Docked", "StationName": "Test Port"}, {"star_system": "Sol", "docked": True})
        self.assertEqual(ext._last_mining_activity_ts, 0.0)
        ext.on_telemetry_event("elite_dangerous_64", "LaunchDrone", {"event": "LaunchDrone", "Type": "Prospector"}, mining_core_st)
        self.assertGreater(ext._last_mining_activity_ts, 0.0)
        ext.on_telemetry_event("elite_dangerous_64", "FSDJump", {"event": "FSDJump", "StarSystem": "Sol"}, {"star_system": "Sol"})
        self.assertEqual(ext._last_mining_activity_ts, 0.0)

    def test_expanded_decks_rotate_all_four_fact_buckets_and_avoid_cliches(self):
        mod_path = pathlib.Path("assets/game_modules/elite_dangerous/module.json")
        raw_txt = mod_path.read_text(encoding="utf-8")
        self.assertNotIn("polishing chrome", raw_txt.lower())
        self.assertNotIn("kessel run", raw_txt.lower())
        ok, sanitized, msg = validate_game_module(json.loads(raw_txt))
        self.assertTrue(ok, msg)
        self.assertGreaterEqual(len(sanitized["chitchat_lore_topics"]), 100)
        self.assertGreaterEqual(len(sanitized["chitchat_community_topics"]), 50)
        self.assertGreaterEqual(len(sanitized["chitchat_realworld_trivia_topics"]), 90)
        self.assertGreaterEqual(len(sanitized["chitchat_earth_history_topics"]), 50)
        self.assertGreaterEqual(len(sanitized["chitchat_joke_topics"]), 85)
        self.assertGreaterEqual(len(sanitized["chitchat_pop_culture_topics"]), 85)
        self.assertIn("combat", sanitized["chitchat_context_decks"])
        self.assertIn("passengers", sanitized["chitchat_context_decks"])

        # Verify 4-way fact sub-deck rotation covers all 4 tags in 4 consecutive draws
        fake_mod = {
            "chitchat_lore_topics": ["L1"],
            "chitchat_community_topics": ["C1"],
            "chitchat_realworld_trivia_topics": ["R1"],
            "chitchat_earth_history_topics": ["E1"],
        }
        gm = GameManager.__new__(GameManager)
        gm._lock = threading.RLock()
        gm.data = {"active_profile": "elite_dangerous_64", "profiles": {"elite_dangerous_64": {"chitchat_history": [], "chitchat_deck_usage": {}}}}
        gm._save_profiles = lambda data, target_game_id=None: None
        mgr = CompanionChitChatManager(gm, engine=None)
        mgr.stop()
        settings = {
            "frequency": "occasional",
            "allow_profanity": False,
            "emotive_voice": False,
            "topic_jokes": False,
            "topic_facts": True,
            "topic_relevant": False,
            "topic_pop_culture": False,
        }
        tags = set()
        with patch("core.game_modules.get_module_for_game", return_value=fake_mod):
            for _ in range(5):
                ang, seed = mgr._pick_idle_banter_angle(settings, game_id="elite_dangerous_64")
                self.assertEqual(ang, "fact")
                tags.add(seed.split("]", 1)[0] + "]")
        self.assertEqual(
            tags,
            {"[LORE]", "[COMMUNITY & GALAXY]", "[REAL-WORLD SPACE/SCIENCE]", "[OLD EARTH HISTORY]", "[FREE-ROAM]"},
        )

        # Verify semantic keyword overlap deprioritizes recently discussed topics
        picked_first = []
        with mgr._lock:
            picked_first.append(
                mgr._draw_from_deck_locked(
                    "elite_dangerous_64",
                    "semtest",
                    [
                        "Thargoid Titans attacking Sol defenses",
                        "Ancient Polynesian celestial wayfinding across Pacific swells",
                    ],
                    avoid_blob="we just talked about thargoid titans invading defenses last hour",
                    deck_usage={},
                )
            )
        self.assertIn("Polynesian", picked_first[0])

    def test_locked_nav_destination_grounding_and_supercruise_station_guard(self):
        from core.telemetry.declarative import DeclarativeFileTelemetryAdapter

        mod_data = json.loads(pathlib.Path("assets/game_modules/elite_dangerous/module.json").read_text(encoding="utf-8"))
        # 1. DeclarativeTelemetryAdapter reads Destination.Name_Localised -> Destination.Name and surfaces it in summary
        with tempfile.TemporaryDirectory() as tmp:
            status_path = pathlib.Path(tmp) / "Status.json"
            status_path.write_text(json.dumps({
                "Flags": 16,  # supercruise
                "Destination": {"System": 12345, "Body": 2, "Name": "Robigo Mines"},
            }), encoding="utf-8")
            with patch("core.game_modules.get_module_for_game", return_value=mod_data):
                adp = DeclarativeFileTelemetryAdapter(
                    "elite_dangerous_64",
                    {"display_name": "Elite Dangerous", "module_id": "elite_dangerous"},
                    journal_dir=tmp,
                )
            adp.telemetry_dir = tmp
            adp.status_file_path = str(status_path)
            adp._poll_status_file()
            st = adp.get_state()
            self.assertEqual(st.get("destination_name"), "Robigo Mines")
            summary = adp.get_summary_prompt_context()
            self.assertIn("- Locked Destination: Robigo Mines", summary)

            # Prefer Name_Localised when present
            status_path.write_text(json.dumps({
                "Flags": 16,
                "Destination": {"System": 12345, "Body": 2, "Name": "$STATION_RAW;", "Name_Localised": "Robigo Mines"},
            }), encoding="utf-8")
            adp._poll_status_file()
            self.assertEqual(adp.get_state().get("destination_name"), "Robigo Mines")

        # 2. CompanionChitChatManager surfaces Robigo Mines in route grounding, event context, and prompt (no screen peek)
        ext = load_bundled_extension("elite_dangerous")
        gm = MagicMock()
        gm.get_profile.return_value = {"display_name": "Elite Dangerous", "chitchat_history": [], "chitchat_deck_usage": {}}
        gm.get_callsign.return_value = "Commander"
        gm.get_chitchat_deck_usage.return_value = {}
        gm.is_character_roster_enabled.return_value = False
        gm.get_ship_pet_settings.return_value = {"enabled": False}
        gm.ed_plotter = None
        gm.active_extensions = {"elite_dangerous": ext}
        gm.active_telemetry_adapter = None

        mgr = CompanionChitChatManager(gm, engine=None)
        mgr.stop()
        sc_state = {
            "star_system": "Robigo",
            "supercruise": True,
            "docked": False,
            "destination_name": "Robigo Mines",
            "route_destination": None,
            "route_jumps": 0,
        }
        route_g = mgr._format_live_route_grounding(sc_state)
        self.assertIn("Locked Nav Destination (Status.json): Robigo Mines", route_g)
        self.assertIn("STRICT DESTINATION ACCURACY", route_g)
        self.assertIn("Robigo Mines", route_g)

        ev_ctx = mgr._enrich_event_context("FSDJump", {"StarSystem": "Robigo"}, sc_state)
        self.assertIn("LockedDestination=Robigo Mines", ev_ctx)

        prompt = mgr._build_chitchat_prompt(
            "elite_dangerous_64",
            "Cruising through supercruise in Robigo toward locked destination Robigo Mines",
            {
                "frequency": "occasional",
                "allow_profanity": False,
                "emotive_voice": False,
                "topic_jokes": False,
                "topic_facts": False,
                "topic_relevant": True,
                "topic_pop_culture": False,
            },
            banter_angle="goal_checkin",
            state_snapshot=sc_state,
        )
        self.assertIn("Locked Nav Destination (Status.json): Robigo Mines", prompt)
        self.assertIn("LOCKED NAV DESTINATION: Robigo Mines", prompt)

        # 3. extension._resolve_live_station_context ignores stale ambient_radio station while in supercruise
        prev_radio = ext.ambient_radio
        try:
            ext.ambient_radio = SimpleNamespace(
                _lock=threading.RLock(),
                _ctx={"station_name": "Hauser's Reach", "station_type": "Coriolis"},
            )
            st_name, st_type = ext._resolve_live_station_context({"supercruise": True, "station": "", "station_type": ""})
            self.assertEqual((st_name, st_type), ("", ""))
            ext_g = ext.describe_chitchat_grounding(sc_state)
            self.assertIn("LOCKED NAV DESTINATION: Robigo Mines", ext_g)
            self.assertNotIn("Hauser's Reach", ext_g)
        finally:
            ext.ambient_radio = prev_radio

    def test_free_roam_and_batched_web_discovery_settings_cache_dedup_and_ui(self):
        from core.gui_bridge import GuiBridge

        # 1. Settings persistence (default True, toggleable to False, preserved across pause/resume)
        profile_store = {"display_name": "Elite Dangerous", "chitchat_history": [], "chitchat_deck_usage": {}}
        gm = GameManager.__new__(GameManager)
        gm._lock = threading.RLock()
        gm.data = {"active_profile": "elite_dangerous_64", "profiles": {"elite_dangerous_64": profile_store}}
        gm._save_profiles = lambda data, target_game_id=None: None

        self.assertTrue(gm.get_chitchat_settings("elite_dangerous_64")["topic_web_discovery"])
        gm.set_chitchat_settings("elite_dangerous_64", frequency="occasional", topic_web_discovery=False)
        self.assertFalse(gm.get_chitchat_settings("elite_dangerous_64")["topic_web_discovery"])
        gm.set_chitchat_paused("elite_dangerous_64", True)
        self.assertFalse(gm.get_chitchat_settings("elite_dangerous_64")["topic_web_discovery"])
        gm.set_chitchat_paused("elite_dangerous_64", False)
        self.assertFalse(gm.get_chitchat_settings("elite_dangerous_64")["topic_web_discovery"])

        # Companion bridge update_chatter_settings accepts topic_web_discovery
        gb = GuiBridge.__new__(GuiBridge)
        gb.game_mgr = gm
        gb._engine = None
        gb._companion_server = None
        gb._is_shutting_down = False
        gb._js_event_queue = SimpleNamespace(put_nowait=lambda x: None)
        gb._ensure_js_dispatcher = lambda: None
        gb._get_active_extension_for_game = lambda gid: None
        gb._broadcast_quick_controls_update = lambda gid: None
        gb._on_engine_event = lambda *a, **kw: None
        gb.get_game_callout_toggles = lambda gid: []
        gb.get_game_ambient_radio_settings = lambda gid: {"frequency": "off"}
        gb._collect_chatter_settings_snapshot = lambda gid: {"ok": True, "chitchat": gm.get_chitchat_settings(gid)}
        upd = gb._handle_companion_action(
            "update_chatter_settings",
            {"game_id": "elite_dangerous_64", "chitchat": {"topic_web_discovery": True}},
        )
        self.assertTrue(upd["ok"])
        self.assertTrue(upd["chitchat"]["topic_web_discovery"])

        # 2. JSON parser handles fenced/plain arrays and drops malformed entries
        parsed_fenced = CompanionChitChatManager._parse_web_discovery_json(
            '```json\n[{"category":"space_news","headline":"JWST spots rogue world","detail":"Astronomers imaged a cold drifting planet."},{"headline":"Missing detail"}]\n```'
        )
        self.assertEqual(len(parsed_fenced), 1)
        self.assertEqual(parsed_fenced[0]["headline"], "JWST spots rogue world")
        self.assertEqual(CompanionChitChatManager._parse_web_discovery_json("not json at all"), [])

        # 3. Batched cache: 1 fetch serves multiple unseen items, dedupes against history, respects toggle off
        fetch_calls = []
        batch_data = [
            {"category": "community", "headline": "Trailblazers Bridge Opens", "detail": "Commanders finished a new outpost link."},
            {"category": "on_this_day", "headline": "Apollo 8 Lunar Orbit", "detail": "Humans orbited the Moon on Christmas Eve."},
            {"category": "space_news", "headline": "Solar Probe Record Pass", "detail": "Parker Solar Probe set a new speed mark."},
        ]

        def _fake_fetcher(gid, prof):
            fetch_calls.append(gid)
            return list(batch_data)

        mgr = CompanionChitChatManager(gm, engine=None, web_discovery_fetcher=_fake_fetcher)
        mgr.stop()
        st_off = {"frequency": "occasional", "topic_web_discovery": False}
        self.assertIsNone(mgr._fetch_web_discovery_item("elite_dangerous_64", st_off))
        self.assertEqual(len(fetch_calls), 0)

        st_on = {"frequency": "occasional", "topic_web_discovery": True}
        item1 = mgr._fetch_web_discovery_item("elite_dangerous_64", st_on)
        self.assertEqual(item1["headline"], "Trailblazers Bridge Opens")
        self.assertEqual(len(fetch_calls), 1)
        gm.record_chitchat_history("elite_dangerous_64", f"web_discovery: {item1['headline']}")

        item2 = mgr._fetch_web_discovery_item("elite_dangerous_64", st_on)
        self.assertEqual(item2["headline"], "Apollo 8 Lunar Orbit")
        self.assertEqual(len(fetch_calls), 1)  # served from cache!

        # Error backoff returns None cleanly without raising
        def _boom_fetcher(gid, prof):
            raise RuntimeError("offline")

        mgr_err = CompanionChitChatManager(gm, engine=None, web_discovery_fetcher=_boom_fetcher)
        mgr_err.stop()
        self.assertIsNone(mgr_err._fetch_web_discovery_item("elite_dangerous_64", st_on))

        # 4. Prompt formatting for OPEN-ENDED CREATIVE FLEX and LIVE WEB DISCOVERY
        gm.active_extensions = {}
        gm.active_telemetry_adapter = None
        full_settings = gm.get_chitchat_settings("elite_dangerous_64")
        p_free = mgr._build_chitchat_prompt(
            "elite_dangerous_64",
            "Cruising",
            full_settings,
            banter_angle="fact",
            theme_seed="[FREE-ROAM] an obscure NASA mission save",
            state_snapshot={},
        )
        self.assertIn("OPEN-ENDED CREATIVE FLEX", p_free)
        self.assertIn("obscure NASA mission save", p_free)

        p_web = mgr._build_chitchat_prompt(
            "elite_dangerous_64",
            "Cruising",
            full_settings,
            banter_angle="web_discovery",
            web_item=item2,
            state_snapshot={},
        )
        self.assertIn("LIVE WEB DISCOVERY", p_web)
        self.assertIn("Apollo 8 Lunar Orbit", p_web)
        self.assertIn("NEVER say 'I searched the web'", p_web)

        # 5. UI parity markers
        self.assertIn('id="chk-game-chitchat-web-discovery"', pathlib.Path("ui/static/index.html").read_text(encoding="utf-8"))
        self.assertIn("chk-game-chitchat-web-discovery", pathlib.Path("ui/static/games_tab.js").read_text(encoding="utf-8"))
        self.assertIn("chitchat_topic_web_discovery", pathlib.Path("ui/static/games_tab.js").read_text(encoding="utf-8"))
        self.assertIn("['topic_web_discovery', '🌐 Web Discovery']", pathlib.Path("assets/game_modules/elite_dangerous/companion.html").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
