"""Bringing a session that lives in another terminal window to the front.

To support another terminal, write a function that takes a tty path such as
/dev/ttys003 and returns True if it focused that window, then add it to
TERMINALS. It must return False, without launching anything, when its terminal
isn't running.
"""
import os
import stat
import sys

from deckrail.tmux import SOCKET, WINDOWS, run

APPLE_TERMINAL = '''on run argv
if application "Terminal" is not running then return "no"
tell application "Terminal"
repeat with w in windows
repeat with t in tabs of w
if tty of t is (item 1 of argv) then
set selected of t to true
set index of w to 1
activate
return "ok"
end if
end repeat
end repeat
end tell
return "no"
end run'''


def apple_terminal(tty):
    return sys.platform == "darwin" and run("osascript", "-e", APPLE_TERMINAL, tty).stdout.strip() == "ok"


TERMINALS = [apple_terminal]


def focus_terminal(tty):
    return any(f(tty) for f in TERMINALS)


def external_sockets():
    """Existing Unix sockets in tmux's socket directory, plus the inherited socket."""
    if WINDOWS:
        return
    directory = os.path.join(os.environ.get("TMUX_TMPDIR", "/tmp"), "tmux-%d" % os.getuid())
    try:
        paths = [os.path.join(directory, name) for name in sorted(os.listdir(directory))]
    except OSError:
        paths = []
    inherited = os.environ.get("TMUX", "").rsplit(",", 2)
    if len(inherited) == 3 and os.path.isabs(inherited[0]):
        paths.append(inherited[0])

    own = {os.path.realpath(os.path.join(directory, SOCKET + suffix)) for suffix in ("-ui", "-s")}
    seen = set()
    for path in paths:
        path = os.path.realpath(path)
        if path in own or path in seen:
            continue
        seen.add(path)
        try:
            info = os.stat(path)
        except OSError:
            continue
        if stat.S_ISSOCK(info.st_mode) and info.st_uid == os.getuid():
            yield path


def focus_tmux(tty):
    """Select the matching pane only when its session has an attached client."""
    for socket in external_sockets():
        # -N means never start a server, even if the socket goes away mid-command.
        command = ("tmux", "-N", "-S", socket)
        panes = run(*command, "list-panes", "-a", "-F",
                    "#{pane_tty}\t#{session_id}\t#{window_id}\t#{pane_id}")
        if panes.returncode:
            continue
        for line in panes.stdout.splitlines():
            fields = line.split("\t")
            if len(fields) != 4 or fields[0] != tty:
                continue
            _, session, window, pane = fields
            clients = run(*command, "list-clients", "-t", session, "-F", "#{client_tty}")
            attached = [c for c in clients.stdout.splitlines() if c]
            if clients.returncode or not attached:
                continue
            if run(*command, "select-window", "-t", session + ":" + window).returncode:
                continue
            if run(*command, "select-pane", "-t", pane).returncode:
                continue
            if any(focus_terminal(client) for client in attached):
                return True
    return False


def focus(tty):
    return focus_terminal(tty) or focus_tmux(tty)
