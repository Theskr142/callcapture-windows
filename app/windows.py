"""Small Windows integrations used by the desktop controller."""

import ctypes
from ctypes import wintypes
from contextlib import contextmanager
import hashlib
import logging
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
from uuid import UUID


kernel = ctypes.WinDLL("kernel32", use_last_error=True)
user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel.CreateMutexW.argtypes = (wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR)
kernel.CreateMutexW.restype = wintypes.HANDLE
kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
kernel.CloseHandle.restype = wintypes.BOOL
kernel.GetShortPathNameW.argtypes = (wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD)
kernel.GetShortPathNameW.restype = wintypes.DWORD
kernel.CreateFileW.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                               wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE)
kernel.CreateFileW.restype = wintypes.HANDLE
user32.RegisterHotKey.argtypes = (wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT)
user32.UnregisterHotKey.argtypes = (wintypes.HWND, ctypes.c_int)
user32.PostThreadMessageW.argtypes = (wintypes.DWORD, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
user32.GetMessageW.argtypes = (ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT)

APP_ID = "CallCapture.Windows.Recorder"
APP_ICON = Path(__file__).resolve().with_name("CallCapture.ico")
shell = ctypes.OleDLL("shell32")
shell.SetCurrentProcessExplicitAppUserModelID.argtypes = (wintypes.LPCWSTR,)


def set_app_identity():
    """Opt the Python-hosted recorder into its own Windows taskbar group before Tk opens."""
    shell.SetCurrentProcessExplicitAppUserModelID(APP_ID)


class PropertyKey(ctypes.Structure):
    _fields_ = [("format", ctypes.c_byte * 16), ("id", wintypes.DWORD)]


class StringProperty(ctypes.Structure):
    # PROPVARIANT is 24 bytes on x64. Its union starts at byte 8.
    _fields_ = [("type", wintypes.WORD), ("reserved", wintypes.WORD * 3),
                ("value", wintypes.LPWSTR), ("padding", ctypes.c_void_p)]


PROPERTY_STORE_ID = UUID("886D8EEB-8CF2-4446-8D02-CDBA1DBDCF99").bytes_le
PropertyStore = ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))
shell.SHGetPropertyStoreForWindow.argtypes = (wintypes.HWND, ctypes.c_void_p, ctypes.POINTER(PropertyStore))
shell.SHGetPropertyStoreFromParsingName.argtypes = (wintypes.LPCWSTR, ctypes.c_void_p, wintypes.DWORD,
                                                    ctypes.c_void_p, ctypes.POINTER(PropertyStore))
property_key = ctypes.OleDLL("propsys").PSGetPropertyKeyFromName
property_key.argtypes = (wintypes.LPCWSTR, ctypes.POINTER(PropertyKey))


@contextmanager
def _shell_apartment():
    ctypes.OleDLL("ole32").CoInitialize(None)
    try:
        yield
    finally:
        ctypes.windll.ole32.CoUninitialize()


def _write_properties(store, properties):
    # IPropertyStore::SetValue and Commit, and IUnknown::Release.
    vtable = store.contents
    set_value = ctypes.WINFUNCTYPE(ctypes.HRESULT, PropertyStore, ctypes.POINTER(PropertyKey),
                                   ctypes.POINTER(StringProperty))(vtable[6])
    commit = ctypes.WINFUNCTYPE(ctypes.HRESULT, PropertyStore)(vtable[7])
    release = ctypes.WINFUNCTYPE(wintypes.ULONG, PropertyStore)(vtable[2])
    try:
        for name, text in properties.items():
            key = PropertyKey()
            property_key(name, ctypes.byref(key))
            value = StringProperty(type=31, value=text) if text is not None else StringProperty()
            set_value(store, ctypes.byref(key), ctypes.byref(value))
        commit(store)
    finally:
        release(store)


def set_shortcut_identity(link):
    """Associate an existing .lnk with the same taskbar group as the running recorder."""
    with _shell_apartment():
        store = PropertyStore()
        shell.SHGetPropertyStoreFromParsingName(str(link), None, 2, PROPERTY_STORE_ID, ctypes.byref(store))
        _write_properties(store, {"System.AppUserModel.ID": APP_ID})


