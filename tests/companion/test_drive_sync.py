"""
Tests for Part A: Cross-Device Sync via Google Drive (`core/sync_service.py`):
- Strict Portable vs. Machine-Local config and game profile partitioning
- Deterministic bundle export/import (config, SQLite user_memory, games, TTRPG, modules)
- Clean initial push, clean pull (with pre-sync backup), incremental push, noop
- Dual-edit conflict detection and both conflict resolutions (`keep_local`, `keep_cloud`)
- Machine-local secrets, audio devices, monitor coords, and VR offsets preserved across pulls
"""

import json
import os
import tempfile
import unittest
import zipfile
from unittest.mock import MagicMock, patch

from core.config_manager import save_config_atomic, sync_config_schema
from core.sync_service import (
    BUNDLE_CONFIG,
    BUNDLE_GAMES,
    BUNDLE_MEMORY,
    BUNDLE_MODULES,
    BUNDLE_TTRPG,
    DriveSyncService,
    GoogleDriveSyncClient,
    MANIFEST_FILENAME,
    SYNC_FOLDER_NAME,
    SYNC_PARENT_FOLDER_NAME,
    extract_portable_config,
    merge_game_profile_preserving_local_paths,
    merge_portable_config,
    strip_local_paths_from_game_profile,
)
from core.user_memory import add_fact_batch, get_all_facts, init_memory_db


class _InMemoryFakeDriveClient:
    """In-memory Google Drive folder/file store for deterministic sync tests."""

    def __init__(self, connected: bool = True):
        self.connected = connected
        self.folder_id = "folder_soleneth_sync"
        self.files = {}  # file_id -> {id, name, content, modifiedTime}
        self._seq = 0
        self.upload_history = []

    def is_connected(self) -> bool:
        return self.connected

    def ensure_sync_folder(self) -> str:
        return self.folder_id

    def list_files(self, folder_id: str) -> dict:
        out = {}
        for entry in self.files.values():
            out[entry["name"]] = {
                "id": entry["id"],
                "name": entry["name"],
                "modifiedTime": entry["modifiedTime"],
                "size": str(len(entry["content"])),
            }
        return out

    def download_bytes(self, file_id: str) -> bytes:
        return self.files[file_id]["content"]

    def upload_bytes(
        self,
        folder_id: str,
        filename: str,
        content: bytes,
        mime_type: str = "application/octet-stream",
        existing_file_id=None,
    ) -> str:
        self._seq += 1
        fid = existing_file_id or f"file_{self._seq}_{filename}"
        self.files[fid] = {
            "id": fid,
            "name": filename,
            "content": bytes(content),
            "modifiedTime": f"2026-11-30T20:00:{self._seq:02d}Z",
        }
        self.upload_history.append(filename)
        return fid


def _make_device_env(root_dir: str, device_id: str, device_name: str, extra_cfg: dict) -> dict:
    os.makedirs(os.path.join(root_dir, "data", "games"), exist_ok=True)
    os.makedirs(os.path.join(root_dir, "data", "campaigns", "elf_hunt"), exist_ok=True)
    os.makedirs(os.path.join(root_dir, "data", "vault", "characters"), exist_ok=True)
    os.makedirs(os.path.join(root_dir, "data", "homebrew"), exist_ok=True)
    os.makedirs(os.path.join(root_dir, "data", "game_modules"), exist_ok=True)
    os.makedirs(os.path.join(root_dir, "scripts", "library"), exist_ok=True)

    cfg = sync_config_schema({
        "agent_name": extra_cfg.get("agent_name", "Soleneth"),
        "voice_accent": extra_cfg.get("voice_accent", "default"),
        "api": {
            "api_key_encrypted": extra_cfg["api_key_encrypted"],
            "agent_name": extra_cfg.get("agent_name", "Soleneth"),
            "voice_accent": extra_cfg.get("voice_accent", "default"),
        },
        "audio": {
            "input_device_index": extra_cfg["input_device_index"],
            "output_device_name": extra_cfg["output_device_name"],
            "loopback_device": extra_cfg["loopback_device"],
            "preferred_language": extra_cfg.get("preferred_language", "en-US"),
        },
        "ui": {
            "theme": extra_cfg.get("theme", "dark"),
            "dot_monitor": extra_cfg["dot_monitor"],
            "hud_positions": {"normal": extra_cfg["window_pos"], "mini": None, "max": None},
            "vr_hud_offset_x": extra_cfg["vr_x"],
            "vr_hud_offset_y": -0.15,
            "vr_profiles": {"quest_3": {"default": {"vr_x": extra_cfg["vr_x"]}}},
        },
        "companion_deck": {
            "enabled": True,
            "port": extra_cfg["cd_port"],
            "pin": extra_cfg["cd_pin"],
            "session_token": extra_cfg["cd_token"],
        },
        "sync": {
            "enabled": True,
            "device_id": device_id,
            "device_name": device_name,
        },
    })
    cfg_path = os.path.join(root_dir, "config.json")
    save_config_atomic(cfg, cfg_path)
    init_memory_db(os.path.join(root_dir, "data", "user_profile.db"))
    return {"root": root_dir, "cfg_path": cfg_path}


