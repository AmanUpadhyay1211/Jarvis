"""Windows desktop integration: app launching, media, volume.

Untested -- developed on Fedora. Windows has no MPRIS or wpctl, so media and
volume fall back to media keys via the input backend, which the executor
handles when these helpers return False.
"""

from __future__ import annotations

import logging
import subprocess

logger = logging.getLogger(__name__)


def launch_app(candidates: list[list[str]], extra_args: list[str] | None = None) -> bool:
    for command in candidates:
        argv = [*command, *(extra_args or [])]
        try:
            subprocess.Popen(
                argv,
                shell=False,
                creationflags=getattr(subprocess, "DETACHED_PROCESS", 0),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                stdin=subprocess.DEVNULL,
            )
            logger.info("Launched: %s", " ".join(argv))
            return True
        except OSError as exc:
            logger.debug("Could not launch %s: %s", argv, exc)
    logger.warning("No launchable command among %s", candidates)
    return False


def media_action(action: str) -> bool:
    """Always False: the executor then sends the corresponding media key."""
    return False


def volume_action(action: str, step: int = 5) -> bool:
    """Always False: the executor then sends the corresponding volume key."""
    return False
