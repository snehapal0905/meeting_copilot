"""
Meeting Copilot - listens to your meeting audio, detects questions, and answers them.

How it works:
  1. Captures system audio (whatever plays through your speakers: Zoom/Meet/Teams)
     and your microphone, whichever devices are connected right now.
  2. Cuts the audio into utterances using silence detection.
  3. Transcribes each utterance with Groq Whisper.
  4. Sends recent transcript to a Groq LLM, which decides whether a question was
     asked and, if so, writes a short answer.
  5. Shows transcript + answers in a small always-on-top window.

Run:  python copilot.py            (system audio + your mic if one is connected)
      python copilot.py --no-mic   (system audio only)
"""

import argparse
import io
import json
import os
import queue
import threading
import time
import tkinter as tk
import tkinter.font
import wave
from collections import deque
from pathlib import Path
from tkinter import scrolledtext

import warnings

import numpy as np
import soundcard as sc

warnings.filterwarnings("ignore", message="data discontinuity in recording")
from groq import Groq

HERE = Path(__file__).parent

# ---------------- config ----------------
SAMPLE_RATE = 16000
BLOCK_SEC = 0.1                  # audio read size
SILENCE_RMS = 0.008              # below this = silence (tune with --threshold)
END_SILENCE_SEC = 0.9            # this much silence ends an utterance
MIN_UTTER_SEC = 0.8              # ignore blips shorter than this
MAX_UTTER_SEC = 25               # force-cut long monologues
ECHO_HOLD_SEC = 0.8              # mic stays deaf this long after speakers go quiet
STT_MODEL = os.getenv("STT_MODEL", "whisper-large-v3-turbo")
LLM_MODEL = os.getenv("LLM_MODEL", "openai/gpt-oss-120b")
CONTEXT_LINES = 12               # transcript lines the LLM sees


def load_env():
    env = HERE / ".env"
    if env.exists():
        for line in env.read_text(encoding="utf-8").splitlines():
            if "=" in line and not line.strip().startswith("#"):
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip().strip('"'))


def load_notes():
    """Optional background knowledge: put anything in notes.txt (agenda, project facts, your resume...)."""
    p = HERE / "notes.txt"
    return p.read_text(encoding="utf-8")[:12000] if p.exists() else ""


# ---------------- audio ----------------
def to_wav_bytes(audio: np.ndarray) -> bytes:
    pcm = (np.clip(audio, -1, 1) * 32767).astype(np.int16)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SAMPLE_RATE)
        w.writeframes(pcm.tobytes())
    return buf.getvalue()


class AudioWatcher:
    """Listens to EVERY output device (laptop speakers, wired / USB-C earphones,
    Bluetooth headphones and their 'Hands-Free' call mode) and keeps checking every
    few seconds, so devices plugged in or paired mid-meeting are picked up.
    It also follows whichever microphone Windows is using right now (laptop mic,
    headset, Bluetooth, USB), switching when you plug one in or change the default,
    and carries on with speakers only while no microphone is connected."""

    def __init__(self, out_q, threshold, use_mic, notify, every_sec=2.0):
        self.out_q, self.threshold, self.use_mic = out_q, threshold, use_mic
        self.notify, self.every = notify, every_sec
        self.active = {}            # device id -> (stop event, name)
        self.playing_until = 0.0    # mic ignores sound until then (speaker echo)
        self.stop = threading.Event()

    def start(self):
        threading.Thread(target=self._watch, daemon=True).start()

    def _launch(self, key, device, label, name):
        ev = threading.Event()
        self.active[key] = (ev, name)

        def run():
            try:
                if label == "Me":   # skip the mic while the meeting is playing
                    capture_loop(device, label, self.out_q, ev, self.threshold,
                                 muted=lambda: time.monotonic() < self.playing_until)
                else:
                    capture_loop(device, label, self.out_q, ev, self.threshold,
                                 on_sound=self._speakers_playing)
            except Exception:
                pass                # device unplugged / busy: watcher will retry
            finally:
                if self.active.get(key, (None,))[0] is ev:
                    self.active.pop(key, None)
                    if not ev.is_set():
                        self.notify(f"[audio] lost: {name}")

        threading.Thread(target=run, daemon=True).start()
        self.notify(f"[audio] listening: {name}")

    def _speakers_playing(self):
        self.playing_until = time.monotonic() + ECHO_HOLD_SEC

    def _drop(self, key):
        ev, name = self.active.pop(key)
        ev.set()
        self.notify(f"[audio] stopped: {name}")

    def _watch(self):
        while not self.stop.is_set():
            try:
                wanted = {}
                for spk in sc.all_speakers():
                    wanted["out:" + spk.id] = ("Meeting", spk.name, spk.id, True)
                if self.use_mic:
                    try:
                        m = sc.default_microphone()
                    except Exception:
                        m = None        # no microphone connected right now
                    if m is not None:
                        wanted["mic:" + m.id] = ("Me", m.name, m.id, False)
                for key in [k for k in self.active if k not in wanted]:
                    self._drop(key)
                for key, (label, name, dev_id, loop) in wanted.items():
                    if key not in self.active:
                        dev = sc.get_microphone(dev_id, include_loopback=loop)
                        self._launch(key, dev, label, ("🎙 " if label == "Me" else "🔊 ") + name)
            except Exception as e:
                self.notify(f"[audio] device check failed: {e}")
            self.stop.wait(self.every)
        for key in list(self.active):
            self.active.pop(key)[0].set()


