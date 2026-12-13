"""Guided first use and user-controlled Windows preferences."""

import tkinter as tk
from tkinter import messagebox, ttk

from updates import check_for_updates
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


def show_options(app):
    dialog = _window(app, "options", "CallCapture preferences")
    if dialog is None:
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
