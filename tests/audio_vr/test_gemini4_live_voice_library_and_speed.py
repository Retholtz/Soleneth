import math
import os
import struct
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from google.genai import types

from core.api_telemetry import calculate_api_cost_usd, get_model_pricing_per_million
from core.audio_stream import AudioPipeline
from core.config_manager import normalize_voice_pace, sync_config_schema
from core.engine import (
    VOICE_PACE_DIRECTIVES,
    SolenethEngine,
    apply_pace_directive,
    is_default_voice_accent,
    parse_ttrpg_voice_segments,
)
from core.ttrpg_service import TTRPGService
from core.voice_catalog import (
    STUDIO_CLASSIC_RAW,
    get_voice_catalog,
    normalize_voice_record,
    read_wav_pcm_24k,
    resolve_voice_language_code,
    sanitize_preview_filename,
    write_wav_pcm_24k_atomic,
)


def _make_sine_pcm_24k(freq_hz: float, duration_s: float, amp: int = 12000, sr: int = 24000) -> bytes:
    n = int(sr * duration_s)
    samples = [int(amp * math.sin(2.0 * math.pi * freq_hz * (i / sr))) for i in range(n)]
    return struct.pack(f"<{n}h", *samples)


def _estimate_zero_crossing_freq(pcm_bytes: bytes, sr: int = 24000) -> float:
    count = len(pcm_bytes) // 2
    if count < 100:
        return 0.0
    vals = struct.unpack(f"<{count}h", pcm_bytes[: count * 2])
    # Trim edges by 10% to avoid fade/window artifacts
    lo = count // 10
    hi = count - lo
    vals = vals[lo:hi]
    crossings = 0
    for i in range(1, len(vals)):
        if vals[i - 1] <= 0 and vals[i] > 0:
            crossings += 1
    dur = len(vals) / float(sr)
    return crossings / dur if dur > 0 else 0.0


