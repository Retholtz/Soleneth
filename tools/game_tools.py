"""
Soleneth - In-Game Helper Tools & Dynamic Dispatcher Registration
Provides game status/telemetry inspection, macro triggering, market lookup,
co-pilot observations, scratchpad management, and visual map navigation/waypoint setting.
"""

import os
import re
import time
from typing import Optional, Dict, Any
from tools.dispatcher import register_tool


def _get_active_plotter_route_summary(game_manager) -> Optional[Dict[str, Any]]:
    """Returns a compact summary of the active ED Plotter route & next hop for LLM tools."""
    plotter = getattr(game_manager, "ed_plotter", None) if game_manager else None
    if plotter is None or not hasattr(plotter, "get_snapshot"):
        return None
    try:
        snap = plotter.get_snapshot() or {}
        if not isinstance(snap, dict):
            return None
        rt = snap.get("active_route_type")
        routes = snap.get("routes") if isinstance(snap.get("routes"), dict) else {}
        active_route = routes.get(rt) if (rt and isinstance(routes.get(rt), dict)) else None
        next_hop = snap.get("active_next_hop") if isinstance(snap.get("active_next_hop"), dict) else None
        next_sys = str((next_hop or {}).get("system") or "").strip()
        if not active_route or not next_sys:
            return None
        return {
            "route_type": rt,
            "route_label": snap.get("active_route_label") or rt,
            "destination_system": active_route.get("destination_system"),
            "next_hop": next_sys,
            "remaining_ly": active_route.get("remaining_ly"),
            "total_jumps": active_route.get("total_jumps"),
        }
    except Exception:
        return None


def _resolve_tier2_game_model(engine=None, prefer_fast: bool = True) -> str:
    """Resolves the Settings-backed Game Mode REST model ID (Tier 1/2 only; hard-locked out of Tier 3/Neon)."""
    from core.model_discovery import get_configured_game_model
    cfg = None
    if engine:
        if hasattr(engine, "config") and isinstance(engine.config, dict):
            cfg = engine.config
        elif hasattr(engine, "config_getter") and callable(engine.config_getter):
            try:
                cfg = engine.config_getter()
            except Exception:
                cfg = None
    return get_configured_game_model(cfg, prefer_fast=prefer_fast)[0]


