<a href="https://theskr142.github.io/#callcapture"><img align="right" src="https://theskr142.github.io/assets/call-logo.png" width="56" alt="CallCapture for Windows project page"></a>

# CallCapture for Windows

Choose a microphone and a running call app, record both sides on separate tracks, and save a timestamped transcript on your PC. A ten-second sound check lets you hear your choices before recording. You can also capture computer playback or use the microphone alone.

[Download CallCapture 0.7.4 for Windows x64](https://github.com/Theskr142/callcapture-windows/releases/download/v0.7.4/CallCapture-for-Windows-0.7.4-x64.zip) · [SHA-256 checksum](https://github.com/Theskr142/callcapture-windows/releases/download/v0.7.4/CallCapture-for-Windows-0.7.4-x64.zip.sha256)

[Watch the 15-second walkthrough](https://theskr142.github.io/#callcapture) · [Jump to installation](#install)

<a href="https://theskr142.github.io/#callcapture"><img src="https://theskr142.github.io/assets/call-poster.png" width="760" alt="Illustrated CallCapture recorder with microphone and app audio meters active."></a>

<details>
<summary>View the animated example here</summary>

<img src="https://theskr142.github.io/assets/call.gif" width="760" alt="Sound check, recording, save confirmation and a search for Friday in a fictional call.">

I used a fictional call and shortened the timing. Always get permission from everyone before a recording or sound check.

</details>

## Install

1. Use **Windows 11 x64** or **Windows 10 x64 22H2**, a Direct3D 11-capable graphics adapter, a working Windows audio input and at least 2 GiB of free space for setup. Leave additional space for calls. Install **64-bit Python 3.12** with Tcl/Tk, pip and the Windows launcher. Keep that Python installation available. If setup reports a missing Visual C++ runtime, install the Microsoft x64 redistributable. [Python for Windows](https://www.python.org/downloads/windows/) · [Microsoft Visual C++ x64 runtime](https://aka.ms/vs/17/release/vc_redist.x64.exe)
2. Download the Windows x64 ZIP and its matching SHA-256 file above. In PowerShell, run `Get-FileHash .\CallCapture-for-Windows-0.7.4-x64.zip` and compare its hash with the checksum file. Use **Extract All**.
3. Open the extracted folder and double-click **Setup.cmd**. Choose whether you want a Start menu shortcut, then select **Download and install**. Setup fetches a dedicated portable OBS Studio, hash-checked Python packages and an English speech model. The per-user install goes in `%LOCALAPPDATA%\CallCapture for Windows`. The release is unsigned.
4. Select **Open CallCapture**. For later sessions use the Start menu shortcut or **Start CallCapture.cmd** in the installed folder. The compact recorder opens in the bottom-right corner of your primary display by default. The panel shows the timer, recording controls and two volume meters. The meters light up during a recording or sound check. **Settings** opens the source pickers, sound check, and shortcuts. **Done** returns to the small panel. Starting a call brings the compact recorder back to the corner. Closing the panel hides it in the tray.

Under **Settings > Preferences > General > Open CallCapture on**, choose a monitor and click **Save changes**. The recorder, Recent calls, Preferences and Storage open there. If you disconnect that monitor, CallCapture uses the primary display until you reconnect it. You can drag the recorder elsewhere. Reopening it restores the saved corner.

Setup saves space by leaving out OBS developer debugging files and using Windows file compression for large app dependencies on supported drives. Windows reads these files directly when you record or transcribe. The app includes the same offline speech model, browser components and audio capture plugins. Your recordings and transcripts stay in their original formats. In Explorer, **Size on disk** shows the storage actually used.

### Update, repair or roll back

Use **Settings > Preferences > About** to see your version and check GitHub on demand. There is no automatic update. Download, verify and extract the new release. Finish your call, wait for transcription and quit CallCapture. Run **Setup.cmd** from the extracted folder and choose **Update**. Keep your settings, archive and existing shortcuts. **Repair** also reinstalls private dependencies. **Roll back** restores the previous version when available. If maintenance was interrupted, choose **Recover installation** and then rerun Setup.

The first-run guide is also available under **Settings > More > Setup guide**. To change the two global function keys or opt into launching at Windows sign-in, use **Settings > Preferences > General**. The recorder shows **F5 / F4 on** when Windows has registered both shortcuts. If they are off, choose **Enable F5 / F4** right on the recorder. A failed change to active shortcuts restores the previous keys when available. The controls below use the default keys.

## Record a call

Get permission from everyone before recording a call or sound check. Allow microphone access for desktop apps in Windows. Open **Settings** to choose your calling app and headset, USB mic or built-in microphone, or leave **Windows default microphone** selected. The recorder uses the selected input throughout that recording.

When the recorder says **Ready**, the microphone and call audio are off, even with the panel or Settings open. Choose **Start recording** or press **F5** with shortcuts enabled. Choose **Sound check** on the recorder to see both volume meters and hear a test sample. The recorder opens the selected inputs for preflight and capture, then releases them when the call or check ends. Hiding the panel during a call keeps that recording running.

| Recording mode | What goes on the call-audio track |
| --- | --- |
| **Microphone + one app** | Open the calling app, choose **Refresh sources**, then select it from the list. Other audible tabs in the same browser may be included. Windows matches the executable name. Two apps using the same executable name share a choice and either may be captured. Run a sound check to verify the app meter and listen to the result. |
| **Microphone + computer audio** | The panel shows the Windows default playback device. Make sure the call plays on that device. The recorder keeps that output for the call, including notifications and other apps playing through it. |
| **Microphone only** | Records speech reaching the selected microphone. For a speakerphone or an in-person conversation, position the microphone so it can hear everyone. The call-audio track stays silent. |

Use **Sound check (10 s)** to record a short sample with the same routing as your call. Speak and play audio in the selected app or on the selected output. Select **Finish check** to stop early, then **Play check** to hear the mix. Choose **Discard sound check** during the check or after it finishes to remove the sample. The button is available in both Settings and the compact recorder. Use headphones to reduce echo. The temporary sample stays separate from saved calls and never enters the transcription queue. Starting another check replaces it.

| Control | What it does |
| --- | --- |
| Start / Save or **F5** | Check source availability and microphone data, then start. Wait for **Recording** and press **F5** again to save. The panel shows **Saving recording**, then hides as soon as the call is saved. Transcription continues in the background, and you can start the next call immediately. The next **F5** opens the compact panel and starts a new call. |
| Discard or **F4** | Cancel preflight or discard the active recording. The panel shows **Discarding recording**, then hides once the recording is removed. During a sound check, or while its temporary sample is available, **F4** clears that sample. |
| Global shortcuts checkbox | Opt in to F5 and F4 across apps while CallCapture is running. Turn shortcuts off to return the keys to other apps. If Windows reports a conflict, the panel buttons still work. |
| Tray icon | A mint waveform means ready, a coral record dot means recording, an hourglass means busy, and an exclamation mark means the recorder needs attention. Hover for its status or right-click for controls. |

The panel distinguishes a quiet source from a microphone, playback device or selected app that disappears. If a source disconnects during a call, check its warning. The recording continues with the available audio. You can reconnect the source or save the partial call and choose a different one. Verify the meters when audio resumes. App capture availability depends on what Windows and OBS can capture. Check the actual app and audio route before an important call.

Save and Discard work the same way from the panel, the tray menu, a shortcut or an `--action` command sent to the running recorder. The tray icon stays available afterwards. Open it to change settings or run a sound check. If a saved call needs review, for example because a source disconnected, the panel shows **Recording saved** and the reason for three seconds before hiding. If saving or discarding needs attention, the panel stays visible. If a delayed Save finishes before Discard reaches the recorder, the panel warns you. The saved call stays in **Recent calls** and can still be transcribed.

A graphics driver update can leave OBS showing **Recording** even though it has stopped writing the file. CallCapture checks for this while idle and during calls. If it detects a problem while idle, it restarts its own copy of OBS quietly. During a call, the panel shows **Recording paused** while CallCapture tries to resume once. A successful restart usually takes about ten seconds. Audio during that gap is lost. Look in **Recent calls** for the recovered first part and the new recording as separate entries.

If Save or Discard stays delayed, CallCapture restarts the recorder. A confirmed discard still removes the recording. If a delayed Save finishes just before the restart, the panel can say **This call was not recorded** even though the file was saved. Check **Recent calls** and **Settings > More > Review interrupted recordings** before assuming the call was lost.

A lost audio source or a track that was never heard can produce an amber warning on the save confirmation. Check the saved audio when prompted. A quiet caller can also trigger a reminder during a call. If OBS unexpectedly stops, review the interruption or click **Start** to explicitly begin a new call. F5 alone cannot silently dismiss that interruption.

The app checks space before recording and periodically while recording. It warns below 256 MiB and refuses a new recording below 16 MiB. Save a call promptly if space runs low.

## Recordings and transcripts

You can search saved calls without starting a recording. Open CallCapture and choose **Recent calls** or press **Ctrl+H** while the recorder has focus. If the recorder is hidden, right-click the CallCapture icon near the Windows clock and choose **Recent calls**.

- **Find a call.** Press **Ctrl+F** and search for a title, a date (YYYY-MM-DD) or words from the transcript. Use **Ctrl+G** and **Ctrl+Shift+G** to move between matches in the selected transcript.
- **Browse calls.** Press **↓** in the search box to enter the list, then use **↑** and **↓**. From the transcript, press **Alt+↑** for a newer call or **Alt+↓** for an older one in the current results.
- **Locate the file.** Choose **Show in folder** to select the recording in File Explorer, or the transcript if only text was kept.
- **Listen.** Click a timestamp to play from that point. Use headphones. Starting a recording or sound check stops playback.

Use **Refresh** to see new results. A failed transcript can be retried individually, and unconfirmed calls can be reviewed for recovery.

History lists a new recording after it closes. **Check files** means the recording’s save information is missing or inconsistent. Keep the original audio. Compare the matching files, including the `.mkv.ready` save receipt, with a backup. Choose **Refresh** after restoring the correct files.

History reads existing dated folders on demand. Its search index lives in memory. Favorites and display titles live in `.callcapture/library.json` in your archive. Renaming a call keeps its original files and timestamps intact.

The default archive is the **CallCapture Recordings** folder in your Windows Documents folder. Use the tray commands to open the dated `Recordings\YYYY-MM-DD` and `Transcripts\YYYY-MM-DD` folders. If Documents is synchronized by another service, its sync settings apply.

Each MKV has a small black video placeholder and three audio tracks in order: the mix, your microphone, and call audio. By default the local CPU worker uses Whisper small.en on the mix, or on the microphone track in mic-only mode. It writes a UTF-8 TXT with the audio mode, segment start and end times, and a warning if a selected track has little signal. Existing Firefox recording receipts can still be transcribed. Recording and transcription use local files. Setup downloads the dependencies and model once. OBS or its plug-ins may perform their own update checks.

### Transcription preferences

Open **Settings > Preferences > Transcription**. Changes apply to newly started transcript jobs. Your original recordings and completed transcripts stay as they are.

- Enable track labels for timestamped **[Mic]** and **[Call audio]** lines. Separate transcription of each input can take longer. People sharing one input share a label. Echo or speakerphone audio can appear on both tracks.
- Enter up to 400 characters of local vocabulary hints for names, terms or brands. They can influence recognition but do not force spelling. The hints are stored in the local preferences file.
- English uses **small.en** by default. To use another language or automatic detection, choose **Download multilingual model** for a one-time, hash-verified Whisper base download from Hugging Face (about 148 MB). Select a language and save. The worker stays offline. Auto detection can be unreliable on short, mixed or quiet speech. The interface remains in English.

Whisper can miss speech or get names and numbers wrong. Check the recording before relying on a transcript. Saved calls wait for transcription in the background. After an interruption, reopen CallCapture to resume unfinished work. Use **Retry transcripts** after correcting an error. Use **Settings > More > Review interrupted recordings** to select a closed call and its original audio mode. CallCapture checks the media before queuing a transcript. If necessary it tries to rebuild the audio tracks in a separate file. Keep the original for review. Some truncated files cannot be recovered.

If a model file is missing or damaged, open PowerShell in the installed folder and run `.\venv\Scripts\python.exe .\app\install_model.py --destination .\model`. This command verifies each model file and fetches replacements from the pinned revision. Then choose **Retry transcripts**.

## Storage and recording quality

Use **Settings > Storage** to see app, recording and transcript sizes, free space and an estimate of remaining hours. File sizes are logical sizes before Windows compression. Recording time varies with the source and encoder. A low-space warning appears below 256 MiB. CallCapture blocks new recordings below 16 MiB on the recording or app drive. Always leave space for saving and transcription.

**Quality and location** offers Compact (96 kbps), Standard (128 kbps, default), or High (192 kbps) for each of the three audio tracks. Choose an existing folder above Recordings and Transcripts to switch archives. Quit and reopen the app for either change. Existing files stay where they are. To see earlier calls again, reselect their archive. Keep the archive outside the app folder. If the chosen folder is unavailable, reconnect it before opening CallCapture or confirm use of the original archive for that session.

### Optional cleanup

Choose the **Cleanup** tab in Storage. Both audio and text start at **Keep forever**. Choose separate periods of 30, 60, 90 or 180 days and use **Preview cleanup**. Only completed, eligible calls appear. Favorites, active jobs, unconfirmed calls, and transcripts flagged for audio review are protected. Recent changes can delay eligibility. Removing just a transcript intentionally leaves an audio-only entry and suppresses automatic regeneration.

- To recycle once, select rows and confirm the listed files. There is no automatic cleanup unless you explicitly enable it.
- **Turn on daily cleanup** covers all eligible files under those rules, including future matches and unselected rows. CallCapture checks while running and idle after you close Storage. Use **Turn off daily cleanup** to disable it. The rules belong to that archive.
- Cleanup needs a local fixed drive with hard links and a working Windows Recycle Bin. Unsupported or changed files are skipped. Items in the Bin still consume space. Restore items there before Windows empties it. Keep independent backups of important calls.

## Remove

Save or discard any active call, then choose **Quit** from the tray. Open `%LOCALAPPDATA%\CallCapture for Windows\Uninstall.cmd` and confirm removal. Your recording and transcript archive stays in its selected folder. Setup does not install a service or start recording at Windows sign-in.

## Project

For a status panel that monitors sources in an existing OBS setup, see the companion [OBS Mic Watch](https://github.com/Theskr142/obs-mic-watch).

To build the release ZIP and its checksum from source, run `py -3.12 build.py`. The Windows meter helper can be rebuilt from `capture/meter_bridge.c` with Zig using `capture/build-bridge.ps1`. The archive includes the helper source. [GPL-2.0-or-later license](LICENSE) · [Dependency and model credits](THIRD-PARTY.md)
