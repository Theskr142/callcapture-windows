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
from capture import backend
from runtime import validate_location
from windows import set_startup, startup_enabled


class PreferencesTests(unittest.TestCase):
    def test_quality_applies_to_all_tracks_without_rewriting_archive(self):
        with tempfile.TemporaryDirectory() as temp:
            home = Path(temp).resolve() / "program"
            obs = home / "obs"
            (obs / "bin/64bit").mkdir(parents=True)
            (obs / "bin/64bit/obs64.exe").touch()
            (obs / ".callcapture-owned").write_text("CallCapture portable OBS v1")
            archive = home.parent / "old data"
            (archive / "Recordings").mkdir(parents=True)
            sample = archive / "Recordings/old.mkv"
            sample.write_bytes(b"unchanged synthetic sample")
            self.assertEqual(validate_location(home, archive), archive)
            for bad in [home, obs, archive / "Recordings", home.parent, home.parent / "unavailable"]:
                with self.assertRaises(ValueError):
                    validate_location(home, bad)
            for bitrate in (96, 128, 192):
                backend.prepare(obs, home, archive / "Recordings", bitrate=bitrate)
                ini = (obs / "config/obs-studio/basic/profiles/CallCapture/basic.ini").read_text(encoding="utf-8")
                for n in (1, 2, 3):
                    self.assertIn(f"Track{n}Bitrate={bitrate}\n", ini)
                self.assertEqual(sample.read_bytes(), b"unchanged synthetic sample")
            with self.assertRaises(ValueError):
                backend.prepare(obs, home, archive / "Recordings", bitrate=0)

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

    def test_recorder_shortcut_button_and_preferences(self):
        app = Controller.__new__(Controller)
        app.keys = ("F5", "F4")
        app.explicit_keys = app.no_hotkeys = False
        app.hotkeys, app.events, app.panel, app.require_idle = None, Mock(), Mock(), Mock()
        app.settings, app.last_notice = {"mode": "mic", "hotkeys": False}, ""
        with tempfile.TemporaryDirectory() as temp, patch("main.Hotkeys") as register:
            app.settings_path = Path(temp) / "preferences.json"
            blocked = "F5 is unavailable. The panel buttons still work."
            pair = Mock(error="")
            register.side_effect = [SimpleNamespace(error=blocked), pair, Mock(error="")]
            app.dispatch("enable-shortcuts")
            self.assertIsNone(app.hotkeys)
            self.assertEqual(app.last_notice, blocked)
            self.assertFalse(app.settings["hotkeys"])
            app.dispatch("enable-shortcuts")
            app.dispatch("enable-shortcuts")
            self.assertEqual(register.call_count, 2)
            self.assertIs(app.hotkeys, pair)
            self.assertEqual(app.last_notice, "")
            self.assertEqual(json.loads(app.settings_path.read_text()), {"mode": "mic", "hotkeys": True})
            app.save_options({"keys": "F6,F7", "hotkeys": False})
            pair.close.assert_called_once_with()
            app.panel.keys.set.assert_called_with(False)
            self.assertFalse(app.settings["hotkeys"])
            app.save_options({"hotkeys": True})
            register.assert_called_with(("F6", "F7"), app.events)
            app.panel.keys.set.assert_called_with(True)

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
