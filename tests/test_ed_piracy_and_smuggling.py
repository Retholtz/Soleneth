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
from unittest.mock import MagicMock, patch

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
                        if any(isinstance(s, dict) and s.get("name") == "Black Market" for s in svcs):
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
                                        "services": [{"name": "Black Market"}],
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
                                        "services": [{"name": "Black Market"}],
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
                                        "services": [{"name": "Black Market"}],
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
            self.assertIn("Start Shadow Run", html)
            self.assertIn("Plan Shadow Run", html)
            for bad in _FORBIDDEN_CSP_PATTERNS:
                self.assertNotIn(bad, html)

        # Tab ordering: ... -> BGS / PP -> Piracy -> Career (+ Chatter on Phone)
        self.assertEqual([t["id"] for t in mod.get("companion_tabs", [])][-2:], ["piracy", "career"])
        p_tabs = re.findall(r'class="icarus-tab-btn[^"]*"\s+data-tab="([^"]+)"', panel_html)
        c_tabs = re.findall(r'class="subtab-btn[^"]*"\s+data-subtab="([^"]+)"', comp_html)
        self.assertEqual(p_tabs[-3:], ["bgs_pp", "piracy", "career"])
        self.assertEqual(c_tabs[-4:], ["bgs_pp", "piracy", "career", "chatter"])

        # Button ordering in A -> B cards: Copy Source | Copy Drop | Plot Source | Plot Drop
        p_src_pos = panel_html.index(">Copy Source<")
        p_drop_pos = panel_html.index(">Copy Drop<", p_src_pos)
        p_psrc_pos = panel_html.index(">Plot Source<", p_drop_pos)
        p_pdrop_pos = panel_html.index(">Plot Drop<", p_psrc_pos)
        self.assertLess(p_src_pos, p_drop_pos)
        self.assertLess(p_drop_pos, p_psrc_pos)
        self.assertLess(p_psrc_pos, p_pdrop_pos)

        c_src_pos = comp_html.index(">Copy Source<")
        c_drop_pos = comp_html.index(">Copy Drop<", c_src_pos)
        c_psrc_pos = comp_html.index(">Plot Source<", c_drop_pos)
        c_pdrop_pos = comp_html.index(">Plot Drop<", c_psrc_pos)
        self.assertLess(c_src_pos, c_drop_pos)
        self.assertLess(c_drop_pos, c_psrc_pos)
        self.assertLess(c_psrc_pos, c_pdrop_pos)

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
                        svcs = [s.get("name") for s in (filters.get("services") or []) if isinstance(s, dict)]
                        seen_service_filters.append(svcs)
                        if "UnderworldContact" in svcs:
                            return {"results": [
                                {"name": "Carrier [ABC-123]", "system_name": "CrimSys1", "type": "Fleet Carrier", "government": "Anarchy", "has_large_pad": True, "distance": 3.0},
                            ]}
                        if "Black Market" in svcs:
                            return {"results": [
                                {"name": "Carrier X8G-29Z", "system_name": "Sol", "type": "Drake-Class Carrier", "government": "Private Ownership", "has_large_pad": True, "distance": 1.0, "services": [{"name": "Black Market"}]},
                                {"name": "Rescue Ship Cornwallis", "system_name": "Sol", "type": "Rescue Ship", "government": "Independent", "has_large_pad": True, "distance": 2.0, "services": [{"name": "Black Market"}]},
                                {"name": "Abraham Lincoln", "system_name": "Sol", "type": "Orbis Starport", "government": "Democracy", "has_large_pad": True, "distance": 10.0, "distance_to_arrival": 500, "updated_at": "2026-12-10T19:00:00Z", "services": [{"name": "Black Market"}], "prohibited_commodities": [{"name": "Slaves"}]},
                                {"name": "Mistae Terminal", "system_name": "Mistae", "type": "Coriolis Starport", "government": "Democracy", "has_large_pad": True, "distance": 12.0, "distance_to_arrival": 180, "updated_at": "2026-12-10T19:00:00Z", "services": [{"name": "Black Market"}], "prohibited_commodities": [{"name": "Battle Weapons"}], "system_x": 10.0, "system_y": 0.0, "system_z": 0.0},
                                {"name": "Cleve Hub", "system_name": "Eravate", "type": "Coriolis Starport", "government": "Democracy", "has_large_pad": True, "distance": 14.0, "distance_to_arrival": 210, "updated_at": "2026-12-10T19:00:00Z", "services": [{"name": "Black Market"}], "prohibited_commodities": [{"name": "Narcotics"}], "system_x": 18.0, "system_y": 2.0, "system_z": 0.0},
                                {"name": "Dalton Gateway", "system_name": "LHS 3447", "type": "Coriolis Starport", "government": "Corporate", "has_large_pad": True, "distance": 16.0, "distance_to_arrival": 300, "updated_at": "2026-12-10T19:00:00Z", "services": [{"name": "Black Market"}], "prohibited_commodities": [{"name": "Battle Weapons"}], "system_x": 24.0, "system_y": 4.0, "system_z": 0.0},
                                {"name": "Serebrov Station", "system_name": "Yakabugai", "type": "Outpost", "government": "Corporate", "max_landing_pad_size": "M", "distance": 19.0, "distance_to_arrival": 150, "updated_at": "2026-12-10T19:00:00Z", "services": [{"name": "Black Market"}], "prohibited_commodities": [{"name": "Narcotics"}], "system_x": 30.0, "system_y": 1.0, "system_z": 0.0},
                                {"name": "Hahn Relay", "system_name": "Potriti", "type": "Orbis Starport", "government": "Corporate", "has_large_pad": True, "distance": 23.0, "distance_to_arrival": 400, "updated_at": "2026-12-10T19:00:00Z", "services": [{"name": "Black Market"}], "prohibited_commodities": [{"name": "Battle Weapons"}], "system_x": 36.0, "system_y": -2.0, "system_z": 0.0},
                                {"name": "George Lucas", "system_name": "Leesti", "type": "Coriolis Starport", "government": "Corporate", "has_large_pad": True, "distance": 27.0, "distance_to_arrival": 250, "updated_at": "2026-12-10T19:00:00Z", "services": [{"name": "Black Market"}], "prohibited_commodities": [{"name": "Narcotics"}], "system_x": 42.0, "system_y": 2.0, "system_z": 0.0},
                                {"name": "Lave Station", "system_name": "Lave", "type": "Coriolis Starport", "government": "Democracy", "has_large_pad": True, "distance": 31.0, "distance_to_arrival": 300, "updated_at": "2026-12-10T19:00:00Z", "services": [{"name": "Black Market"}], "prohibited_commodities": [{"name": "Battle Weapons"}], "system_x": 46.0, "system_y": 1.0, "system_z": 0.0},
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

                # Shadow Run station-targeted leg must NOT advance on FSDJump; advances on Docked + copies next target
                before_idx = start_res["active_smuggling_run"]["current_leg_index"]
                leg0_sys = start_res["active_smuggling_run"]["current_leg"]["system"]
                leg0_stn = start_res["active_smuggling_run"]["current_leg"]["station"]
                leg1_sys = start_res["active_smuggling_run"]["next_leg"]["system"]
                ext.on_telemetry_event("elite_dangerous", "FSDJump", {"event": "FSDJump", "StarSystem": leg0_sys}, {})
                self.assertEqual(uw.get_active_run()["current_leg_index"], before_idx)
                ext.on_telemetry_event("elite_dangerous", "Docked", {"event": "Docked", "StarSystem": leg0_sys, "StationName": leg0_stn}, {})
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
            self.assertEqual(html.count("data-pir-plot="), 4)
            self.assertIn("Plot Source", html)
            self.assertIn("Plot Drop", html)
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

    def test_hybrid_shadow_run_backhaul_and_plotter_sync(self):
        import tempfile
        from assets.game_modules.elite_dangerous.plotter import ElitePlotterManager
        from assets.game_modules.elite_dangerous.underworld import UnderworldManager

        def _fake_stations(payload, _t):
            filters = (payload or {}).get("filters") or {}
            if "services" in filters:
                return {"results": [
                    {
                        "name": "Lawful Beta",
                        "system_name": "Sys Law B",
                        "type": "Coriolis Starport",
                        "government": "Corporate",
                        "max_landing_pad_size": "M",
                        "services": [{"name": "Black Market"}],
                        "distance": 18.0,
                        "distance_to_arrival": 220,
                        "system_x": 18.0,
                        "system_y": 0.0,
                        "system_z": 0.0,
                        "updated_at": "2026-12-10T19:00:00Z",
                        "prohibited_commodities": [{"name": "Battle Weapons"}],
                        "market": [
                            {"commodity": "Palladium", "supply": 500, "buy_price": 12000, "mean_price": 15000},
                        ],
                    },
                    {
                        "name": "Lawful Zeta",
                        "system_name": "Sys Law Z",
                        "type": "Coriolis Starport",
                        "government": "Patronage",
                        "max_landing_pad_size": "M",
                        "services": [{"name": "Black Market"}],
                        "distance": 32.0,
                        "distance_to_arrival": 300,
                        "system_x": 32.0,
                        "system_y": 0.0,
                        "system_z": 0.0,
                        "updated_at": "2026-12-10T19:00:00Z",
                        "prohibited_commodities": [{"name": "Narcotics"}],
                    },
                ]}
            if "government" in filters:
                return {"results": [
                    {
                        "name": "Crim Alpha",
                        "system_name": "Sys Crim A",
                        "type": "Coriolis Starport",
                        "government": "Anarchy",
                        "max_landing_pad_size": "M",
                        "distance": 10.0,
                        "distance_to_arrival": 120,
                        "system_x": 10.0,
                        "system_y": 0.0,
                        "system_z": 0.0,
                        "updated_at": "2026-12-10T19:00:00Z",
                        "market": [
                            {"commodity": "Battle Weapons", "supply": 300, "buy_price": 5000, "sell_price": 4800, "category": "Weapons"},
                        ],
                    },
                    {
                        "name": "Crim Gamma",
                        "system_name": "Sys Crim C",
                        "type": "Outpost",
                        "government": "Anarchy",
                        "max_landing_pad_size": "M",
                        "distance": 25.0,
                        "distance_to_arrival": 150,
                        "system_x": 25.0,
                        "system_y": 0.0,
                        "system_z": 0.0,
                        "updated_at": "2026-12-10T19:00:00Z",
                        "market": [
                            {"commodity": "Narcotics", "supply": 400, "buy_price": 8000, "sell_price": 7800, "category": "Legal Drugs"},
                            {"commodity": "Palladium", "demand": 600, "sell_price": 16500},
                        ],
                    },
                ]}
            return {"results": []}

        uw = UnderworldManager(
            stations_fetcher=_fake_stations,
            systems_fetcher=lambda *_a, **_kw: {"results": []},
            services_values_fetcher=lambda _t: {"values": {"name": ["Black Market"]}},
        )
        sr = uw.plan_shadow_run("Sol", hops=2, cargo_capacity=100, reference_pos=[0.0, 0.0, 0.0])
        self.assertTrue(sr["success"])
        self.assertEqual(sr["total_hops"], 2)
        self.assertIn("legal_backhaul", sr["hops"][0])
        self.assertEqual(sr["hops"][0]["legal_backhaul"]["name"], "Palladium")

        with tempfile.TemporaryDirectory() as tmp:
            copied_plotter = []
            pm = ElitePlotterManager(
                state_path=os.path.join(tmp, "plotter.json"),
                clipboard_fn=lambda s: (copied_plotter.append(s) or True),
            )
            notified = []
            gm = _FakeGM()
            gm.ed_underworld = uw
            gm.ed_plotter = pm

            class _FakeEngine:
                def on_notify(self, ev, data):
                    notified.append((ev, data))

            gm._game_engine = _FakeEngine()
            ext = _ext_mod.EliteDangerousExtension()
            ext.game_manager = gm
            ext.plotter = pm
            ext._copy_system_to_clipboard = lambda s, _gm=None: True

            start_res = ext.handle_bridge_action("piracy_start_run", {"run": sr}, game_manager=gm)
            self.assertTrue(start_res["success"])
            self.assertEqual(start_res["plotter"]["active_route_type"], "shadow")
            self.assertTrue(any(ev == "ed_plotter_update" for ev, _ in notified))

            legs = start_res["active_smuggling_run"]["legs"]
            self.assertEqual(legs[0]["leg_type"], "illegal")
            self.assertEqual(legs[0]["sell_hint"], "")
            self.assertTrue(legs[0]["buy_hint"].startswith("Buy "))
            self.assertEqual(legs[1]["leg_type"], "legal")
            self.assertIn("(Black Market)", legs[1]["sell_hint"])
            self.assertEqual(legs[1]["buy_hint"], "Buy Palladium")
            self.assertEqual(legs[2]["leg_type"], "illegal")
            self.assertEqual(legs[2]["sell_hint"], "Sell Palladium")
            self.assertEqual(legs[3]["leg_type"], "final_sell")
            self.assertTrue(legs[3]["is_final_destination"])

            adv = pm.handle_journal_event(
                "Docked",
                {"StarSystem": legs[0]["system"], "StationName": legs[0]["station"]},
                {},
            )
            self.assertIn("shadow", adv["advanced"])
            self.assertEqual(copied_plotter[-1], legs[1]["system"])


    def test_macro_runner_temporary_flag_guard(self):
        from unittest.mock import patch
        from core.game_macro_runner import MacroRunner

        profile = {
            "module_id": "elite_dangerous",
            "keybinds": {
                "fire scan neutraliser": {"phrase": "fire scan neutraliser", "key": "m", "modifiers": []},
                "deploy hardpoints": {"phrase": "deploy hardpoints", "key": "u", "modifiers": [], "action_id": "DeployHardpointToggle"},
            },
            "sequences": {
                "block scan": {
                    "sync": True,
                    "temporary_flag_guard": {
                        "flag": "hardpoints_deployed",
                        "toggle_action": "DeployHardpointToggle",
                        "settle_sec": 0.01,
                    },
                    "steps": [{"action": "trigger_bind", "phrase": "fire scan neutraliser", "hold_ms": 3000, "delay_ms": 0}],
                }
            },
        }
        runner = MacroRunner()

        class _FakeAdapter:
            def __init__(self, deployed):
                self._deployed = deployed
            def get_live_state(self):
                return {}
            def get_state_flags(self):
                return {"hardpoints_deployed": self._deployed}

        # Case 1: flag starts False -> deploy (u), hold 3.0s (m), auto-retract (u)
        with patch("core.game_macro_runner.os_controls.send_directinput_key", return_value=True) as mock_key:
            res_false = runner.execute_action("block scan", profile, _FakeAdapter(False))
            self.assertEqual(res_false["status"], "executed")
            calls = [(c.args[0], c.kwargs.get("duration_sec")) for c in mock_key.call_args_list]
            self.assertEqual(calls, [("u", None), ("m", 3.0), ("u", None)])

        # Case 2: flag starts True -> hold 3.0s (m) with NO deploy/retract
        with patch("core.game_macro_runner.os_controls.send_directinput_key", return_value=True) as mock_key2:
            res_true = runner.execute_action("block scan", profile, _FakeAdapter(True))
            self.assertEqual(res_true["status"], "executed")
            calls2 = [(c.args[0], c.kwargs.get("duration_sec")) for c in mock_key2.call_args_list]
            self.assertEqual(calls2, [("m", 3.0)])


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

    def test_spansh_filter_format_no_cache_poisoning_and_panel_tab_switch(self):
        captured_payloads = []
        calls = {"n": 0}

        def _mock_stations_flaky(payload, _timeout):
            captured_payloads.append(payload)
            filters = payload.get("filters") or {}
            if "services" in filters:
                self.assertIsInstance(filters["services"], list)
                self.assertTrue(all(isinstance(s, dict) and "name" in s for s in filters["services"]))
                type_vals = (filters.get("type") or {}).get("value") or []
                self.assertNotIn("Surface Port", type_vals)
                return {"results": []}
            if "has_market" in filters:
                calls["n"] += 1
                if calls["n"] == 1:
                    raise RuntimeError("HTTP 400 Bad Request")
                return {
                    "results": [
                        {
                            "name": "Fung Orbital",
                            "system_name": "Lan Wang",
                            "type": "Orbis Starport",
                            "government": "Anarchy",
                            "has_large_pad": True,
                            "distance": 24.5,
                            "distance_to_arrival": 120,
                            "updated_at": "2026-12-10T18:00:00Z",
                        }
                    ]
                }
            return {"results": []}

        uw = _underworld.UnderworldManager(
            stations_fetcher=_mock_stations_flaky,
            services_values_fetcher=lambda _t: ["Black Market", "UnderworldContact"],
        )
        uw.find_lawful_black_markets("Sol", radius_ly=60, min_pad="M")
        self.assertTrue(any("services" in (p.get("filters") or {}) for p in captured_payloads))

        # First call errors -> must NOT cache empty list
        rows1, err1 = uw._find_criminal_markets_with_status("Sol", radius_ly=80, min_pad="M")
        self.assertEqual(rows1, [])
        self.assertIn("400", err1)

        # Second call retries Spansh instead of returning poisoned cache
        rows2, err2 = uw._find_criminal_markets_with_status("Sol", radius_ly=80, min_pad="M")
        self.assertEqual(err2, "")
        self.assertEqual(len(rows2), 1)
        self.assertEqual(rows2[0]["name"], "Fung Orbital")

        panel_html = (_ED_DIR / "panel.html").read_text(encoding="utf-8")
        switch_fn = panel_html.split("function switchPanelTab(", 1)[1].split("function ", 1)[0]
        self.assertNotIn("if ('active_smuggling_run' in t)", switch_fn)
        self.assertNotIn("renderBridgeTab(latestStateMsg)", panel_html)

    def test_task_b_ui_hud_neutraliser_and_shadow_docked_lockstep(self):
        panel_html = (_ED_DIR / "panel.html").read_text(encoding="utf-8")
        comp_html = (_ED_DIR / "companion.html").read_text(encoding="utf-8")
        hud_html = (_ED_DIR / "hud.html").read_text(encoding="utf-8")
        mod = json.loads((_ED_DIR / "module.json").read_text(encoding="utf-8"))

        # 1. panel.html & companion.html UI assertions
        for html in (panel_html, comp_html):
            self.assertIn("Plot Source", html)
            self.assertIn("Plot Drop", html)
            self.assertIn("Cartography", html)
            self.assertIn("Cartography Run", html)
            self.assertIn("Shadow", html)
            self.assertIn("A ↔ B Loop", html)
            self.assertIn("Multi-Hop", html)
            self.assertIn("set_cargo_route_mode", html)
            self.assertIn("cargo_route_mode", html)
        self.assertIn('data-bridge-route="shadow"', panel_html)
        self.assertIn('data-route="shadow"', comp_html)

        # 2. hud.html Shadow Run support
        self.assertIn("SHADOW RUN", hud_html)
        self.assertIn('activeSpanshType === "shadow"', hud_html)
        self.assertIn("sell_hint", hud_html)
        self.assertIn("buy_hint", hud_html)

        # 3. module.json TriggerScanNeutraliser <-> block scan wiring
        trig = mod["binds_scanner"]["actions"]["TriggerScanNeutraliser"]
        self.assertEqual(trig["phrase"], "fire scan neutraliser")
        self.assertEqual(trig["hold_ms"], 3000)
        self.assertIn("block scan", [a.lower() for a in trig.get("aliases", [])])
        seq = mod["sequences"]["block scan"]
        self.assertEqual(seq["steps"][0]["phrase"], "fire scan neutraliser")
        self.assertEqual(seq["steps"][0]["hold_ms"], 3000)

        # 4. UnderworldManager.handle_live_event() Docked-only lockstep for station-targeted shadow_run
        uw = _underworld.UnderworldManager()
        start_uw = uw.start_run({
            "hops": [
                {
                    "hop_index": 1,
                    "source_system": "Lave",
                    "source_station": "Lave Station",
                    "drop_system": "Leesti",
                    "drop_station": "George Lucas",
                    "leg_type": "illegal",
                }
            ],
        })
        self.assertTrue(start_uw["success"])
        # FSDJump to Lave while in supercruise must NOT advance station-targeted shadow_run leg
        jump_res = uw.handle_live_event("FSDJump", {"StarSystem": "Lave"})
        self.assertIsNone(jump_res)
        self.assertEqual(uw.get_active_run()["current_leg_index"], 0)
        # Docked at Lave Station advances cleanly
        dock_res = uw.handle_live_event("Docked", {"StarSystem": "Lave", "StationName": "Lave Station"})
        self.assertIsNotNone(dock_res)
        self.assertTrue(dock_res["advanced"])
        self.assertEqual(dock_res["next_system"], "Leesti")
        self.assertEqual(uw.get_active_run()["current_leg_index"], 1)

    def test_underworld_pad_normalization_black_market_verification_and_power_exclusions(self):
        # 1. _normalize_pad maps ambiguous Odyssey Settlement / Settlement to "S", never "M"
        self.assertEqual(_underworld._normalize_pad("", station_type="Odyssey Settlement"), "S")
        self.assertEqual(_underworld._normalize_pad("M", station_type="Odyssey Settlement"), "S")
        self.assertEqual(
            _underworld._normalize_pad("", station_type="Odyssey Settlement", medium_pads=1),
            "M",
        )
        self.assertEqual(
            _underworld._normalize_pad("", station_type="Odyssey Settlement", large_pads=1),
            "L",
        )
        self.assertEqual(_underworld._normalize_pad("", station_type="Coriolis Starport"), "L")
        self.assertEqual(_underworld._normalize_pad("", station_type="Outpost"), "M")

        # 2. find_lawful_black_markets rejects missing Black Market service and closed Powerplay systems
        def _mock_stations(payload, _timeout):
            filters = payload.get("filters") or {}
            if "services" in filters:
                return {
                    "results": [
                        {
                            "name": "Missing Service Port",
                            "system_name": "Lave",
                            "type": "Coriolis Starport",
                            "government": "Democracy",
                            "has_large_pad": True,
                            "services": [{"name": "Market"}, {"name": "Contacts"}],
                            "distance": 5.0,
                            "updated_at": "2026-12-10T10:00:00Z",
                        },
                        {
                            "name": "ALD Closed Port",
                            "system_name": "Kamadhenu",
                            "type": "Orbis Starport",
                            "government": "Patronage",
                            "has_large_pad": True,
                            "services": [{"name": "Market"}, {"name": "Black Market"}],
                            "distance": 8.0,
                            "updated_at": "2026-12-01T10:00:00Z",
                        },
                        {
                            "name": "Pranav Closed Port",
                            "system_name": "Polevnic",
                            "type": "Coriolis Starport",
                            "government": "Cooperative",
                            "has_large_pad": True,
                            "services": [{"name": "Market"}, {"name": "Black Market"}],
                            "distance": 9.0,
                            "updated_at": "2026-12-02T10:00:00Z",
                        },
                        {
                            "name": "Archer Closed Port",
                            "system_name": "Nanomam",
                            "type": "Coriolis Starport",
                            "government": "Corporate",
                            "has_large_pad": True,
                            "services": [{"name": "Market"}, {"name": "Black Market"}],
                            "distance": 10.0,
                            "updated_at": "2026-12-03T10:00:00Z",
                        },
                        {
                            "name": "Post-4.5 Override Port",
                            "system_name": "Guathiti",
                            "type": "Orbis Starport",
                            "government": "Patronage",
                            "has_large_pad": True,
                            "services": [{"name": "Market"}, {"name": "Black Market"}],
                            "distance": 14.0,
                            "updated_at": "2026-12-10T12:00:00Z",
                        },
                        {
                            "name": "Open Lawful Hub",
                            "system_name": "Leesti",
                            "type": "Coriolis Starport",
                            "government": "Corporate",
                            "has_large_pad": True,
                            "services": [{"name": "Market"}, {"name": "Black Market"}],
                            "distance": 12.0,
                            "updated_at": "2026-12-10T12:00:00Z",
                        },
                    ]
                }
            return {"results": []}

        def _mock_systems(payload, _timeout):
            return {
                "results": [
                    {"name": "Lave", "security": "Medium", "government": "Democracy", "controlling_power": "Edmund Mahon"},
                    {"name": "Kamadhenu", "security": "High", "government": "Patronage", "controlling_power": "Arissa Lavigny-Duval"},
                    {"name": "Polevnic", "security": "High", "government": "Cooperative", "controlling_power": "Pranav Antal"},
                    {"name": "Nanomam", "security": "Medium", "government": "Corporate", "controlling_power": "Jerome Archer"},
                    {"name": "Guathiti", "security": "High", "government": "Patronage", "controlling_power": "Arissa Lavigny-Duval"},
                    {"name": "Leesti", "security": "Medium", "government": "Corporate", "controlling_power": "Li Yong-Rui"},
                ]
            }

        uw = _underworld.UnderworldManager(
            stations_fetcher=_mock_stations,
            systems_fetcher=_mock_systems,
        )
        bm_res = uw.find_lawful_black_markets("Sol", radius_ly=60, min_pad="M")
        names = [s["name"] for s in bm_res["stations"]]
        self.assertNotIn("Missing Service Port", names)
        self.assertNotIn("ALD Closed Port", names)
        self.assertNotIn("Pranav Closed Port", names)
        self.assertNotIn("Archer Closed Port", names)
        self.assertEqual(names, ["Open Lawful Hub", "Post-4.5 Override Port"])
        self.assertNotIn("Odyssey Settlement", _underworld.PERMANENT_NPC_STATION_TYPES)
        self.assertNotIn("Settlement", _underworld.PERMANENT_NPC_STATION_TYPES)

    def test_request_docking_fail_fast_preconditions_and_single_attempt_callout(self):
        from core.game_engine import GameEngine

        with tempfile.TemporaryDirectory() as tmp:
            ge = GameEngine(profiles_path=os.path.join(tmp, "games.json"))
            try:
                ge.manager.add_game("Elite Dangerous", process_name="EliteDangerous64.exe")
                ge.manager.data["profiles"]["elite_dangerous"]["module_id"] = "elite_dangerous"
                ge.manager.data["profiles"]["elite_dangerous"]["keybinds"] = {
                    "nav panel": {"key": "1", "modifiers": []},
                }
                ge.manager.set_active_profile("elite_dangerous")
                ge.manager.set_game_mode(True, user_explicit=True)

                class _FakeAdapter:
                    def __init__(self, st):
                        self._st = st

                    def get_live_state(self):
                        return dict(self._st)

                    def get_state_flags(self):
                        return dict(self._st)

                # Supercruise precondition skips without pressing keys
                ge.manager.active_telemetry_adapter = _FakeAdapter({"supercruise": True, "docked": False})
                res_sc = ge.intercept_voice_turn("request docking")
                self.assertTrue(res_sc.handled)
                self.assertTrue(res_sc.skip_llm)
                self.assertEqual(res_sc.tts_message, "Cannot request docking while in supercruise.")

                # Already docked precondition skips without pressing keys
                ge.manager.active_telemetry_adapter = _FakeAdapter({"supercruise": False, "docked": True})
                res_docked = ge.intercept_voice_turn("request docking")
                self.assertTrue(res_docked.handled)
                self.assertTrue(res_docked.skip_llm)
                self.assertEqual(res_docked.tts_message, "Ship is already docked.")

                # Single failed attempt aborts without retry loop and emits crew failure callout
                ge.manager.active_telemetry_adapter = _FakeAdapter({"supercruise": False, "docked": False})
                ge.manager.data["profiles"]["elite_dangerous"]["learned_ui_recipes"] = {
                    "request docking": {"actions": [{"action": "KEYS", "keys": ["space"]}], "cleanup_keys": ["1"]}
                }
                mock_vis = MagicMock()
                mock_resp = MagicMock()
                mock_resp.text = '{"completed": false, "observation": "Out of range"}'
                mock_vis.models.generate_content.return_value = mock_resp
                ge.manager.vision_client = mock_vis
                with patch("core.game_nav.send_directinput_key", return_value=True), \
                     patch("tools.os_controls.focus_window", return_value=True), \
                     patch("core.game_nav.UniversalGameNavigator.capture_viewport", return_value=(b"\xff\xd8fake", 1280, 720)):
                    res_fail = ge.intercept_voice_turn("request docking")
                self.assertTrue(res_fail.handled)
                self.assertTrue(res_fail.skip_llm)
                self.assertEqual(
                    res_fail.tts_message,
                    "Docking request failed, Commander — check range and request manually.",
                )
            finally:
                ge.stop()

    def test_backhaul_clamp_synced_plotter_prefs_inline_controls_and_settings_shadow_ui(self):
        # 1. _match_legal_backhaul ignores demand==0 and clamps extreme outlier prices
        from_lawful = {
            "market": [
                {"commodity": "ZeroDemandOutlier", "supply": 500, "buy_price": 1000, "mean_price": 900_000_000},
                {"commodity": "Gold", "supply": 300, "buy_price": 10_000, "mean_price": 45_000},
                {"commodity": "Silver", "supply": 300, "buy_price": 5_000, "mean_price": 7_000},
            ]
        }
        to_criminal = {
            "market": [
                {"commodity": "ZeroDemandOutlier", "demand": 0, "sell_price": 900_000_000},
                {"commodity": "Gold", "demand": 250, "sell_price": 2_000_000},
            ]
        }
        bh_matched = _underworld._match_legal_backhaul(from_lawful, to_criminal, cargo_capacity=256)
        self.assertEqual(bh_matched["name"], "Gold")
        self.assertLessEqual(bh_matched["est_profit_high"], 38_500 * 256)

        bh_fallback = _underworld._match_legal_backhaul(
            {"market": [{"commodity": "Gold", "supply": 300, "buy_price": 10_000, "mean_price": 900_000}]},
            {"market": [{"commodity": "Gold", "demand": 0, "sell_price": 900_000}]},
            cargo_capacity=256,
        )
        self.assertEqual(bh_fallback["name"], "Gold")
        self.assertLessEqual(bh_fallback["est_profit_high"], 18_000 * 256)

        # 2. ElitePlotterManager cargo_max_hops default == 10 & update_ui_prefs() clamping
        _plotter_mod = load_bundled_submodule("elite_dangerous", "plotter")
        with tempfile.TemporaryDirectory() as tmpdir:
            state_path = os.path.join(tmpdir, "plotter_state.json")
            pm = _plotter_mod.ElitePlotterManager(state_path=state_path, clipboard_fn=lambda _s: True)
            ui_init = pm.get_snapshot()["ui_state"]
            self.assertEqual(ui_init["cargo_max_hops"], 10)
            self.assertEqual(ui_init["shadow_hops"], 5)

            pref_res = pm.update_ui_prefs({
                "cargo_route_mode": "multi_hop",
                "cargo_max_hops": 99,
                "xeno_radius": 999,
                "riches_stops": 250,
                "riches_radius": 2,
                "riches_min_value": 750_000,
                "shadow_hops": 1,
                "shadow_max_leg_ly": 500,
            })
            self.assertTrue(pref_res["success"])
            ui_upd = pref_res["ui_state"]
            self.assertEqual(ui_upd["cargo_max_hops"], 20)
            self.assertEqual(ui_upd["xeno_radius"], 250)
            self.assertEqual(ui_upd["riches_stops"], 100)
            self.assertEqual(ui_upd["riches_radius"], 5)
            self.assertEqual(ui_upd["riches_min_value"], 750_000)
            self.assertEqual(ui_upd["shadow_hops"], 2)
            self.assertEqual(ui_upd["shadow_max_leg_ly"], 180)

            # 3. extension.handle_bridge_action("set_plotter_prefs") & ("plot_spansh_route", shadow)
            gm = _FakeGM()
            gm.ed_plotter = pm
            ext = _ext_mod.EliteDangerousExtension()
            res_prefs = ext.handle_bridge_action(
                "set_plotter_prefs",
                {"cargo_max_hops": 12, "shadow_hops": 6},
                game_manager=gm,
            )
            self.assertTrue(res_prefs["success"])
            self.assertEqual(res_prefs.get("broadcast_event"), "ed_plotter_update")
            self.assertEqual(pm.get_snapshot()["ui_state"]["cargo_max_hops"], 12)
            self.assertEqual(pm.get_snapshot()["ui_state"]["shadow_hops"], 6)

            fake_shadow = {
                "success": True,
                "reference_system": "LP 45-128",
                "total_hops": 1,
                "total_stops": 2,
                "total_ly": 12.5,
                "total_est_profit_label": "Est. 700k–900k Cr",
                "hops": [
                    {
                        "hop_index": 1,
                        "source_system": "LP 45-128",
                        "source_station": "Marusek Hub",
                        "drop_system": "Sol",
                        "drop_station": "Abraham Lincoln",
                        "drop_security": "High Security",
                        "risk_level": "high",
                        "recommended_cargo": {"name": "Slaves"},
                        "est_profit_label": "Est. 700k–900k Cr",
                    }
                ],
                "legs": [
                    {
                        "stop_index": 0,
                        "hop_index": 1,
                        "action": "buy",
                        "leg_type": "illegal",
                        "system": "LP 45-128",
                        "station": "Marusek Hub",
                        "buy_hint": "Buy Slaves",
                    },
                    {
                        "stop_index": 1,
                        "hop_index": 1,
                        "action": "sell",
                        "leg_type": "legal",
                        "system": "Sol",
                        "station": "Abraham Lincoln",
                        "sell_hint": "Sell Slaves",
                    },
                ],
            }
            fake_started = {
                "success": True,
                "active_smuggling_run": {
                    "run_id": "shadow-1",
                    "mode": "shadow_run",
                    "legs": fake_shadow["legs"],
                    "hops": fake_shadow["hops"],
                    "total_hops": 1,
                    "current_leg_index": 0,
                    "reference_system": "LP 45-128",
                    "est_total_profit_label": "Est. 700k–900k Cr",
                },
            }
            uw_mock = MagicMock()
            uw_mock.plan_shadow_run.return_value = fake_shadow
            uw_mock.start_run.return_value = fake_started
            uw_mock.get_active_run.return_value = fake_started["active_smuggling_run"]
            ext._underworld = uw_mock
            with patch.object(ext, "_copy_system_to_clipboard", return_value=True):
                res_sh = ext.handle_bridge_action(
                    "plot_spansh_route",
                    {"route_type": "shadow", "hops": 4, "max_leg_ly": 50},
                    game_manager=gm,
                )
            self.assertTrue(res_sh["success"])
            self.assertEqual(res_sh.get("route_type"), "shadow")
            self.assertEqual(res_sh.get("broadcast_event"), "ed_plotter_update")
            self.assertEqual(pm.get_snapshot()["ui_state"]["shadow_hops"], 4)

        # 4. Structural UI checks across Bridge Panel, Phone Companion & Settings Plotter
        root_dir = Path(__file__).resolve().parent.parent
        panel_html = (_ED_DIR / "panel.html").read_text(encoding="utf-8")
        comp_html = (_ED_DIR / "companion.html").read_text(encoding="utf-8")
        settings_html = (root_dir / "ui" / "static" / "index.html").read_text(encoding="utf-8")
        settings_js = (root_dir / "ui" / "static" / "games_tab.js").read_text(encoding="utf-8")

        self.assertNotIn("routePlotFormDetails", panel_html)
        self.assertNotIn("phoneRoutePlotFormDetails", comp_html)

        for mode in ("neutron", "cargo", "xeno", "carrier", "riches", "shadow"):
            self.assertIn(f'data-inline-plot-btn="{mode}"', panel_html)
            self.assertIn(f'data-phone-inline-plot="{mode}"', comp_html)
            self.assertIn(f'id="btn-settings-plot-{mode}"', settings_html)

        for txt in ("A ↔ B Loop (Trade Route)", "Multi-Hop Trade Route", 'value="10"'):
            self.assertIn(txt, panel_html)
            self.assertIn(txt, comp_html)
            self.assertIn(txt, settings_html)

        self.assertIn("CARTOGRAPHY RUN", settings_html)
        self.assertIn("Cartography Run", settings_html)
        self.assertIn("Cartography Run", settings_js)
        self.assertNotIn("ROAD TO RICHES", settings_html)
        self.assertNotIn("Road to Riches", settings_html)
        self.assertNotIn("Road to Riches", settings_js)
        self.assertIn('id="plotter-card-shadow"', settings_html)
        self.assertIn("function renderShadowTable(", settings_js)

        for html in (panel_html, comp_html):
            self.assertIn("Legal Backhaul:", html)
            self.assertLess(len(html.encode("utf-8")), 1_048_576)
            self.assertEqual(
                len(re.findall(r"\son(?:click|change|input|submit)\s*=", html, re.I)),
                0,
            )

    def test_cargo_loop_multihop_fallback_and_carrier_poi_wiring(self):
        _plotter_mod = load_bundled_submodule("elite_dangerous", "plotter")
        fake_stations = [
            {
                "system_name": "Alpha",
                "name": "Alpha Dock",
                "type": "Coriolis Starport",
                "is_planetary": False,
                "large_pads": 2,
                "medium_pads": 4,
                "distance": 0.0,
                "distance_to_arrival": 120,
                "system_x": 0.0,
                "system_y": 0.0,
                "system_z": 0.0,
                "market": [
                    {"commodity": "Gold", "buy_price": 10000, "sell_price": 9000, "supply": 500, "demand": 0},
                    {"commodity": "Consumer Technology", "buy_price": 6000, "sell_price": 7500, "supply": 0, "demand": 400},
                ],
            },
            {
                "system_name": "Beta",
                "name": "Beta Hub",
                "type": "Outpost",
                "is_planetary": False,
                "large_pads": 0,
                "medium_pads": 2,
                "distance": 12.0,
                "distance_to_arrival": 250,
                "system_x": 12.0,
                "system_y": 0.0,
                "system_z": 0.0,
                "market": [
                    {"commodity": "Gold", "buy_price": 18000, "sell_price": 16000, "supply": 0, "demand": 600},
                    {"commodity": "Consumer Technology", "buy_price": 5000, "sell_price": 4500, "supply": 500, "demand": 0},
                ],
            },
            {
                "system_name": "Gamma Carrier [A1B-2C3]",
                "name": "Gamma [A1B-2C3]",
                "type": "Drake-Class Carrier",
                "is_planetary": False,
                "large_pads": 8,
                "distance": 5.0,
                "distance_to_arrival": 50,
                "system_x": 5.0,
                "system_y": 0.0,
                "system_z": 0.0,
                "market": [{"commodity": "Gold", "buy_price": 1000, "sell_price": 50000, "supply": 999, "demand": 999}],
            },
            {
                "system_name": "Delta Surface",
                "name": "Delta Plant",
                "type": "Odyssey Settlement",
                "is_planetary": True,
                "small_pads": 1,
                "distance": 6.0,
                "distance_to_arrival": 100,
                "system_x": 6.0,
                "system_y": 0.0,
                "system_z": 0.0,
                "market": [{"commodity": "Gold", "buy_price": 1000, "sell_price": 45000, "supply": 999, "demand": 999}],
            },
        ]
        # Add 9 extra unique orbital stations for 10-hop chain test
        for idx in range(2, 12):
            prev_c = f"Item{idx-1}"
            next_c = f"Item{idx}"
            fake_stations.append({
                "system_name": f"ChainSys{idx}",
                "name": f"ChainPort{idx}",
                "type": "Coriolis Starport",
                "is_planetary": False,
                "large_pads": 1,
                "medium_pads": 2,
                "distance": float(idx * 2),
                "distance_to_arrival": 150,
                "system_x": float(idx * 3),
                "system_y": 0.0,
                "system_z": 0.0,
                "market": [
                    {"commodity": prev_c, "buy_price": 5000, "sell_price": 8000, "supply": 0, "demand": 500},
                    {"commodity": next_c, "buy_price": 2000, "sell_price": 1800, "supply": 500, "demand": 0},
                ],
            })
        # Wire Alpha Dock -> ChainPort2 with Item1
        fake_stations[0]["market"].append({"commodity": "Item1", "buy_price": 2000, "sell_price": 1800, "supply": 500, "demand": 0})

        def _fake_http(method, url, data=None, timeout_sec=15.0):
            if url.endswith("/stations/search"):
                return 200, {"results": fake_stations}
            if url.endswith("/trade/route"):
                raise TimeoutError("Simulated Spansh trade/route timeout")
            if url.endswith("/fleetcarrier/route"):
                return 200, {
                    "status": "ok",
                    "result": {
                        "distance": 450.0,
                        "jumps": [
                            {"name": "Col 285 Sector SJ-Q d5-68", "distance": 0.0, "fuel_used": 0, "fuel_in_tank": 1000},
                            {"name": "81 Cancri", "distance": 450.0, "fuel_used": 120, "fuel_in_tank": 880},
                        ],
                    },
                }
            return 404, {"error": "not found"}

        with tempfile.TemporaryDirectory() as td:
            pm = _plotter_mod.ElitePlotterManager(
                state_path=os.path.join(td, "plotter.json"),
                clipboard_fn=lambda _s: True,
                http_fn=_fake_http,
                poll_interval_sec=0.01,
            )
            # 1. A <-> B Loop produces 3 rows: A -> B -> A and excludes Carrier/Settlement on ports_only
            loop_res = pm.plot_cargo_vector(
                source_system="Alpha",
                source_station="Alpha Dock",
                jump_range=35.0,
                cargo_capacity=200,
                pad_size="M",
                facility_filter="ports_only",
                allow_loop=True,
            )
            self.assertTrue(loop_res["success"])
            loop_hops = loop_res["route"]["hops"]
            self.assertEqual(len(loop_hops), 3)
            self.assertEqual(loop_hops[0]["system"], "Alpha")
            self.assertEqual(loop_hops[1]["system"], "Beta")
            self.assertEqual(loop_hops[2]["system"], "Alpha")
            self.assertGreater(loop_res["est_total_profit"], 0)
            for h in loop_hops:
                self.assertNotIn("Gamma", h["station"])
                self.assertNotIn("Delta", h["station"])

            # 2. Multi-Hop (10 hops) falls back to stations/search when /trade/route times out
            mh_res = pm.plot_cargo_vector(
                source_system="Alpha",
                source_station="Alpha Dock",
                max_hops=10,
                jump_range=25.0,
                cargo_capacity=200,
                pad_size="M",
                facility_filter="ports_only",
                allow_loop=False,
            )
            self.assertTrue(mh_res["success"])
            self.assertEqual(len(mh_res["route"]["hops"]), 11)
            self.assertGreater(mh_res["est_total_profit"], 0)

            # 3. Carrier POI resolution & default source in extension.py
            class _ProfGM(_FakeGM):
                def __init__(self, edp):
                    super().__init__()
                    self.ed_plotter = edp

                def get_profile(self, gid):
                    return {
                        "module_id": "elite_dangerous",
                        "fleet_carrier_identifier": "Lone Wolf (T9J-44F)",
                        "known_pois": {
                            "fleet_carrier": {
                                "id": "fleet_carrier",
                                "name": "LONE WOLF",
                                "system": "Col 285 Sector SJ-Q d5-68",
                                "callsign": "T9J-44F",
                                "aliases": ["my carrier", "fleet carrier"],
                                "source": "telemetry",
                            },
                            "colonia": {"id": "colonia", "name": "Colonia", "system": "Colonia", "source": "module"},
                        },
                    }

            gm = _ProfGM(pm)
            ext = _ext_mod.EliteDangerousExtension()
            prof = gm.get_profile("elite_dangerous")
            c_info = ext._resolve_carrier_poi_info(prof, {})
            self.assertEqual(c_info["system"], "Col 285 Sector SJ-Q d5-68")
            self.assertEqual(ext._resolve_poi_system_name("my carrier", prof, {}), "Col 285 Sector SJ-Q d5-68")
            self.assertEqual(ext._resolve_poi_system_name("Lone Wolf", prof, {}), "Col 285 Sector SJ-Q d5-68")
            res_car = ext.handle_bridge_action(
                "plot_spansh_route",
                {"route_type": "carrier", "source": "", "destination": "81 Cancri"},
                game_manager=gm,
            )
            self.assertTrue(res_car["success"])
            self.assertEqual(res_car["start_system"], "Col 285 Sector SJ-Q d5-68")
            self.assertEqual(res_car["destination_system"], "81 Cancri")

        # 4. Structural UI check for POI datalists across all 3 surfaces
        root_dir = Path(__file__).resolve().parent.parent
        self.assertIn('id="edPoiDatalist"', (_ED_DIR / "panel.html").read_text(encoding="utf-8"))
        self.assertIn('id="phoneEdPoiDatalist"', (_ED_DIR / "companion.html").read_text(encoding="utf-8"))
        self.assertIn('id="settingsEdPoiDatalist"', (root_dir / "ui" / "static" / "index.html").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
