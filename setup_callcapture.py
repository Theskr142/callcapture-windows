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
MANIFEST = "package-files.json"
MAINTENANCE = ".callcapture-maintenance"
RUNTIMES = ("obs", "venv")
MODEL_FILES = ("model/model.bin", "model/config.json", "model/tokenizer.json", "model/vocabulary.txt")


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


def install_runtime(home, obs_archive, progress):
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
        install_runtime(home, obs_archive, progress)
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


@contextmanager
def maintenance_lock(home):
    if home.is_junction() or home.is_symlink():
        raise ValueError("Select the original installation folder, without a junction or symlink.")
    home = home.resolve()
    with mutex(home, "Removing.") as removing, mutex(home, "") as panel, mutex(home, "Worker.") as worker:
        if removing or panel or worker:
            raise RuntimeError("Quit CallCapture and let any active worker or removal finish, then retry.")
        yield home


def remove(home):
    with maintenance_lock(home) as locked:
        return remove_files(locked)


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


def installed_state(home):
    marker = checked_file(home, MARKER)
    if not marker.is_file():
        raise ValueError("This folder does not contain a completed CallCapture installation.")
    state = json.loads(marker.read_text("utf-8"))
    if (state.get("product"), state.get("schema"), state.get("home")) != ("CallCapture for Windows", 1, str(home)):
        raise ValueError("The installation marker does not match this folder.")
    require_obs_closed(home)
    for name in ("obs", "venv", "model", "Control", "SoundCheck", "requests", "logs", "app", "capture"):
        if (home / name).resolve() != home / name:
            raise ValueError(f"The {name} folder was redirected. Restore the original installation layout.")
    return state


def require_deletable(path):
    """Ask for Windows DELETE access without changing the file."""
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateFileW.restype = wintypes.HANDLE
    kernel.CreateFileW.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                                   wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE)
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    handle = kernel.CreateFileW(str(path), 0x10000, 7, None, 3, 0, None)
    if handle == wintypes.HANDLE(-1).value:
        raise PermissionError(f"Close any program using {path.name}, then retry setup.")
    kernel.CloseHandle(handle)


def remove_startup(home):
    # Older installations did not offer a startup shortcut.
    if not (BUNDLE / "app/windows.py").is_file():
        return
    sys.path.insert(0, str(BUNDLE / "app"))
    try:
        import windows
        if hasattr(windows, "startup_enabled") and windows.startup_enabled(home):
            windows.set_startup(home, None, False)
    finally:
        sys.path.pop(0)


def maintenance_root(home, *, create):
    root = checked_file(home, MAINTENANCE)
    owner = checked_file(root, "owner")
    if root.exists():
        if not owner.is_file() or owner.read_text("utf-8") != str(home):
            raise ValueError("Unrecognized CallCapture maintenance directory. Check its contents.")
    elif create:
        root.mkdir()
        owner.write_text(str(home), encoding="utf-8")
    return root


def discard_backup(folder):
    # Move a completed record out of the recovery path atomically. A locked
    # leftover must never be mistaken for an interrupted update on next launch.
    root = folder.parent
    with tempfile.TemporaryDirectory(dir=root, ignore_cleanup_errors=True) as retired:
        folder.replace(Path(retired) / "old")
    # Older uninstallers have no concept of this directory after rollback.
    if list(root.iterdir()) == [root / "owner"]:
        (root / "owner").unlink()
        root.rmdir()


def replace_file(source, target):
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as temp:
        pending = Path(temp.name)
    try:
        shutil.copyfile(source, pending)
        pending.replace(target)
    finally:
        pending.unlink(missing_ok=True)


def package_target(home, name):
    # A package manifest may only replace program files. Preferences, indexes,
    # archive locations and other user-created files are never update targets.
    path = checked_file(home, name)
    if path.parent in (home / "app", home / "capture"):
        return path
    if name in (MANIFEST, "Setup.cmd", "Start CallCapture.cmd", "Uninstall.cmd", "setup_callcapture.py",
                "requirements-win-x64.txt", "README.md", "THIRD-PARTY.md", "LICENSE"):
        return path
    raise ValueError(f"Unexpected installer target: {name}")


