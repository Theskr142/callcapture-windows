"""Seek and stream the MKV's mixed audio to the Windows default output."""

from collections import deque
import ctypes as c
from ctypes import wintypes as w
from threading import Event, Lock, Thread

from library import checked_path


RATE = 16000
BLOCK = RATE // 8  # signed 16-bit mono, 125 ms per buffer


def duration(path):
    import av
    with av.open(str(checked_path(path))) as media:
        return (media.duration or 0) / av.time_base


def mix(path, start, cancelled):
    """Seek near the desired timestamp, then trim to the exact sample on the MKV clock."""
    import av
    with av.open(str(checked_path(path))) as media:
        if not media.streams.audio:
            raise ValueError("This recording contains no audio.")
        stream = media.streams.audio[0]
        origin = (media.start_time or 0) / av.time_base
        if start > 1:
            media.seek(int((origin + start - 1) / stream.time_base), stream=stream)
        resampler = av.AudioResampler(format="s16", layout="mono", rate=RATE)
        def frames():
            for frame in media.decode(stream):
                if cancelled.is_set():
                    return
                yield from resampler.resample(frame)
            yield from resampler.resample(None)

        cursor = round(start * RATE)
        pending = bytearray()
        for frame in frames():
            if frame.pts is not None:
                offset = round((float(frame.pts * frame.time_base) - origin) * RATE) - cursor
            else:
                offset = 0
            # MKV timestamps can differ from consecutive AAC packets by about 1 ms.
            if abs(offset) < RATE // 250:
                offset = 0
            while offset > 0:
                if cancelled.is_set():
                    return
                gap = min(BLOCK, offset)
                pending.extend(bytes(2 * gap))
                cursor += gap
                offset -= gap
                if len(pending) >= 2 * BLOCK:
                    yield bytes(pending[:2 * BLOCK])
                    del pending[:2 * BLOCK]
            if offset + frame.samples <= 0:
                continue
            pending.extend(bytes(frame.planes[0])[-offset * 2:frame.samples * 2])
            cursor += frame.samples + offset
            while len(pending) >= 2 * BLOCK:
                yield bytes(pending[:2 * BLOCK])
                del pending[:2 * BLOCK]
        if pending:
            yield bytes(pending)


class WaveFormat(c.Structure):
    _pack_ = 1
    _fields_ = [("format", w.WORD), ("channels", w.WORD), ("rate", w.DWORD),
                ("bytes_per_second", w.DWORD), ("alignment", w.WORD), ("bits", w.WORD), ("extra", w.WORD)]


class WaveHeader(c.Structure):
    _fields_ = [("data", c.c_char_p), ("length", w.DWORD), ("recorded", w.DWORD),
                ("user", c.c_size_t), ("flags", w.DWORD), ("loops", w.DWORD),
                ("next", c.c_void_p), ("reserved", c.c_size_t)]


audio = c.WinDLL("winmm")
audio.waveOutOpen.argtypes = (c.POINTER(w.HANDLE), w.UINT, c.POINTER(WaveFormat),
                              c.c_size_t, c.c_size_t, w.DWORD)
for function in (audio.waveOutWrite, audio.waveOutPrepareHeader, audio.waveOutUnprepareHeader):
    function.argtypes = (w.HANDLE, c.POINTER(WaveHeader), w.UINT)
audio.waveOutReset.argtypes = audio.waveOutClose.argtypes = (w.HANDLE,)


def check(code):
    if code:
        raise OSError(f"Windows could not play audio (error {code}). Check the output device.")


class Playback:
    """One streaming session. Cancellation also silences audio already queued to Windows."""

    def __init__(self, path, start=0):
        self.position = start
        self.error = ""
        self.finished = Event()
        self.cancelled = Event()
        self.lock = Lock()
        self.output = w.HANDLE()
        self.buffers = deque()
        Thread(target=self.run, args=(path,), daemon=True, name="Call playback").start()

    def stop(self):
        self.cancelled.set()
        with self.lock:
            if self.output:
                audio.waveOutReset(self.output)

    def retire(self):
        header = self.buffers[0]
        while not header.flags & 1:  # WHDR_DONE
            if self.cancelled.wait(0.01):
                return
        check(audio.waveOutUnprepareHeader(self.output, c.byref(header), c.sizeof(header)))
        self.buffers.popleft()
        self.position += header.length / (2 * RATE)

    def run(self, path):
        try:
            format_info = WaveFormat(1, 1, RATE, RATE * 2, 2, 16, 0)
            with self.lock:
                if self.cancelled.is_set():
                    return
                check(audio.waveOutOpen(c.byref(self.output), 0xffffffff, c.byref(format_info), 0, 0, 0))
            for block in mix(path, self.position, self.cancelled):
                if len(self.buffers) >= 4:
                    self.retire()
                with self.lock:
                    if self.cancelled.is_set():
                        return
                    # The header's c_char_p keeps its bytes alive until unprepared.
                    header = WaveHeader(block, len(block))
                    check(audio.waveOutPrepareHeader(self.output, c.byref(header), c.sizeof(header)))
                    self.buffers.append(header)
                    check(audio.waveOutWrite(self.output, c.byref(header), c.sizeof(header)))
            while self.buffers and not self.cancelled.is_set():
                self.retire()
        except Exception as error:
            self.error = str(error)
        finally:
            with self.lock:
                if self.output:
                    audio.waveOutReset(self.output)
                    for header in self.buffers:
                        audio.waveOutUnprepareHeader(self.output, c.byref(header), c.sizeof(header))
                    audio.waveOutClose(self.output)
                    self.output = w.HANDLE()
            self.finished.set()
