# 6. Running on Linux (Fedora 43 / GNOME)

Complete step-by-step guide. Written for Fedora 43 with GNOME on Wayland — the
machine this was developed on. Notes for other distributions are at the end.

**Time:** ~10 minutes, plus one log-out/in.

---

## Before you start

| Requirement | Check |
|---|---|
| Fedora 43 (or similar) | `cat /etc/fedora-release` |
| Python 3.11+ | `python3 --version` |
| A webcam | `ls /dev/video*` |
| A microphone | `arecord -l` |
| ~700 MB free | dependencies + models |
| `sudo` access | one-time, for the udev rule |

Development machine, for reference:

```
Fedora 43 · Python 3.14.7 · GNOME 49 / mutter 49 · Wayland
```

---

## Step 1 — System packages

```bash
sudo dnf install python3-tkinter python3-devel gcc kernel-headers \
                 espeak-ng wl-clipboard
```

| Package | Why |
|---|---|
| `python3-tkinter` | GUI toolkit. **Not installed by default on Fedora** — without it the GUI cannot start |
| `python3-devel`, `gcc`, `kernel-headers` | `evdev` has no wheel and is compiled locally |
| `espeak-ng` | Text to speech |
| `wl-clipboard` | Lets dictation type non-ASCII text via the clipboard |

Verify:

```bash
python3 -c "import tkinter; print('tkinter', tkinter.TkVersion)"
```

---

## Step 2 — Virtual environment and dependencies

```bash
cd ~/Desktop/Jarvis

python3 -m venv .venv
source .venv/bin/activate

pip install --upgrade pip
pip install -r jarvis_gesture_voice/requirements.txt
```

Downloads ~500 MB and takes a few minutes. `evdev` compiles from source — that
is expected, and it is why `gcc` and `python3-devel` are needed.

Verify:

```bash
python -c "
import mediapipe, cv2, numpy, evdev, vosk, sounddevice, customtkinter
print('mediapipe   ', mediapipe.__version__)
print('opencv      ', cv2.__version__)
print('solutions API present:', hasattr(mediapipe, 'solutions'))
"
```

Expected — and note the last line, `False` is **correct**:

```
mediapipe    1.0.1
opencv       5.0.0
solutions API present: False
```

MediaPipe 1.0 removed the legacy `solutions` API. This project uses the current
Tasks API. See [Tech Stack](04-tech-stack.md).

---

## Step 3 — Grant input permission (the important one)

Without this, Jarvis will see your gestures perfectly and be unable to move
anything.

### Why it is needed

Wayland has no XTEST, so `pyautogui` and `pynput` cannot inject input — and
Fedora 43 removed the GNOME X11 session, so there is no fallback. Input goes
through virtual kernel devices created via `/dev/uinput`, which is root-only by
default.

### Run the setup script

```bash
sudo ./jarvis_gesture_voice/tools/setup_linux.sh
```

It:

1. Ensures the `input` group exists
2. Writes `/etc/udev/rules.d/99-jarvis-uinput.rules` giving that group access
3. Writes `/etc/modules-load.d/uinput.conf` so the module loads at boot
4. Adds you to the `input` group
5. Reloads udev rules

### Log out and back in

**This is required.** Group membership is only applied at login. A reboot works
too.

> The script prints permissions *before* udev finishes processing, so it may
> show `crw------- root root`. Re-check afterwards — it should read
> `crw-rw---- root input`.

### Verify

```bash
ls -l /dev/uinput          # crw-rw---- 1 root input ...
id -nG | grep -o input     # input
python -c "import evdev; d = evdev.UInput(); print('uinput OK'); d.close()"
```

All three must pass. If `id -nG` does not list `input`, you have not logged out
and back in yet.

---

## Step 4 — Test input injection

**Do this before anything else.** It determines how cursor control works.

```bash
python jarvis_gesture_voice/tools/test_uinput.py
```

Move focus to an empty desktop first, then press Enter. The cursor will sweep to
each corner and click at the centre. Answer whether you saw it move.

| Result | Meaning | Action |
|---|---|---|
| `ABSOLUTE_WITH_PROPS` | Ideal | Nothing — this is the default |
| `ABSOLUTE_NO_PROPS` | Fine | Nothing |
| `RELATIVE` | Absolute rejected by your compositor | Set `pointer_mode` (below) |
| `NONE` | Permissions still wrong | Re-check Step 3 |

If you got `RELATIVE`, create or edit `jarvis_gesture_voice/settings.json`:

```json
{ "executor": { "pointer_mode": "relative" } }
```

Absolute is preferred because libinput applies no pointer acceleration to
absolute devices, so hand position maps to screen position exactly.

---

## Step 5 — Download models

```bash
python -m jarvis_gesture_voice.tools.download_models
```

~55 MB into `jarvis_gesture_voice/models/`:

| File | Size | Purpose |
|---|---|---|
| `gesture_recognizer.task` | 8.0 MB | Landmarks + gesture labels (required) |
| `face_landmarker.task` | 3.6 MB | Head pose (optional) |
| `hand_landmarker.task` | 7.5 MB | Landmarks only (spare) |
| `vosk-model-small-en-us-0.15/` | 41 MB | Speech recognition |

