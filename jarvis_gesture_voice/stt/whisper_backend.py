"""faster-whisper backend: much better accuracy, noticeably heavier.

Whisper is not a streaming recogniser -- it transcribes whole utterances. So
this backend buffers audio, uses a simple energy-based endpointer to decide when
the speaker has stopped, and transcribes the segment in one go. That costs
latency compared with Vosk but handles free dictation far better.

Optional: install with `pip install faster-whisper`.
"""

from __future__ import annotations

import logging

import numpy as np

from . import Transcript

logger = logging.getLogger(__name__)

#: Below this RMS a block counts as silence.
SILENCE_RMS = 0.012
#: Silence needed to end an utterance.
SILENCE_TO_END_S = 0.6
#: Ignore blips shorter than this.
MIN_UTTERANCE_S = 0.35
#: Hard cap so a noisy room cannot buffer forever.
MAX_UTTERANCE_S = 15.0


class WhisperBackend:
    name = "whisper"

    def __init__(self, voice_config) -> None:
        from faster_whisper import WhisperModel

        self.sample_rate = voice_config.sample_rate
        self._model = WhisperModel(
            voice_config.whisper_model,
            device="cpu",
            compute_type=voice_config.whisper_compute_type,
        )
        self._buffer: list[np.ndarray] = []
        self._silence_s = 0.0
        self._speech_s = 0.0
        logger.info("faster-whisper ready (model=%s)", voice_config.whisper_model)

    def set_free_form(self, enabled: bool) -> None:
        """No-op: Whisper is always unconstrained."""

    def accept(self, pcm: bytes) -> Transcript | None:
        samples = np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768.0
        if samples.size == 0:
            return None

        duration = samples.size / self.sample_rate
        rms = float(np.sqrt(np.mean(samples**2)))

        if rms >= SILENCE_RMS:
            self._buffer.append(samples)
            self._speech_s += duration
            self._silence_s = 0.0
        elif self._buffer:
            # Keep trailing silence: cutting a word's tail hurts accuracy.
            self._buffer.append(samples)
            self._silence_s += duration

        ended = self._silence_s >= SILENCE_TO_END_S
        too_long = self._speech_s >= MAX_UTTERANCE_S
        if not (ended or too_long):
            return None
        return self._transcribe()

    def _transcribe(self) -> Transcript | None:
        if not self._buffer or self._speech_s < MIN_UTTERANCE_S:
            self._reset_buffer()
            return None

        audio = np.concatenate(self._buffer)
        self._reset_buffer()
        try:
            segments, _ = self._model.transcribe(
                audio, language="en", beam_size=1, vad_filter=True
            )
            text = " ".join(segment.text for segment in segments).strip()
        except Exception as exc:
            logger.warning("Whisper transcription failed: %s", exc)
            return None
        return Transcript(text=text, is_final=True) if text else None

    def _reset_buffer(self) -> None:
        self._buffer.clear()
        self._silence_s = 0.0
        self._speech_s = 0.0

    def flush(self) -> Transcript | None:
        return self._transcribe()

    def reset(self) -> None:
        self._reset_buffer()

    def close(self) -> None:
        self._model = None
