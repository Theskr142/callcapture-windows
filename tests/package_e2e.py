"""Run the installed Windows package on an invisible, isolated Windows desktop.

Run with the installed venv's python.exe. The scratch folder must be new. The
harness never switches the input desktop and sends no physical keystrokes.
"""

import argparse
import ctypes as c
from ctypes import wintypes as w
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import uuid
from unittest.mock import patch

from audio_check import CUES, generate, match, samples_from_wav, verify


k = c.WinDLL("kernel32", use_last_error=True)
u = c.WinDLL("user32", use_last_error=True)


class Startup(c.Structure):
    _fields_ = [("cb", w.DWORD), ("reserved", w.LPWSTR), ("desktop", w.LPWSTR), ("title", w.LPWSTR),
                ("x", w.DWORD), ("y", w.DWORD), ("size_x", w.DWORD), ("size_y", w.DWORD),
                ("count_x", w.DWORD), ("count_y", w.DWORD), ("fill", w.DWORD), ("flags", w.DWORD),
                ("show", w.WORD), ("reserved_count", w.WORD), ("reserved_bytes", c.c_void_p),
                ("stdin", w.HANDLE), ("stdout", w.HANDLE), ("stderr", w.HANDLE)]


class ProcessInfo(c.Structure):
    _fields_ = [("process", w.HANDLE), ("thread", w.HANDLE), ("pid", w.DWORD), ("tid", w.DWORD)]


class ThreadEntry(c.Structure):
    _fields_ = [("size", w.DWORD), ("usage", w.DWORD), ("tid", w.DWORD), ("pid", w.DWORD),
                ("priority", w.LONG), ("delta", w.LONG), ("flags", w.DWORD)]


class BasicLimit(c.Structure):
    _fields_ = [("process_time", c.c_int64), ("job_time", c.c_int64), ("flags", w.DWORD),
                ("min_set", c.c_size_t), ("max_set", c.c_size_t), ("active", w.DWORD),
                ("affinity", c.c_size_t), ("priority", w.DWORD), ("scheduling", w.DWORD)]


class ExtendedLimit(c.Structure):
    _fields_ = [("basic", BasicLimit), ("io", c.c_uint64 * 6), ("process", c.c_size_t),
                ("job", c.c_size_t), ("peak_process", c.c_size_t), ("peak_job", c.c_size_t)]


class JobAccounting(c.Structure):
    _fields_ = [("times", c.c_int64 * 4), ("page_faults", w.DWORD), ("total", w.DWORD),
                ("active", w.DWORD), ("terminated", w.DWORD)]


def api(lib, name, result, *args):
    fn = getattr(lib, name)
    fn.restype = result
    fn.argtypes = args
    return fn


create_desktop = api(u, "CreateDesktopW", w.HANDLE, w.LPCWSTR, w.LPCWSTR, c.c_void_p,
                     w.DWORD, w.DWORD, c.c_void_p)
close_desktop = api(u, "CloseDesktop", w.BOOL, w.HANDLE)
create_job = api(k, "CreateJobObjectW", w.HANDLE, c.c_void_p, w.LPCWSTR)
set_job = api(k, "SetInformationJobObject", w.BOOL, w.HANDLE, c.c_int, c.c_void_p, w.DWORD)
query_job = api(k, "QueryInformationJobObject", w.BOOL, w.HANDLE, c.c_int, c.c_void_p, w.DWORD, c.c_void_p)
assign = api(k, "AssignProcessToJobObject", w.BOOL, w.HANDLE, w.HANDLE)
in_job = api(k, "IsProcessInJob", w.BOOL, w.HANDLE, w.HANDLE, c.POINTER(w.BOOL))
terminate_job = api(k, "TerminateJobObject", w.BOOL, w.HANDLE, w.UINT)
terminate_process = api(k, "TerminateProcess", w.BOOL, w.HANDLE, w.UINT)
close = api(k, "CloseHandle", w.BOOL, w.HANDLE)
open_file = api(k, "CreateFileW", w.HANDLE, w.LPCWSTR, w.DWORD, w.DWORD,
                c.c_void_p, w.DWORD, w.DWORD, w.HANDLE)
