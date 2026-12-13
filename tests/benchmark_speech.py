"""Measure fresh worker runs on a two-sided synthetic audio_check.py fixture.

    python tests/benchmark_speech.py --input scratch/browser.mkv --media scratch/media \
        --model scratch/model --multilingual

This benchmark never installs a model. Supply a previously installed base under
model/base when using --multilingual. Only temporary preferences and text are written.
"""

import argparse
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time

import audio_check


def references(source, directory):
    """Measure the actual cue clock. Synthetic worker fixtures may have no MKV titles."""
    reference = {}
    for track, name in [(1, 'microphone'), (2, 'call')]:
        wav = directory / (name + '.wav')
        if name == 'call' and not wav.is_file():
            wav = directory / 'firefox.wav'
        signal = audio_check.decoded(source, track)
        score, start, end = audio_check.match(signal, audio_check.samples_from_wav(wav))
        if score < 0.75:
            raise AssertionError(f'Expected synthetic {name} phrase on track {track} (match {score:.3f}).')
        reference[name] = start, end
    return reference


def score_segments(text, reference):
    labels = {'Mic': 'microphone', 'Call audio': 'call'}
    stamped = re.compile(r'^\[([\d:.]+) to ([\d:.]+)\] \[(Mic|Call audio)\] (.+)$', re.M)
    hits = set()
    segments = []
    errors = []
    for start, end, label, message in stamped.findall(text):
        name = labels[label]
        start, end = audio_check.seconds(start), audio_check.seconds(end)
        words = re.findall('[a-z]+', message.lower())
        hits.update(audio_check.CUES[name][2].intersection(words))
        segments.append((start, end, words))
        if audio_check.CUES[name][2].issubset(words):
            first, last = reference[name]
            errors.extend((abs(first - start), abs(last - end)))
    expected = sum(len(cue[2]) for cue in audio_check.CUES.values())
    if len(hits) != expected or len(errors) != 4:
        raise AssertionError(f'Only {len(hits)}/{expected} keywords on the correct inputs. Check track labels.')
    audio_check.verify_segment_times(segments, reference)
    return len(hits), expected, max(errors)


def benchmark(args):
    reference = references(args.input, args.media)
    for language in (['en', 'auto'] if args.multilingual else ['en']):
        with tempfile.TemporaryDirectory() as directory:
            settings = Path(directory) / 'preferences.json'
            settings.write_text(json.dumps({'track_labels': True, 'language': language}), encoding='utf-8')
            text = Path(directory) / 'benchmark.txt'
            start = time.perf_counter()
            subprocess.run([sys.executable, '-B', str(args.worker), '--input', str(args.input),
                            '--output', str(text), '--mode', 'browser', '--model', str(args.model),
                            '--speech-settings', str(settings)], check=True, timeout=300)
            elapsed = time.perf_counter() - start
            transcript = text.read_text(encoding='utf-8')
            engine = 'small.en' if language == 'en' else 'base'
            if f'Engine: faster-whisper {engine} (' not in transcript:
                raise AssertionError('Unexpected transcription model.')
            hits, expected, largest = score_segments(transcript, reference)
            print(f'{engine} ({language}): {elapsed:.2f}s including worker startup, '
                  f'{hits}/{expected} correct-track keywords, largest timestamp error {largest:.3f}s.')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--worker', type=Path, default=Path(__file__).resolve().parents[1] / 'app/worker.py')
    parser.add_argument('--input', type=Path, required=True)
    parser.add_argument('--media', type=Path, required=True)
    parser.add_argument('--model', type=Path, required=True)
    parser.add_argument('--multilingual', action='store_true')
    benchmark(parser.parse_args())
