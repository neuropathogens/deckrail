import json
import os
import tempfile
import unittest
from unittest import mock

from deckrail import claude, sidebar, terminals, tmux
from deckrail.settings import Settings


class Text(unittest.TestCase):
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
