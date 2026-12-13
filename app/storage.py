"""Storage estimates and archive-scoped, opt-in recycling of completed calls."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date, timedelta
import logging
import re
import shutil
import stat
import time

from library import STAMP, metadata_path, read_metadata
from recycle import recycle
from runtime import DAY, read_json, write_json
from windows import Instance


DAYS = (0, 30, 60, 90, 180)
CALL = re.compile(r"Call-(?:[01]\d|2[0-3])-[0-5]\d-[0-5]\d(?: \(\d+\))?(?:-recovered)?")
log = logging.getLogger("callcapture")


@dataclass(frozen=True)
class Rules:
    audio: int = 0
    text: int = 0

    def __post_init__(self):
        if any(type(n) is not int or n not in DAYS for n in (self.audio, self.text)):
            raise ValueError("Choose a supported retention period.")


@dataclass(frozen=True)
class Item:
    key: str
    marker: str
    receipt: tuple
    audio: tuple | None
    text: tuple | None
    due: tuple

    @property
    def size(self):
        return sum(getattr(self, kind)[2] for kind in self.due)


@dataclass(frozen=True)
class Preview:
    scope: tuple
    rules: Rules
    items: tuple


def _stat(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise ValueError("Linked files and folders are excluded from cleanup.")
    return info


def _directory(folder):
    info = _stat(folder)
    if not info or not stat.S_ISDIR(info.st_mode) or folder.resolve(strict=True) != folder:
        raise ValueError("Check the recording and transcript folders before continuing.")
    return info.st_dev, info.st_ino


def scope(archive):
    root = archive.recordings.parent
    if (archive.recordings != root / "Recordings" or archive.transcripts != root / "Transcripts"):
        raise ValueError("Cleanup requires one archive with its original folders.")
    return (str(root), *_directory(root), *_directory(archive.recordings), *_directory(archive.transcripts))


def _stamp(path):
    info = _stat(path)
    if not info:
        return None
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or not info.st_size:
        raise ValueError("Unsupported file.")
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


def _paths(archive, key):
    day, name = key.split("/")
    if not DAY.fullmatch(day) or not CALL.fullmatch(name):
        raise ValueError("Invalid recording name.")
    return archive.recordings / day / (name + ".mkv"), archive.transcripts / day / (name + ".txt")


def _has_partial(text):
    # Both legacy name.txt.partial and unique name.txt.<random>.partial files
    # indicate an unfinished write. Propagate directory listing errors.
    prefix = text.name.casefold() + "."
    return any(child.name.casefold().startswith(prefix) and child.suffix.casefold() == ".partial"
               for child in text.parent.iterdir())


def _required_metadata(root):
    # The library treats a missing favorites file as an empty legacy archive.
    # Once automatic cleanup is enabled, a missing or changing file is unsafe.
    path = metadata_path(root)
    _directory(path.parent)
    before = _stamp(path)
    if not before:
        raise ValueError("Restore the call library before automatic cleanup.")
    favorites = read_metadata(root)
    if _stamp(path) != before:
        raise ValueError("The call library changed during cleanup.")
    return favorites


def _candidate(archive, key, rules, favorites):
    if favorites.get(key, {}).get("favorite"):
        return None
    audio, text = _paths(archive, key)
    _directory(audio.parent)
    _directory(text.parent)
    if ((archive.job and audio == archive.job[0]) or _stat(text.with_suffix(".txt.lock"))
            or _has_partial(text)
            or any(_stat(audio.with_suffix(".mkv." + suffix))
                   for suffix in ("failed", "discard", "recovered", "recycled"))):
        return None
    media, transcript = _stamp(audio), _stamp(text)
    # Only the matching explicit receipt makes a missing half intentional.
    status = []
    for name in ("ready", "no-transcript", "no-audio"):
        marker = audio.with_suffix(".mkv." + name)
        receipt = _stamp(marker)
        if receipt:
            status.append((name, marker, receipt))
    if len(status) != 1:
        return None
    name, marker, receipt = status[0]
    if (bool(media) != (name != "no-audio") or bool(transcript) != (name != "no-transcript")
            or receipt[2] > 2048):
        return None
    lines = marker.read_text(encoding="utf-8").splitlines()
    if (len(lines) not in (2, 3) or lines[0] != "OBS stopped"
            or lines[1] not in ("browser", "app", "system", "mic-only")
            or len(lines) == 3 and (lines[1] != "app" or not lines[2].isprintable() or len(lines[2]) > 260)):
        return None
    if transcript:
        with text.open(encoding="utf-8-sig") as stream:
            header = stream.read(4096)
        if (not header.startswith("Recording: " + audio.name + "\n")
                or "Track check:" in header or "[No speech detected]" in header
                or not any(STAMP.match(line) for line in header.splitlines())):
            return None
    # A copied or recently revised call cannot age out based on its folder alone.
    latest = max(stamp[3] for stamp in (media, transcript, receipt) if stamp)
    age = min(time.time() - latest / 1e9, (date.today() - date.fromisoformat(audio.parent.name)).days * 86400)
    due = tuple(kind for kind, stamp in (("audio", media), ("text", transcript))
                if stamp and getattr(rules, kind) and age >= getattr(rules, kind) * 86400)
    if due:
        return Item(key, name, receipt, media, transcript, due)


def preview(archive, rules, cancelled=lambda: False, *, automatic=False):
    identity = scope(archive)
    root = archive.recordings.parent
    favorites = _required_metadata(root) if automatic else read_metadata(root)
    items = []
    minimum = min(filter(bool, (rules.audio, rules.text)), default=None)
    if minimum:
        oldest = (date.today() - timedelta(days=minimum)).isoformat()
        for day in archive.recordings.iterdir():
            if not DAY.fullmatch(day.name) or day.name > oldest:
                continue
            try:
                _directory(day)
            except ValueError:
                continue
            keys = {day.name + "/" + path.name.split(".mkv.")[0] for path in day.iterdir()
                    if path.suffix in (".ready", ".no-transcript", ".no-audio") and ".mkv." in path.name}
            for key in sorted(keys):
                if cancelled():
                    raise ValueError("Cleanup paused. Preview again when the recorder is ready.")
                try:
                    item = _candidate(archive, key, rules, favorites)
                except (ValueError, OSError):
                    continue  # Do not include any inaccessible/incomplete call.
                if item:
                    items.append(item)
    return Preview(identity, rules, tuple(sorted(items, key=lambda item: item.key)))


def _move(archive, item, kind):
    audio, text = _paths(archive, item.key)
    original = audio if kind == "audio" else text
    old = audio.with_suffix(".mkv." + item.marker)
    suffix = ("no-audio" if kind == "audio" else "no-transcript") if item.marker == "ready" else "recycled"
    new = audio.with_suffix(".mkv." + suffix)
    # Withdraw .ready BEFORE moving text. A crash cannot cause regeneration.
    old.rename(new)  # on Windows an existing target is never overwritten
    try:
        recycle(original, getattr(item, kind))
    except Exception:
        if _stamp(original) == getattr(item, kind):
            new.rename(old)
        raise
    return Item(item.key, suffix, item.receipt, None if kind == "audio" else item.audio,
                None if kind == "text" else item.text, tuple(k for k in item.due if k != kind))


def apply(archive, plan, selected, allowed, *, automatic=False):
    """Recheck each selected file and its companion under the library writer lock."""
    selected = sorted(set(selected))
    total = sum(len(plan.items[index].due) for index in selected)
    moved = 0
    for index in selected:
        item = plan.items[index]
        for kind in item.due:
            if not allowed():
                return moved, total - moved
            try:
                if scope(archive) != plan.scope:
                    return moved, total - moved
                root = archive.recordings.parent
                lock = Instance(metadata_path(root))
                try:
                    if not lock.first:
                        break
                    try:
                        favorites = _required_metadata(root) if automatic else read_metadata(root)
                    except (OSError, ValueError):
                        log.warning("Storage cleanup paused. Check the call library.", exc_info=True)
                        return moved, total - moved
                    if item != _candidate(archive, item.key, plan.rules, favorites) or not allowed():
                        break
                    item = _move(archive, item, kind)
                    moved += 1
                finally:
                    lock.close()
            except (OSError, ValueError):
                log.warning("Cleanup skipped an unavailable or changed call.", exc_info=True)
                break
    return moved, total - moved


def usage(archive):
    """Logical file sizes. Avoid following junctions, account for a nested archive once."""
    def size(folder):
        _directory(folder)
        total = 0
        for child in folder.iterdir():
            if child in (archive.recordings, archive.transcripts):
                continue
            info = child.lstat()
            if info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                continue
            if stat.S_ISDIR(info.st_mode):
                total += size(child)
            elif stat.S_ISREG(info.st_mode):
                total += info.st_size
        return total

    return (size(archive.home), size(archive.recordings), size(archive.transcripts),
            shutil.disk_usage(archive.recordings).free)


def hours(free, bitrate):
    # Three AAC tracks plus an allowance for the black frame and MKV overhead.
    return max(0, free - 512 * 1024**2) / ((3 * bitrate + 32) * 1000 / 8 * 3600)


class Retention:
    """One in-process worker, dormant unless a preview or automatic run is requested."""
    def __init__(self, archive, allow_cleanup):
        self.archive = archive
        self.allow_cleanup = allow_cleanup
        self.path = archive.home / "retention.json"
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="Storage")
        self.closed = False
        self.dashboard = self.pending = self.policy = None
        self.next_run = time.monotonic() + 60
        try:
            if _stat(self.path):
                saved = read_json(self.path)
                if isinstance(saved, dict) and saved.get("automatic") is True:
                    policy = Preview(scope(archive), Rules(saved["audio"], saved["text"]), ())
                    if saved == self._consent(policy) and policy.rules != Rules():
                        self.policy = policy
        except (OSError, KeyError, ValueError, TypeError):
            log.warning("Automatic cleanup is off. Review storage settings.")

    @staticmethod
    def _consent(plan):
        return {"automatic": True, "archive": list(plan.scope), "audio": plan.rules.audio,
                "text": plan.rules.text, "version": 1}

    def enable(self, plan):
        if plan.rules == Rules() or scope(self.archive) != plan.scope or not self.ready():
            raise ValueError("Preview this archive when the recorder is ready.")
        root = self.archive.recordings.parent
        path = metadata_path(root)
        lock = Instance(path)
        try:
            if not lock.first:
                raise ValueError("Another window is editing this library. Try again.")
            path.parent.mkdir(exist_ok=True)
            _directory(path.parent)
            if _stat(path) is None:
                write_json(path, {})
            _required_metadata(root)
            write_json(self.path, self._consent(plan))
        finally:
            lock.close()
        self.policy = Preview(plan.scope, plan.rules, ())
        self.next_run = time.monotonic() + 60

    def disable(self):
        write_json(self.path, {"automatic": False})
        self.policy = None

    def ready(self):
        return not self.closed and not self.archive.worker and not self.archive.job and self.allow_cleanup()

    def _automatic(self, policy):
        def allowed():
            return self.policy is policy and self.dashboard is None and self.ready()

        if not allowed():
            return 0, 0
        if scope(self.archive) != policy.scope or read_json(self.path) != self._consent(policy):
            raise ValueError("Storage location or consent changed.")
        try:
            plan = preview(self.archive, policy.rules, lambda: not allowed(), automatic=True)
        except ValueError:
            if not allowed():
                return 0, 0  # a new recording or a dashboard takes priority
            raise
        if plan.scope != policy.scope:
            raise ValueError("Archive changed during preview.")
        return apply(self.archive, plan, range(len(plan.items)), allowed, automatic=True)

    def tick(self):
        if self.pending and self.pending.done():
            result, self.pending = self.pending, None
            try:
                moved, skipped = result.result()
                if moved or skipped:
                    self.archive.notice(f"Storage · {moved} files sent to Recycle Bin, {skipped} skipped.")
            except Exception:
                log.warning("Storage cleanup paused.", exc_info=True)
                self.archive.notice("Storage cleanup paused. Review Storage settings.")
        if (self.policy and not self.pending and not self.dashboard
                and time.monotonic() >= self.next_run and self.ready()):
            self.next_run = time.monotonic() + 86400
            self.pending = self.pool.submit(self._automatic, self.policy)

    def close(self):
        self.closed = True
        self.pool.shutdown(wait=False, cancel_futures=True)
