"""
Resolve the application base directory.

When running from source, this is the directory containing this file.
When frozen with PyInstaller (--onedir or --onefile), this is the
temporary extraction directory stored in ``sys._MEIPASS``.
"""

import os
import sys
from pathlib import Path


def app_dir() -> Path:
    """Return the root directory where bundled data files live."""
    if getattr(sys, "frozen", False):
        # Running inside a PyInstaller bundle
        return Path(sys._MEIPASS)  # type: ignore[attr-defined]
    return Path(__file__).parent


def user_data_dir() -> Path:
    """Where to keep files for the user. Unlike app_dir() it outlives the program."""
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local"
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        base = os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share"
    return Path(base) / "AltiumAssemblyTool"
