import json
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


class TestEliteWorkOrderA(unittest.TestCase):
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

    def test_exobiology_multipoint_distance_and_first_footfall_bonus(self):
        from assets.game_modules.elite_dangerous.callouts import EliteCalloutsEngine
        from assets.game_modules.elite_dangerous.journal_indexer import JournalIndexer

        with tempfile.TemporaryDirectory() as tmp:
            gm = self._make_game_manager(os.path.join(tmp, "games"))
            indexer = JournalIndexer(
                db_path=os.path.join(tmp, "history.db"),
                journal_dir=os.path.join(tmp, "journals"),
            )
            try:
                emitted = []
                now_val = [100.0]
                eng = EliteCalloutsEngine(
                    game_manager=gm,
                    journal_indexer=indexer,
                    callout_dispatcher=lambda p: emitted.append(p),
                    clock=lambda: now_val[0],
                )

                # Scan body with WasFootfalled=False (First Footfall eligible -> 5x)
                eng.handle_telemetry_event(
                    "elite_dangerous",
                    "Scan",
                    {
                        "event": "Scan",
                        "StarSystem": "Flyooe Eohn AB-C d1",
                        "BodyName": "Flyooe Eohn AB-C d1 2 a",
                        "BodyID": 7,
                        "Radius": 1_000_000.0,
                        "PlanetClass": "Rocky body",
                        "WasFootfalled": False,
                    },
                )

                # Sample 1 at (10.00, 20.00)
                eng.handle_telemetry_event(
                    "elite_dangerous",
                    "StatusUpdate",
                    {"event": "StatusUpdate", "Latitude": 10.0, "Longitude": 20.0, "PlanetRadius": 1_000_000.0},
                )
                eng.handle_telemetry_event(
                    "elite_dangerous",
                    "ScanOrganic",
                    {
                        "event": "ScanOrganic",
                        "ScanType": "Log",
                        "Genus_Localised": "Stratum",
                        "Species_Localised": "Stratum Tectonicas",
                        "Body": 7,
                    },
                )
                self.assertEqual(len(emitted), 0)

                # Move >500m from Sample 1 to (10.05, 20.00) -> clears for Sample 2
                now_val[0] += 5.0
                eng.handle_telemetry_event(
                    "elite_dangerous",
                    "StatusUpdate",
                    {"event": "StatusUpdate", "Latitude": 10.05, "Longitude": 20.0},
                )
                self.assertEqual(len(emitted), 1)
                self.assertIn("sample 2", emitted[0]["text"].lower())

                # Take Sample 2 at (10.05, 20.00)
                eng.handle_telemetry_event(
                    "elite_dangerous",
                    "ScanOrganic",
                    {
                        "event": "ScanOrganic",
                        "ScanType": "Sample",
                        "Genus_Localised": "Stratum",
                        "Species_Localised": "Stratum Tectonicas",
                        "Body": 7,
                    },
                )
                self.assertEqual(len(eng._active_sample["samples"]), 2)

                # Move back near Sample 1 at (10.005, 20.00): >785m from Sample 2, <90m from Sample 1!
                # MUST NOT clear because Sample 1 is still preserved in samples list.
                now_val[0] += 5.0
                eng.handle_telemetry_event(
                    "elite_dangerous",
                    "StatusUpdate",
                    {"event": "StatusUpdate", "Latitude": 10.005, "Longitude": 20.0},
                )
                self.assertEqual(len(emitted), 1)

                # Move to (10.10, 20.00): >870m from Sample 2 and >1745m from Sample 1 -> clears for Sample 3
                now_val[0] += 5.0
                eng.handle_telemetry_event(
                    "elite_dangerous",
                    "StatusUpdate",
                    {"event": "StatusUpdate", "Latitude": 10.10, "Longitude": 20.0},
                )
                self.assertEqual(len(emitted), 2)
                self.assertIn("sample 3", emitted[1]["text"].lower())

                # Analyse -> 5 * 19.0M = 95.0M Cr with First Footfall bonus
                now_val[0] += 5.0
                eng.handle_telemetry_event(
                    "elite_dangerous",
                    "ScanOrganic",
                    {
                        "event": "ScanOrganic",
                        "timestamp": "2026-12-07T10:00:00Z",
                        "ScanType": "Analyse",
                        "Genus_Localised": "Stratum",
                        "Species_Localised": "Stratum Tectonicas",
                        "Body": 7,
                    },
                )
                self.assertEqual(len(emitted), 3)
                self.assertIn("95.1m cr", emitted[2]["text"].lower())
                self.assertIn("first footfall bonus", emitted[2]["text"].lower())
                self.assertIsNone(eng._active_sample)

                # Verify LeaveBody and species switch reset active sample list
                eng.handle_telemetry_event(
                    "elite_dangerous",
                    "ScanOrganic",
                    {"event": "ScanOrganic", "ScanType": "Log", "Genus_Localised": "Stratum", "Species_Localised": "Stratum Tectonicas", "Body": 7},
                )
                self.assertIsNotNone(eng._active_sample)
                eng.handle_telemetry_event("elite_dangerous", "LeaveBody", {"event": "LeaveBody"})
                self.assertIsNone(eng._active_sample)

                # Footfalled body (WasFootfalled=True) -> base payout only, no bonus mention
                now_val[0] += 10.0
                eng.handle_telemetry_event(
                    "elite_dangerous",
                    "Scan",
                    {
                        "event": "Scan",
                        "StarSystem": "Sol",
                        "BodyName": "Sol 3",
                        "BodyID": 3,
                        "Radius": 1_000_000.0,
                        "WasFootfalled": True,
                    },
                )
                eng.handle_telemetry_event(
                    "elite_dangerous",
                    "ScanOrganic",
                    {
                        "event": "ScanOrganic",
                        "timestamp": "2026-12-07T10:05:00Z",
                        "ScanType": "Analyse",
                        "Genus_Localised": "Stratum",
                        "Species_Localised": "Stratum Tectonicas",
                        "Body": 3,
                    },
                )
                self.assertEqual(len(emitted), 4)
                self.assertIn("19.0m cr", emitted[3]["text"].lower())
                self.assertNotIn("first footfall bonus", emitted[3]["text"].lower())
            finally:
                indexer.stop()

    def test_journal_indexer_unsold_data_persistence_and_resets(self):
        from assets.game_modules.elite_dangerous.journal_indexer import (
            JournalIndexer,
            estimate_carto_body_value,
        )

        with tempfile.TemporaryDirectory() as tmp:
            db_path = os.path.join(tmp, "history.db")
            jdir = os.path.join(tmp, "journals")
            indexer = JournalIndexer(db_path=db_path, journal_dir=jdir)
            try:
                indexer.process_live_event("Location", {"event": "Location", "timestamp": "2026-12-07T10:00:00Z", "StarSystem": "Pleiades Sector AB-W b2-4"})
                scan_ev = {
                    "event": "Scan",
                    "timestamp": "2026-12-07T10:01:00Z",
                    "StarSystem": "Pleiades Sector AB-W b2-4",
                    "BodyName": "Pleiades Sector AB-W b2-4 1",
                    "BodyID": 4,
                    "PlanetClass": "Earthlike body",
                    "WasDiscovered": False,
                    "WasFootfalled": False,
                }
                expected_fss = estimate_carto_body_value(scan_ev, dss_mapped=False)
                expected_dss = estimate_carto_body_value(scan_ev, dss_mapped=True)
                self.assertGreater(expected_dss, expected_fss)

                indexer.process_live_event("Scan", scan_ev)
                # Duplicate Scan of same body must not double count
                indexer.process_live_event("Scan", {**scan_ev, "timestamp": "2026-12-07T10:01:05Z"})
                u1 = indexer.get_unsold_data()
                self.assertEqual(u1["unsold_carto_cr"], expected_fss)
                self.assertEqual(u1["unsold_carto_bodies"], 1)

                # DSS upgrade delta
                indexer.process_live_event(
                    "SAAScanComplete",
                    {
                        "event": "SAAScanComplete",
                        "timestamp": "2026-12-07T10:02:00Z",
                        "StarSystem": "Pleiades Sector AB-W b2-4",
                        "BodyName": "Pleiades Sector AB-W b2-4 1",
                        "BodyID": 4,
                    },
                )
                u2 = indexer.get_unsold_data()
                self.assertEqual(u2["unsold_carto_cr"], expected_dss)
                self.assertEqual(u2["unsold_carto_bodies"], 1)

                # Exobiology Analyse on unfootfalled body -> 5 * 19,010,800 = 95,054,000 Cr
                indexer.process_live_event(
                    "ScanOrganic",
                    {
                        "event": "ScanOrganic",
                        "timestamp": "2026-12-07T10:03:00Z",
                        "ScanType": "Analyse",
                        "Genus_Localised": "Stratum",
                        "Species_Localised": "Stratum Tectonicas",
                        "Body": 4,
                    },
                )
                u3 = indexer.get_unsold_data()
                self.assertEqual(u3["unsold_exobio_cr"], 19_010_800 * 5)
                self.assertEqual(u3["unsold_exobio_count"], 1)
                self.assertEqual(u3["unsold_total_cr"], expected_dss + (19_010_800 * 5))
            finally:
                indexer.stop()

            # Reconnect / reopen DB and verify persistence
            indexer2 = JournalIndexer(db_path=db_path, journal_dir=jdir)
            try:
                stats = indexer2.get_stats()
                self.assertEqual(stats["unsold_carto_cr"], expected_dss)
                self.assertEqual(stats["unsold_exobio_cr"], 19_010_800 * 5)

                # Selective reset: SellExplorationData wipes only carto, keeps exobio
                indexer2.process_live_event(
                    "SellExplorationData",
                    {"event": "SellExplorationData", "timestamp": "2026-12-07T10:10:00Z"},
                )
                u_after_carto = indexer2.get_unsold_data()
                self.assertEqual(u_after_carto["unsold_carto_cr"], 0)
                self.assertEqual(u_after_carto["unsold_carto_bodies"], 0)
                self.assertEqual(u_after_carto["unsold_exobio_cr"], 19_010_800 * 5)

                # Add another carto body, then SellOrganicData wipes only exobio
                indexer2.process_live_event(
                    "Scan",
                    {
                        "event": "Scan",
                        "timestamp": "2026-12-07T10:12:00Z",
                        "StarSystem": "Sol",
                        "BodyName": "Sol 3",
                        "BodyID": 3,
                        "PlanetClass": "Earthlike body",
                    },
                )
                indexer2.process_live_event(
                    "SellOrganicData",
                    {"event": "SellOrganicData", "timestamp": "2026-12-07T10:13:00Z"},
                )
                u_after_exo = indexer2.get_unsold_data()
                self.assertEqual(u_after_exo["unsold_exobio_cr"], 0)
                self.assertEqual(u_after_exo["unsold_exobio_count"], 0)
                self.assertEqual(u_after_exo["unsold_carto_cr"], 270_000)

                # Add exobio again, then Died wipes BOTH to 0
                indexer2.process_live_event(
                    "ScanOrganic",
                    {
                        "event": "ScanOrganic",
                        "timestamp": "2026-12-07T10:14:00Z",
                        "ScanType": "Analyse",
                        "Genus_Localised": "Bacterium",
                        "Species_Localised": "Bacterium Aurasus",
                        "WasFootfalled": True,
                    },
                )
                self.assertGreater(indexer2.get_unsold_data()["unsold_exobio_cr"], 0)
                indexer2.process_live_event("Died", {"event": "Died", "timestamp": "2026-12-07T10:15:00Z"})
                u_after_died = indexer2.get_unsold_data()
                self.assertEqual(u_after_died["unsold_carto_cr"], 0)
                self.assertEqual(u_after_died["unsold_carto_bodies"], 0)
                self.assertEqual(u_after_died["unsold_exobio_cr"], 0)
                self.assertEqual(u_after_died["unsold_exobio_count"], 0)
                self.assertEqual(u_after_died["unsold_total_cr"], 0)
            finally:
                indexer2.stop()

    def test_voice_fast_path_tab_regex_new_aliases(self):
        from core.game_engine import GameEngine

        with tempfile.TemporaryDirectory() as tmpdir:
            prof_path = Path(tmpdir) / "games.json"
            prof_path.write_text(
                json.dumps(
                    {
                        "active_profile": "elite_dangerous_64",
                        "game_mode_enabled": True,
                        "profiles": {
                            "elite_dangerous_64": {
                                "display_name": "Elite Dangerous",
                                "keybinds": {},
                            }
                        },
                    }
                ),
                encoding="utf-8",
            )
            mock_eng = MagicMock()
            ge = GameEngine(profiles_path=str(prof_path), engine=mock_eng)
            ge.chitchat_manager.stop()
            ge.set_game_mode(True, user_explicit=True)
            try:
                cases = (
                    ("materials panel", "materials"),
                    ("open the materials tab", "materials"),
                    ("engineering panel", "engineering"),
                    ("bgs panel", "bgs_pp"),
                    ("show powerplay tab", "bgs_pp"),
                    ("switch to power play screen", "bgs_pp"),
                    ("factions panel", "bgs_pp"),
                    ("shopping panel", "shopping"),
                    ("open wishlist tab", "shopping"),
                    ("shopping list panel", "shopping"),
                    ("cart screen", "shopping"),
                )
                for phrase, expected_tab in cases:
                    mock_eng.notify.reset_mock()
                    res = ge.intercept_voice_turn(phrase)
                    self.assertTrue(res.handled, f"Expected handled for '{phrase}'")
                    self.assertEqual(res.action_type, "panel_switch_tab")
                    self.assertEqual(res.details["tab"], expected_tab, f"Mismatch for '{phrase}'")
                    mock_eng.notify.assert_called_once_with(
                        "panel_switch_tab",
                        {"game_id": "elite_dangerous_64", "tab": expected_tab},
                    )
            finally:
                ge.stop()

    def test_construction_ship_loads_helper(self):
        from assets.game_modules.elite_dangerous.extension import compute_construction_ship_loads

        self.assertIsNone(compute_construction_ship_loads(1000, 0))
        self.assertIsNone(compute_construction_ship_loads(1000, -10))
        self.assertIsNone(compute_construction_ship_loads(1000, None))
        self.assertEqual(compute_construction_ship_loads(0, 720), 0)
        self.assertEqual(compute_construction_ship_loads(-5, 720), 0)
        self.assertEqual(compute_construction_ship_loads(720, 720), 1)
        self.assertEqual(compute_construction_ship_loads(1440, 720), 2)
        self.assertEqual(compute_construction_ship_loads(721, 720), 2)
        self.assertEqual(compute_construction_ship_loads(1, 784), 1)

    def test_panel_and_companion_ui_parity_and_csp_compliance(self):
        panel_html = (REPO_ROOT / "assets/game_modules/elite_dangerous/panel.html").read_text(encoding="utf-8")
        companion_html = (REPO_ROOT / "assets/game_modules/elite_dangerous/companion.html").read_text(encoding="utf-8")

        # Exact 10-tab desktop / 11-tab companion layout (Piracy tab added after Career)
        panel_tabs = re.findall(r'class="icarus-tab-btn[^"]*"\s+data-tab="([^"]+)"', panel_html)
        companion_tabs = re.findall(r'class="subtab-btn[^"]*"\s+data-subtab="([^"]+)"', companion_html)
        self.assertEqual(len(panel_tabs), 10)
        self.assertEqual(len(companion_tabs), 11)

        # Fuel badge uses star_class (not star_type)
        self.assertIn("String(h.star_class || '')", panel_html)
        self.assertNotIn("['K', 'G', 'B', 'F', 'O', 'A', 'M'].some((c) => star.toUpperCase()", panel_html)

        # Key Work Order A UI hooks present
        for tok in (
            "chkAutoSwitchTabs",
            "unsoldRiskBox",
            "constructionMarketBanner",
            "shipCargoDetails",
            "shipCarrierDetails",
            "shipStoredModDetails",
            "careerRanksCard",
            "careerStatsCard",
            "routeBookmarksDetails",
            "45000",
        ):
            self.assertIn(tok, panel_html)

        for tok in (
            "chkPhoneAutoSwitch",
            "phoneConstructionMarketBanner",
            "phoneShipCarrierDetails",
            "phoneShipStoredModDetails",
            "phoneCareerRanksCard",
            "phoneCareerStatsCard",
            "phoneRouteBookmarksDetails",
            "45000",
        ):
            self.assertIn(tok, companion_html)

        # CSP / validate_modules.py forbidden pattern check
        forbidden = [
            re.compile(r"(?i)\b(?:src|href|action)\s*=\s*[\"']\s*https?://"),
            re.compile(r"(?i)url\(\s*[\"']?\s*https?://"),
            re.compile(r"\bfetch\s*\("),
            re.compile(r"\bXMLHttpRequest\b"),
            re.compile(r"\bWebSocket\b"),
            re.compile(r"\bEventSource\b"),
            re.compile(r"\bsendBeacon\s*\("),
            re.compile(r"\bwindow\.open\s*\("),
            re.compile(r"(?i)\bpywebview\b"),
            re.compile(r"(?i)\ballow-same-origin\b"),
        ]
        for label, html in (("panel.html", panel_html), ("companion.html", companion_html)):
            for pat in forbidden:
                self.assertIsNone(pat.search(html), f"Forbidden pattern {pat.pattern} matched in {label}")


if __name__ == "__main__":
    unittest.main()
