"""Windows controller regressions using temporary archives and a non-visible desktop."""

import ctypes
from ctypes import wintypes
import gc
from pathlib import Path
from queue import SimpleQueue
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "app")]
from recorder import Recorder
from runtime import Archive, current_status, read_json, send_action, write_json
from main import (CANNOT_RECORD, CHECK_STOPPED, Controller, FINISHING, IDLE_RESTART, NOT_RECORDED, RESTARTING,
                  SAVED_AFTER_RESTART, STOP_GRACE)
from soundcheck import SoundCheck, check_result
from windows import Hotkeys, Instance, kernel, user32


def private_desktop():
    user32.CreateDesktopW.argtypes = (wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.LPVOID,
                                      wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID)
    user32.CreateDesktopW.restype = wintypes.HANDLE
    user32.SetThreadDesktop.argtypes = (wintypes.HANDLE,)
    user32.CloseDesktop.argtypes = (wintypes.HANDLE,)
    desktop = user32.CreateDesktopW("CallCaptureTest" + uuid.uuid4().hex, None, None, 0, 0x1FF, None)
    if not desktop:
        raise ctypes.WinError(ctypes.get_last_error())
    return desktop


class ControllerTests(unittest.TestCase):
    def test_sound_check_names_each_missing_input_and_excludes_disabled_track(self):
        self.assertIn("Both sources heard", check_result("app", True, True))
        self.assertIn("no audible signal from microphone.", check_result("app", False, True))
        self.assertIn("no audible signal from computer audio.", check_result("system", True, False))
        self.assertIn("microphone or call audio", check_result("app", False, False))
        self.assertIn("Microphone heard", check_result("mic", True, False))
        self.assertNotIn("call audio", check_result("mic", False, False))

    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name).resolve()
        self.messages = []
        self.archive = Archive(self.root / "app", self.root / "data", self.messages.append)
        self.day = self.archive.recordings / "2020-01-01"
        self.day.mkdir()
        self.file = self.day / "Example.mkv"
        self.file.write_bytes(b"synthetic placeholder")
        self.ready = self.file.with_suffix(".mkv.ready")
        self.discard = self.file.with_suffix(".mkv.discard")

    def test_completion_receipt_required(self):
        with patch.object(self.archive, "start_worker") as start:
            self.archive.tick(True)
            start.assert_not_called()
            self.ready.write_text("OBS stopped\nmic-only\n", encoding="utf-8")
            self.archive.next_scan = 0
            self.archive.tick(True)
            start.assert_called_once_with(self.file, self.archive.transcripts / self.day.name / "Example.txt", "mic")

    def test_archive_validates_pending_receipts_and_recovers_missing_transcripts(self):
        first_day = self.archive.transcripts / self.day.name
        first_day.mkdir()
        for name in ("Example", "Morning call", "Afternoon call"):
            source = self.day / (name + ".mkv")
            source.touch()
            source.with_suffix(".mkv.ready").write_text("OBS stopped\nmic-only\n", encoding="utf-8")
            (first_day / (name + ".txt")).touch()

        # A call on another date can legitimately have the same filename.
        next_day = self.archive.recordings / "2020-01-02"
        next_day.mkdir()
        pending = next_day / self.file.name
        pending.touch()
        marker = pending.with_suffix(".mkv.ready")
        marker.write_text("OBS stopped\nsystem\n", encoding="utf-8")
        target = self.archive.transcripts / next_day.name / "Example.txt"
        with patch.object(self.archive, "paths", wraps=self.archive.paths) as validate, \
             patch.object(self.archive, "start_worker") as start:
            self.archive.tick(True)
            validate.assert_called_once_with(marker)
            start.assert_called_once_with(pending, target, "system")

            # A completed transcript may later be removed while the app is open.
            target.parent.mkdir()
            target.touch()
            missing = first_day / "Example.txt"
            missing.unlink()
            validate.reset_mock()
            start.reset_mock()
            self.archive.next_scan = 0
            self.archive.tick(True)
            validate.assert_called_once_with(self.ready)
            start.assert_called_once_with(self.file, missing, "mic")

    def test_archive_rejects_pending_transcript_in_redirected_day(self):
        from _winapi import CreateJunction

        self.ready.write_text("OBS stopped\nmic-only\n", encoding="utf-8")
        outside = self.root / "outside archive"
        outside.mkdir()
        day = self.archive.transcripts / self.day.name
        CreateJunction(str(outside), str(day))
        with patch.object(self.archive, "start_worker") as start, self.assertLogs("callcapture", "ERROR"):
            self.archive.tick(True)
        start.assert_not_called()
        self.assertIn(self.ready, self.archive.unreadable)
        self.assertEqual(list(outside.iterdir()), [])

    def test_sound_check_discard_at_stop_and_after_playback_never_discards_a_call(self):
        controller = self.shortcut_controller()
        rec, check = controller.recorder, controller.check
        check.folder.mkdir()
        clip = check.folder / "Check-test.mkv"
        marker = clip.with_suffix(".mkv.check")
        playback = check.folder / "Playback.wav"
        status = rec.control / "obs.status"
        controller.saw_check = rec.checking = True
        controller.discarding_check = False
        rec.phase = "stopping"
        stop = rec.pending = ("stop", "55", time.monotonic() + 7)
        status.write_text("recording\n")
        controller.dispatch("discard-check")
        controller.dispatch("discard-check")
        self.assertTrue(controller.discarding_check)
        self.assertEqual(rec.pending, stop)
        self.assertFalse((rec.control / "obs.command").exists())

        status.write_text("idle\n")
        (rec.control / "obs.ack").write_text("55\n")
        for action in ("discard-check", "discard"):
            with self.subTest(action=action):
                for path in (clip, marker, playback):
                    path.write_bytes(b"synthetic sound check")
                check.sample = clip
                controller.dispatch(action)
                self.assertFalse(any(check.folder.iterdir()))
                self.assertIsNone(check.sample)
                self.assertIn("Sound check discarded.", self.messages)
                self.assertFalse(controller.saw_check or controller.discarding_check)
                self.assertTrue(self.file.is_file())

        # A stale click on Discard sound check arriving during a new regular call
        # must never send a generic discard to OBS.
        status.write_text("recording\n")
        (rec.control / "obs.purpose").write_text("recording\n")
        with self.assertRaises(ValueError):
            controller.dispatch("discard-check")
        self.assertFalse((rec.control / "obs.command").exists())
        self.assertTrue(self.file.is_file())

    def test_legacy_and_new_recording_receipts_route_to_worker(self):
        target = self.archive.transcripts / self.day.name / "Example.txt"
        for fields in (["browser"], ["system"], ["app", "calls.exe"]):
            with self.subTest(fields=fields), patch.object(self.archive, "start_worker") as start:
                self.ready.write_text("\n".join(["OBS stopped", *fields]) + "\n", encoding="utf-8")
                self.archive.next_scan = 0
                self.archive.tick(True)
                start.assert_called_once_with(self.file, target, *fields)

    def test_locked_sound_check_stays_discardable_and_source_change_clears_it(self):
        controller = self.shortcut_controller()
        controller.settings = {}
        controller.settings_path = self.archive.home / "preferences.json"
        rec, check = controller.recorder, controller.check
        rec.phase = "idle"
        check.folder.mkdir()
        clip = check.folder / "Check-sample.mkv"
        clip.write_bytes(b"temporary check")
        check.sample = clip
        with clip.open("rb"):
            with self.assertRaises(OSError):
                controller.change_source("mode-system")
            self.assertTrue(check.can_discard and check.cleanup_pending)
            self.assertEqual(check.sample, clip)
            self.assertEqual(controller.mode, "mic")
            self.assertFalse(controller.settings_path.exists())

            # A check discarded during OBS shutdown has no playable sample yet.
            check.sample = None
            controller.saw_check = controller.discarding_check = True
            controller.finish_sound_check()
            self.assertTrue(check.can_discard)
            self.assertFalse(controller.saw_check or controller.discarding_check)
            self.assertIn("Could not discard", self.messages[-1])
        controller.dispatch("discard-check")
        self.assertFalse(check.can_discard or check.cleanup_pending or clip.exists())

        clip.write_bytes(b"another check")
        check.sample = clip
        (check.folder / "Playback.wav").write_bytes(b"temporary mix")
        (check.folder / "keep.txt").write_text("unrelated file")
        controller.change_source("mode-system")
        self.assertEqual(controller.mode, "system")
        self.assertFalse(check.can_discard)
        self.assertEqual([p.name for p in check.folder.iterdir()], ["keep.txt"])
        self.assertTrue(self.file.is_file())
        self.assertFalse(self.ready.exists())

    def test_health_reports_disconnects_separately_from_silence(self):
        recorder = Recorder(self.archive.home, self.archive.recordings, None, self.messages.append)
        recorder.control.mkdir()
        (recorder.control / "obs.levels").write_text("-9000 -9000 app\n")
        for health, expected in (("ok", ""), ("mic-missing", "microphone disconnected"),
                                 ("app-missing", "app closed"), ("output-missing", "playback device disconnected")):
            with self.subTest(health=health):
                (recorder.control / "obs.health").write_text(health + "\n")
                recorder.meter(time.monotonic(), "app")
                self.assertIn(expected, recorder.warning)
                if health == "ok":
                    self.assertFalse(recorder.warning)
                self.assertEqual(recorder.heard_at, [None, None])

    def test_idle_clears_levels_and_ignores_stale_meter_files(self):
        rec = Recorder(self.archive.home, self.archive.recordings, None, self.messages.append)
        rec.control.mkdir()
        rec.bound = True
        # Simulate the last press of Save and an old installed preview mailbox.
        rec.phase = "recording"
        rec.read_peaks("-1000", "-2100", time.monotonic())
        (rec.control / "obs.status").write_text("idle\n")
        (rec.control / "obs.preview-levels").write_text("123 -300 -500\n")
        (rec.control / "obs.levels").write_text("-600 -750 app\n")
        for mode in ("app", "mic", "system"):
            rec.tick(mode)
            self.assertEqual(rec.levels, (None, None))
            self.assertEqual(rec.heard_at, [None, None])
        self.assertFalse((rec.control / "obs.preview").exists())
        self.assertFalse((rec.control / "obs.command").exists())
        self.assertFalse(rec.active_path.exists())

    def test_recover_discard_and_exclude_conflicting_receipts(self):
        self.ready.write_text("OBS stopped\nbrowser\n", encoding="utf-8")
        self.discard.write_text("CallCapture F4 discard\n", encoding="utf-8")
        with patch.object(self.archive, "start_worker") as start, self.assertLogs("callcapture", "ERROR"):
            self.archive.tick(True)
            start.assert_not_called()
        self.assertTrue(self.file.is_file())
        self.ready.unlink()
        self.archive.process_discards()
        self.assertFalse(self.file.exists())
        self.assertFalse(self.discard.exists())

    def test_retry_only_completed_recordings(self):
        self.file.with_suffix(".mkv.failed").touch()
        self.archive.retry()
        self.assertTrue(self.file.with_suffix(".mkv.failed").is_file())
        self.ready.write_text("OBS stopped\nbrowser\n", encoding="utf-8")
        self.archive.retry()
        self.assertFalse(self.file.with_suffix(".mkv.failed").exists())

    def test_worker_pause_stops_real_descendant(self):
        pid_file = self.root / "child.pid"
        leaf = "import os,time,pathlib,sys; pathlib.Path(sys.argv[1]).write_text(str(os.getpid())); time.sleep(45)"
        launcher = "import subprocess,sys; subprocess.run([sys.executable,'-c',sys.argv[1],sys.argv[2]])"
        parent = subprocess.Popen([sys.executable, "-c", launcher, leaf, str(pid_file)],
                                  creationflags=subprocess.CREATE_NO_WINDOW)
        self.archive.worker = parent
        self.addCleanup(self.archive.pause)
        deadline = time.monotonic() + 5
        while (not pid_file.exists() or not pid_file.read_text()) and time.monotonic() < deadline:
            time.sleep(0.025)
        kernel.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
        child = kernel.OpenProcess(0x100000, False, int(pid_file.read_text()))
        self.assertTrue(child)
        try:
            self.assertEqual(kernel.WaitForSingleObject(child, 0), 258)
            self.archive.pause()
            self.assertIsNotNone(parent.poll())
            self.assertEqual(kernel.WaitForSingleObject(child, 3000), 0)
        finally:
            kernel.CloseHandle(child)

    def test_instance_gate_is_installation_scoped(self):
        first, second, other = Instance(self.root), Instance(self.root), Instance(self.root / "other")
        try:
            self.assertTrue(first.first)
            self.assertFalse(second.first)
            self.assertTrue(other.first)
        finally:
            for instance in (first, second, other):
                instance.close()

    def test_stale_panel_status(self):
        write_json(self.root / "ui-status.json", {"heartbeat": time.time() - 6, "phase": "idle"})
        self.assertIsNone(current_status(self.root))

    def test_hidden_idle_shortcut_bypasses_next_refresh(self):
        state = {"phase": "idle", "panel_visible": False}
        controller = Mock(mode="mic", done=False, next_sources=200, next_heartbeat=200,
                          saw_check=False, reported_warning="", last_state=state, tray=None,
                          hide_after_finish=None, confirm_until=None, idle_refresh_at=0)
        controller.recorder = Mock(bound=True, checking=False, quitting=False, phase="idle", warning="", pending=None)
        controller.events = SimpleQueue()
        controller.requests = self.root / "requests"
        controller.state.return_value = state
        controller.receive.side_effect = lambda: Controller.receive(controller)
        with patch("main.time.monotonic", return_value=100):
            Controller.poll(controller)
            self.assertGreater(controller.idle_refresh_at, 100)
            controller.recorder.tick.reset_mock()
            controller.archive.tick.reset_mock()
            controller.receive.reset_mock()

            Controller.poll(controller)
            controller.recorder.tick.assert_not_called()
            controller.archive.tick.assert_not_called()
            controller.receive.assert_not_called()
            controller.panel.update.assert_not_called()

            controller.events.put("hotkey-toggle")
            Controller.poll(controller)
            controller.ui_action.assert_called_once_with("hotkey-toggle")

    def test_transient_response_read_retries_without_sending_command_twice(self):
        folder = self.root / "requests" / "example-panel"
        folder.mkdir(parents=True)
        result = {"ok": True, "action": "quit"}
        def queue_response(request, payload):
            write_json(request, payload)
            write_json(request.with_suffix(".result"), result)

        with patch("runtime.current_status", return_value={"instance": folder.name}), \
             patch("runtime.write_json", side_effect=queue_response) as send, \
             patch("runtime.read_json", side_effect=[FileNotFoundError(), PermissionError(), result]) as read:
            self.assertEqual(send_action(self.root, "quit"), result)
        send.assert_called_once()
        request, payload = send.call_args.args
        self.assertEqual(payload["action"], "quit")
        self.assertEqual(read.call_count, 3)
        self.assertTrue(all(call.args == (request.with_suffix(".result"),) for call in read.call_args_list))
        self.assertFalse(any(folder.iterdir()))

    def test_pending_start_cancels_only_after_obs_confirms(self):
        rec = Recorder(self.archive.home, self.archive.recordings, None, self.messages.append)
        rec.control.mkdir()
        rec.phase = "idle"
        rec.bound = True
        rec.dispatch("start", "mic")
        rec.dispatch("discard", "mic")
        self.assertTrue(rec.wait_discard)
        self.assertEqual((rec.control / "obs.command").read_text().splitlines()[0], "start")
        (rec.control / "obs.status").write_text("starting\n")
        rec.tick("mic")
        self.assertFalse(rec.wait_discard)
        self.assertEqual((rec.control / "obs.command").read_text().splitlines()[0], "discard")

    def shortcut_controller(self):
        controller = Controller.__new__(Controller)
        controller.discard_request = None
        controller.closing_discards = set()
        controller.last_notice = ""
        controller.mode = "mic"
        controller.notice = self.messages.append
        controller.save_unconfirmed = False
        controller.capture_error = ""
        controller.confirm_until = None
        controller.hide_after_confirm = False
        controller.recovery = controller.delayed_since = controller.resumed_at = None
        controller.restarts = []
        controller.restart_after = 0
        controller.hide = Mock()
        controller.panel = Mock(expanded=False)
        controller.hide_after_finish = None
        controller.source_problem = Mock(return_value=None)
        controller.check = SoundCheck(self.archive.home)
        controller.archive = self.archive
        controller.saw_check = controller.discarding_check = False
        rec = controller.recorder = Recorder(self.archive.home, self.archive.recordings, None, controller.notice)
        rec.control.mkdir()
        rec.bound = True
        return controller

    def test_interrupted_call_blocks_toggle_until_explicit_start(self):
        controller = self.shortcut_controller()
        rec = controller.recorder
        status = rec.control / "obs.status"
        status.write_text("recording\n")
        rec.tick("mic")
        status.write_text("error: OBS did not confirm a saved recording\n")
        controller.ui_action("hotkey-toggle")
        self.assertTrue(rec.interrupted and controller.save_unconfirmed)
        controller.panel.show.assert_called_with(activate=False)
        self.assertFalse((rec.control / "obs.command").exists())
        controller.ui_action("toggle")
        self.assertFalse((rec.control / "obs.command").exists())
        controller.ui_action("start")
        self.assertEqual(rec.pending[0], "start")
        self.assertFalse(rec.interrupted or controller.save_unconfirmed or controller.capture_error)

    def test_offline_hotkey_and_failed_stop_show_errors(self):
        controller = self.shortcut_controller()
        rec = controller.recorder
        rec.phase, rec.bound = "offline", False
        controller.ui_action("hotkey-toggle")
        controller.panel.show.assert_called_once_with(activate=False)
        self.assertIn("Connect", controller.capture_error)
        controller.panel.show.reset_mock()
        rec.bound = True
        (rec.control / "obs.status").write_text("recording\n")
        with patch("recorder.atomic_text", side_effect=OSError("no space")), self.assertLogs("callcapture", "ERROR"):
            controller.ui_action("hotkey-toggle")
        self.assertIn("Stop failed", controller.capture_error)
        self.assertEqual(rec.phase, "recording")
        self.assertIsNone(rec.pending)
        controller.panel.show.assert_called_once_with(activate=False)
        controller.ui_action("hotkey-toggle")
        self.assertEqual(rec.pending[0], "stop")
        self.assertEqual(controller.capture_error, "")

    def test_unwritable_timer_never_blocks_shortcuts(self):
        controller = self.shortcut_controller()
        rec = controller.recorder
        status = rec.control / "obs.status"
        status.write_text("idle\n")
        with patch.object(Path, "unlink", side_effect=PermissionError()), self.assertLogs("callcapture", "WARNING"):
            rec.tick("mic")
        controller.dispatch("hotkey-toggle")
        self.assertEqual(rec.pending[0], "start")
        status.write_text("recording\n")
        with patch("recorder.write_json", side_effect=OSError("locked")), self.assertLogs("callcapture", "WARNING"):
            controller.dispatch("hotkey-toggle")
        self.assertEqual(rec.pending[0], "stop")

    def test_low_space_blocks_new_recordings_but_keeps_save_available(self):
        controller = self.shortcut_controller()
        rec = controller.recorder
        status = rec.control / "obs.status"
        status.write_text("idle\n")
        with patch("recorder.shutil.disk_usage", return_value=Mock(free=1024)):
            controller.ui_action("hotkey-toggle")
            self.assertIn("disk space", controller.capture_error)
            self.assertFalse((rec.control / "obs.command").exists())
        controller.dispatch("hotkey-toggle")
        status.write_text("recording\n")
        rec.next_space_check = 0
        with patch("recorder.shutil.disk_usage", return_value=Mock(free=1024)) as usage:
            rec.tick("mic")
            self.assertIn("Low disk space", rec.warning)
            calls = usage.call_count
            controller.dispatch("hotkey-toggle")
            self.assertEqual(calls, usage.call_count)
        self.assertEqual(rec.pending[0], "stop")

    def test_silent_caller_and_reconnected_microphone_qualify_saved_audio(self):
        controller = self.shortcut_controller()
        controller.mode = "app"
        rec = controller.recorder
        status, levels, health = (rec.control / name for name in ("obs.status", "obs.levels", "obs.health"))
        status.write_text("recording\n")
        levels.write_text("-1000 -9000 app\n")
        rec.tick("app")
        self.assertFalse(rec.warning)
        rec.meter_started -= 31
        rec.tick("app")
        self.assertIn("No call audio", rec.warning)
        self.assertEqual(rec.save_quality("app"), "Check call audio")
        health.write_text("mic-missing\n")
        rec.tick("app")
        levels.write_text("-1000 -1200 app\n")
        health.write_text("ok\n")
        rec.tick("app")
        self.assertFalse(rec.warning)
        controller.dispatch("hotkey-toggle")
        (rec.control / "obs.ack").write_text(rec.pending[1] + "\n")
        status.write_text("idle\n")
        rec.tick("app")
        controller.settle_shortcut()
        self.assertIsNotNone(controller.confirm_until)
        self.assertEqual(rec.save_review, "Check microphone")
        controller.hide.assert_not_called()  # Show why the save needs review.
        controller.dispatch("hotkey-toggle")
        self.assertFalse(rec.save_review or rec.review_tracks)

    def test_mic_only_never_warns_about_absent_call_track(self):
        rec = self.shortcut_controller().recorder
        (rec.control / "obs.status").write_text("recording\n")
        (rec.control / "obs.levels").write_text("-1200 -99900 mic-only\n")
        rec.tick("mic")
        rec.meter_started -= 90
        rec.tick("mic")
        self.assertEqual(rec.warning, "")
        self.assertFalse(rec.save_quality("mic"))

    def test_shortcut_hides_only_after_confirmed_completion_and_respects_reopen(self):
        controller = self.shortcut_controller()
        rec = controller.recorder
        status = rec.control / "obs.status"
        for action, delayed, outcome, should_hide in (
            ("hotkey-toggle", "save delayed", "idle", True),
            ("hotkey-discard", "discard delayed", "error: Could not confirm discard", False),
            ("discard", "discard delayed", "error: Could not confirm discard", False),
            ("hotkey-toggle", "save delayed", "stop unconfirmed", False),
            ("hotkey-toggle", "save delayed", "show", False),
            ("save", "save delayed", "idle", True),
        ):
            with self.subTest(action=action, outcome=outcome):
                controller.hide_after_finish = None
                controller.hide.reset_mock()
                rec.pending = None
                status.write_text("recording\n")
                controller.dispatch(action)
                self.assertIsNotNone(rec.pending)
                (rec.control / "obs.ack").write_text(rec.pending[1] + "\n")
                status.write_text(delayed + "\n")
                rec.tick("mic")
                controller.settle_shortcut()
                controller.hide.assert_not_called()
                if outcome == "show":
                    controller.dispatch("show")
                    controller.panel.show.assert_called()
                elif outcome != "idle":
                    status.write_text(outcome + "\n")
                    rec.tick("mic")
                    controller.settle_shortcut()
                    controller.hide.assert_not_called()
                status.write_text("idle\n")
                rec.tick("mic")
                controller.settle_shortcut()
                controller.settle_shortcut()
                # A confirmed save hides at once, without a lingering confirmation.
                self.assertEqual(controller.hide.call_count, int(should_hide))
                if should_hide:
                    # The window for a late Discard outlasts the panel but never hides it again.
                    self.assertIsNotNone(controller.confirm_until)
                    with patch("main.time.monotonic", return_value=controller.confirm_until + 0.01):
                        controller.settle_shortcut()
                    self.assertIsNone(controller.confirm_until)
                self.assertEqual(controller.hide.call_count, int(should_hide))

    def test_new_call_cancels_saved_confirmation(self):
        controller = self.shortcut_controller()
        rec = controller.recorder
        status = rec.control / "obs.status"
        status.write_text("recording\n")
        controller.dispatch("hotkey-toggle")
        (rec.control / "obs.ack").write_text(rec.pending[1] + "\n")
        status.write_text("idle\n")
        rec.tick("mic")
        controller.settle_shortcut()
        deadline = controller.confirm_until
        self.assertIsNotNone(deadline)
        controller.hide.assert_called_once()  # The confirmed save hid the panel.
        controller.dispatch("hotkey-toggle")
        with patch("main.time.monotonic", return_value=deadline + 1):
            controller.settle_shortcut()
        self.assertEqual(rec.pending[0], "start")
        self.assertIsNone(controller.confirm_until)
        controller.hide.assert_called_once()  # Never hide the new call.

    def test_save_without_obs_ack_keeps_window_visible(self):
        controller = self.shortcut_controller()
        rec = controller.recorder
        status = rec.control / "obs.status"
        status.write_text("recording\n")
        controller.dispatch("hotkey-toggle")
        command, token, _ = rec.pending
        rec.pending = command, token, time.monotonic() - 1
        status.write_text("idle\n")
        rec.tick("mic")
        self.assertTrue(rec.command_unconfirmed)
        self.assertTrue(rec.interrupted)
        controller.settle_shortcut()
        (rec.control / "obs.ack").write_text(token + "\n")
        rec.tick("mic")
        controller.settle_shortcut()
        controller.hide.assert_not_called()

    def test_f4_waits_for_its_locked_recording_and_respects_show_or_a_new_call(self):
        controller = self.shortcut_controller()
        rec = controller.recorder
        status = rec.control / "obs.status"
        for followup in (None, "show", "hotkey-toggle"):
            with self.subTest(followup=followup):
                controller.hide.reset_mock()
                self.file.write_bytes(b"synthetic call")
                status.write_text("recording\n")
                controller.dispatch("hotkey-discard")
                (rec.control / "obs.ack").write_text(rec.pending[1] + "\n")
                self.discard.write_text("CallCapture F4 discard\n")
                status.write_text("idle\n")
                rec.tick("mic")
                with self.file.open("rb"):
                    self.archive.process_discards()
                    controller.settle_shortcut()
                    self.assertTrue(self.discard.exists())
                    controller.hide.assert_not_called()
                    if followup:
                        controller.dispatch(followup)
                self.archive.process_discards()
                self.assertFalse(self.discard.exists() or self.file.exists())
                controller.settle_shortcut()
                self.assertEqual(controller.hide.call_count, int(followup is None))
                if followup == "hotkey-toggle":
                    self.assertEqual(rec.pending[0], "start")
                    controller.panel.show.assert_called_with(activate=False)

    def test_hotkeys_dispatch_and_conflict_on_isolated_desktop(self):
        # An invisible desktop owns these test registrations. The test never sends
        # keystrokes to the input desktop or changes any other program's bindings.
        desktop = private_desktop()
        self.addCleanup(user32.CloseDesktop, desktop)

        class TestKeys(Hotkeys):
            def run(self):
                if not user32.SetThreadDesktop(desktop):
                    self.error = str(ctypes.WinError(ctypes.get_last_error()))
                    self.ready.set()
                    return
                super().run()

        queue = SimpleQueue()
        first = TestKeys(("F23", "F24"), queue)
        self.addCleanup(first.close)
        self.assertFalse(first.error)
        conflict = TestKeys(("F22", "F24"), queue)
        self.addCleanup(conflict.close)
        self.assertIn("F24", conflict.error)
        available = TestKeys(("F22", "F21"), queue)
        self.addCleanup(available.close)
        self.assertFalse(available.error)
        for ident, expected in ((1, "hotkey-toggle"), (2, "hotkey-discard")):
            self.assertTrue(user32.PostThreadMessageW(first.thread_id, 0x312, ident, 0))
            self.assertEqual(queue.get(timeout=2), expected)


