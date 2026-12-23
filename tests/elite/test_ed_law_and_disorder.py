"""
Tests for Elite Dangerous 4.5.0.0 ('Law & Disorder' / Copperhead) compatibility updates:
- EDDN HTTPError logging & disallowed crime fields
- Copperhead ship normalization, Engine_Tuned blueprint, and new module patterns
- ShipTargeted GlobalBounty & LocalUnconfirmedFactionBounty callouts with dedup
- Criminal / Unpoliced security routing in ambient_radio
- Statistics.Crime Career Codex extraction & backward-compatible defaults
- Structural checks for KWS removal, new .binds/capabilities, and UI updates
"""

import io
import json
import os
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import MagicMock, patch

from core.game_extensions import load_bundled_submodule

_eddn = load_bundled_submodule("elite_dangerous", "eddn_sync")
_mat_opt = load_bundled_submodule("elite_dangerous", "material_optimizer")
_callouts = load_bundled_submodule("elite_dangerous", "callouts")
_ambient = load_bundled_submodule("elite_dangerous", "ambient_radio")
_indexer = load_bundled_submodule("elite_dangerous", "journal_indexer")

from tests._helpers import REPO_ROOT
_ED_DIR = REPO_ROOT / "assets" / "game_modules" / "elite_dangerous"


class _FakeGM:
    def __init__(self, profile=None):
        self._profile = profile or {
            "eddn_sync_enabled": True,
            "eddn_delay_exobio_until_docked": False,
        }

    def get_profile(self, _gid):
        return self._profile

    def save_profile(self, _gid):
        pass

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


