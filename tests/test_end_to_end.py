"""Drives the real program in a pseudo-terminal, with a stand-in for Claude Code."""
import glob
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest

WINDOWS = sys.platform == "win32"
if not WINDOWS:
    import fcntl
    import pty
    import signal
    import termios

TESTS = os.path.dirname(os.path.abspath(__file__))
MAIN = os.path.join(TESTS, "..", "src", "deckrail", "__main__.py")
SOCKET = "deckrail-test"


class Driver:
    def __init__(self):
        self.home = os.path.realpath(tempfile.mkdtemp(prefix="dr"))
        self.project = os.path.join(self.home, "api")
        os.mkdir(self.project)
        self.env = {k: v for k, v in os.environ.items() if not k.startswith(("TMUX", "CLAUDE", "DECK", "XDG_"))}
        self.env.update(HOME=self.home, TMUX_TMPDIR=self.home, DECKRAIL_SOCKET=SOCKET, TERM="xterm-256color",
                        DECKRAIL_CLAUDE=os.path.join(TESTS, "fake-claude"), SHELL="/bin/sh", LANG="en_US.UTF-8",
                        CLAUDE_CODE_MESSAGING_TOKEN="secret")
        self.open()

    def open(self):
        self.output = b""
        self.master, slave = pty.openpty()
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 32, 110, 0, 0))
        self.proc = subprocess.Popen([sys.executable, MAIN], stdin=slave, stdout=slave, stderr=slave,
                                     env=self.env, cwd=self.project, start_new_session=True)
        os.close(slave)
        threading.Thread(target=self.drain, args=(self.master,), daemon=True).start()

    def drain(self, fd):
        try:
            while True:
                chunk = os.read(fd, 65536)
                self.output = self.output[-8192:] + chunk
                if b"\x1b[c" in chunk:
                    os.write(fd, b"\x1b[?1;2c")  # answer tmux's "what terminal are you?"
        except OSError:
            pass

    def type(self, text):
        os.write(self.master, text.encode())

    def tmux(self, layer, *args):
        return subprocess.run(["tmux", "-u", "-L", SOCKET + "-" + layer, *args], env=self.env,
                              capture_output=True, text=True).stdout

    def sidebar(self, *flags):
        return self.tmux("ui", "capture-pane", "-p", *flags, "-t", "deck:0.0")

    def cli(self, *args):
        return subprocess.run([sys.executable, MAIN, *args], env=self.env, stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, timeout=20)

    def exit_code(self):
        return self.proc.wait(10)

    def wait(self, check, what):
        end = time.time() + 40  # generous, for busy machines
        while time.time() < end:
            if check():
                return
            time.sleep(0.1)
        log = os.path.join(self.home, ".local/state/deckrail/sidebar.log")
        extra = open(log, encoding="utf-8").read() if os.path.exists(log) else ""
        raise AssertionError("timed out waiting for %s\nexit code: %s\nlast output: %r\n%s\n%s" % (
            what, "" if WINDOWS else self.proc.poll(), self.output[-1500 if WINDOWS else -300:], self.sidebar(), extra))

    def close(self):
        self.tmux("other", "kill-server")
        self.tmux("ui", "kill-server")
        self.tmux("s", "kill-server")
        self.proc.wait(10)
        shutil.rmtree(self.home, ignore_errors=True)


