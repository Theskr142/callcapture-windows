"""Create an isolated portable OBS profile and launch only its executable."""
from pathlib import Path
import json
import os
import subprocess
import uuid


_APP_NAMES = {"chrome.exe": "Google Chrome", "msedge.exe": "Microsoft Edge",
              "firefox.exe": "Mozilla Firefox", "ms-teams.exe": "Microsoft Teams",
              "teams.exe": "Microsoft Teams", "zoom.exe": "Zoom Workplace"}


def _dedicated(obs_root, state_root):
    root = Path(obs_root).resolve()
    if root != Path(state_root).resolve() / "obs" or Path(obs_root).is_symlink():
        raise ValueError("Expected a dedicated obs directory directly under the application state folder.")
    if (root / ".callcapture-owned").read_text(encoding="utf-8-sig").strip() != "CallCapture portable OBS v1":
        raise ValueError("The selected OBS installation does not belong to CallCapture.")
    executable = root / "bin" / "64bit" / "obs64.exe"
    if not executable.is_file():
        raise FileNotFoundError(executable)
    return executable


def _write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".new")
    temporary.write_text(value, encoding="utf-8")
    temporary.replace(path)


def read_sources(control):
    """Read the catalogue produced by this instance's installed capture plugins.

    Do not guess device IDs from labels. Two headsets can have the same name.
    The app ID is an executable name; window titles never enter the catalogue.
    """
    result = {"apps": [], "microphones": [], "modes": [], "output_label": None}
    try:
        rows = (Path(control) / "obs.sources").read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeError):
        return result
    for line in rows:
        columns = line.split("\t")
        if len(columns) == 2 and columns[0] == "mode" and columns[1] in ("app", "system", "mic"):
            result["modes"].append(columns[1])
        elif len(columns) == 2 and columns[0] == "output":
            result["output_label"] = columns[1]
        elif len(columns) == 3 and columns[0] in ("apps", "microphones"):
            group, identifier, label = columns
            if group == "apps" and identifier in _APP_NAMES:
                label = f"{_APP_NAMES[identifier]} ({label})"
            result[group].append({"id": identifier, "label": label})
    return result


def refresh_sources(control):
    """Ask the connected OBS to refresh its catalogue on the next timer tick."""
    _write(Path(control) / "obs.refresh", "refresh\n")


def prepare(obs_root, state_root, recordings, *, synthetic=None, bitrate=128):
    """Prepare while OBS is stopped. Synthetic WAVs replace *both* live inputs."""
    _dedicated(obs_root, state_root)
    if type(bitrate) is not int or bitrate not in (96, 128, 192):
        raise ValueError("Unsupported audio bitrate.")
    root = Path(obs_root).resolve()
    control = Path(state_root).resolve() / "Control"
    recordings = Path(recordings).resolve()
    control.mkdir(parents=True, exist_ok=True)
    recordings.mkdir(parents=True, exist_ok=True)
    script = Path(__file__).resolve().with_name("obs_control.lua")
    for requirement in (script, script.with_name("meter_bridge.dll")):
        if not requirement.is_file():
            raise FileNotFoundError(requirement)
    check_directory = Path(state_root).resolve() / "SoundCheck"
    check_directory.mkdir(exist_ok=True)
    settings = {"control_directory": control.as_posix(),
                "recordings_directory": recordings.as_posix(),
                "check_directory": check_directory.as_posix()}
    if synthetic is not None:
        mic, call = (Path(item).resolve(strict=True) for item in synthetic)
        if any(not p.is_file() or p.suffix.lower() != ".wav" for p in (mic, call)):
            raise ValueError("Provide two existing synthetic WAV files.")
        settings.update(fixture_mic=mic.as_posix(), fixture_call=call.as_posix())
    config = root / "config" / "obs-studio"
    (root / "portable_mode.txt").touch()
    # OBS 33 separates application-wide and per-user preferences.
    _write(config / "global.ini", "[General]\nEnableAutoUpdates=false\nLastVersion=553648129\n")
    _write(config / "user.ini", """[General]
FirstRun=true
Pre19Defaults=false
ConfirmOnExit=false
[Basic]
Profile=CallCapture
ProfileDir=CallCapture
SceneCollection=CallCapture
SceneCollectionFile=CallCapture
[BasicWindow]
PreviewEnabled=false
SysTrayEnabled=true
SysTrayWhenStarted=true
SysTrayMinimizeToTray=false
WarnBeforeStoppingRecord=false
WarnBeforeStartingRecord=false
""")
    _write(config / "basic/profiles/CallCapture/basic.ini", f"""[General]
Name=CallCapture
[Output]
Mode=Advanced
FilenameFormatting=%CCYY-%MM-%DD/Call-%hh-%mm-%ss
[AdvOut]
RecType=Standard
RecFilePath={recordings.as_posix()}
RecFormat2=mkv
RecEncoder=obs_x264
RecAudioEncoder=ffmpeg_aac
RecTracks=7
RecSplitFile=false
Track1Name=Call mix
Track2Name=Microphone
Track3Name=Call audio
Track1Bitrate={bitrate}
Track2Bitrate={bitrate}
Track3Bitrate={bitrate}
[Video]
BaseCX=320
BaseCY=180
OutputCX=320
OutputCY=180
FPSCommon=10
[Audio]
SampleRate=48000
ChannelSetup=Stereo
""")
    _write(config / "basic/profiles/CallCapture/recordEncoder.json",
           json.dumps({"rate_control": "CRF", "crf": 32, "preset": "ultrafast"}))
    scene = {"id": "scene", "versioned_id": "scene", "name": "CallCapture",
             "uuid": str(uuid.uuid4()), "settings": {"items": [], "id_counter": 0}}
    collection = {"name": "CallCapture", "current_scene": "CallCapture",
                  "current_program_scene": "CallCapture", "scene_order": [{"name": "CallCapture"}],
                  "sources": [scene], "groups": [], "version": 2,
                  "modules": {"scripts-tool": [{"path": script.as_posix(), "settings": settings}]}}
    _write(config / "basic/scenes/CallCapture.json", json.dumps(collection, ensure_ascii=False))
    for stale in ("obs.status", "obs.levels", "obs.command", "obs.ack", "obs.sources",
                  "obs.refresh", "obs.health", "obs.purpose", "obs.preview", "obs.preview-levels",
                  "fixture-health.command"):
        (control / stale).unlink(missing_ok=True)


