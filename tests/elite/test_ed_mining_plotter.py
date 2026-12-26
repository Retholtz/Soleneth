"""
Unit tests for Elite Dangerous Mining Plotter (Mining for Profit & Mining for Merits).
Uses mocked Spansh responses — zero network calls required.
"""

from __future__ import annotations

from datetime import datetime, timezone
import os
import tempfile
import unittest
from pathlib import Path
from typing import Any, Dict, List, Tuple

from assets.game_modules.elite_dangerous.extension import EliteDangerousExtension
from assets.game_modules.elite_dangerous.mining_plotter import (
    PERMANENT_NPC_STATION_TYPES,
    MiningPlotter,
    load_curated_spots,
    normalize_power_name,
    normalize_ring_key,
)
from assets.game_modules.elite_dangerous.plotter import ElitePlotterManager, ROUTE_LABELS, VALID_ROUTE_TYPES


NOW_UTC = datetime(2026, 12, 25, 18, 0, 0, tzinfo=timezone.utc)


def _fresh_ts(hours_ago: float = 2.0) -> str:
    dt = datetime.fromtimestamp(NOW_UTC.timestamp() - hours_ago * 3600.0, tz=timezone.utc)
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def _make_body(
    system_name: str,
    name: str,
    rings: List[Dict[str, Any]],
    *,
    distance: float = 25.0,
    coords: Tuple[float, float, float] = (0.0, 0.0, 0.0),
    power: str = "Aisling Duval",
    power_state: str = "Stronghold",
    reserve_level: str = "Pristine",
    distance_to_arrival: float = 450.0,
    needs_permit: bool = False,
) -> Dict[str, Any]:
    return {
        "system_name": system_name,
        "name": name,
        "distance": distance,
        "distance_to_arrival": distance_to_arrival,
        "system_x": coords[0],
        "system_y": coords[1],
        "system_z": coords[2],
        "system_controlling_power": power,
        "system_power_state": power_state,
        "reserve_level": reserve_level,
        "needs_permit": needs_permit,
        "rings": rings,
    }


def _make_station(
    system_name: str,
    name: str,
    *,
    station_type: str = "Coriolis Starport",
    distance: float = 25.0,
    coords: Tuple[float, float, float] = (0.0, 0.0, 0.0),
    power: str = "Aisling Duval",
    power_state: str = "Stronghold",
    powers: List[str] | None = None,
    has_large_pad: bool = True,
    medium_pads: int = 8,
    distance_to_arrival: float = 600.0,
    bgs_state: str = "Boom",
    plat_price: int = 255000,
    plat_demand: int = 5000,
    extra_market: List[Dict[str, Any]] | None = None,
    hours_ago: float = 2.0,
    needs_permit: bool = False,
) -> Dict[str, Any]:
    market = [{"commodity": "Platinum", "sell_price": plat_price, "demand": plat_demand}]
    if extra_market:
        market.extend(extra_market)
    return {
        "system_name": system_name,
        "name": name,
        "type": station_type,
        "distance": distance,
        "distance_to_arrival": distance_to_arrival,
        "system_x": coords[0],
        "system_y": coords[1],
        "system_z": coords[2],
        "system_controlling_power": power,
        "system_power_state": power_state,
        "system_power": powers if powers is not None else ([power] if power else []),
        "has_large_pad": has_large_pad,
        "large_pads": 4 if has_large_pad else 0,
        "medium_pads": medium_pads,
        "controlling_minor_faction_state": bgs_state,
        "market_updated_at": _fresh_ts(hours_ago),
        "needs_permit": needs_permit,
        "market": market,
    }


class TestCuratedSpotsDataset(unittest.TestCase):
    def test_bundled_curated_spots_loaded_and_merged(self):
        spots = load_curated_spots()
        self.assertGreaterEqual(len(spots), 80)

        macua = spots.get(("macua", normalize_ring_key("Macua", "Macua 2 A Ring")))
        self.assertIsNotNone(macua)
        self.assertTrue(macua["has_res_overlap"])
        self.assertEqual(macua["res_type"], "HazRES")
        self.assertTrue(macua["is_high_yield"])
        self.assertAlmostEqual(macua["avg_yield_pct"], 20.76, places=2)

        omicron = spots.get(("omicron capricorni b", normalize_ring_key("Omicron Capricorni B", "B 1 A Ring")))
        self.assertIsNotNone(omicron)
        self.assertTrue(omicron["is_overlap"])
        self.assertEqual(omicron["overlap_label"], "2x Overlap")

        lhs = spots.get(("lhs 3388", normalize_ring_key("LHS 3388", "2 A Ring")))
        self.assertIsNotNone(lhs)
        self.assertTrue(lhs["has_res_overlap"])

    def test_power_aliases(self):
        self.assertEqual(normalize_power_name("A. Lavigny-Duval"), "Arissa Lavigny-Duval")
        self.assertEqual(normalize_power_name("aisling duval"), "Aisling Duval")
        self.assertEqual(normalize_power_name("Any"), "")


