# Offline Voice Assistant

A local Windows voice-assistant prototype built with Python, Vosk, Tkinter, offline text-to-speech, and optional Whisper support for multilingual speech recognition.

## Project Status

This project is experimental. It did **not** work the way I originally wanted it to: voice-command reliability, Urdu speech recognition, and hands-free task execution still need more tuning and testing on real microphone hardware. The codebase is being kept as a transparent prototype and learning project rather than presented as a finished assistant.

## Features

- Local/offline English speech recognition with Vosk
- Optional local Whisper backend for Urdu/multilingual speech recognition
- Offline text-to-speech through Windows-compatible TTS
- Tkinter dashboard with logs, microphone selector, mic meter, and diagnostics
- Push-to-talk and continuous listening modes
- English, Roman Urdu, and Urdu-script intent examples
- Basic system commands:
  - open Chrome, VS Code, Notepad, Calculator, File Explorer
  - close active window
  - close selected apps
  - open files/folders by fuzzy name search
  - take screenshots
  - play/pause media and adjust volume
  - tell time/date and show system info

## Requirements

- Windows
- Python 3.10+
- A working microphone
- A local Vosk English model folder
- Optional: local Whisper model file for Urdu/multilingual speech

## Setup

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

Optional DNN/multilingual dependencies:

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-dnn.txt
```

Download a Vosk English model and place it at:

```text
models/vosk-model-small-en-us-0.15
```

For Urdu/multilingual voice recognition, install the optional dependencies and download a Whisper model into:

```text
models/whisper/tiny.pt
```

The app includes a **Download Urdu Model** button, but model downloads can fail or be slow on unstable connections.

## Run

```powershell
.\.venv\Scripts\python.exe offline_voice_assistant.py
```

Or on Windows:

```powershell
.\run_voice_assistant.bat
```

## Diagnostics

Check installed libraries, models, TTS, and audio devices:

```powershell
.\.venv\Scripts\python.exe offline_voice_assistant.py --diagnostics
```

Run a microphone recording test:

```powershell
.\.venv\Scripts\python.exe offline_voice_assistant.py --diagnostics --mic-test
```

Run intent/self checks:

```powershell
.\.venv\Scripts\python.exe offline_voice_assistant.py --self-test
```

## Voice Command Tips

- Use **Push To Talk** first while testing.
- Use **Mic Meter** to confirm the assistant is receiving audio.
- If the mic meter does not move, choose another microphone device and click **Apply Mic**.
- If English voice commands work but Urdu does not, the Whisper model is probably missing.
- If TTS does not speak, check Windows output device, speaker volume, and installed voices.

## Privacy

The assistant is designed to run locally. Generated files such as logs, memory, screenshots, models, and cache data are ignored by git.

## Known Limitations

- Urdu speech recognition requires Whisper model weights downloaded locally.
- The assistant does not yet have a full conversation model.
- File search is intentionally limited to configured folders.
- App closing is limited to known/whitelisted processes.
- Voice reliability depends heavily on microphone quality, Windows permissions, and background noise.
