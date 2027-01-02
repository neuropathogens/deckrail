"""Open a session folder without blocking the sidebar."""
import os
import shutil
import subprocess
import sys
import threading


def command(folder, custom=(), platform=None):
    if custom:
        return [*custom, folder]
    platform = platform or sys.platform
    opener = {"darwin": "open", "win32": "explorer"}.get(platform, "xdg-open")
    return [opener, folder]


def launch(folder, custom, report):
    if not isinstance(folder, str) or not folder:
        return report("Folder unknown")
    if not os.path.isdir(folder):
        return report("No such folder")

    def open_in_background():
        args = command(folder, custom)
        executable = shutil.which(args[0])
        if not executable:
            return report("Folder opener not found: " + args[0])
        try:
            proc = subprocess.Popen([executable, *args[1:]], stdin=subprocess.DEVNULL,
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            try:
                if proc.wait(timeout=10):
                    report("Could not open folder")
            except subprocess.TimeoutExpired:
                pass  # Editors can stay open after accepting the folder.
        except OSError:
            report("Could not open folder")

    threading.Thread(target=open_in_background, daemon=True).start()
