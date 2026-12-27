"""
Unit tests for Elite Dangerous Ambient Radio Chatter Engine,
TTSManager (Radio Bandpass DSP, Allegiance Voice Selector, Preemptible Queue),
and Fleet/Squadron Carrier Roster persistence.
"""

from __future__ import annotations

import json
import os
import tempfile
import threading
import time
import unittest
from types import SimpleNamespace

import numpy as np

from core.game_extensions import (
    list_game_extensions,
    load_bundled_extension,
    load_bundled_submodule,
)
from core.game_manager import GameManager
from core.tts_manager import (
    FLOOR_PRIORITY_AMBIENT,
    FLOOR_PRIORITY_PROACTIVE,
    FLOOR_PRIORITY_USER_REPLY,
    PRIORITY_AMBIENT,
    AllegianceVoiceSelector,
    TTSManager,
    apply_radio_bandpass_filter,
)

_ambient_mod = load_bundled_submodule("elite_dangerous", "ambient_radio")
AmbientRadioEngine = _ambient_mod.AmbientRadioEngine
LocalTrafficBuffer = _ambient_mod.LocalTrafficBuffer
_indexer_mod = load_bundled_submodule("elite_dangerous", "journal_indexer")
JournalIndexer = _indexer_mod.JournalIndexer


def _make_pcm_sine(freq_hz: float, duration_sec: float = 0.25, sample_rate: int = 24000, amp: float = 0.5) -> bytes:
    n = int(sample_rate * duration_sec)
    t = np.arange(n, dtype=np.float32) / float(sample_rate)
    sig = amp * np.sin(2.0 * np.pi * freq_hz * t)
    return np.round(sig * 32767.0).astype(np.int16).tobytes()


class _FakeAudioBuffer:
    def __init__(self):
        self.chunks = []
        self.cleared = 0
        self.flushed = 0
        self.ptt_active = False
        self._is_in_speech = False
        self.is_speaking = False

    def clear_output_buffer(self):
        self.cleared += 1
        self.chunks.clear()

    def is_output_empty(self):
        return len(self.chunks) == 0


class _FakeAudioPlayer:
    def __init__(self):
        self.barge_ins = 0

    def trigger_barge_in(self):
        self.barge_ins += 1


class _FakeEngine:
    def __init__(self):
        self.is_speaking = False
        self._is_speaking = False
        self.is_user_speaking = False
        self._user_speaking = False
        self._ptt_active = False
        self.audio = _FakeAudioBuffer()
        self.audio_player = _FakeAudioPlayer()
        self.emitted_chunks = []

    def _emit_tts_pcm_chunk(self, chunk: bytes, sample_rate: int = 24000) -> bool:
        self.emitted_chunks.append(chunk)
        self.audio.chunks.append(chunk)
        return False

    def _finish_tts_output(self):
        self.audio.flushed += 1
        self.audio.chunks.clear()


