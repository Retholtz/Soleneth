"""
Unit tests for unified bracketed speaker labels across Elite Dangerous
Ambient Radio (FC/SC/Station/Settlement/NPC), Ship Crew proactive/turn
events, TTSManager playback hooks, GuiBridge, VR HUD fallback, HUD overlay,
Phone Companion, and main desktop chat.
"""

from __future__ import annotations

import collections
import json
import os
import queue
import tempfile
import threading
import unittest
from types import SimpleNamespace

import numpy as np

from core.engine import SolenethEngine
from core.game_extensions import load_bundled_submodule
from core.game_manager import GameManager
from core.gui_bridge import GuiBridge
from core.tts_manager import TTSManager
from ui.hud_window import HUDBridge

_ambient_mod = load_bundled_submodule("elite_dangerous", "ambient_radio")
AmbientRadioEngine = _ambient_mod.AmbientRadioEngine


def _make_pcm_sine(freq_hz: float = 440.0, duration_sec: float = 0.08, sample_rate: int = 24000) -> bytes:
    n = int(sample_rate * duration_sec)
    t = np.arange(n, dtype=np.float32) / float(sample_rate)
    return np.round(0.25 * np.sin(2.0 * np.pi * freq_hz * t) * 32767.0).astype(np.int16).tobytes()


class _FakeAudioBuffer:
    def __init__(self):
        self.ptt_active = False
        self._is_in_speech = False
        self.is_speaking = False

    def clear_output_buffer(self):
        pass

    def is_output_empty(self):
        return True


class _DummyEngine:
    def __init__(self):
        self.is_speaking = False
        self._is_speaking = False
        self.is_user_speaking = False
        self._user_speaking = False
        self._ptt_active = False
        self.audio = _FakeAudioBuffer()
        self.events = []

    def notify(self, event_type: str, data: dict):
        self.events.append((event_type, dict(data)))

    def _emit_tts_pcm_chunk(self, chunk: bytes, sample_rate: int = 24000):
        pass

    def _finish_tts_output(self):
        pass

    def is_effective_game_mode_active(self):
        return False

    def is_ttrpg_session_active(self):
        return False


