"""On-demand searchable call history and local playback."""

import os
from queue import Empty, SimpleQueue
from threading import Event, Thread
import tkinter as tk
from tkinter import messagebox, simpledialog, ttk

from library import Library, STAMP, checked_path, set_metadata, timestamp
from panel import ACCENT, INK, MODES, MUTED, PAPER, WHITE
from playback import Playback, duration


def clock(seconds):
    minutes, seconds = divmod(max(0, int(seconds)), 60)
    return f"{minutes // 60}:{minutes % 60:02}:{seconds:02}" if minutes >= 60 else f"{minutes}:{seconds:02}"


def serve(archive, requests, results, closed):
    """No Tk calls or access to live audio sources from this thread."""
    library = Library(archive)
    try:
        while not closed.is_set():
            command, *args = requests.get()
            if command == "close":
                break
            try:
                if command == "scan":
                    library.scan(args[0], closed.is_set)
                elif command == "search":
                    revision, query, favorites = args
                    results.put(("calls", revision, library.search(query, favorites)))
                elif command == "read":
                    call, = args
                    results.put(("body", call.key, library.body(call.key)))
                    if call.source:
                        try:
                            seconds = duration(call.source)
                        except (ValueError, OSError):
                            seconds = 0
                        results.put(("duration", call.key, seconds))
            except Exception as error:
                results.put(("error", str(error)))
    finally:
        library.close()