def running(obs_root):
    """Detect only this exact binary in the caller's logon session."""
    executable = (Path(obs_root).resolve() / "bin/64bit/obs64.exe")
    check = (
        "$ErrorActionPreference='Stop'\n"
        "$session=(Get-Process -Id $PID).SessionId\n"
        "$paths=@(Get-Process -Name obs64 -ErrorAction SilentlyContinue | "
        "Where-Object SessionId -eq $session | ForEach-Object { "
        "if (!$_.Path) { throw 'OBS process path unavailable' }; $_.Path })\n"
        "if ($paths -contains $env:CALLCAPTURE_OBS_BINARY) { exit 10 }; exit 0"
    )
    env = os.environ.copy()
    env["CALLCAPTURE_OBS_BINARY"] = str(executable)
    result = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", check],
                            env=env, capture_output=True, timeout=10, creationflags=subprocess.CREATE_NO_WINDOW)
    if result.returncode not in (0, 10):
        raise OSError("Could not determine whether the dedicated OBS instance is running.")
    return result.returncode == 10


def stop(obs_root):
    """End only this exact binary in the caller's logon session.

    For a recorder that can no longer write or finish a recording. Its file
    writer is a separate process and still closes any open recording.
    """
    executable = (Path(obs_root).resolve() / "bin/64bit/obs64.exe")
    end = (
        "$ErrorActionPreference='Stop'\n"
        "$session=(Get-Process -Id $PID).SessionId\n"
        "$found=@(Get-Process -Name obs64 -ErrorAction SilentlyContinue | Where-Object { "
        "$_.SessionId -eq $session -and $_.Path -eq $env:CALLCAPTURE_OBS_BINARY })\n"
        "foreach ($process in $found) { Stop-Process -InputObject $process -Force; "
        "if (!$process.WaitForExit(5000)) { exit 11 } }\n"
        "exit 0"
    )
    env = os.environ.copy()
    env["CALLCAPTURE_OBS_BINARY"] = str(executable)
    result = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", end],
                            env=env, capture_output=True, timeout=20, creationflags=subprocess.CREATE_NO_WINDOW)
    if result.returncode != 0:
        raise OSError("Could not close the dedicated OBS instance.")


def launch(obs_root, state_root):
    exe = _dedicated(obs_root, state_root)
    return subprocess.Popen([str(exe), "--portable", "--multi", "--minimize-to-tray",
                             "--disable-updater", "--disable-shutdown-check",
                             "--profile", "CallCapture", "--collection", "CallCapture"],
                            cwd=exe.parent, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL)
