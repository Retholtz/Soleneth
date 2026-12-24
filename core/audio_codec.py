"""
core/audio_codec.py - Multi-Format Audio Decoding & Resampling Utility

Decodes `.opus`, `.ogg`, `.mp3`, `.wav`, and `.flac` clips into signed 16-bit
little-endian mono PCM suitable for Soleneth's `TTSManager` (24 kHz default) and
`companion_server` (16 kHz) audio pipelines.

Decoder priority:
1. `soundfile` (bundled `libsndfile` — native Ogg/Opus, Ogg/Vorbis, MP3, FLAC, WAV)
2. `miniaudio` (MP3, FLAC, Ogg/Vorbis, WAV)
3. Python stdlib `wave` (uncompressed RIFF/WAVE 8/16/24/32-bit PCM)
4. Optional `ffmpeg` subprocess fallback when available on `PATH`
"""

from __future__ import annotations

import io
import os
import shutil
import subprocess
import wave
from typing import Any, Dict, List, Optional, Union

import numpy as np

from core.logger import get_logger

logger = get_logger("AudioCodec")

SUPPORTED_AUDIO_EXTENSIONS = frozenset({".opus", ".ogg", ".mp3", ".wav", ".flac"})
DEFAULT_PCM_SAMPLE_RATE = 24000
MAX_AUDIO_CLIP_BYTES = 10 * 1024 * 1024  # 10 MB


def is_supported_audio_file(path_or_name: Union[str, os.PathLike]) -> bool:
    """Returns True if the filename or path has a supported audio extension."""
    ext = os.path.splitext(str(path_or_name or ""))[1].lower()
    return ext in SUPPORTED_AUDIO_EXTENSIONS


def get_supported_audio_backends() -> Dict[str, Any]:
    """Probes available audio decoding backends and format capabilities."""
    sf_info: Dict[str, Any] = {
        "available": False,
        "version": None,
        "libsndfile_version": None,
        "formats": {
            "opus": False,
            "vorbis": False,
            "mp3": False,
            "flac": False,
            "wav": False,
        },
    }
    try:
        import soundfile as sf  # type: ignore

        sf_info["available"] = True
        sf_info["version"] = getattr(sf, "__version__", None)
        sf_info["libsndfile_version"] = getattr(sf, "__libsndfile_version__", None)
        sf_info["formats"] = {
            "opus": bool(sf.check_format("OGG", "OPUS")),
            "vorbis": bool(sf.check_format("OGG", "VORBIS")),
            "mp3": bool(sf.check_format("MP3")),
            "flac": bool(sf.check_format("FLAC")),
            "wav": bool(sf.check_format("WAV")),
        }
    except Exception:
        pass

    miniaudio_avail = False
    try:
        import miniaudio  # type: ignore  # noqa: F401

        miniaudio_avail = True
    except Exception:
        pass

    ffmpeg_path = shutil.which("ffmpeg")
    return {
        "soundfile": sf_info,
        "miniaudio": {"available": miniaudio_avail},
        "wave": {"available": True},
        "ffmpeg": {"available": bool(ffmpeg_path), "path": ffmpeg_path},
        "supported_extensions": sorted(SUPPORTED_AUDIO_EXTENSIONS),
    }


def resample_mono_float32(samples: np.ndarray, src_rate: int, dst_rate: int) -> np.ndarray:
    """
    Converts an audio array (1D mono or 2D frames x channels) to mono float32
    and resamples from `src_rate` to `dst_rate` using FFT anti-aliasing when
    downsampling plus linear interpolation.
    """
    arr = np.asarray(samples, dtype=np.float32)
    if arr.size == 0:
        return np.zeros(0, dtype=np.float32)

    if arr.ndim > 1:
        mono = arr.mean(axis=1, dtype=np.float32)
    else:
        mono = arr

    if mono.size == 0:
        return np.zeros(0, dtype=np.float32)

    src_r = int(src_rate or 0)
    dst_r = int(dst_rate or 0)
    if src_r <= 0 or dst_r <= 0 or src_r == dst_r:
        return mono.astype(np.float32, copy=False)

    work = mono.astype(np.float32, copy=False)
    n_in = int(work.shape[0])

    # Pure-NumPy anti-aliasing low-pass filter when downsampling
    if dst_r < src_r and n_in >= 32:
        freqs = np.fft.rfftfreq(n_in, d=1.0 / float(src_r))
        pass_end = 0.42 * float(dst_r)
        stop_start = 0.48 * float(dst_r)
        mask = np.ones_like(freqs, dtype=np.float32)
        trans = (freqs > pass_end) & (freqs < stop_start)
        if np.any(trans):
            phase = (freqs[trans] - pass_end) / max(1e-6, stop_start - pass_end)
            mask[trans] = 0.5 * (1.0 + np.cos(np.pi * phase))
        mask[freqs >= stop_start] = 0.0
        spectrum = np.fft.rfft(work)
        work = np.fft.irfft(spectrum * mask, n=n_in).astype(np.float32)

    n_out = max(1, int(round(n_in * float(dst_r) / float(src_r))))
    if n_in == 1:
        return np.full(n_out, work[0], dtype=np.float32)

    x_old = np.linspace(0.0, 1.0, num=n_in, endpoint=False, dtype=np.float64)
    x_new = np.linspace(0.0, 1.0, num=n_out, endpoint=False, dtype=np.float64)
    return np.interp(x_new, x_old, work).astype(np.float32)