class History:
    def __init__(self, parent, archive, require_idle):
        self.parent = parent
        self.archive = archive
        self.require_idle = require_idle
        self.window = self.player = None

    def show(self):
        if self.window is not None:
            self.window.deiconify()
            self.window.lift()
            self.refresh()
            return
        self.window = win = tk.Toplevel(self.parent)
        win.withdraw()
        win.title("Call history · CallCapture")
        win.protocol("WM_DELETE_WINDOW", self.close)
        win.bind("<Escape>", lambda event: self.close())
        win.bind("<Control-f>", lambda event: self.search_box.focus_set())
        win.bind("<F2>", lambda event: self.rename())
        self.calls = {}
        self.selected = None
        self.revision = 0
        self.length = self.position = 0
        self.dragging = False
        self.search_timer = None
        self.query = tk.StringVar(win)
        self.favorites = tk.BooleanVar(win)
        self._layout()
        self.closed = Event()
        self.requests = SimpleQueue()
        self.results = SimpleQueue()
        Thread(target=serve, args=(self.archive, self.requests, self.results, self.closed),
               name="Call library", daemon=True).start()
        self.refresh()
        self.timer = win.after(100, self.poll)
        win.deiconify()
        self.search_box.focus_set()

    def _layout(self):
        win = self.window
        unit = win.winfo_fpixels("1i") / 96
        width = min(int(980 * unit), win.winfo_screenwidth() - 50)
        height = min(int(620 * unit), win.winfo_screenheight() - 100)
        win.geometry(f"{width}x{height}")
        win.minsize(min(width, int(760 * unit)), min(height, int(390 * unit)))
        win.configure(bg=PAPER)
        header = tk.Frame(win, bg=INK, padx=16, pady=12)
        header.pack(fill="x")
        tk.Label(header, text="Call history", font=("Segoe UI", 15, "bold"),
                 fg=WHITE, bg=INK).pack(side="left")
        self.count = tk.Label(header, bg=INK, fg="#bce9dc", font=("Segoe UI", 10))
        self.count.pack(side="right")
        toolbar = tk.Frame(win, bg=PAPER, padx=14, pady=12)
        toolbar.pack(fill="x")
        tk.Label(toolbar, text="Search", fg=INK, bg=PAPER).pack(side="left", padx=(0, 8))
        ttk.Button(toolbar, text="Refresh", command=self.refresh).pack(side="right")
        ttk.Checkbutton(toolbar, text="Favorites only", variable=self.favorites,
                        command=self.search).pack(side="right", padx=12)
        self.search_box = ttk.Entry(toolbar, textvariable=self.query, font=("Segoe UI", 11))
        self.search_box.pack(side="left", fill="x", expand=True)
        self.query.trace_add("write", self.delay_search)
        split = tk.PanedWindow(win, orient="horizontal", bg="#dce4e2", sashwidth=5,
                              bd=0, relief="flat", opaqueresize=True)
        split.pack(fill="both", expand=True)
        left = tk.Frame(split, bg=WHITE)
        split.add(left, width=int(width * .37), minsize=int(230 * unit))
        style = ttk.Style(win)
        style.configure("Calls.Treeview", rowheight=int(34 * unit), font=("Segoe UI", 10),
                        foreground=INK, background=WHITE, fieldbackground=WHITE)
        style.map("Calls.Treeview", background=[("selected", ACCENT)], foreground=[("selected", WHITE)])
        self.listing = ttk.Treeview(left, style="Calls.Treeview", columns=("status",),
                                    show="tree headings", selectmode="browse")
        self.listing.heading("#0", text="Recent calls", anchor="w")
        self.listing.column("#0", width=int(205 * unit), minwidth=80)
        self.listing.heading("status", text="Status", anchor="w")
        self.listing.column("status", width=int(112 * unit), minwidth=60, stretch=False)
        self.listing.tag_configure("review", foreground="#94451d")
        scroll = ttk.Scrollbar(left, command=self.listing.yview)
        scroll.pack(side="right", fill="y")
        self.listing.configure(yscrollcommand=scroll.set)
        self.listing.pack(fill="both", expand=True)
        self.listing.bind("<<TreeviewSelect>>", self.choose)
        self.listing.bind("<Return>", lambda event: self.toggle())
        detail = tk.Frame(split, bg=WHITE, padx=14, pady=10)
        split.add(detail, minsize=min(int(width * .54), int(410 * unit)), stretch="always")
        top = tk.Frame(detail, bg=WHITE)
        top.pack(fill="x")
        self.favorite = ttk.Button(top, text="Favorite", command=self.star)
        self.favorite.pack(side="right")
        self.rename_button = ttk.Button(top, text="Rename", command=self.rename)
        self.rename_button.pack(side="right", padx=5)
        self.title = tk.Label(top, bg=WHITE, fg=INK, anchor="w", font=("Segoe UI", 12, "bold"))
        self.title.pack(fill="x", expand=True)
        self.subtitle = tk.Label(detail, bg=WHITE, fg=MUTED, anchor="w", font=("Segoe UI", 9))
        self.subtitle.pack(fill="x", pady=(3, 10))
        controls = tk.Frame(detail, bg=PAPER, padx=8, pady=7)
        controls.pack(fill="x")
        self.play = ttk.Button(controls, text="Play", width=6, style="Start.TButton", command=self.toggle)
        self.play.pack(side="left")
        self.elapsed = tk.Label(controls, bg=PAPER, fg=INK, font=("Segoe UI", 9))
        self.elapsed.pack(side="right")
        self.seek = ttk.Scale(controls, orient="horizontal", from_=0, to=1)
        self.seek.pack(fill="x", expand=True, padx=8, pady=4)
        self.seek.bind("<ButtonPress-1>", self.drag)
        self.seek.bind("<ButtonRelease-1>", self.seek_to)
        self.seek.bind("<KeyRelease>", self.seek_to)
        footer = tk.Frame(detail, bg=WHITE)
        footer.pack(side="bottom", fill="x", pady=(8, 0))
        self.action = ttk.Button(footer, command=self.retry_or_recover)
        self.open_text = ttk.Button(footer, text="Open transcript", command=self.open_transcript)
        self.open_text.pack(side="left")
        self.note = tk.Label(detail, bg=WHITE, fg="#94451d", anchor="w", justify="left",
                             font=("Segoe UI", 9), wraplength=int(370 * unit))
        self.note.pack(fill="x", pady=3)
        scroll = ttk.Scrollbar(detail)
        scroll.pack(side="right", fill="y")
        self.text = tk.Text(detail, font=("Segoe UI", 10), bg=WHITE, fg=INK, relief="flat",
                            wrap="word", height=5, width=20, spacing3=5, yscrollcommand=scroll.set)
        self.text.pack(fill="both", expand=True)
        scroll.configure(command=self.text.yview)
        self.text.tag_configure("match", background="#ffe8a9", foreground=INK)
        self.text.tag_configure("time", foreground=ACCENT, underline=True)
        self.text.tag_bind("time", "<Button-1>", self.play_line)
        self.text.tag_bind("time", "<Enter>", lambda event: self.text.configure(cursor="hand2"))
        self.text.tag_bind("time", "<Leave>", lambda event: self.text.configure(cursor="xterm"))
        self.display(None)

    def refresh(self):
        if self.window is None:
            return
        self.count.configure(text="Reading calls…")
        self.worker = self.archive.job[0] if self.archive.job else None
        self.requests.put(("scan", self.worker))
        self.search()

    def delay_search(self, *_):
        if self.search_timer:
            self.window.after_cancel(self.search_timer)
        self.search_timer = self.window.after(180, self.search)

    def search(self):
        self.revision += 1
        self.requests.put(("search", self.revision, self.query.get(), self.favorites.get()))

    def poll(self):
        while True:
            try:
                event, *payload = self.results.get_nowait()
            except Empty:
                break
            if event == "error":
                self.note.configure(text=payload[0])
                self.count.configure(text="Refresh to try again")
            elif event == "calls" and payload[0] == self.revision:
                self.populate(payload[1])
            elif self.selected and payload[0] == self.selected.key:
                if event == "body":
                    self.write_body(payload[1])
                elif event == "duration":
                    self.length = payload[1]
                    self.seek.configure(to=max(1, self.length), state="normal" if self.length else "disabled")
                    self.update_clock()
        if self.player:
            self.position = self.player.position
            if not self.dragging:
                self.update_clock()
            if self.player.finished.is_set():
                if self.player.error:
                    self.note.configure(text=self.player.error)
                self.stop_playback()
                self.position = 0
                self.update_clock()
        if self.worker != (self.archive.job[0] if self.archive.job else None):
            self.refresh()
        self.timer = self.window.after(100 if self.player else 250, self.poll)

    def populate(self, calls):
        previous = self.selected.key if self.selected else None
        self.calls = {item.key: item for item in calls}
        self.count.configure(text=f"{len(calls)} call" + ("" if len(calls) == 1 else "s"))
        self.listing.delete(*self.listing.get_children())
        for call in calls:
            label = ("★  " if call.favorite else "") + (call.title or call.when)
            needs_review = call.status in ("Failed", "Check audio", "Unconfirmed", "Unreadable")
            self.listing.insert("", "end", iid=call.key, text=label, values=(call.status,),
                                tags=("review",) if needs_review else ())
        if calls:
            key = previous if previous in self.calls else calls[0].key
            self.listing.selection_set(key)
            self.listing.focus(key)
            self.listing.see(key)
            self.display(self.calls[key])
        else:
            self.display(None)

    def choose(self, event):
        keys = self.listing.selection()
        if keys and self.calls.get(keys[0]) != self.selected:
            self.display(self.calls.get(keys[0]))

    def display(self, call):
        if not call or not self.selected or self.selected.key != call.key:
            self.stop_playback()
            self.position = self.length = 0
            self.seek.configure(state="disabled")
        self.selected = call
        self.update_clock()
        self.note.configure(text="")
        self.title.configure(text=call.label if call else "No calls to show")
        self.subtitle.configure(text=f"{call.when}  ·  {call.status}" if call else "")
        self.favorite.configure(text="★ Favorite" if call and call.favorite else "☆ Favorite",
                                state="normal" if call else "disabled")
        self.rename_button.configure(state="normal" if call else "disabled")
        self.play.configure(state="normal" if call and call.source else "disabled")
        self.open_text.configure(state="normal" if call and call.transcript else "disabled")
        self.action.pack_forget()
        if call and call.status in ("Unconfirmed", "Failed"):
            self.action.configure(text="Recover call…" if call.status == "Unconfirmed" else "Retry transcript")
            self.action.pack(side="right")
        self.write_body("")
        if call:
            self.requests.put(("read", call))

    def write_body(self, body):
        self.text.configure(state="normal")
        self.text.delete("1.0", "end")
        lines = body.splitlines()
        self.links = {}
        for index, line in enumerate(lines, 1):
            seconds = timestamp(line)
            if seconds is not None and self.selected.source:
                self.links[index] = seconds
                self.text.insert("end", clock(seconds), "time")
                line = "   " + STAMP.sub("", line, count=1)
            self.text.insert("end", line + "\n")
        if self.selected and not body:
            messages = {"Unconfirmed": "Review the audio before recovering this recording.",
                        "Failed": "Transcription failed. The recording is available to play.",
                        "Queued": "Waiting to transcribe this recording.",
                        "Transcribing": "Transcribing this recording locally…",
                        "Audio only": "Only the recording was kept.",
                        "Original": "Recovery kept this original. Look for the recovered copy in the list.",
                        "Unreadable": "The transcript could not be read. Check the original file."}
            self.text.insert("end", messages.get(self.selected.status, ""))
        query = self.query.get().strip()
        if body and query:
            start = "1.0"
            while found := self.text.search(query, start, stopindex="end", nocase=True):
                start = f"{found}+{len(query)}c"
                self.text.tag_add("match", found, start)
            if self.text.tag_ranges("match"):
                self.text.see(self.text.tag_ranges("match")[0])
        self.text.configure(state="disabled")

    def save_fields(self, **changes):
        try:
            set_metadata(self.archive.recordings.parent, self.selected.key, **changes)
            self.refresh()
        except (OSError, ValueError) as error:
            self.note.configure(text=str(error))

    def star(self):
        if self.selected:
            self.save_fields(favorite=not self.selected.favorite)

    def rename(self):
        call = self.selected
        if call:
            title = simpledialog.askstring("Rename call", "Display name (clear to restore the filename)",
                                           initialvalue=call.title, parent=self.window)
            if title is not None and call == self.selected:
                self.save_fields(title=title.strip())

    def open_transcript(self):
        try:
            os.startfile(checked_path(self.selected.transcript))
        except (OSError, ValueError) as error:
            self.note.configure(text=str(error))

    def retry_or_recover(self):
        call = self.selected
        try:
            if call.status == "Failed":
                self.archive.retry_one(call.source)
            elif call.status == "Unconfirmed":
                self.require_idle()
                self.stop_playback()
                mode = RecoveryMode(self.window, call.label).result
                if not mode:
                    return
                self.require_idle()
                self.archive.recover(call.source, mode)
            self.refresh()
        except (OSError, RuntimeError, ValueError) as error:
            messagebox.showerror("Call history", str(error), parent=self.window)

    @property
    def playing(self):
        return self.player is not None and not self.player.finished.is_set()

    def stop_playback(self):
        if self.player:
            self.player.stop()
            self.position = self.player.position
            self.player = None
            self.play.configure(text="Play")

    def toggle(self):
        if self.playing:
            self.stop_playback()
        else:
            self.play_from(self.position)

    def play_line(self, event):
        index = int(self.text.index(f"@{event.x},{event.y}").split(".")[0])
        if index in self.links:
            self.play_from(self.links[index])

    def play_from(self, seconds):
        if not self.selected or not self.selected.source:
            return
        try:
            self.require_idle()
            source = checked_path(self.selected.source)
            self.stop_playback()
            self.note.configure(text="")
            self.player = Playback(source, seconds)
            self.play.configure(text="Pause")
        except (OSError, RuntimeError, ValueError) as error:
            self.note.configure(text=str(error))

    def update_clock(self):
        self.elapsed.configure(text=clock(self.position) + " / " + (clock(self.length) if self.length else "—"))
        self.seek.set(self.position)

    def drag(self, event):
        self.dragging = True

    def seek_to(self, event):
        self.dragging = False
        self.position = self.seek.get()
        if self.playing:
            self.play_from(self.position)
        self.update_clock()

    def close(self):
        if self.window is None:
            return
        self.stop_playback()
        self.closed.set()
        self.requests.put(("close",))
        self.window.after_cancel(self.timer)
        if self.search_timer:
            self.window.after_cancel(self.search_timer)
        self.window.destroy()
        self.window = None


class RecoveryMode(simpledialog.Dialog):
    def body(self, frame):
        ttk.Label(frame, text="Choose the original recording mode to recover this call and queue "
                  "a transcript. The original audio will be kept.", wraplength=380).pack(pady=8)
        self.mode = ttk.Combobox(frame, state="readonly", width=34, values=list(MODES.values()))
        self.mode.pack(fill="x", pady=8)
        return self.mode

    def validate(self):
        return self.mode.current() >= 0

    def apply(self):
        self.result = list(MODES)[self.mode.current()]
