"""
Unit tests for Soleneth's in-app streaming music/video integration,
default browser fallback, media kind classification, pause/stop lifecycle,
and GameEngine voice intercepts.
"""

import asyncio
import copy
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from core.config import DEFAULT_SETTINGS
from core.game_engine import GameEngine
from core.in_app_media_service import InAppMediaService, SERVICE_ORDER, detect_service_from_url
from core.media_controller_service import MediaControllerService, classify_media_kind
from tools.media_tools import register_media_tools


class FakeDispatcher:
    def __init__(self):
        self.tools = {}

    def register_tool(self, name, description=None, parameters=None, handler=None):
        self.tools[name] = handler


class TestStreamingDefaultsAndClassification(unittest.TestCase):
    def test_default_services_are_all_disabled_for_browser_fallback(self):
        streaming = DEFAULT_SETTINGS["integrations"]["media_controller"]["in_app_streaming"]
        self.assertEqual(streaming["default_service"], "youtube_music")
        self.assertTrue(streaming["radio_audio_only"])
        for key in SERVICE_ORDER:
            self.assertIn(key, streaming["services"])
            self.assertFalse(streaming["services"][key]["enabled"])
            self.assertFalse(streaming["services"][key]["signed_in"])

    def test_radio_audio_only_setting_and_resolver(self):
        from core.in_app_media_service import resolve_youtube_target

        # Legacy settings missing the key default to True
        legacy_settings = {"integrations": {"media_controller": {"in_app_streaming": {"services": {}}}}}
        in_app = InAppMediaService(settings=legacy_settings)
        self.assertTrue(in_app.is_radio_audio_only())
        self.assertTrue(in_app.get_accounts_status()["radio_audio_only"])

        with patch.object(in_app, "_persist_settings") as mock_persist:
            res_off = in_app.set_radio_audio_only(False)
            self.assertTrue(res_off["success"])
            self.assertFalse(res_off["radio_audio_only"])
            self.assertFalse(in_app.is_radio_audio_only())
            res_on = in_app.set_radio_audio_only(True)
            self.assertTrue(res_on["radio_audio_only"])
            self.assertEqual(mock_persist.call_count, 2)

        # Radio/Audio-Only ON prefers MUSIC_VIDEO_TYPE_ATV over MUSIC_VIDEO_TYPE_OMV
        fake_post = MagicMock()
        fake_post.ok = True
        fake_post.text = (
            '{"videoId":"omv12345678","musicVideoType":"MUSIC_VIDEO_TYPE_OMV"}'
            '{"videoId":"atv98765432","musicVideoType":"MUSIC_VIDEO_TYPE_ATV"}'
        )
        with patch("core.in_app_media_service.requests.post", return_value=fake_post) as mock_post, \
             patch("core.in_app_media_service.requests.get") as mock_get:
            r_on = resolve_youtube_target("Sting", prefer_music=True, radio_audio_only=True)
        self.assertEqual(r_on["video_id"], "atv98765432")
        self.assertTrue(r_on["is_mix"])
        self.assertTrue(r_on["audio_only"])
        self.assertEqual(r_on["url"], "https://music.youtube.com/watch?v=atv98765432&list=RDAMVMatv98765432")
        mock_post.assert_called_once()
        mock_get.assert_not_called()

        # Radio/Audio-Only OFF uses standard search and does not force RDAMVM for artist-only query
        fake_get = MagicMock()
        fake_get.ok = True
        fake_get.text = '{"videoId":"vid11111111"}'
        with patch("core.in_app_media_service.requests.post") as mock_post, \
             patch("core.in_app_media_service.requests.get", return_value=fake_get) as mock_get:
            r_off = resolve_youtube_target("Sting", prefer_music=True, radio_audio_only=False)
        self.assertEqual(r_off["video_id"], "vid11111111")
        self.assertFalse(r_off["is_mix"])
        self.assertFalse(r_off["audio_only"])
        self.assertEqual(r_off["url"], "https://music.youtube.com/watch?v=vid11111111")
        mock_post.assert_not_called()
        mock_get.assert_called_once()

    def test_classify_media_kind_music_vs_video(self):
        self.assertEqual(classify_media_kind("chrome.exe", "Moonlight - YouTube Music", "", "Video"), "music")
        self.assertEqual(classify_media_kind("Spotify.exe", "Clair de Lune", "Debussy", ""), "music")
        self.assertEqual(classify_media_kind("msedge.exe", "Pandora - Classical", "", ""), "music")
        self.assertEqual(classify_media_kind("chrome.exe", "Elite Dangerous Guide - YouTube", "", "Video"), "video")
        self.assertEqual(classify_media_kind("chrome.exe", "ESPN Live", "YouTube TV", "Video"), "video")
        self.assertEqual(classify_media_kind("chrome.exe", "Some Show", "Netflix", ""), "video")
        self.assertEqual(classify_media_kind("chrome.exe", "Stream", "Twitch", ""), "video")
        self.assertEqual(classify_media_kind("unknown.exe", "Clip", "", "Video"), "video")
        self.assertEqual(classify_media_kind("unknown.exe", "Track", "", "Music"), "music")

    def test_detect_service_from_url(self):
        self.assertEqual(detect_service_from_url("https://tv.youtube.com/watch/abc"), "youtube_tv")
        self.assertEqual(detect_service_from_url("https://www.youtube.com/watch?v=12345"), "youtube")
        self.assertEqual(detect_service_from_url("https://youtu.be/abc123"), "youtube")
        self.assertEqual(detect_service_from_url("https://music.youtube.com/watch?v=12345"), "youtube_music")
        self.assertEqual(detect_service_from_url("https://open.spotify.com/track/xyz"), "spotify")
        self.assertEqual(detect_service_from_url("https://www.pandora.com/station/play/1"), "pandora")
        self.assertIsNone(detect_service_from_url("about:blank"))

    def test_now_playing_switches_to_video_when_url_changes_to_youtube_or_yttv(self):
        import json as _json
        settings = copy.deepcopy(DEFAULT_SETTINGS)
        in_app = InAppMediaService(settings=settings)
        fake_win = MagicMock()
        in_app.set_window(fake_win)
        in_app._active = True
        in_app._active_service = "youtube_music"
        in_app._loaded_service = "youtube_music"

        fake_win.evaluate_js.return_value = _json.dumps({
            "title": "Live Sports",
            "artist": "ESPN",
            "album": "",
            "artwork": "",
            "paused": False,
            "liked": None,
            "url": "https://tv.youtube.com/watch/live123",
        })
        st_tv = in_app.get_now_playing_state()
        self.assertEqual(st_tv["service_key"], "youtube_tv")
        self.assertEqual(st_tv["tab_kind"], "video")
        self.assertFalse(st_tv["can_like"])
        self.assertTrue(st_tv["can_pip"])

        fake_win.evaluate_js.return_value = _json.dumps({
            "title": "Elite Dangerous Guide",
            "artist": "Cmdr Exigeous",
            "album": "",
            "artwork": "",
            "paused": False,
            "liked": None,
            "url": "https://www.youtube.com/watch?v=xyz789",
        })
        st_yt = in_app.get_now_playing_state()
        self.assertEqual(st_yt["service_key"], "youtube")
        self.assertEqual(st_yt["tab_kind"], "video")

    def test_adopt_manual_playback_prefers_live_url_over_stale_loaded_service(self):
        import json as _json
        settings = copy.deepcopy(DEFAULT_SETTINGS)
        in_app = InAppMediaService(settings=settings)
        fake_win = MagicMock()
        in_app.set_window(fake_win)
        in_app._loaded_service = "youtube_music"

        def _fake_eval(script):
            if "location.href || ''" in script:
                return "https://tv.youtube.com/watch/abc"
            return _json.dumps({
                "title": "ESPN Live",
                "artist": "YouTube TV",
                "album": "",
                "artwork": "",
                "paused": False,
                "liked": None,
                "url": "https://tv.youtube.com/watch/abc",
            })

        fake_win.evaluate_js.side_effect = _fake_eval
        st = in_app.adopt_manual_playback(title="ESPN Live", artist="YouTube TV")
        self.assertEqual(st["service_key"], "youtube_tv")
        self.assertEqual(st["tab_kind"], "video")
        self.assertEqual(st["source"], "in_app")


