"""Exercise a fresh dedicated OBS with generated tones. Supply a *new* test directory."""
import argparse
from array import array
from pathlib import Path
import math
import os
import sys
import time
import wave
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from capture import backend


def tone(path, hz):
    rate = 16000
    samples = array("h", (round(5000 * math.sin(2 * math.pi * hz * i / rate))
                          for i in range(rate * 12)))
    with wave.open(str(path), "wb") as audio:
        audio.setparams((1, 2, rate, 0, "NONE", "not compressed"))
        audio.writeframes(samples.tobytes())


def exercise(root, archive):
    root.mkdir(parents=True, exist_ok=False)
    obs_root = root / "obs"
    with zipfile.ZipFile(archive) as archive:
        archive.extractall(obs_root)
    (obs_root / ".callcapture-owned").write_text("CallCapture portable OBS v1")
    mic, call = root / "mic.wav", root / "call.wav"
    tone(mic, 621)
    tone(call, 1379)
    recordings = root / "Recordings"
    control = root / "Control"
    backend.prepare(obs_root, root, recordings, synthetic=(mic, call))
    assert not backend.running(obs_root)
    obs = backend.launch(obs_root, root)

    def waitfor(predicate, description, timeout=30):
        limit = time.monotonic() + timeout
        while time.monotonic() < limit:
            if obs.poll() is not None:
                raise RuntimeError(f"OBS exited with code {obs.returncode}: {description}")
            try:
                if predicate():
                    return
            except (FileNotFoundError, PermissionError):
                pass
            time.sleep(.08)
        raise RuntimeError(f"Timeout waiting for {description}")

    def command(name, mode):
        token = str(time.time_ns())
        temp = control / "write.tmp"
        temp.write_text(f"{name}\n{int(time.time())}\ndefault\n{mode}\n{token}\n")
        os.replace(temp, control / "obs.command")
        if name != "quit":
            waitfor(lambda: (control / "obs.ack").read_text().strip() == token, f"{name} receipt")

    def phase(value):
        waitfor(lambda: (control / "obs.status").read_text().strip() == value, value)

    try:
        phase("idle")
        assert backend.running(obs_root)
        for mode, action in (("browser", "stop"), ("mic-only", "stop"), ("browser", "discard")):
            command("start", mode)
            phase("recording")
            def has_levels():
                left, right, current = (control / "obs.levels").read_text().split()
                return current == mode and int(left) > -6000 and (
                    int(right) > -6000 if mode == "browser" else int(right) == -99900)
            waitfor(has_levels, f"live meters in {mode}")
            time.sleep(2.1)
            command(action, mode)
            phase("idle")
            print(f"PASS {mode} {action}", flush=True)
        sources = list(recordings.glob("*/*.mkv"))
        assert len(sources) == 3
        assert sum(p.stat().st_size > 1024 for p in sources) == 3
        markers = sorted(p.read_text().strip() for p in recordings.glob("*/*.ready"))
        assert markers == ["OBS stopped\nbrowser", "OBS stopped\nmic-only"], markers
        assert len(list(recordings.glob("*/*.discard"))) == 1
        # OBS releases media-source file handles asynchronously.
        def disconnect():
            mic.rename(root / "disconnected-fixture.wav")
            return True
        waitfor(disconnect, "release of synthetic microphone handle")
        command("start", "browser")
        phase("starting")
        command("discard", "browser")
        phase("idle")
        command("start", "mic-only")
        phase("error: No audio from the selected microphone. Check Windows input.")
        assert set(recordings.glob("*/*.mkv")) == set(sources)
        print("PASS preflight cancellation and missing microphone packet timeout", flush=True)
        command("quit", "browser")
        obs.wait(timeout=12)
        assert not backend.running(obs_root)
        print("PASS ownership, ready markers, discard marker, clean shutdown", flush=True)
    finally:
        # This exact Popen handle names only the synthetic fixture instance.
        if obs.poll() is None:
            obs.terminate()
            obs.wait(timeout=10)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("fresh_directory", type=Path)
    parser.add_argument("official_obs_zip", type=Path)
    args = parser.parse_args()
    exercise(args.fresh_directory, args.official_obs_zip)
