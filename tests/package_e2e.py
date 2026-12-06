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

from audio_check import generate, verify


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
resume = api(k, "ResumeThread", w.DWORD, w.HANDLE)
wait = api(k, "WaitForSingleObject", w.DWORD, w.HANDLE, w.DWORD)
open_process = api(k, "OpenProcess", w.HANDLE, w.DWORD, w.BOOL, w.DWORD)
create_process = api(k, "CreateProcessW", w.BOOL, w.LPCWSTR, w.LPWSTR, c.c_void_p, c.c_void_p,
                     w.BOOL, w.DWORD, c.c_void_p, w.LPCWSTR, c.POINTER(Startup), c.POINTER(ProcessInfo))
snapshot = api(k, "CreateToolhelp32Snapshot", w.HANDLE, w.DWORD, w.DWORD)
thread_first = api(k, "Thread32First", w.BOOL, w.HANDLE, c.POINTER(ThreadEntry))
thread_next = api(k, "Thread32Next", w.BOOL, w.HANDLE, c.POINTER(ThreadEntry))
post_thread = api(u, "PostThreadMessageW", w.BOOL, w.DWORD, w.UINT, w.WPARAM, w.LPARAM)
post_window = api(u, "PostMessageW", w.BOOL, w.HWND, w.UINT, w.WPARAM, w.LPARAM)
window_pid = api(u, "GetWindowThreadProcessId", w.DWORD, w.HWND, c.POINTER(w.DWORD))
title = api(u, "GetWindowTextW", c.c_int, w.HWND, w.LPWSTR, c.c_int)
callback = c.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)
enum_windows = api(u, "EnumDesktopWindows", w.BOOL, w.HANDLE, callback, w.LPARAM)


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


class InstalledPanel:
    def __init__(self, home, scratch, desktop_name, desktop):
        self.home, self.scratch = home, scratch
        self.desktop_name, self.desktop = desktop_name, desktop
        self.job = self.proc = self.app_handle = None
        self.pid = None
        self.instance = None
        self.hwnd = None

    def start(self):
        pythonw = self.home / "venv/Scripts/pythonw.exe"
        self.job = checked(create_job(None, None))
        limits = ExtendedLimit()
        limits.basic.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        checked(set_job(self.job, 9, c.byref(limits), c.sizeof(limits)))
        args = [str(pythonw), str(self.home / "app/main.py"), "--home", str(self.home),
                "--data", str(self.scratch / "archive"), "--fixture-mic", str(self.scratch / "media/microphone.wav"),
                "--fixture-call", str(self.scratch / "media/firefox.wav"), "--hotkeys", "F5,F4"]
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
        assert state["hotkeys"] == ["F5", "F4"] and state["panel_visible"], state
        self.hwnd = until(self.window, "the installed status window on the private desktop")
        print("PASS installed panel and dedicated OBS ready; F5/F4 registered on the private desktop;",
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
                    vk = 0x74 if hotkey_id == 1 else 0x73
                    delivered += bool(post_thread(entry.tid, 0x312, hotkey_id, vk << 16))
                entry.size = c.sizeof(entry)
                more = thread_next(snap, c.byref(entry))
        finally:
            close(snap)
        if not delivered:
            raise AssertionError("No test-controller message queue accepted the registered shortcut.")

    def phase(self, value):
        return until(lambda: self.status().get("phase") == value, "recorder phase " + value)

    def record(self, mode):
        self.action("mode-" + mode)
        self.press(1)
        self.phase("recording")
        active = [False, False]
        end = time.monotonic() + 14
        while time.monotonic() < end:
            state = self.status()
            if state:
                assert state["phase"] == "recording" and state["mode"] == mode and state["panel_visible"], state
                for n, level in enumerate(state["levels"]):
                    active[n] |= level is not None and level > -50
            time.sleep(.09)
        assert active == [True, mode == "browser"], active
        assert self.status()["elapsed"] >= 12
        self.press(1)
        self.phase("idle")
        print("PASS F5 start/save; live meters and timer in", mode, flush=True)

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


def exercise(home, scratch):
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
    app = InstalledPanel(home, scratch, name, desktop)
    try:
        app.start()
        assert app.action("status")["instance"] == app.instance
        assert app.status()["tray_visible"]
        checked(post_window(app.hwnd, 0x10, 0, 0))
        until(lambda: app.status().get("panel_visible") is False, "hide to tray")
        app.action("show")
        until(lambda: app.status().get("panel_visible"), "show from tray")
        print("PASS hide and reopen panel while tray remains active", flush=True)
        sources = []
        for mode in ("browser", "mic"):
            app.record(mode)
            mkvs = set((data / "Recordings").glob("*/*.mkv")) - set(sources)
            assert len(mkvs) == 1, mkvs
            source = mkvs.pop()
            sources.append(source)
            target = data / "Transcripts" / source.parent.name / (source.stem + ".txt")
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
        original = {p: hashlib.sha256(p.read_bytes()).hexdigest() for p in data.rglob("*") if p.is_file()}
        app.press(1)
        app.phase("recording")
        discarded = until(lambda: next((p for p in (data / "Recordings").glob("*/*.mkv") if p not in sources), None),
                          "third recording before discard")
        app.press(2)
        app.phase("idle")
        until(lambda: not discarded.exists() and not discarded.with_suffix(".mkv.discard").exists(),
              "removal of discarded media")
        assert {p: hashlib.sha256(p.read_bytes()).hexdigest() for p in data.rglob("*") if p.is_file()} == original
        print("PASS F4 discard; both saved calls and transcripts still match their hashes", flush=True)
        app.stop()
        print("PASS graceful quit; synthetic package end-to-end verified", flush=True)
    finally:
        app.release()
        close_desktop(desktop)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--home", type=Path, required=True)
    parser.add_argument("--scratch", type=Path, required=True)
    args = parser.parse_args()
    exercise(args.home, args.scratch)
