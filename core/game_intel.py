"""
core/game_intel.py - Universal Declarative REST Intel Engine.

Executes structured HTTPS GET/POST queries declared in any `.solenethmodule.json`
`intel_endpoints` block, with:
- SSRF protection (HTTPS only, blocks loopback/private/link-local targets)
- Optional cached `value_resolver` canonicalization (e.g. "Liquid Oxygen" -> "Liquid oxygen")
- Safe template interpolation for `{query}`, `{canonical_query}`, `{location}`, `{telemetry.*}`
- Flexible dotted & list-filter field extraction (e.g. `market[commodity~={canonical_query}].buy_price`)
"""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import html
import ipaddress
import json
import os
import re
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict, List, Optional, Tuple

from core.logger import get_logger

logger = get_logger("DeclarativeGameIntel")

# In-memory cache for value_resolver vocabularies: url -> (fetched_ts, list_of_values)
_VALUE_RESOLVER_CACHE: Dict[str, Tuple[float, List[str]]] = {}
_VALUE_CACHE_TTL_SEC = 12 * 3600  # 12 hours

# Per-host circuit breaker: trips briefly on network timeout so stalled hosts fail fast
_HOST_CIRCUIT_UNTIL: Dict[str, float] = {}
_HOST_CIRCUIT_TTL_SEC = 60.0
_EDSM_STATIONS_URL = "https://www.edsm.net/api-system-v1/stations"
_EDSM_MARKET_URL = "https://www.edsm.net/api-system-v1/stations/market"


def _host_key(url: str) -> str:
    try:
        return (urllib.parse.urlparse(str(url or "")).hostname or "").strip().lower()
    except Exception:
        return ""


def _is_host_tripped(url: str) -> bool:
    hk = _host_key(url)
    if not hk:
        return False
    until = _HOST_CIRCUIT_UNTIL.get(hk, 0.0)
    if until > time.time():
        return True
    if hk in _HOST_CIRCUIT_UNTIL:
        _HOST_CIRCUIT_UNTIL.pop(hk, None)
    return False


def _trip_host(url: str, ttl_sec: float = _HOST_CIRCUIT_TTL_SEC) -> None:
    hk = _host_key(url)
    if hk:
        _HOST_CIRCUIT_UNTIL[hk] = time.time() + max(1.0, float(ttl_sec))


def _clear_host(url: str) -> None:
    hk = _host_key(url)
    if hk:
        _HOST_CIRCUIT_UNTIL.pop(hk, None)


def _is_timeout_error(exc: Exception) -> bool:
    if isinstance(exc, (TimeoutError, socket.timeout)):
        return True
    if isinstance(exc, urllib.error.URLError) and isinstance(getattr(exc, "reason", None), (TimeoutError, socket.timeout)):
        return True
    return "timed out" in str(exc).lower()

_PLACEHOLDER_RE = re.compile(r"\{([a-zA-Z0-9_\.]+)\}")
_LIST_FILTER_RE = re.compile(r"^([a-zA-Z0-9_]+)\[([a-zA-Z0-9_]+)\s*(~=|==)\s*(.+)\]$")


def is_safe_public_https_url(url: str) -> bool:
    """Validates that an intel endpoint URL uses HTTPS and does not target private/loopback IPs."""
    raw = str(url or "").strip()
    if not raw:
        return False
    try:
        parsed = urllib.parse.urlparse(raw)
        if parsed.scheme != "https":
            return False
        host = (parsed.hostname or "").strip().lower()
        if not host or host in ("localhost", "127.0.0.1", "::1"):
            return False
        # Block literal IP addresses in private/reserved/link-local ranges
        try:
            ip = ipaddress.ip_address(host)
            if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
                return False
        except ValueError:
            pass
        return True
    except Exception:
        return False


def _is_resolved_host_safe(url: str) -> bool:
    """DNS-level check preventing private/link-local SSRF via hostname resolution."""
    if not is_safe_public_https_url(url):
        return False
    try:
        host = urllib.parse.urlparse(url).hostname
        if not host:
            return False
        infos = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
        for info in infos:
            ip_str = info[4][0]
            ip = ipaddress.ip_address(ip_str)
            if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
                return False
        return True
    except Exception:
        # If DNS resolution fails, let the actual HTTP call report the network error cleanly
        return True


def _get_nested_path(obj: Any, dotted_path: str, ctx: Optional[Dict[str, Any]] = None) -> Any:
    """
    Resolves dotted paths AND simple list-filter expressions like:
      - `system_name`
      - `market[commodity~={canonical_query}].buy_price`
      - `market[commodity~={canonical_query}]`
    """
    if not dotted_path:
        return obj
    cur = obj
    for part in str(dotted_path).split("."):
        if cur is None:
            return None
        m = _LIST_FILTER_RE.match(part.strip())
        if m:
            list_key, item_field, op, raw_target = m.groups()
            if not isinstance(cur, dict) or list_key not in cur:
                return None
            arr = cur.get(list_key)
            if not isinstance(arr, list):
                return None
            target = _interpolate_str(raw_target.strip().strip("'\""), ctx or {})
            target_low = str(target).strip().lower()
            matched = None
            for elem in arr:
                if not isinstance(elem, dict):
                    continue
                val = str(elem.get(item_field) or "").strip()
                if op == "==" and val == str(target):
                    matched = elem
                    break
                if op == "~=" and val.lower() == target_low:
                    matched = elem
                    break
            if matched is None and op == "~=":
                for elem in arr:
                    if isinstance(elem, dict) and target_low and target_low in str(elem.get(item_field) or "").lower():
                        matched = elem
                        break
            cur = matched
        else:
            if isinstance(cur, dict) and part in cur:
                cur = cur[part]
            elif isinstance(cur, list):
                try:
                    cur = cur[int(part)]
                except (ValueError, IndexError):
                    return None
            else:
                return None
    return cur


def _lookup_context_var(var_name: str, ctx: Dict[str, Any]) -> Any:
    if var_name in ctx:
        return ctx[var_name]
    if "." in var_name:
        return _get_nested_path(ctx, var_name)
    return None


def _interpolate_str(template: str, ctx: Dict[str, Any]) -> str:
    def _repl(match: re.Match) -> str:
        val = _lookup_context_var(match.group(1), ctx)
        return "" if val is None else str(val)
    return _PLACEHOLDER_RE.sub(_repl, template)


def _render_template(node: Any, ctx: Dict[str, Any]) -> Any:
    """
    Recursively renders a JSON request template with `{var}` interpolation.
    Supports optional conditional objects:
      `{"$if": "telemetry.needs_large_pad", "$value": {"value": true}}`
    which are omitted from parent dicts if the condition variable is falsy.
    """
    if isinstance(node, str):
        # Full-string placeholder preserves native JSON types (bool/int/float/list)
        m = re.fullmatch(r"\{([a-zA-Z0-9_\.]+)\}", node.strip())
        if m:
            val = _lookup_context_var(m.group(1), ctx)
            return val
        return _interpolate_str(node, ctx)

    if isinstance(node, list):
        out_list = []
        for item in node:
            rendered = _render_template(item, ctx)
            if rendered is not _OMIT_SENTINEL:
                out_list.append(rendered)
        return out_list

    if isinstance(node, dict):
        if "$if" in node:
            cond_val = _lookup_context_var(str(node["$if"]), ctx)
            if not cond_val:
                if "$else" in node:
                    return _render_template(node.get("$else"), ctx)
                return _OMIT_SENTINEL
            return _render_template(node.get("$value"), ctx)

        out_dict = {}
        for k, v in node.items():
            rendered = _render_template(v, ctx)
            if rendered is not _OMIT_SENTINEL:
                out_dict[k] = rendered
        return out_dict

    return node


_OMIT_SENTINEL = object()


def _http_json(url: str, method: str = "GET", payload: Optional[Any] = None, timeout_sec: float = 10.0, headers: Optional[Dict[str, str]] = None) -> Any:
    if not _is_resolved_host_safe(url):
        raise ValueError(f"Blocked unsafe or non-HTTPS intel URL: {url}")

    req_headers = {
        "Accept": "application/json",
        "User-Agent": "Soleneth/GameIntel",
    }
    if isinstance(headers, dict):
        for hk, hv in headers.items():
            req_headers[str(hk)] = str(hv)

    data_bytes = None
    if payload is not None and method.upper() in ("POST", "PUT", "PATCH"):
        data_bytes = json.dumps(payload).encode("utf-8")
        req_headers.setdefault("Content-Type", "application/json")

    req = urllib.request.Request(url, data=data_bytes, headers=req_headers, method=method.upper())
    with urllib.request.urlopen(req, timeout=max(1.0, min(20.0, float(timeout_sec)))) as resp:
        raw = resp.read(8_000_000).decode("utf-8", errors="replace").strip()
        return json.loads(raw) if raw else {}


