"""Focus reporting and visible-session notification tests."""
import unittest
from unittest.mock import patch
from types import SimpleNamespace

from deckrail import sidebar, tmux


class FocusNotifications(unittest.TestCase):
    def test_focus_reporting(self):
        for output, expected in [
            ("attached,focused\tfocus,RGB\n", True),
            ("attached\tfocus,RGB\n", False),
            ("attached\tRGB\n", None),
            ("", None),
            ("attached\tfocus\nattached\tRGB\n", None),
            ("attached\tfocus\nattached,focused\tRGB\n", True),
            ("attached,control-mode,focused\tfocus\n", None),
        ]:
            with self.subTest(output=output), patch.object(
                tmux, "ui", return_value=SimpleNamespace(returncode=0, stdout=output)
            ):
                self.assertIs(tmux.client_focused(), expected)

    def test_failed_query_is_unknown(self):
        with patch.object(tmux, "ui", return_value=SimpleNamespace(returncode=1, stdout="")):
            self.assertIsNone(tmux.client_focused())

    def test_visible_and_split_sessions(self):
        for row in ({"active": True}, {"split": True}):
            self.assertTrue(sidebar.notification_visible(row, True))
            self.assertTrue(sidebar.notification_visible(row, None))
            self.assertFalse(sidebar.notification_visible(row, False))
        self.assertFalse(sidebar.notification_visible({}, True))


if __name__ == "__main__":
    unittest.main()
