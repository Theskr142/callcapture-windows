"""Generate synthetic speech, then verify a real packaged OBS MKV and transcript.

    python tests/audio_check.py generate scratch/media
    python tests/audio_check.py verify scratch/media recording.mkv transcript.txt --mode app
"""

import argparse
import os
from pathlib import Path
import re
import subprocess
import tempfile
import wave

import av
import numpy as np


RATE = 16_000
DURATION = 17
# Disjoint utterances, different Windows voices and several seconds of silence.
CUES = {
    'microphone': (2.0, 'The blue bicycle is parked beside the river.', {'blue', 'bicycle', 'river'}),
    'call': (6.5, 'The orange rocket is flying above the mountains.', {'orange', 'rocket', 'mountains'}),
}


def samples_from_wav(path):
    with wave.open(str(path), 'rb') as stream:
        if (stream.getframerate(), stream.getnchannels(), stream.getsampwidth()) != (RATE, 1, 2):
            raise ValueError('Expected mono 16 kHz, signed 16-bit WAV.')
        return np.frombuffer(stream.readframes(stream.getnframes()), dtype='<i2').astype(np.float32) / 32768


def write_wav(path, samples):
    with wave.open(str(path), 'wb') as stream:
        stream.setparams((1, 2, RATE, 0, 'NONE', ''))
        stream.writeframes((samples * 32768).round().clip(-32768, 32767).astype('<i2').tobytes())


def generate(directory):
    directory.mkdir(parents=True, exist_ok=True)
    script = r'''
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Speech
$synth = New-Object System.Speech.Synthesis.SpeechSynthesizer
try {
    $format = New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo(16000, 'Sixteen', 'Mono')
    $voices = @($synth.GetInstalledVoices() | Where-Object { $_.Enabled -and $_.VoiceInfo.Culture.Name -like 'en-*' })
    if (!$voices.Count) { throw 'Install an English Windows desktop speech voice for this test.' }
    $synth.SelectVoice($voices[([int]$env:CC_QA_VOICE % $voices.Count)].VoiceInfo.Name)
    $synth.SetOutputToWaveFile($env:CC_QA_WAV, $format)
    $synth.Speak($env:CC_QA_PHRASE)
} finally { $synth.Dispose() }
'''
    with tempfile.TemporaryDirectory() as scratch:
        for index, (name, (offset, phrase, _)) in enumerate(CUES.items()):
            out = Path(scratch) / (name + '.wav')
            env = dict(os.environ, CC_QA_WAV=str(out), CC_QA_VOICE=str(index), CC_QA_PHRASE=phrase)
            subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-Command', script],
                           env=env, check=True)
            voice = samples_from_wav(out)
            active = np.flatnonzero(np.abs(voice) > 0.005)
            if active.size == 0:
                raise ValueError(f'{name} synthesis was silent.')
            voice = voice[active[0]:active[-1] + 1]
            padded = np.zeros(DURATION * RATE, dtype=np.float32)
            start = int(offset * RATE)
            padded[start:start + len(voice)] = voice
            write_wav(directory / (name + '.wav'), padded)
            print(f'{name}: {offset:.2f} to {offset + len(voice) / RATE:.2f}s: {phrase}')


def decoded(source, index):
    # Preserve packet timestamps even if one stream starts later than the mix.
    with av.open(str(source)) as container:
        if len(container.streams.audio) != 3:
            raise AssertionError(f'Expected 3 tracks, found {len(container.streams.audio)}.')
        duration = container.duration / av.time_base
        origin = (container.start_time or 0) / av.time_base
        pcm = np.zeros(round((duration + 1) * RATE), dtype=np.float32)
        cursor = 0
        resample = av.AudioResampler(format='flt', layout='mono', rate=RATE)
        def unpack():
            for frame in container.decode(audio=index):
                yield from resample.resample(frame)
            yield from resample.resample(None)
        for frame in unpack():
            position = round((float(frame.pts * frame.time_base) - origin) * RATE)
            samples = frame.to_ndarray().ravel()
            # MKV stores millisecond timestamps. A 1024-sample AAC packet at
            # 48 kHz is 21 1/3 ms, so rewriting the cursor on each timestamp
            # introduces false gaps/overlaps. Keep sample-accurate continuity
            # through that rounding, but retain actual gaps in the recording.
            if abs(position - cursor) <= RATE // 250:
                position = cursor
            elif position < cursor:
                samples = samples[cursor - position:]
                position = cursor
            pcm[position:position + len(samples)] = samples
            cursor = position + len(samples)
        return pcm


def match(recording, reference):
    """Normalized cross-correlation against the complete spoken phrase."""
    nonzero = np.flatnonzero(abs(reference) > 0.005)
    template = reference[nonzero[0]:nonzero[-1] + 1].astype(np.float64)
    size = 1 << (len(recording) + len(template) - 2).bit_length()
    samples = recording.astype(np.float64)
    convolution = np.fft.irfft(np.fft.rfft(samples, size) * np.fft.rfft(template[::-1], size), size)
    dots = convolution[len(template) - 1:len(recording)]
    power = np.r_[0, np.cumsum(samples ** 2)]
    energy = np.maximum(power[len(template):] - power[:-len(template)], 0)
    corr = np.zeros_like(dots)
    # Ignore inaudible windows instead of amplifying roundoff in silence.
    live = energy > len(template) * 1e-8
    corr[live] = dots[live] / np.sqrt(energy[live] * np.dot(template, template))
    index = int(np.argmax(corr))
    return float(corr[index]), index / RATE, (index + len(template)) / RATE


