import base64
import contextlib
import io
import json
import ntpath
import os
import plistlib
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

from deckrail import claude, cli, folders, restore, settings, sidebar, terminals, tmux, wincurses, windows
from deckrail.settings import PERMISSIONS, Settings


class Text(unittest.TestCase):
    def test_fit_with_no_available_columns(self):
        self.assertEqual(sidebar.fit("Esc closes help", 0), "")

    def test_default_hints_fit_the_sidebar_width(self):
        for hint in sidebar.HINTS:
            self.assertEqual(sidebar.fit(" " + hint, 29).rstrip(), " " + hint)
        self.assertIn("J/K move", sidebar.HINTS[5])
        self.assertIn("u unread", sidebar.HINTS[6])
        self.assertIn("? help", sidebar.HINTS[6])

    def test_fit_pads_and_truncates(self):
        self.assertEqual(sidebar.fit("ab", 4), "ab  ")
        self.assertEqual(sidebar.fit("abcdef", 4), "abc…")

    def test_fit_counts_wide_characters(self):
        for text in ("日本語テスト", "日本", "a日b本c"):
            self.assertEqual(sidebar.width(sidebar.fit(text, 5)), 5)

    def test_short_wait_times_at_unit_boundaries(self):
        for elapsed, expected in ((-0.5, "0s"), (0, "0s"), (59.9, "59s"), (60, "1m"),
                                  (3599, "59m"), (3600, "1h"), (86399, "23h"),
                                  (86400, "1d"), (1000 * 86400, "999d+")):
            with self.subTest(elapsed=elapsed):
                self.assertEqual(sidebar.short_duration(elapsed), expected)

    def test_fit_drops_control_characters(self):
        self.assertEqual(sidebar.fit("a\x1b[b\n", 4), "a[b ")


