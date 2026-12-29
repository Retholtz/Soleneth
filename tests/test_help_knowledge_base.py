"""
tests/test_help_knowledge_base.py - Tests for Soleneth's JSON + SQLite FTS5 Help Knowledge Base
"""

import asyncio
import json
import os
import types
import unittest

from tests import _helpers  # noqa: F401 - ensures repo root is on sys.path
from core.game_engine import GameEngine
from core.help_knowledge_base import HelpKnowledgeBase, PROMPT_DIRECTIVE_START, PROMPT_DIRECTIVE_END
from core.paths import resource_path
from tools.dispatcher import ToolDispatcher, get_all_tool_declarations
from tools.help_tools import collect_live_state, register_help_tools
from tools.payload_sanitizer import EXEMPT_TOOLS, sanitize_tool_result


ALLOWED_CATEGORIES = {
    "overview",
    "desktop",
    "gaming",
    "vr_hud",
    "ttrpg",
    "projects",
    "voice_audio",
    "integrations",
    "memory_preferences",
    "settings_system",
}

ALLOWED_HOOKS = {
    "hotkeys",
    "vr_settings",
    "vr_presets",
    "hud_settings",
    "audio_settings",
    "active_mode",
    "games",
    "skills",
    "projects",
    "campaigns",
    "integrations",
    "whitelist",
}

REQUIRED_KEYS = {
    "id",
    "title",
    "category",
    "aliases",
    "overview",
    "verbal_controls",
    "manual_controls",
    "capabilities",
}


class _FakeHotkeyManager:
    hud_mode_display = "Ctrl+Shift+H"
    vr_reset_hotkey_enabled = True
    vr_reset_display = "Ctrl+Alt+V"
    hud_tab_cycle_display = "F9"
    plotter_next_hop_display = "F10"
    key_display = "Mouse4"
    ptt_controller_display = "Button 4"


class _FakeEngine:
    def __init__(self, cfg, mode="desktop"):
        self._cfg = cfg
        self._mode = mode
        self.hotkey_manager = _FakeHotkeyManager()
        self.active_workspace_type = "project" if mode == "project" else "general"
        self.help_kb = HelpKnowledgeBase()
        self.game_engine = None
        self.game_mgr = types.SimpleNamespace(
            data={"active_profile": "elite_dangerous", "profiles": {"elite_dangerous": {"vr_presets": {"CustomDock": {}}}}},
            get_profile=lambda pid: {"vr_presets": {"CustomDock": {}}},
            is_game_mode_active=lambda: self._mode == "game",
        )
        self.project_service = types.SimpleNamespace(data={"active_project": "demo", "projects": {"demo": {}}})
        self.ttrpg_service = types.SimpleNamespace(manifest={"active_campaign": "elf_hunt", "campaigns": {"elf_hunt": {}}})

    def config_getter(self):
        return self._cfg

    def is_ttrpg_session_active(self):
        return self._mode == "ttrpg"

    def is_effective_game_mode_active(self):
        return self._mode == "game"

    def get_active_domain(self):
        return self._mode


