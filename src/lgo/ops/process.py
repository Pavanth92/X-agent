"""Is a process still running? Used only to tell a crashed owner from a live one."""

from __future__ import annotations

import ctypes
import os
import re
import sys


def pid_alive(pid: int) -> bool:
    """True when running or unknown (so doubt never frees a lock that is in use)."""
    if pid <= 0:
        return True
    if sys.platform == "win32":
        query, still_active, invalid = 0x1000, 259, 87
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.OpenProcess.restype = ctypes.c_void_p
        handle = k.OpenProcess(query, False, pid)
        if not handle:
            return ctypes.get_last_error() != invalid  # 87: no process has this id
        try:
            code = ctypes.c_ulong()
            ok = k.GetExitCodeProcess(ctypes.c_void_p(handle), ctypes.byref(code))
            return not ok or code.value == still_active
        finally:
            k.CloseHandle(ctypes.c_void_p(handle))
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        return True
    return True


def owner_alive(owner: str) -> bool:
    """Owners look like "1234-ab12cd34" or "worker-1234-ab12cd34"."""
    m = re.fullmatch(r"(?:worker-)?(\d+)-[0-9a-f]{8}", owner)
    return pid_alive(int(m.group(1))) if m else True