class NewSessionOptions(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.path = d.name + "/config.json"
        self.deck = sidebar.Deck(mock.Mock(), Settings(self.path))
        self.deck.settings.values["symbols"] = "unicode"
        self.deck.open_window = mock.Mock()
        env = mock.patch.dict(os.environ, DECKRAIL_CLAUDE="/bin/claude")
        env.start()
        self.addCleanup(env.stop)

    def press(self, *keys):
        """Press keys, then return the arguments Claude was started with, or None."""
        self.deck.open_window.reset_mock()
        for key in keys:
            self.deck.key(key)
        calls = self.deck.open_window.call_args_list
        self.assertLessEqual(len(calls), 1)
        return calls[0] if calls else None

    def started(self, *args):
        return mock.call(tmux.program("/bin/claude", *args), cwd=None)

    def lines(self, height=24, width=30):
        self.deck.scr = mock.Mock()
        self.deck.scr.getmaxyx.return_value = (height, width)
        with mock.patch.object(self.deck, "c", side_effect=lambda n: n << 8):
            self.deck.draw()
        return {c.args[0]: (c.args[2].strip(), c.args[3]) for c in self.deck.scr.addstr.call_args_list}

    def test_enter_right_away_is_the_same_as_n(self):
        for mode in PERMISSIONS:
            self.deck.settings["permissions"] = mode
            self.assertEqual(self.press("N", "\n"), self.press("n"), mode)
            self.assertIsNone(self.deck.options)

    def test_every_choice_passes_its_option(self):
        modes = [["--permission-mode", mode] if mode else [] for mode, _, _ in PERMISSIONS.values()]
        for m, model in enumerate(["", "opus", "sonnet", "haiku", "fable"]):
            for p, mode in enumerate(modes):
                keys = ["N"] + ["l"] * m + ["j"] + [" "] * p + ["\n"]
                self.assertEqual(self.press(*keys), self.started(*(["--model", model] if model else []) + mode))

    def test_default_permissions_override_the_saved_ones(self):
        self.deck.settings["permissions"] = "never-ask"
        self.assertEqual(self.press("N", "j", "l", "\n"), self.started())

    def test_saved_settings_do_not_change(self):
        self.deck.settings["permissions"] = "edits"
        with open(self.path, encoding="utf-8") as f:
            before = f.read()
        self.assertEqual(self.press("N", "l", "k", "l", "l", "\n"),
                         self.started("--model", "opus", "--permission-mode", "bypassPermissions"))
        with open(self.path, encoding="utf-8") as f:
            self.assertEqual(f.read(), before)
        self.assertEqual(self.press("n"), self.started("--permission-mode", "acceptEdits"))
        self.deck.key("N")  # and the last choices are forgotten
        self.assertEqual(self.deck.options, {"model": "default", "permissions": "edits"})

    def test_escape_starts_nothing(self):
        for key in ("\x1b", "q"):
            with mock.patch.object(tmux, "detach") as detach, mock.patch.object(self.deck, "to_main") as focus:
                self.assertIsNone(self.press("N", "l", "j", "l", key))
                detach.assert_not_called()
                focus.assert_not_called()
            self.assertIsNone(self.deck.options)
        self.assertFalse(os.path.exists(self.path))

    def test_other_keys_stay_on_the_screen(self):
        self.assertIsNone(self.press("N", "1", "n", "x", "/", ","))
        self.assertIsNotNone(self.deck.options)
        self.assertFalse(self.deck.searching)
        self.assertIsNone(self.deck.editing)
        self.press("l", "?", "\x1b")  # help opens over it and comes back to it
        self.assertEqual(self.deck.options["model"], "opus")
        self.assertEqual(self.press("\x1bn"), self.started())  # Option+n is always a plain new session
        self.assertIsNone(self.deck.options)

    def test_never_ask_shows_the_same_warning_as_settings(self):
        self.press("N", "j", "h")
        here = next(v for v in self.lines().values() if "unchecked" in v[0])
        self.press("\x1b")
        self.deck.settings["permissions"] = "never-ask"
        self.deck.key(",")
        self.assertEqual(here, next(v for v in self.lines().values() if "unchecked" in v[0]))
        self.assertEqual(here[1], 2 << 8)  # the alert color

    def test_fits_a_narrow_and_short_sidebar(self):
        self.press("N", "j", "h")
        lines = self.lines(9, 24)
        self.assertEqual([lines[y][0] for y in sorted(lines)],
                         ["New session", "Model", "Claude's default", "Permissions", "‹ Never ask ›",
                          "Runs anything, unch…", "↑↓ choose  ←→ change", "⏎ start  esc cancel"])

    def test_clicking_a_row_changes_it(self):
        self.press("N")
        rows = {text: y for y, (text, _) in self.lines().items()}
        click = (0, 0, rows["Permissions"], 0, sidebar.curses.BUTTON1_PRESSED)
        with mock.patch.object(sidebar.curses, "getmouse", return_value=click, create=True):
            self.assertIsNone(self.press(sidebar.curses.KEY_MOUSE))
        self.assertEqual(self.press("\n"), self.started("--permission-mode", "acceptEdits"))

class StartingPoints(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = temp.name
        self.path = os.path.join(temp.name, "config.json")
        self.deck = sidebar.Deck(mock.Mock(), Settings(self.path))
        self.deck.new = mock.Mock()
        self.deck.say = mock.Mock()

    def save(self, name="Work", model="opus", permissions="auto"):
        return self.deck.save_starting_point(
            name, self.folder, model, permissions
        )

    def test_save_and_reload(self):
        self.assertTrue(self.save())
        self.assertEqual(Settings(self.path)["starting_points"], [
            {
                "name": "Work",
                "folder": self.folder,
                "model": "opus",
                "permissions": "auto",
            }
        ])
        self.deck.new.assert_not_called()

    def test_start_saved_point(self):
        self.save()
        self.assertTrue(self.deck.start_starting_point(0))
        self.deck.new.assert_called_once_with(
            self.folder, model="opus", permissions="auto"
        )

    def test_rename(self):
        self.save()
        self.assertTrue(self.deck.rename_starting_point(0, "Personal"))
        self.assertEqual(
            Settings(self.path)["starting_points"][0]["name"],
            "Personal"
        )

    def test_delete(self):
        self.save()
        self.assertTrue(self.deck.delete_starting_point(0))
        self.assertEqual(Settings(self.path)["starting_points"], [])

    def test_missing_folder(self):
        folder = os.path.join(self.folder, "project")
        os.mkdir(folder)
        self.deck.save_starting_point(
            "Project", folder, "opus", "auto"
        )
        os.rmdir(folder)
        self.assertFalse(self.deck.start_starting_point(0))
        self.deck.new.assert_not_called()
        self.deck.say.assert_called_with("No such folder")

    def test_invalid_config_entry(self):
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump({"starting_points": [
                {"name": "Broken", "model": "unknown"}
            ]}, f)
        settings = Settings(self.path)
        self.assertEqual(settings["starting_points"], [])
        self.assertIn("starting_points", settings.warning)

    def test_broken_entry_preserved_on_save_rename_delete(self):
        self.save("Work")
        good = self.deck.settings["starting_points"][0]
        broken = {"name": "Broken", "model": "unknown"}

        self.deck.settings["starting_points"] = [broken, good]
        self.deck.settings = Settings(self.path)

        self.assertEqual(
            self.deck.starting_point_matches(),
            [(1, good)]
        )

        self.assertTrue(self.save("Personal"))

        with open(self.path, encoding="utf-8") as f:
            items = json.load(f)["starting_points"]

        self.assertEqual(items[0], broken)
        self.assertEqual(items[1], good)
        self.assertEqual(items[2]["name"], "Personal")

        self.assertTrue(self.deck.rename_starting_point(1, "Renamed"))
        self.assertTrue(self.deck.delete_starting_point(2))

        with open(self.path, encoding="utf-8") as f:
            items = json.load(f)["starting_points"]

        self.assertEqual(items[0], broken)
        self.assertEqual(items[1]["name"], "Renamed")
        self.assertEqual(len(items), 2)

    def test_global_new_shortcut_closes_starting_points(self):
        self.deck.key("P")
        self.deck.key("\x1bn")
        self.assertFalse(self.deck.preset_open)
        self.deck.new.assert_called_once()

    def test_global_shortcut_cancels_preset_options(self):
        self.deck.ask = mock.Mock(return_value="Project")
        self.deck.pick_folder = mock.Mock(return_value=self.folder)
        self.deck.key("P")
        self.deck.key("\n")
        self.assertIsNotNone(self.deck.options)

        self.deck.key("\x1bn")

        self.assertFalse(self.deck.preset_open)
        self.assertIsNone(self.deck.options)
        self.assertIsNone(self.deck.preset_draft)
        self.assertEqual(self.deck.settings["starting_points"], [])
        self.deck.new.assert_called_once()

    def test_filter_case_insensitive(self):
        self.save("Backend")
        self.save("Frontend")
        matches = self.deck.starting_point_matches("BACK")
        self.assertEqual(len(matches), 1)
        self.assertEqual(matches[0][1]["name"], "Backend")

    def test_duplicate_name(self):
        self.assertTrue(self.save("Work"))
        self.assertFalse(self.save("work"))
        self.assertEqual(len(self.deck.settings["starting_points"]), 1)

    def test_relative_folder_saved_as_absolute(self):
        self.deck.cwd = mock.Mock(return_value=self.folder)
        os.mkdir(os.path.join(self.folder, "project"))
        self.assertTrue(self.deck.save_starting_point(
            "Project", "project", "opus", "auto"
        ))
        self.assertEqual(
            self.deck.settings["starting_points"][0]["folder"],
            os.path.join(self.folder, "project")
        )

    def test_keyboard_filter_and_start(self):
        self.save("Backend")
        self.save("Frontend")
        self.deck.key("P")
        for char in "front":
            self.deck.key(char)
        self.deck.key("\n")
        self.deck.new.assert_called_once_with(
            self.folder, model="opus", permissions="auto"
        )
        self.assertFalse(self.deck.preset_open)

    def test_keyboard_escape(self):
        self.deck.key("P")
        self.assertTrue(self.deck.preset_open)
        self.deck.key("\x1b")
        self.assertFalse(self.deck.preset_open)
        self.deck.new.assert_not_called()

    def test_never_ask_warning(self):
        self.save(permissions="never-ask")
        self.deck.key("P")
        self.deck.scr.getmaxyx.return_value = (24, 30)
        with mock.patch.object(self.deck, "c", return_value=0):
            self.deck.draw()
        lines = [
            call.args[2]
            for call in self.deck.scr.addstr.call_args_list
        ]
        self.assertTrue(any("NEVER ASK" in line for line in lines))


    def test_keyboard_create(self):
        self.deck.ask = mock.Mock(return_value="Project")
        self.deck.pick_folder = mock.Mock(return_value=self.folder)
        self.deck.key("P")
        self.deck.key("\n")
        self.assertIsNotNone(self.deck.options)
        self.deck.key("l")
        self.deck.key("\n")
        items = Settings(self.path)["starting_points"]
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["name"], "Project")
        self.assertEqual(items[0]["model"], "opus")
        self.deck.new.assert_not_called()

    def test_keyboard_cancel_creation(self):
        self.deck.ask = mock.Mock(return_value="Project")
        self.deck.pick_folder = mock.Mock(return_value=self.folder)
        self.deck.key("P")
        self.deck.key("\n")
        self.deck.key("\x1b")
        self.assertEqual(self.deck.settings["starting_points"], [])
        self.assertIsNone(self.deck.preset_draft)
        self.deck.new.assert_not_called()

    def test_keyboard_rename(self):
        self.save()
        self.deck.ask = mock.Mock(return_value="Renamed")
        self.deck.key("P")
        self.deck.key(sidebar.curses.KEY_DOWN)
        self.deck.key("\t")
        self.assertEqual(
            self.deck.settings["starting_points"][0]["name"],
            "Renamed"
        )

    def test_keyboard_delete_confirmation(self):
        self.save()
        self.deck.ask = mock.Mock(side_effect=["n", "y"])
        self.deck.key("P")
        self.deck.key(sidebar.curses.KEY_DOWN)
        self.deck.key("\x04")
        self.assertEqual(len(self.deck.settings["starting_points"]), 1)
        self.deck.key("\x04")
        self.assertEqual(self.deck.settings["starting_points"], [])

    def test_keyboard_missing_folder(self):
        folder = os.path.join(self.folder, "removed")
        os.mkdir(folder)
        self.deck.save_starting_point("Removed", folder, "opus", "auto")
        os.rmdir(folder)
        self.deck.key("P")
        self.deck.key(sidebar.curses.KEY_DOWN)
        self.deck.key("\n")
        self.deck.new.assert_not_called()
        self.assertTrue(self.deck.preset_open)
        self.deck.say.assert_called_with("No such folder")


class ITerm2Focus(unittest.TestCase):
    def test_matching_session_is_focused(self):
        with mock.patch.object(terminals.sys, "platform", "darwin"), \
             mock.patch.object(terminals, "run", return_value=mock.Mock(stdout="ok\n")) as call:
            self.assertTrue(terminals.iterm2("/dev/ttys003"))
        call.assert_called_once_with(
            "osascript", "-e", terminals.ITERM2, "/dev/ttys003"
        )
        self.assertIn('if application "iTerm2" is not running', terminals.ITERM2)
        self.assertIn('if tty of s is (item 1 of argv)', terminals.ITERM2)
        self.assertIn('select t', terminals.ITERM2)
        self.assertIn('select s', terminals.ITERM2)

    def test_no_matching_session_or_app_not_running(self):
        with mock.patch.object(terminals.sys, "platform", "darwin"), \
             mock.patch.object(terminals, "run", return_value=mock.Mock(stdout="no\n")):
            self.assertFalse(terminals.iterm2("/dev/ttys003"))

    def test_other_platform_never_calls_osascript(self):
        with mock.patch.object(terminals.sys, "platform", "linux"), \
             mock.patch.object(terminals, "run") as call:
            self.assertFalse(terminals.iterm2("/dev/ttys003"))
            call.assert_not_called()

    def test_registered_in_terminal_adapters(self):
        self.assertIn(terminals.iterm2, terminals.TERMINALS)


class FolderCompletion(unittest.TestCase):
    def test_directory_only_matches_and_common_prefix(self):
        with tempfile.TemporaryDirectory() as root:
            for name in ("project one", "project two", "solo"):
                os.mkdir(os.path.join(root, name))
            with open(os.path.join(root, "single-file"), "w"):
                pass
            base = root + os.sep
            self.assertEqual(sidebar.complete_folder(base + "pro"), base + "project ")
            self.assertEqual(sidebar.complete_folder(base + "project o"), base + "project one" + os.sep)
            self.assertEqual(sidebar.complete_folder(base + "s"), base + "solo" + os.sep)
            self.assertEqual(sidebar.complete_folder(base + "missing"), base + "missing")
            self.assertEqual(sidebar.complete_folder(base + "missing" + os.sep), base + "missing" + os.sep)
            with mock.patch.dict(os.environ, {"HOME": root, "USERPROFILE": root}):
                self.assertEqual(sidebar.complete_folder("~/sol"), "~/solo/")
                self.assertEqual(sidebar.complete_folder("~"), "~" + os.sep)

    def test_windows_slashes_and_case(self):
        entries = [mock.Mock(), mock.Mock()]
        entries[0].name, entries[0].is_dir.return_value = "Projects", True
        entries[1].name, entries[1].is_dir.return_value = "profile.txt", False
        scan = mock.MagicMock()
        scan.__enter__.return_value = entries
        with mock.patch.object(sidebar.os, "path", ntpath), mock.patch.object(sidebar.os, "scandir", return_value=scan) as scandir:
            self.assertEqual(sidebar.complete_folder(r"C:\work\PRO"), "C:\\work\\Projects\\")
            scandir.assert_called_with(r"C:\work")
            self.assertEqual(sidebar.complete_folder("C:/work/pro"), "C:/work/Projects/")
            scandir.assert_called_with("C:/work")

    def test_prompt_tab_only_when_completion_is_enabled(self):
        screen = mock.Mock()
        screen.getmaxyx.return_value = (20, 80)
        # Windows translates the Tab console event into the same string as curses.
        win_screen = wincurses.Screen()
        record = wincurses.InputRecord(type=wincurses.KEY_EVENT)
        record.event.key = wincurses.KeyEvent(down=True, key=0x09, char="\t")
        tab = win_screen.translate(record)
        self.assertEqual(tab, "\t")
        deck = object.__new__(sidebar.Deck)
        deck.scr, deck.draw, deck.put = screen, mock.Mock(), mock.Mock()
        with tempfile.TemporaryDirectory() as d:
            deck.settings = Settings(os.path.join(d, "config.json"))
            deck.settings.values["symbols"] = "unicode"
            complete = mock.Mock(return_value="~/project/")
            screen.get_wch.side_effect = [tab, "\n"]
            self.assertEqual(deck.ask("Folder", "~/pro", complete), "~/project/")
            complete.assert_called_once_with("~/pro")
            screen.get_wch.side_effect = [tab, "\n"]
            self.assertEqual(deck.ask("Name", "untouched"), "untouched")
            screen.get_wch.side_effect = [tab, "\x1b", sidebar.curses.error("no input")]
            self.assertIsNone(deck.ask("Folder", "~/pro", complete))
            screen.timeout.assert_called_with(250)


class Branching(unittest.TestCase):
    def branch(self, **row):
        deck = sidebar.Deck(None)
        deck.open_window = mock.Mock()
        deck.branch(dict({"kind": "claude", "sid": "abc", "cwd": os.path.dirname(__file__) or "."}, **row))
        return deck

    def test_opens_a_forked_copy_in_the_same_folder(self):
        deck = self.branch()
        args, kwargs = deck.open_window.call_args
        self.assertIn("--fork-session", " ".join(args[0]))
        self.assertIn("abc", " ".join(args[0]))
        self.assertEqual(kwargs["cwd"], os.path.dirname(__file__) or ".")

    def test_says_why_it_cannot(self):
        for row, message in (({"kind": "shell"}, "Shells can't be branched"), ({"sid": None}, "No session id yet"),
                             ({"cwd": None}, "Folder unknown"), ({"cwd": "/no/such/folder"}, "No such folder")):
            deck = self.branch(**row)
            deck.open_window.assert_not_called()
            self.assertEqual(deck.msg, message)


class BringingIn(unittest.TestCase):
    """A session from another window. Nothing here touches a real process."""

    WINDOWS = False
    PID = 4242

    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.folder = os.path.join(d.name, "project")
        os.mkdir(self.folder)
        os.makedirs(os.path.join(d.name, "projects", "any"))
        self.transcript = os.path.join(d.name, "projects", "any", "abc-1.jsonl")
        with open(self.transcript, "w"):
            pass
        self.now = 1000.0
        self.live = {self.PID: {"pid": self.PID, "sessionId": "abc-1", "startedAt": 5000000, "cwd": self.folder, "tty": "ttys001",
                                "kind": "interactive", "entrypoint": "cli", "name": "api", "nameSource": "user", "status": "idle"}}
        self.born = 4998000        # when the process with that number started
        self.ends = True           # whether it ends when asked to
        self.windows = []          # deckrail's own
        self.opened, self.labels, self.events = [], [], []
        self.deck = sidebar.Deck(mock.Mock(), Settings(d.name + "/config.json"))
        self.deck.scr.getmaxyx.return_value = (30, 30)
        self.deck.ask = mock.Mock(side_effect=self.answer)
        self.reply, self.meanwhile = "y", lambda: None
        for target, name, new in (
                (claude, "WINDOWS", self.WINDOWS), (tmux, "WINDOWS", self.WINDOWS),
                (tmux, "SCOPE", "-w"), (tmux, "ui", mock.Mock()), (tmux, "sessions", self.sessions),
                (tmux, "split_pane_id", lambda: ""),
                (claude, "live_sessions", lambda processes: {pid: dict(s) for pid, s in self.live.items()}),
                (claude, "started", lambda pid: self.born), (claude, "ended", lambda s: self.PID not in self.live),
                (claude.os, "kill", self.kill), (windows, "parents", lambda: {}),
                (sidebar.time, "monotonic", lambda: self.now)):
            patch = mock.patch.object(target, name, new)
            patch.start()
            self.addCleanup(patch.stop)
        env = mock.patch.dict(os.environ, CLAUDE_CONFIG_DIR=d.name, DECKRAIL_CLAUDE="/bin/claude")
        env.start()
        self.addCleanup(env.stop)
        self.poll()
        self.deck.cursor = "p%d" % self.PID

    def answer(self, prompt):
        self.meanwhile()
        return self.reply

    def kill(self, pid, sig):
        self.events.append((pid, sig))
        if self.ends:
            self.live.pop(pid, None)

    def sessions(self, *args):
        if args[0] == "new-window":
            self.events.append("open")
            self.opened.append(args)
            self.windows = [window("@9", 77)]
            return mock.Mock(stdout="@9\n", returncode=0)
        if "@label" in args or "@carried" in args:
            self.labels.append((args[-2], args[-1]))
        return mock.Mock(stdout="\n".join(self.windows), returncode=0)

    def poll(self, seconds=1):
        self.now += seconds
        self.deck.refresh()
        self.deck.keep_bringing()

    def screen(self):
        self.deck.scr.addstr.reset_mock()
        with mock.patch.object(self.deck, "c", return_value=0):
            self.deck.draw()
        rows = {c.args[0]: c.args[2].strip() for c in self.deck.scr.addstr.call_args_list}
        return " ".join(rows[y] for y in sorted(rows))

    def assert_left_alone(self, message):
        self.poll()
        self.assertEqual((self.events, self.opened), ([], []))
        self.assertIn(self.PID, self.live)
        self.assertEqual(self.deck.msg, message)
        self.assertIsNone(self.deck.bringing)

    def assert_opened(self):
        self.assertEqual(len(self.opened), 1)
        args = self.opened[0]
        self.assertEqual(args[args.index("-c") + 1], self.folder)
        self.assertEqual(list(args[-len(tmux.program("x")):]), tmux.program("/bin/claude", "--resume", "abc-1")[-len(tmux.program("x")):])
        self.assertNotIn("--fork-session", " ".join(args))
        self.assertEqual(self.labels, [("@label", "api")])


class BringingInElsewhere(BringingIn):
    """macOS and Linux, where deckrail can ask a process to end."""

    def test_only_a_name_someone_chose_is_kept_as_theirs(self):
        first = self.live[self.PID]
        for source, option in (("user", "@label"), ("auto", "@carried"), (None, "@carried")):
            self.live[self.PID] = dict(first, nameSource=source)
            self.windows, self.labels = [], []
            self.poll()
            self.deck.cursor = "p%d" % self.PID
            self.deck.key("i")
            self.poll()
            self.assertEqual(self.labels, [(option, "api")])

    def test_an_idle_session(self):
        self.deck.key("i")
        self.assertEqual(self.events, [(self.PID, claude.signal.SIGTERM)])
        self.poll()
        self.assertEqual(self.events, [(self.PID, claude.signal.SIGTERM), "open"])  # first gone, then opened
        self.assert_opened()
        self.live[77] = dict(pid=77, sessionId="abc-1", cwd=self.folder, name="api", status="idle")
        self.poll()
        self.assertIsNone(self.deck.bringing)
        self.assertEqual([(r["section"], r["name"]) for r in self.deck.rows], [("Sessions", "api")])

    def test_it_waits_until_the_other_one_is_gone(self):
        self.ends = False
        self.deck.key("i")
        self.poll()
        self.poll()
        self.assertEqual(self.opened, [])
        self.assertIn("Waiting for it to end.", self.screen())
        self.live.clear()
        self.poll()
        self.assert_opened()

    def test_saying_no(self):
        for self.reply in ("n", "", None):
            self.deck.key("i")
            self.assert_left_alone("")

    def test_sessions_that_are_not_idle(self):
        for status, message in (("busy", "It's still working"), ("waiting", "It's waiting for an answer"),
                                ("blocked", "It's waiting for an answer"), ("shell", "It isn't idle"),
                                (None, "It isn't idle")):
            self.live[self.PID]["status"] = status
            self.deck.key("i")
            self.assert_left_alone(message)
        self.deck.ask.assert_not_called()

    def test_what_changes_while_the_question_is_on_screen(self):
        def change(**values):
            return lambda: self.live[self.PID].update(values)
        for self.meanwhile, message in ((change(status="busy"), "It's still working"),
                                        (change(status="waiting"), "It's waiting for an answer"),
                                        (change(status="idle", sessionId="def-2"), "It changed, so it stays there")):
            self.live[self.PID].update(status="idle")
            self.deck.key("i")
            self.assert_left_alone(message)

    def test_a_session_that_ends_during_the_question(self):
        self.meanwhile = self.live.clear
        self.deck.key("i")
        self.poll()
        self.assertEqual(self.events, [])
        self.assertEqual(self.deck.msg, "It isn't running any more")

    def test_a_process_id_that_now_belongs_to_something_else(self):
        for self.born in (5000000 + claude.START_MARGIN + 1, None):
            self.deck.key("i")
            self.assert_left_alone("Can't tell if that's still its process")
        self.deck.ask.assert_not_called()
        self.born = 4998000
        self.meanwhile = lambda: setattr(self, "born", 9000000)  # reused while the question was on screen
        self.deck.key("i")
        self.assert_left_alone("Can't tell if that's still its process")

    def test_a_process_that_does_not_end_in_time(self):
        self.ends = False
        self.deck.key("i")
        self.poll(sidebar.END_TIMEOUT - 1)
        self.assertIsNotNone(self.deck.bringing)
        self.poll(2)
        self.assertEqual(self.events, [(self.PID, claude.signal.SIGTERM)])  # asked once, and never by force
        self.assertIn("It hasn't ended, so it stays there", self.deck.msg)
        self.assertIn("claude --resume abc-1", self.deck.msg)
        self.live.clear()  # it ends much later: nothing opens
        self.poll()
        self.assertEqual(self.opened, [])

    def test_escape_stops_the_wait_and_says_how_to_get_it_back(self):
        self.ends = False
        self.deck.key("i")
        self.deck.key("\x1b")
        self.live.clear()
        self.poll()
        self.assertEqual(self.opened, [])
        self.assertIn("claude --resume abc-1", self.screen())

    def test_an_end_request_that_is_refused(self):
        with mock.patch.object(claude.os, "kill", side_effect=PermissionError):
            self.deck.key("i")
        self.assert_left_alone("Can't end it, so it stays there")

    def test_failing_to_open_says_how_to_get_it_back(self):
        self.deck.key("i")
        with mock.patch.object(self.deck, "open_window", return_value=None):
            self.poll()
        self.assertIn("It didn't open here", self.deck.msg)
        self.assertIn("claude --resume abc-1", self.deck.msg)
        self.assertIsNone(self.deck.bringing)

    def test_a_resume_that_exits_says_how_to_get_it_back(self):
        for left in ([window("@9", 77, dead="1")], []):
            self.live[self.PID] = dict(self.live.get(self.PID) or self.first)
            self.first = dict(self.live[self.PID])
            self.windows = []
            self.poll()
            self.deck.cursor = "p%d" % self.PID
            self.deck.key("i")
            self.poll()
            self.windows = left
            self.poll()
            self.assertIn("claude --resume abc-1", self.deck.msg)
            self.assertIsNone(self.deck.bringing)

    def test_a_conversation_that_already_runs_somewhere_else_is_not_opened_again(self):
        self.live[5] = dict(self.live[self.PID], pid=5)
        self.deck.key("i")
        self.poll()
        self.assertEqual(self.opened, [])
        self.assertEqual(self.deck.msg, "It's open somewhere else too")

    def test_nothing_is_ended_that_could_not_be_resumed(self):
        os.remove(self.transcript)
        self.deck.key("i")
        self.assert_left_alone("Nothing to resume yet")
        for cwd in (None, os.path.join(self.folder, "gone")):
            self.live[self.PID]["cwd"] = cwd
            self.deck.key("i")
            self.assert_left_alone("No such folder")

    def test_only_sessions_from_other_windows(self):
        self.deck.bring({"win": "@1", "section": "Sessions"})
        self.assertEqual(self.deck.msg, "It's already open here")
        self.deck.bring({"win": None, "section": "Background"})
        self.assertEqual(self.deck.msg, "Press Enter to open it")
        self.deck.cursor = "section:Other windows"
        self.deck.key("i")
        self.assertEqual(self.deck.msg, "Choose a session first")

    def test_a_placeholder_name_is_not_kept(self):
        self.live[self.PID].update(name="New session", nameSource="derived")
        self.deck.key("i")
        self.poll()
        self.assertEqual((len(self.opened), self.labels), (1, []))

    def test_the_question_and_help_fit_the_sidebar(self):
        self.deck.key("i")
        question = self.deck.ask.call_args.args[0]
        self.assertEqual(sidebar.fit(" " + question, 29).rstrip(), " " + question)
        self.assertIn("i bring in", str(sidebar.HELP))


class BringingInOnWindows(BringingIn):
    """Nothing can be ended gently there, so the user closes the other window."""

    WINDOWS = True

    def test_it_opens_once_the_user_closed_the_other_one(self):
        self.deck.key("i")
        self.poll(60)
        self.assertEqual((self.events, self.opened), ([], []))
        self.assertIn("Close it in its window and it opens here. Esc cancels", self.screen())
        self.live.clear()
        self.poll()
        self.assertEqual(self.events, ["open"])
        self.assert_opened()

    def test_escape_quitting_and_time_stop_the_wait(self):
        for stop in (lambda: self.deck.key("\x1b"), lambda: self.deck.key("q"),
                     lambda: self.poll(sidebar.CLOSE_TIMEOUT + 1)):
            closed = dict(self.live)
            self.deck.key("i")
            self.assertTrue(self.deck.waiting())
            with mock.patch.object(tmux, "detach"):
                stop()
            self.assertIsNone(self.deck.bringing)
            self.live.clear()
            self.poll()
            self.assertEqual(self.opened, [])
            self.live.update(closed)
            self.poll()
            self.deck.cursor = "p%d" % self.PID

    def test_leaving_the_sidebar_stops_the_wait(self):
        self.deck.focused = False  # the last poll can be older than the key
        self.deck.key("i")
        self.poll()
        self.assertTrue(self.deck.waiting())
        self.deck.focused = False  # the next one saw the focus go to a session
        self.assert_left_alone("You left the sidebar, so deckrail stopped waiting")
        self.live.clear()
        self.poll()
        self.assertEqual(self.opened, [])

    def test_another_conversation_in_that_window_stops_the_wait(self):
        self.deck.key("i")
        self.live[self.PID]["sessionId"] = "def-2"
        self.assert_left_alone("There's another conversation in that window now")

    def test_a_working_session_is_left_alone(self):
        self.live[self.PID]["status"] = "busy"
        self.deck.key("i")
        self.assert_left_alone("It's still working")

    def test_deckrail_never_ends_a_process(self):
        self.assertFalse(claude.end({"pid": self.PID}))
        self.assertEqual(self.events, [])


del BringingIn  # only a base for the two above


class ProcessIdentity(unittest.TestCase):
    def ps(self, out):
        return mock.patch.object(claude, "run", return_value=mock.Mock(stdout=out))

    def test_start_time_from_ps(self):
        for out, seconds in (("      05", None), ("   00:05\n", 5), ("01:02:03\n", 3723), ("2-01:02:03\n", 176523), ("", None)):
            with mock.patch.object(claude, "WINDOWS", False), self.ps(out), \
                 mock.patch.object(claude.time, "time", return_value=1000000.0):
                self.assertEqual(claude.started(7), seconds and (1000000 - seconds) * 1000)

    def test_files_that_cannot_prove_which_process_they_mean(self):
        with mock.patch.object(claude, "started", return_value=1000):
            self.assertTrue(claude.same_process({"pid": 7, "startedAt": 1500}))
            for s in ({"pid": 7}, {"pid": 7, "startedAt": "1500"}, {"pid": 0, "startedAt": 1500}, {"startedAt": 1500},
                      {"pid": -7, "startedAt": 1500}, {"pid": True, "startedAt": 1500}):  # 0 and -7 mean whole groups
                self.assertFalse(claude.same_process(s), s)

    def test_a_number_given_away_within_a_minute(self):
        s = {"pid": 7, "startedAt": 1000000}
        with mock.patch.object(claude, "WINDOWS", True):
            for born, same in ((998000, True), (1001000, True), (1051000, False)):
                with mock.patch.object(windows, "created", return_value=born):
                    self.assertEqual(claude.same_process(s), same)
                    self.assertEqual(claude.Processes().tty(s), "" if same else None)
                    self.assertEqual(claude.ended(s), not same)

    def test_gone_only_when_sure(self):
        with mock.patch.object(claude, "WINDOWS", False):
            for error, out, want in ((None, "/bin/claude\n", False), (None, "", False), (None, "vim\n", True),
                                     (ProcessLookupError, "", True), (PermissionError, "", True)):
                with mock.patch.object(claude.os, "kill", side_effect=error) as kill, self.ps(out):
                    self.assertEqual(claude.ended({"pid": 7}), want, (error, out))
                kill.assert_called_once_with(7, 0)

    @unittest.skipIf(tmux.WINDOWS, "needs ps and signals")
    def test_a_real_process(self):
        child = subprocess.Popen(["/bin/sh", "-c", "read x", "claude"], stdin=subprocess.PIPE)
        self.addCleanup(child.stdin.close)
        s = {"pid": child.pid, "startedAt": time.time() * 1000}
        self.assertTrue(claude.same_process(s))
        self.assertFalse(claude.same_process(dict(s, startedAt=s["startedAt"] - 3600000)))
        self.assertFalse(claude.ended(s))
        self.assertTrue(claude.end(s))
        child.wait(10)
        self.assertTrue(claude.ended(s))
        self.assertFalse(claude.same_process(s))


class Version(unittest.TestCase):
    def test_parse(self):
        for text, want in (("tmux 3.4", (3, 4)), ("tmux 3.8a", (3, 8)), ("tmux next-3.7", (3, 7)), ("tmux master", None)):
            self.assertEqual(tmux.parse_version(text), want)


class Programs(unittest.TestCase):
    def test_a_program_replaces_the_shell_in_its_pane(self):
        with mock.patch.object(tmux, "WINDOWS", False):
            self.assertEqual(tmux.program("/my apps/claude", "--resume"), ["exec '/my apps/claude' --resume"])
        with mock.patch.object(tmux, "WINDOWS", True):
            self.assertEqual(tmux.program("C:\\my apps\\claude.exe", "--resume"),
                             ["--", "C:\\my apps\\claude.exe", "--resume"])
            shell = tmux.program("C:\\Program Files (x86)\\it's\\claude.exe", "--resume")
            self.assertEqual(shell[:4], ["--", "powershell", "-NoProfile", "-EncodedCommand"])
            self.assertEqual(base64.b64decode(shell[4]).decode("utf-16-le"),
                             "& 'C:\\Program Files (x86)\\it''s\\claude.exe' '--resume'; exit $LASTEXITCODE")

    def test_windows_detaches_until_the_window_is_gone(self):
        attached, ignore = ["/dev/pts/7: deck [80x24]"], [True, True, False]

        def ui(*args):
            if args[0] == "detach-client" and not ignore.pop(0):
                attached[:] = ["/dev/pts/9: deck [80x24]"]  # reopened: not ours to close
            return mock.Mock(stdout="\n".join(attached))

        with mock.patch.object(tmux, "WINDOWS", True), mock.patch.object(tmux, "ui", ui), \
             mock.patch.object(tmux.time, "sleep"):
            tmux.detach()
        self.assertEqual(ignore, [])

    def test_the_session_nearest_a_pane_is_its_own(self):
        parent = {2: 1, 3: 2, 4: 3, 9: 8, 8: 9}  # 8 and 9 are a loop, from reused numbers
        self.assertEqual(windows.descendant(1, [4, 3, 9], parent), 3)
        self.assertIsNone(windows.descendant(7, [4, 9], parent))

    @unittest.skipUnless(tmux.WINDOWS, "Windows only")
    def test_windows_processes(self):
        child = subprocess.Popen([sys.executable, "-c", "input()"], stdin=subprocess.PIPE)
        now = time.time() * 1000
        self.assertLess(abs(windows.created(child.pid) - now), 30000)
        self.assertEqual(windows.descendant(os.getpid(), [child.pid], windows.parents()), child.pid)
        procs = claude.Processes()
        self.assertEqual(procs.tty({"pid": child.pid, "startedAt": now + 500}), "")
        self.assertIsNone(procs.tty({"pid": child.pid, "startedAt": now - 3600000}))  # a reused number
        child.communicate(b"\n")
        self.assertIsNone(windows.created(child.pid))


class WindowsScreen(unittest.TestCase):
    def setUp(self):
        self.screen = wincurses.Screen()

    def key(self, char="\0", key=0, down=True, control=0):
        record = wincurses.InputRecord(type=wincurses.KEY_EVENT)
        record.event.key = wincurses.KeyEvent(down=down, key=key, char=char, control=control)
        return self.screen.translate(record)

    def click(self, buttons, y=3, flags=0):
        record = wincurses.InputRecord(type=wincurses.MOUSE_EVENT)
        record.event.mouse = wincurses.MouseEvent(x=1, y=y, buttons=buttons, flags=flags)
        got = self.screen.translate(record)
        return got and wincurses.getmouse()[2::2]

    def test_keys(self):
        self.assertEqual([self.key("a"), self.key("\r"), self.key("\x1b"), self.key("é")], ["a", "\n", "\x1b", "é"])
        self.assertEqual(self.key(key=0x26), wincurses.KEY_UP)
        self.assertIsNone(self.key("a", down=False))
        self.assertIsNone(self.key(key=0x10))                    # Shift alone
        self.assertEqual(self.key("○", key=0x12, down=False), "○")  # pasted

    def test_mouse(self):
        self.assertEqual(self.click(1), (3, wincurses.BUTTON1_PRESSED))
        self.assertIsNone(self.click(1, flags=1))                # moving with the button held
        self.assertEqual(self.click(0, y=5), (5, wincurses.BUTTON1_RELEASED))
        self.assertIsNone(self.click(0))
        self.assertEqual(self.click(1), (3, wincurses.BUTTON1_PRESSED))
        self.assertEqual(self.click(0x00780000, flags=4)[1], wincurses.BUTTON4_PRESSED)
        self.assertEqual(self.click(0xff880000, flags=4)[1], wincurses.BUTTON5_PRESSED)

    def test_only_changed_rows_are_drawn(self):
        wincurses.init_pair(5, 231, 25)
        self.screen.addstr(0, 0, "one", wincurses.color_pair(5) | wincurses.A_BOLD)
        self.screen.addstr(1, 0, "two")
        first = self.screen.frame((3, 20))
        self.assertIn("\x1b[1;1H\x1b[0;1;38;5;231;48;5;25mone", first)
        self.assertIn("two", first)
        self.assertEqual(self.screen.frame((3, 20)), "")
        self.screen.erase()
        self.screen.addstr(1, 0, "two")
        self.assertEqual(self.screen.frame((3, 20)), "\x1b[1;1H\x1b[0m\x1b[K")
        self.assertIn("two", self.screen.frame((3, 21)))         # a new size redraws everything

    def test_unget_wch_and_ungetch_return_keys_before_reading_console(self):
        self.addCleanup(wincurses.pending.clear)
        self.screen.console = mock.Mock()
        wincurses.unget_wch("a")
        wincurses.ungetch(wincurses.KEY_DOWN)
        self.assertEqual(self.screen.get_wch(), wincurses.KEY_DOWN)
        self.assertEqual(self.screen.get_wch(), "a")
        self.screen.console.read.assert_not_called()

    def test_alt_modified_characters_keep_escape_prefix(self):
        left_alt, right_alt, left_ctrl = 0x0002, 0x0001, 0x0008
        numlock, capslock = 0x0020, 0x0080
        # LEFT_ALT_PRESSED with digit and n
        self.assertEqual(self.key("1", key=0x31, control=left_alt), "\x1b1")
        self.assertEqual(self.key("n", key=0x4e, control=left_alt), "\x1bn")
        # RIGHT_ALT_PRESSED with digit
        self.assertEqual(self.key("1", key=0x31, control=right_alt), "\x1b1")
        # AltGr (RIGHT_ALT_PRESSED | LEFT_CTRL_PRESSED) must not be prefixed
        self.assertEqual(self.key("@", key=0x51, control=right_alt | left_ctrl), "@")
        # Pasted Alt key-up event must not be prefixed
        self.assertEqual(self.key("○", key=0x12, down=False, control=left_alt), "○")
        # Lock modifier bits alongside Alt must still preserve the Escape prefix
        self.assertEqual(self.key("1", key=0x31, control=left_alt | numlock | capslock), "\x1b1")


class Doctor(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = temp.name
        self.config_dir = os.path.join(self.home, "config", "deckrail")
        self.state_dir = os.path.join(self.home, "state", "deckrail")
        self.config = os.path.join(self.config_dir, "config.json")
        self.log = os.path.join(self.state_dir, "sidebar.log")
        self.bin = os.path.join(self.home, "bin")
        os.mkdir(self.bin)
        self.exe = ".exe" if tmux.WINDOWS else ""
        for name in ("tmux", "claude"):
            path = os.path.join(self.bin, name + self.exe)
            with open(path, "w") as f:
                f.write("#!/bin/sh\nexit 99\n")
            os.chmod(path, 0o755)
        env = mock.patch.dict(os.environ, {
            "HOME": self.home, "USERPROFILE": self.home, "XDG_CONFIG_HOME": os.path.join(self.home, "config"),
            "XDG_STATE_HOME": os.path.join(self.home, "state"), "PATH": self.bin,
            "DECKRAIL_CLAUDE": os.path.join(self.bin, "claude" + self.exe),
        })
        env.start()
        self.addCleanup(env.stop)
        if sys.platform == "darwin":
            # Keep the mac-only Option key check out of the platform-independent tests below.
            platform = mock.patch.object(sys, "platform", "linux")
            platform.start()
            self.addCleanup(platform.stop)

    def run_doctor(self, version="tmux 3.4", exit_code=0):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), \
             mock.patch.object(tmux, "run", return_value=mock.Mock(stdout=version, returncode=exit_code)) as run, \
             mock.patch.object(cli, "Settings", side_effect=AssertionError("doctor must not construct Settings")), \
             mock.patch.object(cli, "start", side_effect=AssertionError("doctor must not start sessions")), \
             mock.patch.object(tmux, "ui", side_effect=AssertionError("doctor must not use tmux sessions")), \
             mock.patch.object(tmux, "sessions", side_effect=AssertionError("doctor must not use tmux sessions")):
            status = cli.main(["doctor"])
        self.assertEqual(len(out.getvalue().splitlines()), 5)
        for call in run.call_args_list:
            self.assertEqual(call.args, ("tmux", "-V"))
        return status, out.getvalue()

    def test_missing_config_and_log_are_normal_and_not_created(self):
        status, out = self.run_doctor()
        self.assertEqual(status, 0)
        self.assertIn("OK tmux:", out)
        self.assertIn("OK Claude Code:", out)
        self.assertIn("OK config.json:", out)
        self.assertIn("defaults", out)
        self.assertIn("OK sidebar.log:", out)
        self.assertFalse(os.path.exists(self.config_dir))
        self.assertFalse(os.path.exists(self.state_dir))

    def test_shows_the_shortcuts_in_use(self):
        option = "Alt+" if tmux.WINDOWS else "Option+"
        self.assertIn("OK shortcuts: new {0}n, find {0}/, focus {0}s, sessions {0}1-9\n".format(option),
                      self.run_doctor()[1])
        os.makedirs(self.config_dir)
        for text, shown, problem in (
                ('{"shortcuts": {"new": "g", "find": "off", "sessions": "off"}}',
                 "new {0}g, find off, focus {0}s, sessions off", ""),
                ('{"shortcuts": {"new": "b"}, "width": 1}',
                 "new {0}n, find {0}/, focus {0}s, sessions {0}1-9", "width, shortcuts.new"),
                ('{"shortcuts": 1}', "new {0}n, find {0}/, focus {0}s, sessions {0}1-9", "shortcuts"),
                ("[]", "new {0}n, find {0}/, focus {0}s, sessions {0}1-9", "")):
            with self.subTest(text=text):
                with open(self.config, "w") as f:
                    f.write(text)
                _, out = self.run_doctor()
                self.assertIn("OK shortcuts: " + shown.format(option) + "\n", out)
                if problem:
                    self.assertIn("FAIL config.json: invalid settings: " + problem + " (", out)

    def test_all_problems_reported_without_changes(self):
        os.unlink(os.path.join(self.bin, "tmux" + self.exe))
        os.unlink(os.path.join(self.bin, "claude" + self.exe))
        os.makedirs(self.config_dir)
        os.makedirs(self.state_dir)
        with open(self.config, "w") as f:
            f.write("{")
        with open(self.log, "w") as f:
            f.write("synthetic crash detail")
        status, out = self.run_doctor()
        self.assertEqual(status, 1)
        for label in ("tmux", "Claude Code", "config.json", "sidebar.log"):
            self.assertIn("FAIL " + label + ":", out)
        self.assertIn(self.log, out)
        self.assertNotIn("synthetic crash detail", out)
        self.assertEqual(os.listdir(self.config_dir), ["config.json"])
        self.assertEqual(os.listdir(self.state_dir), ["sidebar.log"])
        with open(self.config) as f:
            self.assertEqual(f.read(), "{")
        with open(self.log) as f:
            self.assertEqual(f.read(), "synthetic crash detail")

    def test_unusable_tmux_version(self):
        for version, code in (("tmux 3.3", 0), ("unknown", 0), ("", 1)):
            with self.subTest(version=version, code=code):
                status, out = self.run_doctor(version, code)
                self.assertEqual(status, 1)
                self.assertIn("FAIL tmux:", out)
                self.assertIn("OK Claude Code:", out)

    def test_config_invalid_and_valid(self):
        os.makedirs(self.config_dir)
        os.makedirs(self.state_dir)
        with open(self.log, "w"):
            pass
        for data, expected in ((b"[]", 1), (b'{"width": 2}', 1), (b"\xff", 1), (b'{"width": 30}', 0)):
            with self.subTest(data=data):
                with open(self.config, "wb") as f:
                    f.write(data)
                status, out = self.run_doctor()
                self.assertEqual(status, expected)
                self.assertIn(("OK" if not expected else "FAIL") + " config.json:", out)
                self.assertIn("OK sidebar.log:", out)
                with open(self.config, "rb") as f:
                    self.assertEqual(f.read(), data)
                self.assertFalse(os.path.exists(self.config + ".broken"))

    def test_config_and_log_directories_are_reported_as_problems(self):
        os.makedirs(self.config)
        os.makedirs(self.log)
        status, out = self.run_doctor()
        self.assertEqual(status, 1)
        self.assertIn("FAIL config.json:", out)
        self.assertIn("FAIL sidebar.log:", out)
        self.assertTrue(os.path.isdir(self.config))
        self.assertTrue(os.path.isdir(self.log))

    def run_mac_doctor(self, term_program="Apple_Terminal", lc_terminal="", domains=None,
                      defaults_rc=0, defaults_exc=None):
        """Run doctor as on macOS with fake preferences only (never the real machine's)."""
        domains = domains or {}
        calls = []

        def fake_run(args, **kwargs):
            calls.append(args)
            self.assertEqual(args[:2], ["defaults", "export"])
            self.assertEqual(args[3], "-")  # stdout only; doctor must never write defaults
            domain = args[2]
            if defaults_exc is not None:
                raise defaults_exc
            if defaults_rc or domain not in domains:
                return mock.Mock(returncode=defaults_rc or 1, stdout=b"")
            value = domains[domain]
            return mock.Mock(returncode=0, stdout=value if isinstance(value, bytes) else plistlib.dumps(value))

        def fake_which(name, *args, **kwargs):
            if name == "tmux":
                return os.path.join(self.bin, "tmux" + self.exe)
            if name == claude.executable():
                return os.path.join(self.bin, "claude" + self.exe)
            return None

        out = io.StringIO()
        with contextlib.redirect_stdout(out), \
             mock.patch.object(sys, "platform", "darwin"), \
             mock.patch.dict(os.environ, {"TERM_PROGRAM": term_program, "LC_TERMINAL": lc_terminal}), \
             mock.patch.object(shutil, "which", side_effect=fake_which), \
             mock.patch.object(tmux, "run", return_value=mock.Mock(stdout="tmux 3.4", returncode=0)), \
             mock.patch("subprocess.run", side_effect=fake_run), \
             mock.patch.object(cli, "Settings", side_effect=AssertionError("no Settings")), \
             mock.patch.object(cli, "start", side_effect=AssertionError("no start")):
            status = cli.main(["doctor"])
        self.assertEqual(len(out.getvalue().splitlines()), 6, out.getvalue())
        return status, out.getvalue(), calls

    def write_pref_plist(self, domain, data):
        folder = os.path.join(self.home, "Library", "Preferences")
        os.makedirs(folder, exist_ok=True)
        with open(os.path.join(folder, domain + ".plist"), "wb") as f:
            f.write(data if isinstance(data, bytes) else plistlib.dumps(data))

    @staticmethod
    def terminal_defaults(use_meta, profile="Basic"):
        profile_dict = {} if use_meta is None else {"useOptionAsMetaKey": use_meta}
        return {"Default Window Settings": profile, "Window Settings": {profile: profile_dict}}

    @staticmethod
    def iterm_defaults(sends, name="Default", guid="GUID-1"):
        profile = {"Guid": guid, "Name": name}
        if sends is not None:
            profile["Option Key Sends"] = sends
        return {"Default Bookmark Guid": guid, "New Bookmarks": [profile]}

    def test_terminal_option_meta_on_and_off(self):
        status, out, calls = self.run_mac_doctor(domains={
            "com.apple.Terminal": self.terminal_defaults(True)})
        self.assertEqual(status, 0)
        self.assertIn("OK Option key:", out)
        self.assertIn("Basic", out)
        self.assertEqual(calls, [["defaults", "export", "com.apple.Terminal", "-"]])

        status, out, _ = self.run_mac_doctor(domains={
            "com.apple.Terminal": self.terminal_defaults(False)})
        self.assertEqual(status, 1)
        self.assertIn('FAIL Option key:', out)
        self.assertIn('Settings > Profiles > Keyboard > "Use Option as Meta key"', out)

    def test_terminal_missing_key_is_off_by_default(self):
        status, out, _ = self.run_mac_doctor(domains={
            "com.apple.Terminal": self.terminal_defaults(None)})
        self.assertEqual(status, 1)
        self.assertIn("FAIL Option key: off in Terminal", out)

    def test_terminal_missing_profile_or_unreadable_settings_is_unknown_not_failure(self):
        wrong_name = self.terminal_defaults(True, profile="Basic")
        wrong_name["Default Window Settings"] = "Missing"
        for domains in (
                {"com.apple.Terminal": wrong_name},  # default names a profile that isn't there
                {"com.apple.Terminal": {}},
                {"com.apple.Terminal": b"not a plist"},
        ):
            with self.subTest(domains=domains):
                status, out, _ = self.run_mac_doctor(domains=domains)
                self.assertEqual(status, 0, out)
                self.assertIn("INFO Option key: unknown", out)
                self.assertNotIn("FAIL Option key", out)

        # No defaults and no plist file on disk at all (defaults fails, file open fails).
        status, out, _ = self.run_mac_doctor(defaults_exc=OSError("defaults missing"))
        self.assertEqual(status, 0)
        self.assertIn("INFO Option key: unknown", out)

    def test_unreadable_default_profile_value_type_is_unknown(self):
        prefs = self.terminal_defaults(True)
        prefs["Window Settings"]["Basic"]["useOptionAsMetaKey"] = "yes"
        status, out, _ = self.run_mac_doctor(domains={"com.apple.Terminal": prefs})
        self.assertEqual(status, 0)
        self.assertIn("INFO Option key: unknown", out)

    def test_plist_file_fallback_when_defaults_fails(self):
        self.write_pref_plist("com.apple.Terminal", self.terminal_defaults(True))
        status, out, _ = self.run_mac_doctor(defaults_rc=1)
        self.assertEqual(status, 0)
        self.assertIn("OK Option key: on in Terminal", out)

        # Binary plists (as macOS writes them on disk) also load.
        self.write_pref_plist("com.apple.Terminal",
                              plistlib.dumps(self.terminal_defaults(True), fmt=plistlib.FMT_BINARY))
        status, out, _ = self.run_mac_doctor(defaults_exc=OSError("no defaults"))
        self.assertEqual(status, 0)
        self.assertIn("OK Option key: on in Terminal", out)

        # A corrupt plist file on disk is unknown, not a failure.
        self.write_pref_plist("com.apple.Terminal", b"<plist>broken")
        status, out, _ = self.run_mac_doctor(defaults_rc=1)
        self.assertEqual(status, 0)
        self.assertIn("INFO Option key: unknown", out)

        # A directory where the plist file would be cannot be read as a file.
        folder = os.path.join(self.home, "Library", "Preferences", "com.googlecode.iterm2.plist")
        os.makedirs(folder)
        status, out, _ = self.run_mac_doctor(term_program="iTerm.app", defaults_exc=OSError("no defaults"))
        self.assertEqual(status, 0)
        self.assertIn("INFO Option key: unknown", out)

    def test_iterm2_on_off_meta_and_missing_key(self):
        status, out, calls = self.run_mac_doctor(term_program="iTerm.app", domains={
            "com.googlecode.iterm2": self.iterm_defaults(2)})
        self.assertEqual(status, 0)
        self.assertIn("OK Option key: on in iTerm2", out)
        self.assertEqual(calls, [["defaults", "export", "com.googlecode.iterm2", "-"]])

        # 0 = Normal, 1 = Meta (sets high bit, breaks Option+1); both need Esc+ (2).
        for sends in (0, 1, None):
            with self.subTest(sends=sends):
                status, out, _ = self.run_mac_doctor(term_program="iTerm.app", domains={
                    "com.googlecode.iterm2": self.iterm_defaults(sends)})
                self.assertEqual(status, 1)
                self.assertIn('FAIL Option key: off in iTerm2', out)
                self.assertIn('Settings > Profiles > Keys', out)
                self.assertIn('"Esc+"', out)

    def test_iterm2_missing_profile_or_unreadable_plist_is_unknown(self):
        prefs = self.iterm_defaults(2)
        prefs["Default Bookmark Guid"] = "MISSING"
        status, out, _ = self.run_mac_doctor(term_program="iTerm.app", domains={
            "com.googlecode.iterm2": prefs})
        self.assertEqual(status, 0)
        self.assertIn("INFO Option key: unknown", out)

        prefs = self.iterm_defaults("Esc+")
        status, out, _ = self.run_mac_doctor(term_program="iTerm.app", domains={
            "com.googlecode.iterm2": prefs})
        self.assertEqual(status, 0)
        self.assertIn("INFO Option key: unknown", out)

        # A non-dict top level or truncated binary plist is also unknown, never a crash.
        for raw in (plistlib.dumps(["not", "a", "dict"]), b"bplist00\xd0\x00\x01"):
            with self.subTest(raw=raw):
                status, out, _ = self.run_mac_doctor(
                    term_program="iTerm.app", domains={"com.googlecode.iterm2": raw})
                self.assertEqual(status, 0)
                self.assertIn("INFO Option key: unknown", out)

    def test_inside_tmux_uses_lc_terminal_and_other_terminals_are_neutral(self):
        status, out, _ = self.run_mac_doctor(
            term_program="tmux", lc_terminal="iTerm2",
            domains={"com.googlecode.iterm2": self.iterm_defaults(2)})
        self.assertEqual(status, 0)
        self.assertIn("OK Option key: on in iTerm2", out)

        status, out, _ = self.run_mac_doctor(
            term_program="tmux", lc_terminal="Apple_Terminal",
            domains={"com.apple.Terminal": self.terminal_defaults(False)})
        self.assertEqual(status, 1)
        self.assertIn("FAIL Option key: off in Terminal", out)

        for term_program, lc_terminal in (("vscode", ""), ("tmux", ""), ("WezTerm", "")):
            with self.subTest(term_program=term_program, lc_terminal=lc_terminal):
                status, out, calls = self.run_mac_doctor(term_program=term_program, lc_terminal=lc_terminal)
                self.assertEqual(status, 0)
                self.assertIn("INFO Option key: not checked for this terminal", out)
                self.assertIn("README", out)
                self.assertEqual(calls, [])  # no settings read at all

    def test_check_absent_off_macos(self):
        def fake_which(name, *args, **kwargs):
            base = os.path.basename(name)
            if base in ("tmux", "tmux.exe"):
                return os.path.join(self.bin, "tmux" + self.exe)
            if base in ("claude", "claude.exe"):
                return os.path.join(self.bin, "claude" + self.exe)
            return None

        for platform in ("linux", "win32"):
            with self.subTest(platform=platform):
                with mock.patch.object(sys, "platform", platform), \
                     mock.patch.object(shutil, "which", side_effect=fake_which), \
                     mock.patch.object(cli, "option_key_check",
                                       side_effect=AssertionError("must not run off macOS")):
                    status, out = self.run_doctor()
                self.assertEqual(status, 0)
                self.assertNotIn("Option key", out)


class Sessions(unittest.TestCase):
    def test_skips_bad_and_dead_files(self):
        with tempfile.TemporaryDirectory() as d:
            os.mkdir(d + "/sessions")
            files = {"ok": json.dumps({"pid": os.getpid(), "name": "x-1", "nameSource": "derived"}),
                     "broken": "{", "list": "[]", "nopid": "{}", "text": '{"pid": "7"}', "dead": '{"pid": 99999999}'}
            for name, body in files.items():
                with open("%s/sessions/%s.json" % (d, name), "w") as f:
                    f.write(body)
            procs = mock.Mock(tty=lambda s: "ttys001")
            with mock.patch.dict(os.environ, CLAUDE_CONFIG_DIR=d):
                found = claude.live_sessions(procs)
        self.assertEqual(list(found), [os.getpid()])
        self.assertEqual(found[os.getpid()]["name"], "New session")

    @unittest.skipIf(tmux.WINDOWS, "Windows has no ps; see test_windows_processes")
    def test_reused_pid_is_not_a_session(self):
        for out, want in (("ttys001 /bin/claude\n", "ttys001"), ("?? claude\n", ""), ("? claude\n", ""),
                          ("ttys001 vim\n", None), ("", None)):
            with mock.patch.object(claude, "run", return_value=mock.Mock(stdout=out)):
                self.assertEqual(claude.Processes().tty({"pid": 1}), want)


def window(win, pid, active="0", dead="0", kind="claude", job="", star="", section="", mark="", label="", note="", carried=""):
    return sidebar.SEP.join([win, active, str(pid), dead, kind, job, star, section, mark, note.encode().hex(),
                             carried, label])


class Rows(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.path = d.name + "/config.json"
        self.deck = sidebar.Deck(None, Settings(self.path))
        self.deck.settings.values["symbols"] = "unicode"
        ui = mock.patch.object(tmux, "ui")  # so that no test changes the title of a deckrail that is open
        self.ui = ui.start()
        self.addCleanup(ui.stop)

    def titles(self):
        return [c.args[-1] for c in self.ui.call_args_list if "set-titles-string" in c.args]

    def refresh(self, windows, sessions):
        found = {s["pid"]: dict({"tty": "ttys001", "kind": "interactive", "entrypoint": "cli"}, **s) for s in sessions}
        with mock.patch.object(claude, "live_sessions", return_value=found), \
             mock.patch.object(tmux, "sessions", return_value=mock.Mock(stdout="\n".join(windows))):
            self.deck.refresh()
        return [(r["section"], r["name"]) for r in self.deck.rows]

    def press_w(self, cursor):
        self.deck.cursor = cursor
        with mock.patch.object(self.deck, "activate") as activate:
            self.deck.key("w")
        return [call.args[0]["key"] for call in activate.call_args_list]

    def test_w_cycles_waiting_sessions_before_unread(self):
        self.refresh([window("@1", 1), window("@2", 2), window("@3", 3)], [])
        status = next(iter(claude.NEEDS_YOU))
        self.deck.rows[0]["status"] = status
        self.deck.rows[2]["status"] = status
        self.deck.unread = {"@2"}
        self.assertEqual(self.press_w("@1"), ["@3"])
        self.assertEqual(self.press_w("@3"), ["@1"])

    def test_w_falls_back_to_unread(self):
        self.refresh([window("@1", 1), window("@2", 2)], [])
        self.deck.unread = {"@2"}
        self.assertEqual(self.press_w("@1"), ["@2"])

    def test_w_says_when_nothing_is_waiting(self):
        self.refresh([window("@1", 1)], [])
        self.deck.unread = set()
        self.assertEqual(self.press_w("@1"), [])
        self.assertEqual(self.deck.msg, "Nothing is waiting")

    def test_search_filters_names_and_enter_opens_match(self):
        self.refresh([window("@1", 1, label="API"), window("@2", 2, label="Web UI")], [])
        self.deck.key("/")
        for c in "web":
            self.deck.key(c)
        self.assertEqual([r["name"] for r in self.deck.nav if "name" in r], ["Web UI"])
        with mock.patch.object(self.deck, "activate") as activate:
            self.deck.key("\n")
            self.assertEqual(activate.call_args.args[0]["key"], "@2")
        self.assertFalse(self.deck.searching)
        self.assertEqual(self.deck.search, "")

    def test_search_finds_folder_and_shows_shortened_match(self):
        home = os.path.abspath(os.path.join("synthetic", "home-owner-marker"))
        folder = os.path.join(home, "projects", "Portal")
        self.refresh([window("@1", 1, label="First"), window("@2", 2, label="No folder")],
                     [{"pid": 1, "cwd": folder}, {"pid": 2}])
        with mock.patch.object(sidebar.os.path, "expanduser", return_value=home):
            self.deck.key("/")
            for c in "pOrTaL":
                self.deck.key(c)
            self.assertEqual([r["key"] for r in self.deck.nav if "name" in r], ["@1"])
            self.assertIn("folder: " + os.path.join("~", "projects", "Portal"),
                          self.session_lines(width=80)["@1"][0])
            self.assertIn("Portal", self.session_lines(width=22)["@1"][0])

    def test_search_hides_the_home_name_but_matches_tilde(self):
        home = os.path.abspath(os.path.join("synthetic", "home-owner-marker"))
        folder = os.path.join(home, "docs")
        external = home + "-other"
        self.refresh([window("@1", 1, label="Home project"), window("@2", 2, label="Other project")],
                     [{"pid": 1, "cwd": folder}, {"pid": 2, "cwd": external}])
        with mock.patch.object(sidebar.os.path, "expanduser", return_value=home):
            self.deck.key("/")
            for c in "home-owner-marker":
                self.deck.key(c)
            self.assertEqual([r["key"] for r in self.deck.nav if "name" in r], ["@2"])
            self.deck.key("\x1b")
            self.deck.key("/")
            self.deck.key("~")
            self.assertEqual([r["key"] for r in self.deck.nav if "name" in r], ["@1"])

    def test_search_branch_only_when_enabled_and_labels_match(self):
        self.deck.settings["branch"] = True
        with mock.patch.object(self.deck, "git_branch", return_value="feature/repair"):
            self.refresh([window("@1", 1, label="Project")], [{"pid": 1, "cwd": os.path.abspath("project")}])
        self.deck.key("/")
        for c in "repair":
            self.deck.key(c)
        self.assertEqual([r["key"] for r in self.deck.nav if "name" in r], ["@1"])
        self.assertIn("branch: feature/repair", self.session_lines(width=80)["@1"][0])
        self.deck.settings["branch"] = False
        self.deck.arrange()
        self.assertFalse(self.deck.nav)

    def test_search_prefers_name_match_over_folder_across_sections(self):
        self.refresh([window("@1", 1, active="1", star="1", label="Current"),
                      window("@2", 2, label="Portal"),
                      window("@3", 3, label="Another")],
                     [{"pid": 1, "cwd": os.path.abspath("portal")},
                      {"pid": 3, "cwd": os.path.abspath("portal")}])
        self.deck.key("/")
        for c in "portal":
            self.deck.key(c)
        self.assertEqual(self.deck.current()["key"], "@2")
        # A periodic refresh should not steal an explicit keyboard selection.
        self.deck.key(sidebar.curses.KEY_DOWN)
        self.assertEqual(self.deck.current()["key"], "@3")
        self.deck.arrange()
        self.assertEqual(self.deck.current()["key"], "@3")
        self.deck.key("\x7f")
        self.assertEqual(self.deck.current()["key"], "@2")
        with mock.patch.object(self.deck, "activate") as activate:
            self.deck.key("\n")
            self.assertEqual(activate.call_args.args[0]["key"], "@2")

    def test_search_question_mark_does_not_open_help(self):
        self.deck.key("/")
        self.deck.key("?")
        self.assertEqual(self.deck.search, "?")
        self.assertIsNone(self.deck.help_top)

    def test_search_from_header_selects_match(self):
        self.refresh([window("@1", 1, label="API"), window("@2", 2, label="Web UI")], [])
        self.deck.cursor = "section:Sessions"
        self.deck.key("/")
        self.deck.key("w")
        self.assertEqual(self.deck.current()["key"], "@2")

    def test_search_clears_on_session_activation(self):
        self.refresh([window("@1", 1, label="API")], [])
        self.deck.key("/")
        self.deck.key("a")
        item = self.deck.current()
        with mock.patch.object(tmux, "sessions"), mock.patch.object(self.deck, "to_main"):
            self.deck.activate(item)
        self.assertFalse(self.deck.searching)
        self.assertEqual(self.deck.search, "")

    def test_partial_focus_tells_the_user_to_switch_to_the_tab(self):
        row = {"key": "external", "win": None, "section": "Other windows", "tty": "pts/2"}
        with mock.patch.object(terminals, "focus", return_value=terminals.FocusResult.TAB_SELECTED), \
             mock.patch.object(self.deck, "say") as say:
            self.deck.activate(row)
        say.assert_called_once_with("Tab found, switch to it")

    def test_search_escape_restores_all_rows(self):
        self.refresh([window("@1", 1, label="API"), window("@2", 2, label="Web UI")], [])
        self.deck.key("/")
        self.deck.key("z")
        self.assertFalse(self.deck.nav)
        self.deck.key("\x1b")
        self.assertEqual(len([r for r in self.deck.nav if "name" in r]), 2)
    def help_lines(self, height=24):
        self.deck.scr = mock.Mock()
        self.deck.scr.getmaxyx.return_value = (height, 24)
        with mock.patch.object(self.deck, "c", return_value=0):
            self.deck.draw()
        return [call.args[2].strip() for call in self.deck.scr.addstr.call_args_list]

    def test_settings_values_fit_above_the_shortcuts_with_a_permission_note(self):
        self.deck.settings["permissions"] = "auto"
        self.deck.editing = len(sidebar.SETTINGS) - 1
        self.deck.scr = mock.Mock()
        self.deck.scr.getmaxyx.return_value = (24, 50)
        with mock.patch.object(self.deck, "c", return_value=0):
            self.deck.draw()
        # Only the last write to each row is visible.
        lines = {call.args[0]: call.args[2].strip() for call in self.deck.scr.addstr.call_args_list}
        for name, label in sidebar.SETTINGS:
            row = next(y for y, text in lines.items() if text == label)
            self.assertIn(self.deck.value(name), lines[row + 1])
        self.assertIn("choose", lines[22])
        self.assertIn("esc done", lines[23])

    def test_help_fits_small_sidebar_without_hints(self):
        self.deck.settings["hints"] = False
        self.deck.key("?")
        lines = self.help_lines()
        self.assertIn("Esc closes help", lines[0])
        self.assertIn("u mark unread", "\n".join(lines))
        self.assertIn("c mark", "\n".join(lines))
        self.assertIn("d same", "\n".join(lines))
        self.assertIn("N pick model", "\n".join(lines))
        self.assertIn("Alt+1-9 switch session" if tmux.WINDOWS else "⌥1-9 switch session", lines)
        self.assertIn("J/K move  P saved", lines)
        self.assertIn("Space select/toggle", lines)
        self.assertIn("Esc clear / to session", lines)
        self.assertIn("Esc or , or q  back", lines)
        self.assertNotIn("…", "".join(lines))
        with mock.patch.object(self.deck, "to_main") as focus:
            self.deck.key("\x1b")
            focus.assert_not_called()
        self.assertIsNone(self.deck.help_top)

    def test_short_help_scrolls_and_resets_after_resize(self):
        self.deck.key("?")
        self.assertIn("↑↓ scroll", self.help_lines(10)[0])
        for _ in range(24):
            self.deck.key("j")
        self.assertEqual(self.help_lines(10)[-1], "Esc or , or q  back")
        self.deck.key("k")
        self.assertNotIn("Esc or , or q  back", self.help_lines(10))
        self.assertEqual(self.help_lines()[1], "Anywhere")

    def test_help_consumes_keys_and_returns_to_settings(self):
        self.deck.key(",")
        self.deck.key("j")
        self.deck.key("?")
        self.deck.key("j")
        self.assertIsNotNone(self.deck.help_top)
        self.deck.key("\x1b")
        self.assertIsNone(self.deck.help_top)
        self.assertEqual(self.deck.editing, 1)
        self.deck.key("k")
        self.assertEqual(self.deck.editing, 0)

    def test_global_new_session_from_help(self):
        self.deck.key("?")
        with mock.patch.object(self.deck, "new") as new:
            self.deck.key("n")
            new.assert_not_called()
            self.assertIsNotNone(self.deck.help_top)
            self.deck.key("\x1bn")
            new.assert_called_once_with()
        self.assertIsNone(self.deck.help_top)

    def test_forwarded_digit_from_settings_help(self):
        self.deck.rows = [{"win": "@1"}]
        self.deck.key(",")
        self.deck.key("?")
        with mock.patch.object(self.deck, "activate") as activate:
            self.deck.key("1")
            activate.assert_not_called()
            self.assertIsNotNone(self.deck.help_top)
            self.assertEqual(self.deck.editing, 0)
            self.deck.key("\x1b1")
            activate.assert_called_once_with(self.deck.rows[0])
        self.assertIsNone(self.deck.help_top)
        self.assertIsNone(self.deck.editing)

    def test_option_shortcuts_and_plain_keys_on_list_and_settings(self):
        self.refresh([window("@1", 1, label="one"), window("@2", 2, label="two")], [])
        with mock.patch.object(self.deck, "activate") as activate, \
             mock.patch.object(self.deck, "new") as new:
            for key, idx in (("1", 0), ("2", 1), ("\x1b1", 0), ("\x1b2", 1)):
                self.deck.key(key)
                activate.assert_called_with(self.deck.rows[idx])
            self.deck.key("n")
            self.deck.key("\x1bn")
            self.assertEqual(new.call_count, 2)
        self.deck.key(",")
        with mock.patch.object(self.deck, "activate") as activate, \
             mock.patch.object(self.deck, "new") as new:
            self.deck.key("1")
            self.deck.key("n")
            activate.assert_not_called()
            new.assert_not_called()
            self.assertEqual(self.deck.editing, 0)
            self.deck.key("\x1b1")
            activate.assert_called_once_with(self.deck.rows[0])
            self.assertIsNone(self.deck.editing)
            self.deck.key(",")
            self.deck.key("\x1bn")
            new.assert_called_once_with()
            self.assertIsNone(self.deck.editing)

    def test_global_find_returns_to_the_origin_on_escape(self):
        self.refresh([window("@1", 1, active="1")], [])
        for active in ("0", "1"):
            with self.subTest(active=active):
                self.ui.reset_mock()
                self.ui.return_value.stdout = active + "\n"
                self.deck.key("\x1b/")
                self.assertTrue(self.deck.searching)
                self.deck.key("a")
                self.deck.key("\x1b")
                self.assertFalse(self.deck.searching)
                self.assertEqual(self.deck.search, "")
                panes = [c.args[-1] for c in self.ui.call_args_list if c.args[0] == "select-pane"]
                self.assertEqual(panes, ["deck:0.0", "deck:0.1"] if active == "0" else [])

    def test_global_find_restarts_an_open_filter_from_a_session(self):
        self.refresh([window("@1", 1, active="1", label="api")], [])
        self.deck.key("/")
        self.deck.key("a")
        self.assertEqual(self.deck.search, "a")
        self.ui.return_value.stdout = "0"
        self.deck.key("\x1b/")
        self.assertTrue(self.deck.searching)
        self.assertEqual(self.deck.search, "")
        self.ui.assert_called_with("select-pane", "-t", "deck:0.0")
        self.deck.key("\x1b")
        self.ui.assert_called_with("select-pane", "-t", "deck:0.1")

    def test_global_find_opens_match(self):
        self.refresh([window("@1", 1, active="1", label="api"), window("@2", 2, label="web")], [])
        self.ui.return_value.stdout = "0"
        self.deck.key("\x1b/")
        for key in "web":
            self.deck.key(key)
        with mock.patch.object(tmux, "sessions") as sessions:
            self.deck.key("\n")
        sessions.assert_called_once_with("select-window", "-t", "main:@2")
        self.ui.assert_called_with("select-pane", "-t", "deck:0.1")
        self.assertFalse(self.deck.searching)

    def test_search_ignores_option_shortcuts_and_accepts_plain_digits_and_n(self):
        self.refresh([window("@1", 1, label="api-1n"), window("@2", 2, label="web")], [])
        self.deck.key("/")
        for c in ("1", "\x1b1", "\x1b9", "\x1bn", "n"):
            self.deck.key(c)
        self.assertTrue(self.deck.searching)
        self.assertEqual(self.deck.search, "1n")
        self.assertEqual([r["name"] for r in self.deck.nav if "name" in r], ["api-1n"])

    @mock.patch.object(claude, "WINDOWS", False)
    def test_groups_in_order(self):
        rows = self.refresh(
            [window("@1", 1, kind="shell"), window("@2", 2, active="1"), window("@3", 3, label="mine")],
            [{"pid": 2, "name": "api"}, {"pid": 3, "name": "web"}, {"pid": 4, "name": "elsewhere"},
             {"pid": 5, "name": "job", "kind": "background", "sessionId": "abcdefgh-1"},
             {"pid": 6, "name": "no terminal", "tty": ""}])
        self.assertEqual(rows, [("Sessions", "api"), ("Sessions", "mine"), ("Shells", "shell"),
                                ("Background", "job"), ("Other windows", "elsewhere")])

    def test_windows_lists_other_windows_without_a_tty(self):
        with mock.patch.object(claude, "WINDOWS", True), mock.patch.object(windows, "parents", return_value={}):
            self.assertEqual(self.refresh([], [{"pid": 6, "name": "elsewhere", "tty": ""}]), [("Other windows", "elsewhere")])
        with mock.patch.object(terminals, "focus") as focus:
            self.deck.activate(self.deck.rows[0])
        focus.assert_not_called()
        self.assertEqual(self.deck.msg, "Can't focus that window")

    def test_attached_background_job_is_listed_once(self):
        rows = self.refresh([window("@1", 9, job="abcdefgh")],
                            [{"pid": 5, "name": "job", "kind": "background", "sessionId": "abcdefgh-1"}])
        self.assertEqual(rows, [("Sessions", "job")])

    def test_unread_when_work_finishes_out_of_sight(self):
        windows = [window("@1", 1, active="1"), window("@2", 2)]
        for status, unread in (("idle", set()), ("busy", set()), ("idle", {"@2"}), ("busy", set())):
            self.refresh(windows, [{"pid": 1, "status": status}, {"pid": 2, "status": status}])
            self.assertEqual(self.deck.unread, unread)

    def test_title_counts_waiting_sessions_and_changes_only_with_the_count(self):
        windows = [window("@1", 1, active="1"), window("@2", 2)]
        for first, second in (("idle", "busy"), ("idle", "idle"), ("waiting", "idle"), ("idle", "blocked"),
                              ("waiting", "blocked"), ("waiting", "blocked"), ("busy", "idle")):
            self.refresh(windows, [{"pid": 1, "status": first}, {"pid": 2, "status": second}])
        self.assertEqual(self.titles(), ["deckrail", "(1) deckrail", "(2) deckrail", "deckrail"])

    def test_title_counts_sessions_in_other_windows(self):
        self.refresh([window("@1", 1)], [{"pid": 1, "status": "idle"}, {"pid": 9, "status": "waiting"}])
        self.assertEqual(self.titles(), ["(1) deckrail"])

    def test_title_drops_a_waiting_session_that_closed(self):
        self.refresh([window("@1", 1), window("@2", 2)], [{"pid": 2, "status": "waiting"}])
        self.refresh([window("@1", 1)], [])
        self.assertEqual(self.titles(), ["(1) deckrail", "deckrail"])

    def test_notifications_are_opt_in_and_only_for_unseen_changes(self):
        windows = [window("@1", 1, active="1", label="Visible"), window("@2", 2, label="Build")]

        def update(status):
            self.refresh(windows, [{"pid": 1, "status": status}, {"pid": 2, "status": status}])

        with mock.patch.object(sidebar, "notify") as notify:
            self.assertFalse(self.deck.settings["notifications"])
            update("busy")
            update("idle")
            notify.assert_not_called()
            self.deck.change("notifications", 1)
            self.assertTrue(Settings(self.path)["notifications"])
            self.assertEqual(self.deck.value("notifications"), "On")
            update("idle")
            update("waiting")
            update("waiting")
            update("blocked")
            update("busy")
            update("idle")
            update("idle")
            self.assertEqual(notify.call_args_list, [mock.call("Build", True), mock.call("Build", False)])
            self.deck.change("notifications", 1)
            update("busy")
            update("waiting")
            self.assertEqual(notify.call_count, 2)

    def test_exiting_while_busy_notifies_once(self):
        self.deck.settings["notifications"] = True
        with mock.patch.object(sidebar, "notify") as notify:
            self.refresh([window("@1", 1, label="Build")], [{"pid": 1, "status": "busy"}])
            for _ in range(2):
                self.refresh([window("@1", 1, label="Build", dead="1")], [])
            notify.assert_called_once_with("Build", False)

    def test_first_refresh_and_switching_away_do_not_notify(self):
        self.deck.settings["notifications"] = True
        with mock.patch.object(sidebar, "notify") as notify:
            self.refresh([window("@1", 1)], [{"pid": 1, "status": "waiting"}])
            self.refresh([window("@1", 1, active="1")], [{"pid": 1, "status": "busy"}])
            self.refresh([window("@1", 1, active="1")], [{"pid": 1, "status": "waiting"}])
            self.refresh([window("@1", 1)], [{"pid": 1, "status": "waiting"}])
            notify.assert_not_called()

    def session_lines(self, width=30):
        self.deck.scr = mock.Mock()
        self.deck.scr.getmaxyx.return_value = (24, width)
        with mock.patch.object(self.deck, "c", return_value=0):
            self.deck.draw()
        lines = {}
        for call in self.deck.scr.addstr.call_args_list:
            y, x, text, _ = call.args
            row = self.deck.hit.get(y)
            if isinstance(row, dict) and "name" in row:
                lines.setdefault(row["key"], {})[x] = text
        return lines

    def test_wait_duration_grows_without_losing_name_start_or_shortcut(self):
        windows = [window("@1", 1, label="長いproject name with many characters", active="1"),
                   window("@2", 2, label="another project")]
        sessions = [{"pid": 1, "status": "waiting"}, {"pid": 2, "status": "blocked"}]
        with mock.patch.object(sidebar.time, "monotonic") as clock:
            clock.return_value = 100
            self.refresh(windows, sessions)
            self.assertTrue(self.session_lines()["@1"][3].endswith(" 0s"))
            clock.return_value = 110
            self.assertTrue(self.session_lines()["@1"][3].endswith(" 10s"))
            clock.return_value = 400
            self.refresh(windows, sessions)
            rows = self.session_lines()
            self.assertTrue(rows["@1"][3].startswith("長いproject"))
            self.assertTrue(rows["@1"][3].endswith(" 5m"))
            self.assertEqual(sidebar.width(rows["@1"][3]), 23)
            self.assertEqual(rows["@1"][0], " ! ")
            self.assertEqual(rows["@1"][26], " 1 ")
            self.assertTrue(rows["@2"][3].endswith(" 5m"))
            clock.return_value = 7300
            self.assertTrue(self.session_lines()["@1"][3].endswith(" 2h"))

    def test_wait_duration_for_external_and_background_sessions_at_narrow_width(self):
        sessions = [{"pid": 1, "name": "background job", "kind": "background",
                     "sessionId": "background-1", "status": "waiting"},
                    {"pid": 2, "name": "long external name", "status": "blocked"}]
        with mock.patch.object(sidebar.time, "monotonic") as clock:
            clock.return_value = 100
            self.refresh([], sessions)
            clock.return_value += 120
            rows = self.session_lines(width=20)
            self.assertTrue(rows["p1"][3].startswith("backgrou"))
            self.assertTrue(rows["p2"][3].startswith("long ext"))
            for key in ("p1", "p2"):
                self.assertTrue(rows[key][3].endswith(" 2m"))
                self.assertEqual(sidebar.width(rows[key][3]), 13)
            # For a temporarily undersized terminal, the name takes priority.
            self.assertTrue(self.session_lines(width=11)["p1"][3].startswith("bac"))

    def test_wait_duration_restarts_when_status_changes_or_session_disappears(self):
        windows = [window("@1", 1, label="first"), window("@2", 2, label="second")]
        with mock.patch.object(sidebar.time, "monotonic") as clock:
            for now, status1, status2, want1, want2 in (
                    (0, "waiting", "busy", "0s", None),
                    (60, "waiting", "blocked", "1m", "0s"),
                    (120, "blocked", "blocked", "0s", "1m"),
                    (180, "idle", "blocked", None, "2m"),
                    (240, "waiting", "blocked", "0s", "3m")):
                clock.return_value = now
                self.refresh(windows, [{"pid": 1, "status": status1}, {"pid": 2, "status": status2}])
                for key, name, want in (("@1", "first", want1), ("@2", "second", want2)):
                    text = self.session_lines()[key][3].rstrip()
                    if want is None:
                        self.assertEqual(text, name)
                    else:
                        self.assertTrue(text.endswith(" " + want), text)
            clock.return_value += 60
            self.refresh(windows[1:], [{"pid": 2, "status": "blocked"}])
            clock.return_value += 60
            self.refresh(windows, [{"pid": 1, "status": "waiting"}, {"pid": 2, "status": "blocked"}])
            self.assertTrue(self.session_lines()["@1"][3].endswith(" 0s"))
            self.assertTrue(self.session_lines()["@2"][3].endswith(" 5m"))

    def test_git_branch_is_optional_and_cached_by_working_directory(self):
        self.deck.settings["branch"] = True
        session = [{"pid": 1, "cwd": "/project"}]
        with mock.patch.object(sidebar.subprocess, "run", return_value=mock.Mock(stdout="main\n")) as git:
            self.refresh([window("@1", 1, active="1")], session)
            self.assertEqual(self.deck.rows[0]["branch"], "main")

            self.refresh([window("@1", 1, active="1")], session)
            self.assertEqual(git.call_count, 1)

    def test_cursor_scrolls_into_view_while_wheel_still_scrolls(self):
        windows = [window("@%d" % n, n, label="s%d" % n) for n in range(1, 9)]
        self.refresh(windows, [])
        self.deck.cursor = "@1"

        def drawn():
            self.deck.scr = mock.Mock()
            self.deck.scr.getmaxyx.return_value = (10, 30)
            with mock.patch.object(self.deck, "c", return_value=0), \
                 mock.patch.object(sidebar.curses, "color_pair", return_value=0):
                self.deck.draw()
            return {v.get("key") for v in self.deck.hit.values() if isinstance(v, dict)}

        self.assertIn("@1", drawn())
        self.assertEqual(self.deck.top, 0)
        for _ in range(7):
            self.deck.key("j")
            drawn()
            self.assertIn(self.deck.cursor, drawn())
        self.assertEqual(self.deck.cursor, "@8")
        self.assertGreater(self.deck.top, 0)

        for _ in range(7):
            self.deck.key("k")
            drawn()
            self.assertIn(self.deck.cursor, drawn())
        self.assertEqual(self.deck.cursor, "@1")
        self.assertLessEqual(self.deck.top, 2)

        self.deck.cursor = "@4"
        self.deck.top = 0
        drawn()
        with mock.patch.object(sidebar.curses, "BUTTON5_PRESSED", 1 << 21, create=True), \
             mock.patch.object(sidebar.curses, "getmouse", return_value=(0, 0, 1, 0, 1 << 21)):
            self.deck.key(sidebar.curses.KEY_MOUSE)
        self.assertEqual(self.deck.top, 2)
        drawn()
        self.assertEqual(self.deck.top, 2)

        # J and K move the session, not just the cursor, and the moved row stays in view.
        order = ["@%d" % n for n in range(1, 9)]
        windows = {w: window(w, int(w[1:]), label="s" + w[1:]) for w in order}

        def tmux_sessions(*args):
            if args[0] == "swap-window":
                a, b = args[args.index("-s") + 1], args[args.index("-t") + 1]
                i, j = order.index(a), order.index(b)
                order[i], order[j] = order[j], order[i]
            elif args[0] == "list-windows":
                return mock.Mock(stdout="\n".join(windows[w] for w in order))
            return mock.Mock(stdout="")

        with mock.patch.object(tmux, "sessions", side_effect=tmux_sessions):
            for _ in range(4):
                self.deck.key("J")
                with mock.patch.object(claude, "live_sessions", return_value={}):
                    self.deck.refresh()
                self.assertIn(self.deck.cursor, drawn())
            self.assertEqual(order[-1], "@4")
            self.assertEqual(self.deck.cursor, "@4")
            self.assertGreater(self.deck.top, 2)
            for _ in range(4):
                self.deck.key("K")
                with mock.patch.object(claude, "live_sessions", return_value={}):
                    self.deck.refresh()
                self.assertIn(self.deck.cursor, drawn())
        self.assertEqual(order[3], "@4")
        self.assertEqual(self.deck.cursor, "@4")

    def test_clicking_git_branch_activates_its_session(self):
        writes = []

        class Screen:
            def getmaxyx(self):
                return 30, 80

            def erase(self):
                pass

            def addstr(self, y, x, text, attr):
                writes.append((y, text))

            def refresh(self):
                pass

        self.deck.scr = Screen()
        self.deck.settings["branch"] = True
        with mock.patch.object(sidebar.subprocess, "run", return_value=mock.Mock(stdout="main\n")):
            self.refresh([window("@1", 1, active="1")], [{"pid": 1, "cwd": "/project"}])
        with mock.patch.object(sidebar.curses, "color_pair", return_value=0):
            self.deck.draw()
        row = self.deck.rows[0]
        branch_y = next(y for y, text in writes if text.startswith("  main"))

        with mock.patch.object(sidebar.curses, "getmouse", return_value=(0, 0, branch_y, 0,
                                                                           sidebar.curses.BUTTON1_CLICKED)), \
             mock.patch.object(self.deck, "activate") as activate:
            self.deck.key(sidebar.curses.KEY_MOUSE)

        activate.assert_called_once_with(row)

    def drag_deck(self, *windows):
        """A deck over a fake tmux that keeps the window order and each session's section and star."""
        self.windows = [w.split(sidebar.SEP) for w in windows]
        fields = {"@star": 6, "@section": 7}

        def find(win):
            return next(i for i, w in enumerate(self.windows) if w[0] == win)

        def fake(*args):
            if args[0] == "set":
                value = "" if args[1].endswith("u") else args[5]
                self.windows[find(args[3])][fields[args[4]]] = value
            elif args[0] == "swap-window":
                i, j = find(args[3]), find(args[5])
                self.windows[i], self.windows[j] = self.windows[j], self.windows[i]
            return mock.Mock(stdout="\n".join(sidebar.SEP.join(w) for w in self.windows))

        patches = [mock.patch.object(tmux, "sessions", side_effect=fake),
                   mock.patch.object(claude, "live_sessions", return_value={}),
                   mock.patch.object(self.deck, "activate")]
        _, _, self.activate = [p.start() for p in patches]
        for p in patches:
            self.addCleanup(p.stop)
        self.deck.scr = mock.Mock()
        self.deck.scr.getmaxyx.return_value = (40, 30)
        self.deck.refresh()

    def mouse(self, button, name):
        """Press or release on a session's or section's row; None is the blank line under the title."""
        with mock.patch.object(self.deck, "c", return_value=0):
            self.deck.draw()
        y = next((y for y, item in self.deck.hit.items()
                  if item != "new" and name in (item.get("name"), item.get("header"))), 1) if name else 1
        with mock.patch.object(sidebar.curses, "getmouse", return_value=(0, 0, y, 0, button)):
            self.deck.key(sidebar.curses.KEY_MOUSE)

    def drag(self, start, end):
        self.mouse(sidebar.curses.BUTTON1_PRESSED, start)
        self.mouse(sidebar.curses.BUTTON1_RELEASED, end)
        self.deck.refresh()
        return self.visible()

    def test_click_opens_a_session_when_the_button_comes_up(self):
        self.drag_deck(window("@1", 1, label="a"), window("@2", 2, label="b"))
        self.mouse(sidebar.curses.BUTTON1_PRESSED, "b")
        self.activate.assert_not_called()
        self.assertEqual(self.deck.cursor, "@2")
        self.mouse(sidebar.curses.BUTTON1_RELEASED, "b")
        self.assertEqual([c.args[0]["key"] for c in self.activate.call_args_list], ["@2"])
        self.assertEqual(self.visible(), ["Sessions", "a", "b"])

    def test_click_still_opens_when_the_list_moves_under_the_pointer(self):
        self.drag_deck(window("@1", 1, label="a"), window("@2", 2, label="b"))
        self.mouse(sidebar.curses.BUTTON1_PRESSED, "b")
        self.windows.insert(0, window("@3", 3, label="c").split(sidebar.SEP))
        self.deck.refresh()
        with mock.patch.object(sidebar.curses, "getmouse",
                               return_value=(0, 0, self.deck.press[1], 0, sidebar.curses.BUTTON1_RELEASED)), \
             mock.patch.object(self.deck, "drop") as drop:
            with mock.patch.object(self.deck, "c", return_value=0):
                self.deck.draw()
            self.deck.key(sidebar.curses.KEY_MOUSE)
        drop.assert_not_called()
        self.assertEqual(self.activate.call_args.args[0]["key"], "@2")

    def test_dragging_reorders_within_a_section(self):
        self.drag_deck(*(window("@%d" % n, n, label=c) for n, c in enumerate("abcd", 1)))
        self.assertEqual(self.drag("a", "c"), ["Sessions", "b", "c", "a", "d"])
        self.assertEqual(self.drag("d", "b"), ["Sessions", "d", "b", "c", "a"])
        self.assertEqual(self.deck.cursor, "@4")
        self.activate.assert_not_called()

    def test_dropping_on_a_section_header_moves_the_session(self):
        self.drag_deck(window("@1", 1, label="a"), window("@2", 2, section="Work", label="b"),
                       window("@3", 3, star="1", label="c"))
        self.assertEqual(self.drag("a", "Work"), ["Starred", "c", "Work", "a", "b"])
        self.assertEqual(self.drag("b", "Starred"), ["Starred", "b", "c", "Work", "a"])
        self.assertEqual(self.drag("c", "Work"), ["Starred", "b", "Work", "a", "c"])
        self.activate.assert_not_called()

    def test_dropping_on_a_session_in_another_section_takes_its_place(self):
        self.drag_deck(window("@1", 1, section="Work", label="a"), window("@2", 2, section="Work", label="b"),
                       window("@3", 3, label="c"), window("@4", 4, section="Work", label="d"))
        self.assertEqual(self.drag("c", "b"), ["Work", "a", "c", "b", "d"])
        self.assertEqual(self.drag("a", "d"), ["Work", "c", "b", "d", "a"])  # same section: after it
        self.drag_deck(window("@1", 1, label="a"), window("@2", 2, section="Work", label="b"),
                       window("@3", 3, section="Work", label="c"))
        self.assertEqual(self.drag("a", "c"), ["Work", "b", "a", "c"])

    def test_dragging_a_selected_session_to_a_section_takes_them_all(self):
        self.drag_deck(window("@1", 1, label="a"), window("@2", 2, label="b"),
                       window("@3", 3, section="Work", label="c"))
        self.deck.selected = {"@1", "@2"}
        self.assertEqual(self.drag("b", "Work"), ["Work", "a", "b", "c"])

    def test_drags_that_lead_nowhere_change_nothing(self):
        self.drag_deck(window("@1", 1, label="a"), window("@2", 2, kind="shell", label="sh"),
                       window("@3", 3, section="Work", label="b"))
        before = self.visible()
        for end in (None, "Sessions"):
            self.assertEqual(self.drag("a", end), before)
        self.assertEqual(self.drag("sh", "a"), before)
        self.assertEqual(self.deck.msg, "Can't move it there")
        self.assertEqual(self.drag("a", "Shells"), before)
        self.activate.assert_not_called()

    def test_a_key_or_a_release_without_a_press_cancels_the_drag(self):
        self.drag_deck(window("@1", 1, label="a"), window("@2", 2, label="b"))
        self.mouse(sidebar.curses.BUTTON1_PRESSED, "a")
        self.deck.key("j")
        self.mouse(sidebar.curses.BUTTON1_RELEASED, "b")
        self.mouse(sidebar.curses.BUTTON1_RELEASED, "a")
        self.mouse(sidebar.curses.BUTTON1_PRESSED, "a")  # let go outside, then a drag from the session pane
        self.ui.return_value = mock.Mock(stdout="0\n")
        self.mouse(sidebar.curses.BUTTON1_RELEASED, "b")
        self.assertEqual(self.visible(), ["Sessions", "a", "b"])
        self.activate.assert_not_called()

    def test_mark_unread_stays_until_session_is_opened(self):
        windows = [window("@1", 1, active="1"), window("@2", 2)]
        self.refresh(windows, [{"pid": 1}, {"pid": 2}])
        self.deck.cursor = "@1"

        self.deck.key("u")
        self.assertEqual(self.deck.unread, {"@1"})

        self.refresh(windows, [{"pid": 1}, {"pid": 2}])
        self.assertEqual(self.deck.unread, {"@1"})

        with mock.patch.object(tmux, "sessions"), mock.patch.object(tmux, "ui"):
            self.deck.activate(self.deck.rows[0])
        self.assertEqual(self.deck.unread, set())

    def test_f_opens_the_completed_folder(self):
        with tempfile.TemporaryDirectory() as root:
            target = os.path.join(root, "solo")
            os.mkdir(target)
            screen = mock.Mock()
            screen.getmaxyx.return_value = (20, 80)
            screen.get_wch.side_effect = ["s", "o", "l", "\t", "\n"]
            self.deck.scr = screen
            with mock.patch.dict(os.environ, {"HOME": root, "USERPROFILE": root}), \
                 mock.patch.object(self.deck, "draw"), mock.patch.object(self.deck, "put"), \
                 mock.patch.object(self.deck, "new") as new:
                self.deck.key("f")
            new.assert_called_once()
            self.assertEqual(os.path.normpath(new.call_args.args[0]), os.path.normpath(target))

    def test_d_opens_session_in_selected_sessions_folder(self):
        with tempfile.TemporaryDirectory() as root:
            dirs = {}
            for name in ("tmux", "attached", "background", "external"):
                dirs[name] = os.path.join(root, name)
                os.mkdir(dirs[name])
            sessions = [
                {"pid": 1, "cwd": dirs["tmux"]},
                {"pid": 4, "cwd": dirs["attached"], "kind": "background", "sessionId": "attach12-3456"},
                {"pid": 2, "cwd": dirs["background"], "kind": "background", "sessionId": "bg-1"},
                {"pid": 3, "cwd": dirs["external"], "kind": "interactive", "entrypoint": "cli", "tty": "ttys002"},
            ]
            self.refresh([window("@1", 1, active="1"), window("@2", 99, job="attach12")], sessions)
            for key, want in (("@1", dirs["tmux"]), ("@2", dirs["attached"]),
                              ("p2", dirs["background"]), ("p3", dirs["external"])):
                with self.subTest(key=key):
                    self.deck.cursor = key
                    with mock.patch.object(tmux, "sessions", return_value=mock.Mock(returncode=0, stdout="@9\n")) as tm, \
                         mock.patch.object(tmux, "ui") as ui:
                        self.deck.key("d")
                    self.assertEqual(tm.call_args_list[0], mock.call(
                        "new-window", "-t", "main:", "-c", want, "-P", "-F", "#{window_id}",
                        *claude.command(self.deck.settings)))
                    self.assertEqual(self.deck.cursor, "@9")
                    ui.assert_called_once_with("select-pane", "-t", "deck:0.1")

    def test_d_reports_missing_or_invalid_cwd(self):
        for session in ({"pid": 1}, {"pid": 1, "cwd": None}, {"pid": 1, "cwd": ""}, {"pid": 1, "cwd": 123}):
            with self.subTest(session=session):
                self.refresh([window("@1", 1, active="1")], [session])
                self.deck.cursor = "@1"
                with mock.patch.object(self.deck, "new") as new:
                    self.deck.key("d")
                    new.assert_not_called()
                self.assertEqual(self.deck.msg, "Folder unknown")

    def test_d_reports_deleted_folder(self):
        with tempfile.TemporaryDirectory() as parent:
            gone = os.path.join(parent, "deleted")
            os.mkdir(gone)
            os.rmdir(gone)
            self.refresh([window("@1", 1, active="1")], [{"pid": 1, "cwd": gone}])
            self.deck.cursor = "@1"
            with mock.patch.object(self.deck, "new") as new:
                self.deck.key("d")
                new.assert_not_called()
            self.assertEqual(self.deck.msg, "No such folder")

    def test_d_on_section_header_asks_for_a_session(self):
        self.refresh([window("@1", 1, active="1")], [{"pid": 1}])
        self.deck.cursor = "section:Sessions"
        with mock.patch.object(self.deck, "new") as new:
            self.deck.key("d")
            new.assert_not_called()
        self.assertEqual(self.deck.msg, "Choose a session first")

    def test_snapshot_keeps_what_the_person_gave_a_session(self):
        live = [{"pid": 1, "sessionId": "abc", "cwd": "/project", "name": "by claude"}]
        given = dict(star="1", section="Work", mark="\U0001f525", label="api", note="todo")
        saved = {"cwd": "/project", "name": "api", "star": "1", "section": "Work", "mark": "\U0001f525",
                 "label": "api", "note": "todo"}
        with mock.patch.object(restore, "save") as save:
            self.refresh([window("@1", 1, **given)], live)
            self.assertEqual(save.call_args.args[0], {"abc": dict(saved, star=True)})
            # The values can change while the session file can't be read, and be taken away again.
            self.refresh([window("@1", 1, mark="blue")], [])
            self.assertEqual(save.call_args.args[0], {"abc": {"cwd": "/project", "name": "api", "mark": "blue"}})
            self.refresh([window("@1", 1, carried="by claude")], live)
            self.assertEqual(save.call_args.args[0], {"abc": {"cwd": "/project", "name": "by claude"}})
        self.assertEqual(self.deck.rows[0]["name"], "by claude")

    def test_session_note(self):
        text = "check |#| 'quotes' # ☕"
        for before, after in [("", text), (text, "changed"), (text, ""), (text, None)]:
            self.refresh([window("@1", 1, active="1", label="api", note=before)], [])
            self.deck.cursor = "@1"
            self.assertEqual(self.deck.rows[0]["name"], "api")
            with mock.patch.object(self.deck, "ask", return_value=after) as ask, mock.patch.object(tmux, "sessions") as tm:
                self.deck.key("t")
            ask.assert_called_once_with("Note (blank = none)", before)
            if after is None:
                tm.assert_not_called()
            elif after:
                tm.assert_called_once_with("set", tmux.SCOPE, "-t", "@1", "@note", after.encode().hex())
            else:
                tm.assert_called_once_with("set", tmux.SCOPE + "u", "-t", "@1", "@note")

    def test_long_note_is_clipped_and_saved_in_full(self):
        note = "test " * 100
        self.deck.scr = mock.Mock()
        self.deck.scr.getmaxyx.return_value = (24, 30)
        with mock.patch.object(restore, "save") as save:
            self.refresh([window("@1", 1, note=note)], [{"pid": 1, "sessionId": "abc", "cwd": "/project"}])
            self.assertEqual(save.call_args.args[0]["abc"]["note"], note)
        with mock.patch.object(self.deck, "put") as put, mock.patch.object(self.deck, "c", return_value=1):
            self.deck.draw()
        self.assertIn(sidebar.fit("  " + note, 29), [call.args[2] for call in put.call_args_list])

    def test_c_sets_emoji_and_color_and_clears_mark(self):
        self.refresh([window("@1", 1, active="1", label="api")], [])
        self.deck.cursor = "@1"
        self.deck.scr = mock.Mock()
        self.deck.scr.getmaxyx.return_value = (24, 30)
        with mock.patch.object(self.deck, "draw"), mock.patch.object(self.deck, "put"):
            # Emoji mark, ignoring forwarded Option shortcuts while keeping plain input.
            self.deck.scr.get_wch.side_effect = ["\x1b", "1", "🔥", "\x1b", "n", "\n"]
            with mock.patch.object(tmux, "sessions") as tm:
                self.deck.key("c")
            tm.assert_called_once_with("set", tmux.SCOPE, "-t", "@1", "@mark", "🔥")

            # Named color is normalized to lowercase.
            self.deck.scr.get_wch.side_effect = [*"Red", "\n"]
            with mock.patch.object(tmux, "sessions") as tm:
                self.deck.key("c")
            tm.assert_called_once_with("set", tmux.SCOPE, "-t", "@1", "@mark", "red")

            # Blank clears the mark.
            self.deck.scr.get_wch.side_effect = [" ", " ", "\n"]
            with mock.patch.object(tmux, "sessions") as tm:
                self.deck.key("c")
            tm.assert_called_once_with("set", tmux.SCOPE + "u", "-t", "@1", "@mark")

            # Escape cancels without changing the mark.
            self.deck.scr.get_wch.side_effect = ["x", "\x1b", sidebar.curses.error("no input")]
            with mock.patch.object(tmux, "sessions") as tm:
                self.deck.key("c")
            tm.assert_not_called()

            # Separator string is sanitized before storing.
            self.deck.scr.get_wch.side_effect = [*"a|#|b", "\n"]
            with mock.patch.object(tmux, "sessions") as tm:
                self.deck.key("c")
            tm.assert_called_once_with("set", tmux.SCOPE, "-t", "@1", "@mark", "a b")

            # Ordinary digits and 'n' still work inside the mark prompt.
            self.deck.scr.get_wch.side_effect = ["1", "n", "\n"]
            with mock.patch.object(tmux, "sessions") as tm:
                self.deck.key("c")
            tm.assert_called_once_with("set", tmux.SCOPE, "-t", "@1", "@mark", "1n")

    def test_c_guards_header_and_external_sessions(self):
        sessions = [
            {"pid": 1},
            {"pid": 2, "kind": "background", "sessionId": "bg-1"},
            {"pid": 3, "kind": "interactive", "entrypoint": "cli", "tty": "ttys002"},
        ]
        self.refresh([window("@1", 1, active="1")], sessions)

        self.deck.cursor = "section:Sessions"
        with mock.patch.object(tmux, "sessions") as tm:
            self.deck.key("c")
        tm.assert_not_called()
        self.assertEqual(self.deck.msg, "Choose a session first")

        for key in ("p2", "p3"):
            with self.subTest(key=key):
                self.deck.cursor = key
                with mock.patch.object(tmux, "sessions") as tm:
                    self.deck.key("c")
                tm.assert_not_called()
                self.assertEqual(self.deck.msg, "Only sessions opened here")

    def test_mark_persists_after_reopening_sidebar(self):
        marks = {}

        def fake_sessions(*args):
            if args[:2] == ("list-windows", "-t"):
                lines = [
                    window("@1", 1, active="1", label="api", mark=marks.get("@1", "")),
                    window("@2", 2, label="web", mark=marks.get("@2", "")),
                ]
                return mock.Mock(stdout="\n".join(lines), returncode=0)
            if args[0] == "set" and args[1] == tmux.SCOPE and args[4] == "@mark":
                marks[args[3]] = args[5]
            elif args[0] == "set" and args[1] == tmux.SCOPE + "u" and args[4] == "@mark":
                marks.pop(args[3], None)
            return mock.Mock(stdout="", returncode=0)

        with mock.patch.object(claude, "live_sessions", return_value={}), \
             mock.patch.object(tmux, "sessions", side_effect=fake_sessions):
            self.deck.refresh()
            self.deck.scr = mock.Mock()
            self.deck.scr.getmaxyx.return_value = (24, 30)
            with mock.patch.object(self.deck, "draw"), mock.patch.object(self.deck, "put"):
                self.deck.cursor = "@1"
                self.deck.scr.get_wch.side_effect = ["🔥", "\n"]
                self.deck.key("c")
                self.deck.cursor = "@2"
                self.deck.scr.get_wch.side_effect = [*"blue", "\n"]
                self.deck.key("c")

            # Reopen sidebar with a fresh Deck instance.
            reopened = sidebar.Deck(None, Settings(self.path))
            reopened.refresh()
            by_key = {r["key"]: r for r in reopened.rows}
            self.assertEqual(by_key["@1"]["mark"], "🔥")
            self.assertEqual(by_key["@2"]["mark"], "blue")

    def test_mark_alignment_at_width_30_with_emoji_color_and_no_mark(self):
        # Without any marks, full 23-column name room stays at x=3.
        self.refresh([window("@1", 1, label="api"), window("@2", 2, label="web")], [])
        unmarked = self.session_lines(width=30)
        self.assertEqual(unmarked["@1"][3], "api".ljust(23))
        self.assertEqual(unmarked["@1"][26], " 1 ")

        # With marks, every row reserves a 3-cell mark column at x=3 and aligns names at x=6.
        self.refresh([
            window("@1", 1, label="api", mark="🔥"),
            window("@2", 2, label="web", mark="red"),
            window("@3", 3, label="ops", mark=""),
        ], [])
        rows = self.session_lines(width=30)
        self.assertEqual(rows["@1"][3], "🔥 ")
        self.assertEqual(rows["@2"][3], "●  ")
        self.assertEqual(rows["@3"][3], "   ")
        for key, label, num in (("@1", "api", " 1 "), ("@2", "web", " 2 "), ("@3", "ops", " 3 ")):
            with self.subTest(key=key):
                self.assertEqual(sidebar.width(rows[key][3]), 3)
                self.assertEqual(rows[key][6], label.ljust(20))
                self.assertEqual(sidebar.width(rows[key][6]), 20)
                self.assertEqual(rows[key][26], num)

    def test_overwide_and_variation_selector_marks_keep_alignment(self):
        self.refresh([
            window("@1", 1, label="multi", mark="🔥🚀"),
            window("@2", 2, label="keycap", mark="1️⃣"),
            window("@3", 3, label="heart", mark="\u2764\ufe0f"),
        ], [])
        rows = self.session_lines(width=30)
        self.assertEqual(rows["@1"][3], "…  ")
        self.assertEqual(rows["@2"][3], "1… ")
        self.assertEqual(rows["@3"][3], "\u2764\ufe0f ")
        for key in ("@1", "@2", "@3"):
            with self.subTest(key=key):
                self.assertEqual(sidebar.width(rows[key][3]), 3)
                self.assertEqual(sidebar.width(rows[key][6]), 20)
                self.assertIn(key[1], rows[key][26])

    def test_mark_with_waiting_timer_at_width_30(self):
        windows = [
            window("@1", 1, label="長いproject name", mark="🚀"),
            window("@2", 2, label="plain"),
        ]
        sessions = [{"pid": 1, "status": "waiting"}]
        with mock.patch.object(sidebar.time, "monotonic") as clock:
            clock.return_value = 100
            self.refresh(windows, sessions)
            clock.return_value = 400
            rows = self.session_lines(width=30)
        self.assertEqual(rows["@1"][0], " ! ")
        self.assertEqual(rows["@1"][3], "🚀 ")
        self.assertEqual(sidebar.width(rows["@1"][6]), 20)
        self.assertTrue(rows["@1"][6].startswith("長いproject"))
        self.assertTrue(rows["@1"][6].endswith(" 5m"))
        self.assertEqual(rows["@1"][26], " 1 ")
        self.assertEqual(rows["@2"][3], "   ")
        self.assertEqual(rows["@2"][6], "plain".ljust(20))

    def test_mark_gutter_hidden_on_undersized_sidebar(self):
        self.refresh([window("@1", 1, label="alpha", mark="🔥")], [])
        rows = self.session_lines(width=11)
        self.assertTrue(rows["@1"][3].startswith("alp"))

    def test_mark_color_pairs_respect_color_pairs_limit(self):
        # 256-color terminal with enough COLOR_PAIRS initializes pairs 8..15.
        self.deck.scr = mock.Mock()
        with mock.patch.object(sidebar.curses, "COLORS", 256, create=True), \
             mock.patch.object(sidebar.curses, "COLOR_PAIRS", 256, create=True), \
             mock.patch.object(sidebar.curses, "init_pair") as init_pair:
            self.deck.paint()
        calls = {c.args[0]: c.args[1:] for c in init_pair.call_args_list}
        for pair_id in range(8, 8 + len(sidebar.MARK_COLORS)):
            self.assertIn(pair_id, calls)
        self.assertEqual(calls[8][0], sidebar.MARK_COLORS["red"][0])
        self.assertEqual(self.deck.mark_display("red"), ("●", 8))

        # 8-color terminal with enough COLOR_PAIRS uses ANSI fallback foregrounds and -1 background.
        with mock.patch.object(sidebar.curses, "COLORS", 8, create=True), \
             mock.patch.object(sidebar.curses, "COLOR_PAIRS", 64, create=True), \
             mock.patch.object(sidebar.curses, "init_pair") as init_pair:
            self.deck.paint()
        calls = {c.args[0]: c.args[1:] for c in init_pair.call_args_list}
        self.assertEqual(calls[8], (sidebar.MARK_COLORS["red"][1], -1))

        # Insufficient COLOR_PAIRS skips out-of-range pairs and falls back safely.
        for limit in (8, 12):
            with self.subTest(limit=limit), \
                 mock.patch.object(sidebar.curses, "COLORS", 256, create=True), \
                 mock.patch.object(sidebar.curses, "COLOR_PAIRS", limit, create=True), \
                 mock.patch.object(sidebar.curses, "init_pair") as init_pair:
                self.deck.paint()
                for c in init_pair.call_args_list:
                    self.assertLess(c.args[0], limit)
                glyph, pair = self.deck.mark_display("red")
                self.assertEqual(glyph, "●")
                if pair is not None:
                    self.assertLess(pair, limit)
        with mock.patch.object(sidebar.curses, "COLORS", 256, create=True), \
             mock.patch.object(sidebar.curses, "COLOR_PAIRS", 8, create=True), \
             mock.patch.object(sidebar.curses, "init_pair"):
            self.deck.paint()
            self.assertEqual(self.deck.mark_display("red"), ("●", None))

    def test_mark_swatch_uses_color_pair_only_when_not_highlighted(self):
        self.refresh([
            window("@1", 1, active="0", label="idle", mark="red"),
            window("@2", 2, active="1", label="curr", mark="red"),
            window("@3", 3, active="0", label="sel", mark="red"),
        ], [])
        self.deck.focused = True
        self.deck.cursor = "@3"
        self.deck.scr = mock.Mock()
        self.deck.scr.getmaxyx.return_value = (24, 30)
        with mock.patch.object(sidebar.curses, "COLORS", 256, create=True), \
             mock.patch.object(sidebar.curses, "COLOR_PAIRS", 256, create=True), \
             mock.patch.object(sidebar.curses, "init_pair"), \
             mock.patch.object(sidebar.curses, "color_pair", side_effect=lambda n: n << 8):
            self.deck.paint()
            self.deck.draw()
        attrs = {}
        for call in self.deck.scr.addstr.call_args_list:
            y, x, text, attr = call.args
            row = self.deck.hit.get(y)
            if isinstance(row, dict) and x == 3:
                attrs[row["key"]] = attr
        self.assertEqual(attrs["@1"], 8 << 8)
        self.assertEqual(attrs["@2"], (5 << 8) | sidebar.curses.A_BOLD)
        self.assertEqual(attrs["@3"], sidebar.curses.A_REVERSE)

    def test_label_with_separator_keeps_name_and_mark(self):
        self.refresh([window("@1", 1, mark="🔥", label="a|#|b")], [])
        self.assertEqual(self.deck.rows[0]["name"], "a|#|b")
        self.assertEqual(self.deck.rows[0]["mark"], "🔥")


    def visible(self):
        return [i.get("header") or i["name"] for i in self.deck.nav]

    def test_stars_and_custom_sections(self):
        rows = self.refresh([window("@1", 1, label="a"), window("@2", 2, section="Work", label="b"),
                             window("@3", 3, star="1", section="Work", label="c")], [])
        self.assertEqual(rows, [("Starred", "c"), ("Work", "b"), ("Sessions", "a")])

    def test_collapsed_section_still_shows_what_needs_you(self):
        self.deck.toggle("Work")
        self.refresh([window("@1", 1, active="1", label="a"), window("@2", 2, section="Work", label="b"),
                      window("@3", 3, section="Work", label="c")], [{"pid": 3, "status": "waiting"}])
        self.assertEqual(self.visible(), ["Work", "c", "Sessions", "a"])
        self.deck.toggle("Work")
        self.deck.arrange()
        self.assertEqual(self.visible(), ["Work", "b", "c", "Sessions", "a"])

    def test_moving_a_section_is_remembered(self):
        windows = [window("@1", 1, label="a"), window("@2", 2, section="Work", label="b")]
        self.refresh(windows, [])
        self.deck.shift(self.deck.nav[0], 1)
        self.deck.settings = Settings(self.path)
        self.refresh(windows, [])
        self.assertEqual(self.deck.sections, ["Sessions", "Work"])

    def test_new_sections_get_their_usual_place(self):
        self.assertEqual(sidebar.ordered(["Sessions", "Work", "Starred", "Shells"], ["Shells", "Sessions"]),
                         ["Starred", "Work", "Shells", "Sessions"])

    def test_git_branch_setting_is_off_by_default_and_can_be_enabled(self):
        self.assertFalse(self.deck.settings["branch"])
        with mock.patch.object(sidebar.subprocess, "run") as git:
            self.refresh([window("@1", 1, active="1")], [{"pid": 1, "cwd": "/project"}])
            git.assert_not_called()
        self.deck.change("branch", 1)
        self.assertTrue(self.deck.settings["branch"])

    def test_space_selects_sessions_toggles_sections_and_skips_other_windows(self):
        self.refresh([window("@1", 1, label="One")], [{"pid": 2, "tty": "ttys009", "cwd": "/tmp"}])
        self.deck.cursor = "@1"
        self.deck.key(" ")
        self.assertEqual(self.deck.selected, {"@1"})
        self.deck.key(" ")
        self.assertEqual(self.deck.selected, set())

        self.deck.cursor = "section:Sessions"
        self.deck.key(" ")
        self.assertIn("Sessions", self.deck.settings["collapsed"])
        self.assertEqual(self.deck.selected, set())

        other = next(r for r in self.deck.rows if not r["win"])
        self.deck.cursor = other["key"]
        self.deck.key(" ")
        self.assertEqual(self.deck.selected, set())
        self.assertEqual(self.deck.msg, "Only sessions opened here")

    def test_esc_clears_selection_before_moving_to_session(self):
        self.refresh([window("@1", 1, label="One"), window("@2", 2, label="Two")], [])
        self.deck.selected = {"@1", "@2"}
        with mock.patch.object(self.deck, "to_main") as to_main:
            self.deck.key("\x1b")
            to_main.assert_not_called()
            self.assertEqual(self.deck.selected, set())
            self.deck.key("\x1b")
            to_main.assert_called_once()

    def test_selected_rows_are_marked_without_color(self):
        self.refresh([window("@1", 1, label="Alpha"), window("@2", 2, label="Beta")], [])
        self.deck.selected = {"@1"}
        self.deck.scr = mock.Mock()
        self.deck.scr.getmaxyx.return_value = (24, 30)
        with mock.patch.object(self.deck, "c", return_value=0):
            self.deck.draw()
        drawn = {}
        for call in self.deck.scr.addstr.call_args_list:
            y, x, text = call.args[:3]
            drawn.setdefault(y, []).append((x, text))
        rows = ["".join(text for _, text in sorted(items)) for _, items in sorted(drawn.items())]
        alpha_line = next(line for line in rows if "Alpha" in line)
        beta_line = next(line for line in rows if "Beta" in line)
        self.assertTrue(alpha_line.startswith("✓"))
        self.assertFalse(beta_line.startswith("✓"))

    def test_selected_session_that_disappears_drops_out(self):
        self.refresh([window("@1", 1, label="One"), window("@2", 2, label="Two")], [])
        self.deck.selected = {"@1", "@2"}
        self.refresh([window("@1", 1, label="One")], [])
        self.assertEqual(self.deck.selected, {"@1"})

    def test_star_and_move_act_on_all_selected(self):
        self.refresh([window("@1", 1, label="One"), window("@2", 2, star="1", label="Two")], [])
        self.deck.selected = {"@1", "@2"}
        self.deck.cursor = "section:Sessions"
        with mock.patch.object(tmux, "sessions") as tm:
            self.deck.key("*")
        self.assertEqual(tm.call_args_list, [
            mock.call("set", tmux.SCOPE, "-t", "@2", "@star", "1"),
            mock.call("set", tmux.SCOPE, "-t", "@1", "@star", "1"),
        ])

        self.refresh([window("@1", 1, star="1", label="One"), window("@2", 2, star="1", label="Two")], [])
        with mock.patch.object(tmux, "sessions") as tm:
            self.deck.key("*")
        self.assertEqual(tm.call_args_list, [
            mock.call("set", tmux.SCOPE + "u", "-t", "@1", "@star"),
            mock.call("set", tmux.SCOPE + "u", "-t", "@2", "@star"),
        ])

        with mock.patch.object(self.deck, "ask", return_value="Work") as ask, \
             mock.patch.object(tmux, "sessions") as tm:
            self.deck.key("m")
        ask.assert_called_once()
        self.assertEqual(tm.call_args_list, [
            mock.call("set", tmux.SCOPE, "-t", "@1", "@section", "Work"),
            mock.call("set", tmux.SCOPE + "u", "-t", "@1", "@star"),
            mock.call("set", tmux.SCOPE, "-t", "@2", "@section", "Work"),
            mock.call("set", tmux.SCOPE + "u", "-t", "@2", "@star"),
        ])

    def test_close_several_with_one_answer(self):
        self.refresh([window("@1", 1, label="One"), window("@2", 2, label="Two"),
                      window("@3", 3, label="Three")], [{"pid": 1, "status": "busy"}])
        self.deck.selected = {"@1", "@2"}
        self.deck.remembered = {
            "@1": ("s1", {"cwd": "/a", "name": "One"}),
            "@2": ("s2", {"cwd": "/b", "name": "Two"}),
            "@3": ("s3", {"cwd": "/c", "name": "Three"}),
        }
        with mock.patch.object(self.deck, "ask", return_value="y") as ask, \
             mock.patch.object(tmux, "sessions", return_value=mock.Mock(returncode=0)) as tm, \
             mock.patch.object(sidebar.restore, "save") as save:
            self.deck.key("x")
        ask.assert_called_once()
        prompt = ask.call_args.args[0]
        self.assertIn("2", prompt)
        self.assertIn("1 working", prompt)
        self.assertEqual(tm.call_args_list, [
            mock.call("kill-window", "-t", "@1"),
            mock.call("kill-window", "-t", "@2"),
        ])
        self.assertEqual(self.deck.selected, set())
        self.assertEqual(list(self.deck.remembered), ["@3"])
        save.assert_called_once_with({"s3": {"cwd": "/c", "name": "Three"}})

    def test_close_several_answering_no(self):
        self.refresh([window("@1", 1, label="One"), window("@2", 2, label="Two")], [])
        self.deck.selected = {"@1", "@2"}
        self.deck.remembered = {"@1": ("s1", {"cwd": "/a", "name": "One"})}
        with mock.patch.object(self.deck, "ask", return_value="n") as ask, \
             mock.patch.object(tmux, "sessions") as tm:
            self.deck.key("x")
        ask.assert_called_once()
        tm.assert_not_called()
        self.assertEqual(self.deck.selected, {"@1", "@2"})
        self.assertIn("@1", self.deck.remembered)

    def test_close_several_when_one_fails(self):
        self.refresh([window("@1", 1, label="One"), window("@2", 2, label="Two")], [])
        self.deck.selected = {"@1", "@2"}
        self.deck.remembered = {
            "@1": ("s1", {"cwd": "/a", "name": "One"}),
            "@2": ("s2", {"cwd": "/b", "name": "Two"}),
        }
        with mock.patch.object(self.deck, "ask", return_value="y"), \
             mock.patch.object(tmux, "sessions", side_effect=[mock.Mock(returncode=0), mock.Mock(returncode=1)]), \
             mock.patch.object(sidebar.restore, "save") as save:
            self.deck.key("x")
        self.assertEqual(self.deck.selected, {"@2"})
        self.assertEqual(list(self.deck.remembered), ["@2"])
        save.assert_called_once_with({"s2": {"cwd": "/b", "name": "Two"}})
        self.assertEqual(self.deck.msg, "Couldn't close 1 session")


class Notifications(unittest.TestCase):
    def test_session_name_is_data_on_both_platforms(self):
        name = '- "two words" & <debug> $HOME'
        for platform in ("darwin", "linux"):
            with self.subTest(platform=platform), mock.patch.object(sys, "platform", platform), \
                    mock.patch("threading.Thread") as worker:
                sidebar.notify(name, True)
                worker.return_value.start.assert_called_once_with()
                args = worker.call_args.kwargs["args"]
                if platform == "darwin":
                    self.assertEqual(args[:2], ("osascript", "-e"))
                    self.assertNotIn(name, args[2])
                    self.assertIn(name, args[-1])
                else:
                    self.assertEqual(args[:3], ("notify-send", "--", "deckrail"))
                    self.assertIn('&amp; &lt;debug&gt; $HOME', args[-1])
                    with mock.patch.object(subprocess, "run", side_effect=FileNotFoundError):
                        worker.call_args.kwargs["target"](*args)

    def toast(self, name, **run):
        """Notify as on Windows. Returns the command for PowerShell, which is mocked, and its options."""
        with mock.patch.object(sys, "platform", "win32"), mock.patch.dict(os.environ, SystemRoot=r"D:\Windows"), \
                mock.patch("threading.Thread") as worker, mock.patch.object(subprocess, "run", **run) as started:
            sidebar.notify(name, True)
            worker.return_value.start.assert_called_once_with()
            started.assert_not_called()  # that is up to the thread, so the sidebar never waits for it
            worker.call_args.kwargs["target"](*worker.call_args.kwargs["args"])
        started.assert_called_once()
        return started.call_args[0][0], started.call_args[1]

    def test_windows_setting_is_there(self):
        self.assertIn(("notifications", "Desktop notifications"), sidebar.SETTINGS)

    def test_windows_gets_the_name_only_through_the_environment(self):
        name = '"two" \'words\' $(calc) `calc` %PATH% <b>&amp;]]> ; calc\n-File x.ps1 \u65e5\U0001f680' + "x" * 500
        command, options = self.toast(name)
        self.assertEqual(command, [r"D:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe",
                                   "-NoProfile", "-NonInteractive", "-Command", windows.TOAST])
        self.assertEqual(options["env"]["DECKRAIL_TITLE"], "deckrail")
        self.assertEqual(options["env"]["DECKRAIL_TEXT"], "Waiting for you: " + name)
        self.assertEqual(options["creationflags"], 0x08000000)  # CREATE_NO_WINDOW
        self.assertEqual({options[s] for s in ("stdin", "stdout", "stderr")}, {subprocess.DEVNULL})
        self.assertEqual(options["timeout"], 10)

    def test_windows_drops_characters_that_xml_does_not_allow(self):
        _, options = self.toast("a\0b\x1b[31mc\x07\ud83d\uffff\td\n\U0001f680")
        self.assertEqual(options["env"]["DECKRAIL_TEXT"], "Waiting for you: ab[31mc\td\n\U0001f680")

    def test_windows_ignores_a_missing_or_hanging_powershell(self):
        for error in FileNotFoundError(), PermissionError(), subprocess.TimeoutExpired("powershell.exe", 10):
            with self.subTest(error=error):
                self.toast("Build", side_effect=error)
                self.assertFalse(windows.one_toast.locked())

    def test_windows_starts_one_powershell_at_a_time(self):
        running, most = [], []
        def run(*args, **options):
            running.append(1)
            most.append(len(running))
            time.sleep(0.02)
            running.pop()
        with mock.patch.object(subprocess, "run", run):
            threads = [threading.Thread(target=windows.toast, args=("deckrail", str(n))) for n in range(3)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
        self.assertEqual(most, [1, 1, 1])

    def test_no_helper_on_unsupported_platforms(self):
        with mock.patch.object(sys, "platform", "freebsd14"), mock.patch("threading.Thread") as worker:
            sidebar.notify("Build", False)
            worker.assert_not_called()


class Preferences(unittest.TestCase):
    def load(self, text):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.path = d.name + "/config.json"
        with open(self.path, "w") as f:
            f.write(text)
        return Settings(self.path)

    def test_bad_values_fall_back(self):
        s = self.load('{"width": "wide", "permissions": "yolo", "collapsed": [1], "hints": 1, "theme": "gone"}')
        self.assertEqual((s["width"], s["permissions"], s["collapsed"], s["hints"]), (30, "default", [], True))
        self.assertEqual(s.theme(), s.themes()["default"])

    def test_invalid_setting_warns_without_rewriting(self):
        original = '{"width": 500}'
        s = self.load(original)
        self.assertEqual(s["width"], 30)
        self.assertEqual(s.warning, "width ignored")
        with open(self.path) as f:
            self.assertEqual(f.read(), original)

    def test_invalid_settings_warn_in_default_order(self):
        s = self.load('{"hints": 1, "width": 500, "permissions": "yolo", "unknown": 0}')
        self.assertEqual(s.warning, "permissions, width, hints ignored")
        self.assertEqual((s["permissions"], s["width"], s["hints"]), ("default", 30, True))

    def test_invalid_permission_name_visible_in_narrow_sidebar(self):
        s = self.load('{"width": 20, "permissions": "yolo"}')
        self.assertIn("permissions", sidebar.fit(" " + s.warning, s["width"] - 1))
        self.assertEqual(s.claude_args(), [])

    def test_valid_and_missing_settings_do_not_warn(self):
        for text in ("{}", '{"width": 48, "hints": false}', '{"unknown": 0}'):
            with self.subTest(text=text):
                self.assertEqual(self.load(text).warning, "")
        self.assertEqual(Settings(self.path + ".absent").warning, "")

    def test_broken_file_is_kept(self):
        s = self.load("{oops")
        s["width"] = 40
        with open(self.path + ".broken") as f:
            self.assertEqual(f.read(), "{oops")
        self.assertEqual(Settings(self.path)["width"], 40)

    def test_own_theme(self):
        s = self.load('{"theme": "sea", "themes": {"sea": {"background": 24, "text": 999}}}')
        self.assertEqual((s.theme()["background"], s.theme()["text"]), (24, 250))

    def test_permissions_only_pass_a_flag_when_chosen(self):
        s = self.load("{}")
        with mock.patch.dict(os.environ, DECKRAIL_CLAUDE="/my apps/claude"):
            self.assertEqual(claude.command(s), tmux.program("/my apps/claude"))
            s["permissions"] = "auto"
            self.assertEqual(claude.command(s, "--resume"),
                             tmux.program("/my apps/claude", "--permission-mode", "auto", "--resume"))


class ChosenShortcuts(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.path = d.name + "/config.json"

    def load(self, chosen):
        with open(self.path, "w") as f:
            json.dump({"shortcuts": chosen}, f)
        return Settings(self.path)

    def check(self, chosen, expected, ignored=()):
        keys, names = settings.shortcuts(chosen)
        self.assertEqual(keys, {**settings.SHORTCUTS, **expected})
        self.assertEqual(names, list(ignored))
        warning = ", ".join("shortcuts." + n for n in ignored)
        self.assertEqual(self.load(chosen).warning, warning + " ignored" if ignored else "")

    def test_defaults_match_the_bindings_in_ui_conf(self):
        self.check({}, {})
        self.assertEqual(cli.shortcut_bindings(settings.SHORTCUTS), [])
        with open(os.path.join(tmux.HERE, "ui.conf"), encoding="utf-8") as f:
            conf = f.read()
        bound = re.findall(r"^bind -n M-(\S) ", conf, re.M)
        self.assertEqual(sorted(bound), sorted("123456789" + "".join(
            settings.SHORTCUTS[n] for n in ("new", "find", "focus"))))

    def test_changed_and_turned_off(self):
        self.check({"new": "g", "find": "off"}, {"new": "g", "find": "off"})
        self.check({"new": "N", "focus": ";"}, {"new": "N", "focus": ";"})
        self.check({"new": "1", "sessions": "off"}, {"new": "1", "sessions": "off"})
        everything = dict.fromkeys(settings.SHORTCUTS, "off")
        self.check(everything, everything)

    def test_refused_keys(self):
        for key in [*"bdfmoptvwyBF[]19", "", "gg", " ", "\t", "é", "⌥", 5, None, True, ["g"], {}]:
            with self.subTest(key=key):
                self.check({"new": key}, {}, ["new"])
        for value in ("1-9", "", True, None, []):
            with self.subTest(sessions=value):
                self.check({"sessions": value}, {}, ["sessions"])
        self.assertEqual(self.load(["g"]).warning, "shortcuts ignored")

    def test_the_same_key_twice(self):
        self.check({"new": "g", "find": "g"}, {}, ["new", "find"])
        # focus isn't chosen here, but its default is taken.
        self.check({"new": "s"}, {}, ["new"])
        # new goes back to n, which then clashes with find.
        self.check({"new": "s", "find": "n"}, {}, ["new", "find"])
        self.check({"new": "g", "find": "g", "focus": "/"}, {}, ["new", "find", "focus"])
        # These don't clash in the end.
        self.check({"new": "s", "focus": "n"}, {"new": "s", "focus": "n"})
        self.check({"new": "s", "focus": "off"}, {"new": "s", "focus": "off"})
        self.check({"new": "off", "find": "off"}, {"new": "off", "find": "off"})

    def test_bindings_keep_the_codes_sent_to_the_sidebar(self):
        keys = settings.shortcuts({"new": "g", "find": "off", "focus": ";", "sessions": "off"})[0]
        for on_windows, semicolon in ((False, "M-\\;"), (True, "M-;")):
            with self.subTest(windows=on_windows), mock.patch.object(tmux, "WINDOWS", on_windows):
                self.assertEqual(cli.shortcut_bindings(keys), [
                    ["unbind", "-n", "M-n"], ["unbind", "-n", "M-/"], ["unbind", "-n", "M-s"],
                    *(["unbind", "-n", "M-" + c] for c in "123456789"),
                    ["bind", "-n", "M-g", "send-keys", "-t", "deck:0.0", "Escape", "n"],
                    ["bind", "-n", semicolon, "if", "-F", "#{pane_at_left}", "select-pane -R", "select-pane -L"]])
        # A key can move to one that another shortcut gave up, so every unbind comes first.
        swapped = cli.shortcut_bindings(settings.shortcuts({"new": "s", "focus": "n"})[0])
        self.assertEqual([c[0] for c in swapped], ["unbind", "unbind", "bind", "bind"])

    def test_hints_and_help_show_the_keys_in_use(self):
        option = "Alt+" if tmux.WINDOWS else "⌥"
        default = sidebar.Deck(mock.Mock(), self.load({}))
        self.assertEqual(default.hints(False), sidebar.HINTS)
        self.assertEqual(default.hints(True), sidebar.PLAIN_HINTS)
        self.assertEqual(default.help_text(False), sidebar.HELP)
        self.assertEqual(default.help_text(True), sidebar.PLAIN_HELP)

        deck = sidebar.Deck(mock.Mock(), self.load({"new": "g", "find": "off", "sessions": "off"}))
        self.assertEqual(deck.hints(False), [option + "g new", option + "s sidebar", *sidebar.HINTS[2:]])
        self.assertEqual(deck.hints(True)[:2], ["Alt+g new", "Alt+s sidebar"])
        self.assertEqual(deck.help_text(False),
                         [("Anywhere", [option + "g new", option + "s   toggle focus"]), *sidebar.HELP[1:]])

        off = sidebar.Deck(mock.Mock(), self.load(dict.fromkeys(settings.SHORTCUTS, "off")))
        self.assertEqual(off.hints(False), sidebar.HINTS[2:])
        self.assertEqual(off.help_text(False), sidebar.HELP[1:])


class OptionKeys(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.deck = sidebar.Deck(mock.Mock(), Settings(d.name + "/config.json"))
        self.deck.scr.getmaxyx.return_value = (24, 80)

    def test_shortcut_key_recognizes_only_forwarded_option_shortcuts(self):
        for ch in "123456789n/":
            with self.subTest(ch=ch):
                self.assertEqual(sidebar.shortcut_key("\x1b" + ch), ch)
                self.assertIsNone(sidebar.shortcut_key(ch))
        for bad in ("\x1b", "\x1b0", "\x1bx", "\x1b12", "", None, sidebar.curses.KEY_DOWN):
            with self.subTest(bad=bad):
                self.assertIsNone(sidebar.shortcut_key(bad))

    def test_read_key_combines_escape_shortcuts_and_restores_timeout(self):
        for wait in (250, -1):
            for ch in ("1", "9", "n"):
                with self.subTest(wait=wait, ch=ch):
                    screen = mock.Mock()
                    screen.get_wch.side_effect = ["\x1b", ch]
                    self.assertEqual(sidebar.read_key(screen, wait), "\x1b" + ch)
                    self.assertEqual(screen.timeout.call_args_list, [mock.call(25), mock.call(wait)])

    def test_read_key_preserves_bare_escape_and_restores_timeout_on_error(self):
        screen = mock.Mock()
        screen.get_wch.side_effect = ["\x1b", sidebar.curses.error("no input")]
        self.assertEqual(sidebar.read_key(screen, 250), "\x1b")
        self.assertEqual(screen.timeout.call_args_list, [mock.call(25), mock.call(250)])

        screen = mock.Mock()
        screen.get_wch.side_effect = ["\x1b", KeyboardInterrupt()]
        with self.assertRaises(KeyboardInterrupt):
            sidebar.read_key(screen, -1)
        self.assertEqual(screen.timeout.call_args_list, [mock.call(25), mock.call(-1)])

    def test_read_key_pushes_back_unrelated_keys(self):
        for nxt, fn_name in (("a", "unget_wch"), ("\x1b", "unget_wch"), (sidebar.curses.KEY_DOWN, "ungetch")):
            with self.subTest(nxt=nxt):
                screen = mock.Mock()
                screen.get_wch.side_effect = ["\x1b", nxt]
                with mock.patch.object(sidebar.curses, fn_name) as push:
                    self.assertEqual(sidebar.read_key(screen, 250), "\x1b")
                    push.assert_called_once_with(nxt)
                self.assertEqual(screen.timeout.call_args_list, [mock.call(25), mock.call(250)])

    def test_read_key_returns_plain_key_without_changing_timeout(self):
        for ch in ("1", "n", "a"):
            screen = mock.Mock()
            screen.get_wch.return_value = ch
            self.assertEqual(sidebar.read_key(screen, 250), ch)
            screen.timeout.assert_not_called()

    def test_ask_ignores_option_shortcuts_and_keeps_plain_digits_and_n(self):
        keys = ["\x1b", "/", "\x1b", "1", "a", "1", "\x1b", "9", "9", "\x1b", "n", "n", "\n"]
        self.deck.scr.get_wch.side_effect = keys
        with mock.patch.object(self.deck, "draw"), mock.patch.object(self.deck, "put"):
            self.assertEqual(self.deck.ask("Prompt"), "a19n")
        self.assertEqual(self.deck.scr.timeout.call_args_list[-1], mock.call(250))

        self.deck.scr.get_wch.side_effect = ["\x1b", "1", "\x1b", sidebar.curses.error("no input")]
        with mock.patch.object(self.deck, "draw"), mock.patch.object(self.deck, "put"):
            self.assertIsNone(self.deck.ask("Prompt", "keep"))

    def test_rename_section_and_folder_prompts_ignore_option_shortcuts(self):
        with mock.patch.object(claude, "live_sessions", return_value={}), mock.patch.object(tmux, "ui"), \
             mock.patch.object(tmux, "sessions", return_value=mock.Mock(
                 stdout=window("@1", 1, active="1", section="Work", label="x"))):
            self.deck.refresh()

        with mock.patch.object(self.deck, "draw"), mock.patch.object(self.deck, "put"):
            # Rename session
            self.deck.cursor = "@1"
            self.deck.scr.get_wch.side_effect = ["\x1b", "1", "2", "\x1b", "n", "n", "\n"]
            with mock.patch.object(tmux, "sessions") as tm:
                self.deck.key("e")
            tm.assert_called_once_with("set", tmux.SCOPE, "-t", "@1", "@label", "x2n")

            # Move to section
            self.deck.scr.get_wch.side_effect = ["\x1b", "2", "1", "\x1b", "n", "n", "\n"]
            with mock.patch.object(tmux, "sessions") as tm:
                self.deck.key("m")
            self.assertEqual(tm.call_args_list[0], mock.call("set", tmux.SCOPE, "-t", "@1", "@section", "Work1n"))

            # Rename section
            self.deck.cursor = "section:Work"
            self.deck.scr.get_wch.side_effect = ["\x1b", "3", "9", "\x1b", "n", "n", "\n"]
            with mock.patch.object(tmux, "sessions") as tm:
                self.deck.key("e")
            tm.assert_called_once_with("set", tmux.SCOPE, "-t", "@1", "@section", "Work9n")

            # Folder prompt
            with tempfile.TemporaryDirectory() as root:
                target = os.path.join(root, "dir1n")
                os.mkdir(target)
                self.deck.scr.get_wch.side_effect = [
                    "\x7f", "\x7f", *list(root + os.sep), "\x1b", "1", "d", "i", "r", "\x1b", "n", "1", "n", "\n",
                ]
                with mock.patch.object(self.deck, "new") as new:
                    self.deck.key("f")
                new.assert_called_once_with(target)


class Stop(unittest.TestCase):
    def test_question_counts_only_running_deckrail_sessions(self):
        for statuses, detail in [
            (["idle"], ""),
            (["busy", "busy"], " (2 working)"),
            (["waiting", "blocked"], " (2 waiting)"),
            (["busy", "blocked"], " (1 working, 1 waiting)"),
            ([None, "busy"], " (1 working)"),
        ]:
            with self.subTest(statuses=statuses):
                windows = [dict(dead=False, kind="claude", session={"status": s} if s else {})
                           for s in statuses]
                windows.extend([dict(dead=False, kind="shell", session={"status": "busy"}),
                                dict(dead=True, kind="claude", session={"status": "blocked"}),
                                dict(dead=False, kind="claude", session=None)])
                extra = [dict(session={"status": "waiting"})]
                with mock.patch.object(cli, "tmux") as server, \
                     mock.patch.object(claude, "discover", return_value=(windows, extra)), \
                     mock.patch("builtins.input", return_value="n") as ask:
                    server.sessions.return_value.stdout = "window\n" * len(windows)
                    self.assertEqual(cli.stop(False), 1)
                    ask.assert_called_once_with("End %d open sessions%s? y/n " % (len(windows), detail))
                    server.ui.assert_not_called()
                    server.sessions.assert_called_once_with("list-windows", "-t", "main")

    def test_can_confirm_when_discovery_fails(self):
        with mock.patch.object(cli, "tmux") as server, \
             mock.patch.object(claude, "discover", side_effect=OSError), \
             mock.patch("builtins.input", return_value="y") as ask, mock.patch.object(restore, "save") as save:
            server.sessions.return_value.stdout = "window\n"
            self.assertEqual(cli.stop(False), 0)
            ask.assert_called_once_with("End 1 open session? y/n ")
            server.ui.assert_called_once_with("kill-server")
            self.assertEqual(server.sessions.call_args, mock.call("kill-server"))
            save.assert_called_once_with({})

    def test_yes_skips_question_and_status_lookup(self):
        with mock.patch.object(cli, "tmux") as server, mock.patch.object(claude, "discover") as discover, \
             mock.patch("builtins.input") as ask, mock.patch.object(restore, "save"):
            server.sessions.return_value.stdout = "window\n"
            self.assertEqual(cli.stop(True), 0)
            discover.assert_not_called()
            ask.assert_not_called()
            server.ui.assert_called_once_with("kill-server")


class Status(unittest.TestCase):
    def run_status(self, windows, sessions, as_json=False, returncode=0, stderr=""):
        found = {s["pid"]: dict({"tty": "ttys001", "kind": "interactive", "entrypoint": "cli"}, **s) for s in sessions}
        out = io.StringIO()
        args = ["status", "--json"] if as_json else ["status"]
        with contextlib.redirect_stdout(out), \
             mock.patch.object(tmux, "problem", return_value=None), \
             mock.patch.object(claude, "live_sessions", return_value=found), \
             mock.patch.object(tmux, "sessions", return_value=mock.Mock(
                 stdout="\n".join(windows), stderr=stderr, returncode=returncode)) as tm, \
             mock.patch.object(tmux, "ui", side_effect=AssertionError("status must not touch ui tmux server")), \
             mock.patch.object(cli, "Settings", side_effect=AssertionError("status must not construct Settings")), \
             mock.patch.object(cli, "start", side_effect=AssertionError("status must not start sessions")), \
             mock.patch.object(sidebar, "notify", side_effect=AssertionError("status must not notify")):
            code = cli.main(args)
        self.assertEqual(code, 0)
        tm.assert_called_once_with("list-windows", "-t", "main", "-F", claude.WINDOW_FORMAT)
        return out.getvalue()

    def test_empty_and_missing_server(self):
        self.assertEqual(self.run_status([], [], returncode=1, stderr="no server running"), "")
        self.assertEqual(json.loads(self.run_status([], [], as_json=True, returncode=1, stderr="no server running")), [])

    @mock.patch.object(claude, "WINDOWS", False)
    def test_text_json_parity_labels_fallbacks_and_exclusions(self):
        windows = [
            window("@1", 10, label="Custom API"),
            window("@2", 20, kind="shell"),
            window("@3", 30, dead="1", label="Crashed"),
            window("@4", 40, kind="claude"),           # unmatched new placeholder
            window("@5", 50, kind="resume"),           # unmatched resume placeholder
            window("@6", 60, kind="resume"),           # matched resumed session
            window("@7", 77, job="abcdefgh", label="Attached job"),
            window("@8", 80),                          # matched session with no name/status
        ]
        sessions = [
            {"pid": 10, "name": "api", "status": "busy"},
            {"pid": 20, "name": "ignored-shell", "status": "idle"},
            {"pid": 30, "name": "ignored-dead", "status": "busy"},
            {"pid": 60, "status": "waiting"},          # missing name -> Resume a session
            {"pid": 70, "name": "bg-job", "kind": "background", "sessionId": "abcdefgh-1", "status": "idle"},
            {"pid": 80},                               # missing name & status -> New session / unknown
            {"pid": 90, "name": "bg-extra", "kind": "background", "sessionId": "12345678-9",
             "status": "blocked", "startedAt": 1},
            {"pid": 91, "name": "other-cli", "status": "idle", "startedAt": 2},
            {"pid": 92, "name": "non-cli", "entrypoint": "ide", "status": "busy", "startedAt": 3},
            {"pid": 93, "name": "no-tty", "tty": "", "status": "busy", "startedAt": 4},
            {"pid": 94, "startedAt": 5},              # external missing name & status
        ]
        expected = [
            {"name": "Custom API", "status": "busy"},
            {"name": "Resume a session", "status": "waiting"},
            {"name": "Attached job", "status": "idle"},
            {"name": "New session", "status": "unknown"},
            {"name": "bg-extra", "status": "blocked"},
            {"name": "other-cli", "status": "idle"},
            {"name": "Unnamed session", "status": "unknown"},
        ]
        parsed = json.loads(self.run_status(windows, sessions, as_json=True))
        self.assertEqual(parsed, expected)
        for item in parsed:
            self.assertEqual(set(item.keys()), {"name", "status"})

        text_lines = self.run_status(windows, sessions, as_json=False).splitlines()
        self.assertEqual(len(text_lines), len(expected))
        for line, item in zip(text_lines, expected):
            got_status, got_name = line.split(None, 1)
            self.assertEqual((got_status, got_name), (item["status"], item["name"]))

        # Sidebar still receives shells, dead panes, and unmatched placeholders.
        with tempfile.TemporaryDirectory() as d:
            deck = sidebar.Deck(None, Settings(d + "/config.json"))
            found = {s["pid"]: dict({"tty": "ttys001", "kind": "interactive", "entrypoint": "cli"}, **s) for s in sessions}
            with mock.patch.object(claude, "live_sessions", return_value=found), mock.patch.object(tmux, "ui"), \
                 mock.patch.object(tmux, "sessions", return_value=mock.Mock(stdout="\n".join(windows))):
                deck.refresh()
            by_key = {r["key"]: r for r in deck.rows}
            self.assertEqual(by_key["@2"]["section"], "Shells")
            self.assertEqual(by_key["@3"]["status"], "exited")
            self.assertEqual(by_key["@4"]["name"], "New session")
            self.assertEqual(by_key["@5"]["name"], "Resume a session")

    def test_windows_descendant_matching(self):
        parent = {200: 100, 300: 200}
        with mock.patch.object(claude, "WINDOWS", True), \
             mock.patch.object(windows, "parents", return_value=parent):
            parsed = json.loads(self.run_status(
                [window("@1", 100, label="Win child")],
                [{"pid": 300, "name": "claude-win", "status": "busy"}],
                as_json=True))
        self.assertEqual(parsed, [{"name": "Win child", "status": "busy"}])

    def test_unicode_and_control_character_handling(self):
        raw_name = "日本語\x1b[31m\n🚀\x07"
        raw_status = "bu\rsy\x00"
        windows = [window("@1", 1)]
        sessions = [{"pid": 1, "name": raw_name, "status": raw_status}]
        parsed = json.loads(self.run_status(windows, sessions, as_json=True))
        self.assertEqual(parsed, [{"name": raw_name, "status": raw_status}])

        text = self.run_status(windows, sessions, as_json=False)
        lines = text.splitlines()
        self.assertEqual(len(lines), 1)
        self.assertNotIn("\x1b", lines[0])
        self.assertNotIn("\x07", lines[0])
        self.assertNotIn("\x00", lines[0])
        self.assertIn("日本語", lines[0])
        self.assertIn("🚀", lines[0])
        self.assertTrue(lines[0].startswith("busy"))

    def test_reconfigures_non_utf8_stdout(self):
        fake_stdout = mock.Mock(encoding="cp1252")
        with mock.patch.object(sys, "stdout", fake_stdout), \
             mock.patch.object(claude, "discover", return_value=([], [])):
            self.assertEqual(cli.status(as_json=True), 0)
        fake_stdout.reconfigure.assert_called_once_with(encoding="utf-8", errors="replace")

    def test_status_does_not_import_sidebar_or_curses(self):
        env = dict(os.environ, PYTHONPATH=os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src"))
        code = (
            "import json, sys\n"
            "from unittest import mock\n"
            "from deckrail import claude, cli, tmux\n"
            "with mock.patch.object(tmux, 'problem', return_value=None), "
            "mock.patch.object(claude, 'discover', return_value=([], [])):\n"
            "    assert cli.main(['status', '--json']) == 0\n"
            "assert 'deckrail.sidebar' not in sys.modules\n"
            "assert 'curses' not in sys.modules\n"
            "assert 'deckrail.wincurses' not in sys.modules\n"
        )
        result = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)


class Go(unittest.TestCase):
    WINDOWS = [window("@1", 1, label="API"), window("@2", 2, label="api tests"), window("@3", 3, label="Web site"),
               window("@4", 4, label="web"), window("@5", 5, label="Web")]

    def go(self, name, windows=None, sessions=(), clients="/dev/ttys001: deck", returncode=0):
        """Run `deckrail go`. Returns the exit code, the output and the tmux commands that change something."""
        found = {s["pid"]: dict({"tty": "ttys001", "kind": "interactive", "entrypoint": "cli"}, **s) for s in sessions}
        listed = mock.Mock(stdout="\n".join(self.WINDOWS if windows is None else windows), returncode=0)
        calls = []

        def run(*args):
            if args[0] == "list-windows":
                return listed
            calls.append(args)
            return mock.Mock(stdout="", returncode=returncode)

        def ui(*args):
            if args[0] == "list-clients":
                return mock.Mock(stdout=clients)
            calls.append(args)
            return mock.Mock(stdout="", returncode=0)

        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), \
             mock.patch.object(tmux, "problem", return_value=None), \
             mock.patch.object(claude, "live_sessions", return_value=found), \
             mock.patch.object(tmux, "sessions", side_effect=run), mock.patch.object(tmux, "ui", side_effect=ui):
            code = cli.main(["go", name])
        return code, out.getvalue() + err.getvalue(), calls

    def switched(self, win):
        return 0, "", [("select-window", "-t", "main:" + win), ("select-pane", "-t", "deck:0.1")]

    def test_exact_name_wins_over_part_of_another(self):
        self.assertEqual(self.go("api"), self.switched("@1"))
        self.assertEqual(self.go("WEB SITE"), self.switched("@3"))

    def test_same_case_wins_when_names_differ_only_in_case(self):
        self.assertEqual(self.go("web"), self.switched("@4"))
        self.assertEqual(self.go("Web"), self.switched("@5"))

    def test_part_of_one_name_is_enough(self):
        self.assertEqual(self.go("TEST"), self.switched("@2"))

    def test_several_matches_are_listed_and_nothing_changes(self):
        for name, listed in (("WEB", ["web", "Web"]), ("p", ["API", "api tests"])):
            code, text, calls = self.go(name)
            self.assertEqual((code, calls), (1, []))
            self.assertEqual(text.splitlines(), ["Several sessions match %s:" % name] + ["  " + n for n in listed])

    def test_no_match(self):
        for name in ("nope", "", " "):
            code, text, calls = self.go(name)
            self.assertEqual((code, calls), (1, []))
            self.assertIn("No session matches", text)
        self.assertEqual(self.go("api", windows=[])[0], 1)

    def test_a_session_from_another_terminal_is_not_opened(self):
        code, text, calls = self.go("else", sessions=[{"pid": 9, "name": "Elsewhere"}])
        self.assertEqual((code, text, calls), (1, "Elsewhere isn't open in deckrail.\n", []))

    def test_closed_deckrail_selects_for_next_time(self):
        code, text, calls = self.go("tests", clients="")
        self.assertEqual((code, calls), (0, [("select-window", "-t", "main:@2")]))
        self.assertEqual(text, "deckrail isn't open. You'll see api tests when you run deckrail.\n")

    def test_a_session_that_just_ended(self):
        code, text, calls = self.go("tests", returncode=1)
        self.assertEqual((code, text), (1, "Could not switch to api tests.\n"))
        self.assertEqual(calls, [("select-window", "-t", "main:@2")])

    def test_control_characters_never_reach_the_terminal(self):
        windows = [window("@1", 1, label="a\x1b[31mred"), window("@2", 2, label="a\x07bell")]
        code, text, _ = self.go("a\x1b", windows=windows)
        self.assertEqual(code, 1)
        self.assertEqual(text, "Several sessions match a:\n  a[31mred\n  abell\n")
        self.assertEqual(self.go("a[31mred", windows=windows), self.switched("@1"))


class Wait(unittest.TestCase):
    @staticmethod
    def item(win, name, status, sid="s-" + "@1", dead=False):
        s = {"status": status, "sessionId": sid} if status is not None else None
        return dict(win=win, name=name, dead=dead, kind="claude", session=s)

    def run_wait(self, polls, name="api", extra_args=(), extra=(), interrupt_on_sleep=None):
        clock = [1000.0]
        sleeps = []
        calls = {"discover": 0}
        polls = list(polls)
        out, err = io.StringIO(), io.StringIO()

        def discover(_processes):
            i = calls["discover"]
            calls["discover"] += 1
            step = polls[i] if i < len(polls) else polls[-1]
            if isinstance(step, BaseException):
                raise step
            return step, (list(extra) if i == 0 else [])

        def monotonic():
            return clock[0]

        def sleep(seconds):
            sleeps.append(seconds)
            clock[0] += seconds
            if interrupt_on_sleep is not None and len(sleeps) == interrupt_on_sleep:
                raise KeyboardInterrupt

        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), \
             mock.patch.object(tmux, "problem", return_value=None), \
             mock.patch.object(claude, "Processes", return_value=object()), \
             mock.patch.object(claude, "discover", side_effect=discover), \
             mock.patch.object(time, "monotonic", side_effect=monotonic), \
             mock.patch.object(time, "sleep", side_effect=sleep), \
             mock.patch.object(tmux, "sessions", side_effect=AssertionError("wait must not call tmux directly")), \
             mock.patch.object(tmux, "ui", side_effect=AssertionError("wait must not call ui tmux")), \
             mock.patch.object(cli, "Settings", side_effect=AssertionError("wait must not construct Settings")), \
             mock.patch.object(cli, "start", side_effect=AssertionError("wait must not start sessions")), \
             mock.patch.object(sidebar, "notify", side_effect=AssertionError("wait must not notify")):
            code = cli.main(["wait", name, *extra_args])
        return code, out.getvalue(), err.getvalue(), sleeps, calls["discover"]

    def test_finished_returns_zero(self):
        polls = [
            [self.item("@1", "api", "busy", "s1")],
            [self.item("@1", "api", "busy", "s1")],
            [self.item("@1", "api", "idle", "s1")],
        ]
        code, out, err, sleeps, n = self.run_wait(polls)
        self.assertEqual(code, 0)
        self.assertEqual(out, "")
        self.assertEqual(err, "")
        self.assertEqual(sleeps, [cli.WAIT_INTERVAL, cli.WAIT_INTERVAL])
        self.assertEqual(n, 3)

    def test_not_working_at_start_returns_right_away(self):
        for status in ("idle", "unknown", "", None):
            for extra_args in ((), ("--timeout", "0"), ("--timeout", "5")):
                with self.subTest(status=status, extra_args=extra_args):
                    code, out, err, sleeps, n = self.run_wait(
                        [[self.item("@1", "api", status, "s1")]], extra_args=extra_args)
                    self.assertEqual((code, out, err, sleeps, n), (0, "", "", [], 1))

    def test_waiting_for_you_returns_its_own_code(self):
        for status in ("waiting", "blocked"):
            code, _, err, sleeps, n = self.run_wait([[self.item("@1", "api", status, "s1")]])
            self.assertEqual(code, 2)
            self.assertIn("waiting for you", err)
            self.assertEqual((sleeps, n), ([], 1))
        polls = [
            [self.item("@1", "api", "busy", "s1")],
            [self.item("@1", "api", "blocked", "s1")],
        ]
        code, _, err, sleeps, n = self.run_wait(polls)
        self.assertEqual(code, 2)
        self.assertEqual(sleeps, [cli.WAIT_INTERVAL])
        self.assertEqual(n, 2)

    def test_closed_session_returns_closed_code(self):
        other = self.item("@2", "web", "idle", "s2")
        closed = [
            [self.item("@1", "api", "busy", "s1"), other],
            [other],
        ]
        code, _, err, sleeps, _ = self.run_wait(closed)
        self.assertEqual(code, 3)
        self.assertIn("was closed", err)
        self.assertEqual(sleeps, [cli.WAIT_INTERVAL])

        dead = [
            [self.item("@1", "api", "busy", "s1")],
            [self.item("@1", "api", None, "s1", dead=True)],
        ]
        code, _, _, sleeps, _ = self.run_wait(dead)
        self.assertEqual(code, 3)
        self.assertEqual(sleeps, [cli.WAIT_INTERVAL])

    def test_rename_while_waiting_follows_id_not_name(self):
        polls = [
            [self.item("@1", "api", "busy", "s1"), self.item("@2", "other", "idle", "s2")],
            [self.item("@1", "backend", "busy", "s1"), self.item("@2", "api", "idle", "s2")],
            [self.item("@1", "backend", "busy", "s1"), self.item("@2", "api", "idle", "s2")],
            [self.item("@1", "backend", "idle", "s1"), self.item("@2", "api", "idle", "s2")],
        ]
        code, _, _, sleeps, n = self.run_wait(polls)
        self.assertEqual(code, 0)
        self.assertEqual(sleeps, [cli.WAIT_INTERVAL] * 3)
        self.assertEqual(n, 4)

    def test_follows_session_id_when_there_is_no_window_id(self):
        def bare(name, status):
            return [dict(name=name, dead=False, session={"sessionId": "s1", "status": status})]
        polls = [bare("api", "busy"), bare("renamed", "busy"), bare("renamed", "idle")]
        code, _, _, sleeps, _ = self.run_wait(polls)
        self.assertEqual(code, 0)
        self.assertEqual(sleeps, [cli.WAIT_INTERVAL, cli.WAIT_INTERVAL])

    def test_matches_name_exactly_like_go(self):
        code, _, err, sleeps, n = self.run_wait(
            [[self.item("@1", "api", "busy", "s1"), self.item("@2", "api", "busy", "s2")]])
        self.assertEqual(code, 1)
        self.assertEqual(err.splitlines(), ["Several sessions match api:", "  api", "  api"])
        self.assertEqual((sleeps, n), ([], 1))

        both = [self.item("@1", "api", "busy", "s1"), self.item("@2", "api tests", "busy", "s2")]
        code, _, err, sleeps, _ = self.run_wait([both], name="p")
        self.assertEqual(code, 1)
        self.assertEqual(err.splitlines(), ["Several sessions match p:", "  api", "  api tests"])
        self.assertEqual(sleeps, [])

        for missing in ("nope", "", " "):
            code, _, err, sleeps, n = self.run_wait([both], name=missing)
            self.assertEqual(code, 1)
            self.assertIn("No session matches", err)
            self.assertEqual((sleeps, n), ([], 1))

        code, _, err, sleeps, _ = self.run_wait([both], name="else", extra=[{"name": "Elsewhere"}])
        self.assertEqual((code, err, sleeps), (1, "Elsewhere isn't open in deckrail.\n", []))

        # Unique part of a name is enough, just like `go`.
        later = [self.item("@1", "api", "idle", "s1"), self.item("@2", "api tests", "idle", "s2")]
        code, _, _, sleeps, _ = self.run_wait([both, later], name="tests")
        self.assertEqual((code, sleeps), (0, [cli.WAIT_INTERVAL]))

        weird = [self.item("@1", "a\x1b[31mred", "busy"), self.item("@2", "a\x07bell", "busy")]
        code, _, err, sleeps, _ = self.run_wait([weird], name="a")
        self.assertEqual(code, 1)
        self.assertNotIn("\x1b", err)
        self.assertNotIn("\x07", err)

    def test_timeout_stops_waiting_without_oversleeping(self):
        busy = [self.item("@1", "api", "busy", "s1")]
        code, _, err, sleeps, n = self.run_wait([busy], extra_args=["--timeout", "2.5"])
        self.assertEqual(code, 4)
        self.assertEqual(sleeps, [1.0, 1.0, 0.5])
        self.assertAlmostEqual(sum(sleeps), 2.5)
        self.assertIn("Timed out after 2.5 seconds waiting for api.", err)
        self.assertEqual(n, 4)

        code, _, err, sleeps, n = self.run_wait([busy], extra_args=["--timeout", "0"])
        self.assertEqual((code, sleeps, n), (4, [], 1))
        self.assertIn("Timed out", err)

    def test_negative_timeout_is_rejected_before_looking(self):
        for bad in ("-1", "nan"):
            code, _, err, sleeps, n = self.run_wait([], extra_args=["--timeout", bad])
            self.assertEqual((code, sleeps, n), (1, [], 0))
            self.assertIn("--timeout", err)

    def test_ctrl_c_stops_without_a_traceback(self):
        busy = [self.item("@1", "api", "busy", "s1")]
        code, _, err, _, _ = self.run_wait([busy], interrupt_on_sleep=1)
        self.assertEqual(code, 130)
        self.assertIn("Stopped waiting for api.", err)
        self.assertNotIn("Traceback", err)

        for polls in ([busy, KeyboardInterrupt()], [KeyboardInterrupt()]):
            code, _, err, _, _ = self.run_wait(polls)
            self.assertEqual(code, 130)
            self.assertNotIn("Traceback", err)


class Focus(unittest.TestCase):

    def test_ghostty_focus(self):
        with mock.patch.object(terminals.sys, "platform", "darwin"), \
             mock.patch.object(terminals, "run") as run:
            run.return_value.returncode = 0
            run.return_value.stdout = "ok\n"
            self.assertIs(
                terminals.ghostty("/dev/ttys000"),
                terminals.FocusResult.WINDOW_FOCUSED,
            )
            run.assert_called_once_with(
                "osascript", "-e", terminals.GHOSTTY, "/dev/ttys000"
            )

    def test_ghostty_no_match(self):
        with mock.patch.object(terminals.sys, "platform", "darwin"), \
             mock.patch.object(terminals, "run") as run:
            run.return_value.returncode = 0
            run.return_value.stdout = "no\n"
            self.assertIs(
                terminals.ghostty("/dev/ttys999"),
                terminals.FocusResult.NOT_FOUND,
            )

    def test_ghostty_script_failure(self):
        with mock.patch.object(terminals.sys, "platform", "darwin"), \
             mock.patch.object(terminals, "run") as run:
            run.return_value.returncode = 1
            run.return_value.stdout = ""
            self.assertIs(
                terminals.ghostty("/dev/ttys000"),
                terminals.FocusResult.NOT_FOUND,
            )

    def test_ghostty_skips_non_macos(self):
        for platform in ("linux", "win32"):
            with mock.patch.object(terminals.sys, "platform", platform), \
                 mock.patch.object(terminals, "run") as run:
                self.assertIs(
                    terminals.ghostty("/dev/ttys000"),
                    terminals.FocusResult.NOT_FOUND,
                )
                run.assert_not_called()

    def test_ghostty_skips_empty_tty(self):
        with mock.patch.object(terminals.sys, "platform", "darwin"), \
             mock.patch.object(terminals, "run") as run:
            self.assertIs(
                terminals.ghostty(""),
                terminals.FocusResult.NOT_FOUND,
            )
            run.assert_not_called()


    def test_first_terminal_that_answers_wins(self):
        with mock.patch.object(terminals, "TERMINALS", [lambda t: False, lambda t: t == "/dev/x"]), \
             mock.patch.object(terminals, "external_sockets", return_value=[]):
            self.assertIs(terminals.focus("/dev/x"), terminals.FocusResult.WINDOW_FOCUSED)
            self.assertIs(terminals.focus("/dev/y"), terminals.FocusResult.NOT_FOUND)



    @mock.patch.dict(os.environ)
    @mock.patch.object(terminals, "run")
    def test_kitty_skips_commands_without_socket(self, run):
        os.environ.pop("KITTY_LISTEN_ON", None)
        self.assertIs(terminals.kitty("/dev/pts/2"), terminals.FocusResult.NOT_FOUND)
        run.assert_not_called()

    @mock.patch.dict(terminals.os.environ, {"KITTY_LISTEN_ON": "unix:/tmp/test-kitty"})
    @mock.patch.object(terminals, "_process_tty", side_effect={42: "/dev/pts/2"}.get)
    @mock.patch.object(terminals, "run")
    def test_kitty_focus(self, run, process_tty):
        run.return_value.returncode = 0
        run.return_value.stdout = '[{"tabs":[{"windows":[{"id":1,"pid":41},{"id":2,"pid":42}]}]}]'
        self.assertIs(terminals.kitty("/dev/pts/2"), terminals.FocusResult.WINDOW_FOCUSED)
        run.assert_called_with("kitty", "@", "--to", "unix:/tmp/test-kitty",
                               "focus-window", "--match", "id:2")
        self.assertIs(terminals.kitty("/dev/pts/3"), terminals.FocusResult.NOT_FOUND)
        run.return_value.returncode = 1
        self.assertIs(terminals.kitty("/dev/pts/2"), terminals.FocusResult.NOT_FOUND)

    def konsole_run(self, *args):
        from subprocess import CompletedProcess

        replies = {
            ("list", "--acquired", "--no-legend"): "org.other 4\norg.kde.konsole-123 123",
            ("tree", "--list", "org.kde.konsole-123"): "/Sessions/1\n/Sessions/2\n/Windows/1\n/Windows/2",
            ("/Sessions/1", "processId"): "i 401",
            ("/Sessions/2", "processId"): "i 402",
            ("/Windows/1", "sessionList"): 'as 1 "1"',
            ("/Windows/2", "sessionList"): 'as 1 "2"',
            ("/Windows/2", "setCurrentSession", "i", "2"): "",
            ("/Windows/2", "currentSession"): "i 2",
            ("/Sessions/2", "environment"): 'as 2 "KONSOLE_DBUS_WINDOW=/Windows/2" "WINDOWID=12345"',
            ("xdotool", "windowactivate", "12345"): "",
            ("xdotool", "getactivewindow"): "12345",
        }
        if args[0] == "busctl":
            self.assertEqual(args[:4], ("busctl", "--user", "--auto-start=no", "--timeout=1s"))
            if args[4] == "call":
                self.assertEqual(args[5], "org.kde.konsole-123")
                key = (args[6], *args[8:])
            else:
                key = args[4:]
        else:
            key = args
        return CompletedProcess(args, 0, replies[key], "")

    def test_selects_matching_konsole_tab_and_raises_exact_window(self):
        with mock.patch.object(terminals.sys, "platform", "linux"), \
             mock.patch.object(terminals, "run", side_effect=self.konsole_run) as run, \
             mock.patch.object(terminals, "_process_tty", side_effect={401: "/dev/pts/1", 402: "/dev/pts/2"}.get), \
             mock.patch.dict(os.environ, {"XDG_SESSION_TYPE": "x11"}, clear=True):
            self.assertIs(terminals.konsole("/dev/pts/2"), terminals.FocusResult.WINDOW_FOCUSED)
        self.assertIn(mock.call("xdotool", "windowactivate", "12345"), run.call_args_list)

    def test_konsole_reports_partial_focus_on_wayland(self):
        with mock.patch.object(terminals.sys, "platform", "linux"), \
             mock.patch.object(terminals, "run", side_effect=self.konsole_run) as run, \
             mock.patch.object(terminals, "_process_tty", side_effect={402: "/dev/pts/2"}.get), \
             mock.patch.dict(os.environ, {"WAYLAND_DISPLAY": "wayland-1"}, clear=True):
            self.assertIs(terminals.konsole("/dev/pts/2"), terminals.FocusResult.TAB_SELECTED)
        self.assertFalse(any(call.args[0] == "xdotool" for call in run.call_args_list))

    def test_konsole_without_tool_or_running_service(self):
        from subprocess import CompletedProcess

        with mock.patch.object(terminals.sys, "platform", "linux"):
            for result in (CompletedProcess([], 1, "", "busctl not found"), CompletedProcess([], 0, "org.other", "")):
                with mock.patch.object(terminals, "run", return_value=result) as run:
                    self.assertIs(terminals.konsole("/dev/pts/2"), terminals.FocusResult.NOT_FOUND)
                    run.assert_called_once_with(
                        "busctl", "--user", "--auto-start=no", "--timeout=1s", "list", "--acquired", "--no-legend"
                    )

    def test_konsole_does_not_select_an_unmatched_tab(self):
        with mock.patch.object(terminals.sys, "platform", "linux"), \
             mock.patch.object(terminals, "run", side_effect=self.konsole_run) as run, \
             mock.patch.object(terminals, "_process_tty", return_value="/dev/pts/1"):
            self.assertIs(terminals.konsole("/dev/pts/2"), terminals.FocusResult.NOT_FOUND)
        self.assertFalse(any("setCurrentSession" in call.args for call in run.call_args_list))


    @unittest.skipIf(tmux.WINDOWS, "Unix socket discovery only")
    def test_external_sockets_ignore_own_servers_and_non_sockets(self):
        with tempfile.TemporaryDirectory() as root:
            directory = os.path.join(root, "tmux-%d" % os.getuid())
            os.mkdir(directory)
            outside = os.path.join(root, "custom")
            for path in [os.path.join(directory, name) for name in
                         ("default", "other", "test-ui", "test-s")] + [outside]:
                with open(path, "w"):
                    pass
            with open(os.path.join(directory, "regular"), "w"):
                pass
            os.symlink(os.path.join(directory, "test-ui"), os.path.join(directory, "alias"))
            os.symlink(os.path.join(directory, "other"), os.path.join(directory, "duplicate"))
            def fake_stat(path):
                mode = stat.S_IFREG if os.path.basename(path) == "regular" else stat.S_IFSOCK
                return mock.Mock(st_mode=mode, st_uid=os.getuid())

            with mock.patch.object(terminals.os, "stat", side_effect=fake_stat), \
                 mock.patch.object(terminals, "SOCKET", "test"), \
                 mock.patch.dict(os.environ, {"TMUX_TMPDIR": root, "TMUX": outside + ",42,0"}):
                self.assertEqual(set(terminals.external_sockets()),
                                 {os.path.realpath(p) for p in
                                  (os.path.join(directory, "default"),
                                   os.path.join(directory, "other"), outside)})

    def test_focus_selects_pane_then_attached_client(self):
        def result(*args):
            self.assertEqual(args[:4], ("tmux", "-N", "-S", "/tmp/fixture"))
            output = {
                "list-panes": "/dev/other\t$1\t@2\t%3\n/dev/want\t$5\t@6\t%7\n",
                "list-clients": "/dev/unavailable\n/dev/terminal\n",
            }.get(args[4], "")
            return subprocess.CompletedProcess(args, 0, output, "")

        terminal = mock.Mock(side_effect=lambda tty: tty == "/dev/terminal")
        with mock.patch.object(terminals, "external_sockets", return_value=["/tmp/fixture"]), \
             mock.patch.object(terminals, "run", side_effect=result) as run, \
             mock.patch.object(terminals, "TERMINALS", [terminal]):
            self.assertIs(terminals.focus("/dev/want"), terminals.FocusResult.WINDOW_FOCUSED)
        self.assertEqual([call.args[4:] for call in run.call_args_list], [
            ("list-panes", "-a", "-F", "#{pane_tty}\t#{session_id}\t#{window_id}\t#{pane_id}"),
            ("list-clients", "-t", "$5", "-F", "#{client_tty}"),
            ("select-window", "-t", "$5:@6"),
            ("select-pane", "-t", "%7"),
        ])
        self.assertEqual(terminal.call_args_list, [
            mock.call("/dev/want"), mock.call("/dev/unavailable"), mock.call("/dev/terminal")])

    def test_detached_or_unreachable_server_does_not_select_or_start(self):
        for code in (0, 1):
            with self.subTest(code=code):
                def result(*args):
                    self.assertEqual(args[:4], ("tmux", "-N", "-S", "/tmp/fixture"))
                    if args[4] == "list-panes":
                        return subprocess.CompletedProcess(args, code, "/dev/want\t$5\t@6\t%7\n", "")
                    self.assertEqual(args[4], "list-clients")
                    return subprocess.CompletedProcess(args, 0, "", "")

                with mock.patch.object(terminals, "external_sockets", return_value=["/tmp/fixture"]), \
                     mock.patch.object(terminals, "run", side_effect=result) as run, \
                     mock.patch.object(terminals, "TERMINALS", [lambda tty: False]):
                    self.assertIs(terminals.focus("/dev/want"), terminals.FocusResult.NOT_FOUND)
                self.assertEqual(run.call_count, 1 if code else 2)

    def test_direct_focus_does_not_discover_tmux_sockets(self):
        with mock.patch.object(terminals, "TERMINALS", [lambda tty: True]), \
             mock.patch.object(terminals, "external_sockets", side_effect=AssertionError):
            self.assertIs(terminals.focus("/dev/direct"), terminals.FocusResult.WINDOW_FOCUSED)


class RestoreTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.cwd = directory.name
        self.item = {"cwd": self.cwd, "name": "Example"}
        patch = mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": self.cwd})
        patch.start()
        self.addCleanup(patch.stop)

    @mock.patch("deckrail.restore.claude.live_sessions", return_value={})
    @mock.patch("deckrail.restore.tmux")
    def test_restore_note(self, server, live):
        note = "todo |#| 'coffee'"
        restore.save({"abc": dict(self.item, note=note)})
        server.sessions.side_effect = [mock.Mock(returncode=i) for i in (1, 0, 0, 0)]
        with mock.patch("builtins.input", return_value="y"), mock.patch.object(claude, "command", return_value=["fake"]):
            restore.offer()
        server.sessions.assert_called_with("set", server.SCOPE, "-t", "main:", "@note", note.encode().hex())

    def offered(self, item):
        """The options set on the window of a session resumed from a saved entry."""
        restore.save({"abc": item})
        with mock.patch("deckrail.restore.tmux") as server, mock.patch("builtins.input", return_value="y"), \
                mock.patch.object(claude, "command", return_value=["fake"]), \
                mock.patch.object(claude, "live_sessions", return_value={}):
            server.sessions.side_effect = lambda *args: mock.Mock(returncode=int(args[0] == "has-session"))
            restore.offer()
        return {call.args[-2]: call.args[-1] for call in server.sessions.call_args_list
                if call.args[-2].startswith("@")}

    def test_restore_star_section_mark_and_label(self):
        family = "\U0001f468\u200d\U0001f469\u200d\U0001f467"
        for key, value, option in (("star", True, "1"), ("section", "My work", "My work"), ("mark", "blue", "blue"),
                                   ("mark", family, family), ("label", "api", "api")):
            self.assertEqual(self.offered(dict(self.item, **{key: value})), {"@" + key: option})

    def test_a_session_without_any_of_them(self):
        # The same entry an older version saved: its name is not taken for one the person chose.
        self.assertEqual(self.offered(self.item), {})

    def test_damaged_values_are_ignored(self):
        for bad in (None, 7, ["x"], {"x": 1}, "", "  ", "a\nb", "a\u2028b", "a\0b", "a\x1bb", "a\ud800",
                    "a" + claude.SEP + "b"):
            self.assertEqual(self.offered(dict(self.item, section=bad, mark=bad, label=bad)), {}, repr(bad))
        for bad in (None, False, 1, "1", "yes"):
            self.assertEqual(self.offered(dict(self.item, star=bad)), {}, repr(bad))

    def test_private_atomic_snapshot(self):
        self.assertTrue(restore.save({"abc": self.item}))
        if os.name != "nt":
            self.assertEqual(os.stat(restore.path()).st_mode & 0o777, 0o600)
        with mock.patch("os.replace", side_effect=OSError):
            self.assertFalse(restore.save({}))
        self.assertEqual(restore.load(), {"abc": self.item})
        with open(restore.path(), "w") as f:
            f.write("{")
        self.assertEqual(restore.load(), {})

    @mock.patch("deckrail.restore.claude.live_sessions", return_value={})
    @mock.patch("deckrail.restore.tmux")
    def test_only_resume_selected_when_server_is_gone(self, server, live):
        restore.save({"abc": self.item, "def": self.item, "gone": dict(self.item, cwd=self.cwd + "/missing")})
        server.sessions.return_value.returncode = 0
        with mock.patch("builtins.input", side_effect=["", "y"]) as ask:
            restore.offer()
            ask.assert_not_called()
            server.sessions.side_effect = [mock.Mock(returncode=1), mock.Mock(returncode=0), mock.Mock(returncode=0)]
            with mock.patch.object(claude, "command", return_value=["fake"]) as command:
                restore.offer()
                self.assertEqual(ask.call_count, 2)
                command.assert_called_once_with(mock.ANY, "--resume", "def")

    @mock.patch("deckrail.restore.tmux")
    @mock.patch("deckrail.restore.claude.live_sessions")
    def test_skip_live_and_accept_remaining(self, live, server):
        restore.save({key: self.item for key in ["open", "one", "two"]})
        live.return_value = {1: {"sessionId": "open"}}
        server.sessions.side_effect = [mock.Mock(returncode=i) for i in (1, 0, 0, 0)]
        with mock.patch("builtins.input", return_value="a") as ask, mock.patch.object(
                claude, "command", return_value=["fake"]) as command:
            restore.offer()
            ask.assert_called_once()
            self.assertIn("Example", ask.call_args.args[0])
            self.assertEqual([call.args[-1] for call in command.call_args_list], ["one", "two"])

    @mock.patch("deckrail.cli.tmux")
    def test_stop_clears_snapshot(self, server):
        restore.save({"abc": self.item})
        self.assertEqual(cli.stop(True), 0)
        self.assertEqual(restore.load(), {})

    def test_close_removes_last_session(self):
        deck = sidebar.Deck(mock.Mock())
        deck.remembered = {"@1": ("abc", self.item)}
        restore.save({"abc": self.item})
        row = dict(win="@1", status="idle", key="@1")
        deck.current = mock.Mock(return_value=row)
        with mock.patch.object(deck, "ask", return_value="y"), mock.patch.object(tmux, "sessions") as run:
            run.return_value.returncode = 0
            deck.key("x")
        self.assertEqual(restore.load(), {})


class RecentFolders(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = directory.name
        self.settings_path = os.path.join(self.root, "config", "config.json")
        self.dirs = []
        for name in ("alpha", "beta", "gamma"):
            path = os.path.join(self.root, name)
            os.mkdir(path)
            self.dirs.append(path)

    def test_order_dedup_limit_and_privacy(self):
        self.assertEqual(folders.load(self.settings_path), [])
        for path in self.dirs:
            folders.record(path, self.settings_path)
        self.assertEqual(folders.load(self.settings_path), list(reversed(self.dirs)))
        if os.name != "nt":
            self.assertEqual(os.stat(folders.path(self.settings_path)).st_mode & 0o777, 0o600)

        # Using an earlier folder again moves it to the front without duplicating it.
        folders.record(self.dirs[0], self.settings_path)
        self.assertEqual(folders.load(self.settings_path), [self.dirs[0], self.dirs[2], self.dirs[1]])

        # Only the most recent LIMIT (15) folders are kept.
        extra = []
        for i in range(18):
            path = os.path.join(self.root, f"proj-{i:02d}")
            os.mkdir(path)
            extra.append(path)
            folders.record(path, self.settings_path)
        loaded = folders.load(self.settings_path)
        self.assertEqual(len(loaded), folders.LIMIT)
        self.assertEqual(loaded, list(reversed(extra))[:folders.LIMIT])

    def test_deleted_and_damaged_file(self):
        for path in self.dirs:
            folders.record(path, self.settings_path)
        os.rmdir(self.dirs[1])
        self.assertEqual(folders.load(self.settings_path), [self.dirs[2], self.dirs[0]])

        with open(folders.path(self.settings_path), "w", encoding="utf-8") as f:
            f.write("{damaged")
        self.assertEqual(folders.load(self.settings_path), [])

        with open(folders.path(self.settings_path), "w", encoding="utf-8") as f:
            json.dump({"not": "a list"}, f)
        self.assertEqual(folders.load(self.settings_path), [])

    def test_pick_recent_folder_narrow_and_type_new_path(self):
        for path in self.dirs:
            folders.record(path, self.settings_path)
        deck = sidebar.Deck(mock.Mock(), Settings(self.settings_path))
        deck.scr.getmaxyx.return_value = (20, 80)

        # Arrow down to second most recent (beta) and press Enter.
        deck.scr.get_wch.side_effect = [sidebar.curses.KEY_DOWN, "\n"]
        with mock.patch.object(deck, "open_window") as open_window, \
             mock.patch.dict(os.environ, {"DECKRAIL_CLAUDE": "/bin/claude"}):
            deck.key("f")
        self.assertEqual(open_window.call_args.kwargs["cwd"], self.dirs[1])

        # Type to narrow the list, then arrow down and Enter to pick the match.
        deck.scr.get_wch.side_effect = [*list("gam"), sidebar.curses.KEY_DOWN, "\n"]
        with mock.patch.object(deck, "open_window") as open_window, \
             mock.patch.dict(os.environ, {"DECKRAIL_CLAUDE": "/bin/claude"}):
            deck.key("f")
        self.assertEqual(open_window.call_args.kwargs["cwd"], self.dirs[2])

        # Typing a new path (even with existing recent folders) opens the typed path.
        fresh = os.path.join(self.root, "fresh")
        os.mkdir(fresh)
        deck.scr.get_wch.side_effect = ["\x7f", "\x7f", *list(fresh), "\n"]
        with mock.patch.object(deck, "open_window") as open_window, \
             mock.patch.dict(os.environ, {"DECKRAIL_CLAUDE": "/bin/claude"}):
            deck.key("f")
        self.assertEqual(open_window.call_args.kwargs["cwd"], fresh)
        self.assertEqual(folders.load(self.settings_path)[0], fresh)

        # Esc cancels without opening anything.
        deck.scr.get_wch.side_effect = ["\x1b", sidebar.curses.error("no input")]
        with mock.patch.object(deck, "open_window") as open_window:
            deck.key("f")
        open_window.assert_not_called()


class SplitViewTests(unittest.TestCase):
    def setUp(self):
        self.deck = sidebar.Deck(mock.Mock())
        self.row1 = dict(key="@1", win="@1", name="api", status="idle", active=True, split=False, section="Sessions")
        self.row2 = dict(key="@2", win="@2", name="app", status="idle", active=False, split=False, section="Sessions")

    def test_min_split_width_and_target_session(self):
        self.assertEqual(tmux.min_split_width(30), 120)
        self.assertEqual(tmux.target_session(False, "2"), "main")
        self.assertEqual(tmux.target_session(True, "1"), "main")
        self.assertEqual(tmux.target_session(True, "2"), "main-split")

    def test_windows_disables_split_with_message(self):
        with mock.patch.object(tmux, "WINDOWS", True), mock.patch.object(tmux, "sessions") as sess:
            self.deck.toggle_split(self.row2)
        self.assertIn("Windows", self.deck.msg)
        sess.assert_not_called()

    def test_narrow_window_refuses_split(self):
        with mock.patch.object(tmux, "WINDOWS", False), \
                mock.patch.object(tmux, "split_pane_id", return_value=""), \
                mock.patch.object(tmux, "split_window_id", return_value=""), \
                mock.patch.object(tmux, "ui", return_value=mock.Mock(returncode=0, stdout="100\n")), \
                mock.patch.object(tmux, "sessions") as sess:
            self.deck.toggle_split(self.row2)
        self.assertIn("narrow", self.deck.msg)
        self.assertIsNone(self.deck.split_active)
        sess.assert_not_called()

    def test_open_and_close_split_uses_grouped_session_without_killing_windows(self):
        sess_calls = []
        ui_calls = []

        def fake_sessions(*args):
            sess_calls.append(args)
            if args[:2] == ("has-session", "-t"):
                return mock.Mock(returncode=1, stdout="", stderr="")
            return mock.Mock(returncode=0, stdout="", stderr="")

        def fake_ui(*args):
            ui_calls.append(args)
            if args[0] == "display":
                return mock.Mock(returncode=0, stdout="160\n", stderr="")
            if args[0] == "split-window":
                return mock.Mock(returncode=0, stdout="%7\n", stderr="")
            if args[:2] == ("show", "-v") and "@split_pane" in args:
                return mock.Mock(returncode=0, stdout="%7\n", stderr="")
            return mock.Mock(returncode=0, stdout="", stderr="")

        with mock.patch.object(tmux, "WINDOWS", False), \
                mock.patch.object(tmux, "split_pane_id", return_value=""), \
                mock.patch.object(tmux, "split_window_id", return_value=""), \
                mock.patch.object(tmux, "sessions", side_effect=fake_sessions), \
                mock.patch.object(tmux, "ui", side_effect=fake_ui), \
                mock.patch.object(self.deck, "cwd", return_value="/tmp"), \
                mock.patch.object(self.deck, "resize"):
            self.deck.toggle_split(self.row2)

        self.assertEqual(self.deck.split_active, "@2")
        self.assertIn(("new-session", "-d", "-t", "main", "-s", "main-split"), sess_calls)
        self.assertIn(("select-window", "-t", "main-split:@2"), sess_calls)
        self.assertIn(("set", "-t", "deck", "@split_pane", "%7"), ui_calls)
        self.assertIn(("set", "-t", "deck", "@last_session_pane", "2"), ui_calls)

        sess_calls.clear()
        ui_calls.clear()
        with mock.patch.object(tmux, "WINDOWS", False), \
                mock.patch.object(tmux, "split_pane_id", return_value="%7"), \
                mock.patch.object(tmux, "split_window_id", return_value="@2"), \
                mock.patch.object(tmux, "sessions", side_effect=fake_sessions), \
                mock.patch.object(tmux, "ui", side_effect=fake_ui):
            self.deck.toggle_split(self.row2)

        self.assertIsNone(self.deck.split_active)
        self.assertIn(("kill-pane", "-t", "%7"), ui_calls)
        self.assertIn(("kill-session", "-t", "main-split"), sess_calls)
        self.assertFalse(any(c[0] in ("kill-window", "kill-server") for c in sess_calls))

    def test_activate_targets_last_used_pane_session(self):
        self.deck.split_active = "@2"
        with mock.patch.object(tmux, "sessions") as sess, \
                mock.patch.object(tmux, "ui") as ui, \
                mock.patch.object(self.deck, "last_session_pane", return_value="2"):
            self.deck.activate(self.row1)
            sess.assert_called_once_with("select-window", "-t", "main-split:@1")
            ui.assert_called_once_with("select-pane", "-t", "deck:0.2")

        with mock.patch.object(tmux, "sessions") as sess, \
                mock.patch.object(tmux, "ui") as ui, \
                mock.patch.object(self.deck, "last_session_pane", return_value="1"):
            self.deck.activate(self.row1)
            sess.assert_called_once_with("select-window", "-t", "main:@1")
            ui.assert_called_once_with("select-pane", "-t", "deck:0.1")

    def test_open_window_targets_last_used_pane_session(self):
        self.deck.split_active = "@2"
        with mock.patch.object(tmux, "sessions", return_value=mock.Mock(returncode=0, stdout="@3\n")) as sess, \
                mock.patch.object(tmux, "ui") as ui, \
                mock.patch.object(self.deck, "cwd", return_value="/tmp"), \
                mock.patch.object(self.deck, "last_session_pane", return_value="2"):
            self.deck.open_window(["fake"])
        self.assertEqual(sess.call_args_list[0].args[:3], ("new-window", "-t", "main-split:"))
        self.assertEqual(self.deck.split_active, "@3")
        ui.assert_called_once_with("select-pane", "-t", "deck:0.2")

    def test_dead_split_pane_is_cleaned_up_and_refresh_skips_session_check_when_closed(self):
        ui_calls = []

        def fake_ui(*args):
            ui_calls.append(args)
            if args[:2] == ("show", "-v") and "@split_pane" in args:
                return mock.Mock(returncode=0, stdout="%9\n", stderr="")
            if args[0] == "list-panes":
                return mock.Mock(returncode=0, stdout="%0\n%1\n", stderr="")
            return mock.Mock(returncode=0, stdout="", stderr="")

        with mock.patch.object(tmux, "WINDOWS", False), \
                mock.patch.object(tmux, "ui", side_effect=fake_ui), \
                mock.patch.object(tmux, "sessions") as sess:
            self.assertEqual(tmux.split_pane_id(), "")
        sess.assert_called_once_with("kill-session", "-t", "main-split")
        self.assertIn(("set", "-u", "-t", "deck", "@split_pane"), ui_calls)
        self.assertIn(("set", "-t", "deck", "@last_session_pane", "1"), ui_calls)

        # When no split pane is open, refresh() must not call split_window_id() / has-session.
        with mock.patch.object(claude, "discover", return_value=([], [])), \
                mock.patch.object(tmux, "split_pane_id", return_value=""), \
                mock.patch.object(tmux, "split_window_id") as sw, \
                mock.patch.object(self.deck, "update_title"):
            self.deck.refresh()
        sw.assert_not_called()

    def test_refresh_marks_split_window_visible_and_loud(self):
        attached = [
            dict(win="@1", active=True, dead=False, kind="claude", job="", star=False, custom="", mark="", note="", name="api", session=None),
            dict(win="@2", active=False, dead=False, kind="claude", job="", star=False, custom="", mark="", note="", name="app", session=None),
        ]
        with mock.patch.object(claude, "discover", return_value=(attached, [])), \
                mock.patch.object(tmux, "split_pane_id", return_value="%7"), \
                mock.patch.object(tmux, "split_window_id", return_value="@2"), \
                mock.patch.object(restore, "save", return_value=False), \
                mock.patch.object(self.deck, "update_title"):
            self.deck.refresh()

        by_win = {r["win"]: r for r in self.deck.rows}
        self.assertTrue(by_win["@1"]["active"])
        self.assertFalse(by_win["@1"]["split"])
        self.assertFalse(by_win["@2"]["active"])
        self.assertTrue(by_win["@2"]["split"])
        self.assertTrue(self.deck.loud(by_win["@2"]))

    def test_split_pane_attaches_once_and_reload_and_stop_handle_split(self):
        with mock.patch.object(tmux, "WINDOWS", False), \
                mock.patch.object(tmux, "sessions", return_value=mock.Mock(returncode=0)), \
                mock.patch.object(cli.subprocess, "call", return_value=0) as call:
            self.assertEqual(cli.split_pane(), 0)
            call.assert_called_once()
            self.assertEqual(call.call_args.args[0][-3:], ["attach", "-t", "main-split"])

        with mock.patch.object(cli.tmux, "WINDOWS", False), \
                mock.patch.object(cli.tmux, "ui") as ui, \
                mock.patch.object(cli.tmux, "sessions") as sess:
            cli.reload()
            ui.assert_called_once_with("kill-server")
            sess.assert_called_once_with("kill-session", "-t", "main-split")

        with mock.patch.object(cli.tmux, "sessions") as sess, \
                mock.patch.object(cli.tmux, "ui"), \
                mock.patch.object(claude, "discover", return_value=([], [])), \
                mock.patch.object(restore, "save"), \
                mock.patch("builtins.input", return_value="n") as ask:
            sess.return_value = mock.Mock(stdout="@1\n@2\n")
            self.assertEqual(cli.stop(False), 1)
            sess.assert_called_once_with("list-windows", "-t", "main")
            self.assertIn("2 open sessions", ask.call_args.args[0])

    def test_hints_keep_rename_and_help_keeps_resume_and_split(self):
        self.assertIn("e rename", sidebar.HINTS[2])
        help_text = " ".join(line for _, lines in sidebar.HELP for line in lines)
        self.assertIn("r resume", help_text)
        self.assertIn("v split", help_text)

    def test_shift_and_drop_keep_both_grouped_view_windows(self):
        self.deck.rows = [self.row1, self.row2]
        self.deck.active = "@1"
        self.deck.split_active = "@2"
        with mock.patch.object(tmux, "sessions") as sess:
            self.deck.shift(self.row2, -1)
        self.assertEqual(sess.call_args_list, [
            mock.call("swap-window", "-d", "-s", "@2", "-t", "@1"),
            mock.call("select-window", "-t", "main:@1"),
            mock.call("select-window", "-t", "main-split:@2"),
        ])

        with mock.patch.object(tmux, "sessions") as sess:
            self.deck.drop(self.row2, self.row1)
        self.assertEqual(sess.call_args_list, [
            mock.call("swap-window", "-d", "-s", "@2", "-t", "@1"),
            mock.call("select-window", "-t", "main:@1"),
            mock.call("select-window", "-t", "main-split:@2"),
        ])


class SaveConversationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = tmp.name
        self.config_dir = os.path.join(self.root, "claude")
        self.project_dir = os.path.join(self.config_dir, "projects", "-tmp-app")
        os.makedirs(self.project_dir)
        self.cwd = os.path.join(self.root, "app")
        os.makedirs(self.cwd)
        self.settings_path = os.path.join(self.root, "config", "config.json")

    def _write_jsonl(self, sid, lines):
        path = os.path.join(self.project_dir, sid + ".jsonl")
        with open(path, "w", encoding="utf-8") as f:
            for item in lines:
                f.write(item if isinstance(item, str) else json.dumps(item))
                f.write("\n")
        return path

    def test_read_and_format_conversation_skips_broken_lines_and_tool_output(self):
        sid = "sess-123"
        path = self._write_jsonl(sid, [
            "{not valid json",
            "[1, 2, 3]",
            {"type": "user", "isMeta": True, "message": {"role": "user", "content": "META_NOISE"}},
            {
                "type": "user",
                "cwd": self.cwd,
                "timestamp": "2027-01-02T10:15:30Z",
                "message": {"role": "user", "content": "Fix this:\n```python\nprint('hi')\n```"},
            },
            {
                "type": "assistant",
                "message": {
                    "role": "assistant",
                    "content": [
                        {"type": "thinking", "thinking": "SECRET_THINKING"},
                        {"type": "text", "text": "Let me check the file."},
                        {"type": "tool_use", "name": "Read", "input": {"file_path": "/secret/path"}},
                    ],
                },
            },
            {
                "type": "user",
                "message": {
                    "role": "user",
                    "content": [{"type": "tool_result", "tool_use_id": "1", "content": "SECRET_TOOL_OUTPUT"}],
                },
            },
            {
                "type": "assistant",
                "message": {"role": "assistant", "content": [{"type": "text", "text": "Done!"}]},
            },
        ])
        with mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": self.config_dir}):
            found = claude.find_conversation(sid)
        self.assertEqual(found, path)
        meta, turns = claude.read_conversation(found)
        self.assertEqual(meta["cwd"], self.cwd)
        md = claude.format_conversation_markdown("Fix bug", self.cwd, "2027-01-02 10:15", turns)
        self.assertIn("# Fix bug", md)
        self.assertIn(self.cwd, md)
        self.assertIn("2027-01-02 10:15", md)
        self.assertIn("```python\nprint('hi')\n```", md)
        self.assertIn("## You", md)
        self.assertIn("## Claude", md)
        self.assertIn("- Tool: `Read`", md)
        self.assertNotIn("SECRET_TOOL_OUTPUT", md)
        self.assertNotIn("SECRET_THINKING", md)
        self.assertNotIn("META_NOISE", md)
        self.assertNotIn("/secret/path", md)

    def test_read_conversation_filters_claude_tags_in_user_blocks(self):
        sid = "sess-tags"
        path = self._write_jsonl(sid, [
            {"type": "user", "message": {"role": "user", "content": "<system-reminder>HIDDEN_REMINDER</system-reminder>"}},
            {"type": "user", "message": {"role": "user", "content": "<task-notification>HIDDEN_TASK</task-notification>"}},
            {"type": "user", "message": {"role": "user", "content": "<local-command-caveat>HIDDEN_CAVEAT</local-command-caveat>"}},
            {"type": "user", "message": {"role": "user", "content": "<local-command-stdout>HIDDEN_CMD_OUT</local-command-stdout>"}},
            {"type": "user", "message": {"role": "user", "content": "<bash-stdout>HIDDEN_BASH_OUT</bash-stdout>"}},
            {
                "type": "user",
                "message": {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": "<system-reminder>BLOCK_REMINDER</system-reminder>"},
                        {"type": "text", "text": "<div>Why is this misaligned?</div>"},
                    ],
                },
            },
            {
                "type": "user",
                "message": {
                    "role": "user",
                    "content": "<command-name>/compact</command-name>\n<command-message>compact</command-message>",
                },
            },
            {
                "type": "user",
                "message": {
                    "role": "user",
                    "content": "<command-message>review</command-message>\n<command-name>/review</command-name>",
                },
            },
            {
                "type": "user",
                "message": {
                    "role": "user",
                    "content": "<bash-input>git status</bash-input>",
                },
            },
        ])
        _, turns = claude.read_conversation(path)
        md = claude.format_conversation_markdown("Tags", self.cwd, "2027-01-02 10:15", turns)
        for hidden in (
            "HIDDEN_REMINDER",
            "HIDDEN_TASK",
            "HIDDEN_CAVEAT",
            "HIDDEN_CMD_OUT",
            "HIDDEN_BASH_OUT",
            "BLOCK_REMINDER",
        ):
            self.assertNotIn(hidden, md)
        self.assertIn("<div>Why is this misaligned?</div>", md)
        self.assertIn("/compact", md)
        self.assertIn("/review", md)
        self.assertIn("git status", md)

    def test_sidebar_save_missing_and_existing_file(self):
        deck = sidebar.Deck(mock.Mock(), Settings(self.settings_path))
        deck.nav = [
            {"key": "@1", "name": "My Session", "cwd": self.cwd, "sid": "missing-sid", "kind": "claude"},
            {"key": "@2", "name": "shell", "cwd": self.cwd, "sid": None, "kind": "shell"},
        ]
        deck.cursor = "@2"
        deck.key("S")
        self.assertEqual(deck.msg, "Shells have no conversation")

        deck.cursor = "@1"
        with mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": self.config_dir}):
            deck.key("S")
        self.assertEqual(deck.msg, "Conversation not found")

        sid = "existing-sid"
        self._write_jsonl(sid, [{
            "type": "user",
            "cwd": self.cwd,
            "timestamp": "2027-01-02T10:15:30Z",
            "message": {"role": "user", "content": "Hello Claude"},
        }])
        deck.nav[0]["sid"] = sid
        out_path = os.path.join(self.cwd, "My-Session.md")

        # First save succeeds and creates a 0o600 file.
        with mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": self.config_dir}), \
             mock.patch.object(deck, "ask", return_value=out_path) as ask:
            deck.key("S")
        self.assertEqual(ask.call_args.args[0], "Save as")
        self.assertTrue(ask.call_args.args[1].endswith("My-Session.md"))
        self.assertTrue(os.path.isfile(out_path))
        self.assertIn("Saved to", deck.msg)
        if os.name == "posix":
            self.assertEqual(os.stat(out_path).st_mode & 0o777, 0o600)

        # Existing file: declining overwrite leaves original contents intact.
        with open(out_path, "w", encoding="utf-8") as f:
            f.write("KEEP ME")
        with mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": self.config_dir}), \
             mock.patch.object(deck, "ask", side_effect=[out_path, "n"]):
            deck.key("S")
        self.assertEqual(deck.msg, "Not saved")
        with open(out_path, encoding="utf-8") as f:
            self.assertEqual(f.read(), "KEEP ME")

        # Existing file: confirming overwrite replaces it.
        with mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": self.config_dir}), \
             mock.patch.object(deck, "ask", side_effect=[out_path, "y"]):
            deck.key("S")
        self.assertIn("Saved to", deck.msg)
        with open(out_path, encoding="utf-8") as f:
            self.assertIn("Hello Claude", f.read())

    def test_help_mentions_save_key(self):
        lines = [line for _, group in sidebar.HELP for line in group]
        self.assertTrue(any("S " in line and "save" in line.lower() for line in lines))


class PlainSymbols(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.root = d.name
        self.path = os.path.join(d.name, "config.json")
        self.deck = sidebar.Deck(None, Settings(self.path))
        self.deck.settings.values["symbols"] = "plain"
        ui = mock.patch.object(tmux, "ui")  # never retitle a deckrail that is open
        ui.start()
        self.addCleanup(ui.stop)

    def row(self, key, status="idle", kind="claude", name=None, section="Sessions", **extra):
        r = dict(key=key, win=key, name=name if name is not None else "session " + key,
                 section=section, custom="", status=status, active=False, kind=kind, star=False,
                 mark="", cwd="/tmp/project", branch="", sid="sid-" + key)
        r.update(extra)
        return r

    def calls(self):
        return [(c.args[0], c.args[1], c.args[2]) for c in self.deck.scr.addstr.call_args_list]

    def draw(self, height=30, width=30):
        self.deck.scr = mock.Mock()
        self.deck.scr.getmaxyx.return_value = (height, width)
        with mock.patch.object(self.deck, "c", return_value=0):
            self.deck.draw()
        calls = self.calls()
        grid = [[" "] * width for _ in range(height)]
        for y, x, text in calls:
            self.assertTrue(text.isascii(), "deckrail drew non-ASCII text: %r" % text)
            self.assertLessEqual(x + sidebar.width(text), width, "text overflows the row: %r" % text)
            for i, ch in enumerate(text):
                if 0 <= y < height and x + i < width:
                    grid[y][x + i] = ch
        return "\n".join("".join(line).rstrip() for line in grid)

    def test_setting_default_validation_and_saved_values(self):
        from deckrail.settings import DEFAULTS, valid
        self.assertEqual(DEFAULTS["symbols"], "unicode")
        for value in ("unicode", "plain"):
            self.assertTrue(valid("symbols", value))
        for value in ("Plain", "ascii", "", None, True, 1):
            self.assertFalse(valid("symbols", value))

        self.deck.settings["symbols"] = "plain"
        self.assertEqual(Settings(self.path)["symbols"], "plain")
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump({"symbols": "bogus"}, f)
        settings = Settings(self.path)
        self.assertEqual(settings["symbols"], "unicode")
        self.assertIn("symbols", settings.warning)

    def test_utf8_terminal_reads_locale_environment(self):
        clean = {k: v for k, v in os.environ.items() if k not in ("LC_ALL", "LC_CTYPE", "LANG")}
        cases = [
            ({"LANG": "en_US.UTF-8"}, True),
            ({"LANG": "C.UTF-8"}, True),
            ({"LC_ALL": "en_US.utf8"}, True),
            ({"LC_ALL": "C", "LANG": "en_US.UTF-8"}, False),
            ({"LC_ALL": "POSIX"}, False),
            # LC_CTYPE=C.UTF-8 here is Python's own PEP 538 coercion from LANG=C.
            ({"LANG": "C", "LC_CTYPE": "C.UTF-8"}, False),
            ({"LANG": "POSIX", "LC_CTYPE": "C.UTF-8"}, False),
            ({"LC_CTYPE": "de_DE.ISO-8859-1", "LANG": "en_US.UTF-8"}, False),
            ({"LC_CTYPE": "en_US.UTF-8", "LANG": "C"}, True),
        ]
        with mock.patch.object(tmux, "WINDOWS", False):
            for extra, expected in cases:
                with self.subTest(env=extra), \
                        mock.patch.dict(os.environ, dict(clean, **extra), clear=True):
                    self.assertEqual(sidebar.utf8_terminal(), expected)
            for encoding, expected in (("cp1252", False), ("UTF-8", True), ("utf-8", True)):
                with mock.patch.dict(os.environ, clean, clear=True), \
                        mock.patch.object(sidebar.locale, "getpreferredencoding", return_value=encoding), \
                        mock.patch.object(sys, "flags", mock.Mock(utf8_mode=0)):
                    self.assertEqual(sidebar.utf8_terminal(), expected)
            with mock.patch.dict(os.environ, clean, clear=True), \
                    mock.patch.object(sys, "flags", mock.Mock(utf8_mode=1)):
                self.assertTrue(sidebar.utf8_terminal())

    def test_windows_uses_plain_only_when_chosen(self):
        clean = {k: v for k, v in os.environ.items() if k not in ("LC_ALL", "LC_CTYPE", "LANG")}
        with mock.patch.object(tmux, "WINDOWS", True), \
                mock.patch.dict(os.environ, clean, clear=True), \
                mock.patch.object(sidebar.locale, "getpreferredencoding", return_value="cp1252"), \
                mock.patch.object(sys, "flags", mock.Mock(utf8_mode=0)):
            self.assertTrue(sidebar.utf8_terminal())
            settings = Settings(os.path.join(self.root, "windows.json"))
            deck = sidebar.Deck(None, settings)
            self.assertFalse(deck.plain_symbols())
            self.assertEqual(deck.value("symbols"), "Unicode")
            deck.settings["symbols"] = "plain"
            self.assertTrue(deck.plain_symbols())
            self.assertEqual(deck.value("symbols"), "Plain")

    def test_non_utf8_terminal_uses_plain_unless_user_chose(self):
        with mock.patch.object(tmux, "WINDOWS", False), \
                mock.patch.dict(os.environ, {"LC_ALL": "C"}, clear=False):
            settings = Settings(os.path.join(self.root, "auto.json"))
            deck = sidebar.Deck(None, settings)
            self.assertTrue(deck.plain_symbols())
            self.assertEqual(deck.value("symbols"), "Plain")

            # Choosing Unicode explicitly wins over the non-UTF-8 terminal, and persists.
            deck.settings["symbols"] = "unicode"
            self.assertFalse(deck.plain_symbols())
            self.assertEqual(deck.value("symbols"), "Unicode")
            reopened = sidebar.Deck(None, Settings(settings.path))
            self.assertFalse(reopened.plain_symbols())

            # Invalid saved values are ignored like an unset choice.
            with open(settings.path, "w", encoding="utf-8") as f:
                json.dump({"symbols": "invalid"}, f)
            self.assertTrue(sidebar.Deck(None, Settings(settings.path)).plain_symbols())

        with mock.patch.dict(os.environ, {"LC_ALL": "en_US.UTF-8"}, clear=False):
            settings = Settings(os.path.join(self.root, "utf8.json"))
            deck = sidebar.Deck(None, settings)
            self.assertFalse(deck.plain_symbols())
            self.assertEqual(deck.value("symbols"), "Unicode")
            deck.settings["symbols"] = "plain"
            self.assertTrue(deck.plain_symbols())
            self.assertEqual(deck.value("symbols"), "Plain")

    def test_plain_badges_are_distinct_ascii_characters(self):
        self.deck.unread = {"@4"}
        cases = {
            "working": (self.row("@1", status="busy"), "*"),
            "waiting": (self.row("@2", status="waiting"), "!"),
            "exited": (self.row("@3", status="exited"), "x"),
            "unread": (self.row("@4", status="idle"), "+"),
            "shell_status": (self.row("@5", status="shell"), "~"),
            "idle_shell": (self.row("@6", status="", kind="shell"), "$"),
            "idle": (self.row("@7", status="idle"), "o"),
        }
        marks = {}
        for name, (row, expected) in cases.items():
            sym, _ = self.deck.badge(row)
            self.assertEqual(sym, expected, name)
            self.assertTrue(sym.isascii() and sym.isprintable())
            marks[name] = sym
        self.assertEqual(self.deck.badge(self.row("@8", status="blocked"))[0], "!")
        self.assertEqual(len(set(marks.values())), len(marks), "statuses share a plain mark: %r" % marks)

        # Marks set by the user stay as typed; color marks get a plain dot.
        self.assertEqual(self.deck.mark_display("🔥")[0], "🔥")
        self.assertTrue(self.deck.mark_display("red")[0].isascii())

        self.deck.settings["symbols"] = "unicode"
        self.assertEqual(self.deck.badge(cases["exited"][0])[0], "×")
        self.assertEqual(self.deck.badge(cases["idle"][0])[0], "○")

    def test_plain_draws_rows_headers_selection_marks_and_hints(self):
        rows = [
            self.row("@1", status="busy", star=True, section="Starred", mark="red",
                     name="A very long working session name that must be shortened"),
            self.row("@2", status="waiting", section="Work", custom="Work"),
            self.row("@3", status="blocked", section="Work", custom="Work"),
            self.row("@4", status="idle", branch="feature/plain-symbols", mark="blue"),
            self.row("@5", status="exited"),
            self.row("@6", status="", kind="shell", section="Shells"),
            self.row("@7", status="shell", section="Shells"),
            self.row("@8", status="busy", section="Background", job="job-1"),
            self.row("@9", status="idle", section="Other windows", win=""),
        ]
        self.deck.rows = rows
        self.deck.sections = sidebar.ordered(list(dict.fromkeys(r["section"] for r in rows)), [])
        self.deck.unread = {"@4"}
        self.deck.selected = {"@5"}
        self.deck.waiting_since = {"@2": time.monotonic() - 75}
        self.deck.settings["collapsed"] = ["Work"]  # needs-you rows still show under it
        self.deck.settings["branch"] = True
        self.deck.settings["permissions"] = "edits"
        self.deck.say("Marked unread")
        self.deck.arrange()

        text = self.draw(44, 30)
        for needle in ("v Starred", "> Work", "v Sessions", "v Shells", "v Background",
                       "v Other windows", "feature/plain-symbols", "Marked unread", "(edits)",
                       sidebar.PLAIN_HINTS[0], sidebar.PLAIN_HINTS[-1]):
            self.assertIn(needle, text)
        for hint in sidebar.PLAIN_HINTS:
            self.assertTrue(hint.isascii())
            self.assertLessEqual(sidebar.width(" " + hint), 29)

        # Selected rows and section arrows use plain ASCII markers.
        selected_lines = [line for line in text.splitlines() if line.startswith(">")]
        self.assertTrue(any("session @5" in line for line in selected_lines), text)
        collapsed = {i["header"]: i["closed"] for i in self.deck.nav if "header" in i}
        self.assertTrue(collapsed["Work"])
        self.assertFalse(collapsed["Sessions"])

        # Branch/detail matches cut with a plain '.', not an ellipsis.
        self.deck.search = "needle"
        self.deck.searching = True
        self.deck.rows = [self.row("@20", name="short", cwd="/" + "a" * 40 + "/needle/" + "b" * 40)]
        self.deck.sections = ["Sessions"]
        self.deck.arrange()
        text = self.draw(40, 30)
        self.assertIn(".", text)
        self.assertIn("folder: ", text)

        # Names and marks typed by the user are left alone, even when non-ASCII.
        self.deck.search = ""
        self.deck.searching = False
        self.deck.rows = [self.row("@21", name="café 日本語", mark="🔥")]
        self.deck.arrange()
        self.deck.scr = mock.Mock()
        self.deck.scr.getmaxyx.return_value = (20, 30)
        with mock.patch.object(self.deck, "c", return_value=0):
            self.deck.draw()
        drawn = "".join(t for _y, _x, t in self.calls())
        self.assertIn("café", drawn)
        self.assertIn("🔥", drawn)
        plain_row = self.deck.nav[1]
        self.assertTrue(self.deck.badge(plain_row)[0].isascii())

    def test_plain_settings_screen_and_symbols_switching(self):
        self.assertEqual(sidebar.SETTINGS[-1], ("symbols", "Symbols"))
        self.assertEqual([label for _, label in sidebar.SETTINGS[:6]],
                         ["Name", "Theme", "New session permissions", "Width", "Key hints", "Git branch"])
        names = [name for name, _ in sidebar.SETTINGS]
        sym_index = names.index("symbols")
        self.deck.editing = sym_index
        self.deck.settings["permissions"] = "never-ask"
        text = self.draw(30, 30)
        self.assertIn("Symbols", text)
        self.assertIn("< Plain >", text)
        self.assertIn("j/k choose  h/l change", text)
        self.assertIn("esc done", text)

        # Every settings row, including each permission note, is ASCII.
        for permission in PERMISSIONS:
            self.deck.settings["permissions"] = permission
            for i in range(len(sidebar.SETTINGS)):
                with self.subTest(permission=permission, setting=sidebar.SETTINGS[i][0]):
                    self.deck.editing = i
                    text = self.draw(32, 30)
                    self.assertIn(sidebar.SETTINGS[i][1], text)
                    self.assertIn(self.deck.value(sidebar.SETTINGS[i][0]), text)

        # Switching Unicode <-> Plain updates both the marks and the value label at once.
        self.deck.editing = sym_index
        self.deck.settings["permissions"] = "default"
        self.deck.settings_key("l")
        self.assertEqual(self.deck.settings["symbols"], "unicode")
        self.assertEqual(self.deck.value("symbols"), "Unicode")
        self.deck.scr = mock.Mock()
        self.deck.scr.getmaxyx.return_value = (30, 30)
        with mock.patch.object(self.deck, "c", return_value=0):
            self.deck.draw()
        self.assertIn("‹ Unicode ›", "".join(t for _y, _x, t in self.calls()))

        self.deck.settings_key("h")
        self.assertEqual(self.deck.settings["symbols"], "plain")
        self.assertEqual(self.deck.value("symbols"), "Plain")
        self.assertEqual(Settings(self.path)["symbols"], "plain")

    def test_plain_new_session_options_screen(self):
        self.deck.options = {"model": "default", "permissions": "auto"}
        for row, shown in ((0, "Claude's default"), (1, "Auto")):
            self.deck.option_row = row
            text = self.draw(24, 30)
            self.assertIn("< %s >" % shown, text)
            self.assertIn("Enter start  esc cancel", text)
            self.assertIn("j/k choose  h/l change", text)

    def test_plain_help_screen_scrolled_and_unscrolled(self):
        total = sum(1 + len(lines) for _, lines in sidebar.PLAIN_HELP)
        height = 12
        limit = max(0, total - (height - 1))
        self.assertGreater(limit, 0)
        seen = set()
        for top in range(limit + 1):
            self.deck.help_top = top
            text = self.draw(height, 24)
            self.assertIn("Esc back  j/k scroll", text.splitlines()[0])
            seen.update(line.strip() for line in text.splitlines()[1:] if line.strip())
        for title, lines in sidebar.PLAIN_HELP:
            self.assertIn(title, seen)
            for line in lines:
                self.assertTrue(line.isascii())
                self.assertIn(line, seen)

        # When everything fits, the bar says Esc closes help; one-row panes still work.
        self.deck.help_top = 0
        self.assertIn("Esc closes help", self.draw(60, 30).splitlines()[0])
        self.draw(1, 24)

    def test_plain_prompts_and_folder_picker_are_ascii(self):
        self.deck.scr = mock.Mock()
        self.deck.scr.getmaxyx.return_value = (24, 30)
        self.deck.scr.get_wch.side_effect = ["\n"]
        with mock.patch.object(self.deck, "c", return_value=0):
            answer = self.deck.ask("Rename session", "x" * 60)
        self.assertEqual(answer, "x" * 60)
        drawn = self.calls()
        for _y, _x, text in drawn:
            self.assertTrue(text.isascii())
        bottom = "".join(t for y, _x, t in drawn if y == 23)
        self.assertIn("> ", bottom)
        self.assertIn("|", bottom)

        long_dir = os.path.join(self.root, "nested" * 12)
        with mock.patch.object(folders, "load", return_value=[long_dir]):
            self.deck.scr = mock.Mock()
            self.deck.scr.getmaxyx.return_value = (20, 30)
            self.deck.scr.get_wch.side_effect = ["\n"]
            with mock.patch.object(self.deck, "c", return_value=0):
                picked = self.deck.pick_folder()
            self.assertEqual(picked, long_dir)
            drawn = self.calls()
            for _y, _x, text in drawn:
                self.assertTrue(text.isascii())
            self.assertTrue(any("Up/Dn pick  Tab complete" in t for _y, _x, t in drawn))
            self.assertTrue(any(t.startswith(" .") for _y, _x, t in drawn))

        with mock.patch.object(folders, "load", return_value=[]):
            self.deck.scr = mock.Mock()
            self.deck.scr.getmaxyx.return_value = (20, 30)
            self.deck.scr.get_wch.side_effect = ["\x1b", sidebar.curses.error("no input")]
            with mock.patch.object(self.deck, "c", return_value=0):
                self.assertIsNone(self.deck.pick_folder())
            drawn = self.calls()
            for _y, _x, text in drawn:
                self.assertTrue(text.isascii())
            self.assertTrue(any("Start in which folder? Tab" in t for _y, _x, t in drawn))


if __name__ == "__main__":
    unittest.main()
