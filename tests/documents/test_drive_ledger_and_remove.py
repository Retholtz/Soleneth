"""
tests/documents/test_drive_ledger_and_remove.py
Verifies:
1. Timestamped v2 `drive_sync_ledger.json` schema + legacy v1 flat dict backwards compatibility.
2. Multi-PC `Drive/Soleneth/drive_sync_ledger.json` Source-of-Truth reconciliation (push / pull / noop).
3. `OAuthManager.remove_file_from_google_drive()` (trash, permanent delete, 404, auth error).
4. `GuiBridge.remove_document_from_drive()` (trashes Drive file, keeps local file, clears ledger, pushes ledger).
5. `DriveSyncService.sync_now()` invokes `oauth_manager.sync_drive_ledger_with_cloud` and attaches `ledger_sync`.
6. UI button ordering & wiring for `#removeDocFromDriveBtn`.
"""

import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from core.document_viewer import (
    DRIVE_SYNC_LEDGER_FILENAME,
    DRIVE_SYNC_LEDGER_SCHEMA_VERSION,
    get_drive_sync_entry,
    get_drive_sync_ledger_envelope,
    parse_drive_sync_ledger_payload,
    reconcile_drive_sync_ledger_envelopes,
    record_drive_sync,
    remove_drive_sync_entry,
    save_drive_sync_ledger_envelope,
)
from core.oauth_manager import OAuthManager
from core.sync_service import DriveSyncService


class _FakeResponse:
    def __init__(self, status_code: int, payload=None, content: bytes = b""):
        self.status_code = status_code
        self.ok = 200 <= status_code < 300
        if payload is not None:
            self._payload = payload
            self.content = json.dumps(payload).encode("utf-8")
        else:
            self._payload = None
            self.content = content
        self.text = self.content.decode("utf-8", errors="replace")

    def json(self):
        if self._payload is not None:
            return self._payload
        return json.loads(self.content.decode("utf-8"))


class _FakeGoogleDriveHttp:
    """Simulates Drive v3 files/upload endpoints for `Soleneth/drive_sync_ledger.json`."""

    def __init__(self):
        self.soleneth_folder_id = "fld_soleneth_root"
        self.ledger_file_id = None
        self.ledger_parent_id = None
        self.ledger_bytes = b""
        self.trashed_ids = set()
        self.deleted_ids = set()

    def get(self, url, headers=None, params=None, timeout=20):
        params = params or {}
        if params.get("alt") == "media":
            fid = url.rsplit("/", 1)[-1]
            if fid != self.ledger_file_id or not self.ledger_bytes:
                return _FakeResponse(404, {"error": "not found"})
            return _FakeResponse(200, content=self.ledger_bytes)

        q = str(params.get("q") or "")
        if "application/vnd.google-apps.folder" in q and "'Soleneth'" in q:
            return _FakeResponse(200, {"files": [{"id": self.soleneth_folder_id, "name": "Soleneth"}]})
        if DRIVE_SYNC_LEDGER_FILENAME in q and self.ledger_file_id:
            return _FakeResponse(200, {"files": [{"id": self.ledger_file_id, "name": DRIVE_SYNC_LEDGER_FILENAME}]})
        return _FakeResponse(200, {"files": []})

    def post(self, url, headers=None, params=None, json_data=None, data=None, json=None, timeout=30):
        if "/upload/drive/v3/files" in url and data is not None:
            body_text = data.decode("utf-8", errors="replace")
            parts = body_text.split("\r\n\r\n")
            meta_json = json_lib_loads_from_part(parts[1])
            raw_json_str = parts[2].rsplit("\r\n--", 1)[0]
            self.ledger_file_id = "ledger_drive_id_1"
            self.ledger_parent_id = (meta_json.get("parents") or [""])[0]
            self.ledger_bytes = raw_json_str.encode("utf-8")
            return _FakeResponse(200, {"id": self.ledger_file_id, "name": DRIVE_SYNC_LEDGER_FILENAME})
        return _FakeResponse(400, {"error": "unexpected post"})

    def patch(self, url, headers=None, params=None, data=None, json=None, timeout=30):
        fid = url.rsplit("/", 1)[-1]
        if "/upload/drive/v3/files/" in url and data is not None:
            if fid != self.ledger_file_id:
                return _FakeResponse(404, {"error": "not found"})
            self.ledger_bytes = bytes(data)
            return _FakeResponse(200, {"id": self.ledger_file_id, "name": DRIVE_SYNC_LEDGER_FILENAME})
        if json is not None and json.get("trashed") is True:
            self.trashed_ids.add(fid)
            return _FakeResponse(200, {"id": fid, "name": "Doc", "trashed": True})
        return _FakeResponse(400, {"error": "unexpected patch"})

    def delete(self, url, headers=None, timeout=30):
        fid = url.rsplit("/", 1)[-1]
        self.deleted_ids.add(fid)
        return _FakeResponse(204, content=b"")


