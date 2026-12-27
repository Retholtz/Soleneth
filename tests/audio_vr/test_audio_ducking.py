import os
import asyncio
import unittest
from unittest.mock import MagicMock, patch, AsyncMock
from core.audio_ducking_service import AudioDuckingService

class TestAudioDuckingService(unittest.TestCase):
    def setUp(self):
        self.service = AudioDuckingService(
            enabled=True,
            duck_percentage=60,
            restore_delay_ms=0,
            recovery_file=None
        )

    def test_settings_update(self):
        self.service.update_settings(enabled=False, duck_percentage=80)
        self.assertFalse(self.service.enabled)
        self.assertEqual(self.service.duck_percentage, 80)

        # Clamping
        self.service.update_settings(duck_percentage=150)
        self.assertEqual(self.service.duck_percentage, 100)

        self.service.update_settings(duck_percentage=-20)
        self.assertEqual(self.service.duck_percentage, 0)

    @patch("core.audio_ducking_service.PYCAW_AVAILABLE", True)
    @patch("core.audio_ducking_service.comtypes")
    @patch("core.audio_ducking_service.AudioUtilities")
    def test_duck_and_restore_cycle(self, mock_audio_utils, mock_comtypes):
        # Mock Game Session (PID 9999)
        mock_game_vol = MagicMock()
        mock_game_vol.GetMasterVolume.return_value = 1.0
        
        mock_game_session = MagicMock()
        mock_game_session.Process = MagicMock()
        mock_game_session.Process.pid = 9999
        mock_game_session._ctl.QueryInterface.return_value = mock_game_vol

        # Mock Soleneth Session (Own PID)
        mock_soleneth_vol = MagicMock()
        mock_soleneth_session = MagicMock()
        mock_soleneth_session.Process = MagicMock()
        mock_soleneth_session.Process.pid = self.service.own_pid
        mock_soleneth_session._ctl.QueryInterface.return_value = mock_soleneth_vol

        mock_audio_utils.GetAllSessions.return_value = [mock_game_session, mock_soleneth_session]

        # 1. Duck
        asyncio.run(self.service.duck())
        self.assertTrue(self.service._is_ducked)
        # 60% reduction -> volume should become 0.4
        mock_game_vol.SetMasterVolume.assert_called_with(0.4, None)
        # Soleneth must NOT be altered
        mock_soleneth_vol.SetMasterVolume.assert_not_called()

        # 2. Unduck
        asyncio.run(self.service.unduck())
        self.assertFalse(self.service._is_ducked)
        # Game should be restored to 1.0
        mock_game_vol.SetMasterVolume.assert_called_with(1.0, None)

    @patch("core.audio_ducking_service.PYCAW_AVAILABLE", True)
    @patch("core.audio_ducking_service.comtypes")
    @patch("core.audio_ducking_service.AudioUtilities")
    def test_volume_degradation_prevention(self, mock_audio_utils, mock_comtypes):
        """Verify that degraded volumes (e.g. 3% left by a prior crash) are baselined to 100% and repeated ducks don't cascade."""
        mock_vol = MagicMock()
        mock_vol.GetMasterVolume.return_value = 0.03  # App left at 3% from prior crash

        mock_session = MagicMock()
        mock_session.Process = MagicMock()
        mock_session.Process.pid = 8888
        mock_session._ctl.QueryInterface.return_value = mock_vol

        mock_audio_utils.GetAllSessions.return_value = [mock_session]

        # Duck should baseline degraded volume to 1.0 and set target to 0.4
        asyncio.run(self.service.duck())
        self.assertEqual(self.service._original_volumes[8888], 1.0)
        self.assertEqual(self.service._saved_volumes[8888], 1.0)
        mock_vol.SetMasterVolume.assert_called_with(0.4, None)

        # Repeated duck while already ducked should NOT overwrite _original_volumes
        mock_vol.GetMasterVolume.return_value = 0.4
        self.service.duck_all()
        self.assertEqual(self.service._original_volumes[8888], 1.0)

        # Restore restores cleanly to 1.0
        asyncio.run(self.service.unduck())
        mock_vol.SetMasterVolume.assert_called_with(1.0, None)

    @patch("core.audio_ducking_service.PYCAW_AVAILABLE", True)
    @patch("core.audio_ducking_service.comtypes")
    @patch("core.audio_ducking_service.AudioUtilities")
    def test_restore_all_idempotency_multiple_calls(self, mock_audio_utils, mock_comtypes):
        """Verify that restore_all() executes cleanly and idempotently even when called multiple times."""
        mock_vol = MagicMock()
        mock_vol.GetMasterVolume.return_value = 1.0
        mock_session = MagicMock()
        mock_session.Process = MagicMock()
        mock_session.Process.pid = 7777
        mock_session._ctl.QueryInterface.return_value = mock_vol
        mock_audio_utils.GetAllSessions.return_value = [mock_session]

        self.service.duck_all()
        self.assertTrue(self.service._is_ducked)
        self.assertIn(7777, self.service._original_volumes)

        # Call restore_all multiple times
        self.service.restore_all()
        self.assertFalse(self.service._is_ducked)
        self.assertEqual(len(self.service._original_volumes), 0)
        mock_vol.SetMasterVolume.assert_called_with(1.0, None)

        mock_vol.reset_mock()
        # Second and third calls must be no-ops and safe
        self.service.restore_all()
        self.service.restore_all()
        mock_vol.SetMasterVolume.assert_not_called()

    @patch("core.audio_ducking_service.PYCAW_AVAILABLE", True)
    @patch("core.audio_ducking_service.comtypes")
    @patch("core.audio_ducking_service.AudioUtilities")
    def test_sync_duck_scope_handles_exception_and_keyboard_interrupt(self, mock_audio_utils, mock_comtypes):
        """Verify sync_duck_scope restores volumes upon simulated KeyboardInterrupt or unhandled exception."""
        mock_vol = MagicMock()
        mock_vol.GetMasterVolume.return_value = 0.85
        mock_session = MagicMock()
        mock_session.Process = MagicMock()
        mock_session.Process.pid = 6666
        mock_session._ctl.QueryInterface.return_value = mock_vol
        mock_audio_utils.GetAllSessions.return_value = [mock_session]

        # 1. Test simulated KeyboardInterrupt inside sync_duck_scope
        with self.assertRaises(KeyboardInterrupt):
            with self.service.sync_duck_scope():
                self.assertTrue(self.service._is_ducked)
                self.assertEqual(self.service._original_volumes[6666], 0.85)
                raise KeyboardInterrupt("Simulated Ctrl+C")

        # Must be restored back to baseline volume
        self.assertFalse(self.service._is_ducked)
        self.assertEqual(len(self.service._original_volumes), 0)
        mock_vol.SetMasterVolume.assert_called_with(0.85, None)

        # 2. Test RuntimeError inside sync_duck_scope
        mock_vol.reset_mock()
        with self.assertRaises(RuntimeError):
            with self.service.sync_duck_scope():
                self.assertTrue(self.service._is_ducked)
                raise RuntimeError("Simulated crash")

        self.assertFalse(self.service._is_ducked)
        mock_vol.SetMasterVolume.assert_called_with(0.85, None)

    @patch("core.audio_ducking_service.PYCAW_AVAILABLE", True)
    @patch("core.audio_ducking_service.comtypes")
    @patch("core.audio_ducking_service.AudioUtilities")
    def test_async_duck_scope_handles_cancellation_and_exception(self, mock_audio_utils, mock_comtypes):
        """Verify async duck_scope restores volumes upon exception or task cancellation."""
        mock_vol = MagicMock()
        mock_vol.GetMasterVolume.return_value = 0.90
        mock_session = MagicMock()
        mock_session.Process = MagicMock()
        mock_session.Process.pid = 5555
        mock_session._ctl.QueryInterface.return_value = mock_vol
        mock_audio_utils.GetAllSessions.return_value = [mock_session]

        async def run_failing_scope():
            async with self.service.duck_scope():
                self.assertTrue(self.service._is_ducked)
                raise ValueError("Simulated async task failure")

        with self.assertRaises(ValueError):
            asyncio.run(run_failing_scope())

        self.assertFalse(self.service._is_ducked)
        mock_vol.SetMasterVolume.assert_called_with(0.90, None)

    @patch("core.audio_ducking_service.PYCAW_AVAILABLE", True)
    @patch("core.audio_ducking_service.comtypes")
    @patch("core.audio_ducking_service.AudioUtilities")
    def test_duck_rollback_on_unexpected_error(self, mock_audio_utils, mock_comtypes):
        """Verify that if an error occurs mid-duck, rollback restores any modified sessions."""
        mock_audio_utils.GetAllSessions.side_effect = RuntimeError("WASAPI driver fault")

        self.service.duck_all()
        self.assertFalse(self.service._is_ducked)
        self.assertEqual(len(self.service._original_volumes), 0)

    @patch("core.audio_ducking_service.PYCAW_AVAILABLE", True)
    @patch("core.audio_ducking_service.comtypes")
    @patch("core.audio_ducking_service.AudioUtilities")
    def test_disabled_service_does_not_duck(self, mock_audio_utils, mock_comtypes):
        self.service.enabled = False
        asyncio.run(self.service.duck())
        self.assertFalse(self.service._is_ducked)
        mock_audio_utils.GetAllSessions.assert_not_called()

    @patch("core.audio_ducking_service.PYCAW_AVAILABLE", False)
    def test_unsupported_environment(self):
        self.assertFalse(self.service.is_supported())
        asyncio.run(self.service.duck())
        self.assertFalse(self.service._is_ducked)

    def test_gui_bridge_ducking_endpoints(self):
        from core.gui_bridge import GUIBridge
        mock_engine = MagicMock()
        mock_engine.settings = {
            "audio_ducking": {
                "enabled": True,
                "duck_percentage": 60
            }
        }
        mock_ducking_service = MagicMock()
        mock_engine.audio_ducking_service = mock_ducking_service

        bridge = GUIBridge(engine=mock_engine)
        settings = bridge.get_audio_ducking_settings()
        self.assertTrue(settings["enabled"])
        self.assertEqual(settings["duck_percentage"], 60)

        update_res = bridge.update_audio_ducking_settings(enabled=False, duck_percentage=45)
        self.assertEqual(update_res["status"], "success")
        self.assertFalse(update_res["settings"]["enabled"])
        self.assertEqual(update_res["settings"]["duck_percentage"], 45)
        mock_ducking_service.update_settings.assert_called_with(enabled=False, duck_percentage=45)
        mock_engine.save_settings.assert_called()

    def test_engine_state_transitions(self):
        from core.engine import SolenethEngine
        engine = MagicMock(spec=SolenethEngine)
        engine.audio_ducking_service = MagicMock()
        engine.audio_ducking_service.duck = AsyncMock()
        engine.audio_ducking_service.unduck = AsyncMock()

        # Bind actual method
        engine._on_engine_state_changed = SolenethEngine._on_engine_state_changed.__get__(engine, SolenethEngine)

        # Active speech/thinking states trigger duck
        for state in ("speaking", "thinking", "hearing", "transcribing", "executing"):
            asyncio.run(engine._on_engine_state_changed(state))
            engine.audio_ducking_service.duck.assert_called()

        # Idle and listening states trigger unduck
        for state in ("idle", "ready", "standby", "listening", "disconnected"):
            asyncio.run(engine._on_engine_state_changed(state))
            engine.audio_ducking_service.unduck.assert_called()

    def test_troubleshooter_and_sound_guardrails(self):
        from security.whitelist import WhitelistValidator
        res1 = WhitelistValidator.validate_and_launch("control.exe", ["*"], target="/name Microsoft.Troubleshooting")
        self.assertEqual(res1.get("status"), "blocked")

        res2 = WhitelistValidator.validate_and_launch("mmsys.cpl", ["*"])
        self.assertEqual(res2.get("status"), "blocked")

        res3 = WhitelistValidator.validate_and_launch("msdt.exe", ["*"], target="-id AudioPlaybackDiagnostic")
        self.assertEqual(res3.get("status"), "blocked")

        # Whitelist addition should also be rejected
        add_res = WhitelistValidator.add_to_whitelist("mmsys.cpl", [])
        self.assertEqual(add_res.get("status"), "blocked")

    @patch("core.audio_ducking_service.PYCAW_AVAILABLE", True)
    @patch("core.audio_ducking_service.comtypes")
    @patch("core.audio_ducking_service.AudioUtilities")
    def test_async_unduck_during_inflight_duck_restores_immediately(self, mock_audio_utils, mock_comtypes):
        """Regression test: if unduck() arrives while duck_all() is still running in COM thread, volume must NOT stay stuck ducked."""
        import tempfile
        import time as _time

        mock_vol = MagicMock()
        state = {"vol": 1.0}
        mock_vol.GetMasterVolume.side_effect = lambda: state["vol"]

        def _set_vol(v, _ctx):
            state["vol"] = v

        mock_vol.SetMasterVolume.side_effect = _set_vol
        mock_session = MagicMock()
        mock_session.Process = MagicMock()
        mock_session.Process.pid = 4242
        mock_session.Process.name.return_value = "EliteDangerous64.exe"
        mock_session._ctl.QueryInterface.return_value = mock_vol

        def _slow_get_sessions():
            _time.sleep(0.08)
            return [mock_session]

        mock_audio_utils.GetAllSessions.side_effect = _slow_get_sessions

        with tempfile.TemporaryDirectory() as tmp:
            svc = AudioDuckingService(
                enabled=True,
                duck_percentage=60,
                restore_delay_ms=0,
                recovery_file=os.path.join(tmp, "ducking_recovery.json"),
            )

            async def _race():
                t_duck = asyncio.create_task(svc.duck())
                await asyncio.sleep(0.02)  # Arrive mid-COM-call before _is_ducked becomes True
                t_unduck = asyncio.create_task(svc.unduck())
                await asyncio.gather(t_duck, t_unduck)

            asyncio.run(_race())
            self.assertFalse(svc._is_ducked)
            self.assertAlmostEqual(state["vol"], 1.0, places=2)

    @patch("core.audio_ducking_service.PYCAW_AVAILABLE", True)
    @patch("core.audio_ducking_service.comtypes")
    @patch("core.audio_ducking_service.AudioUtilities")
    def test_crash_recovery_journal_prevents_double_ducking(self, mock_audio_utils, mock_comtypes):
        """Regression test: ungraceful exit while ducked at 40% must recover to 100% on restart instead of double-ducking to 16%."""
        import tempfile

        mock_vol = MagicMock()
        state = {"vol": 1.0}
        mock_vol.GetMasterVolume.side_effect = lambda: state["vol"]

        def _set_vol(v, _ctx):
            state["vol"] = v

        mock_vol.SetMasterVolume.side_effect = _set_vol
        mock_session = MagicMock()
        mock_session.Process = MagicMock()
        mock_session.Process.pid = 5151
        mock_session.Process.name.return_value = "EliteDangerous64.exe"
        mock_session._ctl.QueryInterface.return_value = mock_vol
        mock_audio_utils.GetAllSessions.return_value = [mock_session]

        with tempfile.TemporaryDirectory() as tmp:
            rec_path = os.path.join(tmp, "ducking_recovery.json")

            # Process 1 ducks from 1.0 -> 0.4 and crashes/exits via os._exit(0) without restore_all()
            svc1 = AudioDuckingService(enabled=True, duck_percentage=60, restore_delay_ms=0, recovery_file=rec_path)
            svc1.duck_all()
            self.assertAlmostEqual(state["vol"], 0.4, places=2)
            self.assertTrue(os.path.exists(rec_path))

            # Process 2 starts up -> detects orphan journal and restores 0.4 -> 1.0 immediately!
            svc2 = AudioDuckingService(enabled=True, duck_percentage=60, restore_delay_ms=0, recovery_file=rec_path)
            self.assertAlmostEqual(state["vol"], 1.0, places=2)
            self.assertFalse(os.path.exists(rec_path))

            # Subsequent duck goes 1.0 -> 0.4 (NOT 0.16!) and restores cleanly to 1.0
            svc2.duck_all()
            self.assertAlmostEqual(state["vol"], 0.4, places=2)
            svc2.restore_all()
            self.assertAlmostEqual(state["vol"], 1.0, places=2)

    @patch("core.audio_ducking_service.PYCAW_AVAILABLE", True)
    @patch("core.audio_ducking_service.comtypes")
    @patch("core.audio_ducking_service.AudioUtilities")
    def test_transient_restore_error_preserves_baselines_for_retry(self, mock_audio_utils, mock_comtypes):
        """Verify restore_all() keeps saved baselines when GetAllSessions raises transiently so retry succeeds."""
        import tempfile

        mock_vol = MagicMock()
        state = {"vol": 0.8}
        mock_vol.GetMasterVolume.side_effect = lambda: state["vol"]
        mock_vol.SetMasterVolume.side_effect = lambda v, _ctx: state.__setitem__("vol", v)
        mock_session = MagicMock()
        mock_session.Process = MagicMock()
        mock_session.Process.pid = 6161
        mock_session.Process.name.return_value = "Game.exe"
        mock_session._ctl.QueryInterface.return_value = mock_vol
        mock_audio_utils.GetAllSessions.return_value = [mock_session]

        with tempfile.TemporaryDirectory() as tmp:
            svc = AudioDuckingService(
                enabled=True,
                duck_percentage=50,
                restore_delay_ms=0,
                recovery_file=os.path.join(tmp, "ducking_recovery.json"),
            )
            svc.duck_all()
            self.assertAlmostEqual(state["vol"], 0.4, places=2)

            # Transient COM failure on first restore attempt must NOT discard baselines
            mock_audio_utils.GetAllSessions.side_effect = RuntimeError("Temporary COM hiccup")
            svc.restore_all()
            self.assertTrue(svc._is_ducked)
            self.assertIn(6161, svc._original_volumes)

            # Retry succeeds and restores 0.8
            mock_audio_utils.GetAllSessions.side_effect = None
            mock_audio_utils.GetAllSessions.return_value = [mock_session]
            svc.restore_all()
            self.assertFalse(svc._is_ducked)
            self.assertAlmostEqual(state["vol"], 0.8, places=2)

    @staticmethod
    def _make_stateful_session(pid: int, proc_name: str, initial_vol: float, identifier: str = "", inst_id: str = ""):
        state = {"vol": float(initial_vol)}
        vol_ctl = MagicMock()
        vol_ctl.GetMasterVolume.side_effect = lambda: state["vol"]
        vol_ctl.SetMasterVolume.side_effect = lambda v, _ctx: state.__setitem__("vol", float(v))
        vol_ctl.GetMute.return_value = 0

        sess = MagicMock()
        sess.Process = MagicMock()
        sess.Process.pid = pid
        sess.Process.name.return_value = proc_name
        sess.Identifier = identifier or f"sess-{proc_name}-{pid}"
        sess.InstanceIdentifier = inst_id or f"inst-{proc_name}-{pid}"
        sess._ctl = MagicMock()
        sess._ctl.QueryInterface.return_value = vol_ctl
        return sess, state

    @patch("core.audio_ducking_service.PYCAW_AVAILABLE", True)
    @patch("core.audio_ducking_service.comtypes")
    @patch("core.audio_ducking_service.AudioUtilities")
    def test_mixed_dynamic_baselines_game_100_youtube_25(self, mock_audio_utils, mock_comtypes):
        """Game at 100% and YouTube/Chrome at 25% must duck proportionally and restore to 100% and 25%."""
        import tempfile
        game_sess, game_state = self._make_stateful_session(1111, "EliteDangerous64.exe", 1.00)
        yt_sess, yt_state = self._make_stateful_session(2222, "chrome.exe", 0.25)
        mock_audio_utils.GetAllSessions.return_value = [game_sess, yt_sess]

        with tempfile.TemporaryDirectory() as tmp:
            svc = AudioDuckingService(
                enabled=True,
                duck_percentage=60,
                restore_delay_ms=0,
                recovery_file=os.path.join(tmp, "ducking_recovery.json"),
            )
            svc.duck_all()
            self.assertAlmostEqual(game_state["vol"], 0.40, places=2)
            self.assertAlmostEqual(yt_state["vol"], 0.10, places=2)

            svc.restore_all()
            self.assertAlmostEqual(game_state["vol"], 1.00, places=2)
            self.assertAlmostEqual(yt_state["vol"], 0.25, places=2)

    @patch("core.audio_ducking_service.PYCAW_AVAILABLE", True)
    @patch("core.audio_ducking_service.comtypes")
    @patch("core.audio_ducking_service.AudioUtilities")
    def test_pinned_app_defaults_override_and_preserve_low_volumes(self, mock_audio_utils, mock_comtypes):
        """Option #2: Pinned per-app defaults override live levels and preserve low pinned volumes like 5%."""
        import tempfile
        game_sess, game_state = self._make_stateful_session(3101, "EliteDangerous64.exe", 0.40)
        yt_sess, yt_state = self._make_stateful_session(3102, "chrome.exe", 0.50)
        mock_audio_utils.GetAllSessions.return_value = [game_sess, yt_sess]

        with tempfile.TemporaryDirectory() as tmp:
            svc = AudioDuckingService(
                enabled=True,
                duck_percentage=60,
                restore_delay_ms=0,
                recovery_file=os.path.join(tmp, "ducking_recovery.json"),
                app_defaults={"elitedangerous64.exe": 100, "chrome.exe": 5},
            )
            svc.duck_all()
            self.assertAlmostEqual(game_state["vol"], 0.40, places=2)
            self.assertAlmostEqual(yt_state["vol"], 0.02, places=2)

            svc.restore_all()
            self.assertAlmostEqual(game_state["vol"], 1.00, places=2)
            self.assertAlmostEqual(yt_state["vol"], 0.05, places=2)

            # Manual drift + restore_to_defaults() reapplies pinned defaults
            game_state["vol"] = 0.70
            updated = svc.restore_to_defaults()
            self.assertGreaterEqual(updated, 1)
            self.assertAlmostEqual(game_state["vol"], 1.00, places=2)

    @patch("core.audio_ducking_service.PYCAW_AVAILABLE", True)
    @patch("core.audio_ducking_service.comtypes")
    @patch("core.audio_ducking_service.AudioUtilities")
    def test_closed_game_while_ducked_preserves_pending_debt_and_restores_on_relaunch(self, mock_audio_utils, mock_comtypes):
        """If a game closes while ducked, surviving apps restore, debt stays on disk, and relaunch restores 100%."""
        import tempfile
        game_sess, game_state = self._make_stateful_session(
            4101, "EliteDangerous64.exe", 1.00, identifier="device-guid|ed64"
        )
        yt_sess, yt_state = self._make_stateful_session(
            4102, "chrome.exe", 0.25, identifier="device-guid|chrome"
        )
        mock_audio_utils.GetAllSessions.return_value = [game_sess, yt_sess]

        with tempfile.TemporaryDirectory() as tmp:
            rec_path = os.path.join(tmp, "ducking_recovery.json")
            svc = AudioDuckingService(
                enabled=True,
                duck_percentage=60,
                restore_delay_ms=0,
                recovery_file=rec_path,
            )
            try:
                svc.duck_all()
                self.assertAlmostEqual(game_state["vol"], 0.40, places=2)
                self.assertAlmostEqual(yt_state["vol"], 0.10, places=2)

                # Game closes before restore_all runs -> only chrome.exe is active
                mock_audio_utils.GetAllSessions.return_value = [yt_sess]
                svc.restore_all()
                self.assertFalse(svc._is_ducked)
                self.assertAlmostEqual(yt_state["vol"], 0.25, places=2)
                # Game debt MUST still exist on disk and in _pending_restores
                self.assertTrue(os.path.exists(rec_path))
                self.assertEqual(len(svc._pending_restores), 1)

                # Game relaunches with a new PID while Windows still has its mixer at 0.40
                game_relaunch, game_relaunch_state = self._make_stateful_session(
                    9901, "EliteDangerous64.exe", 0.40, identifier="device-guid|ed64"
                )
                mock_audio_utils.GetAllSessions.return_value = [game_relaunch, yt_sess]

                # Even if duck_all fires before watcher ticks, it must NOT double-duck 0.40 -> 0.16!
                svc.duck_all()
                self.assertAlmostEqual(game_relaunch_state["vol"], 0.40, places=2)
                svc.restore_all()
                self.assertAlmostEqual(game_relaunch_state["vol"], 1.00, places=2)
                self.assertAlmostEqual(yt_state["vol"], 0.25, places=2)
                self.assertFalse(os.path.exists(rec_path))
            finally:
                svc.shutdown()

    @patch("core.audio_ducking_service.PYCAW_AVAILABLE", True)
    @patch("core.audio_ducking_service.comtypes")
    @patch("core.audio_ducking_service.AudioUtilities")
    def test_multi_device_render_enumeration_restores_across_devices(self, mock_audio_utils, mock_comtypes):
        """Ducking and restoration must span all active render endpoints (e.g. Headphones + Speakers)."""
        import tempfile

        hp_sess, hp_state = self._make_stateful_session(5101, "EliteDangerous64.exe", 1.00)
        spk_sess, spk_state = self._make_stateful_session(5102, "spotify.exe", 0.50)

        ctl_to_sess = {}

        def _make_device(dev_id, friendly_name, sess_obj):
            raw_ctl = MagicMock(name=f"raw_ctl_{dev_id}")
            ctl2 = MagicMock(name=f"ctl2_{dev_id}")
            raw_ctl.QueryInterface.return_value = ctl2
            ctl_to_sess[ctl2] = sess_obj

            dev = MagicMock()
            dev.id = dev_id
            dev.FriendlyName = friendly_name
            enum = MagicMock()
            enum.GetCount.return_value = 1
            enum.GetSession.return_value = raw_ctl
            mgr = MagicMock()
            mgr.GetSessionEnumerator.return_value = enum
            dev.AudioSessionManager = mgr
            return dev

        dev_hp = _make_device("dev-headphones", "Headphones", hp_sess)
        dev_spk = _make_device("dev-speakers", "Speakers", spk_sess)
        mock_audio_utils.GetAllDevices.return_value = [dev_hp, dev_spk]

        def _fake_audio_session(ctl2):
            return ctl_to_sess[ctl2]

        mock_edf = MagicMock()
        mock_edf.eRender.value = 0
        mock_ds = MagicMock()
        mock_ds.ACTIVE.value = 1

        with tempfile.TemporaryDirectory() as tmp, \
             patch("core.audio_ducking_service.EDataFlow", mock_edf), \
             patch("core.audio_ducking_service.DEVICE_STATE", mock_ds), \
             patch("core.audio_ducking_service.IAudioSessionControl2", object()), \
             patch("core.audio_ducking_service.AudioSession", side_effect=_fake_audio_session):
            svc = AudioDuckingService(
                enabled=True,
                duck_percentage=60,
                restore_delay_ms=0,
                recovery_file=os.path.join(tmp, "ducking_recovery.json"),
            )
            svc.duck_all()
            self.assertAlmostEqual(hp_state["vol"], 0.40, places=2)
            self.assertAlmostEqual(spk_state["vol"], 0.20, places=2)

            svc.restore_all()
            self.assertAlmostEqual(hp_state["vol"], 1.00, places=2)
            self.assertAlmostEqual(spk_state["vol"], 0.50, places=2)

    @patch("core.audio_ducking_service.PYCAW_AVAILABLE", True)
    @patch("core.audio_ducking_service.comtypes")
    @patch("core.audio_ducking_service.AudioUtilities")
    def test_shutdown_latch_restores_and_blocks_late_duck(self, mock_audio_utils, mock_comtypes):
        """Once shutdown() is latched, volumes restore and subsequent duck()/duck_all() calls are no-ops."""
        sess, state = self._make_stateful_session(6101, "EliteDangerous64.exe", 1.00)
        mock_audio_utils.GetAllSessions.return_value = [sess]

        svc = AudioDuckingService(enabled=True, duck_percentage=60, restore_delay_ms=0, recovery_file=None)
        svc.duck_all()
        self.assertAlmostEqual(state["vol"], 0.40, places=2)

        svc.shutdown()
        self.assertTrue(svc._shutting_down)
        self.assertFalse(svc._is_ducked)
        self.assertAlmostEqual(state["vol"], 1.00, places=2)

        # Late async or sync duck must be ignored
        asyncio.run(svc.duck())
        svc.duck_all()
        self.assertFalse(svc._is_ducked)
        self.assertAlmostEqual(state["vol"], 1.00, places=2)

    @patch("core.audio_ducking_service.PYCAW_AVAILABLE", True)
    @patch("core.audio_ducking_service.comtypes")
    @patch("core.audio_ducking_service.AudioUtilities")
    def test_disabling_ducking_while_ducked_restores_immediately(self, mock_audio_utils, mock_comtypes):
        """Disabling ducking via update_settings(enabled=False) while ducked restores audio immediately."""
        sess, state = self._make_stateful_session(6201, "chrome.exe", 0.25)
        mock_audio_utils.GetAllSessions.return_value = [sess]

        svc = AudioDuckingService(enabled=True, duck_percentage=60, restore_delay_ms=0, recovery_file=None)
        svc.duck_all()
        self.assertAlmostEqual(state["vol"], 0.10, places=2)

        svc.update_settings(enabled=False)
        self.assertFalse(svc._is_ducked)
        self.assertAlmostEqual(state["vol"], 0.25, places=2)

    def test_engine_state_error_reconnecting_connecting_unduck(self):
        """Engine error/reconnecting/connecting states must call unduck() and never duck()."""
        from core.engine import SolenethEngine
        engine = MagicMock(spec=SolenethEngine)
        engine.settings = {"audio_ducking": {"duck_on_listening": False}}
        engine.is_speaking = False
        engine.audio_ducking_service = MagicMock()
        engine.audio_ducking_service.duck = AsyncMock()
        engine.audio_ducking_service.unduck = AsyncMock()
        engine._on_engine_state_changed = SolenethEngine._on_engine_state_changed.__get__(engine, SolenethEngine)

        for state in ("error", "reconnecting", "connecting"):
            engine.audio_ducking_service.duck.reset_mock()
            engine.audio_ducking_service.unduck.reset_mock()
            asyncio.run(engine._on_engine_state_changed(state))
            engine.audio_ducking_service.duck.assert_not_called()
            engine.audio_ducking_service.unduck.assert_called_once()

    def test_gui_bridge_pinned_app_defaults_and_session_endpoints(self):
        """GuiBridge endpoints support listing active apps, pinning/removing defaults, and restoring defaults."""
        from core.gui_bridge import GUIBridge
        mock_engine = MagicMock()
        mock_engine.settings = {
            "audio_ducking": {
                "enabled": True,
                "duck_percentage": 60,
                "duck_on_listening": False,
                "app_defaults": {"elitedangerous64.exe": 100},
            }
        }
        mock_duck_svc = MagicMock()
        mock_duck_svc.list_active_audio_apps.return_value = [
            {"proc_name": "chrome.exe", "current_volume_pct": 25, "pinned_default_pct": None, "device_name": "Speakers"}
        ]
        mock_duck_svc.restore_to_defaults.return_value = 2
        mock_engine.audio_ducking_service = mock_duck_svc

        bridge = GUIBridge(engine=mock_engine)
        cfg = bridge.get_audio_ducking_settings()
        self.assertEqual(cfg["app_defaults"], {"elitedangerous64.exe": 100})

        pin_res = bridge.set_audio_ducking_app_default("Chrome.exe", 25)
        self.assertEqual(pin_res["status"], "success")
        self.assertEqual(pin_res["app_defaults"], {"elitedangerous64.exe": 100, "chrome.exe": 25})

        rem_res = bridge.remove_audio_ducking_app_default("elitedangerous64.exe")
        self.assertEqual(rem_res["status"], "success")
        self.assertEqual(rem_res["app_defaults"], {"chrome.exe": 25})

        apps_res = bridge.get_active_audio_sessions()
        self.assertEqual(apps_res["status"], "success")
        self.assertEqual(len(apps_res["apps"]), 1)

        rest_res = bridge.restore_audio_ducking_defaults()
        self.assertEqual(rest_res["status"], "success")
        self.assertEqual(rest_res["updated"], 2)


