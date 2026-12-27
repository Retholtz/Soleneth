"""
Unit tests for Elite Dangerous BGS, Conflict, Community Goal, Powerplay 2.0,
Supercruise Facility Distress Broadcasts, and Two-Way Comms Exchanges.
"""

from __future__ import annotations

import json
import os
import random
import tempfile
import unittest
from unittest.mock import patch

import numpy as np

from core.game_extensions import load_bundled_submodule
from core.game_manager import GameManager
from core.tts_manager import TTSManager

_bgs_chatter = load_bundled_submodule("elite_dangerous", "bgs_chatter")
_bgs_pp = load_bundled_submodule("elite_dangerous", "bgs_powerplay")
_ambient_mod = load_bundled_submodule("elite_dangerous", "ambient_radio")
_intel_mod = load_bundled_submodule("elite_dangerous", "system_intel")

AmbientRadioEngine = _ambient_mod.AmbientRadioEngine
BgsPowerplayTracker = _bgs_pp.BgsPowerplayTracker


def _make_pcm(duration_sec: float = 0.08, sample_rate: int = 24000) -> bytes:
    n = int(sample_rate * duration_sec)
    t = np.arange(n, dtype=np.float32) / float(sample_rate)
    sig = 0.35 * np.sin(2.0 * np.pi * 440.0 * t)
    return np.round(sig * 32767.0).astype(np.int16).tobytes()


class _FakeAudioBuffer:
    def __init__(self):
        self.chunks = []
        self.ptt_active = False
        self._is_in_speech = False
        self.is_speaking = False

    def clear_output_buffer(self):
        self.chunks.clear()

    def is_output_empty(self):
        return len(self.chunks) == 0


class _FakeEngine:
    def __init__(self):
        self.is_speaking = False
        self._is_speaking = False
        self.is_user_speaking = False
        self._user_speaking = False
        self._ptt_active = False
        self.audio = _FakeAudioBuffer()
        self.events = []

    def notify(self, event_name, payload):
        self.events.append((event_name, payload))

    def _emit_tts_pcm_chunk(self, chunk: bytes, sample_rate: int = 24000) -> bool:
        return False

    def _finish_tts_output(self):
        pass


class _CollidingVoiceSelector:
    """Always returns the same voice unless force_random/gender is passed."""

    def __init__(self):
        self.calls = 0

    def select_voice(self, sender_key, allegiance="", force_random=False, gender=None, preferred_accent=None):
        self.calls += 1
        if force_random or gender == "female":
            return ("Despina", "scottish")
        return ("Charon", "american")

    def pick_random_voice(self):
        return ("Sulafat", "british")


