"""
Tests for Elite Dangerous SQLite Journal Indexer (`journal_indexer.py`),
transient token-burst context injection, `query_commander_history` LLM tool,
and `get_commander_history_stats` bridge action.
"""

import json
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import MagicMock

from core.game_extensions import load_bundled_submodule
from tools.dispatcher import ToolDispatcher

_indexer_mod = load_bundled_submodule("elite_dangerous", "journal_indexer")
_ext_mod = load_bundled_submodule("elite_dangerous", "extension")

JournalIndexer = _indexer_mod.JournalIndexer
EliteDangerousExtension = _ext_mod.EliteDangerousExtension


def _write_jsonl(path: Path, events: list) -> None:
    with open(path, "w", encoding="utf-8") as f:
        for ev in events:
            f.write(json.dumps(ev) + "\n")


def _append_jsonl(path: Path, events: list) -> None:
    with open(path, "a", encoding="utf-8") as f:
        for ev in events:
            f.write(json.dumps(ev) + "\n")


class TestEDJournalIndexer(unittest.TestCase):
    def test_incremental_indexing_and_no_double_counting(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            jdir = tmp / "journals"
            jdir.mkdir()
            db_path = str(tmp / "history.db")

            log1 = jdir / "Journal.2026-12-01T100000.01.log"
            _write_jsonl(
                log1,
                [
                    {
                        "timestamp": "2026-12-01T10:00:00Z",
                        "event": "LoadGame",
                        "ShipID": 7,
                        "Ship": "krait_mkii",
                        "Ship_Localised": "Krait Mk II",
                        "ShipName": "Shadowslayer",
                        "ShipIdent": "SLY-07",
                    },
                    {"timestamp": "2026-12-01T10:00:05Z", "event": "Music", "MusicTrack": "MainMenu"},
                    {"timestamp": "2026-12-01T10:01:00Z", "event": "Location", "StarSystem": "Sol"},
                    {
                        "timestamp": "2026-12-01T10:02:00Z",
                        "event": "FSDJump",
                        "StarSystem": "Shinrarta Dezhra",
                        "JumpDist": 42.5,
                        "SystemAllegiance": "Independent",
                        "SystemEconomy_Localised": "High Tech",
                    },
                    {
                        "timestamp": "2026-12-01T10:03:00Z",
                        "event": "Docked",
                        "StationName": "Jameson Memorial",
                        "StarSystem": "Shinrarta Dezhra",
                        "StationType": "Orbis",
                    },
                    {
                        "timestamp": "2026-12-01T10:04:00Z",
                        "event": "FuelScoop",
                        "Scooped": 2.1,
                    },
                    {
                        "timestamp": "2026-12-01T10:05:00Z",
                        "event": "CarrierJump",
                        "StarSystem": "Ignored Undocked",
                        "Docked": False,
                    },
                ],
            )

            log2 = jdir / "Journal.2026-12-02T120000.01.log"
            _write_jsonl(
                log2,
                [
                    {
                        "timestamp": "2026-12-02T12:00:00Z",
                        "event": "Loadout",
                        "ShipID": 7,
                        "Ship": "krait_mkii",
                        "ShipName": "Shadowslayer",
                        "ShipIdent": "SLY-07",
                    },
                    {
                        "timestamp": "2026-12-02T12:01:00Z",
                        "event": "CarrierJump",
                        "StarSystem": "Colonia",
                        "JumpDist": 500.0,
                        "Docked": True,
                    },
                    {
                        "timestamp": "2026-12-02T12:02:00Z",
                        "event": "ShipTargetted",
                        "TargetLocked": True,
                        "PilotName": "$cmdr_decorate:#name=Alice;",
                        "PilotName_Localised": "CMDR Alice",
                        "Ship": "anaconda",
                    },
                    {
                        "timestamp": "2026-12-02T12:03:00Z",
                        "event": "ShipTargetted",
                        "TargetLocked": True,
                        "ScanStage": 0,
                        "PilotName": "$npc_name_decorate:#name=Dreadnought Dave;",
                        "PilotName_Localised": "Dreadnought Dave",
                        "Ship": "fer_de_lance",
                        "Faction": "Purple Gang",
                    },
                    {
                        "timestamp": "2026-12-02T12:03:05Z",
                        "event": "ShipTargetted",
                        "TargetLocked": True,
                        "ScanStage": 3,
                        "PilotName": "$npc_name_decorate:#name=Dreadnought Dave;",
                        "PilotName_Localised": "Dreadnought Dave",
                        "Ship": "fer_de_lance",
                        "Faction": "Purple Gang",
                    },
                    {
                        "timestamp": "2026-12-02T12:04:00Z",
                        "event": "Bounty",
                        "TotalReward": 250000,
                        "Target_Localised": "Fer-de-Lance",
                        "VictimFaction": "Purple Gang",
                    },
                    {
                        "timestamp": "2026-12-02T12:05:00Z",
                        "event": "ScanOrganic",
                        "ScanType": "Log",
                        "Genus_Localised": "Stratum",
                        "Species_Localised": "Stratum Tectonicas",
                    },
                    {
                        "timestamp": "2026-12-02T12:05:30Z",
                        "event": "ScanOrganic",
                        "ScanType": "Analyse",
                        "Genus_Localised": "Stratum",
                        "Species_Localised": "Stratum Tectonicas",
                    },
                    {
                        "timestamp": "2026-12-02T12:06:00Z",
                        "event": "MissionCompleted",
                        "Name": "Mission_Delivery",
                    },
                    {
                        "timestamp": "2026-12-02T12:06:30Z",
                        "event": "ReceiveText",
                        "Message": "Docking request granted.",
                    },
                ],
            )

            indexer = JournalIndexer(db_path=db_path, journal_dir=str(jdir))
            try:
                res1 = indexer.catch_up()
                self.assertEqual(res1["files_scanned"], 2)

                stats = indexer.get_stats()
                self.assertTrue(stats["success"])
                self.assertEqual(stats["unique_systems"], 2)  # Shinrarta Dezhra + Colonia (not Ignored Undocked)
                self.assertEqual(stats["total_jumps"], 2)
                self.assertAlmostEqual(stats["total_distance_ly"], 542.5, places=2)
                self.assertEqual(stats["total_docks"], 1)
                self.assertEqual(stats["total_bounties"], 1)
                self.assertEqual(stats["total_bounty_credits"], 250000)
                self.assertEqual(stats["total_missions"], 1)
                self.assertEqual(stats["exobiology_species"], 1)

                # CMDR Alice must not be indexed in npcs; Dreadnought Dave must have 1 encounter (ScanStage 0->3 dedup) & 1 kill
                self.assertFalse(indexer.query_history("npc", "CMDR Alice")["found"])
                dave = indexer.query_history("npc", "Dreadnought Dave")
                self.assertTrue(dave["found"])
                self.assertEqual(dave["npc"]["encounters"], 1)
                self.assertEqual(dave["npc"]["kills"], 1)
                self.assertEqual(dave["npc"]["total_bounty"], 250000)

                # Re-running catch_up with no changes scans 0 files
                res2 = indexer.catch_up()
                self.assertEqual(res2["files_scanned"], 0)
                self.assertEqual(res2["events_indexed"], 0)

                # Append 2 new lines to log2 and verify incremental byte-offset read
                _append_jsonl(
                    log2,
                    [
                        {
                            "timestamp": "2026-12-02T12:10:00Z",
                            "event": "FSDJump",
                            "StarSystem": "Shinrarta Dezhra",
                            "JumpDist": 15.5,
                        },
                        {
                            "timestamp": "2026-12-02T12:11:00Z",
                            "event": "Docked",
                            "StationName": "Jameson Memorial",
                            "StarSystem": "Shinrarta Dezhra",
                            "StationType": "Orbis",
                        },
                    ],
                )
                res3 = indexer.catch_up()
                self.assertEqual(res3["files_scanned"], 1)
                self.assertEqual(res3["events_indexed"], 2)

                stats_after = indexer.get_stats()
                self.assertEqual(stats_after["total_jumps"], 3)
                self.assertEqual(stats_after["total_docks"], 2)
                self.assertAlmostEqual(stats_after["total_distance_ly"], 558.0, places=2)
                sh_sys = indexer.query_history("system", "Shinrarta Dezhra")
                self.assertEqual(sh_sys["system"]["visits"], 2)
            finally:
                indexer.stop()

    def test_live_event_processing_and_deduplication(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            jdir = tmp / "journals"
            jdir.mkdir()
            db_path = str(tmp / "history.db")

            # Seed one catch-up log up to 10:00:00Z
            log1 = jdir / "Journal.2026-12-05T100000.01.log"
            _write_jsonl(
                log1,
                [
                    {
                        "timestamp": "2026-12-05T09:59:00Z",
                        "event": "LoadGame",
                        "ShipID": 12,
                        "Ship": "anaconda",
                        "ShipName": "Horizon",
                        "ShipIdent": "HRZ-12",
                    },
                    {
                        "timestamp": "2026-12-05T10:00:00Z",
                        "event": "FSDJump",
                        "StarSystem": "Sol",
                        "JumpDist": 20.0,
                    },
                ],
            )

            indexer = JournalIndexer(db_path=db_path, journal_dir=str(jdir))
            try:
                indexer.catch_up()

                # Replaying an already caught-up event (ts <= watermark) must NOT double-count
                indexer.process_live_event(
                    "FSDJump",
                    {
                        "timestamp": "2026-12-05T10:00:00Z",
                        "event": "FSDJump",
                        "StarSystem": "Sol",
                        "JumpDist": 20.0,
                    },
                )
                self.assertEqual(indexer.query_history("system", "Sol")["system"]["visits"], 1)

                # New live events after watermark
                jump_ev = {
                    "timestamp": "2026-12-05T10:05:00Z",
                    "event": "FSDJump",
                    "StarSystem": "Achenar",
                    "JumpDist": 35.0,
                }
                dock_ev = {
                    "timestamp": "2026-12-05T10:06:00Z",
                    "event": "Docked",
                    "StationName": "Dawes Hub",
                    "StarSystem": "Achenar",
                    "StationType": "Coriolis",
                }
                tgt_ev = {
                    "timestamp": "2026-12-05T10:07:00Z",
                    "event": "ShipTargetted",
                    "TargetLocked": True,
                    "PilotName_Localised": "Blackbeard Bob",
                    "Ship": "python",
                    "Faction": "Achenar Syndicate",
                }
                bounty_ev = {
                    "timestamp": "2026-12-05T10:08:00Z",
                    "event": "Bounty",
                    "TotalReward": 120000,
                    "VictimFaction": "Achenar Syndicate",
                }

                indexer.process_live_event("FSDJump", jump_ev)
                indexer.process_live_event("Docked", dock_ev)
                indexer.process_live_event("ShipTargetted", tgt_ev)
                indexer.process_live_event("Bounty", bounty_ev)

                # Replay all four identical (timestamp, event) pairs -> no double-counting
                indexer.process_live_event("FSDJump", jump_ev)
                indexer.process_live_event("Docked", dock_ev)
                indexer.process_live_event("ShipTargetted", tgt_ev)
                indexer.process_live_event("Bounty", bounty_ev)

                stats = indexer.get_stats()
                self.assertEqual(stats["total_jumps"], 2)
                self.assertEqual(stats["total_docks"], 1)
                self.assertEqual(stats["total_bounties"], 1)
                self.assertEqual(stats["total_bounty_credits"], 120000)

                bob = indexer.query_history("npc", "Blackbeard Bob")
                self.assertTrue(bob["found"])
                self.assertEqual(bob["npc"]["encounters"], 1)
                self.assertEqual(bob["npc"]["kills"], 1)
            finally:
                indexer.stop()

    def test_transient_token_burst_context_and_target_clearing(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            indexer = JournalIndexer(db_path=str(tmp / "history.db"), journal_dir=str(tmp / "empty"))
            try:
                indexer.process_live_event(
                    "Loadout",
                    {"timestamp": "2026-12-01T10:00:00Z", "event": "Loadout", "ShipID": 99, "Ship": "cobra_mkiii"},
                )
                ctx1 = indexer.process_live_event(
                    "FSDJump",
                    {"timestamp": "2026-12-01T10:01:00Z", "event": "FSDJump", "StarSystem": "Deciat", "JumpDist": 12.0},
                )
                self.assertIn("First recorded visit to Deciat.", ctx1["system"])

                # Second visit 3 days later replaces the `system` slot instead of appending
                ctx2 = indexer.process_live_event(
                    "FSDJump",
                    {"timestamp": "2026-12-04T10:01:00Z", "event": "FSDJump", "StarSystem": "Deciat", "JumpDist": 12.0},
                )
                self.assertEqual(ctx2["system"], "2nd visit to Deciat (last visited 3 days ago).")

                ctx3 = indexer.process_live_event(
                    "Docked",
                    {
                        "timestamp": "2026-12-04T10:05:00Z",
                        "event": "Docked",
                        "StationName": "Farseer Inc",
                        "StarSystem": "Deciat",
                    },
                )
                self.assertEqual(ctx3["station"], "First recorded dock at Farseer Inc.")

                # Unknown NPC (first encounter, 0 kills) -> `target` slot stays absent
                ctx_unk = indexer.process_live_event(
                    "ShipTargetted",
                    {
                        "timestamp": "2026-12-04T10:10:00Z",
                        "event": "ShipTargetted",
                        "TargetLocked": True,
                        "PilotName_Localised": "Unknown Pirate",
                        "Ship": "sidewinder",
                    },
                )
                self.assertNotIn("target", ctx_unk)

                # Second encounter with same NPC -> `target` slot populated
                ctx_known = indexer.process_live_event(
                    "ShipTargetted",
                    {
                        "timestamp": "2026-12-04T10:11:00Z",
                        "event": "ShipTargetted",
                        "TargetLocked": True,
                        "PilotName_Localised": "Unknown Pirate",
                        "Ship": "sidewinder",
                    },
                )
                self.assertIn("Known NPC 'Unknown Pirate': encountered 2 times, destroyed 0 times", ctx_known["target"])

                # Refresh ship context after 2 jumps
                ctx_ship = indexer.process_live_event(
                    "Loadout",
                    {"timestamp": "2026-12-04T10:12:00Z", "event": "Loadout", "ShipID": 99, "Ship": "cobra_mkiii"},
                )
                self.assertEqual(ctx_ship["ship"], "Active hull record: 2 jumps, 0 bounties claimed.")
                self.assertLess(len(json.dumps(ctx_ship)), 300)

                # Targeting another unknown NPC or unlocking clears `target`
                ctx_new_unk = indexer.process_live_event(
                    "ShipTargetted",
                    {
                        "timestamp": "2026-12-04T10:13:00Z",
                        "event": "ShipTargetted",
                        "TargetLocked": True,
                        "PilotName_Localised": "Brand New Rookie",
                    },
                )
                self.assertNotIn("target", ctx_new_unk)

                # Targeting known NPC again then unlocking clears `target`
                indexer.process_live_event(
                    "ShipTargetted",
                    {
                        "timestamp": "2026-12-04T10:14:00Z",
                        "event": "ShipTargetted",
                        "TargetLocked": True,
                        "PilotName_Localised": "Unknown Pirate",
                    },
                )
                ctx_unlocked = indexer.process_live_event(
                    "ShipTargetted",
                    {"timestamp": "2026-12-04T10:15:00Z", "event": "ShipTargetted", "TargetLocked": False},
                )
                self.assertNotIn("target", ctx_unlocked)
            finally:
                indexer.stop()

    def test_extension_wiring_llm_tool_and_bridge_action(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            indexer = JournalIndexer(db_path=str(tmp / "history.db"), journal_dir=str(tmp / "empty"))

            # Seed sample history
            indexer.process_live_event(
                "LoadGame",
                {
                    "timestamp": "2026-12-01T08:00:00Z",
                    "event": "LoadGame",
                    "ShipID": 42,
                    "Ship": "cutter",
                    "Ship_Localised": "Imperial Cutter",
                    "ShipName": "Golden Fleece",
                    "ShipIdent": "GLD-42",
                },
            )
            for idx in range(3):
                indexer.process_live_event(
                    "FSDJump",
                    {
                        "timestamp": f"2026-12-0{idx + 1}T09:00:00Z",
                        "event": "FSDJump",
                        "StarSystem": "Colonia",
                        "JumpDist": 50.0,
                    },
                )
                indexer.process_live_event(
                    "Docked",
                    {
                        "timestamp": f"2026-12-0{idx + 1}T09:05:00Z",
                        "event": "Docked",
                        "StationName": "Jaques Station",
                        "StarSystem": "Colonia",
                        "StationType": "Orbis",
                    },
                )
            indexer.process_live_event(
                "ShipTargetted",
                {
                    "timestamp": "2026-12-03T10:00:00Z",
                    "event": "ShipTargetted",
                    "TargetLocked": True,
                    "PilotName_Localised": "Red Baron",
                    "Ship": "mamba",
                    "Faction": "Colonia Raiders",
                },
            )
            indexer.process_live_event(
                "Bounty",
                {
                    "timestamp": "2026-12-03T10:01:00Z",
                    "event": "Bounty",
                    "TotalReward": 500000,
                    "VictimFaction": "Colonia Raiders",
                },
            )
            indexer.process_live_event(
                "ScanOrganic",
                {
                    "timestamp": "2026-12-03T10:05:00Z",
                    "event": "ScanOrganic",
                    "ScanType": "Analyse",
                    "Genus_Localised": "Aleoida",
                    "Species_Localised": "Aleoida Coronamus",
                },
            )

            ext = EliteDangerousExtension()
            mock_adapter = MagicMock()
            mock_adapter._lock = threading.RLock()
            mock_adapter.state = {"active": True, "star_system": "Colonia"}
            mock_adapter.journal_dir = str(tmp / "empty")

            mock_gm = MagicMock()
            mock_gm.ed_journal_indexer = indexer
            mock_gm.active_telemetry_adapter = mock_adapter
            mock_gm.get_profile.return_value = {"display_name": "Elite Dangerous", "module_id": "elite_dangerous"}

            ext.start(mock_gm)
            try:
                dispatcher = ToolDispatcher()
                added = ext.register_tools(dispatcher, mock_gm)
                self.assertIn("query_commander_history", added)
                self.assertIn("manage_commander_bookmarks", added)
                self.assertIn("manage_engineering_shopping_list", added)
                tool_fn = dispatcher._custom_handlers["query_commander_history"]

                # Test summary, system (exact + LIKE), station, npc, ship, top_* and exobiology
                summary = tool_fn(query_type="summary")
                self.assertTrue(summary["success"])
                self.assertEqual(summary["total_jumps"], 3)
                self.assertEqual(summary["total_docks"], 3)

                sys_res = tool_fn(query_type="system", target="col")
                self.assertTrue(sys_res["found"])
                self.assertEqual(sys_res["system"]["name"], "Colonia")
                self.assertEqual(sys_res["system"]["visits"], 3)

                stn_res = tool_fn(query_type="station", target="Jaques Station")
                self.assertTrue(stn_res["found"])
                self.assertEqual(stn_res["station"]["docks"], 3)

                npc_res = tool_fn(query_type="npc", target="Red Baron")
                self.assertTrue(npc_res["found"])
                self.assertEqual(npc_res["npc"]["kills"], 1)

                ship_res = tool_fn(query_type="ship", target="Golden Fleece")
                self.assertTrue(ship_res["found"])
                self.assertEqual(ship_res["ships"][0]["jumps"], 3)

                top_stn = tool_fn(query_type="top_stations", limit=5)
                self.assertEqual(top_stn["items"][0]["station_name"], "Jaques Station")

                top_sys = tool_fn(query_type="top_systems", limit=5)
                self.assertEqual(top_sys["items"][0]["name"], "Colonia")

                top_npcs = tool_fn(query_type="top_npcs", limit=5)
                self.assertEqual(top_npcs["items"][0]["pilot_name"], "Red Baron")

                exobio = tool_fn(query_type="exobiology", target="Aleoida")
                self.assertTrue(exobio["found"])
                self.assertEqual(exobio["items"][0]["scans"], 1)

                # Bridge action
                bridge_stats = ext.handle_bridge_action("get_commander_history_stats", {}, game_manager=mock_gm)
                self.assertIsNotNone(bridge_stats)
                self.assertEqual(bridge_stats["total_bounties"], 1)
                self.assertEqual(bridge_stats["top_stations"][0]["station_name"], "Jaques Station")
                self.assertIsNone(ext.handle_bridge_action("unknown_action", {}))

                # Live telemetry injection into state_snapshot and adapter.state
                snapshot = {}
                ext.on_telemetry_event(
                    "elite_dangerous",
                    "FSDJump",
                    {
                        "timestamp": "2026-12-04T11:00:00Z",
                        "event": "FSDJump",
                        "StarSystem": "Sagittarius A*",
                        "JumpDist": 60.0,
                    },
                    snapshot,
                )
                self.assertIn("history_context", snapshot)
                self.assertEqual(snapshot["history_context"]["system"], "First recorded visit to Sagittarius A*.")
                self.assertEqual(
                    mock_adapter.state["history_context"]["system"],
                    "First recorded visit to Sagittarius A*.",
                )
            finally:
                ext.stop()


if __name__ == "__main__":
    unittest.main()
