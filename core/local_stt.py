"""
Soleneth - Local CPU Speech-to-Text Engine (sherpa-onnx Parakeet TDT / Moonshine / Whisper int8)
Provides fast, high-accuracy, $0.00 offline transcription for Game Mode PTT
running strictly on CPU (0% GPU / 0 MB VRAM impact on games).
"""

import io
import os
import re
import shutil
import tarfile
import threading
import time
import urllib.request
import wave
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

import numpy as np
from core.logger import get_logger

logger = get_logger("LocalSTT")


def apply_game_stt_corrections(transcript: str, corrections: Optional[Dict[str, str]]) -> str:
    """
    Applies per-game declarative phonetic STT vocabulary corrections
    case-insensitively on word boundaries in a single non-recursive pass (<0.05ms overhead).
    100% game-agnostic: all vocabulary mappings live in each game's module.json (`stt_corrections`).
    """
    txt = (transcript or "").strip()
    if not txt or not isinstance(corrections, dict) or not corrections:
        return txt

    lookup: Dict[str, str] = {}
    for wrong, right in corrections.items():
        w_clean = re.sub(r"\s+", " ", str(wrong or "").strip()).lower()
        r_clean = str(right or "").strip()
        if w_clean and r_clean:
            lookup[w_clean] = r_clean
    if not lookup:
        return txt

    # Longest patterns first inside one alternation so compound phrases win without recursive re-mutation
    keys = sorted(lookup.keys(), key=len, reverse=True)
    pat = re.compile(
        r"\b(?:" + "|".join(re.escape(k) for k in keys) + r")\b",
        flags=re.IGNORECASE,
    )

    def _repl(m: re.Match) -> str:
        matched = m.group(0)
        key = re.sub(r"\s+", " ", matched.lower())
        right = lookup.get(key, matched)
        if matched and matched[0].isupper() and right:
            return right[0].upper() + right[1:]
        return right

    return pat.sub(_repl, txt)

DEFAULT_MODEL_SUBDIR = "sherpa-onnx-nemo-parakeet-tdt-0.6b-v2-int8"
PARAKEET_DOWNLOAD_URL = (
    "https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/"
    "sherpa-onnx-nemo-parakeet-tdt-0.6b-v2-int8.tar.bz2"
)
PREFERRED_MODEL_SUBDIRS = (
    "sherpa-onnx-nemo-parakeet-tdt-0.6b-v2-int8",
    "sherpa-onnx-moonshine-base-en-int8",
    "sherpa-onnx-moonshine-tiny-en-int8",
)


def _is_valid_stt_dir(cand: Path) -> bool:
    if not cand or not cand.is_dir():
        return False
    if not (cand / "tokens.txt").is_file():
        return False
    encoders = []
    for name in ("encoder.int8.onnx", "encode.int8.onnx"):
        p = cand / name
        if p.is_file():
            encoders.append(p)
    if not encoders:
        encoders = list(cand.glob("*encoder*.onnx"))
    if not encoders:
        return False
    # Verify external ONNX weight files (e.g. upstream Parakeet encoder.int8.weights) exist & are non-empty
    for enc in encoders:
        try:
            if enc.stat().st_size < 25 * 1024 * 1024:
                blob = enc.read_bytes()
                if b".weights" in blob:
                    expected_weights = cand / f"{enc.stem}.weights"
                    if not expected_weights.is_file() or expected_weights.stat().st_size <= 0:
                        logger.warning(
                            "[LOCAL STT] Invalid STT dir '%s': '%s' references external weights '%s' which is missing/empty.",
                            cand,
                            enc.name,
                            expected_weights.name,
                        )
                        return False
        except Exception:
            return False
    return True