def json_lib_loads_from_part(part: str) -> dict:
    return json.loads(part.rsplit("\r\n--", 1)[0].strip())


class TestDriveLedgerAndRemove(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.mkdtemp(prefix="soleneth_ledger_test_")
        for sub in ("dossiers", "docx", "pptx", "xlsx"):
            os.makedirs(os.path.join(self.temp_dir, "data", sub), exist_ok=True)
        self.ud_patch = patch(
            "core.document_viewer.user_data_path",
            side_effect=lambda *parts: os.path.join(self.temp_dir, *parts),
        )
        self.ud_patch.start()

    def tearDown(self):
        self.ud_patch.stop()
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_v2_envelope_and_legacy_v1_backwards_compat(self):
        # Legacy v1 flat dict parses into v2 envelope with derived updated_at
        legacy_v1 = {
            "dossiers::20261126_090000_Recipes.md": {
                "category": "dossiers",
                "filename": "20261126_090000_Recipes.md",
                "drive_file_id": "gdoc_recipes_1",
                "drive_url": "https://docs.google.com/document/d/gdoc_recipes_1/edit",
                "drive_folder": "Soleneth/dossiers",
                "synced_at": 1700000500.0,
            }
        }
        parsed = parse_drive_sync_ledger_payload(legacy_v1)
        self.assertEqual(parsed["schema_version"], DRIVE_SYNC_LEDGER_SCHEMA_VERSION)
        self.assertEqual(parsed["updated_at"], 1700000500.0)
        self.assertTrue(parsed["updated_at_utc"].endswith("Z"))
        self.assertIn("dossiers::20261126_090000_Recipes.md", parsed["entries"])

        # Reconcile picks newer timestamp as Source of Truth
        older = {
            "schema_version": 2,
            "updated_at": 100.0,
            "entries": {"dossiers::a.md": {"drive_file_id": "old"}},
        }
        newer = {
            "schema_version": 2,
            "updated_at": 200.0,
            "entries": {"dossiers::a.md": {"drive_file_id": "new"}},
        }
        action_pull, env_pull = reconcile_drive_sync_ledger_envelopes(older, newer)
        self.assertEqual(action_pull, "pull")
        self.assertEqual(env_pull["entries"]["dossiers::a.md"]["drive_file_id"], "new")

        action_push, env_push = reconcile_drive_sync_ledger_envelopes(newer, older)
        self.assertEqual(action_push, "push")
        self.assertEqual(env_push["entries"]["dossiers::a.md"]["drive_file_id"], "new")

        action_noop, _ = reconcile_drive_sync_ledger_envelopes(newer, newer)
        self.assertEqual(action_noop, "noop")

    def test_multi_pc_root_soleneth_ledger_sync_source_of_truth(self):
        pc_a_ledger = os.path.join(self.temp_dir, "pc_a", "drive_sync_ledger.json")
        pc_b_ledger = os.path.join(self.temp_dir, "pc_b", "drive_sync_ledger.json")

        fake_http = _FakeGoogleDriveHttp()
        mgr = object.__new__(OAuthManager)
        mgr._google_headers = lambda: {"Authorization": "Bearer fake-tok"}

        with patch("core.oauth_manager.requests.get", side_effect=fake_http.get), \
             patch("core.oauth_manager.requests.post", side_effect=fake_http.post), \
             patch("core.oauth_manager.requests.patch", side_effect=fake_http.patch):

            # 1. PC A saves a moved Recipes doc entry -> pushes directly into Drive/Soleneth/
            save_drive_sync_ledger_envelope(
                {
                    "schema_version": 2,
                    "updated_at": 1700001000.0,
                    "entries": {
                        "dossiers::Recipes.md": {
                            "category": "dossiers",
                            "filename": "Recipes.md",
                            "drive_file_id": "gdoc_recipes_moved",
                            "drive_url": "https://docs.google.com/document/d/gdoc_recipes_moved/edit",
                            "drive_folder": "Soleneth/dossiers",
                            "synced_at": 1700001000.0,
                        }
                    },
                },
                ledger_path=pc_a_ledger,
            )
            res_a_push = mgr.sync_drive_ledger_with_cloud(ledger_path=pc_a_ledger)
            self.assertTrue(res_a_push["success"])
            self.assertEqual(res_a_push["action"], "pushed")
            self.assertEqual(res_a_push["drive_path"], "Soleneth/drive_sync_ledger.json")
            self.assertEqual(fake_http.ledger_parent_id, fake_http.soleneth_folder_id)

            # 2. PC B (fresh / empty) syncs -> downloads PC A's ledger as Source of Truth
            res_b_pull = mgr.sync_drive_ledger_with_cloud(ledger_path=pc_b_ledger)
            self.assertTrue(res_b_pull["success"])
            self.assertEqual(res_b_pull["action"], "pulled")
            pc_b_env = get_drive_sync_ledger_envelope(ledger_path=pc_b_ledger)
            self.assertEqual(
                pc_b_env["entries"]["dossiers::Recipes.md"]["drive_file_id"],
                "gdoc_recipes_moved",
            )

            # 3. Equal timestamp -> noop
            res_b_noop = mgr.sync_drive_ledger_with_cloud(ledger_path=pc_b_ledger)
            self.assertTrue(res_b_noop["success"])
            self.assertEqual(res_b_noop["action"], "noop")

            # 4. PC B removes document and advances timestamp -> pushes -> PC A pulls deletion
            save_drive_sync_ledger_envelope(
                {
                    "schema_version": 2,
                    "updated_at": 1700002000.0,
                    "entries": {},
                },
                ledger_path=pc_b_ledger,
            )
            res_b_push = mgr.sync_drive_ledger_with_cloud(ledger_path=pc_b_ledger)
            self.assertTrue(res_b_push["success"])
            self.assertEqual(res_b_push["action"], "pushed")

            res_a_pull = mgr.sync_drive_ledger_with_cloud(ledger_path=pc_a_ledger)
            self.assertTrue(res_a_pull["success"])
            self.assertEqual(res_a_pull["action"], "pulled")
            pc_a_env = get_drive_sync_ledger_envelope(ledger_path=pc_a_ledger)
            self.assertEqual(pc_a_env["entries"], {})

    def test_remove_file_from_google_drive_variants(self):
        mgr = object.__new__(OAuthManager)
        mgr._google_headers = lambda: {"Authorization": "Bearer fake-tok"}

        # Default trash
        with patch("core.oauth_manager.requests.patch", return_value=_FakeResponse(200, {"id": "f1", "trashed": True})) as mp:
            r1 = mgr.remove_file_from_google_drive("f1")
            self.assertTrue(r1["success"])
            self.assertTrue(r1["trashed"])
            self.assertFalse(r1["already_missing"])
            self.assertEqual(mp.call_args.kwargs["json"], {"trashed": True})

        # Permanent delete
        with patch("core.oauth_manager.requests.delete", return_value=_FakeResponse(204, content=b"")) as md:
            r2 = mgr.remove_file_from_google_drive("f2", permanent=True)
            self.assertTrue(r2["success"])
            self.assertFalse(r2["trashed"])
            md.assert_called_once()

        # Already missing (404) treated as clean success
        with patch("core.oauth_manager.requests.patch", return_value=_FakeResponse(404, {"error": "not found"})):
            r3 = mgr.remove_file_from_google_drive("f_gone")
            self.assertTrue(r3["success"])
            self.assertTrue(r3["already_missing"])

        # Auth error flags needs_reauth
        with patch("core.oauth_manager.requests.patch", return_value=_FakeResponse(403, {"error": "insufficient scope"})):
            r4 = mgr.remove_file_from_google_drive("f_perm")
            self.assertFalse(r4["success"])
            self.assertTrue(r4["needs_reauth"])

    def test_gui_bridge_remove_document_from_drive_keeps_local_and_syncs_ledger(self):
        from core.gui_bridge import GuiBridge

        md_name = "20261227_090000_Pasta_Recipes.md"
        md_fp = os.path.join(self.temp_dir, "data", "dossiers", md_name)
        with open(md_fp, "w", encoding="utf-8") as f:
            f.write("# Pasta Recipes\n\nCarbonara.\n")

        record_drive_sync(
            "dossiers",
            md_name,
            drive_file_id="gdoc_pasta_99",
            drive_url="https://docs.google.com/document/d/gdoc_pasta_99/edit",
            drive_folder="Soleneth/dossiers",
            drive_title="Pasta Recipes",
            file_path=md_fp,
        )

        bridge = object.__new__(GuiBridge)
        bridge._oauth_mgr = MagicMock()
        bridge._oauth_mgr.remove_file_from_google_drive.return_value = {
            "success": True,
            "file_id": "gdoc_pasta_99",
            "trashed": True,
            "already_missing": False,
            "message": "Removed file from Google Drive.",
        }
        bridge._oauth_mgr.sync_drive_ledger_with_cloud.return_value = {
            "success": True,
            "action": "pushed",
        }

        res = bridge.remove_document_from_drive("dossiers", md_name)
        self.assertTrue(res["success"])
        self.assertTrue(res["removed"])
        self.assertFalse(res["drive_synced"])
        self.assertEqual(res["drive_sync_state"], "unsynced")

        # Local copy must remain untouched on disk
        self.assertTrue(os.path.isfile(md_fp))
        # Ledger entry cleared
        self.assertIsNone(get_drive_sync_entry("dossiers", md_name))
        # Drive trash called with exact file ID
        bridge._oauth_mgr.remove_file_from_google_drive.assert_called_once_with("gdoc_pasta_99")
        # Ledger reconciled before removal and force-pushed after removal
        calls = bridge._oauth_mgr.sync_drive_ledger_with_cloud.call_args_list
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0].kwargs.get("force_push"), False)
        self.assertEqual(calls[1].kwargs.get("force_push"), True)

    def test_drive_sync_service_invokes_document_ledger_sync(self):
        fake_oauth = MagicMock()
        fake_oauth.sync_drive_ledger_with_cloud.return_value = {
            "success": True,
            "action": "pulled",
            "entry_count": 3,
        }

        fake_drive = MagicMock()
        fake_drive.is_connected.return_value = True
        fake_drive.ensure_sync_folder.return_value = "fld_sync"
        fake_drive.list_files.return_value = {}
        fake_drive.upload_bytes.return_value = "uploaded_id"

        cfg_path = os.path.join(self.temp_dir, "config.json")
        with open(cfg_path, "w", encoding="utf-8") as f:
            json.dump({"sync": {"enabled": True, "device_id": "d1", "device_name": "PC-1"}}, f)

        svc = DriveSyncService(
            oauth_manager=fake_oauth,
            config_path=cfg_path,
            user_data_dir=self.temp_dir,
            drive_client=fake_drive,
        )
        res = svc.sync_now()
        self.assertTrue(res["success"])
        self.assertEqual(res["ledger_sync"]["action"], "pulled")
        fake_oauth.sync_drive_ledger_with_cloud.assert_called_once_with(
            ledger_path=os.path.join(self.temp_dir, "data", "drive_sync_ledger.json")
        )

    def test_ui_remove_from_drive_button_position_and_wiring(self):
        repo_root = Path(__file__).resolve().parents[2]
        index_html = (repo_root / "ui" / "static" / "index.html").read_text(encoding="utf-8")
        idx_sync = index_html.index('id="syncDocToDriveBtn"')
        idx_remove = index_html.index('id="removeDocFromDriveBtn"')
        idx_delete = index_html.index('id="deleteCurrentDossierBtn"')
        self.assertLess(idx_sync, idx_remove)
        self.assertLess(idx_remove, idx_delete)
        self.assertIn("REMOVE FROM DRIVE", index_html[idx_remove:idx_delete])

        app_js = (repo_root / "ui" / "static" / "app.js").read_text(encoding="utf-8")
        self.assertIn("removeDocFromDriveBtn", app_js)
        self.assertIn("removeDocumentFromDrive", app_js)
        self.assertIn("api.remove_document_from_drive", app_js)

        style_css = (repo_root / "ui" / "static" / "style.css").read_text(encoding="utf-8")
        toolbar_start = style_css.index(".dossier-toolbar {")
        toolbar_block = style_css[toolbar_start:style_css.index("}", toolbar_start) + 1]
        self.assertIn("flex-direction: column;", toolbar_block)
        title_start = style_css.index(".dossier-toolbar-title {")
        title_block = style_css[title_start:style_css.index("}", title_start) + 1]
        self.assertNotIn("text-overflow: ellipsis", title_block)
        self.assertNotIn("max-width: 360px", title_block)


if __name__ == "__main__":
    unittest.main()
