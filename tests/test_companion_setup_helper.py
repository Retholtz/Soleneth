import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from core.companion_setup_helper import (
    run_companion_connection_check,
    sanitize_cloudflare_tunnel_token,
    sanitize_named_tunnel_url,
)


class TestCompanionSanitizers(unittest.TestCase):
    def test_sanitize_named_tunnel_url(self):
        self.assertEqual(sanitize_named_tunnel_url("https://deck.example.com"), ("https://deck.example.com", None))
        self.assertEqual(sanitize_named_tunnel_url("https://deck.example.com/"), ("https://deck.example.com", None))
        self.assertEqual(sanitize_named_tunnel_url("https://deck.example.com/companion"), ("https://deck.example.com", None))
        self.assertEqual(sanitize_named_tunnel_url("  https://deck.example.com/companion/  "), ("https://deck.example.com", None))
        self.assertEqual(sanitize_named_tunnel_url(""), ("", None))

        url, err = sanitize_named_tunnel_url("http://deck.example.com")
        self.assertEqual(url, "")
        self.assertIsNotNone(err)

        url, err = sanitize_named_tunnel_url("https://")
        self.assertEqual(url, "")
        self.assertIsNotNone(err)

    def test_sanitize_cloudflare_tunnel_token(self):
        tok = "eyJhIjoiYWJjZGVmIiwidCI6IjEyMzQ1NiJ9"
        self.assertEqual(sanitize_cloudflare_tunnel_token(tok), (tok, None))
        self.assertEqual(sanitize_cloudflare_tunnel_token(f'  "{tok}"  '), (tok, None))
        self.assertEqual(sanitize_cloudflare_tunnel_token(f"cloudflared.exe service install {tok}"), (tok, None))
        self.assertEqual(sanitize_cloudflare_tunnel_token(f"cloudflared service install {tok}"), (tok, None))
        self.assertEqual(sanitize_cloudflare_tunnel_token(f"cloudflared tunnel run --token {tok}"), (tok, None))

        self.assertIsNotNone(sanitize_cloudflare_tunnel_token("")[1])
        self.assertIsNotNone(sanitize_cloudflare_tunnel_token("bad token with spaces")[1])


