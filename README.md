# Meeting Copilot

A desktop assistant that listens to your online meetings (Zoom, Google Meet, Teams), detects when someone asks a question, and shows a short answer in a small always-on-top window, in about 1–2 seconds.

## Features

- **Listens to meeting audio** through Windows loopback capture. Your microphone is optional (`--mic`).
- **Works with any headphones:** laptop speakers, 3.5 mm earphones, USB-C earphones, and Bluetooth headphones or AirPods, including their "Hands-Free" call mode. It listens to every output device at once and picks up devices you plug in or connect mid-meeting. With `--mic`, it follows whichever mic is currently the Windows default.
- **Fast transcription** with Groq Whisper (`whisper-large-v3-turbo`).
- **Detects questions** with an LLM (`openai/gpt-oss-120b`) and skips small talk such as "can you hear me?".
- **Background notes:** put your agenda or project facts in `notes.txt` and answers will use them.
- **Hidden from screen sharing:** you can see the window, but it doesn't appear in screen shares, recordings or screenshots, and it has no taskbar button.
- **Moves out of the way:** when your mouse pointer comes over the window, it jumps to the screen corner farthest from the pointer. Hold **Ctrl** to keep it in place so you can scroll or type.
- **Windows-style title bar** with **−** (minimize; bring it back with Ctrl+Shift+H), **▢** (maximize / restore, or double-click the title bar) and **✕** (close). Drag the title bar to move the window and the ◢ corner to resize it. The window doesn't move away from the mouse while it's on the title bar.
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
| `run.bat` | Meeting audio (other people) **and** your microphone, picked up automatically |
| `python copilot.py --no-mic` | Meeting audio only |
| `python copilot.py --visible` | Same as `run.bat`, but the window shows in screen shares |
| `python copilot.py --no-dodge` | Same as `run.bat`, but the window doesn't move away from the mouse |
| `python copilot.py --threshold 0.02` | Use a higher value if background noise keeps triggering it |

## Notes

- Speakers, headphones and microphones are found automatically and re-checked every 2 seconds. Plug in a headset or connect Bluetooth mid-meeting and it switches to that mic, and with no mic connected it keeps listening to meeting audio. Your own speech shows as `Me:` in the transcript.
- While meeting audio is playing (and for 0.8 s after), the microphone is ignored, so the meeting coming out of laptop speakers isn't heard twice. Speak after the other person finishes and your question is picked up.
- The live transcript shows lines like `[audio] listening: Headphones (AirPods)` when a device is connected or removed.
- Hiding from screen shares needs Windows 10 version 2004 or newer.
- Your mouse pointer is still visible to others if you move it over the window.
