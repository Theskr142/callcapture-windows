"""Recording panel and notification-area controls."""

import tkinter as tk
from tkinter import ttk

from PIL import Image, ImageDraw, ImageTk
import pystray


INK = "#192a33"
MUTED = "#53646b"
PAPER = "#f5f7f6"
WHITE = "#ffffff"
ACCENT = "#12645a"
TEAL = "#75ddbd"
RED = "#ff9993"
AMBER = "#ffd18d"


def badge(color):
    img = Image.new("RGBA", (64, 64))
    pen = ImageDraw.Draw(img)
    pen.rounded_rectangle((1, 1, 63, 63), 15, fill=INK)
    pen.rounded_rectangle((23, 10, 37, 35), 7, fill=WHITE)
    pen.arc((16, 19, 44, 44), 0, 180, fill=WHITE, width=4)
    pen.line((30, 43, 30, 51), fill=WHITE, width=4)
    pen.line((22, 51, 38, 51), fill=WHITE, width=4)
    pen.ellipse((43, 8, 57, 22), fill=color)
    return img


class Tray:
    def __init__(self, events):
        def item(label, action, default=False):
            def select(icon, menu_item):
                events.put(action)
            return pystray.MenuItem(label, select, default=default)
        self.icons = {color: badge(color) for color in (TEAL, RED, AMBER)}
        menu = pystray.Menu(
            item("Open recording panel", "show", True), item("Start / save recording", "toggle"),
            item("Discard recording", "discard"), pystray.Menu.SEPARATOR,
            item("Open recordings", "recordings"), item("Open transcripts", "transcripts"),
            item("Retry failed transcripts", "retry"), item("Reconnect recorder", "reconnect"),
            pystray.Menu.SEPARATOR, item("Quit CallCapture", "quit"))
        self.icon = pystray.Icon("CallCapture.Windows", self.icons[AMBER], "CallCapture", menu)
        self.status = None
        self.icon.run_detached()

    def update(self, title, color):
        if self.status != (title, color):
            self.icon.icon = self.icons[color]
            self.icon.title = f"CallCapture · {title}"
            self.status = title, color

    def close(self):
        self.icon.stop()


