# 2. System Architecture

## The one-sentence version

Two independent engines convert noisy sensor input into typed `Action` objects,
push them onto a queue, and a single executor drains that queue and drives one
platform backend that talks to the operating system.

## High-level flow

```
   ┌──────────┐                                        
   │  webcam  │──▶ GestureEngine ──┐                    
   └──────────┘                    │                    
                                   ├──▶ Action queue ──▶ ActionExecutor
   ┌──────────┐                    │    (+ cursor          │
   │   mic    │──▶ VoiceEngine  ───┘     mailbox)          │
   └──────────┘                                            │
                                            ┌──────────────┼──────────────┐
                                            ▼              ▼              ▼
                                       backends/     integrations/     tts.py
                                       (mouse,       (apps, browser   (speech)
                                        keyboard)     tabs, media,
                                                      volume)
                                            │              │              │
                                            └──────────────┴──────────────┘
                                                           ▼
                                                  Operating System
```

Both engines also read a shared `AssistantState`, which gates whether they emit
anything at all.

## Why a queue in the middle

The queue is not incidental plumbing. It buys four specific things:

1. **One thread touches the OS.** Input injection is inherently stateful — a
   `mouse_down` must be matched by a `mouse_up`, modifier keys must be released
   in the right order. Serialising all of it onto the executor thread removes an
   entire class of race condition.

2. **`--dry-run` is a one-line change.** Swap `UinputBackend` for
   `DryRunBackend` and the whole application becomes safe to test. Nothing else
   in the codebase knows or cares.

3. **Engines cannot block on slow actions.** Launching Chrome takes hundreds of
   milliseconds. If the vision loop called `subprocess.Popen` directly, it would
   drop frames every time you opened an app.

4. **Actions are inspectable.** Because they are plain frozen dataclasses, they
   can be logged, counted, replayed or tested without a machine attached.

## Threading model

| Thread | Owns | Notes |
|---|---|---|
| **main** | Tk event loop (GUI) | Tk *requires* the main thread. This inverts the usual "put the GUI on a worker" advice. |
| **gesture** | Webcam capture, submits frames to MediaPipe | Never blocks on inference |
| *(MediaPipe internal)* | Result callbacks → gesture classification | Created by MediaPipe's dispatcher; where detectors run |
| **voice** | Microphone stream, speech recognition | |
| *(PortAudio internal)* | Audio callback | Does almost nothing — see below |
| **executor** | Drains the queue, drives the backend | The only thread that touches the OS |
| **tts** | Speaks queued messages | So a slow synthesiser never stalls vision |

### Rules that keep this safe

- **The PortAudio callback does almost nothing.** It computes one peak level and
  puts bytes on a queue. Blocking inside an audio callback causes glitches
  across the entire system audio stack, not just this app.
- **The GUI never reads engine state from another thread.** It polls with
  `after(60ms)`. Status messages from the executor go through a
  `queue.Queue` and are drained on the Tk thread, because Tk is not thread-safe.
- **Detectors are only touched by the MediaPipe callback thread.** They hold
  mutable state (ring buffers, Schmitt-trigger flags) and are never shared.
- **Shared state is either atomic or lock-protected.** `AssistantState` wraps
  `threading.Event`. The latest video frame and the cursor mailbox use locks.

## The action pipeline

### Two paths, on purpose

```
discrete actions ──▶ queue.Queue (FIFO)  ──┐
                                           ├──▶ executor loop
cursor positions ──▶ CursorMailbox (slot) ─┘
```

**Discrete actions** (click, hotkey, launch) go through a normal FIFO. Order
matters and none may be dropped.

**Cursor positions do not go through the queue.** This is the single most
important performance decision in the project.

Gesture tracking produces a position every frame — 15–30 per second, forever,
whenever a hand is visible. If those were queued behind a slow action like
launching an application, they would pile up, and the executor would then replay
a backlog of *stale* positions. The pointer would visibly trail your hand by
seconds and then lurch to catch up.

So cursor positions go into a **single-slot mailbox** that overwrites rather
than appends. An old cursor position has no value once a newer one exists.

The executor loop then reads:

```python
while not stopped:
    drain up to 32 discrete actions from the queue   # order preserved
    position = cursor.take()                          # newest only, or None
    if position: backend.move_to(*position)
    sleep(0.004)
```

Discrete actions are drained **first** so that a click lands where the cursor was
just asked to go, not one frame behind it.

## Assistant state machine

```
        double clap / GUI toggle / "go to sleep"
   ┌────────────────────────────────────────────┐
   │                                            │
   ▼                                            │
STOPPED ──── double clap ────▶ RUNNING ─────────┘
                                 │  ▲
                    both-hand    │  │  both-hand pinch
                      pinch      ▼  │
                              PAUSED
```

