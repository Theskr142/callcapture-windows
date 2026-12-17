# Windows verification

## Test the packaged recorder

Run the following in Windows PowerShell with 64-bit Python 3.12 installed. The script builds the ZIP, checks its checksum, extracts it, installs into a new temporary folder and prints the location of the test artifacts.

```powershell
.\tests\windows-release.ps1 -Python (py -3.12 -c "import sys; print(sys.executable)")
```

Allow at least 2 GiB for the private runtime, model and recordings. To reuse the official, pinned OBS archive, pass its path with `-ObsArchive`. On a disposable account, add `-TestStartMenu` to exercise shortcut creation and removal. The recording tests use an invisible Windows desktop with its own OBS installation, settings, generated voices and archive. They leave the user's input desktop available.

## Recording coverage

| Check | What is verified |
| --- | --- |
| Installed size | Setup verifies the pinned OBS ZIP. The package test checks that both the embedded browser and Windows audio capture modules are present, reports the logical size of the installed dependencies, and checks that the OBS file contents total less than 490 MiB. On volumes that pass a Windows compression probe, it verifies the installed browser library occupies fewer bytes on disk. |
| Windows source discovery | A new GUI application appears in the real OBS source picker. Its executable can be selected and disappears when the application closes. No microphone is opened during discovery. |
| Idle audio | With the panel open, hidden and reopened, changing capture modes leaves the inputs off. The test also checks that sound checks and calls release the inputs when they finish. |
| App and computer-audio modes | Generated speech on each input goes through OBS, recording and local transcription. The verifier compares the known waveforms against the mix, correct track and opposite track. It checks the MKV labels, selected mode or executable, recognized words and their timestamps. |
| Microphone only | The microphone phrase appears on its own track and in the transcript. The call track is silent, and the other phrase is absent from the mix and transcript. |
| Sound check | A ten-second sample stops automatically. The decoded playback WAV contains both generated phrases. Discarding during a check or after playback clears its temporary files. The test intercepts the final Windows speaker call. The call archive and transcription queue stay empty. |
| Source loss | The test removes the selected app from the synthetic source catalog during recording, checks the warning, and saves the call. Controller tests distinguish a quiet source from a missing app, microphone or playback device. |
| Controls and layout | The compact recorder and expanded Settings are exercised in all three modes at four display scales. Both horizontal meters stay visible in the small recorder, respond independently, and remain readable through a source-loss warning. Tests also cover unavailable sources, duplicate microphone names, sound-check playback, and saving after a source disconnects. On the invisible desktop, F5/F4 register, and Windows hotkey messages drive start/save and discard. |
| Windows icons | The packaged window is queried for its small and large icons, and their pixels are checked against the CallCapture badge. The Start menu test verifies the shortcut's icon and its Windows application ID. |
| Panel placement | At four scales from 100% through 200%, the native window frame is compared with the default primary display’s work area. Checks cover initial launch, a hidden or minimized panel opening for a recording, panel resizing, and a user moving the window. Controller tests simulate a saved display, disconnection, reconnection and changing the choice. The package test also starts a call with F5 while the panel is hidden in the tray. |
| Hide after Save or Discard | After a shortcut save or discard, the package test checks the native window is hidden and the tray and shortcuts remain available. A clean save hides as soon as it is confirmed. A save that needs review stays visible with its reason. Starting the next call restores the compact panel. Controller tests send plain `save` and `discard` commands from another program, the tray and the panel. Each shows its progress, then hides once confirmed. Separate tests cover a delayed or failed save, a discard just after a save and reopening the panel while a command finishes. |
| Recorder that stops writing | Controller tests replace a recorder that reports a stalled recording while idle, at the start of a call, during a call, during a sound check and at Save. They check that the call resumes once, that the audio written earlier is queued for transcription, that a second failure stops the retries, and that ending the call during the restart does not start it again. See the manual check below for the real OBS behaviour. |
| Recovery and removal | Two successive computer-audio calls exercise recording while the first real transcription lock is held, with both transcripts checked. The test interrupts a worker while it holds the transcript lock, restarts the recorder and verifies the finished text and timing. Discard removes only the new recording. Uninstall removes the test installation and preserves the saved calls. Existing Firefox completion receipts remain readable. |

The browser picker was also exercised with **Chrome for Testing 159.0.8154.59**, **Microsoft Edge 158.0.4370.61** and **Firefox 162.0**. Each appeared in the real OBS picker when opened and disappeared when closed. Each used a fresh temporary profile on the invisible desktop and a silent blank page. To repeat this check, run `tests/browser_picker.py` with `--obs-archive` and one `--browser` executable path for each browser.

