"""
assets/game_modules/elite_dangerous/mining_plotter.py

Unified Elite Dangerous Mining Plotter backend supporting:
- Mining for Profit (`edtools.cc/miner` workflow: best ring + highest-paying sell station within jump range)
- Mining for Merits (`meritminer.cc` workflow: Reinforce, Acquire, and Undermine with Powerplay 2.0 rules)
- All ~40 Laser & Core/Sub-Surface minerals and metals
- Live HTTPS-only Spansh API integration (`bodies/search`, `stations/search`, `systems/search`)
- Curated r/EliteMiners & EDTools RES-overlap / High-Yield / Double-Overlap Platinum ring survey join
- Hard Fleet Carrier ban for Mining for Merits (FC sales award 0 merits); opt-in only for Mining for Profit
"""

from __future__ import annotations

from datetime import datetime, timezone
import gzip
import json
import math
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

from core.logger import get_logger
from core.version import APP_VERSION

logger = get_logger("EDMiningPlotter")

SPANSH_BODIES_SEARCH_URL = "https://spansh.co.uk/api/bodies/search"
SPANSH_STATIONS_SEARCH_URL = "https://spansh.co.uk/api/stations/search"
SPANSH_SYSTEMS_SEARCH_URL = "https://spansh.co.uk/api/systems/search"

CACHE_TTL_SEC = 180.0
FAILURE_RETRY_SEC = 20.0

POWERPLAY_POWERS: Tuple[str, ...] = (
    "Aisling Duval",
    "Archon Delaine",
    "Arissa Lavigny-Duval",
    "Denton Patreus",
    "Edmund Mahon",
    "Felicia Winters",
    "Jerome Archer",
    "Li Yong-Rui",
    "Nakato Kaine",
    "Pranav Antal",
    "Yuri Grom",
    "Zemina Torval",
)

_POWER_ALIASES: Dict[str, str] = {
    "a. lavigny-duval": "Arissa Lavigny-Duval",
    "a lavigny-duval": "Arissa Lavigny-Duval",
    "ald": "Arissa Lavigny-Duval",
    "lyr": "Li Yong-Rui",
    "aisling": "Aisling Duval",
    "archon": "Archon Delaine",
    "patreus": "Denton Patreus",
    "mahon": "Edmund Mahon",
    "winters": "Felicia Winters",
    "archer": "Jerome Archer",
    "kaine": "Nakato Kaine",
    "antal": "Pranav Antal",
    "grom": "Yuri Grom",
    "torval": "Zemina Torval",
}

PERMANENT_NPC_STATION_TYPES: List[str] = [
    "Coriolis Starport",
    "Orbis Starport",
    "Ocellus Starport",
    "Dodec Starport",
    "Outpost",
    "Asteroid base",
    "Planetary Outpost",
    "Planetary Port",
]

FLEET_CARRIER_STATION_TYPES: List[str] = [
    "Drake-Class Carrier",
    "Fleet Carrier",
]

_CARRIER_TYPE_TOKENS: Tuple[str, ...] = (
    "fleet carrier",
    "fleetcarrier",
    "drake-class carrier",
    "squadron carrier",
    "squadroncarrier",
)

_NON_DOCKABLE_OR_TEMP_TOKENS: Tuple[str, ...] = (
    "mega ship",
    "megaship",
    "rescue ship",
    "rescueship",
)

_CARRIER_CALLSIGN_RE = re.compile(r"\b[A-Z0-9]{3}-[A-Z0-9]{3}\b")

KNOWN_PERMIT_SYSTEMS: frozenset[str] = frozenset({
    "sol",
    "shinrarta dezhra",
    "sirius",
    "alioth",
    "achenar",
    "vega",
    "beta hydri",
    "plx 695",
    "ross 128",
    "exbeur",
    "hors",
    "facece",
    "summerland",
    "jotun",
    "terra mater",
    "van maanen's star",
    "tiliala",
    "nastrond",
    "isinor",
    "crom",
    "hodack",
    "peregrina",
    "luyten 347-14",
    "cd-43 11917",
    "pi mensae",
    "4 sextantis",
    "ltt 198",
    "mingfu",
    "hip 54530",
})

BGS_STATES: Tuple[str, ...] = (
    "Any",
    "Boom",
    "Investment",
    "Civil Liberty",
    "Public Holiday",
    "Expansion",
    "None",
    "Civil Unrest",
    "Bust",
    "Famine",
    "Outbreak",
    "War",
    "Civil War",
    "Election",
    "Pirate Attack",
    "Infrastructure Failure",
    "Drought",
    "Blight",
    "Terrorist Attack",
    "Natural Disaster",
)

