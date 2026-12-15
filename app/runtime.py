"""Durable recording receipts, transcript recovery, and local controller messages."""

from dataclasses import dataclass
import json
import logging
import os
from pathlib import Path
import re
import subprocess
import time
import uuid

from windows import delete_when_closed


APP = Path(__file__).resolve().parent
DAY = re.compile(r"\d{4}-\d{2}-\d{2}")
log = logging.getLogger("callcapture")


def atomic_text(path, value):
    temporary = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    try:
        temporary.write_text(value, encoding="utf-8")
        for attempt in range(6):
            try:
                os.replace(temporary, path)
                break
            except PermissionError:
                if attempt == 5:
                    raise
                time.sleep(0.01)
    finally:
        temporary.unlink(missing_ok=True)


def write_json(path, data):
    atomic_text(path, json.dumps(data, ensure_ascii=False))


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def read_completion(marker):
    """Use the same save decision for History, initial transcription and retries."""
    with marker.open(encoding="utf-8") as stream:
        text = stream.read(2049)
    lines = text.splitlines()
    if (len(text) > 2048 or len(lines) not in (2, 3) or lines[0] != "OBS stopped"
            or lines[1] not in ("browser", "app", "system", "mic-only")
            or len(lines) == 3 and (lines[1] != "app" or not lines[2].isprintable() or len(lines[2]) > 260)):
        raise ValueError("Invalid recording completion receipt")
    return ("mic" if lines[1] == "mic-only" else lines[1], *lines[2:])


def current_status(home):
    try:
        status = read_json(home / "ui-status.json")
        if time.time() - status["heartbeat"] > 5 or status["phase"] == "closed":
            return None
        return status
    except (OSError, ValueError, KeyError):
        return None


def send_action(home, action):
    deadline = time.monotonic() + 6
    status = current_status(home)
    if status is None:
        raise RuntimeError("No responding CallCapture panel at this installation.")
    if action == "status":
        return status
    request_id = uuid.uuid4().hex
    folder = home / "requests" / status["instance"]
    response = folder / (request_id + ".result")
    request = folder / (request_id + ".json")
    write_json(request, {"action": action, "expires": time.time() + 5})
    try:
        while time.monotonic() < deadline:
            try:
                result = read_json(response)
            except (FileNotFoundError, PermissionError):
                # Windows can expose the name just before allowing a reader to open it.
                time.sleep(0.05)
                continue
            if not result["ok"]:
                raise RuntimeError(result["message"])
            return result
        raise RuntimeError("The panel did not confirm the command. Check its status before retrying.")
    finally:
        request.unlink(missing_ok=True)
        response.unlink(missing_ok=True)


def validate_location(home, location):
    """An archive is the folder above Recordings and Transcripts, never the program."""
    folder = Path(location)
    if (not folder.is_absolute() or not folder.is_dir() or folder.resolve() != folder
            or folder.is_relative_to(home) or home.is_relative_to(folder)
            or folder.name.lower() in ("recordings", "transcripts", ".callcapture")
            or folder.parent.name.lower() in ("recordings", "transcripts")):
        raise ValueError("Choose an existing archive folder separate from the app and its dated files.")
    for name in ("Recordings", "Transcripts", ".callcapture"):
        child = folder / name
        if child.resolve() != child or (child.exists() and not child.is_dir()):
            raise ValueError("The selected archive contains an invalid or redirected folder.")
    return folder


@dataclass
class DiscardRequest:
    sources: set[Path]
    earlier: set[Path] | None
    live: bool


