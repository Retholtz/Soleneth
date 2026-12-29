"""
tools/help_tools.py - On-Demand Help Tool & Allowlisted Live-State Collector

Exposes `lookup_soleneth_help` across all workspace modes (Desktop, Game,
Project, and TTRPG) so the assistant can explain its own capabilities, setup
steps, voice controls, manual UI controls, hotkeys, and troubleshooting using
real facts paired with a safe, secret-free snapshot of the user's live state.
"""

from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional, Set

from core.help_knowledge_base import HelpKnowledgeBase
from core.logger import get_logger

logger = get_logger("HelpTools")

LOOKUP_SOLENETH_HELP_DECLARATION: Dict[str, Any] = {
    "name": "lookup_soleneth_help",
    "description": (
        "Looks up built-in factual reference guides and current user settings for the assistant's "
        "features, setup steps, voice commands, manual UI controls, hotkeys, and troubleshooting "
        "(e.g., VR HUD, Floating HUD, Audio/PTT, Games, Elite Dangerous, TTRPG GM, Character Vault, "
        "Projects, Dossiers, Media, Replays, Email/Calendar, Steam, Companion Deck, Skills). "
        "Call this whenever the user asks what you can do or how to set up or control a feature."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "query": {
                "type": "STRING",
                "description": (
                    "Topic or natural-language question (e.g. 'VR HUD setup in a game', "
                    "'push to talk hotkey', 'what can you do', 'elite dangerous plotters'). "
                    "Leave empty or pass 'overview' for the full capability directory."
                ),
            },
            "category": {
                "type": "STRING",
                "description": (
                    "Optional category filter: overview, desktop, gaming, vr_hud, ttrpg, "
                    "projects, voice_audio, integrations, memory_preferences, or settings_system."
                ),
            },
            "include_live_state": {
                "type": "BOOLEAN",
                "description": "Attach safe current settings (bound hotkeys, VR HUD settings/presets, installed games/skills, active mode). Default true.",
            },
            "max_results": {
                "type": "INTEGER",
                "description": "Maximum number of detailed topic guides to return (1-4, default 2).",
            },
        },
        "required": ["query"],
    },
}


def _safe_cfg(engine: Any, dispatcher: Any = None) -> Dict[str, Any]:
    for obj in (engine, dispatcher):
        getter = getattr(obj, "config_getter", None) if obj is not None else None
        if callable(getter):
            try:
                cfg = getter()
                if isinstance(cfg, dict):
                    return cfg
            except Exception:
                pass
    settings = getattr(engine, "settings", None) if engine is not None else None
    return settings if isinstance(settings, dict) else {}


def _as_dict(val: Any) -> Dict[str, Any]:
    return val if isinstance(val, dict) else {}


