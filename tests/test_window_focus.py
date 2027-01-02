import subprocess
import unittest
from unittest import mock

from deckrail import sidebar, tmux


class WindowFocus(unittest.TestCase):
    def test_focus_reports(self):
        self.assertTrue(tmux.parse_client_focus("focus,RGB|attached,focused"))
        self.assertFalse(tmux.parse_client_focus("focus,RGB|attached,UTF-8"))
        self.assertIsNone(tmux.parse_client_focus("RGB|attached"))
        self.assertIsNone(tmux.parse_client_focus(""))
        self.assertIsNone(tmux.parse_client_focus("malformed"))

    def test_multiple_clients(self):
        self.assertTrue(tmux.parse_client_focus("focus|attached\nfocus|attached,focused"))
        self.assertIsNone(tmux.parse_client_focus("focus|attached\nRGB|attached"))
        self.assertFalse(tmux.parse_client_focus("focus|attached\n|attached,control-mode"))

    def test_failed_query_is_unknown(self):
        with mock.patch.object(tmux, "ui", return_value=subprocess.CompletedProcess([], 1, "", "")):
            self.assertIsNone(tmux.client_focused())

    def test_visible_session_only_alerts_when_unfocused(self):
        for focused in (True, None):
            self.assertIsNone(sidebar.notification_kind("busy", "waiting", True, focused))
            self.assertIsNone(sidebar.notification_kind("busy", "idle", True, focused))
        self.assertIs(sidebar.notification_kind("busy", "waiting", True, False), True)
        self.assertIs(sidebar.notification_kind("busy", "idle", True, False), False)

    def test_transitions_only_alert_once(self):
        self.assertIsNone(sidebar.notification_kind(None, "waiting", False, False))
        self.assertIsNone(sidebar.notification_kind("waiting", "blocked", True, False))
        self.assertIsNone(sidebar.notification_kind("idle", "idle", False, True))
        self.assertIs(sidebar.notification_kind("busy", "idle", False, True), False)


if __name__ == "__main__":
    unittest.main()
