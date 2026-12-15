"""Guided first use and user-controlled Windows preferences."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

import theme
from runtime import validate_location
from updates import check_for_updates
from speech import LANGUAGES, multilingual_ready, model_path, validate
from version import VERSION
from windows import display_choices, display_work_area, show_dialog, startup_enabled, set_startup


def _window(app, name, title):
    work = display_work_area(app.panel.display)
    existing = getattr(app, name, None)
    if existing and existing.winfo_exists():
        show_dialog(existing, work)
        return None
    dialog = tk.Toplevel(app.window)
    dialog.withdraw()
    dialog.work = work
    theme.configure(dialog)
    setattr(app, name, dialog)
    dialog.title(title)
    dialog.resizable(False, False)
    dialog.bind("<Escape>", lambda event: dialog.destroy())
    return dialog


def show_guide(app):
    dialog = _window(app, "guide", "Set up CallCapture")
    if dialog is None:
        return
    title = theme.header(dialog, "Before your first call", "Get permission from everyone before recording.")
    title.pack(fill="x")
    buttons = ttk.Frame(dialog, padding=(18, 12))
    buttons.pack(side="bottom", fill="x")
    view = theme.ScrollBody(dialog, lambda: dialog.work.bottom - dialog.work.top - 68 -
                            title.winfo_reqheight() - buttons.winfo_reqheight())
    view.pack(fill="both", expand=True)
    content = view.body
    content.configure(padx=20, pady=6)
    for row, (symbol, heading, detail) in enumerate((
        ("mic", "Choose what to capture", "Select a microphone and your calling app, or choose microphone only. "
         "Recording a browser can include sound from other tabs."),
        ("wave", "Try a sound check", "Speak and play a sample. The check stops after 10 seconds. "
         "Play it back, then choose Discard sound check."),
        ("keyboard", "Start and save", f"Use the recorder buttons or turn on global shortcuts for "
         f"{app.keys[0]} to start or save and {app.keys[1]} to discard. Wait for the saved duration."),
        ("history", "Find the call later", "Open Recent calls to search your transcript. "
         "Choose a timestamp to play the recording from that point."))):
        tk.Label(content, image=theme.icon(content, symbol, 21, theme.ACCENT), bg=theme.SOFT,
                 width=theme.px(content, 38), height=theme.px(content, 38)).grid(
                     row=row * 2, column=0, rowspan=2, sticky="nw", padx=(0, 14), pady=(12, 0))
        ttk.Label(content, text=heading, style="Section.TLabel").grid(row=row * 2, column=1,
                                                                     sticky="w", pady=(10, 2))
        ttk.Label(content, text=detail, style="Subtitle.TLabel", wraplength="4.05i", justify="left").grid(
            row=row * 2 + 1, column=1, sticky="w", pady=(0, 4))

    def finish(expand):
        if expand:
            app.panel.show()
            app.panel.set_expanded(True)
        dialog.destroy()

    ttk.Button(buttons, text="Choose audio sources", style="Start.TButton",
               command=lambda: finish(True)).pack(side="right")
    ttk.Button(buttons, text="Later", command=lambda: finish(False)).pack(side="left")
    show_dialog(dialog, dialog.work)


def _page(tabs, name):
    work = tabs.winfo_toplevel().work
    page = theme.ScrollBody(tabs, lambda: work.bottom - work.top - 110 - theme.px(tabs, 158))
    page.body.configure(padx=18, pady=14)
    tabs.add(page, text=name)
    return page


def _heading(page, symbol, text):
    ttk.Label(page, text=" " + text, style="Section.TLabel", image=theme.icon(page, symbol, 18, theme.ACCENT),
              compound="left").pack(anchor="w", pady=(0, 5))


def _hint(page, text):
    ttk.Label(page, text=text, style="Subtitle.TLabel", wraplength="4.85i",
              justify="left").pack(anchor="w", pady=(3, 7))


def speech_tab(tabs, app):
    page = _page(tabs, "Transcription").body
    try:
        prefs = validate(app.settings)
    except ValueError:
        prefs = validate({})
    _heading(page, "transcript", "Transcript format")
    labels = tk.BooleanVar(page, value=prefs["track_labels"])
    ttk.Checkbutton(page, text="Label microphone and call audio separately", variable=labels).pack(anchor="w")
    _hint(page, "This can take longer. People on the same track share a label.")
    hint_label = tk.StringVar(page)
    ttk.Label(page, textvariable=hint_label).pack(anchor="w", pady=(5, 0))
    hints = tk.Text(page, width=43, height=3, font=("Segoe UI", 10), wrap="word", undo=True,
                    highlightthickness=1, highlightcolor=theme.ACCENT, highlightbackground="#C1D0DB",
                    padx=8, pady=5, borderwidth=0, foreground=theme.INK)
    hints.pack(fill="x", pady=(5, 0))
    hints.insert("1.0", prefs["vocabulary"])

    def count(event=None):
        length = len(hints.get("1.0", "end-1c").strip())
        hint_label.set(f"Names and vocabulary hints   ·   {length} / 400")
        hints.edit_modified(False)

    count()
    hints.bind("<<Modified>>", count)
    hints.bind("<Tab>", lambda e: (e.widget.tk_focusNext().focus_set(), "break")[1])
    ttk.Separator(page).pack(fill="x", pady=14)
    _heading(page, "audio", "Spoken language")
    language = ttk.Combobox(page, values=list(LANGUAGES.values()), state="readonly")
    language.set(LANGUAGES[prefs["language"]])
    language.pack(fill="x", pady=5)
    _hint(page, "English is included. Other languages and automatic detection need the multilingual model. "
          "Audio stays on this PC.")
    status = tk.StringVar(page)

    def update_status():
        ready = multilingual_ready(app.home)
        status.set("Multilingual model installed" if ready else "Optional download · 148 MB")
        download.configure(text=" Verify or repair" if ready else " Download multilingual model", state="normal")

    def monitor():
        if not app.model_download.done():
            status.set("Installing multilingual model…")
            download.configure(state="disabled")
            page.after(400, monitor)
            return
        update_status()
        if app.model_download.exception():
            status.set("Download failed. Check your connection and disk space.")

    def install():
        from install_model import install as fetch_model
        if not messagebox.askokcancel("Multilingual model", "Download and verify the SYSTRAN Whisper base "
                                      "model from Hugging Face? Allow 148 MB of free space.", parent=page):
            return
        with_download = getattr(app, "model_download", None)
        if with_download is None or with_download.done():
            pool = ThreadPoolExecutor(max_workers=1)
            app.model_download = pool.submit(fetch_model, model_path(app.home, "auto"), multilingual=True)
            pool.shutdown(wait=False)
        monitor()

    model = ttk.Frame(page)
    model.pack(fill="x", pady=(4, 0))
    download = ttk.Button(model, command=install, image=theme.icon(model, "download", 16, theme.ACCENT),
                          compound="left", style="Good.TButton")
    download.pack(side="left", padx=(0, 10))
    ttk.Label(model, textvariable=status, style="Muted.TLabel", wraplength="2.4i").pack(side="left")
    update_status()
    if getattr(app, "model_download", None) and not app.model_download.done():
        monitor()

    def changes():
        result = validate(dict(language=list(LANGUAGES)[language.current()], track_labels=labels.get(),
                               vocabulary=hints.get("1.0", "end-1c")))
        if result["language"] != "en" and not multilingual_ready(app.home):
            raise ValueError("Download the multilingual model before using this language.")
        return result

    return changes


def recording_tab(tabs, app):
    tab = _page(tabs, "Recording")
    page = tab.body
    _heading(page, "wave", "Audio quality")
    rates = {96: "Compact  ·  96 kbps", 128: "Standard  ·  128 kbps", 192: "High  ·  192 kbps"}
    quality = ttk.Combobox(page, values=list(rates.values()), state="readonly", width=32)
    bitrate = app.settings.get("bitrate")
    quality.set(rates.get(bitrate, rates[128]) if type(bitrate) is int else rates[128])
    quality.pack(fill="x", pady=(6, 4))
    _hint(page, "Standard works well for calls. Compact saves space. Higher quality uses more space per audio track.")
    ttk.Separator(page).pack(fill="x", pady=12)
    current = app.archive.recordings.parent
    saved = app.settings.get("archive_path") or str(current)
    selected = tk.StringVar(page, value=saved)
    _heading(page, "folder", "Recordings and transcripts")
    ttk.Entry(page, textvariable=selected, state="readonly").pack(fill="x", pady=6)

    def browse():
        folder = filedialog.askdirectory(parent=page, initialdir=current, mustexist=True,
                                         title="Choose the folder above Recordings and Transcripts")
        if folder:
            selected.set(str(Path(folder).resolve()))

    ttk.Button(page, text="Choose folder…", style="Good.TButton", command=browse).pack(anchor="w", pady=4)
    _hint(page, "Switching folders turns off daily cleanup. Existing files stay where they are. "
          "Choose the previous folder to see those calls again.")
    tk.Label(page, text="Quit and reopen CallCapture to apply changes on this tab.", font=("Segoe UI", 10),
             wraplength="4.3i", justify="left", bg=theme.SOFT, fg=theme.ACCENT, anchor="w",
             padx=12, pady=10).pack(fill="x", pady=(12, 0))
    if str(current) != saved:
        _hint(page, f"Current folder  ·  {current}")

    def changes():
        result = {"bitrate": list(rates)[quality.current()]}
        if selected.get() != saved:
            folder = validate_location(app.home, selected.get())
            if app.archive.worker or app.retention.pending or app.retention.dashboard:
                raise ValueError("Close Storage and let transcription or cleanup finish before changing folders.")
            result["archive_path"] = str(folder)
        return result

    return tab, changes


def show_options(app, recording=False):
    dialog = _window(app, "options", "CallCapture preferences")
    if dialog is None:
        if recording:
            app.tabs.select(app.recording_page)
        return
    theme.header(dialog, "Preferences", "Choose how CallCapture works on this PC.", icon="settings").pack(fill="x")
    body = ttk.Frame(dialog, padding=(14, 12), style="Paper.TFrame")
    body.pack(fill="both", expand=True)
    tabs = ttk.Notebook(body, width="5.35i")
    tabs.pack(fill="both", expand=True)
    tabs.enable_traversal()
    general = _page(tabs, "General").body
    _heading(general, "settings", "Open CallCapture on")
    displays = display_choices()
    current = app.panel.display
    if current not in displays:
        displays[current] = "Saved display (disconnected)"
    app.display_choice = ttk.Combobox(general, values=list(displays.values()), state="readonly")
    app.display_choice.current(list(displays).index(current))
    app.display_choice.pack(fill="x", pady=(4, 0))
    _hint(general, "The recorder and Recent calls use this display. If it’s disconnected, they open on "
          "your primary display until it returns.")
    ttk.Separator(general).pack(fill="x", pady=(4, 12))
    _heading(general, "keyboard", "Keyboard shortcuts")
    enabled = tk.BooleanVar(dialog, value=app.panel.keys.get())
    app.shortcut_choice = ttk.Checkbutton(general, text="Enable global shortcuts", variable=enabled,
                                         state="disabled" if app.explicit_keys else "normal")
    app.shortcut_choice.pack(anchor="w")
    fields = ttk.Frame(general)
    fields.pack(fill="x", pady=(10, 8))
    keys = []
    for i, (label, value) in enumerate(zip(("Start / save", "Discard"), app.keys)):
        fields.columnconfigure(i, weight=1, uniform="shortcut")
        ttk.Label(fields, text=label).grid(row=0, column=i, sticky="w", pady=(0, 3))
        selected = tk.StringVar(dialog, value=value)
        ttk.Combobox(fields, width=6, textvariable=selected, values=[f"F{i}" for i in range(1, 25)],
                     state="disabled" if app.explicit_keys else "readonly").grid(row=1, column=i, sticky="ew",
                                                                                padx=(0, 12))
        keys.append(selected)
    summary = tk.Label(general, font=("Segoe UI", 10), justify="left", anchor="w", wraplength="4.35i",
                       padx=12, pady=10)
    summary.pack(fill="x", pady=6)

    def explain(*_):
        start, drop = [k.get() for k in keys]
        active = enabled.get() and start != drop
        if app.explicit_keys:
            message = "Shortcut settings are controlled by the way CallCapture was started."
        elif start == drop:
            message = "Choose a different key for each action."
        elif enabled.get():
            message = f"While CallCapture is open, {start} starts or saves and {drop} discards, even in another app."
        else:
            message = f"Shortcuts are off. Use the recorder buttons or enable shortcuts above to use {start} and {drop}."
        summary.configure(text=message, bg=theme.SOFT if active else "#FFF4DE",
                          fg=theme.ACCENT if active else "#874510")

    for var in [enabled, *keys]:
        var.trace_add("write", explain)
    explain()
    ttk.Separator(general).pack(fill="x", pady=15)
    _heading(general, "play", "Windows sign-in")
    try:
        initial = startup_enabled(app.home)
    except OSError:
        initial = None
    startup = tk.BooleanVar(dialog, value=bool(initial))
    ttk.Checkbutton(general, text="Open CallCapture when I sign in to Windows", variable=startup,
                    state="disabled" if initial is None else "normal").pack(anchor="w", pady=(12, 2))
    _hint(general, "Recording only starts when you choose Start or use your shortcut." if initial is not None
          else "The Windows Startup folder is unavailable.")
    app.tabs = tabs
    app.recording_page, recording_changes = recording_tab(tabs, app)
    if recording:
        tabs.select(app.recording_page)
    speech_changes = speech_tab(tabs, app)
    about = _page(tabs, "About").body
    _heading(about, "wave", f"CallCapture for Windows   ·   {VERSION}")
    _hint(about, "Recordings and transcripts are processed on this PC.")
    statuses = []
    for name in ("Recorder", "Transcription", "Transcripts needing review"):
        row = ttk.Frame(about)
        row.pack(fill="x", pady=5)
        ttk.Label(row, text=name).pack(side="left")
        status = ttk.Label(row, style="Accent.TLabel")
        status.pack(side="right")
        statuses.append(status)

    def show_state(event):
        if tabs.select() == str(about.master.master):
            phase = app.recorder.phase
            statuses[0].configure(text="Ready" if phase == "idle" else phase.capitalize())
            statuses[1].configure(text="Working" if app.archive.worker else "Idle")
            statuses[2].configure(text=str(app.archive.failed_count))

    tabs.bind("<<NotebookTabChanged>>", show_state, add="+")
    ttk.Separator(about).pack(fill="x", pady=14)
    _heading(about, "folder", "Current archive")
    _hint(about, str(app.archive.recordings.parent))
    ttk.Button(about, text=" Check for updates", image=theme.icon(about, "refresh", 16, theme.ACCENT),
               compound="left", style="Good.TButton",
               command=lambda: check_for_updates(dialog, VERSION)).pack(anchor="w", pady=(12, 4))
    _hint(about, "This checks GitHub on request. To update, repair or roll back, quit CallCapture and "
          "run Setup.cmd from an extracted release.")

    def save():
        try:
            # A registration conflict can leave the checkbox off even though
            # the previous pair was enabled in the saved preferences.
            changes = {} if app.explicit_keys else {
                "keys": ",".join(k.get() for k in keys), "hotkeys": enabled.get()}
            display = list(displays)[app.display_choice.current()]
            # The sign-in shortcut can fail after preferences are saved. Compare
            # against the active choice on a retry in this same window.
            if display != app.panel.display:
                changes["display"] = display
            changes.update(speech_changes())
            changes.update(recording_changes())
            app.save_options(changes)
            if initial is not None and startup.get() != initial:
                set_startup(app.home, app.archive.recordings.parent, startup.get())
        except (ValueError, RuntimeError, OSError) as error:
            messagebox.showerror("Preferences", str(error), parent=dialog)
            return
        dialog.destroy()

    footer = ttk.Frame(body, style="Paper.TFrame")
    footer.pack(fill="x", pady=(12, 0))
    app.save_button = ttk.Button(footer, text="Save changes", command=save, style="Start.TButton")
    app.save_button.pack(side="right")
    ttk.Button(footer, text="Cancel", command=dialog.destroy).pack(side="right", padx=8)
    show_dialog(dialog, dialog.work)
