"""Consumes actions and performs them.

Cursor movement is deliberately kept out of the FIFO queue. Gesture tracking
produces positions ~30 times a second; queued behind slower actions they would
back up and the pointer would visibly trail the hand by seconds. Instead the
newest position lives in a single-slot mailbox that each loop iteration reads,
so stale positions are discarded rather than replayed.
"""

from __future__ import annotations

import logging
import queue
import random
import threading
import time
from dataclasses import dataclass
from typing import Callable

from . import integrations
from .backends import InputBackend
from .config import AppConfig, app_table, hotkey_table
from .events import (
    Action,
    AssistantState,
    AssistantToggle,
    Click,
    CloseTab,
    CloseWindow,
    Hotkey,
    LaunchApp,
    MediaAction,
    MinimizeWindow,
    MouseDown,
    MouseUp,
    MoveCursor,
    Scroll,
    SetPaused,
    ShowDesktop,
    Speak,
    SwitchTab,
    SwitchWindow,
    SwitchWorkspace,
    TypeText,
    VolumeAction,
)
from .integrations.browser_cdp import BrowserController
from .tts import TTSEngine

logger = logging.getLogger(__name__)

#: Fallback media/volume keys used when MPRIS or wpctl cannot serve the request.
MEDIA_KEYS = {
    "play": "playpause",
    "pause": "playpause",
    "playpause": "playpause",
    "next": "nextsong",
    "prev": "prevsong",
}
VOLUME_KEYS = {"up": "volumeup", "down": "volumedown", "mute": "mute"}


@dataclass
class ExecutorDebugInfo:
    last_action: str = ""
    last_action_at: float = 0.0
    executed: int = 0
    errors: int = 0
    backend: str = ""


