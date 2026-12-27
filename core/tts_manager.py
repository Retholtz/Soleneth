"""
Soleneth - Ambient Radio TTS Manager, Allegiance Voice Selector & Radio Bandpass DSP
Provides:
- Pure-NumPy radio bandpass filter (~300 Hz - 3,000 Hz) with soft-clipping & subtle squelch clicks.
- Allegiance-aware voice & accent selection with per-session sender caching.
- Lowest-priority preemptible audio queue (PRIORITY_AMBIENT = 0) that immediately yields to
  Push-to-Talk, wake-word, Co-Pilot replies, or high-priority game alerts.
"""

from __future__ import annotations

import asyncio
import collections
import contextlib
from dataclasses import dataclass
import hashlib
import heapq
import os
import random
import threading
import time
from typing import Any, Callable, Deque, Dict, Iterator, List, Optional, Set, Tuple, Union

import numpy as np

from core.audio_codec import decode_audio_bytes_to_pcm16, decode_audio_file_to_pcm16
from core.logger import get_logger
from core.voice_catalog import STUDIO_CLASSIC_BY_ID, STUDIO_CLASSIC_RAW, get_cached_voices_offline

logger = get_logger("TTSManager")

PRIORITY_AMBIENT = 0
PRIORITY_NORMAL = 50
PRIORITY_HIGH = 100

FLOOR_PRIORITY_PROACTIVE = 25
FLOOR_PRIORITY_AMBIENT = 50
FLOOR_PRIORITY_URGENT_ALERT = 90
FLOOR_PRIORITY_USER_REPLY = 100

DEFAULT_SAMPLE_RATE = 24000