class WindowsDriver(Driver):
    """Windows has no pseudo-terminals in Python, so deckrail runs inside a third psmux server."""

    KEYS = {"\x1b": "Escape", "\n": "Enter", "\x7f": "BSpace"}

    def __init__(self):
        self.home = os.path.realpath(tempfile.mkdtemp(prefix="deck rail (x86) "))  # like Program Files
        self.project = os.path.join(self.home, "api")
        os.mkdir(self.project)
        for name in ("fake_claude.cmd", "fake_claude.py"):
            shutil.copy(os.path.join(TESTS, name), self.home)
        self.code = os.path.join(self.home, "exit code")
        self.env = {k: v for k, v in os.environ.items() if not k.startswith(("TMUX", "PSMUX", "CLAUDE", "DECK", "XDG_"))}
        self.env.update(USERPROFILE=self.home, DECKRAIL_SOCKET=SOCKET, PYTHONUTF8="1",
                        DECKRAIL_CLAUDE=os.path.join(self.home, "fake_claude.cmd"),
                        CLAUDE_CODE_MESSAGING_TOKEN="secret")
        self.open()

    def open(self):
        if os.path.exists(self.code):
            os.remove(self.code)
        run = ("import os, subprocess, sys\n"
               "env = {k: v for k, v in os.environ.items() if not k.startswith(('TMUX', 'PSMUX'))}\n"
               "code = subprocess.call([sys.executable, sys.argv[1]], env=env)\n"
               "with open(sys.argv[2], 'w') as f:\n"
               "    f.write(str(code))\n"
               "input()\n")
        script = os.path.join(self.home, "run.py")
        with open(script, "w") as f:
            f.write(run)
        self.tmux("outer", "kill-server")
        self.tmux("outer", "new-session", "-d", "-s", "outer", "-c", self.project, "-x", "110", "-y", "33",
                  "--", sys.executable, script, MAIN, self.code)

    @property
    def output(self):
        return self.tmux("outer", "capture-pane", "-p", "-t", "outer")

    def type(self, text):
        if text[0] == "\x1b" and len(text) == 2:
            self.tmux("outer", "send-keys", "-t", "outer", "M-" + text[1])
            return
        for c in text:
            args = [self.KEYS[c]] if c in self.KEYS else ["-l", c]
            self.tmux("outer", "send-keys", "-t", "outer", *args)

    def tmux(self, layer, *args):
        return subprocess.run(["tmux", "-u", "-L", SOCKET + "-" + layer, *args], env=self.env, timeout=30,
                              capture_output=True, encoding="utf-8", errors="replace").stdout

    def exit_code(self):
        def code():
            if os.path.exists(self.code):
                with open(self.code) as f:
                    return f.read()
        self.wait(code, "deckrail to exit")
        return int(code())

    def close(self):
        for layer in ("other", "outer", "ui", "s"):
            self.tmux(layer, "kill-server")
        shutil.rmtree(self.home, ignore_errors=True)


