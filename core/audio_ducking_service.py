"""
core/audio_ducking_service.py - Per-Session Windows Audio Attenuation
Ducks background game and media audio while keeping Soleneth's speech at 100%.
Includes multi-device WASAPI enumeration, dynamic live baselines + optional pinned per-app defaults,
write-ahead pending-restore debt tracking, and fail-safe shutdown volume restoration.
"""
import os
import json
import time
import atexit
import asyncio
import threading
from contextlib import asynccontextmanager, contextmanager
from typing import Dict, Any, Optional, Callable, Set, List, Tuple
from core.logger import get_logger
from core.paths import user_data_path

logger = get_logger("AudioDucking")

DEFAULT_DUCKING_RECOVERY_FILE = user_data_path("data", "ducking_recovery.json")
_MAX_RECOVERY_AGE_SECONDS = 7 * 24 * 3600

# Lazy-import pycaw and comtypes for non-Windows mock support
try:
    import comtypes
    from pycaw.pycaw import (
        AudioUtilities,
        ISimpleAudioVolume,
        EDataFlow,
        DEVICE_STATE,
        IAudioSessionControl2,
        AudioSession,
    )
    PYCAW_AVAILABLE = True
except OSError as e:
    # If COM was already initialized in MTA mode by another subsystem (e.g. .NET CLR),
    # comtypes defaults to STA and raises WinError -2147417850 (RPC_E_CHANGED_MODE).
    # Setting sys.coinit_flags = 0 aligns comtypes with the existing MTA thread mode.
    if getattr(e, "winerror", None) == -2147417850 or "Cannot change thread mode" in str(e):
        try:
            import sys
            sys.coinit_flags = 0
            import comtypes
            from pycaw.pycaw import (
                AudioUtilities,
                ISimpleAudioVolume,
                EDataFlow,
                DEVICE_STATE,
                IAudioSessionControl2,
                AudioSession,
            )
            PYCAW_AVAILABLE = True
        except Exception as retry_err:
            logger.warning(f"[AUDIO_DUCKING] Failed to load comtypes/pycaw after MTA retry: {retry_err}")
            PYCAW_AVAILABLE = False
            AudioUtilities = None
            ISimpleAudioVolume = None
            EDataFlow = None
            DEVICE_STATE = None
            IAudioSessionControl2 = None
            AudioSession = None
    else:
        logger.warning(f"[AUDIO_DUCKING] pycaw/comtypes could not be loaded: {e}")
        PYCAW_AVAILABLE = False
        AudioUtilities = None
        ISimpleAudioVolume = None
        EDataFlow = None
        DEVICE_STATE = None
        IAudioSessionControl2 = None
        AudioSession = None
except ImportError as e:
    logger.warning(f"[AUDIO_DUCKING] pycaw/comtypes could not be loaded: {e}")
    PYCAW_AVAILABLE = False
    AudioUtilities = None
    ISimpleAudioVolume = None
    EDataFlow = None
    DEVICE_STATE = None
    IAudioSessionControl2 = None
    AudioSession = None


