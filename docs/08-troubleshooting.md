# 8. Troubleshooting

Symptom → cause → fix. Linux items are marked 🐧, Windows 🪟, both 🌐.

## First: narrow it down

Run this and read where it stops:

```bash
python -m jarvis_gesture_voice.main --log-level DEBUG --dry-run
```

| Log line | Means |
|---|---|
| `Gesture engine running` | Camera + MediaPipe OK |
| `Camera N opened at 640x480` | Capture OK |
| `Voice engine running (vosk)` | Microphone + STT OK |
| `Action executor running (backend=uinput)` | Real input backend active |
| `Action executor running (backend=dry-run)` | **Not injecting input** — expected with `--dry-run` |
| `Voice command 'x' -> Click` | Parser OK |
| `[dry-run] click(left)` | Full pipeline OK |

**If pinching logs `[dry-run] click(left)`, everything works except input
synthesis.** That isolates the problem to the backend.

---

## Installation

### 🐧 `error: command 'gcc' failed` when installing evdev

`evdev` has no wheel and compiles locally.

```bash
sudo dnf install python3-devel gcc kernel-headers
```

### 🌐 `ModuleNotFoundError: No module named 'tkinter'`

Not a pip package — it ships with your interpreter.

```bash
sudo dnf install python3-tkinter          # Fedora
sudo apt install python3-tk               # Debian/Ubuntu
```

🪟 Reinstall Python from python.org with **"tcl/tk and IDLE"** ticked.

### 🌐 `hasattr(mediapipe, 'solutions')` is False

**This is correct.** MediaPipe 1.0 removed the legacy API. The project uses
Tasks. Nothing is wrong.

### 🌐 pip cannot find a matching distribution

Check your Python version (`python --version`). If below 3.11, install a newer
one. If you are on 3.14 and a package fails, report which — the full stack is
verified working on 3.14.7.

---

## Input control

### 🐧 Gestures are recognised but nothing moves

Look for this at startup:

```
Could not create uinput devices ("/dev/uinput" cannot be opened for writing).
```

Run through all four:

```bash
ls -l /dev/uinput                       # want: crw-rw---- root input
id -nG | grep -o input                  # want: input
lsmod | grep uinput                     # want: a line
cat /etc/udev/rules.d/99-jarvis-uinput.rules
```

| Wrong | Fix |
|---|---|
| Permissions are `root root` | `sudo ./jarvis_gesture_voice/tools/setup_linux.sh` |
| `id -nG` lacks `input` | **Log out and back in** — this is the usual cause |
| Module not loaded | `sudo modprobe uinput` |
| Rule file missing | Re-run the setup script |

> The setup script prints permissions before udev finishes, so it may show
> `root root`. Re-check afterwards.

### 🐧 test_uinput.py reports NONE

Permissions. Work through the table above. If `evdev.UInput()` succeeds but no
strategy works, report your `mutter --version` and session type.

### 🐧 Cursor moves but is wrong / drifts / hits edges

You are probably in relative mode. Check `settings.json`:

```json
{ "executor": { "pointer_mode": "absolute" } }
```

Run `tools/test_uinput.py` to confirm which your compositor supports. Relative
mode uses dead reckoning against libinput's pointer acceleration and is inherently
less exact — absolute is strongly preferred.

### 🪟 Cursor does not move

Test pynput directly, bypassing this project:

```cmd
python -c "from pynput.mouse import Controller; import time; m=Controller(); m.position=(500,500); time.sleep(0.3); print(m.position)"
```

If that fails, it is pynput/Windows. Common causes: antivirus or anti-cheat
blocking synthetic input; the app needing elevation; Microsoft Store Python.

### 🪟 Cursor is confined to one monitor / offset

**Known limitation.** The Windows backend uses `GetSystemMetrics(0/1)`, which
returns the primary monitor only. Multi-monitor mapping is unimplemented.

### 🌐 Typed text has wrong characters

🐧 uinput sends scancodes, not characters — the direct path assumes **US
QWERTY**. Non-ASCII goes via the clipboard:

```bash
sudo dnf install wl-clipboard
```

For a non-US layout, either switch to US while dictating, or extend `CHAR_MAP`
in `backends/linux_uinput.py`.

### 🐧 A mouse button is stuck after a crash

Virtual devices die with the process, so this should self-resolve. If not:

```bash
python -c "
import evdev
from evdev import ecodes as e
d = evdev.UInput({e.EV_KEY:[e.BTN_LEFT]})
d.write(e.EV_KEY, e.BTN_LEFT, 0); d.syn(); d.close()"
```

---

## Camera

### 🌐 Could not open the webcam

```bash
ls /dev/video*                                    # 🐧 device exists?
fuser -v /dev/video0                              # 🐧 who has it?
```

🪟 Settings → Privacy & security → Camera → *Let desktop apps access your camera*.

Close anything else using it (Zoom, Teams, OBS, browser tabs). If you have
multiple cameras:

```json
{ "gesture": { "camera": { "device_index": 1 } } }
```

### 🌐 Low frame rate

**First find out whether it is your camera or the code:**

```bash
python -c "
import cv2, time
cap = cv2.VideoCapture(0)
cap.set(cv2.CAP_PROP_FRAME_WIDTH, 640); cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 480)
for _ in range(5): cap.read()
t=time.time(); n=0
while time.time()-t < 3:
    ok,_ = cap.read(); n += ok
print(f'capture-only: {n/3:.1f} fps')
cap.release()"
```

