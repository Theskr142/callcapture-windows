"""Exercise installer and recovery windows on a disposable, non-interactive desktop."""

import ctypes
from ctypes import wintypes
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4


def setUpModule():
    user = ctypes.WinDLL("user32", use_last_error=True)
    user.CreateDesktopW.argtypes = (wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.LPVOID, wintypes.DWORD,
                                    wintypes.DWORD, wintypes.LPVOID)
    user.CreateDesktopW.restype = wintypes.HANDLE
    user.SetThreadDesktop.argtypes = (wintypes.HANDLE,)
    desktop = user.CreateDesktopW("CallCaptureSetup" + uuid4().hex, None, None, 0, 0x1FF, None)
    if not desktop or not user.SetThreadDesktop(desktop):
        raise ctypes.WinError(ctypes.get_last_error())


import tkinter as tk
from tkinter import messagebox, simpledialog, ttk

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import setup_callcapture as setup


def widgets(parent, kind):
    for child in parent.winfo_children():
        if isinstance(child, kind):
            yield child
        yield from widgets(child, kind)


def button(root, caption):
    return next(item for item in widgets(root, ttk.Button) if item["text"] == caption)


class SetupWindows(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name).resolve() / "Test installation"
        for function in ("install", "remove", "maintain", "launch_installed"):
            self.enterContext(patch.object(setup, function))
        self.error = self.enterContext(patch.object(messagebox, "showerror"))

    def screen(self, operation, exercise, scale=1, *, short=False):
        create = tk.Tk

        def new_window():
            root = create()
            root.tk.call("tk", "scaling", scale * 96 / 72)
            if short:
                root.winfo_screenheight = lambda: 768
                root.winfo_screenwidth = lambda: 1024
                root.maxsize(1024, 720)
            return root

        def inspect(root):
            try:
                root.update()
                self.assertLessEqual(root.winfo_reqheight(), 680 * scale)
                self.assertLessEqual(root.winfo_reqwidth(), 700 * scale)
                for control in widgets(root, (ttk.Button, ttk.Radiobutton, ttk.Checkbutton)):
                    self.assertTrue(control.winfo_viewable(), (control["text"], scale))
                    self.assertGreaterEqual(control.winfo_width(), control.winfo_reqwidth() - 1)
                    if isinstance(control, ttk.Button):
                        top = control.winfo_rooty() - root.winfo_rooty()
                        self.assertGreaterEqual(top, 0)
                        self.assertLessEqual(top + control.winfo_reqheight(), root.winfo_height())
                if short:
                    self.assertLessEqual(root.winfo_height(), 668)
                    scroll = next(widgets(root, tk.Canvas))
                    self.assertLess(scroll.yview()[1], 1)
                    scroll.yview_moveto(1)
                    root.update()
                    self.assertEqual(scroll.yview()[1], 1)
                exercise(root)
            finally:
                root.destroy()

        with patch.object(create, "mainloop", inspect), patch.object(tk, "Tk", new_window):
            self.assertEqual(setup.gui(self.home, operation), 0)
        self.error.assert_not_called()

    def complete(self, root, choice, expected):
        button(root, choice).invoke()
        self.assertTrue(list(widgets(root, ttk.Progressbar)) or list(widgets(root, ttk.Button)))
        deadline = time.monotonic() + 5
        while not list(widgets(root, ttk.Button)) and time.monotonic() < deadline:
            root.update()
        self.assertTrue(button(root, expected))

    def test_first_run_and_shortcut_opt_out(self):
        def exercise(root):
            setup.install.assert_not_called()
            next(widgets(root, ttk.Checkbutton)).invoke()
            self.complete(root, "Download and install", "Open CallCapture")
            self.assertEqual(setup.install.call_args.args[:3], (self.home, False, None))
            setup.launch_installed.assert_not_called()
        self.screen("install", exercise)

    def test_maintenance_and_interrupted_setup(self):
        (self.home / setup.MAINTENANCE / "previous").mkdir(parents=True)
        (self.home / setup.MARKER).touch()

        def maintenance(root):
            self.assertTrue(button(root, "Update"))
            choices = {item["text"]: item for item in widgets(root, ttk.Radiobutton)}
            self.assertEqual(set(choices), {"Update", "Repair", "Roll back"})
            choices["Repair"].invoke()
            setup.maintain.assert_not_called()
            self.complete(root, "Repair", "Open CallCapture")
            self.assertEqual(setup.maintain.call_args.args, (self.home, "repair"))
            setup.maintain.reset_mock()

        for scale in (1, 1.25, 1.5, 2):
            self.screen("install", maintenance, scale)
        self.screen("install", maintenance, 2, short=True)
        (self.home / setup.MAINTENANCE / "pending").mkdir()
        self.screen("install", lambda root: self.complete(root, "Recover installation", "Open CallCapture"))
        self.assertEqual(setup.maintain.call_args.args, (self.home, "rollback"))

    def test_removal_requires_an_explicit_click(self):
        self.screen("remove", lambda root: self.assertTrue(button(root, "Cancel")))
        setup.remove.assert_not_called()
        setup.remove.side_effect = [OSError("Close CallCapture first."), True]

        def exercise(root):
            self.complete(root, "Remove CallCapture", "Review options")
            self.assertIn("Close CallCapture", next(widgets(root, tk.Text)).get("1.0", "end"))
            button(root, "Review options").invoke()
            setup.remove.assert_called_once_with(self.home)
            self.complete(root, "Remove CallCapture", "Close")
            self.assertEqual(setup.remove.call_count, 2)
        self.screen("remove", exercise)

    def test_interrupted_recording_review(self):
        sys.path.insert(0, str(setup.BUNDLE / "app"))
        try:
            import recovery
            import theme
        finally:
            sys.path.pop(0)
        root = tk.Tk()
        root.withdraw()
        self.addCleanup(root.destroy)
        theme.configure(root)
        archive = Mock(recordings=self.home / "Recordings")
        original = archive.recordings / "2026-04-12/Call-10-30-00.mkv"
        archive.interrupted.return_value = [original, original.with_name("Call-10-45-00.mkv")]

        def select(dialog, _):
            dialog.call.current(1)
            dialog.mode.current(0)
            button(dialog, "Recover recording").invoke()

        with patch.object(simpledialog.Dialog, "wait_window", lambda dialog, _: dialog.cancel()):
            recovery.review(root, archive, "app")
        archive.recover.assert_not_called()
        with patch.object(simpledialog.Dialog, "wait_window", select):
            recovery.review(root, archive, "app")
        archive.recover.assert_called_once_with(original, "mic")


if __name__ == "__main__":
    unittest.main()
