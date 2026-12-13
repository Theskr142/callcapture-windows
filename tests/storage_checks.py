"""Mock the Bin locally. Exercise Shell only on an ephemeral GitHub-hosted runner."""

from datetime import date, timedelta
import io
import os
from pathlib import Path
import struct
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

home = Path(__file__).resolve().parents[1]
if len(sys.argv) > 1 and Path(sys.argv[1]).is_absolute():
    home = Path(sys.argv.pop(1)).resolve(strict=True)
sys.path.insert(0, str(home / "app"))

from library import metadata_path, set_metadata
import recycle
from runtime import Archive, read_json, write_json
import storage
from storage import Rules, Retention, apply, preview


class StorageTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.archive = Archive(self.root / "app", self.root / "archive", Mock())
        self.day = (date.today() - timedelta(days=120)).isoformat()
        self.name = "Call-11-12-13"
        self.key = f"{self.day}/{self.name}"
        self.audio = self.archive.recordings / self.day / (self.name + ".mkv")
        self.text = self.archive.transcripts / self.day / (self.name + ".txt")
        self.receipt = self.audio.with_suffix(".mkv.ready")
        self.bin = self.root / "mock-bin"
        self.bin.mkdir()
        self.audio.parent.mkdir()
        self.text.parent.mkdir()
        self.store(self.audio, "audio")
        self.store(self.text, f"Recording: {self.audio.name}\n[00:00:00.0 to 00:00:01.0] Hello\n")
        self.store(self.receipt, "OBS stopped\napp\nexample.exe\n")
        guard = patch("recycle._shell_recycle", side_effect=AssertionError("Real shell disabled"))
        self.shell = guard.start()
        self.addCleanup(guard.stop)
        guard = patch("storage.recycle", side_effect=self.mock_move)
        self.mover = guard.start()
        self.addCleanup(guard.stop)
        self.enterContext(patch("storage.log.warning"))

    def store(self, path, content):
        path.write_text(content, encoding="utf-8")
        os.utime(path, (time.time() - 120 * 86400,) * 2)

    def mock_move(self, path, expected):
        self.assertEqual(storage._stamp(path), expected)
        self.assertFalse((self.audio.parent / (path.stem + ".mkv.ready")).exists())
        path.rename(self.bin / path.name)

    def plan(self, audio=30, text=30):
        return preview(self.archive, Rules(audio, text))

    def apply(self, plan, allowed=lambda: True):
        return apply(self.archive, plan, range(len(plan.items)), allowed)

    def service(self, archive=None):
        service = Retention(archive or self.archive, lambda: True)
        self.addCleanup(service.close)
        return service

    def test_age_and_estimates(self):
        self.assertFalse(self.plan(0, 0).items)
        self.assertFalse(self.plan(180, 180).items)
        self.assertEqual(self.plan(90, 180).items[0].due, ("audio",))
        self.assertEqual(self.plan(0, 60).items[0].due, ("text",))
        with self.assertRaises(ValueError):
            Rules(-1, 90)
        app, audio, text, free = storage.usage(self.archive)
        self.assertEqual(app, 0)
        self.assertEqual(audio, self.audio.stat().st_size + self.receipt.stat().st_size)
        self.assertEqual(text, self.text.stat().st_size)
        self.assertGreater(free, 0)
        self.assertEqual(storage.hours(100, 128), 0)
        self.assertGreater(storage.hours(2**32, 64), storage.hours(2**32, 128))
        self.text.touch()
        self.assertFalse(self.plan().items)

    def test_do_not_requeue_after_removing_text(self):
        self.assertEqual(self.apply(self.plan(0, 30)), (1, 0))
        self.assertTrue(self.audio.exists())
        self.assertTrue(self.audio.with_suffix(".mkv.no-transcript").exists())
        self.assertFalse(self.text.exists())
        self.assertFalse(list(self.archive.pending_receipts()))
        self.assertFalse(list(self.archive.interrupted()))
        self.assertEqual(self.apply(self.plan()), (1, 0))
        self.assertFalse(self.audio.exists())

    def test_stale_discard_cannot_remove_intentional_audio_only_call(self):
        self.assertEqual(self.apply(self.plan(0, 30)), (1, 0))
        discard = self.audio.with_suffix(".mkv.discard")
        discard.write_text("CallCapture F4 discard\n", encoding="utf-8")
        with patch("runtime.delete_when_closed") as delete, patch("runtime.log.exception"):
            self.archive.process_discards()
            delete.assert_not_called()
        self.assertTrue(self.audio.exists())
        self.assertTrue(self.audio.with_suffix(".mkv.no-transcript").exists())
        self.assertTrue(discard.exists())
        self.assertFalse(self.plan().items)

    def test_audio_first_then_transcript(self):
        self.assertEqual(self.apply(self.plan(90, 0)), (1, 0))
        self.assertTrue(self.text.exists())
        self.assertFalse(self.audio.exists())
        self.assertEqual(self.apply(self.plan()), (1, 0))
        self.assertTrue(self.audio.with_suffix(".mkv.recycled").exists())
        self.assertFalse(self.plan().items)

    def test_both_and_subset(self):
        for path in (self.audio, self.text, self.receipt):
            self.store(path.with_name(path.name.replace("11-12-13", "11-12-14")),
                       path.read_text().replace("11-12-13", "11-12-14"))
        plan = self.plan()
        self.assertEqual(len(plan.items), 2)
        self.assertEqual(apply(self.archive, plan, [1], lambda: True), (2, 0))
        self.assertTrue(self.audio.exists())
        self.assertTrue(self.text.exists())
        self.assertEqual(self.apply(plan), (2, 2))

    def test_changed_missing_or_unconfirmed(self):
        plan = self.plan()
        for path in (self.receipt, self.text, self.audio):
            backup = path.with_name("hold")
            path.rename(backup)
            self.assertFalse(self.plan().items)
            self.assertEqual(self.apply(plan), (0, 2))
            backup.rename(path)
        self.store(self.audio, "updated")
        self.assertEqual(self.apply(plan), (0, 2))
        self.store(self.receipt, "Unknown completion state")
        self.assertFalse(self.plan().items)
        self.mover.assert_not_called()

    def test_activity_flags_and_review(self):
        plan = self.plan()
        self.archive.job = self.audio, self.text
        self.assertFalse(self.plan().items)
        self.archive.job = None
        self.assertEqual(self.apply(plan, lambda: False), (0, 2))
        for flag in [self.audio.with_suffix(".mkv." + reason)
                     for reason in ("failed", "discard", "recovered", "no-audio", "no-transcript")] + [
                         self.text.with_suffix(".txt.lock"), self.text.with_suffix(".txt.partial"),
                         self.text.with_suffix(".txt.x1yz2a3b.partial")]:
            flag.touch()
            self.assertFalse(self.plan().items)
            self.assertEqual(self.apply(plan), (0, 2))
            flag.unlink()
        for warning in ("Track check: no audio", "[No speech detected]", "Other document", "Truncated"):
            self.store(self.text, (f"Recording: {self.audio.name}\n" if warning != "Other document" else "") + warning)
            self.assertFalse(self.plan().items)
        self.mover.assert_not_called()

    def test_favorite_after_preview_or_unreadable_metadata(self):
        plan = self.plan()
        root = self.archive.recordings.parent
        set_metadata(root, self.key, favorite=True)
        self.assertFalse(self.plan().items)
        self.assertEqual(self.apply(plan), (0, 2))
        metadata_path(root).write_text("invalid")
        with self.assertRaises(ValueError):
            self.plan()
        self.assertEqual(self.apply(plan), (0, 2))
        self.mover.assert_not_called()

    def test_linked_files_and_redirect(self):
        plan = self.plan()
        os.link(self.audio, self.root / "alias")
        self.assertFalse(self.plan().items)
        (self.root / "alias").unlink()
        original = storage._stat

        def redirected(path):
            if path == self.text.parent:
                raise ValueError("reparse point")
            return original(path)

        with patch("storage._stat", side_effect=redirected):
            self.assertFalse(self.plan().items)
            self.assertEqual(self.apply(plan), (0, 2))
        self.mover.assert_not_called()

    def test_failure_and_partial_move(self):
        def fail_text(path, expected):
            if path == self.text:
                raise OSError("Bin disabled")
            self.mock_move(path, expected)
        self.mover.side_effect = fail_text
        self.assertEqual(self.apply(self.plan(0, 90)), (0, 1))
        self.assertTrue(self.receipt.exists())
        self.assertTrue(self.text.exists())
        self.assertEqual(self.apply(self.plan()), (1, 1))
        self.assertTrue(self.audio.with_suffix(".mkv.no-audio").exists())
        self.assertTrue(self.text.exists())
        self.assertEqual(self.plan().items[0].due, ("text",))

    def test_no_bin_or_unverified_move_restores_original(self):
        def shell_failure(path):
            raise OSError("Not supported")
        # A shell provider that removes the name without a restore record
        # cannot cause data loss. Only the temporary fixture is unlinked.
        for shell in (shell_failure, lambda path: path.unlink(),
                      lambda path: path.rename(self.bin / path.name)):
            self.shell.side_effect = shell
            with self.assertRaises(OSError):
                recycle.recycle(self.audio, storage._stamp(self.audio))
            self.assertEqual(self.audio.read_text(), "audio")
            self.assertFalse(list(self.audio.parent.glob("*.hold")))
        self.assertEqual(self.shell.call_count, 3)

    def test_bin_record_must_name_original(self):
        data = struct.pack("<QQQI", 2, self.audio.stat().st_size, 0, len(str(self.audio)) + 1)
        entry = Mock()
        entry.name = "$Rfixture.mkv"
        entry.parts = ("C:\\", "$Recycle.Bin", "synthetic", entry.name)
        entry.samefile.return_value = True
        with patch("recycle._links", return_value=[entry]):
            for path, accepted in ((self.audio, True), (self.text, False)):
                entry.with_name.return_value.open.return_value = io.BytesIO(data + (str(path) + "\0").encode("utf-16-le"))
                self.assertEqual(recycle._confirmed(self.audio, self.audio), accepted)

    def test_default_off_scoped_opt_in_and_disable(self):
        retention = self.service()
        retention.next_run = 0
        retention.tick()
        self.assertIsNone(retention.pending)
        self.assertFalse(retention.path.exists())
        retention.enable(self.plan(30, 0))
        self.assertEqual(self.service().policy.rules, Rules(30, 0))
        other = Archive(self.archive.home, self.root / "other", Mock())
        self.assertIsNone(self.service(other).policy)
        retention.disable()
        self.assertIsNone(self.service().policy)
        self.mover.assert_not_called()

    def test_opt_in_initializes_and_requires_valid_favorites(self):
        service = self.service()
        path = metadata_path(self.archive.recordings.parent)
        plan = self.plan()
        lock = storage.Instance(path)
        try:
            with self.assertRaises(ValueError):
                service.enable(plan)
        finally:
            lock.close()
        self.assertFalse(path.exists())
        self.assertFalse(service.path.exists())
        service.enable(plan)
        self.assertEqual(read_json(path), {})
        path.unlink()
        with self.assertRaises(ValueError):
            service._automatic(service.policy)
        self.assertFalse(path.exists())
        path.write_text("invalid", encoding="utf-8")
        with self.assertRaises(ValueError):
            service._automatic(service.policy)
        with self.assertRaises(ValueError):
            service.enable(plan)
        self.assertEqual(path.read_text(), "invalid")
        self.mover.assert_not_called()

    def test_lost_library_stops_automatic_cleanup_between_files(self):
        service = self.service()
        service.enable(self.plan())
        path = metadata_path(self.archive.recordings.parent)

        def lose_metadata(source, expected):
            self.mock_move(source, expected)
            path.unlink()

        self.mover.side_effect = lose_metadata
        self.assertEqual(service._automatic(service.policy), (1, 1))
        self.assertTrue(self.text.exists())
        self.mover.assert_called_once()

    def test_failed_disable_does_not_report_off(self):
        service = self.service()
        service.enable(self.plan())
        policy = service.policy
        with patch("storage.write_json", side_effect=PermissionError("read only")):
            with self.assertRaises(PermissionError):
                service.disable()
        self.assertIs(service.policy, policy)
        self.assertEqual(self.service().policy, policy)

    def test_automatic_idle_only_and_stale_policy(self):
        service = self.service()
        service.enable(self.plan())
        service.next_run = 0
        self.archive.worker = object()
        service.tick()
        self.assertIsNone(service.pending)
        self.archive.worker = None
        service.dashboard = True
        service.tick()
        self.assertIsNone(service.pending)
        service.dashboard = None
        saved = read_json(service.path)
        write_json(service.path, {"automatic": False})
        with self.assertRaises(ValueError):
            service._automatic(service.policy)
        write_json(service.path, saved)
        service.tick()
        self.assertEqual(service.pending.result(timeout=5), (2, 0))
        service.tick()
        self.assertIsNone(service.pending)
        self.archive.notice.assert_called_once()

    def dashboard(self, settings=None):
        import tkinter as tk
        from storage_ui import show_storage
        service = self.service()
        root = tk.Tk()
        root.withdraw()
        self.addCleanup(root.destroy)
        with patch.object(tk.Toplevel, "deiconify"):
            dashboard = show_storage(root, service, settings=settings)
        self.addCleanup(lambda: dashboard.close() if service.dashboard else None)

        def complete():
            deadline = time.monotonic() + 5
            while dashboard.task and time.monotonic() < deadline:
                root.update()
            self.assertIsNone(dashboard.task)
            root.update()

        complete()
        return dashboard, complete

    def test_overview_measures_all_categories_and_opens_recording_preferences(self):
        settings = Mock()
        dashboard, complete = self.dashboard(settings)
        self.assertEqual(dashboard.tabs.index("current"), 0)
        self.assertEqual(dashboard.path.get(), str(self.archive.recordings.parent))
        self.assertTrue(dashboard.path.instate(["readonly"]))
        self.assertEqual(dashboard.policy["text"], "Daily cleanup is off")
        with patch("storage_ui.usage", return_value=(2**20, 3 * 2**20, 0, 2**30)):
            dashboard.reload.invoke()
            complete()
        self.assertEqual([w["text"] for w in dashboard.values], ["1.0 MiB", "3.0 MiB", "0 B"])
        self.assertIn("4.0 MiB", dashboard.total["text"])
        self.assertEqual(dashboard.free["text"], "1.0 GiB")
        self.assertIn("hours", dashboard.estimate["text"])
        self.assertAlmostEqual(float(dashboard.bars[1].place_info()["relwidth"]), .75)
        dashboard.measure((0, 0, 0, 0))
        self.assertTrue(all(not bar.place_info() for bar in dashboard.bars))
        self.assertEqual(dashboard.estimate["text"], "Low space")
        dashboard.settings.invoke()
        settings.assert_called_once_with()
        self.assertIsNone(dashboard.service.dashboard)
        self.assertFalse(dashboard.service.path.exists())
        self.mover.assert_not_called()

    def test_cleanup_change_in_rule_invalidates_preview_and_selection(self):
        dashboard, complete = self.dashboard()
        dashboard.tabs.select(1)
        self.assertTrue(dashboard.scan.instate(["disabled"]))
        dashboard.choices[1].current(1)
        dashboard.choices[1].event_generate("<<ComboboxSelected>>")
        dashboard.scan.invoke()
        complete()
        self.assertEqual(dashboard.tree.set("0", "files"), "Transcript")
        dashboard.select_all()
        complete()
        self.assertIn("1 of 1 selected", dashboard.status["text"])
        dashboard.choices[1].current(4)
        dashboard.choices[1].event_generate("<<ComboboxSelected>>")
        complete()
        self.assertFalse(dashboard.tree.get_children())
        self.assertIsNone(dashboard.plan)
        self.assertTrue(dashboard.move.instate(["disabled"]))
        self.assertTrue(dashboard.automatic.instate(["disabled"]))
        dashboard.scan.invoke()
        complete()
        self.assertIn("No files match", dashboard.hint["text"])
        self.mover.assert_not_called()

    def test_dashboard_requires_preview_and_confirmation(self):
        dashboard, complete = self.dashboard()
        service = dashboard.service
        dashboard.tabs.select(1)
        self.assertTrue(dashboard.automatic.instate(["disabled"]))
        dashboard.choices[0].current(1)
        dashboard.scan_now()
        complete()
        self.assertFalse(dashboard.tree.selection())
        self.assertTrue(dashboard.move.instate(["disabled"]))
        dashboard.select_all()
        complete()
        self.assertFalse(dashboard.move.instate(["disabled"]))
        with patch("storage_ui.messagebox.askyesno", return_value=False) as ask:
            dashboard.toggle()
            self.assertIn("including unselected rows", ask.call_args.args[1])
            dashboard.manual()
            self.assertIn("1 selected call", ask.call_args.args[1])
            self.assertTrue(all(call.kwargs["default"] == "no" for call in ask.call_args_list))
        self.mover.assert_not_called()
        self.assertIsNone(service.policy)
        with patch("storage_ui.messagebox.askyesno", return_value=True):
            dashboard.toggle()
            self.assertEqual(service.policy.rules, Rules(30, 0))
            self.assertEqual(dashboard.policy["text"], "Daily cleanup is on")
            self.assertIn("30 days", dashboard.schedule["text"])
            self.assertIn("Keep forever", dashboard.schedule["text"])
            dashboard.toggle()
            self.assertIsNone(service.policy)
            self.assertEqual(dashboard.policy["text"], "Daily cleanup is off")
            dashboard.manual()
            complete()
        self.mover.assert_called_once()
        self.assertTrue(self.text.exists())


