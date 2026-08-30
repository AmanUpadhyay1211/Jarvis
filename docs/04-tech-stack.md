# 4. Tech Stack

Every dependency, why it was chosen, and what was rejected. Versions are those
actually installed and verified on the development machine.

## Runtime

| | |
|---|---|
| **Language** | Python 3.14.7 |
| **OS (primary)** | Fedora 43, GNOME 49 / mutter 49, Wayland |
| **OS (secondary)** | Windows 11 — implemented, untested |

### Why Python 3.14 works

This was not a given. MediaPipe historically shipped CPython-ABI-specific wheels
(`cp39`…`cp312`), which would have ruled out 3.14 entirely and forced a second
interpreter.

MediaPipe 1.0 changed that. Its wheel is tagged `py3-none-manylinux_2_28_x86_64`
— **ABI-independent**, because the native code now lives in a single
`libmediapipe.so` loaded through `ctypes` rather than a compiled CPython
extension. The rest of the chain lines up too:

| Package | Wheel tag | Works on 3.14 because |
|---|---|---|
| mediapipe 1.0.1 | `py3-none-manylinux` | No CPython ABI dependency |
| opencv-python 5.0.0.93 | `cp37-abi3` | Stable ABI — any CPython ≥ 3.7 |
| numpy 2.5.2 | `cp314` | Native 3.14 wheel |
| vosk 0.3.45 | `py3-none-linux` | Loads its library via cffi |
| evdev 2.0.0 | source | Compiled locally against 3.14 headers |
| sounddevice, customtkinter, pillow | pure Python | ABI-independent |

MediaPipe 1.0 also **dropped protobuf**, which has no cp314 wheel and would
otherwise have blocked the whole stack.

---

## Vision

### MediaPipe 1.0.1

Google's on-device ML framework. Provides the hand-landmark model, the
pre-trained gesture classifier, and the face-landmark model.

**Why:** it is effectively the only mature option for real-time hand landmarks
on CPU. It gives 21 3D landmarks per hand at real-time rates on a laptop, with
no GPU and no training.

**The API caveat that shapes this project:** `mediapipe.solutions.hands` — the
API used by virtually every tutorial — **no longer exists**:

```python
>>> import mediapipe as mp
>>> hasattr(mp, 'solutions')
False
```

MediaPipe 1.0 removed the entire legacy `solutions` package. This project uses
the current **Tasks** API:

```python
from mediapipe.tasks.python.core.base_options import BaseOptions
from mediapipe.tasks.python.vision import GestureRecognizer, GestureRecognizerOptions
from mediapipe.tasks.python.vision.core.vision_task_running_mode import VisionTaskRunningMode
```

**Why `GestureRecognizer` rather than `HandLandmarker`:** one inference returns
*both* the 21 landmarks **and** a pre-trained gesture label — `Open_Palm`,
`Closed_Fist`, `Pointing_Up`, `Thumb_Up`, `Thumb_Down`, `Victory`, `ILoveYou`.
Several requested gestures come free, and the landmarks are still there for the
custom ones. Using `HandLandmarker` would mean hand-writing every classifier for
no benefit.

**Models used** (downloaded, not bundled):

| Model | Size | Purpose |
|---|---|---|
| `gesture_recognizer.task` | 8.0 MB | Landmarks + canned gestures (required) |
| `face_landmarker.task` | 3.6 MB | Head pose (optional) |
| `hand_landmarker.task` | 7.5 MB | Landmarks only (kept for experimentation) |

### OpenCV 5.0.0.93

Camera capture, colour conversion, preview annotation.

**Why:** `cv2.VideoCapture` is the most reliable cross-platform camera API in
Python, with a V4L2 backend on Linux and DirectShow/MSMF on Windows. Also
provides the drawing primitives for the debug overlay.

**Used for:** capture, `cvtColor` (BGR→RGB for MediaPipe), `flip` (mirroring),
and `line`/`circle`/`putText` for the overlay.

**Deliberately not used:** `cv2.imshow`. OpenCV's HighGUI is not thread-safe and
would open a second window through XWayland. The preview is rendered into the
customtkinter window instead.

### NumPy 2.5.2

Array handling between OpenCV, MediaPipe and PIL, plus audio-level maths.
A transitive dependency of both anyway.

---

## Audio & speech

### sounddevice 0.5.6

Microphone capture via PortAudio.

