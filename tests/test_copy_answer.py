import subprocess
import unittest
from unittest import mock

from deckrail import claude, clipboard


class CopyAnswer(unittest.TestCase):
    def test_last_assistant_text_only(self):
        turns = [("assistant", [("text", "old")]), ("user", [("text", "question")]),
                 ("assistant", [("tool", "Read"), ("text", "**answer**")])]
        self.assertEqual(claude.last_answer(turns), "**answer**")
        self.assertEqual(claude.last_answer([("assistant", [("tool", "Read")])]), "")

    def test_copy_passes_text_on_stdin(self):
        with mock.patch.object(clipboard.sys, "platform", "linux"), \
                mock.patch.object(clipboard.tmux, "copy_command", return_value="xclip -in"), \
                mock.patch.object(clipboard.subprocess, "run", return_value=mock.Mock(returncode=0)) as run:
            self.assertTrue(clipboard.copy('text $(example) "quoted"'))
        self.assertEqual(run.call_args.args[0], ["xclip", "-in"])
        self.assertEqual(run.call_args.kwargs["input"], b'text $(example) "quoted"')

    def test_missing_or_slow_helper(self):
        with mock.patch.object(clipboard.sys, "platform", "linux"), \
                mock.patch.object(clipboard.tmux, "copy_command", return_value=""):
            self.assertFalse(clipboard.copy("text"))
        with mock.patch.object(clipboard.sys, "platform", "linux"), \
                mock.patch.object(clipboard.tmux, "copy_command", return_value="xclip"), \
                mock.patch.object(clipboard.subprocess, "run", side_effect=subprocess.TimeoutExpired("xclip", 5)):
            self.assertFalse(clipboard.copy("text"))
