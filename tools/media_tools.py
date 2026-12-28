"""
tools/media_tools.py - Agent Tools for Controlling Windows & In-App Media Playback
Exposes tools for checking what song/video is playing, issuing transport controls,
and directly playing music/video either inside Soleneth's persistent in-app WebView2
player (when configured under User Accounts) or via the user's web browser as fallback.
"""
import asyncio
import re
import urllib.parse
from typing import Dict, Any, Optional

import requests

from core.media_controller_service import MediaControllerService
from core.in_app_media_service import normalize_service_key, resolve_youtube_target
from tools.os_controls import navigate_browser


def _resolve_youtube_video_id(query: str, prefer_music: bool = True) -> Optional[str]:
    """Resolves the top YouTube videoId for a song/artist search query in <1s via HTTP."""
    res = resolve_youtube_target(query, prefer_music=prefer_music)
    return res.get("video_id")


def register_media_tools(dispatcher, service: MediaControllerService, in_app_service=None):
    """Registers media control tools on Soleneth's ToolDispatcher."""

    async def get_current_playing_media() -> Dict[str, Any]:
        """
        Retrieves metadata about the currently playing song or video across Spotify,
        YouTube Music, Pandora, YouTube TV, browsers, or Soleneth's in-app player.
        """
        info = await service.get_current_media_info()
        if not info:
            return {
                "status": "idle",
                "message": "No media player is currently active or reporting track information."
            }

        return {
            "status": "success",
            "track": info.to_dict(),
            "summary": f"'{info.title}' by {info.artist} ({info.playback_status})"
        }

    async def control_media_playback(action: str) -> Dict[str, Any]:
        """
        Controls active media playback (in-app or external SMTC).
        Action must be one of: 'play', 'pause', 'toggle', 'next', 'previous',
        'stop', 'close', 'like', 'show_pip', 'hide_pip'.
        """
        success, message = await service.execute_transport_command(action, fallback_to_media_key=True)
        return {
            "status": "success" if success else "error",
            "action": action,
            "message": message
        }

    async def play_music(
        query: str,
        service_name: Optional[str] = None,
        app_name: str = "chrome",
        monitor: Optional[int] = None,
    ) -> Dict[str, Any]:
        """
        Deterministically searches and starts playing a song, artist, playlist/mood mix,
        or video on YouTube Music, Spotify, Pandora, YouTube, or YouTube TV.
        Uses Soleneth's in-app WebView2 player when configured under User Accounts,
        otherwise falls back to opening the user's web browser.
        """
        clean_q = str(query or "").strip()
        default_svc = in_app_service.get_default_service() if in_app_service is not None else "youtube_music"
        svc = normalize_service_key(service_name, default=default_svc)

        video_no_query_ok = {
            "youtube_tv", "netflix", "amazon_prime", "disney_plus",
            "hulu", "espn", "twitch", "max", "peacock", "paramount_plus", "apple_tv", "apple_music",
        }
        if not clean_q and svc not in video_no_query_ok:
            return {"status": "error", "message": "A song, artist, playlist, or video query is required."}

        # 1. In-app streaming player path (when enabled under User Accounts)
        if in_app_service is not None and in_app_service.is_service_enabled(svc):
            return await asyncio.to_thread(in_app_service.play_query, clean_q, svc)

        # 2. Automatic browser fallback for unconfigured services
        radio_only = in_app_service.is_radio_audio_only() if in_app_service is not None else True
        video_id = None
        if svc in ("youtube_music", "youtube"):
            prefer_music = svc != "youtube"
            resolved = await asyncio.to_thread(resolve_youtube_target, clean_q, prefer_music, radio_only and prefer_music)
            video_id = resolved.get("video_id")
            target_url = resolved.get("url") or (
                f"https://www.youtube.com/results?search_query={urllib.parse.quote_plus(clean_q)}"
                if svc == "youtube"
                else f"https://music.youtube.com/search?q={urllib.parse.quote_plus(clean_q)}"
            )
        elif svc == "spotify":
            target_url = (
                f"https://open.spotify.com/search/{urllib.parse.quote(clean_q)}/tracks"
                if radio_only
                else f"https://open.spotify.com/search/{urllib.parse.quote(clean_q)}"
            )
        elif svc == "pandora":
            target_url = (
                f"https://www.pandora.com/search/{urllib.parse.quote(clean_q)}/all"
                if clean_q
                else "https://www.pandora.com"
            )
        elif svc == "apple_music":
            target_url = (
                f"https://music.apple.com/us/search?term={urllib.parse.quote(clean_q)}"
                if clean_q
                else "https://music.apple.com"
            )
        elif svc == "youtube_tv":
            target_url = "https://tv.youtube.com"
        elif svc == "netflix":
            target_url = f"https://www.netflix.com/search?q={urllib.parse.quote(clean_q)}" if clean_q else "https://www.netflix.com"
        elif svc == "amazon_prime":
            target_url = f"https://www.amazon.com/s?k={urllib.parse.quote_plus(clean_q)}&i=instant-video" if clean_q else "https://www.amazon.com/gp/video/storefront"
        elif svc == "disney_plus":
            target_url = "https://www.disneyplus.com/search" if clean_q else "https://www.disneyplus.com"
        elif svc == "hulu":
            target_url = "https://www.hulu.com"
        elif svc == "espn":
            target_url = "https://www.espn.com/watch/"
        elif svc == "twitch":
            target_url = f"https://www.twitch.tv/search?term={urllib.parse.quote(clean_q)}" if clean_q else "https://www.twitch.tv"
        elif svc == "max":
            target_url = "https://play.max.com"
        elif svc == "peacock":
            target_url = "https://www.peacocktv.com"
        elif svc == "paramount_plus":
            target_url = "https://www.paramountplus.com"
        elif svc == "apple_tv":
            target_url = (
                f"https://tv.apple.com/us/search?term={urllib.parse.quote(clean_q)}"
                if clean_q
                else "https://tv.apple.com"
            )
        else:
            target_url = f"https://music.youtube.com/search?q={urllib.parse.quote_plus(clean_q)}"

        nav_res = await asyncio.to_thread(
            navigate_browser,
            target_url,
            app_name=app_name or "chrome",
            monitor=monitor,
        )
        if nav_res.get("status") == "error":
            return nav_res

        # Wait briefly for direct watch page to start playback and verify via SMTC
        playing_info = None
        if video_id:
            for attempt in range(6):
                await asyncio.sleep(0.5)
                info = await service.get_current_media_info()
                if info and str(getattr(info, "playback_status", "")).lower() == "playing":
                    playing_info = info
                    break
                # If browser autoplay paused the video after ~1.5s, issue a play transport command once
                if attempt == 2:
                    try:
                        await service.execute_transport_command("play", fallback_to_media_key=False)
                    except Exception:
                        pass

        if playing_info:
            return {
                "status": "success",
                "action": "play_music",
                "query": clean_q,
                "service": svc,
                "video_id": video_id,
                "url": target_url,
                "playback_verified": True,
                "track": playing_info.to_dict(),
                "message": f"Started playing '{playing_info.title}' by {playing_info.artist} on {svc.replace('_', ' ').title()}.",
            }

        return {
            "status": "success" if video_id else "opened_search",
            "action": "play_music",
            "query": clean_q,
            "service": svc,
            "video_id": video_id,
            "url": target_url,
            "playback_verified": False,
            "message": (
                f"Opened direct track URL '{target_url}' for '{clean_q}' in {app_name}. "
                "Playback should begin momentarily; call control_media_playback('play') if paused."
                if video_id
                else f"Opened search results for '{clean_q}' at '{target_url}'."
            ),
        }

    def _safe_register(name: str, description: str, parameters: dict, handler):
        try:
            dispatcher.register_tool(
                name=name,
                description=description,
                parameters=parameters,
                handler=handler
            )
        except TypeError:
            decl = {
                "name": name,
                "description": description,
                "parameters": parameters
            }
            dispatcher.register_tool(name, decl, handler)

    _safe_register(
        name="get_current_playing_media",
        description="Checks what track, song, or video is currently playing on Windows.",
        parameters={"type": "object", "properties": {}},
        handler=get_current_playing_media
    )

    _safe_register(
        name="control_media_playback",
        description=(
            "Controls media playback (play, pause, toggle, next, previous, stop, close, like, "
            "show_pip, hide_pip) for Soleneth's in-app player and active external Windows players."
        ),
        parameters={
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["play", "pause", "toggle", "next", "previous", "stop", "close", "like", "show_pip", "hide_pip"],
                    "description": "Transport or window action to send to the active media player."
                }
            },
            "required": ["action"]
        },
        handler=control_media_playback
    )

    _safe_register(
        name="play_music",
        description=(
            "Fast, deterministic tool to play music or launch a streaming video service "
            "(YouTube Music, Pandora, Spotify, Apple Music, YouTube, YouTube TV, Netflix, "
            "Amazon Prime, Disney+, Hulu, ESPN, Twitch, Max, Peacock, Paramount+, Apple TV+). "
            "Uses Soleneth's embedded HUD Media Mode when enabled under User Accounts, "
            "otherwise automatically falls back to opening the web browser."
        ),
        parameters={
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "Song title, artist, genre/mood mix, show/movie search, or blank to open the service home."
                },
                "service_name": {
                    "type": "string",
                    "enum": [
                        "youtube_music", "pandora", "spotify", "apple_music",
                        "youtube", "youtube_tv", "netflix", "amazon_prime",
                        "disney_plus", "hulu", "espn", "twitch", "max",
                        "peacock", "paramount_plus", "apple_tv"
                    ],
                    "description": "Target streaming service. Omit to use the user's default music service."
                },
                "app_name": {
                    "type": "string",
                    "description": "Browser to use if falling back to browser mode. Default is 'chrome'."
                },
                "monitor": {
                    "type": "integer",
                    "description": "Optional 1-based monitor number to place the browser window on during fallback."
                }
            },
            "required": ["query"]
        },
        handler=play_music
    )