class TestPlayMusicRouting(unittest.TestCase):
    def _build_play_music(self, enabled_map):
        settings = copy.deepcopy(DEFAULT_SETTINGS)
        for k, v in enabled_map.items():
            settings["integrations"]["media_controller"]["in_app_streaming"]["services"][k]["enabled"] = v
        in_app = InAppMediaService(settings=settings)
        in_app.play_query = MagicMock(return_value={"status": "success", "mode": "in_app"})
        media_svc = MediaControllerService()
        media_svc.attach_in_app_service(in_app)
        dispatcher = FakeDispatcher()
        register_media_tools(dispatcher, media_svc, in_app_service=in_app)
        return dispatcher.tools["play_music"], in_app

    def test_play_music_routes_in_app_when_enabled(self):
        play_music, in_app = self._build_play_music({"youtube_music": True})
        with patch("tools.media_tools.navigate_browser") as mock_nav:
            res = asyncio.run(play_music(query="classical string music", service_name="youtube_music"))
        self.assertEqual(res.get("mode"), "in_app")
        in_app.play_query.assert_called_once_with("classical string music", "youtube_music")
        mock_nav.assert_not_called()

    def test_play_music_falls_back_to_browser_when_disabled(self):
        play_music, in_app = self._build_play_music({"youtube_music": False, "pandora": False})
        with patch(
            "tools.media_tools.resolve_youtube_target",
            return_value={"video_id": "abc123def45", "playlist_id": None, "is_mix": True, "url": "https://music.youtube.com/watch?v=abc123def45&list=RDAMVMabc123def45"},
        ), patch(
            "tools.media_tools.navigate_browser",
            return_value={"status": "success"},
        ) as mock_nav:
            res = asyncio.run(play_music(query="classical string music", service_name="youtube_music"))
        self.assertEqual(res.get("status"), "success")
        in_app.play_query.assert_not_called()
        mock_nav.assert_called_once()


class TestPauseVsStopLifecycle(unittest.TestCase):
    def test_repeated_asyncio_run_calls_do_not_error_on_lock(self):
        svc = MediaControllerService()
        fake_session = MagicMock()
        fake_session.source_app_user_model_id = "Spotify.exe"
        fake_pinfo = MagicMock()
        fake_pinfo.playback_status = 4  # Playing
        fake_pinfo.playback_type = 1
        fake_session.get_playback_info.return_value = fake_pinfo
        fake_mprops = MagicMock()
        fake_mprops.title = "Track 1"
        fake_mprops.artist = "Artist 1"
        fake_mprops.album_title = ""
        fake_mprops.playback_type = 1
        fake_mprops.thumbnail = None
        fake_session.try_get_media_properties_async = AsyncMock(return_value=fake_mprops)

        with patch.object(svc, "is_supported", return_value=True), \
             patch.object(svc, "_resolve_session", AsyncMock(return_value=fake_session)), \
             patch.object(svc, "get_external_app_volume", return_value=80):
            st1 = asyncio.run(svc.get_hud_media_state())
            st2 = asyncio.run(svc.get_hud_media_state())
            self.assertTrue(st1["active"])
            self.assertTrue(st2["active"])
            self.assertEqual(st2["title"], "Track 1")

    def test_manual_webview2_playback_auto_adopts_in_app_state(self):
        settings = copy.deepcopy(DEFAULT_SETTINGS)
        in_app = InAppMediaService(settings=settings)
        fake_win = MagicMock()
        fake_win.evaluate_js.return_value = None
        in_app.set_window(fake_win)
        in_app._loaded_service = "youtube_music"

        svc = MediaControllerService()
        svc.attach_in_app_service(in_app)

        fake_session = MagicMock()
        fake_session.source_app_user_model_id = "msedgewebview2.exe"
        fake_pinfo = MagicMock()
        fake_pinfo.playback_status = 4  # Playing
        fake_pinfo.playback_type = 1
        fake_session.get_playback_info.return_value = fake_pinfo
        fake_mprops = MagicMock()
        fake_mprops.title = "Mozart - Lacrimosa (Techno Mix)"
        fake_mprops.artist = "Guar Ja"
        fake_mprops.album_title = ""
        fake_mprops.playback_type = 1
        fake_mprops.thumbnail = None
        fake_session.try_get_media_properties_async = AsyncMock(return_value=fake_mprops)

        with patch.object(svc, "is_supported", return_value=True), \
             patch.object(svc, "_resolve_session", AsyncMock(return_value=fake_session)):
            st = asyncio.run(svc.get_hud_media_state())
            self.assertTrue(st["active"])
            self.assertEqual(st["source"], "in_app")
            self.assertEqual(st["tab_kind"], "music")
            self.assertEqual(st["service_key"], "youtube_music")
            self.assertEqual(st["title"], "Mozart - Lacrimosa (Techno Mix)")
            self.assertTrue(st["can_like"])
            self.assertTrue(in_app.is_active())

    def test_in_app_pause_stays_active_stop_hides(self):
        settings = copy.deepcopy(DEFAULT_SETTINGS)
        in_app = InAppMediaService(settings=settings)
        fake_win = MagicMock()
        fake_win.evaluate_js.return_value = None
        in_app.set_window(fake_win)
        in_app._active = True
        in_app._paused = False
        in_app._active_service = "youtube_music"
        in_app._last_title = "Moonlight Sonata"
        in_app._last_artist = "Beethoven"

        ok_pause, _ = in_app.control("pause")
        self.assertTrue(ok_pause)
        st_paused = in_app.get_now_playing_state()
        self.assertIsNotNone(st_paused)
        self.assertTrue(st_paused["active"])
        self.assertEqual(st_paused["playback_status"], "Paused")

        ok_stop, _ = in_app.control("stop")
        self.assertTrue(ok_stop)
        self.assertIsNone(in_app.get_now_playing_state())
        fake_win.load_url.assert_called_with("about:blank")

    def test_stop_unloads_in_app_even_when_only_loaded_service_is_set(self):
        settings = copy.deepcopy(DEFAULT_SETTINGS)
        in_app = InAppMediaService(settings=settings)
        fake_win = MagicMock()
        fake_win.evaluate_js.return_value = None
        in_app.set_window(fake_win)
        in_app._active = False
        in_app._loaded_service = "youtube_music"

        svc = MediaControllerService()
        svc.attach_in_app_service(in_app)

        ok, _ = asyncio.run(svc.execute_transport_command("stop"))
        self.assertTrue(ok)
        fake_win.load_url.assert_called_with("about:blank")
        self.assertEqual(in_app._loaded_service, "")

    def test_external_smtc_stop_dismisses_and_resume_restores(self):
        svc = MediaControllerService()
        svc._dismissed_external_sig = None

        fake_session = MagicMock()
        fake_session.source_app_user_model_id = "Spotify.exe"
        fake_pinfo = MagicMock()
        fake_pinfo.playback_status = 5  # Paused
        fake_pinfo.playback_type = 1
        fake_session.get_playback_info.return_value = fake_pinfo
        fake_mprops = MagicMock()
        fake_mprops.title = "Song A"
        fake_mprops.artist = "Artist A"
        fake_mprops.album_title = ""
        fake_mprops.playback_type = 1
        fake_mprops.thumbnail = None
        fake_session.try_get_media_properties_async = AsyncMock(return_value=fake_mprops)
        fake_session.try_pause_async = AsyncMock(return_value=True)

        with patch.object(svc, "is_supported", return_value=True), \
             patch.object(svc, "_resolve_session", AsyncMock(return_value=fake_session)), \
             patch.object(svc, "get_external_app_volume", return_value=75):
            # Paused without Stop -> tab remains visible
            st1 = asyncio.run(svc.get_hud_media_state())
            self.assertTrue(st1["active"])
            self.assertEqual(st1["tab_kind"], "music")
            self.assertEqual(st1["playback_status"], "Paused")

            # Stop/Close -> dismissed and tab hides
            ok, _ = asyncio.run(svc.execute_transport_command("stop"))
            self.assertTrue(ok)
            st2 = asyncio.run(svc.get_hud_media_state())
            self.assertFalse(st2["active"])

            # External player resumes -> tab reappears automatically
            fake_pinfo.playback_status = 4  # Playing
            st3 = asyncio.run(svc.get_hud_media_state())
            self.assertTrue(st3["active"])
            self.assertEqual(st3["playback_status"], "Playing")


