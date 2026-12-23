"""
Tests for Elite Dangerous "Plotter" Tab, Spansh routing + Journal auto-advance,
EDDN Sync controls, confirmation/conflict suppression, and strict Elite Dangerous isolation.
"""

import json
import os
import tempfile
import unittest

from core.game_extensions import load_bundled_submodule
from core.game_engine import GameEngine
from core.game_modules import get_game_ui_capabilities
from tools.dispatcher import ToolDispatcher

_ed_plotter_mod = load_bundled_submodule("elite_dangerous", "plotter")
_eddn_mod = load_bundled_submodule("elite_dangerous", "eddn_sync")
ElitePlotterManager = _ed_plotter_mod.ElitePlotterManager
is_elite_dangerous_game = _ed_plotter_mod.is_elite_dangerous_game
EDDN_UPLOAD_URL = _eddn_mod.EDDN_UPLOAD_URL
EddnUploaderWorker = _eddn_mod.EddnUploaderWorker
detect_eddn_conflict = _eddn_mod.detect_eddn_conflict
format_eddn_payload = _eddn_mod.format_eddn_payload
is_live_client_version = _eddn_mod.is_live_client_version


class TestElitePlotterIsolation(unittest.TestCase):
    def test_ui_capabilities_strictly_isolated_to_elite_dangerous(self):
        ed_caps = get_game_ui_capabilities("elite_dangerous")
        cd_caps = get_game_ui_capabilities("crimson_desert")
        self.assertTrue(ed_caps["plotter_tab"])
        self.assertTrue(ed_caps["eddn_sync"])
        self.assertFalse(cd_caps["plotter_tab"])
        self.assertFalse(cd_caps["eddn_sync"])

    def test_is_elite_dangerous_game_helper(self):
        self.assertTrue(is_elite_dangerous_game("elite_dangerous"))
        self.assertTrue(is_elite_dangerous_game("elite_dangerous_64"))
        self.assertTrue(is_elite_dangerous_game("custom_ed", {"process_name": "EliteDangerous64.exe"}))
        self.assertFalse(is_elite_dangerous_game("crimson_desert", {"process_name": "CrimsonDesert.exe"}))
        self.assertFalse(is_elite_dangerous_game("msfs", {"process_name": "FlightSimulator.exe"}))

    def test_tool_fencing_exposes_spansh_tools_only_for_elite_dangerous(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            prof_path = os.path.join(tmpdir, "games_profiles.json")
            with open(prof_path, "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "active_profile": "crimson_desert",
                        "profiles": {
                            "crimson_desert": {
                                "display_name": "Crimson Desert",
                                "process_name": "CrimsonDesert.exe",
                            },
                            "elite_dangerous": {
                                "display_name": "Elite Dangerous",
                                "process_name": "EliteDangerous64.exe",
                            },
                        },
                    },
                    f,
                )

            dispatcher = ToolDispatcher()
            ge = GameEngine(dispatcher=dispatcher, profiles_path=prof_path)
            ge.manager.active_telemetry_adapter = None
            ge.manager.ed_watcher = None
            ge.manager.data["active_profile"] = "crimson_desert"
            try:
                cd_tools = ge.get_allowed_tool_names()
                self.assertNotIn("plot_neutron_route", cd_tools)
                self.assertNotIn("plot_cargo_vector", cd_tools)
                self.assertNotIn("plot_xeno_survey", cd_tools)

                ge.manager.data["active_profile"] = "elite_dangerous"
                ed_tools = ge.get_allowed_tool_names()
                self.assertIn("plot_neutron_route", ed_tools)
                self.assertIn("plot_cargo_vector", ed_tools)
                self.assertIn("plot_xeno_survey", ed_tools)
            finally:
                ge.stop()

    def test_frontend_html_and_js_placement_and_isolation_guards(self):
        from tests._helpers import REPO_ROOT
        root = str(REPO_ROOT)
        with open(os.path.join(root, "ui", "static", "index.html"), "r", encoding="utf-8") as f:
            html = f.read()
        with open(os.path.join(root, "ui", "static", "games_tab.js"), "r", encoding="utf-8") as f:
            js = f.read()

        # Subtab order: POIs & Intel -> Plotter -> Controls & Extensions
        pos_intel = html.index('data-game-subtab="intel"')
        pos_plotter = html.index('data-game-subtab="plotter"')
        pos_controls = html.index('data-game-subtab="controls"')
        self.assertLess(pos_intel, pos_plotter)
        self.assertLess(pos_plotter, pos_controls)
        self.assertIn('id="btn-game-subtab-plotter" data-game-subtab="plotter"', html)

        # EDDN Sync section inside settings_profile with <hr> divider; Chat Window & Ambient Radio inside Voice & Rosters
        pos_eddn = html.index('id="game-eddn-sync-section"')
        pos_voice = html.index('id="card-game-voice-roster"')
        pos_chat = html.index('id="game-chat-window-row"')
        pos_ambient = html.index('id="game-ambient-radio-row"')
        self.assertLess(pos_eddn, pos_voice)
        self.assertLess(pos_voice, pos_chat)
        self.assertLess(pos_chat, pos_ambient)
        self.assertIn('<hr class="game-settings-divider"', html)
        self.assertIn('id="chk-game-eddn-sync"', html)
        self.assertIn('id="chk-game-eddn-delay-exobio" checked disabled', html)

        # Confirmation dialog exact required copy
        self.assertIn("Enable EDDN Data Sync?", html)
        self.assertIn(
            "Running multiple uploaders simultaneously creates duplicate galaxy submissions.",
            html,
        )
        self.assertIn('id="chk-companion-syncs-eddn"', html)

        # JS isolation helper and guard
        self.assertIn("function isEliteDangerousProfile(", js)
        self.assertIn("if (target === 'plotter' && !isED)", js)
        self.assertIn("chkEddn.checked = false;\n                openEddnConfirmModal();", js)


class TestElitePlotterSpanshAndJournal(unittest.TestCase):
    def _make_plotter(self, tmpdir, http_fn=None, copied_out=None):
        state_path = os.path.join(tmpdir, "plotter.json")
        copied = copied_out if copied_out is not None else []

        def _clip(txt):
            copied.append(txt)
            return True

        return ElitePlotterManager(
            state_path=state_path,
            clipboard_fn=_clip,
            http_fn=http_fn,
            poll_interval_sec=0.01,
        )

    def test_neutron_route_nearest_fallback_and_fsdjump_advance(self):
        calls = []

        def _fake_http(method, url, data=None, timeout_sec=15.0):
            calls.append((method, url, data))
            if url.endswith("/api/nearest"):
                return 200, {"system": {"name": "Sol"}}
            if url.endswith("/api/route"):
                if data.get("from") == "Unmapped Sector XY-1":
                    return 400, {"error": "Could not find starting system"}
                return 200, {"job": "job-neutron-1"}
            if url.endswith("/api/results/job-neutron-1"):
                return 200, {
                    "status": "ok",
                    "result": {
                        "distance": 350.0,
                        "system_jumps": [
                            {"system": "Sol", "distance_jumped": 0.0, "distance_left": 350.0, "neutron_star": False, "star_class": "G2 V", "jumps": 0},
                            {"system": "Jackson's Lighthouse", "distance_jumped": 120.0, "distance_left": 230.0, "neutron_star": True, "star_class": "N", "jumps": 1},
                            {"system": "HIP 12345", "distance_jumped": 130.0, "distance_left": 100.0, "neutron_star": False, "star_class": "K1 V", "jumps": 1},
                            {"system": "Colonia", "distance_jumped": 100.0, "distance_left": 0.0, "neutron_star": False, "star_class": "M2 V", "jumps": 1},
                        ],
                    },
                }
            return 404, {"error": "Not found"}

        with tempfile.TemporaryDirectory() as tmpdir:
            copied = []
            plotter = self._make_plotter(tmpdir, http_fn=_fake_http, copied_out=copied)
            plotter.sync_telemetry_from_state({
                "star_system": "Unmapped Sector XY-1",
                "star_pos": [1.0, 2.0, 3.0],
                "max_jump_range": 68.4,
            })
            res = plotter.plot_neutron_route("Colonia")
            self.assertTrue(res["success"])
            self.assertEqual(res["start_system"], "Sol")
            # From an unmapped system, the nearest mapped system (Sol) is the first hop
            self.assertEqual(res["next_hop"], "Sol")
            self.assertEqual(copied[-1], "Sol")

            hops = res["route"]["hops"]
            self.assertEqual(hops[0]["star_type"], "fuel")
            self.assertEqual(hops[1]["star_type"], "neutron")
            self.assertEqual(hops[0]["status"], "current")

            # Live FSDJump to Sol clears Sol and copies Jackson's Lighthouse
            adv_sol = plotter.handle_journal_event("FSDJump", {"event": "FSDJump", "StarSystem": "Sol"}, {})
            self.assertEqual(adv_sol["clipboard_copied"], "Jackson's Lighthouse")

            # Live FSDJump to Jackson's Lighthouse clears it and copies HIP 12345
            adv = plotter.handle_journal_event("FSDJump", {"event": "FSDJump", "StarSystem": "Jackson's Lighthouse"}, {})
            self.assertTrue(adv["changed"])
            self.assertIn("neutron", adv["advanced"])
            self.assertEqual(adv["clipboard_copied"], "HIP 12345")

            snap = plotter.get_snapshot()
            self.assertEqual(snap["routes"]["neutron"]["hops"][1]["status"], "completed")
            self.assertEqual(snap["routes"]["neutron"]["hops"][2]["status"], "current")

            # Plotting when already docked/located in Sol marks Sol completed immediately
            plotter.sync_telemetry_from_state({"star_system": "Sol"})
            res_direct = plotter.plot_neutron_route("Colonia", source="Sol")
            self.assertTrue(res_direct["success"])
            self.assertEqual(res_direct["route"]["hops"][0]["status"], "completed")
            self.assertEqual(res_direct["next_hop"], "Jackson's Lighthouse")

            # Quick actions: skip_hop, clear_route, set_active_route
            skipped = plotter.skip_hop("neutron")
            self.assertEqual(skipped["active_next_hop"]["system"], "HIP 12345")

            # Reload from disk and verify accordion collapse + route persist
            plotter.set_section_collapsed("neutron", True)
            plotter2 = self._make_plotter(tmpdir, http_fn=_fake_http)
            snap2 = plotter2.get_snapshot()
            self.assertTrue(snap2["ui_state"]["collapsed"]["neutron"])
            self.assertEqual(snap2["routes"]["neutron"]["hops"][1]["system"], "Jackson's Lighthouse")
            self.assertEqual(snap2["active_next_hop"]["system"], "HIP 12345")

            cleared = plotter2.clear_route("neutron")
            self.assertIsNone(cleared["routes"]["neutron"])

    def test_cargo_vector_filter_and_docked_advance(self):
        def _fake_http(method, url, data=None, timeout_sec=15.0):
            if url.endswith("/api/trade/route"):
                return 200, {"job": "job-trade-1"}
            if url.endswith("/api/results/job-trade-1"):
                return 200, {
                    "status": "ok",
                    "result": [
                        {
                            "source": {"system": "Shinrarta Dezhra", "station": "Jameson Memorial", "station_type": "Orbis Starport", "max_landing_pad_size": "L", "distance_to_arrival": 310},
                            "destination": {"system": "Deciat", "station": "Farseer Base", "station_type": "Odyssey Settlement", "max_landing_pad_size": "M", "distance_to_arrival": 1150, "is_planetary": True},
                            "commodities": [{"name": "Gold", "amount": 100, "profit": 1500000}],
                            "total_profit": 1500000,
                            "distance": 42.5,
                        },
                        {
                            "source": {"system": "Deciat", "station": "Farseer Base", "station_type": "Odyssey Settlement", "max_landing_pad_size": "M", "distance_to_arrival": 1150, "is_planetary": True},
                            "destination": {"system": "Sol", "station": "Abraham Lincoln", "station_type": "Coriolis Starport", "max_landing_pad_size": "L", "distance_to_arrival": 420},
                            "commodities": [{"name": "Silver", "amount": 200, "profit": 2000000}],
                            "total_profit": 2000000,
                            "distance": 55.0,
                        },
                    ],
                }
            return 404, {}

        with tempfile.TemporaryDirectory() as tmpdir:
            copied = []
            plotter = self._make_plotter(tmpdir, http_fn=_fake_http, copied_out=copied)
            plotter.sync_telemetry_from_state({
                "star_system": "Shinrarta Dezhra",
                "station": "Jameson Memorial",
                "max_jump_range": 40.0,
                "cargo_capacity": 256,
                "ship_pad_size": "L",
                "credits": 50_000_000,
            })
            res = plotter.plot_cargo_vector()
            self.assertTrue(res["success"])
            hops = res["route"]["hops"]
            self.assertEqual(len(hops), 3)
            self.assertEqual(hops[0]["buy_manifest_text"], "Buy 100t Gold")
            self.assertEqual(hops[-1]["buy_manifest_text"], "SELL ALL (Final Destination)")
            self.assertEqual(hops[1]["facility_type"], "settlement")

            # Docked at Jameson Memorial advances to Deciat
            adv = plotter.handle_journal_event("Docked", {"event": "Docked", "StarSystem": "Shinrarta Dezhra", "StationName": "Jameson Memorial"}, {})
            self.assertIn("cargo", adv["advanced"])
            self.assertEqual(adv["clipboard_copied"], "Deciat")

            # Filter ports_only drops settlement
            f_res = plotter.set_cargo_facility_filter("ports_only", replot=False)
            filtered_hops = f_res["routes"]["cargo"]["hops"]
            self.assertTrue(all(h["facility_type"] == "port" for h in filtered_hops))

    def test_xeno_survey_high_payout_filter_and_scan_organic_advance(self):
        def _fake_http(method, url, data=None, timeout_sec=15.0):
            if url.endswith("/api/exobiology/route"):
                return 200, {"job": "job-xeno-1"}
            if url.endswith("/api/results/job-xeno-1"):
                return 200, {
                    "status": "ok",
                    "result": [
                        {
                            "name": "Synuefe AA-A h1",
                            "distance": 24.5,
                            "bodies": [
                                {
                                    "name": "Synuefe AA-A h1 A 3 a",
                                    "was_footfalled": False,
                                    "distance_to_arrival": 420,
                                    "landmarks": [
                                        {"subtype": "Stratum Tectonicas", "value": 19010800},
                                        {"subtype": "Bacterium Aurasus", "value": 1000000},
                                    ],
                                },
                                {
                                    "name": "Synuefe AA-A h1 B 1",
                                    "was_footfalled": True,
                                    "distance_to_arrival": 900,
                                    "landmarks": [
                                        {"subtype": "Bacterium Cerbrus", "value": 1689800},
                                    ],
                                },
                            ],
                        },
                        {
                            "name": "Synuefe BB-B g2",
                            "distance": 30.0,
                            "bodies": [
                                {
                                    "name": "Synuefe BB-B g2 1 a",
                                    "was_footfalled": False,
                                    "distance_to_arrival": 300,
                                    "landmarks": [
                                        {"subtype": "Tussock Virgam", "value": 14313700},
                                    ],
                                },
                            ],
                        },
                    ],
                }
            return 404, {}

        with tempfile.TemporaryDirectory() as tmpdir:
            copied = []
            plotter = self._make_plotter(tmpdir, http_fn=_fake_http, copied_out=copied)
            plotter.sync_telemetry_from_state({"star_system": "Sol", "max_jump_range": 60.0})
            res = plotter.plot_xeno_survey(high_payout_only=True)
            self.assertTrue(res["success"])
            hops = res["route"]["hops"]
            # B 1 only had Bacterium (<7M), so filtered out; A 3 a loses low Bacterium target
            self.assertEqual(len(hops), 2)
            self.assertTrue(hops[0]["first_footfall_bonus"])
            self.assertEqual(len(hops[0]["targets"]), 1)
            self.assertEqual(hops[0]["targets"][0]["species"], "Stratum Tectonicas")

            # ScanOrganic 1/3 -> 2/3 -> 3/3 auto-advances to Synuefe BB-B g2
            plotter.handle_journal_event("ScanOrganic", {"ScanType": "Log", "Species_Localised": "Stratum Tectonicas", "StarSystem": "Synuefe AA-A h1", "Body": "Synuefe AA-A h1 A 3 a"}, {})
            self.assertEqual(plotter.get_snapshot()["routes"]["xeno"]["hops"][0]["samples_done"], 1)
            plotter.handle_journal_event("ScanOrganic", {"ScanType": "Sample", "Species_Localised": "Stratum Tectonicas", "StarSystem": "Synuefe AA-A h1", "Body": "Synuefe AA-A h1 A 3 a"}, {})
            self.assertEqual(plotter.get_snapshot()["routes"]["xeno"]["hops"][0]["samples_done"], 2)
            adv = plotter.handle_journal_event("ScanOrganic", {"ScanType": "Analyse", "Species_Localised": "Stratum Tectonicas", "StarSystem": "Synuefe AA-A h1", "Body": "Synuefe AA-A h1 A 3 a"}, {})
            self.assertIn("xeno", adv["advanced"])
            self.assertEqual(adv["clipboard_copied"], "Synuefe BB-B g2")
            self.assertEqual(plotter.get_snapshot()["routes"]["xeno"]["hops"][0]["status"], "completed")
            self.assertEqual(plotter.get_snapshot()["routes"]["xeno"]["hops"][0]["samples_done"], 3)

            # Uncheck High Payout Only -> restores B 1 low-value target
            unfiltered = plotter.set_xeno_high_payout_only(False)
            self.assertEqual(len(unfiltered["routes"]["xeno"]["hops"]), 3)

    def test_cartography_label_and_cargo_route_mode_toggle(self):
        from assets.game_modules.elite_dangerous.plotter import ROUTE_LABELS

        self.assertEqual(ROUTE_LABELS["riches"], "Cartography Run")
        self.assertEqual(ROUTE_LABELS["shadow"], "Shadow Run")
        with tempfile.TemporaryDirectory() as tmpdir:
            plotter = self._make_plotter(tmpdir, http_fn=lambda *_a, **_kw: (200, {}))
            self.assertEqual(plotter.get_snapshot()["ui_state"]["cargo_route_mode"], "multi_hop")
            res_loop = plotter.set_cargo_route_mode("loop")
            self.assertTrue(res_loop["success"])
            self.assertEqual(res_loop["ui_state"]["cargo_route_mode"], "loop")
            res_mh = plotter.set_cargo_route_mode("multi_hop")
            self.assertTrue(res_mh["success"])
            self.assertEqual(res_mh["ui_state"]["cargo_route_mode"], "multi_hop")