def capture_loop(device, label, out_q, stop, threshold, on_sound=None, muted=None):
    """Read audio from one device, split on silence, push (label, audio) utterances.
    on_sound() is called for every loud block; while muted() is true everything
    heard is thrown away (used to keep speaker echo out of the mic)."""
    frames = int(SAMPLE_RATE * BLOCK_SEC)
    chunks, silent_for, speaking = [], 0.0, False
    with device.recorder(samplerate=SAMPLE_RATE, channels=1) as rec:
        while not stop.is_set():
            block = rec.record(numframes=frames).flatten()
            rms = float(np.sqrt(np.mean(block ** 2))) if block.size else 0.0
            if muted is not None and muted():
                chunks, silent_for, speaking = [], 0.0, False
                continue
            if on_sound is not None and rms > threshold:
                on_sound()
            if rms > threshold:
                speaking, silent_for = True, 0.0
                chunks.append(block)
            elif speaking:
                chunks.append(block)
                silent_for += BLOCK_SEC
            dur = len(chunks) * BLOCK_SEC
            if speaking and (silent_for >= END_SILENCE_SEC or dur >= MAX_UTTER_SEC):
                if dur - silent_for >= MIN_UTTER_SEC:
                    out_q.put((label, np.concatenate(chunks)))
                chunks, silent_for, speaking = [], 0.0, False


# ---------------- brain ----------------
SYSTEM_PROMPT = """You are a live meeting copilot. You receive the latest lines of a meeting transcript
(speech-to-text, so expect small errors). Look ONLY at the LAST line.

If the last line (possibly combined with the line before it) contains a real question or a request
someone expects an answer to, answer it. Ignore greetings, small talk ("how are you?"),
rhetorical questions, and "can you hear me?" type checks.

Reply ONLY with JSON:
{"is_question": true/false, "question": "<cleaned-up question>", "answer": "<answer>"}

Answer rules: be direct and correct, 1-4 short sentences or up to 4 bullet points, phrased so the
user can say it out loud. Use the background notes when relevant. If you genuinely don't know a
fact (e.g. something private to the team), say what you'd need to check instead of inventing it.
Reply in the same language the question was asked in (Hinglish in Roman script if Hinglish)."""


