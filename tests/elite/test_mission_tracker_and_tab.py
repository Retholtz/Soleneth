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
            "const SUBTAB_ORDER = ['controls', 'ship', 'cargo', 'system', 'route', 'construction', 'shopping', 'bgs_pp', 'missions', 'piracy', 'notes', 'career', 'chatter'];",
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


class TestPassengerTrackingAndCommentary(unittest.TestCase):
    def test_passenger_metadata_migration_comms_and_chitchat_context(self):
        import os
        import sqlite3
        from core.game_extensions import load_bundled_extension

        with tempfile.TemporaryDirectory() as tmp:
            db_path = os.path.join(tmp, "legacy_history.db")
            # Create a legacy active_missions table WITHOUT passenger_* columns
            conn = sqlite3.connect(db_path)
            conn.execute(
                """
                CREATE TABLE active_missions (
                    mission_id INTEGER PRIMARY KEY,
                    name TEXT DEFAULT '',
                    localised_name TEXT DEFAULT '',
                    category TEXT DEFAULT 'other',
                    issuing_faction TEXT DEFAULT '',
                    target_faction TEXT DEFAULT '',
                    target_name TEXT DEFAULT '',
                    destination_system TEXT DEFAULT '',
                    destination_station TEXT DEFAULT '',
                    destination_settlement TEXT DEFAULT '',
                    commodity TEXT DEFAULT '',
                    commodity_count INTEGER DEFAULT 0,
                    delivered_count INTEGER DEFAULT 0,
                    kill_count INTEGER DEFAULT 0,
                    kills_done INTEGER DEFAULT 0,
                    passenger_count INTEGER DEFAULT 0,
                    reward_cr INTEGER DEFAULT 0,
                    influence TEXT DEFAULT '',
                    reputation TEXT DEFAULT '',
                    is_wing INTEGER DEFAULT 0,
                    is_redirected INTEGER DEFAULT 0,
                    is_complete_ready INTEGER DEFAULT 0,
                    is_failed INTEGER DEFAULT 0,
                    expiry_iso TEXT DEFAULT '',
                    expiry_ts REAL DEFAULT 0.0,
                    accepted_ts REAL DEFAULT 0.0,
                    updated_ts REAL DEFAULT 0.0
                )
                """
            )
            conn.commit()
            conn.close()

            now = 1_700_000_000.0
            tracker = MissionTracker(db_path=db_path, clock=lambda: now)
            tracker.handle_journal_event(
                "MissionAccepted",
                {
                    "event": "MissionAccepted",
                    "MissionID": 501,
                    "Name": "Mission_PassengerVIP",
                    "LocalisedName": "Transport Wanted Criminal Mastermind",
                    "Faction": "Robigo Cartel",
                    "Target_Localised": "Lord Vance",
                    "DestinationSystem": "Sothis",
                    "DestinationStation": "Sirius Atmospherics",
                    "PassengerCount": 4,
                    "PassengerVIPs": True,
                    "PassengerWanted": True,
                    "PassengerType": "Criminal",
                    "Reward": 4_500_000,
                },
            )

            pax_sum = tracker.get_active_passenger_summary()
            self.assertIsNotNone(pax_sum)
            self.assertEqual(pax_sum["total_passengers"], 4)
            self.assertTrue(pax_sum["has_wanted"])
            self.assertTrue(pax_sum["has_vips"])
            self.assertTrue(pax_sum["has_high_maintenance"])
            self.assertFalse(pax_sum["clean_only"])

            prompt_txt = tracker.format_active_missions_for_prompt()
            self.assertIn("4x VIP WANTED/ILLEGAL Criminal", prompt_txt)
            self.assertIn("[high-maintenance]", prompt_txt)

            # Passenger demand comms triggers high-maintenance note & synthetic event
            pax_ev = tracker.handle_passenger_comms(
                {
                    "event": "ReceiveText",
                    "From": "Lord Vance",
                    "Message": "We demand a quick detour to pick up 2 tons of Luxury Wine.",
                    "Channel": "npc",
                }
            )
            self.assertIsNotNone(pax_ev)
            self.assertEqual(pax_ev["kind"], "demand")
            self.assertIn("Luxury Wine", pax_ev["message"])
            self.assertIn("demand:", tracker.get_active_passenger_summary()["notes"][0])

            # Extension wires PassengerCommsUpdate + passenger chitchat context (yielding to combat)
            ext = load_bundled_extension("elite_dangerous")
            prev_tracker = ext.mission_tracker
            prev_gm = ext.game_manager
            ext.mission_tracker = tracker
            emitted = []
            fake_gm = MagicMock()
            fake_gm.get_profile.return_value = {"display_name": "Elite Dangerous", "module_id": "elite_dangerous"}
            fake_gm.on_telemetry_event = lambda gid, etype, ev, st: emitted.append((etype, ev))
            ext.game_manager = fake_gm
            try:
                with patch.object(ext, "_ensure_mission_tracker", return_value=tracker):
                    ext.on_telemetry_event(
                        "elite_dangerous",
                        "ReceiveText",
                        {
                            "event": "ReceiveText",
                            "From": "Lord Vance",
                            "Message": "I am unhappy with how long this trip is taking!",
                            "Channel": "npc",
                        },
                        {"star_system": "Sothis"},
                    )
                self.assertTrue(any(et == "PassengerCommsUpdate" for et, _ in emitted))

                p_ctx = ext.describe_chitchat_context({"star_system": "Sothis", "hardpoints_deployed": False})
                self.assertEqual(p_ctx["context_mode"], "passengers")
                self.assertIn("ILLEGAL / WANTED", p_ctx["grounding"])
                self.assertIn("HIGH-MAINTENANCE", p_ctx["grounding"])

                # Combat mode overrides passenger mode when weapons are hot
                c_ctx = ext.describe_chitchat_context({
                    "star_system": "Sothis",
                    "hardpoints_deployed": True,
                    "has_weapons": True,
                    "analysis_mode": False,
                    "docked": False,
                    "supercruise": False,
                })
                self.assertEqual(c_ctx["context_mode"], "combat")
            finally:
                ext.mission_tracker = prev_tracker
                ext.game_manager = prev_gm
                tracker.close()


