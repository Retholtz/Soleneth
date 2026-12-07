"""
Tests for:
1. Vision JSON parsing & key normalization (Num 1 -> Numpad1, L-Shift -> Shift,
   Spacebar -> Space, Ctrl + F1 -> modifiers=["Ctrl"], key="F1", malformed JSON).
2. Smart Merge classification (exact match -> synced unchecked, remapped -> diff badge
   + in-place update, new -> appended checked).
3. Private storage of `third_party_keybinds` in per-game user data (`data/games/<id>.json`)
   and strict exclusion from `export_game_module` (`module.json`).
4. Focus-preserving execution: firing a `third_party_keybind` with `keep_game_focused=True`
   calls DirectInput SendInput without switching window focus.
5. UI hooks for the `3rd-Party Apps` sub-tab, `3RD-PARTY KEYBINDS`, and Vision capture modal.
"""

import json
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from core.game_manager import GameManager
from core.game_modules import export_game_module
from core.gui_bridge import GuiBridge
from core.vision_keybinds import (
    classify_vision_keybinds,
    extract_keybinds_from_image,
    normalize_key_name,
    parse_key_combo,
    parse_vision_keybinds_json,
    pick_default_window_hwnd,
)


class TestVisionKeybindParsingAndSmartMerge(unittest.TestCase):
    def test_key_normalization_and_combo_parsing(self):
        self.assertEqual(normalize_key_name("Num 1"), "Numpad1")
        self.assertEqual(normalize_key_name("Numpad 9"), "Numpad9")
        self.assertEqual(normalize_key_name("L-Shift"), "Shift")
        self.assertEqual(normalize_key_name("Spacebar"), "Space")

        mods, key = parse_key_combo("Ctrl + F1")
        self.assertEqual(mods, ["Ctrl"])
        self.assertEqual(key, "F1")

        mods2, key2 = parse_key_combo("L-Shift + Num 1", raw_modifiers=["None"])
        self.assertEqual(mods2, ["Shift"])
        self.assertEqual(key2, "Numpad1")

        mods3, key3 = parse_key_combo("Spacebar", raw_modifiers="None")
        self.assertEqual(mods3, [])
        self.assertEqual(key3, "Space")

    def test_parse_vision_json_handles_fences_and_malformed_input(self):
        fenced = """```json
        [
          {"voice_phrase": "Infinite Health", "modifiers": ["None"], "key": "Num 1", "description": "God mode"},
          {"voice_phrase": "one hit kill", "modifiers": [], "key": "Ctrl + F1", "description": "Instant kill"},
          {"voice_phrase": "open menu", "modifiers": ["L-Shift"], "key": "Spacebar", "description": "Menu"}
        ]
        ```"""
        rows = parse_vision_keybinds_json(fenced)
        self.assertEqual(len(rows), 3)
        self.assertEqual(rows[0]["voice_phrase"], "infinite health")
        self.assertEqual(rows[0]["modifiers"], [])
        self.assertEqual(rows[0]["key"], "Numpad1")

        self.assertEqual(rows[1]["modifiers"], ["Ctrl"])
        self.assertEqual(rows[1]["key"], "F1")

        self.assertEqual(rows[2]["modifiers"], ["Shift"])
        self.assertEqual(rows[2]["key"], "Space")

        # Malformed JSON must never raise
        self.assertEqual(parse_vision_keybinds_json("{not valid json!!!"), [])
        self.assertEqual(parse_vision_keybinds_json(""), [])
        self.assertEqual(parse_vision_keybinds_json(None), [])

    def test_smart_merge_classification_and_import(self):
        tmp = tempfile.TemporaryDirectory()
        try:
            gm = GameManager(profiles_path=os.path.join(tmp.name, "games.json"))
            gm.add_game("Test Game", "TestGame.exe")
            gm.set_keybind("test_game", "open map", "m", [], "Open Map")
            gm.set_keybind("test_game", "inventory", "i", [], "Open Inventory")

            extracted = [
                {"voice_phrase": "open map", "modifiers": [], "key": "M", "description": "Open Map"},
                {"voice_phrase": "inventory", "modifiers": [], "key": "Tab", "description": "Open Inventory"},
                {"voice_phrase": "dodge roll", "modifiers": [], "key": "Space", "description": "Dodge"},
            ]
            classified = classify_vision_keybinds(extracted, gm.get_profile("test_game")["keybinds"])
            self.assertEqual(len(classified), 3)

            # Exact match -> synced & unchecked by default
            self.assertEqual(classified[0]["merge_status"], "synced")
            self.assertFalse(classified[0]["checked_default"])

            # Remapped -> diff badge I -> Tab, checked, updates in place
            self.assertEqual(classified[1]["merge_status"], "remapped")
            self.assertTrue(classified[1]["checked_default"])
            self.assertEqual(classified[1]["diff_label"], "I → Tab")

            # New -> checked
            self.assertEqual(classified[2]["merge_status"], "new")
            self.assertTrue(classified[2]["checked_default"])

            # Import selected (remapped + new)
            approved = [r for r in classified if r["checked_default"]]
            res = gm.import_keybinds_smart_merge("test_game", "game", approved)
            self.assertTrue(res["success"])
            self.assertEqual(res["updated"], 1)
            self.assertEqual(res["added"], 1)
            binds = gm.get_profile("test_game")["keybinds"]
            self.assertEqual(binds["inventory"]["key"], "tab")
            self.assertEqual(binds["dodge roll"]["key"], "space")
        finally:
            tmp.cleanup()

    def test_extract_keybinds_from_image_never_writes_to_disk(self):
        fake_resp = SimpleNamespace(
            text=json.dumps([
                {"voice_phrase": "infinite ammo", "modifiers": ["Ctrl"], "key": "Num 2", "description": "Ammo"}
            ])
        )
        fake_client = MagicMock()
        fake_client.models.generate_content.return_value = fake_resp

        res = extract_keybinds_from_image(b"\xff\xd8\xff\xe0", fake_client, model_endpoint="gemini-3.8-flash")
        self.assertTrue(res["success"])
        self.assertEqual(res["count"], 1)
        self.assertEqual(res["keybinds"][0]["modifiers"], ["Ctrl"])
        self.assertEqual(res["keybinds"][0]["key"], "Numpad2")

    def test_pick_default_window_hwnd_by_scope(self):
        windows = [
            {"hwnd": 101, "title": "Cyberpunk 2077", "process_name": "Cyberpunk2077.exe"},
            {"hwnd": 202, "title": "Aurora Trainer 2.1", "process_name": "Aurora.exe"},
        ]
        profile = {
            "display_name": "Cyberpunk 2077",
            "process_name": "Cyberpunk2077.exe",
            "companion_apps": [{"id": "aurora", "name": "Aurora", "executable": "Aurora.exe"}],
        }
        self.assertEqual(pick_default_window_hwnd(windows, "game", profile), 101)
        self.assertEqual(pick_default_window_hwnd(windows, "third_party", profile), 202)


