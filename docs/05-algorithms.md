# 5. Algorithms & Logic

The maths and reasoning behind each detector. This is the part that determines
whether the thing feels good or feels broken.

## The problem, stated honestly

Hand tracking gives you 21 points per hand, per frame, in normalized image
coordinates. Everything else has to be derived, and the raw signal has three
properties that make naive approaches fail:

1. **It is noisy.** Landmarks jitter by a pixel or two every frame even when
   your hand is perfectly still.
2. **It is scale-variant.** The same gesture produces coordinates that differ by
   2× depending on how far you are from the camera.
3. **It has no notion of intent.** A hand that happens to be near a threshold is
   indistinguishable from a hand deliberately held there.

Each section below is really an answer to one of those.

---

## 1. Scale invariance — the foundation

**The problem.** MediaPipe returns coordinates normalized to the frame, so a
hand 30 cm from the camera produces landmarks roughly twice as far apart as the
same hand at 60 cm. A threshold like "thumb and index within 0.05 units" would
be a firm pinch up close and an impossible one further away.

**The solution.** Divide every measurement by a reference length that scales the
same way — **hand scale**, the wrist-to-middle-knuckle span:

```python
def hand_scale(landmarks):
    return max(_distance(landmarks[WRIST], landmarks[MIDDLE_MCP]), 1e-6)
```

That span is a good reference because it is rigid (it crosses the palm, not a
joint), always visible, and roughly perpendicular to the finger axis so it does
not change as fingers curl.

Every threshold in the project is then expressed in **hand-widths**:

```python
def pinch_ratio(landmarks):
    return _distance(landmarks[THUMB_TIP], landmarks[INDEX_TIP]) / hand_scale(landmarks)
```

Verified with synthetic landmarks — the same pinch at half the apparent size:

```
pinch_ratio, hand at scale 0.15 : 0.031
pinch_ratio, hand at scale 0.075: 0.031    identical
```

The `max(..., 1e-6)` guard prevents a division by zero if tracking briefly
collapses the landmarks onto a point.

### Rotation invariance too

`fingers_extended` could compare y-coordinates (tip above knuckle = extended),
but that breaks the moment you rotate your hand. Instead it compares
**distance from the wrist**:

```python
result[name] = _distance(wrist, lm[tip]) > _distance(wrist, lm[pip]) * 1.05
```

If the fingertip is further from the wrist than its own middle joint, the finger
is straight — true at any orientation. The `1.05` factor is a small margin so a
slightly-curled finger does not flicker between states.

The thumb is special-cased: it folds sideways rather than curling, so it is
measured against the index knuckle instead.

---

## 2. Cursor smoothing — the One-Euro filter

**The problem.** Raw landmark positions jitter by a few pixels per frame. Map
that straight to the cursor and it vibrates constantly. But any fixed smoothing
forces a single compromise:

| Smoothing | Still hand | Fast hand |
|---|---|---|
| Light | Still jittery | Responsive |
| Heavy | Rock steady | Laggy and floaty |

There is no good fixed value, because the *right* amount of smoothing depends on
how fast you are moving. When hovering over a button you want maximum
smoothing; when crossing the screen you want almost none.

**The solution.** The One-Euro filter is a low-pass filter whose cutoff
frequency **rises with the observed speed** of the signal.

```python
alpha(cutoff, dt) = 1 / (1 + tau/dt),  where tau = 1 / (2*pi*cutoff)

dx      = (x - x_prev) / dt                    # observed speed
dx_hat  = lowpass(dx, alpha(d_cutoff, dt))     # smoothed speed
cutoff  = min_cutoff + beta * |dx_hat|         # ← the adaptive part
x_hat   = lowpass(x, alpha(cutoff, dt))
```

- When the hand is still, `|dx_hat| ≈ 0`, so `cutoff ≈ min_cutoff` — heavy
  smoothing, no jitter.
- When the hand moves fast, `|dx_hat|` is large, `cutoff` rises, smoothing
  weakens — low lag.

Measured behaviour (input jitter ±0.004, i.e. 0.008 spread):

```
static jitter spread after filtering : 0.00272   (~3x attenuation)
step 0.5 → 0.9, after 12 frames      : 0.879     (converging, not sluggish)
```

**Tuning:**

| Parameter | Default | Effect |
|---|---|---|
| `min_cutoff` | 1.2 | Lower = steadier when still, but laggier overall |
| `beta` | 0.035 | Higher = less lag when moving fast |
| `derivative_cutoff` | 1.0 | Smoothing of the speed estimate itself |

Start by lowering `min_cutoff` until the still cursor stops jittering, then
raise `beta` until fast movement feels responsive.

**A free benefit:** the filter takes `dt` from actual timestamps rather than
assuming a frame rate. It behaves correctly at 15 fps and 30 fps with no
retuning, and copes with dropped frames automatically.