class TestEddnSyncAndConflictGuard(unittest.TestCase):
    def _make_fake_gm(self, profile):
        class _FakeGM:
            def __init__(self, p):
                self.profiles = {"elite_dangerous": p}
                self.saved = 0

            def get_profile(self, gid):
                return self.profiles.get(gid)

            def save_profile(self, gid):
                self.saved += 1

        return _FakeGM(profile)

    def test_conflict_detection_auto_disables_eddn_and_blocks_re_enable(self):
        # 1. Companion app marked syncs_eddn
        prof = {
            "display_name": "Elite Dangerous",
            "process_name": "EliteDangerous64.exe",
            "eddn_sync_enabled": True,
            "companion_apps": [
                {"id": "edmc", "name": "EDMC", "executable": "EDMarketConnector.exe", "syncs_eddn": True}
            ],
        }
        conflict = detect_eddn_conflict(prof, running_procs=set())
        self.assertIsNotNone(conflict)
        self.assertIn("Auto-disabled: EDMC", conflict["message"])

        # 2. Known running process even without companion_apps entry
        prof_clean = {
            "display_name": "Elite Dangerous",
            "process_name": "EliteDangerous64.exe",
            "eddn_sync_enabled": True,
            "companion_apps": [],
        }
        c2 = detect_eddn_conflict(prof_clean, running_procs={"eddiscovery.exe"})
        self.assertIsNotNone(c2)
        self.assertIn("EDDiscovery", c2["message"])

        # 3. Worker auto-disables profile flag when conflict active
        with tempfile.TemporaryDirectory() as tmpdir:
            gm = self._make_fake_gm(prof_clean)
            posted = []
            worker = EddnUploaderWorker(
                gm,
                queue_path=os.path.join(tmpdir, "q.json"),
                uploader_id_path=os.path.join(tmpdir, "uid.txt"),
                post_fn=lambda url, p: posted.append((url, p)) or 200,
                running_procs_fn=lambda: {"eddi.exe"},
            )
            try:
                status = worker.get_status("elite_dangerous")
                self.assertFalse(status["enabled"])
                self.assertFalse(prof_clean["eddn_sync_enabled"])
                self.assertIn("EDDI", status["conflict"]["message"])
            finally:
                worker.stop()

    def test_privacy_stripping_beta_guard_and_exobio_docked_delay(self):
        self.assertFalse(is_live_client_version(""))
        self.assertFalse(is_live_client_version("4.0.0.1800 Beta 1"))
        self.assertFalse(is_live_client_version("3.8.0.409"))
        self.assertTrue(is_live_client_version("4.0.0.1900"))

        payload = format_eddn_payload(
            "FSDJump",
            {
                "timestamp": "2026-11-30T12:00:00Z",
                "event": "FSDJump",
                "StarSystem": "Deciat",
                "SystemAddress": 671222670713,
                "StarPos": [122.625, -0.8125, -47.28125],
                "Commander": "CMDR SecretName",
                "FID": "F1234567",
                "Credits": 999999999,
                "FuelUsed": 4.5,
                "JumpDist": 55.2,
                "StarClass_Localised": "G Star",
                "Factions": [{"Name": "Deciat Gold Co", "MyReputation": 85.0, "Influence": 0.45}],
            },
            header={"uploaderID": "anon123", "gameversion": "4.0.0.1900"},
        )
        msg_str = json.dumps(payload)
        self.assertNotIn("SecretName", msg_str)
        self.assertNotIn("F1234567", msg_str)
        self.assertNotIn("Credits", msg_str)
        self.assertNotIn("MyReputation", msg_str)
        self.assertNotIn("_Localised", msg_str)
        self.assertNotIn("FuelUsed", msg_str)

        with tempfile.TemporaryDirectory() as tmpdir:
            prof = {
                "display_name": "Elite Dangerous",
                "process_name": "EliteDangerous64.exe",
                "eddn_sync_enabled": True,
                "eddn_delay_exobio_until_docked": True,
                "companion_apps": [],
            }
            gm = self._make_fake_gm(prof)
            posted = []

            def _fake_post(url, body):
                posted.append((url, body))
                return 200

            worker = EddnUploaderWorker(
                gm,
                queue_path=os.path.join(tmpdir, "q.json"),
                uploader_id_path=os.path.join(tmpdir, "uid.txt"),
                post_fn=_fake_post,
                running_procs_fn=set,
            )
            try:
                # 1. Beta header blocks upload
                worker.handle_journal_event("elite_dangerous", "Fileheader", {"event": "Fileheader", "gameversion": "4.0.0.1900 Beta"}, {})
                r_beta = worker.handle_journal_event("elite_dangerous", "FSDJump", {"event": "FSDJump", "StarSystem": "Sol", "StarPos": [0, 0, 0]}, {})
                self.assertEqual(r_beta["action"], "skipped_non_live")
                worker.flush_send_queue()
                self.assertEqual(len(posted), 0)

                # 2. Switch to Live client -> FSDJump uploads, Scan/FSSBodySignals/ScanOrganic queue until Docked
                worker.handle_journal_event("elite_dangerous", "LoadGame", {"event": "LoadGame", "gameversion": "4.0.0.1900", "Odyssey": True, "Horizons": True}, {})
                r_jump = worker.handle_journal_event("elite_dangerous", "FSDJump", {"event": "FSDJump", "StarSystem": "Deciat", "StarPos": [1, 2, 3]}, {})
                self.assertEqual(r_jump["action"], "enqueued")
                worker.flush_send_queue()
                self.assertEqual(len(posted), 1)
                self.assertEqual(posted[0][0], EDDN_UPLOAD_URL)

                r_scan = worker.handle_journal_event("elite_dangerous", "Scan", {"event": "Scan", "BodyName": "Deciat 1", "StarSystem": "Deciat", "StarPos": [1, 2, 3]}, {})
                r_fss = worker.handle_journal_event("elite_dangerous", "FSSBodySignals", {"event": "FSSBodySignals", "BodyName": "Deciat 1", "BodyID": 1, "Signals": [], "StarSystem": "Deciat", "StarPos": [1, 2, 3]}, {})
                r_org = worker.handle_journal_event("elite_dangerous", "ScanOrganic", {"event": "ScanOrganic", "ScanType": "Analyse", "Species": "Stratum", "StarSystem": "Deciat", "StarPos": [1, 2, 3]}, {})
                self.assertEqual(r_scan["action"], "queued_until_docked")
                self.assertEqual(r_fss["action"], "queued_until_docked")
                self.assertEqual(r_org["action"], "queued_until_docked")
                self.assertEqual(len(worker.exobio_queue), 3)
                worker.flush_send_queue()
                self.assertEqual(len(posted), 1)  # Still held locally!

                # 3. Docked flushes Docked + all 3 queued exobio payloads
                r_dock = worker.handle_journal_event("elite_dangerous", "Docked", {"event": "Docked", "StarSystem": "Deciat", "StationName": "Garay Terminal", "StarPos": [1, 2, 3]}, {})
                self.assertEqual(r_dock["action"], "enqueued_and_flushed")
                self.assertEqual(r_dock["flushed_count"], 3)
                worker.flush_send_queue()
                self.assertEqual(len(posted), 5)
                self.assertEqual(len(worker.exobio_queue), 0)
            finally:
                worker.stop()


class TestToolsAndGameManagerIntegration(unittest.TestCase):
    def test_spansh_tools_and_eddn_companion_suppression_via_game_engine(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            prof_path = os.path.join(tmpdir, "games_profiles.json")
            with open(prof_path, "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "active_profile": "crimson_desert",
                        "profiles": {
                            "crimson_desert": {
                                "display_name": "Crimson Desert",
                                "process_name": "CrimsonDesert.exe",
                            },
                            "elite_dangerous": {
                                "display_name": "Elite Dangerous",
                                "process_name": "EliteDangerous64.exe",
                            },
                        },
                    },
                    f,
                )

            dispatcher = ToolDispatcher()
            ge = GameEngine(dispatcher=dispatcher, profiles_path=prof_path)
            ge.manager.active_telemetry_adapter = None
            ge.manager.ed_watcher = None
            ge.manager.data["active_profile"] = "crimson_desert"
            try:
                ge.manager.ed_plotter = ElitePlotterManager(
                    state_path=os.path.join(tmpdir, "plotter.json"),
                    clipboard_fn=lambda _: True,
                    http_fn=lambda method, url, data=None, timeout_sec=15.0: (
                        (200, {"job": "j1"}) if url.endswith("/api/route")
                        else (200, {"status": "ok", "result": {"distance": 100.0, "system_jumps": [
                            {"system": "Sol", "distance_jumped": 0.0, "distance_left": 100.0, "star_class": "G", "jumps": 0},
                            {"system": "Alpha Centauri", "distance_jumped": 4.4, "distance_left": 95.6, "star_class": "G", "jumps": 1},
                        ]}})
                    ),
                    poll_interval_sec=0.01,
                )

                # Rejects non-Elite game
                blocked = dispatcher._custom_handlers["plot_neutron_route"](destination="Alpha Centauri")
                self.assertEqual(blocked["status"], "error")

                # Works when Elite Dangerous is active
                ge.manager.data["active_profile"] = "elite_dangerous"
                ge.manager.ed_plotter.sync_telemetry_from_state({"star_system": "Sol", "max_jump_range": 45.0})
                ok_res = dispatcher._custom_handlers["plot_neutron_route"](destination="Alpha Centauri")
                self.assertEqual(ok_res["status"], "success")
                self.assertEqual(ok_res["next_hop"], "Alpha Centauri")

                # EDDN Sync enable + auto-disable when adding companion app with syncs_eddn=True
                ge.manager.eddn_worker._running_procs_fn = set
                en_res = ge.manager.set_eddn_sync_enabled("elite_dangerous", True)
                self.assertTrue(en_res["enabled"])

                add_res = ge.manager.add_companion_app(
                    "elite_dangerous",
                    "EDMC",
                    "EDMarketConnector.exe",
                    "Market uploader",
                    syncs_eddn=True,
                )
                self.assertTrue(add_res["success"])
                eddn_st = ge.manager.get_eddn_settings("elite_dangerous")
                self.assertFalse(eddn_st["enabled"])
                self.assertIsNotNone(eddn_st["conflict"])
                self.assertIn("Auto-disabled: EDMC", eddn_st["conflict"]["message"])

                # Cannot re-enable while conflicting companion app is marked syncs_eddn
                blocked_en = ge.manager.set_eddn_sync_enabled("elite_dangerous", True)
                self.assertFalse(blocked_en["success"])
                self.assertFalse(blocked_en["enabled"])
            finally:
                ge.stop()


