"""Webcam capture, hand tracking and gesture classification.

Built on the MediaPipe Tasks API. The legacy `mediapipe.solutions.hands`
interface that most tutorials use no longer exists -- MediaPipe 1.0 removed it
along with its protobuf dependency, leaving only Tasks.

`GestureRecognizer` is used rather than `HandLandmarker` because a single
inference returns both the 21 landmarks and a canned gesture label
(Open_Palm, Closed_Fist, Victory, Thumb_Up, ...), so several of the gestures we
need come for free and the rest are derived from the landmarks.

Every distance is normalized by hand size before being compared to a threshold.
Raw normalized coordinates shrink as the hand moves away from the camera, so a
fixed pinch threshold would otherwise only work at one particular distance.
"""

from __future__ import annotations

import logging
import math
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Callable

import cv2
import numpy as np

from .config import GESTURE_MODEL_PATH, FACE_MODEL_PATH, GestureConfig
from .events import (
    Action,
    AssistantState,
    AssistantToggle,
    Click,
    GestureName,
    Hotkey,
    MediaAction,
    MouseDown,
    MouseUp,
    MoveCursor,
    Scroll,
    SetPaused,
    ShowDesktop,
    SwitchWindow,
    SwitchWorkspace,
    VolumeAction,
)

logger = logging.getLogger(__name__)

# MediaPipe hand landmark indices.
WRIST = 0
THUMB_TIP = 4
INDEX_MCP, INDEX_PIP, INDEX_TIP = 5, 6, 8
MIDDLE_MCP, MIDDLE_PIP, MIDDLE_TIP = 9, 10, 12
RING_MCP, RING_PIP, RING_TIP = 13, 14, 16
PINKY_MCP, PINKY_PIP, PINKY_TIP = 17, 18, 20
PALM_POINTS = (WRIST, INDEX_MCP, MIDDLE_MCP, RING_MCP, PINKY_MCP)

HAND_CONNECTIONS = [
    (0, 1), (1, 2), (2, 3), (3, 4),
    (0, 5), (5, 6), (6, 7), (7, 8),
    (5, 9), (9, 10), (10, 11), (11, 12),
    (9, 13), (13, 14), (14, 15), (15, 16),
    (13, 17), (17, 18), (18, 19), (19, 20),
    (0, 17),
]


# ---------------------------------------------------------------------------
# Filtering
# ---------------------------------------------------------------------------


class OneEuroFilter:
    """Adaptive low-pass filter for noisy real-time pointing.

    A fixed smoothing factor forces one compromise for all speeds: enough
    smoothing to kill tremor makes fast motion lag badly. The One-Euro filter
    widens its cutoff as the signal speeds up, so it is steady when the hand
    hovers and responsive when it moves.
    """

    def __init__(self, min_cutoff: float = 1.0, beta: float = 0.0,
                 derivative_cutoff: float = 1.0) -> None:
        self.min_cutoff = min_cutoff
        self.beta = beta
        self.derivative_cutoff = derivative_cutoff
        self._x_prev: float | None = None
        self._dx_prev = 0.0
        self._t_prev: float | None = None

    @staticmethod
    def _alpha(cutoff: float, dt: float) -> float:
        tau = 1.0 / (2.0 * math.pi * cutoff)
        return 1.0 / (1.0 + tau / dt)

    def reset(self) -> None:
        self._x_prev = None
        self._t_prev = None
        self._dx_prev = 0.0

    def __call__(self, x: float, timestamp: float) -> float:
        if self._x_prev is None or self._t_prev is None:
            self._x_prev, self._t_prev = x, timestamp
            return x

        dt = timestamp - self._t_prev
        if dt <= 0:
            return self._x_prev
        self._t_prev = timestamp

        dx = (x - self._x_prev) / dt
        dx_hat = self._dx_prev + self._alpha(self.derivative_cutoff, dt) * (dx - self._dx_prev)
        self._dx_prev = dx_hat

        cutoff = self.min_cutoff + self.beta * abs(dx_hat)
        x_hat = self._x_prev + self._alpha(cutoff, dt) * (x - self._x_prev)
        self._x_prev = x_hat
        return x_hat


# ---------------------------------------------------------------------------
# Landmark helpers
# ---------------------------------------------------------------------------


def _xy(landmark) -> tuple[float, float]:
    return landmark.x, landmark.y


def _distance(a, b) -> float:
    return math.hypot(a.x - b.x, a.y - b.y)