### Active region mapping

Mapping the full camera frame to the full screen would mean reaching the very
edge of the camera's view to touch a screen corner — uncomfortable, and exactly
where tracking is least reliable.

Instead the central ~62% of the frame maps to 100% of the screen:

```python
margin = (1.0 - active_region) / 2
nx = (tip.x - margin) / active_region        # then clamped to 0..1
```

A dead zone (`0.0015` normalized) suppresses sub-pixel tremor entirely.

---

## 3. Pinch detection — Schmitt trigger

**The problem.** With a single threshold, a hand held near the boundary produces
a stream of phantom clicks as noise pushes the value back and forth across it.

**The solution.** Two thresholds with a gap — a Schmitt trigger:

```
       pinch_close (0.42)          pinch_open (0.60)
              │                          │
   ───────────┼──────────────────────────┼───────────▶  pinch_ratio
       CLOSED │      hysteresis band     │  OPEN
```

- Below `0.42` → transition to closed
- Above `0.60` → transition to open
- **Between them → no change**, whichever state you were in persists

Noise would have to swing 0.18 hand-widths to cause a false transition.

Verified — hovering in the band produces nothing:

```
hover at ratio 0.50 for 30 frames  ->  []   no actions
```

### The state machine

```
                pinch_ratio < 0.42
      OPEN ─────────────────────────▶ CLOSED
        ▲                              │  │
        │  ratio > 0.60                │  │  held > drag_hold_ms (350ms)
        │  (emit click)                │  ▼
        │                              │ DRAGGING ──▶ emit MouseDown
        └──────────────────────────────┴──── ratio > 0.60 ──▶ emit MouseUp
```

### The withheld click

A pinch-and-release cannot be emitted immediately, because a *second* pinch
within 420 ms means you wanted a right-click instead. So a single click is
**withheld** and only released once the double-pinch window lapses:

```python
if self._pending_single is not None:
    if (now - self._pending_single) * 1000 >= cfg.double_pinch_ms:
        actions.append(Click(button="left", source="pinch"))
```

The cost is 420 ms of latency on every left click — a deliberate trade to make
right-click available without a second hand or a modifier.

Verified:

```
single pinch  -> [('Click', 'left')]
double pinch  -> [('Click', 'right')]
drag          -> [('MouseDown', 'left'), ('MouseUp', 'left')]
```

### The `-inf` timestamp bug

Detector cooldown fields were originally initialised to `0.0` and compared
against a caller-supplied clock:

```python
elif now - self._last_emit > cfg.cooldown_ms / 1000:
```

With `time.monotonic()` this works — monotonic time is a large number, so
`now - 0.0` always exceeds any cooldown. But it is accidental: with any clock
starting near zero, the **first click of the session is silently swallowed**.

Caught by testing with a synthetic clock. All such fields are now
`float("-inf")`, which means "long ago" on every time base.

---

## 4. Clap detection — two independent conditions

**The problem.** A clap is a fast, transient, two-handed motion. Detecting it by
proximity alone fires every time your hands rest together. It must also be the
*only* way to wake the assistant, so a false positive is disruptive and a missed
one is frustrating.

**The solution.** Require **proximity AND closing speed AND re-arming**, with an
optional fourth check against the microphone.

### Condition 1 — proximity

Distance between palm centres, in hand-widths:

```python
distance = hypot(left[0]-right[0], left[1]-right[1]) / scale
```

Palm centre is the mean of the wrist and four knuckles — far more stable than
any single landmark.

### Condition 2 — closing speed

Measured over the last ~120 ms:

```python
closing_speed = (d0 - distance) / dt      # positive = hands approaching
```

Must exceed `min_closing_speed` (2.2 hand-widths/second). **This is what
separates a clap from hands merely being together.**

Verified — slowly bringing hands together does not fire:

```
slow approach over 6 seconds  ->  double clap detected: False
fast approach (a real clap)   ->  clap detected: True
```

### Condition 3 — re-arming

```python
if distance > cfg.close_distance * 1.6:
    self._armed = True
```

After a clap, the detector will not fire again until the hands **separate to
1.6× the close distance**. Without this, hands resting together after a clap
would retrigger continuously. A refractory period (220 ms) backs this up.

### Condition 4 — audio confirmation (optional, on by default)

A clap is a sharp broadband acoustic transient. The microphone callback reports
peaks above 0.28, and the detector only accepts a visual clap with a matching
peak within 220 ms:

```python
def _audio_confirms(self, now):
    if not self.config.require_audio_confirm:
        return True
    window = self.config.audio_match_ms / 1000
    return any(abs(now - t) <= window for t in self._audio_peaks)
```

Two independent sensors agreeing removes almost all false positives. This is
**why the microphone keeps running while the assistant is stopped** — the
confirmation has to work when the assistant is off, which is exactly when a clap
matters most.

