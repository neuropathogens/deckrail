"""Bringing a session that lives in another terminal window to the front.

To support another terminal, write a function that takes a tty path such as
/dev/ttys003 and returns True if it focused that window, then add it to
TERMINALS. It must return False, without launching anything, when its terminal
isn't running.
"""
import json
import os
import re
import shlex
import stat
import sys
import time
from enum import Enum

from deckrail.tmux import SOCKET, WINDOWS, run


class FocusResult(Enum):
    NOT_FOUND = 0
    TAB_SELECTED = 1
    WINDOW_FOCUSED = 2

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



ITERM2 = """on run argv
if application "iTerm2" is not running then return "no"
tell application "iTerm2"
repeat with w in (get windows)
repeat with t in tabs of w
repeat with s in sessions of t
if tty of s is (item 1 of argv) then
select s
select t
select w
activate
return "ok"
end if
end repeat
end repeat
end repeat
end tell
return "no"
end run"""


def iterm2(tty):
    return sys.platform == "darwin" and run("osascript", "-e", ITERM2, tty).stdout.strip() == "ok"


def _bus(*args):
    return run("busctl", "--user", "--auto-start=no", "--timeout=1s", *args)


def _konsole_call(service, path, method, *args):
    interface = "Session" if path.startswith("/Sessions/") else "Window"
    reply = _bus("call", service, path, "org.kde.konsole." + interface, method, *args)
    if reply.returncode != 0:
        return None
    try:
        return shlex.split(reply.stdout)
    except ValueError:
        return None


def _int_reply(reply):
    if reply and len(reply) == 2 and reply[0] == "i" and reply[1].isdigit():
        return int(reply[1])
    return None


def _process_tty(pid):
    try:
        return os.readlink("/proc/%d/fd/0" % pid)
    except OSError:
        return None


def _raise_konsole_window(service, window, session):
    # The original Window ID is unusable on native Wayland or after moving
    # the session to a different window.
    if os.environ.get("WAYLAND_DISPLAY") or os.environ.get("XDG_SESSION_TYPE") == "wayland":
        return False
    env = _konsole_call(service, session, "environment")
    if not env or env[0] != "as" or "KONSOLE_DBUS_WINDOW=" + window not in env[2:]:
        return False
    ids = [v.partition("=")[2] for v in env[2:] if v.startswith("WINDOWID=")]
    if len(ids) != 1 or not re.fullmatch(r"[1-9][0-9]*", ids[0]):
        return False
    if run("xdotool", "windowactivate", ids[0]).returncode:
        return False
    for _ in range(5):
        active = run("xdotool", "getactivewindow")
        if active.returncode == 0 and active.stdout.strip() == ids[0]:
            return True
        time.sleep(0.05)
    return False


def konsole(tty):
    if not sys.platform.startswith("linux"):
        return FocusResult.NOT_FOUND
    services = _bus("list", "--acquired", "--no-legend")
    if services.returncode:
        return FocusResult.NOT_FOUND
    for line in services.stdout.splitlines():
        fields = line.split()
        if not fields or not re.fullmatch(r"org\.kde\.konsole(?:-\d+)?", fields[0]):
            continue
        service = fields[0]
        tree = _bus("tree", "--list", service)
        if tree.returncode:
            continue
        paths = tree.stdout.split()
        for session in (p for p in paths if re.fullmatch(r"/Sessions/\d+", p)):
            pid = _int_reply(_konsole_call(service, session, "processId"))
            if not pid or _process_tty(pid) != tty:
                continue
            number = session.rsplit("/", 1)[1]
            for window in (p for p in paths if re.fullmatch(r"/Windows/\d+", p)):
                sessions = _konsole_call(service, window, "sessionList")
                if not sessions or sessions[0] != "as" or number not in sessions[2:]:
                    continue
                # Older Konsole versions only update the current session
                # when its window can receive focus.
                raised = _raise_konsole_window(service, window, session)
                result = _konsole_call(service, window, "setCurrentSession", "i", number)
                if result is None or _int_reply(_konsole_call(service, window, "currentSession")) != int(number):
                    continue
                if raised:
                    return FocusResult.WINDOW_FOCUSED
                return FocusResult.TAB_SELECTED
    return FocusResult.NOT_FOUND


def kitty(tty):
    # A tmux client may have no controlling kitty terminal. Use its explicit socket.
    socket = os.environ.get("KITTY_LISTEN_ON")
    if not socket or not tty:
        return FocusResult.NOT_FOUND
    command = ("kitty", "@", "--to", socket)
    reply = run(*command, "ls")
    if reply.returncode:
        return FocusResult.NOT_FOUND
    try:
        for window in json.loads(reply.stdout):
            for tab in window["tabs"]:
                for pane in tab["windows"]:
                    if _process_tty(pane["pid"]) == tty:
                        result = run(*command, "focus-window", "--match", "id:%d" % pane["id"])
                        if result.returncode == 0:
                            return FocusResult.WINDOW_FOCUSED
                        return FocusResult.NOT_FOUND
    except (ValueError, TypeError, KeyError):
        pass
    return FocusResult.NOT_FOUND


GHOSTTY = """on run argv
if application "Ghostty" is not running then return "no"
tell application "Ghostty"
repeat with t in every terminal
if tty of t is (item 1 of argv) then
focus t
return "ok"
end if
end repeat
end tell
return "no"
end run"""


def ghostty(tty):
    if sys.platform != "darwin" or not tty:
        return FocusResult.NOT_FOUND
    result = run("osascript", "-e", GHOSTTY, tty)
    if result.returncode == 0 and result.stdout.strip() == "ok":
        return FocusResult.WINDOW_FOCUSED
    return FocusResult.NOT_FOUND


TERMINALS = [apple_terminal, iterm2, ghostty, konsole, kitty]


def focus_terminal(tty):
    for terminal in TERMINALS:
        result = terminal(tty)
        if result is True or result is FocusResult.WINDOW_FOCUSED:
            return FocusResult.WINDOW_FOCUSED
        if result is FocusResult.TAB_SELECTED:
            return result
    return FocusResult.NOT_FOUND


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
            for client in attached:
                result = focus_terminal(client)
                if result is not FocusResult.NOT_FOUND:
                    return result
    return FocusResult.NOT_FOUND


def focus(tty):
    result = focus_terminal(tty)
    if result is FocusResult.NOT_FOUND:
        return focus_tmux(tty)
    return result