class AudioDuckingService:
    SYSTEM_EXCLUSIONS = {
        "rtkuwp_rs5.exe",
        "audiodg.exe",
        "system",
        "system idle process",
        "python.exe",
        "pythonw.exe",
        "soleneth.exe",
    }

    def __init__(
        self,
        enabled: bool = True,
        duck_percentage: int = 60,
        restore_delay_ms: int = 150,
        is_output_active_fn: Optional[Callable[[], bool]] = None,
        recovery_file: Optional[str] = DEFAULT_DUCKING_RECOVERY_FILE,
        app_defaults: Optional[Dict[str, Any]] = None,
    ):
        self.enabled = enabled
        self.duck_percentage = max(0, min(100, int(duck_percentage)))
        self.restore_delay_ms = restore_delay_ms
        self.is_output_active_fn = is_output_active_fn
        self.own_pid = os.getpid()
        self._recovery_file: Optional[str] = recovery_file
        self.app_defaults: Dict[str, int] = self._normalize_app_defaults(app_defaults)

        self._is_ducked: bool = False
        self._want_ducked: bool = False
        self._duck_holders: Set[str] = set()
        self._duck_in_progress: bool = False
        self._shutting_down: bool = False
        self._original_volumes: Dict[int, float] = {}  # session_pid -> pre-duck volume level (back-compat)
        self._session_volumes: Dict[Any, float] = {}   # (pid, instance_id) -> pre-duck volume level
        self._session_proc_names: Dict[Any, str] = {}  # skey -> process name
        self._pending_restores: Dict[str, Dict[str, Any]] = {}  # persistent pkey -> pending restore entry
        self._sync_lock = threading.RLock()
        self._lock = asyncio.Lock()
        self._unduck_gen: int = 0
        self._pending_watcher_thread: Optional[threading.Thread] = None
        self._pending_watcher_stop = threading.Event()

        # Register process-level emergency shutdown restore via atexit
        atexit.register(self.shutdown)

        # If a previous Soleneth process exited abruptly (e.g. crash or os._exit) while ducked,
        # immediately restore any orphaned attenuated sessions on startup.
        if self._recovery_file and os.path.exists(self._recovery_file):
            try:
                self.recover_orphaned_volumes()
            except Exception as rec_err:
                logger.warning(f"[DUCKING] Startup orphan volume recovery warning: {rec_err}")

    def _ensure_runtime_state(self) -> None:
        """Defensively initializes attributes when instantiated via __new__() in tests."""
        if not hasattr(self, "enabled"):
            self.enabled = True
        if not hasattr(self, "duck_percentage"):
            self.duck_percentage = 60
        if not hasattr(self, "restore_delay_ms"):
            self.restore_delay_ms = 150
        if not hasattr(self, "is_output_active_fn"):
            self.is_output_active_fn = None
        if not hasattr(self, "own_pid"):
            self.own_pid = os.getpid()
        if not hasattr(self, "_recovery_file"):
            self._recovery_file = None
        if not hasattr(self, "app_defaults") or not isinstance(self.app_defaults, dict):
            self.app_defaults = {}
        if not hasattr(self, "_is_ducked"):
            self._is_ducked = False
        if not hasattr(self, "_want_ducked"):
            self._want_ducked = False
        if not hasattr(self, "_duck_holders") or not isinstance(self._duck_holders, set):
            self._duck_holders = set()
        if not hasattr(self, "_duck_in_progress"):
            self._duck_in_progress = False
        if not hasattr(self, "_shutting_down"):
            self._shutting_down = False
        if not hasattr(self, "_original_volumes") or not isinstance(self._original_volumes, dict):
            self._original_volumes = {}
        if not hasattr(self, "_session_volumes") or not isinstance(self._session_volumes, dict):
            self._session_volumes = {}
        if not hasattr(self, "_session_proc_names") or not isinstance(self._session_proc_names, dict):
            self._session_proc_names = {}
        if not hasattr(self, "_pending_restores") or not isinstance(self._pending_restores, dict):
            self._pending_restores = {}
        if not hasattr(self, "_sync_lock") or self._sync_lock is None:
            self._sync_lock = threading.RLock()
        if not hasattr(self, "_unduck_gen"):
            self._unduck_gen = 0
        if not hasattr(self, "_pending_watcher_thread"):
            self._pending_watcher_thread = None
        if not hasattr(self, "_pending_watcher_stop") or self._pending_watcher_stop is None:
            self._pending_watcher_stop = threading.Event()

    @staticmethod
    def _normalize_app_defaults(raw: Optional[Dict[str, Any]]) -> Dict[str, int]:
        if not isinstance(raw, dict):
            return {}
        normalized: Dict[str, int] = {}
        for k, v in raw.items():
            key = str(k or "").strip().lower()
            if not key:
                continue
            try:
                pct = max(0, min(100, int(round(float(v)))))
            except Exception:
                continue
            normalized[key] = pct
        return normalized

    def _lookup_pinned_default_scalar(self, proc_name: str) -> Optional[float]:
        """Returns pinned default volume as scalar [0.0, 1.0] if configured for proc_name, else None."""
        defaults = getattr(self, "app_defaults", None)
        if not defaults or not proc_name:
            return None
        pname = proc_name.strip().lower()
        if not pname:
            return None
        candidates = [pname]
        if pname.endswith(".exe"):
            candidates.append(pname[:-4])
        else:
            candidates.append(f"{pname}.exe")
        for cand in candidates:
            if cand in defaults:
                try:
                    pct = max(0, min(100, int(defaults[cand])))
                    return pct / 100.0
                except Exception:
                    return None
        return None

    # --- Safe Session Metadata & Multi-Device Enumeration ---
    @staticmethod
    def _safe_proc_name(session: Any) -> str:
        try:
            proc = getattr(session, "Process", None)
            if not proc:
                return ""
            name_val = proc.name()
            if isinstance(name_val, str):
                return name_val.lower().strip()
        except Exception:
            pass
        return ""

    @staticmethod
    def _safe_session_identifier(session: Any) -> str:
        try:
            sid = getattr(session, "Identifier", None)
            if isinstance(sid, str):
                return sid.strip()
        except Exception:
            pass
        return ""

    @staticmethod
    def _safe_instance_identifier(session: Any) -> str:
        try:
            inst_id = getattr(session, "InstanceIdentifier", None)
            if isinstance(inst_id, str):
                return inst_id.strip()
        except Exception:
            pass
        return ""

    @staticmethod
    def _get_session_key(session: Any, pid: int) -> Any:
        """Builds a unique key per audio session (disambiguates multi-session browsers sharing a PID)."""
        try:
            inst_id = getattr(session, "InstanceIdentifier", None)
            if isinstance(inst_id, str) and inst_id:
                return (pid, inst_id)
        except Exception:
            pass
        return pid

    @staticmethod
    def _make_pending_key(
        device_id: str,
        session_id: str,
        proc_name: str,
        pid: int,
        inst_id: str,
    ) -> str:
        if session_id:
            return f"{device_id}|{session_id}"
        if proc_name:
            return f"{device_id}|proc:{proc_name}|inst:{inst_id or pid}"
        return f"{device_id}|pid:{pid}|inst:{inst_id}"

    def _iter_all_render_sessions(self) -> List[Tuple[str, str, Any]]:
        """
        Enumerates audio sessions across ALL active render playback devices (Speakers, Headphones, HDMI, etc.)
        so switching output devices never hides a ducked session.
        Falls back to AudioUtilities.GetAllSessions() in mocked/single-device environments.
        """
        if (
            EDataFlow is not None
            and DEVICE_STATE is not None
            and IAudioSessionControl2 is not None
            and AudioSession is not None
            and AudioUtilities is not None
            and callable(getattr(AudioUtilities, "GetAllDevices", None))
        ):
            try:
                devices = AudioUtilities.GetAllDevices(EDataFlow.eRender.value, DEVICE_STATE.ACTIVE.value)
            except Exception:
                devices = None

            if (
                isinstance(devices, (list, tuple))
                and len(devices) > 0
                and isinstance(getattr(devices[0], "id", None), str)
            ):
                all_sessions: List[Tuple[str, str, Any]] = []
                for dev in devices:
                    dev_id = getattr(dev, "id", "") or "default"
                    dev_name = getattr(dev, "FriendlyName", None)
                    if not isinstance(dev_name, str) or not dev_name:
                        dev_name = dev_id
                    try:
                        mgr = dev.AudioSessionManager
                        if mgr is None:
                            continue
                        enumerator = mgr.GetSessionEnumerator()
                        if enumerator is None:
                            continue
                        count = int(enumerator.GetCount())
                        for i in range(count):
                            try:
                                ctl = enumerator.GetSession(i)
                                if ctl is None:
                                    continue
                                ctl2 = ctl.QueryInterface(IAudioSessionControl2)
                                if ctl2 is not None:
                                    all_sessions.append((dev_id, dev_name, AudioSession(ctl2)))
                            except Exception as e_sess:
                                logger.debug(f"[DUCKING] Skipped session {i} on device {dev_name}: {e_sess}")
                    except Exception as e_dev:
                        logger.debug(f"[DUCKING] Skipped device {dev_name}: {e_dev}")
                return all_sessions

        sessions = AudioUtilities.GetAllSessions()
        return [("default", "Default Playback Device", s) for s in (sessions or ())]

    # --- Write-Ahead Pending Restore Journal ---
    def _load_recovery_journal(self) -> list:
        if not self._recovery_file or not os.path.exists(self._recovery_file):
            return []
        try:
            with open(self._recovery_file, "r", encoding="utf-8") as f:
                data = json.load(f)
            entries = data.get("sessions", []) if isinstance(data, dict) else []
            if not isinstance(entries, list):
                return []
            now = time.time()
            valid: list = []
            for item in entries:
                if not isinstance(item, dict):
                    continue
                ts = item.get("updated_at")
                if isinstance(ts, (int, float)) and (now - float(ts)) > _MAX_RECOVERY_AGE_SECONDS:
                    continue
                valid.append(item)
            return valid
        except Exception as e:
            logger.debug(f"[DUCKING] Could not read recovery journal: {e}")
            return []

    def _merge_journal_into_pending(self) -> None:
        """Loads persisted pending-restore entries into self._pending_restores without overwriting newer state."""
        for item in self._load_recovery_journal():
            try:
                orig_vol = max(0.0, min(1.0, float(item.get("original_vol", 1.0))))
            except Exception:
                continue
            try:
                ducked_vol = item.get("ducked_vol")
                ducked_f = max(0.0, min(1.0, float(ducked_vol))) if ducked_vol is not None else None
            except Exception:
                ducked_f = None
            pid_raw = item.get("pid", 0)
            try:
                pid_val = int(pid_raw) if pid_raw is not None else 0
            except Exception:
                pid_val = 0
            dev_id = str(item.get("device_id") or "default")
            sess_id = str(item.get("session_id") or "")
            inst_id = str(item.get("instance_id") or "")
            proc_name = str(item.get("proc_name") or "").lower().strip()
            pkey = str(item.get("key") or "").strip() or self._make_pending_key(
                dev_id, sess_id, proc_name, pid_val, inst_id
            )
            if pkey not in self._pending_restores:
                self._pending_restores[pkey] = {
                    "key": pkey,
                    "device_id": dev_id,
                    "pid": pid_val,
                    "instance_id": inst_id,
                    "session_id": sess_id,
                    "proc_name": proc_name,
                    "original_vol": orig_vol,
                    "ducked_vol": ducked_f,
                    "updated_at": float(item.get("updated_at") or time.time()),
                }

    def _save_recovery_journal(self) -> None:
        if not self._recovery_file:
            return
        try:
            entries = list(self._pending_restores.values())
            if not entries:
                self._clear_recovery_journal()
                return
            parent = os.path.dirname(self._recovery_file)
            if parent:
                os.makedirs(parent, exist_ok=True)
            tmp_path = f"{self._recovery_file}.tmp"
            with open(tmp_path, "w", encoding="utf-8") as f:
                json.dump({"owner_pid": self.own_pid, "sessions": entries}, f, indent=2)
            os.replace(tmp_path, self._recovery_file)
        except Exception as e:
            logger.debug(f"[DUCKING] Could not write recovery journal: {e}")

    def _clear_recovery_journal(self) -> None:
        if not self._recovery_file:
            return
        try:
            if os.path.exists(self._recovery_file):
                os.remove(self._recovery_file)
        except Exception as e:
            logger.debug(f"[DUCKING] Could not clear recovery journal: {e}")

    def _find_matching_pending_keys(
        self,
        device_id: str,
        session_id: str,
        proc_name: str,
        pid: int,
        inst_id: str,
        target_proc_names: Optional[Set[str]] = None,
        allowed_keys: Optional[Set[str]] = None,
    ) -> List[str]:
        """Returns matching keys in self._pending_restores ordered from strongest to weakest identity."""
        if not self._pending_restores:
            return []

        if target_proc_names is not None and proc_name not in target_proc_names:
            return []

        exact_matches: List[str] = []
        pid_matches: List[str] = []
        proc_device_matches: List[str] = []
        proc_any_matches: List[str] = []

        exact_pkey = f"{device_id}|{session_id}" if session_id else ""

        for pkey, entry in self._pending_restores.items():
            if allowed_keys is not None and pkey not in allowed_keys:
                continue
            e_dev = str(entry.get("device_id") or "default")
            e_sid = str(entry.get("session_id") or "")
            e_pid = entry.get("pid", 0)
            e_proc = str(entry.get("proc_name") or "").lower().strip()
            e_inst = str(entry.get("instance_id") or "")

            if exact_pkey and (pkey == exact_pkey or (e_sid and e_sid == session_id and e_dev == device_id)):
                exact_matches.append(pkey)
                continue
            # Same live PID with a different instance_id is a distinct concurrent session (e.g. another browser tab)
            if pid and e_pid == pid and inst_id and e_inst and e_inst != inst_id:
                continue
            if pid and e_pid == pid and (not inst_id or not e_inst or e_inst == inst_id) and (not proc_name or not e_proc or e_proc == proc_name):
                pid_matches.append(pkey)
                continue
            if proc_name and e_proc == proc_name:
                if e_dev == device_id:
                    proc_device_matches.append(pkey)
                else:
                    proc_any_matches.append(pkey)

        if exact_matches:
            return exact_matches
        if pid_matches:
            return pid_matches
        if proc_device_matches:
            return proc_device_matches
        return proc_any_matches

    def _ensure_pending_watcher(self) -> None:
        """
        Starts a lightweight daemon thread when closed apps still have pending restore debt.
        Polls every 3s while not currently ducked until those apps relaunch and are restored.
        """
        if (
            self._shutting_down
            or not self._recovery_file
            or not self._pending_restores
            or not self.is_supported()
        ):
            return
        t = getattr(self, "_pending_watcher_thread", None)
        if t is not None and t.is_alive():
            return

        self._pending_watcher_stop.clear()

        def _watch():
            while not self._pending_watcher_stop.wait(3.0):
                if self._shutting_down:
                    break
                with self._sync_lock:
                    if not self._pending_restores:
                        break
                    if self._is_ducked:
                        continue
                try:
                    self.recover_orphaned_volumes()
                except Exception as exc:
                    logger.debug(f"[DUCKING] Pending watcher check warning: {exc}")
                with self._sync_lock:
                    if not self._pending_restores:
                        break

        watcher = threading.Thread(target=_watch, daemon=True, name="DuckingPendingRecovery")
        self._pending_watcher_thread = watcher
        watcher.start()

    def recover_orphaned_volumes(self, target_proc_names: Optional[Set[str]] = None) -> int:
        """
        Restores audio sessions left attenuated by an ungraceful previous shutdown/crash
        or by a game/app exiting while ducked.
        Only removes a pending entry from disk once that session is actually found and confirmed restored.
        Returns the number of sessions restored.
        """
        self._ensure_runtime_state()
        if not self.is_supported():
            return 0

        norm_targets: Optional[Set[str]] = None
        if target_proc_names:
            norm_targets = {str(p).lower().strip() for p in target_proc_names if str(p).strip()}

        restored_count = 0
        with self._sync_lock:
            self._merge_journal_into_pending()
            if not self._pending_restores:
                self._clear_recovery_journal()
                return 0

            with self._com_apartment():
                satisfied_pkeys: Set[str] = set()
                try:
                    render_sessions = self._iter_all_render_sessions()
                    for dev_id, _dev_name, session in render_sessions:
                        try:
                            if not session.Process:
                                continue
                            pid = session.Process.pid
                            if not pid or pid == self.own_pid:
                                continue
                            proc_name = self._safe_proc_name(session)
                            if proc_name in self.SYSTEM_EXCLUSIONS or "soleneth" in proc_name:
                                continue
                            sess_id = self._safe_session_identifier(session)
                            inst_id = self._safe_instance_identifier(session)

                            matched_pkeys = self._find_matching_pending_keys(
                                dev_id, sess_id, proc_name, pid, inst_id, target_proc_names=norm_targets
                            )
                            if not matched_pkeys:
                                continue

                            # Pick target baseline (pinned default takes priority)
                            pinned = self._lookup_pinned_default_scalar(proc_name)
                            primary_entry = self._pending_restores.get(matched_pkeys[0], {})
                            target_orig = (
                                pinned
                                if pinned is not None
                                else max(0.0, min(1.0, float(primary_entry.get("original_vol", 1.0))))
                            )
                            ducked_expected = primary_entry.get("ducked_vol")

                            volume_ctl = session._ctl.QueryInterface(ISimpleAudioVolume)
                            if not volume_ctl:
                                continue
                            current_vol = volume_ctl.GetMasterVolume()

                            # Restore if attenuated below baseline (or matches expected ducked level when pinned lower)
                            should_restore = current_vol < target_orig - 0.01
                            if not should_restore and pinned is not None and ducked_expected is not None:
                                if abs(current_vol - float(ducked_expected)) <= 0.05 and abs(current_vol - target_orig) > 0.01:
                                    should_restore = True

                            if should_restore:
                                volume_ctl.SetMasterVolume(target_orig, None)
                                restored_count += 1
                                satisfied_pkeys.update(matched_pkeys)
                            elif abs(current_vol - target_orig) <= 0.02 or current_vol >= target_orig:
                                # Already back at baseline (e.g. user manually turned it up) -> clear debt
                                satisfied_pkeys.update(matched_pkeys)
                        except Exception as e_sess:
                            logger.debug(f"[DUCKING] Orphan recovery skipped session: {e_sess}")

                    for pkey in satisfied_pkeys:
                        self._pending_restores.pop(pkey, None)
                    self._save_recovery_journal()

                    if restored_count > 0:
                        logger.info(
                            f"[DUCKING] Recovered {restored_count} orphaned audio session(s) left ducked by a prior exit."
                        )
                    if self._pending_restores and not self._shutting_down:
                        self._ensure_pending_watcher()
                except Exception as e:
                    logger.warning(f"[DUCKING] Orphan volume recovery failed: {e}")
        return restored_count

    @property
    def _saved_volumes(self) -> Dict[int, float]:
        """Backwards compatibility alias for _original_volumes."""
        return self._original_volumes

    def is_supported(self) -> bool:
        return PYCAW_AVAILABLE

    def _ensure_com(self):
        """Ensures COM is initialized on the calling thread."""
        try:
            if comtypes:
                comtypes.CoInitialize()
        except Exception:
            pass

    def _release_com(self):
        """Releases COM on the calling thread."""
        try:
            if comtypes:
                comtypes.CoUninitialize()
        except Exception:
            pass

    @contextmanager
    def _com_apartment(self):
        """
        Context manager ensuring COM apartment is initialized on the calling/worker thread
        (preferring MTA to match worker threads & .NET CLR, safely tolerating RPC_E_CHANGED_MODE)
        and properly uninitialized on block exit only when this scope initialized it.
        """
        initialized = False
        try:
            if comtypes:
                if hasattr(comtypes, "CoInitializeEx") and hasattr(comtypes, "COINIT_MULTITHREADED"):
                    comtypes.CoInitializeEx(comtypes.COINIT_MULTITHREADED)
                    initialized = True
                else:
                    comtypes.CoInitialize()
                    initialized = True
        except OSError as exc:
            # RPC_E_CHANGED_MODE (-2147417850) means COM is already initialized in another apartment
            if getattr(exc, "winerror", None) != -2147417850 and "Cannot change thread mode" not in str(exc):
                try:
                    if comtypes:
                        comtypes.CoInitialize()
                        initialized = True
                except Exception:
                    pass
        except Exception:
            pass
        try:
            yield
        finally:
            if initialized:
                try:
                    if comtypes:
                        comtypes.CoUninitialize()
                except Exception:
                    pass

    def update_settings(
        self,
        enabled: Optional[bool] = None,
        duck_percentage: Optional[int] = None,
        app_defaults: Optional[Dict[str, Any]] = None,
    ):
        self._ensure_runtime_state()
        should_restore = False
        with self._sync_lock:
            if enabled is not None:
                self.enabled = bool(enabled)
                if not self.enabled and (self._is_ducked or self._session_volumes or self._original_volumes):
                    should_restore = True
            if duck_percentage is not None:
                self.duck_percentage = max(0, min(100, int(duck_percentage)))
            if app_defaults is not None:
                self.app_defaults = self._normalize_app_defaults(app_defaults)
        if should_restore:
            self.restore_all()
        logger.info(
            f"[DUCKING] Settings updated: enabled={self.enabled}, duck_pct={self.duck_percentage}%, "
            f"pinned_defaults={len(self.app_defaults)}"
        )

    def list_active_audio_apps(self) -> List[Dict[str, Any]]:
        """
        Returns deduplicated active non-system audio apps across all active render devices
        with their current Windows mixer volume % and any pinned default %.
        """
        self._ensure_runtime_state()
        if not self.is_supported():
            return []
        apps: Dict[str, Dict[str, Any]] = {}
        with self._sync_lock:
            with self._com_apartment():
                try:
                    for _dev_id, dev_name, session in self._iter_all_render_sessions():
                        try:
                            if not session.Process:
                                continue
                            pid = session.Process.pid
                            if not pid or pid == self.own_pid:
                                continue
                            proc_name = self._safe_proc_name(session)
                            if not proc_name or proc_name in self.SYSTEM_EXCLUSIONS or "soleneth" in proc_name:
                                continue
                            volume_ctl = session._ctl.QueryInterface(ISimpleAudioVolume)
                            if not volume_ctl:
                                continue
                            cur_vol = max(0.0, min(1.0, float(volume_ctl.GetMasterVolume())))
                            cur_pct = int(round(cur_vol * 100))
                            pinned_scalar = self._lookup_pinned_default_scalar(proc_name)
                            pinned_pct = int(round(pinned_scalar * 100)) if pinned_scalar is not None else None
                            existing = apps.get(proc_name)
                            if existing is None or cur_pct > existing["current_volume_pct"]:
                                apps[proc_name] = {
                                    "proc_name": proc_name,
                                    "current_volume_pct": cur_pct,
                                    "pinned_default_pct": pinned_pct,
                                    "device_name": dev_name,
                                }
                        except Exception:
                            continue
                except Exception as e:
                    logger.debug(f"[DUCKING] Failed listing active audio apps: {e}")
        return sorted(apps.values(), key=lambda item: item["proc_name"])

    def restore_to_defaults(self) -> int:
        """
        Restores any active/orphaned ducked sessions AND applies any pinned app_defaults
        to currently running matching sessions across all active render devices.
        """
        self._ensure_runtime_state()
        if not self.is_supported():
            return 0
        self.restore_all()
        applied = self.recover_orphaned_volumes()
        with self._sync_lock:
            if not self.app_defaults:
                return applied
            with self._com_apartment():
                try:
                    for _dev_id, _dev_name, session in self._iter_all_render_sessions():
                        try:
                            if not session.Process:
                                continue
                            pid = session.Process.pid
                            if not pid or pid == self.own_pid:
                                continue
                            proc_name = self._safe_proc_name(session)
                            if not proc_name or proc_name in self.SYSTEM_EXCLUSIONS or "soleneth" in proc_name:
                                continue
                            pinned = self._lookup_pinned_default_scalar(proc_name)
                            if pinned is None:
                                continue
                            volume_ctl = session._ctl.QueryInterface(ISimpleAudioVolume)
                            if not volume_ctl:
                                continue
                            cur = volume_ctl.GetMasterVolume()
                            if abs(cur - pinned) > 0.01:
                                volume_ctl.SetMasterVolume(pinned, None)
                                applied += 1
                        except Exception:
                            continue
                except Exception as e:
                    logger.warning(f"[DUCKING] Failed applying pinned defaults: {e}")
        return applied

    # --- Synchronous Core Operations with Automatic Rollback ---
    def duck_all(self, exclude_pids: Optional[Set[int]] = None) -> None:
        """
        Ducks active audio sessions across all render devices and caches their baseline volume.
        Uses pinned app_defaults when configured, otherwise dynamic pre-duck mixer volume,
        and never overwrites baselines or double-ducks orphaned sessions.
        Writes pending-restore debt to disk BEFORE mutating volumes.
        """
        self._ensure_runtime_state()
        if not self.enabled or not self.is_supported() or self._shutting_down:
            return

        with self._sync_lock:
            if self._is_ducked or self._shutting_down:
                return  # Prevent compounding attenuation or late duck during shutdown

            self._merge_journal_into_pending()
            pre_existing_pending_keys = set(self._pending_restores.keys())

            with self._com_apartment():
                exclude = set(exclude_pids or ())
                exclude.add(self.own_pid)

                try:
                    render_sessions = self._iter_all_render_sessions()
                    attenuation_factor = (100.0 - self.duck_percentage) / 100.0
                    planned_mutations: List[Tuple[Any, float, float, str, int]] = []

                    for dev_id, _dev_name, session in render_sessions:
                        try:
                            if not session.Process:
                                continue

                            pid = session.Process.pid
                            proc_name = self._safe_proc_name(session)

                            # Keep Soleneth's own PID at 100% and unmuted; skip system exclusions without
                            # forcibly overriding volume of unrelated Python processes.
                            if not pid or pid in exclude or proc_name in self.SYSTEM_EXCLUSIONS or "soleneth" in proc_name:
                                if pid == self.own_pid:
                                    try:
                                        own_ctl = session._ctl.QueryInterface(ISimpleAudioVolume)
                                        if own_ctl:
                                            if own_ctl.GetMasterVolume() < 0.99:
                                                own_ctl.SetMasterVolume(1.0, None)
                                            if hasattr(own_ctl, "GetMute") and own_ctl.GetMute():
                                                own_ctl.SetMute(0, None)
                                    except Exception:
                                        pass
                                continue

                            volume_ctl = session._ctl.QueryInterface(ISimpleAudioVolume)
                            if not volume_ctl:
                                continue

                            current_vol = volume_ctl.GetMasterVolume()
                            skey = self._get_session_key(session, pid)
                            sess_id = self._safe_session_identifier(session)
                            inst_id = self._safe_instance_identifier(session)
                            pkey = self._make_pending_key(dev_id, sess_id, proc_name, pid, inst_id)

                            if skey not in self._session_volumes:
                                pinned_vol = self._lookup_pinned_default_scalar(proc_name)
                                if pinned_vol is not None:
                                    base_vol = pinned_vol
                                else:
                                    matched_pkeys = self._find_matching_pending_keys(
                                        dev_id,
                                        sess_id,
                                        proc_name,
                                        pid,
                                        inst_id,
                                        allowed_keys=pre_existing_pending_keys,
                                    )
                                    orphan_orig = None
                                    if matched_pkeys:
                                        orphan_orig = float(
                                            self._pending_restores[matched_pkeys[0]].get("original_vol", 1.0)
                                        )
                                    if orphan_orig is not None and current_vol < orphan_orig - 0.01:
                                        base_vol = orphan_orig
                                    elif current_vol <= 0.05:
                                        # Safeguard: if an unpinned application volume was left severely attenuated (<= 5%)
                                        # from an ungraceful shutdown, baseline it to 100% instead of locking in the degraded state.
                                        base_vol = 1.0
                                    else:
                                        base_vol = current_vol

                                self._session_volumes[skey] = base_vol
                                self._session_proc_names[skey] = proc_name
                                if pid not in self._original_volumes:
                                    self._original_volumes[pid] = base_vol

                            original_vol = self._session_volumes[skey]
                            target_vol = max(0.0, min(1.0, original_vol * attenuation_factor))

                            self._pending_restores[pkey] = {
                                "key": pkey,
                                "device_id": dev_id,
                                "pid": int(pid),
                                "instance_id": inst_id,
                                "session_id": sess_id,
                                "proc_name": proc_name,
                                "original_vol": float(original_vol),
                                "ducked_vol": float(target_vol),
                                "updated_at": time.time(),
                            }
                            planned_mutations.append((volume_ctl, current_vol, target_vol, proc_name, pid))
                        except Exception as e_session:
                            logger.debug(f"[DUCKING] Skipped session due to error: {e_session}")

                    # Write-ahead persist pending restore debt BEFORE mutating any Windows mixer volumes
                    if self._pending_restores:
                        self._save_recovery_journal()

                    ducked_count = 0
                    ducked_names: List[str] = []
                    for volume_ctl, current_vol, target_vol, proc_name, pid in planned_mutations:
                        try:
                            if abs(current_vol - target_vol) > 0.01:
                                volume_ctl.SetMasterVolume(target_vol, None)
                                ducked_count += 1
                                ducked_names.append(proc_name or str(pid))
                        except Exception as e_set:
                            logger.debug(f"[DUCKING] Failed applying attenuation to {proc_name or pid}: {e_set}")

                    self._is_ducked = True
                    if ducked_count > 0:
                        logger.info(
                            f"[DUCKING] Ducked {ducked_count} active audio sessions by {self.duck_percentage}%: {ducked_names}"
                        )
                except Exception as e:
                    logger.error(f"[DUCKING] Failed to duck sessions: {e}. Attempting rollback.")
                    self.restore_all()

    def restore_all(self) -> None:
        """
        Restores all ducked audio sessions across all active render devices back to their baseline
        (or pinned app default). Preserves pending restore debt for any session that already exited
        before restoration so it can be restored when relaunched.
        """
        self._ensure_runtime_state()
        if not self.is_supported():
            return

        with self._sync_lock:
            self._want_ducked = False
            self._merge_journal_into_pending()

            if (
                not self._original_volumes
                and not self._session_volumes
                and not self._pending_restores
                and not self._is_ducked
            ):
                return  # Nothing to restore

            with self._com_apartment():
                restored_count = 0
                enumeration_succeeded = False
                restored_pkeys: Set[str] = set()

                try:
                    render_sessions = self._iter_all_render_sessions()
                    enumeration_succeeded = True
                    for dev_id, _dev_name, session in render_sessions:
                        try:
                            if not session.Process:
                                continue

                            pid = session.Process.pid
                            if not pid or pid == self.own_pid:
                                continue
                            proc_name = self._safe_proc_name(session)
                            if proc_name in self.SYSTEM_EXCLUSIONS or "soleneth" in proc_name:
                                continue

                            skey = self._get_session_key(session, pid)
                            sess_id = self._safe_session_identifier(session)
                            inst_id = self._safe_instance_identifier(session)
                            pkey = self._make_pending_key(dev_id, sess_id, proc_name, pid, inst_id)
                            matched_pkeys = self._find_matching_pending_keys(
                                dev_id, sess_id, proc_name, pid, inst_id
                            )

                            pinned = self._lookup_pinned_default_scalar(proc_name)

                            if skey in self._session_volumes:
                                target_vol = pinned if pinned is not None else self._session_volumes[skey]
                                is_active_duck = True
                            elif pid in self._original_volumes:
                                target_vol = pinned if pinned is not None else self._original_volumes[pid]
                                is_active_duck = True
                            elif matched_pkeys:
                                primary_entry = self._pending_restores[matched_pkeys[0]]
                                target_vol = (
                                    pinned
                                    if pinned is not None
                                    else max(0.0, min(1.0, float(primary_entry.get("original_vol", 1.0))))
                                )
                                is_active_duck = False
                            else:
                                continue

                            volume_ctl = session._ctl.QueryInterface(ISimpleAudioVolume)
                            if not volume_ctl:
                                continue

                            if is_active_duck:
                                volume_ctl.SetMasterVolume(target_vol, None)
                                restored_count += 1
                                restored_pkeys.add(pkey)
                                restored_pkeys.update(matched_pkeys)
                            else:
                                cur_vol = volume_ctl.GetMasterVolume()
                                ducked_expected = self._pending_restores[matched_pkeys[0]].get("ducked_vol")
                                should_apply = cur_vol < target_vol - 0.01
                                if not should_apply and ducked_expected is not None:
                                    if abs(cur_vol - float(ducked_expected)) <= 0.05 and abs(cur_vol - target_vol) > 0.01:
                                        should_apply = True
                                if should_apply:
                                    volume_ctl.SetMasterVolume(target_vol, None)
                                    restored_count += 1
                                    restored_pkeys.update(matched_pkeys)
                                elif abs(cur_vol - target_vol) <= 0.02 or cur_vol >= target_vol:
                                    restored_pkeys.update(matched_pkeys)
                        except Exception as e_session:
                            logger.debug(f"[DUCKING] Skipped session restore due to error: {e_session}")

                    if restored_count > 0:
                        logger.info(f"[DUCKING] Restored {restored_count} audio sessions to baseline.")
                except Exception as e:
                    logger.error(f"[DUCKING] Failed during session volume restoration: {e}")
                finally:
                    # Only clear active duck baselines if enumeration succeeded (or nothing was ever committed as ducked)
                    if enumeration_succeeded or not self._is_ducked:
                        self._session_volumes.clear()
                        self._original_volumes.clear()
                        self._session_proc_names.clear()
                        self._duck_holders.clear()
                        self._is_ducked = False

                    if enumeration_succeeded:
                        for pk in restored_pkeys:
                            self._pending_restores.pop(pk, None)
                        self._save_recovery_journal()
                        if self._pending_restores and not self._shutting_down:
                            pending_names = sorted(
                                {
                                    str(v.get("proc_name") or v.get("pid") or "unknown")
                                    for v in self._pending_restores.values()
                                }
                            )
                            logger.info(
                                f"[DUCKING] Retained {len(self._pending_restores)} closed session(s) in pending restore debt: {pending_names}"
                            )
                            self._ensure_pending_watcher()

    def shutdown(self) -> None:
        """
        Latches shutdown so no late async duck call can re-attenuate audio during teardown,
        stops any pending watcher thread, and synchronously restores all active sessions.
        """
        self._ensure_runtime_state()
        self._shutting_down = True
        self._want_ducked = False
        self._duck_holders.clear()
        try:
            self._pending_watcher_stop.set()
        except Exception:
            pass
        self.restore_all()

    # Backwards compatibility aliases
    restore_volumes_sync = restore_all
    _apply_ducking_sync = duck_all
    _apply_restore_sync = restore_all

    # --- Synchronous Holder-Based Interface (for worker threads like TTSManager) ---
    def duck_for_holder(self, holder: str = "ambient") -> bool:
        """
        Synchronously acquires a duck lease for `holder` and ducks active audio sessions.
        Cancels any pending delayed unduck from other holders.
        """
        self._ensure_runtime_state()
        if not self.enabled or not self.is_supported() or self._shutting_down:
            return False

        holder_key = str(holder or "ambient")
        with self._sync_lock:
            self._duck_holders.add(holder_key)
            self._want_ducked = True
            self._unduck_gen += 1
            self.duck_all()
        return True

    def unduck_for_holder(self, holder: str = "ambient", wait_delay: bool = True) -> None:
        """
        Releases the duck lease for `holder`. Only restores session volumes when no other
        holders remain active.
        """
        self._ensure_runtime_state()
        if not self.is_supported():
            return

        holder_key = str(holder or "ambient")
        with self._sync_lock:
            self._duck_holders.discard(holder_key)
            if self._duck_holders:
                return
            self._want_ducked = False
            if (
                not self._is_ducked
                and not self._duck_in_progress
                and not self._original_volumes
                and not self._session_volumes
            ):
                return
            current_gen = self._unduck_gen
            delay_sec = (self.restore_delay_ms / 1000.0) if (wait_delay and self.restore_delay_ms > 0) else 0.0

        if delay_sec > 0.0 and not self._shutting_down:
            deadline = time.monotonic() + delay_sec
            while time.monotonic() < deadline:
                if self._shutting_down:
                    break
                with self._sync_lock:
                    if self._want_ducked or self._duck_holders or current_gen != self._unduck_gen:
                        return
                time.sleep(min(0.025, max(0.0, deadline - time.monotonic())))

        with self._sync_lock:
            if self._want_ducked or self._duck_holders or current_gen != self._unduck_gen:
                return
            if not self._is_ducked and not self._original_volumes and not self._session_volumes:
                return
            self.restore_all()

    # --- Asynchronous Interfaces with DAC Synchronization ---
    async def duck(self, holder: str = "primary"):
        """Attenuates active non-Soleneth audio sessions by duck_percentage."""
        self._ensure_runtime_state()
        if not self.enabled or not self.is_supported() or self._shutting_down:
            return

        holder_key = str(holder or "primary")
        with self._sync_lock:
            self._duck_holders.add(holder_key)
            self._want_ducked = True
            self._unduck_gen += 1
            my_gen = self._unduck_gen

        async with self._lock:
            if not self._want_ducked or my_gen != self._unduck_gen or self._shutting_down:
                return
            self._duck_in_progress = True
            try:
                await asyncio.to_thread(self.duck_all)
            finally:
                self._duck_in_progress = False

            # Critical race guard: if unduck() or shutdown() arrived while duck_all() was executing
            # inside COM/pycaw on the worker thread, immediately restore volumes now.
            if ((not self._want_ducked and not self._duck_holders) or self._shutting_down) and (
                self._is_ducked or self._original_volumes or self._session_volumes
            ):
                await asyncio.to_thread(self.restore_all)

    async def unduck(self, holder: str = "primary"):
        """Restores all modified audio sessions back to their original volume."""
        self._ensure_runtime_state()
        holder_key = str(holder or "primary")
        with self._sync_lock:
            self._duck_holders.discard(holder_key)
            if self._duck_holders:
                return
            self._want_ducked = False
            current_gen = self._unduck_gen
        if not self.is_supported():
            return
        if (
            not self._is_ducked
            and not self._duck_in_progress
            and not self._original_volumes
            and not self._session_volumes
        ):
            return

        # 1. Wait for DAC hardware audio output to finish speaking
        if self.is_output_active_fn:
            try:
                loop = asyncio.get_running_loop()
                deadline = loop.time() + 5.0
                while self.is_output_active_fn() and loop.time() < deadline:
                    if self._want_ducked or self._duck_holders or current_gen != self._unduck_gen:
                        return
                    await asyncio.sleep(0.05)
            except Exception:
                pass

        # 2. Wait restoration delay
        if self.restore_delay_ms > 0:
            await asyncio.sleep(self.restore_delay_ms / 1000.0)

        if self._want_ducked or self._duck_holders or current_gen != self._unduck_gen:
            return

        async with self._lock:
            if self._want_ducked or self._duck_holders or current_gen != self._unduck_gen:
                return
            if not self._is_ducked and not self._original_volumes and not self._session_volumes:
                return

            await asyncio.to_thread(self.restore_all)

    # --- Scope Context Managers ---
    @asynccontextmanager
    async def duck_scope(self):
        """
        Async context manager guaranteeing session volumes are restored
        even if an unhandled exception or cancellation occurs.
        """
        await self.duck()
        try:
            yield self
        finally:
            await self.unduck()

    @contextmanager
    def sync_duck_scope(self, exclude_pids: Optional[Set[int]] = None):
        """
        Synchronous context manager guaranteeing session volumes are restored
        even if an unhandled exception or interrupt occurs.
        """
        self.duck_all(exclude_pids=exclude_pids)
        try:
            yield self
        finally:
            self.restore_all()


# External alias for backwards compatibility
AudioDucker = AudioDuckingService
