"""Exercise startup ownership and shortcut conflicts without changing the user's shell."""

import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
from main import Controller
from windows import set_startup, startup_enabled


class PreferencesTests(unittest.TestCase):
    def test_only_owned_sign_in_link(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            startup = root / "links"
            startup.mkdir()
            home = root / "first & install"
            other = root / "other"
            with patch("windows.known_folder", return_value=startup):
                self.assertFalse(startup_enabled(home))
                set_startup(home, root / "data", True)
                self.assertTrue(startup_enabled(home))
                self.assertFalse(startup_enabled(other))
                set_startup(other, None, False)
                self.assertTrue(startup_enabled(home))
                with self.assertRaises(OSError):
                    set_startup(other, root / "data", True)
                (startup / "CallCapture for Windows.lnk").rename(startup / "CallCapture.lnk")
                self.assertTrue(startup_enabled(home))
                set_startup(home, None, False)
                self.assertFalse(list(startup.iterdir()))

    def test_conflict_restores_previous_keys(self):
        app = Controller.__new__(Controller)
        app.keys = ("F5", "F4")
        app.explicit_keys = False
        app.hotkeys, app.events, app.panel, app.require_idle = Mock(), Mock(), Mock(), Mock()
        app.settings, app.no_hotkeys, app.last_notice = {}, False, ""
        with tempfile.TemporaryDirectory() as temp:
            app.settings_path = Path(temp) / "preferences.json"
            with patch("main.Hotkeys", side_effect=[SimpleNamespace(error="F2 is taken"), Mock(error=""),
                                                   Mock(error="")]):
                with self.assertRaisesRegex(ValueError, "F2 is taken"):
                    app.save_options({"keys": "F2,F1"})
                self.assertEqual(app.keys, ("F5", "F4"))
                self.assertTrue(app.hotkeys)
                self.assertFalse(app.settings_path.exists())
                with self.assertRaises(ValueError):
                    app.save_options({"keys": "F2,F2"})
                app.save_options({"keys": "F8,F9"})
                self.assertEqual(app.keys, ("F8", "F9"))
                self.assertEqual(json.loads(app.settings_path.read_text()), {"keys": "F8,F9"})


if __name__ == "__main__":
    unittest.main()