# Complete catalog of mineable commodities (matching meritminer.cc / Spansh names)
MINEABLE_COMMODITIES: List[Dict[str, Any]] = [
    # High-value hotspot metals & minerals
    {"name": "Platinum", "abbr": "PLA", "category": "Metals", "has_hotspots": True, "laser_rings": ["Metallic"], "core_rings": ["Metal Rich"], "default_style": "laser"},
    {"name": "Painite", "abbr": "PAI", "category": "Minerals", "has_hotspots": True, "laser_rings": ["Metallic"], "core_rings": ["Metal Rich"], "default_style": "laser"},
    {"name": "Osmium", "abbr": "OSM", "category": "Metals", "has_hotspots": True, "laser_rings": ["Metallic", "Metal Rich"], "core_rings": [], "default_style": "laser"},
    {"name": "Monazite", "abbr": "MON", "category": "Minerals", "has_hotspots": True, "laser_rings": [], "core_rings": ["Rocky", "Metal Rich"], "default_style": "core"},
    {"name": "Musgravite", "abbr": "MUS", "category": "Minerals", "has_hotspots": True, "laser_rings": [], "core_rings": ["Rocky"], "default_style": "core"},
    {"name": "Rhodplumsite", "abbr": "RHO", "category": "Minerals", "has_hotspots": True, "laser_rings": [], "core_rings": ["Metal Rich"], "default_style": "core"},
    {"name": "Serendibite", "abbr": "SER", "category": "Minerals", "has_hotspots": True, "laser_rings": [], "core_rings": ["Metal Rich", "Rocky"], "default_style": "core"},
    {"name": "Benitoite", "abbr": "BEN", "category": "Minerals", "has_hotspots": True, "laser_rings": [], "core_rings": ["Rocky"], "default_style": "core"},
    {"name": "Grandidierite", "abbr": "GRA", "category": "Minerals", "has_hotspots": True, "laser_rings": [], "core_rings": ["Icy"], "default_style": "core"},
    {"name": "Alexandrite", "abbr": "ALE", "category": "Minerals", "has_hotspots": True, "laser_rings": [], "core_rings": ["Icy", "Metal Rich", "Rocky"], "default_style": "core"},
    {"name": "Void Opal", "abbr": "VOP", "category": "Minerals", "has_hotspots": True, "laser_rings": [], "core_rings": ["Icy"], "default_style": "core"},
    {"name": "Low Temperature Diamonds", "abbr": "LTD", "category": "Minerals", "has_hotspots": True, "laser_rings": ["Icy"], "core_rings": ["Icy"], "default_style": "core"},
    {"name": "Bromellite", "abbr": "BRO", "category": "Minerals", "has_hotspots": True, "laser_rings": ["Icy"], "core_rings": ["Icy"], "default_style": "laser"},
    {"name": "Tritium", "abbr": "TRI", "category": "Minerals", "has_hotspots": True, "laser_rings": ["Icy"], "core_rings": ["Icy"], "default_style": "laser"},
    # Non-hotspot minerals
    {"name": "Bauxite", "abbr": "BAU", "category": "Minerals", "has_hotspots": False, "laser_rings": ["Rocky"], "core_rings": [], "default_style": "laser"},
    {"name": "Bertrandite", "abbr": "BRT", "category": "Minerals", "has_hotspots": False, "laser_rings": ["Rocky", "Metallic", "Metal Rich"], "core_rings": [], "default_style": "laser"},
    {"name": "Coltan", "abbr": "CLT", "category": "Minerals", "has_hotspots": False, "laser_rings": ["Rocky", "Metal Rich"], "core_rings": [], "default_style": "laser"},
    {"name": "Cryolite", "abbr": "CRY", "category": "Minerals", "has_hotspots": False, "laser_rings": ["Icy"], "core_rings": [], "default_style": "laser"},
    {"name": "Gallite", "abbr": "GAL", "category": "Minerals", "has_hotspots": False, "laser_rings": ["Rocky", "Metallic"], "core_rings": [], "default_style": "laser"},
    {"name": "Goslarite", "abbr": "GOS", "category": "Minerals", "has_hotspots": False, "laser_rings": ["Icy"], "core_rings": [], "default_style": "laser"},
    {"name": "Indite", "abbr": "IDT", "category": "Minerals", "has_hotspots": False, "laser_rings": ["Rocky", "Metal Rich"], "core_rings": [], "default_style": "laser"},
    {"name": "Jadeite", "abbr": "JAD", "category": "Minerals", "has_hotspots": False, "laser_rings": ["Rocky"], "core_rings": [], "default_style": "laser"},
    {"name": "Lepidolite", "abbr": "LEP", "category": "Minerals", "has_hotspots": False, "laser_rings": ["Rocky"], "core_rings": [], "default_style": "laser"},
    {"name": "Lithium Hydroxide", "abbr": "LHY", "category": "Minerals", "has_hotspots": False, "laser_rings": ["Icy"], "core_rings": [], "default_style": "laser"},
    {"name": "Methane Clathrate", "abbr": "MCL", "category": "Minerals", "has_hotspots": False, "laser_rings": ["Icy"], "core_rings": [], "default_style": "laser"},
    {"name": "Methanol Monohydrate Crystals", "abbr": "MNL", "category": "Minerals", "has_hotspots": False, "laser_rings": ["Icy"], "core_rings": [], "default_style": "laser"},
    {"name": "Moissanite", "abbr": "MOI", "category": "Minerals", "has_hotspots": False, "laser_rings": ["Rocky"], "core_rings": [], "default_style": "laser"},
    {"name": "Pyrophyllite", "abbr": "PYR", "category": "Minerals", "has_hotspots": False, "laser_rings": ["Rocky"], "core_rings": [], "default_style": "laser"},
    {"name": "Rutile", "abbr": "RUT", "category": "Minerals", "has_hotspots": False, "laser_rings": ["Rocky"], "core_rings": [], "default_style": "laser"},
    {"name": "Taaffeite", "abbr": "TAA", "category": "Minerals", "has_hotspots": False, "laser_rings": ["Rocky"], "core_rings": [], "default_style": "laser"},
    {"name": "Uraninite", "abbr": "URN", "category": "Minerals", "has_hotspots": False, "laser_rings": ["Rocky", "Metal Rich"], "core_rings": [], "default_style": "laser"},
    # Non-hotspot metals
    {"name": "Aluminium", "abbr": "ALU", "category": "Metals", "has_hotspots": False, "laser_rings": ["Metallic", "Metal Rich"], "core_rings": [], "default_style": "laser"},
    {"name": "Beryllium", "abbr": "BER", "category": "Metals", "has_hotspots": False, "laser_rings": ["Metallic", "Metal Rich"], "core_rings": [], "default_style": "laser"},
    {"name": "Bismuth", "abbr": "BIS", "category": "Metals", "has_hotspots": False, "laser_rings": ["Metallic", "Metal Rich"], "core_rings": [], "default_style": "laser"},
    {"name": "Cobalt", "abbr": "COB", "category": "Metals", "has_hotspots": False, "laser_rings": ["Metallic", "Metal Rich"], "core_rings": [], "default_style": "laser"},
    {"name": "Copper", "abbr": "COP", "category": "Metals", "has_hotspots": False, "laser_rings": ["Metallic", "Metal Rich"], "core_rings": [], "default_style": "laser"},
    {"name": "Gallium", "abbr": "GLM", "category": "Metals", "has_hotspots": False, "laser_rings": ["Metallic", "Metal Rich"], "core_rings": [], "default_style": "laser"},
    {"name": "Gold", "abbr": "GLD", "category": "Metals", "has_hotspots": False, "laser_rings": ["Metallic"], "core_rings": [], "default_style": "laser"},
    {"name": "Hafnium 178", "abbr": "HAF", "category": "Metals", "has_hotspots": False, "laser_rings": ["Metallic", "Metal Rich"], "core_rings": [], "default_style": "laser"},
    {"name": "Indium", "abbr": "IND", "category": "Metals", "has_hotspots": False, "laser_rings": ["Metallic", "Metal Rich"], "core_rings": [], "default_style": "laser"},
    {"name": "Lanthanum", "abbr": "LAN", "category": "Metals", "has_hotspots": False, "laser_rings": ["Metallic", "Metal Rich"], "core_rings": [], "default_style": "laser"},
    {"name": "Lithium", "abbr": "LIT", "category": "Metals", "has_hotspots": False, "laser_rings": ["Metallic", "Metal Rich"], "core_rings": [], "default_style": "laser"},
    {"name": "Palladium", "abbr": "PAL", "category": "Metals", "has_hotspots": False, "laser_rings": ["Metallic"], "core_rings": [], "default_style": "laser"},
    {"name": "Praseodymium", "abbr": "PRA", "category": "Metals", "has_hotspots": False, "laser_rings": ["Metallic", "Metal Rich"], "core_rings": [], "default_style": "laser"},
    {"name": "Samarium", "abbr": "SAM", "category": "Metals", "has_hotspots": False, "laser_rings": ["Metallic", "Metal Rich"], "core_rings": [], "default_style": "laser"},
    {"name": "Silver", "abbr": "SIL", "category": "Metals", "has_hotspots": False, "laser_rings": ["Metallic", "Metal Rich"], "core_rings": [], "default_style": "laser"},
    {"name": "Tantalum", "abbr": "TAN", "category": "Metals", "has_hotspots": False, "laser_rings": ["Metallic", "Metal Rich"], "core_rings": [], "default_style": "laser"},
    {"name": "Thallium", "abbr": "THA", "category": "Metals", "has_hotspots": False, "laser_rings": ["Metallic", "Metal Rich"], "core_rings": [], "default_style": "laser"},
    {"name": "Thorium", "abbr": "THO", "category": "Metals", "has_hotspots": False, "laser_rings": ["Metallic", "Metal Rich"], "core_rings": [], "default_style": "laser"},
    {"name": "Titanium", "abbr": "TIT", "category": "Metals", "has_hotspots": False, "laser_rings": ["Metallic", "Metal Rich"], "core_rings": [], "default_style": "laser"},
    {"name": "Uranium", "abbr": "URA", "category": "Metals", "has_hotspots": False, "laser_rings": ["Metallic", "Metal Rich"], "core_rings": [], "default_style": "laser"},
]

_COMMODITY_BY_KEY: Dict[str, Dict[str, Any]] = {}
for _c in MINEABLE_COMMODITIES:
    _COMMODITY_BY_KEY[_c["name"].lower()] = _c
    _COMMODITY_BY_KEY[_c["abbr"].lower()] = _c
# Common plural/short aliases
_COMMODITY_BY_KEY["void opals"] = _COMMODITY_BY_KEY["void opal"]
_COMMODITY_BY_KEY["ltds"] = _COMMODITY_BY_KEY["low temperature diamonds"]
_COMMODITY_BY_KEY["ltd"] = _COMMODITY_BY_KEY["low temperature diamonds"]
_COMMODITY_BY_KEY["plat"] = _COMMODITY_BY_KEY["platinum"]
_COMMODITY_BY_KEY["aluminum"] = _COMMODITY_BY_KEY["aluminium"]

HIGH_VALUE_SECONDARY_COMMODITIES: Dict[str, str] = {
    c["name"].lower(): c["abbr"] for c in MINEABLE_COMMODITIES
}

_PAD_RANK: Dict[str, int] = {"ANY": 0, "S": 1, "M": 2, "L": 3}

_VALID_RESERVES: Dict[str, str] = {
    "pristine": "Pristine",
    "major": "Major",
    "common": "Common",
    "low": "Low",
    "depleted": "Depleted",
}

_VALID_RING_TYPES: Dict[str, str] = {
    "metallic": "Metallic",
    "metal rich": "Metal Rich",
    "metal_rich": "Metal Rich",
    "metal-rich": "Metal Rich",
    "rocky": "Rocky",
    "icy": "Icy",
}

_CURATED_SPOTS_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "mining_curated_spots.json")
_CURATED_CACHE: Optional[Dict[Tuple[str, str], Dict[str, Any]]] = None
_CURATED_BY_SYS: Optional[Dict[str, List[Dict[str, Any]]]] = None
_CURATED_LOCK = threading.Lock()


def normalize_power_name(raw: Any) -> str:
    s = str(raw or "").strip()
    if not s or s.lower() in ("any", "none", "all"):
        return ""
    low = s.lower()
    if low in _POWER_ALIASES:
        return _POWER_ALIASES[low]
    for p in POWERPLAY_POWERS:
        if p.lower() == low:
            return p
    for p in POWERPLAY_POWERS:
        if low in p.lower():
            return p
    return s


