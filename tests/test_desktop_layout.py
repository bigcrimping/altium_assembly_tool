"""The desktop window: files dropped on it, and what it remembers between sessions."""
from __future__ import annotations

import json
import unittest

import support
from fixtures import write_board, write_project
from qt_support import QtTest

if support.HAS_QT:
    from PySide6.QtCore import QMimeData, QPointF, QRect, Qt, QUrl
    from PySide6.QtGui import QDragEnterEvent, QDragLeaveEvent, QDropEvent
    from PySide6.QtWidgets import QApplication

    import main
    from file_drop import DroppedFiles, FileDrop
    from window_layout import on_screen


class Drop(QtTest):
    def setUp(self):
        super().setUp()
        self.w = self.window()
        self.hint = self.w.findChild(FileDrop)._hint
        self.project = write_project(self.dir / "p") if (self.dir / "p").mkdir() is None else None
        self.state = self.dir / "p" / "mine.json"
        self.state.write_text(json.dumps({"placed": ["R2"], "version": 1}))

    def drag(self, target, *paths, text: str = "") -> QDragEnterEvent:
        """Events go to the native window, so that Qt picks the widget as in a real drag."""
        self.data = QMimeData()
        if paths:
            self.data.setUrls([QUrl.fromLocalFile(str(p)) for p in paths])
        if text:
            self.data.setText(text)
        self.at = target.mapTo(self.w, target.rect().center())
        event = QDragEnterEvent(self.at, Qt.DropAction.CopyAction | Qt.DropAction.MoveAction,
                                self.data, Qt.MouseButton.LeftButton,
                                Qt.KeyboardModifier.NoModifier)
        event.setDropAction(Qt.DropAction.MoveAction)
        event.ignore()
        QApplication.sendEvent(self.w.windowHandle(), event)
        return event

    def leave(self) -> None:
        QApplication.sendEvent(self.w.windowHandle(), QDragLeaveEvent())

    def drop(self, target, *paths) -> None:
        self.assertTrue(self.drag(target, *paths).isAccepted(), self.message(self.w))
        QApplication.sendEvent(self.w.windowHandle(), QDropEvent(
            QPointF(self.at), Qt.DropAction.CopyAction | Qt.DropAction.MoveAction, self.data,
            Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier))
        self.process()
        self.loaded(self.w)

    def test_a_board_anywhere(self):
        w = self.w
        for target in (w, w._viewers["TOP"].viewport(), w._bom_table.viewport(), w._search_box,
                       w._btn_fit, w.statusBar()):
            with self.subTest(type(target).__name__):
                event = self.drag(target, self.board)
                self.assertTrue(event.isAccepted())
                # Explorer deletes the file after a "move"
                self.assertEqual(event.dropAction(), Qt.DropAction.CopyAction)
                self.assertTrue(self.hint.isVisible())
                self.leave()
                self.assertFalse(self.hint.isVisible())
        self.drop(w._search_box, self.board)
        self.assertEqual((w._model.board_name, w._search_box.text()), ("board.PcbDoc", ""))

    def test_all_at_once(self):
        other = self.dir / "read me.txt"
        other.write_text("x")
        self.drop(self.w, self.state, other, self.project, self.board)
        self.assertEqual((self.w._combo_variant.currentText(), self.w._placement.placed),
                         ("Low cost", {"R2"}))
        self.assertTrue(self.message(self.w).endswith("Ignored: read me.txt"))

    def test_refusals(self):
        w = self.w
        self.assertFalse(self.drag(w, self.project).isAccepted())
        self.assertIn("Open a board first", self.message(w))
        self.assertFalse(self.drag(w, self.dir).isAccepted())
        self.assertIn("Drop a .PcbDoc", self.message(w))
        self.assertFalse(self.drag(w._viewers["TOP"], text="R1").isAccepted())
        self.assertTrue(self.drag(w._search_box, text="R1").isAccepted())
        self.loader.gate.clear()
        w._load_file(self.board)
        self.assertFalse(self.drag(w, self.board).isAccepted())
        self.loader.gate.set()
        self.loaded(w)

    def test_progress_of_a_broken_board_goes_to_no_other(self):
        bad = self.dir / "bad.PcbDoc"
        bad.write_bytes(b"x")
        self.drop(self.w, bad, self.state)
        self.assertEqual(self.errors, ["Load Error"])
        self.open(self.w)
        self.assertEqual(self.w._placement.placed, set())

    def test_kinds(self):
        anchors = self.dir / "a.anchors.json"
        anchors.write_text("{}")
        second = write_board(self.dir, "second")
        files = DroppedFiles.of([anchors, self.board, second, self.state, self.dir / "gone.PrjPcb"])
        self.assertEqual(files, DroppedFiles(self.board, None, self.state,
                                             ("a.anchors.json", "second.PcbDoc", "gone.PrjPcb")))


class Remembered(QtTest):
    def settings(self):
        return main.QSettings("altium_assembly_tool", "Altium Assembly Tool")

    def test_toggles_order_and_sides(self):
        w = self.window()
        for button in w._remembered.values():
            button.click()
        expected = {key: b.isChecked() for key, b in w._remembered.items()}
        w._combo_order.setCurrentIndex(w._combo_order.findData("quantity"))
        self.open(w)
        w._btn_both_view.click()
        w.close()
        again = self.loaded_window()
        self.assertEqual({key: b.isChecked() for key, b in again._remembered.items()}, expected)
        self.assertEqual(again._combo_order.currentData(), "quantity")
        self.assertEqual(again._view_side, main.BOTH)

    def test_layout(self):
        w = self.window()
        w.resize(700, 600)  # smaller than the offscreen screen
        w._bom_table.setColumnWidth(4, 123)
        self.process()
        size = w.size()
        w.close()
        again = self.window()
        self.assertEqual((again.size(), again._bom_table.columnWidth(4)), (size, 123))
        again._layout.reset()
        self.process()
        self.assertNotEqual(again._bom_table.columnWidth(4), 123)
        self.assertIsNone(self.settings().value("columnWidths"))

    def test_corrupt_values(self):
        for value in ("rubbish", "1,2", "nan", "9" * 30, "-5,-5,1,1"):
            settings = self.settings()
            for key in ("windowGeometry", "columnWidths", "splitter", "windowMaximized",
                        "autoSave", "bomOrder", "paperSize", "bothSides"):
                settings.setValue(key, value)
            settings.sync()
            with self.subTest(value):
                w = self.loaded_window()
                self.assertEqual(w._combo_order.currentData(), main.DEFAULT_ORDER)
                self.assertGreater(w.width(), 200)

    def test_a_window_is_always_on_a_screen(self):
        screen = QRect(0, 0, 1920, 1040)
        for rect in (QRect(5000, 5000, 800, 600), QRect(-700, -300, 800, 600),
                     QRect(0, 0, 9000, 9000)):
            with self.subTest(rect):
                self.assertTrue(screen.contains(on_screen(rect, [screen])))
        self.assertEqual(on_screen(QRect(100, 100, 800, 600), [screen]), QRect(100, 100, 800, 600))

    def test_recent_files_and_the_last_board(self):
        w = self.loaded_window()
        self.open(w, write_board(self.dir, "second"))
        self.assertEqual(w._recent_files(), [str(self.dir / "second.PcbDoc"), str(self.board)])
        w.close()
        again = self.window()
        again.open_at_start(None)
        self.assertIsNone(again._worker)  # only if wanted
        self.settings().setValue("reopenLast", True)
        again.open_at_start(None)
        self.loaded(again)
        self.assertEqual(again._model.board_name, "second.PcbDoc")


if __name__ == "__main__":
    unittest.main()
