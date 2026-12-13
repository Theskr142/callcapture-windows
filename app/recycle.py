"""Recycle one local Windows file, retaining a safety link until restore is verified."""

import ctypes as c
from ctypes import wintypes as w
import os
from pathlib import Path
import struct
from uuid import UUID, uuid4

from windows import _shell_apartment, kernel


INTERFACE = c.POINTER(c.POINTER(c.c_void_p))
FILE_OPERATION = UUID("3AD05575-8857-4850-9277-11B85BDB8E09").bytes_le
I_FILE_OPERATION = UUID("947AAB5F-0A5C-4C13-B4D6-4BF7836FC9F8").bytes_le
I_SHELL_ITEM = UUID("43826D1E-E718-42EE-BC55-A1E261C37BFE").bytes_le


def _shell_recycle(path):
    """IFileOperation on a private STA thread. Never fall back to DeleteFile."""
    create = c.OleDLL("ole32").CoCreateInstance
    create.argtypes = (c.c_void_p, c.c_void_p, w.DWORD, c.c_void_p, c.POINTER(INTERFACE))
    item = c.OleDLL("shell32").SHCreateItemFromParsingName
    item.argtypes = (w.LPCWSTR, c.c_void_p, c.c_void_p, c.POINTER(INTERFACE))
    operation, source = INTERFACE(), INTERFACE()

    def invoke(slot, *types):
        return c.WINFUNCTYPE(c.HRESULT, INTERFACE, *types)(operation.contents[slot])

    with _shell_apartment():
        try:
            create(FILE_OPERATION, None, 1, I_FILE_OPERATION, c.byref(operation))
            item(str(path), None, I_SHELL_ITEM, c.byref(source))
            # RECYCLEONDELETE, EARLYFAILURE, NO_CONNECTED_ELEMENTS, ALLOWUNDO,
            # SILENT, NOCONFIRMATION and NOERRORUI. Only this one file is queued.
            invoke(5, w.DWORD)(operation, 0x80000 | 0x100000 | 0x2000 | 0x40 | 0x414)
            invoke(18, INTERFACE, c.c_void_p)(operation, source, None)
            invoke(21)(operation)
            aborted = w.BOOL()
            invoke(22, c.POINTER(w.BOOL))(operation, c.byref(aborted))
            if aborted:
                raise OSError("Windows declined the move to the Recycle Bin.")
        finally:
            for obj in (source, operation):
                if obj:
                    c.WINFUNCTYPE(w.ULONG, INTERFACE)(obj.contents[2])(obj)


def _links(path):
    """List names for our file only, without reading any other Bin entries."""
    first = kernel.FindFirstFileNameW
    first.argtypes = (w.LPCWSTR, w.DWORD, c.POINTER(w.DWORD), w.LPWSTR)
    first.restype = w.HANDLE
    following = kernel.FindNextFileNameW
    following.argtypes = (w.HANDLE, c.POINTER(w.DWORD), w.LPWSTR)
    kernel.FindClose.argtypes = (w.HANDLE,)
    name = c.create_unicode_buffer(32768)
    length = w.DWORD(len(name))
    handle = first(str(path), 0, c.byref(length), name)
    if handle == w.HANDLE(-1).value:
        raise c.WinError(c.get_last_error())
    try:
        result = []
        while True:
            result.append(Path(path.drive + name.value))
            length.value = len(name)
            if not following(handle, c.byref(length), name):
                if c.get_last_error() != 38:  # ERROR_HANDLE_EOF
                    raise c.WinError(c.get_last_error())
                return result
    finally:
        kernel.FindClose(handle)


def _confirmed(safety, original):
    # The shell can report success even if the Bin is disabled or full. Require
    # both the same NTFS file in the Bin and its restore record for this path.
    for entry in _links(safety):
        if (len(entry.parts) != 4 or entry.parts[1].casefold() != "$recycle.bin"
                or not entry.name.startswith("$R") or not entry.samefile(safety)):
            continue
        with entry.with_name("$I" + entry.name[2:]).open("rb") as stream:
            data = stream.read(65564)
        if len(data) >= 28:
            version, size = struct.unpack_from("<QQ", data)
            if version in (1, 2) and size == safety.stat().st_size:
                name = data[28 if version == 2 else 24:].decode("utf-16-le").split("\0", 1)[0]
                return Path(name) == original
    return False


def recycle(path, expected):
    """Refuse unsupported volumes. Even an unexpected shell purge keeps our copy."""
    if kernel.GetDriveTypeW(str(path.anchor)) != 3 or len(path.drive) != 2:
        raise OSError("Cleanup requires a local fixed drive with a Windows Recycle Bin.")
    safety = path.with_name(".callcapture-" + uuid4().hex + ".hold")
    os.link(path, safety)  # same data, no duplication, fails on unsupported volumes
    try:
        status = safety.lstat()
        if (status.st_nlink != 2 or not safety.samefile(path)
                or (status.st_dev, status.st_ino, status.st_size, status.st_mtime_ns) != expected
                or set(_links(safety)) != {path, safety}):
            raise OSError("The selected file changed or hard link checks are unavailable.")
        _shell_recycle(path)
        if path.exists() or not _confirmed(safety, path):
            raise OSError("Windows did not confirm a recoverable Recycle Bin entry.")
    except BaseException:
        # Windows rename never replaces an existing file. In an unexpected
        # collision retain the .hold file rather than destroying either copy.
        if path.exists() and safety.samefile(path):
            safety.unlink()
        else:
            safety.rename(path)
        raise
    safety.unlink()  # only the extra, verified link created here
