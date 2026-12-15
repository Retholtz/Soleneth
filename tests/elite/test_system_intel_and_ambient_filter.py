"""
Unit tests for:
1. EDSystemIntelManager pre-caching, system_address Spansh lookup, and on_ready callbacks.
2. GuiBridge Witchspace destination push + async SystemIntelReady push to Phone Link.
3. AmbientRadioEngine NPC facility grounding & hallucinated facility filtering.
"""

from __future__ import annotations

import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from core.game_extensions import load_bundled_submodule
from core.gui_bridge import GuiBridge

_intel_mod = load_bundled_submodule("elite_dangerous", "system_intel")
EDSystemIntelManager = _intel_mod.EDSystemIntelManager

_ambient_mod = load_bundled_submodule("elite_dangerous", "ambient_radio")
AmbientRadioEngine = _ambient_mod.AmbientRadioEngine


class _FakeTTSManager:
    max_ambient_queue = 3

    def is_ambient_playing(self) -> bool:
        return False

    def queued_ambient_count(self) -> int:
        return 0

    def is_ptt_or_user_active(self) -> bool:
        return False

    def enqueue_ambient(self, *args, **kwargs) -> bool:
        return True

    class voice_selector:
        @staticmethod
        def select_voice(sender: str, allegiance: str = ""):
            return ("Sulafat", "default")


