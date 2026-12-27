import os
from pathlib import Path
import re
import tempfile
import unittest

from assets.game_modules.elite_dangerous.plotter import (
    ElitePlotterManager,
    VALID_ROUTE_TYPES,
    _has_remaining_hop_matching,
    _is_route_completed,
)

REPO_ROOT = Path(__file__).resolve().parents[2]


def _sample_mining_route(mine_sys="Col 285 Sector SJ-Q d5-68", sell_sys="Col 285 Sector ZK-O d6-149", sell_station="Mining Outpost"):
    return {
        "route_type": "mining",
        "mining_mode": "profit",
        "mineral": "Platinum",
        "start_system": "Sol",
        "destination_system": sell_sys,
        "hops": [
            {"index": 1, "role": "mine", "system": mine_sys, "body": f"{mine_sys} 1 A Ring", "status": "current", "distance_ly": 25.0},
            {"index": 2, "role": "sell", "system": sell_sys, "station": sell_station, "sell_price": 260000, "demand": 5000, "status": "pending", "distance_ly": 15.0},
        ],
    }


def _sample_shadow_snapshot():
    return {
        "total_hops": 2,
        "max_leg_ly": 40.0,
        "legs": [
            {"system": "Harma", "station": "Gabriel Enterprise", "leg_type": "illegal", "destination_system": "Komo", "distance_ly": 22.0},
            {"system": "Komo", "station": "Komo Dock", "leg_type": "legal", "is_final_destination": True, "distance_ly": 18.0},
        ],
    }


