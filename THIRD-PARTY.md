# Software and model credits

CallCapture for Windows is licensed under GPL-2.0-or-later. The source for its Windows meter helper, build script and [MinGW runtime notice](capture/MINGW-NOTICE.txt) are included alongside the DLL. The official OBS archive, Python wheels and speech model are downloaded directly from their distributors when you select **Download and install**.

| Component | Use | Upstream license or terms |
| --- | --- | --- |
| OBS Studio 33.0.1 | Dedicated portable recorder | [OBS source and GPL terms](https://github.com/obsproject/obs-studio/tree/33.0.1) |
| Python 3.12 x64 | User-installed runtime, including Tk | [Python license](https://docs.python.org/3.12/license.html) |
| faster-whisper and CTranslate2 | Local CPU inference | [faster-whisper MIT license](https://github.com/SYSTRAN/faster-whisper/blob/master/LICENSE), [CTranslate2 MIT license](https://github.com/OpenNMT/CTranslate2/blob/master/LICENSE) |
| Whisper small.en, converted by SYSTRAN | English speech recognition | [Pinned model and model card](https://huggingface.co/Systran/faster-whisper-small.en/tree/d1d751a5f8271d482d14ca55d9e2deeebbae577f), [OpenAI Whisper MIT license](https://github.com/openai/whisper/blob/main/LICENSE) |
| Whisper base, converted by SYSTRAN | Optional multilingual transcription, downloaded only by request | [Pinned model and model card](https://huggingface.co/Systran/faster-whisper-base/tree/ebe41f70d5b6dfa9166e2c581c45c9c0cfc57b66), [OpenAI Whisper MIT license](https://github.com/openai/whisper/blob/main/LICENSE) |
| PyAV and FFmpeg | Read audio tracks and decode audio on the PC | [PyAV BSD license](https://github.com/PyAV-Org/PyAV/blob/master/LICENSE.txt), [FFmpeg licensing](https://ffmpeg.org/legal.html) |
| Pillow and pystray | Windows tray icon and drawing | [Pillow license](https://github.com/python-pillow/Pillow/blob/main/LICENSE), [pystray license](https://github.com/moses-palmer/pystray/blob/master/COPYING.LGPL) |

`requirements-win-x64.txt` records the exact Python wheels used by setup. The upstream PyAV wheel contains FFmpeg and codec components under their respective licenses. Setup leaves upstream package metadata and supplied notices intact. OBS and Firefox are independent projects.
