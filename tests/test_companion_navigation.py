"""
Phase 1.5 Unit Tests: Companion Navigation Drawer, Remote Modes, Game Preview & GitHub Module Browser
"""
import asyncio
import json
import os
import tempfile
import unittest

import aiohttp

from core.companion_server import COMPANION_COOKIE_NAME, CompanionServer
from core.module_manager import ModuleManager


class TestCompanionNavigationPhase15(unittest.TestCase):
    def _build_test_server(self, tmp_dir: str, http_fetcher=None):
        desktop_state = {
            "mode": "chat",
            "context_id": "default",
            "title": "General Chat",
            "live_game_running": False,
            "live_game_id": "",
            "live_game_name": "",
            "macros_executed": [],
            "modules_updated_events": [],
        }

        mod_dir = os.path.join(tmp_dir, "game_modules")
        os.makedirs(mod_dir, exist_ok=True)
        sample_mod = {
            "module_id": "crimson_desert",
            "display_name": "Crimson Desert",
            "version": "1.0.0",
            "description": "Action RPG HUD module",
            "author": "Soleneth",
            "process_names": ["CrimsonDesert.exe"],
            "macros": {"heal": {"label": "Use Potion"}},
            "companion_tabs": [
                {"id": "quests", "label": "Quests", "icon": "🧭", "widget": "objectives", "source": "active_quests_and_scratchpad"}
            ],
        }
        with open(os.path.join(mod_dir, "crimson_desert.solenethmodule.json"), "w", encoding="utf-8") as f:
            json.dump(sample_mod, f)

        server_ref = {"srv": None}

        def _on_mods_updated(payload):
            desktop_state["modules_updated_events"].append(payload)
            if server_ref["srv"] is not None:
                server_ref["srv"].broadcast("modules_updated", payload)

        mod_mgr = ModuleManager(
            user_modules_dir=mod_dir,
            extra_dirs=[mod_dir],
            on_modules_updated=_on_mods_updated,
            http_fetcher=http_fetcher,
        )

        def _context_provider():
            return {
                "mode": desktop_state["mode"],
                "context_id": desktop_state["context_id"],
                "title": desktop_state["title"],
                "live_game_running": desktop_state["live_game_running"],
                "live_game_id": desktop_state["live_game_id"],
                "live_game_name": desktop_state["live_game_name"],
            }

        def _mode_switch(action, payload):
            if action == "list_campaigns":
                return {"ok": True, "campaigns": [{"id": "elf_hunt", "title": "Elf Hunt"}], "active_campaign": "elf_hunt"}
            if action == "list_projects":
                return {"ok": True, "projects": [{"id": "soleneth_docs", "name": "Soleneth Docs"}], "active_project": "soleneth_docs"}
            if action == "select_campaign":
                cid = payload.get("campaign_id")
                desktop_state["mode"] = "ttrpg"
                desktop_state["context_id"] = cid
                desktop_state["title"] = "Elf Hunt" if cid == "elf_hunt" else cid
                return {"ok": True}
            if action == "select_project":
                pid = payload.get("project_id")
                desktop_state["mode"] = "project"
                desktop_state["context_id"] = pid
                desktop_state["title"] = "Soleneth Docs" if pid == "soleneth_docs" else pid
                return {"ok": True}
            if action == "create_project":
                pname = str(payload.get("name") or "").strip()
                pid = pname.lower().replace(" ", "_")
                desktop_state["mode"] = "project"
                desktop_state["context_id"] = pid
                desktop_state["title"] = pname
                return {"ok": True, "project": {"id": pid, "name": pname}}
            if action == "list_games":
                return {
                    "ok": True,
                    "games": [
                        {"id": "crimson_desert", "name": "Crimson Desert", "module_id": "crimson_desert", "is_running": False},
                        {"id": "elite_dangerous_64", "name": "Elite Dangerous", "module_id": "elite_dangerous", "is_running": False},
                    ],
                }
            if action == "resolve_game":
                gid = str(payload.get("game_id") or "")
                if gid == "elite_dangerous_64":
                    return {"ok": True, "game": {"id": "elite_dangerous_64", "name": "Elite Dangerous", "module_id": "elite_dangerous"}}
                if gid == "crimson_desert":
                    return {"ok": True, "game": {"id": "crimson_desert", "name": "Crimson Desert", "module_id": "crimson_desert"}}
                return {"ok": False}
            if action == "get_character_sheet":
                cid = str(payload.get("char_id") or "")
                if cid == "char_joe":
                    return {
                        "ok": True,
                        "character": {
                            "id": "char_joe",
                            "name": "Joe",
                            "current_health": 175,
                            "max_health": 175,
                            "armor_class": 15,
                            "attributes": {"Strength": 18, "Dexterity": 15, "Constitution": 17, "Intelligence": 16, "Wisdom": 15, "Charisma": 18},
                            "weapons": [{"name": "Unarmed Strike", "atk_bonus": "+10", "damage": "5 Bludgeoning"}],
                        },
                    }
                return {"ok": False, "error": "Character not found"}
            if action == "set_mode":
                desktop_state["mode"] = "chat"
                desktop_state["context_id"] = "default"
                desktop_state["title"] = "General Chat"
                return {"ok": True}
            return {"ok": False}

        def _action_handler(action, payload):
            if action == "trigger_macro":
                desktop_state["macros_executed"].append(payload.get("macro_id"))
                return {"ok": True}
            return {"ok": True}

        def _snapshot_provider():
            prev_id = getattr(server_ref["srv"], "_preview_module_id", None) if server_ref["srv"] else None
            if prev_id == "elite_dangerous_64" and not desktop_state["live_game_running"]:
                return {
                    "context": _context_provider(),
                    "active_game": {"mode": "game_preview", "game_id": "elite_dangerous_64", "title": "Preview: Elite Dangerous", "is_running": False, "preview_mode": True},
                    "companion_tabs": [
                        {"id": "hud", "label": "HUD", "icon": "🎙️", "widget": "hud", "source": "live_hud"},
                        {"id": "cargo", "label": "Cargo", "icon": "📦", "widget": "inventory", "source": "cargo"},
                        {"id": "plotter", "label": "Plotter", "icon": "🛰️", "widget": "plotter", "source": "ed_plotter"},
                        {"id": "projects", "label": "Projects", "icon": "🏗️", "widget": "projects", "source": "construction_sites"},
                    ],
                    "tab_data": {"cargo": {"items": [{"name": "Tritium", "count": 40}]}},
                    "recent_transcript": [],
                }
            return {"context": _context_provider(), "recent_transcript": []}

        srv = CompanionServer(
            snapshot_provider=_snapshot_provider,
            action_handler=_action_handler,
            pin="123456",
            session_token="test-secret-token-xyz",
            context_provider=_context_provider,
            mode_switch_handler=_mode_switch,
            module_manager=mod_mgr,
            read_aloud_handler=lambda cat, doc: {"ok": True, "speaking": True, "doc_id": doc},
        )
        server_ref["srv"] = srv
        return srv, mod_mgr, desktop_state

    def test_auth_enforcement_all_new_routes_return_401(self):
        async def _run():
            with tempfile.TemporaryDirectory() as tmp:
                srv, _, _ = self._build_test_server(tmp)
                app = srv._build_app()
                runner = aiohttp.web.AppRunner(app)
                await runner.setup()
                site = aiohttp.web.TCPSite(runner, "127.0.0.1", 0)
                await site.start()
                port = site._server.sockets[0].getsockname()[1]
                base = f"http://127.0.0.1:{port}"
                try:
                    async with aiohttp.ClientSession(cookie_jar=aiohttp.CookieJar(unsafe=True)) as client:
                        get_routes = [
                            "/api/companion/context",
                            "/api/companion/campaigns",
                            "/api/companion/projects",
                            "/api/companion/modules/local",
                            "/api/companion/modules/repo",
                            "/api/companion/modules/crimson_desert/download",
                        ]
                        for r in get_routes:
                            async with client.get(base + r) as resp:
                                self.assertEqual(resp.status, 401, f"Expected 401 for unauthenticated GET {r}")
                        async with client.post(base + "/api/companion/modules/install", json={"module_id": "x"}) as resp:
                            self.assertEqual(resp.status, 401)
                        async with client.post(base + "/api/companion/projects/create", json={"name": "Test"}) as resp:
                            self.assertEqual(resp.status, 401)
                finally:
                    await runner.cleanup()

        asyncio.run(_run())

    def test_ws_mode_switching_updates_desktop_and_broadcasts_context(self):
        async def _run():
            with tempfile.TemporaryDirectory() as tmp:
                srv, _, desktop_state = self._build_test_server(tmp)
                app = srv._build_app()
                runner = aiohttp.web.AppRunner(app)
                await runner.setup()
                site = aiohttp.web.TCPSite(runner, "127.0.0.1", 0)
                await site.start()
                port = site._server.sockets[0].getsockname()[1]
                base = f"http://127.0.0.1:{port}"
                srv._loop = asyncio.get_running_loop()
                srv._running = True
                try:
                    async with aiohttp.ClientSession(cookie_jar=aiohttp.CookieJar(unsafe=True)) as client:
                        async with client.post(f"{base}/api/companion/auth", json={"pin": "123456"}) as auth_resp:
                            self.assertEqual(auth_resp.status, 200)
                        async with client.ws_connect(f"{base}/ws/companion") as ws:
                            init_msg = await ws.receive_json()
                            self.assertEqual(init_msg["type"], "full_snapshot")

                            # 1. Select TTRPG Campaign (verifies context_updated + full_snapshot auto-refresh)
                            await ws.send_json({"type": "select_campaign", "campaign_id": "elf_hunt"})
                            seen_types = []
                            for _ in range(5):
                                msg = await asyncio.wait_for(ws.receive_json(), timeout=2.0)
                                seen_types.append(msg["type"])
                                if msg["type"] == "context_updated":
                                    self.assertEqual(msg["data"]["mode"], "ttrpg")
                                    self.assertEqual(msg["data"]["context_id"], "elf_hunt")
                                if msg["type"] == "campaign_selected":
                                    self.assertIsInstance(msg.get("snapshot"), dict)
                                if "context_updated" in seen_types and "full_snapshot" in seen_types and "campaign_selected" in seen_types:
                                    break
                            self.assertIn("context_updated", seen_types)
                            self.assertIn("full_snapshot", seen_types)
                            self.assertEqual(desktop_state["mode"], "ttrpg")
                            self.assertEqual(desktop_state["context_id"], "elf_hunt")

                            # 2. Select Project
                            await ws.send_json({"type": "select_project", "project_id": "soleneth_docs"})
                            seen_proj = []
                            for _ in range(5):
                                msg = await asyncio.wait_for(ws.receive_json(), timeout=2.0)
                                seen_proj.append(msg["type"])
                                if msg["type"] == "context_updated":
                                    self.assertEqual(msg["data"]["mode"], "project")
                                    self.assertEqual(msg["data"]["context_id"], "soleneth_docs")
                                if "context_updated" in seen_proj and "full_snapshot" in seen_proj and "project_selected" in seen_proj:
                                    break
                            self.assertIn("context_updated", seen_proj)
                            self.assertIn("full_snapshot", seen_proj)
                            self.assertEqual(desktop_state["mode"], "project")
                            self.assertEqual(desktop_state["context_id"], "soleneth_docs")
                finally:
                    await runner.cleanup()

        asyncio.run(_run())

    def test_preview_macro_safety_and_game_hotswap(self):
        async def _run():
            with tempfile.TemporaryDirectory() as tmp:
                srv, _, desktop_state = self._build_test_server(tmp)
                app = srv._build_app()
                runner = aiohttp.web.AppRunner(app)
                await runner.setup()
                site = aiohttp.web.TCPSite(runner, "127.0.0.1", 0)
                await site.start()
                port = site._server.sockets[0].getsockname()[1]
                base = f"http://127.0.0.1:{port}"
                srv._loop = asyncio.get_running_loop()
                srv._running = True
                try:
                    async with aiohttp.ClientSession(cookie_jar=aiohttp.CookieJar(unsafe=True)) as client:
                        async with client.post(f"{base}/api/companion/auth", json={"pin": "123456"}) as auth_resp:
                            self.assertEqual(auth_resp.status, 200)
                        async with client.ws_connect(f"{base}/ws/companion") as ws:
                            await ws.receive_json()  # full_snapshot

                            # Enter preview mode for crimson_desert
                            await ws.send_json({"type": "preview_game_module", "module_id": "crimson_desert"})
                            got_preview = False
                            for _ in range(3):
                                msg = await asyncio.wait_for(ws.receive_json(), timeout=2.0)
                                if msg["type"] == "preview_ack":
                                    self.assertTrue(msg["ok"])
                                    self.assertEqual(msg["context"]["mode"], "game_preview")
                                    got_preview = True
                                    break
                            self.assertTrue(got_preview)

                            # Drain any pending context_updated
                            await asyncio.sleep(0.05)

                            # Attempt macro via REST with preview_mode=True -> rejected, never executed
                            async with client.post(
                                f"{base}/api/companion/action",
                                json={"action": "trigger_macro", "payload": {"macro_id": "heal", "preview_mode": True}},
                            ) as resp:
                                r_json = await resp.json()
                                self.assertFalse(r_json["ok"])
                                self.assertTrue(r_json.get("preview_mode"))
                            self.assertEqual(desktop_state["macros_executed"], [])

                            # Attempt macro via WS while in preview mode -> rejected
                            await ws.send_json({"type": "trigger_macro", "macro_id": "heal", "preview_mode": True})
                            while True:
                                msg = await asyncio.wait_for(ws.receive_json(), timeout=2.0)
                                if msg["type"] == "macro_ack":
                                    self.assertFalse(msg["ok"])
                                    self.assertTrue(msg.get("preview_mode"))
                                    break
                            self.assertEqual(desktop_state["macros_executed"], [])

                            # Auto Hot-Swap: game_launched clears preview and switches to game_live
                            desktop_state["live_game_running"] = True
                            desktop_state["live_game_id"] = "elite_dangerous"
                            desktop_state["live_game_name"] = "Elite Dangerous"
                            srv.notify_game_launched("elite_dangerous", "Elite Dangerous")
                            seen_launch = []
                            for _ in range(4):
                                msg = await asyncio.wait_for(ws.receive_json(), timeout=2.0)
                                seen_launch.append(msg["type"])
                                if msg["type"] == "context_updated":
                                    self.assertEqual(msg["data"]["mode"], "game_live")
                                    self.assertFalse(msg["data"]["preview_mode"])
                                if "game_launched" in seen_launch and "context_updated" in seen_launch:
                                    break
                            self.assertIn("game_launched", seen_launch)

                            # Auto Hot-Swap: game_closed restores default chat HUD
                            desktop_state["live_game_running"] = False
                            desktop_state["live_game_id"] = ""
                            desktop_state["live_game_name"] = ""
                            desktop_state["mode"] = "chat"
                            srv.notify_game_closed("elite_dangerous")
                            seen_close = []
                            for _ in range(4):
                                msg = await asyncio.wait_for(ws.receive_json(), timeout=2.0)
                                seen_close.append(msg["type"])
                                if msg["type"] == "context_updated":
                                    self.assertEqual(msg["data"]["mode"], "chat")
                                if "game_closed" in seen_close and "context_updated" in seen_close:
                                    break
                            self.assertIn("game_closed", seen_close)
                finally:
                    await runner.cleanup()

        asyncio.run(_run())

    def test_repo_validation_and_remote_install_broadcasts_modules_updated(self):
        valid_payload = json.dumps({
            "module_id": "star_citizen",
            "display_name": "Star Citizen",
            "version": "1.2.0",
            "description": "Space sim module",
            "author": "Community",
            "process_names": ["StarCitizen.exe"],
        }).encode("utf-8")

        def _fake_fetcher(url: str, timeout: float = 10.0) -> bytes:
            if "malformed" in url:
                return b"{not valid json!!!"
            return valid_payload

        with tempfile.TemporaryDirectory() as tmp:
            _, mod_mgr, desktop_state = self._build_test_server(tmp, http_fetcher=_fake_fetcher)

            # 1. Rejects untrusted host
            bad_host = mod_mgr.install_repo_module(
                "star_citizen",
                download_url="https://evil.example.com/star_citizen.solenethmodule.json",
            )
            self.assertFalse(bad_host["ok"])
            self.assertIn("Untrusted", bad_host["error"])

            # 2. Rejects malformed JSON even from trusted GitHub host
            bad_json = mod_mgr.install_repo_module(
                "malformed_mod",
                download_url="https://raw.githubusercontent.com/soleneth-ai/soleneth-modules/main/malformed.solenethmodule.json",
            )
            self.assertFalse(bad_json["ok"])
            self.assertIn("Malformed JSON", bad_json["error"])

            # 3. Accepts valid solenethmodule.json from trusted GitHub host, writes locally, broadcasts modules_updated
            good = mod_mgr.install_repo_module(
                "star_citizen",
                download_url="https://raw.githubusercontent.com/soleneth-ai/soleneth-modules/main/star_citizen.solenethmodule.json",
            )
            self.assertTrue(good["ok"])
            self.assertTrue(os.path.isfile(good["file_path"]))
            self.assertEqual(good["module"]["id"], "star_citizen")
            self.assertEqual(len(desktop_state["modules_updated_events"]), 1)
            self.assertEqual(desktop_state["modules_updated_events"][0]["module_id"], "star_citizen")

    def test_ttrpg_nested_vitals_hp_extraction(self):
        from types import SimpleNamespace
        from core.companion_server import _extract_ttrpg_party_source

        fake_state = {
            "campaign_id": "elf_hunt",
            "characters": {
                "char_joe": {
                    "name": "Joe",
                    "vitals": {
                        "health": {"current": 175, "max": 175, "label": "Health"},
                        "guard": {"current": 15, "max": 15, "label": "Armor Defense"},
                    },
                    "armor_class": 15,
                    "pact_slots": {"count": 2, "level": 3},
                }
            },
        }
        fake_svc = SimpleNamespace(
            manifest={"active_campaign": "elf_hunt", "campaigns": {"elf_hunt": {"title": "Elf Hunt"}}},
            active_state=fake_state,
        )
        fake_bridge = SimpleNamespace(ttrpg_service=fake_svc)

        party_data = _extract_ttrpg_party_source(fake_bridge)
        self.assertEqual(len(party_data["characters"]), 1)
        joe = party_data["characters"][0]
        self.assertEqual(joe["current_health"], 175)
        self.assertEqual(joe["max_health"], 175)
        self.assertEqual(joe["armor_class"], 15)
        self.assertIn("Pact L3: 2/2", joe["spell_slots"])

    def test_remote_project_create_authenticated_broadcasts(self):
        async def _run():
            with tempfile.TemporaryDirectory() as tmp:
                srv, _, desktop_state = self._build_test_server(tmp)
                app = srv._build_app()
                runner = aiohttp.web.AppRunner(app)
                await runner.setup()
                site = aiohttp.web.TCPSite(runner, "127.0.0.1", 0)
                await site.start()
                port = site._server.sockets[0].getsockname()[1]
                base = f"http://127.0.0.1:{port}"
                srv._loop = asyncio.get_running_loop()
                srv._running = True
                try:
                    async with aiohttp.ClientSession(cookie_jar=aiohttp.CookieJar(unsafe=True)) as client:
                        async with client.post(f"{base}/api/companion/auth", json={"pin": "123456"}) as auth_resp:
                            self.assertEqual(auth_resp.status, 200)
                        async with client.ws_connect(f"{base}/ws/companion") as ws:
                            await ws.receive_json()  # full_snapshot
                            async with client.post(
                                f"{base}/api/companion/projects/create",
                                json={"name": "Field Research", "description": "Remote notes"},
                            ) as resp:
                                self.assertEqual(resp.status, 200)
                                r_json = await resp.json()
                                self.assertTrue(r_json["ok"])
                                self.assertEqual(r_json["context"]["mode"], "project")
                                self.assertEqual(r_json["context"]["title"], "Field Research")
                            seen = set()
                            for _ in range(4):
                                msg = await asyncio.wait_for(ws.receive_json(), timeout=2.0)
                                seen.add(msg["type"])
                                if "context_updated" in seen and "full_snapshot" in seen:
                                    break
                            self.assertIn("context_updated", seen)
                            self.assertIn("full_snapshot", seen)
                            self.assertEqual(desktop_state["mode"], "project")
                            self.assertEqual(desktop_state["title"], "Field Research")
                finally:
                    await runner.cleanup()

        asyncio.run(_run())

    def test_ttrpg_character_sheet_endpoint_auth_and_payload(self):
        async def _run():
            with tempfile.TemporaryDirectory() as tmp:
                srv, _, _ = self._build_test_server(tmp)
                app = srv._build_app()
                runner = aiohttp.web.AppRunner(app)
                await runner.setup()
                site = aiohttp.web.TCPSite(runner, "127.0.0.1", 0)
                await site.start()
                port = site._server.sockets[0].getsockname()[1]
                base = f"http://127.0.0.1:{port}"
                try:
                    async with aiohttp.ClientSession(cookie_jar=aiohttp.CookieJar(unsafe=True)) as client:
                        async with client.get(f"{base}/api/companion/ttrpg/character/char_joe") as unauth_resp:
                            self.assertEqual(unauth_resp.status, 401)
                        async with client.post(f"{base}/api/companion/auth", json={"pin": "123456"}) as auth_resp:
                            self.assertEqual(auth_resp.status, 200)
                        async with client.get(f"{base}/api/companion/ttrpg/character/char_joe") as ok_resp:
                            self.assertEqual(ok_resp.status, 200)
                            payload = await ok_resp.json()
                            self.assertTrue(payload["ok"])
                            self.assertEqual(payload["character"]["name"], "Joe")
                            self.assertEqual(payload["character"]["current_health"], 175)
                            self.assertEqual(payload["character"]["attributes"]["Strength"], 18)
                finally:
                    await runner.cleanup()

        asyncio.run(_run())

    def test_games_list_returns_linked_profiles_and_preview_updates_bottom_tabs(self):
        async def _run():
            with tempfile.TemporaryDirectory() as tmp:
                srv, _, desktop_state = self._build_test_server(tmp)
                app = srv._build_app()
                runner = aiohttp.web.AppRunner(app)
                await runner.setup()
                site = aiohttp.web.TCPSite(runner, "127.0.0.1", 0)
                await site.start()
                port = site._server.sockets[0].getsockname()[1]
                base = f"http://127.0.0.1:{port}"
                srv._loop = asyncio.get_running_loop()
                srv._running = True
                try:
                    async with aiohttp.ClientSession(cookie_jar=aiohttp.CookieJar(unsafe=True)) as client:
                        async with client.get(f"{base}/api/companion/games") as unauth_resp:
                            self.assertEqual(unauth_resp.status, 401)
                        async with client.post(f"{base}/api/companion/auth", json={"pin": "123456"}) as auth_resp:
                            self.assertEqual(auth_resp.status, 200)
                        async with client.get(f"{base}/api/companion/games") as games_resp:
                            self.assertEqual(games_resp.status, 200)
                            g_data = await games_resp.json()
                            ids = [g["id"] for g in g_data["games"]]
                            self.assertIn("elite_dangerous_64", ids)
                            self.assertIn("crimson_desert", ids)
                            self.assertNotIn("msfs", ids)

                        async with client.ws_connect(f"{base}/ws/companion") as ws:
                            await ws.receive_json()  # full_snapshot
                            await ws.send_json({"type": "preview_game_module", "module_id": "elite_dangerous_64", "game_id": "elite_dangerous_64"})
                            ack_msg = None
                            snap_msg = None
                            for _ in range(5):
                                msg = await asyncio.wait_for(ws.receive_json(), timeout=2.0)
                                if msg["type"] == "preview_ack":
                                    ack_msg = msg
                                elif msg["type"] == "full_snapshot":
                                    snap_msg = msg
                                if ack_msg and snap_msg:
                                    break
                            self.assertIsNotNone(ack_msg)
                            self.assertTrue(ack_msg["ok"])
                            self.assertIsNotNone(snap_msg)
                            tab_ids = [t["id"] for t in snap_msg["data"]["companion_tabs"]]
                            self.assertEqual(tab_ids, ["hud", "cargo", "plotter", "projects"])
                            self.assertEqual(snap_msg["data"]["tab_data"]["cargo"]["items"][0]["name"], "Tritium")

                            # Macros still blocked during preview
                            await ws.send_json({"type": "trigger_macro", "macro_id": "heal"})
                            while True:
                                m = await asyncio.wait_for(ws.receive_json(), timeout=2.0)
                                if m["type"] == "macro_ack":
                                    self.assertFalse(m["ok"])
                                    self.assertTrue(m.get("preview_mode"))
                                    break
                            self.assertEqual(desktop_state["macros_executed"], [])
                finally:
                    await runner.cleanup()

        asyncio.run(_run())

    def test_ttrpg_active_does_not_masquerade_as_live_game_or_block_preview(self):
        from types import SimpleNamespace
        from core.gui_bridge import GuiBridge

        bridge = GuiBridge.__new__(GuiBridge)
        bridge.ttrpg_service = SimpleNamespace(
            manifest={"active_campaign": "elf_hunt", "campaigns": {"elf_hunt": {"title": "Elf Hunt"}}},
            active_state={"campaign_id": "elf_hunt", "characters": {}},
        )
        bridge.game_mgr = SimpleNamespace(
            data={
                "active_profile": "elite_dangerous_64",
                "profiles": {
                    "crimson_desert": {"display_name": "Crimson Desert", "module_id": "crimson_desert"},
                    "elite_dangerous_64": {"display_name": "Elite Dangerous", "module_id": "elite_dangerous"},
                },
            },
            game_mode_enabled=False,
            get_profile=lambda gid: {
                "crimson_desert": {"display_name": "Crimson Desert", "module_id": "crimson_desert"},
                "elite_dangerous_64": {"display_name": "Elite Dangerous", "module_id": "elite_dangerous"},
            }.get(gid),
            get_companion_tabs=lambda gid: [
                {"id": "hud", "label": "HUD", "icon": "🎙️", "widget": "hud", "source": "live_hud"},
                {"id": "inventory", "label": "Inventory", "icon": "📦", "widget": "inventory", "source": "cargo"},
                {"id": "plotter", "label": "Route Planner", "icon": "🗺️", "widget": "plotter", "source": "ed_plotter"},
            ] if gid == "elite_dangerous_64" else [{"id": "hud", "label": "HUD", "icon": "🎙️", "widget": "hud", "source": "live_hud"}],
        )
        bridge.engine = SimpleNamespace(
            active_workspace_type="campaign",
            active_workspace_context_id="elf_hunt",
            is_ttrpg_session_active=lambda: True,
        )
        bridge._engine = bridge.engine
        bridge._companion_recent_transcript = []
        bridge._companion_last_status = {"state": "standby", "message": ""}
        bridge._config_lock = __import__("threading").RLock()
        bridge._config = {"companion_deck": {}, "hud": {}}
        bridge._companion_server = SimpleNamespace(_preview_module_id=None)

        ctx_ttrpg = bridge._build_companion_context()
        self.assertEqual(ctx_ttrpg["mode"], "ttrpg")
        self.assertEqual(ctx_ttrpg["title"], "Elf Hunt")
        self.assertFalse(ctx_ttrpg["live_game_running"])

        # Preview Elite Dangerous even before workspace switches away -> snapshot still yields ED bottom tabs
        bridge._companion_server._preview_module_id = "elite_dangerous_64"
        snap = bridge._build_companion_snapshot()
        self.assertEqual(snap["active_game"]["mode"], "game_preview")
        self.assertEqual([t["id"] for t in snap["companion_tabs"]], ["hud", "inventory", "plotter"])

        # resolve_game strips _64 suffix cleanly
        res_ed = bridge._handle_companion_mode_switch("resolve_game", {"game_id": "elite_dangerous"})
        self.assertTrue(res_ed["ok"])
        self.assertEqual(res_ed["game"]["id"], "elite_dangerous_64")

        # Real elf_hunt state.json character sheet lookup if present
        if os.path.exists("data/campaigns/elf_hunt/state.json"):
            with open("data/campaigns/elf_hunt/state.json", "r", encoding="utf-8") as f:
                bridge.ttrpg_service.active_state = json.load(f)
            sheet_res = bridge._handle_companion_mode_switch("get_character_sheet", {"char_id": "char_retholtzs_character_root"})
            self.assertTrue(sheet_res["ok"])
            self.assertEqual(sheet_res["character"]["name"], "Joe")
            self.assertEqual(sheet_res["character"]["current_health"], 175)
            self.assertEqual(sheet_res["character"]["attributes"]["Strength"], 18)

    def test_modules_local_filters_unlinked_and_static_cache_headers_no_store(self):
        async def _run():
            with tempfile.TemporaryDirectory() as tmp:
                static_dir = os.path.join(tmp, "static")
                os.makedirs(static_dir, exist_ok=True)
                with open(os.path.join(static_dir, "companion.js"), "w", encoding="utf-8") as f:
                    f.write("console.log('ok');")
                with open(os.path.join(static_dir, "companion.css"), "w", encoding="utf-8") as f:
                    f.write("body { color: #fff; }")

                srv, _, _ = self._build_test_server(tmp)
                srv._static_dir = static_dir
                # Add unlinked msfs module into tmp game_modules
                msfs_path = os.path.join(tmp, "game_modules", "msfs.solenethmodule.json")
                with open(msfs_path, "w", encoding="utf-8") as f:
                    json.dump({"module_id": "msfs", "display_name": "Microsoft Flight Simulator"}, f)

                app = srv._build_app()
                runner = aiohttp.web.AppRunner(app)
                await runner.setup()
                site = aiohttp.web.TCPSite(runner, "127.0.0.1", 0)
                await site.start()
                port = site._server.sockets[0].getsockname()[1]
                base = f"http://127.0.0.1:{port}"
                try:
                    async with aiohttp.ClientSession(cookie_jar=aiohttp.CookieJar(unsafe=True)) as client:
                        async with client.get(f"{base}/companion/companion.js") as js_resp:
                            self.assertEqual(js_resp.status, 200)
                            self.assertIn("no-store", js_resp.headers.get("Cache-Control", ""))
                        async with client.get(f"{base}/companion/companion.css") as css_resp:
                            self.assertEqual(css_resp.status, 200)
                            self.assertIn("no-store", css_resp.headers.get("Cache-Control", ""))

                        async with client.post(f"{base}/api/companion/auth", json={"pin": "123456"}) as auth_resp:
                            self.assertEqual(auth_resp.status, 200)
                        async with client.get(f"{base}/api/companion/modules/local") as loc_resp:
                            self.assertEqual(loc_resp.status, 200)
                            loc_data = await loc_resp.json()
                            ids = [m["id"] for m in loc_data["modules"]]
                            self.assertIn("crimson_desert", ids)
                            self.assertNotIn("msfs", ids)
                finally:
                    await runner.cleanup()

        asyncio.run(_run())

    def test_project_mode_tabs_and_details_include_instructions_files_and_web_links(self):
        from types import SimpleNamespace
        from core.gui_bridge import GuiBridge
        from core.project_service import ProjectService

        with tempfile.TemporaryDirectory() as tmp:
            psvc = ProjectService(
                base_dir=os.path.join(tmp, "projects"),
                manifest_path=os.path.join(tmp, "projects.json"),
            )
            psvc.create_project("demo_proj", "Demo Project", description="Test desc", instructions="Follow PEP 8")
            psvc.add_file("demo_proj", "notes.txt", b"hello notes", source_type="upload")
            psvc.add_file(
                "demo_proj",
                "API_Docs.md",
                b"# Docs\nContent",
                source_type="scraped_url",
                source_url="https://docs.example.com/api",
            )

            bridge = GuiBridge.__new__(GuiBridge)
            bridge.project_service = psvc
            bridge.game_mgr = None
            bridge.ttrpg_service = None
            bridge.engine = SimpleNamespace(
                active_workspace_type="project",
                active_workspace_context_id="demo_proj",
                is_ttrpg_session_active=lambda: False,
            )
            bridge._engine = bridge.engine
            bridge._companion_recent_transcript = []
            bridge._companion_last_status = {"state": "standby", "message": ""}
            bridge._config_lock = __import__("threading").RLock()
            bridge._config = {"companion_deck": {}, "hud": {}}
            bridge._companion_server = SimpleNamespace(_preview_module_id=None)

            self.assertEqual(bridge._get_companion_mode(), "project")
            snap = bridge._build_companion_snapshot()
            self.assertEqual(snap["active_game"]["mode"], "project")
            self.assertEqual([t["id"] for t in snap["companion_tabs"]], ["hud", "project_instructions", "project_files"])
            self.assertEqual([t["label"] for t in snap["companion_tabs"]], ["Conversation", "Instructions", "Files"])

            details = snap["tab_data"]["project_files"]
            self.assertEqual(details["custom_instructions"], "Follow PEP 8")
            filenames = [f["filename"] for f in details["files"]]
            self.assertIn("notes.txt", filenames)
            self.assertIn("API_Docs.md", filenames)
            web_entries = [f for f in details["files"] if f.get("source_url") == "https://docs.example.com/api"]
            self.assertEqual(len(web_entries), 1)

    def test_project_companion_routes_auth_and_crud(self):
        import base64
        from types import SimpleNamespace
        from unittest.mock import AsyncMock, patch
        from core.gui_bridge import GuiBridge
        from core.project_service import ProjectService

        async def _run():
            with tempfile.TemporaryDirectory() as tmp:
                psvc = ProjectService(
                    base_dir=os.path.join(tmp, "projects"),
                    manifest_path=os.path.join(tmp, "projects.json"),
                )
                psvc.create_project("demo_proj", "Demo Project", instructions="Initial inst")

                bridge = GuiBridge.__new__(GuiBridge)
                bridge.project_service = psvc
                bridge.notebooklm_service = None
                bridge.game_mgr = None
                bridge.ttrpg_service = None
                bridge._loop = asyncio.get_running_loop()
                bridge._engine = SimpleNamespace(
                    active_workspace_type="project",
                    active_workspace_context_id="demo_proj",
                    is_ttrpg_session_active=lambda: False,
                    set_active_workspace=lambda *a, **kw: [],
                )
                bridge.engine = bridge._engine
                bridge._companion_recent_transcript = []
                bridge._companion_last_status = {"state": "standby", "message": ""}
                bridge._config_lock = __import__("threading").RLock()
                bridge._config = {"companion_deck": {}, "hud": {}}
                bridge._companion_server = None
                bridge._on_engine_event = lambda *a, **kw: None

                srv = CompanionServer(
                    snapshot_provider=bridge._build_companion_snapshot,
                    action_handler=lambda act, pay: {"ok": True},
                    pin="123456",
                    session_token="test-tok",
                    context_provider=bridge._build_companion_context,
                    mode_switch_handler=bridge._handle_companion_mode_switch,
                )
                bridge._companion_server = srv

                app = srv._build_app()
                runner = aiohttp.web.AppRunner(app)
                await runner.setup()
                site = aiohttp.web.TCPSite(runner, "127.0.0.1", 0)
                await site.start()
                port = site._server.sockets[0].getsockname()[1]
                base = f"http://127.0.0.1:{port}"
                try:
                    async with aiohttp.ClientSession(cookie_jar=aiohttp.CookieJar(unsafe=True)) as client:
                        # 1. All 6 project routes require authentication
                        for method, path in (
                            ("GET", "/api/companion/projects/demo_proj"),
                            ("POST", "/api/companion/projects/demo_proj/instructions"),
                            ("POST", "/api/companion/projects/demo_proj/import-url"),
                            ("POST", "/api/companion/projects/demo_proj/upload"),
                            ("GET", "/api/companion/projects/demo_proj/file?filename=a.txt"),
                            ("DELETE", "/api/companion/projects/demo_proj/file?filename=a.txt"),
                        ):
                            async with client.request(method, f"{base}{path}") as r:
                                self.assertEqual(r.status, 401, f"Expected 401 for {method} {path}")

                        # Authenticate
                        async with client.post(f"{base}/api/companion/auth", json={"pin": "123456"}) as auth_resp:
                            self.assertEqual(auth_resp.status, 200)

                        # 2. Update instructions
                        async with client.post(
                            f"{base}/api/companion/projects/demo_proj/instructions",
                            json={"custom_instructions": "Updated remote instructions"},
                        ) as inst_resp:
                            self.assertEqual(inst_resp.status, 200)
                            inst_data = await inst_resp.json()
                            self.assertTrue(inst_data["ok"])

                        # 3. Upload file
                        b64 = base64.b64encode(b"Uploaded companion text").decode("ascii")
                        async with client.post(
                            f"{base}/api/companion/projects/demo_proj/upload",
                            json={"filename": "spec.txt", "content_base64": b64},
                        ) as up_resp:
                            self.assertEqual(up_resp.status, 200)
                            up_data = await up_resp.json()
                            self.assertTrue(up_data["ok"])
                            self.assertTrue(any(f["filename"] == "spec.txt" for f in up_data["files"]))

                        # 4. Import web URL (mock ProjectService.import_url so offline/deterministic)
                        fake_meta = psvc.add_file(
                            "demo_proj",
                            "Example_Link.md",
                            b"# Example Link\nContent",
                            source_type="scraped_url",
                            source_url="https://example.org/docs",
                        )
                        with patch.object(
                            psvc,
                            "import_url",
                            new=AsyncMock(return_value={"status": "success", "metadata": fake_meta, "file": fake_meta}),
                        ):
                            async with client.post(
                                f"{base}/api/companion/projects/demo_proj/import-url",
                                json={"url": "https://example.org/docs"},
                            ) as url_resp:
                                self.assertEqual(url_resp.status, 200)
                                url_data = await url_resp.json()
                                self.assertTrue(url_data["ok"])
                                self.assertTrue(any(f.get("source_url") == "https://example.org/docs" for f in url_data["files"]))

                        # 5. GET project details & GET file content
                        async with client.get(f"{base}/api/companion/projects/demo_proj") as det_resp:
                            self.assertEqual(det_resp.status, 200)
                            det = await det_resp.json()
                            self.assertEqual(det["project"]["custom_instructions"], "Updated remote instructions")
                            self.assertEqual(len(det["project"]["files"]), 2)

                        async with client.get(f"{base}/api/companion/projects/demo_proj/file?filename=spec.txt") as read_resp:
                            self.assertEqual(read_resp.status, 200)
                            read_data = await read_resp.json()
                            self.assertIn("Uploaded companion text", read_data["content"])

                        # 6. DELETE file
                        async with client.delete(f"{base}/api/companion/projects/demo_proj/file?filename=spec.txt") as del_resp:
                            self.assertEqual(del_resp.status, 200)
                            del_data = await del_resp.json()
                            self.assertTrue(del_data["ok"])
                            self.assertFalse(any(f["filename"] == "spec.txt" for f in del_data["files"]))
                finally:
                    await runner.cleanup()

        asyncio.run(_run())


if __name__ == "__main__":
    unittest.main()
