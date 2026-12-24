"""qt_support.py — A MainWindow to test, offscreen, on made-up boards. Needs PySide6."""
from __future__ import annotations

import unittest
import warnings
from pathlib import Path
from unittest import mock

import support
from fixtures import BoardLoader, write_board

if support.HAS_QT:
    from PySide6.QtCore import QCoreApplication, QEvent, QPoint, Qt, QTimer
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication

    import main

    _app = QApplication.instance() or QApplication(["tests"])
    _app.setQuitOnLastWindowClosed(False)


@unittest.skipUnless(support.HAS_QT, "PySide6 is not installed")
class QtTest(support.TempDirTest):
    """Without a dialog the test did not expect: `answer` is what a question gets, and
    `asked` and `errors` hold the titles of what was shown."""

    def setUp(self):
        super().setUp()
        warnings.filterwarnings("ignore", r"Function: 'QMouseEvent\.pos", DeprecationWarning)
        main.QSettings("altium_assembly_tool", "Altium Assembly Tool").clear()
        self.asked: list[str] = []
        self.errors: list[str] = []
        self.answer = main.QMessageBox.StandardButton.Discard
        self.loader = BoardLoader()

        def question(_parent, title, *_args):
            self.asked.append(title)
            return self.answer

        for patch in (
            self.loader.patch(),
            mock.patch.object(main.QMessageBox, "question", question),
            mock.patch.object(main.QMessageBox, "critical",
                              lambda _parent, title, *_args: self.errors.append(title)),
            *(mock.patch.object(main.QFileDialog, name, side_effect=AssertionError("file dialog"))
              for name in ("getOpenFileName", "getSaveFileName")),
        ):
            patch.start()
            self.addCleanup(patch.stop)
        self.board = write_board(self.dir)

    # ------------------------------------------------------------------ steps

    def window(self) -> main.MainWindow:
        window = main.MainWindow()
        self.addCleanup(self._dispose, window)
        window.show()
        self._activate(window)
        return window

    def _activate(self, window) -> None:
        window.activateWindow()
        self.wait_for(window.isActiveWindow, "the window to be active")
        self.process()

    def _dispose(self, window) -> None:
        self.loader.gate.set()
        window._placement.is_modified = False
        window.close()
        self.process()
        # Only later, as it may still have to end the flash of a BOM row
        QTimer.singleShot(1000, window.deleteLater)

    def open(self, window, path: Path | None = None) -> None:
        window._load_file(path or self.board)
        self.loaded(window)

    def loaded(self, window) -> None:
        self.wait_for(lambda: window._worker is None, "the load")
        self._activate(window)  # as after any dialog; the offscreen platform does not do it

    def loaded_window(self) -> main.MainWindow:
        window = self.window()
        self.open(window)
        return window

    @staticmethod
    def process() -> None:
        """Run what is due now, and what that brings about at once."""
        for _ in range(3):
            QCoreApplication.processEvents()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)

    def wait_for(self, condition, what: str):
        return support.wait_for(condition, what, step=lambda: QTest.qWait(1))

    def key(self, window, key, modifiers=None, widget=None) -> None:
        """Press a key as the user does: it goes to the widget with the focus."""
        if widget is not None:
            widget.setFocus()
        target = QApplication.focusWidget() or window
        QTest.keyClick(target, key, modifiers or Qt.KeyboardModifier.NoModifier)
        self.process()

    def search(self, window, text: str) -> None:
        window._search_box.setText(text)
        self.wait_for(lambda: not window._filter_timer.isActive(), "the search")

    def click_part(self, window, designator: str, side: str = "TOP", double: bool = False) -> None:
        """Click the middle of a part on the board."""
        self.process()  # the view may have to be laid out yet
        viewer = window._viewers[side]
        x0, y0, x1, y1 = window._model.component_bounds[designator]
        vx, vy = window._model.viewbox_origin
        at = viewer.item_to_view((x0 + x1) / 2 - vx, (y0 + y1) / 2 - vy)
        at = viewer.viewport().mapFrom(viewer, QPoint(at))
        for press in (QTest.mouseClick, QTest.mouseDClick)[:1 + double]:
            press(viewer.viewport(), Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, at)
        self.process()

    # ------------------------------------------------------------------ what is shown

    @staticmethod
    def names(window) -> list[str]:
        """The BOM rows shown, by name."""
        table = window._bom_table
        return [table.item(row, 4).text() for row in range(table.rowCount())
                if not table.isRowHidden(row)]

    @staticmethod
    def highlighted(window, side: str = "TOP") -> tuple[set[str], str]:
        """The parts highlighted on the board, and the colour."""
        key = window._viewers[side]._selection_key
        return set(key[2]), key[3]

    @staticmethod
    def row(window, name: str) -> int:
        return next(row for row, (entry, _parts) in enumerate(window._active_bom)
                    if entry.comment == name)

    @staticmethod
    def message(window) -> str:
        return window.statusBar().currentMessage()

    @staticmethod
    def zoom(viewer) -> float:
        return viewer.transform().m11()