class TestMiningPlotterLogic(unittest.TestCase):
    def _mock_http(self, bodies: List[Dict[str, Any]], stations: List[Dict[str, Any]], captured: List[Tuple[str, Dict[str, Any]]]):
        def _fn(url: str, payload: Dict[str, Any]) -> Tuple[int, Dict[str, Any]]:
            captured.append((url, payload))
            if "bodies/search" in url:
                return 200, {"count": len(bodies), "results": bodies}
            if "stations/search" in url:
                return 200, {"count": len(stations), "results": stations}
            return 404, {"error": "unknown endpoint"}
        return _fn

    def test_laser_vs_core_platinum_ring_safety(self):
        bodies = [
            _make_body(
                "CoreOnlySys",
                "CoreOnlySys 1",
                [{"name": "CoreOnlySys 1 A Ring", "type": "Metal Rich", "signals": [{"name": "Platinum", "count": 4}]}],
            ),
            _make_body(
                "LaserGoodSys",
                "LaserGoodSys 2",
                [{"name": "LaserGoodSys 2 A Ring", "type": "Metallic", "signals": [{"name": "Platinum", "count": 2}]}],
            ),
        ]
        stations = [
            _make_station("CoreOnlySys", "Core Hub", plat_price=280000),
            _make_station("LaserGoodSys", "Laser Hub", plat_price=250000),
        ]
        captured: List[Tuple[str, Dict[str, Any]]] = []
        mp = MiningPlotter(http_fn=self._mock_http(bodies, stations, captured), now_fn=lambda: NOW_UTC)

        # Laser Platinum MUST exclude Metal Rich ring!
        res_laser = mp.search_spots(
            "Sol", mining_mode="merits", merit_goal="reinforce", your_power="Aisling Duval",
            mineral="Platinum", mining_style="laser", bypass_cache=True,
        )
        self.assertTrue(res_laser["success"])
        self.assertEqual([r["mine_system"] for r in res_laser["results"]], ["LaserGoodSys"])

        # Core Platinum SHOULD include Metal Rich ring and exclude Metallic!
        res_core = mp.search_spots(
            "Sol", mining_mode="merits", merit_goal="reinforce", your_power="Aisling Duval",
            mineral="Platinum", mining_style="core", bypass_cache=True,
        )
        self.assertTrue(res_core["success"])
        self.assertEqual([r["mine_system"] for r in res_core["results"]], ["CoreOnlySys"])

    def test_reinforce_same_system_and_secondary_commodities_and_curated_badge(self):
        bodies = [
            _make_body(
                "Macua",
                "Macua 2",
                [{"name": "Macua 2 A Ring", "type": "Metallic", "signals": [{"name": "Platinum", "count": 2}]}],
                distance=42.0,
            ),
            _make_body(
                "RingOnlySys",
                "RingOnlySys 1",
                [{"name": "RingOnlySys 1 A Ring", "type": "Metallic", "signals": [{"name": "Platinum", "count": 1}]}],
                distance=10.0,
            ),
        ]
        stations = [
            _make_station(
                "Macua",
                "Macua Dock",
                plat_price=260000,
                plat_demand=8000,
                extra_market=[
                    {"commodity": "Monazite", "sell_price": 620000, "demand": 400},
                    {"commodity": "Osmium", "sell_price": 175000, "demand": 2200},
                    {"commodity": "Biowaste", "sell_price": 500, "demand": 9999},
                ],
            ),
            _make_station("MarketOnlySys", "Market Hub", plat_price=290000),
        ]
        captured: List[Tuple[str, Dict[str, Any]]] = []
        mp = MiningPlotter(http_fn=self._mock_http(bodies, stations, captured), now_fn=lambda: NOW_UTC)
        res = mp.search_spots(
            "Sol", mining_mode="merits", merit_goal="reinforce", your_power="Aisling Duval",
            mineral="Platinum", bypass_cache=True,
        )
        self.assertTrue(res["success"])
        self.assertEqual(len(res["results"]), 1)
        row = res["results"][0]
        self.assertEqual(row["mine_system"], "Macua")
        self.assertEqual(row["sell_system"], "Macua")
        self.assertEqual(row["sell_leg_ly"], 0.0)
        self.assertIn("HazRES", row["primary_ring"]["curated_badge"])
        self.assertIn("20.8%", row["primary_ring"]["curated_badge"])
        self.assertEqual([o["abbr"] for o in row["other_commodities"]], ["MON", "OSM"])

    def test_acquire_distance_spheres(self):
        bodies = [
            _make_body(
                "StrongSrc", "StrongSrc 1",
                [{"name": "StrongSrc 1 A Ring", "type": "Metallic", "signals": [{"name": "Platinum", "count": 2}]}],
                coords=(0.0, 0.0, 0.0), power="Aisling Duval", power_state="Stronghold",
            ),
            _make_body(
                "FortSrc", "FortSrc 1",
                [{"name": "FortSrc 1 A Ring", "type": "Metallic", "signals": [{"name": "Platinum", "count": 2}]}],
                coords=(100.0, 0.0, 0.0), power="Aisling Duval", power_state="Fortified",
            ),
        ]
        stations = [
            _make_station("AcqStrongOK", "Hub 1", coords=(29.0, 0.0, 0.0), power="", power_state="Unoccupied", powers=["Aisling Duval"]),
            _make_station("AcqStrongFar", "Hub 2", coords=(31.5, 0.0, 0.0), power="", power_state="Unoccupied", powers=["Aisling Duval"]),
            _make_station("AcqFortOK", "Hub 3", coords=(119.0, 0.0, 0.0), power="", power_state="Unoccupied", powers=["Aisling Duval"]),
            _make_station("AcqFortFar", "Hub 4", coords=(121.0, 0.0, 0.0), power="", power_state="Unoccupied", powers=["Aisling Duval"]),
        ]
        captured: List[Tuple[str, Dict[str, Any]]] = []
        mp = MiningPlotter(http_fn=self._mock_http(bodies, stations, captured), now_fn=lambda: NOW_UTC)
        res = mp.search_spots(
            "Sol", mining_mode="merits", merit_goal="acquire", your_power="Aisling Duval",
            mineral="Platinum", radius_ly=200, laden_jump_range_ly=15.0, bypass_cache=True,
        )
        sell_systems = {r["sell_system"] for r in res["results"]}
        self.assertEqual(sell_systems, {"AcqStrongOK", "AcqFortOK"})
        for r in res["results"]:
            self.assertEqual(r["laden_jumps"], 2)

    def test_undermine_excludes_own_power_and_filters_opponent(self):
        bodies = [
            _make_body("OwnSys", "OwnSys 1", [{"name": "OwnSys 1 A Ring", "type": "Metallic", "signals": [{"name": "Platinum", "count": 1}]}], power="Aisling Duval"),
            _make_body("TorvalSys", "TorvalSys 1", [{"name": "TorvalSys 1 A Ring", "type": "Metallic", "signals": [{"name": "Platinum", "count": 1}]}], power="Zemina Torval"),
            _make_body("WintersSys", "WintersSys 1", [{"name": "WintersSys 1 A Ring", "type": "Metallic", "signals": [{"name": "Platinum", "count": 1}]}], power="Felicia Winters"),
        ]
        stations = [
            _make_station("OwnSys", "Own Hub", power="Aisling Duval"),
            _make_station("TorvalSys", "Torval Hub", power="Zemina Torval"),
            _make_station("WintersSys", "Winters Hub", power="Felicia Winters"),
        ]
        captured: List[Tuple[str, Dict[str, Any]]] = []
        mp = MiningPlotter(http_fn=self._mock_http(bodies, stations, captured), now_fn=lambda: NOW_UTC)

        res_any = mp.search_spots("Sol", mining_mode="merits", merit_goal="undermine", your_power="Aisling Duval", bypass_cache=True)
        self.assertEqual({r["mine_system"] for r in res_any["results"]}, {"TorvalSys", "WintersSys"})

        res_opp = mp.search_spots("Sol", mining_mode="merits", merit_goal="undermine", your_power="Aisling Duval", opposing_power="Zemina Torval", bypass_cache=True)
        self.assertEqual([r["mine_system"] for r in res_opp["results"]], ["TorvalSys"])

    def test_hard_fleet_carrier_ban_in_merits_and_opt_in_in_profit(self):
        bodies = [
            _make_body("RingSys", "RingSys 1", [{"name": "RingSys 1 A Ring", "type": "Metallic", "signals": [{"name": "Platinum", "count": 2}]}], coords=(0.0, 0.0, 0.0)),
            _make_body("RivalRingSys", "RivalRingSys 1", [{"name": "RivalRingSys 1 A Ring", "type": "Metallic", "signals": [{"name": "Platinum", "count": 2}]}], coords=(5.0, 0.0, 0.0), power="Zemina Torval"),
        ]
        stations = [
            _make_station("RingSys", "FC [ABC-123]", station_type="Drake-Class Carrier", coords=(0.0, 0.0, 0.0), plat_price=310000),
            _make_station("RingSys", "NPC Port", station_type="Coriolis Starport", coords=(0.0, 0.0, 0.0), plat_price=240000),
            _make_station("RivalRingSys", "Rival FC [XYZ-999]", station_type="Drake-Class Carrier", coords=(5.0, 0.0, 0.0), power="Zemina Torval", plat_price=295000),
        ]
        captured: List[Tuple[str, Dict[str, Any]]] = []
        mp = MiningPlotter(http_fn=self._mock_http(bodies, stations, captured), now_fn=lambda: NOW_UTC)

        # Even if caller forces include_fleet_carriers=True, Merits MUST ban them
        for goal in ("reinforce", "acquire", "undermine"):
            captured.clear()
            res_m = mp.search_spots(
                "Sol", mining_mode="merits", merit_goal=goal, your_power="Aisling Duval",
                include_fleet_carriers=True, bypass_cache=True,
            )
            stn_payload = next(p for u, p in captured if "stations/search" in u)
            self.assertEqual(stn_payload["filters"]["type"]["value"], PERMANENT_NPC_STATION_TYPES)
            self.assertFalse(any(r["sell_is_carrier"] for r in res_m["results"]))
            self.assertFalse(res_m["query"]["include_fleet_carriers"])

        # Profit mode: default excludes Fleet Carriers
        captured.clear()
        res_p_def = mp.search_spots("Sol", mining_mode="profit", include_fleet_carriers=False, bypass_cache=True)
        self.assertEqual(res_p_def["results"][0]["sell_station"], "NPC Port")

        # Profit mode: opt-in allows Fleet Carriers
        captured.clear()
        res_p_fc = mp.search_spots("Sol", mining_mode="profit", include_fleet_carriers=True, bypass_cache=True)
        stn_payload_fc = next(p for u, p in captured if "stations/search" in u)
        self.assertNotIn("type", stn_payload_fc["filters"])
        self.assertEqual(res_p_fc["results"][0]["sell_station"], "FC [ABC-123]")
        self.assertTrue(res_p_fc["results"][0]["sell_is_carrier"])

    def test_extra_filters_age_ls_bgs_permit_demand_pad_curated(self):
        bodies = [
            _make_body("Macua", "Macua 2", [{"name": "Macua 2 A Ring", "type": "Metallic", "signals": [{"name": "Platinum", "count": 2}]}], distance_to_arrival=1200.0),
            _make_body("Sol", "Sol 1", [{"name": "Sol 1 A Ring", "type": "Metallic", "signals": [{"name": "Platinum", "count": 2}]}], needs_permit=True),
            _make_body("PlainSys", "PlainSys 1", [{"name": "PlainSys 1 A Ring", "type": "Metallic", "signals": [{"name": "Platinum", "count": 1}]}], distance_to_arrival=9000.0),
        ]
        stations = [
            _make_station("Macua", "Macua Fresh L", bgs_state="Boom", plat_demand=1000, hours_ago=4.0, has_large_pad=True, distance_to_arrival=800.0),
            _make_station("Sol", "Sol Hub", bgs_state="Boom", plat_demand=5000, hours_ago=1.0, needs_permit=True),
            _make_station("PlainSys", "Plain Outpost", bgs_state="Bust", plat_demand=200, hours_ago=72.0, has_large_pad=False, distance_to_arrival=5000.0),
        ]
        captured: List[Tuple[str, Dict[str, Any]]] = []
        mp = MiningPlotter(http_fn=self._mock_http(bodies, stations, captured), now_fn=lambda: NOW_UTC)

        # Permit excluded, curated_filter=res_overlap, bulk_tax_warning triggered when cargo=512 (demand 1000 < 2048)
        res = mp.search_spots(
            "Lave", mining_mode="profit", exclude_permit=True, curated_filter="res_overlap",
            max_age_hours=24.0, max_ls=2000, bgs_state="Boom", min_pad="L", cargo_capacity=512, bypass_cache=True,
        )
        self.assertEqual([r["mine_system"] for r in res["results"]], ["Macua"])
        self.assertTrue(res["results"][0]["bulk_tax_warning"])

        # Missing power error in merits mode
        res_err = mp.search_spots("Sol", mining_mode="merits", your_power="", bypass_cache=True)
        self.assertFalse(res_err["success"])


