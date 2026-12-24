"""support.py — Keeps the tests away from the user's settings and files, and what they share.

Every test module imports this before anything of the program. From then on, for the whole
process:

- QSettings are files in a temporary folder, never the registry or the user's own files;
- the folders for uploads and other user data are in that folder too;
- Qt draws offscreen, and no web browser is opened.

test_isolation.py checks that this holds.
"""
from __future__ import annotations

import atexit
import os
import shutil
import sys
import tempfile
import time
import unittest
import webbrowser
from collections.abc import Callable
from importlib.util import find_spec
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent  # of the repository
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
sys.dont_write_bytecode = True

for _name in ("main", "web_server", "uploads"):
    if _name in sys.modules:
        raise RuntimeError(f"{_name} was imported before support, so it is not isolated")

TEMP = Path(tempfile.mkdtemp(prefix="aat-tests-")).resolve()


def remove_tree(folder: Path, timeout: float = 5.0) -> None:
    """Delete a folder. A program that just ended may hold on to its files for a moment."""
    deadline = time.monotonic() + timeout
    while folder.exists():
        shutil.rmtree(folder, ignore_errors=True)
        if time.monotonic() > deadline:
            break
        time.sleep(0.02)


atexit.register(remove_tree, TEMP)

os.environ["QT_QPA_PLATFORM"] = "offscreen"
os.environ["ALTIUM_ASSEMBLY_UPLOADS"] = str(TEMP / "uploads")
os.environ["LOCALAPPDATA"] = os.environ["XDG_DATA_HOME"] = str(TEMP / "user-data")
os.environ["XDG_CONFIG_HOME"] = str(TEMP / "config")
os.environ["PYTHONDONTWRITEBYTECODE"] = "1"  # for the programs that tests start


def _no_browser(url, *_args, **_kwargs):
    raise AssertionError(f"a test tried to open {url} in the web browser")


webbrowser.open = _no_browser


def _installed(module: str) -> bool:
    try:
        return find_spec(module) is not None
    except ImportError:  # blocked, by a test of what works without it
        return False


HAS_QT = _installed("PySide6")
HAS_FLASK = _installed("flask")
HAS_ALTIUM_MONKEY = _installed("altium_monkey")

if HAS_QT:
    from PySide6 import QtCore

    _RealSettings = QtCore.QSettings
    SETTINGS = TEMP / "settings"
    _RealSettings.setDefaultFormat(_RealSettings.Format.IniFormat)
    for _scope in (_RealSettings.Scope.UserScope, _RealSettings.Scope.SystemScope):
        _RealSettings.setPath(_RealSettings.Format.IniFormat, _scope, str(SETTINGS))

    class _IsolatedSettings(_RealSettings):
        """QSettings("organisation", "application") would be the registry on Windows."""

        def __init__(self, *args) -> None:
            if len(args) >= 2 and all(isinstance(arg, str) for arg in args[:2]):
                super().__init__(_RealSettings.Format.IniFormat, _RealSettings.Scope.UserScope,
                                 *args)
            else:
                super().__init__(*args)
            if not Path(self.fileName()).resolve().is_relative_to(TEMP):
                raise AssertionError(f"a test opened the settings in {self.fileName()}")

    QtCore.QSettings = _IsolatedSettings


class TempDirTest(unittest.TestCase):
    """A test with an empty folder of its own, self.dir."""

    def setUp(self) -> None:
        super().setUp()
        self.dir = Path(tempfile.mkdtemp(dir=TEMP))
        self.addCleanup(remove_tree, self.dir)


def wait_for(condition: Callable[[], object], what: str, timeout: float = 10.0,
             step: Callable[[], None] = lambda: time.sleep(0.005)) -> object:
    """Call step until the condition is true, and return its value. Fails after the timeout."""
    deadline = time.monotonic() + timeout
    while not (value := condition()):
        if time.monotonic() > deadline:
            raise AssertionError(f"timed out waiting for {what}")
        step()
    return value
