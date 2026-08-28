"""Text to speech for greetings, farewells and spoken feedback.

Speech is queued and spoken on a daemon thread, so a slow synthesiser can never
stall the vision loop.

On Linux this shells out to the `espeak-ng` CLI rather than using pyttsx3.
pyttsx3's espeak driver dlopens `libespeak.so.1`, and Fedora ships only
`libespeak-ng.so.1` -- there is no compatibility symlink, so the driver fails to
load. The CLI is always present with the espeak-ng package and needs no shim.
"""

from __future__ import annotations

import logging
import platform
import queue
import shutil
import subprocess
import threading

logger = logging.getLogger(__name__)

IS_WINDOWS = platform.system() == "Windows"


class TTSEngine:
    """Queue-backed speech. `speak()` never blocks the caller."""

    def __init__(self, enabled: bool = True, rate: int = 165, volume: float = 0.9,
                 voice: str = "en-us") -> None:
        self.enabled = enabled
        self.rate = rate
        self.volume = volume
        self.voice = voice

        self._queue: queue.Queue[str | None] = queue.Queue()
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._speaker = self._select_speaker()

        if self._speaker is None:
            logger.warning("No TTS engine available; messages will be logged only")
        else:
            self._thread = threading.Thread(target=self._run, name="tts", daemon=True)
            self._thread.start()

    def _select_speaker(self):
        if IS_WINDOWS:
            try:
                import pyttsx3  # noqa: F401

                return self._speak_pyttsx3
            except ImportError:
                logger.warning("pyttsx3 not installed")
                return None
        if shutil.which("espeak-ng"):
            return self._speak_espeak
        if shutil.which("spd-say"):
            return self._speak_spd
        return None

    # -- backends -----------------------------------------------------------

    def _speak_espeak(self, text: str) -> None:
        subprocess.run(
            [
                "espeak-ng",
                "-s", str(self.rate),
                "-a", str(int(self.volume * 200)),
                "-v", self.voice,
                text,
            ],
            check=False,
            timeout=30,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

    def _speak_spd(self, text: str) -> None:
        subprocess.run(["spd-say", "--wait", text], check=False, timeout=30)

    def _speak_pyttsx3(self, text: str) -> None:
        import pyttsx3

        # A fresh engine per utterance: pyttsx3's SAPI driver is not safe to
        # reuse across threads and deadlocks if runAndWait() overlaps.
        engine = pyttsx3.init()
        engine.setProperty("rate", self.rate)
        engine.setProperty("volume", self.volume)
        engine.say(text)
        engine.runAndWait()
        engine.stop()

    # -- public API ---------------------------------------------------------

    def speak(self, text: str) -> None:
        if not text:
            return
        logger.info("[speak] %s", text)
        if not self.enabled or self._speaker is None:
            return
        self._queue.put(text)

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                text = self._queue.get(timeout=0.25)
            except queue.Empty:
                continue
            if text is None:
                break
            try:
                self._speaker(text)
            except Exception as exc:
                logger.warning("TTS failed for %r: %s", text, exc)

    def shutdown(self) -> None:
        self._stop.set()
        self._queue.put(None)
        if self._thread is not None:
            self._thread.join(timeout=2.0)
