"""Transcribe a completed, three-track OBS recording using local files only."""

import argparse
from contextlib import contextmanager
import ctypes
from ctypes import wintypes
import hashlib
import json
import os
from pathlib import Path
import sys
from tempfile import NamedTemporaryFile

# These apply before importing the ML libraries, including in a fresh user profile.
os.environ['HF_HUB_OFFLINE'] = '1'
os.environ['HF_HUB_DISABLE_TELEMETRY'] = '1'

RATE = 16_000
BLOCK = RATE * 300
MODEL_FILES = ('config.json', 'tokenizer.json', 'vocabulary.txt', 'model.bin')


class Busy(Exception):
    """An installation operation or another worker holds this job."""


def claim_worker_process(home):
    # Register before checking removal. Setup creates its removal marker before
    # checking our worker marker, so either process sees the other or both defer.
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.CreateMutexW.argtypes = (wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR)
    kernel.CreateMutexW.restype = wintypes.HANDLE
    kernel.OpenMutexW.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR)
    kernel.OpenMutexW.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    key = hashlib.sha256(os.path.normcase(str(Path(home).resolve())).encode()).hexdigest()
    ctypes.set_last_error(0)
    handle = kernel.CreateMutexW(None, False, 'Local\\CallCapture.Windows.Worker.' + key)
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        if ctypes.get_last_error() == 183:  # ERROR_ALREADY_EXISTS
            raise Busy
        removing = kernel.OpenMutexW(0x00100000, False, 'Local\\CallCapture.Windows.Removing.' + key)
        if removing:
            kernel.CloseHandle(removing)
            raise Busy
        if ctypes.get_last_error() != 2:  # ERROR_FILE_NOT_FOUND is normal.
            raise ctypes.WinError(ctypes.get_last_error())
        # Keep this handle until Windows tears down this short-lived process.
        # Imported inference DLLs can still be mapped during Python shutdown.
        return handle
    except BaseException:
        kernel.CloseHandle(handle)
        raise


@contextmanager
def output_lock(output):
    # Exclusive open with delete-on-close. Windows releases this on termination,
    # including when the child outlives its tray app or is interrupted mid-job.
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    create = kernel.CreateFileW
    create.restype = wintypes.HANDLE
    create.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                       wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE)
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    handle = create(str(output) + '.lock', 0xC0010000, 0, None, 4, 0x04000100, None)
    if handle == wintypes.HANDLE(-1).value:
        error = ctypes.get_last_error()
        if error in (32, 33):
            raise Busy from None
        raise ctypes.WinError(error)
    try:
        yield
    finally:
        kernel.CloseHandle(handle)


def timestamp(seconds):
    minutes, ms = divmod(round(max(seconds, 0) * 1000), 60_000)
    hours, minutes = divmod(minutes, 60)
    return f'{hours:02}:{minutes:02}:{ms // 1000:02}.{ms % 1000:03}'


def duration_of(source):
    import av
    with av.open(str(source)) as container:
        if not container.duration or len(container.streams.audio) != 3:
            raise ValueError('Expected a finished MKV with mix, microphone and call audio tracks.')
        duration = container.duration / av.time_base
        stream = container.streams.audio[0]
        container.seek(int(max(duration - 5, 0) / stream.time_base), stream=stream)
        tail = max((float(packet.pts * stream.time_base) for packet in container.demux(stream)
                    if packet.pts is not None and packet.size), default=-10)
        if abs(tail - duration) > 1.5:
            raise ValueError('The mixed audio ends before its declared duration. Check the recording.')
        return duration


def has_signal(source, track, duration):
    import av
    import numpy as np
    required = max(0.05, min(0.5, duration * 0.05), duration * 0.005)
    active_seconds = 0
    with av.open(str(source)) as container:
        for frame in container.decode(audio=track):
            audio = frame.to_ndarray()
            frames = audio.T if frame.format.is_planar else audio.reshape(-1, len(frame.layout.channels))
            if np.issubdtype(frames.dtype, np.integer):
                info = np.iinfo(frames.dtype)
                middle = (int(info.max) + int(info.min) + 1) // 2
                frames = (frames.astype(np.float32) - middle) / (int(info.max) + 1 - middle)
            active_seconds += np.count_nonzero(np.any(np.abs(frames) >= 0.004, axis=1)) / frame.sample_rate
            if active_seconds >= required:
                return True
    return False


def pcm_packets(source, track):
    """Preserve gaps on the MKV clock while downmixing the selected track."""
    import av
    import numpy as np
    cursor = 0
    resample = av.AudioResampler(format='flt', layout='mono', rate=RATE)
    with av.open(str(source)) as container:
        origin = (container.start_time or 0) / av.time_base
        def frames():
            for frame in container.decode(audio=track):
                yield from resample.resample(frame)
            yield from resample.resample(None)

        for frame in frames():
            samples = frame.to_ndarray().reshape(-1)
            if frame.pts is not None:
                position = round((float(frame.pts * frame.time_base) - origin) * RATE)
                gap = position - cursor
                # AAC packet times in MKV can round by a millisecond.
                if gap > RATE // 250:
                    while gap:
                        length = min(RATE, gap)
                        yield np.zeros(length, dtype=np.float32)
                        cursor += length
                        gap -= length
                elif gap < -RATE // 250:
                    samples = samples[-gap:]
            if samples.size:
                yield samples
                cursor += samples.size


