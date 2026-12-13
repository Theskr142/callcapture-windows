"""Install a pinned SYSTRAN conversion of Whisper small.en or multilingual base."""

import argparse
import hashlib
from pathlib import Path
import os
import sys
import tempfile
from urllib.request import urlopen


REVISION = 'd1d751a5f8271d482d14ca55d9e2deeebbae577f'
BASE = f'https://huggingface.co/Systran/faster-whisper-small.en/resolve/{REVISION}/'
FILES = {
    'config.json': '666a9605530ac1f61fa8177f3702b4dacec9966749e42610839fcc32661d5fae',
    'tokenizer.json': '929c5252409436dce1b38a75d1abbcb5e132d170d8e324e4e04ed915fa2d22df',
    'vocabulary.txt': 'ff77588746d3a2595d32ab5b69ffd7b95ce2441ac57533cb66fc3eb575a115cf',
    'model.bin': '62b2a45b05ee59acb4a5341b33ee35e041395d378d418a18acfe4c9e768ee37a',
}

MULTILINGUAL_REVISION = 'ebe41f70d5b6dfa9166e2c581c45c9c0cfc57b66'
MULTILINGUAL_BASE = f'https://huggingface.co/Systran/faster-whisper-base/resolve/{MULTILINGUAL_REVISION}/'
MULTILINGUAL_FILES = {
    'config.json': '56a6d8110d311f19c8f0471e562832c7527f146b567275bfca59fcf7c184da9a',
    'tokenizer.json': 'fb7b63191e9bb045082c79fd742a3106a12c99513ab30df4a0d47fa6cb6fd0ab',
    'vocabulary.txt': '34ce3fe1c5041027b3f8d42912270993f986dbc4bb34cf27f951e34a1e453913',
    'model.bin': 'd01c3014881c9c6f3133c182f3d2887eb6ca1c789a7538c5c007196857a0a6a9',
}
MULTILINGUAL_SIZES = {
    'config.json': 2309,
    'tokenizer.json': 2203239,
    'vocabulary.txt': 459861,
    'model.bin': 145217532,
}


def verify(path, expected):
    if path.is_symlink() or not path.is_file():
        return False
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest() == expected


def install(destination, multilingual=False):
    if multilingual and destination.name.lower() != 'base':
        raise ValueError('Choose the base subfolder of the model directory for the multilingual model.')
    if destination.is_symlink() or destination.is_junction() or (
            multilingual and (destination.parent.is_symlink() or destination.parent.is_junction())):
        raise ValueError('The model folder cannot be a link or junction.')
    files, base = (MULTILINGUAL_FILES, MULTILINGUAL_BASE) if multilingual else (FILES, BASE)
    destination.mkdir(parents=True, exist_ok=True)
    for name, expected in files.items():
        target = destination / name
        if verify(target, expected):
            print(f'Verified {name}', flush=True)
            continue
        print(f'Downloading {name}...', flush=True)
        with tempfile.NamedTemporaryFile(dir=destination, prefix=name + '.', suffix='.partial',
                                         delete=False) as temporary:
            partial = Path(temporary.name)
        try:
            with urlopen(base + name, timeout=90) as response, partial.open('wb') as output:
                while block := response.read(1024 * 1024):
                    output.write(block)
                    if multilingual and output.tell() > MULTILINGUAL_SIZES[name]:
                        raise ValueError(f'Downloaded {name} exceeds its expected size.')
            if not verify(partial, expected):
                raise ValueError(f'Downloaded {name} failed its SHA-256 check. Run setup again.')
            os.replace(partial, target)
        finally:
            partial.unlink(missing_ok=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--destination', type=Path, required=True)
    parser.add_argument('--multilingual', action='store_true', help='Install base in the model/base subfolder.')
    args = parser.parse_args()
    try:
        install(args.destination, multilingual=args.multilingual)
    except (OSError, ValueError) as exc:
        sys.exit(f'Cannot install the local transcription model: {exc}')
