import asyncio
import collections
import ctypes
import io
import logging
import os
import sys
import threading
import time
import wave
import weakref
from ctypes import POINTER, Structure, byref, c_ubyte, c_uint, c_ulong, c_ushort, c_void_p, cast
from ctypes.wintypes import DWORD, LPWSTR
from typing import Any, Callable, Dict, List, Optional
import numpy as np
import sounddevice as sd

import queue
from core.audio_output import InterruptibleAudioPlayer, apply_micro_fade_out
from core.wake_word import WakeWordDetector, AudioGateState, play_chime_async

logger = logging.getLogger("Soleneth.Audio")

_pa_lock = threading.RLock()
_active_pipelines: "weakref.WeakSet[AudioPipeline]" = weakref.WeakSet()
_last_win_audio_fingerprint: Optional[tuple] = None


class VoiceActivityDetector:
    def __init__(self, base_energy_threshold: float = 0.015, speaker_ducking_factor: float = 2.4):
        self.base_energy_threshold = base_energy_threshold
        self.speaker_ducking_factor = speaker_ducking_factor
        self.trailing_silence_ms = 1400

    def is_user_speaking(self, audio_frame: np.ndarray, is_assistant_speaking: bool) -> bool:
        """
        Calculates RMS energy of incoming microphone frame.
        Applies ducking factor when assistant is speaking to prevent speaker bleed
        from tripping barge-in false positives.
        """
        if audio_frame is None or len(audio_frame) == 0:
            return False

        arr = np.asarray(audio_frame, dtype=np.float32)
        if np.issubdtype(np.asarray(audio_frame).dtype, np.integer) or np.max(np.abs(arr)) > 1.0:
            arr = arr / 32768.0

        rms = np.sqrt(np.mean(np.square(arr)))

        # Determine dynamic energy cutoff
        active_threshold = self.base_energy_threshold
        if is_assistant_speaking:
            active_threshold *= self.speaker_ducking_factor

        return bool(rms > active_threshold)


class VADTurnDetector:
    def __init__(self, silence_timeout_ms: int = 1400):
        self.silence_timeout_ms = silence_timeout_ms
        self.is_speech_active = False
        self.silence_start_time = None

    def update_silence_threshold(self, silence_timeout_ms: int):
        """Allows dynamic adjustment from GUI settings without restarting audio thread."""
        self.silence_timeout_ms = max(500, min(silence_timeout_ms, 4000))

    def process_frame(self, is_voice_detected: bool) -> str:
        """
        State logic:
        - Returns 'SPEECH_CONTINUING' if currently speaking.
        - Returns 'SILENCE_WAITING' if inside the trailing silence grace window.
        - Returns 'TURN_COMPLETE' once trailing silence exceeds silence_timeout_ms.
        - Returns 'IDLE' when waiting for new speech.
        """
        now = time.monotonic() * 1000.0

        if is_voice_detected:
            self.is_speech_active = True
            self.silence_start_time = None
            return "SPEECH_CONTINUING"

        if self.is_speech_active:
            if self.silence_start_time is None:
                self.silence_start_time = now
                return "SILENCE_WAITING"

            elapsed_silence = now - self.silence_start_time
            if elapsed_silence >= self.silence_timeout_ms:
                self.is_speech_active = False
                self.silence_start_time = None
                return "TURN_COMPLETE"
            else:
                return "SILENCE_WAITING"

        return "IDLE"


