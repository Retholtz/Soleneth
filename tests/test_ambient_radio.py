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
    PRIORITY_AMBIENT,
    AllegianceVoiceSelector,
    TTSManager,
    apply_radio_bandpass_filter,
)

_ambient_mod = load_bundled_submodule("elite_dangerous", "ambient_radio")
AmbientRadioEngine = _ambient_mod.AmbientRadioEngine
LocalTrafficBuffer = _ambient_mod.LocalTrafficBuffer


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

    def test_higher_priority_speech_preempts_and_clears_ambient_playback(self):
        fake_eng = _FakeEngine()
        tts_mgr = TTSManager(engine=fake_eng, max_ambient_queue=3)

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

        # Simulate Co-Pilot speech / PTT preemption
        fake_eng.is_speaking = True
        was_preempted = tts_mgr.preempt_ambient("copilot_speech")
        t.join(timeout=1.5)

        self.assertTrue(was_preempted)
        self.assertFalse(tts_mgr.is_ambient_playing())
        self.assertEqual(tts_mgr.queued_ambient_count(), 0)
        self.assertEqual(completed_flag, [False])
        self.assertGreaterEqual(fake_eng.audio.cleared, 1)
        self.assertGreaterEqual(fake_eng.audio_player.barge_ins, 1)

        # While higher-priority speech is active, new ambient audio must be rejected
        self.assertFalse(tts_mgr.enqueue_ambient(long_pcm, apply_bandpass=False, priority=PRIORITY_AMBIENT))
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


if __name__ == "__main__":
    unittest.main()
