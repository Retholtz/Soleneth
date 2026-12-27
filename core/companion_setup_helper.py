"""
core/companion_setup_helper.py - Phone / Tablet Companion Deck Setup Diagnostics & Sanitizers.

Provides:
- Safe URL & Cloudflare Named Tunnel token sanitizers (prevents `/companion/companion` 404s
  and strips pasted `cloudflared.exe service install ...` command prefixes).
- Best-effort active VPN adapter detection to warn LAN-mode users.
- Structured multi-layer connection diagnostics for LAN Only, Cloudflare Quick Tunnel,
  and Cloudflare Named (Static) Tunnel modes.
"""

import os
import re
import sys
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import urlparse

import psutil
import requests

VPN_INTERFACE_KEYWORDS: Tuple[str, ...] = (
    "wireguard",
    "nordlynx",
    "nordvpn",
    "mullvad",
    "tailscale",
    "zerotier",
    "proton",
    "openvpn",
    "tap-windows",
    "wintun",
    "expressvpn",
    "pia",
    "surfshark",
    "cisco anyconnect",
    "fortinet",
    "globalprotect",
    "vpn",
)

_INSTALL_CMD_PREFIX_RE = re.compile(
    r"^(?:cloudflared(?:\.exe)?\s+service\s+install\s+)",
    re.IGNORECASE,
)


def sanitize_named_tunnel_url(raw_url: Any) -> Tuple[str, Optional[str]]:
    """
    Normalizes a Cloudflare Named Tunnel base URL:
    - Trims whitespace and trailing slashes.
    - Strips accidental trailing `/companion` suffix to prevent `/companion/companion` 404s.
    - Requires `https://` scheme and a valid hostname.
    """
    s = str(raw_url or "").strip().strip('"').strip("'").strip()
    if not s:
        return "", None

    s = s.rstrip("/")
    # Remove accidental /companion (or /companion/) suffix (case-insensitive)
    if s.lower().endswith("/companion"):
        s = s[: -len("/companion")].rstrip("/")

    if not s.lower().startswith("https://"):
        return "", "Static Public URL must start with https://"

    parsed = urlparse(s)
    if parsed.scheme.lower() != "https" or not parsed.hostname:
        return "", "Enter a valid https:// domain (for example, https://deck.yourdomain.com)."

    # Keep only scheme://netloc(+optional base path if user uses a subpath)
    cleaned = f"https://{parsed.netloc}{parsed.path}".rstrip("/")
    return cleaned, None


def sanitize_cloudflare_tunnel_token(raw_token: Any) -> Tuple[str, Optional[str]]:
    """
    Extracts and validates a Cloudflare Named Tunnel token.
    Automatically strips surrounding quotes and a pasted `cloudflared(.exe) service install ` prefix.
    """
    s = str(raw_token or "").strip().strip('"').strip("'").strip()
    if not s:
        return "", "Tunnel token cannot be empty."

    s = _INSTALL_CMD_PREFIX_RE.sub("", s).strip().strip('"').strip("'").strip()
    # Handle if user copied something like `... --token eyJh...`
    if "--token" in s:
        parts = s.split("--token", 1)
        s = parts[1].strip().strip('"').strip("'").strip()

    if not s:
        return "", "Tunnel token cannot be empty."

    if any(ch.isspace() for ch in s):
        return "", "Paste only the tunnel token string (starting with eyJh...), without extra command flags."

    return s, None


def detect_active_vpn_adapters() -> List[str]:
    """Returns a sorted list of active (isup=True) network interface names that look like VPN tunnels."""
    if os.environ.get("SOLENETH_TESTING") == "1" or "unittest" in sys.modules:
        return []
    found: List[str] = []
    try:
        stats = psutil.net_if_stats() or {}
        for if_name, if_stat in stats.items():
            if not getattr(if_stat, "isup", False):
                continue
            low = str(if_name or "").strip().lower()
            if any(kw in low for kw in VPN_INTERFACE_KEYWORDS):
                found.append(str(if_name))
    except Exception:
        return []
    return sorted(found)


def _strip_token_query(url: str) -> str:
    raw = str(url or "").strip()
    if not raw:
        return ""
    return raw.split("?", 1)[0].rstrip("/")


