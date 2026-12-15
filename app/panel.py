"""Recording panel and notification-area controls."""

import logging
import tkinter as tk
from tkinter import font, ttk

from PIL import Image, ImageDraw
import pystray

import theme
from theme import ACCENT, AMBER, DANGER, INK, MINT, MUTED, NAVY, PAPER, RED, SOFT, SUBTLE, WHITE, icon, px
from windows import APP_ICON, display_work_area, dock_panel, user32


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
            item("Open recording panel", "show", True), item("Recent calls", "history"), pystray.Menu.SEPARATOR,
            item("Start / save recording", "toggle"), item("Discard recording", "discard"), pystray.Menu.SEPARATOR,
            item("Open recordings", "recordings"), item("Open transcripts", "transcripts"),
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
        elif (phase != "idle" or not state["can_start"] or state.get("interrupted")
              or state.get("save_unconfirmed") or state.get("capture_error")):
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
        self.title = tk.Label(parent, text=title, bg=WHITE, fg=INK, anchor="w")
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
    def __init__(self, root, command, mode, keynames, display=""):
        self.root = root
        self.command = command
        self.display = display if isinstance(display, str) else ""
        self.work = None
        self.keynames = keynames
        self.expanded = self.checking = self.has_check = self.pinned = False
        self.render_key = self.docked_at = None
        self.keys = tk.BooleanVar(root, value=False)
        self.shortcut_locked = False
        self.primary_action = "start"
        self.live_controls = False
        root.title("CallCapture for Windows")
        root.resizable(False, False)
        root.iconbitmap(default=str(APP_ICON))
        root.iconbitmap(str(APP_ICON))
        theme.configure(root)
        root.configure(bg=WHITE)
        style = ttk.Style(root)
        style.configure("Shortcuts.TButton", padding=(5, 4), font=("Segoe UI", 9, "bold"), relief="flat",
                        background=SOFT, foreground=ACCENT, lightcolor=SOFT, darkcolor=SOFT,
                        bordercolor=SOFT)
        style.map("Shortcuts.TButton", background=[("active", "#C9EEE6")])
        style.configure("Enable.TButton", padding=(5, 4), font=("Segoe UI", 9, "bold"),
                        background="#FFF1D7", foreground="#8C4B07", lightcolor="#FFF1D7",
                        darkcolor="#FFF1D7", bordercolor="#F2D391")
        style.map("Enable.TButton", background=[("active", "#FFE7BB")])
        style.configure("Nav.TButton", padding=(6, 6), font=("Segoe UI", 9),
                        foreground=INK, background=PAPER, bordercolor=PAPER,
                        darkcolor=PAPER, lightcolor=PAPER)
        style.map("Nav.TButton", background=[("active", "#DFE9F0")])
        style.configure("DiscardCheck.TButton", background="#FFF2F1",
                        foreground=DANGER, padding=(8, 6), font=("Segoe UI", 10, "bold"),
                        bordercolor="#F1CED0", lightcolor="#FFF2F1", darkcolor="#FFF2F1")
        pad = px(root, 16)
        header = tk.Frame(root, bg=NAVY, padx=pad, pady=px(root, 12))
        header.pack(fill="x")
        self.mark = tk.Label(header, bg=NAVY, image=icon(root, "wave", 29, MINT))
        self.mark.pack(side="left", padx=(0, px(root, 10)))
        self.clock = tk.Label(header, text="00:00", bg=NAVY, fg=WHITE, font=("Consolas", 21, "bold"))
        self.clock.pack(side="right", padx=(8, 0))
        line = tk.Frame(header, bg=NAVY)
        line.pack(side="left", fill="x", expand=True)
        self.status = tk.Label(line, text="Connecting…", bg=NAVY, fg=MINT,
                               anchor="w", width=1, font=("Segoe UI", 13, "bold"))
        self.status.pack(fill="x")
        self.summary = MODES.get(mode, "")
        self.summary_font = font.Font(root, family="Segoe UI", size=9)
        self.source_summary = tk.Label(line, text=self.summary, width=1, bg=NAVY,
                                       fg=SUBTLE, anchor="w", font=self.summary_font)
        self.source_summary.pack(fill="x")
        self.source_summary.bind("<Configure>", self.fit_summary)

        meters = tk.Frame(root, bg=WHITE, padx=pad, pady=px(root, 9))
        meters.pack(fill="x")
        self.meters, self.activity = [], []
        for title, symbol, color in (("Microphone", "mic", ACCENT), ("App audio", "audio", "#347BC2")):
            row = tk.Frame(meters, bg=WHITE)
            row.pack(fill="x", pady=2)
            label = tk.Label(row, text=title, bg=WHITE, fg=INK, image=icon(root, symbol, 16, MUTED),
                             compound="left", anchor="w", padx=4, font=("Segoe UI", 9))
            label.pack(side="left", padx=(0, 7))
            label.configure(width=px(root, 120))
            graph = tk.Canvas(row, bg="#E3EBF0", width="1.68i", height=px(root, 6),
                              highlightthickness=0, borderwidth=0)
            graph.pack(side="left", expand=True, fill="x")
            fill = graph.create_rectangle(0, 0, 0, px(root, 6), fill=color, outline="")
            self.meters.append((label, graph, fill))
            activity = tk.Label(row, text="Off", bg=WHITE, fg=MUTED, width=13,
                                anchor="e", font=("Segoe UI", 9))
            activity.pack(side="right")
            self.activity.append(activity)

        self.alert = tk.Label(root, bg="#FFF4DE", fg="#874510", font=("Segoe UI", 9),
                              wraplength="3.7i", anchor="w", justify="left", padx=pad, pady=6)
        buttons = self.buttons = tk.Frame(root, bg=WHITE, padx=pad)
        buttons.pack(fill="x", pady=(0, px(root, 12)))
        buttons.columnconfigure(0, weight=1, uniform="actions")
        buttons.columnconfigure(1, weight=1, uniform="actions")
        # Bind the action that was shown. A stale Save must never start a new call.
        self.primary = ttk.Button(buttons, text=" Start recording", style="Start.TButton", width=1,
                                  image=icon(root, "record", 16, WHITE), compound="left", state="disabled",
                                  command=lambda: command(self.primary_action))
        self.primary.grid(row=0, column=0, sticky="ew", padx=(0, 4))
        self.discard = ttk.Button(buttons, text=" Discard", style="Danger.TButton", width=1, state="disabled",
                                  image=icon(root, "trash", 16, DANGER), compound="left",
                                  command=lambda: command("discard"))
        self.quick_check = ttk.Button(buttons, text=" Sound check", width=1,
                                      image=icon(root, "wave", 17, ACCENT), compound="left",
                                      command=lambda: command("sound-check"), state="disabled")
        self.sample_action = ttk.Button(buttons, width=1, compound="left", style="Start.TButton",
                                        command=lambda: command("save" if self.checking else "play-check"))

        def discard_button(parent):
            return ttk.Button(parent, text="Discard sound check", style="DiscardCheck.TButton",
                              command=lambda: command("discard-check"))

        self.compact_discard_check = discard_button(buttons)
        self.quick_check.grid(row=0, column=1, sticky="ew", padx=(4, 0))

        nav = tk.Frame(root, bg=PAPER, padx=px(root, 9), pady=px(root, 5))
        nav.pack(fill="x")
        self.recent = ttk.Button(nav, text=" Recent calls", style="Nav.TButton", compound="left",
                                 image=icon(root, "history", 17, MUTED), command=lambda: command("history"))
        self.recent.pack(side="left")
        root.bind("<Control-h>", lambda event: (command("history"), "break")[1])
        self.settings_button = ttk.Button(nav, text=" Settings", style="Nav.TButton", compound="left",
                                          image=icon(root, "settings", 17, MUTED),
                                          command=lambda: self.set_expanded(not self.expanded))
        self.settings_button.pack(side="left", padx=4)
        self.shortcut = ttk.Button(nav, text="Shortcuts", style="Shortcuts.TButton", compound="left",
                                   image=icon(root, "keyboard", 17, ACCENT), command=self.shortcut_action)
        self.shortcut.pack(side="right")

        def settings_height():
            available = self.work.bottom - self.work.top if self.work is not None else root.winfo_screenheight()
            return available - 68 - sum(w.winfo_reqheight() for w in (header, meters, buttons, nav))

        self.settings_view = theme.ScrollBody(root, settings_height)
        self.settings_frame = body = self.settings_view.body
        body.configure(padx=pad, pady=10)
        top = tk.Frame(body, bg=WHITE)
        top.pack(fill="x", pady=(0, 4))
        ttk.Label(top, text="Audio sources", style="Section.TLabel").pack(side="left")
        self.refresh = ttk.Button(top, text=" Refresh", style="Quiet.TButton", compound="left",
                                  image=icon(root, "refresh", 15, ACCENT), state="disabled",
                                  command=lambda: command("refresh-sources"))
        self.refresh.pack(side="right")
        selector = tk.Frame(body, bg=WHITE)
        selector.pack(fill="x")
        selector.columnconfigure(1, weight=1)
        ttk.Label(selector, text="Record").grid(row=0, column=0, sticky="w", padx=(0, 10), pady=3)
        self.mode = ttk.Combobox(selector, state="disabled", width=31)
        self.mode.grid(row=0, column=1, sticky="ew", pady=3)
        self.mode.set(MODES.get(mode, MODES["app"]))
        self.available_modes = []
        self.mode.bind("<<ComboboxSelected>>",
                       lambda event: command("mode-" + self.available_modes[self.mode.current()]))
        self.microphone = SourcePicker(selector, 1, "Microphone", "Choose a microphone",
                                       lambda source: command("select-mic:" + source))
        self.app = SourcePicker(selector, 2, "Call app", "Choose a running app",
                                lambda source: command("select-app:" + source))

        self.scope = tk.Label(body, bg=WHITE, fg=MUTED, wraplength="3.95i", justify="left", anchor="w",
                              font=("Segoe UI", 9))
        self.scope.pack(fill="x", pady=(3, 8))
        ttk.Separator(body).pack(fill="x")
        self.check_row = check_row = tk.Frame(body, bg=WHITE)
        check_row.pack(fill="x", pady=(9, 3))
        self.check = ttk.Button(check_row, text="Sound check (10 s)", state="disabled",
                                command=lambda: command("save" if self.checking else "sound-check"))
        self.check.pack(side="left")
        self.play = ttk.Button(check_row, text="Play check", state="disabled", command=lambda: command("play-check"))
        self.play.pack(side="left", padx=(5, 0))
        self.settings_discard_check = discard_button(check_row)
        self.detail = tk.Label(body, text="", bg=WHITE, fg=MUTED, wraplength="4.1i",
                               justify="left", anchor="w", font=("Segoe UI", 9))
        self.detail.pack(fill="x", pady=(0, 7))
        ttk.Separator(body).pack(fill="x")
        self.toggle_keys = ttk.Checkbutton(body, variable=self.keys, command=lambda: command("shortcuts"))
        self.toggle_keys.pack(anchor="w", pady=6)
        self.set_keynames(keynames)
        self.notice = tk.Label(body, text="", bg=WHITE, fg=ACCENT, anchor="w", justify="left",
                               wraplength="4i", font=("Segoe UI", 9))
        footer = self.footer = tk.Frame(body, bg=WHITE)
        footer.pack(fill="x", pady=(2, 0))
        self.prefs = ttk.Button(footer, text=" Preferences", image=icon(root, "settings", 16, MUTED),
                                compound="left", command=lambda: command("options"))
        self.prefs.pack(side="left")
        self.storage = ttk.Button(footer, text=" Storage", image=icon(root, "storage", 16, MUTED),
                                  compound="left", command=lambda: command("storage"))
        self.storage.pack(side="left", padx=(6, 0))
        self.more = ttk.Menubutton(footer, text="More")
        menu = tk.Menu(self.more, tearoff=False)
        for title, action in (("Setup guide…", "guide"), ("Open recordings", "recordings"),
                              ("Open transcripts", "transcripts"), ("Review interrupted recordings…", "review-interrupted"),
                              ("Retry transcripts", "retry"), ("Reconnect recorder", "reconnect"),
                              ("Quit CallCapture", "quit")):
            menu.add_command(label=title, command=lambda a=action: command(a))
        self.more.configure(menu=menu)
        self.more.pack(side="right")
        root.bind("<Configure>", self.on_configure, add="+")
        root.bind("<Escape>", lambda e: self.set_expanded(False) if self.expanded else None)

    def set_keynames(self, keys):
        self.keynames = tuple(keys)
        self.toggle_keys.configure(text=f"Global shortcuts    {keys[0]} start / save     {keys[1]} discard")
        self.render_key = None
        self.update_shortcut()

    def fit_summary(self, event=None):
        width = self.source_summary.winfo_width() - 4
        text = self.summary
        if width > 0 and self.summary_font.measure(text) > width:
            low, high = 0, len(text)
            while high > low:
                middle = (low + high + 1) // 2
                if self.summary_font.measure(text[:middle] + "…") > width:
                    high = middle - 1
                else:
                    low = middle
            text = text[:low].rstrip() + "…"
        self.source_summary.configure(text=text)

    def update_shortcut(self):
        active = self.keys.get()
        label = " / ".join(self.keynames)
        text = f" {label} on" if active else f" Enable {label}"
        if self.shortcut_locked:
            text = " Shortcuts off"
        self.shortcut.configure(text=text, style="Shortcuts.TButton" if active else "Enable.TButton",
                                image=icon(self.root, "keyboard", 17, ACCENT if active else "#8C4B07"),
                                state="disabled" if self.shortcut_locked else "normal")

    def shortcut_action(self):
        if self.keys.get():
            self.command("options")
        elif not self.shortcut_locked:
            self.command("enable-shortcuts")

    def place(self, previous=None):
        try:
            if previous is None:
                self.work = display_work_area(self.display)
            self.docked_at = dock_panel(int(self.root.frame(), 16), self.root.winfo_pixels("0.125i"), previous,
                                        work=self.work)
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
            self.settings_view.pack(fill="both", expand=True)
            self.settings_view.view.yview_moveto(0)
        else:
            self.settings_view.pack_forget()
            self.settings_button.focus_set()
        if expanded:
            self.alert.pack_forget()
        elif self.alert["text"]:
            self.alert.pack(fill="x", before=self.buttons, pady=(0, 8))
        self.settings_button.configure(text=" Done" if expanded else " Settings",
                                       image=icon(self.root, "check" if expanded else "settings", 17, MUTED))
        self.place_discard()

    def place_discard(self):
        for button in (self.primary, self.quick_check, self.sample_action, self.discard, self.compact_discard_check):
            button.grid_remove()
        self.settings_discard_check.pack_forget()
        if self.has_check and not self.expanded:
            self.sample_action.grid(row=0, column=0, sticky="ew", padx=(0, 4))
            self.compact_discard_check.grid(row=0, column=1, sticky="ew", padx=(4, 0))
        elif self.expanded and (self.has_check or not self.live_controls):
            self.primary.grid(row=0, column=0, columnspan=2, sticky="ew", padx=0)
            if self.has_check:
                self.settings_discard_check.pack(side="left", padx=(5, 0))
        else:
            self.primary.grid(row=0, column=0, columnspan=1, sticky="ew", padx=(0, 4))
            second = self.discard if self.live_controls else self.quick_check
            second.grid(row=0, column=1, sticky="ew", padx=(4, 0))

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
            self.root.lift()
        else:
            # SW_SHOWNOACTIVATE restores a hidden or minimized recorder without taking typing focus.
            user32.ShowWindow(int(self.root.frame(), 16), 4)
        if minimized:
            self.place()

    def update(self, state, *, force=False):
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
        if phase == "recording" and state["warning"] and not self.checking:
            title += " · Check sources"
        color = RED if phase == "recording" else MINT if phase == "idle" and can_start else AMBER
        if interrupted:
            detail = "Open More → Review interrupted recordings. Click Start to begin a new call."
            if error.startswith("Discard unconfirmed."):
                detail = "Discard unconfirmed. " + detail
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
        elif phase in ("connection lost", "stop unconfirmed"):
            detail = "Recording may still be running. Check the dedicated OBS recorder before reconnecting."
        elif phase == "offline":
            detail = "Check the dedicated OBS recorder. Use More → Reconnect recorder after it closes."
        elif ready and not can_start:
            detail = {"app": "Open your calling app, connect your microphone, then refresh the sources.",
                      "system": "Connect your microphone and playback device, then refresh the sources.",
                      "mic": "Connect your microphone, then refresh the sources."}.get(mode, "")
        elif ready:
            detail = "Get permission first. Test audio for 10 seconds, then listen back."
        else:
            detail = ""
        notice = state["last_notice"]
        review_notice = ready and notice.startswith(("Transcript needs review", "Recording needs review",
                                                      "Transcription failed", "Transcription could not"))
        attention = bool(interrupted or error or save_review or state["warning"] or phase.startswith("error:")
                         or phase in ("connection lost", "stop unconfirmed"))
        if ready and (attention or review_notice):
            color = AMBER
        can_discard_check = state.get("can_discard_check", state["can_replay_check"])
        if ready and can_discard_check and not self.checking and not attention and saved_seconds is None:
            title = "Sound check ready" if state["can_replay_check"] else "Check needs attention"
            if not state["can_replay_check"]:
                color = AMBER
        if state["worker_pid"] and not notice:
            notice = "Transcribing the saved recording locally…"
        elif not notice and state["failed_count"]:
            notice = f"{state['failed_count']} failed transcript(s). Use More → Retry transcripts."
        previous = state.get("previous_discard") if phase in ("starting", "recording") else ""
        key = (phase, title, mode, detail, notice, previous, tuple(state["hotkeys"]), color, state["modes"],
               state["apps"], state["app_id"], state["microphones"], state["microphone_id"], self.checking,
               can_start, state["can_replay_check"], can_discard_check, state.get("output_label"))
        if force or self.render_key != key:
            self.keys.set(bool(state["hotkeys"]))
            self.update_shortcut()
            self.status.configure(text=title.removeprefix("●  "), fg=color)
            self.mark.configure(image=icon(self.root, "check" if saved_seconds is not None else "wave", 29, color))
            if mode == "app":
                app = next((item["label"] for item in state["apps"] if item["id"] == state["app_id"]),
                           state["app_id"] or "Choose an app")
                summary = f"Microphone + {app}"
            else:
                summary = MODES.get(mode, "")
            if self.checking:
                summary = "Stops automatically after 10 seconds"
            elif ready and can_discard_check:
                summary = "Listen back or discard this sample"
                if notice.startswith(("Microphone heard", "Both sources")):
                    summary = notice.split(".", 1)[0] + "  ·  Listen back below"
                elif notice.startswith("Sound check:"):
                    attention, detail = True, notice
            elif saved_seconds is not None and not attention:
                summary = "Saved on this PC  ·  You can start the next call"
            elif ready and state["worker_pid"]:
                summary += "  ·  Transcribing previous call"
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
            self.summary = summary
            self.source_summary.configure(fg=AMBER if attention or review_notice else SUBTLE)
            self.fit_summary()
            alert = ""
            if attention and detail:
                alert = detail
            elif previous:
                alert = previous
            elif notice and ("unavailable" in notice or "shortcut" in notice.lower()):
                alert = notice
            self.alert.configure(text=alert)
            if alert and not self.expanded:
                self.alert.pack(fill="x", before=self.buttons, pady=(0, 8))
            else:
                self.alert.pack_forget()
            self.detail.configure(text=detail, fg="#965022" if attention else MUTED)
            saving = phase in ("recording", "save delayed")
            can_record = ready and can_start
            self.primary_action = "save" if saving and not self.checking else "start"
            caption = "Save recording" if self.primary_action == "save" else "Start recording"
            suffix = f"   {self.keynames[0]}" if self.keys.get() and not self.checking and not interrupted else ""
            self.primary.configure(text=f" {caption}{suffix}",
                                   image=icon(self.root, "stop" if self.primary_action == "save" else "record", 16, WHITE),
                                   state="normal" if not self.checking and (can_record or saving) else "disabled")
            has_check = self.checking or ready and can_discard_check
            self.quick_check.configure(state="normal" if not self.checking and can_record else "disabled")
            if self.has_check != has_check or self.live_controls != live:
                self.live_controls = live
                self.has_check = has_check
                self.place_discard()
            can_discard = phase in ("recording", "starting", "discard delayed", "save delayed")
            self.discard.configure(text=" Discard" + (f"   {self.keynames[1]}" if self.keys.get() else ""),
                                   state="normal" if can_discard and not has_check else "disabled")
            check_state = "normal" if has_check and (can_discard or ready or phase == "stopping") else "disabled"
            self.sample_action.configure(text=" Finish check" if self.checking else " Play check",
                                         image=icon(self.root, "stop" if self.checking else "play", 16, WHITE),
                                         state="normal" if (saving and self.checking) or
                                         (ready and state["can_replay_check"]) else "disabled")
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
            check_label = "Finish check" if self.checking else "New check" if has_check else "Sound check (10 s)"
            self.check.configure(text=check_label, state="normal" if check_enabled else "disabled")
            self.play.configure(state="normal" if ready and state["can_replay_check"] else "disabled")
            self.refresh.configure(state="normal" if ready else "disabled")
            if notice and (not live or self.checking):
                self.notice.configure(text=notice)
                self.notice.pack(fill="x", before=self.footer, pady=(0, 6))
            else:
                self.notice.pack_forget()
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
            graph.coords(fill, 0, 0, round(graph.winfo_width() * fraction), graph.winfo_height())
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
            self.activity[index].configure(text=activity, fg=ACCENT if activity == "Heard now" else MUTED)
        return title, color
