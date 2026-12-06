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

from runtime import Archive, read_json, send_action, write_json
from windows import documents, Hotkeys, Instance, parse_hotkeys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

log = logging.getLogger("callcapture")
ACTIONS = ("status", "show", "start", "save", "discard", "retry", "quit", "mode-mic",
           "mode-browser", "reconnect")


class Controller:
    def __init__(self, window, home, data, options):
        from panel import Panel, Tray
        from recorder import Recorder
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
        self.mode = self.settings.get("mode", "browser")
        if self.mode not in ("browser", "mic"):
            self.mode = "browser"
        self.last_notice = ""
        self.archive = Archive(home, data, self.notice)
        fixtures = (options.fixture_mic, options.fixture_call) if options.fixture_mic else None
        self.recorder = Recorder(home, self.archive.recordings, fixtures, self.notice)
        self.keys = options.hotkeys or ("F5", "F4")
        self.hotkeys = None
        self.no_hotkeys = options.no_hotkeys
        self.explicit_keys = bool(options.hotkeys) or options.no_hotkeys
        self.panel = Panel(window, self.ui_action, self.mode, self.keys)
        if options.no_hotkeys:
            self.panel.toggle_keys.configure(state="disabled")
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
        self.last_state = None
        if not options.no_hotkeys and (options.hotkeys or self.settings.get("hotkeys") is True):
            self.set_hotkeys(True)
        self.panel.show()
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
        if enabled and not self.no_hotkeys:
            registration = Hotkeys(self.keys, self.events)
            if registration.error:
                self.notice(registration.error)
            else:
                self.hotkeys = registration
        self.panel.keys.set(bool(self.hotkeys))

    def notice(self, text):
        if text != self.last_notice:
            log.info("%s", text)
            tray = getattr(self, "tray", None)
            if tray and tray.icon.visible and text.startswith(("Transcript ready", "Recording discarded",
                                                               "Transcription failed", "Transcription could not")):
                try:
                    tray.icon.notify(text, "CallCapture")
                except OSError:
                    log.warning("Windows could not show the notification")
        self.last_notice = text

    def ui_action(self, action):
        try:
            self.dispatch(action)
        except (OSError, RuntimeError, ValueError) as error:
            self.notice(str(error))

    def dispatch(self, action):
        if action in ("toggle", "start", "save", "discard"):
            self.recorder.tick(self.mode)
            self.recorder.dispatch(action, self.mode)
            self.last_notice = ""
        elif action == "show":
            self.panel.show()
        elif action in ("mode-mic", "mode-browser"):
            if self.recorder.pending or self.recorder.phase != "idle" and not self.recorder.phase.startswith("error:"):
                raise ValueError("Change the audio source when the recorder is ready.")
            self.mode = action.removeprefix("mode-")
            self.settings["mode"] = self.mode
            write_json(self.settings_path, self.settings)
        elif action == "shortcuts":
            self.set_hotkeys(not bool(self.hotkeys))
            if not self.explicit_keys:
                self.settings["hotkeys"] = bool(self.hotkeys)
                write_json(self.settings_path, self.settings)
        elif action in ("recordings", "transcripts"):
            os.startfile(getattr(self.archive, action))
        elif action == "retry":
            self.archive.retry()
        elif action == "reconnect":
            if self.recorder.phase not in ("offline", "connection lost", "stop unconfirmed"):
                raise ValueError("Reconnect is available when the dedicated recorder is offline.")
            if self.recorder.phase != "offline":
                from capture import backend
                if backend.running(self.recorder.obs_root):
                    raise ValueError("The dedicated OBS is still running. Check its tray icon first.")
            self.recorder.attach()
        elif action == "quit":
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
                if action not in ACTIONS or action == "status":
                    raise ValueError("Invalid request.")
                self.dispatch(action)
                result = {"ok": True, "action": action}
            except (OSError, ValueError, RuntimeError, KeyError, TypeError) as error:
                result = {"ok": False, "message": str(error)}
            write_json(path.with_suffix(".result"), result)
            path.unlink(missing_ok=True)

    def state(self):
        rec = self.recorder
        return {"phase": rec.phase, "mode": rec.meter_mode or self.mode,
                "levels": rec.levels, "warning": rec.warning,
                "elapsed": max(0, int(time.time() - rec.started)) if rec.started else 0,
                "hotkeys": list(self.keys) if self.hotkeys else [],
                "worker_pid": self.archive.worker.pid if self.archive.worker else None,
                "worker_input": str(self.archive.job[0]) if self.archive.job else None,
                "last_notice": self.last_notice, "failed_count": self.archive.failed_count,
                "tray_visible": bool(self.tray and self.tray.icon.visible),
                "panel_visible": self.window.state() != "withdrawn", "instance": self.instance,
                "pid": os.getpid()}

    def poll(self):
        try:
            self.recorder.tick(self.mode)
            self.receive()
            now = time.monotonic()
            if self.recorder.quitting and now >= self.quit_check:
                if self.recorder.process is not None:
                    closed = self.recorder.process.poll() is not None
                else:
                    from capture import backend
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
            state = self.state()
            title, color = self.panel.update(state)
            if self.tray:
                self.tray.update(title, color)
            if now >= self.next_heartbeat or state != self.last_state:
                write_json(self.home / "ui-status.json", {**state, "heartbeat": time.time()})
                self.last_state = state
                self.next_heartbeat = now + 0.7
        except Exception:
            log.exception("Controller refresh failed")
            self.notice("A recorder action failed. See the application log.")
        if self.done:
            self.window.quit()
        else:
            self.window.after(150, self.poll)

    def close(self):
        try:
            self.archive.pause()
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
    parser.add_argument("--action", choices=ACTIONS, help="Send a command to a running panel")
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
        window = tk.Tk()
        app = None
        try:
            app = Controller(window, home, data, args)
            window.mainloop()
        finally:
            if app is not None:
                app.close()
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