class TestAudioDuckingCOMThreading(unittest.TestCase):
    def setUp(self):
        from core.audio_ducking import AudioDucker
        self.ducker = AudioDucker(recovery_file=None)

    def tearDown(self):
        if hasattr(self.ducker, "shutdown"):
            self.ducker.shutdown()
        elif hasattr(self.ducker, "restore_all"):
            self.ducker.restore_all()

    def test_duck_and_restore_in_raw_os_thread(self):
        """Verifies ducking runs cleanly in a newly spawned OS thread without pre-existing COM state."""
        import threading
        error = None

        def worker():
            nonlocal error
            try:
                self.ducker.duck_all()
                self.ducker.restore_all()
            except Exception as e:
                error = e

        thread = threading.Thread(target=worker, name="DuckingWorkerThread")
        thread.start()
        thread.join(timeout=5.0)
        self.assertFalse(thread.is_alive(), "Worker thread timed out.")
        self.assertIsNone(error, f"Ducking raised an error in worker thread: {error}")

    def test_duck_in_threadpool_executor(self):
        """Verifies ducking runs across pool workers (e.g. asyncio.to_thread background tasks)."""
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=2) as executor:
            executor.submit(self.ducker.duck_all).result(timeout=5.0)
            executor.submit(self.ducker.restore_all).result(timeout=5.0)
        self.assertTrue(True)

    def test_asyncio_to_thread_integration(self):
        """Verifies calling ducking via asyncio.to_thread in an event loop."""
        import asyncio

        async def run_async():
            await asyncio.to_thread(self.ducker.duck_all)
            await asyncio.sleep(0.05)
            await asyncio.to_thread(self.ducker.restore_all)

        asyncio.run(run_async())


