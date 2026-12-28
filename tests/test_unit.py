import json
import os
import tempfile
import unittest
from unittest import mock

from deckrail import claude, sidebar, terminals, tmux
from deckrail.settings import Settings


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

    def test_fit_drops_control_characters(self):
        self.assertEqual(sidebar.fit("a\x1b[b\n", 4), "a[b ")


class Version(unittest.TestCase):
    def test_parse(self):
        for text, want in (("tmux 3.4", (3, 4)), ("tmux 3.8a", (3, 8)), ("tmux next-3.7", (3, 7)), ("tmux master", None)):
            self.assertEqual(tmux.parse_version(text), want)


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

    def test_reused_pid_is_not_a_session(self):
        for out, want in (("ttys001 /bin/claude\n", "ttys001"), ("?? claude\n", ""), ("? claude\n", ""),
                          ("ttys001 vim\n", None), ("", None)):
            with mock.patch.object(claude, "run", return_value=mock.Mock(stdout=out)):
                self.assertEqual(claude.Processes().tty({"pid": 1}), want)


def window(win, pid, active="0", dead="0", kind="claude", job="", star="", section="", label=""):
    return sidebar.SEP.join([win, active, str(pid), dead, kind, job, star, section, label])


class Rows(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.path = d.name + "/config.json"
        self.deck = sidebar.Deck(None, Settings(self.path))

    def refresh(self, windows, sessions):
        found = {s["pid"]: dict({"tty": "ttys001", "kind": "interactive", "entrypoint": "cli"}, **s) for s in sessions}
        with mock.patch.object(claude, "live_sessions", return_value=found), \
             mock.patch.object(tmux, "sessions", return_value=mock.Mock(stdout="\n".join(windows))):
            self.deck.refresh()
        return [(r["section"], r["name"]) for r in self.deck.rows]

    def help_lines(self, height=24):
        self.deck.scr = mock.Mock()
        self.deck.scr.getmaxyx.return_value = (height, 24)
        with mock.patch.object(self.deck, "c", return_value=0):
            self.deck.draw()
        return [call.args[2].strip() for call in self.deck.scr.addstr.call_args_list]

    def test_help_fits_small_sidebar_without_hints(self):
        self.deck.settings["hints"] = False
        self.deck.key("?")
        lines = self.help_lines()
        self.assertIn("Esc closes help", lines[0])
        self.assertIn("u mark unread", "\n".join(lines))
        self.assertIn("d same", "\n".join(lines))
        self.assertIn("⌥1-9 switch session", lines)
        self.assertIn("J/K move down/up", lines)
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
            new.assert_called_once_with()
        self.assertIsNone(self.deck.help_top)

    def test_forwarded_digit_from_settings_help(self):
        self.deck.rows = [{"win": "@1"}]
        self.deck.key(",")
        self.deck.key("?")
        with mock.patch.object(self.deck, "activate") as activate:
            self.deck.key("1")
            activate.assert_called_once_with(self.deck.rows[0])
        self.assertIsNone(self.deck.help_top)
        self.assertIsNone(self.deck.editing)

    def test_groups_in_order(self):
        rows = self.refresh(
            [window("@1", 1, kind="shell"), window("@2", 2, active="1"), window("@3", 3, label="mine")],
            [{"pid": 2, "name": "api"}, {"pid": 3, "name": "web"}, {"pid": 4, "name": "elsewhere"},
             {"pid": 5, "name": "job", "kind": "background", "sessionId": "abcdefgh-1"},
             {"pid": 6, "name": "no terminal", "tty": ""}])
        self.assertEqual(rows, [("Sessions", "api"), ("Sessions", "mine"), ("Shells", "shell"),
                                ("Background", "job"), ("Other windows", "elsewhere")])

    def test_attached_background_job_is_listed_once(self):
        rows = self.refresh([window("@1", 9, job="abcdefgh")],
                            [{"pid": 5, "name": "job", "kind": "background", "sessionId": "abcdefgh-1"}])
        self.assertEqual(rows, [("Sessions", "job")])

    def test_unread_when_work_finishes_out_of_sight(self):
        windows = [window("@1", 1, active="1"), window("@2", 2)]
        for status, unread in (("idle", set()), ("busy", set()), ("idle", {"@2"}), ("busy", set())):
            self.refresh(windows, [{"pid": 1, "status": status}, {"pid": 2, "status": status}])
            self.assertEqual(self.deck.unread, unread)

    def test_git_branch_is_optional_and_cached_by_working_directory(self):
        self.deck.settings["branch"] = True
        session = [{"pid": 1, "cwd": "/project"}]
        with mock.patch.object(sidebar.subprocess, "run", return_value=mock.Mock(stdout="main\n")) as git:
            self.refresh([window("@1", 1, active="1")], session)
            self.assertEqual(self.deck.rows[0]["branch"], "main")

            self.refresh([window("@1", 1, active="1")], session)
            self.assertEqual(git.call_count, 1)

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
                        claude.command(self.deck.settings)))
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
            self.assertEqual(claude.command(s), "exec '/my apps/claude'")
            s["permissions"] = "auto"
            self.assertEqual(claude.command(s, "--resume"), "exec '/my apps/claude' --permission-mode auto --resume")


class Focus(unittest.TestCase):
    def test_first_terminal_that_answers_wins(self):
        with mock.patch.object(terminals, "TERMINALS", [lambda t: False, lambda t: t == "/dev/x"]):
            self.assertTrue(terminals.focus("/dev/x"))
            self.assertFalse(terminals.focus("/dev/y"))


if __name__ == "__main__":
    unittest.main()