def save_previous(home, folder, names, rebuild):
    # Publish the recovery record before replacing the first program file.
    files = {}
    for name in sorted(names):
        target = checked_file(home, name) if name in MODEL_FILES else package_target(home, name)
        files[name] = None
        if target.exists():
            require_deletable(target)
            copy = checked_file(folder, name)
            copy.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(target, copy)
            files[name] = digest(copy)
    record = {"home": str(home), "files": files, "runtime": {}}
    if rebuild:
        record["runtime"] = {name: (home / name).is_dir() for name in RUNTIMES}
    (folder / "backup.json").write_text(json.dumps(record), encoding="utf-8")


def restore_previous(home, folder, *, pending=None):
    record = json.loads(checked_file(folder, "backup.json").read_text("utf-8"))
    if record["home"] != str(home) or not set(record["runtime"]).issubset(RUNTIMES):
        raise ValueError("The rollback copy belongs to a different installation.")
    targets = {}
    for name, expected in record["files"].items():
        target = checked_file(home, name) if name in MODEL_FILES else package_target(home, name)
        if expected is not None and digest(checked_file(folder, name)) != expected:
            raise ValueError(f"Damaged rollback file: {name}")
        if target.is_file():
            require_deletable(target)
        targets[name] = target
    if pending is not None:
        # A damaged previous copy must not block subsequent repair or update.
        folder.replace(pending)
        folder = pending
    for name, existed in record["runtime"].items():
        backup = checked_file(folder, name)
        # An absent backup can mean setup stopped before this rename, or
        # recovery already restored this directory before being interrupted.
        if existed and not backup.exists():
            continue
        current = checked_file(home, name)
        if current.is_dir():
            shutil.rmtree(current)
        if existed:
            backup.replace(current)
    for name, target in targets.items():
        if record["files"][name] is None:
            target.unlink(missing_ok=True)
        else:
            replace_file(folder / name, target)


def verify_runtime(home):
    python = checked_file(home, "venv/Scripts/python.exe")
    for name in ("obs/bin/64bit/obs64.exe", "obs/.callcapture-owned", "venv/Scripts/pythonw.exe", *MODEL_FILES):
        if not checked_file(home, name).is_file():
            raise ValueError(f"Missing {name}. Choose Repair in Setup.")
    # Isolated mode excludes the current directory, user packages and PYTHONPATH.
    probe = """
import av, numpy, tkinter, pystray, PIL, faster_whisper, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import install_model
for name, expected in install_model.FILES.items():
    if not install_model.verify(Path(sys.argv[2]) / name, expected):
        sys.exit("Damaged model file: " + name)
"""
    try:
        subprocess.run([str(python), "-I", "-B", "-c", probe, str(home / "app"), str(home / "model")],
                       check=True, creationflags=subprocess.CREATE_NO_WINDOW, timeout=90)
    except (OSError, subprocess.SubprocessError) as error:
        raise RuntimeError("The Python runtime or speech model needs repair. Choose Repair in Setup.") from error