def hand_scale(landmarks) -> float:
    """Wrist-to-middle-knuckle span: a stable proxy for apparent hand size.

    Every other measurement is divided by this so thresholds hold regardless of
    how far the hand is from the camera.
    """
    return max(_distance(landmarks[WRIST], landmarks[MIDDLE_MCP]), 1e-6)


def palm_center(landmarks) -> tuple[float, float]:
    xs = [landmarks[i].x for i in PALM_POINTS]
    ys = [landmarks[i].y for i in PALM_POINTS]
    return sum(xs) / len(xs), sum(ys) / len(ys)


def pinch_ratio(landmarks) -> float:
    """Thumb-to-index separation in hand-widths."""
    return _distance(landmarks[THUMB_TIP], landmarks[INDEX_TIP]) / hand_scale(landmarks)


def fingers_extended(landmarks) -> dict[str, bool]:
    """Which fingers are straight.

    Uses distance from the wrist rather than raw y-coordinates, so it still
    works when the hand is rotated or upside down.
    """
    wrist = landmarks[WRIST]
    result = {}
    for name, pip, tip in (
        ("index", INDEX_PIP, INDEX_TIP),
        ("middle", MIDDLE_PIP, MIDDLE_TIP),
        ("ring", RING_PIP, RING_TIP),
        ("pinky", PINKY_PIP, PINKY_TIP),
    ):
        result[name] = _distance(wrist, landmarks[tip]) > _distance(wrist, landmarks[pip]) * 1.05
    # The thumb folds sideways, so compare it against the index knuckle instead.
    scale = hand_scale(landmarks)
    result["thumb"] = _distance(landmarks[THUMB_TIP], landmarks[INDEX_MCP]) / scale > 0.75
    return result


# ---------------------------------------------------------------------------
# Detectors
# ---------------------------------------------------------------------------


@dataclass
class PinchDetector:
    """Pinch to click, hold to drag, two quick pinches for the secondary action.

    Two thresholds form a Schmitt trigger: once closed, the pinch must reopen
    past the wider threshold before it counts as released. Without the gap, a
    hand resting near the boundary produces a stream of phantom clicks.
    """

    config: object
    _closed: bool = False
    _closed_at: float = 0.0
    # -inf, not 0.0: these are compared against a caller-supplied clock, and
    # 0.0 only behaves as "long ago" because time.monotonic() happens to be
    # large. Anchoring to -inf keeps the cooldowns correct on any time base.
    _last_release: float = float("-inf")
    _dragging: bool = False
    _last_emit: float = float("-inf")
    _pending_single: float | None = None

    def update(self, ratio: float, now: float) -> list[Action]:
        cfg = self.config
        actions: list[Action] = []

        if not self._closed and ratio < cfg.pinch_close:
            self._closed = True
            self._closed_at = now

        elif self._closed and ratio > cfg.pinch_open:
            self._closed = False

            if self._dragging:
                self._dragging = False
                actions.append(MouseUp(button="left", source="pinch-drag-end"))
            elif now - self._last_emit > cfg.cooldown_ms / 1000:
                gap_ms = (now - self._last_release) * 1000
                if self._pending_single is not None and gap_ms < cfg.double_pinch_ms:
                    # Second pinch of a pair: replaces the click we withheld.
                    self._pending_single = None
                    actions.append(
                        Click(button=cfg.double_pinch_action, source="double-pinch")
                    )
                    self._last_emit = now
                else:
                    # Withhold briefly in case a second pinch follows.
                    self._pending_single = now
            self._last_release = now

        # A pinch held past the threshold becomes a drag.
        elif self._closed and not self._dragging:
            if (now - self._closed_at) * 1000 > cfg.drag_hold_ms:
                self._dragging = True
                self._pending_single = None
                actions.append(MouseDown(button="left", source="pinch-drag-start"))

        # Release a withheld single click once the double-pinch window lapses.
        if self._pending_single is not None:
            if (now - self._pending_single) * 1000 >= cfg.double_pinch_ms:
                self._pending_single = None
                actions.append(Click(button="left", source="pinch"))
                self._last_emit = now

        return actions

    def cancel(self) -> list[Action]:
        """Hand left the frame: release anything still held."""
        actions: list[Action] = []
        if self._dragging:
            actions.append(MouseUp(button="left", source="pinch-cancel"))
        self._dragging = False
        self._closed = False
        self._pending_single = None
        return actions

    @property
    def is_dragging(self) -> bool:
        return self._dragging


