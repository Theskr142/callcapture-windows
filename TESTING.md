# Release verification

## Windows test procedure

The release check builds the ZIP, verifies its checksum, extracts it into a new folder and runs its installer. The app starts on a separate Windows desktop with its own portable OBS instance and synthetic microphone and Firefox inputs. The test never switches the user's input desktop. Run this from a Windows PowerShell session with a 64-bit Python 3.12 executable:

```powershell
.\tests\windows-release.ps1 -Python (py -3.12 -c "import sys; print(sys.executable)")
```

The test downloads the dependencies and model and requires at least 3 GB free. On a disposable Windows account, add `-TestStartMenu` to exercise shortcut creation and removal. The test prints the scratch folder and release digest. Synthetic recordings and transcripts are kept there for inspection.

## Checks exercised on Windows 11 x64

| Check | Evidence |
| --- | --- |
| Capture and routing | Actual OBS saved a mix, microphone and call track. The recording contained the two generated phrases about a blue bicycle and an orange rocket. Each phrase matched its original waveform on the assigned track. |
| Microphone only | The microphone phrase was present in audio and text. The Firefox track contained silence and the Firefox words were absent from the transcript. |
| Transcript timing | The audio verifier matches each known waveform, then checks the corresponding recognized words and their segment boundaries. In the two-mode packaged test, each boundary was within 0.36 seconds of the recorded cue. |
| Controls and status | F5/F4 registered on the isolated desktop. The test delivered their Windows hotkey messages to that registration and checked start/save, discard, elapsed time, both level meters, hiding and reopening the panel, and quitting the private processes. |
| Discard | A third MKV appeared during recording and was removed after F4. Hashes for both earlier recordings and transcripts stayed the same. |
| Interrupted transcription | The test stopped the isolated application's process tree while a real worker held the output lock. The next launch completed one transcript from the saved MKV. A duplicate worker request preserved the completed file. |
| Mic preflight | A missing synthetic microphone source caused preflight to reject the start. Cancelling during preflight produced no MKV. |
| UI and installation guards | The panel passed 88 checks across two audio modes, 11 recording states and four display scales. Additional tests cover shortcut conflicts, per-install process ownership, removal during active use, existing files, and reinstallation. |

The speech inputs are generated WAVs routed through OBS media sources. These tests exercise encoding, track assignment, monitoring, queue recovery and local inference. They do not measure a physical microphone, a Bluetooth disconnect or a live Firefox call. The isolated-desktop hotkey test does not synthesize keystrokes on a person's active desktop.