class Brain:
    def __init__(self, notes):
        self.client = Groq()
        self.notes = notes
        self.history = deque(maxlen=CONTEXT_LINES)
        self.last_question = ""

    def transcribe(self, audio):
        r = self.client.audio.transcriptions.create(
            file=("utt.wav", to_wav_bytes(audio)), model=STT_MODEL, temperature=0.0
        )
        text = (r.text or "").strip()
        # Whisper hallucinates these on near-silence
        junk = {"thank you.", "thanks for watching.", "you", "bye.", ".", ""}
        return "" if text.lower() in junk else text

    def check(self, speaker, text):
        self.history.append(f"{speaker}: {text}")
        user = ""
        if self.notes:
            user += f"BACKGROUND NOTES:\n{self.notes}\n\n"
        user += "TRANSCRIPT:\n" + "\n".join(self.history)
        r = self.client.chat.completions.create(
            model=LLM_MODEL,
            messages=[{"role": "system", "content": SYSTEM_PROMPT},
                      {"role": "user", "content": user}],
            response_format={"type": "json_object"},
            temperature=0.3,
            max_tokens=1500,
            **({"reasoning_effort": "low"} if "gpt-oss" in LLM_MODEL else {}),
        )
        data = json.loads(r.choices[0].message.content)
        if not data.get("is_question"):
            return None
        q = data.get("question", "").strip()
        if q and q.lower() == self.last_question.lower():
            return None
        self.last_question = q
        return q, data.get("answer", "").strip()

    def ask(self, question):
        """Manual question typed into the box."""
        self.history.append(f"Me (typed): {question}")
        return self.check("Me (typed)", question) or (question, "(No answer - rephrase as a question)")


# ---------------- stealth (Windows) ----------------
def hide_from_screen_share(root):
    """Window stays visible to you but is left out of screen shares, recordings
    and screenshots (Windows 10 2004+). Also removes the taskbar button."""
    import ctypes
    from ctypes import wintypes
    user32 = ctypes.windll.user32
    root.update_idletasks()
    hwnd = user32.GetParent(root.winfo_id()) or root.winfo_id()

    WDA_EXCLUDEFROMCAPTURE = 0x11
    ok = user32.SetWindowDisplayAffinity(wintypes.HWND(hwnd), WDA_EXCLUDEFROMCAPTURE)

    # tool window = no taskbar button, not in Alt+Tab
    GWL_EXSTYLE, WS_EX_TOOLWINDOW, WS_EX_APPWINDOW = -20, 0x80, 0x40000
    style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
    user32.SetWindowLongW(hwnd, GWL_EXSTYLE, (style | WS_EX_TOOLWINDOW) & ~WS_EX_APPWINDOW)
    root.withdraw()
    root.deiconify()   # re-show so the new style takes effect
    return bool(ok)


# ---------------- dodge the cursor (Windows) ----------------
def start_dodging(root, interval_ms=80, margin=12):
    """When the mouse pointer enters the window, jump to the screen corner farthest
    from it. Hold Ctrl to stop dodging (to scroll, select text or type)."""
    import ctypes
    from ctypes import wintypes
    user32 = ctypes.windll.user32
    root.update_idletasks()
    hwnd = user32.GetParent(root.winfo_id()) or root.winfo_id()

    class MONITORINFO(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT),
                    ("rcWork", wintypes.RECT), ("dwFlags", wintypes.DWORD)]

    VK_CONTROL, MONITOR_DEFAULTTONEAREST = 0x11, 2
    SWP_NOSIZE, SWP_NOZORDER, SWP_NOACTIVATE = 0x1, 0x4, 0x10

    def tick():
        try:
            pt, rect = wintypes.POINT(), wintypes.RECT()
            user32.GetCursorPos(ctypes.byref(pt))
            user32.GetWindowRect(hwnd, ctypes.byref(rect))
            inside = rect.left <= pt.x < rect.right and rect.top <= pt.y < rect.bottom
            ctrl_held = user32.GetAsyncKeyState(VK_CONTROL) & 0x8000
            mouse_down = user32.GetAsyncKeyState(0x01) & 0x8000      # dragging / resizing
            on_titlebar = pt.y < rect.top + App.TITLE_H                 # buttons + drag area
            on_grip = pt.x >= rect.right - 22 and pt.y >= rect.bottom - 22
            if inside and not (ctrl_held or mouse_down or on_titlebar or on_grip):
                # corners of the work area (screen minus taskbar) of the window's monitor
                mi = MONITORINFO(cbSize=ctypes.sizeof(MONITORINFO))
                user32.GetMonitorInfoW(user32.MonitorFromWindow(hwnd, MONITOR_DEFAULTTONEAREST),
                                       ctypes.byref(mi))
                wa = mi.rcWork
                w, h = rect.right - rect.left, rect.bottom - rect.top
                xs = (wa.left + margin, wa.right - w - margin)
                ys = (wa.top + margin, wa.bottom - h - margin)
                best = None
                for x in xs:
                    for y in ys:
                        if x <= pt.x < x + w and y <= pt.y < y + h:
                            continue  # cursor would still be on it
                        d = (x + w / 2 - pt.x) ** 2 + (y + h / 2 - pt.y) ** 2
                        if best is None or d > best[0]:
                            best = (d, x, y)
                if best:
                    user32.SetWindowPos(hwnd, 0, int(best[1]), int(best[2]), 0, 0,
                                        SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE)
        except Exception as e:
            print("dodge error:", e)
        root.after(interval_ms, tick)

    root.after(interval_ms, tick)