class TestPlotterAndExtensionIntegration(unittest.TestCase):
    def test_plotter_set_mining_route_and_journal_auto_advance(self):
        self.assertIn("mining", VALID_ROUTE_TYPES)
        self.assertIn("mining", ROUTE_LABELS)
        copied_hops: List[str] = []
        with tempfile.TemporaryDirectory() as tmp:
            state_path = os.path.join(tmp, "plotter_state.json")
            pm = ElitePlotterManager(state_path=state_path, clipboard_fn=lambda s: (copied_hops.append(s) or True))

            cand = {
                "mining_mode": "merits",
                "merit_goal": "acquire",
                "mineral": "Platinum",
                "mining_style": "laser",
                "your_power": "Aisling Duval",
                "mine_system": "LTT 4428",
                "mine_distance_ly": 40.0,
                "mine_power": "Aisling Duval",
                "mine_power_state": "Stronghold",
                "primary_ring": {
                    "ring_name": "LTT 4428 DE 2 A Ring",
                    "short_ring_name": "DE 2 A Ring",
                    "ring_type": "Metallic",
                    "reserve_level": "Pristine",
                    "hotspot_count": 3,
                    "curated_badge": "High-Yield 22.0%",
                },
                "sell_system": "TargetAcq",
                "sell_station": "Acq Gateway",
                "sell_pad_size": "L",
                "sell_price": 255000,
                "demand": 6000,
                "sell_leg_ly": 18.5,
                "laden_jumps": 1,
                "market_age_label": "2h ago",
            }
            res = pm.set_mining_route(cand, set_active=True)
            self.assertTrue(res["success"])
            self.assertEqual(res["active_route_type"], "mining")
            self.assertEqual(copied_hops[-1], "LTT 4428")

            # MiningRefined in mine system advances Hop 1 -> Hop 2 and copies sell system!
            adv1 = pm.handle_journal_event(
                "MiningRefined",
                {"event": "MiningRefined", "Type": "$platinum_name;"},
                state_snapshot={"star_system": "LTT 4428"},
            )
            self.assertIn("mining", adv1["advanced"])
            self.assertEqual(copied_hops[-1], "TargetAcq")
            hops = pm.get_snapshot()["routes"]["mining"]["hops"]
            self.assertEqual(hops[0]["status"], "completed")
            self.assertEqual(hops[1]["status"], "current")

            # Docking at sell station completes Hop 2
            adv2 = pm.handle_journal_event("Docked", {"event": "Docked", "StarSystem": "TargetAcq", "StationName": "Acq Gateway"})
            self.assertIn("mining", adv2["advanced"])
            self.assertEqual(pm.get_snapshot()["routes"]["mining"]["hops"][1]["status"], "completed")

    def test_extension_tool_and_bridge_actions(self):
        class _FakeDispatcher:
            def __init__(self):
                self.tools = {}
            def register(self, name, description="", parameters=None):
                def _wrap(fn):
                    self.tools[name] = fn
                    return fn
                return _wrap

        class _FakeAdapter:
            game_id = "elite_dangerous"
            def get_state(self):
                return {
                    "star_system": "Lave",
                    "star_pos": [75.0, 48.0, 70.0],
                    "ship_pad_size": "L",
                    "cargo_capacity": 256,
                    "laden_jump_range": 28.5,
                    "current_jump_range": 34.0,
                }

        class _FakeGM:
            def __init__(self, plotter):
                self.active_telemetry_adapter = _FakeAdapter()
                self.ed_plotter = plotter

        bodies = [_make_body("Macua", "Macua 2", [{"name": "Macua 2 A Ring", "type": "Metallic", "signals": [{"name": "Platinum", "count": 2}]}], distance=35.0)]
        stations = [_make_station("Macua", "Macua Port", plat_price=262000, plat_demand=4000, has_large_pad=True)]

        with tempfile.TemporaryDirectory() as tmp:
            pm = ElitePlotterManager(state_path=os.path.join(tmp, "plotter.json"), clipboard_fn=lambda _: True)
            ext = EliteDangerousExtension()
            ext.plotter = pm
            ext.bgs_powerplay.handle_journal_event("Powerplay", {"event": "Powerplay", "Power": "Aisling Duval", "Rank": 12, "Merits": 5000})
            ext.mining_plotter = MiningPlotter(
                http_fn=lambda url, p: (200, {"results": bodies if "bodies" in url else stations}),
                now_fn=lambda: NOW_UTC,
            )

            gm = _FakeGM(pm)
            disp = _FakeDispatcher()
            names = ext.register_tools(disp, gm)
            self.assertIn("plan_mining_route", names)
            self.assertIn("plan_mining_route", ext.get_system_prompt_hint("elite_dangerous"))

            # Voice/LLM default invocation: "Soleneth, start a mining for merits near me"
            tool_res = disp.tools["plan_mining_route"]()
            self.assertTrue(tool_res["success"])
            self.assertEqual(tool_res["mining_mode"], "merits")
            self.assertEqual(tool_res["merit_goal"], "reinforce")
            self.assertEqual(tool_res["mine_system"], "Macua")
            self.assertEqual(pm.get_snapshot()["active_route_type"], "mining")

            # Direct UI search action
            srch = ext.handle_bridge_action("mining_search_spots", {"mining_mode": "profit"}, game_manager=gm)
            self.assertTrue(srch["success"])
            self.assertEqual(srch["ext_action"], "mining_search_spots")
            self.assertEqual(srch["total_found"], 1)

            # Direct candidate plot action
            plt_res = ext.handle_bridge_action("mining_plot_candidate", {"candidate": srch["results"][0]}, game_manager=gm)
            self.assertTrue(plt_res["success"])
            self.assertEqual(plt_res["route_type"], "mining")


