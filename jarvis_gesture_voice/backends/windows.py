"""Windows input backend.

Written against the same `InputBackend` protocol as the Linux one, but NOT
tested -- it was developed on Fedora. Windows has no equivalent of the Wayland
restriction, so the ordinary pynput/pyautogui path applies.
"""

from __future__ import annotations

import logging
import time

logger = logging.getLogger(__name__)

#: Config key names -> pynput key names.
KEY_ALIASES = {
    "ctrl": "ctrl",
    "control": "ctrl",
    "shift": "shift",
    "alt": "alt",
    "super": "cmd",
    "meta": "cmd",
    "win": "cmd",
    "enter": "enter",
    "return": "enter",
    "tab": "tab",
    "esc": "esc",
    "escape": "esc",
    "space": "space",
    "backspace": "backspace",
    "delete": "delete",
    "home": "home",
    "end": "end",
    "page_up": "page_up",
    "pageup": "page_up",
    "page_down": "page_down",
    "pagedown": "page_down",
    "up": "up",
    "down": "down",
    "left": "left",
    "right": "right",
    "insert": "insert",
    "playpause": "media_play_pause",
    "nextsong": "media_next",
    "prevsong": "media_previous",
    "volumeup": "media_volume_up",
    "volumedown": "media_volume_down",
    "mute": "media_volume_mute",
}


class WindowsBackend:
    name = "windows"

    def __init__(self, type_interval_s: float = 0.008) -> None:
        from pynput.keyboard import Controller as KeyboardController
        from pynput.mouse import Button, Controller as MouseController

        self._Button = Button
        self._mouse = MouseController()
        self._keyboard = KeyboardController()
        self.type_interval_s = type_interval_s
        self._pressed_buttons: set[str] = set()

        # Screen size is needed here because pynput positions in pixels, unlike
        # the absolute uinput device which works in normalized units.
        import ctypes

        user32 = ctypes.windll.user32
        user32.SetProcessDPIAware()
        self._screen_w = user32.GetSystemMetrics(0)
        self._screen_h = user32.GetSystemMetrics(1)
        logger.info("Windows backend ready (%dx%d)", self._screen_w, self._screen_h)

    def _button(self, name: str):
        return {
            "left": self._Button.left,
            "right": self._Button.right,
            "middle": self._Button.middle,
        }.get(name, self._Button.left)

    def move_to(self, x: float, y: float) -> None:
        x = min(max(x, 0.0), 1.0)
        y = min(max(y, 0.0), 1.0)
        self._mouse.position = (int(x * self._screen_w), int(y * self._screen_h))

    def mouse_down(self, button: str = "left") -> None:
        self._mouse.press(self._button(button))
        self._pressed_buttons.add(button)

    def mouse_up(self, button: str = "left") -> None:
        self._mouse.release(self._button(button))
        self._pressed_buttons.discard(button)

    def click(self, button: str = "left") -> None:
        if button == "double":
            self._mouse.click(self._Button.left, 2)
            return
        self._mouse.click(self._button(button))

    def scroll(self, amount: int, horizontal: bool = False) -> None:
        self._mouse.scroll(amount if horizontal else 0, 0 if horizontal else amount)

    def _resolve(self, key: str):
        from pynput.keyboard import Key

        name = KEY_ALIASES.get(key.lower(), key.lower())
        if len(name) == 1:
            return name
        return getattr(Key, name, None)

    def hotkey(self, *keys: str) -> None:
        resolved = [self._resolve(k) for k in keys]
        if any(k is None for k in resolved):
            logger.warning("Unknown key in chord %s", keys)
            return
        for key in resolved:
            self._keyboard.press(key)
            time.sleep(0.01)
        time.sleep(0.02)
        for key in reversed(resolved):
            self._keyboard.release(key)

    def type_text(self, text: str) -> None:
        # pynput handles Unicode on Windows directly, so no clipboard fallback
        # is needed here.
        for ch in text:
            self._keyboard.type(ch)
            time.sleep(self.type_interval_s)

    def close(self) -> None:
        for button in list(self._pressed_buttons):
            try:
                self.mouse_up(button)
            except Exception:
                pass