def resolve_commodity(raw: Any) -> Dict[str, Any]:
    s = str(raw or "Platinum").strip()
    low = s.lower()
    if low in _COMMODITY_BY_KEY:
        return _COMMODITY_BY_KEY[low]
    for k, v in _COMMODITY_BY_KEY.items():
        if low and low in k:
            return v
    return _COMMODITY_BY_KEY["platinum"]


def normalize_ring_key(system_name: str, ring_name: str) -> str:
    r = str(ring_name or "").strip()
    s = str(system_name or "").strip()
    if s and r.lower().startswith(s.lower()):
        r = r[len(s):].strip()
    r = re.sub(r"\bring\b", " ", r, flags=re.I)
    r = re.sub(r"\s+", "", r).lower()
    return r


def format_short_ring_name(system_name: str, ring_name: str) -> str:
    r = str(ring_name or "").strip()
    s = str(system_name or "").strip()
    if s and r.lower().startswith(s.lower()):
        trimmed = r[len(s):].strip()
        if trimmed:
            return trimmed
    return r


def load_curated_spots(path: Optional[str] = None) -> Dict[Tuple[str, str], Dict[str, Any]]:
    """Loads & caches the bundled r/EliteMiners & EDTools curated Platinum ring survey."""
    global _CURATED_CACHE, _CURATED_BY_SYS
    if path is None and _CURATED_CACHE is not None:
        return _CURATED_CACHE

    target_path = path or _CURATED_SPOTS_PATH
    by_key: Dict[Tuple[str, str], Dict[str, Any]] = {}
    by_sys: Dict[str, List[Dict[str, Any]]] = {}
    try:
        with open(target_path, "r", encoding="utf-8") as fh:
            payload = json.load(fh)
        spots = payload.get("spots") if isinstance(payload, dict) else []
        if isinstance(spots, list):
            for sp in spots:
                if not isinstance(sp, dict):
                    continue
                sys_n = str(sp.get("system") or "").strip()
                ring_n = str(sp.get("ring") or "").strip()
                if not sys_n or not ring_n:
                    continue
                key = (sys_n.lower(), normalize_ring_key(sys_n, ring_n))
                by_key[key] = sp
                by_sys.setdefault(sys_n.lower(), []).append(sp)
    except Exception as exc:
        logger.debug("Curated mining spots load skipped (%s): %s", target_path, exc)

    if path is None:
        with _CURATED_LOCK:
            _CURATED_CACHE = by_key
            _CURATED_BY_SYS = by_sys
    return by_key


def get_curated_spots_by_system() -> Dict[str, List[Dict[str, Any]]]:
    if _CURATED_BY_SYS is None:
        load_curated_spots()
    return _CURATED_BY_SYS or {}


def _format_curated_badge(curated: Optional[Dict[str, Any]]) -> str:
    if not curated:
        return ""
    parts: List[str] = []
    if curated.get("has_res_overlap") and curated.get("res_type"):
        parts.append(str(curated["res_type"]))
    if curated.get("is_overlap") and curated.get("overlap_label"):
        parts.append(str(curated["overlap_label"]))
    if curated.get("is_high_yield") and curated.get("avg_yield_pct") is not None:
        parts.append(f"High-Yield {float(curated['avg_yield_pct']):.1f}%")
    elif curated.get("avg_yield_pct") is not None:
        parts.append(f"{float(curated['avg_yield_pct']):.1f}% Pt")
    return " · ".join(parts)


def _allowed_ring_types(
    commodity: Dict[str, Any],
    mining_style: str = "auto",
    ring_type_filter: str = "hotspots",
) -> Set[str]:
    style = str(mining_style or "auto").strip().lower()
    if style not in ("laser", "core", "all"):
        style = str(commodity.get("default_style") or "laser").lower()

    laser_set = set(commodity.get("laser_rings") or [])
    core_set = set(commodity.get("core_rings") or [])

    if style == "laser":
        allowed = laser_set if laser_set else core_set
    elif style == "core":
        allowed = core_set if core_set else laser_set
    else:
        allowed = laser_set | core_set

    if not allowed:
        allowed = {"Metallic", "Metal Rich", "Rocky", "Icy"}

    rt_low = str(ring_type_filter or "").strip().lower()
    if rt_low in _VALID_RING_TYPES:
        explicit = _VALID_RING_TYPES[rt_low]
        # Respect explicit user override if they deliberately picked a ring type
        return {explicit}

    return allowed


def _is_carrier_station(station: Dict[str, Any]) -> bool:
    st_type = str(station.get("type") or "").strip().lower()
    st_name = str(station.get("name") or "").strip()
    if any(tok in st_type for tok in _CARRIER_TYPE_TOKENS):
        return True
    if "carrier" in st_type:
        return True
    if _CARRIER_CALLSIGN_RE.search(st_name.upper()) and ("carrier" in st_type or not st_type):
        return True
    return False


def _is_temp_non_npc_vessel(station: Dict[str, Any]) -> bool:
    st_type = str(station.get("type") or "").strip().lower()
    return any(tok in st_type for tok in _NON_DOCKABLE_OR_TEMP_TOKENS)


def _station_pad_size(station: Dict[str, Any]) -> str:
    if station.get("has_large_pad") is True or int(station.get("large_pads") or 0) > 0:
        return "L"
    if int(station.get("medium_pads") or 0) > 0:
        return "M"
    if int(station.get("small_pads") or 0) > 0:
        return "S"
    st_type = str(station.get("type") or "").strip().lower()
    if any(k in st_type for k in ("coriolis", "orbis", "ocellus", "dodec", "asteroid", "carrier", "planetary port")):
        return "L"
    if "outpost" in st_type:
        return "M"
    return "M"


def _parse_iso_ts(raw: Any) -> Optional[datetime]:
    s = str(raw or "").strip()
    if not s:
        return None
    norm = s.replace("Z", "+00:00").replace(" ", "T")
    try:
        dt = datetime.fromisoformat(norm)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except ValueError:
        return None


def _format_age_label(age_hours: Optional[float]) -> str:
    if age_hours is None:
        return "Unknown"
    if age_hours < 1.0:
        mins = max(1, int(round(age_hours * 60.0)))
        return f"{mins}m ago"
    if age_hours < 48.0:
        return f"{age_hours:.1f}h ago" if age_hours < 10.0 else f"{int(round(age_hours))}h ago"
    days = age_hours / 24.0
    return f"{days:.1f}d ago"


def _dist_3d(
    a: Tuple[Optional[float], Optional[float], Optional[float]],
    b: Tuple[Optional[float], Optional[float], Optional[float]],
) -> Optional[float]:
    if any(v is None for v in a) or any(v is None for v in b):
        return None
    dx = float(a[0]) - float(b[0])  # type: ignore[arg-type]
    dy = float(a[1]) - float(b[1])  # type: ignore[arg-type]
    dz = float(a[2]) - float(b[2])  # type: ignore[arg-type]
    return math.sqrt(dx * dx + dy * dy + dz * dz)


def _coords_from_obj(obj: Dict[str, Any]) -> Tuple[Optional[float], Optional[float], Optional[float]]:
    x = obj.get("system_x") if obj.get("system_x") is not None else obj.get("x")
    y = obj.get("system_y") if obj.get("system_y") is not None else obj.get("y")
    z = obj.get("system_z") if obj.get("system_z") is not None else obj.get("z")
    try:
        if x is not None and y is not None and z is not None:
            return float(x), float(y), float(z)
    except (TypeError, ValueError):
        pass
    return None, None, None


def _extract_market_entry(station: Dict[str, Any], mineral_name: str) -> Tuple[Optional[Dict[str, Any]], List[Dict[str, Any]]]:
    target_low = mineral_name.lower()
    target_row: Optional[Dict[str, Any]] = None
    others: List[Dict[str, Any]] = []
    market = station.get("market") or []
    if not isinstance(market, list):
        return None, []
    for item in market:
        if not isinstance(item, dict):
            continue
        comm = str(item.get("commodity") or item.get("name") or "").strip()
        if not comm:
            continue
        comm_low = comm.lower()
        sell_p = int(item.get("sell_price") or 0)
        dem = int(item.get("demand") or 0)
        if comm_low == target_low:
            target_row = {"name": comm, "sell_price": sell_p, "demand": dem}
        elif comm_low in HIGH_VALUE_SECONDARY_COMMODITIES and sell_p > 0 and dem > 0:
            others.append({
                "name": comm,
                "abbr": HIGH_VALUE_SECONDARY_COMMODITIES[comm_low],
                "sell_price": sell_p,
                "demand": dem,
            })
    others.sort(key=lambda r: (-int(r["sell_price"]), -int(r["demand"])))
    return target_row, others[:5]


