"""Linux desktop integration: app launching, media, volume.

Media control goes through D-Bus MPRIS rather than media keys. MPRIS addresses
the player directly, so it works when the player is minimised or on another
workspace, and it reports back whether anything actually handled the request.
Volume goes through `wpctl` (PipeWire), which is what Fedora uses.
"""

from __future__ import annotations

import logging
import shutil
import subprocess

logger = logging.getLogger(__name__)

MPRIS_PREFIX = "org.mpris.MediaPlayer2."
MPRIS_PATH = "/org/mpris/MediaPlayer2"
MPRIS_IFACE = "org.mpris.MediaPlayer2.Player"

DEFAULT_SINK = "@DEFAULT_AUDIO_SINK@"


def launch_app(candidates: list[list[str]], extra_args: list[str] | None = None) -> bool:
    """Try each candidate command until one starts.

    Detaches with start_new_session so the child outlives us and never
    inherits our stdin/stdout.
    """
    for command in candidates:
        executable = shutil.which(command[0])
        if executable is None:
            continue
        argv = [executable, *command[1:], *(extra_args or [])]
        try:
            subprocess.Popen(
                argv,
                start_new_session=True,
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


# ---------------------------------------------------------------------------
# Media (MPRIS over D-Bus)
# ---------------------------------------------------------------------------


def _busctl(*args: str) -> subprocess.CompletedProcess | None:
    """Run busctl on the session bus.

    busctl ships with systemd, so it is always present on Fedora and saves
    pulling in a Python D-Bus binding for a handful of calls.
    """
    if shutil.which("busctl") is None:
        return None
    try:
        return subprocess.run(
            ["busctl", "--user", *args],
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
    except (subprocess.SubprocessError, OSError) as exc:
        logger.debug("busctl failed: %s", exc)
        return None


def list_mpris_players() -> list[str]:
    result = _busctl("list", "--no-legend")
    if result is None or result.returncode != 0:
        return []
    names = []
    for line in result.stdout.splitlines():
        name = line.split()[0] if line.split() else ""
        if name.startswith(MPRIS_PREFIX):
            names.append(name)
    return names


def _preferred_player(players: list[str]) -> str | None:
    """Pick the player most likely to be the one in use.

    Prefers whichever reports Playing; otherwise falls back to the first.
    """
    if not players:
        return None
    for name in players:
        result = _busctl(
            "get-property", name, MPRIS_PATH, MPRIS_IFACE, "PlaybackStatus"
        )
        if result is not None and result.returncode == 0 and "Playing" in result.stdout:
            return name
    return players[0]


def media_action(action: str) -> bool:
    """action: play | pause | playpause | next | prev."""
    method = {
        "play": "Play",
        "pause": "Pause",
        "playpause": "PlayPause",
        "next": "Next",
        "prev": "Previous",
    }.get(action)
    if method is None:
        logger.warning("Unknown media action %r", action)
        return False

    player = _preferred_player(list_mpris_players())
    if player is None:
        logger.info("No MPRIS player on the bus; falling back to media keys")
        return False

    result = _busctl("call", player, MPRIS_PATH, MPRIS_IFACE, method)
    if result is None or result.returncode != 0:
        logger.debug("MPRIS %s on %s failed", method, player)
        return False
    logger.info("MPRIS %s -> %s", method, player.removeprefix(MPRIS_PREFIX))
    return True


# ---------------------------------------------------------------------------
# Volume (PipeWire / wpctl)
# ---------------------------------------------------------------------------


def volume_action(action: str, step: int = 5) -> bool:
    """action: up | down | mute."""
    if shutil.which("wpctl") is None:
        logger.debug("wpctl not found; falling back to media keys")
        return False

    fraction = f"{step / 100:.2f}"
    if action == "up":
        # -l caps at 100% so a run of "volume up" cannot blow past unity gain.
        args = ["set-volume", "-l", "1.0", DEFAULT_SINK, f"{fraction}+"]
    elif action == "down":
        args = ["set-volume", DEFAULT_SINK, f"{fraction}-"]
    elif action == "mute":
        args = ["set-mute", DEFAULT_SINK, "toggle"]
    else:
        logger.warning("Unknown volume action %r", action)
        return False

    try:
        result = subprocess.run(
            ["wpctl", *args], capture_output=True, text=True, timeout=3, check=False
        )
    except (subprocess.SubprocessError, OSError) as exc:
        logger.debug("wpctl failed: %s", exc)
        return False

    if result.returncode != 0:
        logger.debug("wpctl %s failed: %s", args, result.stderr.strip())
        return False
    logger.info("Volume %s", action)
    return True