def collect_live_state(hooks: Iterable[str], engine: Any = None, dispatcher: Any = None) -> Dict[str, Any]:
    """
    Collects strictly allowlisted, non-secret live state snapshots requested by
    matched help topics. Never includes API keys, OAuth tokens, passwords, or
    raw config dumps.
    """
    requested: Set[str] = {str(h).strip().lower() for h in (hooks or []) if str(h).strip()}
    if not requested:
        return {}

    cfg = _safe_cfg(engine, dispatcher)
    ui_cfg = _as_dict(cfg.get("ui"))
    audio_cfg = _as_dict(cfg.get("audio"))
    duck_cfg = _as_dict(cfg.get("audio_ducking"))
    integ_cfg = _as_dict(cfg.get("integrations"))
    hw_cfg = _as_dict(cfg.get("hardware_telemetry"))
    hk = getattr(engine, "hotkey_manager", None) if engine is not None else None

    state: Dict[str, Any] = {}

    if "active_mode" in requested:
        try:
            mode = "desktop"
            if engine is not None:
                if callable(getattr(engine, "is_ttrpg_session_active", None)) and engine.is_ttrpg_session_active():
                    mode = "ttrpg"
                elif callable(getattr(engine, "is_effective_game_mode_active", None)) and engine.is_effective_game_mode_active():
                    mode = "game"
                elif getattr(engine, "active_workspace_type", "") == "project":
                    mode = "project"
            agent_name = str(
                ui_cfg.get("agent_name")
                or _as_dict(cfg.get("api")).get("agent_name")
                or "Soleneth"
            ).strip() or "Soleneth"
            state["active_mode"] = {"mode": mode, "agent_name": agent_name}
        except Exception as e:
            logger.debug(f"[HELP_TOOLS] active_mode hook error: {e}")

    if "hotkeys" in requested:
        try:
            hk_info: Dict[str, Any] = {
                "hud_mode_hotkey": getattr(hk, "hud_mode_display", None) or ui_cfg.get("hud_mode_key_display") or ui_cfg.get("hud_mode_hotkey") or "Ctrl+Space",
                "vr_reset_hotkey_enabled": bool(getattr(hk, "vr_reset_hotkey_enabled", ui_cfg.get("vr_reset_hotkey_enabled", True))),
                "vr_reset_hotkey": getattr(hk, "vr_reset_display", None) or ui_cfg.get("vr_reset_key_display") or ui_cfg.get("vr_reset_hotkey") or "Ctrl+Alt+R",
                "hud_tab_cycle_hotkey": getattr(hk, "hud_tab_cycle_display", None) or ui_cfg.get("hud_tab_cycle_key_display") or ui_cfg.get("hud_tab_cycle_hotkey") or "Not Set",
                "plotter_next_hop_hotkey": getattr(hk, "plotter_next_hop_display", None) or ui_cfg.get("plotter_next_hop_key_display") or ui_cfg.get("plotter_next_hop_hotkey") or "Not Set",
                "ptt_hotkey": getattr(hk, "key_display", None) or audio_cfg.get("ptt_key_display") or audio_cfg.get("ptt_hotkey") or "Space",
            }
            for attr_name, out_key in (
                ("ptt_controller_display", "ptt_controller_binding"),
                ("hud_tab_cycle_controller_display", "hud_tab_cycle_controller_binding"),
                ("plotter_next_hop_controller_display", "plotter_next_hop_controller_binding"),
            ):
                val = getattr(hk, attr_name, None) if hk is not None else None
                if val:
                    hk_info[out_key] = str(val)
            state["hotkeys"] = hk_info
        except Exception as e:
            logger.debug(f"[HELP_TOOLS] hotkeys hook error: {e}")

    if "vr_settings" in requested:
        try:
            vr_keys = (
                "vr_enabled", "vr_runtime", "vr_anchor", "vr_x", "vr_y", "vr_depth",
                "vr_scale", "vr_opacity", "vr_curvature", "vr_yaw", "vr_pitch", "vr_roll",
                "vr_wrist_auto_hide", "vr_wrist_smoothing", "vr_hmd_smoothing",
            )
            vr_cfg: Dict[str, Any] = {}
            vr_section = _as_dict(ui_cfg.get("vr"))
            for k in vr_keys:
                if k in ui_cfg:
                    vr_cfg[k] = ui_cfg[k]
                elif k in vr_section:
                    vr_cfg[k] = vr_section[k]
                elif k in cfg:
                    vr_cfg[k] = cfg[k]
            if not vr_cfg:
                try:
                    from ui.vr_overlay_manager import DEFAULT_VR_SETTINGS
                    vr_cfg = dict(DEFAULT_VR_SETTINGS)
                except Exception:
                    vr_cfg = {"vr_enabled": True, "vr_runtime": "auto", "vr_anchor": "cockpit"}
            active_game_id = ""
            gm = getattr(engine, "game_mgr", None) if engine is not None else None
            if gm is not None and isinstance(getattr(gm, "data", None), dict):
                active_game_id = str(gm.data.get("active_profile") or "")
            if active_game_id:
                vr_cfg["active_game_profile"] = active_game_id
            state["vr_settings"] = vr_cfg
        except Exception as e:
            logger.debug(f"[HELP_TOOLS] vr_settings hook error: {e}")

    if "vr_presets" in requested:
        try:
            builtin_names: List[str] = []
            try:
                from ui.vr_overlay_manager import DEFAULT_VR_PRESETS
                builtin_names = sorted(DEFAULT_VR_PRESETS.keys())
            except Exception:
                builtin_names = ["Combat", "Docked", "Exploration"]

            custom_names: List[str] = []
            gm = getattr(engine, "game_mgr", None) if engine is not None else None
            if gm is not None and isinstance(getattr(gm, "data", None), dict):
                active_id = str(gm.data.get("active_profile") or "")
                prof = gm.get_profile(active_id) if active_id and callable(getattr(gm, "get_profile", None)) else {}
                if isinstance(prof, dict):
                    presets = _as_dict(prof.get("vr_presets"))
                    for pname in presets.keys():
                        if pname not in builtin_names:
                            custom_names.append(str(pname))
            state["vr_presets"] = {
                "builtin": builtin_names,
                "custom_for_active_game": sorted(custom_names),
            }
        except Exception as e:
            logger.debug(f"[HELP_TOOLS] vr_presets hook error: {e}")

    if "hud_settings" in requested:
        try:
            state["hud_settings"] = {
                "floating_overlay_mode": ui_cfg.get("floating_overlay_mode", "on_minimize"),
                "default_hud_mode": ui_cfg.get("default_hud_mode", "normal"),
                "dot_position": ui_cfg.get("dot_position", "top_right"),
                "dot_monitor": ui_cfg.get("dot_monitor", "auto"),
                "dot_size": ui_cfg.get("dot_size", 22),
                "hud_opacity": ui_cfg.get("hud_opacity", 1.0),
            }
        except Exception as e:
            logger.debug(f"[HELP_TOOLS] hud_settings hook error: {e}")

    if "audio_settings" in requested:
        try:
            state["audio_settings"] = {
                "audio_mode": audio_cfg.get("audio_mode", audio_cfg.get("mode", "always_on")),
                "always_on_mode": audio_cfg.get("always_on_mode", "wake_word"),
                "ptt_type": audio_cfg.get("ptt_type", "hold"),
                "wake_phrase": audio_cfg.get("wake_phrase") or _as_dict(cfg.get("api")).get("wake_phrase") or "Hey Soleneth",
                "sleep_phrase": audio_cfg.get("sleep_phrase") or "Soleneth stop listening",
                "preferred_language": audio_cfg.get("preferred_language", cfg.get("preferred_language", "en-US")),
                "vad_silence_ms": audio_cfg.get("vad_silence_ms", 1400),
                "software_gating": bool(audio_cfg.get("software_gate", False)),
                "ducking_enabled": bool(duck_cfg.get("enabled", True)),
                "duck_percentage": duck_cfg.get("duck_percentage", 60),
            }
        except Exception as e:
            logger.debug(f"[HELP_TOOLS] audio_settings hook error: {e}")

    if "games" in requested:
        try:
            gm = getattr(engine, "game_mgr", None) if engine is not None else None
            if gm is None and engine is not None:
                ge = getattr(engine, "game_engine", None)
                gm = getattr(ge, "manager", None) if ge is not None else None
            profiles: List[str] = []
            active_profile = ""
            if gm is not None and isinstance(getattr(gm, "data", None), dict):
                active_profile = str(gm.data.get("active_profile") or "")
                raw_profs = gm.data.get("profiles") or {}
                if isinstance(raw_profs, dict):
                    profiles = sorted(str(k) for k in raw_profs.keys())[:25]
            state["games"] = {
                "active_profile": active_profile or None,
                "linked_profiles": profiles,
            }
        except Exception as e:
            logger.debug(f"[HELP_TOOLS] games hook error: {e}")

    if "skills" in requested:
        try:
            skill_lib = getattr(dispatcher, "skill_library", None) if dispatcher is not None else None
            names: List[str] = []
            if skill_lib is not None and callable(getattr(skill_lib, "list_skills", None)):
                raw = skill_lib.list_skills()
                if isinstance(raw, list):
                    for s in raw[:25]:
                        if isinstance(s, dict) and s.get("name"):
                            names.append(str(s["name"]))
                        elif isinstance(s, str):
                            names.append(s)
            state["skills"] = {"count": len(names), "names": names}
        except Exception as e:
            logger.debug(f"[HELP_TOOLS] skills hook error: {e}")

    if "projects" in requested:
        try:
            ps = getattr(engine, "project_service", None) if engine is not None else None
            p_data = getattr(ps, "data", {}) if ps is not None else {}
            if isinstance(p_data, dict):
                projs = p_data.get("projects") or {}
                state["projects"] = {
                    "active_project": p_data.get("active_project") or None,
                    "project_ids": sorted(str(k) for k in projs.keys())[:25] if isinstance(projs, dict) else [],
                }
        except Exception as e:
            logger.debug(f"[HELP_TOOLS] projects hook error: {e}")

    if "campaigns" in requested:
        try:
            ts = getattr(engine, "ttrpg_service", None) if engine is not None else None
            manifest = getattr(ts, "manifest", {}) if ts is not None else {}
            if isinstance(manifest, dict):
                camps = manifest.get("campaigns") or {}
                camp_ids = sorted(str(k) for k in camps.keys())[:25] if isinstance(camps, dict) else []
                state["campaigns"] = {
                    "active_campaign": manifest.get("active_campaign") or None,
                    "campaigns": camp_ids,
                }
        except Exception as e:
            logger.debug(f"[HELP_TOOLS] campaigns hook error: {e}")

    if "integrations" in requested:
        try:
            replay_cfg = _as_dict(integ_cfg.get("replay_capture"))
            state["integrations"] = {
                "media_controller_enabled": bool(_as_dict(integ_cfg.get("media_controller")).get("enabled", True)),
                "desktop_notifications_enabled": bool(_as_dict(integ_cfg.get("desktop_notifications")).get("enabled", True)),
                "email_monitoring_enabled": bool(_as_dict(integ_cfg.get("email_monitoring")).get("enabled", True)),
                "streaming_enabled": bool(_as_dict(integ_cfg.get("streaming")).get("enabled", True)),
                "replay_capture_enabled": bool(replay_cfg.get("enabled", True)),
                "replay_backend": str(replay_cfg.get("backend", "shadowplay")),
                "hardware_telemetry_enabled": bool(hw_cfg.get("enabled", True)),
            }
        except Exception as e:
            logger.debug(f"[HELP_TOOLS] integrations hook error: {e}")

    if "whitelist" in requested:
        try:
            wl_getter = getattr(dispatcher, "whitelist_getter", None) if dispatcher is not None else None
            items: List[str] = []
            if callable(wl_getter):
                raw_wl = wl_getter()
                if isinstance(raw_wl, (list, tuple, set)):
                    items = sorted(str(x) for x in raw_wl if str(x).strip())[:30]
            state["whitelist"] = {"count": len(items), "apps": items}
        except Exception as e:
            logger.debug(f"[HELP_TOOLS] whitelist hook error: {e}")

    return state


def register_help_tools(
    dispatcher: Any,
    engine: Any = None,
    knowledge_base: Optional[HelpKnowledgeBase] = None,
) -> HelpKnowledgeBase:
    """Registers `lookup_soleneth_help` onto the given dispatcher and returns the HelpKnowledgeBase."""
    kb = knowledge_base or HelpKnowledgeBase()

    def lookup_soleneth_help(
        query: str = "",
        category: str = "",
        include_live_state: bool = True,
        max_results: int = 2,
    ) -> Dict[str, Any]:
        res = kb.search(
            query=query,
            category=category,
            max_results=max_results,
        )
        if include_live_state:
            hooks: Set[str] = set()
            for topic in res.get("matches") or []:
                for h in topic.get("live_state_hooks") or []:
                    hooks.add(str(h))
            if res.get("mode") == "catalog" and not hooks:
                hooks.update(("active_mode", "integrations"))
            live_state = collect_live_state(hooks, engine=engine, dispatcher=dispatcher)
            if live_state:
                res["live_state"] = live_state
        return res

    dispatcher.register_tool(
        "lookup_soleneth_help",
        LOOKUP_SOLENETH_HELP_DECLARATION,
        lookup_soleneth_help,
    )
    return kb
