"""
core/config.py - Settings and Credentials Management for Soleneth
Provides persistence and retrieval of application settings and integration
credentials (e.g. Steam Web API) with environment variable fallbacks.
"""

import copy
import json
import os
import tempfile
from typing import Any, Dict, Optional

from core.paths import user_data_path

# Re-export config_manager symbols for compatibility
try:
    from core.config_manager import (
        DEFAULT_CURATED_MODELS,
        DEFAULT_VOICE_CONFIG,
        ConfigManager,
        load_config,
        save_config,
        save_config_atomic,
        sync_config_schema,
    )
except ImportError:
    pass

SETTINGS_PATH = user_data_path("data", "settings.json")

DEFAULT_SETTINGS: Dict[str, Any] = {
    "integrations": {
        "steam": {
            "enabled": True,
            "api_key": "",
            "steam_id64": "",
            "auto_detect_active_appid": True,
            "poll_friends_status": False,
            "poll_interval_minutes": 5,
        },
        "desktop_notifications": {
            "enabled": True,
            "poll_interval_seconds": 1.5,
            "target_apps": [
                "Discord",
                "Slack",
                "Microsoft Teams",
                "WhatsApp",
                "Telegram",
            ],
            "include_whitelist_apps": True,
            "verbal_announcement": False,
            "ignore_empty": True,
        },
        "streaming": {
            "enabled": True,
            "poll_interval_seconds": 120,
            "verbal_alerts": False,
            "twitch": {
                "enabled": True,
                "client_id": "",
                "client_secret": "",
                "channels": [],
            },
            "youtube": {
                "enabled": True,
                "api_key": "",
                "channels": [],
            },
        },
        "replay_capture": {
            "enabled": True,
            "backend": "shadowplay",
            "spoken_confirmation": "Captured.",
            "obs": {
                "host": "localhost",
                "port": 4455,
                "password": "",
            },
        },
        "media_controller": {
            "enabled": True,
            "verbal_acknowledgement": True,
            "supported_commands": [
                "play",
                "pause",
                "toggle",
                "next",
                "previous",
                "stop",
                "close",
                "like",
                "show_pip",
                "hide_pip",
                "query",
            ],
            "in_app_streaming": {
                "default_service": "youtube_music",
                "radio_audio_only": True,
                "services": {
                    "youtube_music": {"enabled": False, "signed_in": False},
                    "pandora": {"enabled": False, "signed_in": False},
                    "spotify": {"enabled": False, "signed_in": False},
                    "apple_music": {"enabled": False, "signed_in": False},
                    "youtube": {"enabled": False, "signed_in": False},
                    "youtube_tv": {"enabled": False, "signed_in": False},
                    "netflix": {"enabled": False, "signed_in": False},
                    "amazon_prime": {"enabled": False, "signed_in": False},
                    "disney_plus": {"enabled": False, "signed_in": False},
                    "hulu": {"enabled": False, "signed_in": False},
                    "espn": {"enabled": False, "signed_in": False},
                    "twitch": {"enabled": False, "signed_in": False},
                    "max": {"enabled": False, "signed_in": False},
                    "peacock": {"enabled": False, "signed_in": False},
                    "paramount_plus": {"enabled": False, "signed_in": False},
                    "apple_tv": {"enabled": False, "signed_in": False},
                },
            },
        },
        "projects": {
            "enabled": True,
            "base_dir": "data/projects",
            "max_file_size_mb": 50,
            "allowed_extensions": [".pdf", ".txt", ".md", ".csv", ".py", ".json", ".js", ".html", ".css"],
            "notebooklm": {
                "enabled": True,
                "api_key": "",
            },
        },
    },
    "audio_ducking": {
        "enabled": True,
        "duck_percentage": 60,
        "target_mode": "all_except_soleneth",
        "restore_delay_ms": 150,
        "app_defaults": {},
    },
    "hardware_telemetry": {
        "enabled": True,
        "alerts_enabled": True,
        "presentmon_path": "assets/bin/PresentMon.exe",
        "cpu_temp_alert_threshold_c": 95,
        "gpu_temp_alert_threshold_c": 85,
        "vram_alert_threshold_pct": 95,
        "alert_sustained_seconds": 15,
        "verbal_warnings": True,
    },
}


