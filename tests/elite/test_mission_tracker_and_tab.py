"""
Unit tests for Elite Dangerous persistent MissionTracker, Missions tab
reorganization (Active Missions -> Massacre Stack Tracker -> Community Goals),
extension bridge actions/tool, and panel/companion UI parity.
"""

from __future__ import annotations

import json
from pathlib import Path
import re
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from assets.game_modules.elite_dangerous.mission_tracker import MissionTracker
from core.game_extensions import load_bundled_extension
from tests._helpers import REPO_ROOT


class TestMissionTracker(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = str(Path(self._tmp.name) / "history.db")
        self.now = 1_800_000_000.0
        self.tracker = MissionTracker(db_path=self.db_path, clock=lambda: self.now)

    def tearDown(self):
        self.tracker.close()
        self._tmp.cleanup()

    def test_accept_progress_redirect_reconcile_and_complete(self):
        # 1. Combat mission (Massacre)
        self.tracker.handle_journal_event("MissionAccepted", {
            "event": "MissionAccepted",
            "MissionID": 101,
            "Name": "Mission_MassacreWing",
            "LocalisedName": "Massacre Los Pirates",
            "Faction": "Los Allied",
            "TargetFaction": "Los Raiders",
            "DestinationSystem": "Los",
            "KillCount": 2,
            "Reward": 5_000_000,
            "Wing": True,
            "Expiry": "2027-01-15T12:00:00Z",
        })
        # 2. Second combat mission from DIFFERENT issuing faction (parallel credit)
        self.tracker.handle_journal_event("MissionAccepted", {
            "event": "MissionAccepted",
            "MissionID": 102,
            "Name": "Mission_Massacre",
            "LocalisedName": "Eliminate Los Raiders",
            "Faction": "Los Union",
            "TargetFaction": "Los Raiders",
            "DestinationSystem": "Los",
            "KillCount": 3,
            "Reward": 3_000_000,
        })
        # 3. Haulage mission
        self.tracker.handle_journal_event("MissionAccepted", {
            "event": "MissionAccepted",
            "MissionID": 103,
            "Name": "Mission_Delivery",
            "LocalisedName": "Deliver 100t Silver",
            "Faction": "Sol Corp",
            "Commodity_Localised": "Silver",
            "Count": 100,
            "DestinationSystem": "Lave",
            "DestinationStation": "Lave Station",
            "Reward": 1_200_000,
        })
        # 4. Odyssey on-foot mission
        self.tracker.handle_journal_event("MissionAccepted", {
            "event": "MissionAccepted",
            "MissionID": 104,
            "Name": "Mission_OnFoot_Heist_Covert",
            "LocalisedName": "Covert Heist at Chua's Serenity",
            "Faction": "Los Watch",
            "DestinationSystem": "Los",
            "DestinationSettlement": "Chua's Serenity",
            "Reward": 750_000,
        })

        # Bounty credits 1 kill to EACH distinct issuing faction
        b_res = self.tracker.handle_journal_event("Bounty", {
            "event": "Bounty",
            "VictimFaction": "Los Raiders",
        })
        self.assertTrue(b_res["updated"])
        self.assertEqual(set(b_res["mission_ids"]), {101, 102})

        # CargoDepot updates haulage progress
        self.tracker.handle_journal_event("CargoDepot", {
            "event": "CargoDepot",
            "MissionID": 103,
            "ItemsDelivered": 40,
            "TotalItemsToDeliver": 100,
        })

        # Second Bounty completes mission 101 (2/2) -> marked ready
        self.tracker.handle_journal_event("Bounty", {
            "event": "Bounty",
            "VictimFaction": "Los Raiders",
        })

        # Redirect marks on-foot mission ready with new destination
        self.tracker.handle_journal_event("MissionRedirected", {
            "event": "MissionRedirected",
            "MissionID": 104,
            "NewDestinationSystem": "Los",
            "NewDestinationStation": "Murakami Gateway",
        })

        snap = self.tracker.build_snapshot()
        by_id = {m["mission_id"]: m for m in snap["missions"]}
        self.assertEqual(snap["summary"]["total_count"], 4)
        self.assertEqual(snap["summary"]["total_reward_cr"], 9_950_000)
        self.assertEqual(snap["summary"]["total_remaining_tons"], 60)
        self.assertEqual(snap["summary"]["ready_count"], 2)

        self.assertEqual(by_id[101]["category"], "combat")
        self.assertTrue(by_id[101]["is_wing"])
        self.assertEqual(by_id[101]["kills_done"], 2)
        self.assertTrue(by_id[101]["ready"])
        self.assertEqual(by_id[102]["kills_done"], 2)
        self.assertFalse(by_id[102]["ready"])
        self.assertEqual(by_id[103]["category"], "haulage")
        self.assertEqual(by_id[103]["delivered_count"], 40)
        self.assertEqual(by_id[103]["progress_pct"], 40)
        self.assertEqual(by_id[104]["category"], "on_foot")
        self.assertTrue(by_id[104]["is_redirected"])
        self.assertEqual(by_id[104]["destination_station"], "Murakami Gateway")

        # Complete removes mission 101; login Missions prunes missing mission 102
        self.tracker.handle_journal_event("MissionCompleted", {"MissionID": 101})
        self.tracker.handle_journal_event("Missions", {
            "Active": [{"MissionID": 103, "Name": "Mission_Delivery", "Expires": 1800}],
            "Complete": [{"MissionID": 104, "Name": "Mission_OnFoot_Heist_Covert"}],
            "Failed": [],
        })
        snap2 = self.tracker.build_snapshot()
        self.assertEqual({m["mission_id"] for m in snap2["missions"]}, {103, 104})

    def test_rehydrate_and_clear_expired(self):
        jdir = Path(self._tmp.name) / "journals"
        jdir.mkdir(parents=True, exist_ok=True)
        jfile = jdir / "Journal.2026-12-20T000000.01.log"
        lines = [
            json.dumps({
                "event": "MissionAccepted",
                "MissionID": 201,
                "Name": "Mission_Courier",
                "LocalisedName": "Boom Data Delivery",
                "Faction": "Aisling Angels",
                "DestinationSystem": "Cubeo",
                "DestinationStation": "Chelomey Orbital",
                "Reward": 150_000,
                "Expiry": "2020-01-01T00:00:00Z",  # expired relative to self.now
            }),
            json.dumps({
                "event": "MissionAccepted",
                "MissionID": 202,
                "Name": "Mission_PassengerBulk",
                "LocalisedName": "Transport Tourists",
                "Faction": "Cubeo Travel",
                "PassengerCount": 8,
                "DestinationSystem": "Achenar",
                "Reward": 900_000,
                "Expiry": "2030-01-01T00:00:00Z",
            }),
        ]
        jfile.write_text("\n".join(lines) + "\n", encoding="utf-8")

        replayed = self.tracker.rehydrate_from_journals(str(jdir))
        self.assertEqual(replayed, 2)
        snap = self.tracker.build_snapshot()
        self.assertEqual(snap["summary"]["total_count"], 2)
        self.assertEqual(snap["summary"]["expired_count"], 1)

        removed = self.tracker.clear_missions(expired_only=True)
        self.assertEqual(removed, 1)
        snap_after = self.tracker.build_snapshot()
        self.assertEqual([m["mission_id"] for m in snap_after["missions"]], [202])
        self.assertEqual(snap_after["missions"][0]["category"], "passenger")


class TestExtensionAndMissionsTabWiring(unittest.TestCase):
    def test_extension_actions_and_tool_and_telemetry(self):
        with tempfile.TemporaryDirectory() as tmp:
            ext = load_bundled_extension("elite_dangerous")
            self.assertIsNotNone(ext)
            db_path = str(Path(tmp) / "history.db")
            ext.mission_tracker = MissionTracker(db_path=db_path)

            ext.mission_tracker.handle_journal_event("MissionAccepted", {
                "event": "MissionAccepted",
                "MissionID": 301,
                "Name": "Mission_Courier",
                "LocalisedName": "Data Run to Sol",
                "Faction": "Test Faction",
                "DestinationSystem": "Sol",
                "Reward": 250_000,
            })

            with patch.object(
                ext,
                "_plot_system_in_galaxy_map",
                return_value={"success": True, "ok": True, "status": "executed", "system": "Sol"},
            ) as mock_plot:
                plot_res = ext.handle_bridge_action("plot_mission_course", {"system": "Sol"}, game_manager=MagicMock())
            self.assertTrue(plot_res["success"])
            self.assertEqual(plot_res["ext_action"], "plot_mission_course")
            mock_plot.assert_called_once()

            clr_res = ext.handle_bridge_action("clear_missions", {"expired_only": False}, game_manager=MagicMock())
            self.assertTrue(clr_res["success"])
            self.assertEqual(clr_res["removed"], 1)
            self.assertEqual(clr_res["ed_active_missions"]["summary"]["total_count"], 0)

    def test_missions_tab_order_and_csp_cleanliness(self):
        ed_dir = REPO_ROOT / "assets" / "game_modules" / "elite_dangerous"
        panel_html = (ed_dir / "panel.html").read_text(encoding="utf-8")
        comp_html = (ed_dir / "companion.html").read_text(encoding="utf-8")

        p_tabs = re.findall(r'class="icarus-tab-btn[^"]*"\s+data-tab="([^"]+)"', panel_html)
        c_tabs = re.findall(r'class="subtab-btn[^"]*"\s+data-subtab="([^"]+)"', comp_html)
        self.assertEqual(p_tabs[p_tabs.index("bgs_pp"):p_tabs.index("piracy") + 1], ["bgs_pp", "missions", "piracy"])
        self.assertEqual(c_tabs[c_tabs.index("bgs_pp"):c_tabs.index("piracy") + 1], ["bgs_pp", "missions", "piracy"])
        self.assertIn(
            "'bgs_pp', 'missions', 'piracy'",
            panel_html,
            "panel.html switchPanelTab array must include 'missions' between 'bgs_pp' and 'piracy'",
        )
        self.assertIn(
            "const SUBTAB_ORDER = ['controls', 'ship', 'cargo', 'system', 'route', 'construction', 'shopping', 'bgs_pp', 'missions', 'piracy', 'career', 'chatter'];",
            comp_html,
            "companion.html SUBTAB_ORDER must include 'missions' between 'bgs_pp' and 'piracy'",
        )

        p_pane = panel_html.split('id="pane-missions"', 1)[1].split('<!-- === END MISSIONS TAB === -->', 1)[0]
        self.assertLess(p_pane.index('id="missionsActiveCard"'), p_pane.index('id="massacreStackDetails"'))
        self.assertLess(p_pane.index('id="massacreStackDetails"'), p_pane.index('id="bgsCommunityGoalsCard"'))

        c_pane = comp_html.split('id="pane-missions"', 1)[1].split('<!-- === END MISSIONS TAB === -->', 1)[0]
        self.assertLess(c_pane.index('id="phoneMissionsCard"'), c_pane.index('id="phoneMassacreStackDetails"'))
        self.assertLess(c_pane.index('id="phoneMassacreStackDetails"'), c_pane.index('id="phoneCgCard"'))

        for label, html in (("panel.html", panel_html), ("companion.html", comp_html)):
            self.assertNotIn("fetch(", html, f"fetch() forbidden in {label}")
            self.assertNotIn("WebSocket", html, f"WebSocket forbidden in {label}")


if __name__ == "__main__":
    unittest.main()