class TestGemini4LiveVoiceLibraryAndSpeed(unittest.TestCase):
    def test_config_migration_to_gemini4_live_and_voice_pace(self):
        migrated = sync_config_schema({
            "primary_model_endpoint": "gemini-3.8-live",
            "tier1_fast_model": "gemini-3.8-live",
            "tts_endpoint": "edge_neural",
            "tts_model_endpoint": "gemini-3.8-flash-tts",
            "tts_voice": "en-US-AriaNeural",
            "tts_pace": "brisk",
            "voice_accent": "Voice Default (Native)",
            "api": {
                "model_id": "models/gemini-3.8-live",
                "live_model_id": "gemini-3.8-live",
                "tts_endpoint": "sapi5",
                "tts_model_id": "gemini-2.5-flash-preview-tts",
                "voice_name": "Microsoft Zira Desktop",
                "voice_accent": "Voice Default (Native)",
            },
        })
        self.assertEqual(migrated["primary_model_endpoint"], "gemini-live-1")
        self.assertEqual(migrated["tier1_fast_model"], "gemini-live-1")
        self.assertEqual(migrated["api"]["model_id"], "gemini-live-1")
        self.assertEqual(migrated["api"]["live_model_id"], "gemini-live-1")

        # Legacy TTS endpoints & non-Gemini voices cleanly normalized
        self.assertEqual(migrated["tts_endpoint"], "gemini_live")
        self.assertEqual(migrated["tts_model_endpoint"], "gemini_live")
        self.assertEqual(migrated["api"]["tts_endpoint"], "gemini_live")
        self.assertEqual(migrated["api"]["tts_model_id"], "gemini_live")
        self.assertEqual(migrated["tts_voice"], "Achernar")
        self.assertEqual(migrated["api"]["voice_name"], "Achernar")

        # Server-side voice_pace persisted across top-level & api
        self.assertEqual(migrated["voice_pace"], "brisk")
        self.assertEqual(migrated["api"]["voice_pace"], "brisk")
        self.assertEqual(migrated["voice_accent"], "default")
        self.assertEqual(migrated["api"]["voice_accent"], "default")
        self.assertIsInstance(migrated["voice_favorites"], list)

        # Normalization of numeric legacy values, aliases, & invalid inputs
        self.assertEqual(normalize_voice_pace(0.80), "relaxed")
        self.assertEqual(normalize_voice_pace(1.00), "natural")
        self.assertEqual(normalize_voice_pace(1.20), "brisk")
        self.assertEqual(normalize_voice_pace(1.45), "rapid")
        self.assertEqual(normalize_voice_pace("measured"), "relaxed")
        self.assertEqual(normalize_voice_pace("fast"), "brisk")
        self.assertEqual(normalize_voice_pace("invalid"), "natural")

    def test_gemini4_live_pricing_and_thinking_billing(self):
        self.assertEqual(get_model_pricing_per_million("gemini-live-1"), (3.00, 0.30, 12.00))
        self.assertEqual(get_model_pricing_per_million("gemini-helium"), (1.50, 0.075, 7.50))
        cost = calculate_api_cost_usd(
            model_name="gemini-live-1",
            prompt_token_count=1_000_000,
            cached_content_token_count=0,
            candidates_token_count=500_000,
            thoughts_token_count=500_000,
        )
        # 1M uncached input ($3.00) + (500k output + 500k thoughts) * $12.00 = $15.00
        self.assertAlmostEqual(cost, 15.00, places=4)

    def test_live_and_tts_configs_gemini4_rules(self):
        engine = MagicMock(spec=SolenethEngine)
        engine.config_getter = lambda: {
            "primary_model_endpoint": "gemini-3.8-live",
            "api": {
                "live_model_id": "gemini-3.8-live",
                "voice_name": "Sulafat",
                "voice_accent": "Voice Default (Native)",
            },
        }
        engine.session_manager = None
        engine.user_memory = None
        engine.tool_dispatcher = None
        engine.mcp_manager = None
        engine._resolve_live_model_id = SolenethEngine._resolve_live_model_id.__get__(engine, SolenethEngine)
        engine._build_live_thinking_config = SolenethEngine._build_live_thinking_config
        engine._build_live_config = SolenethEngine._build_live_config.__get__(engine, SolenethEngine)
        engine._build_gemini_live_tts_config = SolenethEngine._build_gemini_live_tts_config.__get__(engine, SolenethEngine)
        engine.get_voice_pace = SolenethEngine.get_voice_pace.__get__(engine, SolenethEngine)
        engine._resolve_active_game_primary_pace = lambda: None
        engine._filter_tools_for_workspace = lambda decls: decls
        engine._resolve_active_game_primary_voice = lambda: (None, None)
        engine._build_system_instruction = lambda: "System"

        # Verify exact server-side VOICE_PACE_DIRECTIVES and TTS cache key differentiation
        self.assertEqual(VOICE_PACE_DIRECTIVES["relaxed"], "Speak at a relaxed, unhurried pace with clear, natural pauses.")
        self.assertEqual(VOICE_PACE_DIRECTIVES["natural"], "")
        self.assertEqual(VOICE_PACE_DIRECTIVES["brisk"], "Speak at a brisk, energetic pace with concise phrasing and brief pauses.")
        self.assertEqual(VOICE_PACE_DIRECTIVES["rapid"], "Speak rapidly and efficiently like cockpit radio comms, keeping pauses minimal.")

        self.assertTrue(is_default_voice_accent("default"))
        self.assertTrue(is_default_voice_accent("Voice Default (Native)"))
        self.assertFalse(is_default_voice_accent("British"))

        with patch("core.voice_catalog.resolve_voice_language_code", return_value="en-GB"):
            cache_key, live_model, tts_cfg = engine._build_gemini_live_tts_config(
                voice_name="en-gb-advisor-1",
                voice_accent="Voice Default (Native)",
                tts_pace="natural",
            )
            self.assertEqual(live_model, "gemini-live-1")
            self.assertEqual(tts_cfg.thinking_config.thinking_level, types.ThinkingLevel.MINIMAL)
            self.assertIsNone(tts_cfg.enable_affective_dialog)
            self.assertEqual(tts_cfg.speech_config.language_code, "en-GB")
            nat_txt = tts_cfg.system_instruction.parts[0].text
            self.assertNotIn("relaxed, unhurried", nat_txt)

            # Non-natural pace injects exact directive & produces distinct _tts_live_cache key
            brisk_key, _, brisk_cfg = engine._build_gemini_live_tts_config(
                voice_name="en-gb-advisor-1",
                voice_accent="Voice Default (Native)",
                tts_pace="brisk",
            )
            self.assertNotEqual(cache_key, brisk_key)
            self.assertIn(VOICE_PACE_DIRECTIVES["brisk"], brisk_cfg.system_instruction.parts[0].text)

            # Now test explicit accent override beats native catalog language code when mapped
            _, _, accent_cfg = engine._build_gemini_live_tts_config(
                voice_name="Sulafat",
                voice_accent="Australian",
                tts_pace="rapid",
            )
            self.assertEqual(accent_cfg.speech_config.language_code, "en-AU")
            acc_txt = accent_cfg.system_instruction.parts[0].text
            self.assertIn("Australian", acc_txt)
            self.assertIn(VOICE_PACE_DIRECTIVES["rapid"], acc_txt)

        live_cfg = engine._build_live_config(use_resumption=False)
        self.assertEqual(live_cfg.thinking_config.thinking_level, types.ThinkingLevel.MINIMAL)
        self.assertIsNone(live_cfg.enable_affective_dialog)
        # Never pass proactivity=ProactivityConfig(proactive_audio=False)
        self.assertIsNone(live_cfg.proactivity)

        # Ensure zero non-comment occurrences of scheduling="SILENT" in core/engine.py
        code_lines = [
            ln for ln in Path("core/engine.py").read_text(encoding="utf-8").splitlines()
            if not ln.lstrip().startswith("#")
        ]
        code_body = "\n".join(code_lines)
        self.assertNotIn('scheduling="SILENT"', code_body)
        self.assertNotIn("scheduling='SILENT'", code_body)

    def test_graceful_tts_failure_uses_chime_and_text_no_sapi5(self):
        events = []
        engine = MagicMock(spec=SolenethEngine)
        engine.notify = lambda etype, data: events.append((etype, data))
        engine._handle_tts_failure = SolenethEngine._handle_tts_failure.__get__(engine, SolenethEngine)

        with patch("core.engine.play_chime_async") as mock_chime:
            engine._handle_tts_failure("Engines online.", err=RuntimeError("WS timeout"), emit_chat_fallback=True)
            mock_chime.assert_called_once_with("working")

        self.assertTrue(any(et == "chat_event" and payload.get("source") == "tts_fallback" for et, payload in events))
        self.assertTrue(any(et == "status" and payload.get("state") == "tts_fallback" for et, payload in events))
        engine_src = Path("core/engine.py").read_text(encoding="utf-8")
        self.assertNotIn("SAPI.SpVoice", engine_src)

    def test_voice_catalog_pagination_cache_and_preview_wav(self):
        page1 = SimpleNamespace(
            voices=[
                SimpleNamespace(
                    id="en-gb-advisor-1",
                    display_name="Authoritative Advisor 1",
                    language_code="en-GB",
                    gender="male",
                    pitch="low",
                    persona="Authoritative Advisor",
                    context="Conversational, Tutor",
                    description="Measured British advisor.",
                ),
                SimpleNamespace(
                    id="sulafat",
                    display_name="Sulafat",
                    language_code="en-US",
                    gender="female",
                    pitch="medium",
                    persona="Warm",
                    context="Conversational",
                    description="Warm studio voice.",
                ),
            ],
            next_page_token="tok_2",
        )
        page2 = SimpleNamespace(
            voices=[
                SimpleNamespace(
                    id="ja-jp-narrator-1",
                    display_name="Tokyo Narrator 1",
                    language_code="ja-JP",
                    gender="female",
                    pitch="medium-high",
                    persona="Calm",
                    context="Audiobook",
                    description="Calm Japanese narrator.",
                )
            ],
            next_page_token=None,
        )
        mock_client = MagicMock(spec=["voices"])
        mock_client.voices.list.side_effect = [page1, page2]

        with tempfile.TemporaryDirectory() as tmpdir:
            cache_file = os.path.join(tmpdir, "voice_catalog_cache.json")
            res = get_voice_catalog(client=mock_client, force_refresh=True, cache_path=cache_file)
            self.assertEqual(mock_client.voices.list.call_count, 2)
            voices = res["voices"]
            # 2 extra voices + 30 Studio Classics merged cleanly
            self.assertEqual(len(voices), 2 + len(STUDIO_CLASSIC_RAW))
            self.assertTrue(os.path.isfile(cache_file))

            # Second call hits disk cache (no API calls)
            mock_client.voices.list.reset_mock()
            cached = get_voice_catalog(client=mock_client, force_refresh=False, cache_path=cache_file)
            self.assertEqual(mock_client.voices.list.call_count, 0)
            self.assertEqual(len(cached["voices"]), len(voices))

            # Preview WAV caching sanitize & roundtrip
            stem = sanitize_preview_filename("en-gb-advisor-1 / Custom?")
            self.assertNotIn("/", stem)
            wav_path = os.path.join(tmpdir, f"{stem}.wav")
            pcm_in = _make_sine_pcm_24k(440.0, 0.25)
            self.assertTrue(write_wav_pcm_24k_atomic(wav_path, pcm_in))
            pcm_out = read_wav_pcm_24k(wav_path)
            self.assertEqual(pcm_out, pcm_in)

        # Normalization checks Studio Classic tagging
        norm = normalize_voice_record({"id": "achernar", "display_name": "Achernar"})
        self.assertTrue(norm["is_studio_classic"])
        self.assertEqual(norm["id"], "Achernar")
        with patch("core.voice_catalog._MEMORY_CATALOG", {"updated_at": time.time(), "voices": voices}):
            self.assertEqual(resolve_voice_language_code("en-gb-advisor-1"), "en-GB")

    def test_live_hot_context_update_and_preview_cache_bypass(self):
        import asyncio
        from unittest.mock import AsyncMock
        from core.connection_manager import ConnectionState

        engine = MagicMock(spec=SolenethEngine)
        engine.config_getter = lambda: {"voice_pace": "natural", "api": {"voice_accent": "British"}}
        engine._base_system_instruction = "Base assistant prompt."
        engine._active_voice_pace = "natural"
        engine._session_resumption_handle = "keep_handle_intact"
        engine.conn_mgr = SimpleNamespace(state=ConnectionState.CONNECTED)
        mock_sess = MagicMock()
        mock_sess.send_context_update = AsyncMock()
        engine.session = mock_sess
        engine._resolve_active_game_primary_voice = lambda: (None, None)
        engine._resolve_active_game_primary_pace = lambda: None
        engine.get_voice_pace = SolenethEngine.get_voice_pace.__get__(engine, SolenethEngine)
        engine._build_system_instruction = lambda: apply_pace_directive("Base assistant prompt.", engine.get_voice_pace())
        engine._push_live_voice_pace_update = SolenethEngine._push_live_voice_pace_update.__get__(engine, SolenethEngine)
        engine.update_voice_pace_directive = SolenethEngine.update_voice_pace_directive.__get__(engine, SolenethEngine)

        async def _run_hot_update():
            engine.update_voice_pace_directive("rapid")
            await asyncio.sleep(0)

        asyncio.run(_run_hot_update())
        mock_sess.send_context_update.assert_awaited_once()
        sent_inst = mock_sess.send_context_update.call_args.kwargs["system_instruction"]
        self.assertIn(VOICE_PACE_DIRECTIVES["rapid"], sent_inst)
        self.assertIn("British", sent_inst)
        # Updating voice_pace MUST NOT disconnect or wipe resumption handle
        self.assertEqual(engine._session_resumption_handle, "keep_handle_intact")

        # Verify preview_tts_voice skips default WAV disk cache when pace != 'natural'
        engine.cancel_tts_preview = MagicMock()
        engine.notify = MagicMock()
        engine.is_running = False
        engine.audio = None
        engine._kill_playback_flag = False
        engine.client = MagicMock()
        engine.genai_client = engine.client
        engine._preview_stop_event = None
        engine._preview_tts_task = None
        fake_pcm = _make_sine_pcm_24k(440.0, 0.1)

        async def _fake_stream(**kwargs):
            kwargs["on_pcm_chunk"](fake_pcm)

        engine._stream_synthesize_speech = AsyncMock(side_effect=_fake_stream)
        engine.preview_tts_voice = SolenethEngine.preview_tts_voice.__get__(engine, SolenethEngine)

        with patch("core.voice_catalog.get_cached_preview_wav_path", return_value="C:/fake/Achernar.wav") as mock_path, \
             patch("core.voice_catalog.read_wav_pcm_24k", return_value=fake_pcm) as mock_read, \
             patch("sounddevice.stop"), patch("sounddevice.play"):
            # 1) Non-natural pace -> bypass WAV cache and synthesize with voice_pace='brisk'
            res_brisk = asyncio.run(engine.preview_tts_voice("Achernar", accent="default", voice_pace="brisk"))
            self.assertTrue(res_brisk["success"])
            self.assertEqual(res_brisk["voice_pace"], "brisk")
            mock_path.assert_not_called()
            mock_read.assert_not_called()
            self.assertEqual(engine._stream_synthesize_speech.call_args.kwargs["voice_pace"], "brisk")

            # 2) Default accent + natural pace -> uses WAV cache
            res_nat = asyncio.run(engine.preview_tts_voice("Achernar", accent="default", voice_pace="natural"))
            self.assertTrue(res_nat["success"])
            mock_path.assert_called_once_with("Achernar")
            mock_read.assert_called_once()

    def test_native_1x_playback_no_wsola_and_prebuffer(self):
        # Desktop ring buffer maintains ~100 ms initial jitter pre-roll (4800 bytes at 24 kHz 16-bit mono)
        with patch("core.audio_stream.sd.query_devices", return_value={"name": "Fake", "default_samplerate": 24000}):
            pipe = AudioPipeline()
        self.assertEqual(pipe._prebuffer_bytes, 4800)

        # Runtime engine & companion JS must NOT perform WSOLA or playbackRate warping
        engine_src = Path("core/engine.py").read_text(encoding="utf-8")
        self.assertNotIn("StreamingWSOLAScaler", engine_src)

        companion_js = Path("ui/static/companion.js").read_text(encoding="utf-8")
        self.assertNotIn("applyBrowserPlaybackRate", companion_js)
        self.assertNotIn("playbackRate.value", companion_js)

        # UI contains 4-stop stepped Voice Pace slider in both Settings & Character Roster modal
        html = Path("ui/static/index.html").read_text(encoding="utf-8")
        self.assertIn('id="input-tts-speed" min="0" max="3" step="1"', html)
        self.assertIn('id="input-roster-char-pace" min="0" max="3" step="1"', html)

    def test_companion_ui_prefs_and_native_1x_speed(self):
        import threading
        from core.gui_bridge import GuiBridge

        bridge = MagicMock(spec=GuiBridge)
        bridge._config_lock = threading.RLock()
        bridge._config = {"voice_pace": "brisk", "api": {"voice_pace": "brisk"}}
        bridge._get_companion_ui_prefs = GuiBridge._get_companion_ui_prefs.__get__(bridge, GuiBridge)
        prefs = bridge._get_companion_ui_prefs()
        self.assertAlmostEqual(prefs["playback_speed"], 1.0, places=2)
        self.assertEqual(prefs["voice_pace"], "brisk")

    def test_ttrpg_dm_and_npc_multi_voice_storage_and_segmentation(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            svc = TTRPGService(data_dir=tmpdir)
            res = svc.create_campaign(
                title="Voice Cast Test",
                dm_voice="en-gb-narrator-1",
                dm_accent="British",
                npc_voices=[
                    {"name": "Barkeep", "voice": "Algenib", "accent": "Cockney"},
                    {"name": "Mira", "voice": "Aoede", "accent": "default"},
                ],
            )
            cid = res["campaign"]["id"]
            voices_res = svc.get_campaign_voices(cid)
            self.assertEqual(voices_res["campaign_id"], cid)
            self.assertEqual(voices_res["dm_voice"], "en-gb-narrator-1")
            self.assertEqual(voices_res["dm_accent"], "British")
            self.assertEqual(len(voices_res["npc_voices"]), 2)

            prompt = svc.build_gm_context_prompt()
            self.assertIn("MULTI-VOICE NPC NARRATION TAGS", prompt)
            self.assertIn("Barkeep", prompt)
            self.assertIn("Mira", prompt)

        segs = parse_ttrpg_voice_segments(
            "[DM] The tavern door creaks open.\n[NPC:Barkeep] \"What'll it be, traveler?\"\n[NPC:Mira] \"Stay sharp.\""
        )
        self.assertEqual(len(segs), 3)
        self.assertEqual(segs[0][0], "DM")
        self.assertIn("tavern door", segs[0][1])
        self.assertEqual(segs[1][0], "NPC:Barkeep")
        self.assertEqual(segs[2][0], "NPC:Mira")

    def test_audio_device_enumeration_skips_portaudio_reinit_during_active_pipeline(self):
        import core.audio_stream as audio_mod

        fake_win = {"fingerprint": ("fp_1",), "inputs": [], "outputs": []}
        fake_win_changed = {"fingerprint": ("fp_2",), "inputs": [], "outputs": []}
        running_pipe = SimpleNamespace(_running=True)

        with patch.object(audio_mod, "_query_windows_system_sound_devices", side_effect=[fake_win, fake_win_changed]), \
             patch.object(audio_mod, "_reinitialize_portaudio") as mock_reinit, \
             patch.object(audio_mod.sd, "query_devices", return_value=[]), \
             patch.object(audio_mod.sd, "query_hostapis", return_value=[]), \
             patch.object(audio_mod, "_active_pipelines", [running_pipe]), \
             patch.object(audio_mod, "_last_win_audio_fingerprint", ("fp_1",)):
            # 1. Fingerprint unchanged + active running pipeline -> MUST NOT reinitialize PortAudio
            audio_mod.get_available_audio_devices(force_refresh=True)
            mock_reinit.assert_not_called()

            # 2. Windows audio fingerprint changed (e.g., headset plugged in) -> MUST reinitialize PortAudio
            audio_mod.get_available_audio_devices(force_refresh=False)
            mock_reinit.assert_called_once()

    def test_companion_pwa_manifest_icons_and_sw(self):
        import asyncio
        import json
        from core.companion_server import CompanionServer

        srv = CompanionServer(
            snapshot_provider=lambda: {},
            action_handler=lambda *a: {},
            pin="123456",
            session_token="tok",
        )
        manifest_resp = asyncio.run(srv._handle_manifest(MagicMock()))
        manifest = json.loads(manifest_resp.text)
        self.assertEqual(manifest.get("id"), "/companion")
        self.assertEqual(manifest.get("start_url"), "/companion")
        icons = manifest.get("icons") or []
        sizes_purposes = {(i.get("sizes"), i.get("purpose"), i.get("src")) for i in icons}
        self.assertIn(("192x192", "any", "/companion/icon-192.png"), sizes_purposes)
        self.assertIn(("192x192", "maskable", "/companion/icon-192.png"), sizes_purposes)
        self.assertIn(("512x512", "any", "/companion/icon-512.png"), sizes_purposes)
        self.assertIn(("512x512", "maskable", "/companion/icon-512.png"), sizes_purposes)

        for sz in (192, 512):
            png = srv._render_square_icon_png(sz)
            self.assertIsNotNone(png)
            self.assertEqual(png[:8], b"\x89PNG\r\n\x1a\n")
            w, h = struct.unpack(">II", png[16:24])
            self.assertEqual((w, h), (sz, sz))

        sw_resp = asyncio.run(srv._handle_service_worker(MagicMock()))
        self.assertEqual(sw_resp.headers.get("Service-Worker-Allowed"), "/companion")
        self.assertIn("fetch", sw_resp.text)

    def test_economy_mode_closes_live_ws_and_routes_tts_to_flash_lite_rest(self):
        import asyncio
        import io
        import queue
        import wave
        from unittest.mock import AsyncMock

        eng = MagicMock(spec=SolenethEngine)
        eng.is_running = True
        eng._active_pipeline_mode = "live"
        eng._desired_pipeline_mode = MagicMock(return_value="modular")
        eng._text_queue = queue.Queue()
        eng._loop = SimpleNamespace(is_running=lambda: True, call_soon_threadsafe=lambda fn, *a: fn(*a))
        eng._pipeline_switch_requested = False

        # 1. Switching live -> modular must NOT enqueue empty wakeup sentinel into _text_queue
        switched = SolenethEngine.request_pipeline_sync(eng, reason="Game Mode Enabled")
        self.assertTrue(switched)
        self.assertTrue(eng._pipeline_switch_requested)
        self.assertTrue(eng._text_queue.empty())

        # 2. _prewarm_tts_live_session is a no-op when Economy Mode is active
        eng.is_game_economy_mode_active = MagicMock(return_value=True)
        fake_cli = MagicMock()
        fake_cli.aio.live.connect = MagicMock()
        asyncio.run(SolenethEngine._prewarm_tts_live_session(eng, fake_cli, "Sulafat", "British"))
        fake_cli.aio.live.connect.assert_not_called()

        # 3. _stream_synthesize_speech_unlocked uses gemini-3.8-flash-lite-tts and strips WAV RIFF header
        raw_pcm = _make_sine_pcm_24k(440.0, 0.05)
        wav_buf = io.BytesIO()
        with wave.open(wav_buf, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(24000)
            wf.writeframes(raw_pcm)
        wav_bytes = wav_buf.getvalue()

        fake_resp = SimpleNamespace(
            candidates=[
                SimpleNamespace(
                    content=SimpleNamespace(
                        parts=[SimpleNamespace(inline_data=SimpleNamespace(data=wav_bytes, mime_type="audio/wav"))]
                    )
                )
            ]
        )
        fake_cli.aio.models.generate_content = AsyncMock(return_value=fake_resp)

        eng._kill_playback_flag = False
        eng.get_voice_pace = MagicMock(return_value="brisk")
        eng._resolve_active_feature_tag = SolenethEngine._resolve_active_feature_tag.__get__(eng, SolenethEngine)
        eng._extract_pcm_24k_from_audio_bytes = SolenethEngine._extract_pcm_24k_from_audio_bytes
        eng.is_ttrpg_session_active = MagicMock(return_value=False)
        eng.game_engine = None
        eng.game_mgr = None
        eng.kill_audio = MagicMock()
        eng._handle_tts_failure = MagicMock()

        emitted = []
        asyncio.run(
            SolenethEngine._stream_synthesize_speech_unlocked(
                eng,
                text="Docking request acknowledged.",
                tts_engine="gemini-3.8-flash-lite-tts",
                voice_name="Sulafat",
                client=fake_cli,
                on_pcm_chunk=emitted.append,
                voice_accent="British",
                voice_pace="brisk",
                feature_tag="elite_ambient_radio",
            )
        )
        fake_cli.aio.live.connect.assert_not_called()
        fake_cli.aio.models.generate_content.assert_awaited_once()
        self.assertEqual(
            fake_cli.aio.models.generate_content.call_args.kwargs["model"],
            "gemini-3.8-flash-lite-tts",
        )
        sent_contents = fake_cli.aio.models.generate_content.call_args.kwargs["contents"]
        self.assertIsInstance(sent_contents, types.Content)
        self.assertEqual(sent_contents.parts[0].text, "Docking request acknowledged.")
        self.assertNotIn("Speak", sent_contents.parts[0].text)
        self.assertIsNotNone(sent_contents.parts[0].speech_metadata)
        self.assertIn("Received Pronunciation", sent_contents.parts[0].speech_metadata.style)
        self.assertIn("slightly upbeat, crisp conversational pace", sent_contents.parts[0].speech_metadata.style)
        self.assertEqual(b"".join(emitted), raw_pcm)
        eng._handle_tts_failure.assert_not_called()

        # 4. Crew / Co-Pilot in Economy Mode defaults to gemini-3.8-flash-tts (higher fidelity),
        #    while Gemini 4 Live VOICE_PACE_DIRECTIVES stays completely unchanged.
        from core.engine import REST_TTS_ACCENT_STYLES, REST_TTS_PACE_STYLES
        self.assertEqual(
            VOICE_PACE_DIRECTIVES["brisk"],
            "Speak at a brisk, energetic pace with concise phrasing and brief pauses.",
        )
        self.assertNotIn("energetic", REST_TTS_PACE_STYLES["brisk"])

        fake_cli.aio.models.generate_content.reset_mock()
        emitted_crew = []
        asyncio.run(
            SolenethEngine._stream_synthesize_speech_unlocked(
                eng,
                text="Landing gear deployed, Commander.",
                tts_engine="gemini_live",
                voice_name="Sulafat",
                client=fake_cli,
                on_pcm_chunk=emitted_crew.append,
                voice_accent="British",
                voice_pace="brisk",
                feature_tag="game_ptt_copilot",
            )
        )
        self.assertEqual(
            fake_cli.aio.models.generate_content.call_args.kwargs["model"],
            "gemini-3.8-flash-tts",
        )
        crew_contents = fake_cli.aio.models.generate_content.call_args.kwargs["contents"]
        self.assertEqual(
            crew_contents.parts[0].speech_metadata.style,
            f"{REST_TTS_ACCENT_STYLES['british']}, {REST_TTS_PACE_STYLES['brisk']}",
        )
        self.assertEqual(b"".join(emitted_crew), raw_pcm)

    def test_economy_tts_429_falls_back_to_gemini4_live_with_cooldown(self):
        import asyncio
        import queue
        from collections import OrderedDict
        from unittest.mock import AsyncMock

        quota_429_msg = (
            "429 RESOURCE_EXHAUSTED. {'error': {'code': 429, 'message': "
            "'Quota exceeded for metric: generativelanguage.googleapis.com/"
            "generate_requests_per_model_per_day, limit: 100, model: gemini-3.8-flash-tts. "
            "Please retry in 16h45m59.5s.', 'status': 'RESOURCE_EXHAUSTED', "
            "'details': [{'retryDelay': '60359s'}]}}"
        )
        live_pcm = _make_sine_pcm_24k(520.0, 0.04)
        rest_pcm = _make_sine_pcm_24k(330.0, 0.04)

        def _make_engine(api_key: str = "AIzaTier1Key"):
            eng = MagicMock(spec=SolenethEngine)
            eng.is_running = True
            eng._kill_playback_flag = False
            eng._text_queue = queue.Queue()
            eng._tts_live_cache = OrderedDict()
            eng._tts_live_lock = asyncio.Lock()
            eng._rest_tts_quota_cooldown_until = {}
            eng._rest_tts_quota_notified = set()
            eng.user_memory = None
            eng.config_getter = MagicMock(return_value={"api": {"gemini_api_key": api_key}})
            eng.get_voice_pace = MagicMock(return_value="brisk")
            eng.is_game_economy_mode_active = MagicMock(return_value=True)
            eng.is_ttrpg_session_active = MagicMock(return_value=False)
            eng.game_engine = None
            eng.game_mgr = None
            eng.notify = MagicMock()
            eng.kill_audio = MagicMock()
            eng._handle_tts_failure = MagicMock()
            eng._resolve_active_feature_tag = SolenethEngine._resolve_active_feature_tag.__get__(eng, SolenethEngine)
            eng._extract_pcm_24k_from_audio_bytes = SolenethEngine._extract_pcm_24k_from_audio_bytes
            eng._split_economy_tts_chunks = SolenethEngine._split_economy_tts_chunks
            eng._resolve_live_model_id = MagicMock(return_value="gemini-live-1")
            eng._build_live_thinking_config = MagicMock(return_value=None)
            eng._build_gemini_live_tts_config = SolenethEngine._build_gemini_live_tts_config.__get__(eng, SolenethEngine)
            eng._prewarm_tts_live_session = AsyncMock()
            return eng

        def _make_live_connector(live_calls: list):
            def _live_connect(model=None, config=None):
                call_rec = {"model": model, "config": config, "sent_texts": []}
                live_calls.append(call_rec)

                class _FakeLiveCtx:
                    async def __aenter__(self_ctx):
                        class _FakeSession:
                            async def send_client_content(self_s, turns=None, turn_complete=True):
                                txt = turns.parts[0].text if turns and getattr(turns, "parts", None) else ""
                                call_rec["sent_texts"].append(txt)

                            def receive(self_s):
                                async def _gen():
                                    yield SimpleNamespace(
                                        server_content=SimpleNamespace(
                                            model_turn=SimpleNamespace(
                                                parts=[SimpleNamespace(inline_data=SimpleNamespace(data=live_pcm))]
                                            ),
                                            turn_complete=True,
                                        ),
                                        usage_metadata=None,
                                    )
                                return _gen()

                        return _FakeSession()

                    async def __aexit__(self_ctx, exc_type, exc, tb):
                        return False

                return _FakeLiveCtx()

            return _live_connect

        # 1. Immediate 429 on Chunk 0 -> fails fast (1 attempt, no 0.25s retry), falls back to gemini-live-1, notifies once
        eng = _make_engine("AIzaTier1Key")
        live_calls = []
        cli_tier1 = MagicMock()
        cli_tier1._api_key = "AIzaTier1Key"
        cli_tier1.aio.models.generate_content = AsyncMock(side_effect=RuntimeError(quota_429_msg))
        cli_tier1.aio.live.connect = MagicMock(side_effect=_make_live_connector(live_calls))

        emitted_1 = []
        asyncio.run(
            SolenethEngine._stream_synthesize_speech_unlocked(
                eng,
                text="Frame shift drive charging, Commander.",
                tts_engine="gemini-3.8-flash-tts",
                voice_name="Sulafat",
                client=cli_tier1,
                on_pcm_chunk=emitted_1.append,
                voice_accent="British",
                voice_pace="brisk",
                feature_tag="game_ptt_copilot",
            )
        )
        self.assertEqual(cli_tier1.aio.models.generate_content.await_count, 1)
        self.assertEqual(len(live_calls), 1)
        self.assertEqual(live_calls[0]["model"], "gemini-live-1")
        self.assertIn("Frame shift drive charging, Commander.", live_calls[0]["sent_texts"][0])
        self.assertEqual(b"".join(emitted_1), live_pcm)
        eng._handle_tts_failure.assert_not_called()
        chat_notices = [
            c.args[1]["content"]
            for c in eng.notify.call_args_list
            if len(c.args) >= 2 and c.args[0] == "chat_event" and c.args[1].get("type") == "system"
        ]
        self.assertEqual(len(chat_notices), 1)
        self.assertIn("gemini-3.8-flash-tts", chat_notices[0])
        self.assertIn("Gemini Live 1", chat_notices[0])

        # 2. Subsequent crew turn during cooldown bypasses flash-tts REST directly to gemini-live-1 without duplicate notice
        cli_tier1.aio.models.generate_content.reset_mock()
        emitted_2 = []
        asyncio.run(
            SolenethEngine._stream_synthesize_speech_unlocked(
                eng,
                text="Fuel scooping complete.",
                tts_engine="gemini_live",
                voice_name="Sulafat",
                client=cli_tier1,
                on_pcm_chunk=emitted_2.append,
                voice_accent="British",
                voice_pace="brisk",
                feature_tag="game_ptt_copilot",
            )
        )
        cli_tier1.aio.models.generate_content.assert_not_called()
        self.assertEqual(len(live_calls), 2)
        self.assertEqual(b"".join(emitted_2), live_pcm)
        chat_notices_after = [
            c.args[1]["content"]
            for c in eng.notify.call_args_list
            if len(c.args) >= 2 and c.args[0] == "chat_event" and c.args[1].get("type") == "system"
        ]
        self.assertEqual(len(chat_notices_after), 1)

        # 3. Ambient radio (gemini-3.8-flash-lite-tts) keeps using REST unaffected by flash-tts cooldown
        fake_rest_resp = SimpleNamespace(
            candidates=[
                SimpleNamespace(
                    content=SimpleNamespace(
                        parts=[SimpleNamespace(inline_data=SimpleNamespace(data=rest_pcm))]
                    )
                )
            ]
        )
        cli_tier1.aio.models.generate_content = AsyncMock(return_value=fake_rest_resp)
        emitted_radio = []
        asyncio.run(
            SolenethEngine._stream_synthesize_speech_unlocked(
                eng,
                text="System traffic control advisory.",
                tts_engine="gemini-3.8-flash-lite-tts",
                voice_name="Sulafat",
                client=cli_tier1,
                on_pcm_chunk=emitted_radio.append,
                feature_tag="elite_ambient_radio",
            )
        )
        cli_tier1.aio.models.generate_content.assert_awaited_once()
        self.assertEqual(
            cli_tier1.aio.models.generate_content.call_args.kwargs["model"],
            "gemini-3.8-flash-lite-tts",
        )
        self.assertEqual(b"".join(emitted_radio), rest_pcm)
        self.assertEqual(len(live_calls), 2)

        # 4. Switching API key isolates cooldown and tries flash-tts REST cleanly again
        cli_tier2 = MagicMock()
        cli_tier2._api_key = "AIzaTier2Key"
        cli_tier2.aio.models.generate_content = AsyncMock(return_value=fake_rest_resp)
        cli_tier2.aio.live.connect = MagicMock(side_effect=_make_live_connector(live_calls))
        emitted_t2 = []
        asyncio.run(
            SolenethEngine._stream_synthesize_speech_unlocked(
                eng,
                text="Welcome aboard, Commander.",
                tts_engine="gemini-3.8-flash-tts",
                voice_name="Sulafat",
                client=cli_tier2,
                on_pcm_chunk=emitted_t2.append,
                feature_tag="game_ptt_copilot",
            )
        )
        cli_tier2.aio.models.generate_content.assert_awaited_once()
        self.assertEqual(
            cli_tier2.aio.models.generate_content.call_args.kwargs["model"],
            "gemini-3.8-flash-tts",
        )
        self.assertEqual(b"".join(emitted_t2), rest_pcm)

        # 5. Mid-utterance 429 on Chunk 1 only forwards unspoken Chunk 1+ to gemini-live-1 (no double-speak of Chunk 0)
        eng_mid = _make_engine("AIzaMidChunkKey")
        mid_live_calls = []
        chunk1_sent = "First telemetry check is nominal across all subsystems and capacitor banks stay safely online."
        chunk2_sent = "Second diagnostic sweep confirms frame shift drive injectors and neutron plotters stay synchronized for departure."
        full_long_text = f"{chunk1_sent} {chunk2_sent}"
        rest_chunks = eng_mid._split_economy_tts_chunks(full_long_text)
        self.assertGreaterEqual(len(rest_chunks), 2)

        mid_call_count = {"n": 0}

        async def _chunk0_ok_chunk1_429(*args, **kwargs):
            mid_call_count["n"] += 1
            if mid_call_count["n"] == 1:
                return fake_rest_resp
            raise RuntimeError(quota_429_msg)

        cli_mid = MagicMock()
        cli_mid._api_key = "AIzaMidChunkKey"
        cli_mid.aio.models.generate_content = AsyncMock(side_effect=_chunk0_ok_chunk1_429)
        cli_mid.aio.live.connect = MagicMock(side_effect=_make_live_connector(mid_live_calls))
        emitted_mid = []
        asyncio.run(
            SolenethEngine._stream_synthesize_speech_unlocked(
                eng_mid,
                text=full_long_text,
                tts_engine="gemini-3.8-flash-tts",
                voice_name="Sulafat",
                client=cli_mid,
                on_pcm_chunk=emitted_mid.append,
                feature_tag="game_ptt_copilot",
            )
        )
        self.assertEqual(b"".join(emitted_mid), rest_pcm + live_pcm)
        self.assertEqual(len(mid_live_calls), 1)
        sent_live_txt = " ".join(mid_live_calls[0]["sent_texts"])
        self.assertIn(chunk2_sent, sent_live_txt)
        self.assertNotIn(chunk1_sent, sent_live_txt)

        # 6. Non-429 REST errors keep existing retry-once + _handle_tts_failure behavior (no Live fallback or cooldown)
        eng_err = _make_engine("AIzaNon429Key")
        err_live_calls = []
        cli_500 = MagicMock()
        cli_500._api_key = "AIzaNon429Key"
        cli_500.aio.models.generate_content = AsyncMock(side_effect=RuntimeError("500 Internal Server Error"))
        cli_500.aio.live.connect = MagicMock(side_effect=_make_live_connector(err_live_calls))
        asyncio.run(
            SolenethEngine._stream_synthesize_speech_unlocked(
                eng_err,
                text="Short status check.",
                tts_engine="gemini-3.8-flash-tts",
                voice_name="Sulafat",
                client=cli_500,
                on_pcm_chunk=lambda _: None,
                feature_tag="game_ptt_copilot",
            )
        )
        self.assertEqual(cli_500.aio.models.generate_content.await_count, 2)
        self.assertEqual(len(err_live_calls), 0)
        eng_err._handle_tts_failure.assert_called_once()
        self.assertEqual(eng_err._rest_tts_quota_cooldown_until, {})

    def test_gemini4_live_tts_hardening_speak_envelope_leak_abort_and_ceiling(self):
        import asyncio
        from unittest.mock import AsyncMock
        from core.engine import SolenethEngine, _looks_like_tts_instruction_leak
        from google.genai import types

        eng = MagicMock(spec=SolenethEngine)
        eng.is_running = True
        eng._kill_playback_flag = False
        eng._text_queue = asyncio.Queue()
        eng.audio = MagicMock()
        eng.user_memory = None
        eng.config_getter = MagicMock(return_value={"api": {}})
        eng.get_voice_pace = MagicMock(return_value="natural")
        eng.is_game_economy_mode_active = MagicMock(return_value=False)
        eng.is_ttrpg_session_active = MagicMock(return_value=False)
        eng.game_engine = None
        eng.game_mgr = None
        eng.notify = MagicMock()
        eng.kill_audio = MagicMock()
        eng._handle_tts_failure = MagicMock()
        eng._resolve_active_feature_tag = SolenethEngine._resolve_active_feature_tag.__get__(eng, SolenethEngine)
        eng._resolve_live_model_id = MagicMock(return_value="gemini-live-1")
        eng._build_live_thinking_config = SolenethEngine._build_live_thinking_config
        eng._build_gemini_live_tts_config = SolenethEngine._build_gemini_live_tts_config.__get__(eng, SolenethEngine)
        eng._prewarm_tts_live_session = AsyncMock()

        _, _, tts_cfg = eng._build_gemini_live_tts_config("Sulafat", "default", "natural")
        self.assertEqual(tts_cfg.temperature, 0.15)
        self.assertIsNotNone(tts_cfg.output_audio_transcription)
        self.assertEqual(tts_cfg.thinking_config.thinking_level, types.ThinkingLevel.MINIMAL)
        sys_txt = tts_cfg.system_instruction.parts[0].text
        self.assertIn("<speak>...</speak>", sys_txt)

        # Leak detector unit checks
        self.assertTrue(_looks_like_tts_instruction_leak(
            "You are a pure verbatim text-to-speech engine, not a conversational assistant.",
            "Docking clamps locked, Commander.",
        ))
        self.assertFalse(_looks_like_tts_instruction_leak(
            "Docking clamps locked, Commander.",
            "Docking clamps locked, Commander.",
        ))
        self.assertFalse(_looks_like_tts_instruction_leak(
            "Checking system instructions in the manual.",
            "Checking system instructions in the manual.",
        ))

        # 1. Leak abort: first response emits leaked instruction transcript -> clears audio buffer & stops before chunk 2
        leak_sent = []
        leak_chunks_emitted = []

        def _leak_connect(model=None, config=None):
            class _Ctx:
                async def __aenter__(self_c):
                    class _Sess:
                        async def send_client_content(self_s, turns=None, turn_complete=True):
                            leak_sent.append(turns.parts[0].text)

                        def receive(self_s):
                            async def _gen():
                                yield SimpleNamespace(
                                    server_content=SimpleNamespace(
                                        output_transcription=SimpleNamespace(
                                            text="You are a pure verbatim text-to-speech engine."
                                        ),
                                        model_turn=SimpleNamespace(
                                            parts=[SimpleNamespace(inline_data=SimpleNamespace(data=b"\x01\x02" * 100))]
                                        ),
                                        turn_complete=False,
                                    ),
                                    usage_metadata=None,
                                )
                                yield SimpleNamespace(
                                    server_content=SimpleNamespace(
                                        output_transcription=None,
                                        model_turn=SimpleNamespace(
                                            parts=[SimpleNamespace(inline_data=SimpleNamespace(data=b"\x03\x04" * 100))]
                                        ),
                                        turn_complete=True,
                                    ),
                                    usage_metadata=None,
                                )
                            return _gen()
                    return _Sess()

                async def __aexit__(self_c, exc_type, exc, tb):
                    return False
            return _Ctx()

        cli_leak = MagicMock()
        cli_leak.aio.live.connect = MagicMock(side_effect=_leak_connect)
        asyncio.run(
            SolenethEngine._stream_synthesize_speech_unlocked(
                eng,
                text="First sentence here. " + ("Extra words " * 80) + "Second chunk.",
                tts_engine="gemini_live",
                voice_name="Sulafat",
                client=cli_leak,
                on_pcm_chunk=leak_chunks_emitted.append,
                voice_style="calm",
            )
        )
        self.assertTrue(leak_sent[0].startswith("[DELIVERY: calm]\n<speak>\n"))
        self.assertTrue(leak_sent[0].endswith("\n</speak>"))
        eng.audio.clear_output_buffer.assert_called()
        self.assertEqual(len(leak_chunks_emitted), 0)

        # 2. Duration safety ceiling stops runaway PCM output for a short utterance
        eng_ceil = MagicMock(spec=SolenethEngine)
        eng_ceil.is_running = True
        eng_ceil._kill_playback_flag = False
        eng_ceil._text_queue = asyncio.Queue()
        eng_ceil.audio = None
        eng_ceil.user_memory = None
        eng_ceil.config_getter = MagicMock(return_value={"api": {}})
        eng_ceil.get_voice_pace = MagicMock(return_value="natural")
        eng_ceil.is_game_economy_mode_active = MagicMock(return_value=False)
        eng_ceil.is_ttrpg_session_active = MagicMock(return_value=False)
        eng_ceil.game_engine = None
        eng_ceil.game_mgr = None
        eng_ceil.notify = MagicMock()
        eng_ceil.kill_audio = MagicMock()
        eng_ceil._handle_tts_failure = MagicMock()
        eng_ceil._resolve_active_feature_tag = SolenethEngine._resolve_active_feature_tag.__get__(eng_ceil, SolenethEngine)
        eng_ceil._resolve_live_model_id = MagicMock(return_value="gemini-live-1")
        eng_ceil._build_live_thinking_config = SolenethEngine._build_live_thinking_config
        eng_ceil._build_gemini_live_tts_config = SolenethEngine._build_gemini_live_tts_config.__get__(eng_ceil, SolenethEngine)
        eng_ceil._prewarm_tts_live_session = AsyncMock()

        big_chunk = b"\x11\x22" * 240000  # 480,000 bytes = 10s per packet
        ceil_emitted = []

        def _ceil_connect(model=None, config=None):
            class _Ctx:
                async def __aenter__(self_c):
                    class _Sess:
                        async def send_client_content(self_s, turns=None, turn_complete=True):
                            pass

                        def receive(self_s):
                            async def _gen():
                                for _ in range(5):
                                    yield SimpleNamespace(
                                        server_content=SimpleNamespace(
                                            output_transcription=None,
                                            model_turn=SimpleNamespace(
                                                parts=[SimpleNamespace(inline_data=SimpleNamespace(data=big_chunk))]
                                            ),
                                            turn_complete=False,
                                        ),
                                        usage_metadata=None,
                                    )
                            return _gen()
                    return _Sess()

                async def __aexit__(self_c, exc_type, exc, tb):
                    return False
            return _Ctx()

        cli_ceil = MagicMock()
        cli_ceil.aio.live.connect = MagicMock(side_effect=_ceil_connect)
        asyncio.run(
            SolenethEngine._stream_synthesize_speech_unlocked(
                eng_ceil,
                text="Fuel full.",
                tts_engine="gemini_live",
                voice_name="Sulafat",
                client=cli_ceil,
                on_pcm_chunk=ceil_emitted.append,
            )
        )
        # For a 2-word line, ceiling is max(14.0, 2*1.05+8.0)=14.0s => 672,000 bytes -> stops on 2nd 480KB packet (< 5 packets)
        self.assertEqual(len(ceil_emitted), 2)

    def test_gemini4_live_tts_speak_tag_allowed_and_accent_leak_blocked_with_preroll_retry(self):
        import asyncio
        from unittest.mock import AsyncMock
        from core.engine import SolenethEngine, _looks_like_tts_instruction_leak

        # 1. Mirrored <speak> envelope tags must NOT trigger false-positive abort
        self.assertFalse(_looks_like_tts_instruction_leak(
            "<speak>\nRemind me to check the bar.",
            "Remind me to check the bar.",
        ))
        self.assertFalse(_looks_like_tts_instruction_leak(
            "<speak>There usually isn't a shortcut.</speak>",
            "There usually isn't a shortcut.",
        ))

        # 2. Leaked accent self-reminders & unscripted chatter MUST trigger abort
        self.assertTrue(_looks_like_tts_instruction_leak(
            "Maintain a clear British accent throughout.",
            "Translation: scratch their paint and they'll deploy the station guns.",
        ))
        self.assertTrue(_looks_like_tts_instruction_leak(
            "Sure, I can read that out loud for you right now.",
            "Docked safe and sound at Murakami Gateway, Commander.",
        ))

        def _make_eng():
            eng = MagicMock(spec=SolenethEngine)
            eng.is_running = True
            eng._kill_playback_flag = False
            eng._text_queue = asyncio.Queue()
            eng.audio = MagicMock()
            eng.user_memory = None
            eng.config_getter = MagicMock(return_value={"api": {}})
            eng.get_voice_pace = MagicMock(return_value="natural")
            eng.is_game_economy_mode_active = MagicMock(return_value=False)
            eng.is_ttrpg_session_active = MagicMock(return_value=False)
            eng.game_engine = None
            eng.game_mgr = None
            eng.notify = MagicMock()
            eng.kill_audio = MagicMock()
            eng._handle_tts_failure = MagicMock()
            eng._resolve_active_feature_tag = SolenethEngine._resolve_active_feature_tag.__get__(eng, SolenethEngine)
            eng._resolve_live_model_id = MagicMock(return_value="gemini-live-1")
            eng._build_live_thinking_config = SolenethEngine._build_live_thinking_config
            eng._build_gemini_live_tts_config = SolenethEngine._build_gemini_live_tts_config.__get__(eng, SolenethEngine)
            eng._prewarm_tts_live_session = AsyncMock()
            return eng

        # 3. End-to-end: mirrored <speak> tag + valid PCM emits audio without aborting
        eng_ok = _make_eng()
        ok_pcm = []

        def _ok_connect(model=None, config=None):
            class _Ctx:
                async def __aenter__(self_c):
                    class _Sess:
                        async def send_client_content(self_s, turns=None, turn_complete=True):
                            pass

                        def receive(self_s):
                            async def _gen():
                                yield SimpleNamespace(
                                    server_content=SimpleNamespace(
                                        output_transcription=SimpleNamespace(
                                            text="<speak>\nRemind me to check the bar.\n</speak>"
                                        ),
                                        model_turn=SimpleNamespace(
                                            parts=[SimpleNamespace(inline_data=SimpleNamespace(data=b"\x01\x02" * 200))]
                                        ),
                                        turn_complete=True,
                                    ),
                                    usage_metadata=None,
                                )
                            return _gen()
                    return _Sess()

                async def __aexit__(self_c, exc_type, exc, tb):
                    return False
            return _Ctx()

        cli_ok = MagicMock()
        cli_ok.aio.live.connect = MagicMock(side_effect=_ok_connect)
        asyncio.run(
            SolenethEngine._stream_synthesize_speech_unlocked(
                eng_ok,
                text="Remind me to check the bar.",
                tts_engine="gemini_live",
                voice_name="Sulafat",
                client=cli_ok,
                on_pcm_chunk=ok_pcm.append,
            )
        )
        self.assertEqual(ok_pcm, [b"\x01\x02" * 200])
        eng_ok._handle_tts_failure.assert_not_called()

        # 4. Pre-roll gate discards leaked PCM before retry and emits clean retry PCM
        eng_retry = _make_eng()
        retry_pcm = []
        attempt_num = {"n": 0}
        leaked_bytes = b"\xaa\xbb" * 100
        clean_bytes = b"\x11\x22" * 200

        def _retry_connect(model=None, config=None):
            attempt_num["n"] += 1
            cur = attempt_num["n"]

            class _Ctx:
                async def __aenter__(self_c):
                    class _Sess:
                        async def send_client_content(self_s, turns=None, turn_complete=True):
                            pass

                        def receive(self_s):
                            async def _gen():
                                if cur == 1:
                                    # Packet 1: small audio packet arrives BEFORE leak transcription
                                    yield SimpleNamespace(
                                        server_content=SimpleNamespace(
                                            output_transcription=None,
                                            model_turn=SimpleNamespace(
                                                parts=[SimpleNamespace(inline_data=SimpleNamespace(data=leaked_bytes))]
                                            ),
                                            turn_complete=False,
                                        ),
                                        usage_metadata=None,
                                    )
                                    # Packet 2: accent self-reminder leaks in output_transcription
                                    yield SimpleNamespace(
                                        server_content=SimpleNamespace(
                                            output_transcription=SimpleNamespace(
                                                text="Maintain a clear British accent throughout."
                                            ),
                                            model_turn=None,
                                            turn_complete=False,
                                        ),
                                        usage_metadata=None,
                                    )
                                else:
                                    yield SimpleNamespace(
                                        server_content=SimpleNamespace(
                                            output_transcription=SimpleNamespace(
                                                text="<speak>\nRemind me to check the bar.\n</speak>"
                                            ),
                                            model_turn=SimpleNamespace(
                                                parts=[SimpleNamespace(inline_data=SimpleNamespace(data=clean_bytes))]
                                            ),
                                            turn_complete=True,
                                        ),
                                        usage_metadata=None,
                                    )
                            return _gen()
                    return _Sess()

                async def __aexit__(self_c, exc_type, exc, tb):
                    return False
            return _Ctx()

        cli_retry = MagicMock()
        cli_retry.aio.live.connect = MagicMock(side_effect=_retry_connect)
        asyncio.run(
            SolenethEngine._stream_synthesize_speech_unlocked(
                eng_retry,
                text="Remind me to check the bar.",
                tts_engine="gemini_live",
                voice_name="Sulafat",
                voice_accent="British",
                client=cli_retry,
                on_pcm_chunk=retry_pcm.append,
            )
        )
        self.assertEqual(attempt_num["n"], 2)
        self.assertEqual(retry_pcm, [clean_bytes])
        eng_retry._handle_tts_failure.assert_not_called()

    def test_proactive_economy_tts_chunk_consolidation_keeps_ptt_limit(self):
        import asyncio
        from unittest.mock import AsyncMock
        from core.engine import SolenethEngine

        two_sent_callout = (
            "Clamps are off and the pad is dropping away cleanly right now. "
            "All perimeter sensors look quiet on the ridge, so we have a clear climb window with plenty of margin to reach high orbit before any patrol notices our departure."
        )
        # Length is ~245 chars: >180 (PTT single-chunk limit), <=500 (proactive single-chunk limit)
        self.assertGreater(len(two_sent_callout), 180)
        self.assertLessEqual(len(two_sent_callout), 500)

        # Default (PTT) preserves tight 160-char first-chunk / 180-char single-chunk limit
        ptt_chunks = SolenethEngine._split_economy_tts_chunks(two_sent_callout)
        self.assertEqual(len(ptt_chunks), 2)
        self.assertLessEqual(len(ptt_chunks[0]), 160)

        def _make_eng():
            eng = MagicMock(spec=SolenethEngine)
            eng.is_running = True
            eng._kill_playback_flag = False
            eng._text_queue = asyncio.Queue()
            eng.get_voice_pace = MagicMock(return_value="natural")
            eng.is_game_economy_mode_active = MagicMock(return_value=True)
            eng._resolve_active_feature_tag = MagicMock(return_value="game_ptt_copilot")
            eng._extract_pcm_24k_from_audio_bytes = MagicMock(side_effect=lambda raw: raw)
            eng._handle_tts_failure = MagicMock()
            eng._split_economy_tts_chunks = SolenethEngine._split_economy_tts_chunks
            eng._rest_tts_quota_cooldown_until = {}
            return eng

        # 1. consolidate_economy_chunks=False -> 2 REST calls (PTT path)
        eng_ptt = _make_eng()
        ptt_req_texts = []

        async def _ptt_gen(model=None, contents=None, config=None):
            ptt_req_texts.append(contents.parts[0].text)
            return SimpleNamespace(
                candidates=[SimpleNamespace(content=SimpleNamespace(parts=[SimpleNamespace(inline_data=SimpleNamespace(data=b"\x01\x02" * 50))]))]
            )

        cli_ptt = MagicMock()
        cli_ptt.aio.models.generate_content = AsyncMock(side_effect=_ptt_gen)
        asyncio.run(
            SolenethEngine._stream_synthesize_speech_unlocked(
                eng_ptt,
                text=two_sent_callout,
                tts_engine="gemini-3.8-flash-tts",
                voice_name="Sulafat",
                client=cli_ptt,
                on_pcm_chunk=lambda _c: None,
                consolidate_economy_chunks=False,
            )
        )
        self.assertEqual(len(ptt_req_texts), 2)

        # 2. consolidate_economy_chunks=True -> 1 REST call (non-urgent proactive path)
        eng_pro = _make_eng()
        pro_req_texts = []

        async def _pro_gen(model=None, contents=None, config=None):
            pro_req_texts.append(contents.parts[0].text)
            return SimpleNamespace(
                candidates=[SimpleNamespace(content=SimpleNamespace(parts=[SimpleNamespace(inline_data=SimpleNamespace(data=b"\x03\x04" * 50))]))]
            )

        cli_pro = MagicMock()
        cli_pro.aio.models.generate_content = AsyncMock(side_effect=_pro_gen)
        asyncio.run(
            SolenethEngine._stream_synthesize_speech_unlocked(
                eng_pro,
                text=two_sent_callout,
                tts_engine="gemini-3.8-flash-tts",
                voice_name="Sulafat",
                client=cli_pro,
                on_pcm_chunk=lambda _c: None,
                consolidate_economy_chunks=True,
            )
        )
        self.assertEqual(len(pro_req_texts), 1)
        self.assertEqual(pro_req_texts[0], two_sent_callout)

    def test_detect_live_tts_clipped_tail_and_single_continuation(self):
        import asyncio
        from unittest.mock import AsyncMock
        from core.engine import SolenethEngine, _detect_live_tts_clipped_tail

        # Real-world clipped tails from Seraphina & Worf
        self.assertEqual(
            _detect_live_tts_clipped_tail(
                "Clamps are off and the pad is dropping away, Commander; pitch black down there without that power regulator humming in their grid.",
                "Clamps are off and the pad is dropping away, Commander; pitch black down there without that power regulator",
            ),
            "humming in their grid.",
        )
        self.assertEqual(
            _detect_live_tts_clipped_tail(
                "Indeed, Seraphina—five hostile guards neutralized, the reactor stripped bare, and not a single patrol ship scrambled to contest our ascent.",
                "Indeed, Seraphina—five hostile guards neutralized, the reactor stripped bare, and not a single patrol ship scrambled",
            ),
            "to contest our ascent.",
        )
        # Complete, minor ASR variation, missing/empty transcript, short phrase -> None
        self.assertIsNone(
            _detect_live_tts_clipped_tail(
                "Indeed, Seraphina—five hostile guards neutralized, the reactor stripped bare, and not a single patrol ship scrambled to contest our ascent.",
                "Indeed, Seraphina—five hostile guards neutralized, the reactor stripped bare, and not a single patrol ship scrambled to contest our ascend.",
            )
        )
        self.assertIsNone(
            _detect_live_tts_clipped_tail(
                "Clamps are off and the pad is dropping away, Commander; pitch black down there without that power regulator humming in their grid.",
                "",
            )
        )
        self.assertIsNone(_detect_live_tts_clipped_tail("Copy that, Commander.", "Copy that"))

        # Continuation wiring on gemini-live-1
        def _make_live_eng():
            eng = MagicMock(spec=SolenethEngine)
            eng.is_running = True
            eng._kill_playback_flag = False
            eng._text_queue = asyncio.Queue()
            eng.audio = MagicMock()
            eng.user_memory = None
            eng.config_getter = MagicMock(return_value={"api": {}})
            eng.get_voice_pace = MagicMock(return_value="natural")
            eng.is_game_economy_mode_active = MagicMock(return_value=False)
            eng.is_ttrpg_session_active = MagicMock(return_value=False)
            eng.game_engine = None
            eng.game_mgr = None
            eng.notify = MagicMock()
            eng.kill_audio = MagicMock()
            eng._handle_tts_failure = MagicMock()
            eng._resolve_active_feature_tag = SolenethEngine._resolve_active_feature_tag.__get__(eng, SolenethEngine)
            eng._resolve_live_model_id = MagicMock(return_value="gemini-live-1")
            eng._build_live_thinking_config = SolenethEngine._build_live_thinking_config
            eng._build_gemini_live_tts_config = SolenethEngine._build_gemini_live_tts_config.__get__(eng, SolenethEngine)
            eng._prewarm_tts_live_session = AsyncMock()
            return eng

        # 1. Truncated Turn 1 -> logs warning & sends exactly ONE continuation on the SAME session
        eng_clip = _make_live_eng()
        full_line = "Clamps are off and the pad is dropping away, Commander; pitch black down there without that power regulator humming in their grid."
        trunc_text = "Clamps are off and the pad is dropping away, Commander; pitch black down there without that power regulator"
        pcm_turn1 = b"\x01\x02" * 400
        pcm_turn2 = b"\x03\x04" * 200
        sent_prompts = []
        emitted_pcm = []
        connect_calls = {"n": 0}

        def _clip_connect(model=None, config=None):
            connect_calls["n"] += 1

            class _Ctx:
                async def __aenter__(self_c):
                    class _Sess:
                        def __init__(self_s):
                            self_s.call = 0

                        async def send_client_content(self_s, turns=None, turn_complete=True):
                            self_s.call += 1
                            sent_prompts.append(turns.parts[0].text)

                        def receive(self_s):
                            turn_num = self_s.call

                            async def _gen():
                                if turn_num == 1:
                                    yield SimpleNamespace(
                                        server_content=SimpleNamespace(
                                            output_transcription=SimpleNamespace(text=trunc_text),
                                            model_turn=SimpleNamespace(
                                                parts=[SimpleNamespace(inline_data=SimpleNamespace(data=pcm_turn1))]
                                            ),
                                            turn_complete=True,
                                        ),
                                        usage_metadata=None,
                                    )
                                else:
                                    yield SimpleNamespace(
                                        server_content=SimpleNamespace(
                                            output_transcription=SimpleNamespace(text="humming in their grid."),
                                            model_turn=SimpleNamespace(
                                                parts=[SimpleNamespace(inline_data=SimpleNamespace(data=pcm_turn2))]
                                            ),
                                            turn_complete=True,
                                        ),
                                        usage_metadata=None,
                                    )
                            return _gen()
                    return _Sess()

                async def __aexit__(self_c, exc_type, exc, tb):
                    return False
            return _Ctx()

        cli_clip = MagicMock()
        cli_clip.aio.live.connect = MagicMock(side_effect=_clip_connect)
        with self.assertLogs("Soleneth.Engine", level="WARNING") as cm:
            asyncio.run(
                SolenethEngine._stream_synthesize_speech_unlocked(
                    eng_clip,
                    text=full_line,
                    tts_engine="gemini_live",
                    voice_name="Sulafat",
                    client=cli_clip,
                    on_pcm_chunk=emitted_pcm.append,
                )
            )
        self.assertEqual(connect_calls["n"], 1)
        self.assertEqual(len(sent_prompts), 2)
        self.assertIn("humming in their grid.", sent_prompts[1])
        self.assertNotIn("Clamps are off", sent_prompts[1])
        self.assertEqual(emitted_pcm, [pcm_turn1, pcm_turn2])
        self.assertTrue(any("Truncated audio detected" in line for line in cm.output))

        # 2. Complete or missing output_transcription -> NO continuation
        for tr_obj in (SimpleNamespace(text=full_line), None):
            eng_ok = _make_live_eng()
            ok_prompts = []

            def _ok_connect(model=None, config=None, _tr=tr_obj, _prompts=ok_prompts):
                class _Ctx:
                    async def __aenter__(self_c):
                        class _Sess:
                            async def send_client_content(self_s, turns=None, turn_complete=True):
                                _prompts.append(turns.parts[0].text)

                            def receive(self_s):
                                async def _gen():
                                    yield SimpleNamespace(
                                        server_content=SimpleNamespace(
                                            output_transcription=_tr,
                                            model_turn=SimpleNamespace(
                                                parts=[SimpleNamespace(inline_data=SimpleNamespace(data=pcm_turn1))]
                                            ),
                                            turn_complete=True,
                                        ),
                                        usage_metadata=None,
                                    )
                                return _gen()
                        return _Sess()

                    async def __aexit__(self_c, exc_type, exc, tb):
                        return False
                return _Ctx()

            cli_ok = MagicMock()
            cli_ok.aio.live.connect = MagicMock(side_effect=_ok_connect)
            asyncio.run(
                SolenethEngine._stream_synthesize_speech_unlocked(
                    eng_ok,
                    text=full_line,
                    tts_engine="gemini_live",
                    voice_name="Sulafat",
                    client=cli_ok,
                    on_pcm_chunk=lambda _c: None,
                )
            )
            self.assertEqual(len(ok_prompts), 1)

        # 3. Leak abort -> NO tail continuation (only the standard fresh-WS retry with full script)
        eng_leak = _make_live_eng()
        leak_prompts = []
        leak_pcm = []
        leak_connects = {"n": 0}

        def _leak_connect(model=None, config=None):
            leak_connects["n"] += 1

            class _Ctx:
                async def __aenter__(self_c):
                    class _Sess:
                        async def send_client_content(self_s, turns=None, turn_complete=True):
                            leak_prompts.append(turns.parts[0].text)

                        def receive(self_s):
                            async def _gen():
                                yield SimpleNamespace(
                                    server_content=SimpleNamespace(
                                        output_transcription=SimpleNamespace(
                                            text="You are a pure verbatim text-to-speech engine, not a conversational assistant."
                                        ),
                                        model_turn=SimpleNamespace(
                                            parts=[SimpleNamespace(inline_data=SimpleNamespace(data=pcm_turn1))]
                                        ),
                                        turn_complete=True,
                                    ),
                                    usage_metadata=None,
                                )
                            return _gen()
                    return _Sess()

                async def __aexit__(self_c, exc_type, exc, tb):
                    return False
            return _Ctx()

        cli_leak = MagicMock()
        cli_leak.aio.live.connect = MagicMock(side_effect=_leak_connect)
        asyncio.run(
            SolenethEngine._stream_synthesize_speech_unlocked(
                eng_leak,
                text=full_line,
                tts_engine="gemini_live",
                voice_name="Sulafat",
                client=cli_leak,
                on_pcm_chunk=leak_pcm.append,
            )
        )
        self.assertEqual(leak_connects["n"], 2)
        self.assertEqual(leak_prompts, [f"<speak>\n{full_line}\n</speak>", f"<speak>\n{full_line}\n</speak>"])
        self.assertEqual(leak_pcm, [])

    def test_single_word_tail_clip_prewarm_ttl_and_callout_serialization(self):
        import asyncio
        import time
        from collections import OrderedDict
        from unittest.mock import AsyncMock
        from core.engine import SolenethEngine, _detect_live_tts_clipped_tail

        # 1. Single-word clip caught when aligned by a 2-word bigram & final word len >= 3
        self.assertEqual(
            _detect_live_tts_clipped_tail(
                "Watching those gas giants blur past makes me feel like we've gone straight to plaid, Commander.",
                "Watching those gas giants blur past makes me feel like we've gone straight to plaid,",
            ),
            "Commander.",
        )
        # Complete line still returns None
        self.assertIsNone(
            _detect_live_tts_clipped_tail(
                "Watching those gas giants blur past makes me feel like we've gone straight to plaid, Commander.",
                "Watching those gas giants blur past makes me feel like we've gone straight to plaid, Commander.",
            )
        )
        # Short 1-word trailing token (< 3 chars) without multi-word drop is ignored
        self.assertIsNone(
            _detect_live_tts_clipped_tail(
                "Check the fuel gauge and top it off now ok",
                "Check the fuel gauge and top it off now",
            )
        )
        # 1-word tail NOT aligned by bigram (only fallback single-word match) returns None
        self.assertIsNone(
            _detect_live_tts_clipped_tail(
                "Check the fuel gauge and line up on the neutron star",
                "Check the fuel gauge and align on a neutron",
            )
        )

        # 2. Pre-warmed socket TTL (>45s) discards stale socket cleanly and opens fresh socket
        def _make_ttl_eng():
            eng = MagicMock(spec=SolenethEngine)
            eng.is_running = True
            eng._kill_playback_flag = False
            eng._text_queue = asyncio.Queue()
            eng.audio = MagicMock()
            eng.user_memory = None
            eng.config_getter = MagicMock(return_value={"api": {}})
            eng.get_voice_pace = MagicMock(return_value="natural")
            eng.is_game_economy_mode_active = MagicMock(return_value=False)
            eng.is_ttrpg_session_active = MagicMock(return_value=False)
            eng.game_engine = None
            eng.game_mgr = None
            eng.notify = MagicMock()
            eng.kill_audio = MagicMock()
            eng._handle_tts_failure = MagicMock()
            eng._resolve_active_feature_tag = SolenethEngine._resolve_active_feature_tag.__get__(eng, SolenethEngine)
            eng._resolve_live_model_id = MagicMock(return_value="gemini-live-1")
            eng._build_live_thinking_config = SolenethEngine._build_live_thinking_config
            eng._build_gemini_live_tts_config = SolenethEngine._build_gemini_live_tts_config.__get__(eng, SolenethEngine)
            eng._prewarm_tts_live_session = AsyncMock()
            eng._TTS_LIVE_PREWARM_TTL_SEC = SolenethEngine._TTS_LIVE_PREWARM_TTL_SEC
            return eng

        # Case A: Stale socket (>45s old) -> __aexit__ called on stale ctx, NOT sent to, fresh socket opened
        eng_stale = _make_ttl_eng()
        tts_key, _, _ = eng_stale._build_gemini_live_tts_config("Sulafat", "default", "natural")
        stale_ctx = MagicMock()
        stale_ctx.__aexit__ = AsyncMock(return_value=False)
        stale_sess = MagicMock()
        stale_sess.send_client_content = AsyncMock()
        eng_stale._tts_live_cache = OrderedDict({tts_key: (stale_ctx, stale_sess)})
        eng_stale._tts_live_cache_ts = {tts_key: time.monotonic() - 60.0}
        eng_stale._tts_live_lock = asyncio.Lock()

        fresh_connects = {"n": 0}
        pcm_ok = b"\x05\x06" * 200

        def _fresh_connect(model=None, config=None):
            fresh_connects["n"] += 1

            class _Ctx:
                async def __aenter__(self_c):
                    class _Sess:
                        async def send_client_content(self_s, turns=None, turn_complete=True):
                            pass

                        def receive(self_s):
                            async def _gen():
                                yield SimpleNamespace(
                                    server_content=SimpleNamespace(
                                        output_transcription=SimpleNamespace(text="All systems nominal."),
                                        model_turn=SimpleNamespace(
                                            parts=[SimpleNamespace(inline_data=SimpleNamespace(data=pcm_ok))]
                                        ),
                                        turn_complete=True,
                                    ),
                                    usage_metadata=None,
                                )
                            return _gen()
                    return _Sess()

                async def __aexit__(self_c, exc_type, exc, tb):
                    return False
            return _Ctx()

        cli_stale = MagicMock()
        cli_stale.aio.live.connect = MagicMock(side_effect=_fresh_connect)
        emitted_stale = []
        asyncio.run(
            SolenethEngine._stream_synthesize_speech_unlocked(
                eng_stale,
                text="All systems nominal.",
                tts_engine="gemini_live",
                voice_name="Sulafat",
                client=cli_stale,
                on_pcm_chunk=emitted_stale.append,
            )
        )
        stale_ctx.__aexit__.assert_awaited_once()
        stale_sess.send_client_content.assert_not_called()
        self.assertEqual(fresh_connects["n"], 1)
        self.assertEqual(emitted_stale, [pcm_ok])

        # Case B: Fresh socket (<45s old) -> reused directly with zero fresh connect calls
        eng_fresh = _make_ttl_eng()
        reused_ctx = MagicMock()
        reused_ctx.__aexit__ = AsyncMock(return_value=False)

        class _ReusedSess:
            def __init__(self):
                self.sent = 0

            async def send_client_content(self, turns=None, turn_complete=True):
                self.sent += 1

            def receive(self):
                async def _gen():
                    yield SimpleNamespace(
                        server_content=SimpleNamespace(
                            output_transcription=SimpleNamespace(text="All systems nominal."),
                            model_turn=SimpleNamespace(
                                parts=[SimpleNamespace(inline_data=SimpleNamespace(data=pcm_ok))]
                            ),
                            turn_complete=True,
                        ),
                        usage_metadata=None,
                    )
                return _gen()

        reused_sess = _ReusedSess()
        eng_fresh._tts_live_cache = OrderedDict({tts_key: (reused_ctx, reused_sess)})
        eng_fresh._tts_live_cache_ts = {tts_key: time.monotonic()}
        eng_fresh._tts_live_lock = asyncio.Lock()

        cli_fresh = MagicMock()
        cli_fresh.aio.live.connect = MagicMock(side_effect=AssertionError("Should reuse fresh cached socket!"))
        asyncio.run(
            SolenethEngine._stream_synthesize_speech_unlocked(
                eng_fresh,
                text="All systems nominal.",
                tts_engine="gemini_live",
                voice_name="Sulafat",
                client=cli_fresh,
                on_pcm_chunk=lambda _c: None,
            )
        )
        self.assertEqual(reused_sess.sent, 1)
        reused_ctx.__aexit__.assert_awaited_once()

        # 3. _get_proactive_callout_lock serializes multi-speaker proactive callouts completely
        async def _run_serialized():
            eng_lock = SolenethEngine.__new__(SolenethEngine)
            order = []

            async def _run_callout(label, segs):
                async with eng_lock._get_proactive_callout_lock():
                    for s in segs:
                        order.append(f"{label}:{s}")
                        await asyncio.sleep(0.01)

            await asyncio.gather(
                _run_callout("A", ("1", "2")),
                _run_callout("B", ("1", "2")),
            )
            return order

        self.assertEqual(asyncio.run(_run_serialized()), ["A:1", "A:2", "B:1", "B:2"])


if __name__ == "__main__":
    unittest.main()
