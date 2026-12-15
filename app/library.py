"""Local call history. Only titles and favorites survive closing the library."""

from dataclasses import dataclass
from pathlib import Path
import re
import sqlite3

from runtime import DAY, read_completion, read_json, write_json
from windows import Instance


STAMP = re.compile(r"^\[(\d{2,}):([0-5]\d):([0-5]\d(?:\.\d+)?) to [\d:.]+\]\s*")
CALL_TIME = re.compile(r"^Call-(\d\d)-(\d\d)-(\d\d)(.*)$", re.IGNORECASE)


def metadata_path(root):
    path = Path(root).resolve() / ".callcapture" / "library.json"
    if path.resolve() != path or path.is_symlink() or path.parent.is_junction():
        raise ValueError("The library metadata was redirected. Check the archive folder.")
    return path


def read_metadata(root):
    """Return a validated mapping. Missing metadata is normal for an older archive."""
    path = metadata_path(root)
    try:
        data = read_json(path)
    except FileNotFoundError:
        return {}
    if not isinstance(data, dict):
        raise ValueError("The call library metadata needs repair.")
    for key, fields in data.items():
        day, _, name = key.partition("/")
        if (not DAY.fullmatch(day) or not name or "/" in name or "\\" in name
                or not isinstance(fields, dict) or not isinstance(fields.get("favorite", False), bool)
                or not isinstance(fields.get("title", ""), str)):
            raise ValueError("The saved call names or favorites need review.")
    return data


def set_metadata(root, key, **changes):
    """Write one change at a time, retaining other sessions' edits and original file names."""
    path = metadata_path(root)
    lock = Instance(path)
    try:
        if not lock.first:
            raise ValueError("Another window is editing this library. Try again.")
        data = read_metadata(root)
        fields = data.setdefault(key, {})
        fields.update(changes)
        if not fields.get("favorite") and not fields.get("title"):
            del data[key]
        path.parent.mkdir(exist_ok=True)
        write_json(path, data)
    finally:
        lock.close()


def timestamp(line):
    match = STAMP.match(line)
    if match:
        hours, minutes, seconds = match.groups()
        return int(hours) * 3600 + int(minutes) * 60 + float(seconds)
    return None


def match_spans(text, query):
    """Find the index's case-insensitive matches in the original displayed text."""
    needle = query.strip().casefold()
    if not needle:
        return
    folded = text.casefold()
    # Most folds preserve string length. For expansions such as ß -> ss,
    # translate both ends back to the original characters before highlighting.
    positions = None
    if len(folded) != len(text):
        positions = [i for i, char in enumerate(text) for _ in char.casefold()]
    cursor = 0
    while (found := folded.find(needle, cursor)) >= 0:
        cursor = found + len(needle)
        if positions is None:
            yield found, cursor
        else:
            last = positions[cursor - 1]
            yield positions[found], last + 1
            # A one-letter search should visit an expanded character only once.
            while cursor < len(positions) and positions[cursor] == last:
                cursor += 1


@dataclass(frozen=True)
class Call:
    key: str
    source: Path | None
    transcript: Path | None
    title: str
    favorite: bool
    status: str

    @property
    def label(self):
        return self.title or self.key.split("/", 1)[1]

    @property
    def when(self):
        day, name = self.key.split("/", 1)
        match = CALL_TIME.match(name)
        return day + "   " + ":".join(match.groups()[:3]) if match else day


def checked_path(path):
    if path.resolve() != path or not path.is_file():
        raise ValueError("This file has moved or is unavailable. Refresh the library.")
    return path


def dated_files(folder, suffix, cancelled):
    for day in folder.iterdir():
        if cancelled():
            return
        if not DAY.fullmatch(day.name) or not day.is_dir() or day.resolve() != day:
            continue
        for path in day.glob("*" + suffix):
            if cancelled():
                return
            if path.is_file() and not path.is_symlink():
                yield f"{day.name}/{path.stem}", path


def call_status(source, transcript, text, active):
    if not source:
        return "Transcript only"
    if transcript:
        if "[No speech detected]" in text or "Track check:" in text:
            return "Check audio"
        return "Complete"
    if source == active:
        return "Transcribing"
    if source.with_suffix(".mkv.no-transcript").exists():
        return "Audio only"
    if source.with_suffix(".mkv.recovered").exists():
        return "Original"
    ready = source.with_suffix(".mkv.ready")
    failed = source.with_suffix(".mkv.failed")
    if not ready.exists():
        # These markers also exclude an MKV from Archive.interrupted().
        if failed.exists() or any(source.with_suffix(tag).exists() for tag in (".mkv.no-audio", ".mkv.recycled")):
            return "Check files"
        return "Unconfirmed"
    try:
        read_completion(checked_path(ready))
        if failed.exists():
            checked_path(failed)
            return "Failed"
        return "Queued"
    except (OSError, ValueError):
        return "Check files"


class Library:
    """This rebuildable SQLite index lives only in the library thread."""

    def __init__(self, archive):
        self.archive = archive
        self.calls = {}
        self.index = sqlite3.connect(":memory:")
        self.index.execute("CREATE TABLE calls (id TEXT PRIMARY KEY, search TEXT, favorite INTEGER, body TEXT)")

    def close(self):
        self.index.close()

    def scan(self, active=None, cancelled=lambda: False):
        metadata = read_metadata(self.archive.recordings.parent)
        recordings = dict(dated_files(self.archive.recordings, ".mkv", cancelled))
        transcripts = dict(dated_files(self.archive.transcripts, ".txt", cancelled))
        calls = {}
        with self.index:
            self.index.execute("DELETE FROM calls")
            for key in sorted(recordings.keys() | transcripts.keys(), reverse=True):
                if cancelled():
                    return
                source, target = recordings.get(key), transcripts.get(key)
                if source and source.with_suffix(".mkv.discard").exists():
                    continue
                try:
                    text = checked_path(target).read_text(encoding="utf-8-sig") if target else ""
                    status = call_status(source, target, text, active)
                except (OSError, ValueError):
                    text = ""
                    status = "Unreadable"
                fields = metadata.get(key, {})
                call = Call(key, source, target, fields.get("title", ""), fields.get("favorite", False), status)
                calls[key] = call
                search = "\n".join((key, call.when, call.title, text)).casefold()
                self.index.execute("INSERT INTO calls VALUES (?, ?, ?, ?)", (key, search, call.favorite, text))
        self.calls = calls

    def search(self, query="", favorites=False):
        rows = self.index.execute(
            "SELECT id FROM calls WHERE instr(search, ?) AND favorite >= ? ORDER BY id DESC",
            (query.strip().casefold(), int(favorites)))
        return [self.calls[key] for key, in rows]

    def body(self, key):
        row = self.index.execute("SELECT body FROM calls WHERE id = ?", (key,)).fetchone()
        return row[0] if row else ""