class RecorderWindowTests(unittest.TestCase):
    """Use the controller's real event loop steps, with no live recorder, keys or tray."""

    @classmethod
    def setUpClass(cls):
        cls.desktop = private_desktop()
        if not user32.SetThreadDesktop(cls.desktop):
            raise ctypes.WinError(ctypes.get_last_error())

    def setUp(self):
        import tkinter as tk
        from panel import Tray

        # Collect earlier Tk windows on their owner thread before any library worker starts.
        gc.collect()
        self.tray_type = Tray
        folder = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.home, self.data = folder / "home", folder / "archive"
        self.control = self.home / "Control"
        self.control.mkdir(parents=True)
        self.prefs = self.home / "preferences.json"
        write_json(self.prefs, {"mode": "mic", "hotkeys": True})
        self.root = tk.Tk()
        self.root.withdraw()
        self.addCleanup(self.root.destroy)
        self.errors = []
        self.root.report_callback_exception = lambda cls, error, tb: self.errors.append(error)
        self.enterContext(patch.object(self.root, "after"))  # Manual poll only, never run begin().
        self.enterContext(patch("panel.Tray")).return_value.icon.visible = True
        self.register = self.enterContext(patch("main.Hotkeys", return_value=Mock(error="")))
        self.enterContext(patch("options.startup_enabled", return_value=False))
        self.enterContext(patch("options.set_startup", side_effect=AssertionError("Unexpected shortcut change")))
        for dialog in ("showerror", "showinfo"):
            self.enterContext(patch("tkinter.messagebox." + dialog, side_effect=AssertionError("Unexpected dialog")))
        self.enterContext(patch("main.backend.running", return_value=False))
        self.enterContext(patch("main.backend.prepare"))
        self.launch = self.enterContext(patch("main.backend.launch"))
        # No test may end a real OBS process. Setup clears the old replies.
        self.stop = self.enterContext(patch("main.backend.stop", side_effect=lambda root: self.write("health", "unknown")))
        self.worker = self.enterContext(patch.object(Archive, "start_worker"))
        self.write("sources", "mode\tmic\nmicrophones\tdefault\tSynthetic microphone")
        self.write("levels", "-1200 -99900 mic-only")

    def write(self, name, value):
        (self.control / ("obs." + name)).write_text(value + "\n", encoding="utf-8")

    def open_panel(self, *, idle=True):
        args = SimpleNamespace(fixture_mic=None, fixture_call=None, no_hotkeys=False, hotkeys=None)
        self.app = Controller(self.root, self.home, self.data, args)
        self.addCleanup(self.app.close)
        self.rec = self.app.recorder
        self.panel = self.app.panel
        self.rec.bound = True
        self.call = self.app.archive.recordings / "2026-01-02/Call-10-15-00.mkv"
        self.call.parent.mkdir()
        if idle:
            self.poll("idle")

    def poll(self, phase, *, ack=False, purpose="recording", action=None):
        self.write("status", phase)
        self.write("purpose", purpose)
        if ack:
            self.write("ack", self.rec.pending[1])
        if action:
            self.app.events.put(action)
        self.app.idle_refresh_at = 0
        self.app.archive.next_scan = 0
        self.app.poll()
        self.root.update()
        self.assertFalse(self.errors)
        self.assertNotEqual(self.app.last_notice, "A recorder action failed. See the application log.")

    def record(self):
        self.open_panel()
        self.poll("idle", action="hotkey-toggle")
        self.call.write_bytes(b"synthetic")
        self.poll("recording", ack=True)
        self.assertEqual(self.rec.phase, "recording")

    def miss_command(self, action):
        self.app.hide()
        self.poll("recording", action=action)
        command, token, _ = self.rec.pending
        self.rec.pending = command, token, time.monotonic() - 1
        self.poll("recording")

    def test_missing_discard_ack_shows_hidden_recorder_and_allows_retry(self):
        self.record()
        self.miss_command("hotkey-discard")
        self.assertEqual(self.root.state(), "normal")
        self.assertTrue(self.panel.alert.winfo_viewable())
        self.assertIn("discard", self.panel.alert["text"].lower())
        self.assertIn("recording", self.panel.alert["text"].lower())
        self.app.tray.icon.notify.assert_called_once_with(self.panel.alert["text"], "CallCapture")
        self.assertTrue(self.call.exists())
        self.poll("recording", action="hotkey-discard")
        self.assertEqual(self.rec.pending[0], "discard")
        self.assertFalse(self.panel.alert.winfo_viewable())

    def test_discard_with_lost_status_restores_panel_without_assuming_success(self):
        self.record()
        self.app.hide()
        self.poll("recording", action="hotkey-discard")
        (self.control / "obs.status").unlink()
        self.rec.last_status -= 4
        self.app.poll()
        self.root.update()
        self.assertEqual(self.root.state(), "normal")
        self.assertTrue(self.panel.alert.winfo_viewable())
        self.assertEqual(self.rec.phase, "connection lost")
        self.assertTrue(self.call.exists())
        self.assertIsNone(self.app.hide_after_finish)
        self.poll("discarding", ack=True)
        self.assertFalse(self.panel.alert.winfo_viewable())

    def test_failed_preflight_cancellation_is_visible(self):
        self.open_panel()
        self.poll("idle", action="hotkey-toggle")
        self.poll("idle", action="hotkey-discard")
        self.assertTrue(self.rec.wait_discard)
        self.app.hide()
        with patch("recorder.atomic_text", side_effect=OSError("full")), self.assertLogs("callcapture", "ERROR"):
            self.poll("starting", ack=True)
        self.poll("recording")
        self.assertEqual(self.root.state(), "normal")
        self.assertTrue(self.panel.alert.winfo_viewable())
        self.assertIn("recording", self.panel.alert["text"].lower())
        self.assertFalse(self.rec.wait_discard)
        self.assertIsNone(self.rec.pending)

    def test_discard_button_supersedes_delayed_save(self):
        self.record()
        self.panel.primary.invoke()
        self.poll("stopping", ack=True)
        self.poll("save delayed")
        self.panel.discard.invoke()
        self.assertEqual(self.rec.pending[0], "discard")
        self.call.with_suffix(".mkv.discard").write_text("CallCapture F4 discard\n")
        self.poll("discarding", ack=True)
        self.poll("idle")
        self.assertFalse(self.call.exists())
        self.worker.assert_not_called()
        self.assertIsNone(self.app.confirm_until)
        self.assertEqual(self.panel.status["text"], "Ready to record")
        self.assertEqual(self.root.state(), "withdrawn")  # Like Save, a confirmed discard hides.

    def request(self, action):
        # Other programs and the command line write the same expiring request.
        path = self.app.requests / (uuid.uuid4().hex + ".json")
        write_json(path, {"action": action, "expires": time.time() + 2})
        return path.with_suffix(".result")

    def request_record(self):
        # Requests use plain start, save and discard, never the F5/F4 actions.
        self.open_panel()
        self.app.hide()
        result = self.request("start")
        self.poll("idle")
        self.assertEqual(read_json(result), {"ok": True, "action": "start"})
        self.call.write_bytes(b"synthetic")
        self.poll("recording", ack=True)
        self.assertEqual(self.rec.phase, "recording")
        self.assertEqual(self.root.state(), "normal")

    def test_requested_save_shows_saving_then_hides_at_once(self):
        self.request_record()
        result = self.request("save")
        self.poll("recording")
        self.assertEqual(read_json(result), {"ok": True, "action": "save"})
        self.assertEqual(self.root.state(), "normal")
        self.assertEqual(self.panel.status["text"], "Saving recording")
        self.poll("stopping", ack=True)
        self.assertEqual(self.panel.status["text"], "Saving recording")
        self.call.with_suffix(".mkv.ready").write_text("OBS stopped\nmic-only\n")
        self.poll("idle")
        self.assertEqual(self.root.state(), "withdrawn")
        self.worker.assert_called_once()
        self.assertFalse(self.app.capture_error)
        with patch("main.time.monotonic", return_value=self.app.confirm_until + .1):
            self.poll("idle")
        self.assertEqual(self.root.state(), "withdrawn")
        self.poll("idle", action="show")
        self.assertEqual(self.panel.status["text"], "Ready to record")

    def test_requested_discard_shows_discarding_then_hides_once_removed(self):
        self.request_record()
        self.app.hide()  # The user closed the panel during the call.
        result = self.request("discard")
        self.poll("recording")
        self.assertEqual(read_json(result), {"ok": True, "action": "discard"})
        self.assertEqual(self.root.state(), "normal")
        self.assertEqual(self.panel.status["text"], "Discarding recording")
        marker = self.call.with_suffix(".mkv.discard")
        marker.write_text("CallCapture F4 discard\n")
        self.poll("discarding", ack=True)
        self.assertEqual(self.root.state(), "normal")
        self.poll("idle")
        self.assertFalse(self.call.exists() or marker.exists())
        self.assertEqual(self.root.state(), "withdrawn")
        self.worker.assert_not_called()
        self.assertFalse(self.app.capture_error)

    def stall(self, phase="recording"):
        # OBS still reports its phase but no longer writes the recording.
        self.write("health", "stalled")
        self.poll(phase)

    def recovered(self, attempts):
        def recover(archive, source, mode):
            attempts.append((source, mode))
            if len(attempts) == 1:
                raise OSError("This recording is open or unavailable. Close it before recovery.")
            source.with_suffix(".mkv.ready").write_text("OBS stopped\nmic-only\n")
        return patch.object(Archive, "recover", autospec=True, side_effect=recover)

    def test_recording_that_never_reaches_disk_restarts_and_resumes(self):
        self.request_record()
        self.call.unlink()  # OBS reported Recording but never created the file.
        self.app.hide()
        self.stall()
        self.stop.assert_called_once_with(self.rec.obs_root)
        self.launch.assert_called_once()
        self.assertEqual((self.rec.phase, self.app.capture_error), ("booting", RESTARTING))
        self.assertEqual(self.root.state(), "normal")
        self.assertEqual(self.panel.status["text"], "Connecting to OBS")
        self.assertFalse(self.rec.interrupted or self.rec.stalled)
        self.poll("booting")
        self.assertIsNone(self.rec.pending)
        self.poll("idle")
        self.assertEqual(self.rec.pending[0], "start")
        self.assertRegex(self.app.capture_error, r"^Recording restarted\. The first \d+ seconds of this call")
        self.poll("recording", ack=True)
        self.assertEqual(self.panel.status["text"], "Recording")
        self.assertIsNone(self.app.recovery)
        self.assertFalse(self.rec.interrupted)
        self.stop.assert_called_once()
        # The restarted call then saves like any other.
        self.call.write_bytes(b"synthetic")
        self.request("save")
        self.poll("recording")
        self.call.with_suffix(".mkv.ready").write_text("OBS stopped\nmic-only\n")
        self.poll("idle", ack=True)
        self.assertFalse(self.app.capture_error)
        self.assertEqual(self.root.state(), "withdrawn")
        self.worker.assert_called_once()
        # A fault on a later call is handled again, not treated as a repeat.
        self.request("start")
        self.poll("idle")
        self.poll("recording", ack=True)
        with patch("main.time.monotonic", return_value=time.monotonic() + 20):
            self.stall()
            self.assertEqual(self.app.capture_error, RESTARTING)
            self.poll("idle")
        self.assertEqual(self.rec.pending[0], "start")
        self.assertEqual(self.stop.call_count, 2)

    def test_stall_during_a_call_saves_the_first_part_and_resumes(self):
        self.request_record()
        attempts = []
        with self.recovered(attempts):
            self.stall()
            self.assertEqual(self.app.capture_error, RESTARTING)
            self.assertEqual(attempts, [(self.call, "mic")])  # Still open in the file writer.
            self.poll("idle")
            self.assertEqual(self.rec.pending[0], "start")
            self.assertEqual(self.app.capture_error,
                             "Recording restarted in a new file. A few seconds of this call are missing.")
            self.assertIsNotNone(self.app.recovery)
            with patch("main.time.monotonic", return_value=time.monotonic() + 1.1):
                self.poll("recording", ack=True)
        self.assertEqual(len(attempts), 2)
        self.assertTrue(self.call.with_suffix(".mkv.ready").exists())
        self.assertIsNone(self.app.recovery)
        self.assertFalse(self.rec.interrupted or self.app.save_unconfirmed)
        self.worker.assert_called_once()

    def test_save_that_cannot_finish_restarts_and_keeps_the_audio(self):
        self.request_record()
        self.request("save")
        self.poll("recording")
        self.poll("stopping", ack=True)
        self.poll("save delayed")
        self.stop.assert_not_called()
        attempts = [None]  # The writer has already closed the file.
        with self.recovered(attempts):
            with patch("main.time.monotonic", return_value=time.monotonic() + STOP_GRACE + .1):
                self.poll("save delayed")
            self.stop.assert_called_once()
            self.assertEqual((self.rec.phase, self.app.capture_error), ("booting", FINISHING))
            self.assertTrue(self.call.with_suffix(".mkv.ready").exists())
            self.poll("idle")
        self.assertEqual(self.app.capture_error, SAVED_AFTER_RESTART)
        self.assertEqual(self.root.state(), "normal")
        self.assertIsNone(self.rec.pending)
        self.assertFalse(self.rec.interrupted)
        self.assertEqual({call.args[0] for call in self.worker.call_args_list}, {self.call})

    def test_save_of_a_call_that_was_never_written_says_so(self):
        self.request_record()
        self.call.unlink()
        self.request("save")
        self.poll("recording")
        self.stall("stopping")
        self.stop.assert_called_once()
        self.assertEqual(self.app.capture_error, FINISHING)
        self.poll("idle")
        self.assertEqual(self.app.capture_error, NOT_RECORDED)
        self.assertEqual(self.root.state(), "normal")
        self.assertIsNone(self.rec.pending)
        self.worker.assert_not_called()

    def test_ending_the_call_during_the_restart_does_not_start_again(self):
        self.request_record()
        self.call.unlink()
        self.stall()
        result = self.request("save")
        self.poll("booting")
        self.assertEqual(read_json(result), {"ok": True, "action": "save"})
        self.assertEqual(self.app.capture_error, FINISHING)
        self.poll("idle")
        self.assertIsNone(self.rec.pending)
        self.assertEqual(self.app.capture_error, NOT_RECORDED)

    def test_idle_recorder_fault_restarts_quietly_and_a_start_waits_for_it(self):
        self.open_panel()
        self.app.hide()
        self.stall("idle")
        self.stop.assert_called_once()
        self.assertEqual(self.root.state(), "withdrawn")
        self.assertFalse(self.app.capture_error)
        self.assertEqual(self.app.last_notice, IDLE_RESTART)
        result = self.request("start")
        self.poll("booting")
        self.assertEqual(read_json(result), {"ok": True, "action": "start"})
        self.assertEqual(self.app.capture_error, RESTARTING)
        self.assertIsNone(self.rec.pending)
        self.poll("idle")
        self.assertEqual(self.rec.pending[0], "start")
        self.poll("recording", ack=True)
        self.assertIsNone(self.app.recovery)
        self.stop.assert_called_once()

    def test_quiet_idle_restart_leaves_the_recorder_ready(self):
        self.open_panel()
        self.app.hide()
        self.stall("idle")
        self.poll("booting")
        self.poll("idle")
        self.assertIsNone(self.app.recovery)
        self.assertIsNone(self.rec.pending)
        self.assertEqual(self.root.state(), "withdrawn")
        self.assertFalse(self.app.capture_error)

    def test_second_stall_after_resuming_stops_retrying(self):
        self.request_record()
        self.call.unlink()
        self.stall()
        self.poll("idle")
        self.poll("recording", ack=True)
        with patch("main.time.monotonic", return_value=time.monotonic() + 20):
            self.stall()
            self.assertEqual(self.stop.call_count, 2)
            self.assertEqual(self.app.capture_error, CANNOT_RECORD)
            self.poll("idle")
        self.assertIsNone(self.rec.pending)
        self.assertIsNone(self.app.recovery)
        self.assertEqual(self.app.capture_error, CANNOT_RECORD)
        self.assertEqual(self.root.state(), "normal")

    def test_stalled_sound_check_restarts_without_a_sample(self):
        self.open_panel()
        self.poll("idle", action="sound-check")
        self.poll("recording", ack=True, purpose="check")
        self.assertTrue(self.rec.checking)
        self.write("health", "stalled")
        self.poll("recording", purpose="check")
        self.stop.assert_called_once()
        self.assertEqual(self.app.capture_error, CHECK_STOPPED)
        self.poll("idle")
        self.assertIsNone(self.rec.pending)
        self.assertIsNone(self.app.recovery)
        self.assertFalse(self.app.saw_check or self.rec.checking)

    def requested_save_then_hide(self):
        self.request_record()
        self.request("save")
        self.poll("recording")
        self.call.with_suffix(".mkv.ready").write_text("OBS stopped\nmic-only\n")
        self.poll("idle", ack=True)
        self.assertEqual(self.root.state(), "withdrawn")

    def test_discard_request_just_after_hidden_save_reports_the_saved_call(self):
        self.requested_save_then_hide()
        result = self.request("discard")  # One heartbeat behind the save.
        self.poll("idle")
        self.assertFalse(read_json(result)["ok"])
        self.assertIn("already saved", read_json(result)["message"])
        self.assertEqual(self.call.read_bytes(), b"synthetic")

    def test_tray_discard_just_after_hidden_save_shows_the_warning(self):
        self.requested_save_then_hide()
        self.poll("idle", action="discard")
        self.assertEqual(self.root.state(), "normal")
        self.assertIn("already saved", self.panel.alert["text"])
        with patch("main.time.monotonic", return_value=time.monotonic() + 4):
            self.poll("idle")
        self.assertEqual(self.root.state(), "normal")  # The warning stays up.
        self.assertEqual(self.call.read_bytes(), b"synthetic")

    def test_save_that_needs_review_stays_visible_for_confirmation(self):
        self.request_record()
        self.write("health", "mic-missing")
        self.poll("recording")
        self.write("health", "ok")
        self.poll("recording")
        self.request("save")
        self.poll("recording")
        self.call.with_suffix(".mkv.ready").write_text("OBS stopped\nmic-only\n")
        self.poll("idle", ack=True)
        self.assertEqual(self.root.state(), "normal")
        self.assertEqual(self.panel.status["text"], "Recording saved")
        self.assertIn("Some audio may be missing", self.panel.detail["text"])
        with patch("main.time.monotonic", return_value=self.app.confirm_until + .1):
            self.poll("idle")
        self.assertEqual(self.root.state(), "withdrawn")

    def test_discard_with_settings_open_keeps_settings(self):
        self.request_record()
        self.request("discard")
        self.poll("recording")
        self.panel.set_expanded(True)  # Opened while the discard finishes.
        self.call.with_suffix(".mkv.discard").write_text("CallCapture F4 discard\n")
        self.poll("idle", ack=True)
        self.assertFalse(self.call.exists())
        self.assertEqual(self.root.state(), "normal")
        self.assertTrue(self.panel.expanded)

    def late_discard(self, action, *, idle_first=False):
        self.record()
        self.panel.primary.invoke()
        self.poll("stopping", ack=True)
        self.poll("save delayed")
        if action == "button":
            self.panel.discard.invoke()
        else:
            self.app.hide()
            self.poll("save delayed", action=action)
        self.assertEqual(self.rec.pending[0], "discard")
        self.call.with_suffix(".mkv.ready").write_text("OBS stopped\nmic-only\n")
        if idle_first:
            self.poll("idle")
            self.assertIsNotNone(self.rec.pending)
        self.poll("idle", ack=True)
        self.poll("idle")
        self.assertEqual(self.call.read_bytes(), b"synthetic")
        self.assertIsNone(self.app.confirm_until)
        self.assertEqual(self.root.state(), "normal")
        self.assertTrue(self.panel.alert.winfo_viewable())
        self.assertIn("discard", self.panel.alert["text"].lower())
        self.assertIn("already saved", self.panel.alert["text"].lower())
        self.app.tray.icon.notify.assert_called_once_with(self.panel.alert["text"], "CallCapture")
        self.poll("idle", action="hotkey-toggle")
        self.assertEqual(self.rec.pending[0], "start")
        self.assertFalse(self.panel.alert.winfo_viewable())

    def test_late_shortcut_discard_reports_saved_call(self):
        self.late_discard("hotkey-discard")

    def test_late_button_discard_reports_saved_call(self):
        self.late_discard("button")

    def test_late_tray_discard_after_idle_before_ack(self):
        self.late_discard("discard", idle_first=True)

    def test_save_finished_between_last_panel_update_and_discard_click(self):
        self.record()
        self.panel.primary.invoke()
        self.poll("save delayed", ack=True)
        self.call.with_suffix(".mkv.ready").write_text("OBS stopped\nmic-only\n")
        self.write("status", "idle")
        self.panel.discard.invoke()
        self.poll("idle")
        self.assertIsNone(self.rec.pending)
        self.assertIsNone(self.app.confirm_until)
        self.assertEqual(self.root.state(), "normal")
        self.assertIn("already saved", self.panel.alert["text"])
        self.app.tray.icon.notify.assert_called_once()
        self.assertEqual(self.call.read_bytes(), b"synthetic")

    def test_conflicting_discard_and_save_never_appear_successful(self):
        self.record()
        self.panel.discard.invoke()
        self.call.with_suffix(".mkv.ready").write_text("OBS stopped\nmic-only\n")
        self.call.with_suffix(".mkv.discard").write_text("CallCapture F4 discard\n")
        with self.assertLogs("callcapture", "ERROR"):
            self.poll("idle", ack=True)
        self.assertIn("Discard unconfirmed", self.panel.alert["text"])
        self.assertEqual(self.call.read_bytes(), b"synthetic")
        self.worker.assert_not_called()

    def test_archive_read_failure_does_not_prevent_sending_discard(self):
        self.record()
        with patch.object(self.app.archive, "interrupted", side_effect=PermissionError("busy")), \
                self.assertLogs("callcapture", "WARNING"):
            self.panel.discard.invoke()
        self.assertEqual(self.rec.pending[0], "discard")
        self.poll("idle", ack=True)
        self.assertIn("Discard unconfirmed", self.panel.alert["text"])
        self.assertTrue(self.call.exists())

    def test_shortcut_discard_waits_for_its_own_receipt(self):
        self.record()
        self.poll("recording", action="hotkey-discard")
        other = self.call.with_name("Call-08-00-00.mkv")
        other.write_bytes(b"other")
        other.with_suffix(".mkv.discard").write_text("CallCapture F4 discard\n")
        self.poll("idle", ack=True)
        self.assertTrue(self.call.is_file())
        self.assertEqual(self.root.state(), "normal")
        self.assertIn("Discard unconfirmed", self.panel.alert["text"])
        self.assertEqual(self.app.interrupted_calls, {self.call})
        # Starting explicitly must leave the earlier file out of the next discard.
        self.panel.primary.invoke()
        second = self.call.with_name("Call-10-16-00.mkv")
        second.write_bytes(b"next")
        self.poll("recording", ack=True, action="hotkey-discard")
        second.with_suffix(".mkv.discard").write_text("CallCapture F4 discard\n")
        self.poll("idle", ack=True)
        self.assertFalse(second.exists() or self.app.capture_error)
        self.assertTrue(self.call.exists())

    def test_duplicate_discard_at_idle_does_not_replace_confirmation(self):
        self.record()
        self.poll("recording", action="hotkey-discard")
        self.call.with_suffix(".mkv.discard").write_text("CallCapture F4 discard\n")
        self.poll("idle", ack=True, action="hotkey-discard")
        self.poll("idle", action="show")
        self.assertFalse(self.call.exists() or self.app.capture_error)
        self.assertEqual(self.panel.status["text"], "Ready to record")

    def test_panel_discard_reports_failed_delete_and_clears_after_retry(self):
        self.record()
        self.panel.discard.invoke()
        self.call.with_suffix(".mkv.discard").write_text("CallCapture F4 discard\n")
        with patch("runtime.delete_when_closed", side_effect=PermissionError("busy")), \
                self.assertLogs("callcapture", "ERROR"):
            self.poll("idle", ack=True)
        self.assertTrue(self.call.exists())
        self.assertIn("Discard unconfirmed", self.panel.alert["text"])
        self.poll("idle")
        self.assertFalse(self.call.exists() or self.app.capture_error)
        self.assertEqual(self.panel.status["text"], "Ready to record")

    def test_disappearing_receipt_cannot_confirm_discard_of_locked_file(self):
        self.record()
        self.poll("recording", action="hotkey-discard")
        marker = self.call.with_suffix(".mkv.discard")
        marker.write_text("CallCapture F4 discard\n")
        with self.call.open("rb"):
            self.poll("idle", ack=True)
            self.assertTrue(marker.exists())
            marker.unlink()
            self.poll("idle")
        self.assertEqual(self.root.state(), "normal")
        self.assertIn("Discard unconfirmed", self.panel.alert["text"])
        self.assertEqual(self.app.interrupted_calls, {self.call})
        self.assertTrue(self.call.exists())

    def test_immediate_start_without_tray_still_shows_late_discard(self):
        self.record()
        self.app.tray = None
        self.poll("recording", action="save")
        self.poll("save delayed", ack=True, action="discard")
        self.call.with_suffix(".mkv.ready").write_text("OBS stopped\nmic-only\n")
        self.poll("idle", ack=True, action="hotkey-toggle")
        self.assertEqual(self.rec.pending[0], "start")
        self.assertTrue(self.panel.alert.winfo_viewable())
        self.assertIn("already saved", self.panel.alert["text"])
        self.write("health", "mic-missing")
        self.poll("recording", ack=True)
        self.assertIn("microphone disconnected", self.panel.alert["text"])
        self.write("health", "ok")
        with patch("main.time.monotonic", return_value=time.monotonic() + 10):
            self.poll("recording")
        self.assertFalse(self.panel.alert.winfo_viewable())

    def test_unconfirmed_stop_followed_by_discard_does_not_claim_saved(self):
        self.record()
        self.poll("recording", action="save")
        command, token, _ = self.rec.pending
        self.rec.pending = command, token, time.monotonic() - 1
        self.poll("idle", action="hotkey-discard")
        self.assertTrue(self.rec.interrupted)
        self.assertNotIn("already saved", self.app.capture_error)
        self.assertEqual(self.panel.status["text"], "Save unconfirmed")

    def test_shortcut_discard_receipt_consumed_on_first_idle(self):
        self.record()
        self.poll("recording", action="hotkey-discard")
        self.call.with_suffix(".mkv.discard").write_text("CallCapture F4 discard\n")
        self.poll("idle", ack=True)
        self.assertFalse(self.call.exists())
        self.assertFalse(self.app.capture_error)
        self.assertEqual(self.root.state(), "withdrawn")

    def test_reconnect_after_attached_recorder_dies_guards_the_call(self):
        self.open_panel()
        write_json(self.home / "capture-session.json",
                   {"recordings": str(self.app.archive.recordings), "fixtures": []})
        with patch("main.backend.running", return_value=True):
            self.rec.attach()
        self.assertIsNone(self.rec.process)
        self.poll("idle", action="hotkey-toggle")
        self.call.write_bytes(b"synthetic")
        self.poll("recording", ack=True)
        (self.control / "obs.status").unlink()
        self.rec.last_status -= 4
        self.rec.tick("mic")
        self.assertEqual(self.rec.phase, "connection lost")
        self.app.dispatch("reconnect")
        self.poll("idle", action="hotkey-toggle")
        self.assertTrue(self.rec.interrupted)
        self.assertIsNone(self.rec.pending)
        self.assertEqual(self.panel.status["text"], "Save unconfirmed")
        self.panel.primary.invoke()
        self.assertEqual(self.rec.pending[0], "start")

    def early_exit(self, *, owned, created):
        self.open_panel(idle=False)
        older = self.call.with_name("Call-09-00-00.mkv")
        older.write_bytes(b"earlier")
        if owned:
            self.rec.process = Mock()
            self.rec.process.poll.return_value = 1
        self.poll("idle", action="hotkey-toggle")
        self.poll("starting", ack=True)
        if created:
            self.call.write_bytes(b"partial")
        self.assertIsNone(self.rec.started)
        (self.control / "obs.status").unlink()
        self.rec.last_status -= 4
        self.app.poll()
        self.assertEqual(self.rec.phase, "offline" if owned else "connection lost")
        self.app.dispatch("reconnect")
        self.poll("idle", action="hotkey-toggle")
        self.assertEqual(self.rec.interrupted, created)
        if created:
            self.assertEqual(self.app.interrupted_calls, {self.call})
            self.assertIsNone(self.rec.pending)
            self.assertEqual(self.panel.status["text"], "Save unconfirmed")
            self.assertEqual(self.call.read_bytes(), b"partial")
            with patch("worker.duration_of", return_value=10):
                self.app.archive.recover(self.call, "mic")
            self.poll("idle", action="hotkey-toggle")
        self.assertEqual(self.rec.pending[0], "start")
        self.assertEqual(older.read_bytes(), b"earlier")

    def test_exit_before_first_recording_status_guards_new_file(self):
        self.early_exit(owned=True, created=True)

    def test_attached_exit_before_first_recording_status_guards_new_file(self):
        self.early_exit(owned=False, created=True)

    def test_preflight_exit_without_new_file_does_not_block(self):
        self.early_exit(owned=True, created=False)

    def test_interruption_tray_badge_until_review(self):
        from panel import ICON_COLORS

        self.record()
        tray = self.tray_type.__new__(self.tray_type)
        tray.icons = {key: key for key in ICON_COLORS}
        tray.icon = Mock(visible=True)
        tray.status = "recording"
        self.app.tray = tray
        (self.control / "obs.status").unlink()
        self.rec.last_status -= 4
        self.app.poll()
        self.app.dispatch("reconnect")
        self.poll("idle")
        self.assertIn("Save unconfirmed", tray.icon.title)
        self.assertEqual(tray.status, "attention")
        self.assertEqual(tray.icon.icon, "attention")
        with patch("worker.duration_of", return_value=10):
            self.app.archive.recover(self.call, "mic")
        self.poll("idle")
        self.assertEqual(tray.status, "ready")

    def test_repeated_start_cannot_cover_current_microphone_warning(self):
        self.open_panel()
        self.poll("idle", action="hotkey-toggle")
        self.poll("idle", action="hotkey-toggle")
        self.write("health", "mic-missing")
        self.poll("recording", ack=True)
        self.assertFalse(self.app.capture_error)
        self.assertIn("microphone disconnected", self.panel.alert["text"])
        self.assertNotIn("Wait for OBS", self.app.last_notice)

    def repeated_stop(self, action, transition, marker, receipt):
        self.record()
        self.poll("recording", action=action)
        self.poll("recording", action=action)
        self.poll(transition, ack=True, action=action)
        self.call.with_suffix(".mkv." + marker).write_text(receipt)
        self.poll("idle")
        self.poll("idle", action="show")
        self.assertFalse(self.app.capture_error)
        self.assertEqual(self.panel.status["text"], "Ready to record")
        self.assertFalse(self.panel.alert.winfo_viewable())

    def test_repeated_save_error_expires_at_idle(self):
        self.repeated_stop("hotkey-toggle", "stopping", "ready", "OBS stopped\nmic-only\n")

    def test_repeated_discard_error_expires_at_idle(self):
        self.repeated_stop("hotkey-discard", "discarding", "discard", "CallCapture F4 discard\n")

    def test_unavailable_input_error_expires_when_device_returns(self):
        self.all_sources("app")
        self.open_panel()
        catalogue = (self.control / "obs.sources").read_text()
        for mode, missing in (("app", "apps"), ("mic", "microphones"), ("system", "output")):
            with self.subTest(missing=missing):
                self.app.dispatch("mode-" + mode)
                self.write("sources", "\n".join(line for line in catalogue.splitlines()
                                                if not line.startswith(missing + "\t")))
                self.app.next_sources = 0
                self.poll("idle", action="hotkey-toggle")
                self.assertTrue(self.app.capture_error)
                self.assertIsNone(self.rec.pending)
                self.write("sources", catalogue)
                self.app.next_sources = 0
                self.poll("idle")
                self.assertFalse(self.app.capture_error)
                self.assertEqual(self.panel.status["text"], "Ready to record")
                self.assertFalse(self.panel.primary.instate(["disabled"]))

    def test_saved_display_survives_disconnect_and_reconnect(self):
        from windows import display_work_area
        screen = SimpleNamespace(name=r"\\.\DISPLAY7", flags=0, monitor=wintypes.RECT(0, 0, 1024, 768),
                                 work=wintypes.RECT(0, 0, 1024, 700))
        displays = {"desk": screen}
        self.enterContext(patch("windows.connected_displays", return_value=displays))
        write_json(self.prefs, {"mode": "mic", "hotkeys": True, "display": "desk"})
        self.open_panel()

        def check_corner(work):
            self.root.update()
            rect = wintypes.RECT()
            self.assertTrue(user32.GetWindowRect(int(self.root.frame(), 16), ctypes.byref(rect)))
            margin = self.root.winfo_pixels("0.125i")
            self.assertEqual((rect.right, rect.bottom), (work.right - margin, work.bottom - margin))

        check_corner(screen.work)
        displays.clear()
        self.app.hide()
        self.app.dispatch("show")
        check_corner(display_work_area())
        self.app.dispatch("options")
        self.assertIn("disconnected", self.app.display_choice.get())
        self.app.save_button.invoke()
        self.assertEqual(read_json(self.prefs)["display"], "desk")
        displays["desk"] = screen
        self.app.hide()
        self.panel.show(activate=False)
        check_corner(screen.work)
        self.app.dispatch("options")
        self.assertIn("Display 7", self.app.display_choice.get())
        self.app.display_choice.current(0)
        self.app.save_button.invoke()
        check_corner(display_work_area())
        self.assertEqual(read_json(self.prefs)["display"], "")
        self.app.dispatch("options")
        self.app.display_choice.current(1)
        self.app.save_button.invoke()
        check_corner(screen.work)
        self.assertEqual(read_json(self.prefs)["display"], "desk")
        self.assertEqual(self.app.mode, "mic")
        self.register.assert_called_once()
        self.assertFalse(self.errors)

    def test_display_can_be_reverted_after_sign_in_change_fails(self):
        from tkinter import ttk
        self.open_panel()
        choices = {"": "Windows primary display", "desk": "Display 2"}
        with patch("options.display_choices", return_value=choices):
            self.app.dispatch("options")
        picker = self.app.display_choice
        sign_in = next(w for w in picker.master.winfo_children()
                       if isinstance(w, ttk.Checkbutton) and "sign in" in w["text"])
        picker.current(1)
        sign_in.invoke()
        with patch("options.set_startup", side_effect=OSError("Synthetic failure")), \
                patch("tkinter.messagebox.showerror") as error:
            self.app.save_button.invoke()
            error.assert_called_once()
        self.assertEqual(read_json(self.prefs)["display"], "desk")
        self.assertTrue(self.app.options.winfo_exists())
        picker.current(0)
        sign_in.invoke()
        self.app.save_button.invoke()
        self.assertFalse(self.app.options.winfo_exists())
        self.assertEqual(read_json(self.prefs)["display"], "")
        self.assertEqual(self.panel.display, "")
        self.assertFalse(self.errors)

    def test_recent_calls_from_keyboard_and_tray_follow_recorder_display(self):
        screen = SimpleNamespace(work=wintypes.RECT(10, 20, 1040, 720))
        self.enterContext(patch("windows.connected_displays", return_value={"desk": screen}))
        write_json(self.prefs, {"mode": "mic", "hotkeys": False, "display": "desk"})
        self.open_panel()
        self.panel.recent.focus_force()
        self.root.update()
        self.panel.recent.event_generate("<Control-h>")
        self.root.update()
        view = self.app.history
        self.assertIsNotNone(view)
        dialog = view.window

        def check_history():
            self.root.update()
            frame = wintypes.RECT()
            self.assertTrue(dialog.winfo_viewable())
            self.assertTrue(user32.GetWindowRect(int(dialog.frame(), 16), ctypes.byref(frame)))
            self.assertLessEqual(abs(frame.left + frame.right - screen.work.left - screen.work.right), 2)
            self.assertLessEqual(abs(frame.top + frame.bottom - screen.work.top - screen.work.bottom), 2)

        check_history()
        dialog.iconify()
        self.app.hide()
        self.poll("idle", action="history")
        self.assertIs(view.window, dialog)
        check_history()
        self.assertFalse(self.root.winfo_viewable())
        self.assertFalse(self.rec.pending)
        self.register.assert_not_called()
        self.assertFalse(self.errors)

    def test_history_excludes_live_file_then_shows_closed_call(self):
        # Both scans read the selection asynchronously. Keep the fake duration
        # in place through the second read and wait for its result before cleanup.
        duration = self.enterContext(patch("history.duration", return_value=10))
        self.open_panel(idle=False)
        older = self.call.with_name("Call-08-00-00.mkv")
        older.write_bytes(b"earlier interruption")
        self.poll("idle", action="hotkey-toggle")
        self.poll("recording", ack=True)

        def until(condition):
            deadline = time.monotonic() + 6
            while not condition() and time.monotonic() < deadline:
                self.root.update()
                time.sleep(.015)
            self.assertTrue(condition())
            self.assertFalse(self.errors)

        with self.call.open("wb") as stream:
            stream.write(b"in progress")
            stream.flush()
            self.app.dispatch("history")
            view = self.app.history
            until(lambda: view.selected and view.length == 10)
            self.assertEqual([call.source for call in view.calls.values()], [older])
            self.assertFalse(view.action.winfo_ismapped() and not view.action.instate(["disabled"]))
            self.poll("recording", action="save")
        duration.return_value = 11
        self.call.with_suffix(".mkv.ready").write_text("OBS stopped\nmic-only\n")
        self.poll("idle", ack=True)
        until(lambda: len(view.calls) == 2 and view.length == 11)
        states = {call.source: call.status for call in view.calls.values()}
        self.assertEqual(states, {self.call: "Queued", older: "Unconfirmed"})
        self.assertTrue(view.action.winfo_ismapped())
        self.assertFalse(view.action.instate(["disabled"]))

    def retry_stop(self, reopen):
        self.record()
        self.miss_command("hotkey-toggle")
        self.assertTrue(self.panel.alert.winfo_viewable())
        self.assertIn("recording", self.panel.alert["text"].lower())
        self.panel.primary.invoke()
        self.poll("stopping", ack=True)
        if reopen:
            self.app.dispatch("show")
        self.call.with_suffix(".mkv.ready").write_text("OBS stopped\nmic-only\n")
        self.poll("idle")
        self.worker.assert_called_once()
        if not reopen:
            self.assertEqual(self.panel.status["text"], "Recording saved")
            with patch("main.time.monotonic", return_value=self.app.confirm_until + .1):
                self.poll("idle")
        self.poll("idle", action="show")
        self.assertFalse(self.rec.interrupted or self.app.save_unconfirmed)
        self.assertEqual(self.panel.status["text"], "Ready to record")
        self.poll("idle", action="hotkey-toggle")
        self.assertEqual(self.rec.pending[0], "start")

    def test_confirmed_save_retry_clears_warning(self):
        self.retry_stop(False)

    def test_confirmed_save_retry_with_reopened_panel_allows_next_call(self):
        self.retry_stop(True)

    def test_timeout_followed_by_idle_without_a_retry_still_requires_review(self):
        self.record()
        self.miss_command("hotkey-toggle")
        self.poll("idle", action="hotkey-toggle")
        self.assertTrue(self.rec.interrupted)
        self.assertIsNone(self.rec.pending)
        self.assertIsNone(self.app.confirm_until)
        self.assertEqual(self.panel.status["text"], "Save unconfirmed")

    def test_only_successful_recovery_resolves_interruption(self):
        self.record()
        error = "error: OBS did not confirm a saved recording"
        self.poll(error, action="hotkey-toggle")
        self.assertTrue(self.rec.interrupted)
        with patch("tkinter.simpledialog.Dialog.wait_window", lambda dialog, _: dialog.cancel()):
            self.app.dispatch("review-interrupted")
        self.assertTrue(self.rec.interrupted)
        with patch("worker.duration_of", return_value=10), \
                patch("tkinter.simpledialog.Dialog.wait_window", lambda dialog, _: dialog.ok()):
            self.app.dispatch("review-interrupted")
        self.poll(error)
        self.worker.assert_called_once()
        self.assertFalse(self.rec.interrupted or self.app.save_unconfirmed or self.app.capture_error)
        self.assertNotIn("Review interrupted", self.panel.detail["text"])
        self.poll(error, action="hotkey-toggle")
        self.assertEqual(self.rec.pending[0], "start")
        self.poll("recording", ack=True)
        second = self.call.with_name("Call-10-16-00.mkv")
        second.write_bytes(b"another interruption")
        self.poll(error)
        self.assertTrue(self.rec.interrupted)
        self.assertEqual(self.app.interrupted_calls, {second})

    def recover_among_older_calls(self, older_first, *, immediate=False):
        self.open_panel(idle=False)
        old = self.call.with_name("Call-08-30-00.mkv")
        old.write_bytes(b"earlier interruption")
        if not immediate:
            self.poll("idle")
        self.poll("idle", action="hotkey-toggle")
        self.call.write_bytes(b"current interruption")
        self.poll("recording", ack=True)
        error = "error: OBS did not confirm a saved recording"
        self.poll(error)
        with patch("worker.duration_of", return_value=10):
            if older_first:
                self.app.archive.recover(old, "mic")
                self.poll(error, action="hotkey-toggle")
                self.assertTrue(self.rec.interrupted)
                self.assertIsNone(self.rec.pending)
            self.app.archive.recover(self.call, "mic")
        self.poll(error)
        self.assertFalse(self.rec.interrupted or self.app.save_unconfirmed)
        self.assertEqual(self.panel.status["text"], "Ready to record")
        self.assertEqual(list(self.app.archive.interrupted()), [] if older_first else [old])

    def test_recovering_older_call_does_not_unlock_current_interruption(self):
        self.recover_among_older_calls(True)

    def test_older_calls_do_not_keep_recovered_call_blocked(self):
        self.recover_among_older_calls(False)

    def test_start_on_first_idle_heartbeat_distinguishes_older_interruptions(self):
        self.recover_among_older_calls(False, immediate=True)

    def test_recovery_after_temporarily_unavailable_archive(self):
        self.record()
        error = "error: OBS did not confirm a saved recording"
        with patch.object(self.app.archive, "new_interruptions", side_effect=OSError("unavailable")), \
                self.assertLogs("callcapture", "WARNING"):
            self.poll(error)
        self.assertTrue(self.rec.interrupted)
        with patch("worker.duration_of", return_value=10):
            self.app.archive.recover(self.call, "mic")
        self.poll(error)
        self.assertFalse(self.rec.interrupted)
        self.assertEqual(self.panel.status["text"], "Ready to record")

    def start_check(self):
        self.open_panel()
        self.poll("idle", action="sound-check")
        self.poll("recording", ack=True, purpose="check")
        clip = self.app.check.folder / "Check-sample.mkv"
        clip.parent.mkdir()
        clip.write_bytes(b"synthetic")
        return clip

    def all_sources(self, mode):
        write_json(self.prefs, {"mode": mode, "app_id": "one.exe", "microphone_id": "default"})
        self.write("sources", "mode\tsystem\nmode\tmic\nmode\tapp\noutput\tOutput\n"
                   "microphones\tdefault\tFirst mic\nmicrophones\tsecond\tSecond mic\n"
                   "apps\tone.exe\tFirst app\napps\ttwo.exe\tSecond app")

    def rejected_choice(self, mode, field):
        from runtime import read_json

        self.all_sources(mode)
        original = read_json(self.prefs)
        clip = self.start_check()
        clip.with_suffix(".mkv.check").touch()
        with patch.object(self.app.check, "result", return_value="Both sources heard."):
            self.poll("idle", purpose="check")
        self.panel.set_expanded(True)
        box = {"mode": self.panel.mode, "mic": self.panel.microphone.box, "app": self.panel.app.box}[field]
        self.assertEqual(box.current(), 0)
        with clip.open("rb"):
            for attempt in range(2):
                box.current(1)
                box.event_generate("<<ComboboxSelected>>")
                self.assertEqual(box.current(), 0, f"stale {field} on attempt {attempt + 1}")
                self.poll("idle", purpose="check")
                self.assertIn("still open", self.app.last_notice)
        self.app.next_sources = 0
        self.poll("idle")
        self.assertEqual(box.current(), 0)
        self.assertEqual(read_json(self.prefs), original)
        self.panel.primary.invoke()
        fields = (self.control / "obs.command").read_text().splitlines()
        self.assertEqual((fields[0], fields[2], fields[3], fields[5]), ("start", "default", mode, "one.exe"))

    def test_repeated_rejected_mode_restores_actual_scope(self):
        self.rejected_choice("system", "mode")

    def test_repeated_rejected_mic_restores_actual_input(self):
        self.rejected_choice("app", "mic")

    def test_repeated_rejected_app_restores_actual_input(self):
        self.rejected_choice("app", "app")

    def test_source_change_during_call_keeps_scope_and_reports_when_to_retry(self):
        self.all_sources("app")
        self.write("levels", "-1200 -1600 app")
        self.record()
        before = self.prefs.read_bytes()
        with self.assertRaisesRegex(ValueError, "when the recorder is ready"):
            self.app.dispatch("mode-system")
        self.assertEqual(self.app.mode, "app")
        self.assertEqual(self.app.state()["mode"], "app")
        self.assertEqual(self.prefs.read_bytes(), before)
        self.assertIsNone(self.rec.pending)

    def test_source_preferences_write_failure_keeps_previous_choice(self):
        from runtime import read_json

        self.all_sources("system")
        self.open_panel()
        self.panel.set_expanded(True)
        with patch("main.write_json", side_effect=OSError("write failed")):
            self.panel.mode.current(1)
            self.panel.mode.event_generate("<<ComboboxSelected>>")
        self.assertEqual(self.app.mode, "system")
        self.assertEqual(self.panel.mode.current(), 0)
        self.assertEqual(self.app.settings, read_json(self.prefs))
        self.panel.mode.current(1)
        self.panel.mode.event_generate("<<ComboboxSelected>>")
        self.poll("idle")
        self.assertEqual(self.app.mode, "mic")
        self.assertEqual(self.panel.mode.current(), 1)
        self.assertEqual(read_json(self.prefs)["mode"], "mic")

    def test_failed_sound_check_has_discard_but_no_playback(self):
        clip = self.start_check()
        error = "error: OBS did not confirm a saved recording"
        self.poll(error, purpose="check")
        self.assertTrue(self.panel.compact_discard_check.winfo_viewable())
        self.assertTrue(self.panel.sample_action.instate(["disabled"]))
        self.assertFalse(self.rec.interrupted)
        self.poll(error, purpose="check", action="hotkey-discard")
        self.assertFalse(clip.exists())
        self.assertFalse(self.app.check.can_discard)
        self.worker.assert_not_called()

    def test_successful_sound_check_discard_retry_clears_the_error(self):
        clip = self.start_check()
        clip.with_suffix(".mkv.check").touch()
        with patch.object(self.app.check, "result", return_value="Microphone heard."):
            self.poll("idle", purpose="check")
        with clip.open("rb"):
            self.panel.compact_discard_check.invoke()
            self.poll("idle", purpose="check")
            self.assertTrue(self.panel.alert.winfo_viewable())
        self.panel.compact_discard_check.invoke()
        self.poll("idle", purpose="check")
        self.assertFalse(clip.exists())
        self.assertFalse(self.panel.alert.winfo_viewable())
        self.assertEqual(self.panel.status["text"], "Ready to record")

    def test_saving_disabled_keys_after_startup_conflict_keeps_them_off(self):
        from tkinter import ttk
        from runtime import read_json

        self.register.return_value.error = "F5 is unavailable. The panel buttons still work."
        self.open_panel()
        self.assertTrue(self.panel.alert.winfo_viewable())
        self.app.dispatch("options")
        self.assertFalse(self.app.shortcut_choice.instate(["selected"]))
        general = self.app.shortcut_choice.master
        keys = [child for frame in general.winfo_children() for child in frame.winfo_children()
                if isinstance(child, ttk.Combobox)]
        self.assertEqual(len(keys), 2)
        keys[0].set("F6")
        keys[1].set("F7")
        self.app.save_button.invoke()
        self.poll("idle")
        saved = read_json(self.prefs)
        self.assertEqual(saved["keys"], "F6,F7")
        self.assertFalse(saved["hotkeys"])
        self.assertFalse(self.panel.alert.winfo_viewable())
        self.assertIn("Enable F6 / F7", self.panel.shortcut["text"])
        self.register.assert_called_once()


if __name__ == "__main__":
    unittest.main(verbosity=2)
