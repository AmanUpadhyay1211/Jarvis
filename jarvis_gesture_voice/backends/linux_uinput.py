"""Linux input backend built on /dev/uinput.

Wayland has no XTEST, so pyautogui and pynput cannot inject input into a GNOME
Wayland session -- and on Fedora 43 there is no X11 session to fall back to.
What does work is creating virtual input devices in the kernel: the compositor
receives those events through libinput exactly as if they came from real
hardware, so both input injection and GNOME's own keyboard shortcuts work.

Requires membership of the "input" group; see tools/setup_linux.sh.
"""

from __future__ import annotations

import logging
import shutil
import subprocess
import time

from evdev import AbsInfo, UInput
from evdev import ecodes as e

logger = logging.getLogger(__name__)

#: Absolute axes are reported over this range and mapped onto the screen by the
#: compositor, so we never need to know the screen resolution in pixels.
ABS_MAX = 65535

#: libinput needs a moment to open a newly created device. Events written
#: before it does are dropped silently.
DEVICE_SETTLE_SECONDS = 0.6

#: One wheel notch in the high-resolution scroll axis.
HI_RES_WHEEL_STEP = 120

#: Scroll axes advertised by the pointer. The HI_RES variants are what modern
#: libinput actually reads; capabilities are fixed at device creation, so an
#: axis omitted here would be dropped at write time. Guarded because the
#: constants are absent on older kernel headers.
_WHEEL_AXES = [e.REL_WHEEL, e.REL_HWHEEL]
for _axis in ("REL_WHEEL_HI_RES", "REL_HWHEEL_HI_RES"):
    if hasattr(e, _axis):
        _WHEEL_AXES.append(getattr(e, _axis))

BUTTON_CODES = {
    "left": e.BTN_LEFT,
    "right": e.BTN_RIGHT,
    "middle": e.BTN_MIDDLE,
}

# Key names accepted in config and voice commands -> evdev key codes.
KEY_ALIASES: dict[str, int] = {
    "ctrl": e.KEY_LEFTCTRL,
    "control": e.KEY_LEFTCTRL,
    "shift": e.KEY_LEFTSHIFT,
    "alt": e.KEY_LEFTALT,
    "super": e.KEY_LEFTMETA,
    "meta": e.KEY_LEFTMETA,
    "win": e.KEY_LEFTMETA,
    "enter": e.KEY_ENTER,
    "return": e.KEY_ENTER,
    "tab": e.KEY_TAB,
    "esc": e.KEY_ESC,
    "escape": e.KEY_ESC,
    "space": e.KEY_SPACE,
    "backspace": e.KEY_BACKSPACE,
    "delete": e.KEY_DELETE,
    "home": e.KEY_HOME,
    "end": e.KEY_END,
    "page_up": e.KEY_PAGEUP,
    "pageup": e.KEY_PAGEUP,
    "page_down": e.KEY_PAGEDOWN,
    "pagedown": e.KEY_PAGEDOWN,
    "up": e.KEY_UP,
    "down": e.KEY_DOWN,
    "left": e.KEY_LEFT,
    "right": e.KEY_RIGHT,
    "insert": e.KEY_INSERT,
    "playpause": e.KEY_PLAYPAUSE,
    "nextsong": e.KEY_NEXTSONG,
    "prevsong": e.KEY_PREVIOUSSONG,
    "volumeup": e.KEY_VOLUMEUP,
    "volumedown": e.KEY_VOLUMEDOWN,
    "mute": e.KEY_MUTE,
}
for _n in range(1, 13):
    KEY_ALIASES[f"f{_n}"] = getattr(e, f"KEY_F{_n}")
for _c in "abcdefghijklmnopqrstuvwxyz":
    KEY_ALIASES[_c] = getattr(e, f"KEY_{_c.upper()}")
for _d in "0123456789":
    KEY_ALIASES[_d] = getattr(e, f"KEY_{_d}")

# Printable ASCII -> (key code, needs shift). US layout; see type_text().
_UNSHIFTED = {
    "-": e.KEY_MINUS, "=": e.KEY_EQUAL, "[": e.KEY_LEFTBRACE, "]": e.KEY_RIGHTBRACE,
    "\\": e.KEY_BACKSLASH, ";": e.KEY_SEMICOLON, "'": e.KEY_APOSTROPHE,
    "`": e.KEY_GRAVE, ",": e.KEY_COMMA, ".": e.KEY_DOT, "/": e.KEY_SLASH,
    " ": e.KEY_SPACE, "\n": e.KEY_ENTER, "\t": e.KEY_TAB,
}
_SHIFTED = {
    "!": e.KEY_1, "@": e.KEY_2, "#": e.KEY_3, "$": e.KEY_4, "%": e.KEY_5,
    "^": e.KEY_6, "&": e.KEY_7, "*": e.KEY_8, "(": e.KEY_9, ")": e.KEY_0,
    "_": e.KEY_MINUS, "+": e.KEY_EQUAL, "{": e.KEY_LEFTBRACE, "}": e.KEY_RIGHTBRACE,
    "|": e.KEY_BACKSLASH, ":": e.KEY_SEMICOLON, '"': e.KEY_APOSTROPHE,
    "~": e.KEY_GRAVE, "<": e.KEY_COMMA, ">": e.KEY_DOT, "?": e.KEY_SLASH,
}