def _resolve_canonical_query(query: str, resolver_spec: Dict[str, Any], timeout_sec: float = 8.0) -> str:
    """
    Uses a module's declarative `value_resolver` endpoint (cached for 12h) to match
    user queries case-insensitively to an API's canonical item/service/module name.
    """
    if not isinstance(resolver_spec, dict) or not resolver_spec.get("url"):
        return query

    url = str(resolver_spec["url"]).strip()
    values_path = str(resolver_spec.get("values_path") or "values")
    now = time.time()

    vocab: Optional[List[str]] = None
    cached = _VALUE_RESOLVER_CACHE.get(url)
    if cached and (now - cached[0]) < _VALUE_CACHE_TTL_SEC:
        vocab = cached[1]
    elif _is_host_tripped(url):
        return query
    else:
        try:
            data = _http_json(url, method="GET", timeout_sec=min(float(timeout_sec), 6.0))
            _clear_host(url)
            extracted = _get_nested_path(data, values_path)
            if isinstance(extracted, dict):
                vocab = [str(k) for k in extracted.keys()]
            elif isinstance(extracted, list):
                vocab = [str(v) for v in extracted if v is not None]
            if vocab:
                _VALUE_RESOLVER_CACHE[url] = (now, vocab)
        except Exception as e:
            if _is_timeout_error(e):
                _trip_host(url)
            logger.debug("Value resolver fetch skipped (%s): %s", url, e)
            return query

    if not vocab:
        return query

    q_clean = str(query or "").strip()
    q_low = q_clean.lower()
    if not q_low:
        return query

    # 1. Case-insensitive exact match
    for v in vocab:
        if v.lower() == q_low:
            return v

    # 2. Exact match ignoring hyphens/punctuation/spaces
    q_alnum = re.sub(r"[^a-z0-9]+", "", q_low)
    for v in vocab:
        if re.sub(r"[^a-z0-9]+", "", v.lower()) == q_alnum:
            return v

    # 3. Substring match (prefer shortest canonical name containing all query words)
    words = [w for w in re.split(r"\s+", q_low) if w]
    candidates = [v for v in vocab if all(w in v.lower() for w in words)]
    if candidates:
        candidates.sort(key=len)
        return candidates[0]

    # 4. Fuzzy match (handles US/UK spelling like "Aluminum" -> "Aluminium" and voice typos)
    import difflib
    low_map = {v.lower(): v for v in vocab}
    close = difflib.get_close_matches(q_low, list(low_map.keys()), n=1, cutoff=0.78)
    if close:
        return low_map[close[0]]

    return query


_HTML_TAG_RE = re.compile(r"<[^>]+>")


def _clean_intel_field(val: Any, strip_html: bool = False, max_chars: int = 0) -> Any:
    """Optionally strips HTML tags/entities and truncates long feed bodies for concise voice summaries."""
    if not isinstance(val, str):
        return val
    text = val
    if strip_html:
        text = html.unescape(_HTML_TAG_RE.sub(" ", text))
    text = re.sub(r"\s+", " ", text).strip()
    if max_chars > 0 and len(text) > max_chars:
        cut = text[:max_chars].rsplit(" ", 1)[0].strip()
        text = (cut or text[:max_chars].strip()) + "..."
    return text


def _format_structured_summary(
    endpoint_name: str,
    query: str,
    canonical_query: str,
    location: str,
    items: List[Dict[str, Any]],
) -> str:
    """Formats extracted JSON result rows into a concise, spoken-ready intel brief."""
    q_label = f" for '{canonical_query}'" if str(canonical_query or "").strip() else ""
    loc_clean = str(location or "").strip()
    loc_label = f" near '{loc_clean}'" if loc_clean and loc_clean.lower() not in ("unknown", "current location") else ""
    if not items:
        return f"Live query ({endpoint_name}){q_label}{loc_label} returned 0 matching results."

    lines = [
        f"Live database results ({endpoint_name}){q_label}{loc_label} ({len(items)} matches):"
    ]
    for idx, row in enumerate(items, 1):
        parts = []
        for k, v in row.items():
            if v is None or v == "":
                continue
            if isinstance(v, float):
                parts.append(f"{k}: {round(v, 2)}")
            else:
                parts.append(f"{k}: {v}")
        lines.append(f"{idx}. " + " | ".join(parts))
    return "\n".join(lines)


def _parse_station_and_system(raw: str) -> Tuple[str, str]:
    """Parses 'Station Name [System Name]' or 'Station Name (System Name)' into (station, system)."""
    s = str(raw or "").strip()
    if not s:
        return "", ""
    m = re.match(r"^(.+?)\s*[\[\(]\s*([^\]\)]+?)\s*[\]\)]\s*$", s)
    if m:
        return m.group(1).strip(), m.group(2).strip()
    return s, ""


def _load_local_origin_market(
    origin_station: str,
    origin_system: str,
    telemetry_state: Dict[str, Any],
) -> Optional[Dict[str, Any]]:
    """Reads live docked Market.json directly from disk (or injected test dict) when it matches origin."""
    data = telemetry_state.get("_local_market_data")
    if not isinstance(data, dict):
        mpath = str(telemetry_state.get("_local_market_path") or "").strip()
        if not mpath or not os.path.isfile(mpath):
            return None
        try:
            with open(mpath, "r", encoding="utf-8", errors="replace") as f:
                data = json.load(f)
        except Exception as e:
            logger.debug("Local Market.json read skipped (%s): %s", mpath, e)
            return None
    if not isinstance(data, dict):
        return None
    mkt_stn = str(data.get("StationName") or "").strip()
    mkt_sys = str(data.get("StarSystem") or "").strip()
    if origin_station and mkt_stn and mkt_stn.lower() != origin_station.lower():
        return None
    if origin_system and mkt_sys and mkt_sys.lower() != origin_system.lower():
        return None
    raw_items = data.get("Items")
    if not isinstance(raw_items, list) or not raw_items:
        return None
    items: List[Dict[str, Any]] = []
    for it in raw_items:
        if not isinstance(it, dict):
            continue
        cname = str(it.get("Name_Localised") or it.get("Name") or "").strip()
        if not cname:
            continue
        try:
            bp = int(it.get("BuyPrice") or 0)
            sp = int(it.get("SellPrice") or 0)
            stk = int(it.get("Stock") or 0)
            dem = int(it.get("Demand") or 0)
        except (TypeError, ValueError):
            continue
        items.append({
            "commodity": cname,
            "buy_price": bp,
            "sell_price": sp,
            "supply": stk,
            "demand": dem,
        })
    if not items:
        return None
    return {
        "name": mkt_stn or origin_station,
        "system_name": mkt_sys or origin_system,
        "type": str(data.get("StationType") or "Local Market"),
        "market": items,
        "_source": "local_market_json",
    }


_INTEL_PAD_RANK: Dict[str, int] = {"S": 1, "M": 2, "L": 3}


def _resolve_requested_pad(telemetry_state: Optional[Dict[str, Any]]) -> str:
    tel = telemetry_state if isinstance(telemetry_state, dict) else {}
    if bool(tel.get("needs_large_pad")):
        return "L"
    pad = str(tel.get("ship_pad_size") or tel.get("pad_size") or "").strip().upper()
    if pad in _INTEL_PAD_RANK:
        return pad
    return ""


def _resolve_station_pad(rec: Dict[str, Any]) -> str:
    lp = rec.get("large_pads")
    mp = rec.get("medium_pads")
    sp = rec.get("small_pads")
    try:
        lp_i = int(lp or 0)
    except (TypeError, ValueError):
        lp_i = 0
    try:
        mp_i = int(mp or 0)
    except (TypeError, ValueError):
        mp_i = 0
    try:
        sp_i = int(sp or 0)
    except (TypeError, ValueError):
        sp_i = 0
    if lp_i > 0 or bool(rec.get("has_large_pad") is True):
        return "L"
    if mp_i > 0:
        return "M"
    stype = str(rec.get("type") or rec.get("station_type") or "").strip().lower()
    if "settlement" in stype and lp_i <= 0 and mp_i <= 0:
        return "S"
    raw_pad = str(rec.get("max_landing_pad_size") or rec.get("max_pad") or "").strip().upper()
    if raw_pad in _INTEL_PAD_RANK:
        return raw_pad
    if sp_i > 0:
        return "S"
    if any(
        tok in stype
        for tok in (
            "coriolis",
            "orbis",
            "ocellus",
            "dodec",
            "mega ship",
            "megaship",
            "asteroid",
            "planetary port",
            "planetary outpost",
            "carrier",
        )
    ):
        return "L"
    if "outpost" in stype:
        return "M"
    return "M"


