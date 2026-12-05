import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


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


if __name__ == "__main__":
    unittest.main()