class Settings(dict):
    """
    Settings dictionary wrapper with fallback to environment variables
    and convenient accessors for nested integration credentials.
    """

    def get(self, key: str, default: Any = None) -> Any:
        val = super().get(key, None)
        if val is not None and val != "":
            return val

        # Dynamic fallback for Steam credentials
        if key == "steam_api_key":
            steam_cfg = self.get("integrations", {}).get("steam", {})
            api_key = steam_cfg.get("api_key", "")
            return api_key or os.getenv("STEAM_API_KEY", "") or default
        elif key == "steam_id64":
            steam_cfg = self.get("integrations", {}).get("steam", {})
            steam_id64 = steam_cfg.get("steam_id64", "")
            return steam_id64 or os.getenv("STEAM_ID64", "") or default

        return default if val is None else val


def load_settings(settings_path: Optional[str] = None) -> Settings:
    """Loads settings from data/settings.json, falling back to defaults and env vars."""
    if settings_path is None:
        settings_path = SETTINGS_PATH
    settings_data: Dict[str, Any] = {}
    if os.path.exists(settings_path):
        try:
            with open(settings_path, "r", encoding="utf-8") as f:
                settings_data = json.load(f)
        except Exception as e:
            print(f"[WARN] [CONFIG] Failed reading {settings_path}: {e}")
            settings_data = {}
    else:
        settings_data = copy.deepcopy(DEFAULT_SETTINGS)
        save_settings(settings_data, settings_path)

    # Ensure nested integrations.steam structure is populated
    integrations = settings_data.setdefault("integrations", {})
    steam_cfg = integrations.setdefault("steam", {})
    steam_cfg.setdefault("enabled", True)
    steam_cfg.setdefault("api_key", os.getenv("STEAM_API_KEY", ""))
    steam_cfg.setdefault("steam_id64", os.getenv("STEAM_ID64", ""))
    steam_cfg.setdefault("auto_detect_active_appid", True)
    steam_cfg.setdefault("poll_friends_status", False)
    steam_cfg.setdefault("poll_interval_minutes", 5)

    # Top-level helper accessors
    if "steam_api_key" not in settings_data:
        settings_data["steam_api_key"] = steam_cfg.get("api_key") or os.getenv("STEAM_API_KEY", "")
    if "steam_id64" not in settings_data:
        settings_data["steam_id64"] = steam_cfg.get("steam_id64") or os.getenv("STEAM_ID64", "")

    # Ensure nested integrations.desktop_notifications structure is populated
    notif_cfg = integrations.setdefault("desktop_notifications", {})
    notif_cfg.setdefault("enabled", True)
    notif_cfg.setdefault("poll_interval_seconds", 1.5)
    notif_cfg.setdefault("target_apps", [
        "Discord",
        "Slack",
        "Microsoft Teams",
        "WhatsApp",
        "Telegram",
    ])
    notif_cfg.setdefault("include_whitelist_apps", True)
    notif_cfg.setdefault("verbal_announcement", False)
    notif_cfg.setdefault("ignore_empty", True)

    # Ensure nested integrations.streaming structure is populated
    stream_cfg = integrations.setdefault("streaming", {})
    stream_cfg.setdefault("enabled", True)
    stream_cfg.setdefault("poll_interval_seconds", 120)
    stream_cfg.setdefault("verbal_alerts", False)
    tw_cfg = stream_cfg.setdefault("twitch", {})
    tw_cfg.setdefault("enabled", True)
    tw_cfg.setdefault("client_id", os.getenv("TWITCH_CLIENT_ID", ""))
    tw_cfg.setdefault("client_secret", os.getenv("TWITCH_CLIENT_SECRET", ""))
    tw_cfg.setdefault("channels", [])
    if tw_cfg.get("channels") in (["shroud", "cohhcarnage"], ["shroud"]):
        tw_cfg["channels"] = []
    yt_cfg = stream_cfg.setdefault("youtube", {})
    yt_cfg.setdefault("enabled", True)
    yt_cfg.setdefault("api_key", os.getenv("YOUTUBE_API_KEY", ""))
    yt_cfg.setdefault("channels", [])
    if isinstance(yt_cfg.get("channels"), list):
        yt_cfg["channels"] = [
            c for c in yt_cfg["channels"]
            if not (isinstance(c, dict) and c.get("channel_id") in ("UC_NASA", "UCBR8-60-B28hp2BmDPdntcQ"))
        ]

    # Ensure nested integrations.replay_capture structure is populated
    replay_cfg = integrations.setdefault("replay_capture", {})
    replay_cfg.setdefault("enabled", True)
    replay_cfg.setdefault("backend", "shadowplay")
    replay_cfg.setdefault("spoken_confirmation", "Captured.")
    obs_cfg = replay_cfg.setdefault("obs", {})
    obs_cfg.setdefault("host", "localhost")
    obs_cfg.setdefault("port", 4455)
    obs_cfg.setdefault("password", "")

    # Ensure nested integrations.media_controller structure is populated
    media_cfg = integrations.setdefault("media_controller", {})
    media_cfg.setdefault("enabled", True)
    media_cfg.setdefault("verbal_acknowledgement", True)
    media_cfg.setdefault("supported_commands", [
        "play",
        "pause",
        "toggle",
        "next",
        "previous",
        "stop",
        "close",
        "like",
        "show_pip",
        "hide_pip",
        "query",
    ])
    for _cmd in ("stop", "close", "like", "show_pip", "hide_pip"):
        if isinstance(media_cfg.get("supported_commands"), list) and _cmd not in media_cfg["supported_commands"]:
            media_cfg["supported_commands"].append(_cmd)
    streaming_cfg = media_cfg.setdefault("in_app_streaming", {})
    streaming_cfg.setdefault("default_service", "youtube_music")
    svc_map = streaming_cfg.setdefault("services", {})
    for _svc_key in (
        "youtube_music",
        "pandora",
        "spotify",
        "apple_music",
        "youtube",
        "youtube_tv",
        "netflix",
        "amazon_prime",
        "disney_plus",
        "hulu",
        "espn",
        "twitch",
        "max",
        "peacock",
        "paramount_plus",
    ):
        _svc_entry = svc_map.setdefault(_svc_key, {})
        _svc_entry.setdefault("enabled", False)
        _svc_entry.setdefault("signed_in", False)

    # Ensure nested integrations.projects structure is populated
    proj_cfg = integrations.setdefault("projects", {})
    proj_cfg.setdefault("enabled", True)
    proj_cfg.setdefault("base_dir", "data/projects")
    proj_cfg.setdefault("max_file_size_mb", 50)
    proj_cfg.setdefault("allowed_extensions", [".pdf", ".txt", ".md", ".csv", ".py", ".json", ".js", ".html", ".css"])
    nb_cfg = proj_cfg.setdefault("notebooklm", {})
    nb_cfg.setdefault("enabled", True)
    nb_cfg.setdefault("api_key", os.getenv("GEMINI_API_KEY", ""))

    # Ensure audio_ducking structure is populated
    duck_cfg = settings_data.setdefault("audio_ducking", {})
    duck_cfg.setdefault("enabled", True)
    duck_cfg.setdefault("duck_percentage", 60)
    duck_cfg.setdefault("target_mode", "all_except_soleneth")
    duck_cfg.setdefault("restore_delay_ms", 150)
    if not isinstance(duck_cfg.get("app_defaults"), dict):
        duck_cfg["app_defaults"] = {}

    # Ensure hardware_telemetry structure is populated
    hw_cfg = settings_data.setdefault("hardware_telemetry", {})
    hw_cfg.setdefault("enabled", True)
    hw_cfg.setdefault("presentmon_path", "assets/bin/PresentMon.exe")
    hw_cfg.setdefault("vram_alert_threshold_pct", 95)
    hw_cfg.setdefault("gpu_temp_alert_threshold_c", 85)
    hw_cfg.setdefault("alert_sustained_seconds", 15)
    hw_cfg.setdefault("verbal_warnings", True)

    return Settings(settings_data)


def save_settings(settings: Dict[str, Any], settings_path: Optional[str] = None) -> None:
    """Safely saves settings dictionary to JSON file atomically."""
    if settings_path is None:
        settings_path = SETTINGS_PATH
    abs_path = os.path.abspath(settings_path)
    dirname = os.path.dirname(abs_path)
    if dirname:
        os.makedirs(dirname, exist_ok=True)
    tmp_path = None
    try:
        with tempfile.NamedTemporaryFile("w", dir=dirname, delete=False, suffix=".tmp", encoding="utf-8") as f:
            tmp_path = f.name
            json.dump(settings, f, indent=2)
        os.replace(tmp_path, abs_path)
        tmp_path = None
    except Exception as e:
        print(f"[WARN] [CONFIG] Failed saving {settings_path}: {e}")
    finally:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except Exception:
                pass