@dataclass
class ScrollTracker:
    """Index+middle extended enters scroll mode; vertical travel scrolls."""

    config: object
    _anchor_y: float | None = None

    def update(self, active: bool, y: float) -> list[Action]:
        cfg = self.config
        if not active:
            self._anchor_y = None
            return []
        if self._anchor_y is None:
            self._anchor_y = y
            return []

        delta = self._anchor_y - y
        notches = int(delta / cfg.units_per_notch)
        if notches == 0:
            return []

        # Consume only the travel we acted on, so the remainder carries over
        # instead of being lost to rounding.
        self._anchor_y -= notches * cfg.units_per_notch
        notches = max(-cfg.max_notches_per_frame, min(cfg.max_notches_per_frame, notches))
        if cfg.invert:
            notches = -notches
        return [Scroll(amount=notches, source="two-finger-scroll")]

    def reset(self) -> None:
        self._anchor_y = None


@dataclass
class SwipeDetector:
    """Fast directional palm travel within a short window."""

    config: object
    _history: deque = field(default_factory=lambda: deque(maxlen=30))
    _last_fire: float = float("-inf")

    def update(self, cx: float, cy: float, scale: float, now: float) -> str | None:
        cfg = self.config
        self._history.append((now, cx, cy))
        if now - self._last_fire < cfg.cooldown_ms / 1000:
            return None

        window_s = cfg.window_ms / 1000
        recent = [p for p in self._history if now - p[0] <= window_s]
        if len(recent) < 4:
            return None

        _, x0, y0 = recent[0]
        dx = (cx - x0) / scale
        dy = (cy - y0) / scale

        # Require the motion to be clearly along one axis; otherwise a diagonal
        # drift would fire two swipes at once.
        if abs(dx) >= cfg.min_distance and abs(dy) < abs(dx) * cfg.max_orthogonal_ratio:
            self._last_fire = now
            self._history.clear()
            return "right" if dx > 0 else "left"
        if abs(dy) >= cfg.min_distance and abs(dx) < abs(dy) * cfg.max_orthogonal_ratio:
            self._last_fire = now
            self._history.clear()
            return "down" if dy > 0 else "up"
        return None

    def reset(self) -> None:
        self._history.clear()


@dataclass
class ClapDetector:
    """Double clap: the assistant's start/stop trigger.

    Runs even while the assistant is stopped -- it is the only way back on.

    A clap needs both proximity and closing speed. Proximity alone fires every
    time the hands rest together; requiring speed means only a real clap counts.
    Optionally cross-checked against a microphone transient, since a clap is a
    sharp broadband sound and the confirmation removes most visual false
    positives.
    """

    config: object
    _distance_history: deque = field(default_factory=lambda: deque(maxlen=40))
    _clap_times: deque = field(default_factory=lambda: deque(maxlen=4))
    _last_clap: float = float("-inf")
    _audio_peaks: deque = field(default_factory=lambda: deque(maxlen=16))
    _armed: bool = True

    def note_audio_peak(self, timestamp: float) -> None:
        """Called by the voice engine when it hears a loud transient."""
        self._audio_peaks.append(timestamp)

    def _audio_confirms(self, now: float) -> bool:
        if not self.config.require_audio_confirm:
            return True
        window = self.config.audio_match_ms / 1000
        return any(abs(now - t) <= window for t in self._audio_peaks)

    def update(self, left_center, right_center, scale: float, now: float) -> bool:
        """Returns True when a *double* clap completes."""
        cfg = self.config
        if left_center is None or right_center is None:
            self._distance_history.clear()
            return False

        distance = math.hypot(
            left_center[0] - right_center[0], left_center[1] - right_center[1]
        ) / max(scale, 1e-6)
        self._distance_history.append((now, distance))

        if len(self._distance_history) < 3:
            return False

        # Closing speed measured over the last ~100 ms of samples.
        recent = [p for p in self._distance_history if now - p[0] <= 0.12]
        if len(recent) < 2:
            return False
        t0, d0 = recent[0]
        dt = now - t0
        closing_speed = (d0 - distance) / dt if dt > 0 else 0.0

        # Re-arm only after the hands separate again, so one clap cannot
        # register twice while the hands stay together.
        if distance > cfg.close_distance * 1.6:
            self._armed = True

        is_clap = (
            self._armed
            and distance < cfg.close_distance
            and closing_speed > cfg.min_closing_speed
            and (now - self._last_clap) * 1000 > cfg.refractory_ms
        )
        if not is_clap:
            return False
        if not self._audio_confirms(now):
            logger.debug("Visual clap at %.2f not confirmed by audio; ignoring", now)
            return False

        self._armed = False
        self._last_clap = now
        self._clap_times.append(now)
        logger.debug("Clap (distance=%.2f speed=%.2f)", distance, closing_speed)

        if len(self._clap_times) >= 2:
            gap_ms = (self._clap_times[-1] - self._clap_times[-2]) * 1000
            if cfg.min_gap_ms <= gap_ms <= cfg.max_gap_ms:
                self._clap_times.clear()
                logger.info("Double clap detected (gap %.0f ms)", gap_ms)
                return True
        return False


