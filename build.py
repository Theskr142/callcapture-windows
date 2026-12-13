"""Assemble the Windows x64 release from a fixed, reviewable file list."""

import hashlib
import json
from pathlib import Path
import zipfile

from app.version import VERSION


ROOT = Path(__file__).resolve().parent
PACKAGE = f"CallCapture-for-Windows-{VERSION}-x64"
FILES = (
    "Setup.cmd", "Start CallCapture.cmd", "Uninstall.cmd", "setup_callcapture.py",
    "README.md", "LICENSE", "THIRD-PARTY.md", "requirements-win-x64.txt",
    "app/main.py", "app/panel.py", "app/recorder.py", "app/runtime.py", "app/windows.py",
    "app/worker.py", "app/install_model.py", "app/soundcheck.py", "app/recovery.py", "app/CallCapture.ico",
    "app/history.py", "app/library.py", "app/playback.py",
    "app/options.py", "app/updates.py", "app/version.py", "app/theme.py",
    "app/speech.py",
    "app/storage.py", "app/storage_ui.py", "app/recycle.py",
    "capture/__init__.py", "capture/backend.py", "capture/obs_control.lua",
    "capture/meter_bridge.dll", "capture/meter_bridge.c", "capture/build-bridge.ps1", "capture/MINGW-NOTICE.txt",
)


def write(archive, name, content):
    entry = zipfile.ZipInfo(PACKAGE + "/" + name, date_time=(2026, 1, 1, 0, 0, 0))
    entry.create_system = 3
    entry.external_attr = 0o100644 << 16
    archive.writestr(entry, content, compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)


def build():
    output = ROOT / "dist"
    output.mkdir(exist_ok=True)
    destination = output / (PACKAGE + ".zip")
    manifest = {}
    temp = destination.with_suffix(".tmp")
    with zipfile.ZipFile(temp, "w") as bundle:
        for name in FILES:
            content = (ROOT / name).read_bytes()
            if name.endswith(".cmd"):
                content = content.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")
            elif not name.endswith((".dll", ".ico")):
                content = content.replace(b"\r\n", b"\n")
            manifest[name] = hashlib.sha256(content).hexdigest()
            write(bundle, name, content)
        write(bundle, "package-files.json", json.dumps(manifest, indent=2, sort_keys=True).encode() + b"\n")
    temp.replace(destination)
    checksum = hashlib.sha256(destination.read_bytes()).hexdigest()
    (output / (destination.name + ".sha256")).write_bytes(f"{checksum}  {destination.name}\n".encode())
    print(f"{checksum}  {destination}")
    return destination


if __name__ == "__main__":
    build()
