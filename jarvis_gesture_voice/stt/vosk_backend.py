"""Vosk speech recognition: offline, small and fast enough to sit alongside
the vision loop without stealing frames.

Two recognisers are kept alive at once. The default one is restricted to the
command vocabulary, which makes command recognition dramatically more reliable
-- Vosk will only ever return phrases built from words we gave it, so "close
this tab" cannot come back as "close this cab". That restriction makes free
dictation impossible, so `set_free_form(True)` switches to an unconstrained
recogniser for the duration of a "type ..." command and then switches back.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path

from ..config import vosk_model_path
from . import Transcript

logger = logging.getLogger(__name__)


class VoskBackend:
    name = "vosk"

    def __init__(self, voice_config, vocabulary: list[str]) -> None:
        from vosk import KaldiRecognizer, Model, SetLogLevel

        # Vosk is extremely chatty at default log level.
        SetLogLevel(-1)

        model_dir: Path = vosk_model_path(voice_config)
        if not model_dir.exists():
            raise FileNotFoundError(
                f"Vosk model not found at {model_dir}.\n"
                "Run: python -m jarvis_gesture_voice.tools.download_models"
            )

        self.sample_rate = voice_config.sample_rate
        self._model = Model(str(model_dir))
        self._free_form = False

        # Grammar must be a JSON list of phrases. "[unk]" lets Vosk report an
        # out-of-vocabulary word instead of forcing a wrong match onto it.
        self._grammar = json.dumps(sorted(set(vocabulary)) + ["[unk]"])
        self._use_grammar = voice_config.use_grammar

        self._constrained = (
            KaldiRecognizer(self._model, self.sample_rate, self._grammar)
            if self._use_grammar
            else KaldiRecognizer(self._model, self.sample_rate)
        )
        self._unconstrained = KaldiRecognizer(self._model, self.sample_rate)
        self._KaldiRecognizer = KaldiRecognizer
        logger.info(
            "Vosk ready (model=%s, grammar=%s)", model_dir.name, "on" if self._use_grammar else "off"
        )

    @property
    def _recognizer(self):
        return self._unconstrained if self._free_form else self._constrained

    def set_free_form(self, enabled: bool) -> None:
        if enabled == self._free_form:
            return
        self._free_form = enabled
        # Start the incoming recogniser clean so it does not finalise audio
        # that belonged to the previous mode.
        self._recognizer.Reset()
        logger.debug("Vosk switched to %s mode", "free-form" if enabled else "command")

    def accept(self, pcm: bytes) -> Transcript | None:
        recognizer = self._recognizer
        if recognizer.AcceptWaveform(pcm):
            text = json.loads(recognizer.Result()).get("text", "").strip()
            return Transcript(text=text, is_final=True) if text else None

        partial = json.loads(recognizer.PartialResult()).get("partial", "").strip()
        return Transcript(text=partial, is_final=False) if partial else None

    def flush(self) -> Transcript | None:
        text = json.loads(self._recognizer.FinalResult()).get("text", "").strip()
        return Transcript(text=text, is_final=True) if text else None

    def reset(self) -> None:
        self._recognizer.Reset()

    def close(self) -> None:
        self._constrained = None
        self._unconstrained = None
        self._model = None