def _resolve_stt_model_dir(custom_dir: Optional[str] = None) -> Optional[Path]:
    """Locates the bundled local STT model directory in dev or frozen PyInstaller mode."""
    candidates = []
    if custom_dir:
        candidates.append(Path(custom_dir))

    try:
        from core.paths import resource_path, get_user_data_dir
        for sub in PREFERRED_MODEL_SUBDIRS:
            candidates.append(Path(resource_path(os.path.join("models", "stt", sub))))
        candidates.append(Path(resource_path(os.path.join("models", "stt"))))
        for sub in PREFERRED_MODEL_SUBDIRS:
            candidates.append(Path(get_user_data_dir()) / "models" / "stt" / sub)
    except Exception as exc:
        logger.warning("[LOCAL STT] Failed resolving bundled/user model directories: %s", exc)

    repo_root = Path(__file__).resolve().parent.parent
    for sub in PREFERRED_MODEL_SUBDIRS:
        candidates.append(repo_root / "models" / "stt" / sub)
    candidates.append(repo_root / "models" / "stt")

    for cand in candidates:
        if _is_valid_stt_dir(cand):
            return cand
        if cand and cand.is_dir():
            for child in sorted(cand.iterdir()):
                if _is_valid_stt_dir(child):
                    return child
    return None