def _fits_window_property(text):
    # The shell backs these window strings with Win32 atoms (255 UTF-16 code units).
    return len(text.encode("utf-16-le")) <= 510


def _short_shell_path(path):
    short = ctypes.create_unicode_buffer(32768)
    length = kernel.GetShortPathNameW(path, short, len(short))
    return short.value if 0 < length < len(path) else path


def _taskbar_command():
    python = Path(sys.executable).with_name("pythonw.exe")
    argv = [str(python), str(Path(sys.argv[0]).resolve()), *sys.argv[1:]]
    command = subprocess.list2cmdline(argv)
    if _fits_window_property(command):
        return command
    # Installed launchers commonly specify the default home explicitly. Keep custom data and other arguments.
    if argv.count("--home") == 1 and not any(arg.startswith("--home=") for arg in argv):
        index = argv.index("--home")
        default_home = Path(os.environ["LOCALAPPDATA"]) / "CallCapture for Windows"
        if index + 1 < len(argv) and Path(argv[index + 1]) == default_home:
            del argv[index:index + 2]
    command = subprocess.list2cmdline(argv)
    if _fits_window_property(command):
        return command
    command = subprocess.list2cmdline([_short_shell_path(arg) if Path(arg).is_absolute() else arg for arg in argv])
    # Never pin a truncated command that could select a different archive or installation.
    return command if _fits_window_property(command) else None


def set_taskbar_relaunch(hwnd, *, clear=False):
    """Supply the shell's name, artwork and launch command even without an installed shortcut."""
    icon_path = str(APP_ICON)
    if not _fits_window_property(f"{icon_path},0"):
        icon_path = _short_shell_path(icon_path)
    icon_resource = f"{icon_path},0"
    fields = {"System.AppUserModel.RelaunchCommand": _taskbar_command() if not clear else None,
              "System.AppUserModel.RelaunchDisplayNameResource": "CallCapture for Windows",
              "System.AppUserModel.RelaunchIconResource": icon_resource if _fits_window_property(icon_resource) else None,
              "System.AppUserModel.ID": APP_ID}
    with _shell_apartment():
        store = PropertyStore()
        shell.SHGetPropertyStoreForWindow(hwnd, PROPERTY_STORE_ID, ctypes.byref(store))
        _write_properties(store, dict.fromkeys(fields) if clear else fields)


def bind_taskbar_relaunch(window):
    """Set metadata on Tk's outer HWND before display; refresh if Tk replaces the frame."""
    branded = None
    log = logging.getLogger("callcapture")

    def apply(event=None):
        nonlocal branded
        if event is not None and event.widget is not window:
            return
        hwnd = int(window.frame(), 16)
        if hwnd != branded:
            try:
                set_taskbar_relaunch(hwnd)
                branded = hwnd
            except OSError:
                log.exception("Could not set taskbar launch information")

    window.update_idletasks()
    apply()
    binding = window.bind("<Map>", apply, add="+")

    def clear():
        window.unbind("<Map>", binding)
        if branded is not None and branded == int(window.frame(), 16):
            try:
                set_taskbar_relaunch(branded, clear=True)
            except OSError:
                log.exception("Could not clear taskbar launch information")

    return clear


class MonitorInfo(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("monitor", wintypes.RECT), ("work", wintypes.RECT),
                ("flags", wintypes.DWORD), ("name", wintypes.WCHAR * 32)]


class DisplayDevice(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("name", wintypes.WCHAR * 32), ("label", wintypes.WCHAR * 128),
                ("flags", wintypes.DWORD), ("identity", wintypes.WCHAR * 128), ("key", wintypes.WCHAR * 128)]


MonitorCallback = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HMONITOR, wintypes.HDC,
                                    ctypes.POINTER(wintypes.RECT), wintypes.LPARAM)