def maintain(home, operation, obs_archive=None, progress=print):
    with maintenance_lock(home) as home:
        installed_state(home)
        root = maintenance_root(home, create=False)
        pending = checked_file(root, "pending")
        previous = checked_file(root, "previous")
        if pending.exists():
            progress("Recovering an interrupted setup…")
            restore_previous(home, pending)
            discard_backup(pending)
            progress("Recovered the previous installation. Run setup again to make any further changes.")
            return
        if operation == "rollback":
            if not previous.exists():
                raise ValueError("No previous version is available.")
            progress("Restoring the previous version…")
            restore_previous(home, previous, pending=pending)
            discard_backup(pending)
            return

        prerequisites()
        payload = set(read_bundle())
        manifest_hash = digest(BUNDLE / MANIFEST)
        expected = json.loads((BUNDLE / MANIFEST).read_text("utf-8"))
        if not {"app/main.py", "setup_callcapture.py", "requirements-win-x64.txt"}.issubset(expected):
            raise ValueError("Extract the complete release ZIP and run Setup again.")
        manifest = checked_file(home, MANIFEST)
        try:
            old = json.loads(manifest.read_text("utf-8"))
            if not isinstance(old, dict):
                raise ValueError("Invalid installation manifest.")
        except (FileNotFoundError, ValueError):
            if operation != "repair":
                raise ValueError("The installation manifest needs repair. Choose Repair from a fresh release ZIP.")
            old = {name: None for name in expected}
        for name in payload - set(old) - {MANIFEST}:
            if package_target(home, name).exists():
                raise ValueError(f"An unrelated file occupies the update location: {name}")
        if operation == "update":
            for name, existing_hash in old.items():
                existing = package_target(home, name)
                if not existing.is_file() or digest(existing) != existing_hash:
                    raise ValueError(f"The installed {name} has changed. Choose Repair in Setup.")
            if old == expected:
                verify_runtime(home)
                progress("This release is already installed.")
                return
        # A new dependency lock or OBS pin requires a new private runtime.
        previous_setup = checked_file(home, "setup_callcapture.py")
        old_setup = previous_setup.read_text("utf-8", errors="replace") if previous_setup.is_file() else ""
        changed_pins = (old.get("requirements-win-x64.txt") != digest(BUNDLE / "requirements-win-x64.txt")
                        or f'OBS_SHA = "{OBS_SHA}"' not in old_setup)
        rebuild = operation == "repair" or changed_pins
        if rebuild and shutil.disk_usage(home).free < 2 * 1024**3:
            raise ValueError("Repair needs at least 2 GiB of free space.")
        if rebuild and Path(sys.executable).resolve().is_relative_to(home):
            raise ValueError("Start Setup.cmd with the system Python to repair this installation.")
        names = set(old) | payload
        if rebuild:
            names.update(MODEL_FILES)
        progress("Verifying the release and saving a rollback copy…")
        maintenance_root(home, create=True)
        with tempfile.TemporaryDirectory(dir=root) as scratch:
            stage = Path(scratch)
            save_previous(home, stage, names, rebuild)
            stage.replace(pending)
        try:
            for name in sorted(payload):
                target = package_target(home, name)
                if BUNDLE != home:
                    replace_file(BUNDLE / name, target)
                if digest(target) != expected.get(name, manifest_hash):
                    raise ValueError(f"Could not verify installed file {name}.")
            for name in set(old) - payload:
                package_target(home, name).unlink(missing_ok=True)
            if rebuild:
                for name in RUNTIMES:
                    runtime = checked_file(home, name)
                    if runtime.is_dir():
                        runtime.replace(pending / name)
                install_runtime(home, obs_archive, progress)
            progress("Checking the recorder and transcription dependencies…")
            verify_runtime(home)
        except BaseException:
            progress("Setup stopped. Restoring the previous installation…")
            restore_previous(home, pending)
            discard_backup(pending)
            raise
        if operation == "repair" and not changed_pins and old == json.loads(manifest.read_text("utf-8")):
            # Clean repairs do not replace the last known working version.
            discard_backup(pending)
        else:
            if previous.exists():
                discard_backup(previous)
            pending.replace(previous)


