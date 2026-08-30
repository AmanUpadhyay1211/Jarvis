"""Microphone capture, speech recognition and command parsing.

Audio is captured with `sounddevice` and fed straight to the STT backend.
PyAudio (what `speech_recognition` needs for microphone input) is source-only
on PyPI and would need a compiler; sounddevice ships pure-Python wheels and is
already pulled in as a MediaPipe dependency.

The capture stream runs whenever the engine is started, even while the
assistant is stopped, because the clap detector uses it to confirm claps
against a microphone transient. Only recognition and command dispatch are gated
on the assistant's running state.
"""

from __future__ import annotations

import logging
import queue
import re
import threading
import time
from dataclasses import dataclass
from typing import Callable

import numpy as np

from .config import VoiceConfig
from .events import (
    Action,
    AssistantState,
    AssistantToggle,
    Click,
    CloseTab,
    CloseWindow,
    Hotkey,
    LaunchApp,
    MediaAction,
    MinimizeWindow,
    Scroll,
    ShowDesktop,
    SwitchTab,
    SwitchWindow,
    SwitchWorkspace,
    TypeText,
    VolumeAction,
)

logger = logging.getLogger(__name__)

#: Saying this begins free dictation; see `_maybe_enter_dictation`.
DICTATION_TRIGGERS = ("type", "dictate", "write")
DICTATION_STOP = ("stop typing", "stop dictation", "end typing", "done typing")


# ---------------------------------------------------------------------------
# Command parsing
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Rule:
    pattern: re.Pattern[str]
    build: Callable[[re.Match[str]], Action | None]


def _hotkey(*keys: str) -> Callable[[re.Match[str]], Action]:
    return lambda m: Hotkey(keys=keys, source="voice")


#: Spoken app names -> keys in the platform app table.
APP_ALIASES = {
    "chrome": "chrome",
    "google chrome": "chrome",
    "browser": "chrome",
    "brave": "brave",
    "firefox": "firefox",
    "vs code": "vscode",
    "vscode": "vscode",
    "visual studio code": "vscode",
    "code": "vscode",
    "editor": "vscode",
    "terminal": "terminal",
    "console": "terminal",
    "shell": "terminal",
    "files": "files",
    "file manager": "files",
    "calculator": "calculator",
    "text editor": "text editor",
    "settings": "settings",
    "spotify": "spotify",
}

KEY_ALIASES = {
    "enter": "enter",
    "return": "enter",
    "tab": "tab",
    "escape": "escape",
    "space": "space",
    # "backspace" as one token is not in the Vosk small model's lexicon, so the
    # grammar teaches the two-word form and both are accepted here.
    "backspace": "backspace",
    "back space": "backspace",
    "delete": "delete",
    "up": "up",
    "down": "down",
    "left": "left",
    "right": "right",
    "home": "home",
    "end": "end",
}


def _build_launch(match: re.Match[str]) -> Action | None:
    name = match.group("app").strip().lower()
    app = APP_ALIASES.get(name)
    if app is None:
        logger.info("Unknown app in voice command: %r", name)
        return None
    return LaunchApp(app=app, source="voice")


def _build_close(match: re.Match[str]) -> Action:
    target = (match.group("target") or "this").strip().lower()
    if target in ("this", "the", "current", "", "it"):
        return CloseTab(target="this", source="voice")
    return CloseTab(target=target, source="voice")


def _build_press(match: re.Match[str]) -> Action | None:
    key = KEY_ALIASES.get(match.group("key").strip().lower())
    return Hotkey(keys=(key,), source="voice") if key else None


