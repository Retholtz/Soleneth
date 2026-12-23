"""
Tests for Phase 2: Phone / Tablet LAN Companion Deck (Browser PWA)
Covers:
1. Auth Guardrails (401 on missing/invalid token, QR token cookie, 4-digit PIN auth, action whitelist)
2. Real-Time HUD Sync (<100ms delivery of status & chat_event with speaker roster metadata)
3. Snapshot Completeness & No Secret Leakage (inventory, plotter, construction_projects)
4. Clean Lifecycle (enable/disable toggles, WebSocket close, immediate port release)
5. Offline QR SVG Generation & Auth Regeneration
"""

import asyncio
import io
import json
import os
import shutil
import socket
import tempfile
import time
import types
import unittest
import wave
from unittest.mock import MagicMock, patch

import aiohttp
import numpy as np

from core.companion_server import (
    COMPANION_COOKIE_NAME,
    COMPANION_PENDING_2FA_COOKIE,
    compute_totp,
)
from core.config_manager import mask_sensitive_config, sync_config_schema
from core.game_manager import GameManager
from core.gui_bridge import GuiBridge
from core.qr_svg import generate_qr_svg


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class _DummyTelemetryAdapter:
    def __init__(self, state: dict):
        self._state = state

    def get_state(self) -> dict:
        return dict(self._state)


class _DummyGameManager:
    def __init__(self):
        self.game_mode_enabled = True
        self.data = {
            "active_profile": "elite_dangerous",
            "profiles": {
                "elite_dangerous": {
                    "display_name": "Elite Dangerous",
                    "process_name": "EliteDangerous64.exe",
                    "known_pois": {
                        "construction_site_101": {
                            "name": "Orbital Construction Site Alpha",
                            "system": "Colonia",
                            "entity_id": "101",
                            "site_number": 1,
                            "aliases": ["construction site #1", "construction site 1"],
                            "source": "telemetry",
                        }
                    },
                    "tracked_projects": {},
                    "sequences": {
                        "deploy_heatsink": {
                            "description": "Deploy Heat Sink",
                            "steps": [{"key": "v"}],
                        }
                    },
                },
                "crimson_desert": {
                    "display_name": "Crimson Desert",
                    "process_name": "CrimsonDesert.exe",
                    "scratchpad": {
                        "active_quests": ["Defend Hernand Square"],
                        "notes": ["Kliff needs stamina tonic"],
                    },
                    "scratchpad_raw": "- Speak with Oongka at the tavern\n- Gather Blackblood shards",
                    "copilot_log": [
                        {"summary": "Entered Hernand Keep courtyard", "timestamp": 1700000000.0}
                    ],
                },
                "generic_indie_game": {
                    "display_name": "Generic Indie Game",
                    "process_name": "GenericGame.exe",
                },
            },
        }
        self.active_telemetry_adapter = _DummyTelemetryAdapter(
            {
                "star_system": "Colonia",
                "station": "Orbital Construction Site Alpha",
                "cargo_capacity": 720,
                "cargo_count": 240,
                "cargo_items": [
                    {"name": "Steel", "count": 180, "stolen": False},
                    {"name": "Titanium", "count": 60, "stolen": False},
                ],
                "active_projects": {
                    "colonisation_101": {
                        "id": "colonisation_101",
                        "label": "Construction Site",
                        "entity_id": "101",
                        "name": "Orbital Construction Site Alpha",
                        "system": "Colonia",
                        "progress_pct": 50.0,
                        "complete": False,
                        "remaining_total": 500,
                        "resources": [
                            {"name": "Steel", "required": 600, "provided": 300, "remaining": 300},
                            {"name": "Titanium", "required": 400, "provided": 200, "remaining": 200},
                        ],
                        "updated_at": 1000.0,
                    }
                },
            }
        )
        self.ed_plotter = MagicMock()
        self.ed_plotter.get_snapshot.return_value = {
            "active_route_type": "neutron",
            "active_route_label": "Neutron Superhighway",
            "telemetry": {"current_system": "Colonia", "jump_range": 62.5},
            "routes": {
                "neutron": {
                    "route_type": "neutron",
                    "current_hop_index": 0,
                    "hops": [
                        {"system": "Eol Prou LW-L c8-138", "distance_ly": 120.4, "remaining_ly": 300.0, "neutron": True},
                        {"system": "Sol", "distance_ly": 180.0, "remaining_ly": 0.0, "neutron": False},
                    ],
                },
                "cargo": None,
                "xeno": None,
            },
        }
        self.ed_plotter.set_active_route.return_value = {"success": True, "active_route_type": "cargo"}
        self.ed_plotter.copy_system_name.return_value = {"success": True, "system": "Eol Prou LW-L c8-138"}
        self.ed_plotter.copy_next_hop.return_value = {"success": True, "system": "Eol Prou LW-L c8-138"}
        self.on_game_mode_changed = None
        self.on_game_added = None
        self.on_telemetry_event = None

    def get_profile(self, game_id: str):
        return self.data["profiles"].get(game_id)

    def is_game_running(self, game_id: str) -> bool:
        return game_id in ("elite_dangerous", "crimson_desert")

    def set_active_profile(self, game_id: str) -> bool:
        if game_id and game_id not in self.data["profiles"]:
            return False
        self.data["active_profile"] = game_id
        return True

    def get_companion_tabs(self, game_id=None):
        return GameManager.get_companion_tabs(self, game_id=game_id)