def seconds(value):
    hh, mm, ss = value.split(':')
    return int(hh) * 3600 + int(mm) * 60 + float(ss)


def verify_segment_times(segments, recorded):
    # Whisper can put both phrases in one segment. Its timestamps describe
    # the first and last speech in that segment, not each individual phrase.
    seen = []
    for start, end, words in segments:
        names = [name for name in recorded if CUES[name][2].issubset(words)]
        if not names:
            continue
        names.sort(key=lambda name: min(words.index(word) for word in CUES[name][2]))
        first, last = recorded[names[0]][0], recorded[names[-1]][1]
        if abs(start - first) > 1.5 or abs(end - last) > 1.5:
            raise AssertionError(f'{names}: transcript {start:.2f}–{end:.2f}s, audio {first:.2f}–{last:.2f}s.')
        seen.extend(names)
        print(f'{names}: transcript {start:.2f}–{end:.2f}s')
    if seen != sorted(recorded, key=lambda name: recorded[name][0]):
        raise AssertionError(f'Unexpected transcript phrases or order: {seen}.')


def verify(directory, source, transcript, mode):
    inputs = {name: directory / (name + '.wav') for name in CUES}
    legacy_call = not inputs['call'].exists() and (directory / 'firefox.wav').is_file()
    if legacy_call:
        inputs['call'] = directory / 'firefox.wav'
    with av.open(str(source)) as container:
        titles = [stream.metadata.get('title') for stream in container.streams.audio]
    expected = ['Call mix', 'Microphone', 'Firefox' if legacy_call else 'Call audio']
    if titles != expected:
        raise AssertionError(f'Unexpected MKV track labels: {titles}.')
    mix, mic, call = [decoded(source, i) for i in range(3)]
    refs = {name: samples_from_wav(path) for name, path in inputs.items()}
    pattern = re.compile(r'^\[(\d\d+:\d\d:\d\d\.\d{3}) to (\d\d+:\d\d:\d\d\.\d{3})\] (.+)$', re.M)
    text = transcript.read_text(encoding='utf-8')
    segments = [(seconds(start), seconds(end), re.findall(r'[a-z]+', line.lower()))
                for start, end, line in pattern.findall(text)]
    if not segments:
        raise AssertionError('No timestamped speech segments in the transcript.')
    if mode == 'app' and 'synthetic-call.exe' not in text.lower():
        raise AssertionError('Transcript does not identify the selected calling application.')
    if mode == 'system' and 'computer audio' not in text.lower():
        raise AssertionError('Transcript does not identify computer audio.')
    recorded = {}
    for name, actual, other in [('microphone', mic, call), ('call', call, mic)]:
        offset, _, words = CUES[name]
        if name == 'call' and legacy_call:
            offset = 9.0
        if name == 'call' and mode == 'mic':
            if max(abs(actual)) > 0.003:
                raise AssertionError('Excluded call track contains audible audio.')
            if any(not words.isdisjoint(segment_words) for _, _, segment_words in segments):
                raise AssertionError('Excluded call words appear in the transcript.')
            if match(mix, refs[name])[0] > 0.20:
                raise AssertionError('Excluded call speech appears in the mix.')
            print('Call audio excluded from the microphone-only audio and transcript.')
            continue
        score, start, end = match(actual, refs[name])
        mixed, mix_start, _ = match(mix, refs[name])
        leakage, _, _ = match(other, refs[name])
        if score < 0.75 or mixed < 0.75 or abs(mix_start - start) > 0.15 or leakage > 0.20:
            raise AssertionError(f'{name}: track={score:.3f}, mix={mixed:.3f}, wrong track={leakage:.3f}')
        if abs(start - offset) > 1.75:
            raise AssertionError(f'{name}: event at {start:.2f}s, expected about {offset:.2f}s.')
        recorded[name] = (start, end)
        print(f'{name}: track={score:.3f}, mix={mixed:.3f}, wrong track={leakage:.3f}, '
              f'audio {start:.2f}–{end:.2f}s')
    verify_segment_times(segments, recorded)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='operation', required=True)
    commands.add_parser('generate').add_argument('directory', type=Path)
    check = commands.add_parser('verify')
    check.add_argument('directory', type=Path)
    check.add_argument('recording', type=Path)
    check.add_argument('transcript', type=Path)
    check.add_argument('--mode', choices=['app', 'system', 'mic', 'browser'], required=True)
    args = parser.parse_args()
    if args.operation == 'generate':
        generate(args.directory)
    else:
        verify(args.directory, args.recording, args.transcript, args.mode)
