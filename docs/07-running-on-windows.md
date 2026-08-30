# 7. Running on Windows 11

> ## ⚠ Read this first
>
> **The Windows backend has never been executed.** It was written on Fedora,
> against the same interfaces as the Linux backend, and it compiles — but no
> line of `backends/windows.py` or `integrations/desktop_windows.py` has run on
> a real Windows machine.
>
> Everything platform-independent **is** verified: the command parser (34/34
> cases), MediaPipe inference, Vosk, the executor, the action pipeline, the GUI.
> The uncertainty is confined to input synthesis, app launching, and media keys.
>
> Expect to hit bugs. This guide includes a diagnostic section to isolate them.
> **Use `--dry-run` first.**

Windows is genuinely simpler than Linux in one respect: there is no Wayland
restriction, so no udev rule, no group membership, and no log-out/in. Ordinary
input synthesis works.

**Time:** ~10 minutes.

---

## Before you start

| Requirement | Check |
|---|---|
| Windows 11 (10 should work) | |
| Python 3.11–3.14 from **python.org** | `python --version` |
| A webcam | Settings → Privacy → Camera |
| A microphone | Settings → Privacy → Microphone |
| ~700 MB free | |

### Install Python correctly

Download from [python.org/downloads](https://www.python.org/downloads/).

During installation:

- ✅ **"Add python.exe to PATH"**
- ✅ **"tcl/tk and IDLE"** (the GUI needs it — included by default)

> **Do not use the Microsoft Store build.** Its sandboxing interferes with
> camera access and subprocess launching.

Verify:

```cmd
python --version
python -c "import tkinter; print('tkinter', tkinter.TkVersion)"
```

### Grant permissions

**Settings → Privacy & security → Camera** → enable *Let desktop apps access
your camera*. Same for **Microphone**. Without these Python gets an empty
device list with no useful error.

---

## Step 1 — Get the project

Copy the `Jarvis` folder across, or clone it. Then:

```cmd
cd %USERPROFILE%\Desktop\Jarvis
```

---

## Step 2 — Virtual environment and dependencies

**Command Prompt:**

```cmd
python -m venv .venv
.venv\Scripts\activate

python -m pip install --upgrade pip
pip install -r jarvis_gesture_voice\requirements.txt
```

**PowerShell:**

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1

python -m pip install --upgrade pip
pip install -r jarvis_gesture_voice\requirements.txt
```

> If PowerShell blocks the activation script:
> ```powershell
> Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
> ```

Environment markers mean `pynput`, `pyautogui` and `pyttsx3` install here while
`evdev` (Linux-only) is skipped. Everything has Windows wheels — nothing
compiles.

Verify:

```cmd
python -c "import mediapipe, cv2, numpy, vosk, sounddevice, customtkinter, pynput, pyttsx3; print('all imports OK')"
```

---

## Step 3 — Download models

```cmd
python -m jarvis_gesture_voice.tools.download_models
```

~55 MB. Identical to Linux — models are platform-independent.

> `tools\setup_linux.sh` and `tools\test_uinput.py` are **Linux-only**. Skip
> them; Windows needs no equivalent.

---

## Step 4 — Test the pieces separately

### Vision

```cmd
python -m jarvis_gesture_voice.gesture_engine --preview
```

A window with your camera feed, hand skeleton, gesture labels and FPS. Actions
are printed, not performed. `q` quits.

**If the camera does not open**, try another index in `settings.json`:

```json
{ "gesture": { "camera": { "device_index": 1 } } }
```

Windows often exposes virtual cameras (OBS, Teams) that occupy index 0.

### Speech

```cmd
python -m jarvis_gesture_voice.voice_engine --listen
python -m jarvis_gesture_voice.voice_engine --list-devices
```

---

## Step 5 — Dry run

**Do not skip this.** It is how you find out whether the untested backend works
without letting it drive your mouse.

```cmd
python -m jarvis_gesture_voice.main --dry-run
```

Watch for:

```
Windows backend ready (1920x1080)
```

That line means `backends/windows.py` initialised — screen metrics resolved, DPI
awareness set, pynput controllers created. If it appears, the riskiest part
worked.

Double clap. The header should turn green and you should hear the greeting.
Every action logs as `[dry-run] ...` without executing.

---

## Step 6 — Run it live

```cmd
python -m jarvis_gesture_voice.main
```

Same flags as Linux: `--no-gui`, `--no-voice`, `--no-gesture`, `--head`,
`--autostart`, `--log-level DEBUG`.

**Double clap** to start.

---

## Step 7 — Verify each capability

Because this is untested, check systematically. Tick these off:

| # | Test | Expected |
|---|---|---|
| 1 | Point index finger, move | Cursor follows |
| 2 | Pinch thumb + index | Left click (~420 ms delay is deliberate) |
| 3 | Two quick pinches | Right-click menu |
| 4 | Pinch, hold, move, release | Drag |
| 5 | Index + middle, move up/down | Page scrolls |
| 6 | Say "new tab" | Ctrl+T in the browser |
| 7 | Say "type hello world" | Text appears |
| 8 | Say "open terminal" | Windows Terminal or PowerShell |
| 9 | Say "volume up" | Volume rises |
| 10 | Say "play" | Media plays/pauses |
| 11 | Open palm, swipe left/right | Virtual desktop switches |
| 12 | Say "minimize" | Window minimises |

### Windows-specific expectations

**Media and volume (10, 9)** are the most likely to differ. There is no MPRIS or
`wpctl` on Windows, so `desktop_windows.py` returns `False` for both and the
executor falls back to media keys — which go to whatever Windows decides should
receive them. That is by design, but it means "play" may control an unexpected
app.

**App launching (8)** uses `cmd /c start`. If an app does not launch, its
command is missing from `WINDOWS_APPS` in `config.py`:

```python
WINDOWS_APPS = {
    "terminal": [["wt"], ["cmd", "/c", "start", "", "powershell"]],
    ...
}
```

Candidates are tried in order — add yours to the front.

**Virtual desktops (11)** use `Ctrl+Win+Left/Right`.

**Cursor accuracy (1)** — unlike the Linux backend, which uses normalized
coordinates the compositor maps for us, the Windows backend converts to pixels
using `GetSystemMetrics`. On a multi-monitor setup this returns the **primary
monitor only**, so cursor mapping across multiple displays is a known likely
issue. Please report what you see.

---

## Diagnosing the untested backend

If something fails, isolate the layer.

### Is the backend initialising?

```cmd
python -c "from jarvis_gesture_voice.backends.windows import WindowsBackend; b = WindowsBackend(); print('OK', b._screen_w, b._screen_h)"
```

### Does raw input synthesis work at all?

Bypasses the whole project — tests pynput directly:

```cmd
python -c "from pynput.mouse import Controller; import time; m = Controller(); print('before', m.position); m.position = (500, 500); time.sleep(0.5); print('after', m.position)"
```

If the cursor does not move, the problem is pynput/Windows, not this project.
Antivirus and anti-cheat software commonly block synthetic input.

### Does the backend move the cursor?

```cmd
python -c "from jarvis_gesture_voice.backends.windows import WindowsBackend; import time; b = WindowsBackend(); [ (b.move_to(x/10, 0.5), time.sleep(0.2)) for x in range(2, 9) ]; print('done')"
```

### Do hotkeys reach applications?

Focus Notepad, then run this — you have 3 seconds to click into it:

```cmd
python -c "from jarvis_gesture_voice.backends.windows import WindowsBackend; import time; b = WindowsBackend(); time.sleep(3); b.type_text('hello from jarvis'); b.hotkey('ctrl','a')"
```

### Where in the pipeline did it stop?

```cmd
python -m jarvis_gesture_voice.main --log-level DEBUG --dry-run
```

Then read the log with this mapping:

| Log shows | Layer reached |
|---|---|
| `Gesture engine running` | Camera + MediaPipe OK |
| `Voice engine running (vosk)` | Microphone + STT OK |
| `Action executor running (backend=windows)` | Backend constructed |
| `[dry-run] click(left)` | Full pipeline OK — only real injection untested |
| `Voice command 'x' -> Click` | Parser OK |

If you see `[dry-run] click(left)` when you pinch, **everything except input
synthesis is working**, and the problem is isolated to `backends/windows.py`.

---

## Browser tab targeting

Same as Linux — launch the browser **through Jarvis**:

> "open chrome"

Or manually:

```cmd
start chrome --remote-debugging-port=9222
```

The General tab shows `CDP: connected`. Quit Chrome fully (check the tray) before
relaunching, or the flag is ignored.

---

## Known Windows differences

| Area | Linux | Windows |
|---|---|---|
| Input | uinput virtual devices | pynput |
| Setup | udev rule + log-out/in | none |
| Coordinates | Normalized, compositor-mapped | Pixels via `GetSystemMetrics` |
| Multi-monitor | Handled by compositor | **Primary monitor only** — likely issue |
| TTS | espeak-ng CLI | pyttsx3 + SAPI5 |
| Media | MPRIS over D-Bus | Media keys only |
| Volume | `wpctl` | Volume keys only |
| Minimize | `Super+H` | `Super+Down` |
| Workspaces | `Super+PageUp/Down` | `Ctrl+Win+Left/Right` |
| Non-ASCII typing | Clipboard via `wl-copy` | Native pynput Unicode |

---

## If you find bugs

Useful details when reporting:

1. Output of `python -m jarvis_gesture_voice.main --log-level DEBUG --dry-run`
2. Which diagnostic above was the first to fail
3. `python --version` and `pip list`
4. Whether `--dry-run` logs the action you expected
5. Single or multi-monitor, and your display scaling

The most likely culprits, in order: multi-monitor coordinate mapping, app launch
commands in `WINDOWS_APPS`, media keys reaching the wrong application, and
antivirus blocking synthetic input.