#: Ordered: the first match wins, so more specific patterns come first
#: ("close this window" must be tried before the general "close ..." rule).
COMMAND_RULES: list[Rule] = [
    # -- assistant ------------------------------------------------------
    Rule(re.compile(r"\b(go to sleep|stop listening|shut down|goodbye)\b"),
         lambda m: AssistantToggle(source="voice")),

    # -- dictation ------------------------------------------------------
    Rule(re.compile(r"^(?:type|write|dictate)\s+(?P<text>.+)$"),
         lambda m: TypeText(text=m.group("text").strip(), source="voice")),

    # -- tabs and windows -----------------------------------------------
    Rule(re.compile(r"\bclose\s+(?:this\s+|the\s+|current\s+)?window\b"),
         lambda m: CloseWindow(source="voice")),
    Rule(re.compile(r"\bclose\s+(?P<target>.+?)\s*(?:tab)?$"), _build_close),
    Rule(re.compile(r"\b(?:switch|go)\s+to\s+(?P<target>.+?)\s*(?:tab)?$"),
         lambda m: SwitchTab(target=m.group("target").strip().lower(), source="voice")),
    Rule(re.compile(r"\bnew\s+tab\b"), _hotkey("ctrl", "t")),
    Rule(re.compile(r"\breopen\s+tab\b"), _hotkey("ctrl", "shift", "t")),
    Rule(re.compile(r"\bnew\s+window\b"), _hotkey("ctrl", "n")),
    Rule(re.compile(r"\bnext\s+tab\b"), _hotkey("ctrl", "tab")),
    Rule(re.compile(r"\b(?:previous|last)\s+tab\b"), _hotkey("ctrl", "shift", "tab")),
    Rule(re.compile(r"\brefresh\b|\breload\b"), _hotkey("ctrl", "r")),
    Rule(re.compile(r"\bgo\s+back\b|\bnavigate\s+back\b"), _hotkey("alt", "left")),
    Rule(re.compile(r"\bgo\s+forward\b"), _hotkey("alt", "right")),

    Rule(re.compile(r"\bminimi[sz]e\b"), lambda m: MinimizeWindow(source="voice")),
    Rule(re.compile(r"\bshow\s+desktop\b"), lambda m: ShowDesktop(source="voice")),
    Rule(re.compile(r"\bswitch\s+window\b|\balt\s+tab\b"),
         lambda m: SwitchWindow(source="voice")),
    Rule(re.compile(r"\b(?:next|right)\s+workspace\b"),
         lambda m: SwitchWorkspace(direction="right", source="voice")),
    Rule(re.compile(r"\b(?:previous|left)\s+workspace\b"),
         lambda m: SwitchWorkspace(direction="left", source="voice")),

    # -- apps ------------------------------------------------------------
    Rule(re.compile(r"\b(?:open|launch|start)\s+(?P<app>.+)$"), _build_launch),

    # -- editing ---------------------------------------------------------
    Rule(re.compile(r"\bselect\s+all\b"), _hotkey("ctrl", "a")),
    Rule(re.compile(r"\bcopy\b"), _hotkey("ctrl", "c")),
    Rule(re.compile(r"\bpaste\b"), _hotkey("ctrl", "v")),
    Rule(re.compile(r"\bcut\b"), _hotkey("ctrl", "x")),
    Rule(re.compile(r"\bundo\b"), _hotkey("ctrl", "z")),
    Rule(re.compile(r"\bredo\b"), _hotkey("ctrl", "shift", "z")),
    Rule(re.compile(r"\bsave\b"), _hotkey("ctrl", "s")),
    Rule(re.compile(r"\bfind\b|\bsearch\s+page\b"), _hotkey("ctrl", "f")),
    Rule(re.compile(r"\bpress\s+(?P<key>back space|\w+)\b"), _build_press),

    # -- mouse -----------------------------------------------------------
    Rule(re.compile(r"\bdouble\s+click\b"), lambda m: Click(button="double", source="voice")),
    Rule(re.compile(r"\bright\s+click\b"), lambda m: Click(button="right", source="voice")),
    Rule(re.compile(r"\bclick\b"), lambda m: Click(button="left", source="voice")),

    # -- scrolling -------------------------------------------------------
    Rule(re.compile(r"\bscroll\s+(?P<dir>up|down)\b"),
         lambda m: Scroll(amount=4 if m.group("dir") == "up" else -4, source="voice")),
    Rule(re.compile(r"\bpage\s+up\b"), _hotkey("page_up")),
    Rule(re.compile(r"\bpage\s+down\b"), _hotkey("page_down")),
    Rule(re.compile(r"\bscroll\s+to\s+top\b"), _hotkey("ctrl", "home")),
    Rule(re.compile(r"\bscroll\s+to\s+bottom\b"), _hotkey("ctrl", "end")),

    # -- media and volume -------------------------------------------------
    # "play" and "pause" are checked after "playback" style phrases above.
    Rule(re.compile(r"\b(?:play|pause|resume)\b"),
         lambda m: MediaAction(action="playpause", source="voice")),
    Rule(re.compile(r"\b(?:next|skip)\s*(?:track|song)?\b"),
         lambda m: MediaAction(action="next", source="voice")),
    Rule(re.compile(r"\b(?:previous|back)\s*(?:track|song)\b"),
         lambda m: MediaAction(action="prev", source="voice")),
    Rule(re.compile(r"\bvolume\s+up\b|\blouder\b"),
         lambda m: VolumeAction(action="up", source="voice")),
    Rule(re.compile(r"\bvolume\s+down\b|\bquieter\b"),
         lambda m: VolumeAction(action="down", source="voice")),
    Rule(re.compile(r"\bmute\b|\bunmute\b"),
         lambda m: VolumeAction(action="mute", source="voice")),
]