CHAR_MAP: dict[str, tuple[int, bool]] = {}
for _ch, _code in _UNSHIFTED.items():
    CHAR_MAP[_ch] = (_code, False)
for _ch, _code in _SHIFTED.items():
    CHAR_MAP[_ch] = (_code, True)
for _ch in "abcdefghijklmnopqrstuvwxyz":
    CHAR_MAP[_ch] = (getattr(e, f"KEY_{_ch.upper()}"), False)
    CHAR_MAP[_ch.upper()] = (getattr(e, f"KEY_{_ch.upper()}"), True)
for _ch in "0123456789":
    CHAR_MAP[_ch] = (getattr(e, f"KEY_{_ch}"), False)


class UinputBackend:
    """Virtual keyboard and pointer.

    Two separate devices, because libinput classifies a device by its whole
    capability set -- a single device advertising both keys and absolute axes
    tends to be misread as a tablet with buttons.
    """

    name = "uinput"

    def __init__(self, pointer_mode: str = "absolute", type_interval_s: float = 0.008) -> None:
        self.pointer_mode = pointer_mode
        self.type_interval_s = type_interval_s
        self._pressed_buttons: set[str] = set()

        # Dead-reckoned position, only meaningful in relative mode.
        self._cursor_x = 0.5
        self._cursor_y = 0.5
        self._needs_homing = pointer_mode == "relative"

        self._keyboard = self._create_keyboard()
        self._pointer = (
            self._create_absolute_pointer()
            if pointer_mode == "absolute"
            else self._create_relative_pointer()
        )

        # One settle wait covers both devices.
        time.sleep(DEVICE_SETTLE_SECONDS)
        logger.info("uinput backend ready (pointer_mode=%s)", pointer_mode)

    # -- device creation ----------------------------------------------------

    def _create_keyboard(self) -> UInput:
        # Advertise every key we might ever send; capabilities are fixed at
        # creation time and a key outside the set is silently dropped.
        keys = sorted({*KEY_ALIASES.values(), *(c for c, _ in CHAR_MAP.values())})
        return UInput({e.EV_KEY: keys}, name="jarvis-virtual-keyboard", version=0x1)

    def _create_absolute_pointer(self) -> UInput:
        capabilities = {
            e.EV_KEY: list(BUTTON_CODES.values()),
            e.EV_ABS: [
                (e.ABS_X, AbsInfo(0, 0, ABS_MAX, 0, 0, 0)),
                (e.ABS_Y, AbsInfo(0, 0, ABS_MAX, 0, 0, 0)),
            ],
            e.EV_REL: _WHEEL_AXES,
        }
        # INPUT_PROP_POINTER marks this as driving a cursor. Without it libinput
        # may treat absolute axes as a touchscreen, where taps teleport and no
        # cursor is drawn.
        try:
            return UInput(
                capabilities,
                name="jarvis-virtual-pointer",
                version=0x1,
                input_props=[e.INPUT_PROP_POINTER],
            )
        except TypeError:
            logger.warning("evdev build has no input_props support; creating without it")
            return UInput(capabilities, name="jarvis-virtual-pointer", version=0x1)

    def _create_relative_pointer(self) -> UInput:
        capabilities = {
            e.EV_KEY: list(BUTTON_CODES.values()),
            e.EV_REL: [e.REL_X, e.REL_Y, *_WHEEL_AXES],
        }
        return UInput(capabilities, name="jarvis-virtual-pointer", version=0x1)

    # -- pointer ------------------------------------------------------------

    def move_to(self, x: float, y: float) -> None:
        x = min(max(x, 0.0), 1.0)
        y = min(max(y, 0.0), 1.0)
        if self.pointer_mode == "absolute":
            self._pointer.write(e.EV_ABS, e.ABS_X, int(x * ABS_MAX))
            self._pointer.write(e.EV_ABS, e.ABS_Y, int(y * ABS_MAX))
            self._pointer.syn()
        else:
            self._move_relative(x, y)
        self._cursor_x, self._cursor_y = x, y

    def _move_relative(self, x: float, y: float) -> None:
        """Dead-reckoning fallback when absolute positioning is unavailable.

        libinput applies pointer acceleration to relative motion, so a delta is
        not a pixel count and error accumulates. We re-home against the (0, 0)
        clamp on the first move and whenever the estimate has drifted to an
        edge, then step toward the target.
        """
        if self._needs_homing:
            for _ in range(4):
                self._pointer.write(e.EV_REL, e.REL_X, -ABS_MAX)
                self._pointer.write(e.EV_REL, e.REL_Y, -ABS_MAX)
                self._pointer.syn()
            self._cursor_x = self._cursor_y = 0.0
            self._needs_homing = False

        # Scale is arbitrary without knowing the resolution; 1600 is a
        # reasonable stand-in that keeps motion responsive on common displays.
        scale = 1600
        dx = int((x - self._cursor_x) * scale)
        dy = int((y - self._cursor_y) * scale)
        if dx or dy:
            self._pointer.write(e.EV_REL, e.REL_X, dx)
            self._pointer.write(e.EV_REL, e.REL_Y, dy)
            self._pointer.syn()

    def mouse_down(self, button: str = "left") -> None:
        code = BUTTON_CODES.get(button)
        if code is None:
            logger.warning("Unknown mouse button %r", button)
            return
        self._pointer.write(e.EV_KEY, code, 1)
        self._pointer.syn()
        self._pressed_buttons.add(button)

    def mouse_up(self, button: str = "left") -> None:
        code = BUTTON_CODES.get(button)
        if code is None:
            return
        self._pointer.write(e.EV_KEY, code, 0)
        self._pointer.syn()
        self._pressed_buttons.discard(button)

    def click(self, button: str = "left") -> None:
        if button == "double":
            for _ in range(2):
                self._tap_button("left")
                time.sleep(0.04)
            return
        self._tap_button(button)

    def _tap_button(self, button: str) -> None:
        self.mouse_down(button)
        time.sleep(0.02)
        self.mouse_up(button)

    def scroll(self, amount: int, horizontal: bool = False) -> None:
        axis = e.REL_HWHEEL if horizontal else e.REL_WHEEL
        hi_res_name = "REL_HWHEEL_HI_RES" if horizontal else "REL_WHEEL_HI_RES"
        hi_res = getattr(e, hi_res_name, None)
        step = 1 if amount > 0 else -1
        for _ in range(abs(amount)):
            self._pointer.write(e.EV_REL, axis, step)
            # Modern libinput reads the hi-res axis; emitting both keeps older
            # and newer stacks happy.
            if hi_res is not None:
                self._pointer.write(e.EV_REL, hi_res, step * HI_RES_WHEEL_STEP)
            self._pointer.syn()
            time.sleep(0.01)

    # -- keyboard -----------------------------------------------------------

    def hotkey(self, *keys: str) -> None:
        codes = []
        for key in keys:
            code = KEY_ALIASES.get(key.lower())
            if code is None:
                logger.warning("Unknown key %r in chord %s", key, keys)
                return
            codes.append(code)

        for code in codes:
            self._keyboard.write(e.EV_KEY, code, 1)
            self._keyboard.syn()
            time.sleep(0.012)
        time.sleep(0.03)
        for code in reversed(codes):
            self._keyboard.write(e.EV_KEY, code, 0)
            self._keyboard.syn()
            time.sleep(0.008)

    def type_text(self, text: str) -> None:
        """Type text at the cursor.

        uinput sends scancodes, not characters, so the result depends on the
        active keyboard layout -- the direct path assumes US QWERTY. Anything
        outside the ASCII map (accents, emoji, other layouts) goes via the
        clipboard instead, which is layout-independent.
        """
        if not text:
            return
        if any(ch not in CHAR_MAP for ch in text):
            if self._type_via_clipboard(text):
                return
            logger.warning("Dropping characters outside the US-layout ASCII map")

        for ch in text:
            mapping = CHAR_MAP.get(ch)
            if mapping is None:
                continue
            code, needs_shift = mapping
            if needs_shift:
                self._keyboard.write(e.EV_KEY, e.KEY_LEFTSHIFT, 1)
            self._keyboard.write(e.EV_KEY, code, 1)
            self._keyboard.write(e.EV_KEY, code, 0)
            if needs_shift:
                self._keyboard.write(e.EV_KEY, e.KEY_LEFTSHIFT, 0)
            self._keyboard.syn()
            time.sleep(self.type_interval_s)

    def _type_via_clipboard(self, text: str) -> bool:
        """Copy with wl-copy and paste with Ctrl+V. Returns False if unavailable."""
        tool = shutil.which("wl-copy") or shutil.which("xclip")
        if not tool:
            return False
        try:
            args = [tool] if tool.endswith("wl-copy") else [tool, "-selection", "clipboard"]
            subprocess.run(args, input=text.encode("utf-8"), check=True, timeout=3)
        except (subprocess.SubprocessError, OSError) as exc:
            logger.warning("Clipboard copy failed (%s)", exc)
            return False
        time.sleep(0.08)
        self.hotkey("ctrl", "v")
        return True

    # -- lifecycle ----------------------------------------------------------

    def close(self) -> None:
        # Release anything still held, or the button stays stuck after exit.
        for button in list(self._pressed_buttons):
            try:
                self.mouse_up(button)
            except Exception:
                pass
        for device in (self._keyboard, self._pointer):
            try:
                device.close()
            except Exception:
                pass
        logger.info("uinput devices released")
