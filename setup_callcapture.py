"""Per-user installer for the reviewed CallCapture release bundle."""

import argparse
from contextlib import contextmanager
import ctypes
from ctypes import wintypes
import hashlib
from importlib.metadata import distributions
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import queue
import re
from urllib.request import urlopen
import zipfile


BUNDLE = Path(__file__).resolve().parent
OBS_URL = "https://github.com/obsproject/obs-studio/releases/download/33.0.1/OBS-Studio-33.0.1-Windows-x64.zip"
OBS_SHA = "0d9436451c2d772b33428e3fdae9776f071895c335de17283176306fb72651d3"
MARKER = ".callcapture-install.json"


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


@contextmanager
def verified_obs_archive(source=None):
    with tempfile.TemporaryDirectory(prefix="CallCapture-setup-") as scratch:
        if source is None:
            source = Path(scratch) / "obs.zip"
            with urlopen(OBS_URL, timeout=120) as response, source.open("wb") as output:
                shutil.copyfileobj(response, output, length=1024 * 1024)
        with Path(source).open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != OBS_SHA:
                raise ValueError("OBS archive SHA-256 verification failed.")
            stream.seek(0)
            with zipfile.ZipFile(stream) as archive:
                yield archive


def unused_obs_member(name):
    # Every built-in OBS module is required for startup, including OBS Browser.
    return name.lower().endswith(".pdb")


def extract_obs(archive, destination):
    archive.extractall(destination, members=(member for member in archive.infolist()
                                             if not unused_obs_member(member.filename)))


def checked_file(root, name):
    relative = Path(name)
    if (not name or relative.drive or relative.root or ":" in name or ".." in relative.parts
            or relative == Path(".") or relative.is_reserved()):
        raise ValueError(f"Invalid package file name: {name!r}")
    path = root / relative
    if path.resolve() != path or not path.is_relative_to(root):
        raise ValueError(f"Package file has a redirected path: {name!r}")
    return path


def compression_targets(home, obs_members):
    """Select installed dependencies by vendor archive and wheel records, never by walking user data."""
    minimum = 256 * 1024
    names = ["obs/" + entry.filename for entry in obs_members
             if entry.file_size >= minimum and not unused_obs_member(entry.filename)]
    site = "venv/Lib/site-packages/"
    for distribution in distributions(path=[str(home / site)]):
        for item in distribution.files or ():
            if ((item.size or 0) >= minimum and item.suffix.lower() in (".dll", ".pyd", ".onnx", ".exe")
                    and not item.is_absolute() and ".." not in item.parts):
                names.append(site + str(item))
    names.extend("model/" + name for name in ("model.bin", "tokenizer.json", "config.json", "vocabulary.txt"))
    paths = (checked_file(home, name) for name in names)
    return sorted({path for path in paths if path.is_file()})


def compact_dependencies(paths, progress=print):
    """Ask Windows to store these read-only files compressed. Other filesystems can use normal files."""
    program = Path(os.environ["SystemRoot"]) / "System32/compact.exe"
    available = True
    # Keep each command well inside the Windows command-line length limit.
    for offset in range(0, len(paths), 12):
        try:
            result = subprocess.run([program, "/C", "/Q", "/I", "/EXE:LZX", *paths[offset:offset + 12]],
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                    creationflags=subprocess.CREATE_NO_WINDOW)
        except OSError:
            available = False
            break
        if result.returncode:
            available = False
    if not available:
        progress("Windows could not compress some application files. They remain usable at their normal size.")
    return available


def read_bundle():
    manifest = BUNDLE / "package-files.json"
    if not manifest.is_file():
        raise ValueError("Extract the complete release ZIP into one folder before running Setup.cmd.")
    files = json.loads(manifest.read_text("utf-8"))
    for name, expected in files.items():
        path = checked_file(BUNDLE, name)
        if not path.is_file() or digest(path) != expected:
            raise ValueError(f"The package is incomplete or damaged at {name}. Download a fresh copy.")
    return list(files) + ["package-files.json"]


