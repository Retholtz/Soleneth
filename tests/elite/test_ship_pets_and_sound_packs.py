"""Comprehensive unit tests for Ship Pets, sound-pack zip downloader/extractor, and Crew Reactions."""

import hashlib
import io
import json
import os
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import MagicMock, patch

import numpy as np
import soundfile as sf

from core.game_manager import GameManager
from core.game_triggers import CompanionChitChatManager
from core.gui_bridge import GuiBridge
from core.module_manager import MAX_SOUND_PACK_UNPACKED_BYTES, ModuleManager
from core.game_additional_sounds import (
    GameAdditionalSoundsManager,
    ShipPetManager,
    get_behavior_profile,
    load_module_sound_catalog,
    parse_pet_clip_behavior,
    resolve_event_reactions,
)
from core.tts_manager import TTSManager

EXPECTED_CAT_ZIP_SHA256 = "b254e559ba613c5dbf792893285fae9d29de10dd3f4802df56e537f2ff49f22d"


def _make_opus_bytes(duration_sec: float = 0.2, freq: float = 440.0) -> bytes:
    sr = 48000
    t = np.arange(int(sr * duration_sec), dtype=np.float32) / float(sr)
    wave_1d = (0.35 * np.sin(2.0 * np.pi * freq * t)).astype(np.float32)
    buf = io.BytesIO()
    sf.write(buf, wave_1d, sr, format="OGG", subtype="OPUS")
    return buf.getvalue()