class TestEliteLawAndDisorder(unittest.TestCase):
    def test_eddn_http_error_logs_warning_and_strips_crime_fields(self):
        disallowed = {
            "Notoriety",
            "CriminalTier",
            "GlobalBounty",
            "GlobalFine",
            "LocalUnconfirmedFactionBounty",
            "LocalUnconfirmedFactionFine",
        }
        self.assertTrue(disallowed.issubset(_eddn.DISALLOWED_EDDN_FIELDS))

        raw_jump = {
            "timestamp": "2026-12-09T15:00:00Z",
            "event": "FSDJump",
            "StarSystem": "Deciat",
            "SystemAddress": 6681123623626,
            "StarPos": [122.625, -0.8125, -47.28125],
            "SystemSecurity": "$SYSTEM_SECURITY_high;",
            "Notoriety": 4,
            "CriminalTier": 2,
            "GlobalBounty": 150000,
            "GlobalFine": 5000,
            "LocalUnconfirmedFactionBounty": 75000,
            "LocalUnconfirmedFactionFine": 2500,
        }
        payload = _eddn.format_eddn_payload(
            "FSDJump",
            raw_jump,
            header={"uploaderID": "u1", "gameversion": "4.5.0.0", "gamebuild": "r337337/r0"},
            system_ctx={"horizons": True, "odyssey": True},
        )
        self.assertIsNotNone(payload)
        for fld in disallowed:
            self.assertNotIn(fld, payload["message"])

        def _raise_422(_url, _item):
            raise urllib.error.HTTPError(
                url=_url,
                code=422,
                msg="Unprocessable Entity",
                hdrs=None,
                fp=io.BytesIO(b'{"error": "schema mismatch: unknown property"}'),
            )

        with tempfile.TemporaryDirectory() as tmp:
            worker = _eddn.EddnUploaderWorker(
                _FakeGM(),
                queue_path=os.path.join(tmp, "q.json"),
                uploader_id_path=os.path.join(tmp, "uid.txt"),
                post_fn=_raise_422,
                running_procs_fn=lambda: set(),
                start_worker=True,
            )
            try:
                worker.handle_journal_event(
                    "elite_dangerous",
                    "Fileheader",
                    {"event": "Fileheader", "gameversion": "4.5.0.0", "build": "r337337/r0 "},
                )
                with self.assertLogs(_eddn.logger.name, level="WARNING") as cm:
                    worker.handle_journal_event("elite_dangerous", "FSDJump", raw_jump)
                    worker.flush_send_queue(timeout=3.0)
                joined = "\n".join(cm.output)
                self.assertIn("HTTP 422", joined)
                self.assertIn("FSDJump", joined)
                self.assertIn("schema mismatch", joined)
                st = worker.get_status("elite_dangerous")
                self.assertIn("422", st["last_error"])
                self.assertIn("schema mismatch", st["last_error"])
            finally:
                worker.stop()

    def test_copperhead_loadout_engine_tuned_and_new_module_patterns(self):
        loadout = {
            "timestamp": "2026-12-09T15:49:28Z",
            "event": "Loadout",
            "Ship": "mediumsmuggler01",
            "ShipName": "",
            "Modules": [
                {
                    "Slot": "MainEngines",
                    "Item": "int_engine_size6_class5",
                    "Engineering": {
                        "BlueprintName": "Engine_Tuned",
                        "Level": 3,
                        "ExperimentalEffect": "special_engine_cooled",
                    },
                },
                {
                    "Slot": "FrameShiftDrive",
                    "Item": "int_hyperdrive_overcharge_size5_class5",
                    "Engineering": {
                        "BlueprintName": "FSD_LongRange",
                        "Level": 5,
                        "ExperimentalEffect": "special_fsd_heavy",
                    },
                },
            ],
        }
        res = _mat_opt.parse_ship_build_json(loadout)
        self.assertTrue(res["success"])
        self.assertEqual(res["ship_name"], "Copperhead")
        self.assertEqual(res["skipped_unmapped"], [])
        matched_mods = {item["module_name"]: item for item in res["matched_items"]}
        self.assertIn("Thrusters", matched_mods)
        self.assertEqual(matched_mods["Thrusters"]["blueprint_name"], "Clean")
        self.assertEqual(matched_mods["Thrusters"]["grade_to"], 3)
        self.assertEqual(matched_mods["Thrusters"]["experimental_effect"], "Thermal Spread")

        self.assertEqual(_mat_opt._map_canonical_module("hpt_scanjammer", "TinyHardpoint3"), "Scanner Scrambler")
        self.assertEqual(
            _mat_opt._map_canonical_module("hpt_manifestscanneutraliser", "TinyHardpoint4"),
            "Manifest Scan Neutraliser",
        )
        self.assertEqual(
            _mat_opt._map_canonical_module("int_silentrunning_mkii_size2_class3", "Slot09_Size2"),
            "Emissions Sink Stabiliser",
        )
        self.assertEqual(
            _mat_opt._map_canonical_module("int_largecargorack_size6_class1", "Slot02_Size6"),
            "Large Cargo Rack (Mk II)",
        )

    def test_shiptargeted_bounty_callout_and_dedup(self):
        self.assertEqual(
            [t["key"] for t in _callouts.CALLOUT_TOGGLES],
            ["exobiology", "fss_bio_predictor", "mining_prospector", "bgs_powerplay"],
        )
        emitted = []
        eng = _callouts.EliteCalloutsEngine(
            game_manager=_FakeGM(),
            callout_dispatcher=lambda p: emitted.append(p),
            dedup_window_sec=0.0,
        )
        try:
            # Zero bounties -> silent
            eng.handle_telemetry_event(
                "elite_dangerous",
                "ShipTargeted",
                {
                    "event": "ShipTargeted",
                    "TargetLocked": True,
                    "ScanStage": 2,
                    "PilotName": "Clean Trader",
                    "Ship": "type7",
                    "Faction": "Dark Wheel",
                    "LegalStatus": "Unknown",
                    "GlobalBounty": 0,
                    "LocalUnconfirmedFactionBounty": 0,
                },
            )
            self.assertEqual(len(emitted), 0)

            # Both global & unconfirmed local bounty -> single Tactical callout
            ev_s2 = {
                "event": "ShipTargeted",
                "TargetLocked": True,
                "ScanStage": 2,
                "PilotName": "Dread Pirate",
                "Ship": "mediumsmuggler01",
                "Ship_Localised": "Copperhead",
                "Faction": "Purple Mafia",
                "LegalStatus": "Wanted",
                "GlobalBounty": 1200000,
                "LocalUnconfirmedFactionBounty": 350000,
            }
            eng.handle_telemetry_event("elite_dangerous", "ShipTargeted", ev_s2)
            self.assertEqual(len(emitted), 1)
            self.assertEqual(emitted[0]["category"], "target_bounty")
            self.assertEqual(emitted[0]["character_id"], "tactical")
            self.assertIn("global bounty", emitted[0]["text"].lower())
            self.assertIn("unconfirmed local bounty", emitted[0]["text"].lower())

            # Incremental ScanStage 3 for the same target -> deduplicated
            ev_s3 = dict(ev_s2, ScanStage=3)
            eng.handle_telemetry_event("elite_dangerous", "ShipTargeted", ev_s3)
            self.assertEqual(len(emitted), 1)
        finally:
            eng.stop()

    def test_ambient_radio_criminal_and_unpoliced_routing(self):
        synth = _ambient.AmbientRadioEngine.synthesize_local_ship
        criminal_ships = {item[0] for item in _ambient._SYNTH_NPC_POOLS["anarchy_low_sec"]}
        high_sec_only = {item[0] for item in _ambient._SYNTH_NPC_POOLS["military_high_sec"]} - criminal_ships
        self.assertTrue(len(high_sec_only) > 0)

        for sec_label in ("High Criminal", "Medium Criminal", "Low Criminal", "Unpoliced"):
            with patch.object(_ambient.random, "random", return_value=0.9):
                for _ in range(15):
                    npc = synth({"economy": "None", "security": sec_label, "allegiance": "Independent"})
                    self.assertIn(npc["ship_type"], criminal_ships, msg=f"security={sec_label!r} got {npc}")
                    self.assertNotIn(npc["ship_type"], high_sec_only)

    def test_journal_indexer_statistics_crime_and_backward_compat(self):
        with tempfile.TemporaryDirectory() as tmp:
            jdir1 = Path(tmp) / "j1"
            jdir1.mkdir()
            (jdir1 / "Journal.2026-12-09T143708.01.log").write_text(
                json.dumps({
                    "timestamp": "2026-12-09T14:40:00Z",
                    "event": "Statistics",
                    "Combat": {"Bounties_Claimed": 10, "Bounty_Hunting_Profit": 500000},
                    "Exploration": {"Systems_Visited": 42, "Exploration_Profits": 1000000},
                    "Crime": {
                        "pfb_received": 3,
                        "pfb_total": 180000,
                        "pfb_highest": 90000,
                        "Total_Cleared_Unclaimed_Bounties": 25000,
                        "Total_Cleared_Unclaimed_Crimes": 2,
                        "Payoff_shipscan_Count": 1,
                        "Payoff_shipscan_Total": 5000,
                        "Payoff_contact_Count": 2,
                        "Payoff_contact_Total": 15000,
                        "Payoff_underworld_Count": 1,
                        "Payoff_underworld_Total": 30000,
                        "Piracy_Demands_Total": 4,
                        "Piracy_Demands_Trustworthy": 3,
                    },
                }) + "\n",
                encoding="utf-8",
            )
            db_path = os.path.join(tmp, "history.db")
            idx = _indexer.JournalIndexer(db_path=db_path, journal_dir=str(jdir1))
            try:
                idx.catch_up()
                summary = idx.get_stats()
                crime = summary["frontier_codex"]["Crime"]
                self.assertEqual(crime["pfb_total"], 180000)
                self.assertEqual(crime["Payoff_shipscan_Total"], 5000)
                self.assertEqual(crime["Payoff_contact_Total"], 15000)
                self.assertEqual(crime["Payoff_underworld_Total"], 30000)
                self.assertEqual(crime["Piracy_Demands_Total"], 4)
            finally:
                if getattr(idx, "_conn", None) is not None:
                    idx._conn.close()

            # Legacy Statistics without Crime section defaults all Crime keys cleanly to 0
            jdir2 = Path(tmp) / "j2"
            jdir2.mkdir()
            (jdir2 / "Journal.2026-12-01T100000.01.log").write_text(
                json.dumps({
                    "timestamp": "2026-12-01T10:00:00Z",
                    "event": "Statistics",
                    "Combat": {"Bounties_Claimed": 5},
                }) + "\n",
                encoding="utf-8",
            )
            db_legacy = os.path.join(tmp, "history_legacy.db")
            idx_legacy = _indexer.JournalIndexer(db_path=db_legacy, journal_dir=str(jdir2))
            try:
                idx_legacy.catch_up()
                summary_legacy = idx_legacy.get_stats()
                crime_legacy = summary_legacy["frontier_codex"]["Crime"]
                self.assertEqual(crime_legacy["pfb_total"], 0)
                self.assertEqual(crime_legacy["Piracy_Demands_Total"], 0)
            finally:
                if getattr(idx_legacy, "_conn", None) is not None:
                    idx_legacy._conn.close()

    def test_structural_kws_cleanup_binds_and_ui_updates(self):
        panel_txt = (_ED_DIR / "panel.html").read_text(encoding="utf-8")
        comp_txt = (_ED_DIR / "companion.html").read_text(encoding="utf-8")
        radio_txt = (_ED_DIR / "ambient_radio.py").read_text(encoding="utf-8")
        mod_doc = json.loads((_ED_DIR / "module.json").read_text(encoding="utf-8"))

        self.assertNotIn("hpt_killwarrantscanner", panel_txt)
        self.assertNotIn("Kill Warrant", panel_txt)
        self.assertNotIn("KWS warrant", radio_txt)

        self.assertIn("Scanner Scrambler", panel_txt)
        self.assertIn("Emissions Sink Stabiliser", panel_txt)
        self.assertIn("Large Cargo Rack (Mk II)", panel_txt)

        for html_txt in (panel_txt, comp_txt):
            self.assertIn("isCriminalOrUnpolicedSecurity", html_txt)
            self.assertIn("sec-warn", html_txt)
            self.assertIn("Crime &amp; Smuggling", html_txt)

        actions = mod_doc["binds_scanner"]["actions"]
        self.assertIn("TriggerScanNeutraliser", actions)
        self.assertIn("TriggerFieldNeutraliser", actions)
        mod_files = {
            f.get("file"): f
            for f in mod_doc["telemetry"]["companion_extractors"]
            if isinstance(f, dict) and f.get("file")
        }
        caps = mod_files["ModulesInfo.json"]["fields"]
        self.assertIn("has_emissions_sink_stabiliser", caps)
        self.assertIn("has_scan_neutraliser", caps)

    def test_spansh_material_trader_filter_and_service_guard(self):
        import urllib.request

        sys_intel = load_bundled_submodule("elite_dangerous", "system_intel")
        captured_bodies = []

        class _FakeResp:
            def __init__(self, body_bytes: bytes):
                self._body = body_bytes

            def read(self, _n=-1):
                return self._body

            def __enter__(self):
                return self

            def __exit__(self, *_a):
                return False

        def _fake_urlopen(req, timeout=6.0):
            captured_bodies.append(json.loads(req.data.decode("utf-8")))
            return _FakeResp(json.dumps({"results": [], "count": 0}).encode("utf-8"))

        with patch.object(urllib.request, "urlopen", side_effect=_fake_urlopen):
            sys_intel._default_spansh_traders_fetch("Giryak", timeout_sec=6.0)

        self.assertEqual(len(captured_bodies), 1)
        self.assertEqual(
            captured_bodies[0]["filters"]["services"],
            [{"name": "Material Trader"}],
        )

        def _fake_traders(_ref_sys, _timeout):
            return {
                "results": [
                    {
                        "name": "Dunbar Ring",
                        "system_name": "Giryak",
                        "type": "Orbis Starport",
                        "primary_economy": "Industrial",
                        "has_large_pad": True,
                        "distance": 0.0,
                        "distance_to_arrival": 444,
                        "services": [{"name": "Market"}, {"name": "Outfitting"}],
                    },
                    {
                        "name": "Crippen Port",
                        "system_name": "Haithis",
                        "type": "Coriolis Starport",
                        "primary_economy": "Industrial",
                        "has_large_pad": True,
                        "distance": 10.35,
                        "distance_to_arrival": 558,
                        "services": [{"name": "Market"}, {"name": "Material Trader"}],
                    },
                ]
            }

        mgr = sys_intel.EDSystemIntelManager(traders_fetcher=_fake_traders)
        res = mgr.build_material_traders_sync("Giryak")
        self.assertEqual([t["name"] for t in res["traders"]], ["Crippen Port"])
        self.assertEqual(res["traders"][0]["trader_type"], "Manufactured")

    def test_mail_slot_filter_restricted_to_large_starports_and_asteroid_bases(self):
        ext_mod = load_bundled_submodule("elite_dangerous", "extension")
        ext = ext_mod.EliteDangerousExtension()
        mod_doc = json.loads((_ED_DIR / "module.json").read_text(encoding="utf-8"))

        # 1. station_has_mail_slot allows ONLY Large Starports + AsteroidBase
        for allowed in ("Coriolis", "Orbis", "Ocellus", "Bernal", "Dodecahedron", "AsteroidBase"):
            self.assertTrue(_ambient.station_has_mail_slot(allowed), msg=f"expected mail slot for {allowed}")
        for disallowed in (
            "OnFootSettlement",
            "CraterOutpost",
            "CraterPort",
            "PlanetaryPort",
            "PlanetaryOutpost",
            "SurfaceStation",
            "Outpost",
            "FleetCarrier",
            "SquadronCarrier",
            "Megaship",
            "Installation",
            "",
        ):
            self.assertFalse(_ambient.station_has_mail_slot(disallowed), msg=f"did NOT expect mail slot for {disallowed}")

        # 2. Sanitizer rewrites Fenrir's mail-slot / orbital-slot phrases for non-mail-slot sites, preserving Large Starports
        fenrir_orb = "Deceleration curve is steady — our drift vector will set us right into the orbital slot."
        fenrir_mail = "[CHAR:fenrir] Either that, or the captain took three tries to line up with the mailslot."
        for st_type in ("OnFootSettlement", "Outpost", "FleetCarrier", "SquadronCarrier", ""):
            out_orb = _ambient.sanitize_mail_slot_references(fenrir_orb, station_type=st_type)
            out_mail = _ambient.sanitize_mail_slot_references(fenrir_mail, station_type=st_type)
            self.assertNotIn("orbital slot", out_orb.lower())
            self.assertIn("landing pad", out_orb.lower())
            self.assertNotIn("mailslot", out_mail.lower())
            self.assertIn("[CHAR:fenrir]", out_mail)
            self.assertIn("landing pad", out_mail.lower())

        for allowed in ("Coriolis", "Orbis", "Ocellus", "AsteroidBase"):
            self.assertEqual(
                _ambient.sanitize_mail_slot_references(fenrir_mail, station_type=allowed),
                fenrir_mail,
            )

        # 3. Extension grounding & proactive callout sanitizer behave identically
        rule_settle = ext.describe_chitchat_grounding({"station": "Dav's Hope", "station_type": "OnFootSettlement"})
        self.assertIn("NO mail slot", rule_settle)
        rule_carrier = ext.describe_chitchat_grounding({"station": "Q4T-71B", "station_type": "SquadronCarrier"})
        self.assertIn("NO mail slot", rule_carrier)
        rule_orbis = ext.describe_chitchat_grounding({"station": "Jameson Memorial", "station_type": "Orbis"})
        self.assertIn("mail slot present", rule_orbis)

        san_settle = ext.sanitize_proactive_callout(
            "Punching straight through the mail slot now, Commander.",
            state_snapshot={"station": "Dav's Hope", "station_type": "OnFootSettlement"},
        )
        self.assertNotIn("mail slot", san_settle.lower())
        self.assertIn("onto the landing pad", san_settle.lower())

        # 4. Ambient radio prompt enforces no-mail-slot rule on settlements/outposts/carriers
        p_outpost = _ambient.AmbientRadioEngine.build_station_chatter_prompt({
            "station_name": "Pater's Memorial",
            "station_type": "Outpost",
            "allegiance": "Independent",
            "star_system": "Giryak",
        })
        self.assertIn("NEVER mention a mail slot", p_outpost)
        p_coriolis = _ambient.AmbientRadioEngine.build_station_chatter_prompt({
            "station_name": "Jameson Memorial",
            "station_type": "Coriolis",
            "allegiance": "Independent",
            "star_system": "Shinrarta Dezhra",
        })
        self.assertNotIn("NEVER mention a mail slot", p_coriolis)

        # 5. module.json tracks station_type cleanly
        self.assertIn("station_type", mod_doc["telemetry"]["initial_state"])
        handled_events = {
            ev for h in mod_doc["telemetry"]["event_handlers"] for ev in (h.get("events") or [])
        }
        for req_ev in ("Docked", "DockingRequested", "DockingGranted", "ApproachSettlement"):
            self.assertIn(req_ev, handled_events)

    def test_shiptargeted_bounty_callout_skips_own_ship(self):
        emitted = []
        eng = _callouts.EliteCalloutsEngine(
            game_manager=_FakeGM(),
            callout_dispatcher=lambda p: emitted.append(p),
            dedup_window_sec=0.0,
        )
        try:
            eng.handle_telemetry_event(
                "elite_dangerous",
                "ShipTargeted",
                {
                    "event": "ShipTargeted",
                    "TargetLocked": True,
                    "ScanStage": 3,
                    "PilotName": "$RolePanel2_crew; $cmdr_decorate:#name=Retholtz;",
                    "PilotName_Localised": "Crew CMDR Retholtz",
                    "Ship": "explorer_nx",
                    "Ship_Localised": "Caspian Explorer",
                    "GlobalBounty": 250000,
                    "LegalStatus": "Wanted",
                },
                state_snapshot={"commander_name": "Retholtz"},
            )
            self.assertEqual(len(emitted), 0)
        finally:
            eng.stop()


if __name__ == "__main__":
    unittest.main()