resume = api(k, "ResumeThread", w.DWORD, w.HANDLE)
wait = api(k, "WaitForSingleObject", w.DWORD, w.HANDLE, w.DWORD)
open_process = api(k, "OpenProcess", w.HANDLE, w.DWORD, w.BOOL, w.DWORD)
get_process_times = api(k, "GetProcessTimes", w.BOOL, w.HANDLE, *(c.POINTER(w.FILETIME),) * 4)
create_process = api(k, "CreateProcessW", w.BOOL, w.LPCWSTR, w.LPWSTR, c.c_void_p, c.c_void_p,
                     w.BOOL, w.DWORD, c.c_void_p, w.LPCWSTR, c.POINTER(Startup), c.POINTER(ProcessInfo))
snapshot = api(k, "CreateToolhelp32Snapshot", w.HANDLE, w.DWORD, w.DWORD)
thread_first = api(k, "Thread32First", w.BOOL, w.HANDLE, c.POINTER(ThreadEntry))
thread_next = api(k, "Thread32Next", w.BOOL, w.HANDLE, c.POINTER(ThreadEntry))
post_thread = api(u, "PostThreadMessageW", w.BOOL, w.DWORD, w.UINT, w.WPARAM, w.LPARAM)
post_window = api(u, "PostMessageW", w.BOOL, w.HWND, w.UINT, w.WPARAM, w.LPARAM)
send_window = api(u, "SendMessageW", w.LPARAM, w.HWND, w.UINT, w.WPARAM, w.LPARAM)
window_pid = api(u, "GetWindowThreadProcessId", w.DWORD, w.HWND, c.POINTER(w.DWORD))
title = api(u, "GetWindowTextW", c.c_int, w.HWND, w.LPWSTR, c.c_int)
callback = c.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)
enum_windows = api(u, "EnumDesktopWindows", w.BOOL, w.HANDLE, callback, w.LPARAM)
is_visible = api(u, "IsWindowVisible", w.BOOL, w.HWND)
is_minimized = api(u, "IsIconic", w.BOOL, w.HWND)
get_client_rect = api(u, "GetClientRect", w.BOOL, w.HWND, c.POINTER(w.RECT))


def checked(value):
    if not value:
        raise c.WinError(c.get_last_error())
    return value


def until(fn, condition, timeout=30):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        result = fn()
        if result:
            return result
        time.sleep(.04)
    raise AssertionError("Timeout waiting for " + condition)