class TestSystemIntelAndAmbientFilter(unittest.TestCase):
    def test_precache_system_uses_system_address_and_fires_on_ready(self):
        spansh_calls = []
        ready_events = []
        done_evt = threading.Event()

        def _fake_edsm(endpoint: str, system_name: str, timeout_sec: float):
            if endpoint == "system":
                return {"name": system_name, "information": {"allegiance": "Independent"}}
            return {}

        def _fake_spansh(id64: int, timeout_sec: float):
            spansh_calls.append(id64)
            return {
                "system": {
                    "name": "Shinrarta Dezhra",
                    "bodyCount": 1,
                    "bodies": [{"name": "Shinrarta Dezhra A", "type": "Star", "subType": "G (White-Yellow) Star"}],
                    "stations": [
                        {"name": "Jameson Memorial", "type": "Orbis Starport", "distanceToArrival": 312.0}
                    ],
                }
            }

        mgr = EDSystemIntelManager(
            edsm_fetcher=_fake_edsm,
            journal_paths=[],
            spansh_fetcher=_fake_spansh,
        )

        def _on_ready(star_sys: str, snap: dict):
            ready_events.append((star_sys, snap))
            done_evt.set()

        mgr.register_on_ready_callback(_on_ready)
        started = mgr.precache_system("Shinrarta Dezhra", system_address=3932277478106)
        self.assertTrue(started)
        self.assertTrue(done_evt.wait(timeout=3.0))

        self.assertEqual(spansh_calls, [3932277478106])
        self.assertEqual(len(ready_events), 1)
        sys_name, snap = ready_events[0]
        self.assertEqual(sys_name, "Shinrarta Dezhra")
        self.assertEqual(len(snap.get("stations") or []), 1)
        self.assertEqual(snap["stations"][0]["name"], "Jameson Memorial")

        cached = mgr.get_cached_system_intel("Shinrarta Dezhra")
        self.assertIsNotNone(cached)
        self.assertEqual(cached["stations"][0]["name"], "Jameson Memorial")
        # Duplicate precache while fresh returns False
        self.assertFalse(mgr.precache_system("Shinrarta Dezhra", system_address=3932277478106))

    def test_npc_prompt_grounding_and_facility_filter(self):
        vessel = {"pilot_name": "Trader ALP-42", "ship_type": "Type-9 Heavy", "faction": "Independent"}

        # With established facilities
        prompt_with = AmbientRadioEngine.build_npc_chatter_prompt(
            vessel,
            {
                "star_system": "Shinrarta Dezhra",
                "known_facilities": ["Jameson Memorial", "Valkyrie Carrier X1Y-2Z3"],
            },
        )
        self.assertIn("Jameson Memorial", prompt_with)
        self.assertIn("Valkyrie Carrier X1Y-2Z3", prompt_with)
        self.assertIn("MUST ONLY reference names from this exact list", prompt_with)

        # Without established facilities
        prompt_without = AmbientRadioEngine.build_npc_chatter_prompt(
            vessel,
            {"star_system": "Col 285 Sector AA-A b14-2", "known_facilities": []},
        )
        self.assertIn("NO known stations, settlements, or fleet carriers", prompt_without)
        self.assertIn("Do NOT mention docking requests", prompt_without)

        # Hallucinated facility replaced when local facilities exist
        filtered_rep = AmbientRadioEngine._filter_hallucinated_facilities(
            "Control, request docking to Dyson City.",
            known_facilities=["Jameson Memorial", "Valkyrie Carrier X1Y-2Z3"],
            star_system="Shinrarta Dezhra",
        )
        self.assertIsNotNone(filtered_rep)
        self.assertNotIn("Dyson City", filtered_rep)
        self.assertTrue(
            "Jameson Memorial" in filtered_rep or "Valkyrie Carrier X1Y-2Z3" in filtered_rep,
            f"Unexpected replacement result: {filtered_rep}",
        )

        # Hallucinated facility dropped when system has no facilities
        filtered_drop = AmbientRadioEngine._filter_hallucinated_facilities(
            "Control, request docking to Dyson City.",
            known_facilities=[],
            star_system="Col 285 Sector AA-A b14-2",
        )
        self.assertIsNone(filtered_drop)

        # Valid established facility passes through unchanged
        valid_line = "Control, request docking to Jameson Memorial."
        filtered_ok = AmbientRadioEngine._filter_hallucinated_facilities(
            valid_line,
            known_facilities=["Jameson Memorial"],
            star_system="Shinrarta Dezhra",
        )
        self.assertEqual(filtered_ok, valid_line)

    def test_gui_bridge_witchspace_and_async_ready_push(self):
        fake_snap = {
            "star_system": "Sol",
            "system_info": {"allegiance": "Federation"},
            "bodies": [{"id": "body:sol", "name": "Sol", "kind": "star"}],
            "stations": [{"id": "station:abraham lincoln", "name": "Abraham Lincoln"}],
            "source": "EDSM + Spansh (EDDN)",
        }

        class _StubIntelMgr:
            def __init__(self):
                self.callbacks = []

            def register_on_ready_callback(self, cb):
                if cb not in self.callbacks:
                    self.callbacks.append(cb)

            def get_system_intel_nonblocking(self, star_system, adapter_state=None, system_address=None):
                return dict(fake_snap, star_system=star_system)

        stub_intel_mgr = _StubIntelMgr()
        broadcasts = []

        class _StubCompanionServer:
            is_running = True

            def broadcast(self, event_type, data):
                broadcasts.append((event_type, data))

        bridge = GuiBridge.__new__(GuiBridge)
        bridge._companion_server = _StubCompanionServer()
        bridge._companion_witchspace_target = None
        bridge._ed_intel_push_registered = False
        bridge._get_companion_mode = lambda: "game"
        bridge._get_companion_tabs_for_game = lambda gid: []
        bridge._attach_companion_extension_telemetry = lambda san, gid: False
        bridge._resolve_last_known_ed_system = lambda: "Lave"
        bridge._build_companion_active_game = lambda: {"mode": "game", "game_id": "elite_dangerous_64"}
        bridge.game_mgr = SimpleNamespace(
            get_profile=lambda gid: {"display_name": "Elite Dangerous"},
            active_telemetry_adapter=SimpleNamespace(get_state=lambda: {"active": True, "star_system": "Lave"}),
        )

        # 1. StartJump (Hyperspace) sets Witchspace target and attaches destination intel with in_transit=True
        bridge._update_companion_witchspace_target(
            "StartJump",
            {"event": "StartJump", "JumpType": "Hyperspace", "StarSystem": "Sol", "SystemAddress": 10477373803},
        )
        san = {"telemetry": {"star_system": "Lave"}, "flags": {}, "status": "live"}
        with patch("core.game_extensions.load_bundled_submodule") as mock_load:
            mock_load.side_effect = lambda mod_id, sub: (
                SimpleNamespace(is_elite_dangerous_game=lambda gid, prof: True)
                if sub == "plotter"
                else SimpleNamespace(get_ed_system_intel_manager=lambda: stub_intel_mgr)
            )
            attached = bridge._attach_companion_ed_system_intel(
                san,
                {"mode": "game"},
                "elite_dangerous_64",
                {"star_system": "Lave"},
                event_type="StartJump",
                raw_event={"event": "StartJump", "JumpType": "Hyperspace", "StarSystem": "Sol"},
            )

        self.assertTrue(attached)
        self.assertEqual(san["telemetry"]["system_intel"]["star_system"], "Sol")
        self.assertTrue(san["telemetry"]["system_intel"].get("in_transit"))
        # Underlying snap must not be mutated
        self.assertNotIn("in_transit", fake_snap)

        # 2. Async _on_ed_system_intel_ready pushes SystemIntelReady broadcast during Witchspace
        bridge._on_ed_system_intel_ready("Sol", fake_snap)
        self.assertEqual(len(broadcasts), 1)
        ev_name, payload = broadcasts[0]
        self.assertEqual(ev_name, "game_telemetry_update")
        self.assertEqual(payload["event_type"], "SystemIntelReady")
        self.assertEqual(payload["game_telemetry"]["system_intel"]["star_system"], "Sol")
        self.assertTrue(payload["game_telemetry"]["system_intel"].get("in_transit"))

        # 3. FSDJump clears Witchspace target
        bridge._update_companion_witchspace_target("FSDJump", {"event": "FSDJump", "StarSystem": "Sol"})
        self.assertIsNone(bridge._companion_witchspace_target)

    def test_chitchat_discovery_dedup_and_staleness(self):
        from core.game_triggers import CompanionChitChatManager

        cc = CompanionChitChatManager.__new__(CompanionChitChatManager)
        cc._lock = threading.Lock()
        cc._last_mentioned_copilot_log_id = ""

        now = time.time()
        fresh_prof = {
            "copilot_log": [
                {
                    "id": "copilot_123",
                    "timestamp": now - 30.0,
                    "summary": "Discovery recorded: White Cattle Homestead in system Wolf 25",
                }
            ]
        }
        # First call returns the fresh discovery once
        self.assertEqual(
            cc._consume_fresh_copilot_discovery(fresh_prof),
            "Discovery recorded: White Cattle Homestead in system Wolf 25",
        )
        # Second call with the same ID returns empty string (no repeat)
        self.assertEqual(cc._consume_fresh_copilot_discovery(fresh_prof), "")

        # Stale entry (> 300s) is ignored even with a new ID
        stale_prof = {
            "copilot_log": [
                {
                    "id": "copilot_old",
                    "timestamp": now - 600.0,
                    "summary": "Discovery recorded: Old Settlement in system Wolf 25",
                }
            ]
        }
        self.assertEqual(cc._consume_fresh_copilot_discovery(stale_prof), "")

    def test_user_nav_route_parsing_and_carrier_poi_detection(self):
        import json
        import os
        import tempfile

        from core.game_extensions import load_bundled_extension

        ext = load_bundled_extension("elite_dangerous")
        self.assertIsNotNone(ext)

        route_payload = {
            "Route": [
                {"StarSystem": "Wolf 25", "SystemAddress": 1, "StarPos": [0.0, 0.0, 0.0], "StarClass": "M"},
                {"StarSystem": "LHS 215", "SystemAddress": 2, "StarPos": [10.0, 0.0, 0.0], "StarClass": "K"},
                {"StarSystem": "Ross 154", "SystemAddress": 3, "StarPos": [10.0, 12.0, 0.0], "StarClass": "T"},
                {"StarSystem": "Any Na", "SystemAddress": 4, "StarPos": [10.0, 12.0, 9.0], "StarClass": "G"},
            ]
        }

        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as fh:
            json.dump(route_payload, fh)
            tmp_path = fh.name

        try:
            parsed0 = ext._read_user_nav_route(current_system="Wolf 25", nav_route_path=tmp_path)
            self.assertIsNotNone(parsed0)
            self.assertEqual(parsed0["route_type"], "user")
            self.assertEqual(parsed0["start_system"], "Wolf 25")
            self.assertEqual(parsed0["destination_system"], "Any Na")
            self.assertEqual(parsed0["total_jumps"], 3)
            self.assertEqual(parsed0["current_hop_index"], 0)
            self.assertEqual(parsed0["remaining_jumps"], 3)
            self.assertEqual(parsed0["remaining_ly"], 31.0)
            self.assertEqual(parsed0["hops"][0]["distance_ly"], 10.0)
            self.assertTrue(parsed0["hops"][0]["scoopable"])
            self.assertFalse(parsed0["hops"][1]["scoopable"])
            self.assertTrue(parsed0["hops"][2]["scoopable"])

            # After jumping to LHS 215, current_hop_index advances to 1 (2 jumps left)
            parsed1 = ext._read_user_nav_route(current_system="LHS 215", nav_route_path=tmp_path)
            self.assertEqual(parsed1["current_hop_index"], 1)
            self.assertEqual(parsed1["remaining_jumps"], 2)
            self.assertEqual(parsed1["remaining_ly"], 21.0)
        finally:
            os.unlink(tmp_path)

        # Carrier POI detection
        self.assertFalse(ext._has_carrier_poi_or_config({}, {}))
        self.assertTrue(
            ext._has_carrier_poi_or_config(
                {
                    "known_pois": {
                        "poi_1": {
                            "name": "LONE WOLF",
                            "callsign": "T9J-44F",
                            "aliases": ["my carrier", "fleet carrier"],
                        }
                    }
                },
                {},
            )
        )

    def test_expanded_synth_npc_pools_and_new_ships(self):
        pools = _ambient_mod._SYNTH_NPC_POOLS
        expected_buckets = {
            "extraction_refinery",
            "high_tech_industrial",
            "tourism_service",
            "agriculture_colony",
            "military_high_sec",
            "anarchy_low_sec",
            "deep_space",
            "default",
        }
        self.assertEqual(set(pools.keys()), expected_buckets)

        all_ships = {entry[0] for bucket in pools.values() for entry in bucket}
        for new_ship in (
            "Panther Clipper",
            "Lynx Highliner",
            "Caspian Explorer",
            "Type-11 Prospector",
            "Kestrel Mark II",
            "Cobra Mark V",
            "Corsair",
            "Mandalay",
            "Type-8 Transporter",
            "Python Mark II",
        ):
            self.assertIn(new_ship, all_ships)

        contexts = [
            {"economy": "Extraction", "security": "Medium"},
            {"economy": "High Tech", "security": "Medium"},
            {"economy": "Tourism", "security": "High"},
            {"economy": "Agriculture", "security": "Medium"},
            {"economy": "Military", "security": "High"},
            {"economy": "None", "security": "Anarchy"},
            {"economy": "", "security": "", "known_facilities": []},
            {"economy": "Colony", "security": "Medium"},
        ]
        for ctx in contexts:
            v = AmbientRadioEngine.synthesize_local_ship(ctx)
            self.assertTrue(v.get("ship_type"))
            self.assertTrue(v.get("role"))
            self.assertTrue(v.get("topic_hint"))
            self.assertTrue(v.get("pilot_name"))

        # recent_roles deduplication skips already-used roles
        default_roles = [entry[1] for entry in pools["default"]]
        exclude_all_but_one = default_roles[:-1]
        picked = AmbientRadioEngine.synthesize_local_ship(
            {"economy": "", "security": "Medium"},
            recent_roles=exclude_all_but_one,
        )
        self.assertEqual(picked["role"], default_roles[-1])

        prompt = AmbientRadioEngine.build_npc_chatter_prompt(picked, {"star_system": "Lave"})
        self.assertIn(picked["topic_hint"], prompt)

    def test_economy_tts_chunk_splitting_and_lookahead_pipeline(self):
        import asyncio
        from core.engine import SolenethEngine

        # 1. Short text stays a single chunk
        short = "Docking clearance granted, Pad 14."
        self.assertEqual(SolenethEngine._split_economy_tts_chunks(short), [short])

        # 2. Long multi-sentence text splits Sentence 1 fast (<=160) and groups remainder into <=340-char chunks
        long_text = (
            "Course plotted through the outer corridor to Colonia, Commander. "
            + "Jumping through three scoopable K-class systems before reaching the first neutron star boost waypoint. "
            + "Fuel scoop is primed and ready for thermal grazing on arrival. "
            + "Shields are holding steady and all navigation beacons are synced to the Phone Link bridge. "
            + "Let me know if you want to divert for high-value terraformables along the corridor."
        )
        chunks = SolenethEngine._split_economy_tts_chunks(long_text)
        self.assertGreaterEqual(len(chunks), 2)
        self.assertEqual(chunks[0], "Course plotted through the outer corridor to Colonia, Commander.")
        self.assertLessEqual(len(chunks[0]), 160)
        for c in chunks[1:]:
            self.assertLessEqual(len(c), 340)

        # Short opening sentence splits alone when followed by a long sentence (> 180 total)
        short_open = "Roger that. " + ("B" * 175) + "."
        self.assertEqual(SolenethEngine._split_economy_tts_chunks(short_open)[0], "Roger that.")

        # 3. Look-ahead prefetch delivers Chunk 0 PCM before Chunk 1 completes, in strict order
        async def _run_lookahead():
            eng = SolenethEngine.__new__(SolenethEngine)
            eng.is_running = True
            eng._kill_playback_flag = False
            eng._text_queue = asyncio.Queue()
            eng.get_voice_pace = lambda: "natural"
            eng._resolve_active_feature_tag = lambda ft=None: ft or "game_ptt_copilot"
            eng._extract_pcm_24k_from_audio_bytes = lambda raw: raw
            eng._handle_tts_failure = lambda *a, **kw: None

            chunk1_gate = asyncio.Event()
            seen_chunks = []
            delivered_pcms = []
            order_log = []

            async def _fake_generate_content(model=None, contents=None, config=None):
                txt = contents.parts[0].text
                idx = len(seen_chunks)
                seen_chunks.append(txt)
                order_log.append(f"gen_start:{idx}")
                if idx == 1:
                    await chunk1_gate.wait()
                order_log.append(f"gen_done:{idx}")
                pcm = f"PCM{idx}|".encode("ascii")
                return SimpleNamespace(
                    candidates=[SimpleNamespace(content=SimpleNamespace(parts=[SimpleNamespace(inline_data=SimpleNamespace(data=pcm))]))]
                )

            fake_client = SimpleNamespace(
                aio=SimpleNamespace(models=SimpleNamespace(generate_content=_fake_generate_content))
            )

            def _on_pcm(b: bytes):
                order_log.append(f"play:{b.decode('ascii')}")
                delivered_pcms.append(b)
                if b == b"PCM0|":
                    # Chunk 0 played before Chunk 1 finished! Now release Chunk 1.
                    self.assertNotIn("gen_done:1", order_log)
                    chunk1_gate.set()

            await eng._stream_synthesize_speech_unlocked(
                text=long_text,
                tts_engine="gemini-3.8-flash-tts",
                voice_name="Sulafat",
                client=fake_client,
                on_pcm_chunk=_on_pcm,
                allow_when_stopped=True,
            )
            self.assertEqual(len(seen_chunks), len(chunks))
            self.assertEqual(b"".join(delivered_pcms), b"".join(f"PCM{i}|".encode("ascii") for i in range(len(chunks))))
            self.assertLess(order_log.index("play:PCM0|"), order_log.index("gen_done:1"))

            # 4. Cancellation via stop_event cleanly cancels prefetched Chunk 1 task
            stop_ev = asyncio.Event()
            cancelled_flag = {"cancelled": False}
            call_num = {"n": 0}

            async def _fake_cancel_gen(model=None, contents=None, config=None):
                n = call_num["n"]
                call_num["n"] += 1
                if n == 1:
                    try:
                        await asyncio.sleep(5.0)
                    except asyncio.CancelledError:
                        cancelled_flag["cancelled"] = True
                        raise
                return SimpleNamespace(
                    candidates=[SimpleNamespace(content=SimpleNamespace(parts=[SimpleNamespace(inline_data=SimpleNamespace(data=b"PCM0|"))]))]
                )

            fake_client_cancel = SimpleNamespace(
                aio=SimpleNamespace(models=SimpleNamespace(generate_content=_fake_cancel_gen))
            )
            await eng._stream_synthesize_speech_unlocked(
                text=long_text,
                tts_engine="gemini-3.8-flash-tts",
                voice_name="Sulafat",
                client=fake_client_cancel,
                on_pcm_chunk=lambda b: stop_ev.set(),
                stop_event=stop_ev,
                allow_when_stopped=True,
            )
            self.assertTrue(cancelled_flag["cancelled"])

        asyncio.run(_run_lookahead())

    def test_instant_recenter_request_docking_granted_denied_and_unconfirmed(self):
        from unittest.mock import MagicMock, patch
        from core.telemetry.base import NoOpTelemetryAdapter
        from core.game_nav import UniversalGameNavigator
        from core.game_macro_runner import resolve_ui_task_telemetry_config

        # 1. Payload retention in BaseTelemetryAdapter
        adapter = NoOpTelemetryAdapter("elite_dangerous_64")
        t0 = time.monotonic()
        adapter.record_event_timestamp("DockingGranted", {"LandingPad": 14, "StationName": "Jameson Memorial"})
        ev_match = adapter.get_event_since(["DockingGranted"], t0)
        self.assertIsNotNone(ev_match)
        self.assertEqual(ev_match[0], "dockinggranted")
        self.assertEqual(ev_match[1]["LandingPad"], 14)

        # 2. resolve_ui_task_telemetry_config extracts instant docking hooks & all-stop key
        prof = {
            "module_id": "elite_dangerous",
            "autodock_enabled": True,
            "keybinds": {
                "nav panel": {"key": "1", "modifiers": []},
                "all stop": {"key": "x", "modifiers": []},
            },
        }
        tel_cfg = resolve_ui_task_telemetry_config("Request Docking", prof, telemetry_adapter=adapter)
        self.assertTrue(tel_cfg["instant_cleanup_before_verify"])
        self.assertEqual(tel_cfg["default_cleanup_keys"], ["1"])
        self.assertEqual(tel_cfg["instant_post_keys"], ["x"])
        self.assertIsNotNone(tel_cfg["deny_event_check"])

        learned = {"actions": [{"action": "KEYS", "keys": ["space"], "wait_ms": 200}], "cleanup_keys": ["1"]}

        # 3a. Granted flow: Space -> 1 -> x happen immediately BEFORE DockingGranted arrives; 0 Vision calls
        adapter_granted = NoOpTelemetryAdapter("elite_dangerous_64")
        cfg_granted = resolve_ui_task_telemetry_config("Request Docking", prof, telemetry_adapter=adapter_granted)
        vision_mock = MagicMock()
        nav = UniversalGameNavigator(client=vision_mock, target_process="")
        nav.capture_viewport = lambda: (b"png", 1920, 1080)
        nav._call_vision_json = vision_mock

        sent_keys = []

        def _fake_key_granted(k, duration_sec=0.05):
            sent_keys.append(k)
            if k == "x":
                # Emit DockingGranted AFTER cleanup ("1") and throttle zero ("x") already ran!
                def _emit():
                    time.sleep(0.08)
                    adapter_granted.record_event_timestamp(
                        "DockingGranted",
                        {"LandingPad": 14, "StationName": "Jameson Memorial"},
                    )
                threading.Thread(target=_emit, daemon=True).start()
            return True

        with patch("core.game_nav.send_directinput_key", side_effect=_fake_key_granted), \
             patch("tools.os_controls.focus_window", return_value=True):
            res_granted = nav.complete_ui_task(
                goal="Request Docking",
                learned_recipe=learned,
                verify_event_check=cfg_granted["verify_event_check"],
                deny_event_check=cfg_granted["deny_event_check"],
                default_cleanup_keys=cfg_granted["default_cleanup_keys"],
                instant_cleanup_before_verify=cfg_granted["instant_cleanup_before_verify"],
                instant_post_keys=cfg_granted["instant_post_keys"],
                verify_event_wait_ms=1000,
            )

        self.assertEqual(sent_keys, ["space", "1", "x"])
        self.assertEqual(res_granted["status"], "verified_done")
        self.assertTrue(res_granted["instant_post_keys_ran"])
        self.assertIn("Pad 14", res_granted["message"])
        vision_mock.assert_not_called()

        # 3b. Denied flow: DockingDenied(Reason="TooFar") returns status="denied" with reason
        adapter_denied = NoOpTelemetryAdapter("elite_dangerous_64")
        cfg_denied = resolve_ui_task_telemetry_config("Request Docking", prof, telemetry_adapter=adapter_denied)
        sent_keys_d = []

        def _fake_key_denied(k, duration_sec=0.05):
            sent_keys_d.append(k)
            if k == "x":
                def _emit():
                    time.sleep(0.06)
                    adapter_denied.record_event_timestamp(
                        "DockingDenied",
                        {"Reason": "TooFar", "StationName": "Jameson Memorial"},
                    )
                threading.Thread(target=_emit, daemon=True).start()
            return True

        with patch("core.game_nav.send_directinput_key", side_effect=_fake_key_denied), \
             patch("tools.os_controls.focus_window", return_value=True):
            res_denied = nav.complete_ui_task(
                goal="Request Docking",
                learned_recipe=learned,
                verify_event_check=cfg_denied["verify_event_check"],
                deny_event_check=cfg_denied["deny_event_check"],
                default_cleanup_keys=cfg_denied["default_cleanup_keys"],
                instant_cleanup_before_verify=cfg_denied["instant_cleanup_before_verify"],
                instant_post_keys=cfg_denied["instant_post_keys"],
                verify_event_wait_ms=1000,
            )

        self.assertEqual(sent_keys_d, ["space", "1", "x"])
        self.assertEqual(res_denied["status"], "denied")
        self.assertEqual(res_denied["deny_reason"], "TooFar")
        self.assertIn("TooFar", res_denied["message"])
        vision_mock.assert_not_called()

        # 3c. Unconfirmed flow: no Flight Control response -> status="unconfirmed", 0 Vision calls
        adapter_none = NoOpTelemetryAdapter("elite_dangerous_64")
        cfg_none = resolve_ui_task_telemetry_config("Request Docking", prof, telemetry_adapter=adapter_none)
        with patch("core.game_nav.send_directinput_key", return_value=True), \
             patch("tools.os_controls.focus_window", return_value=True):
            res_none = nav.complete_ui_task(
                goal="Request Docking",
                learned_recipe=learned,
                verify_event_check=cfg_none["verify_event_check"],
                deny_event_check=cfg_none["deny_event_check"],
                default_cleanup_keys=cfg_none["default_cleanup_keys"],
                instant_cleanup_before_verify=cfg_none["instant_cleanup_before_verify"],
                instant_post_keys=cfg_none["instant_post_keys"],
                verify_event_wait_ms=150,
            )
        self.assertEqual(res_none["status"], "unconfirmed")
        vision_mock.assert_not_called()

    def test_caspian_6x_boost_and_spansh_csv_json_import(self):
        import tempfile
        import os

        plotter_mod = load_bundled_submodule("elite_dangerous", "plotter")
        ElitePlotterManager = plotter_mod.ElitePlotterManager

        captured_params = []

        def _fake_http(method, url, payload=None, timeout=10.0):
            captured_params.append(url)
            if "/api/route" in url:
                return 200, {
                    "status": "ok",
                    "result": {
                        "system_jumps": [
                            {"system": "Sol", "distance_jumped": 0.0, "distance_left": 450.0, "neutron_star": False, "jumps": 0},
                            {"system": "Jackson's Lighthouse", "distance_jumped": 450.0, "distance_left": 0.0, "neutron_star": True, "jumps": 1},
                        ]
                    },
                }
            return 200, {}

        with tempfile.NamedTemporaryFile(suffix=".json", delete=False) as tf:
            state_path = tf.name
        try:
            pm = ElitePlotterManager(state_path=state_path, clipboard_fn=lambda s: True, http_fn=_fake_http)

            # 1. Caspian Explorer -> supercharge_multiplier=6
            pm.sync_telemetry_from_state({"star_system": "Sol", "max_jump_range": 80.0, "ship_type": "explorer_nx", "ship_name": "Caspian Explorer"})
            res_casp = pm.plot_neutron_route("Colonia")
            self.assertTrue(res_casp["success"])
            self.assertEqual(res_casp["route"]["query_params"]["supercharge_multiplier"], 6)

            # 2. Anaconda -> supercharge_multiplier=4
            pm.sync_telemetry_from_state({"star_system": "Sol", "max_jump_range": 65.0, "ship_type": "Anaconda", "ship_name": "Explorer One"})
            res_ana = pm.plot_neutron_route("Colonia")
            self.assertTrue(res_ana["success"])
            self.assertEqual(res_ana["route"]["query_params"]["supercharge_multiplier"], 4)

            # 3. Import Spansh CSV
            csv_text = (
                '"System Name","Distance To Arrival","Distance Remaining","Neutron Star","Jumps"\n'
                '"Sol","0","500","No","0"\n'
                '"Jackson\'s Lighthouse","120.5","379.5","Yes","1"\n'
                '"Colonia","379.5","0","No","1"\n'
            )
            imp_csv = pm.import_spansh_neutron_route(csv_text, filename="spansh_route.csv")
            self.assertTrue(imp_csv["success"])
            self.assertEqual(imp_csv["hops_count"], 3)
            self.assertEqual(imp_csv["destination"], "Colonia")
            self.assertTrue(imp_csv["route"]["hops"][1]["is_neutron"])

            # 4. Import Spansh JSON
            json_text = (
                '{"result": {"distance": 620.0, "system_jumps": ['
                '{"system": "Wolf 25", "distance_jumped": 0, "distance_left": 620.0, "neutron_star": false, "jumps": 0},'
                '{"system": "Any Na", "distance_jumped": 620.0, "distance_left": 0.0, "neutron_star": true, "jumps": 1}'
                ']}}'
            )
            imp_json = pm.import_spansh_neutron_route(json_text, filename="spansh_route.json")
            self.assertTrue(imp_json["success"])
            self.assertEqual(imp_json["hops_count"], 2)
            self.assertEqual(imp_json["destination"], "Any Na")
            self.assertTrue(imp_json["route"]["hops"][1]["is_neutron"])
        finally:
            if os.path.exists(state_path):
                os.unlink(state_path)

    def test_station_pad_ranges_and_event_expiry_pruning(self):
        from core.game_extensions import load_bundled_extension

        # 1. Pad ranges by facility type & no hardcoded "Pad 4"
        self.assertEqual(AmbientRadioEngine._resolve_station_pad_range("Outpost", "Small Hub"), (1, 4))
        self.assertEqual(AmbientRadioEngine._resolve_station_pad_range("FleetCarrier", "Lone Wolf"), (1, 16))
        self.assertEqual(AmbientRadioEngine._resolve_station_pad_range("Orbis Starport", "Jameson Memorial"), (1, 45))
        self.assertEqual(AmbientRadioEngine._resolve_station_pad_range("OnFootSettlement", "Farm"), (1, 2))

        for _ in range(15):
            outpost_pad = AmbientRadioEngine._pick_valid_pad("Outpost", "Small Hub")
            self.assertTrue(1 <= outpost_pad <= 4)

        topic_pad12 = AmbientRadioEngine._pick_role_slice_topic("Shipyard Chief", pad_num=12)
        if "Pad " in topic_pad12:
            self.assertIn("Pad 12", topic_pad12)
            self.assertNotIn("Pad 4", topic_pad12)

        st_prompt = AmbientRadioEngine.build_station_chatter_prompt(
            {"station_name": "Mini Outpost", "station_type": "Outpost", "star_system": "Lave", "pad_num": 2}
        )
        self.assertIn("Pads 1-4", st_prompt)
        self.assertIn("Pad 2", st_prompt)

        # 2. Community Goal & Seasonal Event expiry pruning
        ext = load_bundled_extension("elite_dangerous")
        ext.on_telemetry_event(
            "elite_dangerous_64",
            "CommunityGoal",
            {
                "event": "CommunityGoal",
                "CurrentGoals": [
                    {
                        "CGID": 901,
                        "Title": "Expired CG",
                        "SystemName": "Sol",
                        "MarketName": "Galileo",
                        "Expiry": "2026-12-01T00:00:00Z",
                        "PlayerContribution": 100,
                    },
                    {
                        "CGID": 902,
                        "Title": "Active CG",
                        "SystemName": "Lave",
                        "MarketName": "Lave Station",
                        "Expiry": "2027-01-15T00:00:00Z",
                        "PlayerContribution": 250,
                    },
                ],
            },
            {},
        )
        prof = {
            "active_events": [
                {"title": "Sandra's Delivery", "completed": 4, "total": 6, "expires_at": "2027-01-07T07:00:00Z"},
            ],
            "copilot_log": [
                {"id": "ev_1", "summary": "Sandra's Delivery 4/6", "expires_at": "2027-01-07T07:00:00Z"},
                {"id": "ev_keep", "summary": "Permanent discovery"},
            ],
        }

        # Before 2027-01-07: Expired CG (901) is pruned, Active CG (902) + Sandra's Delivery stay
        before_ts = ext._parse_iso_expiry_ts("2026-12-08T12:00:00Z")
        ext.prune_expired_events(prof, now_ts=before_ts)
        self.assertNotIn("901", ext._community_goals)
        self.assertIn("902", ext._community_goals)
        self.assertEqual(len(prof["active_events"]), 1)
        summary = ext.get_active_events_summary(prof, now_ts=before_ts)
        self.assertIn("Sandra's Delivery (4/6 complete)", summary)
        self.assertIn("Active CG", summary)

        # After 2027-01-08: Sandra's Delivery is purged from active_events and copilot_log
        after_ts = ext._parse_iso_expiry_ts("2027-01-08T00:00:00Z")
        pruned = ext.prune_expired_events(prof, now_ts=after_ts)
        self.assertGreaterEqual(pruned, 2)
        self.assertEqual(prof["active_events"], [])
        self.assertEqual(len(prof["copilot_log"]), 1)
        self.assertEqual(prof["copilot_log"][0]["id"], "ev_keep")

    def test_voice_next_hop_fast_path(self):
        from core.game_engine import GameEngine

        routed_calls = []
        routed_event = threading.Event()

        class _FakePlotter:
            def __init__(self):
                self.synced_states = []
                self.next_system = "Jackson's Lighthouse"

            def sync_telemetry_from_state(self, state):
                self.synced_states.append(dict(state))

            def copy_next_hop(self, route_type=None):
                if self.next_system:
                    return {"success": True, "system": self.next_system, "route_type": route_type or "neutron"}
                return {"success": False, "error": "No active route loaded."}

        class _FakeAdapter:
            def __init__(self):
                self.live_state = {"star_system": "Sol", "user_nav_route": {"active": False}}

            def get_live_state(self):
                return dict(self.live_state)

        class _FakeManager:
            def __init__(self):
                self.data = {"active_profile": "elite_dangerous_64"}
                self.ed_plotter = _FakePlotter()
                self.active_telemetry_adapter = _FakeAdapter()
                self.vision_client = None
                self.triggered_macros = []

            def is_game_mode_active(self):
                return True

            def get_input_mode(self, game_id):
                return "full_control"

            def get_confirmation_level(self):
                return "verbose"

            def get_profile(self, game_id):
                return {"display_name": "Elite Dangerous", "process_name": "EliteDangerous64.exe", "keybinds": {}}

            def trigger_action(self, phrase, vision_client=None, model_endpoint=None):
                self.triggered_macros.append(phrase)
                return {"status": "executed", "action": "TargetNextRouteSystem", "ack": "Target next route system."}

        class _FakeNavigator:
            def __init__(self, **kwargs):
                self.kwargs = kwargs

            def search_and_route_destination(self, destination_name=""):
                routed_calls.append(destination_name)
                routed_event.set()
                return {"status": "success", "message": f"Plotted {destination_name}"}

        ge = GameEngine.__new__(GameEngine)
        ge.manager = _FakeManager()
        ge.engine = None

        with patch("core.game_nav.GameNavigator", _FakeNavigator):
            for phrase in ("Next Hop", "Soleneth, plot next hop", "Plot next jump"):
                routed_event.clear()
                res = ge.intercept_voice_turn(phrase, agent_name="Soleneth")
                self.assertTrue(res.handled, f"Expected handled=True for '{phrase}'")
                self.assertEqual(res.action_type, "plot_next_hop")
                self.assertTrue(res.skip_llm)
                self.assertTrue(routed_event.wait(timeout=2.0), f"Timed out waiting for route thread on '{phrase}'")
                self.assertEqual(routed_calls[-1], "Jackson's Lighthouse")

            # Bare "Next jump" must NOT hijack TargetNextRouteSystem macro dispatch
            before_macro_count = len(ge.manager.triggered_macros)
            res_jump = ge.intercept_voice_turn("Next jump", agent_name="Soleneth")
            self.assertTrue(res_jump.handled)
            self.assertEqual(res_jump.action_type, "fast_path_macro")
            self.assertEqual(len(ge.manager.triggered_macros), before_macro_count + 1)
            self.assertEqual(ge.manager.triggered_macros[-1], "next jump")

            # No external route + no in-game NavRoute -> no_route
            ge.manager.ed_plotter.next_system = ""
            res_none = ge.intercept_voice_turn("Next Hop", agent_name="Soleneth")
            self.assertTrue(res_none.handled)
            self.assertEqual(res_none.action_type, "plot_next_hop")
            self.assertEqual(res_none.details.get("status"), "no_route")

            # No external route + active in-game NavRoute -> in_game_route_only
            ge.manager.active_telemetry_adapter.live_state["user_nav_route"] = {
                "active": True,
                "next_hop": "Swoilz LI-N a6-3",
            }
            res_ingame = ge.intercept_voice_turn("Next Hop", agent_name="Soleneth")
            self.assertTrue(res_ingame.handled)
            self.assertEqual(res_ingame.action_type, "plot_next_hop")
            self.assertEqual(res_ingame.details.get("status"), "in_game_route_only")
            self.assertEqual(res_ingame.details.get("next_hop"), "Swoilz LI-N a6-3")

    def test_ship_swap_fuel_glitch_emergency_drop_stored_modules_and_bio_humanizer(self):
        import json
        import tempfile
        import os
        from core.telemetry.declarative import DeclarativeFileTelemetryAdapter
        from core.game_triggers import CompanionChitChatManager
        from core.game_extensions import load_bundled_extension

        # 1. Ship-swap fuel_capacity change suppresses transient FuelLevel threshold alert for 6s
        with tempfile.TemporaryDirectory() as tmpdir:
            status_path = os.path.join(tmpdir, "Status.json")
            with open(status_path, "w", encoding="utf-8") as fh:
                json.dump({"Flags": 0, "Fuel": {"FuelMain": 16.0}}, fh)

            prof = {
                "telemetry": {
                    "dir": tmpdir,
                    "status_file": "Status.json",
                    "journal_glob": os.path.join(tmpdir, "Journal.*.log"),
                    "initial_state": {"fuel_main": 16.0, "fuel_capacity": 16.0, "fuel_pct": 100.0},
                    "status_fields": {"fuel_main": "Fuel.FuelMain"},
                    "computed_ratios": {
                        "fuel_pct": {"numerator": "fuel_main", "denominator": "fuel_capacity", "scale": 100.0}
                    },
                    "threshold_events": [
                        {"event": "FuelLevel", "state_field": "fuel_pct", "below": 25}
                    ],
                }
            }
            adapter = DeclarativeFileTelemetryAdapter("elite_dangerous_64", profile=prof, journal_dir=tmpdir)
            fired_events = []
            adapter.on_event = lambda ev_name, raw_ev, st: fired_events.append((ev_name, st.get("fuel_pct")))

            # Initial poll at 16/16 = 100% (records baseline denominator 16.0)
            adapter._poll_status_file()
            self.assertEqual([e for e in fired_events if e[0] == "FuelLevel"], [])

            # Swap to Caspian Explorer (capacity jumps to 128.0 while Status.json still says 16.0t = 12.5%)
            adapter.state["fuel_capacity"] = 128.0
            with open(status_path, "w", encoding="utf-8") as fh:
                json.dump({"Flags": 1, "Fuel": {"FuelMain": 16.0}}, fh)
            adapter._poll_status_file()
            self.assertEqual([e for e in fired_events if e[0] == "FuelLevel"], [])

            # Once grace window passes (>6s), real low fuel triggers normally
            den, chg_ts = adapter._last_ratio_denominators["fuel_pct"]
            adapter._last_ratio_denominators["fuel_pct"] = (den, chg_ts - 10.0)
            with open(status_path, "w", encoding="utf-8") as fh:
                json.dump({"Flags": 2, "Fuel": {"FuelMain": 15.0}}, fh)
            adapter._poll_status_file()
            self.assertEqual(len([e for e in fired_events if e[0] == "FuelLevel"]), 1)

        # 2. Emergency SupercruiseExit (BodyType='Star') & Interdiction enrichment
        class _FakeGM:
            def get_profile(self, gid):
                return {}

        mgr = CompanionChitChatManager.__new__(CompanionChitChatManager)
        mgr.game_manager = _FakeGM()
        mgr._lock = threading.Lock()
        mgr._visited_locations = set()
        mgr._last_interdicted_ts = {}
        mgr._last_hazard_ts = {}

        is_em, reason = mgr._detect_emergency_drop(
            "elite_dangerous_64",
            "SupercruiseExit",
            {"Body": "Praea Euq JF-A b10 A", "BodyType": "Star"},
            {},
        )
        self.assertTrue(is_em)
        self.assertEqual(reason, "star_exclusion")

        star_ctx = mgr._enrich_event_context(
            "SupercruiseExit",
            {"Body": "Praea Euq JF-A b10 A", "BodyType": "Star", "StarSystem": "Praea Euq JF-A b10"},
            {},
            emergency_drop_reason=reason,
        )
        self.assertIn("EMERGENCY DROP", star_ctx)
        self.assertIn("NOT a smooth drop", star_ctx)

        inter_ctx = mgr._enrich_event_context(
            "Interdicted",
            {"Submitted": False, "Interdictor": "Dread Pirate", "Faction": "Kumo Crew"},
            {},
        )
        self.assertIn("FORCED EMERGENCY PULL OUT", inter_ctx)
        self.assertIn("Dread Pirate", inter_ctx)

        # 3. StoredModules live capture + cache persistence
        with tempfile.TemporaryDirectory() as tmpdir:
            ext = load_bundled_extension("elite_dangerous")
            cache_path = os.path.join(tmpdir, "stored_mods.json")
            ext._stored_modules_cache_path = cache_path
            ext._live_stored_modules = None
            ext._profile_extras_cache.clear()
            ext.on_telemetry_event(
                "elite_dangerous_64",
                "StoredModules",
                {
                    "event": "StoredModules",
                    "Items": [
                        {
                            "Name": "$int_fsd_overcharge_size5_class5_name;",
                            "Name_Localised": "5A FSD (SCO)",
                            "StarSystem": "Shinrarta Dezhra",
                            "StationName": "Jameson Memorial",
                            "EngineerModifications": "FSD_LongRange",
                            "Level": 5,
                            "Hot": False,
                        }
                    ],
                },
                {},
            )
            self.assertTrue(os.path.exists(cache_path))
            extras = ext._get_profile_extras("elite_dangerous_64", None)
            self.assertEqual(len(extras["ed_stored_modules"]), 1)
            self.assertEqual(extras["ed_stored_modules"][0]["name"], "5A FSD (SCO)")

        # 4. Exobiology raw Codex / code humanizer
        _humanize = _intel_mod._humanize_bio_name
        self.assertEqual(_humanize("$Codex_Ent_Stratum_07_Name;"), "Stratum")
        self.assertEqual(_humanize("$Codex_Ent_Frutexa_Genus_Name;"), "Frutexa")
        self.assertEqual(_humanize("ex_bacterium_03"), "Bacterium")
        self.assertEqual(_humanize("Tussock"), "Tussock")

    def test_chatter_voice_toggles_and_panel_dispatch_actions(self):
        from core.game_engine import GameEngine

        class _FakeExt:
            def applies_to_game(self, gid):
                return gid == "elite_dangerous_64"

            def get_callout_toggles(self):
                return [
                    {"key": "exobiology", "label": "Exobiology", "default": True},
                    {"key": "fss_bio_predictor", "label": "FSS", "default": True},
                    {"key": "mining_prospector", "label": "Mining", "default": True},
                    {"key": "bgs_powerplay", "label": "BGS", "default": False},
                ]

        class _FakeMgr:
            def __init__(self):
                self.data = {"active_profile": "elite_dangerous_64"}
                self.profile = {
                    "chitchat_frequency": "occasional",
                    "chitchat_screen_peek": False,
                    "chitchat_ship_scan": False,
                    "ambient_radio": {"frequency": "moderate", "station_enabled": True, "npc_enabled": True, "carrier_enabled": True, "bandpass_filter": True},
                    "module_callouts": {"exobiology": True, "fss_bio_predictor": True, "mining_prospector": True, "bgs_powerplay": False},
                }

            def get_profile(self, gid):
                return self.profile if gid == "elite_dangerous_64" else None

            def is_game_mode_active(self):
                return False

            def get_chitchat_settings(self, gid):
                return {
                    "frequency": self.profile["chitchat_frequency"],
                    "screen_peek": self.profile["chitchat_screen_peek"],
                    "allow_profanity": False,
                    "emotive_voice": False,
                    "topic_jokes": False,
                    "topic_facts": True,
                    "topic_relevant": True,
                    "chat_local": False,
                    "chat_system": False,
                    "chat_npc": False,
                    "ship_scan": self.profile["chitchat_ship_scan"],
                    "chat_squadron": True,
                    "chat_player": True,
                    "chat_translate": True,
                }

            def set_chitchat_settings(self, gid, **kwargs):
                self.profile["chitchat_frequency"] = kwargs.get("frequency", "off")
                self.profile["chitchat_screen_peek"] = bool(kwargs.get("screen_peek", False))
                self.profile["chitchat_ship_scan"] = bool(kwargs.get("ship_scan", False))
                return {"success": True, **self.get_chitchat_settings(gid)}

            def get_ambient_radio_settings(self, gid):
                return dict(self.profile["ambient_radio"])

            def set_ambient_radio_settings(self, gid, **kwargs):
                for k, v in kwargs.items():
                    if v is not None:
                        self.profile["ambient_radio"][k] = v
                return {"success": True, **self.profile["ambient_radio"]}

            def get_module_callout_settings(self, gid, schema=None):
                return dict(self.profile["module_callouts"])

            def set_module_callout_settings(self, gid, settings=None, schema=None):
                for k, v in (settings or {}).items():
                    self.profile["module_callouts"][k] = bool(v)
                return {"success": True, "settings": dict(self.profile["module_callouts"])}

        # 1. Zero-LLM voice toggles
        ge = GameEngine.__new__(GameEngine)
        ge.manager = _FakeMgr()
        ge.engine = SimpleNamespace(notify=lambda *a, **kw: None)
        ge.active_extensions = {"elite_dangerous": _FakeExt()}

        r_exo = ge.intercept_voice_turn("Exobiology callout off", agent_name="Soleneth")
        self.assertTrue(r_exo.handled and r_exo.skip_llm)
        self.assertEqual(r_exo.action_type, "chatter_setting_toggle")
        self.assertFalse(ge.manager.profile["module_callouts"]["exobiology"])

        r_all_off = ge.intercept_voice_turn("Callouts off", agent_name="Soleneth")
        self.assertTrue(r_all_off.handled)
        self.assertTrue(all(not v for v in ge.manager.profile["module_callouts"].values()))

        r_all_on = ge.intercept_voice_turn("Callouts on", agent_name="Soleneth")
        self.assertTrue(r_all_on.handled)
        self.assertTrue(all(v for v in ge.manager.profile["module_callouts"].values()))

        r_rad_off = ge.intercept_voice_turn("Ambient radio off", agent_name="Soleneth")
        self.assertTrue(r_rad_off.handled)
        self.assertEqual(ge.manager.profile["ambient_radio"]["frequency"], "off")
        r_rad_on = ge.intercept_voice_turn("Ambient radio on", agent_name="Soleneth")
        self.assertTrue(r_rad_on.handled)
        self.assertEqual(ge.manager.profile["ambient_radio"]["frequency"], "moderate")

        r_stn = ge.intercept_voice_turn("Station chatter off", agent_name="Soleneth")
        self.assertTrue(r_stn.handled)
        self.assertFalse(ge.manager.profile["ambient_radio"]["station_enabled"])

        r_peek = ge.intercept_voice_turn("Screen peek on", agent_name="Soleneth")
        self.assertTrue(r_peek.handled)
        self.assertTrue(ge.manager.profile["chitchat_screen_peek"])

        # 2. GuiBridge get_chatter_settings & update_chatter_settings actions
        gb = GuiBridge.__new__(GuiBridge)
        gb.game_mgr = ge.manager
        gb._engine = None
        gb._companion_server = None
        gb._is_shutting_down = False
        gb._js_event_queue = SimpleNamespace(put_nowait=lambda x: None)
        gb._ensure_js_dispatcher = lambda: None
        gb._get_active_extension_for_game = lambda gid: _FakeExt()

        snap = gb._handle_companion_action("get_chatter_settings", {})
        self.assertTrue(snap["ok"])
        self.assertEqual(snap["chitchat"]["frequency"], "occasional")
        self.assertEqual(snap["ambient_radio"]["frequency"], "moderate")
        self.assertEqual(len(snap["module_callouts"]["toggles"]), 4)

        upd = gb._handle_companion_action(
            "update_chatter_settings",
            {
                "chitchat": {"frequency": "chatty", "screen_peek": False},
                "ambient_radio": {"frequency": "busy", "npc_enabled": False},
                "module_callouts": {"exobiology": False, "bgs_powerplay": True},
            },
        )
        self.assertTrue(upd["ok"])
        self.assertEqual(upd["chitchat"]["frequency"], "chatty")
        self.assertFalse(upd["chitchat"]["screen_peek"])
        self.assertEqual(upd["ambient_radio"]["frequency"], "busy")
        self.assertFalse(upd["ambient_radio"]["npc_enabled"])
        self.assertFalse(upd["module_callouts"]["settings"]["exobiology"])
        self.assertTrue(upd["module_callouts"]["settings"]["bgs_powerplay"])

    def test_all_ed_ship_pad_sizes_loadgame_and_loadout(self):
        import json
        import os
        import tempfile
        from core.telemetry.declarative import DeclarativeFileTelemetryAdapter

        mod_path = os.path.join("assets", "game_modules", "elite_dangerous", "module.json")
        with open(mod_path, "r", encoding="utf-8") as fh:
            mod_cfg = json.load(fh)

        expected_pads = {
            # Small (17 keys / 15 unique ships)
            "adder": "S",
            "cobra_mkiii": "S",
            "cobramkiii": "S",
            "cobramkiv": "S",
            "cobramkv": "S",
            "diamondback": "S",
            "diamondbackxl": "S",
            "dolphin": "S",
            "eagle": "S",
            "empire_courier": "S",
            "empire_eagle": "S",
            "hauler": "S",
            "sidewinder": "S",
            "smallcombat01_nx": "S",
            "viper": "S",
            "viper_mkiv": "S",
            "vulture": "S",
            # Medium (21 keys)
            "asp": "M",
            "asp_scout": "M",
            "challenger": "M",
            "chieftain": "M",
            "corsair": "M",
            "crusader": "M",
            "federation_dropship": "M",
            "federation_dropship_mkii": "M",
            "federation_gunship": "M",
            "ferdelance": "M",
            "independant_trader": "M",
            "krait_light": "M",
            "krait_mkii": "M",
            "lakonminer": "M",
            "mamba": "M",
            "mandalay": "M",
            "mediumtransport01": "M",
            "python": "M",
            "python_nx": "M",
            "type6": "M",
            "type6_military": "M",
            "type8": "M",
            "typex": "M",
            "typex_2": "M",
            "typex_3": "M",
            # Large (14 keys)
            "anaconda": "L",
            "belugaliner": "L",
            "caspian": "L",
            "cutter": "L",
            "empire_trader": "L",
            "explorer_nx": "L",
            "federation_corvette": "L",
            "orca": "L",
            "panther_clipper": "L",
            "pantherlx": "L",
            "panthermkii": "L",
            "type7": "L",
            "type9": "L",
            "type9_military": "L",
        }

        tel_cfg = dict(mod_cfg["telemetry"])
        with tempfile.TemporaryDirectory() as tmpdir:
            adapter = DeclarativeFileTelemetryAdapter(
                "elite_dangerous_64",
                profile={"telemetry": tel_cfg},
                journal_dir=tmpdir,
            )
            for ship_code, want_pad in expected_pads.items():
                for ev_name in ("LoadGame", "Loadout"):
                    adapter._parse_event_line(
                        json.dumps({"event": ev_name, "Ship": ship_code, "ShipName": "TestShip"})
                    )
                    self.assertEqual(
                        adapter.state.get("ship_pad_size"),
                        want_pad,
                        f"{ev_name} pad mismatch for {ship_code}",
                    )
                    self.assertEqual(
                        adapter.state.get("needs_large_pad"),
                        (want_pad == "L"),
                        f"{ev_name} needs_large_pad mismatch for {ship_code}",
                    )

    def test_route_panels_resolve_1based_spansh_and_0based_user_route_index(self):
        import json
        import os
        import tempfile
        from core.game_extensions import load_bundled_submodule

        plotter_mod = load_bundled_submodule("elite_dangerous", "plotter")
        ElitePlotterManager = plotter_mod.ElitePlotterManager

        def _fake_http(method, url, payload, timeout):
            if "/route" in url:
                return 200, {
                    "status": "ok",
                    "result": {
                        "distance": 781.33,
                        "system_jumps": [
                            {"system": "Col 285 Sector SJ-Q d5-68", "distance_jumped": 0.0, "distance_left": 781.33, "neutron_star": False, "jumps": 0},
                            {"system": "PSR J1752-2806", "distance_jumped": 307.14, "distance_left": 474.19, "neutron_star": True, "jumps": 5},
                            {"system": "Col 359 Sector ZZ-P d5-13", "distance_jumped": 474.19, "distance_left": 0.0, "neutron_star": True, "jumps": 2},
                        ],
                    },
                }
            return 200, {}

        with tempfile.NamedTemporaryFile(suffix=".json", delete=False) as tf:
            state_path = tf.name
        try:
            pm = ElitePlotterManager(state_path=state_path, clipboard_fn=lambda s: True, http_fn=_fake_http)
            pm.sync_telemetry_from_state({"star_system": "Col 285 Sector SJ-Q d5-68", "max_jump_range": 75.58, "ship_type": "explorer_nx"})
            res = pm.plot_neutron_route("Col 359 Sector ZZ-P d5-13")
            self.assertTrue(res["success"])
            route = res["route"]
            # Backend stores 1-based current_hop_index=2 for hops[1], while status=='current' identifies PSR J1752-2806
            self.assertEqual(route["current_hop_index"], 2)
            self.assertEqual(route["hops"][1]["system"], "PSR J1752-2806")
            self.assertEqual(route["hops"][1]["status"], "current")
            self.assertEqual(res["next_hop"], "PSR J1752-2806")
        finally:
            if os.path.exists(state_path):
                os.unlink(state_path)

        # Ensure HUD, Bridge, and Phone Link all resolve via resolveRouteCurrentIndex(route)
        # instead of blindly indexing hops[route.current_hop_index]
        for fname in ("hud.html", "panel.html", "companion.html"):
            fpath = os.path.join("assets", "game_modules", "elite_dangerous", fname)
            with open(fpath, "r", encoding="utf-8") as fh:
                html = fh.read()
            self.assertIn("function resolveRouteCurrentIndex(route)", html, f"Missing helper in {fname}")
            self.assertIn("hops.findIndex((h) => h && h.status === ", html, f"Missing status lookup in {fname}")
            self.assertNotIn("hops[Number((route && route.current_hop_index)", html, f"Stale raw indexing in {fname}")
            self.assertNotIn("hops[Number(activeRoute.current_hop_index", html, f"Stale raw indexing in {fname}")
            self.assertNotIn("hops[Number(route.current_hop_index", html, f"Stale raw indexing in {fname}")
            self.assertIn("function computeRouteJumpStats(route, curIdx)", html, f"Missing jump stats helper in {fname}")

    def test_module_live_telemetry_override_and_tightened_next_hop_voice(self):
        import json
        import tempfile
        import os
        from core.telemetry.declarative import DeclarativeFileTelemetryAdapter
        from core.game_engine import GameEngine

        # 1. Stale profile telemetry rules must refresh from live module.json for module profiles
        with tempfile.TemporaryDirectory() as tmpdir:
            stale_prof = {
                "module_id": "elite_dangerous_64",
                "display_name": "Elite Dangerous",
                "telemetry": {
                    "adapter": "declarative",
                    "dir": tmpdir,
                    "event_handlers": [
                        {
                            "events": ["Loadout"],
                            "set_state": {"ship_type": "Ship"},
                            "derived_rules": [
                                {
                                    "source_state": "ship_type",
                                    "target_state": "ship_pad_size",
                                    "default": "M",
                                    "cases": [{"in": ["anaconda"], "value": "L"}],
                                }
                            ],
                        }
                    ],
                },
            }
            adapter = DeclarativeFileTelemetryAdapter("elite_dangerous_64", profile=stale_prof, journal_dir=tmpdir)
            self.assertEqual(adapter.telemetry_dir, tmpdir)
            adapter._parse_event_line(json.dumps({"event": "LoadGame", "Ship": "Explorer_NX", "ShipName": "Caspian"}))
            self.assertEqual(adapter.state.get("ship_pad_size"), "L")
            self.assertTrue(adapter.state.get("needs_large_pad"))

        # 2. Phonetic STT mishearing ("Next half.") & conversational phrases trigger only when route exists
        routed = []
        ev = threading.Event()

        class _Plotter:
            def __init__(self):
                self.next_sys = "PSR J1752-2806"

            def sync_telemetry_from_state(self, st):
                pass

            def copy_next_hop(self, rt=None):
                if self.next_sys:
                    return {"success": True, "system": self.next_sys}
                return {"success": False, "error": "No route."}

        class _Mgr:
            def __init__(self):
                self.data = {"active_profile": "elite_dangerous_64"}
                self.ed_plotter = _Plotter()
                self.active_telemetry_adapter = SimpleNamespace(get_live_state=lambda: {"star_system": "Sol"})
                self.vision_client = None

            def is_game_mode_active(self):
                return True

            def get_input_mode(self, gid):
                return "full_control"

            def get_confirmation_level(self):
                return "verbose"

            def get_profile(self, gid):
                return {"display_name": "Elite Dangerous", "process_name": "EliteDangerous64.exe", "keybinds": {}}

            def trigger_action(self, phrase, vision_client=None, model_endpoint=None):
                return {"status": "not_found"}

        class _Nav:
            def __init__(self, **kw):
                pass

            def search_and_route_destination(self, destination_name=""):
                routed.append(destination_name)
                ev.set()
                return {"status": "success"}

        ge = GameEngine.__new__(GameEngine)
        ge.manager = _Mgr()
        ge.engine = None

        with patch("core.game_nav.GameNavigator", _Nav):
            for utter in (
                "Next half.",
                "Next system on route",
                "Set course for the next hop.",
                "Plot to the next system please.",
            ):
                ev.clear()
                res = ge.intercept_voice_turn(utter, agent_name="Soleneth")
                self.assertTrue(res.handled, f"Expected handled for '{utter}'")
                self.assertEqual(res.action_type, "plot_next_hop")
                self.assertTrue(ev.wait(timeout=2.0), f"Timed out on '{utter}'")
                self.assertEqual(routed[-1], "PSR J1752-2806")

            # Multi-clause conversational speech mentioning "next hop" must pass through to the LLM
            res_conv = ge.intercept_voice_turn(
                "No, we're not going there. We are using the Neutron Superhighway to the last location. So we need the next hop.",
                agent_name="Soleneth",
            )
            self.assertFalse(res_conv.handled)

            # Without active plotter route, phonetic "Next half." must NOT hijack unrelated speech
            ge.manager.ed_plotter.next_sys = ""
            res_no = ge.intercept_voice_turn("Next half.", agent_name="Soleneth")
            self.assertFalse(res_no.handled)
            # Explicit "Next system on route" still routes to handler (reporting no route)
            res_explicit = ge.intercept_voice_turn("Next system on route", agent_name="Soleneth")
            self.assertTrue(res_explicit.handled)
            self.assertEqual(res_explicit.action_type, "plot_next_hop")

        # 3. Verify both UniversalGameNavigator and GameNavigator expose is_map_screen & check_is_map_explicit
        from core.game_nav import UniversalGameNavigator, GameNavigator
        self.assertTrue(hasattr(UniversalGameNavigator, "is_map_screen"))
        self.assertTrue(hasattr(UniversalGameNavigator, "check_is_map_explicit"))
        self.assertTrue(hasattr(GameNavigator, "is_map_screen"))
        self.assertTrue(hasattr(GameNavigator, "check_is_map_explicit"))

        # 4. Verify _get_active_plotter_route_summary exposes next_hop for LLM tools
        from tools.game_tools import _get_active_plotter_route_summary
        fake_gm = SimpleNamespace(
            ed_plotter=SimpleNamespace(
                get_snapshot=lambda: {
                    "active_route_type": "neutron",
                    "active_route_label": "Neutron Superhighway",
                    "active_next_hop": {"system": "PSR J1752-2806"},
                    "routes": {
                        "neutron": {
                            "destination_system": "Stuemeae FG-Y d7561",
                            "remaining_ly": 25492.4,
                            "total_jumps": 83,
                        }
                    },
                }
            )
        )
        summary = _get_active_plotter_route_summary(fake_gm)
        self.assertIsNotNone(summary)
        self.assertEqual(summary["next_hop"], "PSR J1752-2806")
        self.assertEqual(summary["destination_system"], "Stuemeae FG-Y d7561")

    def test_per_game_plotter_next_hop_bind_and_hotkey_slot(self):
        """Per-game Plotter Next Hop binds persist per game, map to HotkeyManager, and exist in UI."""
        from pathlib import Path
        import tempfile
        from core.game_manager import GameManager
        from core.hotkey_manager import HotkeyManager

        with tempfile.TemporaryDirectory() as tmpdir:
            games_dir = Path(tmpdir) / "games"
            games_dir.mkdir(parents=True, exist_ok=True)
            (games_dir / "elite_dangerous.json").write_text(
                '{"game_id": "elite_dangerous", "display_name": "Elite Dangerous"}',
                encoding="utf-8",
            )

            gm = GameManager(games_dir=str(games_dir))
            initial = gm.get_plotter_next_hop_bind("elite_dangerous")
            self.assertEqual(initial["hotkey"], "")
            self.assertEqual(initial["controller_binding"], "")

            saved = gm.set_plotter_next_hop_bind(
                "elite_dangerous",
                hotkey="Ctrl+N",
                vk=0x4E,
                modifiers=["Control"],
                display="Ctrl+N",
                controller_binding="joy:0:4",
                controller_display="stick · Btn 5",
            )
            self.assertEqual(saved["hotkey"], "Ctrl+N")
            self.assertEqual(saved["vk"], 0x4E)
            self.assertEqual(saved["modifiers"], ["Control"])
            self.assertEqual(saved["controller_binding"], "joy:0:4")

            # Reload from disk and verify global config is untouched
            gm_reloaded = GameManager(games_dir=str(games_dir))
            loaded = gm_reloaded.get_plotter_next_hop_bind("elite_dangerous")
            self.assertEqual(loaded["hotkey"], "Ctrl+N")
            self.assertEqual(loaded["controller_binding"], "joy:0:4")
            other = gm_reloaded.get_plotter_next_hop_bind("star_citizen")
            self.assertEqual(other["hotkey"], "")
            self.assertEqual(other["controller_binding"], "")

            # Clearing persists cleanly
            cleared = gm_reloaded.set_plotter_next_hop_bind(
                "elite_dangerous",
                hotkey="",
                vk=None,
                modifiers=[],
                display="",
                controller_binding="",
                controller_display="",
            )
            self.assertEqual(cleared["hotkey"], "")
            self.assertIsNone(cleared["vk"])
            self.assertEqual(cleared["controller_binding"], "")

        hm = HotkeyManager()
        self.assertFalse(hm._has_any_controller_binding())
        hm.set_plotter_next_hop_binding(
            hotkey="Ctrl+N",
            controller_binding="joy:0:4",
            controller_display="stick · Btn 5",
        )
        self.assertEqual(hm.plotter_next_hop_vk, 0x4E)
        self.assertEqual(hm.plotter_next_hop_modifiers, ["Control"])
        self.assertEqual(hm.plotter_next_hop_controller_binding, "joy:0:4")
        self.assertTrue(hm._has_any_controller_binding())

        hm.set_plotter_next_hop_binding(
            hotkey="",
            vk=None,
            modifiers=[],
            display="",
            controller_binding="",
            controller_display="",
        )
        self.assertIsNone(hm.plotter_next_hop_vk)
        self.assertEqual(hm.plotter_next_hop_controller_binding, "")
        self.assertFalse(hm._has_any_controller_binding())

        from tests._helpers import REPO_ROOT as repo_root
        html = (repo_root / "ui" / "static" / "index.html").read_text(encoding="utf-8")
        for marker in (
            "card-plotter-next-hop-bind",
            "plotter-card-user",
            "plotter-card-carrier",
            "plotter-card-riches",
        ):
            self.assertIn(marker, html)

        js = (repo_root / "ui" / "static" / "games_tab.js").read_text(encoding="utf-8")
        self.assertIn("buildRouteSummaryText", js)
        self.assertIn("totalJumps", js)
        self.assertIn("renderPlotterNextHopBind", js)
        self.assertIn("capture_ed_plotter_next_hop_controller", js)

    def test_unified_nested_in_game_route_subframe_across_all_surfaces(self):
        """All 4 Route Plotter surfaces nest in-game jumps inside Spansh waypoints and stay synced."""
        import hashlib
        from pathlib import Path

        from tests._helpers import REPO_ROOT as repo_root
        assets_dir = repo_root / "assets" / "game_modules" / "elite_dangerous"
        sibling_dir = repo_root.parent / "Soleneth-Modules" / "modules" / "elite_dangerous"

        expected_markers = {
            "hud.html": ("matchUserRouteToSpansh", "sub-hop-list", "sub-hop-row", "adjustJumpStatsWithUserRoute"),
            "panel.html": ("matchUserRouteToSpansh", "plotter-sub-row", "renderBridgeSubRows", "btnBridgeRouteUser"),
            "companion.html": ("matchUserRouteToSpansh", "hop-sub-list", "renderPhoneSubList", "btnPhoneRouteUser"),
        }

        for fname, markers in expected_markers.items():
            asset_path = assets_dir / fname
            content = asset_path.read_text(encoding="utf-8")
            for m in markers:
                self.assertIn(m, content, f"Missing '{m}' in {fname}")
            if fname == "hud.html":
                self.assertNotIn("data-hud-route-src", content, "HUD should not render clickable source toggle pills")
            if sibling_dir.is_dir():
                sib_path = sibling_dir / fname
                self.assertTrue(sib_path.is_file(), f"Missing mirrored file {sib_path}")
                self.assertEqual(
                    hashlib.sha256(asset_path.read_bytes()).hexdigest(),
                    hashlib.sha256(sib_path.read_bytes()).hexdigest(),
                    f"Mirror hash mismatch for {fname}",
                )

        settings_js = (repo_root / "ui" / "static" / "games_tab.js").read_text(encoding="utf-8")
        for m in ("matchUserRouteToSpansh", "appendNestedInGameSubRows", "prependDetourSubRows", "plotter-sub-row"):
            self.assertIn(m, settings_js)
        settings_css = (repo_root / "ui" / "static" / "style.css").read_text(encoding="utf-8")
        self.assertIn(".plotter-sub-row", settings_css)
        self.assertIn(".plotter-sub-indent", settings_css)

    def test_current_and_laden_jump_range_computation_and_spansh_routing(self):
        """Current (full-tank + current cargo) and Laden ranges drive Spansh plots and UI telemetry."""
        import hashlib
        import os
        import tempfile
        from pathlib import Path
        from core.game_extensions import load_bundled_submodule

        plotter_mod = load_bundled_submodule("elite_dangerous", "plotter")
        ElitePlotterManager = plotter_mod.ElitePlotterManager
        captured_calls = []

        def _fake_http(method, url, payload, timeout):
            captured_calls.append({"method": method, "url": url, "payload": dict(payload or {})})
            if "/trade/route" in url:
                return 200, {
                    "status": "ok",
                    "result": {
                        "result": [
                            {
                                "source": {"system": "Sol", "station": "Galileo", "station_type": "Coriolis Starport", "max_landing_pad_size": "L"},
                                "destination": {"system": "Barnard's Star", "station": "Boston Base", "station_type": "Coriolis Starport", "max_landing_pad_size": "L"},
                                "commodities": [{"name": "Silver", "amount": 12, "profit": 45000}],
                                "total_profit": 45000,
                                "distance": 6.0,
                            }
                        ]
                    },
                }
            if "/route" in url:
                return 200, {
                    "status": "ok",
                    "result": {
                        "distance": 781.33,
                        "system_jumps": [
                            {"system": "Col 285 Sector SJ-Q d5-68", "distance_jumped": 0.0, "distance_left": 781.33, "neutron_star": False, "jumps": 0},
                            {"system": "PSR J1752-2806", "distance_jumped": 307.14, "distance_left": 474.19, "neutron_star": True, "jumps": 5},
                        ],
                    },
                }
            return 200, {}

        with tempfile.NamedTemporaryFile(suffix=".json", delete=False) as tf:
            state_path = tf.name
        try:
            pm = ElitePlotterManager(state_path=state_path, clipboard_fn=lambda s: True, http_fn=_fake_http)

            # Fallback behavior when unladen_mass / fuel_capacity are absent
            pm.sync_telemetry_from_state({"star_system": "Sol", "max_jump_range": 75.58, "ship_type": "explorer_nx"})
            self.assertEqual(pm.telemetry["current_jump_range"], 75.58)
            self.assertEqual(pm.telemetry["laden_jump_range"], 75.58)

            # Real Caspian Explorer Loadout + 12t Cargo telemetry
            pm.handle_journal_event("Loadout", {
                "event": "Loadout",
                "Ship": "explorer_nx",
                "UnladenMass": 1501.849976,
                "MaxJumpRange": 75.576546,
                "CargoCapacity": 12,
                "FuelCapacity": {"Main": 128.0, "Reserve": 1.14},
                "Modules": [
                    {
                        "Slot": "FrameShiftDrive",
                        "Item": "int_hyperdrive_overcharge_size8_class5_overchargebooster_mkii",
                        "On": True,
                    },
                    {
                        "Slot": "Slot07_Size5",
                        "Item": "int_guardianfsdbooster_size5",
                        "On": True,
                    },
                ],
            })
            pm.handle_journal_event("Cargo", {"event": "Cargo", "Count": 12})

            self.assertEqual(pm.telemetry["current_jump_range"], 70.26)
            self.assertEqual(pm.telemetry["laden_jump_range"], 70.26)

            # Neutron plot must send laden_jump_range - 0.5 LY safety margin (70.26 - 0.5 = 69.76 LY), NOT 75.58 LY
            pm.sync_telemetry_from_state({"star_system": "Col 285 Sector SJ-Q d5-68"})
            res_n = pm.plot_neutron_route("PSR J1752-2806")
            self.assertTrue(res_n["success"])
            neutron_call = next(c for c in captured_calls if "/route" in c["url"] and "/trade" not in c["url"])
            self.assertEqual(neutron_call["payload"]["range"], 69.76)

            # After emptying cargo, current_jump_range increases to 70.70 while laden remains 70.26
            pm.handle_journal_event("Cargo", {"event": "Cargo", "Count": 0})
            self.assertGreater(pm.telemetry["current_jump_range"], 70.26)
            self.assertEqual(pm.telemetry["current_jump_range"], 70.7)
            self.assertEqual(pm.telemetry["laden_jump_range"], 70.26)

            # Cargo Vector must still route with laden_jump_range (70.26)
            res_c = pm.plot_cargo_vector(source_system="Sol")
            self.assertTrue(res_c["success"])
            trade_call = next(c for c in captured_calls if "/trade/route" in c["url"])
            self.assertEqual(trade_call["payload"]["max_hop_distance"], 70.26)
        finally:
            if os.path.exists(state_path):
                os.unlink(state_path)

        # Verify mirrored module files stay byte-identical
        from tests._helpers import REPO_ROOT as repo_root
        assets_dir = repo_root / "assets" / "game_modules" / "elite_dangerous"
        sibling_dir = repo_root.parent / "Soleneth-Modules" / "modules" / "elite_dangerous"
        if sibling_dir.is_dir():
            for fname in ("module.json", "panel.html", "companion.html"):
                self.assertEqual(
                    hashlib.sha256((assets_dir / fname).read_bytes()).hexdigest(),
                    hashlib.sha256((sibling_dir / fname).read_bytes()).hexdigest(),
                    f"Mirror hash mismatch for {fname}",
                )

    def test_copperhead_manifest_neutraliser_remove_route_and_live_route_jumps(self):
        """Verifies FSD callout sanitizer, Remove Route command, Copperhead/Neutraliser mapping, and live NavRoute jump tracking."""
        import hashlib
        import json
        import tempfile
        from pathlib import Path
        from types import SimpleNamespace
        from core.engine import _sanitize_proactive_callout_text
        from core.game_engine import GameEngine
        from core.game_triggers import CompanionChitChatManager
        from core.telemetry.declarative import DeclarativeFileTelemetryAdapter

        # 1. Fenrir callout sanitizer fixes 'Framing shift drive' -> 'Frame Shift Drive'
        self.assertEqual(
            _sanitize_proactive_callout_text("Framing shift drive engaged for Noatir."),
            "Frame Shift Drive engaged for Noatir.",
        )
        self.assertEqual(
            _sanitize_proactive_callout_text("Multiple framing shift drives detected."),
            "Multiple Frame Shift Drives detected.",
        )

        # 2. Voice 'Remove route' / 'Clear neutron route' / 'Clear all routes' matcher & execution
        class _ClearPlotter:
            def __init__(self):
                self.cleared = []
                self.routes = {
                    "neutron": {"hops": [{"system": "PSR J1752-2806"}]},
                    "cargo": None,
                    "xeno": None,
                    "carrier": None,
                    "riches": None,
                }
                self.active_route_type = "neutron"

            def get_snapshot(self):
                return {"active_route_type": self.active_route_type, "routes": dict(self.routes)}

            def clear_route(self, rt=None):
                target = rt or self.active_route_type
                self.cleared.append(target)
                if target in self.routes:
                    self.routes[target] = None
                if self.active_route_type == target:
                    self.active_route_type = None
                return {"success": True, **self.get_snapshot()}

            def copy_next_hop(self, rt=None):
                return {"success": bool(self.active_route_type), "system": "PSR J1752-2806" if self.active_route_type else ""}

        ge = GameEngine.__new__(GameEngine)
        ge.engine = None
        ge.dispatcher = None
        ge.on_notify = None
        ge._extension_tool_names = set()
        ge.active_extensions = {}
        clr_plotter = _ClearPlotter()
        ge.manager = SimpleNamespace(
            data={"active_profile": "elite_dangerous_64"},
            ed_plotter=clr_plotter,
            is_game_mode_active=lambda: True,
            get_input_mode=lambda gid: "full_control",
            get_confirmation_level=lambda: "verbose",
            get_profile=lambda gid: {"display_name": "Elite Dangerous", "process_name": "EliteDangerous64.exe", "keybinds": {}},
            get_voice_command_overrides=lambda gid: {},
            trigger_action=lambda *a, **kw: {"status": "not_found"},
        )

        self.assertEqual(ge._match_clear_route_voice_command("Remove route"), (True, ""))
        self.assertEqual(ge._match_clear_route_voice_command("Clear neutron route"), (True, "neutron"))
        self.assertEqual(ge._match_clear_route_voice_command("Cancel my route please"), (True, ""))
        self.assertEqual(ge._match_clear_route_voice_command("Clear all routes"), (True, "all"))
        self.assertEqual(ge._match_clear_route_voice_command("What is my route to Colonia"), (False, ""))

        res_clr = ge.intercept_voice_turn("Remove route")
        self.assertTrue(res_clr.handled)
        self.assertEqual(res_clr.action_type, "clear_active_route")
        self.assertEqual(clr_plotter.cleared, ["neutron"])
        self.assertIsNone(clr_plotter.active_route_type)

        # 3. Copperhead (mediumsmuggler01 -> Copperhead, M pad), Manifest Scan Neutraliser, and live NavRoute jump decrement
        with tempfile.TemporaryDirectory() as tmpdir:
            from tests._helpers import REPO_ROOT
            mod_path = REPO_ROOT / "assets" / "game_modules" / "elite_dangerous" / "module.json"
            mod_cfg = json.loads(mod_path.read_text(encoding="utf-8"))
            tel_cfg = dict(mod_cfg["telemetry"])
            tel_cfg["dir"] = tmpdir
            prof = {"module_id": "elite_dangerous", "display_name": "Elite Dangerous", "telemetry": tel_cfg}

            # Pre-seed ModulesInfo.json and a 3-jump NavRoute.json
            (Path(tmpdir) / "ModulesInfo.json").write_text(
                json.dumps({
                    "event": "ModulesInfo",
                    "Modules": [
                        {"Slot": "TinyHardpoint3", "Item": "hpt_scanjammer", "Power": 0.2},
                        {"Slot": "TinyHardpoint4", "Item": "hpt_manifestscanneutraliser", "Power": 0.2},
                    ],
                }),
                encoding="utf-8",
            )
            (Path(tmpdir) / "NavRoute.json").write_text(
                json.dumps({
                    "event": "NavRoute",
                    "Route": [
                        {"StarSystem": "Deciat"},
                        {"StarSystem": "Morommo"},
                        {"StarSystem": "Puppis Sector ON-T b3-5"},
                        {"StarSystem": "Shinrarta Dezhra"},
                    ],
                }),
                encoding="utf-8",
            )

            adapter = DeclarativeFileTelemetryAdapter("elite_dangerous_64", profile=prof, journal_dir=tmpdir)
            adapter._poll_companion_files()
            adapter._parse_event_line(json.dumps({"event": "LoadGame", "Ship": "mediumsmuggler01", "StarSystem": "Deciat"}))
            self.assertEqual(adapter.state.get("ship_display_name"), "Copperhead")
            self.assertEqual(adapter.state.get("ship_pad_size"), "M")
            self.assertTrue(adapter.state.get("has_manifest_scan_neutraliser"))
            self.assertTrue(adapter.state.get("has_scan_jammer"))
            self.assertEqual(adapter.state.get("route_jumps"), 3)
            self.assertEqual(adapter.state.get("route_destination"), "Shinrarta Dezhra")

            adapter._parse_event_line(json.dumps({"event": "FSDJump", "StarSystem": "Morommo"}))
            self.assertEqual(adapter.state.get("route_jumps"), 2)
            adapter._parse_event_line(json.dumps({"event": "FSDJump", "StarSystem": "Puppis Sector ON-T b3-5"}))
            self.assertEqual(adapter.state.get("route_jumps"), 1)
            self.assertIn("Shinrarta Dezhra (1 jumps remaining)", adapter.get_summary_prompt_context())

            # Chit-chat route grounding sees exact 1 jump remaining
            cc_mgr = CompanionChitChatManager.__new__(CompanionChitChatManager)
            cc_mgr.game_manager = SimpleNamespace(ed_plotter=None)
            ground = cc_mgr._format_live_route_grounding(adapter.state)
            self.assertIn("Shinrarta Dezhra (1 jump remaining)", ground)

            adapter._parse_event_line(json.dumps({"event": "FSDJump", "StarSystem": "Shinrarta Dezhra"}))
            self.assertEqual(adapter.state.get("route_jumps"), 0)
            self.assertIsNone(adapter.state.get("route_destination"))
            self.assertNotIn("Plotted Route:", adapter.get_summary_prompt_context())

        # 4. Verify UI maps & Soleneth-Modules mirror hashes
        from tests._helpers import REPO_ROOT as repo_root
        assets_dir = repo_root / "assets" / "game_modules" / "elite_dangerous"
        panel_html = (assets_dir / "panel.html").read_text(encoding="utf-8")
        self.assertIn("mediumsmuggler01: 'Copperhead'", panel_html)
        self.assertIn("hpt_manifestscanneutraliser: 'Manifest Scan Neutraliser'", panel_html)
        comp_html = (assets_dir / "companion.html").read_text(encoding="utf-8")
        self.assertIn("mediumsmuggler01: 'Copperhead'", comp_html)

        sibling_dir = repo_root.parent / "Soleneth-Modules" / "modules" / "elite_dangerous"
        if sibling_dir.is_dir():
            for fname in ("module.json", "panel.html", "companion.html"):
                self.assertEqual(
                    hashlib.sha256((assets_dir / fname).read_bytes()).hexdigest(),
                    hashlib.sha256((sibling_dir / fname).read_bytes()).hexdigest(),
                    f"Mirror hash mismatch for {fname}",
                )


if __name__ == "__main__":
    unittest.main()