def parse_command(text: str) -> Action | None:
    """Turn a transcript into an action, or None if nothing matched.

    Rule-based on purpose: predictable, instant, and offline. The signature is
    the seam for a smarter parser later -- swapping in an LLM means replacing
    this function and nothing else.
    """
    cleaned = re.sub(r"[^\w\s]", " ", text.lower()).strip()
    cleaned = re.sub(r"\s+", " ", cleaned)
    if not cleaned:
        return None

    for rule in COMMAND_RULES:
        match = rule.pattern.search(cleaned)
        if match is None:
            continue
        action = rule.build(match)
        if action is not None:
            logger.info("Voice command %r -> %s", text, type(action).__name__)
            return action
    logger.debug("Unrecognised voice command: %r", text)
    return None


#: Spoken forms of app names, used to build the grammar. Kept separate from
#: APP_ALIASES because that maps *recognised text* to an app and includes
#: written-only spellings like "vscode", which no speech model has in its
#: lexicon.
SPOKEN_APP_NAMES = (
    "chrome", "google chrome", "brave", "firefox", "browser",
    "vs code", "visual studio code", "code", "editor", "text editor",
    "terminal", "console", "shell", "files", "file manager",
    "calculator", "settings", "spotify",
)

#: Site names for tab targeting. Extend freely -- but only with words a general
#: English model can recognise.
SPOKEN_SITE_NAMES = (
    "linkedin", "gmail", "youtube", "github", "twitter", "reddit", "slack",
    "google", "docs", "mail", "calendar",
)


def command_vocabulary() -> list[str]:
    """Every word the grammar-constrained recogniser is allowed to return.

    Restricting Vosk to this set makes command recognition far more reliable,
    at the cost of free dictation -- which is why dictation temporarily
    switches to an unconstrained recogniser.

    Only real spoken words belong here. Vosk silently drops anything missing
    from the model's lexicon, so a compound token like "backspace" or "vscode"
    would disappear along with every command that needs it -- hence the
    two-word spoken forms below.
    """
    phrases = [
        "go to sleep", "stop listening", "shut down", "goodbye",
        "close this tab", "close this window", "close tab", "close window",
        "new tab", "new window", "reopen tab", "next tab", "previous tab",
        "refresh", "reload", "go back", "go forward",
        "minimize", "minimise", "show desktop", "switch window",
        "next workspace", "previous workspace", "left workspace", "right workspace",
        "select all", "copy", "paste", "cut", "undo", "redo", "save", "find",
        "press enter", "press tab", "press escape", "press space",
        "press back space", "press delete", "press up", "press down",
        "press left", "press right", "press home", "press end",
        "click", "double click", "right click",
        "scroll up", "scroll down", "page up", "page down",
        "scroll to top", "scroll to bottom",
        "play", "pause", "resume", "next track", "previous track", "skip",
        "volume up", "volume down", "louder", "quieter", "mute",
        "type", "write", "dictate", "stop typing",
        "switch to", "open", "launch", "start",
    ]
    phrases.extend(f"open {name}" for name in SPOKEN_APP_NAMES)
    phrases.extend(f"close {name}" for name in SPOKEN_SITE_NAMES)
    phrases.extend(f"switch to {name}" for name in SPOKEN_SITE_NAMES)

    words: set[str] = set()
    for phrase in phrases:
        words.update(phrase.split())
    return sorted(words)


