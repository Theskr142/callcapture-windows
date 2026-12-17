"""CallCapture for Windows desktop entry point and local control CLI."""

import argparse
import json
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
from queue import Empty, SimpleQueue
import sys
import time
import uuid

from runtime import Archive, read_json, send_action, validate_location, write_json
from storage import Retention
from soundcheck import SoundCheck
from windows import (bind_taskbar_relaunch, display_work_area, documents, Hotkeys, Instance, parse_hotkeys,
                     set_app_identity, show_dialog)

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from capture import backend
from recorder import ActionUnavailable, Recorder

log = logging.getLogger("callcapture")
ACTIONS = ("status", "show", "start", "save", "discard", "retry", "quit", "mode-mic",
           "mode-browser", "mode-app", "mode-system", "reconnect", "refresh-sources",
           "sound-check", "play-check", "discard-check")
DISCARD_TOO_LATE = "Discard failed. The call was already saved. Check Recent calls."
DISCARD_UNCONFIRMED = "Discard unconfirmed. This call may have been saved. Check the recording folder."
# Seconds a Save or Discard may stay delayed before OBS is replaced. OBS marks
# a stop as delayed after twelve seconds, and a healthy stop takes under one.
STOP_GRACE = 5
RECORDER_STALLED = "Windows stopped the recorder from writing audio."
IDLE_RESTART = "Recorder restarted. " + RECORDER_STALLED
RESTARTING = "Recording paused. " + RECORDER_STALLED + " Restarting the recorder."
FINISHING = "Finishing this call. " + RECORDER_STALLED + " Restarting the recorder."
NOT_RECORDED = "This call was not recorded. " + RECORDER_STALLED + " The recorder has been restarted."
SAVED_AFTER_RESTART = "Saved after restarting the recorder. The end of this call may be missing."
CHECK_STOPPED = "Sound check stopped. The recorder was restarted. Run the check again."
RESTART_FAILED = "The recorder could not restart. Use More → Reconnect recorder."
CANNOT_RECORD = "CallCapture cannot record. OBS is not writing audio. Restart Windows, then try again."


def valid_action(action):
    if isinstance(action, str) and (action in ACTIONS or action.startswith(("select-app:", "select-mic:"))):
        return action
    raise ValueError("Unknown CallCapture action.")