def float32_to_pcm16_bytes(samples: np.ndarray, gain: float = 1.0) -> bytes:
    """Scales float32 audio samples by `gain`, clips to [-1, 1], and packs as <i2 PCM bytes."""
    arr = np.asarray(samples, dtype=np.float32)
    if arr.size == 0:
        return b""
    g = max(0.0, float(gain))
    scaled = np.clip(arr * g, -1.0, 1.0)
    return np.round(scaled * 32767.0).astype("<i2").tobytes()


def _decode_riff_wave_float32(raw_bytes: bytes) -> tuple[np.ndarray, int]:
    """Decodes uncompressed 8/16/24/32-bit RIFF/WAVE bytes to float32 array and sample rate."""
    with wave.open(io.BytesIO(raw_bytes), "rb") as wf:
        nchannels = max(1, int(wf.getnchannels()))
        sampwidth = int(wf.getsampwidth())
        framerate = int(wf.getframerate())
        frames = wf.readframes(wf.getnframes())

    if sampwidth == 1:
        arr_u8 = np.frombuffer(frames, dtype=np.uint8).astype(np.float32)
        samples = (arr_u8 - 128.0) / 128.0
    elif sampwidth == 2:
        samples = np.frombuffer(frames, dtype="<i2").astype(np.float32) / 32768.0
    elif sampwidth == 3:
        raw_u8 = np.frombuffer(frames, dtype=np.uint8)
        usable = (len(raw_u8) // 3) * 3
        triplets = raw_u8[:usable].reshape(-1, 3).astype(np.int32)
        vals = triplets[:, 0] | (triplets[:, 1] << 8) | (triplets[:, 2] << 16)
        vals = np.where(vals & 0x800000, vals - 0x1000000, vals)
        samples = vals.astype(np.float32) / 8388608.0
    elif sampwidth == 4:
        samples = (np.frombuffer(frames, dtype="<i4").astype(np.float64) / 2147483648.0).astype(np.float32)
    else:
        raise ValueError(f"Unsupported WAV sample width: {sampwidth}")

    if nchannels > 1:
        usable_frames = (samples.size // nchannels) * nchannels
        samples = samples[:usable_frames].reshape(-1, nchannels)
    return samples, framerate


def decode_audio_bytes_to_pcm16(
    raw_bytes: bytes,
    *,
    target_sample_rate: int = DEFAULT_PCM_SAMPLE_RATE,
    gain: float = 1.0,
    max_duration_sec: Optional[float] = None,
    filename_hint: str = "",
) -> bytes:
    """
    Decodes raw audio bytes (`.opus`, `.ogg`, `.mp3`, `.wav`, `.flac`, or anything
    supported by an installed backend) into signed 16-bit little-endian mono PCM.
    """
    if not raw_bytes:
        raise ValueError("Empty audio payload.")
    if len(raw_bytes) > MAX_AUDIO_CLIP_BYTES:
        raise ValueError(
            f"Audio clip exceeds {MAX_AUDIO_CLIP_BYTES // (1024 * 1024)} MB limit "
            f"({len(raw_bytes)} bytes)."
        )

    dst_sr = int(target_sample_rate or 0)
    if dst_sr < 4000:
        raise ValueError(f"target_sample_rate must be >= 4000 Hz, got {dst_sr}.")

    max_dur = float(max_duration_sec) if (max_duration_sec is not None and max_duration_sec > 0) else None

    def _finalize_float32(samples: np.ndarray, src_sr: int) -> bytes:
        arr = np.asarray(samples, dtype=np.float32)
        if arr.size == 0 or src_sr <= 0:
            raise ValueError("Decoded audio contains no samples.")
        if max_dur is not None:
            max_frames = max(1, int(round(max_dur * float(src_sr))))
            arr = arr[:max_frames]
        mono = resample_mono_float32(arr, src_sr, dst_sr)
        if mono.size == 0:
            raise ValueError("Resampled audio contains no samples.")
        return float32_to_pcm16_bytes(mono, gain=gain)

    errors: List[str] = []

    # 1. soundfile (libsndfile — native Ogg/Opus, Ogg/Vorbis, MP3, FLAC, WAV)
    try:
        import soundfile as sf  # type: ignore

        data, sr = sf.read(io.BytesIO(raw_bytes), dtype="float32", always_2d=False)
        return _finalize_float32(data, int(sr))
    except Exception as exc:
        errors.append(f"soundfile: {exc}")

    # 2. miniaudio (MP3, FLAC, Ogg/Vorbis, WAV)
    try:
        import miniaudio  # type: ignore

        decoded = miniaudio.decode(
            raw_bytes,
            output_format=miniaudio.SampleFormat.SIGNED16,
            nchannels=1,
            sample_rate=dst_sr,
        )
        pcm_f32 = np.frombuffer(decoded.samples, dtype="<i2").astype(np.float32) / 32768.0
        return _finalize_float32(pcm_f32, int(decoded.sample_rate or dst_sr))
    except Exception as exc:
        errors.append(f"miniaudio: {exc}")

    # 3. Python stdlib wave (uncompressed RIFF/WAVE)
    if len(raw_bytes) >= 12 and raw_bytes[:4] == b"RIFF" and raw_bytes[8:12] == b"WAVE":
        try:
            data, sr = _decode_riff_wave_float32(raw_bytes)
            return _finalize_float32(data, sr)
        except Exception as exc:
            errors.append(f"wave: {exc}")

    # 4. ffmpeg subprocess fallback (if installed)
    ffmpeg_bin = shutil.which("ffmpeg")
    if ffmpeg_bin:
        cmd = [
            ffmpeg_bin,
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            "pipe:0",
            "-ac",
            "1",
            "-ar",
            str(dst_sr),
            "-sample_fmt",
            "s16",
        ]
        if max_dur is not None:
            cmd.extend(["-t", str(max_dur)])
        cmd.extend(["-f", "s16le", "pipe:1"])
        try:
            proc = subprocess.run(
                cmd,
                input=raw_bytes,
                capture_output=True,
                timeout=10.0,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            if proc.returncode == 0 and proc.stdout and len(proc.stdout) >= 2:
                even_len = len(proc.stdout) - (len(proc.stdout) % 2)
                pcm_f32 = np.frombuffer(proc.stdout[:even_len], dtype="<i2").astype(np.float32) / 32768.0
                return _finalize_float32(pcm_f32, dst_sr)
            errors.append(f"ffmpeg: rc={proc.returncode}")
        except Exception as exc:
            errors.append(f"ffmpeg: {exc}")

    hint_label = f" ({filename_hint})" if filename_hint else ""
    detail = "; ".join(errors) if errors else "no decoders available"
    raise ValueError(f"Unsupported or unreadable audio clip{hint_label}: {detail}")


def decode_audio_file_to_pcm16(
    file_path: Union[str, os.PathLike],
    *,
    target_sample_rate: int = DEFAULT_PCM_SAMPLE_RATE,
    gain: float = 1.0,
    max_duration_sec: Optional[float] = None,
) -> bytes:
    """Reads an audio file from disk and decodes it to mono 16-bit PCM bytes."""
    path_str = os.fspath(file_path)
    if not os.path.isfile(path_str):
        raise FileNotFoundError(f"Audio file not found: {path_str}")
    file_size = os.path.getsize(path_str)
    if file_size > MAX_AUDIO_CLIP_BYTES:
        raise ValueError(
            f"Audio file exceeds {MAX_AUDIO_CLIP_BYTES // (1024 * 1024)} MB limit "
            f"({file_size} bytes): {path_str}"
        )
    with open(path_str, "rb") as fh:
        raw_bytes = fh.read()
    return decode_audio_bytes_to_pcm16(
        raw_bytes,
        target_sample_rate=target_sample_rate,
        gain=gain,
        max_duration_sec=max_duration_sec,
        filename_hint=os.path.basename(path_str),
    )
