"""Modeless storage dashboard. All file enumeration runs outside Tk."""

import tkinter as tk
from tkinter import messagebox, ttk

import theme
from storage import DAYS, Rules, apply, hours, preview, usage
from windows import display_work_area, show_dialog


PERIODS = ("Keep forever",) + tuple(f"{days} days" for days in DAYS[1:])


def amount(value):
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if value < 1024 or unit == "TiB":
            return f"{value:,.1f} {unit}" if unit != "B" else f"{value} B"
        value /= 1024


def show_storage(window, retention, bitrate=128, settings=None, *, display=""):
    work = display_work_area(display)
    if not retention.dashboard:
        retention.dashboard = Dashboard(window, retention, bitrate, settings, work)
    show_dialog(retention.dashboard.win, work)
    return retention.dashboard


class Dashboard:
    def __init__(self, parent, retention, bitrate, settings, work):
        self.service = retention
        self.archive = retention.archive
        self.root = self.archive.recordings.parent
        self.plan = self.task = self.timer = None
        self.bitrate = bitrate
        self.win = win = tk.Toplevel(parent)
        win.withdraw()
        win.title("Storage · CallCapture")
        win.protocol("WM_DELETE_WINDOW", self.close)
        win.bind("<Escape>", lambda event: self.close())
        theme.configure(win)
        available = work.bottom - work.top - 56
        self.compact = available < theme.px(win, 410)
        header = theme.header(win, "Storage", "Check available space and manage older calls.", icon="storage")
        header.pack(fill="x")
        self.tabs = ttk.Notebook(win)
        self._overview(settings)
        self._cleanup()
        self.tabs.enable_traversal()
        footer = tk.Frame(win, bg=theme.PAPER, padx=15, pady=3 if self.compact else 10)
        footer.pack(side="bottom", fill="x")
        self.policy = tk.Label(footer, bg=theme.PAPER, fg=theme.MUTED, font=("Segoe UI", 10, "bold"))
        self.policy.pack(side="left")
        ttk.Button(footer, text="Close", command=self.close).pack(side="right")
        self.tabs.pack(fill="both", expand=True, padx=14, pady=(0 if self.compact else 12, 0))
        self.submit(self.measure, usage, self.archive)
        win.update_idletasks()
        width = min(work.right - work.left - 50, max(win.winfo_pixels("7i"), win.winfo_reqwidth()))
        height = min(available, win.winfo_reqheight())
        # The native title bar identifies the window even on small displays.
        chrome = win.winfo_reqheight() - self.tabs.winfo_reqheight()
        if self.compact or self.overview.winfo_reqheight() + chrome + 50 > height:
            header.pack_forget()
        win.minsize(width, height)
        win.geometry(f"{width}x{height}")

    def _page(self, title):
        page = ttk.Frame(self.tabs, padding=(16, 4 if self.compact else 14))
        self.tabs.add(page, text=title)
        page.columnconfigure(0, weight=1)
        return page

    def _overview(self, settings):
        self.overview = page = self._page("Overview")
        top = tk.Frame(page, bg=theme.SOFT, padx=14, pady=2 if self.compact else 9)
        top.grid(row=0, column=0, sticky="ew")
        top.columnconfigure((0, 2), weight=1, uniform="metric")
        figures = ("Segoe UI", 14 if self.compact else 18, "bold")
        self.free = tk.Label(top, text="…", font=figures, bg=theme.SOFT, fg=theme.ACCENT)
        self.estimate = tk.Label(top, text="…", font=figures, bg=theme.SOFT, fg=theme.ACCENT)
        for col, caption, value in ((0, "Free on archive drive", self.free),
                                    (2, "Estimated recording time", self.estimate)):
            tk.Label(top, text=caption, font=("Segoe UI", 10), bg=theme.SOFT, fg=theme.INK).grid(
                row=0, column=col, sticky="w")
            value.grid(row=1, column=col, sticky="w")
        tk.Frame(top, bg=theme.LINE, width=1).grid(row=0, column=1, rowspan=2, sticky="ns", padx=14)

        heading = ttk.Frame(page)
        heading.grid(row=1, column=0, sticky="ew", pady=2 if self.compact else (12, 4))
        self.total = ttk.Label(heading, text="Measuring file sizes…", style="Section.TLabel")
        self.total.pack(side="left")
        self.reload = ttk.Button(heading, text="Refresh", style="Quiet.TButton", compound="left",
                                 image=theme.icon(heading, "refresh", color=theme.ACCENT),
                                 command=lambda: self.submit(self.measure, usage, self.archive))
        self.reload.pack(side="right")

        breakdown = ttk.Frame(page)
        breakdown.grid(row=2, column=0, sticky="nsew")
        page.rowconfigure(2, weight=1)
        breakdown.columnconfigure(1, weight=1)
        breakdown.rowconfigure((0, 1, 2), weight=1, uniform="category")
        self.values, self.bars = [], []
        for row, (label, symbol, color) in enumerate((("App files", "storage", theme.NAVY),
                                                     ("Recordings", "mic", theme.ACCENT),
                                                     ("Transcripts", "transcript", "#476EB2"))):
            ttk.Label(breakdown, text="  " + label, image=theme.icon(breakdown, symbol, color=color),
                      compound="left").grid(row=row, column=0, sticky="w", pady=1 if self.compact else 5)
            track = tk.Frame(breakdown, bg=theme.PAPER, width=1, height=theme.px(page, 8))
            track.grid(row=row, column=1, sticky="ew", padx=18)
            self.bars.append(tk.Frame(track, bg=color))
            value = ttk.Label(breakdown, text="…", width=14, anchor="e", font=("Segoe UI", 10, "bold"))
            value.grid(row=row, column=2, sticky="e")
            self.values.append(value)
        ttk.Label(page, text="Sizes are shown before Windows compression.", style="Muted.TLabel").grid(
            row=3, column=0, sticky="w", pady=1 if self.compact else (5, 8))
        ttk.Separator(page).grid(row=4, column=0, sticky="ew", pady=2 if self.compact else (4, 10))
        destination = ttk.Frame(page)
        destination.grid(row=5, column=0, sticky="ew")
        self.settings = None
        if settings:
            self.settings = ttk.Button(destination, text="Quality and location…", compound="left",
                                       image=theme.icon(destination, "settings", color=theme.ACCENT),
                                       command=lambda: (self.close(), settings()))
            self.settings.pack(side="right")
        ttk.Label(destination, text="Archive folder", style="Section.TLabel").pack(anchor="w")
        ttk.Label(destination, text=f"Recording at {self.bitrate} kbps per track", style="Muted.TLabel").pack(anchor="w")
        self.path = ttk.Entry(page)
        self.path.insert(0, str(self.root))
        self.path.configure(state="readonly")
        self.path.grid(row=6, column=0, sticky="ew", pady=(2 if self.compact else 8, 0))

    def _cleanup(self):
        page = self._page("Cleanup")
        page.rowconfigure(3, weight=1)
        controls = ttk.Frame(page)
        controls.grid(row=0, column=0, sticky="ew")
        controls.columnconfigure((0, 1), weight=1, uniform="fields")
        self.choices = []
        active = self.service.policy.rules if self.service.policy else Rules()
        for col, (label, days) in enumerate((("Keep recordings", active.audio), ("Keep transcripts", active.text))):
            field = ttk.Combobox(controls, values=PERIODS, state="readonly", width=15)
            ttk.Label(controls, text=label, font=("Segoe UI", 10, "bold")).grid(
                row=0, column=col, sticky="w", pady=(0, 4))
            field.current(DAYS.index(days))
            field.grid(row=1, column=col, sticky="ew", padx=(0, 12))
            field.bind("<<ComboboxSelected>>", lambda event: self.reset())
            self.choices.append(field)
        self.scan = ttk.Button(controls, text="Preview cleanup", style="Start.TButton",
                               image=theme.icon(controls, "search", color=theme.WHITE),
                               compound="left", command=self.scan_now)
        self.scan.grid(row=1, column=2)
        ttk.Label(page, text="Favorites, unfinished calls and calls needing review are protected.",
                  style="Muted.TLabel").grid(row=1, column=0, sticky="w", pady=2 if self.compact else (6, 10))

        self.status = ttk.Label(page, text="", style="Section.TLabel")
        self.status.grid(row=2, column=0, sticky="w", pady=(0, 6))
        # Reserve the same space for the instructions and the results, so a
        # changing row count never pushes confirmation controls off screen.
        results = ttk.Frame(page, width=1, height=theme.px(page, 175))
        results.grid(row=3, column=0, sticky="nsew")
        results.grid_propagate(False)
        results.columnconfigure(0, weight=1)
        results.rowconfigure(0, weight=1)
        self.table = table = ttk.Frame(results)
        self.tree = tree = ttk.Treeview(table, show="headings", columns=("call", "files", "size"),
                                        selectmode="extended", height=5)
        for key, title, size, alignment in (("call", "Date and recording", 1, "w"),
                                            ("files", "Files to recycle", 150, "w"),
                                            ("size", "Size", 96, "e")):
            tree.heading(key, text=title, anchor=alignment)
            tree.column(key, width=theme.px(page, size), stretch=key == "call", anchor=alignment)
        bar = ttk.Scrollbar(table, orient="vertical", command=tree.yview)
        tree.configure(yscrollcommand=bar.set)
        bar.pack(side="right", fill="y")
        tree.pack(fill="both", expand=True)
        tree.bind("<<TreeviewSelect>>", lambda event: self.selection())
        tree.bind("<Control-a>", lambda event: self.select_all())
        self.empty = tk.Frame(results, bg=theme.PAPER, padx=10, pady=8)
        self.hint = tk.Label(self.empty, fg=theme.MUTED, bg=theme.PAPER, font=("Segoe UI", 10))
        self.hint.pack(expand=True)
        self.reset_preview()

        actions = ttk.Frame(page)
        actions.grid(row=4, column=0, sticky="ew", pady=(8, 4))
        self.select = ttk.Button(actions, text="Select all", command=self.select_all)
        self.select.pack(side="left")
        self.move = ttk.Button(actions, text="Move selected to Recycle Bin…", command=self.manual,
                               style="Danger.TButton", image=theme.icon(actions, "trash", color=theme.DANGER),
                               compound="left")
        self.move.pack(side="right")
        ttk.Label(page, text="Items in the Recycle Bin still use space until the bin is emptied.",
                  style="Muted.TLabel").grid(row=5, column=0, sticky="w")
        ttk.Separator(page).grid(row=6, column=0, sticky="ew", pady=2 if self.compact else 10)
        auto = ttk.Frame(page)
        auto.grid(row=7, column=0, sticky="ew")
        self.automatic = ttk.Button(auto, command=self.toggle)
        self.automatic.pack(side="right", padx=(10, 0))
        self.schedule = ttk.Label(auto, style="Muted.TLabel", justify="left")
        self.schedule.pack(side="left")

    def reset_preview(self, hint=None):
        self.table.grid_remove()
        self.empty.grid(row=0, column=0, sticky="nsew")
        pending = self.rules() != Rules()
        self.status.configure(text="Cleanup preview")
        self.hint.configure(text=hint or ("Preview to see which files match. Nothing moves yet." if pending else
                                         "Choose a time period above to preview older files."))

    def rules(self):
        return Rules(*(DAYS[choice.current()] for choice in self.choices))

    def refresh(self):
        enabled = self.service.policy
        busy = bool(self.task)
        for choice in self.choices:
            choice.configure(state="disabled" if busy else "readonly")
        if self.settings:
            self.settings.configure(state="disabled" if busy else "normal")
        self.reload.configure(state="disabled" if busy else "normal")
        self.scan.configure(state="normal" if not busy and self.rules() != Rules() else "disabled")
        self.select.configure(state="normal" if self.plan and self.plan.items and not busy else "disabled")
        self.move.configure(state="normal" if self.plan and self.tree.selection() and not busy else "disabled")
        if enabled:
            audio, text = (PERIODS[DAYS.index(n)] for n in (enabled.rules.audio, enabled.rules.text))
            self.policy.configure(text="Daily cleanup is on", fg=theme.ACCENT)
            self.schedule.configure(text=f"Recordings · {audio}\nTranscripts · {text}")
            self.automatic.configure(text="Turn off daily cleanup", state="normal")
        else:
            self.policy.configure(text="Daily cleanup is off", fg=theme.MUTED)
            self.schedule.configure(text="Daily cleanup applies to all matches,\nincluding future calls.")
            ready = self.plan and self.plan.rules != Rules() and not busy
            self.automatic.configure(text="Turn on daily cleanup…", state="normal" if ready else "disabled")

    def submit(self, done, operation, *args):
        self.task = self.service.pool.submit(operation, *args)
        self.refresh()

        def poll():
            if not self.task.done():
                self.timer = self.win.after(100, poll)
                return
            task, self.task, self.timer = self.task, None, None
            try:
                done(task.result())
            except Exception as error:
                self.reset("Could not finish. Check the archive and preview again.")
                messagebox.showerror("Storage", str(error), parent=self.win)
            self.refresh()
        self.timer = self.win.after(100, poll)

    def measure(self, values):
        total = sum(values[:3])
        self.total.configure(text=f"Space used  ·  {amount(total)}")
        for label, bar, value in zip(self.values, self.bars, values):
            label.configure(text=amount(value))
            if value:
                bar.place(relwidth=value / total, relheight=1)
            else:
                bar.place_forget()
        self.free.configure(text=amount(values[-1]))
        remaining = hours(values[-1], self.bitrate)
        estimate = f"≈ {remaining:,.1f} hours" if remaining >= 1 else f"{int(remaining * 60)} min"
        self.estimate.configure(text=estimate if remaining > 0 else "Low space",
                                fg=theme.ACCENT if remaining >= 1 else theme.DANGER)

    def reset(self, status=None):
        self.plan = None
        self.tree.delete(*self.tree.get_children())
        self.reset_preview(status)
        self.refresh()

    def scan_now(self):
        if self.task or self.rules() == Rules():
            return
        self.reset("Checking completed calls…")
        self.submit(self.populate, preview, self.archive, self.rules(), lambda: self.service.dashboard is not self)

    def populate(self, plan):
        self.plan = plan
        if not plan.items:
            self.reset_preview("No files match these time periods.")
        else:
            self.empty.grid_remove()
            self.table.grid(row=0, column=0, sticky="nsew")
        for index, item in enumerate(plan.items):
            files = " + ".join("Audio" if kind == "audio" else "Transcript" for kind in item.due)
            call = item.key.replace("/", "  ·  ")
            self.tree.insert("", "end", iid=str(index), values=(call, files, amount(item.size)))
        self.selection()

    def select_all(self):
        self.tree.selection_set(self.tree.get_children())
        return "break"

    def selection(self):
        if self.plan and self.plan.items and not self.task:
            rows = self.tree.selection()
            items = self.plan.items
            total = sum(items[int(row)].size for row in rows) if rows else sum(item.size for item in items)
            label = (f"{len(rows)} of {len(items)} selected" if rows else
                     f"{len(items)} matching {'call' if len(items) == 1 else 'calls'}")
            self.status.configure(text=f"{label}  ·  {amount(total)}")
        self.refresh()

    def ready(self):
        if self.service.ready():
            return True
        messagebox.showinfo("Storage", "Wait for recording, playback and transcription to finish.", parent=self.win)
        return False

    def manual(self):
        rows = tuple(map(int, self.tree.selection()))
        if not self.plan or not rows or self.task or not self.ready():
            return
        plan = self.plan
        count = sum(len(plan.items[i].due) for i in rows)
        total = sum(plan.items[i].size for i in rows)
        if not messagebox.askyesno("Move files to the Recycle Bin?",
                f"Move {count} {'file' if count == 1 else 'files'} ({amount(total)}) from "
                f"{len(rows)} selected {'call' if len(rows) == 1 else 'calls'} to the Windows Recycle Bin?\n\n"
                f"{self.root}\n\nYou can restore these files until Windows empties the bin.",
                default="no", parent=self.win):
            return
        self.reset("Moving selected files to the Recycle Bin…")
        self.submit(self.finished, apply, self.archive, plan, rows,
                    lambda: self.service.dashboard is self and self.service.ready())

    def finished(self, result):
        moved, skipped = result
        self.reset(f"{moved} {'file' if moved == 1 else 'files'} moved to the Recycle Bin · {skipped} skipped.")
        self.submit(self.measure, usage, self.archive)

    def toggle(self):
        try:
            if self.service.policy:
                self.service.disable()
            elif self.plan and not self.task and self.ready():
                plan = self.plan
                counts = sum(len(item.due) for item in plan.items)
                audio, text = (PERIODS[DAYS.index(n)] for n in (plan.rules.audio, plan.rules.text))
                if messagebox.askyesno("Turn on daily cleanup?",
                        f"Recordings · {audio}\nTranscripts · {text}\n\n{self.root}\n\n"
                        f"All eligible files ({counts} now, plus future matches) will move to the Recycle Bin, "
                        "including unselected rows. CallCapture checks while running and idle after you close "
                        "Storage. Windows can empty the Bin later.\n\nEnable this without further prompts?",
                        default="no", parent=self.win):
                    self.service.enable(plan)
        except (OSError, ValueError) as error:
            messagebox.showerror("Could not save storage settings", str(error), parent=self.win)
        self.refresh()

    def close(self):
        self.service.dashboard = None
        if self.timer:
            self.win.after_cancel(self.timer)
        self.win.destroy()
