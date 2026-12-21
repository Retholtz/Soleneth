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


if __name__ == "__main__":
    unittest.main()