class TestAmbientRadio(unittest.TestCase):
    def setUp(self):
        self._tmp_dir = tempfile.TemporaryDirectory()
        self._games_dir = os.path.join(self._tmp_dir.name, "games")
        os.makedirs(self._games_dir, exist_ok=True)
        # Seed a minimal isolated elite_dangerous_64 profile inside the temp dir
        self._profile_path = os.path.join(self._games_dir, "elite_dangerous_64.json")
        with open(self._profile_path, "w", encoding="utf-8") as fh:
            json.dump(
                {
                    "display_name": "Elite Dangerous",
                    "module_id": "elite_dangerous",
                    "process_name": "EliteDangerous64.exe",
                },
                fh,
            )
        self.gm = GameManager(profiles_path=None, games_dir=self._games_dir)
        self.gm.data["active_profile"] = "elite_dangerous_64"
        # Isolate unit tests from real %USERPROFILE% Saved Games journals
        self.gm._get_module_local_profile_cfg = lambda *a, **kw: None

    def tearDown(self):
        adapter = getattr(getattr(self, "gm", None), "active_telemetry_adapter", None)
        if adapter is not None and hasattr(adapter, "stop"):
            try:
                adapter.stop()
            except Exception:
                pass
        self._tmp_dir.cleanup()

    def test_receive_text_populates_traffic_buffer_and_ignores_rote_text(self):
        buf = LocalTrafficBuffer(ttl_seconds=480.0, max_entries=15)
        now = 1_000_000.0
        rote_msg = "And remember, this liner is in the top 1% of all liners out there!"

        entry = buf.record_receive_text(
            {
                "event": "ReceiveText",
                "From": "$ShipName_Cruise_Liner;",
                "From_Localised": "Wedding Barge Horizon",
                "Message": rote_msg,
                "Message_Localised": rote_msg,
                "Channel": "npc",
            },
            now=now,
        )
        self.assertIsNotNone(entry)
        self.assertEqual(entry["pilot_name"], "Wedding Barge Horizon")
        # Ensure rote message text is never stored anywhere in the buffer entry
        serialized = json.dumps(buf.get_entries(now=now))
        self.assertNotIn("top 1%", serialized)
        self.assertNotIn("Message", serialized)

        # Player / Squadron / CMDR channels must be ignored
        self.assertIsNone(
            buf.record_receive_text(
                {
                    "event": "ReceiveText",
                    "From_Localised": "CMDR Wingmate",
                    "Message_Localised": "o7 commander",
                    "Channel": "squadron",
                },
                now=now,
            )
        )

        # ShipTargetted (both 1-t and 2-t spellings) populates full metadata and caps at 15 / 8m TTL
        t_entry = buf.record_ship_targeted(
            {
                "event": "ShipTargetted",
                "TargetLocked": True,
                "PilotName_Localised": "Viper Actual",
                "Ship_Localised": "Viper MkIII",
                "Faction": "Sol System Authority",
                "LegalStatus": "Clean",
                "Bounty": 0,
            },
            now=now + 10.0,
        )
        self.assertIsNotNone(t_entry)
        self.assertEqual(t_entry["ship_type"], "Viper MkIII")
        self.assertEqual(t_entry["faction"], "Sol System Authority")

        for i in range(20):
            buf.record_ship_targeted(
                {
                    "event": "ShipTargeted",
                    "TargetLocked": True,
                    "PilotName_Localised": f"Miner {i}",
                    "Ship_Localised": "Type-9 Heavy",
                },
                now=now + 20.0 + i,
            )
        self.assertEqual(len(buf.get_entries(now=now + 40.0)), 15)
        # After 8+ minutes TTL, entries expire
        self.assertEqual(len(buf.get_entries(now=now + 600.0)), 0)

    def test_owned_fleet_and_squadron_carrier_detection_and_random_voice_fallback(self):
        # Configure ambient radio & Fleet Carrier roster
        self.gm.set_ambient_radio_settings(
            "elite_dangerous_64",
            frequency="moderate",
            station_enabled=True,
            npc_enabled=True,
            carrier_enabled=True,
            bandpass_filter=False,
        )
        self.gm.set_carrier_roster_settings(
            "elite_dangerous_64",
            "fleet_carrier",
            enabled=True,
            random_voices=False,
        )
        # Replace Fleet Carrier roster with a single deterministic member for this test
        self.gm.get_profile("elite_dangerous_64")["fleet_carrier_roster"] = []
        self.gm.save_carrier_roster_member(
            "elite_dangerous_64",
            "fleet_carrier",
            {
                "id": "deck_chief",
                "name": "Chief Vance",
                "position": "Flight Deck Chief",
                "voice": "Charon",
                "accent": "scottish",
                "misc": "Gruff veteran who runs a tight tritium bay.",
            },
        )

        # Configure Squadron Carrier with random_voices=True and explicit empty roster
        self.gm.get_profile("elite_dangerous_64")["squadron_carrier_roster"] = []
        self.gm.set_carrier_roster_settings(
            "elite_dangerous_64",
            "squadron_carrier",
            enabled=True,
            random_voices=True,
            identifier="Vanguard Bastion (SQD-777)",
        )

        captured_prompts = []
        captured_voices = []

        def _fake_llm(prompt: str, max_tokens: int) -> str:
            captured_prompts.append(prompt)
            return "Welcome aboard, Commander. Tritium pumps are humming and the bar just tapped a fresh keg."

        def _fake_tts(text: str, voice_name: str, accent: str, pace: str) -> bytes:
            captured_voices.append((voice_name, accent))
            return _make_pcm_sine(1000.0, duration_sec=0.1)

        fake_eng = _FakeEngine()
        tts_mgr = TTSManager(engine=fake_eng)
        radio = AmbientRadioEngine(
            self.gm,
            engine=fake_eng,
            tts_manager=tts_mgr,
            llm_generator=_fake_llm,
            tts_synthesizer=_fake_tts,
            start_loop=False,
        )

        # 1. CarrierStats auto-learns personal Fleet Carrier without overwriting manual entries
        res_stats = radio.handle_telemetry_event(
            "elite_dangerous_64",
            "CarrierStats",
            {"event": "CarrierStats", "Name": "Nostromo", "Callsign": "X9B-42K", "MarketID": 3705123456},
            dispatch_async=False,
        )
        self.assertEqual(res_stats["action"], "carrier_stats_learned")
        self.assertTrue(res_stats["learned"])
        fc_cfg = self.gm.get_carrier_roster_config("elite_dangerous_64", "fleet_carrier")
        self.assertEqual(fc_cfg["identifier"], "Nostromo (X9B-42K)")
        self.assertEqual(fc_cfg["market_id"], 3705123456)

        # 2. DockingGranted at owned Fleet Carrier triggers Fleet Carrier Roster storytelling
        res_fc = radio.handle_telemetry_event(
            "elite_dangerous_64",
            "DockingGranted",
            {
                "event": "DockingGranted",
                "StationName": "X9B-42K",
                "StationType": "FleetCarrier",
                "MarketID": 3705123456,
                "LandingPad": 4,
            },
            state_snapshot={"hull_health": 0.82, "cargo_count": 120},
            dispatch_async=False,
        )
        self.assertIsNotNone(res_fc)
        self.assertEqual(res_fc["action"], "carrier_welcome")
        self.assertEqual(res_fc["roster_kind"], "fleet_carrier")
        self.assertEqual(res_fc["speaker"]["name"], "Chief Vance")
        self.assertEqual(captured_voices[-1], ("Charon", "scottish"))
        self.assertIn("Chief Vance", captured_prompts[-1])
        self.assertIn("82%", captured_prompts[-1])

        # 3. SupercruiseExit at owned Squadron Carrier with random_voices=True picks from TTS voice pool
        res_sq = radio.handle_telemetry_event(
            "elite_dangerous_64",
            "SupercruiseExit",
            {
                "event": "SupercruiseExit",
                "StationName": "SQD-777",
                "StationType": "FleetCarrier",
                "MarketID": 999888777,
            },
            dispatch_async=False,
        )
        self.assertIsNotNone(res_sq)
        self.assertEqual(res_sq["action"], "carrier_welcome")
        self.assertEqual(res_sq["roster_kind"], "squadron_carrier")
        self.assertTrue(bool(captured_voices[-1][0]))

        tts_mgr.stop()

    def test_higher_priority_speech_preempts_and_queues_ambient_playback(self):
        fake_eng = _FakeEngine()
        tts_mgr = TTSManager(engine=fake_eng, max_ambient_queue=3, post_speech_delay_sec=0.05)

        # Enqueue two long ambient clips (~1.2s each)
        long_pcm = _make_pcm_sine(900.0, duration_sec=1.2)
        self.assertTrue(tts_mgr.enqueue_ambient(long_pcm, apply_bandpass=False, sender="ATC-1", start_worker=False))
        self.assertTrue(tts_mgr.enqueue_ambient(long_pcm, apply_bandpass=False, sender="ATC-2", start_worker=False))
        self.assertEqual(tts_mgr.queued_ambient_count(), 2)

        # Start playing first item in background thread
        first_item = tts_mgr._queue.popleft()
        completed_flag = []
        t = threading.Thread(
            target=lambda: completed_flag.append(tts_mgr.play_item_blocking(first_item, realtime_pacing=True)),
            daemon=True,
        )
        t.start()

        # Wait briefly until ambient playback is active
        deadline = time.time() + 1.0
        while not tts_mgr.is_ambient_playing() and time.time() < deadline:
            time.sleep(0.01)
        self.assertTrue(tts_mgr.is_ambient_playing())

        # Crew/Co-Pilot speech preempts active clip while preserving freshly queued ambient items
        fake_eng.is_speaking = True
        was_preempted = tts_mgr.preempt_ambient("copilot_speech")
        t.join(timeout=1.5)

        self.assertTrue(was_preempted)
        self.assertFalse(tts_mgr.is_ambient_playing())
        self.assertEqual(tts_mgr.queued_ambient_count(), 1)
        self.assertEqual(completed_flag, [False])
        self.assertGreaterEqual(fake_eng.audio.cleared, 1)
        self.assertGreaterEqual(fake_eng.audio_player.barge_ins, 1)

        # While higher-priority crew speech is active, allow_queue_when_busy=False still rejects...
        self.assertFalse(
            tts_mgr.enqueue_ambient(
                long_pcm,
                apply_bandpass=False,
                priority=PRIORITY_AMBIENT,
                allow_queue_when_busy=False,
                start_worker=False,
            )
        )
        # ...while default queueing holds it until PTT clears everything or crew finishes
        self.assertTrue(tts_mgr.enqueue_ambient(long_pcm, apply_bandpass=False, sender="ATC-3", start_worker=False))
        self.assertEqual(tts_mgr.queued_ambient_count(), 2)

        # Explicit PTT / stop_playback preemption clears the entire queue
        self.assertTrue(tts_mgr.preempt_ambient("ptt"))
        self.assertEqual(tts_mgr.queued_ambient_count(), 0)
        tts_mgr.stop()

    def test_property_is_speaking_does_not_self_preempt_ambient_playback(self):
        """
        Regression test: SolenethEngine.is_speaking is a @property that aggregates audio.is_speaking.
        Writing ambient chunk 1 sets audio.is_speaking=True before the prebuffer drains; TTSManager
        must NOT treat ambient radio's own audio buffer state as higher-priority speech.
        """
        class _PropEngine(_FakeEngine):
            @property
            def is_speaking(self):
                return bool(self._is_speaking or self.audio.is_speaking)

            @is_speaking.setter
            def is_speaking(self, val):
                self._is_speaking = bool(val)

            def _emit_tts_pcm_chunk(self, chunk: bytes, sample_rate: int = 24000) -> bool:
                self.audio.is_speaking = True
                return super()._emit_tts_pcm_chunk(chunk, sample_rate=sample_rate)

            def _finish_tts_output(self):
                super()._finish_tts_output()
                self.audio.is_speaking = False

        prop_eng = _PropEngine()
        tts_mgr = TTSManager(engine=prop_eng, max_ambient_queue=2)
        started_events = []
        pcm = _make_pcm_sine(800.0, duration_sec=0.25)
        self.assertTrue(
            tts_mgr.enqueue_ambient(
                pcm,
                apply_bandpass=False,
                sender="LONE WOLF",
                start_worker=False,
                on_play_start=lambda: started_events.append("shown_in_hud"),
            )
        )
        item = tts_mgr._queue.popleft()
        completed = tts_mgr.play_item_blocking(item, realtime_pacing=False)
        self.assertTrue(completed)
        self.assertEqual(started_events, ["shown_in_hud"])
        self.assertGreaterEqual(len(prop_eng.emitted_chunks), 3)
        self.assertEqual(sum(len(c) for c in prop_eng.emitted_chunks), len(pcm))
        self.assertEqual(prop_eng.audio.cleared, 0)
        tts_mgr.stop()

    def test_ambient_queues_behind_crew_speech_and_expires_on_jump(self):
        fake_eng = _FakeEngine()
        fake_eng._is_speaking = True
        tts_mgr = TTSManager(engine=fake_eng, max_ambient_queue=2, post_speech_delay_sec=0.05)

        played = []
        pcm = _make_pcm_sine(700.0, duration_sec=0.1)
        self.assertTrue(
            tts_mgr.enqueue_ambient(
                pcm,
                apply_bandpass=False,
                sender="Hip Control",
                star_system="HIP 74989",
                on_play_start=lambda: played.append("Hip Control"),
            )
        )
        # While Seraphina is speaking, clip must wait in queue and NOT play yet
        time.sleep(0.18)
        self.assertEqual(played, [])
        self.assertEqual(tts_mgr.queued_ambient_count(), 1)

        # Jump removes stale system item immediately
        self.assertEqual(tts_mgr.clear_stale_system_items("Col 285 Sector SJ-Q d5-68"), 1)
        self.assertEqual(tts_mgr.queued_ambient_count(), 0)

        # Queue a current-system clip while crew is still speaking, then crew finishes
        self.assertTrue(
            tts_mgr.enqueue_ambient(
                pcm,
                apply_bandpass=False,
                sender="Wolf Control",
                star_system="Col 285 Sector SJ-Q d5-68",
                on_play_start=lambda: played.append("Wolf Control"),
            )
        )
        fake_eng._is_speaking = False
        fake_eng.is_speaking = False

        deadline = time.time() + 1.5
        while not played and time.time() < deadline:
            time.sleep(0.02)
        self.assertEqual(played, ["Wolf Control"])
        tts_mgr.stop()

    def test_radio_bandpass_filter_pcm_safety_and_frequency_shaping(self):
        # Empty / odd / very short buffers must not crash or clip
        self.assertEqual(apply_radio_bandpass_filter(b""), b"")
        self.assertEqual(apply_radio_bandpass_filter(b"\x01"), b"")
        short_out = apply_radio_bandpass_filter(b"\x10\x00\x20\x00\x30\x00", include_squelch=True)
        self.assertEqual(len(short_out), 6)

        # Frequency response: 1000 Hz (in-band) should retain far more energy than 80 Hz or 6000 Hz
        pcm_low = _make_pcm_sine(80.0, duration_sec=0.25, amp=0.6)
        pcm_mid = _make_pcm_sine(1000.0, duration_sec=0.25, amp=0.6)
        pcm_high = _make_pcm_sine(6000.0, duration_sec=0.25, amp=0.6)

        def _rms(b: bytes) -> float:
            arr = np.frombuffer(b, dtype=np.int16).astype(np.float32) / 32768.0
            return float(np.sqrt(np.mean(arr ** 2)))

        out_low = apply_radio_bandpass_filter(pcm_low, include_squelch=False)
        out_mid = apply_radio_bandpass_filter(pcm_mid, include_squelch=False)
        out_high = apply_radio_bandpass_filter(pcm_high, include_squelch=False)

        self.assertGreater(_rms(out_mid), _rms(out_low) * 4.0)
        self.assertGreater(_rms(out_mid), _rms(out_high) * 4.0)

        # Max amplitude remains safely within int16 bounds (no wrap/clipping)
        loud_mid = _make_pcm_sine(1000.0, duration_sec=0.2, amp=0.99)
        out_loud = apply_radio_bandpass_filter(loud_mid, include_squelch=True)
        arr_loud = np.frombuffer(out_loud, dtype=np.int16)
        self.assertLessEqual(int(np.max(np.abs(arr_loud))), 32400)

    def test_allegiance_voice_selection_and_session_caching(self):
        sel = AllegianceVoiceSelector()
        v_emp, acc_emp = sel.select_voice("Baker's Progress", allegiance="Empire")
        v_fed, acc_fed = sel.select_voice("Abraham Lincoln", allegiance="Federation")
        v_all, acc_all = sel.select_voice("Lave Station", allegiance="Alliance")
        v_ana, acc_ana = sel.select_voice("Pirate Raider 42", allegiance="Anarchy")

        self.assertEqual(acc_emp, "british")
        self.assertEqual(acc_fed, "american")
        self.assertIn(acc_all, AllegianceVoiceSelector.ALLIANCE_ACCENTS)
        self.assertIn(acc_ana, AllegianceVoiceSelector.ROUGH_ACCENTS)

        # Same sender returns identical cached voice & accent for the session
        self.assertEqual(sel.select_voice("Baker's Progress", allegiance="Federation"), (v_emp, acc_emp))
        self.assertEqual(sel.select_voice("Abraham Lincoln", allegiance="Empire"), (v_fed, acc_fed))

    def test_persistence_in_game_profile_only(self):
        self.gm.set_ambient_radio_settings(
            "elite_dangerous_64",
            frequency="lively",
            station_enabled=True,
            npc_enabled=False,
            carrier_enabled=True,
            bandpass_filter=True,
        )
        self.gm.set_carrier_roster_settings(
            "elite_dangerous_64",
            "fleet_carrier",
            enabled=True,
            random_voices=True,
            identifier="My Carrier (ABC-123)",
        )
        self.gm.save_carrier_roster_member(
            "elite_dangerous_64",
            "squadron_carrier",
            {"name": "XO Riley", "position": "Executive Officer", "voice": "Kore", "accent": "british"},
        )

        # Reload GameManager from disk and verify private profile file holds all fields
        gm2 = GameManager(profiles_path=None, games_dir=self._games_dir)
        ar = gm2.get_ambient_radio_settings("elite_dangerous_64")
        self.assertEqual(ar["frequency"], "lively")
        self.assertFalse(ar["npc_enabled"])
        self.assertTrue(ar["bandpass_filter"])

        fc = gm2.get_carrier_roster_config("elite_dangerous_64", "fleet_carrier")
        self.assertTrue(fc["enabled"])
        self.assertTrue(fc["random_voices"])
        self.assertEqual(fc["identifier"], "My Carrier (ABC-123)")

        sq = gm2.get_carrier_roster_config("elite_dangerous_64", "squadron_carrier")
        self.assertEqual(len(sq["roster"]), 7)
        self.assertEqual(sq["roster"][-1]["name"], "XO Riley")

        # Verify raw JSON in per-game file directly
        with open(self._profile_path, "r", encoding="utf-8") as fh:
            raw_disk = json.load(fh)
        self.assertEqual(raw_disk["ambient_radio"]["frequency"], "lively")
        self.assertTrue(raw_disk["fleet_carrier_random_voices"])
        self.assertEqual(raw_disk["fleet_carrier_identifier"], "My Carrier (ABC-123)")
        self.assertEqual(len(raw_disk["squadron_carrier_roster"]), 7)

    def test_default_carrier_crews_randomize_voices_and_role_prompts(self):
        # First-time load hydrates curated ED starter crews without any Triggers / Primary requirement
        fc_cfg = self.gm.get_carrier_roster_config("elite_dangerous_64", "fleet_carrier")
        sc_cfg = self.gm.get_carrier_roster_config("elite_dangerous_64", "squadron_carrier")
        self.assertEqual(len(fc_cfg["roster"]), 8)
        self.assertEqual(len(sc_cfg["roster"]), 6)
        fc_positions = {m["position"] for m in fc_cfg["roster"]}
        self.assertIn("Chief Engineer", fc_positions)
        self.assertIn("Navigation Officer", fc_positions)
        self.assertIn("Concourse Bartender", fc_positions)
        self.assertIn("Shipyard & Outfitting Chief", fc_positions)
        self.assertTrue(all(not m["is_primary"] for m in fc_cfg["roster"]))

        # Randomize voices assigns unique voices across all members and persists to disk
        rand_res = self.gm.randomize_carrier_roster_voices("elite_dangerous_64", "fleet_carrier")
        self.assertTrue(rand_res["success"])
        assigned_voices = [m["voice"] for m in rand_res["roster"]]
        self.assertEqual(len(assigned_voices), 8)
        self.assertEqual(len(set(assigned_voices)), 8)

        # Reload from disk to verify persistence
        gm2 = GameManager(profiles_path=None, games_dir=self._games_dir)
        fc_reloaded = gm2.get_carrier_roster_config("elite_dangerous_64", "fleet_carrier")
        self.assertEqual([m["voice"] for m in fc_reloaded["roster"]], assigned_voices)

        # Role-specific storytelling prompt tailoring
        eng_prompt = AmbientRadioEngine.build_carrier_storytelling_prompt(
            "fleet_carrier",
            {"name": "Chief Vance", "position": "Chief Engineer", "misc": "Runs a tight tritium bay."},
            "Nostromo (X9B-42K)",
            {"hull_health": 0.72},
        )
        self.assertIn("Chief Engineer", eng_prompt)
        self.assertIn("72%", eng_prompt)
        self.assertTrue("tritium" in eng_prompt.lower() or "drive" in eng_prompt.lower() or "pad" in eng_prompt.lower())

        # Deleting all members respects empty list and does not auto-reseed until reset_carrier_roster_defaults is called
        for m in list(sc_cfg["roster"]):
            self.gm.delete_carrier_roster_member("elite_dangerous_64", "squadron_carrier", m["id"])
        self.assertEqual(len(self.gm.get_carrier_roster_config("elite_dangerous_64", "squadron_carrier")["roster"]), 0)
        restored = self.gm.reset_carrier_roster_defaults("elite_dangerous_64", "squadron_carrier")
        self.assertEqual(len(restored["roster"]), 6)

    def test_detect_carrier_from_journals_and_manual_override(self):
        journal_path = os.path.join(self._tmp_dir.name, "Journal.2026-12-06.01.log")
        with open(journal_path, "w", encoding="utf-8") as fh:
            fh.write(
                json.dumps(
                    {
                        "timestamp": "2026-12-06T12:00:00Z",
                        "event": "CarrierStats",
                        "CarrierID": 3705999111,
                        "Callsign": "T9J-44F",
                        "Name": "Lone Wolf",
                    }
                )
                + "\n"
            )
            fh.write(
                json.dumps(
                    {
                        "timestamp": "2026-12-06T12:05:00Z",
                        "event": "CarrierStats",
                        "CarrierID": 3705999222,
                        "CarrierType": "SquadronCarrier",
                        "Callsign": "SQD-888",
                        "Name": "Wolfpack Bastion",
                    }
                )
                + "\n"
            )

        orig_get_cfg = self.gm._get_module_local_profile_cfg
        self.gm._get_module_local_profile_cfg = lambda gid, profile=None: {
            "path_globs": [journal_path],
            "collections": {"carrier": {"event": "CarrierStats"}},
        }
        try:
            # 1. Auto-populates Fleet Carrier & Squadron Carrier from journal logs
            fc = self.gm.get_carrier_roster_config("elite_dangerous_64", "fleet_carrier")
            sc = self.gm.get_carrier_roster_config("elite_dangerous_64", "squadron_carrier")
            self.assertEqual(fc["identifier"], "Lone Wolf (T9J-44F)")
            self.assertEqual(fc["market_id"], 3705999111)
            self.assertEqual(sc["identifier"], "Wolfpack Bastion (SQD-888)")
            self.assertEqual(sc["market_id"], 3705999222)

            # 2. Manual edit (e.g. friend's FC as home) is preserved across reloads
            self.gm.set_carrier_roster_settings(
                "elite_dangerous_64",
                "fleet_carrier",
                identifier="Friend Carrier (FRD-101)",
            )
            res_no_overwrite = self.gm.detect_carrier_from_journals(
                "elite_dangerous_64",
                roster_kind="fleet_carrier",
                force_overwrite=False,
            )
            self.assertEqual(res_no_overwrite["identifier"], "Friend Carrier (FRD-101)")

            # 3. Explicit Detect button (force_overwrite=True) re-populates from journal logs
            res_force = self.gm.detect_carrier_from_journals(
                "elite_dangerous_64",
                roster_kind="fleet_carrier",
                force_overwrite=True,
            )
            self.assertTrue(res_force["detected"])
            self.assertEqual(res_force["identifier"], "Lone Wolf (T9J-44F)")
        finally:
            self.gm._get_module_local_profile_cfg = orig_get_cfg

    def test_bundled_extension_isolation_and_core_cleanliness(self):
        # First-party Elite Dangerous extension auto-loads from assets/game_modules/elite_dangerous/
        ext = load_bundled_extension("elite_dangerous")
        self.assertIsNotNone(ext)
        self.assertEqual(ext.module_id, "elite_dangerous")
        self.assertTrue(ext.matches_game("elite_dangerous_64"))
        self.assertFalse(ext.matches_game("crimson_desert"))

        # Must NOT appear in Tier 2 opt-in community extensions list
        tier2_ids = {item["module_id"] for item in list_game_extensions()}
        self.assertNotIn("elite_dangerous", tier2_ids)

        # Ensure Elite-specific files have been removed from core/
        from tests._helpers import REPO_ROOT
        repo_root = str(REPO_ROOT)
        for legacy_rel in (
            os.path.join("core", "ed_plotter.py"),
            os.path.join("core", "eddn_sync.py"),
            os.path.join("core", "ed_system_intel.py"),
            os.path.join("core", "ambient_radio.py"),
        ):
            self.assertFalse(os.path.exists(os.path.join(repo_root, legacy_rel)), f"Legacy file still in core: {legacy_rel}")

    def test_ambient_radio_uses_flash_lite_and_economy_tts(self):
        from unittest.mock import AsyncMock, MagicMock

        fake_cli = MagicMock()
        fake_cli.models.generate_content.return_value = SimpleNamespace(text="Clear skies, Commander.")

        fake_eng = MagicMock()
        fake_eng.client = fake_cli
        fake_eng.genai_client = fake_cli
        fake_eng.config_getter = lambda: {"api": {}}
        fake_eng._loop = None
        fake_eng.is_game_economy_mode_active = MagicMock(return_value=True)
        fake_eng._synthesize_speech = AsyncMock(return_value=b"\x01\x00" * 100)

        engine = AmbientRadioEngine(self.gm, engine=fake_eng, start_loop=False)
        line = engine._generate_radio_line("Write one radio line.")
        self.assertEqual(line, "Clear skies, Commander.")
        self.assertEqual(fake_cli.models.generate_content.call_args.kwargs["model"], "gemini-3.1-flash-lite")

        # Economy Mode ON -> gemini-3.8-flash-lite-tts
        pcm_eco = engine._synthesize_pcm("Clear skies.", "Sulafat", "british", "brisk")
        self.assertEqual(pcm_eco, b"\x01\x00" * 100)
        self.assertEqual(fake_eng._synthesize_speech.call_args.kwargs["tts_engine"], "gemini-3.8-flash-lite-tts")
        self.assertEqual(fake_eng._synthesize_speech.call_args.kwargs["feature_tag"], "elite_ambient_radio")

        # Economy Mode OFF -> gemini_live
        fake_eng.is_game_economy_mode_active.return_value = False
        pcm_live = engine._synthesize_pcm("Clear skies.", "Sulafat", "british", "brisk")
        self.assertEqual(pcm_live, b"\x01\x00" * 100)
        self.assertEqual(fake_eng._synthesize_speech.call_args.kwargs["tts_engine"], "gemini_live")

    def test_station_and_settlement_entity_registry_prevents_cross_system_npc_bleed(self):
        db_path = os.path.join(self._tmp_dir.name, "history.db")
        idx = JournalIndexer(db_path=db_path, journal_dir=self._tmp_dir.name)
        idx.start()
        try:
            fake_eng = _FakeEngine()
            tts_mgr = TTSManager(engine=fake_eng)
            radio = AmbientRadioEngine(
                self.gm,
                engine=fake_eng,
                tts_manager=tts_mgr,
                journal_indexer=idx,
                start_loop=False,
            )

            # Arrive in HIP 74989 and dock at outpost "Great Point"
            radio.handle_telemetry_event(
                "elite_dangerous_64",
                "Location",
                {"event": "Location", "StarSystem": "HIP 74989", "SystemAllegiance": "Federation"},
            )
            radio.handle_telemetry_event(
                "elite_dangerous_64",
                "DockingGranted",
                {"event": "DockingGranted", "StationName": "Great Point", "StationType": "Outpost", "MarketID": 322881},
            )
            # Reproduces exact journal bug: ReceiveText from station with $STATION_ / $DockingChatter_ message
            rt_res = radio.handle_telemetry_event(
                "elite_dangerous_64",
                "ReceiveText",
                {
                    "event": "ReceiveText",
                    "From": "Great Point",
                    "Message": "$DockingChatter_Cordial;",
                    "Channel": "npc",
                },
            )
            self.assertEqual(rt_res["action"], "entity_registered")
            self.assertEqual(rt_res["entity_type"], "station")
            self.assertEqual(radio.traffic_buffer.get_entries(), [])

            # Even a generic ReceiveText without $STATION_ prefix is rejected because Great Point is a persisted station
            self.assertIsNone(
                radio.handle_telemetry_event(
                    "elite_dangerous_64",
                    "ReceiveText",
                    {
                        "event": "ReceiveText",
                        "From": "Great Point",
                        "Message": "Clear pad four immediately.",
                        "Channel": "npc",
                    },
                )
            )
            self.assertEqual(radio.traffic_buffer.get_entries(), [])

            # Settlement and ship both recorded properly; structure cannot downgrade to ship
            radio.handle_telemetry_event(
                "elite_dangerous_64",
                "ApproachSettlement",
                {"event": "ApproachSettlement", "Name": "Farseer Research Base", "MarketID": 445566},
            )
            radio.handle_telemetry_event(
                "elite_dangerous_64",
                "ShipTargetted",
                {"event": "ShipTargetted", "TargetLocked": True, "PilotName_Localised": "Viper Actual", "Ship_Localised": "Viper MkIII"},
            )
            self.assertEqual(idx.lookup_entity("Great Point")["entity_type"], "station")
            self.assertEqual(idx.lookup_entity("Great Point")["star_system"], "HIP 74989")
            self.assertEqual(idx.lookup_entity("Farseer Research Base")["entity_type"], "settlement")
            self.assertEqual(idx.lookup_entity("Viper Actual")["entity_type"], "ship")
            self.assertEqual(len(radio.traffic_buffer.get_entries()), 1)

            # Jump to Fleet Carrier system -> local traffic buffer from HIP 74989 is cleared
            radio.handle_telemetry_event(
                "elite_dangerous_64",
                "FSDJump",
                {"event": "FSDJump", "StarSystem": "Col 285 Sector SJ-Q d5-68"},
            )
            self.assertEqual(radio.traffic_buffer.get_entries(), [])
            self.assertIsNone(radio.traffic_buffer.pick_vessel(star_system="Col 285 Sector SJ-Q d5-68"))
        finally:
            idx.stop()

    def test_speech_floor_takes_turns_without_cutting_off_ambient(self):
        import asyncio

        fake_eng = _FakeEngine()
        tts_mgr = TTSManager(engine=fake_eng, max_ambient_queue=3, post_speech_delay_sec=0.05)

        pcm = _make_pcm_sine(850.0, duration_sec=0.35)
        events = []
        sal_finished = threading.Event()
        second_started = threading.Event()

        self.assertTrue(
            tts_mgr.enqueue_ambient(
                pcm,
                apply_bandpass=False,
                sender="Sal Mercer",
                on_play_start=lambda: events.append("sal_start"),
            )
        )
        # Wait until Sal Mercer has actually acquired the floor and started playing
        deadline = time.time() + 1.5
        while not tts_mgr.is_ambient_playing() and time.time() < deadline:
            time.sleep(0.01)
        self.assertTrue(tts_mgr.is_ambient_playing())

        # Queue a second ambient line while Sal is speaking
        self.assertTrue(
            tts_mgr.enqueue_ambient(
                pcm,
                apply_bandpass=False,
                sender="Chief Vance",
                on_play_start=lambda: (events.append("vance_start"), second_started.set()),
            )
        )

        # Seraphina (higher-priority direct reply) requests the speech floor politely
        async def _copilot_turn():
            tok = await tts_mgr.acquire_speech_floor_async(
                priority=FLOOR_PRIORITY_USER_REPLY,
                owner="copilot",
                timeout=3.0,
            )
            self.assertIsNotNone(tok)
            # Sal MUST have finished cleanly before Seraphina got the floor
            self.assertFalse(tts_mgr.is_ambient_playing())
            events.append("seraphina_speak")
            await asyncio.sleep(0.05)
            tts_mgr.release_speech_floor(tok)

        asyncio.run(_copilot_turn())
        self.assertTrue(second_started.wait(timeout=2.0))
        # Strict turn order: Sal -> Seraphina (jumps ahead of 2nd queued ambient) -> Chief Vance
        self.assertEqual(events, ["sal_start", "seraphina_speak", "vance_start"])
        # Hard PTT barge-in still preempts active ambient immediately
        fake_eng._ptt_active = True
        tts_mgr.preempt_ambient("ptt")
        self.assertEqual(tts_mgr.queued_ambient_count(), 0)
        tts_mgr.stop()

    def test_proactive_callout_canceled_when_ambient_claims_event_first(self):
        import asyncio
        from unittest.mock import AsyncMock, MagicMock
        from core.engine import SolenethEngine

        fake_cli = MagicMock()
        fake_cli.models.generate_content.return_value = SimpleNamespace(text="Routine docking remark.")

        eng = MagicMock(spec=SolenethEngine)
        eng.is_running = True
        eng.is_speaking = False
        eng._is_speaking = False
        eng.is_tool_executing = False
        eng.client = fake_cli
        eng.genai_client = fake_cli
        eng.tts_manager = TTSManager(engine=eng, post_speech_delay_sec=0.05)
        eng._get_tts_playback_lock = lambda: asyncio.Lock()
        eng._get_active_roster_game_id = lambda: "elite_dangerous_64"
        eng._get_tier1_fast_model = lambda prefer_fast=True: "gemini-3.8-flash"
        eng._is_urgent_tactical_alert = SolenethEngine._is_urgent_tactical_alert
        eng.post_proactive_event = MagicMock()
        eng._speak_feedback = AsyncMock()
        eng.game_mgr = None
        eng.game_engine = None

        # 1. Ambient generation scope claims the docking event -> routine callout canceled before LLM/TTS
        with eng.tts_manager.ambient_generation_scope():
            self.assertTrue(eng.tts_manager.has_ambient_activity())
            asyncio.run(
                SolenethEngine.inject_tactical_alert(
                    eng,
                    "[COMPANION CHIT-CHAT] Smooth docking at Lone Wolf.",
                )
            )
            fake_cli.models.generate_content.assert_not_called()
            eng._speak_feedback.assert_not_awaited()

            # 2. Urgent tactical alerts bypass ambient suppression!
            asyncio.run(
                SolenethEngine.inject_tactical_alert(
                    eng,
                    "Warning: shields down, we are taking fire!",
                )
            )
            eng._speak_feedback.assert_awaited_once()
            self.assertEqual(
                eng._speak_feedback.call_args.kwargs.get("floor_priority"),
                90,
            )

        eng.tts_manager.stop()

    def test_ambient_radio_max_tokens_and_sentence_trim_safeguard(self):
        # Sentence trim removes truncated trailing fragments while leaving clean lines intact
        trimmed = AmbientRadioEngine._trim_to_complete_sentence(
            "All pads are green, Commander. Just keep an eye on",
            was_truncated=True,
        )
        self.assertEqual(trimmed, "All pads are green, Commander.")
        untouched = AmbientRadioEngine._trim_to_complete_sentence("All pads are green, Commander.")
        self.assertEqual(untouched, "All pads are green, Commander.")

        seen_max_tokens = []

        def _fake_llm(prompt: str, max_tokens: int) -> str:
            seen_max_tokens.append(max_tokens)
            return "Deck crew standing by on pad four, Commander."

        fake_eng = _FakeEngine()
        tts_mgr = TTSManager(engine=fake_eng, post_speech_delay_sec=0.05)
        radio = AmbientRadioEngine(
            self.gm,
            engine=fake_eng,
            tts_manager=tts_mgr,
            llm_generator=_fake_llm,
            tts_synthesizer=lambda *a: _make_pcm_sine(900.0, duration_sec=0.05),
            start_loop=False,
        )
        self.gm.set_ambient_radio_settings("elite_dangerous_64", frequency="moderate", station_enabled=True, npc_enabled=True, carrier_enabled=True)
        self.gm.set_carrier_roster_settings("elite_dangerous_64", "fleet_carrier", enabled=True, identifier="Lone Wolf (T9J-44F)")

        # Carrier welcome uses 300
        res1 = radio.trigger_carrier_welcome("elite_dangerous_64", "fleet_carrier", "Lone Wolf", dispatch_async=False)
        self.assertEqual(res1["action"], "carrier_welcome")
        self.assertEqual(seen_max_tokens[-1], 300)
        tts_mgr.preempt_ambient("ptt")

        # Normal NPC / Station tick uses 220
        radio.handle_telemetry_event("elite_dangerous_64", "FSDJump", {"event": "FSDJump", "StarSystem": "HIP 74989"})
        res2 = radio.trigger_ambient_tick("elite_dangerous_64", dispatch_async=False)
        self.assertIsNotNone(res2)
        self.assertEqual(res2["channel"], "npc")
        self.assertEqual(seen_max_tokens[-1], 220)
        tts_mgr.preempt_ambient("ptt")

        # Docked at owned Fleet Carrier uses 300
        radio.handle_telemetry_event("elite_dangerous_64", "Docked", {"event": "Docked", "StationName": "Lone Wolf", "StationType": "FleetCarrier"})
        res3 = radio.trigger_ambient_tick("elite_dangerous_64", dispatch_async=False)
        self.assertIsNotNone(res3)
        self.assertEqual(res3["channel"], "fleet_carrier")
        self.assertEqual(seen_max_tokens[-1], 300)
        tts_mgr.stop()

    def test_cargo_classifier_all_seven_tiers(self):
        cargo_mod = load_bundled_submodule("elite_dangerous", "cargo_classifier")
        analyze = cargo_mod.analyze_cargo_manifest

        limpets = analyze([{"Name": "drones", "Name_Localised": "Limpet", "Count": 12, "Stolen": 0}], cargo_count=12)
        self.assertEqual(limpets["highest_tier"], "null_utility")
        self.assertTrue(limpets["has_only_null_utility"])
        self.assertFalse(limpets["has_notable_cargo"])
        self.assertTrue(limpets["ignored_utility_only"])
        self.assertTrue(limpets["suppress_cargo_commentary"])
        self.assertEqual(limpets["commentary_items"], [])
        self.assertEqual(limpets["commentary_tons"], 0)
        self.assertEqual(limpets["prompt_guidance"], "")
        self.assertEqual(limpets["carrier_context_line"], "")

        mixed = analyze(
            [
                {"Name": "platinum", "Name_Localised": "Platinum", "Count": 20, "Stolen": 0},
                {"Name": "drones", "Name_Localised": "Limpet", "Count": 12, "Stolen": 0},
            ],
            cargo_count=32,
        )
        self.assertEqual(mixed["highest_tier"], "high_value")
        self.assertFalse(mixed["suppress_cargo_commentary"])
        self.assertFalse(mixed["ignored_utility_only"])
        self.assertEqual(mixed["commentary_tons"], 20)
        self.assertEqual(mixed["summary_text"], "Platinum x20")
        self.assertNotIn("Limpet", mixed["summary_text"])
        self.assertNotIn("Limpet", mixed["prompt_guidance"])
        self.assertNotIn("Limpet", mixed["carrier_context_line"])

        biowaste = analyze([{"name": "Biowaste", "count": 10}], cargo_count=10)
        self.assertEqual(biowaste["highest_tier"], "null_utility")
        self.assertFalse(biowaste["ignored_utility_only"])
        self.assertFalse(biowaste["suppress_cargo_commentary"])

        low_v = analyze([{"name": "Fruit and Vegetables", "count": 20}], cargo_count=20)
        self.assertEqual(low_v["highest_tier"], "low_value")
        self.assertFalse(low_v["has_notable_cargo"])

        med_v = analyze([{"name": "Gold", "count": 10}], cargo_count=10)
        self.assertEqual(med_v["highest_tier"], "medium_value")
        self.assertFalse(med_v["has_notable_cargo"])

        high_v = analyze([{"Name": "LowTemperatureDiamond", "Name_Localised": "Low Temperature Diamonds", "Count": 8}], cargo_count=8)
        self.assertEqual(high_v["highest_tier"], "high_value")
        self.assertTrue(high_v["has_notable_cargo"])

        rare_v = analyze([{"name": "Lavian Brandy", "count": 4}], cargo_count=4)
        self.assertEqual(rare_v["highest_tier"], "rare_goods")
        self.assertTrue(rare_v["has_notable_cargo"])

        xeno_v = analyze([{"Name": "MetaAlloys", "Name_Localised": "Meta-Alloys", "Count": 2}], cargo_count=2)
        self.assertEqual(xeno_v["highest_tier"], "alien_xeno")
        self.assertTrue(xeno_v["has_alien"])
        self.assertTrue(xeno_v["has_notable_cargo"])
        self.assertIn("Thargoid", xeno_v["carrier_context_line"])

        stolen_v = analyze([{"name": "Gold", "count": 4, "stolen": 4}], cargo_count=4)
        self.assertEqual(stolen_v["highest_tier"], "contraband_stolen")
        self.assertTrue(stolen_v["has_stolen_or_contraband"])
        self.assertTrue(stolen_v["has_notable_cargo"])

    def test_carrier_prompt_and_member_weight_respect_limpets_vs_xeno(self):
        limpet_ctx = {
            "cargo_count": 12,
            "cargo_items": [{"name": "Limpet", "count": 12, "stolen": 0}],
        }
        qm_member = {"position": "Quartermaster", "name": "Kira", "misc": ""}
        self.assertEqual(AmbientRadioEngine._carrier_member_weight(qm_member, limpet_ctx), 1.0)
        prompt_limpets = AmbientRadioEngine.build_carrier_storytelling_prompt(
            "fleet_carrier",
            qm_member,
            "Lone Wolf",
            limpet_ctx,
        )
        self.assertNotIn("limpet", prompt_limpets.lower())
        self.assertNotIn("Optional ship context:", prompt_limpets)

        mixed_xeno_ctx = {
            "cargo_count": 14,
            "cargo_items": [
                {"name": "Meta-Alloys", "count": 2, "stolen": 0},
                {"name": "Limpet", "count": 12, "stolen": 0},
            ],
        }
        self.assertEqual(AmbientRadioEngine._carrier_member_weight(qm_member, mixed_xeno_ctx), 2.0)
        prompt_mixed_xeno = AmbientRadioEngine.build_carrier_storytelling_prompt(
            "fleet_carrier",
            qm_member,
            "Lone Wolf",
            mixed_xeno_ctx,
        )
        self.assertIn("Thargoid", prompt_mixed_xeno)
        self.assertNotIn("limpet", prompt_mixed_xeno.lower())

        xeno_ctx = {
            "cargo_count": 2,
            "cargo_items": [{"name": "Meta-Alloys", "count": 2, "stolen": 0}],
        }
        self.assertEqual(AmbientRadioEngine._carrier_member_weight(qm_member, xeno_ctx), 2.0)
        prompt_xeno = AmbientRadioEngine.build_carrier_storytelling_prompt(
            "fleet_carrier",
            qm_member,
            "Lone Wolf",
            xeno_ctx,
        )
        self.assertIn("Thargoid", prompt_xeno)

    def test_security_scan_chatter_suppressed_for_limpets_but_fires_for_contraband(self):
        from unittest.mock import patch
        from core.game_triggers import CompanionChitChatManager

        self.gm.set_game_mode(True, user_explicit=True)
        prof = self.gm.get_profile("elite_dangerous_64")
        prof["chitchat_frequency"] = "chatty"
        prof["chitchat_chat_npc"] = True
        ext = load_bundled_extension("elite_dangerous")
        self.gm.active_extensions = {"elite_dangerous": ext}

        fake_eng = _FakeEngine()
        fake_eng.is_running = True
        fake_eng.is_tool_executing = False
        cc = CompanionChitChatManager(self.gm, engine=fake_eng)
        dispatched = []
        cc._dispatch_or_defer_chat_prompt = lambda gid, prompt, ttl_sec=15.0: dispatched.append(prompt) or True

        with patch("core.game_triggers._is_game_process_actively_running", return_value=True):
            # 1. Police scan with 12t Limpets only -> suppressed (no repetitive vacuum joke)
            res_limpets = cc.on_telemetry_event(
                "elite_dangerous_64",
                "ReceiveText",
                {
                    "event": "ReceiveText",
                    "From": "System Authority Vessel",
                    "Message": "$Police_StartScan;",
                    "Message_Localised": "Scan detected. Submit to a scan, Commander.",
                    "Channel": "npc",
                },
                {"cargo_count": 12, "cargo_items": [{"name": "Limpet", "count": 12, "stolen": 0}]},
            )
            self.assertFalse(res_limpets)
            self.assertEqual(dispatched, [])

            # 2. Police scan while carrying stolen goods -> fires with smuggling/risk guidance
            res_hot = cc.on_telemetry_event(
                "elite_dangerous_64",
                "ReceiveText",
                {
                    "event": "ReceiveText",
                    "From": "System Authority Vessel",
                    "Message": "$Police_Clean01;",
                    "Message_Localised": "All clear, move along Commander.",
                    "Channel": "npc",
                },
                {"cargo_count": 4, "cargo_items": [{"name": "Gold", "count": 4, "stolen": 4}]},
            )
            self.assertTrue(res_hot)
            self.assertEqual(len(dispatched), 1)
            self.assertIn("STOLEN GOODS", dispatched[0])

    def test_npc_chat_relay_ignores_limpets_and_gates_cargo_note(self):
        from unittest.mock import patch
        from core.game_triggers import CompanionChitChatManager

        self.gm.set_game_mode(True, user_explicit=True)
        prof = self.gm.get_profile("elite_dangerous_64")
        prof["chitchat_frequency"] = "chatty"
        prof["chitchat_chat_npc"] = True
        ext = load_bundled_extension("elite_dangerous")
        self.gm.active_extensions = {"elite_dangerous": ext}

        fake_eng = _FakeEngine()
        fake_eng.is_running = True
        fake_eng.is_tool_executing = False
        cc = CompanionChitChatManager(self.gm, engine=fake_eng)
        dispatched = []
        cc._dispatch_or_defer_chat_prompt = lambda gid, prompt, ttl_sec=15.0: dispatched.append(prompt) or True

        limpet_state = {"cargo_count": 12, "cargo_items": [{"name": "Limpet", "count": 12, "stolen": 0}]}
        mixed_state = {
            "cargo_count": 32,
            "cargo_items": [
                {"name": "Platinum", "count": 20, "stolen": 0},
                {"name": "Limpet", "count": 12, "stolen": 0},
            ],
        }

        with patch("core.game_triggers._is_game_process_actively_running", return_value=True):
            # 1. Unrelated cruise ship with 12 limpets -> fires without cargo note or limpet mention
            cc._last_chat_relay_ts = 0.0
            res_cruise = cc.on_telemetry_event(
                "elite_dangerous_64",
                "ReceiveText",
                {
                    "event": "ReceiveText",
                    "From": "Cruise Ship",
                    "Message": "$CruiseLiner_SCPatrol02;",
                    "Message_Localised": "We will be cruising in-system for a while, please feel free to take advantage of our in-flight entertainment.",
                    "Channel": "npc",
                },
                limpet_state,
            )
            self.assertTrue(res_cruise)
            self.assertNotIn("limpet", dispatched[-1].lower())
            self.assertNotIn("Live cargo", dispatched[-1])

            # 2. Unrelated trader warning with 12 limpets -> fires without cargo note or limpet mention
            cc._last_chat_relay_ts = 0.0
            res_trader = cc.on_telemetry_event(
                "elite_dangerous_64",
                "ReceiveText",
                {
                    "event": "ReceiveText",
                    "From": "Nick Coates",
                    "Message": "$Trader_OnEnemyShipDetection03;",
                    "Message_Localised": "Oh no you don't!",
                    "Channel": "npc",
                },
                limpet_state,
            )
            self.assertTrue(res_trader)
            self.assertNotIn("limpet", dispatched[-1].lower())
            self.assertNotIn("Live cargo", dispatched[-1])

            # 3. Pirate cargo scan with 12 limpets -> fires saying no commercial/tradeable cargo, zero limpet/drone mention
            cc._last_chat_relay_ts = 0.0
            res_pirate_limpets = cc.on_telemetry_event(
                "elite_dangerous_64",
                "ReceiveText",
                {
                    "event": "ReceiveText",
                    "From": "Wulfie",
                    "Message": "$Pirate_OnStartScanCargo08;",
                    "Message_Localised": "What do you have in your cargo hold?",
                    "Channel": "npc",
                },
                limpet_state,
            )
            self.assertTrue(res_pirate_limpets)
            self.assertIn("no commercial or tradeable cargo", dispatched[-1])
            self.assertNotIn("limpet", dispatched[-1].lower())
            self.assertNotIn("drone", dispatched[-1].lower())

            # 4. Pirate cargo scan with Platinum x20 + Limpet x12 -> shows Platinum x20 only, no limpet
            cc._last_chat_relay_ts = 0.0
            res_pirate_mixed = cc.on_telemetry_event(
                "elite_dangerous_64",
                "ReceiveText",
                {
                    "event": "ReceiveText",
                    "From": "Wulfie",
                    "Message": "$Pirate_OnStartScanCargo01;",
                    "Message_Localised": "Let's see what you're hauling!",
                    "Channel": "npc",
                },
                mixed_state,
            )
            self.assertTrue(res_pirate_mixed)
            self.assertIn("Platinum x20", dispatched[-1])
            self.assertIn("20t", dispatched[-1])
            self.assertNotIn("limpet", dispatched[-1].lower())

    def test_ui_task_telemetry_short_circuit_skips_extra_vision_call(self):
        from unittest.mock import MagicMock, patch
        from core.telemetry.base import NoOpTelemetryAdapter
        from core.game_nav import UniversalGameNavigator

        adapter = NoOpTelemetryAdapter("elite_dangerous_64")
        nav = UniversalGameNavigator(
            client=MagicMock(),
            target_process="",
            keybinds={"nav panel": {"key": "1", "modifiers": []}},
        )

        vision_calls = []

        def _fake_capture():
            return b"fake_png", 1920, 1080

        def _fake_vision_json(frame, prompt, **kwargs):
            vision_calls.append(kwargs.get("sub_action"))
            return {
                "highlighted_now": "Request Docking",
                "observation": "Request Docking button is highlighted.",
                "action": "KEYS",
                "keys": ["space"],
                "hold_ms": 50,
                "interval_ms": 100,
                "wait_ms": 400,
            }

        nav.capture_viewport = _fake_capture
        nav._call_vision_json = _fake_vision_json

        def _fake_key(key, duration_sec=0.05):
            if str(key).lower() == "space":
                # Simulate game logging DockingGranted right after Space is pressed
                adapter.record_event_timestamp("DockingGranted")
            return True

        sent_keys = []
        with patch("core.game_nav.send_directinput_key", side_effect=lambda k, duration_sec=0.05: sent_keys.append(k) or _fake_key(k, duration_sec)), \
             patch("tools.os_controls.focus_window", return_value=True):
            res = nav.complete_ui_task(
                goal="Request Docking",
                max_steps=5,
                preferred_input="keyboard",
                verify_event_check=lambda since_mono: adapter.has_event_since(["DockingRequested", "DockingGranted"], since_mono),
                default_cleanup_keys=["1"],
                verify_event_wait_ms=250,
            )

        self.assertEqual(res["status"], "verified_done")
        self.assertEqual(res.get("verified_by_telemetry"), "dockinggranted")
        # Only 1 Vision call total — skipped the slow verification screenshot/LLM call!
        self.assertEqual(len(vision_calls), 1)
        # Immediately ran cleanup key ("1" to close Nav Panel and recenter)
        self.assertEqual(sent_keys, ["space", "1"])

    def test_npc_system_body_bio_geo_grounding_and_hallucination_filter(self):
        from unittest.mock import patch

        fake_eng = _FakeEngine()
        tts_mgr = TTSManager(engine=fake_eng)
        self.gm.set_ambient_radio_settings(
            "elite_dangerous_64",
            frequency="moderate",
            station_enabled=True,
            npc_enabled=True,
            carrier_enabled=True,
            bandpass_filter=False,
        )

        llm_holder = {"line": ""}
        spoken_calls = []

        def _fake_llm(prompt, max_tokens):
            return llm_holder["line"]

        def _fake_tts(text, voice, accent, pace):
            spoken_calls.append(text)
            return _make_pcm_sine(440.0, duration_sec=0.05)

        radio = AmbientRadioEngine(
            game_manager=self.gm,
            engine=fake_eng,
            tts_manager=tts_mgr,
            llm_generator=_fake_llm,
            tts_synthesizer=_fake_tts,
            start_loop=False,
        )

        sys_a = "Bleae Aewsy AB-C d1-2"
        # 1. Live journal ingestion: Location + FSSDiscoveryScan + 1 Neutron Star + 1 HMC body + 0 bio/geo
        radio.handle_telemetry_event("elite_dangerous_64", "Location", {"event": "Location", "StarSystem": sys_a})
        radio.handle_telemetry_event("elite_dangerous_64", "FSSDiscoveryScan", {"event": "FSSDiscoveryScan", "BodyCount": 2})
        radio.handle_telemetry_event(
            "elite_dangerous_64",
            "Scan",
            {"event": "Scan", "StarSystem": sys_a, "BodyName": sys_a, "BodyID": 0, "StarType": "N"},
        )
        radio.handle_telemetry_event(
            "elite_dangerous_64",
            "Scan",
            {
                "event": "Scan",
                "StarSystem": sys_a,
                "BodyName": f"{sys_a} 1",
                "BodyID": 1,
                "PlanetClass": "High metal content body",
                "Landable": True,
                "TerraformState": "",
            },
        )
        radio.handle_telemetry_event(
            "elite_dangerous_64",
            "FSSBodySignals",
            {"event": "FSSBodySignals", "BodyName": f"{sys_a} 1", "BodyID": 1, "Signals": []},
        )

        # Isolate from real EDSM cache
        sys_intel_mod = load_bundled_submodule("elite_dangerous", "system_intel")
        with patch.object(sys_intel_mod, "get_ed_system_intel_manager") as mock_get_intel:
            mock_intel = mock_get_intel.return_value
            mock_intel.get_cached_system_intel.return_value = None
            mock_intel.precache_system.return_value = False

            ctx_a = radio._get_ctx("elite_dangerous_64")
            sb_a = radio._get_established_system_bodies(sys_a, ctx=ctx_a)
            self.assertEqual(sb_a["body_count"], 2)
            self.assertEqual(len(sb_a["stars"]), 1)
            self.assertEqual(len(sb_a["planets"]), 1)
            self.assertEqual(sb_a["planet_class_counts"], {"hmc": 1})
            self.assertEqual(sb_a["bio_bodies"], [])
            self.assertEqual(sb_a["geo_bodies"], [])

            # 2. Prompt grounding explicitly mentions 1 High metal content body and NONE for bio/geo
            prompt_a = AmbientRadioEngine.build_npc_chatter_prompt(
                {"pilot_name": "Scout ALP-12", "ship_type": "Caspian Explorer"},
                {"star_system": sys_a, "known_facilities": [], "system_bodies": sb_a},
            )
            self.assertIn("1 High metal content body", prompt_a)
            self.assertIn("Confirmed biological signals in this system: NONE", prompt_a)
            self.assertIn("Confirmed geological signals in this system: NONE", prompt_a)
            self.assertIn("STRICT SYSTEM DATA RULE", prompt_a)

            # 3. synthesize_local_ship replaces incompatible bio/ring flavor hints in 0-bio/0-ring deep space
            for _ in range(15):
                synth = AmbientRadioEngine.synthesize_local_ship(
                    {"economy": "", "security": "", "known_facilities": [], "system_bodies": sb_a}
                )
                hint_low = synth["topic_hint"].lower()
                self.assertNotIn("stratum/bacterium", hint_low)
                self.assertNotIn("uncharted rings", hint_low)

            # 4. Hallucination filter drops bad planet designations, bio/geo hallucinations, and bad counts
            self.assertIsNone(
                AmbientRadioEngine._filter_hallucinated_system_bodies(
                    f"Picking up biological signals on {sys_a} 4 a.",
                    sb_a,
                    star_system=sys_a,
                )
            )
            self.assertIsNone(
                AmbientRadioEngine._filter_hallucinated_system_bodies(
                    "Sensors show 3 water worlds in this sector.",
                    sb_a,
                    star_system=sys_a,
                )
            )
            self.assertIsNone(
                AmbientRadioEngine._filter_hallucinated_system_bodies(
                    "Found 3 high metal content worlds here.",
                    sb_a,
                    star_system=sys_a,
                )
            )
            self.assertIsNone(
                AmbientRadioEngine._filter_hallucinated_system_bodies(
                    "Spotted fumaroles and geysers on planet 1.",
                    sb_a,
                    star_system=sys_a,
                )
            )
            self.assertEqual(
                AmbientRadioEngine._filter_hallucinated_system_bodies(
                    f"Passing {sys_a} 1, lonely high metal content body out here.",
                    sb_a,
                    star_system=sys_a,
                ),
                f"Passing {sys_a} 1, lonely high metal content body out here.",
            )
            self.assertEqual(
                AmbientRadioEngine._filter_hallucinated_system_bodies(
                    "Fuel scoop running cool on this neutron transit, AFMU checks green.",
                    sb_a,
                    star_system=sys_a,
                ),
                "Fuel scoop running cool on this neutron transit, AFMU checks green.",
            )

            # 5. End-to-end trigger_ambient_tick drops hallucinated NPC chatter before TTS
            llm_holder["line"] = f"Sensors show 3 water worlds and biologicals on planet 4 a!"
            tick_res = radio.trigger_ambient_tick("elite_dangerous_64", dispatch_async=False)
            self.assertIsNotNone(tick_res)
            self.assertEqual(tick_res.get("action"), "npc_skipped")
            self.assertEqual(tick_res.get("reason"), "hallucinated_body_intel")
            self.assertEqual(spoken_calls, [])

            # 6. describe_chitchat_grounding includes system body ground truth when star_system is present
            ext = load_bundled_extension("elite_dangerous")
            ext.ambient_radio = radio
            chitchat_rule = ext.describe_chitchat_grounding({"star_system": sys_a})
            self.assertIn("1 High metal content body", chitchat_rule)
            self.assertIn("Confirmed biological signals in this system: NONE", chitchat_rule)

            # Subsequent FSDJump clears live_bodies from prior system
            radio.handle_telemetry_event("elite_dangerous_64", "FSDJump", {"event": "FSDJump", "StarSystem": "System X"})
            ctx_x = radio._get_ctx("elite_dangerous_64")
            self.assertEqual(ctx_x.get("live_bodies"), {})

            # Populate System X with real bio (2 a: Stratum, Bacterium), Water World (3), and geo (1 b)
            radio.handle_telemetry_event(
                "elite_dangerous_64",
                "Scan",
                {"event": "Scan", "StarSystem": "System X", "BodyName": "System X 1 b", "BodyID": 2, "PlanetClass": "Rocky body", "Parents": [{"Planet": 1}]},
            )
            radio.handle_telemetry_event(
                "elite_dangerous_64",
                "FSSBodySignals",
                {"event": "FSSBodySignals", "BodyName": "System X 1 b", "BodyID": 2, "Signals": [{"Type": "$SAA_SignalType_Geological;", "Count": 2}]},
            )
            radio.handle_telemetry_event(
                "elite_dangerous_64",
                "Scan",
                {"event": "Scan", "StarSystem": "System X", "BodyName": "System X 2 a", "BodyID": 4, "PlanetClass": "High metal content body", "Parents": [{"Planet": 3}]},
            )
            radio.handle_telemetry_event(
                "elite_dangerous_64",
                "SAASignalsFound",
                {
                    "event": "SAASignalsFound",
                    "BodyName": "System X 2 a",
                    "BodyID": 4,
                    "Signals": [{"Type": "$SAA_SignalType_Biological;", "Count": 2}],
                    "Genuses": [{"Name": "$Codex_Ent_Stratum_Genus_Name;"}, {"Name": "$Codex_Ent_Bacterium_Genus_Name;"}],
                },
            )
            radio.handle_telemetry_event(
                "elite_dangerous_64",
                "Scan",
                {"event": "Scan", "StarSystem": "System X", "BodyName": "System X 3", "BodyID": 5, "PlanetClass": "Water world"},
            )
            sb_x = radio._get_established_system_bodies("System X", ctx=ctx_x)

            # True bio & water world lines pass
            self.assertEqual(
                AmbientRadioEngine._filter_hallucinated_system_bodies(
                    "Heading down to System X 2 a for Stratum biosignals.",
                    sb_x,
                    star_system="System X",
                ),
                "Heading down to System X 2 a for Stratum biosignals.",
            )
            self.assertEqual(
                AmbientRadioEngine._filter_hallucinated_system_bodies(
                    "Scanning the water world at System X 3.",
                    sb_x,
                    star_system="System X",
                ),
                "Scanning the water world at System X 3.",
            )
            # Bio claimed on non-bio body (System X 3) -> dropped
            self.assertIsNone(
                AmbientRadioEngine._filter_hallucinated_system_bodies(
                    "Checking out biologicals on System X 3.",
                    sb_x,
                    star_system="System X",
                )
            )
            # Genus not present on 2 a (Fonticulua) -> dropped
            self.assertIsNone(
                AmbientRadioEngine._filter_hallucinated_system_bodies(
                    "Scanning Fonticulua on System X 2 a.",
                    sb_x,
                    star_system="System X",
                )
            )
            # Inflated count (3 water worlds when only 1 exists) -> dropped
            self.assertIsNone(
                AmbientRadioEngine._filter_hallucinated_system_bodies(
                    "Spotted 3 water worlds in System X.",
                    sb_x,
                    star_system="System X",
                )
            )

    def test_pop_culture_cameo_gender_locked_voices_and_grounding(self):
        from core.voice_catalog import STUDIO_CLASSIC_BY_ID, get_cached_voices_offline
        from unittest.mock import patch

        offline_by_id = {
            str(v.get("id") or v.get("api_id") or "").strip().lower(): v
            for v in (get_cached_voices_offline() or [])
            if isinstance(v, dict)
        }

        def _assert_voice_gender(voice_name: str, expected_norm: str, label: str = "") -> None:
            vk = str(voice_name or "").strip().lower()
            raw_off = (offline_by_id.get(vk) or {}).get("gender") or ""
            raw_cls = (STUDIO_CLASSIC_BY_ID.get(vk) or {}).get("gender") or ""
            norm_g = (
                AllegianceVoiceSelector._normalize_gender_filter(raw_off)
                or AllegianceVoiceSelector._normalize_gender_filter(raw_cls)
            )
            self.assertEqual(
                norm_g,
                expected_norm,
                f"{label or voice_name} expected {expected_norm}, got offline={raw_off!r} classic={raw_cls!r} ({voice_name})",
            )

        # 1. AllegianceVoiceSelector gender locking across STUDIO_CLASSIC_RAW fallback, offline catalog, AND Masculine/Feminine pools
        male_icons = ("Captain Kirk", "C-3PO", "HAL 9000", "Han Solo")
        female_icons = ("Princess Leia", "GLaDOS", "EDI", "Ellen Ripley")
        with patch("core.tts_manager.get_cached_voices_offline", return_value=[]):
            sel_classic = AllegianceVoiceSelector(voice_pool_loader=lambda: [])
            for icon in male_icons:
                v_name, _ = sel_classic.select_voice(icon, allegiance="Federation", gender="male")
                _assert_voice_gender(v_name, "male", icon)
            for icon in female_icons:
                v_name, _ = sel_classic.select_voice(icon, allegiance="Empire", gender="female")
                _assert_voice_gender(v_name, "female", icon)

        # Normalized voice_catalog style entries using Masculine / Feminine
        norm_pool = [
            {"id": "Orus", "trait": "Firm", "styles": ["Firm"], "gender": "Masculine", "language_code": "en-US"},
            {"id": "Kore", "trait": "Firm", "styles": ["Firm"], "gender": "Feminine", "language_code": "en-US"},
        ]
        sel_norm = AllegianceVoiceSelector(voice_pool_loader=lambda: norm_pool)
        v_m, acc_m = sel_norm.select_voice("Montgomery Scott", allegiance="Alliance", gender="male", preferred_accent="scottish")
        self.assertEqual(v_m, "Orus")
        self.assertEqual(acc_m, "scottish")
        v_f, _ = sel_norm.select_voice("GLaDOS", allegiance="Independent", gender="female")
        self.assertEqual(v_f, "Kore")

        # 2. JSON response parser validates strict male/female gender
        parsed_fenced = AmbientRadioEngine.parse_pop_culture_cameo_response(
            '```json\n{"speaker_name": "Han Solo", "gender": "male", "accent": "american", "line": "Made the approach in twelve parsecs."}\n```'
        )
        self.assertIsNotNone(parsed_fenced)
        self.assertEqual(parsed_fenced["gender"], "male")
        self.assertIsNone(
            AmbientRadioEngine.parse_pop_culture_cameo_response(
                '{"speaker_name": "Unknown", "gender": "unknown", "line": "Testing."}'
            )
        )
        self.assertIsNone(
            AmbientRadioEngine.parse_pop_culture_cameo_response(
                '{"speaker_name": "MissingGender", "line": "Testing."}'
            )
        )

        # 3. End-to-end trigger_ambient_tick with topic_pop_culture=True / False
        fake_eng = _FakeEngine()
        tts_mgr = TTSManager(engine=fake_eng)
        tts_mgr.enqueue_ambient = lambda *a, **kw: True
        self.gm.set_ambient_radio_settings(
            "elite_dangerous_64",
            frequency="moderate",
            station_enabled=True,
            npc_enabled=True,
            carrier_enabled=True,
            bandpass_filter=False,
        )
        llm_responses = []
        spoken = []

        def _fake_llm(prompt, max_tokens):
            return llm_responses.pop(0) if llm_responses else "Routine transit check."

        def _fake_tts(text, voice, accent, pace):
            spoken.append((text, voice, accent))
            return _make_pcm_sine(440.0, duration_sec=0.05)

        radio = AmbientRadioEngine(
            game_manager=self.gm,
            engine=fake_eng,
            tts_manager=tts_mgr,
            llm_generator=_fake_llm,
            tts_synthesizer=_fake_tts,
            start_loop=False,
        )
        radio._pop_culture_cameo_prob = 1.0
        radio._pop_culture_cameo_cooldown_sec = 0.0

        sys_name = "Test Cameo Sys"
        radio.handle_telemetry_event("elite_dangerous_64", "Location", {"event": "Location", "StarSystem": sys_name})
        radio.handle_telemetry_event(
            "elite_dangerous_64",
            "Scan",
            {"event": "Scan", "StarSystem": sys_name, "BodyName": f"{sys_name} 1", "BodyID": 1, "PlanetClass": "High metal content body"},
        )

        sys_intel_mod = load_bundled_submodule("elite_dangerous", "system_intel")
        with patch.object(sys_intel_mod, "get_ed_system_intel_manager") as mock_get_intel:
            mock_intel = mock_get_intel.return_value
            mock_intel.get_cached_system_intel.return_value = None
            mock_intel.precache_system.return_value = False

            # Disabled -> never emits pop culture cameo
            self.gm.set_chitchat_settings("elite_dangerous_64", topic_pop_culture=False)
            llm_responses.append("Normal freighter check-in passing the star.")
            r_off = radio.trigger_ambient_tick("elite_dangerous_64", dispatch_async=False)
            self.assertFalse(r_off.get("pop_culture_cameo", False))

            # Enabled -> male cameo (Captain Kirk) gets male voice
            self.gm.set_chitchat_settings("elite_dangerous_64", topic_pop_culture=True)
            llm_responses.append(
                '{"speaker_name": "Captain Kirk", "gender": "male", "accent": "american", "line": "Keep steady on that heading, Mr. Sulu, one high metal content rock off the bow."}'
            )
            r_kirk = radio.trigger_ambient_tick("elite_dangerous_64", dispatch_async=False)
            self.assertTrue(r_kirk.get("pop_culture_cameo"))
            self.assertEqual(r_kirk["cameo_gender"], "male")
            _assert_voice_gender(r_kirk["voice"], "male", "Captain Kirk")

            # Enabled -> female AI cameo (GLaDOS) gets female voice
            llm_responses.append(
                '{"speaker_name": "GLaDOS", "gender": "female", "accent": "american", "line": "Congratulations on scanning that solitary high metal content body. Science is very proud of you."}'
            )
            r_glados = radio.trigger_ambient_tick("elite_dangerous_64", dispatch_async=False)
            self.assertTrue(r_glados.get("pop_culture_cameo"))
            self.assertEqual(r_glados["cameo_gender"], "female")
            _assert_voice_gender(r_glados["voice"], "female", "GLaDOS")

            # Enabled -> Scottish accent respected for Montgomery Scott
            llm_responses.append(
                '{"speaker_name": "Montgomery Scott", "gender": "male", "accent": "scottish", "line": "She is giving you all the boost she has got, Captain!"}'
            )
            r_scotty = radio.trigger_ambient_tick("elite_dangerous_64", dispatch_async=False)
            self.assertEqual(r_scotty["accent"], "scottish")
            _assert_voice_gender(r_scotty["voice"], "male", "Montgomery Scott")

            # Hallucinated body telemetry inside cameo is STILL blocked before TTS
            prev_spoken_count = len(spoken)
            llm_responses.append(
                '{"speaker_name": "Spock", "gender": "male", "accent": "american", "line": "Sensors indicate 3 water worlds in orbit ahead."}'
            )
            r_bad = radio.trigger_ambient_tick("elite_dangerous_64", dispatch_async=False)
            self.assertEqual(r_bad.get("action"), "npc_skipped")
            self.assertEqual(r_bad.get("reason"), "hallucinated_body_intel")
            self.assertEqual(len(spoken), prev_spoken_count)

        # 4. UI & companion wiring markers present
        repo_root = os.path.dirname(os.path.dirname(os.path.dirname(__file__)))
        with open(os.path.join(repo_root, "ui", "static", "index.html"), "r", encoding="utf-8") as fh:
            self.assertIn("chk-game-chitchat-pop-culture", fh.read())
        with open(os.path.join(repo_root, "ui", "static", "games_tab.js"), "r", encoding="utf-8") as fh:
            self.assertIn("chk-game-chitchat-pop-culture", fh.read())
        with open(os.path.join(repo_root, "assets", "game_modules", "elite_dangerous", "companion.html"), "r", encoding="utf-8") as fh:
            self.assertIn("topic_pop_culture", fh.read())

    def test_no_npc_meta_terms_in_prompts_jokes_and_sanitizers(self):
        sanitize_npc_meta_terms = _ambient_mod.sanitize_npc_meta_terms

        # 1. Deterministic post-sanitizer rewrites meta "NPC" phrasing naturally
        self.assertEqual(
            sanitize_npc_meta_terms("Watch out for an NPC pirate demanding biowaste."),
            "Watch out for a pirate demanding biowaste.",
        )
        self.assertEqual(
            sanitize_npc_meta_terms("An NPC pirate dropped in."),
            "A pirate dropped in.",
        )
        self.assertEqual(
            sanitize_npc_meta_terms("Spotted an NPC authority vessel."),
            "Spotted an authority vessel.",
        )
        out_plural_role = sanitize_npc_meta_terms("NPC pirates are prowling the belt.")
        self.assertNotIn("npc", out_plural_role.lower())
        self.assertIn("pirates are prowling the belt.", out_plural_role.lower())
        self.assertEqual(
            sanitize_npc_meta_terms("Too many NPCs crowding the pad."),
            "Too many local pilots crowding the pad.",
        )

        # 2. module.json joke topics have no out-of-universe "NPC" token
        repo_root = os.path.dirname(os.path.dirname(os.path.dirname(__file__)))
        with open(os.path.join(repo_root, "assets", "game_modules", "elite_dangerous", "module.json"), "r", encoding="utf-8") as fh:
            mod = json.load(fh)
        for j in (mod.get("chitchat_joke_topics") or []):
            self.assertNotIn("npc", str(j).lower())

        # 3. Ambient radio prompts forbid using 'NPC' / 'NPCs'
        p_npc = AmbientRadioEngine.build_npc_chatter_prompt(
            {"pilot_name": "Trader ALP-42", "ship_type": "Type-8 Transporter"},
            {"star_system": "Sol", "known_facilities": []},
        )
        p_stn = AmbientRadioEngine.build_station_chatter_prompt(
            {"station_name": "Jameson Memorial", "station_type": "Orbis", "star_system": "Shinrarta Dezhra"}
        )
        p_car = AmbientRadioEngine.build_carrier_storytelling_prompt(
            "fleet_carrier",
            {"name": "Flight Control", "position": "Deck Officer"},
            "Lone Wolf",
            {},
        )
        p_pop = AmbientRadioEngine.build_pop_culture_cameo_prompt({"star_system": "Sol", "known_facilities": []})
        for prompt in (p_npc, p_stn, p_car, p_pop):
            self.assertIn("NEVER", prompt)
            self.assertIn("'NPC'", prompt)

        # 4. EliteDangerousExtension.sanitize_proactive_callout strips "an NPC pirate"
        ext = load_bundled_extension("elite_dangerous")
        self.assertEqual(
            ext.sanitize_proactive_callout("Just dodged an NPC pirate, Commander."),
            "Just dodged a pirate, Commander.",
        )

    def test_cross_system_station_bleed_blocked_in_deep_space(self):
        from unittest.mock import patch

        fake_eng = _FakeEngine()
        tts_mgr = TTSManager(engine=fake_eng)
        self.gm.set_ambient_radio_settings(
            "elite_dangerous_64",
            frequency="moderate",
            station_enabled=True,
            npc_enabled=True,
            carrier_enabled=True,
            bandpass_filter=False,
        )

        radio = AmbientRadioEngine(
            game_manager=self.gm,
            engine=fake_eng,
            tts_manager=tts_mgr,
            llm_generator=lambda p, max_tokens=200: "Flight Control, Explorer's Anchorage, clear for approach.",
            tts_synthesizer=lambda *a: _make_pcm_sine(440.0, duration_sec=0.05),
            start_loop=False,
        )

        # 1. Startup edge case: ReceiveText from Explorer's Anchorage arrives BEFORE any Location/FSDJump,
        #    while state_snapshot supplies the actual starting star system (Stuemeae FG-Y d7561).
        radio.handle_telemetry_event(
            "elite_dangerous_64",
            "ReceiveText",
            {
                "event": "ReceiveText",
                "From": "Explorer's Anchorage",
                "Message": "$STATION_NoFireZone_exited;",
                "Channel": "npc",
            },
            state_snapshot={"star_system": "Stuemeae FG-Y d7561"},
        )
        # Also inject a corrupted/legacy empty-system carrier entry directly into _entity_registry
        with radio._lock:
            radio._entity_registry["ghost carrier x1y-2z3"] = {
                "entity_name": "Ghost Carrier X1Y-2Z3",
                "entity_type": "carrier",
                "station_type": "FleetCarrier",
                "star_system": "",
                "market_id": None,
            }

        # Settle into Stuemeae FG-Y d7561 docked state first (Allegiance/Economy/Security set)
        with patch.object(_ambient_mod, "roll_dock_speaker", return_value="quiet"):
            radio.handle_telemetry_event(
                "elite_dangerous_64",
                "Docked",
                {"event": "Docked", "StationName": "Explorer's Anchorage", "StationType": "Ocellus"},
                state_snapshot={"star_system": "Stuemeae FG-Y d7561"},
            )
        radio.handle_telemetry_event(
            "elite_dangerous_64",
            "Location",
            {
                "event": "Location",
                "StarSystem": "Stuemeae FG-Y d7561",
                "SystemAllegiance": "Independent",
                "SystemEconomy_Localised": "Tourism",
                "SystemSecurity_Localised": "Medium",
                "StationName": "Explorer's Anchorage",
                "StationType": "Ocellus",
                "Docked": True,
            },
        )

        # 2. Jump >1000 LY out into uninhabited deep space (empty allegiance/security, None economy)
        radio.handle_telemetry_event(
            "elite_dangerous_64",
            "FSDJump",
            {
                "event": "FSDJump",
                "StarSystem": "Byoomao JT-P d6-3225",
                "SystemAllegiance": "",
                "SystemEconomy_Localised": "None",
                "SystemSecurity_Localised": "",
            },
        )
        ctx = radio._get_ctx("elite_dangerous_64")
        self.assertEqual(ctx["star_system"], "Byoomao JT-P d6-3225")
        self.assertEqual(ctx["station_name"], "")
        self.assertEqual(ctx["allegiance"], "")
        self.assertEqual(ctx["economy"], "None")
        self.assertEqual(ctx["security"], "")

        sys_intel_mod = load_bundled_submodule("elite_dangerous", "system_intel")
        with patch.object(sys_intel_mod, "get_ed_system_intel_manager") as mock_get_intel:
            mock_intel = mock_get_intel.return_value
            mock_intel.get_cached_system_intel.return_value = None
            mock_intel.precache_system.return_value = False

            known = radio._get_established_system_facilities("Byoomao JT-P d6-3225", ctx=ctx)
            self.assertEqual(known, [])

            foreign = radio._get_foreign_system_facilities("Byoomao JT-P d6-3225", known_facilities=known)
            self.assertIn("Explorer's Anchorage", foreign)
            self.assertIn("Ghost Carrier X1Y-2Z3", foreign)

            # Deep-space trigger_ambient_tick must drop Explorer's Anchorage & empty-system station bleed!
            tick_res = radio.trigger_ambient_tick("elite_dangerous_64", dispatch_async=False)
            self.assertIsNotNone(tick_res)
            self.assertEqual(tick_res.get("action"), "npc_skipped")
            self.assertEqual(tick_res.get("reason"), "hallucinated_facility")

        # 3. Direct filter checks: foreign facility, Anchorage suffix, and Flight Control without known facilities
        self.assertIsNone(
            AmbientRadioEngine._filter_hallucinated_facilities(
                "Explorer's Anchorage, all telemetry checks clean out here.",
                known_facilities=[],
                star_system="Byoomao JT-P d6-3225",
                foreign_facilities=["Explorer's Anchorage"],
            )
        )
        self.assertIsNone(
            AmbientRadioEngine._filter_hallucinated_facilities(
                "Heading back to Explorer's Anchorage after this scan.",
                known_facilities=[],
                star_system="Byoomao JT-P d6-3225",
            )
        )
        self.assertIsNone(
            AmbientRadioEngine._filter_hallucinated_facilities(
                "Flight Control, just passing through the beacon.",
                known_facilities=[],
                star_system="Byoomao JT-P d6-3225",
            )
        )

        # 4. Location event without StationName clears stale station context
        with radio._lock:
            ctx["station_name"] = "Explorer's Anchorage"
            ctx["at_station_instance"] = True
        radio.handle_telemetry_event(
            "elite_dangerous_64",
            "Location",
            {
                "event": "Location",
                "StarSystem": "Byoomao JT-P d6-3225",
                "Docked": False,
                "SystemAllegiance": "",
                "SystemEconomy_Localised": "None",
            },
        )
        self.assertEqual(ctx["station_name"], "")
        self.assertFalse(ctx["at_station_instance"])
        tts_mgr.stop()

    def test_ambient_handoff_streams_first_chunk_without_waiting_for_full_synthesis(self):
        import asyncio
        from core.engine import SolenethEngine

        pcm_ambient = _make_pcm_sine(650.0, duration_sec=0.15)
        fake_eng = _FakeEngine()
        tts_mgr = TTSManager(engine=fake_eng, max_ambient_queue=2, post_speech_delay_sec=0.02)

        def _wait_ambient_playing():
            deadline = time.time() + 1.5
            while not tts_mgr.is_ambient_playing() and time.time() < deadline:
                time.sleep(0.01)
            self.assertTrue(tts_mgr.is_ambient_playing())

        try:
            # 1. Long multi-chunk synthesis while ambient is playing
            eng = SolenethEngine.__new__(SolenethEngine)
            eng.audio = None
            eng.is_speaking = False
            chunk1 = b"\x01\x02" * 240
            chunk2 = b"\x03\x04" * 240

            async def _fake_long_synth(*, on_pcm_chunk, **_kw):
                await asyncio.sleep(0.03)
                on_pcm_chunk(chunk1)
                await asyncio.sleep(0.70)
                on_pcm_chunk(chunk2)

            eng._stream_synthesize_speech = _fake_long_synth
            emitted = []

            self.assertTrue(tts_mgr.enqueue_ambient(pcm_ambient, apply_bandpass=False, sender="Pilot 1"))
            _wait_ambient_playing()

            async def _run_long():
                tok = await eng._synthesize_with_ambient_handoff(
                    tts_mgr=tts_mgr,
                    priority=FLOOR_PRIORITY_USER_REPLY,
                    owner="copilot",
                    cancel_fn=lambda: False,
                    on_pcm_chunk=lambda c: emitted.append((time.monotonic(), tts_mgr.is_ambient_playing(), c)),
                    timeout=3.0,
                    text="long reply",
                )
                self.assertIsNotNone(tok)
                self.assertTrue(tts_mgr.is_floor_busy())
                tts_mgr.release_speech_floor(tok)

            asyncio.run(_run_long())
            self.assertEqual([c for _, _, c in emitted], [chunk1, chunk2])
            # chunk1 must fire after ambient finished, and strictly before chunk2 finished synthesizing
            self.assertFalse(emitted[0][1])
            self.assertFalse(emitted[1][1])
            self.assertGreaterEqual(emitted[1][0] - emitted[0][0], 0.45)
            self.assertFalse(tts_mgr.is_floor_busy())

            # 2. Short synthesis finishing before ambient ends
            short_chunk = b"\x05\x06" * 120
            short_emitted = []

            async def _fake_short_synth(*, on_pcm_chunk, **_kw):
                await asyncio.sleep(0.01)
                on_pcm_chunk(short_chunk)

            eng._stream_synthesize_speech = _fake_short_synth
            self.assertTrue(tts_mgr.enqueue_ambient(pcm_ambient, apply_bandpass=False, sender="Pilot 2"))
            _wait_ambient_playing()

            async def _run_short():
                tok = await eng._synthesize_with_ambient_handoff(
                    tts_mgr=tts_mgr,
                    priority=FLOOR_PRIORITY_USER_REPLY,
                    owner="copilot",
                    cancel_fn=lambda: False,
                    on_pcm_chunk=lambda c: short_emitted.append((tts_mgr.is_ambient_playing(), c)),
                    timeout=3.0,
                    text="short reply",
                )
                self.assertIsNotNone(tok)
                tts_mgr.release_speech_floor(tok)

            asyncio.run(_run_short())
            self.assertEqual(short_emitted, [(False, short_chunk)])
            self.assertFalse(tts_mgr.is_floor_busy())

            # 3. Empty synthesis before ambient ends returns None and does not leak the floor
            async def _fake_empty_synth(*, on_pcm_chunk, **_kw):
                await asyncio.sleep(0.01)

            eng._stream_synthesize_speech = _fake_empty_synth
            empty_emitted = []
            self.assertTrue(tts_mgr.enqueue_ambient(pcm_ambient, apply_bandpass=False, sender="Pilot 3"))
            _wait_ambient_playing()

            async def _run_empty():
                tok = await eng._synthesize_with_ambient_handoff(
                    tts_mgr=tts_mgr,
                    priority=FLOOR_PRIORITY_USER_REPLY,
                    owner="copilot",
                    cancel_fn=lambda: False,
                    on_pcm_chunk=empty_emitted.append,
                    timeout=3.0,
                    text="empty reply",
                )
                self.assertIsNone(tok)

            asyncio.run(_run_empty())
            self.assertEqual(empty_emitted, [])
            deadline = time.time() + 1.5
            while tts_mgr.is_floor_busy() and time.time() < deadline:
                time.sleep(0.01)
            self.assertFalse(tts_mgr.is_floor_busy())
        finally:
            tts_mgr.stop()

    def test_finish_tts_output_pads_tail_and_banter_holds_ducking(self):
        import asyncio
        from unittest.mock import patch
        from core.engine import SolenethEngine

        # 1. Default inter-speaker breath pause is 0.65s
        default_mgr = TTSManager(engine=_FakeEngine())
        try:
            self.assertAlmostEqual(default_mgr.post_speech_delay_sec, 0.65, places=3)
        finally:
            default_mgr.stop()

        # 2. _finish_tts_output appends 220ms silence pad (10560 bytes) after desktop PCM writes
        written = []
        flushed = []

        class _FakeAudio:
            def __init__(self):
                self.is_speaking = False

            def write_output_chunk(self, data):
                written.append(data)

            def flush_output(self):
                flushed.append(len(written))

            def is_output_empty(self):
                return True

        eng = SolenethEngine.__new__(SolenethEngine)
        eng.audio = _FakeAudio()
        eng._companion_server = None
        eng._phone_tts_utterance_active = False
        eng._desktop_tts_wrote_pcm = False
        eng._kill_playback_flag = False
        eng._display_sleep_audio_logged = False

        with patch("core.display_power.should_suppress_desktop_wake", return_value=False):
            eng._emit_tts_pcm_chunk(b"\x10\x20" * 50)
        eng._finish_tts_output()
        self.assertEqual(len(written), 2)
        self.assertEqual(written[1], b"\x00" * 10560)
        self.assertEqual(flushed, [2])

        # No extra pad when nothing new was written
        written.clear()
        flushed.clear()
        eng._finish_tts_output()
        self.assertEqual(written, [])
        self.assertEqual(flushed, [0])

        # No pad when playback was killed
        written.clear()
        flushed.clear()
        with patch("core.display_power.should_suppress_desktop_wake", return_value=False):
            eng._emit_tts_pcm_chunk(b"\x10\x20" * 10)
        eng._kill_playback_flag = True
        eng._finish_tts_output()
        self.assertEqual(len(written), 1)
        self.assertEqual(flushed, [1])

        # 3. _speak_feedback suppresses standby/listening when has_following_segment=True and emits it on final segment
        eng2 = SolenethEngine.__new__(SolenethEngine)
        eng2.audio = _FakeAudio()
        eng2.is_running = True
        eng2.is_speaking = False
        eng2._kill_playback_flag = False
        eng2._companion_server = None
        eng2._phone_tts_utterance_active = False
        eng2._desktop_tts_wrote_pcm = False
        eng2._display_sleep_audio_logged = False
        eng2.config_getter = lambda: {"api": {"agent_name": "Soleneth"}}
        eng2.get_voice_pace = lambda: "natural"
        eng2.is_on_demand_mode = lambda: True
        eng2._has_phone_tts_active = lambda: False
        events = []
        eng2.notify = lambda ev, payload: events.append((ev, payload.get("state")))

        async def _fake_synth(*, on_pcm_chunk, **_kw):
            on_pcm_chunk(b"\x01\x02" * 20)

        eng2._stream_synthesize_speech = _fake_synth
        tts_mgr = TTSManager(engine=_FakeEngine(), post_speech_delay_sec=0.02)
        eng2.tts_manager = tts_mgr
        try:
            asyncio.run(eng2._speak_feedback("First line", has_following_segment=True))
            self.assertFalse(tts_mgr.is_floor_busy())
            self.assertEqual(events, [("status", "speaking")])

            events.clear()
            asyncio.run(eng2._speak_feedback("Second line", has_following_segment=False))
            self.assertFalse(tts_mgr.is_floor_busy())
            self.assertEqual(events, [("status", "speaking"), ("status", "standby")])
        finally:
            tts_mgr.stop()

    def test_station_standing_crime_ledger_and_journal_seeding(self):
        bgs_mod = load_bundled_submodule("elite_dangerous", "bgs_powerplay")
        bgs = bgs_mod.BgsPowerplayTracker()
        fake_eng = _FakeEngine()
        tts_mgr = TTSManager(engine=fake_eng)
        radio = AmbientRadioEngine(
            self.gm,
            engine=fake_eng,
            tts_manager=tts_mgr,
            llm_generator=lambda p, m: "Copy, Commander Retholtz.",
            tts_synthesizer=lambda t, v, a, p: _make_pcm_sine(900.0, 0.05),
            start_loop=False,
            bgs_tracker=bgs,
        )
        try:
            with tempfile.TemporaryDirectory() as jdir:
                jp = os.path.join(jdir, "Journal.2026-12-21T080000.01.log")
                lines = [
                    {"event": "Commander", "Name": "CMDR Retholtz"},
                    {"event": "Statistics", "Crime": {"Notoriety": 3}},
                    {"event": "CommitCrime", "CrimeType": "murder", "Faction": "Pirate Guild", "Bounty": 10000},
                    {"event": "CommitCrime", "CrimeType": "assault", "Faction": "Sol United Federation", "Fine": 400},
                    {"event": "Reputation", "Federation": 92.5, "Empire": -10.0},
                    {
                        "event": "Location",
                        "StarSystem": "Sol",
                        "SystemAllegiance": "Federation",
                        "SystemGovernment_Localised": "Democracy",
                        "SystemSecurity_Localised": "High Security",
                        "SystemFaction": {"Name": "Sol United Federation"},
                        "Factions": [
                            {"Name": "Sol United Federation", "MyReputation": 95.0, "Allegiance": "Federation", "Government": "Democracy", "FactionState": "Boom"},
                            {"Name": "Secondary Party", "MyReputation": -92.0, "Allegiance": "Independent", "Government": "Corporate", "FactionState": "Lockdown"},
                        ],
                    },
                ]
                with open(jp, "w", encoding="utf-8") as fh:
                    for row in lines:
                        fh.write(json.dumps(row) + "\n")
                radio.seed_commander_and_crime_state("elite_dangerous_64", jdir)
                bgs.handle_journal_event("Location", lines[-1])

            # Non-controlling station faction uses its OWN reputation (-92 => Hostile), not Sol United Federation (+95)
            st_hostile = radio.build_station_standing_context(
                "elite_dangerous_64",
                raw_event={"event": "Docked", "StationName": "Minor Dock", "StationType": "Outpost", "StationFaction": {"Name": "Secondary Party"}, "Wanted": False},
            )
            self.assertEqual(st_hostile["commander_name"], "Retholtz")
            self.assertEqual(st_hostile["reputation_tier"], "Hostile")
            self.assertTrue(st_hostile["local_hostile"])
            self.assertFalse(st_hostile["local_wanted"])
            self.assertEqual(st_hostile["notoriety"], 4)  # 3 from Statistics + 1 from murder
            self.assertEqual(st_hostile["external_bounties_total"], 10000)
            self.assertTrue(st_hostile["has_external_criminal_record"])
            self.assertTrue(st_hostile["is_elevated_atc"])

            # Allied main faction with active outside bounties + notoriety => Allied + external record + local fine
            st_allied = radio.build_station_standing_context(
                "elite_dangerous_64",
                raw_event={"event": "Docked", "StationName": "Mars High", "StationType": "Orbis", "StationFaction": {"Name": "Sol United Federation"}, "Wanted": False},
            )
            self.assertEqual(st_allied["reputation_tier"], "Allied")
            self.assertTrue(st_allied["local_active_fine"])
            self.assertFalse(st_allied["local_wanted"])
            self.assertTrue(st_allied["has_external_criminal_record"])
            self.assertTrue(st_allied["is_elevated_atc"])

            # PayBounties clears external faction bounty; PayFines clears local fine
            radio.handle_telemetry_event("elite_dangerous_64", "PayBounties", {"event": "PayBounties", "Faction": "Pirate Guild"})
            radio.handle_telemetry_event("elite_dangerous_64", "PayFines", {"event": "PayFines", "Faction": "Sol United Federation"})
            st_after = radio.build_station_standing_context(
                "elite_dangerous_64",
                raw_event={"event": "Docked", "StationName": "Mars High", "StationType": "Orbis", "StationFaction": {"Name": "Sol United Federation"}},
            )
            self.assertEqual(st_after["external_bounties_total"], 0)
            self.assertFalse(st_after["local_active_fine"])

            # Died clears remaining bounties/fines
            radio.handle_telemetry_event("elite_dangerous_64", "CommitCrime", {"event": "CommitCrime", "Faction": "Some Authority", "Bounty": 5000})
            radio.handle_telemetry_event("elite_dangerous_64", "Died", {"event": "Died"})
            st_dead = radio.build_station_standing_context(
                "elite_dangerous_64",
                raw_event={"event": "Docked", "StationName": "Mars High", "StationType": "Orbis", "StationFaction": {"Name": "Sol United Federation"}},
            )
            self.assertEqual(st_dead["external_bounties_total"], 0)
        finally:
            tts_mgr.stop()

    def test_roll_dock_speaker_probabilities_and_boundaries(self):
        roll = _ambient_mod.roll_dock_speaker
        # Normal (both available): 45 / 45 / 10
        self.assertEqual(roll(is_elevated=False, station_available=True, crew_available=True, rng=lambda: 0.00), "station")
        self.assertEqual(roll(is_elevated=False, station_available=True, crew_available=True, rng=lambda: 0.449), "station")
        self.assertEqual(roll(is_elevated=False, station_available=True, crew_available=True, rng=lambda: 0.45), "crew")
        self.assertEqual(roll(is_elevated=False, station_available=True, crew_available=True, rng=lambda: 0.899), "crew")
        self.assertEqual(roll(is_elevated=False, station_available=True, crew_available=True, rng=lambda: 0.90), "quiet")
        # Elevated (both available): 75 / 20 / 5
        self.assertEqual(roll(is_elevated=True, station_available=True, crew_available=True, rng=lambda: 0.749), "station")
        self.assertEqual(roll(is_elevated=True, station_available=True, crew_available=True, rng=lambda: 0.75), "crew")
        self.assertEqual(roll(is_elevated=True, station_available=True, crew_available=True, rng=lambda: 0.949), "crew")
        self.assertEqual(roll(is_elevated=True, station_available=True, crew_available=True, rng=lambda: 0.95), "quiet")
        # Station unavailable => default
        self.assertEqual(roll(is_elevated=True, station_available=False, crew_available=True, rng=lambda: 0.1), "default")
        # Station only
        self.assertEqual(roll(is_elevated=False, station_available=True, crew_available=False, rng=lambda: 0.44), "station")
        self.assertEqual(roll(is_elevated=False, station_available=True, crew_available=False, rng=lambda: 0.46), "quiet")
        self.assertEqual(roll(is_elevated=True, station_available=True, crew_available=False, rng=lambda: 0.74), "station")
        self.assertEqual(roll(is_elevated=True, station_available=True, crew_available=False, rng=lambda: 0.76), "quiet")

        # Statistical sanity across 4000 trials
        import random as _rnd
        rng_obj = _rnd.Random(123)
        norm_res = [roll(is_elevated=False, station_available=True, crew_available=True, rng=rng_obj.random) for _ in range(4000)]
        self.assertTrue(0.41 <= norm_res.count("station") / 4000 <= 0.49)
        self.assertTrue(0.41 <= norm_res.count("crew") / 4000 <= 0.49)
        self.assertTrue(0.07 <= norm_res.count("quiet") / 4000 <= 0.13)

        elev_res = [roll(is_elevated=True, station_available=True, crew_available=True, rng=rng_obj.random) for _ in range(4000)]
        self.assertTrue(0.71 <= elev_res.count("station") / 4000 <= 0.79)
        self.assertTrue(0.16 <= elev_res.count("crew") / 4000 <= 0.24)
        self.assertTrue(0.03 <= elev_res.count("quiet") / 4000 <= 0.08)

    def test_station_prompts_criminal_vs_lawful_and_docked_sanitizer(self):
        build_prompt = AmbientRadioEngine.build_station_transition_prompt
        sanitize = _ambient_mod.sanitize_docked_callout

        # Sanitizer strips approach/pad/slot instructions after touchdown
        raw = "Welcome Commander Retholtz, please proceed to pad 14. Cleared for landing, proceed through the mail slot."
        cleaned = sanitize(raw)
        self.assertNotIn("proceed to pad", cleaned.lower())
        self.assertNotIn("cleared for landing", cleaned.lower())
        self.assertNotIn("mail slot", cleaned.lower())
        self.assertIn("Commander Retholtz", cleaned)
        self.assertIn("secured on the pad", cleaned.lower())

        # Lawful + Allied + Notorious => disdain mixed with good graces + no proceed to pad
        p_lawful = build_prompt(
            "docked",
            {
                "commander_name": "Retholtz",
                "station_name": "Abraham Lincoln",
                "station_type": "Orbis",
                "facility_kind": "station",
                "station_faction": "Sol United Federation",
                "station_allegiance": "Federation",
                "station_government": "Democracy",
                "reputation_tier": "Allied",
                "is_criminal": False,
                "local_wanted": False,
                "local_hostile": False,
                "notoriety": 4,
                "external_bounties_total": 25000,
                "external_bounty_factions": ["Outlaw Syndicate"],
                "has_external_criminal_record": True,
            },
        )
        self.assertIn("Commander Retholtz", p_lawful)
        self.assertIn("ALREADY TOUCHED DOWN", p_lawful)
        self.assertIn("RESPECTFUL BUT WATCHFUL", p_lawful)
        self.assertIn("good graces", p_lawful)
        self.assertIn("NEVER insult or demean", p_lawful)

        # Criminal/Anarchy + Notorious => amused & impressed roguish respect + open pad rule for settlement
        p_crim = build_prompt(
            "docked",
            {
                "commander_name": "Retholtz",
                "station_name": "Tortuga Landing",
                "station_type": "OnFootSettlement",
                "facility_kind": "settlement",
                "station_faction": "Kumo Crew",
                "station_allegiance": "Independent",
                "station_government": "Anarchy",
                "reputation_tier": "Cordial",
                "is_criminal": True,
                "local_wanted": False,
                "notoriety": 6,
                "external_bounties_total": 100000,
                "has_external_criminal_record": True,
            },
        )
        self.assertIn("Commander Retholtz", p_crim)
        self.assertIn("AMUSED & IMPRESSED", p_crim)
        self.assertIn("NEVER mention a mail slot", p_crim)

        # Visiting carrier uses open-pad rule and Commander name
        p_vc = build_prompt(
            "undocked",
            {
                "commander_name": "Retholtz",
                "station_name": "Wanderer (K1L-99Z)",
                "station_type": "FleetCarrier",
                "facility_kind": "visiting_carrier",
                "reputation_tier": "Neutral",
                "is_criminal": False,
            },
        )
        self.assertIn("Commander Retholtz", p_vc)
        self.assertIn("LIFTED OFF THE PAD", p_vc)
        self.assertIn("NEVER mention a mail slot", p_vc)

    def test_owned_carrier_mixes_cmdr_and_callsign_and_handles_departure(self):
        self.gm.set_ambient_radio_settings("elite_dangerous_64", frequency="moderate", station_enabled=True, carrier_enabled=True, bandpass_filter=False)
        self.gm.set_callsign("elite_dangerous_64", "Boss;Ace")
        self.gm.set_carrier_roster_settings("elite_dangerous_64", "fleet_carrier", enabled=True, random_voices=True, identifier="Nostromo (X9B-42K)")
        pick_addr = _ambient_mod._pick_carrier_address
        self.assertEqual(pick_addr("Retholtz", "Boss;Ace", rng=lambda: 0.1), "Commander Retholtz")
        self.assertEqual(pick_addr("Retholtz", "Boss;Ace", rng=lambda: 0.6), "Ace")

        captured = []
        fake_eng = _FakeEngine()
        tts_mgr = TTSManager(engine=fake_eng)
        radio = AmbientRadioEngine(
            self.gm,
            engine=fake_eng,
            tts_manager=tts_mgr,
            llm_generator=lambda p, m: (captured.append(p) or "Clear of deck, Boss."),
            tts_synthesizer=lambda t, v, a, p: _make_pcm_sine(950.0, 0.05),
            start_loop=False,
        )
        try:
            radio.handle_telemetry_event("elite_dangerous_64", "LoadGame", {"event": "LoadGame", "Commander": "Retholtz"})
            radio.handle_telemetry_event(
                "elite_dangerous_64",
                "Docked",
                {"event": "Docked", "StationName": "X9B-42K", "StationType": "FleetCarrier", "StarSystem": "Sol"},
                dispatch_async=False,
            )
            self.assertEqual(radio.consume_event_chatter_routing("elite_dangerous_64", "Docked"), "suppress")
            from unittest.mock import patch as _patch
            with _patch.object(_ambient_mod, "roll_dock_speaker", return_value="station"):
                res_dep = radio.handle_telemetry_event(
                    "elite_dangerous_64",
                    "Undocked",
                    {"event": "Undocked", "StationName": "X9B-42K", "StationType": "FleetCarrier"},
                    dispatch_async=False,
                )
            self.assertEqual(res_dep["action"], "carrier_departure")
            self.assertIn("departure clearance", captured[-1].lower())
            self.assertEqual(radio.consume_event_chatter_routing("elite_dangerous_64", "Undocked"), "suppress")
        finally:
            tts_mgr.stop()

    def test_undocked_preserves_station_context_and_trade_route_yields(self):
        self.gm.set_ambient_radio_settings("elite_dangerous_64", frequency="moderate", station_enabled=True, bandpass_filter=False)
        captured = []
        fake_eng = _FakeEngine()
        tts_mgr = TTSManager(engine=fake_eng)
        radio = AmbientRadioEngine(
            self.gm,
            engine=fake_eng,
            tts_manager=tts_mgr,
            llm_generator=lambda p, m: (captured.append(p) or "Safe flight, Commander Retholtz. Proceed to pad 5."),
            tts_synthesizer=lambda t, v, a, p: _make_pcm_sine(950.0, 0.05),
            start_loop=False,
        )
        try:
            radio.handle_telemetry_event("elite_dangerous_64", "Commander", {"event": "Commander", "Name": "Retholtz"})
            radio.handle_telemetry_event(
                "elite_dangerous_64",
                "Location",
                {
                    "event": "Location",
                    "StarSystem": "Sol",
                    "SystemAllegiance": "Federation",
                    "SystemFaction": {"Name": "Mother Gaia"},
                    "Factions": [{"Name": "Mother Gaia", "MyReputation": 96.0, "Allegiance": "Federation"}],
                },
            )
            from unittest.mock import patch as _patch
            with _patch.object(_ambient_mod, "roll_dock_speaker", return_value="station"):
                res_dock = radio.handle_telemetry_event(
                    "elite_dangerous_64",
                    "Docked",
                    {"event": "Docked", "StarSystem": "Sol", "StationName": "Mars High", "StationType": "Orbis", "StationFaction": {"Name": "Mother Gaia"}},
                    dispatch_async=False,
                )
            self.assertEqual(res_dock["action"], "station_docked_callout")
            # Sanitizer must have rewritten "Proceed to pad 5" on the Docked line
            self.assertNotIn("proceed to pad", res_dock["line"].lower())
            self.assertEqual(radio.consume_event_chatter_routing("elite_dangerous_64", "Docked"), "suppress")

            # Undocked without StationFaction still knows Mars High & Mother Gaia (Allied)
            with _patch.object(_ambient_mod, "roll_dock_speaker", return_value="station"):
                res_undock = radio.handle_telemetry_event(
                    "elite_dangerous_64",
                    "Undocked",
                    {"event": "Undocked", "StationName": "Mars High", "StationType": "Orbis"},
                    dispatch_async=False,
                )
            self.assertEqual(res_undock["action"], "station_undocked_callout")
            self.assertEqual(res_undock["standing"]["station_faction"], "Mother Gaia")
            self.assertEqual(res_undock["standing"]["reputation_tier"], "Allied")
            self.assertEqual(radio.consume_event_chatter_routing("elite_dangerous_64", "Undocked"), "suppress")

            # Active Cargo Vector stop yields completely to Crew trade-stop callout
            self.gm.ed_plotter = SimpleNamespace(
                get_snapshot=lambda: {
                    "active_route_type": "cargo",
                    "routes": {"cargo": {"hops": [{"system": "Sol", "station": "Mars High", "status": "current"}]}},
                }
            )
            res_yield = radio.handle_telemetry_event(
                "elite_dangerous_64",
                "Docked",
                {"event": "Docked", "StarSystem": "Sol", "StationName": "Mars High", "StationType": "Orbis"},
                dispatch_async=False,
            )
            self.assertTrue(res_yield.get("trade_route_yield"))
            self.assertIsNone(radio.consume_event_chatter_routing("elite_dangerous_64", "Docked"))
        finally:
            tts_mgr.stop()

    def test_ed45_unconfirmed_jurisdictions_and_cross_session_seeding_and_decay(self):
        fake_eng = _FakeEngine()
        tts_mgr = TTSManager(engine=fake_eng)
        radio = AmbientRadioEngine(
            self.gm,
            engine=fake_eng,
            tts_manager=tts_mgr,
            llm_generator=lambda p, m: "Copy.",
            tts_synthesizer=lambda t, v, a, p: _make_pcm_sine(900.0, 0.05),
            start_loop=False,
        )
        try:
            # 1. ED 4.5 Jurisdictions array with Confirmed=False adds ZERO bounties and ZERO notoriety
            ctx = radio._get_ctx("elite_dangerous_64")
            radio.handle_telemetry_event(
                "elite_dangerous_64",
                "CommitCrime",
                {
                    "event": "CommitCrime",
                    "CrimeType": "onFoot_murder",
                    "Victim": "Emilio Mcclure",
                    "Jurisdictions": [
                        {"Type": "Faction", "Name": "Ukraine Colonist Alliance", "Bounty": 25000, "Confirmed": False, "Hostile": True}
                    ],
                },
            )
            self.assertEqual(ctx["notoriety"], 0)
            self.assertEqual(ctx["active_bounties_by_faction"], {})

            # 2. ED 4.5 Jurisdictions array with Confirmed=True records faction bounty and increments notoriety
            radio.handle_telemetry_event(
                "elite_dangerous_64",
                "CommitCrime",
                {
                    "event": "CommitCrime",
                    "CrimeType": "onFoot_murder",
                    "Jurisdictions": [
                        {"Type": "Faction", "Name": "Colonia Security", "Bounty": 15000, "Confirmed": True}
                    ],
                },
            )
            self.assertEqual(ctx["notoriety"], 1)
            self.assertEqual(ctx["active_bounties_by_faction"], {"Colonia Security": 15000})

            # 3. Notoriety decays 1 point per 2 hours (7200s)
            ctx["notoriety"] = 3
            ctx["notoriety_updated_ts"] = 1_000_000.0
            eff_fn = _ambient_mod._compute_effective_notoriety
            self.assertEqual(eff_fn(ctx, now_ts=1_000_000.0 + 3600.0), 3)
            self.assertEqual(eff_fn(ctx, now_ts=1_000_000.0 + 7200.0), 2)
            self.assertEqual(eff_fn(ctx, now_ts=1_000_000.0 + 30000.0), 0)

            # 4. Multi-journal seeding does NOT leak yesterday's confirmed murders into today's clean session
            radio2 = AmbientRadioEngine(
                self.gm,
                engine=fake_eng,
                tts_manager=tts_mgr,
                start_loop=False,
            )
            with tempfile.TemporaryDirectory() as jdir:
                old_jp = os.path.join(jdir, "Journal.2026-12-20T160232.01.log")
                new_jp = os.path.join(jdir, "Journal.2026-12-21T115250.01.log")
                with open(old_jp, "w", encoding="utf-8") as fh:
                    fh.write(json.dumps({"event": "Commander", "Name": "Retholtz"}) + "\n")
                    fh.write(json.dumps({
                        "event": "CommitCrime",
                        "CrimeType": "onFoot_murder",
                        "Jurisdictions": [{"Type": "Faction", "Name": "Ukraine Colonist Alliance", "Bounty": 25000, "Confirmed": True}],
                    }) + "\n")
                with open(new_jp, "w", encoding="utf-8") as fh:
                    fh.write(json.dumps({
                        "event": "Location",
                        "StarSystem": "Colonia",
                        "SystemAllegiance": "Independent",
                        "SystemSecurity_Localised": "Low Security",
                        "Factions": [{"Name": "Colonia Council", "MyReputation": 100.0, "Allegiance": "Independent"}],
                    }) + "\n")
                radio2.seed_commander_and_crime_state("elite_dangerous_64", jdir)

            standing = radio2.build_station_standing_context(
                "elite_dangerous_64",
                raw_event={"event": "Docked", "StationName": "Taylor Engineering Foundry", "StationType": "OnFootSettlement", "StationFaction": {"Name": "Colonia Council"}},
            )
            self.assertEqual(standing["commander_name"], "Retholtz")
            self.assertEqual(standing["reputation_tier"], "Allied")
            self.assertEqual(standing["notoriety"], 0)
            self.assertEqual(standing["external_bounties_total"], 0)
            self.assertFalse(standing["has_external_criminal_record"])
        finally:
            tts_mgr.stop()

    def test_compromised_settlement_silences_atc_and_routes_raid_details_to_crew(self):
        from unittest.mock import patch as _patch
        self.gm.set_ambient_radio_settings("elite_dangerous_64", frequency="moderate", station_enabled=True, bandpass_filter=False)
        self.gm.set_chitchat_settings("elite_dangerous_64", frequency="rare")
        fake_eng = _FakeEngine()
        tts_mgr = TTSManager(engine=fake_eng)
        radio = AmbientRadioEngine(
            self.gm,
            engine=fake_eng,
            tts_manager=tts_mgr,
            llm_generator=lambda p, m: "Clear skies, Commander.",
            tts_synthesizer=lambda t, v, a, p: _make_pcm_sine(950.0, 0.05),
            start_loop=False,
        )
        try:
            # 1. Dock at settlement, log unconfirmed on-foot murders + pull Power Regulator
            with _patch.object(_ambient_mod, "roll_dock_speaker", return_value="quiet"):
                radio.handle_telemetry_event(
                    "elite_dangerous_64",
                    "Docked",
                    {"event": "Docked", "StarSystem": "Los", "StationName": "Lorenz's Installation", "StationType": "OnFootSettlement"},
                    dispatch_async=False,
                )
            radio.handle_telemetry_event(
                "elite_dangerous_64",
                "CommitCrime",
                {
                    "event": "CommitCrime",
                    "CrimeType": "onFoot_murder",
                    "Victim": "Heather Pruitt",
                    "Jurisdictions": [{"Type": "Faction", "Name": "Local Co", "Bounty": 25000, "Confirmed": False}],
                },
                state_snapshot={"on_foot": True},
            )
            radio.handle_telemetry_event(
                "elite_dangerous_64",
                "CommitCrime",
                {
                    "event": "CommitCrime",
                    "CrimeType": "onFoot_murder",
                    "Victim": "Nora Irwin",
                    "Jurisdictions": [{"Type": "Faction", "Name": "Local Co", "Bounty": 25000, "Confirmed": False}],
                },
                state_snapshot={"on_foot": True},
            )
            reg_res = radio.handle_telemetry_event(
                "elite_dangerous_64",
                "BackpackChange",
                {"event": "BackpackChange", "Added": [{"Name": "largecapacitypowerregulator", "Name_Localised": "Power Regulator", "Count": 1}]},
                state_snapshot={"on_foot": True},
            )
            self.assertEqual(reg_res["action"], "settlement_raid_updated")
            self.assertTrue(reg_res["power_regulator_pulled"])

            # Ambient settlement chatter is suppressed while still at the dark/raided settlement
            self.assertIsNone(radio.trigger_ambient_tick("elite_dangerous_64", dispatch_async=False))

            # Undocked NEVER emits Settlement ATC; routes to Ship Crew (75%) with exact kill + regulator grounding
            with _patch.object(_ambient_mod.random, "random", return_value=0.10):
                undock_res = radio.handle_telemetry_event(
                    "elite_dangerous_64",
                    "Undocked",
                    {"event": "Undocked", "StationName": "Lorenz's Installation", "StationType": "OnFootSettlement"},
                    dispatch_async=False,
                )
            self.assertEqual(undock_res["action"], "undock_raided_settlement_routed_to_crew")
            self.assertEqual(radio.consume_event_chatter_routing("elite_dangerous_64", "Undocked"), "force_crew")
            grounding = radio.get_departure_raid_grounding("elite_dangerous_64")
            self.assertIn("Power Regulator was PULLED", grounding)
            self.assertIn("2 on-foot kills", grounding)
            self.assertIn("NEVER pretend ATC responded", grounding)

            # 2. Anarchy settlement: Power Regulator pull alone (0 crimes) still silences ATC
            with _patch.object(_ambient_mod, "roll_dock_speaker", return_value="quiet"):
                radio.handle_telemetry_event(
                    "elite_dangerous_64",
                    "Docked",
                    {"event": "Docked", "StarSystem": "Los", "StationName": "Anarchy Farm", "StationType": "OnFootSettlement"},
                    dispatch_async=False,
                )
            radio.handle_telemetry_event(
                "elite_dangerous_64",
                "CollectItems",
                {"event": "CollectItems", "Name": "largecapacitypowerregulator", "Count": 1},
                state_snapshot={"on_foot": True},
            )
            with _patch.object(_ambient_mod.random, "random", return_value=0.90):
                undock_anarchy = radio.handle_telemetry_event(
                    "elite_dangerous_64",
                    "Undocked",
                    {"event": "Undocked", "StationName": "Anarchy Farm", "StationType": "OnFootSettlement"},
                    dispatch_async=False,
                )
            self.assertEqual(undock_anarchy["action"], "undock_raided_settlement_quiet")
            self.assertEqual(radio.consume_event_chatter_routing("elite_dangerous_64", "Undocked"), "suppress")
            g_reg_only = radio.get_departure_raid_grounding("elite_dangerous_64")
            self.assertIn("SETTLEMENT POWER SHUTDOWN", g_reg_only)
            self.assertIn("do NOT invent kill counts", g_reg_only)

            # 3. SupercruiseEntry / new clean Docked resets raid state so next settlement ATC works normally
            radio.handle_telemetry_event("elite_dangerous_64", "SupercruiseEntry", {"event": "SupercruiseEntry"})
            with _patch.object(_ambient_mod, "roll_dock_speaker", return_value="quiet"):
                radio.handle_telemetry_event(
                    "elite_dangerous_64",
                    "Docked",
                    {"event": "Docked", "StarSystem": "Colonia", "StationName": "Clean Base", "StationType": "OnFootSettlement"},
                    dispatch_async=False,
                )
            with _patch.object(_ambient_mod, "roll_dock_speaker", return_value="station"):
                undock_clean = radio.handle_telemetry_event(
                    "elite_dangerous_64",
                    "Undocked",
                    {"event": "Undocked", "StationName": "Clean Base", "StationType": "OnFootSettlement"},
                    dispatch_async=False,
                )
            self.assertEqual(undock_clean["action"], "station_undocked_callout")
        finally:
            tts_mgr.stop()

    def test_anarchy_terms_replaced_with_criminal_sector_in_prompts_and_sanitizers(self):
        self.assertEqual(_ambient_mod.format_spoken_security("Anarchy"), "Criminal Sector")
        self.assertEqual(_ambient_mod.format_spoken_security("Lawless"), "Criminal Sector")
        self.assertEqual(_ambient_mod.format_spoken_security("High Criminal"), "High Criminal")
        self.assertEqual(_ambient_mod.format_spoken_government("Anarchy"), "Criminal")

        san = _ambient_mod.sanitize_anarchy_terms
        self.assertEqual(san("Welcome to an anarchy system, Commander."), "Welcome to a Criminal Sector, Commander.")
        self.assertEqual(san("Docking at an anarchy settlement in anarchy space."), "Docking at a Criminal settlement in Criminal Sector.")
        self.assertNotIn("anarchy", san("Watch yourself in anarchy.").lower())

        # Prompts still detect is_criminal=True for legacy Anarchy values but emit Criminal Sector phrasing
        p_stn = AmbientRadioEngine.build_station_transition_prompt(
            "docked",
            {
                "commander_name": "Retholtz",
                "station_name": "Tortuga",
                "station_type": "OnFootSettlement",
                "facility_kind": "settlement",
                "station_government": "Anarchy",
                "is_criminal": True,
                "notoriety": 3,
                "has_external_criminal_record": True,
            },
        )
        self.assertIn("CRIMINAL SECTOR PORT", p_stn)
        self.assertIn("AMUSED & IMPRESSED", p_stn)
        self.assertIn("NEVER use the word 'Anarchy'", p_stn)

        p_npc = AmbientRadioEngine.build_npc_chatter_prompt(
            {"pilot_name": "Raider 1", "ship_type": "Krait MkII"},
            {"star_system": "Badland", "economy": "Extraction", "security": "Anarchy"},
        )
        self.assertIn("security: Criminal Sector", p_npc)
        self.assertNotIn("security: Anarchy", p_npc)

        ext = load_bundled_extension("elite_dangerous")
        self.assertEqual(
            ext.sanitize_proactive_callout("Entering an anarchy system now."),
            "Entering a Criminal Sector now.",
        )

    def test_ambient_npc_chatter_blocks_commander_and_crew_cmdr_names(self):
        buf = LocalTrafficBuffer(ttl_seconds=480.0, max_entries=15)
        # Reject Crew CMDR own ship, Crew CMDR other player, CMDR prefix, and bare player name
        self.assertIsNone(buf.record_ship_targeted({
            "event": "ShipTargeted",
            "TargetLocked": True,
            "PilotName": "$RolePanel2_crew; $cmdr_decorate:#name=Retholtz;",
            "PilotName_Localised": "Crew CMDR Retholtz",
            "Ship_Localised": "Caspian Explorer",
        }, commander_name="Retholtz"))
        self.assertIsNone(buf.record_ship_targeted({
            "event": "ShipTargeted",
            "TargetLocked": True,
            "PilotName": "$RolePanel2_crew; $cmdr_decorate:#name=OtherPilot;",
            "PilotName_Localised": "Crew CMDR OtherPilot",
            "Ship_Localised": "Anaconda",
        }, commander_name="Retholtz"))
        self.assertIsNone(buf.record_ship_targeted({
            "event": "ShipTargeted",
            "TargetLocked": True,
            "PilotName_Localised": "CMDR Retholtz",
            "Ship_Localised": "Krait MkII",
        }, commander_name="Retholtz"))
        self.assertIsNone(buf.record_ship_targeted({
            "event": "ShipTargeted",
            "TargetLocked": True,
            "PilotName_Localised": "Retholtz",
            "Ship_Localised": "Krait MkII",
        }, commander_name="Retholtz"))
        # Accept normal NPC
        self.assertIsNotNone(buf.record_ship_targeted({
            "event": "ShipTargeted",
            "TargetLocked": True,
            "PilotName_Localised": "System Authority Vessel",
            "Ship_Localised": "Viper MkIII",
        }, commander_name="Retholtz"))

        # Reject ReceiveText matching Crew CMDR or player name
        self.assertIsNone(buf.record_receive_text({
            "event": "ReceiveText",
            "From_Localised": "Crew CMDR Retholtz",
            "Channel": "npc",
            "Message_Localised": "Standing by.",
        }, commander_name="Retholtz"))
        self.assertIsNone(buf.record_receive_text({
            "event": "ReceiveText",
            "From_Localised": "Retholtz",
            "Channel": "local",
            "Message_Localised": "Standing by.",
        }, commander_name="Retholtz"))

        self.gm.set_ambient_radio_settings(
            "elite_dangerous_64",
            frequency="moderate",
            station_enabled=False,
            npc_enabled=True,
            carrier_enabled=False,
            bandpass_filter=False,
        )
        fake_eng = _FakeEngine()
        tts_mgr = TTSManager(engine=fake_eng)
        tts_calls = []

        # 1. Learning Commander purges pre-existing buffer entry & ignores own ShipTargeted
        radio = AmbientRadioEngine(
            self.gm,
            engine=fake_eng,
            tts_manager=tts_mgr,
            llm_generator=lambda p, m: "This is Commander Retholtz requesting approach vector.",
            tts_synthesizer=lambda t, v, a, p: (tts_calls.append(t) or _make_pcm_sine(900.0, 0.05)),
            start_loop=False,
        )
        try:
            radio.traffic_buffer._upsert({
                "key": "retholtz",
                "pilot_name": "Retholtz",
                "ship_type": "Caspian Explorer",
                "star_system": "Sol",
                "source": "ShipTargetted",
            }, now=time.time())
            radio.handle_telemetry_event("elite_dangerous_64", "Commander", {"event": "Commander", "Name": "Retholtz"})
            self.assertEqual(len(radio.traffic_buffer.get_entries()), 0)

            res_ignored = radio.handle_telemetry_event("elite_dangerous_64", "ShipTargeted", {
                "event": "ShipTargeted",
                "TargetLocked": True,
                "PilotName": "$RolePanel2_crew; $cmdr_decorate:#name=Retholtz;",
                "PilotName_Localised": "Crew CMDR Retholtz",
                "Ship_Localised": "Caspian Explorer",
            })
            self.assertIsNone(res_ignored)

            # 2. Prompt includes explicit negative rule against player's name
            p_npc = AmbientRadioEngine.build_npc_chatter_prompt(
                {"pilot_name": "Hauler ALP-12", "ship_type": "Type-9 Heavy"},
                {"star_system": "Sol", "commander_name": "Retholtz"},
            )
            self.assertIn("Retholtz", p_npc)
            self.assertIn("NEVER use or impersonate the player's Commander name", p_npc)

            # 3. Trigger skips buffered commander entry and drops leaked LLM line before TTS
            radio.traffic_buffer._upsert({
                "key": "crew cmdr retholtz",
                "pilot_name": "Crew CMDR Retholtz",
                "ship_type": "Caspian Explorer",
                "star_system": "Sol",
                "source": "ShipTargetted",
            }, now=time.time())
            res_tick = radio.trigger_ambient_tick("elite_dangerous_64", dispatch_async=False)
            self.assertEqual(res_tick, {"action": "npc_skipped", "reason": "commander_name_leak"})
            self.assertEqual(len(tts_calls), 0)

            # 4. Pop-culture cameo leaking Commander's name is discarded and falls back to normal NPC line
            radio._llm_generator = lambda p, m: (
                json.dumps({"speaker_name": "Commander Retholtz", "gender": "male", "accent": "default", "line": "Red leader standing by."})
                if "POP CULTURE" in p
                else "Miner VKT-44 entering the belt, keeping comms clear."
            )
            self.gm.set_chitchat_settings("elite_dangerous_64", topic_pop_culture=True)
            radio._pop_culture_cameo_prob = 1.0
            radio._last_pop_culture_cameo_ts = 0.0
            res_cameo = radio.trigger_ambient_tick("elite_dangerous_64", dispatch_async=False)
            self.assertIsNotNone(res_cameo)
            self.assertFalse(res_cameo.get("pop_culture_cameo", False))
            self.assertEqual(res_cameo["action"], "npc_chatter")
            self.assertNotIn("retholtz", res_cameo["sender"].lower())
            self.assertNotIn("retholtz", res_cameo["line"].lower())
        finally:
            radio.stop()

    def test_clean_standing_after_pay_bounties_ship_swap_and_docked_omits_wanted(self):
        fake_eng = _FakeEngine()
        tts_mgr = TTSManager(engine=fake_eng)
        radio = AmbientRadioEngine(
            self.gm,
            engine=fake_eng,
            tts_manager=tts_mgr,
            llm_generator=lambda p, m: "Copy, Commander.",
            tts_synthesizer=lambda t, v, a, p: _make_pcm_sine(900.0, 0.05),
            start_loop=False,
        )
        try:
            # 1. Commit a ship crime in Ship A (ShipID=1), then swap to clean Ship B (ShipID=2)
            radio.handle_telemetry_event("elite_dangerous_64", "LoadGame", {"event": "LoadGame", "Commander": "Retholtz", "ShipID": 1})
            radio.handle_telemetry_event("elite_dangerous_64", "CommitCrime", {"event": "CommitCrime", "CrimeType": "murder", "Faction": "Hauser Syndicate", "Bounty": 10000})
            radio.handle_telemetry_event("elite_dangerous_64", "ShipyardSwap", {"event": "ShipyardSwap", "ShipType": "anaconda", "ShipID": 2})

            st_clean_swap = radio.build_station_standing_context(
                "elite_dangerous_64",
                raw_event={"event": "Docked", "StationName": "Hauser's Reach", "StationType": "Coriolis", "StationFaction": {"Name": "Robigo Cartel"}},
                state_snapshot={"legal_state": "Clean", "notoriety": 0},
            )
            self.assertEqual(st_clean_swap["external_bounties_total"], 0)
            self.assertFalse(st_clean_swap["local_wanted"])

            # Swapping back to hot Ship A restores its ship-scoped bounty
            radio.handle_telemetry_event("elite_dangerous_64", "ShipyardSwap", {"event": "ShipyardSwap", "ShipType": "python", "ShipID": 1})
            st_hot_back = radio.build_station_standing_context(
                "elite_dangerous_64",
                raw_event={"event": "Docked", "StationName": "Hauser's Reach", "StationType": "Coriolis", "StationFaction": {"Name": "Robigo Cartel"}},
                state_snapshot={"legal_state": "Clean"},
            )
            self.assertEqual(st_hot_back["external_bounties_total"], 10000)

            # 2. PayBounties clears bounty AND resets notoriety even if state_snapshot carries stale notoriety=3
            radio.handle_telemetry_event("elite_dangerous_64", "PayBounties", {"event": "PayBounties", "Faction": "Hauser Syndicate", "AllFines": True})
            st_after_pay = radio.build_station_standing_context(
                "elite_dangerous_64",
                raw_event={"event": "Docked", "StationName": "Hauser's Reach", "StationType": "Coriolis", "StationFaction": {"Name": "Robigo Cartel"}},
                state_snapshot={"legal_state": "Clean", "notoriety": 3, "station_wanted": True},
            )
            self.assertEqual(st_after_pay["notoriety"], 0)
            self.assertEqual(st_after_pay["external_bounties_total"], 0)
            self.assertFalse(st_after_pay["has_external_criminal_record"])
            self.assertFalse(st_after_pay["local_wanted"])

            # 3. On-foot crime stays commander-scoped across ship swaps until paid
            radio.handle_telemetry_event("elite_dangerous_64", "CommitCrime", {"event": "CommitCrime", "CrimeType": "onFoot_assault", "Faction": "Local Guard", "Bounty": 2500})
            radio.handle_telemetry_event("elite_dangerous_64", "ShipyardSwap", {"event": "ShipyardSwap", "ShipType": "anaconda", "ShipID": 2})
            st_foot = radio.build_station_standing_context(
                "elite_dangerous_64",
                raw_event={"event": "Docked", "StationName": "Safe Port", "StationType": "Orbis", "StationFaction": {"Name": "Other Faction"}},
                state_snapshot={"legal_state": "Clean"},
            )
            self.assertEqual(st_foot["external_bounties_total"], 2500)

            # 4. Docking clean at a lawful station with Wanted omitted prunes stale local bounty
            st_lawful = radio.build_station_standing_context(
                "elite_dangerous_64",
                raw_event={"event": "Docked", "StationName": "Guard Post", "StationType": "Orbis", "StationFaction": {"Name": "Local Guard"}},
                state_snapshot={"legal_state": "Clean", "station_wanted": True},
            )
            self.assertFalse(st_lawful["local_wanted"])
            self.assertEqual(st_lawful["external_bounties_total"], 0)
        finally:
            tts_mgr.stop()

    def test_pop_culture_cameo_rotation_persists_and_avoids_han_solo_priming(self):
        self.assertGreaterEqual(len(AmbientRadioEngine.POP_CULTURE_CAMEO_ROSTER), 80)
        p_default = AmbientRadioEngine.build_pop_culture_cameo_prompt({"star_system": "Sol", "known_facilities": []})
        self.assertNotIn("Han Solo", p_default)
        self.assertNotIn("Kessel", p_default)

        deck_usage = {}
        hist_entries = []
        self.gm.get_chitchat_deck_usage = lambda _gid: deck_usage
        self.gm.record_chitchat_deck_usage = lambda _gid, dn, lbl: deck_usage.setdefault(dn, {}).__setitem__(
            lbl[:80].strip().lower(), {"ts": time.time(), "label": lbl}
        )
        self.gm.record_chitchat_history = lambda _gid, entry: hist_entries.append(entry)
        self.gm.set_ambient_radio_settings("elite_dangerous_64", frequency="moderate", station_enabled=True, npc_enabled=True, bandpass_filter=False)
        self.gm.set_chitchat_settings("elite_dangerous_64", topic_pop_culture=True)

        fake_eng = _FakeEngine()
        tts_mgr = TTSManager(engine=fake_eng)
        tts_mgr.enqueue_ambient = lambda *a, **kw: True
        seen_names = set()
        for _ in range(3):
            # Simulate fresh AmbientRadioEngine restart each time
            radio = AmbientRadioEngine(
                game_manager=self.gm,
                engine=fake_eng,
                tts_manager=tts_mgr,
                llm_generator=lambda p, m: json.dumps({
                    "speaker_name": p.split("Voice '", 1)[1].split("'", 1)[0] if "Voice '" in p else "Spock",
                    "gender": "male",
                    "accent": "american",
                    "line": "Cruising cleanly past the arrival beacon.",
                }),
                tts_synthesizer=lambda t, v, a, p: _make_pcm_sine(440.0, 0.05),
                start_loop=False,
            )
            radio._pop_culture_cameo_prob = 1.0
            radio._pop_culture_cameo_cooldown_sec = 0.0
            radio.handle_telemetry_event("elite_dangerous_64", "Location", {"event": "Location", "StarSystem": "Sol"})
            try:
                res = radio.trigger_ambient_tick("elite_dangerous_64", dispatch_async=False)
                self.assertTrue(res.get("pop_culture_cameo"))
                seen_names.add(res["sender"])
            finally:
                radio.stop()
        self.assertEqual(len(seen_names), 3)
        self.assertEqual(len(deck_usage.get("radio_cameo", {})), 3)
        self.assertEqual(len(hist_entries), 3)

    def test_is_surface_facility_distinguishes_orbital_outpost_from_surface_settlement(self):
        is_surface = _ambient_mod.is_surface_facility
        # Orbital facilities -> False
        for st_type, st_name in (
            ("Outpost", "Robigo Mines"),
            ("Coriolis", "Jameson Memorial"),
            ("Orbis", "Abraham Lincoln"),
            ("Ocellus", "Titan's Daughter"),
            ("FleetCarrier", "UEE Nostromo"),
            ("MegaShip", "Rescue Ship"),
            ("AsteroidBase", "Freeholm"),
        ):
            self.assertFalse(is_surface(st_type, st_name), f"{st_type} / {st_name} should be orbital")
        # Surface facilities -> True
        for st_type, st_name in (
            ("OnFootSettlement", "Chua's Serenity"),
            ("CraterOutpost", "Farseer Inc"),
            ("CraterPort", "Darnielle's Progress"),
            ("PlanetaryPort", "Newholm Station"),
            ("PlanetaryOutpost", "Kepler Base"),
            ("SurfaceStation", "Kippax Dock"),
        ):
            self.assertTrue(is_surface(st_type, st_name), f"{st_type} / {st_name} should be surface")
        # Unknown station_type falls back to live state snapshot
        self.assertTrue(is_surface("", "", state_snapshot={"landed": True}))
        self.assertTrue(is_surface("", "", state_snapshot={"in_srv": True}))
        self.assertFalse(is_surface("", "", state_snapshot={"docked": True}))

    def test_orbital_station_prompts_forbid_surface_winds_and_descent(self):
        p_outpost = AmbientRadioEngine.build_station_chatter_prompt({
            "station_name": "Robigo Mines",
            "station_type": "Outpost",
            "allegiance": "Independent",
            "star_system": "Robigo",
        })
        self.assertIn("ZERO-ATMOSPHERE VACUUM", p_outpost)
        self.assertIn("NEVER mention surface winds", p_outpost)

        p_trans = AmbientRadioEngine.build_station_transition_prompt("docked", {
            "station_name": "Robigo Mines",
            "station_type": "Outpost",
            "facility_kind": "station",
            "allegiance": "Independent",
        })
        self.assertIn("ZERO-ATMOSPHERE VACUUM", p_trans)
        self.assertIn("NEVER mention surface winds", p_trans)

        p_carrier = AmbientRadioEngine.build_carrier_storytelling_prompt(
            "fleet_carrier",
            {"name": "Deck Chief", "position": "Flight Control"},
            "UEE Nostromo",
            {},
        )
        self.assertIn("zero-atmosphere vacuum", p_carrier)
        self.assertIn("NEVER mention surface winds", p_carrier)

        p_carrier_dep = AmbientRadioEngine.build_carrier_storytelling_prompt(
            "fleet_carrier",
            {"name": "Deck Chief", "position": "Flight Control"},
            "UEE Nostromo",
            {},
            is_departure=True,
        )
        self.assertIn("zero-atmosphere vacuum", p_carrier_dep)

        p_surface = AmbientRadioEngine.build_station_chatter_prompt({
            "station_name": "Chua's Serenity",
            "station_type": "OnFootSettlement",
            "allegiance": "Independent",
            "star_system": "Los",
        })
        self.assertNotIn("ZERO-ATMOSPHERE VACUUM", p_surface)
        self.assertIn("planetary surface facility", p_surface)

    def test_sanitize_surface_weather_references_rewrites_orbital_only(self):
        san = _ambient_mod.sanitize_surface_weather_references
        raw = "Incoming vessels, watch your descent due to surface winds on pad 2."
        fixed = san(raw, station_type="Outpost", station_name="Robigo Mines")
        self.assertNotIn("surface winds", fixed.lower())
        self.assertNotIn("watch your descent", fixed.lower())
        self.assertIn("approach vector", fixed.lower())
        self.assertIn("thruster wash", fixed.lower())

        # Surface settlement line stays untouched
        kept = san(raw, station_type="OnFootSettlement", station_name="Chua's Serenity")
        self.assertEqual(kept, raw)

        # Extension grounding + sanitizer also enforce orbital vacuum guard at Robigo Mines
        ext = load_bundled_extension("elite_dangerous")
        grounding = ext.describe_chitchat_grounding({
            "star_system": "Robigo",
            "station": "Robigo Mines",
            "station_type": "Outpost",
            "docked": True,
        })
        self.assertIn("ORBITAL SPACE FACILITY (VACUUM)", grounding)
        self.assertIn("NEVER mention surface winds", grounding)
        callout = ext.sanitize_proactive_callout(
            raw,
            state_snapshot={
                "star_system": "Robigo",
                "station": "Robigo Mines",
                "station_type": "Outpost",
                "docked": True,
            },
        )
        self.assertNotIn("surface winds", callout.lower())
        self.assertNotIn("watch your descent", callout.lower())

    def test_supercruise_exit_non_station_bodies_never_become_stations(self):
        fake_eng = _FakeEngine()
        tts_mgr = TTSManager(engine=fake_eng, post_speech_delay_sec=0.05)
        with tempfile.TemporaryDirectory() as tmp:
            db_path = os.path.join(tmp, "history.db")
            indexer = JournalIndexer(db_path=db_path, journal_dir=os.path.join(tmp, "journals"))
            try:
                self.gm.set_ambient_radio_settings(
                    "elite_dangerous_64",
                    frequency="moderate",
                    station_enabled=True,
                    npc_enabled=True,
                    bandpass_filter=False,
                )
                radio = AmbientRadioEngine(
                    self.gm,
                    engine=fake_eng,
                    tts_manager=tts_mgr,
                    journal_indexer=indexer,
                    llm_generator=lambda p, m: "Cleared for pad five, Commander.",
                    tts_synthesizer=lambda *a: _make_pcm_sine(700.0, duration_sec=0.05),
                    start_loop=False,
                )
                radio.handle_telemetry_event(
                    "elite_dangerous_64",
                    "Location",
                    {"event": "Location", "StarSystem": "Col 285 Sector ZK-O d6-149", "Docked": False},
                )

                # 1. PlanetaryRing exit (exact user bug report) clears station context and never emits station ATC
                ring_name = "Col 285 Sector ZK-O d6-149 2 A Ring"
                radio.handle_telemetry_event(
                    "elite_dangerous_64",
                    "SupercruiseExit",
                    {
                        "event": "SupercruiseExit",
                        "StarSystem": "Col 285 Sector ZK-O d6-149",
                        "Body": ring_name,
                        "BodyType": "PlanetaryRing",
                    },
                )
                ctx = radio._get_ctx("elite_dangerous_64")
                self.assertFalse(ctx["at_station_instance"])
                self.assertEqual(ctx["station_name"], "")
                self.assertEqual(ctx["station_type"], "")
                self.assertIsNone(indexer.lookup_entity(ring_name))
                self.assertNotIn(ring_name.lower(), radio._entity_registry)

                tick = radio.trigger_ambient_tick("elite_dangerous_64", dispatch_async=False)
                self.assertIsNotNone(tick)
                self.assertEqual(tick["channel"], "npc")
                self.assertNotIn("Station -", tick.get("speaker_label", ""))
                tts_mgr.preempt_ambient("ptt")

                # 2. Other non-station BodyTypes clear any prior station context and stay out of entity_registry
                for btype, bname in (
                    ("AsteroidCluster", "Col 285 Sector ZK-O d6-149 A Belt Cluster 1"),
                    ("Planet", "Col 285 Sector ZK-O d6-149 2"),
                    ("Star", "Col 285 Sector ZK-O d6-149"),
                    ("Null", "Col 285 Sector ZK-O d6-149 2 a"),
                    ("StellarRing", "Col 285 Sector ZK-O d6-149 A A Ring"),
                ):
                    # Seed a real station first to verify the subsequent non-station drop clears it
                    radio.handle_telemetry_event(
                        "elite_dangerous_64",
                        "SupercruiseExit",
                        {
                            "event": "SupercruiseExit",
                            "StarSystem": "Col 285 Sector ZK-O d6-149",
                            "Body": "Baird Ring",
                            "BodyType": "Station",
                        },
                    )
                    self.assertTrue(ctx["at_station_instance"])
                    self.assertEqual(ctx["station_name"], "Baird Ring")

                    radio.handle_telemetry_event(
                        "elite_dangerous_64",
                        "SupercruiseExit",
                        {
                            "event": "SupercruiseExit",
                            "StarSystem": "Col 285 Sector ZK-O d6-149",
                            "Body": bname,
                            "BodyType": btype,
                        },
                    )
                    self.assertFalse(ctx["at_station_instance"], f"Failed to clear for {btype}")
                    self.assertEqual(ctx["station_name"], "", f"Failed to clear station_name for {btype}")
                    self.assertEqual(ctx["station_type"], "", f"Failed to clear station_type for {btype}")
                    self.assertIsNone(indexer.lookup_entity(bname), f"Polluted entity_registry for {btype}")

                # 3. Genuine station with 'Ring' in its name STILL works properly
                radio.handle_telemetry_event(
                    "elite_dangerous_64",
                    "SupercruiseExit",
                    {
                        "event": "SupercruiseExit",
                        "StarSystem": "Col 285 Sector ZK-O d6-149",
                        "Body": "Baird Ring",
                        "BodyType": "Station",
                    },
                )
                self.assertTrue(ctx["at_station_instance"])
                self.assertEqual(ctx["station_name"], "Baird Ring")
                self.assertIsNotNone(indexer.lookup_entity("Baird Ring"))

                tick_st = radio.trigger_ambient_tick("elite_dangerous_64", dispatch_async=False)
                self.assertIsNotNone(tick_st)
                self.assertEqual(tick_st["channel"], "station")
                self.assertEqual(tick_st["speaker_label"], "Station - Baird Ring")
                tts_mgr.preempt_ambient("ptt")

                # 4. Defense-in-depth: forced bad ctx refuses station mode and transition callout returns None
                for bad_name, bad_type in (
                    ("Col 285 Sector ZK-O d6-149 2 A Ring", "PlanetaryRing"),
                    ("Sol 3", ""),
                    ("", "Coriolis"),
                ):
                    ctx["at_station_instance"] = True
                    ctx["docked"] = False
                    ctx["star_system"] = "Sol" if bad_name == "Sol 3" else "Col 285 Sector ZK-O d6-149"
                    ctx["station_name"] = bad_name
                    ctx["station_type"] = bad_type
                    tick_def = radio.trigger_ambient_tick("elite_dangerous_64", dispatch_async=False)
                    self.assertIsNotNone(tick_def)
                    self.assertEqual(tick_def["channel"], "npc", f"Leaked station mode for {bad_name!r}/{bad_type!r}")
                    tts_mgr.preempt_ambient("ptt")

                    self.assertIsNone(
                        radio.trigger_station_transition_callout(
                            "elite_dangerous_64",
                            "docked",
                            {
                                "station_name": bad_name,
                                "station_type": bad_type,
                                "star_system": ctx["star_system"],
                            },
                            dispatch_async=False,
                        )
                    )

                radio.stop()
            finally:
                indexer.stop()
                tts_mgr.stop()

    def test_journal_indexer_rejects_and_purges_non_station_entities(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = os.path.join(tmp, "history.db")
            j_dir = os.path.join(tmp, "journals")
            indexer = JournalIndexer(db_path=db_path, journal_dir=j_dir)
            try:
                # 1. register_entity rejects PlanetaryRing and AsteroidCluster
                self.assertFalse(
                    indexer.register_entity(
                        "Col 285 Sector ZK-O d6-149 2 A Ring",
                        "station",
                        star_system="Col 285 Sector ZK-O d6-149",
                        station_type="PlanetaryRing",
                        source_event="SupercruiseExit",
                    )
                )
                self.assertFalse(
                    indexer.register_entity(
                        "Col 285 Sector ZK-O d6-149 A Belt Cluster 1",
                        "station",
                        star_system="Col 285 Sector ZK-O d6-149",
                        station_type="AsteroidCluster",
                        source_event="SupercruiseExit",
                    )
                )
                self.assertIsNone(indexer.lookup_entity("Col 285 Sector ZK-O d6-149 2 A Ring"))
                self.assertIsNone(indexer.lookup_entity("Col 285 Sector ZK-O d6-149 A Belt Cluster 1"))

                # 2. Seed a polluted PlanetaryRing row + valid station directly into SQLite
                with indexer._lock:
                    indexer._conn.execute(
                        "INSERT INTO entity_registry (entity_key, entity_name, entity_type, station_type, star_system, source_event) "
                        "VALUES (?, ?, ?, ?, ?, ?)",
                        (
                            "col 285 sector zk-o d6-149 2 a ring",
                            "Col 285 Sector ZK-O d6-149 2 A Ring",
                            "station",
                            "PlanetaryRing",
                            "Col 285 Sector ZK-O d6-149",
                            "SupercruiseExit",
                        ),
                    )
                    indexer._conn.execute(
                        "INSERT INTO entity_registry (entity_key, entity_name, entity_type, station_type, star_system, source_event) "
                        "VALUES (?, ?, ?, ?, ?, ?)",
                        (
                            "baird ring",
                            "Baird Ring",
                            "station",
                            "Orbis",
                            "Sol",
                            "Docked",
                        ),
                    )
                    indexer._conn.commit()
            finally:
                indexer.stop()

            # 3. Reopening JournalIndexer auto-purges polluted PlanetaryRing row while preserving Baird Ring
            indexer2 = JournalIndexer(db_path=db_path, journal_dir=j_dir)
            try:
                self.assertIsNone(indexer2.lookup_entity("Col 285 Sector ZK-O d6-149 2 A Ring"))
                kept = indexer2.lookup_entity("Baird Ring")
                self.assertIsNotNone(kept)
                self.assertEqual(kept["entity_name"], "Baird Ring")
            finally:
                indexer2.stop()

    def test_celestial_body_name_and_station_helpers_edge_cases(self):
        self.assertTrue(_ambient_mod.is_non_station_body_type("PlanetaryRing"))
        self.assertTrue(_ambient_mod.is_non_station_body_type("AsteroidCluster"))
        self.assertTrue(_ambient_mod.is_non_station_body_type("StellarRing"))
        self.assertTrue(_ambient_mod.is_non_station_body_type("Planet"))
        self.assertTrue(_ambient_mod.is_non_station_body_type("Star"))
        self.assertTrue(_ambient_mod.is_non_station_body_type("Null"))
        self.assertFalse(_ambient_mod.is_non_station_body_type("Orbis"))
        self.assertFalse(_ambient_mod.is_non_station_body_type("Coriolis"))
        self.assertFalse(_ambient_mod.is_non_station_body_type("AsteroidBase"))
        self.assertFalse(_ambient_mod.is_non_station_body_type("FleetCarrier"))
        self.assertFalse(_ambient_mod.is_non_station_body_type("OnFootSettlement"))

        self.assertTrue(_ambient_mod.is_celestial_body_name("Col 285 Sector ZK-O d6-149 2 A Ring", "Col 285 Sector ZK-O d6-149"))
        self.assertTrue(_ambient_mod.is_celestial_body_name("Saturn A Ring", "Sol"))
        self.assertTrue(_ambient_mod.is_celestial_body_name("Sol 3", "Sol"))
        self.assertTrue(_ambient_mod.is_celestial_body_name("Sol A Belt Cluster 2", "Sol"))
        self.assertTrue(_ambient_mod.is_celestial_body_name("Col 285 Sector ZK-O d6-149 2"))
        self.assertFalse(_ambient_mod.is_celestial_body_name("Baird Ring", "Sol"))
        self.assertFalse(_ambient_mod.is_celestial_body_name("Whitson Ring", "Sol"))
        self.assertFalse(_ambient_mod.is_celestial_body_name("Orbital Construction Site: Col 285 Sector ZK-O d6-149 2", "Col 285 Sector ZK-O d6-149"))
        self.assertFalse(_ambient_mod.is_celestial_body_name("SQD-777", "Sol"))

    def test_unified_chatter_tiers_aliases_and_breathing_room(self):
        from unittest.mock import MagicMock, patch
        from core.game_triggers import CompanionChitChatManager
        from core.game_additional_sounds import ADDITIONAL_SOUND_FREQUENCY_INTERVALS, SHIP_PET_FREQUENCY_INTERVALS
        self.assertIs(ADDITIONAL_SOUND_FREQUENCY_INTERVALS, SHIP_PET_FREQUENCY_INTERVALS)

        # 1. Unified tier ranges across Crew, Ambient Radio, and Ship Pets
        expected = {
            "rare": (300.0, 600.0),
            "occasional": (180.0, 420.0),
            "chatty": (60.0, 240.0),
        }
        for tier, bounds in expected.items():
            prof = CompanionChitChatManager.FREQUENCY_PROFILES[tier]
            self.assertEqual(prof["cooldown_range"], bounds)
            self.assertEqual(prof["idle_range"], bounds)

        self.assertEqual(_ambient_mod.FREQUENCY_INTERVALS_SEC["rare"], (300.0, 600.0))
        self.assertEqual(_ambient_mod.FREQUENCY_INTERVALS_SEC["moderate"], (180.0, 420.0))
        self.assertEqual(_ambient_mod.FREQUENCY_INTERVALS_SEC["occasional"], (180.0, 420.0))
        self.assertEqual(_ambient_mod.FREQUENCY_INTERVALS_SEC["lively"], (60.0, 240.0))
        self.assertEqual(_ambient_mod.FREQUENCY_INTERVALS_SEC["chatty"], (60.0, 240.0))

        self.assertEqual(SHIP_PET_FREQUENCY_INTERVALS["rare"], (300.0, 600.0))
        self.assertEqual(SHIP_PET_FREQUENCY_INTERVALS["moderate"], (180.0, 420.0))
        self.assertEqual(SHIP_PET_FREQUENCY_INTERVALS["occasional"], (180.0, 420.0))
        self.assertEqual(SHIP_PET_FREQUENCY_INTERVALS["lively"], (60.0, 240.0))
        self.assertEqual(SHIP_PET_FREQUENCY_INTERVALS["chatty"], (60.0, 240.0))

        # 2. Alias normalization preserves canonical stored keys
        self.gm.set_chitchat_settings("elite_dangerous_64", frequency="moderate")
        self.assertEqual(self.gm.get_chitchat_settings("elite_dangerous_64")["frequency"], "occasional")
        self.gm.set_chitchat_settings("elite_dangerous_64", frequency="lively")
        self.assertEqual(self.gm.get_chitchat_settings("elite_dangerous_64")["frequency"], "chatty")

        self.gm.set_ambient_radio_settings("elite_dangerous_64", frequency="occasional")
        self.assertEqual(self.gm.get_ambient_radio_settings("elite_dangerous_64")["frequency"], "moderate")
        self.gm.set_ambient_radio_settings("elite_dangerous_64", frequency="chatty")
        self.assertEqual(self.gm.get_ambient_radio_settings("elite_dangerous_64")["frequency"], "lively")

        self.gm.set_ship_pet_settings("elite_dangerous_64", frequency="occasional")
        self.assertEqual(self.gm.get_ship_pet_settings("elite_dangerous_64")["frequency"], "moderate")
        self.gm.set_ship_pet_settings("elite_dangerous_64", frequency="chatty")
        self.assertEqual(self.gm.get_ship_pet_settings("elite_dangerous_64")["frequency"], "lively")

        # 3. Shared breathing-room cooldown blocks Crew while active, then clears
        base_mono = 1000.0
        self.gm.record_ambient_chatter_activity("elite_dangerous_64", source="ambient_radio", now_mono=base_mono)
        rem = self.gm.get_ambient_chatter_cooldown_remaining("elite_dangerous_64", now_mono=base_mono + 20.0)
        self.assertAlmostEqual(rem, 55.0, places=2)
        self.assertEqual(
            self.gm.get_ambient_chatter_cooldown_remaining(
                "elite_dangerous_64", exclude_source="ambient_radio", now_mono=base_mono + 20.0
            ),
            0.0,
        )
        self.assertEqual(
            self.gm.get_ambient_chatter_cooldown_remaining("elite_dangerous_64", now_mono=base_mono + 80.0),
            0.0,
        )

        # Crew _can_chitchat_now honors shared breathing room
        self.gm.set_chitchat_settings("elite_dangerous_64", frequency="occasional")
        self.gm.game_mode_enabled = True
        fake_eng = MagicMock()
        fake_eng.is_running = True
        fake_eng.is_speaking = False
        fake_eng._is_speaking = False
        fake_eng.is_user_speaking = False
        fake_eng._user_speaking = False
        cc = CompanionChitChatManager(self.gm, engine=fake_eng)
        try:
            with patch("core.game_triggers._is_game_process_actively_running", return_value=True):
                self.gm.record_ambient_chatter_activity("elite_dangerous_64", source="ambient_radio")
                self.assertFalse(cc._can_chitchat_now("elite_dangerous_64", cc._get_settings("elite_dangerous_64")))
                self.gm.record_ambient_chatter_activity(
                    "elite_dangerous_64", source="ambient_radio", now_mono=time.monotonic() - 120.0
                )
                self.assertTrue(cc._can_chitchat_now("elite_dangerous_64", cc._get_settings("elite_dangerous_64")))
        finally:
            cc.stop()

    def test_ambient_radio_transitions_reset_timer_and_loop_defers(self):
        from unittest.mock import MagicMock, patch
        self.gm.set_ambient_radio_settings(
            "elite_dangerous_64",
            frequency="moderate",
            station_enabled=True,
            npc_enabled=True,
            carrier_enabled=True,
        )
        self.gm.game_mode_enabled = True
        self.gm.is_game_running = MagicMock(return_value=True)
        tts = TTSManager(engine=None, playback_callback=lambda chunk, sr: None)
        ar = _ambient_mod.AmbientRadioEngine(
            self.gm,
            tts,
            llm_generator=lambda p, m: "Cleared to dock, Commander.",
            tts_synthesizer=lambda t, v, a, p: b"\x00\x00" * 100,
        )
        try:
            # Station transition resets _next_timer_at forward into [180, 420]
            ar._next_timer_at["elite_dangerous_64"] = time.time() - 10.0
            before = time.time()
            ar.trigger_station_transition_callout(
                "elite_dangerous_64",
                "docked",
                {"station_name": "Jameson Memorial", "station_type": "Orbis", "star_system": "Shinrarta Dezhra"},
                dispatch_async=False,
            )
            self.assertGreaterEqual(ar._next_timer_at["elite_dangerous_64"] - before, 175.0)
            self.assertLessEqual(ar._next_timer_at["elite_dangerous_64"] - before, 425.0)

            # Carrier departure resets _next_timer_at forward
            ar._next_timer_at["elite_dangerous_64"] = time.time() - 10.0
            before = time.time()
            ar.trigger_carrier_departure("elite_dangerous_64", "fleet_carrier", "TEST CARRIER (AAA-111)", dispatch_async=False)
            self.assertGreaterEqual(ar._next_timer_at["elite_dangerous_64"] - before, 175.0)

            # Carrier welcome resets _next_timer_at forward
            ar._next_timer_at["elite_dangerous_64"] = time.time() - 10.0
            before = time.time()
            ar.trigger_carrier_welcome("elite_dangerous_64", "fleet_carrier", "TEST CARRIER (AAA-111)", dispatch_async=False)
            self.assertGreaterEqual(ar._next_timer_at["elite_dangerous_64"] - before, 175.0)

            # Timer loop defers when shared breathing room is active
            ar._next_timer_at["elite_dangerous_64"] = time.time() - 5.0
            self.gm.record_ambient_chatter_activity("elite_dangerous_64", source="crew")
            ar.trigger_ambient_tick = MagicMock()
            real_sleep = time.sleep
            calls = {"n": 0}

            def _once_sleep(_secs):
                calls["n"] += 1
                if calls["n"] >= 2:
                    ar._running = False

            with patch.object(_ambient_mod.time, "sleep", side_effect=_once_sleep):
                ar._running = True
                ar._timer_loop()
            ar.trigger_ambient_tick.assert_not_called()
            self.assertGreater(ar._next_timer_at["elite_dangerous_64"], time.time() + 50.0)
            _ = real_sleep
        finally:
            ar.stop()
            tts.stop()


    def test_tts_manager_ducks_and_restores_for_ambient_radio_and_ship_pets(self):
        from unittest.mock import MagicMock
        from core.tts_manager import AmbientAudioItem, PRIORITY_AMBIENT

        duck_svc = MagicMock()
        duck_svc.duck_for_holder.return_value = True

        fake_eng = _FakeEngine()
        fake_eng.audio_ducking_service = duck_svc
        fake_eng._companion_server = None

        tts = TTSManager(engine=fake_eng, post_speech_delay_sec=0.0)
        try:
            pcm = b"\x01\x02" * 200

            # 1. NPC ambient radio item ducks and restores
            npc_item = AmbientAudioItem(
                text="Inbound to Iain Wrightson Folly.",
                pcm_bytes=pcm,
                priority=PRIORITY_AMBIENT,
                apply_bandpass=False,
                sender="Trader ALP-12",
                channel="npc",
            )
            self.assertTrue(tts.play_item_blocking(npc_item, realtime_pacing=False))
            duck_svc.duck_for_holder.assert_called_once_with("ambient")
            duck_svc.unduck_for_holder.assert_called_once_with("ambient", wait_delay=True)

            # 2. Ship pet SFX item ducks and restores
            duck_svc.reset_mock()
            duck_svc.duck_for_holder.return_value = True
            pet_item = AmbientAudioItem(
                text="",
                pcm_bytes=pcm,
                priority=PRIORITY_AMBIENT,
                apply_bandpass=False,
                sender="Oliver",
                channel="pet_sfx",
                is_sfx=True,
            )
            self.assertTrue(tts.play_item_blocking(pet_item, realtime_pacing=False))
            duck_svc.duck_for_holder.assert_called_once_with("ambient")
            duck_svc.unduck_for_holder.assert_called_once_with("ambient", wait_delay=True)

            # 3. Companion Phone TTS active skips desktop ducking
            duck_svc.reset_mock()
            phone_srv = MagicMock()
            phone_srv.has_active_phone_tts.return_value = True
            fake_eng._companion_server = phone_srv
            self.assertTrue(tts.play_item_blocking(npc_item, realtime_pacing=False))
            duck_svc.duck_for_holder.assert_not_called()
            duck_svc.unduck_for_holder.assert_not_called()
        finally:
            tts.stop()

    def test_npc_chatter_randomizes_and_rotates_system_facilities(self):
        from unittest.mock import patch

        col_facilities = [
            "JZW-L7N",
            "W7N-49W",
            "Maire Works",
            "Stronghold Carrier",
            "Iain Wrightson Folly",
            "X4Z-L3M",
            "Owen Arms Site",
            "Grover Excavation Platform",
            "Williams Mineralogic Enterprise",
            "Simon Hospitality District",
            "EMERALD QUEEN X8F-L1Z",
            "VGAS QUEEN OF THE VOID JZW-L7N",
        ]
        named_set = {
            "Maire Works",
            "Stronghold Carrier",
            "Iain Wrightson Folly",
            "Owen Arms Site",
            "Grover Excavation Platform",
            "Williams Mineralogic Enterprise",
            "Simon Hospitality District",
            "EMERALD QUEEN X8F-L1Z",
            "VGAS QUEEN OF THE VOID JZW-L7N",
        }

        # 1. Repeated random draws cover multiple stations/settlements instead of fixating on Maire Works
        picked_featured = set()
        recent = []
        for _ in range(len(named_set)):
            feat, listed = AmbientRadioEngine._select_randomized_facilities(
                col_facilities,
                recent_facilities=recent,
            )
            self.assertIn(feat, named_set)
            self.assertEqual(listed[0], feat)
            self.assertNotIn(feat, picked_featured)
            picked_featured.add(feat)
            recent.append(feat)
        self.assertEqual(picked_featured, named_set)

        # 2. When all named facilities are already in recent history, never repeats the single most recent back-to-back
        for _ in range(15):
            feat_next, _ = AmbientRadioEngine._select_randomized_facilities(
                col_facilities,
                recent_facilities=recent,
            )
            self.assertNotEqual(feat_next, recent[-1])

        # 3. Named stations/settlements are prioritized over >15 bare XXX-YYY carrier callsigns
        crowded = [f"C{i:02d}-X{i:02d}" for i in range(20)] + [
            "Maire Works",
            "Iain Wrightson Folly",
            "Owen Arms Site",
        ]
        feat_crowded, listed_crowded = AmbientRadioEngine._select_randomized_facilities(crowded, max_listed=15)
        self.assertIn(feat_crowded, {"Maire Works", "Iain Wrightson Folly", "Owen Arms Site"})
        self.assertEqual(len(listed_crowded), 15)
        for nm in ("Maire Works", "Iain Wrightson Folly", "Owen Arms Site"):
            self.assertIn(nm, listed_crowded)

        # 4. Prompts reference the featured facility for both NPC chatter and pop-culture cameos
        p_npc = AmbientRadioEngine.build_npc_chatter_prompt(
            {"pilot_name": "Miner ALP-21", "ship_type": "Type-9 Heavy"},
            {
                "star_system": "Col 285 Sector ZK-O d6-149",
                "known_facilities": col_facilities,
                "featured_facility": "Owen Arms Site",
                "prompt_facilities": ["Owen Arms Site", "Iain Wrightson Folly", "Maire Works"],
            },
        )
        self.assertIn("reference 'Owen Arms Site'", p_npc)
        self.assertIn("Owen Arms Site, Iain Wrightson Folly, Maire Works", p_npc)

        p_cameo = AmbientRadioEngine.build_pop_culture_cameo_prompt(
            {
                "star_system": "Col 285 Sector ZK-O d6-149",
                "known_facilities": col_facilities,
                "featured_facility": "Grover Excavation Platform",
                "prompt_facilities": ["Grover Excavation Platform", "Iain Wrightson Folly", "Maire Works"],
            }
        )
        self.assertIn("reference 'Grover Excavation Platform'", p_cameo)

        # 5. trigger_ambient_tick records mentioned facilities into _recent_npc_facilities and FSDJump clears it
        fake_eng = _FakeEngine()
        tts = TTSManager(engine=fake_eng)
        self.gm.set_ambient_radio_settings(
            "elite_dangerous_64",
            frequency="moderate",
            station_enabled=True,
            npc_enabled=True,
            carrier_enabled=True,
            bandpass_filter=False,
        )
        captured_prompts = []

        def _fake_llm(prompt, max_tokens):
            captured_prompts.append(prompt)
            if len(captured_prompts) == 1:
                return "Inbound to Maire Works with a hold full of platinum."
            return "Approaching Owen Arms Site on vector two-seven."

        radio = AmbientRadioEngine(
            self.gm,
            engine=fake_eng,
            tts_manager=tts,
            llm_generator=_fake_llm,
            tts_synthesizer=lambda t, v, a, p: b"\x01\x02" * 100,
            start_loop=False,
        )
        tts.enqueue_ambient = lambda *a, **kw: True
        try:
            radio._pop_culture_cameo_prob = 0.0
            radio.handle_telemetry_event(
                "elite_dangerous_64",
                "Location",
                {"event": "Location", "StarSystem": "Col 285 Sector ZK-O d6-149", "Docked": False},
                dispatch_async=False,
            )
            with patch.object(radio, "_get_established_system_facilities", return_value=list(col_facilities)), \
                 patch.object(radio, "_get_established_system_bodies", return_value={"bodies": [], "has_intel": False}):
                res1 = radio.trigger_ambient_tick("elite_dangerous_64", dispatch_async=False)
                self.assertEqual(res1["action"], "npc_chatter")
                self.assertIn("Maire Works", list(radio._recent_npc_facilities))

                res2 = radio.trigger_ambient_tick("elite_dangerous_64", dispatch_async=False)
                self.assertEqual(res2["action"], "npc_chatter")
                self.assertNotIn("reference 'Maire Works'", captured_prompts[1])
                self.assertIn("Owen Arms Site", list(radio._recent_npc_facilities))

            radio.handle_telemetry_event(
                "elite_dangerous_64",
                "FSDJump",
                {"event": "FSDJump", "StarSystem": "Sol"},
                dispatch_async=False,
            )
            self.assertEqual(list(radio._recent_npc_facilities), [])
        finally:
            radio.stop()
            tts.stop()


if __name__ == "__main__":
    unittest.main()