class CursorMailbox:
    """Single-slot holder for the most recent cursor position.

    Overwrites rather than queues -- an old cursor position has no value once a
    newer one exists.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._value: tuple[float, float] | None = None

    def set(self, x: float, y: float) -> None:
        with self._lock:
            self._value = (x, y)

    def take(self) -> tuple[float, float] | None:
        with self._lock:
            value, self._value = self._value, None
            return value


class ActionExecutor:
    def __init__(
        self,
        config: AppConfig,
        state: AssistantState,
        backend: InputBackend,
        tts: TTSEngine,
        on_status: Callable[[str], None] | None = None,
    ) -> None:
        self.config = config
        self.state = state
        self.backend = backend
        self.tts = tts
        self._on_status = on_status

        self.queue: queue.Queue[Action] = queue.Queue()
        self.cursor = CursorMailbox()
        self.debug = ExecutorDebugInfo(backend=getattr(backend, "name", "?"))

        self.browser = BrowserController(
            host=config.browser.cdp_host,
            port=config.browser.cdp_port,
            timeout=config.browser.cdp_timeout_s,
        )
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()

    # -- lifecycle ----------------------------------------------------------

    def start(self) -> None:
        if self._thread is not None:
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="executor", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=3.0)
            self._thread = None

    def submit(self, action: Action) -> None:
        """Entry point for the gesture and voice engines."""
        if isinstance(action, MoveCursor):
            self.cursor.set(action.x, action.y)
            return
        self.queue.put(action)

    def set_cursor(self, x: float, y: float) -> None:
        self.cursor.set(x, y)

    # -- main loop ----------------------------------------------------------

    def _run(self) -> None:
        logger.info("Action executor running (backend=%s)", self.debug.backend)
        while not self._stop.is_set():
            # Discrete actions first: a click must land where the cursor was
            # asked to be, not one frame behind it.
            drained = 0
            while drained < 32:
                try:
                    action = self.queue.get_nowait()
                except queue.Empty:
                    break
                drained += 1
                self._execute(action)

            position = self.cursor.take()
            if position is not None:
                try:
                    self.backend.move_to(*position)
                except Exception as exc:
                    logger.debug("Cursor move failed: %s", exc)

            # ~4 ms: fast enough for smooth motion at 30 fps input, idle enough
            # not to spin a core.
            time.sleep(0.004)
        logger.info("Action executor stopped")

    def _execute(self, action: Action) -> None:
        try:
            self._dispatch(action)
            self.debug.executed += 1
            self.debug.last_action = f"{type(action).__name__}({action.source})"
            self.debug.last_action_at = time.monotonic()
        except Exception as exc:
            self.debug.errors += 1
            logger.exception("Failed to execute %s: %s", action, exc)

    # -- dispatch -----------------------------------------------------------

    def _dispatch(self, action: Action) -> None:
        hotkeys = hotkey_table()

        match action:
            case AssistantToggle():
                self._toggle_assistant()

            case SetPaused(paused=paused):
                self.state.set_paused(paused)
                self._status("Paused" if paused else "Resumed")

            case MoveCursor(x=x, y=y):
                self.backend.move_to(x, y)

            case Click(button=button):
                self.backend.click(button)

            case MouseDown(button=button):
                self.backend.mouse_down(button)

            case MouseUp(button=button):
                self.backend.mouse_up(button)

            case Scroll(amount=amount, horizontal=horizontal):
                self.backend.scroll(amount, horizontal)

            case Hotkey(keys=keys):
                self.backend.hotkey(*keys)

            case TypeText(text=text):
                self.backend.type_text(text)

            case LaunchApp(app=app):
                self._launch(app)

            case CloseTab(target=target):
                self._close_tab(target)

            case SwitchTab(target=target):
                self._switch_tab(target)

            case CloseWindow():
                self.backend.hotkey(*hotkeys["close_window"])

            case MinimizeWindow():
                self.backend.hotkey(*hotkeys["minimize"])

            case ShowDesktop():
                self.backend.hotkey(*hotkeys["show_desktop"])

            case SwitchWindow():
                self.backend.hotkey(*hotkeys["switch_window"])

            case SwitchWorkspace(direction=direction):
                key = "workspace_left" if direction == "left" else "workspace_right"
                self.backend.hotkey(*hotkeys[key])

            case MediaAction(action=media):
                self._media(media)

            case VolumeAction(action=volume, step=step):
                self._volume(volume, step)

            case Speak(text=text):
                self.tts.speak(text)

            case _:
                logger.warning("No handler for %s", type(action).__name__)

    # -- handlers -----------------------------------------------------------

    def _toggle_assistant(self) -> None:
        now_running = self.state.toggle()
        messages = self.config.messages
        if now_running:
            message = random.choice(messages.greetings)
            logger.info("Assistant STARTED - %s", message)
        else:
            message = random.choice(messages.farewells)
            logger.info("Assistant STOPPED - %s", message)
            # Never leave a button held down across a stop.
            try:
                self.backend.mouse_up("left")
            except Exception:
                pass
        self.tts.speak(message)
        self._status(message)

    def _launch(self, app: str) -> None:
        candidates = app_table().get(app)
        if not candidates:
            logger.warning("No launch command configured for %r", app)
            self._status(f"Don't know how to open {app}")
            return

        extra: list[str] = []
        # Starting the browser ourselves is the one chance to enable CDP, which
        # is what makes "close the LinkedIn tab" possible at all.
        if app in ("chrome", "brave") and self.config.browser.launch_with_debug_port:
            if not self.browser.is_available():
                extra.append(f"--remote-debugging-port={self.config.browser.cdp_port}")

        if integrations.launch_app(candidates, extra):
            self._status(f"Opening {app}")
        else:
            self._status(f"Could not open {app}")

    def _close_tab(self, target: str) -> None:
        if target != "this" and self.config.browser.cdp_enabled:
            if self.browser.is_available():
                if self.browser.close_tab(target):
                    self._status(f"Closed {target}")
                    return
                self._status(f"No tab matching {target}")
                return
            # Closing the focused tab when asked for a named one would shut the
            # wrong page, so say why instead of guessing.
            logger.info("CDP unavailable; cannot target the %r tab", target)
            self.tts.speak(
                f"I can't see your tabs. Restart the browser with remote debugging "
                f"to close {target}."
            )
            self._status(f"CDP unavailable - cannot target {target}")
            return
        self.backend.hotkey("ctrl", "w")
        self._status("Closed tab")

    def _switch_tab(self, target: str) -> None:
        if self.config.browser.cdp_enabled and self.browser.is_available():
            if self.browser.activate_tab(target):
                self._status(f"Switched to {target}")
                return
            self._status(f"No tab matching {target}")
            return
        self._status("CDP unavailable - cannot switch tabs")

    def _media(self, media: str) -> None:
        # MPRIS addresses the player directly, so it works even when the player
        # is minimised or on another workspace.
        if integrations.media_action(media):
            self._status(f"Media: {media}")
            return
        key = MEDIA_KEYS.get(media)
        if key:
            self.backend.hotkey(key)
            self._status(f"Media: {media}")

    def _volume(self, volume: str, step: int) -> None:
        if integrations.volume_action(volume, step):
            self._status(f"Volume {volume}")
            return
        key = VOLUME_KEYS.get(volume)
        if key:
            self.backend.hotkey(key)
            self._status(f"Volume {volume}")

    def _status(self, message: str) -> None:
        if self._on_status is not None:
            try:
                self._on_status(message)
            except Exception:
                pass
