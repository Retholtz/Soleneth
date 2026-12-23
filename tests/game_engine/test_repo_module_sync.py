import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tests._helpers import REPO_ROOT


SAMPLE_INDEX = {
    "schema_version": 1,
    "modules": [
        {
            "id": "elite_dangerous",
            "name": "Elite Dangerous",
            "version": "1.1.0",
            "description": "Live journal and status telemetry, XML binds, Spansh/Inara intel.",
            "author": "Soleneth",
            "process_names": ["EliteDangerous64.exe", "EDLaunch.exe"],
            "download_url": "https://raw.githubusercontent.com/Retholtz/Soleneth-Modules/main/elite_dangerous.solenethmodule.json",
        },
        {
            "id": "crimson_desert",
            "name": "Crimson Desert",
            "version": "1.0.0",
            "description": "Vision HUD bars, starter keybinds, Pywel map controls.",
            "author": "Soleneth",
            "process_names": ["CrimsonDesert.exe"],
            "download_url": "https://raw.githubusercontent.com/Retholtz/Soleneth-Modules/main/crimson_desert.solenethmodule.json",
        },
        {
            "id": "msfs",
            "name": "Microsoft Flight Simulator",
            "version": "1.0.0",
            "description": "Localhost HTTP flight telemetry and SkyVector/SimBrief resources.",
            "author": "Soleneth",
            "process_names": ["FlightSimulator.exe", "FlightSimulator2024.exe"],
            "game_ids": ["msfs", "msfs_2020", "msfs_2024", "microsoft_flight_simulator"],
            "download_url": "https://raw.githubusercontent.com/Retholtz/Soleneth-Modules/main/msfs.solenethmodule.json",
        },
    ],
}


