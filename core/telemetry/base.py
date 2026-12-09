"""
core/telemetry/base.py - Abstract Base Contract for Game Telemetry Adapters.

Defines the standard interface for receiving in-game state, event milestones,
and situational context across any game (log streaming, memory, UDP, or scratchpad).
"""

from abc import ABC, abstractmethod
import collections
import threading
import time
from typing import Dict, Any, Optional, Callable, Deque, Iterable, Tuple


class BaseTelemetryAdapter(ABC):
    """Abstract base class that all game telemetry adapters must implement."""

    def __init__(
        self,
        game_id: str,
        profile: Optional[Dict[str, Any]] = None,
        on_milestone: Optional[Callable[[str, str, str, str], None]] = None
    ):
        self.game_id = game_id
        self.profile = profile or {}
        self.on_milestone = on_milestone
        self.on_event: Optional[Callable[[str, Dict[str, Any], Dict[str, Any]], None]] = None
        self.is_running = False
        self.state: Dict[str, Any] = {"game_id": game_id, "active": False}
        self._recent_events: Deque[Tuple[float, str, Dict[str, Any]]] = collections.deque(maxlen=40)
        self._recent_events_lock = threading.RLock()

    def record_event_timestamp(self, event_name: str, payload: Optional[Dict[str, Any]] = None) -> None:
        """Records a monotonic timestamp and optional payload for a live telemetry event."""
        ev = str(event_name or "").strip().lower()
        if not ev:
            return
        pl = dict(payload) if isinstance(payload, dict) else {}
        with self._recent_events_lock:
            self._recent_events.append((time.monotonic(), ev, pl))

    def get_event_since(
        self,
        event_names: Iterable[str],
        since_mono: float,
    ) -> Optional[Tuple[str, Dict[str, Any]]]:
        """Returns (event_name, payload) for the most recent matching event at or after `since_mono`."""
        wanted = {str(n or "").strip().lower() for n in (event_names or ()) if str(n or "").strip()}
        if not wanted:
            return None
        with self._recent_events_lock:
            for item in reversed(self._recent_events):
                ts, ev = item[0], item[1]
                pl = item[2] if len(item) > 2 and isinstance(item[2], dict) else {}
                if ts < since_mono:
                    break
                if ev in wanted:
                    return (ev, dict(pl))
        return None

    def has_event_since(self, event_names: Iterable[str], since_mono: float) -> Optional[str]:
        """Returns the matched event name if any event in `event_names` occurred at or after `since_mono`."""
        match = self.get_event_since(event_names, since_mono)
        return match[0] if match else None

    @abstractmethod
    def start(self) -> None:
        """Start listening, tailing, or polling for telemetry."""
        pass

    @abstractmethod
    def stop(self) -> None:
        """Stop telemetry monitoring and cleanly release resources."""
        pass

    @abstractmethod
    def is_active(self) -> bool:
        """Returns True if the telemetry source is currently actively reporting data."""
        pass

    @abstractmethod
    def get_state(self) -> Dict[str, Any]:
        """Returns the full telemetry state snapshot."""
        pass

    @abstractmethod
    def get_state_flags(self) -> Dict[str, bool]:
        """
        Returns boolean state flags for condition verification.
        (e.g., {'landing_gear_down': True, 'docked': False, 'shields_up': True})
        """
        pass

    @abstractmethod
    def get_summary_prompt_context(self) -> str:
        """Returns a formatted telemetry summary string for LLM system context."""
        pass

    def get_status_summary(self) -> str:
        """
        Returns a concise single-line HUD status badge string for any active telemetry
        adapter (used generically by the Games tab UI without game-specific branching).
        """
        st = self.get_state()
        if not st.get("active"):
            return ""
        loc = st.get("star_system") or st.get("zone") or st.get("region") or ""
        if st.get("docked") and st.get("station"):
            phase = f"Docked ({st['station']})"
        elif st.get("supercruise"):
            phase = "Supercruise"
        elif st.get("status_text"):
            phase = str(st["status_text"])
        else:
            phase = "Active"
        return f"{loc} | {phase}" if loc else phase

    def get_location(self) -> Dict[str, Any]:
        """
        Returns normalized location dict:
        {'system': ..., 'body': ..., 'station': ..., 'coordinates': ...}
        """
        st = self.get_state()
        return {
            "system": st.get("star_system") or st.get("zone") or st.get("region") or "Unknown",
            "body": st.get("body") or st.get("sub_area"),
            "station": st.get("station") or st.get("settlement"),
            "docked": st.get("docked", False)
        }


class NoOpTelemetryAdapter(BaseTelemetryAdapter):
    """Fallback telemetry adapter for games without live telemetry support."""

    def start(self) -> None:
        self.is_running = True

    def stop(self) -> None:
        self.is_running = False

    def is_active(self) -> bool:
        return False

    def get_state(self) -> Dict[str, Any]:
        return {"game_id": self.game_id, "active": False}

    def get_state_flags(self) -> Dict[str, bool]:
        return {}

    def get_summary_prompt_context(self) -> str:
        return ""
