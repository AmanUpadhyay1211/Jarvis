#!/usr/bin/env python3
"""Standalone probe for Wayland input injection via /dev/uinput.

Run this BEFORE anything else. It answers the one question the rest of the
application depends on: can we create a virtual pointer that GNOME/mutter
actually maps to the screen?

    python tools/test_uinput.py

Absolute mode is strongly preferred -- libinput applies no pointer acceleration
to absolute devices, so normalized coordinates map to the screen exactly and we
never need to query the screen resolution. If absolute mode fails, the relative
fallback still works but needs acceleration compensation.
"""

from __future__ import annotations

import sys
import time

try:
    from evdev import AbsInfo, UInput
    from evdev import ecodes as e
except ImportError:
    sys.exit(
        "python-evdev is not installed.\n"
        "    pip install evdev\n"
        "(needs gcc, python3-devel and kernel-headers, which are already present "
        "on this machine)"
    )

# libinput/mutter need a moment to notice a newly created device and open it.
# Events written before that are silently dropped -- this is the single most
# common reason a uinput script "does nothing".
DEVICE_SETTLE_SECONDS = 1.0

ABS_MAX = 65535


def _check_permissions() -> None:
    """Fail early with an actionable message rather than a bare OSError."""
    import os

    if not os.path.exists("/dev/uinput"):
        sys.exit("/dev/uinput does not exist. Run: sudo modprobe uinput")
    if not os.access("/dev/uinput", os.W_OK):
        sys.exit(
            "No write access to /dev/uinput.\n\n"
            "Run the one-time setup, then log out and back in:\n"
            "    sudo ./tools/setup_linux.sh\n"
        )


def _make_absolute_pointer(with_props: bool) -> UInput:
    """Virtual pointer reporting absolute position over a 0..65535 grid.

    INPUT_PROP_POINTER tells libinput "this drives a cursor". Without it the
    device may be classified as a touchscreen (taps teleport, no cursor) or as
    a tablet needing explicit output mapping.
    """
    capabilities = {
        e.EV_KEY: [e.BTN_LEFT, e.BTN_RIGHT, e.BTN_MIDDLE],
        e.EV_ABS: [
            (e.ABS_X, AbsInfo(0, 0, ABS_MAX, 0, 0, 0)),
            (e.ABS_Y, AbsInfo(0, 0, ABS_MAX, 0, 0, 0)),
        ],
    }
    kwargs = {"name": "jarvis-virtual-pointer-abs", "version": 0x1}
    if with_props:
        kwargs["input_props"] = [e.INPUT_PROP_POINTER]
    return UInput(capabilities, **kwargs)


def _make_relative_pointer() -> UInput:
    capabilities = {
        e.EV_KEY: [e.BTN_LEFT, e.BTN_RIGHT, e.BTN_MIDDLE],
        e.EV_REL: [e.REL_X, e.REL_Y, e.REL_WHEEL],
    }
    return UInput(capabilities, name="jarvis-virtual-pointer-rel", version=0x1)


def _move_absolute(ui: UInput, nx: float, ny: float) -> None:
    ui.write(e.EV_ABS, e.ABS_X, int(nx * ABS_MAX))
    ui.write(e.EV_ABS, e.ABS_Y, int(ny * ABS_MAX))
    ui.syn()


def _sweep(ui: UInput, move) -> None:
    """Walk the cursor through a recognisable pattern so it is obvious on screen."""
    waypoints = [
        (0.5, 0.5, "centre"),
        (0.1, 0.1, "top-left"),
        (0.9, 0.1, "top-right"),
        (0.9, 0.9, "bottom-right"),
        (0.1, 0.9, "bottom-left"),
        (0.5, 0.5, "centre"),
    ]
    steps = 20
    cx, cy = 0.5, 0.5
    for nx, ny, label in waypoints:
        print(f"    -> {label:14} ({nx:.1f}, {ny:.1f})")
        # Glide rather than teleport: a smooth path is much easier to see, and
        # a lone jump is easier for the compositor to coalesce away.
        for step in range(1, steps + 1):
            t = step / steps
            move(ui, cx + (nx - cx) * t, cy + (ny - cy) * t)
            time.sleep(0.01)
        cx, cy = nx, ny
        time.sleep(0.35)


