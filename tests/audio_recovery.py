"""Exercise worker interruption, mutual exclusion, recovery and duplicate delivery."""

import argparse
import ctypes
from ctypes import wintypes
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time


def exercise(worker, source, model, mode):
    with tempfile.TemporaryDirectory() as directory:
        output = Path(directory) / 'recovered.txt'
        lock = output.with_suffix('.txt.lock')
        args = [sys.executable, str(worker), '--input', str(source), '--output', str(output),
                '--model', str(model), '--mode', mode]
        # A second copy stands for a genuinely separate installation. Its own
        # worker and removal markers must not interfere with the first copy.
        other = Path(directory) / 'second installation' / 'app' / 'worker.py'
        other.parent.mkdir(parents=True)
        shutil.copyfile(worker, other)
        second = args.copy()
        second[1] = str(other)
        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel.CreateMutexW.argtypes = (wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR)
        kernel.CreateMutexW.restype = wintypes.HANDLE
        kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
        key = hashlib.sha256(os.path.normcase(str(other.resolve().parents[1])).encode()).hexdigest()
        removal = kernel.CreateMutexW(None, False, 'Local\\CallCapture.Windows.Removing.' + key)
        if not removal:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            if subprocess.run(second, timeout=30).returncode != 75 or lock.exists() or output.exists():
                raise AssertionError('Worker began a job during removal of its own installation.')
            # A separate home can run and complete normally while this one is removing.
            independent = args.copy()
            independent[independent.index('--output') + 1] = str(Path(directory) / 'independent.txt')
            subprocess.run(independent, timeout=300, check=True)
        finally:
            kernel.CloseHandle(removal)
        first = subprocess.Popen(args)
        try:
            deadline = time.monotonic() + 30
            while not lock.exists():
                if time.monotonic() > deadline or first.poll() is not None:
                    raise AssertionError('Worker failed to acquire its output lock.')
                time.sleep(.02)
            if subprocess.run(args, timeout=30).returncode != 75:
                raise AssertionError('Two workers acquired the same transcript.')
            if subprocess.run(second, timeout=30).returncode != 75:
                raise AssertionError('Separate installations both acquired the same transcript.')
        finally:
            # A Windows venv may launch the actual interpreter as a child.
            # End only this test's own worker tree, including that interpreter.
            if first.poll() is None:
                subprocess.run(['taskkill.exe', '/PID', str(first.pid), '/T', '/F'],
                               capture_output=True, check=True, timeout=15)
            first.wait(timeout=15)
        # The venv redirector may report exit just before the child kernel
        # finishes closing its delete-on-close transcript handle.
        deadline = time.monotonic() + 8
        while lock.exists() and time.monotonic() < deadline:
            time.sleep(.02)
        if output.exists() or lock.exists():
            raise AssertionError('Interrupted job retained its lock or exposed a final transcript.')
        temporary = output.with_suffix('.txt.partial')
        temporary.write_text('incomplete', encoding='utf-8')
        subprocess.run(args, timeout=300, check=True)
        if temporary.read_text() != 'incomplete' or lock.exists() or '[00:' not in output.read_text(encoding='utf-8'):
            raise AssertionError('Retry did not publish a complete timestamped transcript.')
        stamp = output.stat().st_mtime_ns
        digest = hashlib.sha256(output.read_bytes()).digest()
        subprocess.run(args, timeout=30, check=True)
        if output.stat().st_mtime_ns != stamp or hashlib.sha256(output.read_bytes()).digest() != digest:
            raise AssertionError('A duplicate request rewrote a completed transcript.')
        print('PASS: removal blocks only its own worker; separate installations respect the same output lock; '
              'hard stop released locks, retry left unrelated partial alone, duplicate skipped.')


if __name__ == '__main__':
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('--worker', type=Path, required=True)
    cli.add_argument('--recording', type=Path, required=True)
    cli.add_argument('--model', type=Path, required=True)
    cli.add_argument('--mode', choices=('browser', 'mic'), default='browser')
    options = cli.parse_args()
    exercise(options.worker, options.recording, options.model, options.mode)
