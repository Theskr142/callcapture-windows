"""Discover actual browsers on a private desktop, with blank pages and fresh profiles.

Run with the project's Windows test dependencies. Supply the verified OBS ZIP
and one or more installed browser executables. No capture command is sent.
"""

import argparse
from contextlib import contextmanager
import ctypes
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import uuid
import zipfile

from package_e2e import (ExtendedLimit, JobAccounting, ProcessInfo, Startup, assign, checked, close,
                         close_desktop, create_desktop, create_job, create_process, query_job, resume,
                         set_job, terminate_job, terminate_process, until, wait)

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from capture import backend
from setup_callcapture import digest, OBS_SHA


@contextmanager
def launched(args, cwd, desktop):
    """Place the new process in our own job *before* it can launch children."""
    args = list(map(str, args))
    job = checked(create_job(None, None))
    info = ProcessInfo()
    try:
        limits = ExtendedLimit()
        limits.basic.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        checked(set_job(job, 9, ctypes.byref(limits), ctypes.sizeof(limits)))
        startup = Startup(cb=ctypes.sizeof(Startup), desktop=desktop)
        command = ctypes.create_unicode_buffer(subprocess.list2cmdline(args))
        checked(create_process(args[0], command, None, None, False, 0x4, None, str(cwd),
                               ctypes.byref(startup), ctypes.byref(info)))
        if not assign(job, info.process):
            error = ctypes.WinError(ctypes.get_last_error())
            checked(terminate_process(info.process, 1))
            raise error
        if resume(info.thread) == 0xffffffff:
            raise ctypes.WinError(ctypes.get_last_error())
        yield info
    finally:
        try:
            # Chromium and Firefox have several independent subprocesses. A signalled
            # browser handle alone does not imply that every profile file was released.
            checked(terminate_job(job, 0))
            def empty():
                accounting = JobAccounting()
                checked(query_job(job, 1, ctypes.byref(accounting), ctypes.sizeof(accounting), None))
                return accounting.active == 0
            until(empty, "exit of private test process tree", 15)
        finally:
            close(job)
            if info.process:
                close(info.process)
            if info.thread:
                close(info.thread)


@contextmanager
def workspace():
    scratch = tempfile.TemporaryDirectory(prefix="CallCapture-browser-picker-")
    try:
        yield Path(scratch.name).resolve()
    finally:
        # Windows scanners can retain a handle briefly after a browser shuts down.
        for attempt in range(20):
            try:
                scratch.cleanup()
                break
            except PermissionError:
                if attempt == 19:
                    raise
                time.sleep(.25)


def browser_args(program, profile):
    profile.mkdir()
    if program.name.lower() == "firefox.exe":
        (profile / "user.js").write_text(
            'user_pref("browser.shell.checkDefaultBrowser", false);\n'
            'user_pref("browser.startup.homepage_override.mstone", "ignore");\n'
            'user_pref("browser.aboutwelcome.enabled", false);\n'
            'user_pref("media.navigator.enabled", false);\n'
            'user_pref("media.autoplay.default", 5);\n'
            'user_pref("network.proxy.type", 1);\n'
            'user_pref("network.proxy.http", "127.0.0.1");\n'
            'user_pref("network.proxy.http_port", 9);\n'
            'user_pref("network.proxy.share_proxy_settings", true);\n',
            encoding="utf-8")
        return [program, "-no-remote", "-new-instance", "-profile", profile, "-offline", "about:blank"]
    if program.name.lower() in ("msedge.exe", "chrome.exe"):
        return [program, f"--user-data-dir={profile}", "--no-first-run", "--no-default-browser-check",
                "--disable-background-networking", "--disable-sync", "--disable-component-update",
                "--disable-background-mode", "--disable-extensions", "--mute-audio",
                "--proxy-server=http://127.0.0.1:9", "--new-window", "about:blank"]
    raise ValueError("Use chrome.exe, msedge.exe or firefox.exe.")


def exercise(archive, browsers):
    if digest(archive) != OBS_SHA:
        raise ValueError("The supplied archive does not match the pinned official OBS release.")
    with workspace() as root:
        obs_root, recordings, control = root / "obs", root / "Recordings", root / "Control"
        with zipfile.ZipFile(archive) as z:
            z.extractall(obs_root)
        (obs_root / ".callcapture-owned").write_text("CallCapture portable OBS v1", encoding="utf-8")
        backend.prepare(obs_root, root, recordings)
        name = "CallCaptureBrowsers" + uuid.uuid4().hex
        desktop = checked(create_desktop(name, None, None, 0, 0x1FF, None))
        try:
            # Children inherit the private desktop and job. Exercise the same
            # backend launcher as the shipped app, leaving OBS idle throughout.
            start_obs = ("import sys; from pathlib import Path; from capture import backend; "
                         "home=Path(sys.argv[1]); sys.exit(backend.launch(home/'obs', home).wait())")
            with launched([sys.executable, "-c", start_obs, root], Path(__file__).resolve().parents[1], name) as obs:
                def listed(app_id, present):
                    catalogue = backend.read_sources(control)
                    ids = {entry["id"] for entry in catalogue["apps"]}
                    return "app" in catalogue["modes"] and ((app_id in ids) == present)

                until(lambda: "app" in backend.read_sources(control)["modes"], "OBS process-capture catalogue", 65)
                for i, program in enumerate(browsers):
                    program = program.resolve(strict=True)
                    app_id = program.name.lower()
                    until(lambda: listed(app_id, False), "browser absent from the fresh desktop")
                    profile = root / f"profile-{i}"
                    with launched(browser_args(program, profile), root, name):
                        until(lambda: listed(app_id, True), "picker to include " + app_id, 45)
                        print(f"PASS {app_id} appeared on the private desktop", flush=True)
                    backend.refresh_sources(control)
                    until(lambda: listed(app_id, False), "picker to remove " + app_id)
                    print(f"PASS {app_id} disappeared when the test-owned browser closed", flush=True)
                assert not list(recordings.rglob("*.mkv"))
                command = control / "obs.command"
                temp = control / "quit.tmp"
                temp.write_text(f"quit\n{int(time.time())}\ndefault\nmic-only\n{time.time_ns()}\n", encoding="utf-8")
                temp.replace(command)
                assert wait(obs.process, 20000) == 0, "Dedicated OBS did not exit after quit"
        finally:
            close_desktop(desktop)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--obs-archive", type=Path, required=True)
    parser.add_argument("--browser", type=Path, action="append", required=True)
    options = parser.parse_args()
    exercise(options.obs_archive, options.browser)
