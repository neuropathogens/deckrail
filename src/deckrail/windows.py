"""What deckrail needs from Windows: processes, straight from kernel32, and notifications."""
import ctypes
import ntpath
import os
import re
import subprocess
import threading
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

CREATE_NO_WINDOW = 0x08000000
NOT_IN_XML = re.compile("[^\t\n\r\x20-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]")
# Windows only shows notifications from a sender it knows. A name of our own would have
# to be registered first, so this is the id that Windows PowerShell has on every PC.
SENDER = r"{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe"
TOAST = r"""
[void][Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime]
[void][Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom, ContentType = WindowsRuntime]
$xml = [Windows.Data.Xml.Dom.XmlDocument]::new()
$xml.LoadXml('<toast><visual><binding template=''ToastGeneric''><text/><text/></binding></visual></toast>')
$lines = $xml.GetElementsByTagName('text')
[void]$lines.Item(0).AppendChild($xml.CreateTextNode($env:DECKRAIL_TITLE))
[void]$lines.Item(1).AppendChild($xml.CreateTextNode($env:DECKRAIL_TEXT))
$toast = [Windows.UI.Notifications.ToastNotification]::new($xml)
[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('%s').Show($toast)
""" % SENDER
one_toast = threading.Lock()

def toast(title, text):
    """Show a notification with the PowerShell 5.1 that is part of Windows. Version 7 can't do it.

    The script is always the same. The words are only data: they travel in the environment
    and become text nodes, so nothing in them can run.
    """
    shell = ntpath.join(os.environ.get("SystemRoot", r"C:\Windows"), r"System32\WindowsPowerShell\v1.0\powershell.exe")
    words = {"DECKRAIL_TITLE": NOT_IN_XML.sub("", title), "DECKRAIL_TEXT": NOT_IN_XML.sub("", text)}
    try:
        with one_toast:  # several sessions can finish at once, and each PowerShell takes a while
            subprocess.run([shell, "-NoProfile", "-NonInteractive", "-Command", TOAST], env={**os.environ, **words},
                           stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           creationflags=CREATE_NO_WINDOW, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        pass
