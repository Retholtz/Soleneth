"""
Unit tests for Cargo Vector fixes:
1. Spansh server-side station `type` filter on `/stations/search`.
2. True repeating `A <-> B` loop (`Buy X` -> `Sell X · Buy Y` -> `Sell Y · Buy X (Repeat A ↔ B)`)
   plus automatic endless loop cycling when docking back at Station A (Hop #3).
3. Multi-Hop (10 legs / 11 stops) with 1-step dead-end lookahead, `Sell <prev> · Buy <next>`
   formatting, and clean least-recently-visited revisits in sparse clusters.
"""

from __future__ import annotations

import os
import tempfile
import unittest

from assets.game_modules.elite_dangerous import plotter as _plotter_mod


def _make_station(sys_name, stn_name, x, y, z, market, stype="Orbis Starport", dist_ref=0.0):
    return {
        "system_name": sys_name,
        "name": stn_name,
        "type": stype,
        "is_planetary": stype in ("Settlement", "Planetary Port", "Planetary Outpost"),
        "system_x": x,
        "system_y": y,
        "system_z": z,
        "distance": dist_ref,
        "distance_to_arrival": 250.0,
        "large_pads": 1,
        "medium_pads": 2,
        "has_large_pad": True,
        "market": market,
    }


def _item(name, buy=0, sell=0, sup=0, dem=0):
    return {"commodity": name, "buy_price": buy, "sell_price": sell, "supply": sup, "demand": dem}


