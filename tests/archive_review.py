"""Closed-call recovery and retry checks using an isolated, synthetic archive."""
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
from runtime import Archive


class ReviewTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name).resolve()
        self.notice = Mock()
        self.archive = Archive(root / "home", root / "calls", self.notice)
        self.source = self.archive.recordings / "2025-01-01/Call-08-10-00.mkv"
        self.source.parent.mkdir()
        self.source.write_bytes(b"synthetic")
        self.ready = self.source.with_suffix(".mkv.ready")
        self.failed = self.source.with_suffix(".mkv.failed")
        self.target = self.archive.transcripts / self.source.parent.name / (self.source.stem + ".txt")
        self.target.parent.mkdir()

    def test_no_repeat_recovery_or_recovery_of_discard(self):
        with patch("worker.duration_of", return_value=8):
            with self.source.open("ab"), self.assertRaises(OSError):
                self.archive.recover(self.source, "mic")
            discard = self.source.with_suffix(".mkv.discard")
            discard.touch()
            with self.assertRaises(ValueError):
                self.archive.recover(self.source, "mic")
            discard.unlink()
            self.archive.recover(self.source, "mic")
            self.assertEqual(self.ready.read_text().splitlines(), ["OBS stopped", "mic-only"])
            with self.assertRaises(ValueError):
                self.archive.recover(self.source, "mic")

    def test_bad_recording_preserved_without_queueing(self):
        with self.assertRaises((OSError, ValueError)):
            self.archive.recover(self.source, "app")
        self.assertEqual(self.source.read_bytes(), b"synthetic")
        self.assertFalse(self.ready.exists())

    def test_failure_count_ignores_restored_or_removed_files(self):
        self.failed.touch()
        self.ready.write_text("OBS stopped\nmic-only\n")
        self.archive.tick(True)
        self.assertEqual(self.archive.failed_count, 1)
        self.target.touch()
        self.archive.next_scan = 0
        self.archive.tick(True)
        self.assertEqual(self.archive.failed_count, 0)
        with self.assertRaises(ValueError):
            self.archive.retry_one(self.source)
        self.target.unlink()
        self.archive.retry_one(self.source)
        self.assertFalse(self.failed.exists())
        self.failed.touch()
        self.source.unlink()
        self.assertEqual(list(self.archive.retryable()), [])

    def test_weak_track_is_visible_on_completion(self):
        self.target.write_text("Track check: little or no signal on microphone.\n")
        self.archive.job = self.source, self.target
        self.archive.worker = Mock()
        self.archive.worker.poll.return_value = 0
        self.archive.finish_worker()
        self.assertIn("microphone", self.notice.call_args.args[0])


if __name__ == "__main__":
    unittest.main()
