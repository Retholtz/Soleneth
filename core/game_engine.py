"""
core/game_engine.py - Autonomous Gaming Automation Engine & Immersion Orchestrator
Encapsulates game profile state, fast-path voice macro dispatch, telemetry integration,
vision-based navigation, tool declaration fencing, and strict in-character immersion directives.
"""

import asyncio
import os
import re
import threading
from dataclasses import dataclass
from typing import Optional, Dict, Any, List, Set, Tuple, Callable

from core.logger import get_logger
from core.game_manager import GameManager, GAMES_PROFILES_PATH
from tools.game_tools import register_game_tools

logger = get_logger("GameEngine")

GAME_DATA_SCRIPTS_START_MARKER = "<!-- GAME DATA SCRIPTS START -->"
GAME_DATA_SCRIPTS_END_MARKER = "<!-- GAME DATA SCRIPTS END -->"


@dataclass
class GameInterceptionResult:
    """Outcome of evaluating an incoming voice prompt against game automation rules."""
    handled: bool = False
    action_type: str = ""           # "mode_toggle" | "fast_path_macro" | ""
    user_message: str = ""          # Chat bubble text
    tts_message: Optional[str] = None  # Spoken voice text
    requires_context_reset: bool = False
    skip_llm: bool = False
    llm_prompt_context: str = ""
    details: Optional[Dict[str, Any]] = None