class TestCompanionConnectionChecks(unittest.TestCase):
    def _resp(self, code):
        return SimpleNamespace(status_code=code)

    def test_lan_mode_ok_firewall_blocked_and_vpn_warning(self):
        base = {
            "enabled": True,
            "running": True,
            "connection_mode": "lan_only",
            "port": 8765,
            "firewall": {"supported": True, "allowed": True, "blocked": False, "message": "Allowed"},
        }
        res_ok = run_companion_connection_check(base, http_get=lambda *a, **k: self._resp(200), vpn_detector=lambda: [])
        self.assertEqual(res_ok["overall"], "ok")

        blocked = dict(base, firewall={"supported": True, "allowed": False, "blocked": True, "message": "Blocked"})
        res_blk = run_companion_connection_check(blocked, http_get=lambda *a, **k: self._resp(200), vpn_detector=lambda: [])
        self.assertEqual(res_blk["overall"], "error")
        self.assertEqual(next(c["status"] for c in res_blk["checks"] if c["id"] == "firewall"), "error")

        res_vpn = run_companion_connection_check(base, http_get=lambda *a, **k: self._resp(200), vpn_detector=lambda: ["NordLynx"])
        self.assertEqual(res_vpn["overall"], "warning")
        vpn_check = next(c for c in res_vpn["checks"] if c["id"] == "vpn")
        self.assertIn("NordLynx", vpn_check["detail"])
        self.assertIn("Split Tunneling", vpn_check["detail"])

    def test_quick_tunnel_states(self):
        running = {
            "enabled": True,
            "running": True,
            "connection_mode": "cloudflare_quick",
            "port": 8765,
            "tunnel": {"status": "running", "public_url": "https://abc.trycloudflare.com"},
        }
        res_ok = run_companion_connection_check(running, http_get=lambda *a, **k: self._resp(200))
        self.assertEqual(res_ok["overall"], "ok")

        starting = dict(running, tunnel={"status": "starting", "public_url": None})
        res_start = run_companion_connection_check(starting, http_get=lambda *a, **k: self._resp(200))
        self.assertEqual(next(c["status"] for c in res_start["checks"] if c["id"] == "tunnel"), "info")

    def test_named_tunnel_diagnostics(self):
        missing = {
            "enabled": True,
            "running": True,
            "connection_mode": "cloudflare_named",
            "port": 8765,
            "named_tunnel_url": "",
            "has_tunnel_token": False,
            "tunnel": {"status": "stopped"},
        }
        res_miss = run_companion_connection_check(missing, http_get=lambda *a, **k: self._resp(200))
        self.assertEqual(res_miss["overall"], "error")

        live = {
            "enabled": True,
            "running": True,
            "connection_mode": "cloudflare_named",
            "port": 8765,
            "named_tunnel_url": "https://deck.example.com",
            "has_tunnel_token": True,
            "tunnel": {"status": "running", "public_url": "https://deck.example.com"},
        }

        def fake_get_502(url, **kw):
            return self._resp(200 if "127.0.0.1" in url else 502)

        res_502 = run_companion_connection_check(live, http_get=fake_get_502)
        self.assertEqual(res_502["overall"], "error")
        self.assertIn("http://localhost:8765", next(c["detail"] for c in res_502["checks"] if c["id"] == "public_url"))

        def fake_get_404(url, **kw):
            return self._resp(200 if "127.0.0.1" in url else 404)

        res_404 = run_companion_connection_check(live, http_get=fake_get_404)
        self.assertEqual(res_404["overall"], "error")
        self.assertIn("/companion", next(c["detail"] for c in res_404["checks"] if c["id"] == "public_url"))

        def fake_get_dns(url, **kw):
            if "127.0.0.1" in url:
                return self._resp(200)
            raise ConnectionError("NameResolutionError: getaddrinfo failed")

        res_dns = run_companion_connection_check(live, http_get=fake_get_dns)
        self.assertEqual(res_dns["overall"], "error")
        self.assertIn("DNS", next(c["detail"] for c in res_dns["checks"] if c["id"] == "public_url"))

        res_ok = run_companion_connection_check(live, http_get=lambda *a, **k: self._resp(200))
        self.assertEqual(res_ok["overall"], "ok")


class TestCompanionBridgeSanitizing(unittest.TestCase):
    def test_bridge_strips_companion_suffix_and_install_prefix(self):
        from core.gui_bridge import GuiBridge

        with tempfile.TemporaryDirectory() as tmpdir:
            cfg_path = os.path.join(tmpdir, "config.json")
            fake_engine = MagicMock()
            fake_engine.is_running = False
            fake_engine.game_mgr = MagicMock()
            fake_engine.program_mgr = MagicMock()
            fake_engine.audio = None
            bridge = GuiBridge(config_path=cfg_path, engine=fake_engine)
            bridge._companion_vault = MagicMock()
            bridge._companion_vault.save_secret.return_value = True

            with patch.object(bridge, "_apply_companion_runtime_state"), \
                 patch.object(bridge, "_build_companion_status_dict", return_value={"ok": True}):
                res_url = bridge.set_companion_connection_mode("cloudflare_named", "https://deck.example.com/companion/")
                self.assertTrue(res_url["success"])
                self.assertEqual(bridge._config["companion_deck"]["named_tunnel_url"], "https://deck.example.com")

                raw_tok = "eyJhIjoiMTIzNDU2In0"
                res_tok = bridge.save_companion_tunnel_token(f"cloudflared.exe service install {raw_tok}")
                self.assertTrue(res_tok["success"])
                bridge._companion_vault.save_secret.assert_called_once_with(
                    "companion_cloudflare_tunnel_token",
                    raw_tok,
                )


if __name__ == "__main__":
    unittest.main()
