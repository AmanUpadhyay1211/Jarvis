"""Settings and debug window.

Tk must own the main thread, so this runs there and the engines run as workers
-- the inverse of putting the GUI on a background thread. Shared state is read
by polling with `after()`, which avoids cross-thread widget access entirely.

The camera preview is drawn into this window as a `CTkImage` rather than via
`cv2.imshow`. OpenCV's HighGUI is not thread-safe and would open a second
window through XWayland; rendering here keeps everything in one toolkit and one
native window.
"""

from __future__ import annotations

import logging
import platform
import queue
import tkinter as tk
from typing import Callable

import customtkinter as ctk
from PIL import Image

from .action_executor import ActionExecutor
from .config import AppConfig
from .events import AssistantState
from .gesture_engine import GestureEngine
from .voice_engine import VoiceEngine

logger = logging.getLogger(__name__)

REFRESH_MS = 60
PREVIEW_WIDTH = 420

ACCENT_RUNNING = "#2fa572"
ACCENT_STOPPED = "#b04a4a"
ACCENT_PAUSED = "#b08a3a"


class JarvisGUI(ctk.CTk):
    def __init__(
        self,
        config: AppConfig,
        state: AssistantState,
        executor: ActionExecutor,
        gesture: GestureEngine | None,
        voice: VoiceEngine | None,
        on_quit: Callable[[], None],
    ) -> None:
        super().__init__()
        self.config_obj = config
        self.state = state
        self.executor = executor
        self.gesture = gesture
        self.voice = voice
        self._on_quit = on_quit

        self._status_text = "Ready. Double clap to start."
        self._preview_image: ctk.CTkImage | None = None
        # Tk variables are garbage collected if only the widget references
        # them, which silently breaks the switch. Keep our own references.
        self._variables: list[tk.Variable] = []
        # The executor calls set_status() from its own thread. Tk is not
        # thread-safe, so messages are queued here and drained by _refresh().
        self._messages: queue.Queue[str] = queue.Queue()

        ctk.set_appearance_mode("dark")
        ctk.set_default_color_theme("blue")

        self.title("Jarvis - gesture and voice control")
        self.geometry("760x820")
        self.minsize(680, 640)
        self.protocol("WM_DELETE_WINDOW", self._quit)

        self._build_header()
        self._build_tabs()
        self.after(REFRESH_MS, self._refresh)

    # -- header -------------------------------------------------------------

    def _build_header(self) -> None:
        header = ctk.CTkFrame(self, corner_radius=0)
        header.pack(fill="x", padx=0, pady=0)

        self.state_label = ctk.CTkLabel(
            header, text="STOPPED", font=ctk.CTkFont(size=22, weight="bold")
        )
        self.state_label.pack(side="left", padx=(16, 12), pady=14)

        self.status_label = ctk.CTkLabel(header, text=self._status_text, anchor="w")
        self.status_label.pack(side="left", fill="x", expand=True)

        # Always reachable: the app can take over the pointer, so there has to
        # be a way to stop it that does not require gestures to be working.
        self.stop_button = ctk.CTkButton(
            header, text="STOP", width=90, fg_color=ACCENT_STOPPED,
            hover_color="#8f3a3a", command=self._panic_stop,
        )
        self.stop_button.pack(side="right", padx=(6, 8), pady=12)

        self.toggle_button = ctk.CTkButton(
            header, text="Start", width=90, command=self._toggle
        )
        self.toggle_button.pack(side="right", padx=4, pady=12)

    # -- tabs ---------------------------------------------------------------

    def _build_tabs(self) -> None:
        self.tabs = ctk.CTkTabview(self)
        self.tabs.pack(fill="both", expand=True, padx=12, pady=12)
        for name in ("Debug", "Gestures", "Voice", "General"):
            self.tabs.add(name)
        self.tabs.set("Debug")

        self._build_debug_tab(self.tabs.tab("Debug"))
        self._build_gesture_tab(self.tabs.tab("Gestures"))
        self._build_voice_tab(self.tabs.tab("Voice"))
        self._build_general_tab(self.tabs.tab("General"))

    def _build_debug_tab(self, parent) -> None:
        self.preview_label = ctk.CTkLabel(parent, text="Camera preview not available")
        self.preview_label.pack(pady=(8, 6))

        stats = ctk.CTkFrame(parent)
        stats.pack(fill="x", padx=8, pady=6)

        self.fps_label = ctk.CTkLabel(stats, text="FPS: -", anchor="w")
        self.fps_label.grid(row=0, column=0, sticky="w", padx=10, pady=4)
        self.hands_label = ctk.CTkLabel(stats, text="Hands: 0", anchor="w")
        self.hands_label.grid(row=0, column=1, sticky="w", padx=10, pady=4)
        self.backend_label = ctk.CTkLabel(
            stats, text=f"Input: {self.executor.debug.backend}", anchor="w"
        )
        self.backend_label.grid(row=0, column=2, sticky="w", padx=10, pady=4)

        self.gesture_label = ctk.CTkLabel(stats, text="Gesture: -", anchor="w")
        self.gesture_label.grid(row=1, column=0, columnspan=2, sticky="w", padx=10, pady=4)
        self.action_label = ctk.CTkLabel(stats, text="Action: -", anchor="w")
        self.action_label.grid(row=1, column=2, sticky="w", padx=10, pady=4)

        self.transcript_label = ctk.CTkLabel(stats, text="Heard: -", anchor="w")
        self.transcript_label.grid(row=2, column=0, columnspan=3, sticky="w", padx=10, pady=4)

        level_row = ctk.CTkFrame(parent, fg_color="transparent")
        level_row.pack(fill="x", padx=8, pady=(0, 6))
        ctk.CTkLabel(level_row, text="Mic level", width=70, anchor="w").pack(side="left")
        self.level_bar = ctk.CTkProgressBar(level_row)
        self.level_bar.set(0)
        self.level_bar.pack(side="left", fill="x", expand=True, padx=8)

        self.log_box = ctk.CTkTextbox(parent, height=140, wrap="word")
        self.log_box.pack(fill="both", expand=True, padx=8, pady=(4, 8))
        self.log_box.insert("end", "Double clap in front of the camera to start.\n")
        self.log_box.configure(state="disabled")

    def _build_gesture_tab(self, parent) -> None:
        scroll = ctk.CTkScrollableFrame(parent)
        scroll.pack(fill="both", expand=True)
        gesture = self.config_obj.gesture

        self._switch(scroll, "Gesture tracking", gesture, "enabled")
        self._switch(scroll, "Cursor control", gesture.cursor, "enabled")
        self._switch(scroll, "Pinch to click", gesture.click, "enabled")
        self._switch(scroll, "Two-finger scroll", gesture.scroll, "enabled")
        self._switch(scroll, "Swipes", gesture.swipe, "enabled")
        self._switch(scroll, "Double clap (start/stop)", gesture.clap, "enabled")
        self._switch(scroll, "Two-hand gestures", gesture.two_hand, "enabled")
        self._switch(
            scroll, "Head gestures (needs restart, costs FPS)", gesture.head, "enabled"
        )

        self._section(scroll, "Cursor")
        self._slider(scroll, "Active region (X)", gesture.cursor, "active_region_x", 0.3, 1.0)
        self._slider(scroll, "Active region (Y)", gesture.cursor, "active_region_y", 0.3, 1.0)
        self._slider(
            scroll, "Smoothing (lower = steadier)", gesture.cursor, "min_cutoff", 0.2, 5.0
        )
        self._slider(
            scroll, "Speed response (higher = less lag)", gesture.cursor, "beta", 0.0, 0.2
        )

        self._section(scroll, "Pinch")
        self._slider(scroll, "Close threshold", gesture.click, "pinch_close", 0.15, 0.8)
        self._slider(scroll, "Open threshold", gesture.click, "pinch_open", 0.2, 1.2)
        self._slider(scroll, "Drag hold (ms)", gesture.click, "drag_hold_ms", 120, 1200, True)
        self._slider(
            scroll, "Double-pinch window (ms)", gesture.click, "double_pinch_ms", 150, 900, True
        )

        self._section(scroll, "Scroll and swipe")
        self._slider(
            scroll, "Scroll sensitivity", gesture.scroll, "units_per_notch", 0.008, 0.08
        )
        self._slider(scroll, "Swipe distance", gesture.swipe, "min_distance", 0.08, 0.6)

        self._section(scroll, "Double clap")
        self._slider(scroll, "Close distance", gesture.clap, "close_distance", 0.4, 2.5)
        self._slider(scroll, "Min closing speed", gesture.clap, "min_closing_speed", 0.5, 6.0)
        self._slider(scroll, "Max gap (ms)", gesture.clap, "max_gap_ms", 300, 1200, True)
        self._switch(
            scroll, "Confirm claps with the microphone", gesture.clap, "require_audio_confirm"
        )

    def _build_voice_tab(self, parent) -> None:
        scroll = ctk.CTkScrollableFrame(parent)
        scroll.pack(fill="both", expand=True)
        voice = self.config_obj.voice

        self._switch(scroll, "Voice commands", voice, "enabled")
        self._switch(scroll, "Restrict to command vocabulary", voice, "use_grammar")
        self._switch(scroll, "Require wake word", voice, "require_wake_word")

        self._section(scroll, "Engine (applies after restart)")
        engine_row = ctk.CTkFrame(scroll, fg_color="transparent")
        engine_row.pack(fill="x", padx=8, pady=4)
        ctk.CTkLabel(engine_row, text="STT engine", width=200, anchor="w").pack(side="left")
        self.engine_menu = ctk.CTkOptionMenu(
            engine_row, values=["vosk", "whisper"], command=self._set_engine
        )
        self.engine_menu.set(voice.engine)
        self.engine_menu.pack(side="left", padx=8)

        self._section(scroll, "Text to speech")
        self._switch(scroll, "Speak greetings and feedback", self.config_obj.tts, "enabled")
        self._slider(scroll, "Speech rate", self.config_obj.tts, "rate", 90, 260, True)

        self._section(scroll, "Recognised commands")
        commands = ctk.CTkTextbox(scroll, height=260, wrap="word")
        commands.pack(fill="both", expand=True, padx=8, pady=6)
        commands.insert("end", COMMAND_HELP)
        commands.configure(state="disabled")

    def _build_general_tab(self, parent) -> None:
        scroll = ctk.CTkScrollableFrame(parent)
        scroll.pack(fill="both", expand=True)

        self._section(scroll, "Browser integration")
        ctk.CTkLabel(
            scroll,
            text=(
                "Targeting a named tab ('close LinkedIn') needs Chrome's remote\n"
                "debugging port. Start the browser from Jarvis, or launch it with\n"
                f"--remote-debugging-port={self.config_obj.browser.cdp_port}"
            ),
            justify="left",
            anchor="w",
        ).pack(fill="x", padx=12, pady=(0, 8))
        self._switch(scroll, "Use Chrome DevTools Protocol", self.config_obj.browser, "cdp_enabled")
        self._switch(
            scroll, "Add the debug flag when launching",
            self.config_obj.browser, "launch_with_debug_port",
        )
        self.cdp_status = ctk.CTkLabel(scroll, text="CDP: checking...", anchor="w")
        self.cdp_status.pack(fill="x", padx=12, pady=4)

        self._section(scroll, "Safety")
        self._switch(
            scroll, "Dry run (log actions, control nothing)",
            self.config_obj.executor, "dry_run",
        )
        ctk.CTkLabel(
            scroll,
            text="Dry run applies at startup; restart after changing it.",
            anchor="w",
            text_color="gray60",
        ).pack(fill="x", padx=12, pady=(0, 8))

        self._section(scroll, "System")
        info = (
            f"Platform: {platform.system()} {platform.release()}\n"
            f"Session: {_session_type()}\n"
            f"Input backend: {self.executor.debug.backend}"
        )
        ctk.CTkLabel(scroll, text=info, justify="left", anchor="w").pack(
            fill="x", padx=12, pady=4
        )

        buttons = ctk.CTkFrame(scroll, fg_color="transparent")
        buttons.pack(fill="x", padx=8, pady=16)
        ctk.CTkButton(buttons, text="Save settings", command=self._save).pack(side="left", padx=4)
        ctk.CTkButton(
            buttons, text="Reload settings", command=self._reload, fg_color="gray30"
        ).pack(side="left", padx=4)
        ctk.CTkButton(
            buttons, text="Quit", command=self._quit, fg_color=ACCENT_STOPPED
        ).pack(side="right", padx=4)

    # -- widget helpers -----------------------------------------------------

    def _section(self, parent, title: str) -> None:
        ctk.CTkLabel(
            parent, text=title, font=ctk.CTkFont(size=13, weight="bold"), anchor="w"
        ).pack(fill="x", padx=12, pady=(14, 2))

    def _switch(self, parent, label: str, target, attribute: str) -> None:
        variable = tk.BooleanVar(value=bool(getattr(target, attribute)))
        self._variables.append(variable)

        def apply() -> None:
            setattr(target, attribute, variable.get())

        row = ctk.CTkSwitch(parent, text=label, variable=variable, command=apply)
        row.pack(fill="x", padx=12, pady=4)

    def _slider(
        self, parent, label: str, target, attribute: str,
        low: float, high: float, integer: bool = False,
    ) -> None:
        row = ctk.CTkFrame(parent, fg_color="transparent")
        row.pack(fill="x", padx=12, pady=3)

        caption = ctk.CTkLabel(row, text=label, width=210, anchor="w")
        caption.pack(side="left")
        value_label = ctk.CTkLabel(row, text="", width=64, anchor="e")
        value_label.pack(side="right")

        def apply(value: float) -> None:
            converted = int(round(value)) if integer else round(float(value), 4)
            setattr(target, attribute, converted)
            value_label.configure(text=str(converted))

        slider = ctk.CTkSlider(row, from_=low, to=high, command=apply)
        slider.set(float(getattr(target, attribute)))
        slider.pack(side="left", fill="x", expand=True, padx=8)
        apply(float(getattr(target, attribute)))

    # -- actions ------------------------------------------------------------

    def _toggle(self) -> None:
        from .events import AssistantToggle

        self.executor.submit(AssistantToggle(source="gui"))

    def _panic_stop(self) -> None:
        """Immediate stop that does not go through the action queue."""
        if self.state.is_running:
            self.state.stop()
            self.log("Stopped from the GUI")
        try:
            self.executor.backend.mouse_up("left")
        except Exception:
            pass

    def _set_engine(self, value: str) -> None:
        self.config_obj.voice.engine = value
        self.log(f"STT engine set to {value}; restart to apply")

    def _save(self) -> None:
        self.config_obj.save()
        self.log("Settings saved")

    def _reload(self) -> None:
        fresh = AppConfig.load()
        self.config_obj.__dict__.update(fresh.__dict__)
        self.log("Settings reloaded; restart to apply engine changes")

    def _quit(self) -> None:
        try:
            self._on_quit()
        finally:
            self.destroy()

    def log(self, message: str) -> None:
        self.log_box.configure(state="normal")
        self.log_box.insert("end", message + "\n")
        self.log_box.see("end")
        self.log_box.configure(state="disabled")

    def set_status(self, message: str) -> None:
        """Called by the executor thread.

        Only touches a queue -- widget updates happen on the Tk thread in
        `_refresh`, because Tk cannot safely be driven from another thread.
        """
        self._status_text = message
        self._messages.put(message)

    # -- polling ------------------------------------------------------------

    def _refresh(self) -> None:
        try:
            self._drain_messages()
            self._refresh_state()
            self._refresh_stats()
            self._refresh_preview()
            # Probing CDP opens a socket, so keep it well away from the
            # per-frame refresh rate.
            self._cdp_ticks = getattr(self, "_cdp_ticks", 0) + 1
            if self._cdp_ticks % int(3000 / REFRESH_MS) == 0:
                self.refresh_cdp_status()
        except Exception as exc:
            logger.debug("GUI refresh failed: %s", exc)
        self.after(REFRESH_MS, self._refresh)

    def _drain_messages(self) -> None:
        """Move queued status messages into the log on the Tk thread."""
        for _ in range(20):
            try:
                self.log(self._messages.get_nowait())
            except queue.Empty:
                return

    def _refresh_state(self) -> None:
        if self.state.is_paused:
            text, colour, button = "PAUSED", ACCENT_PAUSED, "Resume"
        elif self.state.is_running:
            text, colour, button = "RUNNING", ACCENT_RUNNING, "Stop"
        else:
            text, colour, button = "STOPPED", ACCENT_STOPPED, "Start"
        self.state_label.configure(text=text, text_color=colour)
        self.toggle_button.configure(text=button)
        self.status_label.configure(text=self._status_text)

    def _refresh_stats(self) -> None:
        if self.gesture is not None:
            debug = self.gesture.debug
            self.fps_label.configure(text=f"FPS: {debug.fps:4.1f}")
            self.hands_label.configure(text=f"Hands: {debug.hands_detected}")
            self.gesture_label.configure(text=f"Gesture: {debug.last_gesture or '-'}")
            if debug.error:
                self.status_label.configure(text=debug.error)

        executor = self.executor.debug
        self.action_label.configure(text=f"Action: {executor.last_action or '-'}")

        if self.voice is not None:
            voice = self.voice.debug
            shown = voice.last_transcript or voice.last_partial or "-"
            suffix = "  [dictating]" if voice.dictating else ""
            self.transcript_label.configure(text=f"Heard: {shown}{suffix}")
            self.level_bar.set(min(self.voice.input_level * 2.5, 1.0))

    def _refresh_preview(self) -> None:
        if self.gesture is None or not self.config_obj.gesture.show_preview:
            return
        frame = self.gesture.render_preview()
        if frame is None:
            return

        height, width = frame.shape[:2]
        target_height = int(height * PREVIEW_WIDTH / width)
        # BGR (OpenCV) -> RGB (PIL) without pulling in a conversion dependency.
        image = Image.fromarray(frame[:, :, ::-1])
        self._preview_image = ctk.CTkImage(
            light_image=image, dark_image=image, size=(PREVIEW_WIDTH, target_height)
        )
        self.preview_label.configure(image=self._preview_image, text="")

    def refresh_cdp_status(self) -> None:
        available = self.executor.browser.is_available()
        self.cdp_status.configure(
            text=f"CDP: {'connected' if available else 'not available'}",
            text_color=ACCENT_RUNNING if available else "gray60",
        )


