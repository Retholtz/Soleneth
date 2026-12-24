"""Unit tests for core.audio_codec, TTSManager file/bytes playback, and companion Opus decoding."""

import io
import os
import tempfile
import unittest
import wave
from pathlib import Path
from unittest.mock import MagicMock, patch

import numpy as np
import soundfile as sf

from core.audio_codec import (
    DEFAULT_PCM_SAMPLE_RATE,
    MAX_AUDIO_CLIP_BYTES,
    decode_audio_bytes_to_pcm16,
    decode_audio_file_to_pcm16,
    float32_to_pcm16_bytes,
    get_supported_audio_backends,
    is_supported_audio_file,
    resample_mono_float32,
)
from core.companion_server import normalize_audio_to_16k_mono_wav
from core.tts_manager import TTSManager


def _make_sine(sr: int, duration_sec: float = 0.5, freq: float = 440.0, channels: int = 1, amp: float = 0.5) -> np.ndarray:
    n = int(round(sr * duration_sec))
    t = np.arange(n, dtype=np.float32) / float(sr)
    wave_1d = (amp * np.sin(2.0 * np.pi * freq * t)).astype(np.float32)
    if channels == 1:
        return wave_1d
    return np.column_stack([wave_1d] * channels).astype(np.float32)


def _encode_with_soundfile(samples: np.ndarray, sr: int, fmt: str, subtype: str | None = None) -> bytes:
    buf = io.BytesIO()
    kwargs = {"format": fmt}
    if subtype:
        kwargs["subtype"] = subtype
    sf.write(buf, samples, sr, **kwargs)
    return buf.getvalue()


def _pcm16_rms(pcm_bytes: bytes) -> float:
    arr = np.frombuffer(pcm_bytes, dtype="<i2").astype(np.float32) / 32768.0
    return float(np.sqrt(np.mean(arr * arr))) if arr.size else 0.0


