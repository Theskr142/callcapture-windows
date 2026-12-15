"""On-demand searchable call history and local playback."""

from bisect import bisect_right
from datetime import datetime
import os
from queue import Empty, SimpleQueue
from threading import Event, Thread
import tkinter as tk
from tkinter import font, messagebox, simpledialog, ttk

from library import Library, STAMP, checked_path, match_spans, set_metadata, timestamp
from panel import MODES
from playback import Playback, duration
from theme import ACCENT, DANGER, INK, LINE, MUTED, PAPER, SOFT, WHITE, configure, header, icon
from windows import display_work_area, show_dialog, show_in_folder


def clock(seconds):
    minutes, seconds = divmod(max(0, int(seconds)), 60)
    return f"{minutes // 60}:{minutes % 60:02}:{seconds:02}" if minutes >= 60 else f"{minutes}:{seconds:02}"


def call_date(call, *, full=False):
    """Use a readable date for standard calls and retain nonstandard filenames."""
    try:
        when = datetime.strptime(call.when, "%Y-%m-%d   %H:%M:%S")
    except ValueError:
        return call.when if full else call.label
    date = f"{when:%b} {when.day}"
    if full or when.year != datetime.now().year:
        date += f", {when.year}"
    return f"{date}   {when.strftime('%I:%M:%S %p').lstrip('0')}"


def serve(archive, requests, results, closed):
    """No Tk calls or access to live audio sources from this thread."""
    library = Library(archive)
    scanned = False
    try:
        while not closed.is_set():
            command, *args = requests.get()
            if command == "close":
                break
            try:
                if command == "scan":
                    scanned = False
                    library.scan(args[0], closed.is_set)
                    scanned = True
                elif command == "search" and scanned:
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
                results.put(("error", command, str(error)))
    finally:
        library.close()