def _session_type() -> str:
    import os

    if platform.system() != "Linux":
        return "n/a"
    return os.environ.get("XDG_SESSION_TYPE", "unknown")


COMMAND_HELP = """Windows and tabs
  close this tab / close <site>      close the focused tab, or a named one (needs CDP)
  switch to <site>                   focus a tab by name (needs CDP)
  close this window                  Alt+F4
  new tab / new window / reopen tab
  next tab / previous tab
  go back / go forward / refresh
  minimize / show desktop / switch window
  next workspace / previous workspace

Apps
  open chrome / brave / firefox
  open vs code / open terminal / open files
  open calculator / open settings / open spotify

Editing
  select all, copy, paste, cut, undo, redo, save, find
  press enter / tab / escape / space / backspace / delete
  type <text>                        dictate text at the cursor
  stop typing                        leave dictation mode

Mouse and scrolling
  click / right click / double click
  scroll up / scroll down
  page up / page down
  scroll to top / scroll to bottom

Media and volume
  play / pause / next track / previous track
  volume up / volume down / mute

Assistant
  go to sleep / stop listening       stop the assistant

Note: with "Restrict to command vocabulary" on, only these words are
recognised, which makes commands far more reliable. Saying "type" switches
to unrestricted recognition automatically so dictation still works.
"""
