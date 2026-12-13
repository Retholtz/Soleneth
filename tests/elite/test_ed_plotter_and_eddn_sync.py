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


if __name__ == "__main__":
    unittest.main()