def assert_window_icons(hwnd):
    # Read the actual small and large images returned by the installed window.
    # A generic Python or Tk icon also has a valid handle, so sample the mint badge.
    class IconInfo(c.Structure):
        _fields_ = [("icon", w.BOOL), ("x", w.DWORD), ("y", w.DWORD),
                    ("mask", w.HBITMAP), ("color", w.HBITMAP)]

    gdi = c.WinDLL("gdi32", use_last_error=True)
    get_info = api(u, "GetIconInfo", w.BOOL, w.HICON, c.POINTER(IconInfo))
    create_dc = api(gdi, "CreateCompatibleDC", w.HDC, w.HDC)
    select = api(gdi, "SelectObject", w.HANDLE, w.HDC, w.HANDLE)
    get_pixel = api(gdi, "GetPixel", w.DWORD, w.HDC, c.c_int, c.c_int)
    delete_object = api(gdi, "DeleteObject", w.BOOL, w.HANDLE)
    delete_dc = api(gdi, "DeleteDC", w.BOOL, w.HDC)
    for size in (0, 1):  # WM_GETICON ICON_SMALL and ICON_BIG
        handle = checked(send_window(hwnd, 0x7F, size, 0))
        info = IconInfo()
        checked(get_info(handle, c.byref(info)))
        dc = checked(create_dc(None))
        try:
            checked(select(dc, info.color))
            # Windows places an icon's hotspot at its center. Sample the fill
            # one quarter across the entire bitmap, above the waveform glyph.
            color = get_pixel(dc, info.x // 2, info.y // 2)
            rgb = tuple((color >> shift) & 255 for shift in (0, 8, 16))
            assert all(abs(a - b) < 30 for a, b in zip(rgb, (102, 230, 193))), (size, rgb)
        finally:
            delete_dc(dc)
            delete_object(info.color)
            delete_object(info.mask)


def assert_taskbar_group(hwnd, home):
    # Read the properties Explorer sees from outside the packaged process.
    # Long fixture paths can exceed the optional shell relaunch command's limit.
    sys.path.insert(0, str(home / "app"))
    try:
        import windows
    finally:
        sys.path.pop(0)
    expected = {"ID": "CallCapture.Windows.Recorder", "RelaunchDisplayNameResource": "CallCapture for Windows",
                "RelaunchIconResource": str(home / "app/CallCapture.ico") + ",0"}
    with windows._shell_apartment():
        store = windows.PropertyStore()
        windows.shell.SHGetPropertyStoreForWindow(hwnd, windows.PROPERTY_STORE_ID, c.byref(store))
        read = c.WINFUNCTYPE(c.HRESULT, windows.PropertyStore, c.POINTER(windows.PropertyKey),
                             c.POINTER(windows.StringProperty))(store.contents[5])
        release = c.WINFUNCTYPE(w.ULONG, windows.PropertyStore)(store.contents[2])
        try:
            for name, text in expected.items():
                key = windows.PropertyKey()
                windows.property_key("System.AppUserModel." + name, c.byref(key))
                value = windows.StringProperty()
                read(store, c.byref(key), c.byref(value))
                try:
                    assert value.type == 31 and value.value == text, (name, value.type, value.value)
                finally:
                    c.OleDLL("ole32").PropVariantClear(c.byref(value))
        finally:
            release(store)


class InstalledPanel:
    def __init__(self, home, scratch, desktop_name, desktop, hotkeys=("F5", "F4")):
        self.home, self.scratch = home, scratch
        self.desktop_name, self.desktop = desktop_name, desktop
        self.hotkeys = hotkeys
        self.job = self.proc = self.app_handle = None
        self.pid = None
        self.instance = None
        self.hwnd = None

    def start(self, *, fixtures=True):
        pythonw = self.home / "venv/Scripts/pythonw.exe"
        self.job = checked(create_job(None, None))
        limits = ExtendedLimit()
        limits.basic.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        checked(set_job(self.job, 9, c.byref(limits), c.sizeof(limits)))
        args = [str(pythonw), str(self.home / "app/main.py"), "--home", str(self.home),
                "--data", str(self.scratch / "archive"), "--hotkeys", ",".join(self.hotkeys)]
        if fixtures:
            args += ["--fixture-mic", str(self.scratch / "media/microphone.wav"),
                     "--fixture-call", str(self.scratch / "media/call.wav")]
        cmd = c.create_unicode_buffer(subprocess.list2cmdline(args))
        si = Startup(cb=c.sizeof(Startup), desktop=self.desktop_name)
        pi = ProcessInfo()
        checked(create_process(str(pythonw), cmd, None, None, False, 0x4, None,
                               str(self.home), c.byref(si), c.byref(pi)))
        self.proc = pi.process
        try:
            if not assign(self.job, self.proc):
                error = c.WinError(c.get_last_error())
                checked(terminate_process(self.proc, 10))
                raise error
            if resume(pi.thread) == 0xffffffff:
                raise c.WinError(c.get_last_error())
        finally:
            close(pi.thread)
        self.instance = self.pid = None
        def own_ready():
            state = self.status()
            if state.get("phase") == "offline" and state.get("last_notice"):
                raise RuntimeError("Installed recorder reported: " + state["last_notice"])
            if state.get("phase") != "idle":
                return False
            handle = open_process(0x101000, False, state["pid"])
            if not handle:
                return False
            owned = w.BOOL()
            try:
                checked(in_job(handle, self.job, c.byref(owned)))
                if owned:
                    self.app_handle, self.pid, self.instance = handle, state["pid"], state["instance"]
                    return state
            finally:
                if not owned:
                    close(handle)
            return False
        state = until(own_ready, "fresh installed panel and dedicated OBS", 65)
        assert state["hotkeys"] == list(self.hotkeys) and state["panel_visible"], state
        self.hwnd = until(self.window, "the installed status window on the private desktop")
        self.compact_height = self.panel_height(self.hwnd)
        assert_window_icons(self.hwnd)
        assert_taskbar_group(self.hwnd, self.home)
        print(f"PASS installed panel and dedicated OBS ready; {'/'.join(self.hotkeys)} registered on private desktop;",
              f"tray_visible={state['tray_visible']}", flush=True)

    def window(self):
        match = []
        @callback
        def inspect(hwnd, unused):
            pid = w.DWORD()
            window_pid(hwnd, c.byref(pid))
            if pid.value == self.pid:
                name = c.create_unicode_buffer(300)
                title(hwnd, name, len(name))
                if name.value == "CallCapture for Windows":
                    match.append(hwnd)
            return True
        enum_windows(self.desktop, inspect, 0)
        return match[0] if match else None

    def status(self):
        if self.proc and wait(self.proc, 0) == 0:
            raise RuntimeError("The test's controller exited unexpectedly. Check its application.log.")
        try:
            info = json.loads((self.home / "ui-status.json").read_text("utf-8"))
            if time.time() - info.get("heartbeat", 0) > 5 or (self.instance and info.get("instance") != self.instance):
                return {}
            return info
        except (OSError, ValueError):
            return {}

    def action(self, name):
        result = subprocess.run([str(self.home / "venv/Scripts/python.exe"), str(self.home / "app/main.py"),
                                 "--home", str(self.home), "--action", name], cwd=self.home,
                                capture_output=True, text=True, timeout=15, creationflags=subprocess.CREATE_NO_WINDOW)
        if result.returncode:
            raise RuntimeError(name + ": " + result.stderr)
        return json.loads(result.stdout)

    def press(self, hotkey_id):
        # Send only WM_HOTKEY to queues belonging to the panel we verified inside
        # our own job and desktop. No input is injected into any desktop.
        snap = snapshot(4, 0)
        if snap == w.HANDLE(-1).value:
            raise c.WinError(c.get_last_error())
        delivered = 0
        try:
            entry = ThreadEntry(size=c.sizeof(ThreadEntry))
            more = checked(thread_first(snap, c.byref(entry)))
            while more:
                if entry.pid == self.pid:
                    vk = 0x6f + int(self.hotkeys[hotkey_id - 1][1:])
                    delivered += bool(post_thread(entry.tid, 0x312, hotkey_id, vk << 16))
                entry.size = c.sizeof(entry)
                more = thread_next(snap, c.byref(entry))
        finally:
            close(snap)
        if not delivered:
            raise AssertionError("No test-controller message queue accepted the registered shortcut.")

    def phase(self, value):
        return until(lambda: self.status().get("phase") == value, "recorder phase " + value)

    def panel_height(self, hwnd):
        rect = w.RECT()
        checked(get_client_rect(hwnd, c.byref(rect)))
        return rect.bottom - rect.top

    def expect_panel(self, visible, *, compact=False):
        # Confirm both what Tk reports and what Windows actually displays. The tray,
        # recorder process and registered hotkeys must survive the window closing.
        def matches():
            state = self.status()
            hwnd = self.window()
            if not hwnd or state.get("panel_visible") is not visible:
                return False
            shown = bool(is_visible(hwnd)) and not is_minimized(hwnd)
            return (shown == visible and state["tray_visible"] and state["hotkeys"] == list(self.hotkeys)
                    and (not compact or self.panel_height(hwnd) == self.compact_height))
        until(matches, "visible compact recorder" if compact else "visible panel" if visible else "recorder in tray")

    def hide_to_tray(self):
        checked(post_window(self.hwnd, 0x10, 0, 0))
        until(lambda: self.status().get("panel_visible") is False, "hide to tray")

    def fixture_health(self, value):
        path = self.home / "Control/fixture-health.command"
        temp = path.with_suffix(".tmp")
        temp.write_text(value + "\n", encoding="ascii")
        temp.replace(path)

    def record(self, mode, *, previous_lock=None, back_to_back=False):
        if previous_lock is None:
            self.action("mode-" + mode)
            self.expect_panel(False)
        else:
            until(lambda: previous_lock.exists() and self.status().get("worker_pid"), "prior transcription", 45)
            assert self.status().get("saved_seconds") is not None, "Missed save confirmation"
        pressed = time.monotonic()
        self.press(1)
        until(lambda: is_visible(self.window()), "shortcut to show the recorder window", timeout=3)
        opened = time.monotonic()
        self.phase("recording")
        if previous_lock is not None:
            assert previous_lock.exists(), "The first worker must overlap capture of the second call"
            print("PASS recording while the previous call is transcribing", flush=True)
        print(f"{self.hotkeys[0]} in {mode} mode: window visible in {opened - pressed:.2f}s,"
              f" recording observed in {time.monotonic() - pressed:.2f}s", flush=True)
        self.expect_panel(True, compact=True)
        if mode == "app":
            try:
                self.action("mode-system")
            except RuntimeError as error:
                assert "when the recorder is ready" in str(error), str(error)
            else:
                raise AssertionError("The capture scope changed during a call.")
        active = [False, False]
        end = time.monotonic() + 12
        while time.monotonic() < end:
            state = self.status()
            if state:
                assert state["phase"] == "recording" and state["mode"] == mode and state["panel_visible"], state
                for n, level in enumerate(state["levels"]):
                    active[n] |= level is not None and level > -50
            time.sleep(.09)
        assert active == [True, mode != "mic"], active
        assert self.status()["elapsed"] >= 10
        heard = self.status()["last_heard"]
        assert (heard[0] is not None, heard[1] is not None) == (True, mode != "mic"), heard
        if mode == "app":
            # Remove only this synthetic source after both phrases have played.
            self.fixture_health("app-missing")
            until(lambda: "app closed" in self.status().get("warning", "").lower(),
                  "source-loss warning while recording")
            assert self.status()["phase"] == "recording"
        self.press(1)
        self.phase("idle")
        saved = self.status()
        # A clean save hides at once. A save that needs review stays visible to show why.
        assert saved["saved_seconds"] >= 10 and saved["panel_visible"] == bool(saved["save_review"]), saved
        expect_inputs_off(self)
        if back_to_back:
            return
        self.expect_panel(False)
        if mode == "app":
            assert "call audio" in saved["save_review"].lower(), saved
            self.fixture_health("ok")
        print(f"PASS {self.hotkeys[0]} reopens compact, saves and hides to tray; live meters and timer in", mode,
              flush=True)

    def stop(self, interrupt=False):
        if interrupt:
            checked(terminate_job(self.job, 77))
        else:
            self.action("quit")
        if wait(self.proc, 30000) != 0:
            raise RuntimeError("The isolated controller did not exit.")
        def all_stopped():
            info = JobAccounting()
            checked(query_job(self.job, 1, c.byref(info), c.sizeof(info), None))
            return info.active == 0
        until(all_stopped, "exit of all dedicated OBS and worker descendants", 15)
        self.release()

    def release(self):
        if self.job:
            close(self.job)  # contains only the explicitly launched synthetic test processes
        if self.app_handle:
            close(self.app_handle)
        if self.proc:
            close(self.proc)
        self.job = self.proc = self.app_handle = None


def exercise_live_picker(app):
    """Enumerate a real GUI process on the private desktop without opening any audio input."""
    program = app.scratch / "CallCaptureSourceProbe.exe"
    source = """
    using System.Windows.Forms;
    public static class Probe {
        [System.STAThread]
        public static void Main() { Application.Run(new Form { Text = "Synthetic call window" }); }
    }"""
    env = dict(os.environ, CC_QA_SOURCE=source, CC_QA_PROGRAM=str(program))
    subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
                    "$ErrorActionPreference='Stop'\n"
                    "Add-Type -TypeDefinition $env:CC_QA_SOURCE -ReferencedAssemblies System.Windows.Forms "
                    "-OutputAssembly $env:CC_QA_PROGRAM -OutputType WindowsApplication"],
                   env=env, check=True, creationflags=subprocess.CREATE_NO_WINDOW)
    # This check only enumerates windows. Keep its selected microphone synthetic as well.
    (app.home / "preferences.json").write_text(json.dumps({
        "mode": "app", "microphone_id": "unavailable-qa-microphone", "app_id": "",
        "track_labels": True, "vocabulary": "telephone, microphone", "bitrate": 96,
    }), encoding="utf-8")
    app.start(fixtures=False)
    app.hide_to_tray()
    si = Startup(cb=c.sizeof(Startup), desktop=app.desktop_name)
    pi = ProcessInfo()
    command = c.create_unicode_buffer(subprocess.list2cmdline([str(program)]))
    checked(create_process(str(program), command, None, None, False, 0x4, None,
                           str(app.scratch), c.byref(si), c.byref(pi)))
    try:
        checked(assign(app.job, pi.process))
        if resume(pi.thread) == 0xffffffff:
            raise c.WinError(c.get_last_error())
        app.action("refresh-sources")
        def present():
            return any(entry["id"].casefold() == program.name.casefold() for entry in app.status().get("apps", []))
        until(present, "OBS enumeration of the real synthetic call window", 30)
        app.action("select-app:" + program.name.lower())
        until(lambda: app.status().get("app_id", "").casefold() == program.name.casefold(), "selection of running app")
        checked(terminate_process(pi.process, 0))
        assert wait(pi.process, 3000) == 0
        app.action("refresh-sources")
        until(lambda: "apps" in app.status() and not present() and not app.status().get("can_start", True),
              "closed app to become unavailable without switching capture sources", 30)
        assert not any((app.scratch / "archive").rglob("*.mkv"))
        app.stop()
        print("PASS real OBS Windows source picker detected, selected and lost the private test window", flush=True)
    finally:
        if wait(pi.process, 0) != 0:
            terminate_process(pi.process, 1)
        close(pi.thread)
        close(pi.process)


