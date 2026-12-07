"""
Bundled First-Party GameExtension for Elite Dangerous.
Houses all Elite-specific runtime subsystems (Spansh Plotter, EDDN Sync, System Intel,
Ambient Radio Chatter, and SQLite Journal Indexer) outside of `core/`.
"""

from __future__ import annotations

import os
from typing import Any, Dict, List, Optional

from core.game_extensions import GameExtension
from core.logger import get_logger

from .ambient_radio import AmbientRadioEngine
from .bgs_powerplay import BgsPowerplayTracker
from .callouts import CALLOUT_TOGGLES, EliteCalloutsEngine
from .eddn_sync import EddnUploaderWorker
from .engineering_shopping import EngineeringShoppingManager, normalize_shopping_item_input
from .journal_indexer import JournalIndexer
from .plotter import ElitePlotterManager, is_elite_dangerous_game

logger = get_logger("EliteDangerousExtension")

DEFAULT_BOOKMARK_FOLDERS: List[str] = [
    "Mining",
    "Exobiology",
    "Farming",
    "Trade",
    "Scenic",
    "Settlements",
    "Stations",
    "General",
]

_BOOKMARK_FOLDER_ALIASES: Dict[str, str] = {
    "": "General",
    "general": "General",
    "settlement": "Settlements",
    "settlements": "Settlements",
    "odyssey settlement": "Settlements",
    "odyssey settlements": "Settlements",
    "station": "Stations",
    "stations": "Stations",
    "port": "Stations",
    "ports": "Stations",
    "starport": "Stations",
    "starports": "Stations",
    "outpost": "Stations",
    "outposts": "Stations",
    "carrier": "Stations",
    "fleet carrier": "Stations",
    "mining": "Mining",
    "mine": "Mining",
    "hotspot": "Mining",
    "hotspots": "Mining",
    "ring": "Mining",
    "exobiology": "Exobiology",
    "exobio": "Exobiology",
    "bio": "Exobiology",
    "biology": "Exobiology",
    "farming": "Farming",
    "farm": "Farming",
    "materials": "Farming",
    "material": "Farming",
    "mats": "Farming",
    "trade": "Trade",
    "trading": "Trade",
    "market": "Trade",
    "scenic": "Scenic",
    "sightseeing": "Scenic",
    "view": "Scenic",
}


def _normalize_bookmark_folder(raw_folder: Any) -> str:
    clean = str(raw_folder or "").strip()
    if not clean:
        return "General"
    low = clean.lower()
    if low in _BOOKMARK_FOLDER_ALIASES:
        return _BOOKMARK_FOLDER_ALIASES[low]
    for canon in DEFAULT_BOOKMARK_FOLDERS:
        if canon.lower() == low:
            return canon
    return clean