def _default_spansh_post(url: str, payload: Dict[str, Any], timeout_sec: float = 15.0) -> Tuple[int, Dict[str, Any]]:
    """HTTPS-only POST helper strictly scoped to spansh.co.uk."""
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme != "https" or (parsed.hostname or "").lower() not in ("spansh.co.uk", "www.spansh.co.uk"):
        raise ValueError(f"Blocked non-Spansh HTTPS URL: {url}")
    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json",
            "Accept-Encoding": "gzip",
            "User-Agent": f"Soleneth/{APP_VERSION} (EDMiningPlotter)",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=max(2.0, min(30.0, float(timeout_sec)))) as resp:
            raw_bytes = resp.read(50_000_000)
            enc = str(resp.headers.get("Content-Encoding") or "").lower()
            if "gzip" in enc:
                raw_bytes = gzip.decompress(raw_bytes)
            raw = raw_bytes.decode("utf-8", errors="replace").strip()
            return int(getattr(resp, "status", 200)), (json.loads(raw) if raw else {})
    except urllib.error.HTTPError as err:
        raw_err = ""
        try:
            raw_err = err.read(200_000).decode("utf-8", errors="replace").strip()
        except Exception:
            pass
        try:
            err_json = json.loads(raw_err) if raw_err else {"error": str(err)}
        except Exception:
            err_json = {"error": raw_err or str(err)}
        return int(err.code), err_json


def _is_permit_system(obj: Dict[str, Any], system_name: str) -> bool:
    if obj.get("needs_permit") or obj.get("system_needs_permit"):
        return True
    return str(system_name or "").strip().lower() in KNOWN_PERMIT_SYSTEMS


def _ring_rank_key(ring: Dict[str, Any]) -> Tuple[int, int, int, int, float, float]:
    res_priority = {"HazRES": 4, "HighRES": 3, "RES": 2, "LowRES": 1}.get(str(ring.get("res_type") or ""), 0)
    has_ovr = 1 if ring.get("is_overlap") else 0
    is_hy = 1 if ring.get("is_high_yield") else 0
    yield_pct = float(ring.get("avg_yield_pct") or 0.0)
    hs_cnt = int(ring.get("hotspot_count") or 0)
    ls = float(ring.get("distance_ls") if ring.get("distance_ls") is not None else 9e9)
    return (-res_priority, -has_ovr, -is_hy, -hs_cnt, -yield_pct, ls)


def build_mining_route_snapshot(
    candidate: Dict[str, Any],
    *,
    start_system: str = "",
    cargo_capacity: int = 0,
) -> Dict[str, Any]:
    """Normalizes a search candidate dict into a 2-hop Mining Route dict for ElitePlotterManager."""
    c = candidate if isinstance(candidate, dict) else {}
    ring = c.get("primary_ring") if isinstance(c.get("primary_ring"), dict) else {}
    mine_sys = str(c.get("mine_system") or "").strip()
    sell_sys = str(c.get("sell_system") or mine_sys).strip()
    sell_stn = str(c.get("sell_station") or "").strip()
    ring_name = str(ring.get("ring_name") or ring.get("body_name") or "").strip()
    short_ring = str(ring.get("short_ring_name") or format_short_ring_name(mine_sys, ring_name)).strip()

    mine_dist_ly = float(c.get("mine_distance_ly") or 0.0)
    sell_leg_ly = float(c.get("sell_leg_ly") or 0.0)
    total_ly = round(mine_dist_ly + sell_leg_ly, 2)

    mining_mode = str(c.get("mining_mode") or "merits").strip().lower()
    merit_goal = str(c.get("merit_goal") or ("reinforce" if mining_mode == "merits" else "")).strip().lower()
    mineral = str(c.get("mineral") or "Platinum").strip()
    mining_style = str(c.get("mining_style") or "laser").strip().lower()
    sell_price = int(c.get("sell_price") or 0)
    demand = int(c.get("demand") or 0)
    est_profit = int(c.get("est_cargo_profit") or (sell_price * max(0, int(cargo_capacity))))

    curated_badge = str(ring.get("curated_badge") or "").strip()
    hops = [
        {
            "index": 1,
            "role": "mine",
            "system": mine_sys,
            "station": "",
            "body": ring_name,
            "short_body": short_ring,
            "status": "current",
            "mineral": mineral,
            "mining_style": mining_style,
            "ring_type": str(ring.get("ring_type") or ""),
            "reserve_level": str(ring.get("reserve_level") or ""),
            "hotspot_count": int(ring.get("hotspot_count") or 0),
            "all_signals": list(ring.get("all_signals") or []),
            "curated_badge": curated_badge,
            "has_res_overlap": bool(ring.get("has_res_overlap")),
            "res_type": str(ring.get("res_type") or ""),
            "res_detail": str(ring.get("res_detail") or ""),
            "is_high_yield": bool(ring.get("is_high_yield")),
            "avg_yield_pct": ring.get("avg_yield_pct"),
            "distance_ls": ring.get("distance_ls"),
            "distance_ly": round(mine_dist_ly, 2),
            "remaining_ly": total_ly,
            "power": str(c.get("mine_power") or ""),
            "power_state": str(c.get("mine_power_state") or ""),
            "is_final_destination": False,
        },
        {
            "index": 2,
            "role": "sell",
            "system": sell_sys,
            "station": sell_stn,
            "body": "",
            "short_body": "",
            "status": "pending",
            "mineral": mineral,
            "pad_size": str(c.get("sell_pad_size") or "M"),
            "station_type": str(c.get("sell_station_type") or ""),
            "is_carrier": bool(c.get("sell_is_carrier")),
            "sell_price": sell_price,
            "demand": demand,
            "bulk_tax_warning": bool(c.get("bulk_tax_warning")),
            "market_age_label": str(c.get("market_age_label") or ""),
            "market_updated_at": str(c.get("market_updated_at") or ""),
            "other_commodities": list(c.get("other_commodities") or []),
            "distance_ls": c.get("sell_distance_ls"),
            "distance_ly": round(sell_leg_ly, 2),
            "remaining_ly": 0.0,
            "laden_jumps": c.get("laden_jumps"),
            "power": str(c.get("sell_power") or ""),
            "power_state": str(c.get("sell_power_state") or ""),
            "bgs_state": str(c.get("sell_bgs_state") or ""),
            "is_final_destination": True,
        },
    ]

    return {
        "route_type": "mining",
        "mining_mode": mining_mode,
        "merit_goal": merit_goal,
        "mineral": mineral,
        "mining_style": mining_style,
        "power": str(c.get("your_power") or c.get("mine_power") or ""),
        "opposing_power": str(c.get("opposing_power") or ""),
        "start_system": str(start_system or mine_sys).strip(),
        "mine_system": mine_sys,
        "destination_system": sell_sys,
        "sell_station": sell_stn,
        "total_hops": len(hops),
        "total_jumps": 1 + (int(c["laden_jumps"]) if isinstance(c.get("laden_jumps"), int) and c["laden_jumps"] > 0 else (1 if sell_sys.lower() != mine_sys.lower() else 0)),
        "total_distance_ly": total_ly,
        "remaining_ly": total_ly,
        "sell_price": sell_price,
        "demand": demand,
        "est_cargo_profit": est_profit,
        "curated_badge": curated_badge,
        "hops": hops,
    }


