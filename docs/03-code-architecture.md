# 3. Code Architecture

A module-by-module walkthrough: what each file owns, the classes that matter,
and where to add things.

## Layout

```
jarvis_gesture_voice/
├── main.py                  entry point, thread wiring, lifecycle, CLI
├── events.py                Action dataclasses + AssistantState
├── config.py                typed config, JSON persistence, platform tables
│
├── gesture_engine.py        camera + MediaPipe + gesture classification
├── voice_engine.py          microphone + STT + command parsing
├── action_executor.py       queue consumer, action dispatch
│
├── gui.py                   customtkinter settings & debug window
├── tts.py                   text to speech
│
├── backends/                HOW to press keys and move the mouse
│   ├── __init__.py          InputBackend protocol, DryRunBackend, factory
│   ├── linux_uinput.py      virtual kernel devices (Wayland-capable)
│   └── windows.py           pynput
│
├── integrations/            WHAT to talk to on the desktop
│   ├── __init__.py          per-platform re-export
│   ├── browser_cdp.py       Chrome DevTools Protocol tab control
│   ├── desktop_linux.py     app launch, MPRIS media, wpctl volume
│   └── desktop_windows.py   app launch (media/volume fall back to keys)
│
├── stt/                     speech recognition backends
│   ├── __init__.py          STTBackend protocol, Transcript, factory
│   ├── vosk_backend.py      offline, fast, grammar-constrained
│   └── whisper_backend.py   offline, accurate, heavier
│
├── tools/
│   ├── setup_linux.sh       one-time udev + group setup
│   ├── test_uinput.py       input-injection probe
│   └── download_models.py   fetch models (~55 MB)
│
└── models/                  downloaded, gitignored
```

The split between `backends/` and `integrations/` is worth naming explicitly:

- **`backends/`** is *how* to synthesise input — press a key, move the pointer.
  One implementation per platform, all interchangeable.
- **`integrations/`** is *what* to talk to — launch an app, close a browser tab,
  set the volume. These are specific services, not interchangeable.

---

## `events.py` — the vocabulary

Defines every `Action` the system can express, as **frozen dataclasses with
`slots=True`**.

```python
@dataclass(frozen=True, slots=True)
class Click(Action):
    button: Literal["left", "right", "middle", "double"] = "left"
```

### Why dataclasses instead of dicts

The original design sketch used `{"type": "CLICK", "button": "left"}`. Typed
objects are better here for concrete reasons:

- A typo in a field name fails **where the action is constructed**, not silently
  in an executor branch that never matches.
- `Literal["left", "right", ...]` documents the valid values and a type checker
  enforces them.
- The executor dispatches with `match`, which destructures cleanly:
  ```python
  case Click(button=button):
      self.backend.click(button)
  ```
- `frozen=True` means an action cannot be mutated after being queued.
- `slots=True` avoids a per-instance `__dict__` — these are allocated ~30×/sec.

Every action carries a keyword-only `source` string ("pinch", "voice",
"double-clap") that flows into logs and the debug panel, so you can always see
*why* something happened.

### `AssistantState`

Thread-safe running/paused flags built on `threading.Event`, plus a listener
list for state-change callbacks. The key method:

```python
@property
def accepts_actions(self) -> bool:
    return self._running.is_set() and not self._paused.is_set()
```

Both engines consult this before emitting.

---

## `config.py` — typed configuration

Nested dataclasses, one per concern (`CursorConfig`, `ClickConfig`,
`ClapConfig`, …), assembled into a top-level `AppConfig`.

### Live mutation

The GUI mutates these objects directly, and the engines read
`self.config.click.pinch_close` **every frame** rather than caching it. That is
why moving a slider takes effect immediately with no restart.

### Forgiving JSON merge

`_merge_into` walks the loaded dict against the dataclass tree and:

- ignores unknown keys, so an old settings file survives new fields being added
- leaves missing keys at their defaults, so a partial file is valid
- recurses into nested dataclasses

Verified:

```python
# settings.json contains only {"gesture":{"cursor":{"beta":0.09},"bogus":1},"nope":2}
cfg.gesture.cursor.beta        # 0.09   — applied
cfg.gesture.cursor.min_cutoff  # 1.2    — default kept
```

### Platform tables

`app_table()` and `hotkey_table()` return the right dict for the current OS.
Apps are lists of **candidate commands tried in order**, because a logical name
maps to different binaries across distributions:

```python
"terminal": [["ptyxis", "--new-window"], ["gnome-terminal"], ["kgx"],
             ["konsole"], ["xterm"]],
```

---

## `gesture_engine.py` — vision

The largest module. Four layers.

### Layer 1: `OneEuroFilter`

Adaptive cursor smoothing. See [Algorithms](05-algorithms.md) for the maths.

### Layer 2: landmark helpers

Pure functions over MediaPipe's 21 landmarks:

| Function | Returns |
|---|---|
| `hand_scale(lm)` | Wrist→middle-knuckle distance — the normalisation reference |
| `palm_center(lm)` | Mean of wrist + four knuckles |
| `pinch_ratio(lm)` | Thumb–index distance **in hand-widths** |
| `fingers_extended(lm)` | `{"index": True, "middle": False, ...}` |

`fingers_extended` compares distance-from-wrist of the tip versus the PIP joint,
rather than comparing y-coordinates. That makes it rotation-invariant — it still
works with the hand sideways or upside down.

### Layer 3: stateful detectors

Each is a dataclass holding its own history and hysteresis state:

| Detector | Detects | State held |
|---|---|---|
| `PinchDetector` | click / double / drag | Schmitt-trigger flag, timers, pending click |
| `ScrollTracker` | two-finger scroll | Anchor Y position |
| `SwipeDetector` | directional palm travel | Ring buffer of positions |
| `ClapDetector` | single and double clap | Distance history, clap times, audio peaks |
| `HeadGestureDetector` | nod / shake / tilt | Pitch & yaw ring buffers |

All timestamp fields are initialised to `float("-inf")`, not `0.0`. They are
compared against a caller-supplied clock, and `0.0` only behaves as "long ago"
because `time.monotonic()` happens to return a large number. Anchoring to `-inf`
keeps the cooldowns correct on any time base — this was a real bug caught by
testing with a synthetic clock.

### Layer 4: `GestureEngine`

Owns the camera, the MediaPipe tasks, and the classification pipeline.

```python
GestureEngine(config, state, emit=..., set_cursor=...)
```

Note the **two separate callbacks**: `emit` for discrete actions,
`set_cursor` for positions. That split is what routes cursor updates around the
FIFO queue.

Key methods:

| Method | Runs on | Purpose |
|---|---|---|
| `_run` | gesture thread | Capture loop; submits frames, never blocks |
| `_on_result` | MediaPipe thread | Entry point for classification |
| `_process_result` | MediaPipe thread | Clap first, then the state gate, then gestures |
| `_handle_single_hand` | MediaPipe thread | Swipe → scroll → cursor → pinch, in priority order |
| `_emit` | MediaPipe thread | The state gate |
| `render_preview` | **GUI thread** | Draws annotations on demand |

`render_preview` is pulled by the GUI rather than pushed by the capture loop, so
annotation cost is only paid when the preview panel is actually visible.

### Standalone mode

```bash
python -m jarvis_gesture_voice.gesture_engine --preview
```

Runs the full vision pipeline with a no-op executor — prints actions instead of
performing them. Safe for tuning thresholds.

---

## `voice_engine.py` — speech

### The parser

An ordered list of `Rule(pattern, build)`:

```python
Rule(re.compile(r"\bnew\s+tab\b"), _hotkey("ctrl", "t")),
Rule(re.compile(r"\bclose\s+(?P<target>.+?)\s*(?:tab)?$"), _build_close),
```

`parse_command` normalises (lowercase, strip punctuation, collapse whitespace)
then walks the rules and returns the first non-`None` result.

**Order matters.** `close this window` must be tried before the general
`close ...` rule, or it would be parsed as "close the tab named 'this window'".

