"""Windows controller regressions using temporary archives and a non-visible desktop."""

import ctypes
from ctypes import wintypes
from pathlib import Path
from queue import SimpleQueue
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "app")]
from recorder import Recorder
from runtime import Archive, current_status, send_action, write_json
from main import Controller
from soundcheck import SoundCheck, check_result
from windows import Hotkeys, Instance, kernel, user32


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
        controller = Controller.__new__(Controller)
        controller.mode = "mic"
        controller.notice = self.messages.append
        rec = controller.recorder = Recorder(self.archive.home, self.archive.recordings, None, controller.notice)
        rec.control.mkdir()
        rec.bound = True
        check = controller.check = SoundCheck(self.archive.home)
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
        controller = Controller.__new__(Controller)
        controller.mode = "mic"
        controller.settings = {}
        controller.settings_path = self.archive.home / "preferences.json"
        controller.notice = self.messages.append
        rec = controller.recorder = Recorder(self.archive.home, self.archive.recordings, None, controller.notice)
        rec.phase = "idle"
        check = controller.check = SoundCheck(self.archive.home)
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
        controller.mode = "mic"
        controller.notice = self.messages.append
        controller.save_unconfirmed = False
        controller.capture_error = ""
        controller.confirm_until = None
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
            ("hotkey-toggle", "save delayed", "stop unconfirmed", False),
            ("hotkey-toggle", "save delayed", "show", False),
            ("save", "save delayed", "idle", True),
            ("discard", "discard delayed", "idle", False),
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
                controller.hide.assert_not_called()
                if should_hide:
                    self.assertIsNotNone(controller.confirm_until)
                    with patch("main.time.monotonic", return_value=controller.confirm_until + 0.01):
                        controller.settle_shortcut()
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
        controller.dispatch("hotkey-toggle")
        with patch("main.time.monotonic", return_value=deadline + 1):
            controller.settle_shortcut()
        self.assertEqual(rec.pending[0], "start")
        self.assertIsNone(controller.confirm_until)
        controller.hide.assert_not_called()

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
        user32.CreateDesktopW.argtypes = (wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.LPVOID,
                                          wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID)
        user32.CreateDesktopW.restype = wintypes.HANDLE
        user32.SetThreadDesktop.argtypes = (wintypes.HANDLE,)
        user32.CloseDesktop.argtypes = (wintypes.HANDLE,)
        desktop = user32.CreateDesktopW("CallCaptureTest" + uuid.uuid4().hex, None, None, 0, 0x1FF, None)
        self.assertTrue(desktop)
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


if __name__ == "__main__":
    unittest.main(verbosity=2)
