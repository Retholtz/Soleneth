import asyncio

import collections

import json

import os

import queue

import re

import secrets

import sys

import threading

import time

import sounddevice as sd

from typing import Optional, Any, Dict, List

import psutil



from core.game_manager import GameManager

from core.audio_stream import (

    FOLLOW_WINDOWS_DEFAULT_NAME,

    FOLLOW_WINDOWS_DEFAULT_VALUE,

    _clean_device_label_to_name,

    get_available_audio_devices,

    get_windows_audio_fingerprint,

    is_follow_windows_default,

    resolve_valid_audio_devices,

)

from core.engine import SolenethEngine, GEMINI_VOICES, ACCENT_DIRECTIVES

from core.logger import (

    get_logger,

    register_ui_log_callback,

    get_recent_logs,

    clear_memory_logs,

    open_logs_folder,

    export_diagnostic_logs_zip,

)

from security.crypto import protect_secret, unprotect_secret

from core.config_manager import (
    VALID_COMPANION_TTL_HOURS,
    clamp_playback_speed,
    normalize_companion_connection_mode,
    normalize_voice_pace,
    sync_config_schema,
    save_config_atomic,
)
import inspect
import socket

logger = get_logger("Bridge")


class GuiBridge:

    """

    Exposes a clean JSON-RPC interface to pywebview's JavaScript runtime,

    handling configuration, hardware enumeration, engine lifecycle, and telemetry.

    All internal non-RPC fields are prefixed with '_' to prevent pywebview reflection loops.

    """

    def __init__(self, config_path: Any = None, loop: Optional[asyncio.AbstractEventLoop] = None, engine: Any = None):
        from core.paths import is_frozen, user_data_path
        if config_path is None:
            config_path = user_data_path("config.json")
        elif not isinstance(config_path, str):
            engine = config_path
            config_path = user_data_path("config.json")
        elif config_path == "config.json" and is_frozen():
            config_path = user_data_path("config.json")



        self._config_path = config_path

        if loop:

            self._loop = loop

        else:

            try:

                self._loop = asyncio.get_running_loop()

            except RuntimeError:

                self._loop = asyncio.new_event_loop()

        self._window = None

        self._overlay_window = None

        self._media_window = None

        self._overlay_visible = False

        self._hud_bridge = None
        self._hud_window = None
        self._update_in_progress = False

        self._current_hud_mode = "normal"
        self._pre_media_hud_mode = "normal"

        self._js_lock = threading.Lock()
        self._js_event_queue: "queue.Queue[Optional[str]]" = queue.Queue()
        self._js_dispatcher_thread: Optional[threading.Thread] = None
        self._is_shutting_down = False

        self._config_lock = threading.RLock()

        self._stop_audio_watcher = threading.Event()

        self._audio_watcher_thread = None

        self._setup_mic_lock = threading.Lock()
        self._setup_mic_stream = None
        self._setup_mic_level = 0.0

        self._config = self._load_config()

        self._current_hud_mode = self._config.get("ui", {}).get("hud_mode", "normal")

        if engine is not None:

            self._engine = engine

            self.engine = engine

        else:

            self._engine = SolenethEngine(

                config_getter=self.get_raw_config,

                on_event=self._on_engine_event,

                on_whitelist_update=self.update_whitelist

            )

            self._engine._loop = self._loop

            self.engine = self._engine

        if hasattr(self.engine, "game_mgr") and self.engine.game_mgr is not None:

            self.game_mgr = self.engine.game_mgr

        else:

            self.game_mgr = GameManager()

            if self.engine is not None:

                try:

                    self.engine.game_mgr = self.game_mgr

                except Exception:

                    pass



        from core.program_manager import ProgramManager

        if hasattr(self.engine, "program_mgr") and self.engine.program_mgr is not None:

            self.program_mgr = self.engine.program_mgr

        else:

            self.program_mgr = ProgramManager()

            if self.engine is not None:

                try:

                    self.engine.program_mgr = self.program_mgr

                except Exception:

                    pass

        from core.project_service import ProjectService
        from core.notebooklm_service import NotebookLMService

        if hasattr(self.engine, "project_service") and self.engine.project_service is not None and isinstance(self.engine.project_service, ProjectService):
            self.project_service = self.engine.project_service
        else:
            self.project_service = ProjectService()
            if self.engine is not None:
                try:
                    self.engine.project_service = self.project_service
                except Exception:
                    pass

        if hasattr(self.engine, "notebooklm_service") and self.engine.notebooklm_service is not None and isinstance(self.engine.notebooklm_service, NotebookLMService):
            self.notebooklm_service = self.engine.notebooklm_service
        else:
            self.notebooklm_service = NotebookLMService()
            if self.engine is not None:
                try:
                    self.engine.notebooklm_service = self.notebooklm_service
                except Exception:
                    pass

        from core.ttrpg_service import TTRPGService
        if hasattr(self.engine, "ttrpg_service") and self.engine.ttrpg_service is not None and isinstance(self.engine.ttrpg_service, TTRPGService):
            self.ttrpg_service = self.engine.ttrpg_service
        else:
            self.ttrpg_service = TTRPGService(client_getter=lambda: getattr(self.engine, "client", None))
            if self.engine is not None:
                try:
                    self.engine.ttrpg_service = self.ttrpg_service
                except Exception:
                    pass
        try:
            def _handle_ttrpg_voices_updated(payload: dict):
                if getattr(self, "engine", None) is not None:
                    try:
                        self.engine._reset_context_flag = True
                    except Exception:
                        pass
                self._on_engine_event("ttrpg_voices_updated", payload)
            self.ttrpg_service.on_voices_updated = _handle_ttrpg_voices_updated
        except Exception:
            pass



        orig_cb = self.game_mgr.on_game_mode_changed

        def _bridge_on_game_mode_changed(enabled: bool, game_id: str, game_name: str, is_running: bool = False):

            if callable(orig_cb):

                try:

                    orig_cb(enabled, game_id, game_name, is_running)

                    return

                except TypeError:

                    try:

                        orig_cb(enabled, game_id, game_name)

                        return

                    except Exception:

                        pass

                except Exception:

                    pass

            prof = self.game_mgr.get_profile(game_id) if game_id else None
            fps_mon = bool(prof.get("fps_monitoring", True)) if prof else True
            self._on_engine_event("game_mode_changed", {

                "enabled": enabled,

                "game_mode_enabled": enabled,

                "active_profile": game_id,

                "game_id": game_id,

                "display_name": game_name,

                "game_name": game_name,

                "is_running": is_running,

                "fps_monitoring": fps_mon

            })

        self.game_mgr.on_game_mode_changed = _bridge_on_game_mode_changed



        def _bridge_on_game_added(game_id: str, profile: dict):

            if hasattr(self, "program_mgr") and self.program_mgr:

                try:

                    self.program_mgr.sync_from_games(game_profiles={game_id: profile})

                except Exception as e:

                    logger.debug(f"[GUI_BRIDGE] on_game_added program sync error: {e}")

        self.game_mgr.on_game_added = _bridge_on_game_added

        from core.oauth_manager import get_oauth_manager

        self._oauth_mgr = get_oauth_manager()

        self._oauth_mgr.on_status_change = lambda status: self._on_engine_event("oauth_status_updated", status)

        self._sync_service = None

        if self._engine is not None:
            try:
                self._engine.vr_hud_handler = self.handle_vr_hud_command
            except Exception:
                pass
            hm = getattr(self._engine, "hotkey_manager", None)
            if hm is not None:
                hm.is_vr_active = lambda: bool(getattr(self, "_hud_bridge", None) and self._hud_bridge.is_vr_active())
                hm.is_game_mode_active = lambda: bool(getattr(self, "game_mgr", None) and self.game_mgr.is_game_mode_active())
                hm.on_plotter_next_hop = self._on_plotter_next_hop_hotkey
                self._sync_plotter_next_hop_hotkey()
            ge = getattr(self._engine, "game_engine", None)
            te = getattr(ge, "trigger_engine", None) if ge else None
            if te is not None:
                te.vr_preset_callback = lambda gid, preset: self.apply_vr_preset(preset, game_id=gid)

        try:
            from tools.os_controls import set_vr_hud_tool_handler
            set_vr_hud_tool_handler(self.handle_vr_hud_tool)
        except Exception:
            pass

        register_ui_log_callback(self._on_log_record)

        self._last_audio_fp = get_windows_audio_fingerprint()

        self.start_audio_watcher()

        self._init_companion_deck()



    def start_audio_watcher(self, force: bool = False):

        """Starts background audio hotplug watcher thread."""

        # Skip background hardware threads during test discovery/runs

        if not force and (os.environ.get("SOLENETH_TESTING") == "1" or "unittest" in sys.modules):

            return



        self._stop_audio_watcher.clear()

        self._audio_watcher_thread = threading.Thread(

            target=self._audio_hotplug_watcher_loop,

            daemon=True,

            name="AudioHotplugWatcher"

        )

        self._audio_watcher_thread.start()



    def stop_audio_watcher(self):

        """Signals background thread to terminate before shutdown."""

        self._stop_audio_watcher.set()

        try:
            self.stop_setup_mic_monitor()
        except Exception:
            pass

        if self._audio_watcher_thread and self._audio_watcher_thread.is_alive():

            self._audio_watcher_thread.join(timeout=2.0)



    # Backwards compatibility aliases

    _start_audio_device_watcher = start_audio_watcher

    _stop_audio_device_watcher = stop_audio_watcher



    def _audio_hotplug_watcher_loop(self):

        while not self._stop_audio_watcher.is_set():

            # Check devices without blocking exit

            if self._stop_audio_watcher.wait(timeout=2.0):

                break



            # Synchronize configuration updates

            with self._config_lock:

                # Safely inspect and mutate device preferences

                self._sync_active_audio_devices()



            # Health Watchdog: Revive audio engine streams if invalidated by OS or stalled

            if os.environ.get("SOLENETH_TESTING") != "1":

                try:

                    eng = getattr(self, "_engine", None)

                    aud = getattr(eng, "audio", None) if eng else None

                    if aud and getattr(aud, "_running", False):

                        out_s = getattr(aud, "out_stream", None)

                        if out_s is not None and hasattr(aud, "ensure_output_stream_healthy"):

                            aud.ensure_output_stream_healthy()

                except Exception:

                    pass



    def _sync_active_audio_devices(self):

        try:

            fp = get_windows_audio_fingerprint()

            if fp is None or fp == self._last_audio_fp:

                return



            prev_fp = self._last_audio_fp

            self._last_audio_fp = fp



            avail = get_available_audio_devices(force_refresh=True)

            inputs = avail.get("inputs", [])

            outputs = avail.get("outputs", [])



            curr_def_in = next((d for d in inputs if d.get("is_default")), inputs[0] if inputs else None)

            curr_def_out = next((d for d in outputs if d.get("is_default")), outputs[0] if outputs else None)



            aud_cfg = self._config.setdefault("audio", {})

            cfg_in_name = aud_cfg.get("input_device_name", "")

            cfg_out_name = aud_cfg.get("output_device_name", "")



            def _match_configured_device(configured_label: str, candidates: list):

                clean_target = _clean_device_label_to_name(configured_label).lower()

                if not clean_target or clean_target in ("default", "system default"):

                    return None

                for d in candidates:

                    if d["name"].strip().lower() == clean_target:

                        return d

                for d in candidates:

                    dn = d["name"].strip().lower()

                    if clean_target in dn or dn in clean_target:

                        return d

                return None



            follow_in = is_follow_windows_default(cfg_in_name)
            follow_out = is_follow_windows_default(cfg_out_name)

            # Follow Windows Default when configured; otherwise preserve the user's explicitly
            # selected mic/speaker whenever it is still connected, even if SteamVR or another
            # app temporarily changes Windows' default audio device. Fall back to active Windows
            # default only if the configured device was unplugged.
            matched_in = None if follow_in else _match_configured_device(cfg_in_name, inputs)
            selected_in = curr_def_in if follow_in else (matched_in if matched_in is not None else curr_def_in)

            matched_out = None if follow_out else _match_configured_device(cfg_out_name, outputs)
            selected_out = curr_def_out if follow_out else (matched_out if matched_out is not None else curr_def_out)

            if selected_in:
                aud_cfg["input_device_index"] = selected_in["index"]
                aud_cfg["input_device_name"] = FOLLOW_WINDOWS_DEFAULT_NAME if follow_in else selected_in["label"]
            if selected_out:
                aud_cfg["output_device_index"] = selected_out["index"]
                aud_cfg["output_device_name"] = FOLLOW_WINDOWS_DEFAULT_NAME if follow_out else selected_out["label"]

            try:
                save_config_atomic(self._config, self._config_path)
            except Exception:
                pass

            # Hot-swap active AudioPipeline streams only if the resolved device index actually changed
            if (
                self._engine
                and self._engine.audio
                and selected_in
                and selected_out
                and (
                    self._engine.audio.input_device != selected_in["index"]
                    or self._engine.audio.output_device != selected_out["index"]
                )
            ):
                # Restore any attenuated background app volumes before swapping output devices
                # so switching Speakers <-> Headphones never orphans a ducked game volume in Windows Mixer.
                try:
                    ducker = getattr(self._engine, "audio_ducking_service", None) if self._engine else None
                    if ducker is not None and hasattr(ducker, "restore_all"):
                        ducker.restore_all()
                except Exception:
                    pass

                self._engine.audio.switch_devices(selected_in["index"], selected_out["index"])

            logger.info(
                f"[AUDIO HOTPLUG] Active hardware updated -> Mic: {aud_cfg.get('input_device_name')} | "
                f"Speaker: {aud_cfg.get('output_device_name')}"
            )

            self._on_engine_event(
                "audio_devices_updated",
                {
                    "inputs": inputs,
                    "outputs": outputs,
                    "selected_input_index": aud_cfg.get("input_device_index"),
                    "selected_input_name": aud_cfg.get("input_device_name"),
                    "active_input_name": selected_in["name"] if selected_in else "",
                    "selected_output_index": aud_cfg.get("output_device_index"),
                    "selected_output_name": aud_cfg.get("output_device_name"),
                    "active_output_name": selected_out["name"] if selected_out else "",
                },
            )

        except Exception as e:

            logger.debug(f"Audio hardware watcher error: {e}")



    def update_config_value(self, key: str, value: any):

        with self._config_lock:

            self._config[key] = value

            save_config_atomic(self._config, self._config_path)





    @property

    def config(self) -> dict:

        with self._config_lock:

            return self._config



    def set_window(self, window):

        self._window = window



    def set_overlay_window(self, window):

        self._overlay_window = window

        if self._engine:

            self._engine.hud_window = window
        self._get_in_app_media_service()

    def set_media_window(self, window):
        """Legacy no-op kept for backwards compatibility; media is embedded in overlay_window."""
        self._media_window = window
        self._get_in_app_media_service()

    def _get_in_app_media_service(self):
        eng = getattr(self, "_engine", None) or getattr(self, "engine", None)
        svc = getattr(eng, "in_app_media_service", None) if eng is not None else None
        if svc is not None and hasattr(svc, "set_ui_action_callback"):
            svc.set_ui_action_callback(self._handle_in_app_media_ui_action)
        return svc

    def _handle_in_app_media_ui_action(self, action: str, payload: Optional[dict] = None) -> None:
        act = str(action or "").strip().lower()
        pl = payload if isinstance(payload, dict) else {}
        in_app = self._get_in_app_media_service()

        if act == "enter_media_mode":
            submode = "full" if str(pl.get("submode") or "").lower() == "full" else "pip"
            activate = bool(pl.get("activate", False))
            cur = getattr(self, "_current_hud_mode", "normal")
            if cur != "media":
                self._pre_media_hud_mode = cur if cur in ("dot", "mini", "normal", "max") else "normal"
            if in_app is not None:
                in_app.set_media_submode(submode)
            self._overlay_visible = True
            self.set_mode("media", persist=False)
            if activate and getattr(self, "_overlay_window", None) is not None:
                try:
                    native = getattr(self._overlay_window, "native", None)
                    if native is not None and hasattr(native, "BeginInvoke"):
                        from System import Action

                        def _act():
                            try:
                                if not native.Visible:
                                    native.Show()
                                native.Activate()
                            except Exception:
                                pass

                        if getattr(native, "InvokeRequired", True):
                            native.BeginInvoke(Action(_act))
                        else:
                            _act()
                except Exception:
                    pass
        elif act == "set_media_submode":
            submode = "full" if str(pl.get("submode") or "").lower() == "full" else "pip"
            self.set_media_submode(submode)
        elif act == "exit_media_mode":
            self.exit_media_mode()
        elif act == "exit_media_mode_if_active":
            if getattr(self, "_current_hud_mode", "normal") == "media":
                self.exit_media_mode()
        elif act == "show_media_hub":
            cur = getattr(self, "_current_hud_mode", "normal")
            if cur != "media":
                self._pre_media_hud_mode = cur if cur in ("dot", "mini", "normal", "max") else "normal"
            if in_app is not None:
                in_app.sync_child_webview_layout(visible=False)
            self._overlay_visible = True
            self.set_mode("media", persist=False)
            self._on_engine_event("media_hub_updated", self.get_media_hub_data())
        elif act == "save_media_position":
            hb = getattr(self, "_hud_bridge", None)
            if hb is not None:
                try:
                    if hasattr(hb, "clamp_and_save_hud_position"):
                        hb.clamp_and_save_hud_position(mode="media", margin=8)
                    elif hasattr(hb, "save_hud_position"):
                        hb.save_hud_position(mode="media")
                except Exception:
                    pass

    def set_media_submode(self, submode: str) -> dict:
        norm = "full" if str(submode or "").strip().lower() == "full" else "pip"
        in_app = self._get_in_app_media_service()
        if in_app is not None:
            in_app.set_media_submode(norm)
        if getattr(self, "_current_hud_mode", "normal") == "media":
            self.set_mode("media", persist=False)
        return {"success": True, "submode": norm}

    def exit_media_mode(self) -> dict:
        target = getattr(self, "_pre_media_hud_mode", "normal")
        if target not in ("dot", "mini", "normal", "max"):
            target = "normal"
        in_app = self._get_in_app_media_service()
        if in_app is not None:
            in_app.sync_child_webview_layout(visible=False)
        self.set_mode(target, persist=False)
        return {"success": True, "mode": target}

    def _get_media_controller_service(self):
        eng = getattr(self, "_engine", None) or getattr(self, "engine", None)
        return getattr(eng, "media_service", None) if eng is not None else None

    def get_streaming_accounts_status(self) -> dict:
        svc = self._get_in_app_media_service()
        if svc is None:
            from core.in_app_media_service import InAppMediaService
            svc = InAppMediaService(settings=self.get_raw_config())
        return {"success": True, **svc.get_accounts_status()}

    def set_streaming_default_service(self, service_key: str) -> dict:
        svc = self._get_in_app_media_service()
        if svc is None:
            return {"success": False, "error": "Streaming media service is not initialized."}
        return svc.set_default_service(service_key)

    def set_streaming_radio_audio_only(self, enabled: bool) -> dict:
        svc = self._get_in_app_media_service()
        if svc is None:
            return {"success": False, "error": "Streaming media service is not initialized."}
        return svc.set_radio_audio_only(bool(enabled))

    def get_media_hub_data(self) -> dict:
        svc = self._get_in_app_media_service()
        if svc is None:
            return {"has_linked": False, "music": [], "video": [], "showing_hub": True}
        return svc.get_linked_services_hub()

    def show_media_hub(self) -> dict:
        svc = self._get_in_app_media_service()
        if svc is None:
            return {"success": False, "has_linked": False, "music": [], "video": []}
        res = svc.show_media_hub()
        self._on_engine_event("media_hub_updated", self.get_media_hub_data())
        return res

    def launch_media_hub_service(self, service_key: str) -> dict:
        svc = self._get_in_app_media_service()
        if svc is None:
            return {"success": False, "error": "Streaming media service is not initialized."}
        res = svc.launch_from_hub(service_key)
        self._on_engine_event("media_hub_updated", self.get_media_hub_data())
        return res

    def _emit_media_hub_update(self) -> None:
        try:
            self._on_engine_event("media_hub_updated", self.get_media_hub_data())
        except Exception:
            pass

    def set_streaming_service_enabled(self, service_key: str, enabled: bool) -> dict:
        svc = self._get_in_app_media_service()
        if svc is None:
            return {"success": False, "error": "Streaming media service is not initialized."}
        res = svc.set_service_enabled(service_key, bool(enabled))
        self._emit_media_hub_update()
        return res

    def open_streaming_service_signin(self, service_key: str) -> dict:
        svc = self._get_in_app_media_service()
        if svc is None:
            return {"success": False, "error": "Streaming media service is not initialized."}
        res = svc.open_service_signin(service_key)
        self._emit_media_hub_update()
        return res

    def open_streaming_player_window(self, service_key: str = "") -> dict:
        svc = self._get_in_app_media_service()
        if svc is None:
            return {"success": False, "error": "Streaming media service is not initialized."}
        res = svc.open_player_window(service_key or None)
        self._emit_media_hub_update()
        return res

    def disconnect_streaming_service(self, service_key: str) -> dict:
        svc = self._get_in_app_media_service()
        if svc is None:
            return {"success": False, "error": "Streaming media service is not initialized."}
        res = svc.disconnect_service(service_key)
        self._emit_media_hub_update()
        return res

    def get_hud_media_state(self, broadcast_if_changed: bool = True) -> dict:
        media_svc = self._get_media_controller_service()
        res: dict = {"active": False}
        if media_svc is None:
            in_app = self._get_in_app_media_service()
            if in_app is not None and in_app.is_active():
                st = in_app.get_now_playing_state()
                res = st if isinstance(st, dict) else {"active": False}
        else:
            try:
                raw = self._run_async_coro(media_svc.get_hud_media_state(), timeout=4.0)
                res = raw if isinstance(raw, dict) else {"active": False}
            except Exception:
                res = {"active": False}

        try:
            sig = (
                bool(res.get("active")),
                str(res.get("title") or ""),
                str(res.get("artist") or ""),
                str(res.get("playback_status") or ""),
                str(res.get("tab_kind") or ""),
                str(res.get("service_key") or ""),
                res.get("volume"),
                bool(res.get("liked")),
                bool(res.get("is_pip")),
                str(res.get("media_submode") or ""),
                len(str(res.get("artwork_url") or "")),
            )
            prev_sig = getattr(self, "_last_companion_media_sig", None)
            if sig != prev_sig:
                self._last_companion_media_sig = sig
                if broadcast_if_changed and (prev_sig is not None or bool(res.get("active"))):
                    if hasattr(self, "_on_engine_event"):
                        self._on_engine_event("media_state_updated", {"state": res})
                    else:
                        srv = getattr(self, "_companion_server", None)
                        if srv is not None and getattr(srv, "is_running", False):
                            srv.broadcast("media_state_updated", {"state": res})
        except Exception:
            pass
        return res

    def hud_media_action(self, action: str, payload: Optional[dict] = None) -> dict:
        act = str(action or "").strip().lower()
        pl = payload if isinstance(payload, dict) else {}
        media_svc = self._get_media_controller_service()
        in_app = self._get_in_app_media_service()

        if act == "set_volume":
            try:
                pct = max(0, min(100, int(pl.get("volume", 80))))
            except Exception:
                pct = 80
            source = str(pl.get("source") or "").strip().lower()
            app_id = str(pl.get("source_app_id") or "").strip()
            applied_pct: Optional[int] = None
            if source == "in_app" and in_app is not None:
                applied_pct = in_app.set_volume(pct)
            elif media_svc is not None and app_id:
                ok = media_svc.set_external_app_volume(app_id, pct)
                if ok:
                    applied_pct = pct
            elif in_app is not None and in_app.is_active():
                applied_pct = in_app.set_volume(pct)
            if applied_pct is None:
                return {"success": False, "error": "No controllable audio session found."}
            state = self.get_hud_media_state()
            if isinstance(state, dict) and state.get("active"):
                state = dict(state)
                state["volume"] = applied_pct
            self._on_engine_event("media_state_updated", {"state": state})
            return {"success": True, "volume": applied_pct, "state": state}

        if media_svc is not None:
            try:
                ok, msg = self._run_async_coro(
                    media_svc.execute_transport_command(act, fallback_to_media_key=True),
                    timeout=5.0,
                )
                state = self.get_hud_media_state()
                self._on_engine_event("media_state_updated", {"state": state})
                return {"success": bool(ok), "message": msg, "state": state}
            except Exception as exc:
                return {"success": False, "error": str(exc)}

        if in_app is not None:
            ok, msg = in_app.control(act)
            state = in_app.get_now_playing_state() or {"active": False}
            self._on_engine_event("media_state_updated", {"state": state})
            return {"success": bool(ok), "message": msg, "state": state}

        return {"success": False, "error": "Media controller unavailable."}



    def _is_window_ready(self, win) -> bool:

        """Returns True only if the PyWebView window has a native handle and has finished loading."""

        if not win:

            return False

        if not getattr(win, "native", None):

            return False

        if hasattr(win, "events"):
            if hasattr(win.events, "shown") and hasattr(win.events.shown, "is_set"):
                if not win.events.shown.is_set():
                    return False
            if hasattr(win.events, "loaded") and hasattr(win.events.loaded, "is_set"):
                return win.events.loaded.is_set()

        return True



    def set_hud_bridge(self, hud_bridge):

        self._hud_bridge = hud_bridge

    def set_hud_window(self, hud_window):

        self._hud_window = hud_window



    def update_whitelist(self, new_whitelist: list) -> dict:

        """Updates security app_whitelist in config, persists to disk, and pushes config_updated event."""

        with self._config_lock:

            try:

                self._config.setdefault("security", {})["app_whitelist"] = new_whitelist

                save_config_atomic(self._config, self._config_path)

                self._on_engine_event("config_updated", self._config)

                return {"success": True}

            except Exception as e:

                print(f"[WHITELIST UPDATE ERROR] {e}")

                return {"success": False, "error": str(e)}





    def _load_config(self) -> dict:

        cfg = {}

        if os.path.exists(self._config_path):

            try:

                with open(self._config_path, "r", encoding="utf-8") as f:

                    cfg = json.load(f)

            except Exception as e:

                print(f"[CONFIG LOAD ERROR] {e}")

        return sync_config_schema(cfg)



    def get_raw_config(self) -> dict:

        with self._config_lock:

            return self._config



    def _ensure_js_dispatcher(self):
        """Lazily starts the single FIFO UI event dispatcher thread."""
        if not hasattr(self, "_js_event_queue") or self._js_event_queue is None:
            self._js_event_queue = queue.Queue()
        worker = getattr(self, "_js_dispatcher_thread", None)
        if worker is not None and worker.is_alive():
            return
        with self._js_lock:
            worker = getattr(self, "_js_dispatcher_thread", None)
            if worker is not None and worker.is_alive():
                return

            def _worker_loop():
                while True:
                    payload = self._js_event_queue.get()
                    if payload is None:
                        break
                    if getattr(self, "_is_shutting_down", False):
                        continue
                    with self._js_lock:
                        if getattr(self, "_is_shutting_down", False):
                            continue
                        # Dispatch to Main Window
                        if self._is_window_ready(self._window):
                            try:
                                js_code = f"if (window.solenethUI && window.solenethUI.handleEvent) {{ window.solenethUI.handleEvent({payload}); }}"
                                self._window.evaluate_js(js_code)
                            except Exception as e:
                                logger.debug(f"[BRIDGE DISPATCH MAIN ERROR] {e}")

                        # Dispatch to Floating Overlay Window
                        if self._is_window_ready(self._overlay_window):
                            try:
                                overlay_js = f"if (window.solenethOverlay && window.solenethOverlay.handleEvent) {{ window.solenethOverlay.handleEvent({payload}); }}"
                                self._overlay_window.evaluate_js(overlay_js)
                            except Exception as e:
                                logger.debug(f"[BRIDGE DISPATCH OVERLAY ERROR] {e}")

            t = threading.Thread(target=_worker_loop, daemon=True, name="Soleneth-UIEventDispatcher")
            self._js_dispatcher_thread = t
            t.start()

    def _run_async_coro(self, coro, close_services=(), timeout: float = 30.0):
        """
        Executes an async coroutine safely from synchronous GuiBridge methods without
        leaking aiohttp.ClientSession instances across ephemeral event loops.
        """
        loop = getattr(self, "_loop", None)
        if loop is not None and loop.is_running():
            try:
                fut = asyncio.run_coroutine_threadsafe(coro, loop)
                return fut.result(timeout=timeout)
            except Exception:
                try:
                    coro.close()
                except Exception:
                    pass
                raise

        async def _runner():
            try:
                return await coro
            finally:
                for svc in close_services:
                    if svc is not None and hasattr(svc, "close"):
                        try:
                            await svc.close()
                        except Exception:
                            pass

        return self._run_coro_in_fresh_loop(_runner(), timeout=timeout)

    def _run_coro_in_fresh_loop(self, coro, timeout: float = 30.0):
        """Runs a coroutine in a fresh asyncio event loop, hopping to a worker thread if the caller is already inside a running loop."""
        try:
            asyncio.get_running_loop()
            in_running_loop = True
        except RuntimeError:
            in_running_loop = False

        if not in_running_loop:
            return asyncio.run(coro)

        result_box: Dict[str, Any] = {}
        err_box: Dict[str, BaseException] = {}

        def _worker():
            try:
                result_box["value"] = asyncio.run(coro)
            except BaseException as exc:
                err_box["exc"] = exc

        t = threading.Thread(target=_worker, daemon=True, name="Soleneth-AsyncCoroWorker")
        t.start()
        t.join(timeout=timeout)
        if t.is_alive():
            raise TimeoutError(f"Async operation timed out after {timeout}s.")
        if "exc" in err_box:
            raise err_box["exc"]
        return result_box.get("value")

    def _on_engine_event(self, event_type: str, data: dict):

        """Pushes events to both the Main Window and Floating Overlay JavaScript runtimes in strict FIFO order."""

        if getattr(self, "_is_shutting_down", False):
            return

        try:

            if event_type == "hud_cycle_mode":

                self.cycle_hud_mode()

                return

            if event_type == "vr_hud_reset":
                self.reset_vr_settings()
                return

            if event_type == "vr_hud_voice_command" and isinstance(data, dict):
                self.handle_vr_hud_command(data)
                return



            if event_type == "status" and isinstance(data, dict):
                self._last_status_event = dict(data)
                st_str = str(data.get("state") or "standby")
                self._companion_last_status = {
                    "state": st_str,
                    "message": str(data.get("message") or ""),
                }
                if getattr(self, "_companion_server", None) is not None:
                    self._companion_server.broadcast("status", dict(self._companion_last_status))
                hud_b = getattr(self, "_hud_bridge", None)
                if hud_b is not None and hasattr(hud_b, "set_dot_status"):
                    try:
                        hud_b.set_dot_status(state=st_str)
                    except Exception:
                        pass

            if event_type == "chat_event" and isinstance(data, dict):
                entry = {
                    "type": str(data.get("type") or "assistant"),
                    "speaker_name": str(data.get("speaker_name") or ""),
                    "speaker_position": str(data.get("speaker_position") or ""),
                    "speaker_label": str(data.get("speaker_label") or ""),
                    "ambient_radio": bool(data.get("ambient_radio", False)),
                    "agent_name": str(data.get("agent_name") or ""),
                    "text": str(data.get("content") or data.get("text") or ""),
                    "timestamp": data.get("timestamp") or time.time(),
                }
                if entry["type"] in ("user", "assistant"):
                    if hasattr(self, "_companion_recent_transcript"):
                        self._companion_recent_transcript.append(entry)
                    if getattr(self, "_companion_server", None) is not None:
                        self._companion_server.broadcast("chat_event", entry)
                hud_b = getattr(self, "_hud_bridge", None)
                if hud_b is not None and hasattr(hud_b, "append_vr_caption") and entry["text"]:
                    try:
                        if entry["type"] == "user":
                            hud_b.append_vr_caption("You", entry["text"])
                        elif entry["type"] == "assistant":
                            vr_lbl = entry["speaker_label"] or entry["speaker_name"] or entry["agent_name"]
                            hud_b.append_vr_caption(f"[{vr_lbl}]" if vr_lbl else "", entry["text"])
                    except Exception:
                        pass

            if event_type in ("transcript", "ai_response", "user_speech", "assistant_response", "caption") and isinstance(data, dict):
                hud_b = getattr(self, "_hud_bridge", None)
                if hud_b is not None and hasattr(hud_b, "append_vr_caption"):
                    txt = data.get("text") or data.get("message") or data.get("transcript") or ""
                    if txt:
                        role = str(data.get("role") or data.get("speaker") or ("You" if event_type == "user_speech" else "")).strip()
                        try:
                            hud_b.append_vr_caption(role, str(txt))
                        except Exception:
                            pass

            if event_type == "mic_status" and isinstance(data, dict):
                hud_b = getattr(self, "_hud_bridge", None)
                if hud_b is not None and hasattr(hud_b, "set_dot_status"):
                    try:
                        if data.get("ptt_active"):
                            hud_b.set_dot_status(state="hearing")
                        else:
                            eng_running = bool(getattr(self._engine, "is_running", False)) if self._engine else False
                            hud_b.set_dot_status(state="listening" if eng_running else "standby")
                    except Exception:
                        pass

            if event_type == "game_mode_changed" and isinstance(data, dict):
                gid = data.get("game_id") or data.get("active_profile") or ""
                prof = self.game_mgr.get_profile(gid) if (gid and hasattr(self, "game_mgr") and self.game_mgr) else None
                if "fps_monitoring" not in data:
                    data["fps_monitoring"] = bool(prof.get("fps_monitoring", True)) if prof else True
                show_fps = bool(data.get("is_running") and data.get("fps_monitoring", True))
                if hasattr(self, "_hud_bridge") and self._hud_bridge and hasattr(self._hud_bridge, "set_mini_fps_visible"):
                    try:
                        self._hud_bridge.set_mini_fps_visible(show_fps)
                    except Exception:
                        pass
                try:
                    self._apply_game_hud_preference(
                        game_id=gid,
                        is_running=bool(data.get("is_running")),
                        profile=prof,
                    )
                except Exception as hud_pref_err:
                    logger.debug(f"[GAME HUD PREF] Error applying game HUD preference: {hud_pref_err}")
                hud_b = getattr(self, "_hud_bridge", None)
                if hud_b is not None and hasattr(hud_b, "set_vr_context"):
                    try:
                        override_on = (
                            bool(self.game_mgr.get_vr_override_enabled(gid))
                            if (gid and hasattr(self, "game_mgr") and self.game_mgr and hasattr(self.game_mgr, "get_vr_override_enabled"))
                            else False
                        )
                        target_vr_ctx = gid if (data.get("is_running") and gid and override_on) else "default"
                        ctx_res = hud_b.set_vr_context(game_id=target_vr_ctx)
                        if ctx_res.get("loaded_saved") and isinstance(ctx_res.get("settings"), dict):
                            self._on_engine_event("vr_settings_updated", self._build_vr_settings_event_payload())
                    except Exception:
                        pass
                if getattr(self, "_companion_server", None) is not None:
                    self._companion_server.broadcast("tabs_updated", self._build_companion_tabs_payload())
                    gname = (prof.get("name") if isinstance(prof, dict) else "") or gid
                    if data.get("is_running"):
                        self._companion_server.notify_game_launched(gid, gname)
                    else:
                        self._companion_server.notify_game_closed(gid)
                self._sync_plotter_next_hop_hotkey(gid if data.get("is_running") else "")

            if event_type in ("game_telemetry_update", "ed_plotter_update", "project_update", "panel_switch_tab", "media_state_updated"):
                srv_ev = getattr(self, "_companion_server", None)
                if srv_ev is not None and (event_type != "media_state_updated" or getattr(srv_ev, "is_running", False)):
                    srv_ev.broadcast(event_type, data if isinstance(data, dict) else {})

            if event_type == "chatter_settings_updated":
                srv = getattr(self, "_companion_server", None)
                if srv is not None and srv.is_running and getattr(self, "game_mgr", None):
                    gid_c = str((data.get("game_id") if isinstance(data, dict) else "") or self.game_mgr.data.get("active_profile") or "").strip()
                    if gid_c:
                        snap_c = self._collect_chatter_settings_snapshot(gid_c)
                        if snap_c.get("ok"):
                            srv.broadcast("chatter_settings_updated", snap_c)

            if event_type in ("ttrpg_state_updated", "initiative_updated", "dice_roll_event"):
                srv = getattr(self, "_companion_server", None)
                if srv is not None and srv.is_running and hasattr(self, "_get_companion_mode"):
                    if self._get_companion_mode() == "ttrpg":
                        payload_ttrpg = self._build_companion_tabs_payload()
                        if event_type == "dice_roll_event" and isinstance(data, dict):
                            payload_ttrpg["dice_roll"] = data
                        srv.broadcast("ttrpg_update", payload_ttrpg)

            if event_type == "config_updated" and isinstance(data, dict):

                from core.config_manager import mask_sensitive_config

                data = mask_sensitive_config(data)
                try:
                    self._sync_dot_overlay_config()
                except Exception:
                    pass



            payload = json.dumps({"type": event_type, "data": data})
            self._ensure_js_dispatcher()
            self._js_event_queue.put_nowait(payload)

        except Exception as err:
            logger.warning(f"[BRIDGE DISPATCH ERROR] {err}")



    def notify(self, event_type: str, data: dict):

        """Dispatches an event payload to attached pywebview windows."""

        self._on_engine_event(event_type, data)



    # =========================================================================

    # Methods exposed to JavaScript (via window.pywebview.api)

    # =========================================================================



    def get_config(self) -> dict:

        """Returns application configuration for the UI (masking encrypted API key)."""

        with self._config_lock:

            cfg = json.loads(json.dumps(self._config))

            cfg["boot_on_startup"] = self._config.get("boot_on_startup", False)

            cfg["start_minimized"] = self._config.get("start_minimized", False)

            cfg["setup_completed"] = bool(self._config.get("setup_completed", False))

            cfg["game_setup_completed"] = dict(self._config.get("game_setup_completed") or {}) if isinstance(self._config.get("game_setup_completed"), dict) else {}

            cfg["auto_check_updates"] = self._config.get("auto_check_updates", True)

            cfg["skipped_update_version"] = self._config.get("skipped_update_version", "")

            from core.version import APP_VERSION, APP_CHANNEL
            cfg["app_version"] = APP_VERSION
            cfg["app_channel"] = APP_CHANNEL

            cfg["vad_trailing_silence_ms"] = self._config.get("vad_trailing_silence_ms", 1400)

            api_cfg = cfg.get("api", {})

            enc_key = api_cfg.get("api_key_encrypted", "")

            decrypted = unprotect_secret(enc_key) if enc_key else os.environ.get("GEMINI_API_KEY", "")

            

            if decrypted:

                if len(decrypted) > 8:

                    masked = decrypted[:4] + "************" + decrypted[-4:]

                else:

                    masked = "********"

                api_cfg["api_key_display"] = masked

                api_cfg["has_key"] = True

            else:

                api_cfg["api_key_display"] = ""

                api_cfg["has_key"] = False



            cfg["api"] = api_cfg

            return cfg



    def update_vad_silence(self, silence_ms: int) -> bool:

        """Saves setting to disk and applies immediately to the audio pipeline."""

        with self._config_lock:

            try:

                silence_ms = int(silence_ms)

                self._config["vad_trailing_silence_ms"] = silence_ms

                if "audio" in self._config and isinstance(self._config["audio"], dict):

                    self._config["audio"]["vad_trailing_silence_ms"] = silence_ms



                save_config_atomic(self._config, self._config_path)



                # Hot-update audio stream detector

                if hasattr(self, "engine") and hasattr(self.engine, "audio_stream") and self.engine.audio_stream:

                    self.engine.audio_stream.set_vad_trailing_silence(silence_ms)

                elif hasattr(self._engine, "audio") and self._engine.audio:

                    self._engine.audio.set_vad_trailing_silence(silence_ms)



                self._on_engine_event("config_updated", self.get_config())

                print(f"[INFO] [GUI_BRIDGE] VAD trailing silence updated to {silence_ms}ms")

                return True

            except Exception as e:

                print(f"[ERROR] [GUI_BRIDGE] Failed to update VAD silence: {e}")

                return False





    def save_config(self, new_config: Optional[dict] = None) -> dict:

        """Encrypts new API key if provided and saves updated configuration."""

        with self._config_lock:

            return self._save_config_locked(new_config)



    def _save_config_locked(self, new_config: Optional[dict] = None) -> dict:

        try:

            old_accent = self._config.get("voice_accent") or self._config.get("api", {}).get("voice_accent")

            old_voice = self._config.get("tts_voice") or self._config.get("api", {}).get("voice_name")

            old_model = self._config.get("primary_model_endpoint") or self._config.get("tier1_fast_model") or self._config.get("api", {}).get("model_id")

            old_live_model = self._config.get("api", {}).get("live_model_id")

            old_prompt = self._config.get("api", {}).get("system_instruction")

            old_agent_name = self._config.get("agent_name") or self._config.get("api", {}).get("agent_name")

            old_temp = self._config.get("api", {}).get("temperature")

            old_chat_images_enabled = bool(
                self._config.get("chat_images_enabled", self._config.get("api", {}).get("chat_images_enabled", False))
            )

            old_preferred_language = (
                (self._config.get("audio") or {}).get("preferred_language")
                or self._config.get("preferred_language")
                or "en-US"
            )
            old_pace = normalize_voice_pace(
                self._config.get(
                    "voice_pace",
                    (self._config.get("api") or {}).get(
                        "voice_pace",
                        self._config.get("voice_playback_speed", self._config.get("tts_speed", "natural")),
                    ),
                ),
                "natural",
            )



            if new_config is None:

                sync_config_schema(self._config)

                save_config_atomic(self._config, self._config_path)

                self._on_engine_event("config_updated", self.get_config())

                return {"success": True, "message": "Settings saved successfully."}







            if "vad_trailing_silence_ms" in new_config:

                silence_ms = int(new_config["vad_trailing_silence_ms"])

                self._config["vad_trailing_silence_ms"] = silence_ms

                if "audio" in self._config and isinstance(self._config["audio"], dict):

                    self._config["audio"]["vad_trailing_silence_ms"] = silence_ms

                if hasattr(self, "engine") and hasattr(self.engine, "audio_stream") and self.engine.audio_stream:

                    self.engine.audio_stream.set_vad_trailing_silence(silence_ms)

                elif hasattr(self._engine, "audio") and self._engine.audio:

                    self._engine.audio.set_vad_trailing_silence(silence_ms)



            # Top-level wake_phrase / kill_phrase / agent_name / startup updates

            for top_key in ("agent_name", "pipeline_mode", "wake_phrase", "kill_phrase", "tts_endpoint", "tts_voice", "voice_pace", "tts_speed", "voice_playback_speed", "voice_favorites", "voice_accent", "wake_word_enabled", "idle_timeout_seconds", "boot_on_startup", "start_minimized", "setup_completed", "auto_check_updates", "skipped_update_version", "primary_model_endpoint", "ttrpg_model_endpoint", "ttrpg_thinking_level", "image_model_endpoint", "image_resolution", "chat_images_enabled", "doc_images_enabled", "max_doc_images", "max_pptx_images", "tier1_fast_model", "tier2_moderate_model", "tier2_moderate_level", "tier2_heavy_model", "tier3_heavy_model", "tier2_thinking_level", "tier3_thinking_level", "tier2_thinking_budget", "stt_model_endpoint", "tts_model_endpoint", "stt_endpoint", "always_on_mode", "mode", "ptt_type", "ptt_key", "ptt_key_display", "ptt_vk", "ptt_modifiers", "hud_mode"):

                if top_key in new_config:

                    self._config[top_key] = new_config[top_key]

            if "image_model_endpoint" in new_config and new_config["image_model_endpoint"]:
                img_m = str(new_config["image_model_endpoint"]).strip()
                self._config["image_model_endpoint"] = img_m
                self._config.setdefault("api", {})["image_model_id"] = img_m
            if "image_resolution" in new_config and new_config["image_resolution"]:
                img_r = str(new_config["image_resolution"]).strip().upper()
                if img_r in ("1K", "2K", "4K"):
                    self._config["image_resolution"] = img_r
                    self._config.setdefault("api", {})["image_resolution"] = img_r
            if "chat_images_enabled" in new_config:
                ci_val = bool(new_config["chat_images_enabled"])
                self._config["chat_images_enabled"] = ci_val
                self._config.setdefault("api", {})["chat_images_enabled"] = ci_val
            if "doc_images_enabled" in new_config:
                di_val = bool(new_config["doc_images_enabled"])
                self._config["doc_images_enabled"] = di_val
                self._config.setdefault("api", {})["doc_images_enabled"] = di_val
            if "max_doc_images" in new_config:
                self._config["max_doc_images"] = new_config["max_doc_images"]
                self._config.setdefault("api", {})["max_doc_images"] = new_config["max_doc_images"]
            if "max_pptx_images" in new_config:
                self._config["max_pptx_images"] = new_config["max_pptx_images"]
                self._config.setdefault("api", {})["max_pptx_images"] = new_config["max_pptx_images"]

            if "tier2_moderate_model" in new_config and new_config["tier2_moderate_model"]:
                mod_val = str(new_config["tier2_moderate_model"]).strip()
                self._config["tier2_moderate_model"] = mod_val
                self._config.setdefault("api", {})["moderate_model_id"] = mod_val
                if ":" in mod_val:
                    m_lvl = mod_val.split(":", 1)[1].strip().lower()
                    if m_lvl == "extra":
                        m_lvl = "xhigh"
                    if m_lvl in ("low", "medium", "high", "xhigh"):
                        self._config["tier2_moderate_level"] = m_lvl
                        self._config.setdefault("api", {})["tier2_moderate_level"] = m_lvl

            if "tier3_heavy_model" in new_config or "tier2_heavy_model" in new_config:
                h_val = str(new_config.get("tier3_heavy_model") or new_config.get("tier2_heavy_model") or "").strip()
                if h_val:
                    self._config["tier3_heavy_model"] = h_val
                    self._config["tier2_heavy_model"] = h_val
                    self._config.setdefault("api", {})["pro_model_id"] = h_val
                    if ":" in h_val:
                        h_lvl = h_val.split(":", 1)[1].strip().lower()
                        if h_lvl == "extra":
                            h_lvl = "xhigh"
                        if h_lvl in ("low", "medium", "high", "xhigh"):
                            self._config["tier2_thinking_level"] = h_lvl
                            self._config["tier3_thinking_level"] = h_lvl
                            self._config.setdefault("api", {})["tier2_thinking_level"] = h_lvl
                            self._config.setdefault("api", {})["tier3_thinking_level"] = h_lvl

            if "primary_model_endpoint" in new_config and new_config["primary_model_endpoint"]:
                pm_val = str(new_config["primary_model_endpoint"]).strip()
                self._config["primary_model_endpoint"] = pm_val
                self._config["tier1_fast_model"] = pm_val
                self._config.setdefault("api", {})["model_id"] = pm_val
                if "pipeline_mode" not in new_config and "pipeline_mode" not in (new_config.get("api") or {}):
                    inferred_pipe = "live" if "live" in pm_val.lower() else "modular"
                    self._config["pipeline_mode"] = inferred_pipe
                    self._config.setdefault("api", {})["pipeline_mode"] = inferred_pipe
                    if inferred_pipe == "live":
                        self._config["api"]["live_model_id"] = pm_val

            if "ttrpg_model_endpoint" in new_config and new_config["ttrpg_model_endpoint"]:
                t_val = str(new_config["ttrpg_model_endpoint"]).strip()
                self._config["ttrpg_model_endpoint"] = t_val
                self._config.setdefault("api", {})["ttrpg_model_id"] = t_val
                if ":" in t_val:
                    t_lvl = t_val.split(":", 1)[1].strip().lower()
                    if t_lvl == "extra":
                        t_lvl = "xhigh"
                    if t_lvl in ("low", "medium", "high", "xhigh"):
                        self._config["ttrpg_thinking_level"] = t_lvl
                        self._config.setdefault("api", {})["ttrpg_thinking_level"] = t_lvl



            if "pipeline_mode" in new_config:

                self._config["pipeline_mode"] = str(new_config["pipeline_mode"]).lower()

                self._config.setdefault("api", {})["pipeline_mode"] = str(new_config["pipeline_mode"]).lower()



            if "mode" in new_config:

                self._config["mode"] = new_config["mode"]

                self._config.setdefault("audio", {})["mode"] = new_config["mode"]

            if "ptt_type" in new_config:

                self._config["ptt_type"] = new_config["ptt_type"]

                self._config.setdefault("audio", {})["ptt_type"] = new_config["ptt_type"]

            if "ptt_key" in new_config:

                self._config["ptt_key"] = new_config["ptt_key"]

                self._config.setdefault("audio", {})["ptt_key"] = new_config["ptt_key"]

            if "ptt_key_display" in new_config:

                self._config["ptt_key_display"] = new_config["ptt_key_display"]

                self._config.setdefault("audio", {})["ptt_key_display"] = new_config["ptt_key_display"]

            if "ptt_vk" in new_config:

                self._config["ptt_vk"] = new_config["ptt_vk"]

                self._config.setdefault("audio", {})["ptt_vk"] = new_config["ptt_vk"]

            if "ptt_modifiers" in new_config:

                self._config["ptt_modifiers"] = new_config["ptt_modifiers"]

                self._config.setdefault("audio", {})["ptt_modifiers"] = new_config["ptt_modifiers"]

            if "ptt_controller_binding" in new_config:

                self._config["ptt_controller_binding"] = new_config["ptt_controller_binding"]

                self._config.setdefault("audio", {})["ptt_controller_binding"] = new_config["ptt_controller_binding"]

            if "ptt_controller_display" in new_config:

                self._config["ptt_controller_display"] = new_config["ptt_controller_display"]

                self._config.setdefault("audio", {})["ptt_controller_display"] = new_config["ptt_controller_display"]

            if "hud_mode" in new_config:

                self._config["hud_mode"] = new_config["hud_mode"]

                self._config.setdefault("ui", {})["hud_mode"] = new_config["hud_mode"]

                self._current_hud_mode = new_config["hud_mode"]

            if "software_gate" in new_config:

                self._config["software_gate"] = bool(new_config["software_gate"])

                self._config.setdefault("audio", {})["software_gate"] = bool(new_config["software_gate"])



            if "primary_model_endpoint" in new_config:

                self._config["primary_model_endpoint"] = new_config["primary_model_endpoint"]

                self._config["tier1_fast_model"] = new_config["primary_model_endpoint"]

                self._config.setdefault("api", {})["model_id"] = new_config["primary_model_endpoint"]



            if "tier2_heavy_model" in new_config:

                self._config["tier2_heavy_model"] = new_config["tier2_heavy_model"]

                self._config.setdefault("api", {})["pro_model_id"] = new_config["tier2_heavy_model"]

                if ":" in str(new_config["tier2_heavy_model"]):

                    lvl = str(new_config["tier2_heavy_model"]).split(":", 1)[1].strip().lower()
                    if lvl == "extra":
                        lvl = "xhigh"

                    if lvl in ("low", "medium", "high", "xhigh"):

                        self._config["tier2_thinking_level"] = lvl
                        self._config["tier3_thinking_level"] = lvl

                        self._config.setdefault("api", {})["tier2_thinking_level"] = lvl
                        self._config.setdefault("api", {})["tier3_thinking_level"] = lvl



            if "tier2_thinking_level" in new_config:

                self._config["tier2_thinking_level"] = new_config["tier2_thinking_level"]

                self._config.setdefault("api", {})["tier2_thinking_level"] = new_config["tier2_thinking_level"]



            if "stt_endpoint" in new_config and new_config["stt_endpoint"]:

                self._config["stt_endpoint"] = new_config["stt_endpoint"]

                self._config["stt_model_endpoint"] = new_config["stt_endpoint"]

                self._config.setdefault("api", {})["stt_endpoint"] = new_config["stt_endpoint"]

                self._config.setdefault("api", {})["stt_model_id"] = new_config["stt_endpoint"]



            if "stt_model_endpoint" in new_config and new_config["stt_model_endpoint"]:

                self._config["stt_model_endpoint"] = new_config["stt_model_endpoint"]

                self._config["stt_endpoint"] = new_config["stt_model_endpoint"]

                self._config.setdefault("api", {})["stt_model_id"] = new_config["stt_model_endpoint"]

                self._config.setdefault("api", {})["stt_endpoint"] = new_config["stt_model_endpoint"]



            if "tts_model_endpoint" in new_config and new_config["tts_model_endpoint"]:

                self._config["tts_model_endpoint"] = new_config["tts_model_endpoint"]

                self._config.setdefault("api", {})["tts_model_id"] = new_config["tts_model_endpoint"]

                self._config.setdefault("api", {})["tts_endpoint"] = new_config["tts_model_endpoint"]

                self._config["tts_endpoint"] = new_config["tts_model_endpoint"]



            if "models" in new_config and isinstance(new_config["models"], dict):

                self._config.setdefault("models", {}).update(new_config["models"])



            if "boot_on_startup" in new_config:

                self._config["boot_on_startup"] = bool(new_config["boot_on_startup"])

            elif "ui" in new_config and "boot_on_startup" in new_config["ui"]:

                self._config["boot_on_startup"] = bool(new_config["ui"]["boot_on_startup"])



            if "start_minimized" in new_config:

                self._config["start_minimized"] = bool(new_config["start_minimized"])

            elif "ui" in new_config and "start_minimized" in new_config["ui"]:

                self._config["start_minimized"] = bool(new_config["ui"]["start_minimized"])

            if "setup_completed" in new_config:

                self._config["setup_completed"] = bool(new_config["setup_completed"])

            if "game_setup_completed" in new_config and isinstance(new_config["game_setup_completed"], dict):

                cur_map = self._config.get("game_setup_completed")
                merged_map = dict(cur_map) if isinstance(cur_map, dict) else {}
                for gk, gv in new_config["game_setup_completed"].items():
                    if gk:
                        merged_map[str(gk).strip()] = bool(gv)
                self._config["game_setup_completed"] = merged_map



            api_cfg = new_config.get("api") or {}

            raw_key_input = str(api_cfg.get("new_api_key") or "").strip()

            if raw_key_input and not raw_key_input.startswith("*") and not raw_key_input.startswith("•"):

                encrypted_key = protect_secret(raw_key_input)

                self._config.setdefault("api", {})["api_key_encrypted"] = encrypted_key

                if getattr(self, "_engine", None) is not None:
                    try:
                        self._engine.genai_client = None
                    except Exception:
                        pass

            

            if "agent_name" in api_cfg:

                agent_name_val = api_cfg["agent_name"].strip() or "Soleneth"

                self._config.setdefault("api", {})["agent_name"] = agent_name_val

                self._config["agent_name"] = agent_name_val

            if "wake_phrase" in api_cfg:

                wp_val = api_cfg["wake_phrase"].strip()

                if wp_val:

                    self._config.setdefault("api", {})["wake_phrase"] = wp_val

                    self._config.setdefault("audio", {})["wake_phrase"] = wp_val

                    self._config["wake_phrase"] = wp_val

            if "model_id" in api_cfg:

                self._config.setdefault("api", {})["model_id"] = api_cfg["model_id"]

            if "moderate_model_id" in api_cfg:

                self._config.setdefault("api", {})["moderate_model_id"] = api_cfg["moderate_model_id"]

                self._config["tier2_moderate_model"] = api_cfg["moderate_model_id"]

            for _api_img_k, _top_img_k in (
                ("image_model_id", "image_model_endpoint"),
                ("image_resolution", "image_resolution"),
                ("chat_images_enabled", "chat_images_enabled"),
                ("doc_images_enabled", "doc_images_enabled"),
                ("max_doc_images", "max_doc_images"),
                ("max_pptx_images", "max_pptx_images"),
            ):
                if _api_img_k in api_cfg:
                    self._config.setdefault("api", {})[_api_img_k] = api_cfg[_api_img_k]
                    self._config[_top_img_k] = api_cfg[_api_img_k]

            if "pipeline_mode" in api_cfg:

                pipe_val = str(api_cfg["pipeline_mode"]).lower()

                self._config.setdefault("api", {})["pipeline_mode"] = pipe_val

                self._config["pipeline_mode"] = pipe_val

            if "stt_model_id" in api_cfg:

                self._config.setdefault("api", {})["stt_model_id"] = api_cfg["stt_model_id"]

            if "tts_model_id" in api_cfg:

                self._config.setdefault("api", {})["tts_model_id"] = api_cfg["tts_model_id"]

            if "live_model_id" in api_cfg:

                self._config.setdefault("api", {})["live_model_id"] = api_cfg["live_model_id"]

            if "stt_endpoint" in api_cfg:

                self._config.setdefault("api", {})["stt_endpoint"] = api_cfg["stt_endpoint"]

            if "tts_endpoint" in api_cfg:

                self._config.setdefault("api", {})["tts_endpoint"] = api_cfg["tts_endpoint"]

                self._config["tts_endpoint"] = api_cfg["tts_endpoint"]

            if "pro_model_id" in api_cfg:

                self._config.setdefault("api", {})["pro_model_id"] = api_cfg["pro_model_id"]

            if "temperature" in api_cfg:

                self._config.setdefault("api", {})["temperature"] = float(api_cfg["temperature"])

            if "voice_name" in api_cfg:

                self._config.setdefault("api", {})["voice_name"] = api_cfg["voice_name"]

                self._config["tts_voice"] = api_cfg["voice_name"]

            if "voice_accent" in api_cfg:

                self._config.setdefault("api", {})["voice_accent"] = api_cfg["voice_accent"]

                self._config["voice_accent"] = api_cfg["voice_accent"]

            if "voice_pace" in api_cfg:
                pace_val = normalize_voice_pace(api_cfg["voice_pace"], "natural")
                self._config.setdefault("api", {})["voice_pace"] = pace_val
                self._config["voice_pace"] = pace_val
            elif "voice_pace" in new_config:
                pace_val = normalize_voice_pace(new_config["voice_pace"], "natural")
                self._config.setdefault("api", {})["voice_pace"] = pace_val
                self._config["voice_pace"] = pace_val
            elif "voice_playback_speed" in api_cfg:
                pace_val = normalize_voice_pace(api_cfg["voice_playback_speed"], "natural")
                self._config.setdefault("api", {})["voice_pace"] = pace_val
                self._config["voice_pace"] = pace_val
            elif "voice_speed" in api_cfg:
                pace_val = normalize_voice_pace(api_cfg["voice_speed"], "natural")
                self._config.setdefault("api", {})["voice_pace"] = pace_val
                self._config["voice_pace"] = pace_val

            if "local_tts_url" in api_cfg:

                self._config.setdefault("api", {})["local_tts_url"] = api_cfg["local_tts_url"]

            if "system_instruction" in api_cfg:

                self._config.setdefault("api", {})["system_instruction"] = api_cfg["system_instruction"]



            if "preferred_language" in new_config and new_config["preferred_language"]:

                self._config.setdefault("audio", {})["preferred_language"] = str(new_config["preferred_language"]).strip()

                self._config["preferred_language"] = self._config["audio"]["preferred_language"]

            if "audio" in new_config:

                aud_cfg = new_config["audio"]

                if "wake_phrase" in aud_cfg and aud_cfg["wake_phrase"]:

                    self._config["wake_phrase"] = aud_cfg["wake_phrase"].strip()

                    self._config.setdefault("api", {})["wake_phrase"] = self._config["wake_phrase"]

                if "sleep_phrase" in aud_cfg and aud_cfg["sleep_phrase"]:

                    self._config["sleep_phrase"] = aud_cfg["sleep_phrase"].strip()

                elif "stop_listening_phrase" in aud_cfg and aud_cfg["stop_listening_phrase"]:

                    self._config["sleep_phrase"] = aud_cfg["stop_listening_phrase"].strip()

                    aud_cfg["sleep_phrase"] = self._config["sleep_phrase"]

                if "mode" in aud_cfg and aud_cfg["mode"]:

                    self._config["mode"] = aud_cfg["mode"]

                if "ptt_type" in aud_cfg and aud_cfg["ptt_type"]:

                    self._config["ptt_type"] = aud_cfg["ptt_type"]

                if "ptt_key" in aud_cfg and aud_cfg["ptt_key"]:

                    self._config["ptt_key"] = aud_cfg["ptt_key"]

                if "ptt_key_display" in aud_cfg and aud_cfg["ptt_key_display"]:

                    self._config["ptt_key_display"] = aud_cfg["ptt_key_display"]

                if "ptt_vk" in aud_cfg:

                    self._config["ptt_vk"] = aud_cfg["ptt_vk"]

                if "ptt_modifiers" in aud_cfg:

                    self._config["ptt_modifiers"] = aud_cfg["ptt_modifiers"]

                if "always_on_mode" in aud_cfg and aud_cfg["always_on_mode"]:

                    self._config["always_on_mode"] = aud_cfg["always_on_mode"].strip()

                    self._config["wake_word_enabled"] = (self._config["always_on_mode"] != "always_on")

                    aud_cfg["wake_word_enabled"] = self._config["wake_word_enabled"]

                if "kill_phrase" in aud_cfg and aud_cfg["kill_phrase"]:

                    self._config["kill_phrase"] = aud_cfg["kill_phrase"].strip()

                    aud_cfg["safe_phrase"] = self._config["kill_phrase"]

                elif "safe_phrase" in aud_cfg and aud_cfg["safe_phrase"]:

                    self._config["kill_phrase"] = aud_cfg["safe_phrase"].strip()

                    aud_cfg["kill_phrase"] = self._config["kill_phrase"]

                if "vad_trailing_silence_ms" in aud_cfg:

                    silence_ms = int(aud_cfg["vad_trailing_silence_ms"])

                    self._config["vad_trailing_silence_ms"] = silence_ms

                    self._config.setdefault("audio", {})["vad_trailing_silence_ms"] = silence_ms

                    if hasattr(self, "engine") and hasattr(self.engine, "audio_stream") and self.engine.audio_stream:

                        self.engine.audio_stream.set_vad_trailing_silence(silence_ms)

                    elif hasattr(self._engine, "audio") and self._engine.audio:

                        self._engine.audio.set_vad_trailing_silence(silence_ms)

                if "voice_biometrics" in aud_cfg:

                    self._config.setdefault("audio", {}).setdefault("voice_biometrics", {}).update(aud_cfg["voice_biometrics"])

                    aud_copy = dict(aud_cfg)

                    del aud_copy["voice_biometrics"]

                    self._config["audio"].update(aud_copy)

                else:

                    self._config.setdefault("audio", {}).update(aud_cfg)

                stored_aud = self._config.setdefault("audio", {})
                if "input_device_name" in aud_cfg and is_follow_windows_default(aud_cfg.get("input_device_name")):
                    stored_aud["input_device_name"] = FOLLOW_WINDOWS_DEFAULT_NAME
                if "output_device_name" in aud_cfg and is_follow_windows_default(aud_cfg.get("output_device_name")):
                    stored_aud["output_device_name"] = FOLLOW_WINDOWS_DEFAULT_NAME

                cfg_in_idx = stored_aud.get("input_device_index")
                cfg_out_idx = stored_aud.get("output_device_index")
                cfg_in_name_val = stored_aud.get("input_device_name", "")
                cfg_out_name_val = stored_aud.get("output_device_name", "")
                needs_live_audio_resolve = (
                    ("input_device_name" in aud_cfg or "output_device_name" in aud_cfg)
                    and (
                        cfg_in_idx is None
                        or int(cfg_in_idx) < 0
                        or is_follow_windows_default(cfg_in_name_val)
                        or cfg_out_idx is None
                        or int(cfg_out_idx) < 0
                        or is_follow_windows_default(cfg_out_name_val)
                    )
                )
                if needs_live_audio_resolve:
                    res_in, res_out = resolve_valid_audio_devices(
                        int(cfg_in_idx) if isinstance(cfg_in_idx, int) and cfg_in_idx >= 0 else 0,
                        int(cfg_out_idx) if isinstance(cfg_out_idx, int) and cfg_out_idx >= 0 else 0,
                        cfg_in_name_val,
                        cfg_out_name_val,
                    )
                    stored_aud["input_device_index"] = res_in
                    stored_aud["output_device_index"] = res_out

                if self._engine:

                    audio_mode = self._config["audio"].get("mode", "always_on")

                    if audio_mode != "ptt" and (
                        getattr(self._engine, "_ptt_active", False)
                        or (self._engine.audio and getattr(self._engine.audio, "ptt_active", False))
                    ):
                        try:
                            self._engine.set_ptt(False)
                        except Exception:
                            pass

                    if self._engine.audio:

                        self._engine.audio.set_mode(audio_mode)

                        self._engine.audio.set_software_gate(self._config["audio"].get("software_gate", False))

                        ao_mode = self._config.get("always_on_mode") or self._config["audio"].get("always_on_mode", "wake_word")

                        wake_en = (ao_mode != "always_on")

                        self._engine.audio.wake_word_enabled = wake_en

                        self._engine.audio.config["wake_word_enabled"] = wake_en

                        self._engine.audio.config["always_on_mode"] = ao_mode

                        if hasattr(self._engine.audio, "wake_detector") and self._engine.audio.wake_detector:

                            wp = self._config.get("wake_phrase") or self._config["audio"].get("wake_phrase")

                            if wp:

                                self._engine.audio.wake_detector.update_wake_phrase(wp)

                            sp = self._config.get("sleep_phrase") or self._config["audio"].get("sleep_phrase")

                            if sp:

                                self._engine.audio.wake_detector.update_sleep_phrase(sp)

                            self._engine.audio.wake_detector.update_listening_mode(ao_mode)

                            if self._engine.is_running:

                                ag_name = self._config.get("api", {}).get("agent_name", "Soleneth").strip() or "Soleneth"

                                if audio_mode == "ptt":

                                    self._on_engine_event("status", {

                                        "state": "standby",

                                        "message": f"{ag_name} is ready (Push-to-Talk)."

                                    })

                                elif wake_en and self._engine.audio.wake_detector.state.value == "IDLE_LISTENING":

                                    self._on_engine_event("status", {

                                        "state": "standby",

                                        "message": f"Standby — Say '{self._engine.audio.wake_detector.wake_phrase}' to wake {ag_name}."

                                    })

                                else:

                                    self._on_engine_event("status", {

                                        "state": "listening",

                                        "message": f"{ag_name} is listening..."

                                    })

                                    if not self._engine.is_on_demand_mode():

                                        self._engine.request_live_session_connect(reason="Switched to Always-On Open Mic")

                        new_in = self._config["audio"].get("input_device_index")

                        new_out = self._config["audio"].get("output_device_index")

                        if (

                            new_in is not None

                            and new_out is not None

                            and (new_in != self._engine.audio.input_device or new_out != self._engine.audio.output_device)

                        ):

                            try:
                                ducker = getattr(self._engine, "audio_ducking_service", None) if self._engine else None
                                if ducker is not None and hasattr(ducker, "restore_all"):
                                    ducker.restore_all()
                            except Exception:
                                pass

                            self._engine.audio.switch_devices(int(new_in), int(new_out))

                    if hasattr(self._engine, "hotkey_manager") and self._engine.hotkey_manager:

                        self._engine.hotkey_manager.update_config(self._config.get("audio", {}), self._config.get("ui", {}))



            if "vision" in new_config and isinstance(new_config["vision"], dict):

                self._config.setdefault("vision", {}).update(new_config["vision"])

            if "security" in new_config and isinstance(new_config["security"], dict):

                self._config.setdefault("security", {}).update(new_config["security"])

            if "ui" in new_config:

                ui_in = dict(new_config["ui"]) if isinstance(new_config["ui"], dict) else {}
                from ui.dot_overlay import (
                    normalize_dot_position,
                    normalize_dot_size,
                    normalize_hud_opacity,
                    sanitize_hud_colors,
                )
                from ui.vr_dot_overlay import (
                    normalize_vr_dot_anchor,
                    normalize_vr_dot_depth,
                    normalize_vr_dot_inset,
                    normalize_vr_dot_scale,
                    normalize_vr_dot_x,
                    normalize_vr_dot_y,
                )
                from ui.vr_overlay_manager import (
                    normalize_vr_hmd_smoothing,
                    normalize_vr_hud_anchor,
                    normalize_vr_hud_curvature,
                    normalize_vr_hud_depth,
                    normalize_vr_hud_offset_x,
                    normalize_vr_hud_offset_y,
                    normalize_vr_hud_scale,
                    normalize_vr_opacity,
                    normalize_vr_pitch,
                    normalize_vr_roll,
                    normalize_vr_wrist_smoothing,
                    normalize_vr_yaw,
                )
                if "dot_size" in ui_in:
                    ui_in["dot_size"] = normalize_dot_size(ui_in["dot_size"])
                if "dot_position" in ui_in:
                    ui_in["dot_position"] = normalize_dot_position(ui_in["dot_position"])
                if "dot_monitor" in ui_in:
                    ui_in["dot_monitor"] = str(ui_in["dot_monitor"] or "auto")
                if "hud_opacity" in ui_in:
                    ui_in["hud_opacity"] = normalize_hud_opacity(ui_in["hud_opacity"])
                if "hud_colors" in ui_in:
                    ui_in["hud_colors"] = sanitize_hud_colors(ui_in["hud_colors"])
                from core.theme_config import (
                    sanitize_custom_theme,
                    sanitize_custom_theme_presets,
                    sanitize_ui_theme_id,
                )
                if "theme" in ui_in:
                    ui_in["theme"] = sanitize_ui_theme_id(ui_in["theme"])
                if "custom_theme" in ui_in:
                    ui_in["custom_theme"] = sanitize_custom_theme(ui_in["custom_theme"])
                if "custom_theme_presets" in ui_in:
                    ui_in["custom_theme_presets"] = sanitize_custom_theme_presets(ui_in["custom_theme_presets"])
                if "vr_dot_enabled" in ui_in:
                    ui_in["vr_dot_enabled"] = bool(ui_in["vr_dot_enabled"])
                if "vr_dot_anchor" in ui_in:
                    ui_in["vr_dot_anchor"] = normalize_vr_dot_anchor(ui_in["vr_dot_anchor"])
                if "vr_dot_inset" in ui_in:
                    ui_in["vr_dot_inset"] = normalize_vr_dot_inset(ui_in["vr_dot_inset"])
                if "vr_dot_x" in ui_in:
                    ui_in["vr_dot_x"] = normalize_vr_dot_x(ui_in["vr_dot_x"])
                if "vr_dot_y" in ui_in:
                    ui_in["vr_dot_y"] = normalize_vr_dot_y(ui_in["vr_dot_y"])
                if "vr_dot_depth" in ui_in:
                    ui_in["vr_dot_depth"] = normalize_vr_dot_depth(ui_in["vr_dot_depth"])
                if "vr_dot_scale" in ui_in:
                    ui_in["vr_dot_scale"] = normalize_vr_dot_scale(ui_in["vr_dot_scale"])
                if "vr_hud_enabled" in ui_in:
                    ui_in["vr_hud_enabled"] = bool(ui_in["vr_hud_enabled"])
                if "vr_hud_anchor" in ui_in:
                    ui_in["vr_hud_anchor"] = normalize_vr_hud_anchor(ui_in["vr_hud_anchor"])
                if "vr_hud_depth" in ui_in:
                    ui_in["vr_hud_depth"] = normalize_vr_hud_depth(ui_in["vr_hud_depth"])
                if "vr_hud_scale" in ui_in:
                    ui_in["vr_hud_scale"] = normalize_vr_hud_scale(ui_in["vr_hud_scale"])
                if "vr_hud_offset_x" in ui_in:
                    ui_in["vr_hud_offset_x"] = normalize_vr_hud_offset_x(ui_in["vr_hud_offset_x"])
                if "vr_hud_offset_y" in ui_in:
                    ui_in["vr_hud_offset_y"] = normalize_vr_hud_offset_y(ui_in["vr_hud_offset_y"])
                if "vr_hud_curvature" in ui_in:
                    ui_in["vr_hud_curvature"] = normalize_vr_hud_curvature(ui_in["vr_hud_curvature"])
                if "vr_hud_yaw" in ui_in:
                    ui_in["vr_hud_yaw"] = normalize_vr_yaw(ui_in["vr_hud_yaw"])
                if "vr_hud_pitch" in ui_in:
                    ui_in["vr_hud_pitch"] = normalize_vr_pitch(ui_in["vr_hud_pitch"])
                if "vr_hud_roll" in ui_in:
                    ui_in["vr_hud_roll"] = normalize_vr_roll(ui_in["vr_hud_roll"])
                if "vr_opacity" in ui_in:
                    ui_in["vr_opacity"] = normalize_vr_opacity(ui_in["vr_opacity"])
                from ui.openxr_overlay_backend import normalize_vr_runtime
                if "vr_wrist_auto_hide" in ui_in:
                    ui_in["vr_wrist_auto_hide"] = bool(ui_in["vr_wrist_auto_hide"])
                if "vr_wrist_smoothing" in ui_in:
                    ui_in["vr_wrist_smoothing"] = normalize_vr_wrist_smoothing(ui_in["vr_wrist_smoothing"])
                if "vr_hmd_smoothing" in ui_in:
                    ui_in["vr_hmd_smoothing"] = normalize_vr_hmd_smoothing(ui_in["vr_hmd_smoothing"])
                if "vr_runtime" in ui_in:
                    ui_in["vr_runtime"] = normalize_vr_runtime(ui_in["vr_runtime"])

                self._config.setdefault("ui", {}).update(ui_in)

                if "hud_mode" in ui_in:

                    target_mode = str(ui_in["hud_mode"]).lower()

                    if target_mode in ("dot", "mini", "normal", "max"):

                        self._current_hud_mode = target_mode

                        self._config["hud_mode"] = target_mode

                self._sync_dot_overlay_config()

                if hasattr(self._engine, "hotkey_manager") and self._engine.hotkey_manager:

                    self._engine.hotkey_manager.update_config(self._config.get("audio", {}), self._config.get("ui", {}))

            if "hardware_telemetry" in new_config and isinstance(new_config["hardware_telemetry"], dict):
                hw_in = new_config["hardware_telemetry"]
                hw_cfg = self._config.setdefault("hardware_telemetry", {})
                if "alerts_enabled" in hw_in:
                    hw_cfg["alerts_enabled"] = bool(hw_in["alerts_enabled"])
                    hw_cfg["verbal_warnings"] = bool(hw_in["alerts_enabled"])
                if "verbal_warnings" in hw_in:
                    hw_cfg["verbal_warnings"] = bool(hw_in["verbal_warnings"])
                if "cpu_temp_alert_threshold_c" in hw_in:
                    hw_cfg["cpu_temp_alert_threshold_c"] = int(float(hw_in["cpu_temp_alert_threshold_c"]))
                if "gpu_temp_alert_threshold_c" in hw_in:
                    hw_cfg["gpu_temp_alert_threshold_c"] = int(float(hw_in["gpu_temp_alert_threshold_c"]))
                if "vram_alert_threshold_pct" in hw_in:
                    hw_cfg["vram_alert_threshold_pct"] = int(float(hw_in["vram_alert_threshold_pct"]))
                if "alert_sustained_seconds" in hw_in:
                    hw_cfg["alert_sustained_seconds"] = max(5, min(30, int(float(hw_in["alert_sustained_seconds"]))))

                try:
                    from core.config import load_settings, save_settings
                    engine_inst = getattr(self, "_engine", None) or getattr(self, "engine", None)
                    if engine_inst and hasattr(engine_inst, "settings") and isinstance(engine_inst.settings, dict):
                        engine_inst.settings.setdefault("hardware_telemetry", {}).update(hw_cfg)
                        save_settings(engine_inst.settings)
                    else:
                        s_data = load_settings()
                        s_data.setdefault("hardware_telemetry", {}).update(hw_cfg)
                        save_settings(s_data)
                    if engine_inst and hasattr(engine_inst, "hardware_service") and engine_inst.hardware_service:
                        engine_inst.hardware_service.update_alert_settings(
                            alerts_enabled=hw_cfg.get("alerts_enabled", True),
                            cpu_temp_threshold_c=hw_cfg.get("cpu_temp_alert_threshold_c", 95),
                            gpu_temp_threshold_c=hw_cfg.get("gpu_temp_alert_threshold_c", 85),
                            vram_threshold_pct=hw_cfg.get("vram_alert_threshold_pct", 95),
                            sustained_seconds=hw_cfg.get("alert_sustained_seconds", 15),
                        )
                except Exception as e:
                    logger.debug(f"[GUI_BRIDGE] Failed syncing hardware_telemetry settings: {e}")



            new_accent = self._config.get("voice_accent") or self._config.get("api", {}).get("voice_accent")

            new_voice = self._config.get("tts_voice") or self._config.get("api", {}).get("voice_name")

            new_model = self._config.get("primary_model_endpoint") or self._config.get("tier1_fast_model") or self._config.get("api", {}).get("model_id")

            new_live_model = self._config.get("api", {}).get("live_model_id")

            new_prompt = self._config.get("api", {}).get("system_instruction")

            new_agent_name = self._config.get("agent_name") or self._config.get("api", {}).get("agent_name")

            new_temp = self._config.get("api", {}).get("temperature")

            new_preferred_language = (
                (self._config.get("audio") or {}).get("preferred_language")
                or self._config.get("preferred_language")
                or "en-US"
            )



            accent_changed = (old_accent != new_accent)

            voice_changed = (old_voice != new_voice)

            model_changed = (old_model != new_model or old_live_model != new_live_model)

            prompt_changed = (old_prompt != new_prompt or old_agent_name != new_agent_name)

            temp_changed = (old_temp != new_temp)

            language_changed = (str(old_preferred_language).strip() != str(new_preferred_language).strip())

            new_chat_images_enabled = bool(
                self._config.get("chat_images_enabled", self._config.get("api", {}).get("chat_images_enabled", False))
            )
            chat_images_changed = (old_chat_images_enabled != new_chat_images_enabled)



            live_config_changed = bool(accent_changed or voice_changed or model_changed or prompt_changed or temp_changed or language_changed or chat_images_changed)



            sync_config_schema(self._config)

            save_config_atomic(self._config, self._config_path)

            new_pace = normalize_voice_pace(
                self._config.get("voice_pace", (self._config.get("api") or {}).get("voice_pace", "natural")),
                "natural",
            )
            pace_changed = (new_pace != old_pace)
            if pace_changed:
                srv = getattr(self, "_companion_server", None)
                if srv is not None and callable(getattr(srv, "broadcast", None)):
                    try:
                        srv.broadcast("ui_prefs_updated", {"playback_speed": 1.0, "voice_pace": new_pace})
                    except Exception:
                        pass



            engine_ref = getattr(self, "_engine", None) or getattr(self, "engine", None)

            if engine_ref:

                if hasattr(engine_ref, "update_voice_accent_directive"):

                    engine_ref.update_voice_accent_directive(new_accent)

                if pace_changed and hasattr(engine_ref, "update_voice_pace_directive"):

                    engine_ref.update_voice_pace_directive(new_pace)

                if prompt_changed or language_changed:

                    if hasattr(engine_ref, "rebuild_base_system_instruction"):

                        engine_ref.rebuild_base_system_instruction()

                    if getattr(engine_ref, "_active_pipeline_mode", "live") == "modular":

                        engine_ref._reset_context_flag = True

                if live_config_changed:

                    changes = []

                    if accent_changed: changes.append(f"accent: {old_accent} -> {new_accent}")

                    if voice_changed: changes.append(f"voice: {old_voice} -> {new_voice}")

                    if model_changed: changes.append("model")

                    if prompt_changed: changes.append("prompt/name")

                    if temp_changed: changes.append("temp")

                    if language_changed: changes.append(f"language: {old_preferred_language} -> {new_preferred_language}")

                    if chat_images_changed: changes.append(f"chat_images: {old_chat_images_enabled} -> {new_chat_images_enabled}")

                    reason_str = f"Settings: {', '.join(changes)}"

                    logger.info(f"[GUI BRIDGE] Live configuration updated ({reason_str}). Invalidating live session.")

                    if hasattr(engine_ref, "invalidate_live_session"):

                        engine_ref.invalidate_live_session(reason=reason_str)

                    elif getattr(engine_ref, "is_running", False):

                        conn_mgr = getattr(engine_ref, "conn_mgr", None)

                        if conn_mgr and str(getattr(getattr(conn_mgr, "state", None), "value", getattr(conn_mgr, "state", ""))).upper() == "CONNECTED":

                            engine_ref.request_live_session_rotation(reason=reason_str)



            self._on_engine_event("config_updated", self.get_config())



            return {"success": True, "message": "Settings saved successfully."}



        except Exception as e:

            return {"success": False, "error": str(e)}



    def get_audio_devices(self, force_refresh: bool = False) -> dict:

        """Enumerates truly active, available microphones and speakers on the system matching Windows System\\Sound."""

        return get_available_audio_devices(force_refresh=force_refresh)

    def set_audio_devices(
        self,
        input_device_index: Optional[Any] = None,
        input_device_name: str = "",
        output_device_index: Optional[Any] = None,
        output_device_name: str = "",
    ) -> dict:
        """Saves microphone/speaker selection and hot-swaps active AudioPipeline immediately."""
        with self._config_lock:
            try:
                avail = get_available_audio_devices(force_refresh=False)
                inputs = avail.get("inputs", [])
                outputs = avail.get("outputs", [])
                curr_def_in = next((d for d in inputs if d.get("is_default")), inputs[0] if inputs else None)
                curr_def_out = next((d for d in outputs if d.get("is_default")), outputs[0] if outputs else None)

                def _resolve_selection(req_idx: Any, req_name: str, candidates: list, curr_def: Optional[dict]):
                    req_idx_str = str(req_idx).strip().lower() if req_idx is not None else ""
                    is_follow = (
                        req_idx_str == FOLLOW_WINDOWS_DEFAULT_VALUE
                        or is_follow_windows_default(req_name)
                    )
                    if is_follow:
                        return (
                            curr_def["index"] if curr_def else None,
                            FOLLOW_WINDOWS_DEFAULT_NAME,
                            curr_def["name"] if curr_def else "",
                        )

                    clean_req = _clean_device_label_to_name(str(req_name or "")).lower()
                    matched = None
                    if clean_req:
                        matched = next((d for d in candidates if d["name"].strip().lower() == clean_req), None)
                        if matched is None:
                            matched = next(
                                (
                                    d for d in candidates
                                    if clean_req in d["name"].strip().lower() or d["name"].strip().lower() in clean_req
                                ),
                                None,
                            )

                    parsed_idx = None
                    try:
                        if req_idx is not None and str(req_idx).strip() != "":
                            parsed_idx = int(req_idx)
                    except (TypeError, ValueError):
                        parsed_idx = None

                    if matched is None and parsed_idx is not None and parsed_idx >= 0:
                        matched = next((d for d in candidates if d["index"] == parsed_idx), None)

                    if matched is not None:
                        return (
                            matched["index"],
                            matched.get("label") or matched["name"],
                            matched["name"],
                        )

                    if parsed_idx is not None and parsed_idx >= 0:
                        raw_label = str(req_name or "").strip()
                        return (
                            parsed_idx,
                            raw_label,
                            _clean_device_label_to_name(raw_label) or raw_label,
                        )

                    if curr_def is not None:
                        return (
                            curr_def["index"],
                            curr_def.get("label") or curr_def["name"],
                            curr_def["name"],
                        )
                    return (None, "", "")

                resolved_in_idx, stored_in_name, active_in_name = _resolve_selection(
                    input_device_index, input_device_name, inputs, curr_def_in
                )
                resolved_out_idx, stored_out_name, active_out_name = _resolve_selection(
                    output_device_index, output_device_name, outputs, curr_def_out
                )

                aud_cfg = self._config.setdefault("audio", {})
                if resolved_in_idx is not None:
                    aud_cfg["input_device_index"] = resolved_in_idx
                aud_cfg["input_device_name"] = stored_in_name
                if resolved_out_idx is not None:
                    aud_cfg["output_device_index"] = resolved_out_idx
                aud_cfg["output_device_name"] = stored_out_name

                save_config_atomic(self._config, self._config_path)

                if (
                    self._engine
                    and self._engine.audio
                    and resolved_in_idx is not None
                    and resolved_out_idx is not None
                    and (
                        self._engine.audio.input_device != resolved_in_idx
                        or self._engine.audio.output_device != resolved_out_idx
                    )
                ):
                    try:
                        ducker = getattr(self._engine, "audio_ducking_service", None) if self._engine else None
                        if ducker is not None and hasattr(ducker, "restore_all"):
                            ducker.restore_all()
                    except Exception:
                        pass

                    switched = self._engine.audio.switch_devices(int(resolved_in_idx), int(resolved_out_idx))
                    if switched is False:
                        return {
                            "success": False,
                            "error": (
                                f"Could not open audio device ({active_out_name or resolved_out_idx}). "
                                "Check Windows Exclusive Mode or device connection."
                            ),
                        }

                logger.info(
                    f"[AUDIO] Devices updated -> Mic: {stored_in_name} (#{resolved_in_idx}) | "
                    f"Speaker: {stored_out_name} (#{resolved_out_idx})"
                )
                return {
                    "success": True,
                    "input_device_index": resolved_in_idx,
                    "input_device_name": stored_in_name,
                    "active_input_name": active_in_name,
                    "output_device_index": resolved_out_idx,
                    "output_device_name": stored_out_name,
                    "active_output_name": active_out_name,
                }
            except Exception as e:
                logger.error(f"Failed to set audio devices: {e}")
                return {"success": False, "error": str(e)}



    def get_available_voices(self, engine: str = "gemini_live", region: Optional[str] = None) -> list:
        """Returns Gemini Live 1 voices (preserving compatibility with existing callers)."""
        try:
            res = self.get_voice_catalog(force_refresh=False)
            voices = res.get("voices") or []
            if voices:
                return [
                    {
                        "name": v.get("id") or v.get("display_name"),
                        "display_name": v.get("display_name") or v.get("id"),
                        "trait": v.get("trait") or v.get("pitch") or "",
                        "gender": v.get("gender") or "",
                        "language_code": v.get("language_code") or "",
                        "is_studio_classic": bool(v.get("is_studio_classic")),
                    }
                    for v in voices
                ]
        except Exception:
            pass
        return GEMINI_VOICES

    def get_voice_catalog(self, force_refresh: bool = False) -> dict:
        """Returns cached 2,000+ Gemini voices from /v1beta/voices plus user favorites."""
        try:
            from core.voice_catalog import get_voice_catalog as load_catalog
            eng = getattr(self, "_engine", None) or getattr(self, "engine", None)
            cli = getattr(eng, "client", None) or getattr(eng, "genai_client", None) if eng else None
            api_key = ""
            with self._config_lock:
                api_cfg = dict(self._config.get("api") or {})
                enc = api_cfg.get("api_key_encrypted") or self._config.get("api_key_encrypted") or ""
                if enc:
                    try:
                        api_key = unprotect_secret(enc)
                    except Exception:
                        api_key = ""
                favs = list(self._config.get("voice_favorites") or [])
            data = load_catalog(client=cli, force_refresh=bool(force_refresh), api_key=api_key or None)
            return {
                "success": True,
                "voices": list(data.get("voices") or []),
                "favorites": favs,
                "updated_at": data.get("updated_at") or 0,
            }
        except Exception as exc:
            logger.warning(f"[BRIDGE] get_voice_catalog error: {exc}")
            return {"success": False, "voices": list(GEMINI_VOICES), "favorites": [], "updated_at": 0, "error": str(exc)}

    def toggle_favorite_voice(self, voice_id: str) -> dict:
        """Toggles favorite status for `voice_id` and persists voice_favorites in config.json."""
        vid = str(voice_id or "").strip()
        if not vid:
            return {"success": False, "error": "Voice ID required."}
        with self._config_lock:
            favs = list(self._config.get("voice_favorites") or [])
            vid_low = vid.lower()
            existing_idx = next((i for i, f in enumerate(favs) if str(f).strip().lower() == vid_low), None)
            if existing_idx is not None:
                favs.pop(existing_idx)
                is_fav = False
            else:
                favs.append(vid)
                is_fav = True
            self._config["voice_favorites"] = favs
            sync_config_schema(self._config)
            save_config_atomic(self._config, self._config_path)
            return {"success": True, "voice_id": vid, "is_favorite": is_fav, "favorites": list(self._config.get("voice_favorites") or [])}

    def preview_voice(
        self,
        voice_id: str,
        accent: str = "",
        speed: Optional[Any] = None,
        sample_text: Optional[str] = None,
        voice_pace: Optional[str] = None,
    ) -> dict:
        """Plays a cached or synthesized Gemini Live 1 audition clip, interrupting any prior preview."""
        return self.preview_tts_voice(
            voice_name=voice_id,
            accent=accent or "default",
            sample_text=sample_text,
            speed=speed,
            voice_pace=voice_pace,
        )

    def stop_voice_preview(self) -> dict:
        """Immediately interrupts any playing voice preview."""
        try:
            eng = getattr(self, "_engine", None) or getattr(self, "engine", None)
            if eng and hasattr(eng, "cancel_tts_preview"):
                eng.cancel_tts_preview()
            return {"success": True}
        except Exception as exc:
            return {"success": False, "error": str(exc)}

    def get_campaign_voices(self, campaign_id: Optional[str] = None) -> dict:
        """Returns configured DM and NPC voice assignments for a TTRPG campaign."""
        try:
            if getattr(self, "ttrpg_service", None) is None:
                return {"success": False, "error": "TTRPG service unavailable."}
            return {"success": True, **self.ttrpg_service.get_campaign_voices(campaign_id)}
        except Exception as exc:
            return {"success": False, "error": str(exc)}

    def save_campaign_voices(
        self,
        campaign_id: Optional[str] = None,
        dm_voice: Optional[str] = None,
        dm_accent: Optional[str] = None,
        npc_voices: Optional[list] = None,
        dm_pace: Optional[str] = None,
        voice_roster_enabled: Optional[bool] = None,
    ) -> dict:
        """Persists DM and NPC voice assignments for a TTRPG campaign and refreshes active Cortex context."""
        try:
            if getattr(self, "ttrpg_service", None) is None:
                return {"success": False, "error": "TTRPG service unavailable."}
            res = self.ttrpg_service.save_campaign_voices(
                campaign_id=campaign_id,
                dm_voice=dm_voice,
                dm_accent=dm_accent,
                npc_voices=npc_voices,
                dm_pace=dm_pace,
                voice_roster_enabled=voice_roster_enabled,
            )
            ok = res.get("status") == "success"
            if ok:
                if getattr(self, "engine", None) is not None:
                    try:
                        self.engine._reset_context_flag = True
                    except Exception:
                        pass
                self._on_engine_event("ttrpg_voices_updated", {**res, "source": "manual"})
            return {"success": ok, **res}
        except Exception as exc:
            return {"success": False, "error": str(exc)}



    def get_available_accents(self) -> list:

        """Returns list of natural language voice accents for Gemini speech."""

        return [

            {"id": "default", "label": "Voice Default (Native)"},

            {"id": "British", "label": "British (Received Pronunciation / BBC English)"},

            {"id": "Cockney", "label": "British (Cockney / East London)"},

            {"id": "Scottish", "label": "Scottish"},

            {"id": "Irish", "label": "Irish"},

            {"id": "Australian", "label": "Australian"},

            {"id": "American Southern", "label": "American (Southern / Texan)"},

            {"id": "American New York", "label": "American (New York)"},

            {"id": "French", "label": "French Accent"},

            {"id": "German", "label": "German Accent"},

            {"id": "Italian", "label": "Italian Accent"},

            {"id": "Spanish", "label": "Spanish Accent"},

            {"id": "Indian", "label": "Indian Accent"},

            {"id": "Japanese", "label": "Japanese Accent"}

        ]



    def get_monitors(self) -> list:

        """Enumerates connected monitors for the frontend settings."""

        try:

            return self._engine.screen_pipeline.get_monitor_list_for_ui()

        except Exception as e:

            return [{"id": "auto", "name": "Auto (Follow Active Window)", "details": str(e)}]



    def _mask_api_key_for_display(self, key: str) -> str:
        s = str(key or "")
        if not s:
            return ""
        if len(s) > 8:
            return s[:4] + "************" + s[-4:]
        return "********"

    def save_setup_api_key(self, raw_key: str) -> dict:
        """Encrypts and persists a Gemini API key pasted in the Setup Helper."""
        cleaned = str(raw_key or "").strip().strip('"').strip("'").strip()
        if not cleaned or cleaned.startswith("*") or cleaned.startswith("•"):
            return {"success": False, "error": "Please enter a valid Gemini API key."}
        try:
            with self._config_lock:
                encrypted_key = protect_secret(cleaned)
                self._config.setdefault("api", {})["api_key_encrypted"] = encrypted_key
                if getattr(self, "_engine", None) is not None:
                    try:
                        self._engine.genai_client = None
                    except Exception:
                        pass
                save_config_atomic(self._config, self._config_path)
            masked = self._mask_api_key_for_display(cleaned)
            return {"success": True, "has_key": True, "api_key_display": masked}
        except Exception as exc:
            err_msg = str(exc).replace(cleaned, "[REDACTED]") if cleaned else str(exc)
            return {"success": False, "error": f"Failed to save API key: {err_msg}"}

    def test_gemini_api_key(self, raw_key: Optional[str] = None) -> dict:
        """
        Runs a minimal 1-token generate_content probe against Gemini API to verify
        the key AND catch Free Tier / depleted prepaid credit errors.
        Never includes the raw API key in any returned message.
        """
        provided = str(raw_key or "").strip().strip('"').strip("'").strip()
        if provided and not provided.startswith("*") and not provided.startswith("•"):
            test_key = provided
        else:
            with self._config_lock:
                api_cfg = self._config.get("api") or {}
                enc_key = api_cfg.get("api_key_encrypted") or self._config.get("api_key_encrypted") or ""
            test_key = unprotect_secret(enc_key) if enc_key else os.environ.get("GEMINI_API_KEY", "")
            test_key = str(test_key or "").strip()

        if not test_key:
            return {
                "success": False,
                "category": "missing",
                "message": "Enter your Gemini API key first.",
            }

        def _sanitize_err(msg: str) -> str:
            text = str(msg or "")
            if test_key and test_key in text:
                text = text.replace(test_key, "[REDACTED]")
            return text[:240]

        try:
            from core.engine import _create_genai_client
            from core.model_discovery import resolve_model_profile

            client = _create_genai_client(test_key)
            raw_mod = (self._config.get("tier2_moderate_model") or "gemini-helium") if isinstance(self._config, dict) else "gemini-helium"
            try:
                probe_model = resolve_model_profile(raw_mod, default_model="gemini-helium")[0]
            except Exception:
                probe_model = "gemini-helium"
            if not probe_model:
                probe_model = "gemini-helium"

            try:
                client.models.generate_content(
                    model=probe_model,
                    contents="Hi",
                    config={"max_output_tokens": 1},
                )
            except Exception as first_err:
                first_low = str(first_err).lower()
                if ("404" in first_low or "not found" in first_low or "not_found" in first_low) and probe_model != "gemini-2.5-flash":
                    client.models.generate_content(
                        model="gemini-2.5-flash",
                        contents="Hi",
                        config={"max_output_tokens": 1},
                    )
                else:
                    raise

            return {
                "success": True,
                "category": "ok",
                "message": "API key verified and ready!",
            }
        except Exception as exc:
            raw_err = _sanitize_err(str(exc))
            low = raw_err.lower()
            status_code = getattr(exc, "code", None) or getattr(exc, "status_code", None)
            try:
                status_int = int(status_code) if status_code is not None else 0
            except (TypeError, ValueError):
                status_int = 0

            if (
                status_int in (402, 429)
                or any(tok in low for tok in ("quota", "resource_exhausted", "billing", "prepayment", "credit", "402", "429"))
            ):
                return {
                    "success": False,
                    "category": "billing_or_quota",
                    "message": "Your key is valid, but Google returned a billing/quota error. Make sure Paid Tier and a prepaid balance ($5 min) are linked to this exact project.",
                    "billing_url": "https://aistudio.google.com/billing",
                }

            if (
                status_int in (400, 401, 403)
                or any(tok in low for tok in ("api_key_invalid", "api key not valid", "invalid api key", "permission_denied", "unauthenticated", "401", "403"))
            ):
                return {
                    "success": False,
                    "category": "invalid_key",
                    "message": "Google rejected this API key. Double-check you copied the full key with no extra characters, or create a fresh key in Google AI Studio.",
                }

            if any(tok in low for tok in ("timeout", "timed out", "connect", "connection", "network", "dns", "getaddrinfo", "ssl", "certificate", "unreachable", "name or service not known")):
                return {
                    "success": False,
                    "category": "network",
                    "message": "Could not reach Google AI Studio. Check your internet connection or firewall and try again.",
                }

            return {
                "success": False,
                "category": "error",
                "message": f"Key test failed: {raw_err or 'Unknown error'}",
            }

    def _resolve_setup_device_index(self, device_index: Any = None, device_name: str = "") -> Optional[int]:
        if is_follow_windows_default(device_name) or str(device_index or "").strip() == FOLLOW_WINDOWS_DEFAULT_VALUE:
            return None
        if device_index is None or isinstance(device_index, bool):
            return None
        raw = str(device_index).strip()
        if not raw or raw == "-1":
            return None
        try:
            idx = int(raw)
            return idx if idx >= 0 else None
        except (TypeError, ValueError):
            return None

    def start_setup_mic_monitor(self, device_index: Any = None, device_name: str = "") -> dict:
        """Opens a lightweight input stream to animate the Step 2 Setup Helper mic meter."""
        self.stop_setup_mic_monitor()
        eng = getattr(self, "_engine", None)
        if eng is not None and getattr(eng, "is_running", False):
            return {"success": True, "source": "engine"}
        try:
            import numpy as np
            dev_idx = self._resolve_setup_device_index(device_index, device_name)

            def _mic_cb(indata, frames, time_info, status):
                try:
                    mono = indata[:, 0] if indata.ndim > 1 else indata
                    rms = float(np.sqrt(np.mean(np.square(mono))))
                    self._setup_mic_level = min(1.0, rms * 8.0)
                except Exception:
                    pass

            stream = sd.InputStream(
                device=dev_idx,
                channels=1,
                dtype="float32",
                blocksize=1024,
                callback=_mic_cb,
            )
            stream.start()
            with self._setup_mic_lock:
                self._setup_mic_stream = stream
                self._setup_mic_level = 0.0
            return {"success": True, "source": "setup"}
        except Exception as exc:
            with self._setup_mic_lock:
                self._setup_mic_stream = None
                self._setup_mic_level = 0.0
            return {"success": False, "error": str(exc)}

    def stop_setup_mic_monitor(self) -> dict:
        """Stops and closes the temporary Setup Helper mic monitor stream."""
        with self._setup_mic_lock:
            stream = self._setup_mic_stream
            self._setup_mic_stream = None
            self._setup_mic_level = 0.0
        if stream is not None:
            try:
                stream.stop()
            except Exception:
                pass
            try:
                stream.close()
            except Exception:
                pass
        return {"success": True}

    def get_setup_mic_level(self) -> dict:
        """Returns normalized 0.0..1.0 microphone level for the Setup Helper meter."""
        eng = getattr(self, "_engine", None)
        if eng is not None and getattr(eng, "is_running", False) and getattr(eng, "audio", None) is not None:
            return {"level": float(getattr(eng.audio, "current_mic_level", 0.0) or 0.0)}
        return {"level": float(self._setup_mic_level or 0.0)}

    def test_speaker_output(self, device_index: Any = None, device_name: str = "") -> dict:
        """Plays a brief chime through the selected output device (or Windows Default)."""
        try:
            import wave
            import numpy as np
            from core.paths import get_app_dir, get_resource_dir

            dev_idx = self._resolve_setup_device_index(device_index, device_name)
            samples = None
            sample_rate = 24000

            candidate_paths = [
                os.path.join(get_resource_dir(), "ui", "sounds", "wake.wav"),
                os.path.join(get_app_dir(), "ui", "sounds", "wake.wav"),
            ]
            wav_path = next((p for p in candidate_paths if p and os.path.isfile(p)), "")
            if wav_path:
                try:
                    with wave.open(wav_path, "rb") as wf:
                        sample_rate = wf.getframerate() or 24000
                        n_ch = wf.getnchannels() or 1
                        samp_w = wf.getsampwidth()
                        raw_bytes = wf.readframes(wf.getnframes())
                    if samp_w == 2:
                        arr = np.frombuffer(raw_bytes, dtype=np.int16).astype(np.float32) / 32768.0
                    elif samp_w == 4:
                        arr = np.frombuffer(raw_bytes, dtype=np.int32).astype(np.float32) / 2147483648.0
                    elif samp_w == 1:
                        arr = (np.frombuffer(raw_bytes, dtype=np.uint8).astype(np.float32) - 128.0) / 128.0
                    else:
                        arr = None
                    if arr is not None and len(arr) > 0:
                        samples = arr.reshape(-1, n_ch) if n_ch > 1 else arr
                except Exception:
                    samples = None

            if samples is None:
                sample_rate = 24000
                dur_part = 0.175
                t1 = np.linspace(0, dur_part, int(sample_rate * dur_part), endpoint=False)
                t2 = np.linspace(0, dur_part, int(sample_rate * dur_part), endpoint=False)
                tone1 = np.sin(2 * np.pi * 523.25 * t1)
                tone2 = np.sin(2 * np.pi * 659.25 * t2)
                wave_arr = np.concatenate([tone1, tone2]).astype(np.float32)
                fade_len = min(int(sample_rate * 0.02), len(wave_arr) // 4)
                if fade_len > 0:
                    wave_arr[:fade_len] *= np.linspace(0.0, 1.0, fade_len, dtype=np.float32)
                    wave_arr[-fade_len:] *= np.linspace(1.0, 0.0, fade_len, dtype=np.float32)
                samples = wave_arr * 0.28

            def _play_chime():
                try:
                    sd.stop()
                    if dev_idx is not None:
                        try:
                            sd.play(samples, samplerate=sample_rate, device=dev_idx, blocking=False)
                            return
                        except Exception:
                            pass
                    sd.play(samples, samplerate=sample_rate, blocking=False)
                except Exception as play_err:
                    logger.debug(f"[SETUP] Speaker test playback error: {play_err}")

            threading.Thread(target=_play_chime, daemon=True, name="SetupSpeakerTest").start()
            return {"success": True}
        except Exception as exc:
            return {"success": False, "error": str(exc)}

    def start_assistant(self) -> dict:

        """Starts the Soleneth voice assistant engine."""

        try:

            try:
                self.stop_setup_mic_monitor()
            except Exception:
                pass

            if not self._engine.is_running:

                self._engine.start(self._loop)

                return {"success": True, "status": "starting"}

            return {"success": True, "status": "already_running"}

        except Exception as e:

            return {"success": False, "error": str(e)}



    def stop_assistant(self) -> dict:

        """Stops the Soleneth assistant engine."""

        try:

            if hasattr(self, "set_ttrpg_session_active"):
                try:
                    self.set_ttrpg_session_active(False)
                except Exception:
                    pass

            self._engine.stop()

            agent_name = self._config.get("api", {}).get("agent_name", "Soleneth")

            self._on_engine_event("status", {"state": "disconnected", "message": f"{agent_name} stopped."})

            return {"success": True, "status": "stopped"}

        except Exception as e:

            logger.error(f"[STOP ASSISTANT ERROR] {e}", exc_info=True)

            return {"success": False, "error": str(e)}



    def kill_audio(self) -> dict:

        """Safe-word / manual trigger: immediately silences audio playback."""

        try:

            self._engine.kill_audio()

            return {"success": True}

        except Exception as e:

            return {"success": False, "error": str(e)}

    def refresh_connection(self) -> dict:
        """Stops and restarts the assistant engine while clearing hung audio/session buffers."""
        try:
            logger.info("[GUI BRIDGE] Refreshing Soleneth connection and clearing buffers...")
            try:
                self._engine.kill_audio()
            except Exception:
                pass

            # Clear any stuck state flags or stale resumption tokens
            for attr, val in (
                ("_session_resumption_handle", None),
                ("is_tool_running", False),
                ("is_speaking", False),
                ("is_audio_streaming", False),
                ("_ptt_active", False),
            ):
                if hasattr(self._engine, attr):
                    try:
                        setattr(self._engine, attr, val)
                    except Exception:
                        pass
            if hasattr(self._engine, "hotkey_manager") and self._engine.hotkey_manager:
                try:
                    self._engine.hotkey_manager.set_input_focused(False)
                except Exception:
                    pass

            if getattr(self._engine, "is_running", False):
                try:
                    self._engine.stop()
                except Exception as stop_err:
                    logger.warning(f"[REFRESH CONNECTION] Stop warning: {stop_err}")
                time.sleep(0.35)

            if not getattr(self._engine, "is_running", False):
                self._engine.start(self._loop)

            return {"success": True, "status": "refreshed"}
        except Exception as e:
            logger.error(f"[REFRESH CONNECTION ERROR] {e}", exc_info=True)
            return {"success": False, "error": str(e)}



    def reset_chat_context(self) -> dict:

        """Resets the active conversational context / chat history in the engine."""

        try:

            if self._engine:

                self._engine.reset_chat_context()

                return {"success": True, "message": "Context reset successfully."}

            return {"success": False, "error": "Engine not running"}

        except Exception as e:

            return {"success": False, "error": str(e)}



    def set_ptt(self, active: bool) -> dict:

        """Sets the Push-To-Talk state (active = True/False), auto-starting engine if idle."""

        if active and not self._engine.is_running:

            self.start_assistant()

        self._engine.set_ptt(active)

        return {"success": True}



    def toggle_ptt(self) -> dict:

        """Toggles active Push-to-Talk state, auto-starting engine if idle."""

        if not self._engine.is_running:

            self.start_assistant()

        if self._engine:

            new_state = self._engine.toggle_ptt()

            return {"success": True, "active": new_state}

        return {"success": False, "error": "Engine not running"}



    def set_input_focused(self, focused: bool) -> dict:

        """Informs engine whether a text input in the UI has focus (to suppress hotkeys)."""

        if self._engine and hasattr(self._engine, "hotkey_manager") and self._engine.hotkey_manager:

            self._engine.hotkey_manager.set_input_focused(focused)

        return {"success": True}



    def get_spellcheck_suggestions(self, word: str) -> dict:

        """Checks spelling and returns Windows native suggestions for a single word."""

        from core.spellcheck import check_and_suggest

        return check_and_suggest(word)



    def spellcheck_add_word(self, word: str) -> dict:

        """Adds a word to the Windows user spellcheck dictionary."""

        from core.spellcheck import add_to_dictionary

        return add_to_dictionary(word)



    def spellcheck_ignore_word(self, word: str) -> dict:

        """Ignores a word for the current Windows spellcheck session."""

        from core.spellcheck import ignore_word

        return ignore_word(word)



    def send_text_message(self, text: str) -> dict:

        """Sends a typed chat prompt to Gemini Live."""

        try:

            eng = getattr(self, "_engine", getattr(self, "engine", None))
            if eng is not None:
                is_ttrpg = bool(getattr(eng, "is_ttrpg_session_active", lambda: False)())
                is_game = bool(
                    (getattr(eng, "is_effective_game_mode_active", None) and eng.is_effective_game_mode_active())
                    or (getattr(self, "game_mgr", None) and self.game_mgr.is_game_mode_active())
                )
                if not is_ttrpg and not is_game and getattr(eng, "active_workspace_type", "general") in ("campaign", "game"):
                    if hasattr(eng, "set_active_workspace"):
                        eng.set_active_workspace("general", "default", "Desktop Assistant")
                    else:
                        eng.active_workspace_type = "general"
                        eng.active_workspace_context_id = "default"

            if not self._engine.is_running:
                logger.info("[GUI_BRIDGE] Auto-starting engine from typed text message")
                self.start_assistant()

            asyncio.run_coroutine_threadsafe(self._engine.send_text(text), self._loop)

            return {"success": True}

        except Exception as e:

            return {"success": False, "error": str(e)}



    def send_chat_message(self, text: str) -> dict:

        """Alias for send_text_message to send typed prompt to Gemini Live."""

        return self.send_text_message(text)



    def get_telemetry(self) -> dict:

        """Returns real-time telemetry (mic level, status, speaking state)."""

        mic_lvl = self._engine.audio.current_mic_level if (self._engine and self._engine.audio) else 0.0

        is_spk = self._engine.audio.is_speaking if (self._engine and self._engine.audio) else False

        return {

            "is_running": self._engine.is_running if self._engine else False,

            "is_speaking": is_spk,

            "mic_level": mic_lvl

        }



    def get_windows_theme(self) -> dict:

        """Reads Windows system dark/light theme and accent color from the registry."""

        is_dark = True

        accent_hex = "#0078d4"



        if sys.platform == "win32":

            try:

                import winreg

                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r'Software\Microsoft\Windows\CurrentVersion\Themes\Personalize') as key:

                    apps_use_light = winreg.QueryValueEx(key, 'AppsUseLightTheme')[0]

                    is_dark = (apps_use_light == 0)

            except Exception:

                pass



            try:

                import winreg

                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r'Software\Microsoft\Windows\DWM') as key:

                    accent = winreg.QueryValueEx(key, 'AccentColor')[0]

                    r = accent & 0xFF

                    g = (accent >> 8) & 0xFF

                    b = (accent >> 16) & 0xFF

                    # Avoid extremely dark or black accent fallback

                    if r + g + b > 50:

                        accent_hex = f"#{r:02x}{g:02x}{b:02x}"

            except Exception:

                pass



        return {

            "is_dark": is_dark,

            "accent_color": accent_hex

        }

    def set_overlay_theme(self, theme: str, theme_payload: Optional[dict] = None) -> dict:
        """Pushes the resolved Light/Dark theme (and optional custom token payload) to Overlay & Companion."""
        from core.theme_config import resolve_active_theme_payload, sanitize_theme_payload

        mode = "light" if str(theme).lower() == "light" else "dark"
        clean_payload = sanitize_theme_payload(theme_payload)
        effective_payload = clean_payload if clean_payload is not None else resolve_active_theme_payload(
            {"theme": mode},
            windows_is_dark=(mode != "light"),
        )
        self._last_theme_payload = effective_payload

        overlay_win = getattr(self, "_overlay_window", None)
        if self._is_window_ready(overlay_win):
            try:
                overlay_win.evaluate_js(
                    f"window.applyOverlayTheme && window.applyOverlayTheme({json.dumps(mode)}, {json.dumps(effective_payload)})"
                )
            except Exception:
                pass

        srv = getattr(self, "_companion_server", None)
        if srv is not None:
            try:
                srv.broadcast("ui_prefs_updated", {"theme_payload": effective_payload})
            except Exception:
                pass

        return {"success": True, "theme": mode, "theme_payload": effective_payload}



    # =========================================================================

    # Target Speaker Verification & Voice Profile Onboarding

    # =========================================================================



    def get_voice_profile_status(self) -> dict:

        """Returns the enrollment status, active threshold, and staged samples."""

        try:

            status = self._engine.voice_verifier.get_status()

            bio_cfg = self._config.get("audio", {}).get("voice_biometrics", {})

            status["enabled"] = bio_cfg.get("enabled", False)

            status["threshold"] = bio_cfg.get("threshold", 0.45)

            return {"success": True, **status}

        except Exception as e:

            return {"success": False, "error": str(e)}



    def start_voice_calibration(self) -> dict:

        """Clears any previous staged calibration samples to begin fresh onboarding."""

        try:

            self._engine.voice_verifier.clear_staged_samples()

            return {"success": True, "message": "Ready to record calibration samples."}

        except Exception as e:

            return {"success": False, "error": str(e)}



    def record_calibration_sample(self, prompt_index: int) -> dict:

        """

        Records a 3.5-second calibration utterance from the configured microphone

        at its native hardware sample rate, resamples to 16kHz 16-bit mono,

        and extracts a 512-dim CAM++ embedding vector.

        """

        was_calibrating = False

        try:

            # Temporarily mute assistant speech intake while recording calibration

            if self._engine and self._engine.audio and self._engine.is_running:

                self._engine.audio.is_calibrating = True

                was_calibrating = True



            audio_cfg = self._config.get("audio", {})

            in_idx = audio_cfg.get("input_device_index", None)



            # Query hardware device details to get native supported samplerate

            try:

                in_info = sd.query_devices(in_idx) if in_idx is not None else sd.query_devices(kind='input')

                hw_sr = int(in_info.get('default_samplerate', 48000))

                dev_idx = in_info.get('index', in_idx)

            except Exception:

                in_info = sd.query_devices(kind='input')

                hw_sr = int(in_info.get('default_samplerate', 48000))

                dev_idx = None



            duration = 3.5

            target_sr = 16000



            logger.info(f"[VOICE CALIBRATION] Recording prompt #{prompt_index} for {duration}s from mic #{dev_idx} ({hw_sr}Hz)...")

            

            # Record float32 at native hardware rate

            import numpy as np

            recording = sd.rec(

                int(duration * hw_sr),

                samplerate=hw_sr,

                channels=1,

                dtype='float32',

                device=dev_idx

            )

            sd.wait()



            # Resample to 16,000 Hz if hardware rate differs

            mono = recording.flatten() if recording.ndim == 1 else np.mean(recording, axis=1)

            if hw_sr == 48000 and target_sr == 16000:

                rem = len(mono) % 3

                if rem > 0:

                    mono = mono[:-rem]

                resampled = mono.reshape(-1, 3).mean(axis=1)

            elif hw_sr != target_sr:

                target_length = int(round(len(mono) * target_sr / hw_sr))

                if target_length > 0:

                    resampled = np.interp(

                        np.linspace(0.0, 1.0, target_length, endpoint=False),

                        np.linspace(0.0, 1.0, len(mono), endpoint=False),

                        mono

                    )

                else:

                    resampled = mono

            else:

                resampled = mono



            # Convert to 16-bit PCM integer

            audio_int16 = (np.clip(resampled, -1.0, 1.0) * 32767).astype(np.int16)



            import io, wave

            buf = io.BytesIO()

            with wave.open(buf, "wb") as wf:

                wf.setnchannels(1)

                wf.setsampwidth(2)

                wf.setframerate(target_sr)

                wf.writeframes(audio_int16.tobytes())

            wav_bytes = buf.getvalue()



            res = self._engine.voice_verifier.add_calibration_sample(wav_bytes)

            res["prompt_index"] = prompt_index

            return res

        except Exception as e:

            logger.error(f"[VOICE CALIBRATION ERROR] {e}")

            return {"success": False, "error": str(e)}

        finally:

            if was_calibrating and self._engine and self._engine.audio:

                self._engine.audio.is_calibrating = False



    def finalize_voice_profile(self, threshold: float = 0.45, enabled: bool = True) -> dict:

        """Averages calibration samples, saves voiceprint, and enables biometric gating."""

        try:

            res = self._engine.voice_verifier.finalize_calibration()

            if res.get("success"):

                with self._config_lock:

                    self._config.setdefault("audio", {}).setdefault("voice_biometrics", {})["enabled"] = enabled

                    self._config["audio"]["voice_biometrics"]["threshold"] = float(threshold)

                    save_config_atomic(self._config, self._config_path)

                self._on_engine_event("voice_profile_updated", {"enrolled": True, "enabled": enabled, "threshold": threshold})

            return res

        except Exception as e:

            logger.error(f"[VOICE CALIBRATION FINALIZE ERROR] {e}")

            return {"success": False, "error": str(e)}



    def save_voice_biometrics_settings(self, enabled: bool, threshold: float) -> dict:

        """Updates biometric enabled toggle and sensitivity threshold."""

        try:

            with self._config_lock:

                self._config.setdefault("audio", {}).setdefault("voice_biometrics", {})["enabled"] = bool(enabled)

                self._config["audio"]["voice_biometrics"]["threshold"] = float(threshold)

                save_config_atomic(self._config, self._config_path)

            self._on_engine_event("voice_profile_updated", {"enrolled": self._engine.voice_verifier.is_enrolled(), "enabled": enabled, "threshold": threshold})

            return {"success": True, "enabled": enabled, "threshold": threshold}

        except Exception as e:

            return {"success": False, "error": str(e)}



    def delete_voice_profile(self) -> dict:

        """Removes enrolled voiceprint profile."""

        try:

            res = self._engine.voice_verifier.delete_profile()

            with self._config_lock:

                self._config.setdefault("audio", {}).setdefault("voice_biometrics", {})["enabled"] = False

                save_config_atomic(self._config, self._config_path)

            self._on_engine_event("voice_profile_updated", {"enrolled": False, "enabled": False})

            return res

        except Exception as e:



            return {"success": False, "error": str(e)}



    # =========================================================================

    # Window & Floating Overlay Controls

    # =========================================================================



    def restore_main_window(self) -> dict:

        """Restores the main window from minimized or hidden state and focuses it."""

        try:

            if self._window:

                self._window.show()

                self._window.restore()

                if sys.platform == "win32":

                    try:

                        import win32gui

                        import win32con

                        hwnd = None

                        if hasattr(self._window, "native") and self._window.native and hasattr(self._window.native, "Handle"):

                            try:

                                hwnd = self._window.native.Handle.ToInt64()

                            except Exception:

                                hwnd = None

                        if not hwnd:

                            hwnd = win32gui.FindWindow(None, "Soleneth")

                        if hwnd and win32gui.IsWindow(hwnd):

                            win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)

                            win32gui.SetForegroundWindow(hwnd)

                    except Exception as ex:

                        logger.warning(f"[RESTORE MAIN WIN32 ERROR] {ex}")

                cfg = self._config.get("ui", {})

                mode = cfg.get("floating_overlay", "on_minimize")

                if mode == "on_minimize" and getattr(self, "_overlay_window", None):

                    self._overlay_window.hide()

                    self._overlay_visible = False

            return {"success": True}

        except Exception as e:

            return {"success": False, "error": str(e)}



    def reset_overlay_position(self) -> dict:

        """Resets saved HUD positions for Mini, Normal, and Max back to top-right of the primary display."""

        try:

            from ui.hud_window import (
                clamp_window_position,
                move_overlay_physical,
                _get_dpi_scale_for_window,
            )

            cur_mode = getattr(self, "_current_hud_mode", "normal")
            w, h = self.get_hud_size(cur_mode if cur_mode in ("mini", "normal", "max") else "normal")

            overlay_win = getattr(self, "_overlay_window", None)
            scale = _get_dpi_scale_for_window(overlay_win)
            cx, cy = clamp_window_position(None, None, width=int(round(w * scale)), height=int(round(h * scale)))

            with self._config_lock:
                ui_cfg = self._config.setdefault("ui", {})
                ui_cfg["hud_positions"] = {"mini": None, "normal": None, "max": None}
                ui_cfg.pop("overlay_x", None)
                ui_cfg.pop("overlay_y", None)
                if getattr(self, "_config_path", None):
                    save_config_atomic(self._config, self._config_path)

            if overlay_win and cur_mode != "dot":
                hud_b = getattr(self, "_hud_bridge", None)
                if hud_b is not None and hasattr(hud_b, "_suppress_move_save_until"):
                    hud_b._suppress_move_save_until = time.monotonic() + 0.75
                move_overlay_physical(overlay_win, cx, cy)
                self.show_overlay()

            return {"success": True, "x": cx, "y": cy}

        except Exception as e:

            logger.warning(f"[RESET OVERLAY ERROR] {e}")

            return {"success": False, "error": str(e)}



    def set_dot_overlay(self, dot_overlay) -> None:
        """Attaches the native click-through DotOverlayWindow managed by HudWindow."""
        self._dot_overlay = dot_overlay
        self._sync_dot_overlay_config()

    def _sync_dot_overlay_config(self, active_game_process: Optional[str] = None) -> None:
        """Applies latest dot size, corner position, monitor, and colors when Dot Mode is active."""
        self._active_game_process_for_dot = active_game_process if active_game_process is not None else getattr(self, "_active_game_process_for_dot", "")
        hud_b = getattr(self, "_hud_bridge", None)
        ui_cfg = self.get_raw_config().get("ui", {}) or {}
        if hud_b is not None and hasattr(hud_b, "apply_hud_opacity"):
            try:
                hud_b.apply_hud_opacity(ui_cfg.get("hud_opacity", 1.0))
            except Exception:
                pass
        if hud_b is not None and hasattr(hud_b, "set_dot_status"):
            try:
                if isinstance(ui_cfg.get("hud_colors"), dict):
                    hud_b.set_dot_status(colors=ui_cfg["hud_colors"])
            except Exception:
                pass
        if getattr(self, "_current_hud_mode", "normal") == "dot" and getattr(self, "_overlay_visible", False):
            if hud_b is not None and hasattr(hud_b, "apply_dot_layout"):
                try:
                    hud_b.apply_dot_layout(active_game_process=self._active_game_process_for_dot)
                except Exception:
                    pass
        elif getattr(self, "_current_hud_mode", "normal") in ("mini", "normal", "max", "media") and getattr(self, "_overlay_visible", False):
            if hud_b is not None and hasattr(hud_b, "apply_vr_hud_layout"):
                try:
                    hud_b.apply_vr_hud_layout(mode=getattr(self, "_current_hud_mode", "normal"), show=True)
                except Exception:
                    pass

    def get_vr_status(self) -> dict:
        """Returns VR backend availability and live VR Dot & HUD overlay status."""
        hud_b = getattr(self, "_hud_bridge", None)
        if hud_b is not None and hasattr(hud_b, "get_vr_status"):
            try:
                return hud_b.get_vr_status()
            except Exception as e:
                return {"success": False, "error": str(e)}
        from ui.vr_dot_overlay import is_openvr_available
        from ui.openxr_overlay_backend import detect_openxr_runtime, is_openxr_available
        ui_cfg = self.get_raw_config().get("ui", {}) or {}
        xr_info = detect_openxr_runtime()
        return {
            "success": True,
            "openvr_installed": is_openvr_available(),
            "openxr_installed": is_openxr_available(),
            "openxr_runtime_configured": xr_info["configured"],
            "openxr_runtime_name": xr_info["name"],
            "openxr_extx_overlay": False,
            "vr_runtime_pref": ui_cfg.get("vr_runtime", "auto"),
            "active_backend": "none",
            "enabled": bool(ui_cfg.get("vr_dot_enabled", True)),
            "connected": False,
            "hmd_present": False,
            "visible": False,
            "anchor": ui_cfg.get("vr_dot_anchor", "hmd"),
            "position": ui_cfg.get("dot_position", "top_right"),
            "inset": ui_cfg.get("vr_dot_inset", 0.62),
            "depth_m": ui_cfg.get("vr_dot_depth", 1.20),
            "scale": ui_cfg.get("vr_dot_scale", 1.00),
            "hud_enabled": bool(ui_cfg.get("vr_hud_enabled", True)),
            "hud_visible": False,
            "hud_anchor": ui_cfg.get("vr_hud_anchor", "cockpit"),
            "hud_depth_m": ui_cfg.get("vr_hud_depth", 1.35),
            "hud_scale": ui_cfg.get("vr_hud_scale", 1.00),
            "hud_offset_x": ui_cfg.get("vr_hud_offset_x", 0.0),
            "hud_offset_y": ui_cfg.get("vr_hud_offset_y", -0.18),
            "hud_curvature": ui_cfg.get("vr_hud_curvature", 0.12),
        }

    def get_vr_dot_status(self) -> dict:
        """Backwards-compatible alias for get_vr_status()."""
        return self.get_vr_status()

    def recenter_vr_hud(self) -> dict:
        """Recenters the cockpit-anchored VR HUD & Dot to the user's current HMD gaze direction."""
        hud_b = getattr(self, "_hud_bridge", None)
        if hud_b is not None and hasattr(hud_b, "recenter_vr_hud"):
            try:
                return hud_b.recenter_vr_hud()
            except Exception as e:
                return {"success": False, "error": str(e)}
        return {"success": False, "error": "HUD bridge not initialized"}

    def set_openxr_layer_registered(self, enable: bool = True) -> dict:
        """Registers or unregisters Soleneth's native C++ OpenXR Implicit API Layer in HKCU."""
        try:
            from ui.openxr_overlay_backend import register_openxr_layer
            return register_openxr_layer(enable=bool(enable))
        except Exception as e:
            return {"success": False, "error": str(e)}

    def reset_vr_settings(self) -> dict:
        """Resets unified VR Overlay settings to safe defaults, persists to config, and recenters."""
        try:
            from ui.vr_overlay_manager import DEFAULT_VR_SETTINGS
            d = DEFAULT_VR_SETTINGS
            with self._config_lock:
                ui_cfg = self._config.setdefault("ui", {})
                ui_cfg["vr_dot_enabled"] = d["vr_enabled"]
                ui_cfg["vr_dot_anchor"] = d["vr_anchor"]
                ui_cfg["vr_dot_x"] = d["vr_x"]
                ui_cfg["vr_dot_y"] = d["vr_y"]
                ui_cfg["vr_dot_depth"] = d["vr_depth"]
                ui_cfg["vr_dot_scale"] = d["vr_scale"]
                ui_cfg["vr_hud_enabled"] = d["vr_enabled"]
                ui_cfg["vr_hud_anchor"] = d["vr_anchor"]
                ui_cfg["vr_hud_offset_x"] = d["vr_x"]
                ui_cfg["vr_hud_offset_y"] = d["vr_y"]
                ui_cfg["vr_hud_depth"] = d["vr_depth"]
                ui_cfg["vr_hud_scale"] = d["vr_scale"]
                ui_cfg["vr_hud_curvature"] = d["vr_curvature"]
                ui_cfg["vr_hud_yaw"] = d["vr_yaw"]
                ui_cfg["vr_hud_pitch"] = d["vr_pitch"]
                ui_cfg["vr_hud_roll"] = d["vr_roll"]
                ui_cfg["vr_opacity"] = d["vr_opacity"]
                ui_cfg["vr_wrist_auto_hide"] = d["vr_wrist_auto_hide"]
                ui_cfg["vr_wrist_smoothing"] = d["vr_wrist_smoothing"]
                ui_cfg["vr_hmd_smoothing"] = d["vr_hmd_smoothing"]
                ui_cfg["vr_runtime"] = d["vr_runtime"]
                if getattr(self, "_config_path", None):
                    sync_config_schema(self._config)
                    save_config_atomic(self._config, self._config_path)
            hud_b = getattr(self, "_hud_bridge", None)
            if hud_b is not None and hasattr(hud_b, "reset_vr_settings"):
                hud_b.reset_vr_settings()
            self._on_engine_event("vr_settings_updated", self._build_vr_settings_event_payload())
            return {"success": True, "defaults": dict(d)}
        except Exception as e:
            return {"success": False, "error": str(e)}

    def preview_hud_settings(self, ui_updates: dict) -> dict:
        """Live-previews Dot size/position/monitor, VR Dot & VR HUD settings, and custom HUD status colors."""
        try:
            from ui.dot_overlay import (
                normalize_dot_position,
                normalize_dot_size,
                normalize_hud_opacity,
                sanitize_hud_colors,
            )
            from ui.vr_dot_overlay import (
                normalize_vr_dot_anchor,
                normalize_vr_dot_depth,
                normalize_vr_dot_inset,
                normalize_vr_dot_scale,
                normalize_vr_dot_x,
                normalize_vr_dot_y,
            )
            from ui.vr_overlay_manager import (
                normalize_vr_hmd_smoothing,
                normalize_vr_hud_anchor,
                normalize_vr_hud_curvature,
                normalize_vr_hud_depth,
                normalize_vr_hud_offset_x,
                normalize_vr_hud_offset_y,
                normalize_vr_hud_scale,
                normalize_vr_opacity,
                normalize_vr_pitch,
                normalize_vr_roll,
                normalize_vr_wrist_smoothing,
                normalize_vr_yaw,
            )
            updates = ui_updates if isinstance(ui_updates, dict) else {}
            # Persist live VR overlay slider adjustments immediately into config so Game Mode
            # toggles, HUD mode cycles, and restarts always restore the user's last VR position.
            vr_norm_updates = {}
            if "vr_dot_enabled" in updates:
                vr_norm_updates["vr_dot_enabled"] = bool(updates["vr_dot_enabled"])
            if "vr_dot_anchor" in updates:
                vr_norm_updates["vr_dot_anchor"] = normalize_vr_dot_anchor(updates["vr_dot_anchor"])
            if "vr_dot_inset" in updates:
                vr_norm_updates["vr_dot_inset"] = normalize_vr_dot_inset(updates["vr_dot_inset"])
            if "vr_dot_x" in updates:
                vr_norm_updates["vr_dot_x"] = normalize_vr_dot_x(updates["vr_dot_x"])
            if "vr_dot_y" in updates:
                vr_norm_updates["vr_dot_y"] = normalize_vr_dot_y(updates["vr_dot_y"])
            if "vr_dot_depth" in updates:
                vr_norm_updates["vr_dot_depth"] = normalize_vr_dot_depth(updates["vr_dot_depth"])
            if "vr_dot_scale" in updates:
                vr_norm_updates["vr_dot_scale"] = normalize_vr_dot_scale(updates["vr_dot_scale"])
            if "vr_hud_enabled" in updates:
                vr_norm_updates["vr_hud_enabled"] = bool(updates["vr_hud_enabled"])
            if "vr_hud_anchor" in updates:
                vr_norm_updates["vr_hud_anchor"] = normalize_vr_hud_anchor(updates["vr_hud_anchor"])
            if "vr_hud_depth" in updates:
                vr_norm_updates["vr_hud_depth"] = normalize_vr_hud_depth(updates["vr_hud_depth"])
            if "vr_hud_scale" in updates:
                vr_norm_updates["vr_hud_scale"] = normalize_vr_hud_scale(updates["vr_hud_scale"])
            if "vr_hud_offset_x" in updates:
                vr_norm_updates["vr_hud_offset_x"] = normalize_vr_hud_offset_x(updates["vr_hud_offset_x"])
            if "vr_hud_offset_y" in updates:
                vr_norm_updates["vr_hud_offset_y"] = normalize_vr_hud_offset_y(updates["vr_hud_offset_y"])
            if "vr_hud_curvature" in updates:
                vr_norm_updates["vr_hud_curvature"] = normalize_vr_hud_curvature(updates["vr_hud_curvature"])
            if "vr_hud_yaw" in updates:
                vr_norm_updates["vr_hud_yaw"] = normalize_vr_yaw(updates["vr_hud_yaw"])
            if "vr_hud_pitch" in updates:
                vr_norm_updates["vr_hud_pitch"] = normalize_vr_pitch(updates["vr_hud_pitch"])
            if "vr_hud_roll" in updates:
                vr_norm_updates["vr_hud_roll"] = normalize_vr_roll(updates["vr_hud_roll"])
            if "vr_opacity" in updates:
                vr_norm_updates["vr_opacity"] = normalize_vr_opacity(updates["vr_opacity"])
            if "vr_wrist_auto_hide" in updates:
                vr_norm_updates["vr_wrist_auto_hide"] = bool(updates["vr_wrist_auto_hide"])
            if "vr_wrist_smoothing" in updates:
                vr_norm_updates["vr_wrist_smoothing"] = normalize_vr_wrist_smoothing(updates["vr_wrist_smoothing"])
            if "vr_hmd_smoothing" in updates:
                vr_norm_updates["vr_hmd_smoothing"] = normalize_vr_hmd_smoothing(updates["vr_hmd_smoothing"])
            if "vr_runtime" in updates:
                from ui.openxr_overlay_backend import normalize_vr_runtime
                vr_norm_updates["vr_runtime"] = normalize_vr_runtime(updates["vr_runtime"])

            if vr_norm_updates and isinstance(getattr(self, "_config", None), dict):
                lock = getattr(self, "_config_lock", None)
                if lock is not None:
                    with lock:
                        ui_cfg = self._config.setdefault("ui", {})
                        changed = any(ui_cfg.get(k) != v for k, v in vr_norm_updates.items())
                        if changed:
                            ui_cfg.update(vr_norm_updates)
                            if getattr(self, "_config_path", None):
                                save_config_atomic(self._config, self._config_path)
                else:
                    ui_cfg = self._config.setdefault("ui", {})
                    ui_cfg.update(vr_norm_updates)

            hud_b = getattr(self, "_hud_bridge", None)
            if "hud_opacity" in updates and hud_b is not None and hasattr(hud_b, "apply_hud_opacity"):
                hud_b.apply_hud_opacity(normalize_hud_opacity(updates["hud_opacity"]))
            if "hud_colors" in updates:
                clean_colors = sanitize_hud_colors(updates["hud_colors"])
                if hud_b is not None and hasattr(hud_b, "set_dot_status"):
                    hud_b.set_dot_status(colors=clean_colors)
                self._on_engine_event("hud_colors_preview", {"hud_colors": clean_colors})
            cur_mode = getattr(self, "_current_hud_mode", "normal")
            if getattr(self, "_overlay_visible", False) and hud_b is not None:
                if cur_mode == "dot" and hasattr(hud_b, "apply_dot_layout"):
                    hud_b.apply_dot_layout(
                        dot_size=normalize_dot_size(updates["dot_size"]) if "dot_size" in updates else None,
                        dot_position=normalize_dot_position(updates["dot_position"]) if "dot_position" in updates else None,
                        dot_monitor=str(updates["dot_monitor"]) if "dot_monitor" in updates else None,
                        active_game_process=getattr(self, "_active_game_process_for_dot", ""),
                        vr_dot_enabled=bool(updates["vr_dot_enabled"]) if "vr_dot_enabled" in updates else None,
                        vr_dot_anchor=normalize_vr_dot_anchor(updates["vr_dot_anchor"]) if "vr_dot_anchor" in updates else None,
                        vr_dot_inset=normalize_vr_dot_inset(updates["vr_dot_inset"]) if "vr_dot_inset" in updates else None,
                        vr_dot_x=normalize_vr_dot_x(updates["vr_dot_x"]) if "vr_dot_x" in updates else None,
                        vr_dot_y=normalize_vr_dot_y(updates["vr_dot_y"]) if "vr_dot_y" in updates else None,
                        vr_dot_depth=normalize_vr_dot_depth(updates["vr_dot_depth"]) if "vr_dot_depth" in updates else None,
                        vr_dot_scale=normalize_vr_dot_scale(updates["vr_dot_scale"]) if "vr_dot_scale" in updates else None,
                    )
                if hasattr(hud_b, "apply_vr_hud_layout"):
                    hud_b.apply_vr_hud_layout(
                        mode=cur_mode if cur_mode in ("mini", "normal", "max", "media") else None,
                        vr_hud_enabled=bool(updates["vr_hud_enabled"]) if "vr_hud_enabled" in updates else None,
                        vr_hud_anchor=normalize_vr_hud_anchor(updates["vr_hud_anchor"]) if "vr_hud_anchor" in updates else None,
                        vr_hud_depth=normalize_vr_hud_depth(updates["vr_hud_depth"]) if "vr_hud_depth" in updates else None,
                        vr_hud_scale=normalize_vr_hud_scale(updates["vr_hud_scale"]) if "vr_hud_scale" in updates else None,
                        vr_hud_offset_x=normalize_vr_hud_offset_x(updates["vr_hud_offset_x"]) if "vr_hud_offset_x" in updates else None,
                        vr_hud_offset_y=normalize_vr_hud_offset_y(updates["vr_hud_offset_y"]) if "vr_hud_offset_y" in updates else None,
                        vr_hud_curvature=normalize_vr_hud_curvature(updates["vr_hud_curvature"]) if "vr_hud_curvature" in updates else None,
                        vr_hud_yaw=normalize_vr_yaw(updates["vr_hud_yaw"]) if "vr_hud_yaw" in updates else None,
                        vr_hud_pitch=normalize_vr_pitch(updates["vr_hud_pitch"]) if "vr_hud_pitch" in updates else None,
                        vr_hud_roll=normalize_vr_roll(updates["vr_hud_roll"]) if "vr_hud_roll" in updates else None,
                        vr_opacity=normalize_vr_opacity(updates["vr_opacity"]) if "vr_opacity" in updates else None,
                        vr_wrist_auto_hide=bool(updates["vr_wrist_auto_hide"]) if "vr_wrist_auto_hide" in updates else None,
                        vr_wrist_smoothing=normalize_vr_wrist_smoothing(updates["vr_wrist_smoothing"]) if "vr_wrist_smoothing" in updates else None,
                        vr_hmd_smoothing=normalize_vr_hmd_smoothing(updates["vr_hmd_smoothing"]) if "vr_hmd_smoothing" in updates else None,
                        vr_runtime=str(updates["vr_runtime"]) if "vr_runtime" in updates else None,
                        show=(cur_mode in ("mini", "normal", "max", "media")),
                    )
            if vr_norm_updates and hud_b is not None and getattr(hud_b, "_vr_manager", None) is not None:
                try:
                    hud_b._vr_manager.save_current_to_profile()
                except Exception:
                    pass
            return {"success": True}
        except Exception as e:
            return {"success": False, "error": str(e)}

    def _build_vr_settings_event_payload(self) -> dict:
        ui_cfg = (self.get_raw_config() or {}).get("ui", {}) or {}
        st = self.get_vr_status()
        gid = st.get("game_id") or "default"
        auto_sw = False
        if gid != "default" and hasattr(self, "game_mgr") and self.game_mgr:
            auto_sw = self.game_mgr.get_vr_preset_auto_switch(gid)
        return {
            "vr_hud_enabled": bool(ui_cfg.get("vr_hud_enabled", True)),
            "vr_hud_anchor": ui_cfg.get("vr_hud_anchor", "cockpit"),
            "vr_hud_offset_x": ui_cfg.get("vr_hud_offset_x", 0.0),
            "vr_hud_offset_y": ui_cfg.get("vr_hud_offset_y", -0.12),
            "vr_hud_depth": ui_cfg.get("vr_hud_depth", 1.25),
            "vr_hud_scale": ui_cfg.get("vr_hud_scale", 1.00),
            "vr_opacity": ui_cfg.get("vr_opacity", 0.95),
            "vr_hud_curvature": ui_cfg.get("vr_hud_curvature", 0.12),
            "vr_hud_yaw": ui_cfg.get("vr_hud_yaw", 0.0),
            "vr_hud_pitch": ui_cfg.get("vr_hud_pitch", 0.0),
            "vr_hud_roll": ui_cfg.get("vr_hud_roll", 0.0),
            "headset_key": st.get("headset_key", "default_hmd"),
            "headset_name": st.get("headset_name", "Default HMD"),
            "game_id": gid,
            "active_preset": st.get("active_preset", ""),
            "presets": st.get("presets", {}),
            "vr_preset_auto_switch": auto_sw,
        }

    def nudge_vr_hud(self, deltas: Optional[dict] = None) -> dict:
        """Applies relative deltas to the VR HUD, persists per-headset/per-game, and notifies UI."""
        hud_b = getattr(self, "_hud_bridge", None)
        if hud_b is None or not hasattr(hud_b, "nudge_vr_hud"):
            return {"success": False, "error": "HUD bridge not initialized"}
        d = deltas if isinstance(deltas, dict) else {}
        res = hud_b.nudge_vr_hud(
            dx=float(d.get("dx", 0.0) or 0.0),
            dy=float(d.get("dy", 0.0) or 0.0),
            dz=float(d.get("dz", 0.0) or 0.0),
            d_scale=float(d.get("d_scale", 0.0) or 0.0),
            d_yaw=float(d.get("d_yaw", 0.0) or 0.0),
            d_pitch=float(d.get("d_pitch", 0.0) or 0.0),
            d_roll=float(d.get("d_roll", 0.0) or 0.0),
            d_opacity=float(d.get("d_opacity", 0.0) or 0.0),
            d_curvature=float(d.get("d_curvature", 0.0) or 0.0),
        )
        self._on_engine_event("vr_settings_updated", self._build_vr_settings_event_payload())
        return res

    def _get_seed_presets_for_game(self, game_id: Optional[str]):
        """Returns `(seed_presets_or_none, has_auto_switch_triggers)` for `game_id`."""
        gid = str(game_id or "").strip()
        if not gid or gid == "default":
            return (None, False)
        if hasattr(self, "game_mgr") and self.game_mgr and hasattr(self.game_mgr, "get_module_vr_config"):
            try:
                mcfg = self.game_mgr.get_module_vr_config(gid) or {}
                raw_presets = mcfg.get("default_vr_presets")
                seed = raw_presets if isinstance(raw_presets, dict) else {}
                return (seed, bool(mcfg.get("has_auto_switch_triggers", False)))
            except Exception:
                pass
        return ({}, False)

    def _resolve_vr_game_id(self, game_id: Optional[str] = None) -> Optional[str]:
        if game_id is not None:
            return game_id
        if hasattr(self, "game_mgr") and self.game_mgr and getattr(self.game_mgr, "game_mode_enabled", False):
            return self.game_mgr.data.get("active_profile") or "default"
        return None

    def get_vr_presets(self, game_id: Optional[str] = None) -> dict:
        """Returns VR HUD presets, active slot badge, and auto-switch toggle state."""
        gid = self._resolve_vr_game_id(game_id)
        seed_presets, has_auto = self._get_seed_presets_for_game(gid)
        hud_b = getattr(self, "_hud_bridge", None)
        if hud_b is not None and hasattr(hud_b, "get_vr_presets"):
            try:
                res = hud_b.get_vr_presets(game_id=gid, seed_presets=seed_presets)
            except TypeError:
                res = hud_b.get_vr_presets(game_id=gid)
        else:
            from ui.vr_overlay_manager import DEFAULT_VR_PRESETS
            res = {
                "success": True,
                "presets": dict(seed_presets) if seed_presets else dict(DEFAULT_VR_PRESETS),
                "active_preset": "",
                "headset_key": "default_hmd",
                "headset_name": "Default HMD",
                "game_id": gid or "default",
            }
        eff_gid = res.get("game_id") or gid or "default"
        auto_sw = False
        if hasattr(self, "game_mgr") and self.game_mgr and eff_gid != "default":
            auto_sw = self.game_mgr.get_vr_preset_auto_switch(eff_gid)
        elif hasattr(self, "game_mgr") and self.game_mgr:
            active_g = self.game_mgr.data.get("active_profile") or ""
            if active_g:
                auto_sw = self.game_mgr.get_vr_preset_auto_switch(active_g)
        res["vr_preset_auto_switch"] = auto_sw
        res["has_auto_switch_triggers"] = has_auto
        return res

    def apply_vr_preset(self, preset_name: str, game_id: Optional[str] = None) -> dict:
        """Applies a named VR HUD preset (and optional HUD mode) and notifies UI."""
        gid = self._resolve_vr_game_id(game_id)
        seed_presets, _ = self._get_seed_presets_for_game(gid)
        hud_b = getattr(self, "_hud_bridge", None)
        if hud_b is None or not hasattr(hud_b, "apply_vr_preset"):
            return {"success": False, "error": "HUD bridge not initialized"}
        try:
            res = hud_b.apply_vr_preset(preset_name, game_id=gid, seed_presets=seed_presets)
        except TypeError:
            res = hud_b.apply_vr_preset(preset_name, game_id=gid)
        if res.get("success"):
            target_mode = res.get("hud_mode")
            if target_mode in ("mini", "normal", "max") and getattr(self, "_current_hud_mode", "normal") != target_mode:
                try:
                    self.set_hud_mode(target_mode)
                except Exception:
                    pass
            self._on_engine_event("vr_settings_updated", self._build_vr_settings_event_payload())
        return res

    def save_vr_preset(self, preset_name: str, game_id: Optional[str] = None) -> dict:
        """Saves current VR HUD placement & opacity as a named preset."""
        gid = self._resolve_vr_game_id(game_id)
        seed_presets, _ = self._get_seed_presets_for_game(gid)
        hud_b = getattr(self, "_hud_bridge", None)
        if hud_b is None or not hasattr(hud_b, "save_vr_preset"):
            return {"success": False, "error": "HUD bridge not initialized"}
        try:
            res = hud_b.save_vr_preset(preset_name, game_id=gid, seed_presets=seed_presets)
        except TypeError:
            res = hud_b.save_vr_preset(preset_name, game_id=gid)
        if res.get("success"):
            self._on_engine_event("vr_settings_updated", self._build_vr_settings_event_payload())
        return res

    def delete_vr_preset(self, preset_name: str, game_id: Optional[str] = None) -> dict:
        """Deletes a named VR HUD preset."""
        gid = self._resolve_vr_game_id(game_id)
        seed_presets, _ = self._get_seed_presets_for_game(gid)
        hud_b = getattr(self, "_hud_bridge", None)
        if hud_b is None or not hasattr(hud_b, "delete_vr_preset"):
            return {"success": False, "error": "HUD bridge not initialized"}
        try:
            res = hud_b.delete_vr_preset(preset_name, game_id=gid, seed_presets=seed_presets)
        except TypeError:
            res = hud_b.delete_vr_preset(preset_name, game_id=gid)
        if res.get("success"):
            self._on_engine_event("vr_settings_updated", self._build_vr_settings_event_payload())
        return res

    def get_game_vr_settings(self, game_id: str) -> dict:
        """Returns per-game VR HUD override state, module presets, auto-switch eligibility, and offsets."""
        gid = str(game_id or "").strip()
        if not gid:
            return {"success": False, "error": "game_id is required."}
        override_on = (
            self.game_mgr.get_vr_override_enabled(gid)
            if (hasattr(self, "game_mgr") and self.game_mgr and hasattr(self.game_mgr, "get_vr_override_enabled"))
            else False
        )
        seed_presets, has_auto = self._get_seed_presets_for_game(gid)
        auto_sw = (
            self.game_mgr.get_vr_preset_auto_switch(gid)
            if (hasattr(self, "game_mgr") and self.game_mgr and hasattr(self.game_mgr, "get_vr_preset_auto_switch"))
            else False
        )
        hud_b = getattr(self, "_hud_bridge", None)
        if hud_b is not None and hasattr(hud_b, "get_game_vr_profile"):
            prof_info = hud_b.get_game_vr_profile(gid)
            presets_info = self.get_vr_presets(game_id=gid)
            return {
                "success": True,
                "game_id": gid,
                "headset_key": prof_info.get("headset_key", "default_hmd"),
                "headset_name": prof_info.get("headset_name", "Default HMD"),
                "override_enabled": override_on,
                "has_auto_switch_triggers": has_auto,
                "auto_switch_enabled": auto_sw,
                "active_preset": presets_info.get("active_preset", ""),
                "presets": presets_info.get("presets", {}),
                "settings": prof_info.get("settings", {}),
            }

        # Fallback when _hud_bridge is not yet initialized
        from ui.vr_overlay_manager import DEFAULT_VR_SETTINGS
        ui_cfg = (self.get_raw_config() or {}).get("ui", {}) or {}
        profiles = ui_cfg.get("vr_profiles") or {}
        hk_map = profiles.get("default_hmd") if isinstance(profiles, dict) else {}
        saved = (hk_map.get(gid) or hk_map.get("default")) if isinstance(hk_map, dict) else None
        settings = dict(saved) if isinstance(saved, dict) else {
            "vr_enabled": bool(ui_cfg.get("vr_hud_enabled", True)),
            "vr_anchor": ui_cfg.get("vr_hud_anchor", DEFAULT_VR_SETTINGS["vr_anchor"]),
            "vr_x": ui_cfg.get("vr_hud_offset_x", DEFAULT_VR_SETTINGS["vr_x"]),
            "vr_y": ui_cfg.get("vr_hud_offset_y", DEFAULT_VR_SETTINGS["vr_y"]),
            "vr_depth": ui_cfg.get("vr_hud_depth", DEFAULT_VR_SETTINGS["vr_depth"]),
            "vr_scale": ui_cfg.get("vr_hud_scale", DEFAULT_VR_SETTINGS["vr_scale"]),
            "vr_opacity": ui_cfg.get("vr_opacity", DEFAULT_VR_SETTINGS["vr_opacity"]),
            "vr_curvature": ui_cfg.get("vr_hud_curvature", DEFAULT_VR_SETTINGS["vr_curvature"]),
            "vr_yaw": ui_cfg.get("vr_hud_yaw", DEFAULT_VR_SETTINGS["vr_yaw"]),
            "vr_pitch": ui_cfg.get("vr_hud_pitch", DEFAULT_VR_SETTINGS["vr_pitch"]),
            "vr_roll": ui_cfg.get("vr_hud_roll", DEFAULT_VR_SETTINGS["vr_roll"]),
            "vr_wrist_auto_hide": bool(ui_cfg.get("vr_wrist_auto_hide", True)),
            "vr_wrist_smoothing": ui_cfg.get("vr_wrist_smoothing", DEFAULT_VR_SETTINGS["vr_wrist_smoothing"]),
            "vr_hmd_smoothing": ui_cfg.get("vr_hmd_smoothing", DEFAULT_VR_SETTINGS["vr_hmd_smoothing"]),
        }
        return {
            "success": True,
            "game_id": gid,
            "headset_key": "default_hmd",
            "headset_name": "Default HMD",
            "override_enabled": override_on,
            "has_auto_switch_triggers": has_auto,
            "auto_switch_enabled": auto_sw,
            "active_preset": "",
            "presets": dict(seed_presets or {}),
            "settings": settings,
        }

    def set_game_vr_override(self, game_id: str, enabled: bool) -> dict:
        """Enables or disables per-game VR override and updates active context if running."""
        gid = str(game_id or "").strip()
        if not gid or not hasattr(self, "game_mgr") or not self.game_mgr:
            return {"success": False, "error": "GameManager not initialized or missing game_id."}
        res = self.game_mgr.set_vr_override_enabled(gid, bool(enabled))
        if not res.get("success"):
            return res
        hud_b = getattr(self, "_hud_bridge", None)
        is_active = bool(
            getattr(self.game_mgr, "game_mode_enabled", False)
            and self.game_mgr.data.get("active_profile") == gid
        )
        if hud_b is not None and hasattr(hud_b, "set_vr_context") and is_active:
            try:
                hud_b.set_vr_context(game_id=(gid if bool(enabled) else "default"))
            except Exception:
                pass
        return self.get_game_vr_settings(gid)

    def update_game_vr_settings(self, game_id: str, settings: Optional[dict] = None) -> dict:
        """Saves per-game VR HUD offsets/anchor/opacity for `game_id`."""
        gid = str(game_id or "").strip()
        if not gid:
            return {"success": False, "error": "game_id is required."}
        payload = settings if isinstance(settings, dict) else {}
        hud_b = getattr(self, "_hud_bridge", None)
        if hud_b is not None and hasattr(hud_b, "save_game_vr_profile"):
            res = hud_b.save_game_vr_profile(gid, payload)
            return {"success": bool(res.get("success", True)), **res}
        with self._config_lock:
            ui_cfg = self._config.setdefault("ui", {})
            profiles = ui_cfg.setdefault("vr_profiles", {})
            hk_map = profiles.setdefault("default_hmd", {})
            hk_map[gid] = dict(payload)
            if getattr(self, "_config_path", None):
                save_config_atomic(self._config, self._config_path)
        return {"success": True, "game_id": gid, "settings": dict(payload)}

    def reset_game_vr_settings(self, game_id: str) -> dict:
        """Resets `game_id`'s custom VR HUD override back to Global VR Defaults."""
        gid = str(game_id or "").strip()
        if not gid:
            return {"success": False, "error": "game_id is required."}
        hud_b = getattr(self, "_hud_bridge", None)
        if hud_b is not None and hasattr(hud_b, "reset_game_vr_profile"):
            hud_b.reset_game_vr_profile(gid)
        else:
            with self._config_lock:
                profiles = (self._config.get("ui") or {}).get("vr_profiles") or {}
                for hk_map in profiles.values():
                    if isinstance(hk_map, dict):
                        hk_map.pop(gid, None)
                if getattr(self, "_config_path", None):
                    save_config_atomic(self._config, self._config_path)
        return self.get_game_vr_settings(gid)

    def set_vr_preset_auto_switch(self, enabled: bool, game_id: Optional[str] = None) -> dict:
        """Toggles telemetry-driven VR HUD preset auto-switching for the active/specified game."""
        if not hasattr(self, "game_mgr") or not self.game_mgr:
            return {"success": False, "error": "GameManager not initialized"}
        gid = game_id or self.game_mgr.data.get("active_profile") or ""
        if not gid:
            return {"success": False, "error": "Select or launch a game profile first."}
        res = self.game_mgr.set_vr_preset_auto_switch(gid, bool(enabled))
        if res.get("success"):
            self._on_engine_event("vr_settings_updated", self._build_vr_settings_event_payload())
        return res

    def handle_vr_hud_command(self, cmd: dict) -> dict:
        """Executes a parsed voice VR HUD command (nudge, reset, recenter, preset)."""
        if not isinstance(cmd, dict):
            return {"success": False, "error": "Invalid VR HUD command."}
        action = str(cmd.get("action") or "").strip().lower()
        if action == "reset":
            res = self.reset_vr_settings()
            res["spoken_ack"] = cmd.get("spoken_ack", "VR HUD reset to defaults.")
            res["ui_message"] = cmd.get("ui_message", "VR HUD reset to default position.")
            return res
        if action == "recenter":
            res = self.recenter_vr_hud()
            res["spoken_ack"] = cmd.get("spoken_ack", "VR HUD recentered.")
            res["ui_message"] = cmd.get("ui_message", "VR HUD recentered to your gaze.")
            return res
        if action == "preset":
            pname = str(cmd.get("preset_name") or "").strip()
            res = self.apply_vr_preset(pname, game_id=cmd.get("game_id"))
            if res.get("success"):
                res["spoken_ack"] = f"Switched VR HUD to {res.get('preset_name', pname)} preset."
                res["ui_message"] = f"VR HUD preset: {res.get('preset_name', pname)}"
            return res
        if action == "nudge":
            res = self.nudge_vr_hud(cmd.get("deltas") or {})
            res["spoken_ack"] = cmd.get("spoken_ack", "VR HUD adjusted.")
            res["ui_message"] = cmd.get("ui_message", "VR HUD adjusted.")
            return res
        return {"success": False, "error": f"Unknown VR HUD action: {action}"}

    def handle_vr_hud_tool(self, action: str = "nudge", **kwargs) -> dict:
        """Adapter for the `adjust_vr_hud` LLM tool."""
        act = str(action or "nudge").strip().lower()
        if act in ("reset", "recenter"):
            res = self.handle_vr_hud_command({"action": act})
        elif act == "preset":
            res = self.handle_vr_hud_command({"action": "preset", "preset_name": kwargs.get("preset_name", "")})
        else:
            res = self.handle_vr_hud_command({"action": "nudge", "deltas": kwargs})
        return {"status": "success" if res.get("success") else "error", **res}

    def _apply_game_hud_preference(
        self,
        game_id: str,
        is_running: bool,
        profile: Optional[dict] = None,
    ) -> None:
        """
        Applies per-game HUD preference ('default', 'none', 'dot', 'mini', 'normal', 'max')
        when a game launches and restores the user's prior global HUD state when the game exits.
        """
        if not hasattr(self, "_game_hud_override_state"):
            self._game_hud_override_state = None
        if not hasattr(self, "_game_hud_override_game_id"):
            self._game_hud_override_game_id = None

        prof = profile or (self.game_mgr.get_profile(game_id) if (game_id and hasattr(self, "game_mgr") and self.game_mgr) else None)
        proc_name = str((prof or {}).get("process_name") or (prof or {}).get("executable") or "") if is_running else ""
        self._sync_dot_overlay_config(active_game_process=proc_name)

        if not is_running:
            saved = self._game_hud_override_state
            if saved is not None:
                self._game_hud_override_state = None
                self._game_hud_override_game_id = None
                prev_mode = saved.get("mode", "normal")
                prev_vis = bool(saved.get("visible", False))
                self._current_hud_mode = prev_mode
                if prev_vis:
                    self.show_overlay()
                else:
                    self.set_mode(prev_mode, persist=False)
                    self.hide_overlay()
            return

        pref = (
            self.game_mgr.get_hud_preference(game_id)
            if (game_id and hasattr(self, "game_mgr") and self.game_mgr and hasattr(self.game_mgr, "get_hud_preference"))
            else "default"
        )

        if pref == "default":
            # If user changed preference back to 'default' mid-game, restore saved global state
            if self._game_hud_override_state is not None and self._game_hud_override_game_id == game_id:
                saved = self._game_hud_override_state
                self._game_hud_override_state = None
                self._game_hud_override_game_id = None
                self.set_mode(saved.get("mode", "normal"), persist=False)
                if saved.get("visible"):
                    self.show_overlay()
                else:
                    self.hide_overlay()
            return

        # Save user's prior global HUD state once before applying game override
        if self._game_hud_override_state is None:
            self._game_hud_override_state = {
                "mode": getattr(self, "_current_hud_mode", self.get_raw_config().get("ui", {}).get("hud_mode", "normal")),
                "visible": bool(getattr(self, "_overlay_visible", False)),
            }
        self._game_hud_override_game_id = game_id

        if pref == "none":
            self.hide_overlay()
        elif pref in ("dot", "mini", "normal", "max"):
            self._current_hud_mode = pref
            self.show_overlay()
            self.set_mode(pref, persist=False)

    @staticmethod
    def _is_webview_window_shown(win_obj) -> bool:
        """
        Returns True only if a pywebview Window is safe to call `.hide()` on without
        blocking forever inside pywebview's `@_shown_call` (`events.shown.wait()`).
        """
        if win_obj is None:
            return False
        events = getattr(win_obj, "events", None)
        shown_ev = getattr(events, "shown", None) if events is not None else None
        if shown_ev is not None and hasattr(shown_ev, "is_set"):
            try:
                return bool(shown_ev.is_set())
            except Exception:
                return False
        # Mock windows in unit tests don't have a real threading.Event on events.shown
        return True

    def _safe_hide_overlay_window(self) -> None:
        """Safely hides the WebView2 overlay window without deadlocking if it was created hidden=True."""
        overlay_win = getattr(self, "_overlay_window", None)
        if overlay_win is None:
            return
        if not self._is_webview_window_shown(overlay_win):
            return
        try:
            overlay_win.hide()
        except Exception:
            pass
        try:
            from ui.hud_window import hide_overlay_no_activate
            hide_overlay_no_activate(overlay_win)
        except Exception:
            pass

    def show_overlay(self) -> dict:

        """Explicitly displays the floating overlay (circular WinForms Dot in dot mode, or WebView2 card in mini/normal/max)."""

        try:
            from core.display_power import should_suppress_desktop_wake

            if should_suppress_desktop_wake(require_companion_turn=False):
                self._deferred_overlay_show = True
                logger.info("[DISPLAY_POWER] Suppressed show_overlay() while PC display is asleep.")
                return {"success": True, "deferred": True, "reason": "display_asleep"}

            self._deferred_overlay_show = False
            cur_mode = getattr(self, "_current_hud_mode", "normal")
            overlay_win = getattr(self, "_overlay_window", None)
            hud_b = getattr(self, "_hud_bridge", None)

            if cur_mode == "dot":
                self._safe_hide_overlay_window()
                self._overlay_visible = True
                if hud_b is not None and hasattr(hud_b, "set_mode"):
                    hud_b.set_mode("dot")
                return {"success": True}

            if hud_b is not None and hasattr(hud_b, "hide_dot"):
                try:
                    hud_b.hide_dot()
                except Exception:
                    pass

            if overlay_win:

                if hud_b is not None and hasattr(hud_b, "prepare_overlay_bounds_before_show"):
                    try:
                        hud_b.prepare_overlay_bounds_before_show(cur_mode)
                    except Exception:
                        pass
                else:
                    from ui.hud_window import (
                        clamp_window_position,
                        move_overlay_physical,
                        _get_dpi_scale_for_window,
                    )

                    w, h = self.get_hud_size(cur_mode)
                    saved_x, saved_y = self.get_overlay_position(cur_mode)
                    scale = _get_dpi_scale_for_window(overlay_win)
                    cx, cy = clamp_window_position(
                        saved_x,
                        saved_y,
                        width=int(round(w * scale)),
                        height=int(round(h * scale)),
                    )
                    if hud_b is not None and hasattr(hud_b, "_suppress_move_save_until"):
                        hud_b._suppress_move_save_until = time.monotonic() + 0.75
                    move_overlay_physical(overlay_win, cx, cy)

                from ui.hud_window import show_overlay_no_activate

                show_overlay_no_activate(overlay_win, cur_mode)

                self._overlay_visible = True

                self.set_mode(cur_mode, persist=False)

                last_status = getattr(self, "_last_status_event", None)
                if isinstance(last_status, dict) and self._is_window_ready(overlay_win):
                    try:
                        status_payload = json.dumps({"type": "status", "data": last_status})
                        overlay_win.evaluate_js(
                            f"if (window.solenethOverlay && window.solenethOverlay.handleEvent) {{ window.solenethOverlay.handleEvent({status_payload}); }}"
                        )
                    except Exception:
                        pass

            return {"success": True}

        except Exception as e:

            return {"success": False, "error": str(e)}



    def hide_overlay(self) -> dict:

        """Hides both the floating WebView2 overlay window and the circular Dot indicator."""

        try:

            self._safe_hide_overlay_window()

            hud_b = getattr(self, "_hud_bridge", None)
            if hud_b is not None and hasattr(hud_b, "hide_dot"):
                try:
                    hud_b.hide_dot()
                except Exception:
                    pass
            if hud_b is not None and hasattr(hud_b, "hide_vr_hud"):
                try:
                    hud_b.hide_vr_hud()
                except Exception:
                    pass

            if getattr(self, "_dot_overlay", None):

                self._dot_overlay.hide()

            self._overlay_visible = False

            return {"success": True}

        except Exception as e:

            return {"success": False, "error": str(e)}



    def toggle_overlay(self) -> dict:

        """Toggles visibility of the floating overlay (including Dot mode)."""

        try:

            if getattr(self, "_overlay_visible", False):

                self.hide_overlay()

            else:

                self.show_overlay()

            return {"success": True, "visible": getattr(self, "_overlay_visible", False)}

        except Exception as e:

            return {"success": False, "error": str(e)}



    def get_hud_size(self, mode: Optional[str] = None) -> tuple[int, int]:
        """Returns the logical (width, height) dimensions for the given HUD card mode."""
        norm_mode = str(mode or getattr(self, "_current_hud_mode", "normal") or "normal").strip().lower()
        ui_cur = (self.get_raw_config().get("ui", {}) if hasattr(self, "get_raw_config") else {}) or {}
        if norm_mode == "mini":
            hud_b = getattr(self, "_hud_bridge", None)
            if hud_b is not None and getattr(hud_b, "_mini_fps_visible", False):
                return tuple(getattr(hud_b, "_mini_wide_size", (245, 56)))
            return (176, 56)
        if norm_mode == "max":
            sz = ui_cur.get("hud_max_size") or [560, 480]
            return (int(sz[0]), int(sz[1]))
        if norm_mode == "media":
            in_app = self._get_in_app_media_service()
            sub = in_app.get_media_submode() if in_app is not None else "pip"
            if sub == "pip":
                sz = ui_cur.get("hud_media_pip_size") or [480, 270]
            else:
                sz = ui_cur.get("hud_media_size") or [880, 560]
            return (int(sz[0]), int(sz[1]))
        sz = ui_cur.get("hud_normal_size") or [440, 180]
        return (int(sz[0]), int(sz[1]))

    def get_overlay_position(self, mode: Optional[str] = None) -> tuple[Optional[int], Optional[int]]:
        """Returns the saved physical (x, y) anchor for the requested HUD card mode, or (None, None)."""
        norm_mode = str(mode or getattr(self, "_current_hud_mode", "normal") or "normal").strip().lower()
        if norm_mode not in ("mini", "normal", "max", "media"):
            return (None, None)
        ui_cur = (self.get_raw_config().get("ui", {}) if hasattr(self, "get_raw_config") else {}) or {}
        positions = ui_cur.get("hud_positions")
        if isinstance(positions, dict):
            pos = positions.get(norm_mode)
            if isinstance(pos, (list, tuple)) and len(pos) == 2:
                try:
                    return (int(round(float(pos[0]))), int(round(float(pos[1]))))
                except (TypeError, ValueError):
                    pass
        return (None, None)

    def save_hud_size(self, mode: str, width: int, height: int) -> dict:
        """Persists user-resized Normal or Max HUD dimensions to config.json across sessions."""
        try:
            norm_mode = str(mode or "normal").strip().lower()
            if norm_mode not in ("normal", "max", "media"):
                return {"success": True, "mode": norm_mode}
            w = max(200, min(1920, int(round(float(width)))))
            h = max(80, min(1200, int(round(float(height)))))
            if norm_mode == "normal":
                key = "hud_normal_size"
            elif norm_mode == "max":
                key = "hud_max_size"
            else:
                in_app = self._get_in_app_media_service()
                sub = in_app.get_media_submode() if in_app is not None else "pip"
                key = "hud_media_pip_size" if sub == "pip" else "hud_media_size"
            with self._config_lock:
                ui_cfg = self._config.setdefault("ui", {})
                if ui_cfg.get(key) == [w, h]:
                    return {"success": True, "mode": norm_mode, "width": w, "height": h}
                ui_cfg[key] = [w, h]
                if getattr(self, "_config_path", None):
                    save_config_atomic(self._config, self._config_path)
            return {"success": True, "mode": norm_mode, "width": w, "height": h}
        except Exception as e:
            logger.warning(f"[HUD SIZE SAVE ERROR] {e}")
            return {"success": False, "error": str(e)}

    def save_overlay_position(self, x: int, y: int, mode: Optional[str] = None) -> dict:

        """Persists the floating overlay window physical coordinates independently per HUD card mode."""

        try:

            from ui.hud_window import clamp_window_position, _get_dpi_scale_for_window

            cur_mode = str(mode or getattr(self, "_current_hud_mode", "normal") or "normal").strip().lower()
            if cur_mode not in ("mini", "normal", "max", "media"):
                return {"success": True, "mode": cur_mode}
            w, h = self.get_hud_size(cur_mode)
            scale = _get_dpi_scale_for_window(getattr(self, "_overlay_window", None))

            cx, cy = clamp_window_position(x, y, width=int(round(w * scale)), height=int(round(h * scale)))

            with self._config_lock:

                ui_cfg = self._config.setdefault("ui", {})
                positions = ui_cfg.get("hud_positions")
                if not isinstance(positions, dict):
                    positions = {"mini": None, "normal": None, "max": None}
                    ui_cfg["hud_positions"] = positions
                else:
                    for m in ("mini", "normal", "max"):
                        positions.setdefault(m, None)

                if positions.get(cur_mode) == [cx, cy] and ui_cfg.get("overlay_x") == cx and ui_cfg.get("overlay_y") == cy:

                    return {"success": True, "mode": cur_mode, "x": cx, "y": cy}

                positions[cur_mode] = [cx, cy]
                ui_cfg["overlay_x"] = cx
                ui_cfg["overlay_y"] = cy

                if getattr(self, "_config_path", None):
                    save_config_atomic(self._config, self._config_path)

            return {"success": True, "mode": cur_mode, "x": cx, "y": cy}



        except Exception as e:

            logger.warning(f"[OVERLAY POSITION SAVE ERROR] {e}")

            return {"success": False, "error": str(e)}



    def move_overlay(self, x: int, y: int) -> dict:

        """Moves the floating HUD overlay window to screen coordinates (x, y) with boundary clamping."""

        try:

            if getattr(self, "_overlay_window", None):

                from ui.hud_window import clamp_window_position

                cur_mode = getattr(self, "_current_hud_mode", "normal")

                w, h = (180, 52) if cur_mode == "mini" else ((560, 480) if cur_mode == "max" else (440, 180))

                cx, cy = clamp_window_position(x, y, width=w, height=h)

                self._overlay_window.move(cx, cy)

                return {"success": True}

        except Exception as e:

            return {"success": False, "error": str(e)}

        return {"success": False, "error": "Overlay window not initialized"}



    def set_mode(self, mode: str, persist: bool = True) -> dict:

        """Sets the HUD overlay view mode (dot, mini, normal, max, media) and updates the active overlay window."""

        mode = mode.lower() if mode else "normal"

        if mode not in ("dot", "mini", "normal", "max", "media"):

            mode = "normal"

        prev_mode = getattr(self, "_current_hud_mode", "normal")
        if mode == "media" and prev_mode != "media" and prev_mode in ("dot", "mini", "normal", "max"):
            self._pre_media_hud_mode = prev_mode

        if mode == "media":
            in_app_media = self._get_in_app_media_service() if hasattr(self, "_get_in_app_media_service") else None
            if in_app_media is not None and not in_app_media.has_media_session():
                try:
                    in_app_media._hub_view = True
                    in_app_media._media_submode = "full"
                except Exception:
                    pass

        self._current_hud_mode = mode

        if persist and mode != "media":
            with self._config_lock:

                self._config.setdefault("ui", {})["hud_mode"] = mode

                self._config["hud_mode"] = mode

                sync_config_schema(self._config)

                save_config_atomic(self._config, self._config_path)

        overlay_win = getattr(self, "_overlay_window", None)
        is_vis = bool(getattr(self, "_overlay_visible", False))

        if mode == "dot":
            self._safe_hide_overlay_window()
            if self._hud_bridge:
                try:
                    if is_vis:
                        self._hud_bridge.set_mode("dot")
                    elif hasattr(self._hud_bridge, "hide_dot"):
                        self._hud_bridge.hide_dot()
                except Exception as ex:
                    logger.warning(f"[HUD BRIDGE DOT ERROR] {ex}")
            self.on_hud_mode_changed("dot")
            self._on_engine_event("hud_mode_changed", {"mode": "dot"})
            return {"success": True, "mode": "dot"}

        if self._hud_bridge and hasattr(self._hud_bridge, "hide_dot"):
            try:
                self._hud_bridge.hide_dot()
            except Exception:
                pass

        if is_vis and overlay_win:
            from core.display_power import should_suppress_desktop_wake

            if should_suppress_desktop_wake(require_companion_turn=False):
                self._deferred_overlay_show = True
            else:
                if self._hud_bridge and hasattr(self._hud_bridge, "prepare_overlay_bounds_before_show"):
                    try:
                        self._hud_bridge.prepare_overlay_bounds_before_show(mode)
                    except Exception:
                        pass
                try:
                    from ui.hud_window import show_overlay_no_activate

                    show_overlay_no_activate(overlay_win, mode)
                except Exception:
                    pass

        # Delegate resize/positioning to hud_bridge if registered, or direct to overlay_window
        if self._hud_bridge:

            try:

                self._hud_bridge.set_mode(mode)

            except Exception as ex:

                logger.warning(f"[HUD BRIDGE RESIZE ERROR] {ex}")

        elif overlay_win:

            try:

                if mode == "mini":

                    overlay_win.resize(210, 56)

                elif mode == "normal":

                    overlay_win.resize(440, 180)

                elif mode == "max":

                    overlay_win.resize(560, 480)

                from ui.hud_window import apply_hud_window_opacity, apply_hud_window_shape

                apply_hud_window_shape(overlay_win, mode)
                apply_hud_window_opacity(overlay_win, (self.get_raw_config().get("ui", {}) or {}).get("hud_opacity", 1.0))

            except Exception as ex:

                logger.warning(f"[OVERLAY RESIZE ERROR] {ex}")

        self.on_hud_mode_changed(mode)

        self._on_engine_event("hud_mode_changed", {"mode": mode})

        return {"success": True, "mode": mode}



    def cycle_hud_mode(self) -> str:
        """
        Cycles through HUD modes:
          - No linked services & no active media: dot -> mini -> normal -> max -> dot
          - 1+ linked services OR media active (or already in media mode): dot -> mini -> normal -> max -> media -> dot
            (opens the Media Hub Launcher if nothing is actively loaded/playing)
        """
        cur = getattr(self, "_current_hud_mode", "normal")
        in_app = self._get_in_app_media_service()
        has_session = bool(in_app is not None and in_app.has_media_session())
        has_linked = bool(in_app is not None and hasattr(in_app, "has_linked_services") and in_app.has_linked_services())
        media_available = bool(cur == "media" or has_session or has_linked)
        order = ["dot", "mini", "normal", "max", "media"] if media_available else ["dot", "mini", "normal", "max"]

        try:
            next_idx = (order.index(cur) + 1) % len(order)
            next_mode = order[next_idx]
        except ValueError:
            next_mode = "normal"

        if next_mode == "media" and not has_session and in_app is not None:
            try:
                in_app._hub_view = True
                in_app._media_submode = "full"
            except Exception:
                pass

        self._overlay_visible = True
        self.set_mode(next_mode, persist=(next_mode != "media"))
        return next_mode



    def on_hud_mode_changed(self, mode: str):

        """Notifies JavaScript in the floating overlay window of mode change."""

        clean_mode = str(mode or "normal").lower().strip()

        if clean_mode not in ("dot", "mini", "normal", "max", "media"):

            clean_mode = "normal"

        self._current_hud_mode = clean_mode

        if clean_mode == "dot":
            return

        if self._is_window_ready(getattr(self, "_overlay_window", None)):

            with self._js_lock:

                try:

                    js_code = f"if (window.solenethOverlay && window.solenethOverlay.setMode) {{ window.solenethOverlay.setMode('{clean_mode}'); }}"

                    self._overlay_window.evaluate_js(js_code)
                    if clean_mode == "media":
                        in_app = self._get_in_app_media_service()
                        sub = in_app.get_media_submode() if in_app is not None else "pip"
                        self._overlay_window.evaluate_js(
                            f"if (window.solenethOverlay && window.solenethOverlay.setMediaSubmode) {{ window.solenethOverlay.setMediaSubmode('{sub}'); }}"
                        )

                except Exception:

                    pass



    def get_hud_mode(self) -> dict:

        """Returns the current HUD mode."""

        return {"success": True, "mode": getattr(self, "_current_hud_mode", "normal")}



    def toggle_mic_mute(self) -> dict:

        """Toggles microphone mute state by switching between Hands-Free (always_on) and Push-to-Talk (ptt)."""

        try:

            if self._engine and self._engine.audio:

                new_mode = "ptt" if self._engine.audio.mode == "always_on" else "always_on"

                if new_mode != "ptt" and (
                    getattr(self._engine, "_ptt_active", False)
                    or getattr(self._engine.audio, "ptt_active", False)
                ):
                    self._engine.set_ptt(False)

                self._engine.audio.set_mode(new_mode)
                self._config["mode"] = new_mode
                self._config.setdefault("audio", {})["mode"] = new_mode

                if hasattr(self._engine, "hotkey_manager") and self._engine.hotkey_manager:
                    self._engine.hotkey_manager.update_config(
                        self._config.get("audio", {}),
                        self._config.get("ui", {}),
                    )

                muted = (new_mode == "ptt")
                ag_name = self._config.get("api", {}).get("agent_name", "Soleneth").strip() or "Soleneth"
                if muted:
                    self._on_engine_event("status", {
                        "state": "standby",
                        "message": f"{ag_name} is ready (Push-to-Talk)."
                    })
                else:
                    wake_en = bool(self._engine.audio.config.get("wake_word_enabled", self._engine.audio.wake_word_enabled))
                    wd = getattr(self._engine.audio, "wake_detector", None)
                    if wake_en and wd and getattr(wd.state, "value", "") == "IDLE_LISTENING":
                        self._on_engine_event("status", {
                            "state": "standby",
                            "message": f"Standby — Say '{wd.wake_phrase}' to wake {ag_name}."
                        })
                    else:
                        self._on_engine_event("status", {
                            "state": "listening",
                            "message": f"{ag_name} is listening..."
                        })
                        if self._engine.is_running and not self._engine.is_on_demand_mode():
                            self._engine.request_live_session_connect(reason="Mic unmuted (Always-On)")

                self._on_engine_event("mic_muted", {"muted": muted})

                return {"success": True, "muted": muted}

            return {"success": False, "error": "Audio pipeline not active"}

        except Exception as e:

            return {"success": False, "error": str(e)}



    # =========================================================================

    # Diagnostic Logs & Latency Telemetry

    # =========================================================================



    def _on_log_record(self, log_entry: dict):

        """Pushes real-time log records to pywebview."""

        if log_entry.get("level") == "DEBUG":

            return

        self._on_engine_event("log_event", log_entry)



    def get_recent_logs(self) -> list:

        """Returns buffered recent log entries for the UI log console."""

        return get_recent_logs()



    def clear_log_console(self) -> dict:

        """Clears buffered in-memory logs."""

        clear_memory_logs()

        return {"success": True}



    def open_logs_folder(self) -> dict:

        """Opens the logs directory in Windows Explorer."""

        ok = open_logs_folder()

        return {"success": ok}



    def export_log_files_dialog(self) -> dict:

        """Prompts the user for a .zip destination and exports logs plus redacted diagnostics."""

        try:

            import webview

            win = getattr(self, "_window", None)

            if not win:

                return {"success": False, "error": "Main window not available for file picker."}

            default_name = f"Soleneth_Logs_{time.strftime('%Y%m%d_%H%M%S')}.zip"

            dest = win.create_file_dialog(

                webview.SAVE_DIALOG,

                save_filename=default_name,

                file_types=("Soleneth Diagnostic Archive (*.zip)", "All files (*.*)"),

            )

            if not dest:

                return {"success": False, "cancelled": True}

            out_path = dest[0] if isinstance(dest, (list, tuple)) else str(dest)

            out_path = str(out_path or "").strip()

            if not out_path:

                return {"success": False, "cancelled": True}

            if not out_path.lower().endswith(".zip"):

                out_path += ".zip"

            res = export_diagnostic_logs_zip(

                out_path,

                bridge=self,

                hud_bridge=getattr(self, "_hud_bridge", None),

            )

            if res.get("success"):

                logger.info(

                    "[LOG EXPORT] Exported diagnostic zip to %s (%s bytes, files=%s)",

                    res.get("exported_path"),

                    res.get("size_bytes"),

                    res.get("files_included"),

                )

            return res

        except Exception as e:

            logger.error("[LOG EXPORT] Failed to export diagnostic zip: %s", e)

            return {"success": False, "error": f"Export failed: {e}"}



    # =========================================================================

    # Dynamic User Knowledge & Notification Preferences (Concept #3)

    # =========================================================================



    def get_user_preferences(self) -> dict:

        """Retrieves notification preferences from user memory."""

        try:

            prefs = self._engine.user_memory.get_preferences()

            return {"success": True, "preferences": prefs}

        except Exception as e:

            logger.error(f"[BRIDGE ERROR] get_user_preferences: {e}")

            return {"success": False, "error": str(e), "preferences": {}}



    def update_user_preference(self, category: str, enabled: bool, lead_time_days: Optional[int] = None) -> dict:

        """Updates notification preference category toggle and lead time."""

        try:

            self._engine.user_memory.update_preference(category, enabled, lead_time_days)

            return {"success": True}

        except Exception as e:

            logger.error(f"[BRIDGE ERROR] update_user_preference: {e}")

            return {"success": False, "error": str(e)}



    def get_user_facts(self, category: Optional[str] = None) -> dict:

        """Retrieves stored user facts optionally filtered by category."""

        try:

            facts = self._engine.user_memory.get_facts(category=category if category else None)

            return {"success": True, "facts": facts}

        except Exception as e:

            logger.error(f"[BRIDGE ERROR] get_user_facts: {e}")

            return {"success": False, "error": str(e), "facts": []}



    def add_user_fact(self, category: str, key: str, value: str, data_type: str = "string") -> dict:

        """Adds or updates a user fact in the profile database."""

        try:

            res = self._engine.user_memory.remember_fact(category, key, value, data_type)

            return {"success": True, "fact": res}

        except Exception as e:

            logger.error(f"[BRIDGE ERROR] add_user_fact: {e}")

            return {"success": False, "error": str(e)}



    def delete_user_fact(self, fact_id: int) -> dict:

        """Deletes a fact from the user profile database by ID."""

        try:

            deleted = self._engine.user_memory.delete_fact_by_id(fact_id)

            return {"success": True, "deleted": deleted}

        except Exception as e:

            logger.error(f"[BRIDGE ERROR] delete_user_fact: {e}")

            return {"success": False, "error": str(e)}



    def get_user_name(self) -> dict:

        """Retrieves the user's preferred name from memory and config."""

        try:

            name = self._engine.user_memory.get_user_name(default="")

            if not name:

                name = self._config.get("user", {}).get("name", "")

            return {"success": True, "name": name}

        except Exception as e:

            logger.error(f"[BRIDGE ERROR] get_user_name: {e}")

            return {"success": False, "error": str(e), "name": ""}



    def set_user_name(self, name: str) -> dict:

        """Sets the user's preferred name(s) / callsign(s) in memory and configuration."""

        try:

            raw = str(name).strip()

            parts = [p.strip() for p in raw.split(";") if p.strip()]

            clean = "; ".join(parts) if parts else raw

            self._engine.user_memory.set_user_name(clean)

            with self._config_lock:

                self._config.setdefault("user", {})["name"] = clean

                save_config_atomic(self._config, self._config_path)

            if hasattr(self._engine, "update_user_identity_directive"):

                self._engine.update_user_identity_directive()

            if hasattr(self._engine, "invalidate_live_session"):

                self._engine.invalidate_live_session(reason="User Callsign Updated")

            self._on_engine_event("config_updated", self._config)

            return {"success": True, "name": clean}

        except Exception as e:

            logger.error(f"[BRIDGE ERROR] set_user_name: {e}")

            return {"success": False, "error": str(e)}



    def get_callsign_frequency(self) -> dict:

        """Retrieves the user's preferred callsign frequency ('never', 'seldom', 'often', 'always')."""

        try:

            freq = self._engine.user_memory.get_callsign_frequency(default="")

            if not freq:

                with self._config_lock:

                    freq = self._config.get("user", {}).get("callsign_frequency", "often")

            freq = str(freq).strip().lower()

            if freq not in ("never", "seldom", "often", "always"):

                freq = "often"

            levels = {"never": 0, "seldom": 1, "often": 2, "always": 3}

            return {"success": True, "frequency": freq, "level": levels.get(freq, 2)}

        except Exception as e:

            logger.error(f"[BRIDGE ERROR] get_callsign_frequency: {e}")

            return {"success": False, "error": str(e), "frequency": "often", "level": 2}



    def set_callsign_frequency(self, frequency: str) -> dict:

        """Sets the user's preferred callsign frequency and updates the engine prompt directive."""

        try:

            clean = str(frequency).strip().lower()

            if clean not in ("never", "seldom", "often", "always"):

                clean = "often"

            self._engine.user_memory.set_callsign_frequency(clean)

            with self._config_lock:

                self._config.setdefault("user", {})["callsign_frequency"] = clean

                save_config_atomic(self._config, self._config_path)

            if hasattr(self._engine, "update_user_identity_directive"):

                self._engine.update_user_identity_directive()

            if hasattr(self._engine, "invalidate_live_session"):

                self._engine.invalidate_live_session(reason="User Callsign Updated")

            self._on_engine_event("config_updated", self._config)

            levels = {"never": 0, "seldom": 1, "often": 2, "always": 3}

            return {"success": True, "frequency": clean, "level": levels.get(clean, 2)}



        except Exception as e:

            logger.error(f"[BRIDGE ERROR] set_callsign_frequency: {e}")

            return {"success": False, "error": str(e)}



    def get_dictionary_terms(self) -> dict:

        """Retrieves all custom dictionary / lexicon terms."""

        try:

            terms = self._engine.user_memory.get_all_dictionary_terms()

            return {"success": True, "terms": terms}

        except Exception as e:

            logger.error(f"[BRIDGE ERROR] get_dictionary_terms: {e}")

            return {"success": False, "error": str(e), "terms": []}



    def add_dictionary_term(self, term: str, phonetic_guide: str, category: str = "name") -> dict:

        """Adds or updates a custom lexicon entry and refreshes session prompt context."""

        try:

            res = self._engine.user_memory.add_dictionary_term(term, phonetic_guide, category)

            if hasattr(self._engine, "update_lexicon_context"):

                self._engine.update_lexicon_context()

            return {"success": True, "result": res}

        except Exception as e:

            logger.error(f"[BRIDGE ERROR] add_dictionary_term: {e}")

            return {"success": False, "error": str(e)}



    def remove_dictionary_term(self, term: str) -> dict:

        """Removes a custom lexicon entry and refreshes session prompt context."""

        try:

            res = self._engine.user_memory.remove_dictionary_term(term)

            if hasattr(self._engine, "update_lexicon_context"):

                self._engine.update_lexicon_context()

            return {"success": True, "result": res}

        except Exception as e:

            logger.error(f"[BRIDGE ERROR] remove_dictionary_term: {e}")

            return {"success": False, "error": str(e)}



    def get_stored_sessions(self, query: Optional[str] = None) -> dict:

        """

        Lists stored conversation sessions with manifest card metadata.

        Optionally filters by query keyword.

        """

        try:

            from core.manifest_indexer import list_stored_sessions

            sessions = list_stored_sessions()

            if query and query.strip():

                q = query.strip().lower()

                sessions = [

                    s for s in sessions

                    if q in s.get("session_id", "").lower()

                    or q in s.get("preview", "").lower()

                    or any(q in str(t).lower() for t in s.get("topics", []))

                    or any(q in str(a).lower() for a in s.get("actions", []))

                    or any(q in str(e).lower() for e in s.get("entities", []))

                ]

            return {"success": True, "sessions": sessions, "total": len(sessions)}

        except Exception as e:

            logger.error(f"[BRIDGE ERROR] get_stored_sessions: {e}")

            return {"success": False, "error": str(e), "sessions": []}



    def get_session_transcript(self, session_id: str) -> dict:

        """

        Retrieves full turn transcript and manifest card for a given session.

        """

        try:

            from core.manifest_indexer import get_session_details

            res = get_session_details(session_id)

            if res.get("status") == "success":

                return {"success": True, "session": res}

            else:

                return {"success": False, "error": res.get("message", "Failed to retrieve session")}

        except Exception as e:

            logger.error(f"[BRIDGE ERROR] get_session_transcript: {e}")

            return {"success": False, "error": str(e)}



    def delete_stored_session(self, session_id: str) -> dict:

        """

        Deletes a specific session transcript file and its SQLite index entry.

        """

        try:

            from core.manifest_indexer import delete_session_and_transcript

            res = delete_session_and_transcript(session_id)

            if res.get("status") == "success":

                return {"success": True, "result": res}

            else:

                return {"success": False, "error": res.get("message", "Session not found")}

        except Exception as e:

            logger.error(f"[BRIDGE ERROR] delete_stored_session: {e}")

            return {"success": False, "error": str(e)}



    def clear_all_stored_sessions(self) -> dict:

        """

        Deletes all stored session transcripts and clears the manifest index.

        """

        try:

            from core.manifest_indexer import delete_all_stored_sessions

            res = delete_all_stored_sessions()

            return {"success": True, "result": res}

        except Exception as e:

            logger.error(f"[BRIDGE ERROR] clear_all_stored_sessions: {e}")

            return {"success": False, "error": str(e)}

    # --- DOSSIER VIEWER BRIDGES ---

    def get_dossiers(self, query: Optional[str] = None) -> dict:
        """Lists saved Markdown dossiers in data/dossiers/."""
        try:
            from tools.dossier_exporter import list_dossiers
            dossiers = list_dossiers(query=query)
            return {"success": True, "dossiers": dossiers, "total": len(dossiers)}
        except Exception as e:
            logger.error(f"[BRIDGE ERROR] get_dossiers: {e}")
            return {"success": False, "error": str(e), "dossiers": []}

    def get_dossier_content(self, filename: str) -> dict:
        """Retrieves metadata, raw Markdown, and Word/Docs-styled HTML for a dossier."""
        try:
            from tools.dossier_exporter import get_dossier_details
            res = get_dossier_details(filename)
            if res.get("status") == "success":
                return {"success": True, "dossier": res["dossier"]}
            return {"success": False, "error": res.get("message", "Dossier not found.")}
        except Exception as e:
            logger.error(f"[BRIDGE ERROR] get_dossier_content: {e}")
            return {"success": False, "error": str(e)}

    def delete_dossier(self, filename: str) -> dict:
        """Deletes a saved dossier file from data/dossiers/."""
        try:
            from tools.dossier_exporter import delete_dossier_file
            res = delete_dossier_file(filename)
            if res.get("status") == "success":
                return {"success": True, "result": res}
            return {"success": False, "error": res.get("message", "Dossier not found.")}
        except Exception as e:
            logger.error(f"[BRIDGE ERROR] delete_dossier: {e}")
            return {"success": False, "error": str(e)}

    def copy_dossier_rich_html(self, filename: str) -> dict:
        """Copies a dossier as rich CF_HTML + plain text for pasting into Word or Google Docs."""
        try:
            from tools.dossier_exporter import get_dossier_details
            from tools.clipboard import copy_markdown_as_rich_html, set_clipboard_text
            res = get_dossier_details(filename)
            if res.get("status") != "success":
                return {"success": False, "error": res.get("message", "Dossier not found.")}
            md = res["dossier"].get("content_markdown", "")
            ok = copy_markdown_as_rich_html(md)
            if not ok:
                ok = set_clipboard_text(md)
            return {"success": bool(ok)}
        except Exception as e:
            logger.error(f"[BRIDGE ERROR] copy_dossier_rich_html: {e}")
            return {"success": False, "error": str(e)}

    def open_dossier_file(self, filename: str) -> dict:
        """Opens a dossier file in the OS default viewer."""
        try:
            from tools.dossier_exporter import _safe_dossier_path
            fpath = _safe_dossier_path(filename)
            if not fpath or not os.path.isfile(fpath):
                return {"success": False, "error": "Dossier file not found."}
            os.startfile(fpath)
            return {"success": True}
        except Exception as e:
            logger.error(f"[BRIDGE ERROR] open_dossier_file: {e}")
            return {"success": False, "error": str(e)}

    def save_dossier_theme(self, theme: str) -> dict:
        """Persists the user's preferred Dossier Viewer reading theme ('dark' or 'paper')."""
        try:
            clean_theme = "dark" if str(theme).strip().lower() == "dark" else "paper"
            with self._config_lock:
                ui_cfg = self._config.setdefault("ui", {})
                if ui_cfg.get("dossier_theme") == clean_theme:
                    return {"success": True, "theme": clean_theme}
                ui_cfg["dossier_theme"] = clean_theme
                save_config_atomic(self._config, self._config_path)
            return {"success": True, "theme": clean_theme}
        except Exception as e:
            logger.warning(f"[DOSSIER THEME SAVE ERROR] {e}")
            return {"success": False, "error": str(e)}

    # --- UNIFIED DOCUMENTS HUB BRIDGES (Dossiers / DOCX / PPTX / XLSX) ---

    def get_documents(self, category: str = "dossiers", query: Optional[str] = None) -> dict:
        """Lists saved documents in data/dossiers/, data/docx/, data/pptx/, or data/xlsx/."""
        try:
            from core.document_viewer import list_documents, normalize_category
            cat = normalize_category(category)
            docs = list_documents(category=cat, query=query)
            return {"success": True, "category": cat, "documents": docs, "total": len(docs)}
        except Exception as e:
            logger.error(f"[BRIDGE ERROR] get_documents({category}): {e}")
            return {"success": False, "category": category, "error": str(e), "documents": []}

    def get_document_content(self, category: str, filename: str) -> dict:
        """Retrieves metadata, plain text, and print-ready rendered HTML for any document type."""
        try:
            from core.document_viewer import get_document_details, normalize_category, set_active_viewer_document
            cat = normalize_category(category)
            res = get_document_details(cat, filename)
            if res.get("status") == "success":
                doc = res["document"]
                set_active_viewer_document(
                    category=cat,
                    filename=doc.get("filename") or filename,
                    file_path=doc.get("file_path") or "",
                    title=doc.get("title") or "",
                )
                return {"success": True, "category": cat, "document": doc}
            return {"success": False, "error": res.get("message", "Document not found.")}
        except Exception as e:
            logger.error(f"[BRIDGE ERROR] get_document_content({category}, {filename}): {e}")
            return {"success": False, "error": str(e)}

    def clear_active_viewer_document(self) -> dict:
        """Clears the active viewer document pointer when the user closes or leaves the document preview."""
        try:
            from core.document_viewer import clear_active_viewer_document as _clear_active
            _clear_active()
            return {"success": True}
        except Exception as e:
            return {"success": False, "error": str(e)}

    def get_game_setup_helper(self, game_id: str = "") -> dict:
        """Returns the declarative Setup Helper spec, keybind checks, and machine-local status for `game_id`."""
        try:
            from core.game_modules import get_module_for_game
            from core.game_setup_helper import build_game_setup_state

            gid = (game_id or "").strip() or (self.game_mgr.data.get("active_profile") or "")
            if not gid:
                return {"success": False, "error": "No game selected."}
            profiles = (self.game_mgr.data or {}).get("profiles", {}) if self.game_mgr is not None else {}
            profile = profiles.get(gid) if isinstance(profiles, dict) else None
            if not isinstance(profile, dict):
                return {"success": False, "error": f"Game profile '{gid}' not found."}
            module_data = get_module_for_game(gid, profile=profile)
            ext = self._get_active_extension_for_game(gid)
            with self._config_lock:
                cfg_snap = dict(self._config)
            state = build_game_setup_state(gid, self.game_mgr, module_data, cfg_snap, extension=ext)
            state["local_stt_status"] = self.get_local_game_stt_status()
            return {"success": True, **state}
        except Exception as e:
            return {"success": False, "error": str(e)}

    def check_game_setup_keybinds(self, game_id: str = "") -> dict:
        """Re-scans live keybind files and re-evaluates `keybind_check` rules for `game_id`."""
        try:
            from core.game_modules import get_module_for_game
            from core.game_setup_helper import build_default_setup_helper, evaluate_keybind_checks, sanitize_setup_helper

            gid = (game_id or "").strip() or (self.game_mgr.data.get("active_profile") or "")
            if not gid:
                return {"success": False, "error": "No game selected.", "keybind_checks": {}}
            profiles = (self.game_mgr.data or {}).get("profiles", {}) if self.game_mgr is not None else {}
            profile = profiles.get(gid) if isinstance(profiles, dict) else {}
            if not isinstance(profile, dict):
                return {"success": False, "error": f"Game profile '{gid}' not found.", "keybind_checks": {}}
            module_data = get_module_for_game(gid, profile=profile) or {}
            helper_spec = sanitize_setup_helper(module_data.get("setup_helper")) if module_data.get("setup_helper") else None
            if helper_spec is None:
                helper_spec = build_default_setup_helper(module_data, profile)
            check_widgets = [
                w
                for step in (helper_spec.get("steps") or [])
                for w in (step.get("widgets") or [])
                if isinstance(w, dict) and w.get("type") == "keybind_check"
            ]
            checks = evaluate_keybind_checks(profile, module_data, check_widgets)
            return {"success": True, "game_id": gid, "keybind_checks": checks}
        except Exception as e:
            return {"success": False, "error": str(e), "keybind_checks": {}}

    def set_game_setup_completed(self, game_id: str, completed: bool = True) -> dict:
        """Persists machine-local per-game setup completion status in config.json."""
        try:
            gid = (game_id or "").strip()
            if not gid:
                return {"success": False, "error": "No game specified."}
            with self._config_lock:
                cur_map = self._config.get("game_setup_completed")
                updated_map = dict(cur_map) if isinstance(cur_map, dict) else {}
                updated_map[gid] = bool(completed)
                self._config["game_setup_completed"] = updated_map
                save_config_atomic(self._config, self._config_path)
            return {
                "success": True,
                "game_id": gid,
                "completed": bool(completed),
                "game_setup_completed": dict(updated_map),
            }
        except Exception as e:
            return {"success": False, "error": str(e)}

    def get_local_game_stt_status(self) -> dict:
        """Returns install and download progress status for the optional local CPU Game Mode STT engine."""
        try:
            from core.local_stt import get_local_stt_download_status
            return {"success": True, **get_local_stt_download_status()}
        except Exception as e:
            return {"success": False, "installed": False, "downloading": False, "stage": "error", "error": str(e)}

    def download_local_game_stt(self) -> dict:
        """Starts background download of NVIDIA Parakeet TDT 0.6B v2 (int8) into persistent AppData."""
        try:
            from core.local_stt import start_local_stt_download
            return start_local_stt_download()
        except Exception as e:
            return {"success": False, "installed": False, "downloading": False, "stage": "error", "error": str(e)}

    def get_game_memories(self, game_id: str) -> dict:
        """Returns persisted per-game cross-session memories and toggle state for `game_id`."""
        try:
            mems = self.game_mgr.get_game_memories(game_id)
            enabled = self.game_mgr.get_game_memory_enabled(game_id)
            return {"success": True, "memories": mems, "game_memory_enabled": enabled}
        except Exception as e:
            return {"success": False, "error": str(e), "memories": [], "game_memory_enabled": True}

    def set_game_memory_enabled(self, game_id: str, enabled: bool) -> dict:
        """Enables or disables per-game cross-session memory persistence & injection."""
        try:
            return self.game_mgr.set_game_memory_enabled(game_id, bool(enabled))
        except Exception as e:
            return {"success": False, "error": str(e)}

    def get_game_profile_toggles(self, game_id: str) -> dict:
        """Returns declarative per-game module toggles (e.g. Autodock Enabled) and their current states."""
        try:
            return {"success": True, "toggles": self.game_mgr.get_module_profile_toggles(game_id)}
        except Exception as e:
            return {"success": False, "error": str(e), "toggles": []}

    def set_game_profile_flag(self, game_id: str, flag_key: str, enabled: bool) -> dict:
        """Persists a declarative per-game boolean toggle on the game profile."""
        try:
            res = self.game_mgr.set_game_profile_flag(game_id, flag_key, bool(enabled))
            if isinstance(res, dict) and res.get("success"):
                try:
                    self._on_engine_event("chatter_settings_updated", {"game_id": game_id})
                except Exception:
                    pass
            return res
        except Exception as e:
            return {"success": False, "error": str(e)}

    def set_game_economy_mode(self, game_id: str, enabled: bool) -> dict:
        """Enables or disables per-game Economy Mode (cached Modular Flash PTT vs Live WebSocket)."""
        try:
            res = self.game_mgr.set_economy_mode(game_id, bool(enabled))
            if res.get("success") and getattr(self, "engine", None) and hasattr(self.engine, "request_pipeline_sync"):
                self.engine.request_pipeline_sync(reason=f"Economy Mode {'ON' if enabled else 'OFF'}")
            return res
        except Exception as e:
            return {"success": False, "error": str(e)}

    def _get_preferred_language_info(self) -> tuple:
        pref_lang = "en-US"
        try:
            cfg = self.engine.config_getter() if (getattr(self, "engine", None) and callable(self.engine.config_getter)) else self.get_config()
            if isinstance(cfg, dict):
                pref_lang = str((cfg.get("audio") or {}).get("preferred_language") or "en-US").strip()
        except Exception:
            pass
        non_english = bool(pref_lang and not pref_lang.lower().startswith("en"))
        return pref_lang, non_english

    def set_game_local_stt(self, game_id: str, enabled: bool) -> dict:
        """Enables or disables per-game Local Fast-Path STT (Parakeet CPU) and warms Cloud Live STT if needed."""
        try:
            res = self.game_mgr.set_local_stt_enabled(game_id, bool(enabled))
            pref_lang, non_english = self._get_preferred_language_info()
            if res.get("success") and getattr(self, "engine", None):
                eng = self.engine
                if (
                    not enabled
                    and getattr(eng, "is_running", False)
                    and hasattr(eng, "is_game_economy_mode_active")
                    and eng.is_game_economy_mode_active()
                ):
                    live_stt = getattr(eng, "_live_stt_client", None)
                    if live_stt is None and hasattr(eng, "request_pipeline_sync"):
                        eng.request_pipeline_sync(reason="Local STT toggled OFF")
                    elif live_stt is not None and getattr(eng, "_loop", None) and eng._loop.is_running():
                        import asyncio
                        asyncio.run_coroutine_threadsafe(live_stt.ensure_connected(), eng._loop)
            res["non_english_bypass"] = non_english
            res["preferred_language"] = pref_lang
            return res
        except Exception as e:
            return {"success": False, "error": str(e)}

    # --- Per-Game Multi-Voice Character Roster & TTS Preview Endpoints ---

    def get_game_character_roster(self, game_id: str) -> dict:
        """Returns the Character Roster list, enabled state, and crew banter flag for `game_id`."""
        try:
            gid = (game_id or "").strip() or (self.game_mgr.data.get("active_profile") or "")
            if not gid:
                return {"success": False, "error": "No game selected.", "enabled": False, "crew_banter_enabled": False, "roster": []}
            return {
                "success": True,
                "game_id": gid,
                "enabled": self.game_mgr.is_character_roster_enabled(gid),
                "crew_banter_enabled": self.game_mgr.get_crew_banter_flag(gid),
                "economy_mode": self.game_mgr.get_economy_mode(gid),
                "roster": self.game_mgr.get_character_roster(gid),
            }
        except Exception as e:
            return {"success": False, "error": str(e), "enabled": False, "crew_banter_enabled": False, "roster": []}

    def save_game_character_roster_member(self, game_id: str, member: dict) -> dict:
        """Creates or updates a Character Roster entry for `game_id`."""
        try:
            res = self.game_mgr.save_character_roster_member(game_id, member)
            if res.get("success") and getattr(self, "engine", None) and getattr(self.engine, "is_running", False):
                if self.game_mgr.is_character_roster_enabled(game_id):
                    switched = (
                        self.engine.request_pipeline_sync(reason="Character Roster updated")
                        if hasattr(self.engine, "request_pipeline_sync")
                        else False
                    )
                    if not switched and hasattr(self.engine, "update_voice_pace_directive"):
                        self.engine.update_voice_pace_directive()
            return res
        except Exception as e:
            return {"success": False, "error": str(e)}

    def delete_game_character_roster_member(self, game_id: str, member_id: str) -> dict:
        """Deletes a Character Roster entry for `game_id`."""
        try:
            res = self.game_mgr.delete_character_roster_member(game_id, member_id)
            if res.get("success") and getattr(self, "engine", None) and hasattr(self.engine, "request_pipeline_sync"):
                if getattr(self.engine, "is_running", False) and self.game_mgr.is_character_roster_enabled(game_id):
                    self.engine.request_pipeline_sync(reason="Character Roster member deleted")
            return res
        except Exception as e:
            return {"success": False, "error": str(e)}

    def set_game_character_roster_enabled(self, game_id: str, enabled: bool) -> dict:
        """Enables or disables the multi-voice Character Roster for `game_id`."""
        try:
            res = self.game_mgr.set_character_roster_enabled(game_id, bool(enabled))
            if res.get("success") and getattr(self, "engine", None) and getattr(self.engine, "is_running", False):
                switched = (
                    self.engine.request_pipeline_sync(
                        reason=f"Character Roster {'ON' if enabled else 'OFF'}"
                    )
                    if hasattr(self.engine, "request_pipeline_sync")
                    else False
                )
                if not switched and hasattr(self.engine, "update_voice_pace_directive"):
                    self.engine.update_voice_pace_directive()
            return res
        except Exception as e:
            return {"success": False, "error": str(e)}

    def set_game_crew_banter_enabled(self, game_id: str, enabled: bool) -> dict:
        """Enables or disables Crew Banter for `game_id` independently of Economy Mode."""
        try:
            res = self.game_mgr.set_crew_banter_enabled(game_id, bool(enabled))
            if res.get("success") and getattr(self, "engine", None) is not None:
                self.engine._frozen_economy_sys_inst = ""
            return res
        except Exception as e:
            return {"success": False, "error": str(e)}

    # --- Elite Dangerous Carrier Rosters & Ambient Radio Endpoints ---

    def get_game_carrier_roster(self, game_id: str, roster_kind: str) -> dict:
        """Returns Fleet Carrier or Squadron Carrier roster config for `game_id`."""
        try:
            gid = (game_id or "").strip() or (self.game_mgr.data.get("active_profile") or "")
            if not gid:
                return {"success": False, "error": "No game selected.", "enabled": False, "random_voices": False, "identifier": "", "roster": []}
            return self.game_mgr.get_carrier_roster_config(gid, roster_kind)
        except Exception as e:
            return {"success": False, "error": str(e), "enabled": False, "random_voices": False, "identifier": "", "roster": []}

    def set_game_carrier_roster_settings(
        self,
        game_id: str,
        roster_kind: str,
        enabled: Optional[bool] = None,
        random_voices: Optional[bool] = None,
        identifier: Optional[str] = None,
    ) -> dict:
        """Updates enable/random_voices/identifier on Fleet or Squadron Carrier roster."""
        try:
            return self.game_mgr.set_carrier_roster_settings(
                game_id,
                roster_kind,
                enabled=enabled,
                random_voices=random_voices,
                identifier=identifier,
            )
        except Exception as e:
            return {"success": False, "error": str(e)}

    def save_game_carrier_roster_member(self, game_id: str, roster_kind: str, member: dict) -> dict:
        """Creates or updates a member in the Fleet or Squadron Carrier roster."""
        try:
            return self.game_mgr.save_carrier_roster_member(game_id, roster_kind, member)
        except Exception as e:
            return {"success": False, "error": str(e)}

    def delete_game_carrier_roster_member(self, game_id: str, roster_kind: str, member_id: str) -> dict:
        """Deletes a member from the Fleet or Squadron Carrier roster."""
        try:
            return self.game_mgr.delete_carrier_roster_member(game_id, roster_kind, member_id)
        except Exception as e:
            return {"success": False, "error": str(e)}

    def randomize_game_carrier_roster_voices(self, game_id: str, roster_kind: str) -> dict:
        """Randomly assigns unique voices from the TTS catalog across a Fleet or Squadron Carrier roster."""
        try:
            return self.game_mgr.randomize_carrier_roster_voices(game_id, roster_kind)
        except Exception as e:
            return {"success": False, "error": str(e)}

    def reset_game_carrier_roster_defaults(self, game_id: str, roster_kind: str) -> dict:
        """Restores the default starter crew for a Fleet or Squadron Carrier roster."""
        try:
            return self.game_mgr.reset_carrier_roster_defaults(game_id, roster_kind)
        except Exception as e:
            return {"success": False, "error": str(e)}

    def detect_game_carrier_identifier(self, game_id: str, roster_kind: str) -> dict:
        """Scans Elite Dangerous journal logs (CarrierStats) to auto-populate the carrier identifier."""
        try:
            return self.game_mgr.detect_carrier_from_journals(game_id, roster_kind=roster_kind, force_overwrite=True)
        except Exception as e:
            return {"success": False, "error": str(e)}

    def get_game_ambient_radio_settings(self, game_id: str) -> dict:
        """Returns Ambient Radio Chatter settings for `game_id`."""
        try:
            gid = (game_id or "").strip() or (self.game_mgr.data.get("active_profile") or "")
            if not gid:
                return {"success": False, "frequency": "off", "station_enabled": True, "npc_enabled": True, "carrier_enabled": True, "bandpass_filter": True}
            return {"success": True, "game_id": gid, **self.game_mgr.get_ambient_radio_settings(gid)}
        except Exception as e:
            return {"success": False, "error": str(e)}

    def set_game_ambient_radio_settings(
        self,
        game_id: str,
        frequency: str = "off",
        station_enabled: Any = True,
        npc_enabled: Any = True,
        carrier_enabled: Any = True,
        bandpass_filter: Any = True,
    ) -> dict:
        """Persists per-game Ambient Radio Chatter settings."""
        try:
            return self.game_mgr.set_ambient_radio_settings(
                game_id=game_id,
                frequency=frequency,
                station_enabled=bool(station_enabled),
                npc_enabled=bool(npc_enabled),
                carrier_enabled=bool(carrier_enabled),
                bandpass_filter=bool(bandpass_filter),
            )
        except Exception as e:
            return {"success": False, "error": str(e)}

    # --- Ship Pets Settings, Sound-Pack Download & Test Playback ---

    def _resolve_ship_pet_module_info(self, game_id: str) -> tuple:
        from core.game_modules import get_module_for_game
        from core.game_additional_sounds import resolve_game_module_id

        gid = (game_id or "").strip() or (self.game_mgr.data.get("active_profile") or "")
        prof = self.game_mgr.get_profile(gid) if (gid and hasattr(self.game_mgr, "get_profile")) else None
        mod = get_module_for_game(gid, prof) if gid else None
        mod_id = resolve_game_module_id(gid, self.game_mgr)
        cfg = (mod.get("ship_pets") if isinstance(mod, dict) else None) or {}
        if not isinstance(cfg, dict):
            cfg = {}
        return mod_id, cfg

    def get_game_ship_pet_settings(self, game_id: str) -> dict:
        """Returns Ship Pet settings, available pets from module manifest, and sound-pack status."""
        try:
            gid = (game_id or "").strip() or (self.game_mgr.data.get("active_profile") or "")
            if not gid:
                return {"success": False, "supported": False, "pets": [], "enabled": False, "pet_type": "cat", "pet_name": "", "frequency": "moderate"}
            mod_id, pet_cfg = self._resolve_ship_pet_module_info(gid)
            supported = bool(pet_cfg.get("enabled") and isinstance(pet_cfg.get("pets"), list) and len(pet_cfg.get("pets")) > 0)
            pets = [dict(p) for p in (pet_cfg.get("pets") or []) if isinstance(p, dict) and p.get("id")]
            settings = self.game_mgr.get_ship_pet_settings(gid)
            pet_type = str(settings.get("pet_type") or "cat").strip().lower() or "cat"
            if pets and not any(str(p.get("id") or "").lower() == pet_type for p in pets):
                pet_type = str(pet_cfg.get("default_pet") or pets[0].get("id") or "cat").strip().lower()
                settings["pet_type"] = pet_type
            sound_pack = None
            if supported and mod_id:
                pet_entry = next((p for p in pets if str(p.get("id") or "").lower() == pet_type), {})
                pack_id = str(pet_entry.get("sound_pack_id") or f"pets/{pet_type}").strip()
                subdir = str(pet_entry.get("sound_subdir") or f"pets/{pet_type}").strip()
                sound_pack = self._get_module_manager().get_sound_pack_status(mod_id, pack_id, subdir=subdir)
            return {
                "success": True,
                "game_id": gid,
                "module_id": mod_id,
                "supported": supported,
                "pets": pets,
                "sound_pack": sound_pack,
                **settings,
            }
        except Exception as e:
            return {"success": False, "error": str(e)}

    def set_game_ship_pet_settings(
        self,
        game_id: str,
        enabled: Any = False,
        pet_type: str = "cat",
        pet_name: str = "",
        frequency: str = "moderate",
    ) -> dict:
        """Persists per-game Ship Pet settings and returns current sound-pack status."""
        try:
            gid = (game_id or "").strip() or (self.game_mgr.data.get("active_profile") or "")
            res = self.game_mgr.set_ship_pet_settings(
                game_id=gid,
                enabled=bool(enabled),
                pet_type=pet_type,
                pet_name=pet_name,
                frequency=frequency,
            )
            if not res.get("success"):
                return res
            mod_id, pet_cfg = self._resolve_ship_pet_module_info(gid)
            pets = [dict(p) for p in (pet_cfg.get("pets") or []) if isinstance(p, dict) and p.get("id")]
            eff_type = str(res.get("pet_type") or "cat").strip().lower()
            pet_entry = next((p for p in pets if str(p.get("id") or "").lower() == eff_type), {})
            pack_id = str(pet_entry.get("sound_pack_id") or f"pets/{eff_type}").strip()
            subdir = str(pet_entry.get("sound_subdir") or f"pets/{eff_type}").strip()
            sound_pack = self._get_module_manager().get_sound_pack_status(mod_id, pack_id, subdir=subdir) if mod_id else None
            return {**res, "module_id": mod_id, "sound_pack": sound_pack}
        except Exception as e:
            return {"success": False, "error": str(e)}

    def download_game_ship_pet_sounds(
        self,
        game_id: str,
        pet_type: str = "cat",
        force: Any = False,
        allow_external: Any = False,
    ) -> dict:
        """Downloads and extracts the Ship Pet sound-pack zip from Soleneth-Modules or an explicitly confirmed external GitHub repo."""
        try:
            gid = (game_id or "").strip() or (self.game_mgr.data.get("active_profile") or "")
            mod_id, pet_cfg = self._resolve_ship_pet_module_info(gid)
            if not mod_id:
                return {"success": False, "ok": False, "error": "Unable to determine module for game."}
            pets = [dict(p) for p in (pet_cfg.get("pets") or []) if isinstance(p, dict) and p.get("id")]
            clean_type = str(pet_type or "cat").strip().lower() or "cat"
            pet_entry = next((p for p in pets if str(p.get("id") or "").lower() == clean_type), {})
            pack_id = str(pet_entry.get("sound_pack_id") or f"pets/{clean_type}").strip()
            subdir = str(pet_entry.get("sound_subdir") or f"pets/{clean_type}").strip()
            res = self._get_module_manager().download_sound_pack(
                mod_id,
                pack_id,
                subdir=subdir,
                force=bool(force),
                allow_external=bool(allow_external),
            )
            eng = getattr(self, "_engine", None) or getattr(self, "engine", None)
            ge = getattr(eng, "game_engine", None) if eng is not None else None
            pet_mgr = getattr(ge, "ship_pet_manager", None) if ge is not None else None
            if pet_mgr is not None and hasattr(pet_mgr, "invalidate_clip_cache"):
                pet_mgr.invalidate_clip_cache(mod_id, clean_type)
            return {**res, "success": bool(res.get("ok"))}
        except Exception as e:
            return {"success": False, "ok": False, "error": str(e)}

    def test_game_ship_pet_sound(self, game_id: str, pet_type: str = "") -> dict:
        """Plays a random Ship Pet clip immediately for UI testing."""
        try:
            gid = (game_id or "").strip() or (self.game_mgr.data.get("active_profile") or "")
            eng = getattr(self, "_engine", None) or getattr(self, "engine", None)
            ge = getattr(eng, "game_engine", None) if eng is not None else None
            pet_mgr = getattr(ge, "ship_pet_manager", None) if ge is not None else None
            if pet_mgr is None:
                from core.game_additional_sounds import GameAdditionalSoundsManager
                pet_mgr = GameAdditionalSoundsManager(self.game_mgr, engine=eng, start_thread=False)
            return pet_mgr.play_test_sound(gid, pet_type=(pet_type or None))
        except Exception as e:
            return {"success": False, "error": str(e)}

    def _get_active_extension_for_game(self, game_id: str) -> Any:
        gid = (game_id or "").strip() or (self.game_mgr.data.get("active_profile") or "")
        if not gid:
            return None
        prof = self.game_mgr.get_profile(gid) if hasattr(self.game_mgr, "get_profile") else None
        eng = getattr(self, "_engine", None) or getattr(self, "engine", None)
        ge = getattr(eng, "game_engine", None) if eng is not None else None
        exts = getattr(ge, "active_extensions", None) if ge is not None else None
        if not isinstance(exts, dict) or not exts:
            try:
                from core.game_extensions import load_all_active_extensions
                exts = load_all_active_extensions()
            except Exception:
                exts = {}
        for ext in exts.values():
            try:
                if ext is not None and hasattr(ext, "matches_game") and ext.matches_game(gid, prof):
                    return ext
            except Exception:
                continue
        return None

    def get_game_callout_toggles(self, game_id: str = "") -> dict:
        """Returns declarative module callout toggles and persisted user states for `game_id`."""
        try:
            gid = (game_id or "").strip() or (self.game_mgr.data.get("active_profile") or "")
            if not gid:
                return {"success": True, "game_id": "", "toggles": [], "settings": {}}
            ext = self._get_active_extension_for_game(gid)
            toggles = ext.get_callout_toggles() if (ext is not None and hasattr(ext, "get_callout_toggles")) else []
            if not isinstance(toggles, list):
                toggles = []
            settings = self.game_mgr.get_module_callout_settings(gid, schema=toggles)
            return {"success": True, "game_id": gid, "toggles": toggles, "settings": settings}
        except Exception as e:
            return {"success": False, "error": str(e), "toggles": [], "settings": {}}

    def set_game_callout_toggles(self, game_id: str, settings: Optional[dict] = None) -> dict:
        """Persists module callout toggle states in private user data and notifies the active extension."""
        try:
            gid = (game_id or "").strip() or (self.game_mgr.data.get("active_profile") or "")
            if not gid:
                return {"success": False, "error": "No active game profile."}
            ext = self._get_active_extension_for_game(gid)
            toggles = ext.get_callout_toggles() if (ext is not None and hasattr(ext, "get_callout_toggles")) else []
            res = self.game_mgr.set_module_callout_settings(gid, settings=settings or {}, schema=toggles)
            if res.get("success") and ext is not None and hasattr(ext, "on_callout_settings_changed"):
                try:
                    ext.on_callout_settings_changed(gid, res.get("settings") or {})
                except Exception:
                    pass
            return res
        except Exception as e:
            return {"success": False, "error": str(e)}

    def get_game_poi_extra_section(self, game_id: str = "") -> dict:
        """Returns optional extension section descriptor to render beneath POIs & Saved Locations."""
        try:
            gid = (game_id or "").strip() or (self.game_mgr.data.get("active_profile") or "")
            if not gid:
                return {"success": True, "game_id": "", "section": None}
            ext = self._get_active_extension_for_game(gid)
            spec = ext.get_poi_extra_section(gid) if (ext is not None and hasattr(ext, "get_poi_extra_section")) else None
            return {"success": True, "game_id": gid, "section": spec}
        except Exception as e:
            return {"success": False, "error": str(e), "section": None}

    def dispatch_game_extension_action(self, game_id: str, action: str, payload: Optional[dict] = None) -> dict:
        """Dispatches a game-agnostic bridge action to the active game extension."""
        try:
            gid = (game_id or "").strip() or (self.game_mgr.data.get("active_profile") or "")
            ext = self._get_active_extension_for_game(gid)
            if ext is None or not hasattr(ext, "handle_bridge_action"):
                return {"success": False, "error": "No active extension found for this game."}
            eng = getattr(self, "_engine", None) or getattr(self, "engine", None)
            res = ext.handle_bridge_action(
                str(action or "").strip(),
                dict(payload or {}),
                game_manager=self.game_mgr,
                engine=eng,
            )
            if res is None:
                return {"success": False, "error": f"Unsupported extension action '{action}'."}
            if isinstance(res, dict) and res.get("broadcast_event"):
                ev_name = str(res.get("broadcast_event") or "").strip()
                ev_payload = res.get("broadcast_payload")
                if ev_payload is None and isinstance(res.get("plotter"), dict):
                    ev_payload = res["plotter"]
                if ev_name and isinstance(ev_payload, dict):
                    try:
                        self._on_engine_event(ev_name, ev_payload)
                    except Exception:
                        pass
            return res
        except Exception as e:
            return {"success": False, "error": str(e)}

    def get_tts_voices_and_accents(self) -> dict:
        """Returns all available GEMINI_VOICES and preset ACCENT_DIRECTIVES keys."""
        try:
            return {
                "success": True,
                "voices": list(GEMINI_VOICES),
                "accents": list(ACCENT_DIRECTIVES.keys()),
            }
        except Exception as e:
            return {"success": False, "error": str(e), "voices": [], "accents": []}

    def preview_tts_voice(
        self,
        voice_name: str,
        accent: str = "default",
        sample_text: Optional[str] = None,
        speed: Optional[Any] = None,
        voice_pace: Optional[str] = None,
    ) -> dict:
        """Plays a short inline TTS voice, accent, & server-side pace preview without blocking the UI thread."""
        try:
            eng = getattr(self, "engine", None) or getattr(self, "_engine", None)
            if eng is None:
                return {"success": False, "error": "Audio engine unavailable."}
            v_name = str(voice_name or "Achernar").strip() or "Achernar"
            v_accent = str(accent or "default").strip() or "default"
            text = str(sample_text or "").strip() or None
            raw_pace = voice_pace if voice_pace is not None else speed
            v_pace = normalize_voice_pace(raw_pace, "natural") if raw_pace is not None else None

            if hasattr(eng, "cancel_tts_preview"):
                eng.cancel_tts_preview()

            loop = getattr(eng, "_loop", None) or getattr(eng, "loop", None)
            if loop is not None and getattr(loop, "is_running", lambda: False)():
                import asyncio
                asyncio.run_coroutine_threadsafe(
                    eng.preview_tts_voice(v_name, accent=v_accent, sample_text=text, voice_pace=v_pace),
                    loop,
                )
            else:
                import asyncio
                import threading

                def _bg_preview():
                    try:
                        asyncio.run(eng.preview_tts_voice(v_name, accent=v_accent, sample_text=text, voice_pace=v_pace))
                    except Exception as bg_err:
                        logger.debug(f"[BRIDGE] Voice preview error: {bg_err}")

                threading.Thread(target=_bg_preview, daemon=True, name="VoicePreviewThread").start()

            return {"success": True, "voice": v_name, "accent": v_accent, "voice_pace": v_pace}
        except Exception as e:
            return {"success": False, "error": str(e)}

    def add_game_memory(self, game_id: str, fact: str, category: str = "preference") -> dict:
        """Adds a manual per-game cross-session memory fact for `game_id`."""
        try:
            return self.game_mgr.add_game_memory(game_id, fact, category=category, source="user")
        except Exception as e:
            return {"success": False, "error": str(e)}

    def delete_game_memory(self, game_id: str, memory_id: str) -> dict:
        """Deletes a single per-game memory entry by id."""
        try:
            return self.game_mgr.delete_game_memory(game_id, memory_id)
        except Exception as e:
            return {"success": False, "error": str(e)}

    def clear_game_memories(self, game_id: str) -> dict:
        """Clears all per-game memory entries for `game_id`."""
        try:
            return self.game_mgr.clear_game_memories(game_id)
        except Exception as e:
            return {"success": False, "error": str(e)}

    def toggle_game_memory_pin(self, game_id: str, memory_id: str) -> dict:
        """Toggles pinned protection on a single per-game memory entry."""
        try:
            return self.game_mgr.toggle_game_memory_pin(game_id, memory_id)
        except Exception as e:
            return {"success": False, "error": str(e)}

    def consolidate_game_memories(self, game_id: str) -> dict:
        """Runs deterministic + LLM consolidation on per-game memories for `game_id`."""
        try:
            eng = getattr(self, "engine", None) or getattr(self, "_engine", None)
            client = getattr(eng, "genai_client", None)
            cfg = getattr(self.config_mgr, "config", {}) if getattr(self, "config_mgr", None) else {}
            model = cfg.get("tier2_moderate_model") or "gemini-helium"
            return self.game_mgr.consolidate_game_memories(
                game_id,
                genai_client=client,
                model_endpoint=model,
            )
        except Exception as e:
            return {"success": False, "error": str(e)}

    def delete_document(self, category: str, filename: str) -> dict:
        """Deletes a saved document strictly inside data/<category>/."""
        try:
            from core.document_viewer import delete_document_file, get_drive_sync_entry, normalize_category
            cat = normalize_category(category)
            had_drive_entry = get_drive_sync_entry(cat, os.path.basename(str(filename or "").strip())) is not None
            res = delete_document_file(cat, filename)
            if res.get("status") == "success":
                if had_drive_entry:
                    self._sync_doc_drive_ledger_safe(force_push=True, background=True)
                return {"success": True, "category": cat, "result": res}
            return {"success": False, "error": res.get("message", "Document not found.")}
        except Exception as e:
            logger.error(f"[BRIDGE ERROR] delete_document({category}, {filename}): {e}")
            return {"success": False, "error": str(e)}

    def rename_document(self, category: str, filename: str, new_title: str) -> dict:
        """Renames a saved document and updates its display title (and H1 heading for dossiers)."""
        try:
            from core.document_viewer import get_drive_sync_entry, normalize_category, rename_document_file
            cat = normalize_category(category)
            res = rename_document_file(cat, filename, new_title)
            if res.get("status") == "success":
                new_fn = res.get("new_filename")
                if new_fn and get_drive_sync_entry(cat, new_fn) is not None:
                    self._sync_doc_drive_ledger_safe(force_push=True, background=True)
                return {
                    "success": True,
                    "category": cat,
                    "old_filename": res.get("old_filename"),
                    "new_filename": new_fn,
                    "title": res.get("title"),
                }
            return {"success": False, "error": res.get("message", "Could not rename document.")}
        except Exception as e:
            logger.error(f"[BRIDGE ERROR] rename_document({category}, {filename}): {e}")
            return {"success": False, "error": str(e)}

    def set_image_preferences(self, chat_images_enabled=None, doc_images_enabled=None) -> dict:
        """Immediately persists quick toggle pills for Chat Images and Doc/Slide Visuals and syncs UI + Live tools."""
        with self._config_lock:
            try:
                old_chat = bool(
                    self._config.get("chat_images_enabled", self._config.get("api", {}).get("chat_images_enabled", False))
                )
                api_sec = self._config.setdefault("api", {})
                if chat_images_enabled is not None:
                    ci = bool(chat_images_enabled)
                    self._config["chat_images_enabled"] = ci
                    api_sec["chat_images_enabled"] = ci
                if doc_images_enabled is not None:
                    di = bool(doc_images_enabled)
                    self._config["doc_images_enabled"] = di
                    api_sec["doc_images_enabled"] = di

                sync_config_schema(self._config)
                save_config_atomic(self._config, self._config_path)

                new_chat = bool(self._config.get("chat_images_enabled", False))
                new_doc = bool(self._config.get("doc_images_enabled", True))
                chat_changed = (old_chat != new_chat)

                engine_ref = getattr(self, "_engine", None) or getattr(self, "engine", None)
                if engine_ref and chat_changed:
                    reason_str = f"chat_images toggled -> {new_chat}"
                    if hasattr(engine_ref, "invalidate_live_session"):
                        engine_ref.invalidate_live_session(reason=reason_str)
                    elif getattr(engine_ref, "is_running", False) and hasattr(engine_ref, "request_live_session_rotation"):
                        conn_mgr = getattr(engine_ref, "conn_mgr", None)
                        if conn_mgr and str(getattr(getattr(conn_mgr, "state", None), "value", getattr(conn_mgr, "state", ""))).upper() == "CONNECTED":
                            engine_ref.request_live_session_rotation(reason=reason_str)

                self._on_engine_event("config_updated", self.get_config())
                return {
                    "success": True,
                    "chat_images_enabled": new_chat,
                    "doc_images_enabled": new_doc,
                }
            except Exception as e:
                logger.error(f"[BRIDGE ERROR] set_image_preferences: {e}")
                return {"success": False, "error": str(e)}

    def open_generated_image(self, file_path: str) -> dict:
        """Opens a generated image inside the user's data folder with the default Windows viewer."""
        try:
            raw_fp = str(file_path or "").strip()
            if not raw_fp:
                return {"success": False, "error": "No image path provided."}
            abs_fp = os.path.abspath(raw_fp)
            if not abs_fp.lower().endswith((".png", ".jpg", ".jpeg", ".webp", ".gif")):
                return {"success": False, "error": "Unsupported file type."}
            from core.paths import user_data_path
            root_dir = os.path.abspath(user_data_path())
            if os.path.commonpath([root_dir, abs_fp]) != root_dir:
                return {"success": False, "error": "Image path is outside Soleneth data directory."}
            if not os.path.isfile(abs_fp):
                return {"success": False, "error": "Image file not found on disk."}
            os.startfile(abs_fp)
            return {"success": True, "file_path": abs_fp}
        except Exception as e:
            logger.error(f"[BRIDGE ERROR] open_generated_image({file_path}): {e}")
            return {"success": False, "error": str(e)}

    def open_document_file(self, category: str, filename: str) -> dict:
        """Opens a document file in its native Windows application (Word, PowerPoint, Excel, etc.)."""
        try:
            from core.document_viewer import safe_document_path, normalize_category
            cat = normalize_category(category)
            if cat == "dossiers":
                return self.open_dossier_file(filename)
            fpath = safe_document_path(cat, filename)
            if not fpath or not os.path.isfile(fpath):
                return {"success": False, "error": "Document file not found."}
            os.startfile(fpath)
            return {"success": True}
        except Exception as e:
            logger.error(f"[BRIDGE ERROR] open_document_file({category}, {filename}): {e}")
            return {"success": False, "error": str(e)}

    def open_document_folder(self, category: str = "dossiers") -> dict:
        """Opens the local storage folder (data/dossiers, data/docx, data/pptx, or data/xlsx) in Explorer."""
        try:
            from core.document_viewer import get_category_dir
            folder = get_category_dir(category, ensure_exists=True)
            os.startfile(folder)
            return {"success": True, "folder": folder}
        except Exception as e:
            logger.error(f"[BRIDGE ERROR] open_document_folder({category}): {e}")
            return {"success": False, "error": str(e)}

    def copy_document_rich_html(self, category: str, filename: str) -> dict:
        """Copies a dossier as rich CF_HTML, or Office document plain/tabular text to the clipboard."""
        try:
            from core.document_viewer import normalize_category, get_document_details
            cat = normalize_category(category)
            if cat == "dossiers":
                return self.copy_dossier_rich_html(filename)
            from tools.clipboard import set_clipboard_text
            res = get_document_details(cat, filename)
            if res.get("status") != "success":
                return {"success": False, "error": res.get("message", "Document not found.")}
            txt = res["document"].get("plain_text") or ""
            return {"success": bool(set_clipboard_text(txt))}
        except Exception as e:
            logger.error(f"[BRIDGE ERROR] copy_document_rich_html({category}, {filename}): {e}")
            return {"success": False, "error": str(e)}

    def _sync_doc_drive_ledger_safe(self, *, force_push: bool = False, background: bool = False) -> Optional[dict]:
        """Safely reconciles or pushes `Drive/Soleneth/drive_sync_ledger.json` via OAuthManager."""
        oauth_mgr = getattr(self, "_oauth_mgr", None)
        sync_fn = getattr(oauth_mgr, "sync_drive_ledger_with_cloud", None) if oauth_mgr is not None else None
        if not callable(sync_fn):
            return None

        def _run() -> Optional[dict]:
            try:
                res = sync_fn(force_push=force_push)
                return dict(res) if isinstance(res, dict) else None
            except Exception as exc:
                logger.debug(f"[BRIDGE] Drive ledger sync skipped: {exc}")
                return None

        if background:
            threading.Thread(target=_run, name="DriveLedgerSync", daemon=True).start()
            return None
        return _run()

    def sync_document_to_drive(
        self,
        category: str,
        filename: str,
        project_name: Optional[str] = None,
        open_in_browser: bool = True,
    ) -> dict:
        """
        On-demand sync of a saved local document from data/{dossiers,docx,pptx,xlsx}/
        into Google Drive under /Soleneth/{dossiers,docs,pptx,xlsx} (or /Soleneth/projects/<Project Name>).
        """
        try:
            from core.document_viewer import (
                normalize_category,
                safe_document_path,
                _clean_title_from_filename,
                get_drive_sync_entry,
                record_drive_sync,
            )
            from tools.email_tools import (
                upload_docx_to_google_docs,
                upload_pptx_to_google_slides,
                upload_xlsx_to_google_sheets,
            )

            cat = normalize_category(category)
            fpath = safe_document_path(cat, filename)
            if not fpath or not os.path.isfile(fpath):
                return {"success": False, "error": f"Document not found: {filename}"}

            base_name = os.path.basename(fpath)
            clean_title = _clean_title_from_filename(base_name)
            proj = str(project_name or "").strip()
            open_browser = bool(open_in_browser)
            self._sync_doc_drive_ledger_safe(force_push=False)
            existing_entry = get_drive_sync_entry(cat, base_name)
            existing_file_id = str((existing_entry or {}).get("drive_file_id") or "").strip()

            if cat == "pptx":
                res = upload_pptx_to_google_slides(
                    file_path=fpath,
                    title=clean_title,
                    open_in_browser=open_browser,
                    project_name=proj,
                    existing_file_id=existing_file_id,
                    sync_ledger=False,
                )
            elif cat == "xlsx":
                res = upload_xlsx_to_google_sheets(
                    file_path=fpath,
                    title=clean_title,
                    open_in_browser=open_browser,
                    project_name=proj,
                    existing_file_id=existing_file_id,
                    sync_ledger=False,
                )
            elif cat == "dossiers":
                res = upload_docx_to_google_docs(
                    file_path=fpath,
                    title=clean_title,
                    open_in_browser=open_browser,
                    project_name=proj,
                    folder_category="dossiers",
                    existing_file_id=existing_file_id,
                    sync_ledger=False,
                )
            else:
                res = upload_docx_to_google_docs(
                    file_path=fpath,
                    title=clean_title,
                    open_in_browser=open_browser,
                    project_name=proj,
                    folder_category="docs",
                    existing_file_id=existing_file_id,
                    sync_ledger=False,
                )

            if res.get("success"):
                file_id = str(res.get("file_id") or existing_file_id or "").strip()
                drive_folder = str(res.get("drive_folder") or "").strip()
                url = str(
                    res.get("web_view_link")
                    or res.get("slides_url")
                    or res.get("docs_url")
                    or res.get("sheets_url")
                    or ""
                ).strip()
                record_drive_sync(
                    cat,
                    base_name,
                    drive_file_id=file_id,
                    drive_url=url,
                    drive_folder=drive_folder,
                    drive_title=str(res.get("title") or clean_title),
                    file_path=fpath,
                )
                self._sync_doc_drive_ledger_safe(force_push=True)
                return {
                    "success": True,
                    "file_id": file_id,
                    "updated": bool(res.get("updated", False)),
                    "drive_sync_state": "synced",
                    "drive_synced": True,
                    "drive_folder": drive_folder,
                    "drive_url": url,
                    "url": url,
                    "message": res.get("message", "Synced to Google Drive."),
                }
            return {
                "success": False,
                "error": res.get("error") or res.get("message") or "Google Drive sync failed.",
                "needs_reauth": bool(res.get("needs_reauth", False)),
            }
        except Exception as e:
            logger.error(f"[BRIDGE ERROR] sync_document_to_drive({category}, {filename}): {e}")
            return {"success": False, "error": str(e)}

    def remove_document_from_drive(self, category: str, filename: str) -> dict:
        """
        Removes the synced copy of a document from Google Drive (moves to Drive Trash),
        keeps the local copy on disk, deletes its ledger entry, and pushes the updated
        timestamped ledger to `Drive/Soleneth/drive_sync_ledger.json`.
        """
        try:
            from core.document_viewer import (
                get_drive_sync_entry,
                normalize_category,
                remove_drive_sync_entry,
                safe_document_path,
            )

            cat = normalize_category(category)
            fpath = safe_document_path(cat, filename)
            if not fpath or not os.path.isfile(fpath):
                return {"success": False, "error": f"Document not found: {filename}"}

            base_name = os.path.basename(fpath)
            self._sync_doc_drive_ledger_safe(force_push=False)
            existing_entry = get_drive_sync_entry(cat, base_name)
            drive_file_id = str((existing_entry or {}).get("drive_file_id") or "").strip()
            if not drive_file_id:
                return {"success": False, "error": "This document is not currently synced to Google Drive."}

            res = self._oauth_mgr.remove_file_from_google_drive(drive_file_id)
            if res.get("success"):
                remove_drive_sync_entry(cat, base_name)
                self._sync_doc_drive_ledger_safe(force_push=True)
                return {
                    "success": True,
                    "removed": True,
                    "already_missing": bool(res.get("already_missing", False)),
                    "file_id": drive_file_id,
                    "drive_synced": False,
                    "drive_sync_state": "unsynced",
                    "message": res.get("message", "Removed from Google Drive."),
                }
            return {
                "success": False,
                "error": res.get("error") or "Failed to remove document from Google Drive.",
                "needs_reauth": bool(res.get("needs_reauth", False)),
            }
        except Exception as e:
            logger.error(f"[BRIDGE ERROR] remove_document_from_drive({category}, {filename}): {e}")
            return {"success": False, "error": str(e)}

    # --- GAMES SUBSYSTEM BRIDGES ---



    def get_game_profiles(self) -> dict:

        """Returns all game profiles, active profile ID, and live process detection status."""

        profiles_data = self.game_mgr.data

        running_processes = set()

        try:

            for p in psutil.process_iter(['name']):

                try:

                    name = p.name()

                    if name:

                        running_processes.add(name.lower())

                except (psutil.NoSuchProcess, psutil.AccessDenied, Exception):

                    pass

        except Exception:

            pass



        # Annotate whether each game's process is currently detected

        status_map = {}

        for gid, pdata in profiles_data.get("profiles", {}).items():

            proc_name = (pdata.get("process_name") or pdata.get("executable") or "").lower()
            proc_name = os.path.basename(proc_name)

            status_map[gid] = proc_name in running_processes if proc_name else False



        sorted_profiles = dict(sorted(

            profiles_data.get("profiles", {}).items(),

            key=lambda kv: (kv[1].get("display_name") or kv[0]).lower()

        ))

        ui_caps_map = {}
        try:
            from core.game_modules import get_game_ui_capabilities
            for gid, pdata in sorted_profiles.items():
                ui_caps_map[gid] = get_game_ui_capabilities(gid, profile=pdata)
        except Exception:
            ui_caps_map = {}



        pref_lang, non_english_bypass = self._get_preferred_language_info()

        return {

            "active_profile": profiles_data.get("active_profile", ""),

            "profiles": sorted_profiles,

            "running_status": status_map,

            "ui_capabilities": ui_caps_map,

            "confirmation_level": self.game_mgr.get_confirmation_level() if hasattr(self.game_mgr, "get_confirmation_level") else "verbose",

            "game_mode_enabled": self.game_mgr.game_mode_enabled,

            "preferred_language": pref_lang,

            "non_english_bypass": non_english_bypass,

            "is_game_mode_active": self.game_mgr.is_game_mode_active(),

            "user_override": self.game_mgr.user_override_game_mode

        }



    def add_game_profile(self, display_name: str, process_name: str = "") -> dict:

        """Creates a new game profile and switches to it if no active game is set."""

        if not display_name or not display_name.strip():

            return {"success": False, "error": "Game name cannot be empty."}

        res = self.game_mgr.add_game(display_name=display_name.strip(), process_name=process_name.strip())

        if res.get("success"):

            if hasattr(self, "program_mgr") and self.program_mgr:

                try:

                    self.program_mgr.sync_from_games(game_profiles={res["game_id"]: res.get("profile", {})})

                except Exception as e:

                    logger.warning(f"[GUI_BRIDGE] Auto-sync to programs failed after add_game_profile: {e}")

        return res



    def rename_game_profile(self, game_id: str, new_name: str) -> dict:
        """Renames a game profile's display_name without altering its internal ID, process match, or bindings."""
        res = self.game_mgr.rename_game(game_id, new_name)
        if res.get("success"):
            if hasattr(self, "program_mgr") and self.program_mgr:
                try:
                    prof = self.game_mgr.get_profile(game_id) or {}
                    self.program_mgr.sync_from_games(game_profiles={game_id: prof})
                except Exception as e:
                    logger.debug(f"[GUI_BRIDGE] Program sync after rename_game_profile skipped: {e}")
        return res

    def get_game_pois(self, game_id: str) -> dict:
        """Returns merged saved + live telemetry POIs for a game profile."""
        if not game_id:
            return {"success": False, "pois": []}
        return {"success": True, "pois": self.game_mgr.get_merged_pois(game_id)}

    def save_game_poi(
        self,
        game_id: str,
        name: str,
        location: str,
        aliases: Optional[list] = None,
        poi_id: str = "",
        callsign: str = "",
        notes: str = "",
    ) -> dict:
        """Creates or updates a saved POI for a game profile from the UI."""
        return self.game_mgr.save_poi(
            game_id=game_id,
            name=name,
            location=location,
            aliases=aliases or [],
            poi_id=poi_id or "",
            source="manual",
            callsign=callsign or "",
            notes=notes,
        )

    def delete_game_poi(self, game_id: str, poi_id: str) -> dict:
        """Deletes a saved POI from a game profile."""
        return self.game_mgr.delete_poi(game_id, poi_id)

    def get_game_bookmarks(self, game_id: str = "") -> dict:
        """Returns saved in-game map slot bookmarks & categories for `game_id` (or active profile)."""
        if not self.game_mgr:
            return {"success": False, "ok": False, "error": "Game manager unavailable.", "bookmarks": [], "categories": []}
        gid = str(game_id or self.game_mgr.data.get("active_profile") or "").strip()
        if not gid or not self.game_mgr.get_profile(gid):
            return {"success": False, "ok": False, "error": "Game profile not found.", "bookmarks": [], "categories": []}
        bm_cfg = (
            self.game_mgr._get_merged_bookmarks_config(gid)
            if hasattr(self.game_mgr, "_get_merged_bookmarks_config")
            else {}
        )
        kb_enabled = bool((bm_cfg.get("keyboard_navigation") or {}).get("enabled"))
        bookmarks = self.game_mgr.get_game_bookmarks(gid)
        categories = self.game_mgr.get_game_bookmark_categories(gid)
        return {
            "success": True,
            "ok": True,
            "game_id": gid,
            "bookmarks": bookmarks,
            "categories": categories,
            "keyboard_enabled": kb_enabled,
        }

    def save_game_bookmark(
        self,
        game_id: str = "",
        preferred_name: str = "",
        category: str = "",
        slot: int = 1,
        in_game_name: str = "",
        notes: str = "",
        bookmark_id: str = "",
    ) -> dict:
        """Creates or updates a saved in-game map slot bookmark."""
        if not self.game_mgr:
            return {"success": False, "ok": False, "error": "Game manager unavailable."}
        gid = str(game_id or self.game_mgr.data.get("active_profile") or "").strip()
        res = self.game_mgr.save_game_bookmark(
            game_id=gid,
            preferred_name=preferred_name,
            category=category,
            slot=slot,
            in_game_name=in_game_name,
            notes=notes,
            bookmark_id=bookmark_id,
        )
        ok = bool(res.get("success"))
        return {"ok": ok, "game_id": gid, **res}

    def delete_game_bookmark(self, game_id: str = "", bookmark_id: str = "") -> dict:
        """Deletes a saved in-game map slot bookmark by ID."""
        if not self.game_mgr:
            return {"success": False, "ok": False, "error": "Game manager unavailable."}
        gid = str(game_id or self.game_mgr.data.get("active_profile") or "").strip()
        res = self.game_mgr.delete_game_bookmark(gid, bookmark_id)
        ok = bool(res.get("success"))
        return {"ok": ok, "game_id": gid, **res}

    def plot_game_bookmark(
        self,
        game_id: str = "",
        bookmark_id: str = "",
        category: str = "",
        slot: int = 0,
        async_run: bool = True,
    ) -> dict:
        """Plots a saved Game Bookmark (or explicit category + slot) via pure-keyboard navigation."""
        if not self.game_mgr:
            return {"success": False, "ok": False, "status": "error", "error": "Game manager unavailable."}
        gid = str(game_id or self.game_mgr.data.get("active_profile") or "").strip()
        if not gid:
            return {"success": False, "ok": False, "status": "error", "error": "No active game profile."}
        if hasattr(self.game_mgr, "get_input_mode") and self.game_mgr.get_input_mode(gid) == "spotter_only":
            return {
                "success": False,
                "ok": False,
                "status": "blocked_by_spotter_only",
                "message": "Blocked by Spotter-Only input safety mode.",
            }

        target_bm = None
        if bookmark_id:
            for bm in self.game_mgr.get_game_bookmarks(gid):
                if bm.get("id") == bookmark_id:
                    target_bm = bm
                    break
            if not target_bm:
                return {"success": False, "ok": False, "status": "not_found", "error": "Game bookmark not found."}
            res_cat = str(target_bm.get("category") or "")
            res_slot = int(target_bm.get("slot") or 1)
            res_label = str(target_bm.get("preferred_name") or "")
            res_ign = str(target_bm.get("in_game_name") or "")
        else:
            try:
                res_slot = int(slot or 0)
            except (TypeError, ValueError):
                res_slot = 0
            if res_slot < 1:
                return {"success": False, "ok": False, "status": "error", "error": "Invalid bookmark slot."}
            res_cat = str(category or "")
            res_label = ""
            res_ign = ""

        prof = self.game_mgr.get_profile(gid) or {}
        merged_map_controls: Dict[str, Any] = {}
        mod = None
        try:
            from core.game_modules import get_module_for_game
            mod = get_module_for_game(gid, profile=prof)
            if isinstance(mod, dict) and isinstance(mod.get("map_controls"), dict):
                merged_map_controls.update(mod["map_controls"])
        except Exception:
            pass
        if isinstance(prof.get("map_controls"), dict):
            merged_map_controls.update(prof["map_controls"])

        eng = getattr(self, "_engine", None) or getattr(self, "engine", None)
        client = (
            getattr(eng, "genai_client", None)
            or getattr(eng, "client", None)
            or getattr(self.game_mgr, "vision_client", None)
        ) if eng else getattr(self.game_mgr, "vision_client", None)
        model_endpoint = "gemini-3.8-flash"
        if eng and hasattr(eng, "_get_tier2_game_model"):
            try:
                model_endpoint = eng._get_tier2_game_model() or model_endpoint
            except Exception:
                pass
        tel_adapter = getattr(self.game_mgr, "active_telemetry_adapter", None) or getattr(self.game_mgr, "ed_watcher", None)

        from core.game_nav import GameNavigator, resolve_preferred_game_process
        nav = GameNavigator(
            client=client,
            model_endpoint=model_endpoint,
            target_process=resolve_preferred_game_process(prof, mod, fallback="EliteDangerous64.exe"),
            map_controls=merged_map_controls or None,
            game_name=prof.get("display_name") or gid,
            keybinds=prof.get("keybinds") or {},
            telemetry_adapter=tel_adapter,
        )

        def _do_plot() -> Dict[str, Any]:
            try:
                self._focus_active_game_window(gid)
                return nav.route_to_map_bookmark(
                    bookmark_number=res_slot,
                    category=res_cat,
                    bookmark_label=res_label,
                    in_game_name=res_ign,
                )
            except Exception as exc:
                logger.warning("[GAME_NAV] plot_game_bookmark failed: %s", exc)
                return {"status": "error", "message": str(exc)}

        pretty_target = res_label or f"{res_cat or 'Favorites'} #{res_slot}"
        if async_run:
            threading.Thread(target=_do_plot, daemon=True, name="PlotGameBookmark").start()
            return {
                "ok": True,
                "success": True,
                "status": "executed",
                "bookmark_title": pretty_target,
                "message": f"Plotting game bookmark '{pretty_target}'...",
            }
        plot_res = _do_plot()
        ok_flag = isinstance(plot_res, dict) and plot_res.get("status") in ("success", "verified_done", "routed", "partial")
        return {
            "ok": ok_flag,
            "success": ok_flag,
            "status": (plot_res.get("status") if isinstance(plot_res, dict) else "error") or "executed",
            "message": (plot_res.get("message") if isinstance(plot_res, dict) else "") or "",
            **(plot_res if isinstance(plot_res, dict) else {}),
        }

    def scan_game_pois(self, game_id: str) -> dict:
        """Scans telemetry history and declarative module default_pois to populate/update POIs."""
        return self.game_mgr.scan_game_pois(game_id)

    def get_game_special_instructions(self, game_id: str) -> dict:
        """Returns game-specific setup/special instructions (profile override or module default)."""
        if not game_id:
            return {"success": False, "text": "", "module_default": "", "is_custom": False}
        return {"success": True, **self.game_mgr.get_special_instructions(game_id)}

    def set_game_special_instructions(self, game_id: str, text: Optional[str] = None) -> dict:
        """Persists per-game special instructions (pass None to reset to module default)."""
        return self.game_mgr.set_special_instructions(game_id, text)

    def set_game_chitchat_settings(
        self,
        game_id: str,
        frequency: str = "off",
        allow_profanity: Any = False,
        emotive_voice: Any = False,
        topic_jokes: Any = False,
        topic_facts: Any = True,
        topic_relevant: Any = True,
        chat_local: Any = False,
        chat_system: Any = False,
        chat_npc: Any = False,
        chat_squadron: Any = True,
        chat_player: Any = True,
        chat_translate: Any = True,
        ship_scan: Any = False,
        topic_pop_culture: Any = False,
        topic_web_discovery: Any = True,
    ) -> dict:
        """Persists per-game Companion Chit-Chat frequency, behavior toggles, banter topics, and chat-channel filters."""
        return self.game_mgr.set_chitchat_settings(
            game_id=game_id,
            frequency=frequency,
            allow_profanity=bool(allow_profanity),
            emotive_voice=bool(emotive_voice),
            topic_jokes=bool(topic_jokes),
            topic_facts=bool(topic_facts),
            topic_relevant=bool(topic_relevant),
            chat_local=bool(chat_local),
            chat_system=bool(chat_system),
            chat_npc=bool(chat_npc),
            chat_squadron=bool(chat_squadron),
            chat_player=bool(chat_player),
            chat_translate=bool(chat_translate),
            ship_scan=bool(ship_scan),
            topic_pop_culture=bool(topic_pop_culture),
            topic_web_discovery=bool(topic_web_discovery),
        )

    def get_game_triggers(self, game_id: str) -> dict:
        """Returns merged When/If -> Then event triggers and declarative trigger event choices."""
        if not game_id:
            return {"success": False, "triggers": [], "trigger_events": []}
        return {
            "success": True,
            "triggers": self.game_mgr.get_triggers(game_id),
            "trigger_events": self.game_mgr.get_trigger_events(game_id),
        }

    def save_game_trigger(self, game_id: str, rule: dict) -> dict:
        """Creates or updates a When/If -> Then event trigger rule."""
        return self.game_mgr.save_trigger(game_id, rule)

    def toggle_game_trigger(self, game_id: str, trigger_id: str, enabled: Any) -> dict:
        """Toggles an event trigger rule On or Off."""
        return self.game_mgr.toggle_trigger(game_id, trigger_id, bool(enabled))

    def delete_game_trigger(self, game_id: str, trigger_id: str) -> dict:
        """Deletes an event trigger rule."""
        return self.game_mgr.delete_trigger(game_id, trigger_id)

    def test_game_trigger(self, game_id: str, trigger_id: str) -> dict:
        """Immediately tests a trigger rule's THEN action."""
        triggers = self.game_mgr.get_triggers(game_id)
        rule = next((t for t in triggers if t.get("id") == trigger_id), None)
        if not rule:
            return {"status": "error", "message": f"Trigger '{trigger_id}' not found."}
        ge = getattr(self, "game_engine", None) or (getattr(self.engine, "game_engine", None) if getattr(self, "engine", None) else None)
        te = getattr(ge, "trigger_engine", None) if ge else None
        if te is None:
            from core.game_triggers import GameTriggerEngine
            te = GameTriggerEngine(self.game_mgr, engine=getattr(self, "engine", None))
        return te.execute_trigger_rule(game_id=game_id, rule=rule, is_test=True)

    def generate_game_trigger_from_text(self, game_id: str, instruction: str) -> dict:
        """Uses Gemini to draft a structured When/If -> Then trigger rule from plain English."""
        clean_inst = str(instruction or "").strip()
        if not clean_inst:
            return {"success": False, "error": "Please enter a plain-English trigger description."}
        client = None
        if getattr(self, "engine", None):
            client = getattr(self.engine, "genai_client", None) or getattr(self.engine, "client", None)
        if not client:
            return {"success": False, "error": "Gemini client unavailable. Start Soleneth or check your API key."}
        events = self.game_mgr.get_trigger_events(game_id)
        ev_list = ", ".join(f"{e['event']} ({e.get('label', e['event'])})" for e in events) if events else "any telemetry event name"
        prof = self.game_mgr.get_profile(game_id) or {}
        binds = list((prof.get("keybinds") or {}).keys())[:40]
        macros = list((prof.get("sequences") or {}).keys())[:25]
        prompt = (
            f"Convert this player's plain-English automation request into a JSON event trigger rule for '{prof.get('display_name', game_id)}'.\n"
            f"Request: {clean_inst}\n"
            f"Available telemetry events: {ev_list}\n"
            f"Available keybinds: {', '.join(binds) if binds else '(none)'}\n"
            f"Available macros: {', '.join(macros) if macros else '(none)'}\n\n"
            f"Return ONLY valid JSON with keys:\n"
            f"  name (short title),\n"
            f"  event (exact telemetry event name),\n"
            f"  condition (optional boolean guard like '!state.hardpoints_deployed' or ''),\n"
            f"  delay_ms (integer ms before firing, e.g. 2000),\n"
            f"  cooldown_sec (number, e.g. 10),\n"
            f"  action_type ('keybind' | 'macro' | 'key_sequence' | 'ui_task' | 'speak'),\n"
            f"  phrase (if keybind), hold_ms (optional int if keybind needs hold),\n"
            f"  macro_name (if macro),\n"
            f"  steps (JSON array of steps if key_sequence, e.g. [{{\"action\":\"click\",\"button\":\"right\",\"hold_ms\":5800}}]),\n"
            f"  goal (if ui_task, e.g. 'Refuel ship'),\n"
            f"  speak_text (if speak),\n"
            f"  action_label (short human summary of the THEN action)."
        )
        try:
            from google.genai import types
            from core.model_discovery import get_configured_game_model, build_thinking_config
            model, _ = get_configured_game_model(getattr(self, "_config", None), prefer_fast=False)
            gen_kwargs = {"response_mime_type": "application/json", "max_output_tokens": 500}
            think_cfg = build_thinking_config(model, thinking_level="low")
            if think_cfg is not None:
                gen_kwargs["thinking_config"] = think_cfg
            from core.api_telemetry import api_feature_context
            with api_feature_context("cockpit_control", "draft_trigger"):
                resp = client.models.generate_content(
                    model=model,
                    contents=prompt,
                    config=types.GenerateContentConfig(**gen_kwargs),
                )
            raw = (getattr(resp, "text", None) or "").strip()
            if raw.startswith("```"):
                raw = re.sub(r"^```[a-zA-Z]*\s*|\s*```$", "", raw, flags=re.DOTALL).strip()
            parsed = json.loads(raw)
            if not isinstance(parsed, dict):
                return {"success": False, "error": "Model did not return a JSON object."}
            return {"success": True, "trigger": parsed}
        except Exception as e:
            return {"success": False, "error": f"Could not draft trigger: {e}"}

    def delete_game_profile(self, game_id: str) -> dict:

        """Deletes a game profile from memory and disk, and removes from program whitelist."""

        prof = self.game_mgr.get_profile(game_id)

        dname = (prof.get("display_name") or game_id).strip() if prof else game_id

        res = self.game_mgr.delete_game(game_id)

        if res.get("success"):

            if hasattr(self, "program_mgr") and self.program_mgr:

                try:

                    dname_norm = re.sub(r'[^a-zA-Z0-9]+', '', dname.lower())

                    to_del = []

                    for pid, p in self.program_mgr.data.get("programs", {}).items():

                        p_norm = re.sub(r'[^a-zA-Z0-9]+', '', p.get("name", "").lower())

                        if pid == game_id or (dname_norm and (p_norm == dname_norm or pid == dname_norm)):

                            to_del.append(pid)

                    for pid in to_del:

                        self.program_mgr.delete_program(pid)

                except Exception as e:

                    logger.debug(f"[GUI_BRIDGE] Auto-delete from programs failed: {e}")

        return res



    def set_active_game_profile(self, game_id: str) -> dict:

        """Switches the active game profile in memory and disk."""

        if not game_id:

            self.game_mgr.set_active_profile("")
            self._broadcast_companion_tabs_updated()

            return {"success": True, "active_profile": "", "game_mode_enabled": self.game_mgr.game_mode_enabled}

        success = self.game_mgr.set_active_profile(game_id)

        if success:

            # Never force Game Mode ON just because the user clicked a game card in the Games tab.
            # set_active_profile() automatically enables Game Mode & telemetry ONLY if the game process is running.
            self._broadcast_companion_tabs_updated()
            return {

                "success": True,

                "active_profile": game_id,

                "game_mode_enabled": self.game_mgr.game_mode_enabled

            }

        return {"success": False, "error": f"Unknown game profile: {game_id}"}



    def get_game_mode(self) -> dict:

        """Returns the current Game Mode status and active profile."""

        active_id = self.game_mgr.data.get("active_profile", "")

        prof = self.game_mgr.get_profile(active_id) if active_id else None

        is_running = self.game_mgr.is_game_running(active_id) if active_id else False

        is_active = self.game_mgr.is_game_mode_active()

        return {

            "game_mode_enabled": self.game_mgr.game_mode_enabled,

            "is_active": is_active,

            "is_running": is_running,

            "active_profile": active_id,

            "display_name": prof.get("display_name", active_id) if prof else "",

            "fps_monitoring": bool(prof.get("fps_monitoring", True)) if prof else True,

            "telemetry_enabled": bool(prof.get("telemetry_enabled", False)) if prof else False,

            "user_override": self.game_mgr.user_override_game_mode

        }

    def get_hud_telemetry(self) -> dict:
        """Returns real-time HUD overlay state including running game status and live FPS."""
        active_id = self.game_mgr.data.get("active_profile", "")
        detected_id = getattr(self.game_mgr, "_last_detected_game", "UNSET")
        if detected_id == "UNSET" or (not detected_id and self.game_mgr.game_mode_enabled):
            is_running = self.game_mgr.is_game_running(active_id) if active_id else False
            if not is_running and hasattr(self.game_mgr, "detect_running_game"):
                running_gid = self.game_mgr.detect_running_game()
                if running_gid:
                    active_id = running_gid
                    is_running = True
            if is_running and active_id:
                self.game_mgr._last_detected_game = active_id
        else:
            if detected_id:
                active_id = detected_id
                is_running = True
            else:
                is_running = False

        prof = self.game_mgr.get_profile(active_id) if active_id else None
        fps_monitoring = bool(prof.get("fps_monitoring", True)) if prof else False
        display_name = prof.get("display_name", active_id) if prof else ""
        fps_val = None
        fps_1pct = None

        engine = getattr(self, "_engine", None) or getattr(self, "engine", None)
        hw_svc = getattr(engine, "hardware_service", None) if engine else None
        if hw_svc and is_running and fps_monitoring and prof:
            raw_exe = prof.get("executable") or prof.get("process_name") or f"{active_id}.exe"
            exe_name = os.path.basename(raw_exe)
            if not getattr(hw_svc, "_monitored_process_name", None) and hasattr(hw_svc, "start_fps_monitoring_sync"):
                hw_svc.start_fps_monitoring_sync(exe_name)
            if hasattr(hw_svc, "get_fps_metrics"):
                metrics = hw_svc.get_fps_metrics()
                fps_val = metrics.get("fps_avg") or metrics.get("fps_current")
                fps_1pct = metrics.get("fps_1pct_low")

        return {
            "game_mode_enabled": self.game_mgr.game_mode_enabled,
            "enabled": self.game_mgr.game_mode_enabled,
            "is_active": self.game_mgr.is_game_mode_active(),
            "is_running": is_running,
            "active_profile": active_id,
            "game_id": active_id,
            "display_name": display_name,
            "fps_monitoring": fps_monitoring,
            "fps": fps_val,
            "fps_1pct_low": fps_1pct
        }



    def _sync_game_mode_domain(self, enabled: bool) -> None:
        eng = getattr(self, "_engine", getattr(self, "engine", None))
        if eng is None:
            return
        if hasattr(eng, "_reset_context_flag"):
            eng._reset_context_flag = True
        if hasattr(eng, "_last_proactive_callout"):
            eng._last_proactive_callout = None
        if enabled:
            if hasattr(eng, "is_ttrpg_session_active") and eng.is_ttrpg_session_active():
                self.set_ttrpg_session_active(False)
            gm = getattr(self, "game_mgr", None)
            gid = str(((getattr(gm, "data", None) or {}).get("active_profile")) or "default").strip() or "default"
            prof = gm.get_profile(gid) if (gm and hasattr(gm, "get_profile")) else {}
            gname = str((prof or {}).get("display_name") or gid).strip()
            if hasattr(eng, "session_lifecycle") and eng.session_lifecycle and hasattr(eng.session_lifecycle, "switch_domain"):
                eng.session_lifecycle.switch_domain("game", gid, gname)
            if hasattr(eng, "session_mgr") and eng.session_mgr and hasattr(eng.session_mgr, "switch_session"):
                eng.session_mgr.switch_session("game", gid, gname)
        else:
            if not (hasattr(eng, "is_ttrpg_session_active") and eng.is_ttrpg_session_active()):
                if hasattr(eng, "session_lifecycle") and eng.session_lifecycle and getattr(eng.session_lifecycle, "workspace_type", "general") == "game":
                    if hasattr(eng.session_lifecycle, "switch_domain"):
                        eng.session_lifecycle.switch_domain("general", "default", "Desktop Assistant")
                    if hasattr(eng, "session_mgr") and eng.session_mgr and hasattr(eng.session_mgr, "switch_session"):
                        eng.session_mgr.switch_session("general", "default", "Desktop Assistant")

    def set_game_mode(self, enabled: bool) -> dict:

        """Explicitly enables or disables Game Mode."""

        if enabled:
            eng = getattr(self, "_engine", getattr(self, "engine", None))
            if eng is not None and hasattr(eng, "is_ttrpg_session_active") and eng.is_ttrpg_session_active():
                self.set_ttrpg_session_active(False)

        res = self.game_mgr.set_game_mode(enabled, user_explicit=True)

        self._sync_game_mode_domain(bool(enabled))

        return res



    def toggle_game_mode(self) -> dict:

        """Toggles Game Mode state."""

        target_enabled = not self.game_mgr.game_mode_enabled
        if target_enabled:
            eng = getattr(self, "_engine", getattr(self, "engine", None))
            if eng is not None and hasattr(eng, "is_ttrpg_session_active") and eng.is_ttrpg_session_active():
                self.set_ttrpg_session_active(False)

        res = self.game_mgr.set_game_mode(target_enabled, user_explicit=True)

        self._sync_game_mode_domain(bool(res.get("game_mode_enabled", target_enabled)) if isinstance(res, dict) else bool(target_enabled))

        return res



    def get_agent_name(self) -> dict:

        """Returns the configured assistant agent name."""

        api_cfg = self._config.get("api", {}) if hasattr(self, "_config") and self._config else {}

        return {"agent_name": api_cfg.get("agent_name", "Soleneth")}



    def sync_game_bindings(self, game_id: str) -> dict:

        """Scans local directories or retrieves web defaults via Settings Tier 2 model if files are absent."""

        from core.model_discovery import get_configured_game_model
        client = getattr(self.engine, "client", None) or getattr(self._engine, "client", None)
        base_m, lvl = get_configured_game_model(getattr(self, "_config", None), prefer_fast=False)
        model = f"{base_m}:{lvl}" if lvl else base_m
        res = self.game_mgr.sync_game_binds_with_fallback(game_id, client=client, model_endpoint=model)
        if res.get("success"):
            eng = getattr(self, "_engine", None) or getattr(self, "engine", None)
            if eng is not None:
                eng._reset_context_flag = True
                if hasattr(eng, "invalidate_live_session"):
                    eng.invalidate_live_session(reason="Game Keybinds Synced")
        return res



    def test_game_macro(self, phrase: str) -> dict:

        """Tests execution of a keybind or visual/keystroke macro."""

        eng = getattr(self, "_engine", None) or getattr(self, "engine", None)
        client = getattr(eng, "genai_client", None) or getattr(eng, "client", None) if eng else None
        return self.game_mgr.trigger_action(phrase, vision_client=client)

    def get_game_macros(self, game_id: str) -> dict:
        """Returns merged module-default and user-created custom macros (sequences) for a game."""
        profile = self.game_mgr.get_profile(game_id)
        if not profile:
            return {"success": False, "error": "Profile not found", "macros": {}}

        merged: Dict[str, Any] = {}
        try:
            from core.game_modules import get_module_for_game
            mod = get_module_for_game(game_id, profile=profile)
            if isinstance(mod, dict) and isinstance(mod.get("sequences"), dict):
                for sname, sdef in mod["sequences"].items():
                    if isinstance(sdef, dict):
                        entry = dict(sdef)
                        entry.setdefault("source", "module_default")
                        merged[str(sname).lower().strip()] = entry
        except Exception:
            pass

        disabled = set(str(x).lower().strip() for x in (profile.get("disabled_module_sequences") or []))
        for d_name in disabled:
            merged.pop(d_name, None)

        if isinstance(profile.get("sequences"), dict):
            for sname, sdef in profile["sequences"].items():
                if isinstance(sdef, dict):
                    entry = dict(sdef)
                    entry.setdefault("source", "user_macro")
                    merged[str(sname).lower().strip()] = entry

        return {"success": True, "game_id": game_id, "macros": merged}

    def save_game_macro(
        self,
        game_id: str,
        name: str,
        steps: Any,
        description: str = "",
        condition: str = "",
        ack: str = "",
        aliases: Optional[list] = None,
        old_name: str = "",
    ) -> dict:
        """Creates or updates a user-generated visual/keystroke macro (sequence) in a game profile."""
        profile = self.game_mgr.get_profile(game_id)
        if not profile:
            return {"success": False, "error": "Profile not found"}

        clean_name = str(name or "").lower().strip()
        if not clean_name:
            return {"success": False, "error": "Macro name cannot be empty."}

        parsed_steps = steps
        if isinstance(steps, str):
            try:
                parsed_steps = json.loads(steps)
            except Exception as e:
                return {"success": False, "error": f"Invalid JSON in steps: {e}"}
        if not isinstance(parsed_steps, list) or len(parsed_steps) == 0:
            return {"success": False, "error": "Macro must include at least one step."}

        from core.game_macro_runner import normalize_and_validate_macro_steps
        norm_steps, val_errors = normalize_and_validate_macro_steps(parsed_steps, profile=profile)
        if val_errors:
            return {"success": False, "error": " | ".join(val_errors)}
        parsed_steps = norm_steps

        clean_aliases = []
        if isinstance(aliases, str):
            clean_aliases = [a.lower().strip() for a in aliases.split(",") if a.strip()]
        elif isinstance(aliases, list):
            clean_aliases = [str(a).lower().strip() for a in aliases if str(a).strip()]

        entry: Dict[str, Any] = {
            "description": str(description or clean_name.title()).strip(),
            "steps": parsed_steps,
            "source": "user_macro",
        }
        if str(condition or "").strip():
            entry["condition"] = str(condition).strip()
        if str(ack or "").strip():
            entry["ack"] = str(ack).strip()
        if clean_aliases:
            entry["aliases"] = clean_aliases

        seqs = profile.setdefault("sequences", {})
        clean_old = str(old_name or "").lower().strip()
        if clean_old and clean_old != clean_name and clean_old in seqs:
            del seqs[clean_old]
        # Re-enable if previously disabled as a module default
        disabled = [x for x in (profile.get("disabled_module_sequences") or []) if str(x).lower().strip() != clean_name]
        if "disabled_module_sequences" in profile:
            profile["disabled_module_sequences"] = disabled

        seqs[clean_name] = entry
        self.game_mgr._save_profiles(self.game_mgr.data, target_game_id=game_id)

        eng = getattr(self, "_engine", None) or getattr(self, "engine", None)
        if eng is not None:
            eng._reset_context_flag = True
            if hasattr(eng, "invalidate_live_session"):
                eng.invalidate_live_session(reason="Game Macro Saved")

        return self.get_game_macros(game_id)

    def delete_game_macro(self, game_id: str, name: str) -> dict:
        """Deletes a user macro (or hides a bundled module-default macro) for a game profile."""
        profile = self.game_mgr.get_profile(game_id)
        if not profile:
            return {"success": False, "error": "Profile not found"}

        clean_name = str(name or "").lower().strip()
        seqs = profile.get("sequences") or {}
        removed = False
        if clean_name in seqs:
            del seqs[clean_name]
            removed = True

        # Check if a bundled module default has the same name; if so, record in disabled_module_sequences
        try:
            from core.game_modules import get_module_for_game
            mod = get_module_for_game(game_id, profile=profile)
            mod_seqs = {str(k).lower().strip() for k in ((mod or {}).get("sequences") or {}).keys()}
            if clean_name in mod_seqs:
                disabled = list(profile.get("disabled_module_sequences") or [])
                if clean_name not in disabled:
                    disabled.append(clean_name)
                profile["disabled_module_sequences"] = disabled
                removed = True
        except Exception:
            pass

        if not removed:
            return {"success": False, "error": f"Macro '{clean_name}' not found."}

        self.game_mgr._save_profiles(self.game_mgr.data, target_game_id=game_id)
        eng = getattr(self, "_engine", None) or getattr(self, "engine", None)
        if eng is not None:
            eng._reset_context_flag = True
            if hasattr(eng, "invalidate_live_session"):
                eng.invalidate_live_session(reason="Game Macro Deleted")

        return self.get_game_macros(game_id)

    def generate_game_macro_from_text(
        self,
        game_id: str,
        instruction: str,
        include_screenshot: bool = False,
    ) -> dict:
        """
        Compiles a plain-English user request into a structured declarative macro JSON via Gemini Helium.
        When `include_screenshot=True` and the game is running, captures a live frame of the game monitor
        (briefly focusing the game window only if needed on a single-monitor setup, then restoring Soleneth)
        so Gemini can see exact visible UI labels, menus, and buttons.
        """
        raw_inst = str(instruction or "").strip()
        if not raw_inst:
            return {"success": False, "error": "Please describe what the macro should do."}

        profile = self.game_mgr.get_profile(game_id) if game_id else {}
        game_name = (profile or {}).get("display_name") or game_id or "PC Game"
        target_proc = (profile or {}).get("process_name") or (profile or {}).get("executable") or ""
        sample_binds = list(((profile or {}).get("keybinds") or {}).keys())[:60]

        eng = getattr(self, "_engine", None) or getattr(self, "engine", None)
        client = getattr(eng, "genai_client", None) or getattr(eng, "client", None) if eng else None
        if not client:
            return {"success": False, "error": "Gemini client unavailable to generate macro steps."}

        screenshot_bytes: Optional[bytes] = None
        if include_screenshot and target_proc:
            try:
                import time as _time
                from core.game_nav import UniversalGameNavigator
                prev_hwnd = None
                switched_focus = False
                try:
                    import win32gui
                    from tools.os_controls import find_window_hwnd, focus_window
                    prev_hwnd = win32gui.GetForegroundWindow()
                    game_hwnd = find_window_hwnd(target_proc)
                    if game_hwnd and win32gui.IsWindow(game_hwnd) and game_hwnd != prev_hwnd:
                        # Only switch focus if Soleneth & game overlap on the same monitor
                        same_monitor = True
                        try:
                            import mss
                            gl, gt, gr, gb = win32gui.GetWindowRect(game_hwnd)
                            al, at, ar, ab = win32gui.GetWindowRect(prev_hwnd) if prev_hwnd else (0, 0, 0, 0)
                            gcx, gcy = (gl + gr) // 2, (gt + gb) // 2
                            acx, acy = (al + ar) // 2, (at + ab) // 2
                            with mss.mss() as sct:
                                g_mon = next((i for i, m in enumerate(sct.monitors[1:]) if m["left"] <= gcx < m["left"] + m["width"] and m["top"] <= gcy < m["top"] + m["height"]), 0)
                                a_mon = next((i for i, m in enumerate(sct.monitors[1:]) if m["left"] <= acx < m["left"] + m["width"] and m["top"] <= acy < m["top"] + m["height"]), 0)
                                same_monitor = (g_mon == a_mon)
                        except Exception:
                            same_monitor = True
                        if same_monitor:
                            focus_window(game_hwnd)
                            switched_focus = True
                            _time.sleep(0.35)
                except Exception:
                    pass

                try:
                    nav = UniversalGameNavigator(target_process=target_proc, game_name=game_name)
                    img_bytes, _, _ = nav.capture_viewport(max_dim=1280)
                    if img_bytes:
                        screenshot_bytes = img_bytes
                finally:
                    if switched_focus and prev_hwnd:
                        try:
                            from tools.os_controls import focus_window
                            focus_window(prev_hwnd)
                        except Exception:
                            pass
            except Exception as e:
                print(f"[DEBUG] [MACRO_GEN] Live game screenshot skipped: {e}")

        try:
            from google.genai import types
            from core.model_discovery import get_configured_game_model, build_thinking_config

            base_model, level = get_configured_game_model(getattr(self, "_config", None), prefer_fast=False)
            thinking_cfg = build_thinking_config(base_model, thinking_level=level or "low")

            vision_hint = (
                "A live screenshot of the game is attached. Inspect the exact visible UI labels, menus, "
                "weapon wheels, and button text to craft precise `vision_click` target descriptions.\n"
                if screenshot_bytes
                else ""
            )
            prompt = (
                f'You are a macro compiler for the PC game "{game_name}".\n'
                f'{vision_hint}'
                f'Available synced keybind phrases include: {sample_binds}\n'
                f'Convert this user instruction into a clean Soleneth declarative macro JSON object:\n'
                f'"{raw_inst}"\n\n'
                f'Supported step actions:\n'
                f'1. {{"action": "vision_click", "target": "UI button/label description", "button": "left", "hold_ms": 100, "abort_if_not_found": true, "delay_ms": 200}}\n'
                f'2. {{"action": "press", "key": "x", "modifiers": [], "hold_ms": 80, "repeat": 5, "interval_ms": 20, "delay_ms": 100}}\n'
                f'3. {{"action": "trigger_bind", "phrase": "<synced keybind phrase>", "repeat": 1, "interval_ms": 50, "delay_ms": 100}}\n'
                f'4. {{"action": "wait", "delay_ms": 500}}\n'
                f'5. {{"action": "paste", "text": "...", "delay_ms": 150}} or {{"action": "type", "text": "...", "delay_ms": 150}}\n'
                f'6. {{"action": "click", "button": "left", "delay_ms": 100}}\n\n'
                f'Return ONLY valid JSON with keys:\n'
                f'{{\n'
                f'  "name": "short lowercase trigger name",\n'
                f'  "aliases": ["optional natural alternate phrases"],\n'
                f'  "description": "plain-English intent describing when Soleneth should trigger this macro",\n'
                f'  "condition": "optional telemetry condition like state.docked or empty string",\n'
                f'  "ack": "short in-character spoken confirmation",\n'
                f'  "steps": [ ... ]\n'
                f'}}'
            )
            from core.api_telemetry import api_feature_context, make_image_part
            contents: Any = (
                [make_image_part(screenshot_bytes, mime_type="image/jpeg", resolution="medium"), prompt]
                if screenshot_bytes
                else prompt
            )
            with api_feature_context("cockpit_control", "draft_macro_ai"):
                res = client.models.generate_content(
                    model=base_model,
                    contents=contents,
                    config=types.GenerateContentConfig(
                        response_mime_type="application/json",
                        temperature=0.1,
                        thinking_config=thinking_cfg,
                    ),
                )
            raw_txt = (getattr(res, "text", None) or "").strip()
            if raw_txt.startswith("```"):
                raw_txt = re.sub(r"^```(?:json)?\s*", "", raw_txt)
                raw_txt = re.sub(r"\s*```$", "", raw_txt)
            parsed = json.loads(raw_txt) if raw_txt else {}
            if not isinstance(parsed, dict) or not isinstance(parsed.get("steps"), list):
                return {"success": False, "error": "Model returned an invalid macro structure."}
            return {"success": True, "macro": parsed, "used_screenshot": bool(screenshot_bytes)}
        except Exception as e:
            return {"success": False, "error": f"Macro generation failed: {e}"}



    def save_game_keybind(self, game_id: str, phrase: str, key: str, modifiers: list, description: str) -> dict:

        """Adds or updates a voice-to-scancode macro in a game profile."""

        profile = self.game_mgr.get_profile(game_id)

        if not profile:

            return {"success": False, "error": "Profile not found"}



        clean_phrase = phrase.lower().strip()

        profile.setdefault("keybinds", {})[clean_phrase] = {

            "key": key.lower().strip(),

            "modifiers": [m.lower().strip() for m in (modifiers or []) if isinstance(m, str) and m.strip()],

            "description": description.strip() or phrase.title()

        }

        self.game_mgr._save_profiles(self.game_mgr.data, target_game_id=game_id)
        eng = getattr(self, "_engine", None) or getattr(self, "engine", None)
        if eng is not None:
            eng._reset_context_flag = True
            if hasattr(eng, "invalidate_live_session"):
                eng.invalidate_live_session(reason="Game Keybind Saved")

        return {"success": True, "keybinds": profile["keybinds"]}



    def delete_game_keybind(self, game_id: str, phrase: str) -> dict:

        """Removes a voice macro from a game profile."""

        profile = self.game_mgr.get_profile(game_id)

        if profile and phrase in profile.get("keybinds", {}):

            del profile["keybinds"][phrase]

            self.game_mgr._save_profiles(self.game_mgr.data, target_game_id=game_id)
            eng = getattr(self, "_engine", None) or getattr(self, "engine", None)
            if eng is not None:
                eng._reset_context_flag = True
                if hasattr(eng, "invalidate_live_session"):
                    eng.invalidate_live_session(reason="Game Keybind Deleted")

            return {"success": True, "keybinds": profile["keybinds"]}

        return {"success": False, "error": "Binding not found"}

    def save_third_party_keybind(
        self,
        game_id: str,
        phrase: str,
        key: str,
        modifiers: list,
        description: str = "",
        app: str = "Global",
    ) -> dict:
        """Adds or updates a private 3rd-party app keybind on a game profile."""
        res = self.game_mgr.set_third_party_keybind(
            game_id=game_id,
            phrase=phrase,
            key=key,
            modifiers=modifiers,
            description=description,
            app=app,
            source="manual",
        )
        if res.get("success"):
            eng = getattr(self, "_engine", None) or getattr(self, "engine", None)
            if eng is not None:
                eng._reset_context_flag = True
                if hasattr(eng, "invalidate_live_session"):
                    eng.invalidate_live_session(reason="3rd-Party Keybind Saved")
        return res

    def delete_third_party_keybind(self, game_id: str, phrase: str) -> dict:
        """Removes a private 3rd-party app keybind from a game profile."""
        res = self.game_mgr.delete_third_party_keybind(game_id=game_id, phrase=phrase)
        if res.get("success"):
            eng = getattr(self, "_engine", None) or getattr(self, "engine", None)
            if eng is not None:
                eng._reset_context_flag = True
                if hasattr(eng, "invalidate_live_session"):
                    eng.invalidate_live_session(reason="3rd-Party Keybind Deleted")
        return res

    def list_vision_capture_windows(self, game_id: str = "", scope: str = "game") -> dict:
        """Lists visible desktop windows and suggests the default target window for Vision capture."""
        from core.vision_keybinds import list_visible_windows, pick_default_window_hwnd

        windows = list_visible_windows()
        gid = str(game_id or (self.game_mgr.data.get("active_profile") if getattr(self, "game_mgr", None) else "") or "").strip()
        prof = self.game_mgr.get_profile(gid) if (gid and getattr(self, "game_mgr", None)) else None
        default_hwnd = pick_default_window_hwnd(windows, scope=scope, profile=prof)
        return {"success": True, "windows": windows, "default_hwnd": default_hwnd}

    def capture_and_extract_keybinds(
        self,
        game_id: str,
        scope: str = "game",
        hwnd: int = 0,
        delay_sec: float = 0.0,
    ) -> dict:
        """
        Captures a screenshot of the selected window (or foreground after delay) and runs
        Gemini Vision keybind extraction + smart-merge diff classification without saving to disk.
        """
        from core.vision_keybinds import (
            capture_target_window_jpeg,
            classify_vision_keybinds,
            extract_keybinds_from_image,
        )
        from core.model_discovery import get_configured_game_model

        gid = str(game_id or (self.game_mgr.data.get("active_profile") if getattr(self, "game_mgr", None) else "") or "").strip()
        profile = self.game_mgr.get_profile(gid) if (gid and getattr(self, "game_mgr", None)) else None
        if not profile:
            return {"success": False, "error": "Active game profile not found.", "rows": []}

        eng = getattr(self, "_engine", None) or getattr(self, "engine", None)
        client = (getattr(eng, "genai_client", None) or getattr(eng, "client", None)) if eng is not None else None
        cfg = self.get_raw_config() if hasattr(self, "get_raw_config") else (getattr(self, "_config", None) or {})
        if client is None:
            api_key = str((cfg.get("api_key") if isinstance(cfg, dict) else "") or os.getenv("GEMINI_API_KEY", "")).strip()
            if api_key:
                try:
                    from google import genai
                    client = genai.Client(api_key=api_key)
                except Exception as exc:
                    logger.warning("[VISION_KEYBINDS] Could not initialize GenAI client: %s", exc)

        if client is None:
            return {
                "success": False,
                "error": "Gemini API key not configured. Add your Gemini API key in Settings or start Soleneth.",
                "rows": [],
            }

        try:
            base_m, _lvl = get_configured_game_model(cfg if isinstance(cfg, dict) else None, prefer_fast=True)
            model_ep = base_m or "gemini-3.8-flash"
        except Exception:
            model_ep = "gemini-3.8-flash"

        try:
            img_bytes, capture_meta = capture_target_window_jpeg(hwnd=int(hwnd or 0), delay_sec=float(delay_sec or 0.0))
        except Exception as exc:
            return {"success": False, "error": f"Screen capture failed: {exc}", "rows": []}

        is_tp = str(scope or "game").strip().lower() == "third_party"
        context_hint = (
            f"3rd-party trainer/companion hotkeys for {profile.get('display_name', gid)}"
            if is_tp
            else f"In-game controls/keybindings for {profile.get('display_name', gid)}"
        )
        extracted = extract_keybinds_from_image(
            img_bytes=img_bytes,
            genai_client=client,
            model_endpoint=model_ep,
            context_hint=context_hint,
        )
        if not extracted.get("success"):
            return {"success": False, "error": extracted.get("error", "Extraction failed."), "rows": []}

        existing_map = (
            profile.get("third_party_keybinds", {})
            if is_tp
            else profile.get("keybinds", {})
        )
        rows = classify_vision_keybinds(extracted.get("keybinds", []), existing_map)
        return {
            "success": True,
            "scope": "third_party" if is_tp else "game",
            "rows": rows,
            "count": len(rows),
            "capture_meta": capture_meta,
        }

    def import_vision_keybinds(self, game_id: str, scope: str = "game", rows: Optional[list] = None) -> dict:
        """Applies user-approved Vision keybind rows (Smart Merge) into private game profile storage."""
        res = self.game_mgr.import_keybinds_smart_merge(
            game_id=game_id,
            scope=scope,
            rows=rows if isinstance(rows, list) else [],
        )
        if res.get("success"):
            eng = getattr(self, "_engine", None) or getattr(self, "engine", None)
            if eng is not None:
                eng._reset_context_flag = True
                if hasattr(eng, "invalidate_live_session"):
                    eng.invalidate_live_session(reason="Vision Keybinds Imported")
        return res

    def get_game_callsign(self, game_id: Optional[str] = None) -> dict:
        """Returns the configured player callsign(s) and multi-character mode for a game profile."""
        gid = game_id or self.game_mgr.data.get("active_profile", "")
        callsign = self.game_mgr.get_callsign(gid) if gid else ""
        multi = self.game_mgr.get_multiple_main_characters(gid) if gid else False
        return {"success": True, "game_id": gid, "callsign": callsign, "multiple_main_characters": multi}

    def set_game_callsign(self, game_id: str, callsign: str) -> dict:
        """Updates the player callsign(s) for a game profile (supports ';' separated list or blank)."""
        ok = self.game_mgr.set_callsign(game_id, callsign)
        if not ok:
            return {"success": False, "error": f"Game profile '{game_id}' not found."}
        saved = self.game_mgr.get_callsign(game_id)
        eng = getattr(self, "_engine", None) or getattr(self, "engine", None)
        if eng is not None:
            eng._reset_context_flag = True
            if hasattr(eng, "invalidate_live_session"):
                eng.invalidate_live_session(reason=f"Game Callsign Updated ({game_id})")
        return {"success": True, "game_id": game_id, "callsign": saved}

    def get_game_copilot_vibe(self, game_id: Optional[str] = None) -> dict:
        """Returns the co-pilot vibe preset and custom free-text personality for a game profile."""
        gid = game_id or self.game_mgr.data.get("active_profile", "")
        if not gid:
            return {"success": False, "error": "No active game profile."}
        info = self.game_mgr.get_copilot_vibe(gid)
        return {"success": True, "game_id": gid, **info}

    def set_game_copilot_vibe(self, game_id: str, vibe: str = "witty", custom_personality: Optional[str] = None) -> dict:
        """Updates the per-game co-pilot vibe preset and unrestricted free-text personality."""
        res = self.game_mgr.set_copilot_vibe(game_id, vibe=vibe, custom_personality=custom_personality)
        if res.get("success"):
            eng = getattr(self, "_engine", None) or getattr(self, "engine", None)
            if eng is not None:
                eng._reset_context_flag = True
                if hasattr(eng, "invalidate_live_session"):
                    eng.invalidate_live_session(reason="Co-Pilot Personality Updated")
        return res

    def set_game_multiple_characters(self, game_id: str, enabled: Any) -> dict:
        """Toggles vision-matched multiple main character callsign mode for a game profile."""
        if isinstance(enabled, str):
            enabled_bool = enabled.lower() not in ("false", "0", "off", "")
        else:
            enabled_bool = bool(enabled)
        ok = self.game_mgr.set_multiple_main_characters(game_id, enabled_bool)
        if not ok:
            return {"success": False, "error": f"Game profile '{game_id}' not found."}
        eng = getattr(self, "_engine", None) or getattr(self, "engine", None)
        if eng is not None:
            eng._reset_context_flag = True
            if hasattr(eng, "invalidate_live_session"):
                eng.invalidate_live_session(reason=f"Game Multiple Main Characters Updated ({game_id})")
        return {"success": True, "game_id": game_id, "multiple_main_characters": enabled_bool}



    def update_game_scratchpad(self, game_id: str, scratchpad_text: str) -> dict:

        """Saves freeform or structured game notes to the profile."""

        profile = self.game_mgr.get_profile(game_id)

        if profile:

            profile["scratchpad_raw"] = scratchpad_text

            self.game_mgr._save_profiles(self.game_mgr.data)

            return {"success": True}

        return {"success": False, "error": "Profile not found"}



    def get_copilot_log(self, game_id: Optional[str] = None) -> dict:

        """Returns the Co-Pilot intel and milestone observations for the specified or active game."""

        gid = game_id or self.game_mgr.data.get("active_profile", "")

        entries = self.game_mgr.get_copilot_log(gid) if gid else []

        return {"success": True, "game_id": gid, "entries": entries}



    def clear_copilot_log(self, game_id: Optional[str] = None) -> dict:

        """Clears all Co-Pilot observations for the specified or active game."""

        gid = game_id or self.game_mgr.data.get("active_profile", "")

        success = self.game_mgr.clear_copilot_log(gid) if gid else False

        return {"success": success, "game_id": gid}



    def delete_copilot_log_entry(self, game_id: str, entry_id: str) -> dict:

        """Deletes a single Co-Pilot observation by ID."""

        gid = game_id or self.game_mgr.data.get("active_profile", "")

        success = self.game_mgr.delete_copilot_log_entry(gid, entry_id)

        return {"success": success}



    def add_copilot_log_entry(self, game_id: str, summary: str, category: str = "intel", location: str = "") -> dict:

        """Adds an entry to the Co-Pilot observation log."""

        gid = game_id or self.game_mgr.data.get("active_profile", "")

        return self.game_mgr.add_copilot_log_entry(gid, summary=summary, category=category, location=location)



    def get_guidance_level(self, game_id: Optional[str] = None) -> dict:

        """Returns the current guidance level for the game (companion, tactical, walkthrough)."""

        level = self.game_mgr.get_guidance_level(game_id)

        return {"success": True, "guidance_level": level}



    def set_guidance_level(self, game_id: str, level: str) -> dict:

        """Sets the guidance level for the game and triggers session prompt rotation if needed."""

        res = self.game_mgr.set_guidance_level(game_id, level)

        if res.get("success"):

            eng = getattr(self, "_engine", None) or getattr(self, "engine", None)
            if eng is not None:
                if hasattr(eng, "_reset_context_flag"):
                    eng._reset_context_flag = True
                if hasattr(eng, "_frozen_economy_sys_inst"):
                    eng._frozen_economy_sys_inst = ""

        return res



    def get_navigation_mode(self, game_id: Optional[str] = None) -> dict:

        """Returns the current map navigation mode for the game (controller, co_pilot_spotter, search_bar, mouse_keyboard)."""

        mode = self.game_mgr.get_navigation_mode(game_id)

        return {"success": True, "navigation_mode": mode}



    def set_navigation_mode(self, game_id: str, mode: str) -> dict:

        """Sets the map navigation mode for the game and triggers session prompt rotation if needed."""

        res = self.game_mgr.set_navigation_mode(game_id, mode)

        if res.get("success"):

            eng = getattr(self, "_engine", None) or getattr(self, "engine", None)
            if eng is not None:
                if hasattr(eng, "_reset_context_flag"):
                    eng._reset_context_flag = True
                if hasattr(eng, "_frozen_economy_sys_inst"):
                    eng._frozen_economy_sys_inst = ""

        return res



    def toggle_game_fps_monitoring(self, game_id: str, enabled: Any) -> dict:

        """Toggles FPS monitoring for a specific game profile and updates background watcher."""

        logger.info(f"[HARDWARE] toggle_game_fps_monitoring called for game_id='{game_id}' with enabled={enabled}")

        prof = self.game_mgr.get_profile(game_id)

        alt_id = ""

        if not prof:

            alt_id = game_id.replace("_64", "") if "_64" in game_id else f"{game_id}_64"

            prof = self.game_mgr.get_profile(alt_id)

            if prof:

                game_id = alt_id

            else:

                logger.warning(f"[HARDWARE] Game profile '{game_id}' not found.")

                return {"status": "error", "success": False, "message": f"Profile '{game_id}' not found."}



        if isinstance(enabled, str):

            enabled_bool = enabled.lower() not in ("false", "0", "off", "")

        else:

            enabled_bool = bool(enabled)



        prof["fps_monitoring"] = enabled_bool
        if os.environ.get("SOLENETH_TESTING") == "1":
            return {"status": "success", "success": True, "game_id": game_id, "fps_monitoring": enabled_bool}

        if hasattr(self.game_mgr, "save_profile"):

            self.game_mgr.save_profile(game_id)

        if hasattr(self.game_mgr, "save_profiles"):

            self.game_mgr.save_profiles()



        # Direct file sync for individual game JSON in data/games/

        try:

            from core.paths import get_user_data_dir
            games_dir = getattr(self.game_mgr, "games_dir", None) or os.path.join(getattr(self.game_mgr, "base_dir", get_user_data_dir()), "data", "games")

            gpath = os.path.join(games_dir, f"{game_id}.json")

            if os.path.exists(gpath):

                with open(gpath, "r", encoding="utf-8") as f:

                    file_data = json.load(f)

                file_data["fps_monitoring"] = enabled_bool

                with open(gpath, "w", encoding="utf-8") as f:

                    json.dump(file_data, f, indent=2)

        except Exception as e:

            logger.debug(f"[HARDWARE] Non-fatal error syncing individual profile JSON: {e}")



        try:

            from core.paths import get_user_data_dir
            profiles_json = os.path.join(getattr(self.game_mgr, "base_dir", get_user_data_dir()), "data", "games_profiles.json")

            if os.path.exists(profiles_json):

                with open(profiles_json, "r", encoding="utf-8") as f:

                    all_profs = json.load(f)

                if game_id in all_profs:

                    all_profs[game_id]["fps_monitoring"] = enabled_bool

                    with open(profiles_json, "w", encoding="utf-8") as f:

                        json.dump(all_profs, f, indent=2)

        except Exception as e:

            logger.debug(f"[HARDWARE] Non-fatal error syncing games_profiles.json: {e}")



        active_id = self.game_mgr.data.get("active_profile")

        engine = getattr(self, "engine", None) or getattr(self, "_engine", None)

        if (active_id == game_id or (alt_id and active_id == alt_id)) and hasattr(engine, "hardware_service") and engine.hardware_service:
            raw_exe = prof.get("executable") or prof.get("process_name") or f"{game_id}.exe"
            exe_name = os.path.basename(raw_exe)
            is_running = self.game_mgr.is_game_running(game_id)
            if enabled_bool and is_running and hasattr(engine.hardware_service, "start_fps_monitoring_sync"):
                engine.hardware_service.start_fps_monitoring_sync(exe_name)
            elif not enabled_bool and hasattr(engine.hardware_service, "stop_fps_monitoring_sync"):
                engine.hardware_service.stop_fps_monitoring_sync()

        try:
            self._on_engine_event("game_mode_changed", self.get_game_mode())
        except Exception:
            pass

        logger.info(f"[HARDWARE] Successfully updated fps_monitoring={enabled_bool} for '{game_id}'.")

        return {"status": "success", "success": True, "game_id": game_id, "fps_monitoring": enabled_bool}



    def get_game_fps_monitoring(self, game_id: str) -> dict:

        """Returns the current FPS monitoring status for the given game profile."""

        prof = self.game_mgr.get_profile(game_id)

        if not prof:

            return {"status": "error", "message": f"Profile '{game_id}' not found."}

        return {"status": "success", "game_id": game_id, "fps_monitoring": bool(prof.get("fps_monitoring", True))}

    def toggle_game_telemetry(self, game_id: str, enabled: Any) -> dict:
        """Toggles real-time game telemetry co-pilot monitoring for a specific game."""
        logger.info(f"[TELEMETRY] toggle_game_telemetry called for game_id='{game_id}' with enabled={enabled}")
        if isinstance(enabled, str):
            enabled_bool = enabled.lower() not in ("false", "0", "off", "")
        else:
            enabled_bool = bool(enabled)

        prof = self.game_mgr.get_profile(game_id)
        if not prof and game_id:
            alt_id = game_id.replace("_64", "") if "_64" in game_id else f"{game_id}_64"
            prof = self.game_mgr.get_profile(alt_id)
            if prof:
                game_id = alt_id

        if prof is not None:
            prof["telemetry_enabled"] = enabled_bool
            if os.environ.get("SOLENETH_TESTING") != "1":
                if hasattr(self.game_mgr, "save_profile"):
                    self.game_mgr.save_profile(game_id)
                if hasattr(self.game_mgr, "save_profiles"):
                    self.game_mgr.save_profiles()

        engine = getattr(self, "_engine", None) or getattr(self, "engine", None)
        telemetry_svc = getattr(engine, "telemetry_service", None) if engine else None
        if telemetry_svc is None:
            if not hasattr(self, "_telemetry_service") or self._telemetry_service is None:
                from core.telemetry.telemetry_service import TelemetryService
                cb = getattr(engine, "inject_tactical_alert", None) if engine else None
                self._telemetry_service = TelemetryService(on_copilot_trigger=cb)
            telemetry_svc = self._telemetry_service

        loop = getattr(engine, "_loop", None) or getattr(self, "_loop", None)
        telemetry_svc.set_enabled(game_id, enabled_bool, loop=loop, profile_override=prof)

        return {
            "status": "success",
            "success": True,
            "game_id": game_id,
            "telemetry_enabled": enabled_bool,
        }

    def set_game_input_mode(self, game_id: str, input_mode: str) -> dict:
        """Sets per-game input safety mode ('autonomous' or 'spotter_only')."""
        res = self.game_mgr.set_input_mode(game_id, input_mode)
        if res.get("success"):
            eng = getattr(self, "_engine", None) or getattr(self, "engine", None)
            if eng is not None:
                eng._reset_context_flag = True
        return res

    def set_game_hud_preference(self, game_id: str, hud_pref: str) -> dict:
        """Sets per-game HUD tier preference ('default', 'none', 'dot', 'mini', 'normal', 'max')."""
        res = self.game_mgr.set_hud_preference(game_id, hud_pref)
        if res.get("success"):
            try:
                is_running = bool(self.game_mgr.is_game_running(game_id))
                if is_running:
                    self._apply_game_hud_preference(game_id=game_id, is_running=True)
            except Exception:
                pass
        return res

    def _sync_telemetry_profile_override(self, game_id: str) -> None:
        """Refreshes active telemetry service profile override after profile edits."""
        eng = getattr(self, "_engine", None) or getattr(self, "engine", None)
        tel = getattr(eng, "telemetry_service", None) if eng else getattr(self, "_telemetry_service", None)
        prof = self.game_mgr.get_profile(game_id)
        norm_gid = (game_id or "").strip().lower().replace(" ", "_")
        if tel is not None and tel.enabled and tel.active_game_id == norm_gid:
            tel._profile_override = prof

    def set_game_suppress_alerts(self, game_id: str, processes_csv: Any) -> dict:
        """Sets 3rd-party companion processes (e.g. EDCoPilot.exe) that suppress duplicate voice alerts."""
        res = self.game_mgr.set_suppress_alerts(game_id, processes_csv)
        if res.get("success"):
            self._sync_telemetry_profile_override(game_id)
        return res

    def browse_companion_executable(self) -> dict:
        """Opens a native Windows file picker for selecting a 3rd-party companion program executable."""
        selected_path = self._open_native_file_dialog("Select 3rd-Party Companion Program")
        if selected_path:
            file_name = os.path.basename(selected_path)
            base_name = os.path.splitext(file_name)[0]
            cleaned = re.sub(r'([a-z])([A-Z0-9])', r'\1 \2', base_name)
            cleaned = cleaned.replace('_', ' ').replace('-', ' ').strip()
            suggested_name = cleaned.title() if cleaned else base_name
            return {
                "success": True,
                "file_path": selected_path,
                "file_name": file_name,
                "suggested_name": suggested_name,
                "directory": os.path.dirname(selected_path),
            }
        return {"success": False, "cancelled": True}

    def get_game_companion_apps(self, game_id: str) -> dict:
        """Returns linked 3rd-party companion apps for `game_id` with live running status."""
        if not game_id:
            return {"success": False, "apps": [], "error": "No game_id specified."}
        apps = self.game_mgr.get_companion_apps_with_status(game_id)
        return {"success": True, "game_id": game_id, "apps": apps}

    @staticmethod
    def _is_elite_dangerous_game(game_id: Optional[str], profile: Optional[Dict[str, Any]] = None) -> bool:
        try:
            from core.game_extensions import load_bundled_submodule
            mod = load_bundled_submodule("elite_dangerous", "plotter")
            if mod is not None and hasattr(mod, "is_elite_dangerous_game"):
                return bool(mod.is_elite_dangerous_game(game_id or "", profile))
        except Exception:
            pass
        return False

    def add_game_companion_app(
        self,
        game_id: str,
        name: str,
        executable_or_path: str = "",
        purpose: str = "",
        mute_soleneth_alerts: bool = False,
        prompt_to_launch: bool = True,
        quiet_when_running: bool = False,
        syncs_eddn: bool = False,
        keep_game_focused: bool = True,
    ) -> dict:
        """Links a 3rd-party companion program to a game profile."""
        res = self.game_mgr.add_companion_app(
            game_id=game_id,
            name=name,
            executable_or_path=executable_or_path,
            purpose=purpose,
            mute_soleneth_alerts=bool(mute_soleneth_alerts),
            prompt_to_launch=bool(prompt_to_launch),
            quiet_when_running=bool(quiet_when_running),
            syncs_eddn=bool(syncs_eddn),
            keep_game_focused=bool(keep_game_focused),
        )
        if res.get("success"):
            self._sync_telemetry_profile_override(game_id)
            eng = getattr(self, "_engine", None) or getattr(self, "engine", None)
            if eng is not None:
                eng._reset_context_flag = True
            if self._is_elite_dangerous_game(game_id, self.game_mgr.get_profile(game_id)):
                res["eddn_status"] = self.game_mgr.get_eddn_settings(game_id)
        return res

    def update_game_companion_app(self, game_id: str, app_id: str, updates: dict) -> dict:
        """Updates a linked 3rd-party companion program (mute toggle, proactive launch toggle, etc.)."""
        res = self.game_mgr.update_companion_app(game_id, app_id, updates if isinstance(updates, dict) else {})
        if res.get("success"):
            self._sync_telemetry_profile_override(game_id)
            eng = getattr(self, "_engine", None) or getattr(self, "engine", None)
            if eng is not None:
                eng._reset_context_flag = True
            if self._is_elite_dangerous_game(game_id, self.game_mgr.get_profile(game_id)):
                res["eddn_status"] = self.game_mgr.get_eddn_settings(game_id)
        return res

    def remove_game_companion_app(self, game_id: str, app_id: str) -> dict:
        """Removes a linked 3rd-party companion program from a game profile."""
        res = self.game_mgr.remove_companion_app(game_id, app_id)
        if res.get("success"):
            self._sync_telemetry_profile_override(game_id)
            eng = getattr(self, "_engine", None) or getattr(self, "engine", None)
            if eng is not None:
                eng._reset_context_flag = True
            if self._is_elite_dangerous_game(game_id, self.game_mgr.get_profile(game_id)):
                res["eddn_status"] = self.game_mgr.get_eddn_settings(game_id)
        return res

    def launch_game_companion_app(self, game_id: str, app_id_or_name: str) -> dict:
        """Starts a linked 3rd-party companion program directly from the Games tab."""
        return self.game_mgr.launch_companion_app(app_id_or_name, game_id=game_id)

    # --- Elite Dangerous Plotter & EDDN Sync Bridge API ---

    def _sync_ed_plotter_state_from_adapter(self) -> None:
        adapter = getattr(self.game_mgr, "active_telemetry_adapter", None) or getattr(self.game_mgr, "ed_watcher", None)
        if adapter and hasattr(adapter, "get_state"):
            gid = getattr(adapter, "game_id", "")
            prof = self.game_mgr.get_profile(gid) if gid else None
            if self._is_elite_dangerous_game(gid, prof) and getattr(self.game_mgr, "ed_plotter", None):
                try:
                    self.game_mgr.ed_plotter.sync_telemetry_from_state(adapter.get_state())
                except Exception:
                    pass

    def get_ed_plotter_state(self) -> dict:
        """Returns Elite Dangerous Plotter routes, telemetry header, UI accordion/filter state, and Plot Next Hop bind."""
        if not getattr(self.game_mgr, "ed_plotter", None):
            return {"success": False, "error": "Elite Plotter unavailable."}
        self._sync_ed_plotter_state_from_adapter()
        snap = self.game_mgr.ed_plotter.get_snapshot()
        gid = str(self.game_mgr.data.get("active_profile") or "").strip()
        next_hop_bind = self.game_mgr.get_plotter_next_hop_bind(gid) if (gid and hasattr(self.game_mgr, "get_plotter_next_hop_bind")) else {}
        ext_extras: Dict[str, Any] = {}
        try:
            ext = self._get_active_extension_for_game(gid) if gid else None
            if ext is not None and hasattr(ext, "enrich_panel_telemetry"):
                enriched = ext.enrich_panel_telemetry(gid, dict(snap.get("telemetry") or {}), game_manager=self.game_mgr)
                if isinstance(enriched, dict):
                    if "user_nav_route" in enriched:
                        ext_extras["user_nav_route"] = enriched["user_nav_route"]
                    if "has_carrier_poi" in enriched:
                        ext_extras["has_carrier_poi"] = bool(enriched["has_carrier_poi"])
                    bgs_pp = enriched.get("bgs_powerplay")
                    if isinstance(bgs_pp, dict) and isinstance(bgs_pp.get("pledge"), dict):
                        pledged = str(bgs_pp["pledge"].get("power") or "").strip()
                        if pledged:
                            ext_extras["pledged_power"] = pledged
                    snap_tel = snap.get("telemetry") if isinstance(snap.get("telemetry"), dict) else {}
                    if ext_extras.get("pledged_power"):
                        snap_tel["pledged_power"] = ext_extras["pledged_power"]
                    for jr_key in ("current_jump_range", "laden_jump_range", "max_jump_range"):
                        if enriched.get(jr_key) is not None and float(enriched.get(jr_key) or 0) > 0:
                            snap_tel[jr_key] = float(enriched[jr_key])
                            ext_extras[jr_key] = float(enriched[jr_key])
                    snap["telemetry"] = snap_tel
        except Exception:
            pass
        return {"success": True, **snap, "next_hop_bind": next_hop_bind, **ext_extras}

    def _sync_plotter_next_hop_hotkey(self, game_id: str = "") -> None:
        eng = getattr(self, "_engine", None) or getattr(self, "engine", None)
        hm = getattr(eng, "hotkey_manager", None) if eng else None
        if hm is None or not hasattr(hm, "set_plotter_next_hop_binding"):
            return
        gid = str(game_id or (self.game_mgr.data.get("active_profile") if getattr(self, "game_mgr", None) else "") or "").strip()
        bind = (
            self.game_mgr.get_plotter_next_hop_bind(gid)
            if (gid and getattr(self, "game_mgr", None) and hasattr(self.game_mgr, "get_plotter_next_hop_bind"))
            else {}
        )
        hm.set_plotter_next_hop_binding(
            hotkey=str(bind.get("hotkey") or ""),
            vk=bind.get("vk"),
            modifiers=bind.get("modifiers") or [],
            display=str(bind.get("display") or ""),
            controller_binding=str(bind.get("controller_binding") or ""),
            controller_display=str(bind.get("controller_display") or ""),
        )

    def _on_plotter_next_hop_hotkey(self) -> None:
        if not getattr(self, "game_mgr", None) or not self.game_mgr.is_game_mode_active():
            return
        if not getattr(self.game_mgr, "ed_plotter", None):
            return
        res = self.ed_plotter_plot_next_hop(async_run=True)
        msg = res.get("message") or ("Plotting next hop..." if res.get("ok") else "No active plotter route.")
        self._on_engine_event("chat_event", {"type": "system", "content": f"🗺️ [Route Plotter] {msg}", "source": "system"})

    def set_ed_plotter_next_hop_hotkey(
        self,
        game_id: str,
        hotkey: str = "",
        vk: Optional[int] = None,
        modifiers: Optional[list] = None,
        display: str = "",
    ) -> dict:
        if not getattr(self, "game_mgr", None):
            return {"success": False, "error": "GameManager unavailable."}
        gid = str(game_id or self.game_mgr.data.get("active_profile") or "").strip()
        if not gid:
            return {"success": False, "error": "No active game profile."}
        parsed_vk = vk
        parsed_mods = list(modifiers or [])
        if hotkey and parsed_vk in (None, "", 0):
            try:
                from core.hotkey_manager import parse_keybind_string
                parsed_vk, parsed_mods = parse_keybind_string(hotkey)
            except Exception:
                pass
        res = self.game_mgr.set_plotter_next_hop_bind(
            gid,
            hotkey=hotkey,
            vk=parsed_vk,
            modifiers=parsed_mods,
            display=display or hotkey,
        )
        if res.get("success"):
            self._sync_plotter_next_hop_hotkey(gid)
        return res

    def capture_ed_plotter_next_hop_controller(self, timeout_sec: float = 10.0, game_id: str = "") -> dict:
        if isinstance(timeout_sec, str) and not game_id:
            game_id = timeout_sec
            timeout_sec = 10.0
        cap = self.capture_ptt_controller_button(timeout_sec=float(timeout_sec or 10.0))
        if isinstance(cap, dict) and cap.get("success") and cap.get("binding"):
            gid = str(game_id or (self.game_mgr.data.get("active_profile") if getattr(self, "game_mgr", None) else "") or "").strip()
            if not gid:
                return {"success": False, "error": "No active game profile."}
            binding = str(cap["binding"]).strip()
            display = str(cap.get("display") or binding).strip()
            save_res = self.game_mgr.set_plotter_next_hop_bind(
                gid,
                controller_binding=binding,
                controller_display=display,
            )
            if save_res.get("success"):
                self._sync_plotter_next_hop_hotkey(gid)
            return {**cap, **save_res}
        return cap

    def clear_ed_plotter_next_hop_bind(self, game_id: str = "", kind: str = "all") -> dict:
        if not getattr(self, "game_mgr", None):
            return {"success": False, "error": "GameManager unavailable."}
        gid = str(game_id or self.game_mgr.data.get("active_profile") or "").strip()
        if not gid:
            return {"success": False, "error": "No active game profile."}
        k = str(kind or "all").strip().lower()
        kwargs: Dict[str, Any] = {}
        if k in ("key", "hotkey", "all"):
            kwargs["hotkey"] = ""
            kwargs["vk"] = None
            kwargs["modifiers"] = []
            kwargs["display"] = ""
        if k in ("controller", "gamepad", "all"):
            kwargs["controller_binding"] = ""
            kwargs["controller_display"] = ""
        res = self.game_mgr.set_plotter_next_hop_bind(gid, **kwargs)
        if res.get("success"):
            self._sync_plotter_next_hop_hotkey(gid)
        return res

    def ed_plotter_copy_next_hop(self, route_type: str = "") -> dict:
        self._sync_ed_plotter_state_from_adapter()
        return self.game_mgr.ed_plotter.copy_next_hop(route_type or None)

    def ed_plotter_copy_system(self, system_name: str) -> dict:
        return self.game_mgr.ed_plotter.copy_system_name(system_name)

    def ed_plotter_skip_hop(self, route_type: str = "") -> dict:
        self._sync_ed_plotter_state_from_adapter()
        res = self.game_mgr.ed_plotter.skip_hop(route_type or None)
        self._broadcast_companion_plotter()
        return res

    def ed_plotter_clear_route(self, route_type: str = "") -> dict:
        res = self.game_mgr.ed_plotter.clear_route(route_type or None)
        self._broadcast_companion_plotter()
        return res

    def ed_plotter_set_active_route(self, route_type: str = "") -> dict:
        self._sync_ed_plotter_state_from_adapter()
        res = self.game_mgr.ed_plotter.set_active_route(route_type or None)
        self._broadcast_companion_plotter()
        return res

    def ed_plotter_set_section_collapsed(self, section: str, collapsed: bool) -> dict:
        return self.game_mgr.ed_plotter.set_section_collapsed(section, bool(collapsed))

    def ed_plotter_set_cargo_filter(self, facility_filter: str) -> dict:
        self._sync_ed_plotter_state_from_adapter()
        res = self.game_mgr.ed_plotter.set_cargo_facility_filter(facility_filter, replot=True)
        self._broadcast_companion_plotter()
        return res

    def ed_plotter_set_xeno_high_payout(self, enabled: bool) -> dict:
        res = self.game_mgr.ed_plotter.set_xeno_high_payout_only(bool(enabled))
        self._broadcast_companion_plotter()
        return res

    def ed_plotter_import_spansh_neutron(self, filename: str, raw_text: str) -> dict:
        self._sync_ed_plotter_state_from_adapter()
        res = self.game_mgr.ed_plotter.import_spansh_neutron_route(
            raw_text=str(raw_text or ""),
            filename=str(filename or ""),
            set_active=True,
        )
        self._broadcast_companion_plotter()
        return res

    def get_ed_eddn_status(self, game_id: str) -> dict:
        return self.game_mgr.get_eddn_settings(game_id)

    def set_ed_eddn_sync(self, game_id: str, enabled: bool) -> dict:
        return self.game_mgr.set_eddn_sync_enabled(game_id, bool(enabled))

    def set_ed_eddn_delay_exobio(self, game_id: str, delayed: bool) -> dict:
        return self.game_mgr.set_eddn_delay_exobio(game_id, bool(delayed))

    def list_installed_game_modules(self) -> dict:
        """Returns metadata for all installed bundled + user Game Modules."""
        from core.game_modules import list_unique_game_modules
        return {"success": True, "modules": list_unique_game_modules()}

    def get_game_module_status(self, game_id: str = "") -> dict:
        """Reports whether a game already has a bundled or user-override `.solenethmodule.json`."""
        from core.game_modules import get_module_for_game, get_user_modules_dir
        gid = str(game_id or self.game_mgr.data.get("active_profile", "")).strip()
        prof = self.game_mgr.get_profile(gid) if gid else None
        mod = get_module_for_game(gid, profile=prof) if gid else None
        if not isinstance(mod, dict):
            return {
                "success": True,
                "has_module": False,
                "is_user_module": False,
                "is_bundled": False,
                "module_id": "",
                "source_path": "",
            }
        src = str(mod.get("_source_path") or "")
        user_dir = os.path.normcase(os.path.realpath(get_user_modules_dir()))
        src_norm = os.path.normcase(os.path.realpath(src)) if src else ""
        is_user = bool(src_norm and src_norm.startswith(user_dir))
        return {
            "success": True,
            "has_module": True,
            "is_user_module": is_user,
            "is_bundled": not is_user,
            "module_id": str(mod.get("module_id") or ""),
            "display_name": str(mod.get("display_name") or gid),
            "source_path": src,
        }

    def get_game_module_ai_prompt(self, game_id: str = "") -> dict:
        """Returns a ready-to-paste LLM prompt for generating a valid `.solenethmodule.json` for a game."""
        from core.game_modules import build_module_authoring_prompt
        target_name = ""
        gid = str(game_id or self.game_mgr.data.get("active_profile", "")).strip()
        if gid:
            prof = self.game_mgr.get_profile(gid)
            if isinstance(prof, dict):
                target_name = str(prof.get("display_name") or "").strip()
        prompt_text = build_module_authoring_prompt(target_name)
        return {
            "success": True,
            "game_name": target_name or "your game",
            "prompt": prompt_text,
        }

    def import_game_module_json(self, raw_json: Any) -> dict:
        """Imports a declarative `.solenethmodule.json` string or dict and assimilates it."""
        from core.game_modules import import_game_module
        return import_game_module(raw_json, game_manager=self.game_mgr)

    def _reload_game_extension_tools(self) -> None:
        eng = getattr(self, "_engine", None) or getattr(self, "engine", None)
        if eng is None:
            return
        try:
            ge = getattr(eng, "game_engine", None)
            disp = getattr(eng, "dispatcher", None)
            if ge and disp and hasattr(ge, "register_tools"):
                ge.register_tools(disp)
            eng._reset_context_flag = True
        except Exception as exc:
            logger.debug(f"[GAME EXTENSIONS] Hot-reload warning: {exc}")

    def list_game_extensions(self) -> dict:
        """Lists installed Official Signed and Tier 2 Community/Modified `.py` game extensions."""
        from core.game_extensions import list_all_game_extensions
        return {"success": True, "extensions": list_all_game_extensions()}

    def import_game_extension_dialog(self, game_id: str = "") -> dict:
        """Opens a native file picker to import a Tier 2 `.py` community game extension."""
        try:
            import webview
            win = getattr(self, "_window", None)
            if not win:
                return {"success": False, "error": "Main window not available for file picker."}
            selected = win.create_file_dialog(
                webview.OPEN_DIALOG,
                allow_multiple=False,
                file_types=("Python Game Extensions (*.py)", "All files (*.*)"),
            )
            if not selected:
                return {"success": False, "cancelled": True}
            fpath = selected[0] if isinstance(selected, (list, tuple)) else str(selected)
            target_id = str(game_id or self.game_mgr.data.get("active_profile", "")).strip()
            if not target_id:
                target_id = os.path.splitext(os.path.basename(fpath))[0]
            else:
                # Prefer canonical module_id when linked to a declarative game module
                try:
                    from core.game_modules import get_module_for_game
                    prof = self.game_mgr.get_profile(target_id)
                    mod = get_module_for_game(target_id, profile=prof)
                    if isinstance(mod, dict) and mod.get("module_id"):
                        target_id = str(mod["module_id"])
                except Exception:
                    pass
            from core.game_extensions import import_game_extension
            return import_game_extension(target_id, fpath)
        except Exception as exc:
            return {"success": False, "error": f"Extension import failed: {exc}"}

    def trust_game_extension(self, module_id: str, script_name: str = "extension.py") -> dict:
        """Approves a Tier 2 `.py` game extension by recording its SHA-256 hash and hot-reloading tools."""
        from core.game_extensions import trust_game_extension
        res = trust_game_extension(module_id, script_name=script_name)
        if res.get("success"):
            self._reload_game_extension_tools()
        return res

    def revoke_game_extension(self, module_id: str) -> dict:
        """Revokes trust for a Tier 2 `.py` game extension and refreshes active tools."""
        from core.game_extensions import revoke_game_extension
        res = revoke_game_extension(module_id)
        if res.get("success"):
            self._reload_game_extension_tools()
        return res

    def delete_game_extension(self, module_id: str) -> dict:
        """Deletes an installed Tier 2 `.py` game extension and refreshes active tools."""
        from core.game_extensions import delete_game_extension
        res = delete_game_extension(module_id)
        if res.get("success"):
            self._reload_game_extension_tools()
        return res

    def import_game_module_dialog(self) -> dict:
        """Opens a native file picker to import a `.solenethmodule.json` community module."""
        try:
            import webview
            win = getattr(self, "_window", None)
            if not win:
                return {"success": False, "error": "Main window not available for file picker."}
            selected = win.create_file_dialog(
                webview.OPEN_DIALOG,
                allow_multiple=False,
                file_types=("Soleneth Game Modules (*.solenethmodule.json;*.json)", "All files (*.*)"),
            )
            if not selected:
                return {"success": False, "cancelled": True}
            fpath = selected[0] if isinstance(selected, (list, tuple)) else str(selected)
            from core.game_modules import import_game_module
            return import_game_module(fpath, game_manager=self.game_mgr)
        except Exception as e:
            return {"success": False, "error": f"Import dialog failed: {e}"}

    def export_game_module_dialog(self, game_id: str) -> dict:
        """Exports the active game profile as a clean, shareable `.solenethmodule.json` file."""
        from core.game_modules import export_game_module
        exp = export_game_module(game_id, game_manager=self.game_mgr)
        if not exp.get("success"):
            return exp
        try:
            import webview
            win = getattr(self, "_window", None)
            if not win:
                return exp
            default_name = f"{exp['module_id']}.solenethmodule.json"
            dest = win.create_file_dialog(
                webview.SAVE_DIALOG,
                save_filename=default_name,
                file_types=("Soleneth Game Modules (*.solenethmodule.json;*.json)",),
            )
            if not dest:
                return {"success": False, "cancelled": True}
            out_path = dest[0] if isinstance(dest, (list, tuple)) else str(dest)
            with open(out_path, "w", encoding="utf-8") as f:
                json.dump(exp["module"], f, indent=2)
            return {"success": True, "module_id": exp["module_id"], "exported_path": out_path}
        except Exception as e:
            return {"success": False, "error": f"Export dialog failed: {e}"}

    def auto_build_game_module(self, game_id: str) -> dict:
        """
        Auto-detects companion bridges, wiki/universe, and anti-cheat safety to draft a Game Module.
        If Soleneth is not running yet, starts Soleneth automatically so the web-grounded Gemini lookup executes.
        """
        import time as _time
        from core.game_modules import auto_build_game_module as _auto_build
        from core.model_discovery import get_configured_tier2_model

        eng = getattr(self, "_engine", None) or getattr(self, "engine", None)
        started_soleneth = False

        if eng is not None and not getattr(eng, "is_running", False):
            logger.info("[GAME MODULE] Soleneth not running; starting Soleneth before Auto-Build Gemini lookup.")
            try:
                start_res = self.start_assistant()
                if isinstance(start_res, dict) and start_res.get("success"):
                    started_soleneth = True
            except Exception as e:
                logger.warning(f"[GAME MODULE] Could not auto-start Soleneth before Auto-Build: {e}")

        # Resolve (or wait briefly for) the live GenAI client
        client = None
        if eng is not None:
            deadline = _time.monotonic() + (1.5 if started_soleneth else 0.0)
            while True:
                client = getattr(eng, "genai_client", None) or getattr(eng, "client", None)
                if client is not None or _time.monotonic() >= deadline:
                    break
                _time.sleep(0.15)

        cfg = self.get_raw_config() if hasattr(self, "get_raw_config") else {}
        model_ep = get_configured_tier2_model(cfg)[0]
        res = _auto_build(
            game_id=game_id,
            game_manager=self.game_mgr,
            genai_client=client,
            model_endpoint=model_ep,
        )
        if isinstance(res, dict):
            res["started_soleneth"] = started_soleneth
            res["used_gemini_lookup"] = bool(client is not None)
            if started_soleneth:
                notes = list(res.get("notes") or [])
                notes.insert(0, "Started Soleneth to run web-grounded Gemini module lookup.")
                res["notes"] = notes
        return res

    def calibrate_game_hud_bars(
        self,
        game_id: str,
        focus_game: bool = True,
        countdown_sec: float = 3.0,
    ) -> dict:
        """
        One-click Vision HUD bar calibration for the active game's resolution & aspect ratio.
        Automatically starts Soleneth if needed, brings the game window back to the foreground,
        waits a brief countdown (so the player can unpause if needed), captures the HUD,
        and announces completion verbally so you don't have to Alt+Tab back.
        """
        import time as _time
        from core.model_discovery import get_configured_tier2_model
        from core.telemetry.providers.vision_hud_provider import calibrate_and_persist_game_hud

        prof = self.game_mgr.get_profile(game_id)
        if not prof:
            return {"success": False, "error": f"Game profile '{game_id}' not found."}

        eng = getattr(self, "_engine", None) or getattr(self, "engine", None)
        started_soleneth = False
        if eng is not None and not getattr(eng, "is_running", False):
            logger.info("[HUD CALIBRATION] Soleneth not running; starting Soleneth before HUD calibration.")
            try:
                start_res = self.start_assistant()
                if isinstance(start_res, dict) and start_res.get("success"):
                    started_soleneth = True
            except Exception as e:
                logger.warning(f"[HUD CALIBRATION] Could not auto-start Soleneth: {e}")

        client = None
        if eng is not None:
            deadline = _time.monotonic() + (1.5 if started_soleneth else 0.0)
            while True:
                client = getattr(eng, "genai_client", None) or getattr(eng, "client", None)
                if client is not None or _time.monotonic() >= deadline:
                    break
                _time.sleep(0.15)

        if not client:
            return {"success": False, "error": "Gemini client not initialized yet. Check your API key or click Start Soleneth first."}

        cfg = self.get_raw_config() if hasattr(self, "get_raw_config") else {}
        model_ep = get_configured_tier2_model(cfg)[0]
        tel_svc = getattr(eng, "telemetry_service", None) if eng else getattr(self, "_telemetry_service", None)

        res = calibrate_and_persist_game_hud(
            game_id=game_id,
            game_manager=self.game_mgr,
            genai_client=client,
            model_endpoint=model_ep,
            telemetry_service=tel_svc,
            focus_game=bool(focus_game),
            countdown_sec=float(countdown_sec or 0.0),
        )
        res["started_soleneth"] = started_soleneth

        # Speak a brief confirmation while the player is focused back in the game
        if eng is not None and getattr(eng, "is_running", False) and hasattr(eng, "_speak_feedback"):
            eng_loop = getattr(eng, "_loop", None) or getattr(self, "_loop", None)
            if eng_loop and getattr(eng_loop, "is_running", lambda: False)():
                spoken = (
                    f"HUD calibration complete. Locked onto {', '.join(b['name'] for b in res['bars'])}."
                    if res.get("success")
                    else "HUD calibration didn't spot any bars. Make sure you're unpaused in live gameplay and say calibrate my HUD."
                )
                try:
                    asyncio.run_coroutine_threadsafe(eng._speak_feedback(spoken), eng_loop)
                except Exception:
                    pass

        return res

    def check_game_elevation_status(self, game_id: Optional[str] = None) -> dict:
        """Returns Admin/UIPI elevation status for the active or specified game."""
        return self.game_mgr.check_game_elevation(game_id)



    def get_map_controls(self, game_id: Optional[str] = None) -> dict:

        """Returns the configured map controls for the game."""

        gid = game_id or self.game_mgr.data.get("active_profile", "")

        prof = self.game_mgr.get_profile(gid) if gid else None

        controls = prof.get("map_controls", {}) if prof else {}

        return {"success": True, "map_controls": controls}



    def _get_cached_panel_local_profile(self, game_id: str) -> dict:
        """Returns cached read-only loadout/materials/engineers/fleet lists for Desktop Panel tabs (15s TTL)."""
        gid = str(game_id or "").strip()
        if not gid or not getattr(self, "game_mgr", None):
            return {}
        if not hasattr(self.game_mgr, "query_local_player_profile"):
            return {}
        cache = getattr(self, "_panel_lp_cache", None)
        if not isinstance(cache, dict):
            cache = {}
            self._panel_lp_cache = cache
        now = time.monotonic()
        cached = cache.get(gid)
        if isinstance(cached, dict) and (now - float(cached.get("ts") or 0.0)) < 15.0:
            return cached.get("data") or {}

        out: Dict[str, List[str]] = {}
        for cat in ("loadout", "materials", "engineers", "fleet"):
            try:
                qres = self.game_mgr.query_local_player_profile(gid, category=cat, max_results=500)
                if isinstance(qres, dict) and qres.get("status") == "success":
                    lines = []
                    for line in str(qres.get("results") or "").splitlines():
                        clean = line.strip()
                        if not clean or clean.startswith("...and "):
                            continue
                        if clean.startswith("- "):
                            clean = clean[2:].strip()
                        if clean:
                            lines.append(clean)
                    out[cat] = lines
            except Exception:
                pass
        cache[gid] = {"ts": now, "data": out}
        return out

    def _resolve_last_known_ed_system(self) -> str:
        cache = getattr(self, "_last_known_ed_sys_cache", None)
        now = time.monotonic()
        if isinstance(cache, dict) and (now - float(cache.get("ts") or 0.0)) < 30.0:
            return str(cache.get("system") or "")
        sys_name = ""
        try:
            import glob as _glob
            jglob = os.path.expandvars(r"%USERPROFILE%\Saved Games\Frontier Developments\Elite Dangerous\Journal.*.log")
            files = sorted(_glob.glob(jglob), reverse=True)[:5]
            for fp in files:
                try:
                    with open(fp, "r", encoding="utf-8", errors="replace") as f:
                        for line in reversed(f.readlines()):
                            if '"StarSystem"' in line and ('"Location"' in line or '"FSDJump"' in line or '"CarrierJump"' in line):
                                try:
                                    ev = json.loads(line)
                                    if ev.get("event") in ("Location", "FSDJump", "CarrierJump") and ev.get("StarSystem"):
                                        sys_name = str(ev["StarSystem"]).strip()
                                        break
                                except Exception:
                                    pass
                except OSError:
                    continue
                if sys_name:
                    break
        except Exception:
            pass
        self._last_known_ed_sys_cache = {"ts": now, "system": sys_name}
        return sys_name

    def _enrich_panel_telemetry(self, res: dict, active_id: str) -> dict:
        if not active_id:
            return res
        try:
            from core.companion_server import _extract_construction_sites_source
            proj_data = _extract_construction_sites_source(self.game_mgr, active_id, adapter_state=res)
            res["construction_projects"] = proj_data.get("projects", [])
        except Exception:
            res.setdefault("construction_projects", [])
        try:
            plotter_snap = self._get_sanitized_plotter_snapshot() if hasattr(self, "_get_sanitized_plotter_snapshot") else None
            if plotter_snap is not None:
                res["plotter"] = plotter_snap
        except Exception:
            pass
        try:
            from core.game_extensions import load_bundled_submodule
            plotter_mod = load_bundled_submodule("elite_dangerous", "plotter")
            prof = self.game_mgr.get_profile(active_id) if getattr(self, "game_mgr", None) else None
            if plotter_mod and plotter_mod.is_elite_dangerous_game(active_id, prof):
                star_sys = str(res.get("star_system") or "").strip()
                if not star_sys or star_sys.lower() in ("unknown", "—", "none"):
                    star_sys = self._resolve_last_known_ed_system()
                if star_sys:
                    intel_mod = load_bundled_submodule("elite_dangerous", "system_intel")
                    if intel_mod is not None:
                        intel_mgr = intel_mod.get_ed_system_intel_manager()
                        res["system_intel"] = intel_mgr.get_system_intel_nonblocking(
                            star_sys,
                            adapter_state=res,
                        )
                        res["material_traders"] = intel_mgr.get_material_traders_nonblocking(star_sys)
        except Exception:
            pass
        res["local_profile_panels"] = self._get_cached_panel_local_profile(active_id)
        try:
            res["autodock_ship_overrides"] = self.game_mgr.get_ship_autodock_overrides(active_id) if active_id else {}
        except Exception:
            res["autodock_ship_overrides"] = {}
        try:
            ext = self._get_active_extension_for_game(active_id)
            if ext is not None and hasattr(ext, "enrich_panel_telemetry"):
                extra = ext.enrich_panel_telemetry(active_id, res, game_manager=self.game_mgr)
                if isinstance(extra, dict):
                    res.update(extra)
        except Exception:
            pass
        return res

    def get_game_telemetry(self) -> dict:

        """Returns live in-game telemetry snapshot for the active profile."""

        active_id = self.game_mgr.data.get("active_profile", "")

        copilot_entries = self.game_mgr.get_copilot_log(active_id) if active_id else []
        merged_pois = self.game_mgr.get_merged_pois(active_id) if active_id else []

        adapter = getattr(self.game_mgr, "active_telemetry_adapter", None) or getattr(self.game_mgr, "ed_watcher", None)

        if adapter and hasattr(adapter, "state") and getattr(adapter, "state", None):

            res = dict(adapter.state)

            res["copilot_entries"] = copilot_entries
            res["pois"] = merged_pois

            return self._enrich_panel_telemetry(res, active_id)

        profile = self.game_mgr.get_profile(active_id)

        res = {

            "game": profile.get("display_name") if profile else active_id,

            "active": False,

            "star_system": "Unknown",

            "docked": False,

            "supercruise": False,

            "station": None,

            "scratchpad": profile.get("scratchpad_raw", "") if profile else "",

            "copilot_entries": copilot_entries,
            "pois": merged_pois,

        }
        return self._enrich_panel_telemetry(res, active_id)



    def _open_native_file_dialog(self, title: str = "Select Executable") -> Optional[str]:

        """

        Opens a native Windows open file dialog for choosing an executable.

        Uses pywebview native modal dialog, Win32 GetOpenFileNameW via ctypes, or Tkinter fallback.

        """

        # Method 1: pywebview Window create_file_dialog (Native WinForms dialog parented to main window)

        win = getattr(self, "_window", None)

        if win:

            try:

                import webview

                file_types = (

                    'Executable files (*.exe)',

                    'Batch files (*.bat;*.cmd;*.ps1)',

                    'All files (*.*)'

                )

                dialog_mode = getattr(webview.FileDialog, "OPEN", 10)

                res = win.create_file_dialog(

                    dialog_type=dialog_mode,

                    allow_multiple=False,

                    file_types=file_types

                )

                if res and len(res) > 0 and res[0]:

                    logger.info(f"[BRIDGE] pywebview file dialog selected: {res[0]}")

                    return os.path.normpath(res[0])

                if res is not None and len(res) == 0:

                    # User explicitly cancelled

                    return None

            except Exception as e:

                logger.debug(f"[BRIDGE] pywebview file dialog error: {e}")



        # Method 2: Win32 GetOpenFileNameW via ctypes

        if sys.platform == "win32":

            try:

                import ctypes

                from ctypes import wintypes

                class OPENFILENAMEW(ctypes.Structure):

                    _fields_ = [

                        ('lStructSize', wintypes.DWORD),

                        ('hwndOwner', wintypes.HWND),

                        ('hInstance', wintypes.HINSTANCE),

                        ('lpstrFilter', wintypes.LPCWSTR),

                        ('lpstrCustomFilter', wintypes.LPWSTR),

                        ('nMaxCustFilter', wintypes.DWORD),

                        ('nFilterIndex', wintypes.DWORD),

                        ('lpstrFile', wintypes.LPWSTR),

                        ('nMaxFile', wintypes.DWORD),

                        ('lpstrFileTitle', wintypes.LPWSTR),

                        ('nMaxFileTitle', wintypes.DWORD),

                        ('lpstrInitialDir', wintypes.LPCWSTR),

                        ('lpstrTitle', wintypes.LPCWSTR),

                        ('Flags', wintypes.DWORD),

                        ('nFileOffset', wintypes.WORD),

                        ('nFileExtension', wintypes.WORD),

                        ('lpstrDefExt', wintypes.LPCWSTR),

                        ('lCustData', wintypes.LPARAM),

                        ('lpfnHook', wintypes.LPVOID),

                        ('lpTemplateName', wintypes.LPCWSTR),

                        ('pvReserved', wintypes.LPVOID),

                        ('dwReserved', wintypes.DWORD),

                        ('FlagsEx', wintypes.DWORD)

                    ]

                buf = ctypes.create_unicode_buffer(1024)

                ofn = OPENFILENAMEW()

                ofn.lStructSize = ctypes.sizeof(OPENFILENAMEW)

                ofn.lpstrFilter = "Executable files (*.exe)\0*.exe\0Batch files (*.bat;*.cmd;*.ps1)\0*.bat;*.cmd;*.ps1\0All files (*.*)\0*.*\0\0"

                ofn.nFilterIndex = 1

                ofn.lpstrFile = ctypes.cast(buf, wintypes.LPWSTR)

                ofn.nMaxFile = 1024

                ofn.lpstrTitle = title

                ofn.Flags = 0x00001000 | 0x00000800 | 0x00080000 | 0x00000008

                if ctypes.windll.comdlg32.GetOpenFileNameW(ctypes.byref(ofn)):

                    if buf.value and os.path.exists(buf.value):

                        logger.info(f"[BRIDGE] GetOpenFileNameW selected: {buf.value}")

                        return os.path.normpath(buf.value)

            except Exception as e:

                logger.debug(f"[BRIDGE] GetOpenFileNameW fallback error: {e}")



        # Method 3: Tkinter Topmost File Dialog fallback

        try:

            import tkinter as tk

            from tkinter import filedialog

            root = tk.Tk()

            root.withdraw()

            root.attributes('-topmost', True)

            root.focus_force()

            selected = filedialog.askopenfilename(

                parent=root,

                title=title,

                filetypes=[

                    ("Executable files (*.exe)", "*.exe"),

                    ("Batch files (*.bat;*.cmd;*.ps1)", "*.bat;*.cmd;*.ps1"),

                    ("All files (*.*)", "*.*")

                ]

            )

            root.destroy()

            if selected and os.path.exists(selected):

                logger.info(f"[BRIDGE] Tkinter file dialog selected: {selected}")

                return os.path.normpath(selected)

        except Exception as e:

            logger.debug(f"[BRIDGE] tkinter file dialog error: {e}")



        return None



    def auto_detect_game_executable(self, game_id: str) -> dict:
        """Auto-detects and saves the runtime game client executable (e.g. EliteDangerous64.exe) for a profile."""
        if not self.game_mgr:
            return {"success": False, "found": False, "error": "Game manager unavailable."}
        gid = str(game_id or self.game_mgr.data.get("active_profile") or "").strip()
        profile = self.game_mgr.get_profile(gid) if gid else None
        if not profile:
            return {"success": False, "found": False, "error": f"Game profile '{gid}' not found."}
        from core.game_modules import get_module_for_game
        from core.game_setup_helper import (
            auto_detect_game_executable as _detect_exe,
            evaluate_executable_check,
            sanitize_setup_helper,
        )
        mod = get_module_for_game(gid, profile=profile) or {}
        helper_spec = sanitize_setup_helper(mod.get("setup_helper")) if mod.get("setup_helper") else None
        res = _detect_exe(gid, profile, mod, helper_spec)
        if res.get("found") and res.get("process_name"):
            profile["process_name"] = res["process_name"]
            if res.get("file_path"):
                profile["executable_path"] = res["file_path"]
            self.game_mgr._save_profiles(self.game_mgr.data, target_game_id=gid)
            logger.info(
                "[BRIDGE] auto_detect_game_executable('%s') -> %s (%s, source=%s)",
                gid,
                res["process_name"],
                res.get("file_path") or "",
                res.get("source"),
            )
            return {
                "success": True,
                **res,
                "executable_check": evaluate_executable_check(profile, mod, helper_spec),
            }
        return {
            "success": False,
            **res,
            "executable_check": evaluate_executable_check(profile, mod, helper_spec),
        }

    def set_game_executable(self, game_id: str, file_path: str) -> dict:
        """Updates a game profile's runtime executable (auto-resolving launcher dirs like EDLaunch.exe)."""
        if not self.game_mgr:
            return {"success": False, "error": "Game manager unavailable."}
        gid = str(game_id or self.game_mgr.data.get("active_profile") or "").strip()
        profile = self.game_mgr.get_profile(gid) if gid else None
        if not profile:
            return {"success": False, "error": f"Game profile '{gid}' not found."}
        raw_path = str(file_path or "").strip()
        if not raw_path:
            return {"success": False, "error": "Executable path is empty."}
        from core.game_modules import get_module_for_game
        from core.game_setup_helper import (
            evaluate_executable_check,
            resolve_runtime_from_launcher_dir,
            sanitize_setup_helper,
        )
        mod = get_module_for_game(gid, profile=profile) or {}
        helper_spec = sanitize_setup_helper(mod.get("setup_helper")) if mod.get("setup_helper") else None
        resolved_from_launcher = ""
        resolved = resolve_runtime_from_launcher_dir(raw_path)
        if resolved and os.path.isfile(resolved) and os.path.basename(resolved).lower() != os.path.basename(raw_path).lower():
            resolved_from_launcher = os.path.basename(raw_path)
            raw_path = resolved
        profile["process_name"] = os.path.basename(raw_path)
        profile["executable_path"] = raw_path
        self.game_mgr._save_profiles(self.game_mgr.data, target_game_id=gid)
        out = {
            "success": True,
            "file_path": raw_path,
            "process_name": os.path.basename(raw_path),
            "executable_check": evaluate_executable_check(profile, mod, helper_spec),
        }
        if resolved_from_launcher:
            out["resolved_from_launcher"] = resolved_from_launcher
        return out

    def browse_game_executable(self) -> dict:

        """

        Opens a native Windows file selection dialog for choosing a game executable.

        Returns file path, clean suggested name, and process basename.

        """

        selected_path = self._open_native_file_dialog("Select Game Executable")

        if selected_path:

            resolved_from_launcher = ""
            try:
                from core.game_setup_helper import resolve_runtime_from_launcher_dir
                resolved = resolve_runtime_from_launcher_dir(selected_path)
                if resolved and os.path.isfile(resolved) and os.path.basename(resolved).lower() != os.path.basename(selected_path).lower():
                    resolved_from_launcher = os.path.basename(selected_path)
                    logger.info(
                        "[BRIDGE] browse_game_executable auto-resolved launcher '%s' -> runtime '%s'",
                        selected_path,
                        resolved,
                    )
                    selected_path = resolved
            except Exception:
                pass

            file_name = os.path.basename(selected_path)

            base_name = os.path.splitext(file_name)[0]

            cleaned = re.sub(r'([a-z])([A-Z0-9])', r'\1 \2', base_name)

            cleaned = cleaned.replace('_', ' ').replace('-', ' ').strip()

            suggested_name = cleaned.title() if cleaned else base_name

            directory = os.path.dirname(selected_path)



            logger.info(f"[BRIDGE] browse_game_executable successfully resolved: {selected_path} (dir: {directory})")

            out = {

                "success": True,

                "file_path": selected_path,

                "file_name": file_name,

                "suggested_name": suggested_name,

                "directory": directory

            }
            if resolved_from_launcher:
                out["resolved_from_launcher"] = resolved_from_launcher
            return out



        logger.info("[BRIDGE] browse_game_executable cancelled or no file selected.")

        return {"success": False, "cancelled": True}



    def get_running_processes(self) -> dict:

        """

        Scans currently active processes and open windows using psutil and win32gui.

        Returns running applications (with window titles) and user processes to select as game executables.

        """

        import psutil

        system_procs = {

            "system", "system idle process", "registry", "smss.exe", "csrss.exe", "wininit.exe",

            "services.exe", "lsass.exe", "svchost.exe", "fontdrvhost.exe", "winlogon.exe",

            "dwm.exe", "sihost.exe", "taskhostw.exe", "runtimebroker.exe", "shellexperiencehost.exe",

            "searchindexer.exe", "searchhost.exe", "startmenuexperiencehost.exe", "ctfmon.exe",

            "explorer.exe", "conhost.exe", "wudfhost.exe", "spoolsv.exe"

        }



        # 1. Map window titles to processes if on Windows

        window_titles = {}

        if sys.platform == "win32":

            try:

                from core.screen_stream import ensure_thread_desktop

                ensure_thread_desktop()

                import win32gui

                import win32process



                def enum_cb(hwnd, _):

                    if win32gui.IsWindowVisible(hwnd):

                        txt = win32gui.GetWindowText(hwnd).strip()

                        if txt and len(txt) > 1:

                            try:

                                _, pid = win32process.GetWindowThreadProcessId(hwnd)

                                if pid not in window_titles:

                                    window_titles[pid] = txt

                            except Exception:

                                pass

                    return True



                win32gui.EnumWindows(enum_cb, None)

            except Exception:

                pass



        applications = []
        seen_names = set()
        user_processes = []
        process_paths = {}

        try:
            for p in psutil.process_iter(['pid', 'name', 'exe']):
                try:
                    pname = p.info.get('name') or ''
                    pid = p.info.get('pid')
                    pexe = p.info.get('exe') or ''
                    if not pname or pname.lower() in system_procs:
                        continue

                    if pexe and pname.lower() not in process_paths:
                        process_paths[pname.lower()] = os.path.normpath(pexe)

                    # If has a visible window, treat as primary application
                    if pid in window_titles:
                        w_title = window_titles[pid]
                        applications.append({
                            "pid": pid,
                            "name": pname,
                            "title": w_title,
                            "exe_path": os.path.normpath(pexe) if pexe else ""
                        })

                    if pname.lower() not in seen_names:
                        seen_names.add(pname.lower())
                        user_processes.append(pname)
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    pass
        except Exception as e:
            logger.debug(f"[BRIDGE] Error scanning processes: {e}")

        applications.sort(key=lambda a: a.get("title", "").lower())
        user_processes.sort(key=lambda s: s.lower())

        return {
            "success": True,
            "applications": applications,
            "processes": user_processes,
            "process_paths": process_paths
        }



    def open_task_manager(self) -> dict:

        """Launches the native Windows Task Manager."""

        if sys.platform == "win32":

            try:

                import subprocess

                subprocess.Popen(["taskmgr.exe"])

                return {"success": True}

            except Exception as e:

                return {"success": False, "error": str(e)}

        return {"success": False, "error": "Task Manager is only available on Windows."}



    # -------------------------------------------------------------------------

    # Whitelisted Programs & Application Subsystem RPCs

    # -------------------------------------------------------------------------

    def get_programs(self) -> dict:

        """Returns all whitelisted programs, active program, and process running status."""

        return self.program_mgr.list_programs()



    def get_installed_programs(self) -> dict:

        """Scans the Windows Registry and Start Menu for installed desktop applications."""

        try:

            programs = self.program_mgr.get_installed_programs()

            return {"success": True, "programs": programs, "total": len(programs)}

        except Exception as e:

            logger.error(f"[BRIDGE ERROR] get_installed_programs: {e}")

            return {"success": False, "error": str(e), "programs": [], "total": 0}



    def batch_add_programs(self, programs: Any = None) -> dict:

        """Adds a batch of programs to the whitelist en masse in an atomic transaction."""

        try:

            if not isinstance(programs, list):

                return {"success": False, "error": "Programs argument must be a list"}

            res = self.program_mgr.batch_add_programs(programs)

            if res.get("success"):

                try:

                    self.notify("oauth_status_updated", self.get_oauth_status())

                    self.notify("desktop_notifications_status_changed", self.get_desktop_notifications_status())

                except Exception:

                    pass

            return res

        except Exception as e:

            logger.error(f"[BRIDGE ERROR] batch_add_programs: {e}")

            return {"success": False, "error": str(e)}



    def add_program(

        self,

        display_name: Any = "",

        path: str = "",

        launch_args: str = "",

        elevate: bool = False,

        working_dir: str = "",

        *args,

        **kwargs

    ) -> dict:

        """Adds a new program to the whitelist."""

        # Support dict argument e.g. add_program({"name": "...", "path": "..."})

        if isinstance(display_name, dict):

            data = display_name

            name_val = str(data.get("name") or data.get("display_name") or "").strip()

            path_val = str(data.get("path") or "").strip()

            args_val = str(data.get("launch_args") or data.get("arguments") or data.get("args") or "").strip()

            elev_val = bool(data.get("elevate", False))

            cwd_val = str(data.get("working_dir") or data.get("cwd") or "").strip()

            res = self.program_mgr.add_program(

                name=name_val,

                path=path_val,

                arguments=args_val,

                elevate=elev_val,

                working_dir=cwd_val

            )

            if res.get("success"):

                try:

                    self.notify("oauth_status_updated", self.get_oauth_status())

                    self.notify("desktop_notifications_status_changed", self.get_desktop_notifications_status())

                except Exception:

                    pass

            return res



        name_val = str(display_name or "").strip()

        path_val = str(path or "").strip()

        args_val = str(launch_args or kwargs.get("arguments") or kwargs.get("launch_args") or kwargs.get("args") or "").strip()

        elev_val = bool(elevate or kwargs.get("elevate", False))

        cwd_val = str(working_dir or kwargs.get("working_dir") or kwargs.get("cwd") or "").strip()



        if not name_val:

            return {"success": False, "error": "Program display name cannot be empty."}



        res = self.program_mgr.add_program(

            name=name_val,

            path=path_val,

            arguments=args_val,

            elevate=elev_val,

            working_dir=cwd_val

        )

        if res.get("success"):

            try:

                self.notify("oauth_status_updated", self.get_oauth_status())

                self.notify("desktop_notifications_status_changed", self.get_desktop_notifications_status())

            except Exception:

                pass

        return res



    def update_program(

        self,

        prog_id: Any = "",

        display_name: str = "",

        path: str = "",

        launch_args: str = "",

        elevate: bool = False,

        working_dir: str = "",

        *args,

        **kwargs

    ) -> dict:

        """Updates an existing whitelisted program configuration."""

        if isinstance(prog_id, dict):

            data = prog_id

            pid_val = str(data.get("id") or data.get("prog_id") or "").strip()

            name_val = str(data.get("name") or data.get("display_name") or "").strip()

            path_val = str(data.get("path") or "").strip()

            args_val = str(data.get("launch_args") or data.get("arguments") or data.get("args") or "").strip()

            elev_val = bool(data.get("elevate", False))

            cwd_val = str(data.get("working_dir") or data.get("cwd") or "").strip()

            return self.program_mgr.update_program(

                prog_id=pid_val,

                name=name_val,

                path=path_val,

                arguments=args_val,

                elevate=elev_val,

                working_dir=cwd_val

            )



        pid_val = str(prog_id or "").strip()

        name_val = str(display_name or "").strip()

        path_val = str(path or "").strip()

        args_val = str(launch_args or kwargs.get("arguments") or kwargs.get("launch_args") or kwargs.get("args") or "").strip()

        elev_val = bool(elevate or kwargs.get("elevate", False))

        cwd_val = str(working_dir or kwargs.get("working_dir") or kwargs.get("cwd") or "").strip()



        return self.program_mgr.update_program(

            prog_id=pid_val,

            name=name_val,

            path=path_val,

            arguments=args_val,

            elevate=elev_val,

            working_dir=cwd_val

        )



    def delete_program(self, prog_id: str) -> dict:

        """Deletes a program from the whitelist."""

        res = self.program_mgr.delete_program(prog_id)

        if res.get("success"):

            try:

                self.notify("oauth_status_updated", self.get_oauth_status())

                self.notify("desktop_notifications_status_changed", self.get_desktop_notifications_status())

            except Exception:

                pass

        return res



    def set_active_program(self, prog_id: str) -> dict:

        """Sets the currently selected program in the UI."""

        success = self.program_mgr.set_active_program(prog_id)

        return {"success": success, "active_program": prog_id}



    def launch_program(self, prog_id: str) -> dict:

        """Launches the specified program detached or elevated."""

        return self.program_mgr.launch_program(prog_id)



    def close_program(self, prog_id: str) -> dict:

        """Terminates the specified program's process."""

        return self.program_mgr.close_program(prog_id)



    def browse_program_executable(self) -> dict:

        """

        Opens a Windows file browser dialog for the user to navigate to and select any program executable (.exe).

        Returns the selected file name, path, and suggested clean display name.

        """

        selected_path = self._open_native_file_dialog("Select Program Executable")



        if selected_path:

            file_name = os.path.basename(selected_path)

            base_name = os.path.splitext(file_name)[0]

            cleaned = re.sub(r'([a-z])([A-Z0-9])', r'\1 \2', base_name)

            cleaned = cleaned.replace('_', ' ').replace('-', ' ').strip()

            suggested_name = cleaned.title() if cleaned else base_name

            directory = os.path.dirname(selected_path)



            logger.info(f"[BRIDGE] browse_program_executable successfully resolved: {selected_path} (dir: {directory})")

            return {

                "success": True,

                "file_path": selected_path,

                "file_name": file_name,

                "suggested_name": suggested_name,

                "directory": directory

            }



        logger.info("[BRIDGE] browse_program_executable cancelled or no file selected.")

        return {"success": False, "cancelled": True}



    # =========================================================================

    # OAuth 2.0 Connected Accounts (Gmail / Outlook / Hotmail / IMAP) RPC

    # =========================================================================



    def get_oauth_status(self) -> dict:

        """Returns safe connection status for Google, Microsoft (Outlook/Hotmail), IMAP, Steam, and Desktop Notifications."""

        res = self._oauth_mgr.get_status()

        res["steam"] = self.get_steam_status()

        res["desktop_notifications"] = self.get_desktop_notifications_status()

        res["email_monitoring"] = self.get_email_monitor_status()

        res["streaming"] = self.get_streaming_status()

        res["replay_capture"] = self.get_replay_capture_config()

        res["media_controller"] = self.get_media_controller_config()

        return res



    def save_oauth_client_config(self, provider: str, config_data: Optional[dict] = None) -> dict:

        """Saves OAuth 2.0 Client ID / Secret or IMAP/SMTP credentials to the DPAPI Token Vault."""

        if isinstance(provider, dict) and config_data is None:

            config_data = provider

            provider = str(config_data.get("provider", "google"))

        return self._oauth_mgr.save_client_config(str(provider), config_data or {})



    def start_oauth_flow(self, provider: str) -> dict:

        """Initiates the system browser OAuth 2.0 PKCE flow for 'google' or 'microsoft'."""

        return self._oauth_mgr.start_oauth_flow(str(provider))



    def disconnect_oauth_provider(self, provider: str) -> dict:

        """Disconnects and revokes stored OAuth tokens for the specified provider."""

        return self._oauth_mgr.disconnect_provider(str(provider))

    # =========================================================================
    # Cross-Device Sync (Google Drive) RPC
    # =========================================================================

    def _get_sync_service(self):
        if getattr(self, "_sync_service", None) is None:
            from core.sync_service import DriveSyncService

            def _save_synced_cfg(new_cfg: dict) -> None:
                with self._config_lock:
                    self._config = sync_config_schema(new_cfg)
                    if getattr(self, "_config_path", None):
                        save_config_atomic(self._config, self._config_path)

            def _on_pulled() -> None:
                with self._config_lock:
                    self._config = self._load_config()
                if hasattr(self, "game_mgr") and self.game_mgr and hasattr(self.game_mgr, "_load_profiles"):
                    try:
                        self.game_mgr.data = self.game_mgr._load_profiles()
                    except Exception:
                        pass
                self._on_engine_event("config_updated", mask_sensitive_config(self.get_raw_config()))
                self._on_engine_event("drive_sync_status", self.get_drive_sync_status())

            self._sync_service = DriveSyncService(
                oauth_manager=self._oauth_mgr,
                config_getter=self.get_raw_config,
                config_saver=_save_synced_cfg,
                config_path=getattr(self, "_config_path", None),
                on_state_pulled=_on_pulled,
            )
        return self._sync_service

    def get_drive_sync_status(self) -> dict:
        """Returns Google Drive cross-device sync status, device badge, and conflict details."""
        try:
            return self._get_sync_service().get_status()
        except Exception as e:
            return {"success": False, "state": "error", "error": str(e)}

    def set_drive_sync_enabled(
        self,
        enabled: bool,
        auto_sync_on_startup: bool = True,
        auto_sync_on_shutdown: Optional[bool] = None,
    ) -> dict:
        """Enables or disables Cross-Device Sync and updates startup/shutdown auto-sync flags."""
        try:
            st = self._get_sync_service().set_enabled(
                enabled=bool(enabled),
                auto_sync_on_startup=bool(auto_sync_on_startup),
                auto_sync_on_shutdown=(
                    bool(auto_sync_on_startup) if auto_sync_on_shutdown is None else bool(auto_sync_on_shutdown)
                ),
            )
            self._on_engine_event("drive_sync_status", st)
            return st
        except Exception as e:
            return {"success": False, "state": "error", "error": str(e)}

    def trigger_drive_sync_now(self) -> dict:
        """Runs an immediate conflict-safe incremental sync with Google Drive."""
        try:
            res = self._get_sync_service().sync_now()
            if isinstance(res, dict) and (res.get("ledger_sync") or {}).get("action") == "pulled":
                self._on_engine_event("documents_updated", {"source": "drive_ledger_sync"})
            self._on_engine_event("drive_sync_status", self.get_drive_sync_status())
            return res
        except Exception as e:
            return {"success": False, "state": "error", "error": str(e)}

    def resolve_drive_sync_conflict(self, resolution: str) -> dict:
        """Resolves a pending sync conflict using `'keep_local'` or `'keep_cloud'`."""
        try:
            res = self._get_sync_service().resolve_conflict(str(resolution or ""))
            if isinstance(res, dict) and (res.get("ledger_sync") or {}).get("action") == "pulled":
                self._on_engine_event("documents_updated", {"source": "drive_ledger_sync"})
            self._on_engine_event("drive_sync_status", self.get_drive_sync_status())
            return res
        except Exception as e:
            return {"success": False, "state": "error", "error": str(e)}



    def confirm_pending_email_send(self, draft_id: str, provider: str = "auto") -> dict:

        """Confirms and dispatches a pending email draft from the UI."""

        return self._oauth_mgr.send_draft(draft_id=str(draft_id), provider=str(provider), user_confirmed=True)



    # =========================================================================

    # Steam Web API Integration RPC

    # =========================================================================



    def get_steam_status(self) -> dict:

        """Returns the current connection and configuration status of Steam Web API."""

        from core.config import load_settings

        settings = load_settings()

        steam_cfg = settings.get("integrations", {}).get("steam", {})

        api_key = steam_cfg.get("api_key") or os.getenv("STEAM_API_KEY", "")

        steam_id64 = steam_cfg.get("steam_id64") or os.getenv("STEAM_ID64", "")

        enabled = steam_cfg.get("enabled", True)

        auto_detect = steam_cfg.get("auto_detect_active_appid", True)

        persona_name = steam_cfg.get("persona_name", "")

        poll_friends_status = bool(steam_cfg.get("poll_friends_status", False))

        poll_interval_minutes = int(steam_cfg.get("poll_interval_minutes", 5) or 5)



        connected = bool(api_key and steam_id64)

        masked_key = ""

        if api_key:

            masked_key = api_key[:4] + "••••••••" + api_key[-4:] if len(api_key) > 8 else "••••••••"



        return {

            "success": True,

            "connected": connected,

            "enabled": enabled,

            "api_key_masked": masked_key,

            "has_api_key": bool(api_key),

            "steam_id64": steam_id64,

            "auto_detect_active_appid": auto_detect,

            "persona_name": persona_name,

            "poll_friends_status": poll_friends_status,

            "poll_interval_minutes": poll_interval_minutes,

            "account_label": f"Connected as {persona_name} (SteamID: {steam_id64})" if persona_name else (f"SteamID: {steam_id64}" if steam_id64 else "Not connected")

        }



    def save_steam_config(

        self,

        api_key: str = "",

        steam_id64: str = "",

        auto_detect: bool = True,

        poll_friends_status: bool = False,

        poll_interval_minutes: int = 5

    ) -> dict:

        """Saves Steam API credentials, fetches persona name, and updates the running SteamService."""

        from core.config import load_settings, save_settings

        settings = load_settings()

        steam_cfg = settings.setdefault("integrations", {}).setdefault("steam", {})



        clean_key = str(api_key or "").strip()

        clean_id = str(steam_id64 or "").strip()



        # If user left the masked key unchanged, keep existing key

        if "••••" in clean_key:

            clean_key = steam_cfg.get("api_key") or os.getenv("STEAM_API_KEY", "")



        # Try to resolve Steam persona name if credentials provided

        persona_name = steam_cfg.get("persona_name", "")

        if clean_key and clean_id:

            try:

                import urllib.request

                import json

                url = f"https://api.steampowered.com/ISteamUser/GetPlayerSummaries/v2/?key={clean_key}&steamids={clean_id}"

                req = urllib.request.Request(url, headers={"User-Agent": "Soleneth"})

                with urllib.request.urlopen(req, timeout=4.0) as resp:

                    if resp.status == 200:

                        data = json.loads(resp.read().decode("utf-8"))

                        players = data.get("response", {}).get("players", [])

                        if players:

                            persona_name = players[0].get("personaname", "")

            except Exception as e:

                logger.warning(f"[STEAM] Could not verify persona name: {e}")



        steam_cfg["enabled"] = True

        steam_cfg["api_key"] = clean_key

        steam_cfg["steam_id64"] = clean_id

        steam_cfg["auto_detect_active_appid"] = bool(auto_detect)

        steam_cfg["poll_friends_status"] = bool(poll_friends_status)

        steam_cfg["poll_interval_minutes"] = max(1, int(poll_interval_minutes or 5))

        if persona_name:

            steam_cfg["persona_name"] = persona_name



        settings["steam_api_key"] = clean_key

        settings["steam_id64"] = clean_id



        save_settings(settings)



        # Update running engine steam service if available

        if hasattr(self, "_engine") and self._engine and hasattr(self._engine, "steam_service"):

            self._engine.steam_service.configure(api_key=clean_key, steam_id64=clean_id)

            if hasattr(self._engine, "set_steam_friend_polling"):

                self._engine.set_steam_friend_polling(poll_friends_status, poll_interval_minutes)



        status = self.get_steam_status()

        self.notify("steam_status_changed", status)

        self.notify("oauth_status_updated", self.get_oauth_status())

        return status



    def set_steam_friend_polling(self, enabled: bool, interval_minutes: int = 5) -> dict:

        """Enables or disables periodic Steam friend status polling and saves preference."""

        from core.config import load_settings, save_settings

        settings = load_settings()

        steam_cfg = settings.setdefault("integrations", {}).setdefault("steam", {})

        steam_cfg["poll_friends_status"] = bool(enabled)

        steam_cfg["poll_interval_minutes"] = max(1, int(interval_minutes or 5))

        save_settings(settings)



        if hasattr(self, "_engine") and self._engine and hasattr(self._engine, "set_steam_friend_polling"):

            self._engine.set_steam_friend_polling(bool(enabled), int(interval_minutes or 5))

        elif hasattr(self, "_engine") and self._engine and hasattr(self._engine, "steam_service"):

            self._engine.steam_service.set_friend_polling(

                enabled=bool(enabled),

                interval_minutes=int(interval_minutes or 5),

                callback=getattr(self._engine, "_on_steam_friend_status_change", None),

                loop=getattr(self._engine, "_loop", None)

            )



        status = self.get_steam_status()

        self.notify("steam_status_changed", status)

        self.notify("oauth_status_updated", self.get_oauth_status())

        return status



    def disconnect_steam(self) -> dict:

        """Disconnects and clears Steam Web API credentials."""

        from core.config import load_settings, save_settings

        settings = load_settings()

        steam_cfg = settings.setdefault("integrations", {}).setdefault("steam", {})

        steam_cfg["api_key"] = ""

        steam_cfg["steam_id64"] = ""

        steam_cfg["persona_name"] = ""

        steam_cfg["poll_friends_status"] = False

        settings["steam_api_key"] = ""

        settings["steam_id64"] = ""

        save_settings(settings)



        if hasattr(self, "_engine") and self._engine and hasattr(self._engine, "steam_service"):

            self._engine.steam_service.configure(api_key="", steam_id64="")

            self._engine.steam_service.stop_friend_polling()



        status = self.get_steam_status()

        self.notify("steam_status_changed", status)

        self.notify("oauth_status_updated", self.get_oauth_status())

        return status



    # =========================================================================

    # Desktop Notification Watcher (Discord, Slack, Teams, etc.) RPC

    # =========================================================================



    def get_desktop_notifications_status(self) -> dict:

        """Returns the current configuration and operational status of the desktop notification watcher."""

        from core.config import load_settings

        settings = load_settings()

        notif_cfg = settings.get("integrations", {}).get("desktop_notifications", {})

        enabled = bool(notif_cfg.get("enabled", True))

        poll_interval = float(notif_cfg.get("poll_interval_seconds", 1.5))

        target_apps = list(notif_cfg.get("target_apps", ["Discord", "Slack", "Microsoft Teams", "WhatsApp", "Telegram"]))

        verbal = bool(notif_cfg.get("verbal_announcement", False))

        include_wl = bool(notif_cfg.get("include_whitelist_apps", True))



        watcher = getattr(self._engine, "notification_watcher", None) if hasattr(self, "_engine") and self._engine else None

        supported = watcher.is_supported() if watcher else True

        running = bool(watcher and getattr(watcher, "_running", False))



        whitelist_apps = []

        if include_wl:

            try:

                if hasattr(self, "program_mgr") and self.program_mgr and hasattr(self.program_mgr, "get_whitelist_names"):

                    raw_wl = self.program_mgr.get_whitelist_names()

                    whitelist_apps = sorted(list({

                        name.title() for name in raw_wl

                        if name and name != "*" and not name.lower().endswith(".exe")

                    }))

            except Exception:

                pass



        extra_str = f" + {len(whitelist_apps)} whitelisted apps" if (include_wl and whitelist_apps) else ""

        status_label = f"Monitoring {', '.join(target_apps[:3])}{extra_str}" if enabled and supported else ("Disabled" if not enabled else "Unavailable")



        return {

            "success": True,

            "enabled": enabled,

            "supported": supported,

            "running": running,

            "verbal_announcement": verbal,

            "poll_interval_seconds": poll_interval,

            "target_apps": target_apps,

            "include_whitelist_apps": include_wl,

            "whitelist_apps": whitelist_apps,

            "effective_targets": list(watcher.get_effective_targets()) if watcher else target_apps,

            "status_label": status_label

        }



    def save_desktop_notifications_config(

        self,

        enabled: bool = True,

        verbal_announcement: bool = False,

        poll_interval_seconds: float = 1.5,

        target_apps: Optional[Any] = None,

        include_whitelist_apps: bool = True

    ) -> dict:

        """Updates and persists desktop notification watcher configuration."""

        from core.config import load_settings, save_settings

        settings = load_settings()

        notif_cfg = settings.setdefault("integrations", {}).setdefault("desktop_notifications", {})



        notif_cfg["enabled"] = bool(enabled)

        notif_cfg["verbal_announcement"] = bool(verbal_announcement)

        notif_cfg["poll_interval_seconds"] = max(0.5, float(poll_interval_seconds or 1.5))

        notif_cfg["include_whitelist_apps"] = bool(include_whitelist_apps)

        if target_apps is not None:

            if isinstance(target_apps, str):

                target_apps = [a.strip() for a in target_apps.split(",") if a.strip()]

            notif_cfg["target_apps"] = list(target_apps)



        save_settings(settings)



        if hasattr(self, "_engine") and self._engine and hasattr(self._engine, "set_desktop_notifications_config"):

            self._engine.set_desktop_notifications_config(

                enabled=bool(enabled),

                verbal_announcement=bool(verbal_announcement),

                poll_interval_seconds=max(0.5, float(poll_interval_seconds or 1.5)),

                target_apps=notif_cfg["target_apps"],

                include_whitelist_apps=bool(include_whitelist_apps)

            )



        status = self.get_desktop_notifications_status()

        self.notify("desktop_notifications_status_changed", status)

        self.notify("oauth_status_updated", self.get_oauth_status())

        return status



    def get_recent_desktop_notifications(self, app_name: Optional[str] = None, limit: int = 10) -> dict:

        """Returns captured notifications from memory."""

        watcher = getattr(self._engine, "notification_watcher", None) if hasattr(self, "_engine") and self._engine else None

        if not watcher:

            return {"success": True, "count": 0, "notifications": []}

        notifs = watcher.get_recent(app_filter=app_name, limit=int(limit or 10))

        return {"success": True, "count": len(notifs), "notifications": notifs}



    def clear_desktop_notifications(self) -> dict:

        """Clears recent notification log from watcher memory."""

        watcher = getattr(self._engine, "notification_watcher", None) if hasattr(self, "_engine") and self._engine else None

        if watcher:

            watcher.clear_history()

        return {"success": True, "message": "Notification history cleared."}

    def get_email_monitor_status(self) -> dict:

        """Returns configuration and operational status of background OAuth/IMAP email monitoring."""

        from core.config import load_settings

        settings = load_settings()

        email_cfg = settings.get("integrations", {}).get("email_monitoring", {})

        enabled = bool(email_cfg.get("enabled", True))

        verbal = bool(email_cfg.get("verbal_announcement", True))

        poll_interval = float(email_cfg.get("poll_interval_seconds", 60.0))

        monitor = getattr(self._engine, "email_monitor", None) if hasattr(self, "_engine") and self._engine else None

        running = bool(monitor and getattr(monitor, "_running", False))

        return {

            "enabled": enabled,

            "verbal_announcement": verbal,

            "poll_interval_seconds": poll_interval,

            "running": running,

        }

    def save_email_monitor_config(

        self,

        enabled: bool = True,

        verbal_announcement: bool = True,

        poll_interval_seconds: float = 60.0,

    ) -> dict:

        """Updates and persists background OAuth/IMAP email monitoring settings."""

        from core.config import load_settings, save_settings

        settings = load_settings()

        email_cfg = settings.setdefault("integrations", {}).setdefault("email_monitoring", {})

        email_cfg["enabled"] = bool(enabled)

        email_cfg["verbal_announcement"] = bool(verbal_announcement)

        email_cfg["poll_interval_seconds"] = max(15.0, float(poll_interval_seconds or 60.0))

        save_settings(settings)

        if hasattr(self, "_engine") and self._engine and hasattr(self._engine, "set_email_monitor_config"):

            self._engine.set_email_monitor_config(

                enabled=email_cfg["enabled"],

                verbal_announcement=email_cfg["verbal_announcement"],

                poll_interval_seconds=email_cfg["poll_interval_seconds"],

            )

        status = self.get_email_monitor_status()

        self.notify("oauth_status_updated", self.get_oauth_status())

        return status

    def get_recent_email_alerts(self, limit: int = 10) -> dict:

        """Returns recently captured background email monitor alerts."""

        monitor = getattr(self._engine, "email_monitor", None) if hasattr(self, "_engine") and self._engine else None

        if not monitor:

            return {"success": True, "count": 0, "alerts": []}

        alerts = monitor.get_recent(limit=int(limit or 10))

        return {"success": True, "count": len(alerts), "alerts": alerts}

    def clear_email_alerts(self) -> dict:

        """Clears recent background email alert history."""

        monitor = getattr(self._engine, "email_monitor", None) if hasattr(self, "_engine") and self._engine else None

        if monitor:

            monitor.clear_history()

        return {"success": True, "message": "Email alert history cleared."}



    # =========================================================================

    # Live Streaming & Broadcaster Watchlist RPC

    # =========================================================================



    def get_streaming_status(self) -> dict:

        """Returns the current connection, configuration, and watchlist status of the LiveStream service."""

        if hasattr(self, "_engine") and self._engine and hasattr(self._engine, "settings") and isinstance(self._engine.settings, dict):

            settings = self._engine.settings

        else:

            from core.config import load_settings

            settings = load_settings()

        stream_cfg = settings.get("integrations", {}).get("streaming", {})

        enabled = bool(stream_cfg.get("enabled", True))

        poll_interval = int(stream_cfg.get("poll_interval_seconds", 120))

        verbal = bool(stream_cfg.get("verbal_alerts", False))



        tw_cfg = stream_cfg.get("twitch", {})

        tw_enabled = bool(tw_cfg.get("enabled", True))

        tw_id = str(tw_cfg.get("client_id", "") or os.getenv("TWITCH_CLIENT_ID", "")).strip()

        tw_sec = str(tw_cfg.get("client_secret", "") or os.getenv("TWITCH_CLIENT_SECRET", "")).strip()

        tw_channels = list(tw_cfg.get("channels", []))

        tw_tokens = self._oauth_mgr.vault.get_provider_tokens("twitch") if self._oauth_mgr else None

        tw_oauth_connected = bool(tw_tokens and tw_tokens.get("access_token"))

        tw_account_name = tw_tokens.get("account_name", "") if tw_tokens else ""

        tw_connected = bool((tw_id and tw_sec) or tw_oauth_connected)



        tw_id_masked = ""

        if tw_id:

            tw_id_masked = tw_id[:3] + "••••" + tw_id[-3:] if len(tw_id) > 6 else "••••••••"



        yt_cfg = stream_cfg.get("youtube", {})

        yt_enabled = bool(yt_cfg.get("enabled", True))

        yt_key = str(yt_cfg.get("api_key", "") or os.getenv("YOUTUBE_API_KEY", "")).strip()

        yt_channels = list(yt_cfg.get("channels", []))

        google_tokens = self._oauth_mgr.vault.get_provider_tokens("google") if self._oauth_mgr else None

        google_has_yt = bool(google_tokens and any("youtube" in s for s in google_tokens.get("scopes", [])))

        yt_oauth_connected = bool(google_tokens and google_has_yt)

        yt_connected = bool(yt_key or yt_oauth_connected)



        yt_key_masked = ""

        if yt_key:

            yt_key_masked = yt_key[:4] + "••••" + yt_key[-4:] if len(yt_key) > 8 else "••••••••"



        running = bool(hasattr(self._engine, "livestream_service") and self._engine.livestream_service)



        return {

            "success": True,

            "enabled": enabled,

            "poll_interval_seconds": poll_interval,

            "verbal_alerts": verbal,

            "running": running,

            "twitch_enabled": tw_enabled,

            "twitch_connected": tw_connected,

            "twitch_oauth_connected": tw_oauth_connected,

            "twitch_account_name": tw_account_name,

            "twitch_client_id": tw_id,

            "twitch_client_id_masked": tw_id_masked,

            "has_twitch_id": bool(tw_id),

            "has_twitch_secret": bool(tw_sec),

            "twitch_channels": tw_channels,

            "youtube_enabled": yt_enabled,

            "youtube_connected": yt_connected,

            "youtube_oauth_connected": yt_oauth_connected,

            "youtube_api_key": yt_key,

            "youtube_api_key_masked": yt_key_masked,

            "has_youtube_key": bool(yt_key),

            "youtube_channels": yt_channels,

            "total_channels": len(tw_channels) + len(yt_channels)

        }



    def save_streaming_config(

        self,

        enabled: Optional[bool] = None,

        poll_interval_seconds: Optional[int] = None,

        verbal_alerts: Optional[bool] = None,

        twitch_client_id: Optional[str] = None,

        twitch_client_secret: Optional[str] = None,

        youtube_api_key: Optional[str] = None

    ) -> dict:

        """Saves Live Streaming configuration and credentials."""

        from core.config import save_settings

        if hasattr(self, "_engine") and self._engine and hasattr(self._engine, "settings") and isinstance(self._engine.settings, dict):

            settings = self._engine.settings

        else:

            from core.config import load_settings

            settings = load_settings()

        stream_cfg = settings.setdefault("integrations", {}).setdefault("streaming", {})



        if enabled is not None:

            stream_cfg["enabled"] = bool(enabled)

        if poll_interval_seconds is not None:

            stream_cfg["poll_interval_seconds"] = max(10, int(poll_interval_seconds or 120))

        if verbal_alerts is not None:

            stream_cfg["verbal_alerts"] = bool(verbal_alerts)



        tw_cfg = stream_cfg.setdefault("twitch", {})

        if twitch_client_id is not None:

            clean_tw_id = str(twitch_client_id).strip()

            if "••••" not in clean_tw_id:

                tw_cfg["client_id"] = clean_tw_id



        if twitch_client_secret is not None:

            clean_tw_sec = str(twitch_client_secret).strip()

            if "••••" not in clean_tw_sec:

                tw_cfg["client_secret"] = clean_tw_sec



        yt_cfg = stream_cfg.setdefault("youtube", {})

        if youtube_api_key is not None:

            clean_yt_key = str(youtube_api_key).strip()

            if "••••" not in clean_yt_key:

                yt_cfg["api_key"] = clean_yt_key



        save_settings(settings)



        if hasattr(self, "_engine") and self._engine:

            if hasattr(self._engine, "set_streaming_config"):

                self._engine.set_streaming_config(

                    enabled=stream_cfg.get("enabled"),

                    poll_interval_seconds=stream_cfg.get("poll_interval_seconds"),

                    verbal_alerts=stream_cfg.get("verbal_alerts"),

                    twitch=tw_cfg,

                    youtube=yt_cfg

                )

            if hasattr(self._engine, "settings") and isinstance(self._engine.settings, dict):

                self._engine.settings.setdefault("integrations", {})["streaming"] = stream_cfg



        status = self.get_streaming_status()

        self.notify("streaming_status_changed", status)

        self.notify("oauth_status_updated", self.get_oauth_status())

        return status



    def add_stream_channel(self, platform: str, channel_name: str, display_name: str = "") -> dict:

        """Adds a channel or creator to the streaming watchlist."""

        plat = (platform or "").lower().strip()

        ch = (channel_name or "").strip()

        if not ch or plat not in ("twitch", "youtube"):

            return {"success": False, "error": "Invalid platform or channel name."}



        from core.config import save_settings

        if hasattr(self, "_engine") and self._engine and hasattr(self._engine, "settings") and isinstance(self._engine.settings, dict):

            settings = self._engine.settings

        else:

            from core.config import load_settings

            settings = load_settings()

        stream_cfg = settings.setdefault("integrations", {}).setdefault("streaming", {})



        if plat == "twitch":

            tw_channels = stream_cfg.setdefault("twitch", {}).setdefault("channels", [])

            clean_ch = ch.lower()

            if clean_ch not in [c.lower() for c in tw_channels]:

                tw_channels.append(clean_ch)

        else:

            yt_channels = stream_cfg.setdefault("youtube", {}).setdefault("channels", [])

            exists = any(

                entry.get("channel_id") == ch or (entry.get("name") and entry.get("name", "").lower() == ch.lower())

                for entry in yt_channels

            )

            if not exists:

                yt_channels.append({"name": display_name or ch, "channel_id": ch})



        save_settings(settings)



        if hasattr(self, "_engine") and self._engine and hasattr(self._engine, "settings"):

            self._engine.settings.setdefault("integrations", {})["streaming"] = stream_cfg



        status = self.get_streaming_status()

        self.notify("streaming_status_changed", status)

        self.notify("oauth_status_updated", self.get_oauth_status())

        return {"success": True, "status": status}



    def remove_stream_channel(self, platform: str, channel_name: str) -> dict:

        """Removes a channel or creator from the streaming watchlist."""

        plat = (platform or "").lower().strip()

        ch = (channel_name or "").strip()

        if not ch or plat not in ("twitch", "youtube"):

            return {"success": False, "error": "Invalid platform or channel name."}



        from core.config import save_settings

        if hasattr(self, "_engine") and self._engine and hasattr(self._engine, "settings") and isinstance(self._engine.settings, dict):

            settings = self._engine.settings

        else:

            from core.config import load_settings

            settings = load_settings()

        stream_cfg = settings.setdefault("integrations", {}).setdefault("streaming", {})



        if plat == "twitch":

            tw_channels = stream_cfg.setdefault("twitch", {}).setdefault("channels", [])

            tw_channels[:] = [c for c in tw_channels if c.lower() != ch.lower()]

        else:

            yt_channels = stream_cfg.setdefault("youtube", {}).setdefault("channels", [])

            yt_channels[:] = [

                entry for entry in yt_channels

                if entry.get("channel_id") != ch and entry.get("name", "").lower() != ch.lower()

            ]



        save_settings(settings)



        if hasattr(self, "_engine") and self._engine and hasattr(self._engine, "settings"):

            self._engine.settings.setdefault("integrations", {})["streaming"] = stream_cfg



        status = self.get_streaming_status()

        self.notify("streaming_status_changed", status)

        self.notify("oauth_status_updated", self.get_oauth_status())

        return {"success": True, "status": status}



    def check_live_streams_now(self, platform: Optional[str] = None) -> dict:

        """Polls current live status across watchlist creators immediately."""

        service = getattr(self._engine, "livestream_service", None) if hasattr(self, "_engine") and self._engine else None

        if not service:

            return {"success": False, "error": "Live streaming service is not initialized."}



        import asyncio

        loop = getattr(self._engine, "_loop", None) or getattr(self, "_loop", None)



        settings = self.get_streaming_status()

        plat = (platform or "").lower().strip()



        async def _query():

            results = []

            if plat in ("", "twitch") and service.has_twitch():

                channels = settings.get("twitch_channels", [])

                if channels:

                    tw_res = await service.get_twitch_streams(channels)

                    results.extend([t.to_dict() for t in tw_res])

            if plat in ("", "youtube") and service.has_youtube():

                for entry in settings.get("youtube_channels", []):

                    cid = entry.get("channel_id")

                    cname = entry.get("name", "")

                    if cid:

                        yt_res = await service.check_youtube_channel_live(cid, cname)

                        results.append(yt_res.to_dict())

            return results



        try:

            if isinstance(loop, asyncio.AbstractEventLoop) and loop.is_running():

                future = asyncio.run_coroutine_threadsafe(_query(), loop)

                res = future.result(timeout=10.0)

            else:

                res = asyncio.run(_query())

            return {

                "success": True,

                "streams": res,

                "live_streams": [r for r in res if r.get("is_live")],

                "offline_streams": [r for r in res if not r.get("is_live")]

            }

        except Exception as e:

            return {"success": False, "error": str(e)}



    def sync_twitch_follows(self) -> dict:

        """Syncs creators followed on Twitch into Soleneth's watchlist."""

        if hasattr(self, "_engine") and self._engine and hasattr(self._engine, "sync_twitch_follows_to_watchlist"):

            res = self._engine.sync_twitch_follows_to_watchlist()

        else:

            from core.oauth_manager import get_oauth_manager

            mgr = get_oauth_manager()

            channels = mgr.fetch_twitch_followed_channels()

            if not channels:

                return {"success": False, "error": "No followed channels found or Twitch not connected."}

            from core.config import load_settings, save_settings

            settings = load_settings()

            stream_cfg = settings.setdefault("integrations", {}).setdefault("streaming", {})

            tw_cfg = stream_cfg.setdefault("twitch", {})

            current = list(tw_cfg.get("channels", []))

            current_lower = {c.lower() for c in current}

            added = 0

            for ch in channels:

                login = ch.get("login") or ch.get("name", "")

                if login and login.lower() not in current_lower:

                    current.append(login)

                    current_lower.add(login.lower())

                    added += 1

            tw_cfg["channels"] = current

            save_settings(settings)

            res = {"success": True, "added_count": added, "total_count": len(current)}



        status = self.get_streaming_status()

        self.notify("streaming_status_changed", status)

        self.notify("oauth_status_updated", self.get_oauth_status())

        res["status"] = status

        return res



    def sync_youtube_subscriptions(self) -> dict:

        """Syncs subscribed YouTube channels into Soleneth's watchlist."""

        if hasattr(self, "_engine") and self._engine and hasattr(self._engine, "sync_youtube_subscriptions_to_watchlist"):

            res = self._engine.sync_youtube_subscriptions_to_watchlist()

        else:

            from core.oauth_manager import get_oauth_manager

            mgr = get_oauth_manager()

            channels = mgr.fetch_youtube_subscriptions()

            if not channels:

                return {"success": False, "error": "No subscribed channels found or Google YouTube not connected."}

            from core.config import load_settings, save_settings

            settings = load_settings()

            stream_cfg = settings.setdefault("integrations", {}).setdefault("streaming", {})

            yt_cfg = stream_cfg.setdefault("youtube", {})

            current = list(yt_cfg.get("channels", []))

            existing_ids = {c.get("channel_id") for c in current if isinstance(c, dict)}

            added = 0

            for ch in channels:

                cid = ch.get("channel_id")

                if cid and cid not in existing_ids:

                    current.append({"name": ch.get("name", cid), "channel_id": cid})

                    existing_ids.add(cid)

                    added += 1

            yt_cfg["channels"] = current

            save_settings(settings)

            res = {"success": True, "added_count": added, "total_count": len(current)}



        status = self.get_streaming_status()

        self.notify("streaming_status_changed", status)

        self.notify("oauth_status_updated", self.get_oauth_status())

        res["status"] = status

        return res



    def get_replay_capture_config(self) -> dict:

        """Returns the current replay capture configuration."""

        if hasattr(self, "_engine") and self._engine and hasattr(self._engine, "settings") and isinstance(self._engine.settings, dict):

            settings = self._engine.settings

        else:

            from core.config import load_settings

            settings = load_settings()

        replay_cfg = settings.get("integrations", {}).get("replay_capture", {})

        obs_cfg = replay_cfg.get("obs", {})

        return {

            "success": True,

            "enabled": bool(replay_cfg.get("enabled", True)),

            "backend": str(replay_cfg.get("backend", "shadowplay")),

            "spoken_confirmation": str(replay_cfg.get("spoken_confirmation", "Captured.")),

            "obs": {

                "host": str(obs_cfg.get("host", "localhost")),

                "port": int(obs_cfg.get("port", 4455)),

                "password": str(obs_cfg.get("password", ""))

            }

        }



    def save_replay_capture_config(

        self,

        enabled: Optional[bool] = None,

        backend: Optional[str] = None,

        spoken_confirmation: Optional[str] = None,

        obs_host: Optional[str] = None,

        obs_port: Optional[int] = None,

        obs_password: Optional[str] = None

    ) -> dict:

        """Saves and applies replay capture settings."""

        from core.config import save_settings

        if hasattr(self, "_engine") and self._engine and hasattr(self._engine, "settings") and isinstance(self._engine.settings, dict):

            settings = self._engine.settings

        else:

            from core.config import load_settings

            settings = load_settings()

        replay_cfg = settings.setdefault("integrations", {}).setdefault("replay_capture", {})

        if enabled is not None:

            replay_cfg["enabled"] = bool(enabled)

        if backend is not None:

            replay_cfg["backend"] = backend.lower().strip()

        if spoken_confirmation is not None:

            replay_cfg["spoken_confirmation"] = spoken_confirmation



        obs_cfg = replay_cfg.setdefault("obs", {})

        if obs_host is not None:

            obs_cfg["host"] = obs_host.strip()

        if obs_port is not None:

            obs_cfg["port"] = int(obs_port)

        if obs_password is not None and "••••" not in obs_password:

            obs_cfg["password"] = obs_password



        save_settings(settings)

        if hasattr(self, "_engine") and self._engine and hasattr(self._engine, "set_replay_capture_config"):

            self._engine.set_replay_capture_config(

                enabled=replay_cfg.get("enabled"),

                backend=replay_cfg.get("backend"),

                spoken_confirmation=replay_cfg.get("spoken_confirmation"),

                obs=obs_cfg

            )

        return self.get_replay_capture_config()



    def get_media_controller_config(self) -> dict:

        """Returns the current media controller configuration."""

        if hasattr(self, "_engine") and self._engine and hasattr(self._engine, "settings") and isinstance(self._engine.settings, dict):

            settings = self._engine.settings

        elif hasattr(self, "engine") and self.engine and hasattr(self.engine, "settings") and isinstance(self.engine.settings, dict):

            settings = self.engine.settings

        else:

            from core.config import load_settings

            settings = load_settings()

        media_cfg = settings.get("integrations", {}).get("media_controller", {})

        return {

            "success": True,

            "enabled": bool(media_cfg.get("enabled", True)),

            "verbal_acknowledgement": bool(media_cfg.get("verbal_acknowledgement", True)),

            "supported_commands": list(media_cfg.get("supported_commands", ["play", "pause", "toggle", "next", "previous", "query"]))

        }



    def save_media_controller_config(

        self,

        enabled: Optional[bool] = None,

        verbal_acknowledgement: Optional[bool] = None

    ) -> dict:

        """Updates and persists media controller settings."""

        settings = None

        if hasattr(self, "_engine") and self._engine and hasattr(self._engine, "settings") and isinstance(self._engine.settings, dict):

            settings = self._engine.settings

        elif hasattr(self, "engine") and self.engine and hasattr(self.engine, "settings") and isinstance(self.engine.settings, dict):

            settings = self.engine.settings

        else:

            from core.config import load_settings

            settings = load_settings()



        media_cfg = settings.setdefault("integrations", {}).setdefault("media_controller", {})

        if enabled is not None:

            media_cfg["enabled"] = bool(enabled)

        if verbal_acknowledgement is not None:

            media_cfg["verbal_acknowledgement"] = bool(verbal_acknowledgement)



        from core.config import save_settings

        save_settings(settings)



        engine_inst = getattr(self, "_engine", None) or getattr(self, "engine", None)

        if engine_inst and hasattr(engine_inst, "media_service") and engine_inst.media_service:

            if verbal_acknowledgement is not None:

                engine_inst.media_service.verbal_ack = bool(verbal_acknowledgement)



        return self.get_media_controller_config()



    def capture_ptt_controller_button(self, timeout_sec: float = 10.0) -> dict:
        """Waits for the user to press any Gamepad or HOTAS button and returns its binding."""
        import threading
        from core.hotkey_manager import capture_controller_button
        prev = getattr(self, "_controller_capture_cancel", None)
        if prev is not None:
            try:
                prev.set()
            except Exception:
                pass
        cancel_ev = threading.Event()
        self._controller_capture_cancel = cancel_ev
        try:
            return capture_controller_button(timeout_sec=float(timeout_sec or 10.0), cancel_event=cancel_ev)
        except Exception as e:
            return {"success": False, "error": str(e)}

    def cancel_ptt_controller_capture(self) -> dict:
        """Cancels an in-progress Controller/HOTAS PTT button capture."""
        ev = getattr(self, "_controller_capture_cancel", None)
        if ev is not None:
            try:
                ev.set()
            except Exception:
                pass
        return {"success": True}

    def _sync_hotkey_manager_from_config(self) -> None:
        eng = getattr(self, "_engine", None) or getattr(self, "engine", None)
        hm = getattr(eng, "hotkey_manager", None) if eng else None
        if hm is not None and hasattr(hm, "update_config"):
            try:
                hm.update_config(self._config.get("audio", {}), self._config.get("ui", {}))
            except Exception:
                pass

    def set_hud_tab_cycle_hotkey(
        self,
        hotkey_str: str = "",
        vk: Optional[int] = None,
        modifiers: Optional[list] = None,
    ) -> dict:
        """Sets and persists the global keyboard hotkey for cycling HUD tabs while Game Mode is active."""
        clean_hk = str(hotkey_str or "").strip()
        mods = [str(m) for m in (modifiers or []) if str(m).strip()]
        vk_val = int(vk) if vk not in (None, "", 0) else None
        if clean_hk and vk_val is None:
            try:
                from core.hotkey_manager import parse_keybind_string
                vk_val, parsed_mods = parse_keybind_string(clean_hk)
                if not mods:
                    mods = parsed_mods
            except Exception:
                vk_val = None
        if not clean_hk:
            vk_val = None
            mods = []
        with self._config_lock:
            ui_cfg = self._config.setdefault("ui", {})
            ui_cfg["hud_tab_cycle_hotkey"] = clean_hk
            ui_cfg["hud_tab_cycle_key_display"] = clean_hk
            ui_cfg["hud_tab_cycle_vk"] = vk_val
            ui_cfg["hud_tab_cycle_modifiers"] = mods
            if getattr(self, "_config_path", None):
                save_config_atomic(self._config, self._config_path)
        self._sync_hotkey_manager_from_config()
        return {
            "success": True,
            "hotkey": clean_hk,
            "vk": vk_val,
            "modifiers": mods,
        }

    def reset_hud_tab_cycle_hotkey(self) -> dict:
        """Clears the global keyboard hotkey for cycling HUD tabs."""
        return self.set_hud_tab_cycle_hotkey("", None, [])

    def capture_hud_tab_cycle_controller_button(self, timeout_sec: float = 10.0) -> dict:
        """Waits for a Gamepad/HOTAS button press and binds it to HUD tab cycling."""
        res = self.capture_ptt_controller_button(timeout_sec=timeout_sec)
        if isinstance(res, dict) and res.get("success") and res.get("binding"):
            binding = str(res["binding"]).strip()
            display = str(res.get("display") or binding).strip()
            with self._config_lock:
                ui_cfg = self._config.setdefault("ui", {})
                ui_cfg["hud_tab_cycle_controller_binding"] = binding
                ui_cfg["hud_tab_cycle_controller_display"] = display
                if getattr(self, "_config_path", None):
                    save_config_atomic(self._config, self._config_path)
            self._sync_hotkey_manager_from_config()
        return res

    def clear_hud_tab_cycle_controller_binding(self) -> dict:
        """Clears the Controller/HOTAS binding for HUD tab cycling."""
        with self._config_lock:
            ui_cfg = self._config.setdefault("ui", {})
            ui_cfg["hud_tab_cycle_controller_binding"] = ""
            ui_cfg["hud_tab_cycle_controller_display"] = ""
            if getattr(self, "_config_path", None):
                save_config_atomic(self._config, self._config_path)
        self._sync_hotkey_manager_from_config()
        return {"success": True, "binding": "", "display": ""}

    def get_game_hud_tab_settings(self, game_id: str) -> dict:
        """Returns HUD tabs metadata, resolved & default voice commands, and global cycle bindings."""
        gid = str(game_id or "").strip()
        prof = self.game_mgr.get_profile(gid) if (gid and hasattr(self, "game_mgr") and self.game_mgr) else None
        try:
            from core.game_modules import get_game_hud_panel, resolve_hud_tab_voice_commands
            info = get_game_hud_panel(gid, profile=prof, include_html=False) if gid else {}
            default_cmds = resolve_hud_tab_voice_commands(gid, profile=None) if gid else {}
        except Exception:
            info = {}
            default_cmds = {}
        user_overrides = (
            self.game_mgr.get_hud_tab_voice_commands(gid)
            if (gid and hasattr(self, "game_mgr") and self.game_mgr and hasattr(self.game_mgr, "get_hud_tab_voice_commands"))
            else {}
        )
        ui_cfg = (self.get_raw_config() or {}).get("ui", {}) or {}
        return {
            "success": True,
            "game_id": gid,
            "has_panel": bool(info.get("has_panel")),
            "hud_tabs": info.get("hud_tabs") or [],
            "default_voice_commands": default_cmds,
            "voice_commands": info.get("voice_commands") or default_cmds,
            "user_overrides": user_overrides,
            "has_user_overrides": bool(user_overrides),
            "cycle_hotkey": str(ui_cfg.get("hud_tab_cycle_hotkey") or ""),
            "cycle_vk": ui_cfg.get("hud_tab_cycle_vk"),
            "cycle_modifiers": list(ui_cfg.get("hud_tab_cycle_modifiers") or []),
            "cycle_controller_binding": str(ui_cfg.get("hud_tab_cycle_controller_binding") or ""),
            "cycle_controller_display": str(ui_cfg.get("hud_tab_cycle_controller_display") or ""),
        }

    def save_game_hud_tab_settings(self, game_id: str, payload: Optional[dict] = None) -> dict:
        """Persists or resets per-game HUD tab voice command overrides and returns refreshed settings."""
        gid = str(game_id or "").strip()
        if not gid or not hasattr(self, "game_mgr") or not self.game_mgr:
            return {"success": False, "error": "GameManager not initialized or missing game_id."}
        data = payload if isinstance(payload, dict) else {}
        if data.get("reset"):
            res = self.game_mgr.reset_hud_tab_voice_commands(gid)
        elif data.get("tab_id"):
            tab_id = str(data.get("tab_id") or "").strip().lower()
            raw_phrases = data.get("phrases")
            if isinstance(raw_phrases, str):
                phrases = [p.strip() for p in raw_phrases.split(",") if p.strip()]
            elif isinstance(raw_phrases, (list, tuple)):
                phrases = [str(p or "").strip() for p in raw_phrases if str(p or "").strip()]
            else:
                phrases = []
            if not phrases:
                return {"success": False, "error": "Enter at least one voice phrase."}
            cur = dict(self.game_mgr.get_hud_tab_voice_commands(gid) or {})
            cur[tab_id] = phrases
            res = self.game_mgr.set_hud_tab_voice_commands(gid, cur)
        else:
            cmds = data.get("voice_commands") if isinstance(data.get("voice_commands"), dict) else data
            res = self.game_mgr.set_hud_tab_voice_commands(gid, cmds)
        if not res.get("success"):
            return res
        return self.get_game_hud_tab_settings(gid)

    def reset_game_hud_tab_settings(self, game_id: str) -> dict:
        """Resets per-game HUD tab voice command overrides back to module defaults."""
        gid = str(game_id or "").strip()
        if not gid or not hasattr(self, "game_mgr") or not self.game_mgr:
            return {"success": False, "error": "GameManager not initialized or missing game_id."}
        res = self.game_mgr.reset_hud_tab_voice_commands(gid)
        if not res.get("success"):
            return res
        return self.get_game_hud_tab_settings(gid)

    def get_game_confirmation_level(self, game_id: str = "") -> dict:
        """Returns the per-game Action Confirmation level ('silent' | 'succinct' | 'verbose')."""
        lvl = self.game_mgr.get_confirmation_level(game_id or None) if hasattr(self.game_mgr, "get_confirmation_level") else "verbose"
        return {"success": True, "game_id": game_id, "level": lvl}

    def set_game_confirmation_level(self, game_id: str = "", level: str = "verbose") -> dict:
        """Persists the per-game Action Confirmation level ('silent' | 'succinct' | 'verbose')."""
        if not hasattr(self.game_mgr, "set_confirmation_level"):
            return {"success": False, "error": "Confirmation level not supported."}
        res = self.game_mgr.set_confirmation_level(game_id or None, level)
        if res.get("success"):
            try:
                self._on_engine_event("confirmation_level_changed", {"game_id": res.get("game_id", game_id), "level": res["level"]})
            except Exception:
                pass
        return res

    def set_game_response_length(self, game_id: str = "", level: str = "balanced") -> dict:
        """Persists the per-game Co-Pilot Response Length ('concise' | 'balanced' | 'detailed')."""
        if not hasattr(self.game_mgr, "set_response_length"):
            return {"success": False, "error": "Response length not supported."}
        return self.game_mgr.set_response_length(game_id or None, level)

    def get_game_stt_lexicon(self, game_id: str) -> dict:
        """Returns unified STT Lexicon entries (module defaults + manual/auto-learned) for a game profile."""
        if not game_id:
            return {"success": False, "entries": []}
        return {"success": True, "entries": self.game_mgr.get_stt_lexicon(game_id)}

    def add_game_stt_lexicon_entry(self, game_id: str, heard: str, corrected: str) -> dict:
        """Adds or updates a manual STT Lexicon correction for a game profile."""
        if not game_id:
            return {"success": False, "error": "Missing game_id."}
        return self.game_mgr.add_stt_lexicon_entry(game_id, heard, corrected, source="manual")

    def delete_game_stt_lexicon_entry(self, game_id: str, heard: str) -> dict:
        """Removes (or suppresses if module default) an STT Lexicon correction for a game profile."""
        if not game_id:
            return {"success": False, "error": "Missing game_id."}
        return self.game_mgr.delete_stt_lexicon_entry(game_id, heard)

    def get_audio_ducking_settings(self) -> dict:

        """Retrieves current audio ducking settings."""

        settings = getattr(self.engine, "settings", None)

        if settings is None or not isinstance(settings, dict):

            from core.config import load_settings

            settings = load_settings()

        cfg = settings.get("audio_ducking", {})

        return {

            "enabled": cfg.get("enabled", True),

            "duck_percentage": cfg.get("duck_percentage", 60),

            "duck_on_listening": bool(cfg.get("duck_on_listening", False)),

            "app_defaults": dict(cfg.get("app_defaults", {}) or {}),

        }



    def update_audio_ducking_settings(
        self,
        enabled: bool,
        duck_percentage: int,
        duck_on_listening: Optional[bool] = None,
        app_defaults: Optional[dict] = None,
    ) -> dict:

        """Persists and updates audio ducking parameters in engine settings and runtime service."""

        if not hasattr(self.engine, "settings") or not isinstance(self.engine.settings, dict):

            from core.config import load_settings

            self.engine.settings = load_settings()



        if "audio_ducking" not in self.engine.settings:

            self.engine.settings["audio_ducking"] = {}



        self.engine.settings["audio_ducking"]["enabled"] = bool(enabled)

        self.engine.settings["audio_ducking"]["duck_percentage"] = int(duck_percentage)

        if duck_on_listening is not None:

            self.engine.settings["audio_ducking"]["duck_on_listening"] = bool(duck_on_listening)

        normalized_defaults = None
        if app_defaults is not None:
            from core.audio_ducking_service import AudioDuckingService
            normalized_defaults = AudioDuckingService._normalize_app_defaults(app_defaults)
            self.engine.settings["audio_ducking"]["app_defaults"] = normalized_defaults



        if hasattr(self.engine, "save_settings") and callable(self.engine.save_settings):

            self.engine.save_settings()

        else:

            from core.config import save_settings

            save_settings(self.engine.settings)



        if hasattr(self.engine, "audio_ducking_service") and self.engine.audio_ducking_service:

            if normalized_defaults is not None:
                self.engine.audio_ducking_service.update_settings(
                    enabled=bool(enabled),
                    duck_percentage=int(duck_percentage),
                    app_defaults=normalized_defaults,
                )
            else:
                self.engine.audio_ducking_service.update_settings(
                    enabled=bool(enabled),
                    duck_percentage=int(duck_percentage)
                )



        return {"status": "success", "settings": self.engine.settings["audio_ducking"]}

    def get_active_audio_sessions(self) -> dict:
        """Lists active non-system audio apps across all active render devices with current and pinned volumes."""
        duck_svc = getattr(self.engine, "audio_ducking_service", None)
        if not duck_svc or not hasattr(duck_svc, "list_active_audio_apps"):
            return {"status": "success", "apps": []}
        try:
            apps = duck_svc.list_active_audio_apps()
            return {"status": "success", "apps": apps}
        except Exception as e:
            return {"status": "error", "error": str(e), "apps": []}

    def set_audio_ducking_app_default(self, proc_name: str, volume_pct: int) -> dict:
        """Pins an explicit baseline restore volume percentage (0-100) for a process name."""
        key = str(proc_name or "").strip().lower()
        if not key:
            return {"status": "error", "error": "Process name is required."}
        try:
            pct = max(0, min(100, int(round(float(volume_pct)))))
        except Exception:
            return {"status": "error", "error": "Invalid volume percentage."}

        cfg = self.get_audio_ducking_settings()
        defaults = dict(cfg.get("app_defaults") or {})
        defaults[key] = pct
        res = self.update_audio_ducking_settings(
            enabled=bool(cfg.get("enabled", True)),
            duck_percentage=int(cfg.get("duck_percentage", 60)),
            duck_on_listening=bool(cfg.get("duck_on_listening", False)),
            app_defaults=defaults,
        )
        return {
            "status": "success",
            "proc_name": key,
            "volume_pct": pct,
            "app_defaults": dict((res.get("settings") or {}).get("app_defaults") or {}),
        }

    def remove_audio_ducking_app_default(self, proc_name: str) -> dict:
        """Removes a pinned per-app baseline volume override."""
        key = str(proc_name or "").strip().lower()
        cfg = self.get_audio_ducking_settings()
        defaults = dict(cfg.get("app_defaults") or {})
        defaults.pop(key, None)
        res = self.update_audio_ducking_settings(
            enabled=bool(cfg.get("enabled", True)),
            duck_percentage=int(cfg.get("duck_percentage", 60)),
            duck_on_listening=bool(cfg.get("duck_on_listening", False)),
            app_defaults=defaults,
        )
        return {
            "status": "success",
            "removed": key,
            "app_defaults": dict((res.get("settings") or {}).get("app_defaults") or {}),
        }

    def restore_audio_ducking_defaults(self) -> dict:
        """Immediately restores all ducked/orphaned sessions and applies pinned per-app defaults."""
        duck_svc = getattr(self.engine, "audio_ducking_service", None)
        if not duck_svc:
            return {"status": "error", "error": "Audio ducking service unavailable.", "updated": 0}
        try:
            if hasattr(duck_svc, "restore_to_defaults"):
                updated = int(duck_svc.restore_to_defaults() or 0)
            else:
                duck_svc.restore_all()
                updated = 0
            return {"status": "success", "updated": updated}
        except Exception as e:
            return {"status": "error", "error": str(e), "updated": 0}

    def save_hardware_telemetry_settings(
        self,
        alerts_enabled: bool,
        cpu_temp_threshold_c: int,
        gpu_temp_threshold_c: int,
        vram_threshold_pct: int,
        sustained_seconds: Optional[int] = None
    ) -> dict:
        """Persists and hot-updates CPU/GPU thermal, VRAM, and sustained-duration warning settings."""
        with self._config_lock:
            hw_cfg = self._config.setdefault("hardware_telemetry", {})
            hw_cfg["alerts_enabled"] = bool(alerts_enabled)
            hw_cfg["verbal_warnings"] = bool(alerts_enabled)
            hw_cfg["cpu_temp_alert_threshold_c"] = int(float(cpu_temp_threshold_c))
            hw_cfg["gpu_temp_alert_threshold_c"] = int(float(gpu_temp_threshold_c))
            hw_cfg["vram_alert_threshold_pct"] = int(float(vram_threshold_pct))
            if sustained_seconds is not None:
                hw_cfg["alert_sustained_seconds"] = max(5, min(30, int(float(sustained_seconds))))
            else:
                hw_cfg.setdefault("alert_sustained_seconds", 15)
            save_config_atomic(self._config, self._config_path)

        engine_inst = getattr(self, "_engine", None) or getattr(self, "engine", None)
        try:
            from core.config import load_settings, save_settings
            if engine_inst and hasattr(engine_inst, "settings") and isinstance(engine_inst.settings, dict):
                engine_inst.settings.setdefault("hardware_telemetry", {}).update(hw_cfg)
                save_settings(engine_inst.settings)
            else:
                s_data = load_settings()
                s_data.setdefault("hardware_telemetry", {}).update(hw_cfg)
                save_settings(s_data)
            if engine_inst and hasattr(engine_inst, "hardware_service") and engine_inst.hardware_service:
                engine_inst.hardware_service.update_alert_settings(
                    alerts_enabled=hw_cfg["alerts_enabled"],
                    cpu_temp_threshold_c=hw_cfg["cpu_temp_alert_threshold_c"],
                    gpu_temp_threshold_c=hw_cfg["gpu_temp_alert_threshold_c"],
                    vram_threshold_pct=hw_cfg["vram_alert_threshold_pct"],
                    sustained_seconds=hw_cfg["alert_sustained_seconds"],
                )
        except Exception as e:
            logger.debug(f"[GUI_BRIDGE] save_hardware_telemetry_settings error: {e}")

        return {"success": True, "hardware_telemetry": hw_cfg}

    # ------------------------------------------------------------------
    # Projects Workspace & NotebookLM Cloud RAG Endpoints
    # ------------------------------------------------------------------
    def get_projects_data(self) -> Dict[str, Any]:
        projects = self.project_service.data.get("projects", {})
        for pid, proj in list(projects.items()):
            nb = proj.get("notebooklm", {})
            if nb.get("sync_enabled"):
                try:
                    self.project_service.sync_with_google_drive(pid)
                except Exception as e:
                    logger.debug(f"[GUI_BRIDGE] Google Drive sync warning for '{pid}': {e}")
                if not nb.get("notebook_id"):
                    nb_id = self._ensure_project_cloud_store(pid)
                    if nb_id:
                        try:
                            p_dir = self.project_service.get_project_dir(pid)
                            files = self.project_service.list_files(pid)
                            sources = [
                                {"displayName": f["filename"], "filePath": os.path.join(p_dir, f["filename"])}
                                for f in files
                                if f.get("filename") and os.path.exists(os.path.join(p_dir, f["filename"]))
                            ]
                            if sources:
                                self._run_async_coro(
                                    self.notebooklm_service.batch_create_sources(nb_id, sources),
                                    close_services=(self.notebooklm_service,),
                                )
                        except Exception as e:
                            logger.debug(f"[GUI_BRIDGE] Auto-heal cloud sync warning for '{pid}': {e}")
        return {
            "active_project": self.project_service.data.get("active_project"),
            "projects": self.project_service.data.get("projects", {}),
            "google_drive_root": self.project_service.find_google_drive_root(),
        }

    def set_active_project(self, project_id: str) -> Dict[str, Any]:
        if project_id in self.project_service.data["projects"]:
            self.project_service.data["active_project"] = project_id
            self.project_service.save_manifest()
            proj_name = self.project_service.data["projects"][project_id].get("name", project_id)
            history = []
            if hasattr(self, "_engine") and self._engine and hasattr(self._engine, "set_active_workspace"):
                try:
                    history = self._engine.set_active_workspace("project", project_id, proj_name)
                except Exception as e:
                    logger.debug(f"[GUI_BRIDGE] set_active_workspace error: {e}")
            elif hasattr(self, "_engine") and self._engine and hasattr(self._engine, "invalidate_live_session"):
                try:
                    self._engine.invalidate_live_session(reason=f"Active Project Changed: {project_id}")
                except Exception:
                    pass
            formatted = self._format_history_turns(history)
            return {"status": "success", "active_project": project_id, "history": formatted}
        return {"status": "error", "message": "Project not found"}

    def create_project(self, project_id: str, name: str, description: str = "", instructions: str = "") -> Dict[str, Any]:
        res = self.project_service.create_project(project_id, name, description, instructions)
        if res.get("status") == "success":
            pid = res["project"]["id"]
            self.project_service.data["active_project"] = pid
            self.project_service.save_manifest()
        return res

    def _ensure_project_cloud_store(self, project_id: str) -> Optional[str]:
        """Ensures the project has a linked Gemini Cloud FileSearchStore and returns its store name."""
        if not hasattr(self, "notebooklm_service") or not self.notebooklm_service:
            return None
        if not self.notebooklm_service.is_configured():
            try:
                enc = self._config.get("api", {}).get("api_key_encrypted", "")
                if enc:
                    self.notebooklm_service.api_key = unprotect_secret(enc) or ""
            except Exception:
                pass
        if not self.notebooklm_service.is_configured():
            return None

        proj = self.project_service.data.get("projects", {}).get(project_id, {})
        nb = proj.get("notebooklm", {})
        nb_id = nb.get("notebook_id")
        if not nb_id:
            try:
                nb_resp = self._run_async_coro(
                    self.notebooklm_service.create_notebook(proj.get("name", project_id)),
                    close_services=(self.notebooklm_service,),
                )
                if isinstance(nb_resp, dict):
                    nb_id = nb_resp.get("name") or nb_resp.get("notebookId") or nb_resp.get("id")
                    if nb_id:
                        self.project_service.update_project(project_id, notebook_id=nb_id)
            except Exception as e:
                logger.debug(f"[GUI_BRIDGE] Auto-create cloud store warning: {e}")
        return nb_id

    def update_project(
        self,
        project_id: str,
        name: Optional[str] = None,
        description: Optional[str] = None,
        custom_instructions: Optional[str] = None,
        sync_enabled: Optional[bool] = None,
        notebook_id: Optional[str] = None,
        reasoning_mode: Optional[str] = None,
        max_steps: Optional[int] = None,
    ) -> Dict[str, Any]:
        res = self.project_service.update_project(
            project_id=project_id,
            name=name,
            description=description,
            custom_instructions=custom_instructions,
            sync_enabled=sync_enabled,
            notebook_id=notebook_id,
            reasoning_mode=reasoning_mode,
            max_steps=max_steps,
        )
        if res.get("status") == "success" and sync_enabled:
            self.sync_project(project_id)
            res["project"] = self.project_service.data.get("projects", {}).get(project_id, res.get("project"))
        if res.get("status") == "success":
            try:
                self._on_engine_event("project_update", {"project_id": project_id})
                self._broadcast_companion_tabs_updated()
            except Exception:
                pass
        return res

    def sync_project(self, project_id: str) -> Dict[str, Any]:
        """
        Triggers an immediate two-way Google Drive sync + Gemini Cloud RAG sync for the project.
        """
        if project_id not in self.project_service.data.get("projects", {}):
            return {"status": "error", "message": f"Project '{project_id}' not found."}

        drive_res = self.project_service.sync_with_google_drive(project_id)
        nb_id = self._ensure_project_cloud_store(project_id)
        cloud_synced = False
        if nb_id:
            try:
                p_dir = self.project_service.get_project_dir(project_id)
                files = self.project_service.list_files(project_id)
                sources = []
                for fmeta in files:
                    fname = fmeta.get("filename")
                    fpath = os.path.join(p_dir, fname) if fname else ""
                    if fpath and os.path.exists(fpath):
                        sources.append({"displayName": fname, "filePath": fpath})
                if sources:
                    cloud_synced = bool(
                        self._run_async_coro(
                            self.notebooklm_service.batch_create_sources(nb_id, sources),
                            close_services=(self.notebooklm_service,),
                        )
                    )
                else:
                    cloud_synced = True
            except Exception as e:
                logger.debug(f"[GUI_BRIDGE] sync_project cloud sync warning: {e}")

        proj = self.project_service.data.get("projects", {}).get(project_id, {})
        return {
            "status": "success",
            "project": proj,
            "files": self.project_service.list_files(project_id),
            "drive_sync": drive_res,
            "cloud_synced": cloud_synced,
        }

    def open_project_drive_folder(self, project_id: str) -> Dict[str, Any]:
        """Opens the project's synced Google Drive folder (or local folder fallback) in Windows File Explorer."""
        drive_dir = self.project_service.get_drive_project_dir(project_id)
        target_dir = drive_dir if drive_dir else self.project_service.get_project_dir(project_id)
        try:
            os.makedirs(target_dir, exist_ok=True)
            if hasattr(os, "startfile"):
                os.startfile(target_dir)
            return {"status": "success", "path": target_dir}
        except Exception as e:
            return {"status": "error", "message": str(e)}

    def open_project_notebooklm(self, project_id: Optional[str] = None) -> Dict[str, Any]:
        """Opens Google NotebookLM web interface in the default browser."""
        import webbrowser
        url = "https://notebooklm.google.com"
        if project_id and project_id in self.project_service.data.get("projects", {}):
            custom_url = self.project_service.data["projects"][project_id].get("notebooklm", {}).get("web_url")
            if custom_url:
                url = custom_url
        try:
            webbrowser.open(url)
            return {"status": "success", "url": url}
        except Exception as e:
            return {"status": "error", "message": str(e)}

    def delete_project(self, project_id: str) -> Dict[str, Any]:
        proj = self.project_service.data.get("projects", {}).get(project_id, {})
        nb_id = proj.get("notebooklm", {}).get("notebook_id")
        if nb_id and hasattr(self, "notebooklm_service") and self.notebooklm_service and self.notebooklm_service.is_configured():
            try:
                self._run_async_coro(
                    self.notebooklm_service.delete_notebook(nb_id),
                    close_services=(self.notebooklm_service,),
                )
            except Exception:
                pass
        ok = self.project_service.delete_project(project_id)
        return {
            "status": "success" if ok else "error",
            "deleted": ok,
            "active_project": self.project_service.data.get("active_project")
        }

    def list_project_files(self, project_id: str) -> List[Dict[str, Any]]:
        return self.project_service.list_files(project_id)

    def upload_project_file(self, project_id: str, filename: str, base64_content: str) -> Dict[str, Any]:
        import base64
        raw_bytes = base64.b64decode(base64_content)
        meta = self.project_service.add_file(project_id, filename, raw_bytes)
        p_data = self.project_service.data.get("projects", {}).get(project_id, {})
        nb_cfg = p_data.get("notebooklm", {})
        if nb_cfg.get("sync_enabled"):
            nb_id = self._ensure_project_cloud_store(project_id)
            if nb_id:
                try:
                    p_dir = self.project_service.get_project_dir(project_id)
                    saved_fname = meta.get("filename", filename)
                    fpath = os.path.join(p_dir, saved_fname)
                    self._run_async_coro(
                        self.notebooklm_service.batch_create_sources(
                            nb_id,
                            [{"displayName": saved_fname, "filePath": fpath}]
                        ),
                        close_services=(self.notebooklm_service,),
                    )
                except Exception as e:
                    logger.debug(f"[GUI_BRIDGE] Cloud file sync warning: {e}")
        try:
            self._on_engine_event("project_update", {"project_id": project_id})
            self._broadcast_companion_tabs_updated()
        except Exception:
            pass
        return {"status": "success", "file": meta}

    def delete_project_file(self, project_id: str, filename: str) -> Dict[str, Any]:
        ok = self.project_service.delete_file(project_id, filename)
        if ok:
            try:
                self._on_engine_event("project_update", {"project_id": project_id})
                self._broadcast_companion_tabs_updated()
            except Exception:
                pass
        return {"status": "success" if ok else "error", "deleted": ok}

    def pick_and_upload_project_files(self, project_id: str) -> Dict[str, Any]:
        """Opens a native File Explorer picker to upload one or more documents into the active project."""
        if not project_id or project_id not in self.project_service.data.get("projects", {}):
            return {"status": "error", "message": "Please create or select a project first."}
        try:
            import webview
            win = getattr(self, "_window", None)
            if not win:
                return {"status": "error", "message": "Main window not available for file picker."}
            selected = win.create_file_dialog(
                webview.OPEN_DIALOG,
                allow_multiple=True,
                file_types=(
                    "All files (*.*)",
                    "Images (*.png;*.jpg;*.jpeg;*.webp;*.gif;*.bmp;*.svg;*.ico;*.tif;*.tiff)",
                    "Supported Documents (*.pdf;*.docx;*.doc;*.xlsx;*.xls;*.pptx;*.ppt;*.md;*.txt;*.csv;*.rtf;*.json;*.py;*.js;*.html)",
                ),
            )
            if not selected:
                return {"status": "cancelled", "uploaded": []}
            paths = list(selected) if isinstance(selected, (list, tuple)) else [str(selected)]
            uploaded_metas: List[Dict[str, Any]] = []
            for fp in paths:
                if not fp or not os.path.isfile(fp):
                    continue
                with open(fp, "rb") as f:
                    raw_bytes = f.read()
                fname = os.path.basename(fp)
                meta = self.project_service.add_file(project_id, fname, raw_bytes, source_type="upload")
                uploaded_metas.append(meta)

            if uploaded_metas:
                p_data = self.project_service.data.get("projects", {}).get(project_id, {})
                nb_cfg = p_data.get("notebooklm", {})
                if nb_cfg.get("sync_enabled"):
                    nb_id = self._ensure_project_cloud_store(project_id)
                    if nb_id:
                        try:
                            p_dir = self.project_service.get_project_dir(project_id)
                            sources = [
                                {"displayName": m["filename"], "filePath": os.path.join(p_dir, m["filename"])}
                                for m in uploaded_metas
                                if os.path.exists(os.path.join(p_dir, m["filename"]))
                            ]
                            if sources:
                                self._run_async_coro(
                                    self.notebooklm_service.batch_create_sources(nb_id, sources),
                                    close_services=(self.notebooklm_service,),
                                )
                        except Exception as e:
                            logger.debug(f"[GUI_BRIDGE] Cloud picker sync warning: {e}")
                try:
                    self._on_engine_event("project_update", {"project_id": project_id})
                    self._broadcast_companion_tabs_updated()
                except Exception:
                    pass
            return {"status": "success", "uploaded": uploaded_metas, "count": len(uploaded_metas)}
        except Exception as e:
            logger.error(f"[GUI_BRIDGE] pick_and_upload_project_files error: {e}", exc_info=True)
            return {"status": "error", "message": str(e)}

    def get_project_file_preview(self, project_id: str, filename: str) -> Dict[str, Any]:
        """Renders a local project file into print-ready HTML for the in-app Document Preview modal."""
        try:
            target = self.project_service.resolve_project_file_path(project_id, filename)
        except PermissionError:
            logger.warning(f"[GUI_BRIDGE SECURITY] Blocked path traversal in get_project_file_preview: {filename}")
            return {"status": "error", "message": "Access denied: invalid project file path."}
        if not os.path.exists(target):
            return {"status": "error", "message": f"File '{filename}' does not exist on disk."}
        try:
            from core.document_viewer import render_file_preview
            return render_file_preview(target, filename=os.path.basename(target))
        except Exception as e:
            logger.error(f"[GUI_BRIDGE] Failed previewing project file '{filename}': {e}")
            return {"status": "error", "message": str(e)}

    def copy_project_file_rich_html(self, project_id: str, filename: str) -> Dict[str, Any]:
        """Copies a project Markdown/text file as rich CF_HTML + plain text for Word or Google Docs."""
        try:
            target = self.project_service.resolve_project_file_path(project_id, filename)
        except PermissionError:
            return {"status": "error", "message": "Access denied: invalid project file path."}
        if not os.path.exists(target):
            return {"status": "error", "message": f"File '{filename}' does not exist on disk."}
        try:
            from tools.clipboard import copy_markdown_as_rich_html, set_clipboard_text
            ext = os.path.splitext(target)[1].lower()
            if ext in (".md", ".markdown", ".txt"):
                with open(target, "r", encoding="utf-8", errors="replace") as f:
                    text = f.read()
            else:
                text = self.project_service.extract_file_text(target) or ""
            ok = copy_markdown_as_rich_html(text) if ext in (".md", ".markdown") else False
            if not ok:
                ok = set_clipboard_text(text)
            return {"success": bool(ok)}
        except Exception as e:
            logger.error(f"[GUI_BRIDGE] copy_project_file_rich_html error: {e}")
            return {"success": False, "error": str(e)}

    def open_project_file(self, project_id: str, filename: str) -> Dict[str, Any]:
        """Opens a local project document using the operating system's default viewer."""
        try:
            target = self.project_service.resolve_project_file_path(project_id, filename)
        except PermissionError:
            logger.warning(f"[GUI_BRIDGE SECURITY] Blocked path traversal in open_project_file: {filename}")
            return {"status": "error", "message": "Access denied: invalid project file path."}
        if not os.path.exists(target):
            return {"status": "error", "message": f"File '{filename}' does not exist on disk."}
        try:
            if hasattr(os, "startfile"):
                os.startfile(target)
            else:
                import subprocess, sys
                if sys.platform == "darwin":
                    subprocess.Popen(["open", target])
                else:
                    subprocess.Popen(["xdg-open", target])
            logger.info(f"[GUI_BRIDGE] Opened local project file: {target}")
            return {"status": "success", "path": target}
        except Exception as e:
            logger.error(f"[GUI_BRIDGE] Failed to open project file '{filename}': {e}")
            return {"status": "error", "message": str(e)}

    def open_project_file_location(self, project_id: str, filename: str) -> Dict[str, Any]:
        """Reveals the project file in Windows File Explorer with the item selected."""
        p_dir = self.project_service.get_project_dir(project_id)
        try:
            target = self.project_service.resolve_project_file_path(project_id, filename)
        except PermissionError:
            logger.warning(f"[GUI_BRIDGE SECURITY] Blocked path traversal in open_project_file_location: {filename}")
            return {"status": "error", "message": "Access denied: invalid project file path."}
        try:
            if sys.platform == "win32" and os.path.exists(target):
                import subprocess
                subprocess.Popen(["explorer.exe", f"/select,{os.path.normpath(target)}"])
            elif os.path.exists(p_dir):
                if hasattr(os, "startfile"):
                    os.startfile(p_dir)
                else:
                    import subprocess, sys
                    if sys.platform == "darwin":
                        subprocess.Popen(["open", p_dir])
                    else:
                        subprocess.Popen(["xdg-open", p_dir])
            return {"status": "success"}
        except Exception as e:
            logger.error(f"[GUI_BRIDGE] Failed to reveal file '{filename}': {e}")
            return {"status": "error", "message": str(e)}

    def open_external_url(self, url: str) -> Dict[str, Any]:
        """Opens an external HTTP/HTTPS website URL in the user's default browser."""
        import urllib.parse
        import webbrowser
        clean_url = (url or "").strip()
        if not clean_url:
            return {"status": "error", "message": "No URL provided."}
        if "://" not in clean_url and not clean_url.lower().startswith(("mailto:", "javascript:", "file:", "data:", "vbscript:")):
            clean_url = "https://" + clean_url
        parsed = urllib.parse.urlparse(clean_url)
        if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
            logger.warning(f"[GUI_BRIDGE SECURITY] Blocked non-HTTP(S) external URL: {clean_url!r}")
            return {"status": "error", "message": "Only http:// and https:// URLs are permitted."}
        try:
            webbrowser.open(clean_url)
            logger.info(f"[GUI_BRIDGE] Opened external URL: {clean_url}")
            return {"status": "success", "url": clean_url}
        except Exception as e:
            logger.error(f"[GUI_BRIDGE] Failed to open external URL '{clean_url}': {e}")
            return {"status": "error", "message": str(e)}

    def read_project_file(self, project_id: str, filename: str) -> Dict[str, Any]:
        try:
            target = self.project_service.resolve_project_file_path(project_id, filename)
        except PermissionError:
            logger.warning(f"[GUI_BRIDGE SECURITY] Blocked path traversal in read_project_file: {filename}")
            return {"status": "error", "message": "Access denied: invalid project file path."}
        if not os.path.exists(target):
            return {"status": "error", "message": "File not found"}
        try:
            content = self.project_service.extract_file_text(target)
            return {"status": "success", "filename": filename, "content": content}
        except Exception as e:
            return {"status": "error", "message": str(e)}

    def _post_import_url_sync(self, project_id: str, res: Dict[str, Any]) -> None:
        p_data = self.project_service.data.get("projects", {}).get(project_id, {})
        if p_data.get("notebooklm", {}).get("sync_enabled"):
            nb_id = self._ensure_project_cloud_store(project_id)
            meta = res.get("metadata") or res.get("file") or {}
            saved_fname = meta.get("filename")
            if nb_id and saved_fname:
                try:
                    p_dir = self.project_service.get_project_dir(project_id)
                    fpath = os.path.join(p_dir, saved_fname)
                    self._run_async_coro(
                        self.notebooklm_service.batch_create_sources(
                            nb_id,
                            [{"displayName": saved_fname, "filePath": fpath}]
                        ),
                        close_services=(self.notebooklm_service,),
                    )
                except Exception as e:
                    logger.debug(f"[GUI_BRIDGE] Cloud URL sync warning: {e}")
        try:
            self._on_engine_event("project_update", {"project_id": project_id})
            self._broadcast_companion_tabs_updated()
        except Exception:
            pass

    def import_project_url(self, project_id: str, url: str) -> Dict[str, Any]:
        logger.info(f"[GUI_BRIDGE] import_project_url project='{project_id}' url='{url}'")
        try:
            res = self._run_async_coro(
                self.project_service.import_url(project_id, url),
                close_services=(self.project_service,),
                timeout=45.0,
            )
        except Exception as exc:
            err_detail = str(exc).strip() or type(exc).__name__
            logger.error(f"[GUI_BRIDGE] import_project_url failed for '{url}': {err_detail}")
            return {"status": "error", "message": f"Failed to import URL: {err_detail}"}
        if res.get("status") == "success":
            self._post_import_url_sync(project_id, res)
        return res

    def save_project_url_reference(
        self,
        project_id: str,
        url: str,
        title: str = "",
        content: str = "",
    ) -> Dict[str, Any]:
        logger.info(f"[GUI_BRIDGE] save_project_url_reference project='{project_id}' url='{url}'")
        try:
            res = self.project_service.save_url_reference(
                project_id=project_id,
                url=url,
                title=title,
                content=content,
            )
        except Exception as exc:
            err_detail = str(exc).strip() or type(exc).__name__
            logger.error(f"[GUI_BRIDGE] save_project_url_reference failed for '{url}': {err_detail}")
            return {"status": "error", "message": f"Failed to save URL reference: {err_detail}"}
        if res.get("status") == "success":
            self._post_import_url_sync(project_id, res)
        return res

    # ------------------------------------------------------------------
    # Universal Tabletop Roleplaying Engine (Role Play Tab) Endpoints
    # ------------------------------------------------------------------
    def get_ttrpg_data(self) -> Dict[str, Any]:
        self.ttrpg_service.load_manifest()
        self.ttrpg_service.load_active_campaign_state()
        active_id = self.ttrpg_service.manifest.get("active_campaign")
        campaigns = self.ttrpg_service.manifest.get("campaigns", {})
        eng = getattr(self, "_engine", getattr(self, "engine", None))
        is_adv = bool(getattr(eng, "is_ttrpg_session_active", lambda: False)())

        world_state = None
        world_context = ""
        if active_id:
            try:
                from core.campaign.campaign_manager import CampaignManager
                c_mgr = CampaignManager(campaign_id=active_id, storage_root=self.ttrpg_service.data_dir)
                world_state = c_mgr.serialize_manifest()
                world_context = c_mgr.generate_prompt_context()
            except Exception as e:
                logger.debug(f"[GUIBridge] World state load error for '{active_id}': {e}")

        from core.model_discovery import get_ttrpg_model_options
        with self._config_lock:
            ttrpg_ep = (
                self._config.get("ttrpg_model_endpoint")
                or self._config.get("api", {}).get("ttrpg_model_id")
                or "gemini-helium:medium"
            )

        return {
            "active_campaign": active_id,
            "campaigns": campaigns,
            "active_campaign_meta": campaigns.get(active_id) if active_id else None,
            "dice_mode": campaigns.get(active_id, {}).get("dice_mode", "digital") if active_id else "digital",
            "state": self.ttrpg_service.active_state,
            "is_adventure_active": is_adv,
            "ttrpg_model_endpoint": ttrpg_ep,
            "ttrpg_model_options": get_ttrpg_model_options(),
            "projects": self.project_service.data.get("projects", {}) if hasattr(self, "project_service") and self.project_service else {},
            "world_state": world_state,
            "world_context": world_context
        }

    def save_ttrpg_model_endpoint(self, model_endpoint: str) -> Dict[str, Any]:
        """Persists the user's preferred Cortex model/thinking level for TTRPG sessions."""
        chosen = str(model_endpoint or "").strip() or "gemini-helium:medium"
        with self._config_lock:
            self._config["ttrpg_model_endpoint"] = chosen
            self._config.setdefault("api", {})["ttrpg_model_id"] = chosen
            save_config_atomic(self._config, self._config_path)
        eng = getattr(self, "_engine", getattr(self, "engine", None))
        if eng and hasattr(eng, "is_ttrpg_session_active") and eng.is_ttrpg_session_active():
            eng._reset_context_flag = True
        logger.info(f"[TTRPG] Saved preferred DM Engine profile: {chosen}")
        return {"success": True, "ttrpg_model_endpoint": chosen}

    def set_active_campaign(self, campaign_id: str) -> Dict[str, Any]:
        res = self.ttrpg_service.set_active_campaign(campaign_id)
        if res.get("status") == "success":
            try:
                from core.campaign.campaign_manager import CampaignManager
                import tools.campaign_tools as ct
                ct._CAMPAIGN = CampaignManager(campaign_id=campaign_id, storage_root=self.ttrpg_service.data_dir)
            except Exception as e:
                logger.debug(f"[GUIBridge] Failed to update campaign_tools singleton: {e}")

            camp_title = (res.get("campaign") or {}).get("title", campaign_id) if isinstance(res.get("campaign"), dict) else campaign_id
            history = []
            if hasattr(self, "_engine") and self._engine and hasattr(self._engine, "set_active_workspace"):
                try:
                    history = self._engine.set_active_workspace("campaign", campaign_id, camp_title)
                except Exception as e:
                    logger.debug(f"[GUI_BRIDGE] set_active_workspace error: {e}")
            self._on_engine_event("ttrpg_state_updated", res)
            self._broadcast_companion_tabs_updated()
            res["history"] = self._format_history_turns(history)
        return res

    def create_ttrpg_campaign(
        self,
        title: str,
        system_preset: str = "dnd_5e",
        gm_mode: str = "interactive_narrator",
        setting_overview: str = "",
        tone: str = "Gritty, tense, grounded, cinematic",
        difficulty: str = "helpful",
        linked_project_id: str = "",
        initial_files: Optional[List[Dict[str, Any]]] = None,
        byoc_data: Optional[Dict[str, Any]] = None,
        module_adherence: str = "strict",
        dm_voice: str = "",
        dm_accent: str = "",
        npc_voices: Optional[List[Dict[str, Any]]] = None,
        dm_pace: str = "",
        voice_roster_enabled: bool = True,
    ) -> Dict[str, Any]:
        res = self.ttrpg_service.create_campaign(
            title=title,
            system_preset=system_preset,
            gm_mode=gm_mode,
            setting_overview=setting_overview,
            tone=tone,
            difficulty=difficulty,
            linked_project_id=linked_project_id,
            initial_files=initial_files,
            module_adherence=module_adherence,
            dm_voice=dm_voice,
            dm_accent=dm_accent,
            dm_pace=dm_pace,
            voice_roster_enabled=voice_roster_enabled,
            npc_voices=npc_voices,
        )
        if res.get("status") == "success":
            cid = (res.get("campaign") or {}).get("id")
            if cid:
                try:
                    from core.campaign.campaign_manager import CampaignManager
                    from core.campaign.schema import (
                        LocationNode, LocationType, FactionRecord,
                        FactionDisposition, QuestRecord, QuestObjective, QuestStatus
                    )
                    import re
                    c_mgr = CampaignManager(campaign_id=cid, storage_root=self.ttrpg_service.data_dir)
                    c_mgr.manifest.title = (res.get("campaign") or {}).get("title") or title
                    c_mgr.manifest.ruleset = system_preset or "dnd_5e"
                    c_mgr.manifest.premise = setting_overview or f"The adventure begins in {c_mgr.manifest.title}."
                    c_mgr.manifest.difficulty = difficulty or "helpful"
                    c_mgr.manifest.module_adherence = module_adherence or "strict"

                    if byoc_data and isinstance(byoc_data, dict):
                        if byoc_data.get("genre"):
                            c_mgr.manifest.genre = byoc_data["genre"]
                        sliders = byoc_data.get("tone_sliders") or {}
                        if sliders:
                            c_mgr.manifest.tone_sliders.update(sliders)

                        # Starting / Configured Locations
                        loc_list = byoc_data.get("locations") if isinstance(byoc_data.get("locations"), list) else []
                        if byoc_data.get("starting_location"):
                            loc_list.append(byoc_data["starting_location"])
                        for loc_data in loc_list:
                            if not loc_data or not loc_data.get("name"):
                                continue
                            loc_type_str = str(loc_data.get("type", "region")).lower().strip()
                            try:
                                loc_type = LocationType(loc_type_str)
                            except Exception:
                                loc_type = LocationType.REGION
                            raw_hazards = loc_data.get("hazards", "")
                            hazards = [h.strip() for h in raw_hazards.split(",") if h.strip()] if isinstance(raw_hazards, str) else (raw_hazards or [])
                            loc_id = loc_data.get("id") or f"loc_{re.sub(r'[^a-z0-9_]+', '_', loc_data['name'].lower()).strip('_')}"
                            loc_node = LocationNode(
                                id=loc_id,
                                name=loc_data["name"],
                                type=loc_type,
                                description=loc_data.get("description", ""),
                                is_discovered=True,
                                hazards=hazards
                            )
                            c_mgr.add_location(loc_node)

                        # Starting / Configured Factions
                        fac_list = byoc_data.get("factions") if isinstance(byoc_data.get("factions"), list) else []
                        if byoc_data.get("starting_faction"):
                            fac_list.append(byoc_data["starting_faction"])
                        for fac_data in fac_list:
                            if not fac_data or not fac_data.get("name"):
                                continue
                            disp_str = str(fac_data.get("disposition", "neutral")).lower().strip()
                            try:
                                f_disp = FactionDisposition(disp_str)
                            except Exception:
                                f_disp = FactionDisposition.NEUTRAL
                            fac_id = fac_data.get("id") or f"fac_{re.sub(r'[^a-z0-9_]+', '_', fac_data['name'].lower()).strip('_')}"
                            fac_node = FactionRecord(
                                id=fac_id,
                                name=fac_data["name"],
                                disposition=f_disp,
                                influence_score=int(fac_data.get("influence_score", 50)),
                                agenda=fac_data.get("agenda", ""),
                                public_reputation=fac_data.get("public_reputation", fac_data.get("agenda", ""))
                            )
                            c_mgr.manifest.factions[fac_node.id] = fac_node

                        # Starting / Configured Quests
                        quest_list = byoc_data.get("quests") if isinstance(byoc_data.get("quests"), list) else []
                        if byoc_data.get("starting_quest"):
                            quest_list.append(byoc_data["starting_quest"])
                        for quest_data in quest_list:
                            if not quest_data or not quest_data.get("title"):
                                continue
                            q_objs = []
                            for idx, od in enumerate(quest_data.get("objectives", [])):
                                if isinstance(od, str):
                                    q_objs.append(QuestObjective(id=f"obj_{idx+1}", description=od))
                                elif isinstance(od, dict):
                                    q_objs.append(QuestObjective(
                                        id=od.get("id", f"obj_{idx+1}"),
                                        description=od.get("description", ""),
                                        is_completed=bool(od.get("is_completed", False)),
                                        is_mandatory=bool(od.get("is_mandatory", True))
                                    ))
                            if not q_objs and quest_data.get("objective"):
                                q_objs.append(QuestObjective(id="obj_1", description=quest_data["objective"]))
                            q_id = quest_data.get("id") or f"quest_{re.sub(r'[^a-z0-9_]+', '_', quest_data['title'].lower()).strip('_')}"
                            q_node = QuestRecord(
                                id=q_id,
                                title=quest_data["title"],
                                status=QuestStatus.ACTIVE,
                                giver_npc=quest_data.get("giver_npc", "The Patron"),
                                summary=quest_data.get("summary", ""),
                                objectives=q_objs
                            )
                            c_mgr.add_quest(q_node)

                        # Starting / Configured Clues
                        clue_list = byoc_data.get("clues") if isinstance(byoc_data.get("clues"), list) else []
                        if byoc_data.get("starting_clue"):
                            clue_list.append(byoc_data["starting_clue"])
                        for clue_data in clue_list:
                            if not clue_data or not clue_data.get("title"):
                                continue
                            clue_id = clue_data.get("id") or f"clue_{re.sub(r'[^a-z0-9_]+', '_', clue_data['title'].lower()).strip('_')}"
                            from core.campaign.schema import ClueRecord
                            clue_node = ClueRecord(
                                id=clue_id,
                                title=clue_data["title"],
                                content=clue_data.get("content", ""),
                                is_revealed=bool(clue_data.get("is_revealed", False))
                            )
                            c_mgr.register_clue(clue_node)

                    c_mgr.save()
                    self.ttrpg_service.load_active_campaign_state()
                    res["state"] = self.ttrpg_service.active_state
                    try:
                        import tools.campaign_tools as ct
                        ct._CAMPAIGN = c_mgr
                    except Exception:
                        pass
                except Exception as ex:
                    logger.warning(f"[GUIBridge] BYOC setup failed for '{cid}': {ex}")

            if cid and hasattr(self, "_engine") and self._engine and hasattr(self._engine, "set_active_workspace"):
                try:
                    camp_title = (res.get("campaign") or {}).get("title", cid) if isinstance(res.get("campaign"), dict) else cid
                    self._engine.set_active_workspace("campaign", cid, camp_title)
                except Exception as ex_ws:
                    logger.debug(f"[GUIBridge] set_active_workspace on create error: {ex_ws}")

            self._on_engine_event("ttrpg_state_updated", res)
        return res

    def update_ttrpg_campaign(
        self,
        campaign_id: Optional[str] = None,
        title: Optional[str] = None,
        system_preset: Optional[str] = None,
        gm_mode: Optional[str] = None,
        setting_overview: Optional[str] = None,
        tone: Optional[str] = None,
        difficulty: Optional[str] = None,
        linked_project_id: Optional[str] = None,
        dice_mode: Optional[str] = None,
        module_adherence: Optional[str] = None,
        dm_voice: Optional[str] = None,
        dm_accent: Optional[str] = None,
        npc_voices: Optional[List[Dict[str, Any]]] = None,
        dm_pace: Optional[str] = None,
        voice_roster_enabled: Optional[bool] = None,
    ) -> Dict[str, Any]:
        res = self.ttrpg_service.update_campaign(
            campaign_id=campaign_id,
            title=title,
            system_preset=system_preset,
            gm_mode=gm_mode,
            setting_overview=setting_overview,
            tone=tone,
            difficulty=difficulty,
            linked_project_id=linked_project_id,
            dice_mode=dice_mode,
            module_adherence=module_adherence,
            dm_voice=dm_voice,
            dm_accent=dm_accent,
            dm_pace=dm_pace,
            voice_roster_enabled=voice_roster_enabled,
            npc_voices=npc_voices,
        )
        if res.get("status") == "success":
            self._on_engine_event("ttrpg_state_updated", res)
            if res.get("level_up_ready"):
                self._on_engine_event("level_up_ready", res)
        return res

    def set_ttrpg_difficulty(self, difficulty: str, campaign_id: Optional[str] = None) -> Dict[str, Any]:
        """Sets the DM difficulty/guidance level ('helpful', 'easy', 'medium', 'hard') for a campaign."""
        cid = campaign_id or self.ttrpg_service.manifest.get("active_campaign")
        clean_diff = (difficulty or "helpful").strip().lower()
        if clean_diff not in ("helpful", "easy", "medium", "hard"):
            clean_diff = "helpful"
        res = self.ttrpg_service.update_campaign(campaign_id=cid, difficulty=clean_diff)
        if res.get("status") == "success":
            self._on_engine_event("ttrpg_state_updated", res)
            self._on_engine_event("campaign_updated", res.get("campaign", {}))
            try:
                eng = getattr(self, "_engine", getattr(self, "engine", None))
                if eng and getattr(eng, "active_workspace_type", None) == "campaign" and getattr(eng, "active_context_id", None) == cid:
                    eng.active_system_prompt = self.ttrpg_service.build_gm_context_prompt()
                    logger.info(f"[TTRPG] Refreshed active engine system prompt with difficulty: {clean_diff}")
            except Exception as e:
                logger.warning(f"[TTRPG] Could not refresh engine prompt on difficulty change: {e}")
        return res

    def delete_ttrpg_campaign(self, campaign_id: str) -> Dict[str, Any]:
        res = self.ttrpg_service.delete_campaign(campaign_id)
        if res.get("status") == "success":
            new_active = res.get("active_campaign")
            try:
                eng = getattr(self, "_engine", getattr(self, "engine", None))
                if eng and getattr(eng, "active_workspace_type", None) == "campaign" and getattr(eng, "active_context_id", None) == campaign_id:
                    if new_active:
                        camp_title = (self.ttrpg_service.manifest.get("campaigns", {}).get(new_active) or {}).get("title", new_active)
                        eng.set_active_workspace("campaign", new_active, camp_title)
                    else:
                        eng.set_active_workspace("general", "default", "General")
            except Exception as e:
                logger.warning(f"[TTRPG] Error switching engine workspace after deleting campaign: {e}")

            self._on_engine_event("active_campaign_changed", {"campaign_id": new_active, "campaign": self.ttrpg_service.manifest.get("campaigns", {}).get(new_active)})
            self._on_engine_event("campaign_updated", {"deleted": campaign_id, "active_campaign": new_active})
            self._on_engine_event("ttrpg_state_updated", res)
        return res

    # ------------------------------------------------------------------
    # BYOC & World State Ledger (Phase 2 Integration)
    # ------------------------------------------------------------------
    def get_ttrpg_world_state(self, campaign_id: Optional[str] = None) -> Dict[str, Any]:
        cid = campaign_id or self.ttrpg_service.manifest.get("active_campaign")
        if not cid:
            return {"status": "error", "message": "No active campaign"}
        try:
            from core.campaign.campaign_manager import CampaignManager
            c_mgr = CampaignManager(campaign_id=cid, storage_root=self.ttrpg_service.data_dir)
            return {
                "status": "success",
                "campaign_id": cid,
                "manifest": c_mgr.serialize_manifest(),
                "context": c_mgr.generate_prompt_context()
            }
        except Exception as e:
            return {"status": "error", "message": str(e)}

    def byoc_set_active_location(self, location_id: str, campaign_id: Optional[str] = None) -> Dict[str, Any]:
        cid = campaign_id or self.ttrpg_service.manifest.get("active_campaign")
        if not cid:
            return {"status": "error", "message": "No active campaign"}
        try:
            from core.campaign.campaign_manager import CampaignManager
            c_mgr = CampaignManager(campaign_id=cid, storage_root=self.ttrpg_service.data_dir)
            res = c_mgr.set_active_location(location_id)
            self._on_engine_event("world_state_updated", {"campaign_id": cid})
            return {"status": "success", "result": res}
        except Exception as e:
            return {"status": "error", "message": str(e)}

    def byoc_add_location(self, location_data: Dict[str, Any], campaign_id: Optional[str] = None) -> Dict[str, Any]:
        cid = campaign_id or self.ttrpg_service.manifest.get("active_campaign")
        if not cid:
            return {"status": "error", "message": "No active campaign"}
        try:
            import re
            from core.campaign.campaign_manager import CampaignManager
            from core.campaign.schema import LocationNode, LocationType
            c_mgr = CampaignManager(campaign_id=cid, storage_root=self.ttrpg_service.data_dir)
            loc_id = location_data.get("id") or f"loc_{re.sub(r'[^a-z0-9_]+', '_', location_data.get('name', 'node').lower()).strip('_')}"
            try:
                ltype = LocationType(location_data.get("type", "point_of_interest").lower())
            except Exception:
                ltype = LocationType.POINT_OF_INTEREST
            raw_h = location_data.get("hazards", "")
            hazards = [h.strip() for h in raw_h.split(",") if h.strip()] if isinstance(raw_h, str) else (raw_h or [])
            node = LocationNode(
                id=loc_id,
                name=location_data.get("name", "Unknown Location"),
                type=ltype,
                parent_id=location_data.get("parent_id"),
                description=location_data.get("description", ""),
                hazards=hazards,
                hidden_secrets=location_data.get("hidden_secrets", []),
                connected_location_ids=location_data.get("connected_location_ids", [])
            )
            c_mgr.add_location(node)
            self._on_engine_event("world_state_updated", {"campaign_id": cid})
            return {"status": "success", "location": loc_id}
        except Exception as e:
            return {"status": "error", "message": str(e)}

    def byoc_add_faction(self, faction_data: Dict[str, Any], campaign_id: Optional[str] = None) -> Dict[str, Any]:
        cid = campaign_id or self.ttrpg_service.manifest.get("active_campaign")
        if not cid:
            return {"status": "error", "message": "No active campaign"}
        try:
            import re
            from core.campaign.campaign_manager import CampaignManager
            from core.campaign.schema import FactionRecord, FactionDisposition
            c_mgr = CampaignManager(campaign_id=cid, storage_root=self.ttrpg_service.data_dir)
            fac_id = faction_data.get("id") or f"fac_{re.sub(r'[^a-z0-9_]+', '_', faction_data.get('name', 'faction').lower()).strip('_')}"
            try:
                fdisp = FactionDisposition(faction_data.get("disposition", "neutral").lower())
            except Exception:
                fdisp = FactionDisposition.NEUTRAL
            fac = FactionRecord(
                id=fac_id,
                name=faction_data.get("name", "Unknown Faction"),
                disposition=fdisp,
                influence_score=int(faction_data.get("influence_score", 50)),
                agenda=faction_data.get("agenda", ""),
                public_reputation=faction_data.get("public_reputation", ""),
                hidden_motives=faction_data.get("hidden_motives", "")
            )
            c_mgr.manifest.factions[fac_id] = fac
            c_mgr.save()
            self._on_engine_event("world_state_updated", {"campaign_id": cid})
            return {"status": "success", "faction": fac_id}
        except Exception as e:
            return {"status": "error", "message": str(e)}

    def byoc_adjust_faction(self, faction_id: str, delta: int, disposition: Optional[str] = None, campaign_id: Optional[str] = None) -> Dict[str, Any]:
        cid = campaign_id or self.ttrpg_service.manifest.get("active_campaign")
        if not cid:
            return {"status": "error", "message": "No active campaign"}
        try:
            from core.campaign.campaign_manager import CampaignManager
            from core.campaign.schema import FactionDisposition
            c_mgr = CampaignManager(campaign_id=cid, storage_root=self.ttrpg_service.data_dir)
            disp_enum = FactionDisposition(disposition.lower().strip()) if disposition else None
            res = c_mgr.adjust_faction_reputation(faction_id, delta, disp_enum)
            self._on_engine_event("world_state_updated", {"campaign_id": cid})
            return {"status": "success", "result": res}
        except Exception as e:
            return {"status": "error", "message": str(e)}

    def byoc_add_quest(self, quest_data: Dict[str, Any], campaign_id: Optional[str] = None) -> Dict[str, Any]:
        cid = campaign_id or self.ttrpg_service.manifest.get("active_campaign")
        if not cid:
            return {"status": "error", "message": "No active campaign"}
        try:
            import re
            from core.campaign.campaign_manager import CampaignManager
            from core.campaign.schema import QuestRecord, QuestObjective, QuestStatus
            c_mgr = CampaignManager(campaign_id=cid, storage_root=self.ttrpg_service.data_dir)
            q_id = quest_data.get("id") or f"quest_{re.sub(r'[^a-z0-9_]+', '_', quest_data.get('title', 'quest').lower()).strip('_')}"
            objs = []
            for idx, od in enumerate(quest_data.get("objectives", [])):
                if isinstance(od, str):
                    objs.append(QuestObjective(id=f"obj_{idx+1}", description=od))
                elif isinstance(od, dict):
                    objs.append(QuestObjective(
                        id=od.get("id", f"obj_{idx+1}"),
                        description=od.get("description", ""),
                        is_completed=bool(od.get("is_completed", False)),
                        is_mandatory=bool(od.get("is_mandatory", True))
                    ))
            q = QuestRecord(
                id=q_id,
                title=quest_data.get("title", "Untitled Quest"),
                status=QuestStatus.ACTIVE,
                giver_npc=quest_data.get("giver_npc", "The Patron"),
                summary=quest_data.get("summary", ""),
                objectives=objs
            )
            c_mgr.add_quest(q)
            self._on_engine_event("world_state_updated", {"campaign_id": cid})
            return {"status": "success", "quest": q_id}
        except Exception as e:
            return {"status": "error", "message": str(e)}

    def byoc_complete_objective(self, quest_id: str, objective_id: str, campaign_id: Optional[str] = None) -> Dict[str, Any]:
        cid = campaign_id or self.ttrpg_service.manifest.get("active_campaign")
        if not cid:
            return {"status": "error", "message": "No active campaign"}
        try:
            from core.campaign.campaign_manager import CampaignManager
            c_mgr = CampaignManager(campaign_id=cid, storage_root=self.ttrpg_service.data_dir)
            res = c_mgr.complete_objective(quest_id, objective_id)
            self._on_engine_event("world_state_updated", {"campaign_id": cid})
            return {"status": "success", "result": res}
        except Exception as e:
            return {"status": "error", "message": str(e)}

    def byoc_add_clue(self, clue_data: Dict[str, Any], campaign_id: Optional[str] = None) -> Dict[str, Any]:
        cid = campaign_id or self.ttrpg_service.manifest.get("active_campaign")
        if not cid:
            return {"status": "error", "message": "No active campaign"}
        try:
            import re
            from core.campaign.campaign_manager import CampaignManager
            from core.campaign.schema import ClueRecord
            c_mgr = CampaignManager(campaign_id=cid, storage_root=self.ttrpg_service.data_dir)
            c_id = clue_data.get("id") or f"clue_{re.sub(r'[^a-z0-9_]+', '_', clue_data.get('title', 'clue').lower()).strip('_')}"
            clue = ClueRecord(
                id=c_id,
                title=clue_data.get("title", "Mysterious Clue"),
                content=clue_data.get("content", ""),
                is_revealed=bool(clue_data.get("is_revealed", False)),
                source_location_id=clue_data.get("source_location_id"),
                tags=clue_data.get("tags", [])
            )
            c_mgr.register_clue(clue)
            self._on_engine_event("world_state_updated", {"campaign_id": cid})
            return {"status": "success", "clue": c_id}
        except Exception as e:
            return {"status": "error", "message": str(e)}

    def byoc_reveal_clue(self, clue_id: str, campaign_id: Optional[str] = None) -> Dict[str, Any]:
        cid = campaign_id or self.ttrpg_service.manifest.get("active_campaign")
        if not cid:
            return {"status": "error", "message": "No active campaign"}
        try:
            from core.campaign.campaign_manager import CampaignManager
            c_mgr = CampaignManager(campaign_id=cid, storage_root=self.ttrpg_service.data_dir)
            res = c_mgr.reveal_clue(clue_id)
            self._on_engine_event("world_state_updated", {"campaign_id": cid})
            return {"status": "success", "result": res}
        except Exception as e:
            return {"status": "error", "message": str(e)}

    def byoc_update_tone_sliders(self, sliders: Dict[str, int], campaign_id: Optional[str] = None) -> Dict[str, Any]:
        cid = campaign_id or self.ttrpg_service.manifest.get("active_campaign")
        if not cid:
            return {"status": "error", "message": "No active campaign"}
        try:
            from core.campaign.campaign_manager import CampaignManager
            c_mgr = CampaignManager(campaign_id=cid, storage_root=self.ttrpg_service.data_dir)
            c_mgr.manifest.tone_sliders.update(sliders)
            c_mgr.save()
            self._on_engine_event("world_state_updated", {"campaign_id": cid})
            return {"status": "success", "sliders": c_mgr.manifest.tone_sliders}
        except Exception as e:
            return {"status": "error", "message": str(e)}

    def upload_ttrpg_document(
        self,
        filename: str,
        base64_content: str,
        doc_category: str = "ruleset",
        campaign_id: Optional[str] = None,
        ruleset_override: Optional[str] = None
    ) -> Dict[str, Any]:
        import base64
        try:
            b64_clean = base64_content.split(",", 1)[1] if "," in base64_content else base64_content
            raw_bytes = base64.b64decode(b64_clean)
        except Exception as e:
            return {"status": "error", "message": f"Invalid file encoding: {e}"}

        res = self.ttrpg_service.add_campaign_document(
            filename=filename,
            content_bytes=raw_bytes,
            doc_category=doc_category,
            campaign_id=campaign_id,
            ruleset_override=ruleset_override
        )
        if res.get("status") in ("success", "requires_ruleset_selection"):
            self._on_engine_event("ttrpg_state_updated", res)
        return res

    def list_ttrpg_documents(self, campaign_id: Optional[str] = None) -> Dict[str, Any]:
        return self.ttrpg_service.list_campaign_documents(campaign_id=campaign_id)

    def read_ttrpg_document(self, filename: str, campaign_id: Optional[str] = None) -> Dict[str, Any]:
        return self.ttrpg_service.read_campaign_document(filename=filename, campaign_id=campaign_id)

    def delete_ttrpg_document(self, filename: str, campaign_id: Optional[str] = None) -> Dict[str, Any]:
        res = self.ttrpg_service.delete_campaign_document(filename=filename, campaign_id=campaign_id)
        if res.get("status") == "success":
            self._on_engine_event("ttrpg_state_updated", res)
            if res.get("level_up_ready"):
                self._on_engine_event("level_up_ready", res)
        return res

    def refresh_ttrpg_roster_and_files(self, campaign_id: Optional[str] = None) -> Dict[str, Any]:
        """
        Scans the campaign files directory for newly added files, extracts and imports
        any missing character sheets into the Party Roster, and reloads campaign state.
        """
        res = self.ttrpg_service.refresh_campaign_files_and_characters(campaign_id=campaign_id)
        if res.get("status") == "success":
            self._on_engine_event("ttrpg_state_updated", res)
            if res.get("level_up_ready"):
                self._on_engine_event("level_up_ready", res)
        return res

    def record_ttrpg_notes(
        self,
        summary: str,
        location: Optional[str] = None,
        key_clues: Optional[List[str]] = None,
        active_quest: Optional[str] = None,
        last_action: Optional[str] = None
    ) -> Dict[str, Any]:
        """
        Appends a journal entry and updates live session recap in the persistent campaign memory.
        """
        res = self.ttrpg_service.record_campaign_notes(
            summary=summary,
            location=location,
            key_clues=key_clues,
            active_quest=active_quest,
            last_action=last_action
        )
        if res.get("status") == "success":
            self._on_engine_event("ttrpg_state_updated", res)
            if res.get("level_up_ready"):
                self._on_engine_event("level_up_ready", res)
        return res

    def get_ttrpg_notes(self, campaign_id: Optional[str] = None) -> Dict[str, Any]:
        return self.ttrpg_service.get_campaign_notes(campaign_id=campaign_id)

    def set_ttrpg_session_active(self, active: bool) -> Dict[str, Any]:
        """
        Auto-manages Target Speaker Filter and engine mode for Tabletop RPG DM sessions.
        When active=True (adventure starts/resumes):
            - Puts SolenethEngine into Tabletop Role Play mode (is_ttrpg_session_active = True).
            - If Target Speaker Filter is currently ON, saves that it was ON, then turns it OFF
              so all players around the microphone can speak.
        When active=False (adventure ends / Soleneth stops):
            - Deactivates Tabletop Role Play mode on SolenethEngine (is_ttrpg_session_active = False).
            - If Target Speaker Filter was ON prior to the adventure session, restores it back to ON.
            - Auto-summarizes turns to the campaign journal.
        """
        try:
            eng = getattr(self, "_engine", getattr(self, "engine", None))

            with self._config_lock:
                bio_cfg = self._config.get("audio", {}).get("voice_biometrics", {})
                current_bio = bool(bio_cfg.get("enabled", False))
                threshold = float(bio_cfg.get("threshold", 0.40))

            if active:
                # Enforce mutual exclusion: pause active Game Mode when entering TTRPG adventure
                if getattr(self, "game_mgr", None) is not None and getattr(self.game_mgr, "game_mode_enabled", False):
                    try:
                        self.game_mgr.set_game_mode(False, user_explicit=False)
                        logger.info("[TTRPG] Suspended Game Mode while Tabletop Role Play session is active.")
                    except Exception as e_gm:
                        logger.debug(f"[TTRPG] Game Mode suspend note: {e_gm}")

                if eng and hasattr(eng, "set_ttrpg_session_active"):
                    eng.set_ttrpg_session_active(True)

                if getattr(self, "_ttrpg_prev_target_speaker_filter", None) is None:
                    self._ttrpg_prev_target_speaker_filter = current_bio
                if current_bio:
                    self.save_voice_biometrics_settings(False, threshold)
                    logger.info("[TTRPG] Auto-toggled Target Speaker Filter OFF for tabletop session (multi-player party mode).")
                if hasattr(self, "_on_engine_event"):
                    self._on_engine_event("ttrpg_session_mode_changed", {"active": True})
                self._broadcast_companion_tabs_updated()
                return {"success": True, "filter_toggled": current_bio, "current_filter": False, "is_adventure_active": True}
            else:
                # Capture ONLY campaign-domain turns BEFORE set_ttrpg_session_active(False) clears session_lifecycle!
                campaign_turns = []
                campaign_sid = "campaign"
                if eng:
                    try:
                        active_cid = ""
                        if getattr(self, "ttrpg_service", None) is not None:
                            active_cid = str(
                                getattr(self.ttrpg_service, "active_campaign_id", None)
                                or (getattr(self.ttrpg_service, "manifest", None) or {}).get("active_campaign")
                                or ""
                            ).strip()
                        expected_sid = f"campaign_{active_cid}".lower().strip() if active_cid else ""
                        if (
                            hasattr(eng, "session_lifecycle")
                            and eng.session_lifecycle
                            and getattr(eng.session_lifecycle, "workspace_type", "") == "campaign"
                        ):
                            campaign_turns = eng.session_lifecycle.get_raw_turns()
                            campaign_sid = getattr(eng.session_lifecycle, "session_id", None) or expected_sid or "campaign"
                        sess_mgr = getattr(eng, "session_mgr", None) or getattr(eng, "session_manager", None)
                        if (
                            (not campaign_turns or len(campaign_turns) < 2)
                            and sess_mgr
                            and expected_sid
                            and getattr(sess_mgr, "active_session_id", "") == expected_sid
                        ):
                            campaign_turns = list(getattr(sess_mgr, "history", []) or [])
                            campaign_sid = expected_sid
                    except Exception as e_cap:
                        logger.debug(f"[TTRPG] Campaign turn capture note: {e_cap}")

                if eng and hasattr(eng, "set_ttrpg_session_active"):
                    eng.set_ttrpg_session_active(False)

                prev = getattr(self, "_ttrpg_prev_target_speaker_filter", None)
                self._ttrpg_prev_target_speaker_filter = None
                if prev is True:
                    self.save_voice_biometrics_settings(True, threshold)
                    logger.info("[TTRPG] Tabletop session concluded: Restored Target Speaker Filter to ON.")

                # Auto-summarize ONLY captured campaign turns into campaign journal & recap on conclusion
                if campaign_turns and getattr(self, "ttrpg_service", None) is not None:
                    try:
                        self.ttrpg_service.auto_summarize_session_to_journal(campaign_turns, session_id=campaign_sid)
                        if hasattr(self, "_on_engine_event"):
                            self._on_engine_event("ttrpg_state_updated", {"status": "success", "session_id": campaign_sid})
                    except Exception as e_rp:
                        logger.warning(f"[TTRPG] Auto session notes error on session end: {e_rp}")

                if hasattr(self, "_on_engine_event"):
                    self._on_engine_event("ttrpg_session_mode_changed", {"active": False})
                self._broadcast_companion_tabs_updated()
                return {"success": True, "filter_restored": bool(prev is True), "current_filter": True if prev is True else current_bio, "is_adventure_active": False}
        except Exception as e:
            logger.error(f"[TTRPG] Error in set_ttrpg_session_active: {e}")
            return {"success": False, "error": str(e)}

    def ask_soleneth_dm_review(self, custom_prompt: Optional[str] = None) -> Dict[str, Any]:
        """
        Sends an instruction to Soleneth to review the uploaded campaign rulesets, modules,
        and character sheets, populate any characters into the Party Roster, and assume the role of DM/GM.
        """
        if not self._engine.is_running:
            self.start_assistant()
        self.set_ttrpg_session_active(True)
        active_id = self.ttrpg_service.manifest.get("active_campaign")
        camp = self.ttrpg_service.manifest.get("campaigns", {}).get(active_id, {}) if active_id else {}
        camp_title = camp.get("title", active_id or "the active campaign")
        docs = (self.ttrpg_service.active_state or {}).get("documents", {})
        doc_names = ", ".join(f"'{k}' ({v.get('category', 'doc')})" for k, v in docs.items()) if docs else "the campaign setting"

        prompt = custom_prompt or (
            f"Please act as our Dungeon Master (DM) / Game Master for the campaign '{camp_title}'. "
            f"First, call `read_campaign_document(filename='all')` to review our uploaded campaign adventure and ruleset documents ({doc_names}). "
            f"Ground your narration in the adventure module and rules, consult the Party Roster for our active characters, "
            f"give us a brief summary of the campaign premise and party, and set the opening scene!"
        )
        if active_id:
            return self.send_workspace_message("campaign", active_id, prompt)
        return self.send_text_message(prompt)

    def start_or_resume_ttrpg_campaign(self, model_endpoint: Optional[str] = None) -> Dict[str, Any]:
        """
        Starts a new campaign with opening narration or resumes an existing campaign seamlessly
        from the persistent session recap and journal notes.
        Auto-starts Soleneth voice engine if not already running and applies the saved TTRPG Cortex engine.
        """
        active_id = self.ttrpg_service.manifest.get("active_campaign")
        if not active_id and self.ttrpg_service.manifest.get("campaigns"):
            active_id = next(iter(self.ttrpg_service.manifest["campaigns"]))
            self.ttrpg_service.manifest["active_campaign"] = active_id
            self.ttrpg_service.save_manifest()

        if not active_id:
            return {"success": False, "error": "No campaign selected or available to resume"}

        if model_endpoint:
            self.save_ttrpg_model_endpoint(model_endpoint)

        # Ensure campaign state and workspace context are bound BEFORE starting/switching the modular DM engine
        if hasattr(self.ttrpg_service, "load_active_campaign_state"):
            self.ttrpg_service.load_active_campaign_state()

        self.set_ttrpg_session_active(True)
        eng = getattr(self, "_engine", None)
        if eng and hasattr(eng, "set_active_workspace"):
            if (
                getattr(eng, "active_workspace_type", "") != "campaign"
                or getattr(eng, "active_workspace_context_id", "") != active_id
            ):
                eng.set_active_workspace("campaign", active_id)

        if eng and eng.is_running and getattr(eng, "_active_pipeline_mode", None) == "live":
            # Switching from fast Live front-end into dedicated TTRPG Modular reasoning engine
            eng.stop()
            deadline_stop = time.monotonic() + 1.5
            while eng.is_running and time.monotonic() < deadline_stop:
                time.sleep(0.05)

        if eng and not eng.is_running:
            start_res = self.start_assistant()
            if isinstance(start_res, dict) and not start_res.get("success", True):
                self.set_ttrpg_session_active(False)
                return start_res

        if eng:
            # Wait briefly for the Modular DM pipeline to finish audio init and open its Cortex chat session
            deadline_ready = time.monotonic() + 8.0
            while eng.is_running and time.monotonic() < deadline_ready:
                conn_state = str(getattr(getattr(getattr(eng, "conn_mgr", None), "state", None), "value", "")).upper()
                if (
                    getattr(eng, "_active_pipeline_mode", None) == "modular"
                    and (conn_state == "CONNECTED" or getattr(eng, "chat", None) is not None)
                ):
                    break
                time.sleep(0.05)
            if not eng.is_running:
                self.set_ttrpg_session_active(False)
                return {"success": False, "error": "Assistant engine failed to start. Check API key and audio devices."}

        # Synchronize location and recap from recent session turns if available so resume location is never stale
        eng = getattr(self, "_engine", None)
        sess_mgr = (getattr(eng, "session_mgr", None) or getattr(eng, "session_manager", None)) if eng else None
        if sess_mgr:
            active_sid = f"campaign_{active_id}".lower().strip()
            hist = getattr(sess_mgr, "history", [])
            if (not hist or getattr(sess_mgr, "active_session_id", "") != active_sid) and hasattr(sess_mgr, "switch_session"):
                hist = sess_mgr.switch_session("campaign", active_id)
            if hist and len(hist) >= 2:
                try:
                    self.ttrpg_service.auto_summarize_session_to_journal(hist, session_id=active_sid)
                except Exception as e_sync:
                    logger.debug(f"[TTRPG] Resume turn auto-sync check error: {e_sync}")

        camp = self.ttrpg_service.manifest.get("campaigns", {}).get(active_id, {}) if active_id else {}
        camp_title = camp.get("title", active_id or "the campaign")
        state = self.ttrpg_service.active_state or {}
        recap = state.get("latest_recap")
        loc = state.get("current_location")
        difficulty = (camp.get("difficulty") or "helpful").lower()
        dice_mode = self.ttrpg_service.get_dice_mode(active_id)

        diff_note = ""
        if difficulty == "helpful":
            if dice_mode == "physical":
                diff_note = " Remember we are playing in Helpful / Beginner mode with physical dice: please suggest 2-3 specific actions we can take, educate us on what physical dice to roll with our exact modifiers, and remind us of helpful abilities!"
            else:
                diff_note = " Remember we are playing in Helpful / Beginner mode with digital dice: please suggest 2-3 specific actions we can take, remind us of helpful abilities, and roll digital dice for us automatically when actions require checks!"

        docs = state.get("documents", {})
        module_files = [
            f for f, d in docs.items()
            if d.get("category") in ("campaign", "module")
            or (any(k in f.lower() for k in ("module", "adventure", "campaign", "quest", "act"))
                and not any(k in f.lower() for k in ("basicrules", "rule", "sheet", "char")))
        ]
        doc_hint = ""
        if module_files:
            doc_hint = f" Consult the adventure module '{module_files[0]}' using `read_campaign_document` (e.g. Scene 1 or Chapter 1) to accurately set the opening scene, introductory NPC dialogue, and quest hook from the module."

        if recap or state.get("journal"):
            prompt = (
                f"Soleneth, please act as our Game Master and resume our campaign '{camp_title}' for our party from the party roster! "
                f"Provide a brief 2-sentence recap of where we left off (at {loc or 'our last location'}), "
                f"describe the immediate scene and what is happening right now, and ask the party what we do next!{diff_note}"
            )
        else:
            prompt = (
                f"Soleneth, please act as our Game Master and begin our campaign '{camp_title}'! "
                f"Introduce the setting and our characters from the party roster, and set the opening scene from the adventure module.{doc_hint}{diff_note} "
                f"What do we see and what are our immediate choices?"
            )
        return self.send_workspace_message("campaign", active_id, prompt)

    def manage_ttrpg_progression(
        self,
        character_name: str,
        action: str = "award_xp",
        amount_or_level: int = 0,
        notes: Optional[str] = None
    ) -> Dict[str, Any]:
        res = self.ttrpg_service.manage_character_progression(
            character_name=character_name,
            action=action,
            amount_or_level=amount_or_level,
            notes=notes
        )
        if res.get("status") == "success":
            self._on_engine_event("ttrpg_state_updated", res)
            if res.get("level_up_ready"):
                self._on_engine_event("level_up_ready", res)
        return res

    def roll_ttrpg_dice(
        self,
        formula: str,
        roll_type: str = "normal",
        purpose: Optional[str] = None,
        character_name: Optional[str] = None
    ) -> Dict[str, Any]:
        res = self.ttrpg_service.parse_and_roll(formula, roll_type, character_name=character_name)
        if res.get("status") == "success":
            if purpose:
                res["purpose"] = purpose
            if character_name:
                res["character_name"] = character_name

            p_low = (purpose or "").lower()
            is_death_save = "death save" in p_low or "death saving" in p_low or (formula.strip() == "1d20" and "death" in p_low)
            char_id, cdata = self.ttrpg_service._find_character(character_name) if character_name else (None, None)

            if is_death_save and cdata:
                d20_roll = res.get("rolls", [10])[0] if res.get("rolls") else res.get("total", 10)
                ds = cdata.setdefault("death_saves", {"successes": 0, "failures": 0, "status": "dying"})
                char_conds = cdata.setdefault("conditions", [])
                msg = ""
                if d20_roll == 20:
                    self.ttrpg_service.modify_character_stat(character_name, "health", 1)
                    msg = f"NATURAL 20! {character_name} regains 1 HP, revives, and is no longer unconscious!"
                elif d20_roll == 1:
                    ds["failures"] = ds.get("failures", 0) + 2
                    if ds["failures"] >= 3:
                        ds["status"] = "dead"
                        if "Dead" not in char_conds:
                            char_conds.append("Dead")
                        msg = f"NATURAL 1! Critical failure! {character_name} suffers 2 death save failures ({ds['failures']}/3) and has DIED."
                    else:
                        msg = f"NATURAL 1! Critical failure! {character_name} suffers 2 death save failures ({ds['failures']}/3)."
                elif d20_roll >= 10:
                    ds["successes"] = ds.get("successes", 0) + 1
                    if ds["successes"] >= 3:
                        ds["status"] = "stable"
                        if "Stable" not in char_conds:
                            char_conds.append("Stable")
                        msg = f"SUCCESS (Roll: {d20_roll})! {character_name} records a death save success ({ds['successes']}/3). STABLE at 0 HP!"
                    else:
                        msg = f"SUCCESS (Roll: {d20_roll})! {character_name} records a death save success ({ds['successes']}/3)."
                else:
                    ds["failures"] = ds.get("failures", 0) + 1
                    if ds["failures"] >= 3:
                        ds["status"] = "dead"
                        if "Dead" not in char_conds:
                            char_conds.append("Dead")
                        msg = f"FAILURE (Roll: {d20_roll})! {character_name} suffers a death save failure ({ds['failures']}/3) and has DIED."
                    else:
                        msg = f"FAILURE (Roll: {d20_roll})! {character_name} suffers a death save failure ({ds['failures']}/3)."

                self.ttrpg_service.save_active_campaign_state()
                res["death_save_result"] = msg
                res["death_saves"] = ds
                self._on_engine_event("roster_updated", self.ttrpg_service.get_campaign_roster())
                if self.ttrpg_service.active_state and self.ttrpg_service.active_state.get("initiative_order"):
                    self._on_engine_event("initiative_updated", {"initiative_order": self.ttrpg_service.active_state.get("initiative_order", [])})

            self._on_engine_event("dice_roll_event", res)
        return res

    def set_ttrpg_dice_mode(self, mode: str, campaign_id: Optional[str] = None) -> Dict[str, Any]:
        """Sets dice rolling mode ('physical' or 'digital') for tabletop roleplay."""
        res = self.ttrpg_service.set_dice_mode(mode, campaign_id)
        if res.get("status") == "success":
            eng = getattr(self, "_engine", getattr(self, "engine", None))
            if eng and hasattr(eng, "set_active_workspace") and getattr(eng, "active_workspace_type", "") == "campaign":
                active_id = self.ttrpg_service.manifest.get("active_campaign")
                if active_id:
                    eng.set_active_workspace("campaign", active_id)
            self._on_engine_event("dice_mode_updated", res)
        return res

    def get_ttrpg_dice_mode(self, campaign_id: Optional[str] = None) -> Dict[str, Any]:
        """Returns active dice rolling mode ('physical' or 'digital')."""
        mode = self.ttrpg_service.get_dice_mode(campaign_id)
        return {"status": "success", "dice_mode": mode}

    def advance_ttrpg_turn(self) -> Dict[str, Any]:
        res = self.ttrpg_service.advance_turn()
        if res.get("status") == "success":
            self._on_engine_event("initiative_updated", res)
            self._on_engine_event("ttrpg_state_updated", res)
            if res.get("level_up_ready_characters"):
                self._on_engine_event("level_up_ready", res)
        return res

    def start_ttrpg_combat(self, enemies: Optional[List[Any]] = None, round_number: int = 1) -> Dict[str, Any]:
        res = self.ttrpg_service.start_combat(enemies=enemies, round_number=round_number)
        if res.get("status") == "success":
            self._on_engine_event("ttrpg_state_updated", res)
            self._on_engine_event("initiative_updated", res)
        return res

    def end_ttrpg_combat(self) -> Dict[str, Any]:
        res = self.ttrpg_service.end_combat()
        if res.get("status") == "success":
            self._on_engine_event("ttrpg_state_updated", res)
            self._on_engine_event("initiative_updated", res)
            if res.get("level_up_ready_characters"):
                self._on_engine_event("level_up_ready", res)
        return res

    def add_ttrpg_initiative(self, name: str, roll_val: int, is_player: bool = True) -> Dict[str, Any]:
        res = self.ttrpg_service.add_to_initiative(name, int(roll_val), bool(is_player))
        if res.get("status") == "success":
            self._on_engine_event("ttrpg_state_updated", res)
            self._on_engine_event("initiative_updated", res)
        return res

    def remove_ttrpg_initiative(self, name_or_id: str) -> Dict[str, Any]:
        res = self.ttrpg_service.remove_from_initiative(name_or_id)
        if res.get("status") == "success":
            self._on_engine_event("ttrpg_state_updated", res)
            self._on_engine_event("initiative_updated", res)
        return res

    def clear_ttrpg_defeated_combatants(self) -> Dict[str, Any]:
        res = self.ttrpg_service.clear_defeated_combatants()
        if res.get("status") == "success":
            self._on_engine_event("ttrpg_state_updated", res)
            self._on_engine_event("initiative_updated", res)
            if res.get("level_up_ready_characters"):
                self._on_engine_event("level_up_ready", res)
        return res

    def add_ttrpg_character(self, char_payload: Dict[str, Any]) -> Dict[str, Any]:
        try:
            logger.info(f"[TTRPG] add_ttrpg_character requested for: {char_payload.get('name')} (ID: {char_payload.get('id')})")
            if "universal_core" in char_payload or "target_system_attributes" in char_payload:
                res = self.ttrpg_service.import_character_to_active_campaign(char_payload)
            else:
                res = self.ttrpg_service.add_character(char_payload)
            if res.get("status") in ("success", "already_loaded"):
                self._on_engine_event("ttrpg_state_updated", res)
            else:
                logger.warning(f"[TTRPG] add_ttrpg_character error: {res.get('message')}")
            return res
        except Exception as e:
            logger.error(f"[TTRPG] Exception in add_ttrpg_character: {e}", exc_info=True)
            return {"status": "error", "message": str(e)}

    def get_ttrpg_campaign_roster(self) -> List[Dict[str, Any]]:
        """Authoritative live campaign party roster query."""
        return self.ttrpg_service.get_campaign_roster()

    def import_character_to_active_campaign(self, vault_char_data: Dict[str, Any]) -> Dict[str, Any]:
        """Once-and-done state clone from vault template into active campaign."""
        res = self.ttrpg_service.import_character_to_active_campaign(vault_char_data)
        self._on_engine_event("ttrpg_state_updated", res)
        return res

    def delete_ttrpg_character(self, character_id_or_name: str) -> Dict[str, Any]:
        res = self.ttrpg_service.delete_character(character_id_or_name)
        if res.get("status") == "success":
            self._on_engine_event("ttrpg_state_updated", res)
            if res.get("level_up_ready"):
                self._on_engine_event("level_up_ready", res)
        return res

    def modify_ttrpg_character_stat(
        self,
        character_name: str,
        stat_key: str,
        delta: int,
        is_custom_meter: bool = False
    ) -> Dict[str, Any]:
        res = self.ttrpg_service.modify_character_stat(
            character_name=character_name,
            stat_key=stat_key,
            delta=int(delta),
            is_custom_meter=bool(is_custom_meter)
        )
        if res.get("status") == "success":
            self._on_engine_event("ttrpg_state_updated", res)
            if self.ttrpg_service.active_state and self.ttrpg_service.active_state.get("initiative_order"):
                self._on_engine_event("initiative_updated", {"initiative_order": self.ttrpg_service.active_state.get("initiative_order", [])})
        return res

    def update_ttrpg_condition(self, character_name: str, condition: str, active: bool) -> Dict[str, Any]:
        res = self.ttrpg_service.update_condition(character_name, condition, bool(active))
        if res.get("status") == "success":
            self._on_engine_event("ttrpg_state_updated", res)
            self._on_engine_event("roster_updated", self.ttrpg_service.get_campaign_roster())
            if self.ttrpg_service.active_state and self.ttrpg_service.active_state.get("initiative_order"):
                self._on_engine_event("initiative_updated", {"initiative_order": self.ttrpg_service.active_state.get("initiative_order", [])})
        return res

    def update_ttrpg_entity_location(
        self,
        name: str,
        location: str,
        is_separated: Optional[bool] = None,
        reunite_party: bool = False
    ) -> Dict[str, Any]:
        res = self.ttrpg_service.update_entity_location(
            name=name,
            location=location,
            is_separated=is_separated,
            reunite_party=reunite_party
        )
        if res.get("status") == "success":
            self._on_engine_event("ttrpg_state_updated", res)
            self._on_engine_event("roster_updated", self.ttrpg_service.get_campaign_roster())
        return res

    def manage_ttrpg_character_inventory(
        self,
        character_name: str,
        action: str = "add",
        items: Optional[List[str]] = None,
        weapons: Optional[List[Dict[str, str]]] = None,
        spells: Optional[List[Any]] = None,
        reason: Optional[str] = None,
        storage_location: Optional[str] = None,
        location_knowledge: Optional[str] = None,
        status: Optional[str] = None,
        holder_or_creature: Optional[str] = None,
        salvageable: Optional[bool] = None,
        discovery_clue: Optional[str] = None
    ) -> Dict[str, Any]:
        """Adds, removes, disarms, discovers, destroys, or retrieves weapons, items, and spells for a character or party in the active campaign."""
        res = self.ttrpg_service.manage_character_inventory(
            character_name=character_name,
            action=action,
            items=items,
            weapons=weapons,
            spells=spells,
            reason=reason,
            storage_location=storage_location,
            location_knowledge=location_knowledge,
            status=status,
            holder_or_creature=holder_or_creature,
            salvageable=salvageable,
            discovery_clue=discovery_clue
        )
        if res.get("status") == "success":
            self._on_engine_event("ttrpg_state_updated", res)
            if res.get("level_up_ready"):
                self._on_engine_event("level_up_ready", res)
        return res

    def manage_ttrpg_inventory(
        self,
        character_name: str,
        action: str = "add",
        items: Optional[List[str]] = None,
        weapons: Optional[List[Dict[str, str]]] = None,
        spells: Optional[List[Any]] = None,
        reason: Optional[str] = None,
        storage_location: Optional[str] = None,
        location_knowledge: Optional[str] = None,
        status: Optional[str] = None,
        holder_or_creature: Optional[str] = None,
        salvageable: Optional[bool] = None,
        discovery_clue: Optional[str] = None
    ) -> Dict[str, Any]:
        """Convenience alias for manage_ttrpg_character_inventory supporting party-wide disarm/retrieve."""
        return self.manage_ttrpg_character_inventory(
            character_name=character_name,
            action=action,
            items=items,
            weapons=weapons,
            spells=spells,
            reason=reason,
            storage_location=storage_location,
            location_knowledge=location_knowledge,
            status=status,
            holder_or_creature=holder_or_creature,
            salvageable=salvageable,
            discovery_clue=discovery_clue
        )

    def reformat_ttrpg_weapons_or_items(self, raw_text: str, ruleset: str = "dnd_5e") -> Dict[str, Any]:
        """Parses and reformats raw unformatted weapon or item text into structured character sheet records."""
        return self.ttrpg_service.reformat_weapons_or_items(raw_text=raw_text, ruleset=ruleset)

    def set_active_speaker_focus(self, character_id: str) -> Dict[str, Any]:
        """Sets the active speaker fallback for single-mic tabletop setups."""
        res = self.ttrpg_service.set_focused_speaker(character_id)
        if res.get("status") == "success":
            self._on_engine_event("speaker_focused", {"character_id": res.get("focused_speaker_id"), "name": res.get("name")})
            self._on_engine_event("ttrpg_state_updated", res)
        return res

    def set_party_caller(self, character_name: str) -> Dict[str, Any]:
        """Sets the designated player who resolves group decisions in exploration mode."""
        res = self.ttrpg_service.set_party_caller(character_name)
        if res.get("status") == "success":
            self._on_engine_event("party_caller_updated", res)
            self._on_engine_event("ttrpg_state_updated", res)
        return res

    def adjust_character_spell_slot(self, character_id: str, level: int, delta: int) -> Dict[str, Any]:
        """Directly adjust spell slots via card pips."""
        res = self.ttrpg_service.adjust_spell_slot(character_id, int(level), int(delta))
        if res.get("status") == "success":
            self._on_engine_event("ttrpg_state_updated", res)
            self._on_engine_event("roster_updated", self.ttrpg_service.get_campaign_roster())
        return res

    def invoke_ttrpg_tool(self, tool_name: str, params: Dict[str, Any]) -> Dict[str, Any]:
        """Invokes a registered TTRPG tool directly (e.g. cast_spell)."""
        eng = getattr(self, "_engine", getattr(self, "engine", None))
        if eng and hasattr(eng, "dispatcher"):
            coro = eng.dispatcher.dispatch(tool_name, params)
            if asyncio.iscoroutine(coro):
                target_loop = (
                    getattr(self, "_loop", None)
                    or getattr(self, "loop", None)
                    or getattr(eng, "_loop", None)
                )
                try:
                    if target_loop is not None and target_loop.is_running():
                        future = asyncio.run_coroutine_threadsafe(coro, target_loop)
                        res = future.result(timeout=10.0)
                    else:
                        res = asyncio.run(coro)
                    self._on_engine_event("roster_updated", self.ttrpg_service.get_campaign_roster())
                    self._on_engine_event("ttrpg_state_updated", res)
                    return res
                except Exception as e:
                    try:
                        coro.close()
                    except Exception:
                        pass
                    return {"status": "error", "message": str(e)}
            return coro

        # Direct fallback for cast_spell if dispatcher is not ready
        if tool_name == "cast_spell":
            res = self.ttrpg_service.cast_character_spell(
                character_name=params.get("character_name", ""),
                spell_name=params.get("spell_name", ""),
                spell_level=int(params.get("spell_level", 0)),
                slot_level=int(params.get("slot_level")) if params.get("slot_level") is not None else None
            )
            if res.get("status") == "success":
                self._on_engine_event("roster_updated", self.ttrpg_service.get_campaign_roster())
                self._on_engine_event("ttrpg_state_updated", res)
            return res

        return {"status": "error", "message": f"Tool '{tool_name}' could not be dispatched."}

    # ------------------------------------------------------------------
    # Character Vault & Cross-Genre Branching Endpoints
    # ------------------------------------------------------------------
    def list_vault_characters(self) -> List[Dict[str, Any]]:
        """Lists all persistent characters in the Character Vault."""
        eng = getattr(self, "_engine", getattr(self, "engine", None))
        if eng and hasattr(eng, "vault_service") and eng.vault_service:
            return eng.vault_service.list_characters()
        from core.character_vault_service import CharacterVaultService
        return CharacterVaultService().list_characters()

    def get_vault_character(self, char_id: str) -> Optional[Dict[str, Any]]:
        """Retrieves full character data from the Character Vault."""
        eng = getattr(self, "_engine", getattr(self, "engine", None))
        if eng and hasattr(eng, "vault_service") and eng.vault_service:
            return eng.vault_service.get_character(char_id)
        from core.character_vault_service import CharacterVaultService
        return CharacterVaultService().get_character(char_id)

    def save_vault_character(self, char_payload: Dict[str, Any]) -> Dict[str, Any]:
        """Creates or updates a character in the Character Vault."""
        eng = getattr(self, "_engine", getattr(self, "engine", None))
        svc = getattr(eng, "vault_service", None)
        if not svc:
            from core.character_vault_service import CharacterVaultService
            svc = CharacterVaultService()
        res = svc.save_character(char_payload)
        if res.get("status") == "success":
            self._on_engine_event("vault_character_updated", res)
        return res

    def delete_vault_character(self, char_id: str) -> Dict[str, Any]:
        """Deletes a character from the Character Vault."""
        eng = getattr(self, "_engine", getattr(self, "engine", None))
        svc = getattr(eng, "vault_service", None)
        if not svc:
            from core.character_vault_service import CharacterVaultService
            svc = CharacterVaultService()
        success = svc.delete_character(char_id)
        if success:
            self._on_engine_event("vault_character_updated", {"character_id": char_id, "deleted": True})
        return {"status": "success" if success else "error"}

    def upload_vault_character_document(
        self,
        filename: str,
        base64_content: str,
        ruleset_override: Optional[str] = None
    ) -> Dict[str, Any]:
        """
        Uploads a character sheet document (PDF AcroForm, Gemini Multimodal OCR, JSON)
        directly into the Character Vault as a permanent Canonical Root hero.
        """
        import base64
        try:
            b64_clean = base64_content.split(",", 1)[1] if "," in base64_content else base64_content
            raw_bytes = base64.b64decode(b64_clean)
        except Exception as e:
            return {"status": "error", "message": f"Invalid file encoding: {e}"}

        eng = getattr(self, "_engine", getattr(self, "engine", None))
        svc = getattr(eng, "vault_service", None)
        if not svc:
            from core.character_vault_service import CharacterVaultService
            svc = CharacterVaultService()

        res = svc.import_from_document(
            filename=filename,
            content_bytes=raw_bytes,
            ttrpg_service=self.ttrpg_service,
            ruleset_override=ruleset_override
        )
        if res.get("status") == "success":
            self._on_engine_event("vault_character_updated", res)
        return res

    def check_vault_character_exists(self, character_name_or_id: str) -> Dict[str, Any]:
        """Checks if a character with the given name or id already exists in the Character Vault."""
        eng = getattr(self, "_engine", getattr(self, "engine", None))
        svc = getattr(eng, "vault_service", None)
        if not svc:
            from core.character_vault_service import CharacterVaultService
            svc = CharacterVaultService()

        clean_id_name = re.sub(r'[^a-zA-Z0-9_]', '', (character_name_or_id or "").lower().replace(" ", "_"))
        root_id = f"char_{clean_id_name}_root"
        existing = svc.get_character(root_id)
        if not existing and character_name_or_id:
            for c in svc.list_characters():
                if (c.get("name") or "").lower() == character_name_or_id.lower() or c.get("id") == character_name_or_id:
                    return {"exists": True, "root_id": c.get("id"), "character": c}
            return {"exists": False, "root_id": root_id, "character": None}
        return {"exists": True, "root_id": root_id, "character": existing}

    def save_campaign_character_to_vault(
        self,
        character_name_or_id: str,
        campaign_id: Optional[str] = None,
        save_mode: str = "overwrite",
        branch_label: Optional[str] = None
    ) -> Dict[str, Any]:
        """
        Exports a character from the active or specified campaign party roster
        into the Character Vault as a permanent Canonical Root hero or a Branch variant.
        """
        eng = getattr(self, "_engine", getattr(self, "engine", None))
        svc = getattr(eng, "vault_service", None)
        if not svc:
            from core.character_vault_service import CharacterVaultService
            svc = CharacterVaultService()

        cid = campaign_id or self.ttrpg_service.manifest.get("active_campaign")
        camp = self.ttrpg_service.manifest.get("campaigns", {}).get(cid, {}) if cid else {}
        chars = (self.ttrpg_service.active_state or {}).get("characters", {})

        target_char = None
        if character_name_or_id in chars:
            target_char = chars[character_name_or_id]
        else:
            for c in chars.values():
                if c.get("name", "").lower() == character_name_or_id.lower() or c.get("id") == character_name_or_id:
                    target_char = c
                    break

        if not target_char:
            return {"status": "error", "message": f"Character '{character_name_or_id}' not found in active campaign roster."}

        res = svc.import_from_campaign(target_char, campaign_meta=camp, save_mode=save_mode, branch_label=branch_label)
        if res.get("status") == "success":
            self._on_engine_event("vault_character_updated", res)
        return res

    def list_campaign_characters_for_vault(self, campaign_id: Optional[str] = None) -> List[Dict[str, Any]]:
        """Lists characters currently in the active campaign available for export to the Vault."""
        chars = (self.ttrpg_service.active_state or {}).get("characters", {})
        results = []
        for cid_key, c in chars.items():
            results.append({
                "id": c.get("id") or cid_key,
                "name": c.get("name", "Hero"),
                "level": c.get("level", 1),
                "archetype": c.get("archetype", "Adventurer"),
                "player_name": c.get("player_name", "Player")
            })
        return results

    def import_vault_character_to_campaign(
        self,
        char_id: str,
        campaign_id: Optional[str] = None,
        quarantine_unmatched: bool = True,
        adjudications: Optional[Dict[str, str]] = None
    ) -> Dict[str, Any]:
        """
        Imports a character from the vault into the active campaign.
        If cross-genre, forks a variant branch, applies item adjudications,
        and adds the character to the active party roster.
        """
        eng = getattr(self, "_engine", getattr(self, "engine", None))
        svc = getattr(eng, "vault_service", None)
        if not svc:
            from core.character_vault_service import CharacterVaultService
            svc = CharacterVaultService()

        # Determine target campaign genre
        cid = campaign_id or self.ttrpg_service.manifest.get("active_campaign")
        camp = self.ttrpg_service.manifest.get("campaigns", {}).get(cid, {}) if cid else {}
        target_genre = camp.get("system_preset") or camp.get("genre") or "heroic_fantasy"

        import_res = svc.import_to_campaign(char_id, target_genre=target_genre, quarantine_unmatched=quarantine_unmatched)
        if import_res.get("status") != "success":
            return import_res

        char_data = import_res["character"]

        # Apply specific item adjudications if provided
        if adjudications and isinstance(adjudications, dict):
            for item_name, res_choice in adjudications.items():
                svc.adjudicate_item(
                    char_id=char_data["id"],
                    item_name=item_name,
                    resolution=res_choice,
                    target_genre=target_genre
                )
            char_data = svc.get_character(char_data["id"]) or char_data

        # Add character to campaign party roster (using Once and Done state isolation if schema 2.0 or universal core)
        if "universal_core" in char_data or "target_system_attributes" in char_data:
            self.ttrpg_service.import_character_to_active_campaign(char_data, overwrite_existing=True)
        else:
            self.ttrpg_service.add_character(char_data)
        self._on_engine_event("ttrpg_state_updated", {"status": "success", "imported_vault_char": char_data["id"]})
        self._on_engine_event("vault_character_updated", {"character_id": char_data["id"]})

        return {
            "status": "success",
            "character": char_data,
            "is_crossover": import_res.get("is_crossover", False),
            "message": f"Successfully imported '{char_data.get('name')}' to campaign party roster."
        }

    def level_up_vault_character(
        self,
        char_id: str,
        level_increment: int = 1,
        stat_boosts: Optional[Dict[str, int]] = None,
        new_traits: Optional[List[Dict[str, str]]] = None
    ) -> Dict[str, Any]:
        """
        Levels up character via Vault Service and syncs party roster if present.
        """
        eng = getattr(self, "_engine", getattr(self, "engine", None))
        svc = getattr(eng, "vault_service", None)
        if not svc:
            from core.character_vault_service import CharacterVaultService
            svc = CharacterVaultService()

        active_genre = eng._get_current_campaign_genre() if hasattr(eng, "_get_current_campaign_genre") else "heroic_fantasy"
        res = svc.level_up_character(
            char_id=char_id,
            current_campaign_genre=active_genre,
            level_increment=int(level_increment),
            stat_boosts=stat_boosts,
            new_traits=new_traits
        )

        if res.get("status") == "success":
            # Sync with campaign party roster if character is present
            chars = (self.ttrpg_service.active_state or {}).get("characters", {})
            updated_char = svc.get_character(char_id)
            if updated_char and (char_id in chars or any(c.get("name") == updated_char.get("name") for c in chars.values())):
                self.ttrpg_service.add_character(updated_char)
                self._on_engine_event("ttrpg_state_updated", {"status": "success", "level_up": char_id})
            self._on_engine_event("vault_character_updated", res)

        return res

    def _format_history_turns(self, history: list) -> list:
        formatted = []
        if not history:
            return formatted
        for t in history:
            if not isinstance(t, dict):
                continue
            role = t.get("role", "user")
            text = ""
            parts = t.get("parts", [])
            if parts and isinstance(parts, list):
                first = parts[0]
                if isinstance(first, dict):
                    text = first.get("text", "")
                elif isinstance(first, str):
                    text = str(first)
            elif "content" in t:
                text = t.get("content", "")

            if not text:
                continue

            # Strip any GM framing wrapper from displayed history turns
            if text.startswith("[TABLETOP ROLEPLAY ACTION"):
                match = re.search(r"Player Action / Dialogue:\s*(.*?)(?:\n\[GAME MASTER DIRECTIVE|\Z)", text, re.DOTALL)
                if match:
                    text = match.group(1).strip()

            msg_type = "user" if role == "user" else "assistant"
            formatted.append({
                "type": msg_type,
                "role": role,
                "content": text,
                "timestamp": t.get("timestamp", ""),
                "source": t.get("source", "text")
            })
        return formatted

    def get_workspace_history(self, workspace_type: str, context_id: str) -> Dict[str, Any]:
        """Fetches persistent conversation bubbles for a given workspace and context."""
        eng = getattr(self, "_engine", getattr(self, "engine", None))
        if eng and hasattr(eng, "session_mgr") and eng.session_mgr:
            sid = f"{workspace_type}_{context_id}".lower().strip()
            if eng.session_mgr.active_session_id == sid:
                return {
                    "status": "success",
                    "session_id": sid,
                    "history": self._format_history_turns(eng.session_mgr.history)
                }
            spath = eng.session_mgr.get_session_path(sid)
            if os.path.exists(spath):
                try:
                    with open(spath, "r", encoding="utf-8") as f:
                        data = json.load(f)
                        raw = data.get("history", [])
                        return {
                            "status": "success",
                            "session_id": sid,
                            "history": self._format_history_turns(raw)
                        }
                except Exception as e:
                    logger.debug(f"[GUI_BRIDGE] get_workspace_history read error: {e}")
            return {"status": "success", "session_id": sid, "history": []}
        return {"status": "error", "message": "Engine not initialized"}

    def clear_workspace_history(self, workspace_type: str, context_id: str) -> Dict[str, Any]:
        """Clears persistent history for a workspace and resets AI turn memory."""
        eng = getattr(self, "_engine", getattr(self, "engine", None))
        sid = f"{workspace_type}_{context_id}".lower().strip()
        if eng and hasattr(eng, "session_mgr") and eng.session_mgr:
            if eng.session_mgr.active_session_id == sid:
                eng.session_mgr.clear_active_history()
            else:
                spath = eng.session_mgr.get_session_path(sid)
                if os.path.exists(spath):
                    try:
                        os.remove(spath)
                    except Exception:
                        pass
            if hasattr(eng, "invalidate_live_session"):
                try:
                    eng.invalidate_live_session(reason=f"User cleared workspace history: {sid}")
                except Exception:
                    pass
            return {"status": "success", "session_id": sid}
        return {"status": "error", "message": "Engine not initialized"}

    def send_workspace_message(
        self,
        workspace_type: str,
        context_id: str,
        text: str,
        web_search: Optional[bool] = None,
        reasoning_mode: Optional[str] = None,
        max_steps: Optional[int] = None,
    ) -> Dict[str, Any]:
        """Sends a text message routed to a specific workspace context."""
        clean_text = (text or "").strip()
        if not clean_text:
            return {"success": False, "error": "Empty message"}
        eng = getattr(self, "_engine", getattr(self, "engine", None))
        if not eng:
            return {"success": False, "error": "Engine not running"}

        sid = f"{workspace_type}_{context_id}".lower().strip()

        # Enforce TTRPG engine locking when routing to campaign workspace
        if workspace_type == "campaign":
            self.set_ttrpg_session_active(True)
            if hasattr(eng, "set_ttrpg_session_active"):
                eng.set_ttrpg_session_active(True)
            try:
                from core.campaign.campaign_manager import CampaignManager
                import tools.campaign_tools as ct
                ct._CAMPAIGN = CampaignManager(campaign_id=context_id, storage_root=self.ttrpg_service.data_dir)
            except Exception as e:
                logger.debug(f"[GUIBridge] Failed to update campaign_tools singleton: {e}")

        needs_switch = (
            getattr(eng, "active_workspace_type", "") != workspace_type
            or getattr(eng, "active_workspace_context_id", "") != context_id
        )
        if needs_switch:
            eng.set_active_workspace(workspace_type, context_id)
        elif workspace_type == "campaign":
            if hasattr(self, "ttrpg_service") and self.ttrpg_service:
                self.ttrpg_service.manifest["active_campaign"] = context_id
                self.ttrpg_service.active_campaign_id = context_id
                try:
                    eng.active_system_prompt = self.ttrpg_service.build_gm_context_prompt()
                except Exception as e:
                    logger.error(f"[GUI_BRIDGE] Error refreshing TTRPG GM prompt: {e}", exc_info=True)

        try:
            if not eng.is_running:
                logger.info(f"[GUI_BRIDGE] Auto-starting engine from workspace message ({workspace_type}:{context_id})")
                self.start_assistant()

            prompt_to_send = clean_text
            display_text = clean_text
            if workspace_type == "campaign":
                camp = self.ttrpg_service.manifest.get("campaigns", {}).get(context_id, {}) if hasattr(self, "ttrpg_service") and self.ttrpg_service else {}
                camp_title = camp.get("title", context_id or "Active Campaign")
                if not clean_text.startswith("Soleneth, please act as our Game Master") and not clean_text.startswith("[TABLETOP ROLEPLAY"):
                    active_chars = (
                        (self.ttrpg_service.active_state or {}).get("characters", {})
                        if hasattr(self, "ttrpg_service") and self.ttrpg_service else {}
                    )
                    pc_names = [
                        str(c.get("name", "")).strip()
                        for c in active_chars.values()
                        if isinstance(c, dict) and str(c.get("name", "")).strip()
                    ]
                    party_label = ", ".join(pc_names) if pc_names else "the active party roster"
                    if len(pc_names) >= 2:
                        ask_party_example = f"'Who in the party steps forward to do this? {', '.join(pc_names[:-1])}, or {pc_names[-1]}?'"
                    elif len(pc_names) == 1:
                        ask_party_example = f"'Does {pc_names[0]} step forward to attempt this?'"
                    else:
                        ask_party_example = "'Which character steps forward to attempt this?'"
                    prompt_to_send = (
                        f"[TABLETOP ROLEPLAY ACTION — CAMPAIGN: {camp_title}]\n"
                        f"Player Action / Dialogue: {clean_text}\n"
                        f"[GAME MASTER DIRECTIVE: Adjudicate this action strictly within the active adventure '{camp_title}'.\n"
                        f"- MANDATORY CHARACTER SELECTION & PLAYER AGENCY:\n"
                        f"  * Active Party Roster: {party_label}. YOU DO NOT CHOOSE WHO ACTS!\n"
                        f"  * If the player specifies which character acts: resolve immediately with that character.\n"
                        f"  * If the player did NOT name a character (e.g. '{clean_text}'):\n"
                        f"    - If this is dialogue, asking an NPC questions, or movement: DO NOT ROLL DICE! Answer directly in-character as the NPC or describe the travel.\n"
                        f"    - If an action genuinely requires a skill check: ASK THE TABLE: {ask_party_example} DO NOT arbitrarily pick an actor or call roll_dice until the player specifies who acts!\n"
                        f"- STRICT BAN ON UNSOLICITED DIALOGUE ROLLS: Routine conversation with NPCs (asking questions, pressing for clues, talking to guards) is NORMAL DIALOGUE, NOT a Persuasion check! Moving to an area (e.g. heading to the western gate) is MOVEMENT, NOT a Survival check! Never roll dice for ordinary conversation or travel!\n"
                        f"- ACTOR ATTRIBUTION & CLEAN NARRATION: Every dice roll MUST be explicitly attributed to a character or monster/DM. Always pass their name in `character_name` when calling `roll_dice`. In your narration, state the character and the final total (e.g. '<Character> rolled a 16')—DO NOT read off or append dice formulas like '(1d20+4)'.\n"
                        f"- AUTONOMOUS REWARD & LOOT BESTOWAL: When the player asks you to grant class-appropriate weapons or gear upon a successful check without naming exact items, DO NOT ask them which items to add—call `grant_loot(mode='class_reward', character_name='all', ...)` (or `complete_quest` at quest end, or `manage_party_inventory` for exact items) immediately in this same turn using tier-scaled, proficiency-legal gear for each hero.\n"
                        f"- Do NOT answer as a general desktop assistant.]"
                    )

            send_kwargs: Dict[str, Any] = {"display_text": display_text}
            if workspace_type == "project":
                if web_search is not None:
                    send_kwargs["web_search_override"] = bool(web_search)
                if reasoning_mode:
                    send_kwargs["reasoning_mode_override"] = str(reasoning_mode).strip().lower()
                if max_steps is not None:
                    send_kwargs["max_steps_override"] = max_steps
            coro = eng.send_text(prompt_to_send, **send_kwargs)
            asyncio.run_coroutine_threadsafe(coro, self._loop)
            return {"success": True, "session_id": sid}
        except Exception as e:
            logger.error(f"[GUI_BRIDGE] send_workspace_message error: {e}", exc_info=True)
            return {"success": False, "error": str(e)}

    def set_active_workspace(
        self,
        workspace_type: str,
        context_id: str,
        display_name: Optional[str] = None
    ) -> Dict[str, Any]:
        """Switches workspace context and rehydrates history."""
        eng = getattr(self, "_engine", getattr(self, "engine", None))
        resolved_ctx = str(context_id or "").strip()
        if resolved_ctx in ("", "__active__"):
            if workspace_type == "campaign" and getattr(self, "ttrpg_service", None) is not None:
                resolved_ctx = str(
                    getattr(self.ttrpg_service, "active_campaign_id", None)
                    or (getattr(self.ttrpg_service, "manifest", None) or {}).get("active_campaign")
                    or "default"
                )
            elif workspace_type == "game" and getattr(self, "game_mgr", None) is not None:
                resolved_ctx = str((getattr(self.game_mgr, "data", {}) or {}).get("active_profile") or "default")
            elif workspace_type == "project" and getattr(self, "project_service", None) is not None:
                resolved_ctx = str((getattr(self.project_service, "data", {}) or {}).get("active_project") or "default")
            else:
                resolved_ctx = "default"
        if eng and hasattr(eng, "set_active_workspace"):
            history = eng.set_active_workspace(workspace_type, resolved_ctx, display_name)
            formatted = self._format_history_turns(history)
            self._broadcast_companion_tabs_updated()
            return {"status": "success", "history": formatted, "session_id": f"{workspace_type}_{resolved_ctx}"}
        return {"status": "error", "message": "Engine not initialized"}

    # --- D&D 5e (2014 & 2024) SRD Compendium & Custom Homebrew Endpoints ---

    def search_dnd_compendium(
        self,
        category: str = "all",
        query: str = "",
        edition: str = "all",
        filters: Optional[Dict[str, Any]] = None,
        homebrew_only: bool = False,
        limit: int = 200,
    ) -> Dict[str, Any]:
        """Searches the offline D&D 5e (2014/2024 SRD + Homebrew) compendium."""
        try:
            from core.compendiums import search_compendium, get_compendium_stats
            items = search_compendium(
                category=category,
                query=query,
                edition=edition,
                filters=filters,
                homebrew_only=bool(homebrew_only),
                limit=int(limit) if limit else 200,
            )
            stats = get_compendium_stats()
            return {"status": "success", "items": items, "count": len(items), "stats": stats}
        except Exception as e:
            logger.error(f"[GUI_BRIDGE] search_dnd_compendium error: {e}", exc_info=True)
            return {"status": "error", "message": str(e), "items": [], "count": 0}

    def get_dnd_compendium_item(
        self,
        category: str,
        index_or_name: str,
        edition: str = "2024",
    ) -> Dict[str, Any]:
        """Retrieves full details (including pack contents or 2014/2024 notes) for a compendium item."""
        try:
            from core.compendiums.dnd_weapons import get_weapon
            from core.compendiums.dnd_armor import get_armor
            from core.compendiums.dnd_items import get_item, expand_pack_contents
            from core.compendiums.dnd_spells import get_spell

            cat = (category or "").strip().lower()
            entry = None
            if cat in ("weapons", "weapon"):
                entry = get_weapon(index_or_name)
            elif cat in ("armor", "armors", "shield", "shields"):
                entry = get_armor(index_or_name)
            elif cat in ("items", "item", "gear", "magic_items"):
                entry = get_item(index_or_name)
                if entry and entry.get("contents"):
                    entry["expanded_contents"] = expand_pack_contents(entry.get("index") or entry["name"])
            elif cat in ("spells", "spell"):
                entry = get_spell(index_or_name, edition=edition)

            if not entry:
                return {"status": "error", "message": f"'{index_or_name}' not found in '{category}'."}
            return {"status": "success", "item": entry}
        except Exception as e:
            logger.error(f"[GUI_BRIDGE] get_dnd_compendium_item error: {e}", exc_info=True)
            return {"status": "error", "message": str(e)}

    def get_dnd_compendium_stats(self) -> Dict[str, Any]:
        """Returns entry counts across Weapons, Armor, Items, Spells, and Homebrew."""
        try:
            from core.compendiums import get_compendium_stats
            return {"status": "success", "stats": get_compendium_stats()}
        except Exception as e:
            logger.error(f"[GUI_BRIDGE] get_dnd_compendium_stats error: {e}", exc_info=True)
            return {"status": "error", "message": str(e)}

    def list_weapon_masteries(self) -> Dict[str, Any]:
        """Returns 2024 D&D 5e Weapon Mastery properties (Cleave, Graze, Nick, Push, Sap, Slow, Topple, Vex)."""
        try:
            from core.compendiums.dnd_weapons import list_weapon_masteries
            return {"status": "success", "masteries": list_weapon_masteries()}
        except Exception as e:
            return {"status": "error", "message": str(e), "masteries": []}

    def list_homebrew_entries(self, category: str = "all") -> Dict[str, Any]:
        """Lists all custom homebrew weapons, armor, items, and spells."""
        try:
            from core.compendiums.homebrew_manager import get_default_homebrew_manager
            entries = get_default_homebrew_manager().list_entries(category=category)
            return {"status": "success", "entries": entries, "count": len(entries)}
        except Exception as e:
            logger.error(f"[GUI_BRIDGE] list_homebrew_entries error: {e}", exc_info=True)
            return {"status": "error", "message": str(e), "entries": []}

    def save_homebrew_entry(self, category: str, entry_data: Dict[str, Any]) -> Dict[str, Any]:
        """Creates or updates a custom homebrew weapon, armor, item, or spell."""
        try:
            from core.compendiums.homebrew_manager import get_default_homebrew_manager
            res = get_default_homebrew_manager().save_entry(category=category, entry=entry_data or {})
            if res.get("status") == "success":
                self._on_engine_event("homebrew_updated", res)
            return res
        except Exception as e:
            logger.error(f"[GUI_BRIDGE] save_homebrew_entry error: {e}", exc_info=True)
            return {"status": "error", "message": str(e)}

    def delete_homebrew_entry(self, category: str, entry_id: str) -> Dict[str, Any]:
        """Deletes a custom homebrew entry from persistent JSON storage."""
        try:
            from core.compendiums.homebrew_manager import get_default_homebrew_manager
            res = get_default_homebrew_manager().delete_entry(category=category, entry_id=entry_id)
            if res.get("status") == "success":
                self._on_engine_event("homebrew_updated", res)
            return res
        except Exception as e:
            logger.error(f"[GUI_BRIDGE] delete_homebrew_entry error: {e}", exc_info=True)
            return {"status": "error", "message": str(e)}

    def add_compendium_entry_to_character(
        self,
        character_name: str,
        category: str,
        index_or_name: str,
        edition: str = "2024",
        expand_pack: bool = True,
        qty: int = 1,
        equip: bool = False,
        bypass_class_check: bool = False,
        prepare_spell: Optional[bool] = None,
    ) -> Dict[str, Any]:
        """Grants a compendium item/weapon/armor/spell directly to a character in the active campaign."""
        try:
            res = self.ttrpg_service.add_compendium_entry_to_character(
                character_name=character_name,
                category=category,
                index_or_name=index_or_name,
                edition=edition,
                expand_pack=bool(expand_pack),
                qty=max(1, int(qty or 1)),
                equip=bool(equip),
                bypass_class_check=bool(bypass_class_check),
                prepare_spell=prepare_spell,
            )
            if res.get("status") == "success":
                self._on_engine_event("ttrpg_state_updated", res)
                self._on_engine_event("roster_updated", self.ttrpg_service.get_campaign_roster())
            return res
        except Exception as e:
            logger.error(f"[GUI_BRIDGE] add_compendium_entry_to_character error: {e}", exc_info=True)
            return {"status": "error", "message": str(e)}

    def check_character_spell_legality(
        self,
        character_name: str,
        edition: str = "2024",
    ) -> Dict[str, Any]:
        """Checks if a campaign character's prepared and known spells adhere to D&D 5e limits."""
        try:
            res = self.ttrpg_service.check_character_spell_legality(character_name, edition=edition)
            res["status"] = "success"
            return res
        except Exception as e:
            logger.error(f"[GUI_BRIDGE] check_character_spell_legality error: {e}", exc_info=True)
            return {"status": "error", "message": str(e), "is_legal": True}

    def check_spell_class_eligibility(
        self,
        character_name: str,
        spell_name: str,
        edition: str = "2024",
    ) -> Dict[str, Any]:
        """Validates if a campaign character is eligible to learn/prepare a spell according to D&D 5e class rules."""
        try:
            if not self.ttrpg_service._ensure_active_state():
                return {"status": "error", "message": "No active campaign loaded.", "can_learn": True}
            cid, char_data = self.ttrpg_service._find_character(character_name)
            if not char_data:
                return {"status": "error", "message": f"Character '{character_name}' not found.", "can_learn": True}
            from core.compendiums.dnd_spells import validate_character_spell_assignment
            val = validate_character_spell_assignment(char_data, spell_name, edition=edition)
            val["status"] = "success"
            return val
        except Exception as e:
            logger.error(f"[GUI_BRIDGE] check_spell_class_eligibility error: {e}", exc_info=True)
            return {"status": "error", "message": str(e), "can_learn": True}

    # --- Phase 2: Location-Based Merchant Shop & Interactive Short / Long Rest ---

    def get_merchant_catalog(
        self,
        specialty: str = "all",
        query: str = "",
        edition: Optional[str] = None,
        price_multiplier: float = 1.0,
        include_magic: bool = False,
    ) -> Dict[str, Any]:
        """Returns priced shop items/weapons/armor with location markup/discount multiplier."""
        try:
            return self.ttrpg_service.get_merchant_catalog(
                specialty=specialty,
                query=query,
                edition=edition,
                price_multiplier=float(price_multiplier or 1.0),
                include_magic=bool(include_magic),
            )
        except Exception as e:
            logger.error(f"[GUI_BRIDGE] get_merchant_catalog error: {e}", exc_info=True)
            return {"status": "error", "message": str(e), "items": []}

    def open_merchant_shop(
        self,
        shop_name: str = "Local Merchant",
        location_name: str = "",
        price_multiplier: float = 1.0,
        specialty: str = "general",
        description: str = "",
        include_magic: bool = False,
    ) -> Dict[str, Any]:
        """Sets active shop metadata and emits shop_opened event."""
        try:
            res = self.ttrpg_service.set_active_shop(
                shop_name=shop_name,
                location_name=location_name,
                include_magic=bool(include_magic),
            )
            if res.get("status") == "success":
                self._on_engine_event("shop_opened", res["shop"])
                self._on_engine_event("ttrpg_state_updated", res)
            return res
        except Exception as e:
            logger.error(f"[GUI_BRIDGE] open_merchant_shop error: {e}", exc_info=True)
            return {"status": "error", "message": str(e)}

    def purchase_merchant_item(
        self,
        character_name: str,
        category: str = "auto",
        index_or_name: str = "",
        qty: int = 1,
        price_multiplier: float = 1.0,
        expand_pack: bool = True,
        edition: Optional[str] = None,
        equip: bool = False,
    ) -> Dict[str, Any]:
        """Purchases an item from the active shop using character currency."""
        try:
            res = self.ttrpg_service.purchase_merchant_item(
                character_name=character_name,
                category=category,
                index_or_name=index_or_name,
                qty=max(1, int(qty or 1)),
                price_multiplier=float(price_multiplier or 1.0),
                expand_pack=bool(expand_pack),
                edition=edition,
                equip=bool(equip),
            )
            if res.get("status") == "success":
                self._on_engine_event("ttrpg_state_updated", res)
                self._on_engine_event("roster_updated", self.ttrpg_service.get_campaign_roster())
            return res
        except Exception as e:
            logger.error(f"[GUI_BRIDGE] purchase_merchant_item error: {e}", exc_info=True)
            return {"status": "error", "message": str(e)}

    def sell_merchant_item(
        self,
        character_name: str,
        item_name: str,
        sell_rate: float = 0.5,
        qty: int = 1,
        source: str = "auto",
        override_value_gp: Optional[float] = None,
    ) -> Dict[str, Any]:
        """Sells an owned inventory item or weapon to a merchant."""
        try:
            res = self.ttrpg_service.sell_merchant_item(
                character_name=character_name,
                item_name=item_name,
                sell_rate=float(sell_rate or 0.5),
                qty=max(1, int(qty or 1)),
                source=source,
                override_value_gp=override_value_gp,
            )
            if res.get("status") == "success":
                self._on_engine_event("ttrpg_state_updated", res)
                self._on_engine_event("roster_updated", self.ttrpg_service.get_campaign_roster())
            return res
        except Exception as e:
            logger.error(f"[GUI_BRIDGE] sell_merchant_item error: {e}", exc_info=True)
            return {"status": "error", "message": str(e)}

    def get_rest_modal_state(self, rest_type: str = "short", edition: Optional[str] = None) -> Dict[str, Any]:
        """Returns interactive Short/Long Rest state across all campaign characters."""
        try:
            return self.ttrpg_service.get_rest_modal_state(rest_type=rest_type, edition=edition)
        except Exception as e:
            logger.error(f"[GUI_BRIDGE] get_rest_modal_state error: {e}", exc_info=True)
            return {"status": "error", "message": str(e), "characters": []}

    def commit_party_rest(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        """Applies interactive Short/Long Rest choices (Hit Dice, consumables, gear, attunement, spells)."""
        try:
            res = self.ttrpg_service.commit_interactive_rest(payload or {})
            if res.get("status") == "success":
                self._on_engine_event("ttrpg_state_updated", res)
                self._on_engine_event("roster_updated", self.ttrpg_service.get_campaign_roster())
            return res
        except Exception as e:
            logger.error(f"[GUI_BRIDGE] commit_party_rest error: {e}", exc_info=True)
            return {"status": "error", "message": str(e)}

    # --- Phase 3: D&D 5e (2014 & 2024) Guided Level-Up & Multiclass Wizard ---

    @staticmethod
    def _is_dnd_character_dict(char_data: Dict[str, Any]) -> bool:
        ruleset = str(char_data.get("ruleset") or char_data.get("native_system") or "").strip().lower()
        if ruleset in ("coc_7e", "coc", "call_of_cthulhu", "cyberpunk_red", "cyberpunk", "pf2e", "pathfinder", "pathfinder_2e"):
            return False
        attrs = char_data.get("attributes") or {}
        vitals = char_data.get("vitals") or {}
        if "SAN" in vitals or "sanity" in vitals:
            return False
        if any(k in ruleset for k in ("dnd", "5e", "dungeons", "heroic_d20", "fantasy")):
            return True
        if attrs.get("Strength") is not None:
            return True
        return True if not ruleset else False

    def get_character_advancement_options(
        self,
        char_id_or_name: str,
        edition: Optional[str] = None,
        target_class: Optional[str] = None,
        source: str = "campaign",
        bypass_prereqs: bool = False,
    ) -> Dict[str, Any]:
        """Returns Guided Level-Up & Multiclass options for a Campaign or Vault character."""
        try:
            src = str(source or "campaign").strip().lower()
            if src == "vault":
                eng = getattr(self, "_engine", getattr(self, "engine", None))
                svc = getattr(eng, "vault_service", None)
                if not svc:
                    from core.character_vault_service import CharacterVaultService
                    svc = CharacterVaultService()
                char_obj = svc.get_character(char_id_or_name)
                if not char_obj:
                    return {"status": "error", "message": f"Character '{char_id_or_name}' not found in Vault."}
                if not self._is_dnd_character_dict(char_obj):
                    return {
                        "status": "success",
                        "is_dnd": False,
                        "source": "vault",
                        "ruleset": char_obj.get("ruleset") or char_obj.get("native_system") or "generic",
                        "ruleset_label": char_obj.get("ruleset_label") or char_obj.get("ruleset") or "Tabletop RPG",
                        "character_id": char_obj.get("id", char_id_or_name),
                        "character_name": char_obj.get("name", "Adventurer"),
                        "archetype": char_obj.get("archetype", ""),
                        "current_total_level": int(char_obj.get("level", 1) or 1),
                        "next_total_level": int(char_obj.get("level", 1) or 1) + 1,
                        "experience_points": int(char_obj.get("experience_points", 0) or 0),
                        "attributes": char_obj.get("attributes") or {},
                    }
                ed = edition if str(edition or "").strip() in ("2014", "2024") else (
                    char_obj.get("ruleset_edition")
                    or (self.ttrpg_service._get_campaign_edition() if hasattr(self.ttrpg_service, "_get_campaign_edition") else "2024")
                )
                res = svc.get_dnd_advancement_options(
                    char_id=char_obj["id"],
                    edition=ed,
                    target_class=target_class,
                    bypass_prereqs=bool(bypass_prereqs),
                )
                res["is_dnd"] = True
                res["ruleset"] = char_obj.get("ruleset") or "dnd_5e"
                return res

            # Campaign source
            if not self.ttrpg_service._ensure_active_state():
                return {"status": "error", "message": "No active campaign loaded."}
            cid, char_obj = self.ttrpg_service._find_character(char_id_or_name)
            if not char_obj:
                return {"status": "error", "message": f"Character '{char_id_or_name}' not found."}
            if not self._is_dnd_character_dict(char_obj):
                return {
                    "status": "success",
                    "is_dnd": False,
                    "source": "campaign",
                    "ruleset": char_obj.get("ruleset") or "generic",
                    "ruleset_label": char_obj.get("ruleset_label") or char_obj.get("ruleset") or "Tabletop RPG",
                    "character_id": cid,
                    "character_name": char_obj.get("name", char_id_or_name),
                    "archetype": char_obj.get("archetype", ""),
                    "current_total_level": int(char_obj.get("level", 1) or 1),
                    "next_total_level": int(char_obj.get("level", 1) or 1) + 1,
                    "experience_points": int(char_obj.get("experience_points", 0) or 0),
                    "attributes": char_obj.get("attributes") or {},
                }
            res = self.ttrpg_service.get_character_advancement_options(
                character_name_or_id=char_id_or_name,
                edition=edition,
                target_class=target_class,
                bypass_prereqs=bool(bypass_prereqs),
            )
            res["is_dnd"] = True
            res["ruleset"] = char_obj.get("ruleset") or "dnd_5e"
            return res
        except Exception as e:
            logger.error(f"[GUI_BRIDGE] get_character_advancement_options error: {e}", exc_info=True)
            return {"status": "error", "message": str(e)}

    def apply_character_dnd_level_up(
        self,
        char_id_or_name: str,
        payload: Optional[Dict[str, Any]] = None,
        source: str = "campaign",
    ) -> Dict[str, Any]:
        """Applies guided D&D 5e (2014 or 2024) single-class or multiclass level-up for Campaign or Vault."""
        try:
            src = str(source or "campaign").strip().lower()
            data = dict(payload or {})
            if src == "vault":
                eng = getattr(self, "_engine", getattr(self, "engine", None))
                svc = getattr(eng, "vault_service", None)
                if not svc:
                    from core.character_vault_service import CharacterVaultService
                    svc = CharacterVaultService()
                active_genre = eng._get_current_campaign_genre() if (eng and hasattr(eng, "_get_current_campaign_genre")) else None
                res = svc.apply_dnd_level_up(
                    char_id=char_id_or_name,
                    payload=data,
                    current_campaign_genre=active_genre,
                )
                if res.get("status") == "success":
                    updated_char = res.get("character")
                    chars = (self.ttrpg_service.active_state or {}).get("characters", {})
                    if updated_char and (
                        char_id_or_name in chars
                        or any(c.get("name") == updated_char.get("name") for c in chars.values())
                    ):
                        self.ttrpg_service.add_character(updated_char)
                        self._on_engine_event("ttrpg_state_updated", res)
                        self._on_engine_event("roster_updated", self.ttrpg_service.get_campaign_roster())
                    self._on_engine_event("vault_character_updated", res)
                return res

            res = self.ttrpg_service.apply_dnd_level_up(
                character_name_or_id=char_id_or_name,
                payload=data,
            )
            if res.get("status") == "success":
                self._on_engine_event("ttrpg_state_updated", res)
                self._on_engine_event("roster_updated", self.ttrpg_service.get_campaign_roster())
            return res
        except Exception as e:
            logger.error(f"[GUI_BRIDGE] apply_character_dnd_level_up error: {e}", exc_info=True)
            return {"status": "error", "message": str(e)}

    # =========================================================================
    # Application Version & GitHub Releases Auto-Updater
    # =========================================================================

    def get_app_version(self) -> Dict[str, Any]:
        """Returns the current application version, channel, and packaging mode."""
        from core.paths import is_frozen
        from core.version import APP_CHANNEL, APP_VERSION, GITHUB_RELEASES_PAGE, GITHUB_REPO
        return {
            "version": APP_VERSION,
            "channel": APP_CHANNEL,
            "repo": GITHUB_REPO,
            "releases_page": GITHUB_RELEASES_PAGE,
            "is_frozen": is_frozen(),
        }

    def check_for_updates(self, force: bool = False) -> Dict[str, Any]:
        """
        Checks GitHub Releases for a newer version than the local APP_VERSION.
        When force=False (auto-check on load), respects skipped_update_version.
        """
        from core.updater import check_for_updates as _check_updates
        result = _check_updates()
        with self._config_lock:
            skipped = str(self._config.get("skipped_update_version") or "").strip()
        latest = str(result.get("latest_version") or "").strip()
        result["skipped"] = bool(
            not force
            and result.get("update_available")
            and skipped
            and latest
            and skipped == latest
        )
        return result

    def skip_update_version(self, version: str) -> Dict[str, Any]:
        """Persists a version string to skip automatic startup update prompts for it."""
        clean_ver = str(version or "").strip()
        with self._config_lock:
            self._config["skipped_update_version"] = clean_ver
            save_config_atomic(self._config, self._config_path)
        return {"success": True, "skipped_update_version": clean_ver}

    def open_release_page(self, url: str = "") -> Dict[str, Any]:
        """Opens the GitHub release URL in the user's default browser."""
        import webbrowser
        from core.updater import is_trusted_github_url
        from core.version import GITHUB_RELEASES_PAGE
        target = str(url or "").strip() or GITHUB_RELEASES_PAGE
        if not is_trusted_github_url(target):
            target = GITHUB_RELEASES_PAGE
        try:
            webbrowser.open(target)
            return {"success": True, "url": target}
        except Exception as e:
            return {"success": False, "error": str(e)}

    def download_and_install_update(self, download_url: str = "", expected_sha256: str = "") -> Dict[str, Any]:
        """
        Downloads, SHA-256 verifies, and stages the release .zip on a background thread,
        pushes progress events ('update_progress') to the UI, performs an atomic
        pure-Python .old rename swap, relaunches Soleneth.exe, and exits cleanly.
        """
        from core.paths import is_frozen
        from core.updater import (
            apply_staged_update_and_relaunch,
            check_for_updates as _check_updates,
            download_and_stage_update,
        )

        if getattr(self, "_update_in_progress", False):
            return {"success": False, "error": "An update download is already in progress."}

        if not is_frozen():
            return {
                "success": False,
                "dev_mode": True,
                "error": "Auto-install only runs in the packaged Soleneth.exe build. Use Git pull or download from GitHub Releases.",
            }

        target_url = str(download_url or "").strip()
        target_sha256 = str(expected_sha256 or "").strip()
        if not target_url or not target_sha256:
            check_res = _check_updates()
            if not target_url:
                target_url = str(check_res.get("download_url") or "").strip()
            if not target_sha256:
                target_sha256 = str(check_res.get("expected_sha256") or "").strip()
        if not target_url:
            return {
                "success": False,
                "error": "No downloadable .zip asset found on the latest GitHub release.",
            }

        self._update_in_progress = True

        def _worker():
            last_pct = -1
            try:
                def _on_progress(downloaded: int, total: int, stage: str):
                    nonlocal last_pct
                    if stage == "downloading":
                        pct = int((downloaded * 100) / total) if total > 0 else 0
                        if pct == last_pct and downloaded < total:
                            return
                        last_pct = pct
                        mb_done = downloaded / (1024 * 1024)
                        mb_tot = total / (1024 * 1024) if total > 0 else 0
                        msg = (
                            f"Downloading update... {mb_done:.1f} / {mb_tot:.1f} MB ({pct}%)"
                            if total > 0
                            else f"Downloading update... {mb_done:.1f} MB"
                        )
                        self._on_engine_event("update_progress", {
                            "stage": "downloading",
                            "percent": pct,
                            "downloaded": downloaded,
                            "total": total,
                            "message": msg,
                        })
                    elif stage == "extracting":
                        self._on_engine_event("update_progress", {
                            "stage": "extracting",
                            "percent": 100,
                            "message": "Verifying and extracting update package...",
                        })

                staged = download_and_stage_update(
                    target_url,
                    progress_cb=_on_progress,
                    expected_sha256=target_sha256,
                )
                if not staged.get("success"):
                    self._on_engine_event("update_progress", {
                        "stage": "error",
                        "message": staged.get("error") or "Update staging failed.",
                    })
                    return

                self._on_engine_event("update_progress", {
                    "stage": "applying",
                    "percent": 100,
                    "message": "Applying update and restarting Soleneth...",
                })

                launched = apply_staged_update_and_relaunch(
                    payload_dir=staged["payload_dir"],
                    stage_dir=staged["stage_dir"],
                    exe_name=staged.get("exe_name", "Soleneth.exe"),
                    app_dir=staged.get("app_dir"),
                )
                if not launched.get("success"):
                    self._on_engine_event("update_progress", {
                        "stage": "error",
                        "message": launched.get("error") or "Failed to apply update.",
                    })
                    return

                # Brief pause so UI renders the 'restarting' state before closing windows
                time.sleep(0.45)
                if getattr(self, "_engine", None) and getattr(self._engine, "audio_ducking_service", None):
                    try:
                        duck_svc = self._engine.audio_ducking_service
                        if hasattr(duck_svc, "shutdown"):
                            duck_svc.shutdown()
                        else:
                            duck_svc.restore_all()
                    except Exception:
                        pass
                if getattr(self, "_hud_window", None) and hasattr(self._hud_window, "close_all"):
                    self._hud_window.close_all()
                elif getattr(self, "_window", None):
                    try:
                        self._window.destroy()
                    except Exception:
                        os._exit(0)
                else:
                    os._exit(0)
            except Exception as exc:
                logger.error(f"[UPDATER] Background update worker error: {exc}", exc_info=True)
                self._on_engine_event("update_progress", {
                    "stage": "error",
                    "message": str(exc),
                })
            finally:
                self._update_in_progress = False

        threading.Thread(target=_worker, daemon=True).start()
        return {"success": True, "started": True}

    # =========================================================================
    # Phone / Tablet LAN Companion Deck
    # =========================================================================

    def _start_companion_media_watcher(self) -> None:
        """Starts a lightweight background watcher that pushes media start/track/stop updates to connected phones and HUD."""
        if getattr(self, "_companion_media_watcher_started", False):
            return
        self._companion_media_watcher_started = True

        def _watch_loop():
            while True:
                time.sleep(2.0)
                try:
                    srv = getattr(self, "_companion_server", None)
                    has_phone = bool(
                        srv is not None
                        and getattr(srv, "is_running", False)
                        and getattr(srv, "connected_count", 0) > 0
                    )
                    in_app = self._get_in_app_media_service() if hasattr(self, "_get_in_app_media_service") else None
                    has_in_app = bool(in_app is not None and in_app.has_media_session())
                    if has_phone or has_in_app:
                        self.get_hud_media_state(broadcast_if_changed=True)
                except Exception:
                    pass

        threading.Thread(target=_watch_loop, daemon=True, name="Soleneth-CompanionMediaWatcher").start()

    def _init_companion_deck(self) -> None:
        """Initializes the optional LAN Companion Server and hooks live telemetry/project events."""
        self._companion_recent_transcript = collections.deque(maxlen=20)
        self._companion_last_status = {"state": "standby", "message": ""}
        self._companion_last_error: Optional[str] = None
        self._companion_pending_totp_secret: Optional[str] = None
        self._start_companion_media_watcher()

        from core.paths import user_data_path
        from security.token_vault import OAuthTokenVault, DEFAULT_VAULT_PATH
        vault_path = DEFAULT_VAULT_PATH
        default_cfg_path = os.path.abspath(user_data_path("config.json"))
        if getattr(self, "_config_path", None) and os.path.abspath(self._config_path) != default_cfg_path:
            vault_path = os.path.join(os.path.dirname(os.path.abspath(self._config_path)), "oauth_tokens.json")
        self._companion_vault = OAuthTokenVault(vault_path=vault_path)

        cd_cfg = self._config.get("companion_deck") or {}
        pin = str(cd_cfg.get("pin") or "")
        token = str(cd_cfg.get("session_token") or "")
        ttl_hours = int(cd_cfg.get("session_ttl_hours", 168) or 168)
        totp_secret = self._companion_vault.get_secret("companion_totp_secret")
        totp_enabled = bool(cd_cfg.get("totp_enabled", False) and totp_secret)
        if bool(cd_cfg.get("totp_enabled", False)) and not totp_secret:
            # Self-heal inconsistent state if secret is missing from machine-local vault
            cd_cfg["totp_enabled"] = False

        from core.companion_server import CompanionServer
        from core.companion_tunnel import CompanionTunnelManager
        mod_mgr = self._get_module_manager()
        self._companion_server = CompanionServer(
            snapshot_provider=self._build_companion_snapshot,
            action_handler=self._handle_companion_action,
            pin=pin,
            session_token=token,
            on_client_count_changed=self._on_companion_client_count_changed,
            session_ttl_hours=ttl_hours,
            totp_enabled=totp_enabled,
            totp_secret=totp_secret,
            text_command_handler=self._handle_companion_text_command,
            voice_command_handler=self._handle_companion_voice_command,
            on_sessions_changed=lambda _cnt: self._on_companion_status_changed(),
            stop_playback_handler=self._handle_companion_stop_playback,
            documents_list_handler=self._handle_companion_documents_list,
            document_content_handler=self._handle_companion_document_content,
            sessions_store=self._companion_vault,
            context_provider=self._build_companion_context,
            mode_switch_handler=self._handle_companion_mode_switch,
            module_manager=mod_mgr,
            read_aloud_handler=self._handle_companion_read_aloud,
        )
        self._companion_tunnel = CompanionTunnelManager()
        eng = getattr(self, "_engine", None) or getattr(self, "engine", None)
        if eng is not None:
            if callable(getattr(eng, "set_companion_server", None)):
                eng.set_companion_server(self._companion_server)
            else:
                eng._companion_server = self._companion_server

        # Hook live telemetry & project updates cleanly without clobbering existing callbacks
        if hasattr(self, "game_mgr") and self.game_mgr is not None:
            orig_tel_cb = getattr(self.game_mgr, "on_telemetry_event", None)

            def _companion_tel_hook(game_id: str, event_type: str, raw_event: dict, state_snapshot: dict):
                if callable(orig_tel_cb):
                    orig_tel_cb(game_id, event_type, raw_event, state_snapshot)
                self._update_companion_witchspace_target(event_type, raw_event)
                srv = getattr(self, "_companion_server", None)
                if srv is not None and srv.is_running and self._get_companion_mode() == "game":
                    tabs = self._get_companion_tabs_for_game(game_id)
                    sources = {t.get("source") for t in tabs}
                    from core.companion_server import resolve_companion_tab_data
                    tab_updates: Dict[str, Any] = {}
                    for t in tabs:
                        src = t.get("source")
                        if src in ("cargo", "construction_sites", "active_quests_and_scratchpad", "quick_controls"):
                            tab_updates[t["id"]] = resolve_companion_tab_data(
                                src,
                                game_mgr=self.game_mgr,
                                gui_bridge=self,
                                game_id=game_id,
                                adapter_state=state_snapshot,
                            )
                    san = self._sanitize_companion_telemetry(state_snapshot)
                    intel_attached = self._attach_companion_ed_system_intel(
                        san,
                        {"mode": "game"},
                        game_id,
                        state_snapshot,
                        event_type=event_type,
                        raw_event=raw_event,
                    )
                    ext_extra = self._attach_companion_extension_telemetry(san, game_id)
                    if tab_updates or ext_extra or intel_attached:
                        srv.broadcast("game_telemetry_update", {
                            "game_id": game_id,
                            "event_type": event_type,
                            "tab_data": tab_updates,
                            "game_telemetry": san["telemetry"],
                            "game_flags": san["flags"],
                            "game_status": san["status"],
                        })
                    if "ed_plotter" in sources:
                        try:
                            srv.broadcast("ed_plotter_update", self._get_sanitized_plotter_snapshot())
                        except Exception:
                            pass

            self.game_mgr.on_telemetry_event = _companion_tel_hook
            if getattr(self.game_mgr, "active_telemetry_adapter", None) is not None:
                active_gid = self.game_mgr.data.get("active_profile", "")
                self.game_mgr.active_telemetry_adapter.on_event = (
                    lambda ev_t, raw_e, st_s, _g=active_gid: _companion_tel_hook(_g, ev_t, raw_e, st_s)
                )

            orig_sync_proj = getattr(self.game_mgr, "sync_project_tracker_to_scratchpad", None)
            if callable(orig_sync_proj):
                def _companion_proj_hook(game_id: str, project_id: str, project_data: dict) -> bool:
                    changed = orig_sync_proj(game_id, project_id, project_data)
                    srv = getattr(self, "_companion_server", None)
                    if srv is not None and srv.is_running and self._get_companion_mode() == "game":
                        tabs = self._get_companion_tabs_for_game(game_id)
                        from core.companion_server import resolve_companion_tab_data
                        tab_updates: Dict[str, Any] = {}
                        for t in tabs:
                            if t.get("source") in ("construction_sites", "active_quests_and_scratchpad"):
                                tab_updates[t["id"]] = resolve_companion_tab_data(
                                    t["source"],
                                    game_mgr=self.game_mgr,
                                    gui_bridge=self,
                                    game_id=game_id,
                                )
                        if tab_updates:
                            srv.broadcast("project_update", {
                                "game_id": game_id,
                                "tab_data": tab_updates,
                            })
                    return changed

                self.game_mgr.sync_project_tracker_to_scratchpad = _companion_proj_hook
                if getattr(self.game_mgr, "active_telemetry_adapter", None) is not None and hasattr(
                    self.game_mgr.active_telemetry_adapter, "on_project_update"
                ):
                    active_gid = self.game_mgr.data.get("active_profile", "")
                    self.game_mgr.active_telemetry_adapter.on_project_update = (
                        lambda pid, pdata, _gid=active_gid: _companion_proj_hook(_gid, pid, pdata)
                    )

        # Auto-start only if explicitly enabled and NOT running inside unittest / test harness
        is_test_env = os.environ.get("SOLENETH_TESTING") == "1" or "unittest" in sys.modules
        if bool(cd_cfg.get("enabled", False)) and not is_test_env:
            self._apply_companion_runtime_state()

    def _on_companion_status_changed(self) -> None:
        try:
            self._on_engine_event("companion_deck_status_updated", self._build_companion_status_dict())
        except Exception:
            pass

    def _on_companion_client_count_changed(self, count: int) -> None:
        try:
            self._on_engine_event("companion_deck_clients", {"connected_count": int(count)})
        except Exception:
            pass

    def _get_companion_mode(self) -> str:
        """
        Determines the current active Companion Deck mode:
        - 'ttrpg': Active workspace is 'campaign' or live TTRPG DM session is active.
        - 'game': Active workspace is 'game' or Game Mode is enabled.
        - 'chat': General / Project chat mode (HUD only).
        """
        eng = getattr(self, "_engine", None) or getattr(self, "engine", None)
        raw_ws = getattr(eng, "active_workspace_type", "general") if eng is not None else "general"
        ws_type = raw_ws.strip().lower() if isinstance(raw_ws, str) else "general"

        ttrpg_active = False
        if eng is not None and callable(getattr(eng, "is_ttrpg_session_active", None)):
            try:
                res = eng.is_ttrpg_session_active()
                if isinstance(res, bool):
                    ttrpg_active = res
            except Exception:
                ttrpg_active = False

        game_mode_active = False
        if getattr(self, "game_mgr", None) is not None:
            gm_flag = getattr(self.game_mgr, "game_mode_enabled", False)
            if isinstance(gm_flag, bool):
                game_mode_active = gm_flag

        if ws_type == "campaign" or ttrpg_active:
            return "ttrpg"
        if ws_type == "game" or game_mode_active:
            return "game"
        if ws_type == "project":
            return "project"
        return "chat"

    def _get_companion_tabs_for_game(self, game_id: Optional[str] = None) -> List[Dict[str, Any]]:
        mode = self._get_companion_mode()
        hud_tab = {"id": "hud", "label": "Chat", "icon": "💬", "widget": "hud", "source": "live_hud"}

        if mode == "chat":
            return [
                hud_tab,
                {"id": "documents", "label": "Documents", "icon": "📄", "widget": "documents", "source": "documents"},
            ]

        if mode == "project":
            return [
                {"id": "hud", "label": "Conversation", "icon": "💬", "widget": "hud", "source": "live_hud"},
                {"id": "project_instructions", "label": "Instructions", "icon": "📝", "widget": "project_instructions", "source": "project_details"},
                {"id": "project_files", "label": "Files", "icon": "📂", "widget": "project_files", "source": "project_details"},
            ]

        if mode == "ttrpg":
            return [
                hud_tab,
                {"id": "ttrpg_party", "label": "Party", "icon": "🛡️", "widget": "ttrpg_party", "source": "ttrpg_party"},
                {"id": "ttrpg_gear", "label": "Gear", "icon": "🎒", "widget": "ttrpg_inventory", "source": "ttrpg_inventory"},
                {"id": "ttrpg_journal", "label": "Quest", "icon": "📜", "widget": "ttrpg_journal", "source": "ttrpg_journal"},
            ]

        if getattr(self, "game_mgr", None) is not None and hasattr(self.game_mgr, "get_companion_tabs"):
            try:
                tabs = self.game_mgr.get_companion_tabs(game_id)
                return [
                    t for t in (tabs or [])
                    if isinstance(t, dict)
                    and str(t.get("id") or "").strip().lower() != "documents"
                    and str(t.get("widget") or "").strip().lower() != "documents"
                    and str(t.get("source") or "").strip().lower() != "documents"
                ] or [hud_tab]
            except Exception:
                pass
        return [hud_tab]

    def _build_companion_tab_data(
        self,
        tabs: List[Dict[str, Any]],
        game_id: str,
        adapter_state: Optional[dict] = None,
        mode: Optional[str] = None,
    ) -> Dict[str, Any]:
        from core.companion_server import resolve_companion_tab_data

        active_mode = str(mode if mode is not None else self._get_companion_mode() or "").strip().lower()
        tab_data: Dict[str, Any] = {}
        for tab in tabs:
            if not isinstance(tab, dict):
                continue
            tid = str(tab.get("id") or "").strip()
            src = str(tab.get("source") or "").strip()
            if not tid or not src or src == "live_hud":
                continue
            if active_mode in ("game", "game_preview") and (
                tid.lower() == "documents"
                or src.lower() == "documents"
                or str(tab.get("widget") or "").strip().lower() == "documents"
            ):
                continue
            tab_data[tid] = resolve_companion_tab_data(
                src,
                game_mgr=getattr(self, "game_mgr", None),
                gui_bridge=self,
                game_id=game_id,
                adapter_state=adapter_state,
            )
        return tab_data

    def _get_preview_companion_tabs(self, game_id: str) -> List[Dict[str, Any]]:
        hud_tab = {"id": "hud", "label": "Chat", "icon": "💬", "widget": "hud", "source": "live_hud"}
        gid = str(game_id or "").strip()
        if not gid:
            return [hud_tab]
        def _filter_game_tabs(raw_list: Any) -> List[Dict[str, Any]]:
            return [
                t for t in (raw_list or [])
                if isinstance(t, dict)
                and str(t.get("id") or "").strip().lower() != "documents"
                and str(t.get("widget") or "").strip().lower() != "documents"
                and str(t.get("source") or "").strip().lower() != "documents"
            ]
        if getattr(self, "game_mgr", None) is not None and hasattr(self.game_mgr, "get_companion_tabs"):
            try:
                tabs = _filter_game_tabs(self.game_mgr.get_companion_tabs(gid))
                if len(tabs) > 1:
                    return tabs
            except Exception:
                pass
        try:
            mgr = self._get_module_manager()
            mod = mgr.get_local_module(gid) if mgr else None
            if isinstance(mod, dict):
                schema = mod.get("hud_schema") if isinstance(mod.get("hud_schema"), dict) else {}
                extra = _filter_game_tabs(schema.get("companion_tabs") if isinstance(schema.get("companion_tabs"), list) else [])
                if extra:
                    return [hud_tab, *extra]
        except Exception:
            pass
        return [hud_tab]

    def _resolve_preview_game_display_name(self, game_id: str) -> str:
        gid = str(game_id or "").strip()
        if not gid:
            return ""
        if getattr(self, "game_mgr", None) is not None and hasattr(self.game_mgr, "get_profile"):
            prof = self.game_mgr.get_profile(gid)
            if isinstance(prof, dict):
                nm = str(prof.get("display_name") or prof.get("name") or prof.get("title") or "").strip()
                if nm:
                    return nm
        try:
            mgr = self._get_module_manager()
            mod = mgr.get_local_module(gid) if mgr else None
            if isinstance(mod, dict) and mod.get("name"):
                return str(mod["name"]).strip()
        except Exception:
            pass
        return gid.replace("_", " ").title()

    _COMPANION_FORBIDDEN_TEL_RE = re.compile(
        r"(key|token|secret|password|auth|path|copilot_log|copilot_entries|scratchpad|pois)",
        re.IGNORECASE,
    )

    def _sanitize_companion_telemetry(self, state_snapshot: Optional[dict]) -> dict:
        src = state_snapshot if isinstance(state_snapshot, dict) else {}
        clean_tel: Dict[str, Any] = {}
        for k, val in src.items():
            if self._COMPANION_FORBIDDEN_TEL_RE.search(str(k)) or callable(val):
                continue
            clean_tel[k] = val
        raw_flags = src.get("state_flags") if isinstance(src.get("state_flags"), dict) else (
            src.get("flags") if isinstance(src.get("flags"), dict) else {}
        )
        return {
            "telemetry": clean_tel,
            "flags": dict(raw_flags),
            "status": "live" if bool(clean_tel.get("active")) else "standby",
        }

    def _get_companion_panel_meta(self, game_id: str, mode: str = "game") -> dict:
        gid = str(game_id or "").strip()
        if not gid or mode not in ("game", "game_preview"):
            return {"has_panel": False, "game_id": "", "panel_label": "Bridge"}
        prof = self.game_mgr.get_profile(gid) if (getattr(self, "game_mgr", None) and hasattr(self.game_mgr, "get_profile")) else None
        try:
            from core.game_modules import get_game_companion_panel
            info = get_game_companion_panel(gid, profile=prof, include_html=False)
            return {
                "has_panel": bool(info.get("has_panel")),
                "game_id": gid,
                "panel_label": str(info.get("panel_label") or "Bridge"),
            }
        except Exception:
            return {"has_panel": False, "game_id": gid, "panel_label": "Bridge"}

    def _build_companion_tabs_payload(self) -> dict:
        active_game = self._build_companion_active_game()
        gid = active_game.get("game_id") or ""
        tabs = self._get_companion_tabs_for_game(gid)
        srv = getattr(self, "_companion_server", None)
        preview_gid = str(getattr(srv, "_preview_module_id", "") or "").strip() if srv is not None else ""
        is_live_pc_game = (active_game.get("mode") == "game") and bool(active_game.get("is_running"))
        if preview_gid and not is_live_pc_game:
            gid = preview_gid
            tabs = self._get_preview_companion_tabs(preview_gid)
            pname = self._resolve_preview_game_display_name(preview_gid)
            active_game = {
                **active_game,
                "mode": "game_preview",
                "game_id": preview_gid,
                "title": f"Preview: {pname}",
                "is_running": False,
                "preview_mode": True,
                "tabs": [t["id"] for t in tabs if isinstance(t, dict) and t.get("id")],
            }
        adapter_state = None
        if getattr(self, "game_mgr", None) is not None:
            adapter = getattr(self.game_mgr, "active_telemetry_adapter", None)
            if adapter is not None and hasattr(adapter, "get_state"):
                try:
                    adapter_state = adapter.get_state()
                except Exception:
                    adapter_state = None
        san = self._sanitize_companion_telemetry(adapter_state) if active_game.get("mode") in ("game", "game_preview") else {"telemetry": {}, "flags": {}, "status": "standby"}
        self._attach_companion_ed_system_intel(san, active_game, gid, adapter_state)
        if active_game.get("mode") in ("game", "game_preview"):
            self._attach_companion_extension_telemetry(san, gid)
        return {
            "active_game": active_game,
            "companion_tabs": tabs,
            "companion_panel": self._get_companion_panel_meta(gid, mode=str(active_game.get("mode") or "")),
            "tab_data": self._build_companion_tab_data(tabs, gid, adapter_state=adapter_state, mode=str(active_game.get("mode") or "")),
            "game_telemetry": san["telemetry"],
            "game_flags": san["flags"],
            "game_status": san["status"],
        }

    def _update_companion_witchspace_target(self, event_type: str, raw_event: Any) -> None:
        raw = raw_event if isinstance(raw_event, dict) else {}
        ev_low = str(event_type or raw.get("event") or "").strip().lower()
        if ev_low == "startjump":
            if str(raw.get("JumpType") or "").strip().lower() == "hyperspace":
                sys_name = str(raw.get("StarSystem") or "").strip()
                if sys_name:
                    self._companion_witchspace_target = {
                        "star_system": sys_name,
                        "system_address": raw.get("SystemAddress"),
                        "ts": time.time(),
                    }
        elif ev_low in ("fsdjump", "location", "shutdown"):
            self._companion_witchspace_target = None

    def _on_ed_system_intel_ready(self, star_system: str, snap: dict) -> None:
        srv = getattr(self, "_companion_server", None)
        if srv is None or not getattr(srv, "is_running", False):
            return
        try:
            if hasattr(self, "_get_companion_mode") and self._get_companion_mode() != "game":
                return
            active_game = self._build_companion_active_game() if hasattr(self, "_build_companion_active_game") else {}
            gid = str((active_game or {}).get("game_id") or "").strip()
            if not gid and getattr(self, "game_mgr", None):
                gid = str((self.game_mgr.data or {}).get("active_profile") or "").strip()
            if not gid:
                return
            ready_sys = str(star_system or "").strip()
            if not ready_sys:
                return
            wt = getattr(self, "_companion_witchspace_target", None)
            in_transit = bool(
                isinstance(wt, dict)
                and str(wt.get("star_system") or "").strip().lower() == ready_sys.lower()
            )
            cur_sys = ""
            adapter = getattr(self.game_mgr, "active_telemetry_adapter", None) if getattr(self, "game_mgr", None) else None
            ad_state = adapter.get_state() if (adapter is not None and hasattr(adapter, "get_state")) else {}
            if isinstance(ad_state, dict):
                cur_sys = str(ad_state.get("star_system") or "").strip()
            if not in_transit and cur_sys and cur_sys.lower() != ready_sys.lower():
                return

            san = self._sanitize_companion_telemetry(ad_state) if hasattr(self, "_sanitize_companion_telemetry") else {
                "telemetry": {},
                "flags": {},
                "status": "live",
            }
            if isinstance(san.get("telemetry"), dict) and isinstance(snap, dict):
                intel_copy = dict(snap)
                if in_transit:
                    intel_copy["in_transit"] = True
                san["telemetry"]["system_intel"] = intel_copy
            srv.broadcast(
                "game_telemetry_update",
                {
                    "game_id": gid,
                    "event_type": "SystemIntelReady",
                    "game_telemetry": san.get("telemetry") or {},
                    "game_flags": san.get("flags") or {},
                    "game_status": san.get("status") or "live",
                },
            )
        except Exception:
            pass

    def _attach_companion_ed_system_intel(
        self,
        san: dict,
        active_game: dict,
        gid: str,
        adapter_state,
        event_type: str = "",
        raw_event: Optional[dict] = None,
    ) -> bool:
        if active_game.get("mode") not in ("game", "game_preview") or not gid:
            return False
        try:
            from core.game_extensions import load_bundled_submodule
            plotter_mod = load_bundled_submodule("elite_dangerous", "plotter")
            prof = self.game_mgr.get_profile(gid) if getattr(self, "game_mgr", None) else None
            if plotter_mod and plotter_mod.is_elite_dangerous_game(gid, prof):
                tele_d = san.get("telemetry") if isinstance(san.get("telemetry"), dict) else {}
                raw = raw_event if isinstance(raw_event, dict) else {}
                ev_low = str(event_type or raw.get("event") or "").strip().lower()
                wt = getattr(self, "_companion_witchspace_target", None)
                if isinstance(wt, dict) and (time.time() - float(wt.get("ts") or 0.0)) > 120.0:
                    wt = None
                    self._companion_witchspace_target = None

                in_transit = False
                sys_addr = None
                star_sys = ""
                if ev_low == "startjump" and str(raw.get("JumpType") or "").strip().lower() == "hyperspace":
                    star_sys = str(raw.get("StarSystem") or "").strip()
                    sys_addr = raw.get("SystemAddress")
                    in_transit = bool(star_sys)
                elif isinstance(wt, dict) and str(wt.get("star_system") or "").strip():
                    star_sys = str(wt["star_system"]).strip()
                    sys_addr = wt.get("system_address")
                    in_transit = True

                if not star_sys:
                    star_sys = str(tele_d.get("star_system") or "").strip()
                if not star_sys or star_sys.lower() in ("unknown", "—", "none"):
                    star_sys = self._resolve_last_known_ed_system()
                if star_sys:
                    intel_mod = load_bundled_submodule("elite_dangerous", "system_intel")
                    if intel_mod is not None:
                        mgr = intel_mod.get_ed_system_intel_manager()
                        if not getattr(self, "_ed_intel_push_registered", False) and hasattr(mgr, "register_on_ready_callback"):
                            mgr.register_on_ready_callback(self._on_ed_system_intel_ready)
                            self._ed_intel_push_registered = True
                        ad_dict = adapter_state if isinstance(adapter_state, dict) else tele_d
                        if sys_addr is None and isinstance(ad_dict, dict):
                            sys_addr = ad_dict.get("system_address")
                        try:
                            snap = mgr.get_system_intel_nonblocking(
                                star_sys,
                                adapter_state=ad_dict,
                                system_address=sys_addr,
                            )
                        except TypeError:
                            snap = mgr.get_system_intel_nonblocking(star_sys, adapter_state=ad_dict)
                        if isinstance(snap, dict):
                            intel_copy = dict(snap)
                            if in_transit:
                                intel_copy["in_transit"] = True
                            tele_d["system_intel"] = intel_copy
                            return True
        except Exception:
            pass
        return False

    def _attach_companion_extension_telemetry(self, san: dict, gid: str) -> bool:
        """Attaches extension-provided telemetry blocks to companion snapshots in a game-agnostic manner."""
        if not gid or not isinstance(san, dict):
            return False
        tele_d = san.get("telemetry")
        if not isinstance(tele_d, dict):
            return False
        try:
            ext = self._get_active_extension_for_game(gid)
            if ext is not None and hasattr(ext, "enrich_panel_telemetry"):
                extra = ext.enrich_panel_telemetry(gid, tele_d, game_manager=self.game_mgr)
                if isinstance(extra, dict) and extra:
                    tele_d.update(extra)
                    return True
        except Exception:
            pass
        return False

    def _broadcast_companion_tabs_updated(self) -> None:
        srv = getattr(self, "_companion_server", None)
        if srv is not None and srv.is_running:
            srv.broadcast("tabs_updated", self._build_companion_tabs_payload())

    def _broadcast_companion_plotter(self) -> None:
        srv = getattr(self, "_companion_server", None)
        if srv is not None and srv.is_running:
            tabs = self._get_companion_tabs_for_game()
            if any(t.get("source") == "ed_plotter" for t in tabs):
                srv.broadcast("ed_plotter_update", self._get_sanitized_plotter_snapshot())

    def _get_sanitized_plotter_snapshot(self) -> Optional[dict]:
        if not getattr(self, "game_mgr", None) or not getattr(self.game_mgr, "ed_plotter", None):
            return None
        try:
            self._sync_ed_plotter_state_from_adapter()
            snap = self.game_mgr.ed_plotter.get_snapshot()
            if isinstance(snap, dict):
                return {"success": True, **snap}
        except Exception:
            pass
        return None

    def _build_companion_active_game(self) -> dict:
        mode = self._get_companion_mode()
        gid = ""
        title = "Soleneth Chat"
        is_running = False
        is_ed = False
        ui_caps: Dict[str, Any] = {}

        if mode in ("chat", "project"):
            eng = getattr(self, "_engine", None) or getattr(self, "engine", None)
            ws_ctx = str(getattr(eng, "active_workspace_context_id", "") or "").strip() if eng is not None else ""
            pid = ""
            if mode == "project" and getattr(self, "project_service", None) is not None:
                pdata = getattr(self.project_service, "data", {}) or {}
                pid = ws_ctx if (ws_ctx and ws_ctx != "default") else str(pdata.get("active_project") or "")
                proj = (pdata.get("projects") or {}).get(pid, {}) if pid else {}
                title = str((proj or {}).get("name") or pid or "Project")
            else:
                title = "Soleneth Chat"
            tabs = self._get_companion_tabs_for_game("")
            return {
                "mode": mode,
                "game_id": pid,
                "title": title,
                "is_running": False,
                "is_elite_dangerous": False,
                "ui_capabilities": {},
                "tabs": [t["id"] for t in tabs if isinstance(t, dict) and t.get("id")],
            }

        if mode == "ttrpg":
            ttrpg = getattr(self, "ttrpg_service", None)
            cid = ""
            if ttrpg is not None:
                manifest = getattr(ttrpg, "manifest", None) or {}
                cid = str(getattr(ttrpg, "active_campaign_id", None) or manifest.get("active_campaign") or "")
                meta = (manifest.get("campaigns") or {}).get(cid, {}) if cid else {}
                title = str((meta or {}).get("title") or "TTRPG Campaign")
            else:
                title = "TTRPG Campaign"
            tabs = self._get_companion_tabs_for_game("")
            return {
                "mode": "ttrpg",
                "game_id": cid,
                "title": title,
                "is_running": True,
                "is_elite_dangerous": False,
                "ui_capabilities": {},
                "tabs": [t["id"] for t in tabs if isinstance(t, dict) and t.get("id")],
            }

        if getattr(self, "game_mgr", None) is not None:
            data = getattr(self.game_mgr, "data", {}) or {}
            gid = str(data.get("active_profile") or "").strip()
            prof = self.game_mgr.get_profile(gid) if gid else None
            if isinstance(prof, dict):
                title = str(prof.get("display_name") or gid or "Active Game").strip()
            else:
                title = gid or "No Active Game"
            try:
                is_running = bool(getattr(self.game_mgr, "game_mode_enabled", False))
                if not is_running and gid and hasattr(self.game_mgr, "is_game_running"):
                    is_running = bool(self.game_mgr.is_game_running(gid))
            except Exception:
                pass
            if gid:
                try:
                    from core.game_extensions import load_bundled_submodule
                    plotter_mod = load_bundled_submodule("elite_dangerous", "plotter")
                    is_ed = bool(plotter_mod and plotter_mod.is_elite_dangerous_game(gid, prof))
                except Exception:
                    is_ed = False
                try:
                    from core.game_modules import get_game_ui_capabilities
                    raw_caps = get_game_ui_capabilities(gid, profile=prof) or {}
                    ui_caps = {
                        k: v for k, v in raw_caps.items()
                        if k not in ("custom_panel_html", "_source_path")
                    }
                except Exception:
                    ui_caps = {}

        tabs = self._get_companion_tabs_for_game(gid)
        return {
            "mode": "game",
            "game_id": gid,
            "title": title,
            "is_running": is_running,
            "is_elite_dangerous": is_ed,
            "ui_capabilities": ui_caps,
            "tabs": [t["id"] for t in tabs if isinstance(t, dict) and t.get("id")],
        }

    def _extract_companion_inventory(self, adapter_state: Optional[dict] = None) -> dict:
        st = adapter_state
        if st is None and getattr(self, "game_mgr", None) is not None:
            adapter = getattr(self.game_mgr, "active_telemetry_adapter", None)
            if adapter is not None and hasattr(adapter, "get_state"):
                try:
                    st = adapter.get_state()
                except Exception:
                    st = None

        if isinstance(st, dict) and (
            st.get("cargo_items") is not None
            or st.get("cargo_count") is not None
            or st.get("cargo_capacity") is not None
        ):
            raw_items = st.get("cargo_items") or []
            items: List[Dict[str, Any]] = []
            for it in raw_items:
                if not isinstance(it, dict):
                    continue
                name = str(it.get("name") or it.get("Name_Localised") or it.get("Name") or "").strip()
                if not name:
                    continue
                try:
                    cnt = max(0, int(it.get("count") or it.get("Count") or 0))
                except (TypeError, ValueError):
                    cnt = 0
                items.append({
                    "name": name,
                    "count": cnt,
                    "stolen": bool(it.get("stolen", False)),
                })
            try:
                cap = max(0, int(st.get("cargo_capacity") or 0))
            except (TypeError, ValueError):
                cap = 0
            try:
                cnt_total = max(0, int(st.get("cargo_count") or sum(x["count"] for x in items)))
            except (TypeError, ValueError):
                cnt_total = sum(x["count"] for x in items)
            return {
                "source": "game_cargo",
                "capacity": cap,
                "count": cnt_total,
                "items": items,
            }

        # Fallback: active TTRPG campaign character inventory
        ttrpg = getattr(self, "ttrpg_service", None)
        if ttrpg is not None and getattr(ttrpg, "active_campaign_id", None):
            state = getattr(ttrpg, "active_state", None) or {}
            chars = state.get("characters") or {}
            if isinstance(chars, dict) and chars:
                focused_id = state.get("focused_speaker_id") or state.get("party_caller_id")
                char_obj = chars.get(focused_id) if focused_id in chars else next(iter(chars.values()))
                if isinstance(char_obj, dict):
                    raw_inv = char_obj.get("inventory") or []
                    t_items: List[Dict[str, Any]] = []
                    for entry in raw_inv:
                        if isinstance(entry, dict):
                            nm = str(entry.get("name") or "").strip()
                            if not nm:
                                continue
                            try:
                                qty = max(1, int(entry.get("qty") or entry.get("count") or 1))
                            except (TypeError, ValueError):
                                qty = 1
                            t_items.append({"name": nm, "count": qty})
                        elif isinstance(entry, str) and entry.strip():
                            t_items.append({"name": entry.strip(), "count": 1})
                    return {
                        "source": "ttrpg",
                        "character_name": str(char_obj.get("name") or "Character"),
                        "capacity": 0,
                        "count": sum(x["count"] for x in t_items),
                        "items": t_items,
                    }

        return {"source": "none", "capacity": 0, "count": 0, "items": []}

    def _extract_companion_projects(
        self,
        game_id: Optional[str] = None,
        adapter_state: Optional[dict] = None,
    ) -> List[Dict[str, Any]]:
        if not getattr(self, "game_mgr", None):
            return []

        gid = str(game_id or self.game_mgr.data.get("active_profile") or "").strip()
        prof = self.game_mgr.get_profile(gid) if gid else None

        st = adapter_state
        if st is None:
            adapter = getattr(self.game_mgr, "active_telemetry_adapter", None)
            if adapter is not None and hasattr(adapter, "get_state"):
                try:
                    st = adapter.get_state()
                except Exception:
                    st = None

        merged: Dict[str, Dict[str, Any]] = {}
        if isinstance(prof, dict) and isinstance(prof.get("tracked_projects"), dict):
            for pid, pdata in prof["tracked_projects"].items():
                if isinstance(pdata, dict):
                    merged[str(pid)] = dict(pdata)

        if isinstance(st, dict) and isinstance(st.get("active_projects"), dict):
            for pid, pdata in st["active_projects"].items():
                if isinstance(pdata, dict):
                    merged[str(pid)] = dict(pdata)

        known_pois = prof.get("known_pois") if isinstance(prof, dict) and isinstance(prof.get("known_pois"), dict) else {}

        projects_out: List[Dict[str, Any]] = []
        for idx, (pid, pdata) in enumerate(
            sorted(merged.items(), key=lambda kv: -float((kv[1] or {}).get("updated_at") or 0.0)),
            1,
        ):
            eid = str(pdata.get("entity_id") or "").strip()
            site_num = idx
            aliases: List[str] = []
            for pv in known_pois.values():
                if not isinstance(pv, dict):
                    continue
                if eid and str(pv.get("entity_id") or "").strip() == eid:
                    if pv.get("site_number"):
                        site_num = int(pv["site_number"])
                    aliases = [str(a) for a in (pv.get("aliases") or []) if str(a).strip()]
                    break

            resources_out: List[Dict[str, Any]] = []
            total_req = 0
            total_deliv = 0
            for r in (pdata.get("resources") or []):
                if not isinstance(r, dict):
                    continue
                rname = str(r.get("name") or "").strip()
                if not rname:
                    continue
                req = max(0, int(r.get("required") or 0))
                deliv = max(0, int(r.get("delivered", r.get("provided", 0)) or 0))
                rem = max(0, int(r.get("remaining") if r.get("remaining") is not None else (req - deliv)))
                total_req += req
                total_deliv += min(req, deliv) if req > 0 else deliv
                resources_out.append({
                    "name": rname,
                    "required": req,
                    "delivered": deliv,
                    "remaining": rem,
                })

            rem_total = int(pdata.get("remaining_total") if pdata.get("remaining_total") is not None else sum(x["remaining"] for x in resources_out))
            pct = pdata.get("progress_pct")
            if pct is None:
                pct = round((total_deliv / float(total_req)) * 100.0, 1) if total_req > 0 else 0.0

            projects_out.append({
                "id": pid,
                "label": str(pdata.get("label") or "Construction Site"),
                "site_number": site_num,
                "aliases": aliases,
                "name": str(pdata.get("name") or pid),
                "system": str(pdata.get("system") or ""),
                "progress_pct": float(pct),
                "complete": bool(pdata.get("complete", False)),
                "total_required": total_req,
                "total_delivered": total_deliv,
                "remaining_total": rem_total,
                "resources": resources_out,
            })

        return projects_out

    def _extract_companion_macros(self, game_id: str) -> List[Dict[str, str]]:
        if not game_id or not getattr(self, "game_mgr", None):
            return []
        try:
            res = self.get_game_macros(game_id)
            macros_dict = res.get("macros") if isinstance(res, dict) else {}
            if not isinstance(macros_dict, dict):
                return []
            out: List[Dict[str, str]] = []
            for mkey, mval in list(macros_dict.items())[:24]:
                if isinstance(mval, dict):
                    out.append({
                        "id": str(mkey),
                        "name": str(mkey).replace("_", " ").title(),
                        "description": str(mval.get("description") or mkey),
                    })
            return out
        except Exception:
            return []

    def _get_companion_ui_prefs(self) -> dict:
        default_hud_colors = {
            "standby": "#8e9bb0",
            "listening": "#00d2ff",
            "thinking": "#bd00ff",
            "executing": "#ff9f1c",
            "speaking": "#06d6a0",
        }
        with self._config_lock:
            cd_cfg = dict(self._config.get("companion_deck") or {})
            hud_cfg = dict(self._config.get("hud") or {})
            ui_cfg = dict(self._config.get("ui") or {})
            voice_pace = normalize_voice_pace(
                self._config.get("voice_pace", (self._config.get("api") or {}).get("voice_pace", "natural")),
                "natural",
            )
        raw_hand = str(cd_cfg.get("mic_handedness") or "right").strip().lower()
        handedness = raw_hand if raw_hand in ("right", "left") else "right"
        custom_colors = hud_cfg.get("colors") if isinstance(hud_cfg.get("colors"), dict) else {}
        merged_colors = dict(default_hud_colors)
        for k, v in custom_colors.items():
            if k in merged_colors and isinstance(v, str) and v.strip():
                merged_colors[k] = v.strip()
        theme_payload = getattr(self, "_last_theme_payload", None)
        if not isinstance(theme_payload, dict):
            from core.theme_config import resolve_active_theme_payload

            win_is_dark = True
            try:
                win_is_dark = bool(self.get_windows_theme().get("is_dark", True))
            except Exception:
                pass
            theme_payload = resolve_active_theme_payload(ui_cfg, windows_is_dark=win_is_dark)
        return {
            "mic_handedness": handedness,
            "hud_colors": merged_colors,
            "playback_speed": 1.0,
            "voice_pace": voice_pace,
            "theme_payload": theme_payload,
        }

    def _build_companion_snapshot(self) -> dict:
        """Builds a sanitized full state snapshot for the LAN Companion Deck."""
        active_game = self._build_companion_active_game()
        gid = active_game.get("game_id") or ""
        companion_tabs = self._get_companion_tabs_for_game(gid)

        srv = getattr(self, "_companion_server", None)
        preview_gid = str(getattr(srv, "_preview_module_id", "") or "").strip() if srv is not None else ""
        is_live_pc_game = (active_game.get("mode") == "game") and bool(active_game.get("is_running"))
        if preview_gid and not is_live_pc_game:
            gid = preview_gid
            companion_tabs = self._get_preview_companion_tabs(preview_gid)
            pname = self._resolve_preview_game_display_name(preview_gid)
            active_game = {
                **active_game,
                "mode": "game_preview",
                "game_id": preview_gid,
                "title": f"Preview: {pname}",
                "is_running": False,
                "preview_mode": True,
                "tabs": [t["id"] for t in companion_tabs if isinstance(t, dict) and t.get("id")],
            }

        adapter_state = None
        if getattr(self, "game_mgr", None) is not None:
            adapter = getattr(self.game_mgr, "active_telemetry_adapter", None)
            if adapter is not None and hasattr(adapter, "get_state"):
                try:
                    adapter_state = adapter.get_state()
                except Exception:
                    adapter_state = None

        transcript_list = list(getattr(self, "_companion_recent_transcript", []))[-15:]
        tab_data = self._build_companion_tab_data(companion_tabs, gid, adapter_state=adapter_state, mode=str(active_game.get("mode") or ""))
        san = self._sanitize_companion_telemetry(adapter_state) if active_game.get("mode") in ("game", "game_preview") else {"telemetry": {}, "flags": {}, "status": "standby"}
        self._attach_companion_ed_system_intel(san, active_game, gid, adapter_state)
        if active_game.get("mode") in ("game", "game_preview"):
            self._attach_companion_extension_telemetry(san, gid)

        try:
            media_state = self.get_hud_media_state(broadcast_if_changed=False)
        except Exception:
            media_state = {"active": False}

        from core.companion_server import COMPANION_UI_VERSION
        return {
            "ui_version": COMPANION_UI_VERSION,
            "engine_status": dict(getattr(self, "_companion_last_status", {"state": "standby", "message": ""})),
            "active_game": active_game,
            "context": self._build_companion_context(),
            "recent_transcript": transcript_list,
            "companion_tabs": companion_tabs,
            "companion_panel": self._get_companion_panel_meta(gid, mode=str(active_game.get("mode") or "")),
            "tab_data": tab_data,
            "media_state": media_state,
            "game_telemetry": san["telemetry"],
            "game_flags": san["flags"],
            "game_status": san["status"],
            "ui_prefs": self._get_companion_ui_prefs(),
            "timestamp": time.time(),
        }

    def _get_module_manager(self):
        mgr = getattr(self, "_module_manager", None)
        if mgr is not None:
            return mgr
        from core.module_manager import ModuleManager

        def _on_mods_updated(payload: dict):
            self._on_engine_event("modules_updated", payload)
            srv = getattr(self, "_companion_server", None)
            if srv is not None and srv.is_running:
                srv.broadcast("modules_updated", payload)

        def _get_cfg():
            cfg_mgr = getattr(self, "config_mgr", None)
            if cfg_mgr is not None:
                cfg = getattr(cfg_mgr, "config", None)
                if isinstance(cfg, dict):
                    return cfg
            cfg = getattr(self, "_config", None)
            return cfg if isinstance(cfg, dict) else {}

        def _set_auto_update_pref(key: str, enabled: bool):
            lock = getattr(self, "_config_lock", None)

            def _apply():
                cfg = _get_cfg()
                if not isinstance(cfg, dict):
                    return
                mods_cfg = cfg.setdefault("modules", {})
                if not isinstance(mods_cfg, dict):
                    mods_cfg = {}
                    cfg["modules"] = mods_cfg
                au_map = mods_cfg.setdefault("auto_update", {})
                if not isinstance(au_map, dict):
                    au_map = {}
                    mods_cfg["auto_update"] = au_map
                au_map[key] = bool(enabled)
                cfg_path = getattr(self, "_config_path", None)
                if cfg_path:
                    save_config_atomic(cfg, cfg_path)

            if lock is not None:
                with lock:
                    _apply()
            else:
                _apply()

        mgr = ModuleManager(
            config_getter=_get_cfg,
            on_modules_updated=_on_mods_updated,
            auto_update_setter=_set_auto_update_pref,
        )
        self._module_manager = mgr
        return mgr

    def list_local_modules(self) -> dict:
        try:
            mods = self._get_module_manager().list_local_modules()
            return {"ok": True, "modules": mods}
        except Exception as exc:
            return {"ok": False, "error": str(exc), "modules": []}

    def list_repo_modules(self, force_refresh: bool = False) -> dict:
        try:
            return self._get_module_manager().list_repo_modules(force_refresh=bool(force_refresh))
        except Exception as exc:
            return {"ok": False, "error": str(exc), "modules": [], "offline": True}

    def match_repo_module(self, name: str = "", exe_name: str = "") -> Optional[dict]:
        try:
            return self._get_module_manager().match_repo_module(name=name, exe_name=exe_name)
        except Exception as exc:
            logger.debug(f"[MODULES] match_repo_module error: {exc}")
            return None

    def ensure_game_profile_for_module(self, module_id: str, activate: bool = True) -> dict:
        if not getattr(self, "game_mgr", None):
            return {"ok": False, "error": "GameManager unavailable."}
        clean_id = str(module_id or "").strip().lower()
        if not clean_id:
            return {"ok": False, "error": "Missing module_id."}
        profiles = (self.game_mgr.data or {}).get("profiles") or {}
        matched_gid = ""
        for gid, prof in profiles.items():
            if not isinstance(prof, dict):
                continue
            pmod = str(prof.get("module_id") or "").strip().lower()
            if gid.lower() == clean_id or pmod == clean_id or gid.lower().startswith(clean_id + "_"):
                matched_gid = gid
                break
        if not matched_gid:
            mod = self._get_module_manager().get_local_module(clean_id) or {}
            disp = str(mod.get("name") or clean_id.replace("_", " ").title()).strip()
            procs = mod.get("process_names") or []
            proc = str(procs[0]).strip() if procs else ""
            try:
                created = self.game_mgr.add_game(display_name=disp, process_name=proc)
                if isinstance(created, dict):
                    matched_gid = str(created.get("game_id") or created.get("id") or "").strip()
                elif isinstance(created, str):
                    matched_gid = created.strip()
            except Exception as exc:
                return {"ok": False, "error": str(exc)}
        if matched_gid and activate and hasattr(self.game_mgr, "set_active_profile"):
            try:
                self.game_mgr.set_active_profile(matched_gid)
            except Exception:
                pass
        return {"ok": bool(matched_gid), "game_id": matched_gid}

    def preview_repo_module(
        self,
        module_id: str,
        download_url: Optional[str] = None,
        panel_url: Optional[str] = None,
        companion_panel_url: Optional[str] = None,
        hud_url: Optional[str] = None,
    ) -> dict:
        try:
            return self._get_module_manager().preview_repo_module(
                module_id,
                download_url=download_url,
                panel_url=panel_url,
                companion_panel_url=companion_panel_url,
                hud_url=hud_url,
            )
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def install_repo_module(
        self,
        module_id: str,
        download_url: Optional[str] = None,
        ensure_profile: Any = False,
        panel_url: Optional[str] = None,
        companion_panel_url: Optional[str] = None,
        hud_url: Optional[str] = None,
    ) -> dict:
        try:
            if isinstance(ensure_profile, str) and not panel_url:
                panel_url = ensure_profile
                ensure_profile = False
            res = self._get_module_manager().install_repo_module(
                module_id,
                download_url=download_url,
                panel_url=panel_url,
                companion_panel_url=companion_panel_url,
                hud_url=hud_url,
            )
            if isinstance(res, dict) and res.get("ok") and bool(ensure_profile):
                installed_game_id = (res.get("module") or {}).get("id") or module_id
                ens = self.ensure_game_profile_for_module(installed_game_id, activate=True)
                if ens.get("game_id"):
                    res["game_id"] = ens["game_id"]
            return res
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def uninstall_user_module(self, module_id: str) -> dict:
        try:
            return self._get_module_manager().uninstall_user_module(module_id)
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def set_module_auto_update(self, package_id: str, enabled: bool) -> dict:
        try:
            return self._get_module_manager().set_module_auto_update(package_id, enabled)
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def update_all_repo_modules(self, force_refresh: bool = False) -> dict:
        try:
            return self._get_module_manager().update_all_installed_modules(
                force_refresh=bool(force_refresh),
                only_auto_update=False,
            )
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def run_auto_update_modules(self, force_refresh: bool = False) -> dict:
        try:
            return self._get_module_manager().update_all_installed_modules(
                force_refresh=bool(force_refresh),
                only_auto_update=True,
            )
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def get_local_module_download_payload(self, module_id: str) -> dict:
        try:
            fpath = self._get_module_manager().get_local_module_file_path(module_id)
            if not fpath:
                return {"ok": False, "error": f"Module '{module_id}' not found."}
            with open(fpath, "r", encoding="utf-8") as f:
                content = f.read()
            return {"ok": True, "filename": f"{module_id}.solenethmodule.json", "content": content}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def get_game_custom_panel(self, game_id: str) -> dict:
        """Returns {"has_panel", "panel_label", "html"} for `game_id` (<= 1 MB)."""
        try:
            from core.game_modules import get_game_custom_panel
            prof = self.game_mgr.get_profile(game_id) if getattr(self, "game_mgr", None) else None
            info = get_game_custom_panel(game_id, profile=prof)
            return {
                "has_panel": bool(info.get("has_panel")),
                "panel_label": str(info.get("panel_label") or "Dashboard"),
                "html": info.get("html"),
            }
        except Exception as exc:
            logger.debug(f"[PANEL] get_game_custom_panel error for '{game_id}': {exc}")
            return {"has_panel": False, "panel_label": "Dashboard", "html": None}

    def _focus_active_game_window(self, game_id: str) -> bool:
        """Attempts to bring the active game's window to the foreground before sending DirectInput binds."""
        if not getattr(self, "game_mgr", None):
            return False
        prof = self.game_mgr.get_profile(game_id) or {}
        raw_candidates: List[str] = []
        for raw_c in [
            prof.get("process_name"),
            prof.get("executable"),
            *(prof.get("executables") or []),
        ]:
            s = str(raw_c or "").strip()
            if s and s not in raw_candidates:
                raw_candidates.append(s)
        try:
            from core.game_modules import get_module_for_game
            mod = get_module_for_game(game_id, profile=prof) or {}
            for raw_c in (mod.get("executables") or []):
                s = str(raw_c or "").strip()
                if s and s not in raw_candidates:
                    raw_candidates.append(s)
        except Exception:
            pass
        from core.game_nav import _is_launcher_exe
        runtime_exes = [c for c in raw_candidates if c.lower().endswith(".exe") and not _is_launcher_exe(c)]
        launcher_exes = [c for c in raw_candidates if c.lower().endswith(".exe") and _is_launcher_exe(c)]
        other_cands = [c for c in raw_candidates if not c.lower().endswith(".exe")]
        candidates = [*runtime_exes, *other_cands, *launcher_exes]
        disp = str(prof.get("display_name") or "").strip()
        if disp and disp not in candidates:
            candidates.append(disp)

        if not candidates:
            return False
        try:
            import tools.os_controls as os_controls
            for cand in candidates:
                res = os_controls.focus_window(cand, auto_launch=False)
                if isinstance(res, dict) and res.get("status") in ("success", "warning"):
                    time.sleep(0.15)
                    return True
        except Exception as exc:
            logger.debug(f"[PANEL] Window focus attempt failed for '{game_id}': {exc}")
        return False

    @staticmethod
    def _should_target_next_hop_instead_of_plot(hop_res: Any, telemetry_state: Optional[Dict[str, Any]] = None) -> bool:
        """
        Determines whether `ed_plotter_plot_next_hop` should click 'Set Target' directly
        (single-jump hops, bypassing Elite's A* route solver & 3D camera pan) instead of
        'Plot Route' (multi-jump legs, macro spines, carriers, or out-of-range off-route recovery).
        """
        from core.game_nav import should_target_next_hop_instead_of_plot
        return should_target_next_hop_instead_of_plot(hop_res, telemetry_state)

    def ed_plotter_plot_next_hop(self, route_type: str = "", async_run: bool = True) -> dict:
        """
        Reads the next uncompleted hop from the active ED Plotter route, focuses Elite Dangerous,
        and opens the Galaxy Map to plot the jump (or target directly when single-hop) automatically.
        """
        if not getattr(self, "game_mgr", None) or not getattr(self.game_mgr, "ed_plotter", None):
            return {"ok": False, "success": False, "status": "error", "message": "Elite Plotter unavailable."}
        active_id = str(self.game_mgr.data.get("active_profile") or "").strip()
        if active_id and hasattr(self.game_mgr, "get_input_mode"):
            if self.game_mgr.get_input_mode(active_id) == "spotter_only":
                return {"ok": False, "success": False, "status": "blocked", "message": "Blocked by Spotter-Only input safety mode."}

        self._sync_ed_plotter_state_from_adapter()
        hop_res = self.game_mgr.ed_plotter.copy_next_hop(route_type or None)
        sys_name = str(hop_res.get("system") or "").strip() if isinstance(hop_res, dict) else ""
        if not sys_name:
            err_msg = (hop_res.get("error") if isinstance(hop_res, dict) else None) or "No active route loaded in Plotter."
            return {"ok": False, "success": False, "status": "no_route", "message": err_msg}

        tel_adapter = getattr(self.game_mgr, "active_telemetry_adapter", None) or getattr(self.game_mgr, "ed_watcher", None)
        tel_state = tel_adapter.get_state() if (tel_adapter is not None and hasattr(tel_adapter, "get_state")) else None
        use_target_mode = self._should_target_next_hop_instead_of_plot(hop_res, tel_state)
        action_mode = "target" if use_target_mode else "plot"

        prof = self.game_mgr.get_profile(active_id) if active_id else None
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

        eng = getattr(self, "_engine", None) or getattr(self, "engine", None)
        client = (
            getattr(eng, "genai_client", None)
            or getattr(eng, "client", None)
            or getattr(self.game_mgr, "vision_client", None)
        ) if eng else getattr(self.game_mgr, "vision_client", None)
        model_endpoint = "gemini-3.8-flash"
        if eng and hasattr(eng, "_get_tier2_game_model"):
            try:
                model_endpoint = eng._get_tier2_game_model() or model_endpoint
            except Exception:
                pass

        from core.game_nav import GameNavigator, resolve_preferred_game_process
        nav = GameNavigator(
            client=client,
            model_endpoint=model_endpoint,
            target_process=resolve_preferred_game_process(prof, mod, fallback="EliteDangerous64.exe"),
            map_controls=merged_map_controls or None,
            game_name=(prof or {}).get("display_name") or active_id or "Elite Dangerous",
            keybinds=(prof or {}).get("keybinds") or {},
            telemetry_adapter=tel_adapter,
        )

        def _do_plot():
            try:
                self._focus_active_game_window(active_id)
                if use_target_mode:
                    res = nav.search_and_route_destination(destination_name=sys_name, route_action="target")
                else:
                    res = nav.search_and_route_destination(destination_name=sys_name)
                logger.info(
                    "[PLOTTER] %s Next Jump '%s' -> %s",
                    "Target" if use_target_mode else "Plot",
                    sys_name,
                    res.get("status") if isinstance(res, dict) else res,
                )
                return res
            except Exception as exc:
                logger.warning(
                    "[PLOTTER] %s Next Jump '%s' failed: %s",
                    "Target" if use_target_mode else "Plot",
                    sys_name,
                    exc,
                )
                return {"status": "error", "message": str(exc)}

        if async_run:
            threading.Thread(target=_do_plot, daemon=True, name="PlotNextJump").start()
            return {
                "ok": True,
                "success": True,
                "status": "executed",
                "system": sys_name,
                "route_action": action_mode,
                "ack": f"Targeting next jump to {sys_name}." if use_target_mode else f"Plotting next jump to {sys_name}.",
                "message": f"Targeting next jump to {sys_name}..." if use_target_mode else f"Plotting next jump to {sys_name}...",
            }

        plot_res = _do_plot()
        ok_flag = isinstance(plot_res, dict) and plot_res.get("status") in ("success", "verified_done", "routed")
        return {
            "ok": ok_flag,
            "success": ok_flag,
            "status": (plot_res.get("status") if isinstance(plot_res, dict) else "error") or "executed",
            "system": sys_name,
            "route_action": action_mode,
            "ack": f"Targeted next jump to {sys_name}." if use_target_mode else f"Plotted next jump to {sys_name}.",
            "message": (plot_res.get("message") if isinstance(plot_res, dict) else None)
            or (f"Targeting next jump to {sys_name}." if use_target_mode else f"Plotting next jump to {sys_name}."),
        }

    def panel_trigger_bind(self, game_id: str, phrase: str) -> dict:
        """Whitelisted action for sandboxed panels: focuses game window and triggers a bound keybind/macro."""
        clean_phrase = str(phrase or "").strip()[:120]
        if not clean_phrase:
            return {"ok": False, "error": "Empty bind phrase."}
        if not getattr(self, "game_mgr", None):
            return {"ok": False, "error": "GameManager unavailable."}
        try:
            from core.display_power import should_suppress_desktop_wake

            if should_suppress_desktop_wake(require_companion_turn=True):
                logger.info("[DISPLAY_POWER] Skipped panel_trigger_bind('%s') while PC display is asleep.", clean_phrase)
                return {
                    "ok": False,
                    "focused": False,
                    "status": "display_asleep",
                    "error": "PC display is asleep — desktop keybind skipped to keep screen off.",
                }

            active_id = str(game_id or self.game_mgr.data.get("active_profile") or "").strip()
            if active_id and hasattr(self.game_mgr, "get_input_mode"):
                if self.game_mgr.get_input_mode(active_id) == "spotter_only":
                    return {"ok": False, "error": "Blocked by Spotter-Only input safety mode."}
            if clean_phrase.lower() in ("plot next jump", "plot next hop"):
                plot_res = self.ed_plotter_plot_next_hop()
                return {
                    "ok": bool(plot_res.get("ok")),
                    "focused": True,
                    "result": plot_res,
                    "error": None if plot_res.get("ok") else plot_res.get("message"),
                }
            tp_res = (
                self.game_mgr.is_third_party_bind_keep_focused(active_id, clean_phrase)
                if active_id and hasattr(self.game_mgr, "is_third_party_bind_keep_focused")
                else (False, True)
            )
            is_tp_bind, keep_game_focused = (
                (bool(tp_res[0]), bool(tp_res[1]))
                if isinstance(tp_res, (tuple, list)) and len(tp_res) == 2
                else (False, True)
            )
            focused = (
                False
                if (is_tp_bind and keep_game_focused)
                else (self._focus_active_game_window(active_id) if active_id else False)
            )
            eng = getattr(self, "_engine", None) or getattr(self, "engine", None)
            vis_client = getattr(eng, "genai_client", None) if eng else None
            res = self.game_mgr.trigger_action(clean_phrase, vision_client=vis_client)
            status = res.get("status") if isinstance(res, dict) else "unknown"
            logger.info(
                "[PANEL] Triggered bind '%s' for '%s' (focused=%s) -> status=%s",
                clean_phrase,
                active_id,
                focused,
                status,
            )
            if isinstance(res, dict) and status in (
                "condition_skipped", "failed", "denied", "unconfirmed",
                "incomplete", "cannot_complete", "aborted", "aborted_user_active",
            ):
                announce = str(res.get("callout") or res.get("ack") or res.get("message") or "").strip()
                if announce:
                    self.panel_speak_tts(announce)
            return {"ok": True, "focused": focused, "result": res}
        except Exception as exc:
            logger.warning("[PANEL] panel_trigger_bind failed for '%s': %s", clean_phrase, exc)
            return {"ok": False, "error": str(exc)}

    def panel_speak_tts(self, text: str) -> dict:
        """Whitelisted action for sandboxed panels: speaks short text via TTS (max 240 chars)."""
        clean_text = str(text or "").strip()[:240]
        if not clean_text:
            return {"ok": False, "error": "Empty speech text."}
        eng = getattr(self, "_engine", None) or getattr(self, "engine", None)
        if not eng or not hasattr(eng, "speak_tts"):
            return {"ok": False, "error": "TTS engine unavailable."}
        try:
            loop = getattr(eng, "_loop", None)
            if loop and loop.is_running():
                import asyncio
                asyncio.run_coroutine_threadsafe(eng.speak_tts(clean_text), loop)
                return {"ok": True}
            return {"ok": False, "error": "Engine event loop is not running."}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def panel_send_chat(self, text: str) -> dict:
        """Whitelisted action for sandboxed panels: sends a prompt to Soleneth chat (max 500 chars)."""
        clean_text = str(text or "").strip()[:500]
        if not clean_text:
            return {"ok": False, "error": "Empty chat text."}
        try:
            return self.send_chat_message(clean_text)
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def _collect_chatter_settings_snapshot(self, gid: str) -> dict:
        """Returns consolidated Chit-Chat, Ambient Radio, and Module Callout settings for `gid`."""
        if not getattr(self, "game_mgr", None) or not gid:
            return {"ok": False, "error": "GameManager or active profile unavailable."}
        cc = self.game_mgr.get_chitchat_settings(gid)
        ar = (
            self.game_mgr.get_ambient_radio_settings(gid)
            if hasattr(self.game_mgr, "get_ambient_radio_settings")
            else {}
        )
        ext = self._get_active_extension_for_game(gid)
        toggles = ext.get_callout_toggles() if (ext is not None and hasattr(ext, "get_callout_toggles")) else []
        if not isinstance(toggles, list):
            toggles = []
        mc = (
            self.game_mgr.get_module_callout_settings(gid, schema=toggles)
            if hasattr(self.game_mgr, "get_module_callout_settings")
            else {}
        )
        all_prof_toggles = (
            self.game_mgr.get_module_profile_toggles(gid)
            if hasattr(self.game_mgr, "get_module_profile_toggles")
            else []
        )
        voice_toggles = [
            t for t in (all_prof_toggles if isinstance(all_prof_toggles, list) else [])
            if isinstance(t, dict) and str(t.get("section") or "").strip().lower() == "voice"
        ]
        return {
            "ok": True,
            "game_id": gid,
            "chitchat": cc,
            "ambient_radio": ar,
            "module_callouts": {
                "toggles": toggles,
                "settings": mc,
            },
            "voice_toggles": voice_toggles,
        }

    def _broadcast_quick_controls_update(self, gid: str) -> None:
        srv = getattr(self, "_companion_server", None)
        if srv is not None and srv.is_running:
            try:
                from core.companion_server import resolve_companion_tab_data
                tabs = self._get_companion_tabs_for_game(gid)
                tab_updates = {
                    t["id"]: resolve_companion_tab_data(
                        "quick_controls",
                        game_mgr=self.game_mgr,
                        gui_bridge=self,
                        game_id=gid,
                    )
                    for t in tabs
                    if isinstance(t, dict) and t.get("source") == "quick_controls"
                }
                if tab_updates:
                    srv.broadcast("game_telemetry_update", {"game_id": gid, "tab_data": tab_updates})
            except Exception:
                pass

    def panel_companion_action(self, action: str, payload: Optional[dict] = None) -> dict:
        """Unified allowlisted action bridge for sandboxed Desktop panels (`soleneth:action`)."""
        act = str(action or "").strip()
        pl = payload if isinstance(payload, dict) else {}
        if act == "speak":
            res = self.panel_speak_tts(str(pl.get("text") or ""))
            ok = bool(res.get("ok"))
            return {"ok": ok, "status": "executed" if ok else "error", "message": res.get("error") or "Speaking.", **res}
        if act == "send_chat":
            res = self.panel_send_chat(str(pl.get("text") or ""))
            ok = bool(res.get("ok", res.get("success", True))) if isinstance(res, dict) else True
            msg = (res.get("error") if isinstance(res, dict) else "") or "Sent."
            return {"ok": ok, "status": "executed" if ok else "error", "message": msg, **(res if isinstance(res, dict) else {})}
        if act == "list_game_bookmarks":
            res = self.get_game_bookmarks(str(pl.get("game_id") or ""))
            return {"action": act, **res}
        if act == "save_game_bookmark":
            res = self.save_game_bookmark(
                game_id=str(pl.get("game_id") or ""),
                preferred_name=str(pl.get("preferred_name") or ""),
                category=str(pl.get("category") or ""),
                slot=pl.get("slot", 1),
                in_game_name=str(pl.get("in_game_name") or ""),
                notes=str(pl.get("notes") or ""),
                bookmark_id=str(pl.get("bookmark_id") or ""),
            )
            return {"action": act, **res}
        if act == "delete_game_bookmark":
            res = self.delete_game_bookmark(
                game_id=str(pl.get("game_id") or ""),
                bookmark_id=str(pl.get("bookmark_id") or ""),
            )
            return {"action": act, **res}
        if act == "plot_game_bookmark":
            res = self.plot_game_bookmark(
                game_id=str(pl.get("game_id") or ""),
                bookmark_id=str(pl.get("bookmark_id") or ""),
                category=str(pl.get("category") or ""),
                slot=pl.get("slot", 0),
                async_run=bool(pl.get("async_run", True)),
            )
            return {"action": act, **res}
        if act == "extension_action":
            ext_action = str(pl.get("ext_action") or pl.get("action") or "").strip()
            ext_data = pl.get("data") if isinstance(pl.get("data"), dict) else {}
            gid = str(pl.get("game_id") or "")
            res = self.dispatch_game_extension_action(gid, ext_action, ext_data)
            if isinstance(res, dict):
                ok = bool(res.get("success", res.get("ok", False)))
                return {
                    "ok": ok,
                    "status": "executed" if ok else "error",
                    "message": res.get("message") or res.get("error") or ("OK" if ok else "Action failed."),
                    **res,
                }
            return {"ok": False, "status": "error", "message": "Extension action failed."}
        if act in ("trigger_bind", "toggle_chitchat", "get_chatter_settings", "update_chatter_settings", "set_active_plotter_route", "copy_next_system", "skip_plotter_hop", "clear_plotter_route", "refresh_snapshot", "set_ship_autodock"):
            res = self._handle_companion_action(act, pl)
            if isinstance(res, dict):
                ok = bool(res.get("ok"))
                res.setdefault("status", "executed" if ok else "error")
                res.setdefault("message", res.get("error") or ("OK" if ok else "Action failed."))
                return res
            return {"ok": True, "status": "executed", "message": "OK"}
        return {"ok": False, "status": "rejected", "message": f"Action '{act}' is not allowed."}

    def _build_companion_context(self) -> dict:
        eng = getattr(self, "_engine", None) or getattr(self, "engine", None)
        ws_type = str(getattr(eng, "active_workspace_type", "general") or "general").lower()
        ws_ctx_id = str(getattr(eng, "active_workspace_context_id", "default") or "default")
        active_game = self._build_companion_active_game() if hasattr(self, "_build_companion_active_game") else {}
        live_running = (active_game.get("mode") == "game") and bool(active_game.get("is_running"))
        live_gid = str(active_game.get("game_id") or "") if live_running else ""
        live_gname = str(active_game.get("title") or active_game.get("game_name") or live_gid) if live_running else ""
        ctx: Dict[str, Any] = {
            "mode": "chat",
            "context_id": ws_ctx_id,
            "title": "General Chat",
            "live_game_running": live_running,
            "live_game_id": live_gid,
            "live_game_name": live_gname,
            "ttrpg_party": [],
            "ttrpg_dice_actions": ["1d20", "1d12", "1d10", "1d8", "1d6", "1d4"],
            "project_files": [],
        }
        if live_running:
            ctx["mode"] = "game_live"
            ctx["context_id"] = live_gid
            ctx["title"] = live_gname or "Active Game"
            return ctx
        srv = getattr(self, "_companion_server", None)
        preview_gid = str(getattr(srv, "_preview_module_id", "") or "").strip() if srv is not None else ""
        if preview_gid:
            pname = self._resolve_preview_game_display_name(preview_gid)
            ctx["mode"] = "game_preview"
            ctx["context_id"] = preview_gid
            ctx["title"] = f"Preview: {pname}"
            ctx["preview_mode"] = True
            ctx["preview_module_id"] = preview_gid
            ctx["preview_module_name"] = pname
            return ctx
        if ws_type == "campaign" and getattr(self, "ttrpg_service", None) is not None:
            cid = ws_ctx_id if ws_ctx_id != "default" else (self.ttrpg_service.manifest.get("active_campaign") or "")
            meta = (self.ttrpg_service.manifest.get("campaigns") or {}).get(cid, {}) if cid else {}
            ctx["mode"] = "ttrpg"
            ctx["context_id"] = cid
            ctx["title"] = str(meta.get("title") or cid or "TTRPG Campaign")
            st = getattr(self.ttrpg_service, "active_state", None) or {}
            chars = st.get("characters") if isinstance(st.get("characters"), dict) else {}
            party = []
            for ch in chars.values():
                if not isinstance(ch, dict):
                    continue
                vitals = ch.get("vitals") if isinstance(ch.get("vitals"), dict) else {}
                health_v = vitals.get("health") if isinstance(vitals.get("health"), dict) else {}
                guard_v = vitals.get("guard") if isinstance(vitals.get("guard"), dict) else {}
                raw_cur = (
                    health_v.get("current")
                    if health_v.get("current") is not None
                    else (
                        ch.get("current_health")
                        if ch.get("current_health") is not None
                        else (ch.get("hp_current") if ch.get("hp_current") is not None else ch.get("hp", 0))
                    )
                )
                raw_max = (
                    health_v.get("max")
                    if health_v.get("max") is not None
                    else (
                        ch.get("max_health")
                        if ch.get("max_health") is not None
                        else (ch.get("hp_max") if ch.get("hp_max") is not None else ch.get("max_hp", raw_cur))
                    )
                )
                hp_cur = int(raw_cur or 0)
                hp_max = int(raw_max or hp_cur or 0)
                ac_val = (
                    ch.get("armor_class")
                    if ch.get("armor_class") is not None
                    else (guard_v.get("current") if guard_v.get("current") is not None else ch.get("ac", ch.get("guard", 10)))
                )
                party.append({"name": str(ch.get("name") or "Hero"), "hp_current": hp_cur, "hp_max": max(1, hp_max) if hp_max > 0 else max(1, hp_cur), "ac": int(ac_val or 10)})
            ctx["ttrpg_party"] = party
            return ctx
        if ws_type == "project" and getattr(self, "project_service", None) is not None:
            pid = ws_ctx_id if ws_ctx_id != "default" else (self.project_service.data.get("active_project") or "")
            p_meta = (self.project_service.data.get("projects") or {}).get(pid, {}) if pid else {}
            ctx["mode"] = "project"
            ctx["context_id"] = pid
            ctx["title"] = str(p_meta.get("name") or pid or "Project")
            p_files = []
            try:
                p_files = [
                    str(f.get("filename") or "")
                    for f in (self.project_service.list_files(pid) or [])
                    if isinstance(f, dict) and f.get("filename")
                ]
            except Exception:
                files_map = p_meta.get("files") if isinstance(p_meta.get("files"), dict) else {}
                p_files = sorted(files_map.keys())
            ctx["project_files"] = p_files[:40]
            return ctx
        return ctx

    def _handle_companion_mode_switch(self, action: str, payload: dict) -> dict:
        from core.display_power import mark_companion_activity
        mark_companion_activity(35.0)
        eng = getattr(self, "_engine", None) or getattr(self, "engine", None)
        if action == "list_campaigns":
            if getattr(self, "ttrpg_service", None) is None:
                return {"ok": True, "campaigns": [], "active_campaign": ""}
            campaigns_map = self.ttrpg_service.manifest.get("campaigns") or {}
            active_cid = self.ttrpg_service.manifest.get("active_campaign") or ""
            items = [{"id": cid, "title": str(meta.get("title") or cid), "system_preset": str(meta.get("system_preset") or "dnd_5e"), "party_count": int(meta.get("party_count") or 0)} for cid, meta in campaigns_map.items() if isinstance(meta, dict)]
            return {"ok": True, "campaigns": items, "active_campaign": active_cid}
        if action == "list_projects":
            if getattr(self, "project_service", None) is None:
                return {"ok": True, "projects": [], "active_project": ""}
            projs_map = self.project_service.data.get("projects") or {}
            active_pid = self.project_service.data.get("active_project") or ""
            items = []
            for pid, meta in projs_map.items():
                if not isinstance(meta, dict):
                    continue
                try:
                    fcount = len(self.project_service.list_files(pid) or [])
                except Exception:
                    fcount = len(meta.get("files") or {})
                items.append({"id": pid, "name": str(meta.get("name") or pid), "file_count": fcount})
            return {"ok": True, "projects": items, "active_project": active_pid}
        if action == "get_project_details":
            if getattr(self, "project_service", None) is None:
                return {"ok": False, "error": "Project service unavailable."}
            pid = str(payload.get("project_id") or "").strip() or str(self.project_service.data.get("active_project") or "")
            proj = (self.project_service.data.get("projects") or {}).get(pid) if pid else None
            if not isinstance(proj, dict):
                return {"ok": False, "error": "Project not found."}
            try:
                files = list(self.project_service.list_files(pid) or [])
            except Exception:
                files = []
            return {
                "ok": True,
                "project": {
                    "id": pid,
                    "name": str(proj.get("name") or pid),
                    "description": str(proj.get("description") or ""),
                    "custom_instructions": str(proj.get("custom_instructions") or ""),
                    "files": files,
                },
            }
        if action == "update_project_instructions":
            if getattr(self, "project_service", None) is None:
                return {"ok": False, "error": "Project service unavailable."}
            pid = str(payload.get("project_id") or "").strip() or str(self.project_service.data.get("active_project") or "")
            instructions = str(payload.get("custom_instructions") or "")
            res = self.update_project(pid, custom_instructions=instructions)
            if res.get("status") != "success":
                return {"ok": False, "error": res.get("message") or "Failed to update instructions."}
            return {"ok": True, "project": res.get("project")}
        if action == "import_project_url":
            if getattr(self, "project_service", None) is None:
                return {"ok": False, "error": "Project service unavailable."}
            pid = str(payload.get("project_id") or "").strip() or str(self.project_service.data.get("active_project") or "")
            url = str(payload.get("url") or "").strip()
            if not pid or pid not in (self.project_service.data.get("projects") or {}):
                return {"ok": False, "error": "Project not found."}
            res = self.import_project_url(pid, url)
            files = list(self.project_service.list_files(pid) or [])
            return {
                "ok": res.get("status") == "success",
                "result": res,
                "files": files,
                "error": "" if res.get("status") == "success" else str(res.get("message") or "Failed to import URL."),
            }
        if action == "upload_project_file":
            if getattr(self, "project_service", None) is None:
                return {"ok": False, "error": "Project service unavailable."}
            pid = str(payload.get("project_id") or "").strip() or str(self.project_service.data.get("active_project") or "")
            fname = str(payload.get("filename") or "").strip()
            b64 = str(payload.get("content_base64") or "").strip()
            if not pid or pid not in (self.project_service.data.get("projects") or {}):
                return {"ok": False, "error": "Project not found."}
            res = self.upload_project_file(pid, fname, b64)
            files = list(self.project_service.list_files(pid) or [])
            return {
                "ok": res.get("status") == "success",
                "result": res,
                "files": files,
                "error": "" if res.get("status") == "success" else str(res.get("message") or "Failed to upload file."),
            }
        if action == "read_project_file":
            if getattr(self, "project_service", None) is None:
                return {"ok": False, "error": "Project service unavailable."}
            pid = str(payload.get("project_id") or "").strip() or str(self.project_service.data.get("active_project") or "")
            fname = str(payload.get("filename") or "").strip()
            res = self.read_project_file(pid, fname)
            if res.get("status") != "success":
                return {"ok": False, "error": str(res.get("message") or "File not found.")}
            return {"ok": True, "filename": fname, "content": res.get("content", "")}
        if action == "delete_project_file":
            if getattr(self, "project_service", None) is None:
                return {"ok": False, "error": "Project service unavailable."}
            pid = str(payload.get("project_id") or "").strip() or str(self.project_service.data.get("active_project") or "")
            fname = str(payload.get("filename") or "").strip()
            res = self.delete_project_file(pid, fname)
            files = list(self.project_service.list_files(pid) or []) if pid else []
            return {"ok": res.get("status") == "success", "files": files, "error": "" if res.get("status") == "success" else "Failed to delete file."}
        if action == "set_mode":
            req_mode = str(payload.get("mode") or "chat").strip().lower()
            if req_mode in ("chat", "games", "documents", "game_preview"):
                if eng is not None:
                    if hasattr(eng, "set_active_workspace"):
                        try:
                            eng.set_active_workspace("general", "default")
                        except Exception:
                            eng.active_workspace_type = "general"
                            eng.active_workspace_context_id = "default"
                            eng._reset_context_flag = True
                    else:
                        eng.active_workspace_type = "general"
                        eng.active_workspace_context_id = "default"
                        eng._reset_context_flag = True
                    if hasattr(eng, "set_ttrpg_session_active"):
                        try:
                            eng.set_ttrpg_session_active(False)
                        except Exception:
                            pass
                self._on_engine_event("context_updated", self._build_companion_context())
                try:
                    self._broadcast_companion_tabs_updated()
                except Exception:
                    pass
                return {"ok": True, "mode": req_mode}
            return {"ok": True, "mode": req_mode}
        if action == "select_campaign":
            cid = str(payload.get("campaign_id") or "").strip()
            if getattr(self, "ttrpg_service", None) is None or not cid:
                return {"ok": False, "error": "Campaign not found."}
            res = self.select_ttrpg_campaign(cid) if hasattr(self, "select_ttrpg_campaign") else {"status": "error"}
            if hasattr(self.ttrpg_service, "load_active_campaign_state"):
                cur_st = getattr(self.ttrpg_service, "active_state", None)
                if not isinstance(cur_st, dict) or cur_st.get("campaign_id") != cid:
                    try:
                        self.ttrpg_service.manifest["active_campaign"] = cid
                        self.ttrpg_service.load_active_campaign_state()
                    except Exception:
                        pass
            if eng is not None:
                try:
                    # Viewing/selecting a campaign from Companion loads campaign state without engaging
                    # TTRPG DM mode (matching desktop Role-Play tab gating until Start/Resume Adventure).
                    if hasattr(eng, "set_active_workspace"):
                        eng.set_active_workspace("campaign", cid)
                    else:
                        eng.active_workspace_type = "campaign"
                        eng.active_workspace_context_id = cid
                except Exception:
                    pass
            ctx = self._build_companion_context()
            self._on_engine_event("context_updated", ctx)
            return {"ok": res.get("status") != "error", "context": ctx}
        if action == "select_project":
            pid = str(payload.get("project_id") or "").strip()
            if getattr(self, "project_service", None) is None or not pid:
                return {"ok": False, "error": "Project not found."}
            if hasattr(self, "select_project"):
                self.select_project(pid)
            elif hasattr(self, "set_active_project"):
                self.set_active_project(pid)
            else:
                self.project_service.data["active_project"] = pid
                if hasattr(self.project_service, "save_manifest"):
                    self.project_service.save_manifest()
            if eng is not None:
                try:
                    if hasattr(eng, "set_active_workspace"):
                        eng.set_active_workspace("project", pid)
                    else:
                        eng.active_workspace_type = "project"
                        eng.active_workspace_context_id = pid
                    if hasattr(eng, "set_ttrpg_session_active"):
                        eng.set_ttrpg_session_active(False)
                    eng._reset_context_flag = True
                except Exception:
                    pass
            ctx = self._build_companion_context()
            self._on_engine_event("context_updated", ctx)
            try:
                self._broadcast_companion_tabs_updated()
            except Exception:
                pass
            return {"ok": True, "context": ctx}
        if action == "create_project":
            if getattr(self, "project_service", None) is None:
                return {"ok": False, "error": "Project service unavailable."}
            name = str(payload.get("name") or "").strip()
            description = str(payload.get("description") or "").strip()
            if not name:
                return {"ok": False, "error": "Project name is required."}
            pid_base = re.sub(r"[^a-z0-9_]+", "_", name.lower()).strip("_") or f"proj_{int(time.time())}"
            existing_projs = self.project_service.data.get("projects") or {}
            pid = pid_base if pid_base not in existing_projs else f"{pid_base}_{int(time.time()) % 10000}"
            res = self.create_project(pid, name, description=description)
            if res.get("status") != "success":
                return {"ok": False, "error": res.get("message") or "Failed to create project."}
            created_id = (res.get("project") or {}).get("id") or pid
            if eng is not None:
                try:
                    if hasattr(eng, "set_active_workspace"):
                        eng.set_active_workspace("project", created_id)
                    else:
                        eng.active_workspace_type = "project"
                        eng.active_workspace_context_id = created_id
                    if hasattr(eng, "set_ttrpg_session_active"):
                        eng.set_ttrpg_session_active(False)
                    eng._reset_context_flag = True
                except Exception:
                    pass
            ctx = self._build_companion_context()
            self._on_engine_event("context_updated", ctx)
            self._on_engine_event("project_update", {"project_id": created_id})
            try:
                self._broadcast_companion_tabs_updated()
            except Exception:
                pass
            return {"ok": True, "project": res.get("project"), "context": ctx}
        if action == "get_game_companion_panel":
            gid = str(payload.get("game_id") or "").strip()
            if not gid:
                return {"ok": False, "has_panel": False, "error": "Missing game_id"}
            prof = self.game_mgr.get_profile(gid) if getattr(self, "game_mgr", None) is not None else None
            from core.game_modules import get_game_companion_panel
            info = get_game_companion_panel(gid, profile=prof, include_html=True)
            return {
                "ok": True,
                "game_id": gid,
                "has_panel": bool(info.get("has_panel")),
                "panel_label": str(info.get("panel_label") or "Bridge"),
                "html": info.get("html"),
            }
        if action == "list_games":
            if getattr(self, "game_mgr", None) is None:
                return {"ok": True, "games": []}
            profiles = (getattr(self.game_mgr, "data", {}) or {}).get("profiles") or {}
            running_gid = ""
            if getattr(self.game_mgr, "game_mode_enabled", False):
                running_gid = str((getattr(self.game_mgr, "data", {}) or {}).get("active_profile") or "")
            items = []
            for gid, prof in sorted(profiles.items()):
                if not isinstance(prof, dict):
                    continue
                gname = str(prof.get("display_name") or prof.get("name") or prof.get("title") or gid.replace("_", " ").title()).strip()
                items.append({
                    "id": gid,
                    "name": gname,
                    "module_id": str(prof.get("module_id") or gid),
                    "is_running": bool(running_gid == gid),
                })
            return {"ok": True, "games": items}
        if action == "resolve_game":
            gid = str(payload.get("game_id") or "").strip()
            if getattr(self, "game_mgr", None) is None or not gid:
                return {"ok": False}
            profiles = (getattr(self.game_mgr, "data", {}) or {}).get("profiles") or {}
            prof = profiles.get(gid)
            matched_gid = gid if isinstance(prof, dict) else ""
            if not matched_gid:
                g_low = gid.lower()
                g_base = g_low[:-3] if g_low.endswith("_64") else g_low
                for cand_id, cand_prof in profiles.items():
                    if not isinstance(cand_prof, dict):
                        continue
                    c_low = str(cand_id).lower()
                    c_base = c_low[:-3] if c_low.endswith("_64") else c_low
                    m_low = str(cand_prof.get("module_id") or "").strip().lower()
                    m_base = m_low[:-3] if m_low.endswith("_64") else m_low
                    if g_low in (c_low, m_low) or g_base in (c_base, m_base):
                        matched_gid = cand_id
                        prof = cand_prof
                        break
            if not matched_gid or not isinstance(prof, dict):
                return {"ok": False}
            gname = str(prof.get("display_name") or prof.get("name") or prof.get("title") or matched_gid.replace("_", " ").title()).strip()
            return {"ok": True, "game": {"id": matched_gid, "name": gname, "module_id": str(prof.get("module_id") or matched_gid)}}
        if action == "get_character_sheet":
            cid_req = str(payload.get("char_id") or "").strip()
            if getattr(self, "ttrpg_service", None) is None or not cid_req:
                return {"ok": False, "error": "Character not found."}
            st = getattr(self.ttrpg_service, "active_state", None) or {}
            chars = st.get("characters") if isinstance(st.get("characters"), dict) else {}
            found_key = None
            found_char = None
            for k, v in chars.items():
                if not isinstance(v, dict):
                    continue
                if str(k) == cid_req or str(v.get("id") or "") == cid_req or str(v.get("name") or "").strip().lower() == cid_req.lower():
                    found_key = str(k)
                    found_char = v
                    break
            if not isinstance(found_char, dict):
                return {"ok": False, "error": "Character not found."}
            vitals = found_char.get("vitals") if isinstance(found_char.get("vitals"), dict) else {}
            health_v = vitals.get("health") if isinstance(vitals.get("health"), dict) else {}
            guard_v = vitals.get("guard") if isinstance(vitals.get("guard"), dict) else {}
            raw_cur = health_v.get("current") if health_v.get("current") is not None else (found_char.get("current_health") if found_char.get("current_health") is not None else found_char.get("hp", 0))
            raw_max = health_v.get("max") if health_v.get("max") is not None else (found_char.get("max_health") if found_char.get("max_health") is not None else found_char.get("max_hp", raw_cur))
            cur_hp = int(raw_cur or 0)
            max_hp = int(raw_max or cur_hp or 0)
            ac_val = found_char.get("armor_class") if found_char.get("armor_class") is not None else (guard_v.get("current") if guard_v.get("current") is not None else found_char.get("guard", 10))
            feats = found_char.get("features_and_traits") or found_char.get("features_traits") or found_char.get("traits_and_abilities") or []
            sheet = {
                "id": found_key,
                "name": str(found_char.get("name") or found_key),
                "player_name": str(found_char.get("player_name") or ""),
                "species": str(found_char.get("species") or ""),
                "archetype": str(found_char.get("archetype") or ""),
                "class_and_level": str(found_char.get("class_and_level") or found_char.get("archetype") or ""),
                "level": found_char.get("level") or "",
                "background": str(found_char.get("background") or ""),
                "ruleset": str(found_char.get("ruleset") or ""),
                "experience_points": found_char.get("experience_points") or 0,
                "current_health": cur_hp,
                "max_health": max(1, max_hp) if max_hp > 0 else max(1, cur_hp),
                "temp_hp": int(found_char.get("temp_hp") or health_v.get("temp") or 0),
                "armor_class": int(ac_val or 10),
                "speed": str(found_char.get("speed") or ""),
                "initiative": str(found_char.get("initiative") or ""),
                "prof_bonus": str(found_char.get("prof_bonus") or ""),
                "hit_dice": found_char.get("hit_dice") or "",
                "conditions": list(found_char.get("conditions") or []),
                "attributes": dict(found_char.get("attributes") or {}),
                "saving_throws": dict(found_char.get("saving_throws") or {}),
                "skills": found_char.get("skills") or {},
                "passives": dict(found_char.get("passives") or {}),
                "weapons": list(found_char.get("weapons") or []),
                "spellcasting_ability": str(found_char.get("spellcasting_ability") or ""),
                "spell_save_dc": found_char.get("spell_save_dc") or "",
                "spell_attack_bonus": str(found_char.get("spell_attack_bonus") or ""),
                "spell_slots": dict(found_char.get("spell_slots") or {}),
                "pact_slots": dict(found_char.get("pact_slots") or {}),
                "spells": list(found_char.get("spells") or []),
                "features_and_traits": list(feats) if isinstance(feats, list) else [str(feats)],
                "proficiencies_armor": str(found_char.get("proficiencies_armor") or ""),
                "proficiencies_weapons": str(found_char.get("proficiencies_weapons") or ""),
                "proficiencies_tools": str(found_char.get("proficiencies_tools") or ""),
                "proficiencies_languages": str(found_char.get("proficiencies_languages") or ""),
                "resistances": found_char.get("resistances") or [],
                "senses": found_char.get("senses") or "",
                "currency": dict(found_char.get("currency") or {}),
                "inventory": list(found_char.get("inventory") or found_char.get("live_inventory") or []),
                "backstory": str(found_char.get("backstory") or ""),
            }
            return {"ok": True, "character": sheet}
        return {"ok": False, "error": f"Unknown mode action: {action}"}

    def _handle_companion_read_aloud(self, category: str, doc_id: str) -> dict:
        res = self._handle_companion_document_content(category, doc_id)
        if not isinstance(res, dict) or not res.get("success", True):
            return {"ok": False, "error": res.get("error", "Document not found.") if isinstance(res, dict) else "Document not found."}
        content = str(res.get("content") or res.get("text") or "").strip()
        if not content:
            return {"ok": False, "error": "Document has no readable text."}
        eng = getattr(self, "_engine", None) or getattr(self, "engine", None)
        if eng is None or not hasattr(eng, "_speak_feedback"):
            return {"ok": False, "error": "TTS engine unavailable."}
        excerpt = content[:3000]
        loop = getattr(eng, "_loop", None)
        try:
            if loop is not None and loop.is_running():
                asyncio.run_coroutine_threadsafe(eng._speak_feedback(excerpt), loop)
            else:
                asyncio.run(eng._speak_feedback(excerpt))
            return {"ok": True, "speaking": True, "doc_id": doc_id}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def _handle_companion_documents_list(self, category: str = "dossiers", query: str = "") -> dict:
        return self.get_documents(category=category or "dossiers", query=(query or None))

    def _handle_companion_document_content(self, category: str, filename: str) -> dict:
        return self.get_document_content(category=category or "dossiers", filename=filename)

    def _handle_companion_action(self, action: str, payload: dict) -> dict:
        """Executes a whitelisted safe UI action requested from a connected companion device."""
        from core.display_power import mark_companion_activity
        mark_companion_activity(35.0)
        if action == "refresh_snapshot":
            return {"ok": True, "snapshot": self._build_companion_snapshot()}

        if action == "cycle_hud_mode":
            next_mode = self.cycle_hud_mode() if hasattr(self, "cycle_hud_mode") else "normal"
            return {"ok": True, "mode": next_mode, "message": f"Switched HUD to {next_mode} mode."}

        if action == "cycle_hud_tab":
            if hasattr(self, "_on_engine_event"):
                self._on_engine_event("hud_cycle_tab", {})
            return {"ok": True, "message": "Cycled desktop HUD tab."}

        if action == "media_refresh":
            return {"ok": True, "media_state": self.get_hud_media_state()}

        if action == "media_control":
            cmd = str(payload.get("command") or payload.get("action") or "").strip().lower()
            allowed_media_cmds = {
                "play", "pause", "toggle", "next", "previous", "stop", "close",
                "like", "restart", "seek_back", "seek_forward",
                "mute", "unmute", "volume_up", "volume_down", "set_volume",
                "show_pip", "show_media_full", "exit_media_mode", "hide_pip", "toggle_pip", "show_hub",
            }
            if cmd not in allowed_media_cmds:
                return {"ok": False, "error": f"Unsupported media command '{cmd}'."}
            if cmd in ("seek_back", "seek_forward"):
                try:
                    secs = max(1, min(300, int(payload.get("seconds", 15))))
                except Exception:
                    secs = 15
                res = self.hud_media_action(f"{cmd}:{secs}", payload)
            elif cmd == "set_volume":
                try:
                    pct = max(0, min(100, int(payload.get("volume", 80))))
                except Exception:
                    pct = 80
                res = self.hud_media_action("set_volume", {**payload, "volume": pct})
            else:
                res = self.hud_media_action(cmd, payload)
                if cmd in ("next", "previous"):
                    def _delayed_media_refresh():
                        try:
                            time.sleep(0.9)
                            self.get_hud_media_state(broadcast_if_changed=True)
                        except Exception:
                            pass
                    threading.Thread(
                        target=_delayed_media_refresh,
                        daemon=True,
                        name="Soleneth-MediaSkipRefresh",
                    ).start()
            res_dict = res if isinstance(res, dict) else {"success": False}
            logger.info(
                f"[COMPANION MEDIA] cmd={cmd} -> ok={res_dict.get('success')} "
                f"msg={res_dict.get('message') or res_dict.get('error') or ''}"
            )
            return {
                "ok": bool(res_dict.get("success")),
                "media_state": res_dict.get("state") or self.get_hud_media_state(),
                **res_dict,
            }

        if action == "sync_document_to_drive":
            category = str(payload.get("category") or "dossiers").strip()
            filename = str(payload.get("filename") or "").strip()
            if not filename:
                return {"ok": False, "error": "Missing filename."}
            res = self.sync_document_to_drive(category, filename, open_in_browser=False)
            return {"ok": bool(res.get("success")), **res}

        if action == "set_active_plotter_route":
            route_type = str(payload.get("route_type") or "").strip().lower()
            res = self.ed_plotter_set_active_route(route_type)
            return {"ok": bool(res.get("success")), **res}

        if action == "copy_next_system":
            system_name = str(payload.get("system_name") or "").strip()
            route_type = str(payload.get("route_type") or "").strip().lower()
            if system_name:
                res = self.ed_plotter_copy_system(system_name)
            else:
                res = self.ed_plotter_copy_next_hop(route_type)
            return {"ok": bool(res.get("success")), **res}

        if action == "skip_plotter_hop":
            route_type = str(payload.get("route_type") or "").strip().lower()
            res = self.ed_plotter_skip_hop(route_type)
            plotter_snap = self._get_sanitized_plotter_snapshot() if hasattr(self, "_get_sanitized_plotter_snapshot") else None
            return {"ok": bool(res.get("success")), "plotter": plotter_snap, **res}

        if action == "clear_plotter_route":
            route_type = str(payload.get("route_type") or "").strip().lower()
            res = self.ed_plotter_clear_route(route_type)
            plotter_snap = self._get_sanitized_plotter_snapshot() if hasattr(self, "_get_sanitized_plotter_snapshot") else None
            return {"ok": bool(res.get("success")), "plotter": plotter_snap, **res}

        if action == "trigger_macro":
            macro_id = str(payload.get("macro_id") or "").strip()
            if not macro_id:
                return {"ok": False, "error": "Missing macro_id."}
            gid = str(self.game_mgr.data.get("active_profile") or "").strip() if getattr(self, "game_mgr", None) else ""
            macros_res = self.get_game_macros(gid) if gid else {}
            allowed_macros = macros_res.get("macros") if isinstance(macros_res, dict) else {}
            if not isinstance(allowed_macros, dict) or macro_id.lower() not in allowed_macros:
                return {"ok": False, "error": f"Macro '{macro_id}' is not available for the active game."}
            res = self.test_game_macro(macro_id)
            return {"ok": bool(res.get("success", True)), **(res if isinstance(res, dict) else {})}

        if action == "trigger_bind":
            phrase = str(payload.get("phrase") or "").strip()[:120]
            if not phrase:
                return {"ok": False, "error": "Missing bind phrase."}
            if not getattr(self, "game_mgr", None):
                return {"ok": False, "error": "GameManager unavailable."}
            gid = str(payload.get("game_id") or self.game_mgr.data.get("active_profile") or "").strip()
            res = self.panel_trigger_bind(gid, phrase)
            inner = res.get("result") if isinstance(res.get("result"), dict) else {}
            status = str(inner.get("status") or ("executed" if res.get("ok") else "error")).lower()
            ok = bool(res.get("ok")) and status in ("executed", "condition_skipped")
            msg = inner.get("ack") or inner.get("message") or res.get("error") or f"Triggered '{phrase}'."
            return {"ok": ok, "status": status, "message": msg, "focused": res.get("focused", False), "result": inner}

        if action == "set_ship_autodock":
            if not getattr(self, "game_mgr", None):
                return {"ok": False, "error": "GameManager unavailable."}
            gid = str(payload.get("game_id") or self.game_mgr.data.get("active_profile") or "").strip()
            if not gid:
                return {"ok": False, "error": "No active game profile."}
            ship_key = str(payload.get("ship_key") or "").strip()
            enabled = bool(payload.get("enabled", True))
            res = self.game_mgr.set_ship_autodock_override(gid, ship_key, enabled)
            return {"ok": bool(res.get("success")), **res}

        if action == "toggle_chitchat":
            if not getattr(self, "game_mgr", None) or not hasattr(self.game_mgr, "set_chitchat_paused"):
                return {"ok": False, "error": "GameManager unavailable."}
            gid = str(payload.get("game_id") or self.game_mgr.data.get("active_profile") or "").strip()
            if not gid:
                return {"ok": False, "error": "No active game profile."}
            cur = self.game_mgr.get_chitchat_settings(gid)
            paused = payload.get("paused")
            if paused is None:
                paused = (cur.get("frequency", "off") != "off")
            res = self.game_mgr.set_chitchat_paused(gid, paused=bool(paused))
            if res.get("success"):
                self._on_engine_event("chitchat_settings_updated", res)
                self._broadcast_quick_controls_update(gid)
            return {"ok": bool(res.get("success")), **res}

        if action == "get_chatter_settings":
            if not getattr(self, "game_mgr", None):
                return {"ok": False, "error": "GameManager unavailable."}
            gid = str(payload.get("game_id") or self.game_mgr.data.get("active_profile") or "").strip()
            if not gid:
                return {"ok": False, "error": "No active game profile."}
            return self._collect_chatter_settings_snapshot(gid)

        if action == "update_chatter_settings":
            if not getattr(self, "game_mgr", None):
                return {"ok": False, "error": "GameManager unavailable."}
            gid = str(payload.get("game_id") or self.game_mgr.data.get("active_profile") or "").strip()
            if not gid:
                return {"ok": False, "error": "No active game profile."}

            cc_patch = payload.get("chitchat")
            if isinstance(cc_patch, dict):
                cur_cc = self.game_mgr.get_chitchat_settings(gid)
                allowed_cc = (
                    "frequency", "allow_profanity", "emotive_voice",
                    "topic_jokes", "topic_facts", "topic_relevant", "topic_pop_culture", "topic_web_discovery",
                    "chat_local", "chat_system", "chat_npc",
                    "chat_squadron", "chat_player", "chat_translate", "ship_scan",
                )
                merged_cc = dict(cur_cc)
                for k in allowed_cc:
                    if k in cc_patch:
                        merged_cc[k] = cc_patch[k]
                cc_res = self.game_mgr.set_chitchat_settings(gid, **merged_cc)
                if cc_res.get("success"):
                    self._on_engine_event("chitchat_settings_updated", cc_res)
                    self._broadcast_quick_controls_update(gid)

            ar_patch = payload.get("ambient_radio")
            if isinstance(ar_patch, dict) and hasattr(self.game_mgr, "set_ambient_radio_settings"):
                ar_kwargs = {
                    k: ar_patch[k]
                    for k in ("frequency", "station_enabled", "npc_enabled", "carrier_enabled", "bandpass_filter")
                    if k in ar_patch
                }
                if ar_kwargs:
                    self.game_mgr.set_ambient_radio_settings(gid, **ar_kwargs)

            mc_patch = payload.get("module_callouts")
            if isinstance(mc_patch, dict):
                self.set_game_callout_toggles(gid, settings=mc_patch)

            pf_patch = payload.get("profile_flags")
            if isinstance(pf_patch, dict) and hasattr(self.game_mgr, "set_game_profile_flag"):
                for fk, fv in pf_patch.items():
                    self.game_mgr.set_game_profile_flag(gid, str(fk), bool(fv))

            snap = self._collect_chatter_settings_snapshot(gid)
            srv = getattr(self, "_companion_server", None)
            if snap.get("ok") and srv is not None and srv.is_running:
                try:
                    srv.broadcast("chatter_settings_updated", snap)
                except Exception:
                    pass
            return snap

        if action == "extension_action":
            if not getattr(self, "game_mgr", None):
                return {"ok": False, "error": "GameManager unavailable."}
            gid = str(payload.get("game_id") or self.game_mgr.data.get("active_profile") or "").strip()
            ext_action = str(payload.get("ext_action") or "").strip()
            ext_data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
            if not gid or not ext_action:
                return {"ok": False, "error": "Missing game_id or ext_action."}
            res = self.dispatch_game_extension_action(gid, ext_action, ext_data)
            if not isinstance(res, dict):
                return {"ok": False, "error": f"Extension action '{ext_action}' unavailable."}
            out = {"ok": bool(res.get("success", False)), **res}
            if out["ok"]:
                try:
                    out["snapshot"] = self._build_companion_snapshot()
                except Exception:
                    pass
            return out

        return {"ok": False, "error": f"Unsupported action: {action}"}

    def _handle_companion_text_command(self, text: str) -> dict:
        """Thread-safely routes a remote text command from the phone HUD into SolenethEngine.send_text."""
        from core.display_power import mark_companion_activity
        mark_companion_activity(35.0)
        clean_text = str(text or "").strip()
        if not clean_text:
            return {"success": False, "error": "Text command cannot be empty."}
        eng = getattr(self, "_engine", None) or getattr(self, "engine", None)
        if eng is None or not callable(getattr(eng, "send_text", None)):
            return {"success": False, "error": "Soleneth engine is not available."}

        loop = getattr(eng, "_loop", None)
        if inspect.iscoroutinefunction(eng.send_text):
            if loop is not None and loop.is_running():
                asyncio.run_coroutine_threadsafe(eng.send_text(clean_text), loop)
            else:
                asyncio.run(eng.send_text(clean_text))
        else:
            res = eng.send_text(clean_text)
            if asyncio.iscoroutine(res):
                if loop is not None and loop.is_running():
                    asyncio.run_coroutine_threadsafe(res, loop)
                else:
                    asyncio.run(res)
        return {"success": True, "queued": True}

    def _handle_companion_voice_command(self, wav_bytes: bytes) -> dict:
        """Routes a normalized 16 kHz 16-bit mono WAV utterance into SolenethEngine voice pipeline."""
        from core.display_power import mark_companion_activity
        mark_companion_activity(35.0)
        if not wav_bytes or len(wav_bytes) < 44:
            return {"success": False, "queued": False, "error": "Invalid WAV audio."}
        eng = getattr(self, "_engine", None) or getattr(self, "engine", None)
        if eng is None:
            return {"success": False, "queued": False, "error": "Soleneth engine is not available."}

        loop = getattr(eng, "_loop", None)
        remote_fn = getattr(eng, "handle_remote_voice_wav", None)
        if inspect.iscoroutinefunction(remote_fn):
            if loop is not None and loop.is_running():
                asyncio.run_coroutine_threadsafe(remote_fn(wav_bytes), loop)
            else:
                asyncio.run(remote_fn(wav_bytes))
            return {"success": True, "queued": True}

        audio = getattr(eng, "audio", None)
        uqueue = getattr(audio, "utterance_queue", None) if audio is not None else None
        if uqueue is not None:
            try:
                setattr(audio, "_last_utterance_was_ptt", True)
            except Exception:
                pass
            if loop is not None and hasattr(loop, "is_running") and loop.is_running():
                loop.call_soon_threadsafe(uqueue.put_nowait, wav_bytes)
            else:
                uqueue.put_nowait(wav_bytes)
            return {"success": True, "queued": True}

        return {"success": False, "queued": False, "error": "Audio input queue is not active."}

    def _handle_companion_stop_playback(self) -> None:
        """Stops desktop & phone TTS playback when requested from the Companion HUD stop button."""
        eng = getattr(self, "_engine", None) or getattr(self, "engine", None)
        if eng is None:
            return
        if callable(getattr(eng, "stop_playback", None)):
            eng.stop_playback()
        elif callable(getattr(eng, "kill_audio", None)):
            eng.kill_audio()

    def _build_companion_status_dict(self) -> dict:
        from core.companion_server import detect_lan_ipv4
        from core.qr_svg import generate_qr_svg

        with self._config_lock:
            cd_cfg = dict(self._config.get("companion_deck") or {})

        enabled = bool(cd_cfg.get("enabled", False))
        port = int(cd_cfg.get("port", 8765) or 8765)
        pin = str(cd_cfg.get("pin") or "")
        token = str(cd_cfg.get("session_token") or "")
        ttl_hours = int(cd_cfg.get("session_ttl_hours", 168) or 168)
        if ttl_hours not in VALID_COMPANION_TTL_HOURS:
            ttl_hours = 168
        vault = getattr(self, "_companion_vault", None)
        has_secret = bool(vault and vault.get_secret("companion_totp_secret"))
        totp_enabled = bool(cd_cfg.get("totp_enabled", False) and has_secret)
        has_tunnel_token = bool(vault and vault.get_secret("companion_cloudflare_tunnel_token"))
        mode = normalize_companion_connection_mode(cd_cfg.get("connection_mode"))
        named_url = str(cd_cfg.get("named_tunnel_url") or "").strip().rstrip("/")
        if named_url and not named_url.lower().startswith("https://"):
            named_url = ""

        srv = getattr(self, "_companion_server", None)
        running = bool(srv and srv.is_running)
        actual_port = (srv.bound_port if (srv and srv.bound_port) else port)
        lan_ip = detect_lan_ipv4()
        lan_url = f"http://{lan_ip}:{actual_port}/companion?token={token}"

        tun = getattr(self, "_companion_tunnel", None)
        tunnel_info = tun.get_info() if tun is not None else {"mode": "quick", "status": "stopped", "message": "", "public_url": None, "error": None}

        if mode == "cloudflare_named":
            url = f"{named_url}/companion?token={token}" if named_url else ""
        elif mode == "cloudflare_quick":
            pub = tunnel_info.get("public_url")
            url = f"{pub.rstrip('/')}/companion?token={token}" if pub else ""
        else:
            url = lan_url

        qr_svg = ""
        if url:
            try:
                qr_svg = generate_qr_svg(url)
            except Exception as exc:
                logger.warning(f"[COMPANION] QR SVG generation failed: {exc}")

        is_tunnel_mode = mode in ("cloudflare_quick", "cloudflare_named")
        from core.display_power import get_display_power_monitor
        disp_mon = get_display_power_monitor()
        keep_asleep = bool(cd_cfg.get("keep_screen_asleep", True))
        disp_mon.set_keep_screen_asleep(keep_asleep)
        return {
            "enabled": enabled,
            "keep_screen_asleep": keep_asleep,
            "system_keep_awake": disp_mon.is_system_keep_awake(),
            "display_state": disp_mon.get_display_state(),
            "running": running,
            "connection_mode": mode,
            "named_tunnel_url": named_url,
            "has_tunnel_token": has_tunnel_token,
            "port": actual_port,
            "lan_ip": lan_ip,
            "lan_url": lan_url,
            "url": url,
            "pin": pin,
            "qr_svg": qr_svg,
            "session_ttl_hours": ttl_hours,
            "totp_enabled": totp_enabled,
            "mic_handedness": self._get_companion_ui_prefs().get("mic_handedness", "right"),
            "active_session_count": int(srv.active_session_count if srv else 0),
            "phone_tts_active": bool(srv and srv.has_active_phone_tts()),
            "tunnel": tunnel_info,
            "connected_count": int(srv.connected_count if srv else 0),
            "firewall": (
                {"supported": False, "allowed": True, "blocked": False, "message": "Not needed for HTTPS Tunnel"}
                if is_tunnel_mode
                else self.get_companion_firewall_status(actual_port)
            ),
            "error": getattr(self, "_companion_last_error", None) or (tunnel_info.get("error") if is_tunnel_mode else None),
        }

    def get_companion_firewall_status(self, port: Optional[int] = None) -> dict:
        """Checks Windows Defender Firewall status for the Companion Deck port/executable (read-only)."""
        if sys.platform != "win32":
            return {"supported": False, "allowed": True, "blocked": False, "message": "Non-Windows host"}
        if os.environ.get("SOLENETH_TESTING") == "1" or "unittest" in sys.modules:
            return {"supported": True, "allowed": True, "blocked": False, "message": "Test mode"}
        try:
            import subprocess
            target_port = int(port or (self._config.get("companion_deck") or {}).get("port", 8765) or 8765)
            exe_path = os.path.normpath(sys.executable)
            ps_cmd = (
                f"$port = '{target_port}'; "
                f"$exe = '{exe_path.replace(chr(39), chr(39)*2)}'; "
                "$blk = @(Get-NetFirewallApplicationFilter -Program $exe -ErrorAction SilentlyContinue | "
                "Get-NetFirewallRule -ErrorAction SilentlyContinue | "
                "Where-Object { $_.Enabled -eq 'True' -and $_.Direction -eq 'Inbound' -and $_.Action -eq 'Block' }); "
                "$okPort = @(Get-NetFirewallPortFilter -ErrorAction SilentlyContinue | "
                "Where-Object { $_.LocalPort -eq $port } | "
                "Get-NetFirewallRule -ErrorAction SilentlyContinue | "
                "Where-Object { $_.Enabled -eq 'True' -and $_.Direction -eq 'Inbound' -and $_.Action -eq 'Allow' }); "
                "$okApp = @(Get-NetFirewallApplicationFilter -Program $exe -ErrorAction SilentlyContinue | "
                "Get-NetFirewallRule -ErrorAction SilentlyContinue | "
                "Where-Object { $_.Enabled -eq 'True' -and $_.Direction -eq 'Inbound' -and $_.Action -eq 'Allow' }); "
                "Write-Output (@{blocked=($blk.Count -gt 0); allowed=(($okPort.Count -gt 0) -or ($okApp.Count -gt 0))} | ConvertTo-Json -Compress)"
            )
            proc = subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps_cmd],
                capture_output=True,
                text=True,
                timeout=4.0,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            if proc.returncode == 0 and proc.stdout.strip():
                parsed = json.loads(proc.stdout.strip().splitlines()[-1])
                blocked = bool(parsed.get("blocked", False))
                allowed = bool(parsed.get("allowed", False)) and not blocked
                return {
                    "supported": True,
                    "allowed": allowed,
                    "blocked": blocked,
                    "message": "Blocked by Windows Firewall" if blocked else ("Allowed" if allowed else "No inbound rule yet"),
                }
        except Exception as exc:
            logger.debug(f"[COMPANION] Firewall check skipped: {exc}")
        return {"supported": True, "allowed": False, "blocked": False, "message": "Status unknown"}

    def allow_companion_firewall_port(self, port: Optional[int] = None) -> dict:
        """
        Triggers a standard Windows UAC prompt (no PowerShell needed by user) to allow
        the Companion Deck port & executable through Windows Defender Firewall on Private networks.
        """
        if sys.platform != "win32":
            return {"success": True, "message": "Firewall rule only needed on Windows."}
        try:
            import ctypes
            target_port = int(port or (self._config.get("companion_deck") or {}).get("port", 8765) or 8765)
            exe_path = os.path.normpath(sys.executable)
            rule_name = f"Soleneth Companion Deck (LAN {target_port})"
            netsh_cmd = (
                f'netsh advfirewall firewall delete rule name=all program="{exe_path}" >nul 2>&1 & '
                f'netsh advfirewall firewall delete rule name="{rule_name}" >nul 2>&1 & '
                f'netsh advfirewall firewall add rule name="{rule_name}" dir=in action=allow '
                f'protocol=TCP localport={target_port} profile=private enable=yes & '
                f'netsh advfirewall firewall add rule name="Soleneth (LAN)" dir=in action=allow '
                f'program="{exe_path}" profile=private enable=yes'
            )
            rc = ctypes.windll.shell32.ShellExecuteW(
                None,
                "runas",
                "cmd.exe",
                f'/c {netsh_cmd}',
                None,
                0,
            )
            if int(rc) <= 32:
                return {"success": False, "error": "UAC prompt was cancelled or failed."}
            time.sleep(1.0)
            fw = self.get_companion_firewall_status(target_port)
            return {"success": True, "firewall": fw}
        except Exception as exc:
            return {"success": False, "error": str(exc)}

    def get_companion_deck_status(self) -> dict:
        """Returns LAN Companion Deck server status, URL, PIN, offline QR SVG, and connected count."""
        return self._build_companion_status_dict()

    def set_companion_keep_screen_asleep(self, enabled: bool) -> dict:
        """Enables or disables Headless Phone Companion screen-sleep preservation."""
        from core.display_power import set_keep_screen_asleep_enabled

        flag = bool(enabled)
        with self._config_lock:
            self._config.setdefault("companion_deck", {})["keep_screen_asleep"] = flag
            save_config_atomic(self._config, self._config_path)
        set_keep_screen_asleep_enabled(flag)
        return {
            "success": True,
            "keep_screen_asleep": flag,
            "status": self._build_companion_status_dict(),
        }

    def _apply_companion_runtime_state(self) -> None:
        """Reconciles running CompanionServer + Cloudflare tunnel state from current config & vault."""
        from core.display_power import set_system_keep_awake

        srv = getattr(self, "_companion_server", None)
        tun = getattr(self, "_companion_tunnel", None)
        vault = getattr(self, "_companion_vault", None)

        with self._config_lock:
            cd_cfg = dict(self._config.get("companion_deck") or {})
        enabled = bool(cd_cfg.get("enabled", False))
        new_port = int(cd_cfg.get("port", 8765) or 8765)
        mode = normalize_companion_connection_mode(cd_cfg.get("connection_mode"))
        named_url = str(cd_cfg.get("named_tunnel_url") or "").strip().rstrip("/")
        target_host = "127.0.0.1" if mode in ("cloudflare_quick", "cloudflare_named") else "0.0.0.0"

        self._companion_last_error = None
        if srv is None:
            return

        if not enabled:
            set_system_keep_awake(False)
            if tun is not None:
                tun.stop()
            srv.stop()
            return

        host_changed = srv.is_running and srv.host != target_host
        port_changed = srv.is_running and new_port != 0 and srv.bound_port != new_port
        if host_changed or port_changed:
            if tun is not None:
                tun.stop()
            srv.stop()

        if not srv.is_running:
            ok, err = srv.start(port=new_port, host=target_host)
            if not ok:
                set_system_keep_awake(False)
                self._companion_last_error = err
                with self._config_lock:
                    self._config.setdefault("companion_deck", {})["enabled"] = False
                    save_config_atomic(self._config, self._config_path)
                return

        # Keep Windows execution/system awake (never display) while Companion Deck runs
        set_system_keep_awake(True)

        actual_port = srv.bound_port or new_port
        if tun is None:
            return

        if mode == "cloudflare_quick":
            cur_mode = tun.mode if getattr(tun, "mode", None) in ("quick", "named") else "quick"
            if cur_mode != "quick" or (not tun.is_running and tun.status not in ("downloading", "starting")):
                tun.start_async(actual_port, on_state_changed=self._on_companion_status_changed)
        elif mode == "cloudflare_named":
            tok = vault.get_secret("companion_cloudflare_tunnel_token") if vault is not None else None
            if tok and named_url.lower().startswith("https://"):
                cur_mode = tun.mode if getattr(tun, "mode", None) in ("quick", "named") else "quick"
                cur_url = str(getattr(tun, "public_url", "") or "").rstrip("/")
                if cur_mode != "named" or cur_url != named_url or tun.status not in ("downloading", "starting", "running"):
                    tun.start_named_async(tok, named_url, on_state_changed=self._on_companion_status_changed)
            else:
                tun.stop()
                if not named_url.lower().startswith("https://"):
                    self._companion_last_error = "Enter your Static Public URL (https://...) for Named Tunnel."
                elif not tok:
                    self._companion_last_error = "Save your Cloudflare Tunnel Token in Settings."
        else:
            tun.stop()

    def set_companion_deck_enabled(
        self,
        enabled: bool,
        port: Optional[int] = None,
        connection_mode: Optional[str] = None,
    ) -> dict:
        """Enables/disables (or changes port/mode of) the Companion Deck server and persists config."""
        with self._config_lock:
            cd_cfg = self._config.setdefault("companion_deck", {})
            prev_port = int(cd_cfg.get("port", 8765) or 8765)
            new_port = prev_port
            if port is not None:
                try:
                    parsed_port = int(port)
                    if 1024 <= parsed_port <= 65535 or parsed_port == 0:
                        new_port = parsed_port
                except (TypeError, ValueError):
                    pass

            mode = normalize_companion_connection_mode(
                connection_mode if connection_mode is not None else cd_cfg.get("connection_mode")
            )

            cd_cfg["enabled"] = bool(enabled)
            cd_cfg["port"] = new_port
            cd_cfg["connection_mode"] = mode
            save_config_atomic(self._config, self._config_path)

        self._apply_companion_runtime_state()
        return self._build_companion_status_dict()

    def set_companion_connection_mode(self, mode: str, named_url: Optional[str] = None) -> dict:
        """Switches between lan_only, cloudflare_quick, and cloudflare_named (optionally updating Static Public URL)."""
        from core.companion_setup_helper import sanitize_named_tunnel_url

        norm_mode = normalize_companion_connection_mode(mode)
        with self._config_lock:
            cd_cfg = self._config.setdefault("companion_deck", {})
            if named_url is not None:
                clean_url, url_err = sanitize_named_tunnel_url(named_url)
                if url_err:
                    return {
                        "success": False,
                        "error": url_err,
                        "status": self._build_companion_status_dict(),
                    }
                cd_cfg["named_tunnel_url"] = clean_url
            cd_cfg["connection_mode"] = norm_mode
            save_config_atomic(self._config, self._config_path)

        self._apply_companion_runtime_state()
        return {"success": True, "status": self._build_companion_status_dict()}

    def save_companion_tunnel_token(self, token: str) -> dict:
        """Encrypts and stores the Cloudflare Named Tunnel token in token_vault (never config.json)."""
        from core.companion_setup_helper import sanitize_cloudflare_tunnel_token

        clean_token, tok_err = sanitize_cloudflare_tunnel_token(token)
        if tok_err or not clean_token:
            return {
                "success": False,
                "error": tok_err or "Tunnel token cannot be empty.",
                "status": self._build_companion_status_dict(),
            }
        vault = getattr(self, "_companion_vault", None)
        if vault is None or not vault.save_secret("companion_cloudflare_tunnel_token", clean_token):
            return {
                "success": False,
                "error": "Failed saving encrypted tunnel token to vault.",
                "status": self._build_companion_status_dict(),
            }
        with self._config_lock:
            cd_cfg = self._config.setdefault("companion_deck", {})
            cd_cfg.pop("cloudflare_tunnel_token", None)
            cd_cfg.pop("tunnel_token", None)
            save_config_atomic(self._config, self._config_path)

        self._apply_companion_runtime_state()
        return {"success": True, "has_tunnel_token": True, "status": self._build_companion_status_dict()}

    def test_companion_connection(self) -> dict:
        """Runs multi-layer LAN/Firewall/VPN or Cloudflare Tunnel diagnostics for the Setup Wizard."""
        from core.companion_setup_helper import run_companion_connection_check

        status = self._build_companion_status_dict()
        diag = run_companion_connection_check(
            status,
            tunnel_mgr=getattr(self, "_companion_tunnel", None),
        )
        return {"success": True, "status": status, **diag}

    def clear_companion_tunnel_token(self) -> dict:
        """Removes the stored Cloudflare Named Tunnel token from token_vault and stops any active named tunnel."""
        vault = getattr(self, "_companion_vault", None)
        if vault is not None:
            vault.delete_secret("companion_cloudflare_tunnel_token")
        tun = getattr(self, "_companion_tunnel", None)
        if tun is not None and getattr(tun, "mode", "") == "named":
            tun.stop()
        self._apply_companion_runtime_state()
        return {"success": True, "has_tunnel_token": False, "status": self._build_companion_status_dict()}

    def regenerate_companion_deck_auth(self) -> dict:
        """Rotates the 6-digit PIN and 24-char session token, saving config and updating QR code."""
        new_pin = f"{secrets.randbelow(1_000_000):06d}"
        new_token = secrets.token_urlsafe(18)[:24]

        with self._config_lock:
            cd_cfg = self._config.setdefault("companion_deck", {})
            cd_cfg["pin"] = new_pin
            cd_cfg["session_token"] = new_token
            save_config_atomic(self._config, self._config_path)

        srv = getattr(self, "_companion_server", None)
        if srv is not None:
            srv.update_auth(pin=new_pin, session_token=new_token, disconnect_existing=True)

        return self._build_companion_status_dict()

    def set_companion_pin(self, pin: str) -> dict:
        """Sets a user-chosen 6-digit Companion PIN without disconnecting active sessions."""
        clean_pin = str(pin or "").strip()
        if not re.fullmatch(r"\d{6}", clean_pin):
            return {
                "success": False,
                "error": "PIN must be exactly 6 digits (0-9).",
                "status": self._build_companion_status_dict(),
            }

        with self._config_lock:
            cd_cfg = self._config.setdefault("companion_deck", {})
            cd_cfg["pin"] = clean_pin
            token = str(cd_cfg.get("session_token") or "")
            save_config_atomic(self._config, self._config_path)

        srv = getattr(self, "_companion_server", None)
        if srv is not None:
            srv.update_auth(pin=clean_pin, session_token=token, disconnect_existing=False)

        return {"success": True, "pin": clean_pin, "status": self._build_companion_status_dict()}

    def set_companion_session_ttl(self, hours: int) -> dict:
        """Sets configurable phone session expiration (6, 12, 24, 168, or 720 hours)."""
        try:
            ttl = int(hours)
        except (TypeError, ValueError):
            ttl = 168
        if ttl not in VALID_COMPANION_TTL_HOURS:
            return {
                "success": False,
                "error": f"Invalid session TTL: {hours}. Must be one of {VALID_COMPANION_TTL_HOURS}.",
                "status": self._build_companion_status_dict(),
            }
        with self._config_lock:
            cd_cfg = self._config.setdefault("companion_deck", {})
            cd_cfg["session_ttl_hours"] = ttl
            save_config_atomic(self._config, self._config_path)
        srv = getattr(self, "_companion_server", None)
        if srv is not None:
            srv.update_session_ttl(ttl)
        return {"success": True, "session_ttl_hours": ttl, "status": self._build_companion_status_dict()}

    def init_companion_totp_setup(self) -> dict:
        """
        Generates a pending Base32 TOTP secret and otpauth:// QR SVG without persisting
        or enabling 2FA until confirm_companion_totp_setup(code) verifies one 6-digit code.
        """
        from core.companion_server import build_totp_uri, generate_totp_secret
        from core.qr_svg import generate_qr_svg

        secret = generate_totp_secret()
        self._companion_pending_totp_secret = secret
        with self._config_lock:
            dev_name = str((self._config.get("sync") or {}).get("device_name") or "").strip()
        if not dev_name:
            try:
                dev_name = socket.gethostname() or "Soleneth-PC"
            except Exception:
                dev_name = "Soleneth-PC"
        otpauth_uri = build_totp_uri(secret, device_name=dev_name, issuer="Soleneth")
        qr_svg = generate_qr_svg(otpauth_uri)
        return {
            "success": True,
            "secret": secret,
            "otpauth_uri": otpauth_uri,
            "qr_svg": qr_svg,
        }

    def confirm_companion_totp_setup(self, code: str) -> dict:
        """Verifies a 6-digit TOTP code against the pending setup secret, then activates 2FA."""
        from core.companion_server import verify_totp_code

        pending_secret = getattr(self, "_companion_pending_totp_secret", None)
        if not pending_secret:
            return {"success": False, "error": "No TOTP setup in progress. Click Enable 2FA first."}

        srv = getattr(self, "_companion_server", None)
        now = srv._time_fn() if (srv is not None and callable(getattr(srv, "_time_fn", None))) else time.time()
        ok, _step = verify_totp_code(pending_secret, str(code or ""), for_time=now, valid_window=1)
        if not ok:
            return {"success": False, "error": "Invalid 6-digit code. Check your PC clock and try again."}

        vault = getattr(self, "_companion_vault", None)
        if vault is None or not vault.save_secret("companion_totp_secret", pending_secret):
            return {"success": False, "error": "Failed saving encrypted TOTP secret to vault."}

        self._companion_pending_totp_secret = None
        with self._config_lock:
            cd_cfg = self._config.setdefault("companion_deck", {})
            cd_cfg["totp_enabled"] = True
            cd_cfg.pop("totp_secret", None)
            save_config_atomic(self._config, self._config_path)

        if srv is not None:
            srv.update_totp(True, pending_secret, initial_last_step=None)
        return {"success": True, "status": self._build_companion_status_dict()}

    def disable_companion_totp(self) -> dict:
        """Deletes the stored TOTP secret from the encrypted vault and disables 2FA."""
        self._companion_pending_totp_secret = None
        vault = getattr(self, "_companion_vault", None)
        if vault is not None:
            vault.delete_secret("companion_totp_secret")
        with self._config_lock:
            cd_cfg = self._config.setdefault("companion_deck", {})
            cd_cfg["totp_enabled"] = False
            cd_cfg.pop("totp_secret", None)
            save_config_atomic(self._config, self._config_path)
        srv = getattr(self, "_companion_server", None)
        if srv is not None:
            srv.update_totp(False, None)
        return {"success": True, "status": self._build_companion_status_dict()}

    def revoke_all_companion_sessions(self) -> dict:
        """Immediately revokes all active Companion phone sessions and closes WebSockets."""
        srv = getattr(self, "_companion_server", None)
        revoked = srv.revoke_all_sessions() if srv is not None else 0
        return {
            "success": True,
            "revoked_count": int(revoked),
            "status": self._build_companion_status_dict(),
        }

    def set_companion_mic_handedness(self, handedness: str) -> dict:
        """Sets phone Hold-to-Talk floating mic placement ('right' or 'left') and pushes to phones."""
        val = str(handedness or "right").strip().lower()
        if val not in ("right", "left"):
            val = "right"
        with self._config_lock:
            cd_cfg = self._config.setdefault("companion_deck", {})
            cd_cfg["mic_handedness"] = val
            save_config_atomic(self._config, self._config_path)
        srv = getattr(self, "_companion_server", None)
        if srv is not None and srv.is_running:
            srv.broadcast("ui_prefs_updated", {"mic_handedness": val})
        return {"success": True, "mic_handedness": val, "status": self._build_companion_status_dict()}

    def refresh_companion_tunnel(self) -> dict:
        """Restarts the active Cloudflare Quick or Named Tunnel to fetch a fresh HTTPS link & QR."""
        tun = getattr(self, "_companion_tunnel", None)
        if tun is not None:
            tun.stop()
        self._companion_last_error = None
        with self._config_lock:
            cd_cfg = dict(self._config.get("companion_deck") or {})
        enabled = bool(cd_cfg.get("enabled", False))
        mode = normalize_companion_connection_mode(cd_cfg.get("connection_mode"))
        if enabled and mode in ("cloudflare_quick", "cloudflare_named"):
            self._apply_companion_runtime_state()
        return {"success": True, "status": self._build_companion_status_dict()}

    def handle_companion_system_resume(self) -> None:
        """Re-checks/wakes Cloudflare tunnel after Windows resumes from sleep/standby."""
        try:
            with self._config_lock:
                cd_cfg = dict(self._config.get("companion_deck") or {})
            if not bool(cd_cfg.get("enabled", False)):
                return
            mode = normalize_companion_connection_mode(cd_cfg.get("connection_mode"))
            tun = getattr(self, "_companion_tunnel", None)
            if tun is not None and hasattr(tun, "notify_system_resume"):
                tun.notify_system_resume()
            if mode in ("cloudflare_quick", "cloudflare_named"):
                if tun is None or (
                    not getattr(tun, "is_running", False)
                    and getattr(tun, "status", "") not in ("downloading", "starting")
                ):
                    self._apply_companion_runtime_state()
        except Exception as exc:
            logger.debug(f"[COMPANION_TUNNEL] handle_companion_system_resume error: {exc}")

    def stop_companion_deck(self) -> None:
        """Cleanly shuts down the HTTPS Tunnel and Companion Deck server."""
        try:
            from core.display_power import set_system_keep_awake
            set_system_keep_awake(False)
        except Exception:
            pass
        tun = getattr(self, "_companion_tunnel", None)
        if tun is not None:
            tun.stop()
        srv = getattr(self, "_companion_server", None)
        if srv is not None:
            srv.stop()


GUIBridge = GuiBridge













