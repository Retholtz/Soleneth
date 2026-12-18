import asyncio
import os
import shutil
import tempfile
import time
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

import threading

import numpy as np
from google.genai import types

from core.audio_stream import (
    FOLLOW_WINDOWS_DEFAULT_NAME,
    FOLLOW_WINDOWS_DEFAULT_VALUE,
    AudioPipeline,
    is_follow_windows_default,
    resolve_valid_audio_devices,
)
from core.connection_manager import ConnectionState
from core.engine import SolenethEngine
from core.gui_bridge import GuiBridge
from core.session_lifecycle import SessionLifecycleManager
from core.ttrpg_service import TTRPGService


class TestAudioPipelineOutputHealth(unittest.TestCase):
    def setUp(self):
        with patch("sounddevice.query_devices") as mock_query:
            mock_query.return_value = {"default_samplerate": 48000.0, "name": "Mock Buds"}
            self.pipeline = AudioPipeline(input_device=0, output_device=0, mode="ptt")
            self.pipeline._running = True

    def test_output_callback_tracks_timestamp_and_status(self):
        outdata = np.zeros((512, 1), dtype=np.float32)
        self.assertEqual(self.pipeline._last_output_callback_time, 0.0)
        self.pipeline._output_callback(outdata, 512, None, "output underflow")
        self.assertGreater(self.pipeline._last_output_callback_time, 0.0)
        self.assertEqual(self.pipeline._last_output_status, "output underflow")
        self.assertEqual(self.pipeline._output_status_error_count, 1)

    def test_ensure_output_stream_healthy_detects_stalled_bluetooth_callback(self):
        mock_stream = MagicMock()
        mock_stream.active = True
        self.pipeline.out_stream = mock_stream
        now = time.monotonic()
        self.pipeline._output_stream_started_at = now - 10.0
        self.pipeline._last_output_callback_time = now - 3.0  # > 1.5s stall despite active=True
        self.pipeline._last_recovery_attempt_time = 0.0

        with patch.dict(os.environ, {"SOLENETH_TESTING": "0"}):
            with patch("core.audio_stream._reinitialize_portaudio") as mock_reinit:
                self.pipeline.ensure_output_stream_healthy()
                mock_reinit.assert_called_once()

                # Subsequent call within 2.0s should be rate-limited
                self.pipeline.ensure_output_stream_healthy()
                mock_reinit.assert_called_once()

    def test_ensure_output_stream_healthy_skips_when_callback_is_fresh(self):
        mock_stream = MagicMock()
        mock_stream.active = True
        self.pipeline.out_stream = mock_stream
        now = time.monotonic()
        self.pipeline._output_stream_started_at = now - 10.0
        self.pipeline._last_output_callback_time = now - 0.05

        with patch.dict(os.environ, {"SOLENETH_TESTING": "0"}):
            with patch("core.audio_stream._reinitialize_portaudio") as mock_reinit:
                self.pipeline.ensure_output_stream_healthy()
                mock_reinit.assert_not_called()