class TestDriveSyncPartitioningAndFlow(unittest.TestCase):
    def test_state_partitioning_strips_secrets_hardware_and_vr_offsets(self):
        full = sync_config_schema({
            "agent_name": "Nova",
            "voice_accent": "British",
            "api": {
                "api_key_encrypted": "DPAPI_SECRET_BLOB",
                "oauth_token": "tok_123",
                "agent_name": "Nova",
                "voice_accent": "British",
            },
            "audio": {
                "input_device_index": 4,
                "output_device_name": "Headphones (Rift S)",
                "mic_device_id": "mic-guid",
                "speaker_id": "spk-guid",
                "loopback_device": "loop-1",
                "preferred_language": "en-GB",
                "ptt_controller_binding": "xinput:GAMEPAD_LB",
            },
            "ui": {
                "theme": "dark",
                "dot_monitor": "\\\\.\\DISPLAY2",
                "hud_positions": {"normal": [120, 240], "mini": None, "max": None},
                "vr_hud_offset_x": 0.42,
                "vr_opacity": 0.77,
                "vr_profiles": {"quest_3": {"elite_dangerous": {"vr_x": 0.42}}},
            },
            "companion_deck": {
                "enabled": True,
                "port": 9111,
                "pin": "432198",
                "session_token": "local_lan_token_secret_abc",
            },
            "security": {"app_whitelist": ["chrome.exe"]},
        })

        portable = extract_portable_config(full)
        raw_str = json.dumps(portable)
        self.assertNotIn("DPAPI_SECRET_BLOB", raw_str)
        self.assertNotIn("tok_123", raw_str)
        self.assertNotIn("input_device_index", raw_str)
        self.assertNotIn("output_device_name", raw_str)
        self.assertNotIn("loopback_device", raw_str)
        self.assertNotIn("DISPLAY2", raw_str)
        self.assertNotIn("hud_positions", raw_str)
        self.assertNotIn("vr_hud_offset_x", raw_str)
        self.assertNotIn("vr_profiles", raw_str)
        self.assertNotIn("432198", raw_str)
        self.assertNotIn("local_lan_token_secret_abc", raw_str)
        self.assertNotIn("security", portable)
        self.assertNotIn("companion_deck", portable)
        self.assertNotIn("sync", portable)
        self.assertEqual(portable["agent_name"], "Nova")
        self.assertEqual(portable["ui"]["theme"], "dark")
        self.assertEqual(portable["audio"]["preferred_language"], "en-GB")

        # Merging a tampered/malicious cloud payload onto Laptop config must NEVER overwrite local machine keys
        laptop_local = sync_config_schema({
            "agent_name": "Soleneth",
            "api": {"api_key_encrypted": "LAPTOP_DPAPI_KEY"},
            "audio": {"input_device_index": 9, "output_device_name": "Laptop Speakers"},
            "ui": {"dot_monitor": "\\\\.\\DISPLAY1", "vr_hud_offset_x": -0.25, "vr_opacity": 0.90},
            "companion_deck": {"port": 8765, "pin": "999999", "session_token": "laptop_token_1234567890"},
        })
        tampered_cloud = dict(portable)
        tampered_cloud["api"] = dict(portable["api"], api_key_encrypted="EVIL_KEY")
        tampered_cloud["ui"] = dict(portable["ui"], vr_hud_offset_x=1.5, dot_monitor="DISPLAY99")
        tampered_cloud["companion_deck"] = {"pin": "000000", "session_token": "evil_tok"}

        merged = merge_portable_config(laptop_local, tampered_cloud)
        self.assertEqual(merged["agent_name"], "Nova")
        self.assertEqual(merged["api"]["api_key_encrypted"], "LAPTOP_DPAPI_KEY")
        self.assertEqual(merged["audio"]["input_device_index"], 9)
        self.assertEqual(merged["audio"]["output_device_name"], "Laptop Speakers")
        self.assertEqual(merged["ui"]["dot_monitor"], "\\\\.\\DISPLAY1")
        self.assertEqual(merged["ui"]["vr_hud_offset_x"], -0.25)
        self.assertEqual(merged["ui"]["vr_opacity"], 0.90)
        self.assertEqual(merged["companion_deck"]["pin"], "999999")
        self.assertEqual(merged["companion_deck"]["session_token"], "laptop_token_1234567890")

    def test_game_profile_local_path_isolation(self):
        desktop_prof = {
            "display_name": "Elite Dangerous",
            "executable_path": "D:\\Games\\Steam\\EliteDangerous64.exe",
            "journal_dir": "C:\\Users\\Desktop\\Saved Games\\Frontier",
            "binds_path": "C:\\Users\\Desktop\\Bindings\\Custom.binds",
            "stt_lexicon": {"thargoid": "Thargoid"},
            "character_roster": [{"id": "aria", "name": "Aria", "voice": "Aoede"}],
        }
        stripped = strip_local_paths_from_game_profile(desktop_prof)
        self.assertNotIn("executable_path", stripped)
        self.assertNotIn("journal_dir", stripped)
        self.assertNotIn("binds_path", stripped)
        self.assertEqual(stripped["stt_lexicon"], {"thargoid": "Thargoid"})
        self.assertEqual(len(stripped["character_roster"]), 1)

        laptop_prof = {
            "display_name": "Elite Dangerous",
            "executable_path": "C:\\LaptopGames\\EliteDangerous64.exe",
            "journal_dir": "C:\\Users\\Laptop\\Saved Games\\Frontier",
        }
        merged = merge_game_profile_preserving_local_paths(laptop_prof, stripped)
        self.assertEqual(merged["executable_path"], "C:\\LaptopGames\\EliteDangerous64.exe")
        self.assertEqual(merged["journal_dir"], "C:\\Users\\Laptop\\Saved Games\\Frontier")
        self.assertEqual(merged["stt_lexicon"], {"thargoid": "Thargoid"})

    def test_clean_push_pull_incremental_and_conflict_resolution(self):
        with tempfile.TemporaryDirectory() as tmp:
            desktop_dir = os.path.join(tmp, "desktop")
            laptop_dir = os.path.join(tmp, "laptop")

            d_env = _make_device_env(desktop_dir, "dev-desktop", "Gaming-Desktop", {
                "agent_name": "Orion",
                "voice_accent": "British",
                "api_key_encrypted": "DESKTOP_SECRET_KEY",
                "input_device_index": 2,
                "output_device_name": "Desktop DAC",
                "loopback_device": "Desktop Loopback",
                "dot_monitor": "\\\\.\\DISPLAY2",
                "window_pos": [500, 300],
                "vr_x": 0.35,
                "cd_port": 8765,
                "cd_pin": "111111",
                "cd_token": "desktop_cd_token_abcdef",
            })
            l_env = _make_device_env(laptop_dir, "dev-laptop", "Travel-Laptop", {
                "agent_name": "Soleneth",
                "voice_accent": "default",
                "api_key_encrypted": "LAPTOP_SECRET_KEY",
                "input_device_index": 7,
                "output_device_name": "Laptop Speakers",
                "loopback_device": "Laptop Loopback",
                "dot_monitor": "\\\\.\\DISPLAY1",
                "window_pos": [50, 50],
                "vr_x": -0.10,
                "cd_port": 8888,
                "cd_pin": "222222",
                "cd_token": "laptop_cd_token_123456",
            })

            # Seed Desktop portable data: memory, game profile, TTRPG campaign, custom module/script
            add_fact_batch(
                [{"category": "work", "fact": "Callsign is Commander Starlight", "key": "callsign"}],
                source_session="s1",
                db_path=os.path.join(desktop_dir, "data", "user_profile.db"),
            )
            with open(os.path.join(desktop_dir, "data", "games", "elite_dangerous.json"), "w", encoding="utf-8") as f:
                json.dump({
                    "display_name": "Elite Dangerous",
                    "executable_path": "D:\\Steam\\ED.exe",
                    "stt_lexicon": {"robigo": "Robigo"},
                    "character_roster": [{"id": "helmsman", "name": "Vex"}],
                }, f)
            with open(os.path.join(desktop_dir, "data", "campaigns", "elf_hunt", "notes.txt"), "w", encoding="utf-8") as f:
                f.write("Session 1: Ambush at Silverpine")
            with open(os.path.join(desktop_dir, "scripts", "library", "custom_helper.py"), "w", encoding="utf-8") as f:
                f.write("def run(): return 'ok'\n")

            # Seed Laptop pre-existing local campaign file to verify pre_sync backup captures it
            with open(os.path.join(laptop_dir, "data", "campaigns", "elf_hunt", "notes.txt"), "w", encoding="utf-8") as f:
                f.write("Old laptop draft")

            drive = _InMemoryFakeDriveClient(connected=True)
            desktop_sync = DriveSyncService(
                config_path=d_env["cfg_path"],
                user_data_dir=desktop_dir,
                drive_client=drive,
            )
            laptop_sync = DriveSyncService(
                config_path=l_env["cfg_path"],
                user_data_dir=laptop_dir,
                drive_client=drive,
            )

            # 1. Clean Initial Push from Desktop
            res_push = desktop_sync.sync_now()
            self.assertTrue(res_push["success"])
            self.assertEqual(res_push["action"], "pushed")
            self.assertEqual(set(res_push["uploaded_bundles"]), {
                BUNDLE_CONFIG, BUNDLE_MEMORY, BUNDLE_GAMES, BUNDLE_TTRPG, BUNDLE_MODULES,
            })
            manifest_bytes = [v["content"] for v in drive.files.values() if v["name"] == MANIFEST_FILENAME][0]
            manifest = json.loads(manifest_bytes.decode("utf-8"))
            self.assertEqual(manifest["last_device_id"], "dev-desktop")
            self.assertEqual(manifest["last_device_name"], "Gaming-Desktop")

            # 2. Clean Pull onto Laptop
            res_pull = laptop_sync.sync_now()
            self.assertTrue(res_pull["success"])
            self.assertEqual(res_pull["action"], "pulled")
            self.assertTrue(os.path.isfile(res_pull["backup_path"]))
            with zipfile.ZipFile(res_pull["backup_path"], "r") as zf:
                self.assertIn("config.local.json", zf.namelist())
                self.assertIn(BUNDLE_TTRPG, zf.namelist())

            # Verify portable state arrived on Laptop while machine-local settings stayed intact
            with open(l_env["cfg_path"], "r", encoding="utf-8") as f:
                laptop_cfg = json.load(f)
            self.assertEqual(laptop_cfg["agent_name"], "Orion")
            self.assertEqual(laptop_cfg["voice_accent"], "British")
            self.assertEqual(laptop_cfg["api"]["api_key_encrypted"], "LAPTOP_SECRET_KEY")
            self.assertEqual(laptop_cfg["audio"]["input_device_index"], 7)
            self.assertEqual(laptop_cfg["audio"]["output_device_name"], "Laptop Speakers")
            self.assertEqual(laptop_cfg["ui"]["dot_monitor"], "\\\\.\\DISPLAY1")
            self.assertEqual(laptop_cfg["ui"]["vr_hud_offset_x"], -0.10)
            self.assertEqual(laptop_cfg["companion_deck"]["pin"], "222222")

            laptop_facts = get_all_facts(os.path.join(laptop_dir, "data", "user_profile.db"))
            self.assertEqual(len(laptop_facts), 1)
            self.assertIn("Commander Starlight", laptop_facts[0]["fact"])
            with open(os.path.join(laptop_dir, "data", "campaigns", "elf_hunt", "notes.txt"), "r", encoding="utf-8") as f:
                self.assertEqual(f.read(), "Session 1: Ambush at Silverpine")
            self.assertTrue(os.path.isfile(os.path.join(laptop_dir, "scripts", "library", "custom_helper.py")))

            # 3. No-op when neither changed
            res_noop = laptop_sync.sync_now()
            self.assertTrue(res_noop["success"])
            self.assertEqual(res_noop["action"], "noop")

            # 4. Incremental Push: change only config on Desktop -> only portable_config.json + manifest uploaded
            drive.upload_history.clear()
            with open(d_env["cfg_path"], "r", encoding="utf-8") as f:
                d_cfg = json.load(f)
            d_cfg["agent_name"] = "Valkyrie"
            d_cfg["api"]["agent_name"] = "Valkyrie"
            save_config_atomic(sync_config_schema(d_cfg), d_env["cfg_path"])

            res_inc = desktop_sync.sync_now()
            self.assertTrue(res_inc["success"])
            self.assertEqual(res_inc["action"], "pushed")
            self.assertEqual(res_inc["uploaded_bundles"], [BUNDLE_CONFIG])
            self.assertEqual(drive.upload_history, [BUNDLE_CONFIG, MANIFEST_FILENAME])

            # 5. Conflict Detection: Desktop already pushed "Valkyrie", Laptop ALSO edits locally before syncing!
            with open(l_env["cfg_path"], "r", encoding="utf-8") as f:
                l_cfg = json.load(f)
            l_cfg["agent_name"] = "LaptopSolo"
            l_cfg["api"]["agent_name"] = "LaptopSolo"
            save_config_atomic(sync_config_schema(l_cfg), l_env["cfg_path"])

            res_conflict = laptop_sync.sync_now()
            self.assertFalse(res_conflict["success"])
            self.assertEqual(res_conflict["action"], "conflict")
            self.assertEqual(res_conflict["state"], "conflict")
            cd = res_conflict["conflict_details"]
            self.assertEqual(cd["cloud_device_name"], "Gaming-Desktop")
            self.assertEqual(cd["local_device_name"], "Travel-Laptop")
            self.assertIn(BUNDLE_CONFIG, cd["local_changed_bundles"])
            self.assertIn(BUNDLE_CONFIG, cd["cloud_changed_bundles"])

            # 6a. Resolve Conflict -> Keep Local (overwrites cloud with LaptopSolo)
            res_keep_local = laptop_sync.resolve_conflict("keep_local")
            self.assertTrue(res_keep_local["success"])
            self.assertEqual(res_keep_local["action"], "pushed")
            self.assertEqual(laptop_sync.get_status()["state"], "idle")

            # Desktop pulls LaptopSolo cleanly
            res_d_pull = desktop_sync.sync_now()
            self.assertTrue(res_d_pull["success"])
            self.assertEqual(res_d_pull["action"], "pulled")
            with open(d_env["cfg_path"], "r", encoding="utf-8") as f:
                self.assertEqual(json.load(f)["agent_name"], "LaptopSolo")

            # 6b. Trigger another conflict and resolve -> Keep Cloud
            with open(d_env["cfg_path"], "r", encoding="utf-8") as f:
                d_cfg2 = json.load(f)
            d_cfg2["agent_name"] = "CloudWinner"
            d_cfg2["api"]["agent_name"] = "CloudWinner"
            save_config_atomic(sync_config_schema(d_cfg2), d_env["cfg_path"])
            self.assertEqual(desktop_sync.sync_now()["action"], "pushed")

            with open(l_env["cfg_path"], "r", encoding="utf-8") as f:
                l_cfg2 = json.load(f)
            l_cfg2["agent_name"] = "LocalLoser"
            l_cfg2["api"]["agent_name"] = "LocalLoser"
            save_config_atomic(sync_config_schema(l_cfg2), l_env["cfg_path"])
            self.assertEqual(laptop_sync.sync_now()["state"], "conflict")

            res_keep_cloud = laptop_sync.resolve_conflict("keep_cloud")
            self.assertTrue(res_keep_cloud["success"])
            self.assertEqual(res_keep_cloud["action"], "pulled")
            self.assertTrue(os.path.isfile(res_keep_cloud["backup_path"]))
            with open(l_env["cfg_path"], "r", encoding="utf-8") as f:
                final_l = json.load(f)
            self.assertEqual(final_l["agent_name"], "CloudWinner")
            self.assertEqual(final_l["api"]["api_key_encrypted"], "LAPTOP_SECRET_KEY")

    def test_vr_override_enabled_isolated_from_portable_game_sync(self):
        desktop_profile = {
            "display_name": "Elite Dangerous",
            "executable_path": "D:\\Games\\EliteDangerous64.exe",
            "vr_override_enabled": True,
            "vr_preset_auto_switch": True,
            "stt_lexicon": {"thargoid": "Thargoid"},
        }
        stripped = strip_local_paths_from_game_profile(desktop_profile)
        self.assertNotIn("vr_override_enabled", stripped)
        self.assertNotIn("executable_path", stripped)
        self.assertEqual(stripped["stt_lexicon"], {"thargoid": "Thargoid"})

        laptop_existing = {
            "display_name": "Elite Dangerous",
            "executable_path": "C:\\Games\\EliteDangerous64.exe",
            "vr_override_enabled": False,
        }
        merged = merge_game_profile_preserving_local_paths(laptop_existing, stripped)
        self.assertFalse(merged["vr_override_enabled"])
        self.assertEqual(merged["executable_path"], "C:\\Games\\EliteDangerous64.exe")
        self.assertEqual(merged["stt_lexicon"], {"thargoid": "Thargoid"})

    def test_drive_client_creates_nested_soleneth_sync_and_migrates_legacy_root_folder(self):
        class _FakeResp:
            def __init__(self, payload, ok=True):
                self.ok = ok
                self._payload = payload
                self.content = json.dumps(payload).encode("utf-8")

            def json(self):
                return self._payload

        oauth = MagicMock()
        oauth.get_valid_access_token.return_value = "fake-token"
        del oauth._ensure_drive_folder_path  # exercise direct Drive v3 folder path

        # Case 1: Legacy root Soleneth_Sync exists -> migrates into Soleneth via PATCH
        patch_calls = []

        def fake_get(url, headers=None, params=None, timeout=15):
            q = (params or {}).get("q", "")
            if f"name = '{SYNC_PARENT_FOLDER_NAME}'" in q and "'root' in parents" in q:
                return _FakeResp({"files": [{"id": "id_soleneth_parent", "name": "Soleneth"}]})
            if f"name = '{SYNC_FOLDER_NAME}'" in q and "'id_soleneth_parent' in parents" in q:
                return _FakeResp({"files": []})
            if f"name = '{SYNC_FOLDER_NAME}'" in q and "'root' in parents" in q:
                return _FakeResp({"files": [{"id": "id_legacy_sync", "name": "Soleneth_Sync"}]})
            return _FakeResp({"files": []})

        def fake_patch(url, headers=None, params=None, timeout=15):
            patch_calls.append((url, params))
            return _FakeResp({"id": "id_legacy_sync"})

        with patch("core.sync_service.requests.get", side_effect=fake_get), \
             patch("core.sync_service.requests.patch", side_effect=fake_patch):
            client = GoogleDriveSyncClient(oauth_manager=oauth)
            fid = client.ensure_sync_folder()

        self.assertEqual(fid, "id_legacy_sync")
        self.assertEqual(len(patch_calls), 1)
        self.assertTrue(patch_calls[0][0].endswith("/id_legacy_sync"))
        self.assertEqual(patch_calls[0][1]["addParents"], "id_soleneth_parent")
        self.assertEqual(patch_calls[0][1]["removeParents"], "root")

        # Case 2: Neither nested nor legacy exists -> creates Soleneth_Sync inside Soleneth
        post_calls = []

        def fake_get_empty(url, headers=None, params=None, timeout=15):
            q = (params or {}).get("q", "")
            if f"name = '{SYNC_PARENT_FOLDER_NAME}'" in q:
                return _FakeResp({"files": [{"id": "id_soleneth_parent", "name": "Soleneth"}]})
            return _FakeResp({"files": []})

        def fake_post(url, headers=None, params=None, json=None, timeout=15):
            post_calls.append(json)
            return _FakeResp({"id": "id_new_nested_sync", "name": SYNC_FOLDER_NAME})

        with patch("core.sync_service.requests.get", side_effect=fake_get_empty), \
             patch("core.sync_service.requests.post", side_effect=fake_post):
            client2 = GoogleDriveSyncClient(oauth_manager=oauth)
            fid2 = client2.ensure_sync_folder()

        self.assertEqual(fid2, "id_new_nested_sync")
        self.assertEqual(len(post_calls), 1)
        self.assertEqual(post_calls[0]["name"], SYNC_FOLDER_NAME)
        self.assertEqual(post_calls[0]["parents"], ["id_soleneth_parent"])


if __name__ == "__main__":
    unittest.main()
