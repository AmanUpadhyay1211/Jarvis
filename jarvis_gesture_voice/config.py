"""Configuration: typed dataclasses with JSON persistence.

Loaded once at startup and shared by every engine. The GUI mutates these
objects live -- engines read the values each frame rather than caching them, so
slider changes take effect immediately without a restart.
"""

from __future__ import annotations

import json
import logging
import platform
from dataclasses import asdict, dataclass, field
from pathlib import Path

logger = logging.getLogger(__name__)

PACKAGE_DIR = Path(__file__).resolve().parent
MODELS_DIR = PACKAGE_DIR / "models"
DEFAULT_CONFIG_PATH = PACKAGE_DIR / "settings.json"

IS_LINUX = platform.system() == "Linux"
IS_WINDOWS = platform.system() == "Windows"


# ---------------------------------------------------------------------------
# Sections
# ---------------------------------------------------------------------------


@dataclass
class CameraConfig:
    device_index: int = 0
    width: int = 640
    height: int = 480
    fps: int = 30
    #: Mirror the frame so moving your hand right moves the cursor right.
    flip_horizontal: bool = True


@dataclass
class CursorConfig:
    enabled: bool = True

    #: Fraction of the frame mapped to the whole screen. Mapping the full frame
    #: would mean reaching the very edge of the camera's view to touch a screen
    #: corner, which is uncomfortable and where tracking is least reliable.
    active_region_x: float = 0.62
    active_region_y: float = 0.62

    #: One-Euro filter. Lower min_cutoff = steadier when still; higher beta =
    #: less lag when moving fast. These two trade off against each other, which
    #: is exactly what a plain EMA cannot express.
    min_cutoff: float = 1.2
    beta: float = 0.035
    derivative_cutoff: float = 1.0

    #: Ignore sub-pixel-scale tremor entirely (normalized units).
    dead_zone: float = 0.0015


@dataclass
class ClickConfig:
    enabled: bool = True

    #: Pinch distance thresholds, normalized by hand size so they hold at any
    #: distance from the camera. Two values form a Schmitt trigger: the pinch
    #: must close past `close` and reopen past `open` before it can fire again,
    #: which stops chatter when hovering near the boundary.
    pinch_close: float = 0.42
    pinch_open: float = 0.60

    #: A pinch held longer than this becomes a drag instead of a click.
    drag_hold_ms: int = 350
    #: Two pinches inside this window fire `double_pinch_action`.
    double_pinch_ms: int = 420
    double_pinch_action: str = "right"  # "right" | "double"
    #: Minimum gap between consecutive click emissions.
    cooldown_ms: int = 220


@dataclass
class ScrollConfig:
    enabled: bool = True
    #: Vertical hand travel (normalized) that equals one scroll notch.
    units_per_notch: float = 0.028
    invert: bool = False
    max_notches_per_frame: int = 3


@dataclass
class SwipeConfig:
    enabled: bool = True
    #: Normalized distance the palm must cover within `window_ms` to count.
    min_distance: float = 0.22
    window_ms: int = 320
    #: Movement along the other axis must stay below this fraction of the main
    #: axis, otherwise a diagonal drift would register as a swipe.
    max_orthogonal_ratio: float = 0.6
    cooldown_ms: int = 900


@dataclass
class ClapConfig:
    """Double clap is the assistant's start/stop trigger.

    This detector runs even while the assistant is stopped -- it is the only
    way back on.
    """

    enabled: bool = True
    #: Palm-centre separation counting as "hands together", in hand-widths.
    close_distance: float = 1.15
    #: Minimum closing speed (hand-widths per second) so that slowly bringing
    #: the hands together is not mistaken for a clap.
    min_closing_speed: float = 2.2
    #: Ignore further claps for this long after one fires.
    refractory_ms: int = 220
    #: Gap between the two claps of a double clap.
    min_gap_ms: int = 120
    max_gap_ms: int = 700
    #: Require a matching loudness spike on the microphone. A clap is a sharp
    #: broadband transient, so this removes most visual false positives. Ignored
    #: when the voice engine is disabled.
    require_audio_confirm: bool = True
    #: Peak level (0.0-1.0) counting as a clap transient.
    audio_peak_threshold: float = 0.28
    #: How far apart the visual and audio events may be.
    audio_match_ms: int = 220


