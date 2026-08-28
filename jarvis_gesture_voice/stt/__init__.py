"""Speech-to-text backends.

Everything speaks the `STTBackend` protocol, so swapping Vosk for
faster-whisper (or a cloud service later) touches nothing outside this package.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Protocol, runtime_checkable

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class Transcript:
    text: str
    is_final: bool


@runtime_checkable
class STTBackend(Protocol):
    """Streaming recogniser fed 16 kHz mono int16 PCM."""

    name: str

    def accept(self, pcm: bytes) -> Transcript | None:
        """Feed audio. Returns a transcript when one is ready, else None."""

    def flush(self) -> Transcript | None:
        """Force-finalise whatever is buffered."""

    def set_free_form(self, enabled: bool) -> None:
        """Lift or restore vocabulary restriction (used during dictation)."""

    def reset(self) -> None: ...

    def close(self) -> None: ...


def create_backend(voice_config, vocabulary: list[str]) -> STTBackend | None:
    """Build the configured backend, or None if it cannot be initialised."""
    engine = (voice_config.engine or "vosk").lower()

    if engine == "whisper":
        from .whisper_backend import WhisperBackend

        try:
            return WhisperBackend(voice_config)
        except Exception as exc:
            logger.error("faster-whisper unavailable (%s); falling back to Vosk", exc)
            engine = "vosk"

    from .vosk_backend import VoskBackend

    try:
        return VoskBackend(voice_config, vocabulary)
    except Exception as exc:
        logger.error("Could not initialise Vosk: %s", exc)
        return None


__all__ = ["STTBackend", "Transcript", "create_backend"]