class TestRouteLifecycleAndBadges(unittest.TestCase):
    def _make_plotter(self, tmpdir, on_updated=None):
        pm = ElitePlotterManager(
            state_path=os.path.join(tmpdir, "plotter.json"),
            clipboard_fn=lambda _: True,
        )
        if on_updated is not None:
            pm.set_route_updated_callback(on_updated)
        return pm

    def test_helpers_completed_and_matching(self):
        self.assertFalse(_is_route_completed(None))
        self.assertFalse(_is_route_completed({"hops": []}))
        self.assertFalse(_is_route_completed({"hops": [{"system": "A", "status": "completed"}, {"system": "B", "status": "current"}]}))
        self.assertTrue(_is_route_completed({"hops": [{"system": "A", "status": "completed"}, {"system": "B", "status": "completed"}]}))

        route = {
            "hops": [
                {"system": "Sol", "status": "completed"},
                {"system": "Lave", "status": "current"},
                {"system": "Leesti", "destination_system": "Diso", "status": "pending"},
            ]
        }
        self.assertFalse(_has_remaining_hop_matching(route, "sol"))
        self.assertTrue(_has_remaining_hop_matching(route, "LAVE"))
        self.assertTrue(_has_remaining_hop_matching(route, "diso"))
        self.assertFalse(_has_remaining_hop_matching(route, "Beagle Point"))

    def test_plotting_new_active_route_clears_old_route_and_notifies(self):
        with tempfile.TemporaryDirectory() as tmp:
            events = []
            pm = self._make_plotter(tmp, on_updated=lambda snap: events.append(snap["active_route_type"]))

            # 1. Start with a Mining route
            r1 = pm.set_mining_route(_sample_mining_route(), set_active=True)
            self.assertTrue(r1["success"])
            self.assertEqual(pm.get_snapshot()["active_route_type"], "mining")
            self.assertIsNotNone(pm.get_snapshot()["routes"]["mining"])
            self.assertEqual(events[-1], "mining")

            # 2. Plot a Custom route -> Mining slot MUST be cleared, badge becomes 'custom'
            r2 = pm.set_custom_route(
                [{"system": "Shinrarta Dezhra", "station": "Jameson Memorial", "purpose": "Errand"}],
                title="Errands",
                set_active=True,
            )
            self.assertTrue(r2["success"])
            snap2 = pm.get_snapshot()
            self.assertEqual(snap2["active_route_type"], "custom")
            self.assertIsNone(snap2["routes"]["mining"])
            self.assertIsNotNone(snap2["routes"]["custom"])
            self.assertEqual(events[-1], "custom")

            # 3. Plot a Shadow Run -> Custom slot MUST be cleared, badge becomes 'shadow'
            r3 = pm.set_shadow_route(_sample_shadow_snapshot(), set_active=True)
            self.assertTrue(r3["success"])
            snap3 = pm.get_snapshot()
            self.assertEqual(snap3["active_route_type"], "shadow")
            for rt in VALID_ROUTE_TYPES:
                if rt == "shadow":
                    self.assertIsNotNone(snap3["routes"][rt])
                else:
                    self.assertIsNone(snap3["routes"][rt], f"Expected stale slot '{rt}' to be cleared")
            self.assertEqual(events[-1], "shadow")

    def test_completed_mining_route_cleared_on_nav_route_event(self):
        with tempfile.TemporaryDirectory() as tmp:
            events = []
            pm = self._make_plotter(tmp, on_updated=lambda snap: events.append(snap["active_route_type"]))

            pm.set_mining_route(_sample_mining_route(), set_active=True)
            # Complete hop 1 and hop 2
            pm.handle_journal_event(
                "MiningRefined",
                {"event": "MiningRefined", "Type": "$platinum_name;"},
                state_snapshot={"star_system": "Col 285 Sector SJ-Q d5-68"},
            )
            pm.handle_journal_event(
                "Docked",
                {"event": "Docked", "StarSystem": "Col 285 Sector ZK-O d6-149", "StationName": "Mining Outpost"},
            )
            # Immediately after docking, completed route is still visible for tests/UI
            snap_done = pm.get_snapshot()
            self.assertTrue(_is_route_completed(snap_done["routes"]["mining"]))

            # When a new in-game NavRoute is plotted, the completed Mining route is pruned!
            events.clear()
            nav_res = pm.handle_journal_event(
                "NavRoute",
                {"event": "NavRoute"},
                state_snapshot={"route_destination": "LP 855-14"},
            )
            self.assertTrue(nav_res["changed"])
            snap_after = pm.get_snapshot()
            self.assertIsNone(snap_after["routes"]["mining"])
            self.assertIsNone(snap_after["active_route_type"])
            self.assertIn(None, events)

    def test_in_progress_route_preserved_on_manual_nav_route_but_cleared_on_explicit_unrelated_route(self):
        with tempfile.TemporaryDirectory() as tmp:
            events = []
            pm = self._make_plotter(tmp, on_updated=lambda snap: events.append(snap["active_route_type"]))

            pm.set_mining_route(_sample_mining_route(), set_active=True)
            # Manual Galaxy Map NavRoute detour preserves active uncompleted route
            nav_res = pm.handle_journal_event(
                "NavRoute",
                {"event": "NavRoute"},
                state_snapshot={"route_destination": "Fuel Star Alpha"},
            )
            self.assertFalse(nav_res["changed"])
            self.assertEqual(pm.get_snapshot()["active_route_type"], "mining")

            # Explicit RoutePlotted matching a remaining hop keeps it active
            ev_match = pm.handle_in_game_route_plotted(
                destination_system="Col 285 Sector SJ-Q d5-68",
                clear_unrelated_active=True,
            )
            self.assertFalse(ev_match["changed"])
            self.assertEqual(pm.get_snapshot()["active_route_type"], "mining")

            # Explicit RoutePlotted to an unrelated destination clears the old Mining route
            events.clear()
            ev_unrel = pm.handle_in_game_route_plotted(
                destination_system="Shinrarta Dezhra",
                clear_unrelated_active=True,
            )
            self.assertTrue(ev_unrel["changed"])
            self.assertIn("mining", ev_unrel["cleared"])
            self.assertIsNone(pm.get_snapshot()["routes"]["mining"])
            self.assertIsNone(pm.get_snapshot()["active_route_type"])
            self.assertEqual(events[-1], None)

    def test_clear_route_skips_completed_fallback_and_notifies(self):
        with tempfile.TemporaryDirectory() as tmp:
            events = []
            pm = self._make_plotter(tmp, on_updated=lambda snap: events.append(snap["active_route_type"]))

            # Seed an old completed route alongside an active route via set_active=False + manual injection
            pm.set_custom_route([{"system": "Sol", "purpose": "Waypoint"}], title="Active", set_active=True)
            with pm._lock:
                pm._state["routes"]["mining"] = _sample_mining_route()
                for h in pm._state["routes"]["mining"]["hops"]:
                    h["status"] = "completed"
                pm._save_state()

            events.clear()
            pm.clear_route("custom")
            snap = pm.get_snapshot()
            self.assertIsNone(snap["routes"]["custom"])
            self.assertIsNone(snap["active_route_type"])
            self.assertEqual(events[-1], None)

    def test_ui_templates_yield_completed_route_to_in_game_and_auto_switch(self):
        hud = (REPO_ROOT / "assets" / "game_modules" / "elite_dangerous" / "hud.html").read_text(encoding="utf-8")
        self.assertIn("spanshHasRemaining", hud)
        self.assertIn("userHasRemaining", hud)
        self.assertIn("(spanshHasRemaining || !userHasRemaining)", hud)
        self.assertIn('mining: "⛏️ MINING"', hud)
        self.assertIn('activeSpanshType === "mining"', hud)
        self.assertIsNone(re.search(r"https?://", hud, re.IGNORECASE))
        self.assertNotIn("fetch(", hud)
        self.assertNotIn("pywebview", hud.lower())
        self.assertNotIn("XMLHttpRequest", hud)
        self.assertNotIn("WebSocket", hud)

        panel = (REPO_ROOT / "assets" / "game_modules" / "elite_dangerous" / "panel.html").read_text(encoding="utf-8")
        self.assertIn("lastObservedActiveRouteType", panel)
        self.assertIn("hasRemainingHops", panel)
        self.assertIn("userHasRemaining", panel)

        comp = (REPO_ROOT / "assets" / "game_modules" / "elite_dangerous" / "companion.html").read_text(encoding="utf-8")
        self.assertIn("lastObservedActiveRouteType", comp)
        self.assertIn("hasRemainingHops", comp)
        self.assertIn("userHasRemaining", comp)


if __name__ == "__main__":
    unittest.main()