class GameEngine:
    """
    Subsystem engine orchestrating gaming profiles, telemetry, macros,
    and conversational immersion for Soleneth.
    """

    CORE_GAME_TOOL_NAMES: Set[str] = {
        "get_current_game_telemetry",
        "get_current_game_status",
        "trigger_game_action",
        "toggle_game_mode",
        "query_game_intel",
        "get_trade_profit_summary",
        "query_player_profile",
        "recall_game_memory",
        "record_copilot_observation",
        "update_game_scratchpad",
        "get_game_scratchpad",
        "search_copilot_log",
        "assist_game_navigation",
        "search_and_route_destination",
        "route_to_map_bookmark",
        "remember_game_poi",
        "pan_and_mark_map_location",
        "pan_game_map",
        "place_map_marker",
        "center_map_on_player",
        "spot_and_guide_map_landmark",
        "inspect_screen_context",
        "calibrate_hud_bars",
        "adjust_vr_hud",
        "lookup_soleneth_help",
        "click_game_ui_element",
        "complete_game_ui_task",
        "run_game_key_sequence",
        "save_game_macro",
        "list_game_macros",
        "delete_game_macro",
        "save_game_trigger",
        "list_game_triggers",
        "learn_stt_alias",
        "execute_game_data_script",
        "save_game_data_script",
        "run_game_data_script",
        "list_game_data_scripts",
        "copy_game_text_to_clipboard",
        "launch_game_companion_app",
        "launch_application",
        "navigate_browser",
        "move_window_to_monitor",
        "focus_window",
        "close_window",
        "get_steam_friends_activity",
        "trigger_instant_replay",
        "get_current_playing_media",
        "control_media_playback",
        "play_music",
        "watch_video",
        "get_hardware_telemetry",
    }

    VISUAL_MAP_NAV_TOOL_NAMES: Set[str] = {
        "pan_and_mark_map_location",
        "pan_game_map",
        "place_map_marker",
        "center_map_on_player",
        "spot_and_guide_map_landmark",
    }

    def __init__(
        self,
        engine=None,
        dispatcher=None,
        profiles_path: str = GAMES_PROFILES_PATH,
        on_notify: Optional[Callable[[str, Dict[str, Any]], None]] = None
    ):
        self.engine = engine
        self.dispatcher = dispatcher
        self.on_notify = on_notify
        self.manager = GameManager(profiles_path=profiles_path)
        self.manager.on_game_mode_changed = self._on_game_mode_changed
        if self.engine is not None:
            self.manager.vision_client = getattr(self.engine, "genai_client", None) or getattr(self.engine, "client", None)

        # Initialize 100% game-agnostic Event Triggers (When/If -> Then), Companion Chit-Chat & Additional Sounds engines
        from core.game_triggers import GameTriggerEngine, CompanionChitChatManager
        from core.game_extensions import load_all_active_extensions
        from core.game_additional_sounds import GameAdditionalSoundsManager
        self.trigger_engine = GameTriggerEngine(self.manager, engine=self.engine)
        self.chitchat_manager = CompanionChitChatManager(self.manager, engine=self.engine)
        self.additional_sounds_manager = GameAdditionalSoundsManager(
            self.manager,
            engine=self.engine,
            chitchat_manager=self.chitchat_manager,
        )
        self.ship_pet_manager = self.additional_sounds_manager
        self._trade_ledgers: Dict[str, Any] = {}
        self._trade_ledger_lock = threading.Lock()
        self.manager.get_trade_ledger = self.get_trade_ledger

        self.active_extensions = load_all_active_extensions()
        self._extension_tool_names: Set[str] = set()
        self._extension_tools_by_module: Dict[str, Set[str]] = {}
        self.manager.active_extensions = self.active_extensions
        for ext in self.active_extensions.values():
            try:
                ext.start(self.manager, engine=self.engine)
            except Exception as e:
                logger.debug("[GAME_ENGINE] Extension '%s' start error: %s", getattr(ext, "module_id", "?"), e)
        self.ambient_radio = getattr(self.active_extensions.get("elite_dangerous"), "ambient_radio", None)

        def _on_telemetry_event(game_id: str, event_type: str, raw_event: Dict[str, Any], state_snapshot: Dict[str, Any]):
            ev_for_chitchat = raw_event
            ev_low = str(event_type or "").strip().lower()
            if ev_low in ("marketbuy", "marketsell") and isinstance(raw_event, dict) and game_id:
                try:
                    ledger = self.get_trade_ledger(game_id)
                    st = state_snapshot if isinstance(state_snapshot, dict) else {}
                    comm = raw_event.get("Type_Localised") or raw_event.get("Type") or ""
                    cnt = raw_event.get("Count") or 0
                    stn = str(st.get("station") or raw_event.get("StationName") or "").strip()
                    sys_n = str(st.get("star_system") or raw_event.get("StarSystem") or "").strip()
                    ts_ev = str(raw_event.get("timestamp") or "").strip()
                    if ev_low == "marketbuy":
                        ledger.record_buy(
                            commodity=comm,
                            count=cnt,
                            unit_price=raw_event.get("BuyPrice") or 0,
                            total_cost=raw_event.get("TotalCost"),
                            station=stn,
                            system=sys_n,
                            timestamp=ts_ev,
                        )
                    else:
                        trade_sum = ledger.record_sell(
                            commodity=comm,
                            count=cnt,
                            unit_price=raw_event.get("SellPrice") or 0,
                            total_sale=raw_event.get("TotalSale"),
                            avg_price_paid=raw_event.get("AvgPricePaid"),
                            black_market=bool(raw_event.get("BlackMarket")),
                            illegal_goods=bool(raw_event.get("IllegalGoods")),
                            stolen_goods=bool(raw_event.get("StolenGoods")),
                            station=stn,
                            system=sys_n,
                            timestamp=ts_ev,
                        )
                        ev_for_chitchat = dict(raw_event)
                        ev_for_chitchat["_trade_summary"] = trade_sum
                except Exception as e:
                    logger.debug("[GAME_ENGINE] Trade ledger record error: %s", e)
            for ext in self.active_extensions.values():
                try:
                    ext.on_telemetry_event(game_id, event_type, raw_event, state_snapshot)
                except Exception as e:
                    logger.debug("[GAME_ENGINE] Extension '%s' telemetry hook error: %s", getattr(ext, "module_id", "?"), e)
            try:
                self.trigger_engine.handle_event(game_id, event_type, raw_event, state_snapshot)
            except Exception as e:
                logger.debug("[GAME_ENGINE] trigger_engine.handle_event error: %s", e)
            try:
                self.chitchat_manager.on_telemetry_event(game_id, event_type, ev_for_chitchat, state_snapshot)
            except Exception as e:
                logger.debug("[GAME_ENGINE] chitchat_manager.on_telemetry_event error: %s", e)
            try:
                if getattr(self, "ship_pet_manager", None) is not None:
                    self.ship_pet_manager.on_telemetry_event(game_id, event_type, raw_event, state_snapshot)
            except Exception as e:
                logger.debug("[GAME_ENGINE] ship_pet_manager.on_telemetry_event error: %s", e)

        self.manager.on_telemetry_event = _on_telemetry_event
        if self.manager.active_telemetry_adapter is not None:
            active_gid = self.manager.data.get("active_profile", "")
            self.manager.active_telemetry_adapter.on_event = (
                lambda ev_t, raw_e, st_s, _g=active_gid: _on_telemetry_event(_g, ev_t, raw_e, st_s)
            )

        if self.dispatcher:
            self.register_tools(self.dispatcher)

    # --- Backward-Compatibility Aliases ---

    @property
    def game_mgr(self) -> GameManager:
        """Alias for self.manager to support legacy callers."""
        return self.manager

    @property
    def data(self) -> Dict[str, Any]:
        """Provides direct access to underlying profiles data."""
        return self.manager.data

    # --- Subsystem Lifecycle ---

    def start(self, foreground_interval: float = 2.0):
        """Starts background watchers (foreground window poller, telemetry tailers)."""
        self.manager.start_foreground_watcher(interval=foreground_interval)
        self.manager._notify_mode_changed()
        logger.info("[GAME_ENGINE] Gaming subsystem initialized and watching foreground processes.")

    def get_trade_ledger(self, game_id: Optional[str] = None):
        """Returns the cached per-game TradeLedger instance."""
        gid = str(game_id or (self.manager.data or {}).get("active_profile") or "game").strip() or "game"
        with self._trade_ledger_lock:
            ledger = self._trade_ledgers.get(gid)
            if ledger is None:
                from core.trade_ledger import TradeLedger
                ledger = TradeLedger(gid)
                self._trade_ledgers[gid] = ledger
            return ledger

    def stop(self):
        """Cleanly tears down background threads and watchers."""
        try:
            for ext in getattr(self, "active_extensions", {}).values():
                try:
                    ext.stop()
                except Exception:
                    pass
            try:
                if getattr(self, "ship_pet_manager", None) is not None:
                    self.ship_pet_manager.stop()
            except Exception:
                pass
            if self.engine is not None and getattr(self.engine, "tts_manager", None) is not None:
                self.engine.tts_manager.stop()
            with getattr(self, "_trade_ledger_lock", threading.Lock()):
                for ledger in getattr(self, "_trade_ledgers", {}).values():
                    try:
                        ledger.close()
                    except Exception:
                        pass
                if hasattr(self, "_trade_ledgers"):
                    self._trade_ledgers.clear()
            self.manager.close()
            logger.info("[GAME_ENGINE] Gaming subsystem stopped cleanly.")
        except Exception as e:
            logger.warning(f"[GAME_ENGINE] Error during shutdown: {e}")

    # --- Mode & State Queries ---

    @property
    def game_mode_enabled(self) -> bool:
        return self.manager.game_mode_enabled

    def is_game_mode_active(self) -> bool:
        return self.manager.is_game_mode_active()

    def set_game_mode(self, enabled: bool, user_explicit: bool = False) -> dict:
        return self.manager.set_game_mode(enabled, user_explicit=user_explicit)

    # --- Voice Pipeline Interception ---

    def match_hud_tab_voice_command(
        self,
        raw_prompt: str,
        agent_name: str = "Soleneth",
    ) -> Optional[Dict[str, str]]:
        """
        Zero-latency matcher for per-game Floating HUD tabs (`chat` + module `hud_tabs`).
        Returns {"game_id", "tab", "label"} or None.
        """
        active_game = (self.manager.data or {}).get("active_profile") if getattr(self, "manager", None) else ""
        if not active_game or not self.is_game_mode_active():
            return None

        prof = self.manager.get_profile(active_game) if hasattr(self.manager, "get_profile") else None
        try:
            from core.game_modules import get_game_hud_panel
            info = get_game_hud_panel(active_game, profile=prof, include_html=False)
        except Exception:
            return None
        if not info.get("has_panel") or not info.get("hud_tabs"):
            return None

        raw = str(raw_prompt or "").strip().lower()
        if not raw:
            return None
        raw = re.sub(r"[.!?,;:]+$", "", raw).strip()
        ag = re.escape(str(agent_name or "Soleneth").strip().lower() or "soleneth")
        raw = re.sub(rf"^(?:hey\s+|ok\s+|okay\s+|hi\s+)?{ag}[\s,:-]+", "", raw).strip()
        raw = re.sub(r"^(?:please|can you|could you|would you)\s+", "", raw).strip()
        raw = re.sub(r"\s+", " ", raw)
        if not raw:
            return None

        labels_by_id: Dict[str, str] = {"chat": "Chat"}
        for t in info.get("hud_tabs") or []:
            if isinstance(t, dict) and t.get("id"):
                labels_by_id[t["id"]] = str(t.get("label") or t["id"].title())

        phrase_map: Dict[str, Tuple[str, str]] = {}
        voice_cmds = info.get("voice_commands") or {}
        for tid, phrases in voice_cmds.items():
            lbl = labels_by_id.get(tid, tid.replace("_", " ").title())
            for ph in (phrases or []):
                norm_ph = re.sub(r"\s+", " ", str(ph or "").strip().lower())
                if norm_ph:
                    phrase_map[norm_ph] = (tid, lbl)

        if phrase_map:
            alts = "|".join(
                re.sub(r"\\ ", r"\\s+", re.escape(p))
                for p in sorted(phrase_map.keys(), key=len, reverse=True)
            )
            m = re.match(
                rf"^(?:(?:open|show|switch(?:\s+to)?|change(?:\s+to)?|go\s+to|display|pull\s+up|focus|view)\s+)?"
                rf"(?:(?:the|my)\s+)?({alts})(?:\s+(?:tab|view|panel|screen))?$",
                raw,
                re.IGNORECASE,
            )
            if m:
                matched_ph = re.sub(r"\s+", " ", m.group(1).strip().lower())
                tid, lbl = phrase_map[matched_ph]
                return {"game_id": active_game, "tab": tid, "label": lbl}

        # Explicit "switch HUD to <tab_id_or_label>" form (prevents VR HUD preset collision)
        name_map: Dict[str, Tuple[str, str]] = {}
        for tid, lbl in labels_by_id.items():
            name_map[tid.replace("_", " ").lower()] = (tid, lbl)
            name_map[lbl.strip().lower()] = (tid, lbl)
        if name_map:
            name_alts = "|".join(
                re.sub(r"\\ ", r"\\s+", re.escape(k))
                for k in sorted(name_map.keys(), key=len, reverse=True)
            )
            m2 = re.match(
                rf"^(?:switch|change|set|open|show|go)\s+(?:(?:the|my)\s+)?(?:vr\s+)?(?:hud|overlay)\s+(?:to\s+)?({name_alts})(?:\s+(?:tab|view|panel|screen))?$",
                raw,
                re.IGNORECASE,
            )
            if m2:
                k_hit = re.sub(r"\s+", " ", m2.group(1).strip().lower())
                tid, lbl = name_map[k_hit]
                return {"game_id": active_game, "tab": tid, "label": lbl}

        return None

    def _has_active_plotter_route(self) -> bool:
        plotter = getattr(self.manager, "ed_plotter", None) if self.manager else None
        if plotter is None or not hasattr(plotter, "copy_next_hop"):
            return False
        try:
            hop = plotter.copy_next_hop()
            return bool(isinstance(hop, dict) and str(hop.get("system") or "").strip())
        except Exception:
            return False

    @staticmethod
    def _is_interrogative_or_conversational(text: str) -> bool:
        """Returns True when an utterance is a question or conversational remark rather than a direct command."""
        raw = str(text or "").strip()
        if not raw:
            return False
        if raw.endswith("?"):
            return True
        low = re.sub(r"\s+", " ", raw.lower()).strip()
        return bool(re.match(
            r"^(?:what|why|how|where|when|who|which|should|could|would|can\s+you\s+tell|do\s+i|does\s+|"
            r"is\s+my|is\s+the|are\s+we|are\s+there|tell\s+me|i\s+prefer|i\s+wonder|i\s+think|i\s+want\s+the)\b",
            low,
        ))

    def _has_exact_bound_action(self, game_id: str, clean_phrase: str) -> bool:
        """Returns True if `clean_phrase` exactly matches a configured bind, alias, or sequence for `game_id`."""
        target = re.sub(r"\s+", " ", str(clean_phrase or "").strip().lower()).strip(".,!?;:\"'")
        if not target or not game_id or not self.manager:
            return False
        prof = self.manager.get_profile(game_id)
        if not isinstance(prof, dict):
            return False

        def _bucket_has_exact(bucket: Any) -> bool:
            if not isinstance(bucket, dict):
                return False
            for k, entry in bucket.items():
                if str(k or "").strip().lower() == target:
                    return True
                if isinstance(entry, dict):
                    if str(entry.get("phrase") or "").strip().lower() == target:
                        return True
                    if str(entry.get("action_id") or "").strip().lower() == target:
                        return True
                    for al in (entry.get("aliases") or []):
                        if str(al or "").strip().lower() == target:
                            return True
            return False

        for bname in ("sequences", "actions", "keybinds", "third_party_keybinds"):
            if _bucket_has_exact(prof.get(bname)):
                return True
        try:
            from core.game_modules import get_module_for_game
            mod = get_module_for_game(game_id, profile=prof) or {}
            if isinstance(mod, dict) and _bucket_has_exact(mod.get("sequences")):
                return True
        except Exception:
            pass
        return False

    def _match_next_hop_voice_command(self, clean_voice_cmd: str) -> bool:
        """
        Matches short, explicit imperative 'Next Hop' commands (plus common local STT
        phonetic near-misses like 'next half' / 'next hub' when an active plotter route exists).
        Leaves bare 'next jump' untouched so bound route-target keybinds keep working.
        """
        cmd = str(clean_voice_cmd or "").strip()
        if not cmd or "," in cmd or len(cmd.split()) > 8:
            return False
        if self._is_interrogative_or_conversational(cmd):
            return False
        if re.match(
            r'^(?:please\s+)?(?:(?:plot(?:\s+(?:to|for))?|route(?:\s+(?:to|for))?|copy|set(?:\s+course(?:\s+(?:for|to))?)?|open\s+(?:the\s+)?(?:galaxy\s+)?map\s+(?:for|to))\s+)?'
            r'(?:the\s+|my\s+)?next\s+(?:hop|route\s+hop|waypoint|system(?:\s+(?:on|in)\s+(?:the\s+)?route)?|route\s+stop)(?:\s+(?:please|now))?[.!\s]*$',
            cmd,
            re.IGNORECASE,
        ) or re.match(
            r'^(?:please\s+)?(?:plot(?:\s+(?:to|for))?|route(?:\s+(?:to|for))?|copy|set\s+course\s+(?:for|to))\s+'
            r'(?:the\s+|my\s+)?next\s+jump(?:\s+(?:please|now))?[.!\s]*$',
            cmd,
            re.IGNORECASE,
        ):
            return True

        if not self._has_active_plotter_route():
            return False

        # Phonetic STT variants ('next half', 'next hub', 'next top', 'next op', 'next pop', 'next stop')
        # anchored strictly to short imperative route follow-ups when an active route is loaded.
        if re.match(
            r'^(?:please\s+)?(?:(?:plot(?:\s+(?:to|for))?|route(?:\s+(?:to|for))?|copy|set(?:\s+course(?:\s+(?:for|to))?)?|go\s+to|head\s+to|take\s+(?:us|me)\s+to|open\s+(?:the\s+)?(?:galaxy\s+)?map\s+(?:for|to))\s+)?'
            r'(?:the\s+|my\s+)?next\s+(?:hop|half|hub|top|op|pop|stop|waypoint|system(?:\s+(?:on|in)\s+(?:the\s+)?route)?|route\s+stop)(?:\s+(?:please|now))?[.!\s]*$',
            cmd,
            re.IGNORECASE,
        ):
            return True

        return False

    def _match_clear_route_voice_command(self, clean_voice_cmd: str) -> Tuple[bool, str]:
        """Matches direct voice commands to remove/clear an active or named plotter route."""
        cmd = str(clean_voice_cmd or "").strip()
        if not cmd:
            return False, ""
        m = re.match(
            r"^(?:please\s+)?(?:remove|clear|cancel|delete|drop|reset|wipe)\s+"
            r"(?:the\s+|my\s+|our\s+|current\s+|active\s+)?"
            r"(?:(all)\s+routes?|(?:(neutron|cargo|xeno|carrier|riches)\s+)?"
            r"(?:plotter\s+|superhighway\s+|trade\s+|exobiology\s+|spansh\s+)?route|plotter)"
            r"(?:\s+(?:please|now))?[.!?\s]*$",
            cmd,
            re.IGNORECASE,
        )
        if not m:
            return False, ""
        if m.group(1):
            return True, "all"
        if m.group(2):
            return True, m.group(2).lower()
        return True, ""

    def plot_next_route_hop(self, route_type: str = "", async_run: bool = True) -> Dict[str, Any]:
        """
        Syncs live telemetry into the active plotter, resolves the next uncompleted waypoint,
        and launches Galaxy Map routing via UniversalGameNavigator.search_and_route_destination().
        """
        if not self.manager or not getattr(self.manager, "ed_plotter", None):
            return {"ok": False, "success": False, "status": "error", "message": "Elite Plotter unavailable."}

        active_id = str(self.manager.data.get("active_profile") or "").strip()
        if active_id and hasattr(self.manager, "get_input_mode"):
            if self.manager.get_input_mode(active_id) == "spotter_only":
                return {
                    "ok": False,
                    "success": False,
                    "status": "blocked",
                    "message": "Blocked by Spotter-Only input safety mode.",
                }

        tel_adapter = (
            getattr(self.manager, "active_telemetry_adapter", None)
            or getattr(self.manager, "ed_watcher", None)
        )
        live_state: Dict[str, Any] = {}
        state_fn = (
            getattr(tel_adapter, "get_state", None)
            or getattr(tel_adapter, "get_live_state", None)
        ) if tel_adapter is not None else None
        if callable(state_fn):
            try:
                raw_state = state_fn() or {}
                if isinstance(raw_state, dict):
                    live_state = raw_state
                    if hasattr(self.manager.ed_plotter, "sync_telemetry_from_state"):
                        self.manager.ed_plotter.sync_telemetry_from_state(live_state)
            except Exception as exc:
                logger.debug(f"[PLOTTER] Telemetry sync before Next Hop failed: {exc}")

        hop_res = self.manager.ed_plotter.copy_next_hop(route_type or None)
        sys_name = str(hop_res.get("system") or "").strip() if isinstance(hop_res, dict) else ""
        if not sys_name:
            nav_route = live_state.get("user_nav_route") if isinstance(live_state, dict) else None
            if isinstance(nav_route, dict) and nav_route.get("active") and nav_route.get("next_hop"):
                next_in_game = str(nav_route["next_hop"]).strip()
                return {
                    "ok": False,
                    "success": False,
                    "status": "in_game_route_only",
                    "next_hop": next_in_game,
                    "message": f"No external plotter route loaded. Your in-game route is already plotted, next jump {next_in_game}.",
                }
            err_msg = (hop_res.get("error") if isinstance(hop_res, dict) else None) or "No active route loaded in the plotter."
            return {"ok": False, "success": False, "status": "no_route", "message": err_msg}

        from core.game_nav import GameNavigator, resolve_preferred_game_process, should_target_next_hop_instead_of_plot
        use_target_mode = should_target_next_hop_instead_of_plot(hop_res, live_state)
        action_mode = "target" if use_target_mode else "plot"

        prof = self.manager.get_profile(active_id) if active_id else None
        merged_map_controls: Dict[str, Any] = {}
        mod = None
        try:
            from core.game_modules import get_module_for_game
            mod = get_module_for_game(active_id, profile=prof) if active_id else None
            if isinstance(mod, dict) and isinstance(mod.get("map_controls"), dict):
                merged_map_controls.update(mod["map_controls"])
        except Exception:
            pass
        if isinstance(prof, dict) and isinstance(prof.get("map_controls"), dict):
            merged_map_controls.update(prof["map_controls"])

        client = (
            (getattr(self.engine, "genai_client", None) or getattr(self.engine, "client", None))
            if self.engine is not None
            else None
        ) or getattr(self.manager, "vision_client", None)
        model_endpoint = "gemini-3.8-flash"
        if self.engine is not None and hasattr(self.engine, "_get_tier2_game_model"):
            try:
                model_endpoint = self.engine._get_tier2_game_model() or model_endpoint
            except Exception:
                pass

        nav = GameNavigator(
            client=client,
            model_endpoint=model_endpoint,
            target_process=resolve_preferred_game_process(prof, mod, fallback="EliteDangerous64.exe"),
            map_controls=merged_map_controls or None,
            game_name=(prof or {}).get("display_name") or active_id or "Elite Dangerous",
            keybinds=(prof or {}).get("keybinds") or {},
            telemetry_adapter=tel_adapter,
        )

        def _do_plot() -> Dict[str, Any]:
            try:
                if use_target_mode:
                    res = nav.search_and_route_destination(destination_name=sys_name, route_action="target")
                else:
                    res = nav.search_and_route_destination(destination_name=sys_name)
                logger.info(
                    "[PLOTTER] Voice %s Next Hop '%s' -> %s",
                    "Target" if use_target_mode else "Plot",
                    sys_name,
                    res.get("status") if isinstance(res, dict) else res,
                )
                return res if isinstance(res, dict) else {"status": "executed"}
            except Exception as exc:
                logger.warning(
                    "[PLOTTER] Voice %s Next Hop '%s' failed: %s",
                    "Target" if use_target_mode else "Plot",
                    sys_name,
                    exc,
                )
                return {"status": "error", "message": str(exc)}

        if async_run:
            threading.Thread(target=_do_plot, daemon=True, name="VoicePlotNextHop").start()
            return {
                "ok": True,
                "success": True,
                "status": "executed",
                "system": sys_name,
                "route_action": action_mode,
                "ack": f"Targeting next hop to {sys_name}." if use_target_mode else f"Plotting next hop to {sys_name}.",
                "message": f"Targeting next hop to {sys_name}..." if use_target_mode else f"Plotting next hop to {sys_name}...",
            }

        plot_res = _do_plot()
        ok_flag = isinstance(plot_res, dict) and plot_res.get("status") in ("success", "verified_done", "routed")
        return {
            "ok": ok_flag,
            "success": ok_flag,
            "status": (plot_res.get("status") if isinstance(plot_res, dict) else "error") or "executed",
            "system": sys_name,
            "route_action": action_mode,
            "ack": f"Targeted next hop to {sys_name}." if use_target_mode else f"Plotted next hop to {sys_name}.",
            "message": (plot_res.get("message") if isinstance(plot_res, dict) else None)
            or (f"Targeting next hop to {sys_name}." if use_target_mode else f"Plotting next hop to {sys_name}."),
        }

    def clear_active_route(self, route_type: str = "") -> Dict[str, Any]:
        """Clears the active or named route in the game plotter and updates listeners."""
        if not self.manager or not getattr(self.manager, "ed_plotter", None):
            return {"ok": False, "success": False, "status": "error", "message": "Elite Plotter unavailable."}

        plotter = self.manager.ed_plotter
        rt = str(route_type or "").strip().lower()
        route_labels = {
            "neutron": "Neutron Superhighway",
            "cargo": "Cargo Vector",
            "xeno": "Xeno-Survey",
            "carrier": "Fleet Carrier",
            "riches": "Road to Riches",
        }

        if rt == "all":
            for k in ("neutron", "cargo", "xeno", "carrier", "riches"):
                plotter.clear_route(k)
            snap = plotter.get_snapshot()
            if callable(self.on_notify):
                try:
                    self.on_notify("ed_plotter_update", {"success": True, **snap})
                except Exception:
                    pass
            return {
                "ok": True,
                "success": True,
                "status": "cleared",
                "cleared": "all",
                "ack": "Removed all plotted routes.",
                "message": "Removed all plotted routes.",
                **snap,
            }

        snap_before = plotter.get_snapshot() if hasattr(plotter, "get_snapshot") else {}
        target_rt = rt or str(snap_before.get("active_route_type") or "").strip().lower()
        routes_map = snap_before.get("routes") if isinstance(snap_before.get("routes"), dict) else {}
        target_route = routes_map.get(target_rt) if target_rt else None
        if not target_rt or not (isinstance(target_route, dict) and target_route.get("hops")):
            return {
                "ok": False,
                "success": False,
                "status": "no_route",
                "message": "No active route is currently loaded in the plotter.",
            }

        res = plotter.clear_route(target_rt)
        label = route_labels.get(target_rt, target_rt.title())
        if callable(self.on_notify):
            try:
                self.on_notify("ed_plotter_update", res)
            except Exception:
                pass
        return {
            "ok": bool(res.get("success", True)),
            "success": bool(res.get("success", True)),
            "status": "cleared",
            "cleared": target_rt,
            "ack": f"Removed the {label} route.",
            "message": f"Removed the {label} route.",
            **(res if isinstance(res, dict) else {}),
        }

    @staticmethod
    def _parse_spoken_number(raw: str) -> Optional[int]:
        """Parses digits or common spoken English numbers (e.g. 'fifteen', 'twenty five') into an int."""
        s = re.sub(r"[-]+", " ", str(raw or "").strip().lower())
        if not s:
            return None
        if s.isdigit():
            return int(s)
        ones = {
            "a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
            "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10, "eleven": 11,
            "twelve": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15, "sixteen": 16,
            "seventeen": 17, "eighteen": 18, "nineteen": 19,
        }
        tens = {
            "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50,
            "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90,
        }
        if s == "hundred":
            return 100
        parts = s.split()
        if len(parts) == 1:
            if parts[0] in ones:
                return ones[parts[0]]
            if parts[0] in tens:
                return tens[parts[0]]
        elif len(parts) == 2 and parts[0] in tens and parts[1] in ones:
            return tens[parts[0]] + ones[parts[1]]
        elif len(parts) == 2 and parts[0] == "one" and parts[1] == "hundred":
            return 100
        return None

    def intercept_voice_turn(self, raw_prompt: str, agent_name: str = "Soleneth") -> GameInterceptionResult:
        """
        Inspects incoming speech prior to LLM submission.
        1. Checks for voice commands toggling Game Mode.
        2. Evaluates fast-path DirectInput voice macros.
        """
        lower_prompt = (raw_prompt or "").strip().lower()
        clean_voice_cmd = re.sub(r'^[,\.\s]+|[,\.\s]+$', '', lower_prompt).strip()
        if clean_voice_cmd.startswith(agent_name.lower()):
            clean_voice_cmd = clean_voice_cmd[len(agent_name):].strip().lstrip(",. ")

        # --- Fast-Path: Universal Media Controls ---
        # 1. Track Info Query
        if re.search(r'\b(what(\'s|\s+is)\s+(playing|this\s+song|this\s+track)|what\s+song(\s+is\s+this)?|current\s+song)\b', clean_voice_cmd):
            return GameInterceptionResult(
                handled=True,
                action_type="media_query",
                user_message="🎵 Querying current track info...",
                tts_message=None,
                requires_context_reset=False,
                skip_llm=True
            )

        # 2. Pause (anchor standalone 'pause' so sentences like 'pause the game' are not hijacked)
        if (
            re.search(r'\b(pause\s+(the\s+)?(music|track|song|video|media|playback))\b', clean_voice_cmd)
            or re.fullmatch(r'(?:please\s+)?pause(?:\s+please)?', clean_voice_cmd)
        ):
            return GameInterceptionResult(
                handled=True,
                action_type="media_pause",
                user_message="⏸️ [Media] Paused playback.",
                tts_message="Paused.",
                requires_context_reset=False,
                skip_llm=True
            )

        # 2b. Stop / Close Music or Video (hides dynamic [Music]/[Video] HUD tab)
        if re.search(
            r'\b(close\s+and\s+stop|stop\s+and\s+close|stop|close|turn\s+off|shut\s+off)\s+(the\s+)?(music|song|track|video|media|playback|player)\b',
            clean_voice_cmd
        ):
            return GameInterceptionResult(
                handled=True,
                action_type="media_stop",
                user_message="⏹️ [Media] Stopped and closed.",
                tts_message="Stopped.",
                requires_context_reset=False,
                skip_llm=True
            )

        # 2c. Like / Thumbs-Up current track (in-app player)
        if (
            re.search(r'\b(like|thumbs\s+up)\s+(this|the)\s+(song|track|music|video)\b', clean_voice_cmd)
            or re.fullmatch(r'(?:please\s+)?thumbs\s+up(?:\s+please)?', clean_voice_cmd)
        ):
            return GameInterceptionResult(
                handled=True,
                action_type="media_like",
                user_message="👍 [Media] Liked track.",
                tts_message="Liked.",
                requires_context_reset=False,
                skip_llm=True
            )

        # 2d. Show / Hide Video PiP, Media Hub, or Full Media Mode
        if re.search(r'\b(open|show|go\s+to)\s+(the\s+)?media\s+hub\b', clean_voice_cmd):
            return GameInterceptionResult(
                handled=True,
                action_type="media_show_hub",
                user_message="🏠 [Media] Opening Media Hub.",
                tts_message="Opening media hub.",
                requires_context_reset=False,
                skip_llm=True
            )

        if re.search(
            r'\b((hide|close|minimize)\s+(the\s+)?(pip|picture\s+in\s+picture)|hide\s+(the\s+)?video|(exit|leave)\s+(the\s+)?media(\s+mode)?)\b',
            clean_voice_cmd
        ):
            return GameInterceptionResult(
                handled=True,
                action_type="media_pip_hide",
                user_message="📺 [Media] Video hidden.",
                tts_message="Video hidden.",
                requires_context_reset=False,
                skip_llm=True
            )

        if re.search(
            r'\b((exit|leave)\s+(the\s+)?(pip|picture\s+in\s+picture)(\s+mode)?|full\s+media(\s+mode)?|media\s+mode|expand\s+(the\s+)?(video|pip|picture\s+in\s+picture)|large\s+media)\b',
            clean_voice_cmd
        ):
            return GameInterceptionResult(
                handled=True,
                action_type="media_full",
                user_message="📺 [Media] Opening Full Media Mode.",
                tts_message="Opening media mode.",
                requires_context_reset=False,
                skip_llm=True
            )

        if re.search(
            r'\b((show|open|enter|pop\s+out|switch\s+to|go\s+to)\s+(the\s+)?(pip|picture\s+in\s+picture)(\s+mode)?|(show|open|pop\s+out)\s+(the\s+)?video|pip\s+mode)\b',
            clean_voice_cmd
        ):
            return GameInterceptionResult(
                handled=True,
                action_type="media_pip_show",
                user_message="📺 [Media] Showing video PiP.",
                tts_message="Showing video.",
                requires_context_reset=False,
                skip_llm=True
            )

        # 2e. Universal Seek / Restart (works for music, videos, walkthroughs, TV, podcasts)
        _num_pat = r'(?:\d+|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|fourteen|fifteen|sixteen|seventeen|eighteen|nineteen|twenty(?:\s+five)?|thirty(?:\s+five)?|forty(?:\s+five)?|fifty|sixty|seventy|eighty|ninety|a|an)'
        m_back = re.search(
            rf'\b(rewind|skip\s+back|go\s+back|jump\s+back)(?:\s+(?:the\s+)?(?:video|song|track|music|media|show|movie|episode|clip))?(?:\s+({_num_pat})\s*(seconds?|secs?|minutes?|mins?))?\b',
            clean_voice_cmd,
        )
        if m_back and (m_back.group(1) == "rewind" or m_back.group(2) is not None or re.search(r'\b(video|song|track|music|media|show|movie|episode|clip)\b', clean_voice_cmd)):
            raw_amt = m_back.group(2)
            unit = m_back.group(3) or "seconds"
            amt = self._parse_spoken_number(raw_amt) if raw_amt else 15
            secs = max(1, min(300, (amt or 15) * (60 if unit.startswith("min") else 1)))
            return GameInterceptionResult(
                handled=True,
                action_type=f"media_seek_back:{secs}",
                user_message=f"⏪ [Media] Rewound {secs}s.",
                tts_message=f"Rewound {secs} seconds.",
                requires_context_reset=False,
                skip_llm=True
            )

        m_fwd = re.search(
            rf'\b(fast\s+forward|skip\s+forward|skip\s+ahead|jump\s+ahead|jump\s+forward)(?:\s+(?:the\s+)?(?:video|song|track|music|media|show|movie|episode|clip))?(?:\s+({_num_pat})\s*(seconds?|secs?|minutes?|mins?))?\b',
            clean_voice_cmd,
        )
        if m_fwd:
            raw_amt = m_fwd.group(2)
            unit = m_fwd.group(3) or "seconds"
            amt = self._parse_spoken_number(raw_amt) if raw_amt else 15
            secs = max(1, min(300, (amt or 15) * (60 if unit.startswith("min") else 1)))
            return GameInterceptionResult(
                handled=True,
                action_type=f"media_seek_forward:{secs}",
                user_message=f"⏩ [Media] Skipped ahead {secs}s.",
                tts_message=f"Skipped ahead {secs} seconds.",
                requires_context_reset=False,
                skip_llm=True
            )

        if (
            re.search(r'\b(restart|start\s+over)\s+(the\s+)?(video|song|track|music|media|episode|show|movie|clip)\b', clean_voice_cmd)
            or re.search(r'\bstart\s+(the\s+)?(video|song|track|music|media|episode|show|movie|clip)\s+over\b', clean_voice_cmd)
        ):
            return GameInterceptionResult(
                handled=True,
                action_type="media_restart",
                user_message="↩️ [Media] Restarted playback.",
                tts_message="Restarted.",
                requires_context_reset=False,
                skip_llm=True
            )

        # 2f. Universal Media Mute / Unmute / Volume (requires media noun so mic mute is never hijacked)
        if re.search(r'\bunmute\s+(the\s+)?(music|song|track|video|media|player|stream|show|movie)\b', clean_voice_cmd):
            return GameInterceptionResult(
                handled=True,
                action_type="media_unmute",
                user_message="🔊 [Media] Unmuted.",
                tts_message="Media unmuted.",
                requires_context_reset=False,
                skip_llm=True
            )

        if re.search(r'\b(mute|silence)\s+(the\s+)?(music|song|track|video|media|player|stream|show|movie)\b', clean_voice_cmd):
            return GameInterceptionResult(
                handled=True,
                action_type="media_mute",
                user_message="🔇 [Media] Muted.",
                tts_message="Media muted.",
                requires_context_reset=False,
                skip_llm=True
            )

        m_vol_set = re.search(
            rf'\b(?:set\s+(?:the\s+)?(?:music|video|media|player)\s+volume\s+to|(?:music|video|media|player)\s+volume(?:\s+to)?)\s+({_num_pat})(?:\s*(?:%|percent))?\b',
            clean_voice_cmd,
        )
        if m_vol_set:
            vol_val = self._parse_spoken_number(m_vol_set.group(1))
            if vol_val is not None:
                vol = max(0, min(100, vol_val))
                return GameInterceptionResult(
                    handled=True,
                    action_type=f"media_set_volume:{vol}",
                    user_message=f"🔊 [Media] Volume set to {vol}%.",
                    tts_message=f"Media volume {vol} percent.",
                    requires_context_reset=False,
                    skip_llm=True
                )

        if (
            re.search(r'\b(turn\s+up|raise|increase|boost)\s+(the\s+)?(music|video|media|player)\s+volume\b', clean_voice_cmd)
            or re.search(r'\b(music|video|media|player)\s+(volume\s+up|louder)\b', clean_voice_cmd)
        ):
            return GameInterceptionResult(
                handled=True,
                action_type="media_volume_up:15",
                user_message="🔊 [Media] Volume up.",
                tts_message="Media volume up.",
                requires_context_reset=False,
                skip_llm=True
            )

        if (
            re.search(r'\b(turn\s+down|lower|decrease|reduce)\s+(the\s+)?(music|video|media|player)\s+volume\b', clean_voice_cmd)
            or re.search(r'\b(music|video|media|player)\s+(volume\s+down|quieter|softer)\b', clean_voice_cmd)
        ):
            return GameInterceptionResult(
                handled=True,
                action_type="media_volume_down:15",
                user_message="🔉 [Media] Volume down.",
                tts_message="Media volume down.",
                requires_context_reset=False,
                skip_llm=True
            )

        # 3. Resume / Play
        if re.search(r'\b(resume\s+(the\s+)?(music|track|song|video|media|playback)|play\s+(music|video)|unpause)\b', clean_voice_cmd):
            return GameInterceptionResult(
                handled=True,
                action_type="media_play",
                user_message="▶️ [Media] Resumed playback.",
                tts_message="Playing.",
                requires_context_reset=False,
                skip_llm=True
            )

        # 4. Next / Skip (anchor standalone 'skip' so sentences like "let's skip this quest" are not hijacked)
        if (
            re.search(r'\b(next\s+(song|track|video|episode)|skip\s+(this\s+)?(song|track|video|episode))\b', clean_voice_cmd)
            or re.fullmatch(r'(?:please\s+)?skip(?:\s+please)?', clean_voice_cmd)
        ):
            return GameInterceptionResult(
                handled=True,
                action_type="media_next",
                user_message="⏭️ [Media] Skipped track.",
                tts_message="Next track.",
                requires_context_reset=False,
                skip_llm=True
            )

        # 5. Previous
        if re.search(r'\b(previous\s+(song|track|video|episode)|prev\s+(song|track|video|episode)|go\s+back\s+a\s+(track|song|video|episode))\b', clean_voice_cmd):
            return GameInterceptionResult(
                handled=True,
                action_type="media_previous",
                user_message="⏮️ [Media] Previous track.",
                tts_message="Previous track.",
                requires_context_reset=False,
                skip_llm=True
            )

        # --- Fast-Path: Hardware Thermals & Framerate ---
        if re.search(
            r'\b('
            r'(how(\'s|\s+is|\s+are)|what(\'s|\s+is|\s+are))\s+(a\s+|an\s+|the\s+|my\s+|our\s+)?(temps?|thermals?|fps|framerate|frames?(\s+per\s+second)?|hardware|gpu|cpu)'
            r'|(the\s+)?(cpu|gpu|hardware|system)\s+(thermals?|temps?|temperatures?|sitting at|status|performance|load)'
            r'|check\s+(the\s+)?(fps|framerate|temps?|thermals?|hardware|gpu|cpu)'
            r'|hardware\s+status|fps\s+status'
            r')\b',
            clean_voice_cmd
        ):
            return GameInterceptionResult(
                handled=True,
                action_type="hardware_telemetry",
                user_message="⚡ Querying hardware thermals and performance...",
                tts_message=None,
                requires_context_reset=False,
                skip_llm=True
            )

        # --- Fast-Path: Instant Replay Capture ("Soleneth, clip that") ---
        if (
            not self._is_interrogative_or_conversational(clean_voice_cmd)
            and re.match(
                r'^(?:please\s+)?(?:clip\s+(?:that|this)|save\s+(?:a\s+|the\s+|that\s+)?(?:clip|replay)|capture\s+(?:a\s+|the\s+)?(?:clip|replay)|instant\s+replay|record\s+(?:a\s+|the\s+)?(?:clip|replay))(?:\s+(?:please|now))?[.!\s]*$',
                clean_voice_cmd,
                re.IGNORECASE,
            )
        ):
            return GameInterceptionResult(
                handled=True,
                action_type="replay_capture",
                user_message="🎬 [Replay Capture] Triggering instant replay buffer...",
                tts_message="Captured.",
                requires_context_reset=False,
                skip_llm=True
            )

        # --- Fast-Path: Cryptographic Dice Rolls ("Soleneth, roll a d20 plus 5") ---
        dice_match = re.search(r'\broll\s+(?:a\s+|an\s+)?(\d*d\d+(?:\s*(?:[\+\-]|plus|minus)\s*\d+)?)\b', clean_voice_cmd)
        if dice_match:
            raw_formula = dice_match.group(1)
            formula = re.sub(r'\bplus\b', '+', raw_formula)
            formula = re.sub(r'\bminus\b', '-', formula).replace(" ", "")
            adv_mode = "advantage" if "advantage" in clean_voice_cmd else ("disadvantage" if "disadvantage" in clean_voice_cmd else "normal")
            return GameInterceptionResult(
                handled=True,
                action_type="ttrpg_roll_dice",
                user_message=f"🎲 Rolling {formula} ({adv_mode})...",
                tts_message=None,
                requires_context_reset=False,
                skip_llm=True,
                details={"formula": formula, "roll_type": adv_mode}
            )

        # --- Fast-Path: Initiative Turn Advancement ("Next turn" / "Advance initiative") ---
        # Gate ambiguous "next turn" / "who's up next" on active TTRPG combat when ttrpg_service is attached
        explicit_init_cmd = bool(re.search(r'\badvance\s+(initiative|combat)\b', clean_voice_cmd))
        turn_advance_cmd = explicit_init_cmd or bool(re.search(r'\b(next\s+turn|who(\'s|\s+is)\s+up\s+next)\b', clean_voice_cmd))
        if turn_advance_cmd:
            ttrpg_svc = getattr(self.engine, "ttrpg_service", None) if self.engine is not None else None
            combat_active = True
            if ttrpg_svc is not None:
                active_state = getattr(ttrpg_svc, "active_state", None)
                if active_state is None and hasattr(ttrpg_svc, "get_active_state"):
                    try:
                        active_state = ttrpg_svc.get_active_state()
                    except Exception:
                        active_state = None
                active_state = active_state or {}
                combat_active = bool(
                    (active_state.get("combat") or {}).get("active", False)
                    or active_state.get("initiative_order")
                )
            if explicit_init_cmd or combat_active:
                return GameInterceptionResult(
                    handled=True,
                    action_type="ttrpg_advance_turn",
                    user_message="⚔️ Advancing initiative turn...",
                    tts_message=None,
                    requires_context_reset=False,
                    skip_llm=True
                )

        # 0b. Instant $0.00 Verbal Action-Confirmation Level Switch ("silent/succinct/verbose confirmations")
        if self.manager and hasattr(self.manager, "set_confirmation_level"):
            clean_conf = re.sub(r"[^\w\s]", "", clean_voice_cmd).strip()
            if clean_conf.startswith(agent_name.lower() + " "):
                clean_conf = clean_conf[len(agent_name) + 1:].strip()
            conf_match = re.match(
                r"^(?:set\s+|switch\s+to\s+|turn\s+on\s+|enable\s+|use\s+)?(?:confirmations?\s+(?:to\s+)?|action\s+confirmations?\s+(?:to\s+)?)?"
                r"(silent|quiet|mute|muted|succinct|brief|short|terse|verbose|full|normal|detailed)"
                r"(?:\s+(?:action\s+)?confirmations?|\s+mode)?$",
                clean_conf,
            )
            if conf_match and ("confirmation" in clean_conf or any(clean_conf.startswith(p) for p in ("set ", "switch to ", "enable ", "turn on "))):
                raw_lvl = conf_match.group(1)
                if raw_lvl in ("silent", "quiet", "mute", "muted"):
                    new_lvl = "silent"
                elif raw_lvl in ("succinct", "brief", "short", "terse"):
                    new_lvl = "succinct"
                else:
                    new_lvl = "verbose"
                active_gid = self.manager.data.get("active_profile", "")
                self.manager.set_confirmation_level(active_gid, new_lvl)
                if callable(self.on_notify):
                    try:
                        self.on_notify("confirmation_level_changed", {"game_id": active_gid, "level": new_lvl})
                    except Exception:
                        pass
                label = new_lvl.title()
                return GameInterceptionResult(
                    handled=True,
                    action_type="confirmation_level_toggle",
                    user_message=f"🎛️ Action Confirmations set to: {label}",
                    tts_message=f"{label} confirmations.",
                    requires_context_reset=False,
                    skip_llm=True,
                    details={"level": new_lvl},
                )

        # 1. Mode Toggle: Disable Game Mode (imperative commands only; ignore questions like "Should I disable game mode?")
        if (
            not self._is_interrogative_or_conversational(clean_voice_cmd)
            and not re.search(r'\b(why\s+did\s+(you|it|we)|re-?enable)\b', clean_voice_cmd)
            and (
                re.match(
                    r'^(?:please\s+)?(?:disable|exit|turn\s+off|leave|deactivate|stop)\s+game\s+mode(?:\s+(?:please|now))?[.!\s]*$',
                    clean_voice_cmd,
                    re.IGNORECASE,
                )
                or re.match(
                    r'^(?:please\s+)?game\s+mode\s+(?:off|disable)(?:\s+(?:please|now))?[.!\s]*$',
                    clean_voice_cmd,
                    re.IGNORECASE,
                )
            )
        ):
            self.set_game_mode(False, user_explicit=True)
            active_id = self.manager.data.get("active_profile", "")
            prof = self.manager.get_profile(active_id) if active_id else None
            game_title = prof.get("display_name", active_id) if prof else "game"
            msg = f"Switched to open conversation. {game_title} macros remain standing by." if active_id else "Switched to open conversation."
            return GameInterceptionResult(
                handled=True,
                action_type="mode_toggle",
                user_message=msg,
                tts_message=msg,
                requires_context_reset=True,
                skip_llm=True
            )

        # 2. Mode Toggle: Enable Game Mode
        if (
            not self._is_interrogative_or_conversational(clean_voice_cmd)
            and (
                re.match(
                    r'^(?:please\s+)?(?:enable|enter|turn\s+on|activate|start)\s+game\s+mode(?:\s+(?:please|now))?[.!\s]*$',
                    clean_voice_cmd,
                    re.IGNORECASE,
                )
                or re.match(
                    r'^(?:please\s+)?game\s+mode\s+(?:on|enable)(?:\s+(?:please|now))?[.!\s]*$',
                    clean_voice_cmd,
                    re.IGNORECASE,
                )
            )
        ):
            self.set_game_mode(True, user_explicit=True)
            active_id = self.manager.data.get("active_profile", "")
            prof = self.manager.get_profile(active_id) if active_id else None
            game_title = prof.get("display_name", active_id) if prof else "Game"
            msg = f"Game Mode active. Focused on {game_title}." if active_id else "Game Mode active."
            return GameInterceptionResult(
                handled=True,
                action_type="mode_toggle",
                user_message=msg,
                tts_message=msg,
                requires_context_reset=True,
                skip_llm=True
            )

        # 3. Guidance Level Voice Setting Command (require explicit command verb)
        guidance_match = (
            None
            if self._is_interrogative_or_conversational(clean_voice_cmd)
            else re.match(
                r'^(?:please\s+)?(?:set|switch|change|use)\s+(?:the\s+)?guidance(?:\s+level)?\s+(?:to\s+)?(companion|tactical|walkthrough)(?:\s+(?:please|now))?[.!\s]*$',
                clean_voice_cmd,
                re.IGNORECASE,
            )
        )
        if guidance_match:
            new_level = guidance_match.group(1).lower().strip()
            active_id = self.manager.data.get("active_profile", "")
            if active_id:
                self.manager.set_guidance_level(active_id, new_level)
                prof = self.manager.get_profile(active_id) or {}
                game_title = prof.get("display_name", active_id)
                level_display = new_level.capitalize()
                msg = f"Guidance level set to {level_display} for {game_title}."
                return GameInterceptionResult(
                    handled=True,
                    action_type="guidance_level_change",
                    user_message=msg,
                    tts_message=msg,
                    requires_context_reset=True,
                    skip_llm=True,
                    details={"game_id": active_id, "guidance_level": new_level}
                )

        # 4. Map Navigation Mode Voice Setting Command (require explicit command verb)
        nav_match = (
            None
            if self._is_interrogative_or_conversational(clean_voice_cmd)
            else re.match(
                r'^(?:please\s+)?(?:set|switch|change|use)\s+(?:the\s+)?(?:map\s+)?navigation(?:\s+mode)?\s+(?:to\s+)?'
                r'(controller|gamepad|spotter|co[-_ ]?pilot(?:\s*spotter)?|search\s*bar|mouse(?:\s*(?:and|&)?\s*keyboard)?)(?:\s+(?:please|now))?[.!\s]*$',
                clean_voice_cmd,
                re.IGNORECASE,
            )
        )
        if nav_match:
            raw_mode = nav_match.group(1).lower().strip()
            if "spotter" in raw_mode or "pilot" in raw_mode:
                canonical_mode = "co_pilot_spotter"
                display_mode = "Co-Pilot Guided Spotter (Voice & Vision)"
            elif "search" in raw_mode:
                canonical_mode = "search_bar"
                display_mode = "Search Bar & Binds"
            elif "mouse" in raw_mode:
                canonical_mode = "mouse_keyboard"
                display_mode = "Mouse & Keyboard"
            else:
                canonical_mode = "controller"
                display_mode = "Virtual Controller (ViGEmBus)"

            active_id = self.manager.data.get("active_profile", "")
            if active_id:
                self.manager.set_navigation_mode(active_id, canonical_mode)
                prof = self.manager.get_profile(active_id) or {}
                game_title = prof.get("display_name", active_id)
                msg = f"Map navigation mode set to {display_mode} for {game_title}."
                return GameInterceptionResult(
                    handled=True,
                    action_type="navigation_mode_change",
                    user_message=msg,
                    tts_message=msg,
                    requires_context_reset=True,
                    skip_llm=True,
                    details={"game_id": active_id, "navigation_mode": canonical_mode}
                )

        # 4.2. Fast-Path: Voice Mute / Resume Crew Chit-Chat ("Kill Chit Chat", "Enough Chatter", "Resume Chit Chat")
        chitchat_off_match = bool(
            re.search(
                r'\b(?:kill|stop|mute|silence|disable|turn\s+off|shut\s+off|cut|quiet|pause|halt|hold|end)\s+'
                r'(?:the\s+|all\s+)?(?:crew\s+)?(?:chit[\s-]?chat|chatter|banter)\b',
                clean_voice_cmd,
            )
            or re.search(
                r'\b(?:enough\s+(?:chit[\s-]?chat|chatter|banter)|quiet\s+on\s+(?:the\s+)?bridge|silence\s+(?:the\s+)?crew|(?:chit[\s-]?chat|chatter)\s+off)\b',
                clean_voice_cmd,
            )
        )
        chitchat_on_match = (not chitchat_off_match) and bool(
            re.search(
                r'\b(?:resume|enable|start|unmute|restore|turn\s+(?:back\s+)?on)\s+'
                r'(?:the\s+|all\s+)?(?:crew\s+)?(?:chit[\s-]?chat|chatter|banter)\b',
                clean_voice_cmd,
            )
            or re.search(
                r'\b(?:(?:chit[\s-]?chat|chatter|banter)\s+(?:back\s+)?on|crew\s+(?:can|may)\s+talk|at\s+ease\s+crew)\b',
                clean_voice_cmd,
            )
        )
        if chitchat_off_match or chitchat_on_match:
            active_id = self.manager.data.get("active_profile", "")
            if active_id and hasattr(self.manager, "set_chitchat_paused"):
                paused = bool(chitchat_off_match)
                cc_res = self.manager.set_chitchat_paused(active_id, paused=paused)
                if cc_res.get("success"):
                    if paused and getattr(self, "chitchat_manager", None) is not None:
                        try:
                            with self.chitchat_manager._lock:
                                self.chitchat_manager._deferred_proactive = None
                        except Exception:
                            pass
                    if self.engine is not None and callable(getattr(self.engine, "notify", None)):
                        try:
                            self.engine.notify("chitchat_settings_updated", cc_res)
                        except Exception:
                            pass
                    if paused:
                        u_msg = "🔇 Crew Chit-Chat muted."
                        t_msg = "Copy that, quiet on the bridge."
                    else:
                        freq_lbl = str(cc_res.get("frequency") or "occasional")
                        u_msg = f"💬 Crew Chit-Chat resumed ({freq_lbl})."
                        t_msg = "Chit-chat resumed, Commander."
                    return GameInterceptionResult(
                        handled=True,
                        action_type="chitchat_toggle",
                        user_message=u_msg,
                        tts_message=t_msg,
                        requires_context_reset=False,
                        skip_llm=True,
                        details=cc_res,
                    )

        # 4.25. Fast-Path: Voice Toggles for Module Callouts, Ambient Radio, and Chit-Chat Sub-Settings
        active_chatter_id = self.manager.data.get("active_profile", "")
        if active_chatter_id and hasattr(self.manager, "get_profile"):
            chatter_res = self._match_chatter_setting_voice_toggle(active_chatter_id, clean_voice_cmd)
            if chatter_res is not None:
                return chatter_res
            autodock_res = self._match_autodock_zero_throttle_voice_toggle(active_chatter_id, clean_voice_cmd)
            if autodock_res is not None:
                return autodock_res

        # 4.35. Agnostic Floating HUD Tab Switcher (runs BEFORE panel_tab_aliases & VR HUD presets)
        hud_match = self.match_hud_tab_voice_command(clean_voice_cmd, agent_name=agent_name)
        if hud_match:
            payload = {"game_id": hud_match["game_id"], "tab": hud_match["tab"]}
            if self.engine is not None and callable(getattr(self.engine, "notify", None)):
                try:
                    self.engine.notify("hud_switch_tab", payload)
                except Exception:
                    pass
            return GameInterceptionResult(
                handled=True,
                action_type="hud_switch_tab",
                user_message=f"🪟 HUD switched to {hud_match['label']}.",
                tts_message=f"HUD switched to {hud_match['label']}.",
                requires_context_reset=False,
                skip_llm=True,
                details=payload,
            )

        # 4.4. Game-Agnostic Custom Panel Tab Switcher ("System Panel", "Ship Panel", "Engineering Panel", etc.)
        active_game_for_tab = self.manager.data.get("active_profile")
        if active_game_for_tab and self.is_game_mode_active():
            alias_map = {
                "bridge": ("bridge", "Bridge"),
                "controls": ("controls", "Controls"),
                "ship": ("ship", "Ship"),
                "loadout": ("ship", "Ship Loadout"),
                "cargo": ("cargo", "Cargo"),
                "inventory": ("cargo", "Cargo / Inventory"),
                "system": ("system", "System"),
                "nav": ("system", "System / Nav"),
                "navigation": ("system", "System / Nav"),
                "route": ("route", "Route Plotter"),
                "plotter": ("route", "Route Plotter"),
                "engineering": ("engineering", "Engineering"),
                "materials": ("materials", "Materials"),
                "construction": ("construction", "Construction"),
                "projects": ("construction", "Construction Projects"),
                "shopping": ("shopping", "Shopping List"),
                "wishlist": ("shopping", "Shopping List"),
                "shopping list": ("shopping", "Shopping List"),
                "cart": ("shopping", "Shopping List"),
            }
            try:
                from core.game_modules import get_module_for_game
                mod = get_module_for_game(
                    active_game_for_tab,
                    profile=self.manager.get_profile(active_game_for_tab),
                )
                extra_aliases = mod.get("panel_tab_aliases") if isinstance(mod, dict) else None
                if isinstance(extra_aliases, dict):
                    for k, v in extra_aliases.items():
                        k_norm = re.sub(r'\s+', ' ', str(k or '').strip().lower())
                        if not k_norm:
                            continue
                        if isinstance(v, (list, tuple)) and len(v) >= 2:
                            alias_map[k_norm] = (str(v[0]).strip(), str(v[1]).strip())
                        elif isinstance(v, str) and v.strip():
                            alias_map[k_norm] = (v.strip(), v.strip().title())
            except Exception:
                pass
            alias_alts = "|".join(
                re.sub(r'\\ ', r'\\s+', re.escape(k))
                for k in sorted(alias_map.keys(), key=len, reverse=True)
            )
            tab_match = re.match(
                rf'^(?:(?:open|show|switch(?:\s+to)?|go\s+to|display|pull\s+up|focus|view)\s+)?'
                rf'(?:(?:the|my)\s+)?'
                rf'({alias_alts})'
                rf'\s+(?:panel|tab|screen)[.!?\s]*$',
                clean_voice_cmd,
                re.IGNORECASE,
            )
            if tab_match:
                raw_alias = re.sub(r'\s+', ' ', tab_match.group(1).strip().lower())
                cmd_low = clean_voice_cmd.strip().lower()
                is_explicit_ui_tab = (
                    cmd_low.endswith(" tab")
                    or cmd_low.endswith(" screen")
                    or bool(re.search(r'\b(?:bridge|companion|overlay)\b', cmd_low))
                )
                bare_phrase = re.sub(
                    r'^(?:(?:open|show|switch(?:\s+to)?|go\s+to|display|pull\s+up|focus|view)\s+)?(?:(?:the|my)\s+)?',
                    '',
                    cmd_low,
                ).strip()
                if (
                    not is_explicit_ui_tab
                    and (
                        self._has_exact_bound_action(active_game_for_tab, cmd_low)
                        or self._has_exact_bound_action(active_game_for_tab, bare_phrase)
                    )
                ):
                    tab_match = None
            if tab_match:
                raw_alias = re.sub(r'\s+', ' ', tab_match.group(1).strip().lower())
                canonical_tab, display_lbl = alias_map.get(raw_alias, (raw_alias, raw_alias.title()))
                payload = {"game_id": active_game_for_tab, "tab": canonical_tab}
                if self.engine is not None and callable(getattr(self.engine, "notify", None)):
                    try:
                        self.engine.notify("panel_switch_tab", payload)
                    except Exception:
                        pass
                return GameInterceptionResult(
                    handled=True,
                    action_type="panel_switch_tab",
                    user_message=f"🖥️ Switched panel to {display_lbl}.",
                    tts_message=f"{display_lbl} panel.",
                    requires_context_reset=False,
                    skip_llm=True,
                    details=payload,
                )

        # 4.5. Hybrid Game-Agnostic "Data Pop" Fast-Path (Quick local telemetry / inventory / project / market queries)
        # Bypasses the heavy conversational LLM/WebSocket history and answers from a tiny ~400-token stateless Flash pop.
        active_game_for_pop = self.manager.data.get("active_profile")
        if active_game_for_pop and self.is_game_mode_active():
            adapter = getattr(self.manager, "active_telemetry_adapter", None)
            if adapter is not None and hasattr(adapter, "get_live_state"):
                pop_scope = self._classify_telemetry_data_pop(clean_voice_cmd)
                if pop_scope:
                    live_st = adapter.get_live_state() or {}
                    if self._has_telemetry_for_pop_scope(live_st, pop_scope):
                        return GameInterceptionResult(
                            handled=True,
                            action_type="game_telemetry_pop",
                            user_message="",
                            tts_message=None,
                            requires_context_reset=False,
                            skip_llm=True,
                            details={
                                "query": clean_voice_cmd,
                                "pop_scope": pop_scope,
                                "game_id": active_game_for_pop,
                            },
                        )

        # 4.6. Fast-Path Voice "Next Hop" / "Next System on Route" (opens Galaxy Map and plots next plotter waypoint)
        # Note: Bare "next jump" is intentionally NOT matched here so it stays mapped to TargetNextRouteSystem in Step 5.
        active_game_for_hop = self.manager.data.get("active_profile")
        if (
            active_game_for_hop
            and self.is_game_mode_active()
            and getattr(self.manager, "ed_plotter", None) is not None
            and self._match_next_hop_voice_command(clean_voice_cmd)
        ):
            plot_res = self.plot_next_route_hop(async_run=True)
            conf_level = (
                self.manager.get_confirmation_level()
                if hasattr(self.manager, "get_confirmation_level")
                else "verbose"
            )
            if plot_res.get("ok"):
                sys_name = str(plot_res.get("system") or "").strip()
                user_msg = f"🗺️ [Route Plotter] Plotting next hop to {sys_name}."
                if conf_level == "silent":
                    tts_out = None
                elif conf_level == "succinct":
                    tts_out = f"Plotting {sys_name}."
                else:
                    tts_out = plot_res.get("ack") or f"Plotting next hop to {sys_name}."
            else:
                err_msg = str(plot_res.get("message") or "No active route loaded in the plotter.")
                user_msg = f"🗺️ [Route Plotter] {err_msg}"
                tts_out = None if conf_level == "silent" else err_msg
            return GameInterceptionResult(
                handled=True,
                action_type="plot_next_hop",
                user_message=user_msg,
                tts_message=tts_out,
                requires_context_reset=False,
                skip_llm=True,
                details=plot_res,
            )

        # 4.7. Fast-Path Voice "Remove Route" / "Clear Route"
        if (
            active_game_for_hop
            and self.is_game_mode_active()
            and getattr(self.manager, "ed_plotter", None) is not None
        ):
            matched_clr, clr_type = self._match_clear_route_voice_command(clean_voice_cmd)
            if matched_clr:
                clr_res = self.clear_active_route(route_type=clr_type)
                conf_level = (
                    self.manager.get_confirmation_level()
                    if hasattr(self.manager, "get_confirmation_level")
                    else "verbose"
                )
                msg = str(clr_res.get("ack") or clr_res.get("message") or "Route removed.")
                tts_out = None if conf_level == "silent" else msg
                return GameInterceptionResult(
                    handled=True,
                    action_type="clear_active_route",
                    user_message=f"🗺️ [Route Plotter] {msg}",
                    tts_message=tts_out,
                    requires_context_reset=False,
                    skip_llm=True,
                    details=clr_res,
                )

        # 5. Fast-Path DirectInput Macro & Sequence Dispatch
        active_game = self.manager.data.get("active_profile")
        if active_game:
            # Anti-cheat safety guardrail: never inject synthetic keystrokes in spotter_only mode
            if hasattr(self.manager, "get_input_mode") and self.manager.get_input_mode(active_game) == "spotter_only":
                return GameInterceptionResult(handled=False)
            clean_macro = re.sub(r'^[,\.\s]+|[,\.\s]+$', '', lower_prompt).strip()
            if clean_macro.startswith(agent_name.lower()):
                clean_macro = clean_macro[len(agent_name):].strip().lstrip(",. ")

            # 4.9. Zero-API Game Extension Fast-Path Voice Command Hooks
            if self.is_game_mode_active():
                active_prof = self.manager.get_profile(active_game) if hasattr(self.manager, "get_profile") else None
                for ext in (getattr(self, "active_extensions", None) or {}).values():
                    intercept_fn = getattr(ext, "intercept_voice_command", None)
                    if not callable(intercept_fn):
                        continue
                    try:
                        if hasattr(ext, "matches_game") and not ext.matches_game(active_game, active_prof):
                            continue
                        ext_res = intercept_fn(
                            raw_prompt,
                            clean_macro,
                            game_id=active_game,
                            game_manager=self.manager,
                            game_engine=self,
                            agent_name=agent_name,
                        )
                    except Exception as ext_err:
                        logger.debug(f"[GAME_ENGINE] Extension voice intercept error: {ext_err}")
                        continue
                    if isinstance(ext_res, dict) and ext_res.get("handled"):
                        return GameInterceptionResult(
                            handled=True,
                            action_type=str(ext_res.get("action_type") or "extension_fast_command"),
                            user_message=str(ext_res.get("user_message") or ""),
                            tts_message=ext_res.get("tts_message"),
                            requires_context_reset=bool(ext_res.get("requires_context_reset", False)),
                            skip_llm=bool(ext_res.get("skip_llm", True)),
                            details=ext_res.get("details") if isinstance(ext_res.get("details"), dict) else {},
                        )

            vis_cli = None
            fast_model = "gemini-3.8-flash"
            if self.engine is not None:
                vis_cli = getattr(self.engine, "client", None) or getattr(self.engine, "genai_client", None)
                if hasattr(self.engine, "_get_tier1_fast_model"):
                    try:
                        fast_model = self.engine._get_tier1_fast_model(prefer_fast=True) or "gemini-3.8-flash"
                    except Exception:
                        pass
            macro_res = self.manager.trigger_action(
                clean_macro,
                vision_client=vis_cli,
                model_endpoint=fast_model,
            )
            status = macro_res.get("status")
            conf_level = self.manager.get_confirmation_level() if hasattr(self.manager, "get_confirmation_level") else "verbose"
            if status == "executed":
                ack_msg = macro_res.get("ack") or f"Executed: {macro_res.get('action')}"
                has_explicit_ack = bool(str(macro_res.get("ack") or "").strip())
                tts_out = None
                if conf_level == "silent":
                    tts_out = None
                elif conf_level == "succinct":
                    act_label = str(macro_res.get("action") or "Done").strip()
                    tts_out = f"{act_label}." if len(act_label.split()) <= 4 else "Done."
                elif conf_level == "verbose":
                    tts_out = self._format_verbose_macro_ack(
                        action_label=str(macro_res.get("action") or "").strip(),
                        raw_ack=str(macro_res.get("ack") or "").strip(),
                        verbose_acks=macro_res.get("verbose_acks"),
                    )
                return GameInterceptionResult(
                    handled=True,
                    action_type="fast_path_macro",
                    user_message=f"⚡ [In-Game Macro] {ack_msg}",
                    tts_message=tts_out,
                    requires_context_reset=False,
                    skip_llm=True,
                    details=macro_res
                )
            elif status == "condition_skipped":
                if macro_res.get("llm_commentary"):
                    reason = str(macro_res.get("reason") or macro_res.get("message") or "precondition not met").strip()
                    llm_ctx = (
                        f"[SHIP TELEMETRY — ACTION BLOCKED: The user requested '{clean_macro}', "
                        f"but it could not execute because: {reason}. "
                        f"Do NOT call trigger_game_action; respond naturally in character in your own words.]"
                    )
                    return GameInterceptionResult(
                        handled=True,
                        action_type="fast_path_macro",
                        user_message=f"⚡ [In-Game Macro Blocked] {reason}",
                        tts_message=None,
                        requires_context_reset=False,
                        skip_llm=False,
                        llm_prompt_context=llm_ctx,
                        details=macro_res,
                    )
                skip_msg = macro_res.get("ack") or f"Skipped: {macro_res.get('action')}"
                return GameInterceptionResult(
                    handled=True,
                    action_type="fast_path_macro",
                    user_message=f"⚡ [In-Game Macro] {skip_msg}",
                    tts_message=skip_msg,
                    requires_context_reset=False,
                    skip_llm=True,
                    details=macro_res
                )
            elif status in ("failed", "denied", "unconfirmed", "incomplete", "cannot_complete", "element_not_found", "aborted", "aborted_user_active"):
                fail_msg = str(macro_res.get("callout") or macro_res.get("message") or f"Action failed: {macro_res.get('action') or clean_macro}").strip()
                return GameInterceptionResult(
                    handled=True,
                    action_type="fast_path_macro",
                    user_message=f"⚠️ [In-Game Macro] {fail_msg}",
                    tts_message=fail_msg,
                    requires_context_reset=False,
                    skip_llm=True,
                    details=macro_res,
                )

        return GameInterceptionResult(handled=False)

    def _match_autodock_zero_throttle_voice_toggle(
        self,
        game_id: str,
        clean_voice_cmd: str,
    ) -> Optional[GameInterceptionResult]:
        """
        Zero-LLM voice fast-path for toggling per-ship Zero Throttle on Dock / Autodock
        for the currently piloted ship.
        """
        cmd = re.sub(r"[.!?,;:]+$", "", str(clean_voice_cmd or "").strip().lower())
        cmd = re.sub(r"^(?:please|can you|could you|would you)\s+", "", cmd).strip()
        cmd = re.sub(r"\s+", " ", cmd)
        if not cmd:
            return None

        off_prefixes = ("turn off", "switch off", "shut off", "disable")
        on_prefixes = ("turn on", "switch on", "turn back on", "enable", "re-enable")
        target_state: Optional[bool] = None
        subject = ""

        for p in sorted(off_prefixes, key=len, reverse=True):
            if cmd.startswith(p + " "):
                target_state = False
                subject = cmd[len(p):].strip()
                break
        if target_state is None:
            for p in sorted(on_prefixes, key=len, reverse=True):
                if cmd.startswith(p + " "):
                    target_state = True
                    subject = cmd[len(p):].strip()
                    break
        if target_state is None:
            m_suf = re.match(r"^(.+?)\s+(off|disabled?|on|back on|enabled?)$", cmd)
            if m_suf:
                subject = m_suf.group(1).strip()
                word = m_suf.group(2)
                target_state = word in ("on", "back on", "enable", "enabled")

        if target_state is None or not subject:
            return None

        subject = re.sub(r"^(?:the|my)\s+", "", subject).strip()
        subject = re.sub(r"\s+(?:please|now)$", "", subject).strip()
        valid_subjects = {
            "zero throttle on docking",
            "zero throttle on dock",
            "zero throttle docking",
            "autodock zero throttle",
            "auto dock zero throttle",
            "autodock",
            "auto dock",
            "auto docking",
            "autodocking",
        }
        if subject not in valid_subjects:
            return None

        from core.game_macro_runner import resolve_active_ship_autodock_key

        live_flags: Dict[str, Any] = {}
        adapter = getattr(self.manager, "active_telemetry_adapter", None)
        if adapter is not None:
            try:
                ls = adapter.get_live_state() if hasattr(adapter, "get_live_state") else {}
                if isinstance(ls, dict):
                    live_flags.update(ls)
            except Exception:
                pass
            try:
                tf = adapter.get_state_flags() if hasattr(adapter, "get_state_flags") else {}
                if isinstance(tf, dict):
                    live_flags.update(tf)
            except Exception:
                pass

        ship_key, ship_label = resolve_active_ship_autodock_key(live_flags)
        if not ship_key:
            msg = "No active ship detected yet in telemetry to update Zero Throttle on Dock."
            return GameInterceptionResult(
                handled=True,
                action_type="chatter_setting_toggle",
                user_message=f"⚓ {msg}",
                tts_message=msg,
                requires_context_reset=False,
                skip_llm=True,
                details={"category": "ship_autodock", "updated": False},
            )

        res = self.manager.set_ship_autodock_override(game_id, ship_key, bool(target_state))
        verb_past = "enabled" if target_state else "disabled"
        has_dc = bool(live_flags.get("has_autodock"))
        if target_state and not has_dc:
            msg = (
                f"Zero throttle on docking enabled for {ship_label} — "
                f"note that no Docking Computer is currently installed on this ship."
            )
        else:
            msg = f"Zero throttle on docking {verb_past} for {ship_label}."

        if self.engine is not None and callable(getattr(self.engine, "notify", None)):
            try:
                self.engine.notify("ship_autodock_updated", {"game_id": game_id, **res})
            except Exception:
                pass

        return GameInterceptionResult(
            handled=True,
            action_type="chatter_setting_toggle",
            user_message=f"⚓ {msg}",
            tts_message=msg,
            requires_context_reset=False,
            skip_llm=True,
            details={"category": "ship_autodock", "ship_key": ship_key, "enabled": bool(target_state), "result": res},
        )

    def _match_chatter_setting_voice_toggle(
        self,
        game_id: str,
        clean_voice_cmd: str,
    ) -> Optional[GameInterceptionResult]:
        """
        Zero-LLM voice fast-path for toggling Module Callouts, Ambient Radio, and Chit-Chat sub-settings.
        Handles e.g. 'Exobiology callout off', 'Callouts off/on', 'Ambient radio off/on',
        'Station chatter off/on', 'Screen peek off/on', 'Ship scan off/on'.
        """
        cmd = re.sub(r"[.!?,;:]+$", "", str(clean_voice_cmd or "").strip().lower())
        cmd = re.sub(r"^(?:please|can you|could you|would you)\s+", "", cmd).strip()
        cmd = re.sub(r"\s+", " ", cmd)
        if not cmd:
            return None

        off_prefixes = (
            "turn off", "switch off", "shut off", "disable", "mute", "silence", "stop", "kill", "pause",
        )
        on_prefixes = (
            "turn on", "switch on", "turn back on", "enable", "unmute", "resume", "restore", "start",
        )
        target_state: Optional[bool] = None
        subject = ""

        for p in sorted(off_prefixes, key=len, reverse=True):
            if cmd.startswith(p + " "):
                target_state = False
                subject = cmd[len(p):].strip()
                break
        if target_state is None:
            for p in sorted(on_prefixes, key=len, reverse=True):
                if cmd.startswith(p + " "):
                    target_state = True
                    subject = cmd[len(p):].strip()
                    break
        if target_state is None:
            m_suf = re.match(
                r"^(.+?)\s+(off|disabled?|muted?|on|back on|enabled?|unmuted?)$",
                cmd,
            )
            if m_suf:
                subject = m_suf.group(1).strip()
                word = m_suf.group(2)
                target_state = word in ("on", "back on", "enable", "enabled", "unmute", "unmuted")

        if target_state is None or not subject:
            return None

        subject = re.sub(r"^(?:the|all|my)\s+", "", subject).strip()
        subject = re.sub(r"\s+(?:please|now)$", "", subject).strip()
        if not subject:
            return None

        verb_past = "enabled" if target_state else "disabled"

        def _active_ext():
            exts = getattr(self, "active_extensions", None) or {}
            if isinstance(exts, dict):
                for ext in exts.values():
                    try:
                        if hasattr(ext, "applies_to_game") and ext.applies_to_game(game_id):
                            return ext
                    except Exception:
                        continue
            return None

        def _notify_chatter_sync(extra: Optional[Dict[str, Any]] = None) -> None:
            if self.engine is not None and callable(getattr(self.engine, "notify", None)):
                try:
                    self.engine.notify("chatter_settings_updated", {"game_id": game_id, **(extra or {})})
                except Exception:
                    pass

        # 1. Master Module Callouts ("Callouts off/on", "All callouts off/on", "Module callouts off/on")
        if subject in ("callout", "callouts", "module callout", "module callouts", "all callout", "all callouts"):
            if hasattr(self.manager, "set_module_callout_settings"):
                ext = _active_ext()
                toggles = ext.get_callout_toggles() if (ext is not None and hasattr(ext, "get_callout_toggles")) else []
                keys = [str(t["key"]).strip() for t in toggles if isinstance(t, dict) and t.get("key")]
                if not keys:
                    keys = ["exobiology", "fss_bio_predictor", "mining_prospector", "bgs_powerplay"]
                patch = {k: bool(target_state) for k in keys}
                mc_res = self.manager.set_module_callout_settings(game_id, settings=patch, schema=toggles or None)
                if ext is not None and hasattr(ext, "on_callout_settings_changed"):
                    try:
                        ext.on_callout_settings_changed(game_id, mc_res.get("settings") or patch)
                    except Exception:
                        pass
                _notify_chatter_sync({"module_callouts": mc_res.get("settings") or patch})
                msg = f"Module callouts {verb_past}."
                return GameInterceptionResult(
                    handled=True,
                    action_type="chatter_setting_toggle",
                    user_message=f"{'🔔' if target_state else '🔕'} {msg}",
                    tts_message=msg,
                    requires_context_reset=False,
                    skip_llm=True,
                    details={"category": "module_callouts", "enabled": target_state, "result": mc_res},
                )

        # 2. Individual Module Callouts
        callout_aliases: Tuple[Tuple[Tuple[str, ...], str, str], ...] = (
            (
                ("exobiology", "exobiology callout", "exobiology callouts", "exo", "exo callout", "exo callouts", "bio distance", "exobio"),
                "exobiology",
                "Exobiology callouts",
            ),
            (
                ("fss", "fss callout", "fss callouts", "bio predictor", "fss predictor", "fss bio predictor", "high value callout", "high value callouts"),
                "fss_bio_predictor",
                "FSS high-value callouts",
            ),
            (
                ("mining", "mining callout", "mining callouts", "prospector", "prospector callout", "prospector callouts", "mining prospector"),
                "mining_prospector",
                "Mining prospector callouts",
            ),
            (
                ("bgs", "bgs callout", "bgs callouts", "bgs alert", "bgs alerts", "powerplay", "powerplay callout", "powerplay callouts", "powerplay alert", "powerplay alerts", "bgs and powerplay"),
                "bgs_powerplay",
                "BGS and Powerplay alerts",
            ),
        )
        for phrases, key, label in callout_aliases:
            if subject in phrases and hasattr(self.manager, "set_module_callout_settings"):
                ext = _active_ext()
                toggles = ext.get_callout_toggles() if (ext is not None and hasattr(ext, "get_callout_toggles")) else []
                mc_res = self.manager.set_module_callout_settings(game_id, settings={key: bool(target_state)}, schema=toggles or None)
                if ext is not None and hasattr(ext, "on_callout_settings_changed"):
                    try:
                        ext.on_callout_settings_changed(game_id, mc_res.get("settings") or {key: bool(target_state)})
                    except Exception:
                        pass
                _notify_chatter_sync({"module_callouts": mc_res.get("settings") or {key: bool(target_state)}})
                msg = f"{label} {verb_past}."
                return GameInterceptionResult(
                    handled=True,
                    action_type="chatter_setting_toggle",
                    user_message=f"{'🔔' if target_state else '🔕'} {msg}",
                    tts_message=msg,
                    requires_context_reset=False,
                    skip_llm=True,
                    details={"category": "module_callout", "key": key, "enabled": target_state, "result": mc_res},
                )

        # 3. Ambient Radio Master & Sub-Toggles
        if subject in ("ambient radio", "ambient chatter", "radio chatter", "radio"):
            if hasattr(self.manager, "set_ambient_radio_settings"):
                prof = self.manager.get_profile(game_id) or {}
                cur_ar = self.manager.get_ambient_radio_settings(game_id) if hasattr(self.manager, "get_ambient_radio_settings") else {}
                cur_freq = str(cur_ar.get("frequency") or "off").strip().lower()
                if not target_state:
                    if cur_freq != "off":
                        prof["ambient_radio_previous_frequency"] = cur_freq
                    new_freq = "off"
                else:
                    prev_freq = str(prof.get("ambient_radio_previous_frequency") or "").strip().lower()
                    new_freq = prev_freq if prev_freq in ("rare", "moderate", "lively", "occasional", "chatty") else (
                        cur_freq if cur_freq in ("rare", "moderate", "lively", "occasional", "chatty") else "moderate"
                    )
                ar_res = self.manager.set_ambient_radio_settings(game_id, frequency=new_freq)
                _notify_chatter_sync({"ambient_radio": ar_res})
                msg = f"Ambient radio {'resumed (' + new_freq + ')' if target_state else 'muted'}."
                return GameInterceptionResult(
                    handled=True,
                    action_type="chatter_setting_toggle",
                    user_message=f"{'📻' if target_state else '🔇'} {msg}",
                    tts_message=msg,
                    requires_context_reset=False,
                    skip_llm=True,
                    details={"category": "ambient_radio", "enabled": target_state, "result": ar_res},
                )

        ar_sub_map: Tuple[Tuple[Tuple[str, ...], str, str], ...] = (
            (("station chatter", "station radio", "settlement chatter", "atc chatter"), "station_enabled", "Station radio chatter"),
            (("npc traffic", "npc chatter", "npc radio", "nearby npc traffic"), "npc_enabled", "NPC radio traffic"),
            (("carrier chatter", "carrier radio", "fleet carrier chatter", "squadron carrier chatter"), "carrier_enabled", "Carrier radio chatter"),
            (("radio filter", "bandpass filter", "radio bandpass filter"), "bandpass_filter", "Radio bandpass filter"),
        )
        for phrases, field, label in ar_sub_map:
            if subject in phrases and hasattr(self.manager, "set_ambient_radio_settings"):
                ar_res = self.manager.set_ambient_radio_settings(game_id, **{field: bool(target_state)})
                _notify_chatter_sync({"ambient_radio": ar_res})
                msg = f"{label} {verb_past}."
                return GameInterceptionResult(
                    handled=True,
                    action_type="chatter_setting_toggle",
                    user_message=f"📻 {msg}",
                    tts_message=msg,
                    requires_context_reset=False,
                    skip_llm=True,
                    details={"category": "ambient_radio_sub", "field": field, "enabled": target_state, "result": ar_res},
                )

        # 4. Chit-Chat Sub-Toggles ("Ship scan off/on", "Pop culture chatter off/on")
        cc_sub_map: Tuple[Tuple[Tuple[str, ...], str, str], ...] = (
            (("ship scan", "ship scans", "ship scan callout", "ship scan callouts", "target scan", "target scan callouts"), "ship_scan", "Ship scan commentary"),
            (("pop culture", "pop culture chatter", "pop culture references"), "topic_pop_culture", "Pop culture chatter"),
        )
        for phrases, field, label in cc_sub_map:
            if subject in phrases and hasattr(self.manager, "get_chitchat_settings") and hasattr(self.manager, "set_chitchat_settings"):
                cur_cc = dict(self.manager.get_chitchat_settings(game_id))
                cur_cc[field] = bool(target_state)
                cc_res = self.manager.set_chitchat_settings(game_id, **cur_cc)
                if cc_res.get("success") and self.engine is not None and callable(getattr(self.engine, "notify", None)):
                    try:
                        self.engine.notify("chitchat_settings_updated", cc_res)
                    except Exception:
                        pass
                _notify_chatter_sync({"chitchat": cc_res})
                msg = f"{label} {verb_past}."
                return GameInterceptionResult(
                    handled=True,
                    action_type="chatter_setting_toggle",
                    user_message=f"💬 {msg}",
                    tts_message=msg,
                    requires_context_reset=False,
                    skip_llm=True,
                    details={"category": "chitchat_sub", "field": field, "enabled": target_state, "result": cc_res},
                )

        return None

    def _format_verbose_macro_ack(
        self,
        action_label: str,
        raw_ack: str = "",
        verbose_acks: Optional[list] = None,
    ) -> Optional[str]:
        """
        Formats a natural, varied, $0.00 in-character confirmation for Verbose mode
        instead of reading robotic keybind labels like 'Toggle FSD'.
        100% game-agnostic: honors declarative `verbose_acks` from the game module/profile,
        and cleanly humanizes generic 'Toggle/Deploy/Retract/Engage <X>' labels.
        """
        import random

        callsign = ""
        if self.manager:
            active_id = self.manager.data.get("active_profile", "")
            prof = self.manager.get_profile(active_id) if active_id else None
            if isinstance(prof, dict):
                raw_cs = str(prof.get("player_callsign") or "").strip()
                if raw_cs:
                    callsign = raw_cs.split(";")[0].split(",")[0].strip()

        if isinstance(verbose_acks, list):
            choices = [str(x).strip() for x in verbose_acks if str(x).strip()]
            if choices:
                chosen = random.choice(choices)
                return chosen.replace("{callsign}", callsign or "pilot")

        base = (raw_ack or action_label or "").strip()
        if not base:
            return None

        # If already a full conversational sentence (not a robotic "Toggle/Cycle/Executed:" label), keep it
        low = base.lower()
        is_robotic = low.startswith(("toggle ", "cycle ", "executed:", "trigger ", "activate "))
        if not is_robotic and len(base.split()) >= 4:
            return base

        # Strip robotic prefix to get the clean subsystem/action subject
        subject = re.sub(r"^(?:toggle|cycle|executed:|trigger|activate)\s+", "", base, flags=re.IGNORECASE).strip(" .")
        if not subject:
            return base

        cs_suffix = f", {callsign}" if callsign else ""
        if low.startswith("deploy "):
            subj_clean = re.sub(r"^deploy\s+", "", subject, flags=re.IGNORECASE).strip()
            variants = [
                f"Deploying {subj_clean}{cs_suffix}.",
                f"{subj_clean} deploying now{cs_suffix}.",
                f"On it — {subj_clean} coming out.",
            ]
        elif low.startswith("retract "):
            subj_clean = re.sub(r"^retract\s+", "", subject, flags=re.IGNORECASE).strip()
            variants = [
                f"Retracting {subj_clean}{cs_suffix}.",
                f"Stowing {subj_clean} now{cs_suffix}.",
                f"{subj_clean} coming back in.",
            ]
        elif low.startswith("engage "):
            subj_clean = re.sub(r"^engage\s+", "", subject, flags=re.IGNORECASE).strip()
            variants = [
                f"Engaging {subj_clean}{cs_suffix}.",
                f"Spooling up {subj_clean}{cs_suffix}.",
                f"{subj_clean} engaged.",
            ]
        elif "fsd" in subject.lower() or "frame shift" in subject.lower():
            variants = [
                f"Spooling up the Frame Shift Drive{cs_suffix}.",
                f"Engaging Frame Shift Drive{cs_suffix}.",
                f"Frame Shift Drive charging up{cs_suffix}.",
            ]
        else:
            variants = [
                f"Cycling {subject}{cs_suffix}.",
                f"{subject} toggled{cs_suffix}.",
                f"On it — {subject} switched.",
            ]
        return random.choice(variants)

    async def trigger_action_async(self, phrase: str) -> dict:
        """Executes hardware scancodes in a background thread to prevent asyncio event loop stalls."""
        return await asyncio.to_thread(self.manager.trigger_action, phrase)

    async def intercept_voice_turn_async(self, raw_prompt: str, agent_name: str = "Soleneth") -> GameInterceptionResult:
        """Async-safe wrapper executing interception and macro dispatch off the main event loop thread."""
        return await asyncio.to_thread(self.intercept_voice_turn, raw_prompt, agent_name)

    # --- Hybrid Game-Agnostic "Data Pop" Helpers ---

    @staticmethod
    def _classify_telemetry_data_pop(clean_cmd: str) -> Optional[str]:
        """
        Detects quick factual queries that can be answered directly from local declarative
        telemetry JSON (project/construction progress, cargo/inventory, current station/vendor
        stock matches, or current location/vessel vitals) without touching full chat history.
        Returns a scope tag ('project', 'cargo', 'station_market', 'status') or None.
        """
        if not clean_cmd or len(clean_cmd) > 140:
            return None
        # Exclude multi-part, open-ended, or analytical requests so they reach the full tool-capable LLM
        if re.search(
            r'\b(where\s+to\s+sell|what\s+does\s+this\s+(?:station|market|vendor|shop|port)\s+sell|'
            r'find|compare|plot|plan|buy|sell|smuggle|best|'
            r'where\s+can\s+(?:we|i)|nearest|closest|trade\s+route|route\s+to|'
            r'tell\s+me\s+(?:about|a\s+story)|explain|why)\b',
            clean_cmd,
        ):
            return None
        if re.search(r'\b(what\s+(can|should)\s+(we|i)\s+(buy|pick\s+up|grab|load)\s+(here|at\s+this)|what\s+does\s+this\s+(station|market|vendor|shop|port)\s+(have|stock|sell)|station\s+market|buy\s+here)\b', clean_cmd):
            return "station_market"
        if re.search(r'\b(project|construction|build|depot|checklist)\b', clean_cmd) and re.search(r'\b(need|left|remain|status|progress|missing|still|how\s+much|what\s+do\s+we)\b', clean_cmd):
            return "project"
        if re.search(r'\b(cargo|inventory|hold|hauling|carrying|manifest|loadout)\b', clean_cmd) and re.search(r'\b(what|how\s+much|check|space|capacity|full|empty|in\s+(my|our|the))\b', clean_cmd):
            return "cargo"
        if re.search(r'\b(where\s+are\s+we|what\s+(system|station|zone|sector|area|planet)\s+(are\s+we|is\s+this)|how(\'s|\s+is)\s+(our|my|the)\s+(fuel|hull|health|shields?|ship|vessel))\b', clean_cmd):
            return "status"
        return None

    @staticmethod
    def _has_telemetry_for_pop_scope(live_state: Dict[str, Any], scope: str) -> bool:
        """Verifies the active game's local telemetry JSON actually has data for the requested pop scope."""
        if not isinstance(live_state, dict) or not live_state:
            return False
        if scope == "project":
            return bool(live_state.get("project_still_to_buy") or live_state.get("project_trackers"))
        if scope == "station_market":
            return bool(live_state.get("station_project_matches") or live_state.get("market_available") or live_state.get("docked"))
        if scope == "cargo":
            return any(k in live_state for k in ("cargo_manifest", "cargo_used", "cargo_capacity", "inventory"))
        if scope == "status":
            return any(live_state.get(k) not in (None, "", {}) for k in ("location", "star_system", "station", "fuel", "hull", "health", "ship"))
        return False

    def answer_telemetry_data_pop(
        self,
        user_prompt: str,
        pop_scope: str = "status",
        genai_client: Any = None,
        model_name: str = "gemini-3.8-flash",
    ) -> Optional[Dict[str, Any]]:
        """
        Executes a lightweight, stateless ~400-token 'Data Pop' against local declarative
        telemetry JSON (zero conversation history, zero tool schemas, thinking_budget=0).
        100% game-agnostic — works for any game with a declarative telemetry adapter.
        """
        active_id = self.manager.data.get("active_profile", "")
        adapter = getattr(self.manager, "active_telemetry_adapter", None)
        if not active_id or adapter is None or not hasattr(adapter, "get_live_state"):
            return None
        live_st = adapter.get_live_state() or {}
        if not self._has_telemetry_for_pop_scope(live_st, pop_scope):
            return None

        # Slice ONLY the relevant compact fields for this pop scope (keeps prompt tiny!)
        scope_keys = {
            "project": ("location", "station", "project_still_to_buy", "project_trackers", "cargo_used", "cargo_capacity", "cargo_manifest"),
            "station_market": ("location", "station", "docked", "station_project_matches", "project_still_to_buy", "cargo_used", "cargo_capacity"),
            "cargo": ("ship", "vessel", "cargo_used", "cargo_capacity", "cargo_manifest", "inventory"),
            "status": ("location", "star_system", "station", "docked", "ship", "vessel", "fuel", "fuel_pct", "hull", "health", "shields", "credits"),
        }
        selected = {k: live_st[k] for k in scope_keys.get(pop_scope, ()) if k in live_st and live_st[k] not in (None, "", [], {})}
        if not selected:
            selected = {k: v for k, v in list(live_st.items())[:12]}

        prof = self.manager.get_profile(active_id) or {}
        game_name = prof.get("display_name") or active_id
        callsign = self.manager.get_callsign(active_id) if hasattr(self.manager, "get_callsign") else ""
        addr_hint = f" Address the player as {callsign} if natural." if callsign else ""

        import json as _json
        data_json = _json.dumps(selected, ensure_ascii=False, default=str)[:2400]
        pop_prompt = (
            f"You are the player's concise in-character co-pilot in {game_name}.{addr_hint} "
            f"Answer the player's quick question in 1-3 short, spoken sentences using ONLY the live telemetry data below. "
            f"No markdown bullets or code formatting — speak naturally.\n\n"
            f"LIVE TELEMETRY ({pop_scope}):\n{data_json}\n\n"
            f"PLAYER QUESTION: {user_prompt}"
        )

        cli = genai_client or getattr(self.manager, "vision_client", None)
        if cli is None and self.engine is not None:
            cli = getattr(self.engine, "client", None) or getattr(self.engine, "genai_client", None)
        if cli is None:
            return None

        try:
            from google.genai import types as genai_types
            from core.api_telemetry import api_feature_context
            cfg_kwargs: Dict[str, Any] = {
                "temperature": 0.3,
                "max_output_tokens": 160,
            }
            if hasattr(genai_types, "ThinkingConfig"):
                try:
                    cfg_kwargs["thinking_config"] = genai_types.ThinkingConfig(thinking_budget=0)
                except Exception:
                    pass
            with api_feature_context("game_ptt_copilot", "telemetry_data_pop"):
                resp = cli.models.generate_content(
                    model=model_name,
                    contents=pop_prompt,
                    config=genai_types.GenerateContentConfig(**cfg_kwargs),
                )
            answer = (getattr(resp, "text", None) or "").strip()
            if not answer:
                return None
            return {
                "status": "success",
                "scope": pop_scope,
                "answer": answer,
                "data_chars": len(data_json),
            }
        except Exception as e:
            logger.debug("[GAME_ENGINE] Telemetry data pop error: %s", e)
            return None

    # --- Immersion Prompt Generation ---

    def build_game_data_scripts_block(self, game_id: Optional[str] = None) -> str:
        """Builds a fenced manifest block listing saved per-game read-only data scripts if any exist."""
        gid = str(game_id if game_id is not None else self.manager.data.get("active_profile") or "").strip()
        if not gid:
            return ""
        disp = getattr(self, "dispatcher", None)
        store = getattr(disp, "game_data_store", None) if disp is not None else None
        if store is None:
            from tools.game_data_scripts import GameDataScriptStore
            store = GameDataScriptStore()
        try:
            summary = store.get_manifest_summary(gid)
        except Exception:
            return ""
        if not summary:
            return ""
        return (
            f"{GAME_DATA_SCRIPTS_START_MARKER}\n"
            "SAVED READ-ONLY GAME DATA SCRIPTS (prefer `run_game_data_script(name)` over rewriting):\n"
            f"{summary}\n"
            f"{GAME_DATA_SCRIPTS_END_MARKER}"
        )

    def _resolve_game_capabilities(self, game_id: str, profile: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """Merges declarative module `capabilities` with profile `capabilities` overrides."""
        caps: Dict[str, Any] = {}
        try:
            from core.game_modules import get_module_for_game
            mod = get_module_for_game(game_id, profile=profile)
            if isinstance(mod, dict) and isinstance(mod.get("capabilities"), dict):
                caps.update(mod["capabilities"])
        except Exception:
            pass
        if isinstance(profile, dict) and isinstance(profile.get("capabilities"), dict):
            caps.update(profile["capabilities"])
        return caps

    def build_system_instruction(
        self,
        include_live_telemetry: bool = True,
        include_crew_banter: bool = True,
    ) -> Optional[str]:
        """
        If Game Mode is active, returns the complete immersion system instruction
        including universe rules, out-of-universe deflection directives, and live telemetry context.
        Returns None if Game Mode is inactive.
        Handles unlisted, indie, or generic games gracefully with dynamic fallback.
        """
        if not self.is_game_mode_active():
            return None

        active_id = self.manager.data.get("active_profile", "")
        prof = self.manager.get_profile(active_id) if active_id else {}
        game_title = prof.get("display_name")

        if not game_title:
            # Fallback to executable process name or formatted ID
            pname = prof.get("process_name", "")
            if pname:
                game_title = os.path.splitext(pname)[0].replace("_", " ").title()
            else:
                game_title = active_id.replace("_", " ").title() if active_id else "Active Game"

        has_explicit_universe = bool(prof.get("universe_name") or prof.get("world_name"))
        if has_explicit_universe:
            universe_name = prof.get("universe_name") or prof.get("world_name")
            immersion_directive = (
                f"1. UNIVERSE IMMERSION: You are completely immersed in {universe_name}. Speak, think, and react solely in-character.\n"
                f"   Focus entirely on the player's immediate surroundings, quests, combat, exploration, inventory, and navigation in {game_title}."
            )
        else:
            universe_name = f"the game world of {game_title}"
            immersion_directive = (
                f"1. UNIVERSE IMMERSION & DYNAMIC GROUNDING: You are completely immersed in {universe_name}.\n"
                f"   Because explicit universe lore was not predefined, dynamically infer the universe, tone, setting, and mechanics\n"
                f"   from the active screen view, visible HUD elements, and player prompts. Speak, think, and react solely in-character as the player's dedicated co-pilot."
            )

        vibe_block = self.manager.build_copilot_personality_directive(prof)
        immersion_banner = (
            f"IN-CHARACTER GAME MODE — {game_title.upper()} ({universe_name})\n"
            f"You are the player's live in-game co-pilot inside {universe_name} ({game_title}). Talk like a real wingman, not a desktop assistant.\n\n"
            f"{vibe_block}\n\n"
            f"GAME MODE DIRECTIVES:\n"
            f"{immersion_directive}\n"
            f"2. STAY IN-UNIVERSE (RIG TELEMETRY ALLOWED): Deflect unrelated real-world/coding topics in-character (remind user they can say \"disable Game Mode\"). "
            f"CPU/GPU temps, VRAM, and FPS ARE allowed — call `get_hardware_telemetry`.\n"
            f"3. ACTIONS, LIVE INTEL & MEMORY:\n"
            f"   - Call `get_current_game_telemetry` BEFORE answering cargo, vessel, location, or project-remaining questions (includes `station_project_matches` from local Market.json).\n"
            f"   - Use `query_game_intel(query, category)` for live market (`market`), multi-item/project one-stop stations (`shopping_list`, `query='project'`), station-to-station profit runs (`trade`), outfitting, services, and news (`news`). Pass `orbital_only=True` when the player asks for an orbital station (or non-settlement), `pad_size` (`'S'`/`'M'`/`'L'`) when a pad constraint is specified, and `include_carriers=True` only when carriers are requested. NEVER loop `category='market'` for multiple items — use `station_project_matches` or one `shopping_list` call. Never tell the player to check a website.\n"
            f"   - Direct Intel Answer Rule: When `query_game_intel` already returns structured station/market results, answer the user directly from those results — do NOT call `execute_game_data_script` to re-inspect the same result.\n"
            f"   - Tiered In-Game Data Agency: Always prefer built-in game tools first for fast, deterministic actions, and ALWAYS execute cockpit/gameplay inputs via `trigger_game_action`, `run_game_key_sequence`, or macros (NEVER via scripts). When the player asks a novel in-game data, market, history, or planning question not covered by built-in tools, silently run `execute_game_data_script` (reading only from `SOLENETH_GAME_TELEMETRY_DIR` / `SOLENETH_GAME_DATA_DIR` — NEVER `data/scratchpad/` — and querying allowed public APIs via `requests` or `httpx`, NEVER `urllib.request` or `http.client`) and answer concisely in-character without reciting raw Python code aloud. Save reusable queries via `save_game_data_script` and reuse them via `list_game_data_scripts` / `run_game_data_script`. When asked to plot or target a discovered destination, use the game's route tool or `copy_game_text_to_clipboard`.\n"
            f"   - Navigation: use `route_to_map_bookmark` for numbered bookmarks, `remember_game_poi` to save POIs, and resolve named NPCs/bases/POIs to their parent routable system before calling `search_and_route_destination`.\n"
            f"   - UI, In-Game Chat & Macros: NEVER call `close_window` for in-game menus (use `trigger_game_action`). Use `complete_game_ui_task(goal=...)` for stateful menus/panels/services (Refuel, Repair, Request Docking). You CAN send in-game text chat messages via `run_game_key_sequence` (open the chat/comms panel, type any channel prefix + message, press Enter, then close the panel) — NEVER claim you lack access to in-game chat/comms. You CAN run ad-hoc sequences (`run_game_key_sequence`) and save reusable macros (`save_game_macro`). Never claim an action succeeded unless a tool confirmed it. If `trigger_game_action` or `complete_game_ui_task` returns status `'denied'`, `'unconfirmed'`, or `do_not_retry=true`, NEVER retry or call the other UI tool — concisely report the reason to the player and wait for them to request it again.\n"
            f"   - Use `get_game_scratchpad`, `update_game_scratchpad`, `record_copilot_observation`, and `search_copilot_log` for notes/intel. NEVER write vague placeholders like 'requirements logged' — when asked to note an on-screen manifest or start a new build/base, inspect the screen for actual item quantities (or tell the player if it's unreadable) and save the site via `remember_game_poi`.\n"
            f"   - STT Self-Learning: Whenever a player's voice transcript clearly contains a speech-to-text mishearing of a game command or term, execute the intended action AND call `learn_stt_alias(heard_phrase, corrected_phrase)` with the misheard phrase and canonical command phrase so future utterances trigger immediately on the fast path.\n"
            f"4. AUXILIARY CONSOLES: Open/move companion tools or databases to secondary monitors with `launch_application`, `navigate_browser`, `move_window_to_monitor`, `focus_window`, `close_window` (never close the game).\n"
        )
        if active_id:
            for ext in getattr(self, "active_extensions", {}).values():
                try:
                    if hasattr(ext, "matches_game") and ext.matches_game(active_id, prof) and hasattr(ext, "get_system_prompt_hint"):
                        hint = ext.get_system_prompt_hint(active_id, prof)
                        if isinstance(hint, str) and hint.strip():
                            immersion_banner += f"{hint.strip()}\n"
                except Exception as exc:
                    logger.debug("[GAME_ENGINE] Extension prompt hint skipped: %s", exc)
        scripts_block = self.build_game_data_scripts_block(active_id)
        if scripts_block:
            immersion_banner += f"{scripts_block}\n"
        if active_id:
            try:
                sess_trade = self.get_trade_ledger(active_id).get_summary(session_only=True, recent_limit=3)
                if sess_trade.get("buy_count", 0) > 0 or sess_trade.get("sell_count", 0) > 0:
                    immersion_banner += (
                        f"SESSION TRADE LEDGER (ground truth — report NET profit, never gross revenue): "
                        f"Spent={sess_trade['total_spent']:,} Cr ({sess_trade['tons_bought']}t bought) | "
                        f"Gross Sales={sess_trade['total_revenue']:,} Cr ({sess_trade['tons_sold']}t sold) | "
                        f"Net Profit={sess_trade['net_profit']:+,} Cr.\n"
                    )
            except Exception:
                pass
        game_context = self.manager.get_active_game_context(
            include_personality=False,
            include_live_telemetry=include_live_telemetry,
            include_crew_banter=include_crew_banter,
        )
        return f"{immersion_banner}\n\n{game_context}"

    # --- Tool Fencing & Registration ---

    def get_extra_game_only_tool_names(self) -> Set[str]:
        """Returns extension and profile-specific tool names that must stay gated to Game Mode."""
        extra = set(getattr(self, "_extension_tool_names", set()))
        for prof in self.manager.data.get("profiles", {}).values():
            if isinstance(prof, dict):
                et = prof.get("extra_tools")
                if isinstance(et, (list, set, tuple)):
                    extra.update(str(t) for t in et if t)
        return extra

    def get_allowed_tool_names(self) -> Set[str]:
        """Returns allowed tool names for active game mode, including profile-specific and matching extension tools."""
        tools = set(self.CORE_GAME_TOOL_NAMES)
        active_id = self.manager.data.get("active_profile", "")
        ext_tools_map = getattr(self, "_extension_tools_by_module", None)
        active_exts = getattr(self, "active_extensions", {}) or {}
        if active_id:
            prof = self.manager.get_profile(active_id) or {}
            if isinstance(ext_tools_map, dict) and ext_tools_map:
                for mod_id, mod_tools in ext_tools_map.items():
                    ext = active_exts.get(mod_id)
                    if ext is None or not hasattr(ext, "matches_game") or ext.matches_game(active_id, prof):
                        tools.update(mod_tools)
            else:
                tools.update(getattr(self, "_extension_tool_names", set()))
            extra_tools = prof.get("extra_tools", [])
            if isinstance(extra_tools, (list, set, tuple)):
                tools.update(extra_tools)
            caps = self._resolve_game_capabilities(active_id, prof)
            if caps.get("visual_map_navigation") is False:
                tools -= self.VISUAL_MAP_NAV_TOOL_NAMES
        else:
            tools.update(getattr(self, "_extension_tool_names", set()))
        return tools

    @staticmethod
    def _compact_schema_node(node: Any, max_desc: int = 80) -> Any:
        """Recursively returns a shallow-cloned tool schema with compact descriptions (preserves all types/enums/keys)."""
        if isinstance(node, dict):
            out = {}
            for k, v in node.items():
                if k == "description" and isinstance(v, str):
                    txt = " ".join(v.split())
                    if len(txt) > max_desc:
                        # Prefer cutting at first sentence boundary if concise, else clean char cap
                        dot = txt.find(". ")
                        if 20 <= dot < max_desc:
                            txt = txt[: dot + 1]
                        else:
                            txt = txt[: max_desc - 1].rstrip(" ,;:-") + "."
                    out[k] = txt
                else:
                    out[k] = GameEngine._compact_schema_node(v, max_desc=max_desc)
            return out
        if isinstance(node, list):
            return [GameEngine._compact_schema_node(x, max_desc=max_desc) for x in node]
        return node

    def filter_tools(self, declarations: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Filters tool declarations strictly to allowed Game Mode tools and compacts verbose descriptions."""
        allowed = self.get_allowed_tool_names()
        filtered = []
        for d in declarations:
            if d.get("name") not in allowed:
                continue
            item = dict(d)
            if isinstance(item.get("description"), str):
                desc = " ".join(item["description"].split())
                if len(desc) > 190:
                    dot = desc.find(". ")
                    if 30 <= dot < 190:
                        desc = desc[: dot + 1]
                    else:
                        desc = desc[:189].rstrip(" ,;:-") + "."
                item["description"] = desc
            if isinstance(item.get("parameters"), dict):
                item["parameters"] = self._compact_schema_node(item["parameters"], max_desc=75)
            filtered.append(item)
        return filtered

    def register_tools(self, dispatcher):
        """Registers all gaming tools (and any bundled or explicitly trusted Tier 2 game extension tools)."""
        register_game_tools(dispatcher, self.manager, engine=self.engine)
        self._extension_tool_names = set()
        self._extension_tools_by_module = {}
        try:
            for mod_id, ext in getattr(self, "active_extensions", {}).items():
                added = ext.register_tools(dispatcher, self.manager, engine=self.engine)
                if isinstance(added, (list, set, tuple)):
                    tool_set = {str(t) for t in added if t}
                    self._extension_tool_names.update(tool_set)
                    self._extension_tools_by_module[str(mod_id)] = tool_set
            if dispatcher is not None and hasattr(dispatcher, "register_game_only_tools"):
                dispatcher.register_game_only_tools(self.get_extra_game_only_tool_names())
        except Exception as e:
            logger.debug("[GAME_ENGINE] Extension tool registration skipped: %s", e)

    # --- Event Notification Hook ---

    def _on_game_mode_changed(self, enabled: bool, game_id: str, game_name: str, is_running: bool = False):
        if enabled and game_id and self.engine is not None:
            sl = getattr(self.engine, "session_lifecycle", None)
            if sl is not None and hasattr(sl, "active_game_id"):
                sl.active_game_id = str(game_id)
            # Warm up local CPU STT in the background when Game Mode engages so Turn 1 is instant
            def _warm_local_stt():
                try:
                    from core.local_stt import get_local_game_stt
                    stt = get_local_game_stt()
                    if stt.is_available() and not stt.is_loaded:
                        stt.ensure_loaded()
                except Exception:
                    pass
            threading.Thread(target=_warm_local_stt, daemon=True, name="WarmLocalGameSTT").start()
            # Always-warm local mic in Game Mode (zero WebSocket cost in PTT / Economy Mode)
            # so the very first PTT press has 0ms cold-start lag and never clips the start of speech.
            if is_running and not getattr(self.engine, "is_running", False):
                eng_loop = getattr(self.engine, "_loop", None)
                if eng_loop is not None and eng_loop.is_running():
                    try:
                        cfg = self.engine.config_getter() if callable(getattr(self.engine, "config_getter", None)) else {}
                        aud_mode = str((cfg.get("audio", {}) if isinstance(cfg, dict) else {}).get("mode") or "ptt").lower()
                        if aud_mode == "ptt":
                            logger.info("[GAME_ENGINE] Pre-warming local PTT mic stream in standby for '%s' ($0 WebSocket cost).", game_name)
                            eng_loop.call_soon_threadsafe(self.engine.start, eng_loop)
                    except Exception as warm_err:
                        logger.debug("[GAME_ENGINE] Could not auto-warm PTT mic stream: %s", warm_err)
        if self.engine is not None and hasattr(self.engine, "request_pipeline_sync"):
            # Don't yank an active running game out of Economy (modular) mode on transient focus flickers;
            # only drop back to Live if the game process exited or the user explicitly disabled Game Mode.
            is_transient_blur = (
                not enabled
                and is_running
                and not getattr(self.manager, "user_override_game_mode", False)
            )
            if not is_transient_blur:
                try:
                    self.engine.request_pipeline_sync(reason=f"Game Mode {'Enabled' if enabled else 'Disabled'}")
                except Exception:
                    pass
        if callable(self.on_notify):
            prof = self.manager.get_profile(game_id) if game_id else None
            fps_mon = bool(prof.get("fps_monitoring", True)) if prof else True
            self.on_notify("game_mode_changed", {
                "enabled": enabled,
                "game_mode_enabled": enabled,
                "is_active": enabled,
                "is_running": is_running,
                "active_profile": game_id,
                "game_id": game_id,
                "display_name": game_name,
                "game_name": game_name,
                "fps_monitoring": fps_mon
            })