@dataclass
class TwoHandConfig:
    enabled: bool = True
    both_palms_action: str = "media_playpause"
    both_pinch_action: str = "toggle_pause"


@dataclass
class HeadConfig:
    """Head gestures need a second model, which costs FPS -- off by default."""

    enabled: bool = False
    nod_threshold_deg: float = 12.0
    shake_threshold_deg: float = 15.0
    tilt_threshold_deg: float = 14.0
    window_ms: int = 900
    cooldown_ms: int = 1200


@dataclass
class GestureConfig:
    enabled: bool = True
    max_hands: int = 2
    min_hand_detection_confidence: float = 0.5
    min_hand_presence_confidence: float = 0.5
    min_tracking_confidence: float = 0.5
    #: Which hand drives the cursor: "Right", "Left" or "any".
    cursor_hand: str = "any"
    show_preview: bool = True

    camera: CameraConfig = field(default_factory=CameraConfig)
    cursor: CursorConfig = field(default_factory=CursorConfig)
    click: ClickConfig = field(default_factory=ClickConfig)
    scroll: ScrollConfig = field(default_factory=ScrollConfig)
    swipe: SwipeConfig = field(default_factory=SwipeConfig)
    clap: ClapConfig = field(default_factory=ClapConfig)
    two_hand: TwoHandConfig = field(default_factory=TwoHandConfig)
    head: HeadConfig = field(default_factory=HeadConfig)


@dataclass
class VoiceConfig:
    enabled: bool = True
    #: "vosk" (offline, light) or "whisper" (offline, heavier and more accurate).
    engine: str = "vosk"
    vosk_model_dir: str = "vosk-model-small-en-us-0.15"
    whisper_model: str = "base.en"
    whisper_compute_type: str = "int8"
    sample_rate: int = 16000
    block_ms: int = 100
    input_device: int | None = None

    #: Restrict recognition to the command vocabulary. Hugely more accurate for
    #: commands; automatically lifted for the duration of a "type ..." dictation.
    use_grammar: bool = True
    #: Require "jarvis" (or another prefix) before a command is accepted.
    require_wake_word: bool = False
    wake_word: str = "jarvis"
    wake_word_timeout_s: float = 6.0


@dataclass
class TTSConfig:
    enabled: bool = True
    #: espeak-ng words per minute.
    rate: int = 165
    volume: float = 0.9
    voice: str = "en-us"


@dataclass
class BrowserConfig:
    """Chrome DevTools Protocol -- the only way to target a named tab.

    Needs Chrome/Brave started with --remote-debugging-port. When the port is
    closed, tab-targeted commands fall back to acting on the focused tab.
    """

    cdp_enabled: bool = True
    cdp_port: int = 9222
    cdp_host: str = "127.0.0.1"
    cdp_timeout_s: float = 1.5
    #: Add the debugging flag automatically when we launch the browser.
    launch_with_debug_port: bool = True


@dataclass
class ExecutorConfig:
    #: Log actions instead of performing them. Also settable with --dry-run.
    dry_run: bool = False
    #: "absolute" or "relative" -- see tools/test_uinput.py.
    pointer_mode: str = "absolute"
    #: Delay between synthetic keystrokes when typing text.
    type_interval_ms: int = 8


@dataclass
class MessagesConfig:
    greetings: list[str] = field(
        default_factory=lambda: [
            "How are you, master?",
            "Ready when you are, master.",
            "Systems online. What's the plan, master?",
            "At your service, master.",
        ]
    )
    farewells: list[str] = field(
        default_factory=lambda: [
            "Bye, master.",
            "Going offline. Call me when you need me, master.",
            "Shutting down. See you soon, master.",
            "Standing by, master.",
        ]
    )


@dataclass
class AppConfig:
    gesture: GestureConfig = field(default_factory=GestureConfig)
    voice: VoiceConfig = field(default_factory=VoiceConfig)
    tts: TTSConfig = field(default_factory=TTSConfig)
    browser: BrowserConfig = field(default_factory=BrowserConfig)
    executor: ExecutorConfig = field(default_factory=ExecutorConfig)
    messages: MessagesConfig = field(default_factory=MessagesConfig)
    log_level: str = "INFO"

    # -- persistence --------------------------------------------------------

    @classmethod
    def load(cls, path: Path | str = DEFAULT_CONFIG_PATH) -> AppConfig:
        path = Path(path)
        config = cls()
        if not path.exists():
            logger.info("No settings file at %s; using defaults", path)
            return config
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            logger.warning("Could not read %s (%s); using defaults", path, exc)
            return config
        _merge_into(config, data)
        logger.info("Loaded settings from %s", path)
        return config

    def save(self, path: Path | str = DEFAULT_CONFIG_PATH) -> None:
        path = Path(path)
        try:
            path.write_text(json.dumps(asdict(self), indent=2), encoding="utf-8")
            logger.info("Saved settings to %s", path)
        except OSError as exc:
            logger.error("Could not save settings to %s: %s", path, exc)


