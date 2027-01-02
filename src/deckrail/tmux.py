"""The two tmux servers behind deckrail.

`<socket>-ui` holds the layout (sidebar + main pane). `<socket>-s` owns the
sessions. They are separate so the layout can be restarted without touching
any running session.

On Windows, tmux is psmux: a tmux for Windows with the same commands. The places
where it differs are marked with WINDOWS.
"""
import base64
import os
import re
import shlex
import shutil
import subprocess
import sys
import time

SOCKET = os.environ.get("DECKRAIL_SOCKET", "deckrail")
MAIN_SESSION = "main"
SPLIT_SESSION = "main-split"
MIN_SPLIT_PANE_WIDTH = 44
MIN_VERSION = (3, 4)
HERE = os.path.dirname(os.path.abspath(__file__))
WINDOWS = sys.platform == "win32"
# Options kept on a session's window. psmux shares window options between windows,
# so there they go on the window's only pane. Formats read both the same way.
SCOPE = "-p" if WINDOWS else "-w"


def run(*cmd):
    # The limit only guards against a hang. A busy machine can need several
    # seconds just to start tmux, and giving up then would break the launch.
    try:
        return subprocess.run(cmd, capture_output=True, encoding="utf-8", errors="replace", timeout=30,
                              env=clean_env() if WINDOWS else None)
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(cmd, 1, "", "%s did not answer" % cmd[0])
    except OSError as e:
        return subprocess.CompletedProcess(cmd, 1, "", str(e))


def clean_env():
    return {k: v for k, v in os.environ.items() if k not in ("TMUX", "TMUX_PANE", "PSMUX_SESSION", "PSMUX_TARGET_SESSION",
                                                          "PSMUX_SESSION_NAME", "PSMUX_CONFIG_FILE")}


def command(layer):
    """The tmux command line for a layer: "ui" or "s" (sessions)."""
    confs = ["common.conf", {"ui": "ui.conf", "s": "sessions.conf"}[layer]]
    if WINDOWS:
        del confs[0]  # psmux reads only one: load_common() adds the other
    return ["tmux", "-u", "-L", "%s-%s" % (SOCKET, layer)] + [
        a for c in confs for a in ("-f", os.path.join(HERE, c))]


def load_common(layer):
    """Finish setting up a server that was just started."""
    if WINDOWS:  # loading a file drops the key bindings of the one before, so the layer's own goes last
        for path in os.path.join(HERE, "common.conf"), command(layer)[-1]:
            run(*command(layer), "source-file", path)


def program(*args):
    """The last arguments of a tmux command that starts a program in a new pane.

    The program replaces the shell, so the pane's process is the program itself. On
    Windows it can also be a child of that process.
    """
    if not WINDOWS:
        return ["exec " + " ".join(shlex.quote(a) for a in args)]
    if any(c in a for a in args for c in "&|<>;`$()%'\""):
        # psmux would pass these to a shell without quotes. "Program Files (x86)" is enough.
        script = "& " + " ".join("'%s'" % a.replace("'", "''") for a in args) + "; exit $LASTEXITCODE"
        args = "powershell", "-NoProfile", "-EncodedCommand", base64.b64encode(script.encode("utf-16-le")).decode()
    return ["--", *args]


def sessions(*args):
    return run(*command("s"), *args)


def ui(*args):
    return run(*command("ui"), *args)


def parse_client_focus(output):
    """Return whether any attached terminal is focused, or None if unknown."""
    clients = []
    for line in output.splitlines():
        fields = line.split("|", 1)
        if len(fields) != 2:
            return None
        features, flags = (set(field.split(",")) for field in fields)
        if "control-mode" in flags or "attached" not in flags:
            continue
        if "focus" not in features:
            clients.append(None)
        else:
            clients.append("focused" in flags)
    if True in clients:
        return True
    if not clients or None in clients:
        return None
    return False


def client_focused():
    """Read terminal focus for the UI session when tmux can report it."""
    result = ui("list-clients", "-t", "deck", "-F", "#{client_termfeatures}|#{client_flags}")
    return parse_client_focus(result.stdout) if result.returncode == 0 else None


def detach():
    """Close the window deckrail is open in. The sessions keep running."""
    def windows():
        return {line.split(":")[0] for line in ui("list-clients", "-t", "deck").stdout.splitlines()}
    before = windows() if WINDOWS else set()
    for _ in range(10):
        ui("detach-client", "-s", "deck")
        if not WINDOWS:
            return
        time.sleep(0.2)
        if not before & windows():  # psmux 3.4.0 sometimes reports success and does nothing
            return


def parse_version(text):
    m = re.search(r"(\d+)\.(\d+)", text)
    return (int(m[1]), int(m[2])) if m else None


def problem(require_version=False):
    """Why tmux can't be used, or None if it can. Doctor requires a known version."""
    need = "deckrail needs tmux %d.%d or newer" % MIN_VERSION
    if not shutil.which("tmux"):
        hint = {"darwin": "brew install tmux", "win32": "winget install psmux"}.get(
            sys.platform, "install it with your package manager")
        return "%s (%s)." % (need, hint)
    result = run("tmux", "-V")
    text = result.stdout.strip().split("\n")[0]
    version = parse_version(text)
    if require_version and (result.returncode or version is None):
        return "%s, but could not determine the installed version." % need
    if version and version < MIN_VERSION:
        return "%s, but this is %s." % (need, text)
    return None


def copy_command():
    """The system clipboard command, or "" to rely on the terminal (OSC 52)."""
    if shutil.which("pbcopy"):
        return "pbcopy"
    if os.environ.get("WAYLAND_DISPLAY") and shutil.which("wl-copy"):
        return "wl-copy"
    if os.environ.get("DISPLAY") and shutil.which("xclip"):
        return "xclip -selection clipboard -in"
    return ""


def min_split_width(sidebar_width):
    """Minimum terminal columns required for sidebar + two side-by-side session panes."""
    return int(sidebar_width) + 2 * MIN_SPLIT_PANE_WIDTH + 2


def target_session(split_open, last_pane):
    """Session name to switch when choosing a row: the last-used side-by-side pane."""
    return SPLIT_SESSION if split_open and str(last_pane) == "2" else MAIN_SESSION


def split_pane_id():
    """UI pane id of the open split view when that pane still exists, else "".

    When `@split_pane` points to a pane that is gone, removes the stale option
    and any leftover grouped `main-split` session handle.
    """
    if WINDOWS:
        return ""
    pane_id = ui("show", "-v", "-t", "deck", "@split_pane").stdout.strip()
    if not pane_id:
        return ""
    panes = ui("list-panes", "-t", "deck", "-F", "#{pane_id}").stdout.splitlines()
    if pane_id in panes:
        return pane_id
    cleanup_split()
    return ""


def cleanup_split():
    """Remove any leftover grouped split session handle without ending session windows."""
    if not WINDOWS:
        sessions("kill-session", "-t", SPLIT_SESSION)
    ui("set", "-u", "-t", "deck", "@split_pane")
    ui("set", "-t", "deck", "@last_session_pane", "1")


def split_window_id():
    """Window id currently shown in the grouped secondary view, or "" when closed."""
    if WINDOWS or sessions("has-session", "-t", SPLIT_SESSION).returncode:
        return ""
    return sessions("display", "-p", "-t", SPLIT_SESSION, "#{window_id}").stdout.strip()