class TestCargoVectorLoopsAndMultihop(unittest.TestCase):
    def test_server_side_type_filters_sent_to_spansh(self):
        seen_types = []

        def _fake_http(method, url, payload=None, timeout_sec=15.0):
            if url.endswith("/stations/search"):
                t_val = ((payload or {}).get("filters") or {}).get("type", {}).get("value")
                seen_types.append(list(t_val) if isinstance(t_val, list) else None)
                return 200, {"results": []}
            return 404, {}

        with tempfile.TemporaryDirectory() as td:
            pm = _plotter_mod.ElitePlotterManager(state_path=os.path.join(td, "p.json"), http_fn=_fake_http)
            pm._fetch_trade_market_stations("Los", 40.0, 5000, "M", "ports_only", pages=1)
            pm._fetch_trade_market_stations("Los", 40.0, 5000, "M", "settlements_only", pages=1)
            pm._fetch_trade_market_stations("Los", 40.0, 5000, "M", "ports_and_settlements", pages=1)

        self.assertEqual(len(seen_types), 3)
        self.assertIn("Coriolis Starport", seen_types[0])
        self.assertNotIn("Settlement", seen_types[0])
        self.assertIn("Settlement", seen_types[1])
        self.assertNotIn("Coriolis Starport", seen_types[1])
        self.assertIn("Coriolis Starport", seen_types[2])
        self.assertIn("Settlement", seen_types[2])

    def test_ab_loop_repeating_manifest_and_endless_dock_cycling(self):
        stations = [
            _make_station("Alpha", "Alpha Hub", 0, 0, 0, [
                _item("Silver", buy=4000, sup=1000),
                _item("Agronomic Treatment", sell=3000, dem=1000),
            ], dist_ref=0.0),
            _make_station("Beta", "Beta Orbital", 12, 0, 0, [
                _item("Silver", sell=10000, dem=1000),
                _item("Agronomic Treatment", buy=1000, sup=1000),
            ], dist_ref=12.0),
        ]

        def _fake_http(method, url, payload=None, timeout_sec=15.0):
            if url.endswith("/stations/search"):
                return 200, {"results": stations}
            return 404, {}

        with tempfile.TemporaryDirectory() as td:
            copied = []
            pm = _plotter_mod.ElitePlotterManager(
                state_path=os.path.join(td, "p.json"),
                clipboard_fn=lambda s: (copied.append(s) or True),
                http_fn=_fake_http,
            )
            res = pm.plot_cargo_vector(
                source_system="Alpha",
                source_station="Alpha Hub",
                jump_range=25.0,
                cargo_capacity=100,
                pad_size="M",
                facility_filter="ports_only",
                allow_loop=True,
            )
            self.assertTrue(res["success"])
            hops = res["route"]["hops"]
            self.assertEqual(len(hops), 3)
            self.assertEqual(hops[0]["buy_manifest_text"], "Buy 100t Silver")
            self.assertEqual(hops[1]["buy_manifest_text"], "Sell Silver · Buy 100t Agronomic Treatment")
            self.assertEqual(hops[2]["buy_manifest_text"], "Sell Agronomic Treatment · Buy 100t Silver (Repeat A ↔ B)")
            self.assertFalse(hops[2]["is_final_destination"])
            self.assertTrue(hops[2]["is_loop_repeat"])
            self.assertEqual(len(hops[2]["buy_manifest"]), 1)
            self.assertEqual(hops[2]["buy_manifest"][0]["commodity"], "Silver")
            self.assertEqual(res["est_total_profit"], 800_000)

            # Dock A -> advances to B
            pm.handle_journal_event("Docked", {"StarSystem": "Alpha", "StationName": "Alpha Hub"})
            self.assertEqual(pm.get_snapshot()["routes"]["cargo"]["hops"][1]["status"], "current")
            # Dock B -> advances to A (Repeat)
            pm.handle_journal_event("Docked", {"StarSystem": "Beta", "StationName": "Beta Orbital"})
            self.assertEqual(pm.get_snapshot()["routes"]["cargo"]["hops"][2]["status"], "current")
            # Dock A (Hop #3) -> cycles endlessly back to B (Hop #2) and increments loop_cycles_completed
            pm.handle_journal_event("Docked", {"StarSystem": "Alpha", "StationName": "Alpha Hub"})
            c_route = pm.get_snapshot()["routes"]["cargo"]
            self.assertEqual(c_route["loop_cycles_completed"], 1)
            self.assertEqual(c_route["hops"][0]["status"], "completed")
            self.assertEqual(c_route["hops"][1]["status"], "current")
            self.assertEqual(c_route["hops"][2]["status"], "pending")

    def test_multihop_10_hops_in_sparse_cluster_with_lookahead_and_manifest_chain(self):
        # 4-station ring + 1 huge dead-end sink ("Sinkhole") to verify lookahead & clean 10-leg wrap
        stations = [
            _make_station("S1", "Hub 1", 0, 0, 0, [
                _item("Gold", buy=1000, sup=1000),
                _item("SinkBait", buy=1000, sup=1000),
                _item("Food", sell=2000, dem=1000),
            ], dist_ref=0.0),
            _make_station("S2", "Hub 2", 10, 0, 0, [
                _item("Gold", sell=4000, dem=1000),
                _item("Silver", buy=1000, sup=1000),
            ], dist_ref=10.0),
            _make_station("S3", "Hub 3", 10, 10, 0, [
                _item("Silver", sell=4000, dem=1000),
                _item("Water", buy=500, sup=1000),
            ], dist_ref=14.1),
            _make_station("S4", "Hub 4", 0, 10, 0, [
                _item("Water", sell=3500, dem=1000),
                _item("Food", buy=500, sup=1000),
            ], dist_ref=10.0),
            _make_station("DeadEnd", "Sinkhole", 5, 5, 0, [
                _item("SinkBait", sell=9000, dem=1000),
            ], dist_ref=7.1),
        ]

        def _fake_http(method, url, payload=None, timeout_sec=15.0):
            if url.endswith("/stations/search"):
                return 200, {"results": stations}
            return 404, {}

        with tempfile.TemporaryDirectory() as td:
            pm = _plotter_mod.ElitePlotterManager(state_path=os.path.join(td, "p.json"), http_fn=_fake_http)
            res = pm.plot_cargo_vector(
                source_system="S1",
                source_station="Hub 1",
                max_hops=10,
                jump_range=25.0,
                cargo_capacity=10,
                pad_size="M",
                facility_filter="ports_only",
                allow_loop=False,
            )
            self.assertTrue(res["success"])
            hops = res["route"]["hops"]
            self.assertEqual(len(hops), 11)
            # First step avoids DeadEnd thanks to 1-step lookahead
            self.assertNotEqual(hops[1]["system"], "DeadEnd")
            self.assertTrue(hops[0]["buy_manifest_text"].startswith("Buy "))
            self.assertIn("Sell ", hops[1]["buy_manifest_text"])
            self.assertIn("· Buy ", hops[1]["buy_manifest_text"])
            self.assertIn("SELL ALL (", hops[-1]["buy_manifest_text"])

    def test_cargo_vector_unmapped_source_falls_back_to_nearest_system(self):
        stations = [
            _make_station("Los", "Los Port", 0, 0, 0, [
                _item("Gold", buy=1000, sup=1000),
                _item("Food", sell=2000, dem=1000),
            ], dist_ref=0.0),
            _make_station("Kojeara", "Oswald Park", 10, 0, 0, [
                _item("Gold", sell=4000, dem=1000),
                _item("Silver", buy=1000, sup=1000),
                _item("Food", buy=500, sup=1000),
            ], dist_ref=10.0),
            _make_station("Colonia", "Jaques Station", 10, 10, 0, [
                _item("Silver", sell=4000, dem=1000),
                _item("Water", buy=500, sup=1000),
            ], dist_ref=14.1),
            _make_station("Pennsylvania", "The Pit", 0, 10, 0, [
                _item("Water", sell=3500, dem=1000),
                _item("Food", buy=500, sup=1000),
            ], dist_ref=10.0),
        ]
        nearest_calls = []

        def _fake_http(method, url, payload=None, timeout_sec=15.0):
            if url.endswith("/nearest"):
                nearest_calls.append(dict(payload or {}))
                return 200, {"system": {"name": "Los"}}
            if url.endswith("/stations/search"):
                ref = (payload or {}).get("reference_system")
                if ref == "Unmapped Frontier Sys":
                    return 400, {"error": "Invalid request"}
                if ref == "Los":
                    return 200, {"results": stations}
                return 200, {"results": []}
            if url.endswith("/trade/route"):
                return 400, {"error": "starting_market_id, or system and station, are required"}
            return 404, {}

        with tempfile.TemporaryDirectory() as td:
            pm = _plotter_mod.ElitePlotterManager(state_path=os.path.join(td, "p.json"), http_fn=_fake_http)
            pm.sync_telemetry_from_state({
                "star_system": "Unmapped Frontier Sys",
                "star_pos": [-9509.34375, -886.3125, 19820.125],
                "station": None,
                "docked": False,
                "cargo_capacity": 10,
                "laden_jump_range": 25.0,
                "ship_pad_size": "M",
            })

            loop_res = pm.plot_cargo_vector(
                source_system=None,
                jump_range=25.0,
                cargo_capacity=10,
                pad_size="M",
                facility_filter="ports_only",
                allow_loop=True,
            )
            self.assertTrue(loop_res["success"])
            self.assertEqual(len(loop_res["route"]["hops"]), 3)
            self.assertTrue(loop_res["route"]["hops"][2]["is_loop_repeat"])

            multi_res = pm.plot_cargo_vector(
                source_system=None,
                max_hops=10,
                jump_range=25.0,
                cargo_capacity=10,
                pad_size="M",
                facility_filter="ports_only",
                allow_loop=False,
            )
            self.assertTrue(multi_res["success"])
            self.assertEqual(len(multi_res["route"]["hops"]), 11)
            self.assertGreaterEqual(len(nearest_calls), 2)


if __name__ == "__main__":
    unittest.main()
