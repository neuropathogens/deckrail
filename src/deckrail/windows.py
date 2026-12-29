"""What deckrail needs to know about processes on Windows, straight from kernel32."""
import ctypes
from ctypes import wintypes

STILL_ACTIVE = 259
QUERY_LIMITED_INFORMATION = 0x1000
SNAPSHOT_PROCESSES = 2
EPOCH = 11644473600000  # ms between 1601, where Windows starts counting, and 1970


class ProcessEntry(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("usage", wintypes.DWORD), ("pid", wintypes.DWORD),
                ("heap", ctypes.c_size_t), ("module", wintypes.DWORD), ("threads", wintypes.DWORD),
                ("parent", wintypes.DWORD), ("priority", wintypes.LONG), ("flags", wintypes.DWORD),
                ("exe", wintypes.WCHAR * 260)]


def kernel32():
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.OpenProcess.restype = k.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    k.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    k.Process32FirstW.argtypes = k.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(ProcessEntry)]
    k.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    k.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
    k.CloseHandle.argtypes = [wintypes.HANDLE]
    return k


def created(pid):
    """When a running process started, in ms since 1970, or None if it isn't running.

    os.kill(pid, 0) can't be used here: on Windows signal 0 is Ctrl+C.
    """
    k = kernel32()
    process = k.OpenProcess(QUERY_LIMITED_INFORMATION, False, pid)
    if not process:
        return None
    try:
        code, times = wintypes.DWORD(), [wintypes.FILETIME() for _ in range(4)]
        if not k.GetExitCodeProcess(process, ctypes.byref(code)) or code.value != STILL_ACTIVE:
            return None
        if not k.GetProcessTimes(process, *map(ctypes.byref, times)):
            return None
        return ((times[0].dwHighDateTime << 32) + times[0].dwLowDateTime) // 10000 - EPOCH
    finally:
        k.CloseHandle(process)


def parents():
    """{pid: parent pid} for every process."""
    k = kernel32()
    snapshot = k.CreateToolhelp32Snapshot(SNAPSHOT_PROCESSES, 0)
    if snapshot in (None, ctypes.c_void_p(-1).value):
        return {}
    found, entry = {}, ProcessEntry(size=ctypes.sizeof(ProcessEntry))
    try:
        more = k.Process32FirstW(snapshot, ctypes.byref(entry))
        while more:
            found[entry.pid] = entry.parent
            more = k.Process32NextW(snapshot, ctypes.byref(entry))
    finally:
        k.CloseHandle(snapshot)
    return found


def descendant(pid, candidates, parent):
    """The candidate nearest below pid in the process tree, or None."""
    best = None
    for candidate in candidates:
        at, depth, seen = candidate, 0, set()
        while at != pid and at in parent and at not in seen:
            seen.add(at)
            at, depth = parent[at], depth + 1
        if at == pid and (best is None or depth < best[0]):
            best = depth, candidate
    return best and best[1]
