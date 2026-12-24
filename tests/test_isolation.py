"""The suite must not reach the user's settings or files, and browser mode must not need Qt."""
from __future__ import annotations

import os
import subprocess
import sys
import textwrap
import unittest
import webbrowser
from pathlib import Path

import support
from app_paths import user_data_dir
from fixtures import write_board, write_project


def run_python(code: str, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-B", "-c", textwrap.dedent(code), *args],
                          capture_output=True, text=True, encoding="utf-8", timeout=60,
                          cwd=support.TEMP, env={**os.environ, "PYTHONIOENCODING": "utf-8"})


class TheSuiteItself(unittest.TestCase):
    @unittest.skipUnless(support.HAS_QT, "PySide6 is not installed")
    def test_settings_are_files_in_the_temporary_folder(self):
        """Not the registry. If this fails, do not run the other Qt tests."""
        import main
        from PySide6.QtCore import QCoreApplication, QSettings
        for name, settings in {
            "the program's": main.QSettings("altium_assembly_tool", "Altium Assembly Tool"),
            "of the application": main.QSettings(),
            "by default": QSettings("altium_assembly_tool", "Altium Assembly Tool"),
        }.items():
            with self.subTest(name):
                self.assertEqual(settings.format(), QSettings.Format.IniFormat)
                self.assertTrue(Path(settings.fileName()).resolve().is_relative_to(support.TEMP),
                                settings.fileName())
        self.assertEqual(QCoreApplication.organizationName(), "")

    @unittest.skipUnless(support.HAS_QT, "PySide6 is not installed")
    def test_other_settings_are_refused(self):
        import main
        with self.assertRaises(AssertionError):
            main.QSettings("HKEY_CURRENT_USER\\Software\\x", main.QSettings.Format.NativeFormat)

    def test_uploads_and_user_data(self):
        self.assertTrue(Path(os.environ["ALTIUM_ASSEMBLY_UPLOADS"]).is_relative_to(support.TEMP))
        self.assertTrue(sys.platform == "darwin" or user_data_dir().is_relative_to(support.TEMP))

    def test_no_browser_is_opened(self):
        with self.assertRaises(AssertionError):
            webbrowser.open("http://localhost")


class BrowserModeWithoutQt(support.TempDirTest):
    BLOCK_QT = """
        import sys
        class Block:
            def find_spec(self, name, path=None, target=None):
                if name.split(".")[0] in ("PySide6", "shiboken6"):
                    raise ImportError("imported " + name)
        sys.meta_path.insert(0, Block())
        """

    def run_without_qt(self, code: str, *args: str) -> str:
        result = run_python(textwrap.dedent(self.BLOCK_QT) + textwrap.dedent(code),
                            str(support.ROOT), *args)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    def test_shared_modules(self):
        self.run_without_qt("""
            sys.path.insert(0, sys.argv[1])
            import app_paths, bom_order, exports, notes, pcb_model, population_state
            import live_events, uploads, web_access
            """)

    @unittest.skipUnless(support.HAS_FLASK, "Flask is not installed")
    def test_command_line(self):
        """python main.py --browser board.PcbDoc, up to the point where it would serve."""
        board = write_board(self.dir)
        write_project(self.dir)
        out = self.run_without_qt("""
            import runpy
            sys.path[:0] = [sys.argv[1], sys.argv[1] + "/tests"]
            from fixtures import BoardLoader
            import web_server
            web_server.PcbModel.load = BoardLoader()
            import threading
            class NoTimer:
                def __init__(self, *args): pass
                def start(self): pass
            def run(server):
                print("RUN", server._host, server._port, server._active_variant)
            web_server.WebServer.run = run
            threading.Timer = NoTimer  # which opens the web browser
            sys.argv = ["main.py", "--browser", "--port", "8123", sys.argv[2]]
            runpy.run_path(sys.path[0] + "/main.py", run_name="__main__")
            """, str(board))
        self.assertIn("RUN 127.0.0.1 8123 Low cost", out)


if __name__ == "__main__":
    unittest.main()