class History:
    def __init__(self, parent, archive, require_idle, in_call=lambda: False):
        self.parent = parent
        self.archive = archive
        self.require_idle = require_idle
        self.in_call = in_call
        self.window = self.player = None

    def show(self, display=""):
        work = display_work_area(display)
        if self.window is not None:
            show_dialog(self.window, work)
            self.refresh()
            self.focus_search()
            return
        self.window = win = tk.Toplevel(self.parent)
        win.withdraw()
        configure(win)
        win.title("Call history · CallCapture")
        win.protocol("WM_DELETE_WINDOW", self.close)
        win.bind("<Escape>", self.escape)
        win.bind("<Control-f>", self.focus_search)
        win.bind("<Control-r>", lambda event: self.refresh())
        win.bind("<Control-g>", lambda event: self.find_match(1))
        win.bind("<Control-Shift-G>", lambda event: self.find_match(-1))
        win.bind("<F2>", lambda event: self.rename())
        self.calls = {}
        self.selected = None
        self.revision = 0
        self.length = self.position = 0
        self.cues = []
        self.active_line = None
        self.dragging = False
        self.search_timer = None
        self.query = tk.StringVar(win)
        self.favorites = tk.BooleanVar(win)
        self._layout(work)
        # Handle these before the widget's own arrows can move the selection or seek.
        for widget in (win, self.search_box, self.listing, self.text, self.seek):
            widget.bind("<Alt-Up>", lambda event: self.step_call(-1))
            widget.bind("<Alt-Down>", lambda event: self.step_call(1))
        self.closed = Event()
        self.requests = SimpleQueue()
        self.results = SimpleQueue()
        Thread(target=serve, args=(self.archive, self.requests, self.results, self.closed),
               name="Call library", daemon=True).start()
        self.refresh()
        self.timer = win.after(100, self.poll)
        show_dialog(win, work)
        self.search_box.focus_set()

    def _layout(self, work):
        win = self.window
        unit = win.winfo_fpixels("1i") / 96
        width = min(round(1080 * unit), work.right - work.left - 48)
        height = min(round(700 * unit), work.bottom - work.top - 56)
        win.geometry(f"{width}x{height}")
        win.minsize(min(width, round(820 * unit)), min(height, round(450 * unit)))
        win.configure(bg=PAPER)
        tight = height < 540 * unit
        gap = round((6 if tight else 12) * unit)
        header(win, "Call history", "" if tight else "Search by name, date (YYYY-MM-DD) or transcript. "
               "Alt+↑ / Alt+↓ changes calls. Click a timestamp to listen.",
               icon="history").pack(fill="x")
        toolbar = tk.Frame(win, bg=WHITE, padx=14, pady=gap)
        toolbar.pack(fill="x")
        tk.Label(toolbar, text=" Search", image=icon(win, "search", 17, MUTED), compound="left",
                 bg=WHITE, fg=INK, font=("Segoe UI", 10, "bold")).pack(side="left", padx=(0, 10))
        ttk.Button(toolbar, text=" Refresh", image=icon(win, "refresh", 16), compound="left",
                   command=self.refresh).pack(side="right")
        self.favorites_only = ttk.Checkbutton(toolbar, text="Favorites only", variable=self.favorites,
                                              command=self.search)
        self.favorites_only.pack(side="right", padx=14)
        self.clear = ttk.Button(toolbar, text="Clear", style="Quiet.TButton", command=self.reset_filters,
                                state="disabled", width=5)
        self.clear.pack(side="right", padx=(4, 0))
        self.search_box = ttk.Entry(toolbar, textvariable=self.query, font=("Segoe UI", 11))
        self.search_box.pack(side="left", fill="x", expand=True)
        self.search_box.bind("<Down>", self.focus_list)
        self.search_box.bind("<Return>", self.focus_list)
        self.query.trace_add("write", self.delay_search)

        split = tk.PanedWindow(win, orient="horizontal", bg=PAPER, sashwidth=gap,
                               bd=0, relief="flat", opaqueresize=True)
        split.pack(fill="both", expand=True, padx=gap, pady=gap)
        left = tk.Frame(split, bg=WHITE, highlightthickness=1, highlightbackground=LINE)
        split.add(left, width=round(width * .36), minsize=min(round(width * .35), round(280 * unit)))
        bar = tk.Frame(left, bg=WHITE, padx=12, pady=gap)
        bar.pack(fill="x")
        ttk.Label(bar, text="Recent calls", style="Section.TLabel").pack(side="left")
        self.count = tk.Label(bar, bg=SOFT, fg=ACCENT, padx=8, pady=2, font=("Segoe UI", 9, "bold"))
        self.count.pack(side="right")
        tk.Frame(left, bg=LINE, height=1).pack(fill="x")
        style = ttk.Style(win)
        style.configure("Calls.Treeview", rowheight=round(41 * unit), font=("Segoe UI", 10), borderwidth=0,
                        foreground=INK, background=WHITE, fieldbackground=WHITE)
        style.map("Calls.Treeview", background=[("selected", SOFT)], foreground=[("selected", ACCENT)])
        self.listing = ttk.Treeview(left, style="Calls.Treeview", columns=("name", "status"),
                                    show="", selectmode="browse", takefocus=True)
        self.listing.column("name", width=round(218 * unit), minwidth=70)
        self.listing.column("status", width=round(107 * unit), minwidth=60, stretch=False, anchor="e")
        self.listing.tag_configure("review", foreground=DANGER)
        self.listing.tag_configure("stripe", background="#F8FAFC")
        scroll = ttk.Scrollbar(left, command=self.listing.yview)
        scroll.pack(side="right", fill="y")
        self.listing.configure(yscrollcommand=scroll.set)
        self.listing.pack(fill="both", expand=True)
        self.listing.bind("<<TreeviewSelect>>", self.choose)
        for key in ("<Return>", "<space>"):
            self.listing.bind(key, self.toggle_key)

        detail = tk.Frame(split, bg=WHITE, padx=14, pady=gap, highlightthickness=1, highlightbackground=LINE)
        split.add(detail, minsize=min(round(width * .55), round(445 * unit)), stretch="always")
        self.content = tk.Frame(detail, bg=WHITE)
        self.empty = tk.Frame(detail, bg=WHITE)
        tk.Label(self.empty, image=icon(win, "history", 36, ACCENT), bg=WHITE).pack(pady=(0, 10))
        self.empty_title = ttk.Label(self.empty, style="Title.TLabel")
        self.empty_title.pack()
        self.empty_hint = ttk.Label(self.empty, style="Muted.TLabel", justify="center", wraplength="3.4i")
        self.empty_hint.pack(pady=8)
        self.show_all = ttk.Button(self.empty, text="Show all calls", command=self.reset_filters)
        self.note = tk.Label(detail, bg=WHITE, fg=DANGER, anchor="w", justify="left",
                             font=("Segoe UI", 9), wraplength=round(360 * unit))
        self.note.pack(side="bottom", fill="x")
        top = tk.Frame(self.content, bg=WHITE)
        top.pack(fill="x")
        self.favorite = ttk.Button(top, compound="left", command=self.star, style="Quiet.TButton")
        self.favorite.pack(side="right")
        self.rename_button = ttk.Button(top, text=" Rename", image=icon(win, "edit", 15), compound="left",
                                        style="Quiet.TButton", command=self.rename)
        self.rename_button.pack(side="right", padx=(0, 5))
        self.title_font = font.Font(win, family="Segoe UI", size=13, weight="bold")
        self.title = tk.Label(top, bg=WHITE, fg=INK, anchor="w", width=1, font=self.title_font)
        self.title.pack(fill="x", expand=True)
        self.title.bind("<Configure>", self.fit_title)
        info = tk.Frame(self.content, bg=WHITE)
        info.pack(fill="x", pady=(1, gap))
        self.reveal = ttk.Button(info, text=" Show in folder", image=icon(win, "folder", 16), compound="left",
                                 style="Quiet.TButton", command=self.reveal_call)
        self.reveal.pack(side="right")
        self.subtitle = tk.Label(info, bg=WHITE, fg=MUTED, anchor="w", font=("Segoe UI", 10), width=1)
        self.subtitle.pack(side="left", fill="x", expand=True)

        controls = tk.Frame(self.content, bg=PAPER, padx=8, pady=7)
        controls.pack(fill="x")
        self.play = ttk.Button(controls, text=" Play", image=icon(win, "play", 15, WHITE), compound="left",
                               width=7, style="Start.TButton", command=self.toggle)
        self.play.pack(side="left")
        self.elapsed = tk.Label(controls, bg=PAPER, fg=INK, font=("Consolas", 10))
        self.elapsed.pack(side="right")
        self.seek = ttk.Scale(controls, orient="horizontal", from_=0, to=1, takefocus=True)
        self.seek.pack(fill="x", expand=True, padx=8, pady=4)
        self.seek.bind("<ButtonPress-1>", self.drag)
        self.seek.bind("<ButtonRelease-1>", self.seek_to)
        for key in ("Left", "Right", "Up", "Down", "Home", "End"):
            self.seek.bind(f"<KeyRelease-{key}>", self.seek_to)
        line = tk.Frame(self.content, bg=WHITE)
        line.pack(fill="x", pady=(gap, 6))
        ttk.Label(line, text="Transcript", style="Section.TLabel").pack(side="left")
        self.action = ttk.Button(line, command=self.retry_or_recover, compound="left")
        self.open_text = ttk.Button(line, text=" Open file", image=icon(win, "folder", 16), compound="left",
                                    style="Quiet.TButton", command=self.open_transcript)
        self.matches = ttk.Frame(line)
        self.match_label = ttk.Label(self.matches, style="Muted.TLabel")
        self.match_label.pack(side="left", padx=4)
        self.previous_match = ttk.Button(self.matches, text="↑", width=2, command=lambda: self.find_match(-1))
        self.previous_match.pack(side="left")
        self.next_match = ttk.Button(self.matches, text="↓", width=2, command=lambda: self.find_match(1))
        self.next_match.pack(side="left", padx=(3, 5))
        scroll = ttk.Scrollbar(self.content)
        scroll.pack(side="right", fill="y")
        self.text = tk.Text(self.content, font=("Segoe UI", 11), bg=WHITE, fg=INK, relief="flat", takefocus=True,
                            wrap="word", height=5, width=20, padx=5, pady=4, spacing1=3, spacing2=3, spacing3=5,
                            selectbackground=ACCENT, selectforeground=WHITE, yscrollcommand=scroll.set)
        self.text.pack(fill="both", expand=True)
        scroll.configure(command=self.text.yview)
        self.text.tag_configure("current", background=SOFT)
        self.text.tag_configure("meta", foreground=MUTED, font=("Segoe UI", 9), spacing3=1)
        self.text.tag_configure("warning", foreground=DANGER)
        self.text.tag_configure("time", foreground=ACCENT, underline=True, font=("Consolas", 10, "bold"))
        self.text.tag_configure("mic", foreground=ACCENT, font=("Segoe UI", 10, "bold"))
        self.text.tag_configure("call", foreground="#315D9B", font=("Segoe UI", 10, "bold"))
        self.text.tag_configure("match", background="#FFE6A2", foreground=INK)
        self.text.tag_configure("focus_match", background="#FFCA59")
        self.text.tag_raise("sel")
        self.text.tag_bind("time", "<Button-1>", self.play_line)
        self.text.tag_bind("time", "<Enter>", lambda event: self.text.configure(cursor="hand2"))
        self.text.tag_bind("time", "<Leave>", lambda event: self.text.configure(cursor="xterm"))
        self.text.bind("<Tab>", lambda e: self.move_focus(1))
        self.text.bind("<Shift-Tab>", lambda e: self.move_focus(-1))
        self.display(None)
        self.empty_title.configure(text="Loading calls…")
        self.empty_hint.configure(text="Building the search index on this PC.")

    def fit_title(self, event=None):
        call = self.selected
        if not call:
            return
        title = call.title or call_date(call)
        width = self.title.winfo_width() - 6
        if self.title_font.measure(title) > width:
            lo, hi = 0, len(title)
            while lo < hi:
                mid = (lo + hi + 1) // 2
                if self.title_font.measure(title[:mid] + "…") <= width:
                    lo = mid
                else:
                    hi = mid - 1
            title = title[:lo].rstrip() + "…"
        self.title.configure(text=title)

    def move_focus(self, direction):
        destination = self.text.tk_focusNext() if direction > 0 else self.text.tk_focusPrev()
        destination.focus_set()
        return "break"

    def focus_search(self, event=None):
        self.search_box.focus_set()
        self.search_box.selection_range(0, "end")
        return "break"

    def focus_list(self, event):
        if self.calls:
            self.listing.focus_set()
        return "break"

    def step_call(self, direction):
        """Move within the visible results, without starting playback or changing the search."""
        current = self.listing.focus()
        if current:
            target = self.listing.prev(current) if direction < 0 else self.listing.next(current)
            if target:
                self.listing.selection_set(target)
                self.listing.focus(target)
                self.listing.see(target)
        return "break"

    def toggle_key(self, event):
        self.toggle()
        return "break"

    def escape(self, event):
        if self.query.get() or self.favorites.get():
            self.reset_filters()
        else:
            self.close()
        return "break"

    def reset_filters(self):
        self.favorites.set(False)
        self.query.set("")
        self.search()
        self.focus_search()

    def refresh(self):
        if self.window is None:
            return
        self.count.configure(text="Reading calls…")
        self.worker = self.archive.job[0] if self.archive.job else None
        self.recording = self.in_call()
        self.requests.put(("scan", self.worker))
        self.search()

    def delay_search(self, *_):
        if self.search_timer:
            self.window.after_cancel(self.search_timer)
        self.search_timer = self.window.after(180, self.search)

    def search(self):
        if self.search_timer:
            self.window.after_cancel(self.search_timer)
            self.search_timer = None
        self.clear.configure(state="normal" if self.query.get() or self.favorites.get() else "disabled")
        self.revision += 1
        self.requests.put(("search", self.revision, self.query.get(), self.favorites.get()))

    def poll(self):
        if self.recording != self.in_call() or self.worker != (self.archive.job[0] if self.archive.job else None):
            self.refresh()
        while True:
            try:
                event, *payload = self.results.get_nowait()
            except Empty:
                break
            if event == "error":
                if payload[0] == "scan":
                    self.populate([])
                    self.empty_title.configure(text="Couldn’t load calls")
                    self.empty_hint.configure(text="Check the archive folder, then choose Refresh.")
                    self.show_all.pack_forget()
                self.note.configure(text=payload[1])
                self.count.configure(text="Try Refresh")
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
        self.timer = self.window.after(100 if self.player else 250, self.poll)

    def populate(self, calls):
        if self.in_call():
            # A new, unmarked MKV may still be open in OBS. Only show
            # interruptions that were already identified before this call.
            calls = [call for call in calls if call.status != "Unconfirmed"
                     or call.source in self.archive.known_interruptions]
        previous = self.selected.key if self.selected else None
        self.calls = {item.key: item for item in calls}
        self.count.configure(text=f"{len(calls):,}")
        self.listing.delete(*self.listing.get_children())
        for row, call in enumerate(calls):
            label = ("★  " if call.favorite else "") + (call.title or call_date(call))
            needs_review = call.status in ("Failed", "Check audio", "Check files", "Unconfirmed", "Unreadable")
            tags = ("stripe",) if row % 2 else ()
            self.listing.insert("", "end", iid=call.key, values=("  " + label, call.status + "  "),
                                tags=tags + (("review",) if needs_review else ()))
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
        if not call or not self.selected or self.selected.key != call.key or self.selected.source != call.source:
            self.stop_playback()
            self.position = self.length = 0
            self.dragging = False
            self.seek.configure(state="disabled")
        self.selected = call
        self.note.configure(text="")
        if not call:
            self.content.pack_forget()
            self.empty.pack(expand=True)
            self.show_all.pack_forget()
            if self.query.get().strip() or self.favorites.get():
                title = "No matching calls" if self.query.get().strip() else "No favorites yet"
                hint = "Try a shorter phrase or clear the filters." if self.query.get().strip() else (
                    "Select a call and choose Favorite to keep it here.")
                self.show_all.pack(pady=5)
            else:
                title = "No calls yet"
                hint = "Your calls will appear here after you save a recording."
            self.empty_title.configure(text=title)
            self.empty_hint.configure(text=hint)
            self.write_body("")
            return
        self.empty.pack_forget()
        self.content.pack(fill="both", expand=True)
        self.fit_title()
        self.subtitle.configure(text=f"{call_date(call, full=True)}   ·   {call.status}" if call.title
                                else f"{call.status}   ·   {call.label}")
        self.favorite.configure(text=" Favorited" if call.favorite else " Favorite",
                                image=icon(self.window, "star-fill" if call.favorite else "star", 17,
                                           "#AE6D00" if call.favorite else MUTED))
        self.play.configure(state="normal" if call.source else "disabled")
        self.open_text.pack_forget()
        self.action.pack_forget()
        if call.transcript:
            self.open_text.pack(side="right")
        elif call.status == "Failed" or (call.status == "Unconfirmed" and not self.in_call()):
            recover = call.status == "Unconfirmed"
            self.action.configure(text=" Recover call…" if recover else " Retry transcript",
                                  image=icon(self.window, "recover" if recover else "retry", 16))
            self.action.pack(side="right")
        self.write_body("")
        self.update_clock()
        self.requests.put(("read", call))

    def write_body(self, body):
        self.text.configure(state="normal", cursor="xterm")
        self.text.delete("1.0", "end")
        lines = body.splitlines()
        # Keep speech at the top on small displays. Move only the generated
        # boilerplate below it, keeping audio warnings and unfamiliar text first.
        meta = ("Recording:", "Audio mode:", "Engine:", "Machine transcript.", "Track labels")
        if lines and lines[0].startswith("Recording:") and "" in lines:
            boundary = lines.index("")
            info = [line for line in lines[:boundary] if line.startswith(meta)]
            warnings = [line for line in lines[:boundary] if not line.startswith(meta)]
            lines = warnings + lines[boundary + 1:] + [""] + info
        self.links = {}
        self.active_line = None
        for index, line in enumerate(lines, 1):
            seconds = timestamp(line)
            if seconds is not None and self.selected.source:
                self.links[index] = seconds
                self.text.insert("end", clock(seconds), "time")
                self.text.insert("end", "   ")
                line = STAMP.sub("", line, count=1)
                for label, tag in (("[Mic]", "mic"), ("[Call audio]", "call")):
                    if line.startswith(label):
                        self.text.insert("end", label, tag)
                        line = line[len(label):]
                        break
            tag = ()
            if line.startswith(meta):
                tag = ("meta",)
            elif line.startswith(("Track check:", "[No speech detected]")):
                tag = ("warning",)
            self.text.insert("end", line + "\n", tag)
        self.cues = sorted((seconds, index) for index, seconds in self.links.items())
        if self.selected and not body:
            messages = {"Unconfirmed": "Review the audio before recovering this recording.",
                        "Check files": "Save information is missing or inconsistent. Keep the recording. "
                                       "Check its .mkv.ready file and other matching files against a backup. "
                                       "Choose Refresh after repair.",
                        "Failed": "Transcription failed. The recording is available to play.",
                        "Queued": "Waiting to transcribe this recording.",
                        "Transcribing": "Transcribing this recording locally…",
                        "Audio only": "Only the recording was kept.",
                        "Original": "Recovery kept this original. Look for the recovered copy in the list.",
                        "Unreadable": "The transcript could not be read. Check the original file."}
            self.text.insert("end", messages.get(self.selected.status, ""))
        self.matches.pack_forget()
        self.hits = []
        self.hit = -1
        query = self.query.get().strip()
        if body and query:
            # Search the rendered text, whose timestamps differ from the TXT.
            # Advance relative to the previous hit, including across lines.
            previous, cursor = 0, "1.0"
            for start, end in match_spans(self.text.get("1.0", "end-1c"), query):
                first = self.text.index(f"{cursor}+{start - previous}c")
                cursor = self.text.index(f"{first}+{end - start}c")
                self.text.tag_add("match", first, cursor)
                self.hits.append((first, cursor))
                previous = end
            if self.hits:
                self.matches.pack(side="right")
                self.find_match(1)
        if not self.hits:
            self.text.yview_moveto(0)
        self.text.configure(state="disabled")

    def find_match(self, step):
        if self.hits:
            self.hit = (self.hit + step) % len(self.hits)
            start, end = self.hits[self.hit]
            self.text.tag_remove("focus_match", "1.0", "end")
            self.text.tag_add("focus_match", start, end)
            self.text.see(start)
            self.match_label.configure(text=f"{self.hit + 1} / {len(self.hits)}")
        return "break"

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
            title = RenameCall(self.window, call).result
            # A worker may finish while the modal dialog is open. The same
            # archive key then has a different status and transcript path.
            if title is not None and self.selected and call.key == self.selected.key:
                self.save_fields(title=title.strip())

    def open_transcript(self):
        if not self.selected or not self.selected.transcript:
            return
        try:
            os.startfile(checked_path(self.selected.transcript))
        except (OSError, ValueError) as error:
            self.note.configure(text=str(error))

    def reveal_call(self):
        call = self.selected
        if call:
            try:
                show_in_folder(checked_path(call.source or call.transcript))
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
                mode = RecoveryMode(self.window, "Recover recording").result
                if not mode or self.selected != call:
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
            self.play.configure(text=" Play", image=icon(self.window, "play", 15, WHITE))
            self.update_clock()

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
            self.position = seconds
            self.play.configure(text=" Pause", image=icon(self.window, "pause", 15, WHITE))
            self.update_clock()
        except (OSError, RuntimeError, ValueError) as error:
            self.note.configure(text=str(error))

    def update_clock(self):
        self.elapsed.configure(text=clock(self.position) + " / " + (clock(self.length) if self.length else "—"))
        self.seek.set(self.position)
        # Keep the current speech line in view as playback crosses a timestamp.
        i = bisect_right(self.cues, (self.position, float("inf"))) - 1
        line = self.cues[i][1] if i >= 0 and self.playing else None
        if self.active_line != line:
            self.active_line = line
            self.text.tag_remove("current", "1.0", "end")
            if line:
                self.text.tag_add("current", f"{line}.0", f"{line}.end")
                self.text.see(f"{line}.0")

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