user32.EnumDisplayMonitors.argtypes = (wintypes.HDC, ctypes.POINTER(wintypes.RECT), MonitorCallback, wintypes.LPARAM)
user32.EnumDisplayDevicesW.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, ctypes.POINTER(DisplayDevice), wintypes.DWORD)
user32.SetThreadDpiAwarenessContext.argtypes = (ctypes.c_void_p,)
user32.SetThreadDpiAwarenessContext.restype = ctypes.c_void_p
user32.MonitorFromWindow.argtypes = (wintypes.HWND, wintypes.DWORD)
user32.MonitorFromWindow.restype = wintypes.HANDLE
user32.GetMonitorInfoW.argtypes = (wintypes.HANDLE, ctypes.POINTER(MonitorInfo))
user32.GetWindowRect.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.RECT))
user32.SetWindowPos.argtypes = (wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
                                ctypes.c_int, ctypes.c_int, wintypes.UINT)
user32.ShowWindow.argtypes = (wintypes.HWND, ctypes.c_int)


def connected_displays():
    """Map monitor interfaces to current coordinates. Windows can reassign DISPLAY numbers."""
    handles = []

    @MonitorCallback
    def collect(handle, dc, rect, data):
        handles.append(handle)
        return True

    user32.EnumDisplayMonitors(None, None, collect, 0)
    displays = {}
    for handle in handles:
        info = MonitorInfo(size=ctypes.sizeof(MonitorInfo))
        if not user32.GetMonitorInfoW(handle, ctypes.byref(info)):
            continue
        device = DisplayDevice(size=ctypes.sizeof(DisplayDevice))
        # EDD_GET_DEVICE_INTERFACE_NAME. Some virtual displays only have a GDI name.
        user32.EnumDisplayDevicesW(info.name, 0, ctypes.byref(device), 1)
        identity = (device.identity or info.name).casefold()
        displays[hashlib.sha256(identity.encode("utf-8")).hexdigest()] = info
    return displays


def display_choices():
    """Use physical resolution for labels only. Tk positions use the original DPI context."""
    choices = {"": "Windows primary display"}
    previous = user32.SetThreadDpiAwarenessContext(-4)  # PER_MONITOR_AWARE_V2
    try:
        for key, info in connected_displays().items():
            rect = info.monitor
            name = info.name.removeprefix("\\\\.\\").capitalize()
            name = name.replace("Display", "Display ")
            size = f"{rect.right - rect.left} × {rect.bottom - rect.top}"
            choices[key] = f"{name}  ·  {size}" + ("  ·  Primary" if info.flags & 1 else "")
    finally:
        if previous:
            user32.SetThreadDpiAwarenessContext(previous)
    return choices


def display_work_area(display=""):
    """Use the primary screen temporarily if a preferred monitor is disconnected."""
    if isinstance(display, str) and display:
        info = connected_displays().get(display)
        if info:
            return info.work
    primary = user32.MonitorFromWindow(None, 1)  # MONITOR_DEFAULTTOPRIMARY
    info = MonitorInfo(size=ctypes.sizeof(MonitorInfo))
    if not primary or not user32.GetMonitorInfoW(primary, ctypes.byref(info)):
        raise ctypes.WinError(ctypes.get_last_error())
    return info.work


def _frame(hwnd):
    frame = wintypes.RECT()
    if not user32.GetWindowRect(hwnd, ctypes.byref(frame)):
        raise ctypes.WinError(ctypes.get_last_error())
    return frame


def _move(hwnd, x, y):
    # SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE. Native coordinates allow negative origins.
    if not user32.SetWindowPos(hwnd, None, x, y, 0, 0, 0x0015):
        raise ctypes.WinError(ctypes.get_last_error())


def dock_panel(hwnd, margin, previous=None, *, work=None):
    """Fit the outer window inside the display work area, including title bar and borders."""
    frame = _frame(hwnd)
    current = (frame.left, frame.top)
    if previous is not None and current != previous:
        return None  # The user dragged the panel. Leave it there until it is reopened.
    if work is None:
        work = display_work_area()
    x = max(work.left, work.right - margin - (frame.right - frame.left))
    y = max(work.top, work.bottom - margin - (frame.bottom - frame.top))
    if (x, y) != current:
        _move(hwnd, x, y)
    return x, y