@dataclass
class HeadGestureDetector:
    """Nod / shake / tilt from the facial transformation matrix.

    Euler angles come from the 4x4 pose matrix rather than raw landmark
    arithmetic -- MediaPipe has already solved head pose, and reusing it is both
    more accurate and far less code.
    """

    config: object
    _pitch: deque = field(default_factory=lambda: deque(maxlen=60))
    _yaw: deque = field(default_factory=lambda: deque(maxlen=60))
    _last_fire: float = float("-inf")

    @staticmethod
    def matrix_to_euler(matrix: np.ndarray) -> tuple[float, float, float]:
        """Returns (pitch, yaw, roll) in degrees from a 4x4 pose matrix."""
        r = np.asarray(matrix)[:3, :3]
        sy = math.hypot(r[0, 0], r[1, 0])
        if sy < 1e-6:  # gimbal lock
            pitch = math.atan2(-r[1, 2], r[1, 1])
            yaw = math.atan2(-r[2, 0], sy)
            roll = 0.0
        else:
            pitch = math.atan2(r[2, 1], r[2, 2])
            yaw = math.atan2(-r[2, 0], sy)
            roll = math.atan2(r[1, 0], r[0, 0])
        return math.degrees(pitch), math.degrees(yaw), math.degrees(roll)

    def update(self, matrix: np.ndarray, now: float) -> str | None:
        cfg = self.config
        pitch, yaw, roll = self.matrix_to_euler(matrix)
        self._pitch.append((now, pitch))
        self._yaw.append((now, yaw))

        if now - self._last_fire < cfg.cooldown_ms / 1000:
            return None

        # A tilt is a sustained roll, so it can be read from the current frame.
        if abs(roll) > cfg.tilt_threshold_deg:
            self._last_fire = now
            return "tilt_right" if roll > 0 else "tilt_left"

        window_s = cfg.window_ms / 1000
        pitches = [v for t, v in self._pitch if now - t <= window_s]
        yaws = [v for t, v in self._yaw if now - t <= window_s]
        if len(pitches) < 8:
            return None

        # A nod or shake is an oscillation, so look at peak-to-peak swing
        # rather than absolute angle -- that way holding the head turned does
        # not register as a shake.
        if max(pitches) - min(pitches) > cfg.nod_threshold_deg:
            self._last_fire = now
            self._pitch.clear()
            return "nod"
        if max(yaws) - min(yaws) > cfg.shake_threshold_deg:
            self._last_fire = now
            self._yaw.clear()
            return "shake"
        return None


# ---------------------------------------------------------------------------
# Debug snapshot
# ---------------------------------------------------------------------------


@dataclass
class DebugInfo:
    fps: float = 0.0
    hands_detected: int = 0
    last_gesture: str = ""
    last_gesture_at: float = 0.0
    cursor: tuple[float, float] = (0.5, 0.5)
    dragging: bool = False
    error: str = ""


# ---------------------------------------------------------------------------
# Engine
# ---------------------------------------------------------------------------