def shortcut(home, create):
    # -I omits the installer directory from sys.path. Load the bundled shell integration.
    sys.path.insert(0, str(BUNDLE / "app"))
    from windows import known_folder, set_shortcut_identity
    sys.path.pop(0)
    programs = known_folder("A77F5D77-2E2B-44C3-A6A2-ABA601054A51")
    link = programs / "CallCapture for Windows.lnk"
    script = r"""
    $ErrorActionPreference='Stop'
    $p=$env:CC_SHORTCUT_PATH
    $w=New-Object -ComObject WScript.Shell
    $path=Join-Path $env:CC_SHORTCUT_HOME 'venv\Scripts\pythonw.exe'
    if (Test-Path -LiteralPath $p) {
        if ($w.CreateShortcut($p).TargetPath -ne $path) {
            if ($env:CC_SHORTCUT_CREATE -eq '1') { throw 'A different CallCapture shortcut already exists.' }
            exit 0
        }
    }
    if ($env:CC_SHORTCUT_CREATE -eq '1') {
        $s=$w.CreateShortcut($env:CC_SHORTCUT_STAGING)
        $s.TargetPath=$path
        $s.Arguments=('"'+(Join-Path $env:CC_SHORTCUT_HOME 'app\main.py')+'" --home "'+$env:CC_SHORTCUT_HOME+'"')
        $s.WorkingDirectory=$env:CC_SHORTCUT_HOME
        $s.Description='Open the CallCapture recording panel'
        $s.IconLocation=((Join-Path $env:CC_SHORTCUT_HOME 'app\CallCapture.ico')+',0')
        $s.Save()
    } elseif (Test-Path -LiteralPath $p) { Remove-Item -LiteralPath $p }
    """
    env = dict(os.environ, CC_SHORTCUT_HOME=str(home), CC_SHORTCUT_CREATE=str(int(create)),
               CC_SHORTCUT_PATH=str(link))
    command = ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script]
    if not create:
        subprocess.run(command, env=env, check=True, creationflags=subprocess.CREATE_NO_WINDOW)
        return
    # Publish only after the relevant launch command, icon and app identity are all saved.
    with tempfile.TemporaryDirectory(prefix="CallCapture-", dir=programs) as stage:
        staged_link = Path(stage) / link.name
        env["CC_SHORTCUT_STAGING"] = str(staged_link)
        subprocess.run(command, env=env, check=True, creationflags=subprocess.CREATE_NO_WINDOW)
        set_shortcut_identity(staged_link)
        staged_link.replace(link)


def prerequisites():
    if (os.name != "nt" or sys.version_info[:2] != (3, 12) or struct.calcsize("P") != 8
            or os.environ.get("PROCESSOR_ARCHITECTURE", "").upper() != "AMD64"
            or sys.getwindowsversion().build < 19045):
        raise RuntimeError("Use 64-bit Python 3.12 on Windows x64, Windows 10 22H2 or later.")
    import tkinter  # noqa: F401 - check before downloading anything
    import ensurepip  # noqa: F401
    system = Path(os.environ["SystemRoot"]) / "System32"
    if not all((system / dll).is_file() for dll in ("vcruntime140_1.dll", "msvcp140.dll")):
        raise RuntimeError("Install the Microsoft Visual C++ x64 Redistributable from the link in README.md, then run setup again.")


def install(home, add_shortcut, obs_archive, progress=print):
    prerequisites()
    payload = read_bundle()
    if home.is_junction() or home.is_symlink():
        raise ValueError("Choose a new per-user install location.")
    home = home.resolve()
    system_dirs = [Path(os.environ[key]).resolve() for key in ("WINDIR", "PROGRAMFILES", "PROGRAMFILES(X86)")
                   if key in os.environ]
    if not home.name or any(home.is_relative_to(system_dir) for system_dir in system_dirs):
        raise ValueError("Choose a new per-user install location.")
    if home.exists():
        raise ValueError(f"The destination already exists. Choose a new folder or uninstall the existing copy.\n{home}")
    if shutil.disk_usage(next(p for p in home.parents if p.is_dir())).free < 2 * 1024**3:
        raise ValueError("Setup needs at least 2 GiB of free space, plus room for recordings.")
    home.mkdir(parents=True, exist_ok=False)
    made_shortcut = False
    try:
        for name in payload:
            dest = checked_file(home, name)
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(BUNDLE / name, dest)
        progress("Installing a dedicated copy of OBS Studio 33.0.1…")
        obs = home / "obs"
        obs.mkdir()
        with verified_obs_archive(obs_archive) as archive:
            extract_obs(archive, obs)
            obs_members = archive.infolist()
        if not (obs / "bin/64bit/obs64.exe").is_file():
            raise RuntimeError("The official OBS program is missing.")
        (obs / ".callcapture-owned").write_text("CallCapture portable OBS v1\n", encoding="utf-8")
        progress("Creating the private Python environment and verifying dependency downloads…")
        run = dict(check=True, creationflags=subprocess.CREATE_NO_WINDOW)
        subprocess.run([sys.executable, "-I", "-m", "venv", str(home / "venv")], **run)
        python = home / "venv/Scripts/python.exe"
        subprocess.run([str(python), "-I", "-m", "pip", "--isolated", "--disable-pip-version-check",
                        "install", "--no-cache-dir", "--index-url", "https://pypi.org/simple", "--only-binary=:all:",
                        "--require-hashes", "-r", str(home / "requirements-win-x64.txt")], **run)
        progress("Installing the verified English speech model for offline transcription…")
        subprocess.run([str(python), "-I", str(home / "app/install_model.py"),
                        "--destination", str(home / "model")], **run)
        progress("Reducing the installed size of the recorder and offline transcription engine…")
        compact_dependencies(compression_targets(home, obs_members), progress)
        state = {"product": "CallCapture for Windows", "schema": 1, "home": str(home), "shortcut": add_shortcut}
        (home / MARKER).write_text(json.dumps(state), encoding="utf-8")
        if add_shortcut:
            shortcut(home, True)
            made_shortcut = True
        progress(f"Installed in {home}")
    except BaseException:
        if made_shortcut:
            shortcut(home, False)
        shutil.rmtree(home)
        raise


