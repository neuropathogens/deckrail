import contextlib
import io
import unittest
from unittest import mock

from deckrail import cli


class StatusCount(unittest.TestCase):
    def run_status(self, statuses, **options):
        attached = [dict(name=str(i), dead=False, kind="claude", session={"status": status})
                    for i, status in enumerate(statuses)]
        output = io.StringIO()
        with mock.patch.object(cli.claude, "discover", return_value=(attached, [])), \
                mock.patch.object(cli.claude, "Processes"), contextlib.redirect_stdout(output):
            code = cli.status(**options)
        return code, output.getvalue()

    def test_counts_only_active_statuses(self):
        self.assertEqual(self.run_status(["waiting", "blocked", "busy", "idle"], count=True),
                         (1, "2 waiting, 1 working\n"))
        self.assertEqual(self.run_status(["busy"], count=True), (0, "1 working\n"))
        self.assertEqual(self.run_status(["idle"], count=True), (0, ""))
        self.assertEqual(self.run_status([], count=True), (0, ""))

    def test_json_is_unchanged(self):
        self.assertEqual(self.run_status(["busy"], as_json=True),
                         (0, '[{"name": "0", "status": "busy"}]\n'))

    def test_discovery_error_has_distinct_exit_code(self):
        error = io.StringIO()
        with mock.patch.object(cli.claude, "discover", side_effect=OSError("unavailable")), \
                mock.patch.object(cli.claude, "Processes"), contextlib.redirect_stderr(error):
            self.assertEqual(cli.status(count=True), 2)
        self.assertIn("unavailable", error.getvalue())
