"""Guided first use and user-controlled Windows preferences."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from runtime import validate_location
from updates import check_for_updates
from speech import LANGUAGES, multilingual_ready, model_path, validate
from version import VERSION
from windows import startup_enabled, set_startup


def _window(app, name, title):
    existing = getattr(app, name, None)
    if existing and existing.winfo_exists():
        existing.lift()
        return None
    dialog = tk.Toplevel(app.window)
    setattr(app, name, dialog)
    dialog.title(title)
    dialog.resizable(False, False)
    dialog.bind("<Escape>", lambda event: dialog.destroy())
    return dialog


def show_guide(app):
    dialog = _window(app, "guide", "Set up CallCapture")
    if dialog is None:
        return
    content = ttk.Frame(dialog, padding=20)
    content.pack()
    ttk.Label(content, text="Before your first call", font=("Segoe UI", 16, "bold")).pack(anchor="w")
    for title, detail in (
        ("1   Choose the audio", "Open your calling app. In Settings, choose the microphone and app, all computer "
         "audio, or microphone only. App audio can include other browser tabs."),
        ("2   Try a sound check", "Get permission before recording. Speak and play a sample. Use Play check "
         "to listen, then Discard sound check to clear it."),
        ("3   Pick your controls", f"Use Start and Save or enable global shortcuts ({app.keys[0]} start/save, "
         f"{app.keys[1]} discard). Wait for the saved duration. Find the transcript in Recent calls.")):
        ttk.Label(content, text=title, font=("Segoe UI", 10, "bold")).pack(anchor="w", pady=(12, 3))
        ttk.Label(content, text=detail, wraplength="4i", justify="left").pack(anchor="w")

    def finish(expand):
        if expand:
            app.panel.show()
            app.panel.set_expanded(True)
        dialog.destroy()

    buttons = ttk.Frame(content)
    buttons.pack(fill="x", pady=(18, 0))
    ttk.Button(buttons, text="Choose sources", command=lambda: finish(True)).pack(side="right")
    ttk.Button(buttons, text="Later", command=lambda: finish(False)).pack(side="left")


def speech_tab(tabs, app):
    page = ttk.Frame(tabs, padding=16)
    tabs.add(page, text="Transcription")
    try:
        prefs = validate(app.settings)
    except ValueError:
        prefs = validate({})
    labels = tk.BooleanVar(page, value=prefs["track_labels"])
    ttk.Checkbutton(page, text="Label microphone and call audio separately", variable=labels).pack(anchor="w")
    ttk.Label(page, text="Uses each track separately and can take longer. Labels identify inputs, "
              "not individual people.", wraplength="4i").pack(anchor="w", pady=(3, 10))
    ttk.Label(page, text="Vocabulary hints  ·  up to 400 characters").pack(anchor="w")
    hints = tk.Text(page, width=38, height=3, font=("Segoe UI", 10), wrap="word", undo=True)
    hints.pack(fill="x", pady=5)
    hints.insert("1.0", prefs["vocabulary"])
    ttk.Label(page, text="Examples include names, brands and technical terms.").pack(anchor="w")
    ttk.Label(page, text="Spoken language").pack(anchor="w", pady=(14, 0))
    language = ttk.Combobox(page, values=list(LANGUAGES.values()), state="readonly")
    language.set(LANGUAGES[prefs["language"]])
    language.pack(fill="x", pady=5)
    ttk.Label(page, text="English uses small.en. Other languages and automatic detection use "
              "the optional multilingual base model. Audio stays on your PC.", wraplength="4i").pack(anchor="w")
    status = tk.StringVar(page)

    def update_status():
        ready = multilingual_ready(app.home)
        status.set("Multilingual model installed" if ready else "Optional download · 148 MB")
        download.configure(text="Verify or repair" if ready else "Download model", state="normal")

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

    download = ttk.Button(page, command=install)
    download.pack(anchor="w", pady=(8, 4))
    ttk.Label(page, textvariable=status, wraplength="4i").pack(anchor="w")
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
    page = ttk.Frame(tabs, padding=16)
    tabs.add(page, text="Recording")
    ttk.Label(page, text="Audio quality per track", font=("Segoe UI", 11, "bold")).pack(anchor="w")
    rates = {96: "Compact  ·  96 kbps", 128: "Standard  ·  128 kbps", 192: "High  ·  192 kbps"}
    quality = ttk.Combobox(page, values=list(rates.values()), state="readonly", width=32)
    bitrate = app.settings.get("bitrate")
    quality.set(rates.get(bitrate, rates[128]) if type(bitrate) is int else rates[128])
    quality.pack(fill="x", pady=(6, 12))
    current = app.archive.recordings.parent
    saved = app.settings.get("archive_path") or str(current)
    selected = tk.StringVar(page, value=saved)
    ttk.Label(page, text="Archive folder", font=("Segoe UI", 11, "bold")).pack(anchor="w")
    ttk.Label(page, textvariable=selected, wraplength="4i").pack(anchor="w", pady=6)

    def browse():
        folder = filedialog.askdirectory(parent=page, initialdir=current, mustexist=True,
                                         title="Choose the folder above Recordings and Transcripts")
        if folder:
            selected.set(str(Path(folder).resolve()))

    ttk.Button(page, text="Choose folder…", command=browse).pack(anchor="w")
    ttk.Label(page, text="Changes apply after you quit and reopen CallCapture. Existing audio and "
              "transcripts stay where they are. Choose the previous folder to return to that history. "
              "Switching folders turns off daily cleanup.", wraplength="4i").pack(anchor="w", pady=12)
    ttk.Label(page, text=f"Currently open\n{current}", wraplength="4i").pack(anchor="w")

    def changes():
        result = {"bitrate": list(rates)[quality.current()]}
        if selected.get() != saved:
            folder = validate_location(app.home, selected.get())
            if app.archive.worker or app.retention.pending or app.retention.dashboard:
                raise ValueError("Close Storage and let transcription or cleanup finish before changing folders.")
            result["archive_path"] = str(folder)
        return result

    return page, changes


def show_options(app, recording=False):
    dialog = _window(app, "options", "CallCapture preferences")
    if dialog is None:
        if recording:
            app.tabs.select(app.recording_page)
        return
    body = ttk.Frame(dialog, padding=14)
    body.pack(fill="both", expand=True)
    tabs = ttk.Notebook(body)
    tabs.pack(fill="both", expand=True)
    general = ttk.Frame(tabs, padding=16)
    tabs.add(general, text="General")
    ttk.Label(general, text="Global shortcuts", font=("Segoe UI", 11, "bold")).pack(anchor="w")
    ttk.Label(general, text="Turn shortcuts on or off in the recorder’s Settings.").pack(anchor="w", pady=4)
    fields = ttk.Frame(general)
    fields.pack(anchor="w", pady=8)
    keys = []
    for label, value in zip(("Start / save", "Discard"), app.keys):
        ttk.Label(fields, text=label).pack(side="left", padx=(0, 6))
        selected = tk.StringVar(dialog, value=value)
        ttk.Combobox(fields, width=6, textvariable=selected, values=[f"F{i}" for i in range(1, 25)],
                     state="disabled" if app.explicit_keys else "readonly").pack(side="left", padx=(0, 16))
        keys.append(selected)
    try:
        initial = startup_enabled(app.home)
    except OSError:
        initial = None
    startup = tk.BooleanVar(dialog, value=bool(initial))
    ttk.Checkbutton(general, text="Open CallCapture when I sign in to Windows", variable=startup,
                    state="disabled" if initial is None else "normal").pack(anchor="w", pady=(12, 2))
    ttk.Label(general, text="Opening CallCapture does not begin recording." if initial is not None
              else "Unable to read the Windows Startup folder.").pack(anchor="w")
    app.tabs = tabs
    app.recording_page, recording_changes = recording_tab(tabs, app)
    if recording:
        tabs.select(app.recording_page)
    speech_changes = speech_tab(tabs, app)
    about = ttk.Frame(tabs, padding=16)
    tabs.add(about, text="About")
    ttk.Label(about, text=f"CallCapture for Windows  {VERSION}", font=("Segoe UI", 12, "bold")).pack(anchor="w")
    ttk.Label(about, text=f"Recorder   {app.recorder.phase}\nTranscription   "
              f"{'Working' if app.archive.worker else 'Idle'}\nTranscripts needing review   {app.archive.failed_count}"
              f"\n\nArchive\n{app.archive.recordings.parent}", wraplength="4i").pack(anchor="w", pady=10)
    ttk.Button(about, text="Check for updates", command=lambda: check_for_updates(dialog, VERSION)).pack(anchor="w")
    ttk.Label(about, text="Contacts GitHub only when you click. Run Setup.cmd from the extracted "
              "release to update, repair or roll back.", wraplength="4i").pack(anchor="w", pady=6)

    def save():
        try:
            changes = {} if app.explicit_keys else {"keys": ",".join(k.get() for k in keys)}
            changes.update(speech_changes())
            changes.update(recording_changes())
            app.save_options(changes)
            if initial is not None and startup.get() != initial:
                set_startup(app.home, app.archive.recordings.parent, startup.get())
        except (ValueError, RuntimeError, OSError) as error:
            messagebox.showerror("Preferences", str(error), parent=dialog)
            return
        dialog.destroy()

    footer = ttk.Frame(body)
    footer.pack(fill="x", pady=(12, 0))
    ttk.Button(footer, text="Save changes", command=save).pack(side="right")
    ttk.Button(footer, text="Cancel", command=dialog.destroy).pack(side="right", padx=8)