class TestRepoModuleSync(unittest.TestCase):
    def test_default_repo_url_points_to_retholtz(self):
        from core.module_manager import DEFAULT_MODULE_REPO_INDEX_URL

        self.assertEqual(
            DEFAULT_MODULE_REPO_INDEX_URL,
            "https://raw.githubusercontent.com/Retholtz/Soleneth-Modules/main/index.json",
        )

    def test_disk_cache_written_and_offline_fallback(self):
        from core.module_manager import ModuleManager

        with tempfile.TemporaryDirectory() as tmp:
            cache_file = Path(tmp) / "module_repo_cache.json"
            user_dir = Path(tmp) / "user_modules"
            user_dir.mkdir(parents=True, exist_ok=True)

            def _ok_fetch(url: str, timeout: float = 10.0) -> bytes:
                return json.dumps(SAMPLE_INDEX).encode("utf-8")

            mgr_online = ModuleManager(
                user_modules_dir=str(user_dir),
                cache_path=str(cache_file),
                http_fetcher=_ok_fetch,
            )
            res = mgr_online.list_repo_modules(force_refresh=True)
            self.assertTrue(res["ok"])
            self.assertFalse(res["offline"])
            self.assertFalse(res["from_cache"])
            self.assertEqual(len(res["modules"]), 3)
            self.assertTrue(cache_file.is_file())

            disk_payload = json.loads(cache_file.read_text(encoding="utf-8"))
            self.assertEqual(len(disk_payload["modules"]), 3)
            self.assertGreater(disk_payload["fetched_at"], 0)

            # New manager instance with failing network must serve disk cache cleanly
            def _fail_fetch(url: str, timeout: float = 10.0) -> bytes:
                raise TimeoutError("GitHub timed out")

            mgr_offline = ModuleManager(
                user_modules_dir=str(user_dir),
                cache_path=str(cache_file),
                http_fetcher=_fail_fetch,
            )
            res_offline = mgr_offline.list_repo_modules(force_refresh=True)
            self.assertTrue(res_offline["ok"])
            self.assertTrue(res_offline["offline"])
            self.assertTrue(res_offline["from_cache"])
            self.assertEqual(len(res_offline["modules"]), 3)

            # No cache + offline -> graceful empty state
            mgr_empty = ModuleManager(
                user_modules_dir=str(user_dir),
                cache_path=str(Path(tmp) / "missing_cache.json"),
                http_fetcher=_fail_fetch,
            )
            res_empty = mgr_empty.list_repo_modules(force_refresh=True)
            self.assertTrue(res_empty["ok"])
            self.assertTrue(res_empty["offline"])
            self.assertEqual(res_empty["modules"], [])

    def test_match_repo_module_by_exe_path_and_normalized_name(self):
        from core.module_manager import ModuleManager

        with tempfile.TemporaryDirectory() as tmp:
            cache_file = Path(tmp) / "module_repo_cache.json"
            user_dir = Path(tmp) / "user_modules"
            user_dir.mkdir(parents=True, exist_ok=True)

            mgr = ModuleManager(
                user_modules_dir=str(user_dir),
                cache_path=str(cache_file),
                http_fetcher=lambda u, t=10.0: json.dumps(SAMPLE_INDEX).encode("utf-8"),
            )
            mgr.list_repo_modules(force_refresh=True)

            # Priority 1: full Windows exe path match (case-insensitive)
            m_exe = mgr.match_repo_module(exe_name=r"C:\Games\CrimsonDesert.exe")
            self.assertIsNotNone(m_exe)
            self.assertEqual(m_exe["id"], "crimson_desert")

            # Priority 2: normalized name / alias match
            m_ed = mgr.match_repo_module(name="elite dangerous")
            self.assertIsNotNone(m_ed)
            self.assertEqual(m_ed["id"], "elite_dangerous")

            m_msfs = mgr.match_repo_module(name="flight simulator")
            self.assertIsNotNone(m_msfs)
            self.assertEqual(m_msfs["id"], "msfs")

            m_msfs_short = mgr.match_repo_module(name="msfs")
            self.assertIsNotNone(m_msfs_short)
            self.assertEqual(m_msfs_short["id"], "msfs")

            self.assertIsNone(mgr.match_repo_module(name="Nonexistent Indie Game", exe_name="nope.exe"))

            # Empty cache does not block on HTTP
            fetch_calls = []

            def _slow_or_counted_fetch(url: str, timeout: float = 10.0) -> bytes:
                fetch_calls.append(url)
                return json.dumps(SAMPLE_INDEX).encode("utf-8")

            mgr_uncached = ModuleManager(
                user_modules_dir=str(user_dir),
                cache_path=str(Path(tmp) / "uncached.json"),
                http_fetcher=_slow_or_counted_fetch,
            )
            with patch.object(mgr_uncached, "_trigger_background_cache_refresh") as bg_mock:
                self.assertIsNone(mgr_uncached.match_repo_module(name="elite dangerous"))
                bg_mock.assert_called_once()
            self.assertEqual(fetch_calls, [])

    def test_version_comparison_and_origin_flags(self):
        from core.module_manager import ModuleManager

        with tempfile.TemporaryDirectory() as tmp:
            cache_file = Path(tmp) / "module_repo_cache.json"
            user_dir = Path(tmp) / "user_modules"
            user_dir.mkdir(parents=True, exist_ok=True)

            def _fetch(url: str, timeout: float = 10.0) -> bytes:
                if url.endswith("index.json"):
                    return json.dumps(SAMPLE_INDEX).encode("utf-8")
                return json.dumps({
                    "schema_version": 1,
                    "module_id": "elite_dangerous",
                    "display_name": "Elite Dangerous",
                    "version": "1.1.0",
                    "author": "Soleneth",
                    "description": "Updated module",
                }).encode("utf-8")

            mgr = ModuleManager(
                user_modules_dir=str(user_dir),
                cache_path=str(cache_file),
                http_fetcher=_fetch,
            )
            res = mgr.list_repo_modules(force_refresh=True)
            ed_entry = next(m for m in res["modules"] if m["id"] == "elite_dangerous")
            self.assertTrue(ed_entry["installed"])
            self.assertEqual(ed_entry["installed_version"], "1.0.0")
            self.assertTrue(ed_entry["update_available"])
            self.assertTrue(ed_entry["is_bundled"])
            self.assertFalse(ed_entry["has_user_override"])
            self.assertGreaterEqual(res["update_count"], 1)

            # Install 1.1.0 user override -> update_available clears, has_user_override=True
            inst = mgr.install_repo_module("elite_dangerous")
            self.assertTrue(inst["ok"])

            with patch("core.module_manager.get_game_modules_dirs", return_value=[
                str(REPO_ROOT / "assets" / "game_modules"),
                str(user_dir),
            ]):
                res_after = mgr.list_repo_modules(force_refresh=False)
                ed_after = next(m for m in res_after["modules"] if m["id"] == "elite_dangerous")
                self.assertEqual(ed_after["installed_version"], "1.1.0")
                self.assertFalse(ed_after["update_available"])
                self.assertTrue(ed_after["is_bundled"])
                self.assertTrue(ed_after["has_user_override"])

    def test_uninstall_user_module_preserves_personal_profile_and_reverts_to_bundled(self):
        from core.module_manager import ModuleManager

        with tempfile.TemporaryDirectory() as tmp:
            cache_file = Path(tmp) / "module_repo_cache.json"
            user_dir = Path(tmp) / "data" / "game_modules"
            user_dir.mkdir(parents=True, exist_ok=True)
            personal_dir = Path(tmp) / "data" / "games"
            personal_dir.mkdir(parents=True, exist_ok=True)
            personal_profile = personal_dir / "elite_dangerous.json"
            personal_profile.write_text(json.dumps({"callsign": "CMDR Test", "scratchpad_raw": "keep me"}), encoding="utf-8")

            override_file = user_dir / "elite_dangerous.solenethmodule.json"
            override_file.write_text(json.dumps({
                "schema_version": 1,
                "module_id": "elite_dangerous",
                "display_name": "Elite Dangerous",
                "version": "1.2.0",
            }), encoding="utf-8")

            events = []
            mgr = ModuleManager(
                user_modules_dir=str(user_dir),
                cache_path=str(cache_file),
                on_modules_updated=lambda payload: events.append(payload),
            )

            with patch("core.module_manager.get_game_modules_dirs", return_value=[
                str(REPO_ROOT / "assets" / "game_modules"),
                str(user_dir),
            ]):
                before = mgr.get_local_module("elite_dangerous")
                self.assertEqual(before["version"], "1.2.0")

                uninst = mgr.uninstall_user_module("elite_dangerous")
                self.assertTrue(uninst["ok"])
                self.assertTrue(uninst["reverted_to_bundled"])
                self.assertFalse(override_file.exists())
                self.assertTrue(personal_profile.is_file())
                self.assertTrue((REPO_ROOT / "assets" / "game_modules" / "elite_dangerous" / "module.json").is_file())

                after = mgr.get_local_module("elite_dangerous")
                self.assertIsNotNone(after)
                self.assertEqual(after["version"], "1.0.0")

            self.assertEqual(len(events), 1)
            self.assertTrue(events[0]["removed"])
            self.assertTrue(events[0]["reverted_to_bundled"])

    def test_frontend_repo_modal_and_add_game_hook_wired(self):
        html = (REPO_ROOT / "ui" / "static" / "index.html").read_text(encoding="utf-8")
        js = (REPO_ROOT / "ui" / "static" / "games_tab.js").read_text(encoding="utf-8")

        for el_id in (
            "btn-open-repo-modules",
            "badge-repo-updates",
            "modal-repo-modules",
            "input-repo-modules-search",
            "repo-modules-filter-pills",
            "repo-modules-grid",
            "add-game-repo-match-banner",
            "btn-add-game-use-repo-module",
            "btn-add-game-ignore-repo-match",
        ):
            self.assertIn(el_id, html)
            self.assertIn(el_id, js)

        for api_fn in ("match_repo_module", "uninstall_user_module", "install_repo_module", "list_repo_modules"):
            self.assertIn(api_fn, js)
        self.assertIn("sandboxed panels", html)
        self.assertIn('data-repo-filter="with_panel"', html)
        self.assertIn('data-repo-filter="with_companion_panel"', html)
        self.assertIn("repo-panel-pill", js)
        self.assertIn("repo-companion-panel-pill", js)
        self.assertIn("companion_panel_url", js)
        self.assertIn("+ Phone Companion UI", js)
        self.assertIn("refreshCustomPanelForActiveGame", js)

    def test_panel_metadata_and_lockstep_install_and_stale_cleanup(self):
        from core.module_manager import ModuleManager

        with tempfile.TemporaryDirectory() as tmp:
            cache_file = Path(tmp) / "module_repo_cache.json"
            user_dir = Path(tmp) / "data" / "game_modules"
            user_dir.mkdir(parents=True, exist_ok=True)

            panel_html = "<!DOCTYPE html><html><head></head><body><h1>Bridge</h1></body></html>"
            repo_index = {
                "schema_version": 1,
                "modules": [
                    {
                        "id": "custom_sim",
                        "name": "Custom Sim",
                        "version": "1.0.0",
                        "description": "Custom sim with dashboard",
                        "author": "Soleneth",
                        "process_names": ["CustomSim.exe"],
                        "download_url": "https://raw.githubusercontent.com/Retholtz/Soleneth-Modules/main/custom_sim.solenethmodule.json",
                        "has_panel": True,
                        "panel_label": "Bridge",
                        "panel_url": "https://raw.githubusercontent.com/Retholtz/Soleneth-Modules/main/panels/custom_sim/panel.html",
                    }
                ],
            }

            def _fetch(url: str, timeout: float = 10.0) -> bytes:
                if url.endswith("index.json"):
                    return json.dumps(repo_index).encode("utf-8")
                if url.endswith("panel.html"):
                    return panel_html.encode("utf-8")
                return json.dumps({
                    "schema_version": 1,
                    "module_id": "custom_sim",
                    "display_name": "Custom Sim",
                    "version": "1.0.0",
                    "panel_label": "Bridge",
                }).encode("utf-8")

            mgr = ModuleManager(
                user_modules_dir=str(user_dir),
                cache_path=str(cache_file),
                http_fetcher=_fetch,
            )

            listed = mgr.list_repo_modules(force_refresh=True)
            entry = listed["modules"][0]
            self.assertTrue(entry["has_panel"])
            self.assertEqual(entry["panel_label"], "Bridge")
            self.assertTrue(entry["panel_url"].endswith("panel.html"))
            self.assertFalse(entry["local_has_panel"])

            inst = mgr.install_repo_module("custom_sim")
            self.assertTrue(inst["ok"])
            self.assertTrue(inst["panel_installed"])
            self.assertTrue((user_dir / "custom_sim.solenethmodule.json").is_file())
            saved_panel = user_dir / "custom_sim" / "panel.html"
            self.assertTrue(saved_panel.is_file())
            self.assertEqual(saved_panel.read_text(encoding="utf-8"), panel_html)

            # On update where repo removes panel (has_panel=False), stale panel.html is cleaned up
            repo_index["modules"][0]["version"] = "1.1.0"
            repo_index["modules"][0]["has_panel"] = False
            repo_index["modules"][0]["panel_url"] = None
            mgr.list_repo_modules(force_refresh=True)

            upd = mgr.install_repo_module("custom_sim")
            self.assertTrue(upd["ok"])
            self.assertFalse(upd["panel_installed"])
            self.assertFalse(saved_panel.exists())

    def test_panel_security_guards_reject_untrusted_http_and_oversized(self):
        from core.module_manager import MAX_PANEL_BYTES, ModuleManager

        with tempfile.TemporaryDirectory() as tmp:
            cache_file = Path(tmp) / "module_repo_cache.json"
            user_dir = Path(tmp) / "data" / "game_modules"
            user_dir.mkdir(parents=True, exist_ok=True)

            mod_bytes = json.dumps({
                "schema_version": 1,
                "module_id": "bad_panel_mod",
                "display_name": "Bad Panel Mod",
            }).encode("utf-8")

            def _fetch(url: str, timeout: float = 10.0) -> bytes:
                if "oversized_panel.html" in url:
                    return b"A" * (MAX_PANEL_BYTES + 128)
                return mod_bytes

            mgr = ModuleManager(
                user_modules_dir=str(user_dir),
                cache_path=str(cache_file),
                http_fetcher=_fetch,
            )

            dl_url = "https://raw.githubusercontent.com/Retholtz/Soleneth-Modules/main/bad_panel_mod.solenethmodule.json"

            bad_host = mgr.install_repo_module(
                "bad_panel_mod",
                download_url=dl_url,
                panel_url="https://evil.example.com/panel.html",
            )
            self.assertFalse(bad_host["ok"])
            self.assertIn("Untrusted", bad_host["error"])
            self.assertFalse((user_dir / "bad_panel_mod" / "panel.html").exists())

            bad_scheme = mgr.install_repo_module(
                "bad_panel_mod",
                download_url=dl_url,
                panel_url="http://raw.githubusercontent.com/Retholtz/Soleneth-Modules/main/panel.html",
            )
            self.assertFalse(bad_scheme["ok"])
            self.assertIn("Untrusted", bad_scheme["error"])

            too_big = mgr.install_repo_module(
                "bad_panel_mod",
                download_url=dl_url,
                panel_url="https://raw.githubusercontent.com/Retholtz/Soleneth-Modules/main/oversized_panel.html",
            )
            self.assertFalse(too_big["ok"])
            self.assertIn("1 MB", too_big["error"])
            self.assertFalse((user_dir / "bad_panel_mod" / "panel.html").exists())

    def test_uninstall_removes_panel_html_and_preserves_personal_profile(self):
        from core.module_manager import ModuleManager

        with tempfile.TemporaryDirectory() as tmp:
            cache_file = Path(tmp) / "module_repo_cache.json"
            user_dir = Path(tmp) / "data" / "game_modules"
            user_dir.mkdir(parents=True, exist_ok=True)
            personal_dir = Path(tmp) / "data" / "games"
            personal_dir.mkdir(parents=True, exist_ok=True)
            personal_profile = personal_dir / "elite_dangerous.json"
            personal_profile.write_text(json.dumps({"callsign": "CMDR Preserve"}), encoding="utf-8")

            override_json = user_dir / "elite_dangerous.solenethmodule.json"
            override_json.write_text(json.dumps({
                "schema_version": 1,
                "module_id": "elite_dangerous",
                "display_name": "Elite Dangerous",
                "version": "1.2.0",
            }), encoding="utf-8")
            override_panel_dir = user_dir / "elite_dangerous"
            override_panel_dir.mkdir(parents=True, exist_ok=True)
            override_panel = override_panel_dir / "panel.html"
            override_panel.write_text("<html><body>User Panel</body></html>", encoding="utf-8")

            mgr = ModuleManager(
                user_modules_dir=str(user_dir),
                cache_path=str(cache_file),
            )
            with patch("core.module_manager.get_game_modules_dirs", return_value=[
                str(REPO_ROOT / "assets" / "game_modules"),
                str(user_dir),
            ]):
                res = mgr.uninstall_user_module("elite_dangerous")

            self.assertTrue(res["ok"])
            self.assertTrue(res["panel_removed"])
            self.assertFalse(override_json.exists())
            self.assertFalse(override_panel.exists())
            self.assertFalse(override_panel_dir.exists())
            self.assertTrue(personal_profile.is_file())
            self.assertTrue((REPO_ROOT / "assets" / "game_modules" / "elite_dangerous" / "panel.html").is_file())

    def test_games_tab_section_accordions_wired(self):
        html = (REPO_ROOT / "ui" / "static" / "index.html").read_text(encoding="utf-8")
        css = (REPO_ROOT / "ui" / "static" / "style.css").read_text(encoding="utf-8")
        js = (REPO_ROOT / "ui" / "static" / "games_tab.js").read_text(encoding="utf-8")

        for marker in ("data-game-section=", "btn-games-expand-all", "btn-games-collapse-all"):
            self.assertIn(marker, html)
        for css_cls in (".game-accordion", ".game-accordion-header", ".game-accordion-body", ".game-accordion-chevron"):
            self.assertIn(css_cls, css)
        for js_sym in ("initGameSectionAccordions", "btn-games-expand-all", "btn-games-collapse-all"):
            self.assertIn(js_sym, js)

    def test_companion_panel_metadata_lockstep_guardrails_and_uninstall(self):
        from core.module_manager import MAX_PANEL_BYTES, ModuleManager

        with tempfile.TemporaryDirectory() as tmp:
            cache_file = Path(tmp) / "module_repo_cache.json"
            user_dir = Path(tmp) / "data" / "game_modules"
            user_dir.mkdir(parents=True, exist_ok=True)
            personal_dir = Path(tmp) / "data" / "games"
            personal_dir.mkdir(parents=True, exist_ok=True)
            personal_profile = personal_dir / "custom_sim.json"
            personal_profile.write_text(json.dumps({"callsign": "CMDR Preserve"}), encoding="utf-8")

            panel_html = "<!DOCTYPE html><html><body>Desktop Panel</body></html>"
            comp_html = "<!DOCTYPE html><html><body>Phone Companion Deck</body></html>"
            repo_index = {
                "schema_version": 1,
                "modules": [
                    {
                        "id": "custom_sim",
                        "name": "Custom Sim",
                        "version": "1.0.0",
                        "description": "Sim with desktop & phone panels",
                        "author": "Soleneth",
                        "process_names": ["CustomSim.exe"],
                        "download_url": "https://raw.githubusercontent.com/Retholtz/Soleneth-Modules/main/custom_sim.solenethmodule.json",
                        "has_panel": True,
                        "panel_label": "Bridge",
                        "panel_url": "https://raw.githubusercontent.com/Retholtz/Soleneth-Modules/main/custom_sim/panel.html",
                        "has_companion_panel": True,
                        "companion_panel_label": "Deck",
                        "companion_panel_url": "https://raw.githubusercontent.com/Retholtz/Soleneth-Modules/main/custom_sim/companion.html",
                    }
                ],
            }

            def _fetch(url: str, timeout: float = 10.0) -> bytes:
                if url.endswith("index.json"):
                    return json.dumps(repo_index).encode("utf-8")
                if url.endswith("oversized_companion.html"):
                    return b"Z" * (MAX_PANEL_BYTES + 256)
                if url.endswith("companion.html"):
                    return comp_html.encode("utf-8")
                if url.endswith("panel.html"):
                    return panel_html.encode("utf-8")
                return json.dumps({
                    "schema_version": 1,
                    "module_id": "custom_sim",
                    "display_name": "Custom Sim",
                    "version": "1.0.0",
                }).encode("utf-8")

            events = []
            mgr = ModuleManager(
                user_modules_dir=str(user_dir),
                cache_path=str(cache_file),
                on_modules_updated=events.append,
                http_fetcher=_fetch,
            )

            listed = mgr.list_repo_modules(force_refresh=True)
            entry = listed["modules"][0]
            self.assertTrue(entry["has_companion_panel"])
            self.assertEqual(entry["companion_panel_label"], "Deck")
            self.assertTrue(entry["companion_panel_url"].endswith("companion.html"))
            self.assertFalse(entry["local_has_companion_panel"])

            # 1. Lockstep install writes JSON + panel.html + companion.html
            inst = mgr.install_repo_module("custom_sim")
            self.assertTrue(inst["ok"])
            self.assertTrue(inst["panel_installed"])
            self.assertTrue(inst["companion_panel_installed"])
            saved_json = user_dir / "custom_sim.solenethmodule.json"
            saved_panel = user_dir / "custom_sim" / "panel.html"
            saved_comp = user_dir / "custom_sim" / "companion.html"
            self.assertTrue(saved_json.is_file())
            self.assertTrue(saved_panel.is_file())
            self.assertTrue(saved_comp.is_file())
            self.assertEqual(saved_comp.read_text(encoding="utf-8"), comp_html)
            listed_after = mgr.list_repo_modules(force_refresh=False)
            self.assertTrue(listed_after["modules"][0]["local_has_companion_panel"])

            # 2. Security guardrails reject HTTP, non-GitHub host, and >1MB companion_panel_url
            dl_url = "https://raw.githubusercontent.com/Retholtz/Soleneth-Modules/main/bad_mod.solenethmodule.json"
            for bad_url, err_frag in (
                ("http://raw.githubusercontent.com/Retholtz/Soleneth-Modules/main/companion.html", "Untrusted"),
                ("https://evil.example.com/companion.html", "Untrusted"),
                ("https://raw.githubusercontent.com/Retholtz/Soleneth-Modules/main/oversized_companion.html", "1 MB"),
            ):
                bad = mgr.install_repo_module("bad_mod", download_url=dl_url, companion_panel_url=bad_url)
                self.assertFalse(bad["ok"])
                self.assertIn(err_frag, bad["error"])
                self.assertFalse((user_dir / "bad_mod" / "companion.html").exists())

            # 3. Stale companion.html cleanup on update dropping companion_panel
            repo_index["modules"][0]["version"] = "1.1.0"
            repo_index["modules"][0]["has_companion_panel"] = False
            repo_index["modules"][0]["companion_panel_url"] = None
            mgr.list_repo_modules(force_refresh=True)
            upd = mgr.install_repo_module("custom_sim")
            self.assertTrue(upd["ok"])
            self.assertTrue(upd["panel_installed"])
            self.assertFalse(upd["companion_panel_installed"])
            self.assertFalse(saved_comp.exists())

            # Re-install with companion panel then verify uninstall_user_module cleans all 3 while preserving profile
            repo_index["modules"][0]["has_companion_panel"] = True
            repo_index["modules"][0]["companion_panel_url"] = "https://raw.githubusercontent.com/Retholtz/Soleneth-Modules/main/custom_sim/companion.html"
            mgr.list_repo_modules(force_refresh=True)
            re_inst = mgr.install_repo_module("custom_sim")
            self.assertTrue(re_inst["companion_panel_installed"])
            self.assertTrue(saved_comp.is_file())

            with patch("core.module_manager.get_game_modules_dirs", return_value=[str(user_dir)]):
                uninst = mgr.uninstall_user_module("custom_sim")
            self.assertTrue(uninst["ok"])
            self.assertTrue(uninst["panel_removed"])
            self.assertTrue(uninst["companion_panel_removed"])
            self.assertFalse(saved_json.exists())
            self.assertFalse(saved_panel.exists())
            self.assertFalse(saved_comp.exists())
            self.assertFalse((user_dir / "custom_sim").exists())
            self.assertTrue(personal_profile.is_file())
            self.assertTrue(any(e.get("removed") and e.get("companion_panel_removed") for e in events))

    def test_nested_catalog_metadata_and_official_first_sorting(self):
        from core.module_manager import ModuleManager

        nested_index = {
            "schema_version": 1,
            "modules": [
                {
                    "id": "star_citizen__sally",
                    "package_id": "star_citizen/sally",
                    "game_id": "star_citizen",
                    "author_id": "sally",
                    "official": False,
                    "name": "Star Citizen",
                    "version": "1.2.0",
                    "description": "Sally's mining pack",
                    "author": "Sally",
                    "updated_at": "2026-12-20T12:00:00-05:00",
                    "process_names": ["StarCitizen.exe"],
                    "download_url": "https://raw.githubusercontent.com/Retholtz/Soleneth-Modules/main/modules/star_citizen/sally/module.json",
                    "has_panel": False,
                    "has_companion_panel": False,
                    "has_hud": True,
                    "hud_url": "https://raw.githubusercontent.com/Retholtz/Soleneth-Modules/main/modules/star_citizen/sally/hud.html",
                    "features": ["HUD Overlay", "Voice Triggers"],
                    "stats": {"telemetry_provider": "vision_hud", "trigger_count": 5, "keybind_count": 12},
                },
                {
                    "id": "star_citizen",
                    "package_id": "star_citizen/soleneth",
                    "game_id": "star_citizen",
                    "author_id": "soleneth",
                    "official": True,
                    "name": "Star Citizen",
                    "version": "1.0.0",
                    "description": "Official pack",
                    "author": "Soleneth",
                    "updated_at": "2026-12-18T12:00:00-05:00",
                    "process_names": ["StarCitizen.exe"],
                    "download_url": "https://raw.githubusercontent.com/Retholtz/Soleneth-Modules/main/modules/star_citizen/soleneth/module.json",
                    "has_panel": True,
                    "panel_label": "Cockpit",
                    "panel_url": "https://raw.githubusercontent.com/Retholtz/Soleneth-Modules/main/modules/star_citizen/soleneth/panel.html",
                    "features": ["Official", "Desktop Panel", "VR Presets"],
                    "stats": {"telemetry_provider": "native_file", "vr_preset_count": 3},
                },
                {
                    "id": "star_citizen__joe",
                    "package_id": "star_citizen/joe",
                    "game_id": "star_citizen",
                    "author_id": "joe",
                    "official": False,
                    "name": "Star Citizen",
                    "version": "1.1.0",
                    "description": "Joe's combat pack",
                    "author": "Joe",
                    "updated_at": "2026-12-21T12:00:00-05:00",
                    "process_names": ["StarCitizen.exe"],
                    "download_url": "https://raw.githubusercontent.com/Retholtz/Soleneth-Modules/main/modules/star_citizen/joe/module.json",
                    "features": ["Keybind Scanner"],
                    "stats": {"keybind_count": 20},
                },
            ],
        }

        with tempfile.TemporaryDirectory() as tmp:
            cache_file = Path(tmp) / "cache.json"
            user_dir = Path(tmp) / "user_modules"
            user_dir.mkdir(parents=True, exist_ok=True)
            mgr = ModuleManager(
                user_modules_dir=str(user_dir),
                cache_path=str(cache_file),
                http_fetcher=lambda u, t=10.0: json.dumps(nested_index).encode("utf-8"),
            )
            res = mgr.list_repo_modules(force_refresh=True)
            self.assertTrue(res["ok"])
            mods = res["modules"]
            self.assertEqual(
                [m["package_id"] for m in mods],
                ["star_citizen/soleneth", "star_citizen/joe", "star_citizen/sally"],
            )
            self.assertTrue(mods[0]["official"])
            self.assertFalse(mods[1]["official"])
            self.assertTrue(mods[2]["has_hud"])
            self.assertIn("HUD Overlay", mods[2]["features"])
            self.assertEqual(mods[2]["stats"]["trigger_count"], 5)

            matched = mgr.match_repo_module(exe_name="StarCitizen.exe")
            self.assertIsNotNone(matched)
            self.assertEqual(matched["package_id"], "star_citizen/soleneth")
            self.assertEqual(matched["available_pack_count"], 3)

    def test_multi_author_single_slot_switch_and_hud_lifecycle(self):
        from core.module_manager import ModuleManager

        repo_index = {
            "schema_version": 1,
            "modules": [
                {
                    "id": "star_citizen__joe",
                    "package_id": "star_citizen/joe",
                    "game_id": "star_citizen",
                    "author_id": "joe",
                    "official": False,
                    "name": "Star Citizen",
                    "version": "1.0.0",
                    "author": "Joe",
                    "process_names": ["StarCitizen.exe"],
                    "download_url": "https://raw.githubusercontent.com/Retholtz/Soleneth-Modules/main/modules/star_citizen/joe/module.json",
                    "has_hud": True,
                    "hud_url": "https://raw.githubusercontent.com/Retholtz/Soleneth-Modules/main/modules/star_citizen/joe/hud.html",
                },
                {
                    "id": "star_citizen__sally",
                    "package_id": "star_citizen/sally",
                    "game_id": "star_citizen",
                    "author_id": "sally",
                    "official": False,
                    "name": "Star Citizen",
                    "version": "2.0.0",
                    "author": "Sally",
                    "process_names": ["StarCitizen.exe"],
                    "download_url": "https://raw.githubusercontent.com/Retholtz/Soleneth-Modules/main/modules/star_citizen/sally/module.json",
                    "has_hud": False,
                },
            ],
        }

        def _fetch(url: str, timeout: float = 10.0) -> bytes:
            if url.endswith("index.json"):
                return json.dumps(repo_index).encode("utf-8")
            if url.endswith("hud.html"):
                return b"<html><body>Joe HUD</body></html>"
            if "/joe/" in url:
                return json.dumps({
                    "module_id": "star_citizen",
                    "display_name": "Star Citizen",
                    "version": "1.0.0",
                    "author": "Joe",
                }).encode("utf-8")
            return json.dumps({
                "module_id": "star_citizen",
                "display_name": "Star Citizen",
                "version": "2.0.0",
                "author": "Sally",
            }).encode("utf-8")

        with tempfile.TemporaryDirectory() as tmp:
            cache_file = Path(tmp) / "cache.json"
            user_dir = Path(tmp) / "data" / "game_modules"
            user_dir.mkdir(parents=True, exist_ok=True)
            personal_dir = Path(tmp) / "data" / "games"
            personal_dir.mkdir(parents=True, exist_ok=True)
            personal_profile = personal_dir / "star_citizen.json"
            personal_profile.write_text(json.dumps({"callsign": "Ace", "notes": "keep"}), encoding="utf-8")

            mgr = ModuleManager(
                user_modules_dir=str(user_dir),
                cache_path=str(cache_file),
                http_fetcher=_fetch,
            )

            with patch("core.module_manager.get_game_modules_dirs", return_value=[str(user_dir)]):
                mgr.list_repo_modules(force_refresh=True)

                # Install Joe's pack (with hud.html)
                inst_joe = mgr.install_repo_module("star_citizen__joe")
                self.assertTrue(inst_joe["ok"])
                self.assertTrue(inst_joe["hud_installed"])
                self.assertTrue((user_dir / "star_citizen.solenethmodule.json").is_file())
                self.assertTrue((user_dir / "star_citizen" / "hud.html").is_file())

                listed_after_joe = mgr.list_repo_modules(force_refresh=False)
                joe_e = next(m for m in listed_after_joe["modules"] if m["id"] == "star_citizen__joe")
                sally_e = next(m for m in listed_after_joe["modules"] if m["id"] == "star_citizen__sally")
                self.assertTrue(joe_e["installed"])
                self.assertFalse(joe_e["installed_other_author"])
                self.assertFalse(joe_e["update_available"])
                # Sally's higher version must NOT flag Joe's install as update_available
                self.assertFalse(sally_e["installed"])
                self.assertTrue(sally_e["installed_other_author"])
                self.assertFalse(sally_e["update_available"])
                self.assertEqual(sally_e["installed_game_author"], "Joe")
                self.assertEqual(listed_after_joe["update_count"], 0)

                # Switch to Sally's pack -> single-slot overwrite & stale hud.html removed
                inst_sally = mgr.install_repo_module("star_citizen__sally")
                self.assertTrue(inst_sally["ok"])
                self.assertFalse(inst_sally["hud_installed"])
                self.assertFalse((user_dir / "star_citizen" / "hud.html").exists())
                self.assertEqual(inst_sally["module"]["author_id"], "sally")
                self.assertEqual(inst_sally["module"]["version"], "2.0.0")
                self.assertTrue(personal_profile.is_file())

                # Uninstall removes canonical override cleanly
                uninst = mgr.uninstall_user_module("star_citizen")
                self.assertTrue(uninst["ok"])
                self.assertFalse((user_dir / "star_citizen.solenethmodule.json").exists())
                self.assertTrue(personal_profile.is_file())

    def test_preview_repo_module_read_only_and_security(self):
        from core.module_manager import ModuleManager

        repo_index = {
            "schema_version": 1,
            "modules": [
                {
                    "id": "star_citizen__joe",
                    "package_id": "star_citizen/joe",
                    "game_id": "star_citizen",
                    "author_id": "joe",
                    "official": False,
                    "name": "Star Citizen",
                    "version": "1.0.0",
                    "author": "Joe",
                    "download_url": "https://raw.githubusercontent.com/Retholtz/Soleneth-Modules/main/modules/star_citizen/joe/module.json",
                    "has_panel": True,
                    "panel_label": "Bridge",
                    "panel_url": "https://raw.githubusercontent.com/Retholtz/Soleneth-Modules/main/modules/star_citizen/joe/panel.html",
                    "has_hud": True,
                    "hud_url": "https://raw.githubusercontent.com/Retholtz/Soleneth-Modules/main/modules/star_citizen/joe/hud.html",
                }
            ],
        }

        def _fetch(url: str, timeout: float = 10.0) -> bytes:
            if url.endswith("index.json"):
                return json.dumps(repo_index).encode("utf-8")
            if url.endswith("panel.html"):
                return b"<html><body>Preview Panel</body></html>"
            if url.endswith("hud.html"):
                return b"<html><body>Preview HUD</body></html>"
            return json.dumps({
                "module_id": "star_citizen",
                "display_name": "Star Citizen",
                "version": "1.0.0",
                "author": "Joe",
                "executables": ["StarCitizen.exe"],
                "keybinds": {"landing gear": {"key": "n", "description": "Toggle gear"}},
                "default_triggers": [{"id": "gear_up", "name": "Gear Up", "event": "Liftoff", "action_type": "keybind"}],
                "default_vr_presets": {"Combat": {}},
                "companion_tabs": [{"id": "cargo", "label": "Cargo", "icon": "📦", "widget": "inventory", "source": "cargo"}],
                "hud_tabs": [{"id": "route", "label": "Route", "hide_chat_input": True}],
                "telemetry": {"provider_type": "vision_hud"},
            }).encode("utf-8")

        with tempfile.TemporaryDirectory() as tmp:
            cache_file = Path(tmp) / "cache.json"
            user_dir = Path(tmp) / "data" / "game_modules"
            user_dir.mkdir(parents=True, exist_ok=True)
            mgr = ModuleManager(
                user_modules_dir=str(user_dir),
                cache_path=str(cache_file),
                http_fetcher=_fetch,
            )
            mgr.list_repo_modules(force_refresh=True)

            # Untrusted URL rejected cleanly
            bad = mgr.preview_repo_module(
                "star_citizen__joe",
                download_url="https://evil.example.com/module.json",
            )
            self.assertFalse(bad["ok"])
            self.assertIn("Untrusted", bad["error"])

            # Valid preview returns full summary + panels with ZERO disk writes
            prev = mgr.preview_repo_module("star_citizen__joe")
            self.assertTrue(prev["ok"])
            self.assertEqual(prev["manifest_summary"]["keybind_total"], 1)
            self.assertEqual(prev["manifest_summary"]["trigger_total"], 1)
            self.assertEqual(prev["manifest_summary"]["vr_presets"], ["Combat"])
            self.assertEqual(prev["manifest_summary"]["companion_tabs"][0]["widget"], "inventory")
            self.assertEqual(prev["manifest_summary"]["companion_tabs"][0]["source"], "cargo")
            self.assertTrue(prev["manifest_summary"]["hud_tabs"][0]["hide_chat_input"])
            self.assertTrue(prev["panels"]["has_panel"])
            self.assertTrue(prev["panels"]["has_hud"])
            self.assertIn("Preview Panel", prev["panels"]["panel_html"])
            self.assertEqual(list(user_dir.iterdir()), [])

    def test_frontend_preview_modal_badges_and_sort_wired(self):
        html = (REPO_ROOT / "ui" / "static" / "index.html").read_text(encoding="utf-8")
        js = (REPO_ROOT / "ui" / "static" / "games_tab.js").read_text(encoding="utf-8")
        comp_js = (REPO_ROOT / "ui" / "static" / "companion.js").read_text(encoding="utf-8")

        for el_id in (
            "select-repo-modules-sort",
            "modal-repo-module-preview",
            "repo-preview-title",
            "repo-preview-compare-banner",
            "repo-preview-tabs",
            "repo-preview-body",
            "btn-repo-preview-install",
        ):
            self.assertIn(el_id, html)
            self.assertIn(el_id, js)

        self.assertIn('data-repo-filter="official"', html)
        self.assertIn("preview_repo_module", js)
        self.assertIn("repo-official-badge", js)
        self.assertIn("repo-updated-badge", js)
        self.assertIn("repo-feature-badge", js)
        self.assertIn("repo-game-group", js)
        self.assertIn("repo-preview-hud-tab-bar", js)
        self.assertIn("repo-preview-phone-tab-bar", js)
        self.assertIn("soleneth:switch_hud_tab", js)
        self.assertIn("hud_url", comp_js)
        self.assertIn("Switch on PC", comp_js)

    def test_auto_update_preferences_scoped_by_package_id(self):
        from core.module_manager import ModuleManager

        with tempfile.TemporaryDirectory() as tmp:
            cache_file = Path(tmp) / "module_repo_cache.json"
            user_dir = Path(tmp) / "user_modules"
            user_dir.mkdir(parents=True, exist_ok=True)
            cfg_store = {"modules": {"auto_update": {"star_sim/soleneth": True}}}
            saved_calls = []

            index_payload = {
                "schema_version": 1,
                "modules": [
                    {
                        "id": "star_sim__soleneth",
                        "game_id": "star_sim",
                        "author": "Soleneth",
                        "author_id": "soleneth",
                        "package_id": "star_sim/soleneth",
                        "version": "1.2.0",
                        "download_url": "https://raw.githubusercontent.com/Retholtz/Soleneth-Modules/main/star_sim/soleneth/module.json",
                    },
                    {
                        "id": "star_sim__alice",
                        "game_id": "star_sim",
                        "author": "Alice",
                        "author_id": "alice",
                        "package_id": "star_sim/alice",
                        "version": "1.2.0",
                        "download_url": "https://raw.githubusercontent.com/Retholtz/Soleneth-Modules/main/star_sim/alice/module.json",
                    },
                ],
            }

            def _setter(key: str, enabled: bool):
                saved_calls.append((key, enabled))
                cfg_store.setdefault("modules", {}).setdefault("auto_update", {})[key] = enabled

            mgr = ModuleManager(
                config_getter=lambda: cfg_store,
                auto_update_setter=_setter,
                user_modules_dir=str(user_dir),
                cache_path=str(cache_file),
                http_fetcher=lambda url, timeout=10.0: json.dumps(index_payload).encode("utf-8"),
            )

            res = mgr.list_repo_modules(force_refresh=True)
            by_pkg = {m["package_id"]: m for m in res["modules"]}
            self.assertTrue(by_pkg["star_sim/soleneth"]["auto_update"])
            self.assertFalse(by_pkg["star_sim/alice"]["auto_update"])

            toggle_res = mgr.set_module_auto_update("star_sim/soleneth", False)
            self.assertTrue(toggle_res["ok"])
            self.assertFalse(toggle_res["auto_update"])
            self.assertEqual(saved_calls, [("star_sim/soleneth", False)])
            self.assertFalse(cfg_store["modules"]["auto_update"]["star_sim/soleneth"])

            res_after = mgr.list_repo_modules(force_refresh=False)
            by_pkg_after = {m["package_id"]: m for m in res_after["modules"]}
            self.assertFalse(by_pkg_after["star_sim/soleneth"]["auto_update"])
            self.assertFalse(by_pkg_after["star_sim/alice"]["auto_update"])

    def test_update_all_installed_modules_respects_only_auto_update(self):
        from core.module_manager import ModuleManager

        with tempfile.TemporaryDirectory() as tmp:
            cache_file = Path(tmp) / "module_repo_cache.json"
            user_dir = Path(tmp) / "user_modules"
            user_dir.mkdir(parents=True, exist_ok=True)

            # Installed: game_a (auto_update=True, update available), game_b (auto_update=False, update available),
            # game_c (auto_update=True, already up to date). Not installed: game_d (update N/A).
            (user_dir / "game_a.solenethmodule.json").write_text(
                json.dumps({"module_id": "game_a", "display_name": "Game A", "version": "1.0.0", "_installed_package_id": "game_a/soleneth", "_installed_author_id": "soleneth"}),
                encoding="utf-8",
            )
            (user_dir / "game_b.solenethmodule.json").write_text(
                json.dumps({"module_id": "game_b", "display_name": "Game B", "version": "1.0.0", "_installed_package_id": "game_b/soleneth", "_installed_author_id": "soleneth"}),
                encoding="utf-8",
            )
            (user_dir / "game_c.solenethmodule.json").write_text(
                json.dumps({"module_id": "game_c", "display_name": "Game C", "version": "2.0.0", "_installed_package_id": "game_c/soleneth", "_installed_author_id": "soleneth"}),
                encoding="utf-8",
            )

            base = "https://raw.githubusercontent.com/Retholtz/Soleneth-Modules/main"
            index_payload = {
                "schema_version": 1,
                "modules": [
                    {"id": "game_a", "game_id": "game_a", "name": "Game A", "author": "Soleneth", "version": "1.1.0", "download_url": f"{base}/game_a.json"},
                    {"id": "game_b", "game_id": "game_b", "name": "Game B", "author": "Soleneth", "version": "1.2.0", "download_url": f"{base}/game_b.json"},
                    {"id": "game_c", "game_id": "game_c", "name": "Game C", "author": "Soleneth", "version": "2.0.0", "download_url": f"{base}/game_c.json"},
                    {"id": "game_d", "game_id": "game_d", "name": "Game D", "author": "Soleneth", "version": "1.0.0", "download_url": f"{base}/game_d.json"},
                ],
            }
            payloads = {
                f"{base}/index.json": index_payload,
                f"{base}/game_a.json": {"module_id": "game_a", "display_name": "Game A", "version": "1.1.0"},
                f"{base}/game_b.json": {"module_id": "game_b", "display_name": "Game B", "version": "1.2.0"},
                f"{base}/game_c.json": {"module_id": "game_c", "display_name": "Game C", "version": "2.0.0"},
                f"{base}/game_d.json": {"module_id": "game_d", "display_name": "Game D", "version": "1.0.0"},
            }
            cfg_store = {"modules": {"auto_update": {"game_a/soleneth": True, "game_b/soleneth": False, "game_c/soleneth": True}}}

            def _fetch(url: str, timeout: float = 10.0) -> bytes:
                if url in payloads:
                    return json.dumps(payloads[url]).encode("utf-8")
                return json.dumps(index_payload).encode("utf-8")

            mgr = ModuleManager(
                config_getter=lambda: cfg_store,
                user_modules_dir=str(user_dir),
                cache_path=str(cache_file),
                http_fetcher=_fetch,
            )

            # 1) only_auto_update=True updates ONLY game_a
            auto_res = mgr.update_all_installed_modules(force_refresh=True, only_auto_update=True)
            self.assertTrue(auto_res["ok"])
            self.assertTrue(auto_res["only_auto_update"])
            self.assertEqual(auto_res["updated_count"], 1)
            self.assertEqual(auto_res["updated"][0]["game_id"], "game_a")
            self.assertEqual(auto_res["updated"][0]["to_version"], "1.1.0")
            self.assertEqual(json.loads((user_dir / "game_a.solenethmodule.json").read_text(encoding="utf-8"))["version"], "1.1.0")
            self.assertEqual(json.loads((user_dir / "game_b.solenethmodule.json").read_text(encoding="utf-8"))["version"], "1.0.0")
            self.assertFalse((user_dir / "game_d.solenethmodule.json").exists())

            # 2) only_auto_update=False updates remaining outdated installed module (game_b)
            all_res = mgr.update_all_installed_modules(force_refresh=False, only_auto_update=False)
            self.assertTrue(all_res["ok"])
            self.assertFalse(all_res["only_auto_update"])
            self.assertEqual(all_res["updated_count"], 1)
            self.assertEqual(all_res["updated"][0]["game_id"], "game_b")
            self.assertEqual(all_res["updated"][0]["to_version"], "1.2.0")
            self.assertEqual(json.loads((user_dir / "game_b.solenethmodule.json").read_text(encoding="utf-8"))["version"], "1.2.0")
            self.assertFalse((user_dir / "game_d.solenethmodule.json").exists())

    def test_frontend_auto_update_toggle_and_update_all_wired(self):
        html = (REPO_ROOT / "ui" / "static" / "index.html").read_text(encoding="utf-8")
        games_js = (REPO_ROOT / "ui" / "static" / "games_tab.js").read_text(encoding="utf-8")
        app_js = (REPO_ROOT / "ui" / "static" / "app.js").read_text(encoding="utf-8")

        self.assertIn("btn-repo-modules-update-all", html)
        self.assertIn("btn-repo-modules-update-all", games_js)
        self.assertIn("chk-repo-auto-update", games_js)
        self.assertIn("handleUpdateAllRepoModules", games_js)
        self.assertIn("runAutoUpdateModulesOnStartup", games_js)
        self.assertIn("runAutoUpdateModulesOnStartup", app_js)
        self.assertIn("MODULE_AUTO_UPDATE_INTERVAL_MS", games_js)
        self.assertIn("24 * 60 * 60 * 1000", games_js)


if __name__ == "__main__":
    unittest.main()