class TestSpeakerLabels(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._games_dir = os.path.join(self._tmp.name, "games")
        os.makedirs(self._games_dir, exist_ok=True)
        with open(os.path.join(self._games_dir, "elite_dangerous_64.json"), "w", encoding="utf-8") as fh:
            json.dump(
                {
                    "display_name": "Elite Dangerous",
                    "process_name": "EliteDangerous64.exe",
                    "module_id": "elite_dangerous",
                    "fleet_carrier_identifier": "Lone Wolf (T9J-44F)",
                    "fleet_carrier_market_id": 3705999111,
                    "squadron_carrier_identifier": "Wolfpack Bastion (SQD-888)",
                    "squadron_carrier_market_id": 3705999222,
                },
                fh,
            )
        self.gm = GameManager(profiles_path=None, games_dir=self._games_dir)
        self.gm.data["active_profile"] = "elite_dangerous_64"
        self.gm._get_module_local_profile_cfg = lambda *a, **kw: None
        self.gm.set_ambient_radio_settings(
            "elite_dangerous_64",
            frequency="moderate",
            station_enabled=True,
            npc_enabled=True,
            carrier_enabled=True,
            bandpass_filter=False,
        )
        prof = self.gm.get_profile("elite_dangerous_64")
        prof["fleet_carrier_roster"] = []
        self.gm.save_carrier_roster_member(
            "elite_dangerous_64",
            "fleet_carrier",
            {
                "id": "fc_charon",
                "name": "Charon",
                "position": "Carrier Flight Control",
                "voice": "Charon",
                "accent": "british",
                "enabled": True,
            },
        )
        prof["squadron_carrier_roster"] = []
        self.gm.save_carrier_roster_member(
            "elite_dangerous_64",
            "squadron_carrier",
            {
                "id": "sc_vance",
                "name": "Vance",
                "position": "Squadron Operations Lead",
                "voice": "Fenrir",
                "accent": "american",
                "enabled": True,
            },
        )
        self.gm.set_carrier_roster_settings(
            "elite_dangerous_64",
            "fleet_carrier",
            enabled=True,
            random_voices=False,
        )
        self.gm.set_carrier_roster_settings(
            "elite_dangerous_64",
            "squadron_carrier",
            enabled=True,
            random_voices=False,
        )

    def tearDown(self):
        self._tmp.cleanup()

    def test_format_speaker_label_all_categories(self):
        self.assertEqual(AmbientRadioEngine.format_speaker_label("fleet_carrier", "Charon"), "FC - Charon")
        self.assertEqual(AmbientRadioEngine.format_speaker_label("fleet_carrier", "FC - Charon"), "FC - Charon")
        self.assertEqual(AmbientRadioEngine.format_speaker_label("squadron_carrier", "Vance"), "SC - Vance")
        self.assertEqual(AmbientRadioEngine.format_speaker_label("squadron_carrier", "SC - Vance"), "SC - Vance")
        self.assertEqual(
            AmbientRadioEngine.format_speaker_label("station", "Jameson Memorial", station_type="Orbis"),
            "Station - Jameson Memorial",
        )
        self.assertEqual(
            AmbientRadioEngine.format_speaker_label("station", "Dav's Hope", station_type="OnFootSettlement"),
            "Settlement - Dav's Hope",
        )
        self.assertEqual(
            AmbientRadioEngine.format_speaker_label("settlement", "Dav's Hope"),
            "Settlement - Dav's Hope",
        )
        self.assertEqual(
            AmbientRadioEngine.format_speaker_label("npc", "Prospector ALP-42"),
            "Prospector ALP-42",
        )

    def test_approach_settlement_and_ambient_tick_labels(self):
        eng = _DummyEngine()
        tts = TTSManager(engine=eng, playback_callback=lambda c, sr: None)
        tts._ensure_worker_started = lambda: None
        pcm = _make_pcm_sine()
        radio = AmbientRadioEngine(
            game_manager=self.gm,
            tts_manager=tts,
            engine=eng,
            llm_generator=lambda prompt, max_tokens=75: "Clear to touch down at pad two.",
            tts_synthesizer=lambda text, voice, accent, pace="natural": pcm,
        )

        res_ev = radio.handle_telemetry_event(
            "elite_dangerous_64",
            "ApproachSettlement",
            {"event": "ApproachSettlement", "Name": "Dav's Hope", "MarketID": 128662520},
            dispatch_async=False,
        )
        self.assertIsNotNone(res_ev)
        ctx = radio._get_ctx("elite_dangerous_64")
        self.assertEqual(ctx["station_name"], "Dav's Hope")
        self.assertEqual(ctx["station_type"], "OnFootSettlement")

        tick_settlement = radio.trigger_ambient_tick("elite_dangerous_64", dispatch_async=False)
        self.assertIsNotNone(tick_settlement)
        self.assertEqual(tick_settlement["channel"], "settlement")
        self.assertEqual(tick_settlement["speaker_label"], "Settlement - Dav's Hope")

        # Drain queued ambient item synchronously and verify chat_event emitted on play
        item = tts._queue.popleft()
        self.assertTrue(tts.play_item_blocking(item, realtime_pacing=False))
        self.assertTrue(any(
            ev == "chat_event"
            and payload.get("speaker_label") == "Settlement - Dav's Hope"
            and payload.get("speaker_name") == "Settlement - Dav's Hope"
            and payload.get("ambient_radio") is True
            for ev, payload in eng.events
        ))

    def test_owned_carrier_docked_tick_uses_fc_and_sc_channels(self):
        eng = _DummyEngine()
        tts = TTSManager(engine=eng, playback_callback=lambda c, sr: None)
        tts._ensure_worker_started = lambda: None
        pcm = _make_pcm_sine()
        radio = AmbientRadioEngine(
            game_manager=self.gm,
            tts_manager=tts,
            engine=eng,
            llm_generator=lambda prompt, max_tokens=75: "Refinery pressure nominal, Commander.",
            tts_synthesizer=lambda text, voice, accent, pace="natural": pcm,
        )

        # Docked on owned Fleet Carrier
        radio.handle_telemetry_event(
            "elite_dangerous_64",
            "Location",
            {
                "event": "Location",
                "Docked": True,
                "StationName": "Lone Wolf",
                "StationType": "FleetCarrier",
                "MarketID": 3705999111,
            },
            dispatch_async=False,
        )
        fc_tick = radio.trigger_ambient_tick("elite_dangerous_64", dispatch_async=False)
        self.assertEqual(fc_tick["channel"], "fleet_carrier")
        self.assertEqual(fc_tick["speaker_label"], "FC - Charon")
        tts._queue.clear()

        # Docked on owned Squadron Carrier
        radio.handle_telemetry_event(
            "elite_dangerous_64",
            "Location",
            {
                "event": "Location",
                "Docked": True,
                "StationName": "Wolfpack Bastion",
                "StationType": "FleetCarrier",
                "MarketID": 3705999222,
            },
            dispatch_async=False,
        )
        sc_tick = radio.trigger_ambient_tick("elite_dangerous_64", dispatch_async=False)
        self.assertEqual(sc_tick["channel"], "squadron_carrier")
        self.assertEqual(sc_tick["speaker_label"], "SC - Vance")

    def test_tts_on_play_start_skipped_when_preempted_or_rejected(self):
        eng = _DummyEngine()
        tts = TTSManager(engine=eng, playback_callback=lambda c, sr: None)
        pcm = _make_pcm_sine()
        fired = []

        # 1. Higher-priority active prevents enqueue and does not fire callback
        eng.is_speaking = True
        enqueued = tts.enqueue_ambient(
            pcm,
            apply_bandpass=False,
            sender="Charon",
            text="Should not play",
            channel="fleet_carrier",
            start_worker=False,
            allow_queue_when_busy=False,
            on_play_start=lambda: fired.append("rejected"),
        )
        self.assertFalse(enqueued)
        self.assertEqual(fired, [])

        # 2. Enqueued cleanly, then preempted before playback starts -> does not fire callback
        eng.is_speaking = False
        enqueued2 = tts.enqueue_ambient(
            pcm,
            apply_bandpass=False,
            sender="Charon",
            text="Preempted before play",
            channel="fleet_carrier",
            start_worker=False,
            on_play_start=lambda: fired.append("preempted"),
        )
        self.assertTrue(enqueued2)
        item2 = tts._queue.popleft()
        tts._cancel_event.set()
        self.assertFalse(tts.play_item_blocking(item2, realtime_pacing=False))
        self.assertEqual(fired, [])

    def test_post_proactive_event_crew_vs_system_alert(self):
        fake_eng = _DummyEngine()
        fake_eng.config_getter = lambda: {"api": {"agent_name": "Soleneth"}}
        fake_eng.game_engine = None
        fake_eng.game_mgr = None
        fake_eng.notification_dispatcher = None

        SolenethEngine.post_proactive_event(
            fake_eng,
            alert_text="Fuel scoop complete.",
            source="Seraphina",
            speaker_label="Seraphina",
        )
        SolenethEngine.post_proactive_event(
            fake_eng,
            alert_text="Friend came online.",
            source="Steam",
        )

        self.assertEqual(len(fake_eng.events), 2)
        ev0, p0 = fake_eng.events[0]
        self.assertEqual(ev0, "chat_event")
        self.assertEqual(p0["speaker_label"], "Seraphina")
        self.assertEqual(p0["speaker_name"], "Seraphina")
        self.assertEqual(p0["agent_name"], "Seraphina")
        self.assertEqual(p0["content"], "Fuel scoop complete.")

        ev1, p1 = fake_eng.events[1]
        self.assertEqual(ev1, "chat_event")
        self.assertEqual(p1["agent_name"], "Soleneth")
        self.assertEqual(p1["content"], "🔔 [Steam] Friend came online.")

    def test_gui_bridge_forwards_speaker_label_and_vr_caption(self):
        bridge = GuiBridge.__new__(GuiBridge)
        bridge._is_shutting_down = False
        bridge._js_lock = threading.RLock()
        bridge._js_dispatcher_thread = None
        bridge._js_event_queue = queue.Queue()
        bridge._companion_recent_transcript = collections.deque(maxlen=20)
        broadcasts = []
        bridge._companion_server = SimpleNamespace(
            broadcast=lambda ev, data: broadcasts.append((ev, data))
        )
        vr_hud = HUDBridge.__new__(HUDBridge)
        vr_hud._vr_hud_captions = []
        bridge._hud_bridge = vr_hud
        bridge._window = None
        bridge._overlay_window = None

        bridge._on_engine_event(
            "chat_event",
            {
                "type": "assistant",
                "speaker_label": "FC - Charon",
                "speaker_name": "FC - Charon",
                "agent_name": "FC - Charon",
                "ambient_radio": True,
                "content": "Pad four cleared for landing.",
            },
        )
        bridge._is_shutting_down = True
        bridge._js_event_queue.put(None)

        self.assertEqual(len(bridge._companion_recent_transcript), 1)
        entry = bridge._companion_recent_transcript[0]
        self.assertEqual(entry["speaker_label"], "FC - Charon")
        self.assertTrue(entry["ambient_radio"])
        self.assertEqual(broadcasts[0][0], "chat_event")
        self.assertEqual(broadcasts[0][1]["speaker_label"], "FC - Charon")
        self.assertEqual(vr_hud._vr_hud_captions[-1], "[FC - Charon] Pad four cleared for landing.")

        # Direct append_vr_caption avoids double bracket or colon after ]
        vr_hud.append_vr_caption("[Seraphina]", "[Seraphina] Frameshift drive charging.")
        self.assertEqual(vr_hud._vr_hud_captions[-1], "[Seraphina] Frameshift drive charging.")

    def test_frontend_files_render_bracketed_speaker_labels(self):
        from tests._helpers import REPO_ROOT
        repo_root = str(REPO_ROOT)
        with open(os.path.join(repo_root, "ui", "static", "overlay.html"), "r", encoding="utf-8") as fh:
            overlay_src = fh.read()
        with open(os.path.join(repo_root, "ui", "static", "companion.js"), "r", encoding="utf-8") as fh:
            companion_src = fh.read()
        with open(os.path.join(repo_root, "ui", "static", "app.js"), "r", encoding="utf-8") as fh:
            app_src = fh.read()

        self.assertIn("function resolveSpeakerLabel(data)", overlay_src)
        self.assertIn("function formatBracketedSpeech(text, speakerLabel)", overlay_src)
        self.assertIn('speakerTag.innerText = `[${cleanSpeaker}]`', overlay_src)
        self.assertIn('data-custom-speaker', overlay_src)

        self.assertIn("function resolveSpeakerName(item)", companion_src)
        self.assertIn("function formatSpeakerBadge(item)", companion_src)
        self.assertIn("function formatTranscriptBody(item)", companion_src)
        self.assertIn("return `[${resolveSpeakerName(item)}]`;", companion_src)
        self.assertNotIn("`${name} • ${pos}`", companion_src)

        self.assertIn("item.speaker_label", app_src)

    def test_non_conversation_events_filtered_and_compaction_silent(self):
        from tests._helpers import REPO_ROOT

        bridge = GuiBridge.__new__(GuiBridge)
        bridge._is_shutting_down = False
        bridge._js_lock = threading.RLock()
        bridge._js_dispatcher_thread = None
        bridge._js_event_queue = queue.Queue()
        bridge._companion_recent_transcript = collections.deque(maxlen=20)
        broadcasts = []
        bridge._companion_server = SimpleNamespace(
            broadcast=lambda ev, data: broadcasts.append((ev, data))
        )
        vr_hud = HUDBridge.__new__(HUDBridge)
        vr_hud._vr_hud_captions = []
        bridge._hud_bridge = vr_hud
        bridge._window = None
        bridge._overlay_window = None

        bridge._on_engine_event(
            "chat_event",
            {"type": "system", "content": "Context compacted silently."},
        )
        bridge._on_engine_event(
            "chat_event",
            {"type": "tool", "name": "Game Macro", "content": "Executed macro."},
        )
        bridge._on_engine_event(
            "chat_event",
            {"type": "error", "content": "Diagnostic error"},
        )
        bridge._is_shutting_down = True
        bridge._js_event_queue.put(None)

        self.assertEqual(len(bridge._companion_recent_transcript), 0)
        self.assertEqual(broadcasts, [])
        self.assertEqual(vr_hud._vr_hud_captions, [])

        repo_root = str(REPO_ROOT)
        with open(os.path.join(repo_root, "core", "engine.py"), "r", encoding="utf-8") as fh:
            engine_src = fh.read()
        self.assertNotIn("Context compacted into 4-6 operational state bullets.", engine_src)
        self.assertNotIn("Context compacted seamlessly. Active session re-anchored", engine_src)

        turn_complete_idx = engine_src.find('self.notify("agent_turn_complete"')
        clear_buf_guard_idx = engine_src.find(
            "if self._kill_playback_flag or not self._get_tts_playback_lock().locked():"
        )
        needs_rot_idx = engine_src.find(
            "if self.session_lifecycle.needs_rotation(duration_override=900.0, turns_override=24"
        )
        self.assertGreater(turn_complete_idx, 0)
        self.assertGreater(clear_buf_guard_idx, turn_complete_idx)
        self.assertGreater(needs_rot_idx, clear_buf_guard_idx)

        with open(os.path.join(repo_root, "ui", "static", "app.js"), "r", encoding="utf-8") as fh:
            app_src = fh.read()
        with open(os.path.join(repo_root, "ui", "static", "companion.js"), "r", encoding="utf-8") as fh:
            companion_src = fh.read()

        self.assertIn(
            'if (itemType !== "user" && itemType !== "assistant" && itemType !== "error")',
            app_src,
        )
        self.assertIn("items.filter((x) => x && (x.type === 'user' || x.type === 'assistant'))", companion_src)
        self.assertIn("if (!data || (data.type !== 'user' && data.type !== 'assistant')) return;", companion_src)


if __name__ == "__main__":
    unittest.main()