class TestGameEngineMediaVoiceIntercepts(unittest.TestCase):
    def setUp(self):
        self.ge = GameEngine.__new__(GameEngine)
        self.ge.manager = None

    def test_voice_intercepts_for_music_and_video(self):
        cases = [
            ("stop music", "media_stop"),
            ("close the music", "media_stop"),
            ("stop the video", "media_stop"),
            ("close and stop video", "media_stop"),
            ("stop and close the music", "media_stop"),
            ("pause the video", "media_pause"),
            ("show video", "media_pip_show"),
            ("pop out pip", "media_pip_show"),
            ("hide video", "media_pip_hide"),
            ("close picture in picture", "media_pip_hide"),
            ("exit media", "media_pip_hide"),
            ("exit media mode", "media_pip_hide"),
            ("exit pip", "media_full"),
            ("leave pip", "media_full"),
            ("exit pip mode", "media_full"),
            ("exit picture in picture", "media_full"),
            ("expand pip", "media_full"),
            ("enter pip", "media_pip_show"),
            ("enter picture in picture", "media_pip_show"),
            ("switch to pip", "media_pip_show"),
            ("pip mode", "media_pip_show"),
            ("media mode", "media_full"),
            ("full media", "media_full"),
            ("expand video", "media_full"),
            ("thumbs up", "media_like"),
            ("like this song", "media_like"),
        ]
        for phrase, expected in cases:
            with self.subTest(phrase=phrase):
                res = self.ge.intercept_voice_turn(phrase)
                self.assertTrue(res.handled, f"Expected handled for '{phrase}'")
                self.assertEqual(res.action_type, expected)


