"""Check the footprint of the fresh Windows installation before its first launch."""

import ctypes
from ctypes import wintypes
from pathlib import Path
import os
import subprocess
import sys
import tempfile


def stored_bytes(path):
    get_size = ctypes.WinDLL("kernel32", use_last_error=True).GetCompressedFileSizeW
    get_size.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(wintypes.DWORD)]
    get_size.restype = wintypes.DWORD
    high = wintypes.DWORD()
    ctypes.set_last_error(0)
    low = get_size(str(path), ctypes.byref(high))
    if low == 0xFFFFFFFF and ctypes.get_last_error():
        raise ctypes.WinError(ctypes.get_last_error())
    return high.value << 32 | low


def check(home):
    for name in ("obs", "venv", "model"):
        total = sum(p.stat().st_size for p in (home / name).rglob("*") if p.is_file())
        print(f"{name} installed bytes before filesystem compression: {total}")
        if name == "obs":
            assert 0 < total < 490 * 1024**2, "Unexpected OBS payload size"
    assert (home / "obs/core/obs-browser/obs-browser.dll").is_file()
    assert (home / "obs/core/win-wasapi/win-wasapi.dll").is_file()
    browser = home / "obs/core/obs-browser/libcef.dll"
    actual = stored_bytes(browser)
    print(f"Installed browser library: {browser.stat().st_size} logical bytes, {actual} stored bytes")
    # Compare with a file on the same volume, including on systems where Windows
    # executable compression is unavailable and setup should still work.
    with tempfile.TemporaryDirectory(dir=home.parent) as directory:
        probe = Path(directory) / "compression-probe.bin"
        probe.write_bytes(bytes(range(256)) * 4096)
        try:
            subprocess.run([Path(os.environ['SystemRoot']) / 'System32/compact.exe', '/C', '/EXE:LZX', probe],
                           capture_output=True, check=True, creationflags=subprocess.CREATE_NO_WINDOW)
        except (OSError, subprocess.CalledProcessError):
            return
        if stored_bytes(probe) < probe.stat().st_size // 2:
            assert 0 < actual < browser.stat().st_size * 0.9, "Supported compression was not applied at setup"


if __name__ == "__main__":
    check(Path(sys.argv[1]))
