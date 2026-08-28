"""Platform input backends.

Everything that touches the mouse or keyboard goes through `InputBackend`, so
the executor never learns whether it is driving uinput, pynput, or nothing at
all in dry-run mode.
"""

from __future__ import annotations

import logging
import platform
from typing import Protocol, runtime_checkable

logger = logging.getLogger(__name__)


@runtime_checkable
class InputBackend(Protocol):
    """Low-level mouse and keyboard control."""

    name: str

    def move_to(self, x: float, y: float) -> None:
        """Move the cursor to a normalized screen position (0.0 - 1.0)."""

    def click(self, button: str = "left") -> None:
        """One of "left", "right", "middle", "double"."""

    def mouse_down(self, button: str = "left") -> None: ...

    def mouse_up(self, button: str = "left") -> None: ...

    def scroll(self, amount: int, horizontal: bool = False) -> None:
        """Positive scrolls up / right."""

    def hotkey(self, *keys: str) -> None:
        """Press keys together, then release in reverse order."""

    def type_text(self, text: str) -> None: ...

    def close(self) -> None: ...


class DryRunBackend:
    """Logs what would happen. Used by `main.py --dry-run`.

    Cursor moves are logged at DEBUG because they arrive ~30x per second.
    """

    name = "dry-run"

    def move_to(self, x: float, y: float) -> None:
        logger.debug("[dry-run] move_to(%.3f, %.3f)", x, y)

    def click(self, button: str = "left") -> None:
        logger.info("[dry-run] click(%s)", button)

    def mouse_down(self, button: str = "left") -> None:
        logger.info("[dry-run] mouse_down(%s)", button)

    def mouse_up(self, button: str = "left") -> None:
        logger.info("[dry-run] mouse_up(%s)", button)

    def scroll(self, amount: int, horizontal: bool = False) -> None:
        logger.info("[dry-run] scroll(%d, horizontal=%s)", amount, horizontal)

    def hotkey(self, *keys: str) -> None:
        logger.info("[dry-run] hotkey(%s)", "+".join(keys))

    def type_text(self, text: str) -> None:
        logger.info("[dry-run] type_text(%r)", text)

    def close(self) -> None:
        logger.debug("[dry-run] close()")


def create_backend(dry_run: bool = False, pointer_mode: str = "absolute") -> InputBackend:
    """Pick the right backend for this platform.

    Falls back to `DryRunBackend` rather than crashing, so the GUI still comes
    up and can explain what went wrong -- most often a missing udev rule.
    """
    if dry_run:
        logger.info("Using dry-run backend: no input will be injected")
        return DryRunBackend()

    system = platform.system()
    if system == "Linux":
        from .linux_uinput import UinputBackend

        try:
            return UinputBackend(pointer_mode=pointer_mode)
        except Exception as exc:
            logger.error(
                "Could not create uinput devices (%s).\n"
                "Run the one-time setup and log out/in:\n"
                "    sudo ./tools/setup_linux.sh\n"
                "Falling back to dry-run: gestures and voice will be recognised "
                "but nothing will be controlled.",
                exc,
            )
            return DryRunBackend()

    if system == "Windows":
        from .windows import WindowsBackend

        try:
            return WindowsBackend()
        except Exception as exc:
            logger.error("Could not initialise the Windows backend: %s", exc)
            return DryRunBackend()

    logger.error("Unsupported platform %r; falling back to dry-run", system)
    return DryRunBackend()


__all__ = ["InputBackend", "DryRunBackend", "create_backend"]