**Why this instead of PyAudio:** the original design called for
`speech_recognition`, whose `Microphone` class requires PyAudio. PyAudio is
**source-only on PyPI** — installing it needs a compiler and `portaudio-devel`.
`sounddevice` ships pure-Python wheels, binds PortAudio through cffi, and is
**already pulled in as a MediaPipe dependency**. Using it removed a build
dependency for free.

`RawInputStream` gives raw `int16` PCM, which is exactly what Vosk wants — no
conversion layer.

### Vosk 0.3.45

Offline speech recognition (Kaldi-based). Default engine.

**Why:** genuinely streaming (partial results while you speak), low latency, low
CPU, and the small English model is only 41 MB. Critically it runs comfortably
*alongside* the vision loop — an important constraint when MediaPipe is already
using the CPU.

**Why streaming matters here:** the dictation trigger acts on a *partial*
result. Hearing "type" mid-sentence is what lets the engine swap to an
unconstrained recogniser before you finish speaking. A batch recogniser could
not do that.

**Grammar constraint:** `KaldiRecognizer(model, rate, json_vocabulary)` restricts
output to a fixed word list, which is a large accuracy win for commands. The
trade-off is that free dictation becomes impossible, which is exactly why the
two-recogniser swap exists.

**Model:** `vosk-model-small-en-us-0.15` (41 MB). Larger models exist if you want
better accuracy at higher cost.

### faster-whisper (optional, not installed by default)

Higher-accuracy offline recognition via CTranslate2.

**Why optional:** far better at free dictation, but pulls a ~150 MB+ model and
uses considerably more CPU — which competes directly with MediaPipe for cores.
Selectable in the Voice tab; the code is written and behind the same protocol.

Verified installable on Python 3.14 (faster-whisper is pure Python;
ctranslate2 has cp314 wheels).

### espeak-ng (Linux TTS) / pyttsx3 + SAPI5 (Windows)

**Why the espeak-ng CLI rather than pyttsx3 on Linux:** pyttsx3's espeak driver
`dlopen`s `libespeak.so.1`. Fedora ships only `libespeak-ng.so.1` — there is no
compatibility symlink:

```
$ ldconfig -p | grep espeak
        libespeak-ng.so.1 (libc6,x86-64) => /lib64/libespeak-ng.so.1
```

so the driver would fail to load. The CLI always ships with the package, needs no
shim, and is trivially reliable. `spd-say` is used as a secondary fallback.

On Windows, pyttsx3's SAPI5 driver works properly and is used directly.

---

## Input synthesis

### python-evdev 2.0.0 (Linux)

Creates virtual input devices through `/dev/uinput`.

**Why not pyautogui or pynput on Linux:** they cannot work on Wayland. Both
inject through the X11 `XTEST` extension, and Wayland has no equivalent by
design. They fail *silently* — XWayland is running and `DISPLAY` is set, so the
call succeeds and nothing happens. And Fedora 43 removed the GNOME X11 session,
so there is no fallback session to test under.

**Why uinput works:** a virtual device created in the kernel is delivered to the
compositor through libinput exactly like real hardware. Cursor control works, and
so do GNOME's own keyboard shortcuts, because mutter genuinely cannot tell the
difference. This is the same mechanism `ydotool` uses.

**Cost:** `/dev/uinput` is root-only by default, so a one-time udev rule plus
group membership is required.

**Rejected alternative — `org.freedesktop.portal.RemoteDesktop`:** the
officially sanctioned Wayland input path, and present on this system. It needs
no udev rule or group membership, but requires a consent dialog per session and
has no mature Python binding. Documented as a future migration target; the
`InputBackend` protocol is the seam where it would slot in.

### pynput 1.8 / pyautogui (Windows only)

Standard, well-supported input synthesis on Windows, where the Wayland problem
does not exist. Installed only on Windows via environment markers.

---

## GUI

### customtkinter 6.0.0

Modern-looking widgets on top of Tkinter.

**Why:** Tkinter is in the standard library (no heavyweight Qt dependency) but
looks dated. customtkinter is a thin, pure-Python skin over it, and it handles
dark mode and HiDPI scaling. Total GUI dependency footprint: ~300 KB plus Pillow.

**Why not PyQt6:** a ~100 MB dependency with licensing considerations, for a
settings window with sliders and a preview pane. Not justified.