def try_absolute(with_props: bool) -> bool:
    label = "absolute + INPUT_PROP_POINTER" if with_props else "absolute (no props)"
    print(f"\n[strategy] {label}")
    try:
        ui = _make_absolute_pointer(with_props)
    except TypeError:
        print("    evdev build does not accept input_props; skipping this variant")
        return False
    except OSError as exc:
        print(f"    could not create device: {exc}")
        return False

    with ui:
        print(f"    created: {ui.device.path if ui.device else '(no node)'}")
        print(f"    waiting {DEVICE_SETTLE_SECONDS}s for the compositor to open it...")
        time.sleep(DEVICE_SETTLE_SECONDS)
        print("    sweeping the cursor -- WATCH YOUR SCREEN")
        _sweep(ui, _move_absolute)

        print("    left-clicking at centre")
        _move_absolute(ui, 0.5, 0.5)
        ui.write(e.EV_KEY, e.BTN_LEFT, 1)
        ui.syn()
        time.sleep(0.05)
        ui.write(e.EV_KEY, e.BTN_LEFT, 0)
        ui.syn()
        time.sleep(0.3)

    return _ask("Did the cursor move around the screen?")


def try_relative() -> bool:
    print("\n[strategy] relative (REL_X / REL_Y)")
    try:
        ui = _make_relative_pointer()
    except OSError as exc:
        print(f"    could not create device: {exc}")
        return False

    with ui:
        print(f"    created: {ui.device.path if ui.device else '(no node)'}")
        time.sleep(DEVICE_SETTLE_SECONDS)
        print("    nudging the cursor in a square -- WATCH YOUR SCREEN")
        for dx, dy in [(12, 0), (0, 12), (-12, 0), (0, -12)]:
            for _ in range(25):
                ui.write(e.EV_REL, e.REL_X, dx)
                ui.write(e.EV_REL, e.REL_Y, dy)
                ui.syn()
                time.sleep(0.008)
            time.sleep(0.2)

    return _ask("Did the cursor trace a square?")


def try_keyboard() -> bool:
    print("\n[strategy] virtual keyboard")
    print("    This will press Ctrl then release it (a no-op on its own).")
    try:
        ui = UInput({e.EV_KEY: [e.KEY_LEFTCTRL, e.KEY_A]}, name="jarvis-virtual-kbd")
    except OSError as exc:
        print(f"    could not create device: {exc}")
        return False

    with ui:
        time.sleep(DEVICE_SETTLE_SECONDS)
        ui.write(e.EV_KEY, e.KEY_LEFTCTRL, 1)
        ui.syn()
        time.sleep(0.03)
        ui.write(e.EV_KEY, e.KEY_LEFTCTRL, 0)
        ui.syn()
    print("    keyboard device created and written to without error")
    return True


def _ask(question: str) -> bool:
    try:
        answer = input(f"\n    {question} [y/N] ").strip().lower()
    except (EOFError, KeyboardInterrupt):
        return False
    return answer.startswith("y")


def main() -> int:
    print(__doc__)
    _check_permissions()
    print("/dev/uinput is writable.\n")
    print("Move focus to a neutral window (e.g. an empty desktop) before continuing.")
    input("Press Enter when ready...")

    if try_absolute(with_props=True):
        verdict = "ABSOLUTE_WITH_PROPS"
    elif try_absolute(with_props=False):
        verdict = "ABSOLUTE_NO_PROPS"
    elif try_relative():
        verdict = "RELATIVE"
    else:
        verdict = "NONE"

    try_keyboard()

    print("\n" + "=" * 62)
    print(f"RESULT: {verdict}")
    print("=" * 62)
    if verdict.startswith("ABSOLUTE"):
        print(
            "Absolute pointing works. Set pointer_mode = \"absolute\" in config\n"
            "(this is the default) and carry on."
        )
    elif verdict == "RELATIVE":
        print(
            "Only relative motion works. Set pointer_mode = \"relative\" in config.\n"
            "Cursor control will use dead-reckoning with periodic re-homing."
        )
    else:
        print(
            "No strategy worked. Check that:\n"
            "  - you logged out and back in after running setup_linux.sh\n"
            "  - `id` lists the 'input' group\n"
            "  - `ls -l /dev/uinput` shows group 'input' and mode 0660"
        )
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