Re-run any time; existing files are skipped. `--force` re-downloads.

---

## Step 6 — Test the pieces separately

Each stage controls nothing, so all are safe.

### Vision

```bash
python -m jarvis_gesture_voice.gesture_engine --preview
```

A window with your camera feed, hand skeleton, gesture labels and FPS. Actions
are printed, not performed. Press `q` to quit.

**Check:** landmarks track your hand; FPS is reported. Open your palm and you
should see `Open_Palm` with a confidence score.

> **About frame rate.** On the development machine the webcam is capped at
> 15 fps by its own driver at every resolution — capture-only and full-pipeline
> rates are identical, so MediaPipe is not the bottleneck. 15 fps is perfectly
> usable. If yours is lower *and* capture alone is fast, see
> [Troubleshooting](08-troubleshooting.md).

### Speech

```bash
python -m jarvis_gesture_voice.voice_engine --listen
```

Say "open terminal", "new tab", "volume up". Prints the transcript and the
parsed intent; executes nothing.

```bash
python -m jarvis_gesture_voice.voice_engine --list-devices   # if the wrong mic is used
```

Set `voice.input_device` in `settings.json` to the index you want.

---

## Step 7 — Run it

### Dry run first

```bash
python -m jarvis_gesture_voice.main --dry-run
```

Full application — GUI, camera, microphone — but actions are **logged, not
performed**. Double clap and confirm the state flips to RUNNING and you hear the
greeting.

### Live

```bash
python -m jarvis_gesture_voice.main
```

### CLI options

| Flag | Effect |
|---|---|
| `--dry-run` | Log actions, control nothing |
| `--no-gui` | Headless (terminal only) |
| `--no-voice` | Disable voice |
| `--no-gesture` | Disable gestures |
| `--head` | Enable head gestures |
| `--autostart` | Start RUNNING, skip the clap |
| `--config PATH` | Alternative settings file |
| `--log-level DEBUG` | Verbose logging |

---

## Step 8 — Use it

**Double clap** in front of the camera. The header turns green, shows RUNNING,
and it greets you out loud. Double clap again to stop.

### Try in order

1. **Cursor** — point your index finger, move it slowly
2. **Click** — pinch thumb and index (~420 ms delay is deliberate; see
   [Algorithms](05-algorithms.md))
3. **Right click** — two quick pinches
4. **Drag** — pinch, hold ~350 ms, move, release
5. **Scroll** — raise index + middle, move up/down
6. **Swipe** — open palm, sweep left/right for workspaces
7. **Voice** — "open terminal", "new tab", "type hello world", "volume up"
8. **Pause** — pinch with both hands (suspends gestures, keeps the session)

### Browser tab targeting

For **"close LinkedIn"** to work, launch the browser **through Jarvis**:

> "open chrome"

That adds `--remote-debugging-port=9222`. The General tab shows
`CDP: connected` when live.

If Chrome is already open without the flag, quit it fully and relaunch by voice,
or:

```bash
google-chrome --remote-debugging-port=9222 &
```

Without CDP, Jarvis **says it cannot see your tabs** rather than closing the
focused one — closing the wrong page is not a degraded version of the request.

---

## Step 9 — Tune it

Everything in the **Gestures** and **Voice** tabs applies immediately — engines
read config per frame.

Common first adjustments:

| Symptom | Fix |
|---|---|
| Cursor jitters when still | Lower `cursor.min_cutoff` |
| Cursor lags when moving fast | Raise `cursor.beta` |
| Clicks fire accidentally | Lower `pinch_close`, raise `pinch_open` |
| Pinch not detected | Raise `pinch_close` |
| Claps missed | Lower `clap.min_closing_speed` |
| Claps fire accidentally | Raise it, and keep audio confirmation on |
| Have to reach too far | Lower `cursor.active_region_x/y` |

**Save settings** in the General tab writes `settings.json`.

---

## Stopping it

| Method | When |
|---|---|
| **Double clap** | Normal — assistant stops, app keeps running |
| **STOP button** | Header, always visible. Immediate |
| **Ctrl+C** | In the terminal. Releases virtual devices cleanly |
| **Close the window** | Full shutdown |

The pointer is also released whenever your hand leaves the frame, and virtual
devices are destroyed on exit — a crash cannot leave a button stuck down.

---

## Other distributions

The uinput approach is distribution-agnostic; three things may need adjusting.

**Package names** (Step 1):

| Fedora | Debian / Ubuntu | Arch |
|---|---|---|
| `python3-tkinter` | `python3-tk` | `tk` |
| `python3-devel` | `python3-dev` | — |
| `kernel-headers` | `linux-headers-$(uname -r)` | `linux-headers` |
| `espeak-ng` | `espeak-ng` | `espeak-ng` |
| `wl-clipboard` | `wl-clipboard` | `wl-clipboard` |

**Terminal binary.** Edit `LINUX_APPS["terminal"]` in `config.py` — candidates
are tried in order, so just add yours to the front.

**Non-GNOME desktops.** Window-management hotkeys in `LINUX_HOTKEYS` are GNOME
defaults. KDE, Sway and others use different chords; edit the table to match.

**X11 sessions** work fine — uinput is session-agnostic and needs the same setup.
