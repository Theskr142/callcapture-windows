"""Drive only the OBS portable instance configured for this installation."""

import logging
import time
from pathlib import Path
from uuid import uuid4

from capture import backend
from runtime import atomic_text, read_json, write_json


log = logging.getLogger("callcapture")
LIVE = {"starting", "recording", "stopping", "discarding", "save delayed", "discard delayed",
        "stop unconfirmed", "connection lost"}
SOURCE_WARNINGS = {
    "app-missing": "The selected app closed. Your recording continues. Reopen the app or save this call.",
    "app-unconnected": "Windows lost the selected app's audio connection. Your recording continues. Check the app or save this call.",
    "mic-missing": "The selected microphone disconnected. Your recording continues. Reconnect it or save this call.",
    "output-missing": "The playback device disconnected. Your recording continues. Reconnect it or save this call.",
}


class Recorder:
    def __init__(self, home, recordings, fixtures, notice):
        self.home = home
        self.obs_root = home / "obs"
        self.control = home / "Control"
        self.recordings = recordings
        self.fixtures = fixtures
        self.notice = notice
        self.phase = "booting"
        self.reported = None
        self.pending = None
        self.command_unconfirmed = False
        self.wait_discard = False
        self.live_before_dropout = False
        self.started = None
        self.process = None
        self.bound = False
        self.quitting = False
        self.levels = (None, None)
        self.meter_mode = None
        self.microphone_id = "default"
        self.app_id = ""
        self.checking = False
        self.heard_at = [None, None]
        self.preview_selection = None
        self.preview_token = ""
        self.next_preview = 0
        self.warning = ""
        self.last_good_mic = self.last_sample = time.monotonic()
        self.last_read = time.monotonic()
        self.call_seconds = 0
        self.latest_call = None
        self.active_path = self.home / "active.json"
        self.booted = time.monotonic()

    def attach(self):
        identity = {"recordings": str(self.recordings.resolve()),
                    "fixtures": [str(p.resolve()) for p in self.fixtures] if self.fixtures else []}
        path = self.home / "capture-session.json"
        try:
            if backend.running(self.obs_root):
                if not path.exists() or read_json(path) != identity:
                    raise ValueError("The dedicated OBS is already using a different capture configuration.")
            else:
                backend.prepare(self.obs_root, self.home, self.recordings, synthetic=self.fixtures)
                write_json(path, identity)
                self.process = backend.launch(self.obs_root, self.home)
            self.bound = True
            self.phase = "booting"
            self.preview_selection = None
            self.booted = time.monotonic()
        except Exception as error:
            log.exception("Could not connect to dedicated OBS")
            self.phase = "offline"
            self.bound = False
            self.notice(str(error))

    def message(self, command, mode):
        token = str(time.time_ns())
        wire_mode = "mic-only" if mode == "mic" else mode
        fields = (command, str(int(time.time())), self.microphone_id, wire_mode, token, self.app_id)
        if any(not isinstance(value, str) or any(c in value for c in "\r\n\0") for value in fields):
            raise ValueError("Invalid audio source identifier. Refresh the source list.")
        atomic_text(self.control / "obs.command",
                    "\n".join(fields) + "\n")
        self.pending = command, token, time.monotonic() + 7
        self.command_unconfirmed = False

    def dispatch(self, action, mode):
        if self.quitting:
            raise ValueError("CallCapture is closing.")
        phase = self.phase
        if not self.bound:
            raise ValueError("Connect to the dedicated OBS recorder first.")
        if action == "toggle":
            action = "save" if phase in ("recording", "save delayed") else "start"
        if action == "discard" and self.checking:
            action = "discard-check"
        if self.pending:
            if action in ("discard", "discard-check") and self.pending[0] in ("start", "check"):
                self.wait_discard = True
                return
            raise ValueError("Wait for OBS to confirm the current action.")
        if action in ("start", "sound-check") and (phase == "idle" or phase.startswith("error:")):
            check = action == "sound-check"
            self.message("check" if check else "start", mode)
            self.checking = check
            self.levels = (None, None)
            self.heard_at = [None, None]
            self.phase = "starting"
        elif action == "save" and phase in ("recording", "save delayed"):
            self.message("stop", mode)
            self.phase = "stopping"
        elif action == "discard-check" and self.checking and phase in (
                "starting", "recording", "stopping", "discard delayed", "save delayed"):
            self.message("discard-check", mode)
            self.phase = "discarding"
        elif action == "discard" and phase in ("starting", "recording", "discard delayed", "save delayed"):
            self.message("discard", mode)
            self.phase = "discarding"
        else:
            raise ValueError(f"Cannot {action} while the recorder is {phase}.")

    def shutdown(self):
        if self.phase in LIVE or self.pending:
            raise ValueError("Save or discard the active recording before quitting.")
        if not self.bound or not backend.running(self.obs_root):
            return True
        if not self.fresh("obs.status"):
            raise ValueError("The dedicated OBS is unresponsive. Check its tray icon before quitting.")
        self.message("quit", "mic")
        self.quitting = True
        self.phase = "closing"
        return False

    def fresh(self, name):
        path = self.control / name
        try:
            if abs(time.time() - path.stat().st_mtime) > 3:
                return None
            value = path.read_text(encoding="utf-8")
            return value.strip() if value.endswith("\n") else None
        except (OSError, UnicodeError):
            return None

    def read_peaks(self, first, second, now):
        mic, call = int(first), int(second)
        self.levels = tuple(None if db <= -99900 else db / 100 for db in (mic, call))
        for index, level in enumerate(self.levels):
            if level is not None and level >= -48:
                self.heard_at[index] = now

    def preview(self, mode, visible):
        """While the idle panel is visible, meter the selected sources without arming a recording."""
        ready = self.phase == "idle" or self.phase.startswith("error:")
        selection = None
        if ready and visible and self.bound and not self.quitting:
            selection = (mode, self.microphone_id, self.app_id if mode == "app" else "")
        if selection != self.preview_selection:
            self.preview_token = str(uuid4().int)
            self.preview_selection = selection
            self.next_preview = 0
            if selection:
                self.levels = (None, None)
                self.heard_at = [None, None]
            if selection is None and self.bound and not self.quitting:
                backend.request_preview(self.control, self.preview_token, "off", "", "")
        if selection is None:
            if self.phase != "recording":
                self.levels = (None, None)
                self.heard_at = [None, None]
            return
        now = time.monotonic()
        if now >= self.next_preview:
            backend.request_preview(self.control, self.preview_token, *selection)
            self.next_preview = now + 1
        text = self.fresh("obs.preview-levels")
        try:
            token, mic, call = text.split() if text else ()
            if token == self.preview_token:
                self.read_peaks(mic, call if mode != "mic" else "-99900", now)
                return
        except ValueError:
            pass
        self.levels = (None, None)

    def meter(self, now, mode):
        text = self.fresh("obs.levels")
        try:
            first, second, source_mode = text.split() if text else ()
            self.meter_mode = {"mic-only": "mic", "browser": "app", "app": "app", "system": "system"}[source_mode]
            self.read_peaks(first, second, now)
        except (ValueError, KeyError):
            self.levels = (None, None)
        mic, call = self.levels
        health = self.fresh("obs.health")
        if health in SOURCE_WARNINGS:
            self.warning = SOURCE_WARNINGS[health]
            return
        dt = max(0, min(now - self.last_read, 0.6))
        self.last_read = now
        if mic is not None:
            self.last_sample = now
        elif now - self.last_sample >= 2:
            self.warning = "Microphone signal lost. Check the Windows input."
            self.last_good_mic = now
            self.call_seconds = 0
            self.latest_call = None
            return
        if mic is not None and mic >= -48:
            self.last_good_mic = now
            self.call_seconds = 0
            self.latest_call = None
        elif call is not None and call >= -45:
            if self.latest_call is not None and now - self.latest_call > 4:
                self.call_seconds = 0
            self.latest_call = now
            self.call_seconds += dt
        quiet = (now - self.last_good_mic >= 12
                 and ((self.meter_mode or mode) == "mic" or self.call_seconds >= 2))
        self.warning = "Microphone is very quiet. Check your mute switch." if quiet else ""

    def tick(self, mode):
        if not self.bound or self.quitting:
            return
        now = time.monotonic()
        reported = self.fresh("obs.status")
        if reported is None:
            # OBS writes in place. Allow brief sharing violations and empty reads.
            if now - self.booted <= 15 and self.reported is None:
                return
            if now - getattr(self, "last_status", self.booted) < 2:
                return
            if self.phase in LIVE:
                self.live_before_dropout = True
            self.phase = "connection lost" if self.live_before_dropout else "offline"
            if self.process is not None and self.process.poll() is not None:
                self.bound = False
                self.pending = None
                self.phase = "offline"
                self.notice("OBS closed. Any interrupted recording remains in the recordings folder.")
            return
        self.last_status = now
        self.live_before_dropout = False
        self.reported = reported
        if self.pending:
            command, token, deadline = self.pending
            expected = {"start": {"starting", "recording"}, "check": {"starting", "recording"},
                        "stop": {"stopping", "save delayed", "idle"},
                        "discard": {"discarding", "discard delayed", "idle"},
                        "discard-check": {"discarding", "discard delayed", "idle"}}[command]
            acknowledged = self.fresh("obs.ack") == token
            if (reported in expected and (reported != "idle" or acknowledged)) or (
                    reported.startswith("error:") and acknowledged):
                self.pending = None
            elif now > deadline:
                self.pending = None
                self.command_unconfirmed = True
                self.notice("OBS did not confirm the action. Check the panel before retrying.")
            else:
                return
        if reported != self.phase and reported.startswith("error:"):
            self.notice(reported.removeprefix("error:").strip())
        self.phase = reported
        if reported in ("starting", "recording", "stopping", "discarding"):
            purpose = self.fresh("obs.purpose")
            if purpose in ("check", "recording"):
                self.checking = purpose == "check"
        if self.wait_discard and not self.pending:
            self.wait_discard = False
            if reported in ("starting", "recording"):
                self.dispatch("discard", mode)
        if reported == "recording":
            if self.started is None:
                try:
                    self.started = float(read_json(self.active_path)["start"])
                except (OSError, KeyError, TypeError, ValueError):
                    self.started = time.time()
                    write_json(self.active_path, {"start": self.started})
                self.last_good_mic = self.last_sample = now
                self.call_seconds = 0
                self.latest_call = None
            self.meter(now, mode)
        elif reported == "idle" or reported.startswith("error:"):
            self.checking = False
            self.started = self.meter_mode = None
            self.warning = ""
            self.active_path.unlink(missing_ok=True)