class EliteDangerousExtension(GameExtension):
    module_id = "elite_dangerous"
    version = "1.0.0"
    author = "Soleneth"
    description = (
        "Official Elite Dangerous extension: Spansh Plotter, EDDN Sync, "
        "System Intel, Ambient Radio Chatter, Crew Callouts, Custom Bookmarks, "
        "Carrier Crews, and Journal History Indexer."
    )

    def __init__(self) -> None:
        self.game_manager: Any = None
        self.engine: Any = None
        self.plotter: Optional[ElitePlotterManager] = None
        self.eddn_worker: Optional[EddnUploaderWorker] = None
        self.ambient_radio: Optional[AmbientRadioEngine] = None
        self.journal_indexer: Optional[JournalIndexer] = None
        self.callouts: Optional[EliteCalloutsEngine] = None
        self.shopping_manager: EngineeringShoppingManager = EngineeringShoppingManager()
        self.bgs_powerplay: BgsPowerplayTracker = BgsPowerplayTracker()

    def matches_game(self, game_id: str, profile: Optional[Dict[str, Any]] = None) -> bool:
        return bool(is_elite_dangerous_game(game_id, profile))

    def get_callout_toggles(self) -> List[Dict[str, Any]]:
        return [dict(item) for item in CALLOUT_TOGGLES]

    def on_callout_settings_changed(self, game_id: str, settings: Dict[str, bool]) -> None:
        if self.callouts is not None:
            self.callouts.on_callout_settings_changed(game_id, settings)

    def get_poi_extra_section(self, game_id: str) -> Optional[Dict[str, Any]]:
        prof = self.game_manager.get_profile(game_id) if self.game_manager is not None else None
        if not self.matches_game(game_id, prof):
            return None
        return {
            "id": "ed_custom_bookmarks",
            "type": "bookmarks",
            "title": "CUSTOM BOOKMARKS",
            "icon": "🔖",
            "subtitle": "Categorized systems, mining hotspots, exobiology sites, and scenic waypoints stored in history.db.",
            "default_folders": list(DEFAULT_BOOKMARK_FOLDERS),
        }

    def _resolve_journal_dir(self, game_manager: Any) -> Optional[str]:
        if game_manager is None:
            return None
        adapter = getattr(game_manager, "active_telemetry_adapter", None)
        adapter_dir = getattr(adapter, "journal_dir", None)
        if isinstance(adapter_dir, str) and adapter_dir.strip():
            return os.path.expandvars(adapter_dir.strip())

        for gid in ("elite_dangerous", "elite_dangerous_64"):
            try:
                prof = game_manager.get_profile(gid)
            except Exception:
                prof = None
            if not isinstance(prof, dict):
                continue
            tel = prof.get("telemetry") if isinstance(prof.get("telemetry"), dict) else {}
            raw = tel.get("dir") or prof.get("journal_dir") or prof.get("telemetry_dir") or ""
            if isinstance(raw, str) and raw.strip():
                return os.path.expandvars(raw.strip())
        return None

    def start(self, game_manager: Any, engine: Any = None) -> None:
        self.game_manager = game_manager
        self.engine = engine

        if game_manager is not None:
            if getattr(game_manager, "ed_plotter", None) is None:
                game_manager.ed_plotter = ElitePlotterManager()
            self.plotter = game_manager.ed_plotter

            if getattr(game_manager, "eddn_worker", None) is None:
                game_manager.eddn_worker = EddnUploaderWorker(game_manager)
            self.eddn_worker = game_manager.eddn_worker

            if getattr(game_manager, "ed_journal_indexer", None) is None:
                game_manager.ed_journal_indexer = JournalIndexer(
                    journal_dir=self._resolve_journal_dir(game_manager),
                )
            self.journal_indexer = game_manager.ed_journal_indexer
        else:
            self.plotter = self.plotter or ElitePlotterManager()
            self.journal_indexer = self.journal_indexer or JournalIndexer()

        if self.journal_indexer is not None:
            try:
                self.journal_indexer.start()
            except Exception as e:
                logger.debug("[ED_EXT] Error starting journal_indexer: %s", e)

        try:
            jdir = self._resolve_journal_dir(game_manager)
            if jdir:
                self.bgs_powerplay.seed_from_journal_dir(jdir)
        except Exception as e:
            logger.debug("[ED_EXT] Error seeding bgs_powerplay: %s", e)

        if self.ambient_radio is None and game_manager is not None:
            tts_mgr = getattr(engine, "tts_manager", None) if engine is not None else None
            self.ambient_radio = AmbientRadioEngine(
                game_manager,
                engine=engine,
                tts_manager=tts_mgr,
            )
            game_manager.ambient_radio = self.ambient_radio

        if self.callouts is None:
            self.callouts = EliteCalloutsEngine(
                game_manager=game_manager,
                engine=engine,
                journal_indexer=self.journal_indexer,
                bgs_tracker=self.bgs_powerplay,
            )
        else:
            self.callouts.game_manager = game_manager
            self.callouts.engine = engine
            self.callouts.journal_indexer = self.journal_indexer
            self.callouts.bgs_tracker = self.bgs_powerplay
        self.callouts.start()

    def stop(self) -> None:
        if self.callouts is not None:
            try:
                self.callouts.stop()
            except Exception as e:
                logger.debug("[ED_EXT] Error stopping callouts: %s", e)
        if self.ambient_radio is not None:
            try:
                self.ambient_radio.stop()
            except Exception as e:
                logger.debug("[ED_EXT] Error stopping ambient_radio: %s", e)
        if self.journal_indexer is not None:
            try:
                self.journal_indexer.stop()
            except Exception as e:
                logger.debug("[ED_EXT] Error stopping journal_indexer: %s", e)

    def _inject_history_context(
        self,
        ctx: Dict[str, str],
        state_snapshot: Any,
    ) -> None:
        clean_ctx = {k: v for k, v in (ctx or {}).items() if v}
        if isinstance(state_snapshot, dict):
            state_snapshot["history_context"] = dict(clean_ctx)
        adapter = getattr(self.game_manager, "active_telemetry_adapter", None) if self.game_manager is not None else None
        if adapter is not None and isinstance(getattr(adapter, "state", None), dict):
            lock = getattr(adapter, "_lock", None)
            if lock is not None:
                with lock:
                    adapter.state["history_context"] = dict(clean_ctx)
            else:
                adapter.state["history_context"] = dict(clean_ctx)

    def on_telemetry_event(
        self,
        game_id: str,
        event_type: str,
        raw_event: Dict[str, Any],
        state_snapshot: Dict[str, Any],
    ) -> None:
        prof = self.game_manager.get_profile(game_id) if self.game_manager is not None else None
        if not self.matches_game(game_id, prof):
            return
        if self.journal_indexer is not None:
            try:
                ctx = self.journal_indexer.process_live_event(event_type, raw_event)
                self._inject_history_context(ctx, state_snapshot)
            except Exception as e:
                logger.debug("[ED_EXT] journal_indexer.process_live_event error: %s", e)
        if self.plotter is not None:
            try:
                self.plotter.handle_journal_event(event_type, raw_event, state_snapshot)
            except Exception as e:
                logger.debug("[ED_EXT] plotter.handle_journal_event error: %s", e)
        if self.eddn_worker is not None:
            try:
                self.eddn_worker.handle_journal_event(game_id, event_type, raw_event, state_snapshot)
            except Exception as e:
                logger.debug("[ED_EXT] eddn_worker.handle_journal_event error: %s", e)
        if self.ambient_radio is not None:
            try:
                self.ambient_radio.handle_telemetry_event(game_id, event_type, raw_event, state_snapshot)
            except Exception as e:
                logger.debug("[ED_EXT] ambient_radio.handle_telemetry_event error: %s", e)
        try:
            self.shopping_manager.update_from_journal_event(event_type, raw_event)
        except Exception as e:
            logger.debug("[ED_EXT] shopping_manager.update_from_journal_event error: %s", e)
        try:
            self.bgs_powerplay.handle_journal_event(event_type, raw_event)
        except Exception as e:
            logger.debug("[ED_EXT] bgs_powerplay.handle_journal_event error: %s", e)
        if self.callouts is not None:
            try:
                self.callouts.handle_telemetry_event(game_id, event_type, raw_event, state_snapshot)
            except Exception as e:
                logger.debug("[ED_EXT] callouts.handle_telemetry_event error: %s", e)

    def _build_shopping_list_payload(self, game_manager: Any = None) -> Dict[str, Any]:
        gm = game_manager or self.game_manager
        indexer = self.journal_indexer or (getattr(gm, "ed_journal_indexer", None) if gm is not None else None)
        items = indexer.list_shopping_list_items() if indexer is not None else []
        diff = self.shopping_manager.compute_shopping_diff(items)
        return {"success": True, **diff}

    def enrich_panel_telemetry(
        self,
        game_id: str,
        telemetry: Dict[str, Any],
        game_manager: Any = None,
    ) -> Optional[Dict[str, Any]]:
        gm = game_manager or self.game_manager
        prof = gm.get_profile(game_id) if gm is not None else None
        if not self.matches_game(game_id, prof):
            return None
        try:
            lp = telemetry.get("local_profile_panels") if isinstance(telemetry, dict) else None
            if isinstance(lp, dict) and isinstance(lp.get("materials"), list):
                self.shopping_manager.seed_from_profile_lines(lp.get("materials"))
        except Exception:
            pass
        return {
            "bgs_powerplay": self.bgs_powerplay.get_state_snapshot(),
            "shopping_list": self._build_shopping_list_payload(gm),
        }

    def get_system_prompt_hint(
        self,
        game_id: str,
        profile: Optional[Dict[str, Any]] = None,
    ) -> str:
        if not self.matches_game(game_id, profile):
            return ""
        return (
            "6. ELITE DANGEROUS BRIDGE, BOOKMARKS, SHOPPING LIST & BGS TOOLS:\n"
            "   - For saving, listing, deleting, or plotting Custom Bookmarks (Mining, Exobiology, Farming, Trade, Scenic, "
            "Settlements, Stations, General), ALWAYS call `manage_commander_bookmarks` (not `remember_game_poi`) — omit "
            "`system_name` on save to auto-capture the Commander's live star system and docked/landed settlement or station.\n"
            "   - To pin, remove, clear, or check missing materials on the Engineering Shopping List (e.g., pinning G5 FSD "
            "Increased Range), ALWAYS call `manage_engineering_shopping_list`.\n"
            "   - For live Powerplay 2.0 pledge/rank/merits/system stance, BGS faction influences, active conflicts, or BGS "
            "tick countdown, call `get_bgs_powerplay_status`.\n"
            "   - For lifetime visited systems, docked stations, encountered/destroyed NPCs, ships, or exobiology scans, call "
            "`query_commander_history`."
        )

    def register_tools(self, dispatcher: Any, game_manager: Any, engine: Any = None) -> List[str]:
        if dispatcher is None or not hasattr(dispatcher, "register"):
            return []

        ext = self

        @dispatcher.register(
            name="query_commander_history",
            description=(
                "Queries the Commander's persistent Elite Dangerous SQLite journal history for lifetime totals, "
                "visited star systems, docked stations, encountered or destroyed NPCs, ship records, or exobiology scans."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "query_type": {
                        "type": "string",
                        "enum": [
                            "summary",
                            "system",
                            "station",
                            "npc",
                            "ship",
                            "top_systems",
                            "top_stations",
                            "top_npcs",
                            "exobiology",
                        ],
                        "description": "Type of history query to execute.",
                    },
                    "target": {
                        "type": "string",
                        "description": "Optional system, station, NPC pilot, ship, or species name to look up.",
                    },
                    "limit": {
                        "type": "integer",
                        "description": "Optional max rows for top_* queries (default 5, max 10).",
                    },
                },
                "required": ["query_type"],
            },
        )
        def query_commander_history(
            query_type: str,
            target: Optional[str] = None,
            limit: int = 5,
        ) -> Dict[str, Any]:
            indexer = ext.journal_indexer or getattr(game_manager, "ed_journal_indexer", None)
            if indexer is None:
                return {"success": False, "error": "Commander history indexer is not initialized."}
            return indexer.query_history(query_type=query_type, target=target, limit=limit)

        @dispatcher.register(
            name="manage_commander_bookmarks",
            description=(
                "Saves, lists, deletes, or plots a course to the Commander's categorized Elite Dangerous "
                "Custom Bookmarks (Mining, Exobiology, Farming, Trade, Scenic, Settlements, Stations, General) in history.db."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["save", "list", "delete", "plot"],
                        "description": "Bookmark action to perform.",
                    },
                    "name": {
                        "type": "string",
                        "description": "Bookmark name (e.g. 'Platinum Hotspot') or name to look up for plot/delete.",
                    },
                    "system_name": {
                        "type": "string",
                        "description": "Star system name (auto-filled from current location if omitted on save).",
                    },
                    "body_or_station": {
                        "type": "string",
                        "description": "Optional body, settlement, or station name (auto-filled from live telemetry if omitted).",
                    },
                    "folder": {
                        "type": "string",
                        "description": "Bookmark folder/category: Mining, Exobiology, Farming, Trade, Scenic, Settlements, Stations, or General.",
                    },
                    "notes": {
                        "type": "string",
                        "description": "Optional notes for this bookmark.",
                    },
                    "bookmark_id": {
                        "type": "integer",
                        "description": "Optional bookmark ID for updating or deleting.",
                    },
                    "search": {
                        "type": "string",
                        "description": "Optional search filter when listing bookmarks.",
                    },
                },
                "required": ["action"],
            },
        )
        def manage_commander_bookmarks(
            action: str,
            name: Optional[str] = None,
            system_name: Optional[str] = None,
            body_or_station: Optional[str] = None,
            folder: Optional[str] = None,
            notes: Optional[str] = None,
            bookmark_id: Optional[int] = None,
            search: Optional[str] = None,
        ) -> Dict[str, Any]:
            act = str(action or "").strip().lower()
            bridge_map = {
                "save": "save_bookmark",
                "list": "list_bookmarks",
                "delete": "delete_bookmark",
                "plot": "plot_bookmark",
            }
            mapped = bridge_map.get(act)
            if not mapped:
                return {"success": False, "error": f"Unsupported bookmark action '{action}'."}
            payload: Dict[str, Any] = {}
            if name is not None:
                payload["name"] = name
            if system_name is not None:
                payload["system_name"] = system_name
            elif act == "save":
                payload["use_current_location"] = True
            if body_or_station is not None:
                payload["body_or_station"] = body_or_station
            if folder is not None:
                payload["folder"] = folder
            if notes is not None:
                payload["notes"] = notes
            if bookmark_id is not None:
                payload["bookmark_id"] = bookmark_id
            if search is not None:
                payload["search"] = search
            res = ext.handle_bridge_action(mapped, payload, game_manager=game_manager, engine=engine)
            return res if isinstance(res, dict) else {"success": False, "error": "Bookmark action unavailable."}

        @dispatcher.register(
            name="manage_engineering_shopping_list",
            description=(
                "Manages the Commander's Elite Dangerous Engineering Shopping List: summarize pinned blueprints, "
                "list missing materials against live inventory, add a blueprint (e.g. Grade 5 Increased Range FSD), "
                "remove an item, or clear the list."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["summary", "missing", "add", "remove", "clear"],
                        "description": "Shopping list operation to perform.",
                    },
                    "module_name": {
                        "type": "string",
                        "description": "Module name (e.g. 'Frame Shift Drive', 'Thrusters', 'Power Plant').",
                    },
                    "blueprint_name": {
                        "type": "string",
                        "description": "Blueprint name (e.g. 'Increased Range', 'Dirty', 'Charge Enhanced').",
                    },
                    "grade_from": {
                        "type": "integer",
                        "description": "Starting grade (1-5, default 1).",
                    },
                    "grade_to": {
                        "type": "integer",
                        "description": "Target grade (1-5, default 5).",
                    },
                    "experimental_effect": {
                        "type": "string",
                        "description": "Optional experimental effect (e.g. 'Mass Manager', 'Drag Drives').",
                    },
                    "engineer_name": {
                        "type": "string",
                        "description": "Optional engineer name.",
                    },
                    "category": {
                        "type": "string",
                        "enum": ["ship", "suit", "weapon"],
                        "description": "Blueprint category (default 'ship').",
                    },
                    "item_id": {
                        "type": "integer",
                        "description": "Item ID when removing a pinned blueprint.",
                    },
                },
                "required": ["action"],
            },
        )
        def manage_engineering_shopping_list(
            action: str,
            module_name: Optional[str] = None,
            blueprint_name: Optional[str] = None,
            grade_from: int = 1,
            grade_to: int = 5,
            experimental_effect: Optional[str] = None,
            engineer_name: Optional[str] = None,
            category: str = "ship",
            item_id: Optional[int] = None,
        ) -> Dict[str, Any]:
            act = str(action or "").strip().lower()
            if act in ("summary", "missing"):
                res = ext.handle_bridge_action("get_shopping_list", {}, game_manager=game_manager, engine=engine) or {}
                if act == "missing" and isinstance(res, dict):
                    mats = [m for m in (res.get("materials") or []) if not m.get("fulfilled")]
                    return {
                        "success": bool(res.get("success", True)),
                        "pinned_count": len(res.get("items") or []),
                        "missing_materials": mats,
                        "summary": res.get("summary") or {},
                    }
                return res
            if act == "add":
                res = ext.handle_bridge_action(
                    "add_shopping_list_item",
                    {
                        "module_name": module_name or "",
                        "blueprint_name": blueprint_name or "",
                        "grade_from": grade_from,
                        "grade_to": grade_to,
                        "experimental_effect": experimental_effect or "",
                        "engineer_name": engineer_name or "",
                        "category": category or "ship",
                    },
                    game_manager=game_manager,
                    engine=engine,
                )
                return res if isinstance(res, dict) else {"success": False, "error": "Failed adding item."}
            if act == "remove":
                res = ext.handle_bridge_action(
                    "remove_shopping_list_item",
                    {"item_id": item_id},
                    game_manager=game_manager,
                    engine=engine,
                )
                return res if isinstance(res, dict) else {"success": False, "error": "Failed removing item."}
            if act == "clear":
                res = ext.handle_bridge_action("clear_shopping_list", {}, game_manager=game_manager, engine=engine)
                return res if isinstance(res, dict) else {"success": False, "error": "Failed clearing list."}
            return {"success": False, "error": f"Unsupported shopping list action '{action}'."}

        @dispatcher.register(
            name="get_bgs_powerplay_status",
            description=(
                "Returns the Commander's live Powerplay 2.0 status (pledge, rank, merits, system stance) "
                "and current system BGS minor factions, influences, active conflicts, and daily tick countdown."
            ),
            parameters={"type": "object", "properties": {}},
        )
        def get_bgs_powerplay_status() -> Dict[str, Any]:
            return {"success": True, **ext.bgs_powerplay.get_state_snapshot()}

        return [
            "query_commander_history",
            "manage_commander_bookmarks",
            "manage_engineering_shopping_list",
            "get_bgs_powerplay_status",
        ]

    def _get_live_location_fields(self, game_manager: Any = None) -> Dict[str, str]:
        gm = game_manager or self.game_manager
        sys_name = ""
        body_or_stn = ""
        adapter = getattr(gm, "active_telemetry_adapter", None) if gm is not None else None
        if adapter is not None and hasattr(adapter, "get_state"):
            try:
                st = adapter.get_state() or {}
                sys_name = str(st.get("star_system") or "").strip()
                body_or_stn = str(
                    st.get("station")
                    or st.get("status_body_name")
                    or st.get("body")
                    or ""
                ).strip()
            except Exception:
                pass
        if not sys_name and self.plotter is not None:
            try:
                snap = self.plotter.get_snapshot()
                sys_name = str(snap.get("current_system") or "").strip()
            except Exception:
                pass
        return {"system_name": sys_name, "body_or_station": body_or_stn}

    def handle_bridge_action(
        self,
        action: str,
        payload: Dict[str, Any],
        game_manager: Any = None,
        engine: Any = None,
    ) -> Optional[Dict[str, Any]]:
        gm = game_manager or self.game_manager
        indexer = self.journal_indexer or (getattr(gm, "ed_journal_indexer", None) if gm is not None else None)
        data = payload if isinstance(payload, dict) else {}

        if action == "get_commander_history_stats":
            if indexer is None:
                return {"success": False, "error": "Commander history indexer is not initialized."}
            return indexer.get_stats()

        if action == "list_bookmarks":
            if indexer is None:
                return {"success": False, "error": "Commander history indexer is not initialized."}
            raw_folder = data.get("folder")
            norm_folder = None
            if raw_folder is not None and str(raw_folder).strip() and str(raw_folder).strip().lower() != "all":
                norm_folder = _normalize_bookmark_folder(raw_folder)
            res = indexer.list_bookmarks(
                folder=norm_folder,
                search=data.get("search"),
            )
            loc = self._get_live_location_fields(gm)
            res["current_system"] = loc["system_name"]
            res["current_body_or_station"] = loc["body_or_station"]
            res["default_folders"] = list(DEFAULT_BOOKMARK_FOLDERS)
            return res

        if action == "save_bookmark":
            if indexer is None:
                return {"success": False, "error": "Commander history indexer is not initialized."}
            loc = self._get_live_location_fields(gm)
            sys_name = str(data.get("system_name") or "").strip()
            body_or_stn = str(data.get("body_or_station") or "").strip()
            if data.get("use_current_location") or not sys_name:
                sys_name = sys_name or loc["system_name"]
                if not body_or_stn:
                    body_or_stn = loc["body_or_station"]
            bm_name = str(data.get("name") or "").strip()
            if not bm_name and body_or_stn:
                bm_name = body_or_stn
            elif not bm_name and sys_name:
                bm_name = sys_name
            return indexer.save_bookmark(
                name=bm_name,
                system_name=sys_name,
                body_or_station=body_or_stn,
                folder=_normalize_bookmark_folder(data.get("folder")),
                notes=str(data.get("notes") or ""),
                bookmark_id=data.get("bookmark_id"),
            )

        if action == "delete_bookmark":
            if indexer is None:
                return {"success": False, "error": "Commander history indexer is not initialized."}
            bid = data.get("bookmark_id") or data.get("id")
            if bid is None and data.get("name"):
                match = indexer.find_bookmark(str(data.get("name")))
                if match:
                    bid = match.get("id")
            if bid is None:
                return {"success": False, "error": "Bookmark ID or matching name is required."}
            return indexer.delete_bookmark(bid)

        if action == "plot_bookmark":
            sys_name = str(data.get("system_name") or "").strip()
            bm_rec: Optional[Dict[str, Any]] = None
            if not sys_name and indexer is not None:
                bid = data.get("bookmark_id") or data.get("id")
                if bid is not None:
                    listing = indexer.list_bookmarks()
                    for bm in (listing.get("bookmarks") or []):
                        if str(bm.get("id")) == str(bid):
                            bm_rec = bm
                            sys_name = str(bm.get("system_name") or "").strip()
                            break
                if not sys_name and data.get("name"):
                    bm_rec = indexer.find_bookmark(str(data.get("name")))
                    if bm_rec:
                        sys_name = str(bm_rec.get("system_name") or "").strip()
            if not sys_name:
                return {"success": False, "error": "No matching bookmark or system_name found to plot."}

            plotter = self.plotter or (getattr(gm, "ed_plotter", None) if gm is not None else None)
            if plotter is not None and hasattr(plotter, "copy_system_name"):
                copy_res = plotter.copy_system_name(sys_name)
                return {
                    "success": True,
                    "system": sys_name,
                    "clipboard_copied": bool(copy_res.get("success")),
                    "bookmark": bm_rec,
                    "message": f"Copied '{sys_name}' to clipboard for Galaxy Map plotting.",
                }
            return {
                "success": True,
                "system": sys_name,
                "clipboard_copied": False,
                "bookmark": bm_rec,
                "message": f"Target system resolved: {sys_name}.",
            }

        if action == "get_shopping_list":
            if indexer is None:
                return {"success": False, "error": "Commander history indexer is not initialized."}
            return self._build_shopping_list_payload(gm)

        if action == "add_shopping_list_item":
            if indexer is None:
                return {"success": False, "error": "Commander history indexer is not initialized."}
            norm_item = normalize_shopping_item_input(
                module_name=str(data.get("module_name") or ""),
                blueprint_name=str(data.get("blueprint_name") or ""),
                grade_from=data.get("grade_from", 1),
                grade_to=data.get("grade_to", 5),
                experimental_effect=str(data.get("experimental_effect") or ""),
                category=str(data.get("category") or "ship"),
            )
            add_res = indexer.add_shopping_list_item(
                module_name=norm_item["module_name"],
                blueprint_name=norm_item["blueprint_name"],
                grade_from=norm_item["grade_from"],
                grade_to=norm_item["grade_to"],
                experimental_effect=norm_item["experimental_effect"],
                engineer_name=str(data.get("engineer_name") or ""),
                category=norm_item["category"],
            )
            if not add_res.get("success"):
                return add_res
            return {**self._build_shopping_list_payload(gm), "added_item": add_res.get("item")}

        if action == "remove_shopping_list_item":
            if indexer is None:
                return {"success": False, "error": "Commander history indexer is not initialized."}
            iid = data.get("item_id") if data.get("item_id") is not None else data.get("id")
            rem_res = indexer.remove_shopping_list_item(iid)
            if not rem_res.get("success"):
                return rem_res
            return {**self._build_shopping_list_payload(gm), "removed_id": rem_res.get("removed_id")}

        if action == "clear_shopping_list":
            if indexer is None:
                return {"success": False, "error": "Commander history indexer is not initialized."}
            clr_res = indexer.clear_shopping_list()
            if not clr_res.get("success"):
                return clr_res
            return {**self._build_shopping_list_payload(gm), "cleared_count": clr_res.get("cleared_count", 0)}

        if action == "get_bgs_powerplay_state":
            return {"success": True, **self.bgs_powerplay.get_state_snapshot()}

        return None


def create_extension() -> EliteDangerousExtension:
    return EliteDangerousExtension()