def register_game_tools(dispatcher, game_manager, engine=None):
    """
    Registers dedicated gaming tools on the provided ToolDispatcher, GameManager, and Engine:
    - get_current_game_telemetry: Real-time telemetry snapshot
    - get_current_game_status: Alias/companion for status inspection
    - trigger_game_action: DirectInput hardware macro trigger
    - query_game_intel: Generalized in-game market, outfitting, route, and database intel locator
    - record_copilot_observation: Log landmarks, clues, or points of interest
    - update_game_scratchpad: Verbal updates to player personal notes
    - pan_and_mark_map_location: Visual map drag-pan and waypoint placement
    """

    @dispatcher.register(
        name="get_current_game_telemetry",
        description=(
            "Returns real-time in-game telemetry directly from local game data files: current location, "
            "cargo hold manifest & capacity, vessel/ship loadout & jump range, active project/construction "
            "resource requirements & progress, tracked POIs, plotted route, vitals, and Game Mode status. "
            "ALWAYS call this whenever asked what is in cargo/inventory, ship stats, or remaining project materials."
        )
    )
    def get_current_game_telemetry() -> dict:
        active_id = game_manager.data.get("active_profile") or ""
        is_active = game_manager.is_game_mode_active()
        enabled = game_manager.game_mode_enabled
        is_running = game_manager.is_game_running(active_id) if active_id else False
        copilot_entries = game_manager.get_copilot_log(active_id) if active_id else []
        recent_obs = copilot_entries[-5:] if copilot_entries else []

        adapter = getattr(game_manager, "active_telemetry_adapter", None) or getattr(game_manager, "ed_watcher", None)
        profile = game_manager.get_profile(active_id) if active_id else None
        if adapter and hasattr(adapter, "refresh_companion_files"):
            try:
                adapter.refresh_companion_files()
            except Exception:
                pass
        if adapter and (adapter.is_active() or (hasattr(adapter, "state") and adapter.state.get("active"))):
            res = dict(adapter.get_state() if hasattr(adapter, "get_state") else adapter.state)
            res["active_profile"] = active_id
            res["game_mode_enabled"] = enabled
            res["is_game_mode_active"] = is_active
            res["is_game_running"] = is_running
            res["scratchpad"] = profile.get("scratchpad_raw", "") if profile else ""
            res["recent_copilot_observations"] = recent_obs
            plotter_summary = _get_active_plotter_route_summary(game_manager)
            if plotter_summary:
                res["active_plotter_route"] = plotter_summary
            if hasattr(adapter, "get_status_summary"):
                res["status_summary"] = adapter.get_status_summary()
            return res
        out = {
            "game": profile.get("display_name") if profile else "None",
            "active_profile": active_id,
            "game_mode_enabled": enabled,
            "is_game_mode_active": is_active,
            "is_game_running": is_running,
            "scratchpad": profile.get("scratchpad_raw", "") if profile else "",
            "recent_copilot_observations": recent_obs
        }
        plotter_summary = _get_active_plotter_route_summary(game_manager)
        if plotter_summary:
            out["active_plotter_route"] = plotter_summary
        return out

    @dispatcher.register(
        name="get_current_game_status",
        description="Retrieves live in-game location, status, active profile, and whether Game Mode is currently engaged."
    )
    def get_current_game_status() -> dict:
        return get_current_game_telemetry()

    @dispatcher.register(
        name="trigger_game_action",
        description="Executes a mapped in-game macro or hotkey using DirectInput hardware scancodes.",
        parameters={
            "type": "object",
            "properties": {
                "phrase": {
                    "type": "string",
                    "description": "The exact voice macro phrase to trigger (e.g., 'deploy heat sink', 'open inventory', 'silent running')."
                }
            },
            "required": ["phrase"]
        }
    )
    def trigger_game_action(phrase: str) -> dict:
        active_id = game_manager.data.get("active_profile", "") if game_manager else ""
        if active_id and hasattr(game_manager, "get_input_mode") and game_manager.get_input_mode(active_id) == "spotter_only":
            return {
                "status": "blocked_by_spotter_only",
                "message": "Synthetic key/mouse macros are disabled because this game is in Spotter-Only (Anti-Cheat Safe) mode.",
            }
        client = (
            getattr(engine, "genai_client", None)
            or getattr(engine, "client", None)
            or getattr(dispatcher, "genai_client", None)
        )
        model_endpoint = _resolve_tier2_game_model(engine)
        res = game_manager.trigger_action(phrase, vision_client=client, model_endpoint=model_endpoint)
        if isinstance(res, dict) and (res.get("do_not_retry") or res.get("status") in ("denied", "unconfirmed")):
            res["do_not_retry"] = True
            cur_msg = str(res.get("message") or "").strip()
            if "do not retry" not in cur_msg.lower():
                no_retry_suffix = "Do NOT retry or call complete_game_ui_task — report this reason to the player and wait for them to request it again."
                res["message"] = f"{cur_msg} {no_retry_suffix}".strip()
        if (
            isinstance(res, dict)
            and res.get("status") == "executed"
            and active_id
            and hasattr(game_manager, "maybe_auto_learn_from_last_utterance")
        ):
            try:
                game_manager.maybe_auto_learn_from_last_utterance(active_id, resolved_target=phrase)
            except Exception as exc:
                logger.warning("[STT LEXICON] Auto-learn failed on trigger_game_action: %s", exc)
        return res

    @dispatcher.register(
        name="toggle_game_mode",
        description="Enables or disables Soleneth's dedicated in-game focus mode. In game mode, Soleneth strictly locks into the active game universe and mechanics. When disabled, Soleneth can freely discuss real-world topics while in-game macros remain standing by.",
        parameters={
            "type": "object",
            "properties": {
                "enabled": {
                    "type": "boolean",
                    "description": "True to enable Game Mode (strict game focus), False to disable (open conversation)."
                }
            },
            "required": ["enabled"]
        }
    )
    def toggle_game_mode(enabled: bool) -> dict:
        res = game_manager.set_game_mode(enabled, user_explicit=True)
        if engine and hasattr(engine, "_reset_context_flag"):
            engine._reset_context_flag = True
        return res

    @dispatcher.register(
        name="query_game_intel",
        description=(
            "Queries live in-game databases, news feeds, and APIs for commodities, market buy/sell stations, "
            "station-to-station profitable trade routes (category='trade'), prices, outfitting/gear, station/NPC services, "
            "navigation/routes, crafting, lore, or live in-game news bulletins near the player's current telemetry location. "
            "When the player is docked and asks 'anything we should load up before we head there?', 'what can we buy here and sell there?', "
            "or 'any profitable cargo for our next stop?', immediately call with category='trade' using the current docked station as origin "
            "and the plotted route destination (or the destination discussed in the last 1-2 turns) as destination. "
            "Always call this tool directly instead of telling the player to check an external website."
        ),
        parameters={
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": (
                        "Item, commodity, module, service, route, station, or intel subject to look up. "
                        "For category='trade', pass the destination station name (e.g. 'Washer Industries') or "
                        "'Origin Station to Destination Station' (origin defaults to current docked station). "
                        "For category='shopping_list', pass 'project' (or leave empty) to match ALL remaining items "
                        "from the active project tracker, OR pass a comma-separated list of commodities. "
                        "Optional when category is 'news'."
                    )
                },
                "category": {
                    "type": "string",
                    "enum": ["market", "shopping_list", "trade", "outfitting", "services", "navigation", "lore", "crafting", "news"],
                    "description": (
                        "Category of intel to look up (default: 'market'; use 'shopping_list' to find one-stop stations "
                        "stocking the majority of needed project resources or multiple commodities; use 'trade' for profitable "
                        "station-to-station buy-here/sell-there comparisons; use 'news' for live in-game news feeds)."
                    )
                },
                "location": {
                    "type": "string",
                    "description": "Reference star system or destination system/zone (defaults to player's current telemetry location if omitted)."
                },
                "origin_station": {
                    "type": "string",
                    "description": "For category='trade': optional origin station/port name (auto-filled from current docked station telemetry if omitted)."
                },
                "origin_system": {
                    "type": "string",
                    "description": "For category='trade': optional origin star system/sector (auto-filled from live telemetry if omitted)."
                },
                "destination_station": {
                    "type": "string",
                    "description": "For category='trade': exact destination port/settlement name where you will SELL (e.g. \"Chios' Folly\")."
                },
                "destination_system": {
                    "type": "string",
                    "description": "For category='trade': destination star system/sector name (e.g. '30 Serpentis')."
                },
                "cargo_tons": {
                    "type": "integer",
                    "description": "For category='trade': optional available cargo space in tons (auto-calculated from live telemetry if omitted)."
                },
                "orbital_only": {
                    "type": "boolean",
                    "description": "If true, restrict results to orbital/space stations only (exclude planetary ports, surface settlements, and carriers). Set true when the player asks for an orbital station or non-settlement."
                },
                "include_carriers": {
                    "type": "boolean",
                    "description": "If true, include player Fleet Carriers and Squadron Carriers. Defaults to false (permanent NPC stations only) unless the player explicitly asks for carriers."
                },
                "pad_size": {
                    "type": "string",
                    "enum": ["S", "M", "L"],
                    "description": "Optional minimum landing pad size ('S', 'M', or 'L'). Defaults to the player's current ship pad size from live telemetry."
                }
            },
            "required": []
        }
    )
    def query_game_intel(
        query: str = "",
        category: str = "market",
        location: Optional[str] = None,
        origin_station: str = "",
        origin_system: str = "",
        destination_station: str = "",
        destination_system: str = "",
        cargo_tons: Optional[int] = None,
        orbital_only: bool = False,
        include_carriers: Optional[bool] = None,
        pad_size: str = "",
    ) -> dict:
        query = str(query or "").strip()
        active_id = game_manager.data.get("active_profile", "") if game_manager else ""
        profile = game_manager.get_active_profile() if game_manager else {}
        game_title = (profile.get("display_name") if profile else None) or "Active Game"
        cat_norm = str(category or "market").strip().lower()

        # Resolve matching declarative game module (so bundled/user module intel_endpoints & companion_resources always hydrate)
        mod = None
        try:
            from core.game_modules import get_module_for_game
            mod = get_module_for_game(active_id or game_title, profile=profile)
        except Exception:
            mod = None

        # 1. Resolve Live Telemetry Snapshot & Reference Location
        telemetry_state: Dict[str, Any] = {}
        ref_location = location
        if game_manager:
            adapter = getattr(game_manager, "active_telemetry_adapter", None) or getattr(game_manager, "ed_watcher", None)
            if adapter:
                if hasattr(adapter, "get_state"):
                    try:
                        telemetry_state = dict(adapter.get_state() or {})
                    except Exception:
                        telemetry_state = {}
                elif hasattr(adapter, "state") and isinstance(adapter.state, dict):
                    telemetry_state = dict(adapter.state)
                if not ref_location:
                    loc_dict = adapter.get_location() if hasattr(adapter, "get_location") else {}
                    ref_location = loc_dict.get("system") or loc_dict.get("station")
                    if not ref_location:
                        sys_val = telemetry_state.get("star_system")
                        if sys_val and str(sys_val).strip().lower() != "unknown":
                            ref_location = sys_val

        # 2. Tier 2 Trusted Python Game Extension hook (if installed & explicitly trusted by user)
        loaded_ext = None
        ext_mod_id = (mod.get("module_id") if isinstance(mod, dict) else "") or active_id
        if ext_mod_id:
            try:
                from core.game_extensions import load_trusted_extension
                ext_script = (mod.get("extension") if isinstance(mod, dict) else None) or "extension.py"
                ext = load_trusted_extension(ext_mod_id, script_name=str(ext_script))
                if ext is not None:
                    loaded_ext = ext
                    ext_res = ext.query_intel(
                        query=query,
                        category=cat_norm,
                        location=ref_location,
                        telemetry=telemetry_state,
                        profile=profile,
                    )
                    if isinstance(ext_res, dict) and ext_res.get("status") == "success":
                        ext_res.setdefault("game", game_title)
                        ext_res.setdefault("category", cat_norm)
                        ext_res.setdefault("query", query)
                        ext_res.setdefault("reference_location", ref_location or "Unknown")
                        return ext_res
            except Exception:
                pass

        # Hydrate persisted tracked_projects into telemetry_state if live adapter hasn't populated active_projects yet
        if isinstance(profile, dict) and not telemetry_state.get("active_projects") and isinstance(profile.get("tracked_projects"), dict):
            telemetry_state["active_projects"] = dict(profile["tracked_projects"])

        # Pass local Market.json path on this ephemeral copy for 0ms docked-origin market reads
        if game_manager is not None and not telemetry_state.get("_local_market_path"):
            adapter = getattr(game_manager, "active_telemetry_adapter", None)
            tdir = getattr(adapter, "telemetry_dir", None) if adapter is not None else None
            if tdir:
                mpath = os.path.join(str(tdir), "Market.json")
                if os.path.isfile(mpath):
                    telemetry_state["_local_market_path"] = mpath

        # 3. Tier 1 Declarative REST Intel Engine (module definition takes precedence over stale profile snapshots; custom profile categories preserved)
        intel_endpoints: Dict[str, Any] = {}
        if isinstance(profile, dict) and isinstance(profile.get("intel_endpoints"), dict):
            intel_endpoints.update(profile["intel_endpoints"])
        if isinstance(mod, dict) and isinstance(mod.get("intel_endpoints"), dict):
            intel_endpoints.update(mod["intel_endpoints"])

        if loaded_ext is not None and hasattr(loaded_ext, "normalize_intel_query"):
            try:
                norm_q, norm_cat = loaded_ext.normalize_intel_query(
                    query=query,
                    category=cat_norm,
                    intel_endpoints=intel_endpoints,
                    telemetry=telemetry_state,
                    profile=profile,
                )
                if isinstance(norm_q, str):
                    query = norm_q
                if isinstance(norm_cat, str) and norm_cat.strip():
                    cat_norm = norm_cat.strip().lower()
            except Exception:
                pass

        ep_spec = intel_endpoints.get(cat_norm)
        if isinstance(ep_spec, dict) and ep_spec.get("url"):
            from core.game_intel import query_declarative_intel
            live_res = query_declarative_intel(
                endpoint_spec=ep_spec,
                query=query,
                location=ref_location or "",
                telemetry_state=telemetry_state,
                origin_station=origin_station or "",
                origin_system=origin_system or "",
                destination_station=destination_station or "",
                destination_system=destination_system or "",
                cargo_tons=cargo_tons,
                orbital_only=bool(orbital_only),
                include_carriers=include_carriers,
                pad_size=str(pad_size or ""),
            )
            # Record any discovered Port/Settlement -> Sector mappings in typed session memory
            if game_manager and hasattr(game_manager, "record_session_location") and isinstance(live_res.get("results"), list):
                for row in live_res["results"][:8]:
                    if isinstance(row, dict):
                        st_name = str(row.get("station") or row.get("name") or "").strip()
                        sys_name = str(row.get("system") or row.get("system_name") or "").strip()
                        st_type = str(row.get("station_type") or row.get("type") or "Port/Settlement").strip()
                        if st_name and sys_name:
                            game_manager.record_session_location(st_name, st_type, sys_name)
            # Never fall back to stale web search for live trade math (prevents hallucinated losing trades)
            allow_web_fb = False if cat_norm == "trade" else bool(ep_spec.get("fallback_to_web_search", True))
            if live_res.get("status") == "success" and (
                live_res.get("count", 0) > 0 or not allow_web_fb
            ):
                return {
                    "status": "success",
                    "game": game_title,
                    "category": cat_norm,
                    "query": query,
                    "canonical_query": live_res.get("canonical_query", query),
                    "reference_location": live_res.get("reference_location") or ref_location or "Unknown",
                    "source": live_res.get("source"),
                    "count": live_res.get("count", 0),
                    "results": live_res.get("results", []),
                    "intel": live_res.get("intel", ""),
                }
            if cat_norm == "trade":
                err_out = {
                    "status": "error",
                    "game": game_title,
                    "category": cat_norm,
                    "source": live_res.get("source"),
                    "error": live_res.get("error") or "Could not verify live EDDN market prices for both stations. Do not guess trade prices.",
                }
                if live_res.get("error_type"):
                    err_out["error_type"] = live_res.get("error_type")
                return err_out

        if not ref_location:
            ref_location = "Current Location"

        # 4. Extract Configured Companion Domain (profile -> module fallback)
        companion_resources: Dict[str, Any] = {}
        if isinstance(mod, dict) and isinstance(mod.get("companion_resources"), dict):
            companion_resources.update(mod["companion_resources"])
        if isinstance(profile, dict) and isinstance(profile.get("companion_resources"), dict):
            companion_resources.update(profile["companion_resources"])

        cat_resource = companion_resources.get(cat_norm, {}) if isinstance(companion_resources, dict) else {}
        domain = cat_resource.get("domain") or cat_resource.get("url") if isinstance(cat_resource, dict) else None
        if not domain and profile:
            comp_apps = profile.get("companion_apps")
            if isinstance(comp_apps, dict) and comp_apps:
                first_app = next(iter(comp_apps.values()))
                if isinstance(first_app, dict):
                    domain = first_app.get("url") or first_app.get("domain")
            elif isinstance(comp_apps, list) and comp_apps:
                for entry in comp_apps:
                    if isinstance(entry, dict) and (entry.get("url") or entry.get("domain")):
                        domain = entry.get("url") or entry.get("domain")
                        break

        client = (
            getattr(engine, "genai_client", None)
            or getattr(engine, "client", None)
            or getattr(dispatcher, "genai_client", None)
        )
        if client:
            try:
                from google.genai import types
                from core.model_discovery import build_thinking_config
                model_endpoint = _resolve_tier2_game_model(engine)

                search_scope = f"'{domain}' and {game_title}" if domain else f"'{game_title}'"
                if cat_norm == "news":
                    subject = query or "latest in-game news headlines, community events, and current bulletins"
                    prompt_content = (
                        f"Search {search_scope} for {subject}. "
                        f"Return the latest 3-5 headlines with dates and concise 1-2 sentence summaries. "
                        f"Do NOT tell the user to check a website manually; give direct spoken-ready news briefs."
                    )
                else:
                    prompt_content = (
                        f"Search {search_scope} for {cat_norm} intel on '{query}' near reference location '{ref_location}'. "
                        f"Return concrete buying/selling stations, vendors, or locations, exact prices or requirements, "
                        f"landing pad or zone constraints, and distance from '{ref_location}' if applicable. "
                        f"Do NOT tell the user to check a website manually; give direct actionable results."
                    )

                from core.api_telemetry import api_feature_context
                with api_feature_context("game_web_inquiry", f"intel_{cat_norm}"):
                    resp = client.models.generate_content(
                        model=model_endpoint,
                        contents=prompt_content,
                        config=types.GenerateContentConfig(
                            tools=[types.Tool(google_search=types.GoogleSearch())],
                            temperature=0.1,
                            thinking_config=build_thinking_config(model_endpoint, thinking_level="low", thinking_budget=0),
                        ),
                    )
                return {
                    "status": "success",
                    "game": game_title,
                    "category": cat_norm,
                    "query": query,
                    "reference_location": ref_location,
                    "intel": (resp.text or "").strip(),
                }
            except Exception as e:
                return {
                    "status": "partial",
                    "game": game_title,
                    "category": cat_norm,
                    "query": query,
                    "reference_location": ref_location,
                    "message": f"Live intel search encountered an error ({e}). Use Google Search grounding for '{query}' near {ref_location} in {game_title}."
                }

        return {
            "status": "info",
            "game": game_title,
            "category": cat_norm,
            "query": query,
            "reference_location": ref_location,
            "message": f"Reference location resolved to '{ref_location}'. Querying {game_title} databases for '{query}'."
        }

    @dispatcher.register(
        name="record_copilot_observation",
        description="Records an in-game point of interest, landmark, quest clue, rumor, or tactical note into the Co-Pilot log for future reference and proactive prompting.",
        parameters={
            "type": "object",
            "properties": {
                "category": {
                    "type": "string",
                    "enum": ["landmark", "mission", "clue", "discovery", "intel", "warning"],
                    "description": "Category of the observation (e.g. landmark, clue, mission, discovery, intel, warning)."
                },
                "summary": {
                    "type": "string",
                    "description": "Concise summary of the landmark, clue, or observation (e.g. 'Cave behind waterfall may contain treasure chest', 'NPC mentioned smuggler hideout in Asteroid Belt B')."
                },
                "location": {
                    "type": "string",
                    "description": "In-game location, system, or area where observed (optional)."
                },
                "details": {
                    "type": "string",
                    "description": "Additional context or notes (optional)."
                }
            },
            "required": ["category", "summary"]
        }
    )
    def record_copilot_observation(
        category: str,
        summary: str,
        location: Optional[str] = None,
        details: Optional[str] = None
    ) -> dict:
        active_id = game_manager.data.get("active_profile")
        if not active_id:
            return {"success": False, "error": "No active game profile selected."}
        return game_manager.add_copilot_log_entry(
            game_id=active_id,
            summary=summary,
            category=category,
            location=location or "",
            details=details or ""
        )

    def _format_checklist_lines(raw_text: str) -> str:
        lines = []
        for ln in str(raw_text or "").splitlines():
            s = ln.strip()
            if not s:
                continue
            if re.match(r"^[-*]\s*\[[ xX]\]\s*", s):
                lines.append(re.sub(r"^[-*]\s*\[([ xX])\]\s*", lambda m: f"- [{'x' if m.group(1).lower() == 'x' else ' '}] ", s))
            else:
                s = re.sub(r"^[-*]\s+", "", s).strip()
                if s:
                    lines.append(f"- [ ] {s}")
        return "\n".join(lines)

    @dispatcher.register(
        name="update_game_scratchpad",
        description=(
            "Updates the player's HUD Notes tab / personal scratchpad with checkable bullet items "
            "(e.g. 'jot down...', 'add to my notes...', 'check off...', 'remove from notes...', or 'clear my notepad')."
        ),
        parameters={
            "type": "object",
            "properties": {
                "note": {
                    "type": "string",
                    "description": "The note text or substring to add, check, uncheck, remove, or replace."
                },
                "action": {
                    "type": "string",
                    "enum": ["append", "check", "uncheck", "remove", "replace", "clear"],
                    "description": "Action: 'append' (default), 'check', 'uncheck', 'remove', 'replace', or 'clear'."
                }
            },
            "required": ["note"]
        }
    )
    def update_game_scratchpad(note: str, action: str = "append") -> dict:
        active_id = game_manager.data.get("active_profile")
        if not active_id:
            return {"success": False, "error": "No active game profile selected."}
        profile = game_manager.get_profile(active_id)
        if not profile:
            return {"success": False, "error": "Profile not found."}

        act = (action or "append").lower().strip()
        needle = str(note or "").strip().lower()
        current_lines = [ln for ln in str(profile.get("scratchpad_raw") or "").splitlines() if ln.strip()]
        if act == "clear":
            profile["scratchpad_raw"] = ""
        elif act == "replace":
            profile["scratchpad_raw"] = _format_checklist_lines(note)
        elif act == "check":
            updated = []
            for ln in current_lines:
                if needle and needle in ln.lower():
                    body = re.sub(r"^[-*]\s*\[[ xX]\]\s*", "", ln).strip()
                    body = re.sub(r"^[-*]\s+", "", body).strip()
                    updated.append(f"- [x] {body}")
                else:
                    updated.append(ln)
            profile["scratchpad_raw"] = "\n".join(updated)
        elif act == "uncheck":
            updated = []
            for ln in current_lines:
                if needle and needle in ln.lower():
                    body = re.sub(r"^[-*]\s*\[[ xX]\]\s*", "", ln).strip()
                    body = re.sub(r"^[-*]\s+", "", body).strip()
                    updated.append(f"- [ ] {body}")
                else:
                    updated.append(ln)
            profile["scratchpad_raw"] = "\n".join(updated)
        elif act == "remove":
            kept = [ln for ln in current_lines if not (needle and needle in ln.lower())]
            profile["scratchpad_raw"] = "\n".join(kept)
        else:  # append
            formatted_new = _format_checklist_lines(note)
            if formatted_new:
                if current_lines:
                    profile["scratchpad_raw"] = "\n".join(current_lines) + "\n" + formatted_new
                else:
                    profile["scratchpad_raw"] = formatted_new
        game_manager._save_profiles(game_manager.data)
        if engine is not None and hasattr(engine, "notify"):
            try:
                engine.notify("scratchpad_updated", {
                    "game_id": active_id,
                    "scratchpad": profile.get("scratchpad_raw", ""),
                })
            except Exception:
                pass
        return {
            "success": True,
            "action": act,
            "scratchpad": profile.get("scratchpad_raw", "")
        }

    @dispatcher.register(
        name="get_game_scratchpad",
        description="Reads the active game profile's scratchpad notes, active quest lists, crafting materials, and personal game notes.",
        parameters={
            "type": "object",
            "properties": {
                "category": {
                    "type": "string",
                    "enum": ["all", "active_quests", "crafting_materials", "general_notes", "raw"],
                    "description": "Optional category of scratchpad notes to retrieve (default: 'all')."
                }
            }
        }
    )
    def get_game_scratchpad(category: str = "all") -> dict:
        active_id = game_manager.data.get("active_profile")
        if not active_id:
            return {"success": False, "error": "No active game profile selected."}
        profile = game_manager.get_profile(active_id)
        if not profile:
            return {"success": False, "error": "Profile not found."}

        raw = profile.get("scratchpad_raw", "")
        structured = profile.get("scratchpad", {})
        cat = (category or "all").lower().strip()
        plotter_summary = _get_active_plotter_route_summary(game_manager)
        if cat == "raw":
            out = {"game": profile.get("display_name", active_id), "scratchpad_raw": raw}
            if plotter_summary:
                out["active_plotter_route"] = plotter_summary
            return out
        elif cat in structured:
            out = {"game": profile.get("display_name", active_id), category: structured[cat]}
            if plotter_summary:
                out["active_plotter_route"] = plotter_summary
            return out
        out = {
            "game": profile.get("display_name", active_id),
            "scratchpad_raw": raw,
            "structured_notes": structured
        }
        if plotter_summary:
            out["active_plotter_route"] = plotter_summary
        return out

    @dispatcher.register(
        name="search_copilot_log",
        description="Searches historical co-pilot observations, landmarks, rumors, and tactical milestones logged for the active game.",
        parameters={
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "Search keyword or text to filter observations (optional)."
                },
                "category": {
                    "type": "string",
                    "enum": ["all", "landmark", "mission", "clue", "discovery", "intel", "warning"],
                    "description": "Optional category filter (e.g. landmark, clue, mission, intel, warning)."
                },
                "limit": {
                    "type": "integer",
                    "description": "Maximum number of recent matching entries to return (default: 10)."
                }
            }
        }
    )
    def search_copilot_log(query: Optional[str] = None, category: str = "all", limit: int = 10) -> dict:
        active_id = game_manager.data.get("active_profile")
        if not active_id:
            return {"success": False, "error": "No active game profile selected."}
        entries = game_manager.get_copilot_log(active_id)
        if not entries:
            return {"game": active_id, "entries": [], "count": 0, "message": "No co-pilot observations recorded yet."}

        filtered = entries
        cat = (category or "all").lower().strip()
        if cat != "all":
            filtered = [e for e in filtered if e.get("category", "").lower() == cat]

        if query:
            q = query.lower().strip()
            filtered = [
                e for e in filtered
                if q in str(e.get("summary", "")).lower()
                or q in str(e.get("location", "")).lower()
                or q in str(e.get("details", "")).lower()
            ]

        capped = filtered[-max(1, int(limit)):] if limit else filtered
        return {
            "game": active_id,
            "entries": capped,
            "total_matches": len(filtered),
            "returned_count": len(capped)
        }

    def _build_game_navigator(nav_cls):
        """Constructs a navigator enriched with merged module+profile map_controls, keybinds, and telemetry."""
        client = (
            getattr(engine, "genai_client", None)
            or getattr(engine, "client", None)
            or getattr(dispatcher, "genai_client", None)
        )
        model_endpoint = _resolve_tier2_game_model(engine)
        active_id = ""
        target_process = ""
        game_name = ""
        merged_map_controls: Dict[str, Any] = {}
        keybinds: Dict[str, Any] = {}
        tel_adapter = None
        mod = None
        prof = None
        if game_manager:
            active_id = game_manager.data.get("active_profile", "")
            prof = game_manager.get_profile(active_id) if active_id else None
            tel_adapter = getattr(game_manager, "active_telemetry_adapter", None) or getattr(game_manager, "ed_watcher", None)
            try:
                from core.game_modules import get_module_for_game
                mod = get_module_for_game(active_id, profile=prof) if active_id else None
                if isinstance(mod, dict) and isinstance(mod.get("map_controls"), dict):
                    merged_map_controls.update(mod["map_controls"])
            except Exception:
                pass
            if prof:
                game_name = prof.get("display_name") or active_id
                if isinstance(prof.get("map_controls"), dict):
                    merged_map_controls.update(prof["map_controls"])
                if isinstance(prof.get("keybinds"), dict):
                    keybinds = prof["keybinds"]
            from core.game_nav import resolve_preferred_game_process
            target_process = resolve_preferred_game_process(prof, mod)
        return active_id, nav_cls(
            client=client,
            model_endpoint=model_endpoint,
            target_process=target_process,
            map_controls=merged_map_controls or None,
            game_name=game_name,
            keybinds=keybinds,
            telemetry_adapter=tel_adapter,
        )

    @dispatcher.register(
        name="pan_and_mark_map_location",
        description="Opens the in-game world map, pans the canvas if necessary, locates a landmark/boss visually, and sets a destination waypoint.",
        parameters={
            "type": "object",
            "properties": {
                "landmark": {
                    "type": "string",
                    "description": "Name or visual description of the destination (e.g., 'Legendary Bear Mount', 'Kweiden Outpost')."
                },
                "general_direction": {
                    "type": "string",
                    "enum": ["north", "south", "east", "west", "northeast", "northwest", "southeast", "southwest"],
                    "description": "Optional initial direction to pan the map viewport if known."
                }
            },
            "required": ["landmark"]
        }
    )
    def pan_and_mark_map_location(landmark: str, general_direction: Optional[str] = None) -> dict:
        from core.game_nav import GameNavigator
        active_id, nav = _build_game_navigator(GameNavigator)
        if active_id and game_manager:
            if hasattr(game_manager, "get_input_mode") and game_manager.get_input_mode(active_id) == "spotter_only":
                return nav.spot_and_guide_map_location(landmark_description=landmark)
            nav_mode = game_manager.get_navigation_mode(active_id)
            if nav_mode == "co_pilot_spotter":
                return nav.spot_and_guide_map_location(landmark_description=landmark)
            elif nav_mode == "search_bar":
                return nav.search_and_route_destination(destination_name=landmark)
            elif nav_mode == "controller":
                return nav.pan_and_place_marker(landmark, general_direction, use_gamepad=True)
            elif nav_mode == "mouse_keyboard":
                return nav.pan_and_place_marker(landmark, general_direction, use_gamepad=False)
        return nav.pan_and_place_marker(landmark, general_direction)

    @dispatcher.register(
        name="pan_game_map",
        description="Pans the in-game world map viewport toward a cardinal direction (e.g. north, south, east, west) using relative mouse dragging or gamepad stick.",
        parameters={
            "type": "object",
            "properties": {
                "direction": {
                    "type": "string",
                    "enum": ["north", "south", "east", "west", "northeast", "northwest", "southeast", "southwest"],
                    "description": "Cardinal direction to pan the map viewport."
                },
                "distance": {
                    "type": "integer",
                    "description": "Distance in pixels or drag magnitude (default: 350)."
                }
            },
            "required": ["direction"]
        }
    )
    def pan_game_map(direction: str, distance: int = 350) -> dict:
        active_id = game_manager.data.get("active_profile", "") if game_manager else ""
        if active_id and hasattr(game_manager, "get_input_mode") and game_manager.get_input_mode(active_id) == "spotter_only":
            return {
                "status": "blocked_by_spotter_only",
                "message": "Map panning inputs are disabled in Spotter-Only (Anti-Cheat Safe) mode.",
            }
        from core.game_nav import GameNavigator
        client = (
            getattr(engine, "genai_client", None)
            or getattr(engine, "client", None)
            or getattr(dispatcher, "genai_client", None)
        )
        model_endpoint = _resolve_tier2_game_model(engine)
        target_process = ""
        map_controls = None
        if game_manager:
            active_id = game_manager.data.get("active_profile", "")
            prof = game_manager.get_profile(active_id) if active_id else None
            if prof:
                target_process = prof.get("process_name") or prof.get("display_name") or ""
                map_controls = prof.get("map_controls")
        nav = GameNavigator(client=client, model_endpoint=model_endpoint, target_process=target_process, map_controls=map_controls)
        nav.pan_map(direction=direction, distance=distance)
        return {"status": "success", "direction": direction, "distance": distance}

    @dispatcher.register(
        name="place_map_marker",
        description="Places a destination waypoint marker on the in-game world map at specific screen coordinates or at the current cursor position.",
        parameters={
            "type": "object",
            "properties": {
                "x": {
                    "type": "integer",
                    "description": "Optional X screen coordinate (in pixels). If omitted, clicks at current cursor position."
                },
                "y": {
                    "type": "integer",
                    "description": "Optional Y screen coordinate (in pixels). If omitted, clicks at current cursor position."
                }
            }
        }
    )
    def place_map_marker(x: Optional[int] = None, y: Optional[int] = None) -> dict:
        active_id = game_manager.data.get("active_profile", "") if game_manager else ""
        if active_id and hasattr(game_manager, "get_input_mode") and game_manager.get_input_mode(active_id) == "spotter_only":
            return {
                "status": "blocked_by_spotter_only",
                "message": "Synthetic mouse clicks are disabled in Spotter-Only (Anti-Cheat Safe) mode.",
            }
        from tools.os_controls import move_mouse_absolute, click_mouse_button
        ctrl = {}
        if game_manager:
            active_id = game_manager.data.get("active_profile", "")
            prof = game_manager.get_profile(active_id) if active_id else None
            if prof:
                ctrl = prof.get("map_controls") or {}
        marker_method = ctrl.get("marker_method")
        btn = "left" if marker_method == "left_click" else "right"
        if x is not None and y is not None:
            move_mouse_absolute(int(x), int(y))
            time.sleep(0.1)
        click_mouse_button(btn, hold_duration=0.08)
        return {"status": "success", "placed_at": [x, y] if x is not None and y is not None else "cursor_pos", "button": btn}

    @dispatcher.register(
        name="center_map_on_player",
        description="Snaps or centers the in-game world map back to the player character or origin.",
        parameters={
            "type": "object",
            "properties": {}
        }
    )
    def center_map_on_player() -> dict:
        active_id = game_manager.data.get("active_profile", "") if game_manager else ""
        if active_id and hasattr(game_manager, "get_input_mode") and game_manager.get_input_mode(active_id) == "spotter_only":
            return {
                "status": "blocked_by_spotter_only",
                "message": "Synthetic keystrokes are disabled in Spotter-Only (Anti-Cheat Safe) mode.",
            }
        from tools.os_controls import pulse_key
        ctrl = {}
        if game_manager:
            active_id = game_manager.data.get("active_profile", "")
            prof = game_manager.get_profile(active_id) if active_id else None
            if prof:
                ctrl = prof.get("map_controls") or {}
        center_key = ctrl.get("center_player_key", "r")
        pulse_key(center_key)
        return {"status": "success", "key": center_key, "message": f"Centered map using key '{center_key}'."}

    @dispatcher.register(
        name="spot_and_guide_map_landmark",
        description="Co-Pilot Guided Spotter mode: Observes the in-game world map via computer vision, locates destination bearings or landmarks, and returns spoken guidance for the player without artificial cursor movement.",
        parameters={
            "type": "object",
            "properties": {
                "landmark": {
                    "type": "string",
                    "description": "Name or visual description of the destination (e.g. 'Silver Wolf Mountain', 'Kweiden Outpost')."
                }
            },
            "required": ["landmark"]
        }
    )
    def spot_and_guide_map_landmark(landmark: str) -> dict:
        from core.game_nav import UniversalGameNavigator
        client = (
            getattr(engine, "genai_client", None)
            or getattr(engine, "client", None)
            or getattr(dispatcher, "genai_client", None)
        )
        model_endpoint = _resolve_tier2_game_model(engine)
        target_process = ""
        map_controls = None
        if game_manager:
            active_id = game_manager.data.get("active_profile", "")
            prof = game_manager.get_profile(active_id) if active_id else None
            if prof:
                target_process = prof.get("process_name") or prof.get("display_name") or ""
                map_controls = prof.get("map_controls")
        nav = UniversalGameNavigator(client=client, model_endpoint=model_endpoint, target_process=target_process, map_controls=map_controls)
        return nav.spot_and_guide_map_location(landmark_description=landmark)

    def _resolve_known_poi_destination(raw_name: str, profile: Optional[dict], tel_adapter: Any) -> Tuple[str, Optional[str]]:
        """
        Resolves a named asset/POI alias (e.g. mobile base, carrier, station, saved camp)
        to its parent routable map system/region using live tracked_pois, saved known_pois,
        and recent copilot_log discoveries (100% game-agnostic).
        Returns `(resolved_destination, matched_poi_label_or_None)`.
        """
        q = str(raw_name or "").strip().lower()
        if not q:
            return raw_name, None

        # 0a) Resolve directly against active MissionTracker (if already initialized) before POI/log fallbacks
        tracker = getattr(game_manager, "ed_mission_tracker", None) if game_manager is not None else None
        if tracker is None and engine is not None:
            active_exts = getattr(getattr(engine, "game_engine", None), "active_extensions", None)
            if isinstance(active_exts, dict):
                for _ext in active_exts.values():
                    _mt = getattr(_ext, "mission_tracker", None)
                    if _mt is not None:
                        tracker = _mt
                        break
        if tracker is not None and hasattr(tracker, "resolve_destination_query"):
            try:
                _st = (tel_adapter.get_state() or {}) if (tel_adapter is not None and hasattr(tel_adapter, "get_state")) else {}
                _cur_sys = str(_st.get("star_system") or "").strip() if isinstance(_st, dict) else ""
                _cur_stn = str(_st.get("station") or _st.get("settlement") or "").strip() if isinstance(_st, dict) else ""
                m_res = tracker.resolve_destination_query(raw_name, current_system=_cur_sys, current_station=_cur_stn)
                if isinstance(m_res, tuple) and len(m_res) == 2 and m_res[0]:
                    return str(m_res[0]), m_res[1]
            except Exception:
                pass

        candidates: List[Dict[str, Any]] = []
        # 0) Include typed in-session locations captured from intel/telemetry (Port/Settlement/Carrier -> Sector)
        if game_manager and hasattr(game_manager, "get_session_locations"):
            try:
                for loc_item in game_manager.get_session_locations():
                    if isinstance(loc_item, dict) and loc_item.get("name") and loc_item.get("sector"):
                        candidates.append({
                            "id": loc_item["name"],
                            "name": loc_item["name"],
                            "kind": loc_item.get("kind", "Port/Settlement"),
                            "callsign": "",
                            "system": loc_item["sector"],
                            "aliases": [],
                            "updated_at": float(loc_item.get("updated_at") or 0.0),
                            "_priority": 2,
                        })
            except Exception:
                pass
        # Gather saved known_pois first (manual/voice overrides beat stale telemetry on tie or newer timestamp)
        if isinstance(profile, dict) and isinstance(profile.get("known_pois"), dict):
            for pid, pinfo in profile["known_pois"].items():
                if isinstance(pinfo, dict) and (pinfo.get("system") or pinfo.get("location")):
                    candidates.append({
                        "id": pid,
                        "name": pinfo.get("name") or pid,
                        "callsign": pinfo.get("callsign", ""),
                        "system": pinfo.get("system") or pinfo.get("location"),
                        "aliases": pinfo.get("aliases") or [],
                        "notes": str(pinfo.get("notes") or "").strip(),
                        "updated_at": float(pinfo.get("updated_at") or 0.0),
                        "_priority": 1,
                    })
        if tel_adapter is not None and hasattr(tel_adapter, "get_state"):
            try:
                t_pois = (tel_adapter.get_state() or {}).get("tracked_pois")
                if isinstance(t_pois, dict):
                    for pid, pinfo in t_pois.items():
                        if isinstance(pinfo, dict) and pinfo.get("system"):
                            candidates.append({
                                "id": pid,
                                **pinfo,
                                "updated_at": float(pinfo.get("updated_at") or 0.0),
                                "_priority": 0,
                            })
            except Exception:
                pass
        # Sort by newest timestamp first; on tie, explicit saved/voice POI wins over telemetry
        candidates.sort(key=lambda c: (float(c.get("updated_at") or 0.0), int(c.get("_priority") or 0)), reverse=True)

        exact_matches: List[Dict[str, Any]] = []
        fuzzy_matches: List[Dict[str, Any]] = []
        seen_keys = set()
        for c in candidates:
            sys_target = str(c.get("system") or "").strip()
            if not sys_target or sys_target.lower() == "unknown":
                continue
            dedup_key = (
                str(c.get("entity_id") or "").strip()
                or str(c.get("name") or c.get("id") or "").strip().lower()
            )
            if dedup_key in seen_keys:
                continue
            name_low = str(c.get("name") or "").strip().lower()
            call_low = str(c.get("callsign") or "").strip().lower()
            id_low = str(c.get("id") or "").strip().lower().replace("_", " ")
            aliases_low = [str(a).strip().lower() for a in (c.get("aliases") or []) if str(a).strip()]
            notes_low = str(c.get("notes") or "").strip().lower()
            tokens = [t for t in ([name_low, call_low, id_low] + aliases_low) if t]

            # Specific unique match (by exact site name, callsign, or numbered alias like "construction site #2")
            specific_tokens = [t for t in (name_low, call_low) if t] + [
                a for a in aliases_low if re.search(r"#?\d+$", a)
            ]
            if any(q == t or (len(q) >= 4 and (q in t or t in q)) for t in specific_tokens):
                seen_keys.add(dedup_key)
                exact_matches.append(c)
            elif any(q == t or (len(q) >= 4 and (q in t or t in q)) for t in tokens):
                seen_keys.add(dedup_key)
                fuzzy_matches.append(c)
            elif notes_low:
                # Match descriptive queries like "our CMM Composites station" against saved POI notes/aliases
                _stop = {
                    "the", "our", "my", "this", "that", "for", "from", "back", "with",
                    "station", "base", "place", "location", "system", "sector", "region",
                    "port", "settlement", "outpost", "planet", "site", "poi", "spot", "hub",
                }
                q_words = [w for w in re.findall(r"[a-z0-9]{3,}", q) if w not in _stop]
                haystack = " ".join([name_low, notes_low] + aliases_low)
                if (len(q) >= 4 and (q in notes_low or notes_low in q)) or (
                    q_words and all(w in haystack for w in q_words)
                ):
                    seen_keys.add(dedup_key)
                    fuzzy_matches.append(c)

        if len(exact_matches) == 1:
            c = exact_matches[0]
            return str(c.get("system") or "").strip(), str(c.get("name") or c.get("id") or raw_name)

        all_hits = exact_matches if exact_matches else fuzzy_matches
        if len(all_hits) == 1:
            c = all_hits[0]
            return str(c.get("system") or "").strip(), str(c.get("name") or c.get("id") or raw_name)
        if len(all_hits) > 1:
            # Ambiguous generic query (e.g., "our construction site" when 2+ active construction sites exist)
            return "__AMBIGUOUS_POI__", [
                {
                    "number": c.get("site_number") or idx,
                    "name": str(c.get("name") or c.get("id") or "Site"),
                    "system": str(c.get("system") or ""),
                }
                for idx, c in enumerate(all_hits, 1)
            ]

        # Protect exact known star system names from being remapped by fuzzy POI or log matching
        if any(str(c.get("system") or "").strip().lower() == q for c in candidates):
            return raw_name, None

        # Fallback 1: Phonetic / fuzzy SequenceMatcher match against known Ports/Settlements/POIs
        # (catches STT spellings like "Cheers Follies" -> "Chios' Folly" -> Sector "30 Serpentis")
        if len(q) >= 4 and candidates:
            from difflib import SequenceMatcher
            q_norm = re.sub(r"[^a-z0-9\s]+", "", q).strip()
            best_score = 0.0
            best_cand = None
            for c in candidates:
                sys_target = str(c.get("system") or "").strip()
                if not sys_target or sys_target.lower() == "unknown":
                    continue
                cname = re.sub(r"[^a-z0-9\s]+", "", str(c.get("name") or "").lower()).strip()
                if not cname:
                    continue
                score = SequenceMatcher(None, q_norm, cname).ratio()
                if q_norm and cname and q_norm[0] == cname[0]:
                    score += 0.05
                if score > best_score:
                    best_score = score
                    best_cand = c
            if best_cand is not None and best_score >= 0.65:
                return str(best_cand.get("system") or "").strip(), str(best_cand.get("name") or raw_name)

        # Fallback 2: scan recent copilot_log entries for matching POI name + recorded parent system
        # Restricted to landmark/POI/discovery categories so mission/route logs (e.g. Target: Sothis at Robigo)
        # never hijack a destination star system name to the mission's origin location.
        if isinstance(profile, dict) and isinstance(profile.get("copilot_log"), list):
            _poi_log_cats = {"", "poi", "landmark", "discovery", "location", "station", "settlement"}
            _mission_prefixes = (
                "accepted mission",
                "completed mission",
                "redirected mission",
                "failed mission",
                "abandoned mission",
            )
            for entry in reversed(profile["copilot_log"][-120:]):
                if not isinstance(entry, dict):
                    continue
                cat = str(entry.get("category") or "").strip().lower()
                if cat not in _poi_log_cats:
                    continue
                summary = str(entry.get("summary") or "").lower()
                if summary.startswith(_mission_prefixes) or "| target:" in summary:
                    continue
                details_low = str(entry.get("details") or "").lower()
                if f'"destinationsystem":"{q}"' in details_low or f'"destinationsystem": "{q}"' in details_low:
                    continue
                loc = str(entry.get("location") or "").strip()
                if q in summary and loc and loc.lower() != "unknown":
                    parent_sys = loc.split(",")[0].strip()
                    if parent_sys and parent_sys.lower() != q:
                        return parent_sys, raw_name

        return raw_name, None

    @dispatcher.register(
        name="search_and_route_destination",
        description=(
            "Search Bar Navigation (Keyboard & Mouse): Opens the in-game navigation map, pastes the destination "
            "into the search bar, and plots the course. Automatically resolves remembered POIs/assets "
            "(saved in known_pois or live telemetry tracked_pois) to their parent routable map system/region."
        ),
        parameters={
            "type": "object",
            "properties": {
                "destination_name": {
                    "type": "string",
                    "description": "Star system, sector, region, or tracked POI name to search and plot."
                }
            },
            "required": ["destination_name"]
        }
    )
    def search_and_route_destination(destination_name: str) -> dict:
        active_id = game_manager.data.get("active_profile", "") if game_manager else ""
        if active_id and hasattr(game_manager, "get_input_mode") and game_manager.get_input_mode(active_id) == "spotter_only":
            return {
                "status": "blocked_by_spotter_only",
                "message": "Synthetic search-bar typing is disabled in Spotter-Only (Anti-Cheat Safe) mode.",
            }
        from core.game_nav import GameNavigator
        nav_gid, nav = _build_game_navigator(GameNavigator)
        profile = game_manager.get_profile(nav_gid) if (game_manager and nav_gid) else None

        # Check saved Game Bookmarks (in-game slots) first when keyboard bookmark nav is enabled
        kb_bm_enabled = bool(
            (((getattr(nav, "map_controls", None) or {}).get("bookmarks") or {}).get("keyboard_navigation") or {}).get("enabled")
        )
        matched_gb = None
        if kb_bm_enabled and game_manager and hasattr(game_manager, "resolve_game_bookmark_query"):
            try:
                matched_gb = game_manager.resolve_game_bookmark_query(nav_gid or active_id, destination_name)
            except Exception:
                matched_gb = None
        if matched_gb:
            res = nav.route_to_map_bookmark(
                bookmark_number=int(matched_gb.get("slot") or 1),
                category=str(matched_gb.get("category") or ""),
                bookmark_label=str(matched_gb.get("preferred_name") or ""),
                in_game_name=str(matched_gb.get("in_game_name") or ""),
            )
            if isinstance(res, dict):
                res["matched_game_bookmark"] = matched_gb
            if isinstance(res, dict) and res.get("status") in ("success", "verified_done", "routed"):
                dest_sys = str(res.get("destination") or matched_gb.get("in_game_name") or matched_gb.get("preferred_name") or "").strip()
                ed_pl = getattr(game_manager, "ed_plotter", None) if game_manager else None
                if ed_pl is not None and hasattr(ed_pl, "handle_in_game_route_plotted"):
                    try:
                        ed_pl.handle_in_game_route_plotted(
                            destination_system=dest_sys,
                            clear_unrelated_active=True,
                        )
                    except Exception:
                        pass
                try:
                    tel = getattr(nav, "telemetry_adapter", None)
                    st = (tel.get_state() or {}) if (tel is not None and hasattr(tel, "get_state")) else {}
                    trig_mgr = getattr(engine, "game_trigger_manager", None) if engine else None
                    if st.get("docked") and trig_mgr is not None and hasattr(trig_mgr, "evaluate_event"):
                        trig_mgr.evaluate_event(
                            nav_gid or active_id,
                            "RoutePlotted",
                            {
                                "event": "RoutePlotted",
                                "destination_system": dest_sys,
                                "destination_station": str(matched_gb.get("preferred_name") or ""),
                            },
                            st,
                        )
                except Exception:
                    pass
            return res

        resolved_dest, matched_poi = _resolve_known_poi_destination(
            destination_name, profile, getattr(nav, "telemetry_adapter", None)
        )
        if resolved_dest == "__AMBIGUOUS_POI__" and isinstance(matched_poi, list):
            choices_str = ", ".join(
                f"#{m['number']} {m['name']} ({m['system']})" for m in matched_poi
            )
            return {
                "status": "needs_clarification",
                "ambiguous_pois": matched_poi,
                "message": (
                    f"Multiple active POIs match '{destination_name}': {choices_str}. "
                    f"Ask the player which one they would like to route to."
                ),
            }
        res = nav.search_and_route_destination(destination_name=resolved_dest)
        if matched_poi and isinstance(res, dict):
            res["resolved_from_poi"] = matched_poi
            res["resolved_system"] = resolved_dest
            res["message"] = f"Resolved '{matched_poi}' -> '{resolved_dest}'. " + str(res.get("message") or "")
        # Prune completed plotter routes and clear any unrelated active route when explicitly routing in-game
        if isinstance(res, dict) and res.get("status") in ("success", "verified_done", "routed"):
            ed_pl = getattr(game_manager, "ed_plotter", None) if game_manager else None
            if ed_pl is not None and hasattr(ed_pl, "handle_in_game_route_plotted"):
                try:
                    ed_pl.handle_in_game_route_plotted(
                        destination_system=str(resolved_dest or "").strip(),
                        clear_unrelated_active=True,
                    )
                except Exception:
                    pass
        # Emit RoutePlotted trigger when plotting a route while docked (covers single-jump routes where NavRoute.json may not update)
        try:
            tel = getattr(nav, "telemetry_adapter", None)
            st = (tel.get_state() or {}) if (tel is not None and hasattr(tel, "get_state")) else {}
            trig_mgr = getattr(engine, "game_trigger_manager", None) if engine else None
            if (
                isinstance(res, dict)
                and res.get("status") in ("success", "verified_done", "routed")
                and st.get("docked")
                and trig_mgr is not None
                and hasattr(trig_mgr, "evaluate_event")
            ):
                trig_mgr.evaluate_event(
                    nav_gid or active_id,
                    "RoutePlotted",
                    {
                        "event": "RoutePlotted",
                        "destination_system": str(resolved_dest or "").strip(),
                        "destination_station": str(matched_poi or "").strip() if isinstance(matched_poi, str) else "",
                    },
                    st,
                )
        except Exception:
            pass
        return res

    @dispatcher.register(
        name="route_to_map_bookmark",
        description=(
            "Plots a route using the active game's in-game Bookmarks panel. "
            "Players can route either by Preferred Name of a saved Game Bookmark "
            "(e.g. bookmark_name='my home system' or 'Lone Wolf'), OR by category and slot number "
            "(e.g. 'Bookmark 2' defaults to Favorites; 'System Bookmark 3' selects Systems #3)."
        ),
        parameters={
            "type": "object",
            "properties": {
                "bookmark_number": {
                    "type": "integer",
                    "description": "Optional 1-indexed bookmark number from top of the category list (e.g. 1, 2, 3)."
                },
                "category": {
                    "type": "string",
                    "description": "Optional bookmark category name (e.g. 'favorites', 'systems', 'bodies', 'stations', 'settlements', 'squadron_systems'). Leave empty to use the default category."
                },
                "bookmark_name": {
                    "type": "string",
                    "description": "Optional Preferred Name or in-game name of a saved Game Bookmark (e.g. 'Home System', 'Lone Wolf', 'Boewnst KS-S C20-959')."
                }
            },
            "required": []
        }
    )
    def route_to_map_bookmark(
        bookmark_number: Optional[int] = None,
        category: str = "",
        bookmark_name: str = "",
    ) -> dict:
        active_id = game_manager.data.get("active_profile", "") if game_manager else ""
        if active_id and hasattr(game_manager, "get_input_mode") and game_manager.get_input_mode(active_id) == "spotter_only":
            return {
                "status": "blocked_by_spotter_only",
                "message": "Synthetic map bookmark inputs are disabled in Spotter-Only (Anti-Cheat Safe) mode.",
            }
        from core.game_nav import GameNavigator
        nav_gid, nav = _build_game_navigator(GameNavigator)
        gid = nav_gid or active_id
        resolved_slot = bookmark_number
        resolved_cat = category
        bm_label = ""
        bm_ign = ""
        if bookmark_name and str(bookmark_name).strip():
            matched = (
                game_manager.resolve_game_bookmark_query(gid, bookmark_name)
                if (game_manager and hasattr(game_manager, "resolve_game_bookmark_query"))
                else None
            )
            if not matched:
                return {
                    "status": "not_found",
                    "bookmark_name": bookmark_name,
                    "message": f"No saved Game Bookmark matched '{bookmark_name}'.",
                }
            resolved_slot = int(matched.get("slot") or 1)
            resolved_cat = str(matched.get("category") or "")
            bm_label = str(matched.get("preferred_name") or "")
            bm_ign = str(matched.get("in_game_name") or "")
        elif resolved_slot is not None:
            try:
                slot_int = max(1, int(resolved_slot))
            except (TypeError, ValueError):
                return {"status": "error", "message": f"Invalid bookmark number: {resolved_slot!r}."}
            resolved_slot = slot_int
            if game_manager and hasattr(game_manager, "get_game_bookmarks"):
                try:
                    norm_cat = (
                        game_manager.normalize_game_bookmark_category(gid, resolved_cat)
                        if hasattr(game_manager, "normalize_game_bookmark_category")
                        else str(resolved_cat or "").strip().lower()
                    )
                    for bm in game_manager.get_game_bookmarks(gid):
                        if bm.get("category") == norm_cat and int(bm.get("slot") or 0) == slot_int:
                            bm_label = str(bm.get("preferred_name") or "")
                            bm_ign = str(bm.get("in_game_name") or "")
                            break
                except Exception:
                    pass
        else:
            return {
                "status": "error",
                "message": "Provide either bookmark_name or bookmark_number.",
            }

        res = nav.route_to_map_bookmark(
            bookmark_number=int(resolved_slot),
            category=resolved_cat,
            bookmark_label=bm_label,
            in_game_name=bm_ign,
        )
        if isinstance(res, dict) and res.get("status") in ("success", "verified_done", "routed"):
            ed_pl = getattr(game_manager, "ed_plotter", None) if game_manager else None
            if ed_pl is not None and hasattr(ed_pl, "handle_in_game_route_plotted"):
                try:
                    dest_sys = str(res.get("resolved_system") or res.get("destination") or res.get("target") or "").strip()
                    ed_pl.handle_in_game_route_plotted(
                        destination_system=dest_sys,
                        clear_unrelated_active=True,
                    )
                except Exception:
                    pass
        return res

    @dispatcher.register(
        name="remember_game_poi",
        description=(
            "Saves or updates a remembered Point of Interest, station, home base, mobile asset, or landmark "
            "and its parent routable map system/region in the active game profile (e.g. 'remember this location', "
            "'save this station for CMM composites', 'update the carrier location to X', 'remember my home base is in Y'). "
            "If name or location is omitted, automatically pulls the player's exact current station/landmark and "
            "system/region from live telemetry. Updates matching existing POIs in-place and overrides stale telemetry."
        ),
        parameters={
            "type": "object",
            "properties": {
                "name": {
                    "type": "string",
                    "description": "Optional name or alias of the POI, station, base, or asset. Omit to auto-fill from current live telemetry."
                },
                "location": {
                    "type": "string",
                    "description": "Optional parent routable map system, sector, or region name. Omit to auto-fill from current live telemetry."
                },
                "aliases": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Optional alternate nicknames, callsigns, or short tags for this POI (e.g. ['CMM station'])."
                },
                "notes": {
                    "type": "string",
                    "description": "Optional short note about why this location matters (e.g. 'CMM Composites source', 'Frequent trade stop')."
                }
            },
            "required": []
        }
    )
    def remember_game_poi(
        name: str = "",
        location: str = "",
        aliases: Optional[list] = None,
        notes: Optional[str] = None,
    ) -> dict:
        if not game_manager:
            return {"status": "error", "message": "Game manager unavailable."}
        active_id = game_manager.data.get("active_profile", "")
        if not active_id or not game_manager.get_profile(active_id):
            return {"status": "error", "message": "No active game profile selected."}

        clean_name = str(name or "").strip()
        clean_loc = str(location or "").strip()
        if (not clean_name or not clean_loc) and hasattr(game_manager, "get_current_telemetry_location"):
            tel_landmark, tel_system = game_manager.get_current_telemetry_location(active_id)
            if not clean_name and tel_landmark:
                clean_name = tel_landmark
            if not clean_loc and tel_system:
                clean_loc = tel_system
        if not clean_name and clean_loc:
            clean_name = clean_loc
        if not clean_name or not clean_loc:
            return {
                "status": "error",
                "message": "Could not determine current location from live telemetry. Please specify the POI name and system/region.",
            }

        res = game_manager.save_poi(
            game_id=active_id,
            name=clean_name,
            location=clean_loc,
            aliases=aliases,
            source="voice",
            notes=notes,
        )
        if not res.get("success"):
            return {"status": "error", "message": res.get("error") or "Failed to save POI."}
        saved = res.get("poi") or {}
        saved_name = saved.get("name") or clean_name
        saved_loc = saved.get("system") or clean_loc
        saved_notes = str(saved.get("notes") or "").strip()
        note_suffix = f" ({saved_notes})" if saved_notes else ""
        return {
            "status": "success",
            "poi": saved_name,
            "location": saved_loc,
            "notes": saved_notes,
            "message": f"Saved '{saved_name}' in '{saved_loc}'{note_suffix}.",
        }

    @dispatcher.register(
        name="query_player_profile",
        description=(
            "Queries the player's full, untruncated local game profile index (auto-indexed from local saves/journals, 0ms, $0.00). "
            "Use whenever the player asks about their own fleet/ships/vehicles ('Where is my Python?'), "
            "materials/inventory ('How much Arsenic do I have?'), engineers/crafters ('Is Felicity Farseer Grade 5?'), "
            "stored modules, active loadout/engineering, carrier, ranks, or reputation."
        ),
        parameters={
            "type": "object",
            "properties": {
                "category": {
                    "type": "string",
                    "description": "Category to query: 'fleet' (or 'ships'), 'materials', 'engineers', 'loadout', 'stored_modules', 'carrier', 'reputation', 'overview', or 'all'."
                },
                "query": {
                    "type": "string",
                    "description": "Optional search filter (e.g. 'Python', 'Arsenic', 'Farseer', 'FSD', 'Robigo'). Leave empty to list the category."
                }
            },
            "required": ["category"]
        }
    )
    def query_player_profile(category: str = "overview", query: str = "") -> dict:
        if not game_manager or not hasattr(game_manager, "query_local_player_profile"):
            return {"status": "error", "message": "Local profile index unavailable."}
        active_id = game_manager.data.get("active_profile", "")
        if not active_id:
            return {"status": "error", "message": "No active game profile selected."}
        return game_manager.query_local_player_profile(active_id, category=category, query=query)

    @dispatcher.register(
        name="recall_game_memory",
        description=(
            "Search stored cross-session game memories (up to 500 entries) for older ships, "
            "temporary locations/POIs, NPCs, rivalries, or preferences not in the immediate prompt baseline."
        ),
        parameters={
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "Keywords to search (e.g., ship name, system, faction, construction site). Leave empty for pinned/recent."
                },
                "category": {
                    "type": "string",
                    "description": "Optional category filter: allegiance, npc, preference, playstyle, rivalry, lore, asset, poi, general."
                },
                "limit": {
                    "type": "integer",
                    "description": "Maximum matches to return (1-50, default 15)."
                }
            }
        }
    )
    def recall_game_memory(query: str = "", category: str = "", limit: int = 15) -> dict:
        if not game_manager or not hasattr(game_manager, "search_game_memories"):
            return {"status": "error", "message": "Game memory search unavailable."}
        active_id = game_manager.data.get("active_profile", "")
        if not active_id:
            return {"status": "error", "message": "No active game profile selected."}
        return game_manager.search_game_memories(active_id, query=query, category=category, limit=limit)

    @dispatcher.register(
        name="assist_game_navigation",
        description="Autonomous closed-loop vision navigation. Iteratively reads on-screen HUD prompts, zooms, pans, visually identifies target landmark or quest objective, and verifies waypoint marker placement.",
        parameters={
            "type": "object",
            "properties": {
                "target_description": {
                    "type": "string",
                    "description": "The destination, landmark, quest objective, or point of interest to navigate to."
                },
                "web_context": {
                    "type": "string",
                    "description": "Optional background hints or directions."
                }
            },
            "required": ["target_description"]
        }
    )
    def assist_game_navigation(target_description: str, web_context: str = "") -> dict:
        from core.game_nav import UniversalGameNavigator
        active_id, nav = _build_game_navigator(UniversalGameNavigator)
        nav_mode = game_manager.get_navigation_mode(active_id) if (game_manager and active_id) else "controller"
        if game_manager and active_id and hasattr(game_manager, "get_input_mode") and game_manager.get_input_mode(active_id) == "spotter_only":
            return nav.spot_and_guide_map_location(landmark_description=target_description)
        if nav_mode == "co_pilot_spotter":
            return nav.spot_and_guide_map_location(landmark_description=target_description)
        elif nav_mode == "search_bar":
            return nav.search_and_route_destination(destination_name=target_description)
        return nav.run_vision_navigation_loop(target_description=target_description, web_context=web_context)

    @dispatcher.register(
        name="launch_game_companion_app",
        description="Launches a 3rd-party companion/helper program linked to the active game profile (e.g. EDMC, EDDiscovery, SRV Survey, EDCoPilot, Little Navmap). Safe to use in both Autonomous and Spotter-Only modes.",
        parameters={
            "type": "object",
            "properties": {
                "app_name": {
                    "type": "string",
                    "description": "Display name, ID, or executable name of the linked 3rd-party companion program to start."
                }
            },
            "required": ["app_name"]
        }
    )
    def launch_game_companion_app(app_name: str) -> dict:
        if not game_manager or not hasattr(game_manager, "launch_companion_app"):
            return {"success": False, "error": "Game manager unavailable."}
        return game_manager.launch_companion_app(app_name)

    @dispatcher.register(
        name="calibrate_hud_bars",
        description="Captures the current live gameplay screen immediately (without Alt+Tabbing) and auto-calibrates HUD vital/resource bar positions (health, stamina, mana, shield, etc.) for the active game's exact resolution and aspect ratio. Call this whenever the player says 'calibrate my HUD', 'calibrate HUD bars', or 'detect my health bar'. 100% read-only and safe in both Autonomous and Spotter-Only modes.",
        parameters={
            "type": "object",
            "properties": {},
            "required": []
        }
    )
    def calibrate_hud_bars() -> dict:
        if not game_manager:
            return {"success": False, "error": "Game manager unavailable."}
        active_id = game_manager.data.get("active_profile", "")
        if not active_id:
            return {"success": False, "error": "No active game profile selected."}
        client = (
            getattr(engine, "genai_client", None)
            or getattr(engine, "client", None)
            or getattr(dispatcher, "genai_client", None)
        )
        if not client:
            return {"success": False, "error": "Gemini vision client unavailable."}
        from core.telemetry.providers.vision_hud_provider import calibrate_and_persist_game_hud
        model_endpoint = _resolve_tier2_game_model(engine)
        tel_svc = getattr(engine, "telemetry_service", None) if engine else None
        return calibrate_and_persist_game_hud(
            game_id=active_id,
            game_manager=game_manager,
            genai_client=client,
            model_endpoint=model_endpoint,
            telemetry_service=tel_svc,
            focus_game=False,
            countdown_sec=0.0,
        )

    @dispatcher.register(
        name="click_game_ui_element",
        description=(
            "Captures the active game screen, visually locates a specific UI button, menu item, or label "
            "(e.g. 'Auto Launch', 'Starport Services', 'Confirm'), and clicks it with the mouse. "
            "Returns 'element_not_found' if the button is not visible on screen."
        ),
        parameters={
            "type": "object",
            "properties": {
                "target_description": {
                    "type": "string",
                    "description": "Clear description of the on-screen UI button or text to click (e.g. 'Auto Launch button')."
                },
                "button": {
                    "type": "string",
                    "enum": ["left", "right"],
                    "description": "Mouse button to click (default: 'left')."
                },
                "hold_ms": {
                    "type": "integer",
                    "description": "Hold duration in milliseconds (default: 80)."
                }
            },
            "required": ["target_description"]
        }
    )
    def click_game_ui_element(target_description: str, button: str = "left", hold_ms: int = 80) -> dict:
        active_id = game_manager.data.get("active_profile", "") if game_manager else ""
        if active_id and hasattr(game_manager, "get_input_mode") and game_manager.get_input_mode(active_id) == "spotter_only":
            return {
                "status": "blocked_by_spotter_only",
                "message": "Synthetic mouse clicks are disabled in Spotter-Only (Anti-Cheat Safe) mode.",
            }
        client = (
            getattr(engine, "genai_client", None)
            or getattr(engine, "client", None)
            or getattr(dispatcher, "genai_client", None)
        )
        if not client:
            return {"status": "error", "message": "Vision client unavailable."}
        from core.game_nav import UniversalGameNavigator
        from tools.os_controls import focus_window, move_mouse_absolute, nudge_mouse_relative, click_mouse_button
        _, nav = _build_game_navigator(UniversalGameNavigator)
        if nav.target_process:
            try:
                focus_window(nav.target_process)
                time.sleep(0.12)
            except Exception:
                pass
        pt = nav.locate_ui_element_point(target_description)
        if not pt:
            return {
                "status": "element_not_found",
                "target": target_description,
                "message": f"Could not find '{target_description}' on the active game screen.",
            }
        move_mouse_absolute(pt[0], pt[1])
        nudge_mouse_relative(1, 0)
        time.sleep(0.18)
        click_mouse_button(str(button or "left").lower(), hold_duration=max(0.04, float(hold_ms or 80) / 1000.0))
        return {
            "status": "executed",
            "target": target_description,
            "clicked_at": [pt[0], pt[1]],
            "button": str(button or "left").lower(),
            "message": f"Located and clicked '{target_description}' at ({pt[0]}, {pt[1]}).",
        }

    @dispatcher.register(
        name="complete_game_ui_task",
        description=(
            "Closed-loop Vision UI/Menu Navigator for stateful in-game menus, station services, wheels, or panels "
            "(e.g. 'Refuel ship', 'Request docking at current station', 'Repair ship', 'Equip sword'). "
            "Repeatedly observes the live game screen, detects where the menu highlight cursor currently is, "
            "executes adaptive keyboard or mouse steps relative to that highlight, and visually verifies completion "
            "before reporting success. Prefer this over blind keystroke guessing whenever cursor position can vary."
        ),
        parameters={
            "type": "object",
            "properties": {
                "goal": {
                    "type": "string",
                    "description": "Clear UI goal to complete and visually confirm (e.g. 'Refuel ship', 'Request Docking')."
                },
                "max_steps": {
                    "type": "integer",
                    "description": "Maximum observe-act-verify steps (default: 6, max: 10)."
                },
                "preferred_input": {
                    "type": "string",
                    "enum": ["auto", "keyboard", "mouse"],
                    "description": "Preferred interaction mode ('auto' chooses keyboard relative to highlight or mouse click)."
                },
            },
            "required": ["goal"],
        },
    )
    def complete_game_ui_task(goal: str, max_steps: int = 6, preferred_input: str = "auto") -> dict:
        active_id = game_manager.data.get("active_profile", "") if game_manager else ""
        if active_id and hasattr(game_manager, "get_input_mode") and game_manager.get_input_mode(active_id) == "spotter_only":
            return {
                "status": "blocked_by_spotter_only",
                "message": "Synthetic menu/UI automation is disabled in Spotter-Only (Anti-Cheat Safe) mode.",
            }
        client = (
            getattr(engine, "genai_client", None)
            or getattr(engine, "client", None)
            or getattr(dispatcher, "genai_client", None)
        )
        if not client:
            return {"status": "error", "message": "Vision client unavailable."}
        from core.game_nav import UniversalGameNavigator
        from core.game_macro_runner import resolve_ui_task_telemetry_config
        nav_gid, nav = _build_game_navigator(UniversalGameNavigator)
        profile = game_manager.get_profile(nav_gid) if (game_manager and nav_gid) else None
        goal_key = str(goal or "").lower().strip()
        if "docking" in goal_key and game_manager is not None:
            game_manager._last_docking_macro_ts = time.monotonic()
        learned_recipes = (profile.get("learned_ui_recipes") if isinstance(profile, dict) else None) or {}
        cached_recipe = learned_recipes.get(goal_key) if isinstance(learned_recipes, dict) else None
        tel_adapter = getattr(game_manager, "active_telemetry_adapter", None) if game_manager else None
        tel_cfg = resolve_ui_task_telemetry_config(
            goal,
            profile,
            telemetry_adapter=tel_adapter,
        )

        res = nav.complete_ui_task(
            goal=goal,
            max_steps=max_steps,
            preferred_input=preferred_input,
            learned_recipe=cached_recipe,
            verify_event_check=tel_cfg["verify_event_check"],
            deny_event_check=tel_cfg["deny_event_check"],
            default_cleanup_keys=tel_cfg["default_cleanup_keys"],
            instant_cleanup_before_verify=tel_cfg["instant_cleanup_before_verify"],
            instant_post_keys=tel_cfg["instant_post_keys"],
            verify_event_wait_ms=tel_cfg["verify_event_wait_ms"],
            no_retry_on_failure=bool(tel_cfg.get("no_retry_on_failure")),
            max_attempts=tel_cfg.get("max_attempts"),
            failure_callout=tel_cfg.get("failure_callout") or None,
            deny_callout=tel_cfg.get("deny_callout") or None,
        )
        # Self-learning cache: persist newly discovered winning key/click recipe for 5x faster future runs
        save_gid = nav_gid or active_id
        if (
            isinstance(res, dict)
            and res.get("status") == "verified_done"
            and isinstance(res.get("learned_recipe"), dict)
            and res["learned_recipe"].get("actions")
            and isinstance(profile, dict)
            and save_gid
            and game_manager is not None
        ):
            try:
                profile.setdefault("learned_ui_recipes", {})[goal_key] = res["learned_recipe"]
                game_manager._save_profiles(game_manager.data, target_game_id=save_gid)
            except Exception:
                pass
        # Declarative Autodock post-action: if docking was requested via complete_game_ui_task
        # and the active ship has a Docking Computer (`has_autodock`) with Zero Throttle on Dock enabled,
        # zero throttle immediately!
        if (
            isinstance(res, dict)
            and res.get("status") == "verified_done"
            and not res.get("instant_post_keys_ran")
            and "docking" in goal_key
            and isinstance(profile, dict)
            and game_manager is not None
        ):
            try:
                from core.game_macro_runner import should_zero_throttle_on_dock

                live_flags: Dict[str, Any] = {}
                tel_adapter = getattr(game_manager, "active_telemetry_adapter", None)
                if tel_adapter is not None:
                    try:
                        ls = tel_adapter.get_live_state() if hasattr(tel_adapter, "get_live_state") else {}
                        if isinstance(ls, dict):
                            live_flags.update(ls)
                    except Exception:
                        pass
                    try:
                        tf = tel_adapter.get_state_flags() if hasattr(tel_adapter, "get_state_flags") else {}
                        if isinstance(tf, dict):
                            live_flags.update(tf)
                    except Exception:
                        pass
                if should_zero_throttle_on_dock(profile, live_flags):
                    time.sleep(0.1)
                    stop_res = game_manager.trigger_action("all stop")
                    res["autodock_zero_throttle"] = stop_res.get("status") if isinstance(stop_res, dict) else "triggered"
            except Exception:
                pass
        if isinstance(res, dict) and (res.get("do_not_retry") or res.get("status") in ("denied", "unconfirmed")):
            res["do_not_retry"] = True
            cur_msg = str(res.get("message") or "").strip()
            if "do not retry" not in cur_msg.lower():
                no_retry_suffix = "Do NOT retry or call complete_game_ui_task — report this reason to the player and wait for them to request it again."
                res["message"] = f"{cur_msg} {no_retry_suffix}".strip()
        if (
            isinstance(res, dict)
            and res.get("status") == "verified_done"
            and active_id
            and hasattr(game_manager, "maybe_auto_learn_from_last_utterance")
        ):
            try:
                game_manager.maybe_auto_learn_from_last_utterance(active_id, resolved_target=goal)
            except Exception as exc:
                logger.warning("[STT LEXICON] Auto-learn failed on complete_game_ui_task: %s", exc)
        return res

    MACRO_STEP_ITEMS_SCHEMA: Dict[str, Any] = {
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": ["press", "trigger_bind", "vision_click", "click", "type", "paste", "wait"]},
            "key": {"type": "string", "description": "Key for 'press' (e.g. w, space, enter, escape)."},
            "modifiers": {"type": "array", "items": {"type": "string"}, "description": "Optional modifiers (ctrl, shift)."},
            "repeat": {"type": "integer", "description": "Repeat count (default 1)."},
            "interval_ms": {"type": "integer", "description": "Ms between repeats."},
            "hold_ms": {"type": "integer", "description": "Hold ms (default 80)."},
            "phrase": {"type": "string", "description": "Bind phrase for 'trigger_bind'."},
            "target": {"type": "string", "description": "UI label for 'vision_click'."},
            "button": {"type": "string", "enum": ["left", "right"]},
            "x": {"type": "integer"},
            "y": {"type": "integer"},
            "text": {"type": "string", "description": "Text for 'type'/'paste'."},
            "delay_ms": {"type": "integer", "description": "Delay ms."},
            "abort_if_not_found": {"type": "boolean"},
        },
        "required": ["action"],
    }

    @dispatcher.register(
        name="run_game_key_sequence",
        description=(
            "Immediately executes an ad-hoc multi-step keyboard, mouse, or visual-click sequence in the active game "
            "without saving it as a named macro (e.g. pressing 'w' 3 times with 150ms interval then pressing 'space'). "
            "Use this whenever the player asks you to press a sequence of keys or navigate an in-game menu directly."
        ),
        parameters={
            "type": "object",
            "properties": {
                "steps": {
                    "type": "array",
                    "description": "Ordered list of typed macro step objects to execute immediately.",
                    "items": MACRO_STEP_ITEMS_SCHEMA,
                },
                "description": {
                    "type": "string",
                    "description": "Brief summary of what this sequence is doing (e.g. 'navigate menu and confirm')."
                },
            },
            "required": ["steps"],
        },
    )
    def run_game_key_sequence(steps: list, description: str = "") -> dict:
        if not game_manager:
            return {"status": "error", "message": "Game manager unavailable."}
        active_id = game_manager.data.get("active_profile", "")
        profile = game_manager.get_profile(active_id) if active_id else None
        if not profile:
            return {"status": "error", "message": "No active game profile selected."}
        if hasattr(game_manager, "get_input_mode") and game_manager.get_input_mode(active_id) == "spotter_only":
            return {
                "status": "blocked_by_spotter_only",
                "message": "Synthetic key/mouse sequences are disabled in Spotter-Only (Anti-Cheat Safe) mode.",
            }
        from core.game_macro_runner import normalize_and_validate_macro_steps
        norm_steps, val_errors = normalize_and_validate_macro_steps(steps, profile=profile)
        if val_errors:
            return {
                "status": "error",
                "message": "Sequence validation failed: " + " | ".join(val_errors),
                "errors": val_errors,
            }
        proc = profile.get("process_name") or profile.get("display_name") or ""
        if proc:
            try:
                from tools.os_controls import focus_window
                focus_window(proc)
                time.sleep(0.08)
            except Exception:
                pass
        vision_client = (
            getattr(engine, "genai_client", None)
            or getattr(engine, "client", None)
            or getattr(dispatcher, "genai_client", None)
        )
        model_endpoint = _resolve_tier2_game_model(engine)
        seq_name = str(description or "ad_hoc_sequence").strip() or "ad_hoc_sequence"
        res = game_manager.macro_runner._run_sequence(
            name=seq_name,
            seq_def={"steps": norm_steps, "sync": True, "ack": description or f"Executed {len(norm_steps)}-step sequence."},
            profile=profile,
            state_flags={},
            vision_client=vision_client,
            model_endpoint=model_endpoint,
        )
        if (
            isinstance(res, dict)
            and res.get("status") == "executed"
            and active_id
            and hasattr(game_manager, "maybe_auto_learn_from_last_utterance")
        ):
            resolved_for_learn = ""
            seq_low = seq_name.lower()
            prof_seqs = profile.get("sequences") or {}
            if isinstance(prof_seqs, dict) and any(str(k).strip().lower() == seq_low for k in prof_seqs):
                resolved_for_learn = seq_name
            elif len(norm_steps) == 1 and norm_steps[0].get("action") == "trigger_bind":
                resolved_for_learn = str(norm_steps[0].get("phrase") or norm_steps[0].get("bind") or "").strip()
            if resolved_for_learn:
                try:
                    game_manager.maybe_auto_learn_from_last_utterance(active_id, resolved_target=resolved_for_learn)
                except Exception as exc:
                    logger.warning("[STT LEXICON] Auto-learn failed on run_game_key_sequence: %s", exc)
        return res

    @dispatcher.register(
        name="save_game_macro",
        description=(
            "Creates or updates a reusable user-generated multi-step visual/keystroke macro for the active game. "
            "Works with ANY raw keyboard keys via 'press' (key, modifiers, hold_ms, repeat, interval_ms), "
            "synced keybinds via 'trigger_bind' (phrase, repeat, interval_ms), on-screen UI buttons via 'vision_click' "
            "(target, button, hold_ms, abort_if_not_found), 'click', 'type', 'paste', and 'wait' (delay_ms). "
            "Example: to press W 3 times then spacebar, use steps=[{\"action\":\"press\",\"key\":\"w\",\"repeat\":3,\"interval_ms\":150},{\"action\":\"press\",\"key\":\"space\"}]."
        ),
        parameters={
            "type": "object",
            "properties": {
                "name": {
                    "type": "string",
                    "description": "Voice trigger phrase for the macro (e.g. 'take us out', 'refuel', 'full power to engines')."
                },
                "steps": {
                    "type": "array",
                    "description": "Ordered list of typed step objects.",
                    "items": MACRO_STEP_ITEMS_SCHEMA,
                },
                "description": {
                    "type": "string",
                    "description": "Short description of what the macro does."
                },
                "condition": {
                    "type": "string",
                    "description": "Optional telemetry precondition (e.g. 'state.docked', '!state.landing_gear_down')."
                },
                "ack": {
                    "type": "string",
                    "description": "Optional spoken confirmation text."
                },
                "aliases": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Optional alternative voice phrases."
                },
                "run_now": {
                    "type": "boolean",
                    "description": "If true, also execute the newly saved macro immediately."
                }
            },
            "required": ["name", "steps"]
        }
    )
    def save_game_macro(
        name: str,
        steps: list,
        description: str = "",
        condition: str = "",
        ack: str = "",
        aliases: Optional[list] = None,
        run_now: bool = False,
    ) -> dict:
        if not game_manager:
            return {"status": "error", "message": "Game manager unavailable."}
        active_id = game_manager.data.get("active_profile", "")
        profile = game_manager.get_profile(active_id) if active_id else None
        if not profile:
            return {"status": "error", "message": "No active game profile selected."}
        clean_name = str(name or "").lower().strip()
        if not clean_name:
            return {"status": "error", "message": "Macro name cannot be empty."}
        from core.game_macro_runner import normalize_and_validate_macro_steps
        norm_steps, val_errors = normalize_and_validate_macro_steps(steps, profile=profile)
        if val_errors:
            return {
                "status": "error",
                "message": "Macro validation failed: " + " | ".join(val_errors),
                "errors": val_errors,
            }

        entry: Dict[str, Any] = {
            "description": str(description or clean_name.title()).strip(),
            "steps": norm_steps,
            "source": "user_macro",
        }
        if condition:
            entry["condition"] = str(condition).strip()
        if ack:
            entry["ack"] = str(ack).strip()
        if isinstance(aliases, list) and aliases:
            entry["aliases"] = [str(a).lower().strip() for a in aliases if str(a).strip()]

        profile.setdefault("sequences", {})[clean_name] = entry
        game_manager._save_profiles(game_manager.data, target_game_id=active_id)
        if engine is not None:
            if hasattr(engine, "_reset_context_flag"):
                engine._reset_context_flag = True
            if hasattr(engine, "notify") and callable(engine.notify):
                try:
                    engine.notify("game_macros_updated", {"game_id": active_id, "macro_name": clean_name})
                except Exception:
                    pass
        exec_result = None
        if run_now:
            exec_result = run_game_key_sequence(norm_steps, description=entry["description"])
        resp = {
            "status": "success",
            "game": profile.get("display_name", active_id),
            "macro_name": clean_name,
            "step_count": len(norm_steps),
            "message": f"Saved custom macro '{clean_name}' ({len(norm_steps)} steps) for {profile.get('display_name', active_id)}.",
        }
        if exec_result is not None:
            resp["execution"] = exec_result
        return resp

    @dispatcher.register(
        name="list_game_macros",
        description="Lists all user-created and module-provided custom macros (sequences) for the active game.",
        parameters={"type": "object", "properties": {}}
    )
    def list_game_macros() -> dict:
        if not game_manager:
            return {"status": "error", "message": "Game manager unavailable."}
        active_id = game_manager.data.get("active_profile", "")
        profile = game_manager.get_profile(active_id) if active_id else None
        if not profile:
            return {"status": "error", "message": "No active game profile selected."}
        merged: Dict[str, Any] = {}
        try:
            from core.game_modules import get_module_for_game
            mod = get_module_for_game(active_id, profile=profile)
            if isinstance(mod, dict) and isinstance(mod.get("sequences"), dict):
                merged.update(mod["sequences"])
        except Exception:
            pass
        if isinstance(profile.get("sequences"), dict):
            merged.update(profile["sequences"])
        return {
            "status": "success",
            "game": profile.get("display_name", active_id),
            "count": len(merged),
            "macros": merged,
        }

    @dispatcher.register(
        name="delete_game_macro",
        description="Deletes a user-created custom macro (sequence) from the active game profile.",
        parameters={
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "Name of the custom macro to delete."}
            },
            "required": ["name"]
        }
    )
    def delete_game_macro(name: str) -> dict:
        if not game_manager:
            return {"status": "error", "message": "Game manager unavailable."}
        active_id = game_manager.data.get("active_profile", "")
        profile = game_manager.get_profile(active_id) if active_id else None
        if not profile:
            return {"status": "error", "message": "No active game profile selected."}
        clean_name = str(name or "").lower().strip()
        seqs = profile.get("sequences") or {}
        if clean_name in seqs:
            del seqs[clean_name]
            game_manager._save_profiles(game_manager.data, target_game_id=active_id)
            if engine is not None:
                if hasattr(engine, "_reset_context_flag"):
                    engine._reset_context_flag = True
                if hasattr(engine, "notify") and callable(engine.notify):
                    try:
                        engine.notify("game_macros_updated", {"game_id": active_id, "deleted": clean_name})
                    except Exception:
                        pass
            return {"status": "success", "deleted": clean_name, "message": f"Deleted custom macro '{clean_name}'."}
        return {"status": "not_found", "message": f"No custom macro named '{clean_name}' found in profile."}

    @dispatcher.register(
        name="save_game_trigger",
        description=(
            "Creates, updates, or toggles an automatic When/If -> Then event trigger rule for the active game "
            "(e.g. 'When entering a new system -> Discovery Scan', 'Turn on auto refuel on dock', 'When enemy attacks -> deploy hardpoints')."
        ),
        parameters={
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "Rule name (e.g. 'Auto Discovery Scan', 'Auto Refuel on Dock')."},
                "event": {"type": "string", "description": "Telemetry event name (e.g. 'FSDJump', 'Docked', 'UnderAttack'). Optional if only toggling an existing rule."},
                "action_type": {
                    "type": "string",
                    "enum": ["keybind", "macro", "key_sequence", "ui_task", "speak"],
                    "description": "Type of THEN action."
                },
                "condition": {"type": "string", "description": "Optional IF telemetry guard (e.g. '!state.hardpoints_deployed')."},
                "phrase": {"type": "string", "description": "Keybind phrase when action_type='keybind'."},
                "hold_ms": {"type": "integer", "description": "Optional keybind hold duration in ms."},
                "macro_name": {"type": "string", "description": "Saved macro name when action_type='macro'."},
                "steps": {"type": "array", "items": MACRO_STEP_ITEMS_SCHEMA, "description": "Step list when action_type='key_sequence'."},
                "goal": {"type": "string", "description": "UI task goal when action_type='ui_task' (e.g. 'Refuel ship')."},
                "speak_text": {"type": "string", "description": "Spoken callout when action_type='speak'."},
                "delay_ms": {"type": "integer", "description": "Delay in ms before executing after event fires."},
                "cooldown_sec": {"type": "number", "description": "Minimum cooldown seconds between firings."},
                "enabled": {"type": "boolean", "description": "Whether the trigger rule is enabled (default: true)."},
            },
            "required": ["name"],
        },
    )
    def save_game_trigger(
        name: str,
        event: str = "",
        action_type: str = "",
        condition: str = "",
        phrase: str = "",
        hold_ms: int = 0,
        macro_name: str = "",
        steps: Optional[list] = None,
        goal: str = "",
        speak_text: str = "",
        delay_ms: int = 0,
        cooldown_sec: float = 5.0,
        enabled: bool = True,
    ) -> dict:
        if not game_manager:
            return {"status": "error", "message": "Game manager unavailable."}
        active_id = game_manager.data.get("active_profile", "")
        if not active_id or not game_manager.get_profile(active_id):
            return {"status": "error", "message": "No active game profile selected."}

        # If user is toggling an existing trigger by name without specifying event/action_type
        q = str(name or "").strip().lower()
        existing = next(
            (t for t in game_manager.get_triggers(active_id)
             if str(t.get("name", "")).lower() == q or str(t.get("id", "")).lower() == q or (len(q) >= 4 and q in str(t.get("name", "")).lower())),
            None,
        )
        if existing and not event and not action_type:
            res = game_manager.toggle_trigger(active_id, existing["id"], bool(enabled))
            state_str = "enabled" if enabled else "disabled"
            return {"status": "success", "trigger": existing["name"], "enabled": bool(enabled), "message": f"Trigger '{existing['name']}' {state_str}."}

        rule = {
            "id": existing["id"] if existing else "",
            "name": name,
            "event": event or (existing.get("event") if existing else ""),
            "condition": condition,
            "action_type": action_type or (existing.get("action_type") if existing else "keybind"),
            "phrase": phrase,
            "hold_ms": hold_ms,
            "macro_name": macro_name,
            "steps": steps if isinstance(steps, list) else (existing.get("steps") if existing else None),
            "goal": goal,
            "speak_text": speak_text,
            "delay_ms": delay_ms,
            "cooldown_sec": cooldown_sec,
            "enabled": bool(enabled),
        }
        res = game_manager.save_trigger(active_id, rule)
        if not res.get("success"):
            return {"status": "error", "message": res.get("error") or "Failed to save trigger."}
        return {
            "status": "success",
            "trigger_id": res["trigger_id"],
            "enabled": bool(enabled),
            "message": f"Saved event trigger '{name}' (When {rule['event']} -> {rule['action_type']}, {'ON' if enabled else 'OFF'}).",
        }

    @dispatcher.register(
        name="list_game_triggers",
        description="Lists all configured When/If -> Then event triggers for the active game and whether each is ON or OFF.",
        parameters={"type": "object", "properties": {}, "required": []},
    )
    def list_game_triggers() -> dict:
        if not game_manager:
            return {"status": "error", "triggers": []}
        active_id = game_manager.data.get("active_profile", "")
        if not active_id:
            return {"status": "error", "triggers": []}
        return {"status": "success", "triggers": game_manager.get_triggers(active_id)}

    @dispatcher.register(
        name="learn_stt_alias",
        description=(
            "Saves a speech-to-text mishearing correction for the active game so future utterances "
            "automatically rewrite the misheard phrase to the canonical game command or term and hit "
            "the zero-latency fast path."
        ),
        parameters={
            "type": "object",
            "properties": {
                "heard_phrase": {
                    "type": "string",
                    "description": "The exact misheard phrase from the player's voice transcript (1 to 6 words)."
                },
                "corrected_phrase": {
                    "type": "string",
                    "description": "The canonical game command, keybind phrase, or term it should rewrite to."
                },
            },
            "required": ["heard_phrase", "corrected_phrase"],
        },
    )
    def learn_stt_alias(heard_phrase: str, corrected_phrase: str) -> dict:
        if not game_manager:
            return {"status": "error", "message": "Game manager unavailable."}
        active_id = game_manager.data.get("active_profile", "")
        if not active_id:
            return {"status": "error", "message": "No active game profile selected."}
        res = game_manager.add_stt_lexicon_entry(
            active_id,
            heard_phrase,
            corrected_phrase,
            source="auto",
        )
        if not res.get("success"):
            return {"status": "error", "message": res.get("error") or "Failed to save STT alias."}
        return {
            "status": "success",
            "game_id": active_id,
            "heard": res.get("heard") or heard_phrase,
            "corrected": res.get("corrected") or corrected_phrase,
            "message": f"Learned STT alias: '{res.get('heard') or heard_phrase}' -> '{res.get('corrected') or corrected_phrase}'.",
        }

    @dispatcher.register(
        name="execute_game_data_script",
        description=(
            "Runs a read-only Python script inside the anti-cheat-safe Game Data Sandbox to inspect "
            "declared game telemetry/database files in SOLENETH_GAME_TELEMETRY_DIR or SOLENETH_GAME_DATA_DIR, "
            "or query declared public game APIs over HTTPS using `requests` or `httpx` (NEVER `urllib.request` or `http.client`). "
            "NEVER attempt to open `data/scratchpad/` files (blocked by sandbox). "
            "All Win32, GUI, SendInput, and external writes are strictly blocked."
        ),
        parameters={
            "type": "object",
            "properties": {
                "script_code": {
                    "type": "string",
                    "description": (
                        "Standalone Python code using read-only data/HTTP libraries (json, csv, sqlite3, math, requests, httpx). "
                        "Use `requests` or `httpx` for HTTPS (never `urllib.request` or `http.client`). "
                        "Read only from `SOLENETH_GAME_TELEMETRY_DIR` or `SOLENETH_GAME_DATA_DIR` (never `data/scratchpad/`)."
                    ),
                },
                "description": {
                    "type": "string",
                    "description": "Brief summary of the in-game data lookup.",
                },
                "timeout": {
                    "type": "integer",
                    "description": "Execution timeout in seconds (clamped 5–45, default 30).",
                },
            },
            "required": ["script_code"],
        },
    )
    def execute_game_data_script(
        script_code: str,
        description: str = "",
        timeout: int = 30,
    ) -> dict:
        if not game_manager:
            return {"status": "error", "message": "Game manager unavailable."}
        active_id = str(game_manager.data.get("active_profile") or "").strip()
        if not active_id:
            return {"status": "error", "message": "No active game profile selected."}
        runner = getattr(dispatcher, "script_runner", None)
        if runner is None:
            from tools.script_runner import ScriptRunner
            runner = ScriptRunner()
        sandbox_cfg = (
            game_manager.get_game_data_sandbox_config(active_id)
            if hasattr(game_manager, "get_game_data_sandbox_config")
            else {}
        )
        return runner.execute_game_data_script(
            script_code=script_code,
            game_id=active_id,
            sandbox_config=sandbox_cfg,
            description=description,
            timeout=timeout,
        )

    @dispatcher.register(
        name="save_game_data_script",
        description=(
            "Saves a reusable read-only Game Data query script under the active game's per-game data "
            "script store after AST and syntax validation."
        ),
        parameters={
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "Short snake_case script identifier."},
                "description": {"type": "string", "description": "What this read-only query computes or answers."},
                "script_code": {"type": "string", "description": "Validated read-only Python query script."},
            },
            "required": ["name", "description", "script_code"],
        },
    )
    def save_game_data_script(name: str, description: str, script_code: str) -> dict:
        if not game_manager:
            return {"status": "error", "message": "Game manager unavailable."}
        active_id = str(game_manager.data.get("active_profile") or "").strip()
        if not active_id:
            return {"status": "error", "message": "No active game profile selected."}
        from tools.game_data_scripts import GameDataScriptStore
        store = getattr(dispatcher, "game_data_store", None) or GameDataScriptStore()
        res = store.save_script(active_id, name=name, description=description, script_code=script_code)
        if isinstance(res, dict) and res.get("status") == "success":
            eng = engine or getattr(dispatcher, "engine", None)
            if eng is not None and hasattr(eng, "refresh_game_data_scripts_context"):
                try:
                    eng.refresh_game_data_scripts_context(active_id)
                except Exception:
                    pass
        return res

    @dispatcher.register(
        name="run_game_data_script",
        description="Executes a previously saved per-game read-only data script inside the Game Data Sandbox.",
        parameters={
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "Saved script name for the active game."},
                "args_json": {"type": "string", "description": "Optional JSON object string passed via SKILL_ARGS."},
            },
            "required": ["name"],
        },
    )
    def run_game_data_script(name: str, args_json: str = "") -> dict:
        if not game_manager:
            return {"status": "error", "message": "Game manager unavailable."}
        active_id = str(game_manager.data.get("active_profile") or "").strip()
        if not active_id:
            return {"status": "error", "message": "No active game profile selected."}
        from tools.game_data_scripts import GameDataScriptStore
        store = getattr(dispatcher, "game_data_store", None) or GameDataScriptStore()
        code, meta = store.load_script(active_id, name)
        if not code:
            return {"status": "not_found", "error": f"Game data script '{name}' not found for '{active_id}'."}
        parsed_args = None
        if args_json and str(args_json).strip():
            try:
                loaded = json.loads(args_json)
                if not isinstance(loaded, dict):
                    return {"status": "error", "error": "args_json must decode to a JSON object."}
                parsed_args = loaded
            except Exception as e:
                return {"status": "error", "error": f"Invalid args_json: {e}"}
        runner = getattr(dispatcher, "script_runner", None)
        if runner is None:
            from tools.script_runner import ScriptRunner
            runner = ScriptRunner()
        sandbox_cfg = (
            game_manager.get_game_data_sandbox_config(active_id)
            if hasattr(game_manager, "get_game_data_sandbox_config")
            else {}
        )
        return runner.execute_game_data_script(
            script_code=code,
            game_id=active_id,
            sandbox_config=sandbox_cfg,
            description=(meta or {}).get("description") or f"Saved query {name}",
            args=parsed_args,
        )

    @dispatcher.register(
        name="list_game_data_scripts",
        description="Lists reusable read-only game data query scripts saved for the active game.",
        parameters={"type": "object", "properties": {}},
    )
    def list_game_data_scripts() -> dict:
        if not game_manager:
            return {"status": "error", "message": "Game manager unavailable."}
        active_id = str(game_manager.data.get("active_profile") or "").strip()
        if not active_id:
            return {"status": "error", "message": "No active game profile selected."}
        from tools.game_data_scripts import GameDataScriptStore
        store = getattr(dispatcher, "game_data_store", None) or GameDataScriptStore()
        return store.list_scripts(active_id)

    @dispatcher.register(
        name="copy_game_text_to_clipboard",
        description=(
            "Write-only handoff that copies a short sanitized destination, waypoint, or identifier string "
            "(<= 160 chars) to the clipboard so the player can paste it immediately in-game."
        ),
        parameters={
            "type": "object",
            "properties": {
                "text": {"type": "string", "description": "Short single-line destination or label text to copy (<= 160 chars)."},
                "label": {"type": "string", "description": "Optional context label (e.g. 'destination')."},
            },
            "required": ["text"],
        },
    )
    def copy_game_text_to_clipboard(text: str, label: str = "") -> dict:
        import re as _re
        cleaned = _re.sub(r"[\x00-\x1f\x7f]+", " ", str(text or "")).strip()
        cleaned = " ".join(cleaned.split())
        if not cleaned:
            return {"status": "error", "copied": False, "error": "Clipboard text cannot be empty."}
        if len(cleaned) > 160:
            return {
                "status": "error",
                "copied": False,
                "error": f"Clipboard text exceeds 160-character limit ({len(cleaned)} chars).",
            }
        from tools.clipboard import set_clipboard_text
        copied = bool(set_clipboard_text(cleaned, record_history=False))
        return {
            "status": "success" if copied else "error",
            "copied": copied,
            "text": cleaned,
            "label": str(label or "").strip(),
            "message": f"Copied '{cleaned}' to clipboard." if copied else "Failed to write text to clipboard.",
        }

    @dispatcher.register(
        name="get_trade_profit_summary",
        description=(
            "Returns accurate trade ledger totals (amount spent, gross sales revenue, cost basis, and true NET PROFIT) "
            "and recent buy/sell transactions for the active game. Use this when the player asks how much profit "
            "they made on a sale, this session, today, or this week."
        ),
        parameters={
            "type": "object",
            "properties": {
                "since_hours": {
                    "type": "number",
                    "description": "Optional lookback window in hours (e.g. 24 for today, 168 for this week). Omit for all-time or session_only.",
                },
                "session_only": {
                    "type": "boolean",
                    "description": "If true, restrict totals to the current session only (default false).",
                },
                "recent_limit": {
                    "type": "integer",
                    "description": "Maximum number of recent buy/sell transactions to include (default 10).",
                },
            },
            "required": [],
        },
    )
    def get_trade_profit_summary(
        since_hours: Optional[float] = None,
        session_only: bool = False,
        recent_limit: int = 10,
    ) -> dict:
        if not game_manager:
            return {"status": "error", "message": "Game manager unavailable."}
        active_id = str(game_manager.data.get("active_profile") or "").strip()
        if not active_id:
            return {"status": "error", "message": "No active game profile selected."}
        getter = getattr(game_manager, "get_trade_ledger", None)
        if callable(getter):
            ledger = getter(active_id)
        else:
            from core.trade_ledger import TradeLedger
            ledger = TradeLedger(active_id)
        summary = ledger.get_summary(
            since_hours=since_hours,
            session_only=bool(session_only),
            recent_limit=int(recent_limit or 10),
        )
        return {"status": "success", **summary}

    registered = {
        "get_current_game_telemetry": get_current_game_telemetry,
        "get_current_game_status": get_current_game_status,
        "trigger_game_action": trigger_game_action,
        "toggle_game_mode": toggle_game_mode,
        "query_game_intel": query_game_intel,
        "record_copilot_observation": record_copilot_observation,
        "update_game_scratchpad": update_game_scratchpad,
        "get_game_scratchpad": get_game_scratchpad,
        "search_copilot_log": search_copilot_log,
        "pan_and_mark_map_location": pan_and_mark_map_location,
        "assist_game_navigation": assist_game_navigation,
        "spot_and_guide_map_landmark": spot_and_guide_map_landmark,
        "search_and_route_destination": search_and_route_destination,
        "route_to_map_bookmark": route_to_map_bookmark,
        "remember_game_poi": remember_game_poi,
        "query_player_profile": query_player_profile,
        "recall_game_memory": recall_game_memory,
        "pan_game_map": pan_game_map,
        "place_map_marker": place_map_marker,
        "center_map_on_player": center_map_on_player,
        "launch_game_companion_app": launch_game_companion_app,
        "calibrate_hud_bars": calibrate_hud_bars,
        "click_game_ui_element": click_game_ui_element,
        "complete_game_ui_task": complete_game_ui_task,
        "run_game_key_sequence": run_game_key_sequence,
        "save_game_macro": save_game_macro,
        "learn_stt_alias": learn_stt_alias,
        "list_game_macros": list_game_macros,
        "delete_game_macro": delete_game_macro,
        "save_game_trigger": save_game_trigger,
        "list_game_triggers": list_game_triggers,
        "execute_game_data_script": execute_game_data_script,
        "save_game_data_script": save_game_data_script,
        "run_game_data_script": run_game_data_script,
        "list_game_data_scripts": list_game_data_scripts,
        "copy_game_text_to_clipboard": copy_game_text_to_clipboard,
        "get_trade_profit_summary": get_trade_profit_summary,
    }
    if hasattr(dispatcher, "register_game_only_tools"):
        dispatcher.register_game_only_tools([k for k in registered.keys() if k != "toggle_game_mode"])
    return registered
