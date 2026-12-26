"""
Unit tests for:
- Construction Supply Chain Plotter (greedy set-cover grouping, tie-breaker,
  cargo splitting, pinned delivery leg, pad/LS/planetary/carrier filters,
  out-of-radius unassigned_items fallback, focus A<->B mode, Docked auto-advance)
- Custom Route enhancements (optimize_order TSP with return_to_origin=True/False,
  unresolvable coord fallback, Engineer Tour from Cart including empty cart,
  per-stop purpose metadata)
- Uniform Skip Hop across construction & custom routes + callback broadcast
- 9-mode UI wiring parity across panel.html, companion.html (3x3 grid + Skip Hop),
  Settings Plotter (index.html / games_tab.js), hud.html, and intact Material Trader Swap Plan
"""

from __future__ import annotations

from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock

from assets.game_modules.elite_dangerous.engineering_shopping import resolve_engineers_for_shopping_list
from assets.game_modules.elite_dangerous.plotter import (
    ElitePlotterManager,
    ROUTE_LABELS,
    VALID_ROUTE_TYPES,
    optimize_stop_order,
)
from core.game_extensions import load_bundled_extension
from tests._helpers import REPO_ROOT


def _mk_station(
    name: str,
    system: str,
    distance: float,
    market: dict[str, int],
    *,
    coords=(0.0, 0.0, 0.0),
    pad: str = "L",
    distance_ls: int = 300,
    stype: str = "Orbis Starport",
    is_planetary: bool = False,
) -> dict:
    return {
        "name": name,
        "system_name": system,
        "type": stype,
        "is_planetary": is_planetary,
        "distance": distance,
        "distance_to_arrival": distance_ls,
        "large_pads": 4 if pad == "L" else 0,
        "medium_pads": 4 if pad in ("M", "L") else 0,
        "has_large_pad": pad == "L",
        "system_x": coords[0],
        "system_y": coords[1],
        "system_z": coords[2],
        "market": [
            {"commodity": comm, "supply": qty, "buy_price": 1000, "sell_price": 900, "demand": 0}
            for comm, qty in market.items()
        ],
    }


