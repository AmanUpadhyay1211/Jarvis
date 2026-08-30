# 1. Project Overview

## What this is

**jarvis_gesture_voice** is a desktop assistant that lets you control your
computer with hand gestures in front of the webcam and spoken commands into the
microphone. It is a pure Python desktop application — no web front-end, no
browser UI, no server, no cloud dependency.

You double clap to wake it. It greets you out loud. You move your index finger
and the mouse cursor follows; you pinch your thumb and index finger and it
clicks. You say *"open terminal"* and a terminal opens. You double clap again
and it says goodbye and goes back to ignoring you.

## The core idea

A normal desktop assistant is a chat box. This is the opposite: it is a *control
layer* that sits between you and the operating system, turning two noisy
real-world signals — a camera feed and an audio stream — into precise OS events.

The whole design follows from one constraint: **the two input streams are
unreliable, and the output actions are irreversible.** A misread gesture clicks
something. A misheard command closes a window. So almost every design decision
in this project is about raising confidence before acting:

- Gestures require *two* independent conditions, not one (a clap needs both
  proximity **and** closing speed).
- Thresholds are hysteretic, so a signal hovering at the boundary cannot
  produce a stream of events.
- Speech recognition is deliberately restricted to a known vocabulary so it
  cannot invent a command you did not say.
- The assistant has an explicit off state, and while off, nothing but the wake
  gesture is listened to.
- Ambiguous requests refuse rather than guess (see "close LinkedIn" below).

## What it can control

### By gesture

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

Optional head gestures (off by default, costs frame rate): nod → Enter,
shake → Escape, tilt left/right → volume down/up.

### By voice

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

## Design principles

### 1. Engines never touch the operating system

`GestureEngine` and `VoiceEngine` do not move the mouse. They cannot. They only
produce `Action` objects and hand them to a queue. Only `ActionExecutor` drives
the input backend.

This is why `--dry-run` is a one-line change (swap the backend) rather than a
flag threaded through every call site, and it is why all OS interaction happens
on exactly one thread.

### 2. Everything unreliable is measured relative to something stable

A hand 30 cm from the camera produces landmark coordinates roughly twice as far
apart as the same hand at 60 cm. Any threshold in raw normalized units would
therefore only be correct at one particular distance.

Every measurement in this project is divided by **hand scale** (the
wrist-to-middle-knuckle span) before being compared to a threshold. A pinch is
"fingers closer than 0.42 hand-widths", not "closer than 0.05 screen units".

### 3. Refuse rather than guess

When you say *"close LinkedIn"* and the Chrome DevTools Protocol is not
connected, Jarvis **tells you it cannot see your tabs**. It does not fall back
to Ctrl+W, because closing whatever happens to be focused is not a degraded
version of the request — it is a different and possibly destructive action.

### 4. The off switch must not depend on the thing being switched off

The assistant can take over your pointer. So:

- The **STOP** button sits in the window header and is always visible.
- Ctrl+C in the terminal works and releases the virtual devices on the way out.
- The pointer is released whenever your hand leaves the frame.
- Virtual input devices are destroyed on process exit, so a crash cannot leave
  a mouse button stuck down.

### 5. Local by default

Models live on disk. Audio and video never leave the machine. The only network
traffic is to `127.0.0.1:9222` for browser tab control. A cloud speech backend
can be added behind the existing `STTBackend` protocol, but nothing ships with
one.

## Platform support

| Platform | Status |
|---|---|
| **Fedora 43 / GNOME (Wayland)** | Primary target — developed and verified here |
| Fedora / GNOME (X11) | Should work; the uinput path is session-agnostic |
| Other Linux + GNOME | Should work; app/hotkey tables may need edits |
| **Windows 11** | Implemented, **not tested** |
| macOS | Not supported |
| Android / iOS | Not applicable — this is a desktop application |

## Two constraints that shaped everything

These are not preferences. They are facts about the target machine that made the
obvious approach impossible, and they explain why this codebase looks different
from most gesture-control tutorials.

### Wayland has no synthetic input

Nearly every Python gesture-control example uses `pyautogui` or `pynput`. On a
GNOME Wayland session neither works: both inject input through the X11 `XTEST`
extension, and Wayland deliberately has no equivalent — a client is not allowed
to synthesise input for other clients.

Worse, they usually fail **silently**. XWayland is running and `DISPLAY` is set,
so `pyautogui.click()` succeeds, returns cleanly, and does nothing at all.

And on Fedora 43 the usual escape hatch is gone: the GNOME X11 session was
removed, so `/usr/share/xsessions/` does not exist. "Just test under X11" is not
an option.

**Solution:** create virtual input devices in the kernel through `/dev/uinput`.
The compositor receives those events via libinput exactly as if they came from
real hardware — so both cursor control and GNOME's own keyboard shortcuts work
normally. This is the same mechanism `ydotool` uses. It costs one privileged
setup step, documented in [Running on Linux](06-running-on-linux.md).

### MediaPipe removed the API every tutorial uses

`mediapipe.solutions.hands` no longer exists. MediaPipe 1.0 deleted the entire
legacy `solutions` package along with its protobuf dependency. Verified at
runtime on the installed version:

```python
>>> import mediapipe as mp
>>> hasattr(mp, 'solutions')
False
```

**Solution:** the project uses `mediapipe.tasks.python.vision.GestureRecognizer`,
which returns the 21 hand landmarks *and* a pre-trained gesture label in a single
inference — so open-palm, fist, victory and thumbs-up come free, and pinch, clap
and swipe are derived from the landmarks.

## Measured performance

On the development machine (Fedora 43, built-in webcam):

| Configuration | FPS |
|---|---|
| Capture only, no inference, 640×480 | 15.0 |
| Capture only, 1280×720 | 15.2 |
| **Full pipeline, 640×480 (default)** | **15.0** |
| Full pipeline, 1280×720 | 10.0 |

The webcam is capped at 15 fps by its own driver at *every* resolution.
Capture-only and full-pipeline rates being identical means MediaPipe inference
is not the bottleneck at 640×480 and has headroom to spare. Raising the
resolution spends that headroom without gaining frames — which is why 640×480 is
the default.

Gesture control is comfortably usable at 15 fps. The cursor filter adapts to the
actual frame interval rather than assuming a fixed rate, so a camera that
genuinely delivers 30 fps simply feels smoother.

## Where to go next

- How the pieces fit together → [System Architecture](02-system-architecture.md)
- What each file does → [Code Architecture](03-code-architecture.md)
- Why these libraries → [Tech Stack](04-tech-stack.md)
- Just run it → [Linux](06-running-on-linux.md) or [Windows](07-running-on-windows.md)