def show_dialog(window, work):
    """Bring a requested window back on screen without disturbing an existing position there."""
    window.update_idletasks()
    if window.state() == "iconic":
        window.deiconify()
    zoomed = window.state() == "zoomed"
    try:
        hwnd = int(window.frame(), 16)
        frame = _frame(hwnd)
        # Maximized frames extend a few pixels beyond their display. Only restore
        # when we actually need to transfer one to another monitor.
        if zoomed and (work.left <= (frame.left + frame.right) // 2 < work.right
                       and work.top <= (frame.top + frame.bottom) // 2 < work.bottom):
            window.lift()
            return
        if zoomed:
            window.state("normal")
            window.update_idletasks()
            frame = _frame(hwnd)
        inside = (work.left <= frame.left and frame.right <= work.right
                  and work.top <= frame.top and frame.bottom <= work.bottom)
        if window.state() == "withdrawn" or not inside:
            gap_x = work.right - work.left - (frame.right - frame.left)
            gap_y = work.bottom - work.top - (frame.bottom - frame.top)
            if (gap_x < 0 or gap_y < 0) and all(window.resizable()):
                width = max(1, window.winfo_width() + min(0, gap_x))
                height = max(1, window.winfo_height() + min(0, gap_y))
                minimum = window.minsize()
                window.minsize(min(width, minimum[0]), min(height, minimum[1]))
                window.geometry(f"{width}x{height}")
                window.update_idletasks()
            _move(hwnd, work.left + max(0, gap_x // 2), work.top + max(0, gap_y // 2))
        if zoomed:
            window.state("zoomed")
    except OSError:
        logging.getLogger("callcapture").exception("Could not position the window")
    window.deiconify()
    window.lift()


class Instance:
    def __init__(self, home):
        identity = hashlib.sha256(os.path.normcase(str(home.resolve())).encode()).hexdigest()
        self.handle = kernel.CreateMutexW(None, False, "Local\\CallCapture.Windows." + identity)
        if not self.handle:
            raise ctypes.WinError(ctypes.get_last_error())
        self.first = ctypes.get_last_error() != 183

    def close(self):
        kernel.CloseHandle(self.handle)


def known_folder(folder_id):
    locate = shell.SHGetKnownFolderPath
    locate.argtypes = (ctypes.c_void_p, wintypes.DWORD, wintypes.HANDLE, ctypes.POINTER(ctypes.c_void_p))
    pointer = ctypes.c_void_p()
    locate(UUID(folder_id).bytes_le, 0, None, ctypes.byref(pointer))
    try:
        return Path(ctypes.wstring_at(pointer))
    finally:
        ctypes.windll.ole32.CoTaskMemFree(pointer)


def documents():
    # FOLDERID_Documents also follows a user-selected or redirected Documents folder.
    return known_folder("FDD39AD0-238F-46AF-ADB4-6C85480369C7")


def show_in_folder(path):
    """Select one file in Explorer without launching its associated application."""
    parse = shell.SHParseDisplayName
    parse.argtypes = (wintypes.LPCWSTR, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p),
                      wintypes.DWORD, ctypes.c_void_p)
    select = shell.SHOpenFolderAndSelectItems
    select.argtypes = (ctypes.c_void_p, wintypes.UINT, ctypes.c_void_p, wintypes.DWORD)
    with _shell_apartment():
        item = ctypes.c_void_p()
        parse(str(path), None, ctypes.byref(item), 0, None)
        try:
            select(item, 0, None, 0)
        finally:
            ctypes.windll.ole32.CoTaskMemFree(item)


def _startup(home, data=None, operation="query"):
    """Manage only shortcuts whose target, icon and launch arguments belong to this install."""
    directory = known_folder("B97D20BB-F46A-4C97-BA10-5E3608430854")
    link = directory / "CallCapture for Windows.lnk"
    legacy = directory / "CallCapture.lnk"
    if operation != "enable" and not (link.exists() or legacy.exists()):
        return False
    script = r"""
    $ErrorActionPreference='Stop'
    $shell=New-Object -ComObject WScript.Shell
    $target=Join-Path $env:CC_APP 'venv\Scripts\pythonw.exe'
    $icon=(Join-Path $env:CC_APP 'app\CallCapture.ico')+',0'
    $base='"'+(Join-Path $env:CC_APP 'app\main.py')+'" --home "'+$env:CC_APP+'"'
    $found=$false
    foreach ($p in @($env:CC_LINK,$env:CC_LEGACY)) {
        if (!(Test-Path -LiteralPath $p -PathType Leaf)) { continue }
        $s=$shell.CreateShortcut($p)
        if ($s.TargetPath -ne $target -or $s.IconLocation -ne $icon -or
            $s.Arguments -notmatch ('^'+[regex]::Escape($base)+'( --data "[^"]+")?$')) { continue }
        $found=$true
        if ($env:CC_OP -eq 'disable') { Remove-Item -LiteralPath $p }
    }
    if ($found) { Write-Output 'owned' }
    elseif ($env:CC_OP -eq 'enable') {
        $s=$shell.CreateShortcut($env:CC_STAGE)
        $s.TargetPath=$target
        $s.Arguments=$base+' --data "'+$env:CC_DATA+'"'
        $s.WorkingDirectory=$env:CC_APP
        $s.IconLocation=$icon
        $s.Save()
    }
    """
    env = dict(os.environ, CC_APP=str(home), CC_DATA=str(data), CC_LINK=str(link),
               CC_LEGACY=str(legacy), CC_OP=operation)
    with tempfile.TemporaryDirectory(prefix="CallCapture-") as temp:
        stage = Path(temp) / link.name
        env["CC_STAGE"] = str(stage)
        try:
            result = subprocess.run([str(Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"),
                                     "-NoProfile", "-NonInteractive", "-Command", script],
                                    env=env, capture_output=True, check=True, timeout=10,
                                    creationflags=subprocess.CREATE_NO_WINDOW)
            if stage.exists():
                set_shortcut_identity(stage)
                # On Windows rename refuses to overwrite an unrelated shortcut.
                stage.rename(link)
                return True
            return result.stdout.strip() == b"owned"
        except (OSError, subprocess.SubprocessError) as error:
            raise OSError("Unable to manage the sign-in shortcut. Check your Windows Startup folder.") from error


def startup_enabled(home):
    return _startup(home)


def set_startup(home, data, enabled):
    _startup(home, data, "enable" if enabled else "disable")


def delete_when_closed(path):
    # Exclusive delete-on-close refuses a recording still held open by OBS.
    handle = kernel.CreateFileW(str(path), 0x10000, 0, None, 3, 0x04000000, None)
    if handle == ctypes.c_void_p(-1).value:
        error = ctypes.get_last_error()
        if error in (2, 3):
            return True
        if error in (32, 33):
            return False
        raise ctypes.WinError(error)
    if not kernel.CloseHandle(handle):
        raise ctypes.WinError(ctypes.get_last_error())
    return True


def parse_hotkeys(value):
    keys = tuple(s.strip().upper() for s in value.split(","))
    allowed = {f"F{n}" for n in range(1, 25)}
    if len(keys) != 2 or len(set(keys)) != 2 or not set(keys) <= allowed:
        raise ValueError("Choose two different function keys, for example F5,F4.")
    return keys


class Hotkeys:
    """One Win32 message loop owns both registrations or neither."""

    def __init__(self, keys, events):
        self.keys = keys
        self.events = events
        self.ready = threading.Event()
        self.error = ""
        self.thread = threading.Thread(target=self.run, name="CallCapture shortcuts", daemon=True)
        self.thread.start()
        if not self.ready.wait(4):
            raise RuntimeError("Windows did not respond to shortcut registration.")

    def run(self):
        self.thread_id = kernel.GetCurrentThreadId()
        ids = []
        try:
            for ident, key in enumerate(self.keys, 1):
                vk = 0x6F + int(key[1:])
                if not user32.RegisterHotKey(None, ident, 0x4000, vk):
                    self.error = f"{key} is unavailable. The panel buttons still work."
                    return
                ids.append(ident)
            self.ready.set()
            msg = wintypes.MSG()
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                if msg.message == 0x312 and msg.wParam in (1, 2):
                    self.events.put("hotkey-toggle" if msg.wParam == 1 else "hotkey-discard")
        finally:
            for ident in ids:
                user32.UnregisterHotKey(None, ident)
            self.ready.set()

    def close(self):
        if self.thread.is_alive():
            user32.PostThreadMessageW(self.thread_id, 0x12, 0, 0)
            self.thread.join(2)