def expect_inputs_off(app):
    # Both fixtures must be available for an exclusive read. This checks the actual
    # Windows file handles of the OBS audio inputs independently of the displayed bars.
    def released():
        state = app.status()
        if (state.get("phase") != "idle" or state["levels"] != [None, None]
                or state["last_heard"] != [None, None]):
            return False
        control = app.home / "Control"
        if any((control / name).exists() for name in ("obs.levels", "obs.preview", "obs.preview-levels")):
            return False
        for name in ("microphone.wav", "call.wav"):
            path = app.scratch / "media" / name
            handle = open_file(str(path), 0x80000000, 0, None, 3, 0, None)
            if handle == c.c_void_p(-1).value:
                error = c.get_last_error()
                if error == 32:  # ERROR_SHARING_VIOLATION while OBS releases the source.
                    return False
                raise c.WinError(error)
            checked(close(handle))
        return True
    until(released, "idle recorder to release both audio inputs and clear its meters")


def measure_hidden_idle(app):
    def controller_cpu_seconds():
        created, exited, kernel, user = (w.FILETIME() for _ in range(4))
        checked(get_process_times(app.app_handle, c.byref(created), c.byref(exited),
                                  c.byref(kernel), c.byref(user)))
        return sum((t.dwHighDateTime << 32) + t.dwLowDateTime for t in (kernel, user)) / 10_000_000

    app.expect_panel(False)
    first = until(app.status, "initial hidden status")["heartbeat"]
    start = time.monotonic()
    cpu_start = controller_cpu_seconds()
    while time.monotonic() - start < 6:
        state = until(app.status, "fresh hidden status", timeout=1)
        assert state["phase"] == "idle" and not state["panel_visible"], state
        assert not state["sound_check"] and not state["worker_pid"], state
        assert state["hotkeys"] == list(app.hotkeys) and state["levels"] == [None, None], state
        time.sleep(.25)
    elapsed = time.monotonic() - start
    cpu = controller_cpu_seconds() - cpu_start
    assert state["heartbeat"] > first, "hidden status heartbeat did not advance"
    cores = os.cpu_count() or 1
    print(f"PASS hidden Ready stayed responsive for {elapsed:.1f}s;"
          f" controller used {cpu:.3f} CPU seconds ({100 * cpu / elapsed / cores:.3f}% of {cores} CPUs)",
          flush=True)