class LocalGameSTT:
    """
    Lazy-loaded, thread-safe CPU speech-to-text recognizer powered by sherpa-onnx.
    Designed exclusively for fast, zero-cost Game Mode PTT interception (macros,
    data pops, and text-only LLM routing) with 0% GPU/VRAM usage.
    """

    def __init__(
        self,
        model_dir: Optional[str] = None,
        num_threads: int = 4,
    ):
        self._custom_model_dir = model_dir
        self._num_threads = max(1, int(num_threads or 4))
        self._lock = threading.RLock()
        self._recognizer = None
        self._model_dir: Optional[Path] = None
        self._model_kind: str = ""
        self._load_error: Optional[str] = None

    def is_available(self) -> bool:
        """Returns True if sherpa_onnx is importable and local STT weights exist on disk."""
        try:
            import sherpa_onnx  # noqa: F401
        except Exception:
            return False
        return _resolve_stt_model_dir(self._custom_model_dir) is not None

    @property
    def is_loaded(self) -> bool:
        return self._recognizer is not None

    @property
    def model_info(self) -> dict:
        return {
            "available": self.is_available(),
            "loaded": self.is_loaded,
            "model_kind": self._model_kind,
            "model_dir": str(self._model_dir) if self._model_dir else "",
            "num_threads": self._num_threads,
            "provider": "cpu",
            "load_error": self._load_error or "",
        }

    def ensure_loaded(self) -> bool:
        """Lazily initializes the sherpa-onnx OfflineRecognizer on CPU (idempotent)."""
        if self._recognizer is not None:
            return True
        with self._lock:
            if self._recognizer is not None:
                return True
            t0 = time.perf_counter()
            try:
                import sherpa_onnx
            except Exception as exc:
                self._load_error = f"sherpa_onnx not installed: {exc}"
                logger.info("[LOCAL STT] %s", self._load_error)
                return False

            mdir = _resolve_stt_model_dir(self._custom_model_dir)
            if mdir is None:
                self._load_error = "Local STT model files not found under models/stt/"
                logger.info("[LOCAL STT] %s", self._load_error)
                return False

            tokens = mdir / "tokens.txt"
            try:
                # 1. NVIDIA NeMo Parakeet TDT / Transducer (encoder + decoder + joiner)
                joi_list = sorted(mdir.glob("*joiner*.onnx"))
                if joi_list:
                    enc_list = sorted(mdir.glob("*encoder*.onnx"))
                    dec_list = sorted(mdir.glob("*decoder*.onnx"))
                    if enc_list and dec_list:
                        mtype = "nemo_transducer" if ("nemo" in mdir.name.lower() or "parakeet" in mdir.name.lower()) else "transducer"
                        self._recognizer = sherpa_onnx.OfflineRecognizer.from_transducer(
                            encoder=str(enc_list[0]),
                            decoder=str(dec_list[0]),
                            joiner=str(joi_list[0]),
                            tokens=str(tokens),
                            num_threads=self._num_threads,
                            provider="cpu",
                            model_type=mtype,
                            decoding_method="greedy_search",
                        )
                        self._model_kind = "parakeet_tdt_int8" if "parakeet" in mdir.name.lower() else f"{mtype}_int8"
                    else:
                        self._load_error = f"Incomplete transducer model files in {mdir}"
                        logger.warning("[LOCAL STT] %s", self._load_error)
                        return False
                # 2. Moonshine v1 (preprocess + encode + uncached_decode + cached_decode)
                elif (mdir / "preprocess.onnx").is_file() and (mdir / "encode.int8.onnx").is_file() and (mdir / "uncached_decode.int8.onnx").is_file() and (mdir / "cached_decode.int8.onnx").is_file():
                    self._recognizer = sherpa_onnx.OfflineRecognizer.from_moonshine(
                        preprocessor=str(mdir / "preprocess.onnx"),
                        encoder=str(mdir / "encode.int8.onnx"),
                        uncached_decoder=str(mdir / "uncached_decode.int8.onnx"),
                        cached_decoder=str(mdir / "cached_decode.int8.onnx"),
                        tokens=str(tokens),
                        num_threads=self._num_threads,
                        provider="cpu",
                    )
                    self._model_kind = "moonshine_v1_int8"
                # 3. Moonshine v2 (encoder + decoder)
                elif (mdir / "encoder.int8.onnx").is_file() and (mdir / "decoder.int8.onnx").is_file() and "moonshine" in mdir.name.lower():
                    self._recognizer = sherpa_onnx.OfflineRecognizer.from_moonshine_v2(
                        encoder=str(mdir / "encoder.int8.onnx"),
                        decoder=str(mdir / "decoder.int8.onnx"),
                        tokens=str(tokens),
                        num_threads=self._num_threads,
                        provider="cpu",
                    )
                    self._model_kind = "moonshine_v2_int8"
                # 4. Whisper fallback (encoder + decoder)
                else:
                    enc_list = sorted(mdir.glob("*encoder*.onnx"))
                    dec_list = sorted(mdir.glob("*decoder*.onnx"))
                    if enc_list and dec_list:
                        self._recognizer = sherpa_onnx.OfflineRecognizer.from_whisper(
                            encoder=str(enc_list[0]),
                            decoder=str(dec_list[0]),
                            tokens=str(tokens),
                            language="en",
                            task="transcribe",
                            num_threads=self._num_threads,
                            provider="cpu",
                        )
                        self._model_kind = "whisper_int8"
                    else:
                        self._load_error = f"Unsupported STT model layout in {mdir}"
                        logger.warning("[LOCAL STT] %s", self._load_error)
                        return False

                self._model_dir = mdir
                self._load_error = None
                load_ms = (time.perf_counter() - t0) * 1000.0
                logger.info(
                    "[LOCAL STT] Loaded %s from %s in %.1fms (provider=cpu, threads=%d)",
                    self._model_kind,
                    mdir.name,
                    load_ms,
                    self._num_threads,
                )
                return True
            except Exception as exc:
                self._load_error = f"Failed loading local STT model from {mdir}: {exc}"
                logger.warning("[LOCAL STT] %s", self._load_error)
                self._recognizer = None
                return False

    @staticmethod
    def _prepare_waveform(samples: np.ndarray, sample_rate: int = 16000) -> Tuple[np.ndarray, float]:
        """
        Prepares raw microphone audio for Moonshine / Whisper CPU inference:
        - Removes DC offset.
        - Trims leading/trailing dead air (e.g. 1.3s PTT pre-roll + post-speech hold)
          and compresses long internal pauses (>0.5s) down to 200ms while ignoring
          single-frame 20ms keyboard/HOTAS PTT clicks.
        - Gently peak-normalizes quiet headsets (e.g. VR mics around 0.04 RMS) without
          amplifying pure room noise.
        Returns `(prepared_float32_audio, peak_rms)`.
        """
        arr = np.asarray(samples, dtype=np.float32)
        if arr.ndim > 1:
            arr = arr.mean(axis=1, dtype=np.float32)
        if len(arr) == 0:
            return np.zeros(0, dtype=np.float32), 0.0

        arr = arr - float(np.mean(arr))
        frame_len = max(1, int(sample_rate * 0.02))  # 20ms frames
        n_frames = len(arr) // frame_len
        if n_frames < 3:
            peak_rms = float(np.sqrt(np.mean(arr * arr))) if len(arr) else 0.0
            return np.ascontiguousarray(arr, dtype=np.float32), peak_rms

        framed = arr[: n_frames * frame_len].reshape(n_frames, frame_len)
        rms = np.sqrt(np.mean(framed * framed, axis=1))
        peak_rms = float(np.max(rms))
        if peak_rms < 1e-4:
            return np.ascontiguousarray(arr, dtype=np.float32), peak_rms

        noise_floor = float(np.percentile(rms, 20))
        ref_rms = float(np.percentile(rms, 95))
        thresh = max(0.005, noise_floor * 2.4, ref_rms * 0.14)
        active_mask = rms >= thresh

        # Build contiguous speech islands, ignoring isolated 1-frame (20ms) key clicks
        islands = []
        i = 0
        min_island_frames = 2 if n_frames >= 6 else 1
        while i < n_frames:
            if active_mask[i]:
                j = i
                while j < n_frames and active_mask[j]:
                    j += 1
                if (j - i) >= min_island_frames:
                    islands.append([i, j])
                i = j
            else:
                i += 1

        if not islands:
            # Fall back to any frame above threshold if clip was ultra-short
            any_active = np.where(active_mask)[0]
            if len(any_active) > 0:
                islands = [[int(any_active[0]), int(any_active[-1]) + 1]]
            else:
                return np.ascontiguousarray(arr, dtype=np.float32), peak_rms

        # Pad each island generously (280ms pre-pad so soft opening consonants are never clipped,
        # 220ms post-pad) and merge islands separated by < 600ms
        pre_pad_frames = max(1, int(0.28 / 0.02))
        post_pad_frames = max(1, int(0.22 / 0.02))
        merge_gap_frames = max(1, int(0.60 / 0.02))
        merged = []
        for s, e in islands:
            ps = max(0, s - pre_pad_frames)
            pe = min(n_frames, e + post_pad_frames)
            if merged and ps <= merged[-1][1] + merge_gap_frames:
                merged[-1][1] = max(merged[-1][1], pe)
            else:
                merged.append([ps, pe])

        if len(merged) == 1:
            trimmed = arr[merged[0][0] * frame_len : merged[0][1] * frame_len]
        else:
            bridge = np.zeros(int(sample_rate * 0.20), dtype=np.float32)
            parts = []
            for idx, (s, e) in enumerate(merged):
                if idx > 0:
                    parts.append(bridge)
                parts.append(arr[s * frame_len : e * frame_len])
            trimmed = np.concatenate(parts)

        # Gentle peak normalization for quiet microphones (using 99th percentile so clicks don't crush gain)
        if len(trimmed) > 0:
            p99 = float(np.percentile(np.abs(trimmed), 99))
            if 0.003 < p99 < 0.45:
                gain = min(8.0, 0.55 / p99)
                trimmed = np.clip(trimmed * gain, -1.0, 1.0)

        return np.ascontiguousarray(trimmed, dtype=np.float32), peak_rms

    def _decode_array(self, arr: np.ndarray, sample_rate: int) -> str:
        with self._lock:
            stream = self._recognizer.create_stream()
            stream.accept_waveform(int(sample_rate), arr)
            self._recognizer.decode_stream(stream)
            return str(getattr(stream.result, "text", "") or "").strip()

    def transcribe_samples(
        self,
        samples: np.ndarray,
        sample_rate: int = 16000,
    ) -> Tuple[str, float]:
        """Transcribes a 1-D float32 numpy waveform in [-1, 1] and returns `(text, elapsed_ms)`."""
        if samples is None or len(samples) == 0:
            return "", 0.0
        if not self.ensure_loaded():
            return "", 0.0

        t0 = time.perf_counter()
        prepared, peak_rms = self._prepare_waveform(samples, sample_rate=int(sample_rate))
        if len(prepared) == 0:
            return "", 0.0

        text = self._decode_array(prepared, int(sample_rate))
        # Safety retry: if trimming left an unusual boundary on a short clip with real audio, retry normalized full clip
        if not text and peak_rms >= 0.008 and len(prepared) < len(samples) and (len(samples) / max(1, int(sample_rate))) <= 4.0:
            raw = np.asarray(samples, dtype=np.float32)
            if raw.ndim > 1:
                raw = raw.mean(axis=1, dtype=np.float32)
            raw = raw - float(np.mean(raw))
            p99 = float(np.percentile(np.abs(raw), 99)) if len(raw) else 0.0
            if 0.003 < p99 < 0.45:
                raw = np.clip(raw * min(8.0, 0.55 / p99), -1.0, 1.0)
            text = self._decode_array(np.ascontiguousarray(raw, dtype=np.float32), int(sample_rate))

        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        return text, elapsed_ms

    @staticmethod
    def wav_peak_rms(wav_bytes: bytes) -> float:
        """Fast peak 20ms-frame RMS estimate from a WAV byte buffer (0.0 on failure)."""
        if not wav_bytes or len(wav_bytes) < 44:
            return 0.0
        try:
            with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
                if wf.getsampwidth() != 2:
                    return 0.0
                sr = wf.getframerate() or 16000
                ch = wf.getnchannels() or 1
                raw = wf.readframes(wf.getnframes())
            usable = len(raw) - (len(raw) % 2)
            if usable <= 0:
                return 0.0
            arr = np.frombuffer(raw[:usable], dtype=np.int16).astype(np.float32) / 32768.0
            if ch > 1:
                arr = arr[: (len(arr) // ch) * ch].reshape(-1, ch).mean(axis=1)
            frame_len = max(1, int(sr * 0.02))
            n_frames = len(arr) // frame_len
            if n_frames <= 0:
                return float(np.sqrt(np.mean(arr * arr))) if len(arr) else 0.0
            framed = arr[: n_frames * frame_len].reshape(n_frames, frame_len)
            return float(np.max(np.sqrt(np.mean(framed * framed, axis=1))))
        except Exception:
            return 0.0

    def transcribe_pcm16(
        self,
        pcm_bytes: bytes,
        sample_rate: int = 16000,
        channels: int = 1,
    ) -> Tuple[str, float]:
        """Transcribes raw little-endian 16-bit signed PCM audio bytes."""
        if not pcm_bytes:
            return "", 0.0
        usable = len(pcm_bytes) - (len(pcm_bytes) % 2)
        if usable <= 0:
            return "", 0.0
        int16 = np.frombuffer(pcm_bytes[:usable], dtype=np.int16)
        if channels > 1:
            frames = len(int16) // channels
            int16 = int16[: frames * channels].reshape(frames, channels)
        float_samples = int16.astype(np.float32) / 32768.0
        return self.transcribe_samples(float_samples, sample_rate=sample_rate)

    def transcribe_wav_bytes(self, wav_bytes: bytes) -> Tuple[str, float]:
        """Transcribes a standard PCM WAV byte payload (as emitted by AudioPipeline)."""
        if not wav_bytes or len(wav_bytes) < 44:
            return "", 0.0
        try:
            with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
                sr = wf.getframerate()
                ch = wf.getnchannels()
                sw = wf.getsampwidth()
                raw = wf.readframes(wf.getnframes())
            if sw != 2:
                logger.debug("[LOCAL STT] Unsupported WAV sample width=%d", sw)
                return "", 0.0
            return self.transcribe_pcm16(raw, sample_rate=sr, channels=ch)
        except Exception as exc:
            logger.debug("[LOCAL STT] WAV decode error: %s", exc)
            return "", 0.0


_singleton_lock = threading.Lock()
_singleton_stt: Optional[LocalGameSTT] = None


def get_local_game_stt(num_threads: int = 4) -> LocalGameSTT:
    """Returns the process-wide lazy LocalGameSTT instance."""
    global _singleton_stt
    with _singleton_lock:
        if _singleton_stt is None:
            _singleton_stt = LocalGameSTT(num_threads=num_threads)
        return _singleton_stt


_dl_lock = threading.Lock()
_dl_state: Dict[str, Any] = {
    "downloading": False,
    "stage": "idle",        # "idle" | "downloading" | "extracting" | "installed" | "error"
    "percent": 0,
    "downloaded_mb": 0.0,
    "total_mb": 482.4,
    "error": "",
}


def _get_persistent_stt_root() -> Path:
    """Returns the persistent AppData models/stt directory so downloaded weights survive updates."""
    try:
        from core.paths import get_user_data_dir
        return Path(get_user_data_dir()) / "models" / "stt"
    except Exception:
        return Path(__file__).resolve().parent.parent / "models" / "stt"


def get_local_stt_download_status() -> Dict[str, Any]:
    """Returns live install + download progress status for the Local Game STT UI widget."""
    stt = get_local_game_stt()
    mdir = _resolve_stt_model_dir()
    installed = bool(mdir is not None and stt.is_available())
    with _dl_lock:
        st = dict(_dl_state)
    if installed and not st.get("downloading"):
        st["stage"] = "installed"
        st["percent"] = 100
        st["error"] = ""
    st.update({
        "installed": installed,
        "available": installed,
        "loaded": stt.is_loaded,
        "model_kind": stt.model_info.get("model_kind") or (DEFAULT_MODEL_SUBDIR if installed else ""),
        "model_dir": str(mdir) if mdir else "",
    })
    return st


def start_local_stt_download() -> Dict[str, Any]:
    """
    Starts an asynchronous background download of NVIDIA Parakeet TDT 0.6B v2 (int8)
    into the persistent user data directory (`<user_data_dir>/models/stt/`).
    """
    with _dl_lock:
        if _dl_state["downloading"]:
            return {"success": True, "already_running": True, **get_local_stt_download_status()}
        _dl_state.update({
            "downloading": True,
            "stage": "downloading",
            "percent": 0,
            "downloaded_mb": 0.0,
            "total_mb": 482.4,
            "error": "",
        })

    def _worker():
        stt_root = _get_persistent_stt_root()
        archive_path = stt_root / f"{DEFAULT_MODEL_SUBDIR}.tar.bz2.part"
        try:
            stt_root.mkdir(parents=True, exist_ok=True)
            req = urllib.request.Request(PARAKEET_DOWNLOAD_URL, headers={"User-Agent": "Soleneth"})
            with urllib.request.urlopen(req, timeout=60) as resp:
                total_bytes = int(resp.headers.get("Content-Length") or 0)
                if total_bytes > 0:
                    with _dl_lock:
                        _dl_state["total_mb"] = round(total_bytes / 1_000_000.0, 1)
                downloaded = 0
                chunk_size = 512 * 1024  # 512 KB
                with open(archive_path, "wb") as out_f:
                    while True:
                        chunk = resp.read(chunk_size)
                        if not chunk:
                            break
                        out_f.write(chunk)
                        downloaded += len(chunk)
                        pct = int(min(99, (downloaded * 100) / total_bytes)) if total_bytes > 0 else 0
                        with _dl_lock:
                            _dl_state["downloaded_mb"] = round(downloaded / 1_000_000.0, 1)
                            _dl_state["percent"] = pct

            with _dl_lock:
                _dl_state["stage"] = "extracting"
                _dl_state["percent"] = 99

            # Extract model files including external ONNX weights (skip test_wavs/docs to save disk space)
            with tarfile.open(archive_path, "r:bz2") as tf:
                for member in tf.getmembers():
                    if not member.isfile():
                        continue
                    norm_name = member.name.replace("\\", "/")
                    if "/test_wavs/" in norm_name or norm_name.startswith("test_wavs/"):
                        continue
                    if not norm_name.endswith((".onnx", ".weights", ".data", ".bin", ".txt")):
                        continue
                    # Safe path guard against traversal
                    target_path = (stt_root / norm_name).resolve()
                    if not str(target_path).startswith(str(stt_root.resolve())):
                        continue
                    target_path.parent.mkdir(parents=True, exist_ok=True)
                    src = tf.extractfile(member)
                    if src is not None:
                        with src, open(target_path, "wb") as dst:
                            shutil.copyfileobj(src, dst)

            try:
                archive_path.unlink(missing_ok=True)
            except Exception:
                pass

            if not _is_valid_stt_dir(stt_root / DEFAULT_MODEL_SUBDIR) and _resolve_stt_model_dir() is None:
                raise RuntimeError("Extracted STT model failed integrity check (missing external weights).")

            # Reset singleton load error so next Game Mode turn loads Parakeet immediately
            stt = get_local_game_stt()
            with stt._lock:
                stt._load_error = None

            logger.info("[LOCAL STT] Downloaded and installed %s into %s", DEFAULT_MODEL_SUBDIR, stt_root)
            with _dl_lock:
                _dl_state.update({
                    "downloading": False,
                    "stage": "installed",
                    "percent": 100,
                    "error": "",
                })
        except Exception as exc:
            logger.error("[LOCAL STT] Download failed: %s", exc)
            try:
                archive_path.unlink(missing_ok=True)
            except Exception:
                pass
            with _dl_lock:
                _dl_state.update({
                    "downloading": False,
                    "stage": "error",
                    "error": str(exc),
                })

    threading.Thread(target=_worker, daemon=True, name="DownloadLocalGameSTT").start()
    return {"success": True, "started": True, **get_local_stt_download_status()}
