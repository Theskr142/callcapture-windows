"""Download the pinned SYSTRAN conversion of Whisper small.en during setup."""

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


def verify(path, expected):
    if not path.is_file():
        return False
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest() == expected


def install(destination):
    destination.mkdir(parents=True, exist_ok=True)
    for name, expected in FILES.items():
        target = destination / name
        if verify(target, expected):
            print(f'Verified {name}', flush=True)
            continue
        print(f'Downloading {name}...', flush=True)
        with tempfile.NamedTemporaryFile(dir=destination, prefix=name + '.', suffix='.partial',
                                         delete=False) as temporary:
            partial = Path(temporary.name)
        try:
            with urlopen(BASE + name, timeout=90) as response, partial.open('wb') as output:
                while block := response.read(1024 * 1024):
                    output.write(block)
            if not verify(partial, expected):
                raise ValueError(f'Downloaded {name} failed its SHA-256 check. Run setup again.')
            os.replace(partial, target)
        finally:
            partial.unlink(missing_ok=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--destination', type=Path, required=True)
    try:
        install(parser.parse_args().destination)
    except (OSError, ValueError) as exc:
        sys.exit(f'Cannot install the local transcription model: {exc}')