class TestHelpKnowledgeBase(unittest.TestCase):
    def test_json_files_integrity_and_schema(self):
        help_dir = resource_path("assets", "help")
        self.assertTrue(os.path.isdir(help_dir))

        schema_path = os.path.join(help_dir, "_schema.json")
        self.assertTrue(os.path.isfile(schema_path))
        with open(schema_path, "r", encoding="utf-8") as sf:
            schema = json.load(sf)
        self.assertEqual(schema["type"], "object")

        topic_files = sorted(
            f for f in os.listdir(help_dir)
            if f.endswith(".json") and not f.startswith("_")
        )
        self.assertEqual(len(topic_files), 18)

        seen_ids = set()
        for fname in topic_files:
            fpath = os.path.join(help_dir, fname)
            with open(fpath, "r", encoding="utf-8") as f:
                data = json.load(f)
            self.assertIsInstance(data, dict, f"{fname} must be a JSON object")
            missing = REQUIRED_KEYS - set(data.keys())
            self.assertFalse(missing, f"{fname} missing required keys: {missing}")
            self.assertNotIn("voice_summary", data, f"{fname} must NOT contain hardcoded voice_summary")
            self.assertNotIn(data["id"], seen_ids, f"Duplicate id: {data['id']}")
            seen_ids.add(data["id"])
            self.assertIn(data["category"], ALLOWED_CATEGORIES, f"{fname} invalid category: {data['category']}")
            self.assertIsInstance(data["aliases"], list)
            self.assertGreaterEqual(len(data["aliases"]), 1)
            self.assertIsInstance(data["overview"], str)
            self.assertGreaterEqual(len(data["overview"]), 10)
            self.assertIsInstance(data["verbal_controls"], list)
            self.assertIsInstance(data["manual_controls"], list)
            self.assertIsInstance(data["capabilities"], list)
            for hook in data.get("live_state_hooks") or []:
                self.assertIn(hook, ALLOWED_HOOKS, f"{fname} unknown hook: {hook}")

    def test_fts5_search_ranking_and_edge_cases(self):
        kb = HelpKnowledgeBase()
        self.assertEqual(len(kb.list_topics()), 18)
        self.assertTrue(kb._fts_enabled)

        # Core user example: VR HUD setup in a game
        vr_res = kb.search("how do I set up the VR HUD in a game")
        self.assertEqual(vr_res["status"], "success")
        self.assertEqual(vr_res["mode"], "topics")
        self.assertEqual(vr_res["matches"][0]["id"], "vr_hud")
        self.assertGreater(len(vr_res["matches"][0]["verbal_controls"]), 0)
        self.assertGreater(len(vr_res["matches"][0]["manual_controls"]), 0)

        # Audio / PTT / Wake Word
        self.assertEqual(kb.search("push to talk hotkey")["matches"][0]["id"], "voice_audio_and_biometrics")
        self.assertEqual(kb.search("wake word")["matches"][0]["id"], "voice_audio_and_biometrics")

        # Elite Dangerous
        self.assertEqual(kb.search("neutron highway plotter elite dangerous")["matches"][0]["id"], "elite_dangerous_module")

        # TTRPG
        self.assertEqual(kb.search("roll dice D&D campaign character sheet")["matches"][0]["id"], "ttrpg_roleplay_gm")

        # Broad overview / catalog queries
        for broad in ("what can you do", ""):
            cat_res = kb.search(broad)
            self.assertEqual(cat_res["mode"], "catalog")
            self.assertEqual(len(cat_res["topics"]), 18)

        # Special FTS5 syntax characters must never raise
        weird_res = kb.search('VR HUD?! (SteamVR) - "test" * : ^')
        self.assertEqual(weird_res["status"], "success")
        self.assertEqual(weird_res["matches"][0]["id"], "vr_hud")

        # Category filter
        filtered = kb.search("overlay", category="vr_hud")
        self.assertTrue(all(t["category"] == "vr_hud" for t in filtered["matches"]))
        self.assertEqual(filtered["matches"][0]["id"], "vr_hud")

    def test_tool_registration_dispatch_no_truncation_and_secret_redaction(self):
        secret_cfg = {
            "api": {
                "agent_name": "Nova",
                "api_key_encrypted": "SUPER_SECRET_API_KEY_12345",
            },
            "steam_api_key": "SUPER_SECRET_STEAM_KEY_67890",
            "oauth_tokens": {"google": "SUPER_SECRET_OAUTH_TOKEN"},
            "ui": {
                "agent_name": "Nova",
                "vr_anchor": "wrist_left",
                "vr_enabled": True,
                "vr_runtime": "openxr",
                "vr_scale": 1.15,
            },
            "integrations": {
                "replay_capture": {
                    "enabled": True,
                    "backend": "obs",
                    "obs": {"password": "SUPER_SECRET_OBS_PASSWORD"},
                }
            },
        }
        eng = _FakeEngine(secret_cfg, mode="desktop")
        dispatcher = ToolDispatcher(
            config_getter=eng.config_getter,
            whitelist_getter=lambda: ["notepad.exe", "chrome.exe"],
        )
        dispatcher.engine = eng
        register_help_tools(dispatcher, engine=eng, knowledge_base=eng.help_kb)

        self.assertIn("lookup_soleneth_help", EXEMPT_TOOLS)

        core_names = {d["name"] for d in dispatcher.get_core_declarations()}
        all_names = {d["name"] for d in get_all_tool_declarations()}
        self.assertIn("lookup_soleneth_help", core_names)
        self.assertIn("lookup_soleneth_help", all_names)

        result = asyncio.run(
            dispatcher.dispatch("lookup_soleneth_help", {"query": "how do I set up the VR HUD in a game"})
        )
        self.assertEqual(result["status"], "success")
        self.assertNotIn("summary", result)  # must NOT be truncated by payload_sanitizer
        self.assertEqual(result["matches"][0]["id"], "vr_hud")
        self.assertEqual(result["live_state"]["hotkeys"]["vr_reset_hotkey"], "Ctrl+Alt+V")
        self.assertEqual(result["live_state"]["vr_settings"]["vr_anchor"], "wrist_left")
        self.assertEqual(result["live_state"]["vr_settings"]["vr_runtime"], "openxr")
        self.assertIn("CustomDock", result["live_state"]["vr_presets"]["custom_for_active_game"])

        # Secret redaction check across ALL hooks
        all_hooks_state = collect_live_state(ALLOWED_HOOKS, engine=eng, dispatcher=dispatcher)
        dumped = json.dumps(all_hooks_state)
        for secret in (
            "SUPER_SECRET_API_KEY_12345",
            "SUPER_SECRET_STEAM_KEY_67890",
            "SUPER_SECRET_OAUTH_TOKEN",
            "SUPER_SECRET_OBS_PASSWORD",
        ):
            self.assertNotIn(secret, dumped, f"Secret leaked in live_state: {secret}")

        # Direct sanitizer check preserves large help payload
        sanitized = sanitize_tool_result("lookup_soleneth_help", result)
        self.assertNotIn("summary", sanitized)
        self.assertEqual(sanitized["matches"][0]["id"], "vr_hud")

    def test_workspace_visibility_and_prompt_identity(self):
        from core.engine import SolenethEngine

        self.assertIn("lookup_soleneth_help", GameEngine.CORE_GAME_TOOL_NAMES)

        sample_decls = [
            {"name": "lookup_soleneth_help", "description": "help"},
            {"name": "roll_dice", "description": "dice"},
            {"name": "query_project_knowledge_base", "description": "proj"},
        ]

        # Check _filter_tools_for_workspace across all 4 modes
        for mode in ("desktop", "game", "project", "ttrpg"):
            eng = _FakeEngine({"ui": {"agent_name": "Nova"}}, mode=mode)
            eng.dispatcher = types.SimpleNamespace(get_game_only_tool_names=lambda: set())
            filtered = SolenethEngine._filter_tools_for_workspace(eng, sample_decls)
            names = {d["name"] for d in filtered}
            self.assertIn("lookup_soleneth_help", names, f"lookup_soleneth_help stripped in mode={mode}")

        kb = HelpKnowledgeBase()
        prompt_block = kb.get_prompt_capability_index(agent_name="Nova", mode="game")
        self.assertIn(PROMPT_DIRECTIVE_START, prompt_block)
        self.assertIn(PROMPT_DIRECTIVE_END, prompt_block)
        self.assertIn("NOVA", prompt_block.upper())
        self.assertIn("lookup_soleneth_help", prompt_block)
        self.assertNotIn("your name is soleneth", prompt_block.lower())
        self.assertIn("out-of-character", prompt_block.lower())

    def test_pyinstaller_spec_bundles_assets_help(self):
        spec_path = resource_path("soleneth.spec")
        with open(spec_path, "r", encoding="utf-8") as f:
            spec_text = f.read()
        self.assertIn("assets/help", spec_text)


if __name__ == "__main__":
    unittest.main()