class TestEmbeddedMediaModeIntegration(unittest.TestCase):
    def test_vr_base_width_includes_media_mode(self):
        from ui.vr_overlay_manager import _HUD_BASE_WIDTH_M
        self.assertIn("media", _HUD_BASE_WIDTH_M)
        self.assertGreater(_HUD_BASE_WIDTH_M["media"], 0.5)

    def test_signin_and_pip_actions_emit_hud_mode_transitions(self):
        events = []
        settings = copy.deepcopy(DEFAULT_SETTINGS)
        in_app = InAppMediaService(
            settings=settings,
            on_ui_action=lambda act, payload: events.append((act, payload)),
        )
        fake_win = MagicMock()
        fake_win.evaluate_js.return_value = None
        in_app.set_window(fake_win)

        with patch.object(in_app, "_persist_settings"):
            res = in_app.open_service_signin("youtube_music")
        self.assertTrue(res["success"])
        self.assertIn(("enter_media_mode", {"submode": "full", "activate": True}), events)

        events.clear()
        in_app._active = True
        in_app._active_service = "youtube"
        ok_pip, _ = in_app.control("show_pip")
        self.assertTrue(ok_pip)
        self.assertIn(("enter_media_mode", {"submode": "pip", "activate": False}), events)

        events.clear()
        ok_hide, _ = in_app.control("hide_pip")
        self.assertTrue(ok_hide)
        self.assertIn(("exit_media_mode", {}), events)

        events.clear()
        ok_exit_mode, _ = in_app.control("exit_media_mode")
        self.assertTrue(ok_exit_mode)
        self.assertIn(("exit_media_mode", {}), events)

        events.clear()
        ok_full, _ = in_app.control("show_media_full")
        self.assertTrue(ok_full)
        self.assertIn(("enter_media_mode", {"submode": "full", "activate": True}), events)

        events.clear()
        ok_stop, _ = in_app.control("stop")
        self.assertTrue(ok_stop)
        self.assertIn(("exit_media_mode_if_active", {}), events)

    def test_reconcile_live_media_tool_action(self):
        from core.engine import SolenethEngine

        eng = SolenethEngine.__new__(SolenethEngine)
        ge = GameEngine.__new__(GameEngine)
        ge.manager = None
        eng.game_engine = ge

        cases = [
            ("Exit PiP.", {"action": "hide_pip"}, {"action": "show_media_full"}),
            ("Exit PiP.", {"action": "exit_media_mode"}, {"action": "show_media_full"}),
            ("Leave picture in picture", {"action": "exit_media_mode"}, {"action": "show_media_full"}),
            ("Exit media mode", {"action": "show_media_full"}, {"action": "exit_media_mode"}),
            ("Enter PiP", {"action": "show_media_full"}, {"action": "show_pip"}),
            ("Stop video.", {"action": "stop"}, {"action": "stop"}),
        ]
        for speech, raw_args, expected in cases:
            with self.subTest(speech=speech, raw_args=raw_args):
                self.assertEqual(eng._reconcile_live_media_tool_action(raw_args, speech), expected)

    def test_cycle_hud_mode_includes_media_only_when_active(self):
        from core.gui_bridge import GuiBridge

        bridge = GuiBridge.__new__(GuiBridge)
        bridge._current_hud_mode = "max"
        bridge._overlay_visible = False
        chosen = []
        bridge.set_mode = lambda m, persist=True: (chosen.append((m, persist)), setattr(bridge, "_current_hud_mode", m))

        fake_in_app = MagicMock()
        fake_in_app.has_media_session.return_value = False
        fake_in_app.has_linked_services.return_value = False
        bridge._get_in_app_media_service = lambda: fake_in_app

        nxt_idle = bridge.cycle_hud_mode()
        self.assertEqual(nxt_idle, "dot")

        # Linked services alone should include Media Mode and open Hub when nothing is playing
        bridge._current_hud_mode = "max"
        fake_in_app.has_linked_services.return_value = True
        fake_in_app.has_media_session.return_value = False
        nxt_linked = bridge.cycle_hud_mode()
        self.assertEqual(nxt_linked, "media")
        self.assertTrue(fake_in_app._hub_view)
        self.assertEqual(fake_in_app._media_submode, "full")

        bridge._current_hud_mode = "max"
        fake_in_app.has_media_session.return_value = True
        nxt_active = bridge.cycle_hud_mode()
        self.assertEqual(nxt_active, "media")
        self.assertEqual(chosen[-1], ("media", False))

        nxt_after_media = bridge.cycle_hud_mode()
        self.assertEqual(nxt_after_media, "dot")

    def test_all_15_services_detect_urls_and_hub_filters_linked_only(self):
        self.assertEqual(len(SERVICE_ORDER), 16)
        self.assertEqual(detect_service_from_url("https://music.apple.com/us/browse"), "apple_music")
        self.assertEqual(detect_service_from_url("https://tv.apple.com/us/show/severance/abc"), "apple_tv")
        self.assertEqual(classify_media_kind("chrome.exe", "Severance - Apple TV+", "", ""), "video")
        self.assertEqual(detect_service_from_url("https://www.netflix.com/browse"), "netflix")
        self.assertEqual(detect_service_from_url("https://www.amazon.com/gp/video/storefront"), "amazon_prime")
        self.assertEqual(detect_service_from_url("https://www.primevideo.com/detail/xyz"), "amazon_prime")
        self.assertEqual(detect_service_from_url("https://www.disneyplus.com/home"), "disney_plus")
        self.assertEqual(detect_service_from_url("https://www.hulu.com/hub/home"), "hulu")
        self.assertEqual(detect_service_from_url("https://www.espn.com/watch/"), "espn")
        self.assertEqual(detect_service_from_url("https://www.twitch.tv/directory"), "twitch")
        self.assertEqual(detect_service_from_url("https://play.max.com/"), "max")
        self.assertEqual(detect_service_from_url("https://www.peacocktv.com/watch/home"), "peacock")
        self.assertEqual(detect_service_from_url("https://www.paramountplus.com/home/"), "paramount_plus")

        settings = copy.deepcopy(DEFAULT_SETTINGS)
        svcs = settings["integrations"]["media_controller"]["in_app_streaming"]["services"]
        svcs["youtube_music"]["enabled"] = True
        svcs["pandora"]["enabled"] = True
        svcs["netflix"]["enabled"] = True
        svcs["amazon_prime"]["enabled"] = True

        in_app = InAppMediaService(settings=settings)
        self.assertTrue(in_app.has_linked_services())
        hub = in_app.get_linked_services_hub()
        self.assertTrue(hub["has_linked"])
        self.assertEqual([x["key"] for x in hub["music"]], ["youtube_music", "pandora"])
        self.assertEqual([x["key"] for x in hub["video"]], ["netflix", "amazon_prime"])

    def test_should_recover_process_failed(self):
        from core.in_app_media_service import _should_recover_process_failed

        self.assertTrue(
            _should_recover_process_failed(
                "RenderProcessExited",
                "https://www.amazon.com/gp/video/storefront",
                0.0,
                10.0,
            )
        )
        self.assertFalse(
            _should_recover_process_failed(
                "RenderProcessExited",
                "https://www.amazon.com/gp/video/storefront",
                8.0,
                10.0,
            )
        )
        self.assertFalse(
            _should_recover_process_failed(
                "BrowserProcessExited",
                "https://www.amazon.com/gp/video/storefront",
                0.0,
                10.0,
            )
        )
        self.assertFalse(
            _should_recover_process_failed(
                "RenderProcessExited",
                "about:blank",
                0.0,
                10.0,
            )
        )

    def test_brand_icons_and_colors_exposed_everywhere(self):
        import json as _json
        import re as _re
        from core.in_app_media_service import STREAMING_SERVICES

        hex_re = _re.compile(r"^#[0-9A-Fa-f]{6}$")

        def _assert_brand_fields(entry):
            icon_url = entry.get("icon_url", "")
            self.assertTrue(icon_url.startswith("https://www.google.com/s2/favicons?domain="), icon_url)
            self.assertTrue(icon_url.endswith("&sz=64"), icon_url)
            self.assertRegex(entry.get("brand_color", ""), hex_re)
            self.assertTrue(bool(entry.get("badge_text", "")))

        for k in SERVICE_ORDER:
            with self.subTest(service=k):
                _assert_brand_fields(STREAMING_SERVICES[k])

        settings = copy.deepcopy(DEFAULT_SETTINGS)
        for k in SERVICE_ORDER:
            settings["integrations"]["media_controller"]["in_app_streaming"]["services"][k]["enabled"] = True

        in_app = InAppMediaService(settings=settings)
        acct = in_app.get_accounts_status()
        self.assertEqual(len(acct["services"]), 16)
        for entry in acct["services"]:
            _assert_brand_fields(entry)

        hub = in_app.get_linked_services_hub()
        self.assertEqual(len(hub["music"]) + len(hub["video"]), 16)
        for entry in hub["music"] + hub["video"]:
            _assert_brand_fields(entry)

        fake_win = MagicMock()
        in_app.set_window(fake_win)
        in_app._active = True
        in_app._active_service = "spotify"
        fake_win.evaluate_js.return_value = _json.dumps({
            "title": "Clair de Lune",
            "artist": "Debussy",
            "album": "",
            "artwork": "",
            "paused": False,
            "liked": None,
            "url": "https://open.spotify.com/track/xyz",
        })
        st = in_app.get_now_playing_state()
        _assert_brand_fields(st)

    def test_video_streamers_route_in_app_or_browser_fallback(self):
        settings = copy.deepcopy(DEFAULT_SETTINGS)
        settings["integrations"]["media_controller"]["in_app_streaming"]["services"]["netflix"]["enabled"] = True
        in_app = InAppMediaService(settings=settings)
        in_app.play_query = MagicMock(return_value={"status": "success", "mode": "in_app"})
        media_svc = MediaControllerService()
        media_svc.attach_in_app_service(in_app)
        dispatcher = FakeDispatcher()
        register_media_tools(dispatcher, media_svc, in_app_service=in_app)
        play_music = dispatcher.tools["play_music"]

        with patch("tools.media_tools.navigate_browser") as mock_nav:
            r1 = asyncio.run(play_music(query="", service_name="netflix"))
            self.assertEqual(r1["mode"], "in_app")
            in_app.play_query.assert_called_once_with("", "netflix")
            mock_nav.assert_not_called()

            r2 = asyncio.run(play_music(query="The Expanse", service_name="amazon_prime"))
            mock_nav.assert_called_once()
            self.assertIn("amazon.com", mock_nav.call_args[0][0])

    def test_emit_ui_action_bounces_off_winforms_ui_thread(self):
        import threading

        caller_tid = threading.get_ident()
        observed = {}
        done = threading.Event()

        def _cb(action, payload):
            observed["tid"] = threading.get_ident()
            observed["action"] = action
            observed["payload"] = payload
            done.set()

        svc = InAppMediaService(settings=copy.deepcopy(DEFAULT_SETTINGS), on_ui_action=_cb)
        fake_form = MagicMock()
        fake_form.IsDisposed = False
        fake_form.InvokeRequired = False  # Simulate currently running on WinForms STA UI thread
        svc._form = fake_form

        svc._emit_ui_action("exit_media_mode", {"from": "pip"})
        self.assertTrue(done.wait(2.0), "Callback did not run on worker thread")
        self.assertNotEqual(observed["tid"], caller_tid)
        self.assertEqual(observed["action"], "exit_media_mode")
        self.assertEqual(observed["payload"], {"from": "pip"})

    def test_media_size_persistence_and_lightweight_bounds_refresh(self):
        import threading
        from core.gui_bridge import GuiBridge

        svc = InAppMediaService(settings=copy.deepcopy(DEFAULT_SETTINGS))
        svc._form = MagicMock()
        svc._child_wv = MagicMock()
        svc._child_visible = True

        with patch.object(svc, "_begin_invoke_ui") as mock_invoke, \
             patch.object(svc, "_apply_pip_css") as mock_css:
            svc.refresh_child_bounds()
            mock_invoke.assert_called_once_with(svc._apply_child_bounds_ui)
            mock_css.assert_not_called()

        bridge = GuiBridge.__new__(GuiBridge)
        bridge._config_lock = threading.Lock()
        bridge._config = {"ui": {}}
        bridge._config_path = None
        bridge._get_in_app_media_service = lambda: svc

        svc._media_submode = "full"
        r_full = bridge.save_hud_size("media", 960, 620)
        self.assertTrue(r_full["success"])
        self.assertEqual(bridge._config["ui"]["hud_media_size"], [960, 620])
        self.assertNotIn("hud_media_pip_size", bridge._config["ui"])

        svc._media_submode = "pip"
        r_pip = bridge.save_hud_size("media", 520, 292)
        self.assertTrue(r_pip["success"])
        self.assertEqual(bridge._config["ui"]["hud_media_pip_size"], [520, 292])
        self.assertEqual(bridge._config["ui"]["hud_media_size"], [960, 620])

    def test_clamp_and_save_hud_position_pops_pip_back_onscreen(self):
        from core.gui_bridge import GuiBridge
        from ui.hud_window import HUDBridge

        hb = HUDBridge.__new__(HUDBridge)
        hb._window = MagicMock()
        hb._last_applied_mode = "media"
        hb._suppress_move_save_until = 0.0
        saved = []
        hb._save_bridge_overlay_pos = lambda x, y, mode=None: saved.append((x, y, mode)) or {"success": True}

        fake_monitors = [{"left": 0, "top": 0, "right": 1920, "bottom": 1080, "is_primary": True}]
        with patch("ui.hud_window.get_monitor_work_areas", return_value=fake_monitors), \
             patch("ui.hud_window._get_overlay_physical_rect", return_value=(-180, -90, 480, 270)), \
             patch("ui.hud_window.move_overlay_physical") as mock_move:
            res = hb.clamp_and_save_hud_position(mode="media", margin=8)
        self.assertTrue(res["success"])
        self.assertTrue(res["clamped"])
        self.assertEqual((res["x"], res["y"]), (8, 8))
        mock_move.assert_called_once_with(hb._window, 8, 8)
        self.assertEqual(saved[-1], (8, 8, "media"))

        with patch("ui.hud_window.get_monitor_work_areas", return_value=fake_monitors), \
             patch("ui.hud_window._get_overlay_physical_rect", return_value=(100, 120, 480, 270)), \
             patch("ui.hud_window.move_overlay_physical") as mock_move:
            res2 = hb.clamp_and_save_hud_position(mode="media", margin=8)
        self.assertTrue(res2["success"])
        self.assertFalse(res2["clamped"])
        mock_move.assert_not_called()
        self.assertEqual(saved[-1], (100, 120, "media"))

        bridge = GuiBridge.__new__(GuiBridge)
        fake_hb = MagicMock()
        bridge._hud_bridge = fake_hb
        bridge._handle_in_app_media_ui_action("save_media_position", {})
        fake_hb.clamp_and_save_hud_position.assert_called_once_with(mode="media", margin=8)

    def test_fit_media_size_16_9_locks_inner_viewport(self):
        from ui.hud_window import HUDBridge, _fit_media_size_16_9

        pw, ph = _fit_media_size_16_9(480, "pip")
        self.assertEqual((pw, ph), (480, 275))
        self.assertAlmostEqual((pw - 12) / (ph - 12), 16 / 9, delta=0.01)

        fw, fh = _fit_media_size_16_9(880, "full")
        self.assertEqual((fw, fh), (880, 532))
        self.assertAlmostEqual((fw - 12) / (fh - 44), 16 / 9, delta=0.01)

        fake_bridge = MagicMock()
        fake_bridge.get_raw_config.return_value = {
            "ui": {
                "hud_media_pip_size": [480, 270],
                "hud_media_size": [880, 560],
            }
        }
        hb = HUDBridge(None, fake_bridge)
        self.assertEqual(hb._media_pip_size, (480, 275))
        self.assertEqual(hb._media_size, (880, 532))


