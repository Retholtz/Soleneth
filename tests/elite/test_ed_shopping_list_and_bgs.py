import os
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import MagicMock

from tests._helpers import REPO_ROOT


class _FakeDispatcher:
    def __init__(self):
        self.tools = {}

    def register(self, name=None, description="", parameters=None):
        def _deco(fn):
            tname = name or fn.__name__
            self.tools[tname] = {"fn": fn, "description": description, "parameters": parameters or {}}
            return fn
        return _deco


class TestEliteShoppingListAndBgs(unittest.TestCase):
    def _make_game_manager(self, tmpdir: str, roster_enabled: bool = True):
        from core.game_manager import GameManager

        gm = GameManager(games_dir=tmpdir)
        gm.data["profiles"]["elite_dangerous"] = {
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
                    "id": "tactical",
                    "name": "Cmdr. Kael",
                    "position": "Tactical / Combat",
                    "voice": "Charon",
                    "accent": "irish",
                    "triggers": ["combat", "shields", "weapons"],
                    "is_primary": False,
                    "enabled": True,
                },
            ],
        }
        gm.data["active_profile"] = "elite_dangerous"
        gm.save_profile("elite_dangerous")
        return gm

    def test_shopping_list_crud_diff_math_and_live_updates(self):
        from assets.game_modules.elite_dangerous.extension import EliteDangerousExtension
        from assets.game_modules.elite_dangerous.journal_indexer import JournalIndexer

        with tempfile.TemporaryDirectory() as tmp:
            gm = self._make_game_manager(os.path.join(tmp, "games"))
            indexer = JournalIndexer(
                db_path=os.path.join(tmp, "history.db"),
                journal_dir=os.path.join(tmp, "journals"),
            )
            try:
                ext = EliteDangerousExtension()
                ext.game_manager = gm
                ext.journal_indexer = indexer

                # Pin 2 overlapping blueprints:
                # 1) FSD Increased Range G1-G5 (needs Atypical Disrupted Wake Echoes: 1*1 + 1*2 = 3, Arsenic: 1*5 = 5, ...)
                # 2) Thrusters Clean G1-G3 (needs Atypical Disrupted Wake Echoes: 1*1 = 1 -> combined need = 4)
                res1 = ext.handle_bridge_action(
                    "add_shopping_list_item",
                    {
                        "engineer_name": "Felicity Farseer",
                        "module_name": "Frame Shift Drive",
                        "blueprint_name": "Increased Range",
                        "grade_from": 1,
                        "grade_to": 5,
                        "experimental_effect": "Mass Manager",
                        "category": "ship",
                    },
                    game_manager=gm,
                )
                self.assertTrue(res1["success"])
                res2 = ext.handle_bridge_action(
                    "add_shopping_list_item",
                    {
                        "engineer_name": "Felicity Farseer",
                        "module_name": "Thrusters",
                        "blueprint_name": "Clean",
                        "grade_from": 1,
                        "grade_to": 3,
                        "category": "ship",
                    },
                    game_manager=gm,
                )
                self.assertTrue(res2["success"])
                self.assertEqual(len(res2["items"]), 2)

                # Feed live Materials event
                ext.on_telemetry_event(
                    "elite_dangerous",
                    "Materials",
                    {
                        "event": "Materials",
                        "Raw": [
                            {"Name": "arsenic", "Name_Localised": "Arsenic", "Count": 3},
                            {"Name": "nickel", "Name_Localised": "Nickel", "Count": 10},
                        ],
                        "Manufactured": [
                            {"Name": "chemicalmanipulators", "Name_Localised": "Chemical Manipulators", "Count": 5},
                        ],
                        "Encoded": [
                            {"Name": "disruptedwakeechoes", "Name_Localised": "Atypical Disrupted Wake Echoes", "Count": 6},
                        ],
                    },
                    {},
                )
                snap = ext.handle_bridge_action("get_shopping_list", {}, game_manager=gm)
                by_name = {m["name"]: m for m in snap["materials"]}

                # FSD G1-G5 (1+2=3) + Mass Manager (5) + Thrusters Clean G1 (1) = 9
                self.assertEqual(by_name["Atypical Disrupted Wake Echoes"]["need"], 9)
                self.assertEqual(by_name["Atypical Disrupted Wake Echoes"]["have"], 6)
                self.assertEqual(by_name["Atypical Disrupted Wake Echoes"]["missing"], 3)
                self.assertFalse(by_name["Atypical Disrupted Wake Echoes"]["fulfilled"])

                # Arsenic: need 5, have 3 -> missing 2
                self.assertEqual(by_name["Arsenic"]["need"], 5)
                self.assertEqual(by_name["Arsenic"]["have"], 3)
                self.assertEqual(by_name["Arsenic"]["missing"], 2)

                # Chemical Manipulators: need 5, have 5 -> fulfilled
                self.assertEqual(by_name["Chemical Manipulators"]["need"], 5)
                self.assertEqual(by_name["Chemical Manipulators"]["have"], 5)
                self.assertTrue(by_name["Chemical Manipulators"]["fulfilled"])

                # Feed MaterialCollected (+2 Arsenic) -> Arsenic becomes fulfilled (5/5)
                ext.on_telemetry_event(
                    "elite_dangerous",
                    "MaterialCollected",
                    {"event": "MaterialCollected", "Category": "Raw", "Name": "arsenic", "Name_Localised": "Arsenic", "Count": 2},
                    {},
                )
                # Feed EngineerCraft (-2 Chemical Manipulators) -> Chemical Manipulators drops to 3/5 (missing 2)
                ext.on_telemetry_event(
                    "elite_dangerous",
                    "EngineerCraft",
                    {
                        "event": "EngineerCraft",
                        "Ingredients": [
                            {"Name": "chemicalmanipulators", "Name_Localised": "Chemical Manipulators", "Count": 2},
                        ],
                    },
                    {},
                )
                snap2 = ext.handle_bridge_action("get_shopping_list", {}, game_manager=gm)
                by_name2 = {m["name"]: m for m in snap2["materials"]}
                self.assertEqual(by_name2["Arsenic"]["have"], 5)
                self.assertTrue(by_name2["Arsenic"]["fulfilled"])
                self.assertEqual(by_name2["Chemical Manipulators"]["have"], 3)
                self.assertEqual(by_name2["Chemical Manipulators"]["missing"], 2)

                # Voice tool test (missing, remove, clear)
                disp = _FakeDispatcher()
                added_tools = ext.register_tools(disp, gm)
                self.assertIn("manage_engineering_shopping_list", added_tools)
                tool_fn = disp.tools["manage_engineering_shopping_list"]["fn"]

                missing_res = tool_fn(action="missing")
                self.assertTrue(missing_res["success"])
                missing_names = [m["name"] for m in missing_res["missing_materials"]]
                self.assertIn("Chemical Manipulators", missing_names)
                self.assertNotIn("Arsenic", missing_names)

                rem_id = snap2["items"][1]["id"]
                rem_res = tool_fn(action="remove", item_id=rem_id)
                self.assertTrue(rem_res["success"])
                self.assertEqual(len(rem_res["items"]), 1)

                clr_res = tool_fn(action="clear")
                self.assertTrue(clr_res["success"])
                self.assertEqual(len(clr_res["items"]), 0)
            finally:
                indexer.stop()

    def test_bgs_and_powerplay_parsing(self):
        from assets.game_modules.elite_dangerous.bgs_powerplay import BgsPowerplayTracker

        tracker = BgsPowerplayTracker()
        tracker.handle_journal_event(
            "Powerplay",
            {"event": "Powerplay", "Power": "Aisling Duval", "Rank": 12, "Merits": 4200, "TimePledged": 86400},
        )
        tracker.handle_journal_event(
            "PowerplayMerits",
            {"event": "PowerplayMerits", "Power": "Aisling Duval", "MeritsGained": 320, "TotalMerits": 4520},
        )
        tracker.handle_journal_event(
            "FSDJump",
            {
                "event": "FSDJump",
                "StarSystem": "Cubeo",
                "ControllingPower": "Arissa Lavigny-Duval",
                "PowerplayState": "Stronghold",
                "PowerplayStateControlProgress": 0.72,
                "PowerplayStateReinforcement": 12500,
                "PowerplayStateUndermining": 3100,
                "SystemFaction": {"Name": "Prismatic Imperium"},
                "Factions": [
                    {
                        "Name": "Cubeo Silver Syndicate",
                        "Influence": 0.145,
                        "Allegiance": "Independent",
                        "Government": "$government_Corporate;",
                        "FactionState": "Boom",
                        "ActiveStates": [{"State": "Boom"}],
                        "PendingStates": [{"State": "Expansion"}],
                        "MyReputation": 25.0,
                    },
                    {
                        "Name": "Prismatic Imperium",
                        "Influence": 0.625,
                        "Allegiance": "Empire",
                        "Government": "$government_Patronage;",
                        "FactionState": "War",
                        "ActiveStates": [{"State": "War"}],
                        "MyReputation": 85.0,
                    },
                ],
                "Conflicts": [
                    {
                        "WarType": "war",
                        "Status": "active",
                        "Faction1": {"Name": "Prismatic Imperium", "Stake": "Chelomey Orbital", "WonDays": 2},
                        "Faction2": {"Name": "Cubeo Freedom Party", "Stake": "Medupe City", "WonDays": 1},
                    }
                ],
            },
        )

        snap = tracker.get_state_snapshot(now_utc=datetime(2026, 12, 6, 12, 30, 0, tzinfo=timezone.utc))
        self.assertEqual(snap["pledge"]["power"], "Aisling Duval")
        self.assertEqual(snap["pledge"]["rank"], 12)
        self.assertEqual(snap["pledge"]["total_merits"], 4520)
        self.assertEqual(snap["pledge"]["session_merits"], 320)

        self.assertEqual(snap["system_powerplay"]["controlling_power"], "Arissa Lavigny-Duval")
        self.assertEqual(snap["system_powerplay"]["powerplay_state"], "Stronghold")
        self.assertEqual(snap["system_powerplay"]["stance"], "Hostile")

        factions = snap["bgs"]["factions"]
        self.assertEqual(len(factions), 2)
        # Sorted descending by Influence %
        self.assertEqual(factions[0]["name"], "Prismatic Imperium")
        self.assertEqual(factions[0]["influence_pct"], 62.5)
        self.assertTrue(factions[0]["is_controlling"])
        self.assertEqual(factions[1]["influence_pct"], 14.5)

        conflicts = snap["bgs"]["conflicts"]
        self.assertEqual(len(conflicts), 1)
        self.assertEqual(conflicts[0]["war_type"], "war")
        self.assertEqual(conflicts[0]["faction1"]["won_days"], 2)

        # 12:30 UTC -> 14:00 UTC is 01h 30m
        self.assertEqual(snap["tick"]["tick_countdown_label"], "01h 30m")

    def test_bgs_powerplay_alert_gating_and_debounce(self):
        from assets.game_modules.elite_dangerous.bgs_powerplay import BgsPowerplayTracker
        from assets.game_modules.elite_dangerous.callouts import CALLOUT_TOGGLES, EliteCalloutsEngine

        with tempfile.TemporaryDirectory() as tmp:
            gm = self._make_game_manager(os.path.join(tmp, "games"))
            tracker = BgsPowerplayTracker()
            emitted = []
            eng = EliteCalloutsEngine(
                game_manager=gm,
                bgs_tracker=tracker,
                callout_dispatcher=lambda p: emitted.append(p),
                merit_debounce_sec=0.12,
            )
            try:
                # Default bgs_powerplay toggle is False -> alerts stay silent
                pledge_ev = {"event": "Powerplay", "Power": "Aisling Duval", "Rank": 5, "Merits": 100}
                tracker.handle_journal_event("Powerplay", pledge_ev)
                eng.handle_telemetry_event("elite_dangerous", "Powerplay", pledge_ev)

                jump_ev = {
                    "event": "FSDJump",
                    "StarSystem": "Nanomam",
                    "ControllingPower": "Zachary Hudson",
                    "PowerplayState": "Stronghold",
                    "Conflicts": [
                        {
                            "WarType": "civilwar",
                            "Status": "active",
                            "Faction1": {"Name": "Faction Alpha"},
                            "Faction2": {"Name": "Faction Beta"},
                        }
                    ],
                }
                eng.handle_telemetry_event("elite_dangerous", "FSDJump", jump_ev)
                self.assertEqual(len(emitted), 0)

                # Enable bgs_powerplay toggle -> hostile space routes to Tactical, conflict routes to Tactical/First Officer
                gm.set_module_callout_settings("elite_dangerous", {"bgs_powerplay": True}, schema=CALLOUT_TOGGLES)
                eng.handle_telemetry_event("elite_dangerous", "FSDJump", jump_ev)
                self.assertEqual(len(emitted), 2)
                self.assertEqual(emitted[0]["character_id"], "tactical")
                self.assertIn("Zachary Hudson Stronghold", emitted[0]["text"])
                self.assertIn("Faction Alpha versus Faction Beta", emitted[1]["text"])

                # Rapid PowerplayMerits debounce into a single summed callout
                eng.handle_telemetry_event(
                    "elite_dangerous",
                    "PowerplayMerits",
                    {"event": "PowerplayMerits", "Power": "Aisling Duval", "MeritsGained": 180},
                )
                eng.handle_telemetry_event(
                    "elite_dangerous",
                    "PowerplayMerits",
                    {"event": "PowerplayMerits", "Power": "Aisling Duval", "MeritsGained": 300},
                )
                time.sleep(0.28)
                self.assertEqual(len(emitted), 3)
                self.assertEqual(emitted[2]["character_id"], "first_officer")
                self.assertIn("480 merits for Aisling Duval", emitted[2]["text"])
            finally:
                eng.stop()

    def test_panel_ui_markers_and_core_cleanliness(self):
        panel_html = (REPO_ROOT / "assets" / "game_modules" / "elite_dangerous" / "panel.html").read_text(encoding="utf-8")
        self.assertIn('data-tab="bgs_pp"', panel_html)
        self.assertIn('id="pane-bgs_pp"', panel_html)
        self.assertIn("Engineering Shopping List", panel_html)
        self.assertIn("+ Shopping List", panel_html)
        self.assertIn("data-shop-trader-cat", panel_html)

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
        for forbidden in ("powerplay", "bgs_powerplay", "shopping_list", "arsenic", "aisling", "mass manager"):
            self.assertNotIn(forbidden, added_blob)

    def test_per_blueprint_diff_voice_shorthands_and_companion_integration(self):
        from assets.game_modules.elite_dangerous.engineering_shopping import (
            EngineeringShoppingManager,
            normalize_shopping_item_input,
        )
        from assets.game_modules.elite_dangerous.extension import (
            EliteDangerousExtension,
            _normalize_bookmark_folder,
        )
        from assets.game_modules.elite_dangerous.journal_indexer import JournalIndexer
        from core.companion_server import ALLOWED_ACTIONS, COMPANION_UI_VERSION
        from core.game_engine import GameEngine

        # 1. Shorthand & folder normalization
        norm = normalize_shopping_item_input("G5 FSD", "")
        self.assertEqual(norm["module_name"], "Frame Shift Drive")
        self.assertEqual(norm["blueprint_name"], "Increased Range")
        self.assertEqual((norm["grade_from"], norm["grade_to"]), (1, 5))

        self.assertEqual(_normalize_bookmark_folder("Settlement"), "Settlements")
        self.assertEqual(_normalize_bookmark_folder("station"), "Stations")
        self.assertEqual(_normalize_bookmark_folder("My Secret Lab"), "My Secret Lab")

        # 2. Per-blueprint diff preserves individual blueprint breakdowns alongside combined totals
        mgr = EngineeringShoppingManager()
        mgr.update_from_journal_event(
            "Materials",
            {"event": "Materials", "Raw": [{"Name": "Phosphorus", "Count": 4}], "Manufactured": [], "Encoded": []},
        )
        diff = mgr.compute_shopping_diff(
            [
                {"id": 1, "module_name": "Frame Shift Drive", "blueprint_name": "Increased Range", "grade_from": 1, "grade_to": 3},
                {"id": 2, "module_name": "Detailed Surface Scanner", "blueprint_name": "Expanded Probe Radius", "grade_from": 1, "grade_to": 3},
            ]
        )
        self.assertEqual(len(diff["items"]), 2)
        for item in diff["items"]:
            self.assertIn("materials", item)
            self.assertIn("summary", item)
            phos_item = next((m for m in item["materials"] if m["name"] == "Phosphorus"), None)
            self.assertIsNotNone(phos_item)
            self.assertEqual(phos_item["need"], 3)
            self.assertTrue(phos_item["fulfilled"])
        phos_total = next((m for m in diff["materials"] if m["name"] == "Phosphorus"), None)
        self.assertIsNotNone(phos_total)
        self.assertEqual(phos_total["need"], 6)
        self.assertFalse(phos_total["fulfilled"])

        # 3. Voice tool registration (bookmark folder normalization, G5 FSD shorthand, get_bgs_powerplay_status, prompt hint)
        with tempfile.TemporaryDirectory() as tmpdir:
            ext = EliteDangerousExtension()
            indexer = JournalIndexer(journal_dir=tmpdir, db_path=str(Path(tmpdir) / "history.db"))
            try:
                adapter = MagicMock()
                adapter.get_state.return_value = {
                    "active": True,
                    "star_system": "Deciat",
                    "station": "Garay Terminal",
                }
                gm = MagicMock()
                gm.data = {"active_profile": "elite_dangerous"}
                gm.ed_journal_indexer = indexer
                gm.active_telemetry_adapter = adapter
                gm.get_profile.return_value = {"display_name": "Elite Dangerous", "module_id": "elite_dangerous"}

                ext.start(gm)
                disp = _FakeDispatcher()
                added = ext.register_tools(disp, gm)
                self.assertIn("get_bgs_powerplay_status", added)
                self.assertIn("manage_commander_bookmarks", added)
                self.assertIn("manage_engineering_shopping_list", added)

                bm_res = disp.tools["manage_commander_bookmarks"]["fn"](
                    action="save",
                    folder="Settlement",
                    notes="Data port farming",
                )
                self.assertTrue(bm_res["success"])
                self.assertEqual(bm_res["bookmark"]["folder"], "Settlements")
                self.assertEqual(bm_res["bookmark"]["system_name"], "Deciat")
                self.assertEqual(bm_res["bookmark"]["body_or_station"], "Garay Terminal")

                shop_res = disp.tools["manage_engineering_shopping_list"]["fn"](
                    action="add",
                    module_name="G5 FSD",
                )
                self.assertTrue(shop_res["success"])
                self.assertEqual(shop_res["added_item"]["module_name"], "Frame Shift Drive")
                self.assertEqual(shop_res["added_item"]["blueprint_name"], "Increased Range")

                bgs_res = disp.tools["get_bgs_powerplay_status"]["fn"]()
                self.assertTrue(bgs_res["success"])
                self.assertIn("pledge", bgs_res)
                self.assertIn("bgs", bgs_res)

                # Prompt hint hook inside GameEngine
                fake_engine = GameEngine.__new__(GameEngine)
                fake_engine.manager = MagicMock()
                fake_engine.manager.data = {"active_profile": "elite_dangerous"}
                fake_engine.manager.get_profile.return_value = {
                    "display_name": "Elite Dangerous",
                    "module_id": "elite_dangerous",
                    "universe": "Elite Dangerous",
                }
                fake_engine.manager.build_copilot_personality_directive.return_value = "Tone: Wingman"
                fake_engine.manager.get_active_game_context.return_value = "LIVE CONTEXT"
                fake_engine.manager.format_hotkey_display = lambda hk: str(hk)
                fake_engine.active_extensions = {"elite_dangerous": ext}
                sys_prompt = fake_engine.build_system_instruction(include_live_telemetry=False)
                self.assertIn("manage_commander_bookmarks", sys_prompt)
                self.assertIn("manage_engineering_shopping_list", sys_prompt)
                self.assertIn("get_bgs_powerplay_status", sys_prompt)
            finally:
                indexer.stop()

        # 4. Phone companion server + JS + HTML markers & panel.html markers
        self.assertIn("extension_action", ALLOWED_ACTIONS)
        comp_js = (REPO_ROOT / "ui" / "static" / "companion.js").read_text(encoding="utf-8")
        self.assertIn("'extension_action'", comp_js)
        self.assertIn(f"CLIENT_UI_VERSION = {COMPANION_UI_VERSION}", comp_js)

        comp_html = (REPO_ROOT / "assets" / "game_modules" / "elite_dangerous" / "companion.html").read_text(encoding="utf-8")
        self.assertIn('data-subtab="shopping"', comp_html)
        self.assertIn('data-subtab="bgs_pp"', comp_html)
        self.assertIn('id="pane-shopping"', comp_html)
        self.assertIn('id="pane-bgs_pp"', comp_html)
        self.assertIn("shop-bp-accordion", comp_html)

        panel_html = (REPO_ROOT / "assets" / "game_modules" / "elite_dangerous" / "panel.html").read_text(encoding="utf-8")
        self.assertIn("shop-bp-accordion", panel_html)
        self.assertIn("btnShopViewMode", panel_html)

        # 5. GuiBridge companion extension telemetry attachment & extension_action dispatch
        from core.gui_bridge import GuiBridge
        bridge = GuiBridge.__new__(GuiBridge)
        bridge.game_mgr = MagicMock()
        bridge.game_mgr.data = {"active_profile": "elite_dangerous"}
        bridge.game_mgr.get_profile.return_value = {"display_name": "Elite Dangerous", "module_id": "elite_dangerous"}
        ext_stub = MagicMock()
        ext_stub.enrich_panel_telemetry.return_value = {
            "shopping_list": {"items": [], "materials": [], "summary": {}},
            "bgs_powerplay": {"pledge": {}, "bgs": {}},
        }
        bridge._get_active_extension_for_game = MagicMock(return_value=ext_stub)
        san = {"telemetry": {"star_system": "Sol"}, "flags": {}, "status": "live"}
        attached = bridge._attach_companion_extension_telemetry(san, "elite_dangerous")
        self.assertTrue(attached)
        self.assertIn("shopping_list", san["telemetry"])
        self.assertIn("bgs_powerplay", san["telemetry"])

        bridge.dispatch_game_extension_action = MagicMock(return_value={"success": True, "cleared_count": 2})
        bridge._build_companion_snapshot = MagicMock(return_value={"ui_version": COMPANION_UI_VERSION})
        act_res = bridge._handle_companion_action(
            "extension_action",
            {"game_id": "elite_dangerous", "ext_action": "clear_shopping_list", "data": {}},
        )
        self.assertTrue(act_res["ok"])
        self.assertEqual(act_res["cleared_count"], 2)
        self.assertIn("snapshot", act_res)
        bridge.dispatch_game_extension_action.assert_called_once_with("elite_dangerous", "clear_shopping_list", {})


    def test_companion_bgs_faction_reputation_markers(self):
        comp_html = (REPO_ROOT / "assets" / "game_modules" / "elite_dangerous" / "companion.html").read_text(encoding="utf-8")
        for marker in ("bgs-rep-fill", "bgs-rep-row", "f.my_reputation", "Allied", "Friendly", "Cordial", "Unfriendly", "Hostile"):
            self.assertIn(marker, comp_html)


if __name__ == "__main__":
    unittest.main()
