import json
import math
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


class TestEliteWorkOrderB(unittest.TestCase):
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

    def test_surface_nav_math_waypoints_and_radar(self):
        from assets.game_modules.elite_dangerous.surface_nav import (
            SurfaceNavManager,
            haversine_distance_m,
            initial_bearing_deg,
            project_tangent_plane_m,
            relative_turn_delta_deg,
        )

        # Spherical haversine distance: 1 degree latitude on R=1,000,000m sphere
        r_m = 1_000_000.0
        expected_1deg = r_m * math.pi / 180.0
        self.assertAlmostEqual(haversine_distance_m(0.0, 0.0, 1.0, 0.0, r_m), expected_1deg, delta=1.0)

        # Forward initial bearings: N / E / S / W / NE
        self.assertAlmostEqual(initial_bearing_deg(0.0, 0.0, 1.0, 0.0), 0.0, delta=0.5)
        self.assertAlmostEqual(initial_bearing_deg(0.0, 0.0, 0.0, 1.0), 90.0, delta=0.5)
        self.assertAlmostEqual(initial_bearing_deg(1.0, 0.0, 0.0, 0.0), 180.0, delta=0.5)
        self.assertAlmostEqual(initial_bearing_deg(0.0, 1.0, 0.0, 0.0), 270.0, delta=0.5)
        self.assertAlmostEqual(initial_bearing_deg(0.0, 0.0, 1.0, 1.0), 45.0, delta=0.5)

        # Relative turn delta with 0/360 wrapping
        self.assertAlmostEqual(relative_turn_delta_deg(350.0, 10.0), 20.0, delta=0.1)
        self.assertAlmostEqual(relative_turn_delta_deg(10.0, 350.0), -20.0, delta=0.1)
        self.assertAlmostEqual(abs(relative_turn_delta_deg(0.0, 180.0)), 180.0, delta=0.1)

        # Tangent plane projection (East=+x, North=+y, antimeridian wrap)
        dx_n, dy_n = project_tangent_plane_m(0.0, 0.0, 0.01, 0.0, r_m)
        self.assertAlmostEqual(dx_n, 0.0, delta=0.5)
        self.assertGreater(dy_n, 150.0)

        dx_e, dy_e = project_tangent_plane_m(0.0, 0.0, 0.0, 0.01, r_m)
        self.assertGreater(dx_e, 150.0)
        self.assertAlmostEqual(dy_e, 0.0, delta=0.5)

        dx_wrap, dy_wrap = project_tangent_plane_m(0.0, 179.99, 0.0, -179.99, r_m)
        self.assertGreater(dx_wrap, 0.0)
        self.assertLess(dx_wrap, 1000.0)
        self.assertAlmostEqual(dy_wrap, 0.0, delta=0.5)

        # SurfaceNavManager waypoint tracking, arrival threshold, exobio radar, and reset
        nav = SurfaceNavManager(arrival_threshold_m=150.0)
        set_res = nav.set_waypoint(10.05, 20.0, label="Bio Patch")
        self.assertTrue(set_res["success"])

        nav.update_from_telemetry(
            "StatusUpdate",
            {"Latitude": 10.0, "Longitude": 20.0, "Heading": 350.0, "Altitude": 420.0, "PlanetRadius": r_m, "BodyName": "Synuefe AA-B 1"},
        )
        snap = nav.build_snapshot(
            active_sample={
                "species": "Stratum Tectonicas",
                "genus": "Stratum",
                "display_name": "Stratum Tectonicas",
                "sample_count": 2,
                "min_distance_m": 500.0,
                "samples": [(10.001, 20.0), (10.05, 20.0)],
            }
        )
        self.assertTrue(snap["active_surface"])
        self.assertIsNotNone(snap["waypoint"])
        self.assertFalse(snap["waypoint"]["arrived"])
        self.assertAlmostEqual(snap["waypoint"]["bearing_deg"], 0.0, delta=1.0)
        self.assertAlmostEqual(snap["waypoint"]["turn_delta_deg"], 10.0, delta=1.0)
        # Sample #1 at +0.001 deg (~17.5m on R=1000km -> <500m) makes clear_of_all False
        self.assertIsNotNone(snap["radar"])
        self.assertFalse(snap["radar"]["clear_of_all"])
        self.assertEqual(len(snap["radar"]["points"]), 2)

        # Move within 150m of waypoint and >=500m from both samples
        nav.update_from_telemetry(
            "StatusUpdate",
            {"Latitude": 10.05, "Longitude": 20.0005, "Heading": 0.0, "PlanetRadius": r_m},
        )
        snap2 = nav.build_snapshot(
            active_sample={
                "species": "Stratum Tectonicas",
                "genus": "Stratum",
                "display_name": "Stratum Tectonicas",
                "sample_count": 1,
                "min_distance_m": 500.0,
                "samples": [(10.0, 20.0)],
            }
        )
        self.assertTrue(snap2["waypoint"]["arrived"])
        self.assertTrue(snap2["radar"]["clear_of_all"])

        # Auto-clear on LeaveBody and FSDJump
        nav.update_from_telemetry("LeaveBody", {"event": "LeaveBody"})
        snap3 = nav.build_snapshot()
        self.assertIsNone(snap3["waypoint"])
        self.assertFalse(snap3["active_surface"])

        nav.set_waypoint(1.0, 2.0, label="Ruins")
        nav.update_from_telemetry("StatusUpdate", {"Latitude": 1.0, "Longitude": 2.0, "BodyName": "Body A"})
        nav.update_from_telemetry("FSDJump", {"event": "FSDJump", "StarSystem": "Next Sys"})
        snap4 = nav.build_snapshot()
        self.assertIsNone(snap4["waypoint"])
        self.assertFalse(snap4["active_surface"])

    def test_high_g_terraformable_rocky_and_anomaly_callouts(self):
        from assets.game_modules.elite_dangerous.callouts import (
            CALLOUT_TOGGLES,
            EARTH_GRAVITY_MS2,
            EliteCalloutsEngine,
            classify_body_anomalies,
        )

        # Verify CALLOUT_TOGGLES preserves the exact 4 keys
        self.assertEqual(
            [t["key"] for t in CALLOUT_TOGGLES],
            ["exobiology", "fss_bio_predictor", "mining_prospector", "bgs_powerplay"],
        )

        # Verify classify_body_anomalies covers all 6 anomaly classes
        parent_ringed = {
            "BodyID": 10,
            "Radius": 10_000_000.0,
            "Rings": [{"InnerRad": 25_000_000.0, "OuterRad": 45_000_000.0, "Name": "Parent A Ring", "RingClass": "eRingClass_Icy"}],
        }
        anomalous_planet = {
            "BodyID": 20,
            "Landable": True,
            "SurfaceGravity": 2.8 * EARTH_GRAVITY_MS2,
            "Rings": [{"Name": "B Ring", "RingClass": "eRingClass_Metallic"}],
            "OrbitalPeriod": 18000.0,
            "Eccentricity": 0.91,
        }
        planet_tags = classify_body_anomalies(anomalous_planet)
        for expected in ("HIGH-G", "RINGED LANDABLE", "FAST ORBIT", "EXTREME ECCENTRICITY"):
            self.assertIn(expected, planet_tags)

        moon_close_shepherd = {
            "BodyID": 21,
            "Parents": [{"Planet": 10}],
            "SemiMajorAxis": 28_000_000.0,  # <= 3 * 10M AND within parent ring [25M, 45M]
        }
        moon_tags = classify_body_anomalies(moon_close_shepherd, parent_body=parent_ringed)
        self.assertIn("CLOSE MOON", moon_tags)
        self.assertIn("SHEPHERD MOON", moon_tags)

        with tempfile.TemporaryDirectory() as tmp:
            gm = self._make_game_manager(os.path.join(tmp, "games"))
            emitted = []
            now_val = [100.0]
            eng = EliteCalloutsEngine(
                game_manager=gm,
                callout_dispatcher=lambda p: emitted.append(p),
                clock=lambda: now_val[0],
            )

            # Register Scan gravity for 3 landable bodies (1.4G, 1.8G, 2.8G)
            for bid, bname, grav_g in (
                (1, "TestSys 1", 1.4),
                (2, "TestSys 2", 1.8),
                (3, "TestSys 3", 2.8),
            ):
                eng.handle_telemetry_event(
                    "elite_dangerous",
                    "Scan",
                    {
                        "event": "Scan",
                        "StarSystem": "TestSys",
                        "BodyName": bname,
                        "BodyID": bid,
                        "Landable": True,
                        "SurfaceGravity": grav_g * EARTH_GRAVITY_MS2,
                        "PlanetClass": "High metal content body",
                    },
                )

            emitted.clear()
            # 1.4G -> below 1.5G threshold -> no warning
            eng.handle_telemetry_event("elite_dangerous", "ApproachBody", {"event": "ApproachBody", "StarSystem": "TestSys", "BodyName": "TestSys 1", "BodyID": 1})
            self.assertEqual(len(emitted), 0)

            # 1.8G -> caution
            eng.handle_telemetry_event("elite_dangerous", "ApproachBody", {"event": "ApproachBody", "StarSystem": "TestSys", "BodyName": "TestSys 2", "BodyID": 2})
            self.assertEqual(len(emitted), 1)
            self.assertIn("caution", emitted[-1]["text"].lower())

            # Dedup repeat ApproachBody for 1.8G body
            eng.handle_telemetry_event("elite_dangerous", "ApproachBody", {"event": "ApproachBody", "StarSystem": "TestSys", "BodyName": "TestSys 2", "BodyID": 2})
            self.assertEqual(len(emitted), 1)

            # 2.8G -> urgent warning
            eng.handle_telemetry_event("elite_dangerous", "ApproachBody", {"event": "ApproachBody", "StarSystem": "TestSys", "BodyName": "TestSys 3", "BodyID": 3})
            self.assertEqual(len(emitted), 2)
            self.assertIn("warning", emitted[-1]["text"].lower())

            # Terraformable Rocky Body FSS callout (nav)
            emitted.clear()
            eng.handle_telemetry_event(
                "elite_dangerous",
                "Scan",
                {
                    "event": "Scan",
                    "StarSystem": "TestSys",
                    "BodyName": "TestSys 4",
                    "BodyID": 4,
                    "PlanetClass": "Rocky body",
                    "TerraformState": "Terraformable",
                },
            )
            self.assertTrue(any("terraformable rocky" in e["text"].lower() for e in emitted))

            # Anomaly voice throttling: 4 anomalous scans in same system -> capped at 3 anomaly callouts
            emitted.clear()
            for idx in range(10, 14):
                eng.handle_telemetry_event(
                    "elite_dangerous",
                    "Scan",
                    {
                        "event": "Scan",
                        "StarSystem": "AnomSys",
                        "BodyName": f"AnomSys {idx}",
                        "BodyID": idx,
                        "Landable": True,
                        "Rings": [{"Name": f"Ring {idx}", "RingClass": "eRingClass_Icy"}],
                        "Eccentricity": 0.92,
                    },
                )
            anom_calls = [e for e in emitted if e.get("category") == "fss_anomaly"]
            self.assertEqual(len(anom_calls), 3)

            # Jump resets high-g and anomaly callout throttles
            eng.handle_telemetry_event("elite_dangerous", "FSDJump", {"event": "FSDJump", "StarSystem": "FreshSys"})
            emitted.clear()
            eng.handle_telemetry_event(
                "elite_dangerous",
                "Scan",
                {
                    "event": "Scan",
                    "StarSystem": "FreshSys",
                    "BodyName": "FreshSys 1",
                    "BodyID": 1,
                    "Landable": True,
                    "Rings": [{"Name": "Fresh Ring", "RingClass": "eRingClass_Icy"}],
                },
            )
            self.assertTrue(any(e.get("category") == "fss_anomaly" for e in emitted))

    def test_system_intel_attaches_anomalies(self):
        from assets.game_modules.elite_dangerous.system_intel import EDSystemIntelManager

        with tempfile.TemporaryDirectory() as tmp:
            jdir = Path(tmp)
            jfile = jdir / "Journal.2026-12-07T100000.01.log"
            events = [
                {"event": "Location", "timestamp": "2026-12-07T10:00:00Z", "StarSystem": "SigmaSys", "SystemAddress": 999},
                {
                    "event": "Scan",
                    "timestamp": "2026-12-07T10:01:00Z",
                    "StarSystem": "SigmaSys",
                    "BodyName": "SigmaSys 1",
                    "BodyID": 1,
                    "PlanetClass": "High metal content body",
                    "Landable": True,
                    "SurfaceGravity": 20.0,
                    "Radius": 8_000_000.0,
                    "Rings": [{"Name": "SigmaSys 1 A Ring", "RingClass": "eRingClass_Rocky", "InnerRad": 18_000_000.0, "OuterRad": 35_000_000.0}],
                },
                {
                    "event": "Scan",
                    "timestamp": "2026-12-07T10:02:00Z",
                    "StarSystem": "SigmaSys",
                    "BodyName": "SigmaSys 1 a",
                    "BodyID": 2,
                    "PlanetClass": "Rocky body",
                    "Landable": True,
                    "Parents": [{"Planet": 1}],
                    "SemiMajorAxis": 21_000_000.0,
                    "OrbitalPeriod": 14400.0,
                },
            ]
            jfile.write_text("\n".join(json.dumps(e) for e in events) + "\n", encoding="utf-8")

            mgr = EDSystemIntelManager(
                edsm_fetcher=lambda *a, **kw: None,
                journal_paths=[str(jfile)],
                spansh_fetcher=lambda *a, **kw: None,
            )
            intel = mgr.build_system_intel_sync("SigmaSys")
            bodies = {b["name"]: b for b in intel["bodies"]}
            self.assertIn("HIGH-G", bodies["SigmaSys 1"]["anomalies"])
            self.assertIn("RINGED LANDABLE", bodies["SigmaSys 1"]["anomalies"])
            self.assertIn("CLOSE MOON", bodies["SigmaSys 1 a"]["anomalies"])
            self.assertIn("SHEPHERD MOON", bodies["SigmaSys 1 a"]["anomalies"])
            self.assertIn("FAST ORBIT", bodies["SigmaSys 1 a"]["anomalies"])

    def test_plotter_carrier_and_road_to_riches_and_auto_advance(self):
        from assets.game_modules.elite_dangerous.plotter import ElitePlotterManager

        with tempfile.TemporaryDirectory() as tmp:
            copied = []
            state_path = os.path.join(tmp, "plotter_state.json")

            def fake_http(method, url, params=None, timeout=15.0):
                if method == "POST" and "fleetcarrier/route" in url:
                    return 200, {"job": "fc_job_1"}
                if method == "POST" and "riches/route" in url:
                    return 200, {"job": "r2r_job_1"}
                if method == "GET" and "fc_job_1" in url:
                    return 200, {
                        "status": "ok",
                        "result": {
                            "distance": 950.0,
                            "jumps": [
                                {"name": "Sol", "distance": 0.0, "distance_to_destination": 950.0, "fuel_used": 0, "fuel_in_tank": 1000},
                                {"name": "Sothis", "distance": 490.0, "distance_to_destination": 460.0, "fuel_used": 92, "fuel_in_tank": 908, "tritium_in_market": 500, "restock_tritium": True, "has_icy_ring": True},
                                {"name": "Robigo", "distance": 460.0, "distance_to_destination": 0.0, "fuel_used": 88, "fuel_in_tank": 920},
                            ],
                        },
                    }
                if method == "GET" and "r2r_job_1" in url:
                    return 200, {
                        "status": "ok",
                        "result": [
                            {
                                "name": "Sol",
                                "distance": 0.0,
                                "jumps": 0,
                                "bodies": [],
                            },
                            {
                                "name": "HIP 1234",
                                "distance": 22.5,
                                "jumps": 1,
                                "bodies": [
                                    {"name": "HIP 1234 2", "subtype": "Earth-like world", "distance_to_arrival": 420.0, "estimated_scan_value": 1_100_000, "estimated_mapping_value": 3_200_000},
                                ],
                            },
                            {
                                "name": "HIP 5678",
                                "distance": 45.0,
                                "jumps": 2,
                                "bodies": [
                                    {"name": "HIP 5678 A 1", "subtype": "Water world", "distance_to_arrival": 850.0, "estimated_scan_value": 600_000, "estimated_mapping_value": 2_100_000},
                                ],
                            },
                        ],
                    }
                return 200, {"status": "ok", "result": []}

            pm = ElitePlotterManager(
                state_path=state_path,
                http_fn=fake_http,
                clipboard_fn=lambda s: (copied.append(s) or True),
                poll_interval_sec=0.01,
            )

            # 1. Fleet Carrier route + CarrierJump/Location advance
            fc_res = pm.plot_carrier_route(destination="Robigo", source="Sol", capacity_used=1200, tritium_fuel=1000)
            self.assertTrue(fc_res["success"])
            self.assertEqual(fc_res["route_type"], "carrier")
            self.assertEqual(fc_res["total_hops"], 3)
            self.assertEqual(fc_res["total_tritium_used"], 180)
            self.assertEqual(fc_res["restock_stops"], 1)
            self.assertEqual(fc_res["next_hop"], "Sothis")
            self.assertEqual(copied[-1], "Sothis")
            self.assertEqual(pm.get_snapshot()["active_route_type"], "carrier")
            sothis_hop = fc_res["route"]["hops"][1]
            self.assertTrue(sothis_hop["has_icy_ring"])
            self.assertEqual(sothis_hop["tritium_in_market"], 500)

            pm.handle_journal_event("CarrierJump", {"event": "CarrierJump", "StarSystem": "Sothis"})
            self.assertEqual(copied[-1], "Robigo")
            snap_fc = pm.get_snapshot()["routes"]["carrier"]
            self.assertEqual(snap_fc["current_hop_index"], 3)

            # 2. Road to Riches (loop mode) + FSDJump auto-advance
            pm.handle_journal_event("Location", {"event": "Location", "StarSystem": "Sol"})
            r2r_res = pm.plot_road_to_riches(source="Sol", destination=None, jump_range=45.0, radius=30, max_results=20, min_value=500000)
            self.assertTrue(r2r_res["success"])
            self.assertEqual(r2r_res["route_type"], "riches")
            self.assertIn("Loop", r2r_res["destination_system"])
            self.assertEqual(r2r_res["est_total_value"], 5_300_000)
            self.assertEqual(r2r_res["next_hop"], "HIP 1234")
            self.assertEqual(copied[-1], "HIP 1234")
            self.assertEqual(pm.get_snapshot()["active_route_type"], "riches")

            pm.handle_journal_event("FSDJump", {"event": "FSDJump", "StarSystem": "HIP 1234"})
            self.assertEqual(copied[-1], "HIP 5678")

            # Point-to-point check
            r2r_p2p = pm.plot_road_to_riches(source="Sol", destination="HIP 5678", jump_range=45.0)
            self.assertTrue(r2r_p2p["success"])
            self.assertEqual(r2r_p2p["destination_system"], "HIP 5678")

    def test_extension_surface_nav_and_plotter_bridge_actions_and_tools(self):
        from assets.game_modules.elite_dangerous.extension import EliteDangerousExtension
        from assets.game_modules.elite_dangerous.plotter import ElitePlotterManager

        with tempfile.TemporaryDirectory() as tmp:
            gm = self._make_game_manager(os.path.join(tmp, "games"))
            ext = EliteDangerousExtension()
            ext.game_manager = gm

            # Inject offline plotter
            pm = ElitePlotterManager(
                state_path=os.path.join(tmp, "plotter.json"),
                http_fn=lambda m, u, p=None, t=15.0: (
                    200,
                    {
                        "status": "ok",
                        "result": [
                            {"name": "Sol", "distance": 0.0, "jumps": 0, "bodies": []},
                            {"name": "Lave", "distance": 15.0, "jumps": 1, "bodies": [{"name": "Lave 2", "estimated_mapping_value": 1_200_000}]},
                        ],
                    }
                    if "riches" in u
                    else {
                        "status": "ok",
                        "result": {"jumps": [{"name": "Sol", "distance": 0.0}, {"name": "Colonia", "distance": 500.0, "fuel_used": 95}]},
                    }
                ),
                clipboard_fn=lambda _s: True,
                poll_interval_sec=0.01,
            )
            ext.plotter = pm

            # Bridge actions for surface waypoint + enrichment
            res_set = ext.handle_bridge_action(
                "set_surface_waypoint",
                {"lat": 12.34, "lon": -56.78, "label": "Geyser"},
                game_manager=gm,
            )
            self.assertTrue(res_set["success"])
            self.assertEqual(res_set["ed_surface_nav"]["waypoint"]["label"], "Geyser")

            enriched = ext.enrich_panel_telemetry("elite_dangerous", {"latitude": 12.0, "longitude": -56.78, "heading": 0.0, "planet_radius": 1_000_000.0}, gm)
            self.assertIn("ed_surface_nav", enriched)
            self.assertTrue(enriched["ed_surface_nav"]["active_surface"])
            self.assertEqual(enriched["ed_surface_nav"]["waypoint"]["label"], "Geyser")

            res_clr = ext.handle_bridge_action("clear_surface_waypoint", {}, game_manager=gm)
            self.assertTrue(res_clr["success"])
            self.assertIsNone(res_clr["ed_surface_nav"]["waypoint"])

            # Bridge actions for Spansh plot + clear
            res_fc = ext.handle_bridge_action(
                "plot_spansh_route",
                {"route_type": "carrier", "source": "Sol", "destination": "Colonia", "tritium_fuel": 1000, "capacity_used": 500},
                game_manager=gm,
            )
            self.assertTrue(res_fc["success"])
            self.assertEqual(res_fc["route_type"], "carrier")

            res_clr_route = ext.handle_bridge_action("clear_active_route", {"route_type": "carrier"}, game_manager=gm)
            self.assertTrue(res_clr_route["success"])

            # LLM tools registration via dummy dispatcher
            registered = {}

            class DummyDispatcher:
                def register(self, name, description="", parameters=None):
                    def deco(fn):
                        registered[name] = fn
                        return fn
                    return deco

            names = ext.register_tools(DummyDispatcher(), game_manager=gm, engine=None)
            for req_tool in ("manage_surface_waypoint", "plot_carrier_route", "plot_road_to_riches"):
                self.assertIn(req_tool, names)
                self.assertIn(req_tool, registered)

            t_r2r = registered["plot_road_to_riches"](source="Sol", jump_range=40.0)
            self.assertTrue(t_r2r["success"])
            t_wp = registered["manage_surface_waypoint"](action="set", latitude=5.0, longitude=6.0, label="Ruins")
            self.assertTrue(t_wp["success"])

    def test_module_json_and_ui_work_order_b_compliance(self):
        mod_path = REPO_ROOT / "assets/game_modules/elite_dangerous/module.json"
        mod = json.loads(mod_path.read_text(encoding="utf-8"))
        status_fields = mod.get("telemetry", {}).get("status_fields", {})
        for key, spec in (("heading", "Heading"), ("altitude", "Altitude")):
            self.assertIn(key, status_fields)
            self.assertEqual(status_fields[key]["path"], spec)
            self.assertTrue(status_fields[key].get("allow_none"))

        panel_html = (REPO_ROOT / "assets/game_modules/elite_dangerous/panel.html").read_text(encoding="utf-8")
        companion_html = (REPO_ROOT / "assets/game_modules/elite_dangerous/companion.html").read_text(encoding="utf-8")

        # 10-tab desktop / 11-tab companion layout (Piracy tab added after Career)
        self.assertEqual(len(re.findall(r'class="icarus-tab-btn[^"]*"\s+data-tab="([^"]+)"', panel_html)), 10)
        self.assertEqual(len(re.findall(r'class="subtab-btn[^"]*"\s+data-subtab="([^"]+)"', companion_html)), 11)

        # Fenced blocks, SVG radar, and all 5 route modes on both surfaces
        for name, html, svg_id in (
            ("panel.html", panel_html, "surfaceRadarSvg"),
            ("companion.html", companion_html, "phoneSurfaceRadarSvg"),
        ):
            self.assertIn("/* === SURFACE NAV & EXOBIO RADAR === */", html, name)
            self.assertIn("/* === ROUTE PLOTTER FORM === */", html, name)
            self.assertIn(f'<svg id="{svg_id}"', html, name)
            for rt in ("neutron", "cargo", "xeno", "carrier", "riches"):
                self.assertIn(f'"{rt}"', html.replace("'", '"'), f"{name} missing route mode {rt}")

            # Zero CSP / validate_modules.py forbidden patterns
            for bad in (
                "fetch(",
                "XMLHttpRequest",
                "WebSocket",
                "EventSource",
                "sendBeacon(",
                "window.open(",
                "pywebview",
                "allow-same-origin",
                "onclick=",
                "http://",
                "https://",
            ):
                self.assertNotIn(bad, html, f"Forbidden token {bad!r} found in {name}")


if __name__ == "__main__":
    unittest.main()
