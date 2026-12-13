"""Recover only a closed, explicitly selected recording. Keep partial media intact."""

from contextlib import contextmanager
import ctypes
import os
from pathlib import Path
import uuid

from windows import kernel


@contextmanager
def read_only_recording(source):
    # Deny other writers through the entire validation and receipt handoff.
    handle = kernel.CreateFileW(str(source), 0x80000000, 1, None, 3, 0, None)
    if handle == ctypes.c_void_p(-1).value:
        raise OSError("This recording is open or unavailable. Close it before recovery.")
    try:
        yield
    finally:
        kernel.CloseHandle(handle)


def rebuild(source, destination):
    """Copy intact packets to a fresh container if OBS never wrote a final index."""
    import av
    with av.open(str(source)) as original, av.open(str(destination), "w", format="matroska") as output:
        if len(original.streams.audio) != 3:
            raise ValueError("This file does not contain the three CallCapture audio tracks.")
        streams = {}
        for stream in original.streams.audio:
            copy = output.add_stream_from_template(stream)
            copy.metadata.update(stream.metadata)
            streams[stream.index] = copy
        for packet in original.demux(*original.streams.audio):
            if packet.dts is not None and packet.stream.index in streams:
                packet.stream = streams[packet.stream.index]
                output.mux(packet)


def publish_receipt(recording, mode):
    destination = recording.with_suffix(".mkv.ready")
    temp = destination.with_name(uuid.uuid4().hex + ".tmp")
    try:
        temp.write_text("OBS stopped\n" + mode + "\n", encoding="utf-8")
        temp.rename(destination)  # On Windows this refuses to replace a concurrent receipt.
    finally:
        temp.unlink(missing_ok=True)


def recover(archive, source, mode):
    from worker import duration_of
    if mode not in ("mic", "app", "system"):
        raise ValueError("Select how the original call was recorded.")
    source = Path(source)
    if source not in archive.interrupted():
        raise ValueError("Only interrupted calls without a save or discard decision can be recovered.")
    with read_only_recording(source):
        result = source
        try:
            duration_of(source)
        except (OSError, ValueError):
            result = source.with_name(source.stem + "-recovered.mkv")
            _, transcript = archive.paths(result.with_suffix(".mkv.ready"))
            if transcript.exists() or result.exists() or any(result.parent.glob(result.name + ".*")):
                raise ValueError("A recovered copy already exists. Review it before retrying.")
            temp = source.with_name(uuid.uuid4().hex + ".partial")
            try:
                rebuild(source, temp)
                duration_of(temp)
                temp.rename(result)
            finally:
                temp.unlink(missing_ok=True)
        if source not in archive.interrupted():
            raise ValueError("The recording status changed. Refresh the list.")
        publish_receipt(result, "mic-only" if mode == "mic" else mode)
        if result != source:
            with source.with_suffix(".mkv.recovered").open("x", encoding="utf-8") as note:
                note.write(result.name)
        return result


def review(parent, archive, mode):
    from tkinter import messagebox, simpledialog, ttk
    import theme

    calls = sorted(archive.interrupted(), reverse=True)
    if not calls:
        messagebox.showinfo("Call recovery", "There are no interrupted recordings to review.", parent=parent)
        return
    modes = {"mic": "Microphone only", "app": "Microphone + one app", "system": "Microphone + computer audio"}

    class Review(simpledialog.Dialog):
        def body(self, frame):
            self.configure(bg=theme.WHITE)
            frame.configure(bg=theme.WHITE)
            theme.header(frame, "Recover a recording", "Keep the original audio and try to create a transcript.",
                         icon="recover").pack(fill="x")
            body = ttk.Frame(frame, padding=(16, 12, 16, 0))
            body.pack(fill="x")
            ttk.Label(body, text="Interrupted recording", style="Section.TLabel").pack(anchor="w")
            self.call = ttk.Combobox(body, state="readonly", width=45,
                                     values=[str(p.relative_to(archive.recordings)) for p in calls])
            self.call.pack(fill="x", pady=(5, 8))
            self.call.current(0)
            ttk.Button(body, text="Open folder", style="Quiet.TButton", command=self.open_folder,
                       image=theme.icon(body, "folder", color=theme.ACCENT), compound="left").pack(anchor="w")
            ttk.Label(body, text="What did you record?", style="Section.TLabel").pack(anchor="w", pady=(12, 0))
            self.mode = ttk.Combobox(body, state="readonly", values=list(modes.values()))
            self.mode.set(modes[mode])
            self.mode.pack(fill="x", pady=(5, 8))
            ttk.Label(body, text="Choose the audio sources used on this call. If a repair is needed, "
                      "CallCapture saves a separate copy. Some audio may be missing.",
                      style="Muted.TLabel", wraplength="4.4i", justify="left").pack(anchor="w")
            return self.call

        def open_folder(self):
            try:
                os.startfile(calls[self.call.current()].parent)
            except OSError as error:
                messagebox.showerror("Could not open the recording folder", str(error), parent=self)

        def buttonbox(self):
            actions = ttk.Frame(self, padding=(21, 8, 21, 17))
            actions.pack(fill="x")
            ttk.Button(actions, text="Cancel", command=self.cancel).pack(side="left")
            ttk.Button(actions, text="Recover recording", style="Start.TButton",
                       command=self.ok).pack(side="right")
            self.bind("<Escape>", self.cancel)

        def apply(self):
            self.result = calls[self.call.current()], list(modes)[self.mode.current()]

    selection = Review(parent, "Recover interrupted recording").result
    if selection:
        try:
            archive.recover(*selection)
        except (OSError, RuntimeError, ValueError) as error:
            messagebox.showerror("Recovery stopped", str(error), parent=parent)