@unittest.skipUnless(os.getenv("GITHUB_ACTIONS") == "true" and os.getenv("RUNNER_ENVIRONMENT") == "github-hosted",
                     "Live Recycle Bin acceptance requires an ephemeral GitHub-hosted Windows runner.")
class HostedShellTests(unittest.TestCase):
    def test_real_bin_contains_synthetic_payload_and_restore_record(self):
        with tempfile.TemporaryDirectory(prefix="CallCapture-bin-", dir=os.environ["RUNNER_TEMP"]) as folder:
            path = Path(folder).resolve() / "Call-11-12-13.txt"
            payload = b"CallCapture synthetic Bin acceptance " + os.urandom(32)
            path.write_bytes(payload)
            checked = []
            confirm = recycle._confirmed

            def verify(safety, original):
                self.assertEqual(original, path)
                self.assertTrue(confirm(safety, path), "No matching Windows restore record")
                names = [name for name in recycle._links(safety) if name != safety]
                self.assertEqual(len(names), 1)
                checked.append(names[0])
                return True

            with patch("recycle._confirmed", side_effect=verify):
                recycle.recycle(path, storage._stamp(path))
            self.assertFalse(path.exists())
            self.assertEqual(list(path.parent.iterdir()), [])
            self.assertEqual(len(checked), 1)
            self.assertEqual(checked[0].read_bytes(), payload)
            print("Windows Recycle Bin verified: unique payload intact and restore record matched the source.")


if __name__ == "__main__":
    unittest.main()