A builder returning `None` means "matched the shape but not a valid target" —
the loop then continues to later rules. That is how `"start typing"` avoids
being parsed as "launch an application called *typing*".

It is deliberately rule-based: predictable, instant, offline, and trivially
testable. `parse_command` is a single function returning an `Action`, which is
exactly the seam an LLM parser would slot into — see
[Future: AI Assistant](09-future-ai-assistant.md).

### Grammar-constrained recognition

`command_vocabulary()` returns the ~97 words Vosk is allowed to produce.
Restricting the recogniser this way is a large accuracy win: "close this tab"
cannot come back as "close this cab", because "cab" is not in the grammar.

The catch: **only real spoken words belong in the vocabulary.** Vosk silently
drops any word missing from the model's lexicon, taking every command that needs
it along with it. Testing surfaced three such words — `backspace`, `unmute` and
`vscode` — so the vocabulary now uses spoken forms (`back space`, `vs code`) and
`SPOKEN_APP_NAMES` is kept separate from `APP_ALIASES` for exactly this reason.

### Dictation mode

The problem: a grammar-constrained recogniser physically cannot transcribe
arbitrary text, but `type hello world` requires exactly that.

The solution acts on a **partial** result:

```python
def _maybe_enter_dictation(self, partial: str) -> None:
    words = partial.strip().split()
    if words and words[-1] in DICTATION_TRIGGERS:
        self._dictating = True
        self._backend.set_free_form(True)
```

Because partial results arrive *while you are still speaking*, hearing "type"
lets the engine swap to an unconstrained recogniser mid-sentence. The trigger
word is consumed with the old recogniser and everything after it is captured
free-form. After the utterance is typed, it switches back.

Two recognisers are kept alive simultaneously so the swap costs nothing.

### Standalone mode

```bash
python -m jarvis_gesture_voice.voice_engine --listen
python -m jarvis_gesture_voice.voice_engine --list-devices
```

---

## `action_executor.py` — the single consumer

### `CursorMailbox`

Twenty lines that solve the cursor-lag problem:

```python
def set(self, x, y):          # overwrite, never append
    with self._lock: self._value = (x, y)

def take(self):               # read and clear
    with self._lock:
        value, self._value = self._value, None
        return value
```

### `ActionExecutor._dispatch`

One `match` statement over every action type. Handlers that need more than a
single backend call get their own method (`_launch`, `_close_tab`, `_media`,
`_volume`, `_toggle_assistant`).

The **integration-first, keys-second** pattern appears throughout:

```python
def _media(self, media: str) -> None:
    if integrations.media_action(media):   # MPRIS: targets the real player
        return
    self.backend.hotkey(MEDIA_KEYS[media]) # fallback: blind media key
```

MPRIS is preferred because it addresses the specific player over D-Bus and works
when it is minimised or on another workspace. A media key just goes to whatever
the desktop decides should receive it.

### `_toggle_assistant`

Flips state, picks a random greeting or farewell, speaks it, and — on stop —
releases the left mouse button, so a stop mid-drag cannot leave it held.

---

## `backends/` — input synthesis

### The protocol

```python
class InputBackend(Protocol):
    name: str
    def move_to(self, x: float, y: float) -> None: ...   # normalized 0..1
    def click(self, button: str = "left") -> None: ...
    def mouse_down(self, button: str = "left") -> None: ...
    def mouse_up(self, button: str = "left") -> None: ...
    def scroll(self, amount: int, horizontal: bool = False) -> None: ...
    def hotkey(self, *keys: str) -> None: ...
    def type_text(self, text: str) -> None: ...
    def close(self) -> None: ...
```

`move_to` takes **normalized coordinates**, not pixels. With an absolute uinput
pointer the 0–65535 axis range is mapped to the screen by the compositor, so the
screen resolution never has to be queried at all. The Windows backend converts to
pixels internally because pynput needs them.

### `linux_uinput.py`

Creates **two** virtual devices — a keyboard and a pointer. Separately, because
libinput classifies a device by its whole capability set, and one device
advertising both keys and absolute axes tends to be misread as a tablet.

Three details that are easy to get wrong:

**Device settle delay.** libinput needs ~0.6 s to notice and open a new device.
Events written before that are dropped silently. This is the most common reason
a uinput script "does nothing".

**Capabilities are fixed at creation.** Every key that might ever be sent must be
advertised up front, including the high-resolution scroll axes. Anything outside
the declared set is discarded at write time.

**Absolute vs relative.** Absolute is strongly preferred — libinput applies no
pointer acceleration to absolute devices, so hand position maps to screen
position exactly. The relative fallback has to dead-reckon and periodically
re-home against the (0,0) clamp, and acceleration means a delta is not a pixel
count. `tools/test_uinput.py` determines which your compositor supports.

**Typing.** uinput sends scancodes, not characters, so the direct path assumes a
US layout. Anything outside the ASCII map is routed through `wl-copy` + Ctrl+V,
which is layout-independent.

`close()` releases any held buttons before destroying the devices.

---

## `integrations/browser_cdp.py`

Tab targeting by name, using only the **plain HTTP** DevTools endpoints:

| Endpoint | Purpose |
|---|---|
| `/json/version` | Availability probe |
| `/json/list` | Enumerate tabs (filtered to `type == "page"`) |
| `/json/close/<id>` | Close a tab |
| `/json/activate/<id>` | Focus a tab |

No WebSocket, therefore **no dependency beyond the standard library**. A
WebSocket would only be needed for richer operations like evaluating JavaScript.

`find_tab` matches a substring against title *and* URL, then retries against the
bare domain stem so "linkedin.com" still matches a search for "linkedin".

---

## `stt/` — speech backends

```python
class STTBackend(Protocol):
    name: str
    def accept(self, pcm: bytes) -> Transcript | None: ...
    def flush(self) -> Transcript | None: ...
    def set_free_form(self, enabled: bool) -> None: ...
    def reset(self) -> None: ...
    def close(self) -> None: ...
```

**Vosk** is genuinely streaming: feed it PCM, get partial results as you speak
and a final result at the end of an utterance.

**Whisper** is not — it transcribes whole utterances. So `WhisperBackend`
buffers audio and uses an energy-based endpointer (RMS below threshold for
0.6 s ends the utterance) before transcribing in one go. It also keeps trailing
silence in the buffer, because cutting a word's tail hurts accuracy.
`set_free_form` is a no-op there, since Whisper is always unconstrained.

The factory falls back to Vosk if Whisper cannot be imported.

---

## `gui.py`

Runs on the **main thread**, because Tk requires it.

Two Tkinter-specific hazards, both fixed and worth knowing if you extend the UI:

**Tk variables get garbage collected.** A `BooleanVar` referenced only by its
widget will be collected, silently breaking the switch. They are kept in
`self._variables`.

**Tk is not thread-safe.** `set_status()` is called from the executor thread, so
it only puts a string on a `queue.Queue`; `_drain_messages()` moves it into the
log on the Tk thread during the normal refresh cycle.

The camera preview is rendered as a `CTkImage` inside the window rather than via
`cv2.imshow`, which is not thread-safe and would open a second XWayland window.

---

## Adding things — worked examples

### A voice command

One entry in `COMMAND_RULES` (before any more general rule that would shadow it):

```python
Rule(re.compile(r"\bsplit\s+screen\b"), _hotkey("super", "left")),
```

Then add the words to `command_vocabulary()` so grammar-constrained recognition
can produce them. **Use real spoken words only.**

### A gesture

1. Add a name to `GestureName` in `events.py`.
2. Write a detector dataclass, or extend `_handle_single_hand`.
3. Add a config section if it needs thresholds.
4. Add a GUI switch/slider.

### An action type

1. Add the frozen dataclass to `events.py`.
2. Add a `case` to `ActionExecutor._dispatch`.
3. Emit it from an engine.

### A platform

Implement the eight `InputBackend` methods, add a branch to `create_backend`,
add `app_table`/`hotkey_table` entries, and a `desktop_<platform>.py`.

### A speech engine

Implement the five `STTBackend` methods and add a branch to
`stt.create_backend`.
