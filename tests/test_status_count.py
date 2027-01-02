"""Tests for the prompt-friendly status summary."""
import contextlib
import io
import unittest
from unittest.mock import patch

from deckrail import cli


class StatusCount(unittest.TestCase):
    def test_counts_and_exit_codes(self):
        for states, expected, code in [
            ([], "", 1), (["idle"], "", 1), (["busy"], "0 waiting, 1 working\n", 1),
            (["waiting", "blocked", "busy"], "2 waiting, 1 working\n", 0),
        ]:
            windows = [{"name": str(i), "dead": False, "kind": "claude",
                        "session": {"status": s}} for i, s in enumerate(states)]
            with patch.object(cli.claude, "discover", return_value=(windows, [])), \
                    contextlib.redirect_stdout(io.StringIO()) as output:
                self.assertEqual(cli.status(count=True), code)
                self.assertEqual(output.getvalue(), expected)

    def test_json_and_count_are_exclusive(self):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as error:
            cli.main(["status", "--json", "--count"])
        self.assertEqual(error.exception.code, 2)


if __name__ == "__main__":
    unittest.main()
