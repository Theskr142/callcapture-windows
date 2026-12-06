# CallCapture for Windows

Record a call with permission, watch your microphone and Firefox levels, and save a timestamped English transcript on your PC. A Windows tray icon and a small recording panel show when capture is active.

## Install

1. Use **Windows 11 x64** or **Windows 10 x64 22H2**, a Direct3D 11-capable graphics adapter, a working Windows audio input and at least 3 GB of free space for setup. Leave additional space for calls. Install **64-bit Python 3.12** with Tcl/Tk, pip and the Windows launcher. Keep that Python installation available. If setup reports a missing Visual C++ runtime, install the Microsoft x64 redistributable. [Python for Windows](https://www.python.org/downloads/windows/) · [Microsoft Visual C++ x64 runtime](https://aka.ms/vs/17/release/vc_redist.x64.exe)
2. Download the Windows x64 ZIP and its SHA-256 file. In PowerShell, run `Get-FileHash .\CallCapture-for-Windows-0.1.0-x64.zip` and compare its hash with the checksum file. Use **Extract All**. [Windows release](https://github.com/Theskr142/callcapture-windows/releases/latest)
3. Open the extracted folder and double-click **Setup.cmd**. Choose whether you want a Start menu shortcut, then select **Download and install**. Setup fetches a dedicated portable OBS Studio, hash-checked Python packages and an English speech model. The per-user install goes in `%LOCALAPPDATA%\CallCapture for Windows`. The release is unsigned.
4. Select **Open CallCapture**. For later sessions use the Start menu shortcut or **Start CallCapture.cmd** in the installed folder. The first launch opens the status panel. Wait for **Ready**.

If Windows shuts down during setup and the next attempt reports an existing destination, inspect the installation folder, move the incomplete folder aside and run setup again. Setup always uses a new destination.

## Record a call

Get permission to record from everyone on the call before you start. Select the input you want under **Windows Settings → System → Sound → Input**, check the Windows microphone meter, and allow microphone access for desktop apps. The recorder uses the Windows default input.

| Control | What it does |
| --- | --- |
| Start / Save or **F5** | Start microphone preflight. Wait for **Recording**, then speak. Press again to save. |
| Discard or **F4** | Cancel preflight or discard the active recording. The discarded call is excluded from transcription. |
| Global shortcuts checkbox | Opt in to F5 and F4 across apps while CallCapture is running. Turn shortcuts off to return the keys to other apps. If Windows reports a conflict, the panel buttons still work. |
| Tray icon | Reopen the panel, find recordings and transcripts, retry failed transcription or quit. |

Choose the audio mode **before starting each call**.

- **Microphone + Firefox** captures your default input and Firefox application audio. Open Firefox for the call and mute other tabs and windows. Any other audible Firefox tab can be included. Check the Firefox meter while the other person speaks. Use headphones to reduce audio picked up twice.
- **Microphone only** is for a speakerphone or an in-person conversation. Position the microphone so it can hear everyone. Firefox is excluded.

During a recording the panel shows elapsed time, separate levels and microphone warnings. A moving meter confirms signal reached the recorder. Listen to a short sample when setting up a new device.

## Recordings and transcripts

The default archive is the **CallCapture Recordings** folder in your Windows Documents folder. Use the tray commands to open the dated `Recordings\YYYY-MM-DD` and `Transcripts\YYYY-MM-DD` folders. If Documents is synchronized by another service, its sync settings apply.

Each MKV has a small black video placeholder and three audio tracks in order: the mix, your microphone, and Firefox. The Firefox track is silent in microphone-only mode. The local CPU worker uses Whisper small.en on the mix for a Firefox call or on the microphone track for a mic-only call. It writes a UTF-8 TXT with segment start and end times. Recording and transcription use local files. Setup downloads the dependencies and model once. OBS or its plug-ins may perform their own update checks.

Whisper can miss speech or get names and numbers wrong. Check the recording before relying on a transcript. Saved calls wait for transcription in the background. After an interruption, reopen CallCapture to resume unfinished work. Use **Retry transcripts** after correcting an error. An MKV interrupted before OBS confirmed a save stays in the archive for manual review.

If a model file is missing or damaged, open PowerShell in the installed folder and run `.\venv\Scripts\python.exe .\app\install_model.py --destination .\model`. This command verifies each model file and fetches replacements from the pinned revision. Then choose **Retry transcripts**.

## Remove

Save or discard any active call, then choose **Quit** from the tray. Open `%LOCALAPPDATA%\CallCapture for Windows\Uninstall.cmd` and confirm removal. Your recording and transcript archive stays in Documents. Setup does not install a service or start recording at Windows sign-in.

## Project

For a status panel that monitors sources in an existing OBS setup, see the companion [OBS Mic Watch](https://github.com/Theskr142/obs-mic-watch).

To build the release ZIP and its checksum from source, run `py -3.12 build.py`. The Windows meter helper can be rebuilt from `capture/meter_bridge.c` with Zig using `capture/build-bridge.ps1`. The archive includes the helper source. [GPL-2.0-or-later license](LICENSE) · [Dependency and model credits](THIRD-PARTY.md)
