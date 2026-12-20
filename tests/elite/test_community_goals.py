"""Tests for Elite Dangerous Community Goals in BGS/PP (Bridge + Phone Companion)."""

import io
import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

from core.game_extensions import load_bundled_extension, load_bundled_submodule

REPO_ROOT = Path(__file__).resolve().parents[2]
ED_MODULE_DIR = REPO_ROOT / "assets" / "game_modules" / "elite_dangerous"
bgs_powerplay = load_bundled_submodule("elite_dangerous", "bgs_powerplay")


class TestCommunityGoalsEngineAndUi(unittest.TestCase):
    def test_fetch_frontier_community_goals_parses_active_initiatives(self):
        sample_payload = {
            "activeInitiatives": [
                {
                    "id": 901,
                    "title": "Brewer Corporation Supply Drive",
                    "starsystem_name": "Minerva",
                    "market_name": "Starlace Station",
                    "activityType": "Trade",
                    "objective": "<p>Deliver <b>Cobalt</b> and Titanium.</p>",
                    "expiry": "2026-12-20T06:00:00Z",
                    "qty": 1250000,
                    "target_qty": 5000000,
                    "contributors": 4321,
                    "tier": 3,
                    "max_tier": 5,
                }
            ]
        }
        fake_resp = io.BytesIO(json.dumps(sample_payload).encode("utf-8"))
        fake_cm = MagicMock()
        fake_cm.__enter__.return_value = fake_resp
        fake_cm.__exit__.return_value = False

        with patch("urllib.request.urlopen", return_value=fake_cm):
            rows = bgs_powerplay.fetch_frontier_community_goals()

        self.assertEqual(len(rows), 1)
        cg = rows[0]
        self.assertEqual(cg["cgid"], "901")
        self.assertEqual(cg["title"], "Brewer Corporation Supply Drive")
        self.assertEqual(cg["system"], "Minerva")
        self.assertEqual(cg["station"], "Starlace Station")
        self.assertEqual(cg["activity_type"], "Trade")
        self.assertEqual(cg["objective"], "Deliver Cobalt and Titanium.")
        self.assertEqual(cg["current_total"], 1250000)
        self.assertEqual(cg["contributors"], 4321)

    def test_journal_events_merge_with_frontier_and_sort_enrolled_first(self):
        tracker = bgs_powerplay.BgsPowerplayTracker()
        now = datetime(2026, 12, 13, 12, 0, 0, tzinfo=timezone.utc)

        frontier_rows = [
            {
                "cgid": "101",
                "title": "Distant Bounty Hunt",
                "system": "Sol",
                "station": "Abraham Lincoln",
                "activity_type": "Bounty",
                "objective": "Turn in bounties.",
                "expiry": "2026-12-15T12:00:00Z",
                "current_total": 50000,
                "target_qty": 200000,
                "contributors": 300,
                "current_tier": "2",
                "max_tier": "5",
                "source": "frontier",
            },
            {
                "cgid": "202",
                "title": "Mining Initiative",
                "system": "Lave",
                "station": "Lave Station",
                "activity_type": "Mining",
                "objective": "Mine Platinum.",
                "expiry": "2026-12-18T12:00:00Z",
                "current_total": 90000,
                "target_qty": 300000,
                "contributors": 800,
                "current_tier": "3",
                "max_tier": "5",
                "source": "frontier",
            },
        ]

        with patch.object(bgs_powerplay, "fetch_frontier_community_goals", return_value=frontier_rows):
            tracker.refresh_community_goals(force=True, async_fetch=False)

        # Enroll in 202 via Journal CommunityGoal event
        tracker.handle_journal_event(
            "CommunityGoal",
            {
                "timestamp": "2026-12-13T11:30:00Z",
                "CurrentGoals": [
                    {
                        "CGID": 202,
                        "Title": "Mining Initiative",
                        "SystemName": "Lave",
                        "MarketName": "Lave Station",
                        "Expiry": "2026-12-18T12:00:00Z",
                        "IsComplete": False,
                        "CurrentTotal": 95000,
                        "NumContributors": 820,
                        "PlayerContribution": 1440,
                        "PlayerPercentileBand": 25,
                        "TierReached": "Tier 3",
                        "Bonus": 12000000,
                        "TopTier": {"Name": "Tier 5", "Bonus": "30000000"},
                    }
                ],
            },
        )

        snap = tracker.get_community_goals_snapshot(now_utc=now)
        self.assertEqual(snap["active_count"], 2)
        self.assertEqual(snap["enrolled_count"], 1)
        # Enrolled CG (202) comes first even though 101 expires sooner
        first, second = snap["goals"]
        self.assertEqual(first["cgid"], "202")
        self.assertTrue(first["enrolled"])
        self.assertEqual(first["player_contribution"], 1440)
        self.assertEqual(first["player_percentile_band"], 25)
        self.assertEqual(first["tier_reached"], "Tier 3")
        self.assertEqual(first["current_total"], 95000)
        self.assertEqual(first["time_remaining_label"], "5d 0h")

        self.assertEqual(second["cgid"], "101")
        self.assertFalse(second["enrolled"])
        self.assertIsNone(second["player_contribution"])

        # Fallback match by (title, system) via CommunityGoalJoin
        tracker.handle_journal_event(
            "CommunityGoalJoin",
            {"timestamp": "2026-12-13T11:45:00Z", "Name": "Distant Bounty Hunt", "System": "Sol"},
        )
        snap2 = tracker.get_community_goals_snapshot(now_utc=now)
        self.assertEqual(snap2["enrolled_count"], 2)

        # Discard removes enrollment
        tracker.handle_journal_event("CommunityGoalDiscard", {"CGID": 202, "Name": "Mining Initiative", "System": "Lave"})
        snap3 = tracker.get_community_goals_snapshot(now_utc=now)
        self.assertEqual(snap3["enrolled_count"], 1)

    def test_bootstrap_and_offline_journal_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            jpath = Path(tmp) / "Journal.2026-12-13T100000.01.log"
            events = [
                {
                    "timestamp": "2026-12-13T10:05:00Z",
                    "event": "CommunityGoal",
                    "CurrentGoals": [
                        {
                            "CGID": 555,
                            "Title": "Offline Test CG",
                            "SystemName": "Shinrarta Dezhra",
                            "MarketName": "Jameson Memorial",
                            "Expiry": "2026-12-22T06:00:00Z",
                            "IsComplete": False,
                            "CurrentTotal": 42000,
                            "NumContributors": 150,
                            "PlayerContribution": 720,
                            "PlayerPercentileBand": 50,
                            "TierReached": "Tier 2",
                            "TopTier": {"Name": "Tier 4", "Bonus": ""},
                        }
                    ],
                }
            ]
            jpath.write_text("\n".join(json.dumps(e) for e in events) + "\n", encoding="utf-8")

            tracker = bgs_powerplay.BgsPowerplayTracker()
            tracker.seed_from_journal_dir(tmp)
            with patch("urllib.request.urlopen", side_effect=OSError("offline")):
                tracker.refresh_community_goals(force=True, async_fetch=False)

            snap = tracker.get_state_snapshot()["community_goals"]
            self.assertEqual(snap["source"], "journal")
            self.assertEqual(snap["active_count"], 1)
            self.assertEqual(snap["enrolled_count"], 1)
            self.assertEqual(snap["goals"][0]["system"], "Shinrarta Dezhra")
            self.assertEqual(snap["goals"][0]["player_contribution"], 720)

    def test_extension_actions_refresh_and_plot_cg_course(self):
        ext = load_bundled_extension("elite_dangerous")
        self.assertIsNotNone(ext)
        fake_payload = {
            "activeInitiatives": [
                {
                    "id": 777,
                    "title": "Alliance Trade Drive",
                    "starsystem_name": "Alioth",
                    "market_name": "Irkutsk",
                    "activityType": "Trade",
                    "objective": "Deliver machinery.",
                    "expiry": "2026-12-20T06:00:00Z",
                    "qty": 1000,
                    "target_qty": 10000,
                    "contributors": 50,
                    "tier": 1,
                    "max_tier": 4,
                }
            ]
        }
        fake_resp = io.BytesIO(json.dumps(fake_payload).encode("utf-8"))
        fake_cm = MagicMock()
        fake_cm.__enter__.return_value = fake_resp
        fake_cm.__exit__.return_value = False

        with patch("urllib.request.urlopen", return_value=fake_cm):
            ref_res = ext.handle_bridge_action("refresh_community_goals", {})
        self.assertTrue(ref_res["success"])
        self.assertEqual(ref_res["community_goals"]["active_count"], 1)
        self.assertEqual(ref_res["community_goals"]["goals"][0]["system"], "Alioth")

        with patch.object(
            ext,
            "_plot_system_in_galaxy_map",
            return_value={"success": True, "ok": True, "status": "executed", "system": "Alioth", "message": "Plotting course to Alioth..."},
        ) as mock_plot:
            plot_res = ext.handle_bridge_action("plot_cg_course", {"system": "Alioth"}, game_manager=MagicMock())
        self.assertTrue(plot_res["success"])
        self.assertEqual(plot_res["ext_action"], "plot_cg_course")
        self.assertEqual(plot_res["system"], "Alioth")
        mock_plot.assert_called_once()

    def test_cg_card_is_in_missions_tab_in_bridge_and_companion(self):
        panel_html = (ED_MODULE_DIR / "panel.html").read_text(encoding="utf-8")
        p_tab = panel_html.index('<div id="pane-missions"')
        p_active = panel_html.index('id="missionsActiveCard"', p_tab)
        p_ms = panel_html.index('id="massacreStackDetails"', p_tab)
        p_cg = panel_html.index('id="bgsCommunityGoalsCard"', p_tab)
        self.assertLess(p_active, p_ms)
        self.assertLess(p_ms, p_cg)
        self.assertIn("data-cg-plot=", panel_html)

        comp_html = (ED_MODULE_DIR / "companion.html").read_text(encoding="utf-8")
        c_tab = comp_html.index('<section id="pane-missions"')
        c_active = comp_html.index('id="phoneMissionsCard"', c_tab)
        c_ms = comp_html.index('id="phoneMassacreStackDetails"', c_tab)
        c_cg = comp_html.index('id="phoneCgCard"', c_tab)
        self.assertLess(c_active, c_ms)
        self.assertLess(c_ms, c_cg)
        self.assertIn("data-cg-plot=", comp_html)


if __name__ == "__main__":
    unittest.main()
