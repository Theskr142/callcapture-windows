"""Check setup/removal ownership and normal reinstall behavior in disposable folders."""

import ctypes
from ctypes import wintypes
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import zipfile


SOURCE = Path(__file__).resolve().parents[1] / 'setup_callcapture.py'
spec = importlib.util.spec_from_file_location('callcapture_setup', SOURCE)
setup = importlib.util.module_from_spec(spec)
spec.loader.exec_module(setup)


class SetupGuards(unittest.TestCase):
    def setUp(self):
        sandbox = tempfile.TemporaryDirectory(prefix='CallCapture-guards-')
        self.addCleanup(sandbox.cleanup)
        self.root = Path(sandbox.name).resolve()
        self.home = self.root / 'app home'
        self.home.mkdir()
        self.bundle = self.root / 'bundle'
        self.bundle.mkdir()
        self.addCleanup(setattr, setup, 'BUNDLE', setup.BUNDLE)
        setup.BUNDLE = self.bundle

    def package(self):
        code = self.bundle / 'example.py'
        code.write_text('# synthetic payload', encoding='utf-8')
        contents = {'example.py': setup.digest(code)}
        (self.bundle / 'package-files.json').write_text(json.dumps(contents), encoding='utf-8')

    def installation(self):
        self.package()
        for name in setup.read_bundle():
            (self.home / name).write_bytes((self.bundle / name).read_bytes())
        state = {'product': 'CallCapture for Windows', 'schema': 1,
                 'home': str(self.home), 'shortcut': False}
        (self.home / setup.MARKER).write_text(json.dumps(state), encoding='utf-8')
        for name in ('Control', 'venv', 'obs', 'model'):
            (self.home / name).mkdir()

    def test_existing_install_target_is_preserved(self):
        self.package()
        keep = self.home / 'keep.txt'
        keep.write_text('keep', encoding='utf-8')
        with self.assertRaises(ValueError):
            setup.install(self.home, False, None)
        self.assertEqual(keep.read_text(), 'keep')

    def test_install_extracts_capture_plugins_and_licenses_from_verified_obs(self):
        source = self.root / 'obs.zip'
        required = ('bin/64bit/obs64.exe', 'core/win-wasapi/win-wasapi.dll',
                    'data/obs-studio/license/gplv2.txt', 'core/obs-browser/NOTICE.txt',
                    'core/obs-browser/libcef.dll', 'core/obs-browser/locales/en-US.pak')
        unused = ('bin/64bit/obs64.pdb', 'core/obs-browser/obs-browser.pdb')
        with zipfile.ZipFile(source, 'w') as archive:
            for name in required + unused:
                archive.writestr(name, b'fixture')
        destination = self.home / 'obs'
        with self.assertRaisesRegex(ValueError, 'SHA-256'):
            with setup.verified_obs_archive(source) as archive:
                setup.extract_obs(archive, destination)
        self.assertFalse(destination.exists())
        with patch.object(setup, 'OBS_SHA', setup.digest(source)):
            with setup.verified_obs_archive(source) as archive:
                setup.extract_obs(archive, destination)
        self.assertEqual({path.relative_to(destination).as_posix()
                          for path in destination.rglob('*') if path.is_file()}, set(required))

    def test_compression_targets_exclude_archives_and_unowned_binaries(self):
        site = self.home / 'venv/Lib/site-packages'
        metadata = site / 'example-1.dist-info'
        metadata.mkdir(parents=True)
        (metadata / 'METADATA').write_text('Name: example\nVersion: 1\n')
        (metadata / 'RECORD').write_text('kept.dll,,270000\n../../../outside.dll,,270001\n')
        source = self.root / 'obs.zip'
        with zipfile.ZipFile(source, 'w') as archive:
            archive.writestr('core/obs-browser/libcef.dll', bytes(270000))
            archive.writestr('bin/64bit/obs.pdb', bytes(270000))
            archive.extractall(self.home / 'obs')
            for file in ('venv/Lib/site-packages/kept.dll', 'venv/Lib/site-packages/other.dll',
                         'outside.dll', 'model/model.bin', 'model/notes.txt', 'Recordings/Call.mkv',
                         'Transcripts/Call.txt', 'SoundCheck/Playback.wav', 'obs/config/plugin/custom.dll'):
                target = self.home / file
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(b'fixture')
            targets = setup.compression_targets(self.home, archive.infolist())
        self.assertEqual(set(targets), {self.home / 'obs/core/obs-browser/libcef.dll',
                                        self.home / 'model/model.bin', site / 'kept.dll'})
        notes = []
        with patch.object(setup.subprocess, 'run', side_effect=OSError('compression unavailable')):
            self.assertFalse(setup.compact_dependencies(targets, notes.append))
        self.assertTrue(notes)
        self.assertEqual((self.home / 'model/model.bin').read_bytes(), b'fixture')

    def test_missing_marker_and_damaged_package_are_rejected(self):
        self.package()
        with self.assertRaises(ValueError):
            setup.remove(self.home)
        (self.bundle / 'example.py').write_text('changed', encoding='utf-8')
        with self.assertRaises(ValueError):
            setup.read_bundle()

    def test_running_panel_worker_or_removal_blocks_removal(self):
        self.installation()
        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel.CreateMutexW.argtypes = (wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR)
        kernel.CreateMutexW.restype = wintypes.HANDLE
        kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
        key = hashlib.sha256(os.path.normcase(str(self.home)).encode()).hexdigest()
        for kind in ('', 'Worker.', 'Removing.'):
            with self.subTest(kind=kind):
                handle = kernel.CreateMutexW(None, False, 'Local\\CallCapture.Windows.' + kind + key)
                self.assertTrue(handle)
                try:
                    with self.assertRaises(RuntimeError):
                        setup.remove(self.home)
                    self.assertTrue((self.home / 'example.py').is_file())
                finally:
                    kernel.CloseHandle(handle)

    def test_unknown_files_and_archives_survive(self):
        self.installation()
        keep = self.home / 'my-notes.txt'
        keep.write_text('keep', encoding='utf-8')
        archive = self.root / 'recordings' / 'example.mkv'
        archive.parent.mkdir()
        archive.write_bytes(b'synthetic stand-in')
        setup.remove(self.home)
        self.assertEqual(keep.read_text(), 'keep')
        self.assertEqual(archive.read_bytes(), b'synthetic stand-in')
        self.assertFalse((self.home / 'example.py').exists())

    def test_only_this_installations_obs_blocks_removal(self):
        self.installation()
        owned = self.home / 'obs' / 'bin' / '64bit' / 'obs64.exe'
        other = self.root / 'other' / 'obs64.exe'
        for executable in (owned, other):
            executable.parent.mkdir(parents=True)
            shutil.copyfile(Path(os.environ['SystemRoot']) / 'System32' / 'sort.exe', executable)

        # Both synthetic processes wait for EOF on their own input pipe.
        with subprocess.Popen([other], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL) as unrelated:
            try:
                with subprocess.Popen([owned], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL) as recorder:
                    try:
                        with self.assertRaisesRegex(RuntimeError, 'Close this installation'):
                            setup.remove(self.home)
                        self.assertTrue((self.home / setup.MARKER).is_file())
                    finally:
                        recorder.communicate(timeout=10)
                self.assertTrue(setup.remove(self.home))
                self.assertIsNone(unrelated.poll())
            finally:
                unrelated.communicate(timeout=10)

    def test_normal_launch_state_allows_reinstall(self):
        self.installation()
        for name in ('preferences.json', 'capture-session.json', 'ui-status.json'):
            (self.home / name).write_text('{}', encoding='utf-8')
        (self.home / 'logs').mkdir()
        (self.home / 'logs' / 'worker.log').touch()
        (self.home / 'requests').mkdir()
        setup.remove(self.home)
        self.assertFalse(self.home.exists(), 'The default install destination would still be occupied after removal.')


if __name__ == '__main__':
    unittest.main()
