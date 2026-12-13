"""
Unit tests for Ed25519 Signature Verification, OTA Precedence Loading,
Tier 2 Tamper Isolation, and Safe Staged Module Sync.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

import core.game_extensions as ge
from core.module_manager import ModuleManager


def _sign_extension_dir(ext_dir: Path, module_id: str, priv_key: Ed25519PrivateKey, write_sig: bool = True) -> dict:
    files_map = {}
    for root, dirs, filenames in os.walk(ext_dir):
        dirs[:] = [d for d in dirs if d != "__pycache__"]
        for fname in sorted(filenames):
            if fname.endswith(".py"):
                fp = Path(root) / fname
                rel = fp.relative_to(ext_dir).as_posix()
                files_map[rel] = hashlib.sha256(fp.read_bytes()).hexdigest()

    payload = {
        "schema_version": 1,
        "module_id": module_id,
        "algorithm": "ed25519",
        "files": files_map,
    }
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    sig_b64 = base64.b64encode(priv_key.sign(canonical)).decode("ascii")
    manifest = {**payload, "signature": sig_b64}
    if write_sig:
        (ext_dir / "extension.sig.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return manifest


def _pub_b64(priv_key: Ed25519PrivateKey) -> str:
    raw_pub = priv_key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    return base64.b64encode(raw_pub).decode("ascii")


class TestSignedExtensions(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.synced_dir = self.root / "synced_modules"
        self.tier2_dir = self.root / "tier2_extensions"
        self.bundled_dir = self.root / "bundled_modules"
        self.synced_dir.mkdir(parents=True, exist_ok=True)
        self.tier2_dir.mkdir(parents=True, exist_ok=True)
        self.bundled_dir.mkdir(parents=True, exist_ok=True)

        self.priv = Ed25519PrivateKey.generate()
        self.pub_b64 = _pub_b64(self.priv)

    def tearDown(self):
        ge.invalidate_extension_cache("test_sim")
        self._tmp.cleanup()

    def _write_sample_extension(self, base_dir: Path, module_id: str, version_tag: str) -> Path:
        mod_dir = base_dir / module_id
        mod_dir.mkdir(parents=True, exist_ok=True)
        (mod_dir / "helper.py").write_text(
            f'TAG = "{version_tag}"\n',
            encoding="utf-8",
        )
        (mod_dir / "extension.py").write_text(
            "from core.game_extensions import GameExtension\n"
            "from .helper import TAG\n\n"
            "class SampleExt(GameExtension):\n"
            f'    module_id = "{module_id}"\n'
            "    version = TAG\n",
            encoding="utf-8",
        )
        return mod_dir

    def test_valid_ed25519_signature_auto_trusts_and_overrides_bundled_fallback(self):
        # Bundled v1.0.0 vs Signed OTA v2.0.0
        self._write_sample_extension(self.bundled_dir, "test_sim", "bundled-1.0.0")
        ota_dir = self._write_sample_extension(self.synced_dir, "test_sim", "ota-2.0.0")
        _sign_extension_dir(ota_dir, "test_sim", self.priv)

        with patch.object(ge, "OFFICIAL_PUBLIC_KEY_B64", self.pub_b64):
            ok, msg = ge.verify_signed_extension_dir(ota_dir, "test_sim")
            self.assertTrue(ok, msg)

            ext = ge.load_game_extension(
                "test_sim",
                base_dir=str(self.tier2_dir),
                synced_dir=str(self.synced_dir),
                bundled_dir=str(self.bundled_dir),
            )
            self.assertIsNotNone(ext)
            self.assertEqual(ext.version, "ota-2.0.0")

            sub = ge.load_extension_submodule(
                "test_sim",
                "helper",
                synced_dir=str(self.synced_dir),
                ext_base_dir=str(self.tier2_dir),
                bundled_dir=str(self.bundled_dir),
            )
            self.assertIsNotNone(sub)
            self.assertEqual(sub.TAG, "ota-2.0.0")

            listed = ge.list_all_game_extensions(
                base_dir=str(self.tier2_dir),
                synced_dir=str(self.synced_dir),
                bundled_dir=str(self.bundled_dir),
            )
            entry = next(x for x in listed if x["module_id"] == "test_sim")
            self.assertEqual(entry["trust_tier"], "official_signed")
            self.assertEqual(entry["trust_badge"], "Official Signed (Auto-Trusted)")
            self.assertTrue(entry["auto_trusted"])

    def test_tamper_detection_blocks_auto_trust(self):
        self._write_sample_extension(self.bundled_dir, "test_sim", "bundled-1.0.0")
        ota_dir = self._write_sample_extension(self.synced_dir, "test_sim", "ota-2.0.0")
        _sign_extension_dir(ota_dir, "test_sim", self.priv)

        # Flip 1 byte in helper.py after signing
        helper_path = ota_dir / "helper.py"
        raw = helper_path.read_bytes()
        helper_path.write_bytes(raw.replace(b"ota-2.0.0", b"ota-2.0.1"))

        with patch.object(ge, "OFFICIAL_PUBLIC_KEY_B64", self.pub_b64):
            ok, reason = ge.verify_signed_extension_dir(ota_dir, "test_sim")
            self.assertFalse(ok)
            self.assertIn("SHA-256 mismatch", reason)

            # Must NOT auto-trust tampered OTA; falls back safely to bundled v1.0.0
            ext = ge.load_game_extension(
                "test_sim",
                base_dir=str(self.tier2_dir),
                synced_dir=str(self.synced_dir),
                bundled_dir=str(self.bundled_dir),
            )
            self.assertIsNotNone(ext)
            self.assertEqual(ext.version, "bundled-1.0.0")

            listed = ge.list_all_game_extensions(
                base_dir=str(self.tier2_dir),
                synced_dir=str(self.synced_dir),
                bundled_dir=str(self.bundled_dir),
            )
            entry = next(x for x in listed if x["module_id"] == "test_sim")
            self.assertEqual(entry["trust_tier"], "community_modified")
            self.assertEqual(entry["trust_badge"], "Community / Modified (SHA-256 Gate)")
            self.assertFalse(entry["trusted"])

    def test_extra_unsigned_file_fails_verification(self):
        ota_dir = self._write_sample_extension(self.synced_dir, "test_sim", "ota-2.0.0")
        _sign_extension_dir(ota_dir, "test_sim", self.priv)
        (ota_dir / "evil.py").write_text("print('pwned')\n", encoding="utf-8")

        with patch.object(ge, "OFFICIAL_PUBLIC_KEY_B64", self.pub_b64):
            ok, reason = ge.verify_signed_extension_dir(ota_dir, "test_sim")
            self.assertFalse(ok)
            self.assertIn("evil.py", reason)

    def test_wrong_key_fails_verification(self):
        other_priv = Ed25519PrivateKey.generate()
        ota_dir = self._write_sample_extension(self.synced_dir, "test_sim", "ota-2.0.0")
        _sign_extension_dir(ota_dir, "test_sim", other_priv)

        with patch.object(ge, "OFFICIAL_PUBLIC_KEY_B64", self.pub_b64):
            ok, reason = ge.verify_signed_extension_dir(ota_dir, "test_sim")
            self.assertFalse(ok)
            self.assertIn("InvalidSignature", reason)

    def test_staged_sync_safety_preserves_existing_extension_and_user_data(self):
        # Seed an existing installed extension + local user sqlite database (history.db)
        live_mod_dir = self._write_sample_extension(self.synced_dir, "test_sim", "existing-1.5.0")
        (live_mod_dir / "legacy_stale.py").write_text("LEGACY = True\n", encoding="utf-8")
        _sign_extension_dir(live_mod_dir, "test_sim", self.priv)

        db_path = live_mod_dir / "history.db"
        conn = sqlite3.connect(str(db_path))
        conn.execute("CREATE TABLE log (id INTEGER PRIMARY KEY, note TEXT)")
        conn.execute("INSERT INTO log (note) VALUES ('keep-me')")
        conn.commit()
        conn.close()

        # Prepare remote files: module JSON + BAD signed extension (wrong key)
        other_priv = Ed25519PrivateKey.generate()
        bad_stage_src = self.root / "remote_bad"
        bad_stage_src.mkdir()
        (bad_stage_src / "extension.py").write_text("BAD = True\n", encoding="utf-8")
        (bad_stage_src / "helper.py").write_text('TAG = "tampered-9.9.9"\n', encoding="utf-8")
        bad_sig = _sign_extension_dir(bad_stage_src, "test_sim", other_priv, write_sig=False)

        good_stage_src = self.root / "remote_good"
        good_stage_src.mkdir()
        (good_stage_src / "extension.py").write_text(
            "from core.game_extensions import GameExtension\n"
            "from .helper import TAG\n\n"
            "class GoodExt(GameExtension):\n"
            '    module_id = "test_sim"\n'
            "    version = TAG\n",
            encoding="utf-8",
        )
        (good_stage_src / "helper.py").write_text('TAG = "ota-3.0.0"\n', encoding="utf-8")
        good_sig = _sign_extension_dir(good_stage_src, "test_sim", self.priv, write_sig=False)

        mod_json_bytes = json.dumps({"module_id": "test_sim", "display_name": "Test Sim"}).encode("utf-8")

        url_map = {
            "https://raw.githubusercontent.com/Retholtz/Soleneth-Modules/main/index.json": json.dumps({
                "modules": [{
                    "id": "test_sim",
                    "name": "Test Sim",
                    "version": "3.0.0",
                    "download_url": "https://raw.githubusercontent.com/Retholtz/Soleneth-Modules/main/test_sim/module.json",
                    "has_extension": True,
                    "extension_sig_url": "https://raw.githubusercontent.com/Retholtz/Soleneth-Modules/main/test_sim/extension.sig.json",
                    "extension_files": {
                        "extension.py": "https://raw.githubusercontent.com/Retholtz/Soleneth-Modules/main/test_sim/extension.py",
                        "helper.py": "https://raw.githubusercontent.com/Retholtz/Soleneth-Modules/main/test_sim/helper.py",
                    },
                }]
            }).encode("utf-8"),
            "https://raw.githubusercontent.com/Retholtz/Soleneth-Modules/main/test_sim/module.json": mod_json_bytes,
            "https://raw.githubusercontent.com/Retholtz/Soleneth-Modules/main/test_sim/extension.sig.json": json.dumps(bad_sig).encode("utf-8"),
            "https://raw.githubusercontent.com/Retholtz/Soleneth-Modules/main/test_sim/extension.py": (bad_stage_src / "extension.py").read_bytes(),
            "https://raw.githubusercontent.com/Retholtz/Soleneth-Modules/main/test_sim/helper.py": (bad_stage_src / "helper.py").read_bytes(),
        }

        mgr = ModuleManager(
            user_modules_dir=str(self.synced_dir),
            http_fetcher=lambda url, timeout: url_map[url],
            cache_path=str(self.root / "repo_cache.json"),
        )

        with patch.object(ge, "OFFICIAL_PUBLIC_KEY_B64", self.pub_b64):
            # 1. Bad signature aborts extension update and leaves existing extension + history.db untouched
            res_bad = mgr.install_repo_module("test_sim")
            self.assertTrue(res_bad["ok"])
            self.assertFalse(res_bad["extension_verified"])
            self.assertFalse(res_bad["extension_installed"])
            self.assertIn("existing-1.5.0", (live_mod_dir / "helper.py").read_text(encoding="utf-8"))
            self.assertTrue((live_mod_dir / "legacy_stale.py").is_file())

            conn = sqlite3.connect(str(db_path))
            rows = conn.execute("SELECT note FROM log").fetchall()
            conn.close()
            self.assertEqual(rows, [("keep-me",)])

            # 2. Valid signature replaces .py files, prunes stale .py, and preserves history.db
            url_map["https://raw.githubusercontent.com/Retholtz/Soleneth-Modules/main/test_sim/extension.sig.json"] = json.dumps(good_sig).encode("utf-8")
            url_map["https://raw.githubusercontent.com/Retholtz/Soleneth-Modules/main/test_sim/extension.py"] = (good_stage_src / "extension.py").read_bytes()
            url_map["https://raw.githubusercontent.com/Retholtz/Soleneth-Modules/main/test_sim/helper.py"] = (good_stage_src / "helper.py").read_bytes()

            res_good = mgr.install_repo_module("test_sim")
            self.assertTrue(res_good["ok"])
            self.assertTrue(res_good["extension_verified"])
            self.assertTrue(res_good["extension_installed"])
            self.assertFalse((live_mod_dir / "legacy_stale.py").exists())
            self.assertIn("ota-3.0.0", (live_mod_dir / "helper.py").read_text(encoding="utf-8"))

            conn = sqlite3.connect(str(db_path))
            rows = conn.execute("SELECT note FROM log").fetchall()
            conn.close()
            self.assertEqual(rows, [("keep-me",)])


if __name__ == "__main__":
    unittest.main()