class AudioPipeline:
    def __init__(
        self,
        input_device: int = 0,
        output_device: int = 0,
        mode: str = "always_on",
        software_gate: bool = False,
        on_speech_state: Optional[Callable[[str], None]] = None,
        vad_trailing_silence_ms: int = 800,
        on_vad_speech_detected: Optional[Callable[[], None]] = None,
        wake_phrase: str = "Hey Soleneth",
        sleep_phrase: str = "Soleneth stop listening",
        kill_phrase: str = "Soleneth stop",
        always_on_mode: str = "wake_word",
        wake_word_enabled: bool = False,
        idle_timeout_seconds: float = 8.0,
        config: Optional[Dict[str, Any]] = None,
        engine: Any = None,
        on_wake_callback: Optional[Callable[[], None]] = None,
        on_sleep_callback: Optional[Callable[[], None]] = None,
        loop: Optional[asyncio.AbstractEventLoop] = None,
    ):
        self.input_device = input_device
        self.output_device = output_device
        self.mode = mode  # "always_on" or "ptt"
        self.software_gate = software_gate  # if True, drops mic while Soleneth speaks
        self.on_speech_state = on_speech_state
        self.on_vad_speech_detected = on_vad_speech_detected
        self.ptt_active = False
        self.vad_trailing_silence_ms = vad_trailing_silence_ms
        self.vad_turn_detector = VADTurnDetector(silence_timeout_ms=vad_trailing_silence_ms)
        self.vad_detector = VoiceActivityDetector(base_energy_threshold=0.015, speaker_ducking_factor=2.4)
        self.vad_detector.trailing_silence_ms = vad_trailing_silence_ms
        self.vad = self.vad_detector
        self.kill_phrase = kill_phrase

        self.target_input_rate = 16000
        self.target_output_rate = 24000
        
        try:
            in_info = sd.query_devices(self.input_device)
            out_info = sd.query_devices(self.output_device)
            self.input_device_name = str(in_info.get("name", "")).strip()
            self.output_device_name = str(out_info.get("name", "")).strip()
            self.hw_in_rate = int(in_info.get('default_samplerate', 16000))
            self.hw_out_rate = int(out_info.get('default_samplerate', 24000))
        except Exception:
            self.input_device_name = "Default Input"
            self.output_device_name = "Default Output"
            self.hw_in_rate = 16000
            self.hw_out_rate = 24000
        
        self.input_queue = asyncio.Queue()
        self.utterance_queue = asyncio.Queue()  # Emits completed WAV byte utterances for STT
        self.vad_queue = queue.Queue()
        self.output_buffer = bytearray()
        self._fade_out_buffer: Optional[np.ndarray] = None
        self._current_output_rms: float = 0.0
        self._output_rms_history = collections.deque(maxlen=16)
        self._last_output_active_time: float = 0.0
        self._is_draining: bool = False
        self._prebuffer_bytes: int = 4800  # 100ms initial jitter pre-roll at 24kHz 16-bit mono PCM (48000 B/s)
        self.buffer_lock = threading.Lock()
        
        self.loop = loop
        self._running = False
        self._stop_lock = threading.Lock()
        self.in_stream = None
        self.out_stream = None
        self.is_speaking = False
        self.is_calibrating = False
        self.current_mic_level = 0.0  # Normalized 0.0 - 1.0 for UI visualizer
        self._last_utterance_was_ptt: bool = False
        self._output_stream_started_at: float = 0.0
        self._last_output_callback_time: float = 0.0
        self._last_output_status: str = ""
        self._output_status_error_count: int = 0
        self._last_recovery_attempt_time: float = 0.0
        _active_pipelines.add(self)

        # Wake Word Gating & State Machine
        self.engine = engine
        self.config: Dict[str, Any] = config if config is not None else {
            "wake_word_enabled": wake_word_enabled,
            "always_on_mode": always_on_mode if wake_word_enabled else "always_on",
            "wake_phrase": wake_phrase,
            "sleep_phrase": sleep_phrase,
            "idle_timeout_seconds": idle_timeout_seconds,
        }
        self.wake_word_enabled = bool(self.config.get("wake_word_enabled", wake_word_enabled))
        resolved_listening_mode = str(
            self.config.get("always_on_mode", always_on_mode if self.wake_word_enabled else "always_on")
        )
        if not self.wake_word_enabled:
            resolved_listening_mode = "always_on"
        self._user_on_wake = on_wake_callback
        self._user_on_sleep = on_sleep_callback
        self.wake_detector = WakeWordDetector(
            wake_phrase=str(self.config.get("wake_phrase", wake_phrase) or "Hey Soleneth"),
            sleep_phrase=str(self.config.get("sleep_phrase", sleep_phrase) or "Soleneth stop listening"),
            listening_mode=resolved_listening_mode,
            sample_rate=self.target_input_rate,
            pre_roll_duration_ms=600,
            idle_timeout_sec=float(self.config.get("idle_timeout_seconds", idle_timeout_seconds) or 8.0),
            on_wake_callback=self._handle_wake_transition,
            on_sleep_callback=self._handle_sleep_transition,
        )

        # Voice Activity Detection (VAD) state for utterance segmentation
        # Adaptive noise floor tracking prevents getting trapped by PC/room noise
        self._vad_lock = threading.RLock()
        self._speech_frames = []
        self._preroll_frames = []
        self._silence_count = 0
        self._is_in_speech = False
        self._noise_floor = 0.010            # Dynamically tracked ambient background RMS
        self._vad_onset_threshold = 0.018    # Relaxed RMS threshold to trigger speech onset cleanly
        self._vad_hangover_threshold = 0.012 # Lower RMS threshold to maintain speech (adaptive)
        self._silence_limit = 10             # ~500ms of sub-hangover silence before finalizing (10 blocks at ~50ms/block)
        self._preroll_limit = 28             # ~1400ms pre-speech audio retained to prevent cutting off early words in PTT
        self._postroll_padding = 5           # ~250ms post-speech audio retained
        self._max_speech_frames = 600        # ~30 seconds maximum utterance guard to prevent endless accumulation

        # Digital 85Hz high-pass filter state (attenuates AC rumble, fan hum, and desk vibrations)
        self._hp_alpha = 0.9677
        self._hp_prev_x = 0.0
        self._hp_prev_y = 0.0
        self._hp_block_size = 128
        self._hp_cached_alpha: Optional[float] = None
        self._hp_pows: Optional[np.ndarray] = None
        self._hp_inv_pows: Optional[np.ndarray] = None

        # Near-field speaker dominance tracking (ensures loud speaker is separated from room noise)
        self._utterance_peak_rms = 0.0
        self._was_ptt_utterance = False
        self._streamed_to_input_queue = False
        self._last_finalize_sent_marker = False

    def _queue_put(self, q, item):
        """Thread-safe and event-loop-state agnostic enqueue helper."""
        if q is None:
            return
        if self.loop and self.loop.is_running():
            try:
                self.loop.call_soon_threadsafe(q.put_nowait, item)
                return
            except Exception:
                pass
        try:
            q.put_nowait(item)
        except Exception:
            pass

    def _dispatch_off_audio_thread(self, fn: Callable[[], None]) -> None:
        """Runs UI/chime side effects off the real-time PortAudio callback thread."""
        try:
            t = threading.Thread(target=fn, daemon=True, name="AudioSideEffect")
            t.start()
        except Exception:
            pass

    def _apply_high_pass_filter(self, resampled: np.ndarray) -> np.ndarray:
        """
        O(N) numerically stable 1st-order high-pass IIR filter:
            y[k] = alpha * (y[k-1] + x[k] - x[k-1])
        Uses 128-sample block vectorization in float64 (alpha^128 ~= 0.015),
        avoiding both Python per-sample loops and O(N^2) np.convolve overhead.
        """
        n = len(resampled)
        if n == 0:
            return resampled

        alpha = float(self._hp_alpha)
        block_size = self._hp_block_size
        if self._hp_cached_alpha != alpha or self._hp_pows is None:
            exps = np.arange(1, block_size + 1, dtype=np.float64)
            pows = alpha ** exps
            self._hp_pows = pows
            self._hp_inv_pows = 1.0 / pows
            self._hp_cached_alpha = alpha

        x = np.asarray(resampled, dtype=np.float64)
        d = np.empty(n, dtype=np.float64)
        d[0] = alpha * (x[0] - self._hp_prev_x)
        if n > 1:
            d[1:] = alpha * (x[1:] - x[:-1])

        y = np.empty(n, dtype=np.float64)
        prev_y = float(self._hp_prev_y)
        pows_full = self._hp_pows
        inv_pows_full = self._hp_inv_pows

        for start in range(0, n, block_size):
            end = min(start + block_size, n)
            m = end - start
            pows = pows_full[:m]
            inv_pows = inv_pows_full[:m]
            block_y = pows * (prev_y + np.cumsum(d[start:end] * inv_pows))
            y[start:end] = block_y
            prev_y = float(block_y[-1])

        self._hp_prev_x = float(x[-1])
        self._hp_prev_y = prev_y
        return y.astype(resampled.dtype, copy=False)

    def _handle_wake_transition(self):
        """
        Invoked when WakeWordDetector transitions from IDLE_LISTENING to ACTIVE_CONVERSATION.
        - Plays subtle wake sound (ui/sounds/wake.wav) off the audio callback thread.
        - Sends WebSocket/HUD event: window.onAssistantWoke && window.onAssistantWoke().
        - Prepends wake_detector.get_pre_roll_bytes() into the first active VAD buffer.
        """
        pre_roll = self.wake_detector.get_pre_roll_bytes()
        if self.engine is not None and getattr(self.engine, "tts_manager", None) is not None:
            try:
                self.engine.tts_manager.preempt_ambient("wake_word")
            except Exception:
                pass
        if pre_roll:
            with self._vad_lock:
                self._preroll_frames.insert(0, pre_roll)
                if self._is_in_speech:
                    self._speech_frames.insert(0, pre_roll)
            try:
                self.vad_queue.put_nowait(pre_roll)
            except Exception:
                pass
            self._queue_put(self.input_queue, pre_roll)

        hud_window = getattr(self.engine, "hud_window", None) if self.engine else None

        def _side_effects():
            play_chime_async("wake")
            if hud_window is not None:
                try:
                    hud_window.evaluate_js("window.onAssistantWoke && window.onAssistantWoke()")
                except Exception:
                    pass

        self._dispatch_off_audio_thread(_side_effects)

        if self._user_on_wake:
            try:
                self._user_on_wake()
            except Exception:
                pass

    def _handle_sleep_transition(self):
        """
        Invoked when WakeWordDetector transitions from ACTIVE_CONVERSATION back to IDLE_LISTENING.
        - Plays subtle sleep sound (ui/sounds/sleep.wav) off the audio callback thread.
        - Sends WebSocket/HUD event: window.onAssistantSleep && window.onAssistantSleep().
        """
        hud_window = getattr(self.engine, "hud_window", None) if self.engine else None

        def _side_effects():
            play_chime_async("sleep")
            if hud_window is not None:
                try:
                    hud_window.evaluate_js("window.onAssistantSleep && window.onAssistantSleep()")
                except Exception:
                    pass

        self._dispatch_off_audio_thread(_side_effects)

        if self._user_on_sleep:
            try:
                self._user_on_sleep()
            except Exception:
                pass

    def _quick_check_kill_phrase(self, in_data: bytes) -> bool:
        """Fast check for kill phrase / barge-in during assistant playback."""
        return False

    def audio_callback(self, in_data, frame_count, time_info, status):
        """
        Audio input callback hook connecting WakeWordDetector ahead of VAD frame processor.
        """
        pa_continue = 0
        # 1. Kill phrase check (interrupt immediately if heard during assistant playback)
        if self.engine and getattr(self.engine, "is_speaking", False) and self._quick_check_kill_phrase(in_data):
            if hasattr(self.engine, "audio_player") and self.engine.audio_player:
                self.engine.audio_player.trigger_barge_in()
            return (None, pa_continue)

        # 2. Wake Word Gating (bypassed in PTT mode or while PTT key is active)
        is_ptt = (self.mode == "ptt" or self.ptt_active)
        if not is_ptt and self.config.get("wake_word_enabled", self.wake_word_enabled):
            should_route = self.wake_detector.process_frame(in_data)
            if not should_route:
                # Suppressed: Assistant is idling in standby mode
                return (None, pa_continue)

        # 3. Standard VAD & Streaming Pipeline
        self.vad_queue.put(in_data)
        return (None, pa_continue)

    def set_vad_trailing_silence(self, silence_ms: int):
        """Allows dynamic adjustment from GUI settings without restarting audio thread."""
        self.vad_trailing_silence_ms = silence_ms
        if hasattr(self, "vad_detector") and self.vad_detector:
            self.vad_detector.trailing_silence_ms = silence_ms
        if hasattr(self, "vad_turn_detector") and self.vad_turn_detector:
            self.vad_turn_detector.update_silence_threshold(silence_ms)
            logger.info(f"[AUDIO] VAD trailing silence threshold updated to {self.vad_turn_detector.silence_timeout_ms}ms")

    def set_ptt(self, active: bool):
        fire_speech_detected = False
        with self._vad_lock:
            was_active = self.ptt_active
            self.ptt_active = active
            logger.info(f"[AUDIO] PTT state transition: {was_active} -> {active} (mode={self.mode})")
            if active and not was_active:
                # PTT pressed: keep only ~200-250ms (4 frames) of rolling pre-roll so we catch
                # the start of the user's voice without baking 1.3s of nearby room chatter onto the clip.
                ptt_preroll = list(self._preroll_frames[-4:]) if self._preroll_frames else []
                self._was_ptt_utterance = True
                for pf in ptt_preroll:
                    self._queue_put(self.input_queue, pf)
                    self._streamed_to_input_queue = True
                if not self._is_in_speech:
                    self._is_in_speech = True
                    self._speech_frames = ptt_preroll
                else:
                    if ptt_preroll:
                        self._speech_frames = ptt_preroll + self._speech_frames
                self._preroll_frames.clear()
                self._utterance_peak_rms = 0.0
                self._silence_count = 0
                if hasattr(self, "vad_turn_detector") and self.vad_turn_detector:
                    self.vad_turn_detector.is_speech_active = True
                    self.vad_turn_detector.silence_start_time = None
                fire_speech_detected = True
            elif was_active and not active:
                # PTT released: finalize any speech immediately without duplicate END_OF_TURN markers
                logger.info(f"[AUDIO] PTT released -> finalizing speech ({len(self._speech_frames)} speech frames collected)")
                emitted = self._finalize_utterance()
                if not emitted and not self._last_finalize_sent_marker:
                    self._queue_put(self.input_queue, b"__END_OF_TURN__")

        if fire_speech_detected and self.on_speech_state:
            try:
                self.on_speech_state("speech_detected")
            except Exception:
                pass

    def set_mode(self, mode: str):
        self.mode = mode

    def set_software_gate(self, enabled: bool):
        self.software_gate = enabled

    def is_speaker_acoustically_active(self) -> bool:
        """
        Returns True if the assistant is currently outputting audio or within the 380ms
        hardware buffer + room acoustic reflection window after speaker playback.
        """
        if self.is_speaking:
            return True
        last_active = getattr(self, "_last_output_active_time", 0.0)
        return (time.monotonic() - last_active) < 0.38

    def get_recent_output_rms(self) -> float:
        """
        Returns peak speaker output RMS across the recent ~380ms window so microphone
        echo cancellation accounts for OS audio buffer and acoustic travel delay.
        """
        if not self.is_speaker_acoustically_active():
            return 0.0
        history = getattr(self, "_output_rms_history", None)
        if history and len(history) > 0:
            return float(max(history))
        return float(getattr(self, "_current_output_rms", 0.0))

    def _input_callback(self, indata, frames, time_info, status):
        if not self._running:
            return

        # Mute agent speech ingestion while user is actively recording voice calibration samples
        if getattr(self, "is_calibrating", False):
            return

        mono = np.mean(indata, axis=1) if indata.ndim > 1 else indata.flatten()
        
        if self.hw_in_rate == 48000 and self.target_input_rate == 16000:
            rem = len(mono) % 3
            if rem > 0:
                mono = mono[:-rem]
            resampled = mono.reshape(-1, 3).mean(axis=1)
        elif self.hw_in_rate != self.target_input_rate:
            target_length = int(round(len(mono) * self.target_input_rate / self.hw_in_rate))
            if target_length > 0:
                resampled = np.interp(
                    np.linspace(0.0, 1.0, target_length, endpoint=False),
                    np.linspace(0.0, 1.0, len(mono), endpoint=False),
                    mono
                )
            else:
                resampled = mono
        else:
            resampled = mono

        # Apply 85Hz digital high-pass filter (strips AC rumble, fan hum, and desk contact noise)
        # O(N) block-vectorized IIR formulation avoids O(N^2) np.convolve on real-time audio thread
        if len(resampled) > 0:
            resampled = self._apply_high_pass_filter(resampled)

        # Recalculate RMS from the filtered speech signal and update UI meter
        rms = float(np.sqrt(np.mean(resampled**2)))
        self.current_mic_level = min(1.0, rms * 8.0)

        speaker_active = self.is_speaker_acoustically_active()
        recent_out_rms = self.get_recent_output_rms()

        # Check software echo-cancellation gate ("Mute microphone while speaking")
        # Mutes normal speaker feedback while still permitting a clear near-field Kill Phrase ("Soleneth stop")
        if self.software_gate and speaker_active:
            near_field_kill_threshold = max(0.042, recent_out_rms * 1.65, self._noise_floor * 3.2)
            if not self._is_in_speech and rms < near_field_kill_threshold:
                return

        pcm16 = (np.clip(resampled, -1.0, 1.0) * 32767).astype(np.int16).tobytes()

        # Refresh active conversation timer while assistant is speaking or executing a turn/tool
        # so >8.0s wake-word idle timeout only starts once the turn finishes
        engine_busy = bool(
            self.engine
            and (
                getattr(self.engine, "is_tool_executing", False)
                or getattr(self.engine, "_in_active_turn", False)
                or getattr(self.engine, "is_speaking", False)
            )
        )
        if (speaker_active or engine_busy) and hasattr(self, "wake_detector") and self.wake_detector:
            self.wake_detector.record_active_turn()

        with self._vad_lock:
            # Check PTT condition & direct speech ingestion
            if self.mode == "ptt" or self.ptt_active:
                if not self.ptt_active:
                    self._preroll_frames.append(pcm16)
                    if len(self._preroll_frames) > self._preroll_limit:
                        self._preroll_frames.pop(0)
                    return
                # While PTT is held: directly capture incoming audio without premature VAD cutoffs
                self._was_ptt_utterance = True
                if not self._is_in_speech:
                    self._is_in_speech = True
                    ptt_preroll = list(self._preroll_frames[-4:]) if self._preroll_frames else []
                    for pf in ptt_preroll:
                        self._queue_put(self.input_queue, pf)
                        self._streamed_to_input_queue = True
                    self._speech_frames = ptt_preroll
                    self._preroll_frames.clear()
                    self._utterance_peak_rms = rms
                    if self.on_speech_state:
                        try:
                            self.on_speech_state("speech_detected")
                        except Exception:
                            pass
                self._speech_frames.append(pcm16)
                if not (self.software_gate and speaker_active):
                    self._queue_put(self.input_queue, pcm16)
                    self._streamed_to_input_queue = True
                if rms > self._utterance_peak_rms:
                    self._utterance_peak_rms = rms
                # Failsafe: max ~30 seconds continuous PTT hold guard
                if len(self._speech_frames) >= 600:
                    self._finalize_utterance()
                return

            # Hands-Free Listening Modes (wake_word vs always_on open mic)
            is_wake_enabled = bool(self.config.get("wake_word_enabled", self.wake_word_enabled))
            should_route_live = False
            if is_wake_enabled and not speaker_active and hasattr(self, "wake_detector") and self.wake_detector:
                should_route_live = self.wake_detector.process_frame(pcm16)
                if should_route_live and not (self.software_gate and speaker_active):
                    self._queue_put(self.input_queue, pcm16)
                    self._streamed_to_input_queue = True

            # Adaptive noise floor tracking (exponential moving average over non-speech when assistant is silent)
            if not self._is_in_speech and not speaker_active:
                self._noise_floor = 0.95 * self._noise_floor + 0.05 * min(0.05, rms)
                # Near-field speaker dominance: adapt thresholds above ambient room noise while capturing relaxed speech
                self._vad_onset_threshold = max(0.018, self._noise_floor * 1.9 + 0.006)
                self._vad_hangover_threshold = max(0.012, self._noise_floor * 1.25 + 0.003)

            # Dynamic Self-Echo Gating & Adaptive Energy Ducking when TTS playback is active
            effective_rms = rms
            onset_threshold = self._vad_onset_threshold
            hangover_threshold = self._vad_hangover_threshold
            if speaker_active:
                ducking_factor = getattr(self.vad_detector, "speaker_ducking_factor", 2.4)
                onset_threshold = max(
                    onset_threshold * ducking_factor,
                    self.vad_detector.base_energy_threshold * ducking_factor,
                    recent_out_rms * 1.15
                )
                hangover_threshold = max(
                    hangover_threshold * 1.5,
                    self.vad_detector.base_energy_threshold * 1.5,
                    recent_out_rms * 0.75
                )
                # Subtract rolling local speaker output energy to suppress acoustic bleed
                effective_rms = max(0.0, rms - 0.55 * recent_out_rms)
                if not self.vad_detector.is_user_speaking(resampled, is_assistant_speaking=True):
                    effective_rms = 0.0

            # Dual-threshold hysteresis VAD & Utterance Segmentation for Modular Pipeline
            # When in silence grace window, require onset threshold to resume speech (prevents ambient flutter from resetting timer)
            is_silence_waiting = (
                hasattr(self, "vad_turn_detector")
                and self.vad_turn_detector
                and self.vad_turn_detector.silence_start_time is not None
            )
            if is_silence_waiting:
                is_speech_energy = (effective_rms >= onset_threshold)
            elif self._is_in_speech:
                is_speech_energy = (effective_rms >= hangover_threshold)
            else:
                is_speech_energy = (effective_rms >= onset_threshold)

            vad_state = self.vad_turn_detector.process_frame(is_speech_energy)

            # Snappy barge-in / kill phrase: finalize faster (~400ms) when assistant is actively speaking
            if vad_state == "SILENCE_WAITING" and speaker_active:
                if self.vad_turn_detector.silence_start_time:
                    now_ms = time.monotonic() * 1000.0
                    if (now_ms - self.vad_turn_detector.silence_start_time) >= 400.0:
                        vad_state = "TURN_COMPLETE"
                        self.vad_turn_detector.is_speech_active = False
                        self.vad_turn_detector.silence_start_time = None

            if vad_state == "SPEECH_CONTINUING":
                if hasattr(self, "wake_detector") and self.wake_detector and self.wake_detector.state == AudioGateState.ACTIVE_CONVERSATION:
                    self.wake_detector.record_active_turn()
                if not self._is_in_speech:
                    self._is_in_speech = True
                    if is_wake_enabled and hasattr(self, "wake_detector") and self.wake_detector and self.wake_detector.state == AudioGateState.IDLE_LISTENING:
                        pre_roll = self.wake_detector.get_pre_roll_bytes()
                        self._speech_frames = [pre_roll] if pre_roll else list(self._preroll_frames)
                    else:
                        self._speech_frames = list(self._preroll_frames)
                    # In open mic mode: route pre-roll frames to input_queue on speech onset
                    if not is_wake_enabled and not (self.software_gate and speaker_active):
                        for pf in self._preroll_frames:
                            self._queue_put(self.input_queue, pf)
                            self._streamed_to_input_queue = True
                    self._utterance_peak_rms = rms
                    if should_route_live or self.is_speaking or not is_wake_enabled:
                        if self.on_vad_speech_detected:
                            try:
                                self.on_vad_speech_detected()
                            except Exception:
                                pass
                        if self.on_speech_state:
                            try:
                                self.on_speech_state("speech_detected")
                            except Exception:
                                pass
                self._speech_frames.append(pcm16)
                if not is_wake_enabled and not (self.software_gate and speaker_active):
                    self._queue_put(self.input_queue, pcm16)
                    self._streamed_to_input_queue = True
                self._silence_count = 0
                if rms > self._utterance_peak_rms:
                    self._utterance_peak_rms = rms

                # Failsafe: if continuous speech exceeds ~10s, finalize immediately to avoid hanging
                if len(self._speech_frames) >= self._max_speech_frames:
                    self._finalize_utterance()
            elif vad_state == "SILENCE_WAITING":
                self._speech_frames.append(pcm16)
                if not is_wake_enabled and not (self.software_gate and speaker_active):
                    self._queue_put(self.input_queue, pcm16)
                    self._streamed_to_input_queue = True
                self._silence_count += 1
            elif vad_state == "TURN_COMPLETE":
                self._speech_frames.append(pcm16)
                if not is_wake_enabled and not (self.software_gate and speaker_active):
                    self._queue_put(self.input_queue, pcm16)
                    self._streamed_to_input_queue = True
                self._silence_count += 1
                self._finalize_utterance()
            else:  # IDLE
                self._preroll_frames.append(pcm16)
                if len(self._preroll_frames) > self._preroll_limit:
                    self._preroll_frames.pop(0)

    def _finalize_utterance(self):
        with self._vad_lock:
            self._last_finalize_sent_marker = False
            is_ptt_turn = (self.mode == "ptt" or getattr(self, "_was_ptt_utterance", False))
            self._was_ptt_utterance = False
            self._last_utterance_was_ptt = is_ptt_turn

            is_wake_idle = (
                bool(self.config.get("wake_word_enabled", self.wake_word_enabled))
                and not is_ptt_turn
                and hasattr(self, "wake_detector")
                and self.wake_detector
                and self.wake_detector.state == AudioGateState.IDLE_LISTENING
            )
            was_streamed = bool(getattr(self, "_streamed_to_input_queue", False))
            self._streamed_to_input_queue = False

            if hasattr(self, "vad_turn_detector") and self.vad_turn_detector:
                self.vad_turn_detector.is_speech_active = False
                self.vad_turn_detector.silence_start_time = None
            if not self._speech_frames:
                self._is_in_speech = False
                self._silence_count = 0
                self._utterance_peak_rms = 0.0
                if was_streamed:
                    self._queue_put(self.input_queue, b"__END_OF_TURN__")
                    self._last_finalize_sent_marker = True
                if self.on_speech_state and not is_wake_idle:
                    try:
                        self.on_speech_state("speech_idle")
                    except Exception:
                        pass
                return

            # Speaker Dominance Check: require near-field speech loudness or clear SNR above ambient floor
            # Intentional PTT button presses bypass this check so quiet/normal speech is never discarded
            if not is_ptt_turn:
                snr = self._utterance_peak_rms / max(0.005, self._noise_floor)
                if self._utterance_peak_rms < 0.016 and snr < 1.6:
                    logger.info(
                        f"[VAD GATE] Discarded ambient noise utterance "
                        f"(Peak: {self._utterance_peak_rms:.4f}, Noise: {self._noise_floor:.4f}, SNR: {snr:.1f}x)"
                    )
                    self._speech_frames = []
                    self._is_in_speech = False
                    self._silence_count = 0
                    self._utterance_peak_rms = 0.0
                    if was_streamed:
                        self._queue_put(self.input_queue, b"__END_OF_TURN__")
                        self._last_finalize_sent_marker = True
                    if self.on_speech_state and not is_wake_idle:
                        try:
                            self.on_speech_state("speech_idle")
                        except Exception:
                            pass
                    return

            # Keep only up to _postroll_padding frames of silence at the end of utterance
            # to ensure soft trailing syllables ('t', 's', 'k') are retained without dead air
            trim_silence = max(0, self._silence_count - self._postroll_padding)
            if trim_silence > 0 and len(self._speech_frames) > trim_silence:
                frames_to_send = self._speech_frames[:-trim_silence]
            else:
                frames_to_send = self._speech_frames

            total_pcm = b"".join(frames_to_send)
            num_frames = len(frames_to_send)
            peak_rms = self._utterance_peak_rms
            self._speech_frames = []
            if is_ptt_turn:
                self._preroll_frames.clear()
            self._is_in_speech = False
            self._silence_count = 0
            self._utterance_peak_rms = 0.0

            # Minimum speech duration: ~350ms (11,200 bytes at 16kHz 16-bit mono) for voice activation VAD,
            # but for deliberate physical PTT button presses allow crisp single-word commands down to ~75ms (~2,400 bytes)
            min_bytes = 2400 if is_ptt_turn else 11200
            if len(total_pcm) < min_bytes:
                logger.info(f"[VAD GATE] Utterance too short ({len(total_pcm)} bytes < {min_bytes}), discarding.")
                self._queue_put(self.input_queue, b"__END_OF_TURN__" if was_streamed else b"__DISCARD_TURN__")
                self._last_finalize_sent_marker = True
                if self.on_speech_state and not is_wake_idle:
                    try:
                        self.on_speech_state("speech_idle")
                    except Exception:
                        pass
                return

            # Dead microphone safeguard for PTT
            if is_ptt_turn and peak_rms < 0.0008:
                logger.warning(f"[AUDIO] Discarded PTT utterance: no audio signal detected (peak RMS: {peak_rms:.5f})")
                self._queue_put(self.input_queue, b"__END_OF_TURN__" if was_streamed else b"__DISCARD_TURN__")
                self._last_finalize_sent_marker = True
                if self.on_speech_state and not is_wake_idle:
                    try:
                        self.on_speech_state("speech_idle")
                    except Exception:
                        pass
                return

            if self.on_speech_state and not is_wake_idle:
                try:
                    self.on_speech_state("speech_finalized")
                except Exception:
                    pass

            buf = io.BytesIO()
            with wave.open(buf, "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(self.target_input_rate)
                wf.writeframes(total_pcm)
            buf.seek(0)
            wav_bytes = buf.read()
            logger.info(
                f"[AUDIO] Emitted {len(wav_bytes)} bytes WAV to utterance queue "
                f"({num_frames} frames, ~{len(total_pcm)/32000:.2f}s, peak RMS: {peak_rms:.4f}, PTT: {is_ptt_turn})"
            )
            self._queue_put(self.utterance_queue, wav_bytes)
            if not is_wake_idle or was_streamed:
                self._queue_put(self.input_queue, b"__END_OF_TURN__")
                self._last_finalize_sent_marker = True
            return True

    def _output_callback(self, outdata, frames, time_info, status):
        self._last_output_callback_time = time.monotonic()
        if status:
            self._last_output_status = str(status)
            self._output_status_error_count += 1
        if not self._running:
            outdata.fill(0)
            return

        if self.hw_out_rate != self.target_output_rate:
            needed_model_samples = int(round(frames * self.target_output_rate / self.hw_out_rate))
        else:
            needed_model_samples = frames

        needed_bytes = needed_model_samples * 2
        needed_bytes -= (needed_bytes % 2)
        fade_samples_24k = None
        raw_chunk = None

        with self.buffer_lock:
            buf_len = len(self.output_buffer)
            # Drain if pre-buffer threshold was met or output was explicitly flushed
            if self._is_draining and buf_len > 0:
                take_bytes = min(buf_len, needed_bytes)
                if take_bytes % 2 != 0:
                    take_bytes -= 1
                if take_bytes > 0:
                    raw_chunk = bytes(self.output_buffer[:take_bytes])
                    del self.output_buffer[:take_bytes]
                if len(self.output_buffer) == 0:
                    self._is_draining = False
                    self.is_speaking = False
            elif self._fade_out_buffer is not None:
                fade_samples_24k = self._fade_out_buffer
                self._fade_out_buffer = None
                self.is_speaking = False
            else:
                self.is_speaking = False
                self._current_output_rms = 0.0

        if raw_chunk or fade_samples_24k is not None:
            if raw_chunk:
                samples_24k = np.frombuffer(raw_chunk, dtype=np.int16).astype(np.float32) / 32767.0
                self._current_output_rms = float(np.sqrt(np.mean(samples_24k**2)))
                if self._current_output_rms > 0.002:
                    self._last_output_active_time = time.monotonic()
                if hasattr(self, "_output_rms_history"):
                    self._output_rms_history.append(self._current_output_rms)

                # Duck Soleneth's own TTS playback to 25% (-12dB) while user is speaking ONLY when
                # "On when listening" is enabled (unchecked by default so headset/2-pipeline PTT never ducks TTS).
                _duck_cfg = self.config.get("audio_ducking") if isinstance(self.config, dict) else None
                _duck_on_listen = bool(_duck_cfg.get("duck_on_listening", False)) if isinstance(_duck_cfg, dict) else False
                if self._is_in_speech and not self.software_gate and _duck_on_listen:
                    samples_24k = samples_24k * 0.25
            else:
                samples_24k = fade_samples_24k
                self._current_output_rms = 0.0

            if self.hw_out_rate != self.target_output_rate:
                target_frames = int(round(len(samples_24k) * self.hw_out_rate / self.target_output_rate))
                if target_frames > 0:
                    resampled = np.interp(
                        np.linspace(0.0, 1.0, target_frames, endpoint=False),
                        np.linspace(0.0, 1.0, len(samples_24k), endpoint=False),
                        samples_24k
                    )
                else:
                    resampled = np.zeros(0, dtype=np.float32)
            else:
                resampled = samples_24k

            actual_len = min(len(resampled), frames)
            outdata[:actual_len, 0] = resampled[:actual_len]
            if actual_len < frames:
                if actual_len > 32:
                    outdata[actual_len - 32:actual_len, 0] *= np.linspace(1.0, 0.0, 32, dtype=np.float32)
                outdata[actual_len:, 0] = 0.0

            if outdata.shape[1] > 1:
                for ch in range(1, outdata.shape[1]):
                    outdata[:, ch] = outdata[:, 0]
        else:
            outdata.fill(0)

    def trigger_barge_in(self):
        """
        Flushes output playback buffer immediately with a 5-10ms soft fade-out curve
        to eliminate acoustic pop/click artifacts without resetting active microphone VAD capture.
        """
        with self.buffer_lock:
            self._is_draining = False
            if len(self.output_buffer) >= 2:
                fade_bytes = apply_micro_fade_out(
                    bytes(self.output_buffer[:960]),
                    sample_rate=self.target_output_rate,
                    fade_ms=8.0
                )
                if fade_bytes:
                    self._fade_out_buffer = np.frombuffer(fade_bytes, dtype=np.int16).astype(np.float32) / 32767.0
            self.output_buffer.clear()
            self.is_speaking = False
            self._current_output_rms = 0.0
        print("[INFO] [AUDIO_OUT] Barge-in triggered. Playback flushed.")

    def clear_output_buffer(self):
        with self.buffer_lock:
            self._is_draining = False
            if len(self.output_buffer) >= 2:
                fade_bytes = apply_micro_fade_out(
                    bytes(self.output_buffer[:960]),
                    sample_rate=self.target_output_rate,
                    fade_ms=8.0
                )
                if fade_bytes:
                    self._fade_out_buffer = np.frombuffer(fade_bytes, dtype=np.int16).astype(np.float32) / 32767.0
            self.output_buffer.clear()
            self.is_speaking = False
            self._current_output_rms = 0.0

    def reset_vad(self):
        """Resets VAD tracking state to clean listening."""
        with self._vad_lock:
            was_in_speech = self._is_in_speech
            self._speech_frames = []
            self._is_in_speech = False
            self._silence_count = 0
            self._utterance_peak_rms = 0.0
            self._streamed_to_input_queue = False
            if hasattr(self, "vad_turn_detector") and self.vad_turn_detector:
                self.vad_turn_detector.is_speech_active = False
                self.vad_turn_detector.silence_start_time = None
        if was_in_speech and self.on_speech_state:
            try:
                self.on_speech_state("speech_idle")
            except Exception:
                pass

    def kill_output(self):
        """Immediately halts speech playback and purges all buffered output."""
        self.clear_output_buffer()
        self.reset_vad()

    def ensure_output_stream_healthy(self):
        """
        Verifies that PortAudio output stream is active and its callback is advancing.
        If the audio driver reset, Bluetooth sink stalled, endpoint invalidated, or audiosrv restarted,
        reinitializes PortAudio and revives streams automatically.
        """
        if not getattr(self, "_running", False) or os.environ.get("SOLENETH_TESTING") == "1":
            return
        if self.out_stream is None:
            return

        if getattr(self, "_last_output_status", ""):
            status_msg = self._last_output_status
            self._last_output_status = ""
            logger.warning(f"[AUDIO] PortAudio output callback status flag observed: {status_msg}")

        is_active = False
        try:
            if getattr(self.out_stream, "active", False):
                is_active = True
        except Exception:
            is_active = False

        now_mono = time.monotonic()
        stall_secs = 0.0
        is_stalled = False
        started_at = getattr(self, "_output_stream_started_at", 0.0)
        if isinstance(started_at, (int, float)) and started_at > 0.0:
            last_cb = getattr(self, "_last_output_callback_time", 0.0)
            ref_ts = last_cb if isinstance(last_cb, (int, float)) and last_cb > 0.0 else started_at
            stall_secs = now_mono - ref_ts
            is_stalled = stall_secs > 1.5

        if not is_active or is_stalled:
            last_attempt = getattr(self, "_last_recovery_attempt_time", 0.0)
            if (now_mono - last_attempt) < 2.0:
                return
            self._last_recovery_attempt_time = now_mono
            logger.warning(
                f"[AUDIO] Hardware output stream unhealthy "
                f"(active={is_active}, callback_stall={stall_secs:.2f}s). "
                f"Reinitializing PortAudio & WASAPI streams..."
            )
            try:
                _reinitialize_portaudio()
                if self.out_stream is None or not getattr(self.out_stream, "active", False):
                    with _pa_lock:
                        self._close_streams_only()
                        self._open_and_start_streams_sync()
                logger.info(
                    f"[AUDIO] AudioPipeline output stream recovered "
                    f"(Output #{self.output_device}: {self.output_device_name})."
                )
            except Exception as e:
                logger.error(f"[AUDIO] Failed to auto-recover audio output stream: {e}")

    def write_output_chunk(self, data: bytes):
        if not data:
            return
        if getattr(self, "_running", False) and self.out_stream is not None:
            self.ensure_output_stream_healthy()
        with self.buffer_lock:
            self._fade_out_buffer = None
            self.is_speaking = True
            self.output_buffer.extend(data)
            if not self._is_draining and len(self.output_buffer) >= self._prebuffer_bytes:
                self._is_draining = True

    def flush_output(self):
        """Signals that all chunks for the current speech turn have been written so remaining audio drains immediately."""
        with self.buffer_lock:
            if len(self.output_buffer) > 0:
                self._is_draining = True
                self.is_speaking = True

    def is_output_empty(self) -> bool:
        with self.buffer_lock:
            return len(self.output_buffer) == 0

    def _close_streams_only(self):
        in_s = self.in_stream
        self.in_stream = None
        if in_s is not None:
            try:
                in_s.abort(ignore_errors=True)
                in_s.close(ignore_errors=True)
            except Exception:
                pass

        out_s = self.out_stream
        self.out_stream = None
        if out_s is not None:
            try:
                out_s.abort(ignore_errors=True)
                out_s.close(ignore_errors=True)
            except Exception:
                pass

    def _open_and_start_streams_sync(self, input_device: Optional[int] = None, output_device: Optional[int] = None):
        co_initialized = False
        ole32 = None
        if sys.platform == "win32":
            try:
                ole32 = ctypes.windll.ole32
                ole32.CoInitializeEx.argtypes = [c_void_p, DWORD]
                ole32.CoInitializeEx.restype = ctypes.c_long
                hr = ole32.CoInitializeEx(None, 0)  # COINIT_MULTITHREADED
                co_initialized = hr in (0, 1)  # S_OK or S_FALSE; tolerate RPC_E_CHANGED_MODE (-2147417850)
            except Exception:
                co_initialized = False

        try:
            if input_device is not None:
                self.input_device = input_device
            if output_device is not None:
                self.output_device = output_device

            in_info = sd.query_devices(self.input_device)
            out_info = sd.query_devices(self.output_device)
            self.input_device_name = str(in_info.get("name", "")).strip()
            self.output_device_name = str(out_info.get("name", "")).strip()
            self.hw_in_rate = int(in_info["default_samplerate"])
            self.hw_out_rate = int(out_info["default_samplerate"])

            in_channels = 1
            try:
                sd.check_input_settings(device=self.input_device, channels=1, samplerate=self.hw_in_rate)
            except Exception:
                in_channels = min(max(1, int(in_info.get("max_input_channels", 1))), 2)

            out_channels = min(max(1, int(out_info.get("max_output_channels", 2))), 2)

            in_blocksize = 2400 if self.hw_in_rate == 48000 else 2048
            frame_duration = in_blocksize / self.hw_in_rate if self.hw_in_rate > 0 else 0.05
            self._preroll_limit = max(14, int(round(1.4 / frame_duration)))
            self.in_stream = sd.InputStream(
                device=self.input_device,
                samplerate=self.hw_in_rate,
                channels=in_channels,
                dtype="float32",
                blocksize=in_blocksize,
                callback=self._input_callback,
            )
            self.out_stream = sd.OutputStream(
                device=self.output_device,
                samplerate=self.hw_out_rate,
                channels=out_channels,
                dtype="float32",
                blocksize=2048,
                callback=self._output_callback,
            )

            for attempt in range(3):
                try:
                    self.in_stream.start()
                    break
                except Exception as e:
                    if attempt == 2:
                        raise
                    logger.warning(f"[AUDIO] Retrying input stream start (attempt {attempt+1}): {e}")
                    time.sleep(0.05)

            self._last_output_callback_time = 0.0
            self._last_output_status = ""
            for attempt in range(3):
                try:
                    self.out_stream.start()
                    self._output_stream_started_at = time.monotonic()
                    break
                except Exception as e:
                    if attempt == 2:
                        raise
                    logger.warning(f"[AUDIO] Retrying output stream start (attempt {attempt+1}): {e}")
                    time.sleep(0.05)
        finally:
            if co_initialized and ole32 is not None:
                try:
                    ole32.CoUninitialize()
                except Exception:
                    pass

    def switch_devices(self, input_device: int, output_device: int) -> bool:
        """Hot-swaps active input/output devices on a running AudioPipeline without stopping the session."""
        with _pa_lock:
            with self._stop_lock:
                if not self._running:
                    self.input_device = input_device
                    self.output_device = output_device
                    return True
                try:
                    self._close_streams_only()
                    self._open_and_start_streams_sync(input_device=input_device, output_device=output_device)
                    logger.info(
                        f"[AUDIO] Switched active streams to Input #{self.input_device} ({self.input_device_name}), "
                        f"Output #{self.output_device} ({self.output_device_name})"
                    )
                    return True
                except Exception as e:
                    logger.error(f"[AUDIO] Failed to hot-swap audio devices ({input_device}, {output_device}): {e}")
                    return False

    async def start(self):
        self.loop = asyncio.get_running_loop()
        self._running = True
        with _pa_lock:
            self._open_and_start_streams_sync()

    def stop(self):
        with _pa_lock:
            with self._stop_lock:
                if not self._running and self.in_stream is None and self.out_stream is None:
                    return
                self._running = False
                self.clear_output_buffer()
                self._close_streams_only()


# =============================================================================
# Windows Core Audio (IMMDeviceEnumerator) + PortAudio Synchronization
# =============================================================================

class _GUID(Structure):
    _fields_ = [
        ("Data1", c_ulong),
        ("Data2", c_ushort),
        ("Data3", c_ushort),
        ("Data4", c_ubyte * 8),
    ]


class _PROPERTYKEY(Structure):
    _fields_ = [
        ("fmtid", _GUID),
        ("pid", DWORD),
    ]


class _PROPVARIANT(Structure):
    _fields_ = [
        ("vt", c_ushort),
        ("wReserved1", c_ushort),
        ("wReserved2", c_ushort),
        ("wReserved3", c_ushort),
        ("pwszVal", LPWSTR),
        ("padding", c_ubyte * 8),
    ]


def _parse_guid(guid_str: str) -> _GUID:
    clean = guid_str.strip("{}").replace("-", "")
    return _GUID(
        int(clean[0:8], 16),
        int(clean[8:12], 16),
        int(clean[12:16], 16),
        (c_ubyte * 8)(*(int(clean[i : i + 2], 16) for i in range(16, 32, 2))),
    )


_CLSID_MMDeviceEnumerator = _parse_guid("BCDE0395-E52F-467C-8E3D-C4579291692E")
_IID_IMMDeviceEnumerator = _parse_guid("A95664D2-9614-4F35-A746-DE8DB63617E6")
_PKEY_Device_FriendlyName = _PROPERTYKEY(_parse_guid("A45C254E-DF1C-4EFD-8020-67D146A850E0"), 14)


def _com_call(interface_ptr: c_void_p, index: int, restype: Any, argtypes: list, *args) -> Any:
    vtable = cast(interface_ptr, POINTER(POINTER(c_void_p))).contents
    func = ctypes.WINFUNCTYPE(restype, c_void_p, *argtypes)(vtable[index])
    return func(interface_ptr, *args)


def _com_release(interface_ptr: Optional[c_void_p]) -> None:
    if interface_ptr:
        _com_call(interface_ptr, 2, c_ulong, [])


def _read_mmdevice_props(ole32, p_device: c_void_p) -> Dict[str, str]:
    dev_id = ""
    name = "Unknown"
    p_id = LPWSTR()
    if _com_call(p_device, 5, ctypes.HRESULT, [POINTER(LPWSTR)], byref(p_id)) == 0:
        try:
            dev_id = p_id.value or ""
        finally:
            ole32.CoTaskMemFree(p_id)

    p_props = c_void_p()
    if _com_call(p_device, 4, ctypes.HRESULT, [DWORD, POINTER(c_void_p)], 0, byref(p_props)) == 0:
        try:
            pv = _PROPVARIANT()
            if (
                _com_call(
                    p_props,
                    5,
                    ctypes.HRESULT,
                    [POINTER(_PROPERTYKEY), POINTER(_PROPVARIANT)],
                    byref(_PKEY_Device_FriendlyName),
                    byref(pv),
                )
                == 0
            ):
                try:
                    if pv.vt == 31 and pv.pwszVal:
                        name = pv.pwszVal.strip()
                finally:
                    ole32.PropVariantClear(byref(pv))
        finally:
            _com_release(p_props)
    return {"name": name, "device_id": dev_id}


def _query_windows_system_sound_devices() -> Optional[Dict[str, Any]]:
    """
    Queries Windows Core Audio (IMMDeviceEnumerator) for active Render (Output)
    and Capture (Input) endpoints matching Windows Settings -> System -> Sound.
    Executes in ~7ms without disturbing active PortAudio streams.
    """
    if sys.platform != "win32":
        return None

    try:
        # Use windll (not oledll) so RPC_E_CHANGED_MODE (-2147417850) on Win11 STA UI threads
        # does not raise OSError before IMMDeviceEnumerator can be queried on the active apartment.
        ole32 = ctypes.windll.ole32
        ole32.CoInitializeEx.argtypes = [c_void_p, DWORD]
        ole32.CoInitializeEx.restype = ctypes.c_long
        ole32.CoCreateInstance.argtypes = [
            POINTER(_GUID),
            c_void_p,
            DWORD,
            POINTER(_GUID),
            POINTER(c_void_p),
        ]
        ole32.CoCreateInstance.restype = ctypes.c_long

        hr = ole32.CoInitializeEx(None, 0)  # COINIT_MULTITHREADED
        # S_OK (0) or S_FALSE (1): must balance with CoUninitialize().
        # RPC_E_CHANGED_MODE (-2147417850 / 0x80010106): thread already STA, proceed without CoUninitialize().
        if hr not in (0, 1, -2147417850):
            return None
        co_initialized = hr in (0, 1)

        def _enum_flow(p_enum: c_void_p, data_flow: int) -> List[Dict[str, Any]]:
            # data_flow: 0 = eRender (Output), 1 = eCapture (Input)
            default_id = None
            p_default = c_void_p()
            if (
                _com_call(
                    p_enum,
                    4,
                    ctypes.HRESULT,
                    [ctypes.c_int, ctypes.c_int, POINTER(c_void_p)],
                    data_flow,
                    0,  # eConsole
                    byref(p_default),
                )
                == 0
            ):
                try:
                    default_id = _read_mmdevice_props(ole32, p_default).get("device_id")
                finally:
                    _com_release(p_default)

            items: List[Dict[str, Any]] = []
            p_collection = c_void_p()
            if (
                _com_call(
                    p_enum,
                    3,
                    ctypes.HRESULT,
                    [ctypes.c_int, DWORD, POINTER(c_void_p)],
                    data_flow,
                    0x00000001,  # DEVICE_STATE_ACTIVE
                    byref(p_collection),
                )
                == 0
            ):
                try:
                    count = c_uint()
                    if _com_call(p_collection, 3, ctypes.HRESULT, [POINTER(c_uint)], byref(count)) == 0:
                        for i in range(count.value):
                            p_dev = c_void_p()
                            if (
                                _com_call(
                                    p_collection,
                                    4,
                                    ctypes.HRESULT,
                                    [c_uint, POINTER(c_void_p)],
                                    i,
                                    byref(p_dev),
                                )
                                == 0
                            ):
                                try:
                                    info = _read_mmdevice_props(ole32, p_dev)
                                    info["is_default"] = (info["device_id"] == default_id)
                                    items.append(info)
                                finally:
                                    _com_release(p_dev)
                finally:
                    _com_release(p_collection)
            return items

        try:
            p_enumerator = c_void_p()
            if (
                ole32.CoCreateInstance(
                    byref(_CLSID_MMDeviceEnumerator),
                    None,
                    0x1,
                    byref(_IID_IMMDeviceEnumerator),
                    byref(p_enumerator),
                )
                != 0
            ):
                return None
            try:
                win_outputs = _enum_flow(p_enumerator, 0)  # Render
                win_inputs = _enum_flow(p_enumerator, 1)   # Capture
            finally:
                _com_release(p_enumerator)
        finally:
            if co_initialized:
                ole32.CoUninitialize()

        fp = (
            tuple(sorted((d["device_id"], d["name"], d["is_default"]) for d in win_inputs)),
            tuple(sorted((d["device_id"], d["name"], d["is_default"]) for d in win_outputs)),
        )
        return {"inputs": win_inputs, "outputs": win_outputs, "fingerprint": fp}
    except Exception as e:
        logger.debug(f"IMMDeviceEnumerator query failed: {e}")
        return None


def get_windows_audio_fingerprint() -> Optional[tuple]:
    """Returns a fast tuple fingerprint of active Windows System\\Sound devices and defaults."""
    res = _query_windows_system_sound_devices()
    return res["fingerprint"] if res else None


def _reinitialize_portaudio():
    """
    Safely re-initializes PortAudio (sounddevice) so newly plugged/unplugged audio hardware
    is discovered. Suspends and resumes any active AudioPipeline streams seamlessly.
    """
    with _pa_lock:
        running_pipelines = [p for p in list(_active_pipelines) if getattr(p, "_running", False)]
        for p in running_pipelines:
            try:
                p._close_streams_only()
            except Exception:
                pass

        try:
            sd._terminate()
        except Exception:
            pass
        try:
            sd._initialize()
        except Exception as e:
            logger.error(f"Failed to re-initialize PortAudio: {e}")

        if running_pipelines:
            devs = sd.query_devices()
            hostapis = sd.query_hostapis()
            wasapi_idx = next(
                (i for i, a in enumerate(hostapis) if "wasapi" in a.get("name", "").lower()),
                None,
            )
            for p in running_pipelines:
                try:
                    with p._stop_lock:
                        if not getattr(p, "_running", False):
                            continue
                        # Resolve updated index for the pipeline's input/output device name
                        new_in = _find_pa_index_by_name(p.input_device_name, True, devs, hostapis, wasapi_idx)
                        new_out = _find_pa_index_by_name(p.output_device_name, False, devs, hostapis, wasapi_idx)
                        if new_in is None:
                            new_in = hostapis[wasapi_idx]["default_input_device"] if wasapi_idx is not None else sd.default.device[0]
                        if new_out is None:
                            new_out = hostapis[wasapi_idx]["default_output_device"] if wasapi_idx is not None else sd.default.device[1]
                        p._open_and_start_streams_sync(input_device=new_in, output_device=new_out)
                except Exception as e:
                    logger.error(f"Failed to resume AudioPipeline after PortAudio reinit: {e}")


def _find_pa_index_by_name(
    target_name: str,
    is_input: bool,
    devices: Any,
    hostapis: Any,
    wasapi_api_idx: Optional[int],
) -> Optional[int]:
    """Matches a Windows System\\Sound friendly name to the best PortAudio device index (preferring WASAPI)."""
    if not target_name:
        return None
    target_lower = target_name.strip().lower()
    ch_key = "max_input_channels" if is_input else "max_output_channels"

    # Priority 1: Windows WASAPI exact match, then prefix/substring match
    if wasapi_api_idx is not None:
        for idx, dev in enumerate(devices):
            if dev["hostapi"] == wasapi_api_idx and dev[ch_key] > 0:
                if dev["name"].strip().lower() == target_lower:
                    return idx
        for idx, dev in enumerate(devices):
            if dev["hostapi"] == wasapi_api_idx and dev[ch_key] > 0:
                dn = dev["name"].strip().lower()
                if target_lower.startswith(dn) or dn.startswith(target_lower):
                    return idx

    # Priority 2: Windows DirectSound
    for idx, dev in enumerate(devices):
        api_name = hostapis[dev["hostapi"]]["name"].lower()
        if "directsound" in api_name and dev[ch_key] > 0:
            dn = dev["name"].strip().lower()
            if dn == target_lower or target_lower.startswith(dn) or dn.startswith(target_lower):
                return idx

    # Priority 3: MME (handles 31-character truncation)
    for idx, dev in enumerate(devices):
        api_name = hostapis[dev["hostapi"]]["name"].lower()
        if "wdm-ks" not in api_name and dev[ch_key] > 0:
            dn = dev["name"].strip().lower()
            if dn and (dn == target_lower or target_lower.startswith(dn)):
                return idx

    return None


def get_available_audio_devices(force_refresh: bool = False) -> dict:
    """
    Enumerates truly available, active audio input and output devices matching Windows System\\Sound.
    Automatically detects newly plugged-in or unplugged earbuds/headsets/speakers via Windows
    IMMDeviceEnumerator and refreshes PortAudio when endpoints or system defaults change.
    """
    global _last_win_audio_fingerprint
    try:
        with _pa_lock:
            win_data = _query_windows_system_sound_devices()
            has_running_pipeline = any(getattr(p, "_running", False) for p in list(_active_pipelines))
            if win_data is not None:
                fingerprint_changed = (
                    _last_win_audio_fingerprint is None
                    or win_data["fingerprint"] != _last_win_audio_fingerprint
                )
                if fingerprint_changed or (force_refresh and not has_running_pipeline):
                    _reinitialize_portaudio()
                _last_win_audio_fingerprint = win_data["fingerprint"]
            elif force_refresh and not has_running_pipeline:
                _reinitialize_portaudio()

            devices = sd.query_devices()
            hostapis = sd.query_hostapis()

            wasapi_api_idx = None
            for idx, api in enumerate(hostapis):
                if "wasapi" in api.get("name", "").lower():
                    wasapi_api_idx = idx
                    break

            # If Windows IMMDeviceEnumerator succeeded, build device list matching System\Sound 1-to-1
            if win_data is not None and (win_data["inputs"] or win_data["outputs"]):
                ins = []
                outs = []

                for w_in in win_data["inputs"]:
                    pa_idx = _find_pa_index_by_name(w_in["name"], True, devices, hostapis, wasapi_api_idx)
                    if pa_idx is None:
                        continue
                    dev = devices[pa_idx]
                    api_name = hostapis[dev["hostapi"]]["name"]
                    sr = int(dev["default_samplerate"])
                    rate_str = f"{sr // 1000}kHz" if sr % 1000 == 0 else f"{sr / 1000:.1f}kHz"
                    is_def = bool(w_in["is_default"])
                    dev_name = w_in["name"]
                    display = f"{dev_name} [Default]" if is_def else dev_name
                    ins.append({
                        "index": pa_idx,
                        "name": dev_name,
                        "device_id": w_in.get("device_id", ""),
                        "display_name": display,
                        "label": f"{display} ({rate_str})",
                        "is_default": is_def,
                        "channels": dev["max_input_channels"],
                        "samplerate": sr,
                        "api": api_name,
                    })

                for w_out in win_data["outputs"]:
                    pa_idx = _find_pa_index_by_name(w_out["name"], False, devices, hostapis, wasapi_api_idx)
                    if pa_idx is None:
                        continue
                    dev = devices[pa_idx]
                    api_name = hostapis[dev["hostapi"]]["name"]
                    sr = int(dev["default_samplerate"])
                    rate_str = f"{sr // 1000}kHz" if sr % 1000 == 0 else f"{sr / 1000:.1f}kHz"
                    is_def = bool(w_out["is_default"])
                    dev_name = w_out["name"]
                    display = f"{dev_name} [Default]" if is_def else dev_name
                    outs.append({
                        "index": pa_idx,
                        "name": dev_name,
                        "device_id": w_out.get("device_id", ""),
                        "display_name": display,
                        "label": f"{display} ({rate_str})",
                        "is_default": is_def,
                        "channels": dev["max_output_channels"],
                        "samplerate": sr,
                        "api": api_name,
                    })

                ins.sort(key=lambda x: (not x["is_default"], x["name"].lower()))
                outs.sort(key=lambda x: (not x["is_default"], x["name"].lower()))
                if ins or outs:
                    return {"inputs": ins, "outputs": outs}

            # Fallback enumeration via PortAudio directly
            def _collect(preferred_hostapi=None):
                ins = []
                outs = []

                if preferred_hostapi is not None:
                    def_in = hostapis[preferred_hostapi].get("default_input_device", -1)
                    def_out = hostapis[preferred_hostapi].get("default_output_device", -1)
                else:
                    sd_def = sd.default.device
                    def_in = sd_def[0] if isinstance(sd_def, (list, tuple)) else -1
                    def_out = sd_def[1] if isinstance(sd_def, (list, tuple)) else -1

                for idx, dev in enumerate(devices):
                    api_name = hostapis[dev["hostapi"]]["name"]
                    dev_name = dev["name"].strip()

                    if "wdm-ks" in api_name.lower():
                        continue
                    if preferred_hostapi is not None and dev["hostapi"] != preferred_hostapi:
                        continue
                    if any(p in dev_name for p in ["Sound Mapper", "Primary Sound Driver", "Primary Sound Capture"]):
                        continue
                    if dev_name in ["Input ()", "Headphones ()"]:
                        continue

                    sr = int(dev["default_samplerate"])
                    rate_str = f"{sr // 1000}kHz" if sr % 1000 == 0 else f"{sr / 1000:.1f}kHz"

                    if dev["max_input_channels"] > 0:
                        is_def = (idx == def_in)
                        display = f"{dev_name} [Default]" if is_def else dev_name
                        ins.append({
                            "index": idx,
                            "name": dev_name,
                            "display_name": display,
                            "label": f"{display} ({rate_str})",
                            "is_default": is_def,
                            "channels": dev["max_input_channels"],
                            "samplerate": sr,
                            "api": api_name,
                        })

                    if dev["max_output_channels"] > 0:
                        is_def = (idx == def_out)
                        display = f"{dev_name} [Default]" if is_def else dev_name
                        outs.append({
                            "index": idx,
                            "name": dev_name,
                            "display_name": display,
                            "label": f"{display} ({rate_str})",
                            "is_default": is_def,
                            "channels": dev["max_output_channels"],
                            "samplerate": sr,
                            "api": api_name,
                        })

                ins.sort(key=lambda x: (not x["is_default"], x["name"].lower()))
                outs.sort(key=lambda x: (not x["is_default"], x["name"].lower()))
                return ins, outs

            inputs, outputs = _collect(preferred_hostapi=wasapi_api_idx)
            if not inputs or not outputs:
                fb_ins, fb_outs = _collect(preferred_hostapi=None)
                if not inputs:
                    inputs = fb_ins
                if not outputs:
                    outputs = fb_outs

            return {"inputs": inputs, "outputs": outputs}
    except Exception as e:
        logger.error(f"Error enumerating audio devices: {e}")
        return {"inputs": [], "outputs": [], "error": str(e)}


FOLLOW_WINDOWS_DEFAULT_NAME = "Follow Windows Default"
FOLLOW_WINDOWS_DEFAULT_VALUE = "__windows_default__"


def _clean_device_label_to_name(label: str) -> str:
    """Extracts the base device friendly name from a UI label like 'Speakers (Realtek(R) Audio) [Default] (48kHz)'."""
    if not label:
        return ""
    s = label.strip()
    # Strip trailing sample rate like ' (48kHz)' or ' (44.1kHz)'
    if s.endswith("kHz)") and " (" in s:
        s = s[: s.rfind(" (")].strip()
    # Strip ' [Default]'
    s = s.replace("[Default]", "").strip()
    return s


def is_follow_windows_default(label_or_name: Optional[str]) -> bool:
    """Returns True if the configured device name/value represents Follow Windows Default."""
    if not label_or_name:
        return True
    raw = str(label_or_name).strip().lower()
    if raw in ("default", "system default", "follow windows default", FOLLOW_WINDOWS_DEFAULT_VALUE):
        return True
    if raw.startswith("follow windows default"):
        return True
    cleaned = _clean_device_label_to_name(str(label_or_name)).lower()
    return cleaned in ("", "default", "system default", "follow windows default", FOLLOW_WINDOWS_DEFAULT_VALUE)


def resolve_valid_audio_devices(
    configured_in: int,
    configured_out: int,
    configured_in_name: str = "",
    configured_out_name: str = "",
) -> tuple[int, int]:
    """
    Validates configured audio device indices/names against live System\\Sound endpoints.
    Preserves the user's named device whenever it is still connected (even if another app
    such as SteamVR changed Windows' default), and falls back to the active Windows
    default only when Follow Windows Default is selected or the configured device was unplugged.
    """
    avail = get_available_audio_devices()
    inputs = avail.get("inputs", [])
    outputs = avail.get("outputs", [])

    def _resolve_one(configured_idx: int, configured_label: str, candidates: list, kind: str) -> int:
        if not candidates:
            return configured_idx

        default_dev = next((d for d in candidates if d.get("is_default")), candidates[0])
        if is_follow_windows_default(configured_label):
            return default_dev["index"]

        clean_target = _clean_device_label_to_name(configured_label).lower()
        if clean_target:
            for d in candidates:
                if d["name"].strip().lower() == clean_target:
                    return d["index"]
            for d in candidates:
                dn = d["name"].strip().lower()
                if clean_target in dn or dn in clean_target:
                    return d["index"]
            logger.warning(
                f"Configured {kind} device #{configured_idx} ('{configured_label}') is unavailable. "
                f"Defaulting to #{default_dev['index']} ({default_dev['name']})."
            )
            return default_dev["index"]

        return default_dev["index"]

    valid_in = _resolve_one(configured_in, configured_in_name, inputs, "input")
    valid_out = _resolve_one(configured_out, configured_out_name, outputs, "output")
    return valid_in, valid_out


class StreamingWSOLAScaler:
    """
    Real-time pitch-preserving WSOLA time-scaler for 16-bit mono PCM audio chunks.
    Enables deterministic cadence scaling (e.g. Brisk 1.18x, Measured 0.88x) without
    altering vocal pitch or regional accent characteristics.
    """

    def __init__(self, speed: float = 1.0, sample_rate: int = 24000):
        self.speed = max(0.5, min(2.0, float(speed)))
        self.sr = int(sample_rate)
        self.win = int(self.sr * 0.040)
        if self.win % 2:
            self.win += 1
        self.hs = self.win // 2
        self.ha = max(1, int(round(self.hs * self.speed)))
        self.max_seek = int(self.sr * 0.010)
        self.hann = np.hanning(self.win).astype(np.float32)
        self.in_buf = np.zeros(0, dtype=np.float32)
        self.ola_tail = np.zeros(self.hs, dtype=np.float32)
        self.norm_tail = np.zeros(self.hs, dtype=np.float32)
        self.first_frame = True
        self._pending_first = None
        self._next_target = 0
        self._byte_rem = b""

    def process(self, pcm_bytes: bytes) -> bytes:
        if not pcm_bytes or abs(self.speed - 1.0) < 0.01:
            return pcm_bytes
        if self._byte_rem:
            pcm_bytes = self._byte_rem + pcm_bytes
            self._byte_rem = b""
        if len(pcm_bytes) % 2 != 0:
            self._byte_rem = pcm_bytes[-1:]
            pcm_bytes = pcm_bytes[:-1]
        if not pcm_bytes:
            return b""
        samples = np.frombuffer(pcm_bytes, dtype=np.int16).astype(np.float32)
        self.in_buf = np.concatenate((self.in_buf, samples))
        out_chunks = []

        if self.first_frame:
            if len(self.in_buf) < self.win:
                return b""
            seg = self.in_buf[:self.win] * self.hann
            self.ola_tail = seg[self.hs:].copy()
            self.norm_tail = self.hann[self.hs:].copy()
            self._pending_first = (seg[:self.hs], self.hann[:self.hs])
            self._next_target = self.ha
            drop = max(0, self._next_target - self.max_seek)
            if drop > 0:
                self.in_buf = self.in_buf[drop:]
                self._next_target -= drop
            self.first_frame = False

        while True:
            lo = max(0, self._next_target - self.max_seek)
            hi = self._next_target + self.max_seek
            if len(self.in_buf) < hi + self.win:
                break
            ref = self.ola_tail
            cands = np.lib.stride_tricks.sliding_window_view(
                self.in_buf[lo:hi + self.hs], self.hs
            )
            if len(cands) > 0:
                norms = np.linalg.norm(cands, axis=1) + 1e-6
                scores = (cands @ ref) / norms
                best = lo + int(np.argmax(scores))
            else:
                best = self._next_target
            seg = self.in_buf[best:best + self.win] * self.hann
            mixed = self.ola_tail + seg[:self.hs]
            norm = self.norm_tail + self.hann[:self.hs]
            valid = norm > 1e-4
            mixed[valid] /= norm[valid]
            if self._pending_first is not None:
                p_audio, p_norm = self._pending_first
                self._pending_first = None
                pn = p_norm > 1e-4
                p_audio[pn] /= p_norm[pn]
                out_chunks.append(p_audio)
            out_chunks.append(mixed)
            self.ola_tail = seg[self.hs:].copy()
            self.norm_tail = self.hann[self.hs:].copy()
            self._next_target += self.ha
            drop = max(0, self._next_target - self.max_seek)
            if drop > 0:
                self.in_buf = self.in_buf[drop:]
                self._next_target -= drop

        if not out_chunks:
            return b""
        cat = np.concatenate(out_chunks)
        return np.clip(np.round(cat), -32768, 32767).astype(np.int16).tobytes()

    def flush(self) -> bytes:
        if abs(self.speed - 1.0) < 0.01:
            return b""
        parts = []
        if self._pending_first is not None:
            p_audio, p_norm = self._pending_first
            self._pending_first = None
            pn = p_norm > 1e-4
            p_audio[pn] /= p_norm[pn]
            parts.append(p_audio)
        if not self.first_frame and np.any(self.norm_tail > 1e-4):
            tail = self.ola_tail.copy()
            vn = self.norm_tail > 1e-4
            tail[vn] /= self.norm_tail[vn]
            parts.append(tail)
        rem_start = min(len(self.in_buf), max(0, self._next_target))
        if len(self.in_buf) > rem_start:
            parts.append(self.in_buf[rem_start:])
        self.in_buf = np.zeros(0, dtype=np.float32)
        self._byte_rem = b""
        if not parts:
            return b""
        cat = np.concatenate(parts)
        return np.clip(np.round(cat), -32768, 32767).astype(np.int16).tobytes()
