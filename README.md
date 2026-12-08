# Meeting Copilot

A desktop assistant that listens to your online meetings (Zoom, Google Meet, Teams), detects when someone asks a question, and shows a short answer in a small always-on-top window, in about 1–2 seconds.

## Features

- **Listens to meeting audio** from your speakers through Windows loopback capture. Your microphone is optional (`--mic`).
- **Fast transcription** with Groq Whisper (`whisper-large-v3-turbo`).
- **Detects questions** with an LLM (`openai/gpt-oss-120b`) and skips small talk such as "can you hear me?".
- **Background notes:** put your agenda or project facts in `notes.txt` and answers will use them.
- **Hidden from screen sharing:** you can see the window, but it doesn't appear in screen shares, recordings or screenshots, and it has no taskbar button.
- **Moves out of the way:** when your mouse pointer comes over the window, it jumps to the screen corner farthest from the pointer. Hold **Ctrl** to keep it in place so you can scroll or type.
- **Keyboard shortcuts** that work from any app: **Ctrl+Shift+Q** closes the copilot and **Ctrl+Shift+H** hides or shows it. You can also hold **Ctrl** and click the X.
- **Type a question** into the input box to ask it yourself.
- **Answers are saved** to `meeting_log.md`.

## How it works

```
speaker audio ──► silence-based splitting ──► Groq Whisper (speech-to-text)
                                                    │
                     always-on-top window ◄── LLM: "was a question asked?" + answer
```

## Setup (Windows)

```bash
pip install -r requirements.txt
copy .env.example .env      # then paste your Groq API key into .env
```

## Run

| Command | What it listens to |
|---|---|
| `run.bat` | Meeting audio (other people) |
| `run-with-mic.bat` | Meeting audio + your microphone |
| `python copilot.py --visible` | Same as `run.bat`, but the window shows in screen shares |
| `python copilot.py --no-dodge` | Same as `run.bat`, but the window doesn't move away from the mouse |
| `python copilot.py --threshold 0.02` | Use a higher value if background noise keeps triggering it |

## Notes

- It hears the default output device only. Set your headset as the default if you use one.
- Hiding from screen shares needs Windows 10 version 2004 or newer.
- Your mouse pointer is still visible to others if you move it over the window.
