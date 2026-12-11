import json
import os
import re
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


class TestEliteWorkOrderD(unittest.TestCase):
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

    def test_statistics_codex_ranks_monotonicity_deltas_and_backward_compat(self):
        from assets.game_modules.elite_dangerous.journal_indexer import JournalIndexer

        with tempfile.TemporaryDirectory() as tmp:
            db_path = os.path.join(tmp, "history.db")
            jdir = os.path.join(tmp, "journals")
            indexer = JournalIndexer(db_path=db_path, journal_dir=jdir)
            try:
                # 1. Backward compatibility BEFORE any Statistics event: exact local counts
                indexer.process_live_event("LoadGame", {
                    "event": "LoadGame",
                    "timestamp": "2026-11-10T10:00:00Z",
                    "ShipID": 7,
                    "Ship": "krait_mkii",
                    "ShipName": "NSS Venture",
                })
                indexer.process_live_event("FSDJump", {
                    "event": "FSDJump",
                    "timestamp": "2026-11-10T10:05:00Z",
                    "StarSystem": "Sol",
                    "JumpDist": 42.5,
                })
                compat_stats = indexer.get_stats()
                self.assertTrue(compat_stats["success"])
                self.assertFalse(compat_stats["has_frontier_stats"])
                self.assertEqual(compat_stats["total_jumps"], 1)
                self.assertEqual(compat_stats["local_jumps"], 1)
                self.assertEqual(compat_stats["total_distance_ly"], 42.5)
                self.assertEqual(compat_stats["frontier_codex"], {})
                self.assertEqual(compat_stats["commander_ranks"], [])

                # 2. Ingest Frontier Statistics, Rank (including Elite I-V & Navy), and Progress
                stats_v1 = {
                    "event": "Statistics",
                    "timestamp": "2026-12-01T12:00:00Z",
                    "Bank_Account": {"Current_Wealth": 1_250_000_000, "Spent_On_Ships": 400_000_000, "Insurance_Claims": 2},
                    "Combat": {"Bounties_Claimed": 500, "Bounty_Hunting_Profit": 85_000_000, "Combat_Bonds": 120},
                    "Exploration": {"Systems_Visited": 2100, "Total_Hyperspace_Jumps": 3500, "Total_Hyperspace_Distance": 110_000.0, "Greatest_Distance_From_Start": 26_000.0, "Exploration_Profits": 320_000_000},
                    "Exobiology": {"Organic_Species_Encountered": 45, "Organic_Data_Profits": 980_000_000, "First_Logged": 18},
                    "Trading": {"Market_Profits": 150_000_000, "Markets_Traded_With": 92},
                    "Mining": {"Quantity_Mined": 4200, "Mining_Profits": 210_000_000},
                }
                indexer.process_live_event("Statistics", stats_v1)
                indexer.process_live_event("Rank", {
                    "event": "Rank",
                    "timestamp": "2026-12-01T12:00:01Z",
                    "Combat": 6,         # Dangerous
                    "Trade": 9,          # Elite I
                    "Explore": 13,       # Elite V
                    "Soldier": 3,        # Soldier
                    "Exobiologist": 8,   # Elite
                    "Empire": 12,        # Duke
                    "Federation": 12,    # Rear Admiral
                    "CQC": 1,
                })
                indexer.process_live_event("Progress", {
                    "event": "Progress",
                    "timestamp": "2026-12-01T12:00:02Z",
                    "Combat": 55,
                    "Trade": 12,
                    "Explore": 100,
                    "Soldier": 40,
                    "Exobiologist": 25,
                    "Empire": 88,
                    "Federation": 64,
                    "CQC": 10,
                })

                # Older Statistics event MUST NOT overwrite newer snapshot (monotonicity guard)
                indexer.process_live_event("Statistics", {
                    "event": "Statistics",
                    "timestamp": "2025-01-01T00:00:00Z",
                    "Exploration": {"Total_Hyperspace_Jumps": 99, "Total_Hyperspace_Distance": 500.0},
                })
                s_cur = indexer.get_stats()
                self.assertTrue(s_cur["has_frontier_stats"])
                self.assertEqual(s_cur["total_jumps"], 3500)
                self.assertEqual(s_cur["frontier_codex"]["Bank_Account"]["Current_Wealth"], 1_250_000_000)
                self.assertEqual(s_cur["frontier_codex"]["Exobiology"]["Organic_Data_Profits"], 980_000_000)
                self.assertEqual(s_cur["frontier_codex"]["Mining"]["Mining_Profits"], 210_000_000)

                rank_map = {r["key"]: r for r in s_cur["commander_ranks"]}
                self.assertEqual(rank_map["Combat"]["rank_name"], "Dangerous")
                self.assertEqual(rank_map["Trade"]["rank_name"], "Elite I")
                self.assertEqual(rank_map["Explore"]["rank_name"], "Elite V")
                self.assertEqual(rank_map["Exobiologist"]["rank_name"], "Elite")
                self.assertEqual(rank_map["Soldier"]["rank_name"], "Soldier")
                self.assertEqual(rank_map["Empire"]["rank_name"], "Duke")
                self.assertEqual(rank_map["Federation"]["rank_name"], "Rear Admiral")
                self.assertEqual(rank_map["Federation"]["progress_pct"], 64)

                # 3. Post-Statistics live delta accumulation (FSDJump + Bounty after frontier_stats_ts)
                indexer.process_live_event("FSDJump", {
                    "event": "FSDJump",
                    "timestamp": "2026-12-01T12:15:00Z",
                    "StarSystem": "Achenar",
                    "JumpDist": 30.0,
                })
                indexer.process_live_event("Bounty", {
                    "event": "Bounty",
                    "timestamp": "2026-12-01T12:20:00Z",
                    "VictimFaction": "Pirates",
                    "TotalReward": 500_000,
                })
                s_delta = indexer.get_stats()
                self.assertEqual(s_delta["total_jumps"], 3501)
                self.assertEqual(s_delta["total_distance_ly"], 110_030.0)
                self.assertEqual(s_delta["total_bounties"], 501)
                self.assertEqual(s_delta["total_bounty_credits"], 85_500_000)

                # Subsequent newer Statistics resets deltas cleanly to 0
                indexer.process_live_event("Statistics", {
                    "event": "Statistics",
                    "timestamp": "2026-12-01T13:00:00Z",
                    "Exploration": {"Total_Hyperspace_Jumps": 3505, "Total_Hyperspace_Distance": 110_200.0, "Systems_Visited": 2102},
                    "Combat": {"Bounties_Claimed": 502, "Bounty_Hunting_Profit": 86_000_000},
                })
                s_reset = indexer.get_stats()
                self.assertEqual(s_reset["total_jumps"], 3505)
                self.assertEqual(s_reset["total_bounties"], 502)

                # query_history("codex")
                codex_q = indexer.query_history("codex")
                self.assertTrue(codex_q["success"])
                self.assertTrue(codex_q["has_frontier_stats"])
                self.assertEqual(codex_q["total_jumps"], 3505)
            finally:
                indexer.stop()

    def test_backfill_on_preindexed_db_and_monthly_rollups_no_double_counting(self):
        from assets.game_modules.elite_dangerous.journal_indexer import JournalIndexer

        with tempfile.TemporaryDirectory() as tmp:
            db_path = os.path.join(tmp, "history.db")
            jdir = Path(tmp) / "journals"
            jdir.mkdir()

            jfile = jdir / "Journal.2026-12-05T100000.01.log"
            events = [
                {"event": "LoadGame", "timestamp": "2026-12-05T10:00:00Z", "ShipID": 9, "Ship": "anaconda", "ShipName": "Wayfarer"},
                {"event": "Statistics", "timestamp": "2026-12-05T10:01:00Z", "Exploration": {"Total_Hyperspace_Jumps": 1000, "Total_Hyperspace_Distance": 25000.0, "Systems_Visited": 400}},
                {"event": "Rank", "timestamp": "2026-12-05T10:01:01Z", "Explore": 8, "Combat": 4, "Trade": 7, "Soldier": 2, "Exobiologist": 5, "Empire": 6, "Federation": 4},
                {"event": "Progress", "timestamp": "2026-12-05T10:01:02Z", "Explore": 10, "Combat": 80, "Trade": 95, "Soldier": 50, "Exobiologist": 60, "Empire": 33, "Federation": 22},
                {"event": "FSDJump", "timestamp": "2026-12-05T10:10:00Z", "StarSystem": "Colonia", "JumpDist": 55.0},
                {"event": "Docked", "timestamp": "2026-12-05T10:15:00Z", "StationName": "Jaques Station", "StarSystem": "Colonia"},
                {"event": "Bounty", "timestamp": "2026-12-05T10:20:00Z", "VictimFaction": "Raiders", "TotalReward": 200_000},
                {"event": "ScanOrganic", "timestamp": "2026-12-05T10:25:00Z", "ScanType": "Analyse", "Genus_Localised": "Stratum", "Species_Localised": "Stratum Tectonicas"},
            ]
            raw_bytes = ("\n".join(json.dumps(e) for e in events) + "\n").encode("utf-8")
            jfile.write_bytes(raw_bytes)

            # Simulate a pre-Work-Order-D DB where indexed_files is already at EOF,
            # systems/meta already have local counts = 1 jump, WITHOUT frontier_* or monthly_rollups_v1!
            pre_conn = sqlite3.connect(db_path)
            pre_conn.executescript(
                """
                CREATE TABLE indexed_files (filename TEXT PRIMARY KEY, byte_offset INTEGER, file_size INTEGER, mtime REAL);
                CREATE TABLE systems (name TEXT PRIMARY KEY, visits INTEGER DEFAULT 0, first_visit TEXT, last_visit TEXT, allegiance TEXT, economy TEXT);
                CREATE TABLE stations (station_key TEXT PRIMARY KEY, station_name TEXT, system_name TEXT, station_type TEXT, docks INTEGER DEFAULT 0, first_dock TEXT, last_dock TEXT);
                CREATE TABLE ships (ship_id INTEGER PRIMARY KEY, ship_type TEXT, ship_name TEXT, ship_ident TEXT, jumps INTEGER DEFAULT 0, distance_ly REAL DEFAULT 0.0, bounties_claimed INTEGER DEFAULT 0, bounty_credits INTEGER DEFAULT 0, last_used TEXT);
                CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
                """
            )
            st = jfile.stat()
            pre_conn.execute("INSERT INTO indexed_files VALUES (?, ?, ?, ?)", (jfile.name, len(raw_bytes), len(raw_bytes), st.st_mtime))
            pre_conn.execute("INSERT INTO systems VALUES ('Colonia', 1, '2026-12-05T10:10:00Z', '2026-12-05T10:10:00Z', '', '')")
            pre_conn.execute("INSERT INTO ships VALUES (9, 'anaconda', 'Wayfarer', '', 1, 55.0, 1, 200000, '2026-12-05T10:20:00Z')")
            pre_conn.execute("INSERT INTO meta VALUES ('total_jumps', '1')")
            pre_conn.execute("INSERT INTO meta VALUES ('total_distance_ly', '55.0')")
            pre_conn.commit()
            pre_conn.close()

            indexer = JournalIndexer(db_path=db_path, journal_dir=str(jdir))
            try:
                cu = indexer.catch_up()
                self.assertEqual(cu["files_scanned"], 0)  # skipped already-indexed file!
                stats = indexer.get_stats()

                # Local totals must NOT double-count (stays 1)
                self.assertEqual(stats["local_jumps"], 1)
                # Backfilled Statistics (1000) + 1 jump strictly after 10:01:00Z = 1001!
                self.assertTrue(stats["has_frontier_stats"])
                self.assertEqual(stats["total_jumps"], 1001)
                self.assertEqual(stats["total_distance_ly"], 25055.0)
                self.assertEqual(len(stats["commander_ranks"]), 7)

                # Backfilled monthly rollups must reflect the 2026-12 events cleanly
                self.assertEqual(len(stats["monthly_summaries"]), 1)
                m = stats["monthly_summaries"][0]
                self.assertEqual(m["month_ym"], "2026-12")
                self.assertEqual(m["jumps"], 1)
                self.assertEqual(m["docks"], 1)
                self.assertEqual(m["bounties"], 1)
                self.assertEqual(m["exobio_scans"], 1)
                self.assertEqual(m["top_systems"], [{"name": "Colonia", "visits": 1}])
                self.assertEqual(m["favorite_ships"], [{"name": "Wayfarer", "jumps": 1}])

                # Top Systems & Top Ships
                self.assertEqual(stats["top_systems"][0]["name"], "Colonia")
                self.assertEqual(stats["top_ships"][0]["ship_name"], "Wayfarer")

                # Second catch_up must NOT double count monthly rollups!
                indexer.catch_up()
                m2 = indexer.get_monthly_summaries(limit=6)[0]
                self.assertEqual(m2["jumps"], 1)

                # query_history("monthly")
                mq = indexer.query_history("monthly", target="2026-12")
                self.assertTrue(mq["success"])
                self.assertEqual(len(mq["items"]), 1)
                self.assertEqual(mq["items"][0]["jumps"], 1)
            finally:
                indexer.stop()

    def test_extension_refresh_triggers_catchup_and_career_ui_relocation(self):
        from assets.game_modules.elite_dangerous.extension import EliteDangerousExtension
        from assets.game_modules.elite_dangerous.journal_indexer import JournalIndexer

        with tempfile.TemporaryDirectory() as tmp:
            gm = self._make_game_manager(os.path.join(tmp, "games"))
            jdir = Path(tmp) / "journals"
            jdir.mkdir()
            db_path = os.path.join(tmp, "history.db")

            indexer = JournalIndexer(db_path=db_path, journal_dir=str(jdir))
            ext = EliteDangerousExtension()
            ext.game_manager = gm
            ext.journal_indexer = indexer
            try:
                # Initially empty; write a new journal file AFTER indexer init (without restarting)
                jfile = jdir / "Journal.2026-12-07T090000.01.log"
                jfile.write_text(
                    "\n".join(json.dumps(e) for e in (
                        {"event": "Statistics", "timestamp": "2026-12-07T09:00:00Z", "Exploration": {"Total_Hyperspace_Jumps": 777, "Systems_Visited": 250}},
                        {"event": "Rank", "timestamp": "2026-12-07T09:00:01Z", "Explore": 10},
                        {"event": "Progress", "timestamp": "2026-12-07T09:00:02Z", "Explore": 44},
                    )) + "\n",
                    encoding="utf-8",
                )

                res = ext.handle_bridge_action("get_commander_history_stats", {}, game_manager=gm)
                self.assertTrue(res["success"])
                self.assertEqual(res["ext_action"], "get_commander_history_stats")
                self.assertTrue(res["has_frontier_stats"])
                self.assertEqual(res["total_jumps"], 777)
                self.assertIn("frontier_codex", res)
                self.assertIn("commander_ranks", res)
                self.assertIn("monthly_summaries", res)
                self.assertIn("top_systems", res)
                self.assertIn("top_ships", res)
                self.assertEqual(res["commander_ranks"][0]["rank_name"], "Elite II")
            finally:
                ext.stop()
                indexer.stop()

        # Structural UI & module.json verification
        mod = json.loads((REPO_ROOT / "assets/game_modules/elite_dangerous/module.json").read_text(encoding="utf-8"))
        aliases = mod.get("panel_tab_aliases", {})
        for al in ("career", "commander", "cmdr", "history", "stats", "missions", "massacre", "reputation", "ranks", "codex"):
            self.assertEqual(aliases.get(al), ["career", "Career"])
        self.assertEqual([t["id"] for t in mod.get("companion_tabs", [])], ["controls", "inventory", "plotter", "projects", "piracy", "career"])

        panel_html = (REPO_ROOT / "assets/game_modules/elite_dangerous/panel.html").read_text(encoding="utf-8")
        companion_html = (REPO_ROOT / "assets/game_modules/elite_dangerous/companion.html").read_text(encoding="utf-8")

        p_tabs = re.findall(r'class="icarus-tab-btn[^"]*"\s+data-tab="([^"]+)"', panel_html)
        c_tabs = re.findall(r'class="subtab-btn[^"]*"\s+data-subtab="([^"]+)"', companion_html)
        self.assertEqual(len(p_tabs), 10)
        self.assertEqual(len(c_tabs), 11)
        self.assertEqual(p_tabs[-3:], ["bgs_pp", "piracy", "career"])
        self.assertEqual(c_tabs[-4:], ["bgs_pp", "piracy", "career", "chatter"])

        # Inspect isolated panes in panel.html
        p_ship = panel_html.split('id="pane-ship"', 1)[1].split('id="pane-system"', 1)[0]
        p_bgs = panel_html.split('id="pane-bgs_pp"', 1)[1].split('id="pane-career"', 1)[0]
        p_career = panel_html.split('id="pane-career"', 1)[1].split('<!-- === END CAREER TAB === -->', 1)[0]
        self.assertNotIn("Commander Career History", p_ship)
        self.assertNotIn("Superpower Reputation", p_ship)
        self.assertNotIn("massacreStackDetails", p_bgs)
        self.assertIn("massacreStackDetails", p_career)
        self.assertIn("careerStatsCard", p_career)
        self.assertIn("careerRanksCard", p_career)
        self.assertIn("Superpower Reputation", p_career)
        self.assertIn("switchPanelTab('career'", panel_html)

        # Inspect isolated panes in companion.html
        c_ship = companion_html.split('id="pane-ship"', 1)[1].split('id="pane-cargo"', 1)[0]
        c_bgs = companion_html.split('id="pane-bgs_pp"', 1)[1].split('id="pane-career"', 1)[0]
        c_career = companion_html.split('id="pane-career"', 1)[1].split('<!-- === END CAREER TAB === -->', 1)[0]
        self.assertNotIn("Commander Career History", c_ship)
        self.assertNotIn("Superpower Reputation", c_ship)
        self.assertNotIn("phoneMassacreStackDetails", c_bgs)
        self.assertIn("phoneMassacreStackDetails", c_career)
        self.assertIn("phoneCareerStatsCard", c_career)
        self.assertIn("phoneCareerRanksCard", c_career)
        self.assertIn("Superpower Reputation", c_career)
        self.assertIn("switchSubTab('career'", companion_html)

        # Voice tab routing via GameEngine
        from core.game_engine import GameEngine

        with tempfile.TemporaryDirectory() as tmp:
            prof_path = Path(tmp) / "games.json"
            prof_path.write_text(
                json.dumps({
                    "active_profile": "elite_dangerous_64",
                    "game_mode_enabled": True,
                    "profiles": {
                        "elite_dangerous_64": {
                            "display_name": "Elite Dangerous",
                            "keybinds": {},
                        }
                    },
                }),
                encoding="utf-8",
            )
            mock_eng = MagicMock()
            ge = GameEngine(profiles_path=str(prof_path), engine=mock_eng)
            ge.chitchat_manager.stop()
            ge.set_game_mode(True, user_explicit=True)
            try:
                for phrase in (
                    "career tab",
                    "open my stats panel",
                    "show ranks panel",
                    "switch to codex screen",
                    "massacre tab",
                    "commander screen",
                    "cmdr tab",
                    "history panel",
                    "missions screen",
                    "reputation tab",
                ):
                    res = ge.intercept_voice_turn(phrase)
                    self.assertTrue(res.handled, f"Expected voice match for '{phrase}'")
                    self.assertEqual(res.action_type, "panel_switch_tab")
                    self.assertEqual(res.details["tab"], "career")
            finally:
                ge.stop()


if __name__ == "__main__":
    unittest.main()
