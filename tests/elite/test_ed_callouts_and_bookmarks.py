import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock

from tests._helpers import REPO_ROOT


class _FakeDispatcher:
    def __init__(self):
        self.tools = {}

    def register(self, name=None, description="", parameters=None):
        def _deco(fn):
            tname = name or fn.__name__
            self.tools[tname] = {
                "fn": fn,
                "description": description,
                "parameters": parameters or {},
            }
            return fn
        return _deco


class TestEliteCalloutsAndBookmarks(unittest.TestCase):
    def _make_game_manager(self, tmpdir: str, roster_enabled: bool = True):
        from core.game_manager import GameManager

        gm = GameManager(games_dir=tmpdir)
        profile = {
            "display_name": "Elite Dangerous",
            "module_id": "elite_dangerous",
            "executable": "EliteDangerous64.exe",
            "character_roster_enabled": roster_enabled,
            "character_roster": [
                {
                    "id": "first_officer",
                    "name": "First Officer",
                    "position": "First Officer",
                    "voice": "Sulafat",
                    "accent": "british",
                    "triggers": ["general", "docking"],
                    "is_primary": True,
                    "enabled": True,
                },
                {
                    "id": "navigation",
                    "name": "Lt. Vance",
                    "position": "Navigation",
                    "voice": "Achernar",
                    "accent": "american",
                    "triggers": ["route", "jump", "system"],
                    "is_primary": False,
                    "enabled": True,
                },
                {
                    "id": "science",
                    "name": "Dr. Lyra",
                    "position": "Science",
                    "voice": "Despina",
                    "accent": "scottish",
                    "triggers": ["exobiology", "scan", "bio"],
                    "is_primary": False,
                    "enabled": True,
                },
            ],
        }
        gm.data["profiles"]["elite_dangerous"] = profile
        gm.data["active_profile"] = "elite_dangerous"
        gm.save_profile("elite_dangerous")
        return gm

    def test_exobiology_haversine_distance_and_lifecycle(self):
        from assets.game_modules.elite_dangerous.callouts import (
            EliteCalloutsEngine,
            haversine_distance_m,
        )
        from assets.game_modules.elite_dangerous.journal_indexer import JournalIndexer

        # Sanity check haversine math: 1 degree on R=1,000,000m is pi*1e6/180 ~= 17453.29m
        dist = haversine_distance_m(0.0, 0.0, 0.0, 1.0, radius_m=1_000_000.0)
        self.assertAlmostEqual(dist, 17453.29, places=1)

        with tempfile.TemporaryDirectory() as tmp:
            gm = self._make_game_manager(os.path.join(tmp, "games"))
            db_path = os.path.join(tmp, "history.db")
            indexer = JournalIndexer(db_path=db_path, journal_dir=os.path.join(tmp, "journals"))
            try:
                emitted = []
                now_val = [100.0]
                eng = EliteCalloutsEngine(
                    game_manager=gm,
                    journal_indexer=indexer,
                    callout_dispatcher=lambda p: emitted.append(p),
                    clock=lambda: now_val[0],
                )

                # Cache body radius via Scan (1,000,000m)
                eng.handle_telemetry_event(
                    "elite_dangerous",
                    "Scan",
                    {
                        "event": "Scan",
                        "StarSystem": "HIP 1234",
                        "BodyName": "HIP 1234 A 1",
                        "BodyID": 5,
                        "Radius": 1_000_000.0,
                        "PlanetClass": "Rocky body",
                    },
                )

                # Sample 1 (Log) for Stratum Tectonicas (min distance = 500m) at (10.0, 20.0)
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
                        "Body": 5,
                    },
                )
                self.assertEqual(len(emitted), 0)

                # Move ~175m (< 500m) -> no callout yet
                now_val[0] += 5.0
                eng.handle_telemetry_event(
                    "elite_dangerous",
                    "StatusUpdate",
                    {"event": "StatusUpdate", "Latitude": 10.01, "Longitude": 20.0},
                )
                self.assertEqual(len(emitted), 0)

                # Move ~872m (>= 500m) -> triggers Science Officer exactly once
                now_val[0] += 5.0
                eng.handle_telemetry_event(
                    "elite_dangerous",
                    "StatusUpdate",
                    {"event": "StatusUpdate", "Latitude": 10.05, "Longitude": 20.0},
                )
                self.assertEqual(len(emitted), 1)
                self.assertEqual(emitted[0]["character_id"], "science")
                self.assertFalse(emitted[0]["apply_bandpass"])
                self.assertIn("Stratum Tectonicas", emitted[0]["text"])

                # Continued movement must NOT re-trigger for the same sample
                now_val[0] += 10.0
                eng.handle_telemetry_event(
                    "elite_dangerous",
                    "StatusUpdate",
                    {"event": "StatusUpdate", "Latitude": 10.10, "Longitude": 20.0},
                )
                self.assertEqual(len(emitted), 1)

                # Final Analyse scan: index first, then callouts -> reports first recorded scan + ~19.0M Cr
                now_val[0] += 10.0
                analyse_ev = {
                    "event": "ScanOrganic",
                    "timestamp": "2026-12-06T12:00:00Z",
                    "ScanType": "Analyse",
                    "Genus_Localised": "Stratum",
                    "Species_Localised": "Stratum Tectonicas",
                }
                indexer.process_live_event("ScanOrganic", analyse_ev)
                eng.handle_telemetry_event("elite_dangerous", "ScanOrganic", analyse_ev)
                self.assertEqual(len(emitted), 2)
                self.assertEqual(emitted[1]["character_id"], "science")
                self.assertIn("first recorded scan", emitted[1]["text"].lower())
                self.assertIn("19.0m cr", emitted[1]["text"].lower())
                self.assertIsNone(eng._active_sample)

                # Verify reset on FSDJump clears active sample tracker
                eng.handle_telemetry_event(
                    "elite_dangerous",
                    "ScanOrganic",
                    {"event": "ScanOrganic", "ScanType": "Log", "Genus_Localised": "Tussock", "Species_Localised": "Tussock Pennata"},
                )
                self.assertIsNotNone(eng._active_sample)
                eng.handle_telemetry_event(
                    "elite_dangerous",
                    "FSDJump",
                    {"event": "FSDJump", "StarSystem": "Sol"},
                )
                self.assertIsNone(eng._active_sample)

                # Second Analyse of Stratum Tectonicas notes 1 prior scan
                now_val[0] += 10.0
                analyse_ev2 = {
                    "event": "ScanOrganic",
                    "timestamp": "2026-12-06T12:15:00Z",
                    "ScanType": "Analyse",
                    "Genus_Localised": "Stratum",
                    "Species_Localised": "Stratum Tectonicas",
                }
                indexer.process_live_event("ScanOrganic", analyse_ev2)
                eng.handle_telemetry_event("elite_dangerous", "ScanOrganic", analyse_ev2)
                self.assertEqual(len(emitted), 3)
                self.assertIn("logged this species 1 time before", emitted[2]["text"].lower())
            finally:
                indexer.stop()

    def test_fss_high_value_and_bio_predictor_and_dedup(self):
        from assets.game_modules.elite_dangerous.callouts import EliteCalloutsEngine

        with tempfile.TemporaryDirectory() as tmp:
            gm = self._make_game_manager(os.path.join(tmp, "games"))
            emitted = []
            now_val = [200.0]
            eng = EliteCalloutsEngine(
                game_manager=gm,
                callout_dispatcher=lambda p: emitted.append(p),
                clock=lambda: now_val[0],
            )

            # 1. Earth-Like World routes to Navigation Officer
            elw = {
                "event": "Scan",
                "StarSystem": "Eta Carinae",
                "BodyName": "Eta Carinae A 3",
                "BodyID": 10,
                "PlanetClass": "Earthlike body",
                "TerraformState": "",
            }
            eng.handle_telemetry_event("elite_dangerous", "Scan", elw)
            self.assertEqual(len(emitted), 1)
            self.assertEqual(emitted[0]["character_id"], "navigation")
            self.assertIn("Earth-Like World", emitted[0]["text"])

            # Duplicate scan for same BodyID is suppressed
            now_val[0] += 20.0
            eng.handle_telemetry_event("elite_dangerous", "Scan", elw)
            self.assertEqual(len(emitted), 1)

            # 2. High-value Stratum Tectonicas candidate HMC routes to Science Officer (Signals then Scan)
            now_val[0] += 20.0
            eng.handle_telemetry_event(
                "elite_dangerous",
                "FSSBodySignals",
                {
                    "event": "FSSBodySignals",
                    "StarSystem": "Eta Carinae",
                    "BodyName": "Eta Carinae A 4",
                    "BodyID": 11,
                    "Signals": [{"Type": "$SAA_SignalType_Biological;", "Type_Localised": "Biological", "Count": 2}],
                    "Genuses": [{"Genus_Localised": "Stratum"}, {"Genus_Localised": "Bacterium"}],
                },
            )
            eng.handle_telemetry_event(
                "elite_dangerous",
                "Scan",
                {
                    "event": "Scan",
                    "StarSystem": "Eta Carinae",
                    "BodyName": "Eta Carinae A 4",
                    "BodyID": 11,
                    "PlanetClass": "High metal content body",
                    "AtmosphereType": "CarbonDioxide",
                    "SurfaceTemperature": 210.0,
                    "SurfaceGravity": 4.9,
                    "TerraformState": "",
                },
            )
            self.assertEqual(len(emitted), 2)
            self.assertEqual(emitted[1]["character_id"], "science")
            self.assertIn("Stratum Tectonicas", emitted[1]["text"])

            # Duplicate FSSBodySignals for same BodyID is suppressed
            now_val[0] += 20.0
            eng.handle_telemetry_event(
                "elite_dangerous",
                "FSSBodySignals",
                {
                    "event": "FSSBodySignals",
                    "StarSystem": "Eta Carinae",
                    "BodyName": "Eta Carinae A 4",
                    "BodyID": 11,
                    "Signals": [{"Type": "Biological", "Count": 2}],
                },
            )
            self.assertEqual(len(emitted), 2)

            # 3. Routine low-value 1M Bacterium icy planet stays silent
            now_val[0] += 20.0
            eng.handle_telemetry_event(
                "elite_dangerous",
                "Scan",
                {
                    "event": "Scan",
                    "StarSystem": "Eta Carinae",
                    "BodyName": "Eta Carinae A 9",
                    "BodyID": 19,
                    "PlanetClass": "Icy body",
                    "AtmosphereType": "Methane",
                    "SurfaceTemperature": 95.0,
                    "BioSignals": 1,
                },
            )
            self.assertEqual(len(emitted), 2)

    def test_mining_prospector_callouts(self):
        from assets.game_modules.elite_dangerous.callouts import EliteCalloutsEngine

        with tempfile.TemporaryDirectory() as tmp:
            gm = self._make_game_manager(os.path.join(tmp, "games"))
            emitted = []
            now_val = [300.0]
            eng = EliteCalloutsEngine(
                game_manager=gm,
                callout_dispatcher=lambda p: emitted.append(p),
                clock=lambda: now_val[0],
            )

            # 1. Low-value trash ore or sub-15% stays silent
            eng.handle_telemetry_event(
                "elite_dangerous",
                "ProspectedAsteroid",
                {
                    "event": "ProspectedAsteroid",
                    "Content_Localised": "Material Content: High",
                    "Remaining": 100.0,
                    "Materials": [
                        {"Name_Localised": "Indite", "Proportion": 38.0},
                        {"Name_Localised": "Platinum", "Proportion": 10.2},
                    ],
                },
            )
            self.assertEqual(len(emitted), 0)

            # 2. High-% Platinum & Osmium triggers callout
            now_val[0] += 10.0
            eng.handle_telemetry_event(
                "elite_dangerous",
                "ProspectedAsteroid",
                {
                    "event": "ProspectedAsteroid",
                    "Content_Localised": "Material Content: High",
                    "Remaining": 100.0,
                    "Materials": [
                        {"Name_Localised": "Platinum", "Proportion": 42.3},
                        {"Name_Localised": "Osmium", "Proportion": 16.1},
                        {"Name_Localised": "Gallite", "Proportion": 22.0},
                    ],
                },
            )
            self.assertEqual(len(emitted), 1)
            self.assertIn("42% Platinum", emitted[0]["text"])
            self.assertIn("16% Osmium", emitted[0]["text"])
            self.assertIn("Material Content: High", emitted[0]["text"])
            self.assertNotIn("Gallite", emitted[0]["text"])

            # 3. Core Motherlode asteroid triggers callout immediately (no Material Content field -> omitted)
            now_val[0] += 10.0
            eng.handle_telemetry_event(
                "elite_dangerous",
                "ProspectedAsteroid",
                {
                    "event": "ProspectedAsteroid",
                    "MotherlodeMaterial_Localised": "Void Opals",
                    "Remaining": 100.0,
                    "Materials": [],
                },
            )
            self.assertEqual(len(emitted), 2)
            self.assertIn("Void Opals core detected", emitted[1]["text"])
            self.assertNotIn("Material Content", emitted[1]["text"])

            # 4. Depleted asteroid warns cleanly (even with raw Content token)
            now_val[0] += 10.0
            eng.handle_telemetry_event(
                "elite_dangerous",
                "ProspectedAsteroid",
                {
                    "event": "ProspectedAsteroid",
                    "Content": "$AsteroidMaterialContent_High;",
                    "Content_Localised": "Asteroid Depleted",
                    "Remaining": 0.0,
                },
            )
            self.assertEqual(len(emitted), 3)
            self.assertEqual(emitted[2]["text"], "Asteroid depleted.")

            # 5. Locale-safe raw Content tokens for Low / Medium / High on valuable rocks & cores
            now_val[0] += 10.0
            eng.handle_telemetry_event(
                "elite_dangerous",
                "ProspectedAsteroid",
                {
                    "event": "ProspectedAsteroid",
                    "Content": "$AsteroidMaterialContent_Low;",
                    "Remaining": 100.0,
                    "Materials": [{"Name_Localised": "Platinum", "Proportion": 35.0}],
                },
            )
            self.assertEqual(len(emitted), 4)
            self.assertIn("35% Platinum", emitted[3]["text"])
            self.assertIn("Material Content: Low", emitted[3]["text"])

            now_val[0] += 10.0
            eng.handle_telemetry_event(
                "elite_dangerous",
                "ProspectedAsteroid",
                {
                    "event": "ProspectedAsteroid",
                    "Content": "$AsteroidMaterialContent_Medium;",
                    "MotherlodeMaterial_Localised": "Musgravite",
                    "Remaining": 100.0,
                    "Materials": [],
                },
            )
            self.assertEqual(len(emitted), 5)
            self.assertIn("Musgravite core detected", emitted[4]["text"])
            self.assertIn("Material Content: Medium", emitted[4]["text"])

            # Same ore % with different Material Content (High vs Low) is not falsely deduplicated
            now_val[0] += 1.0
            eng.handle_telemetry_event(
                "elite_dangerous",
                "ProspectedAsteroid",
                {
                    "event": "ProspectedAsteroid",
                    "Content": "$AsteroidMaterialContent_High;",
                    "Remaining": 100.0,
                    "Materials": [{"Name_Localised": "Platinum", "Proportion": 35.0}],
                },
            )
            self.assertEqual(len(emitted), 6)
            self.assertIn("35% Platinum", emitted[5]["text"])
            self.assertIn("Material Content: High", emitted[5]["text"])

    def test_module_callout_toggle_gating_and_persistence(self):
        from assets.game_modules.elite_dangerous.extension import EliteDangerousExtension
        from assets.game_modules.elite_dangerous.callouts import EliteCalloutsEngine

        with tempfile.TemporaryDirectory() as tmp:
            games_dir = os.path.join(tmp, "games")
            gm = self._make_game_manager(games_dir)
            ext = EliteDangerousExtension()
            toggles = ext.get_callout_toggles()
            keys = [t["key"] for t in toggles]
            self.assertEqual(keys, ["exobiology", "fss_bio_predictor", "mining_prospector", "bgs_powerplay"])

            # Persist disabled toggles to data/games/elite_dangerous.json
            save_res = gm.set_module_callout_settings(
                "elite_dangerous",
                {"exobiology": False, "fss_bio_predictor": False, "mining_prospector": False},
                schema=toggles,
            )
            self.assertTrue(save_res["success"])
            persisted = json.loads(Path(games_dir, "elite_dangerous.json").read_text(encoding="utf-8"))
            self.assertEqual(
                persisted["module_callouts"],
                {"exobiology": False, "fss_bio_predictor": False, "mining_prospector": False, "bgs_powerplay": False},
            )

            emitted = []
            eng = EliteCalloutsEngine(
                game_manager=gm,
                callout_dispatcher=lambda p: emitted.append(p),
            )
            eng.handle_telemetry_event(
                "elite_dangerous",
                "Scan",
                {"event": "Scan", "StarSystem": "Sol", "BodyName": "Earth", "BodyID": 3, "PlanetClass": "Earthlike body"},
            )
            eng.handle_telemetry_event(
                "elite_dangerous",
                "ProspectedAsteroid",
                {"event": "ProspectedAsteroid", "Remaining": 0.0},
            )
            eng.handle_telemetry_event(
                "elite_dangerous",
                "ScanOrganic",
                {"event": "ScanOrganic", "ScanType": "Analyse", "Species_Localised": "Stratum Tectonicas"},
            )
            self.assertEqual(len(emitted), 0)

            # Re-enable mining_prospector only -> mining fires, others remain suppressed
            gm.set_module_callout_settings("elite_dangerous", {"mining_prospector": True}, schema=toggles)
            eng.handle_telemetry_event(
                "elite_dangerous",
                "ProspectedAsteroid",
                {"event": "ProspectedAsteroid", "Remaining": 0.0},
            )
            self.assertEqual(len(emitted), 1)
            self.assertEqual(emitted[0]["category"], "mining_prospector")

    def test_custom_bookmarks_crud_and_voice_tool(self):
        from assets.game_modules.elite_dangerous.extension import EliteDangerousExtension
        from assets.game_modules.elite_dangerous.journal_indexer import JournalIndexer

        with tempfile.TemporaryDirectory() as tmp:
            gm = self._make_game_manager(os.path.join(tmp, "games"))
            db_path = os.path.join(tmp, "history.db")
            indexer = JournalIndexer(db_path=db_path, journal_dir=os.path.join(tmp, "journals"))
            try:
                ext = EliteDangerousExtension()
                ext.game_manager = gm
                ext.journal_indexer = indexer
                ext.plotter = MagicMock()
                ext.plotter.copy_system_name.return_value = {"success": True, "system": "Omicron Capricorni B"}

                # Fake live adapter for "Bookmark Current Location"
                adapter = MagicMock()
                adapter.get_state.return_value = {
                    "star_system": "Omicron Capricorni B",
                    "body": "Omicron Capricorni B B 1 A Ring",
                }
                gm.active_telemetry_adapter = adapter

                # 1. Extension extra POI descriptor
                sec = ext.get_poi_extra_section("elite_dangerous")
                self.assertIsNotNone(sec)
                self.assertEqual(sec["type"], "bookmarks")

                # 2. Register voice tools and save a bookmark via manage_commander_bookmarks
                disp = _FakeDispatcher()
                tool_names = ext.register_tools(disp, gm)
                self.assertIn("manage_commander_bookmarks", tool_names)
                bm_tool = disp.tools["manage_commander_bookmarks"]["fn"]

                created = bm_tool(
                    action="save",
                    name="Platinum Hotspot",
                    folder="Mining",
                    notes="Double Platinum overlap",
                )
                self.assertTrue(created["success"])
                bm_id = created["bookmark"]["id"]
                self.assertEqual(created["bookmark"]["system_name"], "Omicron Capricorni B")
                self.assertEqual(created["bookmark"]["body_or_station"], "Omicron Capricorni B B 1 A Ring")

                # 3. Save a second bookmark in a custom folder via handle_bridge_action
                created2 = ext.handle_bridge_action(
                    "save_bookmark",
                    {
                        "name": "Guardian Site",
                        "system_name": "Synuefe NL-N c23-4",
                        "body_or_station": "B 3",
                        "folder": "Guardian Ruins",
                        "notes": "Module blueprint site",
                    },
                    game_manager=gm,
                )
                self.assertTrue(created2["success"])

                # 4. Filter by folder and search
                mining_list = ext.handle_bridge_action("list_bookmarks", {"folder": "Mining"}, game_manager=gm)
                self.assertEqual(len(mining_list["bookmarks"]), 1)
                self.assertEqual(mining_list["bookmarks"][0]["name"], "Platinum Hotspot")
                self.assertIn("Guardian Ruins", mining_list["folders"])

                search_list = ext.handle_bridge_action("list_bookmarks", {"search": "Guardian"}, game_manager=gm)
                self.assertEqual(len(search_list["bookmarks"]), 1)
                self.assertEqual(search_list["bookmarks"][0]["system_name"], "Synuefe NL-N c23-4")

                # 5. Update bookmark
                updated = ext.handle_bridge_action(
                    "save_bookmark",
                    {
                        "bookmark_id": bm_id,
                        "name": "Platinum Overlap #1",
                        "system_name": "Omicron Capricorni B",
                        "body_or_station": "B 1",
                        "folder": "Mining",
                        "notes": "Updated notes",
                    },
                    game_manager=gm,
                )
                self.assertTrue(updated["success"])
                self.assertTrue(updated["updated"])
                self.assertEqual(updated["bookmark"]["name"], "Platinum Overlap #1")

                # 6. Plot bookmark via voice tool
                plotted = bm_tool(action="plot", name="Platinum Overlap")
                self.assertTrue(plotted["success"])
                self.assertEqual(plotted["system"], "Omicron Capricorni B")
                ext.plotter.copy_system_name.assert_called_with("Omicron Capricorni B")

                # 7. Delete bookmark
                deleted = ext.handle_bridge_action("delete_bookmark", {"bookmark_id": bm_id}, game_manager=gm)
                self.assertTrue(deleted["success"])
                after_del = ext.handle_bridge_action("list_bookmarks", {}, game_manager=gm)
                self.assertEqual(len(after_del["bookmarks"]), 1)
            finally:
                indexer.stop()

    def test_ui_wiring_and_core_cleanliness(self):
        from assets.game_modules.elite_dangerous.extension import DEFAULT_BOOKMARK_FOLDERS

        html = (REPO_ROOT / "ui" / "static" / "index.html").read_text(encoding="utf-8")
        css = (REPO_ROOT / "ui" / "static" / "style.css").read_text(encoding="utf-8")
        js = (REPO_ROOT / "ui" / "static" / "games_tab.js").read_text(encoding="utf-8")
        panel_html = (REPO_ROOT / "assets" / "game_modules" / "elite_dangerous" / "panel.html").read_text(encoding="utf-8")

        self.assertIn("Settlements", DEFAULT_BOOKMARK_FOLDERS)
        self.assertIn("Stations", DEFAULT_BOOKMARK_FOLDERS)

        self.assertNotIn("Sandboxed Panel — Read-only telemetry", html)
        self.assertNotIn("game-panel-trust-bar", html)
        self.assertIn('id="bridge-fullscreen-slot"', html)
        self.assertIn('id="btn-bridge-fullscreen"', html)
        self.assertIn("Enter Fullscreen", html)
        self.assertIn('id="game-module-callouts-row"', html)
        self.assertIn('id="module-poi-extra-section"', html)

        self.assertIn(".bridge-fullscreen-btn", css)
        self.assertIn(".bridge-fullscreen-slot", css)
        self.assertIn("body.bridge-fullscreen-active", css)
        self.assertIn("#game-sandboxed-panel-container.bridge-fullscreen", css)

        self.assertIn("setBridgeFullscreen", js)
        self.assertIn("loadModuleCalloutToggles", js)
        self.assertIn("refreshModulePoiExtraSection", js)
        self.assertIn('id="select-bm-folder"', js)
        self.assertIn("'Settlements'", js)
        self.assertIn("'Stations'", js)
        self.assertIn("'exit_fullscreen'", js)

        self.assertIn('id="btnPanelExitFullscreen"', panel_html)
        self.assertIn("body.is-fullscreen .scroll-list", panel_html)
        self.assertIn("soleneth:fullscreen", panel_html)

        # Verify git diff in core/ contains zero Elite-specific species, ore, or bookmark logic
        diff_out = subprocess.check_output(
            ["git", "diff", "--", "core/"],
            cwd=str(REPO_ROOT),
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        added_lines = [
            ln[1:]
            for ln in diff_out.splitlines()
            if ln.startswith("+") and not ln.startswith("+++")
        ]
        added_blob = "\n".join(added_lines).lower()
        for forbidden in ("stratum", "tectonicas", "platinum", "void opal", "exobiology", "prospectedasteroid", "bookmarks"):
            self.assertNotIn(forbidden, added_blob)

    def test_exobiology_multipoint_distance_and_first_footfall_bonus(self):
        from assets.game_modules.elite_dangerous.callouts import EliteCalloutsEngine
        from assets.game_modules.elite_dangerous.journal_indexer import JournalIndexer

        with tempfile.TemporaryDirectory() as tmp:
            gm = self._make_game_manager(os.path.join(tmp, "games"), roster_enabled=False)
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

                eng.handle_telemetry_event("elite_dangerous", "Scan", {"event": "Scan", "StarSystem": "Sol", "BodyName": "Sol 7", "BodyID": 7, "Radius": 1_000_000.0, "WasFootfalled": False})
                eng.handle_telemetry_event("elite_dangerous", "StatusUpdate", {"event": "StatusUpdate", "Latitude": 10.0, "Longitude": 20.0, "PlanetRadius": 1_000_000.0})
                eng.handle_telemetry_event("elite_dangerous", "ScanOrganic", {"event": "ScanOrganic", "ScanType": "Log", "Genus_Localised": "Stratum", "Species_Localised": "Stratum Tectonicas", "Body": 7})
                self.assertEqual(len(emitted), 0)

                now_val[0] += 5.0
                eng.handle_telemetry_event("elite_dangerous", "StatusUpdate", {"event": "StatusUpdate", "Latitude": 10.05, "Longitude": 20.0})
                self.assertEqual(len(emitted), 1)
                self.assertIn("sample 2", emitted[0]["text"].lower())

                eng.handle_telemetry_event("elite_dangerous", "ScanOrganic", {"event": "ScanOrganic", "ScanType": "Sample", "Genus_Localised": "Stratum", "Species_Localised": "Stratum Tectonicas", "Body": 7})
                self.assertEqual(len(eng._active_sample["samples"]), 2)

                now_val[0] += 5.0
                eng.handle_telemetry_event("elite_dangerous", "StatusUpdate", {"event": "StatusUpdate", "Latitude": 10.005, "Longitude": 20.0})
                self.assertEqual(len(emitted), 1)

                now_val[0] += 5.0
                eng.handle_telemetry_event("elite_dangerous", "StatusUpdate", {"event": "StatusUpdate", "Latitude": 10.10, "Longitude": 20.0})
                self.assertEqual(len(emitted), 2)
                self.assertIn("sample 3", emitted[1]["text"].lower())

                now_val[0] += 5.0
                eng.handle_telemetry_event("elite_dangerous", "ScanOrganic", {"event": "ScanOrganic", "timestamp": "2026-12-07T10:00:00Z", "ScanType": "Analyse", "Genus_Localised": "Stratum", "Species_Localised": "Stratum Tectonicas", "Body": 7})
                self.assertEqual(len(emitted), 3)
                self.assertIn("95.1m cr", emitted[2]["text"].lower())
                self.assertIn("first footfall bonus", emitted[2]["text"].lower())
                self.assertIsNone(eng._active_sample)

                eng.handle_telemetry_event("elite_dangerous", "ScanOrganic", {"event": "ScanOrganic", "ScanType": "Log", "Genus_Localised": "Stratum", "Species_Localised": "Stratum Tectonicas", "Body": 7})
                self.assertIsNotNone(eng._active_sample)
                eng.handle_telemetry_event("elite_dangerous", "LeaveBody", {"event": "LeaveBody"})
                self.assertIsNone(eng._active_sample)

                now_val[0] += 10.0
                eng.handle_telemetry_event("elite_dangerous", "Scan", {"event": "Scan", "StarSystem": "Sol", "BodyName": "Sol 3", "BodyID": 3, "Radius": 1_000_000.0, "WasFootfalled": True})
                eng.handle_telemetry_event("elite_dangerous", "ScanOrganic", {"event": "ScanOrganic", "timestamp": "2026-12-07T10:05:00Z", "ScanType": "Analyse", "Genus_Localised": "Stratum", "Species_Localised": "Stratum Tectonicas", "Body": 3})
                self.assertEqual(len(emitted), 4)
                self.assertIn("19.0m cr", emitted[3]["text"].lower())
                self.assertNotIn("first footfall bonus", emitted[3]["text"].lower())
            finally:
                indexer.stop()

    def test_first_footfall_population_guard_and_fonticulua_segmentatus_value(self):
        from assets.game_modules.elite_dangerous.callouts import EliteCalloutsEngine, estimate_species_value
        from assets.game_modules.elite_dangerous.journal_indexer import JournalIndexer
        self.assertEqual(estimate_species_value("Fonticulua Segmentatus", "Fonticulua"), 19_010_800)

        with tempfile.TemporaryDirectory() as tmp:
            gm = self._make_game_manager(os.path.join(tmp, "games"), roster_enabled=False)
            indexer = JournalIndexer(
                db_path=os.path.join(tmp, "history.db"),
                journal_dir=os.path.join(tmp, "journals"),
            )
            try:
                emitted = []
                now_val = [200.0]
                eng = EliteCalloutsEngine(
                    game_manager=gm,
                    journal_indexer=indexer,
                    callout_dispatcher=lambda p: emitted.append(p),
                    clock=lambda: now_val[0],
                )

                # Populated system (Merti, Pop=52271) with WasFootfalled=False -> NO First Footfall bonus
                eng.handle_telemetry_event("elite_dangerous", "FSDJump", {"event": "FSDJump", "StarSystem": "Merti", "Population": 52271})
                eng.handle_telemetry_event("elite_dangerous", "Scan", {
                    "event": "Scan", "StarSystem": "Merti", "BodyName": "Merti 4 a", "BodyID": 5,
                    "PlanetClass": "Icy body", "AtmosphereType": "NeonRich", "SurfaceTemperature": 64.0,
                    "WasFootfalled": False, "Radius": 1_000_000.0,
                })
                eng.handle_telemetry_event("elite_dangerous", "ScanOrganic", {
                    "event": "ScanOrganic", "timestamp": "2026-12-23T16:56:07Z",
                    "ScanType": "Analyse", "Genus_Localised": "Fonticulua",
                    "Species_Localised": "Fonticulua Segmentatus", "Body": 5,
                })
                self.assertEqual(len(emitted), 1)
                self.assertIn("19.0m cr", emitted[0]["text"].lower())
                self.assertNotIn("first footfall bonus", emitted[0]["text"].lower())

                # Uninhabited system (Pop=0) with WasFootfalled=False -> genuine 5x First Footfall bonus (95.1M Cr)
                now_val[0] += 10.0
                eng.handle_telemetry_event("elite_dangerous", "FSDJump", {"event": "FSDJump", "StarSystem": "Deep Space X1", "Population": 0})
                eng.handle_telemetry_event("elite_dangerous", "Scan", {
                    "event": "Scan", "StarSystem": "Deep Space X1", "BodyName": "Deep Space X1 2 a", "BodyID": 2,
                    "PlanetClass": "Icy body", "AtmosphereType": "Oxygen", "SurfaceTemperature": 150.0,
                    "WasFootfalled": False, "Radius": 1_000_000.0,
                })
                eng.handle_telemetry_event("elite_dangerous", "ScanOrganic", {
                    "event": "ScanOrganic", "timestamp": "2026-12-23T17:05:00Z",
                    "ScanType": "Analyse", "Genus_Localised": "Fonticulua",
                    "Species_Localised": "Fonticulua Segmentatus", "Body": 2,
                })
                self.assertEqual(len(emitted), 2)
                self.assertIn("95.1m cr", emitted[1]["text"].lower())
                self.assertIn("first footfall bonus", emitted[1]["text"].lower())

                # Uninhabited system but body has Human surface signals -> NO First Footfall bonus
                now_val[0] += 10.0
                eng.handle_telemetry_event("elite_dangerous", "SAASignalsFound", {
                    "event": "SAASignalsFound", "StarSystem": "Deep Space X1", "BodyName": "Deep Space X1 3 a", "BodyID": 3,
                    "Signals": [{"Type": "$SAA_SignalType_Human;", "Type_Localised": "Human", "Count": 2}],
                })
                eng.handle_telemetry_event("elite_dangerous", "Scan", {
                    "event": "Scan", "StarSystem": "Deep Space X1", "BodyName": "Deep Space X1 3 a", "BodyID": 3,
                    "WasFootfalled": False, "Radius": 1_000_000.0,
                })
                eng.handle_telemetry_event("elite_dangerous", "ScanOrganic", {
                    "event": "ScanOrganic", "timestamp": "2026-12-23T17:10:00Z",
                    "ScanType": "Analyse", "Genus_Localised": "Fonticulua",
                    "Species_Localised": "Fonticulua Segmentatus", "Body": 3,
                })
                self.assertEqual(len(emitted), 3)
                self.assertIn("19.0m cr", emitted[2]["text"].lower())
                self.assertNotIn("first footfall bonus", emitted[2]["text"].lower())
            finally:
                indexer.stop()


if __name__ == "__main__":
    unittest.main()
