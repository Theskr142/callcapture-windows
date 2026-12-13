"""Exercise the extracted release's maintenance CLI on the disposable CI install."""

import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main(bundle, home):
    scratch = home.parent
    if (scratch.parent != Path(tempfile.gettempdir()).resolve()
            or not scratch.name.startswith("callcapture-packaged-") or home.name != "installed app"
            or not bundle.is_relative_to(scratch / "unpacked")):
        raise ValueError("This check requires the disposable Windows release test installation.")
    manifest = home / "package-files.json"
    readme = home / "README.md"
    prefs = home / "preferences.json"
    recording = scratch / "test archive" / "Recordings" / "test.mkv"
    if prefs.exists() or (home / ".callcapture-maintenance").exists():
        raise ValueError("Expected a fresh install.")
    prefs.write_text('{"mode":"mic"}', encoding="utf-8")
    recording.parent.mkdir(parents=True)
    recording.write_bytes(b"synthetic archive fixture")
    protected = {path: digest(path) for path in (prefs, recording, home / ".callcapture-install.json")}
    # Represent an older release without modifying the extracted ZIP or executable code.
    old = json.loads(manifest.read_text("utf-8"))
    readme.write_text("Older synthetic release", encoding="utf-8")
    old["README.md"] = digest(readme)
    manifest.write_text(json.dumps(old), encoding="utf-8")
    old_hashes = (digest(manifest), digest(readme))
    new_hashes = (digest(bundle / manifest.name), digest(bundle / readme.name))
    for action in ("update", "rollback", "update"):
        subprocess.run([sys.executable, "-I", str(bundle / "setup_callcapture.py"),
                        action, "--yes", "--home", str(home)], check=True, timeout=180)
        expected = old_hashes if action == "rollback" else new_hashes
        if (digest(manifest), digest(readme)) != expected:
            raise RuntimeError(f"Wrong installed version after {action}.")
        if any(digest(path) != expected_hash for path, expected_hash in protected.items()):
            raise RuntimeError(f"Settings, installation identity or archive changed during {action}.")
    prefs.unlink()
    print("Verified packaged update, manual rollback and update again. Settings and archive preserved.")


if __name__ == "__main__":
    main(*(Path(arg).resolve() for arg in sys.argv[1:]))