# ---------------- global hotkeys (Windows) ----------------
def start_hotkeys(root):
    """Ctrl+Shift+Q = quit, Ctrl+Shift+H = hide/show. Work from any app."""
    import ctypes
    from ctypes import wintypes
    user32 = ctypes.windll.user32
    MOD = 0x2 | 0x4 | 0x4000          # Ctrl + Shift, no auto-repeat
    QUIT, TOGGLE = 1, 2
    pressed = queue.Queue()

    def listen():
        ok_q = user32.RegisterHotKey(None, QUIT, MOD, ord("Q"))
        ok_h = user32.RegisterHotKey(None, TOGGLE, MOD, ord("H"))
        if not (ok_q and ok_h):
            print("hotkey registration failed (another app may use Ctrl+Shift+Q/H)")
        msg = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            if msg.message == 0x0312:      # WM_HOTKEY
                pressed.put(msg.wParam)

    threading.Thread(target=listen, daemon=True).start()

    def poll():
        while not pressed.empty():
            key = pressed.get()
            if key == QUIT:
                root.destroy()
                return
            if key == TOGGLE:
                if root.state() == "withdrawn":
                    root.deiconify()
                    root.attributes("-topmost", True)
                else:
                    root.withdraw()
        root.after(100, poll)

    root.after(100, poll)


