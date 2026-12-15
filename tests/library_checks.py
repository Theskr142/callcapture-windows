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
                              "Retry": ["failed", "ready"], "Other": ["failed", "ready"],
                              "Unexpected": ["no-audio"], "Restored": ["recycled"]}.items():
            path = self.folder / (stem + ".mkv")
            path.touch()
            for suffix in markers:
                marker = path.with_suffix(".mkv." + suffix)
                if suffix == "ready":
                    marker.write_text("OBS stopped\nmic-only\n")
                else:
                    marker.touch()
        library = self.index()
        calls = {call.label: call for call in library.search()}
        self.assertNotIn("Discard", calls)
        self.assertEqual(calls[self.name].status, "Transcript only")
        self.assertEqual(calls["Original"].status, "Original")
        self.assertEqual(calls["Keep"].status, "Audio only")
        self.assertEqual(calls["Interrupted"].status, "Unconfirmed")
        self.assertEqual(calls["Waiting"].status, "Queued")
        self.assertEqual(calls["Retry"].status, "Failed")
        self.assertEqual(calls["Unexpected"].status, "Check files")
        self.assertEqual(calls["Restored"].status, "Check files")
        self.archive.retry_one(calls["Retry"].source)
        library.scan(calls["Retry"].source)
        self.assertEqual(library.search("Retry")[0].status, "Transcribing")
        self.assertEqual(library.search("Other")[0].status, "Failed")

    def test_broken_save_information_offers_neither_retry_nor_recovery(self):
        import tkinter as tk
        import history

        generate(self.audio)
        original = self.audio.read_bytes()
        self.target.unlink()
        ready = self.audio.with_suffix(".mkv.ready")
        failed = self.audio.with_suffix(".mkv.failed")
        ready.write_text("OBS stopped\n")
        library = self.index()
        self.assertEqual(library.calls[self.key].status, "Check files")
        root = tk.Tk()
        root.withdraw()
        self.addCleanup(root.destroy)
        view = history.History(root, self.archive, Mock())
        self.addCleanup(view.close)
        view.show()

        def until(status):
            deadline = time.monotonic() + 6
            while time.monotonic() < deadline:
                root.update()
                if view.selected and view.selected.status == status and view.count["text"] == "1":
                    return
                time.sleep(.015)
            self.fail(f"Expected {status}, got {view.selected!r}")

        until("Check files")
        self.assertIn("Refresh", view.text.get("1.0", "end"))
        self.assertFalse(view.action.winfo_ismapped())
        ready.unlink()
        failed.write_text("1")
        library.scan()
        self.assertEqual(library.calls[self.key].status, "Check files")
        view.refresh()
        until("Check files")
        self.assertFalse(view.action.winfo_ismapped())
        self.assertEqual(list(self.archive.interrupted()), [])
        self.assertFalse(ready.exists())
        self.assertEqual(failed.read_text(), "1")
        ready.write_text("OBS stopped\nmic-only\n")
        view.refresh()
        until("Failed")
        self.assertTrue(view.action.winfo_ismapped())
        view.action.invoke()
        until("Queued")
        self.assertEqual(self.audio.read_bytes(), original)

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

    def test_history_filters_match_navigation_and_playback_focus(self):
        import tkinter as tk
        import history
        generate(self.audio)
        self.target.write_text(
            "Recording: Call-18-20-25.mkv\nAudio mode: Microphone + Example\n"
            "Track check: Check the audio.\n\n"
            "[00:00:01.250 to 00:00:02.400] [Mic] Delivery today?\n"
            "[00:00:03.000 to 00:00:04.000] [Call audio] Delivery Friday.\n", encoding="utf-8")
        original = self.target.read_bytes()
        root = tk.Tk()
        root.withdraw()
        self.addCleanup(root.destroy)
        view = history.History(root, self.archive, Mock())
        self.addCleanup(view.close)
        view.show()

        def wait_for(condition):
            deadline = time.monotonic() + 6
            while not condition() and time.monotonic() < deadline:
                root.update()
                time.sleep(.015)
            self.assertTrue(condition())
            root.update()

        wait_for(lambda: view.length and view.links)
        self.assertIn(history.call_date(view.selected), view.listing.item(self.key, "values")[0])
        self.assertEqual(view.text.get("1.0", "1.end"), "Track check: Check the audio.")
        self.assertEqual(view.links, {2: 1.25, 3: 3.0})
        self.assertTrue(view.text.tag_ranges("mic") and view.text.tag_ranges("call"))
        view.query.set("delivery")
        wait_for(lambda: len(view.hits) == 2)
        self.assertEqual(view.match_label["text"], "1 / 2")
        view.next_match.invoke()
        self.assertEqual(view.match_label["text"], "2 / 2")
        view.next_match.invoke()
        self.assertEqual(view.hit, 0)
        view.previous_match.invoke()
        self.assertEqual(str(view.text.tag_ranges("focus_match")[0]).split(".")[0], "3")
        view.focus_search()
        self.assertTrue(view.search_box.selection_present())
        with patch("history.Playback") as player:
            player.return_value.position = 3
            player.return_value.finished.is_set.return_value = False
            view.play_from(3)
            self.assertEqual(view.active_line, 3)
            self.assertTrue(view.text.tag_ranges("current"))
            view.toggle_key(None)
            self.assertFalse(view.text.tag_ranges("current"))
            player.return_value.stop.assert_called_once()
        view.clear.invoke()
        view.favorites_only.invoke()
        wait_for(lambda: not view.selected)
        self.assertEqual(view.empty_title["text"], "No favorites yet")
        view.show_all.invoke()
        wait_for(lambda: view.selected and view.links)
        self.assertFalse(view.favorites.get())
        self.assertFalse(view.query.get())
        self.assertEqual(self.target.read_bytes(), original)

    def test_step_through_filtered_calls_and_show_selected_file(self):
        import tkinter as tk
        import history

        text_only = self.texts / "Call-07-50-00.txt"
        text_only.write_text("second match for Café", encoding="utf-8")
        (self.texts / "Call-09-00-00.txt").write_text("unrelated call", encoding="utf-8")
        (self.texts / "Call-06-00-00.txt").write_text("third match for Café", encoding="utf-8")
        root = tk.Tk()
        root.withdraw()
        self.addCleanup(root.destroy)
        self.enterContext(patch("history.duration", return_value=5))
        reveal = self.enterContext(patch("history.show_in_folder"))
        playback = self.enterContext(patch("history.Playback"))
        view = history.History(root, self.archive, Mock())
        self.addCleanup(view.close)
        view.show()
        view.query.set("Café")

        def until(condition):
            deadline = time.monotonic() + 6
            while not condition() and time.monotonic() < deadline:
                root.update()
                time.sleep(.015)
            self.assertTrue(condition())
            root.update()

        until(lambda: len(view.calls) == 3 and view.hits)
        self.assertEqual(view.selected.key, self.key)
        self.assertTrue(view.reveal.winfo_viewable())
        view.reveal.invoke()
        reveal.assert_called_once_with(self.audio)
        for widget in (view.listing, view.text, view.search_box):
            widget.focus_force()
            root.update()
            widget.event_generate("<Alt-Down>")
            root.update()
            self.assertEqual(view.selected.transcript, text_only)
            widget.event_generate("<Alt-Up>")
            root.update()
            self.assertEqual(view.selected.key, self.key)
        view.search_box.event_generate("<Alt-Down>")
        until(lambda: view.selected.transcript == text_only and view.hits)
        self.assertEqual(view.listing.selection(), (view.selected.key,))
        self.assertEqual(view.query.get(), "Café")
        view.reveal.invoke()
        reveal.assert_called_with(text_only)
        text_only.unlink()
        view.reveal.invoke()
        self.assertEqual(reveal.call_count, 2)
        self.assertIn("Refresh", view.note["text"])
        view.focus_search()
        root.update()
        view.search_box.event_generate("<Alt-Up>")
        until(lambda: view.selected.key == self.key)
        view.search_box.event_generate("<Alt-Up>")
        root.update()
        self.assertEqual(view.selected.key, self.key)
        view.query.set("no results")
        until(lambda: view.selected is None)
        view.step_call(1)
        view.reveal_call()
        self.assertEqual(reveal.call_count, 2)
        playback.assert_not_called()

    def test_explorer_receives_the_exact_selected_file(self):
        import windows

        sample = self.folder / "Café, one & two.mkv"
        sample.touch()
        selected = []

        def inspect_selection(item, count, children, flags):
            name = ctypes.create_unicode_buffer(32768)
            self.assertTrue(ctypes.windll.shell32.SHGetPathFromIDListW(item, name))
            selected.append((Path(name.value), count, children, flags))

        # Let Windows resolve a real synthetic file. Intercept the call that opens Explorer.
        with patch.object(windows.shell, "SHOpenFolderAndSelectItems", side_effect=inspect_selection):
            windows.show_in_folder(sample)
        self.assertEqual(selected, [(sample, 0, None, 0)])

    def test_casefolded_search_highlights_original_transcript_spans(self):
        import tkinter as tk
        import history

        root = tk.Tk()
        root.withdraw()
        self.addCleanup(root.destroy)
        view = history.History(root, self.archive, Mock())
        self.addCleanup(view.close)
        self.target.write_text("[00:00:01.000 to 00:00:03.000] Straße in Köln\n"
                               "[00:00:03.000 to 00:00:04.000] 📞 STRASSE Straße\n", encoding="utf-8")
        index = self.index()
        view.show()
        view.selected = index.calls[self.key]
        for query, expected in (("STRASSE", ["Straße", "STRASSE", "Straße"]),
                                ("Straße", ["Straße", "STRASSE", "Straße"]),
                                ("KÖLN", ["Köln"]), ("in", ["in"]), ("CALIFORNIA", [])):
            with self.subTest(query=query):
                self.assertEqual(len(index.search(query)), int(bool(expected)))
                view.query.set(query)
                view.write_body(index.body(self.key))
                self.assertEqual([view.text.get(a, b) for a, b in view.hits], expected)
                if expected:
                    view.find_match(-1)
                    self.assertEqual(view.hit, len(expected) - 1)
                    self.assertEqual(view.text.get(*view.text.tag_ranges("focus_match")), expected[-1])
                    view.find_match(1)
                    self.assertEqual(view.hit, 0)

    def test_rename_follows_call_key_across_transcription_but_never_changes_another_call(self):
        import tkinter as tk
        import history

        root = tk.Tk()
        root.withdraw()
        self.addCleanup(root.destroy)
        self.target.unlink()
        self.audio.with_suffix(".mkv.ready").write_text("OBS stopped\nmic-only\n")
        index = self.index()
        index.scan(self.audio)
        view = history.History(root, self.archive, Mock())
        self.addCleanup(view.close)
        view.show()
        view.populate(index.search())
        self.assertEqual(view.selected.status, "Transcribing")

        def complete(*_):
            self.target.write_text("Ready")
            index.scan()
            view.populate(index.search())
            self.assertEqual(view.selected.status, "Complete")
            return Mock(result="Friday appointment")

        with patch("history.RenameCall", side_effect=complete):
            view.rename()
        self.assertEqual(read_metadata(self.archive.recordings.parent)[self.key]["title"], "Friday appointment")

        def change_selection(*_):
            (self.texts / "Other.txt").write_text("Another call")
            index.scan()
            view.populate(index.search("Another call"))
            return Mock(result="Wrong call")

        with patch("history.RenameCall", side_effect=change_selection):
            view.rename()
        self.assertNotEqual(view.selected.key, self.key)
        self.assertEqual(read_metadata(self.archive.recordings.parent), {self.key: {"title": "Friday appointment"}})

    def test_recovery_mode_requires_selection_and_rename_only_changes_display(self):
        import tkinter as tk
        import history
        root = tk.Tk()
        root.withdraw()
        self.addCleanup(root.destroy)
        history.configure(root)
        attempts = []

        def choose():
            dialog = next(w for w in root.winfo_children() if isinstance(w, history.RecoveryMode))
            try:
                attempts.append((dialog.confirm.instate(["disabled"]), dialog.validate()))
                dialog.mode.set(history.MODES["mic"])
                dialog.mode.event_generate("<<ComboboxSelected>>")
                dialog.confirm.invoke()
            finally:
                if dialog.winfo_exists():
                    dialog.cancel()

        root.after(150, choose)
        mode = history.RecoveryMode(root, "Test recovery")
        self.assertEqual(attempts, [(True, False)])
        self.assertEqual(mode.result, "mic")

        def rename():
            dialog = next(w for w in root.winfo_children() if isinstance(w, history.RenameCall))
            try:
                dialog.name.insert(0, "Friday appointment")
                dialog.confirm.invoke()
            finally:
                if dialog.winfo_exists():
                    dialog.cancel()
        root.after(150, rename)
        title = history.RenameCall(root, self.index().search()[0]).result
        self.assertEqual(title, "Friday appointment")
        self.assertTrue(self.audio.exists() and self.target.exists())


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
