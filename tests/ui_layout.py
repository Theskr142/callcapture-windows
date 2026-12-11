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
    from panel import MODES, Panel

    user.GetWindowRect.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.RECT))
    user.SystemParametersInfoW.argtypes = (wintypes.UINT, wintypes.UINT, wintypes.LPVOID, wintypes.UINT)
    work = wintypes.RECT()
    assert user.SystemParametersInfoW(0x30, 0, ctypes.byref(work), 0), "SPI_GETWORKAREA"

    def panel_frame(window):
        rect = wintypes.RECT()
        assert user.GetWindowRect(int(window.frame(), 16), ctypes.byref(rect))
        return rect

    def assert_corner(window):
        rect = panel_frame(window)
        margin = window.winfo_pixels("0.125i")
        assert rect.left == max(work.left, work.right - margin - (rect.right - rect.left)), (rect.left, work.right)
        assert rect.top == max(work.top, work.bottom - margin - (rect.bottom - rect.top)), (rect.top, work.bottom)

    phases = ("idle", "starting", "recording", "stopping", "discarding", "offline", "connection lost",
              "save delayed", "discard delayed", "stop unconfirmed", "error: No microphone samples")
    checks = 0
    for scale in (1.0, 1.25, 1.5, 2.0):
        window = tk.Tk()
        try:
            window.withdraw()
            window.tk.call("tk", "scaling", (96 / 72) * scale)
            events = []
            panel = Panel(window, events.append, "app", ("F5", "F4"))
            panel.show()
            window.update()
            assert_corner(window)
            state = dict(levels=(-12.0, -20.0), warning="", hotkeys=[], worker_pid=None,
                         elapsed=76, last_notice="", failed_count=0, modes=list(MODES),
                         apps=[{"id": "example.exe", "label": "Example Browser"}], app_id="example.exe",
                         microphones=[{"id": "default", "label": "Windows default microphone"},
                                      {"id": "usb-mic", "label": "USB microphone"},
                                      {"id": "usb-mic-2", "label": "USB microphone"}],
                         microphone_id="usb-mic", sound_check=False, can_replay_check=True,
                         can_start=True, last_heard=(0, 6))
            for phase in phases:
                for mode in MODES:
                    state.update(phase=phase, mode=mode)
                    panel.update(state)
                    window.update()
                    assert_corner(window)
                    ready = phase == "idle" or phase.startswith("error:")
                    assert str(panel.primary["state"]) == ("normal" if ready or phase in ("recording", "save delayed")
                                                           else "disabled")
                    assert str(panel.mode["state"]) == ("readonly" if ready else "disabled")
                    assert str(panel.check["state"]) == ("normal" if ready else "disabled")
                    assert str(panel.play["state"]) == ("normal" if ready else "disabled")
                    assert str(panel.refresh["state"]) == ("normal" if ready else "disabled")
                    assert panel.mode.get() == MODES[mode]
                    assert panel.app.box.winfo_ismapped() == (mode == "app")
                    assert panel.microphone.box.get() == "USB microphone"
                    assert panel.clock["text"] == "01:16"
                    assert panel.meters[1][0]["text"] == {"app": "App audio", "system": "Computer audio",
                                                          "mic": "Call audio"}[mode]
                    if mode == "mic":
                        assert panel.activity[1]["text"] == "Off"
                    elif phase == "recording":
                        assert panel.activity[1]["text"] == "Heard 6s ago"
                    parents = [window]
                    while parents:
                        parent = parents.pop()
                        for widget in parent.winfo_children():
                            if isinstance(widget, tk.Menu) or not widget.winfo_ismapped():
                                continue
                            x, y = widget.winfo_x(), widget.winfo_y()
                            assert x >= 0 and y >= 0, (scale, phase, widget)
                            assert x + widget.winfo_width() <= parent.winfo_width() + 1, (scale, phase, widget)
                            assert y + widget.winfo_height() <= parent.winfo_height() + 1, (scale, phase, widget)
                            parents.append(widget)
                    checks += 1
            state.update(phase="idle", mode="app")
            panel.update(state)
            panel.app.box.event_generate("<<ComboboxSelected>>")
            panel.microphone.box.current(2)
            panel.microphone.box.event_generate("<<ComboboxSelected>>")
            panel.mode.current(1)
            panel.mode.event_generate("<<ComboboxSelected>>")
            panel.refresh.invoke()
            panel.check.invoke()
            panel.play.invoke()
            assert events == ["select-app:example.exe", "select-mic:usb-mic-2", "mode-system",
                              "refresh-sources", "sound-check", "play-check"], events

            state.update(phase="recording", sound_check=True, last_heard=(0, None))
            title, _ = panel.update(state)
            assert "Recording sound check" in title
            assert panel.check["text"] == "Finish check"
            assert panel.activity[1]["text"] == "Not heard yet"
            assert str(panel.primary["state"]) == str(panel.play["state"]) == "disabled"
            panel.check.invoke()
            assert events[-1] == "save"

            state.update(sound_check=False, warning="The selected app closed. Save the recording.")
            title, _ = panel.update(state)
            assert "Check sources" in title and panel.detail["text"] == state["warning"]
            assert str(panel.primary["state"]) == "normal"
            state.update(phase="idle", warning="", apps=[], can_start=False, can_replay_check=False)
            panel.update(state)
            assert panel.app.box.get() == "Call app unavailable"
            assert str(panel.app.box["state"]) == str(panel.primary["state"]) == "disabled"
            assert str(panel.check["state"]) == str(panel.play["state"]) == "disabled"
            assert str(panel.refresh["state"]) == "normal"

            state.update(mode="mic", modes=["mic"], can_start=True)
            panel.update(state)
            assert tuple(panel.mode["values"]) == ("Microphone only",)
            # A manual move survives a content resize. Reopening or starting the next
            # recording restores the corner, including from both minimized and hidden states.
            window.geometry("+32+48")
            window.update()
            state.update(last_notice="A wrapped notice. " * 10)
            panel.update(state)
            window.update()
            moved = panel_frame(window)
            assert (moved.left, moved.top) == (32, 48), (moved.left, moved.top)
            for hide in (window.withdraw, window.iconify):
                hide()
                window.update()
                state.update(phase="starting")
                panel.update(state)
                window.update()
                assert window.state() == "normal" and window.winfo_ismapped()
                assert_corner(window)
                state.update(phase="idle")
                panel.update(state)
                window.update()
            print(f"{scale:.0%}: panel size {window.winfo_width()} x {window.winfo_height()}")
        finally:
            window.destroy()
    print(f"{checks} layout/state checks passed.")


if __name__ == "__main__":
    main()
