"""
Unit tests for:
- ElitePlotterManager 'custom' multi-stop / loop route type + Docked/FSDJump auto-advance
- EliteDangerousExtension plot_material_trader_loop & plot_custom_route tools + live context
- update_game_scratchpad checkable bullet note operations & scratchpad_updated event
- HUD Notes tab placement (after Blueprints) and Custom route UI wiring
"""

from __future__ import annotations

from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from assets.game_modules.elite_dangerous.plotter import ElitePlotterManager, VALID_ROUTE_TYPES
from core.game_extensions import load_bundled_extension
from tests._helpers import REPO_ROOT


class TestCustomRouteAndMaterialTraderLoop(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.state_path = str(Path(self._tmp.name) / "ed_plotter_state.json")
        self.plotter = ElitePlotterManager(state_path=self.state_path)

    def tearDown(self):
        self._tmp.cleanup()

    def test_custom_route_valid_and_auto_advances(self):
        self.assertIn("custom", VALID_ROUTE_TYPES)
        with patch.object(self.plotter, "_push_hop_to_clipboard", return_value=True) as mock_clip:
            res = self.plotter.set_custom_route(
                [
                    {"system": "Ceos", "station": "Brunel Hub", "label": "Encoded Trader", "notes": "Docked here", "distance_ly": 0.0},
                    {"system": "Sothis", "station": "Velinski Enterprise", "label": "Manufactured Trader", "distance_ly": 8.9},
                    {"system": "HIP 8396", "label": "Waypoint Only", "distance_ly": 192.0},
                    {"system": "Robigo", "station": "Robigo Mines", "label": "Return Origin", "is_return_leg": True, "distance_ly": 195.0},
                ],
                title="Material Trader Loop",
                is_loop=True,
                start_system="Robigo",
                set_active=True,
            )
        self.assertTrue(res["success"])
        self.assertEqual(res["active_route_type"], "custom")
        self.assertTrue(mock_clip.called)
        c_route = res["routes"]["custom"]
        self.assertEqual(c_route["title"], "Material Trader Loop")
        self.assertEqual(len(c_route["hops"]), 4)
        self.assertEqual(c_route["hops"][0]["status"], "current")

        # Docking at Stop 1 completes it and advances to Stop 2
        self.plotter.handle_journal_event("Docked", {"event": "Docked", "StarSystem": "Ceos", "StationName": "Brunel Hub"})
        snap = self.plotter.get_snapshot()
        self.assertEqual(snap["routes"]["custom"]["hops"][0]["status"], "completed")
        self.assertEqual(snap["routes"]["custom"]["hops"][1]["status"], "current")

        # Docking at Stop 2 completes it and advances to system-only Stop 3
        self.plotter.handle_journal_event("Docked", {"event": "Docked", "StarSystem": "Sothis", "StationName": "Velinski Enterprise"})
        snap = self.plotter.get_snapshot()
        self.assertEqual(snap["routes"]["custom"]["hops"][2]["status"], "current")

        # FSDJump to system-only Stop 3 advances to Return Origin
        self.plotter.handle_journal_event("FSDJump", {"event": "FSDJump", "StarSystem": "HIP 8396"})
        snap = self.plotter.get_snapshot()
        self.assertEqual(snap["routes"]["custom"]["hops"][2]["status"], "completed")
        self.assertEqual(snap["routes"]["custom"]["hops"][3]["status"], "current")

        # Clear route works cleanly
        clr = self.plotter.clear_route("custom")
        self.assertTrue(clr["success"])
        self.assertIsNone(self.plotter.get_snapshot()["routes"]["custom"])

    def test_plan_material_trader_loop_and_custom_tool_and_telemetry_context(self):
        ext = load_bundled_extension("elite_dangerous")
        prev_plotter = ext.plotter
        prev_gm = ext.game_manager
        ext.plotter = self.plotter

        fake_gm = MagicMock()
        fake_gm.data = {"active_profile": "elite_dangerous_64"}
        fake_gm.get_profile.return_value = {"display_name": "Elite Dangerous", "module_id": "elite_dangerous"}
        fake_gm.ed_plotter = self.plotter
        fake_gm.active_telemetry_adapter = MagicMock()
        fake_gm.active_telemetry_adapter.get_state.return_value = {
            "star_system": "Ceos",
            "station": "Brunel Hub",
            "ship_pad_size": "M",
        }
        fake_gm._game_engine = None
        ext.game_manager = fake_gm

        fake_intel = MagicMock()
        fake_intel.build_material_traders_sync.return_value = {
            "traders": [
                {"name": "Brunel Hub", "system": "Ceos", "trader_type": "encoded", "max_pad": "L", "distance_ly": 0.0, "distance_ls": 120},
                {"name": "Velinski Enterprise", "system": "Sothis", "trader_type": "manufactured", "max_pad": "M", "distance_ly": 8.9, "distance_ls": 850},
                {"name": "Titus Station", "system": "HIP 8396", "trader_type": "raw", "max_pad": "L", "distance_ly": 192.0, "distance_ls": 400},
            ]
        }

        registered = {}

        class _FakeDispatcher:
            def register(self, name, description="", parameters=None):
                def _wrap(fn):
                    registered[name] = fn
                    return fn
                return _wrap

        try:
            with patch("assets.game_modules.elite_dangerous.system_intel.get_ed_system_intel_manager", return_value=fake_intel), \
                 patch.object(self.plotter, "_push_hop_to_clipboard", return_value=True), \
                 patch.object(ext, "_build_shopping_list_payload", return_value={}), \
                 patch.object(ext, "_compute_material_trades_payload", return_value={"by_trader": {"raw": [{"from": "Iron"}], "encoded": [], "manufactured": []}}):
                tool_names = ext.register_tools(_FakeDispatcher(), fake_gm)
                self.assertIn("plot_material_trader_loop", tool_names)
                self.assertIn("plot_custom_route", tool_names)

                res = registered["plot_material_trader_loop"](include_return=True)
                self.assertTrue(res["success"])
                self.assertEqual(res["title"], "Material Trader Loop")
                stops = res["stops"]
                self.assertEqual(len(stops), 4)
                self.assertEqual(stops[0]["system"], "Ceos")
                self.assertIn("Docked here", stops[0]["notes"])
                self.assertEqual(stops[1]["system"], "Sothis")
                self.assertEqual(stops[2]["system"], "HIP 8396")
                self.assertIn("1 planned trade(s)", stops[2]["notes"])
                self.assertEqual(stops[3]["label"], "Return Origin")

                # Live telemetry context exposes the full custom route itinerary
                ctx = ext.describe_live_telemetry_context(
                    "elite_dangerous",
                    state_snapshot={"star_system": "Ceos", "station": "Brunel Hub"},
                    profile={"display_name": "Elite Dangerous", "module_id": "elite_dangerous"},
                )
                self.assertIn("Material Trader Loop", ctx)
                self.assertIn("Sothis [Manufactured Trader]", ctx)
                self.assertIn("HIP 8396 [Raw Trader]", ctx)

                # plot_custom_route works for ad-hoc engineer tours
                c_res = registered["plot_custom_route"](
                    stops=[{"system": "Deciat", "station": "Farseer Inc", "label": "Engineer"}],
                    title="Engineer Tour",
                    return_to_origin=True,
                )
                self.assertTrue(c_res["success"])
                self.assertEqual(c_res["routes"]["custom"]["title"], "Engineer Tour")
                self.assertEqual(len(c_res["routes"]["custom"]["hops"]), 2)
        finally:
            ext.plotter = prev_plotter
            ext.game_manager = prev_gm


class TestHudNotesAndScratchpadChecklist(unittest.TestCase):
    def test_update_game_scratchpad_checklist_actions_and_notify(self):
        from tools.game_tools import register_game_tools

        registered = {}

        class _FakeDispatcher:
            def register(self, name, description="", parameters=None):
                def _wrap(fn):
                    registered[name] = fn
                    return fn
                return _wrap

        profile = {"display_name": "Elite Dangerous", "module_id": "elite_dangerous", "scratchpad_raw": ""}
        fake_gm = MagicMock()
        fake_gm.data = {"active_profile": "elite_dangerous_64"}
        fake_gm.get_profile.return_value = profile
        fake_eng = MagicMock()

        register_game_tools(_FakeDispatcher(), fake_gm, engine=fake_eng)
        fn = registered["update_game_scratchpad"]

        r1 = fn("Visit Raw trader in HIP 8396\nBuy Limpets", action="append")
        self.assertTrue(r1["success"])
        self.assertEqual(r1["scratchpad"], "- [ ] Visit Raw trader in HIP 8396\n- [ ] Buy Limpets")
        fake_eng.notify.assert_called_with(
            "scratchpad_updated",
            {"game_id": "elite_dangerous_64", "scratchpad": r1["scratchpad"]},
        )

        r2 = fn("Limpets", action="check")
        self.assertIn("- [x] Buy Limpets", r2["scratchpad"])

        r3 = fn("Limpets", action="uncheck")
        self.assertIn("- [ ] Buy Limpets", r3["scratchpad"])

        r4 = fn("Limpets", action="remove")
        self.assertNotIn("Limpets", r4["scratchpad"])
        self.assertIn("HIP 8396", r4["scratchpad"])

        r5 = fn("", action="clear")
        self.assertEqual(r5["scratchpad"], "")

    def test_ui_wiring_notes_after_blueprints_and_custom_route_controls(self):
        overlay = (REPO_ROOT / "ui" / "static" / "overlay.html").read_text(encoding="utf-8")
        self.assertIn('id="hudNotesPane"', overlay)
        self.assertIn('...hudTabsMeta,\n          { id: "notes", label: "Notes", hide_chat_input: true }', overlay)
        self.assertIn('type === "scratchpad_updated"', overlay)
        self.assertIn("save_hud_notes", overlay)

        panel = (REPO_ROOT / "assets" / "game_modules" / "elite_dangerous" / "panel.html").read_text(encoding="utf-8")
        self.assertIn('data-bridge-route="custom"', panel)
        self.assertIn('data-inline-plot-btn="custom_traders"', panel)
        self.assertIn('data-inline-plot-mode="custom"', panel)

        hud = (REPO_ROOT / "assets" / "game_modules" / "elite_dangerous" / "hud.html").read_text(encoding="utf-8")
        self.assertIn('custom: "🗺️ CUSTOM"', hud)
        self.assertIn("const isCustom = isSpansh && activeSpanshType === \"custom\";", hud)

        comp = (REPO_ROOT / "ui" / "static" / "companion.html").read_text(encoding="utf-8")
        self.assertIn('data-route="custom"', comp)

    def test_extension_get_and_save_notes_actions_sync_and_notify(self):
        ext = load_bundled_extension("elite_dangerous")
        profile = {"display_name": "Elite Dangerous", "module_id": "elite_dangerous", "scratchpad_raw": "- [ ] Check Sothis"}
        fake_gm = MagicMock()
        fake_gm.data = {"active_profile": "elite_dangerous_64"}
        fake_gm.get_profile.return_value = profile
        fake_eng = MagicMock()

        get_res = ext.handle_bridge_action("get_notes", {"game_id": "elite_dangerous_64"}, game_manager=fake_gm, engine=fake_eng)
        self.assertTrue(get_res["success"])
        self.assertEqual(get_res["scratchpad"], "- [ ] Check Sothis")

        save_res = ext.handle_bridge_action(
            "save_notes",
            {"game_id": "elite_dangerous_64", "scratchpad": "- [x] Check Sothis\n- [ ] Visit Raw Trader"},
            game_manager=fake_gm,
            engine=fake_eng,
        )
        self.assertTrue(save_res["success"])
        self.assertEqual(profile["scratchpad_raw"], "- [x] Check Sothis\n- [ ] Visit Raw Trader")
        fake_gm._save_profiles.assert_called_once()
        fake_eng.notify.assert_called_once_with(
            "scratchpad_updated",
            {"game_id": "elite_dangerous_64", "scratchpad": "- [x] Check Sothis\n- [ ] Visit Raw Trader"},
        )

    def test_phone_companion_notes_tab_placement_and_editing_controls(self):
        import re

        comp_html = (REPO_ROOT / "assets" / "game_modules" / "elite_dangerous" / "companion.html").read_text(encoding="utf-8")
        subtabs = re.findall(r'class="subtab-btn[^"]*"\s+data-subtab="([^"]+)"', comp_html)
        self.assertIn("piracy", subtabs)
        self.assertIn("notes", subtabs)
        self.assertIn("career", subtabs)
        p_idx = subtabs.index("piracy")
        self.assertEqual(subtabs[p_idx:p_idx + 3], ["piracy", "notes", "career"])
        self.assertIn("'piracy', 'notes', 'career'", comp_html)
        self.assertIn('id="pane-notes"', comp_html)
        self.assertIn('id="phoneNoteAddForm"', comp_html)
        self.assertIn('id="txtPhoneNotesRaw"', comp_html)
        self.assertIn("ext_action: 'get_notes'", comp_html)
        self.assertIn("ext_action: 'save_notes'", comp_html)
        self.assertIn("phone-note-edit-input", comp_html)


if __name__ == "__main__":
    unittest.main()
