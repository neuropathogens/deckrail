"""Copy text using the desktop clipboard helper."""
import shlex
import shutil
import subprocess
import sys

from deckrail import tmux


def copy(text):
    """Return whether the clipboard helper accepted the text."""
    if sys.platform == "win32":
        program = shutil.which("clip.exe")
        args = [program] if program else []
        data = b"\xff\xfe" + text.encode("utf-16le")
    else:
        args = shlex.split(tmux.copy_command())
        data = text.encode("utf-8")
    if not args:
        return False
    try:
        result = subprocess.run(args, input=data, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, timeout=5)
        return result.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False
