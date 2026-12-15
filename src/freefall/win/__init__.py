"""Windows agent backend: windows, screenshots, UI Automation, input.

`freefall win <command>` (see freefall.win.cli) exposes it to an agent as
JSON on the command line; the Python API is here for in-process use.
"""

from .windows import Window, find_window, foreground_window, list_windows, focus_window, virtual_screen

__all__ = [
    "Window", "find_window", "foreground_window", "list_windows", "focus_window", "virtual_screen",
]