# ---------------- UI ----------------
class App:
    def __init__(self, root, brain, utter_q):
        self.root, self.brain, self.utter_q = root, brain, utter_q
        self.ui_q = queue.Queue()
        self.paused = False

        root.title("Meeting Copilot")
        root.geometry("460x640+40+40")
        root.overrideredirect(True)          # custom title bar below
        root.attributes("-topmost", True)
        root.configure(bg="#111", highlightthickness=1, highlightbackground="#333")
        self._build_titlebar()

        top = tk.Frame(root, bg="#111")
        top.pack(fill="x", padx=8, pady=(8, 4))
        self.status = tk.Label(top, text="● Listening", fg="#4ade80", bg="#111",
                               font=("Segoe UI", 10, "bold"))
        self.status.pack(side="left")
        tk.Button(top, text="Clear", command=self.clear, bg="#222", fg="#ddd",
                  relief="flat").pack(side="right", padx=2)
        self.pause_btn = tk.Button(top, text="Pause", command=self.toggle, bg="#222",
                                   fg="#ddd", relief="flat")
        self.pause_btn.pack(side="right", padx=2)

        tk.Label(root, text="ANSWERS", fg="#888", bg="#111",
                 font=("Segoe UI", 8, "bold")).pack(anchor="w", padx=8)
        self.answers = scrolledtext.ScrolledText(root, wrap="word", height=18, bg="#1a1a1a",
                                                 fg="#eee", font=("Segoe UI", 11),
                                                 relief="flat", padx=8, pady=6)
        self.answers.pack(fill="both", expand=True, padx=8)
        self.answers.tag_config("q", foreground="#facc15", font=("Segoe UI", 11, "bold"))
        self.answers.tag_config("a", foreground="#f5f5f5")

        tk.Label(root, text="LIVE TRANSCRIPT", fg="#888", bg="#111",
                 font=("Segoe UI", 8, "bold")).pack(anchor="w", padx=8, pady=(6, 0))
        self.trans = scrolledtext.ScrolledText(root, wrap="word", height=8, bg="#1a1a1a",
                                               fg="#9ca3af", font=("Segoe UI", 9),
                                               relief="flat", padx=8, pady=6)
        self.trans.pack(fill="x", padx=8)

        self.entry = tk.Entry(root, bg="#222", fg="#eee", insertbackground="#eee",
                              relief="flat", font=("Segoe UI", 10))
        self.entry.pack(fill="x", padx=8, pady=8, ipady=5)
        self.entry.insert(0, "Type a question + Enter")
        self.entry.bind("<FocusIn>", lambda e: self.entry.delete(0, "end"))
        self.entry.bind("<Return>", self.typed)

        threading.Thread(target=self.worker, daemon=True).start()
        root.after(100, self.drain)

    def worker(self):
        while True:
            speaker, audio = self.utter_q.get()
            if self.paused:
                continue
            try:
                text = self.brain.transcribe(audio)
                if not text:
                    continue
                self.ui_q.put(("t", f"{speaker}: {text}"))
                hit = self.brain.check(speaker, text)
                if hit:
                    self.ui_q.put(("qa", hit))
            except Exception as e:
                self.ui_q.put(("t", f"[error] {e}"))

    def typed(self, _):
        q = self.entry.get().strip()
        self.entry.delete(0, "end")
        if not q:
            return
        def run():
            try:
                self.ui_q.put(("qa", self.brain.ask(q)))
            except Exception as e:
                self.ui_q.put(("t", f"[error] {e}"))
        threading.Thread(target=run, daemon=True).start()

    def drain(self):
        while not self.ui_q.empty():
            kind, payload = self.ui_q.get()
            if kind == "t":
                self.trans.insert("end", payload + "\n")
                self.trans.see("end")
            else:
                q, a = payload
                self.answers.insert("end", f"Q: {q}\n", "q")
                self.answers.insert("end", f"{a}\n\n", "a")
                self.answers.see("end")
                with open(HERE / "meeting_log.md", "a", encoding="utf-8") as f:
                    f.write(f"**Q ({time.strftime('%H:%M')}):** {q}\n\n{a}\n\n")
        self.root.after(100, self.drain)

    # ---- custom title bar: minimize / maximize-restore / close ----
    TITLE_H = 32

    def _build_titlebar(self):
        root = self.root
        icons = "Segoe Fluent Icons" if "Segoe Fluent Icons" in tk.font.families() \
            else "Segoe MDL2 Assets"
        bar = tk.Frame(root, bg="#202020", height=self.TITLE_H)
        bar.pack(fill="x", side="top")
        bar.pack_propagate(False)
        title = tk.Label(bar, text="  Meeting Copilot", fg="#ccc", bg="#202020",
                         font=("Segoe UI", 9))
        title.pack(side="left")

        def btn(glyph, cmd, hover):
            b = tk.Label(bar, text=glyph, fg="#ddd", bg="#202020", width=6,
                         font=(icons, 8), cursor="arrow")
            b.pack(side="right", fill="y")
            b.bind("<Enter>", lambda e: b.config(bg=hover, fg="#fff"))
            b.bind("<Leave>", lambda e: b.config(bg="#202020", fg="#ddd"))
            b.bind("<ButtonRelease-1>", lambda e: cmd())
            return b

        btn("", root.destroy, "#c42b1c")                 # X  close
        self.max_btn = btn("", self.toggle_max, "#3a3a3a")  # ▢ maximize
        btn("", self.minimize, "#3a3a3a")                # − minimize

        # drag the window by its title bar
        def press(e):
            self._drag = (e.x_root - root.winfo_x(), e.y_root - root.winfo_y())
        def move(e):
            if self._maxed:
                return
            root.geometry(f"+{e.x_root - self._drag[0]}+{e.y_root - self._drag[1]}")
        for w in (bar, title):
            w.bind("<ButtonPress-1>", press)
            w.bind("<B1-Motion>", move)
            w.bind("<Double-Button-1>", lambda e: self.toggle_max())
        self._maxed, self._normal_geo = False, None

        # resize grip, bottom-right corner
        grip = tk.Label(root, text="◢", fg="#555", bg="#111", cursor="size_nw_se",
                        font=("Segoe UI", 9))
        grip.place(relx=1.0, rely=1.0, anchor="se")
        def grip_press(e):
            self._grip = (e.x_root, e.y_root, root.winfo_width(), root.winfo_height())
        def grip_move(e):
            x0, y0, w0, h0 = self._grip
            root.geometry(f"{max(320, w0 + e.x_root - x0)}x{max(300, h0 + e.y_root - y0)}")
        grip.bind("<ButtonPress-1>", grip_press)
        grip.bind("<B1-Motion>", grip_move)

    def minimize(self):
        # no taskbar button (hidden from screen share), so minimize = hide.
        # Bring it back with Ctrl+Shift+H.
        self.root.withdraw()

    def toggle_max(self):
        import ctypes
        from ctypes import wintypes
        root = self.root
        if self._maxed:
            root.geometry(self._normal_geo)
            self.max_btn.config(text="")
        else:
            self._normal_geo = root.geometry()
            wa = wintypes.RECT()
            ctypes.windll.user32.SystemParametersInfoW(0x30, 0, ctypes.byref(wa), 0)  # work area
            root.geometry(f"{wa.right - wa.left}x{wa.bottom - wa.top}+{wa.left}+{wa.top}")
            self.max_btn.config(text="")
        self._maxed = not self._maxed

    def toggle(self):
        self.paused = not self.paused
        self.status.config(text="❚❚ Paused" if self.paused else
                           getattr(self, "listen_text", "● Listening"),
                           fg="#f87171" if self.paused else "#4ade80")
        self.pause_btn.config(text="Resume" if self.paused else "Pause")

    def clear(self):
        self.answers.delete("1.0", "end")
        self.trans.delete("1.0", "end")