def _build_zip(entries: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return buf.getvalue()


class TestShipPetsAndSoundPacks(unittest.TestCase):
    def test_extracted_cat_pack_discovery_and_catalog_coverage(self):
        cat_dir = Path("data/game_modules/elite_dangerous/sounds/pets/cat")
        self.assertTrue(cat_dir.is_dir(), "Extracted cat sound directory must exist")
        opus_files = sorted(cat_dir.glob("*.opus"))
        self.assertEqual(len(opus_files), 120)

        stamp_path = cat_dir / ".sound_pack.json"
        self.assertTrue(stamp_path.is_file())
        stamp = json.loads(stamp_path.read_text(encoding="utf-8"))
        self.assertEqual(stamp["sha256"], EXPECTED_CAT_ZIP_SHA256)
        self.assertEqual(stamp["file_count"], 120)

        mgr = ShipPetManager(MagicMock(), start_thread=False)
        clips = mgr.discover_pet_clips("elite_dangerous", "cat", use_cache=False)
        total_discovered = sum(len(v) for v in clips.values())
        self.assertEqual(total_discovered, 120)
        # Every discovered behavior category should have an explicit catalog entry in Elite's sound_catalog.json
        elite_catalog = load_module_sound_catalog("elite_dangerous")["behavior_catalogs"]["cat"]
        missing = sorted(set(clips.keys()) - set(elite_catalog.keys()))
        self.assertEqual(missing, [], f"Uncataloged cat behaviors: {missing}")
        self.assertEqual(len(resolve_event_reactions("elite_dangerous_64")), 7)

    def test_parse_pet_clip_behavior(self):
        self.assertEqual(parse_pet_clip_behavior("Cat_Breaking_Glass_04.opus"), "cat_breaking_glass")
        self.assertEqual(parse_pet_clip_behavior("Cat_Jump_Control_Panel_Alarm_02.opus"), "cat_jump_control_panel_alarm")
        self.assertEqual(parse_pet_clip_behavior("Cat_Mylar_Ratio_Playing_01.opus"), "cat_mylar_ratio_playing")
        self.assertEqual(parse_pet_clip_behavior("Cat_Meow_10.opus"), "cat_meow")
        self.assertEqual(parse_pet_clip_behavior("custom/sub/Cat_Vent_03.OPUS"), "cat_vent")

        prof_fallback = get_behavior_profile("dog", "dog_zoomie_bark")
        self.assertIn("dog zoomie bark", prof_fallback["scene_cue"])

    def test_extract_sound_pack_zip_valid_and_security_guards(self):
        opus_a = _make_opus_bytes(0.15, 500.0)
        opus_b = _make_opus_bytes(0.15, 700.0)
        valid_zip = _build_zip({
            "nested/Cat_Meow_01.opus": opus_a,
            "nested/Cat_Breaking_Glass_01.opus": opus_b,
            "README.txt": b"ignore non-audio files",
            "__MACOSX/._Cat_Meow_01.opus": b"junk",
            ".hidden.opus": opus_a,
        })
        valid_sha = hashlib.sha256(valid_zip).hexdigest()

        with tempfile.TemporaryDirectory() as tmpdir:
            mm = ModuleManager(user_modules_dir=tmpdir, cache_path=os.path.join(tmpdir, "cache.json"))
            res = mm.extract_sound_pack_zip(
                valid_zip,
                "elite_dangerous",
                "pets/cat",
                pack_id="pets/cat",
                version="1.0.0",
                source_url="https://github.com/Retholtz/Soleneth-Modules/releases/download/ed-sounds-v1/Elite_Dangerous_Cat_V1.zip",
                expected_sha256=valid_sha,
            )
            self.assertTrue(res["ok"])
            self.assertEqual(res["file_count"], 2)
            self.assertEqual(res["sha256"], valid_sha)

            target_dir = Path(res["sounds_dir"])
            self.assertTrue((target_dir / "Cat_Meow_01.opus").is_file())
            self.assertTrue((target_dir / "Cat_Breaking_Glass_01.opus").is_file())
            self.assertFalse((target_dir / "README.txt").exists())
            self.assertTrue((target_dir / ".sound_pack.json").is_file())

            # SHA-256 mismatch rejected
            with self.assertRaises(ValueError):
                mm.extract_sound_pack_zip(
                    valid_zip,
                    "elite_dangerous",
                    "pets/cat",
                    expected_sha256="0" * 64,
                )

            # Path traversal rejected
            evil_zip = _build_zip({"../escape.opus": opus_a})
            with self.assertRaises(ValueError):
                mm.extract_sound_pack_zip(evil_zip, "elite_dangerous", "pets/cat")

            # No supported audio rejected
            text_only_zip = _build_zip({"notes.txt": b"no audio here"})
            with self.assertRaises(ValueError):
                mm.extract_sound_pack_zip(text_only_zip, "elite_dangerous", "pets/cat")

            # Zip-bomb limit rejected
            with patch("core.module_manager.MAX_SOUND_PACK_UNPACKED_BYTES", 50):
                with self.assertRaises(ValueError):
                    mm.extract_sound_pack_zip(valid_zip, "elite_dangerous", "pets/cat")

    def test_download_sound_pack_mocked_and_idempotent(self):
        opus_a = _make_opus_bytes(0.15, 520.0)
        pack_zip = _build_zip({"Cat_Purr_01.opus": opus_a})
        pack_sha = hashlib.sha256(pack_zip).hexdigest()
        dl_url = "https://github.com/Retholtz/Soleneth-Modules/releases/download/ed-sounds-v1/test_cat.zip"
        fetches = []

        def _fake_fetch(url: str, timeout: float = 60.0) -> bytes:
            fetches.append(url)
            return pack_zip

        with tempfile.TemporaryDirectory() as tmpdir:
            mm = ModuleManager(
                user_modules_dir=tmpdir,
                cache_path=os.path.join(tmpdir, "cache.json"),
                http_fetcher=_fake_fetch,
            )
            # Untrusted host rejected
            bad = mm.download_sound_pack(
                "elite_dangerous",
                "pets/cat",
                download_url="https://evil.example.com/cat.zip",
            )
            self.assertFalse(bad["ok"])
            self.assertEqual(len(fetches), 0)

            # Valid download extracts
            r1 = mm.download_sound_pack(
                "elite_dangerous",
                "pets/cat",
                download_url=dl_url,
                expected_sha256=pack_sha,
                version="1.0.0",
            )
            self.assertTrue(r1["ok"])
            self.assertFalse(r1["already_installed"])
            self.assertEqual(r1["file_count"], 1)
            self.assertEqual(len(fetches), 1)

            # Second call is idempotent
            r2 = mm.download_sound_pack(
                "elite_dangerous",
                "pets/cat",
                download_url=dl_url,
                expected_sha256=pack_sha,
                version="1.0.0",
            )
            self.assertTrue(r2["ok"])
            self.assertTrue(r2["already_installed"])
            self.assertEqual(len(fetches), 1)

            # force=True re-downloads & re-extracts
            r3 = mm.download_sound_pack(
                "elite_dangerous",
                "pets/cat",
                download_url=dl_url,
                expected_sha256=pack_sha,
                version="1.0.0",
                force=True,
            )
            self.assertTrue(r3["ok"])
            self.assertFalse(r3["already_installed"])
            self.assertEqual(len(fetches), 2)

    def test_game_manager_ship_pet_persistence_and_sanitization(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            prof_path = Path(tmpdir) / "games.json"
            prof_path.write_text(
                json.dumps({
                    "active_profile": "elite_dangerous_64",
                    "profiles": {
                        "elite_dangerous_64": {"display_name": "Elite Dangerous", "module_id": "elite_dangerous"},
                    },
                }),
                encoding="utf-8",
            )
            gm = GameManager(profiles_path=str(prof_path))
            defaults = gm.get_ship_pet_settings("elite_dangerous_64")
            self.assertEqual(defaults, {"enabled": False, "pet_type": "cat", "pet_name": "", "frequency": "moderate"})

            res = gm.set_ship_pet_settings(
                "elite_dangerous_64",
                enabled=True,
                pet_type="Cat!!",
                pet_name="  Jonesy\x07  " + ("x" * 50),
                frequency="invalid_freq",
            )
            self.assertTrue(res["success"])
            self.assertTrue(res["enabled"])
            self.assertEqual(res["pet_type"], "cat")
            self.assertEqual(len(res["pet_name"]), 40)
            self.assertTrue(res["pet_name"].startswith("Jonesy"))
            self.assertEqual(res["frequency"], "moderate")

            reloaded = gm.get_ship_pet_settings("elite_dangerous_64")
            self.assertEqual(reloaded["enabled"], True)
            self.assertEqual(reloaded["pet_type"], "cat")

    def test_ship_pet_guards_telemetry_and_play_complete_reaction(self):
        gm = MagicMock()
        gm.get_profile.return_value = {"display_name": "Elite Dangerous", "module_id": "elite_dangerous"}
        gm.get_ship_pet_settings.return_value = {
            "enabled": True,
            "pet_type": "cat",
            "pet_name": "Jonesy",
            "frequency": "moderate",
        }
        gm.get_chitchat_settings.return_value = {"frequency": "chatty"}

        eng = MagicMock()
        eng.is_running = True
        eng.is_speaking = False
        eng._is_speaking = False
        eng.is_user_speaking = False
        eng._user_speaking = False
        eng._ptt_active = False
        eng.audio = None
        eng.audio_player = None

        tts = TTSManager(engine=eng, playback_callback=lambda chunk, sr: None, post_speech_delay_sec=0.0)
        eng.tts_manager = tts
        cc = MagicMock()

        mgr = ShipPetManager(
            gm,
            engine=eng,
            chitchat_manager=cc,
            start_thread=False,
            min_reaction_cooldown_sec=0.0,
            reaction_delay_sec=0.0,
            rng=lambda: 0.0,
        )
        try:
            # Guards block on_foot, in_srv, in_fighter, in_menu_or_loading (via Elite module.json)
            for flag in ("on_foot", "in_srv", "in_fighter", "in_menu_or_loading"):
                self.assertFalse(mgr.is_pet_allowed_for_state("elite_dangerous_64", {flag: True}))
                self.assertFalse(mgr.trigger_pet_moment("elite_dangerous_64", state_snapshot={flag: True}, start_worker=False))

            # Full sequence: trigger -> enqueue_audio_file -> play_item_blocking -> on_play_complete -> crew reaction
            queued = mgr.trigger_pet_moment(
                "elite_dangerous_64",
                behavior_hints=["cat_breaking_glass"],
                event_context="",
                state_snapshot={"ship_display_name": "Krait Mark II"},
                start_worker=False,
            )
            self.assertTrue(queued)
            item = tts._queue.popleft()
            self.assertEqual(item.channel, "pet_sfx")
            self.assertFalse(item.apply_bandpass)
            self.assertTrue(tts.play_item_blocking(item, realtime_pacing=False))

            cc.dispatch_ship_pet_reaction.assert_called_once()
            kwargs = cc.dispatch_ship_pet_reaction.call_args.kwargs
            self.assertEqual(kwargs["pet_name"], "Jonesy")
            self.assertEqual(kwargs["pet_type"], "cat")
            self.assertEqual(kwargs["behavior_key"], "cat_breaking_glass")
            self.assertIn("first_officer", kwargs["preferred_roles"])

            # Telemetry reaction on Interdicted selects startle/hiss
            ok_ev = mgr.on_telemetry_event(
                "elite_dangerous_64",
                "Interdicted",
                {"event": "Interdicted"},
                {"ship_display_name": "Krait Mark II"},
            )
            self.assertTrue(ok_ev)
        finally:
            tts.stop()
            mgr.stop()

    def test_chitchat_ship_pet_reaction_prompt_and_passive_awareness(self):
        gm = MagicMock()
        gm.get_callsign.return_value = "Commander"
        gm.should_suppress_alerts.return_value = False
        gm.get_ship_pet_settings.return_value = {
            "enabled": True,
            "pet_type": "cat",
            "pet_name": "Milo",
            "frequency": "moderate",
        }
        gm.get_profile.return_value = {
            "display_name": "Elite Dangerous",
            "universe_name": "Milky Way",
            "chitchat_history": [],
            "chitchat_allow_profanity": False,
            "chitchat_emotive_voice": True,
        }
        gm.is_character_roster_enabled.return_value = True
        gm.is_crew_banter_enabled.return_value = True
        gm.get_character_roster.return_value = [
            {"id": "first_officer", "name": "Elena", "position": "First Officer", "voice": "Sulafat", "accent": "british", "is_primary": True, "enabled": True},
            {"id": "navigation", "name": "Kael", "position": "Navigation", "voice": "Achernar", "accent": "default", "is_primary": False, "enabled": True},
        ]
        eng = MagicMock()
        eng.is_running = True
        eng.is_speaking = False
        eng._is_speaking = False
        eng.is_user_speaking = False
        eng._user_speaking = False
        eng.is_tool_executing = False

        cc = CompanionChitChatManager(gm, engine=eng)
        cc.stop()

        # Passive grounding present when enabled
        p_on = cc._build_chitchat_prompt("elite_dangerous_64", "Cruising", {"frequency": "chatty", "allow_profanity": False, "emotive_voice": False})
        self.assertIn("SHIP PET ABOARD: A ship cat named 'Milo'", p_on)

        # Passive grounding absent when disabled
        gm.get_ship_pet_settings.return_value = {"enabled": False, "pet_type": "cat", "pet_name": "Milo", "frequency": "moderate"}
        p_off = cc._build_chitchat_prompt("elite_dangerous_64", "Cruising", {"frequency": "chatty", "allow_profanity": False, "emotive_voice": False})
        self.assertNotIn("SHIP PET ABOARD", p_off)

        # Active reaction prompt targets preferred role & includes pet name and scene cue
        with patch("core.game_triggers._dispatch_engine_proactive_prompt", return_value=True) as mock_disp, \
             patch("core.game_triggers.roll_banter_speaker_count", return_value=1):
            ok = cc.dispatch_ship_pet_reaction(
                "elite_dangerous_64",
                pet_name="Milo",
                pet_type="cat",
                behavior_key="cat_jump_control_panel_alarm",
                scene_cue="The ship's cat leaped right onto the control panel and set off a momentary cockpit warning beep/alarm.",
                preferred_roles=["navigation", "first_officer"],
                state_snapshot={"ship_display_name": "Cobra Mk V"},
            )
        self.assertTrue(ok)
        sent_prompt = mock_disp.call_args[0][1]
        self.assertIn("Milo", sent_prompt)
        self.assertIn("control panel", sent_prompt)
        self.assertIn("[CHAR:navigation]", sent_prompt)
        self.assertEqual(mock_disp.call_args.kwargs["character_id"], "navigation")
        self.assertEqual(mock_disp.call_args.kwargs["voice_name"], "Achernar")

    def test_gui_bridge_and_ui_wiring(self):
        bridge = GuiBridge.__new__(GuiBridge)
        bridge.game_mgr = MagicMock()
        bridge.game_mgr.data = {"active_profile": "elite_dangerous_64"}
        bridge.game_mgr.get_profile.return_value = {"display_name": "Elite Dangerous", "module_id": "elite_dangerous"}
        bridge.game_mgr.get_ship_pet_settings.return_value = {"enabled": True, "pet_type": "cat", "pet_name": "Jonesy", "frequency": "lively"}
        bridge.game_mgr.set_ship_pet_settings.return_value = {"success": True, "game_id": "elite_dangerous_64", "enabled": True, "pet_type": "cat", "pet_name": "Jonesy", "frequency": "lively"}
        fake_mm = MagicMock()
        fake_mm.get_sound_pack_status.return_value = {"ok": True, "installed": True, "file_count": 120, "download_url": "https://github.com/Retholtz/Soleneth-Modules/releases/download/ed-sounds-v1/Elite_Dangerous_Cat_V1.zip"}
        fake_mm.download_sound_pack.return_value = {"ok": True, "file_count": 120, "already_installed": False}
        bridge._get_module_manager = MagicMock(return_value=fake_mm)

        got = bridge.get_game_ship_pet_settings("elite_dangerous_64")
        self.assertTrue(got["success"])
        self.assertTrue(got["supported"])
        self.assertEqual(got["pets"][0]["id"], "cat")
        self.assertEqual(got["sound_pack"]["file_count"], 120)

        saved = bridge.set_game_ship_pet_settings("elite_dangerous_64", True, "cat", "Jonesy", "lively")
        self.assertTrue(saved["success"])
        self.assertEqual(saved["sound_pack"]["file_count"], 120)

        dl = bridge.download_game_ship_pet_sounds("elite_dangerous_64", "cat")
        self.assertTrue(dl["success"])
        fake_mm.download_sound_pack.assert_called_once()

        html = Path("ui/static/index.html").read_text(encoding="utf-8")
        for el_id in (
            "game-ship-pet-row",
            "chk-game-ship-pet-enabled",
            "select-game-ship-pet-type",
            "input-game-ship-pet-name",
            "select-game-ship-pet-freq",
            "btn-download-ship-pet-sounds",
            "btn-test-ship-pet-sound",
        ):
            self.assertIn(f'id="{el_id}"', html)

        js = Path("ui/static/games_tab.js").read_text(encoding="utf-8")
        self.assertIn("loadShipPetSettings(activeGameId)", js)
        self.assertIn("download_game_ship_pet_sounds", js)
        self.assertIn("test_game_ship_pet_sound", js)

    def test_alias_module_id_resolution_and_repo_badges(self):
        from core.game_additional_sounds import resolve_game_module_id

        gm = MagicMock()
        gm.data = {"active_profile": "elite_dangerous_64"}
        gm.get_profile.return_value = {
            "display_name": "Elite Dangerous",
            "module_id": "elite_dangerous_64",
        }
        gm.get_ship_pet_settings.return_value = {
            "enabled": True,
            "pet_type": "cat",
            "pet_name": "Oliver",
            "frequency": "moderate",
        }
        self.assertEqual(resolve_game_module_id("elite_dangerous_64", gm), "elite_dangerous")

        bridge = GuiBridge.__new__(GuiBridge)
        bridge.game_mgr = gm
        bridge._module_manager = ModuleManager()
        got = bridge.get_game_ship_pet_settings("elite_dangerous_64")
        self.assertTrue(got["success"])
        self.assertEqual(got["module_id"], "elite_dangerous")
        self.assertTrue(got["sound_pack"]["installed"])
        self.assertEqual(got["sound_pack"]["file_count"], 120)

        # Remote index.json preserves sound_packs and adds badges even if features omits them
        sample_idx = {
            "schema_version": 1,
            "modules": [
                {
                    "id": "elite_dangerous",
                    "name": "Elite Dangerous",
                    "version": "1.0.0",
                    "author": "Soleneth",
                    "download_url": "https://raw.githubusercontent.com/Retholtz/Soleneth-Modules/main/elite_dangerous.solenethmodule.json",
                    "has_panel": True,
                    "has_companion_panel": True,
                    "has_hud": True,
                    "has_extension": True,
                    "features": ["Official", "Desktop Panel", "Phone Companion", "HUD Overlay", "Signed Extension"],
                },
                {
                    "id": "custom_audio_game",
                    "name": "Custom Audio Game",
                    "version": "1.0.0",
                    "author": "Community",
                    "download_url": "https://raw.githubusercontent.com/Retholtz/Soleneth-Modules/main/custom_audio_game.solenethmodule.json",
                    "sound_packs": {
                        "sfx/ambient": {
                            "id": "sfx/ambient",
                            "version": "1.0.0",
                            "subdir": "sfx/ambient",
                            "download_url": "https://github.com/Retholtz/Soleneth-Modules/releases/download/v1/amb.zip",
                            "sha256": "a" * 64,
                        }
                    },
                    "has_ship_pets": True,
                },
            ],
        }
        with tempfile.TemporaryDirectory() as tmpdir:
            mm = ModuleManager(
                user_modules_dir=tmpdir,
                cache_path=os.path.join(tmpdir, "cache.json"),
                http_fetcher=lambda u, t=10.0: json.dumps(sample_idx).encode("utf-8"),
            )
            res = mm.list_repo_modules(force_refresh=True)
            self.assertTrue(res["ok"])
            by_id = {m["id"]: m for m in res["modules"]}
            # Bundled elite_dangerous enriches local has_sound_packs & has_ship_pets badges!
            self.assertTrue(by_id["elite_dangerous"]["has_sound_packs"])
            self.assertTrue(by_id["elite_dangerous"]["has_ship_pets"])
            self.assertIn("Sound Packs", by_id["elite_dangerous"]["features"])
            self.assertIn("Ship Pets", by_id["elite_dangerous"]["features"])
            # Remote sound_packs dict is preserved and adds both badges
            self.assertIn("sfx/ambient", by_id["custom_audio_game"]["sound_packs"])
            self.assertIn("Sound Packs", by_id["custom_audio_game"]["features"])
            self.assertIn("Ship Pets", by_id["custom_audio_game"]["features"])

    def test_official_vs_external_sound_pack_trust_guardrails(self):
        from core.module_manager import describe_sound_pack_origin, is_official_sound_pack_url

        # Bundled Elite Dangerous module.json uses the official raw.githubusercontent.com path
        ed_mod = json.loads(Path("assets/game_modules/elite_dangerous/module.json").read_text(encoding="utf-8"))
        ed_cat_url = ed_mod["sound_packs"]["pets/cat"]["download_url"]
        self.assertEqual(
            ed_cat_url,
            "https://raw.githubusercontent.com/Retholtz/Soleneth-Modules/main/modules/elite_dangerous/soleneth/soundpacks/Elite_Dangerous_Cat_V1.zip",
        )
        self.assertTrue(is_official_sound_pack_url(ed_cat_url))
        self.assertTrue(
            is_official_sound_pack_url(
                "https://github.com/Retholtz/Soleneth-Modules/releases/download/ed-sounds-v1/Elite_Dangerous_Cat_V1.zip"
            )
        )

        ext_raw = "https://raw.githubusercontent.com/SomeUser/Soleneth/main/elite_dangerous/Soundpacks/Sound_Pack_alpha.zip"
        ext_rel = "https://github.com/SomeUser/Soleneth-Soundpacks/releases/download/v1/alpha.zip"
        self.assertFalse(is_official_sound_pack_url(ext_raw))
        info_ext = describe_sound_pack_origin(ext_rel)
        self.assertTrue(info_ext["trusted_host"])
        self.assertFalse(info_ext["is_official"])
        self.assertTrue(info_ext["is_external"])
        self.assertEqual(info_ext["source_owner"], "SomeUser")
        self.assertEqual(info_ext["source_repo"], "SomeUser/Soleneth-Soundpacks")

        opus_a = _make_opus_bytes(0.15, 510.0)
        pack_zip = _build_zip({"Cat_Meow_01.opus": opus_a})
        pack_sha = hashlib.sha256(pack_zip).hexdigest()

        with tempfile.TemporaryDirectory() as tmpdir:
            mm = ModuleManager(
                user_modules_dir=tmpdir,
                cache_path=os.path.join(tmpdir, "cache.json"),
                http_fetcher=lambda u, t=60.0: pack_zip,
            )

            # 1. Official pack downloads without allow_external
            off_res = mm.download_sound_pack(
                "custom_off",
                "pets/cat",
                download_url="https://raw.githubusercontent.com/Retholtz/Soleneth-Modules/main/modules/custom_off/soleneth/soundpacks/cat.zip",
                expected_sha256=pack_sha,
                allow_external=False,
            )
            self.assertTrue(off_res["ok"])
            self.assertTrue(off_res["is_official"])
            self.assertFalse(off_res["is_external"])

            # 2. External pack missing SHA-256 fails even with allow_external=True
            no_sha = mm.download_sound_pack(
                "custom_ext",
                "pets/cat",
                download_url=ext_raw,
                expected_sha256="",
                allow_external=True,
            )
            self.assertFalse(no_sha["ok"])
            self.assertTrue(no_sha["is_external"])
            self.assertIn("SHA-256", no_sha["error"])

            # 3. External pack with SHA-256 but allow_external=False prompts confirmation
            need_confirm = mm.download_sound_pack(
                "custom_ext",
                "pets/cat",
                download_url=ext_raw,
                expected_sha256=pack_sha,
                allow_external=False,
            )
            self.assertFalse(need_confirm["ok"])
            self.assertTrue(need_confirm["requires_confirmation"])
            self.assertTrue(need_confirm["is_external"])
            self.assertEqual(need_confirm["source_owner"], "SomeUser")

            # 4. External pack with SHA-256 and allow_external=True succeeds
            ok_ext = mm.download_sound_pack(
                "custom_ext",
                "pets/cat",
                download_url=ext_raw,
                expected_sha256=pack_sha,
                allow_external=True,
            )
            self.assertTrue(ok_ext["ok"])
            self.assertTrue(ok_ext["is_external"])
            self.assertEqual(ok_ext["source_owner"], "SomeUser")
            self.assertEqual(ok_ext["file_count"], 1)

        # GuiBridge forwards allow_external properly
        bridge = GuiBridge.__new__(GuiBridge)
        bridge.game_mgr = MagicMock()
        bridge.game_mgr.data = {"active_profile": "elite_dangerous_64"}
        bridge.game_mgr.get_profile.return_value = {"display_name": "Elite Dangerous", "module_id": "elite_dangerous"}
        fake_mm = MagicMock()
        fake_mm.download_sound_pack.return_value = {"ok": True, "file_count": 1}
        bridge._get_module_manager = MagicMock(return_value=fake_mm)
        bridge.download_game_ship_pet_sounds("elite_dangerous_64", "cat", False, True)
        self.assertTrue(fake_mm.download_sound_pack.call_args.kwargs["allow_external"])

        # Frontend prevents silent auto-download of external packs and wires explicit button
        js = Path("ui/static/games_tab.js").read_text(encoding="utf-8")
        self.assertIn("!res.sound_pack.is_external", js)
        self.assertIn("Download External Pack", js)

    def test_default_binary_fetcher_streams_over_2mb_without_json_limit(self):
        # 2.5 MB payload would fail if mistakenly routed through _default_http_fetch (2 MB MAX_MODULE_BYTES)
        big_payload = b"Z" * (2 * 1024 * 1024 + 512 * 1024)
        chunks = [big_payload[i:i + 65536] for i in range(0, len(big_payload), 65536)] + [b""]

        fake_resp = MagicMock()
        fake_resp.__enter__.return_value = fake_resp
        fake_resp.__exit__.return_value = False
        fake_resp.read.side_effect = chunks

        fake_opener = MagicMock()
        fake_opener.open.return_value = fake_resp

        with tempfile.TemporaryDirectory() as tmpdir:
            mm = ModuleManager(user_modules_dir=tmpdir, cache_path=os.path.join(tmpdir, "cache.json"))
            self.assertFalse(mm._has_custom_http_fetcher)
            with patch("core.module_manager.urllib.request.build_opener", return_value=fake_opener) as mock_build, \
                 patch.object(mm, "_default_http_fetch", side_effect=AssertionError("Must not call 2 MB JSON fetcher")):
                got = mm._fetch_binary_asset(
                    "https://raw.githubusercontent.com/Retholtz/Soleneth-Modules/main/modules/elite_dangerous/soleneth/soundpacks/Elite_Dangerous_Cat_V1.zip",
                    timeout=60.0,
                )
        mock_build.assert_called_once()
        fake_opener.open.assert_called_once()
        self.assertEqual(len(got), len(big_payload))

    def test_pet_sfx_does_not_trigger_ambient_grace_cooldown(self):
        from core.tts_manager import AmbientAudioItem, TTSManager

        played = []
        tts = TTSManager(engine=None, playback_callback=lambda pcm, sr: played.append(len(pcm)), post_speech_delay_sec=0.0)
        try:
            pet_item = AmbientAudioItem(
                text="",
                pcm_bytes=b"\x00\x00" * 120,
                sample_rate=24000,
                apply_bandpass=False,
                sender="Oliver",
                channel="pet_sfx",
            )
            ok = tts.play_item_blocking(pet_item, realtime_pacing=False)
            self.assertTrue(ok)
            self.assertEqual(tts._last_ambient_finished_mono, 0.0)
            self.assertFalse(tts.has_ambient_activity(recent_grace_sec=8.0))

            # Non-pet game SFX channel (e.g. MSFS aircraft_sfx) also skips grace cooldown
            msfs_item = AmbientAudioItem(
                text="",
                pcm_bytes=b"\x00\x00" * 120,
                sample_rate=24000,
                apply_bandpass=False,
                sender="Cabin",
                channel="aircraft_sfx",
            )
            self.assertTrue(tts.play_item_blocking(msfs_item, realtime_pacing=False))
            self.assertEqual(tts._last_ambient_finished_mono, 0.0)
            self.assertFalse(tts.has_ambient_activity(recent_grace_sec=8.0))

            # Explicit is_sfx=True skips grace cooldown regardless of channel name
            custom_sfx = AmbientAudioItem(
                text="",
                pcm_bytes=b"\x00\x00" * 120,
                sample_rate=24000,
                apply_bandpass=False,
                sender="Cockpit",
                channel="cabin_audio",
                is_sfx=True,
            )
            self.assertTrue(tts.play_item_blocking(custom_sfx, realtime_pacing=False))
            self.assertEqual(tts._last_ambient_finished_mono, 0.0)
            self.assertFalse(tts.has_ambient_activity(recent_grace_sec=8.0))

            # Non-pet ambient radio still stamps the grace cooldown
            radio_item = AmbientAudioItem(
                text="Clear for departure.",
                pcm_bytes=b"\x00\x00" * 120,
                sample_rate=24000,
                apply_bandpass=False,
                sender="ATC",
                channel="station",
            )
            ok2 = tts.play_item_blocking(radio_item, realtime_pacing=False)
            self.assertTrue(ok2)
            self.assertGreater(tts._last_ambient_finished_mono, 0.0)
            self.assertTrue(tts.has_ambient_activity(recent_grace_sec=8.0))
        finally:
            tts.stop()

    def test_inject_tactical_alert_allows_pet_reaction_during_grace_window(self):
        import asyncio
        from core.engine import SolenethEngine

        with patch.object(SolenethEngine, "__init__", lambda self, *a, **kw: None):
            eng = SolenethEngine()
            eng.audio = None
            eng.is_running = True
            eng.is_speaking = False
            eng._is_speaking = False
            eng.is_tool_executing = False
            eng.is_effective_game_mode_active = MagicMock(return_value=True)
            eng.tts_manager = MagicMock()
            eng.tts_manager.has_ambient_activity.return_value = False
            eng.client = None
            eng.genai_client = None
            eng.config_getter = MagicMock(return_value={})
            eng.game_mgr = None
            eng.game_engine = None
            eng._get_tts_playback_lock = MagicMock(return_value=MagicMock(locked=MagicMock(return_value=False)))

            asyncio.run(eng.inject_tactical_alert("[COMPANION CHIT-CHAT — SHIP PET REACTION] Oliver knocked over a mug."))
            eng.tts_manager.has_ambient_activity.assert_called_with(recent_grace_sec=0.0)

            eng.tts_manager.has_ambient_activity.reset_mock()
            asyncio.run(eng.inject_tactical_alert("[COMPANION CHIT-CHAT — SFX REACTION] Cabin turbulence rattle."))
            eng.tts_manager.has_ambient_activity.assert_called_with(recent_grace_sec=0.0)

            eng.tts_manager.has_ambient_activity.reset_mock()
            asyncio.run(eng.inject_tactical_alert("[COMPANION CHIT-CHAT — AMBIENT REACTION] Seatbelt chime."))
            eng.tts_manager.has_ambient_activity.assert_called_with(recent_grace_sec=0.0)

            eng.tts_manager.has_ambient_activity.reset_mock()
            asyncio.run(eng.inject_tactical_alert("[COMPANION CHIT-CHAT] Routine cruising banter."))
            eng.tts_manager.has_ambient_activity.assert_called_with(recent_grace_sec=8.0)

    def test_ship_pet_moment_logs_queue_and_reaction_dispatch(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            clip_path = os.path.join(tmpdir, "Cat_Breaking_Glass_01.opus")
            Path(clip_path).write_bytes(b"OggS")

            gm = MagicMock()
            gm.get_ship_pet_settings.return_value = {
                "enabled": True,
                "pet_type": "cat",
                "pet_name": "Oliver",
                "frequency": "moderate",
            }
            gm.get_chitchat_settings.return_value = {"frequency": "moderate"}

            captured = {}

            def _fake_enqueue(*args, **kwargs):
                captured["on_done"] = kwargs.get("on_play_complete")
                return True

            fake_tts = MagicMock()
            fake_tts.is_ptt_or_user_active.return_value = False
            fake_tts.enqueue_audio_file.side_effect = _fake_enqueue

            fake_eng = MagicMock()
            fake_eng.tts_manager = fake_tts
            fake_cc = MagicMock()
            fake_cc.dispatch_ship_pet_reaction.return_value = True

            mgr = ShipPetManager(
                gm,
                engine=fake_eng,
                chitchat_manager=fake_cc,
                start_thread=False,
                reaction_delay_sec=0.0,
                min_reaction_cooldown_sec=0.0,
                rng=lambda: 0.0,
            )
            with patch.object(mgr, "discover_pet_clips", return_value={"cat_breaking_glass": [clip_path]}), \
                 patch("core.game_additional_sounds.logger.info") as mock_info:
                ok = mgr.trigger_pet_moment("elite_dangerous_64", state_snapshot={})
                self.assertTrue(ok)
                captured["on_done"](True)

            msgs = [c.args[0] for c in mock_info.call_args_list if c.args]
            self.assertTrue(any("Queued %s clip" in m for m in msgs))
            self.assertTrue(any("Dispatching crew reaction" in m for m in msgs))

    def test_elite_module_declares_ship_pet_suppress_when_flags(self):
        mod_path = Path("assets/game_modules/elite_dangerous/module.json")
        mod_data = json.loads(mod_path.read_text(encoding="utf-8"))
        sp = mod_data.get("ship_pets") or {}
        suppress = sp.get("suppress_when_flags")
        self.assertIsInstance(suppress, list)
        for flag in ("on_foot", "in_srv", "in_fighter", "in_taxi", "in_menu_or_loading"):
            self.assertIn(flag, suppress)

    def test_ship_pet_suppression_ed_and_nested_state_flags(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            clip_path = os.path.join(tmpdir, "Cat_Meow_01.opus")
            Path(clip_path).write_bytes(b"OggS")

            gm = MagicMock()
            gm.get_profile.return_value = {"display_name": "Elite Dangerous", "module_id": "elite_dangerous"}
            gm.get_ship_pet_settings.return_value = {
                "enabled": True,
                "pet_type": "cat",
                "pet_name": "Oliver",
                "frequency": "moderate",
            }
            gm.get_chitchat_settings.return_value = {"frequency": "chatty"}

            fake_tts = MagicMock()
            fake_tts.is_ptt_or_user_active.return_value = False
            fake_tts.enqueue_audio_file.return_value = True

            fake_eng = MagicMock()
            fake_eng.tts_manager = fake_tts

            mgr = ShipPetManager(gm, engine=fake_eng, start_thread=False, rng=lambda: 0.0)
            with patch.object(mgr, "discover_pet_clips", return_value={"cat_meow": [clip_path]}):
                for flag in ("on_foot", "in_srv", "in_fighter", "in_taxi", "in_menu_or_loading"):
                    self.assertFalse(
                        mgr.trigger_pet_moment("elite_dangerous_64", state_snapshot={flag: True}, start_worker=False),
                        f"Expected trigger_pet_moment suppressed when {flag}=True",
                    )
                    self.assertFalse(
                        mgr.on_telemetry_event("elite_dangerous_64", "Interdicted", {}, {flag: True}),
                        f"Expected on_telemetry_event suppressed when {flag}=True",
                    )

                # Nested state_flags (e.g. Flags2 bitmask flags like in_taxi not mirrored in flag_to_state)
                self.assertFalse(
                    mgr.trigger_pet_moment(
                        "elite_dangerous_64",
                        state_snapshot={"state_flags": {"in_taxi": True}},
                        start_worker=False,
                    )
                )
                self.assertFalse(
                    mgr.on_telemetry_event(
                        "elite_dangerous_64",
                        "Interdicted",
                        {},
                        {"state_flags": {"in_taxi": True}},
                    )
                )

                # Allowed when aboard ship with all suppress flags cleared
                self.assertTrue(
                    mgr.trigger_pet_moment(
                        "elite_dangerous_64",
                        state_snapshot={"in_main_ship": True, "state_flags": {"on_foot": False, "in_taxi": False}},
                        start_worker=False,
                    )
                )

    def test_ship_pet_suppression_is_game_agnostic_from_module_json(self):
        msfs_module = {
            "module_id": "msfs_2024",
            "ship_pets": {
                "enabled": True,
                "suppress_when_flags": ["outside_aircraft", "in_menu"],
                "require_flags": ["in_cockpit"],
            },
        }
        with tempfile.TemporaryDirectory() as tmpdir:
            clip_path = os.path.join(tmpdir, "Cat_Purr_01.opus")
            Path(clip_path).write_bytes(b"OggS")

            gm = MagicMock()
            gm.get_profile.return_value = {"display_name": "MSFS 2024", "module_id": "msfs_2024"}
            gm.get_ship_pet_settings.return_value = {
                "enabled": True,
                "pet_type": "cat",
                "pet_name": "Maverick",
                "frequency": "moderate",
            }
            gm.get_chitchat_settings.return_value = {"frequency": "chatty"}

            fake_tts = MagicMock()
            fake_tts.is_ptt_or_user_active.return_value = False
            fake_tts.enqueue_audio_file.return_value = True
            fake_eng = MagicMock()
            fake_eng.tts_manager = fake_tts

            mgr = ShipPetManager(gm, engine=fake_eng, start_thread=False, rng=lambda: 0.0)
            with patch("core.game_additional_sounds.get_module_for_game", return_value=msfs_module), \
                 patch.object(mgr, "discover_pet_clips", return_value={"cat_purr": [clip_path]}):
                # Suppressed by module-declared flag (top-level & nested)
                self.assertFalse(mgr.trigger_pet_moment("msfs_2024", state_snapshot={"outside_aircraft": True, "in_cockpit": True}, start_worker=False))
                self.assertFalse(mgr.trigger_pet_moment("msfs_2024", state_snapshot={"state_flags": {"outside_aircraft": True}, "in_cockpit": True}, start_worker=False))
                # Suppressed when require_flags is missing/false
                self.assertFalse(mgr.trigger_pet_moment("msfs_2024", state_snapshot={"outside_aircraft": False, "in_cockpit": False}, start_worker=False))
                # Allowed even when Elite's `on_foot` is True because MSFS didn't list it
                self.assertTrue(mgr.trigger_pet_moment("msfs_2024", state_snapshot={"on_foot": True, "outside_aircraft": False, "in_menu": False, "in_cockpit": True}, start_worker=False))

    def test_on_done_skips_crew_reaction_if_left_ship_mid_clip(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            clip_path = os.path.join(tmpdir, "Cat_Breaking_Glass_01.opus")
            Path(clip_path).write_bytes(b"OggS")

            gm = MagicMock()
            gm.get_profile.return_value = {"display_name": "Elite Dangerous", "module_id": "elite_dangerous"}
            gm.get_ship_pet_settings.return_value = {
                "enabled": True,
                "pet_type": "cat",
                "pet_name": "Oliver",
                "frequency": "moderate",
            }
            gm.get_chitchat_settings.return_value = {"frequency": "moderate"}
            adapter = MagicMock()
            adapter.get_state.return_value = {"in_srv": True}
            adapter.get_state_flags.return_value = {"in_srv": True}
            gm.active_telemetry_adapter = adapter

            captured = {}

            def _fake_enqueue(*args, **kwargs):
                captured["on_done"] = kwargs.get("on_play_complete")
                return True

            fake_tts = MagicMock()
            fake_tts.is_ptt_or_user_active.return_value = False
            fake_tts.enqueue_audio_file.side_effect = _fake_enqueue
            fake_eng = MagicMock()
            fake_eng.tts_manager = fake_tts
            fake_cc = MagicMock()

            mgr = ShipPetManager(
                gm,
                engine=fake_eng,
                chitchat_manager=fake_cc,
                start_thread=False,
                reaction_delay_sec=0.0,
                min_reaction_cooldown_sec=0.0,
                rng=lambda: 0.0,
            )
            with patch.object(mgr, "discover_pet_clips", return_value={"cat_breaking_glass": [clip_path]}):
                self.assertTrue(mgr.trigger_pet_moment("elite_dangerous_64", state_snapshot={"in_main_ship": True}))
                # Player transitioned to SRV before clip finished
                captured["on_done"](True)

            fake_cc.dispatch_ship_pet_reaction.assert_not_called()

    def test_chitchat_grounding_respects_ship_pet_suppression_flags(self):
        gm = MagicMock()
        gm.get_callsign.return_value = "Commander"
        gm.should_suppress_alerts.return_value = False
        gm.get_ship_pet_settings.return_value = {
            "enabled": True,
            "pet_type": "cat",
            "pet_name": "Milo",
            "frequency": "moderate",
        }
        gm.get_profile.return_value = {
            "display_name": "Elite Dangerous",
            "module_id": "elite_dangerous",
            "universe_name": "Milky Way",
            "chitchat_history": [],
            "chitchat_allow_profanity": False,
            "chitchat_emotive_voice": True,
        }
        gm.is_character_roster_enabled.return_value = False
        eng = MagicMock()
        eng.is_running = True

        cc = CompanionChitChatManager(gm, engine=eng)
        cc.stop()

        for flag in ("on_foot", "in_srv", "in_fighter"):
            adapter = MagicMock()
            adapter.get_state.return_value = {flag: True}
            adapter.get_state_flags.return_value = {flag: True}
            gm.active_telemetry_adapter = adapter
            prompt = cc._build_chitchat_prompt(
                "elite_dangerous_64",
                "Exploring",
                {"frequency": "chatty", "allow_profanity": False, "emotive_voice": False},
            )
            self.assertNotIn("SHIP PET ABOARD", prompt, f"Expected SHIP PET ABOARD omitted when {flag}=True")

        adapter = MagicMock()
        adapter.get_state.return_value = {"in_main_ship": True}
        adapter.get_state_flags.return_value = {"in_main_ship": True}
        gm.active_telemetry_adapter = adapter
        prompt_aboard = cc._build_chitchat_prompt(
            "elite_dangerous_64",
            "Cruising",
            {"frequency": "chatty", "allow_profanity": False, "emotive_voice": False},
        )
        self.assertIn("SHIP PET ABOARD: A ship cat named 'Milo'", prompt_aboard)

    def test_validate_game_module_preserves_ship_pets_suppression_rules(self):
        from core.game_modules import validate_game_module

        ok, sanitized, err = validate_game_module({
            "module_id": "custom_sim",
            "display_name": "Custom Sim",
            "ship_pets": {
                "enabled": True,
                "default_pet": "dog",
                "suppress_when_flags": ["outside_aircraft", "  ", "in_menu"],
                "require_flags": ["in_cockpit"],
                "pets": [{"id": "dog", "label": "Dog"}],
            },
            "sound_packs": {
                "pets/dog": {"id": "pets/dog", "subdir": "pets/dog"},
            },
        })
        self.assertTrue(ok, err)
        self.assertEqual(sanitized["ship_pets"]["suppress_when_flags"], ["outside_aircraft", "in_menu"])
        self.assertEqual(sanitized["ship_pets"]["require_flags"], ["in_cockpit"])
        self.assertEqual(sanitized["ship_pets"]["default_pet"], "dog")
        self.assertEqual(sanitized["sound_packs"]["pets/dog"]["id"], "pets/dog")

        # Explicit empty suppress_when_flags list is preserved (not dropped)
        ok_empty, san_empty, err_empty = validate_game_module({
            "module_id": "custom_sim_2",
            "display_name": "Custom Sim 2",
            "ship_pets": {
                "enabled": True,
                "suppress_when_flags": [],
            },
        })
        self.assertTrue(ok_empty, err_empty)
        self.assertEqual(san_empty["ship_pets"]["suppress_when_flags"], [])

    def test_ship_pet_reaction_routes_through_llm_and_records_chatter_activity(self):
        import asyncio
        from unittest.mock import MagicMock, patch
        from core.engine import SolenethEngine
        from core.game_triggers import CompanionChitChatManager

        # 1. inject_tactical_alert treats SHIP PET REACTION as needs_llm=True
        eng = SolenethEngine.__new__(SolenethEngine)
        eng.audio = None
        eng.is_running = True
        eng.is_speaking = False
        eng._is_speaking = False
        eng.is_tool_executing = False
        eng.is_effective_game_mode_active = MagicMock(return_value=True)
        eng.tts_manager = MagicMock()
        eng.tts_manager.has_ambient_activity.return_value = False
        fake_resp = MagicMock()
        fake_resp.text = "Oliver, get off the power distribution panel!"
        fake_cli = MagicMock()
        fake_cli.models.generate_content.return_value = fake_resp
        eng.genai_client = fake_cli
        eng.config_getter = MagicMock(return_value={})
        eng.game_mgr = None
        eng.game_engine = None
        eng._get_tier1_fast_model = MagicMock(return_value="gemini-test-flash")
        eng._get_active_roster_game_id = MagicMock(return_value="")
        eng._get_tts_playback_lock = MagicMock(return_value=MagicMock(locked=MagicMock(return_value=False)))
        eng._synthesize_and_play_economy_tts = MagicMock()

        asyncio.run(eng.inject_tactical_alert("[COMPANION CHIT-CHAT — SHIP PET REACTION] Oliver knocked over a mug."))
        fake_cli.models.generate_content.assert_called_once()

        # 2. dispatch_ship_pet_reaction calls _get_settings, updates _last_chitchat_ts, and records crew activity
        gm = MagicMock()
        gm.get_profile.return_value = {
            "display_name": "Elite Dangerous",
            "universe_name": "Milky Way",
            "chitchat_frequency": "occasional",
            "chitchat_emotive_voice": True,
            "chitchat_allow_profanity": False,
        }
        gm.is_character_roster_enabled.return_value = False
        gm.should_suppress_alerts.return_value = False
        fake_eng2 = MagicMock()
        fake_eng2.is_running = True
        fake_eng2.is_speaking = False
        fake_eng2._is_speaking = False
        fake_eng2.is_user_speaking = False
        fake_eng2._user_speaking = False
        fake_eng2.is_tool_executing = False
        cc = CompanionChitChatManager(gm, engine=fake_eng2)
        try:
            with patch("core.game_triggers._dispatch_engine_proactive_prompt", return_value=True) as mock_disp:
                ok = cc.dispatch_ship_pet_reaction(
                    "elite_dangerous_64",
                    pet_name="Oliver",
                    pet_type="cat",
                    behavior_key="cat_push_mug_on_floor",
                    scene_cue="Oliver shoved a mug off the console.",
                )
            self.assertTrue(ok)
            self.assertGreater(cc._last_chitchat_ts, 0.0)
            self.assertEqual(cc._session_chitchat_count, 1)
            gm.record_ambient_chatter_activity.assert_called_once_with("elite_dangerous_64", source="crew")
            sent_prompt = mock_disp.call_args[0][1]
            self.assertIn("[VOCAL DELIVERY:", sent_prompt)
        finally:
            cc.stop()

    def test_ship_pet_ambient_loop_defers_for_shared_breathing_room(self):
        import time
        from core.game_additional_sounds import GameAdditionalSoundsManager

        gm = MagicMock()
        gm.game_mode_enabled = True
        gm.data = {"active_profile": "elite_dangerous_64"}
        gm.get_ship_pet_settings.return_value = {
            "enabled": True,
            "pet_type": "cat",
            "pet_name": "Oliver",
            "frequency": "moderate",
        }
        gm.is_game_running.return_value = True
        gm.get_ambient_chatter_cooldown_remaining.return_value = 45.0

        eng = GameAdditionalSoundsManager(gm, engine=MagicMock(), rng=lambda: 0.5)
        eng._next_ambient_ts = time.monotonic() - 1.0
        eng.trigger_pet_moment = MagicMock()

        waits = {"n": 0}

        def _wait_once(timeout=5.0):
            waits["n"] += 1
            return waits["n"] >= 2

        with patch.object(eng._stop_event, "wait", side_effect=_wait_once):
            eng._ambient_loop()
        eng.trigger_pet_moment.assert_not_called()
        self.assertGreater(eng._next_ambient_ts, time.monotonic() + 40.0)

    def test_custom_non_elite_module_declarative_catalog_and_core_cleanliness(self):
        # 1. core/game_additional_sounds.py must contain zero Elite-specific hardcoding
        src = Path("core/game_additional_sounds.py").read_text(encoding="utf-8").lower()
        for forbidden in ("elite_dangerous", "interdicted", "cat_breaking_glass", "ed_event_pet_reactions"):
            self.assertNotIn(forbidden, src, f"Found Elite-specific token '{forbidden}' in core/game_additional_sounds.py")

        # 2. A custom non-Elite module can declare inline behavior_catalogs & event_reactions
        rpg_module = {
            "module_id": "fantasy_rpg",
            "ship_pets": {
                "enabled": True,
                "suppress_when_flags": ["in_cutscene"],
                "behavior_catalogs": {
                    "wolf": {
                        "wolf_growl": {
                            "reaction_prob": 1.0,
                            "ambient_weight": 1.0,
                            "preferred_roles": ["scout"],
                            "scene_cue": "The camp wolf let out a low warning growl into the fog.",
                        }
                    }
                },
                "event_reactions": {
                    "ambush_started": {
                        "behaviors": ["wolf_growl"],
                        "probability": 1.0,
                        "cooldown_sec": 30.0,
                    }
                },
            },
        }
        with tempfile.TemporaryDirectory() as tmpdir:
            clip_path = os.path.join(tmpdir, "Wolf_Growl_01.opus")
            Path(clip_path).write_bytes(b"OggS")

            gm = MagicMock()
            gm.get_profile.return_value = {"display_name": "Fantasy RPG", "module_id": "fantasy_rpg"}
            gm.get_ship_pet_settings.return_value = {
                "enabled": True,
                "pet_type": "wolf",
                "pet_name": "Fen",
                "frequency": "moderate",
            }
            gm.get_chitchat_settings.return_value = {"frequency": "occasional"}

            captured = {}

            def _fake_enqueue(*args, **kwargs):
                captured["on_done"] = kwargs.get("on_play_complete")
                return True

            fake_tts = MagicMock()
            fake_tts.is_ptt_or_user_active.return_value = False
            fake_tts.enqueue_audio_file.side_effect = _fake_enqueue
            fake_eng = MagicMock()
            fake_eng.tts_manager = fake_tts
            fake_cc = MagicMock()

            mgr = GameAdditionalSoundsManager(
                gm,
                engine=fake_eng,
                chitchat_manager=fake_cc,
                start_thread=False,
                reaction_delay_sec=0.0,
                min_reaction_cooldown_sec=0.0,
                rng=lambda: 0.0,
            )
            with patch("core.game_additional_sounds.get_module_for_game", return_value=rpg_module), \
                 patch.object(mgr, "discover_pet_clips", return_value={"wolf_growl": [clip_path]}):
                self.assertTrue(mgr.on_telemetry_event("fantasy_rpg", "ambush_started", {}, {"in_cutscene": False}))
                captured["on_done"](True)

            fake_cc.dispatch_ship_pet_reaction.assert_called_once()
            kwargs = fake_cc.dispatch_ship_pet_reaction.call_args.kwargs
            self.assertEqual(kwargs["pet_name"], "Fen")
            self.assertEqual(kwargs["pet_type"], "wolf")
            self.assertEqual(kwargs["behavior_key"], "wolf_growl")
            self.assertEqual(kwargs["preferred_roles"], ["scout"])
            self.assertIn("warning growl into the fog", kwargs["scene_cue"])


if __name__ == "__main__":
    unittest.main()
