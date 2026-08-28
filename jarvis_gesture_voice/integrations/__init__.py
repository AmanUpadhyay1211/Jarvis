"""Desktop and browser integrations, selected per platform."""

from __future__ import annotations

import platform

if platform.system() == "Windows":
    from .desktop_windows import launch_app, media_action, volume_action
else:
    from .desktop_linux import launch_app, media_action, volume_action

from .browser_cdp import BrowserController, Tab

__all__ = ["launch_app", "media_action", "volume_action", "BrowserController", "Tab"]
