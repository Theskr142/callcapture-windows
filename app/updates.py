"""User-initiated version checks. Setup handles all installation changes."""

from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPException
import json
import re
from urllib.request import Request, urlopen
import webbrowser


REPO = "Theskr142/callcapture-windows"
LATEST = f"https://api.github.com/repos/{REPO}/releases/latest"


def version_parts(version):
    if not isinstance(version, str) or not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version):
        raise ValueError("Unrecognized CallCapture release version.")
    return tuple(int(part) for part in version.split("."))


def latest_version():
    request = Request(LATEST, headers={"Accept": "application/vnd.github+json", "User-Agent": "CallCapture"})
    with urlopen(request, timeout=10) as response:
        data = json.loads(response.read(1024 * 1024))
    if not isinstance(data, dict) or data.get("draft") or data.get("prerelease"):
        raise ValueError("GitHub did not return a published release.")
    tag = data.get("tag_name")
    if not isinstance(tag, str) or not tag.startswith("v"):
        raise ValueError("Missing CallCapture release tag.")
    version_parts(tag[1:])
    return tag[1:]


def check_for_updates(parent, current_version):
    """Check only when requested. All Tk work runs on the panel's UI thread."""
    from tkinter import messagebox

    if getattr(parent, "_checking_callcapture", False):
        return
    parent._checking_callcapture = True
    pool = ThreadPoolExecutor(max_workers=1)
    result = pool.submit(latest_version)
    pool.shutdown(wait=False)

    def show():
        if not result.done():
            parent.after(150, show)
            return
        parent._checking_callcapture = False
        title = "CallCapture updates"
        try:
            latest = result.result()
            newer = version_parts(latest) > version_parts(current_version)
        except (OSError, ValueError, HTTPException) as error:
            messagebox.showerror(title, f"Could not check GitHub. Try again later.\n\n{error}", parent=parent)
            return
        if not newer:
            messagebox.showinfo(title, f"CallCapture {current_version} is up to date.", parent=parent)
            return
        if messagebox.askyesno(title, f"CallCapture {latest} is available. You have {current_version}.\n\n"
                              "Open the release page? Verify and extract the ZIP, quit CallCapture, "
                              "then run Setup.cmd to update.", parent=parent):
            webbrowser.open(f"https://github.com/{REPO}/releases/tag/v{latest}")

    parent.after(150, show)