def exercise_idle_sources(app, data):
    expect_inputs_off(app)
    app.fixture_health("app-missing")
    until(lambda: app.status().get("can_start") is False, "selected app disconnected")
    expect_inputs_off(app)
    app.fixture_health("mic-missing")
    until(lambda: app.status().get("microphones") == [],
          "disconnected microphone to leave the idle picker")
    expect_inputs_off(app)
    assert app.status()["microphone_id"] == "fixture-mic"
    try:
        app.action("start")
    except RuntimeError as error:
        assert "available microphone" in str(error), str(error)
    else:
        raise AssertionError("Missing microphone silently fell back to another input.")
    app.fixture_health("ok")
    until(lambda: app.status().get("can_start"), "restored synthetic microphone")
    for mode in ("system", "mic"):
        app.action("mode-" + mode)
        until(lambda: app.status().get("mode") == mode, "idle source selection")
        expect_inputs_off(app)
    app.hide_to_tray()
    expect_inputs_off(app)
    app.action("show")
    app.expect_panel(True)
    expect_inputs_off(app)
    app.action("mode-app")
    until(lambda: app.status().get("mode") == "app" and app.status().get("can_start"), "ready for an app call")
    assert not (app.home / "active.json").exists()
    assert not any(path.is_file() for path in data.rglob("*")), "Idle source selection created archive files."
    assert not any(path.is_file() for path in (app.home / "SoundCheck").glob("*"))
    print("PASS idle inputs stay closed in all three modes, with the recorder visible or hidden; no files",
          flush=True)