class CallDialog(simpledialog.Dialog):
    """Keep the title, action row and keyboard navigation consistent."""

    def heading(self, frame, title, symbol):
        self.configure(bg=WHITE)
        frame.configure(bg=WHITE, padx=14, pady=10)
        ttk.Label(frame, text=" " + title, image=icon(frame, symbol, 20, ACCENT),
                  compound="left", style="Title.TLabel").pack(anchor="w")

    def buttonbox(self):
        row = ttk.Frame(self, padding=(20, 0, 20, 16))
        row.pack(fill="x")
        self.confirm = ttk.Button(row, text=self.action, command=self.ok, style="Start.TButton")
        self.confirm.pack(side="right")
        ttk.Button(row, text="Cancel", command=self.cancel).pack(side="right", padx=8)
        self.bind("<Escape>", self.cancel)
        self.bind("<Return>", self.ok)


class RenameCall(CallDialog):
    action = "Save name"

    def __init__(self, parent, call):
        self.call = call
        super().__init__(parent, "Rename call")

    def body(self, frame):
        self.heading(frame, "Rename call", "edit")
        ttk.Label(frame, text=call_date(self.call, full=True), style="Muted.TLabel").pack(anchor="w", pady=6)
        self.name = ttk.Entry(frame, width=40)
        self.name.insert(0, self.call.title)
        self.name.selection_range(0, "end")
        self.name.pack(fill="x", pady=5)
        ttk.Label(frame, text="Clear the name to restore the original title. Your files keep their names.",
                  style="Muted.TLabel", wraplength="3.8i", justify="left").pack(anchor="w", pady=(6, 0))
        return self.name

    def apply(self):
        self.result = self.name.get()


class RecoveryMode(CallDialog):
    action = "Recover call"

    def body(self, frame):
        self.heading(frame, "Recover recording", "recover")
        ttk.Label(frame, text="Choose how you recorded this call. CallCapture will check the audio and "
                  "queue a transcript. The original recording stays in place.", style="Muted.TLabel",
                  wraplength="3.8i", justify="left").pack(anchor="w", pady=12)
        ttk.Label(frame, text="Original audio", style="Section.TLabel").pack(anchor="w")
        self.mode = ttk.Combobox(frame, state="readonly", width=37, values=list(MODES.values()))
        self.mode.set("Choose recording mode")
        self.mode.pack(fill="x", pady=(4, 0))
        self.mode.bind("<<ComboboxSelected>>", lambda event: self.confirm.configure(state="normal"))
        return self.mode

    def buttonbox(self):
        super().buttonbox()
        self.confirm.configure(state="disabled")

    def validate(self):
        return self.mode.current() >= 0

    def apply(self):
        self.result = list(MODES)[self.mode.current()]
