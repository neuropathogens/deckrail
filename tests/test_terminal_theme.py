import tempfile
import unittest
from unittest import mock

from deckrail import settings, sidebar


class TerminalTheme(unittest.TestCase):
    def test_theme_selection_and_fallback(self):
        with tempfile.TemporaryDirectory() as folder:
            saved = settings.Settings(folder + "/config.json")
            saved.values.update(theme="forest", terminal_themes={"light": "daylight", "dark": "missing"})
            self.assertEqual(saved.theme("light"), settings.THEMES["daylight"])
            self.assertEqual(saved.theme("dark"), settings.THEMES["forest"])
            self.assertEqual(saved.theme(), settings.THEMES["forest"])
        self.assertFalse(settings.valid("terminal_themes", {"light": 12}))

    def test_updates_only_when_report_changes(self):
        deck = sidebar.Deck.__new__(sidebar.Deck)
        deck.settings = {"terminal_themes": {"light": "daylight"}}
        deck.terminal_theme = ""
        deck.paint = mock.Mock()
        with mock.patch.object(sidebar.tmux, "ui") as ui:
            ui.return_value = mock.Mock(returncode=0, stdout="light\n")
            deck.update_terminal_theme()
            deck.update_terminal_theme()
            deck.paint.assert_called_once()
            ui.return_value = mock.Mock(returncode=1, stdout="")
            deck.update_terminal_theme()
        self.assertEqual(deck.terminal_theme, "")
        self.assertEqual(deck.paint.call_count, 2)
