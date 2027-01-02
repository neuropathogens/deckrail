"""The sidebar: a Slack-style list of Claude Code sessions."""
import html
import locale
import os
import subprocess
import sys
import textwrap
import threading
import time
import unicodedata

from deckrail import claude, folders, restore, terminals, tmux, windows
from deckrail.claude import NEEDS_YOU, WORKING
from deckrail.settings import MODELS, PERMISSIONS, WIDTHS, Settings, shortcuts, valid_starting_point
from deckrail.settings import SHORTCUTS as DEFAULT_KEYS

if tmux.WINDOWS:
    from deckrail import wincurses as curses
else:
    import curses

SEP = claude.SEP
SPIN = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"
SHORTCUTS = "123456789n/"  # the codes ui.conf and cli.shortcut_bindings() send, whatever the keys are
ESCAPE_TIMEOUT = 25
END_TIMEOUT = 10        # seconds another window's session gets to end
CLOSE_TIMEOUT = 300     # seconds to close it by hand, where deckrail can't end it
RESUME_TIMEOUT = 30     # seconds to watch whether the conversation opens here
MARK_COLORS = {
    "red": (196, 1),
    "orange": (208, 3),
    "yellow": (220, 3),
    "green": (77, 2),
    "cyan": (44, 6),
    "blue": (39, 4),
    "purple": (141, 5),
    "pink": (212, 5),
}
STARRED = "Starred"
BUILT_IN = ["Sessions", "Shells", "Background", "Other windows"]


def shortcut_rows(rows, keys):
    """Lines that show the Option keys in use. Shortcuts that are off are left out."""
    lines = ("  ".join(text.replace("KEY", keys[name]) for name, text in row if keys[name] != "off") for row in rows)
    return [line for line in lines if line]


SHORTCUT_HINTS = [[("sessions", "⌥1-9 switch"), ("new", "⌥KEY new")], [("focus", "⌥KEY sidebar")]]
SHORTCUT_HELP = [[("sessions", "⌥1-9 switch session")], [("new", "⌥KEY new"), ("find", "⌥KEY find")],
                 [("focus", "⌥KEY   toggle focus")]]
HINTS = [*shortcut_rows(SHORTCUT_HINTS, DEFAULT_KEYS), "\u2191\u2193 \u23ce open  e rename  / find", "n new  f folder  r resume",
         "s shell  x close  q quit", "* star  m section  J/K move", ", settings  u unread  ? help"]
HELP = [
    ("Anywhere", shortcut_rows(SHORTCUT_HELP, DEFAULT_KEYS)),
    ("Sidebar", [
        "↑/k ↓/j select  w next", "Enter open  1-9 switch", "Space select/toggle",
        "b copy c mark r resume", "n new d same f pick", "N pick model  s shell",
        "e name x close t note", "* star  u mark unread", "m section  i bring in",
        "J/K move  P saved", "Esc clear / to session", ", settings   / search",
        "q quit  S save v split",
    ]),
    ("Settings", [
        "↑/k ↓/j  select", "←/h →/l  change",
        "Enter/Space change", "Esc or , or q  back",
    ]),
]
if tmux.WINDOWS:
    HINTS = [t.replace("⌥", "Alt+") for t in HINTS]
    HELP = [(title, [t.replace("⌥", "Alt+") for t in lines]) for title, lines in HELP]


SETTINGS = [("title", "Name"), ("theme", "Theme"), ("permissions", "New session permissions"),
            ("width", "Width"), ("hints", "Key hints"), ("branch", "Git branch")]
if sys.platform in ("darwin", "linux", "win32"):
    SETTINGS.append(("notifications", "Desktop notifications"))
SETTINGS.append(("symbols", "Symbols"))
OPTIONS = [("model", list(MODELS)), ("permissions", list(PERMISSIONS))]  # for one new session


def plain_keys(text):
    for old, new in (("⌥", "Alt+"), ("↑↓ ⏎", "Enter"), ("↑/k ↓/j", "j/k"), ("←/h →/l", "h/l")):
        text = text.replace(old, new)
    return text


PLAIN_HINTS = [plain_keys(t) for t in HINTS]
PLAIN_HELP = [(title, [plain_keys(t) for t in lines]) for title, lines in HELP]


def notify(name, waiting):
    """Keep names out of the script and slow or missing helpers out of the refresh loop."""
    text = ("Waiting for you: " if waiting else "Finished: ") + name.replace("\0", "")
    helper = tmux.run
    if sys.platform == "darwin":
        script = 'on run argv\ndisplay notification (item 1 of argv) with title "deckrail"\nend run'
        command = ("osascript", "-e", script, text)
    elif sys.platform == "linux":
        command = ("notify-send", "--", "deckrail", html.escape(text, quote=False))
    elif sys.platform == "win32":
        helper, command = windows.toast, ("deckrail", text)
    else:
        return
    threading.Thread(target=helper, args=command, daemon=True).start()


def shortcut_key(c):
    """Return the digit or 'n' for a forwarded Option shortcut, else None."""
    if isinstance(c, str) and len(c) == 2 and c[0] == "\x1b" and c[1] in SHORTCUTS:
        return c[1]
    return None


def read_key(scr, wait=250):
    """Read one key, preserving Escape-prefixed global shortcuts from tmux."""
    c = scr.get_wch()
    if c != "\x1b":
        return c
    scr.timeout(ESCAPE_TIMEOUT)
    try:
        nxt = scr.get_wch()
    except curses.error:
        return c
    finally:
        scr.timeout(wait)
    if isinstance(nxt, str) and nxt in SHORTCUTS:
        return "\x1b" + nxt
    if isinstance(nxt, str) and hasattr(curses, "unget_wch"):
        curses.unget_wch(nxt)
    elif isinstance(nxt, int) and hasattr(curses, "ungetch"):
        curses.ungetch(nxt)
    return c


def width(s):
    return sum(0 if unicodedata.combining(c) else
               2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in s)


def utf8_terminal():
    """Whether the terminal is set to UTF-8, from its locale or preferred encoding."""
    if tmux.WINDOWS:
        # Windows terminals show these marks, and LC_ALL/LC_CTYPE/LANG usually aren't set there.
        return True
    for key in ("LC_ALL", "LC_CTYPE", "LANG"):
        value = os.environ.get(key, "")
        if not value:
            continue
        # Python's locale coercion (PEP 538) sets LC_CTYPE=C.UTF-8 when LC_ALL and LANG are C.
        if key == "LC_CTYPE" and value == "C.UTF-8" and not os.environ.get("LC_ALL") \
                and os.environ.get("LANG", "") in ("C", "POSIX"):
            continue
        return "utf" in value.lower()
    if getattr(sys.flags, "utf8_mode", 0):
        return True
    return (locale.getpreferredencoding(False) or "").lower().replace("-", "") == "utf8"


def fit(s, n, plain=False):
    if n <= 0:
        return ""
    s = "".join(c for c in s if c.isprintable())
    if width(s) <= n:
        return s + " " * (n - width(s))
    while s and width(s) > n - 1:
        s = s[:-1]
    return s + ("." if plain else "…") + " " * (n - 1 - width(s))


def fit_tail(s, n, plain=False):
    """Fit a path into n columns, keeping the end when it has to be cut."""
    if n <= 0:
        return ""
    s = "".join(c for c in s if c.isprintable())
    if width(s) <= n:
        return s + " " * (n - width(s))
    while s and width(s) > n - 1:
        s = s[1:]
    return ("." if plain else "…") + s + " " * (n - 1 - width(s))


def display_folder(folder, home):
    """Shorten a folder under home to ~/... for display."""
    norm_home = os.path.normpath(home)
    norm_folder = os.path.normpath(folder)
    if os.path.normcase(norm_folder) == os.path.normcase(norm_home):
        return "~"
    prefix = norm_home + os.sep
    if os.path.normcase(norm_folder).startswith(os.path.normcase(prefix)):
        return "~" + os.sep + norm_folder[len(prefix):]
    return norm_folder


def match_folders(recent, text, home):
    """Filter recent folders by the typed query, matching full or ~-shortened paths."""
    if not text or text in ("~/", "~" + os.sep):
        return list(recent)
    query = text[2:] if text.startswith(("~/", "~" + os.sep)) else text
    q = (query.rstrip("/\\") or query).casefold()
    t = text.casefold()
    expanded = os.path.expanduser(text).casefold()
    return [f for f in recent
            if q in f.casefold() or q in display_folder(f, home).casefold()
            or t in display_folder(f, home).casefold() or expanded in f.casefold()]