# ---------------------------------------------------------------------------
# Engine
# ---------------------------------------------------------------------------


@dataclass
class VoiceDebugInfo:
    last_transcript: str = ""
    last_partial: str = ""
    last_command: str = ""
    dictating: bool = False
    listening: bool = False
    error: str = ""


class VoiceEngine:
    def __init__(
        self,
        config: VoiceConfig,
        state: AssistantState,
        emit: Callable[[Action], None],
        on_audio_peak: Callable[[float], None] | None = None,
    ) -> None:
        self.config = config
        self.state = state
        self._emit_action = emit
        self._on_audio_peak = on_audio_peak

        self.debug = VoiceDebugInfo()
        self._stop = threading.Event()
        self._audio: queue.Queue[bytes] = queue.Queue(maxsize=64)
        self._thread: threading.Thread | None = None
        self._stream = None
        self._backend = None

        self._dictating = False
        self._last_wake = 0.0
        #: Peak level of the most recent block, shown in the GUI as a meter.
        self.input_level = 0.0

    # -- lifecycle ----------------------------------------------------------

    def start(self) -> None:
        if self._thread is not None:
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="voice", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=3.0)
            self._thread = None

    # -- audio --------------------------------------------------------------

    def _audio_callback(self, indata, frames, time_info, status) -> None:
        """PortAudio thread: do as little as possible here."""
        if status:
            logger.debug("Audio status: %s", status)

        data = bytes(indata)
        samples = np.frombuffer(data, dtype=np.int16)
        if samples.size:
            peak = float(np.max(np.abs(samples))) / 32768.0
            self.input_level = peak
            # A clap is a sharp broadband transient. Reporting it lets the
            # gesture engine confirm a visual clap against what it heard, which
            # removes most false positives.
            if peak > 0.28 and self._on_audio_peak is not None:
                self._on_audio_peak(time.monotonic())

        try:
            self._audio.put_nowait(data)
        except queue.Full:
            # Drop rather than block: stalling this callback causes audio
            # glitches across the whole system.
            pass

    def _run(self) -> None:
        import sounddevice as sd

        from .stt import create_backend

        self._backend = create_backend(self.config, command_vocabulary())
        if self._backend is None:
            self.debug.error = "No speech recognition backend available"
            logger.error(self.debug.error)
            return

        block_frames = int(self.config.sample_rate * self.config.block_ms / 1000)
        try:
            self._stream = sd.RawInputStream(
                samplerate=self.config.sample_rate,
                blocksize=block_frames,
                device=self.config.input_device,
                dtype="int16",
                channels=1,
                callback=self._audio_callback,
            )
            self._stream.start()
        except Exception as exc:
            self.debug.error = f"Could not open the microphone: {exc}"
            logger.error(self.debug.error)
            return

        self.debug.listening = True
        logger.info("Voice engine running (%s)", self._backend.name)

        try:
            while not self._stop.is_set():
                try:
                    pcm = self._audio.get(timeout=0.2)
                except queue.Empty:
                    continue
                try:
                    self._consume(pcm)
                except Exception as exc:
                    logger.exception("Voice processing failed: %s", exc)
        finally:
            self._shutdown()

    def _shutdown(self) -> None:
        self.debug.listening = False
        if self._stream is not None:
            try:
                self._stream.stop()
                self._stream.close()
            except Exception:
                pass
            self._stream = None
        if self._backend is not None:
            self._backend.close()
            self._backend = None
        logger.info("Voice engine stopped")

    # -- recognition --------------------------------------------------------

    def _consume(self, pcm: bytes) -> None:
        transcript = self._backend.accept(pcm)
        if transcript is None:
            return

        if not transcript.is_final:
            self.debug.last_partial = transcript.text
            self._maybe_enter_dictation(transcript.text)
            return

        self.debug.last_partial = ""
        text = transcript.text.strip()
        if not text:
            return
        self.debug.last_transcript = text
        logger.debug("Transcript: %r", text)

        # Recognition keeps running while stopped (the stream feeds clap
        # confirmation), but commands are only acted on when running.
        if not self.state.accepts_actions:
            return

        if self._dictating:
            self._handle_dictation(text)
            return

        if not self._passes_wake_word(text):
            return

        action = parse_command(text)
        if action is None:
            return
        self.debug.last_command = text
        self._emit_action(action)

    def _passes_wake_word(self, text: str) -> bool:
        """Optional 'jarvis ...' prefix, with a short follow-up window."""
        if not self.config.require_wake_word:
            return True
        wake = self.config.wake_word.lower()
        now = time.monotonic()
        if wake in text.lower():
            self._last_wake = now
            return True
        return now - self._last_wake <= self.config.wake_word_timeout_s

    def _maybe_enter_dictation(self, partial: str) -> None:
        """Switch to free-form recognition as soon as "type" is heard.

        The grammar-constrained recogniser can only return words from the
        command vocabulary, so dictated text would come back mangled. Acting on
        the *partial* result lets us swap recognisers while the user is still
        speaking: the trigger word is consumed with the old recogniser and
        everything after it is captured unconstrained.
        """
        if self._dictating or not self.config.use_grammar:
            return
        if not self.state.accepts_actions:
            return
        words = partial.strip().split()
        if words and words[-1] in DICTATION_TRIGGERS:
            self._dictating = True
            self.debug.dictating = True
            self._backend.set_free_form(True)
            logger.info("Dictation mode on")

    def _handle_dictation(self, text: str) -> None:
        lowered = text.lower().strip()
        if any(phrase in lowered for phrase in DICTATION_STOP):
            self._exit_dictation()
            return
        # Strip a leading trigger word left over from a single-utterance
        # "type hello world".
        for trigger in DICTATION_TRIGGERS:
            if lowered.startswith(trigger + " "):
                text = text[len(trigger) + 1 :]
                break
        text = text.strip()
        if text:
            self.debug.last_command = f"type: {text}"
            self._emit_action(TypeText(text=text, source="voice-dictation"))
        self._exit_dictation()

    def _exit_dictation(self) -> None:
        self._dictating = False
        self.debug.dictating = False
        if self._backend is not None:
            self._backend.set_free_form(False)
        logger.info("Dictation mode off")


