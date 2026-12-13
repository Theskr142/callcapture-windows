"""Recording panel and notification-area controls."""

import logging
import tkinter as tk
from tkinter import ttk

from PIL import Image, ImageDraw
import pystray

from windows import APP_ICON, dock_panel, user32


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


ICON_COLORS = {"ready": "#66e6c1", "recording": "#ff756f", "busy": "#ffcd76", "attention": "#ffcd76"}


def badge(status):
    # One outlined speech bubble stays recognizable on light and dark taskbars.
    # Oversized, distinct glyphs survive the shell's 16-pixel rendering.
    image = Image.new("RGBA", (128, 128))
    pen = ImageDraw.Draw(image)
    color = ICON_COLORS[status]
    pen.polygon([(23, 86), (23, 124), (67, 96)], fill=INK)
    pen.rounded_rectangle((2, 5, 125, 104), radius=27, fill=INK)
    pen.polygon([(30, 83), (30, 112), (66, 89)], fill=color)
    pen.rounded_rectangle((8, 11, 119, 98), radius=21, fill=color)
    if status == "ready":
        for left, top, bottom in ((32, 41, 67), (57, 25, 83), (82, 34, 74)):
            pen.rounded_rectangle((left, top, left + 13, bottom), radius=6, fill=INK)
    elif status == "recording":
        pen.ellipse((40, 31, 87, 78), fill=INK)
    elif status == "busy":
        pen.polygon([(39, 28), (88, 28), (88, 36), (70, 54), (88, 72),
                     (88, 80), (39, 80), (39, 72), (57, 54), (39, 36)], fill=INK)
        pen.polygon([(52, 36), (75, 36), (64, 47)], fill=color)
    else:
        pen.rounded_rectangle((56, 25, 71, 61), radius=6, fill=INK)
        pen.ellipse((56, 69, 71, 84), fill=INK)
    return image.resize((64, 64), Image.Resampling.LANCZOS)