def short_duration(elapsed):
    """A compact elapsed time that leaves room for the session name."""
    seconds = max(0, int(elapsed))
    if seconds < 60:
        return "%ds" % seconds
    if seconds < 3600:
        return "%dm" % (seconds // 60)
    if seconds < 86400:
        return "%dh" % (seconds // 3600)
    days = seconds // 86400
    return "%dd" % days if days < 1000 else "999d+"


def complete_folder(text):
    """Extend the typed directory path, preserving its spelling and separator style."""
    path = os.path
    if text == "~":
        return text + path.sep if path.isdir(path.expanduser(text)) else text
    parent, prefix = path.split(text)
    # Retain exactly what was typed before the final component (including ~ and slash choice).
    head = text[:-len(prefix)] if prefix else text
    separator = path.sep
    if path.altsep and text.rfind(path.altsep) > text.rfind(path.sep):
        separator = path.altsep
    try:
        with os.scandir(path.expanduser(parent or ".")) as entries:
            matches = sorted(entry.name for entry in entries
                             if path.normcase(entry.name).startswith(path.normcase(prefix))
                             and entry.is_dir())
    except (OSError, ValueError):
        return text
    if not matches:
        return text
    if len(matches) == 1:
        return head + matches[0] + separator
    shared = path.commonprefix([path.normcase(name) for name in matches])
    return head + matches[0][:len(shared)] if len(shared) > len(prefix) else text


def short_path(path):
    """Replace the user's home prefix with ~ when inside it."""
    folder = os.path.normpath(path)
    home = os.path.normpath(os.path.expanduser("~"))
    try:
        # Compare whole path components, not a prefix such as /home/me-other.
        if os.path.normcase(os.path.commonpath((home, folder))) == os.path.normcase(home):
            relative = os.path.relpath(folder, home)
            return "~" if relative == "." else os.path.join("~", relative)
    except ValueError:  # relative path or a different Windows drive
        pass
    return folder


def ordered(sections, saved):
    """Section names in display order: as the user arranged them, new ones in their usual place."""
    custom = [s for s in sections if s != STARRED and s not in BUILT_IN]
    usual = [s for s in [STARRED] + custom + BUILT_IN if s in sections]
    result = [s for s in saved if s in sections]
    for i, name in enumerate(usual):
        if name not in result:
            before = next((s for s in reversed(usual[:i]) if s in result), None)
            result.insert(result.index(before) + 1 if before else 0, name)
    return result


class Deck:
    def __init__(self, scr, settings=None):
        self.scr = scr
        self.settings = settings or Settings()
        self.shown = self.settings.theme(), self.settings["width"]  # as last applied
        self.refreshes = 0
        self.keys = shortcuts(self.settings["shortcuts"])[0]  # bound when the layout started
        self.editing = None     # row number on the settings screen, or None
        self.options = None     # choices on the new session screen, or None
        self.option_row = 0     # row number on that screen
        self.preset_open = False
        self.preset_query = ""
        self.preset_row = 0
        self.preset_top = 0
        self.preset_draft = None
        self.help_top = None    # first visible help row, or None when closed
        self.rows = []          # every session, in display order
        self.nav = []           # what the cursor moves over: section headers and visible rows
        self.hit = {}           # screen y -> item
        self.cursor = None      # key of the highlighted item
        self.bringing = None    # the session that is being brought in from another window
        self.press = None       # (key, screen y) of the session the mouse button is held on
        self.focused = False
        self.unread = set()
        self.manual_unread = set()
        self.selected = set()
        self.last = {}          # key -> previous status
        self.waiting_since = {} # key -> monotonic time when its current attention status began
        self.titled = None      # number of waiting sessions in the terminal title
        self.branch_cache = {}  # cwd -> (time, branch)
        self.remembered = {}
        self.procs = claude.Processes()
        self.msg, self.msg_until = "", 0
        self.active = None
        self.split_active = None
        self.sections = []
        self.top = 0
        self.search = ""
        self.return_after_search = False
        self.searching = False
        self.layout = ""        # the window's width and number of panes
        self.reveal = False     # scroll to the cursor on the next draw
        self.mark_pairs = {}    # color name -> curses color pair id

    # ---- data -------------------------------------------------------------
    def refresh(self):
        self.refreshes += 1
        if not self.refreshes % 3:  # a few seconds apart
            if self.settings.changed():
                self.reread()
            self.apply()  # also what a save has taken in from the file
        attached, extra = claude.discover(self.procs)
        pane_id = tmux.split_pane_id()
        split_win = tmux.split_window_id() if pane_id else ""
        if pane_id and not split_win:
            tmux.ui("kill-pane", "-t", pane_id)
            tmux.cleanup_split()
        self.split_active = split_win or None
        rows = []
        snapshot = {}
        for w in attached:
            s = w["session"]
            row = dict(
                key=w["win"], win=w["win"], kind=w["kind"], star=w["star"], custom=w["custom"],
                section=STARRED if w["star"] else w["custom"] or ("Shells" if w["kind"] == "shell" else "Sessions"),
                name=w["name"], mark=w["mark"], note=w["note"],
                status="exited" if w["dead"] else (s or {}).get("status", ""), active=w["active"],
                split=bool(split_win and w["win"] == split_win),
                cwd=(s or {}).get("cwd"), sid=(s or {}).get("sessionId"))
            win = w["win"]
            if not w["dead"] and not w["job"] and w["kind"] != "shell":
                if s and s.get("sessionId") and s.get("cwd"):
                    snapshot[win] = (s["sessionId"], {"cwd": s["cwd"], "name": w["name"]})
                elif win in self.remembered:
                    key, item = self.remembered[win]
                    snapshot[win] = (key, {"cwd": item["cwd"], "name": item["name"]})
                if win in snapshot:  # what the person gave it, to be given back after a restart
                    kept = {"note": w["note"], "star": w["star"], "section": w["custom"],
                            "mark": w["mark"], "label": w["label"]}
                    snapshot[win][1].update((k, v) for k, v in kept.items() if v)
            if self.settings["branch"] and s:
                row["branch"] = self.git_branch(s.get("cwd"))
            rows.append(row)
        if rows and snapshot != self.remembered and restore.save(dict(snapshot.values())):
            self.remembered = snapshot
        for e in extra:
            s = e["session"]
            row = dict(key="p%d" % s["pid"], win=None, name=e["name"], mark="",
                       status=s.get("status", ""), active=False, cwd=s.get("cwd"), sid=s.get("sessionId"),
                       pid=s["pid"], section=e["section"])
            if self.settings["branch"]:
                row["branch"] = self.git_branch(s.get("cwd"))
            if "tty" in e:
                row["tty"] = e["tty"]
            else:
                row["job"] = e["job"]
            rows.append(row)
        self.sections = ordered(list(dict.fromkeys(r["section"] for r in rows)), self.settings["sections"])
        rows.sort(key=lambda r: self.sections.index(r["section"]))

        self.active = next((r["key"] for r in rows if r["active"]), None)
        now = time.monotonic()
        self.waiting_since = {
            r["key"]: (self.waiting_since.get(r["key"], now)
                       if r["status"] == self.last.get(r["key"]) else now)
            for r in rows if r["status"] in NEEDS_YOU
        }
        for r in rows:
            before = self.last.get(r["key"])
            visible = r["active"] or r.get("split")
            if self.settings["notifications"] and not visible and before is not None:
                if r["status"] in NEEDS_YOU and before not in NEEDS_YOU:
                    notify(r["name"], True)
                elif before in WORKING and r["status"] in ("idle", "exited"):
                    notify(r["name"], False)
            if before in WORKING and r["status"] not in WORKING and not visible:
                self.unread.add(r["key"])
            if (visible or r["status"] in WORKING) and r["key"] not in self.manual_unread:
                self.unread.discard(r["key"])
        self.last = {r["key"]: r["status"] for r in rows}
        self.unread &= set(self.last)
        self.manual_unread &= set(self.last)
        self.selected &= {r["key"] for r in rows if r["win"]}
        self.rows = rows
        self.update_title()
        self.arrange()

    def update_title(self):
        """Count every session that needs you, even the open one: the terminal may be behind other windows."""
        count = sum(r["status"] in NEEDS_YOU for r in self.rows)
        if count != self.titled:
            self.titled = count
            tmux.ui("set", "-t", "deck", "set-titles-string", "(%d) deckrail" % count if count else "deckrail")

    def git_branch(self, cwd):
        if not isinstance(cwd, str) or not cwd:
            return ""
        now = time.monotonic()
        cached = self.branch_cache.get(cwd)
        if cached and now - cached[0] < 10:
            return cached[1]
        try:
            result = subprocess.run(["git", "-C", cwd, "branch", "--show-current"],
                                    capture_output=True, encoding="utf-8", check=True,
                                    timeout=1 if tmux.WINDOWS else 0.25)
            branch = result.stdout.strip()
        except (OSError, ValueError, subprocess.SubprocessError):
            branch = ""
        self.branch_cache[cwd] = (now, branch)
        return branch

    def search_match(self, row):
        """Return the matching field and display value, in name/folder/branch order."""
        query = self.search.casefold()
        if query in row["name"].casefold():
            return "name", row["name"]
        cwd = row.get("cwd")
        if isinstance(cwd, str) and cwd:
            folder = short_path(cwd)
            if query in folder.casefold():
                return "folder", folder
        branch = row.get("branch")
        if self.settings["branch"] and isinstance(branch, str) and branch and query in branch.casefold():
            return "branch", branch
        return None

    def arrange(self):
        """Work out what is visible. A collapsed section still shows rows that need attention."""
        self.nav = []
        for name in self.sections:
            matches = [r for r in self.rows if r["section"] == name and self.search_match(r)]
            if self.search and not matches:
                continue
            closed = name in self.settings["collapsed"] and not self.search
            self.nav.append(dict(key="section:" + name, header=name, closed=closed))
            self.nav += [r for r in matches if not closed or self.loud(r)]
        if self.cursor not in [i["key"] for i in self.nav]:
            keys = {i["key"] for i in self.nav}
            name_hit = next((i["key"] for i in self.nav if self.search and "header" not in i
                             and self.search_match(i)[0] == "name"), None)
            self.cursor = name_hit or (self.active if self.active in keys else next(
                (i["key"] for i in self.nav if "header" not in i), None))

    def loud(self, r):
        return r["active"] or r.get("split") or r["key"] in self.unread or r["status"] in NEEDS_YOU

    def plain_symbols(self):
        """Plain keyboard symbols: when chosen, or automatically on non-UTF-8 terminals."""
        chosen = self.settings.values.get("symbols")
        if chosen in ("unicode", "plain"):
            return chosen == "plain"
        return not utf8_terminal()

    def fit(self, s, n):
        return fit(s, n, self.plain_symbols())

    def fit_tail(self, s, n):
        return fit_tail(s, n, self.plain_symbols())

    # ---- actions ----------------------------------------------------------
    def say(self, text, secs=4):
        self.msg, self.msg_until = text, time.time() + secs

    def last_session_pane(self):
        return tmux.ui("show", "-v", "-t", "deck", "@last_session_pane").stdout.strip() or "1"

    def to_main(self):
        target = "deck:0.2" if self.split_active and self.last_session_pane() == "2" else "deck:0.1"
        tmux.ui("select-pane", "-t", target)

    def window_width(self):
        raw = tmux.ui("display", "-p", "-t", "deck:0.0", "#{window_width}").stdout.strip()
        if raw.isdigit():
            return int(raw)
        if self.layout and self.layout.split()[0].isdigit():
            return int(self.layout.split()[0])
        return 0

    def close_split(self):
        """Close only the grouped second view; neither session window is ended."""
        pane_id = tmux.ui("show", "-v", "-t", "deck", "@split_pane").stdout.strip()
        if pane_id:
            tmux.ui("kill-pane", "-t", pane_id)
        tmux.cleanup_split()
        self.split_active = None
        self.say("Split view closed")

    def toggle_split(self, r):
        """Open the selected session side by side, switch it, or press again to close."""
        if tmux.WINDOWS:
            return self.say("Split view isn't supported on Windows")
        if not r["win"]:
            return self.say("Only sessions opened here")
        pane_id = tmux.split_pane_id()
        current_split = tmux.split_window_id() if pane_id else ""
        if pane_id and not current_split:
            tmux.ui("kill-pane", "-t", pane_id)
            tmux.cleanup_split()
        self.split_active = current_split or None
        if current_split and r["win"] == current_split:
            return self.close_split()
        if current_split:
            tmux.sessions("select-window", "-t", "%s:%s" % (tmux.SPLIT_SESSION, r["win"]))
            tmux.ui("set", "-t", "deck", "@last_session_pane", "2")
            self.split_active = r["win"]
            self.unread.discard(r["key"])
            self.manual_unread.discard(r["key"])
            return self.to_main()
        need = tmux.min_split_width(self.settings["width"])
        have = self.window_width()
        if have < need:
            return self.say("Window too narrow for split (%d cols)" % need)
        if tmux.sessions("has-session", "-t", tmux.SPLIT_SESSION).returncode:
            created = tmux.sessions("new-session", "-d", "-t", tmux.MAIN_SESSION, "-s", tmux.SPLIT_SESSION)
            if created.returncode:
                return self.say("Could not open split view")
        tmux.sessions("select-window", "-t", "%s:%s" % (tmux.SPLIT_SESSION, r["win"]))
        main_cmd = tmux.program(sys.executable, os.path.join(tmux.HERE, "__main__.py"), "_split")
        split = tmux.ui("split-window", "-h", "-P", "-F", "#{pane_id}", "-t", "deck:0.1",
                        "-c", self.cwd(), *main_cmd)
        pane_id = split.stdout.strip()
        if split.returncode or not pane_id:
            tmux.sessions("kill-session", "-t", tmux.SPLIT_SESSION)
            return self.say("Could not open split view")
        tmux.ui("set", "-t", "deck", "@split_pane", pane_id)
        tmux.ui("set", "-t", "deck", "@last_session_pane", "2")
        self.split_active = r["win"]
        self.resize()
        self.unread.discard(r["key"])
        self.manual_unread.discard(r["key"])
        tmux.ui("select-pane", "-t", pane_id)

    def cwd(self):
        """Where deckrail was last started from."""
        path = tmux.ui("show", "-v", "-t", "deck", "@cwd").stdout.strip()
        return path if os.path.isdir(path) else os.path.expanduser("~")

    def open_window(self, command, kind="claude", cwd=None, job=""):
        pane = self.last_session_pane() if self.split_active else "1"
        session = tmux.target_session(bool(self.split_active), pane)
        r = tmux.sessions("new-window", "-t", session + ":", "-c", cwd or self.cwd(), "-P", "-F", "#{window_id}", *command)
        win = r.stdout.strip()
        if r.returncode or not win:
            return self.say("Could not open it")
        tmux.sessions("set", tmux.SCOPE, "-t", win, "@kind", kind)
        if job:
            tmux.sessions("set", tmux.SCOPE, "-t", win, "@job", job)
        if session == tmux.SPLIT_SESSION:
            self.split_active = win
        self.cursor = win
        self.to_main()
        return win

    def new(self, cwd=None, **options):
        if cwd and os.path.isdir(cwd):
            folders.record(cwd, self.settings.path)
        self.open_window(claude.command(self.settings, **options), cwd=cwd)

    def branch(self, r):
        """Open a copy of a session's conversation; the original is left as it is."""
        sid, cwd = r.get("sid"), r.get("cwd")
        if r.get("kind") == "shell":
            self.say("Shells can't be branched")
        elif not isinstance(sid, str) or not sid:
            self.say("No session id yet")
        elif not isinstance(cwd, str) or not cwd:
            self.say("Folder unknown")
        elif not os.path.isdir(cwd):
            self.say("No such folder")
        else:
            self.open_window(claude.command(self.settings, "--resume", sid, "--fork-session"), cwd=cwd)

    def save_conversation(self, r):
        """Save the selected session's conversation as a private Markdown file."""
        sid = r.get("sid")
        if r.get("kind") == "shell":
            return self.say("Shells have no conversation")
        if not isinstance(sid, str) or not sid:
            return self.say("No session id yet")
        conv_path = claude.find_conversation(sid)
        if not conv_path:
            return self.say("Conversation not found")
        parsed = claude.read_conversation(conv_path)
        if parsed is None:
            return self.say("Can't read conversation")
        meta, turns = parsed
        cwd = r.get("cwd") or meta.get("cwd") or ""
        base_dir = cwd if isinstance(cwd, str) and os.path.isdir(cwd) else self.cwd()
        suggestion = short_path(os.path.join(base_dir, claude.suggest_filename(r.get("name") or "conversation")))
        answer = self.ask("Save as", suggestion)
        if not answer:
            return
        target = os.path.expanduser(answer)
        if not os.path.isabs(target):
            target = os.path.join(base_dir, target)
        target = os.path.normpath(target)
        if os.path.isdir(target):
            return self.say("That is a folder")
        if os.path.exists(target):
            confirm = self.ask("File exists. Overwrite? [y/N]")
            if not confirm or confirm.strip().lower() not in ("y", "yes"):
                return self.say("Not saved")
        date_str = claude.format_date(meta.get("timestamp"), conv_path)
        md = claude.format_conversation_markdown(r.get("name") or "Conversation", cwd, date_str, turns)
        if not claude.write_private_file(target, md):
            return self.say("Could not save file")
        self.say("Saved to " + short_path(target))

    # ---- bringing in a session from another window ------------------------
    def bring(self, r):
        """Move a conversation from another window to deckrail. It must never run in both."""
        if self.waiting():
            return self.say("One at a time")
        if r["win"]:
            return self.say("It's already open here")
        if r["section"] != "Other windows":
            return self.say("Press Enter to open it")
        s = self.look(r["pid"])
        problem = self.cannot_bring(s)
        if problem:
            return self.say(problem)
        if not tmux.WINDOWS:
            if not (self.ask("End it there, open here? y/n") or "").lower().startswith("y"):
                return
            # It may have started working, or ended, while the question was on screen.
            before, s = s, self.look(r["pid"])
            changed = s and any(s.get(k) != before.get(k) for k in ("sessionId", "startedAt"))
            problem = "It changed, so it stays there" if changed else self.cannot_bring(s)
            if problem:
                return self.say(problem)
            if not claude.end(s):
                return self.say("Can't end it, so it stays there")
        self.focused = True  # the key came from here; the next poll tells when that changes
        self.bringing = {"session": s, "name": r["name"],
                         "until": time.monotonic() + (CLOSE_TIMEOUT if tmux.WINDOWS else END_TIMEOUT)}

    def look(self, pid):
        """A session as it is right now, or None."""
        return claude.live_sessions(claude.Processes()).get(pid)

    def cannot_bring(self, s):
        """Why a session has to stay in its window, or None."""
        if s is None:
            return "It isn't running any more"
        status, cwd = s.get("status"), s.get("cwd")
        if status in WORKING:
            return "It's still working"
        if status in NEEDS_YOU:
            return "It's waiting for an answer"
        if status != "idle":
            return "It isn't idle"
        if not isinstance(cwd, str) or not os.path.isdir(cwd):
            return "No such folder"
        if not claude.find_conversation(s.get("sessionId")):
            return "Nothing to resume yet"
        if not claude.same_process(s):
            return "Can't tell if that's still its process"
        return None

    def waiting(self):
        """Whether the other window's session still has to end."""
        return self.bringing is not None and "win" not in self.bringing

    def stop_bringing(self, text, back="To get it back"):
        """Give up. Where the other session was asked to end, say how to get it back."""
        s, self.bringing = self.bringing["session"], None
        if not back:
            return self.say(text, 6)
        self.say("%s. %s, go to %s and run: claude --resume %s" % (text, back, short_path(s["cwd"]), s["sessionId"]), 60)

    def keep_bringing(self):
        """The next step, if it's time for it. Runs after every refresh."""
        if self.bringing is None:
            return
        s, now = self.bringing["session"], time.monotonic()
        if not self.waiting():
            row = next((r for r in self.rows if r["win"] == self.bringing["win"]), None)
            if row is None or row["status"] == "exited":
                self.stop_bringing("It didn't open here")
            elif row["sid"] or now > self.bringing["until"]:
                self.bringing = None
        elif claude.ended(s):
            if any(x.get("sessionId") == s["sessionId"]
                   for x in claude.live_sessions(claude.Processes()).values()):
                return self.stop_bringing("It's open somewhere else too", back="")
            win = os.path.isdir(s["cwd"]) and self.open_window(
                claude.command(self.settings, "--resume", s["sessionId"]), cwd=s["cwd"])
            if not win:
                return self.stop_bringing("It didn't open here")
            if s.get("name") and s.get("nameSource") != "derived":
                # A name Claude Code chose is carried over for now, but not saved as the person's own.
                option = "@label" if s.get("nameSource") == "user" else "@carried"
                tmux.sessions("set", tmux.SCOPE, "-t", win, option, self.bringing["name"])
            self.bringing.update(win=win, until=now + RESUME_TIMEOUT)
        elif now > self.bringing["until"]:
            if tmux.WINDOWS:
                self.stop_bringing("It's still open there, so deckrail stopped waiting", back="")
            else:
                self.stop_bringing("It hasn't ended, so it stays there", "If it ends later")
        elif tmux.WINDOWS and (self.look(s["pid"]) or s).get("sessionId") != s["sessionId"]:
            self.stop_bringing("There's another conversation in that window now", back="")
        elif tmux.WINDOWS and not self.focused:  # Esc can't reach the sidebar from there
            self.stop_bringing("You left the sidebar, so deckrail stopped waiting", back="")

    def option(self, r, name, value):
        """Set or, with an empty value, clear a tmux option that stays with the session."""
        tmux.sessions("set", tmux.SCOPE, "-t", r["win"], name, value) if value else \
            tmux.sessions("set", tmux.SCOPE + "u", "-t", r["win"], name)

    def star(self, rows):
        rows = [rows] if isinstance(rows, dict) else rows
        value = "" if all(r["star"] for r in rows) else "1"
        for r in rows:
            self.option(r, "@star", value)

    def mark_display(self, mark):
        """Return (glyph, color_pair_id) for a session mark."""
        if not mark:
            return "", None
        name = mark.lower()
        if name in MARK_COLORS:
            return ("*" if self.plain_symbols() else "●"), self.mark_pairs.get(name)
        return mark, None

    def set_mark(self, r):
        value = self.ask("Mark (blank = none)", r["mark"])
        if value is None:
            return
        value = value.replace(SEP, " ").strip()
        if value.lower() in MARK_COLORS:
            value = value.lower()
        self.option(r, "@mark", value)

    def move_to_section(self, rows):
        rows = [rows] if isinstance(rows, dict) else rows
        customs = {r["custom"] for r in rows}
        initial = next(iter(customs)) if len(customs) == 1 else ""
        name = self.ask("Section (blank = none)", initial)
        if name is None:
            return
        self.assign(rows, self.section_name(name))

    def assign(self, rows, name):
        """Move sessions to a section. A built-in name or a blank one removes them from theirs."""
        for r in rows:
            if name == STARRED:
                self.option(r, "@star", "1")
            else:
                self.option(r, "@section", "" if name in BUILT_IN else name)
                self.option(r, "@star", "")

    def close_sessions(self, rows):
        rows = [rows] if isinstance(rows, dict) else rows
        if len(rows) == 1 and not self.selected:
            busy = "It's still working. " if rows[0]["status"] in WORKING else ""
            prompt = busy + "Close? y/n"
        else:
            working = sum(1 for r in rows if r["status"] in WORKING)
            if working:
                prompt = "Close %d (%d working)? y/n" % (len(rows), working)
            else:
                prompt = "Close %d session%s? y/n" % (len(rows), "" if len(rows) == 1 else "s")
        if not (self.ask(prompt) or "").lower().startswith("y"):
            return
        changed = False
        failed = 0
        for r in rows:
            if tmux.sessions("kill-window", "-t", r["win"]).returncode:
                failed += 1
            else:
                self.selected.discard(r["key"])
                if self.remembered.pop(r["win"], None):
                    changed = True
        if changed:
            restore.save(dict(self.remembered.values()))
        if failed:
            self.say("Couldn't close %d session%s" % (failed, "" if failed == 1 else "s"))

    def section_name(self, typed):
        """An existing section if the name matches one, ignoring case."""
        typed = typed.replace(SEP, " ").strip()
        return next((s for s in [STARRED] + BUILT_IN + self.sections if s.lower() == typed.lower()), typed)

    def rename_section(self, old):
        if old == STARRED or old in BUILT_IN:
            return self.say("That section is built in")
        name = self.ask("Section name", old)
        if not name or name == old:
            return
        name = name.replace(SEP, " ") if name.lower() == old.lower() else self.section_name(name)
        if name == STARRED or name in BUILT_IN:
            return self.say("That name is taken")
        for r in self.rows:
            if r["win"] and r["custom"] == old:
                self.option(r, "@section", name)
        for key in ("sections", "collapsed"):
            if old in self.settings[key]:
                self.settings[key] = list(dict.fromkeys(name if s == old else s for s in self.settings[key]))

    def toggle(self, name):
        closed = self.settings["collapsed"]
        self.settings["collapsed"] = [s for s in closed if s != name] if name in closed else closed + [name]

    def restore_view_windows(self):
        """Re-select each view's window explicitly after a swap so grouped sessions stay put."""
        if self.active:
            tmux.sessions("select-window", "-t", "%s:%s" % (tmux.MAIN_SESSION, self.active))
        if self.split_active:
            tmux.sessions("select-window", "-t", "%s:%s" % (tmux.SPLIT_SESSION, self.split_active))

    def shift(self, item, step):
        """Move a section, or a session within its section, up or down."""
        if "header" in item:
            names = list(self.sections)
            i = names.index(item["header"])
            if 0 <= i + step < len(names):
                names[i], names[i + step] = names[i + step], names[i]
                # Sections with no sessions right now keep their saved place at the end.
                self.settings["sections"] = names + [s for s in self.settings["sections"] if s not in names]
            return
        group = [r for r in self.rows if r["section"] == item["section"] and r["win"]]
        i = next((n for n, r in enumerate(group) if r["key"] == item["key"]), None)
        if i is None:
            return self.say("Only sessions opened here")
        if 0 <= i + step < len(group):
            tmux.sessions("swap-window", "-d", "-s", item["win"], "-t", group[i + step]["win"])
            self.restore_view_windows()

    def release(self, y):
        """The button came up: open the pressed session, or drop it if the pointer is on another row."""
        pressed, self.press = self.press, None
        # A release outside the sidebar never arrives. If the session pane has the focus,
        # this one ends a drag that began there, not the press we remember.
        if not pressed or tmux.ui("display", "-p", "-t", "deck:0.0", "#{pane_active}").stdout.strip() == "0":
            return
        key, start = pressed
        r = next((r for r in self.rows if r["key"] == key), None)
        target = self.hit.get(y)
        if not r:
            return
        # The list can move under a still pointer, so the same screen row is always a click.
        if y == start or (isinstance(target, dict) and target.get("key") == key):
            self.activate(r)
        elif isinstance(target, dict):
            self.drop(r, target)

    def drop(self, r, target):
        """Move a dragged session to the section, or to the place of the session, it was dropped on."""
        section = target.get("header") or target["section"]
        crossed = section != r["section"]
        if crossed:
            if section in BUILT_IN and section != ("Shells" if r["kind"] == "shell" else "Sessions"):
                return self.say("Can't move it there")
            chosen = r["key"] in self.selected  # like m, dragging a selected session takes them all
            self.assign([x for x in self.rows if x["key"] in self.selected] if chosen else [r], section)
        self.cursor = r["key"]
        self.reveal = True
        if "header" in target:
            return
        if crossed:
            self.refresh()
        group = [x["key"] for x in self.rows if x["section"] == section]
        if r["key"] not in group or target["key"] not in group:
            return
        i, j = group.index(r["key"]), group.index(target["key"])
        if crossed and i < j:
            j -= 1  # coming from another section, it goes just above the target
        step = 1 if j > i else -1
        for n in range(i + step, j + step, step):
            tmux.sessions("swap-window", "-d", "-s", r["win"], "-t", group[n])
        if i != j:
            self.restore_view_windows()

    # ---- settings screen --------------------------------------------------
    def reread(self):
        """Take in the file as it is now. False, saying why, when it can't be read."""
        new = self.settings.changed()
        self.settings.load()
        if self.settings.error:
            self.say(self.settings.error)
        elif new and self.settings.warning:
            self.say(self.settings.warning, 10)
        return not self.settings.error

    def apply(self):
        """Redo what doesn't follow the settings by itself: the colors and the sidebar's width."""
        theme, width = self.settings.theme(), self.settings["width"]
        (old_theme, old_width), self.shown = self.shown, (theme, width)
        if theme != old_theme:
            self.paint()
        if width != old_width:  # otherwise a width set by dragging stays
            self.resize()

    def change(self, name, step):
        if not self.reread():  # start from what the file says, and don't save over a mistake
            return
        if name == "title":
            title = self.ask("Name", self.settings["title"])
            if title is not None and self.reread():  # it may have changed while typing
                self.settings["title"] = title or "deckrail"
        elif name in ("hints", "branch", "notifications"):
            self.settings[name] = not self.settings[name]
        elif name == "symbols":
            self.settings[name] = "unicode" if self.plain_symbols() else "plain"
        else:
            options = {"theme": list(self.settings.themes()), "permissions": list(PERMISSIONS), "width": WIDTHS}[name]
            now = self.settings[name]
            i = options.index(now) if now in options else 0
            self.settings[name] = options[(i + step) % len(options)]
        self.apply()

    def value(self, name):
        v = self.settings[name]
        if name == "permissions":
            return PERMISSIONS[v][1]
        if name == "notifications":
            return "On" if v else "Off"
        if name in ("hints", "branch"):
            return "Shown" if v else "Hidden"
        if name == "symbols":
            return "Plain" if self.plain_symbols() else "Unicode"
        return str(v).capitalize() if name == "theme" else str(v)

    def settings_key(self, c):
        if c in (curses.KEY_DOWN, "j"):
            self.editing = (self.editing + 1) % len(SETTINGS)
        elif c in (curses.KEY_UP, "k"):
            self.editing = (self.editing - 1) % len(SETTINGS)
        elif c in (curses.KEY_RIGHT, "l", " ", "\n", "\r", curses.KEY_ENTER):
            self.change(SETTINGS[self.editing][0], 1)
        elif c in (curses.KEY_LEFT, "h"):
            self.change(SETTINGS[self.editing][0], -1)
        elif c in ("\x1b", ",", "q"):
            self.editing = None

    def draw_settings(self):
        rows = [(name, label, self.value(name)) for name, label in SETTINGS]
        self.draw_choices("Settings", rows, self.editing, self.settings["permissions"], "setting", "esc done")
        if self.settings.error:  # in place of the line about the keys
            h, w = self.scr.getmaxyx()
            self.put(h - 2, 0, self.fit(" " + self.settings.error, w - 1), self.c(3))

    def draw_choices(self, title, rows, selected, permissions, kind, keys):
        """A screen of (name, label, value) rows, with a note under the permissions."""
        h, w = self.scr.getmaxyx()
        plain = self.plain_symbols()
        self.put(0, 0, self.fit(" " + title, w - 1), self.c(7) | curses.A_BOLD)
        y = 2
        note = PERMISSIONS[permissions][2]
        # Reserve the bottom two rows for shortcuts. Only space out the rows if they all fit.
        needed = 2 * len(rows) + bool(note)
        gap = 1 if needed + len(rows) - 1 <= h - y - 2 else 0
        for n, (name, label, value) in enumerate(rows):
            on = n == selected
            self.put(y, 0, self.fit(" " + label, w - 1), self.c(1))
            shown = (" < %s >" if plain else " ‹ %s ›") % value if on else "   " + value
            self.put(y + 1, 0, self.fit(shown, w - 1),
                     self.c(5) | curses.A_BOLD if on else self.c(6))
            self.hit[y] = self.hit[y + 1] = {kind: n}
            y += 2
            if name == "permissions" and note:
                risky = permissions == "never-ask"
                self.put(y, 0, self.fit("   " + note, w - 1), self.c(2 if risky else 1))
                y += 1
            y += gap
        choose = " j/k choose  h/l change" if plain else " ↑↓ choose  ←→ change"
        self.put(h - 2, 0, self.fit(choose, w - 1), self.c(1))
        self.put(h - 1, 0, self.fit(" " + keys, w - 1), self.c(1))

    # ---- new session screen -----------------------------------------------
    def choose_options(self):
        """Start from what n would use. The choices are kept apart from the saved settings."""
        self.options = {"model": "default", "permissions": self.settings["permissions"]}
        self.option_row = 0

    def change_option(self, step):
        name, names = OPTIONS[self.option_row]
        self.options[name] = names[(names.index(self.options[name]) + step) % len(names)]

    def options_key(self, c):
        if c in (curses.KEY_DOWN, "j"):
            self.option_row = (self.option_row + 1) % len(OPTIONS)
        elif c in (curses.KEY_UP, "k"):
            self.option_row = (self.option_row - 1) % len(OPTIONS)
        elif c in (curses.KEY_RIGHT, "l", " "):
            self.change_option(1)
        elif c in (curses.KEY_LEFT, "h"):
            self.change_option(-1)
        elif c in ("\n", "\r", curses.KEY_ENTER):
            options, self.options = self.options, None
            if self.preset_draft is not None:
                name, folder = self.preset_draft
                self.preset_draft = None
                self.save_starting_point(name, folder, **options)
                self.preset_query = ""
                self.preset_row = 0
            else:
                self.new(**options)
        elif c in ("\x1b", "q"):
            self.options = None
            self.preset_draft = None

    def draw_options(self):
        rows = [("model", "Model", MODELS[self.options["model"]]),
                ("permissions", "Permissions", PERMISSIONS[self.options["permissions"]][1])]
        keys = "Enter start  esc cancel" if self.plain_symbols() else "⏎ start  esc cancel"
        title = "Save starting point" if self.preset_draft is not None else "New session"
        if self.preset_draft is not None:
            keys = "Enter save  esc cancel"
        self.draw_choices(title, rows, self.option_row, self.options["permissions"],
                          "option", keys)

    def resize(self):
        if tmux.WINDOWS and not self.layout:
            return  # loop() does it once the layout is known
        width = str(self.settings["width"])
        if tmux.WINDOWS:  # psmux 3.4.0 counts in hundredths of the window, and includes the border
            width = str(round((self.settings["width"] + 1) * 100 / int(self.layout.split()[0])))
            tmux.ui("set-hook", "-gu", "window-resized")
            return tmux.ui("resize-pane", "-t", "deck:0.0", "-x", width)
        tmux.ui("set-hook", "-g", "window-resized", 'resize-pane -t deck:0.0 -x ' + width)
        tmux.ui("resize-pane", "-t", "deck:0.0", "-x", width)

    def activate(self, r):
        if self.searching:
            self.search = ""
            self.searching = False
            self.arrange()
        self.cursor = r["key"]
        self.unread.discard(r["key"])
        self.manual_unread.discard(r["key"])
        if r["win"]:
            pane = self.last_session_pane() if self.split_active else "1"
            session = tmux.target_session(bool(self.split_active), pane)
            tmux.sessions("select-window", "-t", "%s:%s" % (session, r["win"]))
            self.to_main()
        elif r["section"] == "Background":
            self.open_window(tmux.program(claude.executable(), "attach", r["job"]), job=r["job"])
        else:
            result = terminals.focus("/dev/" + r["tty"]) if r["tty"] else terminals.FocusResult.NOT_FOUND
            if result is terminals.FocusResult.TAB_SELECTED:
                self.say("Tab found, switch to it")
            elif result is terminals.FocusResult.NOT_FOUND:
                self.say("Can't focus that window")

    def ask(self, prompt, text="", complete=None):
        """One-line input at the bottom. Returns None when cancelled."""
        self.scr.timeout(-1)
        try:
            while True:
                h, w = self.scr.getmaxyx()
                self.draw()
                self.put(h - 2, 0, self.fit(" " + prompt, w - 1), curses.A_BOLD)
                shown = text
                while width(shown) > w - 5:
                    shown = shown[1:]
                line = ("> " + shown + "|") if self.plain_symbols() else (" › " + shown + "▏")
                self.put(h - 1, 0, self.fit(line, w - 1), curses.A_BOLD)
                self.scr.refresh()
                try:
                    c = read_key(self.scr, -1)
                except curses.error:
                    continue
                if shortcut_key(c) is not None:
                    continue
                if c in ("\n", "\r", curses.KEY_ENTER):
                    return text.strip()
                if c == "\x1b":
                    return None
                if c in ("\x7f", "\b", curses.KEY_BACKSPACE):
                    text = text[:-1]
                elif c == "\t" and complete is not None:
                    text = complete(text)
                elif isinstance(c, str) and c.isprintable():
                    text += c
        finally:
            self.scr.timeout(250)

    def pick_folder(self):
        """Pick a recent folder with arrows or type a path with Tab completion."""
        recent = folders.load(self.settings.path)
        text = "~/"
        selected = 0 if recent else None
        top = 0
        self.scr.timeout(-1)
        try:
            while True:
                h, w = self.scr.getmaxyx()
                home = os.path.expanduser("~")
                matches = match_folders(recent, text, home)
                if not matches:
                    selected = None
                elif selected is not None:
                    selected = max(0, min(selected, len(matches) - 1))
                self.scr.erase()
                plain = self.plain_symbols()
                self.put(0, 0, self.fit(" Start in folder", w - 1), self.c(7) | curses.A_BOLD)
                room = max(0, h - 4)
                if matches and room:
                    if selected is not None:
                        if selected < top:
                            top = selected
                        elif selected >= top + room:
                            top = selected - room + 1
                    top = max(0, min(top, max(0, len(matches) - room)))
                    for n, folder in enumerate(matches[top:top + room], top):
                        attr = curses.A_REVERSE if n == selected else self.c(6)
                        self.put(1 + n - top, 0, " " + self.fit_tail(display_folder(folder, home), w - 2), attr)
                elif room:
                    self.put(1, 0, self.fit(" Type a path, Tab to complete", w - 1), self.c(1))
                hint = " Up/Dn pick  Tab complete" if plain else " ↑↓ pick  Tab complete"
                if not matches:
                    hint = " Start in which folder? Tab"
                self.put(h - 2, 0, self.fit(hint, w - 1), curses.A_BOLD)
                shown = text
                while width(shown) > w - 5:
                    shown = shown[1:]
                line = ("> " + shown + "|") if plain else (" › " + shown + "▏")
                self.put(h - 1, 0, self.fit(line, w - 1), curses.A_BOLD)
                self.scr.refresh()
                try:
                    c = read_key(self.scr, -1)
                except curses.error:
                    continue
                if shortcut_key(c) is not None:
                    continue
                if c in ("\n", "\r", curses.KEY_ENTER):
                    if selected is not None and 0 <= selected < len(matches):
                        return matches[selected]
                    return text.strip()
                if c == "\x1b":
                    return None
                if c == curses.KEY_DOWN and matches:
                    selected = 0 if selected is None else min(selected + 1, len(matches) - 1)
                elif c == curses.KEY_UP and matches:
                    selected = len(matches) - 1 if selected is None else max(selected - 1, 0)
                elif c in ("\x7f", "\b", curses.KEY_BACKSPACE):
                    text = text[:-1]
                    selected = None
                elif c == "\t":
                    text = complete_folder(text)
                    selected = None
                elif isinstance(c, str) and c.isprintable():
                    text += c
                    selected = None
        finally:
            self.scr.timeout(250)

    def starting_points_key(self, c):
        matches = self.starting_point_matches(self.preset_query)
        rows = [None] + [i for i, _ in matches]
        self.preset_row = min(self.preset_row, len(rows) - 1)
        index = rows[self.preset_row]

        if c == "\x1b":
            self.preset_open = False
        elif c == curses.KEY_DOWN:
            self.preset_row = min(self.preset_row + 1, len(rows) - 1)
        elif c == curses.KEY_UP:
            self.preset_row = max(0, self.preset_row - 1)
        elif c in ("\n", "\r", curses.KEY_ENTER):
            if index is None:
                name = self.ask("Starting point name")
                if not name:
                    return
                folder = self.pick_folder()
                if not folder:
                    return
                folder = os.path.expanduser(folder)
                if not os.path.isabs(folder):
                    folder = os.path.join(self.cwd(), folder)
                if not os.path.isdir(folder):
                    return self.say("No such folder")
                self.preset_draft = (name, folder)
                self.choose_options()
            elif self.start_starting_point(index):
                self.preset_open = False
        elif c == "\t" and index is not None:
            item = self.raw_starting_points()[index]
            name = self.ask("Rename starting point", item["name"])
            if name and self.rename_starting_point(index, name):
                self.preset_query = ""
                self.preset_row = 0
        elif c == "\x04" and index is not None:
            answer = self.ask("Delete starting point? [y/N]")
            if answer and answer.lower() in ("y", "yes"):
                self.delete_starting_point(index)
                self.preset_row = 0
        elif c in ("\x7f", "\b", curses.KEY_BACKSPACE):
            self.preset_query = self.preset_query[:-1]
            self.preset_row = 0
        elif isinstance(c, str) and len(c) == 1 and c.isprintable():
            self.preset_query += c
            self.preset_row = 1 if self.starting_point_matches(self.preset_query) else 0

    def draw_starting_points(self):
        h, w = self.scr.getmaxyx()
        self.put(0, 0, self.fit(" Starting points", w - 1),
                 self.c(7) | curses.A_BOLD)
        self.put(1, 0, self.fit(" /" + self.preset_query, w - 1),
                 self.c(6))

        matches = self.starting_point_matches(self.preset_query)
        rows = [None] + [item for _, item in matches]
        self.preset_row = min(self.preset_row, len(rows) - 1)
        room = max(0, (h - 6) // 3)

        if room:
            if self.preset_row < self.preset_top:
                self.preset_top = self.preset_row
            elif self.preset_row >= self.preset_top + room:
                self.preset_top = self.preset_row - room + 1
            self.preset_top = max(0, min(self.preset_top, len(rows) - room))

        y = 2
        for n, item in enumerate(
                rows[self.preset_top:self.preset_top + room],
                self.preset_top):
            selected = n == self.preset_row
            attr = curses.A_REVERSE if selected else self.c(6)
            if item is None:
                self.put(y, 0, self.fit(" + New starting point", w - 1), attr)
            else:
                self.put(y, 0, self.fit(" " + item["name"], w - 1), attr)
                self.put(y + 1, 0, self.fit_tail(" " + item["folder"], w - 1),
                         self.c(1))
                risky = item["permissions"] == "never-ask"
                permission = "! NEVER ASK" if risky else PERMISSIONS[item["permissions"]][1]
                detail = permission + " | " + MODELS[item["model"]]
                self.put(y + 2, 0, self.fit(" " + detail, w - 1),
                         self.c(2) | curses.A_BOLD if risky else self.c(1))
            y += 3

        if self.msg and time.time() < self.msg_until:
            self.put(h - 4, 0, self.fit(" " + self.msg, w - 1), self.c(2))
        self.put(h - 3, 0, self.fit(" Type to filter", w - 1), self.c(1))
        self.put(h - 2, 0, self.fit(" Enter open  Tab rename", w - 1), self.c(1))
        self.put(h - 1, 0, self.fit(" Ctrl+D delete  Esc back", w - 1), self.c(1))

    def raw_starting_points(self):
        items = self.settings.values.get("starting_points", [])
        return items if isinstance(items, list) else []

    def starting_point_matches(self, query=""):
        return [
            (i, item)
            for i, item in enumerate(self.raw_starting_points())
            if valid_starting_point(item)
            and query.casefold() in item["name"].casefold()
        ]

    def save_starting_point(self, name, folder, model, permissions):
        name = name.strip()
        if not name or not folder:
            self.say("Name and folder required")
            return False
        folder = os.path.expanduser(folder)
        if not os.path.isabs(folder):
            folder = os.path.join(self.cwd(), folder)
        if not os.path.isdir(folder):
            self.say("No such folder")
            return False
        if model not in MODELS or permissions not in PERMISSIONS:
            self.say("Invalid session options")
            return False
        if not self.reread():  # as in change()
            return False
        items = list(self.raw_starting_points())
        if any(valid_starting_point(item) and item["name"].casefold() == name.casefold()
               for item in items):
            self.say("Name already exists")
            return False
        items.append(dict(name=name, folder=folder, model=model,
                          permissions=permissions))
        self.settings["starting_points"] = items
        self.say("Starting point saved")
        return True

    def start_starting_point(self, index):
        items = self.raw_starting_points()
        if not 0 <= index < len(items) or not valid_starting_point(items[index]):
            return False
        item = items[index]
        if not os.path.isdir(item["folder"]):
            self.say("No such folder")
            return False
        self.new(item["folder"], model=item["model"],
                 permissions=item["permissions"])
        return True

    def reread_starting_point(self, index):
        """reread(), then the entries and where the chosen one is now. None when it can't be changed."""
        items = self.raw_starting_points()
        if not 0 <= index < len(items) or not valid_starting_point(items[index]):
            return None
        chosen = items[index]
        if not self.reread():
            return None
        items = list(self.raw_starting_points())
        if chosen not in items:  # edited or removed by hand
            return self.say("It changed in config.json")
        return items, items.index(chosen)

    def rename_starting_point(self, index, name):
        name = name.strip()
        found = name and self.reread_starting_point(index)
        if not found:
            return False
        items, index = found
        if any(i != index and valid_starting_point(item)
               and item["name"].casefold() == name.casefold()
               for i, item in enumerate(items)):
            self.say("Name already exists")
            return False
        items[index] = dict(items[index], name=name)
        self.settings["starting_points"] = items
        self.say("Starting point renamed")
        return True

    def delete_starting_point(self, index):
        found = self.reread_starting_point(index)
        if not found:
            return False
        items, index = found
        del items[index]
        self.settings["starting_points"] = items
        self.say("Starting point deleted")
        return True

    def next_waiting(self):
        """Open the next session that is waiting, or else the next unread one."""
        # Start after the selected row and wrap around, so repeated presses move on.
        i = next((n for n, r in enumerate(self.nav) if r["key"] == self.cursor), -1)
        order = self.nav[i + 1:] + self.nav[:i + 1]
        rows = [r for r in order if "header" not in r]
        found = (next((r for r in rows if r["status"] in NEEDS_YOU), None)
                 or next((r for r in rows if r["key"] in self.unread), None))
        if found:
            self.activate(found)
        else:
            self.say("Nothing is waiting")

    def current(self):
        return next((r for r in self.nav if r["key"] == self.cursor), None)

    def key(self, c):
        # tmux forwards global shortcuts with an Escape prefix so prompts can tell them apart.
        target = shortcut_key(c)
        if c not in (curses.KEY_MOUSE, curses.KEY_RESIZE):
            self.press = None
        if self.help_top is not None:
            if c == "\x1b":
                self.help_top = None
                return
            if c in (curses.KEY_DOWN, "j"):
                self.help_top += 1
            elif c in (curses.KEY_UP, "k"):
                self.help_top = max(0, self.help_top - 1)
            if target is None:
                return
            self.help_top = None
        elif c == "?" and not self.searching and not self.preset_open:
            self.help_top = 0
            return
        if self.preset_open:
            if target is not None:
                self.preset_open = False
                self.preset_draft = None
                self.options = None
            elif self.options is None:
                return self.starting_points_key(c)
            else:
                return self.options_key(c)
        if self.searching and c != curses.KEY_MOUSE and target != "/":
            if target is not None:
                return
            if c == "\x1b":
                self.search = ""
                self.searching = False
                self.arrange()
                if self.return_after_search:
                    self.to_main()
                return
            if c in ("\n", "\r", curses.KEY_ENTER):
                r = self.current()
                if r and "header" not in r:
                    self.activate(r)
                self.search = ""
                self.searching = False
                self.arrange()
                return
            if c in ("\x7f", "\b", curses.KEY_BACKSPACE):
                self.search = self.search[:-1]
            elif isinstance(c, str) and c.isprintable():
                self.search += c
            elif c in (curses.KEY_DOWN, curses.KEY_UP):
                i = next((n for n, r in enumerate(self.nav) if r["key"] == self.cursor), 0)
                step = 1 if c == curses.KEY_DOWN else -1
                if self.nav:
                    self.cursor = self.nav[max(0, min(i + step, len(self.nav) - 1))]["key"]
                    self.reveal = True
                return
            self.arrange()
            if self.search:
                matches = [r for r in self.nav if "header" not in r]
                # A typed query defaults to a name hit, even when a folder hit is
                # active or belongs to an earlier section. Arrow keys can override it.
                first_name = next((r for r in matches if self.search_match(r)[0] == "name"), None)
                if first_name:
                    self.cursor = first_name["key"]
                elif matches and (not self.current() or "header" in self.current()):
                    self.cursor = matches[0]["key"]
                self.reveal = True
            return
        if target == "/" or (c == "/" and self.editing is None and self.options is None):
            self.return_after_search = False
            if target == "/":
                self.editing = self.options = None
                # The periodic focus poll can be a second behind a pane switch.
                active = tmux.ui("display", "-p", "-t", "deck:0.0", "#{pane_active}")
                if active.stdout.strip() == "0":
                    tmux.ui("select-pane", "-t", "deck:0.0")
                    self.return_after_search = True
            self.searching = True
            self.search = ""
            self.arrange()
            return
        i = next((n for n, r in enumerate(self.nav) if r["key"] == self.cursor), 0)
        r = self.current()
        if self.editing is not None and c != curses.KEY_MOUSE:
            if target is None:
                return self.settings_key(c)
            self.editing = None
        if self.options is not None and c != curses.KEY_MOUSE:
            if target is None:
                return self.options_key(c)
            self.options = None
        if target is not None:
            c = target
        if c in (curses.KEY_DOWN, "j") and self.nav:
            self.cursor = self.nav[min(i + 1, len(self.nav) - 1)]["key"]
            self.reveal = True
        elif c in (curses.KEY_UP, "k") and self.nav:
            self.cursor = self.nav[max(i - 1, 0)]["key"]
            self.reveal = True
        elif c in ("J", "K") and r:
            self.shift(r, 1 if c == "J" else -1)
            self.reveal = True
        elif c == ",":
            self.editing = 0
        elif c == "w":
            self.next_waiting()
        elif c == "u" and r and "header" not in r:
            self.unread.add(r["key"])
            self.manual_unread.add(r["key"])
            self.say("Marked unread")
        elif r and "header" in r and c in ("\n", "\r", curses.KEY_ENTER, " "):
            self.toggle(r["header"])
        elif c == " " and r:
            if not r["win"]:
                self.say("Only sessions opened here")
            elif r["key"] in self.selected:
                self.selected.remove(r["key"])
            else:
                self.selected.add(r["key"])
        elif c in ("x", "*", "m") and self.selected:
            targets = [row for row in self.rows if row["key"] in self.selected]
            if c == "*":
                self.star(targets)
            elif c == "m":
                self.move_to_section(targets)
            else:
                self.close_sessions(targets)
        elif r and "header" in r and c == "e":
            self.rename_section(r["header"])
        elif r and "header" in r and isinstance(c, str) and c in "x*mdcbtvSi":
            self.say("Choose a session first")
        elif c in ("*", "m", "c", "t") and r:
            if not r["win"]:
                return self.say("Only sessions opened here")
            if c == "*":
                self.star(r)
            elif c == "m":
                self.move_to_section(r)
            elif c == "t":
                note = self.ask("Note (blank = none)", r["note"])
                if note is not None:
                    self.option(r, "@note", note.strip().encode("utf-8").hex())
            else:
                self.set_mark(r)
        elif c in ("\n", "\r", curses.KEY_ENTER) and r:
            self.activate(r)
        elif isinstance(c, str) and c in "123456789" and int(c) <= len(self.rows):
            self.activate(self.rows[int(c) - 1])
        elif c == "n":
            self.new()
        elif c == "P":
            self.preset_open = True
            self.preset_query = ""
            self.preset_row = 0
            self.preset_top = 0
        elif c == "N":
            self.choose_options()
        elif c == "f":
            path = self.pick_folder()
            if path:
                path = os.path.expanduser(path)
                self.new(path) if os.path.isdir(path) else self.say("No such folder")
        elif c == "d" and r:
            cwd = r.get("cwd")
            if not isinstance(cwd, str) or not cwd:
                self.say("Folder unknown")
            elif not os.path.isdir(cwd):
                self.say("No such folder")
            else:
                self.new(cwd)
        elif c == "b" and r:
            self.branch(r)
        elif c == "v" and r:
            self.toggle_split(r)
        elif c == "S" and r:
            self.save_conversation(r)
        elif c == "i" and r:
            self.bring(r)
        elif c == "r":
            self.open_window(claude.command(self.settings, "--resume"), kind="resume")
        elif c == "s":
            shell = [] if tmux.WINDOWS else tmux.program(os.environ.get("SHELL") or "/bin/sh", "-l")
            self.open_window(shell, kind="shell")  # psmux opens PowerShell by itself
        elif c == "e" and r:
            if not r["win"]:
                return self.say("Rename it in its window")
            name = self.ask("New name", r["name"])
            if name is not None:
                tmux.sessions("set", tmux.SCOPE, "-t", r["win"], "@label", name)
        elif c == "x" and r:
            if not r["win"]:
                return self.say("Close it in its window")
            self.close_sessions(r)
        elif c == "q":
            if tmux.WINDOWS and self.waiting():  # nobody would expect it to open later
                self.bringing = None
            tmux.detach()
        elif c == "\x1b" and self.waiting():
            if tmux.WINDOWS:
                self.stop_bringing("Cancelled", back="")
            else:
                self.stop_bringing("It won't open here", "If it ends there")
        elif c == "\x1b" and self.selected:
            self.selected.clear()
        elif c in ("\x1b", "\t", curses.KEY_RIGHT):
            self.to_main()
        elif c == curses.KEY_MOUSE:
            try:
                _, _, y, _, b = curses.getmouse()
            except curses.error:
                return
            if b & curses.BUTTON1_RELEASED:
                self.release(y)
            elif b & (curses.BUTTON1_PRESSED | curses.BUTTON1_CLICKED):
                self.press = None
                item = self.hit.get(y)
                if item == "new":
                    self.new()
                elif item and "setting" in item:
                    self.editing = item["setting"]
                    self.change(SETTINGS[self.editing][0], 1)
                elif item and "option" in item:
                    self.option_row = item["option"]
                    self.change_option(1)
                elif item and "header" in item:
                    self.toggle(item["header"])
                elif item and item["win"] and b & curses.BUTTON1_PRESSED:
                    self.press = item["key"], y  # it opens on release, unless it is dragged away
                    self.cursor = item["key"]
                elif item:
                    self.activate(item)
            elif b & curses.BUTTON4_PRESSED:
                self.top = max(0, self.top - 2)
            elif b & getattr(curses, "BUTTON5_PRESSED", 0):
                self.top += 2

    # ---- drawing ----------------------------------------------------------
    def put(self, y, x, text, attr=0):
        h, w = self.scr.getmaxyx()
        if 0 <= y < h and x < w:
            try:
                self.scr.addstr(y, x, text, attr)
            except curses.error:
                pass

    def badge(self, r):
        s = r["status"]
        plain = self.plain_symbols()
        if s in WORKING:
            return ("*" if plain else SPIN[int(time.time() * 4) % len(SPIN)]), self.c(3)
        if s in NEEDS_YOU:
            return "!", self.c(2) | curses.A_BOLD
        if s == "exited":
            return ("x" if plain else "×"), self.c(2)
        if r["key"] in self.unread:
            return ("+" if plain else "●"), self.c(4) | curses.A_BOLD
        if s == "shell":
            return ("~" if plain else "◌"), self.c(3)
        return ("$" if r.get("kind") == "shell" else ("o" if plain else "○")), self.c(1)

    def c(self, n):
        try:
            return curses.color_pair(n)
        except curses.error:
            return 0

    def shortcut_lines(self, rows, plain):
        """Like the same lines in HINTS and HELP, with the keys from the settings."""
        lines = shortcut_rows(rows, self.keys)
        return [t.replace("⌥", "Alt+") for t in lines] if plain or tmux.WINDOWS else lines

    def hints(self, plain):
        rest = (PLAIN_HINTS if plain else HINTS)[len(SHORTCUT_HINTS):]
        return self.shortcut_lines(SHORTCUT_HINTS, plain) + rest

    def help_text(self, plain):
        (title, _), *rest = PLAIN_HELP if plain else HELP
        lines = self.shortcut_lines(SHORTCUT_HELP, plain)
        return [(title, lines), *rest] if lines else rest

    def draw_help(self, h, w):
        plain = self.plain_symbols()
        rows = []
        for title, lines in self.help_text(plain):
            rows.append((title, self.c(7) | curses.A_BOLD))
            rows.extend((line, self.c(1)) for line in lines)
        # Keep the controls visible while scrolling, unless only one row fits.
        start = int(h > 1)
        limit = max(0, len(rows) - (h - start))
        self.help_top = min(self.help_top, limit)
        if start:
            if limit:
                hint = "Esc back  j/k scroll" if plain else "Esc back  ↑↓ scroll"
            else:
                hint = "Esc closes help"
            self.put(0, 0, self.fit(" " + hint, w - 1), curses.A_BOLD)
        visible = rows[self.help_top:self.help_top + h - start]
        for y, (line, attr) in enumerate(visible, start):
            self.put(y, 0, self.fit(" " + line, w - 1), attr)
        self.scr.refresh()

    def draw(self):
        h, w = self.scr.getmaxyx()
        self.scr.erase()
        self.hit = {}
        if self.help_top is not None:
            return self.draw_help(h, w)
        if self.editing is not None:
            self.draw_settings()
            return self.scr.refresh()
        if self.options is not None:
            self.draw_options()
            return self.scr.refresh()
        if self.preset_open:
            self.draw_starting_points()
            return self.scr.refresh()
        plain = self.plain_symbols()
        title = "/" + self.search if self.searching else self.settings["title"]
        self.put(0, 0, self.fit(" " + title, w - 1), self.c(7) | curses.A_BOLD)
        mode = self.settings["permissions"]
        new = "new", " + New session" + ("" if mode == "default" else " (%s)" % mode)
        number = {r["key"]: n for n, r in enumerate(self.rows)}
        lines = []
        for n, r in enumerate(self.nav):
            if "header" in r:
                lines += [(None, ""), (r, None)]
            else:
                lines.append((r, number[r["key"]]))
                match = self.search_match(r) if self.search else None
                if match and match[0] != "name":
                    field, value = match
                    label = "  %s: " % field
                    detail = value
                    if width(label + value) > w - 1:
                        # Keep the actual matching part on screen when a long path
                        # would otherwise hide it beyond the right edge.
                        offset = value.casefold().find(self.search.casefold())
                        folded = 0
                        for start, char in enumerate(value):
                            folded += len(char.casefold())
                            if folded > offset:
                                if width(label + value[:start] + self.search) > w - 1:
                                    detail = (("." if plain else "…") if start else "") + value[start:]
                                break
                    lines.append(({"branch_line": True, "session": r}, label + detail))
                if r.get("note"):
                    lines.append(({"branch_line": True, "session": r}, "  " + r["note"]))
                if r.get("branch") and not (match and match[0] == "branch"):
                    lines.append(({"branch_line": True, "session": r}, "  " + r["branch"]))
            last = n + 1 == len(self.nav) or "header" in self.nav[n + 1]
            if last and (r.get("header") or r.get("section")) == "Sessions":
                lines.append(new)
        if new not in lines:
            lines += [(None, ""), new]
        help_rows = self.hints(plain) if h > 24 and self.settings["hints"] else []
        has_marks = w - 7 > 5 and any(r.get("mark") for r in self.rows)
        room = max(1, h - 2 - len(help_rows) - 1)
        limit = max(0, len(lines) - room)
        self.top = min(self.top, limit)
        if self.reveal:
            n = next((i for i, (item, _val) in enumerate(lines)
                      if isinstance(item, dict) and item.get("key") == self.cursor), None)
            if n is not None:
                self.top = max(0, min(min(max(self.top, n - room + 1), n), limit))
            self.reveal = False
        for y, (item, val) in enumerate(lines[self.top:self.top + room], 1):
            if item is None:
                self.put(y, 0, self.fit(val, w - 1), self.c(1))
                continue
            if "branch_line" in item:
                self.hit[y] = item["session"]
                self.put(y, 0, self.fit(val, w - 1), self.c(1))
                continue
            self.hit[y] = item
            if item == "new":
                self.put(y, 0, self.fit(val, w - 1), self.c(1))
                continue
            if "header" in item:
                on = self.focused and item["key"] == self.cursor
                arrow = (">" if item["closed"] else "v") if plain else ("▸" if item["closed"] else "▾")
                self.put(y, 0, self.fit(" %s %s" % (arrow, item["header"]), w - 1),
                         curses.A_REVERSE if on else self.c(1))
                continue
            sym, sa = self.badge(item)
            attr = self.c(7) | curses.A_BOLD if self.loud(item) else self.c(6)
            if item["active"]:
                attr, sa = self.c(5) | curses.A_BOLD, self.c(5) | curses.A_BOLD
            elif item.get("split"):
                attr, sa = self.c(5), self.c(5)
            if self.focused and item["key"] == self.cursor:
                attr = sa = curses.A_REVERSE
            num = str(val + 1) if val < 9 else " "
            check = (">" if plain else "✓") if item["key"] in self.selected else " "
            self.put(y, 0, check + sym + " ", sa)
            name_x = 3
            name_room = w - 7
            if has_marks:
                glyph, pair = self.mark_display(item.get("mark", ""))
                mark_attr = (self.c(pair) if pair is not None and not item["active"] and attr != curses.A_REVERSE
                             else attr)
                self.put(y, 3, self.fit(glyph, 2) + " ", mark_attr)
                name_x = 6
                name_room -= 3
            since = self.waiting_since.get(item["key"])
            elapsed = short_duration(time.monotonic() - since) if since is not None else ""
            if elapsed and name_room > len(elapsed) + 2:
                name = self.fit(item["name"], name_room - len(elapsed) - 1) + " " + elapsed
            else:
                name = self.fit(item["name"], name_room)
            self.put(y, name_x, name, attr)
            self.put(y, w - 4, " " + num + " ",
                     attr if item["active"] or item.get("split") or attr == curses.A_REVERSE else self.c(1))
        base = h - len(help_rows)
        msg = self.msg if time.time() < self.msg_until else ""
        if not msg and self.waiting():
            msg = ("Close it in its window and it opens here" if tmux.WINDOWS else "Waiting for it to end") + ". Esc cancels"
        msg = msg or self.settings.error
        wrapped = textwrap.wrap(msg, max(1, w - 2), break_on_hyphens=False)
        for n, t in enumerate(wrapped):
            self.put(base - len(wrapped) + n, 0, self.fit(" " + t, w - 1), self.c(3))
        for n, t in enumerate(help_rows):
            self.put(base + n, 0, self.fit(" " + t, w - 1), self.c(1))
        self.scr.refresh()

    def paint(self):
        t = self.settings.theme()
        if curses.COLORS < 256:  # only the terminal's own eight colors
            t = dict(t, background=-1, text=-1, strong=-1, muted=-1, selected_background=-1, selected_text=-1,
                     working=3, alert=1, done=2)
        back = t["background"]
        for n, name in enumerate(["muted", "alert", "working", "done", None, "text", "strong"], 1):
            if name:
                curses.init_pair(n, t[name], back)
        curses.init_pair(5, t["selected_text"], t["selected_background"])
        pair_limit = getattr(curses, "COLOR_PAIRS", 0)
        self.mark_pairs = {}
        for pair_id, (name, (fg256, fg8)) in enumerate(MARK_COLORS.items(), 8):
            if pair_id >= pair_limit:
                break
            fg = fg8 if curses.COLORS < 256 else fg256
            try:
                curses.init_pair(pair_id, fg, back)
            except curses.error:
                break
            self.mark_pairs[name] = pair_id
        self.scr.bkgd(" ", self.c(6) if back != -1 else 0)

    def loop(self):
        curses.curs_set(0)
        curses.use_default_colors()
        self.paint()
        if not tmux.WINDOWS:  # there it happens once the layout is known
            self.resize()
        if self.settings.warning:
            self.say(self.settings.warning, 10)
        curses.mousemask(curses.ALL_MOUSE_EVENTS)
        curses.mouseinterval(0)
        self.scr.keypad(True)
        self.scr.timeout(250)
        polled = 0
        while True:
            if time.time() - polled > 1:
                self.refresh()
                self.keep_bringing()
                active, _, layout = tmux.ui("display", "-p", "-t", "deck:0.0",
                                            "#{pane_active} #{window_width} #{window_panes}").stdout.strip().partition(" ")
                self.focused = active == "1"
                if tmux.WINDOWS and layout and layout != self.layout:  # also when the main pane appears
                    self.layout = layout
                    self.resize()
                if not self.focused:
                    self.cursor = self.active or self.cursor
                polled = time.time()
            self.draw()
            try:
                c = read_key(self.scr, 250)
            except curses.error:
                continue
            except KeyboardInterrupt:
                continue
            self.key(c)
            polled = 0


def main():
    os.environ.setdefault("ESCDELAY", "25")
    curses.wrapper(lambda scr: Deck(scr).loop())