def _merge_into(target, data: dict) -> None:
    """Recursively apply a loaded dict onto a config object.

    Unknown keys are ignored so an old settings file keeps working after new
    fields are added, and missing keys keep their defaults.
    """
    for key, value in data.items():
        if not hasattr(target, key):
            continue
        current = getattr(target, key)
        if hasattr(current, "__dataclass_fields__") and isinstance(value, dict):
            _merge_into(current, value)
        else:
            setattr(target, key, value)


# ---------------------------------------------------------------------------
# Model paths and platform-specific tables
# ---------------------------------------------------------------------------

GESTURE_MODEL_PATH = MODELS_DIR / "gesture_recognizer.task"
HAND_MODEL_PATH = MODELS_DIR / "hand_landmarker.task"
FACE_MODEL_PATH = MODELS_DIR / "face_landmarker.task"


def vosk_model_path(config: VoiceConfig) -> Path:
    return MODELS_DIR / config.vosk_model_dir


#: Logical app name -> candidate commands, tried in order until one launches.
LINUX_APPS: dict[str, list[list[str]]] = {
    "chrome": [["google-chrome"], ["google-chrome-stable"], ["chromium-browser"], ["chromium"]],
    "brave": [["brave-browser"], ["brave"]],
    "firefox": [["firefox"]],
    "vscode": [["code"], ["codium"], ["flatpak", "run", "com.visualstudio.code"]],
    "terminal": [
        ["ptyxis", "--new-window"],
        ["gnome-terminal"],
        ["kgx"],
        ["konsole"],
        ["xterm"],
    ],
    "files": [["nautilus"], ["nemo"], ["dolphin"]],
    "calculator": [["gnome-calculator"], ["galculator"]],
    "text editor": [["gnome-text-editor"], ["gedit"]],
    "settings": [["gnome-control-center"]],
    "spotify": [["spotify"], ["flatpak", "run", "com.spotify.Client"]],
}

WINDOWS_APPS: dict[str, list[list[str]]] = {
    "chrome": [["cmd", "/c", "start", "", "chrome"]],
    "brave": [["cmd", "/c", "start", "", "brave"]],
    "firefox": [["cmd", "/c", "start", "", "firefox"]],
    "vscode": [["cmd", "/c", "start", "", "code"]],
    "terminal": [["wt"], ["cmd", "/c", "start", "", "powershell"]],
    "files": [["explorer"]],
    "calculator": [["calc"]],
    "text editor": [["notepad"]],
    "settings": [["cmd", "/c", "start", "", "ms-settings:"]],
    "spotify": [["cmd", "/c", "start", "", "spotify"]],
}


def app_table() -> dict[str, list[list[str]]]:
    return WINDOWS_APPS if IS_WINDOWS else LINUX_APPS


#: Window-management chords. GNOME sees uinput keystrokes as real hardware
#: input, so its ordinary shortcuts work unmodified.
LINUX_HOTKEYS: dict[str, tuple[str, ...]] = {
    "close_window": ("alt", "f4"),
    "minimize": ("super", "h"),
    "show_desktop": ("super", "d"),
    "switch_window": ("alt", "tab"),
    "workspace_left": ("super", "page_up"),
    "workspace_right": ("super", "page_down"),
}

WINDOWS_HOTKEYS: dict[str, tuple[str, ...]] = {
    "close_window": ("alt", "f4"),
    "minimize": ("super", "down"),
    "show_desktop": ("super", "d"),
    "switch_window": ("alt", "tab"),
    "workspace_left": ("ctrl", "super", "left"),
    "workspace_right": ("ctrl", "super", "right"),
}


def hotkey_table() -> dict[str, tuple[str, ...]]:
    return WINDOWS_HOTKEYS if IS_WINDOWS else LINUX_HOTKEYS