def _station_supports_pad(rec: Dict[str, Any], required_pad: Any) -> bool:
    """Enforces landing-pad compatibility across S / M / L vessels."""
    if isinstance(required_pad, bool):
        req = "L" if required_pad else ""
    else:
        req = str(required_pad or "").strip().upper()
    if req not in _INTEL_PAD_RANK:
        return True
    have = _resolve_station_pad(rec)
    return _INTEL_PAD_RANK.get(have, 2) >= _INTEL_PAD_RANK.get(req, 1)


def _apply_pad_override(tel: Dict[str, Any], pad_size: str) -> str:
    pad_norm = str(pad_size or "").strip().upper()
    if pad_norm in _INTEL_PAD_RANK:
        tel["ship_pad_size"] = pad_norm
        tel["needs_large_pad"] = (pad_norm == "L")
        return pad_norm
    return ""


def _query_mentions_carrier(query: str) -> bool:
    q_low = str(query or "").lower()
    return any(tok in q_low for tok in ("carrier", "fleet carrier", "squadron carrier"))


def _classify_station_bucket(rec: Dict[str, Any]) -> str:
    """Classifies a station into 'orbital_port', 'planetary', or 'fleet_carrier'."""
    stype = str(rec.get("type") or rec.get("station_type") or "").strip().lower()
    if "carrier" in stype:
        return "fleet_carrier"
    if rec.get("is_planetary") is True or any(tok in stype for tok in ("planetary", "settlement", "surface")):
        return "planetary"
    return "orbital_port"


def _market_age_hours(rec: Dict[str, Any], now_utc: Optional[datetime] = None) -> Optional[float]:
    """Parses market update timestamp into age in hours (UTC), or None if unavailable."""
    raw_ts = rec.get("market_updated_at") or rec.get("updated_at")
    if isinstance(raw_ts, dict):
        raw_ts = raw_ts.get("market") or raw_ts.get("information")
    ts_str = str(raw_ts or "").strip()
    if not ts_str:
        return None
    dt: Optional[datetime] = None
    try:
        iso = ts_str[:-1] + "+00:00" if ts_str.endswith("Z") else ts_str
        dt = datetime.fromisoformat(iso)
    except Exception:
        try:
            dt = datetime.strptime(ts_str, "%Y-%m-%d %H:%M:%S")
        except Exception:
            return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    ref_now = now_utc or datetime.now(timezone.utc)
    if ref_now.tzinfo is None:
        ref_now = ref_now.replace(tzinfo=timezone.utc)
    return max(0.0, (ref_now - dt).total_seconds() / 3600.0)


def _infer_edsm_large_pads(stype: str) -> Optional[int]:
    sl = str(stype or "").strip().lower()
    if sl == "outpost":
        return 0
    if "settlement" in sl:
        return None
    if any(
        tok in sl
        for tok in (
            "coriolis",
            "orbis",
            "ocellus",
            "mega ship",
            "megaship",
            "asteroid",
            "planetary port",
            "planetary outpost",
        )
    ):
        return 1
    return None


