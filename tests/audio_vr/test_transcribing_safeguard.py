"""
Unit tests for Transcribing Safeguard and Session Rotation Watchdog:
- Verifies watchdog recovers from orphaned 'transcribing' UI state
- Verifies rotate_live_session resets transcribing flag and notifies listening
- Verifies session lifecycle duration threshold is <= 450s to preempt server GoAway
"""

import time
import unittest
from unittest.mock import MagicMock, AsyncMock, patch
from core.session_lifecycle import DEFAULT_MAX_DURATION_SECONDS, SessionLifecycleManager


class TestTranscribingSafeguard(unittest.TestCase):

    def test_default_duration_preempts_goaway(self):
        """Verifies session rotation threshold is strictly <= 450s (7.5m) to preempt Google's 540s GoAway signal."""
        self.assertLessEqual(DEFAULT_MAX_DURATION_SECONDS, 450.0)
        mgr = SessionLifecycleManager()
        self.assertLessEqual(mgr.rotation_threshold_duration, 450.0)

    def test_watchdog_recovers_orphaned_transcribing_state(self):
        """Verifies that if transcribing state exceeds timeout (>10s), watchdog recovers to listening."""
        from core.engine import SolenethEngine

        mock_config = {
            "api": {
                "agent_name": "Soleneth",
                "live_model_id": "gemini-3.1-flash-live-preview",
                "voice_name": "Aoede"
            }
        }
        with patch.object(SolenethEngine, "__init__", lambda self, *args, **kwargs: None):
            engine = SolenethEngine()
            engine._is_transcribing = True
            engine._transcribing_start_time = time.time() - 15.0  # 15 seconds ago
            engine.is_running = True
            engine.conn_mgr = MagicMock()
            engine.conn_mgr.state = MagicMock()
            engine.conn_mgr.last_heartbeat_ts = time.time()
            engine.config_getter = MagicMock(return_value=mock_config)
            engine.notify = MagicMock()
            engine._stop_watchdog = MagicMock()
            # Allow one complete iteration before terminating
            engine._stop_watchdog.is_set.side_effect = [False, False, True]

            with patch("time.sleep", return_value=None):
                engine._connection_watchdog_loop()

            self.assertFalse(engine._is_transcribing)
            engine.notify.assert_any_call("status", {"state": "listening", "message": "Soleneth is listening..."})

    def test_watchdog_does_not_timeout_during_tool_execution(self):
        """Verifies that watchdog does NOT abort transcribing or rotate session if a tool is executing."""
        from core.engine import SolenethEngine

        mock_config = {
            "api": {
                "agent_name": "Soleneth",
                "live_model_id": "gemini-3.1-flash-live-preview",
                "voice_name": "Aoede"
            }
        }
        with patch.object(SolenethEngine, "__init__", lambda self, *args, **kwargs: None):
            engine = SolenethEngine()
            engine._is_transcribing = True
            engine._transcribing_start_time = time.time() - 25.0  # 25 seconds ago
            engine.is_tool_executing = True
            engine.is_running = True
            engine.conn_mgr = MagicMock()
            engine.conn_mgr.state = MagicMock()
            engine.conn_mgr.last_heartbeat_ts = time.time()
            engine.config_getter = MagicMock(return_value=mock_config)
            engine.notify = MagicMock()
            engine.request_live_session_rotation = MagicMock()
            engine._stop_watchdog = MagicMock()
            engine._stop_watchdog.is_set.side_effect = [False, False, True]

            with patch("time.sleep", return_value=None):
                engine._connection_watchdog_loop()

            # Should remain untouched because tool is executing
            self.assertTrue(engine._is_transcribing)
            engine.request_live_session_rotation.assert_not_called()

    def test_local_ptt_fast_path_and_empty_stt_clear_transcribing_state(self):
        """Fast-path local interception and empty STT must clear _is_transcribing immediately."""
        import asyncio
        from types import SimpleNamespace
        from core.engine import SolenethEngine

        async def _run_case(transcript_text: str, intercepted: bool):
            with patch.object(SolenethEngine, "__init__", lambda self, *args, **kwargs: None):
                engine = SolenethEngine()
                engine.is_running = True
                engine._pipeline_switch_requested = False
                engine._is_transcribing = True
                engine._transcribing_start_time = time.time() - 1.0
                engine._in_active_turn = True
                engine.notify = MagicMock()
                engine._should_use_local_game_stt = MagicMock(return_value=True)
                engine._apply_active_game_stt_corrections = MagicMock(side_effect=lambda t, **kw: t)
                engine._speak_feedback = AsyncMock()
                engine.telemetry_service = None
                engine._text_queue = asyncio.Queue()

                q = asyncio.Queue()
                await q.put(b"RIFF" + b"\x00" * 1200)
                engine.audio = SimpleNamespace(utterance_queue=q)

                ge = MagicMock()
                ge.intercept_voice_turn_async = AsyncMock(
                    return_value=SimpleNamespace(
                        handled=intercepted,
                        action_type="fast_path_macro",
                        user_message="Supercruise engaged",
                        tts_message="",
                        skip_llm=True,
                        requires_context_reset=False,
                        details={},
                    )
                )
                engine.game_engine = ge

                fake_stt = MagicMock()
                fake_stt.model_info = {"model_kind": "sherpa_onnx"}
                fake_stt.transcribe_wav_bytes = MagicMock(return_value=(transcript_text, 12.0))

                async def _stop_after_one():
                    while not q.empty():
                        await asyncio.sleep(0.01)
                    await asyncio.sleep(0.05)
                    engine.is_running = False

                with patch("core.local_stt.get_local_game_stt", return_value=fake_stt), \
                     patch("core.local_stt.LocalGameSTT.wav_peak_rms", return_value=0.001):
                    await asyncio.gather(
                        engine._local_game_ptt_frontend_worker(agent_name="Soleneth"),
                        _stop_after_one(),
                    )
                return engine

        eng_fast = asyncio.run(_run_case("Supercruise.", intercepted=True))
        self.assertFalse(eng_fast._is_transcribing)
        self.assertEqual(eng_fast._transcribing_start_time, 0.0)
        self.assertFalse(eng_fast._in_active_turn)
        eng_fast.notify.assert_any_call("status", {"state": "standby", "message": "Soleneth is ready (Push-to-Talk)."})

        eng_empty = asyncio.run(_run_case("", intercepted=False))
        self.assertFalse(eng_empty._is_transcribing)
        self.assertEqual(eng_empty._transcribing_start_time, 0.0)
        self.assertFalse(eng_empty._in_active_turn)
        eng_empty.notify.assert_any_call("status", {"state": "standby", "message": "Soleneth is ready (Push-to-Talk)."})

    def test_silent_fast_path_hud_does_not_show_thinking(self):
        """Silent instant commands must not leave Desktop/Companion HUD stuck on Thinking."""
        from pathlib import Path

        repo_root = Path(__file__).resolve().parents[2]
        overlay_html = (repo_root / "ui" / "static" / "overlay.html").read_text(encoding="utf-8")
        # resetNormalTurn should not eagerly render "Thinking..." before LLM is invoked
        reset_idx = overlay_html.index("function resetNormalTurn(userText)")
        reset_end = overlay_html.index("function updateNormalUserText(", reset_idx)
        reset_body = overlay_html[reset_idx:reset_end]
        self.assertNotIn("Thinking...", reset_body)
        # setStatus renders "Thinking..." only when state === "thinking"
        self.assertIn('if (state === "thinking" && normalTurnState === "listening" && !normalAgentHasChunk && normalAgentText)', overlay_html)
        self.assertIn('else if (data.type === "system" || data.type === "tool")', overlay_html)
        self.assertIn("completeNormalTurn(data.content);", overlay_html)

        # Companion HUD maps transcribing to 'Transcribing', not 'Thinking'
        companion_js = (repo_root / "ui" / "static" / "companion.js").read_text(encoding="utf-8")
        self.assertIn("transcribing: { label: 'Transcribing', colorKey: 'thinking' }", companion_js)
        self.assertNotIn("transcribing: { label: 'Thinking'", companion_js)

        # Economy loop skip_llm returns to PTT standby when audio.mode == "ptt"
        engine_py = (repo_root / "core" / "engine.py").read_text(encoding="utf-8").replace("\r\n", "\n")
        economy_skip_anchor = "if intercept.skip_llm:\n                            self._clear_transcribing_state()"
        skip_idx = engine_py.index(economy_skip_anchor)
        skip_snippet = engine_py[skip_idx:skip_idx + 500]
        self.assertIn('getattr(self.audio, "mode", "") == "ptt"', skip_snippet)
        self.assertIn('{"state": "standby", "message": f"{agent_name} is ready (Push-to-Talk)."}', skip_snippet)


if __name__ == "__main__":
    unittest.main()