class TestCompanionDeck(unittest.TestCase):
    def setUp(self):
        self.test_dir = tempfile.mkdtemp()
        self.config_path = os.path.join(self.test_dir, "config.json")
        base_cfg = {
            "agent_name": "Soleneth",
            "api": {
                "api_key_encrypted": "SENSITIVE_ENCRYPTED_BLOB",
            },
            "companion_deck": {
                "enabled": False,
                "port": _find_free_port(),
                "pin": "482913",
                "session_token": "tok_TestSessionToken1234",
            },
        }
        with open(self.config_path, "w", encoding="utf-8") as f:
            json.dump(base_cfg, f, indent=2)

        self.dummy_game_mgr = _DummyGameManager()
        mock_engine = MagicMock()
        mock_engine.game_mgr = self.dummy_game_mgr
        mock_engine.program_mgr = MagicMock()
        mock_engine.project_service = None
        mock_engine.notebooklm_service = None
        mock_engine.ttrpg_service = None
        mock_engine.is_running = True

        self.bridge = GuiBridge(config_path=self.config_path, engine=mock_engine)

    def tearDown(self):
        try:
            self.bridge.stop_companion_deck()
        except Exception:
            pass
        try:
            self.bridge._is_shutting_down = True
            self.bridge._js_event_queue.put_nowait(None)
        except Exception:
            pass
        shutil.rmtree(self.test_dir, ignore_errors=True)

    def test_config_schema_and_masking(self):
        cfg = sync_config_schema({})
        cd = cfg["companion_deck"]
        self.assertFalse(cd["enabled"])
        self.assertEqual(cd["port"], 8765)
        self.assertEqual(len(cd["pin"]), 6)
        self.assertTrue(cd["pin"].isdigit())
        self.assertGreaterEqual(len(cd["session_token"]), 16)
        self.assertEqual(cd["session_ttl_hours"], 168)
        self.assertFalse(cd["totp_enabled"])

        masked = mask_sensitive_config(cfg)
        self.assertNotIn("session_token", masked["companion_deck"])
        self.assertNotIn("totp_secret", masked["companion_deck"])

    def _assert_qr_matrix_roundtrip(self, payload: str) -> int:
        from core.qr_svg import (
            _VERSION_SPECS_M,
            _bch_version_bits,
            _build_base_matrix,
            _mask_cond,
            _rs_encode,
            encode_qr_matrix,
        )

        mat = encode_qr_matrix(payload)
        size = len(mat)
        version = (size - 17) // 4
        self.assertEqual(mat[size - 8][8], 1)  # Dark module preserved
        for idx in range(8, size - 8):
            expected_t = 1 if (idx % 2 == 0) else 0
            self.assertEqual(mat[6][idx], expected_t)
            self.assertEqual(mat[idx][6], expected_t)

        # Alignment pattern centers must all have dark center (1) and light ring
        coords = _VERSION_SPECS_M[version][3]
        if coords:
            finder_corners = {(coords[0], coords[0]), (coords[0], coords[-1]), (coords[-1], coords[0])}
            for r_c in coords:
                for c_c in coords:
                    if (r_c, c_c) not in finder_corners:
                        self.assertEqual(mat[r_c][c_c], 1)
                        self.assertEqual(mat[r_c - 1][c_c], 0)
                        self.assertEqual(mat[r_c - 2][c_c - 2], 1)

        # Verify version info blocks on V7..V10
        if version >= 7:
            expected_vbits = _bch_version_bits(version)
            v1 = 0
            v2 = 0
            for i in range(18):
                a = size - 11 + (i % 3)
                b = i // 3
                v1 |= (mat[a][b] << i)
                v2 |= (mat[b][a] << i)
            self.assertEqual(v1, expected_vbits)
            self.assertEqual(v2, expected_vbits)

        # Read format info Copy 1 & Copy 2 (MSB -> LSB)
        c1_coords = [(8, i) for i in range(6)] + [(8, 7), (8, 8), (7, 8)] + [(14 - i, 8) for i in range(9, 15)]
        c2_coords = [(size - 1 - i, 8) for i in range(7)] + [(8, size - 15 + i) for i in range(7, 15)]
        f1 = 0
        f2 = 0
        for r, c in c1_coords:
            f1 = (f1 << 1) | mat[r][c]
        for r, c in c2_coords:
            f2 = (f2 << 1) | mat[r][c]
        self.assertEqual(f1, f2)
        unmasked_fmt = f1 ^ 0x5412
        ec_level = (unmasked_fmt >> 13) & 0b11
        mask_id = (unmasked_fmt >> 10) & 0b111
        self.assertEqual(ec_level, 0b00)  # EC Level M

        # Extract unmasked data bits in standard zigzag order
        _, func = _build_base_matrix(version)
        bits = []
        col = size - 1
        upward = True
        while col > 0:
            if col == 6:
                col -= 1
            for r in (range(size - 1, -1, -1) if upward else range(size)):
                for dc in (0, -1):
                    c = col + dc
                    if not func[r][c]:
                        b = mat[r][c] ^ (1 if _mask_cond(mask_id, r, c) else 0)
                        bits.append(b)
            upward = not upward
            col -= 2

        total_cw, ec_per_block, groups, _ = _VERSION_SPECS_M[version]
        cw = [sum(bits[i + k] << (7 - k) for k in range(8)) for i in range(0, total_cw * 8, 8)]
        blocks = []
        for count, dlen in groups:
            for _ in range(count):
                blocks.append({"data": [], "ec": [], "dlen": dlen})
        pos = 0
        max_d = max(b["dlen"] for b in blocks)
        for i in range(max_d):
            for b in blocks:
                if i < b["dlen"]:
                    b["data"].append(cw[pos])
                    pos += 1
        for i in range(ec_per_block):
            for b in blocks:
                b["ec"].append(cw[pos])
                pos += 1
        for b in blocks:
            self.assertEqual(_rs_encode(b["data"], ec_per_block), b["ec"])

        data_bits = []
        for b in blocks:
            for byte_val in b["data"]:
                for shift in range(7, -1, -1):
                    data_bits.append((byte_val >> shift) & 1)
        mode = sum(data_bits[k] << (3 - k) for k in range(4))
        self.assertEqual(mode, 0b0100)  # Byte mode
        cc_len = 8 if version < 10 else 16
        nbytes = sum(data_bits[4 + k] << (cc_len - 1 - k) for k in range(cc_len))
        decoded = bytes(
            sum(data_bits[4 + cc_len + j * 8 + k] << (7 - k) for k in range(8))
            for j in range(nbytes)
        ).decode("utf-8")
        self.assertEqual(decoded, payload)
        return version

    def test_qr_svg_offline_generation(self):
        url = "http://192.168.50.172:8765/companion?token=tok_TestSessionToken1234"
        svg = generate_qr_svg(url)
        self.assertTrue(svg.startswith("<svg"))
        self.assertIn("</svg>", svg)
        # Only the standard SVG XML namespace URI should appear (no external CDN/script links)
        stripped = svg.replace('xmlns="http://www.w3.org/2000/svg"', "")
        self.assertNotIn("http://", stripped)
        self.assertNotIn("https://", stripped)

        self._assert_qr_matrix_roundtrip(url)

    def test_qr_svg_all_versions_1_to_10_and_totp_uri(self):
        from core.companion_server import build_totp_uri, generate_totp_secret
        from core.qr_svg import _VERSION_SPECS_M, _build_base_matrix

        rem_expected = {1: 0, 2: 7, 3: 7, 4: 7, 5: 7, 6: 7, 7: 0, 8: 0, 9: 0, 10: 0}
        for ver in range(1, 11):
            total_cw = _VERSION_SPECS_M[ver][0]
            _, func = _build_base_matrix(ver)
            avail = sum(1 for row in func for f in row if not f)
            self.assertEqual(avail, total_cw * 8 + rem_expected[ver], f"V{ver} module mismatch")

        # Concise otpauth URI (V6) and long device name otpauth URI (V8) + max V10 payload
        totp_uri_short = build_totp_uri(generate_totp_secret(), "ASUS-G18")
        v_short = self._assert_qr_matrix_roundtrip(totp_uri_short)
        self.assertLessEqual(v_short, 7)

        totp_uri_long = build_totp_uri(generate_totp_secret(), "My-Very-Long-Gaming-Workstation-Name-2026")
        v_long = self._assert_qr_matrix_roundtrip(totp_uri_long)
        self.assertGreaterEqual(v_long, 7)

        v10 = self._assert_qr_matrix_roundtrip("X" * 200)
        self.assertEqual(v10, 10)

    def test_auth_guardrails_and_actions(self):
        port = _find_free_port()
        status = self.bridge.set_companion_deck_enabled(True, port=port)
        self.assertTrue(status["running"])
        base = f"http://127.0.0.1:{status['port']}"
        token = self.bridge._config["companion_deck"]["session_token"]
        pin = self.bridge._config["companion_deck"]["pin"]

        async def _run():
            jar = aiohttp.CookieJar(unsafe=True)
            async with aiohttp.ClientSession(cookie_jar=jar) as session:
                # 1. Missing token -> 401 on REST & WebSocket
                async with session.get(f"{base}/api/companion/snapshot") as r:
                    self.assertEqual(r.status, 401)
                with self.assertRaises(aiohttp.WSServerHandshakeError) as ctx:
                    async with session.ws_connect(f"{base}/ws/companion"):
                        pass
                self.assertEqual(ctx.exception.status, 401)

                # 2. Invalid token -> 401
                async with session.get(f"{base}/api/companion/snapshot?token=wrong_token") as r:
                    self.assertEqual(r.status, 401)

                # 3. Valid QR token on /companion 302 redirects to /companion (stripping URL token) & sets HttpOnly cookie
                async with session.get(f"{base}/companion?token={token}", allow_redirects=False) as r:
                    self.assertEqual(r.status, 302)
                    self.assertEqual(r.headers.get("Location"), "/companion")
                    cookie = r.cookies.get(COMPANION_COOKIE_NAME)
                    self.assertIsNotNone(cookie)
                    self.assertTrue(cookie["httponly"])
                    self.assertNotEqual(cookie.value, token)

                # Subsequent request uses opaque session cookie automatically
                async with session.get(f"{base}/api/companion/snapshot") as r:
                    self.assertEqual(r.status, 200)

                # Action whitelist enforcement
                async with session.post(
                    f"{base}/api/companion/action",
                    json={"action": "run_shell", "payload": {}},
                ) as r:
                    self.assertEqual(r.status, 400)

                async with session.post(
                    f"{base}/api/companion/action",
                    json={"action": "set_active_plotter_route", "payload": {"route_type": "cargo"}},
                ) as r:
                    self.assertEqual(r.status, 200)
                    res_data = await r.json()
                    self.assertTrue(res_data["ok"])

            # 4. Separate fresh session: 6-digit PIN auth flow
            jar2 = aiohttp.CookieJar(unsafe=True)
            async with aiohttp.ClientSession(cookie_jar=jar2) as session2:
                async with session2.post(f"{base}/api/companion/auth", json={"pin": "000000"}) as r:
                    self.assertEqual(r.status, 401)
                async with session2.post(f"{base}/api/companion/auth", json={"pin": pin}) as r:
                    self.assertEqual(r.status, 200)
                    cookie2 = r.cookies.get(COMPANION_COOKIE_NAME)
                    self.assertIsNotNone(cookie2)
                    self.assertTrue(cookie2["httponly"])
                async with session2.get(f"{base}/api/companion/snapshot") as r:
                    self.assertEqual(r.status, 200)

        asyncio.run(_run())

    def test_realtime_hud_sync_and_snapshot_completeness(self):
        port = _find_free_port()
        status = self.bridge.set_companion_deck_enabled(True, port=port)
        base = f"http://127.0.0.1:{status['port']}"
        ws_base = f"ws://127.0.0.1:{status['port']}"
        token = self.bridge._config["companion_deck"]["session_token"]

        async def _run():
            async with aiohttp.ClientSession() as session:
                async with session.ws_connect(f"{ws_base}/ws/companion?token={token}") as ws:
                    # 1. Immediate full_snapshot
                    first_raw = await asyncio.wait_for(ws.receive_str(), timeout=1.0)
                    first_msg = json.loads(first_raw)
                    self.assertEqual(first_msg["type"], "full_snapshot")
                    snap = first_msg["data"]
                    self.assertIn("engine_status", snap)
                    self.assertIn("active_game", snap)
                    self.assertIn("recent_transcript", snap)
                    self.assertIn("companion_tabs", snap)
                    self.assertIn("tab_data", snap)

                    tab_ids = [t["id"] for t in snap["companion_tabs"]]
                    self.assertEqual(tab_ids, ["hud", "controls", "inventory", "plotter", "projects"])

                    tab_data = snap["tab_data"]
                    self.assertEqual(tab_data["inventory"]["count"], 240)
                    self.assertEqual(tab_data["inventory"]["capacity"], 720)
                    self.assertEqual(tab_data["plotter"]["active_route_type"], "neutron")
                    self.assertEqual(len(tab_data["projects"]["projects"]), 1)
                    self.assertEqual(tab_data["projects"]["projects"][0]["remaining_total"], 500)

                    # Verify zero secret leakage
                    serialized = json.dumps(snap)
                    self.assertNotIn("SENSITIVE_ENCRYPTED_BLOB", serialized)
                    self.assertNotIn(token, serialized)
                    self.assertNotIn("482913", serialized)

                    # 2. Real-time status + chat_event within <100ms
                    t0 = time.monotonic()
                    self.bridge.notify("status", {"state": "speaking", "message": "Speaking"})
                    msg_status = json.loads(await asyncio.wait_for(ws.receive_str(), timeout=0.1))
                    elapsed_status = time.monotonic() - t0
                    self.assertLess(elapsed_status, 0.1)
                    self.assertEqual(msg_status["type"], "status")
                    self.assertEqual(msg_status["data"]["state"], "speaking")

                    t1 = time.monotonic()
                    self.bridge.notify(
                        "chat_event",
                        {
                            "type": "assistant",
                            "content": "Course laid in, Commander.",
                            "speaker_name": "Seraphina",
                            "speaker_position": "First Officer",
                        },
                    )
                    msg_chat = json.loads(await asyncio.wait_for(ws.receive_str(), timeout=0.1))
                    elapsed_chat = time.monotonic() - t1
                    self.assertLess(elapsed_chat, 0.1)
                    self.assertEqual(msg_chat["type"], "chat_event")
                    self.assertEqual(msg_chat["data"]["speaker_name"], "Seraphina")
                    self.assertEqual(msg_chat["data"]["speaker_position"], "First Officer")
                    self.assertEqual(msg_chat["data"]["text"], "Course laid in, Commander.")

                    # 3. Manifest endpoint check
                    async with session.get(f"{base}/companion/manifest.json") as mr:
                        self.assertEqual(mr.status, 200)
                        mjson = await mr.json()
                        self.assertEqual(mjson["display"], "standalone")
                        self.assertEqual(mjson["theme_color"], "#0b0f19")

        asyncio.run(_run())

    def test_clean_lifecycle_and_auth_regeneration(self):
        port = _find_free_port()
        self.bridge.set_companion_deck_enabled(True, port=port)
        ws_url = f"ws://127.0.0.1:{port}/ws/companion"
        old_token = self.bridge._config["companion_deck"]["session_token"]
        old_pin = self.bridge._config["companion_deck"]["pin"]

        async def _run():
            async with aiohttp.ClientSession() as session:
                ws = await session.ws_connect(f"{ws_url}?token={old_token}")
                _ = await asyncio.wait_for(ws.receive_str(), timeout=1.0)
                self.assertEqual(self.bridge._companion_server.connected_count, 1)

                # Disable server -> WebSocket closes cleanly & port is released
                self.bridge.set_companion_deck_enabled(False)
                self.assertFalse(self.bridge._companion_server.is_running)

                closed_msg = await asyncio.wait_for(ws.receive(), timeout=2.0)
                self.assertIn(closed_msg.type, (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSED))
                await ws.close()

        asyncio.run(_run())

        # Verify TCP port is immediately free to re-bind
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            probe.bind(("127.0.0.1", port))

        # Verify auth regeneration rotates PIN and token and invalidates old token
        regen = self.bridge.regenerate_companion_deck_auth()
        self.assertNotEqual(regen["pin"], old_pin)
        new_token = self.bridge._config["companion_deck"]["session_token"]
        self.assertNotEqual(new_token, old_token)

        self.bridge.set_companion_deck_enabled(True, port=port)

        async def _verify_old_rejected():
            async with aiohttp.ClientSession() as session:
                async with session.get(f"http://127.0.0.1:{port}/api/companion/snapshot?token={old_token}") as r:
                    self.assertEqual(r.status, 401)
                async with session.get(f"http://127.0.0.1:{port}/api/companion/snapshot?token={new_token}") as r:
                    self.assertEqual(r.status, 200)

        asyncio.run(_verify_old_rejected())

    def test_elite_dangerous_companion_tabs_resolution(self):
        profiles_path = os.path.join(self.test_dir, "gm_profiles_ed.json")
        with open(profiles_path, "w", encoding="utf-8") as f:
            json.dump({"active_profile": "", "profiles": {}}, f)
        gm = GameManager(profiles_path=profiles_path)
        tabs = gm.get_companion_tabs("elite_dangerous")
        self.assertEqual([t["id"] for t in tabs], ["hud", "controls", "inventory", "plotter", "projects"])
        self.assertEqual([t["widget"] for t in tabs], ["hud", "controls", "inventory", "plotter", "projects"])

    def test_crimson_desert_companion_tabs_resolution(self):
        mod_root = os.path.join(self.test_dir, "mod_root_cd")
        sample_dir = os.path.join(mod_root, "sample_rpg")
        os.makedirs(sample_dir, exist_ok=True)
        with open(os.path.join(sample_dir, "module.json"), "w", encoding="utf-8") as f:
            json.dump(
                {
                    "module_id": "sample_rpg",
                    "display_name": "Sample RPG",
                    "companion_tabs": [
                        {
                            "id": "quest",
                            "label": "Current Quest",
                            "icon": "📜",
                            "widget": "objectives",
                            "source": "active_quests_and_scratchpad",
                        }
                    ],
                },
                f,
            )
        profiles_path = os.path.join(self.test_dir, "gm_profiles_cd.json")
        with open(profiles_path, "w", encoding="utf-8") as f:
            json.dump({"active_profile": "", "profiles": {}}, f)
        gm = GameManager(profiles_path=profiles_path)
        with patch("core.game_modules.get_game_modules_dirs", return_value=[mod_root]):
            tabs = gm.get_companion_tabs("sample_rpg")
        self.assertEqual([t["id"] for t in tabs], ["hud", "quest"])
        self.assertEqual(tabs[1]["widget"], "objectives")
        self.assertEqual(tabs[1]["source"], "active_quests_and_scratchpad")

    def test_generic_game_fallback_skips_unconfigured_sources(self):
        profiles_path = os.path.join(self.test_dir, "gm_profiles_gen.json")
        with open(profiles_path, "w", encoding="utf-8") as f:
            json.dump(
                {
                    "active_profile": "generic_indie_game",
                    "profiles": {
                        "generic_indie_game": {
                            "display_name": "Generic Indie Game",
                            "process_name": "GenericGame.exe",
                        }
                    },
                },
                f,
            )
        gm = GameManager(profiles_path=profiles_path)
        tabs = gm.get_companion_tabs("generic_indie_game")
        self.assertEqual([t["id"] for t in tabs], ["hud"])

        self.dummy_game_mgr.data["active_profile"] = "generic_indie_game"
        self.dummy_game_mgr.ed_plotter.get_snapshot.reset_mock()
        snap = self.bridge._build_companion_snapshot()
        self.assertEqual([t["id"] for t in snap["companion_tabs"]], ["hud"])
        self.assertEqual(snap["tab_data"], {})
        self.dummy_game_mgr.ed_plotter.get_snapshot.assert_not_called()

    def test_live_game_switch_broadcasts_tabs_updated(self):
        from core.game_modules import get_game_modules_dirs

        mod_root = os.path.join(self.test_dir, "mod_root_switch")
        cd_dir = os.path.join(mod_root, "crimson_desert")
        os.makedirs(cd_dir, exist_ok=True)
        with open(os.path.join(cd_dir, "module.json"), "w", encoding="utf-8") as f:
            json.dump(
                {
                    "module_id": "crimson_desert",
                    "display_name": "Crimson Desert",
                    "companion_tabs": [
                        {
                            "id": "quest",
                            "label": "Current Quest",
                            "icon": "📜",
                            "widget": "objectives",
                            "source": "active_quests_and_scratchpad",
                        }
                    ],
                },
                f,
            )
        search_dirs = list(get_game_modules_dirs()) + [mod_root]

        port = _find_free_port()
        self.bridge.set_companion_deck_enabled(True, port=port)
        ws_base = f"ws://127.0.0.1:{port}"
        token = self.bridge._config["companion_deck"]["session_token"]

        async def _run():
            async with aiohttp.ClientSession() as session:
                async with session.ws_connect(f"{ws_base}/ws/companion?token={token}") as ws:
                    first_msg = json.loads(await asyncio.wait_for(ws.receive_str(), timeout=1.0))
                    self.assertEqual(first_msg["type"], "full_snapshot")
                    self.assertEqual(
                        [t["id"] for t in first_msg["data"]["companion_tabs"]],
                        ["hud", "controls", "inventory", "plotter", "projects"],
                    )

                    # Switch active game from Elite Dangerous to Crimson Desert
                    self.bridge.set_active_game_profile("crimson_desert")
                    evt = json.loads(await asyncio.wait_for(ws.receive_str(), timeout=1.0))
                    self.assertEqual(evt["type"], "tabs_updated")
                    self.assertEqual(evt["data"]["active_game"]["game_id"], "crimson_desert")
                    self.assertEqual([t["id"] for t in evt["data"]["companion_tabs"]], ["hud", "quest"])
                    quest_data = evt["data"]["tab_data"]["quest"]
                    self.assertEqual(quest_data["active_quest"], "Defend Hernand Square")
                    self.assertIn("Speak with Oongka at the tavern", quest_data["objectives"])

        with patch("core.game_modules.get_game_modules_dirs", return_value=search_dirs):
            asyncio.run(_run())

    def test_cargo_source_does_not_leak_ttrpg_inventory_when_in_game_workspace(self):
        from core.companion_server import resolve_companion_tab_data

        mock_ttrpg = MagicMock()
        mock_ttrpg.active_campaign_id = "camp_1"
        mock_ttrpg.active_state = {
            "focused_speaker_id": "joe",
            "characters": {
                "joe": {
                    "name": "Joe",
                    "inventory": [{"name": "Rations", "qty": 10}, {"name": "Torch", "qty": 10}],
                }
            },
        }
        self.bridge.ttrpg_service = mock_ttrpg
        self.bridge._engine.active_workspace_type = "game"
        self.dummy_game_mgr.active_telemetry_adapter = None

        res = resolve_companion_tab_data(
            "cargo",
            game_mgr=self.dummy_game_mgr,
            gui_bridge=self.bridge,
            game_id="elite_dangerous",
            adapter_state=None,
        )
        self.assertEqual(res["source"], "cargo")
        self.assertNotEqual(res.get("character_name"), "Joe")
        item_names = {it["name"] for it in res.get("items", [])}
        self.assertNotIn("Rations", item_names)
        self.assertNotIn("Torch", item_names)

    def test_mode_adaptive_chat_ttrpg_and_game_switching(self):
        mock_ttrpg = MagicMock()
        mock_ttrpg.active_campaign_id = "camp_strahd"
        mock_ttrpg.manifest = {
            "active_campaign": "camp_strahd",
            "campaigns": {"camp_strahd": {"title": "Curse of Strahd", "dice_mode": "digital"}},
        }
        mock_ttrpg.active_state = {
            "focused_speaker_id": "joe",
            "current_round": 2,
            "active_turn_index": 0,
            "initiative_order": [{"name": "Joe", "initiative": 18}],
            "active_quest": "Escape Barovia",
            "current_location": "Village of Barovia",
            "latest_recap": "Met Ismark at the tavern.",
            "discovered_clues": ["Strahd letter"],
            "journal": [{"title": "Session 1", "text": "Arrived in the mists."}],
            "characters": {
                "joe": {
                    "name": "Joe",
                    "species": "Human",
                    "class_and_level": "Fighter 3",
                    "current_health": 24,
                    "max_health": 28,
                    "armor_class": 16,
                    "conditions": ["Blessed"],
                    "currency": {"gp": 45},
                    "inventory": [{"name": "Rations", "qty": 10}, {"name": "Longsword", "qty": 1}],
                }
            },
        }
        self.bridge.ttrpg_service = mock_ttrpg

        # 1. Chat mode -> HUD + Documents tabs
        self.dummy_game_mgr.game_mode_enabled = False
        self.bridge._engine.active_workspace_type = "general"
        self.bridge._engine.is_ttrpg_session_active.return_value = False
        chat_snap = self.bridge._build_companion_snapshot()
        self.assertEqual(chat_snap["active_game"]["mode"], "chat")
        self.assertEqual([t["id"] for t in chat_snap["companion_tabs"]], ["hud", "documents"])
        self.assertIn("documents", chat_snap["tab_data"])

        # 2. TTRPG mode -> dedicated TTRPG tabs + live WS tabs_updated & ttrpg_update
        port = _find_free_port()
        self.bridge.set_companion_deck_enabled(True, port=port)
        ws_base = f"ws://127.0.0.1:{port}"
        token = self.bridge._config["companion_deck"]["session_token"]

        async def _run():
            async with aiohttp.ClientSession() as session:
                async with session.ws_connect(f"{ws_base}/ws/companion?token={token}") as ws:
                    first = json.loads(await asyncio.wait_for(ws.receive_str(), timeout=1.0))
                    self.assertEqual(first["type"], "full_snapshot")
                    self.assertEqual([t["id"] for t in first["data"]["companion_tabs"]], ["hud", "documents"])

                    # Switch to campaign workspace
                    def _switch_ws(ws_type, ctx_id, disp=None):
                        self.bridge._engine.active_workspace_type = ws_type
                        self.bridge._engine.active_workspace_context_id = ctx_id
                        return []

                    self.bridge._engine.set_active_workspace.side_effect = _switch_ws
                    self.bridge.set_active_workspace("campaign", "camp_strahd", "Curse of Strahd")

                    evt = json.loads(await asyncio.wait_for(ws.receive_str(), timeout=1.0))
                    self.assertEqual(evt["type"], "tabs_updated")
                    self.assertEqual(evt["data"]["active_game"]["mode"], "ttrpg")
                    self.assertEqual(
                        [t["id"] for t in evt["data"]["companion_tabs"]],
                        ["hud", "ttrpg_party", "ttrpg_gear", "ttrpg_journal"],
                    )
                    self.assertEqual(evt["data"]["tab_data"]["ttrpg_party"]["characters"][0]["name"], "Joe")
                    self.assertEqual(evt["data"]["tab_data"]["ttrpg_gear"]["characters"][0]["currency"]["gp"], 45)
                    self.assertEqual(evt["data"]["tab_data"]["ttrpg_journal"]["active_quest"], "Escape Barovia")

                    # Live TTRPG state update pushes ttrpg_update
                    mock_ttrpg.active_state["characters"]["joe"]["current_health"] = 19
                    self.bridge.notify("ttrpg_state_updated", {"status": "success"})
                    t_evt = json.loads(await asyncio.wait_for(ws.receive_str(), timeout=1.0))
                    self.assertEqual(t_evt["type"], "ttrpg_update")
                    self.assertEqual(t_evt["data"]["tab_data"]["ttrpg_party"]["characters"][0]["current_health"], 19)

                    # Switch to Games workspace -> Elite Dangerous tabs
                    self.bridge.set_active_workspace("game", "elite_dangerous", "Elite Dangerous")
                    g_evt = json.loads(await asyncio.wait_for(ws.receive_str(), timeout=1.0))
                    self.assertEqual(g_evt["type"], "tabs_updated")
                    self.assertEqual(g_evt["data"]["active_game"]["mode"], "game")
                    self.assertEqual(
                        [t["id"] for t in g_evt["data"]["companion_tabs"]],
                        ["hud", "controls", "inventory", "plotter", "projects"],
                    )

        asyncio.run(_run())

    def test_pin_6digit_and_lockout_429(self):
        fake_now = [1_700_000_000.0]
        self.bridge._companion_server._time_fn = lambda: fake_now[0]
        port = _find_free_port()
        self.bridge.set_companion_deck_enabled(True, port=port, connection_mode="lan")
        base = f"http://127.0.0.1:{port}"
        valid_pin = self.bridge._config["companion_deck"]["pin"]
        self.assertEqual(len(valid_pin), 6)

        async def _run():
            jar = aiohttp.CookieJar(unsafe=True)
            async with aiohttp.ClientSession(cookie_jar=jar) as session:
                for i in range(4):
                    async with session.post(f"{base}/api/companion/auth", json={"pin": "000000"}) as r:
                        self.assertEqual(r.status, 401, f"attempt {i}")
                # 5th failure locks IP out for 15 minutes (900s) -> 429
                async with session.post(f"{base}/api/companion/auth", json={"pin": "000000"}) as r:
                    self.assertEqual(r.status, 429)
                    data = await r.json()
                    self.assertGreaterEqual(int(data.get("retry_after", 0)), 890)
                # Even the valid PIN is rejected while locked out
                async with session.post(f"{base}/api/companion/auth", json={"pin": valid_pin}) as r:
                    self.assertEqual(r.status, 429)

                # Advance simulated clock past 900s lockout -> valid PIN succeeds
                fake_now[0] += 905.0
                async with session.post(f"{base}/api/companion/auth", json={"pin": valid_pin}) as r:
                    self.assertEqual(r.status, 200)
                    body = await r.json()
                    self.assertTrue(body["ok"])

        asyncio.run(_run())

    def test_https_forwarded_proto_sets_secure_cookie(self):
        port = _find_free_port()
        self.bridge.set_companion_deck_enabled(True, port=port, connection_mode="lan")
        base = f"http://127.0.0.1:{port}"
        token = self.bridge._config["companion_deck"]["session_token"]

        async def _run():
            async with aiohttp.ClientSession() as session:
                async with session.get(
                    f"{base}/companion?token={token}",
                    headers={"X-Forwarded-Proto": "https"},
                    allow_redirects=False,
                ) as r:
                    self.assertEqual(r.status, 302)
                    self.assertEqual(r.headers.get("Location"), "/companion")
                    cookie = r.cookies.get(COMPANION_COOKIE_NAME)
                    self.assertIsNotNone(cookie)
                    self.assertTrue(cookie["httponly"])
                    self.assertTrue(cookie["secure"])

        asyncio.run(_run())

    def test_totp_2fa_lifecycle_replay_and_vault_storage(self):
        fake_now = [1_700_000_010.0]
        self.bridge._companion_server._time_fn = lambda: fake_now[0]
        port = _find_free_port()
        self.bridge.set_companion_deck_enabled(True, port=port, connection_mode="lan")
        base = f"http://127.0.0.1:{port}"
        pin = self.bridge._config["companion_deck"]["pin"]
        token = self.bridge._config["companion_deck"]["session_token"]

        # 1. Start setup -> must NOT enable 2FA yet
        setup = self.bridge.init_companion_totp_setup()
        self.assertTrue(setup["success"])
        secret = setup["secret"]
        self.assertIn("otpauth://totp/", setup["otpauth_uri"])
        self.assertTrue(setup["qr_svg"].startswith("<svg"))
        self.assertFalse(self.bridge.get_companion_deck_status()["totp_enabled"])

        # 2. Invalid code fails confirmation
        bad_confirm = self.bridge.confirm_companion_totp_setup("000000")
        self.assertFalse(bad_confirm["success"])
        self.assertFalse(self.bridge.get_companion_deck_status()["totp_enabled"])

        # 3. Valid TOTP code confirms & persists secret ONLY in encrypted vault (never config.json)
        code_t0, _ = compute_totp(secret, for_time=fake_now[0])
        good_confirm = self.bridge.confirm_companion_totp_setup(code_t0)
        self.assertTrue(good_confirm["success"])
        self.assertTrue(good_confirm["status"]["totp_enabled"])

        with open(self.config_path, "r", encoding="utf-8") as cf:
            raw_cfg_text = cf.read()
        self.assertNotIn(secret, raw_cfg_text)
        self.assertNotIn(secret, json.dumps(self.bridge._build_companion_snapshot()))
        self.assertEqual(self.bridge._companion_vault.get_secret("companion_totp_secret"), secret)

        async def _run():
            # 4. QR ?token= with 2FA ON returns 302 with pending_2fa cookie (NOT full session)
            jar_qr = aiohttp.CookieJar(unsafe=True)
            async with aiohttp.ClientSession(cookie_jar=jar_qr) as session:
                async with session.get(f"{base}/companion?token={token}", allow_redirects=False) as r:
                    self.assertEqual(r.status, 302)
                    self.assertEqual(r.headers.get("Location"), "/companion")
                    self.assertIsNotNone(r.cookies.get(COMPANION_PENDING_2FA_COOKIE))
                    sess_cookie = r.cookies.get(COMPANION_COOKIE_NAME)
                    self.assertTrue(sess_cookie is None or sess_cookie.value == "")

                # Snapshot is still 401 with requires_2fa=True
                async with session.get(f"{base}/api/companion/snapshot") as r:
                    self.assertEqual(r.status, 401)
                    body = await r.json()
                    self.assertTrue(body["requires_2fa"])

                # Complete 2FA login
                code_login, _ = compute_totp(secret, for_time=fake_now[0])
                async with session.post(f"{base}/api/companion/auth", json={"totp_code": code_login}) as r:
                    self.assertEqual(r.status, 200)
                    self.assertTrue((await r.json())["ok"])
                    self.assertIsNotNone(r.cookies.get(COMPANION_COOKIE_NAME))

                async with session.get(f"{base}/api/companion/snapshot") as r:
                    self.assertEqual(r.status, 200)

            # 5. Replay protection: reusing the same TOTP code in the same 30s window is rejected
            jar_replay = aiohttp.CookieJar(unsafe=True)
            async with aiohttp.ClientSession(cookie_jar=jar_replay) as session2:
                async with session2.post(f"{base}/api/companion/auth", json={"pin": pin}) as r:
                    self.assertEqual(r.status, 200)
                    self.assertTrue((await r.json())["requires_2fa"])
                code_replayed, _ = compute_totp(secret, for_time=fake_now[0])
                async with session2.post(f"{base}/api/companion/auth", json={"totp_code": code_replayed}) as r:
                    self.assertEqual(r.status, 401)

                # Advancing +31s enters new time step -> succeeds
                fake_now[0] += 31.0
                code_next, _ = compute_totp(secret, for_time=fake_now[0])
                async with session2.post(f"{base}/api/companion/auth", json={"totp_code": code_next}) as r:
                    self.assertEqual(r.status, 200)
                    self.assertTrue((await r.json())["ok"])

        asyncio.run(_run())

        # 6. Disable 2FA clears encrypted secret
        dis_res = self.bridge.disable_companion_totp()
        self.assertTrue(dis_res["success"])
        self.assertFalse(dis_res["status"]["totp_enabled"])
        self.assertIsNone(self.bridge._companion_vault.get_secret("companion_totp_secret"))

    def test_session_ttl_expiration_and_revoke_all(self):
        fake_now = [1_700_000_000.0]
        self.bridge._companion_server._time_fn = lambda: fake_now[0]
        port = _find_free_port()
        self.bridge.set_companion_deck_enabled(True, port=port, connection_mode="lan")
        ttl_res = self.bridge.set_companion_session_ttl(6)
        self.assertTrue(ttl_res["success"])
        self.assertEqual(ttl_res["status"]["session_ttl_hours"], 6)

        base = f"http://127.0.0.1:{port}"
        ws_base = f"ws://127.0.0.1:{port}"
        pin = self.bridge._config["companion_deck"]["pin"]

        async def _run():
            jar = aiohttp.CookieJar(unsafe=True)
            async with aiohttp.ClientSession(cookie_jar=jar) as session:
                async with session.post(f"{base}/api/companion/auth", json={"pin": pin}) as r:
                    self.assertEqual(r.status, 200)
                self.assertEqual(self.bridge.get_companion_deck_status()["active_session_count"], 1)

                # Connect WS using session cookie
                ws = await session.ws_connect(f"{ws_base}/ws/companion")
                first = json.loads(await asyncio.wait_for(ws.receive_str(), timeout=1.0))
                self.assertEqual(first["type"], "full_snapshot")

                # Revoke all sessions -> WS closes immediately & cookie is rejected with 401
                rev = self.bridge.revoke_all_companion_sessions()
                self.assertTrue(rev["success"])
                self.assertEqual(rev["revoked_count"], 1)
                self.assertEqual(rev["status"]["active_session_count"], 0)
                closed_msg = await asyncio.wait_for(ws.receive(), timeout=2.0)
                self.assertIn(closed_msg.type, (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSED))
                await ws.close()

                async with session.get(f"{base}/api/companion/snapshot") as r:
                    self.assertEqual(r.status, 401)

                # New login expires after 6 hours
                async with session.post(f"{base}/api/companion/auth", json={"pin": pin}) as r:
                    self.assertEqual(r.status, 200)
                async with session.get(f"{base}/api/companion/snapshot") as r:
                    self.assertEqual(r.status, 200)

                fake_now[0] += (6 * 3600) + 5.0
                async with session.get(f"{base}/api/companion/snapshot") as r:
                    self.assertEqual(r.status, 401)

        asyncio.run(_run())

    def test_remote_text_and_voice_control(self):
        port = _find_free_port()
        self.bridge.set_companion_deck_enabled(True, port=port, connection_mode="lan")
        base = f"http://127.0.0.1:{port}"
        ws_base = f"ws://127.0.0.1:{port}"
        pin = self.bridge._config["companion_deck"]["pin"]

        uqueue = asyncio.Queue()
        self.bridge._engine.audio = MagicMock()
        self.bridge._engine.audio.utterance_queue = uqueue
        self.bridge._engine._loop = None

        # Build a valid 44.1 kHz stereo 16-bit WAV (~0.1s) to verify 16 kHz mono normalization
        n_frames = 4410
        stereo = np.zeros((n_frames, 2), dtype="<i2")
        stereo[:, 0] = 2500
        stereo[:, 1] = -500
        wav_buf = io.BytesIO()
        with wave.open(wav_buf, "wb") as wf:
            wf.setnchannels(2)
            wf.setsampwidth(2)
            wf.setframerate(44100)
            wf.writeframes(stereo.tobytes())
        stereo_wav = wav_buf.getvalue()

        async def _run():
            jar = aiohttp.CookieJar(unsafe=True)
            async with aiohttp.ClientSession(cookie_jar=jar) as session:
                # Unauthenticated requests rejected with 401
                async with session.post(f"{base}/api/companion/command", json={"text": "hello"}) as r:
                    self.assertEqual(r.status, 401)
                async with session.post(f"{base}/api/companion/voice", data=stereo_wav) as r:
                    self.assertEqual(r.status, 401)

                # Authenticate
                async with session.post(f"{base}/api/companion/auth", json={"pin": pin}) as r:
                    self.assertEqual(r.status, 200)

                # REST text command -> engine.send_text
                async with session.post(
                    f"{base}/api/companion/command",
                    json={"text": "Status report, Seraphina"},
                ) as r:
                    self.assertEqual(r.status, 200)
                    self.assertTrue((await r.json())["success"])
                self.bridge._engine.send_text.assert_called_with("Status report, Seraphina")

                # WebSocket text_command -> engine.send_text
                async with session.ws_connect(f"{ws_base}/ws/companion") as ws:
                    _ = await asyncio.wait_for(ws.receive_str(), timeout=1.0)
                    await ws.send_str(json.dumps({"type": "text_command", "text": "Plot course to Sol"}))
                    ack = json.loads(await asyncio.wait_for(ws.receive_str(), timeout=1.0))
                    self.assertEqual(ack["type"], "command_ack")
                    self.assertTrue(ack["ok"])
                self.bridge._engine.send_text.assert_called_with("Plot course to Sol")

                # Multipart voice upload -> normalized to 16 kHz 16-bit mono WAV & queued
                form = aiohttp.FormData()
                form.add_field("audio", stereo_wav, filename="voice.wav", content_type="audio/wav")
                async with session.post(f"{base}/api/companion/voice", data=form) as r:
                    self.assertEqual(r.status, 200)
                    vres = await r.json()
                    self.assertEqual(vres, {"success": True, "queued": True})

                queued_wav = uqueue.get_nowait()
                with wave.open(io.BytesIO(queued_wav), "rb") as qw:
                    self.assertEqual(qw.getnchannels(), 1)
                    self.assertEqual(qw.getsampwidth(), 2)
                    self.assertEqual(qw.getframerate(), 16000)

                # Oversized (> 5 MB) payload rejected with 413
                too_big = b"RIFF" + b"\x00" * (5 * 1024 * 1024 + 64)
                async with session.post(f"{base}/api/companion/voice", data=io.BytesIO(too_big)) as r:
                    self.assertEqual(r.status, 413)

        asyncio.run(_run())

    def test_tunnel_mode_config_lifecycle_and_qr_url(self):
        port = _find_free_port()
        fake_tun_url = "https://test-soleneth-deck.trycloudflare.com"

        fake_tun = MagicMock()
        fake_tun.is_running = False
        fake_tun.status = "stopped"

        def _fake_start(local_port, on_state_changed=None):
            fake_tun.is_running = True
            fake_tun.status = "running"
            fake_tun.get_info.return_value = {
                "status": "running",
                "message": "Encrypted HTTPS tunnel connected",
                "public_url": fake_tun_url,
                "error": None,
            }
            if callable(on_state_changed):
                on_state_changed()

        def _fake_stop():
            fake_tun.is_running = False
            fake_tun.status = "stopped"
            fake_tun.get_info.return_value = {
                "status": "stopped",
                "message": "",
                "public_url": None,
                "error": None,
            }

        fake_tun.get_info.return_value = {
            "status": "stopped",
            "message": "",
            "public_url": None,
            "error": None,
        }
        fake_tun.start_async.side_effect = _fake_start
        fake_tun.stop.side_effect = _fake_stop
        self.bridge._companion_tunnel = fake_tun

        status = self.bridge.set_companion_deck_enabled(True, port=port, connection_mode="tunnel")
        self.assertTrue(status["running"])
        # Legacy 'tunnel' normalizes cleanly to 'cloudflare_quick'
        self.assertEqual(status["connection_mode"], "cloudflare_quick")
        self.assertEqual(self.bridge._companion_server.host, "127.0.0.1")
        token = self.bridge._config["companion_deck"]["session_token"]
        expected_url = f"{fake_tun_url}/companion?token={token}"
        self.assertEqual(status["url"], expected_url)
        self.assertTrue(status["qr_svg"].startswith("<svg"))
        self.assertFalse(status["firewall"]["supported"])

        # Disabling stops both tunnel and local server
        off_status = self.bridge.set_companion_deck_enabled(False)
        self.assertFalse(off_status["running"])
        fake_tun.stop.assert_called()

    def _make_lightweight_engine(self):
        from core.engine import SolenethEngine

        eng = SolenethEngine.__new__(SolenethEngine)
        eng._companion_server = self.bridge._companion_server
        eng._phone_tts_utterance_active = False
        eng._kill_playback_flag = False
        eng._playback_cancel_event = None
        eng._is_transcribing = False
        eng.is_speaking = True
        eng.is_running = True
        eng.audio = MagicMock()
        eng.audio_player = MagicMock()
        eng.config_getter = lambda: {"api": {"agent_name": "Soleneth"}}
        eng.notify = MagicMock()
        eng._cancel_active_live_stream_turn = MagicMock()
        eng.is_on_demand_mode = lambda: False
        return eng

    def test_phone_tts_routing_mutes_desktop_and_streams_pcm(self):
        port = _find_free_port()
        self.bridge.set_companion_deck_enabled(True, port=port, connection_mode="lan_only")
        ws_base = f"ws://127.0.0.1:{port}"
        token = self.bridge._config["companion_deck"]["session_token"]

        srv = self.bridge._companion_server
        eng = self._make_lightweight_engine()
        self.bridge._engine = eng
        self.bridge.engine = eng

        pcm_sample = (np.arange(1200, dtype="<i2") * 17).tobytes()

        async def _run():
            async with aiohttp.ClientSession() as session:
                async with session.ws_connect(f"{ws_base}/ws/companion?token={token}") as ws:
                    _ = json.loads(await asyncio.wait_for(ws.receive_str(), timeout=1.0))

                    # Enable phone TTS routing
                    await ws.send_str(json.dumps({"type": "set_audio_route", "phone_tts": True}))
                    ack = json.loads(await asyncio.wait_for(ws.receive_str(), timeout=1.0))
                    self.assertEqual(ack, {"type": "audio_route_ack", "phone_tts": True})
                    self.assertTrue(srv.has_active_phone_tts())

                    # Emit 24 kHz PCM via real SolenethEngine method -> desktop muted, binary frame sent to phone
                    routed = eng._emit_tts_pcm_chunk(pcm_sample)
                    self.assertTrue(routed)
                    eng.audio.write_output_chunk.assert_not_called()
                    eng.audio_player.enqueue_chunk.assert_not_called()

                    start_msg = json.loads(await asyncio.wait_for(ws.receive_str(), timeout=1.0))
                    self.assertEqual(start_msg.get("type"), "tts_start")
                    self.assertEqual(start_msg.get("sample_rate"), 24000)
                    self.assertAlmostEqual(float(start_msg.get("playback_speed", 1.0)), 1.0, places=2)
                    self.assertTrue(start_msg.get("pre_scaled"))

                    bin_msg = await asyncio.wait_for(ws.receive(), timeout=1.0)
                    self.assertEqual(bin_msg.type, aiohttp.WSMsgType.BINARY)
                    self.assertEqual(bin_msg.data, pcm_sample)

                    eng._finish_tts_output()
                    end_msg = json.loads(await asyncio.wait_for(ws.receive_str(), timeout=1.0))
                    self.assertEqual(end_msg, {"type": "tts_end"})

                    # Stop playback command cancels generation & broadcasts tts_flush
                    await ws.send_str(json.dumps({"type": "stop_playback"}))
                    flush_msg = json.loads(await asyncio.wait_for(ws.receive_str(), timeout=1.0))
                    self.assertEqual(flush_msg, {"type": "tts_flush"})
                    self.assertTrue(eng._kill_playback_flag)

        asyncio.run(_run())

    def test_phone_tts_auto_reverts_on_disconnect(self):
        port = _find_free_port()
        self.bridge.set_companion_deck_enabled(True, port=port, connection_mode="lan_only")
        ws_base = f"ws://127.0.0.1:{port}"
        token = self.bridge._config["companion_deck"]["session_token"]
        srv = self.bridge._companion_server
        eng = self._make_lightweight_engine()

        async def _run():
            async with aiohttp.ClientSession() as session:
                ws = await session.ws_connect(f"{ws_base}/ws/companion?token={token}")
                _ = await asyncio.wait_for(ws.receive_str(), timeout=1.0)
                await ws.send_str(json.dumps({"type": "set_audio_route", "phone_tts": True}))
                _ = await asyncio.wait_for(ws.receive_str(), timeout=1.0)
                self.assertTrue(srv.has_active_phone_tts())
                await ws.close()

            # Wait briefly for server finally block to run on disconnect
            deadline = time.monotonic() + 1.5
            while srv.has_active_phone_tts() and time.monotonic() < deadline:
                await asyncio.sleep(0.02)
            self.assertFalse(srv.has_active_phone_tts())

        asyncio.run(_run())

        # Desktop speaker path must immediately resume
        pcm_sample = b"\x01\x02" * 240
        routed = eng._emit_tts_pcm_chunk(pcm_sample)
        self.assertFalse(routed)
        eng.audio.write_output_chunk.assert_called_once_with(pcm_sample)

    def test_named_tunnel_token_vault_and_env_subprocess(self):
        port = _find_free_port()
        secret_tok = "eyJhIjoiTestCloudflareNamedTunnelTokenSecret12345"
        named_url = "https://soleneth.example.com"

        # Invalid non-https URL is rejected cleanly
        bad_mode = self.bridge.set_companion_connection_mode("cloudflare_named", "http://insecure.example.com")
        self.assertFalse(bad_mode["success"])

        self.bridge.set_companion_connection_mode("cloudflare_named", named_url)
        save_res = self.bridge.save_companion_tunnel_token(secret_tok)
        self.assertTrue(save_res["success"])
        self.assertTrue(save_res["has_tunnel_token"])
        self.assertEqual(self.bridge._companion_vault.get_secret("companion_cloudflare_tunnel_token"), secret_tok)

        # Verify secret never leaks into config.json or Companion snapshot
        with open(self.config_path, "r", encoding="utf-8") as cf:
            self.assertNotIn(secret_tok, cf.read())
        self.assertNotIn(secret_tok, json.dumps(self.bridge._build_companion_snapshot()))

        # Launch Named Tunnel with mocked Popen and verify token is in env, NOT in argv
        popen_calls = []

        class _FakeProc:
            def __init__(self, cmd, env=None, **_kwargs):
                popen_calls.append({"cmd": list(cmd), "env": dict(env or {})})
                self.stdout = iter(["INF Registered tunnel connection connIndex=0\n"])
                self._terminated = False

            def poll(self):
                return 0 if self._terminated else None

            def terminate(self):
                self._terminated = True

            def wait(self, timeout=None):
                return 0

            def kill(self):
                self._terminated = True

        with patch.object(self.bridge._companion_tunnel, "ensure_binary", return_value=("cloudflared.exe", None)), patch(
            "core.companion_tunnel.subprocess.Popen", side_effect=lambda cmd, **kw: _FakeProc(cmd, **kw)
        ):
            st = self.bridge.set_companion_deck_enabled(True, port=port, connection_mode="cloudflare_named")
            deadline = time.monotonic() + 2.0
            while not popen_calls and time.monotonic() < deadline:
                time.sleep(0.02)
            self.assertTrue(st["running"])
            self.assertEqual(len(popen_calls), 1)
            launched_cmd = popen_calls[0]["cmd"]
            launched_env = popen_calls[0]["env"]
            self.assertEqual(launched_cmd, ["cloudflared.exe", "tunnel", "--no-autoupdate", "run"])
            self.assertNotIn("--token", launched_cmd)
            self.assertNotIn(secret_tok, " ".join(launched_cmd))
            self.assertEqual(launched_env.get("TUNNEL_TOKEN"), secret_tok)

        # Clear token removes it from vault & stops named tunnel
        clr = self.bridge.clear_companion_tunnel_token()
        self.assertTrue(clr["success"])
        self.assertFalse(clr["has_tunnel_token"])
        self.assertIsNone(self.bridge._companion_vault.get_secret("companion_cloudflare_tunnel_token"))

    def test_named_tunnel_qr_url_resolution(self):
        port = _find_free_port()
        named_url = "https://soleneth.customdomain.org"
        fake_tun = MagicMock()
        fake_tun.mode = "named"
        fake_tun.is_running = True
        fake_tun.status = "running"
        fake_tun.public_url = named_url
        fake_tun.get_info.return_value = {
            "mode": "named",
            "status": "running",
            "message": "Cloudflare Named Tunnel connected",
            "public_url": named_url,
            "error": None,
        }
        self.bridge._companion_tunnel = fake_tun
        self.bridge._companion_vault.save_secret("companion_cloudflare_tunnel_token", "tok_dummy_named")
        self.bridge.set_companion_connection_mode("cloudflare_named", named_url)
        st = self.bridge.set_companion_deck_enabled(True, port=port, connection_mode="cloudflare_named")

        token = self.bridge._config["companion_deck"]["session_token"]
        expected_url = f"{named_url}/companion?token={token}"
        self.assertEqual(st["connection_mode"], "cloudflare_named")
        self.assertEqual(st["url"], expected_url)
        self.assertTrue(st["qr_svg"].startswith("<svg"))
        self.assertFalse(st["firewall"]["supported"])
        self._assert_qr_matrix_roundtrip(expected_url)

    def test_documents_endpoints_and_drive_sync_action(self):
        port = _find_free_port()
        self.bridge.set_companion_deck_enabled(True, port=port, connection_mode="lan_only")
        base = f"http://127.0.0.1:{port}"
        pin = self.bridge._config["companion_deck"]["pin"]

        sample_docs = [
            {
                "category": "dossiers",
                "filename": "alpha_brief.md",
                "title": "Alpha Brief",
                "size_label": "2.4 KB",
                "modified_label": "Just now",
            }
        ]
        sample_doc_detail = {
            "success": True,
            "category": "dossiers",
            "document": {
                "filename": "alpha_brief.md",
                "title": "Alpha Brief",
                "rendered_html": "<h1>Alpha Brief</h1><p>Executive summary.</p>",
                "plain_text": "Alpha Brief\nExecutive summary.",
            },
        }
        drive_url = "https://docs.google.com/document/d/abc123/edit"

        with patch.object(self.bridge, "get_documents", return_value={"success": True, "category": "dossiers", "documents": sample_docs, "total": 1}), \
             patch.object(self.bridge, "get_document_content", return_value=sample_doc_detail), \
             patch.object(self.bridge, "sync_document_to_drive", return_value={"success": True, "url": drive_url, "drive_folder": "/Soleneth/dossiers"}) as mock_sync:

            async def _run():
                jar = aiohttp.CookieJar(unsafe=True)
                async with aiohttp.ClientSession(cookie_jar=jar) as session:
                    # 401 when unauthenticated
                    async with session.get(f"{base}/api/companion/documents?category=dossiers") as r:
                        self.assertEqual(r.status, 401)
                    async with session.get(f"{base}/api/companion/documents/content?category=dossiers&filename=alpha_brief.md") as r:
                        self.assertEqual(r.status, 401)

                    async with session.post(f"{base}/api/companion/auth", json={"pin": pin}) as r:
                        self.assertEqual(r.status, 200)

                    async with session.get(f"{base}/api/companion/documents?category=dossiers") as r:
                        self.assertEqual(r.status, 200)
                        data = await r.json()
                        self.assertTrue(data["success"])
                        self.assertEqual(data["documents"][0]["filename"], "alpha_brief.md")

                    async with session.get(f"{base}/api/companion/documents/content?category=dossiers&filename=alpha_brief.md") as r:
                        self.assertEqual(r.status, 200)
                        c_data = await r.json()
                        self.assertEqual(c_data["document"]["title"], "Alpha Brief")
                        self.assertIn("Executive summary", c_data["document"]["rendered_html"])

                    async with session.post(
                        f"{base}/api/companion/action",
                        json={"action": "sync_document_to_drive", "payload": {"category": "dossiers", "filename": "alpha_brief.md"}},
                    ) as r:
                        self.assertEqual(r.status, 200)
                        s_data = await r.json()
                        self.assertTrue(s_data["ok"])
                        self.assertEqual(s_data["url"], drive_url)

            asyncio.run(_run())
            mock_sync.assert_called_once_with("dossiers", "alpha_brief.md", open_in_browser=False)

    def test_mic_handedness_and_hud_colors_in_snapshot(self):
        port = _find_free_port()
        self.bridge.set_companion_deck_enabled(True, port=port, connection_mode="lan_only")
        ws_base = f"ws://127.0.0.1:{port}"
        token = self.bridge._config["companion_deck"]["session_token"]

        snap = self.bridge._build_companion_snapshot()
        self.assertEqual(snap["ui_prefs"]["mic_handedness"], "right")
        self.assertEqual(
            set(snap["ui_prefs"]["hud_colors"].keys()),
            {"standby", "listening", "thinking", "executing", "speaking"},
        )

        async def _run():
            async with aiohttp.ClientSession() as session:
                async with session.ws_connect(f"{ws_base}/ws/companion?token={token}") as ws:
                    first = json.loads(await asyncio.wait_for(ws.receive_str(), timeout=1.0))
                    self.assertEqual(first["data"]["ui_prefs"]["mic_handedness"], "right")

                    res = self.bridge.set_companion_mic_handedness("left")
                    self.assertTrue(res["success"])
                    self.assertEqual(res["mic_handedness"], "left")
                    self.assertEqual(self.bridge._config["companion_deck"]["mic_handedness"], "left")

                    evt = json.loads(await asyncio.wait_for(ws.receive_str(), timeout=1.0))
                    self.assertEqual(evt["type"], "ui_prefs_updated")
                    self.assertEqual(evt["data"]["mic_handedness"], "left")

        asyncio.run(_run())

    def test_refresh_companion_tunnel_restarts_quick_tunnel(self):
        port = _find_free_port()
        fake_tun = MagicMock()
        fake_tun.mode = "quick"
        fake_tun.is_running = False
        fake_tun.status = "stopped"
        calls = {"n": 0}

        def _fake_start(local_port, on_state_changed=None):
            calls["n"] += 1
            fake_url = f"https://refresh-{calls['n']}.trycloudflare.com"
            fake_tun.is_running = True
            fake_tun.status = "running"
            fake_tun.get_info.return_value = {
                "mode": "quick",
                "status": "running",
                "message": "Encrypted HTTPS tunnel connected",
                "public_url": fake_url,
                "error": None,
            }
            if callable(on_state_changed):
                on_state_changed()

        def _fake_stop():
            fake_tun.is_running = False
            fake_tun.status = "stopped"
            fake_tun.get_info.return_value = {
                "mode": "quick",
                "status": "stopped",
                "message": "",
                "public_url": None,
                "error": None,
            }

        fake_tun.start_async.side_effect = _fake_start
        fake_tun.stop.side_effect = _fake_stop
        self.bridge._companion_tunnel = fake_tun

        st1 = self.bridge.set_companion_deck_enabled(True, port=port, connection_mode="cloudflare_quick")
        self.assertIn("refresh-1.trycloudflare.com", st1["url"])

        ref = self.bridge.refresh_companion_tunnel()
        self.assertTrue(ref["success"])
        self.assertIn("refresh-2.trycloudflare.com", ref["status"]["url"])
        self.assertEqual(calls["n"], 2)

    def test_sessions_persist_across_restart_and_custom_pin(self):
        from core.companion_server import CompanionServer
        from security.token_vault import OAuthTokenVault

        vault_path = os.path.join(os.path.dirname(self.bridge._config_path), "test_sessions_vault.json")
        vault = OAuthTokenVault(vault_path=vault_path)
        now = 1_700_000_000.0
        srv1 = CompanionServer(
            snapshot_provider=lambda: {},
            action_handler=lambda *a: {},
            pin="123456",
            session_token="tok",
            session_ttl_hours=168,
            sessions_store=vault,
            time_fn=lambda: now,
        )
        sid, _ = srv1._create_session()
        self.assertTrue(srv1._is_valid_session_id(sid))

        # Simulated Soleneth restart backed by the same DPAPI vault preserves session
        srv2 = CompanionServer(
            snapshot_provider=lambda: {},
            action_handler=lambda *a: {},
            pin="123456",
            session_token="tok",
            session_ttl_hours=168,
            sessions_store=vault,
            time_fn=lambda: now + 60.0,
        )
        self.assertTrue(srv2._is_valid_session_id(sid))

        # Revoke all clears vault storage
        srv2.revoke_all_sessions()
        srv3 = CompanionServer(
            snapshot_provider=lambda: {},
            action_handler=lambda *a: {},
            pin="123456",
            session_token="tok",
            sessions_store=vault,
            time_fn=lambda: now + 60.0,
        )
        self.assertFalse(srv3._is_valid_session_id(sid))

        # Custom 6-digit PIN validation & update without disconnecting active sessions
        bad = self.bridge.set_companion_pin("123ab")
        self.assertFalse(bad["success"])
        good = self.bridge.set_companion_pin("246810")
        self.assertTrue(good["success"])
        self.assertEqual(good["pin"], "246810")
        self.assertEqual(good["status"]["pin"], "246810")
        self.assertTrue(self.bridge._companion_server._verify_pin("246810"))

    def test_construction_projects_hide_completed_and_renumber_sequentially(self):
        from core.companion_server import _extract_construction_sites_source

        gm = MagicMock()
        gm.data = {"active_profile": "elite_dangerous"}
        gm.active_telemetry_adapter = None
        gm.get_profile.return_value = {
            "tracked_projects": {
                "proj_done": {
                    "name": "Orbital Alpha",
                    "entity_id": "e1",
                    "system": "Sol",
                    "complete": True,
                    "updated_at": 400.0,
                    "resources": [{"name": "Steel", "required": 100, "delivered": 100, "remaining": 0}],
                },
                "proj_zero_rem": {
                    "name": "Outpost Beta",
                    "entity_id": "e2",
                    "system": "Lave",
                    "complete": False,
                    "updated_at": 350.0,
                    "resources": [{"name": "Titanium", "required": 80, "delivered": 80, "remaining": 0}],
                },
                "proj_a": {
                    "name": "Coriolis Gamma",
                    "entity_id": "e3",
                    "system": "Deciat",
                    "updated_at": 300.0,
                    "resources": [{"name": "Aluminium", "required": 200, "delivered": 50, "remaining": 150}],
                },
                "proj_b": {
                    "name": "Planetary Delta",
                    "entity_id": "e4",
                    "system": "Khun",
                    "updated_at": 200.0,
                    "resources": [{"name": "CMM Composite", "required": 100, "delivered": 10, "remaining": 90}],
                },
            },
            "known_pois": {
                "poi_3": {"entity_id": "e3", "site_number": 5, "aliases": ["Gamma"]},
                "poi_4": {"entity_id": "e4", "site_number": 9, "aliases": ["Delta"]},
            },
        }

        res = _extract_construction_sites_source(game_mgr=gm, game_id="elite_dangerous", adapter_state={})
        projs = res["projects"]
        self.assertEqual([p["id"] for p in projs], ["proj_a", "proj_b"])
        self.assertEqual([p["site_number"] for p in projs], [1, 2])
        self.assertEqual(projs[0]["aliases"], ["Gamma"])

    def test_module_companion_panel_discovery_and_auth_endpoint(self):
        from core.game_modules import get_game_companion_panel

        ed_panel = get_game_companion_panel("elite_dangerous")
        self.assertTrue(ed_panel["has_panel"])
        self.assertIn("soleneth:action", ed_panel["html"])
        self.assertIn("project-accordion", ed_panel["html"])

        other_panel = get_game_companion_panel("crimson_desert")
        self.assertFalse(other_panel["has_panel"])
        self.assertIsNone(other_panel["html"])

        port = _find_free_port()
        status = self.bridge.set_companion_deck_enabled(True, port=port)
        base = f"http://127.0.0.1:{status['port']}"
        pin = self.bridge._config["companion_deck"]["pin"]

        async def _run():
            jar = aiohttp.CookieJar(unsafe=True)
            async with aiohttp.ClientSession(cookie_jar=jar) as session:
                async with session.get(f"{base}/api/companion/game-panel/elite_dangerous") as r_unauth:
                    self.assertEqual(r_unauth.status, 401)
                async with session.post(f"{base}/api/companion/auth", json={"pin": pin}) as r_auth:
                    self.assertEqual(r_auth.status, 200)
                async with session.get(f"{base}/api/companion/game-panel/elite_dangerous") as r_panel:
                    self.assertEqual(r_panel.status, 200)
                    pdata = await r_panel.json()
                    self.assertTrue(pdata["has_panel"])
                    self.assertEqual(pdata["game_id"], "elite_dangerous")
                    self.assertIn("Elite Dangerous — Companion Deck", pdata["html"])

        asyncio.run(_run())

    def test_preview_mode_ws_http_and_ui_version_headers(self):
        from core.companion_server import COMPANION_UI_VERSION

        # Ensure game isn't marked live so preview mode is active, and seed elite_dangerous_64 profile
        self.dummy_game_mgr.game_mode_enabled = False
        self.dummy_game_mgr.data["profiles"]["elite_dangerous_64"] = {
            **self.dummy_game_mgr.data["profiles"]["elite_dangerous"],
            "module_id": "elite_dangerous",
        }
        self.dummy_game_mgr.data["active_profile"] = "elite_dangerous_64"

        port = _find_free_port()
        status = self.bridge.set_companion_deck_enabled(True, port=port)
        base = f"http://127.0.0.1:{status['port']}"
        ws_url = f"ws://127.0.0.1:{status['port']}/ws/companion"
        pin = self.bridge._config["companion_deck"]["pin"]

        async def _run():
            jar = aiohttp.CookieJar(unsafe=True)
            async with aiohttp.ClientSession(cookie_jar=jar) as session:
                async with session.post(f"{base}/api/companion/auth", json={"pin": pin}) as r_auth:
                    self.assertEqual(r_auth.status, 200)

                # 1. Served HTML rewrites companion.css and companion.js query params to COMPANION_UI_VERSION
                async with session.get(f"{base}/companion") as r_html:
                    self.assertEqual(r_html.status, 200)
                    html_txt = await r_html.text()
                    self.assertIn(f"companion.css?v={COMPANION_UI_VERSION}", html_txt)
                    self.assertIn(f"companion.js?v={COMPANION_UI_VERSION}", html_txt)

                # 2. WS preview_game_module sets game_preview in both context & snapshot (no clobber to chat)
                async with session.ws_connect(ws_url) as ws:
                    init_msg = json.loads(await asyncio.wait_for(ws.receive_str(), timeout=1.0))
                    self.assertEqual(init_msg["type"], "full_snapshot")

                    await ws.send_str(json.dumps({
                        "type": "preview_game_module",
                        "module_id": "elite_dangerous_64",
                        "game_id": "elite_dangerous_64",
                    }))

                    seen = {}
                    for _ in range(6):
                        try:
                            pkt = json.loads(await asyncio.wait_for(ws.receive_str(), timeout=0.5))
                        except asyncio.TimeoutError:
                            break
                        seen[pkt["type"]] = pkt
                        if "preview_ack" in seen and "full_snapshot" in seen:
                            break

                    self.assertIn("preview_ack", seen)
                    ack = seen["preview_ack"]
                    self.assertTrue(ack["ok"])
                    self.assertEqual(ack["context"]["mode"], "game_preview")
                    self.assertTrue(ack["context"]["preview_mode"])
                    self.assertEqual(ack["snapshot"]["context"]["mode"], "game_preview")
                    self.assertEqual(
                        ack["snapshot"]["companion_panel"],
                        {"has_panel": True, "game_id": "elite_dangerous_64", "panel_label": "Bridge"},
                    )
                    if "full_snapshot" in seen:
                        self.assertEqual(seen["full_snapshot"]["data"]["context"]["mode"], "game_preview")
                        self.assertTrue(seen["full_snapshot"]["data"]["companion_panel"]["has_panel"])

                    # Exit preview via WS
                    await ws.send_str(json.dumps({"type": "exit_game_preview"}))
                    exit_ack = None
                    for _ in range(5):
                        pkt = json.loads(await asyncio.wait_for(ws.receive_str(), timeout=1.0))
                        if pkt["type"] == "preview_ack":
                            exit_ack = pkt
                            break
                    self.assertIsNotNone(exit_ack)
                    self.assertTrue(exit_ack["ok"])
                    self.assertFalse(exit_ack["context"]["preview_mode"])
                    self.assertEqual(exit_ack["context"]["mode"], "chat")

                # 3. HTTP fallback via /api/companion/action works for both preview enter and exit
                async with session.post(
                    f"{base}/api/companion/action",
                    json={"action": "preview_game_module", "payload": {"module_id": "elite_dangerous_64"}},
                ) as r_prev:
                    self.assertEqual(r_prev.status, 200)
                    pdata = await r_prev.json()
                    self.assertTrue(pdata["ok"])
                    self.assertEqual(pdata["context"]["mode"], "game_preview")
                    self.assertEqual(pdata["snapshot"]["context"]["mode"], "game_preview")
                    self.assertTrue(pdata["snapshot"]["companion_panel"]["has_panel"])

                async with session.post(
                    f"{base}/api/companion/action",
                    json={"action": "exit_game_preview", "payload": {}},
                ) as r_exit:
                    self.assertEqual(r_exit.status, 200)
                    edata = await r_exit.json()
                    self.assertTrue(edata["ok"])
                    self.assertFalse(edata["context"]["preview_mode"])
                    self.assertEqual(edata["context"]["mode"], "chat")

        asyncio.run(_run())

    def test_named_tunnel_auto_reconnect_and_system_resume_wake(self):
        from core.companion_tunnel import CompanionTunnelManager

        # 1. Unexpected exit auto-reconnects via backoff supervisor
        tun = CompanionTunnelManager(reconnect_base_delay=0.05, reconnect_max_delay=0.2)
        calls = {"n": 0}

        class _ProcAttempt:
            def __init__(self, attempt_idx: int):
                self.attempt_idx = attempt_idx
                self._terminated = False
                if attempt_idx == 1:
                    self.stdout = iter(["ERR connection closed\n"])
                else:
                    self.stdout = iter(["INF Registered tunnel connection connIndex=0\n"])

            def poll(self):
                if self._terminated:
                    return 0
                # Attempt 1 exits immediately after stdout ends; attempt 2 stays alive
                return 1 if self.attempt_idx == 1 else None

            def terminate(self):
                self._terminated = True

            def wait(self, timeout=None):
                return 0

            def kill(self):
                self._terminated = True

        def _fake_popen(*_a, **_kw):
            calls["n"] += 1
            return _ProcAttempt(calls["n"])

        try:
            with patch.object(tun, "ensure_binary", return_value=("cloudflared.exe", None)), \
                 patch("core.companion_tunnel.subprocess.Popen", side_effect=_fake_popen):
                tun.start_named_async("tok_reconnect_test", "https://deck.example.com")
                deadline = time.monotonic() + 3.0
                while (calls["n"] < 2 or tun.status != "running") and time.monotonic() < deadline:
                    time.sleep(0.02)
                self.assertGreaterEqual(calls["n"], 2)
                self.assertEqual(tun.status, "running")
        finally:
            tun.stop()

        # 2. notify_system_resume wakes a long backoff immediately (<0.5s) and stop() exits fast
        tun2 = CompanionTunnelManager(reconnect_base_delay=60.0, reconnect_max_delay=60.0)
        calls2 = {"n": 0}
        try:
            with patch.object(tun2, "ensure_binary", return_value=("cloudflared.exe", None)), \
                 patch("core.companion_tunnel.subprocess.Popen", side_effect=lambda *_a, **_kw: (calls2.__setitem__("n", calls2["n"] + 1) or _ProcAttempt(calls2["n"]))):
                tun2.start_named_async("tok_wake_test", "https://deck.example.com")
                deadline = time.monotonic() + 2.0
                while (calls2["n"] < 1 or tun2._reconnect_attempts < 1) and time.monotonic() < deadline:
                    time.sleep(0.02)
                self.assertEqual(calls2["n"], 1)
                self.assertEqual(tun2.status, "starting")

                t0 = time.monotonic()
                woke = tun2.notify_system_resume()
                self.assertTrue(woke)
                deadline2 = time.monotonic() + 2.0
                while (calls2["n"] < 2 or tun2.status != "running") and time.monotonic() < deadline2:
                    time.sleep(0.02)
                elapsed = time.monotonic() - t0
                self.assertEqual(calls2["n"], 2)
                self.assertEqual(tun2.status, "running")
                self.assertLess(elapsed, 0.8)
        finally:
            t_stop = time.monotonic()
            tun2.stop()
            self.assertLess(time.monotonic() - t_stop, 1.5)


if __name__ == "__main__":
    unittest.main()