**The Tkinter constraint that shaped the threading model:** Tk must own the main
thread. That is why the GUI runs on the main thread and the engines are workers
— the inverse of the usual advice.

**Requires** the Tk bindings for your interpreter, which on Fedora is a separate
package (`python3-tkinter`).

### Pillow 12.3.0

Converts OpenCV BGR arrays into `CTkImage` for the preview pane. Already a
customtkinter dependency.

---

## Standard library, doing real work

Worth calling out, because these replaced dependencies rather than supplementing
them:

| Module | Used for |
|---|---|
| `urllib.request` | **All** Chrome DevTools Protocol calls — no `requests`, no `websockets` |
| `queue` | Action FIFO and the bounded audio queue |
| `threading` | `Event`-based state, locks, worker threads |
| `dataclasses` | Actions and the entire config tree |
| `re` | Command parsing |
| `subprocess` | App launching, `busctl`, `wpctl`, `espeak-ng`, `wl-copy` |
| `argparse` | CLI |
| `json` | Settings and Vosk results |

**The CDP decision is worth highlighting.** Tab control needs only
`/json/list`, `/json/close/<id>` and `/json/activate/<id>` — all plain HTTP GETs.
Reaching for a WebSocket library would have added a dependency for capability
this project does not use.

---

## System tools (Linux)

Called via `subprocess`; each has a defined fallback if absent.

| Tool | Package | Used for | If missing |
|---|---|---|---|
| `busctl` | systemd | MPRIS media control over D-Bus | Falls back to media keys |
| `wpctl` | pipewire-utils | Volume | Falls back to volume keys |
| `espeak-ng` | espeak-ng | Text to speech | Messages logged, not spoken |
| `wl-copy` | wl-clipboard | Non-ASCII typing via clipboard | Non-ASCII characters dropped |

**Why MPRIS over media keys:** MPRIS addresses the specific player over D-Bus, so
it works when the player is minimised or on another workspace, and it reports
whether anything actually handled the request. A media key just goes wherever the
desktop decides.

**Deliberately not used — `wmctrl`:** it is X11-only and does nothing under
Wayland. Window enumeration is genuinely unavailable on GNOME Wayland
(`org.gnome.Shell.Eval` is locked down too), which is precisely why browser tab
targeting goes through CDP instead.

---

## Full dependency list

```
mediapipe>=1.0.1              vision: landmarks + gesture labels
opencv-python>=5.0.0          camera capture, preview drawing
numpy>=2.1                    arrays
sounddevice>=0.5              microphone (PortAudio)
vosk>=0.3.45                  offline speech recognition
customtkinter>=6.0            GUI
pillow>=11.0                  preview image conversion

evdev>=2.0        ; linux     virtual input devices
pynput>=1.8       ; win32     input synthesis
pyautogui>=0.9.54 ; win32     input synthesis
pyttsx3>=2.99     ; win32     SAPI5 text to speech

# optional
faster-whisper>=1.2           higher-accuracy speech recognition
```

Environment markers keep platform-specific packages off the wrong OS.

**Lower bounds, not pins.** These are all actively maintained, and the code
targets current APIs — `mediapipe>=1.0.1` in particular is a *hard* minimum,
because anything earlier has a completely different (now removed) API.

---

## Rejected alternatives, summarised

| Rejected | Reason | Chosen instead |
|---|---|---|
| `mediapipe.solutions.hands` | Removed in MediaPipe 1.0 | `tasks.python.vision.GestureRecognizer` |
| `pyautogui` / `pynput` on Linux | Silently no-ops on Wayland | `evdev` uinput devices |
| X11 session fallback | Removed in Fedora 43 | Solve it on Wayland |
| `speech_recognition` + PyAudio | PyAudio is source-only | `sounddevice` → Vosk directly |
| `pyttsx3` on Linux | `libespeak.so.1` absent on Fedora | `espeak-ng` CLI |
| PyQt6 | ~100 MB for a settings window | customtkinter |
| `requests` / `websockets` | CDP needs only HTTP GET | `urllib.request` |
| `wmctrl` | X11-only, inert on Wayland | CDP for tabs; hotkeys for windows |
| `cv2.imshow` | Not thread-safe; second XWayland window | `CTkImage` in the main window |
| Fixed EMA cursor smoothing | Forces one jitter/lag compromise | One-Euro filter |
| Media keys as primary | Go to whatever has focus | MPRIS over D-Bus |
