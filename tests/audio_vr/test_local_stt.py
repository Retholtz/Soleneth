"""Unit tests and real CPU latency benchmark for Phase 1 LocalGameSTT (sherpa-onnx)."""

import io
import pathlib
import unittest
import wave

import numpy as np

from core.local_stt import LocalGameSTT, _resolve_stt_model_dir


class TestLocalGameSTT(unittest.TestCase):
    def test_model_dir_and_cpu_transcription_benchmark(self):
        mdir = _resolve_stt_model_dir()
        self.assertIsNotNone(mdir, "Expected models/stt/sherpa-onnx-moonshine-tiny-en-int8 to be present")

        stt = LocalGameSTT(num_threads=2)
        if not stt.is_available():
            self.skipTest("sherpa_onnx not installed in this interpreter (run with .venv\\Scripts\\python.exe)")

        self.assertTrue(stt.ensure_loaded())
        self.assertEqual(stt.model_info["provider"], "cpu")
        self.assertIn(stt.model_info["model_kind"], ("parakeet_tdt_int8", "moonshine_v1_int8", "moonshine_v2_int8"))

        # Transcribe real bundled English speech sample 0.wav & verify accuracy + speed
        wav_path = mdir / "test_wavs" / "0.wav"
        self.assertTrue(wav_path.is_file())
        wav_bytes = wav_path.read_bytes()

        # Warm call + timed call
        text1, ms1 = stt.transcribe_wav_bytes(wav_bytes)
        text2, ms2 = stt.transcribe_wav_bytes(wav_bytes)
        print(f"\n[BENCHMARK] {stt.model_info['model_kind']} 0.wav -> '{text2}' | cold={ms1:.1f}ms | warm={ms2:.1f}ms")

        self.assertTrue(len(text2) > 10, f"Unexpected empty/short transcript: '{text2}'")
        # CPU inference on 6.6s sample should stay well under 1500ms
        self.assertLess(ms2, 1500.0)

        # Also verify raw PCM16 silence returns cleanly without crashing
        silence = np.zeros(16000, dtype=np.int16).tobytes()
        buf = io.BytesIO()
        with wave.open(buf, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(16000)
            wf.writeframes(silence)
        s_txt, s_ms = stt.transcribe_wav_bytes(buf.getvalue())
        self.assertIsInstance(s_txt, str)
        self.assertGreaterEqual(s_ms, 0.0)

    def test_phase2_engine_isolation_game_mode_only(self):
        """
        Verifies Phase 2 isolation:
        - `_should_use_local_game_stt()` returns False in Chat Windows, Projects, and TTRPG.
        - Returns True ONLY when Game Mode is active (and PTT mode when `require_ptt=True`).
        """
        from unittest.mock import MagicMock, patch
        from core.engine import SolenethEngine

        with patch("core.engine.DesktopNotificationWatcher", return_value=MagicMock()), \
             patch("core.engine.LiveStreamService", return_value=MagicMock()), \
             patch("core.engine.SteamService", return_value=MagicMock()), \
             patch("core.engine.GameEngine", return_value=MagicMock()):
            eng = SolenethEngine(config_getter=lambda: {"audio": {"mode": "ptt"}})

        eng.game_engine.is_game_mode_active.return_value = False
        eng.game_mgr = MagicMock()
        eng.game_mgr.is_game_mode_active.return_value = False

        # 1. Desktop Chat / Projects (Game Mode OFF) -> MUST be False!
        self.assertFalse(eng._should_use_local_game_stt(require_ptt=False))
        self.assertFalse(eng._should_use_local_game_stt(require_ptt=True))

        # 2. TTRPG active (even if game_mode_active mocked True) -> MUST be False!
        eng._ttrpg_session_active = True
        eng.game_engine.is_game_mode_active.return_value = True
        self.assertFalse(eng._should_use_local_game_stt(require_ptt=False))
        self.assertFalse(eng._should_use_local_game_stt(require_ptt=True))

        # 3. Game Mode active + PTT -> True whenever local STT is available in this venv
        eng._ttrpg_session_active = False
        from core.local_stt import get_local_game_stt
        expected = get_local_game_stt().is_available()
        self.assertEqual(eng._should_use_local_game_stt(require_ptt=True), expected)
        self.assertEqual(eng._should_use_local_game_stt(require_ptt=False), expected)

        # 4. Modular / Economy mode must never open a Live WebSocket on PTT/speech_detected
        eng.is_running = True
        eng._active_pipeline_mode = "modular"
        eng._loop = MagicMock(is_running=MagicMock(return_value=True))
        eng._ensure_live_connected = MagicMock()
        eng.request_live_session_connect(reason="Speech detected")
        eng._ensure_live_connected.assert_not_called()

    def test_ptt_preroll_trailing_silence_keyclick_and_quiet_mic(self):
        """Regression test for real PTT WAVs: 1.5s pre-roll + key click + quiet speech + 4.5s trailing silence."""
        mdir = _resolve_stt_model_dir()
        stt = LocalGameSTT(num_threads=4)
        if not stt.is_available():
            self.skipTest("sherpa_onnx not installed in this interpreter")
        self.assertTrue(stt.ensure_loaded())

        wav_path = mdir / "test_wavs" / "0.wav"
        with wave.open(str(wav_path), "rb") as wf:
            sr = wf.getframerate()
            x = np.frombuffer(wf.readframes(wf.getnframes()), dtype=np.int16).astype(np.float32) / 32768.0

        short = x[: int(sr * 1.5)]
        ref_txt, _ = stt.transcribe_samples(short, sr)
        ref_words = [w.strip(".,!?;:'\"").lower() for w in ref_txt.split() if len(w.strip(".,!?;:'\"")) >= 3]
        self.assertTrue(len(ref_words) >= 1, f"Expected reference words from short clip, got '{ref_txt}'")
        key_word = ref_words[0]
        rng = np.random.default_rng(7)

        # Case A: 1.5s pre-roll (with a 20ms key-click spike) + 1.5s speech + 4.5s trailing silence
        padded = np.concatenate([
            np.zeros(int(sr * 1.5), np.float32),
            short,
            np.zeros(int(sr * 4.5), np.float32),
        ])
        padded[int(sr * 0.20) : int(sr * 0.215)] = 0.35  # sharp PTT button click
        txt_a, ms_a = stt.transcribe_samples(padded, sr)
        print(f"\n[PTT REGRESSION A] 7.5s padded + keyclick -> '{txt_a}' ({ms_a:.1f}ms)")
        self.assertIn(key_word, txt_a.lower())
        self.assertLess(ms_a, 800.0)

        # Case B: Quiet VR headset mic (~0.04 RMS) + room noise + 2.0s leading & trailing silence
        quiet = np.concatenate([
            np.zeros(int(sr * 2.0), np.float32),
            short * 0.15,
            np.zeros(int(sr * 3.5), np.float32),
        ]) + rng.normal(0.0, 0.002, int(sr * 7.0)).astype(np.float32)
        txt_b, ms_b = stt.transcribe_samples(quiet, sr)
        print(f"[PTT REGRESSION B] 7.0s quiet VR mic -> '{txt_b}' ({ms_b:.1f}ms)")
        self.assertIn(key_word, txt_b.lower())

        # Case C: Two speech bursts separated by a 2.5s internal pause
        part1 = x[: int(sr * 1.5)]
        part2 = x[int(sr * 1.6) : int(sr * 3.1)]
        ref2_txt, _ = stt.transcribe_samples(part2, sr)
        ref2_words = [w.strip(".,!?;:'\"").lower() for w in ref2_txt.split() if len(w.strip(".,!?;:'\"")) >= 4]
        two_burst = np.concatenate([
            np.zeros(int(sr * 1.2), np.float32),
            part1,
            np.zeros(int(sr * 2.5), np.float32),
            part2,
            np.zeros(int(sr * 1.5), np.float32),
        ])
        txt_c, ms_c = stt.transcribe_samples(two_burst, sr)
        print(f"[PTT REGRESSION C] two bursts w/ 2.5s pause -> '{txt_c}' ({ms_c:.1f}ms)")
        self.assertIn(key_word, txt_c.lower())
        if ref2_words:
            self.assertTrue(any(w in txt_c.lower() for w in ref2_words), f"Expected one of {ref2_words} in '{txt_c}'")

    def test_fuzzy_macro_matcher_accuracy_and_safety(self):
        from core.game_macro_runner import _fuzzy_match_phrase

        cands = {
            "night vision": "nv",
            "engage frame shift drive": "fsd",
            "request docking": "dock",
            "landing gear": "gear",
        }
        # Minor STT slips should match
        hit1 = _fuzzy_match_phrase("night version", cands)
        self.assertIsNotNone(hit1)
        self.assertEqual(hit1[0], "night vision")

        hit2 = _fuzzy_match_phrase("engage home shift drive", cands)
        self.assertIsNotNone(hit2)
        self.assertEqual(hit2[0], "engage frame shift drive")

        # Unrelated conversational queries MUST NOT match
        self.assertIsNone(_fuzzy_match_phrase("what is my current fuel level", cands))
        self.assertIsNone(_fuzzy_match_phrase("find the nearest station with steel", cands))
        self.assertIsNone(_fuzzy_match_phrase("hello there", cands))

    def test_four_state_local_stt_and_economy_routing_matrix(self):
        """Verifies all 4 combinations of (local_stt_enabled, economy_mode) + non-English bypass + isolation."""
        import os
        import tempfile
        from unittest.mock import MagicMock, patch
        from core.engine import SolenethEngine
        from core.game_manager import GameManager
        from core.local_stt import get_local_game_stt

        stt_avail = get_local_game_stt().is_available()
        with tempfile.TemporaryDirectory() as td:
            gm = GameManager(profiles_path=os.path.join(td, "profiles.json"))
            gm.data["profiles"]["g1"] = {"id": "g1", "display_name": "Test Game"}
            gm.data["active_profile"] = "g1"
            gm.game_mode_enabled = True
            gm.user_override_game_mode = True

            # Default local_stt_enabled should be True
            self.assertTrue(gm.get_local_stt_enabled("g1"))

            pref_lang = ["en-US"]
            with patch("core.engine.DesktopNotificationWatcher", return_value=MagicMock()), \
                 patch("core.engine.LiveStreamService", return_value=MagicMock()), \
                 patch("core.engine.SteamService", return_value=MagicMock()), \
                 patch("core.engine.GameEngine", return_value=MagicMock()):
                eng = SolenethEngine(
                    config_getter=lambda: {
                        "audio": {"mode": "ptt", "preferred_language": pref_lang[0]},
                        "api": {"agent_name": "Soleneth"},
                    }
                )
            eng.game_mgr = gm
            eng.game_engine.is_game_mode_active.return_value = True

            # State 1: Local STT ON + Economy ON -> modular + local STT active
            gm.set_local_stt_enabled("g1", True)
            gm.set_economy_mode("g1", True)
            self.assertEqual(eng._desired_pipeline_mode(), "modular")
            self.assertEqual(eng._should_use_local_game_stt(require_ptt=True), stt_avail)

            # State 2: Local STT ON + Economy OFF -> live + local STT active
            gm.set_local_stt_enabled("g1", True)
            gm.set_economy_mode("g1", False)
            self.assertEqual(eng._desired_pipeline_mode(), "live")
            self.assertEqual(eng._should_use_local_game_stt(require_ptt=True), stt_avail)

            # State 3: Local STT OFF + Economy ON -> modular + local STT disabled
            gm.set_local_stt_enabled("g1", False)
            gm.set_economy_mode("g1", True)
            self.assertEqual(eng._desired_pipeline_mode(), "modular")
            self.assertFalse(eng._should_use_local_game_stt(require_ptt=True))
            self.assertFalse(eng._should_use_local_game_stt(require_ptt=False))

            # State 4: Local STT OFF + Economy OFF -> live + local STT disabled
            gm.set_local_stt_enabled("g1", False)
            gm.set_economy_mode("g1", False)
            self.assertEqual(eng._desired_pipeline_mode(), "live")
            self.assertFalse(eng._should_use_local_game_stt(require_ptt=True))

            # Non-English auto-bypass even when local_stt_enabled=True
            gm.set_local_stt_enabled("g1", True)
            pref_lang[0] = "es-ES"
            self.assertFalse(eng._should_use_local_game_stt(require_ptt=False))
            self.assertFalse(eng._should_use_local_game_stt(require_ptt=True))

            # Non-Game Mode isolation (Chat Windows, Projects, TTRPG)
            pref_lang[0] = "en-US"
            gm.user_override_game_mode = False
            gm.game_mode_enabled = False
            eng.game_engine.is_game_mode_active.return_value = False
            self.assertFalse(eng._should_use_local_game_stt(require_ptt=False))
            gm.game_mode_enabled = True
            gm.user_override_game_mode = True
            eng.game_engine.is_game_mode_active.return_value = True
            eng._ttrpg_session_active = True
            self.assertFalse(eng._should_use_local_game_stt(require_ptt=False))

    def test_parakeet_off_economy_off_triggers_live_ptt_connect(self):
        """With Parakeet OFF + Economy OFF, set_ptt(True) connects Live WS immediately without Parakeet."""
        from unittest.mock import MagicMock, patch
        from core.engine import SolenethEngine

        with patch("core.engine.DesktopNotificationWatcher", return_value=MagicMock()), \
             patch("core.engine.LiveStreamService", return_value=MagicMock()), \
             patch("core.engine.SteamService", return_value=MagicMock()), \
             patch("core.engine.GameEngine", return_value=MagicMock()):
            eng = SolenethEngine(
                config_getter=lambda: {
                    "audio": {"mode": "ptt", "preferred_language": "en-US"},
                    "api": {"agent_name": "Soleneth"},
                }
            )
        eng.is_running = True
        eng.game_engine.is_game_mode_active.return_value = True
        eng.game_mgr = MagicMock()
        eng.game_mgr.is_game_mode_active.return_value = True
        eng.game_mgr.get_economy_mode.return_value = False
        eng.game_mgr.get_local_stt_enabled.return_value = False

        with patch.object(eng, "request_live_session_connect") as mock_conn:
            eng.set_ptt(True)
            mock_conn.assert_called_once_with(reason="PTT pressed")

    def test_modular_live_stt_preconnect_buffering_and_timeout_and_lexicon(self):
        """Verifies pre-connect PCM buffering/flush, timeout -> REST signal, and STT lexicon on cloud text."""
        import asyncio
        from unittest.mock import AsyncMock, MagicMock
        from core.stt_service import ModularLiveSTTClient
        from core.local_stt import apply_game_stt_corrections

        async def _run():
            fake_session = MagicMock()
            sent_chunks = []

            async def _send_rt(**kwargs):
                if "audio" in kwargs:
                    sent_chunks.append(kwargs["audio"].data)

            fake_session.send_realtime_input = AsyncMock(side_effect=_send_rt)

            cli = ModularLiveSTTClient(client=MagicMock())

            async def _connect():
                cli._session = fake_session
                return True

            cli.ensure_connected = AsyncMock(side_effect=_connect)

            # Frame sent while _session is None should buffer, connect, and flush exactly once
            ok = await cli.send_pcm(b"\x01\x02" * 160)
            self.assertTrue(ok)
            self.assertEqual(sent_chunks, [b"\x01\x02" * 160])

            # finish_turn with no streamed turn returns None cleanly (signaling REST WAV fallback)
            cli._active_turn.has_streamed_audio = False
            cli._session = None
            self.assertIsNone(await cli.finish_turn(timeout=0.05))

        asyncio.run(_run())

        # STT Lexicon also normalizes cloud STT transcripts
        fixed = apply_game_stt_corrections("Request documents.", {"request documents": "request docking"})
        self.assertEqual(fixed, "Request docking.")

    def test_is_valid_stt_dir_rejects_stub_missing_external_weights(self):
        import tempfile
        from core.local_stt import _is_valid_stt_dir

        with tempfile.TemporaryDirectory() as tmp:
            mdir = pathlib.Path(tmp) / "sherpa-onnx-nemo-parakeet-tdt-0.6b-v2-int8"
            mdir.mkdir()
            (mdir / "tokens.txt").write_text("a 0\n", encoding="utf-8")
            # Small stub referencing external encoder.int8.weights
            (mdir / "encoder.int8.onnx").write_bytes(b"ONNX\x00encoder.int8.weights\x00stub")
            self.assertFalse(_is_valid_stt_dir(mdir))

            # Empty weights file still rejected
            (mdir / "encoder.int8.weights").write_bytes(b"")
            self.assertFalse(_is_valid_stt_dir(mdir))

            # Non-empty weights file passes integrity check
            (mdir / "encoder.int8.weights").write_bytes(b"WEIGHTS_PAYLOAD")
            self.assertTrue(_is_valid_stt_dir(mdir))

    def test_download_extractor_keeps_external_weights_files(self):
        import io
        import tarfile
        import tempfile
        import time
        from unittest.mock import patch
        import core.local_stt as lstt

        buf = io.BytesIO()
        base = lstt.DEFAULT_MODEL_SUBDIR
        with tarfile.open(fileobj=buf, mode="w:bz2") as tf:
            for rel, data in (
                (f"{base}/tokens.txt", b"a 0\n"),
                (f"{base}/encoder.int8.onnx", b"ONNX\x00encoder.int8.weights\x00stub"),
                (f"{base}/encoder.int8.weights", b"REAL_WEIGHTS_DATA"),
                (f"{base}/test_wavs/0.wav", b"RIFF_SKIP"),
            ):
                ti = tarfile.TarInfo(name=rel)
                ti.size = len(data)
                tf.addfile(ti, io.BytesIO(data))
        archive_bytes = buf.getvalue()

        class _FakeResp:
            headers = {"Content-Length": str(len(archive_bytes))}
            def __init__(self):
                self._bio = io.BytesIO(archive_bytes)
            def read(self, n=-1):
                return self._bio.read(n)
            def __enter__(self):
                return self
            def __exit__(self, *a):
                return False

        with tempfile.TemporaryDirectory() as tmp:
            stt_root = pathlib.Path(tmp) / "models" / "stt"
            with patch.object(lstt, "_get_persistent_stt_root", return_value=stt_root), \
                 patch.object(lstt, "_dl_state", dict(lstt._dl_state, downloading=False, stage="idle", error="")), \
                 patch("urllib.request.urlopen", return_value=_FakeResp()):
                lstt.start_local_stt_download()
                for _ in range(50):
                    st = lstt.get_local_stt_download_status()
                    if not st["downloading"]:
                        break
                    time.sleep(0.05)
                self.assertEqual(lstt._dl_state["stage"], "installed", lstt._dl_state)
                self.assertTrue((stt_root / base / "encoder.int8.weights").is_file())
                self.assertFalse((stt_root / base / "test_wavs" / "0.wav").exists())
                self.assertTrue(lstt._is_valid_stt_dir(stt_root / base))


if __name__ == "__main__":
    unittest.main()