def main():
    import sys
    if sys.stderr is None:  # launched with pythonw: keep errors in a file
        sys.stderr = sys.stdout = open(HERE / "error_log.txt", "a", encoding="utf-8", buffering=1)
    ap = argparse.ArgumentParser(description="Meeting Copilot")
    ap.add_argument("--no-mic", action="store_true",
                    help="do NOT listen to your microphone (only meeting audio)")
    ap.add_argument("--mic", action="store_true", help=argparse.SUPPRESS)  # old flag, now default
    ap.add_argument("--threshold", type=float, default=SILENCE_RMS,
                    help="silence level; raise it if background noise keeps triggering")
    ap.add_argument("--visible", action="store_true",
                    help="do NOT hide the window from screen sharing")
    ap.add_argument("--no-dodge", action="store_true",
                    help="do NOT move the window away when the mouse comes over it")
    args = ap.parse_args()

    load_env()
    if not os.getenv("GROQ_API_KEY"):
        raise SystemExit("GROQ_API_KEY missing - put it in .env next to copilot.py")

    utter_q = queue.Queue()
    root = tk.Tk()
    app = App(root, Brain(load_notes()), utter_q)
    watcher = AudioWatcher(utter_q, args.threshold, not args.no_mic,
                           notify=lambda m: app.ui_q.put(("t", m)))
    watcher.start()
    if not args.visible:
        hidden = hide_from_screen_share(root)
        app.status.config(text=("● Listening · hidden from share" if hidden
                                else "● Listening · NOT hidden (old Windows?)"))
        app.listen_text = app.status.cget("text")
    if not args.no_dodge:
        start_dodging(root)
    start_hotkeys(root)
    try:
        root.mainloop()
    finally:
        watcher.stop.set()


if __name__ == "__main__":
    main()
