"""
core/telemetry - Unified Telemetry Subsystem for Soleneth
"""

from core.telemetry.base import BaseTelemetryAdapter, NoOpTelemetryAdapter
from core.telemetry.declarative import DeclarativeFileTelemetryAdapter
from core.telemetry.factory import create_telemetry_adapter, ADAPTER_REGISTRY
from core.telemetry.schema import TelemetryFrame, GameTelemetryProfile, HudBarRegion, HudBarCalibration
from core.telemetry.copilot_gate import CopilotEventGate
from core.telemetry.telemetry_service import TelemetryService

__all__ = [
    "BaseTelemetryAdapter",
    "NoOpTelemetryAdapter",
    "DeclarativeFileTelemetryAdapter",
    "create_telemetry_adapter",
    "ADAPTER_REGISTRY",
    "TelemetryFrame",
    "GameTelemetryProfile",
    "HudBarRegion",
    "HudBarCalibration",
    "CopilotEventGate",
    "TelemetryService",
]