def _fetch_edsm_trade_stations(
    system_name: str,
    station_name: str = "",
    needs_large_pad: bool = False,
    timeout_sec: float = 6.0,
    max_stations: int = 8,
) -> Tuple[List[Dict[str, Any]], bool]:
    """
    Fetches exact-system station markets from EDSM's public JSON API.
    Returns (normalized_station_records, timed_out).
    """
    sys_clean = str(system_name or "").strip()
    if not sys_clean:
        return [], False
    list_url = f"{_EDSM_STATIONS_URL}?systemName={urllib.parse.quote(sys_clean)}"
    try:
        resp = _http_json(list_url, method="GET", timeout_sec=timeout_sec)
    except Exception as exc:
        timed_out = _is_timeout_error(exc)
        logger.warning("EDSM stations fetch failed (%s): %s", sys_clean, exc)
        return [], timed_out

    raw_stations = resp.get("stations") if isinstance(resp, dict) else None
    if not isinstance(raw_stations, list) or not raw_stations:
        return [], False

    candidates: List[Dict[str, Any]] = []
    stn_low = str(station_name or "").strip().lower()
    for s in raw_stations:
        if not isinstance(s, dict):
            continue
        if not s.get("haveMarket") or not s.get("marketId"):
            continue
        sname = str(s.get("name") or "").strip()
        if not sname:
            continue
        stype = str(s.get("type") or "").strip()
        if stn_low:
            if sname.lower() == stn_low:
                candidates.append(s)
                break
            continue
        if "carrier" in stype.lower():
            continue
        probe_rec = {"type": stype, "large_pads": _infer_edsm_large_pads(stype)}
        if not _station_supports_pad(probe_rec, needs_large_pad):
            continue
        candidates.append(s)

    if not candidates:
        return [], False

    if not stn_low and len(candidates) > max_stations:
        orbitals = []
        planetaries = []
        for c in candidates:
            if _classify_station_bucket({"type": c.get("type")}) == "planetary":
                planetaries.append(c)
            else:
                orbitals.append(c)
        orbitals.sort(key=lambda c: float(c.get("distanceToArrival") if c.get("distanceToArrival") is not None else 1e9))
        planetaries.sort(key=lambda c: float(c.get("distanceToArrival") if c.get("distanceToArrival") is not None else 1e9))
        half = max(1, max_stations // 2)
        picked = orbitals[:half] + planetaries[:half]
        if len(picked) < max_stations:
            rem = orbitals[half:] + planetaries[half:]
            picked.extend(rem[: max_stations - len(picked)])
        candidates = picked[:max_stations]

    def _fetch_one_market(st_obj: Dict[str, Any]) -> Tuple[Optional[Dict[str, Any]], bool]:
        mid = st_obj.get("marketId")
        m_url = f"{_EDSM_MARKET_URL}?marketId={urllib.parse.quote(str(mid))}"
        try:
            mresp = _http_json(m_url, method="GET", timeout_sec=timeout_sec)
        except Exception as exc:
            logger.warning("EDSM market fetch failed (%s): %s", st_obj.get("name"), exc)
            return None, _is_timeout_error(exc)
        raw_comms = mresp.get("commodities") if isinstance(mresp, dict) else None
        if not isinstance(raw_comms, list) or not raw_comms:
            return None, False
        mkt: List[Dict[str, Any]] = []
        for c in raw_comms:
            if not isinstance(c, dict) or not c.get("name"):
                continue
            try:
                mkt.append({
                    "commodity": str(c["name"]).strip(),
                    "buy_price": int(c.get("buyPrice") or 0),
                    "sell_price": int(c.get("sellPrice") or 0),
                    "supply": int(c.get("stock") or 0),
                    "demand": int(c.get("demand") or 0),
                })
            except (TypeError, ValueError):
                continue
        if not mkt:
            return None, False
        stype = str(st_obj.get("type") or "").strip()
        upd = st_obj.get("updateTime") if isinstance(st_obj.get("updateTime"), dict) else {}
        return {
            "name": str(st_obj.get("name") or "").strip(),
            "system_name": str(resp.get("name") or sys_clean),
            "type": stype,
            "is_planetary": _classify_station_bucket({"type": stype}) == "planetary",
            "large_pads": _infer_edsm_large_pads(stype),
            "distance_to_arrival": st_obj.get("distanceToArrival"),
            "market_updated_at": upd.get("market") or upd.get("information"),
            "market": mkt,
            "_source": "edsm",
        }, False

    out: List[Dict[str, Any]] = []
    any_timeout = False
    with ThreadPoolExecutor(max_workers=min(4, len(candidates))) as pool:
        for rec, to in pool.map(_fetch_one_market, candidates):
            if rec is not None:
                out.append(rec)
            if to:
                any_timeout = True
    return out, (any_timeout and not out)


def _compute_trade_overlaps(
    orig_market: List[Dict[str, Any]],
    dest_rec: Dict[str, Any],
    market_path: str,
    name_f: str,
    buy_f: str,
    sell_f: str,
    supply_f: str,
    demand_f: str,
    free_cargo: int,
) -> List[Dict[str, Any]]:
    """Computes ranked profitable Buy-at-Origin / Sell-at-Destination overlaps for one destination station."""
    dest_market = _get_nested_path(dest_rec, market_path) or []
    if not isinstance(dest_market, list) or not dest_market:
        return []
    dest_by_name: Dict[str, Dict[str, Any]] = {}
    for item in dest_market:
        if isinstance(item, dict) and item.get(name_f):
            dest_by_name[str(item[name_f]).strip().lower()] = item

    overlaps: List[Dict[str, Any]] = []
    for item in orig_market:
        if not isinstance(item, dict) or not item.get(name_f):
            continue
        cname = str(item[name_f]).strip()
        try:
            buy_p = int(item.get(buy_f) or 0)
            supply = int(item.get(supply_f) or 0)
        except (TypeError, ValueError):
            continue
        if buy_p <= 0 or supply <= 0:
            continue
        d_item = dest_by_name.get(cname.lower())
        if not d_item:
            continue
        try:
            sell_p = int(d_item.get(sell_f) or 0)
            demand = int(d_item.get(demand_f) or 0)
        except (TypeError, ValueError):
            continue
        # Require positive destination demand so we never recommend dumping into a 0-demand trap
        if sell_p <= 0 or demand <= 0:
            continue
        profit = sell_p - buy_p
        if profit <= 0:
            continue
        haul_qty = min(free_cargo, supply) if free_cargo > 0 else supply
        overlaps.append({
            "commodity": cname,
            "buy_price": buy_p,
            "supply": supply,
            "sell_price": sell_p,
            "demand": demand,
            "profit_per_unit": profit,
            "high_demand": demand >= max(100, min(free_cargo, 500) if free_cargo > 0 else 100),
            "haul_qty": haul_qty,
            "est_trip_profit": profit * haul_qty if free_cargo > 0 else 0,
        })

    overlaps.sort(
        key=lambda r: (
            1 if r["high_demand"] else 0,
            r["est_trip_profit"] if free_cargo > 0 else r["profit_per_unit"],
            r["profit_per_unit"],
            r["demand"],
        ),
        reverse=True,
    )
    return overlaps


def _query_declarative_trade_pair(
    endpoint_spec: Dict[str, Any],
    query: str,
    location: str = "",
    telemetry_state: Optional[Dict[str, Any]] = None,
    origin_station_arg: str = "",
    origin_system_arg: str = "",
    destination_station_arg: str = "",
    destination_system_arg: str = "",
    cargo_tons_arg: Optional[int] = None,
) -> Dict[str, Any]:
    """
    Station/system-to-station profit comparison engine (Option A):
    1. Reads docked origin station directly from local Market.json when available (0ms).
    2. Queries Spansh (6s timeout, no timeout retries, exact-system filtering, pad-size aware)
       and fails over automatically to EDSM when Spansh times out or is circuit-broken.
    3. When destination is a system (no specific station), computes Profit-Gated options across
       Top Orbital Port, Top Planetary Port/Settlement, and Top fresh (<=48h) Fleet Carrier.
    """
    spansh_timeout = min(float(endpoint_spec.get("timeout_sec") or 6.0), 6.0)
    endpoint_name = str(endpoint_spec.get("name") or endpoint_spec.get("url"))
    method = str(endpoint_spec.get("method") or "POST").upper().strip()
    url = str(endpoint_spec["url"])
    is_spansh = "spansh.co.uk" in url.lower()
    tel = dict(telemetry_state or {})
    req_pad = _resolve_requested_pad(tel)
    needs_large_pad = req_pad == "L"

    raw_q = str(query or "").strip()
    origin_station = str(origin_station_arg or "").strip()
    origin_system = str(origin_system_arg or "").strip()
    dest_station = str(destination_station_arg or "").strip()
    dest_system = str(destination_system_arg or "").strip()

    if not dest_station and raw_q:
        # Support explicit "Origin to Destination" or "Origin -> Destination" syntax
        pair_match = re.split(r"\s+(?:->|=>|to)\s+", raw_q, maxsplit=1, flags=re.IGNORECASE)
        if len(pair_match) == 2 and pair_match[0].strip() and pair_match[1].strip():
            o_st, o_sys = _parse_station_and_system(pair_match[0])
            d_st, d_sys = _parse_station_and_system(pair_match[1])
            origin_station = origin_station or o_st
            origin_system = origin_system or o_sys
            dest_station = dest_station or d_st
            dest_system = dest_system or d_sys
        else:
            d_st, d_sys = _parse_station_and_system(raw_q)
            dest_station = dest_station or d_st
            dest_system = dest_system or d_sys

    # Default origin to live docked/current station & system from telemetry
    if not origin_station:
        origin_station = str(tel.get("station") or "").strip()
    if not origin_system:
        tel_sys = str(tel.get("star_system") or "").strip()
        if tel_sys and tel_sys.lower() != "unknown":
            origin_system = tel_sys
    # Use location parameter as destination system if caller passed destination system there
    loc_clean = str(location or "").strip()
    if not dest_system and loc_clean and loc_clean.lower() not in ("unknown", "current location"):
        if loc_clean.lower() != origin_system.lower() or not origin_system:
            dest_system = loc_clean

    # Guard: if caller accidentally passed their OWN current docked station as destination, catch it!
    if origin_station and dest_station and origin_station.lower() == dest_station.lower() and (
        not dest_system or dest_system.lower() == origin_system.lower()
    ):
        return {
            "status": "success",
            "source": endpoint_name,
            "results": [],
            "intel": (
                f"Trade comparison needs a DIFFERENT destination station than your current docked station "
                f"('{origin_station}'). Pass destination_station and destination_system explicitly."
            ),
        }

    if not origin_station or (not dest_station and not dest_system):
        return {
            "status": "success",
            "source": endpoint_name,
            "results": [],
            "intel": (
                "Origin station and destination station/system are both required for live Buy/Sell trade math "
                f"(origin='{origin_station or 'unknown'}', destination='{dest_station or dest_system or 'unknown'}'). "
                "Do NOT guess trade prices from memory or web search."
            ),
        }

    results_path = str(endpoint_spec.get("results_path") or "results")
    market_path = str(endpoint_spec.get("market_list_path") or "market")
    name_f = str(endpoint_spec.get("item_name_field") or "commodity")
    buy_f = str(endpoint_spec.get("buy_price_field") or "buy_price")
    sell_f = str(endpoint_spec.get("sell_price_field") or "sell_price")
    supply_f = str(endpoint_spec.get("supply_field") or "supply")
    demand_f = str(endpoint_spec.get("demand_field") or "demand")
    headers = endpoint_spec.get("headers")

    def _fetch_spansh_stations(stn_name: str, sys_name: str) -> Tuple[List[Dict[str, Any]], bool]:
        if _is_host_tripped(url):
            return [], True

        def _build_payload(include_sys: bool) -> Any:
            tmpl = endpoint_spec.get("station_body_template")
            ctx = {
                "station_name": stn_name,
                "system_name": sys_name if include_sys else "",
                "telemetry": tel,
            }
            if tmpl is not None:
                body = _render_template(tmpl, ctx)
                if isinstance(body, dict) and isinstance(body.get("filters"), dict):
                    sn_f = body["filters"].get("system_name")
                    if isinstance(sn_f, dict) and not sn_f.get("value"):
                        body["filters"].pop("system_name", None)
                    nm_f = body["filters"].get("name")
                    if isinstance(nm_f, dict) and not nm_f.get("value"):
                        body["filters"].pop("name", None)
                        body["filters"]["has_market"] = {"value": True}
                        if needs_large_pad:
                            body["filters"]["has_large_pad"] = {"value": True}
                        body["size"] = 25
                return body
            filters: Dict[str, Any] = {}
            if stn_name:
                filters["name"] = {"value": stn_name}
            else:
                filters["has_market"] = {"value": True}
                if needs_large_pad:
                    filters["has_large_pad"] = {"value": True}
            if include_sys and sys_name:
                filters["system_name"] = {"value": sys_name}
            return {"filters": filters, "size": 3 if stn_name else 25}

        for try_sys in ([True, False] if (sys_name and stn_name) else ([True] if sys_name else [False])):
            try:
                raw_resp = _http_json(
                    url,
                    method=method,
                    payload=_build_payload(try_sys),
                    timeout_sec=spansh_timeout,
                    headers=headers,
                )
                _clear_host(url)
                rows = _get_nested_path(raw_resp, results_path) if results_path else raw_resp
                if isinstance(rows, dict):
                    rows = [rows]
                if not isinstance(rows, list) or not rows:
                    continue
                dict_rows = [r for r in rows if isinstance(r, dict)]
                if stn_name:
                    exact_stn = [
                        r for r in dict_rows
                        if str(r.get("name") or "").strip().lower() == stn_name.lower()
                    ]
                    if exact_stn:
                        return [exact_stn[0]], False
                    return ([dict_rows[0]] if dict_rows else []), False
                if sys_name:
                    exact_sys = [
                        r for r in dict_rows
                        if str(r.get("system_name") or "").strip().lower() == sys_name.lower()
                    ]
                    return exact_sys, False
                return dict_rows, False
            except Exception as exc:
                logger.warning("Declarative trade station fetch failed (%s): %s", stn_name or sys_name, exc)
                if _is_timeout_error(exc):
                    _trip_host(url)
                    return [], True
        return [], False

    def _resolve_origin() -> Tuple[List[Dict[str, Any]], bool, bool]:
        local_rec = _load_local_origin_market(origin_station, origin_system, tel)
        if local_rec is not None:
            return [local_rec], False, False
        recs, to = _fetch_spansh_stations(origin_station, origin_system)
        if recs:
            return recs, False, False
        if is_spansh and origin_system:
            edsm_recs, edsm_to = _fetch_edsm_trade_stations(
                origin_system,
                station_name=origin_station,
                needs_large_pad=False,
                timeout_sec=spansh_timeout,
            )
            if edsm_recs:
                return edsm_recs, False, True
            to = to or edsm_to
        return [], to, False

    def _resolve_destination() -> Tuple[List[Dict[str, Any]], bool, bool]:
        recs, to = _fetch_spansh_stations(dest_station, dest_system)
        if recs:
            return recs, False, False
        if is_spansh and dest_system:
            edsm_recs, edsm_to = _fetch_edsm_trade_stations(
                dest_system,
                station_name=dest_station,
                needs_large_pad=needs_large_pad,
                timeout_sec=spansh_timeout,
            )
            if edsm_recs:
                return edsm_recs, False, True
            to = to or edsm_to
        return [], to, False

    with ThreadPoolExecutor(max_workers=2) as pool:
        f_orig = pool.submit(_resolve_origin)
        f_dest = pool.submit(_resolve_destination)
        orig_recs, orig_to, _orig_edsm = f_orig.result()
        dest_recs, dest_to, dest_used_edsm = f_dest.result()

    if not orig_recs or not dest_recs:
        missing = []
        if not orig_recs:
            missing.append(f"origin '{origin_station}'")
        if not dest_recs:
            missing.append(f"destination '{dest_station or dest_system}'")
        if orig_to or dest_to:
            return {
                "status": "error",
                "error_type": "network_timeout",
                "source": endpoint_name,
                "error": (
                    f"Live market servers (Spansh/EDSM) timed out while checking {', '.join(missing)}. "
                    "Tell the player live market data is temporarily unreachable. "
                    "Do NOT claim the station has no commodities market and do NOT fall back to web search."
                ),
            }
        return {
            "status": "error",
            "source": endpoint_name,
            "error": f"Could not find live market data for {', '.join(missing)}.",
        }

    orig_rec = orig_recs[0]
    orig_market = _get_nested_path(orig_rec, market_path) or []
    if not isinstance(orig_market, list):
        return {
            "status": "error",
            "source": endpoint_name,
            "error": "Origin station market table was empty or unavailable.",
        }

    # Estimate free cargo space from explicit arg or live telemetry
    free_cargo = 0
    if cargo_tons_arg is not None:
        try:
            free_cargo = max(0, int(cargo_tons_arg))
        except (TypeError, ValueError):
            free_cargo = 0
    if free_cargo <= 0:
        try:
            cap = int(tel.get("cargo_capacity") or 0)
            used = int(tel.get("cargo_count") or 0)
            if cap > 0:
                free_cargo = max(0, cap - used)
        except (TypeError, ValueError):
            free_cargo = 0

    orig_label = f"{orig_rec.get('name', origin_station)} ({orig_rec.get('system_name', origin_system)})"

    # Mode 1: Explicit destination station -> exact station-to-station comparison
    if dest_station:
        dest_rec = dest_recs[0]
        dest_market = _get_nested_path(dest_rec, market_path) or []
        if not isinstance(dest_market, list):
            return {
                "status": "error",
                "source": endpoint_name,
                "error": "Station market tables were empty or unavailable.",
            }
        overlaps = _compute_trade_overlaps(
            orig_market, dest_rec, market_path, name_f, buy_f, sell_f, supply_f, demand_f, free_cargo
        )
        selected: List[Dict[str, Any]] = overlaps[:3]
        dest_label = f"{dest_rec.get('name', dest_station)} ({dest_rec.get('system_name', dest_system)})"
        if not selected:
            summary = (
                f"Live EDDN trade math ({endpoint_name}): NO profitable commodity exists from {orig_label} to {dest_label} "
                f"(every overlapping commodity sells at a loss or has zero supply/demand). Tell the player honestly to fly empty rather than take a loss."
            )
        else:
            best = selected[0]
            trip_part = f" (~+{best['est_trip_profit']:,} cr total for {best['haul_qty']:,}t)" if best.get("est_trip_profit") else ""
            lines = [
                f"BEST SINGLE TRADE (Live EDDN Math — Buy at {orig_label} -> Sell at {dest_label}):",
                f"  #1 RECOMMENDED: {best['commodity']} | Buy: {best['buy_price']:,} cr (supply {best['supply']:,}) -> Sell: {best['sell_price']:,} cr (demand {best['demand']:,}) | Profit: +{best['profit_per_unit']:,} cr/t{trip_part}",
                "INSTRUCTION: Recommend ONLY this #1 single best commodity directly with the exact Buy, Sell, and Profit numbers — do NOT read a list of options unless the player explicitly asks for alternatives.",
            ]
            for idx, r in enumerate(selected[1:], 2):
                dem_tag = "" if r["high_demand"] else " [low demand]"
                trip_str = f" | est_trip_profit ({r['haul_qty']}t): +{r['est_trip_profit']:,}" if r.get("est_trip_profit") else ""
                lines.append(
                    f"{idx}. {r['commodity']}: buy {r['buy_price']:,} (supply {r['supply']:,}) -> "
                    f"sell {r['sell_price']:,} (demand {r['demand']:,}{dem_tag}) | profit: +{r['profit_per_unit']:,}/t{trip_str}"
                )
            summary = "\n".join(lines)

        return {
            "status": "success",
            "source": "EDSM" if dest_used_edsm else endpoint_name,
            "canonical_query": f"{orig_label} -> {dest_label}",
            "reference_location": dest_rec.get("system_name") or dest_system or origin_system,
            "count": len(selected),
            "results": selected,
            "intel": summary,
        }

    # Mode 2: System-wide destination -> pad-filtered, Profit-Gated 3-bucket ranking
    pad_filter_arg: Any = req_pad or needs_large_pad
    pad_ok_recs = [r for r in dest_recs if _station_supports_pad(r, pad_filter_arg)]
    if not pad_ok_recs:
        pad_note = " with a Large landing pad" if needs_large_pad else ""
        return {
            "status": "success",
            "source": "EDSM" if dest_used_edsm else endpoint_name,
            "canonical_query": f"{orig_label} -> {dest_system}",
            "reference_location": dest_system,
            "count": 0,
            "results": [],
            "intel": (
                f"No eligible market stations{pad_note} were found in {dest_system}. "
                "Fly empty or choose a destination system with compatible pads."
            ),
        }

    def _row_rank_key(row: Dict[str, Any]) -> Tuple[int, int, int, int]:
        return (
            1 if row.get("high_demand") else 0,
            row["est_trip_profit"] if free_cargo > 0 else row["profit_per_unit"],
            row["profit_per_unit"],
            row["demand"],
        )

    best_by_bucket: Dict[str, Optional[Dict[str, Any]]] = {
        "orbital_port": None,
        "planetary": None,
        "fleet_carrier": None,
    }
    now_utc = datetime.now(timezone.utc)

    for drec in pad_ok_recs:
        bucket = _classify_station_bucket(drec)
        age_h = _market_age_hours(drec, now_utc=now_utc)
        if bucket == "fleet_carrier" and (age_h is None or age_h > 48.0):
            continue
        overlaps = _compute_trade_overlaps(
            orig_market, drec, market_path, name_f, buy_f, sell_f, supply_f, demand_f, free_cargo
        )
        if not overlaps:
            continue
        top = dict(overlaps[0])
        top["destination_station"] = str(drec.get("name") or "Unknown Station").strip()
        top["destination_system"] = str(drec.get("system_name") or dest_system).strip()
        top["station_type"] = str(drec.get("type") or "").strip()
        top["bucket"] = bucket
        d_ls = drec.get("distance_to_arrival")
        top["distance_ls"] = round(float(d_ls), 1) if isinstance(d_ls, (int, float)) else None
        top["market_age_hours"] = round(age_h, 1) if age_h is not None else None
        cur_best = best_by_bucket.get(bucket)
        if cur_best is None or _row_rank_key(top) > _row_rank_key(cur_best):
            best_by_bucket[bucket] = top

    def _beats_orbital(cand: Optional[Dict[str, Any]], orb: Optional[Dict[str, Any]]) -> bool:
        if cand is None:
            return False
        if orb is None:
            return True
        c_val = cand["est_trip_profit"] if free_cargo > 0 else cand["profit_per_unit"]
        o_val = orb["est_trip_profit"] if free_cargo > 0 else orb["profit_per_unit"]
        return c_val > o_val or cand["profit_per_unit"] > orb["profit_per_unit"]

    best_orb = best_by_bucket["orbital_port"]
    best_plan = best_by_bucket["planetary"]
    best_fc = best_by_bucket["fleet_carrier"]

    chosen: List[Dict[str, Any]] = []
    if best_orb is not None:
        chosen.append(best_orb)
    if _beats_orbital(best_plan, best_orb) and best_plan is not None:
        chosen.append(best_plan)
    if _beats_orbital(best_fc, best_orb) and best_fc is not None:
        chosen.append(best_fc)

    src_label = "EDSM Failover" if dest_used_edsm else endpoint_name
    if not chosen:
        summary = (
            f"Live market math ({src_label}): NO profitable commodity exists from {orig_label} to any "
            f"pad-compatible station in {dest_system}. Tell the player honestly to fly empty rather than take a loss."
        )
    else:
        bucket_labels = {
            "orbital_port": "TOP ORBITAL PORT",
            "planetary": "HIGHER-PROFIT PLANETARY PORT/SETTLEMENT",
            "fleet_carrier": "HIGHER-PROFIT FLEET CARRIER",
        }
        pad_tag = " [Large-pad filtered]" if needs_large_pad else ""
        lines = [
            f"PROFIT-GATED TRADE OPTIONS ({src_label}{pad_tag} — Buy at {orig_label} -> Sell in {dest_system}):"
        ]
        for r in chosen:
            lbl = bucket_labels.get(r["bucket"], "OPTION")
            ls_part = f", {r['distance_ls']:,.0f} LS" if r.get("distance_ls") is not None else ""
            stype_part = f" ({r['station_type']}{ls_part})" if r.get("station_type") else ""
            trip_part = f" (~+{r['est_trip_profit']:,} cr total for {r['haul_qty']:,}t)" if r.get("est_trip_profit") else ""
            fc_note = ""
            if r["bucket"] == "fleet_carrier":
                age_txt = f"{r['market_age_hours']}h ago" if r.get("market_age_hours") is not None else "recently"
                fc_note = f" [FC updated {age_txt} — verify docking access]"
            lines.append(
                f"- {lbl}: {r['destination_station']}{stype_part} | {r['commodity']} | "
                f"Buy {r['buy_price']:,} cr (supply {r['supply']:,}) -> Sell {r['sell_price']:,} cr "
                f"(demand {r['demand']:,}) | Profit: +{r['profit_per_unit']:,} cr/t{trip_part}{fc_note}"
            )
        if dest_used_edsm:
            lines.append("NOTE: Served via EDSM failover (Spansh timed out); Fleet Carriers and pad-unverified Odyssey Settlements are omitted.")
        lines.append(
            "INSTRUCTION: Lead concisely with the Orbital Port option (if present) and present any listed "
            "Planetary or Fleet Carrier options as higher-profit alternatives with exact port names and profit/t."
        )
        summary = "\n".join(lines)

    canon_dest = chosen[0]["destination_station"] if len(chosen) == 1 else dest_system
    return {
        "status": "success",
        "source": src_label,
        "canonical_query": f"{orig_label} -> {canon_dest}",
        "reference_location": dest_system,
        "count": len(chosen),
        "results": chosen,
        "intel": summary,
    }


def _query_declarative_shopping_list(
    endpoint_spec: Dict[str, Any],
    query: str,
    location: str = "",
    telemetry_state: Optional[Dict[str, Any]] = None,
    orbital_only: bool = False,
    include_carriers: Optional[bool] = None,
    pad_size: str = "",
) -> Dict[str, Any]:
    """
    100% game-agnostic multi-item / project shopping-list station finder.
    Fetches nearby stations/vendors with full market tables in a single API call, then scores
    and ranks them by how many of the player's needed items they stock (plus distance).
    """
    timeout_sec = float(endpoint_spec.get("timeout_sec") or 12.0)
    endpoint_name = str(endpoint_spec.get("name") or endpoint_spec.get("url"))
    method = str(endpoint_spec.get("method") or "POST").upper().strip()
    tel = dict(telemetry_state or {})
    _apply_pad_override(tel, pad_size)

    # 1. Resolve target needed items: {canonical_lower: {"name": display_name, "needed": int}}
    raw_q = str(query or "").strip()
    generic_project_phrases = {
        "", "all", "project", "projects", "construction", "remaining", "shopping list",
        "resources", "materials", "needed", "active project", "my project", "our project",
        "construction project", "majority of resources", "project resources", "project materials",
    }
    needed_items: Dict[str, Dict[str, Any]] = {}
    project_label = ""

    use_active_projects = (
        raw_q.lower() in generic_project_phrases
        or ("project" in raw_q.lower() and "," not in raw_q)
        or ("construction" in raw_q.lower() and "," not in raw_q)
    )
    if use_active_projects:
        active_projs = tel.get("active_projects")
        if isinstance(active_projs, dict) and active_projs:
            # Prefer in-progress projects (newest first)
            ordered_p = sorted(
                [p for p in active_projs.values() if isinstance(p, dict) and not p.get("complete")],
                key=lambda p: float(p.get("updated_at") or 0.0),
                reverse=True,
            )
            if ordered_p:
                project_label = ", ".join(str(p.get("name") or "Project") for p in ordered_p[:3])
                # Subtract items already sitting in the player's cargo hold!
                cargo_by_name: Dict[str, int] = {}
                for cit in (tel.get("cargo_items") or []):
                    if isinstance(cit, dict) and cit.get("name"):
                        ck = str(cit["name"]).strip().lower()
                        try:
                            cargo_by_name[ck] = cargo_by_name.get(ck, 0) + max(0, int(cit.get("count") or 0))
                        except (TypeError, ValueError):
                            pass
                for p in ordered_p:
                    for r in (p.get("resources") or []):
                        if not isinstance(r, dict):
                            continue
                        rem = int(r.get("remaining") or 0)
                        rname = str(r.get("name") or "").strip()
                        if rem > 0 and rname:
                            key = rname.lower()
                            if key in needed_items:
                                needed_items[key]["needed"] += rem
                            else:
                                needed_items[key] = {"name": rname, "needed": rem}
                # Deduct on-board cargo quantities so we only search for unbought items
                for k in list(needed_items.keys()):
                    in_hold = cargo_by_name.get(k, 0)
                    if in_hold > 0:
                        left = needed_items[k]["needed"] - in_hold
                        if left <= 0:
                            needed_items.pop(k, None)
                        else:
                            needed_items[k]["needed"] = left
                if not needed_items and cargo_by_name:
                    return {
                        "status": "success",
                        "source": endpoint_name,
                        "canonical_query": f"project '{project_label}'",
                        "reference_location": str(location or tel.get("star_system") or ""),
                        "count": 0,
                        "results": [],
                        "intel": f"All remaining materials for project '{project_label}' are ALREADY in your cargo hold — ready to deliver!",
                    }
    if not needed_items and raw_q and raw_q.lower() not in generic_project_phrases:
        # Parse comma / semicolon / " and " separated list
        parts = [p.strip() for p in re.split(r"[,;]|\band\b", raw_q, flags=re.IGNORECASE) if p.strip()]
        for part in parts:
            key = part.lower()
            if key not in needed_items:
                needed_items[key] = {"name": part, "needed": 1}

    if not needed_items:
        return {
            "status": "error",
            "source": endpoint_name,
            "error": "No needed items found in active project tracker or query.",
        }

    # Optional canonicalization via value_resolver (e.g. "Aluminum" -> "Aluminium")
    if isinstance(endpoint_spec.get("value_resolver"), dict):
        remapped: Dict[str, Dict[str, Any]] = {}
        for item in needed_items.values():
            canon = _resolve_canonical_query(item["name"], endpoint_spec["value_resolver"], timeout_sec=timeout_sec)
            ckey = canon.lower()
            if ckey in remapped:
                remapped[ckey]["needed"] += item["needed"]
            else:
                remapped[ckey] = {"name": canon, "needed": item["needed"]}
        needed_items = remapped

    # 2. Resolve reference location
    effective_loc = str(location or "").strip()
    if not effective_loc or effective_loc.lower() in ("unknown", "current location"):
        tel_sys = str(tel.get("star_system") or "").strip()
        if tel_sys and tel_sys.lower() != "unknown":
            effective_loc = tel_sys
        else:
            effective_loc = str(endpoint_spec.get("default_location") or "").strip()

    ctx: Dict[str, Any] = {
        "query": raw_q,
        "location": effective_loc,
        "telemetry": tel,
    }
    url = _interpolate_str(str(endpoint_spec["url"]), ctx)
    payload = None
    if method in ("POST", "PUT", "PATCH") and endpoint_spec.get("body_template") is not None:
        payload = _render_template(endpoint_spec["body_template"], ctx)
        if isinstance(payload, dict) and payload.get("reference_system") in ("", None):
            payload.pop("reference_system", None)

    try:
        raw_resp = _http_json(
            url,
            method=method,
            payload=payload,
            timeout_sec=timeout_sec,
            headers=endpoint_spec.get("headers"),
        )
    except Exception as exc:
        logger.warning("Declarative shopping-list query failed (%s): %s", endpoint_name, exc)
        return {
            "status": "error",
            "source": endpoint_name,
            "reference_location": effective_loc,
            "error": str(exc),
        }

    results_path = str(endpoint_spec.get("results_path") or "results")
    stations = _get_nested_path(raw_resp, results_path, ctx=ctx) if results_path else raw_resp
    if isinstance(stations, dict):
        stations = [stations]
    elif not isinstance(stations, list):
        stations = []

    market_path = str(endpoint_spec.get("market_list_path") or "market")
    name_f = str(endpoint_spec.get("item_name_field") or "commodity")
    buy_f = str(endpoint_spec.get("buy_price_field") or "buy_price")
    supply_f = str(endpoint_spec.get("supply_field") or "supply")
    exclude_types = {str(t).strip().lower() for t in (endpoint_spec.get("exclude_station_types") or [])}
    default_excl_types = [str(t).strip().lower() for t in (endpoint_spec.get("default_exclude_station_types") or []) if str(t).strip()]
    allow_mentions = [str(t).strip().lower() for t in (endpoint_spec.get("allow_excluded_if_query_mentions") or []) if str(t).strip()]
    q_low_sl = str(query or "").lower()
    effective_orbital_only = bool(orbital_only)
    effective_include_carriers = (include_carriers is True) or (include_carriers is None and _query_mentions_carrier(raw_q))
    if effective_include_carriers and not effective_orbital_only:
        exclude_types = {t for t in exclude_types if "carrier" not in t}
    if default_excl_types and (effective_orbital_only or not (allow_mentions and any(m in q_low_sl for m in allow_mentions))):
        exclude_types.update(default_excl_types)
    sl_req_pad = _resolve_requested_pad(tel)

    scored: List[Dict[str, Any]] = []
    total_needed_kinds = len(needed_items)
    for stn in stations:
        if not isinstance(stn, dict):
            continue
        if effective_orbital_only and _classify_station_bucket(stn) != "orbital_port":
            continue
        if (not effective_include_carriers) and _classify_station_bucket(stn) == "fleet_carrier":
            continue
        stype = str(stn.get("type") or "").strip()
        stype_low = stype.lower()
        if stype_low and (stype_low in exclude_types or any(ex in stype_low for ex in exclude_types)):
            continue
        if sl_req_pad and not _station_supports_pad(stn, sl_req_pad):
            continue
        mkt = _get_nested_path(stn, market_path) or []
        if not isinstance(mkt, list) or not mkt:
            continue
        matched_list: List[Dict[str, Any]] = []
        full_cover = 0
        for m_item in mkt:
            if not isinstance(m_item, dict) or not m_item.get(name_f):
                continue
            mkey = str(m_item[name_f]).strip().lower()
            need_info = needed_items.get(mkey)
            if not need_info:
                continue
            try:
                buy_p = int(m_item.get(buy_f) or 0)
                supply = int(m_item.get(supply_f) or 0)
            except (TypeError, ValueError):
                continue
            if buy_p <= 0 or supply <= 0:
                continue
            covers = supply >= need_info["needed"]
            if covers:
                full_cover += 1
            matched_list.append({
                "name": need_info["name"],
                "needed": need_info["needed"],
                "supply": supply,
                "buy_price": buy_p,
                "covers_need": covers,
            })
        if not matched_list:
            continue
        matched_list.sort(key=lambda x: (-int(x["needed"]), x["buy_price"]))
        dist_ly = float(stn.get("distance") or 0.0)
        dist_ls = stn.get("distance_to_arrival")
        scored.append({
            "station": stn.get("name") or "Unknown Station",
            "system": stn.get("system_name") or "Unknown System",
            "station_type": stype,
            "distance_ly": round(dist_ly, 2),
            "distance_ls": round(float(dist_ls), 1) if isinstance(dist_ls, (int, float)) else None,
            "large_pads": stn.get("large_pads"),
            "medium_pads": stn.get("medium_pads"),
            "matched_count": len(matched_list),
            "total_needed": total_needed_kinds,
            "full_cover_count": full_cover,
            "matched_items": matched_list,
        })

    scored.sort(key=lambda s: (-s["matched_count"], -s["full_cover_count"], s["distance_ly"]))
    max_results = max(1, min(10, int(endpoint_spec.get("max_results") or 5)))
    top_stations = scored[:max_results]

    scope_lbl = f"project '{project_label}'" if project_label else f"{total_needed_kinds} requested items"
    if not top_stations:
        summary = f"Multi-item station search ({endpoint_name}) for {scope_lbl} near '{effective_loc}' found 0 nearby stocking stations."
    else:
        lines = [
            f"Best one-stop stations ({endpoint_name}) for {scope_lbl} ({total_needed_kinds} needed items) near '{effective_loc}':"
        ]
        for idx, s in enumerate(top_stations, 1):
            ls_str = f", {s['distance_ls']} LS" if s.get("distance_ls") is not None else ""
            pad_str = f" | L-pads: {s['large_pads']}" if s.get("large_pads") is not None else ""
            items_txt = ", ".join(
                f"{it['name']} (need {it['needed']:,} / supply {it['supply']:,} @ {it['buy_price']:,} CR)"
                for it in s["matched_items"][:10]
            )
            if len(s["matched_items"]) > 10:
                items_txt += f", +{len(s['matched_items']) - 10} more"
            lines.append(
                f"{idx}. {s['station']} ({s['system']}) — {s['distance_ly']} LY{ls_str}{pad_str} | "
                f"Stocks {s['matched_count']}/{s['total_needed']} items: {items_txt}"
            )
        summary = "\n".join(lines)

    return {
        "status": "success",
        "source": endpoint_name,
        "canonical_query": scope_lbl,
        "reference_location": effective_loc,
        "count": len(top_stations),
        "results": top_stations,
        "intel": summary,
    }


def query_declarative_intel(
    endpoint_spec: Dict[str, Any],
    query: str,
    location: str = "",
    telemetry_state: Optional[Dict[str, Any]] = None,
    origin_station: str = "",
    origin_system: str = "",
    destination_station: str = "",
    destination_system: str = "",
    cargo_tons: Optional[int] = None,
    orbital_only: bool = False,
    include_carriers: Optional[bool] = None,
    pad_size: str = "",
) -> Dict[str, Any]:
    """
    Executes a single declarative REST intel endpoint from `.solenethmodule.json`.
    Supports standard search/feed endpoints, `mode: "trade_pair"` station-to-station profit comparison,
    and `mode: "shopping_list"` multi-commodity / project one-stop-shop station ranking.
    Returns `{status, source, canonical_query, reference_location, results, intel}`.
    """
    if not isinstance(endpoint_spec, dict) or not endpoint_spec.get("url"):
        return {"status": "error", "error": "Invalid intel endpoint specification."}

    ep_mode = str(endpoint_spec.get("mode") or "").strip().lower()
    if ep_mode == "trade_pair":
        return _query_declarative_trade_pair(
            endpoint_spec=endpoint_spec,
            query=query,
            location=location,
            telemetry_state=telemetry_state,
            origin_station_arg=origin_station,
            origin_system_arg=origin_system,
            destination_station_arg=destination_station,
            destination_system_arg=destination_system,
            cargo_tons_arg=cargo_tons,
        )
    if ep_mode == "shopping_list":
        return _query_declarative_shopping_list(
            endpoint_spec=endpoint_spec,
            query=query,
            location=location,
            telemetry_state=telemetry_state,
            orbital_only=orbital_only,
            include_carriers=include_carriers,
            pad_size=pad_size,
        )

    timeout_sec = float(endpoint_spec.get("timeout_sec") or 10.0)
    endpoint_name = str(endpoint_spec.get("name") or endpoint_spec.get("url"))
    method = str(endpoint_spec.get("method") or "GET").upper().strip()

    # Optional canonicalization (e.g. "Liquid Oxygen" -> "Liquid oxygen")
    canonical_query = query.strip()
    if isinstance(endpoint_spec.get("value_resolver"), dict):
        canonical_query = _resolve_canonical_query(
            canonical_query, endpoint_spec["value_resolver"], timeout_sec=timeout_sec
        )

    # Resolve location fallback (use default_location from spec if live location unknown)
    tel = dict(telemetry_state or {})
    pad_norm = _apply_pad_override(tel, pad_size)
    effective_loc = str(location or "").strip()
    if not effective_loc or effective_loc.lower() in ("unknown", "current location"):
        effective_loc = str(endpoint_spec.get("default_location") or "").strip()

    q_low = str(query or "").lower()
    allow_mentions = [
        str(t).strip().lower()
        for t in (endpoint_spec.get("allow_excluded_if_query_mentions") or [])
        if str(t).strip()
    ]
    mentions_excluded = bool(allow_mentions and any(tok in q_low for tok in allow_mentions))
    effective_orbital_only = bool(orbital_only)
    effective_include_carriers = (include_carriers is True) or (
        include_carriers is None and _query_mentions_carrier(query)
    )

    ctx: Dict[str, Any] = {
        "query": query.strip(),
        "canonical_query": canonical_query,
        "query_encoded": urllib.parse.quote(canonical_query),
        "location": effective_loc,
        "location_encoded": urllib.parse.quote(effective_loc),
        "telemetry": tel,
        "orbital_only": effective_orbital_only,
        "include_carriers": effective_include_carriers,
        "npc_stations_only": (not effective_orbital_only) and (not effective_include_carriers) and (not mentions_excluded),
    }

    url = _interpolate_str(str(endpoint_spec["url"]), ctx)
    if isinstance(endpoint_spec.get("query_params"), dict):
        rendered_params = _render_template(endpoint_spec["query_params"], ctx)
        clean_params = {k: str(v) for k, v in rendered_params.items() if v is not None and v != ""}
        if clean_params:
            sep = "&" if "?" in url else "?"
            url = f"{url}{sep}{urllib.parse.urlencode(clean_params)}"

    payload = None
    if method in ("POST", "PUT", "PATCH") and endpoint_spec.get("body_template") is not None:
        payload = _render_template(endpoint_spec["body_template"], ctx)
        # Drop empty reference_system if location was unknown
        if isinstance(payload, dict) and payload.get("reference_system") in ("", None):
            payload.pop("reference_system", None)

    if _is_host_tripped(url):
        return {
            "status": "error",
            "error_type": "network_timeout",
            "source": endpoint_name,
            "canonical_query": canonical_query,
            "reference_location": effective_loc or location,
            "error": f"Skipped query to {endpoint_name} because host recently timed out.",
        }

    try:
        raw_resp = _http_json(
            url,
            method=method,
            payload=payload,
            timeout_sec=timeout_sec,
            headers=endpoint_spec.get("headers"),
        )
        _clear_host(url)
    except Exception as e:
        if _is_timeout_error(e):
            _trip_host(url)
        logger.warning("Declarative intel query failed (%s): %s", endpoint_name, e)
        err_res: Dict[str, Any] = {
            "status": "error",
            "source": endpoint_name,
            "canonical_query": canonical_query,
            "reference_location": effective_loc or location,
            "error": str(e),
        }
        if _is_timeout_error(e):
            err_res["error_type"] = "network_timeout"
        return err_res

    results_path = str(endpoint_spec.get("results_path") or "")
    raw_items = _get_nested_path(raw_resp, results_path, ctx=ctx) if results_path else raw_resp
    if isinstance(raw_items, dict):
        raw_items = [raw_items]
    elif not isinstance(raw_items, list):
        raw_items = []

    max_results = max(1, min(15, int(endpoint_spec.get("max_results") or 5)))
    field_map = endpoint_spec.get("result_fields") if isinstance(endpoint_spec.get("result_fields"), dict) else None
    strip_html = bool(endpoint_spec.get("strip_html", False))
    max_field_chars = max(0, int(endpoint_spec.get("max_field_chars") or 0))
    enforce_pad = bool(endpoint_spec.get("enforce_pad_filter", False))
    req_pad = _resolve_requested_pad(tel)
    def_excl = [str(t).strip().lower() for t in (endpoint_spec.get("default_exclude_station_types") or []) if str(t).strip()]
    excl_types = [str(t).strip().lower() for t in (endpoint_spec.get("exclude_station_types") or []) if str(t).strip()]
    active_excl: List[str] = []
    if effective_orbital_only or not mentions_excluded:
        active_excl.extend(def_excl)
    if effective_orbital_only or not effective_include_carriers:
        active_excl.extend(excl_types)

    filtered_items: List[Dict[str, Any]] = []
    for item in raw_items:
        if not isinstance(item, dict):
            filtered_items.append(item)
            continue
        stype_low = str(item.get("type") or item.get("station_type") or "").strip().lower()
        is_station_row = bool(stype_low or "large_pads" in item or "medium_pads" in item or "has_large_pad" in item)
        if is_station_row and effective_orbital_only and _classify_station_bucket(item) != "orbital_port":
            continue
        if is_station_row and (not effective_include_carriers) and _classify_station_bucket(item) == "fleet_carrier":
            continue
        if active_excl and stype_low and any(ex in stype_low for ex in active_excl):
            continue
        if is_station_row and (enforce_pad or req_pad == "L" or bool(pad_norm)) and req_pad:
            if not _station_supports_pad(item, req_pad):
                continue
        filtered_items.append(item)

    extracted_items: List[Dict[str, Any]] = []
    for item in filtered_items[:max_results]:
        if field_map:
            row: Dict[str, Any] = {}
            for out_key, path_expr in field_map.items():
                val = _get_nested_path(item, str(path_expr), ctx=ctx)
                if val is not None:
                    row[out_key] = _clean_intel_field(val, strip_html=strip_html, max_chars=max_field_chars)
            if isinstance(item, dict) and (enforce_pad or req_pad) and ("type" in item or "station_type" in item or "large_pads" in item):
                if "pad_size" not in row:
                    row["pad_size"] = _resolve_station_pad(item)
            extracted_items.append(row)
        elif isinstance(item, dict):
            extracted_items.append(item)
        else:
            extracted_items.append({"value": item})

    summary_text = _format_structured_summary(
        endpoint_name=endpoint_name,
        query=query,
        canonical_query=canonical_query,
        location=effective_loc or location or "Unknown",
        items=extracted_items,
    )

    return {
        "status": "success",
        "source": endpoint_name,
        "canonical_query": canonical_query,
        "reference_location": effective_loc or location,
        "count": len(extracted_items),
        "results": extracted_items,
        "intel": summary_text,
    }
