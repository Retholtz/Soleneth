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
        repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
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
        self.assertIn("expendable utility supplies", limpets["carrier_context_line"])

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
        self.assertIn("Limpet x12", prompt_limpets)
        self.assertIn("do NOT act eager", prompt_limpets)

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


if __name__ == "__main__":
    unittest.main()