class TestUniversalMediaControlsAndGuideEngine(unittest.TestCase):
    def setUp(self):
        self.ge = GameEngine.__new__(GameEngine)
        fake_mgr = MagicMock()
        fake_mgr.data = {}
        fake_mgr.get_active_profile.return_value = None
        fake_mgr.profiles = {}
        self.ge.manager = fake_mgr

    def test_universal_media_voice_intercepts_and_negative_guards(self):
        cases = [
            ("rewind 20 seconds", "media_seek_back:20"),
            ("rewind thirty seconds", "media_seek_back:30"),
            ("go back 10 seconds", "media_seek_back:10"),
            ("fast forward 30 seconds", "media_seek_forward:30"),
            ("skip ahead 1 minute", "media_seek_forward:60"),
            ("restart the video", "media_restart"),
            ("mute the video", "media_mute"),
            ("unmute the music", "media_unmute"),
            ("turn down the media volume", "media_volume_down:15"),
            ("turn up the video volume", "media_volume_up:15"),
            ("set media volume to 45 percent", "media_set_volume:45"),
            ("open media hub", "media_show_hub"),
            ("next video", "media_next"),
            ("previous episode", "media_previous"),
        ]
        for phrase, expected in cases:
            with self.subTest(phrase=phrase):
                res = self.ge.intercept_voice_turn(phrase)
                self.assertTrue(res.handled, f"Expected handled for '{phrase}'")
                self.assertEqual(res.action_type, expected)

        for phrase in ("mute my mic", "mute microphone", "turn down the game"):
            with self.subTest(negative=phrase):
                res = self.ge.intercept_voice_turn(phrase)
                self.assertFalse(
                    res.handled and str(res.action_type).startswith("media_"),
                    f"Did not expect media intercept for '{phrase}'",
                )

    def test_in_app_seek_restart_mute_volume_and_hub_controls(self):
        events = []
        in_app = InAppMediaService(
            settings=copy.deepcopy(DEFAULT_SETTINGS),
            on_ui_action=lambda act, payload: events.append((act, payload)),
        )
        fake_win = MagicMock()
        fake_win.evaluate_js.return_value = None
        in_app.set_window(fake_win)
        in_app._active = True
        in_app._active_service = "youtube"
        in_app._volume_pct = 70

        self.assertTrue(in_app.control("seek_forward:20")[0])
        self.assertTrue(in_app.control("seek_back:15")[0])
        self.assertTrue(in_app.control("restart")[0])
        self.assertTrue(in_app.control("mute")[0])
        self.assertTrue(in_app._muted)
        self.assertTrue(in_app.control("unmute")[0])
        self.assertFalse(in_app._muted)
        self.assertTrue(in_app.control("volume_up:15")[0])
        self.assertEqual(in_app.get_volume(), 85)
        self.assertTrue(in_app.control("volume_down:15")[0])
        self.assertEqual(in_app.get_volume(), 70)
        self.assertTrue(in_app.control("set_volume:40")[0])
        self.assertEqual(in_app.get_volume(), 40)
        self.assertTrue(in_app.control("show_hub")[0])
        self.assertIn(("show_media_hub", {}), events)

    def test_watch_video_opens_pip_without_stealing_focus_and_prefers_concise_guides(self):
        from core.in_app_media_service import resolve_youtube_target

        # Guide resolver skips 3-hour VOD and picks 4:32 walkthrough
        fake_get = MagicMock()
        fake_get.ok = True
        fake_get.text = (
            '{"videoId":"longvod1234","lengthText":{"simpleText":"3:12:45"}}'
            '{"videoId":"guide987654","lengthText":{"simpleText":"4:32"}}'
        )
        with patch("core.in_app_media_service.requests.get", return_value=fake_get):
            r = resolve_youtube_target(
                "Crimson Desert rune puzzle guide",
                prefer_music=False,
                radio_audio_only=False,
                prefer_guide=True,
            )
        self.assertEqual(r["video_id"], "guide987654")
        self.assertEqual(r["url"], "https://www.youtube.com/watch?v=guide987654")

        # Direct URL with timestamp opens straight in PiP (activate=False) when enabled in-app
        settings = copy.deepcopy(DEFAULT_SETTINGS)
        settings["integrations"]["media_controller"]["in_app_streaming"]["services"]["youtube"]["enabled"] = True
        events = []
        in_app = InAppMediaService(
            settings=settings,
            on_ui_action=lambda act, payload: events.append((act, payload)),
        )
        fake_win = MagicMock()
        fake_win.evaluate_js.return_value = None
        in_app.set_window(fake_win)
        media_svc = MediaControllerService()
        media_svc.attach_in_app_service(in_app)
        dispatcher = FakeDispatcher()
        register_media_tools(dispatcher, media_svc, in_app_service=in_app)
        watch_video = dispatcher.tools["watch_video"]

        with patch("time.sleep"):
            res = asyncio.run(
                watch_video(
                    query="Crimson Desert puzzle",
                    url="https://www.youtube.com/watch?v=guide987654&t=95s",
                    open_pip=True,
                )
            )
        self.assertEqual(res["url"], "https://www.youtube.com/watch?v=guide987654&t=95s")
        self.assertIn(("enter_media_mode", {"submode": "pip", "activate": False}), events)

        # Falls back to browser when YouTube is disabled
        settings["integrations"]["media_controller"]["in_app_streaming"]["services"]["youtube"]["enabled"] = False
        with patch("tools.media_tools.navigate_browser", return_value={"status": "success"}) as mock_nav:
            fb = asyncio.run(
                watch_video(
                    query="Crimson Desert puzzle",
                    url="https://www.youtube.com/watch?v=guide987654&t=95s",
                )
            )
        self.assertEqual(fb["mode"], "browser_fallback")
        mock_nav.assert_called_once()

    def test_external_smtc_seek_and_volume_controls(self):
        import datetime

        svc = MediaControllerService()
        fake_session = MagicMock()
        fake_session.source_app_user_model_id = "Spotify.exe"
        fake_mprops = MagicMock()
        fake_mprops.title = "Track X"
        fake_session.try_get_media_properties_async = AsyncMock(return_value=fake_mprops)
        fake_tl = MagicMock()
        fake_tl.position = datetime.timedelta(seconds=60)
        fake_tl.start_time = datetime.timedelta(seconds=0)
        fake_tl.end_time = datetime.timedelta(seconds=240)
        fake_session.get_timeline_properties.return_value = fake_tl
        fake_session.try_change_playback_position_async = AsyncMock(return_value=True)

        with patch.object(svc, "is_supported", return_value=True), \
             patch.object(svc, "_resolve_session", AsyncMock(return_value=fake_session)), \
             patch.object(svc, "get_external_app_volume", return_value=75), \
             patch.object(svc, "set_external_app_volume") as mock_set_vol:
            ok_fwd, _ = asyncio.run(svc.execute_transport_command("seek_forward:20"))
            self.assertTrue(ok_fwd)
            fake_session.try_change_playback_position_async.assert_called_with(80 * 10_000_000)

            ok_back, _ = asyncio.run(svc.execute_transport_command("seek_back:15"))
            self.assertTrue(ok_back)
            fake_session.try_change_playback_position_async.assert_called_with(45 * 10_000_000)

            ok_mute, _ = asyncio.run(svc.execute_transport_command("mute"))
            self.assertTrue(ok_mute)
            mock_set_vol.assert_called_with("spotify.exe", 0)

            ok_unmute, _ = asyncio.run(svc.execute_transport_command("unmute"))
            self.assertTrue(ok_unmute)
            mock_set_vol.assert_called_with("spotify.exe", 75)

            ok_set, _ = asyncio.run(svc.execute_transport_command("set_volume:55"))
            self.assertTrue(ok_set)
            mock_set_vol.assert_called_with("spotify.exe", 55)

    def test_apply_vr_hud_layout_shows_media_mode_in_vr(self):
        from ui.hud_window import HUDBridge

        hb = HUDBridge.__new__(HUDBridge)
        hb._last_applied_mode = "media"
        hb._bridge = MagicMock()
        hb._bridge.get_raw_config.return_value = {"ui": {"vr_hud_enabled": True, "hud_mode": "media"}}
        fake_mgr = MagicMock()
        hb._get_vr_manager = lambda: fake_mgr

        res = hb.apply_vr_hud_layout(mode="media", vr_hud_enabled=True, show=True)
        self.assertTrue(res["success"])
        self.assertEqual(res["mode"], "media")
        fake_mgr.show_hud.assert_called_once_with(mode="media")
        fake_mgr.hide_hud.assert_not_called()

    def test_hud_tab_cycle_hotkey_fires_globally_outside_game_mode(self):
        import ctypes
        from core.hotkey_manager import HotkeyManager, KBDLLHOOKSTRUCT, WM_KEYDOWN, WM_KEYUP

        fired = []
        hm = HotkeyManager(
            on_hud_tab_cycle=lambda: fired.append("cycle"),
            is_game_mode_active=lambda: False,
        )
        hm._running = True
        hm.hud_tab_cycle_vk = 0xDC  # Backslash
        hm.hud_tab_cycle_modifiers = []
        hm._input_focused = False

        kb = KBDLLHOOKSTRUCT()
        kb.vkCode = 0xDC
        addr = ctypes.addressof(kb)

        with patch.object(hm, "_dispatch_callback", side_effect=lambda fn, **kw: fn()), \
             patch.object(hm, "_check_modifiers", return_value=True), \
             patch.object(ctypes.windll.user32, "CallNextHookEx", return_value=0):
            hm._low_level_keyboard_proc(0, WM_KEYDOWN, addr)
            hm._low_level_keyboard_proc(0, WM_KEYUP, addr)

        self.assertEqual(fired, ["cycle"])

    def test_personal_playlist_classification_and_library_lookup(self):
        import json as _json
        from core.in_app_media_service import (
            _normalize_ytmusic_playlist_url,
            classify_personal_playlist_query,
        )

        self.assertEqual(
            _normalize_ytmusic_playlist_url("browse/VLPLabc123"),
            "https://music.youtube.com/playlist?list=PLabc123",
        )
        self.assertEqual(
            _normalize_ytmusic_playlist_url("/browse/VLPLabc123"),
            "https://music.youtube.com/playlist?list=PLabc123",
        )
        self.assertEqual(
            _normalize_ytmusic_playlist_url("https://music.youtube.com/browse/VLLM"),
            "https://music.youtube.com/playlist?list=LM",
        )
        self.assertEqual(
            _normalize_ytmusic_playlist_url("playlist?list=PLxyz"),
            "https://music.youtube.com/playlist?list=PLxyz",
        )

        self.assertEqual(classify_personal_playlist_query("my liked playlist"), ("liked", "Liked Music", False))
        self.assertEqual(classify_personal_playlist_query("shuffle my liked songs"), ("liked", "Liked Music", True))
        self.assertEqual(classify_personal_playlist_query("my CardioPop playlist"), ("custom", "CardioPop", False))
        self.assertEqual(classify_personal_playlist_query("CardioPop playlist"), ("custom", "CardioPop", False))
        self.assertEqual(classify_personal_playlist_query("our music"), ("custom", "our music", False))
        self.assertEqual(classify_personal_playlist_query("CardioPop", is_playlist=True), ("custom", "CardioPop", False))
        self.assertEqual(classify_personal_playlist_query("classical string music"), ("none", "classical string music", False))

        settings = copy.deepcopy(DEFAULT_SETTINGS)
        in_app = InAppMediaService(settings=settings)
        fake_win = MagicMock()
        in_app.set_window(fake_win)

        # Liked Music navigates directly to list=LM
        with patch("time.sleep"):
            r_liked = in_app.play_query("my liked playlist", "youtube_music")
        self.assertEqual(r_liked["url"], "https://music.youtube.com/playlist?list=LM")
        self.assertIn("Liked Music", r_liked["message"])

        # Custom library playlist normalizes browse/VL links and caches results
        fake_win.load_url.reset_mock()
        fake_win.evaluate_js.side_effect = [
            None,  # clear onbeforeunload before /library/playlists
            _json.dumps([
                {"title": "Our music", "href": "browse/VLPLour123"},
                {"title": "Cardio Pop", "href": "playlist?list=PLcardio999"},
            ]),
            None,  # clear onbeforeunload before target_url
            False,
            None,
            None,
            False,
            None,
            None,
            None,
        ]
        with patch("time.sleep"):
            r_custom = in_app.play_query("our music", "youtube_music")
        self.assertEqual(r_custom["url"], "https://music.youtube.com/playlist?list=PLour123")
        self.assertIn("Our music", r_custom["message"])

        # Follow-up without 'playlist' or is_playlist=True hits the cache immediately
        fake_win.load_url.reset_mock()
        fake_win.evaluate_js.side_effect = None
        fake_win.evaluate_js.return_value = None
        with patch("time.sleep"):
            r_cached = in_app.play_query("cardiopop", "youtube_music")
        self.assertEqual(r_cached["url"], "https://music.youtube.com/playlist?list=PLcardio999")
        self.assertIn("Cardio Pop", r_cached["message"])
        fake_win.load_url.assert_called_once_with("https://music.youtube.com/playlist?list=PLcardio999")

        # Falls back cleanly to public search when no personal playlist matches
        fake_win.evaluate_js.side_effect = None
        fake_win.evaluate_js.return_value = None
        with patch("time.sleep"), \
             patch.object(in_app, "_find_ytmusic_library_playlist", return_value=None), \
             patch(
                 "core.in_app_media_service.resolve_youtube_target",
                 return_value={"video_id": "abc123def45", "is_mix": True, "url": "https://music.youtube.com/watch?v=abc123def45"},
             ) as mock_res:
            r_fb = in_app.play_query("90s rock playlist", "youtube_music")
        mock_res.assert_called_once()
        self.assertEqual(r_fb["url"], "https://music.youtube.com/watch?v=abc123def45")