class Controller:
    def __init__(self, window, home, data, options):
        from panel import Panel, Tray
        self.window = window
        self.home = home
        self.events = SimpleQueue()
        self.instance = uuid.uuid4().hex
        self.requests = home / "requests" / self.instance
        self.requests.mkdir(parents=True)
        self.settings_path = home / "preferences.json"
        try:
            self.settings = read_json(self.settings_path)
            if not isinstance(self.settings, dict):
                raise ValueError("Invalid preferences")
        except (OSError, ValueError):
            self.settings = {}
        saved_mode = self.settings.get("mode")
        self.mode = saved_mode if saved_mode in ("app", "system", "mic") else "app"
        self.last_notice = ""
        self.capture_error = ""
        self.error_context = None
        self.archive = Archive(home, data, self.notice, on_recovered=self.recording_recovered)
        self.history = None
        fixtures = (options.fixture_mic, options.fixture_call) if options.fixture_mic else None
        self.recorder = Recorder(home, self.archive.recordings, fixtures, self.notice,
                                 command_error=self.capture_failed, unconfirmed_calls=self.archive.unconfirmed_calls)
        bitrate = self.settings.get("bitrate")
        if type(bitrate) is int and bitrate in (96, 128, 192):
            self.recorder.bitrate = bitrate
        self.retention = Retention(self.archive, self.can_clean)
        legacy_app = "firefox.exe" if saved_mode == "browser" else ""
        for field, fallback in (("app_id", legacy_app), ("microphone_id", "default")):
            saved = self.settings.get(field)
            setattr(self.recorder, field, saved if isinstance(saved, str) and saved.isprintable() else fallback)
        self.catalog = {"apps": [], "microphones": [], "modes": []}
        self.next_sources = 0
        self.check = SoundCheck(home)
        self.saw_check = False
        self.discarding_check = False
        self.hide_after_finish = None
        self.saved_seconds = 0
        self.confirm_until = None
        self.hide_after_confirm = False
        self.save_unconfirmed = False
        self.interrupted_calls = set()
        self.discard_request = None
        self.closing_discards = set()
        self.previous_discard = None
        self.reported_warning = ""
        self.recovery = None
        self.delayed_since = None
        self.restarts = []
        self.resumed_at = None
        self.restart_after = 0
        try:
            self.keys = options.hotkeys or parse_hotkeys(str(self.settings.get("keys", "F5,F4")))
        except ValueError:
            self.keys = ("F5", "F4")
        self.hotkeys = None
        self.no_hotkeys = options.no_hotkeys
        self.explicit_keys = bool(options.hotkeys) or options.no_hotkeys
        self.panel = Panel(window, self.ui_action, self.mode, self.keys, self.settings.get("display", ""))
        if options.no_hotkeys:
            self.panel.shortcut_locked = True
            self.panel.toggle_keys.configure(state="disabled")
            self.panel.update_shortcut()
        self.tray = None
        try:
            self.tray = Tray(self.events)
        except Exception:
            log.exception("Notification area unavailable")
            self.notice("Tray unavailable. You can minimize the recording panel.")
        self.window.protocol("WM_DELETE_WINDOW", self.hide)
        self.done = False
        self.quit_deadline = self.quit_check = 0
        self.next_heartbeat = 0
        self.idle_refresh_at = 0
        self.last_state = None
        if not options.no_hotkeys and (options.hotkeys or self.settings.get("hotkeys") is True):
            self.set_hotkeys(True)
        self.panel.show()
        if not self.settings_path.exists() and not fixtures and not self.explicit_keys:
            self.window.after(200, lambda: self.ui_action("guide"))
        self.window.after(50, self.begin)

    def begin(self):
        self.recorder.attach()
        self.poll()

    def hide(self):
        if self.tray and self.tray.icon.visible:
            self.window.withdraw()
        else:
            self.window.iconify()

    def set_hotkeys(self, enabled):
        if self.hotkeys is not None:
            self.hotkeys.close()
            self.hotkeys = None
        if self.last_notice.endswith("is unavailable. The panel buttons still work."):
            self.last_notice = ""
        if enabled and not self.no_hotkeys:
            registration = Hotkeys(self.keys, self.events)
            if registration.error:
                self.notice(registration.error)
            else:
                self.hotkeys = registration
        self.panel.keys.set(bool(self.hotkeys))
        self.panel.update_shortcut()

    def notice(self, text):
        if text != self.last_notice:
            log.info("%s", text)
            tray = getattr(self, "tray", None)
            if tray and tray.icon.visible and text.startswith(("Transcript ready", "Recording discarded",
                                                               "Transcript needs review", "Recording needs review",
                                                               "Stop unconfirmed.", "Discard unconfirmed.",
                                                               "Stop failed.", "Discard failed.",
                                                               "Transcription failed", "Transcription could not",
                                                               "Recording paused.", "Recording restarted",
                                                               "This call was not recorded.",
                                                               "Saved after restarting",
                                                               "CallCapture cannot record.")):
                try:
                    tray.icon.notify(text, "CallCapture")
                except OSError:
                    log.warning("Windows could not show the notification")
        self.last_notice = text

    def save_options(self, changes):
        self.require_idle()
        previous = self.keys
        chosen = parse_hotkeys(changes["keys"]) if "keys" in changes else previous
        enabled = bool(self.hotkeys)
        requested = changes.get("hotkeys", enabled)
        switch = (chosen != previous or enabled != requested) and not self.explicit_keys
        try:
            if switch:
                self.keys = chosen
                self.set_hotkeys(requested)
                if requested and not self.hotkeys:
                    raise ValueError(self.last_notice)
            if "archive_path" in changes and self.retention.policy:
                self.retention.disable()
            write_json(self.settings_path, {**self.settings, **changes})
        except (ValueError, RuntimeError, OSError):
            if switch:
                self.keys = previous
                self.set_hotkeys(enabled)
            raise
        self.settings.update(changes)
        self.panel.set_keynames(self.keys)
        if "display" in changes:
            self.panel.display = changes["display"]
            if self.window.state() == "normal":
                self.panel.place()
                if self.panel.expanded:
                    self.panel.settings_view.fit()
            if self.history and self.history.window and self.history.window.state() in ("normal", "zoomed"):
                show_dialog(self.history.window, display_work_area(self.panel.display))

    def action_context(self):
        rec = self.recorder
        ready = rec.phase == "idle" or rec.phase.startswith("error:")
        return rec.phase, rec.pending, self.source_problem() if ready else None

    def clear_capture_error(self):
        if self.last_notice == self.capture_error:
            self.last_notice = ""
        self.capture_error = ""
        self.error_context = None

    def capture_failed(self, text, *, temporary=False):
        self.capture_error = text
        self.error_context = self.action_context() if temporary else None
        self.notice(text)
        self.panel.show(activate=False)

    def flag_interruption(self, *, require_file=False):
        if self.save_unconfirmed:
            return
        try:
            self.interrupted_calls = self.archive.new_interruptions()
        except OSError:
            self.interrupted_calls = set()
            log.warning("Cannot identify the interrupted call", exc_info=True)
        if self.interrupted_calls or not require_file:
            self.recorder.interrupted = self.save_unconfirmed = True

    def recording_recovered(self, source):
        # Both History and the interruption dialog can finish a recovery.
        # Older files should neither release nor prolong this interruption.
        if not self.recorder.interrupted:
            return
        if self.interrupted_calls:
            self.interrupted_calls.discard(source)
            if self.interrupted_calls:
                return
        else:
            # If the drive was unavailable at interruption, don't guess which
            # call it was. Wait for a successful review with no calls left.
            try:
                if next(self.archive.interrupted(), None) is not None:
                    return
            except OSError:
                log.warning("Cannot confirm remaining interruptions", exc_info=True)
                return
        self.recorder.interrupted = self.save_unconfirmed = False
        self.recorder.dismiss_error()
        self.clear_capture_error()

    def restart_recorder(self, intent=None):
        """Replace an OBS that cannot write or finish a recording, then finish what was asked."""
        rec = self.recorder
        now = time.monotonic()
        if now < self.restart_after:
            return
        self.restart_after = now + 10
        if intent is None:
            command = rec.pending[0] if rec.pending else None
            if rec.checking:
                intent = "check"
            elif command == "stop" or rec.phase in ("stopping", "save delayed"):
                intent = "save"
            elif command in ("discard", "discard-check") or rec.phase in ("discarding", "discard delayed"):
                intent = "discard"
            elif rec.phase in ("starting", "recording"):
                intent = "resume"
            else:
                intent = "idle"
        self.restarts = [moment for moment in self.restarts if now - moment < 600]
        if intent == "resume" and self.resumed_at is not None and now - self.resumed_at < 120:
            intent = "give up"  # The replacement OBS could not write either.
        elif intent == "idle" and len(self.restarts) >= 3:
            if self.capture_error != CANNOT_RECORD:
                self.capture_failed(CANNOT_RECORD)
            return
        orphans = set()
        if intent in ("resume", "save", "give up"):
            try:
                # The part OBS wrote before it stopped, if any. Its writer
                # closes that file once OBS is gone.
                orphans = self.archive.unconfirmed_calls()
            except OSError:
                log.warning("Cannot identify the unfinished recording", exc_info=True)
        began = rec.started
        try:
            rec.restart()
        except (OSError, ValueError) as error:
            self.capture_failed(str(error))
            return
        self.restarts.append(now)
        self.delayed_since = None
        self.hide_after_finish = self.confirm_until = None
        self.recovery = {"intent": intent, "orphans": orphans, "found": bool(orphans), "began": began,
                         "mode": self.mode, "deadline": now + 60, "next_try": 0, "resumed": False,
                         "saved": False}
        if intent == "idle":
            self.notice(IDLE_RESTART)
        elif intent == "check":
            self.saw_check = self.discarding_check = False
            self.check.failed()
            self.capture_failed(CHECK_STOPPED)
        elif intent == "give up":
            self.capture_failed(CANNOT_RECORD)
        elif intent != "discard":
            self.capture_failed(RESTARTING if intent == "resume" else FINISHING)

    def during_restart(self, action):
        """Apply a recording command that arrives while OBS is being replaced."""
        recovery = self.recovery
        intent = recovery["intent"]
        if recovery["resumed"]:
            return False
        if intent == "resume":
            if action in ("toggle", "save"):
                recovery["intent"] = "save"  # The call ended during the restart.
                self.capture_failed(FINISHING)
            elif action == "discard":
                recovery["intent"] = "discard"
                for source in recovery["orphans"]:
                    try:
                        source.with_suffix(".mkv.discard").write_text("CallCapture F4 discard\n", encoding="utf-8")
                    except OSError:
                        log.warning("Cannot mark the earlier part for discard", exc_info=True)
                recovery["orphans"] = set()
                self.archive.next_scan = 0
                self.clear_capture_error()
            return action in ("toggle", "save", "discard", "start")
        if intent == "idle" and action in ("toggle", "start"):
            # Record as soon as the replacement recorder is ready.
            recovery.update(intent="resume", began=time.time(), deadline=time.monotonic() + 60)
            self.capture_failed(RESTARTING)
            return True
        return False

    def save_earlier_part(self, recovery, now, expired):
        # The file writer outlives OBS just long enough to close what it received.
        if recovery["orphans"] and now >= recovery["next_try"]:
            recovery["next_try"] = now + 1
            for source in sorted(recovery["orphans"]):
                try:
                    self.archive.recover(source, recovery["mode"])
                except OSError:
                    continue  # Still open. Try again.
                except (RuntimeError, ValueError):
                    log.warning("Cannot save the earlier part of the call", exc_info=True)
                    recovery["orphans"].discard(source)
                    self.flag_interruption(require_file=True)
                else:
                    recovery["orphans"].discard(source)
                    recovery["saved"] = True
        if recovery["orphans"] and expired:
            recovery["orphans"] = set()
            self.flag_interruption(require_file=True)

    def settle_recovery(self):
        recovery = self.recovery
        if recovery is None:
            return
        rec = self.recorder
        now = time.monotonic()
        expired = now > recovery["deadline"]
        self.save_earlier_part(recovery, now, expired)
        booted = rec.phase == "idle" and not rec.pending
        if not recovery["resumed"] and not booted:
            if rec.phase == "offline" or expired:
                self.recovery = None
                self.capture_failed(RESTART_FAILED)
            return
        if recovery["intent"] == "resume" and not recovery["resumed"]:
            recovery["resumed"] = True  # Let this Start through during_restart().
            try:
                self.dispatch("start")
            except (OSError, RuntimeError, ValueError) as error:
                recovery["resumed"] = False
                if isinstance(error, ActionUnavailable) and not expired:
                    return  # The new OBS has not listed its sources yet.
                self.recovery = None
                self.capture_failed(f"Recording could not restart. {error}")
                return
            self.resumed_at = now
            if recovery["found"]:
                text = "Recording restarted in a new file. A few seconds of this call are missing."
            elif recovery["began"] is not None:
                lost = max(1, round(time.time() - recovery["began"]))
                text = f"Recording restarted. The first {lost} seconds of this call were not recorded."
            else:
                text = "Recording restarted after the recorder was replaced."
            self.capture_failed(text)
        if recovery["orphans"]:
            return
        self.recovery = None
        if recovery["intent"] == "save":
            self.capture_failed(SAVED_AFTER_RESTART if recovery["saved"] else NOT_RECORDED)
        elif self.capture_error in (RESTARTING, FINISHING):
            self.clear_capture_error()

    def ui_action(self, action):
        try:
            self.dispatch(action)
        except (OSError, RuntimeError, ValueError) as error:
            if action in ("hotkey-toggle", "hotkey-discard", "toggle", "start", "save", "discard",
                          "sound-check", "discard-check", "reconnect"):
                self.capture_failed(str(error), temporary=isinstance(error, ActionUnavailable))
            else:
                self.notice(str(error))
                if action.startswith(("mode-", "select-app:", "select-mic:")):
                    # Tk already displayed the choice. Repeated rejections can
                    # leave both the controller state and the render key equal.
                    self.panel.update(self.state(), force=True)

    def require_idle(self):
        rec = self.recorder
        if rec.pending or rec.quitting or (rec.phase != "idle" and not rec.phase.startswith("error:")):
            raise ActionUnavailable("Try again when the recorder is ready.")

    def can_clean(self):
        rec = self.recorder
        return (rec.phase == "idle" and not rec.pending and not rec.checking and not rec.quitting
                and not self.done and not self.check.playing and not self.check.can_discard
                and not self.archive.worker and not (self.history and self.history.playing))

    def source_problem(self):
        if self.mode not in self.catalog["modes"]:
            return "Waiting for an available capture mode. Refresh the sources."
        if not any(item["id"] == self.recorder.microphone_id for item in self.catalog["microphones"]):
            return "Select an available microphone."
        if self.mode == "system" and not self.catalog.get("output_label"):
            return "Connect a playback device or choose another recording mode."
        if self.mode == "app" and not any(item["id"] == self.recorder.app_id for item in self.catalog["apps"]):
            return "Open your calling app, refresh the sources, and select the app."
        return ""

    def change_source(self, action):
        self.require_idle()
        mode = self.mode
        app_id = self.recorder.app_id
        mic_id = self.recorder.microphone_id
        if action.startswith("mode-"):
            mode = action.removeprefix("mode-")
            if mode == "browser":
                app_id = "firefox.exe"
                mode = "app"
            if mode not in ("app", "mic", "system"):
                raise ValueError("Unknown capture mode.")
        else:
            kind, _, identifier = action.partition(":")
            apps = kind == "select-app"
            choices = self.catalog["apps" if apps else "microphones"]
            if not any(item["id"] == identifier for item in choices):
                raise ValueError("That source is unavailable. Refresh the list and choose again.")
            if apps:
                app_id = identifier
            else:
                mic_id = identifier
        self.check.clear()
        self.saw_check = self.discarding_check = False
        choices = dict(mode=mode, app_id=app_id, microphone_id=mic_id)
        write_json(self.settings_path, {**self.settings, **choices})
        self.settings.update(choices)
        self.mode = mode
        self.recorder.app_id = app_id
        self.recorder.microphone_id = mic_id
        self.last_notice = ""
        self.clear_capture_error()

    def dispatch(self, action):
        self.idle_refresh_at = 0
        shortcut = action in ("hotkey-toggle", "hotkey-discard")
        if shortcut:
            action = action.removeprefix("hotkey-")
        if action in ("toggle", "start", "save", "discard", "discard-check", "sound-check"):
            rec = self.recorder
            rec.tick(self.mode)
            if rec.stalled and self.recovery is None:
                self.restart_recorder()
            if self.recovery is not None and self.during_restart(action):
                return
            self.observe_discard()
            ready = rec.phase == "idle" or rec.phase.startswith("error:")
            if action == "toggle":
                if ready and rec.interrupted:
                    self.flag_interruption()
                    raise ValueError("Save unconfirmed. Review the interrupted call or click Start for a new one.")
                action = "save" if rec.phase in ("recording", "save delayed") else "start"
            if action == "discard" and rec.phase == "idle":
                if self.closing_discards:
                    return  # The previous Discard just reached idle.
                if self.hide_after_finish == "save" or self.confirm_until is not None:
                    # The visible Discard button may be one heartbeat behind OBS.
                    self.hide_after_finish = self.confirm_until = None
                    if rec.command_unconfirmed or rec.interrupted:
                        raise ValueError(DISCARD_UNCONFIRMED)
                    raise ValueError(DISCARD_TOO_LATE)
            if action == "discard" and (rec.checking or ready and (self.saw_check or self.check.can_discard)):
                action = "discard-check"
            if action == "discard-check":
                if ready and not rec.pending and (self.check.can_discard or self.saw_check):
                    unfinished = self.check.sample is None
                    self.check.clear()
                    self.saw_check = self.discarding_check = False
                    self.clear_capture_error()
                    if unfinished and not rec.interrupted:
                        rec.dismiss_error()
                    self.notice("Sound check discarded.")
                    if shortcut:
                        self.hide_after_finish = None
                        self.hide()
                    return
                if rec.checking and self.discarding_check and (rec.pending or rec.phase == "discarding"):
                    return  # A second click can arrive before the panel refreshes.
                if rec.checking and rec.pending and rec.pending[0] == "stop":
                    # Finish closing the MKV before erasing it. Never overwrite the pending Save.
                    self.discarding_check = True
                    self.hide_after_finish = action if shortcut else None
                    return
            if action in ("start", "sound-check") and ready:
                self.hide_after_finish = None
                self.confirm_until = None
                if shortcut:
                    self.panel.show(activate=False)
                problem = self.source_problem()
                if problem:
                    raise ActionUnavailable(problem)
                if action == "start":
                    # A queued shortcut can arrive on the first idle heartbeat,
                    # before the archive has had its first idle scan.
                    self.archive.check_startup_interruptions()
                self.check.stop_playback()
                if getattr(self, "history", None):
                    self.history.stop_playback()
            if action == "sound-check":
                self.require_idle()
                self.check.clear()
            request = None
            if action == "discard" and not ready and not self.discard_request:
                request = self.archive.before_discard(live=rec.phase != "starting")
            self.recorder.dispatch(action, self.mode)
            if action in ("start", "save", "discard"):
                # Only the call that was resumed counts as a repeated failure.
                self.resumed_at = None
            if request:
                self.discard_request = request
                self.closing_discards = set()
            if action in ("start", "sound-check"):
                self.closing_discards.clear()
                self.previous_discard = None
                # A queued Start can run in the very poll that discovered the
                # outcome. Keep it visible without delaying the new call.
                if (self.capture_error in (DISCARD_TOO_LATE, DISCARD_UNCONFIRMED)
                        and (not self.last_state or self.last_state["capture_error"] != self.capture_error)):
                    self.previous_discard = self.capture_error, time.monotonic() + 6
            self.clear_capture_error()
            if action == "start":
                self.save_unconfirmed = False
                self.interrupted_calls = set()
            if action == "discard":
                # Discard can supersede a delayed Save. Like Save, every call
                # discard (F4, the tray, the panel or another program's request)
                # shows its progress and hides once confirmed.
                self.hide_after_finish = action
                self.panel.show(activate=False)
            elif action == "discard-check":
                # Keep the panel for another sound check unless F4 asked.
                self.hide_after_finish = action if shortcut else None
            elif shortcut and action == "save" and rec.checking:
                self.hide_after_finish = "save-check"
            if action == "save" and not rec.checking:
                self.saved_seconds = max(0, int(time.time() - rec.started)) if rec.started else 0
                self.hide_after_finish = "save"
                self.save_unconfirmed = False
                self.panel.show(activate=False)
            if action == "sound-check":
                self.saw_check = True
                self.discarding_check = False
            elif action == "discard-check":
                self.discarding_check = True
            self.last_notice = ""
        elif action == "show":
            self.confirm_until = None
            self.hide_after_finish = None
            self.panel.show()
        elif action.startswith(("mode-", "select-app:", "select-mic:")):
            self.change_source(action)
        elif action == "refresh-sources":
            self.require_idle()
            backend.refresh_sources(self.recorder.control)
            self.next_sources = 0
        elif action == "play-check":
            self.require_idle()
            if self.history:
                self.history.stop_playback()
            self.check.play()
            self.notice("Playing the sound check.")
        elif action in ("shortcuts", "enable-shortcuts"):
            if self.no_hotkeys or (action == "enable-shortcuts" and self.hotkeys):
                return
            self.set_hotkeys(action == "enable-shortcuts" or not bool(self.hotkeys))
            if not self.explicit_keys:
                self.settings["hotkeys"] = bool(self.hotkeys)
                write_json(self.settings_path, self.settings)
        elif action == "storage":
            from storage_ui import show_storage
            from options import show_options
            show_storage(self.window, self.retention, self.recorder.bitrate,
                         settings=lambda: show_options(self, recording=True), display=self.panel.display)
        elif action in ("options", "guide"):
            from options import show_options, show_guide
            if action == "guide":
                show_guide(self)
            else:
                show_options(self)
        elif action == "history":
            from history import History
            if self.history is None:
                self.history = History(self.window, self.archive, self.require_idle, self.recorder.in_call)
            self.check.stop_playback()
            self.history.show(self.panel.display)
        elif action in ("recordings", "transcripts"):
            os.startfile(getattr(self.archive, action))
        elif action == "retry":
            self.archive.retry()
        elif action == "review-interrupted":
            self.require_idle()
            self.archive.review_interrupted(self.window, self.mode)
        elif action == "reconnect":
            if self.recorder.phase not in ("offline", "connection lost", "stop unconfirmed"):
                raise ValueError("Reconnect is available when the dedicated recorder is offline.")
            if self.recorder.phase != "offline":
                if backend.running(self.recorder.obs_root):
                    raise ValueError("The dedicated OBS is still running. Check its tray icon first.")
            self.recorder.attach()
            self.clear_capture_error()
        elif action == "quit":
            if getattr(self, "model_download", None) and not self.model_download.done():
                raise ValueError("Please let the multilingual model finish installing before quitting.")
            if self.recorder.shutdown():
                self.done = True
            else:
                self.quit_deadline = time.monotonic() + 15
                self.quit_check = 0
        else:
            raise ValueError("Unknown CallCapture action.")

    def receive(self):
        while True:
            try:
                self.ui_action(self.events.get_nowait())
            except Empty:
                break
        for path in sorted(self.requests.glob("*.json")):
            try:
                data = read_json(path)
                if time.time() > data["expires"]:
                    raise ValueError("The command expired.")
                action = data["action"]
                if valid_action(action) == "status":
                    raise ValueError("Invalid request.")
                self.dispatch(action)
                result = {"ok": True, "action": action}
            except (OSError, ValueError, RuntimeError, KeyError, TypeError) as error:
                result = {"ok": False, "message": str(error)}
            write_json(path.with_suffix(".result"), result)
            path.unlink(missing_ok=True)

    def state(self):
        rec = self.recorder
        now = time.monotonic()
        previous = self.previous_discard
        return {**self.catalog, "phase": rec.phase, "mode": rec.meter_mode or self.mode,
                "app_id": rec.app_id, "microphone_id": rec.microphone_id,
                "saved_seconds": self.saved_seconds if self.confirm_until is not None else None,
                "save_review": rec.save_review if self.confirm_until is not None else "",
                "capture_error": self.capture_error, "interrupted": rec.interrupted,
                "previous_discard": previous[0] if previous and now < previous[1] else "",
                "save_unconfirmed": self.save_unconfirmed, "can_start": not self.source_problem(), "sound_check": rec.checking,
                "can_replay_check": self.check.sample is not None and not self.check.cleanup_pending,
                "can_discard_check": self.check.can_discard,
                "last_heard": [None if t is None else int(now - t)
                               for t in rec.heard_at],
                "levels": rec.levels, "warning": rec.warning,
                "elapsed": max(0, int(time.time() - rec.started)) if rec.started else 0,
                "hotkeys": list(self.keys) if self.hotkeys else [],
                "worker_pid": self.archive.worker.pid if self.archive.worker else None,
                "worker_input": str(self.archive.job[0]) if self.archive.job else None,
                "last_notice": self.last_notice, "failed_count": self.archive.failed_count,
                "tray_visible": bool(self.tray and self.tray.icon.visible),
                "panel_visible": self.window.state() != "withdrawn", "instance": self.instance,
                "pid": os.getpid()}

    def finish_sound_check(self):
        self.saw_check = False
        if not self.discarding_check and self.check.finish():
            self.notice(self.check.result(self.mode))
            return
        self.discarding_check = False
        try:
            self.check.clear()
        except (OSError, ValueError) as error:
            self.notice(f"Could not discard the sound check. {error}")
        else:
            self.notice("Sound check discarded.")

    def observe_discard(self):
        """Check the result before the archive can consume a receipt or a new call can start."""
        request = self.discard_request
        if request is None:
            return
        rec = self.recorder
        if rec.command_unconfirmed or rec.phase == "offline" or rec.phase.startswith("error:"):
            self.discard_request = None
            return
        if rec.started is not None:
            request.live = True
        if rec.phase != "idle" or rec.pending:
            return
        # An idle acknowledgment means OBS read the command. A delayed Save
        # might already have closed the file by the time Discard arrived.
        self.discard_request = None
        try:
            markers = self.archive.discard_receipts(request)
        except (OSError, ValueError):
            self.hide_after_finish = self.confirm_until = None
            if self.archive.saved_before_discard(request):
                self.capture_failed(DISCARD_TOO_LATE)
            else:
                self.flag_interruption(require_file=True)
                self.capture_failed(DISCARD_UNCONFIRMED)
            return
        self.closing_discards = markers
        if markers:
            self.archive.next_scan = 0

    def settle_shortcut(self):
        self.observe_discard()
        if self.closing_discards:
            # The receipt can be valid while Windows still has the MKV open.
            # Apply the same error handling to the panel, tray and shortcut.
            if self.closing_discards & self.archive.unreadable:
                self.hide_after_finish = None
                if self.capture_error != DISCARD_UNCONFIRMED:
                    self.capture_failed(DISCARD_UNCONFIRMED)
                return
            if any(path.exists() for path in self.closing_discards):
                return
            # A receipt can disappear independently while the file is locked.
            remaining = any(path.with_suffix("").exists() for path in self.closing_discards)
            self.closing_discards.clear()
            if remaining:
                self.hide_after_finish = None
                self.flag_interruption(require_file=True)
                self.capture_failed(DISCARD_UNCONFIRMED)
                return
            if self.capture_error == DISCARD_UNCONFIRMED:
                self.clear_capture_error()
        action = self.hide_after_finish
        if self.confirm_until is not None:
            if time.monotonic() >= self.confirm_until:
                self.confirm_until = None
                if self.hide_after_confirm and self.recorder.phase == "idle" and not self.panel.expanded:
                    self.hide()
            return
        if action is None:
            return
        rec = self.recorder
        if rec.command_unconfirmed or rec.phase.startswith("error:") or rec.phase in (
                "offline", "connection lost", "stop unconfirmed"):
            self.hide_after_finish = None
            if not rec.command_unconfirmed and not rec.interrupted:
                self.panel.show(activate=False)
            return
        if rec.phase != "idle" or rec.pending or self.saw_check:
            return
        self.hide_after_finish = None
        if action == "save":
            # A late Discard still reports "already saved" for three seconds.
            # Hide a clean save at once. A save that needs review stays visible
            # until then, as does a panel with Settings open.
            self.confirm_until = time.monotonic() + 3
            self.hide_after_confirm = bool(rec.save_review or self.capture_error or self.panel.expanded)
            if not self.hide_after_confirm:
                self.hide()
            return
        if action == "discard" and self.panel.expanded:
            return  # Settings was opened while the discard finished.
        if action == "discard-check" and self.check.can_discard:
            return
        if action == "save-check" and (not self.check.sample or self.check.cleanup_pending):
            return
        self.hide()

    def poll(self):
        # The tray and global hotkey threads enqueue actions independently of
        # Tk. Check that queue promptly without doing disk or widget work.
        if time.monotonic() < self.idle_refresh_at and self.events.empty():
            self.window.after(75, self.poll)
            return
        self.idle_refresh_at = 0
        try:
            self.recorder.tick(self.mode)
            now = time.monotonic()
            rec = self.recorder
            if rec.phase in ("save delayed", "discard delayed"):
                self.delayed_since = self.delayed_since or now
            else:
                self.delayed_since = None
            if self.recovery is None and not rec.quitting and (rec.stalled or (
                    self.delayed_since is not None and now - self.delayed_since >= STOP_GRACE)):
                self.restart_recorder()
            self.settle_recovery()
            self.observe_discard()
            if rec.interrupted and not self.save_unconfirmed:
                self.flag_interruption()
                self.panel.show(activate=False)
            if now >= self.next_sources and rec.bound:
                self.catalog = backend.read_sources(rec.control)
                self.next_sources = now + 0.8
            if self.error_context is not None and self.error_context != self.action_context():
                self.clear_capture_error()
            if rec.checking:
                self.saw_check = True
            elif self.saw_check and rec.phase == "idle":
                self.finish_sound_check()
            elif self.saw_check and rec.phase.startswith("error:"):
                self.saw_check = self.discarding_check = False
                self.check.failed()
            if rec.warning != self.reported_warning:
                self.reported_warning = rec.warning
                if rec.warning and self.tray and self.tray.icon.visible:
                    try:
                        self.tray.icon.notify(rec.warning, "CallCapture")
                    except OSError:
                        log.warning("Windows could not show the audio warning")
            self.receive()
            if self.recorder.quitting and now >= self.quit_check:
                if self.recorder.process is not None:
                    closed = self.recorder.process.poll() is not None
                else:
                    closed = not backend.running(self.recorder.obs_root)
                if closed:
                    self.done = True
                elif now >= self.quit_deadline:
                    self.recorder.quitting = False
                    self.recorder.pending = None
                    self.notice("The dedicated OBS did not close. Check its tray icon.")
                self.quit_check = now + 0.5
            if not self.recorder.quitting and not self.done:
                self.archive.tick(self.recorder.phase in ("idle", "offline") or self.recorder.phase.startswith("error:"))
                self.retention.tick()
            self.settle_shortcut()
            state = self.state()
            changed = state != self.last_state
            if changed or state["phase"] == "recording":
                title, _ = self.panel.update(state)
                if self.tray:
                    self.tray.update(title, state)
            if now >= self.next_heartbeat or changed:
                write_json(self.home / "ui-status.json", {**state, "heartbeat": time.time()})
                self.last_state = state
                self.next_heartbeat = now + 0.7
            if (state["phase"] == "idle" and not state["panel_visible"] and not rec.pending
                    and self.hide_after_finish is None and self.confirm_until is None):
                self.idle_refresh_at = now + 0.75
        except Exception:
            log.exception("Controller refresh failed")
            self.notice("A recorder action failed. See the application log.")
        if self.done:
            self.window.quit()
        else:
            self.window.after(75 if self.idle_refresh_at else 150, self.poll)

    def close(self):
        try:
            self.retention.close()
            if self.history:
                self.history.close()
            self.archive.pause()
            self.check.stop_playback()
            if self.done:
                self.check.clear()
            if self.hotkeys:
                self.hotkeys.close()
            if self.tray:
                self.tray.close()
        finally:
            write_json(self.home / "ui-status.json", {"phase": "closed", "heartbeat": time.time()})
            try:
                self.requests.rmdir()
            except OSError:
                # A caller collecting a quit response can briefly retain this directory.
                pass


