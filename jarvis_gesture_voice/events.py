"""Action types exchanged between the input engines and the executor.

Actions are frozen dataclasses rather than dicts: the executor dispatches on
them with a `match` statement, so a typo becomes an error at the point of
construction instead of a silently ignored branch at runtime.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Literal

# ---------------------------------------------------------------------------
# Action types
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Action:
    """Base class for everything the executor can carry out."""

    #: Free-text note describing what produced this action, shown in the debug panel.
    source: str = field(default="", kw_only=True)


@dataclass(frozen=True, slots=True)
class MoveCursor(Action):
    """Absolute cursor position in normalized screen space, 0.0 - 1.0.

    Deliberately resolution-independent: the absolute uinput pointer maps
    0..65535 onto the screen itself, so pixels never enter the picture.
    """

    x: float
    y: float


@dataclass(frozen=True, slots=True)
class Click(Action):
    button: Literal["left", "right", "middle", "double"] = "left"


@dataclass(frozen=True, slots=True)
class MouseDown(Action):
    button: Literal["left", "right", "middle"] = "left"


@dataclass(frozen=True, slots=True)
class MouseUp(Action):
    button: Literal["left", "right", "middle"] = "left"


@dataclass(frozen=True, slots=True)
class Scroll(Action):
    """Positive `amount` scrolls up, negative scrolls down."""

    amount: int = 1
    horizontal: bool = False


@dataclass(frozen=True, slots=True)
class Hotkey(Action):
    """Chord of key names pressed together, e.g. ("ctrl", "w")."""

    keys: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class TypeText(Action):
    text: str


@dataclass(frozen=True, slots=True)
class LaunchApp(Action):
    """`app` is a logical name resolved per-platform, e.g. "chrome"."""

    app: str


@dataclass(frozen=True, slots=True)
class CloseTab(Action):
    """`target` is "this" or a substring matched against tab titles/URLs."""

    target: str = "this"


@dataclass(frozen=True, slots=True)
class SwitchTab(Action):
    target: str


@dataclass(frozen=True, slots=True)
class CloseWindow(Action):
    pass


@dataclass(frozen=True, slots=True)
class MinimizeWindow(Action):
    pass


@dataclass(frozen=True, slots=True)
class ShowDesktop(Action):
    pass


@dataclass(frozen=True, slots=True)
class SwitchWorkspace(Action):
    direction: Literal["left", "right"]


@dataclass(frozen=True, slots=True)
class SwitchWindow(Action):
    """Alt+Tab-style application switch."""

    pass


@dataclass(frozen=True, slots=True)
class MediaAction(Action):
    action: Literal["play", "pause", "playpause", "next", "prev"]


@dataclass(frozen=True, slots=True)
class VolumeAction(Action):
    action: Literal["up", "down", "mute"]
    step: int = 5


@dataclass(frozen=True, slots=True)
class Speak(Action):
    text: str


@dataclass(frozen=True, slots=True)
class AssistantToggle(Action):
    """Emitted by the double-clap detector; flips running/stopped."""

    pass


@dataclass(frozen=True, slots=True)
class SetPaused(Action):
    """Focus mode: suspends gesture control without stopping the assistant."""

    paused: bool


# ---------------------------------------------------------------------------
# Shared state
# ---------------------------------------------------------------------------


class GestureName(StrEnum):
    """Canonical names used in config mappings and the debug panel."""

    PINCH = "pinch"
    DOUBLE_PINCH = "double_pinch"
    DRAG = "drag"
    TWO_FINGER_SCROLL = "two_finger_scroll"
    OPEN_PALM = "open_palm"
    FIST = "fist"
    VICTORY = "victory"
    THUMB_UP = "thumb_up"
    THUMB_DOWN = "thumb_down"
    POINTING_UP = "pointing_up"
    SWIPE_LEFT = "swipe_left"
    SWIPE_RIGHT = "swipe_right"
    SWIPE_UP = "swipe_up"
    SWIPE_DOWN = "swipe_down"
    DOUBLE_CLAP = "double_clap"
    BOTH_PALMS = "both_palms"
    BOTH_PINCH = "both_pinch"
    HEAD_NOD = "head_nod"
    HEAD_SHAKE = "head_shake"
    HEAD_TILT_LEFT = "head_tilt_left"
    HEAD_TILT_RIGHT = "head_tilt_right"


class AssistantState:
    """Thread-safe running/paused flags shared by every engine.

    The double-clap detector runs regardless of `is_running`; every other
    gesture and voice emission is gated on it.
    """

    def __init__(self) -> None:
        self._running = threading.Event()
        self._paused = threading.Event()
        self._lock = threading.Lock()
        self._listeners: list = []

    @property
    def is_running(self) -> bool:
        return self._running.is_set()

    @property
    def is_paused(self) -> bool:
        return self._paused.is_set()

    @property
    def accepts_actions(self) -> bool:
        """True when ordinary gesture/voice actions should be emitted."""
        return self._running.is_set() and not self._paused.is_set()

    def start(self) -> bool:
        """Returns True if this call actually changed the state."""
        if self._running.is_set():
            return False
        self._running.set()
        self._paused.clear()
        self._notify()
        return True

    def stop(self) -> bool:
        if not self._running.is_set():
            return False
        self._running.clear()
        self._paused.clear()
        self._notify()
        return True

    def toggle(self) -> bool:
        """Flips state; returns the new `is_running` value."""
        with self._lock:
            if self._running.is_set():
                self.stop()
            else:
                self.start()
            return self._running.is_set()

    def set_paused(self, paused: bool) -> None:
        self._paused.set() if paused else self._paused.clear()
        self._notify()

    def add_listener(self, callback) -> None:
        """Register a zero-argument callable invoked on every state change."""
        self._listeners.append(callback)

    def _notify(self) -> None:
        for callback in list(self._listeners):
            try:
                callback()
            except Exception:  # a broken listener must not break state changes
                pass
