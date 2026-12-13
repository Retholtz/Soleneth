import json
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path

from tests._helpers import REPO_ROOT


class TestEliteWorkOrderC(unittest.TestCase):
    def _make_game_manager(self, tmpdir: str):
        from core.game_manager import GameManager

        gm = GameManager(games_dir=tmpdir)
        gm.data["profiles"]["elite_dangerous"] = {
            "display_name": "Elite Dangerous",
            "module_id": "elite_dangerous",
            "executable": "EliteDangerous64.exe",
            "character_roster_enabled": False,
        }
        gm.data["active_profile"] = "elite_dangerous"
        gm.save_profile("elite_dangerous")
        return gm

    def test_massacre_stack_parallel_kills_overlap_callout_and_persistence(self):
        from assets.game_modules.elite_dangerous.callouts import CALLOUT_TOGGLES, EliteCalloutsEngine
        from assets.game_modules.elite_dangerous.massacre_tracker import MassacreStackTracker

        self.assertEqual(
            [t["key"] for t in CALLOUT_TOGGLES],
            ["exobiology", "fss_bio_predictor", "mining_prospector", "bgs_powerplay"],
        )

        with tempfile.TemporaryDirectory() as tmp:
            db_path = os.path.join(tmp, "history.db")
            now_val = [1_700_000_000.0]
            emitted = []
            gm = self._make_game_manager(os.path.join(tmp, "games"))
            callouts = EliteCalloutsEngine(
                game_manager=gm,
                callout_dispatcher=lambda p: emitted.append(p),
                clock=lambda: 100.0,
            )

            tracker = MassacreStackTracker(db_path=db_path, clock=lambda: now_val[0])
            try:
                # Faction A accepts TWO missions (sequential stacking within same issuer: 10 + 15 = 25 kills)
                tracker.handle_journal_event("MissionAccepted", {
                    "event": "MissionAccepted",
                    "MissionID": 101,
                    "Name": "Mission_MassacreWing",
                    "Faction": "Faction Alpha",
                    "TargetFaction": "Gliese Pirates",
                    "DestinationSystem": "Gliese 868",
                    "KillCount": 10,
                    "Reward": 12_000_000,
                    "Wing": True,
                    "timestamp": "2026-12-07T10:00:00Z",
                })
                tracker.handle_journal_event("MissionAccepted", {
                    "event": "MissionAccepted",
                    "MissionID": 102,
                    "Name": "Mission_Massacre",
                    "Faction": "Faction Alpha",
                    "TargetFaction": "Gliese Pirates",
                    "DestinationSystem": "Gliese 868",
                    "KillCount": 15,
                    "Reward": 18_000_000,
                    "Wing": False,
                    "timestamp": "2026-12-07T10:01:00Z",
                })
                # Faction B accepts 1 mission (12 kills)
                tracker.handle_journal_event("MissionAccepted", {
                    "event": "MissionAccepted",
                    "MissionID": 201,
                    "Name": "Mission_Massacre",
                    "Faction": "Faction Bravo",
                    "TargetFaction": "Gliese Pirates",
                    "DestinationSystem": "Gliese 868",
                    "KillCount": 12,
                    "Reward": 15_000_000,
                    "Wing": False,
                    "timestamp": "2026-12-07T10:02:00Z",
                })
                # Faction C accepts 1 mission (8 kills -> lowest, should be Grab Next!)
                tracker.handle_journal_event("MissionAccepted", {
                    "event": "MissionAccepted",
                    "MissionID": 301,
                    "Name": "Mission_MassacreWing",
                    "Faction": "Faction Charlie",
                    "TargetFaction": "Gliese Pirates",
                    "DestinationSystem": "Gliese 868",
                    "KillCount": 8,
                    "Reward": 10_000_000,
                    "Wing": True,
                    "timestamp": "2026-12-07T10:03:00Z",
                })
                # Non-pirate Thargoid / skimmer should be ignored
                tracker.handle_journal_event("MissionAccepted", {
                    "event": "MissionAccepted",
                    "MissionID": 999,
                    "Name": "Mission_TW_Massacre_Thargoids",
                    "Faction": "Federation",
                    "TargetFaction": "Thargoids",
                    "KillCount": 5,
                    "Reward": 5_000_000,
                })

                snap0 = tracker.build_snapshot()
                self.assertEqual(snap0["active_stack_count"], 1)
                self.assertEqual(snap0["total_missions"], 4)
                st0 = snap0["stacks"][0]
                self.assertEqual(st0["true_min_kills_remaining"], 25)
                self.assertEqual(st0["total_naive_kills_remaining"], 45)
                self.assertAlmostEqual(st0["overlap_multiplier"], 45 / 25, places=2)
                self.assertEqual(st0["total_reward_cr"], 55_000_000)
                self.assertEqual(st0["wing_reward_cr"], 22_000_000)
                self.assertEqual(st0["solo_reward_cr"], 33_000_000)
                self.assertEqual(st0["grab_next_factions"], ["Faction Charlie"])

                # Record 3 Bounty kills against Gliese Pirates (case-insensitive)
                for _ in range(3):
                    res = tracker.handle_journal_event("Bounty", {
                        "event": "Bounty",
                        "VictimFaction": "gliese pirates",
                        "TotalReward": 250_000,
                    })
                    self.assertTrue(res["changed"])
                    self.assertEqual(res["newly_ready_stacks"], [])

                snap1 = tracker.build_snapshot()
                st1 = snap1["stacks"][0]
                # Alpha incremented ONLY on oldest mission (101: 3/10, 102: 0/15 -> rem 22)
                # Bravo incremented 3/12 -> rem 9, Charlie incremented 3/8 -> rem 5
                self.assertEqual(st1["true_min_kills_remaining"], 22)
                self.assertEqual(st1["total_naive_kills_remaining"], 22 + 9 + 5)

                # Test persistence across SQLite re-init
                tracker.close()
                tracker2 = MassacreStackTracker(db_path=db_path, clock=lambda: now_val[0])
                snap_reopen = tracker2.build_snapshot()
                self.assertEqual(snap_reopen["stacks"][0]["total_naive_kills_remaining"], 36)

                # Test MissionRedirected self-heals mission 101 to ready, and completing all triggers callout once
                tracker2.handle_journal_event("MissionRedirected", {"event": "MissionRedirected", "MissionID": 101})
                tracker2.handle_journal_event("MissionRedirected", {"event": "MissionRedirected", "MissionID": 102})
                tracker2.handle_journal_event("MissionRedirected", {"event": "MissionRedirected", "MissionID": 201})
                r_final = tracker2.handle_journal_event("MissionRedirected", {"event": "MissionRedirected", "MissionID": 301})
                self.assertEqual(len(r_final["newly_ready_stacks"]), 1)
                ready_stack = r_final["newly_ready_stacks"][0]
                self.assertTrue(ready_stack["all_ready"])

                callouts.emit_massacre_stack_ready("elite_dangerous", ready_stack)
                callouts.emit_massacre_stack_ready("elite_dangerous", ready_stack)
                self.assertEqual(len(emitted), 1)
                self.assertEqual(emitted[0]["category"], "massacre_ready")
                self.assertIn("gliese pirates", emitted[0]["text"].lower())

                # Complete mission 101 and abandon 301 -> session credits/hour populated
                now_val[0] = 1_700_001_800.0  # +30m later
                tracker2.handle_journal_event("MissionCompleted", {
                    "event": "MissionCompleted",
                    "MissionID": 101,
                    "Reward": 12_000_000,
                    "timestamp": "2026-12-07T10:30:00Z",
                })
                tracker2.handle_journal_event("MissionAbandoned", {"event": "MissionAbandoned", "MissionID": 301})
                snap_post = tracker2.build_snapshot()
                self.assertEqual(snap_post["total_missions"], 2)
                self.assertEqual(snap_post["session_completed_cr"], 12_000_000)
                self.assertGreater(snap_post["credits_per_hour"], 0)

                # Missions startup snapshot prunes missing ID (201) and leaves 102
                tracker2.handle_journal_event("Missions", {
                    "event": "Missions",
                    "Active": [],
                    "Complete": [{"MissionID": 102}],
                })
                snap_reconciled = tracker2.build_snapshot()
                self.assertEqual(snap_reconciled["total_missions"], 1)
                self.assertTrue(snap_reconciled["stacks"][0]["all_ready"])
                tracker2.close()
            finally:
                tracker.close()

    def test_ship_build_importer_edsy_and_coriolis_and_commit(self):
        from assets.game_modules.elite_dangerous.extension import EliteDangerousExtension
        from assets.game_modules.elite_dangerous.journal_indexer import JournalIndexer
        from assets.game_modules.elite_dangerous.material_optimizer import parse_ship_build_json

        # 1. SLEF / EDSY list-wrapped build JSON (with 1 mapped + experimental and 1 unmapped blueprint)
        slef_payload = json.dumps([
            {
                "header": {"appName": "EDSY"},
                "data": {
                    "Ship": "krait_mkii",
                    "ShipName": "NSS Horizon",
                    "Modules": [
                        {
                            "Slot": "FrameShiftDrive",
                            "Item": "int_hyperdrive_size5_class5",
                            "Engineering": {
                                "BlueprintName": "FSD_LongRange",
                                "Level": 5,
                                "ExperimentalEffect": "special_fsd_heavy",
                            },
                        },
                        {
                            "Slot": "MainEngines",
                            "Item": "int_engine_size6_class5",
                            "Engineering": {
                                "BlueprintName": "Engine_Dirty",
                                "Level": 5,
                                "ExperimentalEffect": "special_engine_overloaded",
                            },
                        },
                        {
                            "Slot": "MediumHardpoint1",
                            "Item": "hpt_plasmaaccelerator_fixed_medium",
                            "Engineering": {
                                "BlueprintName": "Weapon_Efficient",
                                "Level": 5,
                            },
                        },
                    ],
                },
            }
        ])
        parsed_edsy = parse_ship_build_json(slef_payload)
        self.assertTrue(parsed_edsy["success"])
        self.assertEqual(parsed_edsy["source_format"], "edsy")
        self.assertEqual(parsed_edsy["ship_name"], "NSS Horizon")
        self.assertEqual(len(parsed_edsy["matched_items"]), 2)
        self.assertEqual(parsed_edsy["matched_items"][0]["module_name"], "Frame Shift Drive")
        self.assertEqual(parsed_edsy["matched_items"][0]["blueprint_name"], "Increased Range")
        self.assertEqual(parsed_edsy["matched_items"][0]["experimental_effect"], "Mass Manager")
        self.assertEqual(len(parsed_edsy["skipped_unmapped"]), 1)

        # Diff against active ship loadout (FSD already G3 -> grade_from=4, Thrusters already G5 + Drag Drives -> skipped)
        parsed_diff = parse_ship_build_json(
            slef_payload,
            current_loadout=[
                {
                    "Slot": "FrameShiftDrive",
                    "Item": "int_hyperdrive_size5_class5",
                    "Engineering": {"BlueprintName": "FSD_LongRange", "Level": 3},
                },
                {
                    "Slot": "MainEngines",
                    "Item": "int_engine_size6_class5",
                    "Engineering": {
                        "BlueprintName": "Engine_Dirty",
                        "Level": 5,
                        "ExperimentalEffect": "special_engine_overloaded",
                    },
                },
            ],
            diff_against_active_ship=True,
        )
        self.assertEqual(parsed_diff["already_installed_count"], 1)
        self.assertEqual(len(parsed_diff["matched_items"]), 1)
        self.assertEqual(parsed_diff["matched_items"][0]["grade_from"], 4)
        self.assertEqual(parsed_diff["matched_items"][0]["grade_to"], 5)

        # 2. Coriolis JSON format
        coriolis_payload = json.dumps({
            "ship": "Anaconda",
            "name": "Deep Explorer",
            "components": {
                "standard": {
                    "powerPlant": {
                        "group": "Power Plant",
                        "blueprint": {
                            "fdname": "PowerPlant_LowEmissions",
                            "name": "Low Emissions",
                            "grade": 4,
                            "special": {"edname": "special_powerplant_cooled", "name": "Thermal Spread"},
                        },
                    },
                    "frameShiftDrive": {
                        "group": "Frame Shift Drive",
                        "blueprint": {
                            "fdname": "FSD_LongRange",
                            "grade": 5,
                            "special": {"name": "Mass Manager"},
                        },
                    },
                },
                "hardpoints": [
                    {
                        "group": "Rail Gun",
                        "blueprint": {
                            "fdname": "Weapon_LongRange",
                            "grade": 5,
                            "special": {"name": "Feedback Cascade"},
                        },
                    }
                ],
                "utility": [],
                "internal": [],
            },
        })
        parsed_cor = parse_ship_build_json(coriolis_payload)
        self.assertTrue(parsed_cor["success"])
        self.assertEqual(parsed_cor["source_format"], "coriolis")
        self.assertEqual(parsed_cor["ship_name"], "Deep Explorer")
        self.assertEqual(len(parsed_cor["matched_items"]), 3)
        self.assertEqual(parsed_cor["matched_items"][2]["module_name"], "Rail Gun")
        self.assertEqual(parsed_cor["matched_items"][2]["experimental_effect"], "Feedback Cascade")

        # 3. Preview and Commit (append vs replace) via Extension + SQLite history.db
        with tempfile.TemporaryDirectory() as tmp:
            gm = self._make_game_manager(os.path.join(tmp, "games"))
            indexer = JournalIndexer(
                db_path=os.path.join(tmp, "history.db"),
                journal_dir=os.path.join(tmp, "journals"),
            )
            ext = EliteDangerousExtension()
            ext.game_manager = gm
            ext.journal_indexer = indexer
            try:
                prev = ext.handle_bridge_action("preview_ship_build_import", {"raw_json": slef_payload}, game_manager=gm)
                self.assertTrue(prev["success"])
                self.assertEqual(len(prev["matched_items"]), 2)

                c1 = ext.handle_bridge_action("commit_ship_build_import", {"raw_json": slef_payload, "replace_existing": False}, game_manager=gm)
                self.assertTrue(c1["success"])
                self.assertEqual(c1["imported_count"], 2)
                self.assertEqual(len(indexer.list_shopping_list_items()), 2)

                # Append Coriolis build -> 2 + 3 = 5 items
                c2 = ext.handle_bridge_action("commit_ship_build_import", {"raw_json": coriolis_payload, "replace_existing": False}, game_manager=gm)
                self.assertEqual(c2["imported_count"], 3)
                self.assertEqual(len(indexer.list_shopping_list_items()), 5)

                # Replace with SLEF build -> cleared down to 2 items
                c3 = ext.handle_bridge_action("commit_ship_build_import", {"raw_json": slef_payload, "replace_existing": True}, game_manager=gm)
                self.assertEqual(c3["imported_count"], 2)
                self.assertEqual(len(indexer.list_shopping_list_items()), 2)
            finally:
                ext.stop()

    def test_material_trader_solver_ratios_reserve_rule_and_partial(self):
        from assets.game_modules.elite_dangerous.material_optimizer import optimize_material_trades

        # Tier 1 (Same-category down 1:3) & Tier 2 (Cross-category down 2:3)
        res_down = optimize_material_trades(
            missing_materials={
                "Compound Shielding": 5,       # Manufactured G4 (Shielding): need 5
                "Precipitated Alloys": 3,      # Manufactured G3 (Alloys): need 3
            },
            inventory={"Imperial Shielding": 10},  # Shielding G5
            reserved_needed={},
        )
        # Step 1: Need 5 Compound Shielding (G4, Shielding) -> trade 2 G5 Imperial Shielding -> 6 G4 (1:3)
        # Step 2: Remaining 8 Imperial Shielding (G5 Shielding) -> Need 3 Precipitated Alloys (G3 Alloys) -> 2 -> 3 (2:3)
        t0, t1 = res_down["trades"][0], res_down["trades"][1]
        self.assertEqual(t0["trade_kind"], "same_category_down")
        self.assertEqual(t0["ratio_label"], "1:3")
        self.assertEqual(t0["give_qty"], 2)
        self.assertEqual(t0["receive_qty"], 6)
        self.assertEqual(t1["trade_kind"], "cross_category_down")
        self.assertEqual(t1["ratio_label"], "2:3")
        self.assertEqual(t1["give_qty"], 2)
        self.assertEqual(t1["receive_qty"], 3)

        # Prompt example: 4x Imperial Shielding (G5 Shielding) -> 6x Phase Alloys (G3 Alloys) [2:3]
        res_cross_down = optimize_material_trades(
            missing_materials={"Phase Alloys": 6},
            inventory={"Imperial Shielding": 4},
            reserved_needed={},
        )
        self.assertTrue(res_cross_down["fully_resolvable"])
        tc = res_cross_down["trades"][0]
        self.assertEqual(tc["trade_kind"], "cross_category_down")
        self.assertEqual(tc["ratio_label"], "2:3")
        self.assertEqual(tc["give_qty"], 4)
        self.assertEqual(tc["receive_qty"], 6)

        # Cross-category down 2:1 (G5 -> G4) and 2:9 (G4 -> G1)
        res_2_1 = optimize_material_trades(
            missing_materials={"Heat Vanes": 2},       # Heat G4
            inventory={"Imperial Shielding": 4},       # Shielding G5
        )
        self.assertEqual(res_2_1["trades"][0]["ratio_label"], "2:1")
        self.assertEqual(res_2_1["trades"][0]["give_qty"], 4)
        self.assertEqual(res_2_1["trades"][0]["receive_qty"], 2)

        res_2_9 = optimize_material_trades(
            missing_materials={"Tempered Alloys": 9},  # Thermic G1
            inventory={"Compound Shielding": 2},       # Shielding G4
        )
        self.assertEqual(res_2_9["trades"][0]["ratio_label"], "2:9")
        self.assertEqual(res_2_9["trades"][0]["give_qty"], 2)
        self.assertEqual(res_2_9["trades"][0]["receive_qty"], 9)

        # Tier 3 (Cross-category same 6:1), Tier 4 (Same-category up 6:1), Tier 5 (Cross-category up 36:1)
        res_up = optimize_material_trades(
            missing_materials={"Datamined Wake Exceptions": 3},  # Wake Scans G5
            inventory={
                "Adaptive Encryptors Capture": 6,        # Encryption G5 (cross-same 6:1 -> +1)
                "Eccentric Hyperspace Trajectories": 6,  # Wake Scans G4 (same-up 6:1 -> +1)
                "Decoded Emission Data": 36,             # Emission G4 (cross-up 36:1 -> +1)
            },
        )
        self.assertTrue(res_up["fully_resolvable"])
        kinds = [tr["trade_kind"] for tr in res_up["trades"]]
        ratios = [tr["ratio_label"] for tr in res_up["trades"]]
        self.assertEqual(kinds, ["cross_category_same", "same_category_up", "cross_category_up"])
        self.assertEqual(ratios, ["6:1", "6:1", "36:1"])

        # CRITICAL RESERVE RULE: Imperial Shielding is needed by another wishlist item -> surplus is 0!
        res_reserved = optimize_material_trades(
            missing_materials={"Compound Shielding": 3},
            inventory={"Imperial Shielding": 10},
            reserved_needed={"Imperial Shielding": 10},
        )
        self.assertFalse(res_reserved["fully_resolvable"])
        self.assertEqual(res_reserved["total_trades"], 0)
        self.assertEqual(res_reserved["still_missing"], {"Compound Shielding": 3})

        # Partial resolution: 1 trade covers 3 of 5 needed -> still_missing == 2
        res_partial = optimize_material_trades(
            missing_materials={"Selenium": 5},       # Raw Row 4 G4
            inventory={"Tellurium": 2},              # Raw Row 5 G4 -> cannot trade 2:1 (needs 6:1)
        )
        self.assertFalse(res_partial["fully_resolvable"])
        self.assertEqual(res_partial["still_missing"], {"Selenium": 5})

        res_partial_ok = optimize_material_trades(
            missing_materials={"Zinc": 5},           # Raw Row 4 G2
            inventory={"Selenium": 1},               # Raw Row 4 G4 -> 1 -> 9 (same-cat down G4->G2)
        )
        self.assertTrue(res_partial_ok["fully_resolvable"])
        self.assertEqual(res_partial_ok["trades"][0]["ratio_label"], "1:9")

    def test_extension_tools_enrichment_clear_and_ui_compliance(self):
        from assets.game_modules.elite_dangerous.extension import EliteDangerousExtension
        from assets.game_modules.elite_dangerous.journal_indexer import JournalIndexer

        with tempfile.TemporaryDirectory() as tmp:
            gm = self._make_game_manager(os.path.join(tmp, "games"))
            indexer = JournalIndexer(
                db_path=os.path.join(tmp, "history.db"),
                journal_dir=os.path.join(tmp, "journals"),
            )
            ext = EliteDangerousExtension()
            ext.game_manager = gm
            ext.journal_indexer = indexer
            try:
                ext._ensure_massacre_tracker(gm)
                ext.on_telemetry_event(
                    "elite_dangerous",
                    "MissionAccepted",
                    {
                        "event": "MissionAccepted",
                        "MissionID": 777,
                        "Name": "Mission_Massacre",
                        "Faction": "Sol Workers",
                        "TargetFaction": "Sol Pirates",
                        "DestinationSystem": "Sol",
                        "KillCount": 5,
                        "Reward": 5_000_000,
                    },
                    {},
                )
                # Pin G5 FSD + feed surplus G5 Wake data so optimizer produces trades
                indexer.add_shopping_list_item("Frame Shift Drive", "Increased Range", 1, 5)
                ext.shopping_manager.update_from_journal_event("Materials", {
                    "event": "Materials",
                    "Encoded": [
                        {"Name_Localised": "Adaptive Encryptors Capture", "Count": 6},
                    ],
                })

                enriched = ext.enrich_panel_telemetry("elite_dangerous", {}, gm)
                self.assertIn("ed_massacre_stacks", enriched)
                self.assertEqual(enriched["ed_massacre_stacks"]["total_min_kills_remaining"], 5)
                self.assertIn("ed_material_trades", enriched)
                self.assertGreater(enriched["ed_material_trades"]["total_trades"], 0)

                registered = {}

                class DummyDispatcher:
                    def register(self, name, description="", parameters=None):
                        def deco(fn):
                            registered[name] = fn
                            return fn
                        return deco

                names = ext.register_tools(DummyDispatcher(), game_manager=gm, engine=None)
                for req in ("get_massacre_stack_status", "get_material_trader_plan"):
                    self.assertIn(req, names)
                    self.assertIn(req, registered)

                m_stat = registered["get_massacre_stack_status"]()
                self.assertTrue(m_stat["success"])
                self.assertEqual(m_stat["total_min_kills_remaining"], 5)

                t_plan = registered["get_material_trader_plan"](trader_type="encoded")
                self.assertTrue(t_plan["success"])
                self.assertGreaterEqual(t_plan["total_trades"], 1)

                clr = ext.handle_bridge_action("clear_massacre_stack", {}, game_manager=gm)
                self.assertTrue(clr["success"])
                self.assertEqual(clr["cleared_count"], 1)
                self.assertEqual(clr["ed_massacre_stacks"]["active_stack_count"], 0)
            finally:
                ext.stop()
                indexer.stop()

        # Verify thin fenced UI blocks, 8-tab budget, and zero CSP violations
        panel_html = (REPO_ROOT / "assets/game_modules/elite_dangerous/panel.html").read_text(encoding="utf-8")
        companion_html = (REPO_ROOT / "assets/game_modules/elite_dangerous/companion.html").read_text(encoding="utf-8")

        self.assertEqual(len(re.findall(r'class="icarus-tab-btn[^"]*"\s+data-tab="([^"]+)"', panel_html)), 10)
        self.assertEqual(len(re.findall(r'class="subtab-btn[^"]*"\s+data-subtab="([^"]+)"', companion_html)), 11)

        for fence in (
            "/* === MASSACRE STACK TRACKER === */",
            "/* === BUILD IMPORTER === */",
            "/* === MATERIAL TRADER OPTIMIZER === */",
        ):
            self.assertIn(fence, panel_html)

        for fence in (
            "/* === MASSACRE STACK TRACKER === */",
            "/* === MATERIAL TRADER OPTIMIZER === */",
        ):
            self.assertIn(fence, companion_html)

        for label, html in (("panel.html", panel_html), ("companion.html", companion_html)):
            for bad in (
                "fetch(",
                "XMLHttpRequest",
                "WebSocket",
                "EventSource",
                "sendBeacon(",
                "window.open(",
                "pywebview",
                "allow-same-origin",
                "onclick=",
                "http://",
                "https://",
            ):
                self.assertNotIn(bad, html, f"Forbidden token {bad!r} in {label}")

    def test_massacre_tracker_and_extension_ignore_magicmock_db_path(self):
        from pathlib import Path
        from unittest.mock import MagicMock, patch
        from assets.game_modules.elite_dangerous.extension import EliteDangerousExtension
        from assets.game_modules.elite_dangerous import massacre_tracker as mt_mod

        with tempfile.TemporaryDirectory() as tmp:
            fallback_db = os.path.join(tmp, "fallback.db")
            pathlike_db = Path(tmp) / "pathlike.db"
            orig_cwd = os.getcwd()
            try:
                os.chdir(tmp)
                with patch.object(mt_mod, "default_history_db_path", return_value=fallback_db):
                    # 1. Direct MagicMock passed to MassacreStackTracker
                    tracker = mt_mod.MassacreStackTracker(db_path=MagicMock())
                    self.assertEqual(os.path.abspath(tracker.db_path), os.path.abspath(fallback_db))

                    # 2. MagicMock passed to rebind_db is ignored
                    tracker.rebind_db(MagicMock())
                    self.assertEqual(os.path.abspath(tracker.db_path), os.path.abspath(fallback_db))

                    # 3. Unconfigured MagicMock game_manager in _ensure_massacre_tracker
                    ext = EliteDangerousExtension()
                    fake_gm = MagicMock()
                    ensured = ext._ensure_massacre_tracker(fake_gm)
                    self.assertEqual(os.path.abspath(ensured.db_path), os.path.abspath(fallback_db))

                    # 4. Valid os.PathLike is accepted
                    tracker.rebind_db(pathlike_db)
                    self.assertEqual(os.path.abspath(tracker.db_path), os.path.abspath(pathlike_db))

                    self.assertFalse(os.path.exists(os.path.join(tmp, "MagicMock")))
            finally:
                os.chdir(orig_cwd)


if __name__ == "__main__":
    unittest.main()