def run_companion_connection_check(
    status: Optional[Dict[str, Any]],
    tunnel_mgr: Any = None,
    http_get: Optional[Callable[..., Any]] = None,
    vpn_detector: Optional[Callable[[], List[str]]] = None,
) -> Dict[str, Any]:
    """
    Runs structured multi-layer diagnostics for the Companion Deck based on the active access mode.
    Never includes raw tunnel tokens or session tokens in returned detail strings.
    """
    st = status if isinstance(status, dict) else {}
    mode = str(st.get("connection_mode") or "lan_only").strip().lower()
    if mode not in ("lan_only", "cloudflare_quick", "cloudflare_named"):
        mode = "lan_only"

    enabled = bool(st.get("enabled", False))
    running = bool(st.get("running", False))
    port = int(st.get("port", 8765) or 8765)
    getter = http_get if callable(http_get) else requests.get
    detect_vpn = vpn_detector if callable(vpn_detector) else detect_active_vpn_adapters

    checks: List[Dict[str, str]] = []
    vpn_adapters: List[str] = []

    # 1. Local Companion server check
    if not enabled:
        checks.append({
            "id": "server",
            "label": "Local Companion Server",
            "status": "error",
            "detail": "Companion Deck Server is currently disabled. Enable it in Step 1 first.",
        })
    elif not running:
        err = str(st.get("error") or "").strip()
        checks.append({
            "id": "server",
            "label": "Local Companion Server",
            "status": "error",
            "detail": f"Server is not running yet.{(' ' + err) if err else ''}",
        })
    else:
        local_url = f"http://127.0.0.1:{port}/companion"
        try:
            resp = getter(local_url, timeout=2.5, allow_redirects=False)
            code = int(getattr(resp, "status_code", 0) or 0)
            if code in (200, 301, 302, 303, 307, 308, 401, 403):
                checks.append({
                    "id": "server",
                    "label": "Local Companion Server",
                    "status": "ok",
                    "detail": f"Listening locally on port {port} (HTTP {code}).",
                })
            else:
                checks.append({
                    "id": "server",
                    "label": "Local Companion Server",
                    "status": "warning",
                    "detail": f"Local loopback responded with unexpected HTTP {code} on port {port}.",
                })
        except Exception as exc:
            checks.append({
                "id": "server",
                "label": "Local Companion Server",
                "status": "error",
                "detail": f"Could not reach http://127.0.0.1:{port}/companion ({str(exc)[:140]}).",
            })

    # 2. Mode-specific checks
    if mode == "lan_only":
        fw = st.get("firewall") if isinstance(st.get("firewall"), dict) else {}
        if fw.get("blocked"):
            checks.append({
                "id": "firewall",
                "label": "Windows Firewall",
                "status": "error",
                "detail": "Blocked by Windows Firewall. Click 'Allow in Windows Firewall' above to add a Private-network rule.",
            })
        elif fw.get("allowed"):
            checks.append({
                "id": "firewall",
                "label": "Windows Firewall",
                "status": "ok",
                "detail": f"Inbound access allowed for port {port}.",
            })
        elif fw.get("supported", True) is False:
            checks.append({
                "id": "firewall",
                "label": "Windows Firewall",
                "status": "info",
                "detail": str(fw.get("message") or "Firewall check not required on this OS."),
            })
        else:
            checks.append({
                "id": "firewall",
                "label": "Windows Firewall",
                "status": "warning",
                "detail": "No inbound rule detected yet. Click 'Allow in Windows Firewall' if your phone cannot connect.",
            })

        try:
            vpn_adapters = list(detect_vpn() or [])
        except Exception:
            vpn_adapters = []
        if vpn_adapters:
            joined = ", ".join(vpn_adapters[:4])
            checks.append({
                "id": "vpn",
                "label": "VPN Interference Check",
                "status": "warning",
                "detail": (
                    f"Active VPN adapter detected ({joined}). Exclude Soleneth via Split Tunneling, "
                    "turn off the VPN while using LAN mode, or switch to Cloudflare Tunnel."
                ),
            })
        else:
            checks.append({
                "id": "vpn",
                "label": "VPN Interference Check",
                "status": "ok",
                "detail": "No active VPN adapter detected.",
            })
    else:
        tunnel = st.get("tunnel") if isinstance(st.get("tunnel"), dict) else {}
        t_status = str(tunnel.get("status") or "stopped").strip().lower()
        t_err = str(tunnel.get("error") or "").strip()
        named_url = str(st.get("named_tunnel_url") or "").strip().rstrip("/")
        has_token = bool(st.get("has_tunnel_token", False))

        if mode == "cloudflare_named":
            if not named_url:
                checks.append({
                    "id": "tunnel",
                    "label": "Static Tunnel Configuration",
                    "status": "error",
                    "detail": "Missing Static Public URL. Enter your https:// domain (without /companion) and click Save URL.",
                })
            elif not has_token:
                checks.append({
                    "id": "tunnel",
                    "label": "Static Tunnel Configuration",
                    "status": "error",
                    "detail": "Missing Cloudflare Tunnel Token. Paste your eyJh... token and click Save Token.",
                })
            elif t_status == "running":
                checks.append({
                    "id": "tunnel",
                    "label": "Cloudflare Tunnel Process",
                    "status": "ok",
                    "detail": "cloudflared is connected and running.",
                })
            elif t_status in ("downloading", "starting"):
                checks.append({
                    "id": "tunnel",
                    "label": "Cloudflare Tunnel Process",
                    "status": "info",
                    "detail": f"Tunnel is currently {t_status}... try checking again in a few seconds.",
                })
            else:
                bin_hint = ""
                if tunnel_mgr is not None and hasattr(tunnel_mgr, "find_binary"):
                    try:
                        if not tunnel_mgr.find_binary():
                            bin_hint = " (cloudflared binary not downloaded yet)"
                    except Exception:
                        pass
                checks.append({
                    "id": "tunnel",
                    "label": "Cloudflare Tunnel Process",
                    "status": "error",
                    "detail": f"Tunnel is {t_status}{bin_hint}.{(' ' + t_err) if t_err else ''}",
                })
        else:
            if t_status == "running":
                checks.append({
                    "id": "tunnel",
                    "label": "Cloudflare Quick Tunnel",
                    "status": "ok",
                    "detail": "cloudflared Quick Tunnel is running.",
                })
            elif t_status in ("downloading", "starting"):
                checks.append({
                    "id": "tunnel",
                    "label": "Cloudflare Quick Tunnel",
                    "status": "info",
                    "detail": f"Quick Tunnel is currently {t_status}... wait a moment for the public URL.",
                })
            else:
                checks.append({
                    "id": "tunnel",
                    "label": "Cloudflare Quick Tunnel",
                    "status": "error",
                    "detail": f"Quick Tunnel is {t_status}.{(' ' + t_err) if t_err else ''}",
                })

        # Public HTTPS reachability probe
        raw_base = named_url if mode == "cloudflare_named" else str(tunnel.get("public_url") or "").strip().rstrip("/")
        if raw_base and t_status == "running":
            probe_url = f"{_strip_token_query(raw_base)}/companion"
            try:
                resp = getter(probe_url, timeout=6.0, allow_redirects=True)
                code = int(getattr(resp, "status_code", 0) or 0)
                if code in (200, 301, 302, 303, 307, 308, 401, 403):
                    checks.append({
                        "id": "public_url",
                        "label": "Public HTTPS Reachability",
                        "status": "ok",
                        "detail": f"Public HTTPS endpoint is live and reachable! (HTTP {code})",
                    })
                elif code == 502:
                    checks.append({
                        "id": "public_url",
                        "label": "Public HTTPS Reachability",
                        "status": "error",
                        "detail": (
                            f"502 Bad Gateway — in Cloudflare Routes, make sure Service URL uses "
                            f"http://localhost:{port} (NOT https://) and Soleneth server is enabled."
                        ),
                    })
                elif code == 404:
                    checks.append({
                        "id": "public_url",
                        "label": "Public HTTPS Reachability",
                        "status": "error",
                        "detail": (
                            "404 Not Found — check that Static Public URL does not end in /companion "
                            "and that the Cloudflare route matches."
                        ),
                    })
                else:
                    checks.append({
                        "id": "public_url",
                        "label": "Public HTTPS Reachability",
                        "status": "warning",
                        "detail": f"Public URL responded with HTTP {code}.",
                    })
            except Exception as exc:
                err_txt = str(exc or "")
                low = err_txt.lower()
                if any(tok in low for tok in ("nameresolutionerror", "getaddrinfo", "nodename", "nxdomain", "name or service not known", "failed to resolve")):
                    checks.append({
                        "id": "public_url",
                        "label": "Public HTTPS Reachability",
                        "status": "error",
                        "detail": (
                            "Domain DNS not resolving yet — verify the Published Application route is saved in "
                            "Cloudflare, or flush DNS / toggle Airplane Mode on your phone."
                        ),
                    })
                else:
                    checks.append({
                        "id": "public_url",
                        "label": "Public HTTPS Reachability",
                        "status": "warning",
                        "detail": f"Could not reach public URL yet ({err_txt[:160]}).",
                    })

    # Compute overall status & summary
    statuses = [c["status"] for c in checks]
    if "error" in statuses:
        overall = "error"
        first_err = next((c["detail"] for c in checks if c["status"] == "error"), "Check issues below.")
        summary = first_err
    elif "warning" in statuses:
        overall = "warning"
        first_warn = next((c["detail"] for c in checks if c["status"] == "warning"), "Review warnings below.")
        summary = first_warn
    elif "info" in statuses and not all(s in ("ok", "info") for s in statuses):
        overall = "warning"
        summary = "Connection is still starting up..."
    elif "info" in statuses:
        overall = "warning"
        summary = "Tunnel is starting up — wait a few seconds and check again."
    else:
        overall = "ok"
        summary = "All checks passed! Ready to pair your phone or tablet."

    return {
        "mode": mode,
        "overall": overall,
        "summary": summary,
        "vpn_adapters": vpn_adapters,
        "checks": checks,
    }