def main():
    parser = argparse.ArgumentParser(description="CallCapture for Windows")
    parser.add_argument("--home", type=Path, default=Path(os.environ["LOCALAPPDATA"]) / "CallCapture for Windows")
    parser.add_argument("--data", type=Path, help="Archive directory, outside the application home")
    parser.add_argument("--action", type=valid_action, help="Panel command, select-app:ID or select-mic:ID")
    shortcuts = parser.add_mutually_exclusive_group()
    shortcuts.add_argument("--no-hotkeys", action="store_true")
    shortcuts.add_argument("--hotkeys", type=parse_hotkeys, metavar="START,DISCARD",
                           help="Use these global function keys for this session")
    parser.add_argument("--fixture-mic", type=Path, help="Synthetic QA microphone WAV; requires a separate home/data")
    parser.add_argument("--fixture-call", type=Path, help="Synthetic QA call WAV; requires a separate home/data")
    args = parser.parse_args()
    home = args.home.resolve()
    if args.action:
        print(json.dumps(send_action(home, args.action), ensure_ascii=True))
        return
    data = (args.data or documents() / "CallCapture Recordings").resolve()
    if data.is_relative_to(home) or home.is_relative_to(data):
        parser.error("Keep the recordings archive and the application home in separate directories.")
    if bool(args.fixture_mic) != bool(args.fixture_call):
        parser.error("Supply both synthetic fixture WAV paths.")
    if args.fixture_mic:
        default_home = Path(os.environ["LOCALAPPDATA"]) / "CallCapture for Windows"
        if home == default_home.resolve() or not args.data:
            parser.error("Use a separate --home and explicit --data for synthetic tests.")
        if not all(p.is_file() and p.suffix.lower() == ".wav" for p in (args.fixture_mic, args.fixture_call)):
            parser.error("Both synthetic inputs must be existing WAV files.")
        if data == (documents() / "CallCapture Recordings").resolve():
            parser.error("Use a separate synthetic recordings archive.")
    instance = Instance(home)
    try:
        if not instance.first:
            send_action(home, "show")
            return
        logs = home / "logs"
        logs.mkdir(parents=True, exist_ok=True)
        handler = RotatingFileHandler(logs / "application.log", maxBytes=512000, backupCount=2, encoding="utf-8")
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        log.setLevel(logging.INFO)
        log.addHandler(handler)
        import tkinter as tk
        set_app_identity()
        window = tk.Tk()
        window.withdraw()  # Let Panel.show position the initial window before it becomes visible.
        if not args.fixture_mic:
            try:
                prefs = read_json(home / "preferences.json")
            except (OSError, ValueError):
                prefs = {}
            if isinstance(prefs, dict) and prefs.get("archive_path"):
                try:
                    data = validate_location(home, prefs["archive_path"])
                except (OSError, ValueError, TypeError):
                    from tkinter import messagebox
                    if not messagebox.askyesno("Archive unavailable",
                            "Reconnect your archive and restart CallCapture, or open the original archive "
                            "for this session only.\n\nOpen the original archive?\n" + str(data),
                            default="no", parent=window):
                        window.destroy()
                        return
        clear_taskbar = bind_taskbar_relaunch(window)
        app = None
        try:
            app = Controller(window, home, data, args)
            window.mainloop()
        finally:
            if app is not None:
                app.close()
            clear_taskbar()
            window.destroy()
    finally:
        instance.close()


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        log.exception("CallCapture could not complete the request")
        if sys.stderr:
            print(f"CallCapture: {error}", file=sys.stderr)
        elif "--action" not in sys.argv:
            from tkinter import messagebox
            messagebox.showerror("CallCapture for Windows", str(error))
        sys.exit(1)
