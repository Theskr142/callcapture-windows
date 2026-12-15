"""Keep short sound checks out of the call archive and transcript queue."""

from pathlib import Path
from tempfile import NamedTemporaryFile
import wave

from windows import delete_when_closed


def check_result(mode, mic_heard, call_heard):
    missing = []
    if not mic_heard:
        missing.append("microphone")
    if mode != "mic" and not call_heard:
        missing.append("call audio" if mode == "app" else "computer audio")
    if missing:
        return "Sound check: no audible signal from " + " or ".join(missing) + ". Check the source and try again."
    return ("Microphone heard." if mode == "mic" else "Both sources heard.") + " Play the check to hear what was recorded."


def render_mix(source, destination):
    """Write the recorded mix with its original timing for Windows WAV playback."""
    import numpy as np
    from worker import RATE, pcm_packets

    with wave.open(str(destination), "wb") as audio:
        audio.setparams((1, 2, RATE, 0, "NONE", "not compressed"))
        remaining = RATE * 15
        for block in pcm_packets(source, 0):
            samples = block[:remaining]
            audio.writeframesraw((np.clip(samples, -1, 1) * 32767).astype("<i2").tobytes())
            remaining -= len(samples)
            if not remaining:
                break
        if not audio.getnframes():
            raise ValueError("The sound check contained no playable audio.")


class SoundCheck:
    def __init__(self, home):
        self.folder = home / "SoundCheck"
        self.sample = None
        self.playing = False
        self.cleanup_pending = False

    @property
    def can_discard(self):
        return self.sample is not None or self.cleanup_pending

    def verify_folder(self):
        if self.folder.resolve() != self.folder:
            raise ValueError("The sound check folder has been redirected.")

    def stop_playback(self):
        if self.playing:
            import winsound
            winsound.PlaySound(None, 0)
            self.playing = False

    def _files(self):
        self.verify_folder()
        if self.folder.is_dir():
            for path in self.folder.iterdir():
                if path.is_file() and path.resolve() == path and (
                    path.name == "Playback.wav" or path.match("Playback-*.wav") or path.match("Check-*.mkv")
                    or path.match("Check-*.mkv.check") or path.match("Check-*.mkv.discard")
                ):
                    yield path

    def failed(self):
        # A closed sample without a completion receipt is never playable.
        # Keep Discard available only if the check actually left files.
        self.sample = None
        self.cleanup_pending = any(self._files())

    def clear(self):
        self.cleanup_pending = True
        self.stop_playback()
        for path in self._files():
            if not delete_when_closed(path):
                raise OSError("The previous sound check is still open. Close it and try again.")
        self.sample = None
        self.cleanup_pending = False

    def finish(self):
        self.verify_folder()
        for marker in sorted(self.folder.glob("Check-*.mkv.check"), reverse=True):
            source = marker.with_suffix("")
            if (marker.resolve() == marker and source.resolve() == source and source.is_file()
                    and not source.with_suffix(".mkv.discard").exists()):
                self.sample = source
                return True
        return False

    def result(self, mode):
        from worker import duration_of, has_signal
        try:
            duration = duration_of(self.sample)
            mic_heard = has_signal(self.sample, 1, duration)
            call_heard = mode != "mic" and has_signal(self.sample, 2, duration)
        except (OSError, ValueError, RuntimeError):
            return "Sound check saved. The track levels could not be verified. Play the check to listen."
        return check_result(mode, mic_heard, call_heard)

    def play(self):
        import winsound
        self.verify_folder()
        if self.cleanup_pending or not self.sample or self.sample.resolve() != self.sample or not self.sample.is_file():
            raise ValueError("Run a sound check first.")
        self.stop_playback()
        wave_path = self.folder / "Playback.wav"
        if wave_path.resolve() != wave_path:
            raise ValueError("The sound check playback file has been redirected.")
        with NamedTemporaryFile(dir=self.folder, prefix="Playback-", suffix=".wav", delete=False) as temp:
            pending = Path(temp.name)
        try:
            render_mix(self.sample, pending)
            pending.replace(wave_path)
        finally:
            pending.unlink(missing_ok=True)
        winsound.PlaySound(str(wave_path), winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_NODEFAULT)
        self.playing = True