class Panel:
    def __init__(self, root, command, mode, keynames):
        self.root = root
        root.title("CallCapture for Windows")
        root.resizable(False, False)
        root.configure(background=PAPER)
        self.logo = ImageTk.PhotoImage(badge(TEAL))
        root.iconphoto(True, self.logo)
        root.option_add("*Font", ("Segoe UI", 10))
        style = ttk.Style(root)
        style.theme_use("clam")
        style.configure("TButton", font=("Segoe UI", 10), padding=(10, 5), foreground=INK)
        style.configure("Start.TButton", background=ACCENT, foreground=WHITE,
                        bordercolor=ACCENT, lightcolor=ACCENT, darkcolor=ACCENT,
                        font=("Segoe UI", 10, "bold"), padding=(13, 7))
        style.map("Start.TButton", background=[("disabled", "#d5dedd"), ("active", "#15574f")],
                  foreground=[("disabled", "#526563")])
        style.configure("TCheckbutton", background=PAPER, foreground=INK, font=("Segoe UI", 9))
        style.map("TCheckbutton", background=[("active", PAPER)])

        header = tk.Frame(root, bg=INK, padx=20, pady=14)
        header.pack(fill="x")
        line = tk.Frame(header, bg=INK)
        line.pack(fill="x")
        tk.Label(line, text="CallCapture", bg=INK, fg=WHITE, anchor="w",
                 font=("Segoe UI", 15, "bold")).pack(side="left")
        self.clock = tk.Label(line, text="00:00", bg=INK, fg="#c8d7d9",
                              font=("Consolas", 13))
        self.clock.pack(side="right")
        self.status = tk.Label(header, text="Connecting to recorder", bg=INK, fg=AMBER,
                               anchor="w", font=("Segoe UI", 12, "bold"))
        self.status.pack(fill="x", pady=(2, 0))

        body = tk.Frame(root, bg=PAPER, padx=20, pady=13)
        body.pack(fill="both", expand=True)
        selector = tk.Frame(body, bg=PAPER)
        selector.pack(fill="x")
        tk.Label(selector, text="Audio source", bg=PAPER, fg=INK,
                 font=("Segoe UI", 10, "bold")).pack(side="left", padx=(0, 12))
        self.choices = {"Microphone + Firefox": "browser", "Microphone only": "mic"}
        self.mode = ttk.Combobox(selector, state="readonly", values=list(self.choices),
                                 width=21, font=("Segoe UI", 10))
        self.mode.pack(side="right")
        self.mode.set(next(key for key, value in self.choices.items() if value == mode))
        self.mode.bind("<<ComboboxSelected>>",
                       lambda event: command("mode-" + self.choices[self.mode.get()]))

        meters = tk.Frame(body, bg=WHITE, padx=9, pady=6, highlightthickness=1,
                          highlightbackground="#dae1de")
        meters.pack(fill="x", pady=(10, 6))
        self.meters = []
        for title, color in (("Microphone", "#248774"), ("Firefox", "#527bab")):
            row = tk.Frame(meters, bg=WHITE)
            row.pack(fill="x", pady=2)
            label = tk.Label(row, text=title, bg=WHITE, fg=INK, width=13,
                             anchor="w", font=("Segoe UI", 9))
            label.pack(side="left")
            graph = tk.Canvas(row, bg="#dce5e1", width=208, height=7, highlightthickness=0)
            graph.pack(side="left", expand=True, fill="x")
            fill = graph.create_rectangle(0, 0, 0, 7, fill=color, outline="")
            self.meters.append((label, graph, fill))
        self.detail = tk.Label(body, text="", bg=PAPER, fg=MUTED, wraplength=350,
                               justify="left", anchor="w", font=("Segoe UI", 9))
        self.detail.pack(fill="x", pady=(0, 8))

        buttons = tk.Frame(body, bg=PAPER)
        buttons.pack(fill="x")
        self.primary = ttk.Button(buttons, text="Start recording", style="Start.TButton",
                                  command=lambda: command("toggle"))
        self.primary.pack(side="left")
        self.discard = ttk.Button(buttons, text="Discard", command=lambda: command("discard"))
        self.discard.pack(side="left", padx=(8, 0))
        self.more = ttk.Menubutton(buttons, text="More")
        menu = tk.Menu(self.more, tearoff=False)
        for title, action in (("Open recordings", "recordings"), ("Open transcripts", "transcripts"),
                              ("Retry transcripts", "retry"), ("Reconnect recorder", "reconnect"),
                              ("Quit CallCapture", "quit")):
            menu.add_command(label=title, command=lambda a=action: command(a))
        self.more.configure(menu=menu)
        self.more.pack(side="right")

        self.keys = tk.BooleanVar(value=False)
        self.toggle_keys = ttk.Checkbutton(body, text=f"Global shortcuts: {keynames[0]} start/save, {keynames[1]} discard",
                                         variable=self.keys, command=lambda: command("shortcuts"))
        self.toggle_keys.pack(anchor="w", pady=(10, 1))
        self.notice = tk.Label(body, text="", bg=PAPER, fg=ACCENT, anchor="w", justify="left",
                               wraplength=350, font=("Segoe UI", 9))
        self.notice.pack(fill="x")
        self.render_key = None
        self.pinned = False

    def show(self):
        self.root.deiconify()

    def update(self, state):
        phase = state["phase"]
        titles = {"idle": "Ready to record", "recording": "●  Recording", "booting": "Connecting to OBS",
                  "starting": "Checking microphone", "stopping": "Saving recording",
                  "discarding": "Discarding recording", "offline": "Recorder offline",
                  "connection lost": "Recorder connection lost", "closing": "Closing recorder",
                  "stop unconfirmed": "Save unconfirmed", "save delayed": "Save delayed",
                  "discard delayed": "Discard delayed"}
        title = titles.get(phase, "Recorder needs attention")
        ready = phase == "idle" or phase.startswith("error:")
        live = phase in ("recording", "starting", "stopping", "discarding", "connection lost",
                         "save delayed", "discard delayed", "stop unconfirmed")
        color = RED if phase == "recording" else TEAL if phase == "idle" and not state["worker_pid"] else AMBER
        mode = state["mode"]
        if state["warning"]:
            detail = state["warning"]
        elif phase.startswith("error:"):
            detail = phase.partition(":")[2].strip()
        elif phase == "starting":
            detail = "Wait for Recording before speaking."
        elif phase in ("offline", "connection lost", "stop unconfirmed"):
            detail = "Check the dedicated OBS recorder. Use More → Reconnect recorder after it closes."
        elif mode == "mic":
            detail = "Both voices must reach your microphone. Firefox audio is off."
        else:
            detail = "Firefox includes all audible tabs. Mute other tabs before recording."
        if ready and not phase.startswith("error:"):
            detail = "Record with everyone’s permission. " + detail
        notice = state["last_notice"]
        if state["worker_pid"]:
            notice = "Transcribing the saved recording locally…"
        elif not notice and state["failed_count"]:
            notice = f"{state['failed_count']} failed transcript(s). Use More → Retry transcripts."
        key = (phase, title, mode, detail, notice, tuple(state["hotkeys"]), color)
        if self.render_key != key:
            self.status.configure(text=title, fg=color)
            self.detail.configure(text=detail, fg="#965022" if state["warning"] else MUTED)
            self.primary.configure(text="Save recording" if phase in ("recording", "save delayed") else "Start recording",
                                   state="normal" if ready or phase in ("recording", "save delayed") else "disabled")
            self.discard.configure(state="normal" if phase in ("recording", "starting", "discard delayed", "save delayed") else "disabled")
            self.mode.configure(state="readonly" if ready else "disabled")
            self.mode.set(next(k for k, v in self.choices.items() if v == mode))
            self.keys.set(bool(state["hotkeys"]))
            self.notice.configure(text=notice)
            self.meters[1][0].configure(text="Firefox off" if mode == "mic" else "Firefox")
            self.render_key = key
        if self.pinned != live:
            self.root.attributes("-topmost", live)
            if live:
                self.show()
            self.pinned = live
        minutes, seconds = divmod(state["elapsed"], 60)
        self.clock.configure(text=f"{minutes:02d}:{seconds:02d}")
        for (_, graph, fill), db in zip(self.meters, state["levels"]):
            fraction = 0 if db is None else min(1, max(0, (db + 60) / 60))
            graph.coords(fill, 0, 0, round(graph.winfo_width() * fraction), 7)
        return title, color