def audio_blocks(source, track):
    # Bound the model's input memory for a long call. Prefer a quiet 100 ms
    # boundary near five minutes so a word is rarely split between blocks.
    import numpy as np
    pieces = []
    buffered = offset = 0
    for samples in pcm_packets(source, track):
        pieces.append(samples)
        buffered += samples.size
        if buffered >= BLOCK:
            data = np.concatenate(pieces)
            search_start = BLOCK - 4 * RATE
            windows = data[search_start:BLOCK].reshape(-1, RATE // 10)
            cut = search_start + int(np.argmin(np.mean(windows ** 2, axis=1))) * (RATE // 10) + RATE // 20
            yield offset / RATE, data[:cut]
            offset += cut
            pieces = [data[cut:].copy()]
            buffered = pieces[0].size
    if pieces and buffered:
        yield offset / RATE, np.concatenate(pieces)


def transcribe(source, model_dir, mode, app_name=None, settings=None):
    from speech import LANGUAGES, validate, verified_base
    prefs = validate({} if settings is None else settings)
    language = prefs['language']
    labels = prefs['track_labels']
    engine = 'small.en' if language == 'en' else 'base'
    if language == 'en':
        for name in MODEL_FILES:
            if not (model_dir / name).is_file():
                raise ValueError(f'Missing local model file {name}. Follow the model repair command in README.md.')
    else:
        model_dir = model_dir / 'base'
        if not verified_base(model_dir):
            raise ValueError('Install or repair the multilingual model in Settings, then retry.')
    duration = duration_of(source)
    call_label = {'browser': 'Firefox', 'system': 'computer audio', 'app': app_name or 'selected app'}.get(mode)
    inputs = [(1, 'microphone')]
    if call_label:
        inputs.append((2, call_label))
    quiet = [label for track, label in inputs if not has_signal(source, track, duration)]
    mode_name = 'Microphone + ' + call_label if call_label else 'Microphone only'
    lines = [f'Recording: {source.name}', f'Audio mode: {mode_name}',
             f'Engine: faster-whisper {engine} ({LANGUAGES[language]}, CPU)',
             'Machine transcript. Check important names, numbers and dates against the audio.']
    if labels:
        lines.append('Track labels identify audio inputs. Several people may share an input.')
    if quiet:
        lines.append('Track check: little or no signal on ' + ' and '.join(quiet) + '.')
    lines.append('')
    from faster_whisper import WhisperModel
    model = WhisperModel(str(model_dir), device='cpu', compute_type='int8',
                         cpu_threads=min(os.cpu_count() or 2, 6), num_workers=1, local_files_only=True)
    tracks = [1] if mode == 'mic' else [1, 2] if labels else [0]
    entries = []
    for track in tracks:
        prefix = ('[Mic] ' if track == 1 else '[Call audio] ') if labels else ''
        for offset, block in audio_blocks(source, track):
            segments, _ = model.transcribe(
                block, language=None if language == 'auto' else language,
                hotwords=prefs['vocabulary'] or None, vad_filter=True, word_timestamps=True,
                condition_on_previous_text=False, beam_size=5)
            for segment in segments:
                words = segment.text.strip()
                if words:
                    start = min(duration, max(offset, offset + segment.start))
                    end = min(duration, max(start, offset + segment.end))
                    entries.append((start, end, prefix + words))
    # Merge overlapping utterances without changing either track's MKV clock.
    for start, end, words in sorted(entries, key=lambda item: item[0]):
        lines.append(f'[{timestamp(start)} to {timestamp(end)}] {words}')
    if not entries:
        lines.append('[No speech detected]')
    return '\n'.join(lines) + '\n'


def read_settings(path):
    if path is None:
        return {}
    try:
        with path.open(encoding='utf-8-sig') as stream:
            settings = json.load(stream)
    except FileNotFoundError:
        return {}  # Preferences need not exist on first run.
    if not isinstance(settings, dict):
        raise ValueError('Invalid transcription settings.')
    return settings


def publish_text(output, text):
    with NamedTemporaryFile(mode='w', encoding='utf-8', newline='\n', dir=output.parent,
                            prefix=output.name + '.', suffix='.partial', delete=False) as stream:
        partial = Path(stream.name)
        try:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        except Exception:
            stream.close()
            partial.unlink(missing_ok=True)
            raise
    try:
        # Windows rename declines to replace a transcript restored during inference.
        partial.rename(output)
    finally:
        partial.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--input', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--model', type=Path, required=True)
    parser.add_argument('--mode', choices=('browser', 'app', 'system', 'mic'), required=True)
    parser.add_argument('--app-name', help='Application selected when the call was recorded')
    parser.add_argument('--speech-settings', type=Path, help='Local preferences file, read once per job')
    args = parser.parse_args()
    output = args.output.resolve()
    if args.input.suffix.lower() != '.mkv' or output.suffix.lower() != '.txt':
        parser.error('Expected an MKV input and a TXT output.')
    try:
        claim_worker_process(Path(__file__).resolve().parents[1])
        output.parent.mkdir(parents=True, exist_ok=True)
        with output_lock(output):
            if output.is_file():
                return 0
            text = transcribe(args.input, args.model.resolve(), args.mode, args.app_name,
                              settings=read_settings(args.speech_settings))
            publish_text(output, text)
    except Busy:
        return 75
    except (OSError, RuntimeError, ValueError) as exc:
        print(f'Transcription failed: {exc}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