def assert_check_cleared(app, data):
    def cleared():
        state = app.status()
        return (state.get("phase") == "idle" and not state["sound_check"] and not state["can_replay_check"]
                and not any((app.home / "SoundCheck").glob("*")))
    until(cleared, "sound-check sample, playback and receipts to be discarded")
    expect_inputs_off(app)
    assert not any(path.is_file() for path in data.rglob("*"))


def exercise_sound_check(app, media, data):
    import winsound

    for use_hotkey in (False, True):
        app.action("sound-check")
        app.phase("recording")
        assert app.status()["sound_check"]
        if use_hotkey:
            app.press(2)
        else:
            app.action("discard-check")
        assert_check_cleared(app, data)
        app.expect_panel(not use_hotkey)
    print(f"PASS Discard sound check and {app.hotkeys[1]} both clear an active check with an empty archive", flush=True)
    app.action("sound-check")
    app.phase("recording")
    app.expect_panel(True)
    app.press(1)
    until(lambda: app.status().get("can_replay_check") and not app.status().get("sound_check"),
          "early sound-check save to become playable")
    app.expect_panel(False)
    app.action("show")
    app.expect_panel(True)
    assert app.status()["can_replay_check"]
    app.action("discard-check")
    assert_check_cleared(app, data)
    app.expect_panel(True)
    print(f"PASS {app.hotkeys[0]} ends an early sound check and hides; reopening offers its sample", flush=True)
    app.action("sound-check")
    until(lambda: app.status().get("sound_check") and app.status().get("phase") == "recording",
          "temporary sound check recording")
    until(lambda: app.status().get("can_replay_check") and not app.status().get("sound_check"),
          "sound check to stop automatically and become playable", 30)
    app.expect_panel(True)
    expect_inputs_off(app)
    assert "Both sources heard." in app.status().get("last_notice", "")
    assert not any(path.is_file() for path in data.rglob("*")), "Sound check modified the call archive."
    checks = list((app.home / "SoundCheck").glob("Check-*.mkv"))
    assert len(checks) == 1 and checks[0].with_suffix(".mkv.check").exists()
    # Run the installed replay path. Intercept only the final Windows speaker call.
    sys.path.insert(0, str(app.home / "app"))
    from soundcheck import SoundCheck
    check = SoundCheck(app.home)
    assert check.finish()
    sample = app.home / "SoundCheck/Playback.wav"
    with patch.object(winsound, "PlaySound") as play:
        check.play()
        play.assert_called_once_with(str(sample), winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_NODEFAULT)
        check.stop_playback()
    playback = samples_from_wav(sample)
    assert 8 < len(playback) / 16000 < 13, "Unexpected sound-check length"
    for name in CUES:
        score, start, _ = match(playback, samples_from_wav(media / (name + ".wav")))
        assert score > 0.75 and abs(start - CUES[name][0]) < 1.75, (name, score, start)
    app.press(2)
    assert_check_cleared(app, data)
    app.expect_panel(False)
    print("PASS automatic sound check stays visible for playback; discard removes the sample and hides the panel",
          flush=True)