class TestMissionTargetRouting(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = str(Path(self._tmp.name) / "history.db")
        self.now = 1_800_000_000.0
        self.tracker = MissionTracker(db_path=self.db_path, clock=lambda: self.now)

    def tearDown(self):
        self.tracker.close()
        self._tmp.cleanup()

    def test_next_mission_target_prefers_off_system_sothis_over_current_robigo(self):
        # Local same-system mission (Robigo) that is even marked ready
        self.tracker.handle_journal_event("MissionAccepted", {
            "event": "MissionAccepted",
            "MissionID": 301,
            "Name": "Mission_Sightseeing_Tourist_BOOM",
            "LocalisedName": "Local Robigo Return",
            "Faction": "Robigo Cartel",
            "DestinationSystem": "Robigo",
            "DestinationStation": "Robigo Mines",
            "PassengerCount": 4,
            "Reward": 1_500_000,
        })
        self.tracker.handle_journal_event("MissionRedirected", {
            "event": "MissionRedirected",
            "MissionID": 301,
            "NewDestinationSystem": "Robigo",
            "NewDestinationStation": "Robigo Mines",
        })
        # Off-system active mission targeting Sothis
        self.tracker.handle_journal_event("MissionAccepted", {
            "event": "MissionAccepted",
            "MissionID": 302,
            "Name": "Mission_Sightseeing_Criminal_BOOM",
            "LocalisedName": "Kailey Holt Seeks Sightseeing Adventure",
            "Faction": "Sirius Corporation",
            "DestinationSystem": "Sothis",
            "PassengerCount": 4,
            "PassengerVIPs": True,
            "PassengerWanted": True,
            "PassengerType": "Criminal",
            "Reward": 2_147_135,
        })

        # While in Robigo / Robigo Mines, off-system Sothis wins
        nxt_from_robigo = self.tracker.get_next_mission_target(
            current_system="Robigo",
            current_station="Robigo Mines",
        )
        self.assertIsNotNone(nxt_from_robigo)
        self.assertEqual(nxt_from_robigo["destination_system"], "Sothis")
        self.assertTrue(nxt_from_robigo["off_system"])
        self.assertEqual(nxt_from_robigo["all_target_systems"], ["Sothis", "Robigo"])

        # While in Sothis, off-system return leg Robigo wins
        nxt_from_sothis = self.tracker.get_next_mission_target(
            current_system="Sothis",
            current_station="Sirius Atmospherics",
        )
        self.assertIsNotNone(nxt_from_sothis)
        self.assertEqual(nxt_from_sothis["destination_system"], "Robigo")
        self.assertTrue(nxt_from_sothis["off_system"])

    def test_get_active_missions_tool_includes_next_target(self):
        self.tracker.handle_journal_event("MissionAccepted", {
            "event": "MissionAccepted",
            "MissionID": 401,
            "Name": "Mission_Sightseeing_Criminal_BOOM",
            "LocalisedName": "VIP Run to Sothis",
            "Faction": "Sirius Corporation",
            "DestinationSystem": "Sothis",
            "PassengerCount": 4,
            "Reward": 2_000_000,
        })
        ext = load_bundled_extension("elite_dangerous")
        registered = {}

        class _FakeDispatcher:
            def register(self, name, description="", parameters=None):
                def _wrap(fn):
                    registered[name] = fn
                    return fn
                return _wrap

        fake_gm = MagicMock()
        fake_gm.active_telemetry_adapter = MagicMock()
        fake_gm.active_telemetry_adapter.get_state.return_value = {
            "star_system": "Robigo",
            "station": "Robigo Mines",
        }
        with patch.object(ext, "_ensure_mission_tracker", return_value=self.tracker):
            ext.register_tools(_FakeDispatcher(), fake_gm)
            self.assertIn("get_active_missions", registered)
            res = registered["get_active_missions"]()
        self.assertTrue(res["success"])
        self.assertIsNotNone(res["next_target"])
        self.assertEqual(res["next_target"]["destination_system"], "Sothis")
        self.assertTrue(res["next_target"]["off_system"])

    def test_search_and_route_destination_sothis_not_hijacked_by_robigo_copilot_log_and_resolves_next_mission(self):
        from tools.game_tools import register_game_tools

        self.tracker.handle_journal_event("MissionAccepted", {
            "event": "MissionAccepted",
            "MissionID": 501,
            "Name": "Mission_Sightseeing_Criminal_BOOM",
            "LocalisedName": "Kailey Holt Seeks Sightseeing Adventure",
            "Faction": "Sirius Corporation",
            "DestinationSystem": "Sothis",
            "PassengerCount": 4,
            "PassengerVIPs": True,
            "PassengerWanted": True,
            "PassengerType": "Criminal",
            "Reward": 2_147_135,
        })

        registered = {}

        class _FakeDispatcher:
            def register(self, name, description="", parameters=None):
                def _wrap(fn):
                    registered[name] = fn
                    return fn
                return _wrap

        profile = {
            "display_name": "Elite Dangerous",
            "module_id": "elite_dangerous",
            "known_pois": {},
            "copilot_log": [
                {
                    "id": "copilot_1",
                    "category": "mission",
                    "summary": "Accepted mission: Mission_Sightseeing_Criminal_BOOM | Target: Sothis ()",
                    "location": "Robigo, Robigo Mines",
                    "details": '{"event":"MissionAccepted","DestinationSystem":"Sothis"}',
                }
            ],
        }
        fake_gm = MagicMock()
        fake_gm.data = {"active_profile": "elite_dangerous_64"}
        fake_gm.get_input_mode.return_value = "autonomous"
        fake_gm.get_profile.return_value = profile
        fake_gm.get_session_locations.return_value = []
        fake_gm.ed_mission_tracker = None  # First verify Fallback 2 fix even WITHOUT MissionTracker

        fake_nav = MagicMock()
        fake_nav.telemetry_adapter = MagicMock()
        fake_nav.telemetry_adapter.get_state.return_value = {
            "star_system": "Robigo",
            "station": "Robigo Mines",
            "docked": True,
        }
        fake_nav.search_and_route_destination.return_value = {"status": "success", "message": "ok"}

        register_game_tools(_FakeDispatcher(), fake_gm, engine=None)
        with patch("core.game_nav.GameNavigator", return_value=fake_nav):
            # 1. Without MissionTracker: "Sothis" must NOT be hijacked to "Robigo" by mission copilot_log
            registered["search_and_route_destination"]("Sothis")
            fake_nav.search_and_route_destination.assert_called_with(destination_name="Sothis")

            # 2. With MissionTracker attached: "Sothis" stays "Sothis" and "next mission target" resolves to "Sothis"
            fake_gm.ed_mission_tracker = self.tracker
            fake_nav.search_and_route_destination.reset_mock()
            registered["search_and_route_destination"]("Sothis")
            fake_nav.search_and_route_destination.assert_called_with(destination_name="Sothis")

            fake_nav.search_and_route_destination.reset_mock()
            registered["search_and_route_destination"]("next mission target")
            fake_nav.search_and_route_destination.assert_called_with(destination_name="Sothis")


if __name__ == "__main__":
    unittest.main()