The separate `tests/windows_app_hook.py --obs-archive <official-OBS-ZIP>` test verifies the Windows audio capture connection itself. Two silent programs have the same window title and class, but different executable names. The real WASAPI capture plugin reports which process it connected to. The test closes the selected program, checks for a source-loss warning and saves the recording while the other program remains open. A generated microphone signal provides the only sound in this test.

## History, preferences and storage

For a source-only check on Windows with the desktop test dependencies installed, run these commands one at a time from the project root.

```powershell
python -B tests\ui_controller.py RecorderWindowTests
python -B tests\archive_review.py
python -B tests\library_checks.py
```

The selected controller tests use an invisible desktop, simulated recorder replies and mock shortcuts. They cover source selections rejected by a locked sound check, Stop and Discard timeouts, delayed saves that race with Discard, interruption before the first recording update, tray warnings, active calls in History and shortcut preferences. Running the entire controller file also registers test keys on a separate desktop.

Archive tests hold a Windows output lock on a synthetic call, check that a later transcript can finish, then release the lock and verify retry. History tests cover damaged save information and repair, renaming a call while its transcript finishes, and navigating Unicode search matches.

The display tests check that Ctrl+H opens Recent calls from the recorder and that the tray command restores the same window on the chosen display. The library tests step through filtered results from the search box, list and transcript. They also verify that Show in folder selects the recording or the retained transcript and reports a moved file. Windows resolves a synthetic file path, and the final request to open Explorer is intercepted.

The package test exercises update, rollback and a second update in its own temporary installation. It uses a temporary Startup directory for shortcut ownership tests and verifies that a failed shortcut change restores the old pair. The guide, preference tabs and main recorder are checked at four display scales. The tests cover enabling shortcuts from the recorder, handling a conflict and trying again, using the sound check without opening Settings, and scrolling to reach the bottom of Settings on short displays. Installer and recovery tests exercise the real windows on an isolated desktop with setup operations intercepted.

History tests rebuild the in-memory index, match transcript text, step between highlighted results, seek within a synthetic MKV and check favorites, titles and retries. The final Windows speaker call is intercepted. The storage tests simulate supported and unsupported recycling, changes after preview, independent retention, missing favorites and conflict handling. The live Windows Recycle Bin check uses a unique synthetic payload on an ephemeral GitHub-hosted runner only. Local tests never empty or modify the Windows Bin.

## Local speech benchmark

Run `python tests/benchmark_speech.py --input <synthetic-mkv> --media <test-wav-folder> --model <model-directory> --multilingual` using the pinned Python packages with both models installed. Use generated audio from the two-track test. No installation or public upload is part of the benchmark.

A single cold worker run per model on a 17-second synthetic English fixture with track labels and no hints took 4.99 seconds with small.en and 3.35 seconds with base auto detection. Both placed all six expected words on the right input and the maximum difference between transcript and waveform boundaries was 0.38 seconds. This small check includes process and model startup. It does not establish general performance, word error rates, or accuracy in other languages.

## Recorder that stops writing

To simulate a stalled recording, use generated tones in a disposable copy of OBS 33.0.1 on an invisible desktop. Suspend that test instance's `video-io: video thread`. The control script and its timers continue running on the graphics thread. Without the fix, OBS reported **Recording** even when no video frames reached the recording output. Starting with the video thread suspended produced no file and left Save on **Save delayed**.

With the fix, the script reported the stall 6.5 seconds after a start with video already stopped and about 7 seconds after video stopped during a call. The source app then replaced OBS and resumed recording about 10 seconds after the stall. The first part of the interrupted call and the resumed part were both saved. With video stopped just before Save, the app restarted OBS 5 seconds after **Save delayed** appeared and saved the audio already written. A healthy 10-second recording and 43 idle seconds raised no report. A real graphics device removal was not reproduced. The idle check for it asks OBS for a one-pixel staging surface every 30 seconds. Only the healthy result of that check has been observed.

## Live-call checks

App discovery, attachment to a process and recording generated inputs cover different parts of the audio path. Before claiming support for a particular call client, run a consented call in it and record the app version, Windows version and devices used.

1. Select the headset and the call app. Run a sound check, take turns speaking, watch both meters, then play it back.
2. Save a call. Listen to the microphone and call tracks individually. Confirm that playback from a separate application stays off the call track in app mode. For a browser, check the effect of a second audible tab in that same browser.
3. Repeat using computer audio and the playback device shown in the panel. Confirm that both the call and other applications playing on that output are included. Repeat in mic-only mode with headphones and confirm the remote track is silent.
4. Disconnect the headset or close the calling app mid-call. Check the warning, save the partial call and verify the speech recorded before the interruption. Reconnect, run a fresh sound check and record again.

Live calls in Chrome, Edge, Firefox, Teams and Zoom, physical Bluetooth disconnection, acoustic playback and physical global keypresses on the user's active desktop require hands-on verification. macOS and Linux capture have not been implemented.
