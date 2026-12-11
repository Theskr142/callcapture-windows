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
MODES = {"app": "Microphone + one app", "system": "Microphone + computer audio",
         "mic": "Microphone only"}
SCOPE = {"app": "Other audible browser tabs may be included. Apps with the same executable name share one choice.",
         "system": "Records computer playback, including notifications and audio from other apps.",
         "mic": "Only sound reaching this microphone will be recorded."}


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


class SourcePicker:
    """Keep a friendly label on screen and dispatch the stable source ID."""

    def __init__(self, parent, row, title, empty, on_select):
        self.title = tk.Label(parent, text=title, bg=PAPER, fg=INK, anchor="w")
        self.title.grid(row=row, column=0, sticky="w", padx=(0, 10), pady=2)
        self.box = ttk.Combobox(parent, state="disabled", width=31, font=("Segoe UI", 10))
        self.box.grid(row=row, column=1, sticky="ew", pady=2)
        self.empty = empty
        self.items = []
        self.box.bind("<<ComboboxSelected>>", lambda event: self.select(on_select))

    def select(self, on_select):
        index = self.box.current()
        if 0 <= index < len(self.items):
            on_select(self.items[index]["id"])

    def render(self, items, selected, enabled, visible=True):
        if visible:
            self.title.grid()
            self.box.grid()
        else:
            self.title.grid_remove()
            self.box.grid_remove()
        self.items = items
        # Windows permits two microphones with the same device name. ttk maps
        # duplicate text to its first index, so disambiguate the display values.
        labels = [item["label"] for item in items]
        seen = set()
        for i, label in enumerate(labels):
            suffix = 1
            while labels[i] in seen:
                suffix += 1
                labels[i] = f"{label} ({suffix})"
            seen.add(labels[i])
        self.box.configure(values=labels, state="readonly" if enabled and items else "disabled")
        for i, item in enumerate(items):
            if item["id"] == selected:
                self.box.current(i)
                break
        else:
            self.box.set(f"{self.title['text']} unavailable" if selected else self.empty)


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

        header = tk.Frame(root, bg=INK, padx=18, pady=9)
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

        body = tk.Frame(root, bg=PAPER, padx=18, pady=9)
        body.pack(fill="both", expand=True)
        selector = tk.Frame(body, bg=PAPER)
        selector.pack(fill="x")
        selector.columnconfigure(1, weight=1)
        tk.Label(selector, text="Record", bg=PAPER, fg=INK, anchor="w",
                 font=("Segoe UI", 10, "bold")).grid(row=0, column=0, sticky="w", padx=(0, 10), pady=2)
        self.mode = ttk.Combobox(selector, state="disabled", width=31, font=("Segoe UI", 10))
        self.mode.grid(row=0, column=1, sticky="ew", pady=2)
        self.mode.set(MODES.get(mode, MODES["app"]))
        self.available_modes = []
        self.mode.bind("<<ComboboxSelected>>",
                       lambda event: command("mode-" + self.available_modes[self.mode.current()]))
        self.microphone = SourcePicker(selector, 1, "Microphone", "Choose a microphone",
                                       lambda source: command("select-mic:" + source))
        self.app = SourcePicker(selector, 2, "Call app", "Choose a running app",
                                lambda source: command("select-app:" + source))

        self.scope = tk.Label(body, bg=PAPER, fg=MUTED, wraplength="3.8i", justify="left",
                              anchor="w", font=("Segoe UI", 9))
        self.scope.pack(fill="x", pady=(4, 5))
        check_row = tk.Frame(body, bg=PAPER)
        check_row.pack(fill="x")
        self.check = ttk.Button(check_row, text="Sound check (10 s)", state="disabled",
                                command=lambda: command("save" if self.checking else "sound-check"))
        self.check.pack(side="left")
        self.play = ttk.Button(check_row, text="Play check", state="disabled",
                               command=lambda: command("play-check"))
        self.play.pack(side="left", padx=(5, 0))
        self.refresh = ttk.Button(check_row, text="Refresh sources", state="disabled",
                                  command=lambda: command("refresh-sources"))
        self.refresh.pack(side="right", padx=(5, 0))

        meters = tk.Frame(body, bg=WHITE, padx=9, pady=6, highlightthickness=1,
                          highlightbackground="#dae1de")
        meters.pack(fill="x", pady=(10, 6))
        self.meters = []
        self.activity = []
        for title, color in (("Microphone", "#248774"), ("App audio", "#527bab")):
            row = tk.Frame(meters, bg=WHITE)
            row.pack(fill="x", pady=2)
            label = tk.Label(row, text=title, bg=WHITE, fg=INK, width=13,
                             anchor="w", font=("Segoe UI", 9))
            label.pack(side="left")
            graph = tk.Canvas(row, bg="#dce5e1", width=90, height=7, highlightthickness=0)
            graph.pack(side="left", expand=True, fill="x")
            fill = graph.create_rectangle(0, 0, 0, 7, fill=color, outline="")
            self.meters.append((label, graph, fill))
            activity = tk.Label(row, bg=WHITE, fg=MUTED, width=13, anchor="e", font=("Segoe UI", 9))
            activity.pack(side="right")
            self.activity.append(activity)
        self.detail = tk.Label(body, text="", bg=PAPER, fg=MUTED, wraplength="3.8i",
                               justify="left", anchor="w", font=("Segoe UI", 9))
        self.detail.pack(fill="x", pady=(0, 8))

        buttons = tk.Frame(body, bg=PAPER)
        buttons.pack(fill="x")
        self.primary = ttk.Button(buttons, text="Start recording", style="Start.TButton",
                                  command=lambda: command("toggle"))
        self.primary.pack(side="left")
        self.discard_check = False
        self.discard = ttk.Button(buttons, text="Discard",
                                  command=lambda: command("discard-check" if self.discard_check else "discard"))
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
                               wraplength="3.8i", font=("Segoe UI", 9))
        self.notice.pack(fill="x")
        self.render_key = None
        self.checking = False
        self.pinned = False

    def show(self):
        self.root.deiconify()

    def update(self, state):
        phase = state["phase"]
        titles = {"idle": "Ready to record", "recording": "●  Recording", "booting": "Connecting to OBS",
                  "starting": "Checking sources", "stopping": "Saving recording",
                  "discarding": "Discarding recording", "offline": "Recorder offline",
                  "connection lost": "Recorder connection lost", "closing": "Closing recorder",
                  "stop unconfirmed": "Save unconfirmed", "save delayed": "Save delayed",
                  "discard delayed": "Discard delayed"}
        ready = phase == "idle" or phase.startswith("error:")
        live = phase in ("recording", "starting", "stopping", "discarding", "connection lost",
                         "save delayed", "discard delayed", "stop unconfirmed")
        mode = "app" if state["mode"] == "browser" else state["mode"]
        self.checking = state["sound_check"]
        can_start = state["can_start"]
        title = titles.get(phase, "Recorder needs attention")
        if self.checking:
            title = {"starting": "Preparing sound check", "recording": "●  Recording sound check",
                     "stopping": "Saving sound check", "discarding": "Discarding sound check"}.get(phase, title)
        if phase == "idle" and not can_start:
            title = "Choose available sources"
        if phase == "recording" and state["warning"]:
            title += " · Check sources"
        color = RED if phase == "recording" else TEAL if phase == "idle" and can_start else AMBER
        if state["warning"]:
            detail = state["warning"]
        elif phase.startswith("error:"):
            detail = phase.partition(":")[2].strip()
        elif self.checking and phase == "recording":
            detail = ("Speak into the mic." if mode == "mic" else
                      "Speak into the mic and play sound through the selected source.")
            detail += " The check stops after 10 seconds."
        elif phase == "starting":
            detail = "Wait for Recording before speaking."
        elif phase in ("offline", "connection lost", "stop unconfirmed"):
            detail = "Check the dedicated OBS recorder. Use More → Reconnect recorder after it closes."
        elif ready and not can_start:
            detail = {"app": "Open your calling app, connect your microphone, then refresh the sources.",
                      "system": "Connect your microphone and playback device, then refresh the sources.",
                      "mic": "Connect your microphone, then refresh the sources."}.get(mode, "")
        elif ready:
            detail = "Record with everyone’s permission."
        else:
            detail = ""
        notice = state["last_notice"]
        if state["worker_pid"] and not notice:
            notice = "Transcribing the saved recording locally…"
        elif not notice and state["failed_count"]:
            notice = f"{state['failed_count']} failed transcript(s). Use More → Retry transcripts."
        key = (phase, title, mode, detail, notice, tuple(state["hotkeys"]), color, state["modes"],
               state["apps"], state["app_id"], state["microphones"], state["microphone_id"], self.checking,
               can_start, state["can_replay_check"], state.get("output_label"))
        if self.render_key != key:
            self.status.configure(text=title, fg=color)
            self.detail.configure(text=detail, fg="#965022" if state["warning"] else MUTED)
            saving = phase in ("recording", "save delayed")
            can_record = ready and can_start
            self.primary.configure(text="Save recording" if saving and not self.checking else "Start recording",
                                   state="normal" if not self.checking and (can_record or saving) else "disabled")
            self.discard_check = self.checking or ready and state["can_replay_check"]
            can_discard = (phase in ("recording", "starting", "discard delayed", "save delayed")
                           or self.discard_check and (ready or phase == "stopping"))
            self.discard.configure(text="Discard check" if self.discard_check else "Discard",
                                   state="normal" if can_discard else "disabled")
            self.available_modes = [m for m in state["modes"] if m in MODES]
            self.mode.configure(state="readonly" if ready and self.available_modes else "disabled",
                                values=[MODES[m] for m in self.available_modes])
            self.mode.set(MODES.get(mode, "Choose a recording mode"))
            self.app.render(state["apps"], state["app_id"], ready, mode == "app")
            self.microphone.render(state["microphones"], state["microphone_id"], ready)
            scope = SCOPE.get(mode, "")
            if mode == "system" and state.get("output_label") and ready:
                scope = f"Playback device: {state['output_label']}. Notifications and other apps on this device may be recorded."
            self.scope.configure(text=scope)
            check_enabled = saving if self.checking else can_record
            self.check.configure(text="Finish check" if self.checking else "Sound check (10 s)",
                                 state="normal" if check_enabled else "disabled")
            self.play.configure(state="normal" if ready and state["can_replay_check"] else "disabled")
            self.refresh.configure(state="normal" if ready else "disabled")
            self.keys.set(bool(state["hotkeys"]))
            self.notice.configure(text=notice)
            self.meters[1][0].configure(text="Computer audio" if mode == "system" else
                                        "App audio" if mode == "app" else "Call audio")
            self.render_key = key
        if self.pinned != live:
            self.root.attributes("-topmost", live)
            if live:
                self.show()
            self.pinned = live
        minutes, seconds = divmod(state["elapsed"], 60)
        self.clock.configure(text=f"{minutes:02d}:{seconds:02d}")
        for index, ((_, graph, fill), db, heard) in enumerate(zip(self.meters, state["levels"], state["last_heard"])):
            fraction = 0 if db is None else min(1, max(0, (db + 60) / 60))
            graph.coords(fill, 0, 0, round(graph.winfo_width() * fraction), 7)
            if index == 1 and mode == "mic":
                activity = "Off"
            elif phase != "recording":
                activity = "—"
            elif heard is None:
                activity = "Not heard yet"
            elif heard < 1:
                activity = "Heard now"
            else:
                elapsed = int(heard)
                activity = f"Heard {elapsed}s ago" if elapsed < 60 else f"Heard {elapsed // 60}m ago"
            self.activity[index].configure(text=activity)
        return title, color