class MiningPlotter:
    """Thread-safe live Spansh mining route finder with curated RES/High-Yield Platinum enrichment."""

    def __init__(
        self,
        http_fn: Optional[Callable[[str, Dict[str, Any]], Tuple[int, Dict[str, Any]]]] = None,
        curated_path: Optional[str] = None,
        cache_ttl_sec: float = CACHE_TTL_SEC,
        now_fn: Optional[Callable[[], datetime]] = None,
    ) -> None:
        self._http_fn = http_fn or _default_spansh_post
        self._curated_path = curated_path
        self._cache_ttl = max(5.0, float(cache_ttl_sec))
        self._now_fn = now_fn or (lambda: datetime.now(timezone.utc))
        self._lock = threading.RLock()
        self._cache: Dict[str, Tuple[float, Dict[str, Any]]] = {}

    def _get_curated_lookup(self) -> Dict[Tuple[str, str], Dict[str, Any]]:
        return load_curated_spots(self._curated_path)

    def _post_spansh(self, url: str, payload: Dict[str, Any]) -> Tuple[Optional[Dict[str, Any]], str]:
        try:
            status, data = self._http_fn(url, payload)
        except Exception as exc:
            logger.warning("Spansh mining query failed (%s): %s", url, exc)
            return None, f"Spansh request failed: {exc}"
        if not (200 <= int(status) < 300):
            err_msg = ""
            if isinstance(data, dict):
                err_msg = str(data.get("error") or data.get("message") or "")
            return None, f"Spansh HTTP {status}" + (f": {err_msg}" if err_msg else "")
        return data if isinstance(data, dict) else {}, ""

    def _build_bodies_payload(
        self,
        *,
        reference_system: str,
        commodity: Dict[str, Any],
        mining_mode: str,
        merit_goal: str,
        your_power: str,
        opposing_power: str,
        ring_type: str,
        reserve_level: str,
        size: int = 200,
    ) -> Dict[str, Any]:
        filters: Dict[str, Any] = {}
        rt_low = str(ring_type or "hotspots").strip().lower()
        if commodity.get("has_hotspots") and rt_low != "without_hotspots":
            filters["ring_signals"] = [
                {"name": commodity["name"], "count": {"comparison": "<=>", "value": [1, 99]}}
            ]
        res_norm = _VALID_RESERVES.get(str(reserve_level or "").strip().lower())
        if res_norm:
            filters["reserve_level"] = {"value": [res_norm]}

        if mining_mode == "merits":
            if merit_goal == "reinforce":
                filters["system_controlling_power"] = {"value": [your_power]}
                filters["system_power_state"] = {"value": ["Exploited", "Fortified", "Stronghold"]}
            elif merit_goal == "acquire":
                filters["system_controlling_power"] = {"value": [your_power]}
                filters["system_power_state"] = {"value": ["Fortified", "Stronghold"]}
            elif merit_goal == "undermine":
                filters["system_power_state"] = {"value": ["Exploited", "Fortified", "Stronghold"]}
                if opposing_power:
                    filters["system_controlling_power"] = {"value": [opposing_power]}

        return {
            "filters": filters,
            "sort": [{"distance": {"direction": "asc"}}],
            "size": max(10, min(500, int(size))),
            "page": 0,
            "reference_system": reference_system,
        }

    def _build_stations_payload(
        self,
        *,
        reference_system: str,
        commodity: Dict[str, Any],
        mining_mode: str,
        merit_goal: str,
        your_power: str,
        opposing_power: str,
        min_pad: str,
        min_demand: int,
        max_demand: int,
        max_ls: int,
        include_fleet_carriers: bool,
        system_names: Optional[List[str]] = None,
        size: int = 150,
    ) -> Dict[str, Any]:
        # Hard rule: Fleet Carriers are NEVER allowed in Mining for Merits.
        effective_allow_fc = bool(include_fleet_carriers) if mining_mode == "profit" else False
        filters: Dict[str, Any] = {
            "market": [
                {
                    "name": commodity["name"],
                    "sell_price": {"comparison": "<=>", "value": [1, 99999999]},
                    "demand": {"comparison": "<=>", "value": [max(0, int(min_demand)), max(max(0, int(min_demand)), int(max_demand))]},
                }
            ],
            "has_market": {"value": True},
        }
        if system_names:
            filters["system_name"] = {"value": list(system_names)}
        if not effective_allow_fc:
            filters["type"] = {"value": list(PERMANENT_NPC_STATION_TYPES)}

        if min_pad == "L":
            filters["has_large_pad"] = {"value": True}

        if max_ls and max_ls > 0:
            filters["distance_to_arrival"] = {"comparison": "<=>", "value": [0, int(max_ls)]}

        if mining_mode == "merits":
            if merit_goal == "reinforce":
                filters["system_controlling_power"] = {"value": [your_power]}
                filters["system_power_state"] = {"value": ["Exploited", "Fortified", "Stronghold"]}
            elif merit_goal == "acquire":
                filters["system_power_state"] = {"value": ["Unoccupied"]}
                filters["system_power"] = {"value": [your_power]}
            elif merit_goal == "undermine":
                filters["system_power_state"] = {"value": ["Exploited", "Fortified", "Stronghold"]}
                if opposing_power:
                    filters["system_controlling_power"] = {"value": [opposing_power]}

        return {
            "filters": filters,
            "sort": [{"distance": {"direction": "asc"}}],
            "size": max(10, min(500, int(size))),
            "page": 0,
            "reference_system": reference_system,
        }

    def _extract_rings_by_system(
        self,
        bodies: List[Dict[str, Any]],
        *,
        commodity: Dict[str, Any],
        mining_style: str,
        ring_type: str,
        reserve_level: str,
        mining_mode: str,
        merit_goal: str,
        your_power: str,
        opposing_power: str,
        max_dist_ly: float,
        max_ls: int,
        exclude_permit: bool,
        curated_filter: str,
    ) -> Dict[str, Dict[str, Any]]:
        allowed_types = _allowed_ring_types(commodity, mining_style=mining_style, ring_type_filter=ring_type)
        allowed_types_low = {t.lower() for t in allowed_types}
        rt_low = str(ring_type or "hotspots").strip().lower()
        res_req = _VALID_RESERVES.get(str(reserve_level or "").strip().lower(), "")
        need_hotspot = bool(commodity.get("has_hotspots")) and rt_low not in ("without_hotspots", "all")
        if rt_low == "without_hotspots":
            need_hotspot = False

        curated_lookup = self._get_curated_lookup()
        comm_name_low = commodity["name"].lower()
        yp_low = your_power.lower()
        op_low = opposing_power.lower()

        systems: Dict[str, Dict[str, Any]] = {}
        for body in bodies:
            if not isinstance(body, dict):
                continue
            sys_name = str(body.get("system_name") or "").strip()
            if not sys_name:
                continue
            dist_ly = float(body.get("distance") or 0.0)
            if max_dist_ly > 0 and dist_ly > max_dist_ly:
                continue

            if exclude_permit and _is_permit_system(body, sys_name):
                continue

            b_power = str(body.get("system_controlling_power") or "").strip()
            b_state = str(body.get("system_power_state") or "").strip()
            b_powers_raw = body.get("system_power") or body.get("powers") or []
            b_powers = [str(p).strip() for p in b_powers_raw if str(p or "").strip()] if isinstance(b_powers_raw, list) else []

            if mining_mode == "merits":
                if merit_goal == "reinforce":
                    if b_power.lower() != yp_low:
                        continue
                    if b_state not in ("Exploited", "Fortified", "Stronghold"):
                        continue
                elif merit_goal == "acquire":
                    if b_power.lower() != yp_low:
                        continue
                    if b_state not in ("Fortified", "Stronghold"):
                        continue
                elif merit_goal == "undermine":
                    if not b_power or b_power.lower() == yp_low:
                        continue
                    if op_low and b_power.lower() != op_low:
                        continue
                    if b_state not in ("Exploited", "Fortified", "Stronghold"):
                        continue

            body_reserve = str(body.get("reserve_level") or "").strip()
            if res_req and body_reserve.lower() != res_req.lower():
                continue

            body_ls_raw = body.get("distance_to_arrival")
            body_ls = float(body_ls_raw) if isinstance(body_ls_raw, (int, float)) else None
            if max_ls > 0 and body_ls is not None and body_ls > max_ls:
                continue

            body_name = str(body.get("name") or "").strip()
            rings_list = body.get("rings") or []
            if not isinstance(rings_list, list):
                continue

            for rg in rings_list:
                if not isinstance(rg, dict):
                    continue
                rg_type = str(rg.get("type") or "").strip()
                if rg_type.lower() not in allowed_types_low:
                    continue

                raw_sigs = rg.get("signals") or []
                hs_count = 0
                all_sigs: List[Dict[str, Any]] = []
                if isinstance(raw_sigs, list):
                    for sig in raw_sigs:
                        if not isinstance(sig, dict):
                            continue
                        sn = str(sig.get("name") or "").strip()
                        sc = int(sig.get("count") or 0)
                        if sn and sc > 0:
                            all_sigs.append({"name": sn, "count": sc})
                            if sn.lower() == comm_name_low:
                                hs_count += sc

                if need_hotspot and hs_count <= 0:
                    continue
                if rt_low == "without_hotspots" and hs_count > 0:
                    continue

                rg_name = str(rg.get("name") or body_name).strip()
                short_rg = format_short_ring_name(sys_name, rg_name)
                cur_key = (sys_name.lower(), normalize_ring_key(sys_name, rg_name))
                curated = curated_lookup.get(cur_key) if comm_name_low == "platinum" else None

                has_res = bool(curated and curated.get("has_res_overlap"))
                is_hy = bool(curated and curated.get("is_high_yield"))
                is_ovr = bool(curated and curated.get("is_overlap"))

                if curated_filter == "res_overlap" and not has_res:
                    continue
                if curated_filter == "high_yield" and not (is_hy or is_ovr):
                    continue

                ring_ls = body_ls
                if ring_ls is None and curated and curated.get("distance_ls") is not None:
                    ring_ls = float(curated["distance_ls"])

                ring_rec = {
                    "body_name": body_name,
                    "ring_name": rg_name,
                    "short_ring_name": short_rg,
                    "ring_type": rg_type,
                    "reserve_level": body_reserve,
                    "hotspot_count": hs_count,
                    "all_signals": all_sigs[:8],
                    "distance_ls": round(ring_ls, 1) if ring_ls is not None else None,
                    "has_res_overlap": has_res,
                    "res_type": str(curated.get("res_type") or "") if curated else "",
                    "res_detail": str(curated.get("res_detail") or "") if curated else "",
                    "is_high_yield": is_hy,
                    "avg_yield_pct": curated.get("avg_yield_pct") if curated else None,
                    "is_overlap": is_ovr,
                    "overlap_label": str(curated.get("overlap_label") or "") if curated else "",
                    "mapped": bool(curated and curated.get("mapped")),
                    "curated_badge": _format_curated_badge(curated),
                }

                sys_key = sys_name.lower()
                bucket = systems.get(sys_key)
                if bucket is None:
                    systems[sys_key] = {
                        "system_name": sys_name,
                        "distance_ly": round(dist_ly, 2),
                        "coords": _coords_from_obj(body),
                        "power": b_power,
                        "power_state": b_state,
                        "powers": b_powers,
                        "needs_permit": _is_permit_system(body, sys_name),
                        "rings": [ring_rec],
                    }
                else:
                    if not any(r["ring_name"].lower() == ring_rec["ring_name"].lower() for r in bucket["rings"]):
                        bucket["rings"].append(ring_rec)

        for bucket in systems.values():
            bucket["rings"].sort(key=_ring_rank_key)
        return systems

    def _extract_stations(
        self,
        raw_stations: List[Dict[str, Any]],
        *,
        commodity: Dict[str, Any],
        mining_mode: str,
        merit_goal: str,
        your_power: str,
        opposing_power: str,
        min_pad: str,
        min_demand: int,
        max_demand: int,
        max_age_hours: Optional[float],
        max_ls: int,
        bgs_state: str,
        exclude_permit: bool,
        include_fleet_carriers: bool,
        max_dist_ly: float,
    ) -> List[Dict[str, Any]]:
        effective_allow_fc = bool(include_fleet_carriers) if mining_mode == "profit" else False
        min_pad_rank = _PAD_RANK.get(str(min_pad or "ANY").strip().upper(), 0)
        bgs_req = str(bgs_state or "Any").strip().lower()
        now_dt = self._now_fn()
        yp_low = your_power.lower()
        op_low = opposing_power.lower()

        out: List[Dict[str, Any]] = []
        for st in raw_stations:
            if not isinstance(st, dict):
                continue
            if _is_temp_non_npc_vessel(st):
                continue
            is_fc = _is_carrier_station(st)
            if is_fc and not effective_allow_fc:
                continue

            sys_name = str(st.get("system_name") or "").strip()
            st_name = str(st.get("name") or "").strip()
            if not sys_name or not st_name:
                continue

            dist_ly = float(st.get("distance") or 0.0)
            if max_dist_ly > 0 and dist_ly > max_dist_ly:
                continue

            if exclude_permit and _is_permit_system(st, sys_name):
                continue

            st_pad = _station_pad_size(st)
            if _PAD_RANK.get(st_pad, 0) < min_pad_rank:
                continue

            st_ls_raw = st.get("distance_to_arrival")
            st_ls = float(st_ls_raw) if isinstance(st_ls_raw, (int, float)) else None
            if max_ls > 0 and st_ls is not None and st_ls > max_ls:
                continue

            s_power = str(st.get("system_controlling_power") or "").strip()
            s_state = str(st.get("system_power_state") or "").strip()
            s_powers_raw = st.get("system_power") or st.get("powers") or []
            s_powers = [str(p).strip() for p in s_powers_raw if str(p or "").strip()] if isinstance(s_powers_raw, list) else []

            if mining_mode == "merits":
                if merit_goal == "reinforce":
                    if s_power.lower() != yp_low:
                        continue
                    if s_state not in ("Exploited", "Fortified", "Stronghold"):
                        continue
                elif merit_goal == "acquire":
                    if s_state != "Unoccupied":
                        continue
                    if s_powers and yp_low not in [p.lower() for p in s_powers]:
                        continue
                elif merit_goal == "undermine":
                    if not s_power or s_power.lower() == yp_low:
                        continue
                    if op_low and s_power.lower() != op_low:
                        continue
                    if s_state not in ("Exploited", "Fortified", "Stronghold"):
                        continue

            st_bgs = str(st.get("controlling_minor_faction_state") or st.get("state") or "").strip()
            if bgs_req and bgs_req != "any" and st_bgs.lower() != bgs_req:
                continue

            mkt_entry, other_comms = _extract_market_entry(st, commodity["name"])
            if mkt_entry is None:
                continue
            sell_price = int(mkt_entry["sell_price"])
            demand = int(mkt_entry["demand"])
            if sell_price <= 0:
                continue
            if demand < min_demand or demand > max_demand:
                continue

            upd_raw = str(st.get("market_updated_at") or st.get("updated_at") or "").strip()
            upd_dt = _parse_iso_ts(upd_raw)
            age_hrs: Optional[float] = None
            if upd_dt is not None:
                age_hrs = max(0.0, (now_dt - upd_dt).total_seconds() / 3600.0)
                if max_age_hours is not None and max_age_hours > 0 and age_hrs > max_age_hours:
                    continue

            out.append({
                "system_name": sys_name,
                "station_name": st_name,
                "station_type": str(st.get("type") or "Station").strip(),
                "is_carrier": is_fc,
                "pad_size": st_pad,
                "distance_ls": round(st_ls, 1) if st_ls is not None else None,
                "distance_ly": round(dist_ly, 2),
                "coords": _coords_from_obj(st),
                "sell_price": sell_price,
                "demand": demand,
                "market_updated_at": upd_raw,
                "market_age_hours": round(age_hrs, 2) if age_hrs is not None else None,
                "market_age_label": _format_age_label(age_hrs),
                "other_commodities": other_comms,
                "power": s_power,
                "power_state": s_state,
                "powers": s_powers,
                "bgs_state": st_bgs,
                "needs_permit": _is_permit_system(st, sys_name),
            })

        return out

    def _build_candidate(
        self,
        *,
        mine_sys: Dict[str, Any],
        sell_stn: Dict[str, Any],
        mining_mode: str,
        merit_goal: str,
        your_power: str,
        opposing_power: str,
        commodity: Dict[str, Any],
        mining_style: str,
        sell_leg_ly: float,
        laden_jump_range_ly: float,
        cargo_capacity: int,
    ) -> Dict[str, Any]:
        primary = mine_sys["rings"][0]
        sell_price = int(sell_stn["sell_price"])
        demand = int(sell_stn["demand"])
        cap = max(0, int(cargo_capacity or 0))
        bulk_warn = bool(cap > 0 and demand < cap * 4)
        est_cargo_profit = sell_price * cap if cap > 0 else 0
        laden_jumps: Optional[int] = None
        if sell_leg_ly <= 0.01:
            laden_jumps = 0
        elif laden_jump_range_ly and laden_jump_range_ly > 0:
            laden_jumps = max(1, int(math.ceil(sell_leg_ly / float(laden_jump_range_ly))))

        # Composite score balancing sell price, curated yield/RES bonus, bulk tax safety, and distance
        bonus = 0.0
        if primary.get("has_res_overlap"):
            bonus += {"HazRES": 35000.0, "HighRES": 25000.0, "RES": 15000.0, "LowRES": 8000.0}.get(primary.get("res_type", ""), 10000.0)
        if primary.get("is_overlap"):
            bonus += 22000.0
        if primary.get("is_high_yield"):
            bonus += 15000.0
        dist_penalty = float(mine_sys["distance_ly"]) * 120.0 + float(sell_leg_ly) * 600.0
        tax_penalty = 40000.0 if bulk_warn else 0.0
        score = round(float(sell_price) + bonus - dist_penalty - tax_penalty, 1)

        cid = f"{mine_sys['system_name']}|{primary['short_ring_name']}|{sell_stn['system_name']}|{sell_stn['station_name']}"
        return {
            "id": cid,
            "mining_mode": mining_mode,
            "merit_goal": merit_goal if mining_mode == "merits" else "",
            "your_power": your_power if mining_mode == "merits" else "",
            "opposing_power": opposing_power if (mining_mode == "merits" and merit_goal == "undermine") else "",
            "mineral": commodity["name"],
            "mineral_abbr": commodity["abbr"],
            "mining_style": mining_style,
            "mine_system": mine_sys["system_name"],
            "mine_distance_ly": mine_sys["distance_ly"],
            "mine_power": mine_sys["power"],
            "mine_power_state": mine_sys["power_state"],
            "mine_powers": list(mine_sys["powers"]),
            "mine_needs_permit": bool(mine_sys["needs_permit"]),
            "primary_ring": primary,
            "rings": mine_sys["rings"][:6],
            "sell_system": sell_stn["system_name"],
            "sell_station": sell_stn["station_name"],
            "sell_station_type": sell_stn["station_type"],
            "sell_is_carrier": bool(sell_stn["is_carrier"]),
            "sell_pad_size": sell_stn["pad_size"],
            "sell_distance_ls": sell_stn["distance_ls"],
            "sell_distance_ly": sell_stn["distance_ly"],
            "sell_leg_ly": round(sell_leg_ly, 2),
            "laden_jumps": laden_jumps,
            "sell_price": sell_price,
            "demand": demand,
            "market_updated_at": sell_stn["market_updated_at"],
            "market_age_hours": sell_stn["market_age_hours"],
            "market_age_label": sell_stn["market_age_label"],
            "bulk_tax_warning": bulk_warn,
            "est_cargo_profit": est_cargo_profit,
            "other_commodities": list(sell_stn["other_commodities"]),
            "sell_power": sell_stn["power"],
            "sell_power_state": sell_stn["power_state"],
            "sell_powers": list(sell_stn["powers"]),
            "sell_bgs_state": sell_stn["bgs_state"],
            "sell_needs_permit": bool(sell_stn["needs_permit"]),
            "score": score,
        }

    def search_spots(
        self,
        reference_system: str,
        *,
        mining_mode: str = "merits",
        merit_goal: str = "reinforce",
        your_power: str = "",
        opposing_power: str = "Any",
        mineral: str = "Platinum",
        mining_style: str = "auto",
        ring_type: str = "hotspots",
        reserve_level: str = "all",
        radius_ly: float = 200.0,
        max_sell_ly: float = 80.0,
        min_pad: str = "M",
        min_demand: int = 0,
        max_demand: int = 90000,
        max_age_hours: Optional[float] = 48.0,
        max_ls: int = 0,
        bgs_state: str = "Any",
        exclude_permit: bool = True,
        curated_filter: str = "all",
        include_fleet_carriers: bool = False,
        laden_jump_range_ly: float = 0.0,
        cargo_capacity: int = 0,
        max_results: int = 30,
        sort_by: str = "best",
        bypass_cache: bool = False,
    ) -> Dict[str, Any]:
        ref_sys = str(reference_system or "").strip()
        if not ref_sys:
            return {"success": False, "error": "Reference star system is required."}

        mode = str(mining_mode or "merits").strip().lower()
        if mode not in ("merits", "profit"):
            mode = "merits"
        goal = str(merit_goal or "reinforce").strip().lower()
        if goal not in ("reinforce", "acquire", "undermine"):
            goal = "reinforce"

        power_norm = normalize_power_name(your_power)
        opp_norm = normalize_power_name(opposing_power)

        if mode == "merits" and not power_norm:
            return {
                "success": False,
                "error": "Select your Powerplay 2.0 Power (or pledge in-game) to search Mining for Merits.",
            }

        # Hard rule: Fleet Carriers are strictly forbidden in Mining for Merits.
        effective_allow_fc = bool(include_fleet_carriers) if mode == "profit" else False

        commodity = resolve_commodity(mineral)
        eff_style = str(mining_style or "auto").strip().lower()
        if eff_style not in ("laser", "core", "all"):
            eff_style = str(commodity.get("default_style") or "laser").lower()

        rad_ly = max(10.0, min(1000.0, float(radius_ly or 200.0)))
        sell_rad_ly = max(10.0, min(500.0, float(max_sell_ly or 80.0)))
        pad_norm = str(min_pad or "M").strip().upper()
        if pad_norm not in ("ANY", "S", "M", "L"):
            pad_norm = "M"
        min_d = max(0, int(min_demand or 0))
        max_d = max(min_d, int(max_demand if max_demand is not None else 90000))
        age_lim = float(max_age_hours) if (max_age_hours is not None and float(max_age_hours) > 0) else None
        ls_lim = max(0, int(max_ls or 0))
        cur_flt = str(curated_filter or "all").strip().lower()
        if cur_flt not in ("all", "res_overlap", "high_yield"):
            cur_flt = "all"
        max_res = max(1, min(100, int(max_results or 30)))
        sort_key = str(sort_by or "best").strip().lower()

        query_meta = {
            "reference_system": ref_sys,
            "mining_mode": mode,
            "merit_goal": goal if mode == "merits" else "",
            "your_power": power_norm,
            "opposing_power": opp_norm or "Any",
            "mineral": commodity["name"],
            "mining_style": eff_style,
            "ring_type": ring_type,
            "reserve_level": reserve_level,
            "radius_ly": rad_ly,
            "max_sell_ly": sell_rad_ly,
            "min_pad": pad_norm,
            "min_demand": min_d,
            "max_demand": max_d,
            "max_age_hours": age_lim,
            "max_ls": ls_lim,
            "bgs_state": bgs_state,
            "exclude_permit": bool(exclude_permit),
            "curated_filter": cur_flt,
            "include_fleet_carriers": effective_allow_fc,
            "cargo_capacity": max(0, int(cargo_capacity or 0)),
        }

        cache_key = json.dumps(query_meta, sort_keys=True)
        if not bypass_cache:
            with self._lock:
                cached = self._cache.get(cache_key)
                if cached and (time.monotonic() - cached[0]) < self._cache_ttl:
                    return dict(cached[1])

        body_max_ly = rad_ly + 30.0 if (mode == "merits" and goal == "acquire") else rad_ly
        stn_max_ly = rad_ly + sell_rad_ly if mode == "profit" else rad_ly

        bodies_payload = self._build_bodies_payload(
            reference_system=ref_sys,
            commodity=commodity,
            mining_mode=mode,
            merit_goal=goal,
            your_power=power_norm,
            opposing_power=opp_norm,
            ring_type=ring_type,
            reserve_level=reserve_level,
            size=250,
        )
        bodies_res, bodies_err = self._post_spansh(SPANSH_BODIES_SEARCH_URL, bodies_payload)
        if bodies_res is None:
            return {"success": False, "error": bodies_err or "Failed querying Spansh bodies.", "query": query_meta, "results": []}

        ring_systems = self._extract_rings_by_system(
            bodies_res.get("results") or [],
            commodity=commodity,
            mining_style=eff_style,
            ring_type=ring_type,
            reserve_level=reserve_level,
            mining_mode=mode,
            merit_goal=goal,
            your_power=power_norm,
            opposing_power=opp_norm,
            max_dist_ly=body_max_ly,
            max_ls=ls_lim,
            exclude_permit=bool(exclude_permit),
            curated_filter=cur_flt,
        )

        # For same-system Merit modes (Reinforce / Undermine), scope stations/search to exact ring systems
        # so Spansh returns fast, complete results instead of giant galaxy-wide station dumps.
        raw_station_rows: List[Dict[str, Any]] = []
        station_max_dist_ly = stn_max_ly
        if mode == "merits" and goal in ("reinforce", "undermine"):
            if not ring_systems:
                warn_empty = f"No matching {commodity['name']} rings found within {int(body_max_ly)} LY with current filters."
                out_empty = {
                    "success": True,
                    "query": query_meta,
                    "total_found": 0,
                    "ring_systems_scanned": 0,
                    "stations_scanned": 0,
                    "results": [],
                    "warning": warn_empty,
                }
                with self._lock:
                    self._cache[cache_key] = (time.monotonic(), out_empty)
                return dict(out_empty)
            restrict_sys_names = [s["system_name"] for s in sorted(ring_systems.values(), key=lambda x: x["distance_ly"])[:150]]
            stations_payload = self._build_stations_payload(
                reference_system=ref_sys,
                commodity=commodity,
                mining_mode=mode,
                merit_goal=goal,
                your_power=power_norm,
                opposing_power=opp_norm,
                min_pad=pad_norm,
                min_demand=min_d,
                max_demand=max_d,
                max_ls=ls_lim,
                include_fleet_carriers=effective_allow_fc,
                system_names=restrict_sys_names,
                size=150,
            )
            stations_res, stations_err = self._post_spansh(SPANSH_STATIONS_SEARCH_URL, stations_payload)
            if stations_res is None:
                return {"success": False, "error": stations_err or "Failed querying Spansh stations.", "query": query_meta, "results": []}
            raw_station_rows = list(stations_res.get("results") or [])
        elif mode == "merits" and goal == "acquire":
            if not ring_systems:
                warn_empty = f"No {power_norm} Fortified/Stronghold {commodity['name']} rings found within {int(body_max_ly)} LY with current filters."
                out_empty = {
                    "success": True,
                    "query": query_meta,
                    "total_found": 0,
                    "ring_systems_scanned": 0,
                    "stations_scanned": 0,
                    "results": [],
                    "warning": warn_empty,
                }
                with self._lock:
                    self._cache[cache_key] = (time.monotonic(), out_empty)
                return dict(out_empty)
            seen_stns: Set[Tuple[str, str]] = set()
            closest_rings = sorted(ring_systems.values(), key=lambda x: x["distance_ly"])[:6]
            first_err = ""
            got_any_ok = False
            for msys in closest_rings:
                stations_payload = self._build_stations_payload(
                    reference_system=msys["system_name"],
                    commodity=commodity,
                    mining_mode=mode,
                    merit_goal=goal,
                    your_power=power_norm,
                    opposing_power=opp_norm,
                    min_pad=pad_norm,
                    min_demand=min_d,
                    max_demand=max_d,
                    max_ls=ls_lim,
                    include_fleet_carriers=effective_allow_fc,
                    size=40,
                )
                st_res, st_err = self._post_spansh(SPANSH_STATIONS_SEARCH_URL, stations_payload)
                if st_res is None:
                    if not first_err:
                        first_err = st_err
                    continue
                got_any_ok = True
                for row in (st_res.get("results") or []):
                    if not isinstance(row, dict):
                        continue
                    skey = (str(row.get("system_name") or "").strip().lower(), str(row.get("name") or "").strip().lower())
                    if skey[0] and skey[1] and skey not in seen_stns:
                        seen_stns.add(skey)
                        raw_station_rows.append(row)
            if not got_any_ok:
                return {"success": False, "error": first_err or "Failed querying Spansh stations.", "query": query_meta, "results": []}
            # Valid Acquire targets are always within 30 LY of a Stronghold / 20 LY of a Fortified ring system.
            station_max_dist_ly = 35.0
        else:
            stations_payload = self._build_stations_payload(
                reference_system=ref_sys,
                commodity=commodity,
                mining_mode=mode,
                merit_goal=goal,
                your_power=power_norm,
                opposing_power=opp_norm,
                min_pad=pad_norm,
                min_demand=min_d,
                max_demand=max_d,
                max_ls=ls_lim,
                include_fleet_carriers=effective_allow_fc,
                size=150,
            )
            stations_res, stations_err = self._post_spansh(SPANSH_STATIONS_SEARCH_URL, stations_payload)
            if stations_res is None:
                return {"success": False, "error": stations_err or "Failed querying Spansh stations.", "query": query_meta, "results": []}
            raw_station_rows = list(stations_res.get("results") or [])

        stations = self._extract_stations(
            raw_station_rows,
            commodity=commodity,
            mining_mode=mode,
            merit_goal=goal,
            your_power=power_norm,
            opposing_power=opp_norm,
            min_pad=pad_norm,
            min_demand=min_d,
            max_demand=max_d,
            max_age_hours=age_lim,
            max_ls=ls_lim,
            bgs_state=bgs_state,
            exclude_permit=bool(exclude_permit),
            include_fleet_carriers=effective_allow_fc,
            max_dist_ly=station_max_dist_ly,
        )

        candidates: List[Dict[str, Any]] = []
        if mode == "merits" and goal in ("reinforce", "undermine"):
            best_stn_by_sys: Dict[str, Dict[str, Any]] = {}
            for st in stations:
                sk = st["system_name"].lower()
                if sk not in ring_systems:
                    continue
                prev = best_stn_by_sys.get(sk)
                if prev is None or (st["sell_price"], st["demand"]) > (prev["sell_price"], prev["demand"]):
                    best_stn_by_sys[sk] = st
            for sk, st in best_stn_by_sys.items():
                candidates.append(
                    self._build_candidate(
                        mine_sys=ring_systems[sk],
                        sell_stn=st,
                        mining_mode=mode,
                        merit_goal=goal,
                        your_power=power_norm,
                        opposing_power=opp_norm,
                        commodity=commodity,
                        mining_style=eff_style,
                        sell_leg_ly=0.0,
                        laden_jump_range_ly=laden_jump_range_ly,
                        cargo_capacity=cargo_capacity,
                    )
                )

        elif mode == "merits" and goal == "acquire":
            ring_list = list(ring_systems.values())
            best_pair_by_stn: Dict[Tuple[str, str], Dict[str, Any]] = {}
            for st in stations:
                st_coords = st["coords"]
                for msys in ring_list:
                    d_ly = _dist_3d(msys["coords"], st_coords)
                    if d_ly is None:
                        continue
                    max_sphere = 30.0 if msys["power_state"] == "Stronghold" else 20.0
                    if d_ly > max_sphere:
                        continue
                    cand = self._build_candidate(
                        mine_sys=msys,
                        sell_stn=st,
                        mining_mode=mode,
                        merit_goal=goal,
                        your_power=power_norm,
                        opposing_power=opp_norm,
                        commodity=commodity,
                        mining_style=eff_style,
                        sell_leg_ly=d_ly,
                        laden_jump_range_ly=laden_jump_range_ly,
                        cargo_capacity=cargo_capacity,
                    )
                    pkey = (st["system_name"].lower(), st["station_name"].lower())
                    prev = best_pair_by_stn.get(pkey)
                    if prev is None or cand["score"] > prev["score"]:
                        best_pair_by_stn[pkey] = cand
            candidates = list(best_pair_by_stn.values())

        else:  # profit mode
            for msys in ring_systems.values():
                best_cand: Optional[Dict[str, Any]] = None
                m_coords = msys["coords"]
                for st in stations:
                    if st["system_name"].lower() == msys["system_name"].lower():
                        d_ly = 0.0
                    else:
                        d_ly_opt = _dist_3d(m_coords, st["coords"])
                        if d_ly_opt is None or d_ly_opt > sell_rad_ly:
                            continue
                        d_ly = d_ly_opt
                    cand = self._build_candidate(
                        mine_sys=msys,
                        sell_stn=st,
                        mining_mode=mode,
                        merit_goal="",
                        your_power="",
                        opposing_power="",
                        commodity=commodity,
                        mining_style=eff_style,
                        sell_leg_ly=d_ly,
                        laden_jump_range_ly=laden_jump_range_ly,
                        cargo_capacity=cargo_capacity,
                    )
                    if best_cand is None or (cand["sell_price"], cand["score"]) > (best_cand["sell_price"], best_cand["score"]):
                        best_cand = cand
                if best_cand is not None:
                    candidates.append(best_cand)

        if sort_key == "price":
            candidates.sort(key=lambda c: (-int(c["sell_price"]), float(c["mine_distance_ly"])))
        elif sort_key == "distance":
            candidates.sort(key=lambda c: (float(c["mine_distance_ly"]) + float(c["sell_leg_ly"]), -int(c["sell_price"])))
        else:
            candidates.sort(key=lambda c: (-float(c["score"]), -int(c["sell_price"]), float(c["mine_distance_ly"])))

        warning = ""
        if not candidates:
            if not ring_systems:
                warning = f"No matching {commodity['name']} rings found within {int(body_max_ly)} LY with current filters."
            elif not stations:
                warning = f"No matching sell stations found within {int(stn_max_ly)} LY (check demand, market age, pad size, or BGS state)."
            elif mode == "merits" and goal == "acquire":
                warning = f"No {power_norm} Fortified (≤20 LY) or Stronghold (≤30 LY) mining rings paired with an Unoccupied buy market."
            else:
                warning = "No matching ring + station pairs found for the selected filters. Try increasing radius or relaxing demand/age."

        payload_out = {
            "success": True,
            "query": query_meta,
            "total_found": len(candidates),
            "ring_systems_scanned": len(ring_systems),
            "stations_scanned": len(stations),
            "results": candidates[:max_res],
            "warning": warning,
        }
        with self._lock:
            self._cache[cache_key] = (time.monotonic(), payload_out)
        return dict(payload_out)