| State | Cursor & commands | Double clap | Camera & mic |
|---|---|---|---|
| **STOPPED** | Ignored | Listened for | Running |
| **RUNNING** | Active | Listened for | Running |
| **PAUSED** | Ignored | Listened for | Running |

Three consequences worth understanding:

**The camera and microphone keep running while stopped.** They have to — the
clap detector is a *vision* detector, so the video pipeline must stay alive to
notice the gesture that turns everything back on. Only *emission* is gated.

**The microphone also keeps running while stopped**, because the clap detector
optionally cross-checks a visual clap against a microphone transient. That
confirmation must work when the assistant is off, since that is exactly when a
clap matters most.

**PAUSED exists so you can stop gesture control without giving up the session.**
Stopping and restarting replays the greeting; pausing does not.

The gate is implemented in one place, `GestureEngine._emit`:

```python
def _emit(self, action):
    # AssistantToggle always passes: while stopped, the double clap
    # is the only way to start again.
    if isinstance(action, AssistantToggle) or self.state.accepts_actions:
        self._emit_action(action)
```

## Vision data flow in detail

```
cv2.VideoCapture.read()          [gesture thread]
        │  BGR ndarray
        ▼
cv2.flip(frame, 1)               mirror, so hand-right = cursor-right
        │
        ▼
cv2.cvtColor(BGR → RGB)
        │
        ▼
mp.Image(SRGB, data=rgb)
        │
        ▼
recognizer.recognize_async(image, timestamp_ms)     returns immediately
        │
        ⋮  (MediaPipe dispatcher thread)
        ▼
_on_result(result, image, ts)
        │
        ├─▶ store result for the preview
        ├─▶ ClapDetector          ← runs even while STOPPED
        ├─▶ [gate: accepts_actions]
        ├─▶ two-hand gestures
        └─▶ single-hand: swipe → scroll → cursor → pinch
```

Two details that matter:

**`recognize_async` returns immediately.** Inference happens on MediaPipe's own
thread, so the capture loop never blocks and frame rate is bounded by the camera,
not the model.

**Timestamps must increase monotonically.** They are derived from a monotonic
clock at capture time. In `LIVE_STREAM` mode MediaPipe drops frames it cannot
keep up with — correct behaviour for live input, and the reason a burst of
frames submitted faster than real time yields fewer callbacks than frames.

**Classification order is deliberate.** Swipe is checked before scroll, and
scroll before cursor, because the more specific gesture should win. A hand
swiping across the frame should not also drag the cursor along with it.

## Audio data flow in detail

```
PortAudio callback           [PortAudio thread — must stay fast]
   ├─▶ peak level  ──▶ input_level (GUI meter)
   ├─▶ peak > 0.28 ──▶ GestureEngine.note_audio_peak(t)   clap confirmation
   └─▶ queue.put_nowait(pcm)      drops on full, never blocks
        │
        ▼
   voice thread
        │
        ▼
   STTBackend.accept(pcm)  ──▶ Transcript(text, is_final) | None
        │
        ├─ partial ─▶ check for dictation trigger ("type")
        │
        └─ final ───▶ [gate: accepts_actions]
                          │
                          ├─ dictating? ─▶ TypeText
                          ├─ wake word check
                          └─ parse_command(text) ─▶ Action | None
```

The audio queue is bounded (64 blocks) and **drops** when full rather than
blocking. A stalled consumer must never back-pressure into the audio callback.

## Failure behaviour

Every external dependency can be absent, and the design degrades in a defined
way rather than crashing:

| Missing | Behaviour |
|---|---|
| `/dev/uinput` permission | Falls back to `DryRunBackend`; logs the exact fix. Everything else still runs, so you can see recognition working. |
| Webcam | Gesture engine reports an error into the GUI; voice still works |
| Microphone | Voice engine reports an error; gestures still work |
| Vision model file | Preflight warning at startup naming the download command |
| Vosk model | Same |
| CDP not connected | Tab-targeted commands **refuse and say why** |
| MPRIS player absent | Media falls back to media keys |
| `wpctl` absent | Volume falls back to volume keys |
| `espeak-ng` absent | Messages are logged, not spoken |
| `faster-whisper` not installed | Falls back to Vosk with a log line |

The principle: **a missing optional component degrades one feature, never the
application.**

## Extension points

The architecture has four deliberate seams:

| Seam | Protocol | Add a new… |
|---|---|---|
| `backends/__init__.py` | `InputBackend` | Platform, or a Wayland portal backend |
| `stt/__init__.py` | `STTBackend` | Speech engine (cloud, Whisper variant) |
| `voice_engine.COMMAND_RULES` | `Rule` list | Voice command |
| `events.py` + `_dispatch` | `Action` dataclass | Capability |

Adding a voice command is a one-line addition to a list. Adding a whole new
platform means implementing seven methods.

See [Code Architecture](03-code-architecture.md) for worked examples of each.