class TestRollingGalaxyPlotterAndCallouts(unittest.TestCase):
    def test_extract_fsd_loadout_specs_caspian_and_standard(self):
        extract_specs = _ed_plotter_mod.extract_fsd_loadout_specs
        caspian_mods = [
            {"Slot": "Slot07_Size5", "Item": "int_guardianfsdbooster_size5", "On": True},
            {
                "Slot": "FrameShiftDrive",
                "Item": "int_hyperdrive_overcharge_size8_class5_overchargebooster_mkii",
                "On": True,
                "Engineering": {
                    "Modifiers": [
                        {"Label": "FSDOptimalMass", "Value": 7528.039551},
                    ]
                },
            },
        ]
        c_specs = extract_specs(caspian_mods)
        self.assertEqual(c_specs["fsd_booster_bonus"], 10.5)
        self.assertEqual(c_specs["fsd_max_fuel"], 6.8)
        self.assertAlmostEqual(c_specs["fsd_optimal_mass"], 7528.04, places=2)
        self.assertAlmostEqual(c_specs["fsd_fuel_power"], 2.5, places=3)
        self.assertTrue(c_specs["has_mkii_fsd"])
        self.assertEqual(_ed_plotter_mod._detect_supercharge_multiplier("Mandalay", "Scout", has_mkii_fsd=True), 6)

        std_mods = [
            {"Slot": "Slot05_Size5", "Item": "int_guardianfsdbooster_size5", "On": True},
            {
                "Slot": "FrameShiftDrive",
                "Item": "int_hyperdrive_size6_class5",
                "On": True,
                "Engineering": {
                    "Modifiers": [
                        {"Label": "MaxFuelPerJump", "Value": 8.0},
                        {"Label": "FSDOptimalMass", "Value": 2905.2},
                    ]
                },
            },
        ]
        s_specs = extract_specs(std_mods)
        self.assertEqual(s_specs["fsd_max_fuel"], 8.0)
        self.assertAlmostEqual(s_specs["fsd_optimal_mass"], 2905.2, places=2)
        self.assertAlmostEqual(s_specs["fsd_fuel_power"], 2.6, places=3)
        self.assertFalse(s_specs["has_mkii_fsd"])
        self.assertEqual(_ed_plotter_mod._detect_supercharge_multiplier("Anaconda", "Explorer", has_mkii_fsd=False), 4)

    def test_constant_laden_mass_params_keep_jump_range_flat_and_safe(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            pm = ElitePlotterManager(state_path=os.path.join(tmpdir, "p.json"), clipboard_fn=lambda _: True)
            tel = {
                "unladen_mass": 1501.85,
                "cargo_capacity": 12,
                "fuel_capacity": 128.0,
                "fuel_reserve_capacity": 1.14,
                "fsd_max_fuel": 6.8,
                "fsd_booster_bonus": 10.5,
                "fsd_optimal_mass": 7528.04,
                "fsd_fuel_power": 2.5,
            }
            safe_r = 69.76
            gp = pm._build_galaxy_plotter_params("SysA", "SysB", safe_r, 6, tel, is_supercharged=False)
            self.assertEqual(gp["tank_size"], 128.0)
            self.assertEqual(gp["max_fuel_per_jump"], 6.8)
            self.assertEqual(gp["supercharge_multiplier"], 6)

            def _range_at_fuel(fuel_in_tank: float) -> float:
                mass = gp["base_mass"] + gp["internal_tank_size"] + fuel_in_tank
                return gp["range_boost"] + (gp["optimal_mass"] / mass) * (
                    (gp["max_fuel_per_jump"] / gp["fuel_multiplier"]) ** (1.0 / gp["fuel_power"])
                )

            r_full = _range_at_fuel(128.0)
            r_empty = _range_at_fuel(6.8)
            self.assertAlmostEqual(r_full, safe_r, places=2)
            self.assertLess(abs(r_empty - r_full), 0.25)

    def test_direct_galaxy_exact_and_rolling_expansion_with_laden_default(self):
        captured = []

        def _fake_http(method, url, data=None, timeout_sec=15.0):
            captured.append((method, url, dict(data) if isinstance(data, dict) else data))
            if url.endswith("/api/route"):
                dest = (data or {}).get("to")
                if dest == "ShortDest":
                    return 200, {
                        "status": "ok",
                        "result": {
                            "distance": 1200.0,
                            "system_jumps": [
                                {"system": "StartSys", "distance_jumped": 0.0, "distance_left": 1200.0, "neutron_star": False, "star_class": "G", "jumps": 0},
                                {"system": "MidN", "distance_jumped": 600.0, "distance_left": 600.0, "neutron_star": True, "star_class": "N", "jumps": 2},
                                {"system": "ShortDest", "distance_jumped": 600.0, "distance_left": 0.0, "neutron_star": False, "star_class": "K", "jumps": 2},
                            ],
                        },
                    }
                # Long 12,000 LY spine (3 segments of 4,000 LY each)
                return 200, {
                    "status": "ok",
                    "result": {
                        "distance": 12000.0,
                        "system_jumps": [
                            {"system": "StartSys", "distance_jumped": 0.0, "distance_left": 12000.0, "neutron_star": False, "star_class": "G", "jumps": 0},
                            {"system": "SpineAnchor1", "distance_jumped": 4000.0, "distance_left": 8000.0, "neutron_star": True, "star_class": "N", "jumps": 10},
                            {"system": "SpineAnchor2", "distance_jumped": 4000.0, "distance_left": 4000.0, "neutron_star": True, "star_class": "N", "jumps": 10},
                            {"system": "FarDest", "distance_jumped": 4000.0, "distance_left": 0.0, "neutron_star": False, "star_class": "K", "jumps": 10},
                        ],
                    },
                }
            if url.endswith("/api/generic/route"):
                src = (data or {}).get("source")
                dst = (data or {}).get("destination")
                if dst == "ShortDest":
                    return 200, {
                        "status": "ok",
                        "result": {
                            "jumps": [
                                {"name": "StartSys", "distance": 0.0, "distance_to_destination": 1200.0, "has_neutron": False, "is_scoopable": True, "must_refuel": False, "fuel_in_tank": 32.0, "fuel_used": 0.0},
                                {"name": "Neutron1", "distance": 65.0, "distance_to_destination": 1135.0, "has_neutron": True, "is_scoopable": False, "must_refuel": False, "fuel_in_tank": 26.0, "fuel_used": 6.0},
                                {"name": "FuelStop1", "distance": 415.0, "distance_to_destination": 720.0, "has_neutron": False, "is_scoopable": True, "must_refuel": True, "fuel_in_tank": 32.0, "fuel_used": 6.7},
                                {"name": "Neutron2", "distance": 70.0, "distance_to_destination": 650.0, "has_neutron": True, "is_scoopable": False, "must_refuel": False, "fuel_in_tank": 25.5, "fuel_used": 6.5},
                                {"name": "ShortDest", "distance": 650.0, "distance_to_destination": 0.0, "has_neutron": False, "is_scoopable": True, "must_refuel": False, "fuel_in_tank": 19.0, "fuel_used": 6.5},
                            ]
                        },
                    }
                if src == "StartSys" and dst == "SpineAnchor1":
                    return 200, {
                        "status": "ok",
                        "result": {
                            "jumps": [
                                {"name": "StartSys", "distance": 0.0, "distance_to_destination": 4000.0, "has_neutron": False, "is_scoopable": True, "must_refuel": False, "fuel_in_tank": 128.0},
                                {"name": "Win1_Hop1", "distance": 400.0, "distance_to_destination": 3600.0, "has_neutron": True, "is_scoopable": False, "must_refuel": False, "fuel_in_tank": 122.0},
                                {"name": "Win1_Hop2", "distance": 400.0, "distance_to_destination": 3200.0, "has_neutron": True, "is_scoopable": False, "must_refuel": False, "fuel_in_tank": 116.0},
                                {"name": "SpineAnchor1", "distance": 3200.0, "distance_to_destination": 0.0, "has_neutron": False, "is_scoopable": False, "must_refuel": False, "fuel_in_tank": 110.0},
                            ]
                        },
                    }
                if src == "SpineAnchor1" and dst == "SpineAnchor2":
                    return 200, {
                        "status": "ok",
                        "result": {
                            "jumps": [
                                {"name": "SpineAnchor1", "distance": 0.0, "distance_to_destination": 4000.0, "has_neutron": False, "is_scoopable": False, "must_refuel": False, "fuel_in_tank": 110.0},
                                {"name": "Win2_Hop1", "distance": 410.0, "distance_to_destination": 3590.0, "has_neutron": True, "is_scoopable": False, "must_refuel": False, "fuel_in_tank": 104.0},
                                {"name": "SpineAnchor2", "distance": 3590.0, "distance_to_destination": 0.0, "has_neutron": False, "is_scoopable": False, "must_refuel": False, "fuel_in_tank": 98.0},
                            ]
                        },
                    }
            return 404, {"error": "Not found"}

        with tempfile.TemporaryDirectory() as tmpdir:
            notified = []
            pm = ElitePlotterManager(
                state_path=os.path.join(tmpdir, "p.json"),
                clipboard_fn=lambda _: True,
                http_fn=_fake_http,
                poll_interval_sec=0.01,
                on_route_updated=lambda snap: notified.append(snap),
            )
            pm.sync_telemetry_from_state({
                "star_system": "StartSys",
                "ship_type": "explorer_nx",
                "max_jump_range": 75.58,
                "current_jump_range": 70.70,
                "laden_jump_range": 70.26,
                "unladen_mass": 1501.85,
                "cargo_capacity": 12,
                "fuel_capacity": 128.0,
                "fuel_reserve_capacity": 1.14,
                "fsd_max_fuel": 6.8,
                "fsd_booster_bonus": 10.5,
                "fsd_optimal_mass": 7528.04,
                "fsd_fuel_power": 2.5,
            })

            # 1. Short route -> galaxy_exact using laden - 0.5 = 69.76 LY
            short_res = pm.plot_neutron_route("ShortDest")
            self.assertTrue(short_res["success"])
            self.assertEqual(short_res["routing_mode"], "galaxy_exact")
            self.assertAlmostEqual(short_res["safe_jump_range"], 69.76, places=2)
            self.assertEqual(short_res["route"]["query_params"]["range"], 69.76)
            fuel_hop = short_res["route"]["hops"][2]
            self.assertTrue(fuel_hop["must_refuel"])
            self.assertEqual(fuel_hop["star_type"], "fuel")
            self.assertEqual(fuel_hop["fuel_in_tank"], 32.0)

            # 2. Long route -> galaxy_rolling with macro spine tail, then expand_neutron_window(sync=True)
            long_res = pm.plot_neutron_route("FarDest")
            self.assertTrue(long_res["success"])
            self.assertEqual(long_res["routing_mode"], "galaxy_rolling")
            hops = long_res["route"]["hops"]
            self.assertEqual([h["system"] for h in hops], ["StartSys", "Win1_Hop1", "Win1_Hop2", "SpineAnchor1", "SpineAnchor2", "FarDest"])
            # SpineAnchor1 must retain neutron=True even though /api/generic/route returned has_neutron=False on destination
            self.assertTrue(hops[3]["is_neutron"])
            self.assertFalse(hops[3]["is_macro_spine"])
            self.assertTrue(hops[4]["is_macro_spine"])

            exp_res = pm.expand_neutron_window(sync=True)
            self.assertTrue(exp_res["success"])
            # Expansion from SpineAnchor1 (a neutron star) must send is_supercharged=1
            exp_calls = [d for (_, u, d) in captured if u.endswith("/api/generic/route") and d.get("source") == "SpineAnchor1"]
            self.assertTrue(exp_calls)
            self.assertEqual(exp_calls[-1]["is_supercharged"], 1)
            snap_after = pm.get_snapshot()
            self.assertEqual(
                [h["system"] for h in snap_after["routes"]["neutron"]["hops"]],
                ["StartSys", "Win1_Hop1", "Win1_Hop2", "SpineAnchor1", "Win2_Hop1", "SpineAnchor2", "FarDest"],
            )
            self.assertEqual(len(notified), 1)

    def test_module_json_star_class_n_and_trigger_boost_grounding(self):
        mod_path = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(__file__))), "assets", "game_modules", "elite_dangerous", "module.json")
        with open(mod_path, "r", encoding="utf-8") as f:
            mod = json.load(f)
        start_rule = next(
            r for r in mod["telemetry"]["event_handlers"] if "StartJump" in (r.get("events") or [])
        )
        cases = start_rule["derived_rules"][0]["cases"]
        n_case = next(c for c in cases if "n" in (c.get("in") or []))
        self.assertIn("Neutron Star", n_case["value"])

        import core.game_triggers as gt_mod
        from unittest.mock import patch

        captured_prompts = []
        mgr = gt_mod.GameTriggerEngine(game_manager=None, engine=None)
        try:
            def _fake_dispatch(eng, prompt_txt, **kwargs):
                captured_prompts.append(prompt_txt)
                return True

            with patch.object(gt_mod, "_dispatch_engine_proactive_prompt", side_effect=_fake_dispatch):
                mgr.execute_trigger_rule(
                    "elite_dangerous",
                    {"id": "t_boost", "name": "Neutron Boost", "event": "JetConeBoost", "action_type": "speak", "speak_text": "FSD supercharged!"},
                    raw_event={"event": "JetConeBoost", "BoostValue": 6.0},
                    state_snapshot={},
                    is_test=True,
                )
                mgr.execute_trigger_rule(
                    "elite_dangerous",
                    {"id": "t_star", "name": "Next Star", "event": "StartJump", "action_type": "speak", "speak_text": "Jumping to {next_star_system}."},
                    raw_event={"event": "StartJump", "StarSystem": "Smojue XP-P d5-67", "StarClass": "N"},
                    state_snapshot={"next_star_system": "Smojue XP-P d5-67"},
                    is_test=True,
                )
            self.assertEqual(len(captured_prompts), 2)
            self.assertIn("6x (6-fold / +500% jump range)", captured_prompts[0])
            self.assertIn("Do NOT say 4x, 4-fold, or 300%", captured_prompts[0])
            self.assertIn("Neutron Star (NOT a carbon star)", captured_prompts[1])
        finally:
            mgr.stop()

        # Active Neutron Superhighway route overrides non-scoopable warning on N-class stars
        # and announces scheduled must_refuel pit stops.
        class _DummyPlotter:
            def get_snapshot(self):
                return {
                    "active_route_type": "neutron",
                    "routes": {
                        "neutron": {
                            "destination_system": "Stuemeae FG-Y d7561",
                            "remaining_ly": 12450.4,
                            "hops": [
                                {"system": "Smojue XP-P d5-67", "status": "current", "is_neutron": True, "must_refuel": False},
                                {"system": "Smojue XJ-H b10-3", "status": "pending", "is_neutron": False, "must_refuel": True},
                            ],
                        }
                    },
                }

        class _DummyGameMgr:
            ed_plotter = _DummyPlotter()

        neutron_prompts = []
        mgr_neutron = gt_mod.GameTriggerEngine(game_manager=_DummyGameMgr(), engine=None)
        try:
            with patch.object(
                gt_mod,
                "_dispatch_engine_proactive_prompt",
                side_effect=lambda eng, p, **kw: neutron_prompts.append(p) or True,
            ):
                mgr_neutron.execute_trigger_rule(
                    "elite_dangerous",
                    {
                        "id": "auto_scoopable_star_callout",
                        "name": "Scoopable Star Check",
                        "event": "StartJump",
                        "action_type": "speak",
                        "speak_text": "Frame Shift Drive charging for {next_star_system} — Class {next_star_class} star ({next_star_scoopable}).",
                    },
                    raw_event={"event": "StartJump", "StarSystem": "Smojue XP-P d5-67", "StarClass": "N"},
                    state_snapshot={"next_star_system": "Smojue XP-P d5-67", "fuel_pct": 82.0, "has_mkii_fsd": True, "ship_type": "explorer_nx"},
                    is_test=True,
                )
                mgr_neutron.execute_trigger_rule(
                    "elite_dangerous",
                    {
                        "id": "auto_scoopable_star_callout",
                        "name": "Scoopable Star Check",
                        "event": "StartJump",
                        "action_type": "speak",
                        "speak_text": "Frame Shift Drive charging for {next_star_system} — Class {next_star_class} star ({next_star_scoopable}).",
                    },
                    raw_event={"event": "StartJump", "StarSystem": "Smojue XJ-H b10-3", "StarClass": "K"},
                    state_snapshot={"next_star_system": "Smojue XJ-H b10-3", "fuel_pct": 28.0, "has_mkii_fsd": True, "ship_type": "explorer_nx"},
                    is_test=True,
                )
                # Standard drive (no Mk II) -> grounds 4x (4-fold / +300%)
                mgr_neutron.execute_trigger_rule(
                    "elite_dangerous",
                    {
                        "id": "auto_scoopable_star_callout",
                        "name": "Scoopable Star Check",
                        "event": "StartJump",
                        "action_type": "speak",
                        "speak_text": "Frame Shift Drive charging for {next_star_system}.",
                    },
                    raw_event={"event": "StartJump", "StarSystem": "Jackson's Lighthouse", "StarClass": "N"},
                    state_snapshot={"next_star_system": "Jackson's Lighthouse", "fuel_pct": 90.0, "has_mkii_fsd": False, "ship_type": "Anaconda"},
                    is_test=True,
                )
            self.assertEqual(len(neutron_prompts), 3)
            self.assertIn("Do NOT warn that the star is non-scoopable", neutron_prompts[0])
            self.assertIn("Neutron Star (NOT a carbon star)", neutron_prompts[0])
            self.assertIn("6x (6-fold / +500%)", neutron_prompts[0])
            self.assertIn("Do NOT say 4x, 4-fold, or 300%", neutron_prompts[0])
            self.assertIn("Stuemeae FG-Y d7561", neutron_prompts[0])
            self.assertIn("planned fuel-scoop pit stop", neutron_prompts[1])
            self.assertIn("4x (4-fold / +300%)", neutron_prompts[2])
        finally:
            mgr_neutron.stop()

        comp_path = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(__file__))), "assets", "game_modules", "elite_dangerous", "companion.html")
        with open(comp_path, "r", encoding="utf-8") as cf:
            comp_html = cf.read()
        for marker in ("phoneCompletedHopsDetails", "phoneCompletedHopsList", "routeUpcomingHeader"):
            self.assertIn(marker, comp_html)

    def test_live_fuel_monitor_auto_inserts_on_course_refuel_stop(self):
        import threading

        def _fake_http(method, url, data=None, timeout_sec=15.0):
            if url.endswith("/api/route"):
                return 200, {
                    "status": "ok",
                    "result": {
                        "distance": 1200.0,
                        "system_jumps": [
                            {"system": "StartSys", "distance_jumped": 0.0, "distance_left": 1200.0, "neutron_star": False, "star_class": "G", "jumps": 0},
                            {"system": "NeutronA", "distance_jumped": 400.0, "distance_left": 800.0, "neutron_star": True, "star_class": "N", "jumps": 1},
                            {"system": "NeutronB", "distance_jumped": 400.0, "distance_left": 400.0, "neutron_star": True, "star_class": "N", "jumps": 1},
                            {"system": "DestSys", "distance_jumped": 400.0, "distance_left": 0.0, "neutron_star": False, "star_class": "K", "jumps": 1},
                        ],
                    },
                }
            if url.endswith("/api/bodies/search"):
                # Current StarPos = [0, 0, 0]; safe_rng = 69.76, max_boosted = 418.56
                return 200, {
                    "results": [
                        # Too far from current StarPos (> 418.56 LY) -> must be skipped
                        {
                            "system_name": "TooFarFuelStar",
                            "distance": 10.0,
                            "subtype": "G (White-Yellow) Star",
                            "system_x": 450.0,
                            "system_y": 0.0,
                            "system_z": 0.0,
                        },
                        # Reachable from current StarPos (395.0 LY <= 418.56) and 22.4 LY from NeutronB (<= 69.76)
                        {
                            "system_name": "OnCourseRefuel K1",
                            "distance": 22.4,
                            "subtype": "K (Yellow-Orange) Star",
                            "system_x": 395.0,
                            "system_y": 0.0,
                            "system_z": 0.0,
                        },
                    ]
                }
            return 404, {"error": "Not found"}

        with tempfile.TemporaryDirectory() as tmpdir:
            copied = []
            route_updates = []
            refuel_events = []
            done_ev = threading.Event()

            def _on_refuel(info):
                refuel_events.append(info)
                done_ev.set()

            pm = ElitePlotterManager(
                state_path=os.path.join(tmpdir, "p.json"),
                clipboard_fn=lambda s: copied.append(s) or True,
                http_fn=_fake_http,
                poll_interval_sec=0.01,
                on_route_updated=lambda snap: route_updates.append(snap),
            )
            pm.set_refuel_injected_callback(_on_refuel)
            pm.sync_telemetry_from_state({
                "star_system": "StartSys",
                "star_pos": [-400.0, 0.0, 0.0],
                "ship_type": "explorer_nx",
                "max_jump_range": 75.58,
                "laden_jump_range": 70.26,
                "unladen_mass": 1501.85,
                "cargo_capacity": 12,
                "fuel_capacity": 128.0,
                "fuel_reserve_capacity": 1.14,
                "fsd_max_fuel": 6.8,
                "has_mkii_fsd": True,
            })
            res = pm.plot_neutron_route("DestSys")
            self.assertTrue(res["success"])

            # Simulate arriving at NeutronA with 30.0t fuel (23.4% <= 28%)
            pm.handle_journal_event(
                "FSDJump",
                {
                    "event": "FSDJump",
                    "StarSystem": "NeutronA",
                    "StarPos": [0.0, 0.0, 0.0],
                    "FuelLevel": 30.0,
                },
            )
            self.assertTrue(done_ev.wait(timeout=3.0), "Timed out waiting for live refuel splice")

            snap = pm.get_snapshot()
            n_route = snap["routes"]["neutron"]
            self.assertTrue(n_route.get("auto_refuel_active"))
            self.assertEqual(snap["active_next_hop"]["system"], "OnCourseRefuel K1")
            self.assertTrue(snap["active_next_hop"]["must_refuel"])
            self.assertTrue(snap["active_next_hop"]["auto_refuel_inserted"])
            self.assertEqual(snap["active_next_hop"]["distance_ly"], 395.0)
            self.assertEqual(copied[-1], "OnCourseRefuel K1")
            self.assertEqual(len(route_updates), 1)
            self.assertEqual(refuel_events[0]["star_class"], "K")

            # Verify NeutronB leg updated to distance_to_next (22.4 LY)
            hops = n_route["hops"]
            self.assertEqual([h["system"] for h in hops], ["StartSys", "NeutronA", "OnCourseRefuel K1", "NeutronB", "DestSys"])
            self.assertEqual(hops[3]["distance_ly"], 22.4)

            # Duplicate inject while auto_refuel_active=True must be skipped
            dup = pm.inject_live_refuel_stop(sync=True)
            self.assertFalse(dup["success"])

            # FuelScoop >= 50% clears auto_refuel_active
            pm.handle_journal_event("FuelScoop", {"event": "FuelScoop", "Scooped": 50.0, "Total": 80.0})
            self.assertFalse(pm.get_snapshot()["routes"]["neutron"].get("auto_refuel_active"))

    def test_neutron_highway_callout_cadence_and_length_variety(self):
        import re
        import core.game_triggers as gt_mod
        from unittest.mock import patch

        route_state = {"active": True}

        class _DummyPlotter:
            def get_snapshot(self):
                if not route_state["active"]:
                    return {"active_route_type": None, "routes": {}}
                return {
                    "active_route_type": "neutron",
                    "routes": {
                        "neutron": {
                            "start_system": "StartA",
                            "destination_system": "Stuemeae FG-Y d7561",
                            "remaining_ly": 12450.4,
                            "hops": [
                                {"system": "Smojue XP-P d5-67", "status": "current", "is_neutron": True, "must_refuel": False},
                                {"system": "Smojue XJ-H b10-3", "status": "pending", "is_neutron": False, "must_refuel": True},
                            ],
                        }
                    },
                }

        class _DummyGameMgr:
            ed_plotter = _DummyPlotter()

        preempt_calls = []

        class _DummyTTS:
            def preempt_ambient(self, reason):
                preempt_calls.append(reason)

        class _DummyEngine:
            tts_manager = _DummyTTS()

        t = [100.0]
        dispatched = []
        mgr = gt_mod.GameTriggerEngine(game_manager=_DummyGameMgr(), engine=_DummyEngine(), clock=lambda: t[0])

        boost_rule = {
            "id": "auto_neutron_boost_callout",
            "name": "Neutron Supercharge Confirmation",
            "event": "JetConeBoost",
            "action_type": "speak",
            "speak_text": "FSD supercharged — jump range boosted, pull clear of the jet cone!",
        }
        startjump_rule = {
            "id": "auto_scoopable_star_callout",
            "name": "Scoopable Star Check",
            "event": "StartJump",
            "action_type": "speak",
            "speak_text": "Frame Shift Drive charging for {next_star_system}.",
        }

        try:
            with patch.object(
                gt_mod,
                "_dispatch_engine_proactive_prompt",
                side_effect=lambda eng, p, **kw: dispatched.append(p) or True,
            ):
                # 1st routine StartJump fires immediately
                r1 = mgr.execute_trigger_rule(
                    "elite_dangerous",
                    startjump_rule,
                    raw_event={"event": "StartJump", "StarSystem": "Smojue XP-P d5-67", "StarClass": "N"},
                    state_snapshot={"next_star_system": "Smojue XP-P d5-67", "fuel_pct": 82.0, "has_mkii_fsd": True, "ship_type": "explorer_nx"},
                    is_test=False,
                )
                self.assertEqual(r1["status"], "executed")
                self.assertEqual(len(dispatched), 1)
                self.assertEqual(len(preempt_calls), 1)
                self.assertIn("LENGTH:", dispatched[0])
                self.assertIn("do NOT force it into every line", dispatched[0])

                # 35s later: routine JetConeBoost throttled and must NOT preempt ambient TTS
                t[0] = 135.0
                r2 = mgr.execute_trigger_rule(
                    "elite_dangerous",
                    boost_rule,
                    raw_event={"event": "JetConeBoost", "BoostValue": 6.0},
                    state_snapshot={"has_mkii_fsd": True, "ship_type": "explorer_nx"},
                    is_test=False,
                )
                self.assertEqual(r2["status"], "throttled_highway_cadence")
                self.assertEqual(len(dispatched), 1)
                self.assertEqual(len(preempt_calls), 1)

                # 50s later: routine StartJump also throttled
                t[0] = 150.0
                r3 = mgr.execute_trigger_rule(
                    "elite_dangerous",
                    startjump_rule,
                    raw_event={"event": "StartJump", "StarSystem": "Smojue XP-P d5-67", "StarClass": "N"},
                    state_snapshot={"next_star_system": "Smojue XP-P d5-67", "fuel_pct": 80.0, "has_mkii_fsd": True},
                    is_test=False,
                )
                self.assertEqual(r3["status"], "throttled_highway_cadence")
                self.assertEqual(len(dispatched), 1)

                # During quiet window: planned refuel stop STILL fires immediately
                t[0] = 160.0
                r_refuel = mgr.execute_trigger_rule(
                    "elite_dangerous",
                    startjump_rule,
                    raw_event={"event": "StartJump", "StarSystem": "Smojue XJ-H b10-3", "StarClass": "K"},
                    state_snapshot={"next_star_system": "Smojue XJ-H b10-3", "fuel_pct": 28.0, "has_mkii_fsd": True},
                    is_test=False,
                )
                self.assertEqual(r_refuel["status"], "executed")
                self.assertEqual(len(dispatched), 2)
                self.assertIn("planned fuel-scoop pit stop", dispatched[-1])

                # During quiet window: low-fuel (<25%) neutron jump STILL fires immediately
                t[0] = 170.0
                r_lowfuel = mgr.execute_trigger_rule(
                    "elite_dangerous",
                    startjump_rule,
                    raw_event={"event": "StartJump", "StarSystem": "Smojue XP-P d5-67", "StarClass": "N"},
                    state_snapshot={"next_star_system": "Smojue XP-P d5-67", "fuel_pct": 18.0, "has_mkii_fsd": True},
                    is_test=False,
                )
                self.assertEqual(r_lowfuel["status"], "executed")
                self.assertEqual(len(dispatched), 3)
                self.assertIn("briefly flagging low fuel", dispatched[-1])

                # Advance past max quiet window (100 + 210 = 310 < 320): next JetConeBoost fires
                t[0] = 320.0
                r4 = mgr.execute_trigger_rule(
                    "elite_dangerous",
                    boost_rule,
                    raw_event={"event": "JetConeBoost", "BoostValue": 6.0},
                    state_snapshot={"has_mkii_fsd": True, "ship_type": "explorer_nx"},
                    is_test=False,
                )
                self.assertEqual(r4["status"], "executed")

                def _bucket(prompt):
                    m = re.search(r"LENGTH:\s*(ULTRA-SHORT|SHORT|LONGER)", prompt)
                    return m.group(1) if m else None

                buckets = [_bucket(dispatched[0]), _bucket(dispatched[-1])]
                self.assertIsNotNone(buckets[0])
                self.assertIsNotNone(buckets[1])
                self.assertNotEqual(buckets[0], buckets[1])

                # Advance through 6 more quiet windows and verify length variety & no back-to-back repeats
                for step in range(6):
                    t[0] += 220.0
                    rule = startjump_rule if step % 2 == 0 else boost_rule
                    raw = (
                        {"event": "StartJump", "StarSystem": "Smojue XP-P d5-67", "StarClass": "N"}
                        if step % 2 == 0
                        else {"event": "JetConeBoost", "BoostValue": 6.0}
                    )
                    res = mgr.execute_trigger_rule(
                        "elite_dangerous",
                        rule,
                        raw_event=raw,
                        state_snapshot={"next_star_system": "Smojue XP-P d5-67", "fuel_pct": 85.0, "has_mkii_fsd": True},
                        is_test=False,
                    )
                    self.assertEqual(res["status"], "executed")
                    b = _bucket(dispatched[-1])
                    self.assertIsNotNone(b)
                    buckets.append(b)

                self.assertGreaterEqual(len(set(buckets)), 2)
                for prev_b, next_b in zip(buckets, buckets[1:]):
                    self.assertNotEqual(prev_b, next_b)

                # Without an active neutron route, consecutive JetConeBoost events with is_test=False are NOT throttled
                route_state["active"] = False
                t[0] += 5.0
                ra = mgr.execute_trigger_rule(
                    "elite_dangerous",
                    boost_rule,
                    raw_event={"event": "JetConeBoost", "BoostValue": 6.0},
                    state_snapshot={"has_mkii_fsd": True},
                    is_test=False,
                )
                t[0] += 5.0
                rb = mgr.execute_trigger_rule(
                    "elite_dangerous",
                    boost_rule,
                    raw_event={"event": "JetConeBoost", "BoostValue": 6.0},
                    state_snapshot={"has_mkii_fsd": True},
                    is_test=False,
                )
                self.assertEqual(ra["status"], "executed")
                self.assertEqual(rb["status"], "executed")
        finally:
            mgr.stop()

    def test_galaxy_map_pan_delays_and_fuel_warning_suppression(self):
        import core.game_triggers as gt_mod
        from unittest.mock import patch

        # 1. Verify module.json Galaxy Map search & camera-pan settle delays
        mod_path = os.path.join(
            os.path.dirname(os.path.dirname(os.path.dirname(__file__))),
            "assets", "game_modules", "elite_dangerous", "module.json",
        )
        with open(mod_path, "r", encoding="utf-8") as fh:
            mod = json.load(fh)
        sr = mod["map_controls"]["search_routing"]
        self.assertGreaterEqual(float(sr["select_result_wait_sec"]), 0.7)
        steps_by_bind = {
            tuple(step.get("bind_actions") or []): step
            for step in (sr.get("post_input_keys") or [])
        }
        ui_select_step = next(v for k, v in steps_by_bind.items() if "UI_Select" in k)
        cam_yaw_step = next(v for k, v in steps_by_bind.items() if "CamYawLeft" in k)
        self.assertGreaterEqual(int(ui_select_step["delay_ms"]), 2000)
        self.assertGreaterEqual(int(cam_yaw_step["delay_ms"]), 400)

        # 2. Verify _is_ed_kgbfoam_star classification
        for sc in ("K", "G", "B", "F", "O", "A", "M", "G2 V", "K (Yellow-Orange) Star"):
            self.assertTrue(gt_mod._is_ed_kgbfoam_star(sc), f"Expected scoopable for {sc!r}")
        for sc in ("N", "MS", "CN", "DA", "L", "T", "Y", "TTS", "H", ""):
            self.assertFalse(gt_mod._is_ed_kgbfoam_star(sc), f"Expected NOT scoopable for {sc!r}")

        # 3. Verify FuelLevel suppression rules in GameTriggerEngine
        route_holder = {"active": False, "auto_refuel": False}

        class _DummyPlotter:
            def get_snapshot(self):
                if not route_holder["active"]:
                    return {"active_route_type": None, "routes": {}}
                return {
                    "active_route_type": "neutron",
                    "routes": {
                        "neutron": {
                            "start_system": "StartSys",
                            "destination_system": "DestSys",
                            "auto_refuel_active": route_holder["auto_refuel"],
                            "hops": [
                                {"system": "RefuelK1", "status": "current", "is_neutron": False, "must_refuel": True, "star_class": "K"},
                                {"system": "NeutronNext", "status": "pending", "is_neutron": True, "must_refuel": False, "star_class": "N"},
                            ],
                        }
                    },
                }

        class _DummyGameMgr:
            ed_plotter = _DummyPlotter()
            active_telemetry_adapter = None

        preempt_calls = []

        class _DummyTTS:
            def preempt_ambient(self, reason):
                preempt_calls.append(reason)

        class _DummyEngine:
            tts_manager = _DummyTTS()

        t = [1000.0]
        dispatched = []
        mgr = gt_mod.GameTriggerEngine(game_manager=_DummyGameMgr(), engine=_DummyEngine(), clock=lambda: t[0])

        low_rule = {
            "id": "auto_fuel_low_25",
            "name": "Low Fuel Warning (<25%)",
            "event": "FuelLevel",
            "action_type": "speak",
            "speak_text": "Heads up — main fuel tank is below 25% ({fuel_pct}% remaining).",
        }
        crit_rule = {
            "id": "auto_fuel_critical_10",
            "name": "Critical Fuel Warning (<10%)",
            "event": "FuelLevel",
            "action_type": "speak",
            "speak_text": "Critical fuel warning — below 10% ({fuel_pct}% remaining)!",
        }
        startjump_rule = {
            "id": "auto_scoopable_star_callout",
            "name": "Scoopable Star Check",
            "event": "StartJump",
            "action_type": "speak",
            "speak_text": "Jumping to {next_star_system}.",
        }

        try:
            with patch.object(
                gt_mod,
                "_dispatch_engine_proactive_prompt",
                side_effect=lambda eng, p, **kw: dispatched.append(p) or True,
            ):
                # Class G system with fuel scoop -> routine <25% warning suppressed, no ambient preempt
                r_g = mgr.execute_trigger_rule(
                    "elite_dangerous",
                    low_rule,
                    raw_event={"event": "FuelLevel", "fuel_pct": 22.5},
                    state_snapshot={
                        "star_system": "Class G Pitstop",
                        "next_star_system": "Class G Pitstop",
                        "next_star_class": "G",
                        "fuel_pct": 22.5,
                        "has_fuel_scoop": True,
                        "scooping_fuel": False,
                    },
                    is_test=False,
                )
                self.assertEqual(r_g["status"], "suppressed_scoopable_system")
                self.assertEqual(len(dispatched), 0)
                self.assertEqual(len(preempt_calls), 0)

                # Same Class G system WITHOUT fuel scoop -> fires
                r_no_scoop = mgr.execute_trigger_rule(
                    "elite_dangerous",
                    low_rule,
                    raw_event={"event": "FuelLevel", "fuel_pct": 22.5},
                    state_snapshot={
                        "star_system": "Class G Pitstop",
                        "next_star_system": "Class G Pitstop",
                        "next_star_class": "G",
                        "fuel_pct": 22.5,
                        "has_fuel_scoop": False,
                        "scooping_fuel": False,
                    },
                    is_test=False,
                )
                self.assertEqual(r_no_scoop["status"], "executed")
                self.assertEqual(len(dispatched), 1)

                # Reset clock past suppress window, fire scheduled refuel StartJump, then verify FuelLevel in Class N is suppressed within 180s
                t[0] = 2000.0
                route_holder["active"] = True
                route_holder["auto_refuel"] = False
                r_sj = mgr.execute_trigger_rule(
                    "elite_dangerous",
                    startjump_rule,
                    raw_event={"event": "StartJump", "StarSystem": "RefuelK1", "StarClass": "K"},
                    state_snapshot={"next_star_system": "RefuelK1", "fuel_pct": 27.0, "has_fuel_scoop": True},
                    is_test=False,
                )
                self.assertEqual(r_sj["status"], "executed")

                t[0] = 2050.0
                r_recent = mgr.execute_trigger_rule(
                    "elite_dangerous",
                    low_rule,
                    raw_event={"event": "FuelLevel", "fuel_pct": 22.5},
                    state_snapshot={
                        "star_system": "NonScoopableSys",
                        "next_star_system": "NonScoopableSys",
                        "next_star_class": "N",
                        "fuel_pct": 22.5,
                        "has_fuel_scoop": True,
                    },
                    is_test=False,
                )
                self.assertEqual(r_recent["status"], "suppressed_recent_refuel_callout")

                # Even past 180s, active auto_refuel_active=True suppresses routine <25% warning
                t[0] = 2300.0
                route_holder["auto_refuel"] = True
                r_autostop = mgr.execute_trigger_rule(
                    "elite_dangerous",
                    low_rule,
                    raw_event={"event": "FuelLevel", "fuel_pct": 22.5},
                    state_snapshot={
                        "star_system": "NonScoopableSys",
                        "next_star_system": "NonScoopableSys",
                        "next_star_class": "N",
                        "fuel_pct": 22.5,
                        "has_fuel_scoop": True,
                    },
                    is_test=False,
                )
                self.assertEqual(r_autostop["status"], "suppressed_recent_refuel_callout")

                # Arriving in Class L Brown Dwarf with no recent refuel notice & no active auto-refuel -> fires
                route_holder["active"] = False
                route_holder["auto_refuel"] = False
                r_brown = mgr.execute_trigger_rule(
                    "elite_dangerous",
                    low_rule,
                    raw_event={"event": "FuelLevel", "fuel_pct": 22.5},
                    state_snapshot={
                        "star_system": "BrownDwarfSys",
                        "next_star_system": "BrownDwarfSys",
                        "next_star_class": "L",
                        "fuel_pct": 22.5,
                        "has_fuel_scoop": True,
                    },
                    is_test=False,
                )
                self.assertEqual(r_brown["status"], "executed")

                # Critical <10% fuel in Class G when NOT scooping -> STILL fires
                t[0] = 2310.0
                r_crit = mgr.execute_trigger_rule(
                    "elite_dangerous",
                    crit_rule,
                    raw_event={"event": "FuelLevel", "fuel_pct": 8.5},
                    state_snapshot={
                        "star_system": "Class G Pitstop",
                        "next_star_system": "Class G Pitstop",
                        "next_star_class": "G",
                        "fuel_pct": 8.5,
                        "has_fuel_scoop": True,
                        "scooping_fuel": False,
                    },
                    is_test=False,
                )
                self.assertEqual(r_crit["status"], "executed")

                # Critical <10% fuel while actively scooping -> suppressed
                r_scooping = mgr.execute_trigger_rule(
                    "elite_dangerous",
                    crit_rule,
                    raw_event={"event": "FuelLevel", "fuel_pct": 8.5},
                    state_snapshot={
                        "star_system": "Class G Pitstop",
                        "next_star_system": "Class G Pitstop",
                        "next_star_class": "G",
                        "fuel_pct": 8.5,
                        "has_fuel_scoop": True,
                        "scooping_fuel": True,
                    },
                    is_test=False,
                )
                self.assertEqual(r_scooping["status"], "suppressed_already_scooping")

                # Manual is_test=True always executes even while scooping in Class G
                r_test = mgr.execute_trigger_rule(
                    "elite_dangerous",
                    low_rule,
                    raw_event={"event": "FuelLevel", "fuel_pct": 22.5},
                    state_snapshot={
                        "star_system": "Class G Pitstop",
                        "next_star_class": "G",
                        "fuel_pct": 22.5,
                        "has_fuel_scoop": True,
                        "scooping_fuel": True,
                    },
                    is_test=True,
                )
                self.assertEqual(r_test["status"], "executed")
        finally:
            mgr.stop()

    def test_undiscovered_system_first_discovery_when_then_trigger(self):
        import core.game_triggers as gt_mod
        from core.game_extensions import load_bundled_extension, load_bundled_submodule
        from unittest.mock import patch

        ext_mod = load_bundled_submodule("elite_dangerous", "extension")
        is_undisc = ext_mod.is_undiscovered_primary_star_scan

        # 1. module.json exposes UndiscoveredSystemDetected + auto_undiscovered_system_callout
        mod_path = os.path.join(
            os.path.dirname(os.path.dirname(os.path.dirname(__file__))),
            "assets", "game_modules", "elite_dangerous", "module.json",
        )
        with open(mod_path, "r", encoding="utf-8") as fh:
            mod = json.load(fh)
        ev_def = next(
            (e for e in (mod.get("trigger_events") or []) if e.get("event") == "UndiscoveredSystemDetected"),
            None,
        )
        self.assertIsNotNone(ev_def)
        self.assertEqual(ev_def["category"], "Exploration & Exobiology")

        tr_def = next(
            (t for t in (mod.get("default_triggers") or []) if t.get("id") == "auto_undiscovered_system_callout"),
            None,
        )
        self.assertIsNotNone(tr_def)
        self.assertEqual(tr_def["event"], "UndiscoveredSystemDetected")
        self.assertEqual(tr_def["action_type"], "speak")
        self.assertIs(tr_def["enabled"], False)

        # 2. Classifier accurately filters single/binary primary star vs planets, discovered stars, nav beacons, distant secondaries
        self.assertTrue(
            is_undisc(
                {
                    "event": "Scan",
                    "ScanType": "AutoScan",
                    "BodyName": "Dryi Auscs AB-C d1-42",
                    "BodyID": 0,
                    "StarType": "G",
                    "DistanceFromArrivalLS": 0.0,
                    "WasDiscovered": False,
                }
            )
        )
        self.assertTrue(
            is_undisc(
                {
                    "event": "Scan",
                    "ScanType": "AutoScan",
                    "BodyName": "Binary Sector A",
                    "BodyID": 1,
                    "StarType": "K",
                    "DistanceFromArrivalLS": 0.0,
                    "WasDiscovered": False,
                },
                arrival_body="Binary Sector A",
                arrival_body_id=1,
            )
        )
        self.assertFalse(
            is_undisc(
                {
                    "event": "Scan",
                    "ScanType": "AutoScan",
                    "BodyName": "Stuemeae IM-W c1-3758",
                    "BodyID": 0,
                    "StarType": "K",
                    "DistanceFromArrivalLS": 0.0,
                    "WasDiscovered": True,
                }
            )
        )
        self.assertFalse(
            is_undisc(
                {
                    "event": "Scan",
                    "ScanType": "AutoScan",
                    "BodyName": "No Flag Star",
                    "BodyID": 0,
                    "StarType": "M",
                    "DistanceFromArrivalLS": 0.0,
                }
            )
        )
        self.assertFalse(
            is_undisc(
                {
                    "event": "Scan",
                    "ScanType": "Detailed",
                    "BodyName": "Dryi Auscs AB-C d1-42 1",
                    "BodyID": 5,
                    "PlanetClass": "High metal content body",
                    "DistanceFromArrivalLS": 420.0,
                    "WasDiscovered": False,
                }
            )
        )
        self.assertFalse(
            is_undisc(
                {
                    "event": "Scan",
                    "ScanType": "Detailed",
                    "BodyName": "Binary Sector B",
                    "BodyID": 2,
                    "StarType": "M",
                    "DistanceFromArrivalLS": 12500.0,
                    "WasDiscovered": False,
                },
                arrival_body="Binary Sector A",
                arrival_body_id=1,
            )
        )
        self.assertFalse(
            is_undisc(
                {
                    "event": "Scan",
                    "ScanType": "NavBeaconDetail",
                    "BodyName": "Sol",
                    "BodyID": 0,
                    "StarType": "G",
                    "DistanceFromArrivalLS": 0.0,
                    "WasDiscovered": False,
                }
            )
        )

        # 3. End-to-end extension emission & GameTriggerEngine speak callout formatting
        ext = load_bundled_extension("elite_dangerous")
        orig_gm = ext.game_manager
        orig_plotter = ext.plotter
        orig_ji = ext.journal_indexer
        emitted = []
        ext.plotter = None
        ext.journal_indexer = None
        ext.game_manager = type(
            "_DummyGM",
            (),
            {
                "get_profile": staticmethod(lambda gid: {"display_name": "Elite Dangerous", "module_id": "elite_dangerous"}),
                "on_telemetry_event": staticmethod(lambda gid, ev_name, raw_ev, st: emitted.append((gid, ev_name, raw_ev, st))),
            },
        )()
        try:
            # Undiscovered primary star -> emits UndiscoveredSystemDetected once
            ext.on_telemetry_event(
                "elite_dangerous_64",
                "FSDJump",
                {
                    "event": "FSDJump",
                    "StarSystem": "Dryi Auscs AB-C d1-42",
                    "SystemAddress": 999888777,
                    "Body": "Dryi Auscs AB-C d1-42 A",
                    "BodyID": 1,
                    "BodyType": "Star",
                },
                {"star_system": "Dryi Auscs AB-C d1-42"},
            )
            ext.on_telemetry_event(
                "elite_dangerous_64",
                "Scan",
                {
                    "event": "Scan",
                    "ScanType": "AutoScan",
                    "StarSystem": "Dryi Auscs AB-C d1-42",
                    "SystemAddress": 999888777,
                    "BodyName": "Dryi Auscs AB-C d1-42 A",
                    "BodyID": 1,
                    "StarType": "F",
                    "DistanceFromArrivalLS": 0.0,
                    "WasDiscovered": False,
                },
                {"star_system": "Dryi Auscs AB-C d1-42"},
            )
            # Repeat scan for same system does NOT double-emit
            ext.on_telemetry_event(
                "elite_dangerous_64",
                "Scan",
                {
                    "event": "Scan",
                    "ScanType": "Detailed",
                    "StarSystem": "Dryi Auscs AB-C d1-42",
                    "SystemAddress": 999888777,
                    "BodyName": "Dryi Auscs AB-C d1-42 A",
                    "BodyID": 1,
                    "StarType": "F",
                    "DistanceFromArrivalLS": 0.0,
                    "WasDiscovered": False,
                },
                {"star_system": "Dryi Auscs AB-C d1-42"},
            )
            # Discovered system star + undiscovered planet do NOT emit
            ext.on_telemetry_event(
                "elite_dangerous_64",
                "FSDJump",
                {
                    "event": "FSDJump",
                    "StarSystem": "Known Sys",
                    "SystemAddress": 111222333,
                    "Body": "Known Sys",
                    "BodyID": 0,
                    "BodyType": "Star",
                },
                {"star_system": "Known Sys"},
            )
            ext.on_telemetry_event(
                "elite_dangerous_64",
                "Scan",
                {
                    "event": "Scan",
                    "ScanType": "AutoScan",
                    "StarSystem": "Known Sys",
                    "SystemAddress": 111222333,
                    "BodyName": "Known Sys",
                    "BodyID": 0,
                    "StarType": "K",
                    "DistanceFromArrivalLS": 0.0,
                    "WasDiscovered": True,
                },
                {"star_system": "Known Sys"},
            )
            ext.on_telemetry_event(
                "elite_dangerous_64",
                "Scan",
                {
                    "event": "Scan",
                    "ScanType": "Detailed",
                    "StarSystem": "Known Sys",
                    "SystemAddress": 111222333,
                    "BodyName": "Known Sys 1",
                    "BodyID": 4,
                    "PlanetClass": "Icy body",
                    "DistanceFromArrivalLS": 900.0,
                    "WasDiscovered": False,
                },
                {"star_system": "Known Sys"},
            )

            self.assertEqual(len(emitted), 1)
            _, ev_name, synth_ev, _ = emitted[0]
            self.assertEqual(ev_name, "UndiscoveredSystemDetected")
            self.assertEqual(synth_ev["star_system"], "Dryi Auscs AB-C d1-42")
            self.assertIs(synth_ev["WasDiscovered"], False)

            dispatched = []
            mgr = gt_mod.GameTriggerEngine(game_manager=None, engine=None)
            try:
                with patch.object(
                    gt_mod,
                    "_dispatch_engine_proactive_prompt",
                    side_effect=lambda eng, p, **kw: dispatched.append(p) or True,
                ):
                    res = mgr.execute_trigger_rule(
                        "elite_dangerous_64",
                        tr_def,
                        raw_event=synth_ev,
                        state_snapshot={"star_system": "Dryi Auscs AB-C d1-42"},
                        is_test=False,
                    )
                self.assertEqual(res["status"], "executed")
                self.assertEqual(len(dispatched), 1)
                self.assertIn("Dryi Auscs AB-C d1-42", dispatched[0])
                self.assertIn("First discovery!", dispatched[0])
            finally:
                mgr.stop()
        finally:
            ext.game_manager = orig_gm
            ext.plotter = orig_plotter
            ext.journal_indexer = orig_ji

    def test_copilot_prompt_enforces_neutron_highway_over_20k_ly(self):
        from core.game_extensions import load_bundled_extension

        ext = load_bundled_extension("elite_dangerous")
        self.assertIsNotNone(ext)

        addendum = ext.get_system_prompt_hint("elite_dangerous_64", {"module_id": "elite_dangerous"})
        self.assertIn("20,000 LY", addendum)
        self.assertIn("plot_neutron_route", addendum)
        self.assertIn("search_and_route_destination", addendum)

        class _CaptureDispatcher:
            def __init__(self):
                self.tools = {}

            def register(self, name, description="", parameters=None):
                def _dec(fn):
                    self.tools[name] = {"name": name, "description": description, "parameters": parameters, "fn": fn}
                    return fn
                return _dec

        cap = _CaptureDispatcher()
        registered = ext.register_tools(cap, game_manager=None, engine=None)
        self.assertIn("plot_neutron_route", registered)
        desc = cap.tools["plot_neutron_route"]["description"]
        self.assertIn("20,000 LY", desc)

    def test_system_intel_bio_predictions_and_direct_prompt_rule(self):
        from core.game_extensions import load_bundled_extension

        si_mod = load_bundled_submodule("elite_dangerous", "system_intel")
        annotate_body_bio_value = si_mod.annotate_body_bio_value
        build_system_bio_summary = si_mod.build_system_bio_summary

        # 1a. 151 K Rocky thin CO2 moon with 4 bio signals -> no >=7M Cr high-value predictions
        cold_rocky = {
            "name": "Scheau Flyi ZZ-O d6-210 3 b",
            "type": "Planet",
            "subtype": "Rocky body",
            "atmosphere": "Thin Carbon dioxide",
            "temp_k": 151,
            "gravity_g": 0.14,
            "bio_signals": 4,
            "bio_species": [],
            "was_footfalled": False,
        }
        est_cold = annotate_body_bio_value(cold_rocky)
        self.assertIsNotNone(est_cold)
        self.assertFalse(est_cold["worth_scanning"])
        self.assertEqual(est_cold["tier"], "low_to_moderate")
        pred_names_cold = [c["species"] for c in est_cold["predicted_high_value"]]
        self.assertNotIn("Stratum Cucumisis", pred_names_cold)
        self.assertNotIn("Aleoida Gravis", pred_names_cold)

        # 1b. 180 K High Metal Content thin CO2 body with First Footfall available -> Stratum Tectonicas
        warm_hmc = {
            "name": "Scheau Flyi ZZ-O d6-210 5 a",
            "type": "Planet",
            "subtype": "High metal content body",
            "atmosphere": "Thin Carbon dioxide",
            "temp_k": 180,
            "gravity_g": 0.25,
            "bio_signals": 2,
            "bio_species": [],
            "was_footfalled": False,
        }
        est_warm = annotate_body_bio_value(warm_hmc)
        self.assertIsNotNone(est_warm)
        self.assertTrue(est_warm["worth_scanning"])
        self.assertEqual(est_warm["tier"], "high_value")
        self.assertEqual(est_warm["predicted_high_value"][0]["species"], "Stratum Tectonicas")
        self.assertEqual(est_warm["max_single_base_cr"], 19_010_800)
        self.assertEqual(est_warm["max_single_ff_cr"], 95_054_000)

        bio_sum_cold = build_system_bio_summary([dict(cold_rocky)])
        self.assertFalse(bio_sum_cold["has_high_value_bio"])
        self.assertEqual(bio_sum_cold["total_bio_bodies"], 1)
        self.assertEqual(bio_sum_cold["total_bio_signals"], 4)

        bio_sum_mixed = build_system_bio_summary([dict(cold_rocky), dict(warm_hmc)])
        self.assertTrue(bio_sum_mixed["has_high_value_bio"])
        self.assertEqual(bio_sum_mixed["high_value_bodies"][0]["body"], "Scheau Flyi ZZ-O d6-210 5 a")

        # 2. Direct System Intel Rule in prompt + tool description
        ext = load_bundled_extension("elite_dangerous")
        addendum = ext.get_system_prompt_hint("elite_dangerous_64", {"module_id": "elite_dangerous"})
        self.assertIn("Direct System Intel Rule", addendum)
        self.assertIn("execute_game_data_script", addendum)

        class _CapDisp:
            def __init__(self):
                self.tools = {}

            def register(self, name, description="", parameters=None):
                def _dec(fn):
                    self.tools[name] = {"name": name, "description": description, "fn": fn}
                    return fn
                return _dec

        cap = _CapDisp()
        ext.register_tools(cap, game_manager=None, engine=None)
        self.assertIn("bio_summary", cap.tools["query_system_intel"]["description"])
        self.assertIn("bio_value_estimate", cap.tools["query_system_intel"]["description"])

    def test_manual_docking_denied_crew_callout_and_chitchat_filter(self):
        import time as _time
        from types import SimpleNamespace
        from unittest.mock import patch
        import core.game_triggers as gt_mod

        callouts_mod = load_bundled_submodule("elite_dangerous", "callouts")
        EliteCalloutsEngine = callouts_mod.EliteCalloutsEngine

        emitted_payloads = []
        fake_gm = SimpleNamespace(_last_docking_macro_ts=0.0)
        ce = EliteCalloutsEngine(
            game_manager=fake_gm,
            engine=None,
            callout_dispatcher=lambda p: emitted_payloads.append(p),
            dedup_window_sec=0.0,
        )

        # 3a. Manual docking denied (NoSpace) emits crew callout with Jaques Station + no landing pads
        out = ce.handle_telemetry_event(
            "elite_dangerous_64",
            "DockingDenied",
            {"event": "DockingDenied", "Reason": "NoSpace", "StationName": "Jaques Station"},
            state_snapshot={"star_system": "Colonia"},
        )
        self.assertEqual(len(out), 1)
        self.assertIn("Jaques Station", out[0]["text"])
        self.assertIn("no landing pads are available", out[0]["text"])
        self.assertEqual(out[0]["category"], "docking_denied")

        # 3b. Voice macro just ran -> suppress duplicate crew callout
        fake_gm._last_docking_macro_ts = _time.monotonic()
        out_suppressed = ce.handle_telemetry_event(
            "elite_dangerous_64",
            "DockingDenied",
            {"event": "DockingDenied", "Reason": "NoSpace", "StationName": "Jaques Station"},
            state_snapshot={"star_system": "Colonia"},
        )
        self.assertEqual(out_suppressed, [])

        # 4. CompanionChitChatManager ignores generic $STATION_docking_denied; NPC chatter boilerplate
        cc_gm = SimpleNamespace(
            game_mode_enabled=True,
            active_profile="elite_dangerous_64",
            data={"active_profile": "elite_dangerous_64"},
            get_profile=lambda gid: {"display_name": "Elite Dangerous", "process_name": "EliteDangerous64.exe", "chitchat": {"frequency": "normal", "chat_npc": True}},
        )
        cc_eng = SimpleNamespace(is_running=True)
        dispatched = []
        cc = gt_mod.CompanionChitChatManager(cc_gm, engine=cc_eng)
        try:
            with patch.object(gt_mod, "_is_game_process_actively_running", return_value=True), \
                 patch.object(cc, "_dispatch_or_defer_chat_prompt", side_effect=lambda *a, **kw: dispatched.append(a) or True):
                res = cc.on_telemetry_event(
                    "elite_dangerous_64",
                    "ReceiveText",
                    raw_event={
                        "event": "ReceiveText",
                        "From": "Jaques Station",
                        "Message": "$STATION_docking_denied;",
                        "Message_Localised": "Docking request denied.",
                        "Channel": "npc",
                    },
                )
            self.assertFalse(res)
            self.assertEqual(dispatched, [])
        finally:
            cc.stop()

    def test_llm_jump_range_guard_prevents_unladen_override(self):
        from types import SimpleNamespace

        ext_mod = load_bundled_submodule("elite_dangerous", "extension")
        EliteDangerousExtension = ext_mod.EliteDangerousExtension

        captured_tools = {}

        class _FakeDispatcher:
            def register(self, name, description="", parameters=None):
                def _dec(fn):
                    captured_tools[name] = fn
                    return fn
                return _dec

        def _fake_http(method, url, data=None, timeout_sec=15.0):
            if url.endswith("/api/route"):
                return 200, {
                    "status": "ok",
                    "result": {
                        "distance": 1200.0,
                        "system_jumps": [
                            {"system": "Colonia", "distance_jumped": 0.0, "distance_left": 1200.0, "neutron_star": False, "star_class": "G", "jumps": 0},
                            {"system": "Kali", "distance_jumped": 1200.0, "distance_left": 0.0, "neutron_star": False, "star_class": "K", "jumps": 4},
                        ],
                    },
                }
            return 404, {"error": "Not found"}

        with tempfile.TemporaryDirectory() as tmpdir:
            plotter = ElitePlotterManager(
                state_path=os.path.join(tmpdir, "p.json"),
                clipboard_fn=lambda _: True,
                http_fn=_fake_http,
                poll_interval_sec=0.01,
            )
            plotter.sync_telemetry_from_state({
                "star_system": "Colonia",
                "ship_type": "explorer_nx",
                "has_mkii_fsd": True,
                "max_jump_range": 75.58,
                "unladen_mass": 1501.849976,
                "fuel_capacity": 128.0,
                "fuel_reserve_capacity": 1.14,
                "cargo_capacity": 12,
                "cargo_count": 12,
                "fsd_booster_bonus": 10.5,
                "fsd_max_fuel": 6.8,
                "fsd_optimal_mass": 7528.04,
                "fsd_fuel_power": 2.5,
            })
            self.assertAlmostEqual(plotter.telemetry["laden_jump_range"], 70.26, places=2)

            ext = EliteDangerousExtension()
            ext.plotter = plotter
            fake_adapter = SimpleNamespace(
                game_id="elite_dangerous",
                get_state=lambda: {
                    "star_system": "Colonia",
                    "ship_type": "explorer_nx",
                    "max_jump_range": 75.58,
                    "unladen_mass": 1501.849976,
                    "fuel_capacity": 128.0,
                    "fuel_reserve_capacity": 1.14,
                    "cargo_capacity": 12,
                    "cargo_count": 12,
                },
            )
            fake_gm = SimpleNamespace(
                ed_plotter=plotter,
                active_telemetry_adapter=fake_adapter,
                ed_watcher=fake_adapter,
                _game_engine=None,
                data={"active_profile": "elite_dangerous"},
                get_profile=lambda gid: {"display_name": "Elite Dangerous", "process_name": "EliteDangerous64.exe"},
            )
            ext._compute_live_jump_ranges = lambda gid, tel, game_manager=None: {
                "max_jump_range": 75.58,
                "current_jump_range": 70.26,
                "laden_jump_range": 70.26,
                "unladen_mass": 1501.849976,
                "fuel_capacity": 128.0,
                "fuel_reserve_capacity": 1.14,
                "cargo_capacity": 12,
                "cargo_count": 12,
                "fsd_booster_bonus": 10.5,
                "fsd_max_fuel": 6.8,
                "fsd_optimal_mass": 7528.04,
                "fsd_fuel_power": 2.5,
                "has_mkii_fsd": True,
            }
            ext.register_tools(_FakeDispatcher(), game_manager=fake_gm, engine=None)

            # LLM passing unladen rounded Max Jump (75.6 LY) must be ignored in favor of laden (70.26 - 0.5 = 69.76 LY)
            res_unladen = captured_tools["plot_neutron_route"](destination="Kali", source="Colonia", jump_range=75.6)
            self.assertEqual(res_unladen["status"], "success")
            self.assertAlmostEqual(res_unladen["safe_jump_range"], 69.76, places=2)
            self.assertAlmostEqual(res_unladen["max_boosted_ly"], 418.6, places=1)
            self.assertIn("69.76 LY", res_unladen["message"])
            self.assertIn("418.6 LY boosted", res_unladen["message"])

            # Explicit lower custom jump range (60.0 LY) must be respected (60.0 - 0.5 = 59.5 LY)
            res_custom = captured_tools["plot_neutron_route"](destination="Kali", source="Colonia", jump_range=60.0)
            self.assertEqual(res_custom["status"], "success")
            self.assertAlmostEqual(res_custom["safe_jump_range"], 59.5, places=2)
            self.assertAlmostEqual(res_custom["max_boosted_ly"], 357.0, places=1)

    def test_declarative_summary_exposes_laden_and_unladen_jump_range(self):
        from core.telemetry.declarative import DeclarativeFileTelemetryAdapter

        with tempfile.TemporaryDirectory() as tmpdir:
            adapter = DeclarativeFileTelemetryAdapter(
                game_id="elite_dangerous",
                profile={"display_name": "Elite Dangerous", "process_name": "EliteDangerous64.exe"},
                journal_dir=tmpdir,
            )
            adapter.update_derived_fields({
                "active": True,
                "star_system": "Colonia",
                "ship_type": "explorer_nx",
                "ship_name": "Caspian",
                "max_jump_range": 75.58,
            })
            summary_unladen_only = adapter.get_summary_prompt_context()
            self.assertIn("Unladen Max Jump: 75.6 LY", summary_unladen_only)
            self.assertNotIn(" | Max Jump:", summary_unladen_only)

            adapter.update_derived_fields({
                "current_jump_range": 70.26,
                "laden_jump_range": 70.26,
            })
            summary_with_laden = adapter.get_summary_prompt_context()
            self.assertIn("Jump: 70.26 LY laden (Unladen Max: 75.6 LY)", summary_with_laden)

    def test_neutron_initial_timeout_stays_rolling_and_refines_async(self):
        from unittest.mock import patch

        mode_state = {"generic_mode": "timeout"}
        captured_urls = []

        def _fake_http(method, url, data=None, timeout_sec=15.0):
            captured_urls.append((url, dict(data) if isinstance(data, dict) else data))
            if url.endswith("/api/route"):
                return 200, {
                    "status": "ok",
                    "result": {
                        "distance": 12000.0,
                        "system_jumps": [
                            {"system": "Colonia", "distance_jumped": 0.0, "distance_left": 12000.0, "neutron_star": False, "star_class": "G", "jumps": 0},
                            {"system": "Anchor1", "distance_jumped": 2600.0, "distance_left": 9400.0, "neutron_star": True, "star_class": "N", "jumps": 7},
                            {"system": "Anchor2", "distance_jumped": 3000.0, "distance_left": 6400.0, "neutron_star": True, "star_class": "N", "jumps": 8},
                            {"system": "Kali", "distance_jumped": 6400.0, "distance_left": 0.0, "neutron_star": False, "star_class": "K", "jumps": 16},
                        ],
                    },
                }
            if url.endswith("/api/generic/route"):
                if mode_state["generic_mode"] == "timeout":
                    raise TimeoutError("Spansh job timed out")
                if mode_state["generic_mode"] == "error":
                    return 404, {"error": "Not found"}
                return 200, {
                    "status": "ok",
                    "result": {
                        "jumps": [
                            {"name": "Colonia", "distance": 0.0, "distance_to_destination": 2600.0, "has_neutron": False, "is_scoopable": True, "must_refuel": False, "fuel_in_tank": 128.0},
                            {"name": "RefinedHop1", "distance": 410.0, "distance_to_destination": 2190.0, "has_neutron": True, "is_scoopable": False, "must_refuel": False, "fuel_in_tank": 121.2},
                            {"name": "Anchor1", "distance": 2190.0, "distance_to_destination": 0.0, "has_neutron": True, "is_scoopable": False, "must_refuel": False, "fuel_in_tank": 114.4},
                        ]
                    },
                }
            return 404, {"error": "Not found"}

        with tempfile.TemporaryDirectory() as tmpdir:
            notified = []
            pm = ElitePlotterManager(
                state_path=os.path.join(tmpdir, "p.json"),
                clipboard_fn=lambda _: True,
                http_fn=_fake_http,
                poll_interval_sec=0.01,
                on_route_updated=lambda snap: notified.append(snap),
            )
            pm.sync_telemetry_from_state({
                "star_system": "Colonia",
                "ship_type": "explorer_nx",
                "has_mkii_fsd": True,
                "max_jump_range": 75.58,
                "laden_jump_range": 70.26,
                "unladen_mass": 1501.85,
                "cargo_capacity": 12,
                "fuel_capacity": 128.0,
                "fuel_reserve_capacity": 1.14,
                "fsd_max_fuel": 6.8,
                "fsd_booster_bonus": 10.5,
                "fsd_optimal_mass": 7528.04,
                "fsd_fuel_power": 2.5,
            })

            # 1. TimeoutError -> stays galaxy_rolling and queues background expand_neutron_window(sync=False)
            with patch.object(pm, "expand_neutron_window", return_value={"success": True, "started": True}) as mock_expand:
                res_to = pm.plot_neutron_route("Kali")
                self.assertTrue(res_to["success"])
                self.assertEqual(res_to["routing_mode"], "galaxy_rolling")
                hops_to = res_to["route"]["hops"]
                self.assertFalse(hops_to[0]["is_macro_spine"])
                self.assertTrue(all(h["is_macro_spine"] for h in hops_to[1:]))
                mock_expand.assert_called_once_with(sync=False)

            # 2. Now background expansion succeeds and notifies on_route_updated
            mode_state["generic_mode"] = "ok"
            exp_res = pm.expand_neutron_window(sync=True)
            self.assertTrue(exp_res["success"])
            snap = pm.get_snapshot()
            self.assertEqual(
                [h["system"] for h in snap["routes"]["neutron"]["hops"]],
                ["Colonia", "RefinedHop1", "Anchor1", "Anchor2", "Kali"],
            )
            self.assertEqual(len(notified), 1)
            self.assertEqual(pm.last_copied_hop, "RefinedHop1")

            # 3. Non-timeout error -> still falls back to spansh_spine
            mode_state["generic_mode"] = "error"
            res_err = pm.plot_neutron_route("Kali")
            self.assertTrue(res_err["success"])
            self.assertEqual(res_err["routing_mode"], "spansh_spine")
            self.assertTrue(all(not h["is_macro_spine"] for h in res_err["route"]["hops"]))

    def test_xeno_bio_predictions_sorting_and_compact_tool_payloads(self):
        from core.game_extensions import load_bundled_extension
        from unittest.mock import patch

        callouts_mod = load_bundled_submodule("elite_dangerous", "callouts")
        predict = callouts_mod.predict_high_value_bio
        est_val = callouts_mod.estimate_species_value

        # 1a. 59 Virginis 7 g a: Rocky Thin CO2 (151 K, 0.05 g) with Concha/Shrubs -> NO Concha Biconcavis
        self.assertEqual(est_val("Concha Labiata"), 2_352_400)
        self.assertEqual(est_val("Concha Biconcavis"), 19_010_800)
        preds_7ga = predict(
            {
                "PlanetClass": "Rocky body",
                "AtmosphereType": "CarbonDioxide",
                "SurfaceTemperature": 151.0,
                "SurfaceGravity": 0.491,
            },
            reported_genuses=["Bacterium", "Concha", "Shrubs", "Tussock"],
        )
        names_7ga = [p["species"] for p in preds_7ga]
        self.assertNotIn("Concha Biconcavis", names_7ga)
        self.assertIn("Frutexa Acus", names_7ga)

        # 1b. Rocky Thin Nitrogen with Concha -> Concha Biconcavis (19.01M)
        preds_n2 = predict(
            {
                "PlanetClass": "Rocky body",
                "AtmosphereType": "Nitrogen",
                "SurfaceTemperature": 150.0,
                "SurfaceGravity": 0.5,
            },
            reported_genuses=["Concha"],
        )
        self.assertIn("Concha Biconcavis", [p["species"] for p in preds_n2])

        # 1c. 59 Virginis 7 e: Rocky Thin CO2 (162 K, 0.086 g) with Frutexa + Tubus -> both 7.77M predicted
        preds_7e = predict(
            {
                "PlanetClass": "Rocky body",
                "AtmosphereType": "CarbonDioxide",
                "SurfaceTemperature": 162.0,
                "SurfaceGravity": 0.842,
            },
            reported_genuses=["Bacterium", "Frutexa", "Tubus", "Tussock"],
        )
        names_7e = [p["species"] for p in preds_7e]
        self.assertIn("Frutexa Acus", names_7e)
        self.assertIn("Tubus Compagibus", names_7e)

        # 2. plot_xeno_survey passes min_value=7000000, sorts highest payout first, preserves distance_ly
        captured_params = {}

        def _fake_http(method, url, data=None, timeout_sec=15.0):
            if url.endswith("/api/exobiology/route"):
                captured_params.update(data or {})
                return 200, {"job": "job-xeno-sort"}
            if url.endswith("/api/results/job-xeno-sort"):
                return 200, {
                    "status": "ok",
                    "result": [
                        {
                            "name": "59 Virginis",
                            "distance": 18.5,
                            "bodies": [
                                {
                                    "name": "59 Virginis 7 e",
                                    "distance_to_arrival": 2825,
                                    "landmarks": [
                                        {"subtype": "Frutexa Acus", "value": 7_774_700},
                                        {"subtype": "Bacterium Aurasus", "value": 1_000_000},
                                    ],
                                },
                                {
                                    "name": "59 Virginis 7 g a",
                                    "distance_to_arrival": 2841,
                                    "landmarks": [
                                        {"subtype": "Frutexa Acus", "value": 7_774_700},
                                        {"subtype": "Tubus Compagibus", "value": 7_774_700},
                                        {"subtype": "Concha Labiata", "value": 2_352_400},
                                    ],
                                },
                                {
                                    "name": "59 Virginis 7 z",
                                    "distance_to_arrival": 1000,
                                    "landmarks": [
                                        {"subtype": "Bacterium Aurasus", "value": 1_000_000},
                                    ],
                                },
                            ],
                        },
                        {
                            "name": "LFT 601",
                            "distance": 22.0,
                            "bodies": [
                                {
                                    "name": "LFT 601 A 4",
                                    "distance_to_arrival": 345,
                                    "landmarks": [{"subtype": "Stratum Tectonicas", "value": 19_010_800}],
                                },
                            ],
                        },
                    ],
                }
            return 404, {}

        with tempfile.TemporaryDirectory() as tmpdir:
            plotter_mod = load_bundled_submodule("elite_dangerous", "plotter")
            plotter = plotter_mod.ElitePlotterManager(
                state_path=os.path.join(tmpdir, "plotter_state.json"),
                http_fn=_fake_http,
                poll_interval_sec=0.01,
                clipboard_fn=lambda _txt: True,
            )
            plotter.sync_telemetry_from_state({"star_system": "Kali", "max_jump_range": 70.0})
            res = plotter.plot_xeno_survey(high_payout_only=True, min_payout_cr=7_000_000)
            self.assertTrue(res["success"])
            self.assertEqual(int(captured_params.get("min_value") or 0), 7_000_000)
            self.assertEqual(res["next_body"], "7 g a")
            self.assertEqual(res["next_body_full"], "59 Virginis 7 g a")
            self.assertEqual(len(res["next_targets"]), 2)
            hops = res["route"]["hops"]
            self.assertEqual(hops[0]["body_full"], "59 Virginis 7 g a")
            self.assertEqual(hops[0]["distance_ly"], 18.5)
            self.assertEqual(hops[1]["body_full"], "59 Virginis 7 e")
            self.assertEqual(hops[1]["distance_ly"], 0.0)

            # 3. Verify manage_active_route(status), query_system_intel compact output, & live telemetry context
            ext = load_bundled_extension("elite_dangerous")
            ext.plotter = plotter

            class _GM:
                data = {"active_profile": "elite_dangerous_64"}
                ed_plotter = plotter

                def get_profile(self, _gid):
                    return {"module_id": "elite_dangerous", "display_name": "Elite Dangerous"}

                def _get_live_loc(self):
                    return {"system_name": "59 Virginis", "body_name": "59 Virginis 7 e"}

            gm = _GM()
            ext.game_manager = gm
            ext._get_live_location_fields = lambda _gm=None: {"system_name": "59 Virginis", "body_name": "59 Virginis 7 e"}

            class _CapDisp:
                def __init__(self):
                    self.tools = {}

                def register(self, name, description="", parameters=None):
                    def _dec(fn):
                        self.tools[name] = fn
                        return fn
                    return _dec

            cap = _CapDisp()
            ext.register_tools(cap, game_manager=gm, engine=None)

            route_status = cap.tools["manage_active_route"](action="status")
            self.assertTrue(route_status["success"])
            self.assertNotIn("raw_hops", route_status["route"])
            self.assertEqual(route_status["route"]["current_hop"]["body_full"], "59 Virginis 7 g a")
            self.assertEqual(len(route_status["route"]["current_system_hops"]), 2)
            self.assertLessEqual(len(route_status["route"]["upcoming_hops"]), 6)

            fake_snap = {
                "star_system": "59 Virginis",
                "system_info": {"allegiance": "Independent"},
                "body_count": 25,
                "known_bodies": 25,
                "station_count": 32,
                "settlement_count": 2,
                "bio_summary": {"has_high_value_bio": True},
                "bodies": [
                    {
                        "name": "59 Virginis 7 g a",
                        "kind": "planet",
                        "subtype": "Rocky body",
                        "bio_signals": 4,
                        "bio_species": ["Concha", "Frutexa"],
                        "bio_value_estimate": {
                            "worth_scanning": True,
                            "tier": "high_value",
                            "first_footfall_eligible": True,
                            "predicted_high_value": [{"species": "Frutexa Acus"}],
                            "confirmed_species_values": [{"name": "HUGE_DUP"}] * 20,
                            "max_single_base_cr": 7_774_700,
                            "max_single_ff_cr": 38_873_500,
                            "summary": "High value",
                        },
                        "materials": {"Iron": 20.0},
                    },
                    *[
                        {"name": f"59 Virginis B {i}", "kind": "planet", "subtype": "Icy body", "bio_signals": 0}
                        for i in range(20)
                    ],
                ],
                "stations": [
                    {"name": "Kolmogorov City", "type": "Coriolis", "distance_ls": 7.0, "max_pad": "L"},
                    *[
                        {"name": f"CAR-{i}", "type": "Drake-Class Carrier", "distance_ls": 100.0}
                        for i in range(30)
                    ],
                ],
                "source": "cache",
            }
            si_mod = load_bundled_submodule("elite_dangerous", "system_intel")
            with patch.object(si_mod, "get_ed_system_intel_manager") as mock_im:
                mock_im.return_value.get_cached_system_intel.return_value = fake_snap
                intel_res = cap.tools["query_system_intel"](query_type="system_summary", system_name="59 Virginis")
            self.assertEqual(len(intel_res["bodies"]), 1)
            self.assertEqual(intel_res["omitted_barren_bodies_count"], 20)
            self.assertNotIn("confirmed_species_values", intel_res["bodies"][0]["bio_value_estimate"])
            self.assertNotIn("materials", intel_res["bodies"][0])
            self.assertEqual(len(intel_res["stations"]), 1)
            self.assertEqual(intel_res["fleet_carrier_count"], 30)
            self.assertEqual(len(intel_res["xeno_route_targets_in_system"]), 2)

            live_ctx = ext.describe_live_telemetry_context(
                "elite_dangerous_64",
                state_snapshot={"star_system": "59 Virginis", "body": "59 Virginis 7 e"},
                profile={"module_id": "elite_dangerous"},
            )
            self.assertIn("59 Virginis 7 g a", live_ctx)
            self.assertIn("Frutexa Acus", live_ctx)
            self.assertIn("Current body (59 Virginis 7 e)", live_ctx)

    def test_nomad_srv_fuel_alert_suppression_and_grace_window(self):
        from core.telemetry.declarative import DeclarativeFileTelemetryAdapter
        from core.game_triggers import GameTriggerEngine
        import time as _time

        with tempfile.TemporaryDirectory() as td:
            status_path = os.path.join(td, "Status.json")
            prof = {
                "display_name": "Elite Dangerous",
                "process_name": "EliteDangerous64.exe",
                "telemetry": {
                    "dir": td,
                    "status_file": "Status.json",
                    "bitmask_mappings": {
                        "Flags": {
                            "in_main_ship": 16777216,
                            "in_fighter": 33554432,
                            "in_srv": 67108864,
                        },
                        "Flags2": {"on_foot": 1},
                    },
                    "status_fields": {"fuel_main": "Fuel.FuelMain"},
                    "initial_state": {"fuel_main": 100.0, "fuel_capacity": 128.0, "fuel_pct": 78.1},
                    "computed_ratios": {
                        "fuel_pct": {
                            "numerator": "fuel_main",
                            "denominator": "fuel_capacity",
                            "scale": 100.0,
                            "forbid_flags": ["in_srv", "in_fighter", "on_foot"],
                            "forbid_flags_grace_sec": 6.0,
                        }
                    },
                    "threshold_events": [
                        {
                            "event": "FuelLevel",
                            "state_field": "fuel_pct",
                            "below": 25,
                            "forbid_flags": ["in_srv", "in_fighter", "on_foot"],
                            "forbid_flags_grace_sec": 6.0,
                        }
                    ],
                },
            }
            adp = DeclarativeFileTelemetryAdapter(game_id="elite_dangerous_64", profile=prof, journal_dir=td)
            fired = []
            adp.on_event = lambda ev, _raw, st: fired.append((ev, st.get("fuel_pct")))

            # 1. Main ship healthy fuel -> 78.1%
            with open(status_path, "w", encoding="utf-8") as f:
                json.dump({"Flags": 16777216, "Flags2": 0, "Fuel": {"FuelMain": 100.0}}, f)
            adp._poll_status_file()
            self.assertAlmostEqual(adp.get_state()["fuel_pct"], 78.1, places=1)
            self.assertEqual([e for e in fired if e[0] == "FuelLevel"], [])

            # 2. Switch into Nomad/SRV reporting FuelMain=0.0 -> fuel_pct preserved, no FuelLevel event
            with open(status_path, "w", encoding="utf-8") as f:
                json.dump({"Flags": 67108864, "Flags2": 0, "Fuel": {"FuelMain": 0.0}}, f)
            adp._poll_status_file()
            self.assertAlmostEqual(adp.get_state()["fuel_pct"], 78.1, places=1)
            self.assertEqual([e for e in fired if e[0] == "FuelLevel"], [])

            # 3. Return to main ship -> brief 0.0 tick inside 6s grace window stays suppressed
            with open(status_path, "w", encoding="utf-8") as f:
                json.dump({"Flags": 16777216, "Flags2": 0, "Fuel": {"FuelMain": 0.0}}, f)
            adp._poll_status_file()
            self.assertAlmostEqual(adp.get_state()["fuel_pct"], 78.1, places=1)
            self.assertEqual([e for e in fired if e[0] == "FuelLevel"], [])

            # 4. After grace window expires, genuine low fuel fires FuelLevel
            adp._forbid_flag_cleared_at["in_srv"] = _time.time() - 10.0
            with open(status_path, "w", encoding="utf-8") as f:
                json.dump({"Flags": 16777216, "Flags2": 0, "Fuel": {"FuelMain": 8.0}}, f)
            adp._poll_status_file()
            self.assertAlmostEqual(adp.get_state()["fuel_pct"], 6.2, places=1)
            self.assertEqual(len([e for e in fired if e[0] == "FuelLevel"]), 1)

        # 5. GameTriggerEngine safety net suppresses FuelLevel rules while in SRV/Nomad, Fighter, or On Foot
        class _GM:
            active_telemetry_adapter = None

            def get_input_mode(self, _gid):
                return "autonomous"

        te = GameTriggerEngine(game_manager=_GM(), engine=None)
        try:
            rule = {
                "id": "auto_fuel_critical_10",
                "name": "Critical Fuel Warning (<10%)",
                "event": "FuelLevel",
                "action_type": "speak",
                "speak_text": "Critical fuel!",
            }
            for flag_key in ("in_srv", "in_fighter", "on_foot"):
                res = te.execute_trigger_rule(
                    "elite_dangerous_64",
                    rule,
                    raw_event={"event": "FuelLevel", "fuel_pct": 0.0},
                    state_snapshot={"fuel_pct": 0.0, flag_key: True},
                    is_test=False,
                )
                self.assertEqual(res["status"], "suppressed_not_in_main_ship")
        finally:
            te.stop()


if __name__ == "__main__":
    unittest.main()
