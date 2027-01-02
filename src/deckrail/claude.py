"""Everything deckrail knows about Claude Code.

Claude Code writes one JSON file per running process to ~/.claude/sessions.
That format is internal and undocumented, so every field is optional here and
unreadable files are skipped.
"""
from datetime import datetime
import glob
import json
import operator
import os
import re
import shutil
import signal
import tempfile
import time

from deckrail import tmux, windows
from deckrail.tmux import WINDOWS, program, run

SEP = "|#|"
WINDOW_FORMAT = SEP.join(["#{window_id}", "#{window_active}", "#{pane_pid}", "#{pane_dead}",
                          "#{@kind}", "#{@job}", "#{@star}", "#{@section}", "#{@mark}", "#{@note}",
                          "#{@carried}", "#{@label}"])

WORKING = {"busy"}
NEEDS_YOU = {"waiting", "blocked"}
# A process starts a few seconds before its session. This many ms after it is still taken for an inexact
# clock. More would be wrong: Windows can give the number of an ended process away within a minute.
START_MARGIN = 5000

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
            return None if born is None or born > (key[1] or born) + START_MARGIN else ""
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


def started(pid):
    """When a running process started, in ms since 1970, or None if that can't be told."""
    if WINDOWS:
        return windows.created(pid)
    # The elapsed time is [[days-]hours:]minutes:seconds in every language, unlike the start time.
    age = re.fullmatch(r"(?:(?:(\d+)-)?(\d+):)?(\d+):(\d+)", run("ps", "-o", "etime=", "-p", str(pid)).stdout.strip())
    if not age:
        return None
    days, hours, minutes, seconds = (int(n or 0) for n in age.groups())
    return (time.time() - ((days * 24 + hours) * 60 + minutes) * 60 - seconds) * 1000


def same_process(s):
    """Whether a session's process is surely the one that wrote its file. Process ids are reused."""
    pid, since = s.get("pid"), s.get("startedAt")
    if type(pid) is not int or pid < 2 or type(since) not in (int, float):
        return False
    born = started(pid)
    return born is not None and born <= since + START_MARGIN


def end(s):
    """Ask a session's process to end, never by force. Call same_process() right before."""
    if WINDOWS:  # os.kill would end it by force there
        return False
    try:
        os.kill(s["pid"], signal.SIGTERM)
    except OSError:
        return False
    return True


def ended(s):
    """Whether a session's process is gone. In doubt it isn't: a conversation must never run twice."""
    if WINDOWS:
        return Processes().tty(s) is None
    try:
        os.kill(s["pid"], 0)
    except OSError:  # no such process, or the number now belongs to someone else's
        return True
    program = run("ps", "-o", "command=", "-p", str(s["pid"])).stdout.strip()
    return bool(program) and "claude" not in program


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
        win, active, pid, dead, kind, job, star, section, mark, encoded, carried, label = p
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
            job=job, star=star == "1", custom=section, mark=mark, note=note, label=label,
            name=label or carried or (s or {}).get("name") or default, session=s))
    extra = []
    for s in sorted(found.values(), key=lambda s: s.get("startedAt", 0)):
        job = s.get("sessionId", "")[:8]
        name = s.get("name") or "Unnamed session"
        if s.get("kind") == "interactive":
            if s.get("entrypoint") == "cli" and (s["tty"] or WINDOWS):  # nothing has a tty there
                extra.append(dict(section="Other windows", name=name, session=s, tty=s["tty"]))
        elif job not in jobs:
            extra.append(dict(section="Background", name=name, session=s, job=job))
    return attached, extra


def find_conversation(session_id):
    """Return the .jsonl path for session_id under config_dir()/projects, or None."""
    if not isinstance(session_id, str) or not session_id or "\0" in session_id:
        return None
    if os.path.basename(session_id) != session_id or session_id in (".", ".."):
        return None
    projects_dir = os.path.join(config_dir(), "projects")
    try:
        entries = list(os.scandir(projects_dir))
    except OSError:
        return None
    filename = session_id + ".jsonl"
    for entry in entries:
        try:
            if not entry.is_dir():
                continue
        except OSError:
            continue
        candidate = os.path.join(entry.path, filename)
        if os.path.isfile(candidate):
            return candidate
    return None


_HIDDEN_USER_TAG_RE = re.compile(
    r"^\s*<(?:system-reminder|task-notification|local-command-caveat|local-command-stdout|bash-stdout)(?:\s[^>]*)?>"
)
_COMMAND_MESSAGE_TAG_RE = re.compile(
    r"^\s*<command-message(?:\s[^>]*)?>.*?</command-message>\s*",
    re.DOTALL,
)
_USER_COMMAND_TAG_RE = re.compile(
    r"^\s*<(command-name|bash-input)(?:\s[^>]*)?>(.*?)</\1>",
    re.DOTALL,
)


