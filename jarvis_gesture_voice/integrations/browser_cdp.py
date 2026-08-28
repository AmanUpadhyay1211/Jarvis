"""Chrome DevTools Protocol tab control.

Targeting a named tab ("close LinkedIn") cannot be done with keyboard shortcuts,
and under Wayland the usual escape hatch is closed too: wmctrl is X11-only and
`org.gnome.Shell.Eval` is locked down, so there is no way to enumerate windows.
CDP is the remaining route, and it works properly -- it can list, activate and
close tabs by URL or title.

Only the plain HTTP endpoints are used (/json/list, /json/close, /json/activate),
so this needs nothing beyond the standard library. A WebSocket would only be
required for richer operations such as evaluating JavaScript in a page.

The browser must be started with --remote-debugging-port=<port>; `LaunchApp`
adds the flag when it starts the browser itself.
"""

from __future__ import annotations

import json
import logging
import urllib.error
import urllib.request
from dataclasses import dataclass

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class Tab:
    id: str
    title: str
    url: str

    def matches(self, needle: str) -> bool:
        needle = needle.lower().strip()
        return needle in self.title.lower() or needle in self.url.lower()


class BrowserController:
    def __init__(self, host: str = "127.0.0.1", port: int = 9222, timeout: float = 1.5) -> None:
        self.host = host
        self.port = port
        self.timeout = timeout

    @property
    def base_url(self) -> str:
        return f"http://{self.host}:{self.port}"

    def _get(self, path: str) -> str | None:
        try:
            with urllib.request.urlopen(f"{self.base_url}{path}", timeout=self.timeout) as resp:
                return resp.read().decode("utf-8", "replace")
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            logger.debug("CDP request %s failed: %s", path, exc)
            return None

    def is_available(self) -> bool:
        """True when a debuggable browser is listening."""
        return self._get("/json/version") is not None

    def list_tabs(self) -> list[Tab]:
        raw = self._get("/json/list")
        if raw is None:
            return []
        try:
            entries = json.loads(raw)
        except json.JSONDecodeError:
            return []
        return [
            Tab(id=e.get("id", ""), title=e.get("title", ""), url=e.get("url", ""))
            for e in entries
            # "page" excludes devtools frontends, service workers and extensions.
            if e.get("type") == "page"
        ]

    def find_tab(self, needle: str) -> Tab | None:
        tabs = self.list_tabs()
        for tab in tabs:
            if tab.matches(needle):
                return tab
        # Retry on the bare domain, so "linkedin.com" still matches "linkedin".
        stem = needle.lower().split(".")[0].strip()
        if stem and stem != needle.lower():
            for tab in tabs:
                if tab.matches(stem):
                    return tab
        return None

    def close_tab(self, needle: str) -> bool:
        tab = self.find_tab(needle)
        if tab is None:
            logger.info("No open tab matching %r", needle)
            return False
        if self._get(f"/json/close/{tab.id}") is None:
            return False
        logger.info("Closed tab: %s", tab.title)
        return True

    def activate_tab(self, needle: str) -> bool:
        tab = self.find_tab(needle)
        if tab is None:
            logger.info("No open tab matching %r", needle)
            return False
        if self._get(f"/json/activate/{tab.id}") is None:
            return False
        logger.info("Switched to tab: %s", tab.title)
        return True