def exercise(home, scratch, hotkeys=("F5", "F4")):
    home, scratch = home.resolve(), scratch.resolve()
    if not (home / ".callcapture-install.json").is_file() or home == (Path(os.environ["LOCALAPPDATA"]) / "CallCapture for Windows").resolve():
        raise ValueError("Supply an independently installed test copy, outside the normal application home.")
    if Path(sys.executable).resolve() != home / "venv/Scripts/python.exe":
        raise ValueError("Run this test with the installed test copy's venv/Scripts/python.exe.")
    if scratch.is_relative_to(home) or home.is_relative_to(scratch):
        raise ValueError("Place the test workspace outside the installation.")
    scratch.mkdir(parents=True, exist_ok=False)
    media = scratch / "media"
    generate(media)
    data = scratch / "archive"
    name = "CallCapturePackageTest" + uuid.uuid4().hex
    desktop = checked(create_desktop(name, None, None, 0, 0x1FF, None))
    app = InstalledPanel(home, scratch, name, desktop, hotkeys)
    try:
        exercise_live_picker(app)
        app.start()
        assert app.action("status")["instance"] == app.instance
        profile = (home / "obs/config/obs-studio/basic/profiles/CallCapture/basic.ini").read_text(encoding="utf-8")
        assert all(f"Track{k}Bitrate=96" in profile for k in range(1, 4))
        assert not (home / "retention.json").exists()
        print("PASS compact audio profile on all three tracks, daily cleanup off", flush=True)
        assert app.status()["tray_visible"]
        app.hide_to_tray()
        measure_hidden_idle(app)
        app.action("show")
        until(lambda: app.status().get("panel_visible"), "show from tray")
        print("PASS hide and reopen panel while tray remains active", flush=True)
        app.action("refresh-sources")
        until(lambda: any(item["id"] == "synthetic-call.exe" for item in app.status().get("apps", [])),
              "synthetic calling app in picker")
        app.action("mode-app")
        app.action("select-app:synthetic-call.exe")
        app.action("select-mic:fixture-mic")
        until(lambda: app.status().get("app_id") == "synthetic-call.exe"
              and app.status().get("microphone_id") == "fixture-mic", "selected synthetic sources")
        exercise_idle_sources(app, data)
        exercise_sound_check(app, media, data)
        sources = []
        previous = None
        for mode in ("app", "system", "system", "mic"):
            first_of_pair = mode == "system" and previous is None
            app.record(mode, previous_lock=previous.with_suffix(".txt.lock") if previous else None,
                       back_to_back=first_of_pair)
            mkvs = set((data / "Recordings").glob("*/*.mkv")) - set(sources)
            assert len(mkvs) == 1, mkvs
            source = mkvs.pop()
            sources.append(source)
            target = data / "Transcripts" / source.parent.name / (source.stem + ".txt")
            if first_of_pair:
                previous = target
                continue
            if previous:
                until(previous.is_file, "first overlapping transcript", 240)
                verify(media, sources[-2], previous, mode)
                previous = None
            if mode == "mic":
                lock = target.with_suffix(".txt.lock")
                until(lambda: lock.is_file() and app.status().get("worker_pid"), "real transcript worker lock", 90)
                app.stop(interrupt=True)
                until(lambda: not lock.exists(), "release of interrupted worker's exclusive lock")
                assert not target.exists() and source.with_suffix(".mkv.ready").exists()
                app.start()
                print("PASS interrupted an active transcription and restarted the packaged app", flush=True)
            until(target.is_file, "complete " + mode + " transcript", 240)
            verify(media, source, target, mode)
            transcript = target.read_text(encoding="utf-8")
            assert "[Mic] " in transcript and ("[Call audio] " in transcript) == (mode != "mic")
            print("PASS local transcript track labels in", mode, flush=True)
        original = {p: hashlib.sha256(p.read_bytes()).hexdigest() for p in data.rglob("*") if p.is_file()}
        app.press(1)
        app.phase("recording")
        discarded = until(lambda: next((p for p in (data / "Recordings").glob("*/*.mkv") if p not in sources), None),
                          "new recording before discard")
        app.press(2)
        app.phase("idle")
        expect_inputs_off(app)
        until(lambda: not discarded.exists() and not discarded.with_suffix(".mkv.discard").exists(),
              "removal of discarded media")
        app.expect_panel(False)
        assert {p: hashlib.sha256(p.read_bytes()).hexdigest() for p in data.rglob("*") if p.is_file()} == original
        print(f"PASS {app.hotkeys[1]} discards and hides to tray; four saved calls and transcripts still match their hashes",
              flush=True)
        app.stop()
        print("PASS graceful quit; synthetic package end-to-end verified", flush=True)
    finally:
        app.release()
        close_desktop(desktop)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--home", type=Path, required=True)
    parser.add_argument("--scratch", type=Path, required=True)
    parser.add_argument("--spare-hotkeys", action="store_true", help="Use F21/F22 when the daily recorder owns F5/F4.")
    args = parser.parse_args()
    exercise(args.home, args.scratch, ("F21", "F22") if args.spare_hotkeys else ("F5", "F4"))