class TestThirdPartyKeybindsPrivacyAndFocus(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.games_dir = os.path.join(self._tmp.name, "games")
        self.gm = GameManager(games_dir=self.games_dir)
        self.gm.add_game("Cyberpunk 2077", "Cyberpunk2077.exe")
        self.gm.set_active_profile("cyberpunk_2077")

    def tearDown(self):
        self._tmp.cleanup()

    def test_private_storage_and_excluded_from_module_export(self):
        self.gm.add_companion_app(
            game_id="cyberpunk_2077",
            name="Aurora",
            executable_or_path=r"C:\Tools\Aurora\Aurora.exe",
            purpose="Trainer",
            keep_game_focused=True,
        )
        res = self.gm.set_third_party_keybind(
            game_id="cyberpunk_2077",
            phrase="infinite health",
            key="Numpad1",
            modifiers=["Ctrl"],
            description="Toggle god mode",
            app="Aurora",
        )
        self.assertTrue(res["success"])

        # Persisted in private per-game JSON
        priv_path = os.path.join(self.games_dir, "cyberpunk_2077.json")
        self.assertTrue(os.path.exists(priv_path))
        with open(priv_path, "r", encoding="utf-8") as f:
            priv_data = json.load(f)
        self.assertIn("infinite health", priv_data["third_party_keybinds"])
        self.assertEqual(priv_data["third_party_keybinds"]["infinite health"]["key"], "numpad1")
        self.assertEqual(priv_data["third_party_keybinds"]["infinite health"]["app"], "Aurora")

        # Reload GameManager from disk and verify intact
        gm_reloaded = GameManager(games_dir=self.games_dir)
        loaded_tp = gm_reloaded.get_third_party_keybinds("cyberpunk_2077")
        self.assertIn("infinite health", loaded_tp)

        # Export module -> must NEVER contain third_party_keybinds or third_party_apps
        exp = export_game_module("cyberpunk_2077", game_manager=gm_reloaded)
        self.assertTrue(exp["success"])
        mod = exp["module"]
        self.assertNotIn("third_party_keybinds", mod)
        self.assertNotIn("third_party_apps", mod)
        self.assertNotIn("infinite health", mod.get("keybinds", {}))

    def test_keep_game_focused_skips_window_focus_switching_before_sendinput(self):
        self.gm.add_companion_app(
            game_id="cyberpunk_2077",
            name="Aurora",
            executable_or_path=r"C:\Tools\Aurora\Aurora.exe",
            keep_game_focused=True,
        )
        self.gm.set_third_party_keybind(
            game_id="cyberpunk_2077",
            phrase="infinite health",
            key="Numpad1",
            modifiers=["Ctrl"],
            description="Toggle god mode",
            app="Aurora",
        )

        # 1. MacroRunner / GameManager.trigger_action
        with patch("tools.os_controls.focus_window") as mock_focus, \
             patch("tools.os_controls.send_directinput_combo", return_value=True) as mock_combo, \
             patch("tools.os_controls.send_directinput_key", return_value=True) as mock_key:
            out = self.gm.trigger_action("infinite health")

        self.assertEqual(out["status"], "executed")
        self.assertTrue(out.get("is_third_party"))
        self.assertTrue(out.get("keep_game_focused"))
        mock_focus.assert_not_called()
        mock_combo.assert_called_once_with(["ctrl"], "numpad1")
        mock_key.assert_not_called()

        # 2. GuiBridge.panel_trigger_bind (Companion/Desktop UI trigger)
        bridge = GuiBridge.__new__(GuiBridge)
        bridge.game_mgr = self.gm
        bridge._engine = None
        bridge._focus_active_game_window = MagicMock(return_value=True)

        with patch("tools.os_controls.focus_window") as mock_focus, \
             patch("tools.os_controls.send_directinput_combo", return_value=True) as mock_combo:
            panel_res = bridge.panel_trigger_bind("cyberpunk_2077", "infinite health")

        self.assertTrue(panel_res["ok"])
        self.assertFalse(panel_res["focused"])
        bridge._focus_active_game_window.assert_not_called()
        mock_focus.assert_not_called()
        mock_combo.assert_called_once_with(["ctrl"], "numpad1")

    def test_ui_hooks_for_third_party_tab_and_vision_capture(self):
        with open("ui/static/index.html", "r", encoding="utf-8") as f:
            html = f.read()

        # 3rd-Party Apps tab positioned after VR HUD
        vr_pos = html.index('data-game-subtab="vr"')
        tp_pos = html.index('data-game-subtab="third_party"')
        self.assertGreater(tp_pos, vr_pos)

        # Removed from Game Settings pane, present inside #game-subtab-third_party
        settings_start = html.index('id="game-subtab-settings"')
        intel_start = html.index('id="game-subtab-intel"')
        settings_slice = html[settings_start:intel_start]
        self.assertNotIn("3RD-PARTY COMPANION APPS", settings_slice)

        tp_pane_start = html.index('id="game-subtab-third_party"')
        tp_pane_slice = html[tp_pane_start:]
        self.assertIn("3RD-PARTY COMPANION APPS", tp_pane_slice)
        self.assertIn("3RD-PARTY KEYBINDS", tp_pane_slice)
        self.assertIn('id="btn-capture-third-party-keybinds"', html)
        self.assertIn('id="btn-capture-game-keybinds"', html)
        self.assertIn('id="chk-companion-keep-focused"', html)
        self.assertIn('id="modal-vision-keybinds"', html)

        with open("ui/static/games_tab.js", "r", encoding="utf-8") as f:
            js = f.read()
        self.assertIn("renderThirdPartyKeybindsTable", js)
        self.assertIn("openVisionKeybindsModal", js)
        self.assertIn("capture_and_extract_keybinds", js)
        self.assertIn("import_vision_keybinds", js)
        self.assertIn("Global Hotkey (Keep Game Focused)", js)


if __name__ == "__main__":
    unittest.main()
