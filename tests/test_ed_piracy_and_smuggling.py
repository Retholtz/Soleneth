"""
Tests for Elite Dangerous 4.5.0.0 Piracy Tab, Smuggling Corridor Planner,
Controls Rework, and Auto-Manifest Scan Neutraliser:
- journal_indexer.py: Criminal system/port/Record Cleaner schema, Location indexing, and local queries
- underworld.py: Contraband catalog, live Market.json IllegalElsewhere detection, mocked Spansh finders & 2-leg corridors
- extension.py: ManifestScanDetected emission on Enforcer/Police/Pirate scan hails & commuter/completion exclusion
- eddn_sync.py & callouts.py: LocalUnconfirmedPowerBounty / LocalUnconfirmedPowerFine stripping & Tactical callouts
- Structural UI & module.json checks for Piracy tab, Controls rework, US scan aliases, <1 MB panel budgets, and CSP safety
"""

import json
import os
import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock

from core.game_extensions import load_bundled_submodule

_indexer = load_bundled_submodule("elite_dangerous", "journal_indexer")
_underworld = load_bundled_submodule("elite_dangerous", "underworld")
_ext_mod = load_bundled_submodule("elite_dangerous", "extension")
_eddn = load_bundled_submodule("elite_dangerous", "eddn_sync")
_callouts = load_bundled_submodule("elite_dangerous", "callouts")

_ED_DIR = Path(__file__).resolve().parent.parent / "assets" / "game_modules" / "elite_dangerous"

_FORBIDDEN_CSP_PATTERNS = (
    "fetch(",
    "XMLHttpRequest",
    "WebSocket",
    "EventSource",
    "sendBeacon(",
    "window.open(",
    "pywebview",
    "allow-same-origin",
)


class _FakeGM:
    def __init__(self):
        self.on_telemetry_event = None
        self.ed_journal_indexer = None
        self.ed_plotter = None

    def get_profile(self, _gid):
        return {"module_id": "elite_dangerous"}

    def get_module_callout_settings(self, _gid, schema=None):
        return {item["key"]: bool(item.get("default", False)) for item in (schema or [])}

    def is_character_roster_enabled(self, _gid):
        return True

    def get_character_roster(self, _gid):
        return [
            {
                "id": "tactical",
                "name": "Worf",
                "position": "Tactical Officer",
                "enabled": True,
            }
        ]