class TestAudioDuckingMultiHolder(unittest.TestCase):
    def _make_mock_session(self, pid: int = 9999, initial_vol: float = 1.0, proc_name: str = "elitedangerous64.exe"):
        mock_vol = MagicMock()
        mock_vol.GetMasterVolume.return_value = initial_vol
        mock_sess = MagicMock()
        mock_sess.Process = MagicMock()
        mock_sess.Process.pid = pid
        mock_sess.Process.name.return_value = proc_name
        mock_sess.Identifier = f"sess-{pid}"
        mock_sess.InstanceIdentifier = f"inst-{pid}"
        mock_sess._ctl.QueryInterface.return_value = mock_vol
        return mock_sess, mock_vol

    @patch("core.audio_ducking_service.PYCAW_AVAILABLE", True)
    @patch("core.audio_ducking_service.comtypes")
    @patch("core.audio_ducking_service.AudioUtilities")
    def test_sync_holder_duck_and_restore_cycle(self, mock_audio_utils, mock_comtypes):
        svc = AudioDuckingService(enabled=True, duck_percentage=60, restore_delay_ms=0, recovery_file=None)
        sess, vol = self._make_mock_session()
        mock_audio_utils.GetAllSessions.return_value = [sess]

        self.assertTrue(svc.duck_for_holder("ambient"))
        self.assertTrue(svc._is_ducked)
        vol.SetMasterVolume.assert_called_with(0.4, None)

        svc.unduck_for_holder("ambient", wait_delay=False)
        self.assertFalse(svc._is_ducked)
        vol.SetMasterVolume.assert_called_with(1.0, None)

    @patch("core.audio_ducking_service.PYCAW_AVAILABLE", True)
    @patch("core.audio_ducking_service.comtypes")
    @patch("core.audio_ducking_service.AudioUtilities")
    def test_overlapping_primary_and_ambient_holders_do_not_prematurely_restore(self, mock_audio_utils, mock_comtypes):
        svc = AudioDuckingService(enabled=True, duck_percentage=60, restore_delay_ms=0, recovery_file=None)
        sess, vol = self._make_mock_session()
        mock_audio_utils.GetAllSessions.return_value = [sess]

        async def _scenario():
            # Primary ducks, then ambient also acquires lease
            await svc.duck("primary")
            self.assertTrue(svc._is_ducked)
            self.assertTrue(svc.duck_for_holder("ambient"))

            # Primary releases while ambient is still active -> MUST stay ducked
            vol.SetMasterVolume.reset_mock()
            await svc.unduck("primary")
            self.assertTrue(svc._is_ducked)
            vol.SetMasterVolume.assert_not_called()

            # Ambient releases -> now all holders are gone, MUST restore to 1.0
            svc.unduck_for_holder("ambient", wait_delay=False)
            self.assertFalse(svc._is_ducked)
            vol.SetMasterVolume.assert_called_with(1.0, None)

            # Reverse order: ambient ducks, primary joins, ambient releases -> MUST stay ducked
            vol.SetMasterVolume.reset_mock()
            self.assertTrue(svc.duck_for_holder("ambient"))
            await svc.duck("primary")
            vol.SetMasterVolume.reset_mock()
            svc.unduck_for_holder("ambient", wait_delay=False)
            self.assertTrue(svc._is_ducked)
            vol.SetMasterVolume.assert_not_called()

            # Primary releases -> restores to 1.0
            await svc.unduck("primary")
            self.assertFalse(svc._is_ducked)
            vol.SetMasterVolume.assert_called_with(1.0, None)

        asyncio.run(_scenario())

    @patch("core.audio_ducking_service.PYCAW_AVAILABLE", True)
    @patch("core.audio_ducking_service.comtypes")
    @patch("core.audio_ducking_service.AudioUtilities")
    def test_ambient_duck_cancels_pending_delayed_primary_unduck(self, mock_audio_utils, mock_comtypes):
        svc = AudioDuckingService(enabled=True, duck_percentage=60, restore_delay_ms=120, recovery_file=None)
        sess, vol = self._make_mock_session()
        mock_audio_utils.GetAllSessions.return_value = [sess]

        async def _scenario():
            await svc.duck("primary")
            vol.SetMasterVolume.reset_mock()
            unduck_task = asyncio.create_task(svc.unduck("primary"))
            await asyncio.sleep(0.03)
            # Ambient starts before restore_delay_ms completes -> cancels pending restore
            self.assertTrue(svc.duck_for_holder("ambient"))
            await unduck_task
            self.assertTrue(svc._is_ducked)
            vol.SetMasterVolume.assert_not_called()

            # Once ambient finishes, restores cleanly
            svc.unduck_for_holder("ambient", wait_delay=False)
            self.assertFalse(svc._is_ducked)
            vol.SetMasterVolume.assert_called_with(1.0, None)

        asyncio.run(_scenario())


if __name__ == "__main__":
    unittest.main()