class GestureEngine:
    """Owns the camera, the MediaPipe tasks and all gesture state.

    Runs its own capture thread. Recognition results arrive on a MediaPipe
    callback thread, where they are classified and turned into actions.
    """

    def __init__(
        self,
        config: GestureConfig,
        state: AssistantState,
        emit: Callable[[Action], None],
        set_cursor: Callable[[float, float], None],
    ) -> None:
        self.config = config
        self.state = state
        self._emit_action = emit
        self._set_cursor = set_cursor

        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._lock = threading.Lock()

        self._recognizer = None
        self._face_landmarker = None
        self._capture: cv2.VideoCapture | None = None

        self.debug = DebugInfo()
        self._latest_frame: np.ndarray | None = None
        self._latest_result = None

        self._filter_x = OneEuroFilter(
            config.cursor.min_cutoff, config.cursor.beta, config.cursor.derivative_cutoff
        )
        self._filter_y = OneEuroFilter(
            config.cursor.min_cutoff, config.cursor.beta, config.cursor.derivative_cutoff
        )

        self.pinch = PinchDetector(config.click)
        self.scroll = ScrollTracker(config.scroll)
        self.swipe = SwipeDetector(config.swipe)
        self.clap = ClapDetector(config.clap)
        self.head = HeadGestureDetector(config.head)

        self._fps_times: deque = deque(maxlen=30)
        self._last_two_hand_fire = 0.0
        self._last_canned_fire = 0.0

    # -- lifecycle ----------------------------------------------------------

    def start(self) -> None:
        if self._thread is not None:
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="gesture", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=3.0)
            self._thread = None

    def note_audio_peak(self, timestamp: float) -> None:
        """Forwarded from the voice engine for clap confirmation."""
        self.clap.note_audio_peak(timestamp)

    # -- model setup --------------------------------------------------------

    def _build_recognizer(self):
        import mediapipe as mp  # noqa: F401  (imported for side effects / Image)
        from mediapipe.tasks.python.core.base_options import BaseOptions
        from mediapipe.tasks.python.vision import (
            GestureRecognizer,
            GestureRecognizerOptions,
        )
        from mediapipe.tasks.python.vision.core.vision_task_running_mode import (
            VisionTaskRunningMode,
        )

        if not GESTURE_MODEL_PATH.exists():
            raise FileNotFoundError(
                f"Missing model {GESTURE_MODEL_PATH}.\n"
                "Run: python -m jarvis_gesture_voice.tools.download_models"
            )

        options = GestureRecognizerOptions(
            base_options=BaseOptions(model_asset_path=str(GESTURE_MODEL_PATH)),
            running_mode=VisionTaskRunningMode.LIVE_STREAM,
            num_hands=self.config.max_hands,
            min_hand_detection_confidence=self.config.min_hand_detection_confidence,
            min_hand_presence_confidence=self.config.min_hand_presence_confidence,
            min_tracking_confidence=self.config.min_tracking_confidence,
            result_callback=self._on_result,
        )
        return GestureRecognizer.create_from_options(options)

    def _build_face_landmarker(self):
        from mediapipe.tasks.python.core.base_options import BaseOptions
        from mediapipe.tasks.python.vision import FaceLandmarker, FaceLandmarkerOptions
        from mediapipe.tasks.python.vision.core.vision_task_running_mode import (
            VisionTaskRunningMode,
        )

        if not FACE_MODEL_PATH.exists():
            logger.warning("Head gestures enabled but %s is missing", FACE_MODEL_PATH)
            return None

        options = FaceLandmarkerOptions(
            base_options=BaseOptions(model_asset_path=str(FACE_MODEL_PATH)),
            running_mode=VisionTaskRunningMode.LIVE_STREAM,
            num_faces=1,
            output_facial_transformation_matrixes=True,
            result_callback=self._on_face_result,
        )
        return FaceLandmarker.create_from_options(options)

    # -- capture loop -------------------------------------------------------

    def _run(self) -> None:
        try:
            self._recognizer = self._build_recognizer()
            if self.config.head.enabled:
                self._face_landmarker = self._build_face_landmarker()
        except Exception as exc:
            logger.error("Could not initialise MediaPipe: %s", exc)
            self.debug.error = str(exc)
            return

        camera = self.config.camera
        # V4L2 explicitly: OpenCV's default probe order can land on a slower
        # backend, which costs frames on Linux.
        self._capture = cv2.VideoCapture(camera.device_index, cv2.CAP_V4L2)
        if not self._capture.isOpened():
            self._capture = cv2.VideoCapture(camera.device_index)
        if not self._capture.isOpened():
            self.debug.error = "Could not open the webcam"
            logger.error(self.debug.error)
            return

        self._configure_capture()
        logger.info("Gesture engine running")

        import mediapipe as mp

        start = time.monotonic()
        try:
            while not self._stop.is_set():
                ok, frame = self._capture.read()
                if not ok:
                    time.sleep(0.02)
                    continue

                if camera.flip_horizontal:
                    # Mirror so moving your hand right moves the cursor right.
                    frame = cv2.flip(frame, 1)

                rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
                image = mp.Image(image_format=mp.ImageFormat.SRGB, data=rgb)
                # Timestamps must increase monotonically across calls.
                timestamp_ms = int((time.monotonic() - start) * 1000)

                try:
                    self._recognizer.recognize_async(image, timestamp_ms)
                    if self._face_landmarker is not None:
                        self._face_landmarker.detect_async(image, timestamp_ms)
                except Exception as exc:
                    logger.debug("Inference call failed: %s", exc)

                with self._lock:
                    self._latest_frame = frame

                now = time.monotonic()
                self._fps_times.append(now)
                if len(self._fps_times) >= 2:
                    span = self._fps_times[-1] - self._fps_times[0]
                    if span > 0:
                        self.debug.fps = (len(self._fps_times) - 1) / span
        finally:
            self._shutdown_capture()

    def _configure_capture(self) -> None:
        cap = self._capture
        if cap is None:
            return
        camera = self.config.camera
        cap.set(cv2.CAP_PROP_FRAME_WIDTH, camera.width)
        cap.set(cv2.CAP_PROP_FRAME_HEIGHT, camera.height)
        cap.set(cv2.CAP_PROP_FPS, camera.fps)
        # A one-frame buffer keeps latency down; a backlog would make the
        # cursor visibly trail the hand.
        cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
        logger.info(
            "Camera %d opened at %dx%d",
            camera.device_index,
            int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)),
            int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT)),
        )

    def _shutdown_capture(self) -> None:
        for action in self.pinch.cancel():
            self._emit(action)
        if self._capture is not None:
            self._capture.release()
            self._capture = None
        for task in (self._recognizer, self._face_landmarker):
            try:
                if task is not None:
                    task.close()
            except Exception:
                pass
        self._recognizer = self._face_landmarker = None
        logger.info("Gesture engine stopped")

    # -- emission -----------------------------------------------------------

    def _emit(self, action: Action) -> None:
        """Send an action, honouring the assistant's running state.

        AssistantToggle always passes: while stopped, the double clap is the
        only way to start again.
        """
        if isinstance(action, AssistantToggle) or self.state.accepts_actions:
            self._emit_action(action)

    def _note_gesture(self, name: str) -> None:
        self.debug.last_gesture = name
        self.debug.last_gesture_at = time.monotonic()

    # -- result handling ----------------------------------------------------

    def _on_result(self, result, output_image, timestamp_ms: int) -> None:
        """MediaPipe callback. Runs on the task's own dispatcher thread."""
        try:
            self._process_result(result)
        except Exception as exc:
            logger.exception("Gesture processing failed: %s", exc)

    def _on_face_result(self, result, output_image, timestamp_ms: int) -> None:
        if not self.config.head.enabled:
            return
        matrices = getattr(result, "facial_transformation_matrixes", None)
        if not matrices:
            return
        gesture = self.head.update(np.asarray(matrices[0]), time.monotonic())
        if gesture is None:
            return
        self._note_gesture(f"head_{gesture}")
        mapping = {
            "nod": Hotkey(keys=("enter",), source="head-nod"),
            "shake": Hotkey(keys=("escape",), source="head-shake"),
            "tilt_left": VolumeAction(action="down", source="head-tilt"),
            "tilt_right": VolumeAction(action="up", source="head-tilt"),
        }
        action = mapping.get(gesture)
        if action is not None:
            self._emit(action)

    def _process_result(self, result) -> None:
        with self._lock:
            self._latest_result = result

        now = time.monotonic()
        hands = result.hand_landmarks or []
        self.debug.hands_detected = len(hands)

        if not hands:
            for action in self.pinch.cancel():
                self._emit(action)
            self.scroll.reset()
            self.swipe.reset()
            self.clap.update(None, None, 1.0, now)
            return

        # -- clap needs both hands, and runs even while stopped --------------
        if self.config.clap.enabled and len(hands) >= 2:
            scale = max(hand_scale(hands[0]), hand_scale(hands[1]))
            if self.clap.update(palm_center(hands[0]), palm_center(hands[1]), scale, now):
                self._note_gesture(GestureName.DOUBLE_CLAP)
                self._emit(AssistantToggle(source="double-clap"))
                return
        elif self.config.clap.enabled:
            self.clap.update(None, None, 1.0, now)

        if not self.state.accepts_actions:
            return

        if len(hands) >= 2 and self.config.two_hand.enabled:
            if self._handle_two_hands(result, hands, now):
                return

        self._handle_single_hand(result, hands, now)

    def _select_hand(self, result, hands) -> int:
        """Index of the hand that drives the cursor."""
        preference = self.config.cursor_hand
        if preference in ("Left", "Right"):
            for i, categories in enumerate(result.handedness or []):
                if categories and categories[0].category_name == preference:
                    return i
        return 0

    def _handle_two_hands(self, result, hands, now: float) -> bool:
        if now - self._last_two_hand_fire < 1.2:
            return False

        names = []
        for categories in result.gestures or []:
            names.append(categories[0].category_name if categories else "None")

        if len(names) >= 2 and all(n == "Open_Palm" for n in names[:2]):
            self._last_two_hand_fire = now
            self._note_gesture(GestureName.BOTH_PALMS)
            self._emit(MediaAction(action="playpause", source="both-palms"))
            return True

        if all(pinch_ratio(h) < self.config.click.pinch_close for h in hands[:2]):
            self._last_two_hand_fire = now
            self._note_gesture(GestureName.BOTH_PINCH)
            # Focus mode: suspend gesture control without stopping the assistant.
            self._emit(SetPaused(paused=not self.state.is_paused, source="both-pinch"))
            return True
        return False

    def _handle_single_hand(self, result, hands, now: float) -> None:
        index = self._select_hand(result, hands)
        landmarks = hands[index]
        scale = hand_scale(landmarks)
        cx, cy = palm_center(landmarks)
        extended = fingers_extended(landmarks)

        canned = ""
        gestures = result.gestures or []
        if index < len(gestures) and gestures[index]:
            canned = gestures[index][0].category_name

        # -- swipes ---------------------------------------------------------
        if self.config.swipe.enabled and canned == "Open_Palm":
            direction = self.swipe.update(cx, cy, scale, now)
            if direction is not None:
                self._fire_swipe(direction)
                return
        else:
            self.swipe.reset()

        # -- scroll ---------------------------------------------------------
        scroll_active = (
            self.config.scroll.enabled
            and extended["index"]
            and extended["middle"]
            and not extended["ring"]
            and not extended["pinky"]
        )
        if scroll_active:
            self._note_gesture(GestureName.TWO_FINGER_SCROLL)
            for action in self.scroll.update(True, landmarks[INDEX_TIP].y):
                self._emit(action)
            return
        self.scroll.update(False, 0.0)

        # -- cursor ---------------------------------------------------------
        if self.config.cursor.enabled:
            self._update_cursor(landmarks, now)

        # -- click / drag ----------------------------------------------------
        if self.config.click.enabled:
            ratio = pinch_ratio(landmarks)
            for action in self.pinch.update(ratio, now):
                if isinstance(action, (Click, MouseDown)):
                    self._note_gesture(
                        GestureName.DRAG if isinstance(action, MouseDown) else GestureName.PINCH
                    )
                self._emit(action)
            self.debug.dragging = self.pinch.is_dragging

        if canned and canned != "None" and now - self._last_canned_fire > 0.4:
            self._last_canned_fire = now
            self._note_gesture(canned.lower())

    def _fire_swipe(self, direction: str) -> None:
        mapping = {
            "left": (GestureName.SWIPE_LEFT, SwitchWorkspace(direction="left", source="swipe")),
            "right": (GestureName.SWIPE_RIGHT, SwitchWorkspace(direction="right", source="swipe")),
            "up": (GestureName.SWIPE_UP, SwitchWindow(source="swipe")),
            "down": (GestureName.SWIPE_DOWN, ShowDesktop(source="swipe")),
        }
        name, action = mapping[direction]
        self._note_gesture(name)
        self._emit(action)

    def _update_cursor(self, landmarks, now: float) -> None:
        """Map the index fingertip onto the screen, smoothed.

        Only the middle portion of the frame is used, so the screen edges are
        reachable without moving the hand out of the camera's view -- which is
        also where tracking quality falls off worst.
        """
        cfg = self.config.cursor
        tip = landmarks[INDEX_TIP]

        margin_x = (1.0 - cfg.active_region_x) / 2
        margin_y = (1.0 - cfg.active_region_y) / 2
        nx = (tip.x - margin_x) / cfg.active_region_x
        ny = (tip.y - margin_y) / cfg.active_region_y
        nx = min(max(nx, 0.0), 1.0)
        ny = min(max(ny, 0.0), 1.0)

        sx = self._filter_x(nx, now)
        sy = self._filter_y(ny, now)

        prev_x, prev_y = self.debug.cursor
        if abs(sx - prev_x) < cfg.dead_zone and abs(sy - prev_y) < cfg.dead_zone:
            return

        self.debug.cursor = (sx, sy)
        if self.state.accepts_actions:
            self._set_cursor(sx, sy)

    # -- preview ------------------------------------------------------------

    def render_preview(self) -> np.ndarray | None:
        """Annotated BGR frame for the GUI, or None if nothing captured yet.

        Drawn on demand by the GUI thread rather than pushed from the capture
        loop, so preview cost is only paid when the panel is actually visible.
        """
        with self._lock:
            frame = None if self._latest_frame is None else self._latest_frame.copy()
            result = self._latest_result

        if frame is None:
            return None
        if result is not None:
            self._draw_landmarks(frame, result)
        self._draw_hud(frame)
        return frame

    def _draw_landmarks(self, frame: np.ndarray, result) -> None:
        height, width = frame.shape[:2]
        for hand_index, landmarks in enumerate(result.hand_landmarks or []):
            points = [(int(lm.x * width), int(lm.y * height)) for lm in landmarks]
            for a, b in HAND_CONNECTIONS:
                if a < len(points) and b < len(points):
                    cv2.line(frame, points[a], points[b], (80, 220, 120), 2)
            for i, point in enumerate(points):
                colour = (60, 200, 255) if i in (THUMB_TIP, INDEX_TIP) else (240, 240, 240)
                cv2.circle(frame, point, 4, colour, -1)

            gestures = result.gestures or []
            if hand_index < len(gestures) and gestures[hand_index]:
                category = gestures[hand_index][0]
                label = f"{category.category_name} {category.score:.2f}"
                cv2.putText(
                    frame, label, (points[WRIST][0] - 30, points[WRIST][1] + 24),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.5, (60, 200, 255), 1, cv2.LINE_AA,
                )

    def _draw_hud(self, frame: np.ndarray) -> None:
        state = "RUNNING" if self.state.is_running else "STOPPED"
        if self.state.is_paused:
            state = "PAUSED"
        colour = (90, 230, 120) if self.state.is_running else (110, 110, 240)
        lines = [
            (f"{state}   {self.debug.fps:4.1f} FPS   hands: {self.debug.hands_detected}", colour),
            (f"gesture: {self.debug.last_gesture or '-'}", (220, 220, 220)),
        ]
        for i, (text, text_colour) in enumerate(lines):
            cv2.putText(
                frame, text, (10, 24 + i * 22), cv2.FONT_HERSHEY_SIMPLEX,
                0.55, text_colour, 1, cv2.LINE_AA,
            )


