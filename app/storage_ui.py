"""Modeless storage dashboard. All file enumeration runs outside Tk."""

import tkinter as tk
from tkinter import messagebox, ttk

from storage import DAYS, Rules, apply, hours, preview, usage


PERIODS = ("Keep forever",) + tuple(f"{days} days" for days in DAYS[1:])


def amount(value):
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if value < 1024 or unit == "TiB":
            return f"{value:,.1f} {unit}" if unit != "B" else f"{value} B"
        value /= 1024


def show_storage(window, retention, bitrate=128, settings=None):
    if not retention.dashboard:
        retention.dashboard = Dashboard(window, retention, bitrate, settings)
    retention.dashboard.win.deiconify()
    retention.dashboard.win.lift()
    return retention.dashboard


class Dashboard:
    def __init__(self, parent, retention, bitrate, settings):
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
        page = ttk.Frame(win, padding=(18, 12))
        page.pack(fill="both", expand=True)
        page.columnconfigure(0, weight=1)
        page.rowconfigure(7, weight=1)

        def row(number, **options):
            frame = ttk.Frame(page)
            frame.grid(row=number, column=0, sticky="ew", **options)
            return frame

        heading = row(0)
        ttk.Label(heading, text="Storage", font=("Segoe UI", 15, "bold")).pack(side="left")
        if settings:
            ttk.Button(heading, text="Quality and location…",
                       command=lambda: (self.close(), settings())).pack(side="right")
        path = ttk.Entry(page)
        path.insert(0, str(self.root))
        path.configure(state="readonly")
        path.grid(row=1, column=0, sticky="ew", pady=(4, 8))
        totals = row(2)
        self.values = []
        for i, label in enumerate(("App files", "Recordings", "Transcripts", "Free on drive")):
            totals.columnconfigure(i, weight=1, uniform="measure")
            ttk.Label(totals, text=label).grid(row=0, column=i, sticky="w")
            value = ttk.Label(totals, text="…", font=("Segoe UI", 12, "bold"), foreground="#12645a")
            value.grid(row=1, column=i, sticky="w")
            self.values.append(value)
        self.estimate = ttk.Label(page, text="Measuring file sizes…")
        self.estimate.grid(row=3, column=0, sticky="w", pady=(2, 12))
        controls = row(4)
        self.choices = []
        active = retention.policy.rules if retention.policy else Rules()
        for label, days in (("Audio", active.audio), ("Text", active.text)):
            ttk.Label(controls, text=label).pack(side="left", padx=(0, 6))
            field = ttk.Combobox(controls, values=PERIODS, state="readonly", width=14)
            field.current(DAYS.index(days))
            field.pack(side="left", padx=(0, 16))
            field.bind("<<ComboboxSelected>>", lambda event: self.reset())
            self.choices.append(field)
        self.scan = ttk.Button(controls, text="Preview cleanup", command=self.scan_now)
        self.scan.pack(side="right")
        ttk.Label(page, text="Only completed calls qualify. Favorites, active jobs and calls needing review stay in place."
                  ).grid(row=5, column=0, sticky="w", pady=(8, 0))
        ttk.Label(page, text="Recycle Bin items still use disk space. Restore them there before Windows empties it."
                  ).grid(row=6, column=0, sticky="w", pady=(0, 8))
        table = ttk.Frame(page)
        table.grid(row=7, column=0, sticky="nsew")
        self.tree = tree = ttk.Treeview(table, show="headings", columns=("call", "files", "size"),
                                         selectmode="extended", height=7)
        for key, label, width in (("call", "Date and recording", 245), ("files", "Move to Recycle Bin", 185),
                                  ("size", "File size", 110)):
            tree.heading(key, text=label, anchor="w")
            tree.column(key, width=width)
        bar = ttk.Scrollbar(table, orient="vertical", command=tree.yview)
        tree.configure(yscrollcommand=bar.set)
        bar.pack(side="right", fill="y")
        tree.pack(fill="both", expand=True)
        tree.bind("<<TreeviewSelect>>", lambda event: self.selection())
        tree.bind("<Control-a>", lambda event: self.select_all())
        self.status = ttk.Label(page, text="Choose how long to keep each file type, then preview.")
        self.status.grid(row=8, column=0, sticky="w", pady=(7, 5))
        actions = row(9)
        self.select = ttk.Button(actions, text="Select all", command=self.select_all)
        self.select.pack(side="left")
        self.move = ttk.Button(actions, text="Recycle selected…", command=self.manual)
        self.move.pack(side="left", padx=6)
        ttk.Button(actions, text="Close", command=self.close).pack(side="right")
        ttk.Separator(page).grid(row=10, column=0, sticky="ew", pady=10)
        auto = row(11)
        self.policy = ttk.Label(auto)
        self.policy.pack(side="left")
        self.automatic = ttk.Button(auto, command=self.toggle)
        self.automatic.pack(side="right")
        self.submit(self.measure, usage, self.archive)
        win.update_idletasks()
        win.minsize(min(win.winfo_screenwidth() - 50, max(675, win.winfo_reqwidth() + 50)),
                    min(win.winfo_screenheight() - 90, win.winfo_reqheight()))

    def refresh(self):
        enabled = self.service.policy
        busy = bool(self.task)
        for choice in self.choices:
            choice.configure(state="disabled" if busy else "readonly")
        self.scan.configure(state="disabled" if busy else "normal")
        self.select.configure(state="normal" if self.plan and self.plan.items and not busy else "disabled")
        self.move.configure(state="normal" if self.plan and self.tree.selection() and not busy else "disabled")
        if enabled:
            audio, text = (PERIODS[DAYS.index(n)] for n in (enabled.rules.audio, enabled.rules.text))
            self.policy.configure(text=f"Daily cleanup on · Audio {audio} · Text {text}")
            self.automatic.configure(text="Turn off daily cleanup", state="normal")
        else:
            self.policy.configure(text="Daily cleanup off")
            ready = self.plan and self.plan.rules != Rules() and not busy
            self.automatic.configure(text="Enable daily cleanup…", state="normal" if ready else "disabled")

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
        for label, value in zip(self.values, values):
            label.configure(text=amount(value))
        remaining = hours(values[-1], self.bitrate)
        self.estimate.configure(text=f"About {remaining:,.1f} hours left at {self.bitrate} kbps per track. "
                                "File sizes shown before disk compression.")

    def reset(self, status="Preview again to see which files qualify."):
        self.plan = None
        self.tree.delete(*self.tree.get_children())
        self.status.configure(text=status)
        self.refresh()

    def scan_now(self):
        self.reset("Checking completed calls…")
        rules = Rules(*(DAYS[choice.current()] for choice in self.choices))
        self.submit(self.populate, preview, self.archive, rules, lambda: self.service.dashboard is not self)

    def populate(self, plan):
        self.plan = plan
        for index, item in enumerate(plan.items):
            files = " + ".join("Audio" if kind == "audio" else "Transcript" for kind in item.due)
            self.tree.insert("", "end", iid=str(index), values=(item.key, files, amount(item.size)))
        self.selection()

    def select_all(self):
        self.tree.selection_set(self.tree.get_children())
        return "break"

    def selection(self):
        if self.plan and not self.task:
            rows = self.tree.selection()
            total = sum(self.plan.items[int(row)].size for row in rows)
            label = (f"{len(rows)} of {len(self.plan.items)} calls selected · {amount(total)}"
                     if self.plan.items else "No files qualify under these rules.")
            self.status.configure(text=label)
        self.refresh()

    def ready(self):
        if self.service.ready():
            return True
        messagebox.showinfo("Storage", "Wait for recording, playback and transcription to finish.", parent=self.win)
        return False

    def manual(self):
        rows = tuple(map(int, self.tree.selection()))
        if not self.plan or not rows or not self.ready():
            return
        count = sum(len(self.plan.items[i].due) for i in rows)
        if not messagebox.askyesno("Recycle selected files?",
                f"Move the {count} listed files for {len(rows)} selected calls to the Windows Recycle Bin?\n\n"
                f"{self.root}\n\nWindows may empty the Bin later.", default="no", parent=self.win):
            return
        plan = self.plan
        self.reset("Moving selected files to the Recycle Bin…")
        self.submit(self.finished, apply, self.archive, plan, rows,
                    lambda: self.service.dashboard is self and self.service.ready())

    def finished(self, result):
        moved, skipped = result
        self.reset(f"{moved} files moved to the Recycle Bin · {skipped} skipped. Preview again to refresh.")
        self.submit(self.measure, usage, self.archive)

    def toggle(self):
        try:
            if self.service.policy:
                self.service.disable()
            elif self.plan and self.ready():
                counts = sum(len(item.due) for item in self.plan.items)
                audio, text = (choice.get() for choice in self.choices)
                if messagebox.askyesno("Enable daily cleanup?",
                        f"Audio · {audio}\nText · {text}\n\n{self.root}\n\n"
                        f"All eligible files ({counts} now, plus future matches) will move to the Recycle Bin, "
                        "including unselected rows. CallCapture checks while running and idle after you close "
                        "Storage. Windows can empty the Bin later.\n\nEnable this without further prompts?",
                        default="no", parent=self.win):
                    self.service.enable(self.plan)
        except (OSError, ValueError) as error:
            messagebox.showerror("Could not save storage settings", str(error), parent=self.win)
        self.refresh()

    def close(self):
        self.service.dashboard = None
        if self.timer:
            self.win.after_cancel(self.timer)
        self.win.destroy()
