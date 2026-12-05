import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


class TestGameMemoryOverhaul(unittest.TestCase):
    def _make_manager(self, tmp_dir: str):
        from core.game_manager import GameManager

        pfile = Path(tmp_dir) / "profiles.json"
        pfile.write_text(
            json.dumps({
                "active_profile": "space_sim",
                "profiles": {
                    "space_sim": {
                        "display_name": "Space Sim",
                        "process_name": "SpaceSim.exe",
                    }
                },
            }),
            encoding="utf-8",
        )
        with patch.object(GameManager, "detect_foreground_game", return_value=None), \
             patch.object(GameManager, "detect_running_game", return_value=None), \
             patch.object(GameManager, "is_game_running", return_value=False):
            return GameManager(profiles_path=str(pfile))

    def test_cap_500_protects_manual_and_pinned_memories(self):
        from core.game_manager import GAME_MEMORY_MAX_STORED

        self.assertEqual(GAME_MEMORY_MAX_STORED, 500)
        with tempfile.TemporaryDirectory() as tmp:
            gm = self._make_manager(tmp)
            r_manual = gm.add_game_memory("space_sim", "Never betray the Imperial Fleet.", category="allegiance", source="user")
            r_auto_pin = gm.add_game_memory("space_sim", "Home base is Jameson Memorial.", category="poi", source="reflexion", pinned=True)
            self.assertTrue(r_manual["success"])
            self.assertTrue(r_auto_pin["success"])
            self.assertTrue(r_auto_pin["memory"]["ephemeral"])

            for i in range(510):
                res = gm.add_game_memory("space_sim", f"Auto scouting log number {i} in sector alpha-{i}.", category="general", source="reflexion")
                self.assertTrue(res["success"])

            mems = gm.get_game_memories("space_sim")
            self.assertEqual(len(mems), 500)
            facts = {m["fact"] for m in mems}
            self.assertIn("Never betray the Imperial Fleet.", facts)
            self.assertIn("Home base is Jameson Memorial.", facts)
            gm.close()

    def test_poi_category_ephemeral_and_near_duplicate_merge(self):
        with tempfile.TemporaryDirectory() as tmp:
            gm = self._make_manager(tmp)
            r1 = gm.add_game_memory(
                "space_sim",
                "Active construction project Villeneuve Legacy in Col 285 Sector SJ-Q d5-68.",
                category="poi",
                source="reflexion",
            )
            self.assertTrue(r1["success"])
            self.assertTrue(r1["memory"]["ephemeral"])

            r2 = gm.add_game_memory(
                "space_sim",
                "Active construction project Villeneuve Legacy in Col 285 Sector SJ-Q d5-68 needing steel.",
                category="poi",
                source="reflexion",
            )
            self.assertTrue(r2["duplicate"])
            self.assertEqual(len(gm.get_game_memories("space_sim")), 1)
            self.assertIn("needing steel", gm.get_game_memories("space_sim")[0]["fact"])
            gm.close()

    def test_pin_toggle_search_and_telemetry_prompt_selection(self):
        with tempfile.TemporaryDirectory() as tmp:
            gm = self._make_manager(tmp)
            r_pin = gm.add_game_memory("space_sim", "Prefers shieldless cargo hauling.", category="playstyle", source="reflexion")
            gm.toggle_game_memory_pin("space_sim", r_pin["memory"]["id"], True)

            # Fill >25 core memories so older non-pinned assets wouldn't normally fit in Tier A
            r_bat = gm.add_game_memory("space_sim", "Panther Clipper BAT II carries 1298 tons of cargo.", category="asset", source="reflexion")
            for i in range(30):
                gm.add_game_memory("space_sim", f"Cockpit preset alpha_{i} beta_{i} gamma_{i} configured.", category="preference", source="reflexion")

            mock_adapter = MagicMock()
            mock_adapter.get_state.return_value = {"ship": "BAT II", "system": "Sol"}
            gm.telemetry_adapter = mock_adapter

            selected, total = gm.select_game_memories_for_prompt("space_sim", max_core=25, max_contextual=8)
            self.assertEqual(total, 32)
            self.assertLessEqual(len(selected), 33)
            sel_facts = {m["fact"] for m in selected}
            self.assertIn("Prefers shieldless cargo hauling.", sel_facts)
            self.assertIn("Panther Clipper BAT II carries 1298 tons of cargo.", sel_facts)

            search_res = gm.search_game_memories("space_sim", query="BAT II", category="asset")
            self.assertEqual(search_res["status"], "success")
            self.assertEqual(search_res["matches"][0]["id"], r_bat["memory"]["id"])
            gm.close()

    def test_consolidate_deterministic_and_llm_preserves_protected(self):
        with tempfile.TemporaryDirectory() as tmp:
            gm = self._make_manager(tmp)
            # Seed legacy duplicate entries directly (simulating pre-overhaul profile)
            prof = gm.get_profile("space_sim")
            prof["game_memories"] = [
                {"id": "gm_1", "category": "npc", "fact": "Always protect Stark.", "source": "user", "pinned": False, "ephemeral": False, "timestamp": 1.0},
                {"id": "gm_2", "category": "asset", "fact": "User operates a ship named BAT II with 1298 tons cargo capacity.", "source": "reflexion", "pinned": False, "ephemeral": False, "timestamp": 2.0},
                {"id": "gm_3", "category": "asset", "fact": "User flies a ship named BAT II with 1298 tons cargo capacity.", "source": "reflexion", "pinned": False, "ephemeral": False, "timestamp": 3.0},
                {"id": "gm_4", "category": "poi", "fact": "Completed construction at Naylor Progress.", "source": "reflexion", "pinned": False, "ephemeral": True, "timestamp": 4.0},
            ]

            # Deterministic consolidation merges the two BAT II variants
            det_res = gm.consolidate_game_memories("space_sim", genai_client=None)
            self.assertTrue(det_res["success"])
            self.assertFalse(det_res["used_llm"])
            self.assertEqual(det_res["before"], 4)
            self.assertEqual(det_res["after"], 3)

            # Mock LLM consolidation that tries to omit the protected MANUAL memory -> backend restores it
            mock_client = MagicMock()
            mock_resp = MagicMock()
            mock_resp.text = json.dumps({
                "consolidated": [
                    {
                        "category": "asset",
                        "fact": "Panther Clipper BAT II (1,298t cargo hauler).",
                        "ephemeral": False,
                        "pinned": False,
                        "source": "reflexion",
                    }
                ]
            })
            mock_client.models.generate_content.return_value = mock_resp

            llm_res = gm.consolidate_game_memories("space_sim", genai_client=mock_client)
            self.assertTrue(llm_res["success"])
            self.assertTrue(llm_res["used_llm"])
            facts = {m["fact"] for m in gm.get_game_memories("space_sim")}
            self.assertIn("Always protect Stark.", facts)
            self.assertIn("Panther Clipper BAT II (1,298t cargo hauler).", facts)
            gm.close()

    def test_recall_game_memory_tool_registered_and_works(self):
        from tools.dispatcher import ToolDispatcher
        from tools.game_tools import register_game_tools

        with tempfile.TemporaryDirectory() as tmp:
            gm = self._make_manager(tmp)
            gm.add_game_memory("space_sim", "Cobra Mk V named Nighthawk is stored at Jameson.", category="asset", source="reflexion")
            dispatcher = ToolDispatcher()
            register_game_tools(dispatcher, gm)
            self.assertIn("recall_game_memory", dispatcher._custom_handlers)
            out = dispatcher._custom_handlers["recall_game_memory"](query="Nighthawk", category="asset")
            self.assertEqual(out["status"], "success")
            self.assertEqual(len(out["matches"]), 1)
            self.assertIn("Nighthawk", out["matches"][0]["fact"])
            gm.close()

    def test_frontend_memory_subsections_and_consolidate_wired(self):
        html = (REPO_ROOT / "ui" / "static" / "index.html").read_text(encoding="utf-8")
        css = (REPO_ROOT / "ui" / "static" / "style.css").read_text(encoding="utf-8")
        js = (REPO_ROOT / "ui" / "static" / "games_tab.js").read_text(encoding="utf-8")

        for el_id in (
            "game-memory-count-pill",
            "btn-consolidate-game-memories",
            "input-filter-game-memories",
            'value="poi"',
        ):
            self.assertIn(el_id, html)
        for cls in (".memory-category-accordion", ".memory-category-header", ".memory-category-body", ".btn-pin-memory"):
            self.assertIn(cls, css)
        for sym in ("GAME_MEMORY_CATEGORIES", "consolidate_game_memories", "toggle_game_memory_pin", "soleneth_memory_cat_accordion_v1"):
            self.assertIn(sym, js)


if __name__ == "__main__":
    unittest.main()