# ---------------------------------------------------------------------------
# Standalone preview: verification stage 4
# ---------------------------------------------------------------------------


def _preview_main() -> int:
    """Run the vision pipeline alone, controlling nothing.

    Safe way to check FPS and tune thresholds before letting the app touch the
    mouse: actions are printed, never executed.
    """
    import argparse

    parser = argparse.ArgumentParser(description="Gesture engine preview (no OS control)")
    # --preview is the explicit spelling of the default. Running this module at
    # all *is* the preview, but naming it makes the documented command
    # self-describing and harmless to pass.
    parser.add_argument("--preview", action="store_true",
                        help="show the preview window (default)")
    parser.add_argument("--head", action="store_true", help="also run head tracking")
    parser.add_argument("--no-window", action="store_true", help="print only, no preview window")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)-7s %(message)s")

    from .config import AppConfig

    config = AppConfig.load()
    config.gesture.head.enabled = args.head
    # No microphone runs in this mode, so audio confirmation would block every clap.
    config.gesture.clap.require_audio_confirm = False

    state = AssistantState()
    state.start()

    def show(action: Action) -> None:
        print(f"  ACTION  {action}")

    engine = GestureEngine(config.gesture, state, show, lambda x, y: None)
    engine.start()
    print("Preview running. Press q in the window (or Ctrl+C) to quit.\n")

    try:
        while True:
            frame = engine.render_preview()
            if frame is not None and not args.no_window:
                cv2.imshow("Jarvis gesture preview", frame)
                if cv2.waitKey(1) & 0xFF == ord("q"):
                    break
            else:
                time.sleep(0.03)
            if engine.debug.error:
                print(f"ERROR: {engine.debug.error}")
                break
    except KeyboardInterrupt:
        pass
    finally:
        engine.stop()
        cv2.destroyAllWindows()
    return 0


if __name__ == "__main__":
    raise SystemExit(_preview_main())