class Archive:
    def __init__(self, home, data, notice, *, on_recovered=None):
        self.home = home
        self.recordings = (data / "Recordings").resolve()
        self.transcripts = (data / "Transcripts").resolve()
        self.notice = notice
        self.on_recovered = on_recovered
        self.worker = self.job = None
        self.next_scan = 0
        self.retry_after = {}
        self.failed_count = 0
        self.check_interrupted = True
        self.known_interruptions = set()
        self.unreadable = set()
        for folder in (self.recordings, self.transcripts, home / "logs"):
            folder.mkdir(parents=True, exist_ok=True)

    def files(self, suffix):
        return sorted(self.recordings.glob("*/*.mkv." + suffix))

    def pending_receipts(self):
        # Completion receipts survive restarts. Look up finished transcripts one
        # directory at a time instead of resolving three paths for every old call.
        # This snapshot only skips work. Every possible job still goes through paths().
        previous_day = None
        deferred = []
        for marker in self.files("ready"):
            day = marker.parent.name
            if day != previous_day:
                previous_day = day
                finished = set()
                folder = self.transcripts / day
                try:
                    if DAY.fullmatch(day) and folder.resolve() == folder:
                        with os.scandir(folder) as entries:
                            finished = {entry.name for entry in entries
                                        if entry.is_file(follow_symlinks=False)}
                except OSError:
                    pass  # Missing or unreadable folders take the usual per-receipt path.
            if marker.name[:-len(".mkv.ready")] + ".txt" not in finished:
                if marker in self.retry_after:
                    deferred.append(marker)
                else:
                    yield marker
        # Give other calls a turn even when the next scan runs after a
        # backoff has elapsed. Drop jobs completed elsewhere in the meantime.
        self.retry_after = {marker: self.retry_after[marker] for marker in deferred}
        for marker in sorted(deferred, key=self.retry_after.get):
            if self.retry_after[marker] > time.monotonic():
                break
            del self.retry_after[marker]
            yield marker

    def paths(self, marker):
        source = marker.with_suffix("")
        target = self.transcripts / source.parent.name / (source.stem + ".txt")
        # Validate the dated path and exclude redirected files or directories.
        if (source.parent.parent != self.recordings or not DAY.fullmatch(source.parent.name)
                or source.suffix.lower() != ".mkv"
                or any(p.resolve() != p for p in (marker, source, target))):
            raise ValueError("Recording receipt points outside the dated archive")
        return source, target

    def inspect_error(self, marker):
        if marker not in self.unreadable:
            self.unreadable.add(marker)
            log.exception("Unreadable or invalid recording receipt: %s", marker.name)
            self.notice("A recording receipt needs review. See the application log.")

    def before_discard(self, live):
        # A live call normally has a file but no receipt yet. Preflight
        # cancellation can finish without creating either one.
        try:
            sources = self.unconfirmed_calls()
            earlier = set() if sources else set(self.files("discard"))
            return DiscardRequest(sources, earlier, live)
        except OSError:
            # Still send the stop command. Do not claim an older receipt.
            log.warning("Cannot identify the call before Discard", exc_info=True)
            return DiscardRequest(set(), None, live)

    def saved_before_discard(self, request):
        if len(request.sources) != 1:
            return False
        source, = request.sources
        ready = source.with_suffix(".mkv.ready")
        try:
            self.paths(ready)
            read_completion(ready)
            return source.is_file() and not source.with_suffix(".mkv.discard").exists()
        except (OSError, ValueError):
            return False

    def discard_receipts(self, request):
        if request.earlier is None:
            raise ValueError("Unknown recording at discard")
        if request.sources:
            markers = {source.with_suffix(".mkv.discard") for source in request.sources}
        else:
            markers = set(self.files("discard")) - request.earlier
        if not markers and (request.live or self.unconfirmed_calls()):
            raise ValueError("Missing discard receipt")
        for marker in markers:
            self.discard_source(marker)
        return markers

    def discard_source(self, marker):
        source, target = self.paths(marker)
        if (marker.read_text(encoding="utf-8").splitlines() != ["CallCapture F4 discard"]
                or target.exists() or target.with_suffix(".txt.lock").exists()
                or any(source.with_suffix(".mkv." + tag).exists() for tag in
                       ("ready", "failed", "no-transcript", "no-audio", "recovered", "recycled"))):
            raise ValueError("Conflicting discard receipt")
        return source

    def process_discards(self):
        for marker in self.files("discard"):
            try:
                source = self.discard_source(marker)
                self.unreadable.discard(marker)
                if delete_when_closed(source):
                    marker.unlink()
                    self.notice("Recording discarded.")
            except (OSError, ValueError):
                self.inspect_error(marker)

    def finish_worker(self):
        code = self.worker.poll()
        if code is None:
            return
        source, target = self.job
        self.worker = self.job = None
        if code == 75:
            retry = time.monotonic() + 4
            self.retry_after[source.with_suffix(".mkv.ready")] = retry
            # The worker also returns 75 for an installation-wide lock.
            # Retain the global backoff unless this output is busy.
            self.next_scan = 0 if target.with_suffix(".txt.lock").exists() else retry
        elif code == 0 and target.is_file():
            try:
                with target.open(encoding="utf-8") as stream:
                    header = stream.read(2048).splitlines()
                problem = next((line for line in header if line.startswith(
                    ("Track check:", "[No speech detected]"))), "")
            except (OSError, UnicodeError):
                problem = "Could not check the completed text."
            if problem:
                self.notice(f"Transcript needs review · {target.name} · {problem}")
            else:
                self.notice(f"Transcript ready · {target.name}")
        elif target.exists():
            self.notice("Transcript needs review. Another copy appeared during transcription and was kept.")
        elif source.exists():
            atomic_text(source.with_suffix(".mkv.failed"), str(code))
            self.notice("Transcription failed. Audio saved. Choose Retry transcripts to try again.")

    def start_worker(self, source, target, mode, app_name=None):
        python = self.home / "venv/Scripts/python.exe"
        command = [str(python), str(APP / "worker.py"), "--input", str(source),
                   "--output", str(target), "--model", str(self.home / "model"), "--mode", mode,
                   "--speech-settings", str(self.home / "preferences.json")]
        if app_name:
            command.append("--app-name=" + app_name)
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            with (self.home / "logs/worker.log").open("ab") as output:
                self.worker = subprocess.Popen(
                    command, stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.STDOUT,
                    creationflags=subprocess.CREATE_NO_WINDOW | subprocess.BELOW_NORMAL_PRIORITY_CLASS)
            self.job = source, target
            self.notice(f"Transcribing · {source.stem}")
        except OSError:
            log.exception("Worker could not start")
            atomic_text(source.with_suffix(".mkv.failed"), "launch failed")
            self.notice("Transcription could not start. Check setup, then choose Retry transcripts.")

    def tick(self, allow_discard):
        if self.worker is not None:
            self.finish_worker()
        if allow_discard:
            self.check_startup_interruptions()
        if time.monotonic() < self.next_scan:
            return
        self.next_scan = time.monotonic() + 2
        if allow_discard:
            self.process_discards()
        self.failed_count = sum(1 for _ in self.retryable())
        if self.worker is not None:
            return
        for marker in self.pending_receipts():
            try:
                source, target = self.paths(marker)
                if (target.exists() or not source.is_file() or source.with_suffix(".mkv.failed").exists()
                        or source.with_suffix(".mkv.discard").exists()):
                    continue
                details = read_completion(marker)
                self.unreadable.discard(marker)
                self.start_worker(source, target, *details)
                return
            except (OSError, ValueError):
                self.inspect_error(marker)

    def retryable(self):
        for marker in self.files("failed"):
            try:
                source, target = self.paths(marker)
                ready = source.with_suffix(".mkv.ready")
                if (marker.is_file() and source.is_file() and not target.exists()
                        and ready.is_file() and ready.resolve() == ready
                        and not source.with_suffix(".mkv.discard").exists()):
                    read_completion(ready)
                    self.unreadable.discard(marker)
                    yield source
            except (OSError, ValueError):
                self.inspect_error(marker)

    def retry_one(self, source):
        if source not in self.retryable():
            raise ValueError("This call has no failed transcript to retry. Refresh the list.")
        source.with_suffix(".mkv.failed").unlink()
        self.next_scan = 0
        self.notice("Queued for retry · " + source.stem)

    def retry(self):
        count = 0
        for source in self.retryable():
            try:
                source.with_suffix(".mkv.failed").unlink()
                count += 1
            except OSError:
                self.inspect_error(source.with_suffix(".mkv.failed"))
        self.next_scan = 0
        self.notice(f"Queued for retry · {count}")

    def interrupted(self):
        # Skip finished calls cheaply, even in a large pre-existing archive.
        for day in self.recordings.iterdir():
            if not DAY.fullmatch(day.name) or not day.is_dir() or day.resolve() != day:
                continue
            with os.scandir(day) as entries:
                names = {entry.name.lower(): entry.name for entry in entries}
            for name in sorted(names):
                if name.endswith(".mkv") and not any(name + suffix in names for suffix in
                        (".ready", ".discard", ".failed", ".no-transcript", ".no-audio", ".recovered", ".recycled")):
                    source = day / names[name]
                    try:
                        _, target = self.paths(source.with_suffix(".mkv.ready"))
                        if source.is_file() and not target.exists():
                            yield source
                    except (OSError, ValueError):
                        continue

    def check_startup_interruptions(self):
        if not self.check_interrupted:
            return
        self.check_interrupted = False
        try:
            if self.new_interruptions():
                self.notice("Recording needs review. Open Settings → More → Review interrupted recordings.")
        except OSError:
            log.warning("Cannot check for earlier interruptions", exc_info=True)

    def unconfirmed_calls(self):
        """Find new files without consuming the baseline used during recovery."""
        return set(self.interrupted()) - self.known_interruptions

    def new_interruptions(self):
        """Compare with the last idle startup or interruption, never scan on each Start."""
        current = set(self.interrupted())
        added = current - self.known_interruptions
        self.known_interruptions = current
        return added

    def recover(self, source, mode):
        from recovery import recover
        queued = recover(self, source, mode)
        self.next_scan = 0
        self.known_interruptions.discard(source)
        self.notice("Recovered for transcription · " + queued.stem)
        if self.on_recovered:
            self.on_recovered(source)

    def review_interrupted(self, window, mode):
        from recovery import review
        review(window, self, mode)

    def pause(self):
        if self.worker is not None and self.worker.poll() is None:
            # Windows venvs can start a redirector with the actual interpreter
            # as its child. Use the PID of our still-open Popen handle and wait
            # for its tree to exit before releasing the installation mutex.
            terminate = Path(os.environ["SystemRoot"]) / "System32/taskkill.exe"
            result = subprocess.run(
                [str(terminate), "/PID", str(self.worker.pid), "/T", "/F"],
                stdin=subprocess.DEVNULL, capture_output=True, timeout=10,
                creationflags=subprocess.CREATE_NO_WINDOW)
            if result.returncode != 0 and self.worker.poll() is None:
                raise OSError("Could not pause this installation’s transcription worker.")
            self.worker.wait(timeout=5)
        self.worker = self.job = None