@contextmanager
def mutex(home, component):
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
    kernel.CreateMutexW.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    key = hashlib.sha256(os.path.normcase(str(home)).encode()).hexdigest()
    ctypes.set_last_error(0)
    handle = kernel.CreateMutexW(None, False, "Local\\CallCapture.Windows." + component + key)
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    existing = ctypes.get_last_error() == 183
    try:
        yield existing
    finally:
        kernel.CloseHandle(handle)


def remove(home):
    if home.is_junction() or home.is_symlink():
        raise ValueError("Open Uninstall.cmd in the original installation folder.")
    home = home.resolve()
    with mutex(home, "Removing.") as removing, mutex(home, "") as panel, mutex(home, "Worker.") as worker:
        if removing or panel or worker:
            raise RuntimeError("Quit CallCapture and let any active worker or removal finish, then retry.")
        return remove_files(home)


def require_obs_closed(home):
    # An orphaned private OBS can still own these files. Check before altering anything.
    probe = (
        "$ErrorActionPreference='Stop'\n"
        "$processes = Get-Process | Where-Object ProcessName -eq 'obs64'\n"
        "foreach ($process in $processes) {\n"
        "    if ($process.HasExited) { continue }\n"
        "    $path = $process.Path\n"
        "    if ($path -eq $env:CC_OBS_EXE) { exit 3 }\n"
        "    if (!$path -and !$process.HasExited) { throw 'OBS process path unavailable' }\n"
        "}\n"
        "exit 0"
    )
    check = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", probe],
                           env=dict(os.environ, CC_OBS_EXE=str(home / "obs/bin/64bit/obs64.exe")),
                           creationflags=subprocess.CREATE_NO_WINDOW)
    if check.returncode == 3:
        raise RuntimeError("Close this installation's OBS from its tray menu, then retry.")
    if check.returncode:
        raise RuntimeError("Could not check whether this installation's OBS is running.")


def remove_files(home):
    marker = home / MARKER
    if not marker.is_file():
        raise ValueError("This folder does not contain a completed CallCapture installation.")
    state = json.loads(marker.read_text("utf-8"))
    if (state.get("product"), state.get("schema"), state.get("home")) != ("CallCapture for Windows", 1, str(home)):
        raise ValueError("The installation marker does not match this folder.")
    require_obs_closed(home)
    package_files = json.loads((home / "package-files.json").read_text("utf-8"))
    owned_files = [checked_file(home, name) for name in package_files]
    for name in ("obs", "venv", "model", "Control", "SoundCheck", "requests", "logs", "app", "capture"):
        if (home / name).resolve() != home / name:
            raise ValueError(f"The {name} folder was redirected. Restore the original installation layout.")
    if state["shortcut"]:
        shortcut(home, False)
    for name in ("obs", "venv", "model", "Control"):
        child = home / name
        if child.is_dir() and not child.is_junction() and not child.is_symlink():
            shutil.rmtree(child)
    for path in owned_files:
        path.unlink(missing_ok=True)
    checks = home / "SoundCheck"
    if checks.is_dir():
        for path in checks.iterdir():
            if path.is_file() and path.resolve() == path and (
                    path.name == "Playback.wav" or path.match("Playback-*.wav")
                    or re.fullmatch(r"Check-.*\.mkv(?:\.(?:check|discard))?", path.name)):
                path.unlink()
        if not any(checks.iterdir()):
            checks.rmdir()
    for name in ("preferences.json", "ui-status.json", "capture-session.json", "active.json",
                 "logs/worker.log", "logs/application.log", "logs/application.log.1", "logs/application.log.2"):
        checked_file(home, name).unlink(missing_ok=True)
    inbox = home / "requests"
    if inbox.is_dir():
        for folder in inbox.iterdir():
            if (not re.fullmatch("[a-f0-9]{32}", folder.name) or not folder.is_dir()
                    or folder.is_junction() or folder.is_symlink()):
                continue
            for path in folder.iterdir():
                if path.is_file() and re.fullmatch(r"[a-f0-9]{32}\.(json|result)", path.name):
                    path.unlink()
            if not any(folder.iterdir()):
                folder.rmdir()
    for folder in (inbox, home / "logs"):
        if folder.is_dir() and not any(folder.iterdir()):
            folder.rmdir()
    for folder in ("app", "capture"):
        cache = home / folder / "__pycache__"
        if cache.is_dir() and not cache.is_junction() and not cache.is_symlink():
            shutil.rmtree(cache)
        try:
            (home / folder).rmdir()
        except OSError:
            pass
    (home / "package-files.json").unlink()
    marker.unlink()
    try:
        home.rmdir()
    except OSError:
        print(f"Additional files were retained at {home}.")
        return False
    return True


