# Jarvis Documentation

Complete documentation for **jarvis_gesture_voice** — a local desktop assistant
controlled by hand gestures and voice, built in pure Python.

## Read in this order

| # | Document | What it covers |
|---|---|---|
| 1 | [Project Overview](01-project-overview.md) | What it does, what it can control, design principles, current status |
| 2 | [System Architecture](02-system-architecture.md) | How the pieces fit: threads, data flow, the action pipeline, state machine |
| 3 | [Code Architecture](03-code-architecture.md) | Module-by-module walkthrough, key classes, where to add new features |
| 4 | [Tech Stack](04-tech-stack.md) | Every library, why it was chosen, and what was rejected |
| 5 | [Algorithms & Logic](05-algorithms.md) | The maths: cursor smoothing, pinch detection, clap detection, head pose |
| 6 | [Running on Linux](06-running-on-linux.md) | Fedora / GNOME setup, run, verify — **start here on Linux** |
| 7 | [Running on Windows](07-running-on-windows.md) | Windows 11 setup, run, verify — **start here on Windows** |
| 8 | [Troubleshooting](08-troubleshooting.md) | Symptoms → causes → fixes, both platforms |
| 9 | [Future: AI Assistant](09-future-ai-assistant.md) | Design sketch for question answering. **Not built yet** |

## Quick start

You want document 6 (Linux) or 7 (Windows). Both are self-contained
step-by-step guides that assume nothing.

## Honest status

This matters, so it is stated up front rather than buried.

| Area | Status |
|---|---|
| Fedora 43: install, imports, models, camera, GUI, full app lifecycle | **Verified by running it** |
| Voice command parser (34 cases) | **Verified — 34/34 pass** |
| MediaPipe inference, Vosk load, executor dispatch | **Verified by running it** |
| Linux input injection via `/dev/uinput` | **Not yet verified** — needs a log-out/in after setup, then `tools/test_uinput.py` |
| Windows 11, everything | **Not verified.** Written against the same interfaces, developed on Fedora |

Where a document says something is unverified, that is a real caveat, not
boilerplate.

## Terminology

| Term | Meaning |
|---|---|
| **Action** | A frozen dataclass describing one thing to do (`Click`, `TypeText`, …) |
| **Engine** | A producer of actions — `GestureEngine` or `VoiceEngine` |
| **Backend** | A platform implementation of mouse/keyboard control |
| **Executor** | The single consumer that performs actions |
| **Running / Stopped** | Assistant state, toggled by double clap |
| **CDP** | Chrome DevTools Protocol, used to target browser tabs by name |
| **uinput** | Linux kernel facility for creating virtual input devices |
