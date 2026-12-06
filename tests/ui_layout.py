"""Exercise the real Tk panel at four display scales on a non-visible Windows desktop."""

import ctypes
from ctypes import wintypes
from pathlib import Path
import sys
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))


def main():
    user = ctypes.WinDLL("user32", use_last_error=True)
    user.CreateDesktopW.argtypes = (wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.LPVOID, wintypes.DWORD,
                                    wintypes.DWORD, wintypes.LPVOID)
    user.CreateDesktopW.restype = wintypes.HANDLE
    user.SetThreadDesktop.argtypes = (wintypes.HANDLE,)
    desktop = user.CreateDesktopW("CallCaptureLayout" + uuid.uuid4().hex, None, None, 0, 0x1FF, None)
    if not desktop or not user.SetThreadDesktop(desktop):
        raise ctypes.WinError(ctypes.get_last_error())
    import tkinter as tk
    from panel import Panel

    phases = ("idle", "starting", "recording", "stopping", "discarding", "offline", "connection lost",
              "save delayed", "discard delayed", "stop unconfirmed", "error: No microphone samples")
    checks = 0
    for scale in (1.0, 1.25, 1.5, 2.0):
        window = tk.Tk()
        try:
            window.tk.call("tk", "scaling", (96 / 72) * scale)
            panel = Panel(window, lambda action: None, "browser", ("F5", "F4"))
            for phase in phases:
                for mode in ("browser", "mic"):
                    state = dict(phase=phase, mode=mode, levels=(-12.0, -20.0 if mode == "browser" else None),
                                 warning="", hotkeys=[], worker_pid=None, elapsed=76, last_notice="", failed_count=0)
                    panel.update(state)
                    window.update()
                    assert str(panel.primary["state"]) == ("normal" if phase in ("idle", "recording", "save delayed")
                                                           or phase.startswith("error:") else "disabled")
                    assert str(panel.mode["state"]) == ("readonly" if phase == "idle" or phase.startswith("error:")
                                                        else "disabled")
                    assert panel.clock["text"] == "01:16"
                    assert panel.meters[1][0]["text"] == ("Firefox" if mode == "browser" else "Firefox off")
                    parents = [window]
                    while parents:
                        parent = parents.pop()
                        for widget in parent.winfo_children():
                            if isinstance(widget, tk.Menu):
                                continue
                            x, y = widget.winfo_x(), widget.winfo_y()
                            assert x >= 0 and y >= 0, (scale, phase, widget)
                            assert x + widget.winfo_width() <= parent.winfo_width() + 1, (scale, phase, widget)
                            assert y + widget.winfo_height() <= parent.winfo_height() + 1, (scale, phase, widget)
                            parents.append(widget)
                    checks += 1
            print(f"{scale:.0%}: panel size {window.winfo_width()} x {window.winfo_height()}")
        finally:
            window.destroy()
    print(f"{checks} layout/state checks passed.")


if __name__ == "__main__":
    main()
