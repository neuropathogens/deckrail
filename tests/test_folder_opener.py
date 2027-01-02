import subprocess
import unittest
from unittest import mock

from deckrail import folder_opener, settings


class FolderOpener(unittest.TestCase):
    def test_commands_keep_folder_as_one_argument(self):
        folder = "a folder $(example)"
        for platform, program in (("darwin", "open"), ("win32", "explorer"), ("linux", "xdg-open")):
            self.assertEqual(folder_opener.command(folder, platform=platform), [program, folder])
        self.assertEqual(folder_opener.command(folder, ["code", "--reuse-window"]),
                         ["code", "--reuse-window", folder])

    def test_invalid_folder_and_missing_program(self):
        report = mock.Mock()
        with mock.patch.object(folder_opener.os.path, "isdir", return_value=False):
            folder_opener.launch("missing", [], report)
        report.assert_called_with("No such folder")
        with mock.patch.object(folder_opener.os.path, "isdir", return_value=True), \
                mock.patch.object(folder_opener.shutil, "which", return_value=None), \
                mock.patch.object(folder_opener.threading, "Thread") as thread:
            folder_opener.launch("folder", ["missing"], report)
            thread.call_args.kwargs["target"]()
        report.assert_called_with("Folder opener not found: missing")

    def test_settings_and_slow_editor(self):
        self.assertTrue(settings.valid("folder_opener", ["code"]))
        self.assertFalse(settings.valid("folder_opener", [""]))
        report = mock.Mock()
        with mock.patch.object(folder_opener.os.path, "isdir", return_value=True), \
                mock.patch.object(folder_opener.shutil, "which", return_value="code"), \
                mock.patch.object(folder_opener.subprocess, "Popen") as popen, \
                mock.patch.object(folder_opener.threading, "Thread") as thread:
            popen.return_value.wait.side_effect = subprocess.TimeoutExpired("code", 10)
            folder_opener.launch("folder", ["code"], report)
            thread.call_args.kwargs["target"]()
        popen.assert_called_once()
        report.assert_not_called()