def gui(home, removing):
    import tkinter as tk
    from tkinter import messagebox, ttk
    root = tk.Tk()
    root.title("CallCapture for Windows")
    root.resizable(False, False)
    if removing:
        root.withdraw()
        if messagebox.askyesno("Remove CallCapture", f"Remove the app, its OBS copy and its model?\n\n{home}\n\nYour recordings and transcripts are kept.", parent=root):
            try:
                complete = remove(home)
                note = "" if complete else f"\n\nAdditional files remain at {home}."
                messagebox.showinfo("CallCapture", "Removal finished. Your recordings and transcripts are kept." + note, parent=root)
            except Exception as error:
                messagebox.showerror("Removal stopped", str(error), parent=root)
                return 1
        return 0
    body = ttk.Frame(root, padding=25)
    body.pack()
    ttk.Label(body, text="Set up CallCapture for Windows", font=("Segoe UI", 17, "bold")).pack(anchor="w")
    ttk.Label(body, text="Record with permission. Get a timestamped transcript on this PC.", padding=(0,5,0,15)).pack(anchor="w")
    ttk.Label(body, text=f"Install for this user in\n{home}\n\nSetup downloads OBS Studio, Python packages and an English speech model.\nAllow at least 2 GiB free for setup. Recording and transcription work offline afterward.", justify="left").pack(anchor="w")
    integrated = tk.BooleanVar(value=True)
    checkbox = ttk.Checkbutton(body, text="Add a Start menu shortcut", variable=integrated)
    checkbox.pack(anchor="w", pady=12)
    status = tk.StringVar(value="Ready to install")
    label = ttk.Label(body, textvariable=status, wraplength=480)
    label.pack(anchor="w", pady=5)
    messages = queue.Queue()
    def poll():
        while not messages.empty():
            action, value = messages.get_nowait()
            if action == "done":
                status.set("Installation complete.")
                button.configure(text="Open CallCapture", state="normal", command=launch)
                root.protocol("WM_DELETE_WINDOW", root.destroy)
                return
            if action == "error":
                status.set("Setup stopped")
                messagebox.showerror("Setup stopped", value, parent=root)
                button.configure(text="Close", state="normal", command=root.destroy)
                root.protocol("WM_DELETE_WINDOW", root.destroy)
                return
            status.set(value)
        root.after(180, poll)
    def launch():
        subprocess.Popen([str(home / "venv/Scripts/pythonw.exe"), str(home / "app/main.py"), "--home", str(home)], cwd=home)
        root.destroy()
    def begin():
        add = integrated.get()
        checkbox.configure(state="disabled")
        button.configure(state="disabled")
        root.protocol("WM_DELETE_WINDOW", lambda: messagebox.showinfo("Setup", "Please let setup finish.", parent=root))
        def run():
            try:
                install(home, add, None, lambda line: messages.put(("progress", line)))
                messages.put(("done", ""))
            except Exception as error:
                messages.put(("error", str(error)))
        threading.Thread(target=run, daemon=False).start()
        poll()
    button = ttk.Button(body, text="Download and install", command=begin)
    button.pack(anchor="e", pady=(12,0))
    root.mainloop()
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=["install", "remove"], nargs="?", default="install")
    parser.add_argument("--home", type=Path, default=Path(os.environ["LOCALAPPDATA"]) / "CallCapture for Windows")
    parser.add_argument("--yes", action="store_true", help="Run the specified operation without an interactive dialog")
    parser.add_argument("--shortcut", action="store_true", help="Create a Start menu shortcut during a command-line installation")
    parser.add_argument("--obs-archive", type=Path, help="Use an existing official archive with the pinned SHA-256")
    args = parser.parse_args()
    if not args.yes:
        return gui(args.home.resolve(), args.operation == "remove")
    if args.operation == "remove":
        remove(args.home)
    else:
        install(args.home, args.shortcut, args.obs_archive)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:
        sys.exit(f"CallCapture setup: {exc}")