def remove_files(home):
    state = installed_state(home)
    marker = home / MARKER
    package_files = json.loads(checked_file(home, MANIFEST).read_text("utf-8"))
    owned_files = [checked_file(home, name) for name in package_files]
    maintenance = maintenance_root(home, create=False)
    # Check file sharing before dismantling the app. A running log viewer can
    # otherwise strand a partial install without its removal entry point.
    for path in [*owned_files, marker, home / MANIFEST, *(home / "logs").glob("*.log*")]:
        if path.is_file():
            require_deletable(path)
    checks = home / "SoundCheck"
    if checks.is_dir():
        for path in checks.iterdir():
            if path.is_file() and path.resolve() == path and (
                    path.name == "Playback.wav" or path.match("Playback-*.wav")
                    or re.fullmatch(r"Check-.*\.mkv(?:\.(?:check|discard))?", path.name)):
                path.unlink()
        if not any(checks.iterdir()):
            checks.rmdir()
    for name in ("preferences.json", "retention.json", "ui-status.json", "capture-session.json", "active.json",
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
    if state["shortcut"]:
        shortcut(home, False)
    remove_startup(home)
    for folder in ("app", "capture"):
        cache = home / folder / "__pycache__"
        if cache.is_dir() and not cache.is_junction() and not cache.is_symlink():
            shutil.rmtree(cache)
    for name in ("obs", "venv", "model", "Control"):
        child = home / name
        if child.is_dir():
            shutil.rmtree(child)
    if maintenance.exists():
        shutil.rmtree(maintenance)
    # Keep shell integration and the removal entry points until last.
    last = [home / name for name in ("app/windows.py", "setup_callcapture.py", "Uninstall.cmd")]
    for path in owned_files:
        if path not in last:
            path.unlink(missing_ok=True)
    for path in last:
        if path in owned_files:
            path.unlink(missing_ok=True)
    for folder in ("app", "capture"):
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


def launch_installed(home):
    args = [str(home / "venv/Scripts/pythonw.exe"), str(home / "app/main.py"), "--home", str(home)]
    session = checked_file(home, "capture-session.json")
    if session.exists():
        saved = json.loads(session.read_text("utf-8"))
        recordings = Path(saved["recordings"])
        if saved.get("fixtures") or not recordings.is_absolute() or recordings.name != "Recordings":
            raise ValueError("Use the original shortcut to reopen this customized installation.")
        args.extend(["--data", str(recordings.parent)])
    subprocess.Popen(args, cwd=home)


def gui(home, operation):
    import tkinter as tk
    from tkinter import messagebox, ttk

    root = tk.Tk()
    root.withdraw()
    root.title("CallCapture for Windows")
    # Setup also runs with isolated Python before CallCapture's dependencies exist.
    sys.path.insert(0, str(BUNDLE / "app"))
    try:
        import theme
        from version import VERSION
    except ImportError:
        messagebox.showerror("Setup files missing", "Extract the complete CallCapture ZIP, then run Setup.cmd "
                             "from the extracted folder. Choose Repair if CallCapture is already installed.",
                             parent=root)
        root.destroy()
        return 1
    finally:
        sys.path.pop(0)
    theme.configure(root)
    icon = BUNDLE / "app/CallCapture.ico"
    if icon.is_file():
        try:
            root.iconbitmap(str(icon))
        except tk.TclError:
            pass  # A damaged icon should not prevent repair.
    integrated = tk.BooleanVar(root, True)
    messages = queue.Queue()
    busy = False
    result = 0
    removing = operation == "remove"
    width = min(root.winfo_pixels("5.1i"), root.winfo_screenwidth() - 100)
    gutter = root.winfo_pixels("0.19i")
    actions_area = None

    def close():
        if busy:
            messagebox.showinfo("CallCapture", "Please let this step finish before closing the window.", parent=root)
        else:
            root.destroy()

    root.protocol("WM_DELETE_WINDOW", close)
    root.bind("<Escape>", lambda event: close())

    def page(title, subtitle, symbol):
        nonlocal actions_area
        for child in root.winfo_children():
            child.destroy()
        header = theme.header(root, title, subtitle, icon=symbol)
        header.pack(fill="x")
        actions_area = ttk.Frame(root)
        actions_area.pack(side="bottom", fill="x")
        content = theme.ScrollBody(root, lambda: root.winfo_screenheight() - 100
                                   - header.winfo_reqheight() - actions_area.winfo_reqheight())
        content.pack(fill="both", expand=True)
        body = ttk.Frame(content.body, padding=gutter)
        body.pack(fill="both", expand=True)
        return body

    def text(body, value, style="Body.TLabel", pad=(0, 0), indent=0):
        field = ttk.Label(body, text=value, style=style, justify="left", wraplength=width - indent)
        field.pack(anchor="w", padx=(indent, 0), pady=pad)

    def read_only(parent, value, lines, wrap="word"):
        field = tk.Text(parent, wrap=wrap, width=48, height=lines, padx=9, pady=6, relief="flat",
                        bg=theme.PAPER, fg=theme.INK, font=(theme.FONT, 9), takefocus=True,
                        highlightcolor=theme.ACCENT, highlightbackground=theme.PAPER)
        field.insert("1.0", value)
        field.configure(state="disabled")
        # The Text class consumes Tab even when read-only. Keep keyboard navigation available.
        def move(event):
            target = field.tk_focusPrev() if event.state & 1 else field.tk_focusNext()
            target.focus_set()
            return "break"
        field.bind("<Tab>", move)
        return field

    def footer(caption, action, *, cancel="Cancel", destructive=False):
        bar = ttk.Frame(actions_area)
        bar.pack(fill="x", padx=gutter, pady=(0, gutter))
        primary = ttk.Button(bar, text=caption, style="Danger.TButton" if destructive else "Start.TButton",
                             command=action)
        primary.pack(side="right")
        if cancel:
            secondary = ttk.Button(bar, text=cancel, command=close)
            secondary.pack(side="left", padx=(0, 8))
            if destructive:
                secondary.focus_set()
        return primary

    def choose():
        nonlocal result
        result = 0
        existing = (home / MARKER).is_file()
        interrupted = existing and (home / MAINTENANCE / "pending").exists()
        actions = {"install": "Download and install", "update": "Update", "repair": "Repair",
                   "rollback": "Roll back", "remove": "Remove CallCapture"}
        if removing:
            body = page("Remove CallCapture?", "Uninstall from this Windows account", "trash")
            text(body, "Your recordings and transcripts stay in place.", "Section.TLabel")
            text(body, "This removes CallCapture, its settings, its copy of OBS Studio and downloaded speech "
                 "models. Finish any active call and quit CallCapture first.", pad=(6, 0))
            choices = ["remove"]
        elif interrupted:
            body = page("Resume setup", "An earlier update was interrupted", "recover")
            text(body, "Restore the previous installation first. Your settings and saved calls stay in place. "
                 "After recovery, run Setup again to update.")
            actions["rollback"] = "Recover installation"
            choices = ["rollback"]
        elif existing:
            body = page("Manage CallCapture", "Keep your settings, shortcuts and saved calls", "settings")
            text(body, "Finish your call, let transcription finish and quit CallCapture before continuing.")
            choices = ["repair"] if home == BUNDLE else ["update", "repair"]
            if (home / MAINTENANCE / "previous").exists():
                choices.append("rollback")
        else:
            body = page("Set up CallCapture", f"Windows  ·  Version {VERSION}", "wave")
            text(body, "Before you start", "Section.TLabel")
            text(body, "Allow at least 2 GiB of free space and stay connected while setup downloads OBS Studio, "
                 "Python packages and the English speech model.", pad=(6, 0))
            text(body, "After setup, recording and transcription work offline.", "Muted.TLabel", (6, 0))
            choices = ["install"]

        selected = tk.StringVar(root, operation if operation in choices else choices[0])
        descriptions = {
            "update": f"Install version {VERSION} and keep a copy of your previous version.",
            "repair": "Download the recorder and Python packages again and check the speech model. Allow 2 GiB free.",
            "rollback": "Return to the previous version saved on this PC.",
        }
        if existing and not interrupted and not removing:
            for choice in choices:
                radio = ttk.Radiobutton(body, text=actions[choice], value=choice, variable=selected,
                                        command=lambda: primary.configure(text=actions[selected.get()]))
                radio.pack(anchor="w", pady=(10, 1))
                text(body, descriptions[choice], "Muted.TLabel", indent=root.winfo_pixels("0.25i"))
        text(body, "Installation folder", "Section.TLabel", (gutter, 6))
        read_only(body, str(home), 2, "char").pack(fill="x")
        if choices == ["install"]:
            ttk.Checkbutton(body, text="Add a Start menu shortcut", variable=integrated).pack(anchor="w", pady=(12, 0))
        primary = footer(actions[selected.get()], lambda: begin(selected.get(), interrupted),
                         destructive=removing)

    def launch():
        try:
            launch_installed(home)
        except (OSError, ValueError, KeyError, TypeError) as error:
            messagebox.showerror("Could not open CallCapture", str(error), parent=root)
            return
        root.destroy()

    def finish(choice, interrupted, note):
        if choice == "remove":
            body = page("CallCapture removed", "Your recordings and transcripts are still available.", "check")
            if note:
                text(body, note)
            footer("Close", close, cancel=None)
            return
        title = {"install": "Ready to record", "update": "Update complete",
                 "repair": "Repair complete", "rollback": "Previous version restored"}[choice]
        if interrupted:
            title = "Recovery complete"
        elif note == "This release is already installed.":
            title = "Release already installed"
        body = page(title, "CallCapture for Windows", "check")
        if interrupted:
            text(body, "Run Setup again when you’re ready to update.")
        elif choice == "install":
            text(body, "Open CallCapture to choose your audio sources and try a sound check. "
                 "Get permission before recording.")
        else:
            text(body, "Your settings, shortcuts and saved calls are in place.")
        footer("Open CallCapture", launch, cancel="Close")

    def failed(error):
        nonlocal result
        result = 1
        body = page("Removal stopped" if removing else "Setup stopped",
                    "Review the issue before trying again.", "recover")
        message = ttk.Frame(body)
        message.pack(fill="x")
        details = read_only(message, error, 6)
        scrollbar = ttk.Scrollbar(message, command=details.yview)
        details.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side="right", fill="y")
        details.pack(fill="x")
        footer("Review options", choose, cancel="Close")

    def begin(choice, interrupted):
        nonlocal busy
        if busy:
            return
        busy = True
        add = integrated.get()
        title = {"install": "Installing CallCapture", "update": "Updating CallCapture",
                 "repair": "Repairing CallCapture", "rollback": "Restoring CallCapture",
                 "remove": "Removing CallCapture"}[choice]
        body = page(title, "Keep this window open until the process finishes.", "settings")
        status = ttk.Label(body, text="Checking the installation…", wraplength=width, justify="left")
        status.pack(anchor="w")
        progress = ttk.Progressbar(body, mode="indeterminate", length=width)
        progress.pack(fill="x", pady=(gutter, 6))
        progress.start(20)

        def poll():
            nonlocal busy
            while not messages.empty():
                action, value = messages.get_nowait()
                if action == "progress":
                    status.configure(text=value)
                    continue
                progress.stop()
                busy = False
                if action == "done":
                    finish(choice, interrupted, value)
                else:
                    failed(value)
                return
            root.after(150, poll)

        def run():
            try:
                note = ""

                def report(line):
                    nonlocal note
                    note = line
                    messages.put(("progress", line))

                if choice == "install":
                    install(home, add, None, report)
                elif choice == "remove":
                    if not remove(home):
                        note = f"Additional files remain in {home}."
                else:
                    maintain(home, choice, progress=report)
                messages.put(("done", note))
            except Exception as error:
                messages.put(("error", str(error)))

        threading.Thread(target=run, daemon=False).start()
        poll()

    choose()
    root.resizable(False, False)
    root.deiconify()
    root.mainloop()
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=["install", "update", "repair", "rollback", "remove"],
                        nargs="?", default="install")
    default_home = BUNDLE if (BUNDLE / MARKER).is_file() else Path(os.environ["LOCALAPPDATA"]) / "CallCapture for Windows"
    parser.add_argument("--home", type=Path, default=default_home)
    parser.add_argument("--yes", action="store_true", help="Run the specified operation without an interactive dialog")
    parser.add_argument("--shortcut", action="store_true", help="Create a Start menu shortcut during a command-line installation")
    parser.add_argument("--obs-archive", type=Path, help="Use an existing official archive with the pinned SHA-256")
    args = parser.parse_args()
    if args.home.is_junction() or args.home.is_symlink():
        parser.error("Select the original installation folder, without a junction or symlink.")
    if not args.yes:
        return gui(args.home.resolve(), args.operation)
    if args.operation == "remove":
        remove(args.home)
    elif args.operation in ("update", "repair", "rollback"):
        maintain(args.home, args.operation, args.obs_archive)
    else:
        install(args.home, args.shortcut, args.obs_archive)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:
        sys.exit(f"CallCapture setup: {exc}")