# ---------------------------------------------------------------------------
# Standalone listener: verification stage 5
# ---------------------------------------------------------------------------


def _listen_main() -> int:
    """Print transcripts and parsed intents without executing anything."""
    import argparse

    parser = argparse.ArgumentParser(description="Voice engine listener (no OS control)")
    # --listen is the explicit spelling of the default action, so the documented
    # command reads clearly and passing it is never an error.
    parser.add_argument("--listen", action="store_true",
                        help="listen and print transcripts (default)")
    parser.add_argument("--engine", choices=["vosk", "whisper"], help="override the STT engine")
    parser.add_argument("--no-grammar", action="store_true",
                        help="disable vocabulary restriction")
    parser.add_argument("--list-devices", action="store_true", help="list input devices and exit")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)-7s %(message)s")

    if args.list_devices:
        import sounddevice as sd

        print(sd.query_devices())
        return 0

    from .config import AppConfig

    config = AppConfig.load()
    if args.engine:
        config.voice.engine = args.engine
    if args.no_grammar:
        config.voice.use_grammar = False

    state = AssistantState()
    state.start()

    def show(action: Action) -> None:
        print(f"  ACTION  {action}")

    engine = VoiceEngine(config.voice, state, show)
    engine.start()
    print("Listening. Speak a command; Ctrl+C to quit.\n")

    last_shown = ""
    try:
        while True:
            time.sleep(0.15)
            if engine.debug.error:
                print(f"ERROR: {engine.debug.error}")
                break
            if engine.debug.last_transcript != last_shown:
                last_shown = engine.debug.last_transcript
                print(f"  HEARD   {last_shown!r}")
    except KeyboardInterrupt:
        pass
    finally:
        engine.stop()
    return 0


if __name__ == "__main__":
    raise SystemExit(_listen_main())