class TestCompanionMediaTabIntegration(unittest.TestCase):
    def test_companion_server_version_and_allowed_actions(self):
        from core.companion_server import COMPANION_UI_VERSION, ALLOWED_ACTIONS

        self.assertEqual(COMPANION_UI_VERSION, 23)
        self.assertIn("media_control", ALLOWED_ACTIONS)
        self.assertIn("media_refresh", ALLOWED_ACTIONS)
        self.assertIn("cycle_hud_mode", ALLOWED_ACTIONS)
        self.assertIn("cycle_hud_tab", ALLOWED_ACTIONS)

    def test_companion_tabs_use_chat_label_and_keep_hud_id(self):
        from core.game_manager import GameManager
        from core.gui_bridge import GuiBridge

        gm = GameManager.__new__(GameManager)
        gm.data = {"active_profile": "", "profiles": {}}
        gm_tabs = gm.get_companion_tabs("")
        self.assertEqual(gm_tabs[0]["id"], "hud")
        self.assertEqual(gm_tabs[0]["label"], "Chat")

        bridge = GuiBridge.__new__(GuiBridge)
        bridge._get_companion_mode = lambda: "chat"
        chat_tabs = bridge._get_companion_tabs_for_game("")
        self.assertEqual(chat_tabs[0]["id"], "hud")
        self.assertEqual(chat_tabs[0]["label"], "Chat")

        bridge._get_companion_mode = lambda: "ttrpg"
        ttrpg_tabs = bridge._get_companion_tabs_for_game("")
        self.assertEqual(ttrpg_tabs[0]["id"], "hud")
        self.assertEqual(ttrpg_tabs[0]["label"], "Chat")

        preview_tabs = bridge._get_preview_companion_tabs("")
        self.assertEqual(preview_tabs[0]["id"], "hud")
        self.assertEqual(preview_tabs[0]["label"], "Chat")

    def test_companion_snapshot_broadcast_and_media_actions(self):
        from types import SimpleNamespace
        from core.gui_bridge import GuiBridge

        bridge = GuiBridge.__new__(GuiBridge)
        sample_state = {
            "active": True,
            "tab_kind": "video",
            "title": "Test Video",
            "artist": "Test Channel",
            "playback_status": "Playing",
            "service_key": "youtube",
            "volume": 65,
            "source": "in_app",
        }
        bridge.get_hud_media_state = lambda broadcast_if_changed=True: dict(sample_state)
        bridge._build_companion_active_game = lambda: {"mode": "chat", "game_id": "", "is_running": False}
        bridge._get_companion_tabs_for_game = lambda gid: [{"id": "hud", "label": "Chat", "icon": "💬", "widget": "hud", "source": "live_hud"}]
        bridge._companion_server = SimpleNamespace(_preview_module_id="", is_running=True, broadcast=MagicMock())
        bridge.game_mgr = None
        bridge._companion_recent_transcript = []
        bridge._build_companion_tab_data = lambda *a, **kw: {}
        bridge._sanitize_companion_telemetry = lambda *a, **kw: {"telemetry": {}, "flags": {}, "status": "standby"}
        bridge._attach_companion_ed_system_intel = lambda *a, **kw: None
        bridge._get_companion_panel_meta = lambda *a, **kw: {"has_panel": False, "game_id": "", "panel_label": "Bridge"}
        bridge._get_companion_ui_prefs = lambda: {}
        bridge._build_companion_context = lambda: {"mode": "chat"}
        bridge._companion_last_status = {"state": "standby", "message": ""}

        snap = bridge._build_companion_snapshot()
        self.assertEqual(snap["media_state"]["title"], "Test Video")
        self.assertEqual(snap["media_state"]["tab_kind"], "video")

        # _on_engine_event forwards media_state_updated to companion server
        bridge._js_event_queue = MagicMock()
        bridge._ensure_js_dispatcher = lambda: None
        bridge._on_engine_event("media_state_updated", {"state": sample_state})
        bridge._companion_server.broadcast.assert_called_with("media_state_updated", {"state": sample_state})

        # _handle_companion_action media_control routes valid commands and rejects invalid ones
        calls = []
        bridge.hud_media_action = lambda act, pl=None: (calls.append((act, pl)), {"success": True, "state": sample_state})[1]
        self.assertTrue(bridge._handle_companion_action("media_refresh", {})["ok"])
        for cmd, payload, expected_act in [
            ("toggle", {}, "toggle"),
            ("seek_forward", {"seconds": 30}, "seek_forward:30"),
            ("set_volume", {"volume": 120}, "set_volume"),
            ("show_pip", {}, "show_pip"),
            ("show_media_full", {}, "show_media_full"),
            ("exit_media_mode", {}, "exit_media_mode"),
            ("stop", {}, "stop"),
        ]:
            r = bridge._handle_companion_action("media_control", {"command": cmd, **payload})
            self.assertTrue(r["ok"], f"Expected ok for {cmd}")
            self.assertEqual(calls[-1][0], expected_act)
        self.assertEqual(calls[2][1]["volume"], 100)  # clamped

        bad = bridge._handle_companion_action("media_control", {"command": "rm_rf"})
        self.assertFalse(bad["ok"])

    def test_companion_static_assets_wired_for_dynamic_media_tab(self):
        from pathlib import Path

        root = Path(__file__).resolve().parents[1]
        html = (root / "ui" / "static" / "companion.html").read_text(encoding="utf-8")
        js = (root / "ui" / "static" / "companion.js").read_text(encoding="utf-8")
        css = (root / "ui" / "static" / "companion.css").read_text(encoding="utf-8")

        self.assertIn("pane-widget-media", html)
        self.assertIn("companion.css?v=23", html)
        self.assertIn("companion.js?v=23", html)
        self.assertIn("compMediaCycleHudBtn", html)
        self.assertIn("compMediaCycleTabBtn", html)
        self.assertLess(html.index("compMediaCycleHudBtn"), html.index("compMediaCycleTabBtn"))
        self.assertIn("CLIENT_UI_VERSION = 23", js)
        self.assertIn("cycle_hud_mode", js)
        self.assertIn("label: 'Chat'", js)
        self.assertIn("media: 'pane-widget-media'", js)
        self.assertIn("isVideo ? 'Video' : 'Music'", js)
        self.assertIn("media_state_updated", js)
        self.assertIn("cycle_hud_tab", js)
        self.assertIn(".comp-media-card", css)
        self.assertIn(".comp-media-span-2", css)

        overlay_html = (root / "ui" / "static" / "overlay.html").read_text(encoding="utf-8")
        self.assertIn("hudMediaSeekBackBtn", overlay_html)
        self.assertIn("hudMediaSeekFwdBtn", overlay_html)
        self.assertIn("hud-media-controls-row", overlay_html)
        rows = overlay_html.split('class="hud-media-controls-row"')
        self.assertGreaterEqual(len(rows), 3)
        row1, row2 = rows[1], rows[2]
        self.assertIn("hudMediaPrevBtn", row1)
        self.assertIn("hudMediaPlayPauseBtn", row1)
        self.assertIn("hudMediaNextBtn", row1)
        self.assertIn("hudMediaLikeBtn", row1)
        self.assertIn("👍 Like", row1)
        self.assertIn("hudMediaStopBtn", row1)
        self.assertLess(row1.index("hudMediaNextBtn"), row1.index("hudMediaLikeBtn"))
        self.assertLess(row1.index("hudMediaLikeBtn"), row1.index("hudMediaStopBtn"))
        self.assertIn("hudMediaSeekBackBtn", row2)
        self.assertIn("hudMediaSeekFwdBtn", row2)
        self.assertIn("hudMediaPipBtn", row2)
        self.assertIn("hudMediaFullBtn", row2)

    def test_async_coro_safe_from_running_loop_and_cycle_hud_tab_action(self):
        import asyncio
        from core.gui_bridge import GuiBridge

        bridge = GuiBridge.__new__(GuiBridge)
        bridge._loop = None

        async def _sample():
            return 42

        async def _inside_loop():
            return bridge._run_async_coro(_sample(), timeout=3.0)

        self.assertEqual(asyncio.run(_inside_loop()), 42)

        emitted = []
        bridge._on_engine_event = lambda ev, pl: emitted.append((ev, pl))
        bridge.cycle_hud_mode = lambda: "max"
        rm = bridge._handle_companion_action("cycle_hud_mode", {})
        self.assertTrue(rm["ok"])
        self.assertEqual(rm["mode"], "max")
        r = bridge._handle_companion_action("cycle_hud_tab", {})
        self.assertTrue(r["ok"])
        self.assertEqual(emitted, [("hud_cycle_tab", {})])

    def test_volume_guard_and_next_prev_smtc_fallback(self):
        settings = copy.deepcopy(DEFAULT_SETTINGS)
        in_app = InAppMediaService(settings=settings)
        js_calls = []
        in_app._eval_js = lambda script, timeout=3.0: (js_calls.append(script), False)[1]
        in_app._active = True
        in_app._active_service = "youtube_music"

        # set_volume marks _user_set_volume and installs volume lock guard + movie_player sync
        self.assertEqual(in_app.set_volume(35), 35)
        self.assertTrue(in_app._user_set_volume)
        self.assertTrue(any("__solenethMediaVol" in s and "__solenethVolGuardInstalled" in s and "setVolume" in s for s in js_calls))

        # next / previous return False when no button found (so SMTC/media-key fallback triggers)
        ok_next, _ = in_app.control("next")
        ok_prev, _ = in_app.control("previous")
        self.assertFalse(ok_next)
        self.assertFalse(ok_prev)

        # next returns True when click succeeds
        in_app._eval_js = lambda script, timeout=3.0: True
        with patch("time.sleep"), patch.object(in_app, "_emit_state"):
            ok_next_hit, _ = in_app.control("next")
        self.assertTrue(ok_next_hit)

        # Full Media Mode: when DOM click does not advance the track, falls back to #movie_player.nextVideo()
        scripts = []
        responses = iter([
            '{"title": "Song A", "url": "https://music.youtube.com/watch?v=1", "time": 20}',  # before
            '{"clicked": true, "method": "dom_visible:.next-button"}',  # click
            '{"title": "Song A", "url": "https://music.youtube.com/watch?v=1", "time": 20}',  # unchanged after click
            '{"clicked": true, "method": "movie_player.nextVideo"}',  # api fallback
        ])
        def _seq_eval(script, timeout=3.0):
            scripts.append(script)
            try:
                return next(responses)
            except StopIteration:
                return None

        in_app._media_submode = "full"
        in_app._eval_js = _seq_eval
        with patch("time.sleep"), patch.object(in_app, "_emit_state"):
            ok_fb, _ = in_app.control("next")
        self.assertTrue(ok_fb)
        self.assertTrue(any("nextVideo" in s for s in scripts))

    def test_tray_menu_includes_media_mode_and_set_mode_is_tray_safe(self):
        from pathlib import Path
        from core.gui_bridge import GuiBridge

        root = Path(__file__).resolve().parents[1]
        tray_src = (root / "ui" / "tray.py").read_text(encoding="utf-8")
        self.assertIn('pystray.MenuItem("Media Mode (Player / Hub)"', tray_src)
        self.assertIn('on_set_hud_mode("media")', tray_src)

        bridge = GuiBridge.__new__(GuiBridge)
        bridge._current_hud_mode = "normal"
        bridge._overlay_visible = False
        bridge._overlay_window = None
        bridge._hud_bridge = None
        bridge._config_lock = __import__("threading").RLock()
        bridge._config = {"ui": {"hud_mode": "normal"}, "hud_mode": "normal"}
        bridge._config_path = ""
        bridge.on_hud_mode_changed = lambda m: None
        bridge._on_engine_event = lambda ev, payload: None
        fake_in_app = MagicMock()
        fake_in_app.has_media_session.return_value = False
        fake_in_app._hub_view = False
        fake_in_app._media_submode = "pip"
        bridge._get_in_app_media_service = lambda: fake_in_app

        res = bridge.set_mode("media", persist=True)
        self.assertTrue(res["success"])
        self.assertEqual(res["mode"], "media")
        self.assertTrue(fake_in_app._hub_view)
        self.assertEqual(fake_in_app._media_submode, "full")
        # Startup HUD tier must NOT be overwritten by "media"
        self.assertEqual(bridge._config["ui"]["hud_mode"], "normal")
        self.assertEqual(bridge._pre_media_hud_mode, "normal")