class TestAudioCodec(unittest.TestCase):
    def test_backends_report_soundfile_and_opus(self):
        info = get_supported_audio_backends()
        self.assertTrue(info["soundfile"]["available"])
        self.assertTrue(info["soundfile"]["formats"]["opus"])
        self.assertTrue(info["soundfile"]["formats"]["vorbis"])
        self.assertTrue(info["soundfile"]["formats"]["flac"])
        self.assertTrue(info["soundfile"]["formats"]["wav"])
        self.assertIn(".opus", info["supported_extensions"])
        self.assertIn(".ogg", info["supported_extensions"])
        self.assertIn(".mp3", info["supported_extensions"])
        self.assertIn(".wav", info["supported_extensions"])
        self.assertIn(".flac", info["supported_extensions"])

    def test_is_supported_audio_file(self):
        for good in ("cat.opus", "DOG.OPUS", "bird.ogg", "meow.MP3", "bark.wav", "purr.flac", Path("pets/a.opus")):
            self.assertTrue(is_supported_audio_file(good), f"Expected supported: {good}")
        for bad in ("notes.txt", "script.py", "payload.exe", "archive.zip", "noext", ""):
            self.assertFalse(is_supported_audio_file(bad), f"Expected rejected: {bad}")

    def test_resample_and_pcm_helpers_edge_cases(self):
        self.assertEqual(resample_mono_float32(np.array([], dtype=np.float32), 48000, 24000).size, 0)
        self.assertEqual(float32_to_pcm16_bytes(np.array([], dtype=np.float32)), b"")

        # Stereo 48 kHz -> mono 24 kHz halves frame count
        st = _make_sine(48000, duration_sec=0.25, channels=2, amp=0.4)
        out = resample_mono_float32(st, 48000, 24000)
        self.assertEqual(out.ndim, 1)
        self.assertEqual(out.dtype, np.float32)
        self.assertAlmostEqual(out.shape[0], 6000, delta=2)

    def test_opus_48k_stereo_roundtrip_bytes_and_file(self):
        samples = _make_sine(48000, duration_sec=0.5, freq=520.0, channels=2, amp=0.5)
        opus_bytes = _encode_with_soundfile(samples, 48000, "OGG", subtype="OPUS")
        self.assertGreater(len(opus_bytes), 100)

        pcm_full = decode_audio_bytes_to_pcm16(opus_bytes, target_sample_rate=DEFAULT_PCM_SAMPLE_RATE, gain=1.0)
        self.assertEqual(len(pcm_full) % 2, 0)
        n_samples = len(pcm_full) // 2
        # Opus framing pads slightly (~6-10 ms), allow small margin around 0.5s * 24000 = 12000
        self.assertAlmostEqual(n_samples, 12000, delta=1500)
        rms_full = _pcm16_rms(pcm_full)
        self.assertGreater(rms_full, 0.15)

        pcm_half = decode_audio_bytes_to_pcm16(opus_bytes, target_sample_rate=DEFAULT_PCM_SAMPLE_RATE, gain=0.5)
        rms_half = _pcm16_rms(pcm_half)
        self.assertAlmostEqual(rms_half / rms_full, 0.5, delta=0.05)

        with tempfile.TemporaryDirectory() as tmpdir:
            opus_path = Path(tmpdir) / "cat_meow.opus"
            opus_path.write_bytes(opus_bytes)
            pcm_file = decode_audio_file_to_pcm16(opus_path, target_sample_rate=DEFAULT_PCM_SAMPLE_RATE, gain=1.0)
            self.assertEqual(pcm_file, pcm_full)

    def test_ogg_flac_wav_and_mp3_roundtrips(self):
        cases = [
            ("OGG", "VORBIS", 44100, 2),
            ("FLAC", None, 48000, 1),
            ("WAV", "PCM_16", 22050, 1),
            ("WAV", "PCM_16", 48000, 2),
        ]
        if sf.check_format("MP3"):
            cases.append(("MP3", None, 44100, 1))

        for fmt, subtype, sr, ch in cases:
            with self.subTest(fmt=fmt, subtype=subtype, sr=sr, ch=ch):
                src = _make_sine(sr, duration_sec=0.4, freq=440.0, channels=ch, amp=0.45)
                encoded = _encode_with_soundfile(src, sr, fmt, subtype=subtype)
                pcm = decode_audio_bytes_to_pcm16(encoded, target_sample_rate=24000, gain=1.0)
                self.assertEqual(len(pcm) % 2, 0)
                self.assertAlmostEqual(len(pcm) // 2, int(0.4 * 24000), delta=1500)
                self.assertGreater(_pcm16_rms(pcm), 0.12)

    def test_max_duration_sec_truncates_long_clips(self):
        src = _make_sine(48000, duration_sec=2.0, freq=440.0, channels=1, amp=0.4)
        opus_bytes = _encode_with_soundfile(src, 48000, "OGG", subtype="OPUS")
        pcm = decode_audio_bytes_to_pcm16(opus_bytes, target_sample_rate=24000, max_duration_sec=0.3)
        self.assertEqual(len(pcm) // 2, 7200)

    def test_fallback_chain_to_miniaudio_and_stdlib_wave(self):
        src = _make_sine(24000, duration_sec=0.25, freq=440.0, channels=1, amp=0.5)
        wav_bytes = _encode_with_soundfile(src, 24000, "WAV", subtype="PCM_16")

        # Simulate soundfile failure -> miniaudio handles it
        with patch("soundfile.read", side_effect=RuntimeError("mock sf failure")):
            pcm_ma = decode_audio_bytes_to_pcm16(wav_bytes, target_sample_rate=24000)
            self.assertGreater(_pcm16_rms(pcm_ma), 0.15)
            self.assertAlmostEqual(len(pcm_ma) // 2, 6000, delta=50)

        # Simulate both soundfile and miniaudio failure -> stdlib wave handles RIFF/WAVE
        with patch("soundfile.read", side_effect=RuntimeError("mock sf failure")), \
             patch("miniaudio.decode", side_effect=RuntimeError("mock miniaudio failure")):
            pcm_wv = decode_audio_bytes_to_pcm16(wav_bytes, target_sample_rate=24000)
            self.assertGreater(_pcm16_rms(pcm_wv), 0.15)
            self.assertEqual(len(pcm_wv) // 2, 6000)

    def test_validation_errors(self):
        with self.assertRaises(ValueError):
            decode_audio_bytes_to_pcm16(b"")
        with self.assertRaises(ValueError):
            decode_audio_bytes_to_pcm16(b"\x00" * (MAX_AUDIO_CLIP_BYTES + 1))
        with self.assertRaises(ValueError):
            decode_audio_bytes_to_pcm16(b"not valid audio data at all", filename_hint="corrupt.opus")
        with self.assertRaises(ValueError):
            decode_audio_bytes_to_pcm16(b"RIFFdata", target_sample_rate=1000)
        with self.assertRaises(FileNotFoundError):
            decode_audio_file_to_pcm16(os.path.join(tempfile.gettempdir(), "soleneth_missing_pet_sfx.opus"))

    def test_tts_manager_enqueue_audio_file_opus_and_ptt_guard(self):
        samples = _make_sine(48000, duration_sec=0.3, freq=660.0, channels=2, amp=0.5)
        opus_bytes = _encode_with_soundfile(samples, 48000, "OGG", subtype="OPUS")

        played_chunks: list[bytes] = []

        def _capture(chunk: bytes, sr: int) -> None:
            self.assertEqual(sr, DEFAULT_PCM_SAMPLE_RATE)
            played_chunks.append(chunk)

        eng = MagicMock()
        eng.is_speaking = False
        eng._is_speaking = False
        eng.is_user_speaking = False
        eng._user_speaking = False
        eng._ptt_active = False
        eng.audio = None
        eng.audio_player = None

        mgr = TTSManager(engine=eng, playback_callback=_capture, post_speech_delay_sec=0.0)
        try:
            with tempfile.TemporaryDirectory() as tmpdir:
                opus_path = Path(tmpdir) / "bird_chirp.opus"
                opus_path.write_bytes(opus_bytes)

                ok = mgr.enqueue_audio_file(
                    opus_path,
                    apply_bandpass=False,
                    gain=0.85,
                    channel="pet_sfx",
                    start_worker=False,
                )
                self.assertTrue(ok)
                self.assertEqual(mgr.queued_ambient_count(), 1)
                item = mgr._queue.popleft()
                self.assertEqual(item.channel, "pet_sfx")
                self.assertFalse(item.apply_bandpass)
                self.assertTrue(mgr.play_item_blocking(item, realtime_pacing=False))
                combined = b"".join(played_chunks)
                self.assertGreater(_pcm16_rms(combined), 0.12)

                # Guard: PTT active rejects playback
                eng._ptt_active = True
                self.assertFalse(mgr.enqueue_audio_file(opus_path, start_worker=False))
                self.assertFalse(mgr.enqueue_audio_bytes(opus_bytes, start_worker=False))
        finally:
            mgr.stop()

    def test_companion_server_decodes_opus_without_ffmpeg(self):
        samples = _make_sine(48000, duration_sec=0.4, freq=440.0, channels=2, amp=0.5)
        opus_bytes = _encode_with_soundfile(samples, 48000, "OGG", subtype="OPUS")

        with patch("core.companion_server.shutil.which", return_value=None):
            wav_out = normalize_audio_to_16k_mono_wav(opus_bytes, "audio/ogg; codecs=opus")

        self.assertTrue(wav_out.startswith(b"RIFF"))
        with wave.open(io.BytesIO(wav_out), "rb") as wf:
            self.assertEqual(wf.getnchannels(), 1)
            self.assertEqual(wf.getsampwidth(), 2)
            self.assertEqual(wf.getframerate(), 16000)
            frames = wf.readframes(wf.getnframes())
            self.assertAlmostEqual(wf.getnframes(), 6400, delta=1000)
            self.assertGreater(_pcm16_rms(frames), 0.15)


if __name__ == "__main__":
    unittest.main()