def apply_radio_bandpass_filter(
    pcm_bytes: bytes,
    sample_rate: int = DEFAULT_SAMPLE_RATE,
    low_hz: float = 300.0,
    high_hz: float = 3000.0,
    include_squelch: bool = True,
) -> bytes:
    """
    Applies a lightweight communications-radio bandpass filter (~300 Hz - 3,000 Hz),
    subtle soft-clipping compression, and optional short squelch clicks at start/end
    to 16-bit mono signed PCM audio.

    Safe on empty, odd-length, or very short buffers.
    """
    if not pcm_bytes or len(pcm_bytes) < 2:
        return b""

    sr = max(4000, int(sample_rate or DEFAULT_SAMPLE_RATE))
    even_len = len(pcm_bytes) - (len(pcm_bytes) % 2)
    if even_len < 2:
        return b""

    raw_samples = np.frombuffer(pcm_bytes[:even_len], dtype=np.int16)
    n = int(raw_samples.shape[0])
    if n == 0:
        return b""

    x = raw_samples.astype(np.float32) / 32768.0

    # Frequency-domain bandpass with raised-cosine skirts (zero phase distortion, no IIR blow-up on short buffers)
    nyq = sr * 0.5
    lo = max(20.0, min(float(low_hz), nyq * 0.85))
    hi = max(lo + 50.0, min(float(high_hz), nyq * 0.95))

    if n >= 8:
        freqs = np.fft.rfftfreq(n, d=1.0 / sr)
        mask = np.ones_like(freqs, dtype=np.float32)

        low_skirt = max(40.0, lo * 0.25)
        low_start = max(0.0, lo - low_skirt)
        low_mask = (freqs >= low_start) & (freqs < lo)
        mask[freqs < low_start] = 0.0
        if np.any(low_mask):
            phase = (freqs[low_mask] - low_start) / max(1e-6, lo - low_start)
            mask[low_mask] = 0.5 * (1.0 - np.cos(np.pi * phase))

        high_skirt = max(120.0, (hi - lo) * 0.12)
        high_end = min(nyq, hi + high_skirt)
        high_mask = (freqs > hi) & (freqs <= high_end)
        mask[freqs > high_end] = 0.0
        if np.any(high_mask):
            phase = (freqs[high_mask] - hi) / max(1e-6, high_end - hi)
            mask[high_mask] = 0.5 * (1.0 + np.cos(np.pi * phase))

        spectrum = np.fft.rfft(x)
        y = np.fft.irfft(spectrum * mask, n=n).astype(np.float32)
    else:
        # Ultra-short buffer: remove DC and gently attenuate
        y = (x - np.mean(x)).astype(np.float32) * 0.85

    # Subtle radio soft-clipping / compression + slight presence boost
    drive = 1.45
    norm_tanh = float(np.tanh(drive))
    y = (np.tanh(y * drive) / norm_tanh) * 0.92

    # Optional subtle radio squelch click at start/end for buffers >= 60ms
    if include_squelch and n >= int(sr * 0.06):
        squelch_len = max(8, min(int(sr * 0.016), n // 8))
        rng = np.random.default_rng(seed=n & 0xFFFF)
        noise = rng.normal(0.0, 1.0, size=squelch_len).astype(np.float32)
        if squelch_len >= 8:
            nf = np.fft.rfftfreq(squelch_len, d=1.0 / sr)
            nmask = ((nf >= lo) & (nf <= hi)).astype(np.float32)
            noise = np.fft.irfft(np.fft.rfft(noise) * nmask, n=squelch_len).astype(np.float32)
        peak = float(np.max(np.abs(noise))) if squelch_len > 0 else 0.0
        if peak > 1e-6:
            noise = (noise / peak) * 0.045
        env_in = np.linspace(0.0, 1.0, squelch_len, dtype=np.float32) * np.linspace(1.0, 0.25, squelch_len, dtype=np.float32)
        env_out = np.linspace(0.25, 1.0, squelch_len, dtype=np.float32) * np.linspace(1.0, 0.0, squelch_len, dtype=np.float32)
        y[:squelch_len] = np.clip(y[:squelch_len] + noise * env_in, -0.98, 0.98)
        y[-squelch_len:] = np.clip(y[-squelch_len:] + noise * env_out, -0.98, 0.98)

    y = np.clip(y, -0.98, 0.98)
    out_int16 = np.round(y * 32767.0).astype(np.int16)
    return out_int16.tobytes()


def _make_tone_chirp(
    sample_rate: int,
    length: int,
    f_start: float,
    f_end: float,
    amplitude: float,
) -> np.ndarray:
    """Synthesizes a soft Hann-windowed sine sweep micro-chirp for secure comms key-up/down."""
    t = np.linspace(0.0, length / float(sample_rate), length, endpoint=False, dtype=np.float32)
    freqs = np.linspace(float(f_start), float(f_end), length, dtype=np.float32)
    phase = 2.0 * np.pi * np.cumsum(freqs) / float(sample_rate)
    window = np.hanning(length).astype(np.float32)
    return (np.sin(phase) * window * float(amplitude)).astype(np.float32)


def apply_secure_comms_filter(
    pcm_bytes: bytes,
    sample_rate: int = DEFAULT_SAMPLE_RATE,
    low_hz: float = 220.0,
    high_hz: float = 4200.0,
    drive: float = 1.18,
    include_start_chirp: bool = True,
    include_end_chirp: bool = True,
) -> bytes:
    """
    Applies a clean, encrypted helmet/remote-comms bandpass filter (~220 Hz - 4,200 Hz)
    with gentle soft-clipping compression and optional subtle dual-tone key-up/key-down
    micro-chirps (no static hiss) to 16-bit mono signed PCM audio.

    Safe on empty, odd-length, or very short buffers.
    """
    if not pcm_bytes or len(pcm_bytes) < 2:
        return b""

    sr = max(4000, int(sample_rate or DEFAULT_SAMPLE_RATE))
    even_len = len(pcm_bytes) - (len(pcm_bytes) % 2)
    if even_len < 2:
        return b""

    raw_samples = np.frombuffer(pcm_bytes[:even_len], dtype=np.int16)
    n = int(raw_samples.shape[0])
    if n == 0:
        return b""

    x = raw_samples.astype(np.float32) / 32768.0

    nyq = sr * 0.5
    lo = max(20.0, min(float(low_hz), nyq * 0.85))
    hi = max(lo + 50.0, min(float(high_hz), nyq * 0.95))

    if n >= 8:
        freqs = np.fft.rfftfreq(n, d=1.0 / sr)
        mask = np.ones_like(freqs, dtype=np.float32)

        low_skirt = max(40.0, lo * 0.25)
        low_start = max(0.0, lo - low_skirt)
        low_mask = (freqs >= low_start) & (freqs < lo)
        mask[freqs < low_start] = 0.0
        if np.any(low_mask):
            phase = (freqs[low_mask] - low_start) / max(1e-6, lo - low_start)
            mask[low_mask] = 0.5 * (1.0 - np.cos(np.pi * phase))

        high_skirt = max(160.0, (hi - lo) * 0.14)
        high_end = min(nyq, hi + high_skirt)
        high_mask = (freqs > hi) & (freqs <= high_end)
        mask[freqs > high_end] = 0.0
        if np.any(high_mask):
            phase = (freqs[high_mask] - hi) / max(1e-6, high_end - hi)
            mask[high_mask] = 0.5 * (1.0 + np.cos(np.pi * phase))

        spectrum = np.fft.rfft(x)
        y = np.fft.irfft(spectrum * mask, n=n).astype(np.float32)
    else:
        y = (x - np.mean(x)).astype(np.float32) * 0.90

    drv = max(0.5, float(drive))
    norm_tanh = float(np.tanh(drv))
    y = (np.tanh(y * drv) / norm_tanh) * 0.94

    if (include_start_chirp or include_end_chirp) and n >= int(sr * 0.06):
        chirp_len = max(16, min(int(sr * 0.016), n // 8))
        if include_start_chirp:
            c_in = _make_tone_chirp(sr, chirp_len, 1320.0, 1760.0, 0.032)
            y[:chirp_len] = np.clip(y[:chirp_len] + c_in, -0.98, 0.98)
        if include_end_chirp:
            c_out = _make_tone_chirp(sr, chirp_len, 1540.0, 1100.0, 0.028)
            y[-chirp_len:] = np.clip(y[-chirp_len:] + c_out, -0.98, 0.98)

    y = np.clip(y, -0.98, 0.98)
    out_int16 = np.round(y * 32767.0).astype(np.int16)
    return out_int16.tobytes()


class StreamingSecureCommsFilter:
    """
    Stateful streaming 2nd-order RBJ biquad bandpass (HPF + LPF) + gentle tanh compression
    for live chunk-by-chunk 16-bit mono PCM audio with zero chunk-boundary clicks.
    """

    def __init__(
        self,
        sample_rate: int = DEFAULT_SAMPLE_RATE,
        low_hz: float = 220.0,
        high_hz: float = 4200.0,
        drive: float = 1.18,
        include_start_chirp: bool = True,
    ):
        sr = max(4000, int(sample_rate or DEFAULT_SAMPLE_RATE))
        nyq = sr * 0.5
        lo = max(20.0, min(float(low_hz), nyq * 0.85))
        hi = max(lo + 50.0, min(float(high_hz), nyq * 0.95))

        self.sample_rate = sr
        self.drive = max(0.5, float(drive))
        self._norm_tanh = float(np.tanh(self.drive))
        self._chirp_pending = bool(include_start_chirp)

        q = 0.70710678  # Butterworth
        self._hpf_coeffs = self._rbj_hpf(sr, lo, q)
        self._lpf_coeffs = self._rbj_lpf(sr, hi, q)
        self._hpf_z1 = 0.0
        self._hpf_z2 = 0.0
        self._lpf_z1 = 0.0
        self._lpf_z2 = 0.0

    @staticmethod
    def _rbj_hpf(sr: int, fc: float, q: float) -> Tuple[float, float, float, float, float]:
        w0 = 2.0 * np.pi * fc / float(sr)
        cos_w0 = float(np.cos(w0))
        alpha = float(np.sin(w0)) / (2.0 * q)
        a0 = 1.0 + alpha
        b0 = ((1.0 + cos_w0) * 0.5) / a0
        b1 = (-(1.0 + cos_w0)) / a0
        b2 = b0
        a1 = (-2.0 * cos_w0) / a0
        a2 = (1.0 - alpha) / a0
        return (b0, b1, b2, a1, a2)

    @staticmethod
    def _rbj_lpf(sr: int, fc: float, q: float) -> Tuple[float, float, float, float, float]:
        w0 = 2.0 * np.pi * fc / float(sr)
        cos_w0 = float(np.cos(w0))
        alpha = float(np.sin(w0)) / (2.0 * q)
        a0 = 1.0 + alpha
        b0 = ((1.0 - cos_w0) * 0.5) / a0
        b1 = (1.0 - cos_w0) / a0
        b2 = b0
        a1 = (-2.0 * cos_w0) / a0
        a2 = (1.0 - alpha) / a0
        return (b0, b1, b2, a1, a2)

    @staticmethod
    def _apply_biquad(
        x: np.ndarray,
        coeffs: Tuple[float, float, float, float, float],
        z1: float,
        z2: float,
    ) -> Tuple[np.ndarray, float, float]:
        b0, b1, b2, a1, a2 = coeffs
        y = np.empty_like(x, dtype=np.float32)
        for i in range(x.shape[0]):
            xi = float(x[i])
            yi = b0 * xi + z1
            z1 = b1 * xi - a1 * yi + z2
            z2 = b2 * xi - a2 * yi
            y[i] = yi
        return y, z1, z2

    def process_chunk(self, pcm_bytes: bytes) -> bytes:
        if not pcm_bytes or len(pcm_bytes) < 2:
            return b""
        even_len = len(pcm_bytes) - (len(pcm_bytes) % 2)
        if even_len < 2:
            return b""
        raw = np.frombuffer(pcm_bytes[:even_len], dtype=np.int16)
        n = int(raw.shape[0])
        if n == 0:
            return b""
        x = raw.astype(np.float32) / 32768.0
        y, self._hpf_z1, self._hpf_z2 = self._apply_biquad(x, self._hpf_coeffs, self._hpf_z1, self._hpf_z2)
        y, self._lpf_z1, self._lpf_z2 = self._apply_biquad(y, self._lpf_coeffs, self._lpf_z1, self._lpf_z2)
        y = (np.tanh(y * self.drive) / self._norm_tanh) * 0.94

        if self._chirp_pending and n >= 16:
            chirp_len = max(16, min(int(self.sample_rate * 0.016), n))
            c_in = _make_tone_chirp(self.sample_rate, chirp_len, 1320.0, 1760.0, 0.032)
            y[:chirp_len] = np.clip(y[:chirp_len] + c_in, -0.98, 0.98)
            self._chirp_pending = False

        y = np.clip(y, -0.98, 0.98)
        return np.round(y * 32767.0).astype(np.int16).tobytes()


class AllegianceVoiceSelector:
    """
    Selects TTS voices & accents tailored to Elite Dangerous faction allegiance
    while caching each sender/station voice for session consistency.
    """

    EMPIRE_TRAITS = {"smooth", "clear", "warm", "mature", "gentle", "forward", "bright"}
    FEDERATION_TRAITS = {"firm", "informative", "clear", "forward", "even", "knowledgeable"}
    ROUGH_TRAITS = {"gravelly", "breathy", "casual", "mature", "excitable", "easy-going"}

    ALLIANCE_ACCENTS = ("irish", "scottish", "australian", "canadian", "french", "german", "nordic")
    ROUGH_ACCENTS = ("australian", "scottish", "south african", "american")

    def __init__(self, voice_pool_loader: Optional[Callable[[], List[Dict[str, Any]]]] = None):
        self._lock = threading.RLock()
        self._session_cache: Dict[str, Tuple[str, str]] = {}
        self._voice_pool_loader = voice_pool_loader

    def _load_voice_pool(self) -> List[Dict[str, Any]]:
        voices: List[Dict[str, Any]] = []
        if callable(self._voice_pool_loader):
            try:
                voices = list(self._voice_pool_loader() or [])
            except Exception:
                voices = []
        if not voices:
            try:
                voices = list(get_cached_voices_offline() or [])
            except Exception:
                voices = []
        if not voices:
            voices = [
                {
                    "id": v["name"],
                    "api_id": v["name"],
                    "display_name": v["name"],
                    "trait": v.get("trait", ""),
                    "styles": [v["trait"]] if v.get("trait") else [],
                    "gender": v.get("gender", ""),
                    "language_code": "en-US",
                }
                for v in STUDIO_CLASSIC_RAW
            ]
        return [v for v in voices if isinstance(v, dict) and (v.get("id") or v.get("api_id") or v.get("display_name"))]

    _ALLOWED_ACCENTS = frozenset({
        "default", "american", "british", "scottish", "irish",
        "australian", "canadian", "french", "german", "nordic", "south african",
    })

    @staticmethod
    def _normalize_gender_filter(raw: Any) -> str:
        g = str(raw or "").strip().lower()
        if g in ("male", "masculine", "male-sounding", "man", "m"):
            return "male"
        if g in ("female", "feminine", "female-sounding", "woman", "f"):
            return "female"
        return ""

    @classmethod
    def _voice_gender(cls, v: Dict[str, Any]) -> str:
        norm = cls._normalize_gender_filter(v.get("gender"))
        if norm:
            return norm
        classic = STUDIO_CLASSIC_BY_ID.get(cls._voice_id(v).lower())
        if classic:
            return cls._normalize_gender_filter(classic.get("gender"))
        return ""

    @staticmethod
    def _voice_id(v: Dict[str, Any]) -> str:
        return str(v.get("id") or v.get("api_id") or v.get("display_name") or "Achernar").strip() or "Achernar"

    @staticmethod
    def _voice_traits_lower(v: Dict[str, Any]) -> Set[str]:
        traits: Set[str] = set()
        t = str(v.get("trait") or "").strip().lower()
        if t:
            traits.add(t)
        for st in (v.get("styles") or []):
            s = str(st or "").strip().lower()
            if s:
                traits.add(s)
        return traits

    @staticmethod
    def normalize_allegiance(allegiance: Optional[str]) -> str:
        low = str(allegiance or "").strip().lower()
        if "empire" in low or "imperial" in low:
            return "empire"
        if "federation" in low or "federal" in low:
            return "federation"
        if "alliance" in low:
            return "alliance"
        if "anarchy" in low:
            return "anarchy"
        if "independent" in low:
            return "independent"
        return "independent"

    def _deterministic_pick(self, items: List[Any], seed_key: str) -> Any:
        if not items:
            return None
        digest = hashlib.sha256(seed_key.encode("utf-8", errors="ignore")).digest()
        idx = int.from_bytes(digest[:4], "big") % len(items)
        return items[idx]

    def clear_cache(self) -> None:
        with self._lock:
            self._session_cache.clear()

    def get_cached_voice(self, sender_key: str) -> Optional[Tuple[str, str]]:
        norm = str(sender_key or "").strip().lower()
        if not norm:
            return None
        with self._lock:
            return self._session_cache.get(norm)

    def select_voice(
        self,
        sender_key: str,
        allegiance: str = "",
        force_random: bool = False,
        gender: Optional[str] = None,
        preferred_accent: Optional[str] = None,
    ) -> Tuple[str, str]:
        """
        Selects `(voice_name, accent)` for a station or NPC sender based on system allegiance,
        optional gender lock (`male`/`female`), and optional accent override,
        caching per `sender_key` for the duration of the session.
        """
        req_gender = self._normalize_gender_filter(gender)
        raw_acc = str(preferred_accent or "").strip().lower()
        req_accent = raw_acc if (raw_acc in self._ALLOWED_ACCENTS and raw_acc != "default") else ""

        norm_key = str(sender_key or "").strip().lower()
        pool = self._load_voice_pool()

        if norm_key and not force_random:
            with self._lock:
                cached = self._session_cache.get(norm_key)
            if cached:
                cached_voice, cached_acc = cached
                if not req_gender:
                    return (cached_voice, req_accent or cached_acc)
                matched_item = next(
                    (v for v in pool if self._voice_id(v).lower() == str(cached_voice).strip().lower()),
                    None,
                )
                cached_g = (
                    self._voice_gender(matched_item)
                    if matched_item is not None
                    else self._normalize_gender_filter(
                        (STUDIO_CLASSIC_BY_ID.get(str(cached_voice).strip().lower()) or {}).get("gender")
                    )
                )
                if cached_g == req_gender:
                    return (cached_voice, req_accent or cached_acc)

        if req_gender:
            gender_pool = [v for v in pool if self._voice_gender(v) == req_gender]
            if not gender_pool:
                gender_pool = [
                    {
                        "id": v["name"],
                        "api_id": v["name"],
                        "display_name": v["name"],
                        "trait": v.get("trait", ""),
                        "styles": [v["trait"]] if v.get("trait") else [],
                        "gender": v.get("gender", ""),
                        "language_code": "en-US",
                    }
                    for v in STUDIO_CLASSIC_RAW
                    if self._normalize_gender_filter(v.get("gender")) == req_gender
                ]
            pool = gender_pool

        bucket = self.normalize_allegiance(allegiance)
        seed_base = f"{bucket}:{req_gender or 'any'}:{norm_key or random.random()}"

        if bucket == "empire":
            candidates = [
                v for v in pool
                if str(v.get("language_code") or "").lower() == "en-gb"
                or bool(self._voice_traits_lower(v) & self.EMPIRE_TRAITS)
            ]
            chosen = random.choice(candidates or pool) if force_random else self._deterministic_pick(candidates or pool, seed_base)
            accent = "british"
        elif bucket == "federation":
            candidates = [
                v for v in pool
                if str(v.get("language_code") or "").lower() == "en-us"
                or bool(self._voice_traits_lower(v) & self.FEDERATION_TRAITS)
            ]
            chosen = random.choice(candidates or pool) if force_random else self._deterministic_pick(candidates or pool, seed_base)
            accent = "american"
        elif bucket == "alliance":
            intl_pool = [
                v for v in pool
                if str(v.get("language_code") or "").lower() not in ("", "en-us")
            ]
            candidates = intl_pool or pool
            chosen = random.choice(candidates) if force_random else self._deterministic_pick(candidates, seed_base)
            accent = (
                random.choice(self.ALLIANCE_ACCENTS)
                if force_random
                else self._deterministic_pick(list(self.ALLIANCE_ACCENTS), f"acc:{seed_base}")
            )
        else:
            # Independent / Anarchy: favor grittier, rougher, or deeper voices
            candidates = [
                v for v in pool
                if bool(self._voice_traits_lower(v) & self.ROUGH_TRAITS)
                or str(v.get("pitch") or "").strip().lower() in ("low", "deep")
            ]
            chosen = random.choice(candidates or pool) if force_random else self._deterministic_pick(candidates or pool, seed_base)
            accent = (
                random.choice(self.ROUGH_ACCENTS)
                if force_random
                else self._deterministic_pick(list(self.ROUGH_ACCENTS), f"acc:{seed_base}")
            )

        if req_accent:
            accent = req_accent

        default_fallback = "Fenrir" if req_gender == "male" else "Achernar"
        voice_name = self._voice_id(chosen) if chosen else default_fallback
        result = (voice_name, accent or "default")

        if norm_key and not force_random:
            with self._lock:
                self._session_cache[norm_key] = result
        return result

    def pick_random_voice(self, exclude_voices: Optional[Set[str]] = None) -> Tuple[str, str]:
        """Picks a random voice & accent from the available pool (used for Random Voices carrier rosters)."""
        pool = self._load_voice_pool()
        excluded = {str(x).strip().lower() for x in (exclude_voices or set()) if str(x).strip()}
        filtered = [v for v in pool if self._voice_id(v).lower() not in excluded] if excluded else pool
        candidates = filtered or pool
        chosen = random.choice(candidates) if candidates else {"id": "Achernar"}
        accents = ("default", "british", "american", "scottish", "irish", "australian", "canadian")
        return self._voice_id(chosen), random.choice(accents)


@dataclass
class AmbientAudioItem:
    text: str
    pcm_bytes: bytes
    priority: int = PRIORITY_AMBIENT
    sample_rate: int = DEFAULT_SAMPLE_RATE
    apply_bandpass: bool = True
    sender: str = ""
    channel: str = "ambient"
    on_play_start: Optional[Callable[[], Any]] = None
    on_play_complete: Optional[Callable[[bool], Any]] = None
    queued_at: float = 0.0
    ttl_seconds: float = 45.0
    star_system: str = ""
    is_sfx: bool = False


class TTSManager:
    """
    Manages ambient radio voice selection, radio bandpass filtering, and a
    lowest-priority (PRIORITY_AMBIENT = 0), strictly non-overlapping, immediately
    preemptible audio playback queue.
    """

    def __init__(
        self,
        engine: Any = None,
        max_ambient_queue: int = 2,
        playback_callback: Optional[Callable[[bytes, int], Any]] = None,
        post_speech_delay_sec: float = 0.65,
    ):
        self.engine = engine
        self.max_ambient_queue = max(1, int(max_ambient_queue or 2))
        self.playback_callback = playback_callback
        self.post_speech_delay_sec = max(0.0, float(post_speech_delay_sec))
        self.voice_selector = AllegianceVoiceSelector()

        self._lock = threading.RLock()
        self._queue: Deque[AmbientAudioItem] = collections.deque()
        self._ambient_playing = False
        self._cancel_event = threading.Event()
        self._wake_event = threading.Event()
        self._stop_worker = False
        self._worker_thread: Optional[threading.Thread] = None

        self._floor_cond = threading.Condition(self._lock)
        self._floor_holder: Optional[str] = None
        self._floor_waiters: List[Tuple[int, int, str]] = []
        self._floor_seq: int = 0
        self._pending_floor_waiters: List[Tuple[int, int]] = []
        self._ambient_inflight: int = 0
        self._last_ambient_finished_mono: float = 0.0
        self._last_floor_released_mono: float = 0.0

    def _ensure_worker_started(self) -> None:
        with self._lock:
            if self._stop_worker:
                return
            if self._worker_thread is None or not self._worker_thread.is_alive():
                self._worker_thread = threading.Thread(
                    target=self._worker_loop,
                    daemon=True,
                    name="AmbientTTSQueueWorker",
                )
                self._worker_thread.start()

    def is_ptt_or_user_active(self) -> bool:
        """Returns True if the user is actively holding PTT or speaking into the mic."""
        eng = self.engine
        if eng is None:
            return False
        if getattr(eng, "is_user_speaking", False) or getattr(eng, "_user_speaking", False):
            return True
        if getattr(eng, "_ptt_active", False):
            return True
        audio = getattr(eng, "audio", None)
        if audio is not None:
            if getattr(audio, "ptt_active", False):
                return True
            if getattr(audio, "_is_in_speech", False):
                return True
        return False

    def is_higher_priority_active(self) -> bool:
        """
        Returns True if higher-priority Co-Pilot/Crew speech, user PTT/mic speech,
        or a voice preview/feedback turn is currently active.
        """
        eng = self.engine
        if eng is None:
            return False
        with self._lock:
            amb_active = self._ambient_playing
        if getattr(eng, "_is_speaking", False):
            return True
        # SolenethEngine.is_speaking is a @property aggregating audio.is_speaking;
        # only consult it when ambient playback is NOT driving audio, OR when it is
        # a plain boolean attribute on test doubles.
        is_prop = isinstance(getattr(type(eng), "is_speaking", None), property)
        if (not amb_active or not is_prop) and getattr(eng, "is_speaking", False):
            return True
        if self.is_ptt_or_user_active():
            return True
        audio = getattr(eng, "audio", None)
        if audio is not None and not amb_active and getattr(audio, "is_speaking", False):
            return True
        player = getattr(eng, "audio_player", None)
        if player is not None and not amb_active and getattr(player, "is_playing", False):
            return True
        return False

    def begin_ambient_generation(self) -> None:
        """Marks that an ambient line is actively being generated/synthesized."""
        with self._lock:
            self._ambient_inflight += 1

    def end_ambient_generation(self) -> None:
        """Marks completion of an in-flight ambient line generation."""
        with self._lock:
            self._ambient_inflight = max(0, self._ambient_inflight - 1)

    @contextlib.contextmanager
    def ambient_generation_scope(self) -> Iterator[None]:
        self.begin_ambient_generation()
        try:
            yield
        finally:
            self.end_ambient_generation()

    def has_ambient_activity(self, recent_grace_sec: float = 8.0) -> bool:
        """
        Returns True if ambient audio is currently generating, playing, queued, or
        finished within `recent_grace_sec` seconds. Used to suppress redundant routine
        proactive callouts when ambient chatter has already claimed an event.
        """
        with self._lock:
            self._prune_expired_locked()
            if self._ambient_inflight > 0 or self._ambient_playing or bool(self._queue):
                return True
            if recent_grace_sec > 0.0 and self._last_ambient_finished_mono > 0.0:
                if (time.monotonic() - self._last_ambient_finished_mono) < recent_grace_sec:
                    return True
            return False

    @contextlib.contextmanager
    def pending_floor_scope(self, priority: int = FLOOR_PRIORITY_USER_REPLY) -> Iterator[None]:
        """
        Signals to lower-priority workers (such as the ambient queue) that a higher-priority
        speaker is currently pre-synthesizing audio and should take the next floor turn.
        """
        token_entry: Tuple[int, int]
        with self._floor_cond:
            self._floor_seq += 1
            token_entry = (int(priority), self._floor_seq)
            self._pending_floor_waiters.append(token_entry)
            self._floor_cond.notify_all()
        try:
            yield
        finally:
            with self._floor_cond:
                if token_entry in self._pending_floor_waiters:
                    self._pending_floor_waiters.remove(token_entry)
                self._floor_cond.notify_all()
                self._wake_event.set()

    def is_floor_busy(self) -> bool:
        with self._lock:
            return self._floor_holder is not None

    def has_higher_priority_waiter(self, my_priority: int = FLOOR_PRIORITY_AMBIENT) -> bool:
        with self._lock:
            if any(-entry[0] > my_priority for entry in self._floor_waiters):
                return True
            if any(prio > my_priority for prio, _ in self._pending_floor_waiters):
                return True
            return False

    def acquire_speech_floor(
        self,
        priority: int = FLOOR_PRIORITY_USER_REPLY,
        owner: str = "crew",
        timeout: float = 25.0,
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> Optional[str]:
        """
        Blocks until the single shared speaker floor is free and this caller holds the highest
        waiting priority (FIFO on ties, with a brief natural breath between speakers).
        """
        deadline = time.monotonic() + max(0.0, float(timeout))
        entry: Optional[Tuple[int, int, str]] = None
        token = ""
        with self._floor_cond:
            if self._stop_worker or (callable(cancel_check) and cancel_check()):
                return None
            self._floor_seq += 1
            seq = self._floor_seq
            token = f"{owner or 'speaker'}:{seq}"
            entry = (-int(priority), seq, token)
            heapq.heappush(self._floor_waiters, entry)
            self._floor_cond.notify_all()

            try:
                while True:
                    if self._stop_worker or (callable(cancel_check) and cancel_check()):
                        return None
                    if self._floor_holder is None and self._floor_waiters and self._floor_waiters[0][2] == token:
                        if self._last_floor_released_mono > 0.0 and self.post_speech_delay_sec > 0.0:
                            elapsed = time.monotonic() - self._last_floor_released_mono
                            breath_rem = self.post_speech_delay_sec - elapsed
                            if breath_rem > 0.005:
                                rem_timeout = deadline - time.monotonic()
                                if rem_timeout <= 0.0:
                                    return None
                                self._floor_cond.wait(timeout=min(0.05, breath_rem, rem_timeout))
                                continue
                        heapq.heappop(self._floor_waiters)
                        entry = None
                        self._floor_holder = token
                        return token

                    rem = deadline - time.monotonic()
                    if rem <= 0.0:
                        return None
                    self._floor_cond.wait(timeout=min(0.1, rem))
            finally:
                if entry is not None and entry in self._floor_waiters:
                    self._floor_waiters.remove(entry)
                    heapq.heapify(self._floor_waiters)
                    self._floor_cond.notify_all()

    async def acquire_speech_floor_async(
        self,
        priority: int = FLOOR_PRIORITY_USER_REPLY,
        owner: str = "crew",
        timeout: float = 25.0,
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> Optional[str]:
        return await asyncio.to_thread(
            self.acquire_speech_floor,
            priority=priority,
            owner=owner,
            timeout=timeout,
            cancel_check=cancel_check,
        )

    def release_speech_floor(self, token: Optional[str]) -> None:
        if not token:
            return
        with self._floor_cond:
            if self._floor_holder == token:
                self._floor_holder = None
                self._last_floor_released_mono = time.monotonic()
                self._floor_cond.notify_all()
                self._wake_event.set()

    def is_ambient_playing(self) -> bool:
        with self._lock:
            return self._ambient_playing

    def queued_ambient_count(self) -> int:
        with self._lock:
            return len(self._queue)

    @staticmethod
    def _is_sfx_item(item: AmbientAudioItem) -> bool:
        """Returns True for non-radio SFX clips (explicit is_sfx or channel 'sfx' / '*_sfx')."""
        if bool(getattr(item, "is_sfx", False)):
            return True
        ch = str(getattr(item, "channel", "") or "").strip().lower()
        return ch == "sfx" or ch.endswith("_sfx")

    def enqueue_ambient(
        self,
        pcm_bytes: bytes,
        *,
        apply_bandpass: bool = True,
        sample_rate: int = DEFAULT_SAMPLE_RATE,
        sender: str = "",
        text: str = "",
        channel: str = "ambient",
        priority: int = PRIORITY_AMBIENT,
        start_worker: bool = True,
        on_play_start: Optional[Callable[[], Any]] = None,
        on_play_complete: Optional[Callable[[bool], Any]] = None,
        allow_queue_when_busy: bool = True,
        ttl_seconds: float = 45.0,
        star_system: str = "",
        is_sfx: Optional[bool] = None,
    ) -> bool:
        """
        Queues ambient radio PCM at PRIORITY_AMBIENT.
        - Rejects immediately when higher-priority speech is active only if `allow_queue_when_busy=False`.
        - Rejects if user PTT/mic input is currently active.
        - Applies the radio bandpass filter when `apply_bandpass=True`.
        - Never overlaps with itself or interrupts active crew/user speech.
        """
        if not pcm_bytes or len(pcm_bytes) < 2:
            return False
        if self.is_ptt_or_user_active():
            return False
        if priority <= PRIORITY_AMBIENT and not allow_queue_when_busy and self.is_higher_priority_active():
            return False

        processed = (
            apply_radio_bandpass_filter(pcm_bytes, sample_rate=sample_rate)
            if apply_bandpass
            else pcm_bytes
        )
        if not processed:
            return False

        ch_low = str(channel or "").strip().lower()
        resolved_is_sfx = bool(is_sfx) if is_sfx is not None else (ch_low == "sfx" or ch_low.endswith("_sfx"))
        item = AmbientAudioItem(
            text=text,
            pcm_bytes=processed,
            priority=priority,
            sample_rate=sample_rate,
            apply_bandpass=apply_bandpass,
            sender=sender,
            channel=channel,
            on_play_start=on_play_start,
            on_play_complete=on_play_complete,
            queued_at=time.monotonic(),
            ttl_seconds=max(0.0, float(ttl_seconds if ttl_seconds is not None else 45.0)),
            star_system=str(star_system or "").strip(),
            is_sfx=resolved_is_sfx,
        )

        with self._lock:
            if self._stop_worker:
                return False
            while len(self._queue) >= self.max_ambient_queue:
                self._queue.popleft()
            self._queue.append(item)
            if not self._ambient_playing:
                self._cancel_event.clear()
            self._wake_event.set()

        if start_worker:
            self._ensure_worker_started()
        return True

    def enqueue_audio_bytes(
        self,
        raw_bytes: bytes,
        *,
        apply_bandpass: bool = False,
        gain: float = 0.85,
        max_duration_sec: Optional[float] = 15.0,
        filename_hint: str = "",
        sender: str = "",
        text: str = "",
        channel: str = "sfx",
        priority: int = PRIORITY_AMBIENT,
        start_worker: bool = True,
        on_play_start: Optional[Callable[[], Any]] = None,
        on_play_complete: Optional[Callable[[bool], Any]] = None,
        allow_queue_when_busy: bool = True,
        ttl_seconds: float = 30.0,
        star_system: str = "",
        is_sfx: Optional[bool] = None,
    ) -> bool:
        """
        Decodes encoded audio bytes (`.opus`, `.ogg`, `.mp3`, `.wav`, `.flac`) to
        24 kHz mono 16-bit PCM and queues them onto the ambient playback floor.
        """
        if not raw_bytes or self.is_ptt_or_user_active():
            return False
        try:
            pcm_bytes = decode_audio_bytes_to_pcm16(
                raw_bytes,
                target_sample_rate=DEFAULT_SAMPLE_RATE,
                gain=gain,
                max_duration_sec=max_duration_sec,
                filename_hint=filename_hint,
            )
        except Exception as exc:
            logger.warning(
                "[TTS_MANAGER] Failed decoding audio bytes (%s): %s",
                filename_hint or "inline",
                exc,
            )
            return False
        return self.enqueue_ambient(
            pcm_bytes,
            apply_bandpass=apply_bandpass,
            sample_rate=DEFAULT_SAMPLE_RATE,
            sender=sender,
            text=text,
            channel=channel,
            priority=priority,
            start_worker=start_worker,
            on_play_start=on_play_start,
            on_play_complete=on_play_complete,
            allow_queue_when_busy=allow_queue_when_busy,
            ttl_seconds=ttl_seconds,
            star_system=star_system,
            is_sfx=is_sfx,
        )

    def enqueue_audio_file(
        self,
        file_path: Union[str, os.PathLike],
        *,
        apply_bandpass: bool = False,
        gain: float = 0.85,
        max_duration_sec: Optional[float] = 15.0,
        sender: str = "",
        text: str = "",
        channel: str = "sfx",
        priority: int = PRIORITY_AMBIENT,
        start_worker: bool = True,
        on_play_start: Optional[Callable[[], Any]] = None,
        on_play_complete: Optional[Callable[[bool], Any]] = None,
        allow_queue_when_busy: bool = True,
        ttl_seconds: float = 30.0,
        star_system: str = "",
        is_sfx: Optional[bool] = None,
    ) -> bool:
        """
        Reads and decodes an audio file (`.opus`, `.ogg`, `.mp3`, `.wav`, `.flac`) to
        24 kHz mono 16-bit PCM and queues it onto the ambient playback floor.
        """
        if self.is_ptt_or_user_active():
            return False
        try:
            pcm_bytes = decode_audio_file_to_pcm16(
                file_path,
                target_sample_rate=DEFAULT_SAMPLE_RATE,
                gain=gain,
                max_duration_sec=max_duration_sec,
            )
        except (OSError, ValueError) as exc:
            logger.warning(
                "[TTS_MANAGER] Failed decoding audio file '%s': %s",
                file_path,
                exc,
            )
            return False
        return self.enqueue_ambient(
            pcm_bytes,
            apply_bandpass=apply_bandpass,
            sample_rate=DEFAULT_SAMPLE_RATE,
            sender=sender,
            text=text,
            channel=channel,
            priority=priority,
            start_worker=start_worker,
            on_play_start=on_play_start,
            on_play_complete=on_play_complete,
            allow_queue_when_busy=allow_queue_when_busy,
            ttl_seconds=ttl_seconds,
            star_system=star_system,
            is_sfx=is_sfx,
        )

    def clear_stale_system_items(self, current_system: str) -> int:
        """Removes queued ambient items tagged with a different star system."""
        cur = str(current_system or "").strip().lower()
        if not cur:
            return 0
        removed = 0
        with self._lock:
            if not self._queue:
                return 0
            kept: List[AmbientAudioItem] = []
            for item in self._queue:
                sys_tag = str(item.star_system or "").strip().lower()
                if sys_tag and sys_tag != cur:
                    removed += 1
                else:
                    kept.append(item)
            if removed:
                self._queue = collections.deque(kept)
        return removed

    def preempt_ambient(self, reason: str = "", clear_queue: Optional[bool] = None) -> bool:
        """
        Immediately cancels active ambient radio playback.
        When `clear_queue=False` (default for `copilot_speech` / `feedback_speech`),
        pending queued ambient items remain in the queue to play after crew finishes.
        """
        reason_low = str(reason or "").strip().lower()
        if clear_queue is None:
            clear_queue = reason_low not in ("copilot_speech", "feedback_speech")

        had_work = False
        was_playing = False
        with self._lock:
            was_playing = self._ambient_playing
            if clear_queue and self._queue:
                self._queue.clear()
                had_work = True
            if was_playing:
                had_work = True
                self._ambient_playing = False
                self._cancel_event.set()
            elif clear_queue:
                self._cancel_event.set()
            self._floor_cond.notify_all()
            self._wake_event.set()

        if was_playing:
            eng = self.engine
            if eng is not None:
                audio = getattr(eng, "audio", None)
                if audio is not None and hasattr(audio, "clear_output_buffer"):
                    try:
                        audio.clear_output_buffer()
                    except Exception:
                        pass
                player = getattr(eng, "audio_player", None)
                if player is not None and hasattr(player, "trigger_barge_in"):
                    try:
                        player.trigger_barge_in()
                    except Exception:
                        pass
        if had_work:
            logger.debug(
                "[TTS_MANAGER] Preempted ambient radio audio (reason=%s, clear_queue=%s)",
                reason or "unspecified",
                clear_queue,
            )
        return had_work

    def _emit_chunk(self, chunk: bytes, sample_rate: int) -> None:
        if callable(self.playback_callback):
            self.playback_callback(chunk, sample_rate)
            return
        eng = self.engine
        if eng is not None and hasattr(eng, "_emit_tts_pcm_chunk"):
            eng._emit_tts_pcm_chunk(chunk, sample_rate=sample_rate)

    def _finish_output(self) -> None:
        if callable(self.playback_callback):
            return
        eng = self.engine
        if eng is not None and hasattr(eng, "_finish_tts_output"):
            try:
                eng._finish_tts_output()
            except Exception:
                pass

    def _acquire_ambient_duck(self) -> Optional[Any]:
        """Acquires the ambient audio ducking lease when playing on desktop speakers."""
        eng = self.engine
        if eng is None:
            return None
        duck_svc = getattr(eng, "audio_ducking_service", None)
        if duck_svc is None:
            return None
        srv = getattr(eng, "_companion_server", None)
        if (
            srv is not None
            and callable(getattr(srv, "has_active_phone_tts", None))
            and srv.has_active_phone_tts()
        ):
            return None
        try:
            if callable(getattr(duck_svc, "duck_for_holder", None)):
                return duck_svc if duck_svc.duck_for_holder("ambient") else None
            if callable(getattr(duck_svc, "duck_all", None)):
                duck_svc.duck_all()
                return duck_svc
        except Exception as exc:
            logger.debug("[TTS_MANAGER] Ambient audio duck acquire failed: %s", exc)
        return None

    def _release_ambient_duck(self, duck_svc: Any, wait_delay: bool = True) -> None:
        """Releases the ambient audio ducking lease acquired for playback."""
        if duck_svc is None:
            return
        try:
            if callable(getattr(duck_svc, "unduck_for_holder", None)):
                duck_svc.unduck_for_holder("ambient", wait_delay=wait_delay)
            elif callable(getattr(duck_svc, "restore_all", None)):
                duck_svc.restore_all()
        except Exception as exc:
            logger.debug("[TTS_MANAGER] Ambient audio duck release failed: %s", exc)

    def play_item_blocking(
        self,
        item: AmbientAudioItem,
        realtime_pacing: bool = True,
        floor_token: Optional[str] = None,
    ) -> bool:
        """
        Streams a single ambient item in small (~40ms) chunks to completion.
        Does NOT preempt itself mid-sentence if crew prepares a reply; only aborts
        on hard user interrupts (PTT / Stop / Shutdown / Jump) or explicit `preempt_ambient()`.
        """
        if self._cancel_event.is_set() or self.is_higher_priority_active():
            return False

        own_token: Optional[str] = None
        if floor_token is None:
            own_token = self.acquire_speech_floor(
                priority=FLOOR_PRIORITY_AMBIENT,
                owner="ambient",
                timeout=0.25,
                cancel_check=lambda: self._stop_worker or self._cancel_event.is_set() or self.is_ptt_or_user_active(),
            )
            if own_token is None:
                return False

        # ~40ms at 24kHz mono 16-bit PCM = 1920 bytes
        chunk_bytes = max(320, int(item.sample_rate * 0.04) * 2)
        chunk_bytes -= chunk_bytes % 2
        pcm = item.pcm_bytes
        total_len = len(pcm)

        with self._lock:
            self._ambient_playing = True
            self._cancel_event.clear()

        if callable(item.on_play_start):
            try:
                item.on_play_start()
            except Exception:
                pass

        played_ok = False
        duck_svc = None
        try:
            duck_svc = self._acquire_ambient_duck()
            if self._stop_worker or self._cancel_event.is_set() or self.is_ptt_or_user_active():
                interrupt_reason = "ptt" if self.is_ptt_or_user_active() else "stop_playback"
                self.preempt_ambient(interrupt_reason)
                return False

            offset = 0
            while offset < total_len:
                if self._stop_worker or self._cancel_event.is_set() or self.is_ptt_or_user_active():
                    interrupt_reason = "ptt" if self.is_ptt_or_user_active() else "stop_playback"
                    self.preempt_ambient(interrupt_reason)
                    return False

                end = min(total_len, offset + chunk_bytes)
                slice_bytes = pcm[offset:end]
                if len(slice_bytes) >= 2:
                    self._emit_chunk(slice_bytes, item.sample_rate)
                offset = end

                if realtime_pacing and offset < total_len:
                    slice_sec = (len(slice_bytes) / 2.0) / max(1, item.sample_rate)
                    if self._cancel_event.wait(timeout=min(0.05, slice_sec * 0.8)):
                        return False

            if self._cancel_event.is_set() or self.is_ptt_or_user_active():
                interrupt_reason = "ptt" if self.is_ptt_or_user_active() else "stop_playback"
                self.preempt_ambient(interrupt_reason)
                return False

            self._finish_output()

            # Wait for desktop output buffer to drain cleanly while only watching for hard interrupts
            eng = self.engine
            audio = getattr(eng, "audio", None) if eng is not None else None
            if audio is not None and hasattr(audio, "is_output_empty"):
                deadline = time.monotonic() + max(0.5, (total_len / 2.0) / max(1, item.sample_rate) + 1.0)
                while not audio.is_output_empty() and time.monotonic() < deadline:
                    if self._stop_worker or self._cancel_event.is_set() or self.is_ptt_or_user_active():
                        interrupt_reason = "ptt" if self.is_ptt_or_user_active() else "stop_playback"
                        self.preempt_ambient(interrupt_reason)
                        return False
                    time.sleep(0.025)
            with self._lock:
                if not self._is_sfx_item(item):
                    self._last_ambient_finished_mono = time.monotonic()
            played_ok = True
            return True
        finally:
            with self._lock:
                self._ambient_playing = False
            wait_restore = played_ok and not self.has_higher_priority_waiter(FLOOR_PRIORITY_AMBIENT)
            self._release_ambient_duck(duck_svc, wait_delay=wait_restore)
            if own_token is not None:
                self.release_speech_floor(own_token)
            if floor_token is None and callable(item.on_play_complete):
                try:
                    item.on_play_complete(played_ok)
                except Exception:
                    pass

    def _prune_expired_locked(self) -> None:
        if not self._queue:
            return
        now_mono = time.monotonic()
        kept = [
            it for it in self._queue
            if it.ttl_seconds <= 0.0 or it.queued_at <= 0.0 or (now_mono - it.queued_at) <= it.ttl_seconds
        ]
        if len(kept) != len(self._queue):
            self._queue = collections.deque(kept)

    def _worker_loop(self) -> None:
        while not self._stop_worker:
            has_items = False
            with self._lock:
                self._prune_expired_locked()
                has_items = bool(self._queue)
                if not has_items:
                    self._wake_event.clear()

            if not has_items:
                self._wake_event.wait(timeout=0.5)
                continue

            if (
                self.is_higher_priority_active()
                or self.is_floor_busy()
                or self.has_higher_priority_waiter(FLOOR_PRIORITY_AMBIENT)
            ):
                time.sleep(0.1)
                continue

            token = self.acquire_speech_floor(
                priority=FLOOR_PRIORITY_AMBIENT,
                owner="ambient",
                timeout=0.5,
                cancel_check=lambda: self._stop_worker or self.is_ptt_or_user_active(),
            )
            if token is None:
                continue

            item: Optional[AmbientAudioItem] = None
            played_ok = False
            try:
                with self._lock:
                    self._prune_expired_locked()
                    if (
                        self._queue
                        and not self.is_higher_priority_active()
                        and not self.has_higher_priority_waiter(FLOOR_PRIORITY_AMBIENT)
                    ):
                        self._cancel_event.clear()
                        item = self._queue.popleft()

                if item is not None:
                    played_ok = self.play_item_blocking(item, realtime_pacing=True, floor_token=token)
            finally:
                self.release_speech_floor(token)
            if item is not None and callable(item.on_play_complete):
                try:
                    item.on_play_complete(played_ok)
                except Exception:
                    pass

    def stop(self) -> None:
        self._stop_worker = True
        self.preempt_ambient("shutdown")
        with self._floor_cond:
            self._floor_holder = None
            self._floor_waiters.clear()
            self._pending_floor_waiters.clear()
            self._floor_cond.notify_all()
        self._wake_event.set()
        t = self._worker_thread
        if t is not None and t.is_alive() and t is not threading.current_thread():
            t.join(timeout=1.0)