class TestSessionCompactorAndRotationContinuity(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.test_dir = tempfile.mkdtemp()
        self.chats_dir = os.path.join(self.test_dir, "chats")
        self.lifecycle = SessionLifecycleManager(chats_dir=self.chats_dir)

    def tearDown(self):
        shutil.rmtree(self.test_dir, ignore_errors=True)

    async def test_compactor_disables_thinking_budget_and_skips_thought_parts(self):
        mock_client = MagicMock()
        thought_part = MagicMock()
        thought_part.text = "internal reasoning"
        thought_part.thought = True
        answer_part = MagicMock()
        answer_part.text = "- Bullet 1\n- Bullet 2"
        answer_part.thought = False

        mock_candidate = MagicMock()
        mock_candidate.content.parts = [thought_part, answer_part]
        mock_resp = MagicMock()
        mock_resp.candidates = [mock_candidate]
        mock_client.aio.models.generate_content = AsyncMock(return_value=mock_resp)

        self.lifecycle.record_turn("user", "Ask the captain for weapons")
        self.lifecycle.record_turn("assistant", "Commander Quarterlight agrees.")

        summary = await self.lifecycle.generate_session_summary(client=mock_client, is_game_mode=False)
        self.assertEqual(summary, "- Bullet 1\n- Bullet 2")

        cfg = mock_client.aio.models.generate_content.call_args.kwargs["config"]
        self.assertGreaterEqual(cfg.max_output_tokens, 1024)
        self.assertIsNotNone(cfg.thinking_config)
        self.assertEqual(cfg.thinking_config.thinking_budget, 0)

    async def test_rotate_live_session_skips_turn_seeding_and_embeds_summary_in_system_instruction(self):
        async def _run_rotation(reason: str, reset_flag: bool):
            engine = SolenethEngine()
            engine.is_running = True
            engine._reset_context_flag = reset_flag
            engine.session_lifecycle = SessionLifecycleManager(chats_dir=self.chats_dir)
            engine.session_lifecycle.record_turn("user", "Ask captain")
            engine.session_lifecycle.record_turn("assistant", "Captain responds")
            engine.conn_mgr = MagicMock()
            engine.audio = MagicMock()
            engine.audio.is_output_empty.return_value = True
            engine.audio.is_speaking = False
            engine.audio._is_in_speech = False
            engine.audio_player.is_playing = False
            engine._active_cm = None
            engine._active_recv_task = None

            new_session = MagicMock()
            new_session.send_client_content = MagicMock()
            new_cm = MagicMock()
            new_cm.__aenter__ = AsyncMock(return_value=new_session)
            new_cm.__aexit__ = AsyncMock(return_value=None)
            mock_client = MagicMock()
            mock_client.aio.live.connect.return_value = new_cm

            with patch.object(engine.session_lifecycle, "generate_session_summary", new=AsyncMock(return_value="- Summary")), \
                 patch.object(engine, "_build_system_instruction", return_value="Base"), \
                 patch.object(engine, "_receive_loop", new=AsyncMock(return_value=None)):
                ok = await engine.rotate_live_session(
                    client=mock_client,
                    model_id="gemini-live-1",
                    kill_phrase="Soleneth stop",
                    agent_name="Soleneth",
                    reason=reason,
                )
                self.assertTrue(ok)
                new_session.send_client_content.assert_not_called()
                cfg = mock_client.aio.live.connect.call_args.kwargs["config"]
                sys_txt = cfg.system_instruction.parts[0].text
                return sys_txt

        lifecycle_sys = await _run_rotation("Lifecycle threshold after turn", False)
        reset_sys = await _run_rotation("User Context Reset", True)
        self.assertIn("- Summary", lifecycle_sys)
        self.assertNotIn("- Summary", reset_sys)

    def test_reconnect_continuity_instruction_preserves_summary_and_recent_turns(self):
        mgr = SessionLifecycleManager(chats_dir=self.chats_dir)
        mgr.last_summary = "- Prior topic: 577 Foundation English Paper Piecing Wreath Ornament workshop."
        mgr.record_turn("user", "Tell me about the 577 Foundation event.")
        mgr.record_turn("assistant", "It runs Saturday from 9am to noon.")
        inst = mgr.build_reconnect_continuity_instruction("Base prompt")
        self.assertIn("577 Foundation English Paper Piecing Wreath Ornament", inst)
        self.assertIn("RECENT CONVERSATION TURNS", inst)
        self.assertIn("Saturday from 9am to noon", inst)

    async def test_rotate_live_session_opts_into_fresh_resumption_handle_and_keeps_summary(self):
        engine = SolenethEngine()
        engine.is_running = True
        engine._reset_context_flag = False
        engine._session_resumption_handle = "stale_old_handle"
        engine.session_lifecycle = SessionLifecycleManager(chats_dir=self.chats_dir)
        engine.session_lifecycle.record_turn("user", "577 event details")
        engine.session_lifecycle.record_turn("assistant", "Workshop on Saturday.")
        engine.conn_mgr = MagicMock()
        engine.audio = MagicMock()
        engine.audio.is_output_empty.return_value = True
        engine.audio.is_speaking = False
        engine.audio._is_in_speech = False
        engine.audio_player.is_playing = False
        engine._active_cm = None
        engine._active_recv_task = None

        new_session = MagicMock()
        new_cm = MagicMock()
        new_cm.__aenter__ = AsyncMock(return_value=new_session)
        new_cm.__aexit__ = AsyncMock(return_value=None)
        mock_client = MagicMock()
        mock_client.aio.live.connect.return_value = new_cm

        engine.session_lifecycle.last_summary = "- 577 Foundation workshop"
        with patch.object(engine.session_lifecycle, "generate_session_summary", new=AsyncMock(return_value="- 577 Foundation workshop")), \
             patch.object(engine, "_build_system_instruction", return_value="Base"), \
             patch.object(engine, "_receive_loop", new=AsyncMock(return_value=None)):
            ok = await engine.rotate_live_session(
                client=mock_client,
                model_id="gemini-live-1",
                kill_phrase="Soleneth stop",
                agent_name="Soleneth",
                reason="Lifecycle threshold after turn",
            )
        self.assertTrue(ok)
        cfg = mock_client.aio.live.connect.call_args.kwargs["config"]
        self.assertIsNotNone(cfg.session_resumption)
        self.assertIsNone(cfg.session_resumption.handle)
        self.assertIn("577 Foundation workshop", engine.session_lifecycle.last_summary)
        self.assertGreaterEqual(len(engine.session_lifecycle.turn_history), 2)


class TestEngineAudioTelemetryAndDMDirectives(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.test_dir = tempfile.mkdtemp()
        self.manifest_path = os.path.join(self.test_dir, "campaigns.json")
        self.data_dir = os.path.join(self.test_dir, "campaigns")

    def tearDown(self):
        shutil.rmtree(self.test_dir, ignore_errors=True)

    async def test_receive_loop_warns_when_turn_has_text_but_silent_audio(self):
        engine = SolenethEngine()
        engine.is_running = True
        engine.audio = MagicMock()
        engine.audio.is_output_empty.return_value = True
        engine.audio.is_speaking = False
        engine.session_lifecycle = SessionLifecycleManager(chats_dir=self.test_dir)
        engine.conn_mgr = MagicMock()

        silent_pcm = np.zeros(480, dtype=np.int16).tobytes()
        part = MagicMock()
        part.inline_data = MagicMock(data=silent_pcm)
        part.text = None
        server_content = MagicMock()
        server_content.model_turn = MagicMock(parts=[part])
        server_content.output_transcription = MagicMock(text="Commander Quarterlight speaks.")
        server_content.input_transcription = None
        server_content.grounding_metadata = None
        server_content.interrupted = False
        server_content.turn_complete = True

        resp = MagicMock()
        resp.tool_call = None
        resp.session_resumption_update = None
        resp.go_away = None
        resp.server_content = server_content

        class FakeSession:
            async def receive(self):
                yield resp
                engine.is_running = False

        with patch("core.engine.logger") as mock_logger:
            await engine._async_receive_loop(
                session=FakeSession(),
                kill_phrase="",
                agent_name="Soleneth",
            )
            mock_logger.warning.assert_any_call(
                "[AUDIO_OUT] Turn produced text (30 chars) with empty/silent audio (chunks=1, peak=0.0000)!"
            )

    def test_dm_prompt_and_workspace_message_include_autonomous_reward_directive(self):
        service = TTRPGService(data_dir=self.data_dir, manifest_path=self.manifest_path)
        service.create_campaign(
            title="Reward Test",
            system_preset="dnd_5e",
            gm_mode="interactive_narrator",
            setting_overview="Baldur's Gate",
            tone="Gritty",
            campaign_id="reward_test",
        )
        service.add_character({"name": "Joe", "archetype": "Barbarian 20", "level": 20})

        gm_prompt = service.build_gm_context_prompt()
        self.assertIn("AUTONOMOUS DM GEAR & REWARD BESTOWAL", gm_prompt)
        self.assertIn("manage_party_inventory", gm_prompt)

        # Also verify GuiBridge.send_workspace_message wraps with autonomous loot directive
        mock_engine = MagicMock()
        mock_engine.is_running = True
        mock_engine.active_workspace_type = "campaign"
        mock_engine.active_workspace_context_id = "reward_test"
        mock_engine.send_text = MagicMock(return_value="mock_coro")

        bridge = GuiBridge.__new__(GuiBridge)
        bridge._engine = mock_engine
        bridge.ttrpg_service = service
        bridge._loop = asyncio.new_event_loop()
        bridge.set_ttrpg_session_active = MagicMock()
        try:
            with patch("asyncio.run_coroutine_threadsafe") as mock_run_ts:
                res = bridge.send_workspace_message(
                    "campaign",
                    "reward_test",
                    "Joe uses Charisma to ask for weapons for each character's class",
                )
                self.assertTrue(res["success"])
                sent_prompt = mock_engine.send_text.call_args.args[0]
                self.assertIn("AUTONOMOUS REWARD & LOOT BESTOWAL", sent_prompt)
                self.assertIn("manage_party_inventory", sent_prompt)
                mock_run_ts.assert_called_once()
        finally:
            bridge._loop.close()


class TestAudioHotplugPreservesUserChoice(unittest.TestCase):
    def test_resolve_valid_audio_devices_keeps_named_device_with_default_tag(self):
        fake_avail = {
            "inputs": [
                {"index": 12, "name": "Microphone (Realtek USB Audio)", "is_default": True},
                {"index": 4, "name": "Headphones Mic (HyperX Cloud)", "is_default": False},
            ],
            "outputs": [
                {"index": 15, "name": "Speakers (Realtek USB Audio)", "is_default": True},
                {"index": 8, "name": "Headphones (HyperX Cloud)", "is_default": False},
            ],
        }
        with patch("core.audio_stream.get_available_audio_devices", return_value=fake_avail):
            in_idx, out_idx = resolve_valid_audio_devices(
                configured_in=4,
                configured_out=8,
                configured_in_name="Headphones Mic (HyperX Cloud) [Default] (48kHz)",
                configured_out_name="Headphones (HyperX Cloud) [Default] (48kHz)",
            )
        self.assertEqual(in_idx, 4)
        self.assertEqual(out_idx, 8)

    def test_resolve_valid_audio_devices_falls_back_when_unplugged(self):
        fake_avail = {
            "inputs": [
                {"index": 12, "name": "Microphone (Realtek USB Audio)", "is_default": True},
            ],
            "outputs": [
                {"index": 15, "name": "Speakers (Realtek USB Audio)", "is_default": True},
            ],
        }
        with patch("core.audio_stream.get_available_audio_devices", return_value=fake_avail):
            in_idx, out_idx = resolve_valid_audio_devices(
                configured_in=4,
                configured_out=8,
                configured_in_name="Headphones Mic (HyperX Cloud) [Default] (48kHz)",
                configured_out_name="Headphones (HyperX Cloud) [Default] (48kHz)",
            )
        self.assertEqual(in_idx, 12)
        self.assertEqual(out_idx, 15)

    def test_sync_active_audio_devices_preserves_headphones_when_windows_default_switches_to_reverb(self):
        test_dir = tempfile.mkdtemp()
        try:
            bridge = GuiBridge.__new__(GuiBridge)
            bridge._last_audio_fp = (
                (("hp_in", "Headphones Mic (HyperX)", True),),
                (("hp_out", "Headphones (HyperX)", True),),
            )
            bridge._config_path = os.path.join(test_dir, "config.json")
            bridge._config = {
                "audio": {
                    "input_device_index": 4,
                    "input_device_name": "Headphones Mic (HyperX) [Default] (48kHz)",
                    "output_device_index": 8,
                    "output_device_name": "Headphones (HyperX) [Default] (48kHz)",
                }
            }
            bridge._on_engine_event = MagicMock()
            bridge._engine = MagicMock()
            bridge._engine.audio = MagicMock()
            bridge._engine.audio.input_device = 4
            bridge._engine.audio.output_device = 8

            # SteamVR makes HP Reverb the Windows default, while HyperX headphones remain connected
            new_fp = (
                (("reverb_in", "Microphone (HP Reverb G2)", True), ("hp_in", "Headphones Mic (HyperX)", False)),
                (("reverb_out", "Speakers (HP Reverb G2)", True), ("hp_out", "Headphones (HyperX)", False)),
            )
            avail_with_reverb = {
                "inputs": [
                    {
                        "index": 20,
                        "name": "Microphone (HP Reverb G2)",
                        "device_id": "reverb_in",
                        "label": "Microphone (HP Reverb G2) [Default] (48kHz)",
                        "is_default": True,
                    },
                    {
                        "index": 4,
                        "name": "Headphones Mic (HyperX)",
                        "device_id": "hp_in",
                        "label": "Headphones Mic (HyperX) (48kHz)",
                        "is_default": False,
                    },
                ],
                "outputs": [
                    {
                        "index": 21,
                        "name": "Speakers (HP Reverb G2)",
                        "device_id": "reverb_out",
                        "label": "Speakers (HP Reverb G2) [Default] (48kHz)",
                        "is_default": True,
                    },
                    {
                        "index": 8,
                        "name": "Headphones (HyperX)",
                        "device_id": "hp_out",
                        "label": "Headphones (HyperX) (48kHz)",
                        "is_default": False,
                    },
                ],
            }
            with patch("core.gui_bridge.get_windows_audio_fingerprint", return_value=new_fp), \
                 patch("core.gui_bridge.get_available_audio_devices", return_value=avail_with_reverb):
                bridge._sync_active_audio_devices()

            self.assertEqual(bridge._config["audio"]["input_device_index"], 4)
            self.assertEqual(bridge._config["audio"]["output_device_index"], 8)
            bridge._engine.audio.switch_devices.assert_not_called()

            # Now unplug HyperX headphones: should fall back to current Windows default (Reverb)
            unplugged_fp = (
                (("reverb_in", "Microphone (HP Reverb G2)", True),),
                (("reverb_out", "Speakers (HP Reverb G2)", True),),
            )
            avail_unplugged = {
                "inputs": [avail_with_reverb["inputs"][0]],
                "outputs": [avail_with_reverb["outputs"][0]],
            }
            with patch("core.gui_bridge.get_windows_audio_fingerprint", return_value=unplugged_fp), \
                 patch("core.gui_bridge.get_available_audio_devices", return_value=avail_unplugged):
                bridge._sync_active_audio_devices()

            self.assertEqual(bridge._config["audio"]["input_device_index"], 20)
            self.assertEqual(bridge._config["audio"]["output_device_index"], 21)
            bridge._engine.audio.switch_devices.assert_called_once_with(20, 21)
        finally:
            shutil.rmtree(test_dir, ignore_errors=True)

    def test_is_follow_windows_default_distinguishes_sentinel_from_pinned_default_label(self):
        self.assertTrue(is_follow_windows_default(""))
        self.assertTrue(is_follow_windows_default("System Default"))
        self.assertTrue(is_follow_windows_default(FOLLOW_WINDOWS_DEFAULT_NAME))
        self.assertTrue(is_follow_windows_default(FOLLOW_WINDOWS_DEFAULT_VALUE))
        self.assertTrue(is_follow_windows_default("Follow Windows Default (Currently: Speakers)"))
        self.assertFalse(is_follow_windows_default("Headphones (HyperX Cloud) [Default] (48kHz)"))

    def test_resolve_valid_audio_devices_follows_windows_default(self):
        fake_avail = {
            "inputs": [
                {"index": 4, "name": "Headphones Mic (HyperX Cloud)", "is_default": False},
                {"index": 20, "name": "Microphone (Realtek USB2.0 Audio)", "is_default": True},
            ],
            "outputs": [
                {"index": 8, "name": "Headphones (HyperX Cloud)", "is_default": False},
                {"index": 21, "name": "Speakers (Realtek USB2.0 Audio)", "is_default": True},
            ],
        }
        with patch("core.audio_stream.get_available_audio_devices", return_value=fake_avail):
            in_idx, out_idx = resolve_valid_audio_devices(
                configured_in=4,
                configured_out=8,
                configured_in_name=FOLLOW_WINDOWS_DEFAULT_NAME,
                configured_out_name=FOLLOW_WINDOWS_DEFAULT_NAME,
            )
        self.assertEqual(in_idx, 20)
        self.assertEqual(out_idx, 21)

    def test_sync_active_audio_devices_follows_windows_default_when_reverb_connects(self):
        test_dir = tempfile.mkdtemp()
        try:
            bridge = GuiBridge.__new__(GuiBridge)
            bridge._last_audio_fp = (
                (("dac_in", "Headset Microphone (GameDAC)", True),),
                (("dac_out", "Headset Earphone (GameDAC Hi-Res)", True),),
            )
            bridge._config_path = os.path.join(test_dir, "config.json")
            bridge._config = {
                "audio": {
                    "input_device_index": 4,
                    "input_device_name": FOLLOW_WINDOWS_DEFAULT_NAME,
                    "output_device_index": 8,
                    "output_device_name": FOLLOW_WINDOWS_DEFAULT_NAME,
                }
            }
            bridge._on_engine_event = MagicMock()
            bridge._engine = MagicMock()
            bridge._engine.audio = MagicMock()
            bridge._engine.audio.input_device = 4
            bridge._engine.audio.output_device = 8
            bridge._engine.audio_ducking_service = MagicMock()

            new_fp = (
                (("reverb_in", "Microphone (Realtek USB2.0 Audio)", True), ("dac_in", "Headset Microphone (GameDAC)", False)),
                (("reverb_out", "Speakers (Realtek USB2.0 Audio)", True), ("dac_out", "Headset Earphone (GameDAC Hi-Res)", False)),
            )
            avail_with_reverb = {
                "inputs": [
                    {
                        "index": 20,
                        "name": "Microphone (Realtek USB2.0 Audio)",
                        "device_id": "reverb_in",
                        "label": "Microphone (Realtek USB2.0 Audio) [Default] (48kHz)",
                        "is_default": True,
                    },
                    {
                        "index": 4,
                        "name": "Headset Microphone (GameDAC)",
                        "device_id": "dac_in",
                        "label": "Headset Microphone (GameDAC) (48kHz)",
                        "is_default": False,
                    },
                ],
                "outputs": [
                    {
                        "index": 21,
                        "name": "Speakers (Realtek USB2.0 Audio)",
                        "device_id": "reverb_out",
                        "label": "Speakers (Realtek USB2.0 Audio) [Default] (48kHz)",
                        "is_default": True,
                    },
                    {
                        "index": 8,
                        "name": "Headset Earphone (GameDAC Hi-Res)",
                        "device_id": "dac_out",
                        "label": "Headset Earphone (GameDAC Hi-Res) (96kHz)",
                        "is_default": False,
                    },
                ],
            }
            with patch("core.gui_bridge.get_windows_audio_fingerprint", return_value=new_fp), \
                 patch("core.gui_bridge.get_available_audio_devices", return_value=avail_with_reverb):
                bridge._sync_active_audio_devices()

            self.assertEqual(bridge._config["audio"]["input_device_index"], 20)
            self.assertEqual(bridge._config["audio"]["output_device_index"], 21)
            self.assertEqual(bridge._config["audio"]["input_device_name"], FOLLOW_WINDOWS_DEFAULT_NAME)
            self.assertEqual(bridge._config["audio"]["output_device_name"], FOLLOW_WINDOWS_DEFAULT_NAME)
            bridge._engine.audio_ducking_service.restore_all.assert_called_once()
            bridge._engine.audio.switch_devices.assert_called_once_with(20, 21)
            event_payload = bridge._on_engine_event.call_args.args[1]
            self.assertEqual(event_payload["active_output_name"], "Speakers (Realtek USB2.0 Audio)")
            self.assertEqual(event_payload["selected_output_name"], FOLLOW_WINDOWS_DEFAULT_NAME)
        finally:
            shutil.rmtree(test_dir, ignore_errors=True)

    def test_set_audio_devices_switches_immediately_and_reports_failure(self):
        test_dir = tempfile.mkdtemp()
        try:
            bridge = GuiBridge.__new__(GuiBridge)
            bridge._config_lock = threading.RLock()
            bridge._config_path = os.path.join(test_dir, "config.json")
            bridge._config = {
                "audio": {
                    "input_device_index": 4,
                    "input_device_name": "Headset Microphone (GameDAC)",
                    "output_device_index": 8,
                    "output_device_name": "Headset Earphone (GameDAC Hi-Res)",
                }
            }
            bridge._engine = MagicMock()
            bridge._engine.audio = MagicMock()
            bridge._engine.audio.input_device = 4
            bridge._engine.audio.output_device = 8
            bridge._engine.audio.switch_devices.return_value = True
            bridge._engine.audio_ducking_service = MagicMock()

            fake_avail = {
                "inputs": [
                    {"index": 4, "name": "Headset Microphone (GameDAC)", "label": "Headset Microphone (GameDAC) (48kHz)", "is_default": False},
                    {"index": 20, "name": "Microphone (Realtek USB2.0 Audio)", "label": "Microphone (Realtek USB2.0 Audio) [Default] (48kHz)", "is_default": True},
                ],
                "outputs": [
                    {"index": 8, "name": "Headset Earphone (GameDAC Hi-Res)", "label": "Headset Earphone (GameDAC Hi-Res) (96kHz)", "is_default": False},
                    {"index": 21, "name": "Speakers (Realtek USB2.0 Audio)", "label": "Speakers (Realtek USB2.0 Audio) [Default] (48kHz)", "is_default": True},
                ],
            }
            with patch("core.gui_bridge.get_available_audio_devices", return_value=fake_avail):
                res = bridge.set_audio_devices(
                    input_device_index=FOLLOW_WINDOWS_DEFAULT_VALUE,
                    input_device_name=FOLLOW_WINDOWS_DEFAULT_NAME,
                    output_device_index=21,
                    output_device_name="Speakers (Realtek USB2.0 Audio)",
                )

            self.assertTrue(res["success"])
            self.assertEqual(res["input_device_index"], 20)
            self.assertEqual(res["input_device_name"], FOLLOW_WINDOWS_DEFAULT_NAME)
            self.assertEqual(res["output_device_index"], 21)
            self.assertEqual(res["active_output_name"], "Speakers (Realtek USB2.0 Audio)")
            bridge._engine.audio_ducking_service.restore_all.assert_called_once()
            bridge._engine.audio.switch_devices.assert_called_once_with(20, 21)

            bridge._engine.audio.input_device = 20
            bridge._engine.audio.output_device = 21
            bridge._engine.audio.switch_devices.return_value = False
            with patch("core.gui_bridge.get_available_audio_devices", return_value=fake_avail):
                fail_res = bridge.set_audio_devices(
                    input_device_index=4,
                    input_device_name="Headset Microphone (GameDAC)",
                    output_device_index=8,
                    output_device_name="Headset Earphone (GameDAC Hi-Res)",
                )
            self.assertFalse(fail_res["success"])
            self.assertIn("Could not open audio device", fail_res["error"])
        finally:
            shutil.rmtree(test_dir, ignore_errors=True)

    def test_settings_ui_auto_save_and_follow_default_wiring(self):
        root_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
        with open(os.path.join(root_dir, "ui", "static", "index.html"), "r", encoding="utf-8") as f:
            html = f.read()
        with open(os.path.join(root_dir, "ui", "static", "app.js"), "r", encoding="utf-8") as f:
            app_js = f.read()

        self.assertIn('id="settingsSaveToast"', html)
        self.assertIn('id="saveApiKeyBtn"', html)
        self.assertNotIn('id="btn-save-settings"', html)
        self.assertNotIn('id="saveSettingsBtn"', html)

        self.assertIn("__windows_default__", app_js)
        self.assertIn("set_audio_devices", app_js)
        self.assertIn("scheduleAutoSave", app_js)
        self.assertIn("showSettingsToast", app_js)
        self.assertNotIn("outDefaultChanged", app_js)
        self.assertNotIn("/\\[default\\]/i.test", app_js)


if __name__ == "__main__":
    unittest.main()
