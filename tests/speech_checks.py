"""Isolated, offline checks for model setup, local options and per-track merging."""

import hashlib
import io
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'app'))
import install_model
import speech
import worker


class SpeechChecks(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.home = Path(scratch.name)
        self.model = self.home / 'model'
        self.model.mkdir()
        for name in install_model.FILES:
            (self.model / name).write_bytes(b'English')

    def test_parallel_restore_preserved(self):
        output = self.home / "call.txt"
        output.write_text("restored")
        with self.assertRaises(FileExistsError):
            worker.publish_text(output, "new")
        self.assertEqual(output.read_text(), "restored")
        self.assertFalse(list(self.home.glob("*.partial")))

    def test_preferences(self):
        self.assertEqual(speech.validate({'mode': 'mic'}), {
            'language': 'en', 'vocabulary': '', 'track_labels': False})
        self.assertEqual(speech.validate({'vocabulary': '  Málaga,\n שלום '})['vocabulary'], 'Málaga, שלום')
        self.assertEqual(speech.model_path(self.home, 'en'), self.model)
        self.assertEqual(speech.model_path(self.home, 'auto'), self.model / 'base')
        for bad in [None, {'language': 'yue'}, {'language': []}, {'track_labels': 'false'},
                    {'vocabulary': 'x' * 401}, {'vocabulary': 'bad\x00'}, {'vocabulary': '<|en|>'}]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                speech.validate(bad)

    def test_preference_file(self):
        path = self.home / 'preferences.json'
        self.assertEqual(worker.read_settings(path), {})
        path.write_text('{"language": "es"}', encoding='utf-8-sig')
        self.assertEqual(worker.read_settings(path), {'language': 'es'})
        for bad in ['{', 'null', '[]']:
            path.write_text(bad, encoding='utf-8')
            with self.assertRaises(ValueError):
                worker.read_settings(path)

    def test_download_and_repair(self):
        base = self.model / 'base'
        data = b'synthetic model'
        sha = hashlib.sha256(data).hexdigest()
        digests = {name: sha for name in install_model.MULTILINGUAL_FILES}
        sizes = dict.fromkeys(digests, len(data))
        with patch.dict(install_model.MULTILINGUAL_FILES, digests), \
                patch.dict(install_model.MULTILINGUAL_SIZES, sizes), \
                patch.object(install_model, 'urlopen', side_effect=lambda *a, **kw: io.BytesIO(data)) as get:
            self.assertFalse(speech.multilingual_ready(self.home))
            with self.assertRaises(ValueError):
                install_model.install(self.model, multilingual=True)
            install_model.install(base, multilingual=True)
            self.assertEqual([c.args[0] for c in get.call_args_list],
                             [install_model.MULTILINGUAL_BASE + name for name in digests])
            self.assertTrue(speech.multilingual_ready(self.home, verify_hashes=True))
            install_model.install(base, multilingual=True)
            self.assertEqual(get.call_count, 4)
            target = base / 'model.bin'
            target.write_bytes(b'damaged')
            self.assertFalse(speech.multilingual_ready(self.home))
            target.write_bytes(b'X' * len(data))
            self.assertFalse(speech.multilingual_ready(self.home, verify_hashes=True))
            get.side_effect = lambda *a, **kw: io.BytesIO(b'corrupt')
            with self.assertRaisesRegex(ValueError, 'SHA-256'):
                install_model.install(base, multilingual=True)
            self.assertEqual(target.read_bytes(), b'X' * len(data))
            self.assertFalse(list(base.glob('*.partial')))
            self.assertEqual((self.model / 'model.bin').read_bytes(), b'English')

    def test_missing_base_never_falls_back_to_english(self):
        with self.assertRaisesRegex(ValueError, 'multilingual'):
            worker.transcribe(self.home / 'sample.mkv', self.model, 'browser', settings={'language': 'fr'})

    def render(self, mode, settings, quiet=False):
        tracks = []
        def blocks(source, track):
            tracks.append(track)
            if track == 1:
                yield 0, 'mic'
                yield 300, 'later'
            else:
                yield 0, 'call' if track == 2 else 'mix'

        def recognize(block, **kwargs):
            if quiet:
                return [], None
            start = 2.5 if block == 'mic' else 1
            return [SimpleNamespace(start=start, end=4, text=' ' + block)], None

        model = Mock()
        model.return_value.transcribe.side_effect = recognize
        with patch.dict(sys.modules, {'faster_whisper': SimpleNamespace(WhisperModel=model)}), \
                patch.object(worker, 'duration_of', return_value=303), \
                patch.object(worker, 'has_signal', return_value=not quiet), \
                patch.object(worker, 'audio_blocks', blocks), \
                patch.object(speech, 'verified_base', return_value=True):
            text = worker.transcribe(self.home / 'sample.mkv', self.model, mode, settings=settings)
        self.assertTrue(model.call_args.kwargs['local_files_only'])
        return text, tracks, model

    def test_default_mix(self):
        text, tracks, model = self.render('browser', {})
        self.assertEqual(tracks, [0])
        self.assertEqual(model.call_args.args[0], str(self.model))
        self.assertIn('small.en (English, CPU)', text)
        self.assertIn('] mix\n', text)
        self.assertIsNone(model.return_value.transcribe.call_args.kwargs['hotwords'])

    def test_order_overlaps_block_offsets_and_hotwords(self):
        text, tracks, model = self.render('system', {
            'language': 'auto', 'track_labels': True, 'vocabulary': 'Elm, Hill'})
        self.assertEqual(tracks, [1, 2])
        self.assertEqual(model.call_args.args[0], str(self.model / 'base'))
        self.assertEqual(text.splitlines()[-3:], [
            '[00:00:01.000 to 00:00:04.000] [Call audio] call',
            '[00:00:02.500 to 00:00:04.000] [Mic] mic',
            '[00:05:01.000 to 00:05:03.000] [Mic] later'])
        self.assertNotIn('Elm', text)
        for call in model.return_value.transcribe.call_args_list:
            self.assertIsNone(call.kwargs['language'])
            self.assertEqual(call.kwargs['hotwords'], 'Elm, Hill')

    def test_mic_only_and_silent_tracks(self):
        text, tracks, model = self.render('mic', {'language': 'he', 'track_labels': True})
        self.assertEqual(tracks, [1])
        self.assertEqual(model.return_value.transcribe.call_args.kwargs['language'], 'he')
        self.assertNotIn('[Call audio]', text)
        self.assertIn('[Mic]', text)
        text, _, _ = self.render('browser', {'track_labels': True}, quiet=True)
        self.assertIn('Track check: little or no signal on microphone and Firefox.', text)
        self.assertIn('[No speech detected]', text)


if __name__ == '__main__':
    unittest.main()