class TestGameAgnosticCrewMediaRouting(unittest.TestCase):
    def _make_gm(self):
        from core.game_manager import GameManager

        gm = GameManager.__new__(GameManager)
        gm._lock = __import__("threading").RLock()
        gm._save_profiles = lambda *a, **kw: None
        gm.data = {
            "active_profile": "crimson_desert",
            "profiles": {
                "crimson_desert": {
                    "display_name": "Crimson Desert",
                    "character_roster_enabled": True,
                    "confirmation_level": "verbose",
                    "character_roster": [
                        {
                            "id": "leader",
                            "name": "Kliff",
                            "position": "First Officer",
                            "voice": "Charon",
                            "accent": "british",
                            "voice_pace": "natural",
                            "triggers": ["route", "strategy"],
                            "is_primary": True,
                            "enabled": True,
                        },
                        {
                            "id": "bard",
                            "name": "Lyra",
                            "position": "Camp Bard",
                            "voice": "Aoede",
                            "accent": "irish",
                            "voice_pace": "brisk",
                            "triggers": ["music", "lore"],
                            "is_primary": False,
                            "enabled": True,
                        },
                        {
                            "id": "scout",
                            "name": "Oongka",
                            "position": "Tactical Scout",
                            "voice": "Fenrir",
                            "accent": "default",
                            "voice_pace": "natural",
                            "triggers": ["combat"],
                            "is_primary": False,
                            "enabled": True,
                        },
                    ],
                }
            },
        }
        return gm

    def test_handles_media_persistence_and_resolution_priority(self):
        gm = self._make_gm()

        # Automatic role/trigger routing picks Lyra (music / Camp Bard) without explicit toggle
        auto_member = gm.resolve_media_crew_member("crimson_desert")
        self.assertEqual(auto_member["id"], "bard")

        # Direct addressing overrides automatic routing
        addressed = gm.resolve_media_crew_member("crimson_desert", user_text="Oongka, pause the music")
        self.assertEqual(addressed["id"], "scout")

        # Assigning handles_media explicitly moves priority to Oongka and keeps single-assignee invariant
        r1 = gm.save_character_roster_member("crimson_desert", {
            "id": "scout",
            "name": "Oongka",
            "position": "Tactical Scout",
            "voice": "Fenrir",
            "handles_media": True,
        })
        self.assertTrue(r1["success"])
        self.assertEqual(gm.resolve_media_crew_member("crimson_desert")["id"], "scout")

        # Directive reflects [MUSIC/MEDIA] tag and routing rule
        directive = gm.build_character_roster_directive("crimson_desert")
        self.assertIn("[MUSIC/MEDIA]", directive)
        self.assertIn("[scout] Oongka handles cabin/companion media", directive)

        # Switching handles_media to Kliff clears Oongka
        gm.save_character_roster_member("crimson_desert", {
            "id": "leader",
            "name": "Kliff",
            "position": "First Officer",
            "voice": "Charon",
            "is_primary": True,
            "handles_media": True,
        })
        roster_map = {m["id"]: m for m in gm.get_character_roster("crimson_desert")}
        self.assertTrue(roster_map["leader"]["handles_media"])
        self.assertFalse(roster_map["scout"]["handles_media"])

        # Clearing handles_media reverts to automatic role routing (Lyra)
        gm.save_character_roster_member("crimson_desert", {
            "id": "leader",
            "name": "Kliff",
            "position": "First Officer",
            "voice": "Charon",
            "is_primary": True,
            "handles_media": False,
        })
        self.assertEqual(gm.resolve_media_crew_member("crimson_desert")["id"], "bard")

        # Removing music/bard keywords falls back to primary (Kliff)
        gm.data["profiles"]["crimson_desert"]["character_roster"][1]["position"] = "Scholar"
        gm.data["profiles"]["crimson_desert"]["character_roster"][1]["triggers"] = ["lore"]
        self.assertEqual(gm.resolve_media_crew_member("crimson_desert")["id"], "leader")

        # Disabled roster returns None
        gm.data["profiles"]["crimson_desert"]["character_roster_enabled"] = False
        self.assertIsNone(gm.resolve_media_crew_member("crimson_desert"))

    def test_engine_routes_fast_path_media_feedback_to_crew_and_respects_silent(self):
        import asyncio
        from types import SimpleNamespace
        from core.engine import SolenethEngine

        gm = self._make_gm()
        eng = SolenethEngine.__new__(SolenethEngine)
        eng.game_mgr = gm
        eng.is_effective_game_mode_active = lambda: True
        eng.audio = None
        eng._is_speaking = False
        events = []
        spoken = []
        eng.notify = lambda ev, pl: events.append((ev, pl))

        async def _fake_speak(text, voice_name=None, tts_model=None, client=None, voice_accent=None, voice_pace=None, **kw):
            spoken.append((text, voice_name, voice_accent, voice_pace))

        eng._speak_feedback = _fake_speak

        intercept = SimpleNamespace(action_type="media_pause", user_message="⏸️ Paused.", tts_message="Paused.")
        asyncio.run(eng._emit_and_speak_media_intercept(intercept, user_speech="pause the music"))
        self.assertEqual(events[-1][1]["speaker_name"], "Lyra")
        self.assertEqual(events[-1][1]["source"], "game_crew")
        self.assertEqual(spoken[-1], ("Paused.", "Aoede", "irish", "brisk"))

        # Silent confirmation level suppresses non-query media ack, still speaks media_query
        gm.data["profiles"]["crimson_desert"]["confirmation_level"] = "silent"
        spoken.clear()
        asyncio.run(eng._emit_and_speak_media_intercept(intercept, user_speech="pause the music"))
        self.assertEqual(spoken, [])

        q_int = SimpleNamespace(action_type="media_query", user_message="🎵 Song", tts_message="This is Song.")
        asyncio.run(eng._emit_and_speak_media_intercept(q_int, user_speech="what song is this"))
        self.assertEqual(len(spoken), 1)
        self.assertEqual(spoken[0][1], "Aoede")

        # Outside Game Mode falls back to Soleneth system event & default voice
        eng.is_effective_game_mode_active = lambda: False
        events.clear()
        spoken.clear()
        asyncio.run(eng._emit_and_speak_media_intercept(intercept, user_speech="pause the music", default_voice="Achernar"))
        self.assertEqual(events[-1][1]["source"], "system")
        self.assertEqual(spoken[-1][1], "Achernar")

    def test_roster_modal_static_ui_includes_handles_media_toggle(self):
        from pathlib import Path

        root = Path(__file__).resolve().parents[1]
        index_html = (root / "ui" / "static" / "index.html").read_text(encoding="utf-8")
        games_js = (root / "ui" / "static" / "games_tab.js").read_text(encoding="utf-8")
        self.assertIn("chk-roster-char-media", index_html)
        self.assertIn("Handles Music / Media", index_html)
        self.assertIn("handles_media", games_js)
        self.assertIn("chk-roster-char-media", games_js)


if __name__ == "__main__":
    unittest.main()