class Tray:
    def __init__(self, events):
        def item(label, action, default=False):
            def select(icon, menu_item):
                events.put(action)
            return pystray.MenuItem(label, select, default=default)
        self.icons = {status: badge(status) for status in ICON_COLORS}
        menu = pystray.Menu(
            item("Open recording panel", "show", True), item("Start / save recording", "toggle"),
            item("Discard recording", "discard"), pystray.Menu.SEPARATOR,
            item("Recent calls", "history"), item("Open recordings", "recordings"), item("Open transcripts", "transcripts"),
            item("Storage", "storage"), item("Retry failed transcripts", "retry"), item("Reconnect recorder", "reconnect"),
            pystray.Menu.SEPARATOR, item("Quit CallCapture", "quit"))
        self.icon = pystray.Icon("CallCapture.Windows", self.icons["busy"], "CallCapture", menu)
        self.status = "busy"
        self.icon.run_detached()

    def update(self, title, state):
        phase = state["phase"]
        if phase == "recording":
            status = "recording"
        elif phase in ("booting", "starting", "stopping", "discarding", "closing"):
            status = "busy"
        elif phase != "idle" or not state["can_start"]:
            status = "attention"
        elif state["worker_pid"]:
            status = "busy"
            title += " · Transcribing"
        elif state["failed_count"]:
            status = "attention"
            title += " · Check transcripts"
        else:
            status = "ready"
        if status != self.status:
            self.icon.icon = self.icons[status]
            self.status = status
        tooltip = f"CallCapture · {title}"
        if self.icon.title != tooltip:
            self.icon.title = tooltip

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
        root.iconbitmap(default=str(APP_ICON))
        root.iconbitmap(str(APP_ICON))
        root.option_add("*Font", ("Segoe UI", 10))
        style = ttk.Style(root)
        style.theme_use("clam")
        style.configure("TButton", font=("Segoe UI", 10), padding=(10, 5), foreground=INK)
        style.configure("Start.TButton", background=ACCENT, foreground=WHITE,
                        bordercolor=ACCENT, lightcolor=ACCENT, darkcolor=ACCENT,
                        font=("Segoe UI", 10, "bold"), padding=(13, 7))
        style.map("Start.TButton", background=[("disabled", "#d5dedd"), ("active", "#15574f")],
                  foreground=[("disabled", "#526563")])
        style.configure("DiscardCheck.TButton", background="#f7d5d0", foreground="#682d27",
                        font=("Segoe UI", 10, "bold"), padding=(10, 5))
        style.map("DiscardCheck.TButton", background=[("disabled", "#d5dedd"), ("active", "#f6beb6")],
                  foreground=[("disabled", "#526563")])
        style.configure("TCheckbutton", background=PAPER, foreground=INK, font=("Segoe UI", 9))
        style.map("TCheckbutton", background=[("active", PAPER)])

        header = tk.Frame(root, bg=INK, padx=11, pady=5)
        header.pack(fill="x")
        line = tk.Frame(header, bg=INK)
        line.pack(fill="x")
        self.clock = tk.Label(line, text="00:00", bg=INK, fg="#c8d7d9",
                              font=("Consolas", 12))
        self.clock.pack(side="right")
        self.status = tk.Label(line, text="Connecting to OBS", bg=INK, fg=AMBER,
                               anchor="w", width=1, font=("Segoe UI", 11, "bold"))
        self.status.pack(side="left", fill="x", expand=True)
        self.source_summary = tk.Label(header, text=MODES.get(mode, ""), width=1, bg=INK,
                                       fg="#c8d7d9", anchor="w", font=("Segoe UI", 9))
        self.source_summary.pack(fill="x")

        meters = tk.Frame(root, bg="#223641", padx=10, pady=5)
        meters.pack(fill="x")
        self.meters = []
        self.activity = []
        for title, color in (("Microphone", TEAL), ("App audio", "#89baff")):
            row = tk.Frame(meters, bg=meters["bg"])
            row.pack(fill="x", pady=1)
            label = tk.Label(row, text=title, bg=row["bg"], fg=WHITE, width=13,
                             anchor="w", font=("Segoe UI", 9))
            label.pack(side="left")
            graph = tk.Canvas(row, bg="#415866", width="1.60i", height=7, highlightthickness=0)
            graph.pack(side="left", expand=True, fill="x")
            fill = graph.create_rectangle(0, 0, 0, 7, fill=color, outline="")
            self.meters.append((label, graph, fill))
            activity = tk.Label(row, bg=row["bg"], fg="#c8d7d9", width=12, anchor="e", font=("Segoe UI", 8))
            activity.pack(side="right")
            self.activity.append(activity)

        buttons = tk.Frame(root, bg=INK, padx=9, pady=6)
        buttons.pack(fill="x")
        # Honor the action the user actually saw, even if OBS stopped just
        # before the click. A stale Save button must never start a new call.
        self.primary = ttk.Button(buttons, text="Start", width=6, style="Start.TButton",
                                  state="disabled", command=lambda: command("save" if self.primary["text"] == "Save" else "start"))
        self.primary.pack(side="left")
        self.discard = ttk.Button(buttons, text="Discard", width=9, state="disabled",
                                  command=lambda: command("discard"))
        self.discard.pack(side="left", padx=(5, 0))
        self.has_check = False
        def discard_check_button(parent):
            return ttk.Button(parent, text="Discard sound check", style="DiscardCheck.TButton",
                              command=lambda: command("discard-check"))
        self.compact_discard_check = discard_check_button(buttons)
        self.settings_button = ttk.Button(buttons, text="Settings", width=8,
                                          command=lambda: self.set_expanded(not self.expanded))
        self.settings_button.pack(side="right", padx=(8, 0))

        self.expanded = False
        self.settings_frame = body = tk.Frame(root, bg=PAPER, padx=12, pady=7)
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

        scope_row = tk.Frame(body, bg=PAPER)
        scope_row.pack(fill="x", pady=(4, 6))
        self.refresh = ttk.Button(scope_row, text="Refresh sources", state="disabled",
                                  command=lambda: command("refresh-sources"))
        self.refresh.pack(side="right", padx=(8, 0))
        self.scope = tk.Label(scope_row, bg=PAPER, fg=MUTED, wraplength="2.7i", justify="left",
                              anchor="w", font=("Segoe UI", 9))
        self.scope.pack(side="left", fill="x", expand=True)
        check_row = tk.Frame(body, bg=PAPER)
        check_row.pack(fill="x")
        self.check = ttk.Button(check_row, text="Sound check (10 s)", state="disabled",
                                command=lambda: command("save" if self.checking else "sound-check"))
        self.check.pack(side="left")
        self.play = ttk.Button(check_row, text="Play check", state="disabled",
                               command=lambda: command("play-check"))
        self.play.pack(side="left", padx=(5, 0))
        self.settings_discard_check = discard_check_button(check_row)

        self.detail = tk.Label(body, text="", bg=PAPER, fg=MUTED, wraplength="3.8i",
                               justify="left", anchor="w", font=("Segoe UI", 9))
        self.detail.pack(fill="x", pady=(0, 8))

        footer = tk.Frame(body, bg=PAPER)
        footer.pack(fill="x")
        self.more = ttk.Menubutton(footer, text="More")
        menu = tk.Menu(self.more, tearoff=False)
        for title, action in (("Preferences and updates…", "options"), ("Storage…", "storage"),
                              ("Setup guide…", "guide"),
                              ("Open recordings", "recordings"), ("Open transcripts", "transcripts"),
                              ("Review interrupted recordings…", "review-interrupted"),
                              ("Retry transcripts", "retry"), ("Reconnect recorder", "reconnect"),
                              ("Quit CallCapture", "quit")):
            menu.add_command(label=title, command=lambda a=action: command(a))
        self.more.configure(menu=menu)
        self.more.pack(side="right")

        recent = ttk.Button(footer, text="Recent calls", command=lambda: command("history"))
        recent.pack(side="right", padx=(4, 6))

        self.keys = tk.BooleanVar(value=False)
        self.toggle_keys = ttk.Checkbutton(footer, text=f"Global shortcuts: {keynames[0]} start/save, {keynames[1]} discard",
                                         variable=self.keys, command=lambda: command("shortcuts"))
        self.toggle_keys.pack(side="left")
        self.notice = tk.Label(body, text="", bg=PAPER, fg=ACCENT, anchor="w", justify="left",
                               wraplength="3.8i", font=("Segoe UI", 9))
        self.notice.pack(fill="x")
        self.render_key = None
        self.checking = False
        self.pinned = False
        self.docked_at = None
        root.bind("<Configure>", self.on_configure, add="+")

    def place(self, previous=None):
        try:
            self.docked_at = dock_panel(int(self.root.frame(), 16), self.root.winfo_pixels("0.125i"), previous)
        except OSError:
            self.docked_at = None
            logging.getLogger("callcapture").exception("Could not position the recording panel")

    def on_configure(self, event):
        if event.widget is self.root and self.docked_at is not None and self.root.state() == "normal":
            self.place(self.docked_at)

    def set_expanded(self, expanded):
        if self.expanded == expanded:
            return
        self.expanded = expanded
        if expanded:
            self.settings_frame.pack(fill="both", expand=True)
        else:
            self.settings_frame.pack_forget()
            self.settings_button.focus_set()
        self.settings_button.configure(text="Done" if expanded else "Settings")
        self.place_discard()

    def place_discard(self):
        if self.has_check:
            self.discard.pack_forget()
            if self.expanded:
                self.compact_discard_check.pack_forget()
                self.settings_discard_check.pack(side="left", padx=(5, 0))
            else:
                self.settings_discard_check.pack_forget()
                self.compact_discard_check.pack(side="left", after=self.primary, padx=(5, 0))
        else:
            self.compact_discard_check.pack_forget()
            self.settings_discard_check.pack_forget()
            self.discard.pack(side="left", after=self.primary, padx=(5, 0))

    def show(self, *, activate=True):
        if activate or not self.checking:
            self.set_expanded(False)
        self.docked_at = None
        self.root.update_idletasks()
        minimized = self.root.state() == "iconic"
        if not minimized:
            self.place()
        if activate:
            self.root.deiconify()
        else:
            # SW_SHOWNOACTIVATE restores a hidden or minimized recorder without taking typing focus.
            user32.ShowWindow(int(self.root.frame(), 16), 4)
        if minimized:
            self.place()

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
        saved_seconds = state.get("saved_seconds") if phase == "idle" else None
        save_review = state.get("save_review") if saved_seconds is not None else ""
        interrupted = ready and state.get("interrupted")
        error = state.get("capture_error", "")
        if saved_seconds is not None:
            title = "Recording saved"
        elif interrupted or (state.get("save_unconfirmed") and phase == "idle"):
            title = "Save unconfirmed"
        elif error and ready:
            title = "Check recorder"
        if phase == "recording" and state["warning"]:
            title += " · Check sources"
        color = RED if phase == "recording" else TEAL if phase == "idle" and can_start else AMBER
        if interrupted:
            detail = "Open More → Review interrupted recordings. Click Start to begin a new call."
        elif error:
            detail = error
        elif save_review:
            detail = save_review + ". Some audio may be missing."
        elif state["warning"]:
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
        review_notice = ready and notice.startswith(("Transcript needs review", "Recording needs review",
                                                      "Transcription failed", "Transcription could not"))
        attention = bool(interrupted or error or save_review or state["warning"] or phase.startswith("error:"))
        if ready and (attention or review_notice):
            color = AMBER
        can_discard_check = state.get("can_discard_check", state["can_replay_check"])
        if state["worker_pid"] and not notice:
            notice = "Transcribing the saved recording locally…"
        elif not notice and state["failed_count"]:
            notice = f"{state['failed_count']} failed transcript(s). Use More → Retry transcripts."
        key = (phase, title, mode, detail, notice, tuple(state["hotkeys"]), color, state["modes"],
               state["apps"], state["app_id"], state["microphones"], state["microphone_id"], self.checking,
               can_start, state["can_replay_check"], can_discard_check, state.get("output_label"))
        if self.render_key != key:
            self.status.configure(text=title, fg=color)
            if mode == "app":
                app = next((item["label"] for item in state["apps"] if item["id"] == state["app_id"]),
                           state["app_id"] or "Choose an app")
                summary = f"Mic + {app}"
            else:
                summary = MODES.get(mode, "")
            if interrupted:
                summary = "Review call or click Start for a new one"
            elif attention:
                summary = detail.split(". ", 1)[0]
            elif review_notice and saved_seconds is None:
                summary = notice.split(". ", 1)[0]
            elif phase == "offline":
                summary = "Settings → More → Reconnect recorder"
            elif ready and not can_start:
                summary = "Open Settings to choose sources"
            self.source_summary.configure(text=summary, fg=AMBER if attention or review_notice else "#c8d7d9")
            self.detail.configure(text=detail, fg="#965022" if attention else MUTED)
            saving = phase in ("recording", "save delayed")
            can_record = ready and can_start
            self.primary.configure(text="Save" if saving and not self.checking else "Start",
                                   state="normal" if not self.checking and (can_record or saving) else "disabled")
            has_check = self.checking or ready and can_discard_check
            if self.has_check != has_check:
                self.has_check = has_check
                self.place_discard()
            can_discard = phase in ("recording", "starting", "discard delayed", "save delayed")
            self.discard.configure(state="normal" if can_discard and not has_check else "disabled")
            check_state = "normal" if has_check and (can_discard or ready or phase == "stopping") else "disabled"
            self.compact_discard_check.configure(state=check_state)
            self.settings_discard_check.configure(state=check_state)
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
                self.show(activate=False)
            self.pinned = live
        minutes, seconds = divmod(saved_seconds if saved_seconds is not None else state["elapsed"], 60)
        self.clock.configure(text=f"{minutes:02d}:{seconds:02d}")
        for index, ((_, graph, fill), db, heard) in enumerate(zip(self.meters, state["levels"], state["last_heard"])):
            off = ready or (index == 1 and mode == "mic")
            fraction = 0 if db is None or off or phase != "recording" else min(1, max(0, (db + 60) / 60))
            graph.coords(fill, 0, 0, round(graph.winfo_width() * fraction), 7)
            if off:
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