| Result | Meaning | Fix |
|---|---|---|
| Capture-only ≈ your app FPS | **Camera is the limit** | Nothing to fix — the development machine caps at 15 fps this way |
| Capture-only much higher | **Inference is the limit** | Lower resolution, or `max_hands: 1` |

To reduce inference cost:

```json
{ "gesture": { "camera": { "width": 480, "height": 360 }, "max_hands": 1 } }
```

> `max_hands: 1` **disables double-clap detection**, which needs both hands.
> Use `--autostart` and the GUI STOP button instead.

Also: disable head tracking (a second model), and close the preview panel.

### 🌐 Hand tracked but gestures unreliable

Improve lighting first — MediaPipe degrades badly in dim light. Keep your hand
30–60 cm from the camera against an uncluttered background.

Then tune (see [Algorithms](05-algorithms.md)):

| Symptom | Fix |
|---|---|
| Pinch not detected | Raise `click.pinch_close` toward 0.5 |
| Clicks fire accidentally | Lower `pinch_close`, raise `pinch_open` |
| Cursor jitters | Lower `cursor.min_cutoff` |
| Cursor lags | Raise `cursor.beta` |

---

## Microphone & speech

### 🌐 Could not open the microphone

```bash
python -m jarvis_gesture_voice.voice_engine --list-devices
```

Then set the index:

```json
{ "voice": { "input_device": 3 } }
```

🪟 Settings → Privacy & security → Microphone → allow desktop apps.

### 🌐 Nothing is transcribed

Watch the **Mic level** meter in the Debug tab while speaking.

| Meter | Cause |
|---|---|
| Flat | Wrong device, muted, or OS permission denied |
| Moves, no text | Speak closer and more clearly; try `--no-grammar` |

### 🌐 Commands misheard

Grammar-constrained recognition is on by default and should make this rare. If a
specific phrase never works, its words may be missing from the vocabulary.

**Important:** only real spoken words work. Vosk silently drops anything absent
from the model's lexicon. Three were found during development — `backspace`,
`unmute`, `vscode` — now handled as `back space` and `vs code`.

For much better accuracy at higher CPU cost:

```bash
pip install faster-whisper
```

then set the engine to `whisper` in the Voice tab and restart.

### 🌐 "type ..." produces garbage

Expected if you disabled grammar mode oddly. Normally, saying "type" swaps to an
unconstrained recogniser mid-sentence. Check the Debug tab shows
`[dictating]`. Say "stop typing" to exit.

---

## Double clap

### 🌐 Never triggers

Both hands must be **fully visible** in frame. Then:

```json
{ "gesture": { "clap": {
    "min_closing_speed": 1.5,
    "close_distance": 1.4,
    "require_audio_confirm": false
}}}
```

Test with the preview — the Gesture label shows `double_clap` when detected.

Note a clap needs **proximity and closing speed**: slowly bringing your hands
together deliberately does nothing.

### 🌐 Fires accidentally

Raise `min_closing_speed` (try 3.0), lower `close_distance` (try 0.9), and make
sure `require_audio_confirm` is **on** — the microphone cross-check removes most
false positives.

---

## Browser tabs

### 🌐 "I can't see your tabs"

Working as designed: CDP is not connected, and Jarvis refuses to close the
focused tab rather than closing the wrong page.

```bash
curl -s http://127.0.0.1:9222/json/version    # test
```

Fix: **quit the browser completely** (check the tray — a background instance
ignores the flag), then say "open chrome" so Jarvis adds the flag itself.

Manually:

```bash
google-chrome --remote-debugging-port=9222 &     # 🐧
start chrome --remote-debugging-port=9222        # 🪟
```

### 🌐 "No tab matching X"

Matching is substring, against title **and** URL, case-insensitive, with a retry
on the bare domain. List what CDP actually sees:

```bash
curl -s http://127.0.0.1:9222/json/list | python -m json.tool | grep -E '"(title|url)"'
```

---

## GUI

### 🌐 Window does not appear

Check tkinter is installed (see Installation). Try `--no-gui` to confirm the
rest works.

### 🌐 Preview pane is blank

Camera problem, not GUI — see the camera section. Confirm `show_preview` is on
in the Gestures tab.

### 🌐 Sliders have no effect

Most apply live. **Exceptions needing a restart:** STT engine choice, head
tracking, `dry_run`, camera resolution.

---

## Media & volume

### 🐧 Nothing happens

```bash
busctl --user list | grep -i mpris        # players present?
wpctl get-volume @DEFAULT_AUDIO_SINK@     # volume works?
```

MPRIS needs a running player. Falls back to media keys if absent.

### 🪟 Media keys hit the wrong app

**Expected.** Windows has no MPRIS, so media keys go wherever Windows decides.
Focus the intended player first.

---

## Performance

### 🌐 High CPU

| Cause | Fix |
|---|---|
| Head tracking | Disable it (second model) |
| Preview | Switch away from the Debug tab |
| Whisper | Use Vosk |
| Two hands | `max_hands: 1` (disables double clap) |
| Resolution | Lower `camera.width`/`height` |

### 🌐 Cursor lags behind hand

If FPS is fine, this is filtering, not throughput: raise `cursor.beta`, or raise
`cursor.min_cutoff`.

Cursor positions bypass the action queue by design, so queue backlog is not a
possible cause here.

---

## Getting help

Include:

```bash
python -m jarvis_gesture_voice.main --log-level DEBUG --dry-run 2>&1 | head -50
python --version && pip list
uname -a && echo $XDG_SESSION_TYPE     # 🐧
```

Plus: what you did, what you expected, what happened, and whether `--dry-run`
logged the action you wanted.
