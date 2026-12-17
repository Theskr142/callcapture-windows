"""Drive only the OBS portable instance configured for this installation."""

import logging
import shutil
import subprocess
import time
from pathlib import Path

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
MIN_FREE = 16 * 1024**2
WARN_FREE = 256 * 1024**2


class ActionUnavailable(ValueError):
    """A temporary recorder or source state prevents the requested action."""


class Recorder:
    def __init__(self, home, recordings, fixtures, notice, *, command_error=None, unconfirmed_calls=None):
        self.home = home
        self.obs_root = home / "obs"
        self.control = home / "Control"
        self.recordings = recordings
        self.bitrate = 128
        self.fixtures = fixtures
        self.notice = notice
        self.command_error = command_error or notice
        self.unconfirmed_calls = unconfirmed_calls
        self.phase = "booting"
        self.reported = None
        self.dismissed_error = None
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
        self.warning = ""
        self.interrupted = False
        self.review_tracks = set()
        self.save_review = ""
        self.disk_warning = ""
        self.next_space_check = 0
        self.last_good_mic = self.last_sample = time.monotonic()
        self.meter_started = self.last_sample
        self.last_read = time.monotonic()
        self.call_seconds = 0
        self.latest_call = None
        self.active_path = self.home / "active.json"
        self.booted = time.monotonic()
        self.cleanup_pending = True
        self.stalled = False

    def in_call(self):
        return self.phase in LIVE and not self.checking

    def check_interruption(self):
        if self.checking or self.interrupted:
            return
        if self.started is not None:
            self.interrupted = True
        elif self.live_before_dropout and self.unconfirmed_calls:
            # OBS can already be writing the MKV while waiting for the first
            # microphone sample. A preflight alone leaves no new file.
            try:
                self.interrupted = bool(self.unconfirmed_calls())
            except OSError:
                log.warning("Cannot check for an unfinished recording", exc_info=True)
                self.interrupted = True

    def attach(self):
        identity = {"recordings": str(self.recordings.resolve()),
                    "fixtures": [str(p.resolve()) for p in self.fixtures] if self.fixtures else []}
        if self.bitrate != 128:
            identity["bitrate"] = self.bitrate
        path = self.home / "capture-session.json"
        try:
            if backend.running(self.obs_root):
                if not path.exists() or read_json(path) != identity:
                    raise ValueError("The dedicated OBS is already using a different capture configuration.")
            else:
                # An attached instance has no Popen handle. Replacing it is the
                # first point at which we know a lost live session really ended.
                self.check_interruption()
                backend.prepare(self.obs_root, self.home, self.recordings, synthetic=self.fixtures,
                                bitrate=self.bitrate)
                write_json(path, identity)
                self.process = backend.launch(self.obs_root, self.home)
            self.bound = True
            self.phase = "booting"
            self.pending = None
            self.wait_discard = False
            self.command_unconfirmed = False
            self.live_before_dropout = False
            self.dismissed_error = None
            self.reported = None
            self.started = None
            self.stalled = False
            self.booted = time.monotonic()
        except Exception as error:
            log.exception("Could not connect to dedicated OBS")
            self.phase = "offline"
            self.bound = False
            self.notice(str(error))

    def restart(self):
        """Replace a dedicated OBS that can no longer write or finish a recording.

        OBS cannot rebuild a lost graphics device while hidden, and a recording
        without video packets never stops. The separate file writer still
        closes whatever reached it. The caller decides what happens to that file.
        """
        if self.quitting:
            raise ValueError("CallCapture is closing.")
        try:
            if self.process is not None and self.process.poll() is None:
                self.process.kill()
                self.process.wait(timeout=5)
            else:
                backend.stop(self.obs_root)
        except subprocess.SubprocessError as error:
            raise OSError("Could not close the dedicated OBS instance.") from error
        self.process = None
        self.stalled = False
        # This is a deliberate replacement, not an interruption to review.
        self.started = self.meter_mode = None
        self.checking = self.live_before_dropout = False
        self.levels = (None, None)
        self.heard_at = [None, None]
        self.warning = ""
        self.attach()
        return self.bound

    def message(self, command, mode):
        token = str(time.time_ns())
        wire_mode = "mic-only" if mode == "mic" else mode
        fields = (command, str(int(time.time())), self.microphone_id, wire_mode, token, self.app_id)
        if any(not isinstance(value, str) or any(c in value for c in "\r\n\0") for value in fields):
            raise ValueError("Invalid audio source identifier. Refresh the source list.")
        try:
            atomic_text(self.control / "obs.command", "\n".join(fields) + "\n")
        except OSError as error:
            log.exception("Cannot write OBS command %s", command)
            if command in ("stop", "discard", "discard-check"):
                action = "Stop" if command == "stop" else "Discard"
                raise OSError(f"{action} failed. Recording may still be running. "
                              "Check free space and try again.") from error
            raise OSError("Command failed. Check free space and folder permissions.") from error
        self.pending = command, token, time.monotonic() + 7
        self.command_unconfirmed = False
        self.dismissed_error = None

    def dismiss_error(self):
        # OBS repeats its last error until the next command. A resolved
        # interruption should not become a new alert on every heartbeat.
        if self.phase.startswith("error:"):
            self.dismissed_error = self.phase
            self.phase = "idle"

    def check_space(self, check, *, starting=False):
        # OBS writes sound checks and control files on the installation volume.
        # The user's call archive may be on a different volume.
        folders = (self.home,) if check else (self.recordings, self.home)
        try:
            available = min(shutil.disk_usage(folder).free for folder in folders)
        except OSError as error:
            if starting:
                raise OSError("Cannot check storage. Check the recording and app folders.") from error
            self.disk_warning = "Cannot check storage. Check the recording and app folders."
        else:
            if starting and available < MIN_FREE:
                raise ValueError("Too little disk space to start. Free space on the recording and app drives.")
            self.disk_warning = ("Low disk space. Save soon or free space on the recording and app drives."
                                 if available < WARN_FREE else "")
        self.next_space_check = time.monotonic() + 5

    def save_quality(self, mode):
        # Preserve actual disconnects even if a source recovered. A normal pause
        # alone is not evidence that part of the call was lost.
        tracks = self.review_tracks.copy()
        if time.monotonic() - self.meter_started >= 8:
            if self.heard_at[0] is None:
                tracks.add("microphone")
            if (self.meter_mode or mode) != "mic" and self.heard_at[1] is None:
                tracks.add("call audio")
        if not tracks:
            return ""
        return "Check both audio tracks" if len(tracks) > 1 else "Check " + next(iter(tracks))

    def dispatch(self, action, mode):
        if self.quitting:
            raise ValueError("CallCapture is closing.")
        phase = self.phase
        if not self.bound:
            raise ActionUnavailable("Connect to the dedicated OBS recorder first.")
        if action == "toggle":
            action = "save" if phase in ("recording", "save delayed") else "start"
        if action == "discard" and self.checking:
            action = "discard-check"
        if self.pending:
            if action in ("discard", "discard-check") and self.pending[0] in ("start", "check"):
                self.wait_discard = True
                return
            raise ActionUnavailable("Wait for OBS to confirm the current action.")
        if action in ("start", "sound-check") and (phase == "idle" or phase.startswith("error:")):
            check = action == "sound-check"
            self.check_space(check, starting=True)
            self.message("check" if check else "start", mode)
            if not check:
                self.interrupted = False
            self.review_tracks.clear()
            self.save_review = ""
            self.warning = self.disk_warning
            self.checking = check
            self.levels = (None, None)
            self.heard_at = [None, None]
            self.phase = "starting"
        elif action == "save" and phase in ("recording", "save delayed"):
            self.message("stop", mode)
            if not self.checking and phase == "recording":
                self.save_review = self.save_quality(mode)
            self.phase = "stopping"
        elif action == "discard-check" and self.checking and phase in (
                "starting", "recording", "stopping", "discard delayed", "save delayed"):
            self.message("discard-check", mode)
            self.phase = "discarding"
        elif action == "discard" and phase in ("starting", "recording", "discard delayed", "save delayed"):
            self.message("discard", mode)
            self.phase = "discarding"
        else:
            raise ActionUnavailable(f"Cannot {action} while the recorder is {phase}.")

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
            self.review_tracks.add("microphone" if health == "mic-missing" else "call audio")
            self.warning = SOURCE_WARNINGS[health]
            return
        dt = max(0, min(now - self.last_read, 0.6))
        self.last_read = now
        if mic is not None:
            self.last_sample = now
        elif now - self.last_sample >= 2:
            self.review_tracks.add("microphone")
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
        mic_only = (self.meter_mode or mode) == "mic"
        if now - self.last_good_mic >= 12 and (mic_only or self.call_seconds >= 2):
            self.warning = "Microphone is very quiet. Check your mute switch."
        elif not mic_only and self.heard_at[1] is None and now - self.meter_started >= 30:
            self.warning = ("No audio heard yet. Check both sources." if self.heard_at[0] is None
                            else "No call audio heard yet. Check the selected source.")
        elif not mic_only and self.heard_at[1] is not None and now - self.heard_at[1] >= 60:
            self.warning = "Call audio quiet for a minute. Check the selected source."
        else:
            self.warning = ""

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
            self.levels = (None, None)
            self.heard_at = [None, None]
            self.phase = "connection lost" if self.live_before_dropout else "offline"
            if self.process is not None and self.process.poll() is not None:
                self.check_interruption()
                self.bound = False
                self.pending = None
                self.wait_discard = False
                self.phase = "offline"
                self.notice("OBS closed. Any interrupted recording remains in the recordings folder.")
            return
        self.last_status = now
        self.live_before_dropout = False
        self.reported = reported
        if reported == self.dismissed_error:
            reported = "idle"
        else:
            self.dismissed_error = None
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
                if command in ("stop", "discard", "discard-check"):
                    action = "Stop" if command == "stop" else "Discard"
                    self.command_error(f"{action} unconfirmed. Recording may still be running. "
                                       "Check the recorder and try again.")
                else:
                    self.command_error("OBS did not confirm the action. Check the panel before retrying.")
            else:
                return
        # A missed request while still recording can be retried. Guard a
        # return to idle without a confirmed end, even after a late heartbeat.
        if reported == "idle" and self.command_unconfirmed and self.started is not None and not self.checking:
            self.interrupted = True
        if reported != self.phase and reported.startswith("error:"):
            if not self.checking and (self.started is not None or "did not confirm a saved recording" in reported):
                self.interrupted = True
            self.notice(reported.removeprefix("error:").strip())
        self.phase = reported
        if self.fresh("obs.health") == "stalled":
            # Nothing is reaching the recording file, or OBS lost its graphics
            # device while idle. Only a new OBS process recovers from either.
            self.stalled = True
        if reported in ("starting", "recording", "stopping", "discarding"):
            purpose = self.fresh("obs.purpose")
            if purpose in ("check", "recording"):
                self.checking = purpose == "check"
        if self.wait_discard and not self.pending:
            self.wait_discard = False
            if reported in ("starting", "recording"):
                try:
                    self.dispatch("discard", mode)
                except (OSError, ValueError) as error:
                    self.command_unconfirmed = True
                    self.command_error(str(error))
        if reported == "recording":
            if self.started is None:
                # Only restore a previous timer on attaching to an in-flight
                # call. A failed cleanup must not backdate a fresh recording.
                if self.cleanup_pending:
                    try:
                        self.started = float(read_json(self.active_path)["start"])
                    except (OSError, KeyError, TypeError, ValueError):
                        pass
                self.cleanup_pending = True
                if self.started is None:
                    self.started = time.time()
                    try:
                        write_json(self.active_path, {"start": self.started})
                    except OSError:
                        log.warning("Cannot persist recording timer", exc_info=True)
                self.last_good_mic = self.last_sample = now
                self.meter_started = self.last_read = now
                self.call_seconds = 0
                self.latest_call = None
            self.meter(now, mode)
            if now >= self.next_space_check:
                self.check_space(self.checking)
            if self.disk_warning:
                self.warning = (self.disk_warning + " " + self.warning).strip()
        else:
            self.levels = (None, None)
            self.heard_at = [None, None]
        if reported == "idle" or reported.startswith("error:"):
            self.checking = False
            self.started = self.meter_mode = None
            self.warning = ""
            if self.cleanup_pending:
                self.cleanup_pending = False
                try:
                    self.active_path.unlink(missing_ok=True)
                except OSError:
                    log.warning("Cannot remove previous recording timer", exc_info=True)