def _clean_user_text(text):
    """Filter out Claude Code internal or output tags from a user text block."""
    if _HIDDEN_USER_TAG_RE.match(text):
        return None
    stripped = _COMMAND_MESSAGE_TAG_RE.sub("", text, count=1)
    if stripped != text:
        text = stripped
        if not text.strip():
            return None
    m = _USER_COMMAND_TAG_RE.match(text)
    if m:
        cmd = m.group(2).strip()
        return cmd or None
    return text


def _parse_blocks(content, role="user"):
    def keep_text(text):
        if not isinstance(text, str) or not text.strip():
            return None
        if role == "user":
            text = _clean_user_text(text)
            if not text or not text.strip():
                return None
        return text

    if isinstance(content, str):
        text = keep_text(content)
        return [("text", text)] if text else []
    if not isinstance(content, list):
        return []
    blocks = []
    for item in content:
        if not isinstance(item, dict):
            continue
        btype = item.get("type")
        if btype == "text":
            text = keep_text(item.get("text"))
            if text:
                blocks.append(("text", text))
        elif btype == "tool_use":
            name = item.get("name")
            if isinstance(name, str) and name.strip():
                blocks.append(("tool", " ".join(name.split())))
    return blocks


def read_conversation(path):
    """Read a Claude Code .jsonl conversation file, skipping unexpected or broken lines.

    Returns (metadata, turns) or None if the file cannot be read.
    """
    meta = {"cwd": None, "timestamp": None}
    turns = []
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(obj, dict) or obj.get("isMeta") is True:
                    continue
                if meta["cwd"] is None and isinstance(obj.get("cwd"), str) and obj["cwd"]:
                    meta["cwd"] = obj["cwd"]
                if meta["timestamp"] is None and isinstance(obj.get("timestamp"), str) and obj["timestamp"]:
                    meta["timestamp"] = obj["timestamp"]
                msg = obj.get("message")
                if not isinstance(msg, dict):
                    continue
                role = msg.get("role") or obj.get("type")
                if role not in ("user", "assistant"):
                    continue
                blocks = _parse_blocks(msg.get("content"), role)
                if not blocks:
                    continue
                if turns and turns[-1][0] == role:
                    turns[-1][1].extend(blocks)
                else:
                    turns.append((role, blocks))
    except OSError:
        return None
    return meta, turns


def last_answer(turns):
    """Return the latest assistant answer after tool use, excluding tool blocks."""
    for role, blocks in reversed(turns):
        if role == "assistant":
            last_tool = max((i for i, (kind, _) in enumerate(blocks) if kind == "tool"), default=-1)
            texts = [text for kind, text in blocks[last_tool + 1:] if kind == "text"]
            if texts:
                return "\n\n".join(texts)
            if last_tool >= 0:
                prior = [text for kind, text in blocks[:last_tool] if kind == "text"]
                if prior:
                    return prior[-1]
    return ""


def format_date(timestamp, path=None):
    """Format an ISO timestamp or file mtime as YYYY-MM-DD HH:MM."""
    if isinstance(timestamp, str) and timestamp.strip():
        ts = timestamp.strip()
        if ts.endswith("Z"):
            ts = ts[:-1] + "+00:00"
        try:
            dt = datetime.fromisoformat(ts)
            if dt.tzinfo is not None:
                dt = dt.astimezone()
            return dt.strftime("%Y-%m-%d %H:%M")
        except ValueError:
            pass
    if path:
        try:
            return datetime.fromtimestamp(os.path.getmtime(path)).strftime("%Y-%m-%d %H:%M")
        except OSError:
            pass
    return "Unknown"


def suggest_filename(name):
    """Return a safe .md filename derived from a session name."""
    slug = re.sub(r"[^A-Za-z0-9._-]+", "-", name or "").strip(".-")
    return (slug or "conversation") + ".md"


def format_conversation_markdown(name, cwd, date_str, turns):
    """Format a parsed conversation as Markdown without tool outputs."""
    lines = [
        "# " + (name or "Conversation"),
        "",
        "- **Folder:** `" + (cwd or "Unknown") + "`",
        "- **Date:** " + (date_str or "Unknown"),
    ]
    for role, blocks in turns:
        heading = "## You" if role == "user" else "## Claude"
        lines.extend(["", heading, ""])
        for kind, value in blocks:
            if kind == "text":
                lines.append(value.rstrip())
                lines.append("")
            elif kind == "tool":
                lines.append("- Tool: `" + value + "`")
                lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def write_private_file(target, content):
    """Write content to target atomically with user-only permissions (0o600)."""
    parent = os.path.dirname(os.path.abspath(target))
    try:
        os.makedirs(parent, mode=0o700, exist_ok=True)
        f = tempfile.NamedTemporaryFile(dir=parent, mode="w", encoding="utf-8", delete=False)
        try:
            with f:
                f.write(content)
            os.chmod(f.name, 0o600)
            os.replace(f.name, target)
        finally:
            if os.path.exists(f.name):
                os.unlink(f.name)
        return True
    except OSError:
        return False
