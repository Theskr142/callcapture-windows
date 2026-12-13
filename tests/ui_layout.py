"""Exercise the real Tk panel at four display scales on a non-visible Windows desktop."""

import ctypes
from ctypes import wintypes
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import Mock, patch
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
    from tkinter import font, ttk
    from panel import MODES, Panel
    from options import show_options, show_guide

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

    def assert_fits(parent):
        for widget in parent.winfo_children():
            if isinstance(widget, tk.Menu) or not widget.winfo_viewable():
                continue
            x, y = widget.winfo_x(), widget.winfo_y()
            assert 0 <= x <= parent.winfo_width() + 1 - widget.winfo_width(), (widget, x, parent.winfo_width())
            if isinstance(parent, tk.Canvas) and widget.winfo_height() > parent.winfo_height():
                assert parent.master.rail.winfo_viewable()
                assert parent.yview()[1] - parent.yview()[0] < 1
            else:
                assert 0 <= y <= parent.winfo_height() + 1 - widget.winfo_height(), (widget, y, parent.winfo_height())
            assert_fits(widget)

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
            assert not panel.expanded and not panel.settings_frame.winfo_viewable()
            fake_home = Path(__file__).parent / "synthetic preferences"
            app = SimpleNamespace(home=fake_home, window=window, panel=panel, keys=("F5", "F4"),
                                  settings={}, explicit_keys=False, save_options=Mock(),
                                  recorder=SimpleNamespace(phase="idle"),
                                  archive=SimpleNamespace(recordings=fake_home.parent / "Recordings",
                                                          failed_count=0, worker=None))
            show_guide(app)
            window.update()
            assert_fits(app.guide)
            app.guide.destroy()
            with patch("options.startup_enabled", return_value=False):
                show_options(app)
            window.update()
            tabs = app.tabs
            app.shortcut_choice.invoke()
            for tab in tabs.tabs():
                tabs.select(tab)
                window.update()
                assert_fits(app.options)
            app.save_button.invoke()
            app.save_options.assert_called_once()
            assert app.save_options.call_args.args[0]["hotkeys"] is True
            assert app.save_options.call_args.args[0]["language"] == "en"
            state = dict(levels=(-12.0, -20.0), warning="", hotkeys=[], worker_pid=None,
                         elapsed=76, last_notice="", failed_count=0, modes=list(MODES),
                         apps=[{"id": "example.exe", "label": "Example Browser"}], app_id="example.exe",
                         microphones=[{"id": "default", "label": "Windows default microphone"},
                                      {"id": "usb-mic", "label": "USB microphone"},
                                      {"id": "usb-mic-2", "label": "USB microphone"}],
                         microphone_id="usb-mic", sound_check=False, can_replay_check=False,
                         can_start=True, last_heard=(0, 6))
            for phase in phases:
                for mode in MODES:
                    state.update(phase=phase, mode=mode)
                    panel.update(state)
                    panel.set_expanded(False)
                    window.update()
                    assert_corner(window)
                    assert_fits(window)
                    assert panel.clock.winfo_viewable() and panel.status.winfo_viewable()
                    assert panel.primary.winfo_viewable() and panel.settings_button.winfo_viewable()
                    assert not any(widget.winfo_viewable() for widget in (panel.mode, panel.app.box,
                                   panel.microphone.box, panel.check, panel.refresh, panel.toggle_keys))
                    for (_, graph, _), activity in zip(panel.meters, panel.activity):
                        assert graph.winfo_viewable() and activity.winfo_viewable()
                        assert graph.winfo_width() >= window.winfo_pixels("1.5i"), (scale, graph.winfo_width())
                    if phase == "idle" and mode == "app":
                        compact_size = (window.winfo_width(), window.winfo_height())
                        assert panel.source_summary.winfo_viewable() and panel.source_summary["text"]
                    panel.settings_button.invoke()
                    window.update()
                    assert panel.expanded and panel.settings_frame.winfo_viewable()
                    assert panel.settings_button.winfo_viewable() and panel.microphone.box.winfo_viewable()
                    assert_corner(window)
                    assert_fits(window)
                    if phase == "idle" and mode == "app":
                        expanded_size = (window.winfo_width(), window.winfo_height())
                        if panel.settings_view.rail.winfo_viewable():
                            panel.settings_view.view.yview_moveto(1)
                            window.update()
                            assert panel.settings_view.view.yview()[1] == 1
                            assert panel.more.winfo_rooty() < window.winfo_rooty() + window.winfo_height()
                            panel.settings_view.view.yview_moveto(0)
                        else:
                            assert compact_size[1] < expanded_size[1] / 2, (compact_size, expanded_size)
                    ready = phase == "idle" or phase.startswith("error:")
                    assert str(panel.primary["state"]) == ("normal" if ready or phase in ("recording", "save delayed")
                                                           else "disabled")
                    assert str(panel.mode["state"]) == ("readonly" if ready else "disabled")
                    assert str(panel.check["state"]) == ("normal" if ready else "disabled")
                    assert str(panel.play["state"]) == "disabled"
                    assert str(panel.refresh["state"]) == ("normal" if ready else "disabled")
                    assert panel.mode.get() == MODES[mode]
                    assert panel.app.box.winfo_viewable() == (mode == "app")
                    assert panel.microphone.box.get() == "USB microphone"
                    assert panel.clock["text"] == "01:16"
                    assert panel.meters[1][0]["text"] == {"app": "App audio", "system": "Computer audio",
                                                          "mic": "Call audio"}[mode]
                    if mode == "mic":
                        assert panel.activity[1]["text"] == "Off"
                    elif phase == "recording":
                        assert panel.activity[1]["text"] == "Heard 6s ago"
                    checks += 2
            state.update(phase="idle", mode="app", can_replay_check=True)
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

            # A ready panel shows both meters off, even if a final reading was cached.
            state.update(phase="idle", mode="app", sound_check=False, elapsed=0, can_replay_check=False,
                         levels=(-9, -3), last_heard=(0, 0))
            panel.set_expanded(False)
            panel.update(state)
            window.update()
            assert tuple(label["text"] for label in panel.activity) == ("Off", "Off")
            assert panel.clock["text"] == "00:00" and panel.status["text"] == "Ready to record"
            assert "Enable F5 / F4" in panel.shortcut["text"] and "F5" not in panel.primary["text"]
            panel.shortcut.invoke()
            assert events.pop() == "enable-shortcuts"
            panel.quick_check.invoke()
            assert events.pop() == "sound-check"
            state.update(hotkeys=["F5", "F4"])
            panel.update(state)
            assert "F5 / F4 on" in panel.shortcut["text"] and "F5" in panel.primary["text"]
            panel.shortcut.invoke()
            assert events.pop() == "options"
            panel.primary.invoke()
            assert events.pop() == "start"
            state.update(saved_seconds=754, worker_pid=42)
            panel.update(state)
            window.update()
            assert panel.status["text"] == "Recording saved" and panel.clock["text"] == "12:34"
            assert str(panel.primary["state"]) == "normal"
            assert_fits(window)
            state.update(saved_seconds=None, worker_pid=None)
            panel.update(state)
            assert all(graph.coords(fill)[2] == 0 for _, graph, fill in panel.meters)
            assert not panel.compact_discard_check.winfo_viewable()

            # Start, stop, and review a check in each view. The discard control keeps its
            # complete label at every scale and always sends the check-specific command.
            for phase in ("starting", "recording", "stopping", "idle"):
                state.update(phase=phase, sound_check=phase != "idle", can_replay_check=phase == "idle")
                panel.update(state)
                for expanded in (False, True):
                    panel.set_expanded(expanded)
                    window.update()
                    button = panel.settings_discard_check if expanded else panel.compact_discard_check
                    assert button.winfo_viewable() and str(button["state"]) == "normal", (scale, phase, expanded)
                    assert button["text"] == "Discard sound check" and not panel.discard.winfo_viewable()
                    button_font = font.Font(root=window, font=ttk.Style(window).lookup(button["style"], "font"))
                    assert button.winfo_width() > button_font.measure(button["text"]), (scale, button.winfo_width())
                    assert button.winfo_width() >= button.winfo_reqwidth() - 1, (scale, phase, expanded)
                    assert bool(panel.settings_discard_check.winfo_viewable()) == expanded
                    assert bool(panel.compact_discard_check.winfo_viewable()) != expanded
                    if not expanded and phase in ("recording", "idle"):
                        assert panel.sample_action.winfo_viewable()
                        panel.sample_action.invoke()
                        assert events.pop() == ("save" if phase == "recording" else "play-check")
                    assert_fits(window)
                    button.invoke()
                    assert events[-1] == "discard-check"
            state.update(phase="idle", sound_check=False, can_discard_check=True, can_replay_check=False)
            panel.update(state)
            window.update()
            assert panel.settings_discard_check.winfo_viewable() and str(panel.play["state"]) == "disabled"
            state.pop("can_discard_check")
            state.update(phase="recording", sound_check=True, can_replay_check=False, last_heard=(0, None))
            title, _ = panel.update(state)
            window.update()
            assert panel.expanded and panel.check.winfo_viewable(), "Recording a sound check closed Settings"
            assert "Recording sound check" in title
            assert panel.check["text"] == "Finish check"
            assert panel.activity[1]["text"] == "Not heard yet"
            assert str(panel.primary["state"]) == str(panel.play["state"]) == "disabled"
            panel.check.invoke()
            assert events[-1] == "save"

            state.update(sound_check=False, warning="The selected app closed. Save the recording.")
            panel.set_expanded(False)
            title, _ = panel.update(state)
            window.update()
            assert panel.source_summary.winfo_viewable() and "app closed" in panel.source_summary["text"].lower()
            assert "Check sources" in title and panel.detail["text"] == state["warning"]
            assert panel.alert.winfo_viewable()
            assert str(panel.primary["state"]) == "normal"
            panel.primary.invoke()
            assert events.pop() == "save"
            for levels, moving in (((-6, -90), (True, False)), ((-90, -3), (False, True))):
                state.update(levels=levels)
                panel.update(state)
                for (_, graph, fill), active in zip(panel.meters, moving):
                    assert graph.winfo_viewable()
                    length = graph.coords(fill)[2]
                    assert length > graph.winfo_width() * .8 if active else length == 0
            state.update(phase="idle", warning="", apps=[], can_start=False, can_replay_check=False)
            panel.update(state)
            panel.settings_button.invoke()
            window.update()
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
                panel.set_expanded(True)
                hide()
                window.update()
                state.update(phase="starting")
                panel.update(state)
                window.update()
                assert window.state() == "normal" and window.winfo_viewable()
                assert not panel.expanded and not panel.settings_frame.winfo_viewable()
                assert_corner(window)
                state.update(phase="idle")
                panel.update(state)
                window.update()
            panel.settings_button.invoke()
            assert panel.expanded
            window.withdraw()
            panel.show()
            window.update()
            assert not panel.expanded and not panel.settings_frame.winfo_viewable()
            print(f"{scale:.0%}: compact {compact_size}, Settings {expanded_size}")
        finally:
            window.destroy()
    print(f"{checks} layout/state checks passed.")


if __name__ == "__main__":
    main()
