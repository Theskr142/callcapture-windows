"""Exercise a disposable synthetic library and Windows UI without playing sound."""

import ctypes
from ctypes import wintypes
from pathlib import Path
from threading import Event
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))

from library import Library, read_metadata, set_metadata, timestamp
from runtime import Archive


def generate(path):
    import av
    import numpy as np
    with av.open(str(path), "w", format="matroska") as media:
        streams = [media.add_stream("pcm_s16le", rate=16000) for _ in range(3)]
        for stream in streams:
            stream.layout = "mono"
        for second in range(5):
            for index, stream in enumerate(streams):
                samples = np.full((1, 16000), (second + 1) * 100 + index, dtype=np.int16)
                frame = av.AudioFrame.from_ndarray(samples, format="s16", layout="mono")
                frame.sample_rate = 16000
                frame.pts = second * 16000
                for packet in stream.encode(frame):
                    media.mux(packet)
        for stream in streams:
            for packet in stream.encode(None):
                media.mux(packet)


class LibraryTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name).resolve()
        self.archive = Archive(self.root / "app", self.root / "archive", lambda message: None)
        self.day = "2026-11-20"
        self.folder = self.archive.recordings / self.day
        self.folder.mkdir()
        self.texts = self.archive.transcripts / self.day
        self.texts.mkdir()
        self.name = "Call-18-20-25"
        self.key = f"{self.day}/{self.name}"
        self.audio = self.folder / (self.name + ".mkv")
        self.audio.touch()
        self.target = self.texts / (self.name + ".txt")
        self.target.write_text("[00:00:01.250 to 00:00:02.400] [Mic] Café 123-abc 10%\n", encoding="utf-8")

    def index(self):
        library = Library(self.archive)
        self.addCleanup(library.close)
        library.scan()
        return library

    def test_search_favorite_rename_rebuild_preserves_original(self):
        original = self.target.read_bytes()
        index = self.index()
        self.assertEqual(index.search("  CAFÉ  ")[0].when, "2026-11-20   18:20:25")
        self.assertEqual(index.search("123-ABC")[0].key, self.key)
        self.assertEqual(index.search("_"), [])
        self.assertEqual(len(index.search("%")), 1)
        self.assertEqual(index.search(favorites=True), [])
        set_metadata(self.archive.recordings.parent, self.key, favorite=True)
        set_metadata(self.archive.recordings.parent, self.key, title="First delivery")
        self.assertEqual(self.index().search("delivery", favorites=True)[0].label, "First delivery")
        self.assertEqual(self.target.read_bytes(), original)
        self.assertTrue(self.audio.exists())
        self.assertEqual(timestamp(index.body(self.key)), 1.25)
        self.assertIsNone(timestamp("[No speech detected]"))
        self.target.unlink()
        index.scan()
        self.assertFalse(index.search("123-ABC"))
        self.assertEqual(index.search()[0].status, "Unconfirmed")

    def test_retained_discarded_interrupted_and_retry_states(self):
        self.audio.unlink()
        for stem, markers in {"Keep": ["no-transcript"], "Discard": ["discard"],
                              "Waiting": ["ready"], "Interrupted": [], "Original": ["recovered"],
                              "Retry": ["failed", "ready"], "Other": ["failed", "ready"]}.items():
            path = self.folder / (stem + ".mkv")
            path.touch()
            for suffix in markers:
                path.with_suffix(".mkv." + suffix).touch()
        library = self.index()
        calls = {call.label: call for call in library.search()}
        self.assertNotIn("Discard", calls)
        self.assertEqual(calls[self.name].status, "Transcript only")
        self.assertEqual(calls["Original"].status, "Original")
        self.assertEqual(calls["Keep"].status, "Audio only")
        self.assertEqual(calls["Interrupted"].status, "Unconfirmed")
        self.assertEqual(calls["Waiting"].status, "Queued")
        self.assertEqual(calls["Retry"].status, "Failed")
        self.archive.retry_one(calls["Retry"].source)
        library.scan(calls["Retry"].source)
        self.assertEqual(library.search("Retry")[0].status, "Transcribing")
        self.assertEqual(library.search("Other")[0].status, "Failed")

    def test_invalid_and_redirected_favorites_fail_closed(self):
        from _winapi import CreateJunction
        archive = self.archive.recordings.parent
        set_metadata(archive, self.key, favorite=True)
        metadata = archive / ".callcapture"
        saved = self.root / "elsewhere"
        metadata.rename(saved)
        CreateJunction(str(saved), str(metadata))
        with self.assertRaises(ValueError):
            read_metadata(archive)
        with self.assertRaises(ValueError):
            set_metadata(archive, self.key, favorite=False)
        metadata.rmdir()
        saved.rename(metadata)
        self.assertTrue(read_metadata(archive)[self.key]["favorite"])
        (metadata / "library.json").write_text('{"invalid": 2}')
        with self.assertRaises(ValueError):
            read_metadata(archive)

    def test_mix_seek_and_stop_without_speaker_output(self):
        import numpy as np
        import playback
        generate(self.audio)
        self.assertAlmostEqual(playback.duration(self.audio), 5, places=2)
        raw = b"".join(playback.mix(self.audio, 2.25, Event()))
        samples = np.frombuffer(raw, dtype="<i2")
        self.assertEqual(len(samples), 44000)
        self.assertTrue(np.all(samples[:12000] == 300))
        self.assertTrue(np.all(samples[12000:28000] == 400))
        self.assertTrue(np.all(samples[28000:] == 500))
        with patch.object(playback, "audio") as audio:
            def open_output(handle, *args):
                handle._obj.value = 42
                return 0
            def write(handle, header, size):
                header._obj.flags |= 1
                return 0
            audio.waveOutOpen.side_effect = open_output
            audio.waveOutWrite.side_effect = write
            audio.waveOutPrepareHeader.return_value = audio.waveOutUnprepareHeader.return_value = 0
            player = playback.Playback(self.audio, 2.25)
            self.assertTrue(player.finished.wait(5))
            self.assertEqual(player.error, "")
            self.assertAlmostEqual(player.position, 5)
            self.assertEqual(audio.waveOutWrite.call_count, audio.waveOutUnprepareHeader.call_count)
            audio.waveOutWrite.side_effect = None
            audio.waveOutWrite.return_value = 0
            audio.waveOutWrite.reset_mock()
            player = playback.Playback(self.audio)
            deadline = time.monotonic() + 4
            while audio.waveOutWrite.call_count < 4 and time.monotonic() < deadline:
                time.sleep(.01)
            self.assertEqual(audio.waveOutWrite.call_count, 4)
            player.stop()
            self.assertTrue(player.finished.wait(3))
            self.assertEqual(player.error, "")
            self.assertEqual(audio.waveOutClose.call_count, 2)

    def test_window_search_play_and_reopen(self):
        import tkinter as tk
        import history
        generate(self.audio)
        root = tk.Tk()
        root.withdraw()
        self.addCleanup(root.destroy)
        guard = Mock()
        view = history.History(root, self.archive, guard)
        self.addCleanup(view.close)

        def until(condition):
            deadline = time.monotonic() + 6
            while not condition() and time.monotonic() < deadline:
                root.update()
                time.sleep(.02)
            self.assertTrue(condition())

        view.show()
        until(lambda: view.selected and view.links and view.length)
        self.assertEqual(view.links, {1: 1.25})
        view.query.set("123-abc")
        until(lambda: view.text.tag_ranges("match"))
        view.star()
        until(lambda: view.selected.favorite and view.links)
        with patch("history.Playback") as player:
            player.return_value.position = 1.25
            player.return_value.finished.is_set.return_value = False
            view.play_from(view.links[1])
            player.assert_called_once_with(self.audio, 1.25)
            guard.assert_called_once()
            view.stop_playback()
            player.return_value.stop.assert_called_once()
        view.query.set("nonexistent")
        until(lambda: view.selected is None)
        view.close()
        view.show()
        until(lambda: view.selected and view.selected.favorite)
        self.assertTrue(view.window.winfo_ismapped())


if __name__ == "__main__":
    # Only the disposable desktop owns the Tk window. Never switch the input desktop.
    user = ctypes.WinDLL("user32", use_last_error=True)
    user.CreateDesktopW.argtypes = (wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.LPVOID, wintypes.DWORD,
                                    wintypes.DWORD, wintypes.LPVOID)
    user.CreateDesktopW.restype = wintypes.HANDLE
    user.SetThreadDesktop.argtypes = (wintypes.HANDLE,)
    desktop = user.CreateDesktopW("CallLibrary" + uuid.uuid4().hex, None, None, 0, 0x1FF, None)
    if not desktop or not user.SetThreadDesktop(desktop):
        raise ctypes.WinError(ctypes.get_last_error())
    unittest.main(verbosity=2)