class TestUiTemplatesHaveMiningHooks(unittest.TestCase):
    def test_panel_companion_hud_contain_mining_hooks(self):
        base = Path("assets/game_modules/elite_dangerous")
        panel = (base / "panel.html").read_text(encoding="utf-8")
        companion = (base / "companion.html").read_text(encoding="utf-8")
        hud = (base / "hud.html").read_text(encoding="utf-8")

        for token in (
            'data-bridge-route="mining"',
            'data-inline-plot-mode="mining"',
            'data-mining-mode="profit"',
            'data-mining-mode="merits"',
            'data-mining-goal="reinforce"',
            'data-mining-goal="acquire"',
            'data-mining-goal="undermine"',
            'chkPlotFormMiningIncludeFC',
            'mining_search_spots',
            'mining_plot_candidate',
        ):
            self.assertIn(token, panel, f"Missing {token} in panel.html")

        for token in (
            'data-route="mining"',
            'data-phone-plot-mode="mining"',
            'data-phone-mining-mode="profit"',
            'data-phone-mining-mode="merits"',
            'data-phone-mining-goal="reinforce"',
            'data-phone-mining-goal="acquire"',
            'data-phone-mining-goal="undermine"',
            'chkPhonePlotMiningFC',
        ):
            self.assertIn(token, companion, f"Missing {token} in companion.html")

        for token in ('mining: "⛏️ MINING"', 'activeSpanshType === "mining"'):
            self.assertIn(token, hud, f"Missing {token} in hud.html")

        settings_html = Path("ui/static/index.html").read_text(encoding="utf-8")
        settings_js = Path("ui/static/games_tab.js").read_text(encoding="utf-8")
        for token in (
            'id="plotter-card-mining"',
            'data-settings-mining-mode="profit"',
            'data-settings-mining-mode="merits"',
            'data-settings-mining-goal="reinforce"',
            'data-settings-mining-goal="acquire"',
            'data-settings-mining-goal="undermine"',
            'id="btn-settings-search-mining"',
            'id="btn-settings-plot-mining"',
        ):
            self.assertIn(token, settings_html, f"Missing {token} in ui/static/index.html")
        for token in ("renderMiningTable", "mining_search_spots", "mining_plot_candidate", "btn-settings-plot-mining"):
            self.assertIn(token, settings_js, f"Missing {token} in ui/static/games_tab.js")


if __name__ == "__main__":
    unittest.main()
