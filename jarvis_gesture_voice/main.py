"""Entry point: builds the engines, wires them together and owns shutdown.

Threading layout:

    main thread   Tk event loop (Tk must own the main thread)
    gesture       webcam capture + MediaPipe inference
    <mediapipe>   result callbacks, where gestures are classified
    voice         microphone + speech recognition
    executor      drains the action queue and drives the input backend
    tts           speaks queued messages

The engines never touch the OS directly; they only put actions on the
executor's queue, which keeps input injection on one thread and makes dry-run
mode a single substitution.
"""

from __future__ import annotations

import argparse
import logging
import signal
import sys
import threading

from .action_executor import ActionExecutor
from .backends import create_backend
from .config import AppConfig, DEFAULT_CONFIG_PATH, IS_LINUX
from .events import AssistantState
from .gesture_engine import GestureEngine
from .tts import TTSEngine
from .voice_engine import VoiceEngine

logger = logging.getLogger(__name__)


def _configure_logging(level: str) -> None:
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        format="%(asctime)s  %(levelname)-7s %(name)-22s %(message)s",
        datefmt="%H:%M:%S",
    )
    # These are noisy at DEBUG and rarely what we are debugging.
    for noisy in ("PIL", "matplotlib", "urllib3"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def _preflight(config: AppConfig) -> list[str]:
    """Warn about problems that would otherwise surface as silent no-ops."""
    warnings: list[str] = []

    if IS_LINUX:
        import os

        if os.environ.get("XDG_SESSION_TYPE") == "wayland":
            if not os.access("/dev/uinput", os.W_OK):
                warnings.append(
                    "No write access to /dev/uinput. On Wayland this is the only way "
                    "to control the mouse and keyboard.\n"
                    "  Fix: sudo ./tools/setup_linux.sh   (then log out and back in)"
                )

    from .config import GESTURE_MODEL_PATH, vosk_model_path

    if config.gesture.enabled and not GESTURE_MODEL_PATH.exists():
        warnings.append(
            f"Missing gesture model {GESTURE_MODEL_PATH.name}.\n"
            "  Fix: python -m jarvis_gesture_voice.tools.download_models"
        )
    if config.voice.enabled and config.voice.engine == "vosk":
        model_dir = vosk_model_path(config.voice)
        if not model_dir.exists():
            warnings.append(
                f"Missing Vosk model {model_dir.name}.\n"
                "  Fix: python -m jarvis_gesture_voice.tools.download_models"
            )
    return warnings


class Application:
    def __init__(self, config: AppConfig, headless: bool = False) -> None:
        self.config = config
        self.headless = headless
        self.state = AssistantState()
        self._shutdown = threading.Event()

        self.tts = TTSEngine(
            enabled=config.tts.enabled,
            rate=config.tts.rate,
            volume=config.tts.volume,
            voice=config.tts.voice,
        )
        self.backend = create_backend(
            dry_run=config.executor.dry_run,
            pointer_mode=config.executor.pointer_mode,
        )
        self.executor = ActionExecutor(
            config, self.state, self.backend, self.tts, on_status=self._on_status
        )

        self.gesture: GestureEngine | None = None
        self.voice: VoiceEngine | None = None
        self.gui = None

        if config.gesture.enabled:
            self.gesture = GestureEngine(
                config.gesture,
                self.state,
                emit=self.executor.submit,
                set_cursor=self.executor.set_cursor,
            )
        if config.voice.enabled:
            self.voice = VoiceEngine(
                config.voice,
                self.state,
                emit=self.executor.submit,
                # Lets the clap detector cross-check a visual clap against a
                # microphone transient.
                on_audio_peak=self.gesture.note_audio_peak if self.gesture else None,
            )

    def _on_status(self, message: str) -> None:
        if self.gui is not None:
            self.gui.set_status(message)

    def start(self) -> None:
        self.executor.start()
        if self.gesture is not None:
            self.gesture.start()
        if self.voice is not None:
            self.voice.start()
        logger.info("Jarvis ready. Double clap to start the assistant.")

    def run(self) -> int:
        self.start()
        if self.headless:
            return self._run_headless()
        return self._run_gui()

    def _run_gui(self) -> int:
        from .gui import JarvisGUI

        self.gui = JarvisGUI(
            self.config, self.state, self.executor, self.gesture, self.voice,
            on_quit=self.stop,
        )
        try:
            self.gui.mainloop()
        except KeyboardInterrupt:
            pass
        finally:
            self.stop()
        return 0

    def _run_headless(self) -> int:
        logger.info("Running headless. Ctrl+C to quit.")
        try:
            while not self._shutdown.wait(0.5):
                pass
        except KeyboardInterrupt:
            pass
        finally:
            self.stop()
        return 0

    def stop(self) -> None:
        if self._shutdown.is_set():
            return
        self._shutdown.set()
        logger.info("Shutting down...")

        for component in (self.gesture, self.voice, self.executor):
            if component is not None:
                try:
                    component.stop()
                except Exception as exc:
                    logger.debug("Error stopping %s: %s", component, exc)

        # Last, so nothing can still be holding a mouse button down.
        try:
            self.backend.close()
        except Exception:
            pass
        self.tts.shutdown()
        logger.info("Goodbye")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="jarvis",
        description="Local gesture and voice desktop assistant",
    )
    parser.add_argument(
        "--dry-run", action="store_true",
        help="recognise everything but control nothing (safe first run)",
    )
    parser.add_argument("--no-gui", action="store_true", help="run without the settings window")
    parser.add_argument("--no-voice", action="store_true", help="disable voice commands")
    parser.add_argument("--no-gesture", action="store_true", help="disable gesture tracking")
    parser.add_argument("--head", action="store_true", help="enable head-gesture tracking")
    parser.add_argument("--autostart", action="store_true",
                        help="start in the running state instead of waiting for a double clap")
    parser.add_argument("--config", default=str(DEFAULT_CONFIG_PATH), help="settings file path")
    parser.add_argument("--log-level", default=None,
                        choices=["DEBUG", "INFO", "WARNING", "ERROR"])
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    config = AppConfig.load(args.config)
    if args.dry_run:
        config.executor.dry_run = True
    if args.no_voice:
        config.voice.enabled = False
    if args.no_gesture:
        config.gesture.enabled = False
    if args.head:
        config.gesture.head.enabled = True
    if args.log_level:
        config.log_level = args.log_level

    _configure_logging(config.log_level)

    for warning in _preflight(config):
        logger.warning("%s", warning)

    if config.executor.dry_run:
        logger.warning("DRY RUN: actions will be logged, not performed")

    app = Application(config, headless=args.no_gui)

    # Ctrl+C must release the virtual devices; leaving a mouse button held
    # would make the desktop unusable.
    def handle_signal(signum, frame) -> None:
        logger.info("Received signal %s", signum)
        app.stop()
        sys.exit(0)

    signal.signal(signal.SIGINT, handle_signal)
    signal.signal(signal.SIGTERM, handle_signal)

    if args.autostart:
        app.state.start()
        app.tts.speak("Starting up, master.")

    return app.run()


if __name__ == "__main__":
    raise SystemExit(main())