class TestConstructionSupplyChainPlotter(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.state_path = str(Path(self._tmp.name) / "ed_plotter_state.json")
        self.callbacks: list[dict] = []
        self.plotter = ElitePlotterManager(
            state_path=self.state_path,
            clipboard_fn=lambda _t: True,
            http_fn=lambda *a, **kw: (500, {}),
        )
        self.plotter.set_route_updated_callback(lambda snap: self.callbacks.append(snap))
        self.plotter.sync_telemetry_from_state({
            "star_system": "Colony Alpha",
            "star_pos": [0.0, 0.0, 0.0],
            "ship_pad_size": "L",
            "cargo_capacity": 720,
        })

    def tearDown(self):
        self._tmp.cleanup()

    def test_nine_route_modes_registered(self):
        expected = ("neutron", "cargo", "xeno", "carrier", "riches", "shadow", "mining", "construction", "custom")
        self.assertEqual(VALID_ROUTE_TYPES, expected)
        for mode in expected:
            self.assertIn(mode, ROUTE_LABELS)

    def test_greedy_set_cover_prefers_five_items_over_closer_single_item(self):
        deficits = [
            {"name": "Steel", "remaining": 100},
            {"name": "Titanium", "remaining": 80},
            {"name": "Copper", "remaining": 60},
            {"name": "Aluminium", "remaining": 50},
            {"name": "Ceramic Composites", "remaining": 32},
        ]
        stations = [
            _mk_station("Close Single", "Near Sys", 4.0, {"Steel": 500}, coords=(4.0, 0.0, 0.0)),
            _mk_station(
                "One-Stop Hub",
                "Hub Sys",
                14.2,
                {
                    "Steel": 500,
                    "Titanium": 500,
                    "Copper": 500,
                    "Aluminium": 500,
                    "Ceramic Composites": 500,
                },
                coords=(14.2, 0.0, 0.0),
                distance_ls=380,
            ),
        ]
        res = self.plotter.plot_construction_route(
            deficits,
            delivery_system="Colony Alpha",
            delivery_station="Trailblazer Dream",
            project_name="Trailblazer Dream",
            cargo_capacity=720,
            candidate_stations=stations,
        )
        self.assertTrue(res["success"])
        self.assertEqual(res["active_route_type"], "construction")
        hops = res["routes"]["construction"]["hops"]
        self.assertEqual(len(hops), 2)
        self.assertEqual(hops[0]["station"], "One-Stop Hub")
        self.assertEqual(len(hops[0]["buy_items"]), 5)
        self.assertEqual(hops[0]["stop_tonnage"], 322)
        self.assertEqual(hops[0]["cargo_capacity"], 720)
        self.assertTrue(hops[1]["is_delivery_stop"])
        self.assertEqual(hops[1]["role"], "delivery")
        self.assertEqual(hops[1]["station"], "Trailblazer Dream")
        self.assertEqual(res["unassigned_items"], [])

    def test_tie_breaker_picks_shorter_ly_distance(self):
        deficits = [
            {"name": "Steel", "remaining": 50},
            {"name": "Titanium", "remaining": 50},
        ]
        stations = [
            _mk_station("Far Hub", "Far Sys", 28.0, {"Steel": 100, "Titanium": 100}, coords=(28.0, 0.0, 0.0)),
            _mk_station("Near Hub", "Near Sys", 9.5, {"Steel": 100, "Titanium": 100}, coords=(9.5, 0.0, 0.0)),
        ]
        res = self.plotter.plot_construction_route(
            deficits,
            delivery_system="Colony Alpha",
            delivery_station="Site B",
            candidate_stations=stations,
        )
        self.assertTrue(res["success"])
        self.assertEqual(res["routes"]["construction"]["hops"][0]["station"], "Near Hub")

    def test_cargo_capacity_splitting_and_pinned_delivery_stop(self):
        deficits = [
            {"name": "Copper", "remaining": 40},
            {"name": "Aluminium", "remaining": 60},
            {"name": "Steel", "remaining": 300},
        ]
        stations = [
            _mk_station("Small Items Port", "Sys A", 10.0, {"Copper": 100, "Aluminium": 100}, coords=(10.0, 0.0, 0.0)),
            _mk_station("Bulk Steel Port", "Sys B", 15.0, {"Steel": 500}, coords=(15.0, 0.0, 0.0)),
        ]
        res = self.plotter.plot_construction_route(
            deficits,
            delivery_system="Colony Alpha",
            delivery_station="Orbital Depot",
            cargo_capacity=200,
            candidate_stations=stations,
        )
        self.assertTrue(res["success"])
        hops = res["routes"]["construction"]["hops"]
        self.assertEqual(len(hops), 3)
        self.assertEqual(hops[0]["stop_tonnage"], 100)
        self.assertEqual(hops[0]["cargo_used_after"], 100)
        self.assertEqual(hops[1]["stop_tonnage"], 100)  # capped by remaining cargo (100t)
        self.assertEqual(hops[1]["cargo_used_after"], 200)
        self.assertTrue(hops[2]["is_delivery_stop"])
        self.assertEqual(hops[2]["stop_tonnage"], 200)
        self.assertTrue(any(d["name"] == "Steel" and d["remaining"] == 200 for d in res["deferred_items"]))

    def test_filters_pad_ls_planetary_and_carrier(self):
        deficits = [{"name": "Steel", "remaining": 50}]
        stations = [
            _mk_station("Carrier XYZ-123", "Sys 1", 1.0, {"Steel": 500}, stype="Fleet Carrier"),
            _mk_station("Med Outpost", "Sys 2", 2.0, {"Steel": 500}, pad="M", stype="Outpost"),
            _mk_station("Far LS Port", "Sys 3", 3.0, {"Steel": 500}, distance_ls=9000),
            _mk_station("Surface Port", "Sys 4", 4.0, {"Steel": 500}, is_planetary=True, stype="Planetary Port"),
            _mk_station("Valid Orbital L", "Sys 5", 12.0, {"Steel": 500}, pad="L", distance_ls=800),
        ]
        res = self.plotter.plot_construction_route(
            deficits,
            delivery_system="Colony Alpha",
            pad_size="L",
            max_ls=5000,
            exclude_planetary=True,
            candidate_stations=stations,
        )
        self.assertTrue(res["success"])
        self.assertEqual(res["routes"]["construction"]["hops"][0]["station"], "Valid Orbital L")

        # Allowing planetary lets Surface Port win by shorter LY
        res_plan = self.plotter.plot_construction_route(
            deficits,
            delivery_system="Colony Alpha",
            pad_size="L",
            max_ls=5000,
            exclude_planetary=False,
            candidate_stations=stations,
        )
        self.assertTrue(res_plan["success"])
        self.assertEqual(res_plan["routes"]["construction"]["hops"][0]["station"], "Surface Port")

    def test_unassigned_items_out_of_radius_fallback(self):
        deficits = [
            {"name": "Steel", "remaining": 100},
            {"name": "Unobtanium Alloys", "remaining": 45},
        ]
        stations = [
            _mk_station("Orbital Steel", "Near Sys", 8.0, {"Steel": 200}, coords=(8.0, 0.0, 0.0)),
        ]
        res = self.plotter.plot_construction_route(
            deficits,
            delivery_system="Colony Alpha",
            delivery_station="Outpost Zero",
            radius_ly=30.0,
            candidate_stations=stations,
        )
        self.assertTrue(res["success"])
        self.assertEqual(len(res["unassigned_items"]), 1)
        self.assertEqual(res["unassigned_items"][0]["name"], "Unobtanium Alloys")
        self.assertEqual(res["unassigned_items"][0]["remaining"], 45)
        self.assertEqual(len(res["routes"]["construction"]["hops"]), 2)

    def test_focus_mode_bulk_loop_and_skip_hop_broadcast(self):
        deficits = [
            {"name": "Steel", "remaining": 1500},
            {"name": "Copper", "remaining": 20},
        ]
        stations = [
            _mk_station("Steel Mill", "Ingot Sys", 11.0, {"Steel": 5000}, coords=(11.0, 0.0, 0.0)),
        ]
        self.callbacks.clear()
        res = self.plotter.plot_construction_route(
            deficits,
            delivery_system="Colony Alpha",
            delivery_station="Depot One",
            haul_mode="focus",
            focus_commodity="Steel",
            cargo_capacity=500,
            candidate_stations=stations,
        )
        self.assertTrue(res["success"])
        hops = res["routes"]["construction"]["hops"]
        self.assertEqual(len(hops), 2)
        self.assertEqual(hops[0]["stop_tonnage"], 500)
        self.assertEqual(hops[1]["trips_needed"], 3)
        self.assertGreaterEqual(len(self.callbacks), 1)

        # Skip Hop advances cleanly from pickup to pinned delivery & broadcasts
        self.callbacks.clear()
        skip_res = self.plotter.skip_hop("construction")
        self.assertTrue(skip_res["success"])
        self.assertEqual(skip_res["routes"]["construction"]["hops"][0]["status"], "completed")
        self.assertEqual(skip_res["routes"]["construction"]["hops"][1]["status"], "current")
        self.assertEqual(len(self.callbacks), 1)


class TestCustomRouteEnhancements(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.state_path = str(Path(self._tmp.name) / "ed_plotter_state.json")
        self.callbacks: list[dict] = []
        self.plotter = ElitePlotterManager(
            state_path=self.state_path,
            clipboard_fn=lambda _t: True,
            http_fn=lambda *a, **kw: (500, {}),
        )
        self.plotter.set_route_updated_callback(lambda snap: self.callbacks.append(snap))

    def tearDown(self):
        self._tmp.cleanup()

    def test_optimize_order_open_and_closed_loop_plus_unresolvable_fallback(self):
        # Deliberately zig-zagged line from origin (0,0,0): 100 -> 10 -> 80 -> 20
        coords = {
            "sol": (0.0, 0.0, 0.0),
            "far": (100.0, 0.0, 0.0),
            "near": (10.0, 0.0, 0.0),
            "midfar": (80.0, 0.0, 0.0),
            "midnear": (20.0, 0.0, 0.0),
        }
        raw_stops = [
            {"system": "Far", "purpose": "Raw Trader"},
            {"system": "Near", "purpose": "Encoded Trader"},
            {"system": "Mystery Star", "purpose": "Interstellar Factors"},
            {"system": "MidFar", "purpose": "Delivery"},
            {"system": "MidNear", "purpose": "Manufactured Trader"},
        ]

        # Open tour (return_to_origin=False)
        opt_open, did_opt = optimize_stop_order(
            raw_stops,
            origin_coords=coords["sol"],
            coords_map=coords,
            return_to_origin=False,
        )
        self.assertTrue(did_opt)
        self.assertEqual([s["system"] for s in opt_open], ["Near", "MidNear", "MidFar", "Far", "Mystery Star"])

        # Closed loop (return_to_origin=True) preserves trailing return leg
        loop_stops = list(raw_stops) + [{"system": "Sol", "is_return_leg": True, "purpose": "Return Origin"}]
        res = self.plotter.set_custom_route(
            loop_stops,
            title="Errands Loop",
            is_loop=True,
            start_system="Sol",
            optimize_order=True,
            return_to_origin=True,
            origin_coords=coords["sol"],
            coords_map=coords,
        )
        self.assertTrue(res["success"])
        c_route = res["routes"]["custom"]
        self.assertTrue(c_route["optimized"])
        hops = c_route["hops"]
        self.assertEqual(hops[-1]["system"], "Sol")
        self.assertTrue(hops[-1]["is_return_leg"])
        self.assertEqual(hops[-2]["system"], "Mystery Star")
        self.assertEqual(hops[0]["system"], "Near")
        self.assertEqual(hops[0]["purpose"], "Encoded Trader")
        self.assertEqual(hops[-2]["purpose"], "Interstellar Factors")

        # Skip Hop on custom route advances cleanly and broadcasts
        self.callbacks.clear()
        s_res = self.plotter.skip_hop("custom")
        self.assertTrue(s_res["success"])
        self.assertEqual(s_res["routes"]["custom"]["hops"][0]["status"], "completed")
        self.assertEqual(s_res["routes"]["custom"]["hops"][1]["status"], "current")
        self.assertEqual(len(self.callbacks), 1)

    def test_engineer_tour_from_cart_and_empty_cart_message(self):
        empty = resolve_engineers_for_shopping_list([])
        self.assertFalse(empty["success"])
        self.assertIn("pinned", empty["error"].lower())

        items = [
            {"module_name": "Frame Shift Drive", "blueprint_name": "Increased Range", "grade_to": 5, "category": "ship"},
            {"module_name": "Detailed Surface Scanner", "blueprint_name": "Expanded Probe Radius", "grade_to": 5, "category": "ship"},
            {"module_name": "Power Distributor", "blueprint_name": "Charge Enhanced", "grade_to": 5, "category": "ship"},
        ]
        resolved = resolve_engineers_for_shopping_list(items)
        self.assertTrue(resolved["success"])
        # FSD + DSS both go to Felicity Farseer (unique dedup), PD goes to The Dweller
        self.assertEqual(len(resolved["stops"]), 2)
        names = {s["purpose"] for s in resolved["stops"]}
        self.assertIn("Engineer: Felicity Farseer", names)
        self.assertIn("Engineer: The Dweller", names)

        # Verify extension bridge action handles empty cart cleanly
        ext = load_bundled_extension("elite_dangerous")
        prev_plotter = ext.plotter
        prev_indexer = ext.journal_indexer
        ext.plotter = self.plotter
        fake_indexer = MagicMock()
        fake_indexer.list_shopping_list_items.return_value = []
        ext.journal_indexer = fake_indexer
        fake_gm = MagicMock()
        fake_gm.data = {"active_profile": "elite_dangerous"}
        fake_gm.get_profile.return_value = {"display_name": "Elite Dangerous", "module_id": "elite_dangerous"}
        fake_gm.ed_plotter = self.plotter
        fake_gm.active_telemetry_adapter = MagicMock()
        fake_gm.active_telemetry_adapter.get_state.return_value = {"star_system": "Sol", "star_pos": [0.0, 0.0, 0.0]}
        fake_gm._game_engine = None

        try:
            empty_res = ext.handle_bridge_action(
                "plot_spansh_route",
                {"route_type": "custom", "preset": "engineer_tour"},
                game_manager=fake_gm,
            )
            self.assertFalse(empty_res["success"])
            self.assertIn("pinned", empty_res["error"].lower())

            fake_indexer.list_shopping_list_items.return_value = items
            tour_res = ext.handle_bridge_action(
                "plot_spansh_route",
                {"route_type": "custom", "preset": "engineer_tour", "optimize_order": True, "return_to_origin": True},
                game_manager=fake_gm,
            )
            self.assertTrue(tour_res["success"])
            self.assertEqual(tour_res["routes"]["custom"]["title"], "Engineer Tour (from Cart)")
            self.assertTrue(tour_res["routes"]["custom"]["hops"][-1]["is_return_leg"])
        finally:
            ext.plotter = prev_plotter
            ext.journal_indexer = prev_indexer


class TestNineModeParityUiWiring(unittest.TestCase):
    def test_panel_companion_settings_and_swap_plan_preserved(self):
        panel = (REPO_ROOT / "assets" / "game_modules" / "elite_dangerous" / "panel.html").read_text(encoding="utf-8")
        comp = (REPO_ROOT / "assets" / "game_modules" / "elite_dangerous" / "companion.html").read_text(encoding="utf-8")
        idx = (REPO_ROOT / "ui" / "static" / "index.html").read_text(encoding="utf-8")
        js = (REPO_ROOT / "ui" / "static" / "games_tab.js").read_text(encoding="utf-8")
        comp_js = (REPO_ROOT / "ui" / "static" / "companion.js").read_text(encoding="utf-8")
        hud = (REPO_ROOT / "assets" / "game_modules" / "elite_dangerous" / "hud.html").read_text(encoding="utf-8")

        # Bridge 9-mode pills, handoff, custom enhancements, swap plan intact
        for token in (
            'data-bridge-route="construction"',
            'data-bridge-route="custom"',
            'data-inline-plot-mode="construction"',
            'data-inline-plot-btn="custom_engineer_tour"',
            'id="chkPlotFormCustomOptimize"',
            'data-bm-append-stop=',
            'data-plot-construction-proj=',
            'id="constructionUnassignedBanner"',
            "Material Trader Swap Plan",
        ):
            self.assertIn(token, panel)

        # Phone Companion 3x3 grid, Skip Hop, Construction & Custom modes, handoff, swap plan intact
        for token in (
            'data-route="neutron"',
            'data-route="cargo"',
            'data-route="xeno"',
            'id="btnPhoneRouteCarrier" data-route="carrier"',
            'data-route="riches"',
            'data-route="shadow"',
            'data-route="mining"',
            'data-route="construction"',
            'data-route="custom"',
            'id="edSkipHopBtn"',
            "skip_plotter_hop",
            'data-phone-plot-mode="construction"',
            'data-phone-plot-mode="custom"',
            'data-phone-inline-plot="custom_engineer_tour"',
            'id="chkPhonePlotCustomOptimize"',
            'data-phone-bm-append=',
            'data-phone-plot-construction=',
            "Material Trader Swap Plan",
        ):
            self.assertIn(token, comp)
        self.assertNotIn('class="route-pill hidden" id="btnPhoneRouteCarrier"', comp)

        # Settings -> Plotter Construction & Custom accordions
        for token in (
            'id="plotter-card-construction"',
            'id="plotter-card-custom"',
            'id="btn-settings-plot-construction"',
            'id="btn-settings-custom-engineer-tour"',
            'id="chk-settings-custom-optimize"',
            'id="settings-custom-bookmarks-bar"',
        ):
            self.assertIn(token, idx)
        self.assertIn("function renderConstructionTable(", js)
        self.assertIn("function renderCustomTable(", js)

        # HUD overlay badge parity & companion host allowlist
        self.assertIn('construction: "🏗️ SUPPLY"', hud)
        self.assertIn("'skip_plotter_hop'", comp_js)


if __name__ == "__main__":
    unittest.main()