class EndToEnd(unittest.TestCase):
    def setUp(self):
        self.d = WindowsDriver() if WINDOWS else Driver()
        self.addCleanup(self.d.close)

    @unittest.skipIf(WINDOWS, "requires a pseudo-terminal")
    def test_confirm_restore_after_restart(self):
        d = self.d
        d.wait(lambda: "○ api" in d.sidebar(), "first session")
        session = glob.glob(os.path.join(d.home, ".claude", "sessions", "*.json"))[0]
        with open(session) as f:
            info = json.load(f)
        info.update(cwd=d.project, sessionId="old-id")
        with open(session, "w") as f:
            json.dump(info, f)
        saved = os.path.join(d.home, ".config", "deckrail", "sessions.json")
        given = {"star": "1", "section": "My work", "mark": "blue", "label": "backend"}
        for name, value in given.items():
            d.tmux("s", "set", "-w", "-t", "main:", "@" + name, value)

        def snapshot_updated():
            # The first refresh may have saved the original fake session ID.
            try:
                with open(saved) as f:
                    return json.load(f) == {"old-id": dict(given, cwd=d.project, name="backend", star=True)}
            except FileNotFoundError:
                return False

        d.wait(snapshot_updated, "saved session with updated ID")
        pid = int(d.tmux("ui", "display", "-p", "-t", "deck:0.1", "#{pane_pid}"))
        d.tmux("ui", "kill-server")
        d.proc.wait(10)
        d.wait(lambda: subprocess.run(["ps", "-p", str(pid)], capture_output=True).returncode != 0,
               "old main pane to exit")
        d.tmux("s", "kill-server")
        d.wait(lambda: not d.tmux("ui", "list-sessions") and not d.tmux("s", "list-sessions"),
               "both servers to stop")
        d.open()
        d.wait(lambda: b"Resume 'backend' (old-id)" in d.output, "restore question")
        self.assertFalse(d.tmux("s", "list-windows"))
        d.type("y\n")
        d.wait(lambda: "--resume old-id" in d.tmux("s", "capture-pane", "-p"), "resume argument")
        for name, value in given.items():
            d.wait(lambda: d.tmux("s", "display", "-p", "-t", "main:", "#{@%s}" % name).strip() == value, name)

    def test_a_working_day(self):
        d = self.d
        d.wait(lambda: "○ api" in d.sidebar(), "the first session")
        for layer in "ui", "s":
            self.assertEqual(d.tmux(layer, "show", "-gv", "status").strip(), "off")
        d.wait(lambda: d.tmux("ui", "display", "-p", "-t", "deck:0.0", "#{pane_width}").strip() == "30", "the width")
        self.assertIn("token=[]", d.tmux("s", "capture-pane", "-p", "-t", "main"))

        d.type("\x1bn")
        d.wait(lambda: d.sidebar().count("○ api") == 2, "a second session")

        first = d.tmux("s", "list-windows", "-t", "main", "-F", "#{window_id}").split()[0]
        d.tmux("s", "send-keys", "-t", first, "busy", "Enter")
        d.wait(lambda: any(c in d.sidebar() for c in "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"), "the spinner")
        time.sleep(1.5)  # let the sidebar poll while it is busy
        d.tmux("s", "send-keys", "-t", first, "idle", "Enter")
        d.wait(lambda: "●" in d.sidebar(), "the unread dot")

        def title():
            return d.tmux("ui", "show", "-v", "-t", "deck", "set-titles-string").strip()

        self.assertEqual(title(), "deckrail")
        d.tmux("s", "send-keys", "-t", first, "waiting", "Enter")
        d.wait(lambda: " ! api" in d.sidebar(), "the needs-you mark")
        d.wait(lambda: title() == "(1) deckrail", "the count in the terminal title")

        d.type("\x1bs")
        d.wait(lambda: d.tmux("ui", "display", "-p", "-t", "deck:0.0", "#{pane_active}").strip() == "1", "focus")
        d.type("s")
        d.wait(lambda: "Shells" in d.sidebar(), "a shell")

        st_json = d.cli("status", "--json")
        self.assertEqual(st_json.returncode, 0, st_json.stderr)
        open_items = json.loads(st_json.stdout)
        self.assertEqual(len(open_items), 2)
        self.assertEqual(sorted(item["status"] for item in open_items), ["idle", "waiting"])
        self.assertTrue(all(set(item.keys()) == {"name", "status"} for item in open_items))
        st_text = d.cli("status")
        self.assertEqual(st_text.returncode, 0, st_text.stderr)
        self.assertEqual(len(st_text.stdout.splitlines()), 2)

        d.type("\x1bs")
        d.wait(lambda: d.tmux("ui", "display", "-p", "-t", "deck:0.0", "#{pane_active}").strip() == "1", "focus")
        d.type("q")
        self.assertEqual(d.exit_code(), 0)
        self.assertEqual(len(d.tmux("s", "list-windows", "-t", "main").splitlines()), 3)

        closed_json = d.cli("status", "--json")
        self.assertEqual(closed_json.returncode, 0, closed_json.stderr)
        self.assertEqual(json.loads(closed_json.stdout), open_items)
        self.assertEqual(d.cli("status").stdout, st_text.stdout)

        self.assertEqual(d.cli("reload").returncode, 0)
        d.open()
        d.wait(lambda: " ! api" in d.sidebar() and "Shells" in d.sidebar(), "everything after a reload")
        kinds = d.tmux("s", "list-windows", "-t", "main", "-F", "#{@kind}").split()
        self.assertEqual(kinds.count("shell"), 1)

        self.assertEqual(d.cli("stop").returncode, 1)  # no answer: nothing is ended
        self.assertEqual(len(d.tmux("s", "list-windows", "-t", "main").splitlines()), 3)
        self.assertEqual(d.cli("stop", "--yes").returncode, 0)
        self.assertEqual(d.tmux("s", "list-windows", "-t", "main"), "")
        self.assertEqual(json.loads(d.cli("status", "--json").stdout), [])
        self.assertEqual(d.cli("status").stdout, "")

    def test_branching_a_session(self):
        d = self.d
        d.wait(lambda: "○ api" in d.sidebar(), "the first session")

        def windows():
            return d.tmux("s", "list-windows", "-t", "main", "-F", "#{window_id}").split()

        first = windows()[0]
        self.focus_sidebar()
        d.type("b")
        d.wait(lambda: len(windows()) == 2, "the branched session")
        copy = windows()[1]
        d.wait(lambda: "--fork-session" in d.tmux("s", "capture-pane", "-p", "-J", "-t", copy), "the copy")
        self.assertIn("--resume fake-", d.tmux("s", "capture-pane", "-p", "-J", "-t", copy))
        self.assertIn(first, windows())

        self.focus_sidebar()
        d.type("s")
        d.wait(lambda: "Shells" in d.sidebar(), "a shell")
        self.focus_sidebar()
        d.type("b")
        d.wait(lambda: "Shells can't be branched" in d.sidebar(), "the message")
        self.assertEqual(len(windows()), 3)

    def test_bringing_in_a_session_from_another_window(self):
        d = self.d
        d.wait(lambda: "○ api" in d.sidebar(), "the first session")
        folder = os.path.join(d.home, "web")
        os.mkdir(folder)
        fake = os.path.join(d.home, "fake_claude.cmd") if WINDOWS else os.path.join(TESTS, "fake-claude")
        # Any other terminal window: here, a tmux server that isn't deckrail's.
        d.tmux("other", "new-session", "-d", "-s", "other", "-c", folder, *(["--", fake] if WINDOWS else [fake]))

        def outside():
            for path in glob.glob(os.path.join(glob.escape(d.home), ".claude", "sessions", "*.json")):
                try:
                    with open(path, encoding="utf-8") as f:
                        s = json.load(f)
                except (OSError, ValueError):
                    continue
                if s["name"] == "web":
                    return s

        d.wait(lambda: "Other windows" in d.sidebar() and "○ web" in d.sidebar(), "the session in the other window")
        sid = outside()["sessionId"]
        saved = os.path.join(d.home, ".claude", "projects", "web")
        os.makedirs(saved)
        with open(os.path.join(saved, sid + ".jsonl"), "w"):
            pass

        def windows():
            return d.tmux("s", "list-windows", "-t", "main", "-F", "#{window_id}").split()

        def other():
            return "args=" in d.tmux("other", "capture-pane", "-p", "-t", "other")

        d.tmux("other", "send-keys", "-t", "other", "busy", "Enter")
        d.wait(lambda: outside()["status"] == "busy", "it to work")
        self.focus_sidebar()
        d.type("jj")                         # past the section's name
        d.type("i")
        d.wait(lambda: "It's still working" in d.sidebar(), "the reason")
        self.assertEqual((len(windows()), other()), (1, True))

        d.tmux("other", "send-keys", "-t", "other", "idle", "Enter")
        d.wait(lambda: "○ web" in d.sidebar() or "● web" in d.sidebar(), "it to be idle")
        d.type("i")
        if WINDOWS:
            d.wait(lambda: "Esc cancels" in d.sidebar(), "the request to close it")
            d.type("\x1b")
            d.wait(lambda: "Cancelled" in d.sidebar(), "the cancelled wait")
            d.type("i")
            d.wait(lambda: "Esc cancels" in d.sidebar(), "the request again")
            d.type("\x1bs")
            d.wait(lambda: "You left the" in d.sidebar(), "the wait to stop on leaving the sidebar")
            self.focus_sidebar()
            d.type("jj")                     # the cursor went back to the open session
            d.type("i")
            d.wait(lambda: "Esc cancels" in d.sidebar(), "the last request")
            self.assertEqual((len(windows()), other()), (1, True))
            d.tmux("other", "kill-server")   # the user closes it
        else:
            d.wait(lambda: "open here? y/n" in d.sidebar(), "the question")
            d.type("n\n")
            d.wait(lambda: "open here? y/n" not in d.sidebar(), "the list again")
            time.sleep(1.5)
            self.assertEqual((len(windows()), other()), (1, True))
            d.type("iy\n")
        d.wait(lambda: len(windows()) == 2, "the session to open here")
        d.wait(lambda: "--resume " + sid in d.tmux("s", "capture-pane", "-p", "-J", "-t", windows()[1]), "the same conversation")
        self.assertFalse(other())
        d.wait(lambda: "Other windows" not in d.sidebar() and "web" in d.sidebar(), "one row, now with the others")
        d.wait(lambda: outside() and outside()["cwd"] == folder, "the same folder")
        self.assertEqual(d.tmux("s", "display", "-p", "-t", windows()[1], "#{@label}").strip(), "web")

    def test_choosing_options_for_one_session(self):
        d = self.d
        d.wait(lambda: "○ api" in d.sidebar(), "the first session")

        def count():
            return len(d.tmux("s", "list-windows", "-t", "main").splitlines())

        self.focus_sidebar()
        d.type("N")
        d.wait(lambda: "esc cancel" in d.sidebar(), "the new session screen")
        d.type("l\x1b")
        d.wait(lambda: "esc cancel" not in d.sidebar(), "the session list")
        self.assertEqual(count(), 1)

        d.type("Nljh")                       # model: default -> opus, permissions: default -> never ask
        d.wait(lambda: "‹ Never ask ›" in d.sidebar() and "unchecked" in d.sidebar(), "the warning")
        d.type("\n")
        d.wait(lambda: d.sidebar().count("○ api") == 2, "a second session")
        self.assertIn("args=[--model opus --permission-mode bypassPermissions]",
                      d.tmux("s", "capture-pane", "-p", "-J", "-t", "main"))

        self.focus_sidebar()
        self.assertNotIn("never-ask", d.sidebar())
        d.type("n")
        d.wait(lambda: d.sidebar().count("○ api") == 3, "a third session")
        self.assertIn("args=[]", d.tmux("s", "capture-pane", "-p", "-J", "-t", "main"))

    def focus_sidebar(self):
        def focused():
            return self.d.tmux("ui", "display", "-p", "-t", "deck:0.0", "#{pane_active}").strip() == "1"

        def settled():
            # Switching sessions also selects the main pane, which can happen late and take the focus back.
            if not focused():
                self.d.type("\x1bs")
                time.sleep(1)
            return focused()

        self.d.wait(settled, "focus")

    def test_making_it_yours(self):
        d = self.d
        d.wait(lambda: "○ api" in d.sidebar(), "the first session")
        self.assertIn("args=[]", d.tmux("s", "capture-pane", "-p", "-t", "main"))

        self.focus_sidebar()
        d.type(",")
        d.wait(lambda: "Settings" in d.sidebar(), "the settings screen")
        d.type("jll")                        # theme: default -> aubergine -> midnight
        d.wait(lambda: "Midnight" in d.sidebar(), "a new theme")
        d.type("jll")                        # permissions: default -> edits -> auto
        d.wait(lambda: "‹ Auto ›" in d.sidebar(), "auto permissions")
        d.type("jl")                         # width: 30 -> 32
        d.wait(lambda: d.tmux("ui", "display", "-p", "-t", "deck:0.0", "#{pane_width}").strip() == "32", "the width")
        d.type(",")
        d.wait(lambda: "+ New session (auto)" in d.sidebar(), "the session list")
        self.assertIn("48;5;17", d.sidebar("-e"))

        d.type("n")
        d.wait(lambda: d.sidebar().count("○ api") == 2, "a second session")
        self.assertIn("args=[--permission-mode auto]", d.tmux("s", "capture-pane", "-p", "-t", "main"))

        def windows():
            return d.tmux("s", "list-windows", "-t", "main", "-F", "#{window_id}#{?window_active,*,}").split()

        first, second = windows()
        self.focus_sidebar()
        d.type("K")
        d.wait(lambda: windows() == [second, first], "the new order")   # and the same one stays open

        d.type("mWork\n")
        d.wait(lambda: "▾ Work" in d.sidebar(), "a custom section")
        d.type("*")
        d.wait(lambda: "▾ Starred" in d.sidebar() and "Work" not in d.sidebar(), "a star")
        d.type("*")
        d.wait(lambda: "▾ Work" in d.sidebar() and "Starred" not in d.sidebar(), "no star")
        d.type("k\n")
        d.wait(lambda: "▸ Work" in d.sidebar(), "a collapsed section")
        d.type("eHome\x7f\x7f\x7f\x7f\x7f\x7f\x7f\x7fPlay\n")
        d.wait(lambda: "▸ Play" in d.sidebar(), "a renamed section")

    @unittest.skipIf(WINDOWS, "sends terminal mouse reports")
    def test_clicking_and_dragging_sessions(self):
        d = self.d
        d.wait(lambda: "○ api" in d.sidebar(), "the first session")
        d.type("\x1bn")
        d.wait(lambda: d.sidebar().count("○ api") == 2, "a second session")

        def windows():
            return d.tmux("s", "list-windows", "-t", "main", "-F", "#{window_id}").split()

        def active_window():
            return d.tmux("s", "display", "-p", "-t", "main", "#{window_id}").strip()

        def row(text):
            return next(y for y, line in enumerate(d.sidebar().splitlines()) if text in line)

        def button(y, up=False):  # what a terminal sends for the left button, in SGR form
            d.type("\x1b[<0;6;%d%s" % (y + 1, "m" if up else "M"))
            time.sleep(0.3)

        first, second = windows()
        d.wait(lambda: active_window() == second, "the second session to open")
        y = row(" 1")
        button(y)
        button(y, up=True)
        d.wait(lambda: active_window() == first, "a click to open the first session")

        start, end = row(" 2"), row(" 1")
        button(start)
        d.type("\x1b[<32;6;%dM" % (end + 1))  # moving with the button held
        button(end, up=True)
        d.wait(lambda: windows() == [second, first], "the dragged session to move up")
        self.assertEqual(active_window(), first)

        # Let go over the session, then end a drag that started there on the sidebar: nothing moves.
        button(row(" 1"))
        d.type("\x1b[<0;60;5m")
        d.type("\x1b[<0;60;8M\x1b[<32;6;%dM\x1b[<0;6;%dm" % ((row(" 2") + 1,) * 2))
        time.sleep(1)
        self.assertEqual(windows(), [second, first])

        self.focus_sidebar()             # the cursor is still on the dragged session
        d.type("mWork\n")
        d.wait(lambda: "▾ Work" in d.sidebar() and "▾ Sessions" in d.sidebar(), "a second section")
        start, end = row(" 2"), row("▾ Work")
        button(start)
        d.type("\x1b[<32;6;%dM" % (end + 1))
        button(end, up=True)
        d.wait(lambda: "▾ Sessions" not in d.sidebar(), "the drop on a section header")

    def test_option_keys_do_not_type_into_prompts(self):
        d = self.d
        d.wait(lambda: "○ api" in d.sidebar(), "the first session")
        d.type("\x1bn")
        d.wait(lambda: d.sidebar().count("○ api") == 2, "a second session")

        def active_window():
            return d.tmux("s", "list-windows", "-t", "main", "-F", "#{?window_active,#{window_id},}").strip()

        first, second = d.tmux("s", "list-windows", "-t", "main", "-F", "#{window_id}").split()
        d.type("\x1b1")
        d.wait(lambda: active_window() == first, "Option+1 to switch to the first session")
        d.type("\x1b2")
        d.wait(lambda: active_window() == second, "Option+2 to switch to the second session")

        # Open the filter from a session, then return to that session.
        d.type("\x1b/")
        d.wait(lambda: d.tmux("ui", "display", "-p", "-t", "deck:0.0", "#{pane_active}").strip() == "1",
               "Option+/ to focus the sidebar")
        d.type("api")
        d.wait(lambda: "/api" in d.sidebar(), "typing into the filter")
        d.type("\x1b")
        d.wait(lambda: d.tmux("ui", "display", "-p", "-t", "deck:0.1", "#{pane_active}").strip() == "1",
               "Escape to return to the session")
        self.assertEqual(active_window(), second)

        # Settings screen: plain 1 and n must stay in settings, Option+1 switches away.
        self.focus_sidebar()
        d.type(",")
        d.wait(lambda: "Settings" in d.sidebar(), "the settings screen")
        d.type("1n")
        time.sleep(0.2)
        self.assertIn("Settings", d.sidebar())
        d.type("\x1b1")
        d.wait(lambda: active_window() == first and "Settings" not in d.sidebar(), "Option+1 from settings")

        # Rename prompt: Option keys are ignored, plain digits and n are kept.
        self.focus_sidebar()
        d.type("e\x7f\x7f\x7f1n")
        d.type("\x1b/")
        d.type("\x1b1")
        d.type("\x1b2")
        d.type("\x1bn")
        d.type("2\n")
        d.wait(lambda: "1n2" in d.sidebar(), "the renamed session")

        # Section prompt: Option keys are ignored, plain digits and n are kept.
        d.type("ms1")
        d.type("\x1b1")
        d.type("\x1bn")
        d.type("n\n")
        d.wait(lambda: "▾ s1n" in d.sidebar(), "the custom section")

        # Folder prompt: Option keys are ignored, bare Escape cancels without creating a session.
        d.type("f")
        d.wait(lambda: "Start in which folder?" in d.sidebar(), "the folder prompt")
        d.type("\x1b1")
        d.type("\x1bn")
        time.sleep(0.2)
        self.assertIn("Start in which folder?", d.sidebar())
        self.assertIn("› ~/▏", d.sidebar())
        d.type("\x1b")
        d.wait(lambda: "Start in which folder?" not in d.sidebar(), "the cancelled folder prompt")
        self.assertEqual(len(d.tmux("s", "list-windows", "-t", "main").splitlines()), 2)

    def test_chosen_shortcuts(self):
        d = self.d
        option = "Alt+" if WINDOWS else "⌥"
        d.wait(lambda: "○ api" in d.sidebar() and option + "n new" in d.sidebar(), "the first session")

        def pane():
            return d.tmux("ui", "display", "-p", "-t", "deck", "#{pane_index}").strip()

        config = os.path.join(d.home, ".config", "deckrail")
        os.makedirs(config, exist_ok=True)
        with open(os.path.join(config, "config.json"), "w") as f:
            json.dump({"shortcuts": {"new": "g", "find": "off", "focus": ";", "sessions": "off"}}, f)
        self.assertEqual(d.cli("reload").returncode, 0)
        d.open()
        d.wait(lambda: option + "g new" in d.sidebar() and option + "; sidebar" in d.sidebar(),
               "the new keys in the hints")
        self.assertNotIn(option + "1-9", d.sidebar())

        def option_keys():
            listed = d.tmux("ui", "list-keys", "-T", "root").splitlines()
            keys = {line.split(" root ")[1].split()[0].strip('"') for line in listed}
            # tmux has its own Option bindings for the mouse.
            return {key for key in keys if key.startswith("M-") and "Mouse" not in key}
        # The sidebar can show the new hints before the last key is bound.
        d.wait(lambda: option_keys() == {"M-g", "M-;"}, "the new keys")

        d.type("\x1bg")
        d.wait(lambda: d.sidebar().count("○ api") == 2, "a second session")
        before = pane()
        d.type("\x1b;")
        d.wait(lambda: pane() != before, "the focus to move")
        d.type("\x1b;")
        d.wait(lambda: pane() == before, "the focus to move back")

    def test_going_to_a_session_from_another_terminal(self):
        d = self.d
        d.wait(lambda: "○ api" in d.sidebar(), "the first session")
        d.type("\x1bn")
        d.wait(lambda: d.sidebar().count("○ api") == 2, "a second session")

        def active_window():
            return d.tmux("s", "list-windows", "-t", "main", "-F", "#{?window_active,#{window_id},}").strip()

        first, second = d.tmux("s", "list-windows", "-t", "main", "-F", "#{window_id}").split()
        self.focus_sidebar()
        d.type("e\x7f\x7f\x7fTwo\n")
        d.wait(lambda: "○ Two" in d.sidebar(), "the new name")

        moved = d.cli("go", "api")
        self.assertEqual((moved.returncode, moved.stdout, moved.stderr), (0, "", ""))
        self.assertEqual(active_window(), first)
        self.assertEqual(d.tmux("ui", "display", "-p", "-t", "deck:0.1", "#{pane_active}").strip(), "1")

        self.assertEqual(d.cli("go", "nope").returncode, 1)
        self.assertEqual(active_window(), first)

        self.focus_sidebar()
        d.type("q")
        self.assertEqual(d.exit_code(), 0)
        closed = d.cli("go", "tw")
        self.assertEqual(closed.returncode, 0, closed.stderr)
        self.assertIn("deckrail isn't open", closed.stdout)
        self.assertEqual(active_window(), second)

    def test_unread_marks_survive_a_reload(self):
        d = self.d
        d.wait(lambda: "○ api" in d.sidebar(), "the first session")
        d.type("\x1bn")
        d.wait(lambda: d.sidebar().count("○ api") == 2, "a second session")
        first = d.tmux("s", "list-windows", "-t", "main", "-F", "#{window_id}").split()[0]
        d.tmux("s", "send-keys", "-t", first, "busy", "Enter")
        d.wait(lambda: any(c in d.sidebar() for c in "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"), "the spinner")
        d.tmux("s", "send-keys", "-t", first, "idle", "Enter")
        d.wait(lambda: d.sidebar().count("● api") == 1, "the automatic mark")
        self.focus_sidebar()
        d.type("u")  # and one by hand, on the open session
        d.wait(lambda: d.sidebar().count("● api") == 2, "the manual mark")

        def reload():
            self.focus_sidebar()
            d.type("q")
            self.assertEqual(d.exit_code(), 0)
            self.assertEqual(d.cli("reload").returncode, 0)
            d.open()

        reload()
        d.wait(lambda: d.sidebar().count("● api") == 2, "both marks after a reload")
        d.type("\x1b1")
        d.wait(lambda: d.sidebar().count("● api") == 1, "the opened session to be read")
        reload()
        d.wait(lambda: d.sidebar().count("● api") == 1 and "○ api" in d.sidebar(), "only the manual mark")

    def test_session_marks(self):
        d = self.d
        d.wait(lambda: "○ api" in d.sidebar(), "the first session")
        d.type("\x1bn")
        d.wait(lambda: d.sidebar().count("○ api") == 2, "a second session")

        self.focus_sidebar()
        d.type("cred\n")
        d.wait(lambda: "●" in d.sidebar(), "a color mark")
        # Reload and reopen the sidebar: the mark must survive.
        d.type("q")
        self.assertEqual(d.exit_code(), 0)
        self.assertEqual(d.cli("reload").returncode, 0)
        d.open()
        d.wait(lambda: "●" in d.sidebar() and d.sidebar().count("api") == 2, "the mark after reload")
        lines = [line for line in d.sidebar().splitlines() if "api" in line]
        self.assertEqual(len(lines), 2)
        self.assertEqual(lines[0].index("api"), lines[1].index("api"))

        # Clear the mark.
        self.focus_sidebar()
        d.type("c\x7f\x7f\x7f\n")
        d.wait(lambda: "●" not in d.sidebar(), "the cleared mark")

    def test_split_view_side_by_side(self):
        d = self.d
        d.wait(lambda: "○ api" in d.sidebar(), "the first session")
        d.type("\x1bn")
        d.wait(lambda: d.sidebar().count("○ api") == 2, "a second session")
        first, second = d.tmux("s", "list-windows", "-t", "main", "-F", "#{window_id}").split()

        def active_in(session):
            return d.tmux("s", "display", "-p", "-t", session, "#{window_id}").strip()

        def ui_panes():
            return d.tmux("ui", "list-panes", "-t", "deck", "-F", "#{pane_index}").splitlines()

        # Default 110-column window is too narrow for side-by-side panes (Windows refuses split view outright).
        self.focus_sidebar()
        d.type("v")
        if WINDOWS:
            d.wait(lambda: "isn't supported" in d.sidebar(), "Windows unsupported refusal")
            return
        d.wait(lambda: "too narrow" in d.sidebar(), "narrow-window refusal")
        self.assertEqual(len(ui_panes()), 2)

        def widen():
            fcntl.ioctl(d.master, termios.TIOCSWINSZ, struct.pack("HHHH", 33, 140, 0, 0))
            os.killpg(d.proc.pid, signal.SIGWINCH)
            d.wait(lambda: int(d.tmux("ui", "display", "-p", "-t", "deck:0.0", "#{window_width}").strip() or "0") >= 120,
                   "widened terminal")

        # Widen the terminal and open the split on the selected second session.
        widen()
        d.type("v")
        d.wait(lambda: len(ui_panes()) == 3, "the side-by-side split pane")
        self.assertEqual(active_in("main-split"), second)

        # Both panes accept typing independently.
        d.type("right-msg\n")
        d.wait(lambda: "right-msg" in d.tmux("s", "capture-pane", "-p", "-t", "main-split:" + second),
               "typing into right split pane")
        d.tmux("ui", "select-pane", "-t", "deck:0.1")
        d.type("left-msg\n")
        d.wait(lambda: "left-msg" in d.tmux("s", "capture-pane", "-p", "-t", "main:" + active_in("main")),
               "typing into left pane")

        # Option+1 switches the last-used pane (right pane after focusing it).
        d.tmux("ui", "select-pane", "-t", "deck:0.2")
        d.type("\x1b1")
        d.wait(lambda: active_in("main-split") == first, "Option+1 switching the right split pane")

        # From another terminal, go switches the left pane and leaves the right one alone.
        d.tmux("s", "set", "-w", "-t", second, "@label", "Two")
        d.wait(lambda: "Two" in d.sidebar(), "the new name")
        d.tmux("s", "select-window", "-t", "main:" + first)
        self.assertEqual(d.cli("go", "Two").returncode, 0)
        self.assertEqual((active_in("main"), active_in("main-split")), (second, first))
        d.tmux("s", "set", "-w", "-u", "-t", second, "@label")
        d.wait(lambda: "Two" not in d.sidebar(), "the old name")

        # Reordering sessions with J/K keeps each grouped view on its own window.
        d.tmux("ui", "select-pane", "-t", "deck:0.1")
        d.type("\x1b2")
        d.wait(lambda: active_in("main") == second, "Option+2 switching the left pane")
        left_before, right_before = active_in("main"), active_in("main-split")
        self.focus_sidebar()
        d.type("K")
        time.sleep(0.2)
        self.assertEqual(active_in("main"), left_before)
        self.assertEqual(active_in("main-split"), right_before)

        def has_split():
            return "main-split" in d.tmux("s", "list-sessions", "-F", "#{session_name}").splitlines()

        # deckrail reload cleans up the layout and main-split while keeping both sessions running.
        d.type("q")
        self.assertEqual(d.exit_code(), 0)
        self.assertEqual(d.cli("reload").returncode, 0)
        self.assertFalse(has_split())
        self.assertEqual(len(d.tmux("s", "list-windows", "-t", "main").splitlines()), 2)

        # Reopen: split is closed; widen again, open, and close with v without ending either session.
        d.open()
        d.wait(lambda: d.sidebar().count("api") == 2 and len(ui_panes()) == 2, "clean reopen after reload")
        widen()
        self.focus_sidebar()
        d.type("v")
        d.wait(lambda: len(ui_panes()) == 3, "reopened split pane")
        self.focus_sidebar()
        d.type("v")
        # The pane goes first, and its session a moment later.
        d.wait(lambda: len(ui_panes()) == 2 and not has_split(), "closed split pane")
        self.assertEqual(len(d.tmux("s", "list-windows", "-t", "main").splitlines()), 2)


if __name__ == "__main__":
    unittest.main()