class TestBgsChatterLogic(unittest.TestCase):
    def test_community_goal_70_30_priority_split(self):
        signals = _bgs_chatter.extract_galactic_signals(
            "Sol",
            bgs_snapshot={
                "bgs": {
                    "star_system": "Sol",
                    "controlling_faction": "Mother Gaia",
                    "factions": [
                        {
                            "name": "Mother Gaia",
                            "influence_pct": 60.0,
                            "allegiance": "Federation",
                            "faction_state": "Famine",
                            "active_states": ["Famine"],
                            "is_controlling": True,
                        }
                    ],
                    "conflicts": [],
                },
                "community_goals": {
                    "goals": [
                        {
                            "cgid": "999",
                            "title": "Sol Relief Initiative",
                            "system": "Sol",
                            "station": "Abraham Lincoln",
                            "activity_type": "Trade",
                            "is_complete": False,
                            "time_remaining_sec": 86400,
                            "current_tier": "3",
                            "max_tier": "5",
                        }
                    ]
                },
            },
        )
        self.assertEqual(len(signals["community_goals"]), 1)
        rng = random.Random(42)
        n = 3000
        counts = {"cg": 0, "bgs": 0, "none": 0}
        for _ in range(n):
            res = _bgs_chatter.select_galactic_chatter_context(signals, rng=rng.random)
            if res is None:
                counts["none"] += 1
            elif res["kind"] == "community_goal":
                counts["cg"] += 1
            else:
                counts["bgs"] += 1
        cg_ratio = counts["cg"] / n
        self.assertAlmostEqual(cg_ratio, 0.70, delta=0.04)
        self.assertGreater(counts["bgs"], 300)
        self.assertGreater(counts["none"], 300)

    def test_multi_signal_50_30_20_weighting_and_renormalization(self):
        signals = _bgs_chatter.extract_galactic_signals(
            "Deciat",
            bgs_snapshot={
                "bgs": {
                    "star_system": "Deciat",
                    "controlling_faction": "Deciat Guild",
                    "factions": [
                        {
                            "name": "Deciat Guild",
                            "influence_pct": 50.0,
                            "allegiance": "Independent",
                            "faction_state": "Boom",
                            "active_states": ["Boom"],
                            "is_controlling": True,
                        }
                    ],
                    "conflicts": [
                        {
                            "war_type": "war",
                            "status": "active",
                            "faction1": {"name": "Alpha", "stake": "Farseer Inc", "won_days": 0},
                            "faction2": {"name": "Beta", "stake": "Garay Terminal", "won_days": 2},
                        }
                    ],
                },
                "system_powerplay": {
                    "star_system": "Deciat",
                    "controlling_power": "Felicia Winters",
                    "powers": ["Felicia Winters"],
                    "powerplay_state": "Fortified",
                    "reinforcement": 5000,
                    "undermining": 1200,
                    "stance": "Friendly",
                },
            },
        )
        # Call _pick_non_cg_signal without engagement roll to inspect pure 50/30/20 weights
        rng = random.Random(123)
        n = 4000
        counts = {"bgs_state": 0, "powerplay": 0, "conflict": 0}
        for _ in range(n):
            res = _bgs_chatter._pick_non_cg_signal(
                signals, preferred_faction="", rng=rng.random, apply_engagement_roll=False
            )
            counts[res["kind"]] += 1
        self.assertAlmostEqual(counts["bgs_state"] / n, 0.50, delta=0.04)
        self.assertAlmostEqual(counts["powerplay"] / n, 0.30, delta=0.04)
        self.assertAlmostEqual(counts["conflict"] / n, 0.20, delta=0.04)

    def test_single_signal_engagement_splits(self):
        cases = [
            ("war", "conflict", 0.60),
            ("election", "conflict", 0.40),
            ("Famine", "bgs_state", 0.60),
            ("Outbreak", "bgs_state", 0.60),
            ("Pirate Attack", "bgs_state", 0.60),
            ("Lockdown", "bgs_state", 0.60),
            ("Infrastructure Failure", "bgs_state", 0.60),
            ("Boom", "bgs_state", 0.40),
            ("Bust", "bgs_state", 0.40),
            ("Public Holiday", "bgs_state", 0.40),
            ("powerplay", "powerplay", 0.50),
        ]
        for label, kind, expected in cases:
            with self.subTest(state=label):
                snap = {"bgs": {"star_system": "TestSys", "factions": [], "conflicts": []}}
                if kind == "conflict":
                    snap["bgs"]["conflicts"] = [
                        {
                            "war_type": label,
                            "status": "active",
                            "faction1": {"name": "A", "stake": "Port A", "won_days": 1},
                            "faction2": {"name": "B", "stake": "Port B", "won_days": 0},
                        }
                    ]
                elif kind == "bgs_state":
                    snap["bgs"]["factions"] = [
                        {
                            "name": "Local Party",
                            "influence_pct": 45.0,
                            "faction_state": label,
                            "active_states": [label],
                            "is_controlling": True,
                        }
                    ]
                else:
                    snap["system_powerplay"] = {
                        "star_system": "TestSys",
                        "controlling_power": "Aisling Duval",
                        "powers": ["Aisling Duval"],
                        "powerplay_state": "Stronghold",
                    }
                sigs = _bgs_chatter.extract_galactic_signals("TestSys", bgs_snapshot=snap)
                rng = random.Random(77)
                n = 2500
                hits = sum(
                    1 for _ in range(n)
                    if _bgs_chatter.select_galactic_chatter_context(sigs, rng=rng.random) is not None
                )
                self.assertAlmostEqual(hits / n, expected, delta=0.04)

    def test_conflict_momentum_losing_winning_tied_pending_and_election(self):
        war = {
            "war_type": "war",
            "status": "active",
            "faction1": {"name": "Iron Vanguard", "stake": "Redoubt Base", "won_days": 0},
            "faction2": {"name": "Silver Hawks", "stake": "Hawk Orbital", "won_days": 3},
        }
        losing = _bgs_chatter.score_conflict_side(war, preferred_faction="Iron Vanguard")
        self.assertEqual(losing["momentum"], "losing_badly")
        self.assertEqual(losing["pace"], "brisk")
        self.assertIn("FRANTIC", losing["tone_guidance"])
        self.assertIn("Redoubt Base", losing["tone_guidance"])

        winning = _bgs_chatter.score_conflict_side(war, preferred_faction="Silver Hawks")
        self.assertEqual(winning["momentum"], "winning_decisively")
        self.assertEqual(winning["pace"], "relaxed")
        self.assertIn("gloating", winning["tone_guidance"].lower())
        self.assertIn("Redoubt Base", winning["tone_guidance"])

        tied_war = {
            "war_type": "civilwar",
            "status": "active",
            "faction1": {"name": "A", "stake": "", "won_days": 1},
            "faction2": {"name": "B", "stake": "", "won_days": 1},
        }
        self.assertEqual(_bgs_chatter.score_conflict_side(tied_war)["momentum"], "tied")

        pending_war = {**tied_war, "status": "pending"}
        self.assertEqual(_bgs_chatter.score_conflict_side(pending_war)["momentum"], "pending")

        election = {
            "war_type": "election",
            "status": "active",
            "faction1": {"name": "Civic Union", "stake": "Civic Hub", "won_days": 0},
            "faction2": {"name": "Guild Party", "stake": "Guild Dock", "won_days": 2},
        }
        el_losing = _bgs_chatter.score_conflict_side(election, preferred_faction="Civic Union")
        self.assertTrue(el_losing["is_election"])
        self.assertIn("election", el_losing["tone_guidance"].lower())
        self.assertIn("couriers", el_losing["tone_guidance"].lower())

    def test_minor_faction_famine_attribution_distinct_from_controlling_boom(self):
        signals = _bgs_chatter.extract_galactic_signals(
            "Achenar",
            bgs_snapshot={
                "bgs": {
                    "star_system": "Achenar",
                    "controlling_faction": "Imperial Society",
                    "factions": [
                        {
                            "name": "Imperial Society",
                            "influence_pct": 68.0,
                            "faction_state": "Boom",
                            "active_states": ["Boom"],
                            "is_controlling": True,
                        },
                        {
                            "name": "Outrim Co-op",
                            "influence_pct": 4.2,
                            "faction_state": "Famine",
                            "active_states": ["Famine"],
                            "is_controlling": False,
                        },
                    ],
                    "conflicts": [],
                }
            },
        )
        minor_entry = next(e for e in signals["bgs_states"] if e["faction_name"] == "Outrim Co-op")
        clause = _bgs_chatter._build_bgs_state_directive(minor_entry, "Achenar")
        self.assertIn("minor faction 'Outrim Co-op'", clause)
        self.assertIn("NOT the entire Achenar", clause)
        self.assertIn("FAMINE", clause)
        self.assertIn("starving", clause.lower())

    def test_distress_facility_picker_rules(self):
        facs = [
            {"name": "Carrier X1Y-2Z3", "type": "FleetCarrier", "is_settlement": False, "is_carrier": True},
            {"name": "Main Orbital", "type": "Coriolis Starport", "is_settlement": False, "is_carrier": False},
            {"name": "Dustbowl Farm", "type": "Planetary Settlement", "is_settlement": True, "is_carrier": False},
            {"name": "Contested Dock", "type": "Orbis Starport", "is_settlement": False, "is_carrier": False},
        ]
        # Famine prefers settlement and never picks fleet carrier
        famine_ctx = {"kind": "bgs_state", "category": "humanitarian_crisis", "state_key": "famine"}
        picked = _bgs_chatter.pick_distress_facility(facs, famine_ctx, rng=lambda: 0.0)
        self.assertEqual(picked["name"], "Dustbowl Farm")

        # Compromised settlement excluded -> falls back to non-carrier orbital station
        picked_fb = _bgs_chatter.pick_distress_facility(
            facs, famine_ctx, compromised_station_name="Dustbowl Farm", rng=lambda: 0.0
        )
        self.assertEqual(picked_fb["name"], "Main Orbital")

        # War prefers exact contested stake facility
        war_ctx = {
            "kind": "conflict",
            "category": "conflict_war",
            "conflict_detail": {"own_stake": "Contested Dock", "rival_stake": "Main Orbital"},
        }
        picked_war = _bgs_chatter.pick_distress_facility(facs, war_ctx, rng=lambda: 0.0)
        self.assertEqual(picked_war["name"], "Contested Dock")

    def test_parse_comms_exchange_strict_json(self):
        self.assertIsNone(_bgs_chatter.parse_comms_exchange_response("Plain text radio line."))
        self.assertIsNone(_bgs_chatter.parse_comms_exchange_response('{"line_1": "Only one."}'))
        ok = _bgs_chatter.parse_comms_exchange_response(
            '```json\n{"line_1": "Mayday, shields down!", "line_2": "Hold on, inbound now."}\n```'
        )
        self.assertEqual(ok, ("Mayday, shields down!", "Hold on, inbound now."))