class TestElitePiracyAndSmuggling(unittest.TestCase):
    def test_journal_indexer_criminal_port_and_record_cleaner_cache(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tpath = Path(tmpdir)
            jdir = tpath / "journals"
            jdir.mkdir()
            db_path = str(tpath / "history.db")

            jfile = jdir / "Journal.2026-12-10T153107.01.log"
            events = [
                {
                    "timestamp": "2026-12-10T20:32:42Z",
                    "event": "Location",
                    "Docked": True,
                    "StarSystem": "59 Draconis",
                    "StarPos": [-76.4375, 38.21875, -25.0625],
                    "SystemAllegiance": "Independent",
                    "SystemEconomy_Localised": "High Tech",
                    "SystemGovernment": "$government_Corporate;",
                    "SystemGovernment_Localised": "Corporate",
                    "SystemSecurity": "$SYSTEM_SECURITY_low;",
                    "SystemSecurity_Localised": "Low Security",
                    "SystemFaction": {"Name": "Clotti Co"},
                    "StationName": "Gustafsson Vision",
                    "StationType": "Coriolis",
                    "MarketID": 4308112899,
                    "StationFaction": {"Name": "Galactic Shadows Syndicate"},
                    "StationGovernment": "$government_Anarchy;",
                    "StationGovernment_Localised": "Criminal",
                    "StationServices": ["dock", "commodities", "contacts"],
                    "StationEconomy_Localised": "High Tech",
                    "DistFromStarLS": 9.17,
                    "LandingPads": {"Small": 7, "Medium": 13, "Large": 6},
                },
                {
                    "timestamp": "2026-12-10T20:35:31Z",
                    "event": "FSDJump",
                    "StarSystem": "LP 45-128",
                    "StarPos": [-69.28125, 32.25, -13.90625],
                    "JumpDist": 14.536,
                    "SystemAllegiance": "Independent",
                    "SystemEconomy_Localised": "Agriculture",
                    "SystemGovernment": "$government_Anarchy;",
                    "SystemGovernment_Localised": "Criminal",
                    "SystemSecurity": "$GALAXY_MAP_SECURITY_high_criminal;",
                    "SystemSecurity_Localised": "High Criminal",
                    "SystemFaction": {"Name": "Galactic Shadows Syndicate"},
                },
                {
                    "timestamp": "2026-12-10T20:38:17Z",
                    "event": "Docked",
                    "StarSystem": "LP 45-128",
                    "StationName": "Marusek Hub",
                    "StationType": "Coriolis",
                    "MarketID": 3226924032,
                    "StationFaction": {"Name": "Galactic Shadows Syndicate"},
                    "StationGovernment": "$government_Anarchy;",
                    "StationGovernment_Localised": "Criminal",
                    "StationServices": ["dock", "commodities", "contacts", "UnderworldContact"],
                    "StationEconomy_Localised": "Industrial",
                    "DistFromStarLS": 51.71,
                    "LandingPads": {"Small": 17, "Medium": 18, "Large": 9},
                },
            ]
            jfile.write_text("\n".join(json.dumps(e) for e in events) + "\n", encoding="utf-8")

            idx = _indexer.JournalIndexer(db_path=db_path, journal_dir=str(jdir))
            try:
                idx.catch_up()
                # Re-send Location live to confirm no double-counting of visits/docks
                idx.process_live_event("Location", events[0])

                sys_row = idx._conn.execute(
                    "SELECT visits, security, government, controlling_faction, star_pos_json FROM systems WHERE name = ?",
                    ("LP 45-128",),
                ).fetchone()
                self.assertIsNotNone(sys_row)
                self.assertEqual(sys_row["visits"], 1)
                self.assertEqual(sys_row["security"], "High Criminal")
                self.assertEqual(sys_row["government"], "Criminal")
                self.assertEqual(sys_row["controlling_faction"], "Galactic Shadows Syndicate")

                loc_sys = idx._conn.execute("SELECT visits FROM systems WHERE name = ?", ("59 Draconis",)).fetchone()
                loc_stn = idx._conn.execute(
                    "SELECT docks, is_criminal_port, has_criminal_market, has_record_cleaner, max_pad FROM stations WHERE station_name = ?",
                    ("Gustafsson Vision",),
                ).fetchone()
                self.assertEqual(loc_sys["visits"], 0)
                self.assertEqual(loc_stn["docks"], 0)
                self.assertEqual(loc_stn["is_criminal_port"], 1)
                self.assertEqual(loc_stn["has_criminal_market"], 1)
                self.assertEqual(loc_stn["has_record_cleaner"], 0)
                self.assertEqual(loc_stn["max_pad"], "L")

                mar_row = idx._conn.execute(
                    "SELECT docks, is_criminal_port, has_record_cleaner, has_criminal_market, max_pad FROM stations WHERE station_name = ?",
                    ("Marusek Hub",),
                ).fetchone()
                self.assertEqual(mar_row["docks"], 1)
                self.assertEqual(mar_row["is_criminal_port"], 1)
                self.assertEqual(mar_row["has_record_cleaner"], 1)
                self.assertEqual(mar_row["has_criminal_market"], 1)
                self.assertEqual(mar_row["max_pad"], "L")

                places = idx.get_local_underworld_places(reference_pos=[-76.4375, 38.21875, -25.0625])
                self.assertTrue(any(s["name"] == "LP 45-128" for s in places["criminal_systems"]))
                cleaners = places["record_cleaners"]
                self.assertEqual(len(cleaners), 1)
                self.assertEqual(cleaners[0]["station_name"], "Marusek Hub")
                self.assertTrue(cleaners[0]["clears_pfb"])
                self.assertIn("Pilots' Fed Bounties (PFBs)", cleaners[0]["security_badge"])
                self.assertIsNotNone(cleaners[0]["distance_ly"])
            finally:
                idx.stop()

    def test_underworld_contraband_spansh_finders_and_corridors(self):
        cargo_items = [
            {"Name": "platinum", "Name_Localised": "Platinum", "Count": 12, "Stolen": 12},
            {"Name": "water", "Name_Localised": "Water", "Count": 4, "Stolen": 0},
        ]
        market_items = [
            {"Name": "$basicnarcotics_name;", "Name_Localised": "Narcotics", "Category_Localised": "Legal drugs", "BuyPrice": 8056, "MeanPrice": 9519, "Stock": 8908, "IllegalElsewhere": True},
            {"Name": "$tobacco_name;", "Name_Localised": "Tobacco", "Category_Localised": "Legal drugs", "BuyPrice": 4000, "MeanPrice": 4943, "Stock": 500, "IllegalElsewhere": True},
            {"Name": "$battleweapons_name;", "Name_Localised": "Battle Weapons", "Category_Localised": "Weapons", "BuyPrice": 7000, "MeanPrice": 7500, "Stock": 200, "IllegalElsewhere": True},
            {"Name": "$beer_name;", "Name_Localised": "Beer", "Category_Localised": "Legal drugs", "BuyPrice": 300, "MeanPrice": 350, "Stock": 0, "IllegalElsewhere": True},
            {"Name": "$platinum_name;", "Name_Localised": "Platinum", "Category_Localised": "Metals", "BuyPrice": 50000, "MeanPrice": 55000, "Stock": 100, "IllegalElsewhere": False},
        ]
        snap = _underworld.build_live_contraband_snapshot(cargo_items, market_items, {"station_name": "Gustafsson Vision"})
        self.assertEqual(snap["stolen_tons"], 12)
        self.assertEqual(len(snap["hold_flagged"]), 1)
        self.assertEqual(snap["hold_flagged"][0]["name"], "Platinum")

        sold_names = [x["name"] for x in snap["contraband_sold_here"]]
        self.assertEqual(sold_names, ["Battle Weapons", "Narcotics", "Tobacco"])
        tier_by_name = {x["name"]: x["return_tier"] for x in snap["contraband_sold_here"]}
        self.assertEqual(tier_by_name["Battle Weapons"], "high")
        self.assertEqual(tier_by_name["Narcotics"], "medium")
        self.assertEqual(tier_by_name["Tobacco"], "low")

        # Local indexer with Marusek Hub
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = str(Path(tmpdir) / "history.db")
            idx = _indexer.JournalIndexer(db_path=db_path, journal_dir=tmpdir)
            try:
                idx.process_live_event("FSDJump", {
                    "timestamp": "2026-12-10T20:35:31Z",
                    "StarSystem": "LP 45-128",
                    "StarPos": [-69.28125, 32.25, -13.90625],
                    "SystemSecurity": "$GALAXY_MAP_SECURITY_high_criminal;",
                    "SystemSecurity_Localised": "High Criminal",
                    "SystemGovernment_Localised": "Criminal",
                })
                idx.process_live_event("Docked", {
                    "timestamp": "2026-12-10T20:38:17Z",
                    "StarSystem": "LP 45-128",
                    "StationName": "Marusek Hub",
                    "StationType": "Coriolis",
                    "StationGovernment": "$government_Anarchy;",
                    "StationGovernment_Localised": "Criminal",
                    "StationServices": ["dock", "commodities", "UnderworldContact"],
                    "LandingPads": {"Small": 10, "Medium": 10, "Large": 5},
                })

                def _mock_systems(payload, _timeout):
                    return {
                        "results": [
                            {
                                "name": "LP 45-128",
                                "security": "High Criminal",
                                "government": "Anarchy",
                                "allegiance": "Independent",
                                "distance": 14.54,
                                "updated_at": "2026-12-10T20:40:00Z",
                            },
                            {
                                "name": "LTT 9810",
                                "security": "Anarchy",
                                "government": "Anarchy",
                                "allegiance": "Independent",
                                "distance": 22.1,
                                "updated_at": "2026-11-01T00:00:00Z",
                            },
                        ]
                    }

                def _mock_stations(payload, _timeout):
                    filters = payload.get("filters") or {}
                    if "services" in filters:
                        svcs = filters["services"]
                        if any(s.get("name") == "Black Market" for s in svcs):
                            return {
                                "results": [
                                    {
                                        "name": "Stale Outpost",
                                        "system_name": "Wolf 10",
                                        "type": "Outpost",
                                        "government": "Corporate",
                                        "system_government": "Corporate",
                                        "system_security": "Low",
                                        "max_landing_pad_size": "M",
                                        "distance": 12.0,
                                        "distance_to_arrival": 400,
                                        "updated_at": "2026-11-15T00:00:00Z",
                                    },
                                    {
                                        "name": "Verified Coriolis",
                                        "system_name": "Mistae",
                                        "type": "Coriolis Starport",
                                        "government": "Democracy",
                                        "system_government": "Democracy",
                                        "system_security": "Medium",
                                        "has_large_pad": True,
                                        "distance": 18.0,
                                        "distance_to_arrival": 120,
                                        "updated_at": "2026-12-10T18:00:00Z",
                                    },
                                    {
                                        "name": "Small Pad Only",
                                        "system_name": "TinySys",
                                        "type": "Settlement",
                                        "government": "Democracy",
                                        "system_government": "Democracy",
                                        "system_security": "Low",
                                        "max_landing_pad_size": "S",
                                        "distance": 5.0,
                                        "distance_to_arrival": 50,
                                        "updated_at": "2026-12-10T19:00:00Z",
                                    },
                                ]
                            }
                        return {"results": []}
                    if "has_market" in filters:
                        return {
                            "results": [
                                {
                                    "name": "Gustafsson Vision",
                                    "system_name": "59 Draconis",
                                    "type": "Coriolis Starport",
                                    "government": "Anarchy",
                                    "has_large_pad": True,
                                    "distance": 0.0,
                                    "distance_to_arrival": 9,
                                    "updated_at": "2026-12-10T19:49:00Z",
                                }
                            ]
                        }
                    return {"results": []}

                uw = _underworld.UnderworldManager(
                    journal_indexer=idx,
                    systems_fetcher=_mock_systems,
                    stations_fetcher=_mock_stations,
                    services_values_fetcher=lambda _t: {"values": [{"name": "Black Market"}]},
                )

                cs_all = uw.find_criminal_systems("59 Draconis", radius_ly=60, security_filter="all")
                self.assertEqual(cs_all["total"], 2)
                cs_high = uw.find_criminal_systems("59 Draconis", radius_ly=60, security_filter="high")
                self.assertEqual([s["name"] for s in cs_high["systems"]], ["LP 45-128"])

                bm_all = uw.find_lawful_black_markets("59 Draconis", radius_ly=60, min_pad="M", verified_only=False)
                self.assertEqual([s["name"] for s in bm_all["stations"]], ["Stale Outpost", "Verified Coriolis"])
                bm_ver = uw.find_lawful_black_markets("59 Draconis", radius_ly=60, min_pad="M", verified_only=True)
                self.assertEqual([s["name"] for s in bm_ver["stations"]], ["Verified Coriolis"])
                bm_large = uw.find_lawful_black_markets("59 Draconis", radius_ly=60, min_pad="L", verified_only=False)
                self.assertEqual([s["name"] for s in bm_large["stations"]], ["Verified Coriolis"])

                # Record cleaners merges local Marusek Hub even when Spansh returns empty
                rc = uw.find_record_cleaners(
                    "59 Draconis",
                    radius_ly=80,
                    min_pad="L",
                    high_criminal_only=True,
                    reference_pos=[-76.4375, 38.21875, -25.0625],
                )
                self.assertEqual(len(rc["stations"]), 1)
                self.assertEqual(rc["stations"][0]["name"], "Marusek Hub")
                self.assertTrue(rc["stations"][0]["clears_pfb"])

                # 2-leg corridor planner
                corr = uw.plan_smuggling_corridor(
                    "59 Draconis",
                    jump_range_ly=50.0,
                    cargo_capacity=256,
                    min_pad="M",
                    current_station="Gustafsson Vision",
                    current_station_is_criminal=True,
                )
                self.assertGreaterEqual(corr["total"], 1)
                top = corr["corridors"][0]
                self.assertEqual(top["source_station"], "Gustafsson Vision")
                self.assertEqual(top["drop_station"], "Verified Coriolis")
                self.assertTrue(top["verified_45"])
            finally:
                idx.stop()

    def test_manifest_scan_hail_detection_and_false_positive_filtering(self):
        gm = _FakeGM()
        emitted = []
        gm.on_telemetry_event = lambda gid, ev_name, raw_ev, snap: emitted.append((gid, ev_name, raw_ev))

        ext = _ext_mod.EliteDangerousExtension()
        ext.game_manager = gm

        enforcer_hail = {
            "timestamp": "2026-12-10T20:37:43Z",
            "event": "ReceiveText",
            "From": "$ShipName_Enforcer_Independent;",
            "From_Localised": "System Enforcement Vessel",
            "Message": "$Enforcer_OnStartScanCargo_04;",
            "Message_Localised": "Anything to declare?",
            "Channel": "npc",
        }
        commuter_chatter = {
            "timestamp": "2026-12-09T18:09:39Z",
            "event": "ReceiveText",
            "From": "$npc_name_decorate:#name=Eleanor Xanthe;",
            "From_Localised": "Eleanor Xanthe",
            "Message": "$Commuter_AuthorityScan05;",
            "Message_Localised": "Not again.",
            "Channel": "npc",
        }
        scan_complete = {
            "timestamp": "2026-12-10T18:55:29Z",
            "event": "ReceiveText",
            "From": "$ShipName_Police_Independent;",
            "From_Localised": "System Authority Vessel",
            "Message": "$Police_ThankYouPassedStopAndSearch09;",
            "Message_Localised": "Move along, Commander, we're done here.",
            "Channel": "npc",
        }

        ext.on_telemetry_event("elite_dangerous", "ReceiveText", commuter_chatter, {})
        ext.on_telemetry_event("elite_dangerous", "ReceiveText", scan_complete, {})
        self.assertEqual(len(emitted), 0)

        ext.on_telemetry_event("elite_dangerous", "ReceiveText", enforcer_hail, {})
        self.assertEqual(len(emitted), 1)
        self.assertEqual(emitted[0][1], "ManifestScanDetected")
        self.assertEqual(emitted[0][2]["message"], "$Enforcer_OnStartScanCargo_04;")

    def test_power_unconfirmed_bounty_eddn_and_callouts(self):
        self.assertIn("LocalUnconfirmedPowerBounty", _eddn.DISALLOWED_EDDN_FIELDS)
        self.assertIn("LocalUnconfirmedPowerFine", _eddn.DISALLOWED_EDDN_FIELDS)

        sanitized = _eddn.format_eddn_payload(
            "FSDJump",
            {
                "timestamp": "2026-12-10T20:35:31Z",
                "event": "FSDJump",
                "StarSystem": "LP 45-128",
                "SystemAddress": 5067927332257,
                "StarPos": [-69.28125, 32.25, -13.90625],
                "LocalUnconfirmedPowerBounty": 95000,
                "LocalUnconfirmedPowerFine": 1200,
            },
            header={"uploaderID": "u1", "gameversion": "4.5.0.0", "gamebuild": "r337337/r0"},
        )
        msg = sanitized["message"]
        self.assertNotIn("LocalUnconfirmedPowerBounty", msg)
        self.assertNotIn("LocalUnconfirmedPowerFine", msg)

        gm = _FakeGM()
        emitted = []
        eng = _callouts.EliteCalloutsEngine(
            game_manager=gm,
            callout_dispatcher=lambda p: emitted.append(p),
            dedup_window_sec=0.0,
        )
        ev = {
            "event": "ShipTargeted",
            "TargetLocked": True,
            "ScanStage": 3,
            "PilotName_Localised": "Jon Barber",
            "Ship_Localised": "Type-11 Prospector",
            "Faction": "Federal Colony Defence Initiative",
            "GlobalBounty": 0,
            "LocalUnconfirmedFactionBounty": 0,
            "LocalUnconfirmedPowerBounty": 420000,
        }
        out = eng.handle_telemetry_event("elite_dangerous", "ShipTargeted", ev)
        self.assertEqual(len(out), 1)
        self.assertEqual(len(emitted), 1)
        self.assertIn("unconfirmed power bounty", out[0]["text"].lower())

    def test_ui_manifest_controls_rework_and_piracy_tab(self):
        mod = json.loads((_ED_DIR / "module.json").read_text(encoding="utf-8"))
        scan_act = mod["binds_scanner"]["actions"]["TriggerScanNeutraliser"]
        aliases_low = [a.lower() for a in scan_act.get("aliases", [])]
        self.assertIn("neutralize scan", aliases_low)
        self.assertIn("block scan", aliases_low)
        self.assertIn("fire scan neutralizer", aliases_low)

        trig_events = {e["event"] for e in mod.get("trigger_events", [])}
        self.assertIn("ManifestScanDetected", trig_events)
        auto_neut = [t for t in mod.get("default_triggers", []) if t.get("id") == "auto_scan_neutraliser_on_scan"]
        self.assertEqual(len(auto_neut), 1)
        self.assertFalse(auto_neut[0]["enabled"])
        self.assertEqual(auto_neut[0]["phrase"], "fire scan neutraliser")

        q_controls = mod.get("companion_quick_controls", [])
        smug_items = [c for c in q_controls if c.get("section") == "Smuggling"]
        combat_items = [c for c in q_controls if c.get("section") == "Combat / Heat"]
        self.assertEqual([c["id"] for c in smug_items], ["silent_running", "block_scan", "smuggling_heatsink", "smuggling_request_docking"])
        combat_ids = {c["id"] for c in combat_items}
        self.assertNotIn("silent_running", combat_ids)
        self.assertTrue({"highest_threat", "next_hostile", "next_subsystem", "deploy_fighter"}.issubset(combat_ids))

        panel_path = _ED_DIR / "panel.html"
        comp_path = _ED_DIR / "companion.html"
        self.assertLess(panel_path.stat().st_size, 1024 * 1024)
        self.assertLess(comp_path.stat().st_size, 1024 * 1024)

        panel_html = panel_path.read_text(encoding="utf-8")
        comp_html = comp_path.read_text(encoding="utf-8")

        for html in (panel_html, comp_html):
            self.assertIn('id="pane-piracy"', html)
            self.assertIn("/* === PIRACY TAB === */", html)
            self.assertIn("/* === CONTROLS REWORK === */", html)
            self.assertIn("Pilots' Fed Bounties (PFBs)", html)
            self.assertIn("Start Run", html)
            self.assertIn("Plan Shadow Run", html)
            for bad in _FORBIDDEN_CSP_PATTERNS:
                self.assertNotIn(bad, html)

        # Tab ordering: ... -> BGS / PP -> Piracy -> Career (+ Chatter on Phone)
        self.assertEqual([t["id"] for t in mod.get("companion_tabs", [])][-2:], ["piracy", "career"])
        p_tabs = re.findall(r'class="icarus-tab-btn[^"]*"\s+data-tab="([^"]+)"', panel_html)
        c_tabs = re.findall(r'class="subtab-btn[^"]*"\s+data-subtab="([^"]+)"', comp_html)
        self.assertEqual(p_tabs[-3:], ["bgs_pp", "piracy", "career"])
        self.assertEqual(c_tabs[-4:], ["bgs_pp", "piracy", "career", "chatter"])

        # Button ordering in A -> B cards: Copy Source | Copy Drop | Start Run
        p_src_pos = panel_html.index(">Copy Source<")
        p_drop_pos = panel_html.index(">Copy Drop<", p_src_pos)
        p_start_pos = panel_html.index(">Start Run<", p_drop_pos)
        self.assertLess(p_src_pos, p_drop_pos)
        self.assertLess(p_drop_pos, p_start_pos)

        c_src_pos = comp_html.index(">Copy Source<")
        c_drop_pos = comp_html.index(">Copy Drop<", c_src_pos)
        c_start_pos = comp_html.index(">Start Run<", c_drop_pos)
        self.assertLess(c_src_pos, c_drop_pos)
        self.assertLess(c_drop_pos, c_start_pos)

        # Road to Riches Stops selector (1-100) present on both panels
        self.assertIn('id="plotFormRichesStops"', panel_html)
        self.assertIn('data-phone-riches-stops="25"', comp_html)

        # Panel Controls rework: Smuggling section + expanded Combat / Heat without Silent Running
        p_smug = panel_html.split('data-ctrl-sec="Smuggling"', 1)[1].split('data-ctrl-sec="Combat / Heat"', 1)[0]
        p_combat = panel_html.split('data-ctrl-sec="Combat / Heat"', 1)[1].split('<!-- === END CONTROLS REWORK === -->', 1)[0]
        for lbl in ("Silent Running", "Block Scan", "Heat Sink", "Request Docking"):
            self.assertIn(lbl, p_smug)
        for lbl in ("Highest Threat", "Next Hostile", "Next Subsystem", "Deploy Fighter"):
            self.assertIn(lbl, p_combat)
        self.assertNotIn("Silent Running", p_combat)

    def test_idle_reference_system_security_normalizer_and_hard_exclusions(self):
        # Security normalizer NEVER marks Lawful systems or empty unknowns as Criminal
        for raw_sec in ("High", "$SYSTEM_SECURITY_high;", "Medium", "$SYSTEM_SECURITY_medium;", "Low", "$SYSTEM_SECURITY_low;", ""):
            disp, _tier, is_crim = _underworld.normalize_security_info(raw_sec, "Democracy")
            self.assertFalse(is_crim, f"{raw_sec!r} was mislabeled as Criminal: {disp!r}")
            self.assertNotIn("Criminal", disp)

        # Excluded station checks
        for name, stype in (
            ("Carrier Alpha [V8L-99W]", "Drake-Class Carrier"),
            ("Fleet Carrier V8L-99W", "Fleet Carrier"),
            ("V8L-99W", "Outpost"),
            ("Clan Bastion", "Squadron Carrier"),
            ("Rescue Ship Cornwallis", "Rescue Ship"),
            ("Rescue Ship K8G-11T", "Station"),
            ("Hesperus", "Megaship"),
        ):
            self.assertTrue(_underworld.is_excluded_station(name, stype), f"Should exclude {(name, stype)}")
        self.assertFalse(_underworld.is_excluded_station("Marusek Hub", "Coriolis Starport"))

        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = str(Path(tmpdir) / "history.db")
            idx = _indexer.JournalIndexer(db_path=db_path, journal_dir=tmpdir)
            try:
                idx.process_live_event("FSDJump", {
                    "timestamp": "2026-12-10T20:35:31Z",
                    "StarSystem": "LP 45-128",
                    "StarPos": [-69.28125, 32.25, -13.90625],
                    "SystemSecurity": "$GALAXY_MAP_SECURITY_high_criminal;",
                    "SystemSecurity_Localised": "High Criminal",
                    "SystemGovernment_Localised": "Criminal",
                })
                gm = _FakeGM()
                gm.ed_journal_indexer = idx
                ext = _ext_mod.EliteDangerousExtension()
                ext.game_manager = gm
                ext.journal_indexer = idx
                # Idle/disconnected -> resolves strictly to last visited history.db system (not "Sol")
                ctx = ext._get_live_underworld_context(gm, explicit_reference_system="Achenar")
                self.assertEqual(ctx["system_name"], "LP 45-128")
                self.assertEqual(ctx["reference_source"], "history")
            finally:
                idx.stop()

    def test_record_cleaners_spansh_unwrap_backfill_profit_and_shadow_run(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = str(Path(tmpdir) / "history.db")
            idx = _indexer.JournalIndexer(db_path=db_path, journal_dir=tmpdir)
            try:
                idx.process_live_event("FSDJump", {
                    "timestamp": "2026-12-10T20:35:31Z",
                    "StarSystem": "LP 45-128",
                    "StarPos": [-69.28125, 32.25, -13.90625],
                    "SystemSecurity": "$GALAXY_MAP_SECURITY_high_criminal;",
                    "SystemSecurity_Localised": "High Criminal",
                    "SystemGovernment_Localised": "Criminal",
                })
                idx.process_live_event("Docked", {
                    "timestamp": "2026-12-10T20:38:17Z",
                    "StarSystem": "LP 45-128",
                    "StationName": "Marusek Hub",
                    "StationType": "Coriolis",
                    "StationGovernment": "$government_Anarchy;",
                    "StationGovernment_Localised": "Criminal",
                    "StationServices": ["dock", "commodities", "UnderworldContact"],
                    "LandingPads": {"Small": 10, "Medium": 10, "Large": 5},
                })

                sys_db = {
                    "sol": {"name": "Sol", "security": "High", "government": "Federation", "updated_at": "2026-12-10T18:00:00Z"},
                    "mistae": {"name": "Mistae", "security": "Medium", "government": "Democracy", "updated_at": "2026-12-10T18:00:00Z"},
                    "eravate": {"name": "Eravate", "security": "Low", "government": "Democracy", "updated_at": "2026-12-10T18:00:00Z"},
                    "lhs 3447": {"name": "LHS 3447", "security": "Medium", "government": "Corporate", "updated_at": "2026-12-10T18:00:00Z"},
                    "yakabugai": {"name": "Yakabugai", "security": "Low", "government": "Corporate", "updated_at": "2026-12-10T18:00:00Z"},
                    "potriti": {"name": "Potriti", "security": "High", "government": "Corporate", "updated_at": "2026-12-10T18:00:00Z"},
                    "leesti": {"name": "Leesti", "security": "Medium", "government": "Corporate", "updated_at": "2026-12-10T18:00:00Z"},
                    "lave": {"name": "Lave", "security": "Medium", "government": "Democracy", "updated_at": "2026-12-10T18:00:00Z"},
                    "59 draconis": {"name": "59 Draconis", "security": "Low", "government": "Corporate", "updated_at": "2026-12-10T18:00:00Z"},
                    "crimsys1": {"name": "CrimSys1", "security": "$GALAXY_MAP_SECURITY_high_criminal;", "government": "Anarchy", "updated_at": "2026-12-10T18:00:00Z"},
                    "crimsys2": {"name": "CrimSys2", "security": "$GALAXY_MAP_SECURITY_medium_criminal;", "government": "Anarchy", "updated_at": "2026-12-10T18:00:00Z"},
                    "crimsys3": {"name": "CrimSys3", "security": "$GALAXY_MAP_SECURITY_medium_criminal;", "government": "Anarchy", "updated_at": "2026-12-10T18:00:00Z"},
                    "crimsys4": {"name": "CrimSys4", "security": "$GALAXY_MAP_SECURITY_high_criminal;", "government": "Anarchy", "updated_at": "2026-12-10T18:00:00Z"},
                    "crimsys5": {"name": "CrimSys5", "security": "$GALAXY_MAP_SECURITY_medium_criminal;", "government": "Anarchy", "updated_at": "2026-12-10T18:00:00Z"},
                    "crimsys6": {"name": "CrimSys6", "security": "$GALAXY_MAP_SECURITY_high_criminal;", "government": "Anarchy", "updated_at": "2026-12-10T18:00:00Z"},
                }

                seen_service_filters = []

                def _mock_systems(payload, _t):
                    filters = payload.get("filters") or {}
                    names = (filters.get("name") or {}).get("value") or []
                    if names:
                        return {"results": [sys_db[n.lower()] for n in names if n.lower() in sys_db]}
                    return {"results": []}

                def _mock_stations(payload, _t):
                    filters = payload.get("filters") or {}
                    if "services" in filters:
                        svcs = [s.get("name") for s in (filters.get("services") or [])]
                        seen_service_filters.append(svcs)
                        if "UnderworldContact" in svcs:
                            return {"results": [
                                {"name": "Carrier [ABC-123]", "system_name": "CrimSys1", "type": "Fleet Carrier", "government": "Anarchy", "has_large_pad": True, "distance": 3.0},
                            ]}
                        if "Black Market" in svcs:
                            return {"results": [
                                {"name": "Carrier X8G-29Z", "system_name": "Sol", "type": "Drake-Class Carrier", "government": "Private Ownership", "has_large_pad": True, "distance": 1.0},
                                {"name": "Rescue Ship Cornwallis", "system_name": "Sol", "type": "Rescue Ship", "government": "Independent", "has_large_pad": True, "distance": 2.0},
                                {"name": "Abraham Lincoln", "system_name": "Sol", "type": "Orbis Starport", "government": "Democracy", "has_large_pad": True, "distance": 10.0, "distance_to_arrival": 500, "updated_at": "2026-12-10T19:00:00Z", "prohibited_commodities": [{"name": "Slaves"}]},
                                {"name": "Mistae Terminal", "system_name": "Mistae", "type": "Coriolis Starport", "government": "Democracy", "has_large_pad": True, "distance": 12.0, "distance_to_arrival": 180, "updated_at": "2026-12-10T19:00:00Z", "prohibited_commodities": [{"name": "Battle Weapons"}], "system_x": 10.0, "system_y": 0.0, "system_z": 0.0},
                                {"name": "Cleve Hub", "system_name": "Eravate", "type": "Coriolis Starport", "government": "Democracy", "has_large_pad": True, "distance": 14.0, "distance_to_arrival": 210, "updated_at": "2026-12-10T19:00:00Z", "prohibited_commodities": [{"name": "Narcotics"}], "system_x": 18.0, "system_y": 2.0, "system_z": 0.0},
                                {"name": "Dalton Gateway", "system_name": "LHS 3447", "type": "Coriolis Starport", "government": "Corporate", "has_large_pad": True, "distance": 16.0, "distance_to_arrival": 300, "updated_at": "2026-12-10T19:00:00Z", "prohibited_commodities": [{"name": "Battle Weapons"}], "system_x": 24.0, "system_y": 4.0, "system_z": 0.0},
                                {"name": "Serebrov Station", "system_name": "Yakabugai", "type": "Outpost", "government": "Corporate", "max_landing_pad_size": "M", "distance": 19.0, "distance_to_arrival": 150, "updated_at": "2026-12-10T19:00:00Z", "prohibited_commodities": [{"name": "Narcotics"}], "system_x": 30.0, "system_y": 1.0, "system_z": 0.0},
                                {"name": "Hahn Relay", "system_name": "Potriti", "type": "Orbis Starport", "government": "Corporate", "has_large_pad": True, "distance": 23.0, "distance_to_arrival": 400, "updated_at": "2026-12-10T19:00:00Z", "prohibited_commodities": [{"name": "Battle Weapons"}], "system_x": 36.0, "system_y": -2.0, "system_z": 0.0},
                                {"name": "George Lucas", "system_name": "Leesti", "type": "Coriolis Starport", "government": "Corporate", "has_large_pad": True, "distance": 27.0, "distance_to_arrival": 250, "updated_at": "2026-12-10T19:00:00Z", "prohibited_commodities": [{"name": "Narcotics"}], "system_x": 42.0, "system_y": 2.0, "system_z": 0.0},
                                {"name": "Lave Station", "system_name": "Lave", "type": "Coriolis Starport", "government": "Democracy", "has_large_pad": True, "distance": 31.0, "distance_to_arrival": 300, "updated_at": "2026-12-10T19:00:00Z", "prohibited_commodities": [{"name": "Battle Weapons"}], "system_x": 46.0, "system_y": 1.0, "system_z": 0.0},
                            ]}
                    if "government" in filters:
                        sample_market = [
                            {"commodity": "Battle Weapons", "buy_price": 7100, "sell_price": 6900, "supply": 1200, "category": "Weapons"},
                            {"commodity": "Narcotics", "buy_price": 8000, "sell_price": 7800, "supply": 900, "category": "Legal Drugs"},
                        ]
                        return {"results": [
                            {"name": "Carrier Z9Z-11A", "system_name": "CrimSys1", "type": "Fleet Carrier", "government": "Anarchy", "has_large_pad": True, "distance": 2.0},
                            {"name": "Crim Port 1", "system_name": "CrimSys1", "type": "Coriolis Starport", "government": "Anarchy", "has_large_pad": True, "distance": 11.0, "distance_to_arrival": 90, "updated_at": "2026-12-10T19:00:00Z", "market": sample_market, "system_x": 5.0, "system_y": 0.0, "system_z": 0.0},
                            {"name": "Crim Port 2", "system_name": "CrimSys2", "type": "Outpost", "government": "Anarchy", "max_landing_pad_size": "M", "distance": 13.0, "distance_to_arrival": 80, "updated_at": "2026-12-10T19:00:00Z", "market": sample_market, "system_x": 15.0, "system_y": 1.0, "system_z": 0.0},
                            {"name": "Crim Port 3", "system_name": "CrimSys3", "type": "Coriolis Starport", "government": "Anarchy", "has_large_pad": True, "distance": 15.0, "distance_to_arrival": 70, "updated_at": "2026-12-10T19:00:00Z", "market": sample_market, "system_x": 22.0, "system_y": 3.0, "system_z": 0.0},
                            {"name": "Crim Port 4", "system_name": "CrimSys4", "type": "Asteroid base", "government": "Anarchy", "has_large_pad": True, "distance": 17.0, "distance_to_arrival": 60, "updated_at": "2026-12-10T19:00:00Z", "market": sample_market, "system_x": 28.0, "system_y": 2.0, "system_z": 0.0},
                            {"name": "Crim Port 5", "system_name": "CrimSys5", "type": "Outpost", "government": "Anarchy", "max_landing_pad_size": "M", "distance": 21.0, "distance_to_arrival": 50, "updated_at": "2026-12-10T19:00:00Z", "market": sample_market, "system_x": 34.0, "system_y": -1.0, "system_z": 0.0},
                            {"name": "Crim Port 6", "system_name": "CrimSys6", "type": "Coriolis Starport", "government": "Anarchy", "has_large_pad": True, "distance": 24.0, "distance_to_arrival": 40, "updated_at": "2026-12-10T19:00:00Z", "market": sample_market, "system_x": 40.0, "system_y": 0.0, "system_z": 0.0},
                            {"name": "Crim Port 7", "system_name": "CrimSys4", "type": "Coriolis Starport", "government": "Anarchy", "has_large_pad": True, "distance": 26.0, "distance_to_arrival": 55, "updated_at": "2026-12-10T19:00:00Z", "market": sample_market, "system_x": 44.0, "system_y": 1.0, "system_z": 0.0},
                            {"name": "Crim Port 8", "system_name": "CrimSys5", "type": "Coriolis Starport", "government": "Anarchy", "has_large_pad": True, "distance": 29.0, "distance_to_arrival": 65, "updated_at": "2026-12-10T19:00:00Z", "market": sample_market, "system_x": 48.0, "system_y": -1.0, "system_z": 0.0},
                        ]}
                    return {"results": []}

                uw = _underworld.UnderworldManager(
                    journal_indexer=idx,
                    systems_fetcher=_mock_systems,
                    stations_fetcher=_mock_stations,
                    services_values_fetcher=lambda _t: {"values": {"name": ["Black Market", "UnderworldContact"]}},
                )

                # Live Spansh dict-unwrap + Candidate backfill + hard exclusion
                rc = uw.find_record_cleaners("LP 45-128", radius_ly=80, min_pad="M", high_criminal_only=False)
                self.assertIn(["UnderworldContact"], seen_service_filters)
                self.assertEqual(rc["stations"][0]["name"], "Marusek Hub")
                self.assertEqual(rc["stations"][0]["cleaner_status"], "confirmed")
                self.assertGreater(len(rc["stations"]), 1)
                self.assertTrue(any(s["cleaner_status"] == "candidate" for s in rc["stations"]))
                for s in rc["stations"]:
                    self.assertFalse(_underworld.is_excluded_station(s["name"], s["type"]))

                # Lawful Black Markets batch-enrich security without labeling Sol as Criminal!
                bm = uw.find_lawful_black_markets("LP 45-128", radius_ly=80, min_pad="M")
                sol_bm = next(s for s in bm["stations"] if s["system"] == "Sol")
                self.assertEqual(sol_bm["system_security"], "High Security")
                self.assertFalse(sol_bm["is_criminal_security"])
                self.assertEqual([s for s in bm["stations"] if "Carrier" in s["type"] or "Rescue" in s["type"]], [])

                # Smuggling Run (A -> B): prohibition matching, profit estimation, security risk
                corr = uw.plan_smuggling_corridor("LP 45-128", jump_range_ly=50.0, cargo_capacity=256, min_pad="M")
                self.assertGreaterEqual(corr["total"], 1)
                top = corr["corridors"][0]
                self.assertTrue(top["prohibited_confirmed"])
                self.assertIn("Est.", top["est_profit_label"])
                self.assertGreater(top["est_profit_high"], top["est_profit_low"])
                self.assertIn(top["risk_level"], ("low", "medium", "high"))

                # Shadow Run (5 hops = 10 stops, unique non-repeating stations) + active run + Continue (+5) + auto-advance
                sr = uw.plan_shadow_run("LP 45-128", hops=5, jump_range_ly=50.0, cargo_capacity=256, min_pad="M")
                self.assertTrue(sr["success"])
                self.assertEqual(sr["total_hops"], 5)
                self.assertEqual(sr["total_stops"], 10)
                stns_seen = [(h["source_system"], h["source_station"], h["drop_system"], h["drop_station"]) for h in sr["hops"]]
                flat_stns = [x for row in stns_seen for x in ((row[0], row[1]), (row[2], row[3]))]
                self.assertEqual(len(flat_stns), len(set(flat_stns)))

                gm = _FakeGM()
                gm.ed_journal_indexer = idx
                copied_calls = []
                ext = _ext_mod.EliteDangerousExtension()
                ext.game_manager = gm
                ext.journal_indexer = idx
                ext.underworld = uw
                ext._copy_system_to_clipboard = lambda s, _gm=None: (copied_calls.append(s) or True)

                start_res = ext.handle_bridge_action("piracy_start_run", {"run": sr}, game_manager=gm)
                self.assertTrue(start_res["success"])
                self.assertEqual(start_res["active_smuggling_run"]["total_stops"], 10)
                self.assertEqual(copied_calls[-1], start_res["copied_system"])

                # FSDJump matching active leg advances + copies next target
                before_idx = start_res["active_smuggling_run"]["current_leg_index"]
                leg0_sys = start_res["active_smuggling_run"]["current_leg"]["system"]
                leg1_sys = start_res["active_smuggling_run"]["next_leg"]["system"]
                ext.on_telemetry_event("elite_dangerous", "FSDJump", {"event": "FSDJump", "StarSystem": leg0_sys}, {})
                self.assertEqual(uw.get_active_run()["current_leg_index"], before_idx + 1)
                self.assertEqual(copied_calls[-1], leg1_sys)

                # Advance manually + Continue (+2 fresh hops) without station repeats
                adv_res = ext.handle_bridge_action("piracy_advance_run", {"delta": 1}, game_manager=gm)
                self.assertTrue(adv_res["success"])
                self.assertEqual(adv_res["active_smuggling_run"]["current_leg_index"], before_idx + 2)

                cont_res = ext.handle_bridge_action("piracy_continue_shadow_run", {"extra_hops": 2}, game_manager=gm)
                self.assertTrue(cont_res["success"])
                self.assertGreater(cont_res["active_smuggling_run"]["total_hops"], 5)
                cont_hops = cont_res["active_smuggling_run"]["hops"]
                all_pairs = [x for h in cont_hops for x in ((h["source_system"], h["source_station"]), (h["drop_system"], h["drop_station"]))]
                self.assertEqual(len(all_pairs), len(set(all_pairs)))

                # Clear & clean
                clr = ext.handle_bridge_action("piracy_clear_run", {}, game_manager=gm)
                self.assertTrue(clr["success"])
                self.assertIsNone(clr["active_smuggling_run"])
            finally:
                idx.stop()

    def test_scan_neutraliser_3s_hold_and_road_to_riches_stop_count(self):
        from unittest.mock import patch
        from core.game_macro_runner import MacroRunner
        from core.game_triggers import GameTriggerEngine
        from assets.game_modules.elite_dangerous.plotter import ElitePlotterManager

        mod = json.loads((_ED_DIR / "module.json").read_text(encoding="utf-8"))
        self.assertEqual(mod["binds_scanner"]["actions"]["TriggerScanNeutraliser"].get("hold_ms"), 3000)
        self.assertIn("block scan", mod.get("sequences", {}))
        self.assertEqual(mod["sequences"]["block scan"]["steps"][0].get("hold_ms"), 3000)

        profile = {
            "module_id": "elite_dangerous",
            "keybinds": {
                "fire scan neutraliser": {
                    "phrase": "fire scan neutraliser",
                    "key": "m",
                    "modifiers": [],
                    "aliases": ["neutralize scan", "block scan"],
                }
            },
            "sequences": mod["sequences"],
        }
        runner = MacroRunner()
        with patch("core.game_macro_runner.os_controls.send_directinput_key", return_value=True) as mock_key:
            res_btn = runner.execute_action("block scan", profile, {})
            self.assertEqual(res_btn["status"], "executed")
            res_voice = runner.execute_action("neutralize scan", profile, {})
            self.assertEqual(res_voice["status"], "executed")
            durations = [kw.get("duration_sec") for _, kw in mock_key.call_args_list]
            self.assertEqual(durations, [3.0, 3.0])

        # Default trigger auto_scan_neutraliser_on_scan holds 3.0s too
        auto_trig = next(t for t in mod["default_triggers"] if t["id"] == "auto_scan_neutraliser_on_scan")
        self.assertEqual(auto_trig.get("hold_ms"), 3000)
        trig_rule = {**auto_trig, "enabled": True}

        mock_gm = MagicMock()
        mock_gm.get_profile.return_value = profile
        mock_gm.get_input_mode.return_value = "autonomous"
        eng = GameTriggerEngine(mock_gm)
        with patch("core.game_macro_runner.os_controls.send_directinput_key", return_value=True) as mock_key2:
            res_trig = eng.execute_trigger_rule(
                "elite_dangerous",
                trig_rule,
                raw_event={"event": "ManifestScanDetected"},
                state_snapshot={"has_scan_neutraliser": True, "docked": False, "cargo_count": 4},
                is_test=True,
            )
            self.assertEqual(res_trig.get("status"), "executed")
            self.assertEqual(mock_key2.call_args_list[0][1].get("duration_sec"), 3.0)

        # Road to Riches stops clamp (1..100) + extension wiring
        with tempfile.TemporaryDirectory() as tmp:
            seen_params = []

            def _fake_http(method, url, params=None, timeout=15.0):
                if method == "POST" and "riches/route" in str(url):
                    seen_params.append(dict(params or {}))
                    return 200, {"job": "r2r_job_test"}
                if method == "GET" and "r2r_job_test" in str(url):
                    return 200, {
                        "status": "ok",
                        "result": [
                            {"name": "LP 45-128", "jumps": 0, "distance": 0.0, "bodies": []},
                            {"name": "HIP 1234", "jumps": 1, "distance": 12.0, "bodies": []},
                        ],
                    }
                return 200, {}

            pm = ElitePlotterManager(
                state_path=os.path.join(tmp, "plotter.json"),
                http_fn=_fake_http,
                clipboard_fn=lambda _s: True,
                poll_interval_sec=0.01,
            )
            pm.plot_road_to_riches(source="LP 45-128", jump_range=40.0, max_results=10)
            pm.plot_road_to_riches(source="LP 45-128", jump_range=40.0, max_results=250)
            self.assertEqual(seen_params[0]["max_results"], 10)
            self.assertEqual(seen_params[1]["max_results"], 100)

            ext = _ext_mod.EliteDangerousExtension()
            ext.plotter = pm
            ext_res = ext.handle_bridge_action(
                "plot_spansh_route",
                {"route_type": "riches", "source": "LP 45-128", "jump_range": 40.0, "max_results": 75},
            )
            self.assertTrue(ext_res["success"])
            self.assertEqual(seen_params[-1]["max_results"], 75)

    def test_piracy_finders_plot_course_action_and_ui_buttons(self):
        from unittest.mock import patch

        panel_html = (_ED_DIR / "panel.html").read_text(encoding="utf-8")
        comp_html = (_ED_DIR / "companion.html").read_text(encoding="utf-8")
        for html in (panel_html, comp_html):
            self.assertEqual(html.count("data-pir-plot="), 2)
            self.assertIn("Plot Course", html)
            self.assertIn("piracy_plot_course", html)
            for bad in _FORBIDDEN_CSP_PATTERNS:
                self.assertNotIn(bad, html)

        # Phone swipe order matches button bar: bgs_pp -> piracy -> career -> chatter
        self.assertIn(
            "const SUBTAB_ORDER = ['controls', 'ship', 'cargo', 'system', 'route', 'construction', 'shopping', 'bgs_pp', 'piracy', 'career', 'chatter'];",
            comp_html,
        )
        # Phone Underworld Finder auto-refreshes when switching tabs
        self.assertIn("runPhonePiracyFinder(nextMode", comp_html)

        gm = _FakeGM()
        gm.data = {"active_profile": "elite_dangerous"}
        gm.get_input_mode = lambda _gid: "autonomous"
        ext = _ext_mod.EliteDangerousExtension()
        ext.game_manager = gm
        copied = []
        ext._copy_system_to_clipboard = lambda s, _gm=None: (copied.append(s) or True)

        routed = []

        class _FakeNav:
            def __init__(self, **kwargs):
                self.kwargs = kwargs

            def search_and_route_destination(self, destination_name=""):
                routed.append((destination_name, self.kwargs))
                return {"status": "executed", "destination": destination_name}

        with patch("core.game_nav.GameNavigator", _FakeNav), \
             patch("tools.os_controls.focus_window", return_value={"status": "warning"}):
            res = ext.handle_bridge_action(
                "piracy_plot_course",
                {"system": "16 Lyrae", "async_run": False},
                game_manager=gm,
            )
            self.assertTrue(res["success"])
            self.assertTrue(res["clipboard_copied"])
            self.assertEqual(copied, ["16 Lyrae"])
            self.assertEqual(len(routed), 1)
            self.assertEqual(routed[0][0], "16 Lyrae")

        # Spotter-Only safety guard blocks Galaxy Map automation cleanly
        gm.get_input_mode = lambda _gid: "spotter_only"
        blk = ext.handle_bridge_action(
            "piracy_plot_course",
            {"system": "16 Lyrae", "async_run": False},
            game_manager=gm,
        )
        self.assertFalse(blk["success"])
        self.assertEqual(blk["status"], "blocked")

    def test_module_capability_indicators_and_modules_info_fallback(self):
        mod = json.loads((_ED_DIR / "module.json").read_text(encoding="utf-8"))
        mod_fields = mod["telemetry"]["companion_extractors"][1]["fields"]
        self.assertIn("has_shield_cell", mod_fields)
        self.assertEqual(mod_fields["has_shield_cell"]["contains_any"], ["shieldcellbank"])

        ctrl_by_id = {c["id"]: c for c in mod["companion_quick_controls"]}
        self.assertEqual(ctrl_by_id["block_scan"].get("capability_flag"), "has_scan_neutraliser")
        self.assertEqual(ctrl_by_id["smuggling_heatsink"].get("capability_flag"), "has_heatsink")
        self.assertEqual(ctrl_by_id["heatsink"].get("capability_flag"), "has_heatsink")
        self.assertEqual(ctrl_by_id["shield_cell"].get("capability_flag"), "has_shield_cell")
        self.assertEqual(ctrl_by_id["chaff"].get("capability_flag"), "has_chaff")
        self.assertEqual(ctrl_by_id["deploy_fighter"].get("capability_flag"), "has_fighter_bay")

        panel_html = (_ED_DIR / "panel.html").read_text(encoding="utf-8")
        comp_html = (_ED_DIR / "companion.html").read_text(encoding="utf-8")
        for pid in ("pillBlockScan", "pillSmugHeatsink", "pillShieldCell", "pillHeatsink", "pillChaff", "pillDeployFighter"):
            self.assertIn(pid, panel_html)
        for key in ("has_scan_neutraliser", "has_heatsink", "has_shield_cell", "has_chaff", "has_fighter_bay"):
            self.assertIn(key, panel_html)
            self.assertIn(key, comp_html)

        with tempfile.TemporaryDirectory() as tmpdir:
            jdir = Path(tmpdir)
            (jdir / "ModulesInfo.json").write_text(
                json.dumps({
                    "event": "ModulesInfo",
                    "Modules": [
                        {"Slot": "TinyHardpoint4", "Item": "hpt_manifestscanneutraliser"},
                        {"Slot": "TinyHardpoint2", "Item": "hpt_heatsinklauncher_turret_tiny"},
                    ],
                }),
                encoding="utf-8",
            )
            gm = _FakeGM()
            gm.active_telemetry_adapter = MagicMock(journal_dir=str(jdir))
            ext = _ext_mod.EliteDangerousExtension()
            ext.game_manager = gm
            idx = _indexer.JournalIndexer(db_path=str(jdir / "history.db"), journal_dir=str(jdir))
            ext.journal_indexer = idx
            try:
                enriched = ext.enrich_panel_telemetry("elite_dangerous", {"active": False}, game_manager=gm)
                self.assertTrue(enriched["has_scan_neutraliser"])
                self.assertTrue(enriched["has_heatsink"])
                self.assertFalse(enriched["has_shield_cell"])
                self.assertFalse(enriched["has_chaff"])
                self.assertFalse(enriched["has_fighter_bay"])

                # Live telemetry values are never overwritten by disk fallback
                live_enriched = ext.enrich_panel_telemetry(
                    "elite_dangerous",
                    {"active": True, "has_chaff": True},
                    game_manager=gm,
                )
                self.assertNotIn("has_chaff", live_enriched)
                self.assertTrue(live_enriched["has_scan_neutraliser"])
            finally:
                idx.stop()


if __name__ == "__main__":
    unittest.main()
