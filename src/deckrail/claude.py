"""Everything deckrail knows about Claude Code.

Claude Code writes one JSON file per running process to ~/.claude/sessions.
That format is internal and undocumented, so every field is optional here and
unreadable files are skipped.
"""
import glob
import json
import operator
import os
import shutil

from deckrail import tmux, windows
from deckrail.tmux import WINDOWS, program, run

SEP = "|#|"
WINDOW_FORMAT = SEP.join(["#{window_id}", "#{window_active}", "#{pane_pid}", "#{pane_dead}",
                          "#{@kind}", "#{@job}", "#{@star}", "#{@section}", "#{@mark}", "#{@note}", "#{@unread}",
                          "#{@label}"])

WORKING = {"busy"}
NEEDS_YOU = {"waiting", "blocked"}

# Set by Claude Code for its own child processes. If deckrail is started from
# inside a session these would leak into every new one. User settings such as
# CLAUDE_CONFIG_DIR or CLAUDE_CODE_USE_BEDROCK must be left alone.
IDENTITY_VARS = ("CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT", "CLAUDE_CODE_SESSION_ID",
                 "CLAUDE_CODE_CHILD_SESSION", "CLAUDE_CODE_SSE_PORT", "CLAUDE_CODE_EXECPATH",
                 "CLAUDE_CODE_MESSAGING_SOCKET", "CLAUDE_CODE_MESSAGING_TOKEN",
                 "CLAUDE_CODE_SESSION_ATTENDED", "CLAUDE_CODE_STARTER_READS_FOLDER_SETTINGS",
                 "CLAUDE_CODE_CHILD_NOTES_DIR", "CLAUDE_PID", "CLAUDE_EFFORT", "AI_AGENT")


def executable():
    return (os.environ.get("DECKRAIL_CLAUDE") or shutil.which("claude")
            or os.path.expanduser("~/.local/bin/claude" + (".exe" if WINDOWS else "")))


def command(settings, *args, **options):
    """The tmux arguments that start a session. The options (model, permissions) are for this session only."""
    return program(executable(), *settings.claude_args(**options), *args)


def config_dir():
    return os.environ.get("CLAUDE_CONFIG_DIR") or os.path.expanduser("~/.claude")


class Processes:
    """Checks that a session file belongs to a live Claude process, once per process."""

    def __init__(self):
        self.seen = {}

    def tty(self, s):
        """The process's tty, "" if it has none, or None if it isn't Claude."""
        key = (s["pid"], s.get("startedAt"))
        if WINDOWS:  # no ttys, and a number is Claude's only if its process is older than the session
            born = windows.created(s["pid"])
            return None if born is None or born > (key[1] or born) + 60000 else ""
        if key not in self.seen:
            out = run("ps", "-o", "tty=,command=", "-p", str(s["pid"])).stdout.split(None, 1)
            is_claude = len(out) == 2 and "claude" in out[1]
            self.seen[key] = out[0].strip("?") if is_claude else None
        return self.seen[key]


def live_sessions(processes):
    """{pid: session} for every running Claude Code process."""
    found = {}
    for path in glob.glob(os.path.join(glob.escape(config_dir()), "sessions", "*.json")):
        try:
            with open(path, encoding="utf-8") as f:
                s = json.load(f)
            if WINDOWS:
                if windows.created(operator.index(s["pid"])) is None:
                    continue
            else:
                os.kill(s["pid"], 0)
        except (OSError, ValueError, KeyError, TypeError, OverflowError):
            continue
        if s.get("nameSource") == "derived":
            s["name"] = "New session"  # a placeholder like "myfolder-50"
        s["tty"] = processes.tty(s)
        if s["tty"] is not None:
            found[s["pid"]] = s
    return found


def in_pane(pid, sessions):
    """The pid of the session running in a pane, given the pane's own process."""
    if WINDOWS and pid not in sessions:  # claude.cmd starts Claude as a child
        return windows.descendant(pid, sessions, windows.parents())
    return pid


def discover(processes):
    """Return (windows, extra) for tmux windows and eligible unattached live sessions."""
    found = live_sessions(processes)
    attached, jobs = [], set()
    for line in tmux.sessions("list-windows", "-t", "main", "-F", WINDOW_FORMAT).stdout.splitlines():
        p = line.split(SEP, 11)
        if len(p) != 12:
            continue
        win, active, pid, dead, kind, job, star, section, mark, encoded, unread, label = p
        # Hex keeps user text out of the separator-delimited window format.
        try:
            note = bytes.fromhex(encoded).decode("utf-8")
        except ValueError:
            note = ""
        s = found.pop(in_pane(int(pid), found), None) if pid.isdigit() else None
        if job:
            jobs.add(job)
            s = next((x for x in found.values() if x.get("sessionId", "").startswith(job)), None)
        default = {"shell": "shell", "resume": "Resume a session"}.get(kind, "New session")
        attached.append(dict(
            win=win, active=active == "1", dead=dead == "1", kind=kind,
            job=job, star=star == "1", custom=section, mark=mark, note=note, unread=unread,
            name=label or (s or {}).get("name") or default, session=s))
    extra = []
    for s in sorted(found.values(), key=lambda s: s.get("startedAt", 0)):
        job = s.get("sessionId", "")[:8]
        name = s.get("name") or "Unnamed session"
        if s.get("kind") == "interactive":
            if s.get("entrypoint") == "cli" and s["tty"]:
                extra.append(dict(section="Other windows", name=name, session=s, tty=s["tty"]))
        elif job not in jobs:
            extra.append(dict(section="Background", name=name, session=s, job=job))
    return attached, extra
