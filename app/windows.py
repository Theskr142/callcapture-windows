"""Small Windows integrations used by the desktop controller."""

import ctypes
from ctypes import wintypes
import hashlib
import os
from pathlib import Path
import threading
from uuid import UUID


kernel = ctypes.WinDLL("kernel32", use_last_error=True)
user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel.CreateMutexW.argtypes = (wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR)
kernel.CreateMutexW.restype = wintypes.HANDLE
kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
kernel.CloseHandle.restype = wintypes.BOOL
kernel.CreateFileW.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                               wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE)
kernel.CreateFileW.restype = wintypes.HANDLE
user32.RegisterHotKey.argtypes = (wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT)
user32.UnregisterHotKey.argtypes = (wintypes.HWND, ctypes.c_int)
user32.PostThreadMessageW.argtypes = (wintypes.DWORD, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
user32.GetMessageW.argtypes = (ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT)


class MonitorInfo(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("monitor", wintypes.RECT), ("work", wintypes.RECT),
                ("flags", wintypes.DWORD)]


user32.MonitorFromWindow.argtypes = (wintypes.HWND, wintypes.DWORD)
user32.MonitorFromWindow.restype = wintypes.HANDLE
user32.GetMonitorInfoW.argtypes = (wintypes.HANDLE, ctypes.POINTER(MonitorInfo))
user32.GetWindowRect.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.RECT))
user32.SetWindowPos.argtypes = (wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
                                ctypes.c_int, ctypes.c_int, wintypes.UINT)
user32.ShowWindow.argtypes = (wintypes.HWND, ctypes.c_int)


def dock_panel(hwnd, margin, previous=None):
    """Place the outer window inside the primary work area, including title bar and borders."""
    frame = wintypes.RECT()
    if not user32.GetWindowRect(hwnd, ctypes.byref(frame)):
        raise ctypes.WinError(ctypes.get_last_error())
    current = (frame.left, frame.top)
    if previous is not None and current != previous:
        return None  # The user dragged the panel. Leave it there until it is reopened.
    primary = user32.MonitorFromWindow(None, 1)  # MONITOR_DEFAULTTOPRIMARY
    info = MonitorInfo(size=ctypes.sizeof(MonitorInfo))
    if not primary or not user32.GetMonitorInfoW(primary, ctypes.byref(info)):
        raise ctypes.WinError(ctypes.get_last_error())
    x = max(info.work.left, info.work.right - margin - (frame.right - frame.left))
    y = max(info.work.top, info.work.bottom - margin - (frame.bottom - frame.top))
    if (x, y) != current:
        # SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE
        if not user32.SetWindowPos(hwnd, None, x, y, 0, 0, 0x0015):
            raise ctypes.WinError(ctypes.get_last_error())
    return x, y


class Instance:
    def __init__(self, home):
        identity = hashlib.sha256(os.path.normcase(str(home.resolve())).encode()).hexdigest()
        self.handle = kernel.CreateMutexW(None, False, "Local\\CallCapture.Windows." + identity)
        if not self.handle:
            raise ctypes.WinError(ctypes.get_last_error())
        self.first = ctypes.get_last_error() != 183

    def close(self):
        kernel.CloseHandle(self.handle)


def documents():
    # FOLDERID_Documents also follows a user-selected or redirected Documents folder.
    shell = ctypes.OleDLL("shell32")
    locate = shell.SHGetKnownFolderPath
    locate.argtypes = (ctypes.c_void_p, wintypes.DWORD, wintypes.HANDLE, ctypes.POINTER(ctypes.c_void_p))
    pointer = ctypes.c_void_p()
    locate(UUID("FDD39AD0-238F-46AF-ADB4-6C85480369C7").bytes_le, 0, None, ctypes.byref(pointer))
    try:
        return Path(ctypes.wstring_at(pointer))
    finally:
        ctypes.windll.ole32.CoTaskMemFree(pointer)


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
                    self.events.put("toggle" if msg.wParam == 1 else "discard")
        finally:
            for ident in ids:
                user32.UnregisterHotKey(None, ident)
            self.ready.set()

    def close(self):
        if self.thread.is_alive():
            user32.PostThreadMessageW(self.thread_id, 0x12, 0, 0)
            self.thread.join(2)
