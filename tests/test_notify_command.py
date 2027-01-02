import json
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from deckrail import cli, settings, sidebar  # noqa: E402


class NotifyCommandTests(unittest.TestCase):
    def test_defaults_and_validation(self):
        self.assertEqual(settings.DEFAULTS["notify_command"], [])
        self.assertTrue(settings.valid("notify_command", []))
        self.assertTrue(settings.valid("notify_command", None))
        self.assertTrue(settings.valid("notify_command", ["notify-send", "hi"]))
        self.assertFalse(settings.valid("notify_command", "notify-send hi"))
        self.assertFalse(settings.valid("notify_command", ""))
        self.assertFalse(settings.valid("notify_command", ["   "]))
        self.assertFalse(settings.valid("notify_command", ["echo", "bad\0arg"]))
        self.assertFalse(settings.valid("notify_command", [123]))

    def test_doctor_reports_missing_and_directory_executables(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = os.path.join(tmp, "config.json")
            with open(cfg, "w", encoding="utf-8") as f:
                json.dump({"notify_command": ["/nonexistent/deckrail-hook"]}, f)
            with mock.patch.object(settings, "default_path", return_value=cfg):
                ok, msg = cli.check_notify_command()
            self.assertFalse(ok)
            self.assertIn("command not found", msg)

            with open(cfg, "w", encoding="utf-8") as f:
                json.dump({"notify_command": [tmp]}, f)
            with mock.patch.object(settings, "default_path", return_value=cfg):
                ok, msg = cli.check_notify_command()
            self.assertFalse(ok)
            self.assertIn("directory", msg)

    def test_subprocess_env_preserves_quotes_and_command_substitution(self):
        session_name = 'api "prod" $(rm -rf /) `id`'
        with tempfile.TemporaryDirectory() as tmp:
            out_file = os.path.join(tmp, "env.json")
            script = (
                "import json, os, sys; "
                "open(sys.argv[1], 'w').write(json.dumps({"
                "'session': os.environ.get('DECKRAIL_SESSION'), "
                "'event': os.environ.get('DECKRAIL_EVENT')}))"
            )
            sidebar.run_notify_command(
                [sys.executable, "-c", script, out_file], session_name, True)
            with open(out_file, encoding="utf-8") as f:
                data = json.load(f)
            self.assertEqual(data["session"], session_name)
            self.assertEqual(data["event"], "waiting")


if __name__ == "__main__":
    unittest.main()
