# Jarvis — local gesture and voice desktop assistant

Control your computer with hand gestures and spoken commands, using nothing but
the built-in webcam and microphone. Everything runs locally: the models live on
disk, no audio or video leaves the machine, and there is no cloud service or web
front-end anywhere in the stack.

Double clap to wake it up, and it greets you. Double clap again and it says
goodbye.

- **Move the cursor** with your index finger
- **Pinch** to click, hold the pinch to drag
- **Two fingers** to scroll, **swipe** to switch workspaces
- **Speak** commands: "open terminal", "new tab", "close LinkedIn", "type hello world"

---

## Documentation

Full documentation is in [`docs/`](docs/):

| Document | Covers |
|---|---|
| [Project Overview](docs/01-project-overview.md) | What it does, design principles, status |
| [System Architecture](docs/02-system-architecture.md) | Threads, data flow, action pipeline |
| [Code Architecture](docs/03-code-architecture.md) | Module walkthrough, extension points |
| [Tech Stack](docs/04-tech-stack.md) | Every library and why it was chosen |
| [Algorithms & Logic](docs/05-algorithms.md) | Cursor smoothing, pinch/clap detection, head pose |
| [Running on Linux](docs/06-running-on-linux.md) | Fedora setup, step by step |
| [Running on Windows](docs/07-running-on-windows.md) | Windows 11 setup, step by step |
| [Troubleshooting](docs/08-troubleshooting.md) | Symptom → cause → fix |
| [Future: AI Assistant](docs/09-future-ai-assistant.md) | Question-answering design sketch |

## Platform support

| | Status |
|---|---|
| **Fedora 43 / GNOME (Wayland)** | Primary target — developed and verified here |
| **Fedora / GNOME (X11)** | Works; the uinput path is session-agnostic |
| **Windows 11** | Implemented behind the same interface, **not tested** |

### Why this does not use pyautogui on Linux

Most gesture-control tutorials reach for `pyautogui` or `pynput`. On a Wayland
session neither one works: both drive input through the X11 `XTEST` extension,
and Wayland deliberately has no equivalent — a client cannot synthesise input
for other clients. Worse, they usually fail *silently*, because XWayland is
running and `DISPLAY` is set, so the calls succeed and simply do nothing. And on
Fedora 43 the usual escape hatch is gone too: the GNOME X11 session was removed,
so `/usr/share/xsessions/` is empty and there is nothing to fall back to.

Jarvis instead creates **virtual input devices in the kernel** through
`/dev/uinput`. The compositor receives those events via libinput exactly as if
they came from a real keyboard and mouse, so both cursor control and GNOME's own
keyboard shortcuts work normally. This is the same mechanism `ydotool` uses. It
costs one privileged setup step, described below.

### Why this does not use `mediapipe.solutions.hands`

That API no longer exists. MediaPipe 1.0 removed the legacy `solutions` package
(along with its protobuf dependency) in favour of **MediaPipe Tasks**. Jarvis
uses `mediapipe.tasks.python.vision.GestureRecognizer`, which returns the 21
hand landmarks *and* a pre-trained gesture label in a single inference — so
open-palm, fist, victory and thumbs-up come for free, and the rest (pinch,
clap, swipe) are derived from the landmarks.

---

## Setup

### 1. System packages

**Fedora:**

```bash
sudo dnf install python3-tkinter python3-devel gcc kernel-headers espeak-ng wl-clipboard
```

- `python3-tkinter` — the GUI toolkit (not installed by default on Fedora)
- `python3-devel`, `gcc`, `kernel-headers` — needed to build `evdev`
- `espeak-ng` — text to speech
- `wl-clipboard` — lets dictation type non-ASCII text via the clipboard

**Windows 11:** install Python from python.org (Tk is included). No extra
packages needed.

### 2. Virtual environment

```bash
python -m venv .venv

source .venv/bin/activate          # Linux
.venv\Scripts\activate             # Windows

pip install -r jarvis_gesture_voice/requirements.txt
```

### 3. Grant input permission (Linux only, one time)

Without this, Jarvis can see your gestures but cannot move anything.

```bash
sudo ./jarvis_gesture_voice/tools/setup_linux.sh
```

The script adds a udev rule giving the `input` group access to `/dev/uinput`,
ensures the `uinput` module loads at boot, and adds you to that group.

**Then log out and back in** — group membership only takes effect at login.

Verify:

```bash
python -c "import evdev; d = evdev.UInput(); print('uinput OK'); d.close()"
```

### 4. Check that input injection actually works

```bash
python jarvis_gesture_voice/tools/test_uinput.py
```

This sweeps the cursor around the screen and clicks. It reports one of:

- `ABSOLUTE_WITH_PROPS` / `ABSOLUTE_NO_PROPS` — ideal, nothing to change
- `RELATIVE` — set `executor.pointer_mode` to `"relative"` in `settings.json`
- `NONE` — permissions are still wrong; re-check step 3

Absolute mode is preferred because libinput applies no pointer acceleration to
absolute devices, so hand position maps to screen position exactly.

### 5. Download the models (~55 MB)

```bash
python -m jarvis_gesture_voice.tools.download_models
```

Fetches `gesture_recognizer.task`, `face_landmarker.task`,
`hand_landmarker.task` and the Vosk small English model into
`jarvis_gesture_voice/models/`.

### 6. Run

```bash
python -m jarvis_gesture_voice.main --dry-run   # safe: recognises, controls nothing
python -m jarvis_gesture_voice.main             # live
```

---

## Using it

**Double clap** in front of the camera to start. Jarvis greets you ("How are
you, master?"). Double clap again to stop; it says goodbye. While stopped,
every gesture and command is ignored *except* the double clap — that is the only
way back on.

The window shows a live camera preview with landmarks, current FPS, the last
recognised gesture, the last thing it heard, and a big **STOP** button. Since
the app can take over your pointer, that button never scrolls out of reach.

### Gestures

| Gesture | Action |
|---|---|
| Index finger moves | Move the cursor |
| Pinch (thumb + index) | Left click |
| Two quick pinches | Right click (configurable to double-click) |
| Pinch and hold, then move | Drag |
| Index + middle extended, move up/down | Scroll |
| Open palm swiped left / right | Previous / next workspace |
| Open palm swiped up | Switch window (Alt+Tab) |
| Open palm swiped down | Show desktop |
| Both palms open | Play / pause media |
| Both hands pinching | Focus mode — suspend gestures without stopping |
| **Double clap** | **Start / stop the assistant** |

Head gestures (`--head`, or enable in the Gestures tab) add nod → Enter,
shake → Escape, tilt left/right → volume down/up. They need a second model, so
they cost frames and are off by default.

### Voice commands

```
Tabs & windows   close this tab · close <site> · switch to <site> · new tab
                 close this window · go back · go forward · refresh
                 minimize · show desktop · next/previous workspace
Apps             open chrome · open vs code · open terminal · open files
Editing          select all · copy · paste · cut · undo · redo · save
                 press enter/tab/escape · type <text> · stop typing
Mouse            click · right click · double click
Scrolling        scroll up · scroll down · page up · page down
Media            play · pause · next track · previous track
                 volume up · volume down · mute
Assistant        go to sleep
```

The full list is in the Voice tab.

#### About "type ..."

By default Vosk is restricted to the command vocabulary, which makes command
recognition far more reliable — it cannot return a word that is not a command.
That restriction would make dictation impossible, so when Jarvis hears "type" in
a *partial* result it switches to an unconstrained recogniser mid-sentence. The
trigger word is consumed and everything after it is transcribed freely, then it
switches back. Say "stop typing" to leave dictation early.

#### About "close LinkedIn"

Closing a *named* tab needs the Chrome DevTools Protocol; no keyboard shortcut
can do it, and under Wayland there is no window-enumeration fallback. Launch the
browser through Jarvis ("open chrome") and it adds
`--remote-debugging-port=9222` automatically. The General tab shows whether CDP
is connected.

If CDP is unavailable, Jarvis **says so rather than closing the focused tab** —
guessing would shut the wrong page.

---

## Verifying each piece separately

Each stage runs on its own and controls nothing, so you can tune thresholds
safely:

```bash
# Vision only: landmarks, gesture labels, FPS. Target >= 20 FPS.
python -m jarvis_gesture_voice.gesture_engine --preview

# Speech only: transcripts and parsed intents, printed not executed.
python -m jarvis_gesture_voice.voice_engine --listen
python -m jarvis_gesture_voice.voice_engine --list-devices

# Everything, logging actions instead of performing them.
python -m jarvis_gesture_voice.main --dry-run
```

### A note on frame rate

Measured on the development machine (Fedora 43, built-in webcam):

| Configuration | FPS |
|---|---|
| Capture only, no inference, 640×480 | 15.0 |
| Capture only, 1280×720 | 15.2 |
| **Full pipeline, 640×480 (default)** | **15.0** |
| Full pipeline, 1280×720 | 10.0 |

The webcam is capped at 15 fps by its own driver at *every* resolution, so
15 fps is the ceiling here regardless of code — capture-only and full-pipeline
rates are identical, meaning MediaPipe inference is not the bottleneck at
640×480 and has headroom to spare. Raising the resolution spends that headroom
without gaining frames, which is why 640×480 is the default.

Gesture control is perfectly usable at 15 fps; the One-Euro filter adapts to the
actual frame interval rather than assuming a fixed rate. On a camera that
genuinely delivers 30 fps you should see 30 at 640×480.

If your own numbers are low *and* capture-only is fast, inference is the
bottleneck: lower `gesture.camera.width`/`height`, or set `gesture.max_hands`
to 1 — though note that double-clap detection needs both hands.

---

## Configuration

Settings live in `jarvis_gesture_voice/settings.json`, written by **Save
settings** in the General tab. It is created on first save; until then the
defaults in `config.py` apply. Sliders take effect immediately — the engines
read config values per frame — except the STT engine choice and head tracking,
which are set up at startup.

Useful knobs:

| Setting | Meaning |
|---|---|
| `cursor.min_cutoff` | Lower = steadier when still, but laggier |
| `cursor.beta` | Higher = less lag when moving fast |
| `cursor.active_region_x/y` | Fraction of the frame mapped to the whole screen |
| `click.pinch_close` / `pinch_open` | Pinch thresholds, in hand-widths |
| `clap.min_closing_speed` | Raise if claps trigger accidentally |
| `clap.require_audio_confirm` | Cross-check claps against the microphone |
| `executor.pointer_mode` | `absolute` or `relative` (see step 4) |

Cursor smoothing uses a **One-Euro filter** rather than a fixed moving average.
A single smoothing constant forces one compromise for every speed: enough
filtering to kill tremor makes fast motion lag badly. The One-Euro filter widens
its cutoff as the hand speeds up, so it is steady when hovering and responsive
when moving.

---

## How it fits together

```
gesture_engine ──┐
                 ├──> action queue ──> action_executor ──> backends/ ──> OS
voice_engine ────┘                                     └─> integrations/
```

| File | Responsibility |
|---|---|
| `main.py` | Wiring, threads, signal handling, shutdown |
| `events.py` | Frozen `Action` dataclasses, thread-safe `AssistantState` |
| `config.py` | Typed config, JSON persistence, per-platform tables |
| `gesture_engine.py` | Camera, MediaPipe Tasks, gesture classification |
| `voice_engine.py` | Microphone, STT, command parsing |
| `action_executor.py` | Queue consumer, action dispatch |
| `backends/` | `linux_uinput.py`, `windows.py` behind one protocol |
| `integrations/` | CDP browser control, MPRIS media, wpctl volume, app launching |
| `stt/` | `vosk_backend.py`, `whisper_backend.py` behind one protocol |
| `gui.py` | Settings, live preview, debug panel |
| `tts.py` | espeak-ng (Linux) / SAPI (Windows) |

Engines never touch the OS. They put actions on a queue, and only the executor
drives the input backend — which is what makes `--dry-run` a one-line
substitution.

Cursor positions bypass the queue. At ~30 per second they would pile up behind
slower actions and the pointer would trail your hand by seconds; instead the
newest position sits in a single-slot mailbox and stale ones are dropped.

---

## Known limitations

- **The udev rule is mandatory on Linux.** Without `/dev/uinput` access nothing
  can be controlled, and Fedora 43 has no X11 session to fall back to.
- **Windows enumeration is unavailable under Wayland.** `wmctrl` is X11-only and
  `org.gnome.Shell.Eval` is locked down, so window-targeted commands act on
  whatever is focused. Tab targeting works only through CDP.
- **Typing assumes a US keyboard layout.** uinput sends scancodes, not
  characters. Non-ASCII text is routed through `wl-copy` + Ctrl+V instead, which
  is layout-independent.
- **Speech recognition is small-model quality.** The Vosk small English model
  trades accuracy for speed. Switch to faster-whisper in the Voice tab
  (`pip install faster-whisper`) for noticeably better dictation, at higher CPU
  cost that competes with the vision loop.
- **The Windows backend is untested.** It is written against the same interface
  and should work, but it was developed on Fedora.
- **Gesture control is not a mouse replacement.** Expect roughly 10–20 px of
  positional accuracy; fine target acquisition is genuinely hard from a webcam.

---

## Future directions

- **`org.freedesktop.portal.RemoteDesktop`** is the officially sanctioned
  Wayland input path and is present on this system. It needs no udev rule or
  group membership, at the cost of a consent dialog per session. The
  `InputBackend` protocol is the seam where a portal backend would slot in.
- **LLM command parsing.** `parse_command()` in `voice_engine.py` is a single
  function returning an `Action`; pointing it at a local model (Ollama is a
  natural fit) would handle phrasing the regex rules miss.
- **Custom gestures.** MediaPipe Tasks supports training a custom gesture
  classifier and loading it through the same `GestureRecognizer`.
- **Richer browser control.** CDP over WebSocket would add navigation, scroll
  and in-page JavaScript beyond the HTTP endpoints used today.