class TestAmbientRadioBgsIntegration(unittest.TestCase):
    def setUp(self):
        self._tmp_dir = tempfile.TemporaryDirectory()
        self._games_dir = os.path.join(self._tmp_dir.name, "games")
        os.makedirs(self._games_dir, exist_ok=True)
        with open(os.path.join(self._games_dir, "elite_dangerous_64.json"), "w", encoding="utf-8") as fh:
            json.dump(
                {
                    "display_name": "Elite Dangerous",
                    "module_id": "elite_dangerous",
                    "process_name": "EliteDangerous64.exe",
                    "ambient_radio": {
                        "frequency": "lively",
                        "station_enabled": True,
                        "npc_enabled": True,
                        "carrier_enabled": True,
                        "bandpass_filter": True,
                    },
                },
                fh,
            )
        self.gm = GameManager(profiles_path=None, games_dir=self._games_dir)
        self.gm.data["active_profile"] = "elite_dangerous_64"
        self.gm._get_module_local_profile_cfg = lambda *a, **kw: None
        self.fake_eng = _FakeEngine()
        self.tts_mgr = TTSManager(engine=self.fake_eng, max_ambient_queue=3, post_speech_delay_sec=0.05)
        self.bgs = BgsPowerplayTracker()

    def tearDown(self):
        self._tmp_dir.cleanup()

    def _seed_system_famine(self, radio: AmbientRadioEngine):
        ev = {
            "event": "FSDJump",
            "StarSystem": "Lave",
            "SystemAllegiance": "Independent",
            "SystemEconomy_Localised": "Agriculture",
            "SystemSecurity_Localised": "Medium",
            "SystemFaction": {"Name": "Lave Farmers"},
            "Factions": [
                {
                    "Name": "Lave Farmers",
                    "Allegiance": "Independent",
                    "Influence": 0.62,
                    "FactionState": "Famine",
                    "ActiveStates": [{"State": "Famine"}],
                }
            ],
        }
        self.bgs.handle_journal_event("FSDJump", ev)
        radio.handle_telemetry_event("elite_dangerous_64", "FSDJump", ev)

    def test_supercruise_famine_settlement_distress_broadcast(self):
        captured = {}

        def fake_llm(prompt, max_tokens):
            captured["prompt"] = prompt
            return "Open channel from Harvest Outpost — food stores are empty, please haul grain!"

        radio = AmbientRadioEngine(
            game_manager=self.gm,
            engine=self.fake_eng,
            tts_manager=self.tts_mgr,
            llm_generator=fake_llm,
            tts_synthesizer=lambda *a, **kw: _make_pcm(),
            start_loop=False,
            bgs_tracker=self.bgs,
        )
        self._seed_system_famine(radio)

        fake_intel = {
            "stations": [
                {"name": "Lave Station", "type": "Coriolis Starport", "is_settlement": False},
                {"name": "Harvest Outpost", "type": "Planetary Settlement", "is_settlement": True},
                {"name": "FC-TEST", "type": "FleetCarrier", "is_settlement": False},
            ]
        }
        with patch.object(_intel_mod.EDSystemIntelManager, "get_cached_system_intel", return_value=fake_intel):
            with patch.object(radio, "_comms_exchange_prob", 0.0):
                with patch.object(_ambient_mod.random, "random", return_value=0.01):
                    with patch.object(_bgs_chatter.random, "random", return_value=0.01):
                        res = radio.trigger_ambient_tick("elite_dangerous_64", dispatch_async=False)

        self.assertIsNotNone(res)
        self.assertTrue(res.get("facility_distress"))
        self.assertEqual(res["channel"], "settlement")
        self.assertEqual(res["speaker_label"], "Settlement - Harvest Outpost")
        self.assertEqual(res["galactic_kind"], "bgs_state")
        self.assertEqual(res["galactic_category"], "humanitarian_crisis")
        self.assertIn("FAMINE", captured["prompt"])
        self.assertIn("Harvest Outpost", captured["prompt"])
        self.assertTrue(res["queued"])

    def test_orbital_distress_sanitizes_surface_weather_and_mail_slot(self):
        radio = AmbientRadioEngine(
            game_manager=self.gm,
            engine=self.fake_eng,
            tts_manager=self.tts_mgr,
            llm_generator=lambda p, m: "Heavy surface winds at the mail slot! Raiders are attacking!",
            tts_synthesizer=lambda *a, **kw: _make_pcm(),
            start_loop=False,
            bgs_tracker=self.bgs,
        )
        ev = {
            "event": "FSDJump",
            "StarSystem": "Shinrarta",
            "SystemAllegiance": "Independent",
            "SystemFaction": {"Name": "Local Guard"},
            "Factions": [
                {
                    "Name": "Local Guard",
                    "Influence": 0.7,
                    "FactionState": "PirateAttack",
                    "ActiveStates": [{"State": "PirateAttack"}],
                }
            ],
        }
        self.bgs.handle_journal_event("FSDJump", ev)
        radio.handle_telemetry_event("elite_dangerous_64", "FSDJump", ev)

        fake_intel = {
            "stations": [
                {"name": "High Outpost", "type": "Outpost", "is_settlement": False},
            ]
        }
        with patch.object(_intel_mod.EDSystemIntelManager, "get_cached_system_intel", return_value=fake_intel):
            radio._comms_exchange_prob = 0.0
            with patch.object(_ambient_mod.random, "random", return_value=0.01):
                with patch.object(_bgs_chatter.random, "random", return_value=0.01):
                    res = radio.trigger_ambient_tick("elite_dangerous_64", dispatch_async=False)

        self.assertTrue(res.get("facility_distress"))
        self.assertNotIn("surface winds", res["line"].lower())
        self.assertNotIn("mail slot", res["line"].lower())

    def test_real_traffic_buffer_vessel_locks_to_its_war_faction_momentum(self):
        captured = {}
        radio = AmbientRadioEngine(
            game_manager=self.gm,
            engine=self.fake_eng,
            tts_manager=self.tts_mgr,
            llm_generator=lambda p, m: (captured.setdefault("prompt", p), "Backup needed now!")[1],
            tts_synthesizer=lambda *a, **kw: _make_pcm(),
            start_loop=False,
            bgs_tracker=self.bgs,
        )
        ev = {
            "event": "FSDJump",
            "StarSystem": "Warzone",
            "SystemAllegiance": "Federation",
            "Conflicts": [
                {
                    "WarType": "war",
                    "Status": "active",
                    "Faction1": {"Name": "Underdogs", "Stake": "Alpha Keep", "WonDays": 0},
                    "Faction2": {"Name": "Overlords", "Stake": "Omega Hub", "WonDays": 3},
                }
            ],
        }
        self.bgs.handle_journal_event("FSDJump", ev)
        radio.handle_telemetry_event("elite_dangerous_64", "FSDJump", ev)
        radio.traffic_buffer.record_ship_targeted(
            {
                "PilotName_Localised": "Sgt. Miller",
                "Ship_Localised": "Vulture",
                "Faction": "Underdogs",
                "LegalStatus": "Clean",
                "TargetLocked": True,
            },
            star_system="Warzone",
        )
        radio._comms_exchange_prob = 0.0
        with patch.object(_ambient_mod.random, "random", return_value=0.99):
            with patch.object(_bgs_chatter.random, "random", return_value=0.01):
                res = radio.trigger_ambient_tick("elite_dangerous_64", dispatch_async=False)

        self.assertEqual(res["galactic_kind"], "conflict")
        self.assertIn("Underdogs", captured["prompt"])
        self.assertIn("FRANTIC", captured["prompt"])
        self.assertIn("Alpha Keep", captured["prompt"])

    def test_two_way_comms_exchange_distinct_voices_and_queue_order(self):
        self.tts_mgr.voice_selector = _CollidingVoiceSelector()
        enqueued_items = []
        orig_enqueue = self.tts_mgr.enqueue_ambient

        def spy_enqueue(pcm, **kwargs):
            enqueued_items.append(kwargs)
            return orig_enqueue(pcm, start_worker=False, **kwargs)

        self.tts_mgr.enqueue_ambient = spy_enqueue

        radio = AmbientRadioEngine(
            game_manager=self.gm,
            engine=self.fake_eng,
            tts_manager=self.tts_mgr,
            llm_generator=lambda p, m: json.dumps({
                "line_1": "This is Alpha flight, we need backup in the zone!",
                "line_2": "Copy that, dropping in on your beacon now!",
            }),
            tts_synthesizer=lambda *a, **kw: _make_pcm(),
            start_loop=False,
            bgs_tracker=self.bgs,
        )
        self._seed_system_famine(radio)
        radio._comms_exchange_prob = 1.0
        radio._comms_exchange_cooldown_sec = 420.0

        with patch.object(_ambient_mod.random, "random", return_value=0.01):
            with patch.object(_bgs_chatter.random, "random", return_value=0.01):
                res = radio.trigger_ambient_tick("elite_dangerous_64", dispatch_async=False)

        self.assertEqual(res["action"], "npc_comms_exchange")
        self.assertTrue(res["queued"])
        self.assertEqual(len(res["turns"]), 2)
        self.assertNotEqual(res["turns"][0]["voice"], res["turns"][1]["voice"])
        self.assertEqual(len(enqueued_items), 2)
        self.assertTrue(enqueued_items[0]["apply_bandpass"])
        self.assertTrue(enqueued_items[1]["apply_bandpass"])
        self.assertIn("backup", enqueued_items[0]["text"])
        self.assertIn("beacon", enqueued_items[1]["text"])

        # Cooldown prevents immediate second exchange
        with patch.object(_ambient_mod.random, "random", return_value=0.01):
            with patch.object(_bgs_chatter.random, "random", return_value=0.01):
                res2 = radio.trigger_ambient_tick("elite_dangerous_64", dispatch_async=False)
        self.assertEqual(res2["action"], "npc_chatter")

    def test_comms_exchange_falls_back_cleanly_for_plain_text_llm(self):
        radio = AmbientRadioEngine(
            game_manager=self.gm,
            engine=self.fake_eng,
            tts_manager=self.tts_mgr,
            llm_generator=lambda p, m: "Routine cargo check passing the beacon.",
            tts_synthesizer=lambda *a, **kw: _make_pcm(),
            start_loop=False,
            bgs_tracker=self.bgs,
        )
        self._seed_system_famine(radio)
        radio._comms_exchange_prob = 1.0
        with patch.object(_ambient_mod.random, "random", return_value=0.99):
            res = radio.trigger_ambient_tick("elite_dangerous_64", dispatch_async=False)
        self.assertEqual(res["action"], "npc_chatter")
        self.assertTrue(res["queued"])
        self.assertIn("Routine cargo check", res["line"])

    def test_comms_exchange_degrades_when_turn_2_leaks_commander_name(self):
        radio = AmbientRadioEngine(
            game_manager=self.gm,
            engine=self.fake_eng,
            tts_manager=self.tts_mgr,
            llm_generator=lambda p, m: json.dumps({
                "line_1": "Requesting escort through the lane.",
                "line_2": "Roger that, Commander Maverick is right behind us.",
            }),
            tts_synthesizer=lambda *a, **kw: _make_pcm(),
            start_loop=False,
            bgs_tracker=self.bgs,
        )
        self._seed_system_famine(radio)
        radio._get_ctx("elite_dangerous_64")["commander_name"] = "Maverick"
        radio._comms_exchange_prob = 1.0
        with patch.object(_ambient_mod.random, "random", return_value=0.01):
            with patch.object(_bgs_chatter.random, "random", return_value=0.01):
                res = radio.trigger_ambient_tick("elite_dangerous_64", dispatch_async=False)
        self.assertEqual(res["action"], "npc_chatter")
        self.assertIn("Requesting escort", res["line"])
        self.assertNotIn("Maverick", res["line"])

    def test_docked_station_chatter_injects_bgs_directive_preserving_pad_guard(self):
        captured = {}
        radio = AmbientRadioEngine(
            game_manager=self.gm,
            engine=self.fake_eng,
            tts_manager=self.tts_mgr,
            llm_generator=lambda p, m: (captured.setdefault("prompt", p), "Stand by on pad 2, relief incoming.")[1],
            tts_synthesizer=lambda *a, **kw: _make_pcm(),
            start_loop=False,
            bgs_tracker=self.bgs,
        )
        ev = {
            "event": "Location",
            "StarSystem": "Lave",
            "Docked": True,
            "StationName": "Lave Station",
            "StationType": "Coriolis",
            "StationFaction": {"Name": "Lave Farmers"},
            "SystemAllegiance": "Independent",
            "Factions": [
                {
                    "Name": "Lave Farmers",
                    "Influence": 0.62,
                    "FactionState": "Famine",
                    "ActiveStates": [{"State": "Famine"}],
                }
            ],
        }
        self.bgs.handle_journal_event("Location", ev)
        radio.handle_telemetry_event("elite_dangerous_64", "Location", ev)
        with patch.object(_bgs_chatter.random, "random", return_value=0.01):
            res = radio.trigger_ambient_tick("elite_dangerous_64", dispatch_async=False)

        self.assertEqual(res["action"], "station_chatter")
        self.assertEqual(res["galactic_kind"], "bgs_state")
        self.assertIn("FAMINE", captured["prompt"])
        self.assertIn("Valid landing pads at this facility are Pads 1-45", captured["prompt"])


if __name__ == "__main__":
    unittest.main()