Disabled automatically in `--preview` mode, where no microphone runs.

### Double clap

Two confirmed claps separated by 120–700 ms:

```python
gap_ms = (self._clap_times[-1] - self._clap_times[-2]) * 1000
if cfg.min_gap_ms <= gap_ms <= cfg.max_gap_ms:
    return True
```

The lower bound rejects one clap detected twice; the upper bound stops two
unrelated claps a second apart from counting.

**Tuning:** if claps are missed, lower `min_closing_speed` or raise
`close_distance`. If they fire accidentally, do the reverse, or make sure
`require_audio_confirm` is on.

---

## 5. Scroll — anchor and remainder

Two-finger scroll converts continuous hand travel into discrete wheel notches.
The subtlety is not losing motion to rounding:

```python
delta   = self._anchor_y - y
notches = int(delta / cfg.units_per_notch)
if notches == 0:
    return []
self._anchor_y -= notches * cfg.units_per_notch   # consume only what we used
```

Resetting the anchor to the current position would discard the sub-notch
remainder every frame, so slow scrolling would never accumulate enough to fire.
Subtracting only the consumed amount carries the remainder forward, making slow
and fast scrolling behave consistently.

Output is clamped to `max_notches_per_frame` (3) so a sudden jump cannot fling
the page.

---

## 6. Swipe — distance, time, and axis dominance

A swipe is travel over `min_distance` (0.22 hand-widths) within `window_ms`
(320 ms), from a ring buffer of recent palm positions.

The third condition matters most:

```python
if abs(dx) >= min_distance and abs(dy) < abs(dx) * max_orthogonal_ratio:
    return "right" if dx > 0 else "left"
```

**Axis dominance.** Motion along the other axis must stay below 60% of the main
axis. Without it, a diagonal drift satisfies both horizontal and vertical
conditions and fires two conflicting actions at once.

Swipes are gated to the `Open_Palm` gesture, so moving the cursor with a
pointing finger never registers as one. A 900 ms cooldown and a history flush
after firing prevent one motion producing a burst.

---

## 7. Head gestures — pose matrix, not landmarks

**The problem.** Deriving head orientation from raw face landmarks means
solving for pose yourself — fiddly and noisy.

**The solution.** Ask MediaPipe for the pose it already computed:

```python
FaceLandmarkerOptions(..., output_facial_transformation_matrixes=True)
```

Then extract Euler angles from the 4×4 matrix:

```python
sy = hypot(r[0,0], r[1,0])
pitch = atan2(r[2,1], r[2,2])      # nod
yaw   = atan2(-r[2,0], sy)         # shake
roll  = atan2(r[1,0], r[0,0])      # tilt
```

with a gimbal-lock branch when `sy` is near zero.

**Sustained vs oscillating.** A tilt is a *held* pose, readable from the current
frame. A nod or shake is an *oscillation*, so those use peak-to-peak swing over
a 900 ms window:

```python
if max(pitches) - min(pitches) > cfg.nod_threshold_deg:
    return "nod"
```

Using absolute angle instead would mean simply holding your head turned
registers as a continuous shake.

---

## 8. Gesture priority

Only one interpretation per frame, in this order:

```
1. Double clap        ← even while STOPPED; returns immediately
2. [state gate]
3. Two-hand gestures  ← both palms, both pinch
4. Swipe              ← only when Open_Palm
5. Scroll             ← index+middle extended, others down
6. Cursor             ← always, if enabled
7. Pinch              ← click / drag
```

More specific gestures win. A hand swiping across the frame should not also drag
the cursor along with it, so swipe returns early. Cursor and pinch both run,
because moving while pinching *is* a drag.

---

## Parameter reference

Everything is adjustable live from the GUI or in `settings.json`.

| Parameter | Default | Raise it to… |
|---|---|---|
| `cursor.min_cutoff` | 1.2 | Reduce lag (costs steadiness) |
| `cursor.beta` | 0.035 | Reduce lag on fast movement |
| `cursor.active_region_x/y` | 0.62 | Need bigger hand movements |
| `cursor.dead_zone` | 0.0015 | Ignore more tremor |
| `click.pinch_close` | 0.42 | Make pinch trigger more easily |
| `click.pinch_open` | 0.60 | Widen hysteresis (fewer false clicks) |
| `click.drag_hold_ms` | 350 | Need a longer hold before dragging |
| `click.double_pinch_ms` | 420 | Allow slower double pinches (adds click latency) |
| `scroll.units_per_notch` | 0.028 | Make scrolling slower |
| `swipe.min_distance` | 0.22 | Require bigger swipes |
| `clap.close_distance` | 1.15 | Detect claps more easily |
| `clap.min_closing_speed` | 2.2 | Require a sharper clap |
| `clap.max_gap_ms` | 700 | Allow slower double claps |
